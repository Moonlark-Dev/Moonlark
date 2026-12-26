"""21 点巫术模式（祝福 / 附术 / 道具 / 商店）的测试。"""

from __future__ import annotations

import asyncio
import importlib
import random
from unittest.mock import AsyncMock

import pytest


def _make_room_with_player():
    from nonebot_plugin_blackjack.game import BlackjackRoom

    room = BlackjackRoom("group-rl", "u1", bot=object(), event=object())
    room.rng = random.Random(0)
    room.roguelike_enabled = True
    return room


def test_card_enchantment_and_value_delta() -> None:
    from nonebot_plugin_blackjack.cards import Card, hand_value

    wildcard = Card("7", "spade", "colorful")
    assert wildcard.has_suit("heart") and wildcard.has_suit("spade")
    assert wildcard.suits == frozenset({"spade", "heart", "club", "diamond"})
    assert "✦" in wildcard.label
    weakened = Card("8", "diamond", value_delta=-1)
    assert weakened.value == 7
    assert hand_value([Card("A", "spade"), Card("K", "heart")]) == 21
    # A 的软点仍受 bonus 影响
    assert hand_value([Card("A", "spade"), Card("9", "heart")], bonus=1) == 21


def test_on_draw_blessings() -> None:
    from nonebot_plugin_blackjack import roguelike
    from nonebot_plugin_blackjack.cards import Card, Deck

    room = _make_room_with_player()
    player = room.add_player("u1", "nat", "玩家", auto_draw=False)
    player.deck = Deck(rng=random.Random(0), cards=[Card("2", "spade") for _ in range(10)])

    # 换血：<5 得金块；>=5 点数 -1
    roguelike.acquire_blessing(room, player, "blood_exchange")
    low = Card("4", "spade")
    player.hand.append(low)
    roguelike.on_draw_card(room, player, low)
    assert player.roguelike.gold == 1
    high = Card("8", "heart")
    player.hand.append(high)
    roguelike.on_draw_card(room, player, high)
    assert high.value == 7

    # 列王：手牌全是肖像牌时上限 +3、金块 +1，每轮限 3 次
    room2 = _make_room_with_player()
    p2 = room2.add_player("u2", "nat2", "玩家2", auto_draw=False)
    roguelike.acquire_blessing(room2, p2, "kings")
    portrait = Card("J", "spade")
    p2.hand.append(portrait)
    roguelike.on_draw_card(room2, p2, portrait)
    assert p2.roguelike.round_cap_bonus == 3 and p2.roguelike.gold == 1
    for _ in range(4):
        card = Card("Q", "heart")
        p2.hand.append(card)
        roguelike.on_draw_card(room2, p2, card)
    assert p2.roguelike.round_cap_bonus == 3 * 3
    assert p2.roguelike.gold == 3

    # 歌利亚：数字牌让点数 +10，并参与爆牌判定
    room3 = _make_room_with_player()
    p3 = room3.add_player("u3", "nat3", "玩家3", auto_draw=False)
    roguelike.acquire_blessing(room3, p3, "goliath")
    p3.hand = [Card("10", "spade"), Card("5", "heart")]
    p3.hand.append(Card("3", "club"))
    roguelike.on_draw_card(room3, p3, p3.hand[-1])
    assert p3.roguelike.points_bonus == 10
    assert roguelike.current_points(room3, p3) == 28

    # 附术·黄金（wiki：+5 且失去附术）/ 王国（失去附术并本轮上限 +3）
    room4 = _make_room_with_player()
    p4 = room4.add_player("u4", "nat4", "玩家4", auto_draw=False)
    p4.hand = [Card("5", "spade", "gold"), Card("6", "heart", "kingdom")]
    roguelike.on_draw_card(room4, p4, p4.hand[0])
    assert p4.roguelike.gold == 5
    assert p4.hand[0].enchantment is None
    roguelike.on_draw_card(room4, p4, p4.hand[0])
    assert p4.roguelike.gold == 5
    roguelike.on_draw_card(room4, p4, p4.hand[1])
    assert p4.hand[1].enchantment is None
    assert p4.roguelike.round_cap_bonus == 3


