"""lastseen 查询辅助：按平台原生 ID 存储、按主账号汇总。

``LastSeenRecord.user_id`` 记录的是 ``event.get_user_id()``（QQ 官方适配器下是
openid，OneBot 下是 QQ 号），同一个 Moonlark 主账号可能同时留下多个平台账号的
记录（例如同时接过 OneBot 与 QQ 官方账号，或历史上按主账号写过的旧记录）。
查询时通过 ``MainAccountMapping`` 把平台账号归到主账号，再按 ``last_seen`` 取最新。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional, Sequence

from nonebot_plugin_larkutils.models import MainAccountMapping
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import LastSeenRecord

# 5 分钟内活跃视为当前在线，展示「上一次下线时间」
ONLINE_WINDOW = timedelta(seconds=300)
# 单次 SQL IN 查询的元素上限（兼容 SQLite 的变量数限制）
_SQL_CHUNK_SIZE = 200


@dataclass(frozen=True)
class LastSeenEntry:
    """一条按主账号归档后的 lastseen 记录（保留原始平台账号 ID）。"""

    platform_user_id: str
    main_account: str
    last_seen: datetime
    previous_last_seen: Optional[datetime] = None


def _chunks(items: Sequence[str], size: int = _SQL_CHUNK_SIZE) -> list[Sequence[str]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


async def resolve_main_accounts(session: AsyncSession, user_ids: Sequence[str]) -> dict[str, str]:
    """批量把平台账号 ID 映射成主账号，没有映射的保持原样。"""
    unique_ids = list(dict.fromkeys(str(user_id) for user_id in user_ids))
    resolved = {user_id: user_id for user_id in unique_ids}
    for chunk in _chunks(unique_ids):
        rows = await session.execute(
            select(MainAccountMapping.user_id, MainAccountMapping.main_account).where(
                MainAccountMapping.user_id.in_(chunk),
            ),
        )
        for raw_user_id, raw_main_account in rows:
            if raw_user_id is not None and raw_main_account is not None:
                resolved[str(raw_user_id)] = str(raw_main_account)
    return resolved


async def _get_related_account_ids(session: AsyncSession, user_id: str) -> list[str]:
    """主账号自身 + 它绑定的所有子账号（含旧数据里以主账号为键的记录）。"""
    main_account = (await resolve_main_accounts(session, [user_id])).get(str(user_id), str(user_id))
    sub_accounts = await session.scalars(
        select(MainAccountMapping.user_id).where(MainAccountMapping.main_account == main_account),
    )
    return list(dict.fromkeys([main_account, *(str(sub_account) for sub_account in sub_accounts)]))


async def _get_rows(
    session: AsyncSession,
    session_id: str,
    account_ids: Sequence[str],
) -> list[LastSeenRecord]:
    rows: list[LastSeenRecord] = []
    for chunk in _chunks(list(dict.fromkeys(account_ids))):
        result = await session.scalars(
            select(LastSeenRecord)
            .where(LastSeenRecord.session_id == session_id)
            .where(LastSeenRecord.user_id.in_(chunk)),
        )
        rows.extend(result.all())
    return rows


def _aggregate_last_seen(rows: Sequence[LastSeenRecord], now: Optional[datetime] = None) -> Optional[datetime]:
    """汇总多条平台记录：返回汇总后的「最后上线时间」。

    最近一次活跃在 5 分钟内时，沿用单条记录的语义返回“上一次下线时间”：取所有账号里
    早于当前在线窗口（5 分钟前）的最新一次记录（包括各行的 ``previous_last_seen``）。
    """
    if not rows:
        return None
    now = now or datetime.now()
    latest = max(rows, key=lambda row: row.last_seen)
    if (now - latest.last_seen) < ONLINE_WINDOW:
        cutoff = now - ONLINE_WINDOW
        previous = [
            timestamp
            for row in rows
            for timestamp in (row.previous_last_seen, row.last_seen)
            if timestamp is not None and timestamp <= cutoff
        ]
        if previous:
            return max(previous)
    return latest.last_seen


async def get_last_seen_for_user(session: AsyncSession, user_id: str, session_id: str) -> Optional[datetime]:
    """按主账号汇总该用户在所有平台账号上的最后上线时间。"""
    account_ids = await _get_related_account_ids(session, user_id)
    rows = await _get_rows(session, session_id, account_ids)
    return _aggregate_last_seen(rows)


async def get_latest_last_seen(session: AsyncSession, user_id: str, session_id: str) -> Optional[datetime]:
    """按主账号汇总该用户在所有平台账号上最近一次活跃的原始时间（不做在线态换算）。"""
    account_ids = await _get_related_account_ids(session, user_id)
    rows = await _get_rows(session, session_id, account_ids)
    if not rows:
        return None
    return max(row.last_seen for row in rows)


async def get_last_seen_entries(
    session: AsyncSession,
    session_id: str,
    *,
    since: Optional[datetime] = None,
) -> list[LastSeenEntry]:
    """读取一个会话的 lastseen 记录，并把每条记录归到主账号（按最近活跃倒序）。"""
    statement = select(LastSeenRecord).where(LastSeenRecord.session_id == session_id)
    if since is not None:
        statement = statement.where(LastSeenRecord.last_seen >= since)
    records = [record for record in await session.scalars(statement) if record.user_id]
    if not records:
        return []
    main_accounts = await resolve_main_accounts(session, [str(record.user_id) for record in records])
    entries = [
        LastSeenEntry(
            platform_user_id=str(record.user_id),
            main_account=main_accounts.get(str(record.user_id), str(record.user_id)),
            last_seen=record.last_seen,
            previous_last_seen=record.previous_last_seen,
        )
        for record in records
    ]
    entries.sort(key=lambda entry: (entry.last_seen, entry.platform_user_id), reverse=True)
    return entries


async def get_last_seen_map(session: AsyncSession, session_id: str) -> dict[str, datetime]:
    """按主账号汇总一个会话里每个用户最近一次活跃的原始时间。"""
    last_seen_map: dict[str, datetime] = {}
    for entry in await get_last_seen_entries(session, session_id):
        current = last_seen_map.get(entry.main_account)
        if current is None or entry.last_seen > current:
            last_seen_map[entry.main_account] = entry.last_seen
    return last_seen_map
