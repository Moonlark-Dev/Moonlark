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

from datetime import date, datetime
import math
from typing import Callable, NoReturn, Optional, TypeVar

from nonebot.adapters import Bot, Event
from nonebot.matcher import Matcher
from nonebot_plugin_alconna import UniMessage
from nonebot_plugin_bag.utils.bag import give_special_item
from nonebot_plugin_larkuser.utils.waiter import prompt
from nonebot_plugin_orm import get_session
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .config import config
from .lang import lang
from .models import MiniGameDailyReward, UserGameData

T = TypeVar("T")


def format_vimcoin(value: float) -> str:
    """把 VimCoin 数值格式化成用户可读的字符串（整数不带小数点）"""
    return str(int(value)) if float(value).is_integer() else str(round(value, 2))


def get_time_rt(seconds: float) -> float:
    """小游戏时间系数。

    旧实现是二次函数，在 10 分钟以后反而随游玩时间增加（30 分钟约 10 倍），
    与「越快完成越应奖励」的直觉相反。这里改为线性衰减：开局 1.2 倍，
    30 分钟内降到 0.5 倍并保持，既保留速通奖励，又不会让挂机/拖延获得额外收益。
    """
    seconds = max(0.0, float(seconds))
    bonus = config.minigame_time_bonus_max - seconds / max(1, config.minigame_time_penalty_seconds)
    return min(config.minigame_time_bonus_max, max(config.minigame_time_bonus_min, bonus))


def calculate_vimcoin_reward(point: float, rate: float = 1.0) -> float:
    """根据小游戏积分计算 VimCoin 奖励。

    使用饱和曲线 ``cap * (1 - exp(-point / scale))``：积分越高奖励越接近单局上限，
    但永远不会超过上限；同一个积分每次都得到相同奖励（旧实现带随机系数，
    同分同局可能相差数倍）。``rate`` 是各玩法自己的倍率，结果仍受单局上限约束。
    """
    if point <= 0 or rate <= 0:
        return 0.0
    cap = max(0.0, config.minigame_reward_cap)
    scale = max(1.0, config.minigame_reward_scale)
    reward = cap * (1 - math.exp(-point / scale)) * rate
    return min(cap, max(0.0, round(reward, 2)))


async def claim_daily_reward(user_id: str, amount: float) -> float:
    """从今天的剩余额度里取出一部分奖励。

    :param user_id: 用户 ID
    :param amount: 本次希望发放的 VimCoin
    :return: 实际可发放的 VimCoin（达到每日上限时可能为 0，也可能是部分）
    """
    if amount <= 0:
        return 0.0
    today = date.today()
    daily_cap = max(0.0, config.minigame_daily_reward_cap)
    # 当天第一条收益记录需要插入；同一玩家并发结算时可能撞主键，重试一次即可
    for _ in range(2):
        try:
            async with get_session() as session:
                data = await session.get(MiniGameDailyReward, (user_id, today), with_for_update=True)
                if data is None:
                    data = MiniGameDailyReward(user_id=user_id, day=today, amount=0.0)
                    session.add(data)
                remaining = daily_cap - data.amount
                awarded = min(amount, max(0.0, remaining))
                if awarded <= 0:
                    return 0.0
                data.amount += awarded
                await session.commit()
                return awarded
        except IntegrityError:
            continue
    return 0.0


class MiniGameSession:

    def __init__(self, user_id: str, game_id: str) -> None:
        """
        初始化小游戏会话
        :param user_id: 用户 ID
        """
        self.user_id = user_id
        self.start_time = datetime.now()
        self.game_type = game_id

    def elapsed_seconds(self) -> int:
        """返回本局已经进行的秒数"""
        return max(0, round((datetime.now() - self.start_time).total_seconds()))

    async def write_user_data(self, add_points: int, seconds: int, success: bool = True) -> None:
        """
        写入用户数据
        :param add_points: 增加的分数
        :param seconds: 挑战时间
        :param success: 本局是否成功；失败局不计入成功次数
        """
        async with get_session() as session:
            user_data = await session.scalar(
                select(UserGameData).where(
                    UserGameData.user_id == self.user_id, UserGameData.minigame_id == self.game_type
                )
            )
            if user_data is None:
                user_data = UserGameData(
                    user_id=self.user_id,
                    minigame_id=self.game_type,
                    total_points=add_points,
                    play_seconds=seconds,
                    success_count=1 if success else 0,
                )
                session.add(user_data)
            else:
                user_data.total_points += add_points
                user_data.play_seconds += seconds
                if success:
                    user_data.success_count += 1
            await session.commit()

    async def quit(
        self,
        text: Optional[str] = None,
        matcher: Matcher = Matcher(),
        event: Optional[Event] = None,
        bot: Optional[Bot] = None,
    ) -> NoReturn:
        """结束小游戏。

        连续交互的小游戏传入最新的 ``event`` 时，退出提示会显式回复到该事件，
        避免 QQ 官方机器人对最初那条消息的被动回复次数超限。
        """
        if text is not None:
            if event is not None:
                await UniMessage(text).send(target=event, bot=bot)
                await matcher.finish()
            await matcher.finish(text)
        if event is not None:
            await UniMessage(await lang.text("quit.quit", self.user_id)).send(target=event, bot=bot)
            await matcher.finish()
        await lang.finish("quit.quit", self.user_id)

    async def finish(self, game_point: int = 100, rate: float = 1.0, success: bool = True) -> tuple[int, int]:
        """
        标记小游戏结束
        :param game_point: 本局的基础积分（不含时间系数）
        :param rate: 本玩法的 VimCoin 奖励倍率
        :param success: 本局是否成功
        :return: 挑战时间, 挑战分数
        """
        time = self.elapsed_seconds()
        point = max(0, round(game_point * get_time_rt(time)))
        await self.write_user_data(point, time, success)
        await self.gain_vimcoin(point, rate)
        return time, point

    async def get_input(
        self,
        message: str | UniMessage,
        checker: Optional[Callable[[str], bool]] = None,
        parser: Callable[[str], T] = lambda msg: msg,
        event: Optional[Event] = None,
        events: Optional[list[Event]] = None,
    ) -> T:
        return await prompt(message, self.user_id, checker, parser=parser, event=event, events=events)

    async def gain_vimcoin(self, point: int, rate: float) -> None:
        """按积分发放 VimCoin，并遵守单局上限与每日上限。"""
        reward = calculate_vimcoin_reward(point, rate)
        if reward <= 0:
            return
        awarded = await claim_daily_reward(self.user_id, reward)
        if awarded <= 0:
            await lang.send("gain_capped", self.user_id, format_vimcoin(config.minigame_daily_reward_cap))
            return
        await give_special_item(self.user_id, "vimcoin", awarded, {})
        if awarded < reward:
            await lang.send(
                "gain_partial",
                self.user_id,
                format_vimcoin(awarded),
                format_vimcoin(config.minigame_daily_reward_cap),
            )
            return
        await lang.send("gain", self.user_id, format_vimcoin(awarded))
