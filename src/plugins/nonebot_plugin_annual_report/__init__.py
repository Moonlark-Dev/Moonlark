#  Moonlark - A new ChatBot
#  Copyright (C) 2026  Moonlark Development Team
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as published
#  by the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.
#
#  You should have received a copy of the GNU Affero General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.
# ##############################################################################
# ruff: file-ignore[module-import-not-at-top-of-file, non-empty-init-module]

from nonebot import require
from nonebot.plugin import PluginMetadata

from .config import Config

__plugin_meta__ = PluginMetadata(
    name="nonebot-plugin-annual-report",
    description="Moonlark 个人年度报告《月光备忘录》",
    usage="/annual [年份]",
    config=Config,
)

require("nonebot_plugin_orm")
require("nonebot_plugin_alconna")
require("nonebot_plugin_apscheduler")
require("nonebot_plugin_localstore")
require("nonebot_plugin_htmlrender")
require("nonebot_plugin_larklang")
require("nonebot_plugin_larkutils")
require("nonebot_plugin_larkuser")
require("nonebot_plugin_larkuid")
require("nonebot_plugin_larkhelp")
require("nonebot_plugin_openai")
require("nonebot_plugin_chat")
require("nonebot_plugin_achievement")
require("nonebot_plugin_command_stats")
require("nonebot_plugin_chatterbox_ranking")
require("nonebot_plugin_jrrp")
require("nonebot_plugin_wakeuprank")
require("nonebot_plugin_eggstrike")
require("nonebot_plugin_everyday_wife")
require("nonebot_plugin_larkcave")
require("nonebot_plugin_vote")
require("nonebot_plugin_sign")
require("nonebot_plugin_trade")
require("nonebot_plugin_minigame_api")
require("nonebot_plugin_quick_math")
require("nonebot_plugin_turtle_soup")
require("nonebot_plugin_sweet_potato")
require("nonebot_plugin_message_summary")
require("nonebot_plugin_larksetu")

from . import baseline, matchers, models, web

__all__ = ["baseline", "matchers", "models", "web"]
