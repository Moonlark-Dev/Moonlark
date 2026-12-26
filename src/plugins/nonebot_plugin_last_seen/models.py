from datetime import datetime
from typing import Optional
from nonebot_plugin_orm import Model
from sqlalchemy import String, DateTime
from sqlalchemy.orm import Mapped, mapped_column


class LastSeenRecord(Model):
    """用户最后上线时间记录模型

    使用复合主键 (user_id, session_id)：
    - user_id: 适配器原生用户 ID（``event.get_user_id()``，QQ 官方为 openid、
      OneBot 为 QQ 号）；查询时再通过 ``MainAccountMapping`` 按主账号汇总
    - session_id = "global": 全局最后上线时间
    - session_id = get_group_id(): 特定会话的最后上线时间
    """

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_seen: Mapped[datetime] = mapped_column(DateTime)
    previous_last_seen: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, default=None)

    __table_args__ = {"extend_existing": True}
