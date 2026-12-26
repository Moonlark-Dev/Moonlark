"""21 点（nonebot_plugin_blackjack）的规则与流程测试。"""

from __future__ import annotations

import asyncio
import importlib
import random
from unittest.mock import AsyncMock

import pytest


def test_deck_and_hand_values() -> None:
    from nonebot_plugin_blackjack.cards import Card, Deck, hand_value, is_bust, make_deck

    assert len(make_deck()) == 52
    deck = Deck(rng=random.Random(0))
    assert deck.remaining == 52
    card = deck.draw()
    assert card is not None and deck.remaining == 51
    assert deck.composition()["spade"]
    assert deck.draw() is not None

    assert hand_value([Card("A", "spade"), Card("10", "heart")]) == 21
    assert hand_value([Card("A", "spade"), Card("A", "heart"), Card("9", "club")]) == 21
    assert hand_value([Card("A", "spade"), Card("K", "heart"), Card("Q", "club")]) == 21
    assert hand_value([Card("10", "spade"), Card("10", "heart"), Card("2", "club")]) == 22
    assert is_bust([Card("10", "spade"), Card("10", "heart"), Card("2", "club")])
    # 上限降低后 A 会自动按 1 计算
    assert hand_value([Card("A", "spade"), Card("10", "heart")], cap=16) == 11
    assert is_bust([Card("10", "spade"), Card("9", "heart")], cap=16)

    empty = Deck(cards=[], rng=random.Random(0))
    assert empty.draw() is None
    assert empty.remaining == 0


def test_bust_probability_and_safe_auto_draw() -> None:
    from nonebot_plugin_blackjack.cards import Card, bot_should_draw, bust_probability, can_draw_safely

    hand = [Card("10", "spade"), Card("7", "heart")]
    remaining = [Card("10", "club"), Card("2", "diamond"), Card("A", "club")]
    assert pytest.approx(bust_probability(hand, remaining)) == 1 / 3
    assert not can_draw_safely(hand, remaining)
    # 11 点 + 任意牌都不会爆牌
    safe_hand = [Card("5", "spade"), Card("6", "heart")]
    assert bust_probability(safe_hand, remaining) == 0
    assert can_draw_safely(safe_hand, remaining)
    # 12 点遇到 A 仍安全（A 按 1 算），遇到 10 会爆牌
    assert can_draw_safely([Card("2", "spade"), Card("10", "heart")], [Card("A", "club")])
    assert not can_draw_safely([Card("2", "spade"), Card("10", "heart")], [Card("10", "club")])
    # 硬 21 点再抽必爆（A 也只能按 1 算，22 超过上限）
    assert not can_draw_safely(
        [Card("10", "spade"), Card("7", "heart"), Card("4", "club")],
        [Card("A", "club")],
    )
    # 软 21（A+10）抽到 A 可以改按 1 算，总点数回落到 12，不算爆牌
    assert can_draw_safely([Card("A", "spade"), Card("10", "heart")], [Card("A", "club")])
    # 牌堆为空不自动抽
    assert not can_draw_safely(safe_hand, [])
    assert not bot_should_draw(safe_hand, [])
    assert bot_should_draw([Card("10", "spade"), Card("5", "heart")], remaining, hit_offset=5)
    assert not bot_should_draw([Card("10", "spade"), Card("8", "heart")], remaining, hit_offset=5)


def test_settle_hands_by_bust_and_rank() -> None:
    from nonebot_plugin_blackjack.cards import Card, settle_hands

    hands = {
        "bust": [Card("10", "spade"), Card("10", "heart"), Card("5", "club")],
        "high": [Card("10", "spade"), Card("10", "heart")],
        "low1": [Card("10", "spade"), Card("5", "heart")],
        "low2": [Card("9", "spade"), Card("6", "heart")],
    }
    results = settle_hands(hands, cap=21)
    assert [result.user_id for result in results] == ["bust", "high", "low1", "low2"]
    by_id = {result.user_id: result for result in results}
    assert (by_id["bust"].busted, by_id["bust"].loss, by_id["bust"].reason) == (True, 1, "bust")
    assert (by_id["high"].loss, by_id["high"].reason) == (0, "safe")
    assert (by_id["low1"].loss, by_id["low1"].reason) == (1, "lowest")
    assert (by_id["low2"].loss, by_id["low2"].reason) == (1, "lowest")

    # 只有一名未爆牌玩家时，不再算作「点数垫底」
    single = settle_hands(
        {
            "a": [Card("10", "spade"), Card("10", "heart"), Card("5", "club")],
            "b": [Card("10", "spade"), Card("7", "heart")],
        },
        cap=21,
    )
    assert {result.user_id: result.loss for result in single} == {"a": 1, "b": 0}

    # 全员爆牌时每人都扣血
    all_bust = settle_hands(
        {
            "a": [Card("10", "spade"), Card("10", "heart"), Card("5", "club")],
            "b": [Card("9", "spade"), Card("9", "heart"), Card("9", "club")],
        },
        cap=21,
    )
    assert all(result.busted and result.loss == 1 for result in all_bust)