def test_acquire_and_settle_blessings() -> None:
    from nonebot_plugin_blackjack import roguelike
    from nonebot_plugin_blackjack.cards import Card, Deck

    room = _make_room_with_player()
    player = room.add_player("u1", "nat", "玩家", auto_draw=False)
    room.initial_hp = 5
    room.point_cap = 21
    player.deck = Deck(rng=random.Random(0), cards=[Card("2", "spade") for _ in range(5)])
    player.hand = []
    roguelike.acquire_blessing(room, player, "expand")
    assert player.roguelike.cap_bonus == 4
    roguelike.acquire_blessing(room, player, "value_inflate")
    assert player.roguelike.extra_bonus == 3
    roguelike.acquire_blessing(room, player, "gold_growth")
    player.hand = [Card("3", "spade"), Card("4", "heart")]
    assert roguelike.settle_points(room, player) == 7 + 3
    gold_delta, heal = roguelike.settle_extras(room, player)
    assert gold_delta == 3 and heal == 0
    assert player.roguelike.gold == 3

    # 众王之礼：获得时给 2 张肖像牌；结算时每张肖像 +2 金块
    room2 = _make_room_with_player()
    p2 = room2.add_player("u2", "nat2", "玩家2", auto_draw=False)
    p2.deck = Deck(rng=random.Random(0), cards=[])
    p2.hand = []
    roguelike.acquire_blessing(room2, p2, "kings_gift")
    assert len(p2.deck.cards) == 2 and all(card.is_portrait for card in p2.deck.cards)
    p2.hand = [p2.deck.cards[0], p2.deck.cards[1]]
    before = p2.roguelike.gold
    roguelike.settle_extras(room2, p2)
    assert p2.roguelike.gold - before == 4

    # 扩军：获得时给 A（回溯），之后获得卡牌会复制一张
    room3 = _make_room_with_player()
    p3 = room3.add_player("u3", "nat3", "玩家3", auto_draw=False)
    p3.deck = Deck(rng=random.Random(0), cards=[])
    roguelike.acquire_blessing(room3, p3, "conscription")
    assert len(p3.deck.cards) == 2  # A + 它自己的复制品
    roguelike.gain_card(room3, p3, Card("9", "spade"))
    assert len(p3.deck.cards) == 4
    assert sum(1 for card in p3.deck.cards if card.rank == "A" and card.enchantment == "reversal") == 2
    # 再获得一张，仍只复制一次
    roguelike.gain_card(room3, p3, Card("8", "heart"))
    assert len(p3.deck.cards) == 6

    # 7 的膨胀：手牌全是 7 获得 2 张随机附术的 7；否则剔除点数不为 7 的牌
    room4 = _make_room_with_player()
    p4 = room4.add_player("u4", "nat4", "玩家4", auto_draw=False)
    p4.deck = Deck(rng=random.Random(0), cards=[Card("7", "spade"), Card("8", "heart"), Card("2", "club")])
    p4.hand = [Card("7", "spade"), Card("7", "heart")]
    roguelike.acquire_blessing(room4, p4, "seven_expand")
    roguelike.settle_extras(room4, p4)
    assert len([card for card in p4.deck.cards if card.rank == "7"]) == 3
    p4.hand = [Card("2", "club")]
    roguelike.settle_extras(room4, p4)
    assert all(card.rank == "7" for card in p4.deck.cards)


