from nonebot.adapters import Bot, Event
from nonebot.params import Depends
from nonebot_plugin_alconna import (
    Alconna,
    Args,
    Arparma,
    Option,
    Subcommand,
    Target,
    UniMessage,
    get_message_id,
    get_target,
    on_alconna,
)
from nonebot_plugin_chat.config import config
from nonebot_plugin_chat.core.session import create_private_session, get_group_session_forced, get_session_directly
from nonebot_plugin_chat.models import ChatGroup, RuaData
from nonebot_plugin_chat.types import RuaAction
from nonebot_plugin_larkuser.utils.nickname import get_nickname
from nonebot_plugin_larkuser.utils.user import get_user
from nonebot_plugin_larkutils.group import get_group_id
from nonebot_plugin_larkutils.user import get_user_id, is_private_message
from nonebot_plugin_orm import get_session
from nonebot_plugin_ranking import WebRanking, generate_image, register
from nonebot_plugin_ranking.types import RankingData
from sqlalchemy import select

from ..lang import lang

alc = Alconna(
    "rua",
    Subcommand(
        "action",
        Args["target_index?", int],
        Option("--switch-only|-s"),
        Option("--rua-only|-r"),
    ),
    Args["target_index?", int],
    Subcommand("rank"),
)
matcher = on_alconna(alc)


RUA_ACTIONS: dict[int, RuaAction] = {
    1: RuaAction(name="poke", refusable=True, unlock_favorability=0.0),
    2: RuaAction(name="head", refusable=True, unlock_favorability=0.007),
    3: RuaAction(name="chin", refusable=False, unlock_favorability=0.051),
    4: RuaAction(name="cheek", refusable=False, unlock_favorability=0.051),
    5: RuaAction(name="hug", refusable=False, unlock_favorability=0.151),
    6: RuaAction(name="ears", refusable=True, unlock_favorability=0.300),
}


async def get_selected_action(user_id: str) -> RuaAction:
    async with get_session() as session:
        if (rua_data := await session.get(RuaData, {"user_id": user_id})) and rua_data.action_id in RUA_ACTIONS:
            return RUA_ACTIONS[rua_data.action_id]
        else:
            return RUA_ACTIONS[1]


async def increment_rua_count(user_id: str, *, is_private: bool = False) -> None:
    from ..utils.daily_stats import record_chat_rua

    async with get_session() as session:
        if (rua_data := await session.get(RuaData, {"user_id": user_id})) is None:
            rua_data = RuaData(user_id=user_id, action_id=1, count=1)
        else:
            rua_data.count += 1
        await session.merge(rua_data)
        await session.commit()
    await record_chat_rua(user_id, is_private=is_private)


async def _get_target(event: Event) -> Target:
    return get_target(event)


async def is_chat_group_enabled(group_id: str) -> bool:
    """检查群聊是否启用了 Chat 功能"""
    async with get_session() as session:
        return bool((chat_group := await session.get(ChatGroup, {"group_id": group_id})) and chat_group.enabled)


async def execute_rua(
    bot: Bot,
    event: Event,
    target: Target,
    group_id: str,
    user_id: str,
    action: RuaAction,
    is_private: bool = False,
) -> None:
    if not is_private and not await is_chat_group_enabled(group_id):
        # Chat 未启用的群：只允许「戳一戳」动作，使用随机默认回复（不请求 LLM）
        if action["name"] != "poke":
            await lang.finish("rua.chat_disabled_only_poke", user_id)
        await lang.send("rua.chat_disabled_replies", user_id)
        await increment_rua_count(user_id, is_private=is_private)
        return
    nickname = await get_nickname(user_id, bot, event)
    message_id = get_message_id(event)

    if is_private:
        try:
            session = get_session_directly(group_id)
        except KeyError:
            session = await create_private_session(group_id, target, bot)
    else:
        session = await get_group_session_forced(group_id, target, bot)

    session.set_target(target, bot)

    if session.is_napcat_bot():
        await session.processor.send_reaction(message_id, config.rua_reaction_config.pending)
    else:
        await lang.send(f"rua.actions.{action['name']}.received", user_id)

    await increment_rua_count(user_id, is_private=is_private)
    await session.handle_rua(nickname, user_id, action, message_id)


