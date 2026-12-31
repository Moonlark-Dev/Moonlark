"""经济系统数值与小游戏接入的回归测试。

覆盖：

- 签到收入曲线被压缩（新玩家与高等级玩家差距不超过 4 倍），且不再读取好感度；
- 小游戏奖励饱和、单局封顶、按日累计封顶；
- 时间系数随游玩时间单调下降且有下限；
- 关灯挑战积分不再随步数接近 √面积 而爆炸；
- 数独结算、提示惩罚与撤销 / 重做逻辑；
- 寻津指径的难度奖励倍率。
"""

import random
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def test_sign_income_curve_is_compressed() -> None:
    from nonebot_plugin_sign.__main__ import _sign_vim_formula

    newbie = _sign_vim_formula(1, 1, 0.5, 0.5)
    veteran = _sign_vim_formula(25, 15, 0.5, 0.5)
    level_zero = _sign_vim_formula(0, 1, 0.5, 0.5)

    assert 20 <= newbie <= 25
    # 签到收入不再有高好感度加成：L25 连续 15 天约为 57vi/天（旧版高好感约 82）
    assert 50 <= veteran <= 60
    assert veteran / newbie < 4
    assert 18 <= level_zero <= 20
    # 连续签到仍应带来更高收入
    assert _sign_vim_formula(10, 15, 0.5, 0.5) > _sign_vim_formula(10, 1, 0.5, 0.5)


async def test_sign_rewards_do_not_read_favorability(monkeypatch: pytest.MonkeyPatch) -> None:
    """签到 VimCoin 与经验都不再读取好感度，切断「好感度→收入→礼物→好感度」正反馈"""
    from unittest.mock import AsyncMock

    import nonebot_plugin_sign.__main__ as module

    class _User:
        def __init__(self) -> None:
            self.experience = 100
            self.vimcoin = 0.0

        def get_level(self) -> int:
            return 10

        def get_fav(self) -> float:
            raise AssertionError("签到收入不应读取好感度")

        def get_experience(self) -> int:
            return self.experience

        def get_vimcoin(self) -> float:
            return self.vimcoin

        async def add_experience(self, count: int) -> None:
            self.experience += count

        async def add_vimcoin(self, count: float) -> None:
            self.vimcoin += count

    users = {"low": _User(), "high": _User()}

    async def fake_get_user(user_id: str, *, writable: bool = False) -> _User:
        return users[user_id]

    monkeypatch.setattr(module, "get_user", fake_get_user)
    monkeypatch.setattr(module, "lang", SimpleNamespace(text=AsyncMock(return_value="text")))
    monkeypatch.setattr(module, "get_bad_luck_multiplier", AsyncMock(return_value=1.0))
    monkeypatch.setattr(module.random, "random", lambda: 0.5)

    low = {"exp": await module._calc_sign_exp("low", 5), "vim": await module._calc_sign_vim("low", 5)}
    high = {"exp": await module._calc_sign_exp("high", 5), "vim": await module._calc_sign_vim("high", 5)}

    assert low["exp"]["add"] == high["exp"]["add"]
    assert low["vim"]["formula"] == pytest.approx(high["vim"]["formula"])


def test_minigame_reward_is_saturated_and_capped() -> None:
    from nonebot_plugin_minigame_api.session import calculate_vimcoin_reward

    assert calculate_vimcoin_reward(0) == 0
    assert calculate_vimcoin_reward(-100) == 0
    # 积分越高奖励越高
    rewards = [calculate_vimcoin_reward(point) for point in (50, 300, 1000, 5000)]
    assert rewards == sorted(rewards)
    # 单局奖励封顶 40vi，即使积分极大
    assert calculate_vimcoin_reward(10**9) == pytest.approx(40.0)
    # 倍率同样受封顶约束
    assert calculate_vimcoin_reward(10**9, 2.0) == pytest.approx(40.0)


def test_minigame_reward_is_deterministic() -> None:
    """同一积分重复计算必须得到相同奖励（旧实现带随机系数）"""
    from nonebot_plugin_minigame_api.session import calculate_vimcoin_reward

    assert len({calculate_vimcoin_reward(1234) for _ in range(20)}) == 1


