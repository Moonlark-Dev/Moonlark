"""数独的纯逻辑实现。

每个玩家持有自己的 :class:`SudokuGame`，不再使用模块级全局变量——旧实现里
所有玩家共享同一份题目 / 操作历史，A 的 ``reset`` 会清掉 B 的进度，也无法
回答「这局是谁从什么时候开始玩的」，因而没法接入经济系统。
"""

from __future__ import annotations

import random

from nonebot import logger

GRID_SIZE = 9
CELL_COUNT = GRID_SIZE * GRID_SIZE


def _candidates(grid: list[int], index: int) -> list[int]:
    """返回某个空格可以填入的数字"""
    row, column = divmod(index, GRID_SIZE)
    used = set(grid[row * GRID_SIZE : row * GRID_SIZE + GRID_SIZE])
    used.update(grid[column + GRID_SIZE * i] for i in range(GRID_SIZE))
    box_row, box_column = row // 3 * 3, column // 3 * 3
    for i in range(3):
        for j in range(3):
            used.add(grid[(box_row + i) * GRID_SIZE + box_column + j])
    return [value for value in range(1, 10) if value not in used]


def generate_solution() -> list[int]:
    """用回溯法生成一个完整的数独终盘"""
    grid = [0] * CELL_COUNT

    def fill(index: int) -> bool:
        if index == CELL_COUNT:
            return True
        values = _candidates(grid, index)
        random.shuffle(values)  # nosec B311
        for value in values:
            grid[index] = value
            if fill(index + 1):
                return True
            grid[index] = 0
        return False

    fill(0)
    return grid


def to_content(values: list[int]) -> dict:
    """把 81 个数字转换成模板需要的 3×3 宫结构"""
    content = {"rows": [[[[0 for _ in range(3)] for _ in range(3)] for _ in range(3)] for _ in range(3)]}
    for i, value in enumerate(values):
        content["rows"][(i // 9) // 3][(i % 9) // 3][(i // 9) % 3][(i % 9) % 3] = "" if value == 0 else str(value)
    return content


class SudokuGame:
    """一局数独。

    坐标沿用指令里的 1-based 行列号：``x`` 是列、``y`` 是行，
    内部下标为 ``(y - 1) * 9 + (x - 1)``。
    """

    def __init__(self, num_holes: int) -> None:
        self.answer = generate_solution()
        self.problem = self.answer.copy()
        for index in random.sample(range(CELL_COUNT), num_holes):  # nosec B311
            self.problem[index] = 0
        self.current = self.problem.copy()
        self.operations: list[list] = []
        self.operation_index = -1
        self.hints = 0

    @property
    def holes(self) -> int:
        """题目里挖掉的空格数，决定本局的基础积分"""
        return sum(1 for value in self.problem if value == 0)

    def change(self, x: int, y: int, value: int) -> None:
        self._truncate_redo()
        self.current[(y - 1) * 9 + x - 1] = value
        self.operations.append(["change", x, y, value])
        self.operation_index += 1

    def erase(self, x: int, y: int) -> None:
        self._truncate_redo()
        index = (y - 1) * 9 + x - 1
        self.operations.append(["erase", x, y, self.current[index]])
        self.current[index] = 0
        self.operation_index += 1

    def hint(self) -> None:
        """在第一个空格填入正确答案；提示次数会影响本局奖励倍率"""
        for index, value in enumerate(self.answer):
            if self.current[index] == 0:
                self.current[index] = value
                self.hints += 1
                return

    def reset(self) -> None:
        self._truncate_redo()
        self.operations.append(["reset", self.current.copy()])
        self.current = self.problem.copy()
        self.operation_index += 1

    def able_to_change(self, x: int, y: int) -> bool:
        return self.problem[(y - 1) * 9 + x - 1] == 0

    def able_to_undo(self) -> bool:
        return self.operation_index > -1

    def able_to_redo(self) -> bool:
        return self.operation_index < len(self.operations) - 1

    def conflict(self, x: int, y: int, value: int) -> bool:
        """检查 (x, y) 填入 value 是否与同行 / 同列 / 同宫冲突"""
        row, column = y - 1, x - 1
        row_values = self.current[row * 9 : row * 9 + 9]
        column_values = [self.current[column + 9 * i] for i in range(9)]
        box_values = [
            self.current[((row // 3) * 3 + i) * 9 + (column // 3) * 3 + j] for i in range(3) for j in range(3)
        ]

        def has_conflict(values: list[int]) -> bool:
            non_zero = [item for item in values if item != 0]
            return value in non_zero or len(non_zero) != len(set(non_zero))

        return has_conflict(row_values) or has_conflict(column_values) or has_conflict(box_values)

    def undo(self) -> None:
        operation = self.operations[self.operation_index]
        self.operation_index -= 1
        if operation[0] == "change":
            _, x, y, _ = operation
            self.current[(y - 1) * 9 + x - 1] = 0
        elif operation[0] == "erase":
            _, x, y, value = operation
            self.current[(y - 1) * 9 + x - 1] = value
        else:
            self.current = list(operation[1])

    def redo(self) -> None:
        self.operation_index += 1
        operation = self.operations[self.operation_index]
        if operation[0] == "change":
            _, x, y, value = operation
            self.current[(y - 1) * 9 + x - 1] = value
        elif operation[0] == "erase":
            _, x, y, _ = operation
            self.current[(y - 1) * 9 + x - 1] = 0
        else:
            self.current = self.problem.copy()

    def is_solved(self) -> bool:
        return self.current == self.answer

    def score(self) -> int:
        """本局小游戏积分：只与挖空数量有关，提示与耗时通过奖励倍率 / 时间系数处理"""
        return max(1, self.holes * 100)

    def reward_rate(self) -> float:
        """本局 VimCoin 奖励倍率：空格越多、提示越少，倍率越高"""
        base = min(1.0, self.holes / 50)
        hint_penalty = max(0.4, 1 - 0.08 * self.hints)
        return max(0.2, base * hint_penalty)

    def _truncate_redo(self) -> None:
        """在产生新操作前丢弃当前操作之后的重做栈"""
        if self.operation_index + 1 < len(self.operations):
            del self.operations[self.operation_index + 1 :]

    # ---- 调试输出（保留原有日志习惯） ----

    def view_problem(self) -> None:
        _view(self.problem)

    def view_current(self) -> None:
        _view(self.current)

    def view_answer(self) -> None:
        _view(self.answer)


def _view(values: list[int]) -> None:
    for i in range(GRID_SIZE):
        logger.log("INFO", " ".join(map(str, values[i * GRID_SIZE : i * GRID_SIZE + GRID_SIZE])))
