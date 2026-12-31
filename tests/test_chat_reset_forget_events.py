"""`/chat reset` 遗忘事件摘要的行为测试

用户主动重置会话后，新上下文的元数据不能继续注入重置前的「此前的事件」：
事件摘要按会话保存（博客等 EGO 功能仍可读取），但 ``event_forget_before`` 游标之前的
事件不再进入 Chat 上下文。
"""

from __future__ import annotations

import importlib
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


class _FakeContext:
    def __init__(self) -> None:
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _FakeOpenAIMessages:
    def __init__(self) -> None:
        self.context = _FakeContext()
        self.fetcher_task = None
        self.reset_called = False

    async def reset_context(self) -> None:
        self.reset_called = True


class _FakeProcessor:
    def __init__(self) -> None:
        self.enabled = True
        self.pending_notes: dict[int, dict[str, Any]] = {}
        self._shown_pending_note_ids: set[int] = set()
        self.loop_task = None
        self._processing_task = None
        self.openai_messages = _FakeOpenAIMessages()


class _FakeSession:
    def __init__(self) -> None:
        self.processor = _FakeProcessor()


async def test_reset_session_advances_event_cursor_before_resetting_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """主动重置先推进事件遗忘游标，再生成新上下文（否则新元数据仍会带上旧事件）"""
    from nonebot_plugin_chat.core import session as session_module

    event_collector = importlib.import_module("nonebot_plugin_chat.core.ego.event_collector")

    calls: list[str] = []
    fake_session = _FakeSession()

    async def fake_set_cursor(session_id: str, *_args: Any, **_kwargs: Any) -> datetime:
        calls.append(f"cursor:{session_id}")
        return datetime.now()

    original_reset_context = fake_session.processor.openai_messages.reset_context

    async def reset_context() -> None:
        calls.append("reset_context")
        await original_reset_context()

    monkeypatch.setattr(session_module, "groups", {"qq_1": fake_session})
    monkeypatch.setattr(event_collector, "set_event_forget_before", fake_set_cursor)
    monkeypatch.setattr(fake_session.processor.openai_messages, "reset_context", reset_context)

    assert await session_module.reset_session("qq_1", forget_events=True) is True
    assert calls == ["cursor:qq_1", "reset_context"]

    assert "qq_1" not in session_module.groups
    assert fake_session.processor.enabled is False
    assert fake_session.processor.openai_messages.reset_called is True
    assert fake_session.processor.openai_messages.context.stopped is True


async def test_reset_session_keeps_event_cursor_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """每日自动重置不推进游标：继续用事件摘要维持跨天连续性"""
    from nonebot_plugin_chat.core import session as session_module

    event_collector = importlib.import_module("nonebot_plugin_chat.core.ego.event_collector")

    set_cursor = AsyncMock()
    monkeypatch.setattr(session_module, "groups", {"qq_1": _FakeSession()})
    monkeypatch.setattr(event_collector, "set_event_forget_before", set_cursor)

    assert await session_module.reset_session("qq_1") is True
    set_cursor.assert_not_awaited()


@pytest.fixture
async def event_session_factory(monkeypatch: pytest.MonkeyPatch) -> async_sessionmaker[AsyncSession]:
    """真实 sqlite 内存库，并把 event_collector 的 get_session 指到它"""
    event_collector = importlib.import_module("nonebot_plugin_chat.core.ego.event_collector")
    from nonebot_plugin_chat.models import ChatSessionSetting, SessionEvent

    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: ChatSessionSetting.__table__.create(sync_conn))
        await conn.run_sync(lambda sync_conn: SessionEvent.__table__.create(sync_conn))
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def fake_get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as db_session:
            yield db_session

    monkeypatch.setattr(event_collector, "get_session", fake_get_session)
    yield factory
    await engine.dispose()


def _event(session_id: str, content: str, created_at: datetime) -> Any:
    from nonebot_plugin_chat.models import SessionEvent

    return SessionEvent(
        session_id=session_id,
        date=created_at.strftime("%Y-%m-%d"),
        content=json.dumps({"topics": [], "events": [content]}, ensure_ascii=False),
        created_at=created_at,
        block_id=1,
    )


async def test_event_cursor_hides_events_from_new_context(
    event_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """游标之前的旧事件不再注入会话上下文，游标之后的新事件照常注入"""
    from nonebot_plugin_chat.core.ego.event_collector import set_event_forget_before
    from nonebot_plugin_chat.core.ego.moonlark_main import moonlark_main

    session_id = "qq_10000"
    now = datetime.now()
    async with event_session_factory() as db_session:
        db_session.add_all(
            [
                _event(session_id, "重置前的旧对话", now - timedelta(minutes=10)),
                _event("qq_20000", "其他会话的对话", now - timedelta(minutes=10)),
            ],
        )
        await db_session.commit()

    cursor = now - timedelta(minutes=5)
    await set_event_forget_before(session_id, cursor)

    async with event_session_factory() as db_session:
        db_session.add(_event(session_id, "重置后的新对话", now + timedelta(minutes=5)))
        await db_session.commit()

    context = await moonlark_main.get_session_context(session_id)

    assert "重置前的旧对话" not in context
    assert "重置后的新对话" in context
    assert "其他会话的对话" not in context


async def test_session_events_can_be_filtered_by_since(
    event_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """get_session_events 的 since 参数只保留之后创建的事件"""
    from nonebot_plugin_chat.core.ego.event_collector import event_collector

    session_id = "qq_10001"
    now = datetime.now()
    async with event_session_factory() as db_session:
        db_session.add_all(
            [
                _event(session_id, "旧事件", now - timedelta(minutes=10)),
                _event(session_id, "新事件", now + timedelta(minutes=10)),
            ],
        )
        await db_session.commit()

    events = await event_collector.get_session_events(session_id, since=now)
    contents = [json.loads(event.content)["events"][0] for event in events]

    assert contents == ["新事件"]
