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

from __future__ import annotations

from datetime import datetime
from typing import Optional

from nonebot_plugin_orm import Model
from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text, false
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import Mapped, mapped_column

# 跨数据库兼容大文本类型：MySQL 使用 MEDIUMTEXT (16MB)，SQLite 使用 Text
CompatibleMediumText = Text().with_variant(MEDIUMTEXT(), "mysql")


class AnnualReportSnapshot(Model):
    """用户年度报告缓存快照（同时驱动聊天内海报渲染与 Web API）。"""

    __tablename__ = "nonebot_plugin_annual_report_snapshot"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    year: Mapped[int] = mapped_column(Integer(), primary_key=True, index=True)
    schema_version: Mapped[int] = mapped_column(Integer(), default=1, server_default="1")
    data_tier: Mapped[str] = mapped_column(String(16), default="L0", server_default="L0")
    payload_json: Mapped[str] = mapped_column(CompatibleMediumText, default="{}")
    keyword_json: Mapped[str] = mapped_column(Text(), default="{}")
    letter_json: Mapped[Optional[str]] = mapped_column(Text(), nullable=True, default=None)
    claimed_reward: Mapped[bool] = mapped_column(Boolean(), default=False, server_default=false())
    generated_at: Mapped[datetime] = mapped_column(DateTime(), default=datetime.now)


class AnnualUserBaseline(Model):
    """用户年末累计基线快照（供次年年度报告计算同比增量，例如好感度净涨、全年签到等）。"""

    __tablename__ = "nonebot_plugin_annual_report_baseline"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    year: Mapped[int] = mapped_column(Integer(), primary_key=True, index=True)
    favorability: Mapped[float] = mapped_column(Float(), default=0.0, server_default="0")
    experience: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    vimcoin: Mapped[float] = mapped_column(Float(), default=0.0, server_default="0")
    total_sign_count: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    rua_count: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    death_count: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    achievement_count: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    minigame_points: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    minigame_success: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    turtle_soup_count: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    sweet_potato_holds: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    mvp_count: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    setu_count: Mapped[int] = mapped_column(Integer(), default=0, server_default="0")
    captured_at: Mapped[datetime] = mapped_column(DateTime(), default=datetime.now)
