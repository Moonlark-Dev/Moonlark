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

import random
from datetime import datetime
from typing import NoReturn, Optional, overload

from nonebot.adapters import Bot, Event
from nonebot.adapters.qq import Bot as QQBot
from nonebot_plugin_alconna import Button, UniMessage
from nonebot_plugin_htmlrender import md_to_pic

from nonebot_plugin_achievement.utils.unlock import unlock_achievement
from nonebot_plugin_larkuser import prompt
from nonebot_plugin_larkuser.exceptions import PromptTimeout
from nonebot_plugin_larkutils.command import get_command_prefix
from nonebot_plugin_larkutils.user import private_message
from nonebot_plugin_quick_math.__main__ import lang, quick_math
from nonebot_plugin_quick_math.config import config
from nonebot_plugin_quick_math.types import LevelMode, LevelModeString, ReplyType, QuestionData, ExtendReplyType
from nonebot_plugin_quick_math.utils.achievement import get_achievement_location, update_achievements_status
from nonebot_plugin_quick_math.utils.generator import get_difficulty_list, get_max_level
from nonebot_plugin_quick_math.utils.message import wait_answer
from nonebot_plugin_quick_math.utils.point import get_point
from nonebot_plugin_quick_math.utils.question import get_question
from nonebot_plugin_quick_math.utils.user import update_user_data


