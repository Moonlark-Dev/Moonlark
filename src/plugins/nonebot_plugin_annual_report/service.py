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

"""年度报告服务编排层：并发锁、ORM 快照缓存、批量预计算与年度成就发放。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nonebot import logger
from nonebot_plugin_achievement import unlock_achievement
from nonebot_plugin_items.registry.registry import ResourceLocation
from nonebot_plugin_larkuser.utils.user import get_registered_user_ids
from nonebot_plugin_orm import get_session

from .collector import collect_annual_report_data
from .config import ANNUAL_REPORT_SCHEMA_VERSION, config
from .letter import generate_annual_keyword, generate_annual_letter
from .models import AnnualReportSnapshot

_GEN_LOCKS: dict[tuple[str, int], asyncio.Lock] = {}


def _get_gen_lock(user_id: str, year: int) -> asyncio.Lock:
    key = (user_id, year)
    lock = _GEN_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _GEN_LOCKS[key] = lock
    return lock


@dataclass
class AnnualReportBundle:
    user_id: str
    year: int
    schema_version: int
    data_tier: str
    payload: dict[str, Any]
    keyword: dict[str, Any]
    letter: dict[str, Any] | None
    claimed_reward: bool
    generated_at: datetime
    from_cache: bool = False


def _row_to_bundle(row: AnnualReportSnapshot, *, from_cache: bool) -> AnnualReportBundle:
    payload = json.loads(row.payload_json or "{}")
    keyword = json.loads(row.keyword_json or "{}")
    letter = json.loads(row.letter_json) if row.letter_json else None
    return AnnualReportBundle(
        user_id=row.user_id,
        year=row.year,
        schema_version=row.schema_version,
        data_tier=row.data_tier,
        payload=payload,
        keyword=keyword,
        letter=letter,
        claimed_reward=bool(row.claimed_reward),
        generated_at=row.generated_at,
        from_cache=from_cache,
    )


async def get_cached_report(user_id: str, year: int) -> AnnualReportBundle | None:
    """读取当前 schema 版本且仍有效的缓存快照；不存在或已过期则返回 None。"""
    async with get_session() as session:
        row = await session.get(AnnualReportSnapshot, {"user_id": user_id, "year": year})
        if row is None or row.schema_version != ANNUAL_REPORT_SCHEMA_VERSION:
            return None
        now = datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
        year_end = datetime(row.year + 1, 1, 1)  # ruff: ignore[call-datetime-without-tzinfo]
        # 年份结束后，年内生成的快照不再完整，必须重新生成最终版
        if row.generated_at < year_end <= now:
            return None
        # 进行中的当年报告按天刷新，避免整年都返回年初生成的旧快照
        if row.year >= now.year and row.generated_at.date() < now.date():
            return None
        return _row_to_bundle(row, from_cache=True)


async def get_or_generate_report(
    user_id: str,
    year: int,
    *,
    force_refresh: bool = False,
) -> AnnualReportBundle:
    """获取或按需生成用户年度报告，同用户同年份并发请求自动合并。"""
    if not force_refresh:
        cached = await get_cached_report(user_id, year)
        if cached is not None:
            return cached

    lock = _get_gen_lock(user_id, year)
    async with lock:
        if not force_refresh:
            cached = await get_cached_report(user_id, year)
            if cached is not None:
                return cached

        payload = await collect_annual_report_data(user_id, year)
        # 1. 所有可生成年度报告的已注册用户均使用独立 identify 生成四字关键词
        keyword = await generate_annual_keyword(payload)
        # 2. 仅已注册且好感度 >= 第二档（点头之交）的用户使用独立 identify 生成亲笔信
        letter = await generate_annual_letter(payload, keyword)
        now = datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
        data_tier = str(payload.get("meta", {}).get("data_tier", "L0"))

        async with get_session() as session:
            existing = await session.get(AnnualReportSnapshot, {"user_id": user_id, "year": year})
            claimed_reward = bool(existing.claimed_reward) if existing else False
            row = AnnualReportSnapshot(
                user_id=user_id,
                year=year,
                schema_version=ANNUAL_REPORT_SCHEMA_VERSION,
                data_tier=data_tier,
                payload_json=json.dumps(payload, ensure_ascii=False),
                keyword_json=json.dumps(keyword, ensure_ascii=False),
                letter_json=json.dumps(letter, ensure_ascii=False) if letter is not None else None,
                claimed_reward=claimed_reward,
                generated_at=now,
            )
            await session.merge(row)
            await session.commit()

        return AnnualReportBundle(
            user_id=user_id,
            year=year,
            schema_version=ANNUAL_REPORT_SCHEMA_VERSION,
            data_tier=data_tier,
            payload=payload,
            keyword=keyword,
            letter=letter,
            claimed_reward=claimed_reward,
            generated_at=now,
            from_cache=False,
        )


async def claim_annual_reward(user_id: str, year: int) -> bool:
    """首次查看年度报告时解锁限定年度成就（通过邮件自动发放奖励），返回本次是否新解锁。"""
    async with get_session() as session:
        row = await session.get(AnnualReportSnapshot, {"user_id": user_id, "year": year})
        if row is None or row.claimed_reward:
            return False
        row.claimed_reward = True
        await session.commit()

    achievement_path = f"year_{year}" if year == 2026 else "witness"
    try:
        await unlock_achievement(ResourceLocation("annual_report", achievement_path), user_id)
    except Exception as e:
        logger.warning(f"[AnnualReport] 发放用户 {user_id} 的年度成就 {achievement_path} 失败: {e}")
        return False
    return True


async def precompute_all_reports(year: int, *, force: bool = False) -> dict[str, int]:
    """低并发批量预计算所有已注册用户的年度报告缓存。"""
    user_ids = await get_registered_user_ids()
    semaphore = asyncio.Semaphore(max(1, config.annual_report_precompute_concurrency))
    stats = {"total": len(user_ids), "generated": 0, "cached": 0, "failed": 0}

    async def _worker(uid: str) -> None:
        async with semaphore:
            try:
                bundle = await get_or_generate_report(uid, year, force_refresh=force)
                if bundle.from_cache:
                    stats["cached"] += 1
                else:
                    stats["generated"] += 1
            except Exception as e:
                stats["failed"] += 1
                logger.warning(f"[AnnualReport] 预计算用户 {uid} 的 {year} 年报失败: {e}")

    await asyncio.gather(*(_worker(uid) for uid in user_ids))
    logger.info(f"[AnnualReport] 预计算 {year} 完成: {stats}")
    return stats
