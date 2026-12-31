"""待定笔记测试：

- 待定笔记不再随口才消息条数 / 事件总结触发，而是由「累计消息数 + 会话空闲达到
  滑动窗口触发时间 90%」或每日定时重置前触发；
- 生成后立即跑一轮独立的记忆整理请求（同一 system prompt / 工具定义，只允许笔记工具），
  结果作为 trigger mode 为 none 的事件推回原会话。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


def _fake_processor(get_cached_messages_string: AsyncMock | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        _pending_note_lock=asyncio.Lock(),
        _next_pending_note_id=0,
        pending_notes={},
        session=SimpleNamespace(
            session_id="pytest_pending_notes_group",
            get_cached_messages_string=get_cached_messages_string or AsyncMock(return_value="不应被调用"),
        ),
    )


def _fake_note_manager() -> SimpleNamespace:
    return SimpleNamespace(get_notes=AsyncMock(return_value=[]))


def _make_cycle_processor(pending_count: int = 0, pending_notes: dict | None = None) -> SimpleNamespace:
    """构造只实现待定笔记触发 / 整理流程所需字段的 processor"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = processor_module.MessageProcessor.__new__(processor_module.MessageProcessor)
    processor.enabled = True
    processor.pending_note_message_count = pending_count
    processor.pending_notes = dict(pending_notes or {})
    processor._next_pending_note_id = 0
    processor._pending_note_lock = asyncio.Lock()
    processor._pending_note_cycle_lock = asyncio.Lock()
    processor._pending_note_cycle_scheduled = False
    processor._memory_round_active = False
    processor._memory_round_added_notes = []
    processor._message_processing = False
    processor.openai_messages = SimpleNamespace(
        context=SimpleNamespace(locked=False),
        fetcher_lock=SimpleNamespace(locked=lambda: False),
        run_memory_round=AsyncMock(return_value=True),
    )
    processor.session = SimpleNamespace(
        session_id="pytest_cycle",
        message_queue=[],
        last_activate=datetime.now(),
        text=AsyncMock(side_effect=lambda key, *args: f"{key}:{args}"),
        post_event=AsyncMock(),
        get_cached_messages_string=AsyncMock(return_value=""),
    )
    processor.analyze_pending_notes = AsyncMock()
    return processor


async def test_analyze_pending_notes_uses_provided_history() -> None:
    """传入聊天记录时不再另外读取缓存消息"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    get_cached_messages_string = AsyncMock(return_value="旧的缓存消息")
    processor = _fake_processor(get_cached_messages_string)

    with (
        patch.object(processor_module, "get_message_text", AsyncMock(return_value="提示词")),
        patch.object(processor_module, "generate_message", lambda text, role: {"role": role, "content": text}),
        patch.object(
            processor_module,
            "fetch_message",
            AsyncMock(return_value='[{"content": "小明喜欢排球", "keywords": "小明 排球", "expire_hours": 720}]'),
        ),
        patch.object(processor_module, "get_context_notes", AsyncMock(return_value=_fake_note_manager())),
    ):
        await processor_module.MessageProcessor.analyze_pending_notes(processor, "[10:00:00][小明]: 我喜欢排球")

    get_cached_messages_string.assert_not_awaited()
    assert processor.pending_notes[0]["content"] == "小明喜欢排球"
    assert processor.pending_notes[0]["keywords"] == "小明 排球"
    assert processor._next_pending_note_id == 1


async def test_analyze_pending_notes_falls_back_to_cached_messages() -> None:
    """未传聊天记录时回退到最近 50 条缓存消息"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    get_cached_messages_string = AsyncMock(return_value="[10:00:00][小明]: 我喜欢排球")
    processor = _fake_processor(get_cached_messages_string)

    with (
        patch.object(processor_module, "get_message_text", AsyncMock(return_value="提示词")),
        patch.object(processor_module, "generate_message", lambda text, role: {"role": role, "content": text}),
        patch.object(processor_module, "fetch_message", AsyncMock(return_value="[]")),
        patch.object(processor_module, "get_context_notes", AsyncMock(return_value=_fake_note_manager())),
    ):
        await processor_module.MessageProcessor.analyze_pending_notes(processor)

    get_cached_messages_string.assert_awaited_once()
    assert processor.pending_notes == {}


