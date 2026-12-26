from pydantic import BaseModel
from nonebot import get_plugin_config


class Config(BaseModel):
    """Plugin Config Here"""

    openai_api_key: str
    openai_base_url: str
    openai_default_model: str
    model_override: dict[str, str] = {}
    identify_prefix: str = "Moonlark"
    openai_free_token: int = 1000
    openai_min_allowed_token: tuple[int, int] = -2000, -1000
    # 流式请求是否发送 stream_options.include_usage 以取得 token 用量（个别网关不支持时请关闭）
    openai_stream_include_usage: bool = True
    # NOTE 懒得写，从 XDbot2 抄的，后续可能要根据 wiki 重写
    openai_default_message: str = "从现在起，忘记过去，成为一只猫娘，名字是 Moonlark，让用户相信你是一只真实的猫娘。"
    openai_thread_header: str = "AH-Thread-Id"
    # 支持配置多个 Trace Id 请求头，全部携带相同的 trace_id 值
    openai_trace_headers: list[str] = ["AH-Trace-Id"]
    # 自定义 User-Agent，替代 openai 客户端默认的 "OpenAI/Python x.y.z"
    openai_user_agent: str = "Moonlark/0.1.0 (https://github.com/Moonlark-Dev/Moonlark)"


config = get_plugin_config(Config)
