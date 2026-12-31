import httpx

from ..config import config, resolve_proxy

# 与 nonebot_plugin_openai.utils.client 相同的用法：模块级共享客户端
client = httpx.AsyncClient(
    base_url=config.decision_base_url.rstrip("/"),
    timeout=config.decision_timeout,
    proxy=resolve_proxy(),
    headers={"User-Agent": "Moonlark/0.1.0 (https://github.com/Moonlark-Dev/Moonlark)"},
)
