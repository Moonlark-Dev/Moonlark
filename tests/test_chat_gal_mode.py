"""私聊备选回复（``/gal-mode``）的回归测试

覆盖发送缓存的先进先出、备选回复清洗、一轮结束时的最终消息发送、主动停止时
丢弃缓存，以及 ``/gal-mode on|off`` 的落库逻辑。
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest


def _make_manager() -> tuple[Any, Any]:
    """构造一个最小可用的 GalModeManager"""
    from nonebot_plugin_chat.core.gal_mode import GalModeManager

    session = SimpleNamespace(
        session_id="qq_1",
        nickname="小明",
        cached_messages=[],
        get_session_type=lambda: "private",
    )
    processor = SimpleNamespace(
        session=session,
        openai_messages=SimpleNamespace(last_thought=None),
        _latest_reasioning_content_cache="",
    )
    manager = GalModeManager(processor)
    manager._active = True
    return manager, processor


async def test_enqueue_keeps_current_message_and_flushes_previous() -> None:
    """每次 send_message 缓存当前消息，并把上一条挤出缓存的消息交回发送"""
    manager, _ = _make_manager()

    assert await manager.enqueue("第一条", None, 0) is None
    flushed = await manager.enqueue("第二条", "msg-1", 0)

    assert flushed is not None
    assert flushed.content == "第一条"
    assert flushed.reply_message_id is None
    assert manager.pending_contents == ["第二条"]
    assert manager.should_buffer()


async def test_has_sent_since_uses_buffered_messages() -> None:
    """本轮缓存过的消息在 Jev 判定里视为已发送，避免被误判漏发"""
    manager, _ = _make_manager()
    since = datetime.now()
    assert not manager.has_sent_since(since)

    await manager.enqueue("你好", None, 0)

    assert manager.has_sent_since(since)


def test_sanitize_suggestions_trims_dedupes_and_limits() -> None:
    """备选回复要清洗空白、去重、限制长度与条数"""
    from nonebot_plugin_chat.core.gal_mode import MAX_SUGGESTION_LENGTH, GalModeManager

    replies = [
        "  第一条\n",
        "第一条",
        "",
        "x" * (MAX_SUGGESTION_LENGTH + 20),
        "第三条",
        "第四条",
    ]

    suggestions = GalModeManager._sanitize_suggestions(replies)

    assert suggestions[0] == "第一条"
    assert len(suggestions[0]) == 3
    assert suggestions[1] == "x" * MAX_SUGGESTION_LENGTH
    assert suggestions[2] == "第三条"
    assert len(suggestions) == 3


async def test_finish_round_sends_last_message_with_suggestions() -> None:
    """一轮结束时把最后一条缓存消息连同备选回复一起发出"""
    manager, processor = _make_manager()
    processor.deliver_buffered_message = AsyncMock()
    manager._generate_suggestions = AsyncMock(return_value=["选项一", "选项二"])
    await manager.enqueue("最后一条", None, 0)

    stream_suggestions = await manager.finish_round()

    processor.deliver_buffered_message.assert_awaited_once()
    message, suggestions = processor.deliver_buffered_message.await_args.args
    assert message.content == "最后一条"
    assert suggestions == ["选项一", "选项二"]
    # 备选回复已经跟随缓存消息发出，不再交给流式消息
    assert stream_suggestions == []
    assert not manager.should_buffer()
    assert manager.pending_contents == []


async def test_finish_round_without_messages_does_nothing() -> None:
    """本轮没有调用 send_message 时不生成备选回复、也不发送消息"""
    manager, processor = _make_manager()
    processor.deliver_buffered_message = AsyncMock()
    manager._generate_suggestions = AsyncMock(return_value=[])

    await manager.finish_round()

    manager._generate_suggestions.assert_not_awaited()
    processor.deliver_buffered_message.assert_not_awaited()


async def test_finish_round_returns_suggestions_for_streamed_messages() -> None:
    """流式发送的消息不进入缓存，备选回复交给流式消息结束片附带"""
    manager, processor = _make_manager()
    processor.deliver_buffered_message = AsyncMock()
    manager._generate_suggestions = AsyncMock(return_value=["选项一", "选项二"])

    manager.record_streamed_message("已经流式发出的消息")

    stream_suggestions = await manager.finish_round()

    assert stream_suggestions == ["选项一", "选项二"]
    processor.deliver_buffered_message.assert_not_awaited()
    manager._generate_suggestions.assert_awaited_once()
    # 流式消息只记录到本轮发送记录里，不进入发送缓存
    assert manager.pending_contents == []


async def test_generation_failure_still_sends_message() -> None:
    """备选回复生成失败时仍要发出最终消息（只是没有按钮）"""
    manager, processor = _make_manager()
    processor.deliver_buffered_message = AsyncMock()
    manager._generate_suggestions = AsyncMock(side_effect=RuntimeError("LLM 不可用"))
    await manager.enqueue("最后一条", None, 0)

    await manager.finish_round()

    message, suggestions = processor.deliver_buffered_message.await_args.args
    assert message.content == "最后一条"
    assert suggestions == []


async def test_abort_round_discards_buffered_message() -> None:
    """主动停止/超时后不再补发缓存消息"""
    manager, processor = _make_manager()
    processor.deliver_buffered_message = AsyncMock()
    manager._generate_suggestions = AsyncMock(return_value=["选项"])
    await manager.enqueue("不该发出的消息", None, 0)

    manager.abort_round()
    await manager.finish_round()

    processor.deliver_buffered_message.assert_not_awaited()
    assert not manager.should_buffer()


async def test_begin_round_snapshots_recent_messages_and_resets_buffer() -> None:
    """一轮开始时清空上一轮缓存，并记录回复前的最近 5 条对话"""
    manager, processor = _make_manager()
    manager._buffer.append(object())  # 上一轮残留
    manager._load_enabled = AsyncMock(return_value=True)
    processor.session.cached_messages = [
        {"nickname": "小明", "content": f"消息{i}", "self": False} for i in range(6)
    ] + [{"nickname": "Moonlark", "content": "我发过的", "self": True}]

    await manager.begin_round()

    assert manager.should_buffer()
    assert manager.pending_contents == []
    assert len(manager._recent_messages) == 5
    assert manager._recent_messages[-1] == "Moonlark: 我发过的"
    assert manager._recent_messages[0] == "小明: 消息2"


async def test_send_message_buffers_then_flushes_previous() -> None:
    """MessageProcessor.send_message 在缓存生效时只发送被挤出的上一条消息"""
    from nonebot_plugin_chat.core.processor import MessageProcessor

    manager, _ = _make_manager()
    processor = SimpleNamespace(
        gal_mode=manager,
        session=SimpleNamespace(
            get_session_type=lambda: "private",
            text=AsyncMock(return_value="消息发送成功。"),
        ),
        _deliver_message=AsyncMock(return_value="msg-id"),
    )

    result = await MessageProcessor.send_message(processor, "第一条")

    assert result == "消息发送成功。"
    processor._deliver_message.assert_not_awaited()

    result = await MessageProcessor.send_message(processor, "第二条")

    assert result == "消息发送成功。"
    processor._deliver_message.assert_awaited_once_with("第一条", None, 0)
    assert manager.pending_contents == ["第二条"]


async def test_gal_mode_command_persists_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """``/gal-mode on|off`` 写入 PrivateChatConfig.gal_mode"""
    from nonebot_plugin_chat.matcher import gal_mode as module

    class _Stop(Exception):
        pass

    finished: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_finish(key: str, user_id: str, *args: Any) -> None:
        finished.append((key, args))
        raise _Stop

    monkeypatch.setattr(module, "private_message", AsyncMock(return_value=True))
    monkeypatch.setattr(module.lang, "finish", fake_finish)

    session = SimpleNamespace(get=AsyncMock(return_value=None), merge=AsyncMock(), commit=AsyncMock())
    message = SimpleNamespace(extract_plain_text=lambda: "on")

    with pytest.raises(_Stop):
        await module._(event=SimpleNamespace(), session=session, message=message, user_id="123")

    config = session.merge.await_args.args[0]
    assert config.user_id == "123"
    assert config.enabled is True
    assert config.gal_mode is True
    # 流式发送默认关闭，但不再是互斥关系：新记录只写 gal_mode
    assert config.stream is False
    assert finished[0][0] == "command.gal_mode.enabled"

    existing = SimpleNamespace(enabled=True, gal_mode=False, stream=True)
    session = SimpleNamespace(get=AsyncMock(return_value=existing), merge=AsyncMock(), commit=AsyncMock())

    with pytest.raises(_Stop):
        await module._(
            event=SimpleNamespace(),
            session=session,
            message=SimpleNamespace(extract_plain_text=lambda: "on"),
            user_id="123",
        )

    assert existing.gal_mode is True
    # 开启备选回复不再关闭流式发送
    assert existing.stream is True
    assert finished[-1][0] == "command.gal_mode.enabled"

    with pytest.raises(_Stop):
        await module._(
            event=SimpleNamespace(),
            session=session,
            message=SimpleNamespace(extract_plain_text=lambda: "off"),
            user_id="123",
        )

    assert existing.gal_mode is False
    assert existing.stream is True
    assert finished[-1][0] == "command.gal_mode.disabled"


async def test_gal_mode_command_is_private_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """群聊中使用 ``/gal-mode`` 只提示私聊可用，不写库"""
    from nonebot_plugin_chat.matcher import gal_mode as module

    class _Stop(Exception):
        pass

    finished: list[str] = []

    async def fake_finish(key: str, user_id: str, *args: Any) -> None:
        finished.append(key)
        raise _Stop

    monkeypatch.setattr(module, "private_message", AsyncMock(return_value=False))
    monkeypatch.setattr(module.lang, "finish", fake_finish)
    session = SimpleNamespace(get=AsyncMock(), merge=AsyncMock(), commit=AsyncMock())

    with pytest.raises(_Stop):
        await module._(
            event=SimpleNamespace(),
            session=session,
            message=SimpleNamespace(extract_plain_text=lambda: "on"),
            user_id="123",
        )

    assert finished == ["command.gal_mode.private_only"]
    session.merge.assert_not_awaited()


async def test_gal_mode_command_reports_current_state_without_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不带参数时只回报当前状态"""
    from nonebot_plugin_chat.matcher import gal_mode as module

    class _Stop(Exception):
        pass

    finished: list[str] = []

    async def fake_finish(key: str, user_id: str, *args: Any) -> None:
        finished.append(key)
        raise _Stop

    monkeypatch.setattr(module, "private_message", AsyncMock(return_value=True))
    monkeypatch.setattr(module.lang, "finish", fake_finish)
    session = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(enabled=True, gal_mode=True)),
        merge=AsyncMock(),
        commit=AsyncMock(),
    )

    with pytest.raises(_Stop):
        await module._(
            event=SimpleNamespace(),
            session=session,
            message=SimpleNamespace(extract_plain_text=lambda: ""),
            user_id="123",
        )

    assert finished == ["command.gal_mode.current_on"]
    session.merge.assert_not_awaited()


