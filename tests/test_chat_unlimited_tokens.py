"""chat 插件的额外 Token 申请审核测试：apply_unlimited_tokens 走 Decisions API 判定"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

if TYPE_CHECKING:
    import pytest


def _make_processor(
    *,
    session_type: str = "group",
    token: float = 0.5,
    active: bool = False,
    remaining: int = 0,
) -> tuple[Any, list[tuple[str, tuple[Any, ...]]]]:
    """构造调用 ``apply_unlimited_tokens`` 需要的最小 processor"""
    from nonebot_plugin_chat.core.processor import MessageProcessor

    sent: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_text(key: str, *args: Any) -> str:
        sent.append((key, args))
        return f"{key}{args}"

    session = SimpleNamespace(
        session_id="pytest_unlimited_group",
        lang_str="mlsid::--lang=zh_hans",
        get_session_type=lambda: session_type,
        get_cached_messages_string=AsyncMock(return_value="[10:00:00] 小明: 这个问题能详细讲讲吗"),
        text=fake_text,
    )
    processor = MessageProcessor.__new__(MessageProcessor)
    processor.session = session
    processor.token_bucket = SimpleNamespace(get=lambda: token)
    processor.unlimited_tokens_active = active
    processor.unlimited_tokens_remaining = remaining
    return processor, sent


def _noul(value: float) -> Any:
    from nonebot_plugin_decision.types import NoulAnswer

    return NoulAnswer(noul=value)


def _choice(value: str) -> Any:
    from nonebot_plugin_decision.types import ChoiceAnswer

    return ChoiceAnswer(choice=value, confidence=0.9)


async def test_apply_unlimited_tokens_approves_with_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    """approved Noul 达标时批准申请，按夹取后的条数开启豁免并返回判定理由"""
    from nonebot_plugin_chat.core.processor import MessageProcessor
    from nonebot_plugin_chat.utils import decision_judge

    processor, sent = _make_processor(token=0.5)
    captured: dict[str, Any] = {}

    async def fake_ask(state: Any, questions: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        captured["state"] = state
        captured["questions"] = questions
        captured["kwargs"] = kwargs
        return {"approved": _noul(0.85), "reason": _choice("approve_long_reply")}

    text_mock = AsyncMock(return_value="需要发送长回复回答用户的提问")
    monkeypatch.setattr(decision_judge, "ask", AsyncMock(side_effect=fake_ask))
    monkeypatch.setattr(decision_judge.decision_lang, "text", text_mock)

    result = await MessageProcessor.apply_unlimited_tokens(processor, "群里在问一个技术问题，需要详细回答", 15)

    assert result == "apply_unlimited_tokens.approved(10, '需要发送长回复回答用户的提问')"
    assert processor.unlimited_tokens_active is True
    assert processor.unlimited_tokens_remaining == 10
    assert sent == [("apply_unlimited_tokens.approved", (10, "需要发送长回复回答用户的提问"))]

    # 提交给 Decisions API 的状态：Token 余额、夹取后的申请条数、申请理由与最近聊天记录
    state = captured["state"]
    assert state == {
        "current_token": 0.5,
        "requested_message_count": 10,
        "reason": "群里在问一个技术问题，需要详细回答",
        "recent_messages": "[10:00:00] 小明: 这个问题能详细讲讲吗",
    }
    processor.session.get_cached_messages_string.assert_awaited_once_with(length=10, include_self_message=True)

    # 两个问题：是否批准（noul）与理由（choice），理由选项键为 ASCII
    questions = captured["questions"]
    assert set(questions) == {"approved", "reason"}
    assert questions["approved"].type == "noul"
    assert questions["reason"].type == "choice"
    assert set(questions["reason"].criteria) == {
        "approve_long_reply",
        "approve_multi_message",
        "approve_urgent",
        "approve_continue_conversation",
        "deny_insufficient_reason",
        "deny_low_activity",
        "deny_excessive_count",
        "deny_too_active",
    }
    assert captured["kwargs"] == {
        "lang_str": "mlsid::--lang=zh_hans",
        "identify": "Unlimited Token Review",
        "session_id": "pytest_unlimited_group",
    }
    text_mock.assert_awaited_once_with(
        "apply_unlimited_tokens.review.reason_criteria.approve_long_reply",
        "mlsid::--lang=zh_hans",
    )


async def test_apply_unlimited_tokens_denies_when_probability_low(monkeypatch: pytest.MonkeyPatch) -> None:
    """approved Noul 低于阈值时拒绝申请，不开启豁免"""
    from nonebot_plugin_chat.core.processor import MessageProcessor
    from nonebot_plugin_chat.utils import decision_judge

    processor, sent = _make_processor(token=0.5)

    async def fake_ask(_state: Any, _questions: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        return {"approved": _noul(0.2), "reason": _choice("deny_excessive_count")}

    text_mock = AsyncMock(return_value="申请的消息数量明显超出实际需要")
    monkeypatch.setattr(decision_judge, "ask", AsyncMock(side_effect=fake_ask))
    monkeypatch.setattr(decision_judge.decision_lang, "text", text_mock)

    result = await MessageProcessor.apply_unlimited_tokens(processor, "我就是想多发几条", 6)

    assert result == "apply_unlimited_tokens.denied('申请的消息数量明显超出实际需要',)"
    assert processor.unlimited_tokens_active is False
    assert processor.unlimited_tokens_remaining == 0
    assert sent == [("apply_unlimited_tokens.denied", ("申请的消息数量明显超出实际需要",))]
    text_mock.assert_awaited_once_with(
        "apply_unlimited_tokens.review.reason_criteria.deny_excessive_count",
        "mlsid::--lang=zh_hans",
    )


async def test_apply_unlimited_tokens_falls_back_when_reason_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    """理由选项与批准结果相反时退回该结果对应的通用理由，避免输出自相矛盾"""
    from nonebot_plugin_chat.core.processor import MessageProcessor
    from nonebot_plugin_chat.utils import decision_judge

    processor, _ = _make_processor()

    async def fake_ask(_state: Any, _questions: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        return {"approved": _noul(0.8), "reason": _choice("deny_low_activity")}

    text_mock = AsyncMock(side_effect=lambda key, *_args: f"TEXT:{key}")
    monkeypatch.setattr(decision_judge, "ask", AsyncMock(side_effect=fake_ask))
    monkeypatch.setattr(decision_judge.decision_lang, "text", text_mock)

    result = await MessageProcessor.apply_unlimited_tokens(processor, "需要接着解释", 3)

    assert result == "apply_unlimited_tokens.approved(3, 'TEXT:apply_unlimited_tokens.review.approved_reason')"
    text_mock.assert_awaited_once_with("apply_unlimited_tokens.review.approved_reason", "mlsid::--lang=zh_hans")


async def test_apply_unlimited_tokens_reports_error_when_decision_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decisions API 不可用或没有返回有效判定时返回审核失败，不改变豁免状态"""
    from nonebot_plugin_chat.core.processor import MessageProcessor
    from nonebot_plugin_chat.utils import decision_judge

    monkeypatch.setattr(decision_judge, "ask", AsyncMock(side_effect=RuntimeError("decision unavailable")))
    processor, _ = _make_processor(token=-1.0)
    result = await MessageProcessor.apply_unlimited_tokens(processor, "需要回答用户", 2)
    assert result == "apply_unlimited_tokens.review_error()"
    assert processor.unlimited_tokens_active is False
    assert processor.unlimited_tokens_remaining == 0

    # 只拿到了理由（没有有效的 approved 答案）同样视为审核失败
    monkeypatch.setattr(decision_judge, "ask", AsyncMock(return_value={"reason": _choice("approve_urgent")}))
    processor, _ = _make_processor(token=-1.0)
    result = await MessageProcessor.apply_unlimited_tokens(processor, "需要回答用户", 2)
    assert result == "apply_unlimited_tokens.review_error()"
    assert processor.unlimited_tokens_active is False


async def test_apply_unlimited_tokens_short_circuits_private_and_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """私聊与已有豁免权限时直接返回提示，不调用 Decisions API"""
    from nonebot_plugin_chat.core.processor import MessageProcessor
    from nonebot_plugin_chat.utils import decision_judge

    ask_spy = AsyncMock()
    monkeypatch.setattr(decision_judge, "ask", ask_spy)

    processor, sent = _make_processor(session_type="private")
    result = await MessageProcessor.apply_unlimited_tokens(processor, "需要回答用户", 2)
    assert result == "apply_unlimited_tokens.group_only()"
    assert sent == [("apply_unlimited_tokens.group_only", ())]

    processor, sent = _make_processor(active=True, remaining=3)
    result = await MessageProcessor.apply_unlimited_tokens(processor, "需要回答用户", 2)
    assert result == "apply_unlimited_tokens.already_active(3,)"
    assert sent == [("apply_unlimited_tokens.already_active", (3,))]

    ask_spy.assert_not_awaited()
