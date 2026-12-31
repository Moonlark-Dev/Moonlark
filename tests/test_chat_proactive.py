"""主动私聊档位（``/chat proactive``）的规则与指令测试"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

INF = float("inf")


class _StopError(Exception):
    pass


@pytest.mark.parametrize(
    ("favorability", "tier", "expected"),
    [
        (0.5, "more", 12.0),
        (0.5, "standard", 24.0),
        (0.5, "less", 48.0),
        (0.5, "off", INF),
        (0.301, "more", 12.0),
        # 好感度不足 more 门槛时回退 standard，而不是完全禁止
        (0.3, "more", 48.0),
        (0.1, "standard", 72.0),
        (0.1, "less", 144.0),
        (0.1, "more", 72.0),
        (0.05, "standard", INF),
        (0.0, "more", INF),
    ],
)
def test_get_cooldown_hours_by_tier(favorability: float, tier: str, expected: float) -> None:
    from nonebot_plugin_chat.utils.proactive import get_cooldown_hours

    assert get_cooldown_hours(favorability, tier) == expected


def test_only_high_favorability_can_choose_more() -> None:
    from nonebot_plugin_chat.utils.proactive import (
        MORE_TIER_MIN_FAVORABILITY,
        can_use_tier,
        normalize_tier,
    )

    assert can_use_tier("more", MORE_TIER_MIN_FAVORABILITY) is True
    assert can_use_tier("more", MORE_TIER_MIN_FAVORABILITY - 0.001) is False
    # 低好感度仍可选择更少打扰或关闭
    for tier in ("less", "standard", "off"):
        assert can_use_tier(tier, 0.0) is True
    # 未知/空值回退默认档位
    assert normalize_tier(None) == "standard"
    assert normalize_tier("unknown") == "standard"
    assert normalize_tier(" MORE ") == "more"


def _make_handler(*, private: bool, config: Any, argv: list[str]) -> Any:
    from nonebot_plugin_chat.matcher import chat as module

    handler = module.CommandHandler(
        mathcer=SimpleNamespace(finish=AsyncMock(side_effect=_StopError)),
        bot=SimpleNamespace(),
        session=SimpleNamespace(merge=AsyncMock(), commit=AsyncMock()),
        message=SimpleNamespace(extract_plain_text=lambda: ""),
        event=SimpleNamespace(),
        group_id="qq_123",
        user_id="123",
    )
    handler.is_private_chat = private
    handler.private_config = config
    handler.argv = argv
    return handler


def _patch_lang(monkeypatch: pytest.MonkeyPatch, module: Any) -> tuple[list[str], list[tuple[str, Any]]]:
    """把 lang.text / lang.finish 换成只记录调用的桩"""

    finished: list[tuple[str, Any]] = []
    texts: list[tuple[str, Any]] = []

    async def fake_text(key: str, _user_id: str, *args: Any) -> str:
        texts.append((key, args))
        return key

    async def fake_finish(key: str, _user_id: str, *args: Any) -> None:
        finished.append((key, args))
        raise _StopError

    monkeypatch.setattr(module.lang, "text", fake_text)
    monkeypatch.setattr(module.lang, "finish", fake_finish)
    return finished, texts


def _patch_user(monkeypatch: pytest.MonkeyPatch, favorability: float) -> None:
    async def fake_get_user(_user_id: str) -> Any:
        return SimpleNamespace(
            get_fav=lambda: favorability,
            get_display_fav=lambda: round(favorability * 1000),
        )

    monkeypatch.setattr("nonebot_plugin_larkuser.utils.user.get_user", fake_get_user)


async def test_proactive_command_is_private_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat as module

    finished, _texts = _patch_lang(monkeypatch, module)
    handler = _make_handler(private=False, config=None, argv=["proactive"])

    with pytest.raises(_StopError):
        await handler.handle_proactive()

    assert finished == [("command.proactive.private_only", ())]
    handler.session.merge.assert_not_awaited()


async def test_proactive_command_shows_status_and_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    """不带参数时展示当前档位、冷却与是否可以选择 more，不写库"""
    from nonebot_plugin_chat.matcher import chat as module

    finished, texts = _patch_lang(monkeypatch, module)
    _patch_user(monkeypatch, 0.1)
    handler = _make_handler(
        private=True,
        config=SimpleNamespace(enabled=True, proactive_tier="less"),
        argv=["proactive"],
    )

    with pytest.raises(_StopError):
        await handler.handle_proactive()

    output = handler.matcher.finish.await_args.args[0]
    assert output.splitlines() == [
        "command.proactive.current",
        "command.proactive.cooldown",
        "command.proactive.more_denied",
        "command.proactive.usage",
    ]
    assert ("command.proactive.current", ("less", "command.proactive.tier.less")) in texts
    assert ("command.proactive.cooldown_hours", ("144",)) in texts
    assert ("command.proactive.cooldown", ("command.proactive.cooldown_hours",)) in texts
    assert ("command.proactive.more_denied", (301,)) in texts
    assert finished == []
    handler.session.merge.assert_not_awaited()


async def test_proactive_command_rejects_more_for_low_favorability(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat as module

    finished, _texts = _patch_lang(monkeypatch, module)
    _patch_user(monkeypatch, 0.3)
    handler = _make_handler(
        private=True,
        config=SimpleNamespace(enabled=True, proactive_tier="standard"),
        argv=["proactive", "more"],
    )

    with pytest.raises(_StopError):
        await handler.handle_proactive()

    assert finished == [("command.proactive.more_denied", (301,))]
    assert handler.private_config.proactive_tier == "standard"
    handler.session.merge.assert_not_awaited()
    handler.session.commit.assert_not_awaited()


async def test_proactive_command_persists_valid_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat as module

    finished, _texts = _patch_lang(monkeypatch, module)
    _patch_user(monkeypatch, 0.4)
    config = SimpleNamespace(enabled=True, proactive_tier="standard")
    handler = _make_handler(private=True, config=config, argv=["proactive", "more"])

    with pytest.raises(_StopError):
        await handler.handle_proactive()

    assert config.proactive_tier == "more"
    handler.session.merge.assert_awaited_once_with(config)
    handler.session.commit.assert_awaited_once()
    assert finished == [("command.proactive.changed", ("more", "command.proactive.tier.more"))]


async def test_proactive_command_creates_config_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat as module

    finished, _texts = _patch_lang(monkeypatch, module)
    _patch_user(monkeypatch, 0.1)
    handler = _make_handler(private=True, config=None, argv=["proactive", "off"])

    with pytest.raises(_StopError):
        await handler.handle_proactive()

    config = handler.session.merge.await_args.args[0]
    assert config.user_id == "123"
    assert config.enabled is True
    assert config.proactive_tier == "off"
    handler.session.commit.assert_awaited_once()
    assert finished == [("command.proactive.changed", ("off", "command.proactive.tier.off"))]


async def test_proactive_command_rejects_invalid_and_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.matcher import chat as module

    finished, _texts = _patch_lang(monkeypatch, module)
    _patch_user(monkeypatch, 0.4)

    handler = _make_handler(
        private=True,
        config=SimpleNamespace(enabled=True, proactive_tier="standard"),
        argv=["proactive", "sometimes"],
    )
    with pytest.raises(_StopError):
        await handler.handle_proactive()
    assert finished[-1] == ("command.proactive.invalid", ("sometimes", "more|less|standard|off"))
    handler.session.merge.assert_not_awaited()

    finished.clear()
    handler = _make_handler(
        private=True,
        config=SimpleNamespace(enabled=True, proactive_tier="standard"),
        argv=["proactive", "standard"],
    )
    with pytest.raises(_StopError):
        await handler.handle_proactive()
    assert finished == [("command.proactive.unchanged", ("standard", "command.proactive.tier.standard"))]
    handler.session.merge.assert_not_awaited()
