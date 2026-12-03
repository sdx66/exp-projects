"""
blocks.py - 方块类型定义
Minecraft 风格方块系统，所有属性在代码中定义。
每个方块有唯一 ID，3 种面颜色（上/侧/下），以及物理属性。
"""

from dataclasses import dataclass, field
from typing import Optional

# ─── 方块 ID ────────────────────────────────────────────────
# 用整数存储地形数组，节省内存

BLOCK_ID = {
    "air":          0,
    "grass":        1,
    "dirt":         2,
    "stone":        3,
    "sand":         4,
    "water":        5,
    "snow":         6,
    "ice":          7,
    "lava":         8,
    "bedrock":      9,
    "iron_ore":     10,
    "coal_ore":     11,
    "clay":         12,
    "gravel":       13,
    "log":          14,
    "leaves":       15,
    "uranium_ore":  16,
}

BLOCK_NAME = {v: k for k, v in BLOCK_ID.items()}

# ─── 方块定义 ──────────────────────────────────────────────

@dataclass(frozen=True)
class BlockDef:
    """方块定义（不可变）"""
    id: int
    name: str
    # 面颜色 (R, G, B) 0-255
    top_color: tuple
    side_color: tuple
    bottom_color: tuple
    # 物理属性
    solid: bool = True
    transparent: bool = False
    emissive: bool = False       # 自发光（如岩浆）
    # 生物群系关联
    biomes: tuple = ()           # 此方块可出现的生物群系
    # 温度范围 (°C)
    temp_min: float = -100.0
    temp_max: float = 100.0
    # 纹理噪声参数（用于动态纹理生成）
    texture_noise: float = 0.0   # 0=纯色, >0=噪声强度
    # 玩家挖掘/放置
    harvest_material: Optional[str] = None  # 挖掉所得材料名，None=不可挖
    # 挖掉产出的材料体积（m³）。1 格 = 1 m³，故常规方块给 1.0；
    # 产量 kg = 材料密度 × 本值（见 items.block_harvest_kg），与参考件件数无关。
    harvest_volume_m3: float = 0.0
    placeable: bool = False            # 可被玩家放置
    place_material: Optional[str] = None  # 放置消耗材料，None→用 harvest_material
    mining_tier: int = 1               # 开采塔采掘所需工具档位(1=任意石镐可挖；矿石更高)
    # 物理尺度（1 方块 = 1 m³ = 1 米）：
    # hardness_s 玩家徒手挖掘该方块的耗时（秒），0=不可挖掘（空气/液体/基岩等）。
    # 敌人挖掘耗时 = hardness_s × 0.5 ÷ dig_power；开采塔 = hardness_s ÷ (tool_speed × 3)。
    hardness_s: float = 0.0
    # mass_kg 方块质量（kg）：石 2500（2.5 吨）、原木 500（0.5 吨）。
    # 物理尺度注记，不参与碰撞；对“产出材料与方块同质”的方块应等于
    # 材料密度 × harvest_volume_m3（tests/test_check_physical_data 锁定）。
    mass_kg: float = 0.0

# ─── 方块注册表 ────────────────────────────────────────────

BLOCKS: dict = {}

def _register(defn: BlockDef):
    BLOCKS[defn.id] = defn

# 定义所有方块

_register(BlockDef(
    id=BLOCK_ID["air"], name="空气",
    top_color=(0, 0, 0), side_color=(0, 0, 0), bottom_color=(0, 0, 0),
    solid=False, transparent=True,
    biomes=("all",),
))

_register(BlockDef(
    id=BLOCK_ID["grass"], name="草方块",
    top_color=(76, 175, 80), side_color=(121, 85, 72), bottom_color=(121, 85, 72),
    solid=True, biomes=("forest", "plains", "savanna"),
    temp_min=0.0, temp_max=35.0,
    texture_noise=0.15,
    harvest_material="dirt", harvest_volume_m3=1.0,
    hardness_s=8.0, mass_kg=1600.0,
))

