import asyncio
import base64
import math
import random
from datetime import date
from typing import Any, Optional

import httpx
from nonebot import logger, on_type
from nonebot.adapters import Bot, Event
from nonebot.adapters.qq.bot import Bot as QQBot
from nonebot.adapters.qq.event import C2CMessageCreateEvent, InteractionCreateEvent
from nonebot.adapters.qq.message import Message
from nonebot.exception import FinishedException
from nonebot.matcher import Matcher
from nonebot_plugin_alconna import Alconna, Args, Subcommand, UniMessage, on_alconna
from nonebot_plugin_bag.models import Bag
from nonebot_plugin_bag.utils.bag import give_item
from nonebot_plugin_buff import get_bad_luck_multiplier
from nonebot_plugin_email.utils.unread import get_unread_email_count
from nonebot_plugin_items.utils.get import get_item
from nonebot_plugin_items.utils.string import get_location_by_id
from nonebot_plugin_items.registry.registry import ResourceLocation
from nonebot_plugin_larksetu import get_image_id, get_landscape_image
from nonebot_plugin_larkuser import get_user, MoonlarkUser
from nonebot_plugin_broadcast import has_new_update
from nonebot_plugin_larkuser.utils.matcher import patch_matcher
from nonebot_plugin_alconna import Button
from nonebot_plugin_larkuser.utils.waiter import PromptRetryTooMuch, PromptTimeout, prompt
from nonebot_plugin_larkutils.command import get_command_prefix
from nonebot_plugin_larkutils import create_image_markdown, get_user_id
from nonebot_plugin_larkutils.jrrp import get_luck_value
from nonebot_plugin_orm import AsyncSession, get_session
from nonebot_plugin_render.render import render_template
from sqlalchemy import func, select
from sqlalchemy.exc import NoResultFound

from .config import config
from .lang import lang
from .models import SignData

alc = Alconna(
    "签到",
    Subcommand("auto", Args["action?", ["on", "off", "limit"]], Args["limit?", int]),
)
sign = on_alconna(alc, aliases={"签到", "sign"})
patch_matcher(sign)

# 全局锁，保护 SignData 数据操作
_global_sign_lock = asyncio.Lock()

# 自动签到券物品 ID 与连续签到奖励周期（天）
AUTO_SIGN_TICKET_ID = "moonlark:auto_sign_ticket"
AUTO_SIGN_TICKET_REWARD_DAYS = 5

# 签到 VimCoin 公式中连续签到天数的封顶值
SIGN_VIM_DAY_CAP = 15

# 每日签到的好感度奖励（展示值 +1）。补签按漏签天数补发同样的数量，
# 与 chat 提示词「每 1 点增长代表一次日常互动」对齐；霉运 buff 另行减半。
SIGN_FAV_PER_DAY = 0.001

# 签到 VimCoin / 经验公式使用的固定好感度因子。
# 好感度可以靠 VimCoin 买礼物提升，若签到收入又随好感度上升，就会形成
# 「好感度↑ → 签到 VimCoin/经验↑ → 更多礼物/更高等级 → 好感度↑」的长期正反馈。
# 因此公式不再读取用户好感度，固定使用旧公式的下限 0.1（展示值 100，知心相伴）：
# 展示值 ≤100 的用户数值与旧版完全一致，只有更高好感度的用户失去额外加成。
SIGN_FAV_BASELINE = 0.1

# 新用户签到福利：前 SIGN_NEW_USER_BONUS_TIMES 次使用签到（按累计签到次数算，不受断签影响），
# 每次额外获得 SIGN_NEW_USER_BONUS_VIM VimCoin。此前已经注册但从未签到的用户同样算新用户。
SIGN_NEW_USER_BONUS_TIMES = 3
SIGN_NEW_USER_BONUS_VIM = 100

# 补签的 VimCoin 回收率：只补 1 天可收回 50%，补满 15 天只能收回 10%，中间线性递减。
# 补签费用 = 补签奖励的期望值 / 回收率，因此补的天数越多，花掉的 VimCoin 越亏。
# 注意：补签只允许漏签 14 天以内（距上次签到 15 天），因此实际最高回收率约 12.9%，
# 若以后放宽到补 15 天，正好落在 10%。
RESIGN_RECOVERY_RATE_AT_1_DAY = 0.5
RESIGN_RECOVERY_RATE_AT_15_DAYS = 0.1
RESIGN_RECOVERY_CURVE_DAYS = 15


