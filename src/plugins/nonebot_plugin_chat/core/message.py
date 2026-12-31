import asyncio
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional

from nonebot.log import logger
from nonebot_plugin_openai import generate_message
from nonebot_plugin_openai.types import AsyncFunction, Message as OpenAIMessage
from nonebot_plugin_openai.utils.chat import MessageFetcher

from nonebot_plugin_chat.enums import FetchStatus
from nonebot_plugin_chat.utils.role import get_role

from ..utils.image import request_describe_image
from ..utils.image_format import decode_image_data_url, image_data_url, normalize_image
from ..utils.provider import get_model_provider, get_sliding_window_idle_seconds, should_run_sliding_window
from ..utils.timing_stats import timing_stats_manager
from .context import ChatContext, ContextMessage, MessageCursor, MessageCursorClosed

if TYPE_CHECKING:
    from nonebot_plugin_chat.core.processor import MessageProcessor

# 判定「需要回复但没发消息」时，最多提示模型补发的次数
MAX_REPLY_REMINDERS = 2
# 缓存心跳请求追加的 user 消息：只用于刷新同一上下文的前缀缓存，不写入 context
CACHE_HEARTBEAT_PROMPT = "（缓存心跳：本次请求仅用于保持上下文前缀缓存有效，不需要回复，也不要调用任何工具。）"
# 记忆整理轮次中唯一可执行的工具：请求里仍携带完整工具定义（保持前缀缓存命中），
# 非笔记工具在调用时返回拒绝结果而不是从工具列表里删除。
MEMORY_ROUND_ALLOWED_TOOLS = frozenset({"push_note", "remove_note", "apply_pending_note"})


def memory_round_trace_id(provider: str, thread_id: str) -> str:
    """记忆整理轮次的 trace id

    2026-12-31 AxonHub 实测显示 OpenCode Go 会把 trace id 写成 ``X-Opencode-Session`` 并
    据此区分缓存：OpenAI 的记忆整理必须复用正常 Chat 的 thread id 才能命中同一份前缀
    缓存；Gemini 保持原来的 ``:memory`` 行为不变。
    """
    if provider == "gemini":
        return f"{thread_id}:memory"
    return thread_id


def restrict_memory_round_functions(functions: list[AsyncFunction]) -> list[AsyncFunction]:
    """把非笔记工具替换为拒绝执行的占位实现，但保留原来的工具名与参数定义"""
    restricted: list[AsyncFunction] = []
    for function in functions:
        original = function["func"]
        tool_name = original.__name__
        if tool_name in MEMORY_ROUND_ALLOWED_TOOLS:
            restricted.append(function)
            continue

        async def _denied(*_args: Any, _tool_name: str = tool_name, **_kwargs: Any) -> str:
            return f"记忆整理轮次只能使用笔记相关工具，不能使用 {_tool_name}。"

        _denied.__name__ = tool_name
        restricted.append({**function, "func": _denied})
    return restricted


