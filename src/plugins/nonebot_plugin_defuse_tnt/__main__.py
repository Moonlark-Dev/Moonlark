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

import math
from nonebot.adapters import Bot, Event
from nonebot_plugin_alconna import Alconna, on_alconna
import random
from nonebot_plugin_larkuser import prompt
from nonebot.log import logger
from nonebot_plugin_larkutils import LatestEvent, get_user_id
from nonebot_plugin_alconna import UniMessage
from nonebot_plugin_render import render_template
import re
from .utils import get_result_dict
from .lang import lang
from nonebot_plugin_minigame_api import create_minigame_session

alc = Alconna("defuse-tnt")
matcher = on_alconna(alc)


@matcher.assign("$main")
async def _(bot: Bot, event: Event, user_id: str = get_user_id()) -> None:
    answer = [random.randint(1, 9) for i in range(3)]
    logger.debug(f"Defuse TNT Answer: {answer}")
    r = 6
    history = []
    session = await create_minigame_session(user_id, "defuse-tnt")
    # 连续猜测时始终回复用户最新消息，避免 QQ 官方被动回复次数超限
    tracker = LatestEvent(event, bot)
    while r >= 0:
        image = await render_template(
            "defuseTNT.html.jinja",
            await lang.text("template.main_title", user_id),
            user_id,
            {
                "title": await lang.text("template.title", user_id),
                "tip": await lang.text("template.tip", user_id, r),
                "th": {
                    "password": await lang.text("thead.password", user_id),
                    "result": await lang.text("thead.result", user_id),
                    "wrong": await lang.text("thead.wrong", user_id),
                    "pos": await lang.text("thead.pos", user_id),
                    "more": await lang.text("thead.more", user_id),
                },
                "history": [{"password": item, "result": get_result_dict(item, answer)} for item in history],
            },
        )
        events: list[Event] = []
        password = await prompt(
            UniMessage.image(raw=image),
            user_id,
            checker=lambda msg: len([int(c) for c in list(msg) if re.match("[1-9]", c)]) == 3,
            parser=lambda msg: [int(c) for c in list(msg) if re.match("[1-9]", c)],
            event=tracker.event,
            events=events,
        )
        tracker.update(events[-1] if events else None)
        if len(password) != 3:
            continue
        if password == answer:
            t, p = await session.finish(40 ** ((r + 5) / 2), 0.8)
            await tracker.send(await lang.text("result.success", user_id, r, 6, t, p), at_sender=True)
            await matcher.finish()
        else:
            history.append(password)
            r -= 1
    # 拆弹失败：记录游玩时长，但不计成功、不发放奖励
    await session.finish(0, 0.8, success=False)
    await tracker.send(await lang.text("result.failed", user_id, answer), at_sender=True)
    await matcher.finish()
