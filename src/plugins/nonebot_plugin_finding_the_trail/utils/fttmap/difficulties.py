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


from nonebot_plugin_finding_the_trail.utils.enums.blocks import Blocks

DIFFICULTIES = {
    "easy": {
        "map": {
            "row": 6,
            "column": 8,
            "blocks": [(Blocks.WALL, 3 / 9), (Blocks.GOLD_PISTON, 1 / 12), (Blocks.PISTON, 2 / 9)],
        },
        "finder": {
            "step_limit": 12,
            "min_step": 4,
            "portal": False,
        },
        "points": 10,
    },
    "normal": {
        "map": {
            "row": 9,
            "column": 12,
            "blocks": [
                (Blocks.WALL, 0.1),
                (Blocks.PISTON, 0.1),
                (Blocks.SAND, 0.1),
                (Blocks.GOLD_PISTON, 0.1),
                (Blocks.COBWEB, 0.1),
            ],
        },
        "finder": {
            "step_limit": 17,
            "min_step": 5,
            "portal": False,
        },
        "points": 25,
    },
    "hard": {
        "map": {
            "row": 18,
            "column": 24,
            "blocks": [
                (Blocks.PISTON, 0.1),
                (Blocks.SAND, 0.1),
                (Blocks.GOLD_PISTON, 0.1),
                (Blocks.WALL, 0.2),
                (Blocks.COBWEB, 0.1),
            ],
        },
        "finder": {
            "step_limit": 20,
            "min_step": 7,
            "portal": True,
        },
        "points": 100,
    },
}


# 各难度的 VimCoin 奖励倍率。基础积分已经随难度（points）与路线长度变化，
# 这里再给高难度一点额外倍率，让「挑战困难地图」比反复刷简单地图更划算。
REWARD_RATES = {"easy": 1.0, "normal": 1.5, "hard": 2.0}


def get_reward_rate(difficulty_name: str) -> float:
    """返回某个难度对应的 VimCoin 奖励倍率"""
    return REWARD_RATES.get(difficulty_name, 1.0)
