# 经济系统（VimCoin）

VimCoin（vi）是 Moonlark 唯一的通用货币，由多个插件共同产出与消耗。这个页面记录
当前的平衡目标、主要收支项与调参入口，改动经济数值时请同步更新。

## 平衡目标

以「每天签到一次、玩 2~3 局小游戏」的活跃玩家为参考：

| 阶段 | 等级 / 好感度 | 目标日收入 | 说明 |
| --- | --- | --- | --- |
| 新玩家 | L1 左右、好感度 ~0.1 | 20~50 vi | 能在一两天内买到最便宜的道具 |
| 中期玩家 | L5~10、好感度 0.2~0.4 | 60~110 vi | 礼物 / 装备需要数天积累 |
| 高等级玩家 | L20+、好感度 0.5+ | 100~150 vi | 收入上限约为新玩家的 3 倍 |

小游戏单局奖励不超过 **40vi**，每个玩家每天从小游戏获得的总量不超过 **80vi**，
避免反复刷简单玩法无限产出。签到、海龟汤、烫手山芋等其它来源保持原有量级。

> 自 2026-12-20 起，签到 VimCoin / 经验公式不再读取好感度（固定使用旧公式的
> 下限 0.1，即展示值 100），避免「好感度 → 签到收入 → 礼物 → 好感度」的长期
> 正反馈；细节见 [`docs/favorability.md`](favorability.md)。

## 生产数据（2026-12-05）

| 指标 | 数值 |
| --- | --- |
| 已注册用户 | 71 |
| VimCoin 总量 | 78,386.93 |
| 中位数 | 28.9 |
| 前 2 名持有 | 64,626.70（82.45%） |
| VimCoin < 10 的用户 | 23 |
| VimCoin ≥ 1000 的用户 | 5 |

数据说明收入高度集中在少数长期活跃用户手中。由于生产库只读，本次没有调整历史余额，
而是通过压缩高等级玩家的签到收入曲线、给小游戏加单局 / 每日上限来收紧后续产出。

## 主要产出

| 来源 | 数值 | 入口 |
| --- | --- | --- |
| 每日签到 | 期望约 19~57vi/天，随等级、连续天数上升（不再随好感度变化），15 天封顶 | `nonebot_plugin_sign/__main__.py` 的 `_sign_vim_formula` |
| 小游戏 | 单局 ≤40vi，每日 ≤80vi | `nonebot_plugin_minigame_api/session.py` |
| 海龟汤 | 解出者 +20vi（开局 10vi、每条提示 2vi） | `nonebot_plugin_turtle_soup/config.py` |
| 文字推理 / 猜有无 | 答对 +3vi | `nonebot_plugin_missing_abbreviations`、`nonebot_plugin_has_or_not` |
| 烫手山芋 | 按风险档位每个操作 0~30vi | `nonebot_plugin_sweet_potato/logic.py` |
| 21点 | 参与 +2vi，获胜者额外 +6vi（单局最多 8vi） | `nonebot_plugin_blackjack/config.py` |
| 交易所 | 玩家之间买卖股票，价格涨跌由市场决定（长期不是净产出） | `nonebot_plugin_trade` |

## 主要消耗

| 去向 | 数值 | 入口 |
| --- | --- | --- |
| 商店 | 鸡蛋 15、骰子 30、牛奶 35、临时屏障 150、礼物 200~900 | `nonebot_plugin_shop/goods.py` |
| 合成机 | 臭鸡蛋 10、臭鸡蛋 Ex 20、蛋糕 100（另需材料） | `nonebot_plugin_craft/recipes.py` |
| 人品重算 | 60 / 120 / 180vi（每天最多 3 次） | `nonebot_plugin_jrrp/config.py` |
| 掷骰子 | 每次消耗一个骰子（30vi），期望返还约 +4.75vi | `nonebot_plugin_roll` |
| 倒地救援 | 50vi | `nonebot_plugin_larkuser/utils/downed.py` |
| 交易所手续费 | 每笔 1% | `nonebot_plugin_trade/config.py` |
| 市场手续费 | 成交额 1% | `nonebot_plugin_market/__main__.py` |
| 海龟汤 | 开局 10vi、每条提示 2vi | `nonebot_plugin_turtle_soup/config.py` |

## 小游戏接入约定

所有需要计入小游戏积分 / 发放 VimCoin 的玩法都通过 `nonebot_plugin_minigame_api`：

```python
from nonebot_plugin_minigame_api import create_minigame_session

session = await create_minigame_session(user_id, "game-id")
# ... 游戏过程 ...
time, points = await session.finish(base_score, reward_rate)
```

- `base_score` 是本局的基础积分，**不要**再乘 VimCoin 倍率；时间系数由 session
  统一计算（0 秒 1.2 倍，30 分钟降到 0.5 倍并保持）。
- `reward_rate` 只影响 VimCoin，不进入积分；单局奖励仍受 40vi 上限约束。
- 失败局传 `success=False`，只记录游玩时长，不计入成功次数、不发奖励。
- 积分不设上限，但应当有界：例如关灯挑战按棋盘面积与参考步数计算（单局 ≤14,580）。

当前已接入的玩法：`2048`、`defuse-tnt`、`manual-copy`、`wordle`、`ftt`、`tol`、`sudoku`。

## 验证

```bash
# 小游戏 / 签到 / 数独 / 关灯 / 寻津指径的数值回归
pytest tests/test_economy_balance.py -v

# 补签费用仍按签到奖励公式折算
pytest tests/test_sign_resign_cost.py -v

# 新增表需要迁移
nb orm upgrade
nb orm check   # 应输出「没有检测到新的升级操作」
```
