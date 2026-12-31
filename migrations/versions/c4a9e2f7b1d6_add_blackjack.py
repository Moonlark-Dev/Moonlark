"""添加 21 点插件

新增 ``nonebot_plugin_blackjack_user_setting``：按玩家保存自动抽牌开关（默认开启）。
迁移在 main 已合并为单头（0efb445ba13f）之后追加，保持迁移链单头。

迁移 ID: c4a9e2f7b1d6
父迁移: 0efb445ba13f
创建时间: 2026-12-26 02:35:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4a9e2f7b1d6"
down_revision: str | Sequence[str] | None = "0efb445ba13f"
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