def test_bust_effects_and_three_demons() -> None:
    from nonebot_plugin_blackjack import roguelike
    from nonebot_plugin_blackjack.cards import Card, Deck

    # 命结：阻止一次爆牌，把超出上限的部分变为当前点数
    room = _make_room_with_player()
    room.point_cap = 21
    player = room.add_player("u1", "nat", "玩家", auto_draw=False)
    player.deck = Deck(rng=random.Random(0), cards=[])
    roguelike.acquire_blessing(room, player, "fate_knot")
    assert roguelike.current_cap(room, player) == 24
    player.hand = [Card("10", "spade"), Card("10", "heart"), Card("7", "club")]
    # 27 > 24：阻止爆牌，当前点数 = 3
    assert roguelike.on_bust(room, player) is True
    assert player.stood and roguelike.current_points(room, player) == 3
    # 每轮限一次
    player.stood = False
    player.busted = False
    assert roguelike.on_bust(room, player) is False

    # 复生：爆牌时恢复 1 点生命、上限 +2、+3 金块
    room2 = _make_room_with_player()
    room2.initial_hp = 2
    p2 = room2.add_player("u2", "nat2", "玩家2", auto_draw=False)
    p2.hp = 1
    p2.deck = Deck(rng=random.Random(0), cards=[])
    roguelike.acquire_blessing(room2, p2, "revive")
    p2.hand = [Card("10", "spade"), Card("10", "heart"), Card("5", "club")]
    roguelike.on_bust(room2, p2)
    assert p2.hp == 2 and p2.roguelike.cap_bonus == 2 and p2.roguelike.gold == 3
    # 每轮限一次
    p2.busted = False
    p2.stood = False
    p2.roguelike.rescued_points = None
    p2.hand = [Card("10", "spade"), Card("10", "heart"), Card("5", "club")]
    roguelike.on_bust(room2, p2)
    assert p2.roguelike.gold == 3

    # 三位魔王：一张 J、一张 Q、一张 K（三张肖像牌）→ 点数 66，恢复 2 生命
    room3 = _make_room_with_player()
    room3.initial_hp = 5
    p3 = room3.add_player("u3", "nat3", "玩家3", auto_draw=False)
    p3.hp = 2
    p3.deck = Deck(rng=random.Random(0), cards=[])
    roguelike.acquire_blessing(room3, p3, "three_demons")
    p3.hand = [Card("J", "spade"), Card("Q", "heart"), Card("K", "club")]
    assert roguelike.settle_points(room3, p3) == 66
    _delta, heal = roguelike.settle_extras(room3, p3)
    assert heal == 2
    assert not roguelike.three_demons_condition([Card("7", "spade"), Card("Q", "heart"), Card("K", "club")])
    assert roguelike.three_demons_condition([Card("K", "club"), Card("J", "spade"), Card("Q", "heart")])


