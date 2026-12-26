from pydantic import BaseModel
from nonebot import get_plugin_config


class Config(BaseModel):
    """Plugin Config Here"""

    # 首次添加好友的一次性好感度奖励（展示值 +5）：约等于 5 次每日互动，
    # 只用于新用户的起步体验，不应一次性把新用户抬进「点头之交」顶端。
    friend_add_award_fav: float = 0.005


config = get_plugin_config(Config)
