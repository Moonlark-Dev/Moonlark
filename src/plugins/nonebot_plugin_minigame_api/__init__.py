from nonebot.plugin import PluginMetadata
from nonebot import require

from .config import Config

__plugin_meta__ = PluginMetadata(
    name="nonebot-plugin-minigames-api",
    description="",
    usage="",
    config=Config,
)

require("nonebot_plugin_orm")
require("nonebot_plugin_larklang")
require("nonebot_plugin_ranking")
require("nonebot_plugin_alconna")
require("nonebot_plugin_render")
require("nonebot_plugin_larkutils")
require("nonebot_plugin_larkuser")
require("nonebot_plugin_bag")

from .api import create_minigame_session
from .session import MiniGameSession, calculate_vimcoin_reward, get_time_rt
from .ranking import get_rank_user
from . import __main__