_register(BlockDef(
    id=BLOCK_ID["dirt"], name="泥土",
    top_color=(121, 85, 72), side_color=(121, 85, 72), bottom_color=(121, 85, 72),
    solid=True, biomes=("all",),
    texture_noise=0.20,
    harvest_material="dirt", harvest_volume_m3=1.0,
    placeable=True, place_material="dirt",
    hardness_s=8.0, mass_kg=1600.0,
))

_register(BlockDef(
    id=BLOCK_ID["stone"], name="石头",
    top_color=(145, 145, 145), side_color=(120, 120, 120), bottom_color=(95, 95, 95),
    solid=True, biomes=("all",),
    texture_noise=0.25,
    harvest_material="stone", harvest_volume_m3=1.0,
    placeable=True, place_material="stone",
    hardness_s=60.0, mass_kg=2500.0,   # 1 方块石头 = 2.5 吨
))

_register(BlockDef(
    id=BLOCK_ID["sand"], name="沙子",
    top_color=(219, 207, 163), side_color=(219, 207, 163), bottom_color=(219, 207, 163),
    solid=True, biomes=("desert", "ocean"),  # 沙：沙漠地表 + 海洋/沿岸格
    temp_min=10.0, temp_max=50.0,
    texture_noise=0.10,
    harvest_material="sand", harvest_volume_m3=1.0,
    placeable=True, place_material="sand",
    hardness_s=4.0, mass_kg=1600.0,
))

_register(BlockDef(
    id=BLOCK_ID["water"], name="水",
    top_color=(55, 125, 195), side_color=(45, 105, 175), bottom_color=(35, 85, 155),
    solid=False, transparent=True,
    biomes=("ocean",),  # 水：海洋列/地表
    texture_noise=0.08,
))

_register(BlockDef(
    id=BLOCK_ID["snow"], name="雪",
    top_color=(240, 245, 255), side_color=(220, 228, 240), bottom_color=(200, 210, 230),
    solid=True, biomes=("tundra", "snowy", "mountain"),
    temp_min=-100.0, temp_max=0.0,
    texture_noise=0.05,
    harvest_material="dirt", harvest_volume_m3=1.0,
    hardness_s=2.0, mass_kg=300.0,
))

_register(BlockDef(
    id=BLOCK_ID["ice"], name="冰",
    top_color=(170, 210, 235), side_color=(155, 200, 225), bottom_color=(140, 190, 215),
    solid=True, transparent=True,
    biomes=("tundra", "snowy"),
    temp_min=-100.0, temp_max=0.0,
    texture_noise=0.05,
    hardness_s=6.0, mass_kg=900.0,
))

_register(BlockDef(
    id=BLOCK_ID["lava"], name="岩浆",
    top_color=(220, 80, 20), side_color=(200, 60, 10), bottom_color=(180, 50, 5),
    solid=False, transparent=False, emissive=True,
    biomes=("mountain",),  # 岩浆：火山/高山（biomes.py 无 volcano 群系）
    temp_min=50.0, temp_max=100.0,
    texture_noise=0.30,
))

_register(BlockDef(
    id=BLOCK_ID["bedrock"], name="基岩",
    top_color=(70, 70, 70), side_color=(50, 50, 50), bottom_color=(30, 30, 30),
    solid=True, biomes=("all",),
    texture_noise=0.40,
    hardness_s=0.0, mass_kg=3000.0,    # 基岩不可挖
))

_register(BlockDef(
    id=BLOCK_ID["iron_ore"], name="铁矿",
    top_color=(160, 140, 120), side_color=(140, 120, 100), bottom_color=(120, 100, 80),
    solid=True, biomes=("mountain",),  # 铁矿：深层石（多在山脉）
    texture_noise=0.35,
    harvest_material="iron_ore", harvest_volume_m3=1.0,
    mining_tier=2,  # 开采塔需铁镐(档2)以上
    hardness_s=75.0, mass_kg=2500.0,   # 铁矿石密度 2500 kg/m³ × 1 m³
))

