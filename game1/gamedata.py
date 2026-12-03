"""
gamedata.py - 数据加载器：游戏启动时从 data/*.json 读取全部配置数据。

设计原则：
  - 核心只依赖标准库（json/os）；校验器（validate_data，导入即执行）会
    import blocks/biomes 做方块/群系名引用校验——它们也是纯数据模块，
    不构成循环依赖（R7-P3：原 docstring"不 import 任何游戏模块"失实）。
  - 所有数值的“唯一事实来源”在 data/*.json；本模块做结构校验与默认值归一。
  - 上层模块（config/items/entities/game/world）从这里取数据并构建运行时对象。

数据文件（9 个）：
  tech.json      科技树（时代/类别/成果/突破点）+ 科技效果 → TECH_ACHIEVEMENTS / TECH_BREAKTHROUGHS /
                                                           TECH_ERAS / TECH_CATEGORIES / TECH_EFFECTS /
                                                           TECH_IDS / TECH_EFFECT_NODES（v1 档走 TECH_TREE 兼容）
  recipes.json   材料/加工配方/工具/武器/拆除比例          → PROCESS_RECIPES / TOOLS_RAW / WEAPONS_RAW /
                                                           MATERIAL_COLORS / MATERIAL_NAMES_CN / RAW / PROCESSED /
                                                           MATERIAL_MASS_KG / MATERIAL_DENSITY_KG_M3 /
                                                           TOOL_MASS_KG / TOOL_VOLUME_M3 /
                                                           WEAPON_MASS_KG / WEAPON_VOLUME_M3 /
                                                           CLASSIC_TOWER_MATERIALS / DISMANTLE_REFUND
  enemies.json   敌人类型 + 掉落 + 全局 + 地形速度          → ENEMIES_RAW / DROP_TABLES / ENEMY_GLOBAL /
                                                           TERRAIN_SPEED_MULTS / ENEMY_COLORS / ENEMY_PERSONALITIES /
                                                           ENEMY_ENVIRONMENTS / ENEMY_ATTACKS
  spawners.json  刷怪点分布 + 种类 + 侦察兵属性             → SPAWNERS_CFG / SPAWNER_GRID / spawner_kind() /
                                                           spawner_kind_for() / STANDARD_SCOUT
  waves.json     波次构成表                               → WAVE_TABLE / WAVE_FALLBACK
  towers.json    塔类型                                   → TOWERS_RAW / TOWER_COLORS / TOWER_HP /
                                                           CLASSIC_TOWER_MATERIALS / TOWER_MINING_CFG
  belts.json     传送带类型                               → BELTS_RAW / BELT_COLORS
  wires.json     电线类型                                 → WIRES_RAW / WIRE_COLORS
  power.json     电站/电池/燃料                            → STATIONS_RAW / BATTERIES_RAW / FUELS_DATA /
                                                           FUEL_J_PER_KG / VOLTAGE_CLASS_NOMINAL
  电压等级真源（7.6.3）：VOLTAGE_CLASS_NOMINAL（标称电压）与
  VOLTAGE_CLASS_MAX_V（分类上限）是电压分级的唯一真源；data 侧站点
  voltage_v / 电线 rated_voltage_v 必须等于等级标称（validate_data 强制），
  sim/power.class_of_voltage 只读 MAX_V 表分类。

改数值/加内容：编辑对应 JSON 即可，无需改 Python（消费方直读上面的 *_RAW 表）。
"""

import json
import math
import os
from log import get_logger

log = get_logger("gamedata")

# 数据目录 = 本文件同级的 data/
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _load(name):
    path = os.path.join(DATA_DIR, name)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _color(c):
    """JSON 颜色 [r,g,b] 或 [r,g,b,a] → tuple。"""
    return tuple(c)


# ─── 原始数据文件 ─────────────────────────────────────────────
# 注：tech.json 在下方"科技"段按 v1/v2 双格式单独加载，此处不重复解析。
RECIPES_DATA = _load("recipes.json")
ENEMIES_DATA = _load("enemies.json")
SPAWNERS_DATA = _load("spawners.json")
WAVES_DATA = _load("waves.json")
TOWERS_DATA = _load("towers.json")
BELTS_DATA = _load("belts.json")
WIRES_DATA = _load("wires.json")
POWER_DATA = _load("power.json")


# ─── 科技 ─────────────────────────────────────────────────────
# v2 格式：tech.json 包含 eras/categories/achievements/breakthroughs/legacy_map
# 向后兼容：TECH_TREE 仍为扁平 dict，legacy ID → 新突破点数据
TECH_DATA = _load("tech.json")
if TECH_DATA.get("version", 1) >= 2:
    # v2 格式
    TECH_ERAS = TECH_DATA["eras"]
    TECH_CATEGORIES = TECH_DATA["categories"]
    TECH_ACHIEVEMENTS = TECH_DATA["achievements"]
    TECH_BREAKTHROUGHS = TECH_DATA["breakthroughs"]
    TECH_LEGACY_MAP = TECH_DATA.get("legacy_map", {})
    TECH_EFFECTS = TECH_DATA.get("effects", {})

    # 构建向后兼容的 TECH_TREE：legacy ID → breakthrough data
    TECH_TREE = {}
    for legacy_id, new_id in TECH_LEGACY_MAP.items():
        if new_id in TECH_BREAKTHROUGHS:
            bt = TECH_BREAKTHROUGHS[new_id]
            TECH_TREE[legacy_id] = {
                "cost": bt["cost"],
                "time": bt["time"],
                "requires": [],  # legacy techs have no cross-requires in the flat view
                "effect": bt.get("effect"),
                "desc": bt["name_cn"],
                "name_cn": bt["name_cn"],
                "era": bt["era"],
                "track": bt["track"],
                "achievement": bt.get("achievement"),
            }
else:
    # v1 格式（旧版）
    TECH_TREE = TECH_DATA["tech_tree"]
    TECH_EFFECTS = TECH_DATA.get("effects", {})
    TECH_ERAS = []
    TECH_CATEGORIES = {}
    TECH_ACHIEVEMENTS = {}
    TECH_BREAKTHROUGHS = {}
    TECH_LEGACY_MAP = {}

# 制作门控的唯一真源：突破点 ID 集合。requires_tech 只能引用这里面的 ID，
# 否则该门控永不可达（历史上 legacy ID 与新树并存时静默失效过）。
TECH_IDS = set(TECH_BREAKTHROUGHS)

