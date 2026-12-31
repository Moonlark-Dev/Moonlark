"""按玩家保存的偏好设置读写。"""

from __future__ import annotations

from nonebot_plugin_orm import get_session

from .config import config
from .models import BlackjackUserSetting


async def get_auto_draw(user_id: str) -> bool:
    """读取玩家的自动抽牌开关，没有记录时使用默认值（默认开启）。"""
    async with get_session() as session:
        setting = await session.get(BlackjackUserSetting, user_id)
        if setting is None:
            return config.blackjack_auto_draw_default
        return bool(setting.auto_draw)


async def set_auto_draw(user_id: str, enabled: bool) -> None:
    """写入玩家的自动抽牌开关。"""
    async with get_session() as session:
        setting = await session.get(BlackjackUserSetting, user_id)
        if setting is None:
            session.add(BlackjackUserSetting(user_id=user_id, auto_draw=enabled))
        else:
            setting.auto_draw = enabled
        await session.commit()
