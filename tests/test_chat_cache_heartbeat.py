"""OpenAI 路径缓存 heartbeat 测试

覆盖：
- 只有 OpenAI provider 使用 heartbeat，且需要上下文曾经发出过请求、间隔与 TTL 合适、
  Moonlark 不在睡眠、没有正在处理/排队的消息；
- 连续无新消息的 heartbeat 达到上限后停止，新消息到来会重新计数；
- 记忆整理按消息数阈值或 heartbeat 次数合并到 heartbeat 中，不是每次心跳都整理；
- TTL 过期后的下一条消息会先滑动窗口再重置上下文，且不会丢掉上次请求之后的新消息。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


def _make_processor(
    *,
    last_request: datetime | None = None,
    last_message: datetime | None = None,
    session_counter: int = 0,
    pending_message_count: int = 0,
    pending_notes: dict | None = None,
) -> SimpleNamespace:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = processor_module.MessageProcessor.__new__(processor_module.MessageProcessor)
    processor.enabled = True
    processor._heartbeat_scheduled = False
    processor._heartbeat_task_handle = None
    processor._heartbeat_silent_count = 0
    processor._heartbeat_last_message_counter = 0
    processor._heartbeat_since_memory = 0
    processor._heartbeat_last_attempt_at = None
    processor._pending_note_cycle_scheduled = False
    processor._pending_note_cycle_lock = asyncio.Lock()
    processor._pending_note_cycle_task_handle = None
    processor._message_processing = False
    processor.pending_note_message_count = pending_message_count
    processor.pending_notes = dict(pending_notes or {})
    processor.openai_messages = SimpleNamespace(
        context=SimpleNamespace(
            locked=False,
            last_request_time=AsyncMock(return_value=last_request),
            last_llm_message_time=MagicMock(return_value=last_message),
            run_sliding_window=AsyncMock(return_value=False),
        ),
        fetcher_lock=SimpleNamespace(locked=lambda: False),
        reset_context=AsyncMock(),
        run_cache_heartbeat=AsyncMock(return_value=True),
    )
    processor.session = SimpleNamespace(
        session_id="qq_heartbeat",
        message_queue=[],
        message_cache_counter=session_counter,
        last_activate=datetime.now(),
    )
    processor.run_pending_note_cycle = AsyncMock(return_value=[])
    processor._is_moonlark_sleeping = lambda: False
    return processor


def _patch_provider(module: SimpleNamespace, provider: str):
    return patch.object(module, "get_model_provider", AsyncMock(return_value=provider))


async def test_heartbeat_due_requires_prior_request_and_interval() -> None:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()
    processor = _make_processor(last_request=None)
    with _patch_provider(processor_module, "openai"):
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False

        processor.openai_messages.context.last_request_time = AsyncMock(return_value=now - timedelta(seconds=1199))
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False

        processor.openai_messages.context.last_request_time = AsyncMock(return_value=now - timedelta(seconds=1200))
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is True

        # 超过预期 TTL：缓存已经凉了，等下一批消息触发重置
        processor.openai_messages.context.last_request_time = AsyncMock(return_value=now - timedelta(seconds=3601))
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False


async def test_heartbeat_due_respects_sleep_busy_and_provider() -> None:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()
    processor = _make_processor(last_request=now - timedelta(seconds=1200))

    with _patch_provider(processor_module, "openai"):
        processor._is_moonlark_sleeping = lambda: True
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False
        processor._is_moonlark_sleeping = lambda: False

        processor.openai_messages.context.locked = True
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False
        processor.openai_messages.context.locked = False

        processor.session.message_queue = [("event", ("排队事件", "none"))]
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False
        processor.session.message_queue = []

        processor._heartbeat_scheduled = True
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False
        processor._heartbeat_scheduled = False

    with _patch_provider(processor_module, "gemini"):
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False


async def test_failed_heartbeat_backs_off_and_counts_toward_stop() -> None:
    """心跳失败不更新 last_request_time，但重试要等一个 heartbeat 周期，并计入停止次数"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()
    processor = _make_processor(last_request=now - timedelta(minutes=30))
    processor.openai_messages.run_cache_heartbeat = AsyncMock(return_value=False)

    assert await processor_module.MessageProcessor.run_cache_heartbeat(processor) is False
    assert processor._heartbeat_silent_count == 1
    assert processor._heartbeat_last_attempt_at is not None
    processor.openai_messages.context.last_request_time = AsyncMock(return_value=now - timedelta(minutes=30))

    with _patch_provider(processor_module, "openai"):
        # 距离上次失败尝试不足 20 分钟：不重试
        processor._heartbeat_last_attempt_at = now - timedelta(minutes=10)
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False

        # 距上次尝试满 20 分钟且仍在 TTL 内：允许重试
        processor._heartbeat_last_attempt_at = now - timedelta(minutes=20)
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is True

        # 连续 3 次尝试（成功或失败）后停止
        processor._heartbeat_silent_count = 3
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False


