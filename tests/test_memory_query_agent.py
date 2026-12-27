"""query_memory 工具与 MemoryQueryAgent 测试

覆盖：旧工具下线/新工具注册、异步受理与事件汇报、初始上下文收集（note 召回、关键词索引、
topic 去重、博客时间范围）以及 Agent 的数据库检索工具。
"""

from __future__ import annotations

import inspect
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, AsyncIterator, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


def _now() -> datetime:
    return datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]


def _module() -> Any:
    from nonebot_plugin_chat.utils import memory_query_agent

    return memory_query_agent


def _agent_cls() -> Any:
    from nonebot_plugin_chat.utils.memory_query_agent import MemoryQueryAgent

    return MemoryQueryAgent


class _FakeSession:
    """只记录 add_event 的调用；可选地让 add_event 抛错以验证兜底路径"""

    def __init__(self, fail_add_event: bool = False) -> None:
        self.events: list[tuple[str, str]] = []
        self.fail_add_event = fail_add_event
        self.target = object()
        self.bot = object()

    async def add_event(self, event_prompt: str, trigger_mode: str = "probability") -> None:
        if self.fail_add_event:
            raise RuntimeError("消息队列不可用")
        self.events.append((event_prompt, trigger_mode))


class _FakeToolManager:
    def __init__(self, session: _FakeSession | None = None) -> None:
        self.processor = None if session is None else SimpleNamespace(session=session)

    async def text(self, key: str, *args: Any) -> str:
        if key == "query_memory.accepted":
            return "已受理"
        if key == "query_memory.empty_query":
            return "空查询"
        if key == "query_memory.result_prompt":
            return f"结果<{args[0]}>"
        if key == "query_memory.failed_prompt":
            return f"失败<{args[0]}>"
        return key


def _make_agent(session: _FakeSession | None = None) -> tuple[Any, _FakeToolManager]:
    manager = _FakeToolManager(session)
    agent = _agent_cls()("zh_hans", cast("Any", manager))
    agent.functions = [cast("Any", object())]
    return agent, manager


def _note(
    note_id: int,
    context_id: str,
    content: str,
    *,
    note_type: str = "event",
    subject: str = "",
    keywords: str = "",
    private: bool = False,
    created_time: float | None = None,
    expire_time: datetime | None = None,
) -> Any:
    from nonebot_plugin_chat.models import Note

    return Note(
        id=note_id,
        context_id=context_id,
        content=content,
        keywords=keywords,
        type=note_type,
        subject=subject,
        private=private,
        created_time=created_time if created_time is not None else _now().timestamp(),
        expire_time=expire_time,
    )


@pytest.fixture
async def memory_db(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """真实 sqlite 文件库，包含 memory query 会用到的四张表"""
    from nonebot_plugin_chat.models import BlogPost, ChatContextMessage, Note, SessionEvent
    from nonebot_plugin_chat.utils import note_manager

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'memory.db'}")
    async with engine.begin() as conn:
        for table in (Note.__table__, BlogPost.__table__, ChatContextMessage.__table__, SessionEvent.__table__):
            await conn.run_sync(table.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def fake_get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as db_session:
            yield db_session

    monkeypatch.setattr(_module(), "get_session", fake_get_session)
    monkeypatch.setattr(note_manager, "get_session", fake_get_session)
    yield factory
    await engine.dispose()


def _agent_with_session(session_id: str = "qq_current") -> Any:
    session = _FakeSession()
    session.session_id = session_id  # type: ignore[attr-defined]
    return _agent_cls()("zh_hans", cast("Any", _FakeToolManager(session)))


async def test_old_memory_tools_removed_and_query_memory_registered() -> None:
    from nonebot_plugin_chat.core.processor import MessageProcessor
    from nonebot_plugin_chat.utils.tool_manager import ToolManager

    class GroupSession:
        lang_str = "zh_hans"

        def is_napcat_bot(self) -> bool:
            return True

        async def set_timer(self, delay: int, description: str) -> str:
            return f"{delay}:{description}"

    processor = MessageProcessor(GroupSession())  # type: ignore[arg-type]
    tools = await ToolManager(processor).select_tools("group")
    names = {tool["func"].__name__ for tool in tools}
    assert "query_memory" in names
    assert "recall_global_events" not in names
    assert "query_history_message" not in names


async def test_agent_tool_definitions_match_signatures() -> None:
    agent = _agent_cls()("zh_hans", cast("Any", _FakeToolManager()))
    await agent.setup()
    assert {tool["func"].__name__ for tool in agent.functions} == {
        "search_notes_by_keyword",
        "get_blog_by_id",
        "get_block_messages",
        "search_web",
        "query_session_events",
    }
    for tool in agent.functions:
        func = tool["func"]
        assert set(tool["parameters"]) == set(inspect.signature(func).parameters)


async def test_query_memory_returns_immediately_and_reports_event() -> None:
    import asyncio

    session = _FakeSession()
    agent, _manager = _make_agent(session)
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow_fetch(_query: str, _range: int | None = None) -> str:
        started.set()
        await release.wait()
        return "检索结论"

    agent.fetch_answer = _slow_fetch  # type: ignore[method-assign]

    result = await agent.query_memory("群友之前聊了什么")

    assert result == "已受理"
    assert not release.is_set()
    await asyncio.wait_for(started.wait(), timeout=1)
    assert session.events == []

    release.set()
    await asyncio.wait_for(asyncio.gather(*agent.tasks.values()), timeout=1)

    assert ("结果<群友之前聊了什么>", "all") in session.events


async def test_query_memory_reuses_running_task_for_same_query_and_range() -> None:
    import asyncio

    session = _FakeSession()
    agent, _manager = _make_agent(session)
    release = asyncio.Event()
    fetch_calls = 0

    async def _slow_fetch(_query: str, _range: int | None = None) -> str:
        nonlocal fetch_calls
        fetch_calls += 1
        await release.wait()
        return "结论"

    agent.fetch_answer = _slow_fetch  # type: ignore[method-assign]

    await agent.query_memory("同一个问题", 3)
    first_task = agent.tasks["同一个问题", 3]
    await agent.query_memory("同一个问题", 3)
    await agent.query_memory("同一个问题", 7)

    assert agent.tasks["同一个问题", 3] is first_task
    assert ("同一个问题", 7) in agent.tasks
    tasks = list(agent.tasks.values())

    release.set()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)
    # 重复调用复用任务：3 天范围只起一次，7 天范围另起一次
    assert fetch_calls == 2


