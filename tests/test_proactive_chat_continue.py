"""主动私聊「继续聊」特性测试：最近聊天统计、判定阈值与时段占用"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest


def _db_session_cm(*, scalar: Any = None, scalars: Any = None) -> AsyncMock:
    fake_db_session = SimpleNamespace(
        scalar=AsyncMock(return_value=scalar),
        scalars=AsyncMock(return_value=scalars),
        execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda: scalars)),
        commit=AsyncMock(),
    )
    cm = AsyncMock()
    cm.__aenter__.return_value = fake_db_session
    return cm


def _row(
    role: str,
    content: str,
    *,
    sub_type: str = "",
    display_only: bool = False,
    data: dict | None = None,
    timestamp: datetime | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        role=role,
        sub_type=sub_type,
        display_only=display_only,
        content=json.dumps(content, ensure_ascii=False),
        data=json.dumps(data, ensure_ascii=False) if data is not None else None,
        timestamp=timestamp or datetime.now(),
        index=0,
    )


def _conversation(**kwargs: Any) -> Any:
    from nonebot_plugin_chat.core.ego.proactive_continue import RecentConversation

    defaults = {
        "session_key": "qq_u1",
        "user_message_count": 10,
        "user_char_count": 200,
        "last_message_time": datetime.now(),
        "last_user_message": "今天先聊到这里吧",
        "topic_hint": "我最近在学吉他，还挺有意思的",
        "excerpt": [("user", "我最近在学吉他，还挺有意思的", datetime.now())],
    }
    defaults.update(kwargs)
    return RecentConversation(**defaults)


@pytest.mark.parametrize(
    ("favorability", "expected"),
    [
        (500, 0.50),
        (301, 0.50),
        (300, 0.65),
        (151, 0.65),
        (150, 0.80),
        (51, 0.80),
        (50, float("inf")),
        (0, float("inf")),
        (-10, float("inf")),
    ],
)
def test_get_continue_chat_threshold(favorability: float, expected: float) -> None:
    """好感度越低，判定「值得继续聊」所需的概率越高；低于最低档位不允许继续"""
    from nonebot_plugin_chat.core.ego.proactive_continue import get_continue_chat_threshold

    assert get_continue_chat_threshold(favorability) == expected


async def test_get_recent_private_conversation_filters_real_messages() -> None:
    """只统计真实聊天消息，忽略事件、工具调用与模型的思考输出"""
    from nonebot_plugin_chat.core.ego import proactive_continue as pc

    base = datetime(2026, 12, 26, 12, 0)
    rows = [
        _row("system", "system", timestamp=base - timedelta(minutes=50)),
        _row("user", "今天去看了电影，还不错", sub_type="event", timestamp=base - timedelta(minutes=40)),
        _row(
            "user",
            "今天去看了电影，还不错",
            sub_type="message",
            data={"content": "今天去看了电影，还不错"},
            timestamp=base - timedelta(minutes=30),
        ),
        _row("assistant", "思考输出", timestamp=base - timedelta(minutes=25)),
        _row(
            "assistant",
            "电影好看吗",
            display_only=True,
            data={"self": True, "content": "电影好看吗"},
            timestamp=base - timedelta(minutes=20),
        ),
        _row(
            "user",
            "挺好看的，尤其是结局",
            sub_type="message",
            data={"content": "挺好看的，尤其是结局"},
            timestamp=base - timedelta(minutes=10),
        ),
        _row("user", "嗯嗯", sub_type="message", data={"content": "嗯嗯"}, timestamp=base),
    ]
    session_cm = _db_session_cm(scalar=1, scalars=SimpleNamespace(all=lambda: rows))

    with patch.object(pc, "get_session", return_value=session_cm):
        conversation = await pc.get_recent_private_conversation("qq_u1", base.timestamp())

    assert conversation is not None
    assert conversation.user_message_count == 3
    assert conversation.last_user_message == "嗯嗯"
    # 优先用有实质内容的消息生成继续聊的主题提示
    assert conversation.topic_hint == "挺好看的，尤其是结局"
    assert conversation.last_message_time == base
    assert [speaker for speaker, _text, _ts in conversation.excerpt] == [
        "user",
        "moonlark",
        "user",
        "user",
    ]


async def test_get_recent_private_conversation_without_context() -> None:
    from nonebot_plugin_chat.core.ego import proactive_continue as pc

    session_cm = _db_session_cm(scalar=None)
    with patch.object(pc, "get_session", return_value=session_cm):
        assert await pc.get_recent_private_conversation("qq_u1") is None


def test_has_enough_recent_chat() -> None:
    from nonebot_plugin_chat.core.ego import proactive_continue as pc

    assert pc.has_enough_recent_chat(_conversation()) is True
    assert pc.has_enough_recent_chat(None) is False
    # 消息条数不够
    assert pc.has_enough_recent_chat(_conversation(user_message_count=7)) is False
    # 内容长度不够
    assert pc.has_enough_recent_chat(_conversation(user_char_count=119)) is False


def test_build_continue_topic_uses_topic_hint() -> None:
    from nonebot_plugin_chat.core.ego.proactive_continue import build_continue_topic

    topic = build_continue_topic(_conversation())
    assert topic.startswith("接着刚才的话题继续聊")
    assert "我最近在学吉他" in topic


async def test_judge_continue_topic_threshold_by_favorability() -> None:
    """同一个概率下，好感度高时判定继续、好感度低时判定不继续"""
    from nonebot_plugin_chat.core.ego import proactive_continue as pc
    from nonebot_plugin_decision import NoulAnswer

    seen_states: list[dict] = []

    async def fake_ask(state: Any, questions: Any, **kwargs: Any) -> dict[str, Any]:
        seen_states.append(state)
        assert questions["continue_topic"].instructions.key == "proactive_continue.instructions"
        return {"continue_topic": NoulAnswer(noul=0.6)}

    with patch("nonebot_plugin_decision.ask", side_effect=fake_ask):
        low = await pc.judge_continue_topic(
            _conversation(),
            nickname="小明",
            favorability=300,
            favorability_level="挚友",
        )
        high = await pc.judge_continue_topic(
            _conversation(),
            nickname="小明",
            favorability=500,
            favorability_level="灵魂耦合",
        )

    assert low is False  # 300（挚友档）要求 0.65
    assert high is True  # 500（灵魂耦合档）要求 0.50
    assert seen_states[0]["friend"]["nickname"] == "小明"
    assert "recent_chat" in seen_states[0]


async def test_judge_continue_topic_handles_api_failure() -> None:
    from nonebot_plugin_chat.core.ego import proactive_continue as pc

    with patch("nonebot_plugin_decision.ask", AsyncMock(side_effect=RuntimeError("decision down"))):
        result = await pc.judge_continue_topic(
            _conversation(),
            nickname="小明",
            favorability=500,
            favorability_level="灵魂耦合",
        )

    assert result is False


def _chat_session_cm(chat_session: Any) -> AsyncMock:
    fake_db_session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: chat_session)),
        commit=AsyncMock(),
    )
    cm = AsyncMock()
    cm.__aenter__.return_value = fake_db_session
    return cm


def _make_chat_session(
    user_id: str = "u1",
    *,
    last_message_time: float,
    last_proactive_message_time: float | None = None,
    unreplied_count: int = 0,
) -> Any:
    from nonebot_plugin_chat.models import PrivateChatSession

    return PrivateChatSession(
        user_id=user_id,
        session_key=f"qq_{user_id}",
        bot_id="bot1",
        last_message_time=last_message_time,
        last_proactive_message_time=last_proactive_message_time,
        unreplied_count=unreplied_count,
    )


def _fake_user(*, display_fav: int = 500) -> SimpleNamespace:
    return SimpleNamespace(
        get_nickname=lambda: "小明",
        get_display_fav=lambda: display_fav,
        get_fav_level=AsyncMock(return_value="挚友"),
    )


async def test_try_continue_chat_ignores_user_active_and_sends() -> None:
    """最近聊得多且刚私聊过的好友，判定通过后发送并占用本时段"""
    from nonebot_plugin_chat.core.ego import proactive_chat_ctrl as ctrl

    now = datetime.now(timezone.utc).timestamp()
    session = _make_chat_session(last_message_time=now - 60)
    controller = ctrl.ProactiveChatController(moonlark_main=SimpleNamespace(lang_str="zh_hans"))  # type: ignore[arg-type]
    conversation = _conversation()
    judge = AsyncMock(return_value=True)
    send = AsyncMock(return_value="已向 小明 发送主动私聊")

    with (
        patch.object(ctrl, "get_session", return_value=_db_session_cm(scalars=SimpleNamespace(all=lambda: [session]))),
        patch.object(ctrl, "get_available_bot_ids", AsyncMock(return_value={"bot1"})),
        patch("nonebot_plugin_larkuser.utils.user.get_user", return_value=_fake_user()),
        patch(
            "nonebot_plugin_chat.utils.group.get_private_chat_enabled",
            AsyncMock(return_value=True),
        ),
        patch(
            "nonebot_plugin_chat.core.ego.proactive_continue.get_recent_private_conversation",
            AsyncMock(return_value=conversation),
        ),
        patch(
            "nonebot_plugin_chat.core.ego.proactive_continue.judge_continue_topic",
            judge,
        ),
        patch.object(controller, "_send_proactive", send),
    ):
        sent = await controller._try_continue_chat()  # ruff: ignore[private-member-access]

    assert sent is True
    judge.assert_awaited_once()
    send.assert_awaited_once()
    decision, candidates = send.await_args.args
    assert decision.target_nickname == "小明"
    assert decision.topic.startswith("接着刚才的话题继续聊")
    assert set(candidates) == {"u1"}
    assert send.await_args.kwargs["ignore_user_active"] is True
    assert controller.decision_history[-1]["stage"] == "continue_send"
    assert controller.decision_history[-1]["sent"] is True


async def test_try_continue_chat_respects_proactive_cooldown() -> None:
    """继续聊同样计入该用户的主动私聊冷却：冷却期内不发起"""
    from nonebot_plugin_chat.core.ego import proactive_chat_ctrl as ctrl

    now = datetime.now(timezone.utc).timestamp()
    session = _make_chat_session(last_message_time=now - 60, last_proactive_message_time=now - 3600)
    controller = ctrl.ProactiveChatController(moonlark_main=None)  # type: ignore[arg-type]
    judge = AsyncMock(return_value=True)

    with (
        patch.object(ctrl, "get_session", return_value=_db_session_cm(scalars=SimpleNamespace(all=lambda: [session]))),
        patch.object(ctrl, "get_available_bot_ids", AsyncMock(return_value={"bot1"})),
        patch("nonebot_plugin_larkuser.utils.user.get_user", return_value=_fake_user()),
        patch(
            "nonebot_plugin_chat.core.ego.proactive_continue.judge_continue_topic",
            judge,
        ),
    ):
        sent = await controller._try_continue_chat()  # ruff: ignore[private-member-access]

    assert sent is False
    judge.assert_not_awaited()


async def test_try_continue_chat_skips_when_private_chat_disabled() -> None:
    from nonebot_plugin_chat.core.ego import proactive_chat_ctrl as ctrl

    now = datetime.now(timezone.utc).timestamp()
    session = _make_chat_session(last_message_time=now - 60)
    controller = ctrl.ProactiveChatController(moonlark_main=None)  # type: ignore[arg-type]
    judge = AsyncMock(return_value=True)

    with (
        patch.object(ctrl, "get_session", return_value=_db_session_cm(scalars=SimpleNamespace(all=lambda: [session]))),
        patch.object(ctrl, "get_available_bot_ids", AsyncMock(return_value={"bot1"})),
        patch("nonebot_plugin_larkuser.utils.user.get_user", return_value=_fake_user()),
        patch(
            "nonebot_plugin_chat.utils.group.get_private_chat_enabled",
            AsyncMock(return_value=False),
        ),
        patch(
            "nonebot_plugin_chat.core.ego.proactive_continue.get_recent_private_conversation",
            AsyncMock(return_value=_conversation()),
        ),
        patch(
            "nonebot_plugin_chat.core.ego.proactive_continue.judge_continue_topic",
            judge,
        ),
    ):
        sent = await controller._try_continue_chat()  # ruff: ignore[private-member-access]

    assert sent is False
    judge.assert_not_awaited()


async def test_check_and_send_skips_normal_when_continue_sent() -> None:
    """继续聊成功发送后不再进行常规主动私聊决策（占用本时段名额）"""
    from nonebot_plugin_chat.core.ego import proactive_chat_ctrl as ctrl

    moonlark_main = SimpleNamespace(
        state={"sleep_mode": False},
        sleep_controller=SimpleNamespace(tiredness=0.0),
        lang_str="zh_hans",
    )
    controller = ctrl.ProactiveChatController(moonlark_main=moonlark_main)  # type: ignore[arg-type]
    get_candidates = AsyncMock()
    llm_decide = AsyncMock()

    with (
        patch.object(ctrl.config, "proactive_chat_continue_enabled", new=True),
        patch.object(controller, "_try_continue_chat", AsyncMock(return_value=True)),
        patch.object(controller, "_get_candidates", get_candidates),
        patch.object(controller, "_llm_decide", llm_decide),
    ):
        await controller.check_and_send()

    get_candidates.assert_not_awaited()
    llm_decide.assert_not_awaited()


async def test_check_and_send_skips_continue_when_switch_off() -> None:
    """关闭开关后不进行继续聊判定"""
    from nonebot_plugin_chat.core.ego import proactive_chat_ctrl as ctrl

    moonlark_main = SimpleNamespace(
        state={"sleep_mode": False},
        sleep_controller=SimpleNamespace(tiredness=0.0),
        lang_str="zh_hans",
    )
    controller = ctrl.ProactiveChatController(moonlark_main=moonlark_main)  # type: ignore[arg-type]
    try_continue = AsyncMock(return_value=True)
    empty_candidates = AsyncMock(
        return_value=({}, {"favorability": 0, "cooldown": 0, "user_active": 0, "unreplied": 0}),
    )

    with (
        patch.object(ctrl.config, "proactive_chat_continue_enabled", new=False),
        patch.object(controller, "_try_continue_chat", try_continue),
        patch.object(controller, "_get_candidates", empty_candidates),
    ):
        await controller.check_and_send()

    try_continue.assert_not_awaited()
    empty_candidates.assert_awaited_once()


async def test_send_proactive_can_ignore_user_active_for_continue_chat() -> None:
    """继续聊发送前不应用用户静默期检查"""
    from nonebot_plugin_chat.core.ego import proactive_chat_ctrl as ctrl
    from nonebot_plugin_chat.core.ego.proactive_chat_ctrl import ProactiveDecision

    now = datetime.now(timezone.utc).timestamp()
    chat_session = _make_chat_session(last_message_time=now)
    controller = ctrl.ProactiveChatController(moonlark_main=None)  # type: ignore[arg-type]
    decision = ProactiveDecision(skip=False, target_nickname="小明", topic="接着刚才的话题继续聊")
    candidates = {"u1": {"nickname": "小明", "fav": 500, "last_message_time": now}}
    send_mock = AsyncMock()

    with (
        patch.object(ctrl, "get_session", return_value=_chat_session_cm(chat_session)),
        patch.object(ctrl, "get_available_bot_ids", AsyncMock(return_value={"bot1"})),
        patch.object(ctrl.config, "proactive_chat_user_active_cooldown_hours", 12.0),
        patch("nonebot_plugin_chat.core.proactive_chat.send_proactive_private_message", send_mock),
        patch("nonebot.get_bot", return_value="bot-instance"),
    ):
        result = await controller._send_proactive(
            decision, candidates, ignore_user_active=True
        )  # ruff: ignore[private-member-access]

    assert result == "已向 小明 发送主动私聊"
    send_mock.assert_awaited_once()
    assert chat_session.unreplied_count == 1
