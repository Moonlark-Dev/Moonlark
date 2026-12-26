"""21 点巫术模式：巫术祝福、附术、道具与巫术商店的规则实现。

这里不依赖 NoneBot，只操作房间 / 玩家上的数据结构，方便单测。所有面向用户的
名称与说明放在 ``src/lang/zh_hans/blackjack.yaml`` 的 ``blessing.*``、``item.*``、
``enchant.*``、``change.*`` 下。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional, Sequence

from .cards import (
    ENCHANTMENTS,
    PORTRAIT_RANKS,
    RANKS,
    SUITS,
    Card,
    hand_value,
)
from .config import config

if TYPE_CHECKING:
    from .game import BlackjackRoom, Player


# ---------- 内容定义 ----------


@dataclass(frozen=True)
class BlessingDef:
    id: str
    price: int = 6
    slot: bool = True


@dataclass(frozen=True)
class ItemDef:
    id: str
    price: int
    kind: str  # pack / change
    target: str  # 牌包筛选或变化类型


# 常规祝福（占 4/4 槽位），顺序与文档一致
BLESSINGS: tuple[BlessingDef, ...] = (
    BlessingDef("parade"),
    BlessingDef("revive"),
    BlessingDef("expand"),
    BlessingDef("gold_growth"),
    BlessingDef("souls"),
    BlessingDef("perpetual_check"),
    BlessingDef("blood_exchange"),
    BlessingDef("kings"),
    BlessingDef("mourning"),
    BlessingDef("rose_echo"),
    BlessingDef("city"),
    BlessingDef("kings_gift"),
    BlessingDef("crimson_form"),
    BlessingDef("conscription"),
    BlessingDef("goliath"),
    BlessingDef("attrition"),
    BlessingDef("gather"),
    BlessingDef("grow"),
    BlessingDef("transform"),
    BlessingDef("accumulate"),
    BlessingDef("branch"),
    BlessingDef("seven_expand"),
    BlessingDef("scavenger"),
    BlessingDef("marriage"),
    BlessingDef("value_inflate"),
    BlessingDef("rookie_training"),
    BlessingDef("honor"),
    BlessingDef("three_demons"),
    BlessingDef("manpower"),
    BlessingDef("elite"),
    # 附加祝福（不占槽位）
    BlessingDef("consumerism", price=10, slot=False),
    BlessingDef("fate_knot", price=10, slot=False),
)
BLESSING_MAP: dict[str, BlessingDef] = {blessing.id: blessing for blessing in BLESSINGS}

ITEMS: tuple[ItemDef, ...] = (
    ItemDef("pack_big", 1, "pack", "big"),
    ItemDef("pack_face", 1, "pack", "face"),
    ItemDef("pack_spade", 1, "pack", "spade"),
    ItemDef("pack_heart", 1, "pack", "heart"),
    ItemDef("pack_club", 1, "pack", "club"),
    ItemDef("pack_small", 1, "pack", "small"),
    ItemDef("change_random", 2, "change", "random"),
    ItemDef("change_enchant", 2, "change", "enchant"),
    ItemDef("change_suit", 2, "change", "suit"),
)
ITEM_MAP: dict[str, ItemDef] = {item.id: item for item in ITEMS}

SUIT_CHOICE_BLESSINGS = {"gather", "grow", "transform", "branch"}

# 随机变化（道具）可抽到的效果
CHANGE_EFFECTS: tuple[str, ...] = (
    "rank7",
    "rankA",
    "suit_spade",
    "suit_heart",
    "suit_club",
    "suit_diamond",
    "enchant_colorful",
    "enchant_reversal",
    "enchant_gold",
    "enchant_kingdom",
    "delete",
)


# ---------- 房间 / 玩家状态 ----------


@dataclass
class ChoiceOption:
    """一个可选择项：卡牌 / 花色 / 附术 / 随机变化效果。"""

    kind: str  # card / suit / enchant / effect
    value: object


@dataclass
class PendingChoice:
    stage: str
    options: list[ChoiceOption]
    item_id: Optional[str] = None
    blessing_id: Optional[str] = None
    target: Optional[Card] = None
    allow_skip: bool = True


@dataclass
class ShopOffer:
    kind: str  # blessing / item
    target_id: str
    base_price: int
    price: int
    discount: float = 0.0
    sold: bool = False


@dataclass
class ShopState:
    offers: list[ShopOffer]
    first_shop: bool = False
    first_blessing_discount: bool = True
    pending: Optional[PendingChoice] = None
    done: bool = False
    refresh_count: int = 0


@dataclass
class PlayerRoguelike:
    gold: int = 0
    blessings: list[str] = field(default_factory=list)
    cap_bonus: int = 0
    extra_bonus: int = 0
    round_cap_bonus: int = 0
    round_extra: int = 0
    points_bonus: int = 0
    chosen_suits: dict[str, str] = field(default_factory=dict)
    used_this_round: set[str] = field(default_factory=set)
    used_counts: dict[str, int] = field(default_factory=dict)
    last_drawn_suit: Optional[str] = None
    rescued_points: Optional[int] = None
    shop: Optional[ShopState] = None


def reset_game(player: "Player") -> None:
    """开始新的一局时重置玩家的巫术状态。"""
    player.roguelike = PlayerRoguelike()


def has(player: "Player", blessing_id: str) -> bool:
    return blessing_id in player.roguelike.blessings


def regular_blessings(player: "Player") -> int:
    return sum(1 for blessing_id in player.roguelike.blessings if BLESSING_MAP[blessing_id].slot)


def regular_slots_free(player: "Player") -> int:
    return max(0, config.blackjack_roguelike_max_blessings - regular_blessings(player))


def current_cap(room: "BlackjackRoom", player: "Player") -> int:
    state = player.roguelike
    return max(1, room.point_cap + state.cap_bonus + state.round_cap_bonus)


def current_points(room: "BlackjackRoom", player: "Player") -> int:
    state = player.roguelike
    if state.rescued_points is not None:
        return state.rescued_points
    return hand_value(player.hand, current_cap(room, player), state.points_bonus)


def current_extra(player: "Player") -> int:
    state = player.roguelike
    return state.extra_bonus + state.round_extra


def reset_round(player: "Player") -> None:
    state = player.roguelike
    state.round_cap_bonus = 0
    state.round_extra = 0
    state.points_bonus = 0
    state.used_this_round.clear()
    state.used_counts.clear()
    state.last_drawn_suit = None
    state.rescued_points = None


# ---------- 工具函数 ----------


def _random_suit(rng: random.Random) -> str:
    return rng.choice(SUITS)


def _random_rank(rng: random.Random, ranks: Sequence[str] = RANKS) -> str:
    return rng.choice(ranks)


def _random_enchantment(rng: random.Random) -> str:
    return rng.choice(ENCHANTMENTS)


def _random_portrait(rng: random.Random, *, enchant: bool = False) -> Card:
    return Card(
        _random_rank(rng, PORTRAIT_RANKS),
        _random_suit(rng),
        _random_enchantment(rng) if enchant else None,
    )


def _random_value_ten(rng: random.Random, *, enchant: bool = True) -> Card:
    return Card(
        _random_rank(rng, ("10", "J", "Q", "K")),
        _random_suit(rng),
        _random_enchantment(rng) if enchant else None,
    )


def _random_enchanted_a(rng: random.Random) -> Card:
    return Card("A", _random_suit(rng), _random_enchantment(rng))


def random_card_of_pool(pool: Sequence[Card], rng: random.Random) -> Card:
    template = rng.choice(pool)
    return template.copy()


def _deck_cards(player: "Player") -> list[Card]:
    return list(player.deck.cards) if player.deck is not None else []


def _remove_random_cards(player: "Player", predicate, count: int, rng: random.Random) -> int:
    candidates = [card for card in _deck_cards(player) if predicate(card)]
    chosen = rng.sample(candidates, min(count, len(candidates)))
    removed = 0
    for card in chosen:
        if player.deck is not None and player.deck.remove(card):
            removed += 1
        if card in player.hand:
            player.hand = [item for item in player.hand if item is not card]
    return removed


def distinct_suit_count(cards: Sequence[Card]) -> int:
    base = {card.suit for card in cards if card.enchantment != "colorful"}
    wildcards = sum(1 for card in cards if card.enchantment == "colorful")
    return min(4, len(base) + wildcards)


def portrait_count(cards: Sequence[Card]) -> int:
    return sum(1 for card in cards if card.is_portrait)


def spade_count(cards: Sequence[Card]) -> int:
    return sum(1 for card in cards if card.has_suit("spade"))


def three_demons_condition(cards: Sequence[Card]) -> bool:
    return sorted(card.rank for card in cards) == sorted(("J", "Q", "K"))


# ---------- 获得卡牌与附术 ----------


def gain_card(room: "BlackjackRoom", player: "Player", card: Card, allow_duplicate: bool = True) -> None:
    """把一张牌加入玩家牌库，并触发「获得卡牌」相关祝福。"""
    if player.deck is not None:
        player.deck.add(card)
    state = player.roguelike
    if has(player, "gather"):
        suit = state.chosen_suits.get("gather")
        if suit and card.has_suit(suit):
            state.cap_bonus += 1
            state.gold += 1
    if has(player, "rookie_training") and room.rng.random() < 0.5:
        state.cap_bonus += 1
    if allow_duplicate and has(player, "conscription"):
        gain_card(room, player, card.copy(), allow_duplicate=False)


def enchant_random_card(room: "BlackjackRoom", player: "Player", enchantment: str) -> Optional[Card]:
    cards = _deck_cards(player)
    if not cards:
        return None
    card = room.rng.choice(cards)
    card.enchantment = enchantment
    return card


def change_random_card_suit(room: "BlackjackRoom", player: "Player", suit: str) -> Optional[Card]:
    cards = _deck_cards(player)
    if not cards:
        return None
    card = room.rng.choice(cards)
    card.suit = suit
    return card


def change_random_card_to_portrait(room: "BlackjackRoom", player: "Player") -> Optional[Card]:
    cards = _deck_cards(player)
    if not cards:
        return None
    card = room.rng.choice(cards)
    card.rank = _random_rank(room.rng, PORTRAIT_RANKS)
    card.suit = _random_suit(room.rng)
    card.value_delta = 0
    return card


# ---------- 祝福：获得时 ----------


def acquire_blessing(room: "BlackjackRoom", player: "Player", blessing_id: str) -> None:
    """让玩家获得一个祝福并立即结算「获得该祝福时」的效果。"""
    state = player.roguelike
    if blessing_id in state.blessings:
        return
    state.blessings.append(blessing_id)
    rng = room.rng
    if blessing_id == "expand":
        state.cap_bonus += 4
    elif blessing_id == "perpetual_check":
        enchant_random_card(room, player, "gold")
    elif blessing_id == "rose_echo":
        state.cap_bonus += 3
    elif blessing_id == "kings_gift":
        for _ in range(2):
            gain_card(room, player, _random_portrait(rng, enchant=True))
    elif blessing_id == "conscription":
        gain_card(room, player, Card("A", _random_suit(rng), "reversal"))
    elif blessing_id == "goliath":
        state.cap_bonus += 5
    elif blessing_id == "scavenger":
        state.cap_bonus += 2
        gain_card(room, player, _random_value_ten(rng))
    elif blessing_id == "value_inflate":
        state.extra_bonus += 3
    elif blessing_id == "rookie_training":
        state.cap_bonus -= 4
    elif blessing_id == "honor":
        _remove_random_cards(player, lambda card: not card.is_portrait, 2, rng)
    elif blessing_id == "elite":
        if len(_deck_cards(player)) >= 12:
            _remove_random_cards(player, lambda _card: True, 3, rng)
            for _ in range(3):
                gain_card(room, player, _random_enchanted_a(rng))
    elif blessing_id == "fate_knot":
        state.cap_bonus += 3


def set_blessing_suit(room: "BlackjackRoom", player: "Player", blessing_id: str, suit: str) -> None:
    """记录「选择一个花色」类祝福的选择；“变形”会立即生效一次。"""
    state = player.roguelike
    state.chosen_suits[blessing_id] = suit
    if blessing_id == "transform":
        change_random_card_suit(room, player, suit)
        state.cap_bonus += 1


# ---------- 祝福：每轮开始 / 进入商店 ----------


def on_round_start(room: "BlackjackRoom") -> None:
    """每轮开始时的祝福结算（在发初始手牌前调用）。"""
    for player in room.players:
        reset_round(player)
    for player in room.players:
        if player.hp <= 0:
            continue
        state = player.roguelike
        if has(player, "rose_echo"):
            numeric = [card for card in _deck_cards(player) if card.is_number]
            if numeric:
                largest = max(numeric, key=lambda card: card.value)
                for other in room.players:
                    if other is player or other.hp <= 0:
                        continue
                    gain_card(room, other, largest.copy())
        if has(player, "honor"):
            cards = _deck_cards(player)
            if cards and all(card.is_portrait for card in cards):
                state.round_extra += len(cards)
        if has(player, "manpower"):
            state.round_cap_bonus += (len(_deck_cards(player)) // 5) * 2
        if has(player, "branch"):
            suit = state.chosen_suits.get("branch")
            if suit:
                count = sum(1 for card in _deck_cards(player) if card.has_suit(suit))
                bonus = count // 2
                state.round_cap_bonus += bonus
                state.round_extra += bonus


def on_enter_shop(room: "BlackjackRoom", player: "Player") -> None:
    """进入巫术商店时结算的祝福效果。"""
    state = player.roguelike
    rng = room.rng
    for blessing_id in list(state.blessings):
        if blessing_id == "parade":
            enchant_random_card(room, player, "colorful")
        elif blessing_id == "perpetual_check":
            enchant_random_card(room, player, "gold")
        elif blessing_id == "scavenger":
            state.cap_bonus += 2
            gain_card(room, player, _random_value_ten(rng))
        elif blessing_id == "transform":
            suit = state.chosen_suits.get("transform")
            if suit:
                change_random_card_suit(room, player, suit)
                state.cap_bonus += 1


# ---------- 祝福：抽牌时 ----------


def on_draw_card(room: "BlackjackRoom", player: "Player", card: Card) -> None:
    """抽到一张牌后结算「抽牌时」的祝福与附术效果。"""
    state = player.roguelike
    drawn_value = card.value
    if has(player, "kings"):
        if player.hand and all(item.is_portrait for item in player.hand):
            if state.used_counts.get("kings", 0) < 3:
                state.round_cap_bonus += 3
                state.gold += 1
                state.used_counts["kings"] = state.used_counts.get("kings", 0) + 1
    if has(player, "mourning") and card.has_suit("spade"):
        state.round_extra += 1
    if has(player, "city") and card.is_number and drawn_value >= 8:
        state.round_cap_bonus += 4
    if has(player, "crimson_form"):
        if card.has_suit("heart"):
            state.round_cap_bonus += 1
        if card.has_suit("diamond"):
            state.round_cap_bonus += 1
    if has(player, "goliath") and card.is_number:
        state.points_bonus += 10
    if has(player, "grow"):
        suit = state.chosen_suits.get("grow")
        if suit and card.has_suit(suit):
            state.round_cap_bonus += 1
            state.gold += 1
    if has(player, "accumulate"):
        if state.last_drawn_suit is not None and card.has_suit(state.last_drawn_suit):
            state.round_extra += 1
            state.gold += 1
    if card.enchantment != "colorful":
        state.last_drawn_suit = card.suit
    elif state.last_drawn_suit is None:
        state.last_drawn_suit = card.suit
    if has(player, "blood_exchange") and card.is_number:
        if drawn_value < 5:
            state.gold += 1
        elif drawn_value >= 5:
            card.value_delta -= 1
    # 附术效果
    if card.enchantment == "gold":
        state.gold += 5
        card.enchantment = None
    elif card.enchantment == "kingdom":
        card.enchantment = None
        state.round_cap_bonus += 3


def on_bust(room: "BlackjackRoom", player: "Player") -> bool:
    """抽牌导致爆牌时触发。返回 True 表示爆牌被阻止。"""
    state = player.roguelike
    points = current_points(room, player)
    cap = current_cap(room, player)
    if points <= cap or player.busted:
        return False
    if has(player, "fate_knot") and "fate_knot" not in state.used_this_round:
        state.used_this_round.add("fate_knot")
        state.rescued_points = max(0, points - cap)
        player.stood = True
        player.decision = "stand"
        return True
    if has(player, "revive") and "revive" not in state.used_this_round:
        state.used_this_round.add("revive")
        if player.hp < room.initial_hp:
            player.hp += 1
        state.cap_bonus += 2
        state.gold += 3
    return False


# ---------- 祝福：结算时 ----------


def settle_points(room: "BlackjackRoom", player: "Player") -> int:
    """结算时的最终点数（当前点数 + 额外点数 + 结算类祝福）。"""
    state = player.roguelike
    if state.rescued_points is not None:
        base = state.rescued_points
    else:
        base = hand_value(player.hand, current_cap(room, player), state.points_bonus)
    points = base + state.extra_bonus + state.round_extra
    if has(player, "parade"):
        points += distinct_suit_count(player.hand)
    if has(player, "attrition") and player.deck is not None:
        points += player.deck.remaining // 3
    if has(player, "marriage") and portrait_count(player.hand) >= 2:
        points += 3
    if has(player, "three_demons") and three_demons_condition(player.hand):
        points = 66
    return points


def settle_extras(room: "BlackjackRoom", player: "Player") -> tuple[int, int]:
    """结算时的金块 / 牌库 / 手牌效果；返回 (金块增量, 生命恢复量)。"""
    state = player.roguelike
    rng = room.rng
    gold_before = state.gold
    heal = 0
    hand = list(player.hand)
    portraits = portrait_count(hand)
    if has(player, "gold_growth"):
        state.gold += 3
    if has(player, "kings_gift"):
        state.gold += 2 * portraits
    if has(player, "marriage"):
        if portraits >= 2:
            state.gold += 3
        else:
            change_random_card_to_portrait(room, player)
    if has(player, "seven_expand"):
        if hand and all(card.rank == "7" for card in hand):
            for _ in range(2):
                gain_card(room, player, Card("7", _random_suit(rng), _random_enchantment(rng)))
        else:
            for card in list(_deck_cards(player)):
                if card.rank != "7" and player.deck is not None:
                    player.deck.remove(card)
    if has(player, "mourning") and spade_count(hand) >= 3:
        numeric = [card for card in _deck_cards(player) if card.is_number]
        for card in rng.sample(numeric, min(2, len(numeric))):
            card.value_delta -= 1
    if has(player, "souls") and len(hand) >= 4:
        for card in hand:
            card.enchantment = _random_enchantment(rng)
    if has(player, "three_demons") and three_demons_condition(hand):
        heal = min(2, max(0, room.initial_hp - player.hp))
    return state.gold - gold_before, heal


# 轮次排名对应的巫术金块（按文档 / 原作轮次表，适配 2～8 人）
def round_gold(round_no: int, rank: int, busted: bool) -> int:
    if round_no <= 5:
        table = (6, 5, 4, 4, 4, 4, 4, 4)
        bust = 3
    elif round_no == 6:
        table = (8, 7, 6, 6, 6, 6, 6, 6)
        bust = 5
    elif round_no == 7:
        table = (9, 8, 7, 7, 7, 7, 7, 7)
        bust = 6
    else:
        table = (10, 9, 8, 8, 8, 8, 8, 8)
        bust = 7
    if busted:
        return bust
    return table[min(max(rank, 1), len(table)) - 1]


# ---------- 商店 ----------


def calc_price(base_price: int, discount: float) -> int:
    return max(1, int(base_price * (1 - discount) + 0.5))


def _make_offer(kind: str, target_id: str, base_price: int, rng: random.Random) -> ShopOffer:
    discount = 0.0
    if rng.random() < config.blackjack_roguelike_discount_chance:
        discount = config.blackjack_roguelike_discount_rate
    return ShopOffer(
        kind=kind,
        target_id=target_id,
        base_price=base_price,
        price=calc_price(base_price, discount),
        discount=discount,
    )


def generate_offers(room: "BlackjackRoom", player: "Player", first_shop: bool) -> list[ShopOffer]:
    rng = room.rng
    state = player.roguelike
    slots_free = regular_slots_free(player) > 0
    blessing_pool = [
        blessing for blessing in BLESSINGS if blessing.id not in state.blessings and (not blessing.slot or slots_free)
    ]
    offers: list[ShopOffer] = []
    if first_shop:
        count = min(config.blackjack_roguelike_first_shop_offers, len(blessing_pool))
        for blessing in rng.sample(blessing_pool, count):
            offers.append(_make_offer("blessing", blessing.id, blessing.price, rng))
        return offers
    total = config.blackjack_roguelike_shop_offers
    blessing_count = min(config.blackjack_roguelike_shop_blessings, len(blessing_pool))
    blessing_count = max(0, min(blessing_count, total))
    item_count = min(total - blessing_count, len(ITEMS))
    chosen_blessings = rng.sample(blessing_pool, blessing_count)
    chosen_items = rng.sample(list(ITEMS), item_count)
    for blessing in chosen_blessings:
        offers.append(_make_offer("blessing", blessing.id, blessing.price, rng))
    for item in chosen_items:
        offers.append(_make_offer("item", item.id, item.price, rng))
    rng.shuffle(offers)
    return offers


def open_shop(room: "BlackjackRoom", player: "Player") -> ShopState:
    first_shop = room.round_no <= 1
    on_enter_shop(room, player)
    offers = generate_offers(room, player, first_shop)
    state = ShopState(offers=offers, first_shop=first_shop)
    player.roguelike.shop = state
    return state


def _pack_pool(target: str) -> list[Card]:
    if target == "big":
        return [Card(rank, suit) for suit in SUITS for rank in ("7", "8", "9", "10")]
    if target == "small":
        return [Card(rank, suit) for suit in SUITS for rank in ("2", "3", "4", "5", "6")]
    if target == "face":
        return [Card(rank, suit) for suit in SUITS for rank in PORTRAIT_RANKS]
    if target in SUITS:
        return [Card(rank, target) for rank in RANKS]
    return []


def _random_cards_from_pool(pool: Sequence[Card], count: int, rng: random.Random) -> list[Card]:
    if len(pool) <= count:
        return [card.copy() for card in pool]
    return [card.copy() for card in rng.sample(list(pool), count)]


def _deck_sample(player: "Player", count: int, rng: random.Random) -> list[Card]:
    cards = _deck_cards(player)
    if len(cards) <= count:
        return list(cards)
    return rng.sample(cards, count)


def _apply_item_purchase(room: "BlackjackRoom", player: "Player", item_id: str) -> Optional[PendingChoice]:
    item = ITEM_MAP[item_id]
    rng = room.rng
    if item.kind == "pack":
        cards = _random_cards_from_pool(_pack_pool(item.target), 3, rng)
        return PendingChoice(
            stage="pack_card",
            options=[ChoiceOption("card", card) for card in cards],
            item_id=item_id,
        )
    if item.target == "random":
        cards = _deck_sample(player, 7, rng)
        return PendingChoice(
            stage="change_random_card",
            options=[ChoiceOption("card", card) for card in cards],
            item_id=item_id,
        )
    if item.target == "enchant":
        cards = _deck_sample(player, 7, rng)
        return PendingChoice(
            stage="change_enchant_card",
            options=[ChoiceOption("card", card) for card in cards],
            item_id=item_id,
        )
    if item.target == "suit":
        cards = _deck_sample(player, 7, rng)
        return PendingChoice(
            stage="change_suit_card",
            options=[ChoiceOption("card", card) for card in cards],
            item_id=item_id,
        )
    return None


def buy_offer(room: "BlackjackRoom", player: "Player", index: int) -> str:
    state = player.roguelike
    shop = state.shop
    if shop is None:
        return "not_shopping"
    if shop.done:
        return "shop_done"
    if shop.pending is not None:
        return "pending"
    if not 0 <= index < len(shop.offers):
        return "bad_index"
    offer = shop.offers[index]
    if offer.sold:
        return "sold"
    if offer.kind == "blessing":
        blessing = BLESSING_MAP[offer.target_id]
        if blessing.slot and regular_blessings(player) >= config.blackjack_roguelike_max_blessings:
            return "slots_full"
        if offer.target_id in state.blessings:
            return "owned"
    elif offer.kind == "item":
        item = ITEM_MAP[offer.target_id]
        if item.kind == "change" and not _deck_cards(player):
            return "no_cards"
    price = offer.price
    discount = offer.discount
    if offer.kind == "blessing" and shop.first_blessing_discount:
        discount = max(discount, config.blackjack_roguelike_first_blessing_discount)
        price = calc_price(offer.base_price, discount)
    if state.gold < price:
        return "no_gold"
    state.gold -= price
    offer.sold = True
    offer.price = price
    offer.discount = discount
    if offer.kind == "blessing":
        if shop.first_blessing_discount:
            shop.first_blessing_discount = False
        acquire_blessing(room, player, offer.target_id)
        if offer.target_id in SUIT_CHOICE_BLESSINGS:
            shop.pending = PendingChoice(
                stage="blessing_suit",
                options=[ChoiceOption("suit", suit) for suit in SUITS],
                blessing_id=offer.target_id,
                allow_skip=False,
            )
    else:
        pending = _apply_item_purchase(room, player, offer.target_id)
        if pending is not None:
            shop.pending = pending
    if has(player, "consumerism") and room.rng.random() < 0.5:
        state.extra_bonus += 1
    return "ok"


def _suit_from_effect(effect: str) -> str:
    return effect.removeprefix("suit_")


def _enchant_from_effect(effect: str) -> str:
    return effect.removeprefix("enchant_")


def pick_pending(room: "BlackjackRoom", player: "Player", index: int) -> str:
    state = player.roguelike
    shop = state.shop
    if shop is None:
        return "not_shopping"
    pending = shop.pending
    if pending is None:
        return "no_pending"
    if not 0 <= index < len(pending.options):
        return "bad_index"
    option = pending.options[index]
    rng = room.rng
    if pending.stage == "pack_card":
        card = option.value
        if isinstance(card, Card):
            gain_card(room, player, card)
        shop.pending = None
    elif pending.stage == "blessing_suit":
        if isinstance(option.value, str) and pending.blessing_id is not None:
            set_blessing_suit(room, player, pending.blessing_id, option.value)
        shop.pending = None
    elif pending.stage == "change_random_card":
        card = option.value
        effects = rng.sample(CHANGE_EFFECTS, 4)
        shop.pending = PendingChoice(
            stage="change_effect_target",
            options=[ChoiceOption("effect", effect) for effect in effects],
            item_id=pending.item_id,
            target=card if isinstance(card, Card) else None,
        )
    elif pending.stage == "change_enchant_card":
        card = option.value
        shop.pending = PendingChoice(
            stage="change_enchant_target",
            options=[ChoiceOption("enchant", enchantment) for enchantment in ENCHANTMENTS],
            item_id=pending.item_id,
            target=card if isinstance(card, Card) else None,
        )
    elif pending.stage == "change_suit_card":
        card = option.value
        shop.pending = PendingChoice(
            stage="change_suit_target",
            options=[ChoiceOption("suit", suit) for suit in SUITS],
            item_id=pending.item_id,
            target=card if isinstance(card, Card) else None,
        )
    elif pending.stage == "change_effect_target":
        card = pending.target
        effect = str(option.value)
        if card is not None:
            if effect == "rank7":
                card.rank = "7"
                card.value_delta = 0
            elif effect == "rankA":
                card.rank = "A"
                card.value_delta = 0
            elif effect.startswith("suit_"):
                card.suit = _suit_from_effect(effect)
            elif effect.startswith("enchant_"):
                card.enchantment = _enchant_from_effect(effect)
            elif effect == "delete":
                if player.deck is not None:
                    player.deck.remove(card)
                player.hand = [item for item in player.hand if item is not card]
        shop.pending = None
    elif pending.stage == "change_enchant_target":
        card = pending.target
        if card is not None and isinstance(option.value, str):
            card.enchantment = option.value
        shop.pending = None
    elif pending.stage == "change_suit_target":
        card = pending.target
        if card is not None and isinstance(option.value, str):
            card.suit = option.value
        shop.pending = None
    else:
        return "bad_stage"
    return "ok"


def skip_pending(room: "BlackjackRoom", player: "Player") -> str:
    state = player.roguelike
    shop = state.shop
    if shop is None:
        return "not_shopping"
    pending = shop.pending
    if pending is None:
        return "no_pending"
    if pending.stage == "blessing_suit":
        if pending.blessing_id is not None:
            set_blessing_suit(room, player, pending.blessing_id, room.rng.choice(SUITS))
        shop.pending = None
        return "ok"
    shop.pending = None
    return "ok"


def refresh_shop(room: "BlackjackRoom", player: "Player") -> str:
    state = player.roguelike
    shop = state.shop
    if shop is None:
        return "not_shopping"
    if shop.done:
        return "shop_done"
    if shop.pending is not None:
        return "pending"
    cost = config.blackjack_roguelike_refresh_cost
    if state.gold < cost:
        return "no_gold"
    state.gold -= cost
    shop.offers = generate_offers(room, player, shop.first_shop)
    shop.refresh_count += 1
    return "ok"


def finish_shop(player: "Player") -> str:
    shop = player.roguelike.shop
    if shop is None:
        return "not_shopping"
    if shop.pending is not None:
        return "pending"
    shop.done = True
    return "ok"


def clear_shop(player: "Player") -> None:
    player.roguelike.shop = None
