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

"""Chat 轻量按日聚合统计（面向年度报告长期埋点）。

所有写入都在外层吞掉异常并仅打 debug/warning 日志，确保统计逻辑绝不影响正常聊天流程。
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime
from typing import Optional

from nonebot.log import logger
from nonebot_plugin_orm import get_session

from ..models import ChatUserDailyStat

_KEY_LOCKS: dict[tuple[str, date, bool], asyncio.Lock] = {}


def _get_lock(user_id: str, stat_date: date, is_private: bool) -> asyncio.Lock:
    key = (user_id, stat_date, is_private)
    lock = _KEY_LOCKS.get(key)
    if lock is None:
        # 避免跨多日运行无限增长：只淘汰早于今天的旧日期锁，不在锁释放/唤醒窗口里
        # 删除仍可能被其他协程等待的当日锁（否则同一 key 可能出现两个并发持锁者）。
        if len(_KEY_LOCKS) > 4096:
            today = date.today()
            for old_key in [k for k in _KEY_LOCKS if k[1] < today]:
                _KEY_LOCKS.pop(old_key, None)
        lock = asyncio.Lock()
        _KEY_LOCKS[key] = lock
    return lock


def _load_count_dict(raw: str | None) -> dict[str, int]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {str(k): int(v) for k, v in parsed.items() if isinstance(v, (int, float))}
    except (json.JSONDecodeError, ValueError, TypeError):
        pass
    return {}


async def _increment_stat(
    user_id: str,
    *,
    is_private: bool,
    when: Optional[datetime] = None,
    user_msg_delta: int = 0,
    user_char_delta: int = 0,
    bot_reply_delta: int = 0,
    mention_delta: int = 0,
    rua_delta: int = 0,
    hour_hit: Optional[int] = None,
    tool_name: Optional[str] = None,
) -> None:
    if not user_id:
        return
    try:
        now = when or datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
        stat_date = now.date()
        lock = _get_lock(user_id, stat_date, is_private)
        async with lock:
            async with get_session() as db_session:
                row = await db_session.get(
                    ChatUserDailyStat,
                    {"user_id": user_id, "stat_date": stat_date, "is_private": is_private},
                )
                if row is None:
                    row = ChatUserDailyStat(
                        user_id=user_id,
                        stat_date=stat_date,
                        is_private=is_private,
                        user_msg_count=0,
                        user_char_count=0,
                        bot_reply_count=0,
                        mention_count=0,
                        rua_count=0,
                        hour_counts="{}",
                        tool_counts="{}",
                    )
                    db_session.add(row)
                row.user_msg_count = (row.user_msg_count or 0) + user_msg_delta
                row.user_char_count = (row.user_char_count or 0) + user_char_delta
                row.bot_reply_count = (row.bot_reply_count or 0) + bot_reply_delta
                row.mention_count = (row.mention_count or 0) + mention_delta
                row.rua_count = (row.rua_count or 0) + rua_delta
                if hour_hit is not None and 0 <= hour_hit <= 23:
                    hours = _load_count_dict(row.hour_counts)
                    key = str(hour_hit)
                    hours[key] = hours.get(key, 0) + 1
                    row.hour_counts = json.dumps(hours, ensure_ascii=False, sort_keys=True)
                if tool_name:
                    tools = _load_count_dict(row.tool_counts)
                    tools[tool_name] = tools.get(tool_name, 0) + 1
                    row.tool_counts = json.dumps(tools, ensure_ascii=False, sort_keys=True)
                await db_session.commit()
    except Exception as e:
        logger.debug(f"[ChatDailyStats] 记录用户 {user_id} 的每日统计失败（已忽略）: {e}")


async def record_user_chat_message(
    user_id: str,
    *,
    is_private: bool,
    char_count: int,
    mentioned: bool = False,
    when: Optional[datetime] = None,
) -> None:
    """记录用户在 Chat 会话中发送的一条消息。"""
    now = when or datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
    await _increment_stat(
        user_id,
        is_private=is_private,
        when=now,
        user_msg_delta=1,
        user_char_delta=max(0, char_count),
        mention_delta=1 if mentioned else 0,
        hour_hit=now.hour,
    )


async def record_bot_chat_reply(
    user_id: str,
    *,
    is_private: bool,
    when: Optional[datetime] = None,
) -> None:
    """记录 Moonlark 向用户发送的一次 Chat 回复。"""
    await _increment_stat(
        user_id,
        is_private=is_private,
        when=when,
        bot_reply_delta=1,
    )


async def record_chat_tool_call(
    user_id: str,
    tool_name: str,
    *,
    is_private: bool,
    when: Optional[datetime] = None,
) -> None:
    """记录 Moonlark 在 Chat 中为用户触发的一次工具调用。"""
    if not tool_name:
        return
    await _increment_stat(
        user_id,
        is_private=is_private,
        when=when,
        tool_name=tool_name,
    )


async def record_chat_rua(
    user_id: str,
    *,
    is_private: bool,
    when: Optional[datetime] = None,
) -> None:
    """记录用户触发的一次 /rua 互动。"""
    now = when or datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
    await _increment_stat(
        user_id,
        is_private=is_private,
        when=now,
        rua_delta=1,
        hour_hit=now.hour,
    )