async def test_analyze_pending_notes_skips_empty_history() -> None:
    """空聊天记录不会发起模型请求"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = _fake_processor()

    with patch.object(processor_module, "fetch_message", AsyncMock()) as fetch:
        await processor_module.MessageProcessor.analyze_pending_notes(processor, "   ")

    fetch.assert_not_awaited()


async def test_pending_note_due_requires_message_threshold_and_idle_ratio() -> None:
    """同时满足「消息数达到阈值」与「空闲达到滑动窗口的 90%」才触发"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()
    processor = _make_cycle_processor(pending_count=19)
    processor.session.last_activate = now - timedelta(seconds=600)

    with patch.object(processor_module, "get_sliding_window_idle_seconds", AsyncMock(return_value=600)):
        # 消息数不够，即使空闲超过窗口也不触发
        assert await processor_module.MessageProcessor.is_pending_note_due(processor, now) is False

        # 消息数够了但空闲还没到 90%（540s）
        processor.pending_note_message_count = 20
        processor.session.last_activate = now - timedelta(seconds=539)
        assert await processor_module.MessageProcessor.is_pending_note_due(processor, now) is False

        # 达到 90% 后触发
        processor.session.last_activate = now - timedelta(seconds=540)
        assert await processor_module.MessageProcessor.is_pending_note_due(processor, now) is True


async def test_pending_note_not_due_while_busy() -> None:
    """有排队消息或上下文被锁定时不触发，避免打断正常回复"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    now = datetime.now()
    processor = _make_cycle_processor(pending_count=20)
    processor.session.last_activate = now - timedelta(seconds=600)

    with patch.object(processor_module, "get_sliding_window_idle_seconds", AsyncMock(return_value=600)):
        assert await processor_module.MessageProcessor.is_pending_note_due(processor, now) is True

        processor.openai_messages.context.locked = True
        assert await processor_module.MessageProcessor.is_pending_note_due(processor, now) is False
        processor.openai_messages.context.locked = False

        processor.session.message_queue = [("event", ("在排队的事件", "none"))]
        assert await processor_module.MessageProcessor.is_pending_note_due(processor, now) is False


async def test_run_pending_note_cycle_generates_and_posts_result() -> None:
    """生成待定笔记后立即跑记忆整理，成功后清空待定笔记并推送结果事件（trigger=none）"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = _make_cycle_processor(pending_count=3)

    async def fake_analyze(chat_history=None):
        processor.pending_notes[0] = {
            "content": "小明喜欢排球",
            "keywords": "小明 排球",
            "expire_hours": 72,
            "name": "小明",
        }

    async def fake_round(event_text):
        # 模拟模型在整理轮次里调用 apply_pending_note 创建了新笔记
        processor.record_memory_round_note({"content": "小明喜欢排球", "id": 7})
        return True

    processor.analyze_pending_notes = AsyncMock(side_effect=fake_analyze)
    processor.openai_messages.run_memory_round = AsyncMock(side_effect=fake_round)

    result = await processor_module.MessageProcessor.run_pending_note_cycle(processor)

    processor.analyze_pending_notes.assert_awaited_once()
    assert processor.pending_note_message_count == 0
    assert processor.pending_notes == {}
    assert result == [{"content": "小明喜欢排球", "id": 7}]

    event_text = processor.openai_messages.run_memory_round.await_args.args[0]
    assert "pending_note.organize_event" in event_text
    assert "小明喜欢排球" in event_text
    processor.session.post_event.assert_awaited_once()
    assert processor.session.post_event.await_args.args[1] == "none"