async def test_query_memory_failure_and_empty_query() -> None:
    import asyncio

    session = _FakeSession()
    agent, _manager = _make_agent(session)

    async def _boom(_query: str, _range: int | None = None) -> str:
        raise RuntimeError("检索失败")

    agent.fetch_answer = _boom  # type: ignore[method-assign]

    assert await agent.query_memory("   ") == "空查询"
    assert await agent.query_memory("会失败的问题") == "已受理"
    await asyncio.wait_for(asyncio.gather(*agent.tasks.values()), timeout=1)

    assert session.events == [("失败<会失败的问题>", "all")]


def test_topic_similarity_dedup() -> None:
    assert _module().topics_are_similar("周末计划", "周末计划！")
    assert _module().topics_are_similar("原神", "原神抽卡")
    assert not _module().topics_are_similar("原神抽卡", "周末爬山")


async def test_get_accessible_notes_hides_other_private_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _agent_with_session("qq_current")
    current = [_note(1, "qq_current", "当前会话的私密", private=True)]
    others = [
        _note(2, "qq_other", "其他会话公开"),
        _note(3, "qq_other", "其他会话私密", private=True),
    ]
    manager = SimpleNamespace(
        get_notes=AsyncMock(
            side_effect=lambda **kwargs: others if kwargs.get("except_current_context") else current,
        ),
    )
    monkeypatch.setattr(_module(), "get_context_notes", AsyncMock(return_value=manager))

    notes = await agent._get_accessible_notes()  # ruff: ignore[private-member-access]

    assert [note.id for note in notes] == [1, 2]


