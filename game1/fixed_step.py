"""fixed_step.py - 固定步长时钟（7.2.5 主循环 1/60 累加器）。

渲染/UI 走真实时间；世界模拟按 FIXED_DT=1/60 固定步长推进。每渲染帧
把真实帧时间（×倍速）累入时钟，结算出应执行的固定步数（帧内最多
MAX_STEPS 步，溢出丢弃余量防"死亡螺旋"）。暂停态不累计（与
_world_paused 冻结语义一致）。

用户确认的语义：每渲染帧只处理一次输入、且在模拟之后（见 game.end_frame）。
"""

from __future__ import annotations

FIXED_DT = 1 / 60      # 固定模拟步长（秒）
MAX_STEPS = 8          # 单渲染帧最多模拟步（1/30 帧时间上限 × 8x 倍速 = 16/60，取 8 有冗余）
FRAME_TIME_CAP = 1 / 30  # 单帧计入的墙上时间上限（防长时间卡顿后追帧爆炸）


class FixedStepClock:
    """固定步长累加器。

    add(real_dt, time_scale, paused) 返回本渲染帧应执行的模拟步数
    （0..MAX_STEPS），同时消费相应累计时间；余量保留到下一帧。
    """

    def __init__(self, fixed_dt: float = FIXED_DT,
                 max_steps: int = MAX_STEPS) -> None:
        self.fixed_dt = fixed_dt
        self.max_steps = max_steps
        self.acc = 0.0

    def add(self, real_dt: float, time_scale: float = 1.0,
            paused: bool = False) -> int:
        """累计真实帧时间并结算固定步数。

        - paused：暂停（科技/存档/结算/设置面板）不累计、返回 0；
        - real_dt 计入上限 FRAME_TIME_CAP（1/30），用时即放大：真实 15fps
          时按 2/60 计入而非 1/15，避免卡顿后一次性追十几步；
        - 溢出：单帧步数超 max_steps 时丢弃全部余量（防死亡螺旋），
          返回 max_steps。
        """
        if paused or real_dt <= 0:
            return 0
        self.acc += min(real_dt, FRAME_TIME_CAP) * time_scale
        steps = int(self.acc // self.fixed_dt)
        if steps == 0:
            return 0
        if steps > self.max_steps:
            self.acc = 0.0
            return self.max_steps
        self.acc -= steps * self.fixed_dt
        return steps

    def reset(self) -> None:
        """清空累计（_restart / 载入后，防历史累计追帧）。"""
        self.acc = 0.0