def get_auto_sign_ticket_location() -> ResourceLocation:
    return get_location_by_id(AUTO_SIGN_TICKET_ID)


async def get_auto_sign_ticket_count(user_id: str) -> int:
    """获取用户背包中自动签到券的数量"""
    async with get_session() as session:
        count = await session.scalar(
            select(func.sum(Bag.count)).where(
                Bag.user_id == user_id,
                Bag.item_id == AUTO_SIGN_TICKET_ID,
            ),
        )
    return count or 0


async def _get_luck(user_id: str) -> str:
    value = await get_luck_value(user_id)
    if 80 < value:
        return "a"
    elif 60 < value <= 80:
        return "b"
    elif 40 < value <= 60:
        return "c"
    elif 20 < value <= 40:
        return "d"
    elif 0 < value <= 20:
        return "e"
    else:
        return "f"


async def _get_sign_data(session: AsyncSession, user_id: str) -> SignData:
    try:
        return await session.get_one(SignData, {"user_id": user_id})
    except NoResultFound:
        session.add(SignData(user_id=user_id))
        await session.commit()
        return await _get_sign_data(session, user_id)


async def _get_hitokoto(user_id: str) -> str:
    try:
        if (count := await get_unread_email_count(user_id)) > 0:
            return await lang.text("image.email_unread", user_id, count)
        async with httpx.AsyncClient() as client:
            response = await client.get(config.hitokoto_api)
        if response.status_code == 200:
            return response.json()["hitokoto"]
        return await lang.text("image.hitokoto", user_id)
    except Exception as e:
        logger.exception(e)
        return await lang.text("image.hitokoto", user_id)


async def _calc_sign_exp(user_id: str, sign_days: int) -> dict:
    """计算并增加签到经验值。返回 (text, origin, add, now)。"""
    user = await get_user(user_id, writable=True)
    level = user.get_level()
    origin_exp = user.get_experience()
    exp = round(random.random() * level / 2 * SIGN_FAV_BASELINE * min(sign_days + 1, 15) + 1)  # nosec B311
    if level <= 4:
        exp = round(exp * 1.3)
    await user.add_experience(exp)
    return {
        "text": await lang.text("image.exp", user_id),
        "now": user.get_experience(),
        "add": exp,
        "origin": origin_exp,
    }


def _sign_vim_formula(level: int, sign_days: int, roll: float, luck_roll: float) -> float:
    """签到 VimCoin 公式；两处随机数由调用方给出，便于用期望值估算补签花费。

    旧公式对等级 / 好感度取四次方根，高等级玩家的签到收入约为新玩家的 7 倍
    （生产数据：L25 约 121vi/天，L1 约 18vi/天）。这里改为六次方根并把系数随之
    调大，压缩收入曲线：新玩家略升到约 23vi/天，L25 连续 15 天约 57vi/天；
    同时给 L0 固定的约 19vi/天兜底。

    公式只使用等级与连续签到天数，不再读取好感度（见 SIGN_FAV_BASELINE），
    避免「高好感度 → 更高签到收入 → 更多礼物 → 更高好感度」的长期正反馈。
    """
    return round(
        1
        + 36
        * math.pow(
            (1000 + roll) * level * SIGN_FAV_BASELINE / 5 * min(sign_days, SIGN_VIM_DAY_CAP) / 8 + 1,
            1 / 6,
        )
        * luck_roll,
        1,
    )


def _expected_sign_vim(level: int, sign_days: int) -> float:
    """签到 VimCoin 的期望值：两处随机数都取 (0, 1) 的期望 0.5"""
    return _sign_vim_formula(level, sign_days, 0.5, 0.5)


async def _calc_sign_vim(user_id: str, sign_days: int, bonus: float = 0.0) -> dict:
    """计算并增加签到虚拟币。返回 (text, origin, add, now)。

    bonus 是固定额外奖励（新用户福利），不参与随机公式、也不受霉运 buff 影响；
    它单独记在 ``bonus`` 字段里，并计入 ``add``（``add`` 始终等于本次实际入账总和）。
    """
    user = await get_user(user_id, writable=True)
    origin = user.get_vimcoin()
    roll = random.random()  # nosec B311
    luck_roll = random.random()  # nosec B311
    vim = _sign_vim_formula(user.get_level(), sign_days, roll, luck_roll)
    # 霉运 buff：签到获得的 VimCoin 按层数减半
    vim = round(vim * await get_bad_luck_multiplier(user_id), 1)
    await user.add_vimcoin(vim)
    if bonus > 0:
        await user.add_vimcoin(bonus)
    return {
        "text": await lang.text("image.vim", user_id),
        "add": round(vim + bonus, 1),
        "formula": vim,
        "bonus": round(bonus, 1),
        "origin": round(origin, 1),
        "now": round(user.get_vimcoin(), 1),
    }


