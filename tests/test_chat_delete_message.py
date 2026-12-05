"""chat 的 delete_message 工具：撤回自己发的消息并退还实际消耗的 Token

覆盖：撤回后退还 Token（只退实际扣掉的量）、从会话展示记录里移除、只允许撤回
自己发送的消息、按适配器选择删除接口、以及重复撤回 / 不支持平台的失败路径。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest


class _FakeSession:
    """MessageProcessor / delete_message 需要的最小会话"""

    lang_str = "zh_hans"
    session_id = "qq_group-1"

    def __init__(self, bot: Any, session_type: str = "group") -> None:
        from nonebot_plugin_chat.core.session.base import SessionQueue

        self.bot = bot
        self.target = SimpleNamespace(id="group-openid")
        self.adapter_group_id = "group-openid"
        self.session_type = session_type
        self.last_activate = None
        self.processor: Any = None
        self.message_queue = SessionQueue(lambda: None)

    def get_session_type(self) -> str:
        return self.session_type

    def is_napcat_bot(self) -> bool:
        return False

    async def text(self, key: str, *args: Any) -> str:
        return key if not args else f"{key}:{':'.join(str(arg) for arg in args)}"

    async def format_message(self, text: str) -> Any:
        from nonebot_plugin_alconna import UniMessage

        return UniMessage().text(text)

    @property
    def cached_messages(self) -> list[Any]:
        return self.processor.openai_messages.context.cached_messages

    async def on_cache_posted(self) -> None:
        return None


def _make_processor(bot: Any, session_type: str = "group") -> tuple[Any, Any]:
    from nonebot_plugin_chat.core.processor import MessageProcessor

    session = _FakeSession(bot, session_type)
    processor = MessageProcessor(session)  # type: ignore[arg-type]
    session.processor = processor
    # 回复增强会读数据库并请求模型，测试里一律按「未增强」处理
    processor.enhancer.process = AsyncMock(side_effect=lambda content: (content, False))
    return session, processor


def _ob11_bot() -> Any:
    from nonebot.adapters.onebot.v11 import Bot as OB11Bot

    bot = MagicMock(spec=OB11Bot)
    bot.delete_msg = AsyncMock()
    return bot


def _qq_bot() -> Any:
    from nonebot.adapters.qq import Bot as QQBot

    bot = MagicMock(spec=QQBot)
    bot.delete_c2c_message = AsyncMock()
    bot.delete_group_message = AsyncMock()
    return bot


def _patch_send(monkeypatch: pytest.MonkeyPatch, message_id: str | int) -> None:
    from nonebot_plugin_alconna import UniMessage

    async def fake_send(_self: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(msg_ids=[{"message_id": message_id}])

    monkeypatch.setattr(UniMessage, "send", fake_send)


async def test_send_then_delete_refunds_token_and_removes_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """撤回一条已发送消息：Token 回到发送前的值，展示记录里也查不到它"""
    from nonebot_plugin_chat.utils.token_cost import calculate_token_cost

    bot = _ob11_bot()
    _, processor = _make_processor(bot)
    processor.token_bucket.token = 1.2
    # OneBot V11 的 receipt 里 message_id 是整数，模型看到的是它的字符串形式
    _patch_send(monkeypatch, 1001)

    content = "这句话说错了，等我想清楚再重新说一遍。"
    await processor.send_message(content)

    cost = calculate_token_cost(content)
    assert cost > 0
    assert processor.token_bucket.get() == pytest.approx(1.2 - cost)
    assert processor.sent_message_refunds["1001"] == pytest.approx(cost)
    assert processor.openai_messages.context.find_sent_message("1001") is not None

    result = await processor.delete_message("1001")

    assert result.startswith("message.deleted")
    assert "message.delete_refunded" in result
    assert processor.token_bucket.get() == pytest.approx(1.2)
    assert "1001" not in processor.sent_message_refunds
    assert processor.openai_messages.context.find_sent_message("1001") is None
    bot.delete_msg.assert_awaited_once_with(message_id=1001)


async def test_delete_refunds_only_the_actually_deducted_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Token 池有下限：从 -1.5 发长消息只扣到 -2，撤回也只能退 0.5"""
    bot = _ob11_bot()
    _, processor = _make_processor(bot)
    processor.token_bucket.token = -1.5
    # 被 @ / 重要事件触发的轮次允许在 Token 为负时发送
    processor.important_turn_quota = True
    _patch_send(monkeypatch, "1002")

    await processor.send_message("说" * 120)

    assert processor.token_bucket.get() == pytest.approx(-2.0)
    assert processor.sent_message_refunds["1002"] == pytest.approx(0.5)

    await processor.delete_message("1002")

    assert processor.token_bucket.get() == pytest.approx(-1.5)


