"""lastseen 按平台原生 ID 写入、查询时按主账号汇总的回归测试。"""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

MAIN_ACCOUNT = "1747433912"
OPENID = "2FB3AC4036B00194FB277954260A2860"


@pytest.fixture
async def last_seen_db(monkeypatch):
    from nonebot_plugin_larkutils.models import MainAccountMapping
    from nonebot_plugin_last_seen import __main__ as module
    from nonebot_plugin_last_seen.models import LastSeenRecord

    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(LastSeenRecord.__table__.create)
        await conn.run_sync(MainAccountMapping.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(module, "get_session", lambda **_: factory())
    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_handle_message_records_platform_user_id(last_seen_db) -> None:
    """消息监听把适配器原生 ID（QQ 官方为 openid）写入 global 与本群会话，而不是主账号"""
    from nonebot_plugin_last_seen import __main__ as module
    from nonebot_plugin_last_seen.models import LastSeenRecord

    event = MagicMock()
    event.get_user_id.return_value = OPENID

    await module.handle_message(MagicMock(), event, group_id="qq_group-openid", is_private=False)

    async with last_seen_db() as session:
        rows = (await session.scalars(select(LastSeenRecord))).all()
    assert {(row.user_id, row.session_id) for row in rows} == {
        (OPENID, "global"),
        (OPENID, "qq_group-openid"),
    }


@pytest.mark.asyncio
async def test_handle_message_skips_private_group_session(last_seen_db) -> None:
    """私聊只更新 global 记录，不写会话内记录"""
    from nonebot_plugin_last_seen import __main__ as module
    from nonebot_plugin_last_seen.models import LastSeenRecord

    event = MagicMock()
    event.get_user_id.return_value = OPENID

    await module.handle_message(MagicMock(), event, group_id="qq_c2c", is_private=True)

    async with last_seen_db() as session:
        rows = (await session.scalars(select(LastSeenRecord))).all()
    assert [(row.user_id, row.session_id) for row in rows] == [(OPENID, "global")]


@pytest.mark.asyncio
async def test_get_last_seen_aggregates_platform_accounts(last_seen_db) -> None:
    """lastseen 按主账号汇总：主账号历史行与 openid 新行都会参与查询"""
    from nonebot_plugin_last_seen import __main__ as module
    from nonebot_plugin_larkutils.models import MainAccountMapping
    from nonebot_plugin_last_seen.models import LastSeenRecord

    now = datetime.now()
    latest = now - timedelta(minutes=10)
    async with last_seen_db() as session:
        session.add(MainAccountMapping(user_id=OPENID, main_account=MAIN_ACCOUNT))
        session.add(
            LastSeenRecord(user_id=MAIN_ACCOUNT, session_id="global", last_seen=now - timedelta(hours=3)),
        )
        session.add(LastSeenRecord(user_id=OPENID, session_id="global", last_seen=latest))
        await session.commit()

    # 用主账号或原生 openid 查询都会汇总到同一主账号下的最新记录
    assert await module.get_last_seen(MAIN_ACCOUNT, "global") == latest
    assert await module.get_last_seen(OPENID, "global") == latest


@pytest.mark.asyncio
async def test_get_last_seen_returns_previous_before_online_window(last_seen_db) -> None:
    """最新活跃在 5 分钟内时，返回所有平台账号里早于在线窗口的上一次活跃时间"""
    from nonebot_plugin_last_seen import __main__ as module
    from nonebot_plugin_larkutils.models import MainAccountMapping
    from nonebot_plugin_last_seen.models import LastSeenRecord

    now = datetime.now()
    previous = now - timedelta(minutes=10)
    async with last_seen_db() as session:
        session.add(MainAccountMapping(user_id=OPENID, main_account=MAIN_ACCOUNT))
        session.add(LastSeenRecord(user_id=MAIN_ACCOUNT, session_id="global", last_seen=previous))
        session.add(
            LastSeenRecord(
                user_id=OPENID,
                session_id="global",
                last_seen=now - timedelta(minutes=1),
                previous_last_seen=now - timedelta(hours=2),
            ),
        )
        await session.commit()

    assert await module.get_last_seen(MAIN_ACCOUNT, "global") == previous


@pytest.mark.asyncio
async def test_last_seen_entries_map_aggregates_by_main_account(last_seen_db) -> None:
    from nonebot_plugin_last_seen.query import get_last_seen_entries, get_last_seen_map
    from nonebot_plugin_larkutils.models import MainAccountMapping
    from nonebot_plugin_last_seen.models import LastSeenRecord

    now = datetime.now()
    latest = now - timedelta(minutes=5)
    async with last_seen_db() as session:
        session.add(MainAccountMapping(user_id=OPENID, main_account=MAIN_ACCOUNT))
        session.add(
            LastSeenRecord(user_id=MAIN_ACCOUNT, session_id="global", last_seen=now - timedelta(hours=1)),
        )
        session.add(LastSeenRecord(user_id=OPENID, session_id="global", last_seen=latest))
        session.add(LastSeenRecord(user_id="other-user", session_id="global", last_seen=now - timedelta(days=1)))
        await session.commit()

    async with last_seen_db() as session:
        entries = await get_last_seen_entries(session, "global")
        last_seen_map = await get_last_seen_map(session, "global")

    assert {(entry.platform_user_id, entry.main_account) for entry in entries} == {
        (MAIN_ACCOUNT, MAIN_ACCOUNT),
        (OPENID, MAIN_ACCOUNT),
        ("other-user", "other-user"),
    }
    assert last_seen_map == {MAIN_ACCOUNT: latest, "other-user": now - timedelta(days=1)}
