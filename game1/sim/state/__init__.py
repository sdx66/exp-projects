"""sim/state/ - sim 状态数据容器（纯数据，无游戏模块依赖）。

7.1：ResearchState（ResearchLane + ResearchState，研究所有权试点）。
7.2.3：PlayerState/DigProgress、WaveState/SpawnerRuntime、EntityStore、
SimState（状态从 Game 收编，Game 保留 @property 委托）。
"""

from sim.state.entities import EntityStore
from sim.state.player import DigProgress, PlayerState
from sim.state.research import ResearchLane, ResearchState
from sim.state.sim import SimState
from sim.state.waves import SpawnerRuntime, WaveState

__all__ = [
    "DigProgress",
    "EntityStore",
    "PlayerState",
    "ResearchLane",
    "ResearchState",
    "SimState",
    "SpawnerRuntime",
    "WaveState",
]