async def test_heartbeat_not_retried_after_ttl_expired() -> None:
    """距最后一次成功请求超过 TTL 后不再重试心跳（即使上次尝试很近）"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()
    processor = _make_processor(last_request=now - timedelta(minutes=61))
    processor._heartbeat_last_attempt_at = now - timedelta(minutes=1)

    with _patch_provider(processor_module, "openai"):
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False


async def test_heartbeat_stops_after_max_silent_and_resets_on_new_message() -> None:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()
    processor = _make_processor(last_request=now - timedelta(seconds=1200))
    with _patch_provider(processor_module, "openai"):
        # 连续 3 次无新消息的 heartbeat 之后停止
        processor._heartbeat_silent_count = 3
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is False

        # 新消息（message_cache_counter 变化）会让计数归零并重新允许 heartbeat
        processor.session.message_cache_counter = 1
        assert await processor_module.MessageProcessor.is_cache_heartbeat_due(processor, now) is True
        assert processor._heartbeat_silent_count == 0


async def test_heartbeat_merges_memory_round_periodically() -> None:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = _make_processor(pending_message_count=5)

    # 前两次 heartbeat 只做纯心跳（pending 消息数未到阈值，且未到合并间隔）
    assert await processor_module.MessageProcessor.run_cache_heartbeat(processor) is True
    assert processor.openai_messages.run_cache_heartbeat.await_count == 1
    processor.run_pending_note_cycle.assert_not_awaited()
    assert processor._heartbeat_since_memory == 1
    assert processor._heartbeat_silent_count == 1

    assert await processor_module.MessageProcessor.run_cache_heartbeat(processor) is True
    assert processor.openai_messages.run_cache_heartbeat.await_count == 2
    processor.run_pending_note_cycle.assert_not_awaited()
    assert processor._heartbeat_since_memory == 2

    # 第三次 heartbeat 合并一次记忆整理，不再额外发纯心跳
    processor.run_pending_note_cycle = AsyncMock(return_value=[{"content": "笔记", "id": 1}])
    assert await processor_module.MessageProcessor.run_cache_heartbeat(processor) is True
    processor.run_pending_note_cycle.assert_awaited_once_with(push_result=False)
    assert processor.openai_messages.run_cache_heartbeat.await_count == 2
    assert processor._heartbeat_since_memory == 0
    assert processor._heartbeat_silent_count == 3


async def test_heartbeat_consolidates_immediately_when_messages_threshold_reached() -> None:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = _make_processor(pending_message_count=20)
    processor.run_pending_note_cycle = AsyncMock(return_value=[])

    assert await processor_module.MessageProcessor.run_cache_heartbeat(processor) is True
    processor.run_pending_note_cycle.assert_awaited_once_with(push_result=False)
    processor.openai_messages.run_cache_heartbeat.assert_not_awaited()


async def test_heartbeat_falls_back_to_pure_when_no_notes_to_merge() -> None:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = _make_processor(pending_message_count=20)
    processor.run_pending_note_cycle = AsyncMock(return_value=None)

    assert await processor_module.MessageProcessor.run_cache_heartbeat(processor) is True
    processor.run_pending_note_cycle.assert_awaited_once_with(push_result=False)
    processor.openai_messages.run_cache_heartbeat.assert_awaited_once()
    # 记忆整理没有成功，下次 heartbeat 仍会优先尝试
    assert processor._heartbeat_since_memory == 1


async def test_reset_after_ttl_slides_window_then_resets_quiet_context() -> None:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()
    last_request = now - timedelta(seconds=3601)
    processor = _make_processor(last_request=last_request, last_message=last_request)

    with _patch_provider(processor_module, "openai"):
        assert await processor_module.MessageProcessor.maybe_reset_expired_context(processor, now) is True

    processor.openai_messages.context.run_sliding_window.assert_awaited_once_with(3600)
    processor.openai_messages.reset_context.assert_awaited_once()
    assert processor._heartbeat_silent_count == 0
    assert processor._heartbeat_since_memory == 0


async def test_reset_after_ttl_skipped_for_recent_or_modified_context() -> None:
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()

    with _patch_provider(processor_module, "openai"):
        # 还没超过 TTL
        processor = _make_processor(
            last_request=now - timedelta(seconds=3600),
            last_message=now - timedelta(seconds=3600),
        )
        assert await processor_module.MessageProcessor.maybe_reset_expired_context(processor, now) is False

        # 上次请求之后有新的消息/事件进入上下文：不能重置，否则会丢消息
        processor = _make_processor(
            last_request=now - timedelta(hours=2),
            last_message=now - timedelta(minutes=1),
        )
        assert await processor_module.MessageProcessor.maybe_reset_expired_context(processor, now) is False

        # 后台心跳调度已经在进行中
        processor = _make_processor(
            last_request=now - timedelta(hours=2),
            last_message=now - timedelta(hours=2),
        )
        processor._heartbeat_scheduled = True
        assert await processor_module.MessageProcessor.maybe_reset_expired_context(processor, now) is False

    with _patch_provider(processor_module, "gemini"):
        processor = _make_processor(
            last_request=now - timedelta(hours=2),
            last_message=now - timedelta(hours=2),
        )
        assert await processor_module.MessageProcessor.maybe_reset_expired_context(processor, now) is False


async def test_run_cache_heartbeat_reuses_chat_prefix_and_trace_id() -> None:
    import importlib

    message_module = importlib.import_module("nonebot_plugin_chat.core.message")
    queue = message_module.MessageQueue.__new__(message_module.MessageQueue)
    queue.fetcher_lock = asyncio.Lock()
    queue.background_fetch_active = False
    recorded: list[str] = []
    queue.context = SimpleNamespace(
        build_openai_messages=AsyncMock(return_value=[{"role": "system", "content": "同前缀"}]),
        record_request_time=lambda: recorded.append("request_time"),
        thread_id="qq_1:3",
    )

    async def push_note():
        return "ok"

    async def send_message():
        return "sent"

    functions = [
        {"func": push_note, "description": "添加笔记", "parameters": {}},
        {"func": send_message, "description": "发送消息", "parameters": {}},
    ]
    queue.processor = SimpleNamespace(
        session=SimpleNamespace(session_id="qq_1"),
        tool_manager=SimpleNamespace(select_tools=AsyncMock(return_value=functions)),
    )

    captured: dict = {}

    class _FakeFetcherSession:
        def set_custom_trace_id(self, trace_id: str) -> None:
            captured["trace_id"] = trace_id

    class _FakeFetcherInstance:
        def __init__(self) -> None:
            self.session = _FakeFetcherSession()

        async def fetch_message_stream(self):
            yield "ok"

    class _FakeFetcher:
        @classmethod
        async def create(cls, messages, *args, **kwargs):
            captured["messages"] = messages
            captured["kwargs"] = kwargs
            return _FakeFetcherInstance()

    with (
        patch.object(message_module, "MessageFetcher", _FakeFetcher),
        patch.object(message_module, "get_model_provider", AsyncMock(return_value="openai")),
    ):
        assert await message_module.MessageQueue.run_cache_heartbeat(queue) is True

    assert captured["trace_id"] == "qq_1:3"
    assert captured["messages"][0] == {"role": "system", "content": "同前缀"}
    assert captured["messages"][-1]["role"] == "user"
    assert "缓存心跳" in captured["messages"][-1]["content"]
    assert captured["kwargs"]["tool_choice"] == "none"
    assert captured["kwargs"]["max_tokens"] == 8
    # 工具定义保持完整（只是非笔记工具在调用时被拒绝）
    assert [item["func"].__name__ for item in captured["kwargs"]["functions"]] == ["push_note", "send_message"]
    assert queue.background_fetch_active is False
    assert recorded == ["request_time"]


async def test_run_cache_heartbeat_is_openai_only() -> None:
    import importlib

    message_module = importlib.import_module("nonebot_plugin_chat.core.message")
    queue = message_module.MessageQueue.__new__(message_module.MessageQueue)
    queue.fetcher_lock = asyncio.Lock()
    queue.background_fetch_active = False
    queue.processor = SimpleNamespace(session=SimpleNamespace(session_id="qq_1"))

    with (
        patch.object(message_module, "get_model_provider", AsyncMock(return_value="gemini")),
        patch.object(message_module, "MessageFetcher") as fetcher,
    ):
        assert await message_module.MessageQueue.run_cache_heartbeat(queue) is False

    fetcher.create.assert_not_called()
