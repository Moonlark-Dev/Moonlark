from typing import Any, Optional

from nonebot import get_plugin_config
from pydantic import BaseModel, field_validator


class RuaReactionConfig(BaseModel):
    enjoy: str = "66"
    dodge: str = "10"
    bite: str = "128074"
    pending: str = "181"


class JudgeReactionConfig(BaseModel):
    add: str = "66"
    sub: str = "106"


class Config(BaseModel):
    """Plugin Config Here"""

    command_start: list[str] = ["/"]
    metaso_api_key: str = ""
    napcat_bot_ids: list[str] = []
    # VM 远程执行服务配置
    vm_api_url: str = ""  # VM 服务地址，如 http://localhost:8000
    vm_api_token: str = ""  # VM API 鉴权 Token
    moonlark_api_base: str = "http://localhost:8080"  # Moonlark API 基础地址
    rua_reaction_config: RuaReactionConfig = RuaReactionConfig()
    judge_reaction_config: JudgeReactionConfig = JudgeReactionConfig()
    # 合并转发消息自动总结阈值（字符数），超过此长度的转发消息将调用 AI 生成摘要
    forward_summary_threshold: int = 2000
    # Meme-Search 外部梗图源配置
    meme_search_base_url: str = "https://meme-search.xxtg666.top"
    # 和风天气 API Key（https://dev.qweather.com），不填写则天气相关功能不启用
    qweather_api_key: str = ""
    # 和风天气 API Host：标准订阅为账号专属域名（如 https://xxxx.re.qweatherapi.com），
    # 不填写则使用公共地址 devapi.qweather.com（公共地址自 2026 年起逐步停用）
    qweather_api_host: Optional[str] = None
    # 和风天气 GeoAPI Host（城市搜索）：专属 Host 通常不提供城市搜索接口，
    # 需要时可单独指定；不填写则使用公共地址 geoapi.qweather.com
    qweather_geo_api_host: Optional[str] = None
    # Moonlark 所在地区的经纬度，不填写则不启用所在地每日天气
    moonlark_latitude: Optional[float] = None
    moonlark_longitude: Optional[float] = None
    # 用户主动私聊后的静默时长（小时）：在这段时间内不向其发起主动私聊，避免打扰；
    # 设为 0 或负数表示关闭该限制
    proactive_chat_user_active_cooldown_hours: float = 12.0
    # 戳一戳冷却：同一会话在 poke_cooldown_seconds 秒内被戳时，窗口内第 n+1 次被戳
    # 触发回复的概率为 poke_cooldown_decay ** n（第一次为 1）；窗口过后重新计数。
    # poke_cooldown_seconds <= 0 或 poke_cooldown_decay >= 1 时关闭该冷却
    poke_cooldown_seconds: float = 60.0
    poke_cooldown_decay: float = 0.5
    # 主动私聊「继续聊」开关：对最近一段时间聊过较多内容的好友，用 Decisions API
    # 判断是否值得顺着刚才的话题再主动开口；这类主动私聊同样占用该时段的名额并计入冷却。
    # 默认开启
    proactive_chat_continue_enabled: bool = True
    # 主人（XiaoDeng3386）的账号标识，用于判断主人是否出现在当前群聊的 Message Summary 数据中
    # （会与消息记录的 user_id 或 sender_nickname 比对），判定结果写入 ChatGroup.master_present。
    # 不填写时不在会话元数据中生成「主人是否在当前会话」指示；私聊始终不生成
    chat_master_user_id: str = ""

    @field_validator(
        "qweather_api_host",
        "qweather_geo_api_host",
        "moonlark_latitude",
        "moonlark_longitude",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: Any) -> Any:
        if value == "":
            return None
        return value


config = get_plugin_config(Config)