_register(BlockDef(
    id=BLOCK_ID["coal_ore"], name="煤矿",
    top_color=(80, 80, 80), side_color=(70, 70, 70), bottom_color=(60, 60, 60),
    solid=True, biomes=("mountain",),  # 煤矿：深层石（多在山脉）
    texture_noise=0.35,
    harvest_material="coal", harvest_volume_m3=1.0,  # 煤矿产煤（发电燃料）
    hardness_s=70.0, mass_kg=800.0,    # 煤密度 800 kg/m³ × 1 m³
))

_register(BlockDef(
    id=BLOCK_ID["uranium_ore"], name="铀矿",
    top_color=(110, 200, 130), side_color=(90, 180, 110), bottom_color=(70, 160, 90),
    solid=True, biomes=("mountain",),  # 铀矿：罕见深层石（核燃料原料）
    texture_noise=0.35,
    harvest_material="uranium_ore", harvest_volume_m3=1.0,
    mining_tier=3,  # 开采塔需蒸汽凿岩机(档3)
    hardness_s=100.0, mass_kg=3000.0,  # 铀矿石密度 3000 kg/m³ × 1 m³
))

_register(BlockDef(
    id=BLOCK_ID["clay"], name="黏土",
    top_color=(160, 160, 180), side_color=(140, 140, 160), bottom_color=(120, 120, 140),
    solid=True, biomes=("plains",),  # 黏土：河岸/平原
    texture_noise=0.10,
    hardness_s=10.0, mass_kg=1800.0,
))

_register(BlockDef(
    id=BLOCK_ID["gravel"], name="砾石",
    top_color=(130, 125, 120), side_color=(110, 105, 100), bottom_color=(90, 85, 80),
    solid=True, biomes=("mountain", "desert"),
    texture_noise=0.30,
    harvest_material="stone", harvest_volume_m3=1.0,
    hardness_s=12.0, mass_kg=1900.0,
))

_register(BlockDef(
    id=BLOCK_ID["log"], name="原木",
    top_color=(120, 90, 50), side_color=(100, 75, 40), bottom_color=(120, 90, 50),
    solid=True, biomes=("forest",),
    texture_noise=0.20,
    harvest_material="wood", harvest_volume_m3=1.0,
    placeable=True, place_material="wood",
    hardness_s=15.0, mass_kg=500.0,    # 1 方块原木 = 0.5 吨
))

_register(BlockDef(
    id=BLOCK_ID["leaves"], name="树叶",
    top_color=(60, 140, 50), side_color=(50, 120, 40), bottom_color=(40, 100, 30),
    solid=False, transparent=True,
    biomes=("forest",),
    texture_noise=0.25,
    hardness_s=0.5, mass_kg=50.0,
))

# ─── 便捷访问 ──────────────────────────────────────────────

def get_block(id: int) -> BlockDef:
    """通过 ID 获取方块定义"""
    return BLOCKS.get(id, BLOCKS[BLOCK_ID["air"]])

def get_block_by_name(name: str) -> BlockDef:
    """通过名称获取方块定义"""
    bid = BLOCK_ID.get(name)
    if bid is None:
        # BLOCK_ID[name] 会先求值再 .get，未知名称直接 KeyError，
        # air 兜底是死代码；改为先取 id，缺失返回 air。
        return BLOCKS[BLOCK_ID["air"]]
    return BLOCKS.get(bid, BLOCKS[BLOCK_ID["air"]])

def is_solid(id: int) -> bool:
    """方块是否实体"""
    return BLOCKS.get(id, BLOCKS[0]).solid

def dig_time_s(id: int):
    """玩家徒手挖掘耗时（秒）；不可挖（空气/液体/基岩等）返回 None。"""
    h = BLOCKS.get(id, BLOCKS[0]).hardness_s
    return h if h > 0 else None

def is_transparent(id: int) -> bool:
    """方块是否透明"""
    return BLOCKS.get(id, BLOCKS[0]).transparent

def get_placeable_blocks() -> list:
    """可放置方块列表（固定顺序，供方块选择栏）。"""
    return [
        BLOCKS[BLOCK_ID["dirt"]],
        BLOCKS[BLOCK_ID["stone"]],
        BLOCKS[BLOCK_ID["sand"]],
        BLOCKS[BLOCK_ID["log"]],
    ]
