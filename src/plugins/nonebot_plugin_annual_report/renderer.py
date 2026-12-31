#  Moonlark - A new ChatBot
#  Copyright (C) 2026  Moonlark Development Team
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as published
#  by the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.
#
#  You should have received a copy of the GNU Affero General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.
# ##############################################################################

"""年度报告定制 HTML/SVG 渲染器（Playwright 截图 + WebP 编码 + LocalStore 缓存）。"""

from __future__ import annotations

import base64
import io
import math
import random
import re
from functools import lru_cache
from operator import itemgetter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import aiofiles
import nonebot_plugin_localstore as store
from jinja2 import Environment, FileSystemLoader
from nonebot import logger
from nonebot_plugin_htmlrender import html_to_pic
from nonebot_plugin_larkuser.utils.avatar import get_user_avatar
from PIL import Image

from .config import ANNUAL_REPORT_SCHEMA_VERSION, config

if TYPE_CHECKING:
    from datetime import datetime

    from .service import AnnualReportBundle

RenderMode = Literal["public", "private", "card"]

_SAFE_FILE_RE = re.compile(r"[^0-9A-Za-z_.-]+")
_ROMAN_MONTHS = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII")
_CN_SEAL_DIGITS = ("零", "壹", "贰", "叁", "肆", "伍", "陆", "柒", "捌", "玖")

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEMPLATE_DIR = _REPO_ROOT / "src" / "templates"
_STATIC_DIR = _REPO_ROOT / "src" / "static"
_ARTWORK_DIR = _STATIC_DIR / "annual_report"
_MOONLARK_AVATAR = _REPO_ROOT / "src" / "plugins" / "nonebot_plugin_chat" / "resource" / "Moonlark.png"

_jinja_env = Environment(
    loader=FileSystemLoader(_TEMPLATE_DIR),
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
    enable_async=True,
)


def _to_roman_year(year: int) -> str:
    """将年份转换为古典罗马数字（如 2026 -> MMXXVI），用于艺术刊头与版画编号。"""
    num = max(1, min(3999, int(year)))
    table = (
        (1000, "M"),
        (900, "CM"),
        (500, "D"),
        (400, "CD"),
        (100, "C"),
        (90, "XC"),
        (50, "L"),
        (40, "XL"),
        (10, "X"),
        (9, "IX"),
        (5, "V"),
        (4, "IV"),
        (1, "I"),
    )
    parts: list[str] = []
    for val, sym in table:
        while num >= val:
            parts.append(sym)
            num -= val
    return "".join(parts)


def _to_chinese_seal_year(year: int) -> str:
    """取年份后两位转为繁体大写数字（如 2026 -> 贰陆），用于朱砂印章。"""
    two = f"{int(year) % 100:02d}"
    return "".join(_CN_SEAL_DIGITS[int(ch)] for ch in two)


@lru_cache(maxsize=8)
def _load_static_data_uri(filename: str) -> str:
    path = _ARTWORK_DIR / filename
    if not path.is_file():
        return ""
    mime = "image/webp" if path.suffix.lower() == ".webp" else "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


@lru_cache(maxsize=1)
def _load_moonlark_avatar_uri() -> str:
    """加载 Moonlark 官方小头像并压缩为 160px WebP data URI，用作亲笔信 / 赠言落款签章（离线渲染）。"""
    path = _MOONLARK_AVATAR
    if not path.is_file():
        return ""
    try:
        with Image.open(path) as img:
            avatar = img.convert("RGBA")
            avatar.thumbnail((160, 160))
            buf = io.BytesIO()
            avatar.save(buf, format="WEBP", quality=90, method=4)
    except OSError:
        return ""
    return f"data:image/webp;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"


def _font_file_uri() -> str:
    font_path = _STATIC_DIR / "SarasaGothicSC-Regular.ttf"
    return font_path.resolve().as_uri() if font_path.is_file() else ""


def _convert_to_webp(png_bytes: bytes, quality: int) -> bytes:
    with Image.open(io.BytesIO(png_bytes)) as img:
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=quality, method=4)
        return buf.getvalue()


