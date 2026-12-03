"""
items.py - 材料/背包/加工/工具/武器定义
材料驱动加工链：原料→精炼→武器/工具

单位模型（v13 物理化）：
  - 散装材料：库存按连续 kg 记；配方/掉落/拆解数据仍以“参考件”书写，
    运行时用 mass_kg 换算成 kg；体积 = kg ÷ density_kg_m3。
  - 成件物品（武器/工具）：整数件，每件固定 mass_kg / volume_m3。
  - 仓储/加工容量 m³；传送带 1 m³/格（带面 1m²，等价 1m 长度）。

所有配方/材料定义来自 data/recipes.json（经 gamedata 加载），见 gamedata.py。
"""

from dataclasses import dataclass, field
from typing import Optional

import gamedata


# ─── 材料定义（来自 data/recipes.json） ────────────────────

RAW = gamedata.RAW
PROCESSED = gamedata.PROCESSED
ALL_MATERIALS = RAW | PROCESSED

# 材料颜色/中文名（用于 HUD/渲染）
MATERIAL_COLORS = gamedata.MATERIAL_COLORS
MATERIAL_NAMES_CN = gamedata.MATERIAL_NAMES_CN


# ─── 加工配方（来自 data/recipes.json） ─────────────────────
# 手：消耗 1 原料 → 产物按 hand 产量
# 工具：消耗 1 原料 → 产物按 tool 产量，更快；某些加工必须有工具
# hand=0 表示徒手不可（如炼铁需熔炉）；requires_tech 为科技前置

PROCESS_RECIPES = gamedata.PROCESS_RECIPES


# ─── 工具定义（来自 data/recipes.json） ─────────────────────
# 工具：一次性合成、永久持有；requires_tech 为科技前置

@dataclass(frozen=True)
class ToolDef:
    name: str
    label_cn: str
    recipe: dict          # 合成配方 {material: amount}
    applies: str          # 适用的加工配方键（采掘工具为空/None）
    color: tuple
    requires_tech: tuple = ()
    mining_tier: int = 0      # 采掘档位（0 = 非采掘工具；1 石镐 2 铁镐 3 蒸汽凿岩机）
    mining_speed: float = 0.0  # 采掘速度系数（>0 即采掘工具）


TOOL_TYPES: dict = {
    name: ToolDef(
        name,
        d["label_cn"],
        dict(d["recipe"]),
        d.get("applies"),
        tuple(d["color"]),
        tuple(d.get("requires_tech", [])),
        mining_tier=int((d.get("mining") or {}).get("tier", 0) or 0),
        mining_speed=float((d.get("mining") or {}).get("speed", 0.0) or 0.0),
    )
    for name, d in gamedata.TOOLS_RAW.items()
}


# ─── 武器定义（来自 data/recipes.json） ─────────────────────
# 武器：合成后存入背包，可"装备放置"为塔；requires_tech 为科技前置
# projectile_speed 抛射初速(m/s)、knockback 命中冲量(N·s)；None/0 = 回退默认/无击退

@dataclass(frozen=True)
class WeaponDef:
    name: str
    label_cn: str
    recipe: dict          # 精炼材料配方
    damage: float
    range: float
    cooldown: float
    install_fee: int      # 金钱：武器→塔安装费
    special: dict = field(default_factory=dict)
    color: tuple = (128, 128, 128)
    requires_tech: tuple = ()
    projectile_speed: float = 0.0   # 0 = 回退 config.PROJECTILE_SPEED
    knockback: float = 0.0          # N·s；0 = 无击退


WEAPON_TYPES: dict = {
    name: WeaponDef(
        name,
        d["label_cn"],
        dict(d["recipe"]),
        d["damage"],
        d["range"],
        d["cooldown"],
        d["install_fee"],
        special=dict(d.get("special", {})),
        color=tuple(d["color"]),
        requires_tech=tuple(d.get("requires_tech", [])),
        projectile_speed=float(d.get("projectile_speed", 0.0) or 0.0),
        knockback=float(d.get("knockback", 0.0) or 0.0),
    )
    for name, d in gamedata.WEAPONS_RAW.items()
}


# ─── 经典塔的材料配方（数据保留；拆除不再返还材料） ──────────
# 经典塔仍用金钱购买，v13.1 起拆除只返 50% 金币、不返材料。

CLASSIC_TOWER_MATERIALS = gamedata.CLASSIC_TOWER_MATERIALS

DISMANTLE_REFUND = gamedata.DISMANTLE_REFUND  # 拆除金币返还比例


# ─── 物理量：材料连续 kg / 成件物品固定质量体积 ─────────────
# 材料库存按 kg 连续记；配方/掉落/拆解仍以“件”书写，运行时按参考件质量换算。
# 成件物品（武器/工具）保持整数件，每件有固定 mass_kg / volume_m3。

