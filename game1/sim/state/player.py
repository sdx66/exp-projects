"""sim/state/player.py - 玩家状态容器（PlayerState + DigProgress，7.2.3）。

纯数据容器：不 import 任何游戏模块。research 槽位是 ResearchService 的
句柄（由 game 构造期注入），容器只持有引用、不 import 服务模块；
inventory 同理（Inventory 由 game 注入）。serialize/deserialize 仍在
save/（v12 迁移时才直映本容器）。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class DigProgress:
    """进度挖掘状态（history#R4 物理尺度）：按住左键持续挖，
    耗时 = 方块 hardness_s ÷ 背包最优开采工具倍率（徒手 1.0 / 石镐 2 /
    铁镐 4 / 蒸汽 8）。7.2.3 从 game.dig_* 收编。
    """

    dig_hold_timer: float = 0.0     # 挖完一格后的连挖冷却计时
    target: tuple | None = None     # (x, z, y|None) 进度目标格
    time: float = 0.0               # 已累积秒数
    total: float = 0.0              # 目标格总耗时（进度条分母）

    def reset(self) -> None:
        """清空挖掘进度（新游戏 / _restart）。"""
        self.dig_hold_timer = 0.0
        self.target = None
        self.time = 0.0
        self.total = 0.0


@dataclass(slots=True)
class PlayerState:
    """玩家状态：经济 / 背包 / 研究句柄 / 倍速 / 挖掘进度。

    7.2.3 从 Game 收编（此前为 game.money/score/inventory/research/
    time_scale/dig_* 直接字段）。`reset()` 保留 research 句柄与
    time_scale（会话级偏好，重开不归 1x）。
    """

    money: int = 0
    score: int = 0
    inventory: object = None   # Inventory（由 game 注入构造）
    research: object = None    # ResearchService 句柄（由 game 注入构造）
    time_scale: float = 1.0    # 会话级偏好（1x/1.5x/.../8x，见 config.GAME_SPEEDS）
    dig: DigProgress = field(default_factory=DigProgress)

    def reset(self) -> None:
        """新游戏 / _restart：重置经济与背包/挖掘（保留 research 句柄与倍速）。"""
        self.money = 0
        self.score = 0
        self.dig.reset()
        if self.inventory is not None:
            self.inventory.reset()