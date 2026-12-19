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

"""Chat 群公告缓存。

这是一个独立于群管理开关的会话级功能（默认关闭）。开启后通过
``/chat announcement refresh`` 或在开启时拉取群公告，交给模型总结后写入
``ChatGroup.announcement_cache``；会话初始化（或刷新）meta 消息时，如果功能开启
且存在缓存，就把摘要注入 meta。

两侧适配器的公告来源不同：

- OneBot V11：调用 ``get_group_notice`` / ``_get_group_notice``（不同实现命名不同）；
- QQ 官方适配器：调用 ``GET /v2/groups/{group_openid}/announces``（适配器尚未封装，
  这里按开放平台接口直接请求，分页拉取直到结束）。

同一群绑定 OneBot 11 与 QQ 官方 Bot 时，若当前适配器无法获取公告，会通过
``GroupBind`` 找到同一群的另一个在线 Bot 作为兜底，避免切换适配器后功能失效。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

from nonebot import get_bots, logger
from nonebot.adapters.onebot.v11 import Bot as OB11Bot
from nonebot.adapters.qq import Bot as QQBot
from nonebot.drivers import Request
from nonebot_plugin_openai import fetch_message, generate_message, get_message
from nonebot_plugin_orm import get_session
from sqlalchemy import select

from ..models import ChatGroup

if TYPE_CHECKING:
    from nonebot.adapters import Bot

# 单次刷新最多翻页次数，防止异常游标导致死循环
ANNOUNCE_PAGE_LIMIT = 50
# 每页公告数量（服务端默认 10，最大 50）
ANNOUNCE_PAGE_SIZE = 50


class GroupAnnouncementError(Exception):
    """拉取群公告失败"""


def _to_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


async def _fetch_ob11_announcements(bot: OB11Bot, group_id: str) -> list[Any]:
    group_number = _to_int(group_id)
    if group_number is None:
        raise GroupAnnouncementError(f"无效的 OneBot 群号：{group_id}")
    last_error: Optional[Exception] = None
    # NapCat / go-cqhttp 使用 _get_group_notice，部分实现使用 get_group_notice
    for api_name in ("_get_group_notice", "get_group_notice"):
        try:
            data = await bot.call_api(api_name, group_id=group_number)
        except Exception as e:
            last_error = e
            continue
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ("notices", "announcements", "data", "list"):
                if isinstance(data.get(key), list):
                    return data[key]
            if any(key in data for key in ("notice_id", "message", "content", "text")):
                return [data]
            return []
        return []
    raise GroupAnnouncementError(f"获取 OneBot 群公告失败：{last_error}")


async def _fetch_qq_announcements(bot: QQBot, group_openid: str) -> list[Any]:
    """按 QQ 开放平台接口分页拉取群公告列表"""
    announces: list[Any] = []
    cursor = ""
    seen_cursors: set[str] = set()
    for _ in range(ANNOUNCE_PAGE_LIMIT):
        request = Request(
            "GET",
            bot.adapter.get_api_base().joinpath("v2", "groups", group_openid, "announces"),
            params={"cursor": cursor, "limit": ANNOUNCE_PAGE_SIZE},
            timeout=30,
        )
        request.headers.update(await bot.get_authorization_header())
        try:
            response = await bot.adapter.request(request)
        except Exception as e:
            raise GroupAnnouncementError(f"请求 QQ 群公告接口失败：{e}") from e
        body: Any = None
        if response.content:
            try:
                body = json.loads(response.content)
            except (json.JSONDecodeError, TypeError):
                body = None
        if not 200 <= response.status_code < 300:
            message = body.get("message") if isinstance(body, dict) else response.content
            code = body.get("code") if isinstance(body, dict) else None
            raise GroupAnnouncementError(f"QQ 群公告接口返回 {response.status_code}（{code}）：{message}")
        if isinstance(body, dict) and body.get("code") not in (None, 0):
            raise GroupAnnouncementError(f"QQ 群公告接口返回错误 {body.get('code')}：{body.get('message')}")
        if not isinstance(body, dict):
            break
        page = body.get("announces")
        if isinstance(page, list):
            announces.extend(page)
        next_cursor = str(body.get("next_cursor") or "")
        if not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return announces


async def _get_bound_group_ids(group_id: str, bot: Bot) -> tuple[Optional[str], Optional[str]]:
    """返回绑定记录中的 ``(qq群号, group_openid)``"""
    try:
        from nonebot_plugin_bots.models import GroupBind
    except ImportError:
        return None, None
    try:
        async with get_session() as db_session:
            if isinstance(bot, OB11Bot):
                bind = await db_session.scalar(
                    select(GroupBind).where(GroupBind.group_qq_number == str(group_id)),
                )
            else:
                bind = await db_session.scalar(
                    select(GroupBind).where(GroupBind.group_openid == str(group_id)),
                )
    except Exception as e:
        logger.debug(f"[Chat] 查询群绑定失败: {e}")
        return None, None
    if bind is None:
        return None, None
    return bind.group_qq_number, bind.group_openid


def _find_bound_bot(bind_group_id: Optional[str], bot_type: type[Bot]) -> Optional[Bot]:
    if not bind_group_id:
        return None
    for bot in get_bots().values():
        if isinstance(bot, bot_type):
            return bot
    return None


async def fetch_group_announcements(bot: Bot, group_id: str) -> list[Any]:
    """获取群公告列表；当前适配器失败时尝试同群绑定的另一个适配器"""
    group_id = str(group_id).removeprefix("qq_")
    if isinstance(bot, OB11Bot):
        try:
            return await _fetch_ob11_announcements(bot, group_id)
        except Exception as e:
            _, group_openid = await _get_bound_group_ids(group_id, bot)
            qq_bot = _find_bound_bot(group_openid, QQBot)
            if qq_bot is not None and group_openid:
                try:
                    logger.info(f"[Chat] OneBot 获取群 {group_id} 公告失败，改用绑定的 QQ 官方 Bot 获取")
                    return await _fetch_qq_announcements(qq_bot, group_openid)  # type: ignore[arg-type]
                except Exception as fallback_error:
                    logger.debug(f"[Chat] QQ 官方 Bot 兜底获取群公告也失败: {fallback_error}")
            if isinstance(e, GroupAnnouncementError):
                raise
            raise GroupAnnouncementError(f"获取群公告失败：{e}") from e
    if isinstance(bot, QQBot):
        try:
            return await _fetch_qq_announcements(bot, group_id)
        except Exception as e:
            qq_number, group_openid = await _get_bound_group_ids(group_id, bot)
            ob11_bot = _find_bound_bot(qq_number, OB11Bot)
            if ob11_bot is not None and qq_number:
                try:
                    logger.info(f"[Chat] QQ 官方 Bot 获取群 {group_id} 公告失败，改用绑定的 OneBot 11 Bot 获取")
                    return await _fetch_ob11_announcements(ob11_bot, qq_number)  # type: ignore[arg-type]
                except Exception as fallback_error:
                    logger.debug(f"[Chat] OneBot 11 Bot 兜底获取群公告也失败: {fallback_error}")
            if isinstance(e, GroupAnnouncementError):
                raise
            raise GroupAnnouncementError(f"获取群公告失败：{e}") from e
    raise GroupAnnouncementError("当前平台不支持获取群公告")


def _format_publish_time(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")  # ruff: ignore[call-datetime-fromtimestamp]
        except (OverflowError, OSError, ValueError):
            return str(value)
    return str(value)


def format_group_announcements(announcements: list[Any]) -> str:
    """把两个适配器的群公告结构整理成用于总结与缓存的文本"""
    entries: list[str] = []
    for item in announcements:
        if not isinstance(item, dict):
            if str(item).strip():
                entries.append(str(item).strip())
            continue
        type_name = str(item.get("type") or "").lower()
        if type_name == "instruction":
            label = "入群须知"
        elif type_name == "announcement":
            label = "群公告"
        else:
            label = "群公告"
        pinned = bool(item.get("pinned"))
        publish_time = _format_publish_time(item.get("publish_time"))
        publisher = (
            item.get("publisher_name")
            or item.get("sender_name")
            or item.get("publisher_openid")
            or item.get("sender_id")
            or ""
        )
        message = item.get("message")
        images: list[Any] = []
        if isinstance(message, dict):
            text = message.get("text") or message.get("content") or ""
            image_value = message.get("images") or message.get("image") or []
            if isinstance(image_value, list):
                images = image_value
            elif image_value:
                images = [image_value]
        elif isinstance(message, str):
            text = message
        else:
            text = item.get("content") or item.get("text") or ""
            image_value = item.get("images") or []
            if isinstance(image_value, list):
                images = image_value
            elif image_value:
                images = [image_value]
        text = str(text or "").strip()
        if not text and not images:
            continue
        meta_parts = [
            part
            for part in (
                f"发布人：{publisher}" if publisher else "",
                f"时间：{publish_time}" if publish_time else "",
                "置顶" if pinned else "",
            )
            if part
        ]
        header = f"【{label}】"
        if meta_parts:
            header += "（" + "，".join(meta_parts) + "）"
        body = text
        if images:
            body += ("\n" if body else "") + f"[含 {len(images)} 张图片]"
        entries.append(f"{len(entries) + 1}. {header}\n{body}")
    return "\n\n".join(entries)


async def summarize_group_announcements(raw_text: str) -> str:
    """调用模型把拉取到的群公告整理成简洁摘要"""
    if not raw_text.strip():
        return ""
    messages = [
        await get_message("system", "group_announcement_summary.md.jinja"),
        generate_message(raw_text, "user"),
    ]
    summary = await fetch_message(
        messages=messages,
        identify="Group Announcement Summary",
        reasoning_effort="low",
    )
    return str(summary or "").strip()


async def save_announcement_cache(session_id: str, summary: str) -> None:
    async with get_session() as db_session:
        group = await db_session.get(ChatGroup, {"group_id": session_id})
        if group is None:
            group = ChatGroup(group_id=session_id, enabled=False, announcement_cache=summary)
            db_session.add(group)
        else:
            group.announcement_cache = summary
        await db_session.commit()


async def refresh_group_announcement_cache(session_id: str, bot: Bot, group_id: str) -> str:
    """拉取群公告、总结并保存到会话缓存，返回摘要（没有公告时缓存为空串）"""
    announcements = await fetch_group_announcements(bot, group_id)
    if not announcements:
        await save_announcement_cache(session_id, "")
        return ""
    raw_text = format_group_announcements(announcements)
    if not raw_text.strip():
        await save_announcement_cache(session_id, "")
        return ""
    summary = await summarize_group_announcements(raw_text)
    await save_announcement_cache(session_id, summary)
    return summary


async def get_announcement_meta_text(session_id: str) -> Optional[str]:
    """获取应注入 meta 的群公告摘要（功能开启且缓存非空时）"""
    if not session_id:
        return None
    try:
        async with get_session() as db_session:
            group = await db_session.get(ChatGroup, {"group_id": session_id})
            if group is None or not group.announcement_enabled:
                return None
            cache = (group.announcement_cache or "").strip()
            return cache or None
    except Exception as e:
        logger.debug(f"[Chat] 读取群 {session_id} 的群公告缓存失败: {e}")
        return None
