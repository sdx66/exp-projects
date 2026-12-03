"""
biomes.py - 生物群系定义
从 world.py 提取以打破 chunk.py ↔ world.py 循环导入
"""

from dataclasses import dataclass
from blocks import BLOCK_ID
import config


@dataclass(frozen=True)
class BiomeDef:
    """生物群系定义"""
    name: str
    temp_min: float
    temp_max: float
    rain_chance: float
    snow_chance: float
    surface_block: int
    underground_block: int
    sky_color: tuple


BIOMES = {
    "desert": BiomeDef(
        name="沙漠", temp_min=25.0, temp_max=50.0,
        rain_chance=0.02, snow_chance=0.0,
        surface_block=BLOCK_ID["sand"], underground_block=BLOCK_ID["sand"],
        sky_color=(180, 200, 220),
    ),
    "plains": BiomeDef(
        name="平原", temp_min=5.0, temp_max=28.0,
        rain_chance=0.12, snow_chance=0.0,
        surface_block=BLOCK_ID["grass"], underground_block=BLOCK_ID["dirt"],
        sky_color=(130, 180, 230),
    ),
    "forest": BiomeDef(
        name="森林", temp_min=5.0, temp_max=25.0,
        rain_chance=0.25, snow_chance=0.0,
        surface_block=BLOCK_ID["grass"], underground_block=BLOCK_ID["dirt"],
        sky_color=(110, 170, 210),
    ),
    "savanna": BiomeDef(
        name="热带草原", temp_min=20.0, temp_max=35.0,
        rain_chance=0.08, snow_chance=0.0,
        surface_block=BLOCK_ID["grass"], underground_block=BLOCK_ID["dirt"],
        sky_color=(160, 190, 220),
    ),
    "tundra": BiomeDef(
        name="苔原", temp_min=-10.0, temp_max=5.0,
        rain_chance=0.10, snow_chance=0.40,
        surface_block=BLOCK_ID["snow"], underground_block=BLOCK_ID["dirt"],
        sky_color=(160, 175, 195),
    ),
    "snowy": BiomeDef(
        name="雪原", temp_min=-60.0, temp_max=-10.0,
        rain_chance=0.05, snow_chance=0.80,
        surface_block=BLOCK_ID["snow"], underground_block=BLOCK_ID["ice"],
        sky_color=(170, 185, 210),
    ),
    "mountain": BiomeDef(
        name="山脉", temp_min=-20.0, temp_max=15.0,
        rain_chance=0.15, snow_chance=0.30,
        surface_block=BLOCK_ID["stone"], underground_block=BLOCK_ID["stone"],
        sky_color=(150, 170, 200),
    ),
    "ocean": BiomeDef(
        name="海洋", temp_min=-10.0, temp_max=30.0,
        rain_chance=0.20, snow_chance=0.0,
        surface_block=BLOCK_ID["water"], underground_block=BLOCK_ID["water"],
        sky_color=(100, 150, 200),
    ),
}


# ─── 群系掩码链（单一事实来源） ────────────────────────────────

def biome_mask_chain(h, altitude, temp, moisture, height, forest_jitter=0):
    """群系掩码链——历史上被 chunk._generate / world._biome_and_block_pure /
    ui.minimap.compute_surface_blocks / pathfinding.CorridorGrid 以"必须
    逐字一致"注释复制四份，现收敛为单一来源。

    覆盖顺序即列表顺序（后写覆盖先写，与各调用方原掩码赋值顺序一致）：
    ocean → snowy → tundra → mountain → desert → savanna → forest。
    h/altitude/temp/moisture 可为 Python 标量或 numpy 数组——比较与 &
    运算符对两种类型通用，返回值与入参同构；height 用于派生海拔上界
    config.MOUNTAIN_ALT_RATIO * height。forest_jitter（格，标量或数组，
    缺省 0 = 旧硬切逐位不变）打毛林线（C14 补，chunk.tree_jitter* 提供）。
    """
    high = h >= 0.18             # 高地阈值：非海洋链共用以保证互斥
                                 # （海滩带 [OCEAN_H, 0.18) 落穿到 plains，
                                 # 由 "低地草→沙" 涂沙——第一批后海滩带
                                 # 变为 [0.04, 0.18)）
    mountain_alt = config.MOUNTAIN_ALT_RATIO * height
    return [
        (h < config.OCEAN_H, "ocean"),
        ((temp < -10.0) & high, "snowy"),
        ((temp < 3.0) & (temp >= -10.0) & high, "tundra"),
        ((altitude > mountain_alt) & high, "mountain"),
        ((temp > 25.0) & (moisture < 0.3) & high, "desert"),
        ((temp > 20.0) & (moisture >= 0.3) & high, "savanna"),
        # 森林只覆盖温带低地（history#BUG-125）：temp>=3 下界 + 海拔上界（防覆盖
        # snowy/tundra/mountain——A* 计价与 minimap 渲染都依赖该互斥）。
        # 海拔上界带林线抖动（±TREE_JITTER_BLOCKS 格，与雪线同法打毛）。
        ((temp < 15.0) & (temp >= 3.0) & (moisture > 0.5) & high
         & (altitude <= mountain_alt + forest_jitter), "forest"),
    ]