# effect 键 → 带该效果的突破点 ID 列表（供 _has_effect_tech 泛化查找）。
TECH_EFFECT_NODES = {}
for _tid, _td in TECH_BREAKTHROUGHS.items():
    _eff = _td.get("effect")
    if _eff:
        TECH_EFFECT_NODES.setdefault(_eff, []).append(_tid)


# ─── 配方 / 物品 ──────────────────────────────────────────────
PROCESS_RECIPES = RECIPES_DATA["processing"]      # key → {in,out,hand,tool,time_hand,time_tool,requires_tool,requires_tech}
TOOLS_RAW = RECIPES_DATA.get("tools", {})         # name → {label_cn,recipe,mass_kg,volume_m3,applies,color,requires_tech}
WEAPONS_RAW = RECIPES_DATA.get("weapons", {})     # name → {label_cn,recipe,mass_kg,volume_m3,damage,range,...,color}
DISMANTLE_REFUND = RECIPES_DATA.get("dismantle_refund", 0.5)

MATERIALS_DATA = RECIPES_DATA.get("materials", {})  # name → {class,color,name_cn,mass_kg,density_kg_m3}
MATERIAL_COLORS = {name: _color(m["color"]) for name, m in MATERIALS_DATA.items()}
MATERIAL_NAMES_CN = {name: m.get("name_cn", name) for name, m in MATERIALS_DATA.items()}
# 参考件质量（kg）：配方/掉落/拆解仍以“件”书写，运行时按此换算成连续 kg。
# 数值是平衡锚点，不代表材料必须按这个尺寸存在（材料库存是连续 kg）。
MATERIAL_MASS_KG = {name: float(m.get("mass_kg", 0.0)) for name, m in MATERIALS_DATA.items()}
# 材料密度（kg/m³）：连续库存换算体积（容量按 m³）。
MATERIAL_DENSITY_KG_M3 = {name: float(m.get("density_kg_m3", 0.0)) for name, m in MATERIALS_DATA.items()}
RAW = {name for name, m in MATERIALS_DATA.items() if m.get("class") == "raw"}
PROCESSED = {name for name, m in MATERIALS_DATA.items() if m.get("class") == "processed"}

# 成件物品（武器/工具）的固定质量与体积；件与物理量硬对应。
TOOL_MASS_KG = {name: float(d.get("mass_kg", 0.0)) for name, d in TOOLS_RAW.items()}
TOOL_VOLUME_M3 = {name: float(d.get("volume_m3", 0.0)) for name, d in TOOLS_RAW.items()}
WEAPON_MASS_KG = {name: float(d.get("mass_kg", 0.0)) for name, d in WEAPONS_RAW.items()}
WEAPON_VOLUME_M3 = {name: float(d.get("volume_m3", 0.0)) for name, d in WEAPONS_RAW.items()}


# ─── 敌人 ─────────────────────────────────────────────────────
ENEMIES_RAW = ENEMIES_DATA["types"]   # name → {base_health,base_speed,base_reward,color,personality,drops}
ENEMY_GLOBAL = ENEMIES_DATA.get("global", {})
TERRAIN_SPEED_MULTS = ENEMIES_DATA.get("terrain_speed", {})
ENEMY_COLORS = {name: _color(ed["color"]) for name, ed in ENEMIES_RAW.items()}
ENEMY_PERSONALITIES = {
    name: dict(ed.get("personality", {})) for name, ed in ENEMIES_RAW.items()}
ENEMY_ENVIRONMENTS = {
    name: dict(ed.get("environment", {})) for name, ed in ENEMIES_RAW.items()}
ENEMY_ATTACKS = {
    name: dict(ed.get("attack", {})) for name, ed in ENEMIES_RAW.items()}
# 掉落表：{敌人类型: [(材料, 数量), ...]}
DROP_TABLES = {
    name: [tuple(d) for d in ed.get("drops", [["wood", 1]])]
    for name, ed in ENEMIES_RAW.items()}
# 敌人形体（物理尺度）：mass_kg 质量（击退动量/摔伤参照）、height_m 身高、
# width_m 盒宽（命中半径/渲染尺寸）、fall_damage_mult 摔伤系数（重甲减半）。
ENEMY_BODIES = {
    name: {
        "mass_kg": float((ed.get("body") or {}).get("mass_kg", 70.0)),
        "height_m": float((ed.get("body") or {}).get("height_m", 1.7)),
        "width_m": float((ed.get("body") or {}).get("width_m", 0.4)),
        "fall_damage_mult": float((ed.get("body") or {}).get("fall_damage_mult", 1.0)),
    }
    for name, ed in ENEMIES_RAW.items()}


# ─── 塔 ───────────────────────────────────────────────────────
TOWERS_RAW = TOWERS_DATA["towers"]     # name → 全部塔属性
TOWER_COLORS = {name: _color(td["color"]) for name, td in TOWERS_RAW.items()}
TOWER_HP = {name: td.get("base_hp", 100) for name, td in TOWERS_RAW.items()}
# 经典塔材料表（从 towers.json 的 materials 字段派生；v13.1 起拆除只返金币，材料不返还）
CLASSIC_TOWER_MATERIALS = {
    name: dict(td.get("materials", {})) for name, td in TOWERS_RAW.items()}
# 开采塔配置（towers.json 的 mining 段；空 = 非开采塔）
TOWER_MINING_CFG = {
    name: dict(td.get("mining", {})) for name, td in TOWERS_RAW.items()
    if td.get("mining")}


# ─── 传送带 ───────────────────────────────────────────────────
# 传送带/均分器/立交桥类型（data/belts.json）：name → 全部带属性
BELTS_RAW = BELTS_DATA["belts"]        # name → {name_cn,base_cost,speed,capacity,requires_tech,color}
BELT_COLORS = {name: _color(td["color"]) for name, td in BELTS_RAW.items()}

# ─── 电线（输电介质） ─────────────────────────────────────────
# 电线类型（data/wires.json）：name → {name_cn,base_cost,voltage_class,rated_voltage_v,
# max_current_a,resistance_per_tile,requires_tech,color}
WIRES_RAW = WIRES_DATA["wires"]        # name → 全部电线属性
WIRE_COLORS = {name: _color(td["color"]) for name, td in WIRES_RAW.items()}

# ─── 电力（发电站 / 电池 / 燃料 / 用电端） ────────────────────
# 电力类型（data/power.json）：stations/batteries/fuels/consumer
STATIONS_RAW = POWER_DATA.get("stations", {})   # name → 全部电站属性
BATTERIES_RAW = POWER_DATA.get("batteries", {})  # name → 全部电池属性
FUELS_DATA = POWER_DATA.get("fuels", {})         # 燃料名 → 热值(焦/件)
# v13：燃料按 kg 存耗；每 kg 热值 = 旧“每件热值 ÷ 参考件质量”，
# 这样同样质量的燃料释放的能量与旧版完全一致（电力平衡本轮不动）。
FUEL_J_PER_KG = {
    name: (float(hv) / MATERIAL_MASS_KG[name])
    for name, hv in FUELS_DATA.items()
    if MATERIAL_MASS_KG.get(name, 0.0) > 0
}