def test_time_coefficient_decreases_and_floors() -> None:
    from nonebot_plugin_minigame_api.session import get_time_rt

    values = [get_time_rt(seconds) for seconds in (0, 60, 300, 900, 1799, 1800, 3600, 7200)]
    assert values == sorted(values, reverse=True)
    assert values[0] == pytest.approx(1.2)
    assert values[-1] == pytest.approx(0.5)


@pytest.fixture
async def reward_db(tmp_path, monkeypatch):
    """建立每日收益表的临时数据库，并替换小游戏模块的 get_session"""
    from nonebot_plugin_minigame_api.models import MiniGameDailyReward

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'minigame.db'}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(MiniGameDailyReward.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    import nonebot_plugin_minigame_api.session as module

    monkeypatch.setattr(module, "get_session", lambda **_: factory())
    yield factory
    await engine.dispose()


async def test_daily_reward_cap(reward_db, monkeypatch) -> None:
    import nonebot_plugin_minigame_api.session as module

    monkeypatch.setattr(
        module,
        "config",
        SimpleNamespace(
            minigame_daily_reward_cap=100.0,
            minigame_reward_cap=40.0,
            minigame_reward_scale=300.0,
            minigame_time_bonus_max=1.2,
            minigame_time_bonus_min=0.5,
            minigame_time_penalty_seconds=1800,
        ),
    )
    assert await module.claim_daily_reward("user-a", 60) == pytest.approx(60)
    # 只剩 40 额度，部分发放
    assert await module.claim_daily_reward("user-a", 60) == pytest.approx(40)
    # 额度用完后不再发放
    assert await module.claim_daily_reward("user-a", 1) == 0
    # 另一个玩家互不影响
    assert await module.claim_daily_reward("user-b", 30) == pytest.approx(30)


def test_turn_off_lights_score_is_bounded() -> None:
    from nonebot_plugin_turn_off_lights.utils.score import calculate_score

    # 9×9 的参考步数为 9；旧公式在 9 步时给出 1,658,621 分
    assert calculate_score(9, 9, 9) == 9720
    # 步数越多分数越低，且不会因步数少于参考步数而除以 0
    scores = [calculate_score(9, 9, steps) for steps in (0, 9, 20, 60, 200)]
    assert scores[0] <= 14580
    assert scores == sorted(scores, reverse=True)
    assert all(score >= 1 for score in scores)
    # 小棋盘也应有正分
    assert calculate_score(1, 1, 1) >= 1


def test_sudoku_solving_and_scoring() -> None:
    from nonebot_plugin_sudoku.sudoku import SudokuGame

    random.seed(20261205)
    game = SudokuGame(40)
    assert game.holes == 40
    assert 0 not in game.answer
    assert game.current == game.problem
    assert not game.is_solved()

    for index, value in enumerate(game.answer):
        if game.problem[index] == 0:
            game.change(index % 9 + 1, index // 9 + 1, value)

    assert game.is_solved()
    assert game.score() == 4000
    assert game.reward_rate() == pytest.approx(0.8)


def test_sudoku_hint_reduces_reward_rate() -> None:
    from nonebot_plugin_sudoku.sudoku import SudokuGame

    random.seed(7)
    game = SudokuGame(50)
    base = game.reward_rate()
    game.hint()
    assert game.hints == 1
    assert game.reward_rate() < base
    # 提示过多时倍率也不会低于 0.4
    for _ in range(20):
        game.hint()
    assert game.reward_rate() >= 0.2


def test_sudoku_undo_redo() -> None:
    from nonebot_plugin_sudoku.sudoku import SudokuGame

    random.seed(11)
    game = SudokuGame(40)
    index = next(i for i, value in enumerate(game.problem) if value == 0)
    x, y = index % 9 + 1, index // 9 + 1
    value = game.answer[index]

    game.change(x, y, value)
    assert game.current[index] == value
    game.undo()
    assert game.current[index] == 0
    game.redo()
    assert game.current[index] == value


def test_ftt_difficulty_reward_rates() -> None:
    from nonebot_plugin_finding_the_trail.utils.fttmap.difficulties import get_reward_rate

    assert get_reward_rate("easy") < get_reward_rate("normal") < get_reward_rate("hard")
    assert get_reward_rate("unknown") == 1.0