MATERIAL_MASS_KG = gamedata.MATERIAL_MASS_KG          # 参考件质量 kg
MATERIAL_DENSITY_KG_M3 = gamedata.MATERIAL_DENSITY_KG_M3
TOOL_MASS_KG = gamedata.TOOL_MASS_KG
TOOL_VOLUME_M3 = gamedata.TOOL_VOLUME_M3
WEAPON_MASS_KG = gamedata.WEAPON_MASS_KG
WEAPON_VOLUME_M3 = gamedata.WEAPON_VOLUME_M3

_EPS = 1e-9


def material_unit_mass_kg(name: str) -> float:
    """参考件质量（kg）；未知材料按 1kg。"""
    return MATERIAL_MASS_KG.get(name, 1.0)


def material_count_kg(name: str, count: float) -> float:
    """把“件数”换算成 kg（配方/掉落/拆解数据仍用件数书写）。"""
    return material_unit_mass_kg(name) * float(count)


def material_density_kg_m3(name: str) -> float:
    """材料密度（kg/m³）；未知材料按 1000 kg/m³。"""
    d = MATERIAL_DENSITY_KG_M3.get(name, 0.0)
    return d if d > 0 else 1000.0


def material_volume_m3(name: str, kg: float) -> float:
    """给定质量（kg）的材料体积（m³）。"""
    return max(0.0, float(kg)) / material_density_kg_m3(name)


def material_unit_volume_m3(name: str) -> float:
    """一个参考件的体积（m³）。"""
    return material_volume_m3(name, material_unit_mass_kg(name))


def block_harvest_kg(bdef) -> float:
    """方块被挖掉的产量（kg）= 材料密度 × 产出体积（m³）。

    v13.1：方块产量按体积结算（1 格 = 1 m³），不再由参考件件数决定；
    无 harvest_material 或 harvest_volume_m3<=0 返回 0。
    """
    mat = getattr(bdef, "harvest_material", None)
    if not mat:
        return 0.0
    vol = float(getattr(bdef, "harvest_volume_m3", 0.0) or 0.0)
    if vol <= 0.0:
        return 0.0
    return material_density_kg_m3(mat) * vol


def item_mass_kg(name: str) -> float:
    """单件物品质量：武器/工具用固定值，材料用参考件质量。"""
    if name in WEAPON_TYPES:
        return WEAPON_MASS_KG.get(name, 1.0)
    if name in TOOL_TYPES:
        return TOOL_MASS_KG.get(name, 1.0)
    return material_unit_mass_kg(name)


def item_volume(name: str) -> float:
    """单件物品体积(m³)：武器/工具用固定值，材料用参考件体积。"""
    if name in WEAPON_TYPES:
        return WEAPON_VOLUME_M3.get(name, 0.0)
    if name in TOOL_TYPES:
        return TOOL_VOLUME_M3.get(name, 0.0)
    return material_unit_volume_m3(name)


def format_volume(m3: float) -> str:
    """体积格式化：≥1 m³ 用 m³，<1 m³ 用 L（1 m³ = 1000 L）。"""
    m3 = max(0.0, float(m3))
    if m3 >= 1.0:
        return f"{m3:.2f} m³"
    if m3 >= 0.01:
        return f"{m3 * 1000.0:.0f} L"
    return f"{m3 * 1000.0:.1f} L"


def format_mass(total_kg: float) -> str:
    """总重格式化：<1 吨显示 kg，≥1 吨显示 t（1 位小数）。"""
    total_kg = max(0.0, float(total_kg))
    if total_kg >= 1000.0:
        return f"{total_kg / 1000.0:.1f} t"
    if total_kg >= 10.0:
        return f"{total_kg:.0f} kg"
    return f"{total_kg:.1f} kg"


def material_amount_text(name: str, kg: float) -> str:
    """材料文案：'石料 7.5 t' / '煤 2.0 kg'。"""
    return f"{MATERIAL_NAMES_CN.get(name, name)} {format_mass(kg)}"


def material_mass_kg(name: str, count: float = 1.0) -> float:
    """兼容旧调用：count 件材料的总质量（kg）。"""
    return material_count_kg(name, count)


def best_player_dig_speed_mult(inventory) -> float:
    """玩家挖掘速度倍率：徒手 1.0；背包最优开采工具 speed×2（石镐 2/铁镐 4/蒸汽 8）。
    仅作加速，不改变采掘档位（档位仍是开采塔的约束）。"""
    best = 1.0
    for tool_name in getattr(inventory, "tools", ()):
        tdef = TOOL_TYPES.get(tool_name)
        if tdef is not None and tdef.mining_speed > 0:
            best = max(best, tdef.mining_speed * 2.0)
    return best


# ─── 背包 ──────────────────────────────────────────────────