def _smooth_path(pts: list[tuple[float, float]], *, y_min: float | None = None, y_max: float | None = None) -> str:
    """Catmull-Rom → 三次贝塞尔，生成手绘感的有机平滑曲线路径。"""
    if not pts:
        return ""
    d_parts = [f"M {pts[0][0]},{pts[0][1]}"]
    n = len(pts)

    def _clamp(v: float) -> float:
        if y_min is not None:
            v = max(y_min, v)
        if y_max is not None:
            v = min(y_max, v)
        return round(v, 1)

    for i in range(n - 1):
        p0 = pts[max(0, i - 1)]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[min(n - 1, i + 2)]
        cp1x = round(p1[0] + (p2[0] - p0[0]) / 6.0, 1)
        cp1y = _clamp(p1[1] + (p2[1] - p0[1]) / 6.0)
        cp2x = round(p2[0] - (p3[0] - p1[0]) / 6.0, 1)
        cp2y = _clamp(p2[1] - (p3[1] - p1[1]) / 6.0)
        d_parts.append(f"C {cp1x},{cp1y} {cp2x},{cp2y} {p2[0]},{p2[1]}")
    return " ".join(d_parts)


def _build_starfield(seed: str, count: int, width: int, height: int, *, max_r: float = 1.6) -> list[dict[str, Any]]:
    """按用户与年份生成确定性的星尘粒子（同一用户每次渲染星空一致）。"""
    rng = random.Random(f"moonlark-stars-{seed}")  # nosec B311
    stars: list[dict[str, Any]] = []
    for idx in range(count):
        r = round(0.35 + rng.random() ** 2.4 * max_r, 2)
        stars.append(
            {
                "x": round(rng.random() * width, 1),
                "y": round(rng.random() * height, 1),
                "r": r,
                "o": round(0.22 + rng.random() * 0.68, 2),
                "sparkle": idx % 17 == 0 and r > 0.7,
            },
        )
    return stars


def _build_bokeh(seed: str, count: int, width: int, height: int) -> list[dict[str, Any]]:
    """柔焦光斑（散景），营造镜头前景深与空气感。"""
    rng = random.Random(f"moonlark-bokeh-{seed}")  # nosec B311
    return [
        {
            "x": round(rng.random() * width, 1),
            "y": round(rng.random() * height, 1),
            "r": round(6 + rng.random() * 26, 1),
            "o": round(0.04 + rng.random() * 0.1, 3),
        }
        for _ in range(count)
    ]


def _build_moon_sky(monthly_activity: list[int], peak_month: int) -> dict[str, Any]:
    """十二轮月亮沿全年活跃度“攀升”的星轨（越活跃的月份挂得越高、越圆、越大）。"""
    width = 760
    height = 300
    max_val = max(monthly_activity) if monthly_activity else 0
    moons: list[dict[str, Any]] = []
    pts: list[tuple[float, float]] = []
    for idx in range(12):
        val = int(monthly_activity[idx]) if idx < len(monthly_activity) else 0
        ratio = (val / max_val) if max_val > 0 else 0.0
        if val <= 0:
            phase = 0
        elif ratio < 0.25:
            phase = 1
        elif ratio < 0.55:
            phase = 2
        elif ratio < 0.85:
            phase = 3
        else:
            phase = 4
        is_peak = idx + 1 == peak_month and max_val > 0
        cx = round(46 + idx * (668 / 11.0), 1)
        wobble = math.sin(idx * 1.35 + 0.6) * 9.0
        cy = round((238 - ratio * 168 + wobble) if val > 0 else 246 + wobble * 0.4, 1)
        r = round(6.5 + ratio * 14.5 + (3.5 if is_peak else 0.0), 1) if val > 0 else 5.5
        pts.append((cx, cy))
        moons.append(
            {
                "month": idx + 1,
                "roman": _ROMAN_MONTHS[idx],
                "value": val,
                "phase": phase,
                "is_peak": is_peak,
                "cx": cx,
                "cy": cy,
                "r": r,
                "label_y": round(cy + r + 17, 1),
                "opacity": round(0.35 + 0.65 * ratio, 2) if val > 0 else 0.3,
            },
        )
    return {
        "width": width,
        "height": height,
        "moons": moons,
        "trail": _smooth_path(pts),
        "has_data": max_val > 0,
    }


def _build_hourly_bars(hourly_counts: list[int], peak_hour: int) -> list[dict[str, Any]]:
    max_val = max(hourly_counts) if hourly_counts else 0
    bars: list[dict[str, Any]] = []
    for hour in range(24):
        val = int(hourly_counts[hour]) if hour < len(hourly_counts) else 0
        height_pct = max(8, round(val / max_val * 100)) if max_val > 0 and val > 0 else 6
        bars.append(
            {
                "hour": hour,
                "label": f"{hour:02d}" if hour % 4 == 0 else "",
                "value": val,
                "height_pct": height_pct,
                "is_peak": (hour == peak_hour and max_val > 0),
                "is_night": hour < 5 or hour >= 23,
            },
        )
    return bars


