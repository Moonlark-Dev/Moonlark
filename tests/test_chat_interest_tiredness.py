"""兴趣度浮动困倦度（interest → tiredness）的回归测试

覆盖：
- 每轮回复判定后按 interest 降低困倦度，且只会降低、不会增加；
- 偏移有上限，连续高兴趣不会把困倦度从 99% 打到 1%；
- 会话权重：私聊 > 群聊，好感度越高权重越大，群聊取最近发言成员的平均好感度；
- 同一会话连续使用时权重衰减，空闲时向基础值恢复；
- 兴趣带来的困倦度减免会随时间衰减；
- 私聊 decision 包含 interest，但私聊的 interest 不影响触发概率。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest


def _make_session(
    monkeypatch: pytest.MonkeyPatch,
    session_type: str,
    messages: list[dict[str, Any]],
    favorabilities: dict[str, float],
) -> Any:
    """构造绕过初始化的会话对象，注入消息缓存与可控的用户好感度"""
    from nonebot_plugin_chat.core.session import base as base_module
    from nonebot_plugin_chat.core.session.group import GroupSession
    from nonebot_plugin_chat.core.session.private import PrivateSession

    async def fake_get_user(user_id: str) -> Any:
        return SimpleNamespace(get_fav=lambda: favorabilities.get(user_id, 0.0))

    monkeypatch.setattr(base_module, "get_user", fake_get_user)

    base_cls = PrivateSession if session_type == "private" else GroupSession

    class _TestSession(base_cls):
        def __init__(self) -> None:
            self._messages = messages
            self.interest_tiredness_weight = None
            self.interest_tiredness_weight_updated_at = datetime.now()
            self.ghot_coefficient = 1
            self.accumulated_text_length = 0
            self.last_interest = None
            self.last_interest_update_time = None

        @property
        def cached_messages(self) -> list[dict[str, Any]]:
            return self._messages

    return _TestSession()


def _make_sleep_controller() -> Any:
    """构造一个困倦度计算固定（基础值夹到 1.0）的 SleepController"""
    from nonebot_plugin_chat.core.ego.sleep_controller import SleepController

    controller = SleepController.__new__(SleepController)
    controller.sleep_state = False
    controller.sleep_begin_time = None
    controller.tiredness = 0.0
    controller.last_message_time = datetime.now()
    controller.last_reply_time = datetime.now()
    controller.consecutive_replies = 0
    controller.interest_relief = 0.0
    controller._interest_relief_updated_at = datetime.now()
    controller._sleep_tasks = set()
    controller._pending_sleep_tasks = set()
    return controller


@pytest.fixture
def fixed_sleep_controller(monkeypatch: pytest.MonkeyPatch) -> Any:
    """把昼夜节律/沉默/疲劳固定为容易被夹到 1.0 的值，便于观察减免"""
    from nonebot_plugin_chat.core.ego.sleep_controller import SleepController

    controller = _make_sleep_controller()
    monkeypatch.setattr(SleepController, "circadian", staticmethod(lambda hour: 0.9))
    monkeypatch.setattr(SleepController, "silence_factor", staticmethod(lambda minutes: 1.0))
    monkeypatch.setattr(SleepController, "fatigue_factor", staticmethod(lambda replies: 1.0))
    import nonebot_plugin_chat.core.ego.sleep_controller as sleep_module

    monkeypatch.setattr(sleep_module.random, "uniform", lambda low, high: 0.0)
    return controller


async def test_interest_reply_only_reduces_tiredness(fixed_sleep_controller: Any) -> None:
    """兴趣回复只会降低困倦度；interest=0 或 None 时不变"""
    controller = fixed_sleep_controller
    controller.calculate_sleepiness_index()
    baseline = controller.tiredness
    assert baseline == pytest.approx(1.0)

    session = SimpleNamespace(consume_interest_tiredness_weight=AsyncMock(return_value=1.0))
    delta = await controller.handle_interest_reply(session, 1.0)
    assert delta > 0
    assert controller.interest_relief == pytest.approx(delta)
    assert controller.tiredness == pytest.approx(baseline - delta)

    before = controller.interest_relief
    assert await controller.handle_interest_reply(session, 0.0) == 0.0
    assert await controller.handle_interest_reply(session, None) == 0.0
    assert controller.interest_relief == pytest.approx(before)


async def test_interest_relief_is_capped_and_never_reaches_one_percent(fixed_sleep_controller: Any) -> None:
    """连续高兴趣回复时减免有上限，不会从 99% 掉到 1%"""
    from nonebot_plugin_chat.core.ego.sleep_controller import MAX_INTEREST_RELIEF

    controller = fixed_sleep_controller
    session = SimpleNamespace(consume_interest_tiredness_weight=AsyncMock(return_value=10.0))
    for _ in range(100):
        await controller.handle_interest_reply(session, 1.0)

    assert controller.interest_relief == pytest.approx(MAX_INTEREST_RELIEF)
    assert controller.tiredness == pytest.approx(1.0 - MAX_INTEREST_RELIEF)
    assert controller.tiredness > 0.5


async def test_private_weight_larger_than_group_and_favor_raises_weight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """私聊权重高于群聊；好感度越高权重越大"""
    # 每次构造会话都会改写 get_user 桩，因此构造后立即消费再构造下一个
    private_session = _make_session(monkeypatch, "private", [{"self": False, "user_id": "u1"}], {"u1": 0.2})
    private_weight = await private_session.consume_interest_tiredness_weight()

    group_session = _make_session(monkeypatch, "group", [{"self": False, "user_id": "u1"}], {"u1": 0.2})
    group_weight = await group_session.consume_interest_tiredness_weight()

    low_fav_session = _make_session(monkeypatch, "private", [{"self": False, "user_id": "u1"}], {"u1": 0.02})
    low_fav_weight = await low_fav_session.consume_interest_tiredness_weight()

    high_fav_session = _make_session(monkeypatch, "private", [{"self": False, "user_id": "u1"}], {"u1": 0.4})
    high_fav_weight = await high_fav_session.consume_interest_tiredness_weight()

    assert private_weight > group_weight
    assert high_fav_weight > low_fav_weight


async def test_group_weight_uses_recent_speakers_average_favorability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """群聊取最近发言成员（去重、排除自身和 bot）的平均好感度"""
    messages = [
        {"self": False, "user_id": "u1"},
        {"self": True, "user_id": "bot"},
        {"self": False, "user_id": "u2"},
        {"self": False, "user_id": "u1"},
        {"self": False, "user_id": "u3", "is_bot": True},
    ]
    session = _make_session(monkeypatch, "group", messages, {"u1": 0.1, "u2": 0.3})

    average = await session.get_recent_speaker_average_favorability()

    assert average == pytest.approx(0.2)


async def test_session_weight_decays_on_use_and_recovers_when_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一会话连续使用时权重逐次衰减，空闲后向基础值恢复"""
    messages = [{"self": False, "user_id": "u1"}]
    favorabilities = {"u1": 0.2}

    session = _make_session(monkeypatch, "private", messages, favorabilities)
    first = await session.consume_interest_tiredness_weight()
    second = await session.consume_interest_tiredness_weight()
    assert second < first
    assert second == pytest.approx(first * session.INTEREST_TIREDNESS_WEIGHT_DECAY, rel=0.02)

    fresh = await _make_session(monkeypatch, "private", messages, favorabilities).consume_interest_tiredness_weight()
    session.interest_tiredness_weight = 0.0
    session.interest_tiredness_weight_updated_at = datetime.now() - timedelta(hours=2)
    recovered = await session.consume_interest_tiredness_weight()
    # 2 小时 = 2 个半衰期，从 0 恢复到基础值的 75%
    assert recovered == pytest.approx(fresh * 0.75, rel=0.02)


