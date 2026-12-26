"""``/blackjack``（别名 21点 / 二十一点 / bj）指令与房间操作。"""

from __future__ import annotations

from typing import NoReturn, Optional

from nonebot.adapters import Bot, Event
from nonebot_plugin_alconna import Alconna, Args, Arparma, MultiVar, on_alconna
from nonebot_plugin_larkuser import get_user
from nonebot_plugin_larkuser.utils.matcher import patch_matcher
from nonebot_plugin_larkutils import get_group_id, get_user_id
from nonebot_plugin_larkutils.user import is_private_message

from . import messages
from .config import config
from .game import BlackjackRoom, TurnDecision, rooms
from .lang import lang
from .store import get_auto_draw, set_auto_draw

COMMAND = "blackjack"

blackjack = on_alconna(
    Alconna(COMMAND, Args["text?", MultiVar(str)]),
    aliases={"21点", "二十一点", "bj"},
    use_cmd_start=True,
)
patch_matcher(blackjack)

ACTION_ALIASES: dict[str, str] = {
    "help": "help",
    "帮助": "help",
    "规则": "help",
    "规则说明": "help",
    "玩法": "help",
    "说明": "help",
    "create": "create",
    "创建": "create",
    "新建": "create",
    "join": "join",
    "加入": "join",
    "quit": "quit",
    "leave": "quit",
    "exit": "quit",
    "退出": "quit",
    "离开": "quit",
    "解散": "quit",
    "start": "start",
    "开始": "start",
    "restart": "restart",
    "again": "restart",
    "再来一局": "restart",
    "重开": "restart",
    "draw": "draw",
    "hit": "draw",
    "抽牌": "draw",
    "要牌": "draw",
    "stand": "stand",
    "停牌": "stand",
    "deck": "deck",
    "牌堆": "deck",
    "查看牌堆": "deck",
    "auto": "auto",
    "自动抽牌": "auto",
    "自动": "auto",
    "bot": "bot",
    "bots": "bot",
    "人机": "bot",
    "setting": "setting",
    "settings": "setting",
    "设置": "setting",
    "status": "status",
    "状态": "status",
    "房间": "status",
    "查看房间": "status",
    "shop": "shop",
    "商店": "shop",
    "巫术商店": "shop",
    "buy": "buy",
    "购买": "buy",
    "买": "buy",
    "refresh": "refresh",
    "刷新": "refresh",
    "刷新商店": "refresh",
    "done": "done",
    "finish": "done",
    "完成": "done",
    "完成购物": "done",
    "pick": "pick",
    "选": "pick",
    "选择": "pick",
    "skip": "skip",
    "跳过": "skip",
    "discard": "discard",
    "丢弃": "discard",
    "弃牌": "discard",
    "keep": "keep",
    "保留": "keep",
    "留下": "keep",
}

OUTCOME_ERROR_KEYS = {
    "not_playing": "error.not_playing",
    "not_in_room": "error.not_in_room",
    "inactive": "error.inactive_player",
    "auto": "error.auto_decided",
    "closed": "error.closed_for_turn",
    "shopping": "error.shop_playing",
}

ON_WORDS = {"on", "开", "开启", "true", "1", "enable", "enabled"}
OFF_WORDS = {"off", "关", "关闭", "false", "0", "disable", "disabled"}
ADD_WORDS = {"add", "添加", "加"}
REMOVE_WORDS = {"remove", "remove-bot", "delete", "del", "删除", "删"}
PLAYERS_WORDS = {"players", "player", "max-players", "人数", "人数限制", "人数上限"}
CAP_WORDS = {"cap", "point-cap", "limit", "上限", "点数上限", "点数"}
HP_WORDS = {"hp", "life", "生命", "初始生命", "生命值", "初始生命值"}
ROGUELIKE_WORDS = {"roguelike", "rl", "witch", "magic", "巫术", "巫术模式", "祝福", "肉鸽"}

SHOP_ERROR_KEYS = {
    "not_shopping": "error.not_shopping",
    "shop_done": "error.shop_done",
    "pending": "error.shop_pending",
    "bad_index": "error.bad_index",
    "sold": "error.offer_sold",
    "slots_full": "error.slots_full",
    "owned": "error.owned_blessing",
    "no_gold": "error.no_gold",
    "no_cards": "error.no_cards",
    "no_pending": "error.no_pending",
    "not_in_room": "error.not_in_room",
}


def extract_words(result: Arparma) -> tuple[str, ...]:
    """从 Alconna 解析结果里取出指令后面的词（与海龟汤一致的处理）。"""
    raw = result.all_matched_args.get("text")
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw,)
    try:
        return tuple(str(word) for word in raw)
    except TypeError:
        return (str(raw),)