def _build_polar_clock(hourly_counts: list[int], peak_hour: int) -> dict[str, Any]:
    """24 小时“夜之花”星盘：每个小时是一片花瓣，花瓣越长代表那个时刻越常相遇（子·00 在正上方）。"""
    size = 400
    cx = size / 2.0
    cy = size / 2.0
    r_inner = 44.0
    r_max = 150.0
    r_ring = 162.0
    max_val = max(hourly_counts) if hourly_counts else 0

    petals: list[dict[str, Any]] = []
    ticks: list[dict[str, Any]] = []
    peak_pt = {"x": cx, "y": cy - r_inner, "hour_label": f"{peak_hour:02d}:00"}

    for hour in range(24):
        val = int(hourly_counts[hour]) if hour < len(hourly_counts) else 0
        ratio = (val / max_val) if max_val > 0 else 0.0
        angle = (hour / 24.0) * 2.0 * math.pi - math.pi / 2.0
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)
        is_cardinal = hour % 6 == 0
        tick_outer = r_ring + (9.0 if is_cardinal else 4.0)
        ticks.append(
            {
                "x1": round(cx + r_ring * cos_a, 1),
                "y1": round(cy + r_ring * sin_a, 1),
                "x2": round(cx + tick_outer * cos_a, 1),
                "y2": round(cy + tick_outer * sin_a, 1),
                "is_cardinal": is_cardinal,
            },
        )
        if val <= 0:
            continue
        r_val = r_inner + (r_max - r_inner) * (0.16 + 0.84 * ratio)
        half_w = 3.2 + 7.5 * ratio
        mid_r = r_inner + (r_val - r_inner) * 0.52
        px = -sin_a
        py = cos_a
        x0 = round(cx + (r_inner + 2) * cos_a, 1)
        y0 = round(cy + (r_inner + 2) * sin_a, 1)
        x1 = round(cx + r_val * cos_a, 1)
        y1 = round(cy + r_val * sin_a, 1)
        c1x = round(cx + mid_r * cos_a + px * half_w * 1.9, 1)
        c1y = round(cy + mid_r * sin_a + py * half_w * 1.9, 1)
        c2x = round(cx + mid_r * cos_a - px * half_w * 1.9, 1)
        c2y = round(cy + mid_r * sin_a - py * half_w * 1.9, 1)
        is_peak = hour == peak_hour and max_val > 0
        if is_peak:
            peak_pt = {"x": x1, "y": y1, "hour_label": f"{hour:02d}:00"}
        petals.append(
            {
                "hour": hour,
                "d": f"M {x0},{y0} Q {c1x},{c1y} {x1},{y1} Q {c2x},{c2y} {x0},{y0} Z",
                "tip_x": x1,
                "tip_y": y1,
                "ratio": round(ratio, 3),
                "is_peak": is_peak,
                "is_night": hour < 5 or hour >= 22,
            },
        )

    start_ang = (22 / 24.0) * 2.0 * math.pi - math.pi / 2.0
    end_ang = (5 / 24.0) * 2.0 * math.pi - math.pi / 2.0
    r_arc = r_ring + 22
    nx1 = round(cx + r_arc * math.cos(start_ang), 1)
    ny1 = round(cy + r_arc * math.sin(start_ang), 1)
    nx2 = round(cx + r_arc * math.cos(end_ang), 1)
    ny2 = round(cy + r_arc * math.sin(end_ang), 1)
    night_arc = f"M {nx1},{ny1} A {r_arc},{r_arc} 0 0,1 {nx2},{ny2}"
    sx1 = round(cx + r_ring * math.cos(start_ang), 1)
    sy1 = round(cy + r_ring * math.sin(start_ang), 1)
    sx2 = round(cx + r_ring * math.cos(end_ang), 1)
    sy2 = round(cy + r_ring * math.sin(end_ang), 1)
    night_sector = f"M {cx},{cy} L {sx1},{sy1} A {r_ring},{r_ring} 0 0,1 {sx2},{sy2} Z"

    return {
        "size": size,
        "cx": cx,
        "cy": cy,
        "r_inner": r_inner,
        "r_mid": round((r_inner + r_max) / 2.0, 1),
        "r_max": r_max,
        "r_ring": r_ring,
        "r_arc": r_arc,
        "petals": petals,
        "ticks": ticks,
        "night_arc": night_arc,
        "night_sector": night_sector,
        "peak_pt": peak_pt,
        "has_data": max_val > 0,
    }


