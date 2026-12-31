#  Moonlark - A new ChatBot
#  Copyright (C) 2026  Moonlark Development Team
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as published
#  by the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.
#
#  You should have received a copy of the GNU Affero General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.
# ##############################################################################

from __future__ import annotations

from datetime import datetime

from nonebot import get_plugin_config
from pydantic import BaseModel

# 年度报告数据与渲染缓存版本：结构或模板视觉升级时递增即可自动失效旧缓存
ANNUAL_REPORT_SCHEMA_VERSION = 3

# 两个独立 LLM 调用的默认 identify（支持通过 /model 分别为关键词与亲笔信指定不同模型）
DEFAULT_KEYWORD_IDENTIFY = "AnnualReport - Keyword"
DEFAULT_LETTER_IDENTIFY = "AnnualReport - Letter"


class Config(BaseModel):
    # 默认展示的年度报告年份；<= 0 时自动选择年度报告年份
    # （12 月为当年，其余月份为上一个完整年度）
    annual_report_default_year: int = 0
    # 是否启用 LLM 生成年度四字关键词与 Moonlark 亲笔信
    annual_report_llm_enabled: bool = True
    # 四字关键词专用模型 identify（对应 /model 与 /token-usage）
    annual_report_keyword_identify: str = DEFAULT_KEYWORD_IDENTIFY
    # Moonlark 亲笔信专用模型 identify（对应 /model 与 /token-usage）
    annual_report_letter_identify: str = DEFAULT_LETTER_IDENTIFY
    # 批量预计算时的最大并发数，避免打满模型网关
    annual_report_precompute_concurrency: int = 3
    # 可选的 Web 完整版链接模板，例如 "https://moonlark.itcdt.top/#/annual-report/{year}"
    annual_report_web_url: str = ""
    # 渲染生成的图片 WebP 质量
    annual_report_webp_quality: int = 88


config: Config = get_plugin_config(Config)


def max_supported_report_year() -> int:
    """允许生成报告的最晚年份：不能生成未来年份。"""
    return datetime.now().year  # ruff: ignore[call-datetime-now-without-tzinfo]


def resolve_target_year(year: int | None = None) -> int:
    """解析目标年份：显式传入 > 配置默认年份 > 自动选择。

    自动选择时，12 月是年度报告季（展示当年），其余月份展示上一个完整年度，
    避免 1 月 1 日仍默认生成一份几乎为空、且会长期缓存的「当年报告」。
    """
    if year is not None and year > 0:
        return year
    if config.annual_report_default_year > 0:
        return config.annual_report_default_year
    now = datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
    return now.year if now.month == 12 else now.year - 1
