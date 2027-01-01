"""Chat 的 QQ 官方 Markdown 设置向导与群聊管理权限测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

LANG_FILE = Path(__file__).resolve().parents[1] / "src" / "lang" / "zh_hans" / "chat.yaml"
with LANG_FILE.open(encoding="utf-8") as _lang_file:
    CHAT_LANG = yaml.safe_load(_lang_file)


class _FinishedError(Exception):
    """模拟 lang.finish / matcher.finish 的终止语义。"""

    def __init__(self, key: str, args: tuple[Any, ...] = ()) -> None:
        super().__init__(key)
        self.key = key
        self.args = args


def _lang_value(key: str) -> str:
    node: Any = CHAT_LANG
    for part in key.split("."):
        node = node[part]
    return node


async def _fake_text(key: str, _user_id: str, *args: Any, **_kwargs: Any) -> str:
    """用真实的 zh_hans chat.yaml 文本格式化，顺便校验占位符。"""
    return _lang_value(key).format(*args, __prefix__="/")


class _RecordingMatcher:
    def __init__(self) -> None:
        self.finished: list[str] = []

    async def finish(self, text: str = "") -> None:
        self.finished.append(text)
        raise _FinishedError("matcher.finish", (text,))


@pytest.fixture(autouse=True)
def _patched_lang_and_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat
    from nonebot_plugin_larkutils.config import config as lark_config

    monkeypatch.setattr(lark_config, "command_start", ["/"])
    monkeypatch.setattr(chat.lang, "text", _fake_text)


def _patch_finish(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...]]]:
    from nonebot_plugin_chat.matcher import chat

    calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fake_finish(key: str, _user_id: str, *args: Any, **_kwargs: Any) -> None:
        calls.append((key, args))
        raise _FinishedError(key, args)

    monkeypatch.setattr(chat.lang, "finish", fake_finish)
    return calls


def _make_handler(text: str, *, private: bool = False, qq: bool = False) -> Any:
    from nonebot.adapters.onebot.v11 import Message
    from nonebot.adapters.qq import Bot as QQBot
    from nonebot_plugin_chat.matcher.chat import CommandHandler

    bot = MagicMock(spec=QQBot) if qq else MagicMock()
    handler = CommandHandler(_RecordingMatcher(), bot, MagicMock(), Message(text), MagicMock(), "qq_10000", "10")
    handler.is_private_chat = private
    handler.group_config = SimpleNamespace(enabled=True, interaction_mode="standard", enhance=False)
    handler.private_config = (
        SimpleNamespace(enabled=True, stream=False, gal_mode=False, proactive_tier="standard") if private else None
    )
    return handler


def _capture_qq_send(handler: Any) -> list[tuple[str, list[Any] | None]]:
    sent: list[tuple[str, list[Any] | None]] = []

    async def fake_send(markdown: str, buttons: list[Any] | None = None) -> None:
        sent.append((markdown, buttons))

    handler.send_qq_markdown = fake_send
    return sent


def _patch_user_favorability(monkeypatch: pytest.MonkeyPatch, favorability: float) -> None:
    async def fake_get_user(_user_id: str) -> Any:
        return SimpleNamespace(get_fav=lambda: favorability)

    monkeypatch.setattr("nonebot_plugin_larkuser.utils.user.get_user", fake_get_user)


# ---------------------------------------------------------------------------
# 权限判断
# ---------------------------------------------------------------------------


async def test_is_group_manager_reads_onebot_sender_role() -> None:
    from nonebot.adapters.onebot.v11 import Bot as OB11Bot
    from nonebot_plugin_chat.utils.setting import is_group_manager

    bot = MagicMock(spec=OB11Bot)
    for role, expected in (("admin", True), ("owner", True), ("member", False)):
        event = SimpleNamespace(sender=SimpleNamespace(role=role))
        assert await is_group_manager(bot, event) is expected


async def test_is_group_manager_falls_back_to_onebot_member_info() -> None:
    from nonebot.adapters.onebot.v11 import Bot as OB11Bot
    from nonebot_plugin_chat.utils.setting import is_group_manager

    bot = MagicMock(spec=OB11Bot)
    bot.get_group_member_info = AsyncMock(return_value={"role": "admin"})
    event = SimpleNamespace(sender=SimpleNamespace(role=None), group_id=123, get_user_id=lambda: "456")

    assert await is_group_manager(bot, event) is True
    bot.get_group_member_info.assert_awaited_once_with(group_id=123, user_id=456)


async def test_is_group_manager_reads_qq_author_role() -> None:
    from nonebot.adapters.qq import Bot as QQBot
    from nonebot_plugin_chat.utils import setting as module

    bot = MagicMock(spec=QQBot)
    bot.get_group_member = AsyncMock(side_effect=AssertionError("事件已有角色，不应再查询接口"))
    for role, expected in (("admin", True), ("owner", True), ("member", False)):
        event = SimpleNamespace(
            group_openid="group-openid",
            author=SimpleNamespace(member_role=role),
            get_user_id=lambda: "member-openid",
        )
        assert await module.is_group_manager(bot, event) is expected


async def test_is_group_manager_queries_qq_member_when_event_has_no_role() -> None:
    from nonebot.adapters.qq import Bot as QQBot
    from nonebot_plugin_chat.utils import setting as module

    bot = MagicMock(spec=QQBot)
    bot.get_group_member = AsyncMock(return_value=SimpleNamespace(member_role="admin"))
    event = SimpleNamespace(
        group_openid="group-openid",
        author=SimpleNamespace(member_role=None),
        get_user_id=lambda: "member-openid",
    )

    assert await module.is_group_manager(bot, event) is True
    bot.get_group_member.assert_awaited_once_with(group_openid="group-openid", member_openid="member-openid")


async def test_is_group_manager_rejects_unknown_adapter() -> None:
    from nonebot_plugin_chat.utils.setting import is_group_manager

    assert await is_group_manager(MagicMock(), MagicMock()) is False


# ---------------------------------------------------------------------------
# 设置列表与向导
# ---------------------------------------------------------------------------


async def test_group_setting_panel_markdown_is_clickable_for_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=True))
    handler = _make_handler("setting", qq=True)
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_setting()

    markdown = sent[0][0]
    assert "权限检查：✅ 你是群管理员或群主，可以调整当前会话的设置。" in markdown
    assert '- 功能开关：<qqbot-cmd-input text="/chat setting switch" show="on" reference="false" />' in markdown
    assert '- 预设模式：<qqbot-cmd-input text="/chat setting mode" show="standard" reference="false" />' in markdown
    assert '- 回复增强：<qqbot-cmd-input text="/chat setting enhance" show="off" reference="false" />' in markdown
    assert "主动私聊" not in markdown
    assert "点击设置项的值即可修改。" in markdown


async def test_group_setting_panel_is_readonly_for_member(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=False))
    monkeypatch.setattr(chat, "is_superuser", AsyncMock(return_value=False))
    handler = _make_handler("setting", qq=True)
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_setting()

    markdown = sent[0][0]
    assert "权限检查：❌ 你不是群管理员或群主，只能查看当前会话的设置。" in markdown
    assert "- 预设模式：standard" in markdown
    assert "<qqbot-cmd-input" not in markdown
    assert "点击设置项的值即可修改。" not in markdown


async def test_group_setting_panel_is_clickable_for_superuser(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=False))
    monkeypatch.setattr(chat, "is_superuser", AsyncMock(return_value=True))
    handler = _make_handler("setting", qq=True)
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_setting()

    markdown = sent[0][0]
    assert "权限检查：✅ 你是群管理员或群主，可以调整当前会话的设置。" in markdown
    assert '- 功能开关：<qqbot-cmd-input text="/chat setting switch" show="on" reference="false" />' in markdown


async def test_setting_values_fall_back_to_column_defaults() -> None:
    """新建但尚未落库的 ChatGroup 列默认值为 None，设置面板要显示默认值而不是崩溃。"""
    handler = _make_handler("setting")
    handler.group_config = SimpleNamespace(enabled=False, interaction_mode=None, enhance=None)

    assert handler.get_setting_value("switch") == "off"
    assert handler.get_setting_value("mode") == "standard"
    assert handler.get_setting_value("enhance") == "off"


async def test_private_setting_panel_lists_private_settings() -> None:
    handler = _make_handler("setting", private=True, qq=True)
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_setting()

    markdown = sent[0][0]
    assert "权限检查：✅ 私聊中你可以调整自己的设置。" in markdown
    assert '- 功能开关：<qqbot-cmd-input text="/chat setting switch" show="on" reference="false" />' in markdown
    assert '- 流式发送：<qqbot-cmd-input text="/chat setting stream" show="off" reference="false" />' in markdown
    assert '- 备选回复：<qqbot-cmd-input text="/chat setting gal_mode" show="off" reference="false" />' in markdown
    assert (
        '- 主动私聊：<qqbot-cmd-input text="/chat setting proactive" show="standard" reference="false" />' in markdown
    )
    assert "预设模式" not in markdown


async def test_private_setting_panel_defaults_proactive_tier() -> None:
    """没有配置记录或旧数据未带档位时回退默认档，已有档位按当前值展示。"""
    handler = _make_handler("setting", private=True)
    handler.private_config = SimpleNamespace(enabled=True, stream=False, gal_mode=False, proactive_tier=None)
    assert handler.get_setting_value("proactive") == "standard"

    handler.private_config.proactive_tier = "more"
    assert handler.get_setting_value("proactive") == "more"

    handler.private_config = None
    assert handler.get_setting_value("proactive") == "standard"


async def test_setting_detail_wizard_proactive_lists_tiers() -> None:
    handler = _make_handler("setting proactive", private=True, qq=True)
    handler.private_config = SimpleNamespace(enabled=True, stream=False, gal_mode=False, proactive_tier="less")
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_setting_detail("proactive", handler.get_setting_keys())

    markdown = sent[0][0]
    assert "## Chat 设置 · 主动私聊" in markdown
    assert "> 当前值：less" in markdown
    assert '- <qqbot-cmd-input text="/chat proactive more" show="more（更多）" reference="false" />' in markdown
    assert '- <qqbot-cmd-input text="/chat proactive less" show="less（更少） · 当前" reference="false" />' in markdown
    assert '- <qqbot-cmd-input text="/chat proactive standard" show="standard（标准）" reference="false" />' in markdown
    assert '- <qqbot-cmd-input text="/chat proactive off" show="off（关闭）" reference="false" />' in markdown
    assert '<qqbot-cmd-input text="/chat setting" show="返回设置" reference="false" />' in markdown


async def test_setting_detail_wizard_proactive_text_fallback() -> None:
    handler = _make_handler("setting proactive", private=True)

    with pytest.raises(_FinishedError):
        await handler.handle_setting_detail("proactive", handler.get_setting_keys())

    text = handler.matcher.finished[0]
    assert "Chat 设置 · 主动私聊" in text
    assert "当前值：standard" in text
    assert "more（更多）：/chat proactive more" in text
    assert "standard（标准） · 当前：/chat proactive standard" in text
    assert "使用 /chat setting 返回设置列表。" in text


async def test_group_setting_rejects_proactive_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    calls = _patch_finish(monkeypatch)
    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=True))
    handler = _make_handler("setting proactive")

    with pytest.raises(_FinishedError):
        await handler.handle_setting_detail("proactive", handler.get_setting_keys())

    assert calls == [("command.setting.invalid", ("proactive", "switch、mode、enhance"))]


async def test_proactive_setting_option_persists_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    """设置向导生成的选项指令走 /chat proactive，能正常修改并落库。"""
    from nonebot_plugin_chat.utils.setting import build_setting_option_command

    command = build_setting_option_command("proactive", "less")
    assert command == "chat proactive less"
    handler = _make_handler(command.removeprefix("chat "), private=True)
    handler.session = MagicMock()
    handler.session.merge = AsyncMock()
    handler.session.commit = AsyncMock()
    _patch_user_favorability(monkeypatch, 0.4)
    calls = _patch_finish(monkeypatch)

    with pytest.raises(_FinishedError):
        await handler.handle_proactive()

    assert handler.private_config.proactive_tier == "less"
    handler.session.merge.assert_awaited_once_with(handler.private_config)
    handler.session.commit.assert_awaited_once()
    assert calls == [("command.proactive.changed", ("less", "更少"))]


async def test_proactive_setting_more_denied_for_low_favorability(monkeypatch: pytest.MonkeyPatch) -> None:
    """设置向导中的 more 选项同样遵守好感度门槛，低好感度时拒绝且不写库。"""
    from nonebot_plugin_chat.utils.setting import build_setting_option_command

    command = build_setting_option_command("proactive", "more")
    assert command == "chat proactive more"
    handler = _make_handler(command.removeprefix("chat "), private=True)
    handler.session = MagicMock()
    handler.session.merge = AsyncMock()
    handler.session.commit = AsyncMock()
    _patch_user_favorability(monkeypatch, 0.3)
    calls = _patch_finish(monkeypatch)

    with pytest.raises(_FinishedError):
        await handler.handle_proactive()

    assert handler.private_config.proactive_tier == "standard"
    handler.session.merge.assert_not_awaited()
    handler.session.commit.assert_not_awaited()
    assert calls == [("command.proactive.more_denied", (301,))]


async def test_setting_detail_wizard_markdown_lists_options(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=True))
    handler = _make_handler("setting mode", qq=True)
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_setting_detail("mode", handler.get_setting_keys())

    markdown = sent[0][0]
    assert "## Chat 设置 · 预设模式" in markdown
    assert "> 当前值：standard" in markdown
    assert '- <qqbot-cmd-input text="/chat mode passionate" show="passionate（热情）" reference="false" />' in markdown
    assert (
        '- <qqbot-cmd-input text="/chat mode standard" show="standard（标准） · 当前" reference="false" />' in markdown
    )
    assert '<qqbot-cmd-input text="/chat setting" show="返回设置" reference="false" />' in markdown


async def test_setting_detail_wizard_text_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=True))
    handler = _make_handler("setting mode")
    handler.is_private_chat = False

    with pytest.raises(_FinishedError) as exc_info:
        await handler.handle_setting_detail("mode", handler.get_setting_keys())

    text = handler.matcher.finished[0]
    assert text == exc_info.value.args[0]
    assert "Chat 设置 · 预设模式" in text
    assert "当前值：standard" in text
    assert "passionate（热情）：/chat mode passionate" in text
    assert "使用 /chat setting 返回设置列表。" in text


async def test_setting_detail_denies_member(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    calls = _patch_finish(monkeypatch)
    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=False))
    monkeypatch.setattr(chat, "is_superuser", AsyncMock(return_value=False))
    handler = _make_handler("setting mode", qq=True)
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_setting_detail("mode", handler.get_setting_keys())

    assert calls == [("command.setting.no_permission", ())]
    assert sent == []


async def test_setting_detail_rejects_unknown_key(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_finish(monkeypatch)
    handler = _make_handler("setting foo", qq=True)

    with pytest.raises(_FinishedError):
        await handler.handle_setting_detail("foo", handler.get_setting_keys())

    assert calls == [("command.setting.invalid", ("foo", "switch、mode、enhance"))]


# ---------------------------------------------------------------------------
# 直接发送 chat 的概览
# ---------------------------------------------------------------------------


async def test_overview_markdown_shows_status_permission_and_buttons(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=True))
    handler = _make_handler("", qq=True)
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_overview()

    markdown, buttons = sent[0]
    assert "## Chat 状态" in markdown
    assert "当前开关状态：已开启" in markdown
    assert "权限检查：✅ 你是群管理员或群主，可以调整当前会话的设置。" in markdown
    assert "点击下方按钮使用常用功能" in markdown
    assert buttons is not None
    assert [str(button.label) for button in buttons] == ["设置", "切换开关", "互动模式", "重置会话", "帮助"]
    assert [button.text for button in buttons] == [
        "/chat setting",
        "/chat switch",
        "/chat setting mode",
        "/chat reset",
        "/help chat",
    ]


async def test_overview_markdown_marks_non_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=False))
    monkeypatch.setattr(chat, "is_superuser", AsyncMock(return_value=False))
    handler = _make_handler("", qq=True)
    handler.group_config.enabled = False
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_overview()

    markdown = sent[0][0]
    assert "当前开关状态：已关闭" in markdown
    assert "权限检查：❌ 你不是群管理员或群主，只能查看当前会话的设置。" in markdown


async def test_overview_private_omits_group_only_button(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=False))
    handler = _make_handler("", private=True, qq=True)
    sent = _capture_qq_send(handler)

    with pytest.raises(_FinishedError):
        await handler.handle_overview()

    markdown, buttons = sent[0]
    assert "权限检查：✅ 私聊中你可以调整自己的设置。" in markdown
    assert buttons is not None
    assert [button.text for button in buttons] == ["/chat setting", "/chat switch", "/chat reset", "/help chat"]


async def test_overview_text_fallback_lists_status_and_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=True))
    handler = _make_handler("", qq=False)

    with pytest.raises(_FinishedError):
        await handler.handle_overview()

    text = handler.matcher.finished[0]
    assert text.splitlines() == [
        "Chat 状态",
        "当前开关状态：已开启",
        "权限检查：✅ 你是群管理员或群主，可以调整当前会话的设置。",
        "使用 /chat setting 查看当前设置，使用 /help chat 查看全部用法。",
    ]


# ---------------------------------------------------------------------------
# 指令路由与权限拦截
# ---------------------------------------------------------------------------


async def test_main_handle_without_args_shows_overview() -> None:
    handler = _make_handler("")
    overview = AsyncMock()
    handler.handle_overview = overview

    await handler.handle()

    overview.assert_awaited_once()


async def test_setting_is_available_in_private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat import matcher as matcher_module

    assert "setting" in matcher_module.chat.PRIVATE_CHAT_COMMANDS
    handler = _make_handler("setting", private=True)
    setting = AsyncMock()
    handler.handle_setting = setting
    calls = _patch_finish(monkeypatch)

    await handler.handle()

    setting.assert_awaited_once()
    assert calls == []


async def test_group_switch_requires_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    calls = _patch_finish(monkeypatch)
    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=False))
    monkeypatch.setattr(chat, "is_superuser", AsyncMock(return_value=False))
    handler = _make_handler("switch", private=False)
    handler.group_config = SimpleNamespace(enabled=True, interaction_mode="standard", enhance=False)
    handler.merge_group_config = AsyncMock()

    with pytest.raises(_FinishedError):
        await handler.handle_switch()

    assert handler.group_config.enabled is True
    handler.merge_group_config.assert_not_awaited()
    assert calls == [("command.setting.no_permission", ())]


async def test_group_switch_changes_state_for_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat

    calls = _patch_finish(monkeypatch)
    monkeypatch.setattr(chat, "is_group_manager", AsyncMock(return_value=True))
    handler = _make_handler("switch", private=False)
    handler.group_config = SimpleNamespace(enabled=True, interaction_mode="standard", enhance=False)
    handler.merge_group_config = AsyncMock()

    with pytest.raises(_FinishedError):
        await handler.handle_switch()

    assert handler.group_config.enabled is False
    handler.merge_group_config.assert_awaited_once()
    assert calls == [("command.switch.disabled", ())]