def _build_bond_constellation(
    fav_stages: list[dict[str, str]],
    active_stage_idx: int,
) -> dict[str, Any]:
    """五阶好感度星座：从左下的“素昧平生”一路攀向右上的月亮，不规则星位像真正的星座连线。"""
    coords = ((34.0, 176.0), (176.0, 140.0), (318.0, 156.0), (468.0, 96.0), (626.0, 50.0))
    label_dy = (30.0, -20.0, 31.0, -21.0, 34.0)
    nodes: list[dict[str, Any]] = []
    for idx, stage in enumerate(fav_stages):
        x, y = coords[idx]
        state = "current" if idx == active_stage_idx else ("passed" if idx < active_stage_idx else "future")
        nodes.append(
            {
                "x": x,
                "y": y,
                "name": stage["name"],
                "state": state,
                "label_y": round(y + label_dy[idx], 1),
            },
        )

    segments: list[dict[str, Any]] = []
    for idx in range(len(nodes) - 1):
        a = nodes[idx]
        b = nodes[idx + 1]
        segments.append(
            {
                "x1": a["x"],
                "y1": a["y"],
                "x2": b["x"],
                "y2": b["y"],
                "lit": idx < active_stage_idx,
            },
        )
    return {"nodes": nodes, "segments": segments, "width": 720, "height": 214}


def _build_luck_sparkline(values: list[int]) -> dict[str, Any] | None:
    """人品曲线 → 水墨远山：前山是真实数据，后山为平滑后的抬升山影，营造层峦叠嶂的纵深。

    记录少于 5 天时山势无法成形，直接返回 None 交由文字叙事承担。
    """
    if len(values) < 5:
        return None
    width = 760
    height = 256
    pad_x = 34
    pad_top = 46
    baseline_y = height - 8
    inner_w = width - pad_x * 2
    inner_h = baseline_y - pad_top - 34

    pts: list[tuple[float, float, int]] = []
    n = len(values)
    for i, val in enumerate(values):
        clamped = max(0, min(100, int(val)))
        x = pad_x + (inner_w * i / max(1, n - 1))
        y = pad_top + inner_h * (1.0 - clamped / 100.0) + 20
        pts.append((round(x, 1), round(y, 1), clamped))

    # 首尾各延伸一个出血锚点，让山脉自然地从画布边缘生长出来
    xy = [(0.0, round((pts[0][1] + baseline_y) / 2.0, 1))]
    xy += [(x, y) for x, y, _ in pts]
    xy.append((float(width), round((pts[-1][1] + baseline_y) / 2.0, 1)))
    line_path = _smooth_path(xy, y_min=pad_top - 6, y_max=baseline_y)
    area_path = f"{line_path} L {width},{baseline_y} L 0,{baseline_y} Z"

    back_pts: list[tuple[float, float]] = [(0.0, round(pad_top + inner_h * 0.45, 1))]
    for i in range(n):
        window = [pts[j][2] for j in range(max(0, i - 2), min(n, i + 3))]
        avg = sum(window) / len(window)
        y = pad_top + inner_h * (1.0 - avg / 100.0) - 18 + math.sin(i * 0.9) * 10
        back_pts.append((pts[i][0], round(max(pad_top - 30, y), 1)))
    back_pts.append((float(width), round(pad_top + inner_h * 0.5, 1)))
    back_line = _smooth_path(back_pts)
    back_area = f"{back_line} L {width},{baseline_y} L 0,{baseline_y} Z"

    max_pt = max(pts, key=itemgetter(2))
    min_pt = min(pts, key=itemgetter(2))
    return {
        "width": width,
        "height": height,
        "pad_x": pad_x,
        "pad_y": pad_top,
        "baseline_y": baseline_y,
        "mid_y": round(pad_top + inner_h / 2.0 + 20, 1),
        "line_path": line_path,
        "area_path": area_path,
        "back_line": back_line,
        "back_area": back_area,
        "max_pt": {"x": max_pt[0], "y": max_pt[1], "v": max_pt[2], "anchor": _anchor_for(max_pt[0], width)},
        "min_pt": {"x": min_pt[0], "y": min_pt[1], "v": min_pt[2], "anchor": _anchor_for(min_pt[0], width)},
    }


def _anchor_for(x: float, width: float) -> str:
    if x < width * 0.18:
        return "start"
    if x > width * 0.82:
        return "end"
    return "middle"


