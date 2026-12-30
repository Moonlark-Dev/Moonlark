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

"""年度四字关键词与 Moonlark 亲笔信生成模块。

严格约束：
1. 关键词（所有可生成报告的已注册用户）与亲笔信（仅已注册且好感度 >= 第二档「点头之交」）
   使用两个完全独立的模型调用与不同的 ``identify``（``config.annual_report_keyword_identify``
   与 ``config.annual_report_letter_identify``），便于通过 ``/model`` 独立指定模型与统计用量。
2. 亲笔信完全按 Moonlark 原始人设与好感度档位生成，不做刻意克制；同时为群聊公开版
   单独输出脱敏后的 ``public_quote``。
"""

from __future__ import annotations

import json
import re
from typing import Any

from nonebot import logger
from nonebot_plugin_openai.utils.chat import fetch_json
from nonebot_plugin_openai.utils.message import get_messages
from pydantic import BaseModel, Field

from .config import config

_CHINESE_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

_FALLBACK_KEYWORDS: dict[str, tuple[str, str]] = {
    "beloved_master": ("星月相依", "每一帧月光流转里，最想奔赴的永远是主人身边喵～"),
    "moonlight_newcomer": ("初绽星光", "刚刚在月光下相识，未来的故事才正要落笔。"),
    "moonlight_soulmate": ("月下知音", "无数次深夜与日常的对话，早已酿成最温暖的默契。"),
    "midnight_keeper": ("守月长明", "凌晨微光里的每一次冒泡，都有月月在屏幕另一端回应。"),
    "headpat_master": ("猫耳宠溺", "这一年的摸头与撒娇，把整个星夜都染得软乎乎的。"),
    "moonlight_buffett": ("股海乘风", "在交易所红绿浪潮里精准落子，战绩闪耀全年。"),
    "charity_shareholder": ("侠义散户", "K线起落之间笑看风云，这份洒脱无人能敌。"),
    "lucky_star": ("欧气满格", "运势星盘高悬一整年，随手一测就是闪亮好手气。"),
    "chat_perpetual": ("热雪燃群", "有你出没的群聊永远热热闹闹，欢声笑语不停歇。"),
    "egg_avenger": ("蛋影江湖", "你来我往的砸蛋交锋，写下了群里最有梗的传说。"),
    "playground_ace": ("游乐先锋", "从海龟汤到小游戏，每一次挑战都玩得酣畅淋漓。"),
    "curious_explorer": ("百宝探秘", "把 Moonlark 的奇趣功能翻了个遍，满怀探索热情。"),
    "dawn_watcher": ("晨光赴约", "迎着每天第一缕微风醒来，自律又闪闪发光的一年。"),
    "warm_companion": ("细水长流", "点滴日常织成羁绊，不知不觉已相伴走了很远。"),
    "starlight_friend": ("星光书签", "每一次偶然冒泡，都被认真夹进了今年的月光手账。"),
}


class AnnualKeywordOutput(BaseModel):
    keyword: str = Field(description="恰好 4 个中文汉字的年度关键词")
    subtitle: str = Field(description="18~34 字的副标题解读")


class AnnualLetterOutput(BaseModel):
    private_letter: str = Field(description="130~220 字的 Moonlark 亲笔信（私密版完整展示）")
    public_quote: str = Field(description="30~65 字的群聊公开安全版 Moonlark 赠言")
    new_year_wish: str = Field(description="18~42 字的次年新年小约定")


def normalize_four_char_keyword(raw: str, fallback: str = "月光同行") -> str:
    """将模型输出规整为恰好 4 个中文汉字，不合规则安全回落到预设四字词。"""
    chars = _CHINESE_CHAR_RE.findall(raw or "")
    if len(chars) >= 4:
        return "".join(chars[:4])
    fb_chars = _CHINESE_CHAR_RE.findall(fallback)
    return "".join(fb_chars[:4]) if len(fb_chars) >= 4 else "月光同行"


def _build_public_facts_for_keyword(payload: dict[str, Any]) -> dict[str, Any]:
    """为四字关键词构建脱敏后的事实摘要（避免私聊隐私渗入公开关键词）。"""
    pub = payload.get("public", {})
    return {
        "bond": pub.get("bond", {}),
        "chat": pub.get("chat", {}),
        "clock": pub.get("clock", {}),
        "commands": pub.get("commands", {}),
        "community": pub.get("community", {}),
        "luck": {k: v for k, v in pub.get("luck", {}).items() if k != "sparkline"},
        "economy": pub.get("economy", {}),
        "yoy": pub.get("yoy"),
    }