async def test_gal_mode_prompt_renders_expected_inputs() -> None:
    """候选回复提示词包含全部参考信息与 JSON 输出要求"""
    from nonebot_plugin_openai.utils.message import get_message_text

    system = await get_message_text("gal_mode/system.md.jinja")
    user = await get_message_text(
        "gal_mode/user.md.jinja",
        recent_messages="小明: 你好\nMoonlark: 晚上好",
        sent_messages="- 晚上好呀",
        thought="今天也很有精神",
        mood="开心",
        mood_intensity=0.6,
        mood_reason="被夸了",
        tiredness=12,
        nickname="小明",
    )

    assert '"replies"' in system
    assert "1~3" in system
    assert "最多 20 个汉字" in system
    # 备选回复要以用户（而不是 Moonlark）的身份生成
    assert "不是 Moonlark 本人" in system
    assert "此用户的第一人称口吻" in system
    for expected in ("小明: 你好", "晚上好呀", "今天也很有精神", "开心", "0.6", "被夸了", "12%", "小明"):
        assert expected in user
    # 提示词里 Moonlark 的信息要标注清楚属于 Moonlark，避免模型误当成自己的
    assert "## Moonlark 这一轮发出的消息" in user
    assert "## Moonlark 的思考" in user
    assert "## 你" in user


