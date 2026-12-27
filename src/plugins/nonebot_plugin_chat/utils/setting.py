"""Chat 设置面板的权限检查与 QQ 官方 Markdown 组件辅助。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot.adapters.onebot.v11 import Bot as OB11Bot
from nonebot.adapters.qq import Bot as QQBot
from nonebot.log import logger
from nonebot_plugin_larkutils.escape import escape_cmd_input
from nonebot_plugin_qq_group import ensure_group_members, get_group_member

from .proactive import PROACTIVE_TIERS

if TYPE_CHECKING:
    from nonebot.adapters import Bot, Event

GROUP_SETTINGS = ("switch", "mode", "enhance")
PRIVATE_SETTINGS = ("switch", "stream", "gal_mode", "proactive")
SETTING_OPTIONS: dict[str, tuple[str, ...]] = {
    "switch": ("on", "off"),
    "mode": ("passionate", "standard", "silent"),
    "enhance": ("on", "off"),
    "stream": ("on", "off"),
    "gal_mode": ("on", "off"),
    "proactive": PROACTIVE_TIERS,
}


def build_setting_option_command(key: str, option: str) -> str:
    """生成切换某个设置项选项时发送的指令（不含命令前缀）。"""
    if key == "switch":
        return f"chat {option}"
    if key == "mode":
        return f"chat mode {option}"
    if key == "enhance":
        return f"chat enhance {option}"
    if key == "stream":
        return f"chat stream {option}"
    if key == "gal_mode":
        return f"gal-mode {option}"
    if key == "proactive":
        return f"chat proactive {option}"
    raise KeyError(key)


def build_cmd_input(command: str, show: str) -> str:
    """生成 QQ 官方 Markdown 的 ``<qqbot-cmd-input>`` 指令组件。"""
    return (
        f'<qqbot-cmd-input text="{escape_cmd_input(command)}" ' f'show="{escape_cmd_input(show)}" reference="false" />'
    )


async def is_group_manager(bot: Bot, event: Event) -> bool:
    """判断群聊消息发送者是否为管理员或群主。

    OneBot 直接读事件里的 ``sender.role``，拿不到时再查群成员信息；QQ 官方
    适配器的群事件不带身份角色，改查群成员缓存（缺失时同步一次），
    并用事件里的成员 openid 而非主账号 ID。
    """
    if isinstance(bot, OB11Bot):
        sender = getattr(event, "sender", None)
        role = getattr(sender, "role", None)
        if role in ("admin", "owner"):
            return True
        if role:
            return False
        group_id = getattr(event, "group_id", None)
        if group_id is None:
            return False
        try:
            user_id = event.get_user_id()
            member_info = await bot.get_group_member_info(group_id=int(group_id), user_id=int(user_id))
        except Exception as e:
            logger.debug(f"获取 OneBot 群成员信息失败，无法判断管理权限: {e}")
            return False
        return member_info.get("role") in ("admin", "owner")
    if isinstance(bot, QQBot):
        group_openid = getattr(event, "group_openid", None)
        if not isinstance(group_openid, str) or not group_openid:
            return False
        try:
            member_openid = event.get_user_id()
        except (ValueError, NotImplementedError):
            return False
        try:
            member = await get_group_member(group_openid, member_openid)
            if member is None:
                members = await ensure_group_members(bot, group_openid)
                member = next((item for item in members if item.member_openid == member_openid), None)
        except Exception as e:
            logger.debug(f"获取 QQ 官方群成员信息失败，无法判断管理权限: {e}")
            return False
        return member is not None and member.role in ("admin", "owner")
    return False
