"""给 SessionEvent 添加 context_index

给 ``nonebot_plugin_chat_sessionevent`` 添加 ``context_index`` 列，记录事件总结所属的
上下文序号。``block_id`` 在每个 context 里都会从 1 重新计数，仅凭 session_id + block_id
无法精确取回一个 block 的消息；新事件会写入该列，旧数据为 NULL（读取时可按消息时间推断）。

迁移 ID: 0efb445ba13f
父迁移: e3a7c1f9b2d4
创建时间: 2026-12-27 13:20:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "0efb445ba13f"
down_revision: str | Sequence[str] | None = "e3a7c1f9b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "nonebot_plugin_chat_sessionevent"
COLUMN_NAME = "context_index"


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
        batch_op.add_column(sa.Column(COLUMN_NAME, sa.Integer(), nullable=True))


def downgrade(name: str = "") -> None:
    if name:
        return
    if _table_has_column() is True:
        with op.batch_alter_table(TABLE_NAME, schema=None) as batch_op:
            batch_op.drop_column(COLUMN_NAME)
