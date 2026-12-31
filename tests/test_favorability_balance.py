"""好感度数值平衡的回归测试。

基准来自 ``src/prompt/favorability.md.jinja``：每 1 点展示好感度约等于一次
日常互动，档位为 0-5 / 6-50 / 51-150 / 151-300 / 301+。本文件覆盖各模块的
每日上限、一次性奖励与礼物定价，防止后续改动把某个来源重新调成远超基准的量级。
"""

from math import ceil
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def test_chat_judge_daily_cap_matches_one_daily_interaction() -> None:
    from datetime import datetime, timedelta

    from nonebot_plugin_chat.utils.fav_judge import (
        FAV_JUDGE_DAILY_LIMIT,
        FAV_JUDGE_STEP,
        FavorJudgeState,
        decide_favor_change,
    )

    # 每档 ±0.1 展示值、每日最多 ±1.0 展示值（与一次签到相当）
    assert pytest.approx(0.1) == FAV_JUDGE_STEP * 1000
    assert pytest.approx(1.0) == FAV_JUDGE_DAILY_LIMIT * 1000

    now = datetime.now()
    decision = decide_favor_change(2, 1.0, FavorJudgeState(), now)
    assert decision.rejection is None
    assert decision.delta * 1000 == pytest.approx(0.2)

    state = FavorJudgeState(last_judge_time=now - timedelta(hours=2), daily_score=0.0009)
    # 再加 +2 档会超过 1.0 展示值上限，+1 档刚好补满
    assert decide_favor_change(2, 1.0, state, now).rejection == "daily_limit"
    last = decide_favor_change(1, 1.0, state, now)
    assert last.rejection is None
    assert (state.daily_score + last.delta) * 1000 == pytest.approx(1.0)


def test_daily_income_keeps_tier_pace() -> None:
    from nonebot_plugin_chat.utils.fav_judge import FAV_JUDGE_DAILY_LIMIT
    from nonebot_plugin_hello.main import AT_GREETING_FAV
    from nonebot_plugin_sign.__main__ import SIGN_FAV_PER_DAY

    sign = SIGN_FAV_PER_DAY * 1000
    chat = FAV_JUDGE_DAILY_LIMIT * 1000
    greeting = 3 * AT_GREETING_FAV * 1000

    # 签到与 chat 评价同量级：都是「一次日常互动」= 1 点
    assert sign == pytest.approx(1.0)
    assert chat == pytest.approx(1.0)
    # 打招呼三个时段合计只是零头
    assert greeting == pytest.approx(0.3)
    assert 0.0 < greeting < 0.5

    active_day = sign + chat + greeting
    assert 2.0 <= active_day <= 2.5
    # 活跃日到达各档位所需天数（只算签到 + chat + 打招呼，不含礼物）
    assert 20 <= ceil(51 / active_day) <= 30
    assert 55 <= ceil(151 / active_day) <= 75
    assert 110 <= ceil(301 / active_day) <= 145
    # 只靠签到：1 点/天，线性推进
    assert ceil(51 / sign) == 51
    assert ceil(301 / sign) == 301


def test_friend_add_bonus_is_welcoming_but_does_not_skip_tier() -> None:
    from nonebot_plugin_friend_add.config import Config
    from nonebot_plugin_sign.__main__ import SIGN_FAV_PER_DAY

    display = Config().friend_add_award_fav * 1000
    # 一次性奖励约等于 5 次日常互动，不能直接把新用户抬进点头之交顶端
    assert display == pytest.approx(5.0)
    assert display < 6
    # 加好友 + 三天签到 = 8 点，稳定越过 hello 回应 / rua 摸头 / friend_request 的 7 点门槛
    assert display + 3 * (SIGN_FAV_PER_DAY * 1000) == pytest.approx(8.0)


def test_gift_values_follow_shop_prices() -> None:
    from nonebot_plugin_items.items.moonlark.gifts import (
        BellCollar,
        CatCan,
        CatnipPouch,
        CatTeaser,
        DriedFish,
        YarnBall,
    )
    from nonebot_plugin_shop.goods import GOODS

    prices = dict(GOODS)
    # 礼物定价统一为 1 点展示值 ≈ 100vi
    for gift, item_id in (
        (DriedFish, "moonlark:dried_fish"),
        (YarnBall, "moonlark:yarn_ball"),
        (BellCollar, "moonlark:bell_collar"),
        (CatnipPouch, "moonlark:catnip_pouch"),
        (CatTeaser, "moonlark:cat_teaser"),
        (CatCan, "moonlark:cat_can"),
    ):
        assert gift.fav_value * 1000 == pytest.approx(prices[item_id] / 100)
        # 六种商城礼物共享「每天 1 件」上限，避免高余额玩家一天内集中兑换
        assert gift.daily_gift_limit == 1
        assert gift.daily_gift_group == "shop"


def test_shop_gifts_share_daily_limit_key_with_cake_separate() -> None:
    from nonebot_plugin_items.registry import ITEMS
    from nonebot_plugin_items.registry.registry import ResourceLocation

    fish = ITEMS.getValue(ResourceLocation("moonlark", "dried_fish"))
    cat_can = ITEMS.getValue(ResourceLocation("moonlark", "cat_can"))
    cake = ITEMS.getValue(ResourceLocation("moonlark", "cake"))

    # 六种商城礼物用同一个每日计数键，送过任意一种就占满当天的名额
    assert fish.get_daily_gift_key() == cat_can.get_daily_gift_key() == "daily_gift_shop"
    # 蛋糕不共享商城礼物的名额，仍按物品 ID 单独计数
    assert cake.get_daily_gift_key() == "daily_gift_moonlark:cake"


def test_cake_and_default_gift_are_calibrated() -> None:
    from nonebot_plugin_items.base.gift import GiftItem
    from nonebot_plugin_items.items.moonlark.cake import Cake

    # 默认礼物 = 1 点，不应回到旧的 +5 点
    assert GiftItem.fav_value * 1000 == pytest.approx(1.0)
    # 蛋糕成本约 280vi（含 24h 合成），+3 点与「1 点 ≈ 100vi」一致，且每天限 1 个；
    # 它按物品 ID 单独计数，不占用商城礼物的共享上限
    assert Cake.fav_value * 1000 == pytest.approx(3.0)
    assert Cake.daily_gift_limit == 1
    assert Cake.daily_gift_group == ""


async def test_special_fav_item_is_one_point_each(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_bag.utils import bag as bag_module

    user = SimpleNamespace(add_fav=AsyncMock())
    monkeypatch.setattr(bag_module, "get_user", AsyncMock(return_value=user))

    await bag_module.give_special_item("u1", "fav", 3, {})

    user.add_fav.assert_awaited_once()
    assert user.add_fav.await_args.args[0] == pytest.approx(0.003)