class Inventory:
    """玩家背包：材料按 kg 连续记，武器/工具按件。"""

    def __init__(self):
        self.materials: dict[str, float] = {}
        self.weapons: dict[str, int] = {}
        self.tools: set[str] = set()

    def add_material(self, name: str, amount: float):
        """按 kg 入账；<=0 视为无操作。"""
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            return
        if amount <= _EPS:
            return
        self.materials[name] = self.materials.get(name, 0.0) + amount

    def remove_material(self, name: str, amount: float) -> bool:
        """按 kg 扣除材料，成功返回 True。

        amount=0 视为无操作成功；缺失键/数量不足返回 False；
        扣空后删除键，避免留下 0 值幻影条目。
        """
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            return False
        if amount < 0:
            return False
        if amount <= _EPS:
            return True
        cur = self.materials.get(name, 0.0)
        if cur + _EPS < amount:
            return False
        left = cur - amount
        if left <= _EPS:
            self.materials.pop(name, None)
        else:
            self.materials[name] = left
        return True

    def get_material(self, name: str) -> float:
        return self.materials.get(name, 0.0)

    def can_craft(self, recipe: dict) -> bool:
        """检查背包材料是否满足配方（配方为件数，按参考件质量换算 kg）。"""
        for mat, amt in recipe.items():
            need = material_count_kg(mat, amt)
            if self.materials.get(mat, 0.0) + _EPS < need:
                return False
        return True

    def spend(self, recipe: dict):
        """按配方件数换算 kg 后扣除材料。"""
        for mat, amt in recipe.items():
            self.remove_material(mat, material_count_kg(mat, amt))

    def has_tool(self, tool_name: str) -> bool:
        return tool_name in self.tools

    def add_tool(self, tool_name: str):
        self.tools.add(tool_name)

    def add_weapon(self, weapon_name: str, count: int = 1):
        self.weapons[weapon_name] = self.weapons.get(weapon_name, 0) + count

    def remove_weapon(self, weapon_name: str, count: int = 1) -> bool:
        if self.weapons.get(weapon_name, 0) >= count:
            self.weapons[weapon_name] -= count
            return True
        return False

    def get_weapon(self, weapon_name: str) -> int:
        return self.weapons.get(weapon_name, 0)

    def reset(self):
        self.materials = {}
        self.weapons = {}
        self.tools = set()


# ─── 加工/合成辅助函数 ─────────────────────────────────────

def can_process(recipe_key: str, inventory: Inventory) -> bool:
    """检查是否可以执行某加工（有原料、徒手可 or 有工具）。"""
    recipe = PROCESS_RECIPES.get(recipe_key)
    if not recipe:
        return False
    need_kg = material_unit_mass_kg(recipe["in"])
    if inventory.get_material(recipe["in"]) + _EPS < need_kg:
        return False
    if recipe["hand"] > 0:
        return True  # 徒手可加工
    # 需要工具
    required_tool = recipe.get("requires_tool")
    if required_tool:
        return inventory.has_tool(required_tool)
    return False


def process(recipe_key: str, inventory: Inventory, use_tool: bool = False):
    """
    执行加工：消耗 1 参考件原料（kg = 参考件质量），产出材料（kg）。
    use_tool=True 时产量更高。
    返回 (成功, 产物名, 产物质量 kg)
    """
    recipe = PROCESS_RECIPES.get(recipe_key)
    if not recipe:
        return False, None, 0.0
    in_kg = material_unit_mass_kg(recipe["in"])
    if inventory.get_material(recipe["in"]) + _EPS < in_kg:
        return False, None, 0.0

    if use_tool:
        # 检查是否有对应工具
        required_tool = recipe.get("requires_tool")
        if required_tool and not inventory.has_tool(required_tool):
            return False, None, 0.0
        amount = recipe["tool"]
    else:
        amount = recipe["hand"]
        if amount <= 0:
            return False, None, 0.0

    out_kg = material_count_kg(recipe["out"], amount)
    inventory.remove_material(recipe["in"], in_kg)
    inventory.add_material(recipe["out"], out_kg)
    return True, recipe["out"], out_kg


def can_craft_weapon(weapon_name: str, inventory: Inventory) -> bool:
    """检查是否可以合成武器"""
    wdef = WEAPON_TYPES.get(weapon_name)
    if not wdef:
        return False
    return inventory.can_craft(wdef.recipe)


def craft_weapon(weapon_name: str, inventory: Inventory) -> bool:
    """合成武器：消耗材料，武器入背包"""
    wdef = WEAPON_TYPES.get(weapon_name)
    if not wdef or not inventory.can_craft(wdef.recipe):
        return False
    inventory.spend(wdef.recipe)
    inventory.add_weapon(weapon_name)
    return True


def can_craft_tool(tool_name: str, inventory: Inventory) -> bool:
    """检查是否可以合成工具。已持有该工具时返回 False（避免重复合成白耗材料）。"""
    tdef = TOOL_TYPES.get(tool_name)
    if not tdef:
        return False
    if inventory.has_tool(tool_name):
        return False
    return inventory.can_craft(tdef.recipe)


def craft_tool(tool_name: str, inventory: Inventory) -> bool:
    """合成工具：消耗材料，工具入背包。已持有该工具时不扣材料、返回 False。"""
    tdef = TOOL_TYPES.get(tool_name)
    if not tdef or inventory.has_tool(tool_name) \
            or not inventory.can_craft(tdef.recipe):
        return False
    inventory.spend(tdef.recipe)
    inventory.add_tool(tool_name)
    return True