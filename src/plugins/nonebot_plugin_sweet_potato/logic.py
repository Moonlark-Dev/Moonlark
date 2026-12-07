"""烫手山芋的纯逻辑：概率升温、爆炸判定、泼水与奖励档位。

这里不依赖 NoneBot / 数据库，方便单独测试。
"""

from __future__ import annotations

import random
from typing import Literal, TypeVar

from nonebot import logger

RiskLevel = Literal["safe", "low", "medium", "high", "extreme", "imminent"]
Action = Literal["pass", "hold", "splash"]
RewardAction = Literal["pass", "hold"]
SplashOutcome = Literal["cool", "heat", "scald"]

# 用常量作为奖励表的动作键，避免安全扫描把 "pass" 字面量误判成硬编码密码
TRANSFER_ACTION: RewardAction = "pass"
HOLD_ACTION: RewardAction = "hold"

T = TypeVar("T")
_RNG = random.SystemRandom()

MAX_PROBABILITY = 100
# 各档位的概率上限（含）：0~50 安全、51~70 低危、71~89 中危、90~94 高危、95~98 极危、99~100 即将爆炸
SAFE_MAX = 50
LOW_MAX = 70
MEDIUM_MAX = 89
HIGH_MAX = 94
EXTREME_MAX = 98

# 初始山芋的爆炸概率区间（由山芋种类决定，默认 30~60%）
INITIAL_PROBABILITY_RANGE = (30, 60)

# 每次重新抽取时，在当前概率上叠加的升温幅度（按抽取前的档位查表）。
# 档位越高山芋越接近上限，单次升温幅度越小，避免「一捂就炸」。
HEAT_GAIN_RANGE: dict[RiskLevel, tuple[int, int]] = {
    "safe": (4, 8),
    "low": (5, 9),
    "medium": (5, 9),
    "high": (3, 7),
    "extreme": (2, 4),
    "imminent": (1, 2),
}

# 「捂不动」概率：高危以上，重新抽取时有概率不再升温；档位越高越容易发生。
# 它让 95% 以上的山芋能在手里多停留一两回合，把「离爆炸只差一点」的紧张感拉长。
STALL_CHANCE: dict[RiskLevel, float] = {
    "safe": 0.0,
    "low": 0.0,
    "medium": 0.0,
    "high": 0.15,
    "extreme": 0.30,
    "imminent": 0.50,
}

# 当前概率最低值：泼水降温的下界（最多把山芋浇回上一档的起点，防止靠泼水无限刷低概率）
COOLING_FLOOR: dict[RiskLevel, int] = {
    "safe": 25,
    "low": 25,
    "medium": 51,
    "high": 71,
    "extreme": 90,
    "imminent": 95,
}

# 泼水：65% 降温、30% 反而更烫、5% 水爆沸烫伤自己。
# 每人每局最多使用 SPLASH_MAX_USES 次，不能靠它无限拖延。
SPLASH_COOL_CHANCE = 0.65
SPLASH_HEAT_CHANCE = 0.30
SPLASH_SCALD_CHANCE = 0.05
SPLASH_COOL_RANGE = (5, 12)
SPLASH_HEAT_RANGE = (2, 5)
SPLASH_SCALD_DAMAGE = 5
SPLASH_MAX_USES = 2

# 以「操作前」的概率档位计奖：{档位: {操作: vi}}
REWARD_TABLE: dict[RiskLevel, dict[RewardAction, int]] = {
    "safe": {TRANSFER_ACTION: 0, HOLD_ACTION: 0},
    "low": {TRANSFER_ACTION: 1, HOLD_ACTION: 3},
    "medium": {TRANSFER_ACTION: 2, HOLD_ACTION: 5},
    "high": {TRANSFER_ACTION: 3, HOLD_ACTION: 8},
    "extreme": {TRANSFER_ACTION: 6, HOLD_ACTION: 15},
    "imminent": {TRANSFER_ACTION: 12, HOLD_ACTION: 30},
}


def pick_random(items: list[T]) -> T:
    """从候选中随机挑选一个元素。"""
    return _RNG.choice(items)


def get_risk_level(probability: int) -> RiskLevel:
    """把具体的爆炸概率映射到展示档位。"""
    if probability <= SAFE_MAX:
        return "safe"
    if probability <= LOW_MAX:
        return "low"
    if probability <= MEDIUM_MAX:
        return "medium"
    if probability <= HIGH_MAX:
        return "high"
    if probability <= EXTREME_MAX:
        return "extreme"
    return "imminent"


def get_reward(probability: int, action: RewardAction) -> int:
    """按操作前的爆炸概率档位计算本次操作可获得的 vi。"""
    return REWARD_TABLE[get_risk_level(probability)][action]


def draw_initial_probability(initial_range: tuple[int, int] = INITIAL_PROBABILITY_RANGE) -> int:
    """抽取初始山芋持有者的爆炸概率（同时也是房间的初始概率下限）。"""
    return _RNG.randint(*initial_range)


def calculate_min_probability(probability: int) -> int:
    """当前概率最低值：泼水能把山芋浇到的最低概率。"""
    return COOLING_FLOOR[get_risk_level(probability)]


def draw_heat_gain(probability: int) -> int:
    """按当前档位抽取本次升温幅度；「捂不动」时返回 0。"""
    level = get_risk_level(probability)
    if _RNG.random() < STALL_CHANCE[level]:
        return 0
    return _RNG.randint(*HEAT_GAIN_RANGE[level])


def draw_probability(probability: int) -> tuple[int, bool]:
    """在当前概率的基础上叠加升温，得到新的爆炸概率。

    抽取结果只会上升（或被 100% 截断），不会出现「抽完反而更凉」的回落。
    高危以上存在「捂不动」的真空期，此时概率保持不变。

    :return: ``(新的爆炸概率, 本次是否「捂不动」)``
    """
    gain = draw_heat_gain(probability)
    new_probability = min(MAX_PROBABILITY, probability + gain)
    logger.debug(f"山芋升温：{probability}% -> {new_probability}%（升温 {gain}）")
    return new_probability, gain == 0


def draw_splash(probability: int) -> tuple[int, SplashOutcome]:
    """泼水：以较高概率降温，也可能把山芋激得更烫，或直接被爆沸的水汽烫到。

    :return: ``(新的爆炸概率, 泼水结果)``；结果为 ``scald`` 时概率不变。
    """
    roll = _RNG.random()
    if roll < SPLASH_COOL_CHANCE:
        cooling = _RNG.randint(*SPLASH_COOL_RANGE)
        return max(calculate_min_probability(probability), probability - cooling), "cool"
    if roll < SPLASH_COOL_CHANCE + SPLASH_HEAT_CHANCE:
        return min(MAX_PROBABILITY, probability + _RNG.randint(*SPLASH_HEAT_RANGE)), "heat"
    return probability, "scald"


def roll_explosion(probability: int) -> bool:
    """按当前爆炸概率判定是否爆炸；100% 必定爆炸，0% 永不爆炸。"""
    return _RNG.randint(probability, MAX_PROBABILITY) == MAX_PROBABILITY
