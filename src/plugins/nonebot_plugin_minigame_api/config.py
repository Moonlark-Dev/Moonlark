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

from pydantic import BaseModel
from nonebot import get_plugin_config


class Config(BaseModel):
    """小游戏经济参数。

    小游戏是 VimCoin 的主要产出渠道之一，所有数值都按「单个玩家一天的收益」标定：

    - 单局奖励上限 40vi：即使是关灯挑战、拆弹这类高难度玩法，一局也不会超过 40；
    - 每日收益上限 80vi：连续刷简单小游戏不能无限产出，约为一次签到收入的 1~3 倍；
    - 时间系数 1.2 → 0.5：30 分钟内线性衰减，30 分钟以后不再额外惩罚。
    """

    # 单局 VimCoin 奖励上限（vi）
    minigame_reward_cap: float = 40.0
    # 达到约 63% 单局上限所需的积分；越大，奖励增长越慢
    minigame_reward_scale: float = 300.0
    # 单个玩家每天从小游戏获得的 VimCoin 上限（vi）
    minigame_daily_reward_cap: float = 80.0
    # 时间系数上限（0 秒完成时的倍率）与下限（长时间游玩不低于该倍率）
    minigame_time_bonus_max: float = 1.2
    minigame_time_bonus_min: float = 0.5
    # 时间系数从上限线性衰减到下限所需的秒数
    minigame_time_penalty_seconds: int = 1800


config = get_plugin_config(Config)
