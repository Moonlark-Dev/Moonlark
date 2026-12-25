#  Moonlark - A new ChatBot
#  Copyright (C) 2026  Moonlark Development Team
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as published
#  by the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.
#
#  You should have received a copy of the GNU Affero General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.
# ##############################################################################

"""从 lastseen 的群活跃记录还原 QQ 群成员列表。

QQ 开放平台的群成员列表接口只对白名单机器人开放，这里不再调用它。群成员改为按
``nonebot_plugin_last_seen`` 记录判定：近 14 天在群会话里说过话（即
``LastSeenRecord`` 中存在该群 ``session_id``、且 ``last_seen`` 落在 14 天内的
记录）的用户视为本群成员。

实现说明：

- QQ 官方群聊的会话 ID 是 ``qq_{group_openid}``，历史 / 其他写入方可能不带前缀，
  两种都兼容；
- ``LastSeenRecord.user_id`` 是 ``get_user_id()`` 归一化后的 Moonlark 主账号 ID
  （绑定了 OneBot 的 QQ 号），而群成员列表需要 QQ 官方适配器的 ``member_openid``：
  近期群消息的 ``GroupMessage.platform_user_id`` 优先，更早的记录再通过
  ``MainAccountMapping`` 反查子账号（优先非纯数字的 openid 候选），都没有映射时
  保留原 ID（未绑定用户写入 lastseen 的就是 openid）；
- 昵称优先取主账号 / openid 在 Moonlark 里的昵称，缺失时回退到近期群消息的发送者
  昵称；
- ``nonebot_plugin_last_seen`` 与 ``nonebot_plugin_message_summary`` 都按需延迟导入：
  未加载 lastseen 时返回空列表，未加载 message_summary 时只少了近期昵称 / 原生 ID
  的补充信息，仍能用主账号映射还原成员。
"""

from datetime import datetime, timedelta
from typing import Optional, Sequence

from nonebot import logger
from nonebot_plugin_larkuser.models import GuestUser, UserData
from nonebot_plugin_larkutils.models import MainAccountMapping
from nonebot_plugin_orm import get_session
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .types import QQGroupMemberInfo

# 近 14 天在本群说过话的用户视为本群群员
LAST_SEEN_MEMBER_DAYS = 14
# QQ 官方 Bot 的群会话 ID 前缀，与 nonebot_plugin_session / larkutils.get_group_id 一致
QQ_GROUP_ID_PREFIX = "qq_"
# 单次 SQL IN 查询的元素上限（兼容 SQLite 的变量数限制）
_SQL_CHUNK_SIZE = 200


def _load_last_seen_model() -> Optional[type]:
    """延迟获取 last_seen 的 ``LastSeenRecord`` 模型。"""
    try:
        from nonebot_plugin_last_seen.models import LastSeenRecord
    except ImportError:
        logger.debug("[qq_group] 未加载 last_seen 插件，无法从活跃记录还原群成员")
        return None
    return LastSeenRecord


def _load_group_message_model() -> Optional[type]:
    """延迟获取 Message Summary 的 ``GroupMessage`` 模型（用于补充原生 ID 与昵称）。"""
    try:
        from nonebot_plugin_message_summary.models import GroupMessage
    except ImportError:
        logger.debug("[qq_group] 未加载 message_summary 插件，跳过近期群消息补充信息")
        return None
    return GroupMessage