def test_command_parsing() -> None:
    from nonebot_plugin_blackjack.matcher import parse_command, parse_int

    assert parse_command(()) == ("help", ())
    assert parse_command(("draw",)) == ("draw", ())
    assert parse_command(("抽牌",)) == ("draw", ())
    assert parse_command(("setting", "cap", "18")) == ("setting", ("cap", "18"))
    assert parse_command(("设置", "cap", "21")) == ("setting", ("cap", "21"))
    assert parse_command(("加入",)) == ("join", ())
    assert parse_command(("unknown",)) == ("unknown", ())
    assert parse_int("18") == 18
    assert parse_int("abc") is None


def test_render_board_image() -> None:
    from nonebot_plugin_blackjack.cards import Card
    from nonebot_plugin_blackjack.render import RenderPlayer, render_board

    players = [
        RenderPlayer(
            nickname="玩家一",
            hp=5,
            status="等待选择",
            cards=(Card("A", "spade"), Card("10", "heart")),
            new_card=None,
            total_line="总点数 21 / 上限 21",
            bust_line="爆牌率 0%",
        ),
        RenderPlayer(
            nickname="人机1",
            hp=3,
            status="爆牌",
            cards=(Card("K", "club"), Card("Q", "diamond"), Card("5", "spade")),
            new_card=Card("5", "spade"),
            total_line="总点数 25 / 上限 21",
            bust_line="爆牌率 100%",
            busted=True,
        ),
    ]
    data = render_board(players, "第 2 轮 · 第 4 回合")
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(data) > 2000
    # 多张手牌换行也不能崩溃
    many_cards = tuple(Card("2", "spade") for _ in range(14))
    data = render_board(
        [
            RenderPlayer(
                nickname="很长很长的玩家昵称" * 4,
                hp=1,
                status="跳过",
                cards=many_cards,
                new_card=many_cards[0],
                total_line="总点数 28 / 上限 21",
                bust_line="爆牌率 100%",
                busted=True,
            )
        ],
        "第 10 轮 · 第 12 回合",
    )
    assert data.startswith(b"\x89PNG\r\n\x1a\n")


class ScriptedDeck:
    """按给定顺序发牌的测试牌堆。"""

    def __init__(self, cards: list) -> None:
        self._cards = list(cards)

    @property
    def remaining(self) -> int:
        return len(self._cards)

    def remaining_cards(self) -> list:
        return list(self._cards)

    def draw(self):
        if not self._cards:
            return None
        return self._cards.pop(0)

    def composition(self) -> dict:
        result = {"spade": {}, "heart": {}, "club": {}, "diamond": {}}
        for card in self._cards:
            counts = result[card.suit]
            counts[card.rank] = counts.get(card.rank, 0) + 1
        return result


