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

"""QQ 官方 Bot 群聊信息与群成员缓存。

QQ 开放平台提供的群信息接口（``/v2/groups/{group_openid}/info``）只对白名单机器人
开放，所以这里把群信息缓存到数据库并对外提供只读查询接口。群成员列表不再调用
``/v2/groups/{group_openid}/members``，改为按 ``nonebot_plugin_last_seen`` 的记录：
近 14 天在本群发过言的群员视为本群成员。

本插件从 ``nonebot_plugin_larkuser`` 中独立出来，方便 ``everyday_wife``、``chat``、
``message_summary`` 等其他插件直接引用，而不必依赖整个用户系统。
"""

from nonebot import require
from nonebot.plugin import PluginMetadata

from .config import Config

__plugin_meta__ = PluginMetadata(
    name="nonebot_plugin_qq_group",
    description="QQ 官方 Bot 群聊信息与群成员列表缓存",
    usage="",
    config=Config,
)

require("nonebot_plugin_orm")
require("nonebot_plugin_larkuser")
require("nonebot_plugin_larkutils")
require("nonebot_plugin_last_seen")
require("nonebot_plugin_apscheduler")

# 导入 sync 以注册群消息监听与周期性同步任务
from . import sync as sync
from .cache import (
    NICK_SOURCE_GROUP_MEMBER,
    NICK_SOURCE_KEY,
    ensure_group_known,
    ensure_group_members,
    fill_user_nicknames,
    get_cached_group_members,
    get_group_member,
    get_group_member_ids,
    get_group_member_nickname_map,
    get_group_name,
    get_group_record,
    get_qq_bot,
    refresh_group_info,
    refresh_group_members,
    remember_group,
    request_group_sync,
    sync_all_groups,
)
from .client import (
    QQGroupAPIError,
    QQGroupPermissionError,
    QQGroupRateLimitError,
    fetch_group_info,
)
from .fallback import fetch_group_members_from_last_seen
from .types import QQGroupInfo, QQGroupMemberInfo

__all__ = [
    "NICK_SOURCE_GROUP_MEMBER",
    "NICK_SOURCE_KEY",
    "QQGroupAPIError",
    "QQGroupInfo",
    "QQGroupMemberInfo",
    "QQGroupPermissionError",
    "QQGroupRateLimitError",
    "ensure_group_known",
    "ensure_group_members",
    "fetch_group_info",
    "fetch_group_members_from_last_seen",
    "fill_user_nicknames",
    "get_cached_group_members",
    "get_group_member",
    "get_group_member_ids",
    "get_group_member_nickname_map",
    "get_group_name",
    "get_group_record",
    "get_qq_bot",
    "refresh_group_info",
    "refresh_group_members",
    "remember_group",
    "request_group_sync",
    "sync",
    "sync_all_groups",
]