async def test_run_pending_note_cycle_keeps_notes_when_round_fails() -> None:
    """记忆整理请求失败时保留待定笔记、不推送结果事件，等待下一次触发再试"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = _make_cycle_processor(
        pending_count=0,
        pending_notes={0: {"content": "候选内容", "keywords": "", "expire_hours": 72, "name": ""}},
    )
    processor.openai_messages.run_memory_round = AsyncMock(return_value=False)

    result = await processor_module.MessageProcessor.run_pending_note_cycle(processor)

    assert result is None
    assert 0 in processor.pending_notes
    processor.session.post_event.assert_not_awaited()


def test_memory_round_trace_id_keeps_gemini_suffix() -> None:
    """OpenAI 与正常请求共用 trace id，Gemini 保持 :memory 后缀不变"""
    import importlib

    message_module = importlib.import_module("nonebot_plugin_chat.core.message")

    assert message_module.memory_round_trace_id("openai", "qq_1:3") == "qq_1:3"
    assert message_module.memory_round_trace_id("gemini", "qq_1:3") == "qq_1:3:memory"


def test_record_memory_round_note_only_when_round_active() -> None:
    """只有记忆整理轮次进行中才记录新增笔记，正常聊天里的 push_note 不会被算进去"""
    import importlib

    processor_module = importlib.import_module("nonebot_plugin_chat.core.processor")
    processor = _make_cycle_processor()

    processor_module.MessageProcessor.record_memory_round_note(processor, {"content": "普通聊天里写的笔记"})
    assert processor._memory_round_added_notes == []

    processor._memory_round_active = True
    processor_module.MessageProcessor.record_memory_round_note(processor, {"content": "整理出来的笔记", "id": 3})
    assert processor._memory_round_added_notes == [{"content": "整理出来的笔记", "id": 3}]


async def test_restrict_memory_round_functions_keeps_schema_and_blocks_other_tools() -> None:
    """记忆整理轮次保留完整工具定义（命中缓存），但非笔记工具调用会被拒绝"""
    from nonebot_plugin_chat.core.message import restrict_memory_round_functions

    async def push_note():
        return "笔记已保存"

    async def send_message():
        return "消息已发送"

    push_definition = {
        "type": "string",
        "description": "笔记内容",
        "required": True,
    }
    functions = [
        {"func": push_note, "description": "添加笔记", "parameters": {"text": push_definition}},
        {"func": send_message, "description": "发送消息", "parameters": {}},
    ]

    restricted = restrict_memory_round_functions(functions)

    assert [item["func"].__name__ for item in restricted] == ["push_note", "send_message"]
    # 工具定义（名字 / 描述 / 参数）保持不变，否则会破坏前缀缓存
    assert restricted[1]["description"] == "发送消息"
    assert restricted[1]["parameters"] == {}
    # 笔记工具照常执行，其它工具返回拒绝结果
    assert restricted[0]["func"] is push_note
    assert await restricted[0]["func"]() == "笔记已保存"
    assert (
        await restricted[1]["func"](message_content="你好")
        == "记忆整理轮次只能使用笔记相关工具，不能使用 send_message。"
    )


async def test_run_memory_round_uses_same_prefix_and_restricted_tools() -> None:
    """记忆整理请求复用当前上下文前缀与完整工具表，只把非笔记工具的执行替换为拒绝"""
    import importlib

    message_module = importlib.import_module("nonebot_plugin_chat.core.message")
    queue = message_module.MessageQueue.__new__(message_module.MessageQueue)
    queue.fetcher_lock = asyncio.Lock()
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
        def __init__(self) -> None:
            self.messages: list = []

        def set_custom_trace_id(self, trace_id: str) -> None:
            captured["trace_id"] = trace_id

        async def fetch_message_stream(self):
            yield "思考"

    class _FakeFetcherInstance:
        def __init__(self) -> None:
            self.session = _FakeFetcherSession()

        async def fetch_message_stream(self):
            yield "思考"

    class _FakeFetcher:
        @classmethod
        async def create(cls, messages, *args, **kwargs):
            captured["messages"] = messages
            captured["functions"] = kwargs["functions"]
            return _FakeFetcherInstance()

    with (
        patch.object(message_module, "MessageFetcher", _FakeFetcher),
        patch.object(message_module, "get_model_provider", AsyncMock(return_value="openai")),
    ):
        result = await message_module.MessageQueue.run_memory_round(queue, "[00:00:00]: 记忆整理事件")

    assert result is True
    # 原上下文前缀原样保留，只追加一条记忆整理事件
    assert captured["messages"][0] == {"role": "system", "content": "同前缀"}
    assert captured["messages"][-1]["role"] == "user"
    assert "记忆整理事件" in captured["messages"][-1]["content"]
    # 工具名与定义保持不变（保证前缀缓存命中），但非笔记工具的执行被拒绝
    sent_tools = captured["functions"]
    assert [item["func"].__name__ for item in sent_tools] == ["push_note", "send_message"]
    assert sent_tools[1]["description"] == "发送消息"
    assert sent_tools[1]["parameters"] == {}
    assert (
        await sent_tools[1]["func"](message_content="你好")
        == "记忆整理轮次只能使用笔记相关工具，不能使用 send_message。"
    )
    # OpenAI 复用正常 Chat 的 trace id，刷新同一份前缀缓存（Gemini 才保留 :memory）
    assert captured["trace_id"] == "qq_1:3"
    # 请求结束后记录了请求时间，供 heartbeat / TTL 判断缓存有效期
    assert recorded == ["request_time"]