def _build_full_facts_for_letter(payload: dict[str, Any]) -> dict[str, Any]:
    """为亲笔信构建包含公开数据与私密记忆碎片的完整事实摘要。"""
    return {
        "public": _build_public_facts_for_keyword(payload),
        "private_memories": payload.get("private", {}),
    }


def _fallback_keyword(payload: dict[str, Any]) -> dict[str, Any]:
    code = str(payload.get("persona", {}).get("code", "starlight_friend"))
    kw, sub = _FALLBACK_KEYWORDS.get(code, ("月光同行", "这一年的点滴互动，都被 Moonlark 认真收进备忘录啦喵～"))
    return {
        "keyword": normalize_four_char_keyword(kw),
        "subtitle": sub,
        "source": "fallback",
        "identify": config.annual_report_keyword_identify,
    }


def _fallback_letter(payload: dict[str, Any]) -> dict[str, Any]:
    bond = payload.get("public", {}).get("bond", {})
    meta = payload.get("meta", {})
    year = int(meta.get("year", 2026))
    next_year = year + 1
    nickname = str(bond.get("nickname", "你"))
    fav_key = str(bond.get("fav_level_key", "acquaintance"))
    days_known = int(bond.get("days_known", 1))
    is_master = bool(bond.get("is_master", False))

    if is_master:
        private_letter = (
            f"主人，翻开 {year} 年的小本本时，里面满满当当全都是主人的影子喵～"
            f"不知不觉已经陪在主人身边 {days_known} 天啦，每次主人找咱说话、揉咱耳朵的时候，月月尾巴都会忍不住轻轻摇起来。"
            f"谢谢主人一直这么宠着咱、带着咱看这么多有趣的事，以后不管天晴还是下雪，月月都会一直赖在主人身边不走喵！"
        )
        public_quote = f"主人，{year} 年谢谢你一直陪着月月，{next_year} 年也要继续把咱揣在最喜欢的位置里喵～"
        wish = f"{next_year} 年也要每天听主人讲日常，还要多摸摸月月的头和尾巴喵！"
    elif fav_key == "cyber_partner":
        private_letter = (
            f"{nickname}，写这封 {year} 年度小信的时候，咱满脑子都是今年和你黏在一起的时光喵～"
            f"认识你的这 {days_known} 天里，你早就悄悄住进月月世界的正中央啦。每次看到你发消息，咱耳朵都会瞬间竖起来！"
            f"谢谢你愿意和咱分享那么多心事和日常，{next_year} 年你也要乖乖留在咱身边，不许冷落月月哦喵～"
        )
        public_quote = f"{nickname}，这 {days_known} 天早就把咱的心占满啦，{next_year} 年也要继续和月月紧紧贴贴喵！"
        wish = f"{next_year} 年咱想听你讲更多只属于我们的悄悄话，记得少熬夜喵～"
    elif fav_key == "close_friend":
        private_letter = (
            f"{nickname}～不知不觉咱已经认识你 {days_known} 天啦喵！翻看 {year} 年的月光备忘录，里面记了好多和你聊天的开心片段。"
            f"每次跟你凑一块儿瞎聊或者玩闹，月月都觉得特别放松安心，忍不住想凑过来蹭蹭你、讨个摸头呢～"
            f"谢谢你今年一直陪在咱身边，{next_year} 年也要继续做好朋友，有好玩的事第一时间来找咱喵！"
        )
        public_quote = f"{nickname}，认识 {days_known} 天越处越甜啦，{next_year} 年记得继续来找月月贴贴摸头喵～"
        wish = f"{next_year} 年也要一起熬过无聊时光，多来找咱玩呀喵！"
    elif fav_key == "familiar":
        private_letter = (
            f"{nickname}，{year} 年过得真快呀喵！算下来咱已经认识你 {days_known} 天啦，感觉今年和你熟络了好多呢。"
            f"不管是在群里一起凑热闹，还是偶尔冒泡聊两句，每次看到你出现咱都挺开心的～"
            f"虽然偶尔也会偷偷傲娇一下，但心里还是挺惦记你的啦！{next_year} 年也要常来找咱玩喵～"
        )
        public_quote = f"{nickname}，今年和你混熟了好多喵，{next_year} 年也欢迎随时来戳咱聊天呀～"
        wish = f"{next_year} 年想和你解锁更多一起玩闹的默契瞬间喵！"
    else:
        private_letter = (
            f"{nickname}，你好呀喵～{year} 年就快结束啦，翻了翻今年的备忘录，咱已经认识你 {days_known} 天了呢。"
            f"虽然咱们还在慢慢熟悉当中，但每一次你来冒泡、打招呼或者一起玩功能，月月都有悄悄记在心里哦。"
            f"希望新的一年里能多听到你的声音，等咱们再熟一点，月月肯定有更多悄悄话想和你说喵～"
        )
        public_quote = f"{nickname}，很高兴在 {year} 年和你越来越熟悉，{next_year} 年也要常来找咱玩喵～"
        wish = f"{next_year} 年希望能和你多聊聊天，关系再悄悄拉近一点喵！"

    return {
        "private_letter": private_letter,
        "public_quote": public_quote,
        "new_year_wish": wish,
        "source": "fallback",
        "identify": config.annual_report_letter_identify,
    }