# 电力塔并入塔颜色/生命/材料表（材料表仅数据保留，v13.1 起不参与建造/拆除）
for _sname, _sd in STATIONS_RAW.items():
    TOWER_COLORS[_sname] = _color(_sd["color"])
    TOWER_HP[_sname] = _sd.get("base_hp", 100)
    CLASSIC_TOWER_MATERIALS[_sname] = dict(_sd.get("materials", {}))
for _bname, _bd in BATTERIES_RAW.items():
    TOWER_COLORS[_bname] = _color(_bd["color"])
    TOWER_HP[_bname] = _bd.get("base_hp", 100)
    CLASSIC_TOWER_MATERIALS[_bname] = dict(_bd.get("materials", {}))

# 电压等级标称电压(伏)；等级 → 标称值。等级: LV=低压 MV=中压 HV=高压。
VOLTAGE_CLASS_NOMINAL = {"LV": 220.0, "MV": 10000.0, "HV": 110000.0}
# 电压等级上限(伏)；等级 → 分类边界（"标称电压"是展示值，"等级上限"是分类阈值，
# 二者是不同的真源面）。sim/power.class_of_voltage 只读本表做分类——历史上
# 240/20000 边界硬编码在 sim/power.py，与本表两处漂移风险（7.6.3 收敛）。
# 数据约束（validate 强制）：站点 voltage_v / 电线 rated_voltage_v 必须等于
# nominal；本表必须按 LV→MV→HV 严格递增且覆盖各自 nominal。
VOLTAGE_CLASS_MAX_V = {"LV": 240.0, "MV": 20000.0, "HV": float("inf")}


# ─── 刷怪点 / 侦察兵 ──────────────────────────────────────────
SPAWNERS_CFG = SPAWNERS_DATA
DISTRIBUTION_CFG = SPAWNERS_DATA["distribution"]
SPAWNER_GRID = DISTRIBUTION_CFG["grid"]   # 兼容别名（save 层等使用）


def spawner_kind(kind: str) -> dict:
    """按名字取刷怪点种类配置；未知种类回落 standard。"""
    kinds = SPAWNERS_CFG.get("kinds", {})
    return kinds.get(kind, kinds.get("standard", {"trigger_radii": {}, "scout": {}}))


def spawner_kind_for(biome: str) -> str:
    """生物群系 → 刷怪点种类名（第一个覆盖该群系的种类，无匹配回落 standard）。"""
    for kname, kdef in SPAWNERS_CFG.get("kinds", {}).items():
        if biome in kdef.get("biomes", []):
            return kname
    return "standard"


# 标准种类侦察兵配置（无种类信息时的兜底，如读取存档中的侦察怪）
STANDARD_SCOUT = spawner_kind("standard")["scout"]


def scout_cfg_of(scout) -> dict:
    """返回敌人身上的侦察兵配置（读取存档的侦察怪用标准配置兜底）。"""
    cfg = getattr(scout, "scout_cfg", None)
    return cfg or STANDARD_SCOUT


# ─── 波次 ─────────────────────────────────────────────────────
WAVE_FALLBACK = WAVES_DATA["fallback"]
WAVE_TABLE = {
    int(row["wave"]): {
        "count": row.get("count"),
        "enemy_types": list(row.get("enemy_types") or []),
    }
    for row in WAVES_DATA.get("waves", [])}


def wave_def(wave_num: int) -> dict:
    """第 wave_num 波的构成：显式表优先，缺字段回落到 fallback。"""
    row = WAVE_TABLE.get(int(wave_num), {})
    f = WAVE_FALLBACK
    count = row.get("count")
    if count is None:
        count = f["base_count"] + wave_num * f["count_per_wave"]
    types = row.get("enemy_types") or f["enemy_types_default"]
    return {"count": count, "enemy_types": list(types)}


# ─── 数据合理性校验 ─────────────────────────────────────────
# 导入时全量校验：前置引用存在性、数值范围、表间一致性。
# 任何错误都会在启动时抛 ValueError 并列出全部问题（fail fast，
# 避免"写错科技名/材料名导致门控或配方静默失效"这类难排查的问题）。

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _valid_color(c):
    if not isinstance(c, (list, tuple)) or len(c) not in (3, 4):
        return False
    return all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255
               for v in c)


def _validate_tech(bad, tech_names):
    """校验科技树（TECH_TREE）：cost/time 数值、requires/effect 引用与前置环（DFS）。"""
    for name, td in TECH_TREE.items():
        if not isinstance(td.get("cost"), (int, float)) or td["cost"] < 0:
            bad(f"tech[{name}].cost 非法: {td.get('cost')!r}")
        if not isinstance(td.get("time"), (int, float)) or td["time"] <= 0:
            bad(f"tech[{name}].time 非法: {td.get('time')!r}")
        for req in td.get("requires", []):
            if req not in tech_names:
                bad(f"tech[{name}].requires 引用了不存在的科技: {req!r}")
        eff = td.get("effect")
        if eff is not None and eff not in TECH_EFFECTS:
            bad(f"tech[{name}].effect 引用了未定义的效果键: {eff!r}")
    # 前置环检测（DFS）
    state = {n: 0 for n in TECH_TREE}  # 0=未访问 1=访问中 2=完成

    def dfs(n, path):
        state[n] = 1
        for r in TECH_TREE[n].get("requires", []):
            if r not in TECH_TREE:
                continue  # 已在上方报错
            if state[r] == 1:
                i = path.index(r) if r in path else 0
                bad("科技前置存在环: " + " -> ".join(path[i:] + [r]))
            elif state[r] == 0:
                dfs(r, path + [r])
        state[n] = 2
    for n in TECH_TREE:
        if state[n] == 0:
            dfs(n, [n])


