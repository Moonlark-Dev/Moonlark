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

"""Moonlark 多源年度数据聚合引擎。

设计原则：
1. 严格区分 ``public``（群聊分享安全区）与 ``private``（私聊/本人专享区），
   任何私聊原文、``Note.private=True`` 笔记或主动私聊内容绝不进入 ``public``。
2. 联合 ``MainAccountMapping`` 合并主子账号，修复历史 ``CommandUsage`` 与 QQ 官方私聊键割裂问题。
3. 兼顾 2026 既有数据（事件摘要/心动瞬间/归档扫描）与 2027 长期埋点（``ChatUserDailyStat`` +
   ``AnnualUserBaseline`` 同比增量）。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime
from typing import Any

import aiofiles
import nonebot_plugin_localstore as store
from nonebot import logger
from nonebot_plugin_achievement.models import User as AchievementUser
from nonebot_plugin_chat.config import config as chat_config
from nonebot_plugin_chat.core.context_archive import ARCHIVE_DIR_NAME
from nonebot_plugin_chat.core.ego.event_collector import normalize_event_content
from nonebot_plugin_chat.models import (
    BlogPost,
    ChatContextMessage,
    ChatUserDailyStat,
    DiaryPost,
    FavorJudgeRecord,
    Note,
    PrivateChatSession,
    ProactiveChatRecord,
    RuaData,
    SessionEvent,
    UserProfile,
)
from nonebot_plugin_chatterbox_ranking.models import GroupChatterbox
from nonebot_plugin_command_stats.models import CommandUsage
from nonebot_plugin_eggstrike.models import AttackRecord
from nonebot_plugin_everyday_wife.models import WifeData
from nonebot_plugin_jrrp.models import LuckTrend
from nonebot_plugin_larkcave.models import CaveData, CommentData
from nonebot_plugin_larksetu.models import UserData as SetuUserData
from nonebot_plugin_larkuser.models import UserData
from nonebot_plugin_larkuser.user.base import FAV_LEVELS
from nonebot_plugin_larkuser.utils.level import get_level_by_experience
from nonebot_plugin_larkutils.models import MainAccountMapping
from nonebot_plugin_message_summary.models import MVPRecord
from nonebot_plugin_minigame_api.models import MiniGameDailyReward, UserGameData
from nonebot_plugin_orm import AsyncSession, get_session
from nonebot_plugin_quick_math.models import QuickMathUser, QuickMathWeek
from nonebot_plugin_sign.models import SignData
from nonebot_plugin_sweet_potato.models import SweetPotatoStat
from nonebot_plugin_trade.models import Holding, MarketState
from nonebot_plugin_turtle_soup.models import TurtleSoupPlayer
from nonebot_plugin_vote.modules import Vote, VoteLog
from nonebot_plugin_wakeuprank.models import RiseData
from sqlalchemy import func, select

from .models import AnnualUserBaseline
from .persona import assign_persona, determine_data_tier

_SAFE_ARCHIVE_NAME = re.compile(r"[^0-9A-Za-z_.-]+")

FAV_LEVEL_LABELS: dict[str, str] = {
    "stranger": "素昧平生",
    "acquaintance": "点头之交",
    "familiar": "知心相伴",
    "close_friend": "挚友",
    "cyber_partner": "灵魂耦合",
}

RUA_ACTION_LABELS: dict[int, str] = {
    1: "戳一戳",
    2: "摸头",
    3: "挠下巴",
    4: "捏脸",
    5: "抱抱",
    6: "摸耳朵",
}

TOOL_FRIENDLY_LABELS: dict[str, str] = {
    "draw_tarot": "塔罗占卜",
    "draw_image": "AI 绘画",
    "send_sticker": "斗图贴纸",
    "send_meme": "发表情包",
    "poke": "主动戳你",
    "send_reaction": "消息贴表情",
    "set_timer": "定闹钟提醒",
    "web_search": "联网查资料",
    "browse_webpage": "一起看网页",
    "describe_bilibili_video": "看 B 站视频",
    "get_weather": "查天气",
    "request_wolfram_alpha": "数理计算",
    "ask_ai": "深度研究",
}


class UserNotRegisteredError(ValueError):
    """未注册用户无法生成年度报告。"""


def get_fav_level_key(fav_raw: float) -> str:
    """与 ``MoonlarkUser._get_fav_level_key`` 保持完全一致的分档逻辑。"""
    for threshold, level_key in FAV_LEVELS:
        if fav_raw <= threshold:
            return level_key
    return FAV_LEVELS[-1][1]


def is_letter_eligible(is_registered: bool, fav_raw: float) -> bool:
    """是否满足亲笔信生成门槛：已注册且好感度 >= 第二档（点头之交，即 > 0.005）。"""
    return is_registered and get_fav_level_key(fav_raw) != "stranger"


def _is_master_user(user_id: str, nickname: str) -> bool:
    master_id = (getattr(chat_config, "chat_master_user_id", "") or "").strip()
    if master_id and user_id == master_id:
        return True
    return nickname.strip() == "XiaoDeng3386"


def _truncate_text(text: str, max_len: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return f"{cleaned[: max_len - 1]}…"


def _late_night_score(dt: datetime) -> int:
    """衡量深夜排序分值：22:00-23:59 -> 0..119，00:00-04:59 -> 120..419（越接近凌晨 5 点越晚）。"""
    if dt.hour >= 22:
        return (dt.hour - 22) * 60 + dt.minute
    if dt.hour < 5:
        return (dt.hour + 2) * 60 + dt.minute
    return -1


def _update_latest_night(current: dict[str, Any] | None, dt: datetime) -> dict[str, Any] | None:
    score = _late_night_score(dt)
    if score < 0:
        return current
    if current is None or score > int(current["score"]):
        return {
            "score": score,
            "date": dt.strftime("%m月%d日"),
            "time": dt.strftime("%H:%M"),
            "iso": dt.isoformat(),
        }
    return current


def _parse_iso_datetime(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
    return None


async def _resolve_user_account_ids(session: AsyncSession, main_user_id: str) -> list[str]:
    """返回主账号及其所有已绑定子账号 ID 集合（含自身）。"""
    ids = {main_user_id}
    sub_rows = (
        await session.scalars(
            select(MainAccountMapping.user_id).where(MainAccountMapping.main_account == main_user_id),
        )
    ).all()
    ids.update(str(sub_id) for sub_id in sub_rows if sub_id)
    return sorted(ids)


async def _resolve_private_session_keys(
    session: AsyncSession,
    main_user_id: str,
    all_account_ids: list[str],
) -> list[str]:
    """收集该用户可能使用过的所有私聊 session_id（兼容 qq_<主账号> 与 qq_<openid>）。"""
    keys = {f"qq_{uid}" for uid in all_account_ids}
    pcs = await session.get(PrivateChatSession, {"user_id": main_user_id})
    if pcs is not None:
        if pcs.session_key:
            keys.add(pcs.session_key)
        if pcs.platform_user_id:
            keys.add(f"qq_{pcs.platform_user_id}")
    return sorted(keys)


async def _lookup_nickname(session: AsyncSession, user_id: str, cache: dict[str, str]) -> str:
    if user_id in cache:
        return cache[user_id]
    row = await session.get(UserData, user_id)
    name = row.nickname if row and row.nickname else f"群友-{user_id[-4:]}"
    cache[user_id] = name
    return name


async def _scan_private_context_archives(
    private_session_keys: list[str],
    year_start: datetime,
    year_end: datetime,
) -> tuple[Counter[int], Counter[str], dict[str, Any] | None, int]:
    """从 LocalStore 的 context_archive JSON 中轻量提取指定年份私聊的时段与工具统计。"""
    hour_counter: Counter[int] = Counter()
    tool_counter: Counter[str] = Counter()
    latest_night: dict[str, Any] | None = None
    msg_count = 0

    try:
        archive_root = store.get_data_dir("nonebot_plugin_chat") / ARCHIVE_DIR_NAME
    except Exception:
        return hour_counter, tool_counter, latest_night, msg_count

    if not archive_root.exists():
        return hour_counter, tool_counter, latest_night, msg_count

    max_files_per_session = 120
    for session_key in private_session_keys:
        safe_name = _SAFE_ARCHIVE_NAME.sub("_", session_key) or "session"
        session_dir = archive_root / safe_name
        if not session_dir.is_dir():
            continue
        json_files = sorted(session_dir.glob("*.json"))[-max_files_per_session:]
        for path in json_files:
            try:
                async with aiofiles.open(path, encoding="utf-8") as file:
                    data = json.loads(await file.read())
            except Exception as e:
                logger.debug(f"[AnnualReport] 读取归档 {path} 跳过: {e}")
                continue
            for item in data.get("messages") or []:
                if not isinstance(item, dict):
                    continue
                dt = _parse_iso_datetime(item.get("timestamp"))
                if dt is None or not (year_start <= dt < year_end):
                    continue
                role = item.get("role")
                sub_type = item.get("sub_type", "")
                if role == "user" and sub_type == "message":
                    msg_count += 1
                    hour_counter[dt.hour] += 1
                    latest_night = _update_latest_night(latest_night, dt)
                elif role == "assistant" and item.get("tool_calls"):
                    raw_tools = item.get("tool_calls")
                    try:
                        calls = json.loads(raw_tools) if isinstance(raw_tools, str) else raw_tools
                    except (json.JSONDecodeError, TypeError):
                        calls = []
                    if isinstance(calls, list):
                        for call in calls:
                            if not isinstance(call, dict):
                                continue
                            fn = call.get("function") if isinstance(call.get("function"), dict) else {}
                            name = str(fn.get("name") or call.get("name") or "")
                            if name:
                                tool_counter[name] += 1
    return hour_counter, tool_counter, latest_night, msg_count


def _format_avg_wakeup(minutes_list: list[int]) -> str | None:
    if not minutes_list:
        return None
    avg_m = round(sum(minutes_list) / len(minutes_list))
    return f"{avg_m // 60:02d}:{avg_m % 60:02d}"


def _sample_sparkline(values: list[int], max_points: int = 36) -> list[int]:
    if len(values) <= max_points:
        return values
    step = (len(values) - 1) / (max_points - 1)
    return [values[round(i * step)] for i in range(max_points)]


async def collect_annual_report_data(user_id: str, year: int) -> dict[str, Any]:
    """聚合指定注册用户在 ``year`` 年度的完整报告数据（区分 public 与 private 区块）。"""
    year_start = datetime(year, 1, 1, 0, 0, 0)  # ruff: ignore[call-datetime-without-tzinfo]
    year_end = datetime(year + 1, 1, 1, 0, 0, 0)  # ruff: ignore[call-datetime-without-tzinfo]
    date_start = date(year, 1, 1)
    date_end = date(year + 1, 1, 1)
    date_str_start = f"{year}-01-01"
    date_str_end = f"{year}-12-31"
    now = datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
    ref_day = min(now.date(), date(year, 12, 31))

    async with get_session() as session:
        user_row = await session.get(UserData, user_id)
        if user_row is None or user_row.register_time is None:
            raise UserNotRegisteredError(f"用户 {user_id} 尚未注册")

        nickname = user_row.nickname or f"旅人-{user_id[-4:]}"
        all_account_ids = await _resolve_user_account_ids(session, user_id)
        private_session_keys = await _resolve_private_session_keys(session, user_id, all_account_ids)
        nickname_cache: dict[str, str] = {user_id: nickname}

        # ------------------------------------------------------------------
        # 1. 账号与好感度羁绊
        # ------------------------------------------------------------------
        fav_raw = float(user_row.favorability or 0.0)
        fav_display = round(fav_raw * 1000)
        fav_level_key = get_fav_level_key(fav_raw)
        fav_level_name = FAV_LEVEL_LABELS.get(fav_level_key, "素昧平生")
        letter_ok = is_letter_eligible(is_registered=True, fav_raw=fav_raw)
        is_master = _is_master_user(user_id, nickname)

        total_registered = int(
            (
                await session.scalar(
                    select(func.count()).select_from(UserData).where(UserData.register_time.is_not(None)),
                )
            )
            or 1,
        )
        higher_fav_count = int(
            (
                await session.scalar(
                    select(func.count())
                    .select_from(UserData)
                    .where(UserData.register_time.is_not(None), UserData.favorability > fav_raw),
                )
            )
            or 0,
        )
        fav_rank = higher_fav_count + 1
        fav_percentile = (
            round((total_registered - fav_rank) / max(1, total_registered - 1) * 100) if total_registered > 1 else 100
        )

        reg_date = user_row.register_time.date()
        days_known = max(1, (ref_day - reg_date).days + 1)
        is_new_this_year = user_row.register_time.year == year
        level = int(get_level_by_experience(int(user_row.experience or 0)))

        # 月度活跃热力（1..12）与 24 小时作息钟（0..23）
        monthly_activity = [0] * 12
        hour_counter: Counter[int] = Counter()
        latest_night: dict[str, Any] | None = None

        # ------------------------------------------------------------------
        # 2. Chat 核心数据（Rua / 主动私聊 / 好感评判 / 事件记忆 / 笔记 / 每日统计 / 归档）
        # ------------------------------------------------------------------
        rua_row = await session.get(RuaData, {"user_id": user_id})
        rua_count = int(rua_row.count or 0) if rua_row else 0
        rua_action_id = int(rua_row.action_id or 1) if rua_row else 1
        rua_action_name = RUA_ACTION_LABELS.get(rua_action_id, "戳一戳")
        rua_rank = 0
        if rua_count > 0:
            higher_rua = int(
                (await session.scalar(select(func.count()).select_from(RuaData).where(RuaData.count > rua_count))) or 0,
            )
            rua_rank = higher_rua + 1

        # 主动私聊记录
        proactive_rows = list(
            (
                await session.scalars(
                    select(ProactiveChatRecord)
                    .where(
                        ProactiveChatRecord.user_id == user_id,
                        ProactiveChatRecord.sent_at >= year_start,
                        ProactiveChatRecord.sent_at < year_end,
                    )
                    .order_by(ProactiveChatRecord.sent_at.asc()),
                )
            ).all(),
        )
        proactive_count = len(proactive_rows)
        proactive_samples: list[dict[str, str]] = []
        for row in proactive_rows:
            monthly_activity[row.sent_at.month - 1] += 2
        if proactive_rows:
            # 挑最早与最近各一条供私密版展示（去重）
            picked = [proactive_rows[0]]
            if len(proactive_rows) > 1:
                picked.append(proactive_rows[-1])
            proactive_samples.extend(
                {
                    "date": row.sent_at.strftime("%m月%d日 %H:%M"),
                    "content": _truncate_text(row.content, 68),
                }
                for row in picked
            )

        # 好感度 AI 评判记录
        fav_judge_rows = list(
            (
                await session.scalars(
                    select(FavorJudgeRecord)
                    .where(
                        FavorJudgeRecord.user_id == user_id,
                        FavorJudgeRecord.created_at >= year_start,
                        FavorJudgeRecord.created_at < year_end,
                    )
                    .order_by(FavorJudgeRecord.created_at.asc()),
                )
            ).all(),
        )
        fav_judge_pos = sum(1 for r in fav_judge_rows if r.score > 0)
        fav_judge_neg = sum(1 for r in fav_judge_rows if r.score < 0)
        fav_judge_net_display = round(sum(float(r.delta or 0.0) for r in fav_judge_rows) * 1000, 1)
        for r in fav_judge_rows:
            monthly_activity[r.created_at.month - 1] += 2
            hour_counter[r.created_at.hour] += 1
            latest_night = _update_latest_night(latest_night, r.created_at)

        best_fav_private: dict[str, Any] | None = None
        best_fav_public_reason: str | None = None
        positive_judges = [r for r in fav_judge_rows if r.score > 0 and (r.reason or r.message)]
        if positive_judges:
            best_row = max(positive_judges, key=lambda r: (r.score, r.confidence, len(r.reason or "")))
            best_fav_private = {
                "date": best_row.created_at.strftime("%m月%d日"),
                "message": _truncate_text(best_row.message, 60),
                "reason": _truncate_text(best_row.reason, 72),
                "score": int(best_row.score),
            }
            # 只有明确来自群聊的评语才允许做脱敏公开摘要，私聊不外泄原文
            is_private_judge = best_row.session_id in private_session_keys
            if not is_private_judge and best_row.reason:
                best_fav_public_reason = _truncate_text(best_row.reason, 48)

        # 私聊会话事件摘要（SessionEvent 永久留库）
        private_events = list(
            (
                await session.scalars(
                    select(SessionEvent)
                    .where(
                        SessionEvent.session_id.in_(private_session_keys),
                        SessionEvent.date >= date_str_start,
                        SessionEvent.date <= date_str_end,
                    )
                    .order_by(SessionEvent.created_at.asc()),
                )
            ).all(),
        )
        private_topic_counter: Counter[str] = Counter()
        private_event_highlights: list[dict[str, str]] = []
        for ev in private_events:
            monthly_activity[ev.created_at.month - 1] += 3
            try:
                parsed = normalize_event_content(json.loads(ev.content))
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if not parsed:
                continue
            for topic in parsed.get("topics", []):
                cleaned = topic.strip()
                if cleaned:
                    private_topic_counter[cleaned] += 1
            for ev_text in parsed.get("events", []):
                cleaned_ev = _truncate_text(ev_text, 64)
                if cleaned_ev and len(private_event_highlights) < 4:
                    private_event_highlights.append({"date": ev.date[5:], "text": cleaned_ev})

        private_top_topics = [t for t, _ in private_topic_counter.most_common(12)]

        # Moonlark 的长期记忆 Note 与 UserProfile（严格隔离 private=True 与私聊上下文）
        all_notes = list((await session.scalars(select(Note).order_by(Note.created_time.desc()))).all())
        private_memories: list[str] = []
        public_memories: list[str] = []
        nick_lower = nickname.lower()
        for note in all_notes:
            in_private_ctx = note.context_id in private_session_keys
            matches_user = (
                in_private_ctx
                or (note.type in ("user", "basic_info") and note.subject.strip().lower() == nick_lower)
                or (len(nickname) >= 2 and note.subject.strip().lower() == nick_lower)
            )
            if not matches_user:
                continue
            snippet = _truncate_text(note.content, 72)
            if not snippet:
                continue
            if note.private or in_private_ctx:
                if len(private_memories) < 4:
                    private_memories.append(snippet)
            else:
                if len(private_memories) < 4:
                    private_memories.append(snippet)
                if len(public_memories) < 2:
                    public_memories.append(snippet)

        profile_row = await session.get(UserProfile, {"user_id": user_id})
        profile_excerpt = _truncate_text(profile_row.profile_content, 80) if profile_row else None

        # ChatUserDailyStat（2027 精确埋点 + 当下实时累加）
        daily_stat_rows = list(
            (
                await session.scalars(
                    select(ChatUserDailyStat).where(
                        ChatUserDailyStat.user_id.in_(all_account_ids),
                        ChatUserDailyStat.stat_date >= date_start,
                        ChatUserDailyStat.stat_date < date_end,
                    ),
                )
            ).all(),
        )
        daily_msg_total = 0
        daily_msg_private = 0
        daily_msg_group = 0
        daily_char_total = 0
        daily_bot_replies = 0
        daily_mentions = 0
        daily_rua_year = 0
        tool_counter: Counter[str] = Counter()
        for st in daily_stat_rows:
            monthly_activity[st.stat_date.month - 1] += max(1, (st.user_msg_count or 0) // 3)
            msg_cnt = int(st.user_msg_count or 0)
            daily_msg_total += msg_cnt
            if st.is_private:
                daily_msg_private += msg_cnt
            else:
                daily_msg_group += msg_cnt
            daily_char_total += int(st.user_char_count or 0)
            daily_bot_replies += int(st.bot_reply_count or 0)
            daily_mentions += int(st.mention_count or 0)
            daily_rua_year += int(st.rua_count or 0)
            try:
                for h_str, cnt in json.loads(st.hour_counts or "{}").items():
                    h = int(h_str)
                    if 0 <= h <= 23:
                        hour_counter[h] += int(cnt)
            except (json.JSONDecodeError, ValueError, TypeError):
                pass
            try:
                for t_name, cnt in json.loads(st.tool_counts or "{}").items():
                    tool_counter[str(t_name)] += int(cnt)
            except (json.JSONDecodeError, ValueError, TypeError):
                pass

        # 补充扫描活跃库 ChatContextMessage 与 LocalStore 私聊归档（为 2026 提供时钟与工具偏好）
        ctx_rows = list(
            (
                await session.scalars(
                    select(ChatContextMessage).where(
                        ChatContextMessage.session_id.in_(private_session_keys),
                        ChatContextMessage.timestamp >= year_start,
                        ChatContextMessage.timestamp < year_end,
                    ),
                )
            ).all(),
        )
        ctx_private_msgs = 0
        for row in ctx_rows:
            if row.role == "user" and row.sub_type == "message":
                ctx_private_msgs += 1
                hour_counter[row.timestamp.hour] += 1
                latest_night = _update_latest_night(latest_night, row.timestamp)
            elif row.role == "assistant" and row.tool_calls:
                try:
                    calls = json.loads(row.tool_calls)
                except (json.JSONDecodeError, TypeError):
                    calls = []
                if isinstance(calls, list):
                    for call in calls:
                        if isinstance(call, dict):
                            fn = call.get("function") if isinstance(call.get("function"), dict) else {}
                            t_name = str(fn.get("name") or call.get("name") or "")
                            if t_name:
                                tool_counter[t_name] += 1

        arch_hours, arch_tools, arch_night, arch_msgs = await _scan_private_context_archives(
            private_session_keys,
            year_start,
            year_end,
        )
        hour_counter.update(arch_hours)
        tool_counter.update(arch_tools)
        if arch_night is not None and (latest_night is None or int(arch_night["score"]) > int(latest_night["score"])):
            latest_night = arch_night

        top_chat_tools = [
            {"id": tid, "name": TOOL_FRIENDLY_LABELS.get(tid, tid), "count": cnt}
            for tid, cnt in tool_counter.most_common(4)
            if tid in TOOL_FRIENDLY_LABELS
        ]

        # Moonlark 自身日记与博客彩蛋（检索昵称是否出现在她的日记或博客里）
        diary_rows = list(
            (
                await session.scalars(
                    select(DiaryPost).where(DiaryPost.created_at >= year_start, DiaryPost.created_at < year_end),
                )
            ).all(),
        )
        blog_rows = list(
            (
                await session.scalars(
                    select(BlogPost).where(BlogPost.create_at >= year_start, BlogPost.create_at < year_end),
                )
            ).all(),
        )
        diary_mentions = 0
        blog_mentions = 0
        if len(nickname.strip()) >= 2:
            needle = nickname.strip()
            diary_mentions = sum(1 for d in diary_rows if needle in (d.content or ""))
            blog_mentions = sum(1 for b in blog_rows if needle in (b.content or "") or needle in (b.title or ""))

        # ------------------------------------------------------------------
        # 3. 指令足迹（主子账号合并）
        # ------------------------------------------------------------------
        cmd_rows = list(
            (
                await session.scalars(
                    select(CommandUsage).where(
                        CommandUsage.user_id.in_(all_account_ids),
                        CommandUsage.used_at >= year_start,
                        CommandUsage.used_at < year_end,
                        CommandUsage.command != "",
                    ),
                )
            ).all(),
        )
        cmd_counter: Counter[str] = Counter()
        for row in cmd_rows:
            cmd_counter[row.command] += 1
            monthly_activity[row.used_at.month - 1] += 1
            hour_counter[row.used_at.hour] += 1
            latest_night = _update_latest_night(latest_night, row.used_at)

        top_commands = [{"name": name, "count": cnt} for name, cnt in cmd_counter.most_common(5)]

        # ------------------------------------------------------------------
        # 4. 群聊社区（话痨 / 砸鸡蛋 / 今日群老婆 / 早起 / 回声洞 / 投票 / MVP）
        # ------------------------------------------------------------------
        cb_rows = list(
            (
                await session.scalars(
                    select(GroupChatterbox).where(
                        GroupChatterbox.user_id.in_(all_account_ids),
                        GroupChatterbox.record_date >= date_start,
                        GroupChatterbox.record_date < date_end,
                    ),
                )
            ).all(),
        )
        chatterbox_messages = sum(int(r.message_count or 0) for r in cb_rows)
        cb_days: Counter[date] = Counter()
        cb_groups: Counter[str] = Counter()
        for r in cb_rows:
            cnt = int(r.message_count or 0)
            cb_days[r.record_date] += cnt
            cb_groups[r.group_id] += cnt
            monthly_activity[r.record_date.month - 1] += max(1, cnt // 10)
        cb_active_days = len(cb_days)
        cb_peak_day = None
        if cb_days:
            peak_d, peak_c = cb_days.most_common(1)[0]
            cb_peak_day = {"date": peak_d.strftime("%m月%d日"), "count": peak_c}

        # 砸鸡蛋
        eggs_out = list(
            (
                await session.scalars(
                    select(AttackRecord).where(
                        AttackRecord.user_id.in_(all_account_ids),
                        AttackRecord.time >= year_start,
                        AttackRecord.time < year_end,
                    ),
                )
            ).all(),
        )
        eggs_in = list(
            (
                await session.scalars(
                    select(AttackRecord).where(
                        AttackRecord.target_id.in_(all_account_ids),
                        AttackRecord.time >= year_start,
                        AttackRecord.time < year_end,
                    ),
                )
            ).all(),
        )
        egg_thrown = sum(int(r.count or 0) for r in eggs_out)
        egg_received = sum(int(r.count or 0) for r in eggs_in)
        egg_targets: Counter[str] = Counter()
        egg_attackers: Counter[str] = Counter()
        for r in eggs_out:
            egg_targets[r.target_id] += int(r.count or 0)
            monthly_activity[r.time.month - 1] += 1
        for r in eggs_in:
            egg_attackers[r.user_id] += int(r.count or 0)

        egg_top_target = None
        if egg_targets:
            tid, tcnt = egg_targets.most_common(1)[0]
            egg_top_target = {"name": await _lookup_nickname(session, tid, nickname_cache), "count": tcnt}
        egg_top_attacker = None
        if egg_attackers:
            aid, acnt = egg_attackers.most_common(1)[0]
            egg_top_attacker = {"name": await _lookup_nickname(session, aid, nickname_cache), "count": acnt}

        # 今日群老婆
        wife_rows = list(
            (
                await session.scalars(
                    select(WifeData).where(
                        WifeData.user_id.in_(all_account_ids),
                        WifeData.queried.is_(True),
                        WifeData.generate_date >= date_start,
                        WifeData.generate_date < date_end,
                    ),
                )
            ).all(),
        )
        wife_count = len(wife_rows)
        wife_counter: Counter[str] = Counter()
        for r in wife_rows:
            wife_counter[r.wife_id] += 1
            monthly_activity[r.generate_date.month - 1] += 1
        top_wife = None
        if wife_counter:
            wid, wcnt = wife_counter.most_common(1)[0]
            top_wife = {"name": await _lookup_nickname(session, wid, nickname_cache), "count": wcnt}

        # 早起排行
        rise_rows = list(
            (
                await session.scalars(
                    select(RiseData).where(
                        RiseData.user_id.in_(all_account_ids),
                        RiseData.valid.is_(True),
                        RiseData.record_date >= date_start,
                        RiseData.record_date < date_end,
                    ),
                )
            ).all(),
        )
        wakeup_days = len(rise_rows)
        wakeup_minutes = [r.wake_time.hour * 60 + r.wake_time.minute for r in rise_rows]
        wakeup_earliest = None
        if rise_rows:
            earliest_row = min(rise_rows, key=lambda r: (r.wake_time.hour, r.wake_time.minute))
            wakeup_earliest = {
                "date": earliest_row.record_date.strftime("%m月%d日"),
                "time": earliest_row.wake_time.strftime("%H:%M"),
            }
            for r in rise_rows:
                monthly_activity[r.record_date.month - 1] += 1

        # 回声洞与投票与 MVP
        cave_posts = int(
            (
                await session.scalar(
                    select(func.count())
                    .select_from(CaveData)
                    .where(
                        CaveData.author.in_(all_account_ids),
                        CaveData.time >= year_start,
                        CaveData.time < year_end,
                    ),
                )
            )
            or 0,
        )
        cave_comments = int(
            (
                await session.scalar(
                    select(func.count())
                    .select_from(CommentData)
                    .where(
                        CommentData.author.in_(all_account_ids),
                        CommentData.time >= year_start,
                        CommentData.time < year_end,
                    ),
                )
            )
            or 0,
        )
        votes_created = int(
            (
                await session.scalar(
                    select(func.count())
                    .select_from(Vote)
                    .where(
                        Vote.sponsor.in_(all_account_ids),
                        Vote.end_time >= year_start,
                        Vote.end_time < year_end,
                    ),
                )
            )
            or 0,
        )
        votes_joined = int(
            (
                await session.scalar(
                    select(func.count())
                    .select_from(VoteLog)
                    .join(Vote, Vote.id == VoteLog.belong)
                    .where(
                        VoteLog.user_id.in_(all_account_ids),
                        Vote.end_time >= year_start,
                        Vote.end_time < year_end,
                    ),
                )
            )
            or 0,
        )
        mvp_count = int(
            (
                await session.scalar(
                    select(func.coalesce(func.sum(MVPRecord.mvp_count), 0)).where(
                        MVPRecord.user_id.in_(all_account_ids),
                    ),
                )
            )
            or 0,
        )

        # ------------------------------------------------------------------
        # 5. 运势走势（LuckTrend）
        # ------------------------------------------------------------------
        luck_rows = list(
            (
                await session.scalars(
                    select(LuckTrend)
                    .where(
                        LuckTrend.user_id.in_(all_account_ids),
                        LuckTrend.record_date >= date_start,
                        LuckTrend.record_date < date_end,
                    )
                    .order_by(LuckTrend.record_date.asc()),
                )
            ).all(),
        )
        luck_values = [int(r.luck_value) for r in luck_rows]
        luck_days = len(luck_rows)
        luck_avg = round(sum(luck_values) / luck_days, 1) if luck_days else 0.0
        luck_perfect = sum(1 for v in luck_values if v >= 100)
        luck_reroll = sum(int(r.reroll_count or 0) for r in luck_rows)
        luck_best = None
        luck_worst = None
        if luck_rows:
            best_l = max(luck_rows, key=lambda r: r.luck_value)
            worst_l = min(luck_rows, key=lambda r: r.luck_value)
            luck_best = {"date": best_l.record_date.strftime("%m月%d日"), "value": int(best_l.luck_value)}
            luck_worst = {"date": worst_l.record_date.strftime("%m月%d日"), "value": int(worst_l.luck_value)}
            for r in luck_rows:
                monthly_activity[r.record_date.month - 1] += 1

        # ------------------------------------------------------------------
        # 6. 经济、签到、股市与游乐场
        # ------------------------------------------------------------------
        sign_row = await session.get(SignData, {"user_id": user_id})
        total_sign_count = int(sign_row.total_sign_count or 0) if sign_row else 0
        sign_streak = int(sign_row.sign_days or 0) if sign_row else 0
        auto_sign_count = int(sign_row.auto_count or 0) if sign_row else 0

        holding = await session.get(Holding, {"user_id": user_id})
        market_state = await session.get(MarketState, 1)
        trade_active = False
        trade_roi = 0.0
        trade_profit = 0.0
        if holding is not None and (holding.total_bought > 0 or holding.shares > 0):
            trade_active = True
            current_price = float(market_state.price) if market_state else 0.0
            equity = float(holding.shares) * current_price + float(holding.total_sold)
            invested = float(holding.total_bought) if holding.total_bought > 0 else float(holding.cost_basis)
            if invested > 0:
                trade_profit = round(equity - invested, 2)
                trade_roi = round((equity - invested) / invested * 100.0, 2)

        game_rows = list(
            (await session.scalars(select(UserGameData).where(UserGameData.user_id == user_id))).all(),
        )
        minigame_points = sum(int(g.total_points or 0) for g in game_rows)
        minigame_success = sum(int(g.success_count or 0) for g in game_rows)
        minigame_year_vi = float(
            (
                await session.scalar(
                    select(func.coalesce(func.sum(MiniGameDailyReward.amount), 0.0)).where(
                        MiniGameDailyReward.user_id == user_id,
                        MiniGameDailyReward.day >= date_start,
                        MiniGameDailyReward.day < date_end,
                    ),
                )
            )
            or 0.0,
        )
        qm_user = await session.get(QuickMathUser, {"user_id": user_id})
        qm_max_point = int(qm_user.max_point or 0) if qm_user else 0
        qm_year_points = int(
            (
                await session.scalar(
                    select(func.coalesce(func.sum(QuickMathWeek.points), 0)).where(
                        QuickMathWeek.user_id == user_id,
                        QuickMathWeek.week.like(f"{year}-%"),
                    ),
                )
            )
            or 0,
        )
        ts_player = await session.get(TurtleSoupPlayer, {"user_id": user_id})
        turtle_soup_count = int(ts_player.correct_count or 0) if ts_player else 0
        sp_stat = await session.get(SweetPotatoStat, {"user_id": user_id})
        sweet_potato_holds = int(sp_stat.successful_holds or 0) if sp_stat else 0
        sweet_potato_games = int(sp_stat.game_count or 0) if sp_stat else 0
        achievement_count = int(
            (
                await session.scalar(
                    select(func.count())
                    .select_from(AchievementUser)
                    .where(AchievementUser.user_id == user_id, AchievementUser.unlocked.is_(True)),
                )
            )
            or 0,
        )
        setu_row = await session.get(SetuUserData, {"user_id": user_id})
        setu_count = int(setu_row.count or 0) if setu_row else 0

        # ------------------------------------------------------------------
        # 7. 上年度基线对比（YoY，2027 年起自动解锁！）
        # ------------------------------------------------------------------
        prev_baseline = await session.get(AnnualUserBaseline, {"user_id": user_id, "year": year - 1})
        yoy: dict[str, Any] | None = None
        if prev_baseline is not None:
            yoy = {
                "baseline_year": year - 1,
                "fav_delta_display": round((fav_raw - float(prev_baseline.favorability or 0.0)) * 1000),
                "sign_delta": max(0, total_sign_count - int(prev_baseline.total_sign_count or 0)),
                "rua_delta": max(0, rua_count - int(prev_baseline.rua_count or 0)),
                "achievement_delta": max(0, achievement_count - int(prev_baseline.achievement_count or 0)),
                "minigame_points_delta": max(0, minigame_points - int(prev_baseline.minigame_points or 0)),
            }

        # ------------------------------------------------------------------
        # 8. 24 小时作息钟与月度活跃汇总
        # ------------------------------------------------------------------
        hourly_counts = [int(hour_counter.get(h, 0)) for h in range(24)]
        total_clock_samples = sum(hourly_counts)
        night_samples = sum(hourly_counts[0:5]) + hourly_counts[23]
        night_owl_ratio = round(night_samples / total_clock_samples, 3) if total_clock_samples else 0.0
        peak_hour = int(max(range(24), key=lambda h: hourly_counts[h])) if total_clock_samples else 21
        if 5 <= peak_hour < 11:
            clock_label = "清晨早鸟"
        elif 11 <= peak_hour < 18:
            clock_label = "午后元气派"
        elif 18 <= peak_hour < 23:
            clock_label = "星夜陪伴党"
        else:
            clock_label = "深夜守月人"

        active_months = sum(1 for v in monthly_activity if v > 0)
        peak_month = (
            int(max(range(12), key=lambda m: monthly_activity[m])) + 1 if any(monthly_activity) else ref_day.month
        )

    payload: dict[str, Any] = {
        "meta": {
            "user_id": user_id,
            "year": year,
            "is_registered": True,
            "letter_eligible": letter_ok,
            "generated_date": now.strftime("%Y-%m-%d"),
            "account_count": len(all_account_ids),
        },
        "public": {
            "bond": {
                "nickname": nickname,
                "is_master": is_master,
                "register_date": user_row.register_time.strftime("%Y年%m月%d日"),
                "days_known": days_known,
                "is_new_this_year": is_new_this_year,
                "level": level,
                "vimcoin": round(max(0.0, float(user_row.vimcoin or 0.0)), 1),
                "fav_raw": round(fav_raw, 6),
                "fav_display": fav_display,
                "fav_level_key": fav_level_key,
                "fav_level_name": fav_level_name,
                "fav_rank": fav_rank,
                "fav_percentile": fav_percentile,
                "total_registered": total_registered,
                "death_count": int(user_row.death_count or 0),
            },
            "chat": {
                "rua_count": rua_count,
                "rua_rank": rua_rank,
                "rua_action_name": rua_action_name,
                "proactive_count": proactive_count,
                "fav_judge_total": len(fav_judge_rows),
                "fav_judge_pos": fav_judge_pos,
                "fav_judge_neg": fav_judge_neg,
                "fav_judge_net_display": fav_judge_net_display,
                "best_fav_public_reason": best_fav_public_reason,
                "session_event_count": len(private_events),
                "daily_stat_msg_count": daily_msg_total,
                "daily_stat_private_msgs": daily_msg_private,
                "daily_stat_group_msgs": daily_msg_group,
                "daily_stat_char_count": daily_char_total,
                "daily_stat_bot_replies": daily_bot_replies,
                "daily_stat_mentions": daily_mentions,
                "daily_stat_rua_year": daily_rua_year,
                "archive_private_msgs": ctx_private_msgs + arch_msgs,
                "top_tools": top_chat_tools,
                "public_memories": public_memories,
                "diary_mentions": diary_mentions,
                "blog_mentions": blog_mentions,
            },
            "timeline": {
                "monthly_activity": monthly_activity,
                "active_months": active_months,
                "peak_month": peak_month,
            },
            "clock": {
                "hourly_counts": hourly_counts,
                "total_samples": total_clock_samples,
                "peak_hour": peak_hour,
                "clock_label": clock_label,
                "night_owl_ratio": night_owl_ratio,
                "latest_night": latest_night,
            },
            "commands": {
                "total_calls": len(cmd_rows),
                "unique_commands": len(cmd_counter),
                "top_commands": top_commands,
            },
            "community": {
                "chatterbox_messages": chatterbox_messages,
                "chatterbox_active_days": cb_active_days,
                "chatterbox_group_count": len(cb_groups),
                "chatterbox_peak_day": cb_peak_day,
                "egg_thrown": egg_thrown,
                "egg_received": egg_received,
                "egg_top_target": egg_top_target,
                "egg_top_attacker": egg_top_attacker,
                "wife_count": wife_count,
                "top_wife": top_wife,
                "wakeup_days": wakeup_days,
                "wakeup_avg": _format_avg_wakeup(wakeup_minutes),
                "wakeup_earliest": wakeup_earliest,
                "cave_posts": cave_posts,
                "cave_comments": cave_comments,
                "votes_created": votes_created,
                "votes_joined": votes_joined,
                "mvp_count": mvp_count,
            },
            "luck": {
                "days_recorded": luck_days,
                "average": luck_avg,
                "perfect_count": luck_perfect,
                "reroll_total": luck_reroll,
                "best": luck_best,
                "worst": luck_worst,
                "sparkline": _sample_sparkline(luck_values),
            },
            "economy": {
                "total_sign_count": total_sign_count,
                "sign_streak": sign_streak,
                "auto_sign_count": auto_sign_count,
                "trade_active": trade_active,
                "trade_roi": trade_roi,
                "trade_profit": trade_profit,
                "minigame_points": minigame_points,
                "minigame_success": minigame_success,
                "minigame_year_vi": round(minigame_year_vi, 1),
                "quick_math_max": qm_max_point,
                "quick_math_year_points": qm_year_points,
                "turtle_soup_count": turtle_soup_count,
                "sweet_potato_holds": sweet_potato_holds,
                "sweet_potato_games": sweet_potato_games,
                "achievement_count": achievement_count,
                "setu_count": setu_count,
            },
            "global": {
                "total_users": total_registered,
                "total_diaries": len(diary_rows),
                "total_blogs": len(blog_rows),
            },
            "yoy": yoy,
        },
        "private": {
            "chat": {
                "private_event_count": len(private_events),
                "top_topics": private_top_topics,
                "event_highlights": private_event_highlights,
                "best_fav_moment": best_fav_private,
                "proactive_samples": proactive_samples,
                "memories": private_memories,
                "profile_excerpt": profile_excerpt,
            },
        },
    }

    tier = determine_data_tier(payload)
    payload["meta"]["data_tier"] = tier
    payload["persona"] = assign_persona(payload, tier)
    return payload