def test_shop_buy_refresh_and_pending() -> None:
    from nonebot_plugin_blackjack import roguelike
    from nonebot_plugin_blackjack.cards import Card, Deck

    room = _make_room_with_player()
    player = room.add_player("u1", "nat", "玩家", auto_draw=False)
    player.deck = Deck(
        rng=random.Random(0),
        cards=[Card(rank, "spade") for rank in ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J")],
    )
    player.roguelike.gold = 20
    player.roguelike.shop = roguelike.ShopState(
        offers=[roguelike.ShopOffer("blessing", "expand", 6, 6)],
        first_shop=True,
    )
    # 首个祝福 5 折：6 → 3
    assert roguelike.buy_offer(room, player, 0) == "ok"
    assert player.roguelike.gold == 17
    assert player.roguelike.shop.offers[0].sold
    assert player.roguelike.cap_bonus == 4
    # 刷新 1 金块
    player.roguelike.shop = roguelike.ShopState(offers=[], first_shop=False)
    assert roguelike.refresh_shop(room, player) == "ok"
    assert player.roguelike.gold == 16
    assert player.roguelike.shop.offers
    # 槽位满后不能再买占槽祝福
    player.roguelike.blessings = ["parade", "revive", "expand", "gold_growth"]
    player.roguelike.shop = roguelike.ShopState(
        offers=[roguelike.ShopOffer("blessing", "souls", 6, 6)],
    )
    assert roguelike.buy_offer(room, player, 0) == "slots_full"
    # 附加祝福不占槽位
    player.roguelike.shop = roguelike.ShopState(
        offers=[roguelike.ShopOffer("blessing", "consumerism", 10, 3)],
    )
    assert roguelike.buy_offer(room, player, 0) == "ok"

    # 牌包：展示 3 张，选择后加入牌库
    before = len(player.deck.cards)
    player.roguelike.shop = roguelike.ShopState(
        offers=[roguelike.ShopOffer("item", "pack_big", 1, 1)],
    )
    assert roguelike.buy_offer(room, player, 0) == "ok"
    pending = player.roguelike.shop.pending
    assert pending is not None and pending.stage == "pack_card" and len(pending.options) == 3
    assert all(option.value.is_number for option in pending.options)
    assert roguelike.pick_pending(room, player, 0) == "ok"
    assert len(player.deck.cards) == before + 1
    assert player.roguelike.shop.pending is None

    # 牌包可以跳过选择
    before = len(player.deck.cards)
    player.roguelike.shop = roguelike.ShopState(
        offers=[roguelike.ShopOffer("item", "pack_small", 1, 1)],
    )
    assert roguelike.buy_offer(room, player, 0) == "ok"
    assert roguelike.skip_pending(room, player) == "ok"
    assert player.roguelike.shop.pending is None and len(player.deck.cards) == before

    # 花色变化：选牌 → 选花色
    player.roguelike.shop = roguelike.ShopState(
        offers=[roguelike.ShopOffer("item", "change_suit", 2, 2)],
    )
    assert roguelike.buy_offer(room, player, 0) == "ok"
    assert player.roguelike.shop.pending.stage == "change_suit_card"
    assert roguelike.pick_pending(room, player, 0) == "ok"
    second = player.roguelike.shop.pending
    assert second is not None and second.stage == "change_suit_target"
    assert roguelike.pick_pending(room, player, 1) == "ok"
    assert player.roguelike.shop.pending is None
    assert player.roguelike.shop.offers[0].sold
    assert roguelike.finish_shop(player) == "ok"


def test_shop_generation_rules() -> None:
    from nonebot_plugin_blackjack import roguelike
    from nonebot_plugin_blackjack.cards import Deck

    room = _make_room_with_player()
    player = room.add_player("u1", "nat", "玩家", auto_draw=False)
    player.deck = Deck(rng=random.Random(0), cards=[])
    # 首次商店只卖祝福
    first = roguelike.generate_offers(room, player, first_shop=True)
    assert len(first) == 3 and all(offer.kind == "blessing" for offer in first)
    # 之后的商店会提供道具
    later = roguelike.generate_offers(room, player, first_shop=False)
    assert any(offer.kind == "item" for offer in later)


async def _wait_until(predicate, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("等待异步状态超时")
        await asyncio.sleep(0.01)


def _patch_messages(monkeypatch: pytest.MonkeyPatch) -> dict[str, AsyncMock]:
    messages = importlib.import_module("nonebot_plugin_blackjack.messages")
    mocks = {
        "send_panel": AsyncMock(),
        "send_draw_result": AsyncMock(),
        "send_round_settlement": AsyncMock(),
        "send_final_result": AsyncMock(),
        "send_ack": AsyncMock(),
        "send_shop": AsyncMock(),
        "send_shop_overview": AsyncMock(),
        "send_reversal_prompt": AsyncMock(),
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(messages, name, mock)
    return mocks


def _patch_rewards(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    game = importlib.import_module("nonebot_plugin_blackjack.game")
    rewards: dict[str, float] = {}

    class FakeUser:
        def __init__(self, user_id: str) -> None:
            self.user_id = user_id

        async def add_vimcoin(self, amount: float) -> None:
            rewards[self.user_id] = rewards.get(self.user_id, 0.0) + amount

    async def fake_get_user(user_id: str, writable: bool = False):
        return FakeUser(user_id)

    monkeypatch.setattr(game, "get_user", fake_get_user)
    return rewards


@pytest.mark.asyncio
async def test_roguelike_full_flow_with_shop(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_blackjack.cards import Card
    from nonebot_plugin_blackjack.game import BlackjackRoom

    mocks = _patch_messages(monkeypatch)
    _patch_rewards(monkeypatch)

    room = BlackjackRoom("group-rl-flow", "u1", bot=object(), event=object())
    room.rng = random.Random(7)
    room.initial_hp = 2
    room.roguelike_enabled = True

    def make_deck(_rng: random.Random) -> list[Card]:
        return [Card("5", "spade") for _ in range(10)]

    room.start_deck_factory = make_deck
    room.add_player("u1", "nat1", "玩家一", auto_draw=False)
    room.add_player("u2", "nat2", "玩家二", auto_draw=False)
    room.begin()
    try:
        await _wait_until(lambda: mocks["send_panel"].await_count == 1)
        assert room.get_player("u1").roguelike.gold == 0
        assert (await room.choose("u1", "stand")) == "ok"
        assert (await room.choose("u2", "stand")) == "ok"
        # 两人同分 10：都扣 1 生命，结算后进入商店
        await _wait_until(lambda: room.shop_active)
        assert room.round_no == 1
        settlement = mocks["send_round_settlement"].await_args.args[1]
        assert [entry.gold_gain for entry in settlement.entries] == [6, 6]
        u1 = room.get_player("u1")
        assert u1.roguelike.gold == 6
        # 购买第一个祝福（首个祝福 5 折）
        assert u1.roguelike.shop is not None
        outcome = await room.shop_buy("u1", 0)
        assert outcome == "ok"
        if u1.roguelike.shop.pending is not None:
            assert await room.shop_pick("u1", 0) == "ok"
        assert len(u1.roguelike.blessings) == 1
        assert await room.shop_done("u1") == "ok"
        assert await room.shop_done("u2") == "ok"
        # 商店结束后进入第 2 轮
        await _wait_until(lambda: mocks["send_panel"].await_count == 2)
        assert room.round_no == 2
        assert (await room.choose("u1", "stand")) == "ok"
        assert (await room.choose("u2", "stand")) == "ok"
        await _wait_until(lambda: mocks["send_final_result"].await_count == 1)
        assert room.status == "ended"
        assert mocks["send_round_settlement"].await_count == 2
    finally:
        room.dissolve()


@pytest.mark.asyncio
async def test_room_toggle_and_room_card(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_blackjack.game import BlackjackRoom
    from nonebot_plugin_blackjack.messages import build_room_markdown, build_room_plain
    from nonebot_plugin_larklang.__main__ import load_languages

    await load_languages()
    user_id = "mlsid::--lang=zh_hans"
    room = BlackjackRoom("group-rl-card", "u1", bot=object(), event=object())
    room.add_player("u1", "nat-u1", "玩家一", auto_draw=True)
    markdown = await build_room_markdown(room, user_id)
    plain = await build_room_plain(room, user_id)
    assert "巫术模式" in markdown and "巫术模式" in plain
    assert "setting roguelike on" in markdown and "setting roguelike off" in markdown
    room.roguelike_enabled = False
    markdown = await build_room_markdown(room, user_id)
    assert "巫术模式：关闭" in markdown


@pytest.mark.asyncio
async def test_shop_and_panel_texts_render_with_real_lang() -> None:
    from nonebot_plugin_blackjack import roguelike
    from nonebot_plugin_blackjack.cards import Card, Deck
    from nonebot_plugin_blackjack.game import BlackjackRoom
    from nonebot_plugin_blackjack.messages import build_shop_markdown, build_shop_plain
    from nonebot_plugin_larklang.__main__ import load_languages

    await load_languages()
    room = BlackjackRoom("group-rl-text", "u1", bot=object(), event=object())
    room.rng = random.Random(0)
    room.roguelike_enabled = True
    player = room.add_player("u1", "nat", "玩家一", auto_draw=False)
    player.deck = Deck(rng=random.Random(0), cards=[Card("7", "spade") for _ in range(10)])
    player.roguelike.gold = 5
    player.roguelike.shop = roguelike.ShopState(
        offers=[
            roguelike.ShopOffer("blessing", "parade", 6, 3, 0.5),
            roguelike.ShopOffer("item", "pack_big", 1, 1),
        ]
    )
    markdown = await build_shop_markdown(room, player)
    plain = await build_shop_plain(room, player)
    for text in (markdown, plain):
        assert "花车游行" in text and "大牌牌包" in text
        assert "巫术金块：5" in text
        assert "[缺失:" not in text and "{}" not in text
    assert "{}" not in markdown and "-50%" in markdown
    player.roguelike.shop.pending = roguelike.PendingChoice(
        stage="change_suit_target",
        options=[roguelike.ChoiceOption("suit", suit) for suit in roguelike.SUITS],
        target=Card("7", "spade"),
    )
    markdown = await build_shop_markdown(room, player)
    plain = await build_shop_plain(room, player)
    for text in (markdown, plain):
        assert "黑桃" in text and "skip" in text
        assert "[缺失:" not in text and "{}" not in text


@pytest.mark.asyncio
async def test_reversal_offer_discard_keep(monkeypatch: pytest.MonkeyPatch) -> None:
    import nonebot_plugin_blackjack.messages as messages
    from nonebot_plugin_blackjack.cards import Card, Deck
    from nonebot_plugin_blackjack.game import BlackjackRoom

    monkeypatch.setattr(messages, "send_reversal_prompt", AsyncMock())
    room = BlackjackRoom("group-rl-rev", "u1", bot=object(), event=object())
    room.rng = random.Random(0)
    room.roguelike_enabled = True
    player = room.add_player("u1", "nat", "玩家", auto_draw=False)
    card = Card("5", "spade", "reversal")
    keep_card = Card("6", "heart", "reversal")
    player.deck = Deck(rng=random.Random(0), cards=[card, keep_card])
    player.hand = [card]
    task = asyncio.create_task(room._offer_reversal(player, card))
    await _wait_until(lambda: room.pending_discard is not None)
    assert await room.resolve_discard("u1", True) == "ok"
    await task
    assert player.hand == []
    # 保留
    player.hand = [keep_card]
    task = asyncio.create_task(room._offer_reversal(player, keep_card))
    await _wait_until(lambda: room.pending_discard is not None)
    assert await room.resolve_discard("u1", False) == "ok"
    await task
    assert player.hand == [keep_card]
    # 重开后不会残留待处理状态
    assert await room.resolve_discard("u1", True) == "no_pending"


@pytest.mark.asyncio
async def test_shop_overview_merges_all_players_into_one_message(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_blackjack import messages, roguelike
    from nonebot_plugin_blackjack.cards import Card, Deck
    from nonebot_plugin_blackjack.game import BlackjackRoom
    from nonebot_plugin_larklang.__main__ import load_languages

    await load_languages()
    room = BlackjackRoom("group-rl-overview", "u1", bot=object(), event=object())
    room.rng = random.Random(0)
    room.roguelike_enabled = True
    p1 = room.add_player("u1", "nat1", "小满", auto_draw=False)
    p2 = room.add_player("u2", "nat2", "阿明", auto_draw=False)
    for player in (p1, p2):
        player.deck = Deck(rng=random.Random(0), cards=[Card("7", "spade") for _ in range(10)])
        player.roguelike.gold = 6
    p1.roguelike.shop = roguelike.ShopState(
        offers=[
            roguelike.ShopOffer("blessing", "parade", 6, 3, 0.5),
            roguelike.ShopOffer("item", "pack_big", 1, 1),
        ]
    )
    p2.roguelike.shop = roguelike.ShopState(
        offers=[
            roguelike.ShopOffer("blessing", "three_demons", 6, 6),
            roguelike.ShopOffer("blessing", "fate_knot", 10, 10),
        ]
    )
    markdown = await messages.build_shop_overview_markdown(room, [p1, p2])
    plain = await messages.build_shop_overview_plain(room, [p1, p2])
    for text in (markdown, plain):
        assert "巫术商店总览" in text
        assert "小满" in text and "阿明" in text
        assert "花车游行" in text and "大牌牌包" in text
        assert "三位魔王" in text and "命结" in text
        assert "你自己的商店" in text
        assert "[缺失:" not in text and "{}" not in text
    assert "花车游行" in markdown and markdown.count("巫术商店总览") == 1
    # 内容过长时退化为仅名称 / 价格，但依然只有一条文本
    monkeypatch.setattr(messages, "SHOP_OVERVIEW_MAX_CHARS", 10)
    compact = await messages.build_shop_overview_markdown(room, [p1, p2])
    assert "花车游行" in compact and "结算时" not in compact
    assert "小满" in compact and "阿明" in compact
