"""COMMAND_PREFIX：展示用指令前缀（{__prefix__}、markdown 按钮、<qqbot-cmd-input>）的配置与解析。"""

import pytest
from pydantic import ValidationError


def test_prefix_defaults_to_unset() -> None:
    """未配置 COMMAND_PREFIX 时 command_prefix 为空，由 get_command_prefix() 固定选择前缀"""
    from nonebot_plugin_larklang.config import Config

    config = Config(command_start=["/", "#"])
    assert config.command_prefix is None


def test_prefix_must_be_in_command_start() -> None:
    """COMMAND_PREFIX 必须属于 COMMAND_START"""
    from nonebot_plugin_larklang.config import Config

    assert Config(command_start=["/", "#"], command_prefix="#").command_prefix == "#"

    with pytest.raises(ValidationError):
        Config(command_start=["/"], command_prefix="#")


def test_empty_prefix_means_unset() -> None:
    """`.env` 里留空的 COMMAND_PREFIX= 视为未设置，不应导致启动失败"""
    from nonebot_plugin_larklang.config import Config

    assert Config(command_start=["/"], command_prefix="").command_prefix is None
    assert Config(command_start=["/"], command_prefix="  ").command_prefix is None


def test_only_one_prefix_allowed() -> None:
    """COMMAND_PREFIX 只能设置一个前缀"""
    from nonebot_plugin_larklang.config import Config

    with pytest.raises(ValidationError):
        Config(command_start=["/", "#"], command_prefix=["/", "#"])


def test_builtin_format_uses_config_prefix() -> None:
    """builtin_format 中的 __prefix__ 与 get_command_prefix() 保持一致"""
    from nonebot_plugin_larklang.__main__ import builtin_format
    from nonebot_plugin_larkutils.command import get_command_prefix

    assert builtin_format["__prefix__"] == get_command_prefix()


def test_get_command_prefix_is_stable_for_multiple_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """COMMAND_START 为多个前缀时固定选择 /，顺序变化不再影响结果"""
    from nonebot_plugin_larkutils.command import config as command_config
    from nonebot_plugin_larkutils.command import get_command_prefix

    monkeypatch.setattr(command_config, "command_prefix", None)
    monkeypatch.setattr(command_config, "command_start", [".", "/", "#"])
    assert get_command_prefix() == "/"

    # 没有 / 时退化为排序后的第一个，仍然稳定
    monkeypatch.setattr(command_config, "command_start", [".", "#"])
    assert get_command_prefix() == "#"


def test_get_command_prefix_respects_configured_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """配置了 COMMAND_PREFIX 时原样使用配置值"""
    from nonebot_plugin_larkutils.command import config as command_config
    from nonebot_plugin_larkutils.command import get_command_prefix

    monkeypatch.setattr(command_config, "command_start", [".", "/", "#"])
    monkeypatch.setattr(command_config, "command_prefix", ".")
    assert get_command_prefix() == "."


@pytest.mark.asyncio
async def test_text_fills_configured_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """{__prefix__} 会按配置的前缀填充"""
    from nonebot_plugin_larklang import __main__ as main

    await main.load_languages()
    monkeypatch.setitem(main.builtin_format, "__prefix__", "#")

    assert "#lang view <语言>" in main.get_text("zh_hans", "larklang", "lang.list", "")
