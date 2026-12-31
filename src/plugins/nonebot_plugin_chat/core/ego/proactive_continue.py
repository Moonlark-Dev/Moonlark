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

"""主动私聊「继续聊」：提取最近聊过的内容并由 Decisions API 判断是否值得继续。

好友不久前刚和 Moonlark 聊了很多内容时，常规主动私聊会因为它刚私聊过（用户静默期）
而跳过。这里提供这类会话的统计与判定：从聊天上下文里取出最近的对话，交给
Decisions API 判断有没有必要顺着刚才的话题继续聊。是否发送、冷却与时段占用由
``ProactiveChatController`` 处理。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import re
from typing import Any, Literal, Optional

from nonebot import logger
from nonebot_plugin_orm import get_session
from sqlalchemy import func, select

from ...models import ChatContextMessage

# 统计「此前一段时间聊过较多内容」的时间窗口（小时）
CONTINUE_CHAT_WINDOW_HOURS = 3.0
# 窗口内至少需要的用户消息条数
CONTINUE_CHAT_MIN_USER_MESSAGES = 8
# 窗口内用户消息至少需要的内容长度（去掉空白后）
CONTINUE_CHAT_MIN_USER_CHARS = 120
# 提交给判定模型的对话最多保留的最近消息条数
CONTINUE_CHAT_EXCERPT_LIMIT = 30
# 单条消息提交给判定模型时的最大字符数
CONTINUE_CHAT_EXCERPT_MESSAGE_CHARS = 300
# 判定阈值：好感度展示值（get_display_fav，与好感等级同一套分界）>= 档位门槛时，
# 要求的最低「值得继续」概率。好感度越高判定越不保守，越低越保守。
CONTINUE_CHAT_THRESHOLD_TIERS = ((301, 0.50), (151, 0.65), (51, 0.80))

WHITESPACE_PATTERN = re.compile(r"\s+")

Speaker = Literal["user", "moonlark"]


@dataclass
class RecentConversation:
    """一位好友最近一段时间与 Moonlark 的私聊摘要"""

    session_key: str
    user_message_count: int
    user_char_count: int
    last_message_time: datetime
    # 最近一条用户消息的内容（可能是很短的应答）
    last_user_message: str
    # 最近一条有实质内容的用户消息，用于生成「继续聊」的主题提示
    topic_hint: str
    # 最近的对话片段：(说话人, 文本, 时间)
    excerpt: list[tuple[Speaker, str, datetime]]


def get_continue_chat_threshold(favorability: float) -> float:
    """根据好感度展示值（``get_display_fav``）返回「值得继续聊」所需的最低概率。

    好感度越低越保守（要求的概率越高）；低于最低档位时不允许继续聊，返回无限大。
    """
    for tier, threshold in CONTINUE_CHAT_THRESHOLD_TIERS:
        if favorability >= tier:
            return threshold
    return float("inf")


def _load_json(value: Optional[str]) -> Any:
    """尽量把数据库里存的 JSON 文本解析出来；不是 JSON 时返回原文"""
    if value is None:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _extract_text(row: ChatContextMessage) -> str:
    """取出一条会话消息的纯文本内容。

    优先读取 CachedMessage 里的原始 content（用户消息不带 additional_info）；
    没有 data 时再退回解析 content 列（字符串或多模态 text part 列表）。
    """
    data = _load_json(row.data)
    if isinstance(data, dict):
        content = data.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
    content = _load_json(row.content)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts).strip()
    return ""


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


async def get_recent_private_conversation(
    session_key: str,
    now: Optional[float] = None,
) -> Optional[RecentConversation]:
    """读取好友最近一段时间的私聊对话摘要

    只统计该会话最新一次上下文（context_index 最大）里、位于时间窗口内的真实
    聊天消息（用户消息与 Moonlark 已发出的回复），不含事件与提示类消息。
    """
    now_timestamp = now if now is not None else datetime.now().timestamp()
    cutoff = datetime.fromtimestamp(now_timestamp - CONTINUE_CHAT_WINDOW_HOURS * 3600)
    async with get_session() as db_session:
        max_index = await db_session.scalar(
            select(func.max(ChatContextMessage.context_index)).where(ChatContextMessage.session_id == session_key),
        )
        if max_index is None:
            return None
        rows = (
            await db_session.scalars(
                select(ChatContextMessage)
                .where(
                    ChatContextMessage.session_id == session_key,
                    ChatContextMessage.context_index == int(max_index),
                    ChatContextMessage.timestamp >= cutoff,
                )
                .order_by(ChatContextMessage.timestamp, ChatContextMessage.index),
            )
        ).all()

    user_messages: list[str] = []
    excerpt: list[tuple[Speaker, str, datetime]] = []
    last_real_message_time: Optional[datetime] = None
    for row in rows:
        if row.role == "user" and row.sub_type == "message" and not row.display_only:
            text = _extract_text(row)
            if not text:
                continue
            user_messages.append(text)
            last_real_message_time = row.timestamp
            excerpt.append(("user", _truncate(text, CONTINUE_CHAT_EXCERPT_MESSAGE_CHARS), row.timestamp))
        elif row.role == "assistant" and row.display_only:
            # 实际发送出去的回复（模型自己的思考与工具调用不算）
            text = _extract_text(row)
            if not text:
                continue
            last_real_message_time = row.timestamp
            excerpt.append(("moonlark", _truncate(text, CONTINUE_CHAT_EXCERPT_MESSAGE_CHARS), row.timestamp))

    if not user_messages:
        return None

    # 有实质内容的消息（太短的「嗯」「好」不适合作为话题提示）
    substantive = [message for message in user_messages if len(message) >= 10]
    return RecentConversation(
        session_key=session_key,
        user_message_count=len(user_messages),
        user_char_count=sum(len(WHITESPACE_PATTERN.sub("", message)) for message in user_messages),
        last_message_time=last_real_message_time or cutoff,
        last_user_message=user_messages[-1],
        topic_hint=substantive[-1] if substantive else user_messages[-1],
        excerpt=excerpt[-CONTINUE_CHAT_EXCERPT_LIMIT:],
    )


def has_enough_recent_chat(conversation: Optional[RecentConversation]) -> bool:
    """最近聊天是否达到「聊过较多内容」的判定门槛"""
    if conversation is None:
        return False
    return (
        conversation.user_message_count >= CONTINUE_CHAT_MIN_USER_MESSAGES
        and conversation.user_char_count >= CONTINUE_CHAT_MIN_USER_CHARS
    )


def build_continue_topic(conversation: RecentConversation) -> str:
    """为「继续聊」生成传给主动消息的主题提示"""
    hint = WHITESPACE_PATTERN.sub(" ", conversation.topic_hint).strip()
    if not hint:
        return "接着刚才的话题继续聊"
    if len(hint) > 80:
        hint = hint[:79] + "…"
    return f"接着刚才的话题继续聊（对方最近提到：{hint}）"


def build_continue_chat_state(
    conversation: RecentConversation,
    *,
    nickname: str,
    favorability: float,
    favorability_level: str,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """构造提交给 Decisions API 的 state"""
    current_time = now or datetime.now()
    lines = []
    for speaker, text, timestamp in conversation.excerpt:
        label = nickname if speaker == "user" else "Moonlark"
        lines.append(f"[{timestamp.strftime('%H:%M')}] {label}: {text}")
    return {
        "friend": {
            "nickname": nickname,
            "favorability": favorability,
            "favorability_level": favorability_level,
        },
        "recent_chat": "\n".join(lines),
        "current_time": current_time.strftime("%Y-%m-%d %H:%M:%S"),
    }


async def judge_continue_topic(
    conversation: RecentConversation,
    *,
    nickname: str,
    favorability: float,
    favorability_level: str,
    lang_str: str = "zh_hans",
    now: Optional[datetime] = None,
) -> bool:
    """用 Decisions API 判断这个话题有没有继续聊下去的必要

    ``favorability`` 是展示值（``get_display_fav``）：好感越高越不保守，好感越低要求越严格。
    Decisions API 不可用或回答无效时按「不继续」处理。
    """
    from nonebot_plugin_decision import NoulAnswer, ask, lang_ref, noul

    threshold = get_continue_chat_threshold(favorability)
    if threshold == float("inf"):
        return False

    state = build_continue_chat_state(
        conversation,
        nickname=nickname,
        favorability=favorability,
        favorability_level=favorability_level,
        now=now,
    )
    try:
        answers = await ask(
            state,
            {"continue_topic": noul(lang_ref("proactive_continue.instructions"))},
            lang_str=lang_str,
            identify="ProactiveChat - Continue",
        )
    except Exception as e:
        logger.warning(f"[ProactiveChat] 继续聊判定失败: {e}")
        return False

    answer = answers.get("continue_topic")
    if not isinstance(answer, NoulAnswer):
        return False
    return answer.noul >= threshold
