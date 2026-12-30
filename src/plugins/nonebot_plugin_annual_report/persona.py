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

"""年度人格称号引擎与数据丰度降级判定（纯函数，便于单测）。"""

from __future__ import annotations

from typing import Any, Literal

DataTier = Literal["L0", "L1", "L2", "L3"]


# 主题色板：绘本 / 美术展主视觉式的「长夜 → 破晓 → 白昼手帐」情绪色谱
# - bg_*：带紫调的靛蓝长夜（避免死黑），accent：月光暖金，secondary：冰蓝星光
# - dawn / blush：夜色褪去时的雾紫与晨光蜜桃，用于长图中段的破晓过渡
# - paper / ink / paper_accent / seal：手帐内页的棉纸底色、墨色、点缀色与朱砂印泥
PERSONA_THEMES: dict[str, dict[str, str]] = {
    "moonlight": {
        "accent": "#F0CF8E",
        "accent_soft": "rgba(240, 207, 142, 0.16)",
        "secondary": "#A9C8EC",
        "bg_start": "#0A0F24",
        "bg_mid": "#141B3C",
        "bg_end": "#0D1330",
        "dawn": "#4B3F6E",
        "blush": "#E9BCA2",
        "paper": "#F5EEE2",
        "ink": "#232637",
        "paper_accent": "#A0702C",
        "seal": "#B8412F",
        "badge_bg": "linear-gradient(135deg, #F0CF8E, #C99A4E)",
        "badge_fg": "#1B1206",
    },
    "sakura": {
        "accent": "#F2BFC8",
        "accent_soft": "rgba(242, 191, 200, 0.16)",
        "secondary": "#E9D3B4",
        "bg_start": "#170F1E",
        "bg_mid": "#25172E",
        "bg_end": "#1A1124",
        "dawn": "#6B3F62",
        "blush": "#F1C2B4",
        "paper": "#F7EFEA",
        "ink": "#2E2230",
        "paper_accent": "#A24C66",
        "seal": "#B23A4E",
        "badge_bg": "linear-gradient(135deg, #F2BFC8, #C98B9B)",
        "badge_fg": "#240D15",
    },
    "midnight": {
        "accent": "#B9D6F2",
        "accent_soft": "rgba(185, 214, 242, 0.16)",
        "secondary": "#EBD3A2",
        "bg_start": "#070D1F",
        "bg_mid": "#0F1A38",
        "bg_end": "#0A1230",
        "dawn": "#3E4775",
        "blush": "#E4C0AE",
        "paper": "#F3EFE6",
        "ink": "#1E2639",
        "paper_accent": "#305F8E",
        "seal": "#B8412F",
        "badge_bg": "linear-gradient(135deg, #B9D6F2, #7EA6CF)",
        "badge_fg": "#071324",
    },
    "solar": {
        "accent": "#F2BE7C",
        "accent_soft": "rgba(242, 190, 124, 0.17)",
        "secondary": "#F3DCA8",
        "bg_start": "#1A1018",
        "bg_mid": "#2A1A24",
        "bg_end": "#1C121A",
        "dawn": "#71405A",
        "blush": "#F2B98F",
        "paper": "#F7EEE1",
        "ink": "#2E2220",
        "paper_accent": "#AA5C28",
        "seal": "#BA3B2E",
        "badge_bg": "linear-gradient(135deg, #F0C47F, #D98F47)",
        "badge_fg": "#261203",
    },
    "emerald": {
        "accent": "#A8DCC4",
        "accent_soft": "rgba(168, 220, 196, 0.16)",
        "secondary": "#EAD3A4",
        "bg_start": "#08151A",
        "bg_mid": "#0F2429",
        "bg_end": "#0A181D",
        "dawn": "#2F4F5C",
        "blush": "#E3C9A6",
        "paper": "#F2F0E5",
        "ink": "#1F2A2A",
        "paper_accent": "#2C6F59",
        "seal": "#B2433B",
        "badge_bg": "linear-gradient(135deg, #9CD4BC, #6BAE95)",
        "badge_fg": "#051F17",
    },
    "aurora": {
        "accent": "#C9D8F0",
        "accent_soft": "rgba(201, 216, 240, 0.16)",
        "secondary": "#EBCF97",
        "bg_start": "#0C1022",
        "bg_mid": "#171E3C",
        "bg_end": "#0E132C",
        "dawn": "#4A4D7E",
        "blush": "#E6C3B4",
        "paper": "#F3F0EA",
        "ink": "#20263A",
        "paper_accent": "#465D8A",
        "seal": "#B8412F",
        "badge_bg": "linear-gradient(135deg, #BFD0E8, #92ADD4)",
        "badge_fg": "#0E1626",
    },
}


