"""类肉鸽玩法的预留接口（当前只预留位置，不实现具体内容）。

后续实现特性 / 升级时，可以在这里维护每名玩家的特性列表、商店货架与触发效果，
游戏本体只需要在下面四个位置调用对应的钩子：

- :func:`trigger_game_start`：游戏开始时触发（例如发放初始特性 / 开场事件）；
- :func:`trigger_before_draw`：玩家准备抽牌时触发（例如修改抽牌数量 / 改变点数）；
- :func:`trigger_card_drawn`：抽到某张牌后触发（例如按牌面、花色触发效果）；
- :func:`open_round_shop`：每轮结束后打开商店，供玩家购买特性与升级。

钩子目前全部是空实现；``config.blackjack_roguelike_enabled`` 默认为 False，
开启后也不会改变现有 21 点流程，直到这些函数被真正实现。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Union

from .cards import Card
from .config import config

if TYPE_CHECKING:
    from .game import BlackjackRoom, Player, RoundReport


@dataclass(frozen=True)
class Trait:
    """可在商店购买的特性（占位定义，具体效果待实现）。"""

    trait_id: str
    name_key: str
    description_key: str
    cost: int = 0


@dataclass(frozen=True)
class Upgrade:
    """可在商店购买的升级（占位定义，具体效果待实现）。"""

    upgrade_id: str
    name_key: str
    description_key: str
    cost: int = 0


ShopOffer = Union[Trait, Upgrade]


@dataclass
class RoguelikeState:
    """挂在房间上的肉鸽状态占位。

    - ``traits`` / ``upgrades``：每名玩家已购买的内容（按玩家 ID 分组）；
    - ``shop_offers``：当前轮结束后商店里展示的货架（预留字段）。
    """

    enabled: bool = field(default_factory=lambda: config.blackjack_roguelike_enabled)
    traits: dict[str, list[Trait]] = field(default_factory=dict)
    upgrades: dict[str, list[Upgrade]] = field(default_factory=dict)
    shop_offers: dict[str, list[ShopOffer]] = field(default_factory=dict)


async def trigger_game_start(room: "BlackjackRoom") -> None:
    """游戏开始时触发某动作（肉鸽入口）。当前为空实现。"""
    return None


async def trigger_before_draw(room: "BlackjackRoom", player: "Player") -> None:
    """玩家抽牌时触发某动作（肉鸽入口）。当前为空实现。"""
    return None


async def trigger_card_drawn(room: "BlackjackRoom", player: "Player", card: Card) -> None:
    """玩家抽到某张牌时触发某动作（肉鸽入口）。当前为空实现。"""
    return None


async def open_round_shop(room: "BlackjackRoom", report: "RoundReport") -> None:
    """每轮结束后打开商店购买特性与升级（肉鸽入口）。当前为空实现。"""
    return None