async def test_build_initial_context_collects_notes_topics_and_blogs(
    memory_db: async_sessionmaker[AsyncSession],
) -> None:
    from nonebot_plugin_chat.models import BlogPost, ChatContextMessage, SessionEvent

    now = _now()
    async with memory_db() as db_session:
        db_session.add_all(
            [
                _note(1, "qq_current", "周六晚一起开黑", keywords="周六 游戏"),
                _note(2, "qq_other", "原神抽卡建议", keywords="原神 抽卡 保底"),
                _note(3, "qq_other", "原神私密秘密", keywords="原神 私密", private=True),
                _note(4, "qq_current", "当前会话的大学信息", keywords="大学 游戏", private=True),
                BlogPost(id=11, title="近期博客", content="近期内容", create_at=now - timedelta(days=1)),
                BlogPost(id=12, title="旧博客", content="旧内容", create_at=now - timedelta(days=8)),
                SessionEvent(
                    session_id="qq_other",
                    date=now.strftime("%Y-%m-%d"),
                    content=json.dumps({"topics": ["原神抽卡"], "events": ["讨论了原神"]}, ensure_ascii=False),
                    created_at=now - timedelta(minutes=5),
                    block_id=2,
                    context_index=5,
                ),
                SessionEvent(
                    session_id="qq_other",
                    date=now.strftime("%Y-%m-%d"),
                    content=json.dumps({"topics": ["原神抽卡！"], "events": ["重复话题"]}, ensure_ascii=False),
                    created_at=now - timedelta(minutes=4),
                    block_id=3,
                    context_index=5,
                ),
                SessionEvent(
                    session_id="qq_another",
                    date=now.strftime("%Y-%m-%d"),
                    content=json.dumps({"topics": ["周末计划"], "events": ["约好爬山"]}, ensure_ascii=False),
                    created_at=now - timedelta(minutes=3),
                    block_id=1,
                    context_index=2,
                ),
                ChatContextMessage(
                    session_id="qq_other",
                    context_index=5,
                    index=0,
                    block_id=2,
                    role="user",
                    sub_type="message",
                    timestamp=now,
                    content="[]",
                    data=json.dumps({"nickname": "小明", "content": "你好"}, ensure_ascii=False),
                ),
            ],
        )
        await db_session.commit()

    agent = _agent_with_session("qq_current")
    context = await agent.build_initial_context("原神 怎么样", None)

    assert "周六晚一起开黑" not in context["matched_notes"]
    # 关键词索引：没有按普通召回命中，但 query 包含 note 关键词
    assert "原神抽卡建议" in context["keyword_notes"]
    assert "原神私密秘密" not in context["keyword_notes"]
    assert "当前会话的大学信息" not in context["keyword_notes"]
    # 初始上下文的规则召回命中当前会话公开事件与当前会话私密 note
    current_context = await agent.build_initial_context("周六一起打游戏 大学", None)
    assert "周六晚一起开黑" in current_context["matched_notes"]
    assert "当前会话的大学信息" in current_context["matched_notes"]

    # topic 去重 + 来源信息
    assert "context_id=5" in context["recent_topics"]
    # 同一会话两条相似 topic 只保留较新的一条（block 3）
    assert "block_id=3" in context["recent_topics"]
    assert "block_id=2" not in context["recent_topics"]
    assert "原神抽卡" in context["recent_topics"]
    assert context["recent_topics"].count("原神抽卡") == 1
    assert "周末计划" in context["recent_topics"]

    # 默认不限制视为 5 天，只显示近期博客；range=10 才包含旧博客
    assert "近期博客" in context["blog_titles"]
    assert "旧博客" not in context["blog_titles"]
    assert "#11" in context["blog_titles"]
    assert context["blog_range"] == "最近 5 天"
    wider = await agent.build_initial_context("原神", 10)
    assert "旧博客" in wider["blog_titles"]
    assert wider["blog_range"] == "最近 10 天"


