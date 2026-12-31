import copy
import random
from nonebot import on_message
from nonebot.rule import to_me
from nonebot_plugin_larklang import LangHelper
from nonebot_plugin_larkuser import get_user
from nonebot_plugin_larkutils import get_user_id
from nonebot.adapters import Event
from nonebot_plugin_larkutils.group import get_group_id
from nonebot_plugin_schedule.utils import complete_schedule

lang = LangHelper()


from datetime import datetime
from typing import Literal, cast
from typing_extensions import TypedDict


def get_current_time_segment_name() -> Literal["morning", "afternoon", "night", "midnight"]:
    current_hour = datetime.now().hour
    if 5 <= current_hour < 12:
        return "morning"
    if 12 <= current_hour < 18:
        return "afternoon"
    if 18 <= current_hour < 24 or current_hour <= 2:
        return "night"
    return "midnight"


GreetingKey = Literal["morning", "afternoon", "night"]
GreetingCountKey = Literal["morning_count", "afternoon_count", "night_count"]

# 每个时段第一次成功打招呼的好感度奖励（展示值 +0.1，三个时段合计最多 +0.3/天）。
# 一天里真正的主线是签到（+1）和 chat 评价（最多 +1），打招呼只是零头。
AT_GREETING_FAV = 0.0001


class AtGreetingsData(TypedDict):
    updated_day: int
    morning: bool
    morning_count: int
    afternoon: bool
    afternoon_count: int
    night: bool
    night_count: int


class AtData(TypedDict):
    count: int
    greetings: AtGreetingsData


DEFAULT_AT_GREETINGS: AtGreetingsData = {
    "updated_day": 0,
    "morning": False,
    "morning_count": 0,
    "afternoon": False,
    "afternoon_count": 0,
    "night": False,
    "night_count": 0,
}

from nonebot_plugin_chat.utils.group import enabled_group as is_chat_enabled


@on_message(rule=to_me(), block=False, priority=90).handle()
async def _(event: Event, user_id: str = get_user_id(), session_id: str = get_group_id()) -> None:
    if event.get_plaintext():
        return
    # enabled_group 是协程：漏掉 await 会拿到一个恒为真的协程对象，@Bot 将永远不回复
    if await is_chat_enabled(event, session_id):
        return
    await complete_schedule(user_id, "at")
    user = await get_user(user_id, writable=True)
    fav = user.get_fav()
    if fav < 0.007 or not user.is_registered():
        await lang.finish("at.unregistered", user_id)
    at_data: AtData = user.get_config_key("at_data", {"count": 0, "greetings": copy.deepcopy(DEFAULT_AT_GREETINGS)})
    if (day := datetime.now().day) != at_data["greetings"]["updated_day"]:
        at_data["greetings"] = copy.deepcopy(DEFAULT_AT_GREETINGS)
        at_data["greetings"]["updated_day"] = day
    time_segment_name = get_current_time_segment_name()
    if time_segment_name != "midnight":
        at_data["greetings"][cast("GreetingCountKey", f"{time_segment_name}_count")] += 1
    at_data["count"] += 1
    if fav <= 0.007:
        await lang.send("at.unregistered", user_id)
    elif time_segment_name == "midnight":
        await lang.send("at.special.midnight", user_id)
    elif random.random() <= 0.05 or (  # nosec B311
        at_data["greetings"][cast("GreetingCountKey", f"{time_segment_name}_count")] == 20
        and not at_data["greetings"][cast("GreetingKey", time_segment_name)]
    ):
        await lang.send(f"at.special.{time_segment_name}", user_id)
        if not at_data["greetings"][cast("GreetingKey", time_segment_name)]:
            at_data["greetings"][cast("GreetingKey", time_segment_name)] = True
            await user.add_fav(AT_GREETING_FAV)
    elif (
        at_data["greetings"][cast("GreetingCountKey", f"{time_segment_name}_count")] >= 20
        and random.random() <= 0.05  # nosec B311
    ):
        await lang.send("at.busy", user_id)
    else:
        await lang.send("at.normal", user_id)
    await user.set_config_key("at_data", at_data)