def determine_data_tier(payload: dict[str, Any]) -> DataTier:
    """根据用户全年互动丰度划分为 L0 / L1 / L2 / L3，用于动态裁剪版面。"""
    pub = payload.get("public", {})
    priv = payload.get("private", {})

    chat_pub = pub.get("chat", {})
    chat_priv = priv.get("chat", {})
    cmd = pub.get("commands", {})
    comm = pub.get("community", {})
    eco = pub.get("economy", {})
    luck = pub.get("luck", {})

    chat_signals = (
        int(chat_pub.get("fav_judge_total", 0))
        + int(chat_pub.get("proactive_count", 0)) * 2
        + int(chat_pub.get("rua_count", 0))
        + int(chat_pub.get("session_event_count", 0)) * 2
        + int(chat_pub.get("daily_stat_msg_count", 0))
        + int(chat_priv.get("private_event_count", 0)) * 3
    )

    other_signals = (
        int(cmd.get("total_calls", 0))
        + int(comm.get("chatterbox_messages", 0)) // 10
        + int(luck.get("days_recorded", 0))
        + int(eco.get("total_sign_count", 0))
        + int(comm.get("egg_thrown", 0))
        + int(comm.get("egg_received", 0))
        + int(comm.get("wife_count", 0))
        + int(comm.get("wakeup_days", 0))
        + int(eco.get("minigame_success", 0))
        + int(eco.get("turtle_soup_count", 0))
        + int(eco.get("sweet_potato_holds", 0))
    )

    fav_display = int(pub.get("bond", {}).get("fav_display", 0))

    if (chat_signals >= 12 or fav_display >= 51) and (chat_signals + other_signals >= 25):
        return "L3"
    if chat_signals >= 5 or other_signals >= 20 or fav_display >= 15:
        return "L2"
    if chat_signals + other_signals >= 3 or fav_display >= 1:
        return "L1"
    return "L0"


def _collect_sub_tags(payload: dict[str, Any]) -> list[str]:
    pub = payload.get("public", {})
    bond = pub.get("bond", {})
    chat = pub.get("chat", {})
    cmd = pub.get("commands", {})
    comm = pub.get("community", {})
    luck = pub.get("luck", {})
    eco = pub.get("economy", {})
    clock = pub.get("clock", {})

    tags: list[str] = []
    if bond.get("is_master"):
        tags.append("唯一的主人")
    if bond.get("fav_level_key") == "cyber_partner":
        tags.append("灵魂耦合")
    elif bond.get("fav_level_key") == "close_friend":
        tags.append("猫娘挚友")
    if int(chat.get("proactive_count", 0)) >= 3:
        tags.append("被月月惦记")
    if int(chat.get("diary_mentions", 0)) + int(chat.get("blog_mentions", 0)) > 0:
        tags.append("日记主角")
    if float(clock.get("night_owl_ratio", 0.0)) >= 0.25:
        tags.append("深夜常客")
    if int(chat.get("rua_count", 0)) >= 15:
        tags.append("摸头达人")
    if int(luck.get("perfect_count", 0)) >= 2 or float(luck.get("average", 0.0)) >= 65:
        tags.append("欧气认证")
    if int(luck.get("reroll_total", 0)) >= 5:
        tags.append("逆天改命")
    if int(comm.get("chatterbox_messages", 0)) >= 500:
        tags.append("群聊气氛组")
    if int(comm.get("wakeup_days", 0)) >= 15:
        tags.append("早起标兵")
    if int(comm.get("egg_thrown", 0)) + int(comm.get("egg_received", 0)) >= 10:
        tags.append("鸡蛋江湖")
    if int(cmd.get("unique_commands", 0)) >= 12:
        tags.append("功能探险家")
    if eco.get("trade_active"):
        roi = float(eco.get("trade_roi", 0.0))
        if roi >= 20:
            tags.append("月光股神")
        elif roi <= -20:
            tags.append("慈善散户")
    if int(eco.get("turtle_soup_count", 0)) >= 3:
        tags.append("海龟汤侦探")

    if not tags:
        tags.append("月光同行者")
    return tags[:3]


