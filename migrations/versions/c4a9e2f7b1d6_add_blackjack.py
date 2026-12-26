"""添加 21 点插件

新增 ``nonebot_plugin_blackjack_user_setting``：按玩家保存自动抽牌开关（默认开启）。
同时合并 main 上遗留的三个迁移头（c9d2e5f7a1b3、b7c1e4a9d2f5、b7f3c1a9d2e4），迁移后保持单头。

迁移 ID: c4a9e2f7b1d6
父迁移: c9d2e5f7a1b3, b7c1e4a9d2f5, b7f3c1a9d2e4
创建时间: 2026-12-26 02:35:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a9e2f7b1d6"
down_revision: str | Sequence[str] | None = ("c9d2e5f7a1b3", "b7c1e4a9d2f5", "b7f3c1a9d2e4")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "nonebot_plugin_blackjack_user_setting"


def upgrade(name: str = "") -> None:
    if name:
        return
    op.create_table(
        TABLE,
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("auto_draw", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint("user_id", name=op.f(f"pk_{TABLE}")),
        info={"bind_key": "nonebot_plugin_blackjack"},
    )


def downgrade(name: str = "") -> None:
    if name:
        return
    op.drop_table(TABLE)
