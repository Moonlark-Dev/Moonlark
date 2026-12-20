import time
from datetime import datetime
from types import SimpleNamespace

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot_plugin_alconna import Alconna, Args, Option, UniMessage, get_target, on_alconna
from nonebot_plugin_items.base.gift import GiftItem
from nonebot_plugin_larkuser import get_nickname, get_user, patch_matcher
from nonebot_plugin_larkutils.group import get_group_id
from nonebot_plugin_larkutils.user import get_user_id, is_private_message

from ..__main__ import lang
from ..item import BagItem
from ..utils.item import get_bag_items, get_bag_item

present = on_alconna(Alconna("present", Args["index?", int], Option("--count|-c", Args["count", int, 1])))
patch_matcher(present)

_present_cooldown: dict[str, float] = {}
PROACTIVE_COOLDOWN_SECONDS = 1800


async def _list_gifts(user_id: str) -> None:
    items = await get_bag_items(user_id)
    gift_items = [(it.index, it.stack) for it in items if isinstance(it.stack.item, GiftItem)]

    lines = [await lang.text("present.list_title", user_id)]
    if not gift_items:
        lines.append(await lang.text("present.list_empty", user_id))
    else:
        for idx, stack in gift_items:
            name = await stack.getName()
            lines.append(await lang.text("present.list_item", user_id, idx, name, stack.count))

    await present.finish("\n".join(lines))


async def _trigger_gift_response(
    bot: Bot,
    event: Event,
    user_id: str,
    group_id: str,
    is_private: bool,
    gift_item: GiftItem,
    item_name: str,
) -> None:
    try:
        from nonebot_plugin_chat.core.session import (
            create_private_session,
            get_session_directly,
            get_group_session_forced,
        )

        nickname = await get_nickname(user_id, bot, event)
        mock_stack = SimpleNamespace(user_id=user_id, count=1, data={})
        gift_prompt = await gift_item.getGiftPrompt(mock_stack, nickname)

        # 私聊：直接在当前会话推送事件
        if is_private:
            target = get_target(event, bot)
            session = await create_private_session(group_id, target, bot)
            await session.add_event(gift_prompt, trigger_mode="all")
            return

        # 群聊且已启用 chat：直接在当前会话推送事件
        try:
            session = get_session_directly(group_id)
            await session.add_event(gift_prompt, trigger_mode="all")
            return
        except KeyError:
            pass

        # 群聊且未启用 chat：发起主动私聊
        await _send_proactive_gift(bot, user_id, nickname, item_name)

    except Exception as e:
        logger.exception("触发礼物回复失败")


async def _send_proactive_gift(bot: Bot, user_id: str, nickname: str, item_name: str) -> None:
    from nonebot_plugin_chat.models import PrivateChatSession
    from nonebot_plugin_chat.core.proactive_chat import build_proactive_target
    from nonebot_plugin_chat.core.session import create_private_session
    from nonebot_plugin_orm import get_session
    from sqlalchemy import select

    async with get_session() as db_session:
        result = await db_session.execute(select(PrivateChatSession).where(PrivateChatSession.user_id == user_id))
        chat_session = result.scalar_one_or_none()

    if not chat_session or not chat_session.session_key:
        logger.warning(f"用户 {user_id} 无私聊会话记录，无法发送主动礼物消息")
        return

    now = time.time()
    last_time = _present_cooldown.get(user_id)
    in_cooldown = last_time is not None and (now - last_time) < PROACTIVE_COOLDOWN_SECONDS

    adapter_name = bot.adapter.get_name()
    target = build_proactive_target(chat_session, adapter_name)
    session = await create_private_session(chat_session.session_key, target, bot)
    # 会话已存在时会复用旧 target，其中 source 是上一次被动回复的消息 id；
    # 主动礼物私聊必须用主动消息，显式切到新建的 target。
    session.set_target(target, bot)

    gift_prompt = f"{nickname} 送给你 {item_name}"

    if in_cooldown:
        await session.add_event(gift_prompt, trigger_mode="none")
        logger.info(f"礼物主动私聊冷却中，仅推送事件: user={user_id}, gift={item_name}")
    else:
        await session.add_event(gift_prompt, trigger_mode="all")
        _present_cooldown[user_id] = now
        logger.info(f"礼物主动私聊触发回复: user={user_id}, gift={item_name}")


@present.handle()
async def _(
    bot: Bot,
    event: Event,
    index: int | None = None,
    count: int = 1,
    user_id: str = get_user_id(),
    is_private: bool = is_private_message(),
    group_id: str = get_group_id(),
) -> None:
    if index is None:
        await _list_gifts(user_id)
        return
    if count <= 0:
        await lang.finish("present.invalid_count", user_id)

    try:
        item = await get_bag_item(user_id, index)
    except IndexError:
        await lang.finish("show.index_error", user_id)

    if not isinstance(item.stack.item, GiftItem):
        await item.unlock_item()
        await lang.finish("present.not_gift", user_id)

    if count > item.stack.count:
        await item.unlock_item()
        await lang.finish("present.not_enough", user_id, item.stack.count)

    gift_item: GiftItem = item.stack.item
    item_name = await item.stack.getName()

    user = await get_user(user_id, writable=True)

    # 部分礼物有每日赠送上限：蛋糕每天 1 个，商城礼物六种共享每天 1 件
    daily_limit = gift_item.daily_gift_limit
    if daily_limit:
        today = datetime.now().strftime("%Y-%m-%d")
        gift_group = gift_item.daily_gift_group or str(gift_item.getLocation().getItemID())
        config_key = f"daily_gift_{gift_group}"
        last_gifted_date = user.get_config_key(config_key)
        if last_gifted_date == today:
            await item.unlock_item()
            await lang.finish("present.daily_limited_today", user_id, daily_limit)
        if count > daily_limit:
            await item.unlock_item()
            await lang.finish("present.daily_limit", user_id, daily_limit)
        await user.set_config_key(config_key, today)

    fav_increase = gift_item.fav_value * count
    await user.add_fav(fav_increase)

    item.stack.count -= count
    await item.on_delete()

    await _trigger_gift_response(bot, event, user_id, group_id, is_private, gift_item, item_name)

    await lang.finish("present.success", user_id, item_name, count, round(fav_increase * 1000, 2))
