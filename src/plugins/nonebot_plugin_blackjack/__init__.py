from nonebot import require
from nonebot.plugin import PluginMetadata

from .config import Config

__plugin_meta__ = PluginMetadata(
    name="nonebot-plugin-blackjack",
    description="(小游戏) 群聊多人 21 点",
    usage="",
    config=Config,
)

require("nonebot_plugin_alconna")
require("nonebot_plugin_larklang")
require("nonebot_plugin_larkutils")
require("nonebot_plugin_larkuser")
require("nonebot_plugin_orm")

from . import models  # ruff: ignore[unused-import, module-import-not-at-top-of-file] - 确保 ORM 模型被注册
from . import matcher as matcher  # ruff: ignore[unused-import, module-import-not-at-top-of-file]
