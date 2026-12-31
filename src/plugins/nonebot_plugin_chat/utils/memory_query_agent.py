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

"""query_memory 工具的异步执行后端

主模型调用 ``query_memory`` 时不直接等待检索结果：请求被转交给本模块的
:class:`MemoryQueryAgent` 在后台执行，完成后通过 ``trigger_mode="all"`` 的事件把整理
好的回复推送回当前会话（与 ``ask_ai`` 相同的异步汇报方式）。

Agent 初始化时会先收集一批候选上下文：

1. 当前时间；
2. 按普通聊天召回规则、以 ``query`` 作为上下文筛出的 note；
3. 查询文本包含 note 关键词索引命中的 note；
4. 各会话最近的 topic（带 session / context_id / block_id，去掉相似度过高的）；
5. 时间范围内（不传范围时按 5 天）的博客标题。

随后 Agent 可以自行调用工具补充信息：按关键词搜索 note、按 ID 读取博客、读取某个
block 的消息、搜索网络、查询某个会话在时间范围内的事件。初始上下文和工具都遵守
note 的私密规则：其他会话的私密 note 不会暴露给当前会话。
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any, Optional

from nonebot.log import logger
from nonebot_plugin_alconna import UniMessage
from nonebot_plugin_openai.utils.chat import MessageFetcher
from nonebot_plugin_openai.utils.functions import create_function_list
from nonebot_plugin_openai.utils.message import get_messages
from nonebot_plugin_orm import get_session
from sqlalchemy import func, select

from ..models import BlogPost, ChatContextMessage, Note, SessionEvent
from .note_manager import get_context_notes, note_matches_chat, normalize_note_type, parse_keywords
from .tools import web_search

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from .tool_manager import ToolManager

# 未指定查询范围时，博客默认回看的天数
DEFAULT_BLOG_RANGE_DAYS = 5
# 会话事件工具未指定日期范围时默认回看的天数（含今天）
DEFAULT_EVENT_QUERY_DAYS = 7
# 最近 topic 每个会话最多取多少条事件摘要
TOPIC_EVENTS_PER_SESSION = 2
# 最多列多少个会话的最近 topic
MAX_TOPIC_SESSIONS = 30
# 初始上下文里每个 topic 列表最多保留多少条
MAX_TOPICS = 40
# topic 文本相似度达到该值即视为重复
TOPIC_SIMILARITY_THRESHOLD = 0.8
# 初始上下文中每类 note 最多展示多少条
INITIAL_NOTE_LIMIT = 40
# 关键词搜索 note 最多返回多少条
NOTE_SEARCH_LIMIT = 20
# 单个 block 中每条消息最多展示多少字符
MAX_BLOCK_MESSAGE_CHARS = 2000
# 博客正文最多返回多少字符（避免单篇长文塞满 Agent 上下文）
MAX_BLOG_CONTENT_CHARS = 20000


def _now() -> datetime:
    """当前本地时间（与库中无时区 DateTime 口径一致）"""
    return datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]


def _parse_date(value: str) -> date:
    """解析 YYYY-MM-DD 日期（忽略后面的时间部分）"""
    return datetime.strptime(value.strip()[:10], "%Y-%m-%d").date()  # ruff: ignore[call-datetime-strptime-without-zone]


def _format_time(value: Optional[datetime]) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else "未知"


def _format_note(note: Note, *, include_context: bool = True) -> str:
    """把一条 note 渲染成带来源信息的文本"""
    created_time = (
        datetime.fromtimestamp(note.created_time, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
        if note.created_time
        else "未知"
    )
    parts = [f"[#{note.id}] 类型: {normalize_note_type(getattr(note, 'type', None))}"]
    subject = (getattr(note, "subject", "") or "").strip()
    if subject:
        parts.append(f"中心词: {subject}")
    keywords = (getattr(note, "keywords", "") or "").strip()
    if keywords:
        parts.append(f"关键词: {keywords}")
    if include_context:
        parts.append(f"会话: {note.context_id}")
    if getattr(note, "private", False):
        parts.append("私密")
    parts.append(f"创建于 {created_time}")
    if note.expire_time:
        parts.append(f"过期于 {note.expire_time.strftime('%Y-%m-%d %H:%M')}")
    return f"{' | '.join(parts)}\n{note.content}"


def _format_note_list(notes: list[Note], *, empty_text: str = "（无）") -> str:
    if not notes:
        return empty_text
    return "\n\n".join(_format_note(note) for note in notes)


def _normalize_topic(text: str) -> str:
    return "".join(str(text).split()).lower().strip("，。,.!?！？;；:：\"'“”‘’")


def topics_are_similar(left: str, right: str, threshold: float = TOPIC_SIMILARITY_THRESHOLD) -> bool:
    """判断两个 topic 是否相似度过高（用于去重）

    先比较归一化后的文本：完全相同、或短文本整体包含在长文本里（较短的至少有 2 个字）
    视为重复；否则用字符序列相似度比较，达到阈值也视为重复。
    """
    a = _normalize_topic(left)
    b = _normalize_topic(right)
    if not a or not b:
        return a == b
    if a == b:
        return True
    if min(len(a), len(b)) >= 2 and (a in b or b in a):
        return True
    return SequenceMatcher(None, a, b).ratio() >= threshold


def _content_text(content: Any) -> str:
    """把 OpenAI 消息 content（字符串或分段列表）拍平成纯文本"""
    if content is None:
        return ""
    if isinstance(content, str):
        stripped = content.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                return content
            if isinstance(parsed, list):
                joined = _join_content_parts(parsed)
                return joined or content
        return content
    if isinstance(content, list):
        return _join_content_parts(content)
    return json.dumps(content, ensure_ascii=False)


def _join_content_parts(parts: list[Any]) -> str:
    texts: list[str] = []
    for part in parts:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict):
            if part.get("type") == "text":
                texts.append(str(part.get("text", "")))
            elif part.get("type") == "image_url":
                texts.append("[图片]")
            elif "text" in part:
                texts.append(str(part.get("text", "")))
        else:
            text = getattr(part, "text", None)
            if isinstance(text, str):
                texts.append(text)
    return "\n".join(text for text in texts if text)


def _format_tool_calls(raw: Optional[str]) -> str:
    if not raw:
        return ""
    try:
        calls = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return ""
    if not isinstance(calls, list):
        return ""
    names: list[str] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        function = call.get("function")
        if isinstance(function, dict):
            name = str(function.get("name", "")).strip()
            arguments = str(function.get("arguments", "") or "").strip()
            if name:
                names.append(f"{name}({arguments})" if arguments else name)
    return "；".join(names)


def _format_context_message(message: ChatContextMessage) -> str:
    """格式化 ChatContextMessage 表中的一行，供 Agent 阅读"""
    time_str = _format_time(message.timestamp)
    data: dict[str, Any] = {}
    if message.data:
        try:
            parsed = json.loads(message.data)
        except (json.JSONDecodeError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            data = parsed

    content: str
    if message.role == "user":
        plain = data.get("content")
        content = str(plain) if plain is not None else _content_text(message.content)
        nickname = str(data.get("nickname") or "").strip()
        if message.sub_type == "event":
            label = "事件"
        elif message.sub_type == "meta":
            label = "元数据"
        else:
            label = nickname or message.sub_type or "用户"
    elif message.role == "assistant":
        content = _content_text(message.content)
        tool_calls = _format_tool_calls(message.tool_calls)
        if tool_calls:
            content = f"{content}\n[调用工具: {tool_calls}]".strip()
        label = "Moonlark"
    elif message.role == "tool":
        content = _content_text(message.content)
        label = "工具返回"
    elif message.role == "system":
        content = _content_text(message.content)
        label = "system"
    else:
        content = _content_text(message.content)
        label = message.role or message.sub_type or "未知"

    if len(content) > MAX_BLOCK_MESSAGE_CHARS:
        content = f"{content[:MAX_BLOCK_MESSAGE_CHARS]}…"
    return f"[{time_str}] {label}: {content}"


async def resolve_context_index(
    db_session: AsyncSession,
    session_id: str,
    block_id: int,
    created_at: Optional[datetime] = None,
) -> Optional[int]:
    """为没有记录 context_index 的旧 SessionEvent 推断所属上下文

    ``block_id`` 在每个 context 里都会重新从 1 计数，不能单独确定上下文。旧事件没有
    记录时，按同会话同 block 且消息时间不晚于事件的候选上下文，取最后一条消息时间最近
    的那个；查不到时返回 None。
    """
    query = select(ChatContextMessage.context_index).where(
        ChatContextMessage.session_id == session_id,
        ChatContextMessage.block_id == block_id,
    )
    if created_at is not None:
        query = query.where(ChatContextMessage.timestamp <= created_at)
    query = query.group_by(ChatContextMessage.context_index).order_by(func.max(ChatContextMessage.timestamp).desc())
    result = await db_session.scalar(query.limit(1))
    return int(result) if result is not None else None


class MemoryQueryAgent:
    """query_memory 工具的后台检索 Agent。"""

    def __init__(self, lang_str: str, tool_manager: "ToolManager") -> None:
        self.lang_str = lang_str
        self.tool_manager = tool_manager
        self.functions: list[dict[str, Any]] = []
        # (query, range) -> 正在执行的后台任务；同一个请求在完成前复用，避免重复消耗模型
        self.tasks: dict[tuple[str, Optional[int]], asyncio.Task] = {}

    @property
    def processor(self) -> Any:
        return self.tool_manager.processor

    @property
    def session_id(self) -> str:
        if self.processor is None:
            raise RuntimeError("processor is None")
        return self.processor.session.session_id

    async def setup(self) -> None:
        self.functions = await create_function_list(
            [
                self.search_notes_by_keyword,
                self.get_blog_by_id,
                self.get_block_messages,
                self.search_web,
                self.query_session_events,
            ],
        )

    async def query_memory(
        self,
        query: str,
        range: Optional[int] = None,  # ruff: ignore[builtin-parameter-shadowing]
    ) -> str:
        """主模型调用的入口：受理请求并转到后台执行"""
        query = (query or "").strip()
        if not query:
            return await self.tool_manager.text("query_memory.empty_query")
        if not self.functions:
            await self.setup()

        key = (query, range)
        if (running := self.tasks.get(key)) is not None and not running.done():
            logger.info(f"Memory Query 已存在相同的查询，复用正在执行的任务 (query={query!r}, range={range!r})")
            return await self.tool_manager.text("query_memory.accepted")

        task = asyncio.create_task(self.run_query(query, range))
        self.tasks[key] = task
        task.add_done_callback(lambda finished, _key=key: self._discard(_key, finished))
        logger.info(f"Memory Query 已将查询转入后台执行 (query={query!r}, range={range!r})")
        return await self.tool_manager.text("query_memory.accepted")

    def _discard(self, key: tuple[str, Optional[int]], finished: asyncio.Task) -> None:
        if self.tasks.get(key) is finished:
            del self.tasks[key]

    async def run_query(
        self,
        query: str,
        range: Optional[int],  # ruff: ignore[builtin-parameter-shadowing]
    ) -> None:
        """后台执行查询，并把结果或失败信息作为事件汇报给会话"""
        start_time = time.monotonic()
        try:
            result = await self.fetch_answer(query, range)
        except asyncio.CancelledError:
            logger.info(f"Memory Query 后台任务被取消 (query={query!r})")
            raise
        except Exception as e:
            logger.exception(f"Memory Query 后台任务执行失败 (query={query!r})")
            prompt_key, prompt_args = "query_memory.failed_prompt", (query, e)
        else:
            logger.info(f"Memory Query 后台任务已完成 (query={query!r}, 耗时 {time.monotonic() - start_time:.0f} 秒)")
            prompt_key, prompt_args = "query_memory.result_prompt", (query, result)

        await self.report_result(prompt_key, prompt_args)

    async def report_result(self, prompt_key: str, prompt_args: tuple) -> None:
        """通过 trigger_mode="all" 的事件向会话汇报后台任务的结果"""
        processor = self.processor
        if processor is None:
            logger.error("Memory Query 无法汇报结果：processor 未设置。")
            return
        try:
            prompt = await self.tool_manager.text(prompt_key, *prompt_args)
        except Exception:
            logger.exception("Memory Query 结果文案渲染失败，改用原始数据汇报。")
            if prompt_key == "query_memory.result_prompt":
                prompt = f"[事件] 你之前使用 query_memory 工具查询的请求「{prompt_args[0]}」已在后台完成，结果如下：\n\n{prompt_args[-1]}"
            else:
                prompt = (
                    f"[事件] 你之前使用 query_memory 工具查询的请求「{prompt_args[0]}」"
                    f"在后台处理失败（错误信息：{prompt_args[-1]}）。"
                )

        try:
            await processor.session.add_event(prompt, trigger_mode="all")
        except Exception:
            # 入队失败时结果会永久丢失，退而直接补发一条消息，至少让用户拿到结果
            logger.exception("Memory Query 事件入队失败，尝试直接发送结果。")
            try:
                session = processor.session
                await UniMessage(prompt).send(target=session.target, bot=session.bot)
            except Exception:
                logger.exception("Memory Query 直接发送结果也失败，结果已丢失。")

    async def fetch_answer(
        self,
        query: str,
        range: Optional[int] = None,  # ruff: ignore[builtin-parameter-shadowing]
    ) -> str:
        if not self.functions:
            await self.setup()
        context = await self.build_initial_context(query, range)
        messages = await get_messages("memory_query", query=query, **context)
        fetcher = await MessageFetcher.create(
            messages,
            use_default_message=False,
            functions=self.functions,
            identify="Memory Query Agent",
            reasoning_effort="low",
        )
        return await fetcher.fetch_last_message()

    async def _get_accessible_notes(self) -> list[Note]:
        """当前会话可见的 note：当前会话的全部 + 其他会话的非私密 note"""
        manager = await get_context_notes(self.session_id)
        current = await manager.get_notes()
        others = await manager.get_notes(except_current_context=True)
        return list(current) + [note for note in others if not note.private]

    async def _get_initial_notes(self, query: str) -> tuple[list[Note], list[Note]]:
        notes = await self._get_accessible_notes()
        matched = [note for note in notes if note_matches_chat(note, query)]
        matched_ids = {note.id for note in matched}

        lower_query = query.lower()
        keyword_notes: list[tuple[int, Note]] = []
        for note in notes:
            if note.id in matched_ids:
                continue
            keywords = parse_keywords(note.keywords or "")
            hit_count = sum(1 for keyword in keywords if keyword.lower() in lower_query)
            if hit_count:
                keyword_notes.append((hit_count, note))
        keyword_notes.sort(key=lambda item: (-item[0], -item[1].created_time, item[1].id))
        return matched[:INITIAL_NOTE_LIMIT], [note for _, note in keyword_notes[:INITIAL_NOTE_LIMIT]]

    async def _get_recent_topics(self) -> str:
        async with get_session() as db_session:
            session_ids = list(
                (await db_session.scalars(select(SessionEvent.session_id).group_by(SessionEvent.session_id))).all(),
            )
            events: list[SessionEvent] = []
            for session_id in session_ids:
                rows = list(
                    (
                        await db_session.scalars(
                            select(SessionEvent)
                            .where(SessionEvent.session_id == session_id)
                            .order_by(SessionEvent.created_at.desc(), SessionEvent.id.desc())
                            .limit(TOPIC_EVENTS_PER_SESSION),
                        )
                    ).all(),
                )
                events.extend(rows)
            events.sort(key=lambda event: event.created_at, reverse=True)

            from ..core.ego.event_collector import normalize_event_content

            seen_topics: list[str] = []
            lines: list[str] = []
            for event in events[: MAX_TOPIC_SESSIONS * TOPIC_EVENTS_PER_SESSION]:
                try:
                    normalized = normalize_event_content(json.loads(event.content))
                except (json.JSONDecodeError, TypeError):
                    normalized = None
                if normalized is None:
                    continue
                context_index = event.context_index
                if context_index is None:
                    context_index = await resolve_context_index(
                        db_session,
                        event.session_id,
                        event.block_id,
                        event.created_at,
                    )
                for topic in normalized.get("topics", []):
                    if any(topics_are_similar(topic, seen) for seen in seen_topics):
                        continue
                    seen_topics.append(topic)
                    lines.append(
                        f"- [{_format_time(event.created_at)}] 会话: {event.session_id} | "
                        f"context_id={context_index if context_index is not None else '未知'} | "
                        f"block_id={event.block_id} | 话题: {topic}",
                    )
                    if len(seen_topics) >= MAX_TOPICS:
                        break
                if len(seen_topics) >= MAX_TOPICS:
                    break
        return "\n".join(lines) if lines else "（无）"

    async def _get_recent_blog_titles(self, range_days: Optional[int]) -> tuple[str, str]:
        days = range_days if range_days is not None and range_days > 0 else DEFAULT_BLOG_RANGE_DAYS
        cutoff = _now() - timedelta(days=days)
        async with get_session() as db_session:
            posts = list(
                (
                    await db_session.scalars(
                        select(BlogPost).where(BlogPost.create_at >= cutoff).order_by(BlogPost.create_at.desc()),
                    )
                ).all(),
            )
        if not posts:
            return "（无）", f"最近 {days} 天"
        lines = [f"- 博客 #{post.id} | {_format_time(post.create_at)} | {post.title}" for post in posts]
        return "\n".join(lines), f"最近 {days} 天"

    async def build_initial_context(
        self,
        query: str,
        range: Optional[int],  # ruff: ignore[builtin-parameter-shadowing]
    ) -> dict[str, str]:
        """收集 Agent 初始化时的上下文"""
        matched, keyword_matched = await self._get_initial_notes(query)
        recent_topics = await self._get_recent_topics()
        blog_titles, blog_range = await self._get_recent_blog_titles(range)
        if range is not None and range > 0:
            range_text = f"最近 {range} 天"
        else:
            range_text = f"不限制（博客默认回看 {DEFAULT_BLOG_RANGE_DAYS} 天）"
        return {
            "current_time": _now().strftime("%Y-%m-%d %H:%M:%S"),
            "range_text": range_text,
            "matched_notes": _format_note_list(matched),
            "keyword_notes": _format_note_list(keyword_matched),
            "recent_topics": recent_topics,
            "blog_titles": blog_titles,
            "blog_range": blog_range,
        }

    # ------------------------------------------------------------------
    # Agent 可调用的工具
    # ------------------------------------------------------------------

    async def search_notes_by_keyword(self, keyword: str) -> str:
        """在可访问的 note 中按关键词搜索"""
        terms = parse_keywords(keyword or "")
        if not terms:
            return "关键词为空，无法搜索 note。"
        notes = await self._get_accessible_notes()
        scored: list[tuple[int, Note]] = []
        for note in notes:
            haystack = f"{note.content}\n{note.subject or ''}\n{note.keywords or ''}".lower()
            hit_count = sum(1 for term in terms if term.lower() in haystack)
            if hit_count:
                scored.append((hit_count, note))
        scored.sort(key=lambda item: (-item[0], -item[1].created_time, item[1].id))
        if not scored:
            return f"没有找到与「{keyword}」相关的 note。"
        result = _format_note_list([note for _, note in scored[:NOTE_SEARCH_LIMIT]])
        if len(scored) > NOTE_SEARCH_LIMIT:
            result += f"\n\n（共 {len(scored)} 条，仅显示前 {NOTE_SEARCH_LIMIT} 条）"
        return result

    async def get_blog_by_id(self, blog_id: int) -> str:
        """按 ID 获取一篇博客的完整内容"""
        async with get_session() as db_session:
            post = await db_session.get(BlogPost, blog_id)
        if post is None:
            return f"未找到 ID 为 {blog_id} 的博客。"
        content = post.content or ""
        if len(content) > MAX_BLOG_CONTENT_CHARS:
            content = f"{content[:MAX_BLOG_CONTENT_CHARS]}…"
        return f"博客 #{post.id}\n标题: {post.title}\n发布时间: {_format_time(post.create_at)}\n\n{content}"

    async def get_block_messages(self, session_id: str, context_id: int, block_id: int) -> str:
        """获取指定会话、上下文与 block 内的消息列表"""
        async with get_session() as db_session:
            rows = list(
                (
                    await db_session.scalars(
                        select(ChatContextMessage)
                        .where(
                            ChatContextMessage.session_id == session_id,
                            ChatContextMessage.context_index == context_id,
                            ChatContextMessage.block_id == block_id,
                        )
                        .order_by(ChatContextMessage.index),
                    )
                ).all(),
            )
        if not rows:
            return (
                f"未找到会话 {session_id} 的上下文 {context_id} 中 block {block_id} 的消息。"
                "请确认 context_id 和 block_id 是否正确。"
            )
        return "\n".join(_format_context_message(row) for row in rows)

    async def search_web(self, keyword: str) -> str:
        """网络搜索（仅在图定义中约束使用场景）"""
        return await web_search(keyword, self.tool_manager.text)

    async def query_session_events(
        self,
        session_id: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> str:
        """查询某个会话在某个日期范围内的所有事件摘要"""
        today = _now().date()
        try:
            start = _parse_date(start_date) if start_date else today - timedelta(days=DEFAULT_EVENT_QUERY_DAYS - 1)
            end = _parse_date(end_date) if end_date else today
        except ValueError:
            return "日期格式无效，请使用 YYYY-MM-DD 格式。"
        if start > end:
            return f"开始日期 {start} 晚于结束日期 {end}，无法查询。"

        start_str, end_str = start.isoformat(), end.isoformat()
        async with get_session() as db_session:
            events = list(
                (
                    await db_session.scalars(
                        select(SessionEvent)
                        .where(
                            SessionEvent.session_id == session_id,
                            SessionEvent.date >= start_str,
                            SessionEvent.date <= end_str,
                        )
                        .order_by(SessionEvent.created_at, SessionEvent.id),
                    )
                ).all(),
            )
            if not events:
                return f"在 {start_str} 到 {end_str} 之间没有找到会话 {session_id} 的事件。"

            from ..core.ego.event_collector import format_event_content

            lines: list[str] = []
            for event in events:
                context_index = event.context_index
                if context_index is None:
                    context_index = await resolve_context_index(
                        db_session,
                        event.session_id,
                        event.block_id,
                        event.created_at,
                    )
                lines.append(
                    f"- [{_format_time(event.created_at)}] context_id="
                    f"{context_index if context_index is not None else '未知'} block_id={event.block_id}\n"
                    f"{format_event_content(event.content)}",
                )
        return "\n".join(lines)
