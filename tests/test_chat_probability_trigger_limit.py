"""群聊概率触发回复的用户消息数量限制。

需求：群聊会话里的用户消息（不含事件、Moonlark 自己的消息与其它机器人的消息）
少于 5 条时，不能触发概率回复；被 @（important）的回复不受此限制。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

MIN_USER_MESSAGES = 5


def _make_rules_self(session_type: str, user_message_count: int) -> Any:
    """构造 _check_rules 需要的最小 self

    消息数与 ``is_last_message_from_user`` 满足 min_messages / messages_empty 等
    前置规则，让结果只取决于本次新增的群聊用户消息数量限制。
    """
    openai_messages = SimpleNamespace(
        messages=[{"role": "user", "content": "hi"}] * 5,
        is_last_message_from_user=lambda: True,
    )
    session = SimpleNamespace(
        get_session_type=lambda: session_type,
        count_user_messages=lambda: user_message_count,
        GROUP_PROBABILITY_MIN_USER_MESSAGES=MIN_USER_MESSAGES,
    )
    return SimpleNamespace(
        cold_until=datetime.now() - timedelta(seconds=1),
        openai_messages=openai_messages,
        session=session,
    )


@pytest.mark.parametrize("user_message_count", [0, 4])
async def test_group_probability_reply_blocked_with_too_few_user_messages(user_message_count: int) -> None:
    """群聊用户消息少于 5 条时，概率（非 important）回复被拦截"""
    from nonebot_plugin_chat.core.processor import MessageProcessor

    fake_self = _make_rules_self("group", user_message_count)
    assert await MessageProcessor._check_rules(fake_self, False, True, 0) is False


async def test_group_probability_reply_allowed_with_enough_user_messages() -> None:
    """群聊用户消息达到 5 条后，概率回复正常通过规则检查"""
    from nonebot_plugin_chat.core.processor import MessageProcessor

    fake_self = _make_rules_self("group", MIN_USER_MESSAGES)
    assert await MessageProcessor._check_rules(fake_self, False, True, 0) is True


async def test_group_important_reply_not_blocked_by_user_message_limit() -> None:
    """被 @ 的回复（important）不受群聊用户消息数量限制"""
    from nonebot_plugin_chat.core.processor import MessageProcessor

    fake_self = _make_rules_self("group", 0)
    assert await MessageProcessor._check_rules(fake_self, True, True, 0) is True


async def test_private_probability_reply_not_blocked_by_user_message_limit() -> None:
    """私聊不受群聊用户消息数量限制"""
    from nonebot_plugin_chat.core.processor import MessageProcessor

    fake_self = _make_rules_self("private", 0)
    assert await MessageProcessor._check_rules(fake_self, False, True, 0) is True


def _make_group_session(cached_messages: list[dict[str, Any]]) -> Any:
    from nonebot_plugin_chat.core.session.group import GroupSession

    session = GroupSession.__new__(GroupSession)
    session.processor = SimpleNamespace(
        openai_messages=SimpleNamespace(
            context=SimpleNamespace(cached_messages=cached_messages),
        ),
    )
    return session


def _message(**kwargs: Any) -> dict[str, Any]:
    base = {
        "content": "消息",
        "nickname": "用户",
        "user_id": "user-1",
        "platform_user_id": "user-1",
        "send_time": datetime.now(),
        "images": [],
        "self": False,
        "message_id": "msg-1",
        "to_me": False,
        "triggered_reply": False,
    }
    base.update(kwargs)
    return base


def test_count_user_messages_excludes_events_self_and_bots() -> None:
    """统计用户消息时排除事件等 self 消息、Moonlark 自己的消息和其它机器人的消息"""
    session = _make_group_session(
        [
            _message(user_id="u1"),
            _message(user_id="u2"),
            _message(user_id="u3"),
            _message(user_id="u4"),
            # 事件（processor 写入时 self=True）
            _message(user_id="", nickname="Moonlark", self=True),
            # Moonlark 自己发出的消息
            _message(user_id="", nickname="Moonlark", self=True),
            # 其它机器人的发言
            _message(user_id="bot-1", nickname="机器人甲", is_bot=True),
        ],
    )

    assert session.count_user_messages() == 4
