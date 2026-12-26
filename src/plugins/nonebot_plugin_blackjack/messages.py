"""21 点的消息构建：QQ 官方机器人为 Markdown + 按钮，其它适配器为图片 + 文本。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Optional, Sequence

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot.adapters.qq import Bot as QQBot
from nonebot_plugin_alconna import Button, UniMessage
from nonebot_plugin_larkutils import create_image_markdown, escape_cmd_input, escape_markdown
from nonebot_plugin_larkutils.command import get_command_prefix

from .cards import RANKS, SUIT_SYMBOLS, SUITS, Card, bust_probability
from . import roguelike
from .config import config
from .lang import lang
from .render import RenderPlayer, render_board

if TYPE_CHECKING:
    from .game import BlackjackRoom, Player, RoundReport

COMMAND = "blackjack"

OPERATIONS: tuple[tuple[str, str], ...] = (
    ("ops.create", "create"),
    ("ops.join", "join"),
    ("ops.start", "start"),
    ("ops.quit", "quit"),
    ("ops.restart", "restart"),
    ("ops.draw", "draw"),
    ("ops.stand", "stand"),
    ("ops.deck", "deck"),
    ("ops.auto", "auto"),
    ("ops.auto_on", "auto on"),
    ("ops.auto_off", "auto off"),
    ("ops.bot_add", "bot add"),
    ("ops.bot_remove", "bot remove"),
    ("ops.set_players", f"setting players {config.blackjack_default_max_players}"),
    ("ops.set_cap", f"setting cap {config.blackjack_default_point_cap}"),
    ("ops.set_hp", f"setting hp {config.blackjack_default_initial_hp}"),
    ("ops.status", "status"),
    ("ops.shop", "shop"),
    ("ops.buy", "buy 1"),
    ("ops.refresh", "refresh"),
    ("ops.done", "done"),
    ("ops.set_roguelike_on", "setting roguelike on"),
    ("ops.set_roguelike_off", "setting roguelike off"),
    ("ops.help", "help"),
)


def format_reward(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.2f}".rstrip("0").rstrip(".")


def percent_value(probability: float) -> int:
    return round(probability * 100)


def _cmd_input(text: str, show: str) -> str:
    return f'<qqbot-cmd-input text="{escape_cmd_input(text)}" show="{escape_cmd_input(show)}" reference="false" />'


async def _cmd_input_line(text: str, show: str, user_id: str) -> str:
    return await lang.text("room.cmd_line", user_id, escape_cmd_input(text), escape_cmd_input(show))


def _rule_args() -> tuple[object, ...]:
    return (
        config.blackjack_min_players,
        config.blackjack_max_players,
        config.blackjack_default_max_players,
        config.blackjack_min_point_cap,
        config.blackjack_max_point_cap,
        config.blackjack_default_point_cap,
        config.blackjack_min_initial_hp,
        config.blackjack_max_initial_hp,
        config.blackjack_default_initial_hp,
        config.blackjack_initial_cards,
        config.blackjack_turn_timeout,
        format_reward(config.blackjack_participation_reward),
        format_reward(config.blackjack_winner_reward),
    )


async def _turn_buttons(room: "BlackjackRoom") -> list[Button]:
    prefix = get_command_prefix()
    user_id = room.owner
    return [
        Button("enter", await lang.text("button.stand", user_id), text=f"{prefix}{COMMAND} stand"),
        Button("enter", await lang.text("button.draw", user_id), text=f"{prefix}{COMMAND} draw"),
        Button("enter", await lang.text("button.deck", user_id), text=f"{prefix}{COMMAND} deck"),
    ]


async def send_help(bot: Bot, event: Event, user_id: str) -> None:
    """发送玩法说明与可用操作。QQ 官方全部操作都带命令组件，其它适配器附纯文本指令列表。"""
    prefix = get_command_prefix()
    args = _rule_args()
    if isinstance(bot, QQBot):
        operations = []
        for label_key, suffix in OPERATIONS:
            label = await lang.text(label_key, user_id)
            operations.append("- " + _cmd_input(f"{prefix}{COMMAND} {suffix}", label))
        lines = [
            await lang.text("rules.title_md", user_id),
            await lang.text("rules.body_md", user_id, *args),
            await lang.text("rules.operations_md", user_id),
            "\n".join(operations),
        ]
        message = (
            UniMessage()
            .style("\n\n".join(lines), "markdown")
            .keyboard(
                Button("enter", await lang.text("button.create", user_id), text=f"{prefix}{COMMAND} create"),
                Button("enter", await lang.text("button.join", user_id), text=f"{prefix}{COMMAND} join"),
                Button("enter", await lang.text("button.auto", user_id), text=f"{prefix}{COMMAND} auto"),
                Button("enter", await lang.text("button.status", user_id), text=f"{prefix}{COMMAND} status"),
                row=2,
            )
        )
        try:
            await message.send(target=event, bot=bot)
            return
        except Exception:
            logger.opt(exception=True).warning("21点：发送 QQ 帮助卡片失败，回退纯文本")
    operations_plain = []
    for label_key, suffix in OPERATIONS:
        label = await lang.text(label_key, user_id)
        operations_plain.append(f"- {label}：{prefix}{COMMAND} {suffix}")
    text = "\n\n".join(
        [
            await lang.text("rules.title_plain", user_id),
            await lang.text("rules.body_plain", user_id, *args),
            await lang.text("rules.operations_plain", user_id) + "\n" + "\n".join(operations_plain),
        ],
    )
    try:
        await UniMessage(text).send(target=event, bot=bot)
    except Exception:
        logger.opt(exception=True).warning("21点：发送帮助文本失败")


async def send_auto_setting(bot: Bot, event: Event, user_id: str, enabled: bool, updated: bool) -> None:
    prefix = get_command_prefix()
    if updated:
        state_key = "auto.updated_on" if enabled else "auto.updated_off"
    else:
        state_key = "auto.current_on" if enabled else "auto.current_off"
    state = await lang.text(state_key, user_id)
    if isinstance(bot, QQBot):
        title_key = "auto.title_on_md" if enabled else "auto.title_off_md"
        lines = [
            await lang.text(title_key, user_id),
            await lang.text("auto.usage", user_id),
            await _cmd_input_line(
                f"{prefix}{COMMAND} auto on",
                await lang.text("ops.auto_on", user_id),
                user_id,
            ),
            await _cmd_input_line(
                f"{prefix}{COMMAND} auto off",
                await lang.text("ops.auto_off", user_id),
                user_id,
            ),
        ]
        message = UniMessage().style("\n\n".join(lines), "markdown")
        try:
            await message.send(target=event, bot=bot)
            return
        except Exception:
            logger.opt(exception=True).warning("21点：发送自动抽牌设置失败，回退纯文本")
    try:
        await UniMessage(f"{state}\n{await lang.text('auto.usage', user_id)}").send(target=event, bot=bot)
    except Exception:
        logger.opt(exception=True).warning("21点：发送自动抽牌设置失败")


async def _room_buttons(room: "BlackjackRoom", user_id: str) -> list[Button]:
    prefix = get_command_prefix()
    buttons: list[Button] = []
    if room.status == "ended":
        buttons.append(Button("enter", await lang.text("button.restart", user_id), text=f"{prefix}{COMMAND} restart"))
    elif room.status == "waiting":
        if not room.is_full:
            buttons.append(Button("enter", await lang.text("button.join", user_id), text=f"{prefix}{COMMAND} join"))
        buttons.append(Button("enter", await lang.text("button.start", user_id), text=f"{prefix}{COMMAND} start"))
        buttons.append(Button("enter", await lang.text("button.bot_add", user_id), text=f"{prefix}{COMMAND} bot add"))
        if room.bot_count > 0:
            buttons.append(
                Button("enter", await lang.text("button.bot_remove", user_id), text=f"{prefix}{COMMAND} bot remove"),
            )
    elif room.status == "playing":
        return await _turn_buttons(room)
    buttons.append(Button("enter", await lang.text("button.quit", user_id), text=f"{prefix}{COMMAND} quit"))
    return buttons


async def _room_cmd_lines(room: "BlackjackRoom", user_id: str) -> list[str]:
    prefix = get_command_prefix()
    entries = [
        (f"setting players {room.max_players}", await lang.text("room.cmd_players", user_id)),
        (f"setting cap {room.point_cap}", await lang.text("room.cmd_cap", user_id)),
        (f"setting hp {room.initial_hp}", await lang.text("room.cmd_hp", user_id)),
        ("auto on", await lang.text("room.cmd_auto_on", user_id)),
        ("auto off", await lang.text("room.cmd_auto_off", user_id)),
        ("bot add", await lang.text("room.cmd_bot_add", user_id)),
        ("bot remove", await lang.text("room.cmd_bot_remove", user_id)),
        ("setting roguelike on", await lang.text("room.cmd_roguelike_on", user_id)),
        ("setting roguelike off", await lang.text("room.cmd_roguelike_off", user_id)),
    ]
    return [await _cmd_input_line(f"{prefix}{COMMAND} {suffix}", label, user_id) for suffix, label in entries]


async def build_room_markdown(room: "BlackjackRoom", user_id: str, header: str = "") -> str:
    parts: list[str] = [await lang.text("room.title_md", user_id)]
    if header:
        parts.append(f"**{escape_markdown(header)}**")
    owner_nickname = next((p.nickname for p in room.players if p.user_id == room.owner), room.owner)
    parts.append(await lang.text("room.owner", user_id, escape_markdown(owner_nickname)))
    parts.append(await lang.text("room.count", user_id, len(room.players), room.max_players))
    player_lines = []
    for index, player in enumerate(room.players, start=1):
        marks = ""
        if player.user_id == room.owner:
            marks += await lang.text("room.owner_mark", user_id)
        if player.user_id == user_id:
            marks += await lang.text("room.self_mark", user_id)
        player_lines.append(await lang.text("room.player", user_id, index, escape_markdown(player.nickname), marks))
    if player_lines:
        parts.append("\n".join(player_lines))
    setting_lines = [
        await lang.text("room.settings_title_md", user_id),
        await lang.text("room.setting_players", user_id, room.max_players),
        await lang.text("room.setting_cap", user_id, room.point_cap),
        await lang.text("room.setting_hp", user_id, room.initial_hp),
        await lang.text(
            "room.setting_roguelike",
            user_id,
            await lang.text("room.roguelike_on" if room.roguelike_enabled else "room.roguelike_off", user_id),
        ),
    ]
    me = room.get_player(user_id)
    if me is not None:
        auto_text = await lang.text("room.auto_on" if me.auto_draw else "room.auto_off", user_id)
        setting_lines.append(await lang.text("room.setting_auto", user_id, auto_text))
    parts.append("\n".join(setting_lines))
    parts.append("\n".join(await _room_cmd_lines(room, user_id)))
    hint_key = "room.ended_hint" if room.status == "ended" else "room.waiting_hint"
    parts.append(await lang.text(hint_key, user_id))
    return "\n\n".join(part for part in parts if part)


async def build_room_plain(room: "BlackjackRoom", user_id: str, header: str = "") -> str:
    parts: list[str] = [await lang.text("room.title_plain", user_id)]
    if header:
        parts.append(header)
    owner_nickname = next((p.nickname for p in room.players if p.user_id == room.owner), room.owner)
    parts.append(await lang.text("room.owner", user_id, owner_nickname))
    parts.append(await lang.text("room.count", user_id, len(room.players), room.max_players))
    player_lines = []
    for index, player in enumerate(room.players, start=1):
        marks = ""
        if player.user_id == room.owner:
            marks += await lang.text("room.owner_mark", user_id)
        if player.user_id == user_id:
            marks += await lang.text("room.self_mark", user_id)
        player_lines.append(await lang.text("room.player", user_id, index, player.nickname, marks))
    if player_lines:
        parts.append("\n".join(player_lines))
    setting_lines = [
        await lang.text("room.settings_title_plain", user_id),
        await lang.text("room.setting_players", user_id, room.max_players),
        await lang.text("room.setting_cap", user_id, room.point_cap),
        await lang.text("room.setting_hp", user_id, room.initial_hp),
        await lang.text(
            "room.setting_roguelike",
            user_id,
            await lang.text("room.roguelike_on" if room.roguelike_enabled else "room.roguelike_off", user_id),
        ),
    ]
    me = room.get_player(user_id)
    if me is not None:
        auto_text = await lang.text("room.auto_on" if me.auto_draw else "room.auto_off", user_id)
        setting_lines.append(await lang.text("room.setting_auto", user_id, auto_text))
    parts.append("\n".join(setting_lines))
    parts.append(
        await lang.text(
            "room.setting_hint",
            user_id,
            config.blackjack_min_players,
            config.blackjack_max_players,
            config.blackjack_min_point_cap,
            config.blackjack_max_point_cap,
            config.blackjack_min_initial_hp,
            config.blackjack_max_initial_hp,
        ),
    )
    parts.append(await lang.text("auto.usage", user_id))
    hint_key = "room.ended_hint" if room.status == "ended" else "room.waiting_hint"
    parts.append(await lang.text(hint_key, user_id))
    return "\n".join(part for part in parts if part)


async def send_room_card(room: "BlackjackRoom", user_id: str, header: str = "") -> None:
    if isinstance(room.bot, QQBot):
        markdown = await build_room_markdown(room, user_id, header)
        message = UniMessage().style(markdown, "markdown")
        buttons = await _room_buttons(room, user_id)
        if buttons:
            message = message.keyboard(*buttons, row=3)
    else:
        message = UniMessage(await build_room_plain(room, user_id, header))
    await room.send(message)


async def _status_text(player: "Player", user_id: str, mode: str) -> str:
    if mode == "result":
        if player.busted:
            return await lang.text("panel.status_busted", user_id)
        return await lang.text("panel.status_drew", user_id)
    if player.busted:
        return await lang.text("panel.status_busted", user_id)
    if player.stood:
        return await lang.text("panel.status_stood", user_id)
    if player.decision == "draw":
        key = "panel.status_auto_draw" if player.auto_decided else "panel.status_chosen_draw"
        return await lang.text(key, user_id)
    if player.decision == "stand":
        return await lang.text("panel.status_chosen_stand", user_id)
    return await lang.text("panel.status_waiting", user_id)


async def _collect_lines(
    room: "BlackjackRoom",
    user_id: str,
    highlight: Optional[dict[str, Card]] = None,
    only: Optional[set[str]] = None,
    mode: str = "panel",
) -> list[tuple["Player", str, list[Card], Optional[Card], int, str, str]]:
    rows = []
    for player in room.players:
        if player.hp <= 0:
            continue
        if only is not None and player.user_id not in only:
            continue
        new_card = highlight.get(player.user_id) if highlight else None
        cards = list(player.hand)
        if new_card is not None and any(item is new_card for item in cards):
            cards = [new_card] + [item for item in cards if item is not new_card]
        cap = room.effective_cap(player)
        total = room.player_points(player)
        probability = (
            1.0
            if player.busted
            else bust_probability(
                player.hand,
                room.remaining_for(player),
                cap,
                room.effective_bonus(player),
            )
        )
        percent = await lang.text("value.percent", user_id, percent_value(probability))
        status = await _status_text(player, user_id, mode)
        cards_text = " ".join(card.label for card in cards)
        rows.append((player, status, cards, new_card, total, percent, cards_text))
    return rows


async def _render_players(room: "BlackjackRoom", user_id: str, rows: Sequence[tuple]) -> list[RenderPlayer]:
    rendered = []
    for player, status, cards, new_card, total, percent, _cards_text in rows:
        total_line = await lang.text("render.total", user_id, total, room.effective_cap(player))
        extra = room.effective_extra(player)
        if extra:
            total_line += await lang.text("render.extra", user_id, extra)
        rendered.append(
            RenderPlayer(
                nickname=player.nickname,
                hp=player.hp,
                status=status,
                cards=tuple(cards),
                new_card=new_card,
                total_line=total_line,
                bust_line=await lang.text("render.bust_rate", user_id, percent),
                busted=player.busted,
            ),
        )
    return rendered


async def _text_lines(room: "BlackjackRoom", user_id: str, rows: Sequence[tuple]) -> tuple[list[str], list[str]]:
    plain_lines: list[str] = []
    markdown_lines: list[str] = []
    for player, status, _cards, _new_card, total, percent, cards_text in rows:
        extra = room.effective_extra(player)
        extra_text = await lang.text("panel.extra_suffix", user_id, extra) if extra else ""
        plain_lines.append(
            await lang.text(
                "panel.hand_line_plain",
                user_id,
                player.nickname,
                player.hp,
                status,
                total,
                room.effective_cap(player),
                percent,
                cards_text,
                extra_text,
            ),
        )
        markdown_lines.append(
            await lang.text(
                "panel.hand_line_md",
                user_id,
                escape_markdown(player.nickname),
                player.hp,
                status,
                total,
                room.effective_cap(player),
                percent,
                escape_markdown(cards_text),
                extra_text,
            ),
        )
    return plain_lines, markdown_lines


async def _render_image(players: Sequence[RenderPlayer], title: str) -> Optional[bytes]:
    try:
        return await asyncio.to_thread(render_board, players, title)
    except Exception:
        logger.opt(exception=True).warning("21点：绘制牌桌图片失败，回退文本")
        return None


async def _markdown_image(room: "BlackjackRoom", image: bytes) -> Optional[str]:
    if not isinstance(room.bot, QQBot):
        return None
    try:
        return await create_image_markdown(image, room.bot)
    except Exception:
        logger.opt(exception=True).warning("21点：上传牌桌图片到 QQ 素材库失败，回退文本")
        return None


async def send_panel(room: "BlackjackRoom") -> None:
    user_id = room.owner
    rows = await _collect_lines(room, user_id)
    rendered = await _render_players(room, user_id, rows)
    title_image = await lang.text("render.title", user_id, room.round_no, room.turn_no)
    image = await _render_image(rendered, title_image)
    plain_lines, markdown_lines = await _text_lines(room, user_id, rows)
    title_md = await lang.text("panel.title_md", user_id, room.round_no, room.turn_no)
    title_plain = await lang.text("panel.title_plain", user_id, room.round_no, room.turn_no)
    if isinstance(room.bot, QQBot):
        image_markdown = await _markdown_image(room, image) if image is not None else None
        body = [title_md, image_markdown or "\n".join(markdown_lines)]
        message = UniMessage().style("\n\n".join(body), "markdown").keyboard(*await _turn_buttons(room), row=3)
        await room.send(message)
        return
    hint = await lang.text("panel.hint_plain", user_id)
    text = "\n".join([title_plain, *plain_lines, hint])
    message = UniMessage()
    if image is not None:
        message = message.image(raw=image, name="blackjack-hand.png")
    await room.send(message.text("\n" + text))


async def send_draw_result(room: "BlackjackRoom", drawn: Sequence[tuple["Player", Card]]) -> None:
    user_id = room.owner
    highlight = {player.user_id: card for player, card in drawn}
    only = set(highlight)
    rows = await _collect_lines(room, user_id, highlight=highlight, only=only, mode="result")
    rendered = await _render_players(room, user_id, rows)
    title_image = await lang.text("render.draw_title", user_id, room.round_no, room.turn_no)
    image = await _render_image(rendered, title_image)
    plain_lines, markdown_lines = await _text_lines(room, user_id, rows)
    busted = [player for player in room.players if player.hp > 0 and player.busted]
    markdown_title = await lang.text("panel.draw_title_md", user_id)
    plain_title = await lang.text("panel.draw_title_plain", user_id)
    subtitle_md = await lang.text("panel.title_md", user_id, room.round_no, room.turn_no)
    subtitle_plain = await lang.text("panel.title_plain", user_id, room.round_no, room.turn_no)
    if isinstance(room.bot, QQBot):
        image_markdown = await _markdown_image(room, image) if image is not None else None
        body = [markdown_title, subtitle_md, image_markdown or "\n".join(markdown_lines)]
        if busted:
            names = "、".join(escape_markdown(player.nickname) for player in busted)
            body.append(await lang.text("panel.draw_busted", user_id, names))
        await room.send(UniMessage().style("\n\n".join(body), "markdown"))
        return
    lines = [plain_title, subtitle_plain, *plain_lines]
    if busted:
        lines.append(await lang.text("panel.draw_busted", user_id, "、".join(player.nickname for player in busted)))
    message = UniMessage()
    if image is not None:
        message = message.image(raw=image, name="blackjack-draw.png")
    await room.send(message.text("\n" + "\n".join(lines)))


async def send_round_settlement(room: "BlackjackRoom", report: "RoundReport") -> None:
    user_id = room.owner
    is_qq = isinstance(room.bot, QQBot)
    lines = [await lang.text("settle.title_md" if is_qq else "settle.title_plain", user_id, report.round_no)]
    for entry in report.entries:
        result_text = await lang.text("settle.result_bust" if entry.busted else "settle.result_safe", user_id)
        reason_key = {
            "bust": "settle.reason_bust",
            "lowest": "settle.reason_lowest",
            "safe": "settle.reason_safe",
        }[entry.reason]
        reason_text = await lang.text(reason_key, user_id)
        eliminated = await lang.text("settle.eliminated_mark", user_id) if entry.eliminated else ""
        if is_qq:
            suffix = "_md"
            nickname = escape_markdown(entry.nickname)
        else:
            suffix = "_plain"
            nickname = entry.nickname
        cap = entry.cap or room.point_cap
        if room.roguelike_enabled:
            key = f"settle.line_rl{suffix}"
            lines.append(
                await lang.text(
                    key,
                    user_id,
                    nickname,
                    entry.points,
                    cap,
                    result_text,
                    entry.loss,
                    reason_text,
                    entry.hp_before,
                    entry.hp_after,
                    eliminated,
                    entry.extra_points,
                    entry.gold_gain,
                    entry.gold_after,
                ),
            )
        else:
            key = f"settle.line{suffix}"
            lines.append(
                await lang.text(
                    key,
                    user_id,
                    nickname,
                    entry.points,
                    cap,
                    result_text,
                    entry.loss,
                    reason_text,
                    entry.hp_before,
                    entry.hp_after,
                    eliminated,
                ),
            )
    if report.survivors >= 2 and room.roguelike_enabled:
        footer_key = "settle.next_round_shop_md" if is_qq else "settle.next_round_shop_plain"
    elif report.survivors >= 2:
        footer_key = "settle.next_round"
    else:
        footer_key = "settle.game_over"
    lines.append(await lang.text(footer_key, user_id))
    if is_qq:
        await room.send(UniMessage().style("\n".join(lines), "markdown"))
    else:
        await room.send(UniMessage("\n".join(lines)))


async def send_final_result(
    room: "BlackjackRoom",
    winner_ids: Sequence[str],
    rewards: dict[str, float],
    total_rounds: int,
) -> None:
    prefix = get_command_prefix()
    user_id = room.owner
    is_qq = isinstance(room.bot, QQBot)
    lines = [await lang.text("final.title_md" if is_qq else "final.title_plain", user_id)]
    lines.append(await lang.text("final.rounds", user_id, total_rounds))
    winners = [player.nickname for player in room.players if player.user_id in winner_ids]
    if winners:
        winner_names = "、".join(winners)
        if is_qq:
            winner_names = escape_markdown(winner_names)
        lines.append(await lang.text("final.winner", user_id, winner_names))
    else:
        lines.append(await lang.text("final.no_winner", user_id))
    for player in room.players:
        state_key = "final.status_alive" if player.hp > 0 else "final.status_out"
        state_text = await lang.text(state_key, user_id)
        if player.is_bot:
            key = "final.bot_line_md" if is_qq else "final.bot_line_plain"
            nickname = escape_markdown(player.nickname) if is_qq else player.nickname
            lines.append(await lang.text(key, user_id, nickname, player.hp, state_text))
        else:
            key = "final.player_line_md" if is_qq else "final.player_line_plain"
            nickname = escape_markdown(player.nickname) if is_qq else player.nickname
            reward = format_reward(rewards.get(player.user_id, 0.0))
            lines.append(await lang.text(key, user_id, nickname, player.hp, state_text, reward))
    if is_qq:
        message = (
            UniMessage()
            .style("\n".join(lines), "markdown")
            .keyboard(
                Button(
                    "enter",
                    await lang.text("button.restart", user_id),
                    text=f"{prefix}{COMMAND} restart",
                ),
                Button("enter", await lang.text("button.quit", user_id), text=f"{prefix}{COMMAND} quit"),
                row=2,
            )
        )
    else:
        lines.append(await lang.text("final.hint_plain", user_id))
        message = UniMessage("\n".join(lines))
    await room.send(message)


async def send_ack(room: "BlackjackRoom", player: "Player", decision: str, decided: int, total: int) -> None:
    user_id = player.user_id
    choice = await lang.text("ack.chosen_draw" if decision == "draw" else "ack.chosen_stand", user_id)
    if isinstance(room.bot, QQBot):
        if player.native_id:
            at = f'<qqbot-at-user id="{player.native_id}" />'
        else:
            at = escape_markdown(player.nickname)
        markdown = await lang.text(
            "ack.message_md",
            user_id,
            at=at,
            choice=choice,
            decided=decided,
            total=total,
        )
        await room.send(UniMessage().style(markdown, "markdown"))
        return
    plain = await lang.text(
        "ack.message_plain",
        user_id,
        who=player.nickname,
        choice=choice,
        decided=decided,
        total=total,
    )
    if player.native_id:
        message = UniMessage().at(player.native_id).text("\n" + plain)
    else:
        message = UniMessage(plain)
    await room.send(message)


async def send_deck(room: "BlackjackRoom", user_id: str) -> None:
    is_qq = isinstance(room.bot, QQBot)
    lines = [await lang.text("deck.title_md" if is_qq else "deck.title_plain", user_id)]
    deck = room.deck_for(room.get_player(user_id)) if room.get_player(user_id) is not None else room.deck
    remaining = deck.remaining
    lines.append(await lang.text("deck.remaining", user_id, remaining))
    if remaining == 0:
        lines.append(await lang.text("deck.empty", user_id))
    else:
        composition = deck.composition()
        for suit in SUITS:
            counts = composition[suit]
            if not counts:
                continue
            items = [await lang.text("deck.item", user_id, rank, counts[rank]) for rank in RANKS if rank in counts]
            lines.append(await lang.text("deck.suit_line", user_id, SUIT_SYMBOLS[suit], " ".join(items)))
    if is_qq:
        message = UniMessage().style("\n\n".join(lines), "markdown")
        if room.status == "playing":
            message = message.keyboard(*await _turn_buttons(room), row=3)
    else:
        message = UniMessage("\n".join(lines))
    await room.send(message)


# ---------- 巫术商店 / 附术·回溯 ----------

PENDING_PROMPT_KEYS = {
    "pack_card": "shop.pick_pack",
    "blessing_suit": "shop.pick_blessing_suit",
    "change_random_card": "shop.pick_change_card",
    "change_enchant_card": "shop.pick_change_card",
    "change_suit_card": "shop.pick_change_card",
    "change_effect_target": "shop.pick_change_effect",
    "change_enchant_target": "shop.pick_enchant",
    "change_suit_target": "shop.pick_suit",
}


async def _offer_name_desc(kind: str, target_id: str, user_id: str) -> tuple[str, str]:
    root = "blessing" if kind == "blessing" else "item"
    name = await lang.text(f"{root}.{target_id}.name", user_id)
    desc = await lang.text(f"{root}.{target_id}.desc", user_id)
    return name, desc


async def _option_label(option: roguelike.ChoiceOption, user_id: str) -> str:
    if option.kind == "card":
        return str(option.value.label)  # type: ignore[union-attr]
    if option.kind == "suit":
        return await lang.text(f"suit.{option.value}", user_id)
    if option.kind == "enchant":
        return await lang.text(f"enchant.{option.value}.name", user_id)
    return await lang.text(f"change.{option.value}", user_id)


async def _discount_text(discount: float, user_id: str) -> str:
    if discount <= 0:
        return ""
    return await lang.text("shop.discount", user_id, round(discount * 100))


def _active_shop(player: "Player") -> Optional[roguelike.ShopState]:
    return player.roguelike.shop


async def build_shop_markdown(room: "BlackjackRoom", player: "Player") -> str:
    shop = _active_shop(player)
    if shop is None:
        return ""
    user_id = player.user_id
    state = player.roguelike
    parts = [
        await lang.text("shop.title_md", user_id, escape_markdown(player.nickname)),
        await lang.text("shop.gold", user_id, state.gold),
        await lang.text(
            "shop.blessings",
            user_id,
            roguelike.regular_blessings(player),
            config.blackjack_roguelike_max_blessings,
            sum(1 for blessing_id in state.blessings if not roguelike.BLESSING_MAP[blessing_id].slot),
        ),
    ]
    if state.blessings:
        names = [await lang.text(f"blessing.{blessing_id}.name", user_id) for blessing_id in state.blessings]
        parts.append(await lang.text("shop.owned_blessings", user_id, "、".join(names)))
    offer_lines: list[str] = []
    for index, offer in enumerate(shop.offers, start=1):
        name, desc = await _offer_name_desc(offer.kind, offer.target_id, user_id)
        sold = await lang.text("shop.sold", user_id) if offer.sold else ""
        offer_lines.append(
            await lang.text(
                "shop.offer_md",
                user_id,
                index,
                escape_markdown(name),
                offer.price,
                await _discount_text(offer.discount, user_id),
                escape_markdown(desc),
                sold,
            )
        )
    parts.append("\n".join(offer_lines) if offer_lines else await lang.text("shop.no_offers", user_id))
    if shop.pending is not None:
        pending = shop.pending
        parts.append(await lang.text("shop.pending_title_md", user_id))
        prompt_key = PENDING_PROMPT_KEYS.get(pending.stage, "shop.pick_pack")
        parts.append(await lang.text(prompt_key, user_id))
        options = []
        for index, option in enumerate(pending.options, start=1):
            label = await _option_label(option, user_id)
            options.append(await lang.text("shop.option_md", user_id, index, escape_markdown(label)))
        parts.append("\n".join(options))
        parts.append(await lang.text("shop.pending_hint_md", user_id))
    elif shop.done:
        parts.append(await lang.text("shop.done_md", user_id))
    else:
        parts.append(await lang.text("shop.hint_md", user_id, config.blackjack_roguelike_refresh_cost))
    return "\n\n".join(parts)


async def build_shop_plain(room: "BlackjackRoom", player: "Player") -> str:
    shop = _active_shop(player)
    if shop is None:
        return ""
    user_id = player.user_id
    state = player.roguelike
    parts = [
        await lang.text("shop.title_plain", user_id, player.nickname),
        await lang.text("shop.gold", user_id, state.gold),
        await lang.text(
            "shop.blessings",
            user_id,
            roguelike.regular_blessings(player),
            config.blackjack_roguelike_max_blessings,
            sum(1 for blessing_id in state.blessings if not roguelike.BLESSING_MAP[blessing_id].slot),
        ),
    ]
    if state.blessings:
        names = [await lang.text(f"blessing.{blessing_id}.name", user_id) for blessing_id in state.blessings]
        parts.append(await lang.text("shop.owned_blessings", user_id, "、".join(names)))
    offer_lines: list[str] = []
    for index, offer in enumerate(shop.offers, start=1):
        name, desc = await _offer_name_desc(offer.kind, offer.target_id, user_id)
        sold = await lang.text("shop.sold", user_id) if offer.sold else ""
        offer_lines.append(
            await lang.text(
                "shop.offer_plain",
                user_id,
                index,
                name,
                offer.price,
                await _discount_text(offer.discount, user_id),
                desc,
                sold,
            )
        )
    parts.append("\n".join(offer_lines) if offer_lines else await lang.text("shop.no_offers", user_id))
    if shop.pending is not None:
        pending = shop.pending
        parts.append(await lang.text("shop.pending_title_plain", user_id))
        prompt_key = PENDING_PROMPT_KEYS.get(pending.stage, "shop.pick_pack")
        parts.append(await lang.text(prompt_key, user_id))
        options = []
        for index, option in enumerate(pending.options, start=1):
            label = await _option_label(option, user_id)
            options.append(await lang.text("shop.option_plain", user_id, index, label))
        parts.append("\n".join(options))
        parts.append(await lang.text("shop.pending_hint_plain", user_id))
    elif shop.done:
        parts.append(await lang.text("shop.done_plain", user_id))
    else:
        parts.append(await lang.text("shop.hint_plain", user_id, config.blackjack_roguelike_refresh_cost))
    return "\n".join(parts)


async def _shop_buttons(room: "BlackjackRoom", player: "Player") -> list[Button]:
    shop = _active_shop(player)
    if shop is None or shop.done:
        return []
    prefix = get_command_prefix()
    user_id = player.user_id
    buttons: list[Button] = []
    if shop.pending is not None:
        for index, option in enumerate(shop.pending.options, start=1):
            label = await _option_label(option, user_id)
            buttons.append(Button("enter", label, text=f"{prefix}{COMMAND} pick {index}"))
        buttons.append(Button("enter", await lang.text("button.skip", user_id), text=f"{prefix}{COMMAND} skip"))
        return buttons
    for index, offer in enumerate(shop.offers, start=1):
        if offer.sold:
            continue
        buttons.append(
            Button(
                "enter",
                await lang.text("button.buy_n", user_id, index),
                text=f"{prefix}{COMMAND} buy {index}",
            )
        )
    buttons.append(Button("enter", await lang.text("button.refresh", user_id), text=f"{prefix}{COMMAND} refresh"))
    buttons.append(Button("enter", await lang.text("button.done", user_id), text=f"{prefix}{COMMAND} done"))
    return buttons


async def send_shop(room: "BlackjackRoom", player: "Player") -> None:
    shop = _active_shop(player)
    if shop is None:
        return
    is_qq = isinstance(room.bot, QQBot)
    if is_qq:
        markdown = await build_shop_markdown(room, player)
        message = UniMessage().style(markdown, "markdown")
        buttons = await _shop_buttons(room, player)
        if buttons:
            message = message.keyboard(*buttons, row=4)
    else:
        message = UniMessage(await build_shop_plain(room, player))
    await room.send(message)


async def send_reversal_prompt(room: "BlackjackRoom", player: "Player", card: Card) -> None:
    user_id = player.user_id
    prefix = get_command_prefix()
    if isinstance(room.bot, QQBot):
        body = await lang.text("reversal.body_md", user_id, escape_markdown(card.label))
        text = await lang.text("reversal.title_md", user_id) + "\n\n" + body
        message = (
            UniMessage()
            .style(text, "markdown")
            .keyboard(
                Button("enter", await lang.text("button.discard", user_id), text=f"{prefix}{COMMAND} discard"),
                Button("enter", await lang.text("button.keep", user_id), text=f"{prefix}{COMMAND} keep"),
                row=2,
            )
        )
        await room.send(message)
        return
    text = await lang.text("reversal.body_plain", user_id, card.label)
    hint = await lang.text("reversal.hint_plain", user_id)
    await room.send(UniMessage(f"{text}\n{hint}"))


# ---------- 巫术商店总览（多玩家合并为一条消息） ----------

SHOP_OVERVIEW_MAX_CHARS = 3500


async def _overview_offer_line(
    offer: roguelike.ShopOffer,
    index: int,
    user_id: str,
    *,
    markdown: bool,
    include_desc: bool,
) -> str:
    name, desc = await _offer_name_desc(offer.kind, offer.target_id, user_id)
    sold = await lang.text("shop.sold", user_id) if offer.sold else ""
    discount = await _discount_text(offer.discount, user_id)
    if markdown:
        if include_desc:
            return await lang.text(
                "shop.offer_md",
                user_id,
                index,
                escape_markdown(name),
                offer.price,
                discount,
                escape_markdown(desc),
                sold,
            )
        return await lang.text(
            "shop.overview_offer_md", user_id, index, escape_markdown(name), offer.price, discount, sold
        )
    if include_desc:
        return await lang.text("shop.offer_plain", user_id, index, name, offer.price, discount, desc, sold)
    return await lang.text("shop.overview_offer_plain", user_id, index, name, offer.price, discount, sold)


async def _overview_player_lines(
    player: "Player",
    user_id: str,
    *,
    markdown: bool,
    include_desc: bool,
) -> list[str]:
    shop = player.roguelike.shop
    if shop is None:
        return []
    state = player.roguelike
    nickname = escape_markdown(player.nickname) if markdown else player.nickname
    lines = [
        await lang.text(
            "shop.overview_player_md" if markdown else "shop.overview_player_plain",
            user_id,
            nickname,
            state.gold,
            roguelike.regular_blessings(player),
            config.blackjack_roguelike_max_blessings,
            sum(1 for blessing_id in state.blessings if not roguelike.BLESSING_MAP[blessing_id].slot),
        )
    ]
    if state.blessings:
        names = [await lang.text(f"blessing.{blessing_id}.name", user_id) for blessing_id in state.blessings]
        lines.append(await lang.text("shop.owned_blessings", user_id, "、".join(names)))
    for index, offer in enumerate(shop.offers, start=1):
        lines.append(await _overview_offer_line(offer, index, user_id, markdown=markdown, include_desc=include_desc))
    if shop.done:
        lines.append(await lang.text("shop.done_md" if markdown else "shop.done_plain", user_id))
    return lines


async def _build_shop_overview(
    room: "BlackjackRoom",
    players: Sequence["Player"],
    *,
    markdown: bool,
    include_desc: bool,
) -> str:
    user_id = room.owner
    header = [
        await lang.text("shop.overview_title_md" if markdown else "shop.overview_title_plain", user_id),
        await lang.text(
            "shop.overview_note_md" if markdown else "shop.overview_note_plain",
            user_id,
            config.blackjack_roguelike_refresh_cost,
        ),
    ]
    sections: list[str] = []
    for player in players:
        lines = await _overview_player_lines(player, user_id, markdown=markdown, include_desc=include_desc)
        if lines:
            sections.append("\n".join(lines))
    separator = "\n\n" if markdown else "\n"
    return separator.join(["\n".join(header), *sections])


async def build_shop_overview_markdown(room: "BlackjackRoom", players: Sequence["Player"]) -> str:
    text = await _build_shop_overview(room, players, markdown=True, include_desc=True)
    if len(text) > SHOP_OVERVIEW_MAX_CHARS:
        text = await _build_shop_overview(room, players, markdown=True, include_desc=False)
    return text


async def build_shop_overview_plain(room: "BlackjackRoom", players: Sequence["Player"]) -> str:
    text = await _build_shop_overview(room, players, markdown=False, include_desc=True)
    if len(text) > SHOP_OVERVIEW_MAX_CHARS:
        text = await _build_shop_overview(room, players, markdown=False, include_desc=False)
    return text


async def _overview_buttons(room: "BlackjackRoom", players: Sequence["Player"]) -> list[Button]:
    user_id = room.owner
    prefix = get_command_prefix()
    max_offers = max(
        (len(player.roguelike.shop.offers) for player in players if player.roguelike.shop is not None),
        default=0,
    )
    buttons: list[Button] = []
    for index in range(1, max_offers + 1):
        buttons.append(
            Button(
                "enter",
                await lang.text("button.buy_n", user_id, index),
                text=f"{prefix}{COMMAND} buy {index}",
            )
        )
    buttons.append(Button("enter", await lang.text("button.refresh", user_id), text=f"{prefix}{COMMAND} refresh"))
    buttons.append(Button("enter", await lang.text("button.done", user_id), text=f"{prefix}{COMMAND} done"))
    return buttons


async def send_shop_overview(room: "BlackjackRoom", players: Sequence["Player"]) -> None:
    active = [player for player in players if player.roguelike.shop is not None]
    if not active:
        return
    if isinstance(room.bot, QQBot):
        text = await build_shop_overview_markdown(room, active)
        message = UniMessage().style(text, "markdown")
        buttons = await _overview_buttons(room, active)
        if buttons:
            message = message.keyboard(*buttons, row=4)
    else:
        message = UniMessage(await build_shop_overview_plain(room, active))
    await room.send(message)