def _display_number(value: float) -> float | int:
    """展示用数字：整数时去掉小数部分，避免 `+1` 变成 `+1.0`"""
    return int(value) if float(value).is_integer() else round(value, 2)


async def _calc_sign_fav(user_id: str) -> dict:
    """计算并增加签到好感度。返回 (text, origin, add, now)。"""
    user = await get_user(user_id, writable=True)
    origin = user.get_display_fav()
    # 霉运 buff：签到获得的好感度按层数减半
    fav = SIGN_FAV_PER_DAY * await get_bad_luck_multiplier(user_id)
    await user.add_fav(fav)
    return {
        "text": await lang.text("image.fav", user_id),
        "add": _display_number(fav * 1000),
        "now": user.get_display_fav(),
        "origin": origin,
    }


def get_resign_recovery_rate(missed_days: int) -> float:
    """补签的 VimCoin 回收率：补 1 天收回 50%，线性降到补 15 天的 10%"""
    if missed_days <= 1:
        return RESIGN_RECOVERY_RATE_AT_1_DAY
    step = (RESIGN_RECOVERY_RATE_AT_1_DAY - RESIGN_RECOVERY_RATE_AT_15_DAYS) / (RESIGN_RECOVERY_CURVE_DAYS - 1)
    return max(RESIGN_RECOVERY_RATE_AT_15_DAYS, RESIGN_RECOVERY_RATE_AT_1_DAY - step * (missed_days - 1))


def get_resign_cost(user: MoonlarkUser, missed_days: int) -> int:
    """补签需要花费的 VimCoin

    补签会逐天发放第 1 天到第 missed_days 天档位的签到奖励，这里用同一公式的期望值
    估算补签收益，再按回收率折算成费用：补 1 天只能收回 50%，补 15 天只能收回 10%。
    霉运 buff 只降低实际收益、不计入费用，因此受霉运影响时实际回收率会更低。
    """
    level = user.get_level()
    expected_vim = sum(_expected_sign_vim(level, day) for day in range(1, missed_days + 1))
    return max(1, round(expected_vim / get_resign_recovery_rate(missed_days)))


async def _is_user_signed(user_id: str) -> bool:
    async with get_session() as session:
        data = await _get_sign_data(session, user_id)
        return (date.today() - data.last_sign).days < 1


async def _give_auto_sign_tickets(user_id: str, count: int) -> None:
    """向用户发放自动签到券"""
    item = await get_item(get_auto_sign_ticket_location(), user_id, count, {})
    await give_item(user_id, item)


