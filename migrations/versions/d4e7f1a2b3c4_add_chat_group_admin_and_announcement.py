"""给 ChatGroup 添加群管理与群公告缓存字段

迁移 ID: d4e7f1a2b3c4
父迁移: b7c1e4a9d2f5, b7f3c1a9d2e4, c9d2e5f7a1b3
创建时间: 2026-12-20 01:30:00.000000

同时合并 main 上遗留的三个迁移头，恢复单一迁移历史：

- ``admin_enabled``：群管理功能开关（``/chat admin on|off``，默认关闭）；
- ``is_admin``：Moonlark 当前是否为本群管理员（群主/管理员）；
- ``announcement_enabled``：群公告缓存功能开关（默认关闭）；
- ``announcement_cache``：经 AI 总结后的群公告缓存（可空）。

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "d4e7f1a2b3c4"
down_revision: str | Sequence[str] | None = (
    "b7c1e4a9d2f5",
    "b7f3c1a9d2e4",
    "c9d2e5f7a1b3",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "nonebot_plugin_chat_chatgroup"
NULLABLE_TEXT_COLUMN = "announcement_cache"
BOOLEAN_COLUMNS = ("admin_enabled", "is_admin", "announcement_enabled")


def _table_exists() -> bool:
    inspector = inspect(op.get_bind())
    return TABLE_NAME in inspector.get_table_names()


def _columns() -> set[str]:
    if not _table_exists():
        return set()
    return {column["name"] for column in inspect(op.get_bind()).get_columns(TABLE_NAME)}


def upgrade(name: str = "") -> None:
    if name:
        return
    columns = _columns()
    if not columns:
        return
    with op.batch_alter_table(TABLE_NAME, schema=None) as batch_op:
        for column_name in BOOLEAN_COLUMNS:
            if column_name not in columns:
                batch_op.add_column(
                    sa.Column(column_name, sa.Boolean(), nullable=False, server_default=sa.false()),
                )
        if NULLABLE_TEXT_COLUMN not in columns:
            batch_op.add_column(sa.Column(NULLABLE_TEXT_COLUMN, sa.Text(), nullable=True))


def downgrade(name: str = "") -> None:
    if name:
        return
    columns = _columns()
    if not columns:
        return
    with op.batch_alter_table(TABLE_NAME, schema=None) as batch_op:
        for column_name in (*BOOLEAN_COLUMNS, NULLABLE_TEXT_COLUMN):
            if column_name in columns:
                batch_op.drop_column(column_name)