def _validate_breakthroughs(bad):
    """校验突破点（TECH_BREAKTHROUGHS）：cost/time 数值、requires 引用与前置环（迭代式）。"""
    # cost/time 数值合法性 + requires 引用存在性（悬空引用会让 requires_tech
    # 门控或成就页依赖边静默失效，必须 fail fast）。
    for tid, td in TECH_BREAKTHROUGHS.items():
        cost = td.get("cost")
        if not isinstance(cost, (int, float)) or isinstance(cost, bool) \
                or not math.isfinite(cost) or cost < 0:
            bad(f"breakthrough[{tid}].cost 非法(须为有限非负数): {cost!r}")
        tme = td.get("time")
        if not isinstance(tme, (int, float)) or isinstance(tme, bool) \
                or not math.isfinite(tme) or tme <= 0:
            bad(f"breakthrough[{tid}].time 非法(须为有限正数): {tme!r}")
        for req in td.get("requires", []) or []:
            if req not in TECH_BREAKTHROUGHS:
                bad(f"breakthrough[{tid}].requires 引用了不存在的突破点: {req!r}")

    # 前置环检测（迭代式，避免深链触发递归上限）：
    # 环上的节点永远研究不出来，依赖它们的 requires_tech 门控也就永不可达。
    bstate = {tid: 0 for tid in TECH_BREAKTHROUGHS}  # 0=未访问 1=访问中 2=完成
    for start in TECH_BREAKTHROUGHS:
        if bstate[start] != 0:
            continue
        bstate[start] = 1
        path = [start]
        stack = [(start, iter(TECH_BREAKTHROUGHS[start].get("requires", [])))]
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                bstate[node] = 2
                stack.pop()
                path.pop()
                continue
            if nxt not in TECH_BREAKTHROUGHS:
                continue  # 悬空引用已在上方"突破点字段校验"报错，这里只做环检测
            s = bstate[nxt]
            if s == 1:
                i = path.index(nxt) if nxt in path else 0
                bad("突破点前置存在环: " + " -> ".join(path[i:] + [nxt]))
            elif s == 0:
                bstate[nxt] = 1
                path.append(nxt)
                stack.append((nxt, iter(TECH_BREAKTHROUGHS[nxt].get("requires", []))))


def _validate_materials(bad):
    """校验材料（MATERIALS_DATA）：类别、颜色、质量数值。"""
    for mname, md in MATERIALS_DATA.items():
        if md.get("class") not in ("raw", "processed"):
            bad(f"material[{mname}].class 非法: {md.get('class')!r}")
        if not _valid_color(md.get("color")):
            bad(f"material[{mname}].color 非法: {md.get('color')!r}")
        mass = md.get("mass_kg")
        if not isinstance(mass, (int, float)) or mass <= 0:
            bad(f"material[{mname}].mass_kg 非法(须>0): {mass!r}")
        dens = md.get("density_kg_m3")
        if not isinstance(dens, (int, float)) or dens <= 0:
            bad(f"material[{mname}].density_kg_m3 非法(须>0): {dens!r}")


def _validate_recipes(bad, warn, tech_names, mat_names):
    """校验加工配方（PROCESS_RECIPES）：材料/工具/科技引用与数值合法性。"""
    for key, rp in PROCESS_RECIPES.items():
        if rp.get("in") not in mat_names:
            bad(f"recipe[{key}].in 引用了不存在的材料: {rp.get('in')!r}")
        if rp.get("out") not in mat_names:
            bad(f"recipe[{key}].out 引用了不存在的材料: {rp.get('out')!r}")
        if not _is_int(rp.get("hand")) or rp["hand"] < 0:
            bad(f"recipe[{key}].hand 非法: {rp.get('hand')!r}")
        if not _is_int(rp.get("tool")) or rp["tool"] < 1:
            bad(f"recipe[{key}].tool 非法: {rp.get('tool')!r}")
        if rp.get("hand") > 0 and not isinstance(rp.get("time_hand"), (int, float)):
            bad(f"recipe[{key}].time_hand 非法（hand>0 时必须有）: {rp.get('time_hand')!r}")
        if not isinstance(rp.get("time_tool"), (int, float)):
            bad(f"recipe[{key}].time_tool 非法: {rp.get('time_tool')!r}")
        req_tool = rp.get("requires_tool")
        if req_tool is not None and req_tool not in TOOLS_RAW:
            bad(f"recipe[{key}].requires_tool 引用了不存在的工具: {req_tool!r}")
        for t in rp.get("requires_tech", []) or []:
            if t in TECH_IDS:
                continue
            if t in tech_names:
                warn(f"recipe[{key}].requires_tech 仍用 legacy ID {t!r}，应迁移为对应的新突破点 ID")
            else:
                bad(f"recipe[{key}].requires_tech 引用了不存在的科技: {t!r}")


def _validate_tools_weapons(bad, warn, tech_names, mat_names):
    """校验工具与武器（TOOLS_RAW / WEAPONS_RAW）：配方、数值、引用、颜色。"""
    for tname, tdef in TOOLS_RAW.items():
        _mass = tdef.get("mass_kg")
        _vol = tdef.get("volume_m3")
        if not isinstance(_mass, (int, float)) or _mass <= 0:
            bad(f"tool[{tname}].mass_kg 非法(须>0): {_mass!r}")
        if not isinstance(_vol, (int, float)) or _vol <= 0:
            bad(f"tool[{tname}].volume_m3 非法(须>0): {_vol!r}")
        # 采掘工具（带 mining 段）不适用于加工配方，applies 允许为空/None。
        if tdef.get("mining"):
            if tdef.get("applies") not in (None, ""):
                bad(f"tool[{tname}].applies 对采掘工具应为空，却为 {tdef.get('applies')!r}")
        elif tdef.get("applies") not in PROCESS_RECIPES:
            bad(f"tool[{tname}].applies 引用了不存在的加工配方: {tdef.get('applies')!r}")
        for m, a in tdef.get("recipe", {}).items():
            if m not in mat_names:
                bad(f"tool[{tname}].recipe 引用了不存在的材料: {m!r}")
            if not _is_int(a) or a < 1:
                bad(f"tool[{tname}].recipe[{m}] 数量非法: {a!r}")
        for t in tdef.get("requires_tech", []) or []:
            if t in TECH_IDS:
                continue
            if t in tech_names:
                warn(f"tool[{tname}].requires_tech 仍用 legacy ID {t!r}，应迁移为对应的新突破点 ID")
            else:
                bad(f"tool[{tname}].requires_tech 引用了不存在的科技: {t!r}")
    for wname, wdef in WEAPONS_RAW.items():
        _mass = wdef.get("mass_kg")
        _vol = wdef.get("volume_m3")
        if not isinstance(_mass, (int, float)) or _mass <= 0:
            bad(f"weapon[{wname}].mass_kg 非法(须>0): {_mass!r}")
        if not isinstance(_vol, (int, float)) or _vol <= 0:
            bad(f"weapon[{wname}].volume_m3 非法(须>0): {_vol!r}")
        for m, a in wdef.get("recipe", {}).items():
            if m not in mat_names:
                bad(f"weapon[{wname}].recipe 引用了不存在的材料: {m!r}")
            if not _is_int(a) or a < 1:
                bad(f"weapon[{wname}].recipe[{m}] 数量非法: {a!r}")
        for f in ("damage", "range", "cooldown"):
            if not isinstance(wdef.get(f), (int, float)) or wdef[f] <= 0:
                bad(f"weapon[{wname}].{f} 非法: {wdef.get(f)!r}")
        if not isinstance(wdef.get("install_fee"), (int, float)) or wdef["install_fee"] < 0:
            bad(f"weapon[{wname}].install_fee 非法: {wdef.get('install_fee')!r}")
        ps = wdef.get("projectile_speed")
        if ps is not None and (not isinstance(ps, (int, float)) or not 20.0 <= ps <= 120.0):
            bad(f"weapon[{wname}].projectile_speed 应在 [20,120] m/s: {ps!r}")
        kb = wdef.get("knockback")
        if kb is not None and (not isinstance(kb, (int, float)) or kb < 0):
            bad(f"weapon[{wname}].knockback 非法(应≥0): {kb!r}")
        if not _valid_color(wdef.get("color")):
            bad(f"weapon[{wname}].color 非法: {wdef.get('color')!r}")
        for t in wdef.get("requires_tech", []) or []:
            if t in TECH_IDS:
                continue
            if t in tech_names:
                warn(f"weapon[{wname}].requires_tech 仍用 legacy ID {t!r}，应迁移为对应的新突破点 ID")
            else:
                bad(f"weapon[{wname}].requires_tech 引用了不存在的科技: {t!r}")
        bv = wdef.get("special", {}).get("bonus_vs")
        if bv is not None and bv not in ENEMIES_RAW:
            bad(f"weapon[{wname}].special.bonus_vs 引用了不存在的敌人类型: {bv!r}")