async def test_agent_database_tools(memory_db: async_sessionmaker[AsyncSession]) -> None:
    from nonebot_plugin_chat.models import BlogPost, ChatContextMessage, SessionEvent

    now = _now()
    async with memory_db() as db_session:
        db_session.add_all(
            [
                _note(1, "qq_current", "小明喜欢科幻电影", subject="小明", keywords="电影 科幻"),
                _note(2, "qq_other", "其他会话的大学信息", keywords="大学 生活"),
                _note(3, "qq_other", "其他会话私密大学信息", keywords="大学 私密", private=True),
                BlogPost(id=21, title="测试博客", content="博客正文内容", create_at=now),
                ChatContextMessage(
                    session_id="qq_other",
                    context_index=5,
                    index=0,
                    block_id=2,
                    role="user",
                    sub_type="message",
                    timestamp=now,
                    content="[]",
                    data=json.dumps({"nickname": "小明", "content": "在吗"}, ensure_ascii=False),
                ),
                ChatContextMessage(
                    session_id="qq_other",
                    context_index=5,
                    index=1,
                    block_id=2,
                    role="assistant",
                    sub_type="",
                    timestamp=now,
                    content="在的",
                ),
                ChatContextMessage(
                    session_id="qq_other",
                    context_index=6,
                    index=0,
                    block_id=2,
                    role="user",
                    sub_type="message",
                    timestamp=now,
                    content="[]",
                    data=json.dumps({"nickname": "小红", "content": "另一个上下文"}, ensure_ascii=False),
                ),
                SessionEvent(
                    session_id="qq_other",
                    date=now.strftime("%Y-%m-%d"),
                    content=json.dumps({"topics": ["周末计划"], "events": ["约好爬山"]}, ensure_ascii=False),
                    created_at=now - timedelta(hours=1),
                    block_id=2,
                    context_index=5,
                ),
                SessionEvent(
                    session_id="qq_other",
                    date=(now - timedelta(days=10)).strftime("%Y-%m-%d"),
                    content=json.dumps({"topics": ["旧话题"], "events": ["旧事件"]}, ensure_ascii=False),
                    created_at=now - timedelta(days=10),
                    block_id=1,
                    context_index=1,
                ),
            ],
        )
        await db_session.commit()

    agent = _agent_with_session("qq_current")

    notes_text = await agent.search_notes_by_keyword("大学")
    assert "其他会话的大学信息" in notes_text
    assert "其他会话私密大学信息" not in notes_text
    assert "小明喜欢科幻电影" not in notes_text

    blog_text = await agent.get_blog_by_id(21)
    assert "测试博客" in blog_text
    assert "博客正文内容" in blog_text
    assert "未找到" in await agent.get_blog_by_id(999)

    block_text = await agent.get_block_messages("qq_other", 5, 2)
    assert "小明" in block_text
    assert "在吗" in block_text
    assert "Moonlark" in block_text
    assert "在的" in block_text
    assert "另一个上下文" not in block_text
    assert "未找到" in await agent.get_block_messages("qq_other", 5, 99)

    events_text = await agent.query_session_events("qq_other")
    assert "周末计划" in events_text
    assert "context_id=5" in events_text
    assert "旧事件" not in events_text
    wide_events_text = await agent.query_session_events(
        "qq_other",
        start_date=(now - timedelta(days=11)).strftime("%Y-%m-%d"),
        end_date=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
    )
    assert "旧事件" in wide_events_text
    assert "日期格式无效" in await agent.query_session_events("qq_other", start_date="bad-date")


async def test_prompt_templates_render_expected_sections() -> None:
    from nonebot_plugin_openai.utils.message import get_messages

    messages = await get_messages(
        "memory_query",
        query="测试查询",
        current_time="2026-12-27 13:00:00",
        range_text="最近 5 天",
        matched_notes="（无）",
        keyword_notes="（无）",
        recent_topics="（无）",
        blog_titles="（无）",
        blog_range="最近 5 天",
    )
    assert len(messages) == 2
    assert "MemoryQueryAgent" in str(messages[0]["content"])
    user_content = str(messages[1]["content"])
    for section in ("当前时间", "查询", "按查询上下文召回的 Note", "按查询关键词命中索引的 Note", "Topic", "博客标题"):
        assert section in user_content


async def test_event_collector_stores_context_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """事件总结要把所属上下文的 context_index 一起落库，供 topic 精确定位 block"""
    import importlib
    from unittest.mock import AsyncMock

    ec_module = importlib.import_module("nonebot_plugin_chat.core.ego.event_collector")
    collector = ec_module.EventCollector()

    class _Context:
        context_index = 12
        pending_block_message_count = 50
        current_block_id = 3

        def __init__(self) -> None:
            self.unsummarized_blocks: list[int] = []

        def freeze_block(self, block_id: int) -> bool:
            if block_id != self.current_block_id:
                return False
            self.unsummarized_blocks.append(block_id)
            self.current_block_id += 1
            self.pending_block_message_count = 0
            return True

        def mark_block_summarized(self, block_id: int) -> None:
            if block_id in self.unsummarized_blocks:
                self.unsummarized_blocks.remove(block_id)

        def block_history_string(self, _block_id: int) -> str:
            return "[10:00:00] 小明: 你好"

    session = SimpleNamespace(
        session_id="pytest_context_index",
        processor=SimpleNamespace(openai_messages=SimpleNamespace(context=_Context())),
        get_session_name=AsyncMock(return_value="测试群"),
    )
    added: list[Any] = []

    class _DB:
        def add(self, obj: Any) -> None:
            added.append(obj)

        async def commit(self) -> None:
            return None

    db_cm = AsyncMock()
    db_cm.__aenter__.return_value = _DB()
    monkeypatch.setattr(ec_module, "get_message_text", AsyncMock(return_value="身份"))
    monkeypatch.setattr(ec_module, "fetch_json", AsyncMock(return_value={"topics": ["话题"], "events": ["事件"]}))
    monkeypatch.setattr(ec_module, "get_session", lambda: db_cm)

    collect = collector._collect  # ruff: ignore[private-member-access]
    await collect(session, min_pending=collector.COLLECTION_INTERVAL - 1)

    assert len(added) == 1
    assert added[0].block_id == 3
    assert added[0].context_index == 12