def parse_command(words: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    parts = [word.strip() for word in words if word.strip()]
    if not parts:
        return "help", ()
    head = parts[0].lower()
    action = ACTION_ALIASES.get(head, "unknown")
    return action, tuple(parts[1:])


def parse_int(value: str) -> Optional[int]:
    try:
        return int(value)
    except ValueError:
        return None


async def fail_if_private(private: bool, user_id: str) -> None:
    if private:
        await lang.finish("error.only_group", user_id)


async def send_help(bot: Bot, event: Event, user_id: str) -> NoReturn:
    await messages.send_help(bot, event, user_id)
    await blackjack.finish()


async def handle_auto(
    bot: Bot,
    event: Event,
    user_id: str,
    private: bool,
    rest: tuple[str, ...],
) -> None:
    enabled: Optional[bool] = None
    if rest:
        word = rest[0].lower()
        if word in ON_WORDS:
            enabled = True
        elif word in OFF_WORDS:
            enabled = False
        else:
            await lang.finish("error.auto_usage", user_id)
    if enabled is None:
        current = await get_auto_draw(user_id)
        await messages.send_auto_setting(bot, event, user_id, current, updated=False)
        return
    await set_auto_draw(user_id, enabled)
    if not private:
        for room in rooms.values():
            player = room.get_player(user_id)
            if player is not None:
                player.auto_draw = enabled
    await messages.send_auto_setting(bot, event, user_id, enabled, updated=True)


async def handle_status(
    bot: Bot,
    event: Event,
    user_id: str,
    group_id: str,
    private: bool,
) -> NoReturn:
    await fail_if_private(private, user_id)
    room = rooms.get(group_id)
    if room is None:
        await lang.finish("error.no_room", user_id)
    room.update_event(event, bot)
    if room.status == "playing":
        player = room.get_player(user_id)
        if room.shop_active and player is not None and player.roguelike.shop is not None:
            await messages.send_shop(room, player)
        else:
            await messages.send_panel(room)
    else:
        await messages.send_room_card(room, user_id)
    await blackjack.finish()


async def handle_create(bot: Bot, event: Event, user_id: str, group_id: str) -> NoReturn:
    existing = rooms.get(group_id)
    if existing is not None:
        if existing.status == "playing":
            await lang.finish("error.room_playing", user_id)
        if existing.status == "waiting":
            await lang.finish("error.room_exists", user_id)
        existing.dissolve()
    user = await get_user(user_id)
    auto_draw = await get_auto_draw(user_id)
    room = BlackjackRoom(group_id, user_id, bot, event)
    rooms[group_id] = room
    room.add_player(user_id, event.get_user_id(), user.get_nickname(), auto_draw)
    header = await lang.text("room.created", user_id)
    await messages.send_room_card(room, user_id, header)
    await blackjack.finish()


async def handle_join(event: Event, user_id: str, room: BlackjackRoom) -> NoReturn:
    if room.status == "playing":
        await lang.finish("error.room_playing", user_id)
    if room.status == "ended":
        await lang.finish("error.use_restart", user_id)
    if room.get_player(user_id) is not None:
        await lang.finish("error.already_in_room", user_id)
    if room.is_full:
        await lang.finish("error.room_full", user_id, len(room.players), room.max_players)
    user = await get_user(user_id)
    auto_draw = await get_auto_draw(user_id)
    nickname = user.get_nickname()
    room.add_player(user_id, event.get_user_id(), nickname, auto_draw)
    header = await lang.text("room.joined", user_id, nickname)
    await messages.send_room_card(room, user_id, header)
    await blackjack.finish()


async def handle_start(user_id: str, room: BlackjackRoom) -> NoReturn:
    if room.owner != user_id:
        await lang.finish("error.not_owner", user_id)
    if room.status == "playing":
        await lang.finish("error.room_playing", user_id)
    if room.status == "ended":
        await lang.finish("error.use_restart", user_id)
    if len(room.players) < config.blackjack_min_players:
        await lang.finish("error.not_enough_players", user_id, config.blackjack_min_players)
    room.begin()
    await blackjack.finish()


async def handle_restart(user_id: str, room: BlackjackRoom) -> NoReturn:
    if room.owner != user_id:
        await lang.finish("error.not_owner", user_id)
    if room.status == "playing":
        await lang.finish("error.room_playing", user_id)
    if room.status == "waiting":
        await lang.finish("error.game_not_started", user_id)
    if len(room.players) < config.blackjack_min_players:
        await lang.finish("error.not_enough_players", user_id, config.blackjack_min_players)
    room.begin()
    await blackjack.finish()


async def handle_quit(user_id: str, room: BlackjackRoom) -> NoReturn:
    if room.status == "playing":
        await lang.finish("error.playing_cannot_quit", user_id)
    player = room.get_player(user_id)
    if player is None:
        await lang.finish("error.not_in_room", user_id)
    if room.owner == user_id:
        await room.send_text(await lang.text("room.disbanded", user_id))
        room.dissolve()
    else:
        room.players.remove(player)
        await room.send_text(await lang.text("room.left", user_id, player.nickname))
        if not room.players:
            room.dissolve()
    await blackjack.finish()


async def handle_bot(user_id: str, room: BlackjackRoom, rest: tuple[str, ...]) -> NoReturn:
    if room.owner != user_id:
        await lang.finish("error.not_owner", user_id)
    if room.status == "playing":
        await lang.finish("error.room_playing", user_id)
    if not rest:
        await lang.finish("bot.usage", user_id)
    sub = rest[0].lower()
    if sub in ADD_WORDS:
        if room.is_full:
            await lang.finish("error.room_full", user_id, len(room.players), room.max_players)
        number = room.next_bot_number
        nickname = await lang.text("room.bot_name", user_id, number)
        room.add_bot(nickname)
        header = await lang.text("bot.added", user_id, nickname)
        await messages.send_room_card(room, user_id, header)
        await blackjack.finish()
    if sub in REMOVE_WORDS:
        removed = room.remove_last_bot()
        if removed is None:
            await lang.finish("error.no_bots", user_id)
        header = await lang.text("bot.removed", user_id, removed.nickname)
        await messages.send_room_card(room, user_id, header)
        await blackjack.finish()
    await lang.finish("bot.usage", user_id)


def setting_usage_args() -> tuple[object, ...]:
    return (
        config.blackjack_min_players,
        config.blackjack_max_players,
        config.blackjack_min_point_cap,
        config.blackjack_max_point_cap,
        config.blackjack_min_initial_hp,
        config.blackjack_max_initial_hp,
    )


async def handle_setting(user_id: str, room: BlackjackRoom, rest: tuple[str, ...]) -> NoReturn:
    if room.owner != user_id:
        await lang.finish("error.not_owner", user_id)
    if room.status == "playing":
        await lang.finish("error.room_playing", user_id)
    if len(rest) < 2:
        await lang.finish("setting.usage", user_id, *setting_usage_args())
    sub = rest[0].lower()
    if sub in ROGUELIKE_WORDS:
        word = rest[1].lower()
        if word in ON_WORDS:
            enabled = True
        elif word in OFF_WORDS:
            enabled = False
        else:
            await lang.finish("error.roguelike_usage", user_id)
        room.roguelike_enabled = enabled
        state_text = await lang.text("room.roguelike_on" if enabled else "room.roguelike_off", user_id)
        header = await lang.text("setting.roguelike_updated", user_id, state_text)
        await messages.send_room_card(room, user_id, header)
        await blackjack.finish()
    value = parse_int(rest[1])
    if value is None:
        await lang.finish("error.invalid_value", user_id)
    if sub in PLAYERS_WORDS:
        if not config.blackjack_min_players <= value <= config.blackjack_max_players:
            await lang.finish(
                "error.player_count_range",
                user_id,
                config.blackjack_min_players,
                config.blackjack_max_players,
            )
        if value < len(room.players):
            await lang.finish("error.player_count_below", user_id, len(room.players))
        room.max_players = value
        header = await lang.text("setting.players_updated", user_id, value)
    elif sub in CAP_WORDS:
        if not config.blackjack_min_point_cap <= value <= config.blackjack_max_point_cap:
            await lang.finish(
                "error.cap_range",
                user_id,
                config.blackjack_min_point_cap,
                config.blackjack_max_point_cap,
                config.blackjack_max_point_cap,
            )
        room.point_cap = value
        header = await lang.text("setting.cap_updated", user_id, value)
    elif sub in HP_WORDS:
        if not config.blackjack_min_initial_hp <= value <= config.blackjack_max_initial_hp:
            await lang.finish(
                "error.hp_range",
                user_id,
                config.blackjack_min_initial_hp,
                config.blackjack_max_initial_hp,
            )
        room.initial_hp = value
        header = await lang.text("setting.hp_updated", user_id, value)
    else:
        await lang.finish("setting.usage", user_id, *setting_usage_args())
    await messages.send_room_card(room, user_id, header)
    await blackjack.finish()


async def _shop_finish_error(
    room: BlackjackRoom,
    user_id: str,
    result: str,
) -> None:
    if result == "ok":
        player = room.get_player(user_id)
        if player is not None and player.roguelike.shop is not None:
            await messages.send_shop(room, player)
        await blackjack.finish()
    if result in SHOP_ERROR_KEYS:
        await lang.finish(SHOP_ERROR_KEYS[result], user_id)
    await lang.finish("error.unknown_action", user_id)


async def handle_shop_command(
    user_id: str,
    room: BlackjackRoom,
    action: str,
    rest: tuple[str, ...],
) -> NoReturn:
    if action == "shop":
        player = room.get_player(user_id)
        if player is None:
            await lang.finish("error.not_in_room", user_id)
        if room.status != "playing" or not room.shop_active or player.roguelike.shop is None:
            await lang.finish("error.not_shopping", user_id)
        await messages.send_shop(room, player)
        await blackjack.finish()
    if action == "refresh":
        result = await room.shop_refresh(user_id)
        await _shop_finish_error(room, user_id, result)
    if action == "done":
        result = await room.shop_done(user_id)
        if result != "ok":
            await lang.finish(SHOP_ERROR_KEYS.get(result, "error.unknown_action"), user_id)
        await room.send_text(await lang.text("shop.done_notice", user_id))
        await blackjack.finish()
    if action == "skip":
        result = await room.shop_skip(user_id)
        await _shop_finish_error(room, user_id, result)
    if action == "pick":
        if not rest:
            await lang.finish("error.shop_usage", user_id)
        index = parse_int(rest[0])
        if index is None:
            await lang.finish("error.invalid_value", user_id)
        result = await room.shop_pick(user_id, index - 1)
        await _shop_finish_error(room, user_id, result)
    if action == "buy":
        if not rest:
            await lang.finish("error.shop_usage", user_id)
        index = parse_int(rest[0])
        if index is None:
            await lang.finish("error.invalid_value", user_id)
        result = await room.shop_buy(user_id, index - 1)
        await _shop_finish_error(room, user_id, result)
    await lang.finish("error.unknown_action", user_id)


async def handle_discard_choice(user_id: str, room: BlackjackRoom, discard: bool) -> NoReturn:
    if room.status != "playing":
        await lang.finish("error.not_playing", user_id)
    result = await room.resolve_discard(user_id, discard)
    if result == "ok":
        await blackjack.finish()
    if result == "no_pending":
        await lang.finish("error.no_discard", user_id)
    if result == "not_yours":
        await lang.finish("error.not_yours_discard", user_id)
    await lang.finish("error.unknown_action", user_id)


async def handle_turn_action(user_id: str, room: BlackjackRoom, action: str) -> NoReturn:
    if room.status != "playing":
        await lang.finish("error.not_playing", user_id)
    if room.get_player(user_id) is None:
        await lang.finish("error.not_in_room", user_id)
    decision: TurnDecision = "draw" if action == "draw" else "stand"
    outcome = await room.choose(user_id, decision)
    if outcome == "ok":
        await blackjack.finish()
    await lang.finish(OUTCOME_ERROR_KEYS.get(outcome, "error.unknown_action"), user_id)


async def handle_deck(user_id: str, room: BlackjackRoom) -> NoReturn:
    if room.status != "playing":
        await lang.finish("error.not_playing", user_id)
    if room.get_player(user_id) is None:
        await lang.finish("error.not_in_room", user_id)
    await messages.send_deck(room, user_id)
    await blackjack.finish()


@blackjack.handle()
async def _(
    bot: Bot,
    event: Event,
    result: Arparma,
    user_id: str = get_user_id(),
    group_id: str = get_group_id(),
    private: bool = is_private_message(),
) -> None:
    action, rest = parse_command(extract_words(result))
    if action == "help":
        await send_help(bot, event, user_id)
    if action == "auto":
        await handle_auto(bot, event, user_id, private, rest)
        await blackjack.finish()
    if action == "status":
        await handle_status(bot, event, user_id, group_id, private)
    await fail_if_private(private, user_id)
    if action == "create":
        await handle_create(bot, event, user_id, group_id)
    room = rooms.get(group_id)
    if room is None:
        await lang.finish("error.no_room", user_id)
    room.update_event(event, bot)
    if action == "join":
        await handle_join(event, user_id, room)
    if action == "start":
        await handle_start(user_id, room)
    if action == "restart":
        await handle_restart(user_id, room)
    if action == "quit":
        await handle_quit(user_id, room)
    if action == "bot":
        await handle_bot(user_id, room, rest)
    if action == "setting":
        await handle_setting(user_id, room, rest)
    if action in ("draw", "stand"):
        await handle_turn_action(user_id, room, action)
    if action == "deck":
        await handle_deck(user_id, room)
    if action in ("shop", "buy", "refresh", "done", "pick", "skip"):
        await handle_shop_command(user_id, room, action, rest)
    if action in ("discard", "keep"):
        await handle_discard_choice(user_id, room, action == "discard")
    await lang.finish("error.unknown_action", user_id)