def _validate_enemy_core(bad):
    """校验敌人基础属性与形体/性格（ENEMIES_RAW 核心字段）。"""
    for ename, ed in ENEMIES_RAW.items():
        for f in ("base_health", "base_speed", "base_reward"):
            if not isinstance(ed.get(f), (int, float)) or ed[f] <= 0:
                bad(f"enemy[{ename}].{f} 非法: {ed.get(f)!r}")
        if not _valid_color(ed.get("color")):
            bad(f"enemy[{ename}].color 非法: {ed.get('color')!r}")
        body = ed.get("body") or {}
        if "mass_kg" in body and (not isinstance(body["mass_kg"], (int, float)) or body["mass_kg"] <= 0):
            bad(f"enemy[{ename}].body.mass_kg 非法: {body['mass_kg']!r}")
        for f in ("height_m", "width_m"):
            if f in body and (not isinstance(body[f], (int, float)) or not 0.2 <= body[f] <= 4.0):
                bad(f"enemy[{ename}].body.{f} 应在 [0.2,4.0] 米: {body[f]!r}")
        if "fall_damage_mult" in body and (not isinstance(body["fall_damage_mult"], (int, float))
                                           or not 0.0 <= body["fall_damage_mult"] <= 2.0):
            bad(f"enemy[{ename}].body.fall_damage_mult 应在 [0,2]: {body['fall_damage_mult']!r}")
        pers = ed.get("personality") or {}
        for f in ("direct", "terrain_aware", "aggressive", "wobble"):
            if f not in pers:
                bad(f"enemy[{ename}].personality 缺少键 {f}")
        # 寻路偏好（有默认值，缺失不报错，值非法才报错）
        if "climb_limit" in pers and (not isinstance(pers["climb_limit"], (int, float)) or pers["climb_limit"] <= 0):
            bad(f"enemy[{ename}].personality.climb_limit 非法: {pers['climb_limit']!r}")
        # 挖掘能力：新语义 dig_power（倍率），旧档兼容键 dig_speed 仍接受
        for f in ("dig_power", "dig_speed"):
            if f in pers and (not isinstance(pers[f], (int, float)) or pers[f] < 0):
                bad(f"enemy[{ename}].personality.{f} 非法: {pers[f]!r}")
        for f in ("crowd_avoidance", "tower_hostility"):
            if f in pers and (not isinstance(pers[f], (int, float)) or not 0.0 <= pers[f] <= 1.0):
                bad(f"enemy[{ename}].personality.{f} 应在 [0,1]: {pers[f]!r}")
        if "detour_tolerance" in pers and (not isinstance(pers["detour_tolerance"], (int, float)) or pers["detour_tolerance"] < 1.0):
            bad(f"enemy[{ename}].personality.detour_tolerance 应 ≥1.0: {pers['detour_tolerance']!r}")


def _validate_enemy_behavior(bad, mat_names):
    """校验敌人环境/攻击/掉落（地形群系、掉落材料与数量）。"""
    # 群系/方块名注册表（blocks/biomes 为纯数据模块，无循环依赖）
    from blocks import BLOCK_NAME
    from sim.world.biomes import BIOMES as _BIOME_NAMES
    block_names = set(BLOCK_NAME.values())
    for ename, ed in ENEMIES_RAW.items():
        env = ed.get("environment") or {}
        ws = env.get("weather_speed") or {}
        for f in ("rain", "snow"):
            if f in ws and (not isinstance(ws[f], (int, float)) or not 0.0 < ws[f] <= 2.0):
                bad(f"enemy[{ename}].environment.weather_speed.{f} 应在 (0,2]: {ws[f]!r}")
        for b, mult in (env.get("terrain_speed") or {}).items():
            if b not in _BIOME_NAMES:
                bad(f"enemy[{ename}].environment.terrain_speed 引用了不存在的群系: {b!r}")
            if not isinstance(mult, (int, float)) or mult <= 0:
                bad(f"enemy[{ename}].environment.terrain_speed[{b}] 非法: {mult!r}")
        for blk, mult in (env.get("surface_affinity") or {}).items():
            if blk not in block_names:
                bad(f"enemy[{ename}].environment.surface_affinity 引用了不存在的方块: {blk!r}")
            if not isinstance(mult, (int, float)) or mult <= 0:
                bad(f"enemy[{ename}].environment.surface_affinity[{blk}] 非法: {mult!r}")
        atk = ed.get("attack") or {}
        for f in ("damage", "cooldown", "range"):
            if f in atk and (not isinstance(atk[f], (int, float)) or atk[f] <= 0):
                bad(f"enemy[{ename}].attack.{f} 非法: {atk.get(f)!r}")
        drops = ed.get("drops") or []
        if not drops:
            bad(f"enemy[{ename}].drops 为空")
        for d in drops:
            if not isinstance(d, (list, tuple)) or len(d) != 2:
                bad(f"enemy[{ename}].drops 项格式非法: {d!r}")
                continue
            if d[0] not in mat_names:
                bad(f"enemy[{ename}].drops 引用了不存在的材料: {d[0]!r}")
            if not _is_int(d[1]) or d[1] < 1:
                bad(f"enemy[{ename}].drops 数量非法: {d[1]!r}")


