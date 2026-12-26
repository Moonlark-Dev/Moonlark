"""添加小游戏每日 VimCoin 收益记录

用于限制玩家每天从小游戏获得的 VimCoin（默认 120vi/天），避免反复刷简单
小游戏无限产出。表按 ``(user_id, day)`` 保存当天已发放的额度。

本迁移同时合并了 main 上并存的三个迁移头：
84571e1c35bd / d3e5f7a9b1c2 / f4b2c9d1a7e3。

迁移 ID: b7f3c1a9d2e4
父迁移: 84571e1c35bd, d3e5f7a9b1c2, f4b2c9d1a7e3
创建时间: 2026-12-05 15:05:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7f3c1a9d2e4"
down_revision: str | Sequence[str] | None = ("84571e1c35bd", "d3e5f7a9b1c2", "f4b2c9d1a7e3")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "nonebot_plugin_minigame_api_dailyreward"


def upgrade(name: str = "") -> None:
    if name:
        return
    op.create_table(
        TABLE,
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("amount", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "day", name=op.f(f"pk_{TABLE}")),
        info={"bind_key": "nonebot_plugin_minigame_api"},
    )


def downgrade(name: str = "") -> None:
    if name:
        return
    op.drop_table(TABLE)
