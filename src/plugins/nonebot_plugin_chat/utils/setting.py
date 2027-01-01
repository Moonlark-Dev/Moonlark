"""Chat 设置面板的权限检查与 QQ 官方 Markdown 组件辅助。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nonebot.adapters.onebot.v11 import Bot as OB11Bot
from nonebot.adapters.qq import Bot as QQBot
from nonebot_plugin_larkutils.escape import escape_cmd_input

from .group_admin import is_group_operator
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

    OneBot 直接读事件里的 ``sender.role``，QQ 官方适配器的群消息事件则自带
    ``author.member_role``；事件里拿不到角色时再回退到平台接口，统一走
    :func:`nonebot_plugin_chat.utils.group_admin.is_group_operator`。

    不要改读 ``nonebot_plugin_qq_group`` 的群成员缓存：那里的成员由 lastseen
    活跃记录生成，角色固定为 ``member``，无法区分管理员；群成员查询接口也只对
    白名单机器人开放，不能作为权限判断的数据来源。
    """
    if isinstance(bot, (OB11Bot, QQBot)):
        return await is_group_operator(event, bot)
    return False