async def _wait_until(predicate, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("等待异步状态超时")
        await asyncio.sleep(0.01)


def _patch_messages(monkeypatch: pytest.MonkeyPatch):
    messages = importlib.import_module("nonebot_plugin_blackjack.messages")
    mocks = {
        "send_panel": AsyncMock(),
        "send_draw_result": AsyncMock(),
        "send_round_settlement": AsyncMock(),
        "send_final_result": AsyncMock(),
        "send_ack": AsyncMock(),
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
        assert writable is True
        return FakeUser(user_id)

    monkeypatch.setattr(game, "get_user", fake_get_user)
    return rewards


@pytest.mark.asyncio
async def test_room_multi_round_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_blackjack.cards import Card
    from nonebot_plugin_blackjack.game import BlackjackRoom

    mocks = _patch_messages(monkeypatch)
    rewards = _patch_rewards(monkeypatch)

    round1 = ScriptedDeck(
        [
            Card("10", "spade"),
            Card("7", "heart"),
            Card("10", "club"),
            Card("8", "diamond"),
            Card("10", "heart"),
            Card("2", "spade"),
            Card("A", "club"),
        ]
    )
    round2 = ScriptedDeck(
        [
            Card("10", "spade"),
            Card("10", "heart"),
            Card("9", "club"),
            Card("9", "diamond"),
            Card("10", "club"),
            Card("2", "spade"),
            Card("A", "heart"),
        ]
    )
    decks = iter([round1, round2])
    room = BlackjackRoom("group-1", "u1", bot=object(), event=object())
    room.roguelike_enabled = False
    room.initial_hp = 2
    room.deck_factory = lambda _rng: next(decks)
    room.add_player("u1", "nat-u1", "玩家一", auto_draw=False)
    room.add_player("u2", "nat-u2", "玩家二", auto_draw=False)
    room.begin()
    try:
        # 第 1 轮第 1 回合：轮到两人决定
        await _wait_until(lambda: mocks["send_panel"].await_count == 1)
        u1 = room.get_player("u1")
        u2 = room.get_player("u2")
        assert u1 is not None and u2 is not None
        assert room.round_no == 1 and room.turn_no == 1
        outcome = await room.choose("u1", "draw")
        assert outcome == "ok"
        assert mocks["send_ack"].await_count == 1
        assert mocks["send_ack"].await_args.args[2:] == ("draw", 1, 2)
        # 发牌前可以更改选择
        assert (await room.choose("u1", "stand")) == "ok"
        assert mocks["send_ack"].await_args.args[2:] == ("stand", 1, 2)
        assert (await room.choose("u1", "draw")) == "ok"
        assert mocks["send_ack"].await_args.args[2:] == ("draw", 1, 2)
        assert (await room.choose("u2", "stand")) == "ok"
        assert mocks["send_ack"].await_args.args[2:] == ("stand", 2, 2)

        # 结算后进入第 2 轮
        await _wait_until(lambda: mocks["send_panel"].await_count == 2)
        assert mocks["send_round_settlement"].await_count == 1
        report = mocks["send_round_settlement"].await_args.args[1]
        assert report.round_no == 1 and report.survivors == 2
        entries = {entry.user_id: entry for entry in report.entries}
        assert (entries["u1"].busted, entries["u1"].loss, entries["u1"].hp_after) == (True, 1, 1)
        assert (entries["u2"].busted, entries["u2"].loss, entries["u2"].hp_after) == (False, 0, 2)
        assert room.round_no == 2 and room.turn_no == 1
        assert mocks["send_draw_result"].await_count == 1

        # 第 2 轮：u1 再次爆牌出局，u2 存活获胜
        assert (await room.choose("u1", "draw")) == "ok"
        assert (await room.choose("u2", "stand")) == "ok"
        await _wait_until(lambda: mocks["send_final_result"].await_count == 1)
        assert mocks["send_round_settlement"].await_count == 2
        report = mocks["send_round_settlement"].await_args.args[1]
        assert report.round_no == 2 and report.survivors == 1
        final_args = mocks["send_final_result"].await_args.args
        assert final_args[1] == ["u2"]
        assert final_args[2] == {"u1": 2.0, "u2": 8.0}
        assert final_args[3] == 2
        assert rewards == {"u1": 2.0, "u2": 8.0}
        assert room.status == "ended"
        assert room.round_no == 2
        assert u1.eliminated and u1.hp == 0

        # 已结束的回合 / 房间不再接受选择
        assert (await room.choose("u2", "stand")) == "not_playing"
    finally:
        room.dissolve()


@pytest.mark.asyncio
async def test_auto_draw_trait(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_blackjack.cards import Card, hand_value
    from nonebot_plugin_blackjack.game import BlackjackRoom

    mocks = _patch_messages(monkeypatch)
    rewards = _patch_rewards(monkeypatch)

    deck = ScriptedDeck(
        [
            Card("5", "spade"),
            Card("6", "heart"),
            Card("10", "club"),
            Card("7", "diamond"),
            Card("10", "heart"),
            Card("A", "club"),
            Card("2", "spade"),
            Card("3", "club"),
        ]
    )
    room = BlackjackRoom("group-2", "auto", bot=object(), event=object())
    room.roguelike_enabled = False
    room.initial_hp = 1
    room.deck_factory = lambda _rng: deck
    room.add_player("auto", "nat-auto", "自动玩家", auto_draw=True)
    room.add_player("manual", "nat-manual", "手动玩家", auto_draw=False)
    room.begin()
    try:
        await _wait_until(lambda: mocks["send_panel"].await_count == 1)
        auto = room.get_player("auto")
        manual = room.get_player("manual")
        assert auto is not None and manual is not None
        # 11 点无爆牌风险：自动抽牌，不需要等待手动玩家输入
        assert auto.decision == "draw" and auto.auto_decided is True
        assert manual.decision is None
        # 总点数 11 时牌堆中任意牌都安全
        assert (await room.choose("auto", "draw")) == "auto"
        assert (await room.choose("manual", "stand")) == "ok"
        await _wait_until(lambda: mocks["send_panel"].await_count == 2)
        assert mocks["send_draw_result"].await_count == 1
        assert hand_value(auto.hand, room.point_cap) == 21
        assert auto.decision is None
        # 21 点再抽必爆，不再自动抽牌
        assert (await room.choose("auto", "stand")) == "ok"
        await _wait_until(lambda: mocks["send_final_result"].await_count == 1)
        # 两人都未爆牌：点数低的 manual（17 点）扣 1 点生命后出局
        report = mocks["send_round_settlement"].await_args.args[1]
        entries = {entry.user_id: entry for entry in report.entries}
        assert entries["manual"].reason == "lowest" and entries["manual"].hp_after == 0
        assert entries["auto"].hp_after == 1
        assert mocks["send_final_result"].await_args.args[1] == ["auto"]
        assert rewards == {"auto": 8.0, "manual": 2.0}
    finally:
        room.dissolve()


@pytest.mark.asyncio
async def test_real_lang_helper_resolves_blackjack_texts() -> None:
    from nonebot_plugin_blackjack.lang import lang
    from nonebot_plugin_blackjack.messages import _rule_args
    from nonebot_plugin_larklang.__main__ import load_languages

    await load_languages()
    user_id = "mlsid::--lang=zh_hans"
    assert "21点" in await lang.text("help.description", user_id)
    body_md = await lang.text("rules.body_md", user_id, *_rule_args())
    assert "{0}" not in body_md and "90" in body_md and "VimCoin" in body_md
    body_plain = await lang.text("rules.body_plain", user_id, *_rule_args())
    assert "{12}" not in body_plain
    ack = await lang.text(
        "ack.message_md",
        user_id,
        at='<qqbot-at-user id="u1" />',
        choice="抽牌",
        decided=1,
        total=2,
    )
    assert "已决定：1/2" in ack and '<qqbot-at-user id="u1" />' in ack
    auto = await lang.text("auto.title_on_md", user_id)
    assert "自动抽牌" in auto
    for key in ("room.cmd_line", "panel.hand_line_md", "settle.line_md", "final.player_line_md"):
        text = await lang.text(key, user_id)
        assert not text.startswith("[缺失:")


@pytest.mark.asyncio
async def test_room_card_markdown_has_commands_and_buttons() -> None:
    from nonebot_plugin_blackjack.game import BlackjackRoom
    from nonebot_plugin_blackjack.messages import build_room_markdown, build_room_plain
    from nonebot_plugin_larklang.__main__ import load_languages

    await load_languages()
    user_id = "mlsid::--lang=zh_hans"
    room = BlackjackRoom("group-card", "u1", bot=object(), event=object())
    room.add_player("u1", "nat-u1", "玩家一", auto_draw=True)
    room.add_player("u2", "nat-u2", "玩家二", auto_draw=False)
    markdown = await build_room_markdown(room, user_id)
    assert "21点房间" in markdown
    assert "玩家一" in markdown and "玩家二" in markdown
    assert "<qqbot-cmd-input" in markdown
    assert "setting cap 21" in markdown
    assert "auto off" in markdown
    plain = await build_room_plain(room, user_id)
    assert "21点房间" in plain and "<qqbot-cmd-input" not in plain
    assert "setting players" in plain and "auto on / off" in plain
