from typing import Any, Optional

from nonebot import get_plugin_config
from pydantic import BaseModel, field_validator


class Config(BaseModel):
    """Plugin Config Here"""

    # OpenRouter Decisions API 配置，见 https://openrouter.ai/docs/guides/features/decisions
    decision_api_key: str = ""
    decision_base_url: str = "https://openrouter.ai/api/alpha"
    decision_model: str = "google/gemini-decision-1"
    decision_timeout: float = 15.0
    # 单次请求失败后的重试次数（不含首次；仅对网络异常、408、429 及 5xx 重试）
    decision_max_retries: int = 2
    # 请求代理：True 时使用 SETU_PROXY（setu 的代理），也可填代理地址字符串，False 关闭代理
    decision_proxy: bool | str = True

    @field_validator("decision_proxy", mode="before")
    @classmethod
    def _normalize_decision_proxy(cls, value: Any) -> Any:
        """把环境变量里的 true/false（及空白）解析为布尔值，其余按代理地址字符串保留"""
        if isinstance(value, str):
            normalized = value.strip()
            lowered = normalized.lower()
            if not normalized or lowered == "true":
                return True
            if lowered == "false":
                return False
            return normalized
        return value


class SetuProxyConfig(BaseModel):
    """仅用于读取 setu 插件的代理配置（SETU_PROXY）"""

    setu_proxy: Optional[str] = None


config = get_plugin_config(Config)


def resolve_proxy() -> Optional[str]:
    """解析 Decisions API 请求应使用的代理地址；返回 None 表示不使用代理"""
    if config.decision_proxy is True:
        proxy = get_plugin_config(SetuProxyConfig).setu_proxy
        return proxy or None
    if config.decision_proxy is False:
        return None
    return config.decision_proxy
