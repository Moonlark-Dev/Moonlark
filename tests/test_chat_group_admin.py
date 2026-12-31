"""chat 群管理功能：开关/管理员状态、撤回群成员消息、禁言与解禁（QQ 与 OneBot 11）"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Self
from unittest.mock import AsyncMock, MagicMock

import pytest


class _FakeDB:
    """只实现 get/commit/add 的假数据库会话，按需返回一个 ChatGroup"""

    def __init__(self, group: Any = None) -> None:
        self.group = group
        self.committed = 0
        self.added: list[Any] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> bool:
        return False

    async def get(self, _model: Any, _key: Any) -> Any:
        return self.group

    async def commit(self) -> None:
        self.committed += 1

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        self.group = obj


def _admin_group(*, enabled: bool = True, is_admin: bool = True) -> Any:
    from nonebot_plugin_chat.models import ChatGroup

    return ChatGroup(group_id="qq_10000", enabled=True, admin_enabled=enabled, is_admin=is_admin)


def _patch_db(monkeypatch: pytest.MonkeyPatch, group: Any) -> _FakeDB:
    from nonebot_plugin_chat.utils import group_admin

    fake_db = _FakeDB(group)
    monkeypatch.setattr(group_admin, "get_session", lambda: fake_db)
    return fake_db


def _make_processor(bot: Any, *, session_id: str = "qq_10000", session_type: str = "group") -> Any:
    from nonebot_plugin_chat.core.processor import MessageProcessor

    session = SimpleNamespace(
        session_id=session_id,
        lang_str="zh_hans",
        bot=bot,
        target=SimpleNamespace(id="10000"),
        adapter_group_id="10000",
        get_session_type=lambda: session_type,
        get_users=AsyncMock(return_value={"小明": "10001", "小红": "10002"}),
        text=AsyncMock(side_effect=lambda key, *args: f"{key}:{args}"),
        on_cache_posted=AsyncMock(),
        is_napcat_bot=lambda: False,
    )

    async def set_timer(delay: int, description: str) -> str:
        return f"{delay}:{description}"

    session.set_timer = set_timer
    processor = MessageProcessor(session)  # type: ignore[arg-type]
    session.processor = processor
    processor.openai_messages.context = MagicMock()
    return processor


def _ob11_bot() -> Any:
    from nonebot.adapters.onebot.v11 import Bot as OB11Bot

    bot = MagicMock(spec=OB11Bot)
    bot.set_group_ban = AsyncMock()
    bot.delete_msg = AsyncMock()
    bot.get_group_member_info = AsyncMock(return_value={"role": "admin"})
    bot.self_id = "99999"
    return bot


def _qq_bot() -> Any:
    from nonebot.adapters.qq import Bot as QQBot

    bot = MagicMock(spec=QQBot)
    bot.set_group_members_mute = AsyncMock()
    bot.delete_group_message = AsyncMock()
    bot.get_group_bot_state = AsyncMock(return_value=SimpleNamespace(member_role="admin"))
    bot.self_id = "appid"
    return bot


async def test_admin_feature_requires_switch_and_admin_role(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils.group_admin import is_group_admin_feature_enabled

    group = _admin_group()
    _patch_db(monkeypatch, group)
    assert await is_group_admin_feature_enabled("qq_10000") is True

    # 不是管理员时读取会自动关闭开关
    group.is_admin = False
    assert await is_group_admin_feature_enabled("qq_10000") is False
    assert group.admin_enabled is False

    group = _admin_group(enabled=False, is_admin=True)
    _patch_db(monkeypatch, group)
    assert await is_group_admin_feature_enabled("qq_10000") is False


async def test_refresh_admin_status_auto_disables_when_not_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils.group_admin import refresh_group_admin_status

    bot = _ob11_bot()
    bot.get_group_member_info = AsyncMock(return_value={"role": "member"})
    group = _admin_group(enabled=True, is_admin=True)
    _patch_db(monkeypatch, group)
    assert await refresh_group_admin_status("qq_10000", bot, "10000") is False
    assert group.is_admin is False
    assert group.admin_enabled is False


async def test_fetch_bot_admin_status_per_adapter() -> None:
    from nonebot_plugin_chat.utils.group_admin import fetch_bot_admin_status

    ob11 = _ob11_bot()
    assert await fetch_bot_admin_status(ob11, "10000") is True
    ob11.get_group_member_info.assert_awaited_once_with(group_id=10000, user_id=99999)

    qq = _qq_bot()
    assert await fetch_bot_admin_status(qq, "OPENID") is True
    qq.get_group_bot_state.assert_awaited_once_with(group_id="OPENID")


async def test_delete_own_message_still_works_without_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_admin

    bot = _ob11_bot()
    processor = _make_processor(bot)
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(None))
    monkeypatch.setattr(processor.openai_messages, "remove_sent_message", AsyncMock(return_value=True))
    processor.sent_message_refunds["1001"] = 0.0
    processor.openai_messages.context.find_sent_message.return_value = object()
    result = await processor.delete_message("1001")
    assert result.startswith("message.deleted")
    bot.delete_msg.assert_awaited_once_with(message_id=1001)


async def test_delete_member_message_requires_admin_feature(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_admin

    bot = _ob11_bot()
    processor = _make_processor(bot)
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(_admin_group(enabled=False)))
    processor.openai_messages.context.find_sent_message.return_value = None
    processor.openai_messages.context.find_member_message.return_value = object()
    result = await processor.delete_message("2001")
    assert result.startswith("message.delete_not_found")
    bot.delete_msg.assert_not_awaited()


async def test_delete_member_message_when_admin_enabled_ob11(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_admin

    bot = _ob11_bot()
    processor = _make_processor(bot)
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(_admin_group()))
    processor.openai_messages.context.find_sent_message.return_value = None
    processor.openai_messages.context.find_member_message.return_value = object()
    processor.openai_messages.remove_sent_message = AsyncMock(return_value=True)
    processor.token_bucket.token = 1.0
    result = await processor.delete_message("2001")
    assert result.startswith("message.deleted")
    bot.delete_msg.assert_awaited_once_with(message_id=2001)
    # 撤回别人的消息不退还 Token，也不改自己的展示记录
    assert processor.token_bucket.get() == pytest.approx(1.0)
    processor.openai_messages.remove_sent_message.assert_not_called()


async def test_mute_and_unmute_member_ob11(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_admin

    bot = _ob11_bot()
    processor = _make_processor(bot)
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(_admin_group()))

    result = await processor.mute_member("小明", 5)
    assert "tools_desc.mute_member.success" in result
    bot.set_group_ban.assert_awaited_once_with(group_id=10000, user_id=10001, duration=300)

    await processor.unmute_member("小明")
    assert bot.set_group_ban.await_args.kwargs == {"group_id": 10000, "user_id": 10001, "duration": 0}


async def test_mute_and_unmute_member_qq(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_admin

    bot = _qq_bot()
    processor = _make_processor(bot, session_id="qq_OPENID")
    processor.session.adapter_group_id = "OPENID"
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(_admin_group()))

    await processor.mute_member("小明", 5)
    kwargs = bot.set_group_members_mute.await_args.kwargs
    assert kwargs["group_id"] == "OPENID"
    assert len(kwargs["members"]) == 1
    member = kwargs["members"][0]
    assert member.op == "add"
    assert member.member_openid == "10001"
    assert member.mute_expire_at is not None

    await processor.unmute_member("小明")
    kwargs = bot.set_group_members_mute.await_args.kwargs
    assert kwargs["members"][0].op == "del"
    assert kwargs["members"][0].member_openid == "10001"


async def test_mute_disabled_when_admin_feature_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_admin

    bot = _ob11_bot()
    processor = _make_processor(bot)
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(_admin_group(enabled=False)))
    result = await processor.mute_member("小明", 5)
    assert result.startswith("tools_desc.mute_member.admin_disabled")
    bot.set_group_ban.assert_not_awaited()


async def test_mute_unknown_member_and_invalid_duration(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_admin

    bot = _ob11_bot()
    processor = _make_processor(bot)
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(_admin_group()))
    assert (await processor.mute_member("不存在", 5)).startswith("tools_desc.mute_member.user_not_found")
    assert (await processor.mute_member("小明", 0)).startswith("tools_desc.mute_member.invalid_duration")
    bot.set_group_ban.assert_not_awaited()


async def test_select_tools_only_exposes_admin_tools_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_admin

    bot = _ob11_bot()
    processor = _make_processor(bot)
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(_admin_group(enabled=False)))
    tools = await processor.tool_manager.select_tools("group")
    names = {tool["func"].__name__ for tool in tools}
    assert "mute_member" not in names
    assert "unmute_member" not in names
    assert "delete_message" in names

    processor2 = _make_processor(bot)
    monkeypatch.setattr(group_admin, "get_session", lambda: _FakeDB(_admin_group()))
    tools = await processor2.tool_manager.select_tools("group")
    names = {tool["func"].__name__ for tool in tools}
    assert {"mute_member", "unmute_member"}.issubset(names)


class _FinishedError(Exception):
    def __init__(self, key: str, args: tuple[Any, ...] = ()) -> None:
        super().__init__(key)
        self.key = key
        self.args = args


def _make_handler(monkeypatch: pytest.MonkeyPatch, argv: str) -> tuple[Any, Any, list[tuple[str, tuple[Any, ...]]]]:
    from nonebot.adapters.onebot.v11 import Message
    from nonebot_plugin_chat.matcher import chat

    calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_finish(key: str, _user_id: str, *args: Any, **_kwargs: Any) -> None:
        calls.append((key, args))
        raise _FinishedError(key, args)

    monkeypatch.setattr(chat.lang, "finish", fake_finish)
    handler = chat.CommandHandler(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        Message(argv),
        MagicMock(),
        "qq_10000",
        "10001",
    )
    handler.is_private_chat = False
    handler.event = SimpleNamespace(group_id=10000)
    from nonebot_plugin_chat.models import ChatGroup

    handler.group_config = ChatGroup(
        group_id="qq_10000",
        enabled=True,
        admin_enabled=False,
        is_admin=False,
        announcement_enabled=False,
        announcement_cache=None,
    )
    handler.private_config = None
    handler.merge_group_config = AsyncMock()
    handler._refresh_active_meta = AsyncMock()
    handler._require_group_operator = AsyncMock()
    return handler, chat, calls


async def test_command_admin_on_off_permission_and_auto_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, chat, calls = _make_handler(monkeypatch, "admin on")
    monkeypatch.setattr(chat, "fetch_bot_group_role", AsyncMock(return_value="admin"))
    with pytest.raises(_FinishedError):
        await handler.handle_admin()
    assert calls[-1][0] == "command.admin.enabled"
    assert handler.group_config.admin_enabled is True
    assert handler.group_config.is_admin is True
    handler.merge_group_config.assert_awaited()

    handler, chat, calls = _make_handler(monkeypatch, "admin on")
    monkeypatch.setattr(chat, "fetch_bot_group_role", AsyncMock(return_value="member"))
    handler.group_config.admin_enabled = True
    handler.group_config.is_admin = True
    with pytest.raises(_FinishedError):
        await handler.handle_admin()
    assert calls[-1][0] == "command.admin.not_admin"
    assert handler.group_config.admin_enabled is False
    assert handler.group_config.is_admin is False

    handler, chat, calls = _make_handler(monkeypatch, "admin off")
    monkeypatch.setattr(chat, "fetch_bot_group_role", AsyncMock(return_value="admin"))
    handler.group_config.admin_enabled = True
    handler.group_config.is_admin = True
    with pytest.raises(_FinishedError):
        await handler.handle_admin()
    assert calls[-1][0] == "command.admin.disabled"
    assert handler.group_config.admin_enabled is False


async def test_command_admin_rejects_non_operator(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, chat, calls = _make_handler(monkeypatch, "admin on")

    async def refuse() -> None:
        raise _FinishedError("command.admin.no_permission")

    handler._require_group_operator = AsyncMock(side_effect=refuse)
    fetch = AsyncMock(return_value="admin")
    monkeypatch.setattr(chat, "fetch_bot_group_role", fetch)
    with pytest.raises(_FinishedError) as error:
        await handler.handle_admin()
    assert error.value.key == "command.admin.no_permission"
    fetch.assert_not_awaited()
    assert handler.group_config.admin_enabled is False


async def test_command_announcement_on_refresh_and_meta(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, chat, calls = _make_handler(monkeypatch, "announcement on")
    refresh = AsyncMock(return_value="新摘要")
    monkeypatch.setattr(chat, "refresh_group_announcement_cache", refresh)
    with pytest.raises(_FinishedError):
        await handler.handle_announcement()
    assert calls[-1][0] == "command.announcement.enabled"
    assert handler.group_config.announcement_enabled is True
    refresh.assert_awaited_once_with("qq_10000", handler.bot, "10000")
    handler._refresh_active_meta.assert_awaited_once()

    handler, chat, calls = _make_handler(monkeypatch, "announcement refresh")
    refresh = AsyncMock(return_value="")
    monkeypatch.setattr(chat, "refresh_group_announcement_cache", refresh)
    handler.group_config.announcement_enabled = True
    with pytest.raises(_FinishedError):
        await handler.handle_announcement()
    assert calls[-1][0] == "command.announcement.refreshed_empty"
    handler._refresh_active_meta.assert_awaited_once()

    handler, chat, calls = _make_handler(monkeypatch, "announcement off")
    handler.group_config.announcement_enabled = True
    with pytest.raises(_FinishedError):
        await handler.handle_announcement()
    assert calls[-1][0] == "command.announcement.disabled"
    assert handler.group_config.announcement_enabled is False
    handler._refresh_active_meta.assert_awaited_once()


async def test_command_announcement_handles_refresh_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, chat, calls = _make_handler(monkeypatch, "announcement on")
    monkeypatch.setattr(
        chat,
        "refresh_group_announcement_cache",
        AsyncMock(side_effect=RuntimeError("接口不可用")),
    )
    handler.group_config.announcement_enabled = True
    with pytest.raises(_FinishedError):
        await handler.handle_announcement()
    assert calls[-1][0] == "command.announcement.refresh_failed"
