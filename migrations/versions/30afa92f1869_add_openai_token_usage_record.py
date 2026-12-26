"""add openai token usage record

迁移 ID: 30afa92f1869
父迁移: d4e7f1a2b3c4
创建时间: 2026-12-26 05:03:35.175805

新增 OpenAI token 使用记录表，用于按 identify 统计 24 小时 / 近 7 天的请求数、
输入输出 token 和缓存命中率。父迁移接在 d4e7f1a2b3c4（群管理工具与群公告缓存）
之后，保持迁移图为单头。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "30afa92f1869"
down_revision: str | Sequence[str] | None = "d4e7f1a2b3c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "nonebot_plugin_openai_tokenusagerecord"


def upgrade(name: str = "") -> None:
    if name:
        return
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("identify", sa.String(length=256), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_tokens", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{TABLE_NAME}")),
        info={"bind_key": "nonebot_plugin_openai"},
    )
    with op.batch_alter_table(TABLE_NAME, schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f(f"ix_{TABLE_NAME}_created_at"),
            ["created_at"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f(f"ix_{TABLE_NAME}_identify"),
            ["identify"],
            unique=False,
        )


def downgrade(name: str = "") -> None:
    if name:
        return
    with op.batch_alter_table(TABLE_NAME, schema=None) as batch_op:
        batch_op.drop_index(batch_op.f(f"ix_{TABLE_NAME}_identify"))
        batch_op.drop_index(batch_op.f(f"ix_{TABLE_NAME}_created_at"))
    op.drop_table(TABLE_NAME)
