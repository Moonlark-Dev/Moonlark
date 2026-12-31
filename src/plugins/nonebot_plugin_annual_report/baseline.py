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

"""年末基线快照任务：每年 1 月 1 日 00:05 自动冻结上一个完整年度全服注册用户的累计指标。"""

from __future__ import annotations

from datetime import datetime

from nonebot import logger
from nonebot_plugin_achievement.models import User as AchievementUser
from nonebot_plugin_apscheduler import scheduler
from nonebot_plugin_chat.models import RuaData
from nonebot_plugin_larksetu.models import UserData as SetuUserData
from nonebot_plugin_larkuser.models import UserData
from nonebot_plugin_message_summary.models import MVPRecord
from nonebot_plugin_minigame_api.models import UserGameData
from nonebot_plugin_orm import get_session
from nonebot_plugin_sign.models import SignData
from nonebot_plugin_sweet_potato.models import SweetPotatoStat
from nonebot_plugin_turtle_soup.models import TurtleSoupPlayer
from sqlalchemy import func, select

from .models import AnnualUserBaseline


async def capture_annual_baselines(year: int) -> int:
    """为指定年份采集所有已注册用户的累计基线快照，返回写入条数。

    已存在的年度基线不会被覆盖：冻结值必须代表该年度结束时的累计数，重跑或跨年
    误调用只能补齐缺失用户，不能把当年基线改写成更晚的累计值。
    """
    now = datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
    async with get_session() as session:
        users = list(
            (await session.scalars(select(UserData).where(UserData.register_time.is_not(None)))).all(),
        )
        if not users:
            return 0
        existing_ids = set(
            (await session.scalars(select(AnnualUserBaseline.user_id).where(AnnualUserBaseline.year == year))).all(),
        )
        users = [user for user in users if user.user_id not in existing_ids]
        if not users:
            return 0

        sign_map = {
            row.user_id: int(row.total_sign_count or 0) for row in (await session.scalars(select(SignData))).all()
        }
        rua_map = {row.user_id: int(row.count or 0) for row in (await session.scalars(select(RuaData))).all()}
        ach_rows = (
            await session.execute(
                select(AchievementUser.user_id, func.count())
                .where(AchievementUser.unlocked.is_(True))
                .group_by(AchievementUser.user_id),
            )
        ).all()
        ach_map = {str(uid): int(cnt or 0) for uid, cnt in ach_rows}

        game_rows = (
            await session.execute(
                select(
                    UserGameData.user_id,
                    func.coalesce(func.sum(UserGameData.total_points), 0),
                    func.coalesce(func.sum(UserGameData.success_count), 0),
                ).group_by(UserGameData.user_id),
            )
        ).all()
        game_map = {str(uid): (int(pts or 0), int(suc or 0)) for uid, pts, suc in game_rows}

        turtle_map = {
            row.user_id: int(row.correct_count or 0) for row in (await session.scalars(select(TurtleSoupPlayer))).all()
        }
        potato_map = {
            row.user_id: int(row.successful_holds or 0)
            for row in (await session.scalars(select(SweetPotatoStat))).all()
        }
        mvp_rows = (
            await session.execute(
                select(MVPRecord.user_id, func.coalesce(func.sum(MVPRecord.mvp_count), 0)).group_by(
                    MVPRecord.user_id,
                ),
            )
        ).all()
        mvp_map = {str(uid): int(cnt or 0) for uid, cnt in mvp_rows}

        setu_map = {row.user_id: int(row.count or 0) for row in (await session.scalars(select(SetuUserData))).all()}

        count = 0
        for user in users:
            uid = user.user_id
            mg_points, mg_success = game_map.get(uid, (0, 0))
            baseline = AnnualUserBaseline(
                user_id=uid,
                year=year,
                favorability=float(user.favorability or 0.0),
                experience=int(user.experience or 0),
                vimcoin=float(user.vimcoin or 0.0),
                total_sign_count=sign_map.get(uid, 0),
                rua_count=rua_map.get(uid, 0),
                death_count=int(user.death_count or 0),
                achievement_count=ach_map.get(uid, 0),
                minigame_points=mg_points,
                minigame_success=mg_success,
                turtle_soup_count=turtle_map.get(uid, 0),
                sweet_potato_holds=potato_map.get(uid, 0),
                mvp_count=mvp_map.get(uid, 0),
                setu_count=setu_map.get(uid, 0),
                captured_at=now,
            )
            await session.merge(baseline)
            count += 1
        await session.commit()

    logger.info(f"[AnnualReport] 已冻结 {year} 年度用户累计基线，共 {count} 名注册用户")
    return count


@scheduler.scheduled_job("cron", month=1, day=1, hour=0, minute=5, id="annual_report_yearly_baseline")
async def _scheduled_yearly_baseline() -> None:
    # 跨年后冻结刚结束的完整年度，避免 12-31 23:55 漏掉最后 5 分钟的数据
    year = datetime.now().year - 1  # ruff: ignore[call-datetime-now-without-tzinfo]
    try:
        await capture_annual_baselines(year)
    except Exception as e:
        logger.exception(f"[AnnualReport] 自动冻结 {year} 年度基线失败: {e}")
