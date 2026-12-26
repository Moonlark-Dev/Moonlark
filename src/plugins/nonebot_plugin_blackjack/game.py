"""21 点的房间状态机与游戏流程（含巫术模式：牌库、祝福、商店）。"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from typing import Callable, Literal, Optional

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot_plugin_alconna import UniMessage
from nonebot_plugin_larkuser import get_user

from . import messages, roguelike
from .cards import Card, Deck, LossReason, bot_should_draw, can_draw_safely, draw_start_deck, hand_value, is_bust
from .config import config
from .lang import lang

RoomStatus = Literal["waiting", "playing", "ended"]
TurnDecision = Literal["draw", "stand"]

# 会话 ID（群 ID + 平台） -> 当前房间
rooms: dict[str, "BlackjackRoom"] = {}


@dataclass
class Player:
    user_id: str
    native_id: Optional[str]
    nickname: str
    is_bot: bool = False
    hp: int = 5
    auto_draw: bool = True
    hand: list[Card] = field(default_factory=list)
    stood: bool = False
    busted: bool = False
    eliminated: bool = False
    decision: Optional[TurnDecision] = None
    auto_decided: bool = False
    rounds_played: int = 0
    deck: Optional[Deck] = None
    roguelike: roguelike.PlayerRoguelike = field(default_factory=roguelike.PlayerRoguelike)


@dataclass(frozen=True)
class SettleEntry:
    user_id: str
    nickname: str
    is_bot: bool
    points: int
    busted: bool
    loss: int
    reason: LossReason
    hp_before: int
    hp_after: int
    eliminated: bool
    gold_gain: int = 0
    gold_after: int = 0
    extra_points: int = 0
    cap: int = 0


@dataclass
class RoundReport:
    round_no: int
    entries: list[SettleEntry]
    survivors: int


class BlackjackRoom:
    def __init__(self, group_id: str, owner: str, bot: Bot, event: Event) -> None:
        self.group_id = group_id
        self.owner = owner
        self.bot = bot
        self.last_event = event
        self.players: list[Player] = []
        self.status: RoomStatus = "waiting"
        self.max_players: int = config.blackjack_default_max_players
        self.point_cap: int = config.blackjack_default_point_cap
        self.initial_hp: int = config.blackjack_default_initial_hp
        self.roguelike_enabled: bool = config.blackjack_roguelike_enabled
        self.round_no = 0
        self.turn_no = 0
        self.rng: random.Random = random.SystemRandom()
        self.deck_factory: Callable[[random.Random], Deck] = lambda rng: Deck(rng=rng)
        self.start_deck_factory: Callable[[random.Random], list[Card]] = lambda rng: draw_start_deck(
            rng, config.blackjack_roguelike_start_deck_size
        )
        self.deck = self.deck_factory(self.rng)
        self.rewards: dict[str, float] = {}
        self.game_task: Optional[asyncio.Task[None]] = None
        self.dissolve_task: Optional[asyncio.Task[None]] = None
        self._lock = asyncio.Lock()
        self._turn_event = asyncio.Event()
        self._discard_event = asyncio.Event()
        self._shop_event = asyncio.Event()
        self.accepting_decisions = False
        self.shop_active = False
        self.pending_discard: Optional[tuple[str, Card]] = None
        self._bot_sequence = 0
        self.finishing = False

    # ---------- 玩家 ----------

    def add_player(self, user_id: str, native_id: Optional[str], nickname: str, auto_draw: bool = True) -> Player:
        player = Player(
            user_id=user_id,
            native_id=native_id,
            nickname=nickname,
            auto_draw=auto_draw,
            hp=self.initial_hp,
        )
        self.players.append(player)
        return player

    def add_bot(self, nickname: str) -> Player:
        self._bot_sequence += 1
        player = Player(
            user_id=f"bot:{self.group_id}:{self._bot_sequence}",
            native_id=None,
            nickname=nickname,
            is_bot=True,
            auto_draw=True,
            hp=self.initial_hp,
        )
        self.players.append(player)
        return player

    def remove_last_bot(self) -> Optional[Player]:
        for index in range(len(self.players) - 1, -1, -1):
            if self.players[index].is_bot:
                return self.players.pop(index)
        return None

    def get_player(self, user_id: str) -> Optional[Player]:
        return next((player for player in self.players if player.user_id == user_id), None)

    @property
    def is_full(self) -> bool:
        return len(self.players) >= self.max_players

    @property
    def bot_count(self) -> int:
        return sum(1 for player in self.players if player.is_bot)

    @property
    def next_bot_number(self) -> int:
        return self._bot_sequence + 1

    def alive_players(self) -> list[Player]:
        return [player for player in self.players if player.hp > 0]

    def active_players(self) -> list[Player]:
        return [player for player in self.alive_players() if not player.stood and not player.busted]

    # ---------- 牌与点数 ----------

    def deck_for(self, player: Player) -> Deck:
        if self.roguelike_enabled and player.deck is not None:
            return player.deck
        return self.deck

    def remaining_for(self, player: Player) -> list[Card]:
        return self.deck_for(player).remaining_cards()

    def effective_cap(self, player: Player) -> int:
        if self.roguelike_enabled:
            return roguelike.current_cap(self, player)
        return self.point_cap

    def effective_bonus(self, player: Player) -> int:
        if self.roguelike_enabled:
            return player.roguelike.points_bonus
        return 0

    def effective_extra(self, player: Player) -> int:
        if self.roguelike_enabled:
            return roguelike.current_extra(player)
        return 0

    def player_points(self, player: Player) -> int:
        if self.roguelike_enabled:
            return roguelike.current_points(self, player)
        return hand_value(player.hand, self.point_cap)

    # ---------- 事件与发送 ----------

    def update_event(self, event: Event, bot: Optional[Bot] = None) -> None:
        self.last_event = event
        if bot is not None:
            self.bot = bot

    async def send(self, message: UniMessage, event: Optional[Event] = None) -> None:
        try:
            await message.send(target=event or self.last_event, bot=self.bot)
        except Exception:
            logger.opt(exception=True).warning(f"21点：向会话 {self.group_id} 发送消息失败")

    async def send_text(self, text: str) -> None:
        await self.send(UniMessage(text))

    async def send_lang(self, key: str, *args: object) -> None:
        await self.send_text(await lang.text(key, self.owner, *args))

    # ---------- 游戏生命周期 ----------

    def begin(self) -> None:
        """开始一局（也会重置已结束房间的玩家状态）。"""
        self.cancel_dissolve()
        self.status = "playing"
        self.round_no = 0
        self.turn_no = 0
        self.rewards = {}
        self.accepting_decisions = False
        self.shop_active = False
        self.pending_discard = None
        self.finishing = False
        for player in self.players:
            player.hp = self.initial_hp
            player.rounds_played = 0
            player.eliminated = False
            player.hand = []
            player.stood = False
            player.busted = False
            player.decision = None
            player.auto_decided = False
            player.deck = None
            roguelike.reset_game(player)
            if self.roguelike_enabled:
                player.deck = Deck(rng=self.rng, cards=self.start_deck_factory(self.rng))
        self._turn_event = asyncio.Event()
        self._discard_event = asyncio.Event()
        self._shop_event = asyncio.Event()
        self.game_task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        try:
            await self._play_game()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.opt(exception=True).error(f"21点：会话 {self.group_id} 的游戏循环异常")
            await self._abort()

    async def _play_game(self) -> None:
        while True:
            self.round_no += 1
            await self._start_round()
            while not self._round_over():
                self.turn_no += 1
                await self._play_turn()
            report = self._settle_round()
            await messages.send_round_settlement(self, report)
            if len([player for player in self.players if player.hp > 0]) < 2:
                break
            if self.roguelike_enabled:
                await self._run_shop_phase()
        await self._finish_game()

    async def _start_round(self) -> None:
        self.shop_active = False
        self.turn_no = 0
        if not self.roguelike_enabled:
            self.deck = self.deck_factory(self.rng)
        for player in self.players:
            player.hand = []
            player.stood = False
            player.busted = False
            player.decision = None
            player.auto_decided = False
            player.eliminated = player.hp <= 0
        if self.roguelike_enabled:
            roguelike.on_round_start(self)
            for player in self.players:
                if player.deck is not None:
                    player.deck.shuffle()
        for player in self.alive_players():
            player.rounds_played += 1
            for _ in range(config.blackjack_initial_cards):
                card = await self._draw_card(player)
                if card is None:
                    break
        for player in self.alive_players():
            for card in list(player.hand):
                if card.enchantment == "reversal":
                    await self._offer_reversal(player, card)
        for player in self.alive_players():
            self._mark_bust(player)

    async def _draw_card(self, player: Player) -> Optional[Card]:
        """从玩家自己的牌库（非巫术模式为公共牌堆）抽一张牌。"""
        deck = self.deck_for(player)
        card = deck.draw()
        if card is None:
            return None
        player.hand.append(card)
        if self.roguelike_enabled:
            roguelike.on_draw_card(self, player, card)
        return card

    def _mark_bust(self, player: Player) -> None:
        if self.roguelike_enabled:
            points = roguelike.current_points(self, player)
            cap = roguelike.current_cap(self, player)
            if points > cap:
                if roguelike.on_bust(self, player):
                    player.busted = False
                else:
                    player.busted = True
            else:
                player.busted = False
        else:
            player.busted = is_bust(player.hand, self.point_cap)

    def _discard_from_hand(self, player: Player, card: Card) -> None:
        player.hand = [item for item in player.hand if item is not card]

    async def _offer_reversal(self, player: Player, card: Card) -> None:
        """处理附术·回溯：可选择丢弃刚抽到的牌。"""
        if not any(item is card for item in player.hand):
            return
        if player.is_bot:
            cap = self.effective_cap(player)
            bonus = self.effective_bonus(player)
            remaining = [item for item in player.hand if item is not card]
            if is_bust(player.hand, cap, bonus) and not is_bust(remaining, cap, bonus):
                self._discard_from_hand(player, card)
            return
        self.pending_discard = (player.user_id, card)
        self._discard_event.clear()
        await messages.send_reversal_prompt(self, player, card)
        try:
            await asyncio.wait_for(self._discard_event.wait(), timeout=config.blackjack_roguelike_reversal_timeout)
        except asyncio.TimeoutError:
            pass
        if self.pending_discard is not None and self.pending_discard[1] is card:
            self.pending_discard = None

    async def resolve_discard(self, user_id: str, discard: bool) -> str:
        async with self._lock:
            pending = self.pending_discard
            if pending is None:
                return "no_pending"
            if pending[0] != user_id:
                return "not_yours"
            player = self.get_player(user_id)
            if player is not None and discard:
                self._discard_from_hand(player, pending[1])
            self.pending_discard = None
            self._discard_event.set()
            return "ok"

    def _round_over(self) -> bool:
        return not self.active_players()

    def _all_decided(self) -> bool:
        return all(player.decision is not None for player in self.active_players())

    async def _play_turn(self) -> None:
        active = self.active_players()
        if not active:
            return
        for player in active:
            player.decision = None
            player.auto_decided = False
            remaining = self.remaining_for(player)
            cap = self.effective_cap(player)
            bonus = self.effective_bonus(player)
            if not remaining:
                player.decision = "stand"
            elif player.is_bot:
                if can_draw_safely(player.hand, remaining, cap, bonus):
                    player.decision = "draw"
                    player.auto_decided = True
                elif bot_should_draw(
                    player.hand,
                    remaining,
                    cap,
                    config.blackjack_bot_hit_offset,
                    bonus,
                ):
                    player.decision = "draw"
                else:
                    player.decision = "stand"
            elif player.auto_draw and can_draw_safely(player.hand, remaining, cap, bonus):
                player.decision = "draw"
                player.auto_decided = True
        if self._all_decided():
            self.accepting_decisions = False
            await self._deal_turn(active)
            return
        self.accepting_decisions = True
        await messages.send_panel(self)
        all_decided = await self._wait_turn()
        async with self._lock:
            self.accepting_decisions = False
            if not all_decided:
                for player in self.active_players():
                    if player.decision is None:
                        player.decision = "stand"
        if not all_decided:
            await self.send_text(await lang.text("panel.timeout", self.owner))
        await self._deal_turn(active)

    async def _wait_turn(self) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + config.blackjack_turn_timeout
        while True:
            async with self._lock:
                if self._all_decided():
                    return True
                self._turn_event.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            try:
                await asyncio.wait_for(self._turn_event.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return False

    async def choose(self, user_id: str, decision: TurnDecision) -> str:
        """记录玩家的选择并发送已决定提示；返回 ``ok`` 或错误码。"""
        async with self._lock:
            if self.status != "playing":
                return "not_playing"
            if self.shop_active:
                return "shopping"
            player = self.get_player(user_id)
            if player is None:
                return "not_in_room"
            if not self.accepting_decisions or self._all_decided():
                return "closed"
            if player.hp <= 0 or player.stood or player.busted:
                return "inactive"
            if player.auto_decided:
                return "auto"
            player.decision = decision
            active = self.active_players()
            decided = sum(1 for item in active if item.decision is not None)
            await messages.send_ack(self, player, decision, decided, len(active))
            if self._all_decided():
                self._turn_event.set()
            return "ok"

    async def _deal_turn(self, turn_players: list[Player]) -> None:
        drawn: list[tuple[Player, Card]] = []
        for player in turn_players:
            if player.decision == "draw":
                card = await self._draw_card(player)
                if card is None:
                    player.stood = True
                    continue
                drawn.append((player, card))
            else:
                player.stood = True
        for player, card in drawn:
            if card.enchantment == "reversal":
                await self._offer_reversal(player, card)
        for player, _card in drawn:
            self._mark_bust(player)
        for player in turn_players:
            player.decision = None
            player.auto_decided = False
        if drawn:
            await messages.send_draw_result(self, drawn)

    def _settle_round(self) -> RoundReport:
        alive = self.alive_players()
        points: dict[str, int] = {}
        for player in alive:
            if self.roguelike_enabled:
                if roguelike.has(player, "three_demons") and roguelike.three_demons_condition(player.hand):
                    player.busted = False
                points[player.user_id] = roguelike.settle_points(self, player)
            else:
                points[player.user_id] = hand_value(player.hand, self.point_cap)
                player.busted = points[player.user_id] > self.point_cap
        safe = [player for player in alive if not player.busted]
        lowest_points: Optional[int] = (
            min((points[player.user_id] for player in safe), default=None) if len(safe) >= 2 else None
        )
        sorted_safe = sorted({points[player.user_id] for player in safe}, reverse=True)
        entries: list[SettleEntry] = []
        for player in alive:
            point = points[player.user_id]
            if player.busted:
                loss, reason = 1, "bust"
            elif lowest_points is not None and point == lowest_points:
                loss, reason = 1, "lowest"
            else:
                loss, reason = 0, "safe"
            hp_before = player.hp
            hp_after = max(0, hp_before - loss)
            extra_points = 0
            gold_gain = 0
            if self.roguelike_enabled:
                extra_points = point - roguelike.current_points(self, player)
                gold_before = player.roguelike.gold
                _gold_delta, heal = roguelike.settle_extras(self, player)
                if heal:
                    hp_after = min(self.initial_hp, hp_after + heal)
                rank = sorted_safe.index(point) + 1 if not player.busted else 0
                player.roguelike.gold += roguelike.round_gold(self.round_no, rank, player.busted)
                gold_gain = player.roguelike.gold - gold_before
            player.hp = hp_after
            if player.hp <= 0:
                player.eliminated = True
            entries.append(
                SettleEntry(
                    user_id=player.user_id,
                    nickname=player.nickname,
                    is_bot=player.is_bot,
                    points=point,
                    busted=player.busted,
                    loss=loss,
                    reason=reason,
                    hp_before=hp_before,
                    hp_after=hp_after,
                    eliminated=player.hp <= 0,
                    gold_gain=gold_gain,
                    gold_after=player.roguelike.gold if self.roguelike_enabled else 0,
                    extra_points=extra_points,
                    cap=self.effective_cap(player),
                ),
            )
        survivors = len([player for player in self.players if player.hp > 0])
        return RoundReport(round_no=self.round_no, entries=entries, survivors=survivors)

    # ---------- 巫术商店 ----------

    def _shop_players(self) -> list[Player]:
        return [player for player in self.players if player.hp > 0 and not player.is_bot]

    async def _run_shop_phase(self) -> None:
        players = self._shop_players()
        if not players:
            return
        self.shop_active = True
        self._shop_event = asyncio.Event()
        for player in players:
            player.roguelike.shop = None
            roguelike.open_shop(self, player)
        await messages.send_shop_overview(self, players)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + config.blackjack_roguelike_shop_timeout
        timed_out = False
        while True:
            async with self._lock:
                if all(player.roguelike.shop is None or player.roguelike.shop.done for player in players):
                    break
                self._shop_event.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                timed_out = True
                break
            try:
                await asyncio.wait_for(self._shop_event.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                timed_out = True
                break
        if timed_out:
            await self.send_text(await lang.text("shop.timeout", self.owner))
        for player in players:
            player.roguelike.shop = None
        self.shop_active = False

    def _require_shop(self, user_id: str) -> tuple[Optional[Player], str]:
        if self.status != "playing" or not self.shop_active:
            return None, "not_shopping"
        player = self.get_player(user_id)
        if player is None:
            return None, "not_in_room"
        if player.roguelike.shop is None:
            return None, "not_shopping"
        return player, "ok"

    async def shop_buy(self, user_id: str, index: int) -> str:
        async with self._lock:
            player, error = self._require_shop(user_id)
            if player is None:
                return error
            return roguelike.buy_offer(self, player, index)

    async def shop_pick(self, user_id: str, index: int) -> str:
        async with self._lock:
            player, error = self._require_shop(user_id)
            if player is None:
                return error
            return roguelike.pick_pending(self, player, index)

    async def shop_skip(self, user_id: str) -> str:
        async with self._lock:
            player, error = self._require_shop(user_id)
            if player is None:
                return error
            return roguelike.skip_pending(self, player)

    async def shop_refresh(self, user_id: str) -> str:
        async with self._lock:
            player, error = self._require_shop(user_id)
            if player is None:
                return error
            return roguelike.refresh_shop(self, player)

    async def shop_done(self, user_id: str) -> str:
        async with self._lock:
            player, error = self._require_shop(user_id)
            if player is None:
                return error
            result = roguelike.finish_shop(player)
            if result != "ok":
                return result
            players = self._shop_players()
            if all(item.roguelike.shop is None or item.roguelike.shop.done for item in players):
                self._shop_event.set()
            return "ok"

    # ---------- 游戏结束 ----------

    async def _finish_game(self) -> None:
        self.status = "ended"
        self.accepting_decisions = False
        self.shop_active = False
        self.game_task = None
        survivors = [player for player in self.players if player.hp > 0]
        winner_ids = [player.user_id for player in survivors]
        rewards: dict[str, float] = {}
        for player in self.players:
            if player.is_bot:
                continue
            amount = config.blackjack_participation_reward if player.rounds_played > 0 else 0.0
            if player.user_id in winner_ids:
                amount += config.blackjack_winner_reward
            if amount <= 0:
                continue
            try:
                user = await get_user(player.user_id, writable=True)
                await user.add_vimcoin(amount)
                rewards[player.user_id] = amount
            except Exception:
                logger.opt(exception=True).warning(f"21点：向 {player.user_id} 发放 VimCoin 失败")
        self.rewards = rewards
        await messages.send_final_result(self, winner_ids, rewards, self.round_no)
        if self.status == "ended":
            self.schedule_dissolve()

    async def _abort(self) -> None:
        self.accepting_decisions = False
        self.shop_active = False
        await self.send_text(await lang.text("room.aborted", self.owner))
        self.dissolve()

    # ---------- 房间生命周期 ----------

    def cancel_dissolve(self) -> None:
        task = self.dissolve_task
        self.dissolve_task = None
        if task is not None and not task.done():
            try:
                current = asyncio.current_task()
            except RuntimeError:
                current = None
            if task is not current:
                task.cancel()

    def schedule_dissolve(self) -> None:
        self.cancel_dissolve()
        self.dissolve_task = asyncio.create_task(self._auto_dissolve())

    async def _auto_dissolve(self) -> None:
        try:
            await asyncio.sleep(config.blackjack_ended_room_timeout)
        except asyncio.CancelledError:
            return
        if rooms.get(self.group_id) is not self or self.status != "ended":
            return
        self.dissolve_task = None
        self.dissolve()
        await self.send_text(await lang.text("room.auto_disbanded", self.owner))

    def dissolve(self) -> None:
        self.cancel_dissolve()
        game_task = self.game_task
        self.game_task = None
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if game_task is not None and not game_task.done() and game_task is not current:
            game_task.cancel()
        if rooms.get(self.group_id) is self:
            rooms.pop(self.group_id, None)
