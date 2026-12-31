from typing import Any, Optional

from nonebot import get_plugin_config
from pydantic import BaseModel, field_validator, model_validator


class CommandPrefixConfig(BaseModel):
    """展示用指令前缀配置（环境变量 COMMAND_START / COMMAND_PREFIX）。"""

    command_start: list[str] = ["/"]
    # 展示用指令前缀（环境变量 COMMAND_PREFIX）：markdown 按钮、<qqbot-cmd-input> 以及本地化文本中的
    # {__prefix__} 都使用它。必须是 COMMAND_START 中的一个前缀，且只能设置一个；留空时由
    # get_command_prefix() 固定选择一个前缀，避免直接读取 COMMAND_START（set）导致的随机顺序。
    command_prefix: Optional[str] = None

    @field_validator("command_prefix", mode="before")
    @classmethod
    def _normalize_command_prefix(cls, value: Any) -> Any:
        """空字符串视为未设置"""
        if isinstance(value, str):
            return value.strip() or None
        return value

    @model_validator(mode="after")
    def _validate_command_prefix(self) -> "CommandPrefixConfig":
        """COMMAND_PREFIX 必须属于 COMMAND_START"""
        if self.command_prefix is not None and self.command_prefix not in self.command_start:
            raise ValueError(
                f"COMMAND_PREFIX（{self.command_prefix!r}）必须是 COMMAND_START（{self.command_start!r}）中的一个前缀",
            )
        return self


class Config(CommandPrefixConfig):
    """Plugin Config Here"""

    baidu_api_key: str
    baidu_secret_key: str
    superusers: set[str]


config = get_plugin_config(Config)
