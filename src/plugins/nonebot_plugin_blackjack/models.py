from sqlalchemy import Boolean, String, true
from sqlalchemy.orm import Mapped, mapped_column

from nonebot_plugin_orm import Model


class BlackjackUserSetting(Model):
    """按玩家保存的 21 点偏好设置（自动抽牌开关跟着玩家走）。"""

    __tablename__ = "nonebot_plugin_blackjack_user_setting"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    auto_draw: Mapped[bool] = mapped_column(Boolean(), default=True, server_default=true())