async def test_repeated_high_interest_gives_decreasing_relief(
    monkeypatch: pytest.MonkeyPatch,
    fixed_sleep_controller: Any,
) -> None:
    """同一会话连续高兴趣回复带来的减免逐轮递减"""
    session = _make_session(monkeypatch, "private", [{"self": False, "user_id": "u1"}], {"u1": 0.3})
    controller = fixed_sleep_controller

    deltas = [await controller.handle_interest_reply(session, 1.0) for _ in range(5)]

    assert all(delta > 0 for delta in deltas)
    assert all(earlier > later for earlier, later in zip(deltas, deltas[1:]))


async def test_interest_relief_decays_over_time(fixed_sleep_controller: Any) -> None:
    """兴趣带来的困倦度减免按半衰期衰减"""
    controller = fixed_sleep_controller
    controller.interest_relief = 0.4
    controller._interest_relief_updated_at = datetime.now() - timedelta(minutes=30)

    controller.calculate_sleepiness_index()

    assert controller.interest_relief == pytest.approx(0.2, rel=0.03)


async def test_private_interest_does_not_affect_probability(monkeypatch: pytest.MonkeyPatch) -> None:
    """私聊 decision 的 interest 不乘进触发概率；群聊仍按兴趣系数调整概率"""
    messages = [{"self": False, "user_id": "u1"}]
    favorabilities = {"u1": 0.2}

    private_session = _make_session(monkeypatch, "private", messages, favorabilities)
    private_session.accumulated_text_length = 100
    private_session.set_interest(0.0)
    low = await private_session.get_probability_details()
    private_session.set_interest(1.0)
    high = await private_session.get_probability_details()

    assert low["interest_coefficient"] == 1.0
    assert high["interest_coefficient"] == 1.0
    assert high["final_probability"] == pytest.approx(low["final_probability"])

    group_session = _make_session(monkeypatch, "group", messages, favorabilities)
    group_session.accumulated_text_length = 100
    group_session.set_interest(0.0)
    group_low = await group_session.get_probability_details()
    group_session.set_interest(1.0)
    group_high = await group_session.get_probability_details()

    assert group_low["interest_coefficient"] == pytest.approx(0.25, abs=1e-3)
    assert group_high["interest_coefficient"] == pytest.approx(4.0, abs=1e-2)
    assert group_high["final_probability"] > group_low["final_probability"]


async def test_apply_reply_evaluation_passes_interest_to_sleep_controller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回复判定结束后把本轮 interest 交给 SleepController 浮动困倦度"""
    from nonebot_plugin_chat.core.ego.moonlark_main import moonlark_main
    from nonebot_plugin_chat.utils import decision_judge

    session = SimpleNamespace(session_id="pytest_interest", set_interest=Mock())
    processor = SimpleNamespace(session=session)
    handler = AsyncMock(return_value=0.05)
    monkeypatch.setattr(moonlark_main.sleep_controller, "handle_interest_reply", handler)

    await decision_judge.apply_reply_evaluation(processor, decision_judge.ReplyEvaluation(interest=0.5))

    session.set_interest.assert_called_once_with(0.5)
    handler.assert_awaited_once_with(session, 0.5)
