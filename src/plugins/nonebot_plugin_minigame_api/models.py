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

from datetime import date

from nonebot_plugin_orm import Model
from sqlalchemy import Date, Float, String
from sqlalchemy.orm import Mapped, mapped_column


class UserGameData(Model):
    id_: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    minigame_id: Mapped[str] = mapped_column(String(32), index=True)
    total_points: Mapped[int] = mapped_column(default=0)
    play_seconds: Mapped[int] = mapped_column(default=0)
    success_count: Mapped[int] = mapped_column(default=0)


class MiniGameDailyReward(Model):
    """按天累计的小游戏 VimCoin 收益，用于执行每日收益上限。"""

    __tablename__ = "nonebot_plugin_minigame_api_dailyreward"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    amount: Mapped[float] = mapped_column(Float(), default=0.0)