def _build_fireworks(top_commands: list[dict[str, Any]], seed: str) -> dict[str, Any] | None:
    """群聊烟火：每个常用指令绽放成一朵烟花，花火半径正比于调用次数的平方根。"""
    items = [c for c in top_commands[:4] if int(c.get("count", 0)) > 0]
    if not items:
        return None
    width = 760
    height = 372
    slots = ((214.0, 150.0), (508.0, 128.0), (664.0, 268.0), (372.0, 286.0))
    palette = ("seal", "paper_accent", "#3C5A80", "#6B5A8E")
    rng = random.Random(f"moonlark-fireworks-{seed}")  # nosec B311
    max_cnt = max(int(c["count"]) for c in items)
    bursts: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        cnt = int(item["count"])
        ratio = math.sqrt(cnt / max_cnt) if max_cnt > 0 else 0.0
        cx, cy = slots[idx]
        r = 40.0 + 66.0 * ratio
        core = max(25.0, r * 0.3)
        n_rays = 18 + int(ratio * 12)
        rays: list[dict[str, float]] = []
        for j in range(n_rays):
            ang = 2.0 * math.pi * j / n_rays + rng.uniform(-0.06, 0.06)
            r_out = r * rng.uniform(0.78, 1.0)
            r_in = core + 6 + rng.uniform(0, r * 0.12)
            rays.append(
                {
                    "x1": round(cx + r_in * math.cos(ang), 1),
                    "y1": round(cy + r_in * math.sin(ang), 1),
                    "x2": round(cx + r_out * math.cos(ang), 1),
                    "y2": round(cy + r_out * math.sin(ang), 1),
                    "dot_r": round(1.2 + rng.random() * 1.6, 2),
                },
            )
        sparks = []
        for j in range(n_rays // 2):
            ang = 2.0 * math.pi * (j + 0.5) / (n_rays // 2) + rng.uniform(-0.1, 0.1)
            rr = r * rng.uniform(1.04, 1.2)
            sparks.append(
                {
                    "x": round(cx + rr * math.cos(ang), 1),
                    "y": round(cy + rr * math.sin(ang), 1),
                    "r": round(0.7 + rng.random() * 0.9, 2),
                },
            )
        launch_x = round(cx + rng.uniform(-60, 60), 1)
        trail = (
            f"M {launch_x},{height} Q {round((launch_x + cx) / 2 + rng.uniform(-30, 30), 1)},"
            f"{round((height + cy) / 2, 1)} {cx},{round(cy + r * 0.92, 1)}"
        )
        bursts.append(
            {
                "name": item["name"],
                "count": cnt,
                "cx": cx,
                "cy": cy,
                "r": round(r, 1),
                "core": round(core, 1),
                "rays": rays,
                "sparks": sparks,
                "trail": trail,
                "color_key": palette[idx % len(palette)],
                "font_size": round(13 + 7 * ratio, 1),
            },
        )
    return {"width": width, "height": height, "bursts": bursts}


def _build_topic_cloud(topics: list[str]) -> list[dict[str, Any]]:
    """把年度话题排成手工拼贴的散落词签（字号、倾角、墨色错落）。"""
    sizes = (34, 21, 27, 18, 24, 19, 29, 17, 22, 20)
    tilts = (-3.0, 2.0, -1.0, 3.5, -2.5, 1.5, -4.0, 2.5, -1.5, 3.0)
    tones = ("ink", "accent", "ink", "seal", "blue", "ink", "accent", "ink", "seal", "blue")
    return [
        {"text": t, "size": sizes[i % 10], "tilt": tilts[i % 10], "tone": tones[i % 10], "lift": (i * 7) % 13 - 6}
        for i, t in enumerate(topics[:10])
    ]


def _build_community_cards(public_data: dict[str, Any]) -> list[dict[str, str]]:
    """从群聊生态中挑出非空亮点卡片（绝不展示尴尬的 0 值）。"""
    comm = public_data.get("community", {})
    cards: list[dict[str, str]] = []

    cb_msgs = int(comm.get("chatterbox_messages", 0))
    if cb_msgs > 0:
        peak = comm.get("chatterbox_peak_day")
        sub = f"活跃 {comm.get('chatterbox_active_days', 0)} 天"
        if peak:
            sub += f" · 单日最高 {peak['count']} 条（{peak['date']}）"
        cards.append({"tag": "群聊话痨", "value": f"{cb_msgs:,} 条", "desc": sub})

    egg_out = int(comm.get("egg_thrown", 0))
    egg_in = int(comm.get("egg_received", 0))
    if egg_out + egg_in > 0:
        target = comm.get("egg_top_target")
        attacker = comm.get("egg_top_attacker")
        parts: list[str] = []
        if target:
            parts.append(f"最爱砸 {target['name']}（{target['count']} 颗）")
        if attacker:
            parts.append(f"被 {attacker['name']} 砸最多（{attacker['count']} 颗）")
        cards.append(
            {
                "tag": "鸡蛋江湖",
                "value": f"砸 {egg_out} / 挨 {egg_in}",
                "desc": " · ".join(parts) or "蛋飞蛋打，群聊名场面！",
            },
        )

    wife_cnt = int(comm.get("wife_count", 0))
    if wife_cnt > 0:
        top_w = comm.get("top_wife")
        desc = f"最有缘的是 {top_w['name']}（抽中 {top_w['count']} 次）" if top_w else "每日群老婆缘分记录"
        cards.append({"tag": "今日群老婆", "value": f"{wife_cnt} 次", "desc": desc})

    wakeup_days = int(comm.get("wakeup_days", 0))
    if wakeup_days > 0:
        earliest = comm.get("wakeup_earliest")
        avg = comm.get("wakeup_avg")
        parts = []
        if avg:
            parts.append(f"均起 {avg}")
        if earliest:
            parts.append(f"最早 {earliest['time']}（{earliest['date']}）")
        cards.append({"tag": "早起打卡", "value": f"{wakeup_days} 天", "desc": " · ".join(parts)})

    cave_posts = int(comm.get("cave_posts", 0))
    cave_comments = int(comm.get("cave_comments", 0))
    if cave_posts + cave_comments > 0:
        cards.append(
            {
                "tag": "回声洞印记",
                "value": f"投稿 {cave_posts} / 评 {cave_comments}",
                "desc": "把有趣的瞬间留给了全服伙伴",
            },
        )

    mvp_cnt = int(comm.get("mvp_count", 0))
    if mvp_cnt > 0:
        cards.append({"tag": "群聊 MVP", "value": f"{mvp_cnt} 次", "desc": "多次入选每日群聊总结焦点人物"})

    return cards[:4]


def _build_card_kpis(bundle: AnnualReportBundle) -> list[dict[str, str]]:
    """为 9:16 荣誉名片挑选最具代表性的 4 枚公开指标胶囊（零隐私泄露）。"""
    pub = bundle.payload.get("public", {})
    bond = pub.get("bond", {})
    chat = pub.get("chat", {})
    cmd = pub.get("commands", {})
    comm = pub.get("community", {})
    luck = pub.get("luck", {})
    eco = pub.get("economy", {})

    kpis: list[dict[str, str]] = [
        {
            "label": "相识陪伴",
            "value": f"{bond.get('days_known', 1)} 天",
            "num": f"{bond.get('days_known', 1)}",
            "unit": "天",
            "sub": f"始于 {bond.get('register_date', '')}",
        },
        {
            "label": f"羁绊 · {bond.get('fav_level_name', '素昧平生')}",
            "value": f"{bond.get('fav_display', 0)} 点",
            "num": f"{bond.get('fav_display', 0)}",
            "unit": "点",
            "sub": f"超越全服 {bond.get('fav_percentile', 0)}% 伙伴",
        },
    ]

    if int(chat.get("daily_stat_msg_count", 0)) > 0:
        kpis.append(
            {
                "label": "Chat 畅聊",
                "value": f"{chat['daily_stat_msg_count']:,} 条",
                "num": f"{chat['daily_stat_msg_count']:,}",
                "unit": "条",
                "sub": f"主动私聊 {chat.get('proactive_count', 0)} 次 · rua {chat.get('rua_count', 0)} 次",
            },
        )
    elif int(chat.get("rua_count", 0)) > 0 or int(chat.get("proactive_count", 0)) > 0:
        kpis.append(
            {
                "label": "猫娘亲密互动",
                "value": f"rua {chat.get('rua_count', 0)} 次",
                "num": f"{chat.get('rua_count', 0)}",
                "unit": "次 rua",
                "sub": f"最爱「{chat.get('rua_action_name', '戳一戳')}」· 主动找你 {chat.get('proactive_count', 0)} 次",
            },
        )
    elif int(comm.get("chatterbox_messages", 0)) > 0:
        kpis.append(
            {
                "label": "群聊发言",
                "value": f"{comm['chatterbox_messages']:,} 条",
                "num": f"{comm['chatterbox_messages']:,}",
                "unit": "条",
                "sub": f"活跃 {comm.get('chatterbox_active_days', 0)} 天",
            },
        )
    else:
        kpis.append(
            {
                "label": "累计签到",
                "value": f"{eco.get('total_sign_count', 0)} 天",
                "num": f"{eco.get('total_sign_count', 0)}",
                "unit": "天",
                "sub": f"当前 Lv.{bond.get('level', 0)}",
            },
        )

    if int(cmd.get("total_calls", 0)) > 0:
        top_cmd = cmd.get("top_commands", [])
        top_hint = f"最爱 /{top_cmd[0]['name']}" if top_cmd else f"解锁 {cmd.get('unique_commands', 0)} 种玩法"
        kpis.append(
            {
                "label": "唤起 Moonlark",
                "value": f"{cmd['total_calls']:,} 次",
                "num": f"{cmd['total_calls']:,}",
                "unit": "次",
                "sub": f"探索 {cmd.get('unique_commands', 0)} 项功能 · {top_hint}",
            },
        )
    elif int(luck.get("days_recorded", 0)) > 0:
        kpis.append(
            {
                "label": "年度平均人品",
                "value": f"{luck.get('average', 0)}",
                "num": f"{luck.get('average', 0)}",
                "unit": "分",
                "sub": f"测了 {luck['days_recorded']} 天 · 满值 {luck.get('perfect_count', 0)} 次",
            },
        )
    else:
        kpis.append(
            {
                "label": "成长档案",
                "value": f"Lv.{bond.get('level', 0)}",
                "num": f"{bond.get('level', 0)}",
                "unit": "级",
                "sub": f"{bond.get('vimcoin', 0)} vi · {eco.get('achievement_count', 0)} 枚成就",
            },
        )

    return kpis[:4]


def build_template_context(
    bundle: AnnualReportBundle,
    mode: RenderMode,
    avatar_b64: str | None = None,
) -> dict[str, Any]:
    """构建严格按 ``mode`` 隔离隐私数据的 Jinja2 渲染上下文。"""
    is_private = mode == "private"
    payload = bundle.payload
    meta = payload.get("meta", {})
    pub = payload.get("public", {})
    priv = payload.get("private", {}) if is_private else {}
    persona = payload.get("persona", {})
    theme = persona.get("theme", {})

    hero_key = persona.get("illustration", "hero")
    hero_art = _load_static_data_uri("postcard.webp" if hero_key == "postcard" else "hero.webp")
    letter_art = _load_static_data_uri("letter.webp")
    postcard_art = _load_static_data_uri("postcard.webp")

    timeline = pub.get("timeline", {})
    clock = pub.get("clock", {})
    luck = pub.get("luck", {})
    bond = pub.get("bond", {})
    star_seed = f"{bundle.user_id}-{bundle.year}"

    fav_stages = [
        {"key": "stranger", "name": "素昧平生"},
        {"key": "acquaintance", "name": "点头之交"},
        {"key": "familiar", "name": "知心相伴"},
        {"key": "close_friend", "name": "挚友"},
        {"key": "cyber_partner", "name": "灵魂耦合"},
    ]
    current_fav_key = bond.get("fav_level_key", "stranger")
    active_stage_idx = next((i for i, s in enumerate(fav_stages) if s["key"] == current_fav_key), 0)

    # 严格隐私隔离：public / card 模式仅暴露公开版 public_quote，绝不传入 private_letter 或 private 记忆
    letter_ctx: dict[str, Any] | None = None
    if bundle.letter is not None:
        if is_private:
            letter_ctx = {
                "text": bundle.letter.get("private_letter", ""),
                "new_year_wish": bundle.letter.get("new_year_wish", ""),
                "is_full": True,
            }
        else:
            # 公开版只展示纯公开事实生成的 public_quote；new_year_wish 可能含私聊细节，只在私密版展示
            letter_ctx = {
                "text": bundle.letter.get("public_quote", ""),
                "is_full": False,
            }

    return {
        "year": bundle.year,
        "next_year": bundle.year + 1,
        "year_roman": _to_roman_year(bundle.year),
        "year_seal": _to_chinese_seal_year(bundle.year),
        "mode": mode,
        "is_private": is_private,
        "data_tier": bundle.data_tier,
        "font_uri": _font_file_uri(),
        "avatar_uri": f"data:image/png;base64,{avatar_b64}" if avatar_b64 else "",
        "hero_art": hero_art,
        "letter_art": letter_art,
        "postcard_art": postcard_art,
        "moonlark_avatar": _load_moonlark_avatar_uri(),
        "meta": meta,
        "public": pub,
        "private": priv,
        "bond": bond,
        "chat": pub.get("chat", {}),
        "commands": pub.get("commands", {}),
        "community_cards": _build_community_cards(pub),
        "luck": luck,
        "luck_sparkline": _build_luck_sparkline(luck.get("sparkline", [])),
        "economy": pub.get("economy", {}),
        "global_stats": pub.get("global", {}),
        "yoy": pub.get("yoy"),
        "persona": persona,
        "theme": theme,
        "keyword": bundle.keyword,
        "letter": letter_ctx,
        "letter_eligible": bool(meta.get("letter_eligible", False)),
        "moon_sky": _build_moon_sky(
            timeline.get("monthly_activity", []),
            int(timeline.get("peak_month", 1)),
        ),
        "active_months": int(timeline.get("active_months", 0)),
        "peak_month": int(timeline.get("peak_month", 1)),
        "hourly_bars": _build_hourly_bars(
            clock.get("hourly_counts", []),
            int(clock.get("peak_hour", 21)),
        ),
        "polar_clock": _build_polar_clock(
            clock.get("hourly_counts", []),
            int(clock.get("peak_hour", 21)),
        ),
        "clock": clock,
        "fav_stages": fav_stages,
        "active_stage_idx": active_stage_idx,
        "bond_constellation": _build_bond_constellation(fav_stages, active_stage_idx),
        "card_kpis": _build_card_kpis(bundle),
        "fireworks": _build_fireworks(pub.get("commands", {}).get("top_commands", []), star_seed),
        "topic_cloud": _build_topic_cloud(priv.get("chat", {}).get("top_topics", []) if is_private else []),
        "stars_cover": _build_starfield(star_seed, 120, 840, 1100, max_r=1.5),
        "stars_night": _build_starfield(f"{star_seed}-night", 150, 840, 2400, max_r=1.3),
        "stars_card": _build_starfield(f"{star_seed}-card", 110, 720, 1280, max_r=1.5),
        "bokeh": _build_bokeh(star_seed, 14, 840, 1100),
        "bokeh_card": _build_bokeh(f"{star_seed}-card", 12, 720, 1280),
        "web_url": (config.annual_report_web_url.format(year=bundle.year) if config.annual_report_web_url else ""),
    }


def _cache_path(user_id: str, year: int, mode: RenderMode, generated_at: datetime) -> Path:
    cache_dir = store.get_cache_dir("nonebot_plugin_annual_report") / str(year)
    cache_dir.mkdir(parents=True, exist_ok=True)
    safe_uid = _SAFE_FILE_RE.sub("_", user_id) or "user"
    stamp = generated_at.strftime("%Y%m%d%H%M%S")
    return cache_dir / f"{safe_uid}_{mode}_v{ANNUAL_REPORT_SCHEMA_VERSION}_{stamp}.webp"


async def render_annual_report_html(
    bundle: AnnualReportBundle,
    mode: RenderMode,
    avatar_b64: str | None = None,
) -> str:
    """渲染年度报告 HTML 文本（可供单测与 Playwright 共用）。"""
    template_name = "annual_report_card.html.jinja" if mode == "card" else "annual_report_full.html.jinja"
    template = _jinja_env.get_template(template_name)
    ctx = build_template_context(bundle, mode, avatar_b64=avatar_b64)
    return await template.render_async(**ctx)


async def render_annual_report_image(
    bundle: AnnualReportBundle,
    mode: RenderMode,
    *,
    use_cache: bool = True,
) -> bytes:
    """把年度报告渲染为高清 WebP 图片，并按快照时间戳做本地磁盘缓存。"""
    cache_file = _cache_path(bundle.user_id, bundle.year, mode, bundle.generated_at)
    if use_cache and cache_file.is_file():
        async with aiofiles.open(cache_file, "rb") as file:
            return await file.read()

    avatar_b64: str | None = None
    try:
        avatar_bytes = await get_user_avatar(bundle.user_id)
        if avatar_bytes:
            avatar_b64 = base64.b64encode(avatar_bytes).decode("ascii")
    except Exception:
        avatar_b64 = None

    html = await render_annual_report_html(bundle, mode, avatar_b64=avatar_b64)
    viewport = {"width": 720, "height": 1280} if mode == "card" else {"width": 840, "height": 1200}
    png_bytes = await html_to_pic(
        html,
        template_path=_TEMPLATE_DIR.as_uri(),
        viewport=viewport,
    )
    webp_bytes = _convert_to_webp(png_bytes, config.annual_report_webp_quality)
    if use_cache:
        try:
            async with aiofiles.open(cache_file, "wb") as file:
                await file.write(webp_bytes)
        except OSError as e:
            logger.debug(f"[AnnualReport] 写入渲染缓存 {cache_file} 失败（已忽略）: {e}")
    return webp_bytes
