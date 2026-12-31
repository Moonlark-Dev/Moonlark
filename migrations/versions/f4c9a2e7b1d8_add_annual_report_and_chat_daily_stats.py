"""添加年度报告缓存表、年末基线表与 Chat 每日轻量统计表

迁移 ID: f4c9a2e7b1d8
父迁移: c4a9e2f7b1d6
创建时间: 2026-12-30 07:05:00.000000

- ``nonebot_plugin_chat_userdailystat``：按 (user_id, stat_date, is_private) 聚合 Chat 互动次数、
  字数、Bot 回复数、@ 次数、rua 次数、24 小时时段分布与工具调用统计；
- ``nonebot_plugin_annual_report_snapshot``：用户年度报告数据、四字关键词与亲笔信快照缓存；
- ``nonebot_plugin_annual_report_baseline``：年末全服累计指标基线，用于次年同比增量对比。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "f4c9a2e7b1d8"
down_revision: str | Sequence[str] | None = "c4a9e2f7b1d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHAT_DAILY_TABLE = "nonebot_plugin_chat_userdailystat"
SNAPSHOT_TABLE = "nonebot_plugin_annual_report_snapshot"
BASELINE_TABLE = "nonebot_plugin_annual_report_baseline"


def upgrade(name: str = "") -> None:
    if name:
        return
    op.create_table(
        CHAT_DAILY_TABLE,
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("stat_date", sa.Date(), nullable=False),
        sa.Column("is_private", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("user_msg_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("user_char_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("bot_reply_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("mention_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("rua_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("hour_counts", sa.Text(), nullable=False),
        sa.Column("tool_counts", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "stat_date", "is_private", name=op.f(f"pk_{CHAT_DAILY_TABLE}")),
        info={"bind_key": "nonebot_plugin_chat"},
    )
    op.create_index(
        op.f(f"ix_{CHAT_DAILY_TABLE}_stat_date"),
        CHAT_DAILY_TABLE,
        ["stat_date"],
        unique=False,
    )

    op.create_table(
        SNAPSHOT_TABLE,
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("data_tier", sa.String(length=16), server_default="L0", nullable=False),
        sa.Column("payload_json", sa.Text().with_variant(mysql.MEDIUMTEXT(), "mysql"), nullable=False),
        sa.Column("keyword_json", sa.Text(), nullable=False),
        sa.Column("letter_json", sa.Text(), nullable=True),
        sa.Column("claimed_reward", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("generated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "year", name=op.f(f"pk_{SNAPSHOT_TABLE}")),
        info={"bind_key": "nonebot_plugin_annual_report"},
    )
    op.create_index(
        op.f(f"ix_{SNAPSHOT_TABLE}_year"),
        SNAPSHOT_TABLE,
        ["year"],
        unique=False,
    )

    op.create_table(
        BASELINE_TABLE,
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("favorability", sa.Float(), server_default="0", nullable=False),
        sa.Column("experience", sa.Integer(), server_default="0", nullable=False),
        sa.Column("vimcoin", sa.Float(), server_default="0", nullable=False),
        sa.Column("total_sign_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("rua_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("death_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("achievement_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("minigame_points", sa.Integer(), server_default="0", nullable=False),
        sa.Column("minigame_success", sa.Integer(), server_default="0", nullable=False),
        sa.Column("turtle_soup_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("sweet_potato_holds", sa.Integer(), server_default="0", nullable=False),
        sa.Column("mvp_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("setu_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("captured_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "year", name=op.f(f"pk_{BASELINE_TABLE}")),
        info={"bind_key": "nonebot_plugin_annual_report"},
    )
    op.create_index(
        op.f(f"ix_{BASELINE_TABLE}_year"),
        BASELINE_TABLE,
        ["year"],
        unique=False,
    )


def downgrade(name: str = "") -> None:
    if name:
        return
    op.drop_index(op.f(f"ix_{BASELINE_TABLE}_year"), table_name=BASELINE_TABLE)
    op.drop_table(BASELINE_TABLE)
    op.drop_index(op.f(f"ix_{SNAPSHOT_TABLE}_year"), table_name=SNAPSHOT_TABLE)
    op.drop_table(SNAPSHOT_TABLE)
    op.drop_index(op.f(f"ix_{CHAT_DAILY_TABLE}_stat_date"), table_name=CHAT_DAILY_TABLE)
    op.drop_table(CHAT_DAILY_TABLE)
