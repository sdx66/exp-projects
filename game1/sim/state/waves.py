"""sim/state/waves.py - 波次/刷怪状态容器（WaveState + SpawnerRuntime，7.2.3）。

纯数据容器：不 import 任何游戏模块。SpawnerRuntime 原定义于 game.py，
7.2.3 迁入本模块（game.py 保留 re-export 兼容 `from game import SpawnerRuntime`
与 `from sim.state.waves import SpawnerRuntime` 两种导入形态）。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SpawnerRuntime:
    """刷怪点运行时状态（存档持久化）。

    mode: dormant（休眠）→ scouting（侦察中）→ active（激活，跑独立波次）
    激活点之间完全独立：各点有自己的 wave_num / 波次进度 / between_wave。
    """

    spawner_id: int
    mode: str = "dormant"  # dormant / scouting / active
    wave_num: int = 0
    spawn_timer: float = 0.0
    spawn_interval: float = 0.5
    enemy_count: int = 0
    max_enemies: int = 0
    enemy_types: list = field(default_factory=list)
    between_wave: bool = True
    between_timer: float = 3.0
    scout_batch_spawned: bool = False
    scouts_pending: int = 0
    message_received: bool = False
    # history#L0 可达性守卫（history#D1a，瞬态不落存档）：当前不可达大本营的敌人类型。
    # 由 _spawn_enemy_for / reflight 维护；全部类型受阻时该点不出兵，
    # UI 显示"路径受阻"。读档后为空集，由出兵判定/本次会话重估重建。
    blocked_types: set = field(default_factory=set)


@dataclass(slots=True)
class WaveState:
    """波次/刷怪状态：全局波次 + 刷怪点运行时 + 空间哈希记账。

    7.2.3 从 Game 收编（此前 game.wave/spawners/_spawner_hash/
    _spawner_hash_dirty/_spawner_reach_version 直接字段）。7.3.4c：
    wave_delay 自 UiState 迁入（它门控出兵节奏，属于 sim 波次语义，
    不再算 UI 投影）；wave_announcement_timer 仍留 UiState（公告计时纯
    表现，由 SpawnerActivated 事件驱动）。
    """

    wave: int = 0            # 全局阶段（= max active spawner wave_num），用于 UI 显示
    wave_delay: float = 3.0  # 每点波次间隔（秒）；waves 服务读数（rt.between_timer）
    spawners: dict = field(default_factory=dict)    # {spawner_id: SpawnerRuntime}
    _spawner_hash: dict = field(default_factory=dict)   # {(hx, hz): [spawner_id, ...]}
    _spawner_hash_dirty: bool = True
    # history#L0 reflight 记账：上次刷新 blocked_types 时的 world_version
    _spawner_reach_version: int = -1

    def reset(self) -> None:
        """清空全部波次状态（新游戏 / _restart）。"""
        self.wave = 0
        self.wave_delay = 3.0
        self.spawners.clear()
        self._spawner_hash.clear()
        self._spawner_hash_dirty = True
        self._spawner_reach_version = -1