async def test_delete_rejects_unknown_and_user_message_ids() -> None:
    """只能撤回自己发送的消息：未知 ID 与用户消息的 ID 都必须被拒绝，且不调用平台接口"""
    bot = _ob11_bot()
    _, processor = _make_processor(bot)

    assert (await processor.delete_message("not-sent")).startswith("message.delete_not_found")

    # 被拦截的用户消息同样是 display-only，但它是用户发的，不能被当成撤回对象
    await processor.openai_messages.context.push_user_message(
        "用户说的话",
        data={"self": False, "message_id": "u-1", "nickname": "小明"},
        display_only=True,
    )
    assert (await processor.delete_message("u-1")).startswith("message.delete_not_found")
    bot.delete_msg.assert_not_awaited()


async def test_delete_uses_qq_group_and_c2c_endpoints() -> None:
    """QQ 官方适配器按会话类型选择群 / 私聊删除接口"""
    bot = _qq_bot()
    _, group_processor = _make_processor(bot)
    group_processor.sent_message_refunds["g-msg"] = 0.0

    assert (await group_processor.delete_message("g-msg")).startswith("message.deleted")
    bot.delete_group_message.assert_awaited_once_with(group_openid="group-openid", message_id="g-msg")

    _, private_processor = _make_processor(bot, session_type="private")
    private_processor.session.target = SimpleNamespace(id="user-openid")
    private_processor.sent_message_refunds["p-msg"] = 0.0

    assert (await private_processor.delete_message("p-msg")).startswith("message.deleted")
    bot.delete_c2c_message.assert_awaited_once_with(openid="user-openid", message_id="p-msg")


async def test_delete_on_unsupported_adapter_does_not_refund() -> None:
    """当前平台不支持撤回时返回失败提示，并保留 Token（消息还在平台上）"""
    from nonebot.adapters import Bot as BaseBot

    bot = MagicMock(spec=BaseBot)
    _, processor = _make_processor(bot)
    processor.token_bucket.token = 0.5
    processor.sent_message_refunds["m-1"] = 2.0

    result = await processor.delete_message("m-1")

    assert result.startswith("message.delete_failed")
    assert processor.token_bucket.get() == pytest.approx(0.5)
    assert processor.sent_message_refunds["m-1"] == pytest.approx(2.0)


async def test_delete_failure_keeps_refund_and_can_be_retried() -> None:
    """平台调用抛错时不退还 Token、不移除展示记录；撤回成功后不能重复退还"""
    bot = _ob11_bot()
    _, processor = _make_processor(bot)
    processor.token_bucket.token = 1.0
    processor.sent_message_refunds["2002"] = 1.0
    await processor.openai_messages.context.push_assistant_message(
        "说错的话",
        data={"self": True, "message_id": "2002", "nickname": "Moonlark"},
        display_only=True,
    )
    bot.delete_msg.side_effect = RuntimeError("api down")

    result = await processor.delete_message("2002")

    assert result.startswith("message.delete_error")
    assert processor.token_bucket.get() == pytest.approx(1.0)
    assert processor.sent_message_refunds["2002"] == pytest.approx(1.0)
    assert processor.openai_messages.context.find_sent_message("2002") is not None

    bot.delete_msg.side_effect = None
    assert (await processor.delete_message("2002")).startswith("message.deleted")
    assert processor.token_bucket.get() == pytest.approx(2.0)

    # 同一条消息第二次撤回必须失败，不能再退一次 Token
    assert (await processor.delete_message("2002")).startswith("message.delete_not_found")
    assert processor.token_bucket.get() == pytest.approx(2.0)
    assert bot.delete_msg.await_count == 2