def _validate_enemy_global(bad):
    """校验敌人全局参数与地形速度倍率（ENEMY_GLOBAL / TERRAIN_SPEED_MULTS）。"""
    eg = ENEMY_GLOBAL
    for f in ("base_damage", "health_growth", "speed_growth", "reward_growth"):
        if not isinstance(eg.get(f), (int, float)):
            bad(f"enemies.global.{f} 缺失或非法: {eg.get(f)!r}")
    for biome, mult in TERRAIN_SPEED_MULTS.items():
        if not isinstance(mult, (int, float)) or mult <= 0:
            bad(f"enemies.terrain_speed[{biome}] 非法: {mult!r}")


def _validate_towers(bad, warn, tech_names, mat_names, enemy_names):
    """校验塔（TOWERS_RAW）：攻击/生命/颜色/科技/材料/引用。"""
    for tn, tdef in TOWERS_RAW.items():
        no_atk = bool(tdef.get("no_attack", False))
        if not isinstance(tdef.get("no_attack", False), bool):
            bad(f"tower[{tn}].no_attack 应为布尔: {tdef.get('no_attack')!r}")
        # 攻击属性：防御塔(no_attack)允许 0(永不索敌开火)；攻击塔仍须 >0
        for f in ("base_damage", "base_range", "base_cooldown", "base_cost"):
            v = tdef.get(f)
            if not isinstance(v, (int, float)) or (v < 0 if no_atk else v <= 0):
                bad(f"tower[{tn}].{f} 非法: {tdef.get(f)!r}")
        ws = tdef.get("weapon_slots", 0)
        if not isinstance(ws, int) or isinstance(ws, bool) or ws < 0:
            bad(f"tower[{tn}].weapon_slots 非法: {ws!r}")
        if not isinstance(tdef.get("base_hp", 100), (int, float)) or tdef.get("base_hp", 100) <= 0:
            bad(f"tower[{tn}].base_hp 非法: {tdef.get('base_hp')!r}")
        for f in ("storage_capacity", "processing_capacity"):
            if f in tdef:
                v = tdef[f]
                if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                    bad(f"tower[{tn}].{f} 非法(须≥0, m³): {v!r}")
        if not _valid_color(tdef.get("color")):
            bad(f"tower[{tn}].color 非法: {tdef.get('color')!r}")
        for t in tdef.get("requires_tech", []) or []:
            if t in TECH_IDS:
                continue
            if t in tech_names:
                warn(f"tower[{tn}].requires_tech 仍用 legacy ID {t!r}，应迁移为对应的新突破点 ID")
            else:
                bad(f"tower[{tn}].requires_tech 引用了不存在的科技: {t!r}")
        for m in tdef.get("materials", {}):
            if m not in mat_names:
                bad(f"tower[{tn}].materials 引用了不存在的材料: {m!r}")
        bv = tdef.get("bonus_vs")
        if bv is not None and bv not in enemy_names:
            bad(f"tower[{tn}].bonus_vs 引用了不存在的敌人类型: {bv!r}")
        sr = tdef.get("splash_radius", 0.0)
        if not isinstance(sr, (int, float)) or sr < 0:
            bad(f"tower[{tn}].splash_radius 非法: {sr!r}")
        ps = tdef.get("projectile_speed")
        if ps is not None and (not isinstance(ps, (int, float)) or not 20.0 <= ps <= 120.0):
            bad(f"tower[{tn}].projectile_speed 应在 [20,120] m/s: {ps!r}")
        kb = tdef.get("knockback")
        if kb is not None and (not isinstance(kb, (int, float)) or kb < 0):
            bad(f"tower[{tn}].knockback 非法(应≥0): {kb!r}")


def _validate_belts(bad, warn, tech_names):
    """校验传送带（BELTS_RAW）：名称/成本/速度/容量/颜色/科技。"""
    for bn, bdef in BELTS_RAW.items():
        if not bdef.get("name_cn"):
            bad(f"belt[{bn}].name_cn 缺失或为空")
        if not isinstance(bdef.get("base_cost"), (int, float)) or bdef["base_cost"] <= 0:
            bad(f"belt[{bn}].base_cost 非法: {bdef.get('base_cost')!r}")
        if not isinstance(bdef.get("speed"), (int, float)) or bdef["speed"] <= 0:
            bad(f"belt[{bn}].speed 非法: {bdef.get('speed')!r}")
        if not isinstance(bdef.get("capacity"), (int, float)) or bdef["capacity"] <= 0:
            bad(f"belt[{bn}].capacity 非法: {bdef.get('capacity')!r}")
        if not _valid_color(bdef.get("color")):
            bad(f"belt[{bn}].color 非法: {bdef.get('color')!r}")
        for t in bdef.get("requires_tech", []) or []:
            if t in TECH_IDS:
                continue
            if t in tech_names:
                warn(f"belt[{bn}].requires_tech 仍用 legacy ID {t!r}，应迁移为对应的新突破点 ID")
            else:
                bad(f"belt[{bn}].requires_tech 引用了不存在的科技: {t!r}")