class MessageQueue:
    """向 LLM 发起请求的消息队列

    消息本身由 :class:`~nonebot_plugin_chat.core.context.ChatContext` 持有，
    MessageQueue 只负责：从 context 构建 LLM 消息列表、在请求期间锁定 context、
    把请求产生的消息交回 context 解析，并把 processor 推送的增量消息拉进本次请求。
    """

    def __init__(
        self,
        processor: "MessageProcessor",
    ) -> None:
        self.processor = processor
        # chat context 由 message queue 实例化，一个 message queue 对应一个 context
        self.context = ChatContext(processor.session)
        self.context.set_lock_timeout_handler(self._on_lock_timeout)
        # OpenAI / Gemini 两个插件的 fetcher 接口一致，按全局 Provider 选择
        self.fetcher: Optional[Any] = None
        self.fetcher_lock = asyncio.Lock()
        # 后台缓存心跳 / 记忆整理正在持有 fetcher_lock 时为 True：期间到来的正常消息
        # 需要等待它结束再回复，不能被 fetch_reply 的「忙则跳过」静默吞掉。
        self.background_fetch_active = False
        self.continuous_response = False
        self.fetcher_task = None
        self.last_thought: Optional[str] = None
        self.last_response: Optional[Any] = None

    @property
    def messages(self) -> list[OpenAIMessage]:
        """当前上下文对应的 LLM 消息列表（只读快照）"""
        return [message.to_openai() for message in self.context.messages if message.in_llm_context]

    async def _on_lock_timeout(self) -> None:
        """chat context 锁定超时：以失败结束本轮请求"""
        logger.warning("chat context 锁定超时，取消正在进行的 LLM 请求")
        await self.stop_fetcher()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """恢复上下文（由 MessageProcessor 在启动时调用）"""
        await self.context.start()

    async def save_to_db(self) -> None:
        await self.context.save()

    async def reset_context(self) -> None:
        """重置上下文：保存现有记录后切换到新的 context_index"""
        await self.context.reset()

    async def _create_fetcher(self) -> Any:
        """按会话的 Provider 选择 SDK 创建 fetcher（两者的 session 接口一致）"""
        messages = await self.context.build_openai_messages()
        functions = await self.processor.tool_manager.select_tools("group")
        provider = await get_model_provider(self.processor.session.session_id)
        # 私聊流式发送只对 OpenAI Provider 生效；Gemini 插件没有流式接口
        stream = provider != "gemini" and self.processor.stream_mode.should_stream()
        on_stream_chunk = self.processor.stream_mode.handle_stream_chunk if stream else None
        if provider == "gemini":
            from nonebot_plugin_gemini.utils.chat import MessageFetcher as GeminiMessageFetcher

            fetcher: Any = await GeminiMessageFetcher.create(
                messages,
                False,
                identify="Chat",
                functions=functions,
                pre_function_call=self.processor.send_function_call_feedback,
                post_function_call=self.processor.send_function_call_result,
                reasoning_effort="medium",
                # 图片被 Gemini 安全策略拦截时，把图片换成 Image Describe 模型的描述后重试
                on_image_blocked=self.handle_blocked_images,
            )
        else:
            fetcher = await MessageFetcher.create(
                messages,
                False,
                identify="Chat",
                functions=functions,
                pre_function_call=self.processor.send_function_call_feedback,
                post_function_call=self.processor.send_function_call_result,
                reasoning_effort="medium",
                stream=stream,
                on_stream_chunk=on_stream_chunk,
            )
        fetcher.session.set_custom_trace_id(self.context.thread_id)
        return fetcher

    async def run_memory_round(self, event_text: str) -> bool:
        """以「另一个 session 副本」的方式跑一轮只整理笔记的请求

        使用当前上下文与完全相同的 system prompt / 工具定义，保证请求前缀能命中
        模型缓存；请求本身不写回 chat context、不进入消息队列，也不触碰任何回复
        触发相关状态（triggered_reply、accumulated_text_length、Token 桶、连续回复
        计数、mood / 好感度判定等）。非笔记工具在调用时被拒绝，但工具定义保持不变。

        OpenAI 路径复用正常 Chat 的 trace id（``X-Opencode-Session``），因此这一轮会
        刷新正常请求的同一份前缀缓存；Gemini 仍使用 ``:memory`` 后缀，行为不变。

        Returns:
            请求是否正常结束（失败时不清理待定笔记，等待下一次触发再试）
        """
        async with self.fetcher_lock:
            messages = await self.context.build_openai_messages()
            messages.append(generate_message(event_text, "user"))
            functions = restrict_memory_round_functions(await self.processor.tool_manager.select_tools("group"))
            provider = await get_model_provider(self.processor.session.session_id)
            self.background_fetch_active = provider != "gemini"
            try:
                if provider == "gemini":
                    from nonebot_plugin_gemini.utils.chat import MessageFetcher as GeminiMessageFetcher

                    fetcher: Any = await GeminiMessageFetcher.create(
                        messages,
                        False,
                        identify="Chat",
                        functions=functions,
                        reasoning_effort="medium",
                    )
                else:
                    fetcher = await MessageFetcher.create(
                        messages,
                        False,
                        identify="Chat",
                        functions=functions,
                        reasoning_effort="medium",
                    )
                fetcher.session.set_custom_trace_id(memory_round_trace_id(provider, self.context.thread_id))
                async for _ in fetcher.fetch_message_stream():
                    pass
            except Exception as e:
                logger.exception(f"[PendingNotes] 会话 {self.processor.session.session_id} 记忆整理请求失败: {e}")
                return False
            finally:
                self.background_fetch_active = False
        # 这一轮同样是一次发往 provider 的请求，刷新前缀缓存的有效时间。
        self.context.record_request_time()
        return True

    async def run_cache_heartbeat(self) -> bool:
        """发送一次只用于刷新当前上下文前缀缓存的 OpenAI 心跳请求

        请求携带与正常 Chat 相同的 messages / tools / trace id（``X-Opencode-Session``），
        只额外追加一条说明无需回复的 user 消息，并设置 ``tool_choice="none"`` 与很小
        的输出上限；结果不写回 chat context，也不触发任何回复状态。仅 OpenAI 路径使用。
        """
        provider = await get_model_provider(self.processor.session.session_id)
        if provider == "gemini":
            return False
        async with self.fetcher_lock:
            self.background_fetch_active = True
            try:
                messages = await self.context.build_openai_messages()
                messages.append(generate_message(CACHE_HEARTBEAT_PROMPT, "user"))
                functions = restrict_memory_round_functions(await self.processor.tool_manager.select_tools("group"))
                fetcher = await MessageFetcher.create(
                    messages,
                    False,
                    identify="Chat",
                    functions=functions,
                    reasoning_effort="medium",
                    tool_choice="none",
                    max_tokens=8,
                )
                fetcher.session.set_custom_trace_id(self.context.thread_id)
                logger.info(f"[Heartbeat] 会话 {self.processor.session.session_id} 发送缓存心跳")
                async for _ in fetcher.fetch_message_stream():
                    pass
            except Exception as e:
                logger.warning(f"[Heartbeat] 会话 {self.processor.session.session_id} 缓存心跳请求失败: {e}")
                return False
            finally:
                self.background_fetch_active = False
        self.context.record_request_time()
        return True

    async def stop_fetcher(self) -> None:
        # 主动停止或上下文锁定超时：缓存中的消息与备选回复都不再补发
        gal_mode = getattr(self.processor, "gal_mode", None)
        if gal_mode is not None:
            gal_mode.abort_round()
        stream_mode = getattr(self.processor, "stream_mode", None)
        if stream_mode is not None:
            await stream_mode.abort_round()
        if self.fetcher_task:
            self.fetcher_task.cancel()

    async def _ensure_system_prompt(self) -> None:
        await self.context.ensure_system_prompt()

    # ------------------------------------------------------------------
    # 请求
    # ------------------------------------------------------------------

    async def fetch_reply(self, wait_if_busy: bool = False, important: bool = False) -> None:
        if self.fetcher_lock.locked():
            if not wait_if_busy and not self.background_fetch_active:
                return
            # @ 插话等重要回复、以及后台缓存心跳期间到来的消息都不能被静默吞掉：
            # 等当前请求结束再处理。若上一个请求已经把插话回复过（最后一条消息不再
            # 是用户），_fetch_reply 开头的检查会自行跳过，不会重复回复。
            logger.info("上一个请求尚未结束，等待其结束后再处理本次消息")
        session_id = self.processor.session.session_id
        timing_stats_manager.record_fetch_start(session_id)

        async with self.fetcher_lock:
            # 被 @ / 重要事件触发的轮次，首条消息允许突破 Token 限制（见
            # MessageProcessor._resolve_message_token_cost）。在锁内标记，
            # 避免并发的非重要请求把这次的额度清掉。
            self.processor.important_turn_quota = important
            gal_mode = getattr(self.processor, "gal_mode", None)
            stream_mode = getattr(self.processor, "stream_mode", None)
            gal_round = False
            stream_round = False
            try:
                # 私聊备选回复在每轮回复开始时记录回复前的对话快照与开关状态
                if gal_mode is not None:
                    await gal_mode.begin_round()
                    gal_round = True
                # 私聊流式发送在每轮回复开始时读取开关与流式消息发送目标
                if stream_mode is not None:
                    await stream_mode.begin_round()
                    stream_round = True
                self.fetcher_task = asyncio.create_task(self._fetch_reply())
                try:
                    status = await self.fetcher_task
                except asyncio.CancelledError:
                    # chat context 锁定超时会取消 fetcher task；外层任务自身被取消时继续向上抛
                    current = asyncio.current_task()
                    if current is not None and current.cancelling() > 0:
                        raise
                    logger.warning("LLM 请求已被取消（chat context 锁定超时）")
                    status = FetchStatus.FAILED
                logger.info(f"Reply fetcher ended with status: {status.name}")
            finally:
                self.processor.important_turn_quota = False
            stream_suggestions: list[str] = []
            if gal_round and gal_mode is not None:
                # 本轮结束后才生成备选回复；流式发送时交给最后一条流式消息附带
                stream_suggestions = await gal_mode.finish_round()
            if stream_round and stream_mode is not None:
                # 收尾尚未结束的流式消息（正常路径下已在 finish_reason 分片收尾；
                # 开启备选回复时最后一条的结束片在这里携带自动建议）
                await stream_mode.finish_round(stream_suggestions)

        if self.continuous_response and self.processor.session.get_session_type() == "group":
            self.continuous_response = False

        timing_stats_manager.record_fetch_end(session_id)

    async def _sync_with_context(self, cursor: MessageCursor) -> None:
        """把完整消息列表交回 chat context 解析，再拉取增量消息推给本次请求"""
        if self.fetcher is None:
            return
        await cursor.submit(self.fetcher.session.messages)
        for message in cursor.drain():
            self.fetcher.session.messages.append(message.to_openai())

    async def _fetch_reply(self) -> FetchStatus:
        from .ego.moonlark_main import moonlark_main
        from ..utils.decision_judge import apply_reply_evaluation, evaluate_reply

        moonlark_main.on_reply_sent()

        state = FetchStatus.SUCCESS

        messages = self.messages
        if not messages:
            return FetchStatus.SKIP
        if get_role(messages[-1]) == "assistant":
            return FetchStatus.SKIP

        # 只有 Gemini 仍按空闲时长裁剪上下文（前缀缓存约 5 分钟过期）；OpenAI 路径从
        # reset 起一直保留同一个上下文，不再做滑动窗口（见 utils/provider.py）
        try:
            provider = await get_model_provider(self.processor.session.session_id)
            if should_run_sliding_window(provider):
                idle_seconds = await get_sliding_window_idle_seconds(self.processor.session.session_id)
                if await self.context.run_sliding_window(idle_seconds):
                    logger.info("已执行滑动窗口清理")
        except Exception as e:
            logger.warning(f"滑动窗口清理失败: {e}")

        try:
            cursor = await self.context.acquire_cursor()
        except RuntimeError as e:
            logger.warning(f"无法锁定 chat context: {e}")
            return FetchStatus.FAILED

        round_start = datetime.now()
        outputs: list[str] = []
        reply_reminders = 0
        try:
            self.fetcher = await self._create_fetcher()
            if self.fetcher is None:
                logger.error("Failed to create fetcher: _create_fetcher() returned None")
                state = FetchStatus.FAILED
                return state

            reply_baseline = len(self.fetcher.session.messages)
            await self._sync_with_context(cursor)
            while True:
                async for message in self.fetcher.fetch_message_stream():
                    if message:
                        outputs.append(str(message))

                await self._sync_with_context(cursor)
                evaluation = await evaluate_reply(
                    self.processor,
                    list(self.fetcher.session.messages[reply_baseline:]),
                    outputs,
                    round_start,
                )
                if evaluation is None:
                    break
                if (
                    evaluation.reply_required
                    and not self._has_sent_message_since(round_start)
                    and reply_reminders < MAX_REPLY_REMINDERS
                ):
                    reply_reminders += 1
                    logger.info("判定本轮需要回复但尚未发送消息，提示模型补发 ...")
                    # 复位 stop 并插入提示，让 fetcher 再跑一轮
                    self.fetcher.session.stop = False
                    self.fetcher.session.insert_message(
                        generate_message(await self.processor.session.text("fetcher.reply_required"), "user"),
                    )
                    continue
                await apply_reply_evaluation(self.processor, evaluation)
                break
        except MessageCursorClosed:
            logger.warning("chat context 已解锁（超时或失败），本轮请求中止")
            state = FetchStatus.FAILED
        except asyncio.CancelledError:
            state = FetchStatus.FAILED
            raise
        except Exception as e:
            logger.exception(e)
            state = FetchStatus.FAILED
        finally:
            # 模型的自然语言输出即「所思所想」，供 chat-monitor 的 thought 接口读取
            if outputs:
                self.last_thought = outputs[-1]
            if self.fetcher is not None:
                last_resp = getattr(self.fetcher.session, "last_response", None)
                if last_resp is not None:
                    self.last_response = last_resp
            try:
                await cursor.report(state == FetchStatus.SUCCESS)
            except Exception as e:  # pragma: no cover - 防御性兜底
                logger.exception(f"汇报请求状态失败: {e}")

        return state

    def _has_sent_message_since(self, since: datetime) -> bool:
        """本轮回复是否已经通过 send_message 实际发出过消息

        私聊备选回复开启时消息会先进入发送缓存，平台消息 ID 要等缓存刷新后才产生，
        因此这里同时参考发送缓存里本轮已有的消息。
        """
        gal_mode = getattr(self.processor, "gal_mode", None)
        if gal_mode is not None and gal_mode.has_sent_since(since):
            return True
        return any(
            bool(msg.get("message_id")) and (msg.get("send_time") or since) >= since
            for msg in self.processor.session.cached_messages
            if msg.get("self")
        )

    # ------------------------------------------------------------------
    # 消息推送
    # ------------------------------------------------------------------

    async def append_user_message(self, message: str | list) -> None:
        """向上下文推送一条 user 消息（事件 / 提示类）"""
        await self.context.push_user_message(message, sub_type="event")

    async def append_assistant_message(
        self,
        content: str,
        *,
        data: Optional[dict] = None,
        tool_calls: Optional[list[dict]] = None,
        display_only: Optional[bool] = None,
    ) -> ContextMessage:
        """向上下文推送一条 assistant 消息

        实际发送出去的消息（带 ``data``）默认只用于展示与统计，不进入 LLM 的消息
        列表——模型自己那一轮的输出由工具调用与工具返回表示。
        """
        if display_only is None:
            display_only = data is not None
        return await self.context.push_assistant_message(
            content,
            data=data,
            tool_calls=tool_calls,
            display_only=display_only,
        )

    async def remove_sent_message(self, message_id: str) -> bool:
        """从会话展示记录中删除一条自己发送过的消息（撤回时使用）"""
        return await self.context.remove_display_message(message_id)

    async def append_user_message_with_data(
        self,
        content: Any,
        data: Optional[dict] = None,
        *,
        sub_type: str = "message",
        trigger_type: str = "none",
        timestamp: Optional[datetime] = None,
        display_only: bool = False,
    ) -> ContextMessage:
        """向上下文推送一条完整的 user 消息（带 processor 解析出来的 json）"""
        return await self.context.push_user_message(
            content,
            sub_type=sub_type,
            data=data,
            trigger_type=trigger_type,
            timestamp=timestamp,
            display_only=display_only,
        )

    async def inject_image(self, image: bytes, mime_type: str, note: str) -> None:
        """把图片立即注入当前对话，使主模型能够直接看到图片内容

        工具调用发生在一次请求内部，此时 chat context 已被锁定，走消息推送会等到
        请求结束才生效；这里直接插入正在进行的会话，消息会在本轮工具调用结束后、
        下一次请求之前送出，随后由 chat context 解析归档。

        图片在注入前会再次校验并转换为模型支持的格式，``mime_type`` 仅作为
        调用方声明的类型参考，最终以图片真实格式为准。

        Args:
            image: 图片二进制数据
            mime_type: 图片 MIME 类型，如 image/png
            note: 随图片一起发送的说明文本
        """
        if self.fetcher is None:
            self.fetcher = await self._create_fetcher()
        normalized, actual_mime_type = normalize_image(image)
        if actual_mime_type != mime_type:
            logger.debug(f"注入图片的声明类型 {mime_type} 与实际类型 {actual_mime_type} 不一致，已按实际类型发送")
        content = [
            {"type": "text", "text": note},
            {"type": "image_url", "image_url": {"url": image_data_url(normalized, actual_mime_type)}},
        ]
        self.fetcher.session.insert_message(generate_message(content, "user"))

    async def handle_blocked_images(self, fetcher_session: Any) -> bool:
        """Gemini 模式下图片被安全策略拦截时的兜底处理

        把被拦截的内嵌图片交给 OpenAI 插件的 Image Describe 模型总结成文字，替换掉
        payload 里的图片块后重试请求。优先替换本轮新加消息中的图片；如果本轮消息里
        没有图片（说明触发拦截的是更早的历史图片），则回退为替换整个上下文中的图片，
        否则每次请求都会在同一张图上被拦下。

        替换必须同时写回 message queue 的消息列表与 chat context：只改前者会让
        ``absorb_messages`` 的前缀对齐失败（消息被重复追加），只改后者则本次重试仍然
        带着原图。

        Returns:
            是否至少替换了一张图片（False 表示没有可替换的内容，放弃重试）
        """
        from nonebot_plugin_gemini.utils.convert import image_part_indices

        messages = getattr(fetcher_session, "messages", None)
        if not isinstance(messages, list) or not messages:
            return False

        def has_image(message: Any) -> bool:
            content = message.get("content") if isinstance(message, dict) else None
            return bool(image_part_indices(content))

        start = max(0, int(getattr(fetcher_session, "request_start_index", 0)))
        targets = [index for index in range(start, len(messages)) if has_image(messages[index])]
        if not targets:
            targets = [index for index, message in enumerate(messages) if has_image(message)]
        if not targets:
            return False

        replaced = 0
        for index in targets:
            content = messages[index].get("content")
            if not isinstance(content, list):
                continue
            new_content = list(content)
            for part_index in image_part_indices(content):
                image_url = content[part_index].get("image_url")
                url = image_url.get("url") if isinstance(image_url, dict) else image_url
                image = decode_image_data_url(url)
                if image is None:
                    placeholder = await self.processor.session.text("parser.image_failed")
                else:
                    description, image_id = await request_describe_image(image, self.processor.session.lang_str)
                    placeholder = await self.processor.session.text(
                        "parser.image_with_id",
                        image_id,
                        description,
                    )
                new_content[part_index] = {"type": "text", "text": placeholder}
                replaced += 1
            messages[index]["content"] = new_content
            await self.context.replace_llm_message_content(index, new_content)
        if replaced:
            logger.info(f"已将 {replaced} 张被 Gemini 拦截的图片替换为文字描述，准备重试请求")
        return replaced > 0

    def is_last_message_from_user(self) -> bool:
        messages = self.messages
        if not messages:
            return False
        return get_role(messages[-1]) == "user"
