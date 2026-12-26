"""关灯挑战的积分计算。

旧公式 ``面积 × 21600 / (1 + 步数 - √面积)`` 在步数接近 √面积 时会爆炸：
9×9 棋盘用 9 步通关可得 1,658,621 分（生产库中已有该记录），用 8 步则会除以 0。
这里改为以生成器使用的参考步数为基准的效率评分，结果恒为正且封顶 1.5 倍基础分。
"""

from __future__ import annotations

import math

# 单位面积的满分基准
SCORE_PER_CELL = 120
# 效率评分的上限倍率：实际步数少于参考步数时最多按 1.5 倍计
MAX_EFFICIENCY = 1.5


def get_reference_steps(width: int, height: int) -> int:
    """生成器的基础随机点击次数（也是玩家可以追求的效率参考）"""
    return max(1, round(math.sqrt(max(1, width) * max(1, height))))


def calculate_score(width: int, height: int, steps: int) -> int:
    """按棋盘面积与通关步数计算小游戏积分。

    :param width: 棋盘宽度
    :param height: 棋盘高度
    :param steps: 玩家实际点击次数
    :return: 小游戏积分，至少为 1
    """
    area = max(1, width) * max(1, height)
    reference = get_reference_steps(width, height)
    efficiency = min(MAX_EFFICIENCY, reference / max(1, steps))
    return max(1, round(area * SCORE_PER_CELL * efficiency))