def _validate_wires(bad, warn, tech_names):
    """校验电线（WIRES_RAW）：名称/成本/电压/电流/电阻/颜色/科技。"""
    for wn, wdef in WIRES_RAW.items():
        if not wdef.get("name_cn"):
            bad(f"wire[{wn}].name_cn 缺失或为空")
        if not isinstance(wdef.get("base_cost"), (int, float)) or wdef["base_cost"] <= 0:
            bad(f"wire[{wn}].base_cost 非法: {wdef.get('base_cost')!r}")
        vc = wdef.get("voltage_class")
        if vc not in VOLTAGE_CLASS_NOMINAL:
            bad(f"wire[{wn}].voltage_class 非法(应为 LV/MV/HV): {vc!r}")
        if not isinstance(wdef.get("rated_voltage_v"), (int, float)) or wdef["rated_voltage_v"] <= 0:
            bad(f"wire[{wn}].rated_voltage_v 非法: {wdef.get('rated_voltage_v')!r}")
        _wnom = VOLTAGE_CLASS_NOMINAL.get(vc)
        if _wnom is not None and float(wdef.get("rated_voltage_v")) != _wnom:
            # 7.6.3 电压单一真源：额定电压必须等于等级标称（否则分类/传输口径漂移）
            bad(f"wire[{wn}].rated_voltage_v={wdef.get('rated_voltage_v')!r} "
                f"与标称 {vc}={_wnom!r} 不一致")
        if not isinstance(wdef.get("max_current_a"), (int, float)) or wdef["max_current_a"] <= 0:
            bad(f"wire[{wn}].max_current_a 非法: {wdef.get('max_current_a')!r}")
        if not isinstance(wdef.get("resistance_per_tile"), (int, float)) or wdef["resistance_per_tile"] < 0:
            bad(f"wire[{wn}].resistance_per_tile 非法: {wdef.get('resistance_per_tile')!r}")
        if not _valid_color(wdef.get("color")):
            bad(f"wire[{wn}].color 非法: {wdef.get('color')!r}")
        for t in wdef.get("requires_tech", []) or []:
            if t in TECH_IDS:
                continue
            if t in tech_names:
                warn(f"wire[{wn}].requires_tech 仍用 legacy ID {t!r}，应迁移为对应的新突破点 ID")
            else:
                bad(f"wire[{wn}].requires_tech 引用了不存在的科技: {t!r}")


def _validate_stations(bad, warn, tech_names, mat_names):
    """校验发电站（STATIONS_RAW）：电压/功率/燃料/条件/颜色/科技。"""
    for sn, sdef in STATIONS_RAW.items():
        if not sdef.get("name_cn"):
            bad(f"station[{sn}].name_cn 缺失或为空")
        oc = sdef.get("output_class")
        if oc not in VOLTAGE_CLASS_NOMINAL:
            bad(f"station[{sn}].output_class 非法(应为 LV/MV/HV): {oc!r}")
        for f in ("rated_kw", "voltage_v", "base_cost", "base_hp"):
            if not isinstance(sdef.get(f), (int, float)) or sdef[f] <= 0:
                bad(f"station[{sn}].{f} 非法: {sdef.get(f)!r}")
        _snom = VOLTAGE_CLASS_NOMINAL.get(oc)
        if _snom is not None and float(sdef.get("voltage_v")) != _snom:
            # 7.6.3 电压单一真源：站点电压必须等于其输出等级标称
            bad(f"station[{sn}].voltage_v={sdef.get('voltage_v')!r} "
                f"与标称 {oc}={_snom!r} 不一致")
        if sdef.get("condition") not in (None, "water_adjacent", "wind", "solar"):
            bad(f"station[{sn}].condition 非法: {sdef.get('condition')!r}")
        eff = sdef.get("efficiency")
        if sdef.get("fuel_types") is not None:
            if not isinstance(eff, (int, float)) or not 0.0 < eff <= 1.0:
                bad(f"station[{sn}].efficiency 非法(燃电站必须有 0<eff<=1): {eff!r}")
            for fname in sdef["fuel_types"]:
                if fname not in mat_names:
                    bad(f"station[{sn}].fuel_types 引用了不存在的材料: {fname!r}")
        if not _valid_color(sdef.get("color")):
            bad(f"station[{sn}].color 非法: {sdef.get('color')!r}")
        for m in sdef.get("materials", {}):
            if m not in mat_names:
                bad(f"station[{sn}].materials 引用了不存在的材料: {m!r}")
        for t in sdef.get("requires_tech", []) or []:
            if t in TECH_IDS:
                continue
            if t in tech_names:
                warn(f"station[{sn}].requires_tech 仍用 legacy ID {t!r}，应迁移为对应的新突破点 ID")
            else:
                bad(f"station[{sn}].requires_tech 引用了不存在的科技: {t!r}")


def _validate_batteries(bad, warn, tech_names, mat_names):
    """校验电池（BATTERIES_RAW）：电压/能量/电流/成本/颜色/科技。"""
    for bn, bdef in BATTERIES_RAW.items():
        if not bdef.get("name_cn"):
            bad(f"battery[{bn}].name_cn 缺失或为空")
        for f in ("cell_voltage_v", "cell_energy_j", "cell_max_current_a", "base_cost", "base_hp"):
            if not isinstance(bdef.get(f), (int, float)) or bdef[f] <= 0:
                bad(f"battery[{bn}].{f} 非法: {bdef.get(f)!r}")
        if bdef.get("voltage_class") not in VOLTAGE_CLASS_NOMINAL:
            bad(f"battery[{bn}].voltage_class 非法: {bdef.get('voltage_class')!r}")
        if not _valid_color(bdef.get("color")):
            bad(f"battery[{bn}].color 非法: {bdef.get('color')!r}")
        for m in bdef.get("materials", {}):
            if m not in mat_names:
                bad(f"battery[{bn}].materials 引用了不存在的材料: {m!r}")
        for t in bdef.get("requires_tech", []) or []:
            if t in TECH_IDS:
                continue
            if t in tech_names:
                warn(f"battery[{bn}].requires_tech 仍用 legacy ID {t!r}，应迁移为对应的新突破点 ID")
            else:
                bad(f"battery[{bn}].requires_tech 引用了不存在的科技: {t!r}")


def _validate_fuels(bad, mat_names):
    """校验燃料热值（FUELS_DATA）：材料引用与热值数值。"""
    for fname, hv in FUELS_DATA.items():
        if fname not in mat_names:
            bad(f"fuels 引用了不存在的材料: {fname!r}")
        if not isinstance(hv, (int, float)) or hv <= 0:
            bad(f"fuels[{fname}] 热值非法: {hv!r}")


