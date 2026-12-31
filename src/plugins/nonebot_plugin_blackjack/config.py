from nonebot import get_plugin_config
from pydantic import BaseModel


class Config(BaseModel):
    """21 点的玩法参数。"""

    # 房间人数：至少 2 人才能开始，最多 8 人
    blackjack_min_players: int = 2
    blackjack_max_players: int = 8
    blackjack_default_max_players: int = 6
    # 初始点数上限的范围：高于 21 会破坏标准 21 点的预期最高值
    blackjack_min_point_cap: int = 16
    blackjack_max_point_cap: int = 21
    blackjack_default_point_cap: int = 21
    # 每名玩家的初始生命值范围；生命值决定一局能撑过多少轮
    blackjack_min_initial_hp: int = 2
    blackjack_max_initial_hp: int = 10
    blackjack_default_initial_hp: int = 5
    # 开局每名玩家发几张牌
    blackjack_initial_cards: int = 2
    # 每个回合等待玩家选择抽牌 / 停牌的超时时间（秒）
    blackjack_turn_timeout: int = 90
    # 自动抽牌特性默认值（按玩家保存）；无爆牌风险时自动抽牌
    blackjack_auto_draw_default: bool = True
    # 人机策略：点数低于「上限 - 该偏移」时继续抽牌
    blackjack_bot_hit_offset: int = 5
    # 游戏结束时的 VimCoin 奖励
    blackjack_participation_reward: float = 2.0
    blackjack_winner_reward: float = 6.0
    # 结束后的房间闲置多久自动解散（秒）
    blackjack_ended_room_timeout: int = 300
    # 巫术模式（祝福 / 附术 / 道具 / 商店）的房间开关，默认开启
    blackjack_roguelike_enabled: bool = True
    # 每名玩家的起始牌库张数与每局最多占槽的祝福数量
    blackjack_roguelike_start_deck_size: int = 10
    blackjack_roguelike_max_blessings: int = 4
    # 巫术商店：每轮提供的商品数量；首次商店只卖祝福
    blackjack_roguelike_shop_offers: int = 4
    blackjack_roguelike_first_shop_offers: int = 3
    blackjack_roguelike_shop_blessings: int = 2
    # 商店等待玩家操作 / 回溯选牌的超时（秒）
    blackjack_roguelike_shop_timeout: int = 180
    blackjack_roguelike_reversal_timeout: int = 30
    # 刷新商店的价格与首购祝福 / 随机折扣
    blackjack_roguelike_refresh_cost: int = 1
    blackjack_roguelike_first_blessing_discount: float = 0.5
    blackjack_roguelike_discount_chance: float = 0.35
    blackjack_roguelike_discount_rate: float = 0.4


config = get_plugin_config(Config)
