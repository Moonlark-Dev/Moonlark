"""21 点的纯规则逻辑：牌、牌堆、点数计算、附术、爆牌概率与结算。

这里不依赖 NoneBot / 数据库，方便单独测试，也方便给巫术祝福复用。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Literal, Optional, Sequence

RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
NUMERIC_RANKS = ("2", "3", "4", "5", "6", "7", "8", "9", "10")
PORTRAIT_RANKS = ("J", "Q", "K")
SUITS = ("spade", "heart", "club", "diamond")
SUIT_SYMBOLS = {"spade": "♠", "heart": "♥", "club": "♣", "diamond": "♦"}
RANK_VALUES = {
    "A": 1,
    "2": 2,
    "3": 3,
    "4": 4,
    "5": 5,
    "6": 6,
    "7": 7,
    "8": 8,
    "9": 9,
    "10": 10,
    "J": 10,
    "Q": 10,
    "K": 10,
}
# 附术：多彩 / 回溯 / 黄金 / 王国
ENCHANTMENTS = ("colorful", "reversal", "gold", "kingdom")
ENCHANTMENT_MARKS = {"colorful": "✦", "reversal": "↺", "gold": "◈", "kingdom": "♛"}


@dataclass
class Card:
    """一张牌。``rank`` 取 :data:`RANKS`，``suit`` 取 :data:`SUITS`。

    ``enchantment`` 为附术（见 :data:`ENCHANTMENTS`），``value_delta`` 为
    巫术祝福带来的永久点数修正（例如「换血」「昭示哀悼」）。
    """

    rank: str
    suit: str
    enchantment: Optional[str] = None
    value_delta: int = 0

    @property
    def value(self) -> int:
        """A 按 1 计算的基础点数，加上永久点数修正。"""
        return max(0, RANK_VALUES[self.rank] + self.value_delta)

    @property
    def is_number(self) -> bool:
        """是否为数字牌（2～10；A 与 J/Q/K 都不算数字牌）。"""
        return self.rank in NUMERIC_RANKS

    @property
    def is_portrait(self) -> bool:
        """是否为肖像牌（J/Q/K）。"""
        return self.rank in PORTRAIT_RANKS

    @property
    def label(self) -> str:
        text = f"{SUIT_SYMBOLS[self.suit]}{self.rank}"
        if self.value_delta:
            text += f"({self.value_delta:+d})"
        if self.enchantment:
            text += ENCHANTMENT_MARKS[self.enchantment]
        return text

    def has_suit(self, suit: str) -> bool:
        """多彩牌可视为任意花色。"""
        return self.enchantment == "colorful" or self.suit == suit

    @property
    def suits(self) -> frozenset[str]:
        if self.enchantment == "colorful":
            return frozenset(SUITS)
        return frozenset((self.suit,))

    def copy(self) -> "Card":
        return Card(self.rank, self.suit, self.enchantment, self.value_delta)


def make_deck() -> list[Card]:
    """生成一副 52 张的完整扑克牌。"""
    return [Card(rank, suit) for suit in SUITS for rank in RANKS]


def draw_start_deck(rng: Optional[random.Random] = None, count: int = 10) -> list[Card]:
    """随机抽取 ``count`` 张牌作为巫术模式下的起始牌库。"""
    generator = rng or random.SystemRandom()
    cards = make_deck()
    generator.shuffle(cards)
    return cards[:count]


class Deck:
    """一副牌库。

    ``cards`` 是玩家持有的全部牌（含已抽出的牌，下一轮会重新洗回）；``_pile``
    是本轮尚未抽出的牌。普通 21 点模式下一轮新建一副牌，巫术模式下每名玩家
    保留自己的牌库并在每轮开始时洗牌。
    """

    def __init__(
        self,
        rng: Optional[random.Random] = None,
        cards: Optional[Sequence[Card]] = None,
        shuffle: bool = True,
    ) -> None:
        self._rng = rng or random.SystemRandom()
        self.cards: list[Card] = list(cards) if cards is not None else make_deck()
        self._pile: list[Card] = []
        if shuffle:
            self.shuffle()

    @property
    def rng(self):
        return self._rng

    def shuffle(self) -> None:
        """把全部牌洗入本轮牌堆。"""
        self._pile = list(self.cards)
        self._rng.shuffle(self._pile)

    def __len__(self) -> int:
        return len(self._pile)

    @property
    def remaining(self) -> int:
        return len(self._pile)

    @property
    def total(self) -> int:
        return len(self.cards)

    def remaining_cards(self) -> list[Card]:
        return list(self._pile)

    def add(self, card: Card) -> None:
        """向牌库加入一张牌（下一轮洗牌时进入牌堆）。"""
        self.cards.append(card)

    def remove(self, card: Card) -> bool:
        """从牌库中移除一张牌（按对象身份匹配）。"""
        removed = False
        for index, item in enumerate(self.cards):
            if item is card:
                self.cards.pop(index)
                removed = True
                break
        for index, item in enumerate(self._pile):
            if item is card:
                self._pile.pop(index)
                break
        return removed

    def draw(self) -> Optional[Card]:
        if not self._pile:
            return None
        return self._pile.pop()

    def composition(self) -> dict[str, dict[str, int]]:
        """按花色统计本轮剩余牌的点数张数，供「查看牌堆」展示。"""
        result: dict[str, dict[str, int]] = {suit: {} for suit in SUITS}
        for card in self._pile:
            counts = result[card.suit]
            counts[card.rank] = counts.get(card.rank, 0) + 1
        return result


def hand_value(cards: Sequence[Card], cap: int = 21, bonus: int = 0) -> int:
    """计算手牌在不超过 ``cap`` 时的最佳点数；无法避免爆牌时返回硬点数。"""
    total = sum(card.value for card in cards) + bonus
    aces = sum(1 for card in cards if card.rank == "A")
    # 最多一张 A 当 11 用（两张 A 当 11 会达到 22，超过任何合理的上限）
    if aces and total + 10 <= cap:
        total += 10
    return total


def is_bust(cards: Sequence[Card], cap: int = 21, bonus: int = 0) -> bool:
    return hand_value(cards, cap, bonus) > cap


def bust_probability(cards: Sequence[Card], remaining: Sequence[Card], cap: int = 21, bonus: int = 0) -> float:
    """下一张牌导致爆牌的概率（0~1）。已经爆牌时返回 1，牌堆为空时返回 0。"""
    current = hand_value(cards, cap, bonus)
    if current > cap:
        return 1.0
    if not remaining:
        return 0.0
    bust = sum(1 for card in remaining if hand_value([*cards, card], cap, bonus) > cap)
    return bust / len(remaining)


def can_draw_safely(cards: Sequence[Card], remaining: Sequence[Card], cap: int = 21, bonus: int = 0) -> bool:
    """牌堆里任意一张牌都不会让当前手牌爆牌，且牌堆非空。"""
    if not remaining:
        return False
    if is_bust(cards, cap, bonus):
        return False
    return all(hand_value([*cards, card], cap, bonus) <= cap for card in remaining)


def bot_should_draw(
    cards: Sequence[Card],
    remaining: Sequence[Card],
    cap: int = 21,
    hit_offset: int = 5,
    bonus: int = 0,
) -> bool:
    """人机的简单策略：无风险必抽，否则点数低于 ``cap - hit_offset`` 时继续抽牌。"""
    if not remaining:
        return False
    if can_draw_safely(cards, remaining, cap, bonus):
        return True
    return hand_value(cards, cap, bonus) < cap - hit_offset


LossReason = Literal["bust", "lowest", "safe"]


@dataclass(frozen=True)
class RoundResult:
    user_id: str
    points: int
    busted: bool
    loss: int
    reason: LossReason


def settle_hands(hands: dict[str, Sequence[Card]], cap: int = 21) -> list[RoundResult]:
    """按是否爆牌与未爆牌玩家的点数排名计算本轮扣血。

    - 爆牌玩家扣 1 颗心；
    - 未爆牌玩家至少有两名时，点数最低（可并列）的玩家各扣 1 颗心；
    - 只有一名未爆牌玩家时，该玩家不扣心，其余爆牌玩家仍各扣 1 颗心。
    """
    results: list[RoundResult] = []
    safe_points: dict[str, int] = {}
    for user_id, cards in hands.items():
        points = hand_value(cards, cap)
        busted = points > cap
        if busted:
            results.append(RoundResult(user_id=user_id, points=points, busted=True, loss=1, reason="bust"))
        else:
            safe_points[user_id] = points
    lowest_points: Optional[int] = None
    if len(safe_points) >= 2:
        lowest_points = min(safe_points.values())
    safe_results: list[RoundResult] = []
    for user_id, points in safe_points.items():
        if lowest_points is not None and points == lowest_points:
            safe_results.append(RoundResult(user_id=user_id, points=points, busted=False, loss=1, reason="lowest"))
        else:
            safe_results.append(RoundResult(user_id=user_id, points=points, busted=False, loss=0, reason="safe"))
    # 按传入顺序输出，方便展示时与房间玩家顺序保持一致
    by_user = {result.user_id: result for result in results + safe_results}
    return [by_user[user_id] for user_id in hands]
