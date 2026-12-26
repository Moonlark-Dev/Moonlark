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

"""Chat 群管理功能（QQ 官方适配器与 OneBot V11 适配器）。

群管理开关按「会话」保存在 ``ChatGroup.admin_enabled``，Moonlark 是否为本群管理员
保存在 ``ChatGroup.is_admin``。两者都默认关闭/False，只有群聊中 Moonlark 是群主或
管理员且用户通过 ``/chat admin on`` 开启后，才允许撤回群成员消息、禁言和解禁成员。

适配器差异集中在这里：

- OneBot V11：群号是数字，成员 ID 是 QQ 号；禁言用 ``set_group_ban``（`duration=0`
  取消禁言），管理员角色通过 ``get_group_member_info`` 查询；
- QQ 官方适配器：群标识是 ``group_openid``，成员标识是 ``member_openid``；
  禁言用 ``set_group_members_mute`` 的 ``add`` / ``del``，管理员角色通过
  ``get_group_bot_state`` 查询。

两套协议同时在线并绑定了同一个群时，各自也只使用自己会话里保存的 bot 与群 ID，
不会把 OneBot 的群号/QQ 号传给 QQ 官方接口，反之亦然。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, Optional

from nonebot import logger
from nonebot.adapters.onebot.v11 import Bot as OB11Bot
from nonebot.adapters.qq import Bot as QQBot
from nonebot.adapters.qq.models import SetMemberMuteState
from nonebot_plugin_orm import get_session

from ..models import ChatGroup

if TYPE_CHECKING:
    from nonebot.adapters import Bot, Event

# 拥有群管理权限的角色
ADMIN_ROLES = ("admin", "owner")


def _get_field(value: Any, name: str) -> Any:
    """兼容 dict、pydantic 模型与 SimpleNamespace 的字段读取"""
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)


def get_adapter_group_id(session: Any) -> str:
    """取会话对应的适配器原始群 ID（OneBot 群号 / QQ group_openid）"""
    group_id = getattr(session, "adapter_group_id", None)
    if group_id:
        return str(group_id).removeprefix("qq_")
    target = getattr(session, "target", None)
    target_id = _get_field(target, "id")
    if target_id:
        return str(target_id).removeprefix("qq_")
    return str(getattr(session, "session_id", "")).removeprefix("qq_")


def get_group_id_from_event(event: Event, bot: Bot, session_id: str = "") -> str:
    """从事件里提取当前适配器使用的原始群 ID"""
    if isinstance(bot, OB11Bot):
        group_id = _get_field(event, "group_id")
        if group_id is not None:
            return str(group_id)
    if isinstance(bot, QQBot):
        group_openid = _get_field(event, "group_openid")
        if group_openid:
            return str(group_openid)
    group_id = _get_field(event, "group_id")
    if group_id:
        return str(group_id)
    return str(session_id).removeprefix("qq_")


def is_admin_role(role: Any) -> bool:
    return str(role or "").lower() in ADMIN_ROLES


async def fetch_bot_group_role(bot: Bot, group_id: str) -> Optional[str]:
    """查询 Moonlark 当前在群内的角色；接口不可用或失败时返回 ``None``"""
    group_id = str(group_id).removeprefix("qq_")
    if isinstance(bot, OB11Bot):
        try:
            info = await bot.get_group_member_info(
                group_id=int(group_id),
                user_id=int(bot.self_id),
            )
        except Exception as e:
            logger.debug(f"[Chat] 查询 OneBot 群 {group_id} 的机器人角色失败: {e}")
            return None
        role = _get_field(info, "role")
        return role if isinstance(role, str) and role else None
    if isinstance(bot, QQBot):
        try:
            state = await bot.get_group_bot_state(group_id=group_id)
        except Exception as e:
            logger.debug(f"[Chat] 查询 QQ 群 {group_id} 的机器人角色失败: {e}")
            return None
        role = _get_field(state, "member_role")
        return role if isinstance(role, str) and role else None
    return None


async def fetch_bot_admin_status(bot: Bot, group_id: str) -> bool:
    """Moonlark 当前是否为该群管理员（群主也视为拥有管理权限）"""
    return is_admin_role(await fetch_bot_group_role(bot, group_id))


async def set_group_admin_status(session_id: str, is_admin: bool) -> None:
    """把 Moonlark 的管理员状态写入数据库；不是管理员时自动关闭 admin 功能"""
    if not session_id:
        return
    try:
        async with get_session() as db_session:
            group = await db_session.get(ChatGroup, {"group_id": session_id})
            if group is None:
                return
            group.is_admin = bool(is_admin)
            if not is_admin and group.admin_enabled:
                group.admin_enabled = False
                logger.info(f"[Chat] Moonlark 不再是群 {session_id} 的管理员，已自动关闭群管理功能")
            await db_session.commit()
    except Exception as e:
        logger.debug(f"[Chat] 更新群 {session_id} 的机器人管理员状态失败: {e}")


async def refresh_group_admin_status(session_id: str, bot: Bot, group_id: Optional[str] = None) -> bool:
    """查询并落库 Moonlark 的管理员状态，返回是否为管理员"""
    if not session_id:
        return False
    if group_id is None:
        group_id = session_id.removeprefix("qq_")
    is_admin = await fetch_bot_admin_status(bot, group_id)
    await set_group_admin_status(session_id, is_admin)
    return is_admin


async def is_group_admin_feature_enabled(session_id: str) -> bool:
    """该会话的群管理功能是否已启用且 Moonlark 仍是管理员"""
    if not session_id:
        return False
    try:
        async with get_session() as db_session:
            group = await db_session.get(ChatGroup, {"group_id": session_id})
            if group is None:
                return False
            if not group.is_admin:
                if group.admin_enabled:
                    group.admin_enabled = False
                    logger.info(f"[Chat] 群 {session_id} 的 Moonlark 不是管理员，已自动关闭群管理功能")
                    await db_session.commit()
                return False
            return bool(group.admin_enabled)
    except Exception as e:
        # 测试环境或数据库暂不可用时按未启用处理
        logger.debug(f"[Chat] 读取群 {session_id} 的群管理开关失败: {e}")
        return False


async def is_group_operator(event: Event, bot: Bot, group_id: Optional[str] = None) -> bool:
    """发送者是否为群主或管理员（仅群聊事件）"""
    role = _get_field(getattr(event, "author", None), "member_role")
    if not isinstance(role, str):
        role = _get_field(getattr(event, "sender", None), "role")
    if isinstance(role, str) and role:
        return is_admin_role(role)

    # 事件里没有角色信息时回退到平台接口
    try:
        user_id = event.get_user_id()
    except (ValueError, NotImplementedError):
        return False
    if group_id is None:
        group_id = get_group_id_from_event(event, bot)
    group_id = str(group_id).removeprefix("qq_")
    if isinstance(bot, OB11Bot):
        try:
            info = await bot.get_group_member_info(group_id=int(group_id), user_id=int(user_id))
        except Exception as e:
            logger.debug(f"[Chat] 查询群 {group_id} 成员 {user_id} 的角色失败: {e}")
            return False
        return is_admin_role(_get_field(info, "role"))
    if isinstance(bot, QQBot):
        try:
            member = await bot.get_group_member(group_openid=group_id, member_openid=str(user_id))
        except Exception as e:
            logger.debug(f"[Chat] 查询 QQ 群 {group_id} 成员 {user_id} 的角色失败: {e}")
            return False
        return is_admin_role(_get_field(member, "member_role"))
    return False


async def mute_group_member(bot: Bot, group_id: str, member_id: str, duration_seconds: int) -> None:
    """按适配器禁言群成员，``duration_seconds`` 为禁言秒数"""
    group_id = str(group_id).removeprefix("qq_")
    duration_seconds = max(1, int(duration_seconds))
    if isinstance(bot, OB11Bot):
        await bot.set_group_ban(
            group_id=int(group_id),
            user_id=int(member_id),
            duration=duration_seconds,
        )
        return
    if isinstance(bot, QQBot):
        await bot.set_group_members_mute(
            group_id=group_id,
            members=[
                SetMemberMuteState(
                    op="add",
                    member_openid=str(member_id),
                    mute_expire_at=timedelta(seconds=duration_seconds),
                ),
            ],
        )
        return
    raise NotImplementedError("当前平台不支持禁言群成员")


async def unmute_group_member(bot: Bot, group_id: str, member_id: str) -> None:
    """按适配器解除群成员禁言"""
    group_id = str(group_id).removeprefix("qq_")
    if isinstance(bot, OB11Bot):
        await bot.set_group_ban(
            group_id=int(group_id),
            user_id=int(member_id),
            duration=0,
        )
        return
    if isinstance(bot, QQBot):
        await bot.set_group_members_mute(
            group_id=group_id,
            members=[SetMemberMuteState(op="del", member_openid=str(member_id))],
        )
        return
    raise NotImplementedError("当前平台不支持解除群成员禁言")