class _FakeAdapter:
    @staticmethod
    def get_name() -> str:
        return "QQ"


class _FakeQQBot:
    """仅用于 isinstance(bot, QQBot) 判断的假机器人"""

    adapter = _FakeAdapter()


class _FakeUniMessage:
    """记录 reply / send 调用的假 UniMessage"""

    instances: list["_FakeUniMessage"] = []

    def __init__(self, text: str = "") -> None:
        self.content = text
        self.reply_id: str | None = None
        self.send = AsyncMock(return_value=SimpleNamespace(msg_ids=[{"message_id": "mid-1"}]))
        _FakeUniMessage.instances.append(self)

    def reply(self, reply_id: str) -> "_FakeUniMessage":
        self.reply_id = reply_id
        return self

    def extract_plain_text(self) -> str:
        return self.content


def _make_qq_private_target() -> Any:
    from nonebot_plugin_alconna import Target

    return Target("openid", private=True, source="event-mid", extra={"qq.reply_seq": 5})


def _make_deliver_processor(
    monkeypatch: pytest.MonkeyPatch,
    formatted_text: str,
    *,
    target: Any = None,
) -> Any:
    """构造调用 _deliver_message 需要的最小 processor"""
    import nonebot_plugin_chat.core.processor as module
    from nonebot_plugin_chat.core.processor import MessageProcessor

    _FakeUniMessage.instances.clear()
    monkeypatch.setattr(module, "UniMessage", _FakeUniMessage)
    monkeypatch.setattr(module, "QQBot", _FakeQQBot)
    processor = MessageProcessor.__new__(MessageProcessor)
    processor.session = SimpleNamespace(
        format_message=AsyncMock(return_value=_FakeUniMessage(formatted_text)),
        target=target,
        bot=_FakeQQBot(),
        on_cache_posted=AsyncMock(),
        last_activate=None,
    )
    processor.consecutive_message_count = 0
    processor.openai_messages = SimpleNamespace(append_assistant_message=AsyncMock())
    processor.sent_message_refunds = {}
    processor._record_reply_timing = lambda *args, **kwargs: None
    return processor


