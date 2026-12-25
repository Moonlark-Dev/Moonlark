"""QQ 官方群聊戳一戳（GROUP_MESSAGE_CREATE + nudge）接入 chat 的测试"""

from types import SimpleNamespace
from unittest.mock import AsyncMock


def make_nudge_event(to_is_you: bool = True):
    from nonebot.adapters.qq import Adapter
    from nonebot.adapters.qq.models import Dispatch

    data = {
        "id": "ROBOT1.0_NUDGE",
        "content": "小华戳了戳你",
        "timestamp": "2026-12-24T21:53:39+08:00",
        "author": {
            "id": "MEMBER_OPENID",
            "username": "小华",
            "member_openid": "MEMBER_OPENID",
            "member_nickname": "小华",
            "union_openid": "USER_UNION_OPENID",
        },
        "group_openid": "GROUP_OPENID",
        "message_type": 104,
        "nudge": {
            "from": {
                "id": "MEMBER_OPENID",
                "username": "小华",
                "member_openid": "MEMBER_OPENID",
                "member_nickname": "小华",
                "union_openid": "USER_UNION_OPENID",
            },
            "to": {
                "id": "BOT_MEMBER_OPENID" if to_is_you else "OTHER_MEMBER_OPENID",
                "username": "机器人123" if to_is_you else "小刚",
                "bot": to_is_you,
                "member_openid": "BOT_MEMBER_OPENID" if to_is_you else "OTHER_MEMBER_OPENID",
                "is_you": to_is_you,
                "member_nickname": "机器人123" if to_is_you else "小刚",
                "union_openid": "BOT_UNION_OPENID" if to_is_you else "OTHER_UNION_OPENID",
            },
            "action": "戳一戳",
        },
        "union_group_openid": "GROUP_UNION_OPENID",
    }
    return Adapter.payload_to_event(
        Dispatch(
            opcode=0,
            data=data,
            type="GROUP_MESSAGE_CREATE",
            id="GROUP_MESSAGE_CREATE:nudge",
        ),
    )


async def test_qq_nudge_event_is_detected_by_chat_rule():
    from nonebot_plugin_chat.core.matchers import is_qq_nudge, not_qq_nudge

    event = make_nudge_event()
    assert is_qq_nudge(event)
    assert not await not_qq_nudge(event)


async def test_qq_nudge_event_is_treated_as_poke_to_bot():
    from nonebot_plugin_chat.core.session.base import BaseSession

    event = make_nudge_event(to_is_you=True)
    session = SimpleNamespace(processor=SimpleNamespace(handle_poke=AsyncMock()))

    await BaseSession.handle_poke(session, event, "小华")

    session.processor.handle_poke.assert_awaited_once_with("小华", "机器人123", to_me=True)


async def test_qq_nudge_event_to_other_uses_target_nickname():
    from nonebot_plugin_chat.core.session.base import BaseSession

    event = make_nudge_event(to_is_you=False)
    session = SimpleNamespace(processor=SimpleNamespace(handle_poke=AsyncMock()))

    await BaseSession.handle_poke(session, event, "小华")

    session.processor.handle_poke.assert_awaited_once_with("小华", "小刚", to_me=False)


def make_c2c_nudge_event():
    from nonebot.adapters.qq import Adapter
    from nonebot.adapters.qq.models import Dispatch

    data = {
        "id": "ROBOT1.0_C2C_NUDGE",
        "content": "小华戳了戳你",
        "timestamp": "2026-12-25T17:53:25+08:00",
        "author": {
            "id": "USER_OPENID",
            "username": "小华",
            "user_openid": "USER_OPENID",
            "union_openid": "USER_UNION_OPENID",
        },
        "message_type": 104,
        "nudge": {
            "from": {
                "id": "USER_OPENID",
                "username": "小华",
                "user_openid": "USER_OPENID",
                "union_openid": "USER_UNION_OPENID",
            },
            "to": {
                "id": "BOT_OPENID",
                "username": "机器人123",
                "user_openid": "BOT_OPENID",
                "union_openid": "BOT_UNION_OPENID",
            },
            "action": "戳一戳",
        },
    }
    return Adapter.payload_to_event(
        Dispatch(
            opcode=0,
            data=data,
            type="C2C_MESSAGE_CREATE",
            id="C2C_MESSAGE_CREATE:nudge",
        ),
    )


async def test_c2c_nudge_event_is_detected_by_chat_rule():
    from nonebot_plugin_chat.core.matchers import is_qq_nudge, not_qq_nudge

    event = make_c2c_nudge_event()
    assert is_qq_nudge(event)
    assert not await not_qq_nudge(event)


async def test_c2c_nudge_event_is_treated_as_poke_to_bot():
    from nonebot_plugin_chat.core.session.base import BaseSession

    event = make_c2c_nudge_event()
    session = SimpleNamespace(processor=SimpleNamespace(handle_poke=AsyncMock()))

    await BaseSession.handle_poke(session, event, "小华")

    session.processor.handle_poke.assert_awaited_once_with("小华", "机器人123", to_me=True)