@matcher.assign("action")
async def _(
    bot: Bot,
    event: Event,
    arp: Arparma,
    target_index: int | None = None,
    target: Target = Depends(_get_target),
    group_id: str = get_group_id(),
    user_id: str = get_user_id(),
    is_private: bool = is_private_message(),
) -> None:
    # 无参数：显示动作列表
    if target_index is None:
        user = await get_user(user_id)
        selected_action = await get_selected_action(user_id)
        actions = []
        for action_id, action in RUA_ACTIONS.items():
            if user.get_fav() < action["unlock_favorability"]:
                continue
            if action["name"] == selected_action["name"]:
                actions.append(
                    await lang.text(
                        "rua.action_list_item",
                        user_id,
                        "*",
                        await lang.text(f"rua.actions.{action['name']}.name", user_id),
                    )
                )
            else:
                actions.append(
                    await lang.text(
                        "rua.action_list_item",
                        user_id,
                        action_id,
                        await lang.text(f"rua.actions.{action['name']}.name", user_id),
                    )
                )
        await lang.finish("rua.action_list", user_id, "\n".join(actions))

    # 有参数：切换/执行动作
    user = await get_user(user_id)
    try:
        target_action = RUA_ACTIONS[target_index]
    except KeyError:
        await lang.finish("rua.index_error", user_id)
    if user.get_fav() < target_action["unlock_favorability"]:
        await lang.finish("rua.favorability_error", user_id, target_action["unlock_favorability"], user.get_fav())

    switch_only = arp.find("action.switch-only")
    rua_only = arp.find("action.rua-only")

    if switch_only and rua_only:
        await matcher.finish("--switch-only 和 --rua-only 不能同时使用")

    if not rua_only:
        async with get_session() as session:
            if (rua_data := await session.get(RuaData, {"user_id": user_id})) is None:
                rua_data = RuaData(user_id=user_id, action_id=target_index)
            else:
                rua_data.action_id = target_index
            await session.merge(rua_data)
            await session.commit()
        await lang.send("rua.success", user_id, await lang.text(f"rua.actions.{target_action['name']}.name", user_id))

    if not switch_only:
        await execute_rua(bot, event, target, group_id, user_id, target_action, is_private)


async def get_rua_ranking_data() -> list[RankingData]:
    """按 rua 次数从高到低返回排行数据，供指令与 WebRanking 共用。"""
    async with get_session() as session:
        ranked_data = (await session.execute(select(RuaData).order_by(RuaData.count.desc()))).scalars().all()
    return [RankingData(user_id=data.user_id, data=data.count, info=None) for data in ranked_data if data.count > 0]


class RuaRanking(WebRanking):

    async def get_sorted_data(self, user_id: str) -> list[RankingData]:
        return await get_rua_ranking_data()


register(RuaRanking("rua", "rua.rank_title", lang))


@matcher.assign("rank")
async def _(user_id: str = get_user_id()) -> None:
    ranking_data = await get_rua_ranking_data()

    if not ranking_data:
        await lang.finish("rua.rank_no_data", user_id)

    image = await generate_image(ranking_data, user_id, await lang.text("rua.rank_title", user_id))
    await matcher.finish(UniMessage().image(raw=image, name="image.png"))


@matcher.assign("$main")
async def _(
    bot: Bot,
    event: Event,
    target_index: int | None = None,
    target: Target = Depends(_get_target),
    group_id: str = get_group_id(),
    user_id: str = get_user_id(),
    is_private: bool = is_private_message(),
) -> None:
    if target_index is not None:
        user = await get_user(user_id)
        try:
            target_action = RUA_ACTIONS[target_index]
        except KeyError:
            await lang.finish("rua.index_error", user_id)
        if user.get_fav() < target_action["unlock_favorability"]:
            await lang.finish("rua.favorability_error", user_id, target_action["unlock_favorability"], user.get_fav())
        await execute_rua(bot, event, target, group_id, user_id, target_action, is_private)
    else:
        selected_action = await get_selected_action(user_id)
        await execute_rua(bot, event, target, group_id, user_id, selected_action, is_private)
