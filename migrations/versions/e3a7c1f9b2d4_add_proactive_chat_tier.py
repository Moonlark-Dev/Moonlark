"""给 PrivateChatConfig 添加主动私聊档位并合并当前迁移头

- 给 ``nonebot_plugin_chat_privatechatconfig`` 添加 ``proactive_tier`` 列：
  主动私聊档位（``more`` / ``less`` / ``standard`` / ``off``），默认 ``standard``
  （见 ``utils/proactive.py``），由 ``/chat proactive`` 修改。
- 同时合并当前仓库里并存的迁移头（签到统计、小游戏每日奖励、广播 HTTP API），
  恢复单一 head。

迁移 ID: e3a7c1f9b2d4
父迁移: b7c1e4a9d2f5, b7f3c1a9d2e4, c9d2e5f7a1b3
创建时间: 2026-12-20 04:20:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "e3a7c1f9b2d4"
down_revision: str | Sequence[str] | None = (
    "b7c1e4a9d2f5",
    "b7f3c1a9d2e4",
    "c9d2e5f7a1b3",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "nonebot_plugin_chat_privatechatconfig"
COLUMN_NAME = "proactive_tier"


def _table_has_column() -> bool | None:
    """返回表中是否已有该列；表不存在时返回 None（迁移直接跳过）"""
    inspector = inspect(op.get_bind())
    if TABLE_NAME not in inspector.get_table_names():
        return None
    return COLUMN_NAME in {column["name"] for column in inspector.get_columns(TABLE_NAME)}


def upgrade(name: str = "") -> None:
    if name:
        return
    if _table_has_column() is not False:
        return
    with op.batch_alter_table(TABLE_NAME, schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(COLUMN_NAME, sa.String(length=16), nullable=False, server_default="standard"),
        )


def downgrade(name: str = "") -> None:
    if name:
        return
    if _table_has_column() is True:
        with op.batch_alter_table(TABLE_NAME, schema=None) as batch_op:
            batch_op.drop_column(COLUMN_NAME)
