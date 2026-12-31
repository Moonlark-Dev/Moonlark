from .config import config


def get_command_prefix() -> str:
    """获取展示用的指令前缀（固定值）。

    NoneBot 的 COMMAND_START 是 set，转成 list 后元素顺序受 Python hash 随机化影响，
    直接取第一个元素会在每次启动时随机变化。这里固定选择：配置了 COMMAND_PREFIX
    就用它；否则优先用 ``/``（如果它在 COMMAND_START 中），再否则按字典序取第一个。
    """
    if config.command_prefix:
        return config.command_prefix
    starts = sorted(config.command_start)
    if not starts:
        return "/"
    return "/" if "/" in starts else starts[0]
