"""用 Pillow 把 21 点牌桌绘制成图片。

素材（四种花色、生命值图标、牌背）保存在 ``src/static/blackjack/``，字体复用
``src/static/SarasaGothicSC-Regular.ttf``。所有面向用户的文字由调用方通过
:class:`RenderPlayer` 预先生成并传入，渲染层本身不做本地化。
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional, Sequence

from PIL import Image, ImageDraw, ImageFont

from .cards import ENCHANTMENT_MARKS, Card

WIDTH = 920
PADDING = 24
HEADER_HEIGHT = 76
ROW_GAP = 14
ROW_PADDING = 18
CARD_WIDTH = 72
CARD_HEIGHT = 100
CARD_GAP = 8
CARD_LINE_GAP = 6

BG_COLOR = (15, 23, 42)
ROW_BG = (30, 41, 59)
ROW_BORDER = (51, 65, 85)
TEXT_COLOR = (248, 250, 252)
MUTED_COLOR = (148, 163, 184)
GOLD = (251, 191, 36)
RED = (248, 113, 113)
SAFE_GREEN = (134, 239, 172)
CARD_BG = (248, 250, 252)
CARD_BORDER = (203, 213, 225)
BLACK_SUIT = (17, 24, 39)
RED_SUIT = (220, 38, 38)

_STATIC_ROOTS = (
    Path(__file__).resolve().parents[2] / "static",
    Path("src/static"),
)


def _static_file(*parts: str) -> Optional[Path]:
    for root in _STATIC_ROOTS:
        path = root.joinpath(*parts)
        if path.is_file():
            return path
    return None


@lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = _static_file("SarasaGothicSC-Regular.ttf")
    if path is not None:
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            pass
    return ImageFont.load_default()


@lru_cache(maxsize=8)
def _suit_image(suit: str) -> Optional[Image.Image]:
    path = _static_file("blackjack", f"{suit}.png")
    if path is None:
        return None
    try:
        with Image.open(path) as image:
            return image.convert("RGBA")
    except OSError:
        return None


def _heart_image() -> Optional[Image.Image]:
    path = _static_file("blackjack", "heart_hp.png")
    if path is None:
        return None
    try:
        with Image.open(path) as image:
            return image.convert("RGBA")
    except OSError:
        return None


@dataclass(frozen=True)
class RenderPlayer:
    """牌桌图片里一名玩家的展示数据，文字均已本地化。"""

    nickname: str
    hp: int
    status: str
    cards: tuple[Card, ...]
    new_card: Optional[Card]
    total_line: str
    bust_line: str
    busted: bool = False


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0]


def _fit_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> str:
    if _text_width(draw, text, font) <= max_width:
        return text
    suffix = "…"
    while text and _text_width(draw, text + suffix, font) > max_width:
        text = text[:-1]
    return text + suffix


def _draw_suit_icon(image: Image.Image, suit: str, box: tuple[int, int, int, int]) -> None:
    x, y, width, height = box
    icon = _suit_image(suit)
    if icon is not None:
        resized = icon.resize((width, height), Image.Resampling.LANCZOS)
        image.alpha_composite(resized, (x, y))
        return
    draw = ImageDraw.Draw(image)
    color = RED_SUIT if suit in ("heart", "diamond") else BLACK_SUIT
    draw.text(
        (x + width // 2, y + height // 2),
        {"spade": "♠", "heart": "♥", "club": "♣", "diamond": "♦"}[suit],
        font=_font(min(width, height)),
        fill=color,
        anchor="mm",
    )


def _draw_card(
    image: Image.Image,
    card: Card,
    x: int,
    y: int,
    width: int,
    height: int,
    highlight: bool = False,
) -> None:
    draw = ImageDraw.Draw(image)
    radius = max(6, width // 9)
    if highlight:
        draw.rounded_rectangle((x - 4, y - 4, x + width + 4, y + height + 4), radius=radius + 3, fill=GOLD)
    else:
        draw.rounded_rectangle((x + 2, y + 3, x + width + 2, y + height + 3), radius=radius, fill=(15, 23, 42))
    border = GOLD if card.enchantment else CARD_BORDER
    border_width = 3 if card.enchantment else 1
    draw.rounded_rectangle(
        (x, y, x + width, y + height), radius=radius, fill=CARD_BG, outline=border, width=border_width
    )
    color = RED_SUIT if card.suit in ("heart", "diamond") else BLACK_SUIT
    rank_font = _font(max(15, width // 4))
    draw.text((x + 6, y + 4), card.rank, font=rank_font, fill=color)
    icon_size = max(24, int(width * 0.62))
    _draw_suit_icon(
        image,
        card.suit,
        (x + (width - icon_size) // 2, y + (height - icon_size) // 2 + 6, icon_size, icon_size),
    )
    if card.enchantment:
        mark_font = _font(max(12, width // 5))
        draw.rounded_rectangle(
            (x + width - 22, y + 4, x + width - 4, y + 24),
            radius=4,
            fill=GOLD,
        )
        draw.text(
            (x + width - 13, y + 14), ENCHANTMENT_MARKS[card.enchantment], font=mark_font, fill=BLACK_SUIT, anchor="mm"
        )
    if card.value_delta:
        delta_font = _font(max(11, width // 6))
        delta_text = f"{card.value_delta:+d}"
        draw.text(
            (x + width - 6, y + height - 6),
            delta_text,
            font=delta_font,
            fill=RED_SUIT if card.value_delta < 0 else (22, 163, 74),
            anchor="rd",
        )


def render_board(players: Sequence[RenderPlayer], title: str) -> bytes:
    """把牌桌（标题 + 若干玩家行）渲染成 PNG 字节。"""
    font_title = _font(30)
    font_name = _font(24)
    font_info = _font(21)
    font_small = _font(20)

    # 先按卡片行数算出每一行的高度，再确定画布高度
    inner_width = WIDTH - PADDING * 2 - ROW_PADDING * 2
    per_line = max(1, (inner_width + CARD_GAP) // (CARD_WIDTH + CARD_GAP))
    row_heights: list[int] = []
    for player in players:
        card_count = max(1, len(player.cards))
        lines = (card_count + per_line - 1) // per_line
        card_height = lines * CARD_HEIGHT + (lines - 1) * CARD_LINE_GAP
        row_heights.append(14 + 34 + 8 + card_height + 10 + 30 + 14)
    height = HEADER_HEIGHT + sum(row_heights) + max(0, len(players) - 1) * ROW_GAP + PADDING
    image = Image.new("RGBA", (WIDTH, height), BG_COLOR)
    draw = ImageDraw.Draw(image)
    draw.text((PADDING, 20), _fit_text(draw, title, font_title, WIDTH - PADDING * 2), font=font_title, fill=TEXT_COLOR)

    y = HEADER_HEIGHT
    for player, row_height in zip(players, row_heights):
        draw.rounded_rectangle(
            (PADDING, y, WIDTH - PADDING, y + row_height),
            radius=16,
            fill=ROW_BG,
            outline=ROW_BORDER,
            width=1,
        )
        left = PADDING + ROW_PADDING
        right = WIDTH - PADDING - ROW_PADDING
        top = y + 14
        # 第一行：昵称、生命值、状态
        nickname = _fit_text(draw, player.nickname, font_name, max(120, right - left - 250))
        draw.text((left, top), nickname, font=font_name, fill=TEXT_COLOR)
        cursor = left + _text_width(draw, nickname, font_name) + 14
        heart = _heart_image()
        if heart is not None:
            heart = heart.resize((26, 26), Image.Resampling.LANCZOS)
            image.alpha_composite(heart, (cursor, top + 2))
        else:
            draw.text((cursor, top), "♥", font=font_info, fill=RED)
        cursor += 28
        hp_text = str(player.hp)
        hp_color = RED if player.hp <= 1 else TEXT_COLOR
        draw.text((cursor, top + 1), hp_text, font=font_info, fill=hp_color)
        cursor += _text_width(draw, hp_text, font_info) + 12
        if player.status:
            draw.text(
                (cursor, top + 1),
                f"· {player.status}",
                font=font_info,
                fill=RED if player.busted else MUTED_COLOR,
            )

        # 手牌
        cards_y = top + 34 + 8
        cards = list(player.cards)
        if player.new_card is not None and player.new_card in cards:
            cards.remove(player.new_card)
            cards.insert(0, player.new_card)
        for index, card in enumerate(cards):
            line = index // per_line
            column = index % per_line
            x = left + column * (CARD_WIDTH + CARD_GAP)
            cy = cards_y + line * (CARD_HEIGHT + CARD_LINE_GAP)
            highlight = player.new_card is not None and index == 0 and card == player.new_card
            _draw_card(image, card, x, cy, CARD_WIDTH, CARD_HEIGHT, highlight=highlight)

        # 最后一行：总点数 / 点数上限、爆牌率
        lines = (max(1, len(cards)) + per_line - 1) // per_line
        bottom = cards_y + lines * CARD_HEIGHT + (lines - 1) * CARD_LINE_GAP + 10
        draw.text((left, bottom), player.total_line, font=font_small, fill=TEXT_COLOR)
        bust_width = _text_width(draw, player.bust_line, font_small)
        draw.text(
            (right - bust_width, bottom),
            player.bust_line,
            font=font_small,
            fill=RED if player.busted else SAFE_GREEN,
        )
        y += row_height + ROW_GAP

    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
