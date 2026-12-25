"""21 点的纯规则逻辑：牌、牌堆、点数计算、爆牌概率与结算。

这里不依赖 NoneBot / 数据库，方便单独测试，也方便将来给肉鸽特性复用。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Literal, Optional, Sequence

RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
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


@dataclass(frozen=True)
class Card:
    """一张牌。``rank`` 取 :data:`RANKS`，``suit`` 取 :data:`SUITS`。"""

    rank: str
    suit: str

    @property
    def value(self) -> int:
        """A 按 1 计算的硬点数。"""
        return RANK_VALUES[self.rank]

    @property
    def label(self) -> str:
        return f"{SUIT_SYMBOLS[self.suit]}{self.rank}"


def make_deck() -> list[Card]:
    """生成一副 52 张的完整扑克牌。"""
    return [Card(rank, suit) for suit in SUITS for rank in RANKS]


class Deck:
    """一副牌堆。抽完即空（本轮不会自动回收），需要通过 :meth:`draw` 判空。"""

    def __init__(self, rng: Optional[random.Random] = None, cards: Optional[Sequence[Card]] = None) -> None:
        self._rng = rng or random.SystemRandom()
        self._cards: list[Card] = list(cards) if cards is not None else make_deck()
        self._rng.shuffle(self._cards)

    def __len__(self) -> int:
        return len(self._cards)

    @property
    def remaining(self) -> int:
        return len(self._cards)

    def remaining_cards(self) -> list[Card]:
        return list(self._cards)

    def draw(self) -> Optional[Card]:
        if not self._cards:
            return None
        return self._cards.pop()

    def composition(self) -> dict[str, dict[str, int]]:
        """按花色统计剩余牌的点数张数，供「查看牌堆」展示。"""
        result: dict[str, dict[str, int]] = {suit: {} for suit in SUITS}
        for card in self._cards:
            counts = result[card.suit]
            counts[card.rank] = counts.get(card.rank, 0) + 1
        return result


def hand_value(cards: Sequence[Card], cap: int = 21) -> int:
    """计算手牌在不超过 ``cap`` 时的最佳点数；无法避免爆牌时返回硬点数。"""
    total = sum(card.value for card in cards)
    aces = sum(1 for card in cards if card.rank == "A")
    # 最多一张 A 当 11 用（两张 A 当 11 会达到 22，超过任何合理的上限）
    if aces and total + 10 <= cap:
        total += 10
    return total


def is_bust(cards: Sequence[Card], cap: int = 21) -> bool:
    return hand_value(cards, cap) > cap


def bust_probability(cards: Sequence[Card], remaining: Sequence[Card], cap: int = 21) -> float:
    """下一张牌导致爆牌的概率（0~1）。已经爆牌时返回 1，牌堆为空时返回 0。"""
    current = hand_value(cards, cap)
    if current > cap:
        return 1.0
    if not remaining:
        return 0.0
    bust = sum(1 for card in remaining if hand_value([*cards, card], cap) > cap)
    return bust / len(remaining)


def can_draw_safely(cards: Sequence[Card], remaining: Sequence[Card], cap: int = 21) -> bool:
    """牌堆里任意一张牌都不会让当前手牌爆牌，且牌堆非空。"""
    if not remaining:
        return False
    if is_bust(cards, cap):
        return False
    return all(hand_value([*cards, card], cap) <= cap for card in remaining)


def bot_should_draw(cards: Sequence[Card], remaining: Sequence[Card], cap: int = 21, hit_offset: int = 5) -> bool:
    """人机的简单策略：无风险必抽，否则点数低于 ``cap - hit_offset`` 时继续抽牌。"""
    if not remaining:
        return False
    if can_draw_safely(cards, remaining, cap):
        return True
    return hand_value(cards, cap) < cap - hit_offset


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