def assign_persona(payload: dict[str, Any], tier: DataTier) -> dict[str, Any]:
    """依据用户全维度行为特征评选年度专属人格称号、主题色与插画。"""
    pub = payload.get("public", {})
    bond = pub.get("bond", {})
    chat = pub.get("chat", {})
    cmd = pub.get("commands", {})
    comm = pub.get("community", {})
    luck = pub.get("luck", {})
    eco = pub.get("economy", {})
    clock = pub.get("clock", {})

    sub_tags = _collect_sub_tags(payload)
    fav_display = int(bond.get("fav_display", 0))
    proactive_count = int(chat.get("proactive_count", 0))
    rua_count = int(chat.get("rua_count", 0))
    chatterbox_msgs = int(comm.get("chatterbox_messages", 0))
    egg_total = int(comm.get("egg_thrown", 0)) + int(comm.get("egg_received", 0))
    night_ratio = float(clock.get("night_owl_ratio", 0.0))
    clock_samples = int(clock.get("total_samples", 0))
    luck_avg = float(luck.get("average", 0.0))
    luck_days = int(luck.get("days_recorded", 0))
    unique_cmds = int(cmd.get("unique_commands", 0))
    wakeup_days = int(comm.get("wakeup_days", 0))
    turtle_count = int(eco.get("turtle_soup_count", 0))
    minigame_wins = int(eco.get("minigame_success", 0)) + int(eco.get("sweet_potato_holds", 0))

    if bond.get("is_master"):
        code, title, theme_key, illustration, summary = (
            "beloved_master",
            "星月归宿",
            "moonlight",
            "hero",
            "无论过了多少个日夜，你都是 Moonlark 心里最特别、最想第一时间扑过去的主人喵～",
        )
    elif tier == "L0":
        code, title, theme_key, illustration, summary = (
            "moonlight_newcomer",
            "月光新旅人",
            "midnight",
            "postcard",
            "刚刚在月光下与你打了个照面，明年的精彩故事才正要翻开第一页喵～",
        )
    elif fav_display >= 301 or (fav_display >= 151 and proactive_count >= 3):
        code, title, theme_key, illustration, summary = (
            "moonlight_soulmate",
            "月下知音",
            "moonlight",
            "hero",
            "一整年的碎碎念、心事与默契，早已把你稳稳放进了 Moonlark 世界的正中央。",
        )
    elif clock_samples >= 15 and night_ratio >= 0.32:
        code, title, theme_key, illustration, summary = (
            "midnight_keeper",
            "深夜守月人",
            "midnight",
            "hero",
            "在万籁俱寂的凌晨里，屏幕微光和 Moonlark 一起陪你数过无数颗星星。",
        )
    elif rua_count >= 30:
        code, title, theme_key, illustration, summary = (
            "headpat_master",
            "专业撸猫大师",
            "sakura",
            "hero",
            "被你摸过这么多次头和耳朵，连猫尾巴都要不自觉晃起来啦喵～",
        )
    elif eco.get("trade_active") and float(eco.get("trade_roi", 0.0)) >= 35.0:
        code, title, theme_key, illustration, summary = (
            "moonlight_buffett",
            "月光华尔街之狼",
            "emerald",
            "hero",
            "在 Moonlark 证券交易所乘风破浪，精准拿捏每一次涨跌脉冲！",
        )
    elif eco.get("trade_active") and float(eco.get("trade_roi", 0.0)) <= -25.0:
        code, title, theme_key, illustration, summary = (
            "charity_shareholder",
            "月光慈善股东",
            "emerald",
            "postcard",
            "用真金白银守护了交易所的流动性，这份大爱值得一枚荣誉勋章喵～",
        )
    elif luck_days >= 10 and (luck_avg >= 66.0 or int(luck.get("perfect_count", 0)) >= 3):
        code, title, theme_key, illustration, summary = (
            "lucky_star",
            "月光欧皇体",
            "solar",
            "hero",
            "这一年连运势女神都偏爱着你，每次测人品都闪着耀眼的金色欧气！",
        )
    elif chatterbox_msgs >= 1500:
        code, title, theme_key, illustration, summary = (
            "chat_perpetual",
            "群聊永动机",
            "aurora",
            "hero",
            "有你在的地方就永远不会冷场，连 Moonlark 都忍不住跟着你一起凑热闹！",
        )
    elif egg_total >= 25:
        code, title, theme_key, illustration, summary = (
            "egg_avenger",
            "鸡蛋江湖豪侠",
            "solar",
            "postcard",
            "在蛋飞蛋打的群聊江湖里留下了浓墨重彩的传说，宿敌们都要敬你三分。",
        )
    elif turtle_count >= 5 or minigame_wins >= 20:
        code, title, theme_key, illustration, summary = (
            "playground_ace",
            "游乐场大玩家",
            "aurora",
            "hero",
            "推理、手速、运气样样在线，Moonlark 的小游戏游乐场因你而沸腾！",
        )
    elif unique_cmds >= 15:
        code, title, theme_key, illustration, summary = (
            "curious_explorer",
            "全能探索家",
            "aurora",
            "hero",
            "几乎把 Moonlark 的百宝箱翻了个遍，是个充满好奇心的宝藏伙伴！",
        )
    elif wakeup_days >= 25:
        code, title, theme_key, illustration, summary = (
            "dawn_watcher",
            "晨曦守望者",
            "solar",
            "postcard",
            "总能在清晨第一缕阳光里看到你的身影，自律得让赖床猫娘佩服不已喵～",
        )
    elif fav_display >= 51:
        code, title, theme_key, illustration, summary = (
            "warm_companion",
            "温柔同行者",
            "sakura",
            "hero",
            "不紧不慢的日常陪伴，不知不觉间就已经和 Moonlark 成了知心伙伴。",
        )
    else:
        code, title, theme_key, illustration, summary = (
            "starlight_friend",
            "星光小友",
            "midnight",
            "postcard",
            "每一次不经意的冒泡与互动，都被 Moonlark 认真折进了今年的月光书签里。",
        )

    return {
        "code": code,
        "title": title,
        "theme_key": theme_key,
        "theme": PERSONA_THEMES[theme_key],
        "illustration": illustration,
        "sub_tags": sub_tags,
        "summary_line": summary,
    }