def _chunks(items: Sequence[str], size: int = _SQL_CHUNK_SIZE) -> list[Sequence[str]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _group_ids(group_openid: str) -> tuple[str, ...]:
    return (f"{QQ_GROUP_ID_PREFIX}{group_openid}", group_openid)


def _is_openid_like(value: str) -> bool:
    """QQ 官方 openid 是非纯数字字符串；QQ 号是纯数字，用来挑出可用的子账号 openid。"""
    return bool(value) and not value.isdigit()


def _resolve_member_openid(
    user_id: str,
    recent_platform_ids: dict[str, str],
    subaccounts: dict[str, list[str]],
) -> str:
    """把 lastseen 里的主账号 ID 还原成 QQ 官方适配器的 ``member_openid``。"""
    if platform_id := recent_platform_ids.get(user_id):
        return platform_id
    candidates = [sub for sub in subaccounts.get(user_id, []) if _is_openid_like(sub)]
    if candidates:
        return min(candidates)
    return user_id


async def _load_recent_message_info(
    session: AsyncSession,
    group_message_model: type,
    group_ids: tuple[str, ...],
    user_ids: Sequence[str],
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """从近期群消息里提取「主账号 -> platform_user_id」与最近一条消息的发送者昵称。"""
    group_message = group_message_model
    platform_ids: dict[str, str] = {}
    platform_nicknames: dict[str, str] = {}
    user_nicknames: dict[str, str] = {}
    for chunk in _chunks(list(dict.fromkeys(user_ids))):
        rows = await session.execute(
            select(group_message.user_id, group_message.platform_user_id, group_message.sender_nickname)
            .where(group_message.group_id.in_(group_ids))
            .where(group_message.user_id.in_(chunk))
            .order_by(group_message.id_.desc()),
        )
        for raw_user_id, raw_platform_id, raw_nickname in rows:
            user_id = str(raw_user_id) if raw_user_id is not None else ""
            platform_id = str(raw_platform_id) if raw_platform_id else ""
            nickname = str(raw_nickname) if raw_nickname else ""
            if user_id and platform_id and user_id not in platform_ids:
                platform_ids[user_id] = platform_id
            if platform_id and nickname and platform_id not in platform_nicknames:
                platform_nicknames[platform_id] = nickname
            if user_id and nickname and user_id not in user_nicknames:
                user_nicknames[user_id] = nickname
    return platform_ids, platform_nicknames, user_nicknames


async def _load_subaccounts(session: AsyncSession, user_ids: Sequence[str]) -> dict[str, list[str]]:
    """反查主账号绑定的子账号列表（QQ 官方 openid 在映射表里是子账号）。"""
    subaccounts: dict[str, list[str]] = {}
    for chunk in _chunks(list(dict.fromkeys(user_ids))):
        rows = await session.execute(
            select(MainAccountMapping.main_account, MainAccountMapping.user_id)
            .where(MainAccountMapping.main_account.in_(chunk))
            .order_by(MainAccountMapping.user_id),
        )
        for raw_main_account, raw_sub_account in rows:
            if not raw_main_account or not raw_sub_account:
                continue
            main_account = str(raw_main_account)
            sub_account = str(raw_sub_account)
            if sub_account != main_account:
                subaccounts.setdefault(main_account, []).append(sub_account)
    return subaccounts


async def _load_nicknames(
    session: AsyncSession,
    user_ids: Sequence[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """批量读取 Moonlark 用户昵称：已注册用户（``UserData``）与游客（``GuestUser``）分开返回。"""
    user_nicknames: dict[str, str] = {}
    guest_nicknames: dict[str, str] = {}
    for chunk in _chunks(list(dict.fromkeys(user_ids))):
        guest_rows = await session.execute(
            select(GuestUser.user_id, GuestUser.nickname).where(GuestUser.user_id.in_(chunk)),
        )
        guest_nicknames.update(
            {str(user_id): str(nickname) for user_id, nickname in guest_rows if user_id and nickname}
        )
        user_rows = await session.execute(
            select(UserData.user_id, UserData.nickname).where(UserData.user_id.in_(chunk)),
        )
        user_nicknames.update({str(user_id): str(nickname) for user_id, nickname in user_rows if user_id and nickname})
    return user_nicknames, guest_nicknames


async def _query_last_seen_members(last_seen_model: type, group_openid: str) -> list[QQGroupMemberInfo]:
    """按 lastseen 记录查询近 14 天在本群发过言的成员，并还原 openid 与昵称。"""
    last_seen_record = last_seen_model
    since = datetime.now() - timedelta(days=LAST_SEEN_MEMBER_DAYS)
    group_ids = _group_ids(group_openid)
    async with get_session() as session:
        rows = (
            await session.execute(
                select(last_seen_record.user_id, last_seen_record.last_seen)
                .where(last_seen_record.session_id.in_(group_ids))
                .where(last_seen_record.last_seen >= since)
                .order_by(last_seen_record.last_seen.desc(), last_seen_record.user_id),
            )
        ).all()
        active: list[tuple[str, datetime]] = []
        seen_users: set[str] = set()
        for raw_user_id, last_seen in rows:
            if raw_user_id is None:
                continue
            user_id = str(raw_user_id)
            if not user_id or user_id == "-1" or user_id in seen_users:
                continue
            seen_users.add(user_id)
            active.append((user_id, last_seen))
        if not active:
            return []

        user_ids = [user_id for user_id, _ in active]
        platform_ids: dict[str, str] = {}
        recent_platform_nicknames: dict[str, str] = {}
        recent_user_nicknames: dict[str, str] = {}
        group_message_model = _load_group_message_model()
        if group_message_model is not None:
            (
                platform_ids,
                recent_platform_nicknames,
                recent_user_nicknames,
            ) = await _load_recent_message_info(session, group_message_model, group_ids, user_ids)
        subaccounts = await _load_subaccounts(session, user_ids)

        resolved: list[tuple[str, str]] = []
        seen_members: set[str] = set()
        for user_id, _last_seen in active:
            member_openid = _resolve_member_openid(user_id, platform_ids, subaccounts)
            if member_openid in seen_members:
                continue
            seen_members.add(member_openid)
            resolved.append((user_id, member_openid))

        member_ids = [member_openid for _, member_openid in resolved]
        user_nicknames, guest_nicknames = await _load_nicknames(session, [*user_ids, *member_ids])

    members: list[QQGroupMemberInfo] = []
    for user_id, member_openid in resolved:
        nickname = (
            user_nicknames.get(user_id)
            or guest_nicknames.get(user_id)
            or user_nicknames.get(member_openid)
            or guest_nicknames.get(member_openid)
            or recent_platform_nicknames.get(member_openid)
            or recent_user_nicknames.get(user_id)
            or ""
        )
        members.append(QQGroupMemberInfo(member_openid=member_openid, nickname=nickname))
    return members


async def fetch_group_members_from_last_seen(group_openid: str) -> list[QQGroupMemberInfo]:
    """从 lastseen 的群活跃记录里还原一份群成员列表。

    返回按最近活跃时间倒序排列的成员（最近发言的在前）；last_seen 插件未加载、
    没有近 14 天记录或查询失败时返回空列表。
    """
    last_seen_model = _load_last_seen_model()
    if last_seen_model is None:
        return []
    try:
        return await _query_last_seen_members(last_seen_model, group_openid)
    except Exception as e:
        logger.warning(f"[qq_group] 从 lastseen 还原群 {group_openid} 成员失败: {e}")
        return []
