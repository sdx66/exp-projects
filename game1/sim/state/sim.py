"""sim/state/sim.py - 模拟核心状态容器（SimState，7.2.3）。

纯数据容器：不 import 任何游戏模块。7.2.3 从 Game 收编（此前为
game.universe/base/power_state/game_time 直接字段）。universe/base 由
game 构造期注入；reset() 保留两者（重启不重建世界与大本营对象）。

entity_seq 已于 7.3.5 移入 EntityStore（实体显式 ID 分配器归实体容器
所有——sim-contract §5 修订；本模块不再持有）。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class SimState:
    """模拟核心状态：世界 / 大本营 / 电力结果 / 游戏时钟。"""

    universe: object = None     # Universe（由 game 注入构造）
    base: object = None         # Base（由 game 构造）
    power_state: object = None  # 最近一次 solve_power 结果（None = 无电线）
    game_time: float = 0.0      # 世界时钟（倍速缩放；feed universe.day_time）

    def reset(self) -> None:
        """新游戏 / _restart：重置电力/时钟（保留 universe/base 对象）。"""
        self.power_state = None
        self.game_time = 0.0