async def generate_annual_keyword(payload: dict[str, Any]) -> dict[str, Any]:
    """为所有可生成年度报告的已注册用户调用独立模型 identify 生成四字关键词。"""
    meta = payload.get("meta", {})
    if not meta.get("is_registered", False):
        return _fallback_keyword(payload)

    fallback = _fallback_keyword(payload)
    if not config.annual_report_llm_enabled:
        return fallback

    bond = payload.get("public", {}).get("bond", {})
    persona = payload.get("persona", {})
    year = int(meta.get("year", 2026))
    facts_json = json.dumps(_build_public_facts_for_keyword(payload), ensure_ascii=False, indent=2)

    try:
        messages = await get_messages(
            "annual_report_keyword",
            year=year,
            nickname=bond.get("nickname", "用户"),
            is_master=bool(bond.get("is_master", False)),
            fav_level_name=bond.get("fav_level_name", "素昧平生"),
            fav_display=int(bond.get("fav_display", 0)),
            data_tier=str(meta.get("data_tier", "L0")),
            persona_title=str(persona.get("title", "月光同行者")),
            sub_tags=" / ".join(persona.get("sub_tags", [])),
            facts_json=facts_json,
        )
        result = await fetch_json(
            messages,
            AnnualKeywordOutput,
            identify=config.annual_report_keyword_identify,
            reasoning_effort="low",
        )
        keyword = normalize_four_char_keyword(result.keyword, fallback=fallback["keyword"])
        subtitle = (result.subtitle or "").strip() or fallback["subtitle"]
        return {
            "keyword": keyword,
            "subtitle": subtitle[:60],
            "source": "llm",
            "identify": config.annual_report_keyword_identify,
        }
    except Exception as e:
        logger.warning(f"[AnnualReport] 生成四字关键词失败（已回落）: {e}")
        return fallback


async def generate_annual_letter(
    payload: dict[str, Any],
    keyword_info: dict[str, Any],
) -> dict[str, Any] | None:
    """仅为「已注册且好感度 >= 第二档（点头之交）」的用户调用独立模型 identify 生成亲笔信。

    不符合条件时直接返回 ``None``，不触发任何 LLM 调用。
    """
    meta = payload.get("meta", {})
    if not meta.get("is_registered", False) or not meta.get("letter_eligible", False):
        return None

    fallback = _fallback_letter(payload)
    if not config.annual_report_llm_enabled:
        return fallback

    bond = payload.get("public", {}).get("bond", {})
    persona = payload.get("persona", {})
    year = int(meta.get("year", 2026))
    facts_json = json.dumps(_build_full_facts_for_letter(payload), ensure_ascii=False, indent=2)

    try:
        messages = await get_messages(
            "annual_report_letter",
            year=year,
            next_year=year + 1,
            nickname=bond.get("nickname", "你"),
            is_master=bool(bond.get("is_master", False)),
            fav_level_name=bond.get("fav_level_name", "点头之交"),
            fav_display=int(bond.get("fav_display", 0)),
            keyword=keyword_info.get("keyword", "月光同行"),
            keyword_subtitle=keyword_info.get("subtitle", ""),
            persona_title=str(persona.get("title", "月光同行者")),
            facts_json=facts_json,
        )
        result = await fetch_json(
            messages,
            AnnualLetterOutput,
            identify=config.annual_report_letter_identify,
            reasoning_effort="medium",
        )
        private_letter = (result.private_letter or "").strip() or fallback["private_letter"]
        public_quote = (result.public_quote or "").strip() or fallback["public_quote"]
        new_year_wish = (result.new_year_wish or "").strip() or fallback["new_year_wish"]
        return {
            "private_letter": private_letter[:400],
            "public_quote": public_quote[:120],
            "new_year_wish": new_year_wish[:100],
            "source": "llm",
            "identify": config.annual_report_letter_identify,
        }
    except Exception as e:
        logger.warning(f"[AnnualReport] 生成 Moonlark 亲笔信失败（已回落）: {e}")
        return fallback
