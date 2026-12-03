"""sim/world/ - 世界包（7.3.2 自顶层迁入 sim/）。

- universe.py: Universe（seed 驱动无限宇宙；区块/刷怪/地形编辑/天气）
- worldgen.py: 世界生成/道具/天气模块函数（7.3.2a 函数化，首参 u=Universe）
- chunk.py / biomes.py / noise.py / props.py: 地形算法与数据
- paths.py: PathData / Spawner / _make_path_data（纯数据类型，环消除）

公开 re-export（保持 `from sim.world import X` 与旧 `from sim.world import X`
等价，见 sim-contract §3.1）。
"""

from sim.world.universe import Universe, WeatherState, print_terrain_overview, stand_y_scan
from sim.world.paths import PathData, Spawner, _make_path_data
from sim.world.chunk import Chunk
from sim.world.biomes import BIOMES, BiomeDef
from sim.world.props import Prop

__all__ = [
    "Universe", "WeatherState", "print_terrain_overview", "stand_y_scan",
    "PathData", "Spawner", "_make_path_data",
    "Chunk", "BIOMES", "BiomeDef", "Prop",
]