def _validate_spawners(bad, warn, enemy_names):
    """校验刷怪点/侦察兵（SPAWNERS_CFG / DISTRIBUTION_CFG）：分布与种类。"""
    dist = DISTRIBUTION_CFG
    for f in ("grid", "density", "base_materialize_radius", "materialize_radius",
              "path_max_steps", "awake_count"):
        if not isinstance(dist.get(f), (int, float)) or dist[f] <= 0:
            bad(f"spawners.distribution.{f} 缺失或非法: {dist.get(f)!r}")
    kinds = SPAWNERS_CFG.get("kinds", {})
    if "standard" not in kinds:
        bad("spawners.kinds 缺少 standard（兜底种类）")
    covered_biomes = {}
    for kname, kd in kinds.items():
        biomes = kd.get("biomes") or []
        if not biomes:
            bad(f"spawners.kinds[{kname}].biomes 为空")
        for b in biomes:
            if b in covered_biomes:
                warn(f"spawners.kinds 生物群系 {b} 被 {covered_biomes[b]} 与 {kname} 同时覆盖（按 kinds 顺序取第一个）")
            else:
                covered_biomes[b] = kname
        tr = kd.get("trigger_radii") or {}
        for f in ("presence", "build", "combat", "edit"):
            if not isinstance(tr.get(f), (int, float)) or tr[f] <= 0:
                bad(f"spawners.kinds[{kname}].trigger_radii.{f} 非法: {tr.get(f)!r}")
        sc = kd.get("scout") or {}
        if sc.get("enemy_type") not in enemy_names:
            bad(f"spawners.kinds[{kname}].scout.enemy_type 引用了不存在的敌人类型: {sc.get('enemy_type')!r}")
        if not _is_int(sc.get("batch")) or sc["batch"] < 1:
            bad(f"spawners.kinds[{kname}].scout.batch 非法: {sc.get('batch')!r}")
        for f in ("perception_radius", "wander_duration", "turn_interval",
                  "probe_dist", "meet_radius", "edit_radius"):
            if not isinstance(sc.get(f), (int, float)) or sc[f] <= 0:
                bad(f"spawners.kinds[{kname}].scout.{f} 缺失或非法: {sc.get(f)!r}")
        # 以下可为 0（合法"关闭"值：关闭噪声/换向，速度倍率 0=静止）
        # history#R8-R1：noise_bias 已从数据/校验移除——全库零运行时消费
        # （侦察兵实际用 noise_jitter/wander_turn 换向，never 读 noise_bias）。
        for f in ("wander_speed_mult", "wander_turn", "noise_jitter"):
            if not isinstance(sc.get(f), (int, float)) or sc[f] < 0:
                bad(f"spawners.kinds[{kname}].scout.{f} 缺失或非法: {sc.get(f)!r}")


def _validate_waves(bad, warn, enemy_names):
    """校验波次（WAVES_DATA / WAVE_FALLBACK）：波号/数量/敌型与回落参数。"""
    for wrow in WAVES_DATA.get("waves", []):
        wn = wrow.get("wave")
        if not _is_int(wn) or wn < 1:
            bad(f"waves[].wave 非法: {wn!r}")
        cnt = wrow.get("count")
        if cnt is not None and (not _is_int(cnt) or cnt < 1):
            bad(f"waves[wave={wn}].count 非法: {cnt!r}")
        types = wrow.get("enemy_types")
        if types is not None:
            for et in types:
                if et not in enemy_names:
                    bad(f"waves[wave={wn}].enemy_types 引用了不存在的敌人类型: {et!r}")
    fb = WAVE_FALLBACK
    for f in ("base_count", "count_per_wave", "interval_base", "interval_min",
              "interval_decay", "bonus_base", "bonus_per_wave", "score_per_wave"):
        if not isinstance(fb.get(f), (int, float)):
            bad(f"waves.fallback.{f} 缺失或非法: {fb.get(f)!r}")
    for et in fb.get("enemy_types_default", []):
        if et not in enemy_names:
            bad(f"waves.fallback.enemy_types_default 引用了不存在的敌人类型: {et!r}")
    if (isinstance(fb.get("interval_min"), (int, float))
            and isinstance(fb.get("interval_base"), (int, float))
            and fb["interval_min"] > fb["interval_base"]):
        bad(f"waves.fallback.interval_min({fb['interval_min']}) 大于 interval_base({fb['interval_base']})")


def _collect_data_issues():
    """返回 (errors, warnings)。errors 会阻止启动；warnings 仅提示。"""
    errs, warns = [], []
    bad = errs.append
    warn = warns.append

    # 各校验段共享的引用集合（按原校验顺序在段首计算）
    tech_names = set(TECH_TREE)
    mat_names = set(MATERIALS_DATA)
    enemy_names = set(ENEMIES_RAW)

    # ── 科技 ──
    _validate_tech(bad, tech_names)
    _validate_breakthroughs(bad)

    # ── 材料 / 配方 / 工具 / 武器 ──
    _validate_materials(bad)
    _validate_recipes(bad, warn, tech_names, mat_names)
    _validate_tools_weapons(bad, warn, tech_names, mat_names)

    # ── 敌人 ──
    _validate_enemy_core(bad)
    _validate_enemy_behavior(bad, mat_names)
    _validate_enemy_global(bad)

    # ── 塔 ──
    _validate_towers(bad, warn, tech_names, mat_names, enemy_names)

    # ── 传送带 ──
    _validate_belts(bad, warn, tech_names)

    # ── 电线 ──
    _validate_wires(bad, warn, tech_names)

    # ── 发电站 / 电池 / 燃料 ──
    _validate_stations(bad, warn, tech_names, mat_names)
    _validate_batteries(bad, warn, tech_names, mat_names)
    _validate_fuels(bad, mat_names)

    # ── 电压等级表（7.6.3 真源自洽：NOMINAL 与 MAX_V 必须一致，否则分类漂移） ──
    _vc_prev = 0.0
    for _vc in ("LV", "MV", "HV"):
        _mv = VOLTAGE_CLASS_MAX_V.get(_vc)
        if not isinstance(_mv, (int, float)):
            bad(f"VOLTAGE_CLASS_MAX_V[{_vc}] 缺失或非法: {_mv!r}")
            continue
        if _mv <= _vc_prev:
            bad(f"VOLTAGE_CLASS_MAX_V 未按 LV→MV→HV 严格递增（{_vc} 段 "
                f"{_mv!r} <= 前一段 {_vc_prev!r}）")
            continue
        _nom = VOLTAGE_CLASS_NOMINAL.get(_vc)
        if _nom is None or _nom > _mv:
            bad(f"VOLTAGE_CLASS_MAX_V[{_vc}]={_mv!r} 未覆盖标称电压 "
                f"nominal={_nom!r}")
            continue
        _vc_prev = _mv

    # ── 刷怪点 / 侦察兵 ──
    _validate_spawners(bad, warn, enemy_names)

    # ── 波次 ──
    _validate_waves(bad, warn, enemy_names)

    return errs, warns


def validate_data():
    """启动校验：发现问题抛 ValueError（列出全部），警告打印到 stderr。"""
    errs, warns = _collect_data_issues()
    for w in warns:
        log.warning("[gamedata] 警告: %s", w)
    if errs:
        raise ValueError(
            "data/*.json 数据校验失败，共 %d 项问题:\n  - %s"
            % (len(errs), "\n  - ".join(errs)))


# 导入即校验（fail fast）
validate_data()
