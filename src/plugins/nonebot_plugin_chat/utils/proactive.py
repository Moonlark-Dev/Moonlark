"""主动私聊档位与冷却规则

档位用于让用户自己调节 Moonlark 主动私聊的频率：

- ``more``：更频繁，冷却时间缩短为标准档的一半；只有好感度足够高时才可选择；
- ``standard``：默认档位，沿用原有的好感度分级冷却；
- ``less``：更少打扰，冷却时间延长为标准档的两倍；
- ``off``：不再发起主动私聊。

所有档位都保留好感度区分：好感度低于 ``0.051`` 时无论如何都不会主动私聊；
已经选择了 ``more`` 但好感度下降到门槛以下的用户，实际按 ``standard`` 档执行。
"""

from __future__ import annotations

# 默认档位
DEFAULT_PROACTIVE_TIER = "standard"
# 可选档位（按 help / 错误提示中的展示顺序）
PROACTIVE_TIERS = ("more", "less", "standard", "off")
# 选择 more 档所需的最低好感度
MORE_TIER_MIN_FAVORABILITY = 0.301
# 分级冷却时间（小时）：好感度越高，冷却越短
COOLDOWN_TIERS = ((0.301, 24.0), (0.151, 48.0), (0.051, 72.0))
# 各档位相对标准档的冷却倍率
TIER_COOLDOWN_MULTIPLIERS = {"more": 0.5, "standard": 1.0, "less": 2.0}


def normalize_tier(tier: str | None) -> str:
    """把任意输入归一化为合法档位，未知值回退到默认档位"""
    normalized = (tier or "").strip().lower()
    if normalized in PROACTIVE_TIERS:
        return normalized
    return DEFAULT_PROACTIVE_TIER


def get_base_cooldown_hours(favorability: float) -> float:
    """按好感度取标准档的冷却时间（小时）

    好感度 < 0.051 时不允许主动私聊，返回无限大。
    """
    for threshold, hours in COOLDOWN_TIERS:
        if favorability >= threshold:
            return hours
    return float("inf")


def can_use_tier(tier: str, favorability: float) -> bool:
    """检查当前好感度是否允许选择指定档位"""
    if normalize_tier(tier) == "more":
        return favorability >= MORE_TIER_MIN_FAVORABILITY
    return True


def get_effective_tier(tier: str | None, favorability: float) -> str:
    """结合好感度得到实际生效的档位

    好感度不足时不允许以 ``more`` 档运行，回退到 ``standard`` 档。
    """
    normalized = normalize_tier(tier)
    if normalized == "more" and not can_use_tier(normalized, favorability):
        return DEFAULT_PROACTIVE_TIER
    return normalized


def get_cooldown_hours(favorability: float, tier: str | None = DEFAULT_PROACTIVE_TIER) -> float:
    """根据好感度与档位获取主动私聊冷却时间（小时）

    好感度 < 0.051 时返回无限大；``off`` 档同样返回无限大（不主动私聊）。
    """
    effective_tier = get_effective_tier(tier, favorability)
    if effective_tier == "off":
        return float("inf")
    base_hours = get_base_cooldown_hours(favorability)
    if base_hours == float("inf"):
        return base_hours
    return base_hours * TIER_COOLDOWN_MULTIPLIERS[effective_tier]