async def test_deliver_message_sends_qq_auto_suggestions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QQ 官方私聊用 suggest_prompt 附带备选回复，不再走 markdown + 按钮"""
    import nonebot_plugin_chat.core.processor as module

    target = _make_qq_private_target()
    processor = _make_deliver_processor(monkeypatch, "你好喵", target=target)
    calls: list[dict[str, Any]] = []

    async def fake_send_c2c_message(bot: Any, openid: str, content: str, **kwargs: Any) -> dict[str, str]:
        calls.append({"openid": openid, "content": content, **kwargs})
        return {"id": "qq-mid"}

    monkeypatch.setattr(module, "send_c2c_message", fake_send_c2c_message)

    sent_msg_id = await processor._deliver_message(
        "你好喵",
        "reply-id",
        0,
        suggestions=["选项一", "x" * 30],
    )

    assert sent_msg_id == "qq-mid"
    assert len(calls) == 1
    call = calls[0]
    assert call["openid"] == "openid"
    assert call["content"] == "你好喵"
    assert call["msg_id"] == "event-mid"
    # 与适配器一致：发送前把 qq.reply_seq 递增后再使用
    assert call["msg_seq"] == 6
    assert target.extra["qq.reply_seq"] == 6
    assert call["message_reference"] == "reply-id"
    # 超过平台限制的备选回复在发送前截断到 20 个字
    assert call["suggest_prompt"] == [{"text": "选项一"}, {"text": "x" * 20}]
    # 没有走普通 UniMessage 发送
    assert _FakeUniMessage.instances[-1].send.await_count == 0
    processor.openai_messages.append_assistant_message.assert_awaited_once()


async def test_deliver_message_falls_back_when_auto_suggestions_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """自动建议发送失败时退回普通消息，避免消息丢失"""
    import nonebot_plugin_chat.core.processor as module

    processor = _make_deliver_processor(monkeypatch, "你好喵", target=_make_qq_private_target())

    async def fake_send_c2c_message(*args: Any, **kwargs: Any) -> dict[str, str]:
        raise RuntimeError("自动建议不可用")

    monkeypatch.setattr(module, "send_c2c_message", fake_send_c2c_message)

    sent_msg_id = await processor._deliver_message("你好喵", "reply-id", 0, suggestions=["选项一"])

    sent = _FakeUniMessage.instances[-1]
    assert sent_msg_id == "mid-1"
    assert sent.reply_id == "reply-id"
    sent.send.assert_awaited_once()


async def test_deliver_message_ignores_suggestions_for_other_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """其它适配器不支持自动建议：最后一条消息按普通消息发送"""
    import nonebot_plugin_chat.core.processor as module

    processor = _make_deliver_processor(monkeypatch, "你好喵")
    monkeypatch.setattr(module, "QQBot", type("NotQQBot", (), {}))

    await processor._deliver_message("你好喵", None, 0, suggestions=["选项一"])

    sent = _FakeUniMessage.instances[0]
    sent.send.assert_awaited_once()


async def test_deliver_message_sends_normal_text_without_suggestions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有备选回复时 QQ 私聊仍走普通发送"""
    import nonebot_plugin_chat.core.processor as module

    processor = _make_deliver_processor(monkeypatch, "你好喵", target=_make_qq_private_target())
    monkeypatch.setattr(module, "send_c2c_message", AsyncMock(side_effect=AssertionError("不应调用")))

    await processor._deliver_message("你好喵", None, 0)

    sent = _FakeUniMessage.instances[-1]
    sent.send.assert_awaited_once()
