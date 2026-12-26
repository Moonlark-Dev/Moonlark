"""
OpenAI 插件数据库模型
存储模型配置，替代原有的 JSON 文件存储
"""

from datetime import datetime

from nonebot_plugin_orm import Model
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import DateTime, Integer, String


class OpenAIModelConfig(Model):
    """OpenAI 模型配置表"""

    # 配置项键名，'default' 表示默认模型，其他值为应用标识
    config_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    # 模型名称
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 配置类型：'default' 或 'override'
    config_type: Mapped[str] = mapped_column(String(32), default="override")


class TokenUsageRecord(Model):
    """一次 OpenAI 请求的 token 用量，按 identify 展示时需要逐条聚合。"""

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 应用标识，与 /model 和请求头里的 identify 一致
    identify: Mapped[str] = mapped_column(String(256), index=True)
    model: Mapped[str] = mapped_column(String(128), default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    # prompt 中被缓存命中的部分（DeepSeek 用 prompt_cache_hit_tokens，OpenAI 用 prompt_tokens_details.cached_tokens）
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