class QuickMathSession:
    def __init__(self, user_id: str, bot: Bot, qq_user_id: Optional[str] = None, event: Optional[Event] = None) -> None:
        self.user_id = user_id
        self.bot = bot
        self.qq_user_id = qq_user_id
        # 最新收到的事件，用于显式指定回复目标，避免 QQ 被动消息回复数量超限
        self.event = event
        # 接收 waiter 回传的最新事件
        self.events: list[Event] = []
        self.point = 0
        self.passed = 0
        self.total_answered = 0
        self.skipped_question = 0
        self.available_skip_count = 0
        self.respawned = False
        self.start_time = datetime.now()
        self.end_time = datetime.now()
        self.level: LevelMode = "random", 1

    async def send_lang(self, key: str, *args: object) -> None:
        """发送本地化文本；QQ 官方机器人下显式针对最新事件回复，避免被动消息回复数量超限。"""
        if isinstance(self.bot, QQBot):
            await UniMessage(await lang.text(key, self.user_id, *args)).send(target=self.event)
        else:
            await lang.send(key, self.user_id, *args)

    async def loop(self) -> NoReturn:
        while await self.send_question():
            await self.on_question_finished()
        await self.send_result()

    def set_max_level(self, max_level: int) -> LevelMode:
        # 上限跟随 GENERATOR_LIST，新增等级时无需再改这里
        self.level = self.level[0], min(get_max_level(), max(max_level, 1))
        return self.level

    def set_level_mode(self, level_mode: LevelModeString) -> LevelMode:
        self.level = level_mode, self.level[1]
        return self.level

    async def send_question(self) -> bool:
        image, question = await self.get_question()
        send_time = datetime.now()
        result = await wait_answer(question, image, self.user_id, self.events, enable_leave_command=False)
        if self.events:
            self.event = self.events[-1]
        return await self.process_answer_result(result, send_time, question)

    async def process_answer_result(self, result: ReplyType, send_time: datetime, question: QuestionData) -> bool:
        self.total_answered += 1
        if result == ReplyType.TIMEOUT or result == ReplyType.WRONG:
            return await self.on_wrong_answer()
        if result == ReplyType.SKIP and self.available_skip_count > self.skipped_question:
            await self.on_skip(question, send_time)
        elif result == ReplyType.RIGHT:
            await self.on_right_answer(question, send_time)
        return True

    async def on_right_answer(self, question: QuestionData, send_time: datetime) -> None:
        if question["level"] == 7:
            await unlock_achievement(get_achievement_location("calculus"), self.user_id)
        add_point = get_point(question, send_time)
        if self.level[1] > 1:
            add_point = int(add_point * 0.8)
        self.passed += 1
        self.point += add_point
        await self.send_lang("answer.right", add_point)

    @overload
    async def get_question(
        self,
        override_time_limitation: Optional[float] = False,
    ) -> tuple[UniMessage, QuestionData]: ...

    async def get_question(self, **kwargs) -> tuple[UniMessage, QuestionData]:
        message, question = await get_question(
            self.bot,
            self.get_level(),
            self.user_id,
            self.passed,
            self.point,
            self.available_skip_count,
            self.skipped_question,
            qq_user_id=self.qq_user_id,
            **kwargs,
        )
        if not isinstance(self.bot, QQBot):
            # 非 QQ 适配器没有 markdown 卡片：群聊里在题目图片最前面 @ 本题作答者，
            # 让群成员知道轮到谁答题（QQ 官方机器人由题目 markdown 内的标签负责）
            message = await self.prepend_answer_at(message)
        return message, question

    async def prepend_answer_at(self, message: UniMessage) -> UniMessage:
        """非 QQ 适配器下，群聊里在题目消息最前面追加 @ 答题者。

        私聊（或没有可用于判断的事件）无需 @，直接返回原消息。
        """
        if self.event is None or await private_message(self.event):
            return message
        return UniMessage().at(self.user_id) + message

    def get_level(self) -> int:
        if self.level[0] == "lock":
            return self.level[1]
        return random.choice(get_difficulty_list(self.level[1]))

    async def on_wrong_answer(self) -> bool:
        self.end_time = datetime.now()
        if self.point >= 400 and not self.respawned:
            return await self.ask_respawn()
        return False

    async def ask_respawn(self) -> bool:
        try:
            respawn: str = await prompt(
                await lang.text("main.respawn_prompt", self.user_id, self.point // 2),
                self.user_id,
                timeout=20,
                event=self.event,
                events=self.events,
                # 超时与 q 均视为放弃重生并返回 False 正常结算，
                # 避免 FinishedException 中断会话导致结算卡片不发送
                allow_quit=False,
                ignore_error_details=False,
            )
        except PromptTimeout:
            return False
        if self.events:
            self.event = self.events[-1]
        if respawn.startswith("y"):
            self.point -= self.point // 2
            self.respawned = True
            return True
        return False

    async def on_skip(self, question: QuestionData, send_time: datetime) -> None:
        self.skipped_question += 1
        self.point += get_point(question, send_time) // 2
        await self.send_lang("main.skipped")

    async def on_question_finished(self) -> None:
        if (
            self.level[0] != "lock"
            and self.passed % config.qm_change_max_level_count == 0
            and self.level[1] != get_max_level()
        ):
            self.set_max_level(self.level[1] + 1)
        if self.point >= 200 * self.available_skip_count:
            self.available_skip_count += 1

    async def update_achievement(self) -> None:
        await update_achievements_status(
            self.user_id,
            self.passed,
            self.point,
            self.passed / self.total_answered,
            self.skipped_question,
        )

    async def send_result(self) -> NoReturn:
        if isinstance(self.bot, QQBot):
            message = await self.get_result_message()
            if message is None:
                await quick_math.finish()
            await message.send(target=self.event, bot=self.bot)
            await quick_math.finish()
        else:
            image = await self.get_result_image()
            if image:
                await quick_math.finish(UniMessage().image(raw=image))
            else:
                await quick_math.finish()

    async def get_result_text(self) -> Optional[str]:
        if self.passed == 0:
            return None
        total_seconds = (self.end_time - self.start_time).total_seconds()
        diff, record = await update_user_data(self.user_id, self.point)
        await self.update_achievement()
        return await lang.text(
            "main.checkout",
            self.user_id,
            self.passed,
            int(total_seconds // 60),
            total_seconds % 60,
            self.point,
            self.skipped_question,
            total_seconds / self.passed,
            self.point / self.passed,
            self.point / total_seconds,
            self.passed / self.total_answered * 100,
            record,
            self.point,
            diff,
        )

    async def get_result_image(self) -> Optional[bytes]:
        if (text := await self.get_result_text()) is None:
            return None
        return await md_to_pic(text)

    async def get_result_message(self) -> Optional[UniMessage]:
        """获取 QQ 官方机器人的 markdown 结算卡片（附带“再来一局”按钮）。"""
        if (text := await self.get_result_text()) is None:
            return None
        return (
            UniMessage()
            .style(text, "markdown")
            .keyboard(
                Button(
                    "enter",
                    await lang.text("button.restart", self.user_id),
                    text=f"{get_command_prefix()}qm",
                ),
            )
        )


class QuickMathZenSession(QuickMathSession):
    def __init__(
        self,
        user_id: str,
        difficulty: int,
        bot: Bot,
        qq_user_id: Optional[str] = None,
        event: Optional[Event] = None,
    ) -> None:
        super().__init__(user_id, bot, qq_user_id, event)
        self.set_level_mode("lock")
        self.set_max_level(difficulty)

    async def get_question(self) -> tuple[UniMessage, QuestionData]:
        return await super().get_question(override_time_limitation=300, enable_leave_button=True)

    async def send_question(self) -> bool:
        image, question = await self.get_question()
        send_time = datetime.now()
        result = await wait_answer(
            question,
            image.text(text=await lang.text("main.zen_mode", self.user_id)),
            self.user_id,
            self.events,
            enable_leave_command=True,
        )
        if self.events:
            self.event = self.events[-1]
        if result == ExtendReplyType.LEAVE:
            self.point = int(self.point * 0.75)
            return False
        return await self.process_answer_result(result, send_time, question)


class QuickMathPvpSession(QuickMathSession):
    """PvP 对战模式下的单人会话。

    与普通模式的区别：

    - 难度升级周期按参与人数计算（每名玩家答对 ``cycle_count`` 题后升级，
      默认取房间人数 × 普通模式升级周期），而非写死的固定值；
    - 答错/超时后不可复活，直接淘汰；
    - 题目的等级、限时缩短与跳过次数均按玩家独立计算。

    题目开头 @ 作答者的行为与普通模式一致，由 :class:`QuickMathSession` 负责：
    QQ 官方机器人在 markdown 卡片开头使用 ``<qqbot-at-user>`` 标签，
    其余适配器在题目图片前追加 At 段。
    """

    def __init__(
        self,
        user_id: str,
        bot: Bot,
        qq_user_id: Optional[str] = None,
        event: Optional[Event] = None,
        cycle_count: Optional[int] = None,
    ) -> None:
        super().__init__(user_id, bot, qq_user_id, event)
        # 升级周期按房间人数计算，由房间在开局时传入；未传入时退化为普通模式周期
        self.cycle_count = cycle_count if cycle_count is not None else config.qm_change_max_level_count

    async def send_lang(self, key: str, *args: object) -> None:
        """针对玩家本人最新事件发送本地化文本（不经过 matcher，适配 PvP 群聊场景）。"""
        text = await lang.text(key, self.user_id, *args)
        await UniMessage(text).send(target=self.event, bot=self.bot)

    async def on_wrong_answer(self) -> bool:
        # PvP 模式不可复活：最终答错/超时即淘汰
        self.end_time = datetime.now()
        return False

    async def on_question_finished(self) -> None:
        if self.level[0] != "lock" and self.passed % self.cycle_count == 0 and self.level[1] != get_max_level():
            self.set_max_level(self.level[1] + 1)
        if self.point >= 200 * self.available_skip_count:
            self.available_skip_count += 1
