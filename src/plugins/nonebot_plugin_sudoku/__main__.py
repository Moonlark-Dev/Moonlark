from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nonebot_plugin_alconna import Alconna, Args, Subcommand, UniMessage, on_alconna
from nonebot_plugin_larklang import LangHelper
from nonebot_plugin_larkuser.utils.matcher import patch_matcher
from nonebot_plugin_larkutils import get_user_id
from nonebot_plugin_minigame_api import MiniGameSession, create_minigame_session
from nonebot_plugin_render.render import render_template

from .sudoku import SudokuGame, to_content

sudoku = on_alconna(
    Alconna(
        "sudoku",
        Subcommand("new", Args["num_holes", int]),
        Subcommand("change", Args["y", int], Args["x", int], Args["value", int]),
        Subcommand("erase", Args["y", int], Args["x", int]),
        Subcommand("hint"),
        Subcommand("reset"),
        Subcommand("answer"),
        Subcommand("undo"),
        Subcommand("redo"),
    )
)
lang = LangHelper()
patch_matcher(sudoku)


@dataclass
class ActiveSudoku:
    """一个玩家正在进行的一局数独"""

    game: SudokuGame
    session: MiniGameSession
    started_at: datetime = field(default_factory=datetime.now)


# 按用户分别保存对局：数独是单人玩法，不同玩家互不影响
games: dict[str, ActiveSudoku] = {}
# 超过该时长未完成的局视为放弃，避免长期占用内存
GAME_TTL = timedelta(hours=24)


def _prune_expired() -> None:
    now = datetime.now()
    for user_id, active in list(games.items()):
        if now - active.started_at > GAME_TTL:
            games.pop(user_id, None)


def coordinate_valid(x: int, y: int) -> bool:
    return 1 <= x <= 9 and 1 <= y <= 9


def number_valid(value: int) -> bool:
    return 1 <= value <= 9


async def render(content: dict, user_id: str = get_user_id()) -> bytes:
    return await render_template("sudoku.html.jinja", "", user_id, content, keys={}, cache=True)


async def _get_active(user_id: str) -> ActiveSudoku:
    _prune_expired()
    active = games.get(user_id)
    if active is None:
        await lang.finish("game.no-game", user_id)
    return active


@sudoku.assign("new")
async def _(num_holes: int, user_id: str = get_user_id()):
    if num_holes <= 0 or num_holes >= 81:
        await lang.finish("new.number-invalid", user_id)
    _prune_expired()
    game = SudokuGame(num_holes)
    games[user_id] = ActiveSudoku(game, await create_minigame_session(user_id, "sudoku"))
    image = await render(to_content(game.problem), user_id)
    game.view_problem()
    await lang.send("new.generated", user_id)
    await UniMessage().image(raw=image).send(reply_to=True)


@sudoku.assign("change")
async def _(y: int, x: int, value: int, user_id: str = get_user_id()):
    active = await _get_active(user_id)
    game = active.game
    if not coordinate_valid(x, y):
        await lang.finish("change.position-invalid", user_id)
    elif not number_valid(value):
        await lang.finish("change.number-invalid", user_id)
    elif not game.able_to_change(x, y):
        await lang.finish("change.changed-origin", user_id)
    elif game.conflict(x, y, value):
        await lang.finish("change.conflict", user_id)
    game.change(x, y, value)
    if game.is_solved():
        games.pop(user_id, None)
        time, points = await active.session.finish(game.score(), game.reward_rate())
        image = await render(to_content(game.answer), user_id)
        game.view_answer()
        await lang.send("complete", user_id, time, points)
        await UniMessage().image(raw=image).send(reply_to=True)
        return
    image = await render(to_content(game.current), user_id)
    game.view_current()
    await lang.send("change.success", user_id)
    await UniMessage().image(raw=image).send(reply_to=True)


@sudoku.assign("erase")
async def _(y: int, x: int, user_id: str = get_user_id()):
    active = await _get_active(user_id)
    game = active.game
    if not coordinate_valid(x, y):
        await lang.finish("erase.position-invalid", user_id)
    elif not game.able_to_change(x, y):
        await lang.finish("erase.changed-origin", user_id)
    game.erase(x, y)
    image = await render(to_content(game.current), user_id)
    game.view_current()
    await lang.send("erase.success", user_id)
    await UniMessage().image(raw=image).send(reply_to=True)


@sudoku.assign("hint")
async def _(user_id: str = get_user_id()):
    active = await _get_active(user_id)
    game = active.game
    game.hint()
    image = await render(to_content(game.current), user_id)
    game.view_current()
    await lang.send("hint.success", user_id)
    await UniMessage().image(raw=image).send(reply_to=True)


@sudoku.assign("reset")
async def _(user_id: str = get_user_id()):
    active = await _get_active(user_id)
    game = active.game
    game.reset()
    image = await render(to_content(game.current), user_id)
    game.view_current()
    await lang.send("reset.resets", user_id)
    await UniMessage().image(raw=image).send(reply_to=True)


@sudoku.assign("answer")
async def _(user_id: str = get_user_id()):
    active = await _get_active(user_id)
    # 展示答案视为放弃本局：结束会话但不发放奖励
    games.pop(user_id, None)
    game = active.game
    image = await render(to_content(game.answer), user_id)
    game.view_answer()
    await lang.send("answer.answer-showed", user_id)
    await UniMessage().image(raw=image).send(reply_to=True)


@sudoku.assign("undo")
async def _(user_id: str = get_user_id()):
    active = await _get_active(user_id)
    game = active.game
    if not game.able_to_undo():
        await lang.finish("undo.no-more", user_id)
    game.undo()
    image = await render(to_content(game.current), user_id)
    game.view_current()
    await lang.send("undo.success", user_id)
    await UniMessage().image(raw=image).send(reply_to=True)


@sudoku.assign("redo")
async def _(user_id: str = get_user_id()):
    active = await _get_active(user_id)
    game = active.game
    if not game.able_to_redo():
        await lang.finish("redo.no-more", user_id)
    game.redo()
    image = await render(to_content(game.current), user_id)
    game.view_current()
    await lang.send("redo.success", user_id)
    await UniMessage().image(raw=image).send(reply_to=True)