async def perform_sign(
    user_id: str,
    missed_days: int = 0,
    auto: bool = False,
    resign_cost: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """执行签到：更新 SignData 并按正常流程发放奖励（不包含补签询问与结果渲染）

    Args:
        user_id (str): 用户 ID
        missed_days (int, optional): 补签天数，仅普通签到的补签流程会传入. Defaults to 0.
        auto (bool, optional): 是否为自动签到（累计自动签到数据）. Defaults to False.
        resign_cost (int, optional): 补签询问时报给用户的价格；省略时按当前用户状态计算.

    Returns:
        Optional[dict[str, Any]]: 签到结果；当天已签到时返回 None
    """
    do_resign = missed_days > 0

    # ====== 全局锁保护——操作 SignData 表 ======
    async with _global_sign_lock:
        async with get_session() as session:
            sd = await _get_sign_data(session, user_id)
            days_since = (date.today() - sd.last_sign).days
            if days_since < 1:
                return None

            # 补签先扣费；余额不足时按未补签处理（重置连续签到）
            if do_resign and days_since > 1:
                user = await get_user(user_id, writable=True)
                if resign_cost is None:
                    resign_cost = get_resign_cost(user, missed_days)
                if not await user.use_vimcoin(resign_cost):
                    do_resign = False
            else:
                do_resign = False

            # 计算新签到天数
            if days_since == 1:
                sd.sign_days += 1
            elif do_resign:
                sd.sign_days += missed_days + 1  # 补签天数 + 当天
            else:
                sd.sign_days = 1
            final_sign_days = sd.sign_days

            # 自动签到计数
            if auto:
                sd.auto_count += 1
                sd.auto_used += 1

            # 累计签到次数：新用户福利按「使用签到的次数」发放，不受断签/补签影响
            sd.total_sign_count += 1
            total_sign_count = sd.total_sign_count

            # 排名（基于当前已签到人数）
            signed_today = (
                (await session.execute(select(SignData.user_id).where(SignData.last_sign == date.today())))
                .scalars()
                .all()
            )
            rank = len(signed_today) + 1

            sd.last_sign = date.today()
            await session.commit()

    # ====== 当天奖励（用户数据，不涉及 SignData 锁） ======
    # 新用户福利：前 3 次使用签到每次额外奖励固定数量的 VimCoin
    bonus_vim = SIGN_NEW_USER_BONUS_VIM if total_sign_count <= SIGN_NEW_USER_BONUS_TIMES else 0
    exp = await _calc_sign_exp(user_id, final_sign_days)
    vim = await _calc_sign_vim(user_id, final_sign_days, bonus_vim)
    fav = await _calc_sign_fav(user_id)

    # ====== 补签奖励：逐天累加 ======
    resign_result = None
    if do_resign:
        got_vim = 0.0
        got_exp = 0
        for offset in range(missed_days):
            day_count = offset + 1  # 第一天从 1 开始计
            got_vim += (await _calc_sign_vim(user_id, day_count))["add"]
            got_exp += (await _calc_sign_exp(user_id, day_count))["add"]
        user = await get_user(user_id, writable=True)
        await user.add_fav(SIGN_FAV_PER_DAY * missed_days * await get_bad_luck_multiplier(user_id))
        resign_result = {"days": missed_days, "vim": round(got_vim, 1), "exp": got_exp, "cost": resign_cost or 0}

    # ====== 连续签到奖励：每连续签到 5 天奖励一张自动签到券 ======
    ticket_gained = 0
    if final_sign_days % AUTO_SIGN_TICKET_REWARD_DAYS == 0:
        ticket_gained = 1
        await _give_auto_sign_tickets(user_id, ticket_gained)

    return {
        "sign_days": final_sign_days,
        "rank": rank,
        "exp": exp,
        "vim": vim,
        "fav": fav,
        "ticket_gained": ticket_gained,
        "resign": resign_result,
        "total_sign_count": total_sign_count,
    }


def _keyboard_row(button_count: int) -> Optional[int]:
    """签到结果键盘每行的按钮数：按钮超过 3 个时分两行显示（5 个时 3+2）

    QQ 官方机器人把 4~5 个按钮塞在同一行时标签会被截断，按两行排布后每行
    最多 3 个按钮；3 个及以下按钮保持单行，返回 None 交给适配器默认处理。
    """
    return math.ceil(button_count / 2) if button_count > 3 else None


class SignHandler:
    """签到处理类：数据操作与渲染分离"""

    def __init__(self, user_id: str, bot: Bot, event: Event, matcher: Matcher) -> None:
        self.user_id = user_id
        self.bot = bot
        self.event = event
        self._result: Optional[dict[str, Any]] = None
        self.matcher = matcher
        self._do_resign: bool = False
        self._missed_days: int = 0
        self._templates: dict = {}
        self._bg_kwargs: dict = {}
        # 头图来自 setu 时的缓存 ID，用于在键盘上提供「查看原图」按钮
        self._setu_image_id: Optional[str] = None

    async def process_data(self) -> None:
        """收集信息并操作数据（SignData 表操作由全局锁保护）"""

        # ====== Phase 1: 预检查 ======
        if await _is_user_signed(self.user_id):
            return

        # ====== Phase 2: 判断补签（涉及用户交互，不可放锁内） ======
        async with get_session() as session:
            data = await _get_sign_data(session, self.user_id)
        days_since = (date.today() - data.last_sign).days
        self._do_resign = False
        self._missed_days = 0
        needed = 0
        if days_since > 1:
            self._missed_days = days_since - 1
            if self._missed_days < 15:
                user = await get_user(self.user_id)
                needed = get_resign_cost(user, self._missed_days)
                if await user.has_vimcoin(needed):
                    try:
                        self._do_resign = await prompt(
                            await self.build_resign_prompt(needed),
                            self.user_id,
                            retry=1,
                            parser=lambda message: not message.lower().startswith("n"),
                            ignore_error_details=False,
                            allow_quit=False,
                        )
                    except (PromptTimeout, PromptRetryTooMuch):
                        pass

        # ====== Phase 3+4: 签到数据操作与奖励发放 ======
        self._result = await perform_sign(
            self.user_id,
            self._missed_days if self._do_resign else 0,
            resign_cost=needed if self._do_resign else None,
        )
        if self._result is not None and (resign := self._result["resign"]):
            await lang.send(
                "resign.success",
                self.user_id,
                resign["days"],
                resign["vim"],
                resign["exp"],
            )

    async def build_resign_prompt(self, needed: int) -> str | UniMessage:
        """构建补签询问消息：QQ 官方机器人使用 markdown 与键盘按钮，其余平台保持文本 [y/n]。"""
        if isinstance(self.bot, QQBot):
            return (
                UniMessage()
                .style(
                    await lang.text("resign.prompt_markdown", self.user_id, self._missed_days, needed),
                    "markdown",
                )
                .keyboard(
                    Button("enter", await lang.text("resign.button_yes", self.user_id), text="y"),
                    Button("enter", await lang.text("resign.button_no", self.user_id), text="n"),
                )
            )
        return await lang.text("resign.prompt", self.user_id, self._missed_days, needed)

    async def render_result(self) -> None:
        """渲染并发送处理结果

        Args:
            matcher: Nonebot 匹配器
            invite_button: 是否附带"我也要签到"按钮（仅 QQ 官方机器人）
        """
        if self._result is None:
            await lang.finish("sign.signed", self.user_id)

        self._templates = {
            "date": date.today().strftime("%d"),
            "signdays": {
                "text": await lang.text("image.signdays", self.user_id),
                "value": await lang.text(
                    "image.signdays_text",
                    self.user_id,
                    self._result["sign_days"],
                ),
            },
            "rank": {
                "text": await lang.text("image.rank", self.user_id),
                "value": await lang.text("image.rank_text", self.user_id, self._result["rank"]),
            },
            "exp": self._result["exp"],
            "vim": self._result["vim"],
            "fav": self._result["fav"],
            "fortune": {
                "text": await lang.text("image.fortune", self.user_id),
                "value": await lang.text(f"luck.{await _get_luck(self.user_id)}", self.user_id),
            },
            "hitokoto": await _get_hitokoto(self.user_id),
        }
        if self._result["ticket_gained"]:
            self._templates["ticket"] = {
                "text": await lang.text("image.ticket", self.user_id),
                "value": await lang.text("image.ticket_text", self.user_id, self._result["ticket_gained"]),
            }
        if (bonus := self._result["vim"]["bonus"]) > 0:
            # 新用户福利：说明这次额外的 100vi 是从哪来的
            self._templates["bonus"] = await lang.text(
                "image.new_user_bonus",
                self.user_id,
                SIGN_NEW_USER_BONUS_TIMES,
                _display_number(bonus),
                self._result["total_sign_count"],
                SIGN_NEW_USER_BONUS_TIMES,
            )
        user = await get_user(self.user_id)
        self._templates["nickname"] = user.nickname
        self._templates["uid"] = await lang.text("image.uid", self.user_id, self.user_id)
        self._templates["avatar"] = base64.b64encode(user.avatar).decode() if user.avatar is not None else None

        # 横版 setu 背景
        try:
            setu_img = await get_landscape_image()
            if setu_img:
                b64 = base64.b64encode(setu_img["image"]).decode()
                ext = setu_img["data"].ext
                self._setu_image_id = get_image_id(setu_img["data"])
                self._bg_kwargs["background_url"] = (
                    f"data:image/png;base64,{b64}" if ext == "png" else f"data:image/jpeg;base64,{b64}"
                )
        except Exception as e:
            logger.warning(f"获取 setu 背景图失败: {e}")

        image = await render_template(
            "sign.html.jinja",
            await lang.text("image.title", self.user_id),
            self.user_id,
            self._templates,
            viewport={"width": 380, "height": 10},
            **self._bg_kwargs,
        )
        await self.send_card(image)

    async def send_card(self, image: bytes) -> None:
        if isinstance(self.bot, QQBot):
            await self.format_markdown(image)
        else:
            msg = UniMessage().image(raw=image)
            await self.matcher.finish(await msg.export(), at_sender=True)

    async def format_markdown(self, image_raw: bytes) -> None:
        if self._result is None:
            await lang.finish("sign.signed", self.user_id)
        at_user = (
            ""
            if isinstance(self.event, C2CMessageCreateEvent)
            else f'<qqbot-at-user id="{self.event.get_user_id()}" />'
        )
        buttons = await self.build_button()
        await (
            UniMessage()
            .style(f"{at_user}{await create_image_markdown(image_raw, self.bot)}", "markdown")
            # 按钮超过 3 个时分两行显示，避免挤在同一行时标签被截断
            .keyboard(*buttons, row=_keyboard_row(len(buttons)))
            .send()
        )
        await self.matcher.finish()

    async def build_button(self) -> list[Button]:
        buttons = [
            Button(
                "enter",
                await lang.text("button.invite", self.user_id),
                text=f"{config.command_start[0]}sign",
            ),
        ]
        if self._setu_image_id:
            # 头图来自 setu 时提供「查看原图」入口，按缓存 ID 取回原图
            buttons.append(
                Button(
                    "enter",
                    await lang.text("button.setu_original", self.user_id),
                    text=f"{config.command_start[0]}setu-g {self._setu_image_id}",
                ),
            )
        buttons.append(
            Button(
                "enter",
                await lang.text("button.jrrp", self.user_id),
                text=f"{config.command_start[0]}jrrp",
            ),
        )
        if await get_unread_email_count(self.user_id) > 0:
            buttons.append(
                Button(
                    "enter",
                    await lang.text("button.email", self.user_id),
                    text=f"{config.command_start[0]}email",
                ),
            )
        if await has_new_update(self.user_id):
            buttons.append(
                Button(
                    "enter",
                    await lang.text("button.updates", self.user_id),
                    text=f"{get_command_prefix()}bc",
                ),
            )
        return buttons


@sign.assign("$main")
async def _(matcher: Matcher, bot: Bot, event: Event, user_id: str = get_user_id()) -> None:
    handler = SignHandler(user_id, bot, event, matcher)
    await handler.process_data()
    await handler.render_result()


async def _set_auto_sign(user_id: str, *, enabled: bool) -> None:
    """开启或关闭自动签到"""
    async with get_session() as session:
        data = await _get_sign_data(session, user_id)
        if data.auto_enabled == enabled:
            await lang.finish("auto.on_already" if enabled else "auto.off_already", user_id)
        data.auto_enabled = enabled
        await session.commit()
    await lang.finish("auto.on_done" if enabled else "auto.off_done", user_id)


async def _set_auto_sign_limit(user_id: str, limit: Optional[int]) -> None:
    """重置使用计数并设定允许使用的自动签到券个数（<= 0 为不限制）"""
    if limit is None:
        await lang.finish("auto.limit_usage", user_id)
    async with get_session() as session:
        data = await _get_sign_data(session, user_id)
        data.auto_limit = limit
        data.auto_used = 0
        await session.commit()
    if limit <= 0:
        await lang.finish("auto.limit_unlimited_done", user_id)
    await lang.finish("auto.limit_done", user_id, limit)


async def _show_auto_sign_status(user_id: str) -> None:
    """查看自动签到情况"""
    async with get_session() as session:
        data = await _get_sign_data(session, user_id)
        enabled, count, limit, used = data.auto_enabled, data.auto_count, data.auto_limit, data.auto_used
    tickets = await get_auto_sign_ticket_count(user_id)
    if limit <= 0:
        limit_text = await lang.text("auto.limit_unlimited", user_id)
    else:
        limit_text = await lang.text("auto.limit_text", user_id, limit, used)
    await lang.finish(
        "auto.status",
        user_id,
        status=await lang.text("auto.status_on" if enabled else "auto.status_off", user_id),
        count=count,
        tickets=tickets,
        limit=limit_text,
    )


@sign.assign("auto")
async def _(action: Optional[str] = None, limit: Optional[int] = None, user_id: str = get_user_id()) -> None:
    if action == "on":
        await _set_auto_sign(user_id, enabled=True)
    elif action == "off":
        await _set_auto_sign(user_id, enabled=False)
    elif action == "limit":
        await _set_auto_sign_limit(user_id, limit)
    else:
        await _show_auto_sign_status(user_id)


# 暴露给外部使用的接口
is_user_signed = _is_user_signed
