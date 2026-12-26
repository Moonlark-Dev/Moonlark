"""nonebot_plugin_message_summary 历史消息清理的并发安全回归测试。

覆盖：

- 只删除两天前的群消息，边界附近的记录保留；
- 清理在独立事务里按条件批量 DELETE，不再把待删除对象留在消息处理器的 session 里；
- MySQL / MariaDB 返回 1020（Record has changed since last read）时重开事务重试。

并发冲突在 SQLite 上无法稳定复现，因此这里直接让第一次 commit 抛出与生产环境相同的
OperationalError，验证 clean_recorded_message 会重开事务重试并最终成功。
"""

from collections.abc import AsyncGenerator, Callable
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

MessageSessionFactory = Callable[[], AsyncSession]


@pytest.fixture
async def message_db(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[MessageSessionFactory, None]:
    """建立 GroupMessage 的内存数据库，并把 matcher 的 get_session 指向它"""
    import nonebot_plugin_message_summary.matcher as matcher

    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(matcher.GroupMessage.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    monkeypatch.setattr(matcher, "get_session", lambda **_: factory())

    yield factory
    await engine.dispose()


def _mysql_operational_error(code: int, message: str) -> OperationalError:
    return OperationalError(
        "DELETE FROM nonebot_plugin_message_summary_groupmessage WHERE timestamp < ?",
        {},
        Exception(code, message),
    )


def _message(message: str, timestamp: datetime):
    from nonebot_plugin_message_summary.models import GroupMessage

    return GroupMessage(message=message, sender_nickname="u1", group_id="g1", timestamp=timestamp)


@pytest.mark.asyncio
async def test_clean_recorded_message_deletes_only_old_messages(message_db: MessageSessionFactory) -> None:
    """两天前的消息被清理，近期消息保留"""
    import nonebot_plugin_message_summary.matcher as matcher
    from nonebot_plugin_message_summary.models import GroupMessage

    now = datetime.now()
    async with message_db() as session:
        session.add_all(
            [
                _message("old", now - timedelta(days=3)),
                _message("edge", now - timedelta(days=1, hours=23)),
                _message("new", now - timedelta(hours=1)),
            ]
        )
        await session.commit()

    await matcher.clean_recorded_message()

    async with message_db() as session:
        remaining = list(await session.scalars(select(GroupMessage.message).order_by(GroupMessage.id_)))
    assert remaining == ["edge", "new"]


@pytest.mark.asyncio
async def test_clean_recorded_message_retries_on_checkread(
    message_db: MessageSessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """遇到 1020 时重开事务重试，而不是把异常抛给消息处理器"""
    import nonebot_plugin_message_summary.matcher as matcher
    from nonebot_plugin_message_summary.models import GroupMessage

    async with message_db() as session:
        session.add(_message("old", datetime.now() - timedelta(days=3)))
        await session.commit()

    original_commit = AsyncSession.commit
    attempts = 0

    async def flaky_commit(self: AsyncSession) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _mysql_operational_error(
                1020,
                "Record has changed since last read in table " "'nonebot_plugin_message_summary_groupmessage'",
            )
        await original_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", flaky_commit)

    await matcher.clean_recorded_message()
    assert attempts == 2

    async with message_db() as session:
        assert await session.scalar(select(GroupMessage.id_)) is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("message_db")
async def test_clean_recorded_message_raises_non_retryable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非并发冲突的错误照常抛出，不会被重试逻辑吞掉"""
    import nonebot_plugin_message_summary.matcher as matcher

    attempts = 0

    async def broken_commit(_self: AsyncSession) -> None:
        nonlocal attempts
        attempts += 1
        raise _mysql_operational_error(1048, "Column 'message' cannot be null")

    monkeypatch.setattr(AsyncSession, "commit", broken_commit)

    with pytest.raises(OperationalError):
        await matcher.clean_recorded_message()
    assert attempts == 1
