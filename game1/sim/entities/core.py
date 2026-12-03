"""
entities.py - 游戏实体
Tower, Enemy, Projectile 类定义 + 类型定义
塔/敌人类型数据来自 data/towers.json / data/enemies.json（经 gamedata 构建）。
"""

import config
import functools
import gamedata
import math
from random import Random as _Random
from items import CLASSIC_TOWER_MATERIALS, item_volume, WEAPON_TYPES, TOOL_TYPES
from blocks import is_solid, get_block as _block_def, BLOCK_ID
from log import get_logger

# 7.5.4 随机源收敛：sim 核心不依赖全局 random 模块（可移植性）。实体构造
# 一律显式注入 universe.rng（seed 派生）；无注入时的回退用**固定种子实例**
# （确定性），不再回落全局 random（其状态随测试顺序漂移）。
_FALLBACK_RNG = _Random(0)
# 7.2.1 去环：共享纯函数移至 entities/behaviors/_shared.py，core/modules 共用
from sim.entities.behaviors._shared import (  # noqa: F401  (re-export 保持 from sim.entities.core import _xxx 兼容)
    _bucket_used, _bucket_kind, _bucket_deposit, _bucket_withdraw,
    _segment_blocked, _SLOW_EPS, _seg_hits_cell,
)
import sim.entities.behaviors.tower_combat as tower_combat  # noqa: E402  7.2.2c 直调
# 7.3.5 塔研究槽：research_* 状态迁 sim.state.research.ResearchLane
# （EntityStore.research_slots 按 tower_id 持有；Tower 属性经 slot 委托，
#  ResearchService/tech-tree UI 零改动——sim-contract §6.1）。
from sim.state.research import ResearchLane  # noqa: E402

log = get_logger("entities")


# ─── 塔类型定义 ────────────────────────────────────────────

class TowerType:
    """塔类型定义

    定位字段（让每种塔不可替代）:
      slow_factor / slow_duration  — 命中后减速(sand_trap)
      splash_radius / splash_falloff — 命中后范围溅射衰减伤害(water_cannon)
      bonus_vs / bonus_mult        — 对特定敌人类型增伤(metal_tower 打坦克)
    防御塔字段:
      no_attack   — True 表示塔自身永不索敌开火（仅高血量挡路，攻击来自挂载武器）
      weapon_slots— 可挂载武器槽位数（0 = 不可挂载）
    仓储塔字段:
      storage_capacity — 固定仓储容量（m³；0 = 非仓储塔）
    加工塔字段:
      processing_capacity — 固定加工容量（m³；0 = 非加工塔）
    研究塔字段:
      research_attr — 基础学识属性（等级制，每级 +config.RESEARCH_ATTR_PER_LEVEL；
                       0 = 非研究塔）。研究塔也带 storage_capacity（存工具/材料）。
    电力字段（电站/电池，来自 data/power.json）:
      power_kind — None/"station"/"battery"（0 非电力塔）。
      电站: power_class(输出电压等级)/rated_kw/output_voltage_v/fuel_types/efficiency/condition_kind。
      电池: cell_voltage_v/cell_energy_j/cell_max_current_a。
    显示字段:
      name_cn — 中文显示名（来自 towers.json/power.json 的 name_cn；缺省回退 type_name）。
    """
    def __init__(self, type_name, base_damage, base_range, base_cooldown,
                 base_cost, requires_tech=None,
                 slow_factor=1.0, slow_duration=0.0,
                 splash_radius=0.0, splash_falloff=0.5,
                 bonus_vs=None, bonus_mult=1.0,
                 no_attack=False, weapon_slots=0, storage_capacity=0,
                 processing_capacity=0, research_attr=0,
                 power_kind=None, power_class=None, rated_kw=0.0,
                 output_voltage_v=0.0, fuel_types=None, efficiency=1.0,
                 condition_kind=None, cell_voltage_v=0.0,
                 cell_energy_j=0.0, cell_max_current_a=0.0,
                 mining_cfg=None, name_cn=None,
                 projectile_speed=0.0, knockback=0.0):
        self.type_name = type_name
        # 中文显示名（缺省回退 type_name，保证 HUD 等展示路径始终可读）
        self.name_cn = name_cn or type_name
        self.base_damage = base_damage
        self.base_range = base_range
        self.base_cooldown = base_cooldown
        self.base_cost = base_cost
        # 物理尺度：抛射初速(m/s，0=回退 config.PROJECTILE_SPEED)与命中冲量(N·s)
        self.projectile_speed = float(projectile_speed or 0.0)
        self.knockback = float(knockback or 0.0)
        self.requires_tech = requires_tech or []
        self.slow_factor = slow_factor
        self.slow_duration = slow_duration
        self.splash_radius = splash_radius
        self.splash_falloff = splash_falloff
        self.bonus_vs = bonus_vs
        self.bonus_mult = bonus_mult
        # 防御塔(no_attack): 塔自身永不索敌开火，攻击只来自挂载的武器
        self.no_attack = bool(no_attack)
        # 武器挂载槽位上限（0 = 不可挂载）
        self.weapon_slots = int(weapon_slots or 0)
        # 仓储容量（m³；0 = 非仓储塔）
        self.storage_capacity = float(storage_capacity or 0)
        # 加工容量（m³；0 = 非加工塔）
        self.processing_capacity = float(processing_capacity or 0)
        # 研究塔基础学识属性（0 = 非研究塔）
        self.research_attr = int(research_attr or 0)
        # 电力塔字段（None/0 = 非电力塔）
        self.power_kind = power_kind
        self.power_class = power_class
        self.rated_kw = float(rated_kw or 0.0)
        self.output_voltage_v = float(output_voltage_v or 0.0)
        self.fuel_types = list(fuel_types) if fuel_types else None
        self.efficiency = float(efficiency or 1.0)
        self.condition_kind = condition_kind
        self.cell_voltage_v = float(cell_voltage_v or 0.0)
        self.cell_energy_j = float(cell_energy_j or 0.0)
        self.cell_max_current_a = float(cell_max_current_a or 0.0)
        # 开采塔配置（空 = 非开采塔）
        self.mining_cfg = dict(mining_cfg or {})

    @property
    def is_power(self):
        """是否为电力塔（电站或电池）。"""
        return self.power_kind in ("station", "battery")

    @property
    def is_research(self):
        """是否为研究塔（research_attr > 0）。"""
        return self.research_attr > 0

    @property
    def is_mining(self):
        """是否为开采塔（mining_cfg 非空）。"""
        return bool(self.mining_cfg)

    def mining_attr(self, key, default=0):
        """取开采塔配置字段（footprint_min/max/ring/mine_range/...）。"""
        return self.mining_cfg.get(key, default)

    @property
    def color(self):
        return gamedata.TOWER_COLORS.get(self.type_name, (128, 128, 128))

    def body_dims(self, footprint=None):
        """塔身 3D 造型 (w, h, d, y_off) — 实塔渲染与放置预览/拆除高亮共用。

        y_off 是塔身中心相对 pos[1]（=地表顶面 surface+1）的抬升：
        经典/武器塔半嵌入地表，仓储/加工箱与城墙立在顶面上。
        几何只此一份来源，改这里即可，否则预览与实塔会再次错位。
        footprint=(m,n) 为开采塔实际足迹（默认取配置最小值）。
        """
        if self.is_mining:
            m, n = footprint or (self.mining_attr("footprint_min", 3),
                                 self.mining_attr("footprint_min", 3))
            # 开采塔：足迹平台（m×n 矮箱）+ 中央井架，立在顶面上
            return (m * 0.9, 1.4, n * 0.9, 0.7)
        if self.is_research:
            # 研究塔：比仓储/加工矮箱更高，便于与普通仓储区分（仍可挂 1 武器）
            return (0.6, 1.6, 0.6, 0.8)
        if self.is_power:
            # 电力塔（电站/电池）：略宽矮箱（区分于普通塔/仓储）
            return (0.7, 1.2, 0.7, 0.6)
        if self.storage_capacity or self.processing_capacity:
            return (0.65, 1.1, 0.65, 0.55)
        if self.no_attack:
            return (0.6, 2.2, 0.6, 1.1)
        return (0.5, 1.0, 0.5, 0.0)


# ─── 塔类型（来自 data/towers.json） ──────────────────────────
# 设计意图: stone=基础输出, sand=控场(减速), water=清群(溅射), metal=反坦克(增伤)
TOWER_TYPES = {}
for _name, _d in gamedata.TOWERS_RAW.items():
    TOWER_TYPES[_name] = TowerType(
        _name,
        name_cn=_d.get("name_cn"),
        base_damage=_d["base_damage"],
        base_range=_d["base_range"],
        base_cooldown=_d["base_cooldown"],
        base_cost=_d["base_cost"],
        requires_tech=list(_d.get("requires_tech", [])),
        slow_factor=_d.get("slow_factor", 1.0),
        slow_duration=_d.get("slow_duration", 0.0),
        splash_radius=_d.get("splash_radius", 0.0),
        splash_falloff=_d.get("splash_falloff", 0.5),
        bonus_vs=_d.get("bonus_vs"),
        bonus_mult=_d.get("bonus_mult", 1.0),
        no_attack=_d.get("no_attack", False),
        weapon_slots=_d.get("weapon_slots", 0),
        storage_capacity=_d.get("storage_capacity", 0),
        processing_capacity=_d.get("processing_capacity", 0),
        research_attr=_d.get("research_attr", 0),
        mining_cfg=gamedata.TOWER_MINING_CFG.get(_name),
        projectile_speed=_d.get("projectile_speed", 0.0),
        knockback=_d.get("knockback", 0.0),
    )

# ─── 电力塔类型（发电站 / 电池，来自 data/power.json） ────────
# 并入 TOWER_TYPES（与经典塔同构），供放置/渲染/存档统一处理。
for _sname, _sd in gamedata.STATIONS_RAW.items():
    TOWER_TYPES[_sname] = TowerType(
        _sname,
        name_cn=_sd.get("name_cn"),
        base_damage=0, base_range=0, base_cooldown=1.0,
        base_cost=_sd["base_cost"],
        requires_tech=list(_sd.get("requires_tech", [])),
        no_attack=True, weapon_slots=0,
        power_kind="station",
        power_class=_sd.get("output_class", "LV"),
        rated_kw=_sd.get("rated_kw", 0),
        output_voltage_v=_sd.get("voltage_v", 0),
        fuel_types=_sd.get("fuel_types"),
        efficiency=_sd.get("efficiency", 1.0),
        condition_kind=_sd.get("condition"),
    )
for _bname, _bd in gamedata.BATTERIES_RAW.items():
    TOWER_TYPES[_bname] = TowerType(
        _bname,
        name_cn=_bd.get("name_cn"),
        base_damage=0, base_range=0, base_cooldown=1.0,
        base_cost=_bd["base_cost"],
        requires_tech=list(_bd.get("requires_tech", [])),
        no_attack=True, weapon_slots=0,
        power_kind="battery",
        power_class=_bd.get("voltage_class", "LV"),
        cell_voltage_v=_bd.get("cell_voltage_v", 0),
        cell_energy_j=_bd.get("cell_energy_j", 0),
        cell_max_current_a=_bd.get("cell_max_current_a", 0),
    )


# ─── 敌人类型定义 ──────────────────────────────────────────

class EnemyType:
    """敌人类型定义

    body 字段（物理尺度，来自 data/enemies.json 的 body 段）:
      mass_kg         — 质量 kg（击退动量 J/mass=Δv、摔伤参照）
      height_m        — 身高 m（渲染尺寸/命中竖直范围）
      width_m         — 盒宽 m（命中半径/渲染尺寸/分离半径）
      fall_damage_mult— 摔伤系数（重甲怪减半）
    """
    def __init__(self, type_name, base_health, base_speed, base_reward,
                 body=None):
        self.type_name = type_name
        self.base_health = base_health
        self.base_speed = base_speed
        self.base_reward = base_reward
        body = body or {}
        self.mass_kg = float(body.get("mass_kg", 70.0))
        self.height_m = float(body.get("height_m", 1.7))
        self.width_m = float(body.get("width_m", 0.4))
        self.fall_damage_mult = float(body.get("fall_damage_mult", 1.0))

    @property
    def color(self):
        return gamedata.ENEMY_COLORS.get(self.type_name, (200, 50, 50))

    @property
    def hit_radius(self):
        """抛射体命中半径（米）：盒宽一半 + 弹体余量。"""
        return self.width_m * 0.5 + config.PROJECTILE_HIT_RADIUS


# 敌人类型（来自 data/enemies.json 的 base_health/base_speed/base_reward/body）
# 基础血量已 ÷2(原值 50/30/150 → 25/15/75): 修复"打不死敌人"的数值失衡。
# 原值下基础塔 10 DPS 打不动 50 HP 敌人,÷2 后 2 塔 ~50% 击杀率,难度均衡。
ENEMY_TYPES = {}
for _name, _d in gamedata.ENEMIES_RAW.items():
    ENEMY_TYPES[_name] = EnemyType(
        _name,
        base_health=_d["base_health"],
        base_speed=_d["base_speed"],
        base_reward=_d["base_reward"],
        body=gamedata.ENEMY_BODIES.get(_name),
    )


class EnemyGrid:
    __slots__ = ("cell_size", "inv", "cells")

    def __init__(self, enemies, cell_size=4.0):
        self.cell_size = cell_size
        inv = self.inv = 1.0 / cell_size
        cells = {}
        get = cells.get
        floor = math.floor
        for i, enemy in enumerate(enemies):
            if not enemy.active:
                continue
            p = enemy.position
            key = (int(floor(p[0] * inv)), int(floor(p[2] * inv)))
            bucket = get(key)
            if bucket is None:
                cells[key] = [i]
            else:
                bucket.append(i)
        self.cells = cells

    def query(self, x, z, radius):
        """返回覆盖 (x±radius, z±radius) 的敌人索引列表。

        单格命中时直接返回内部桶（不拷贝）：调用方只允许遍历，不许修改
        （现有调用方 Tower._find_target / Projectile.update / game 分离循环
        均只读；splash 路径经 sorted() 已复制）。
        """
        inv = self.inv
        x0 = int(math.floor((x - radius) * inv))
        x1 = int(math.floor((x + radius) * inv))
        z0 = int(math.floor((z - radius) * inv))
        z1 = int(math.floor((z + radius) * inv))
        cells = self.cells
        if x0 == x1 and z0 == z1:
            # 单格快路径：跳过列表分配与 extend（分离/索敌/命中查询的常见情形）
            bucket = cells.get((x0, z0))
            return bucket if bucket is not None else []
        result = []
        for cx in range(x0, x1 + 1):
            for cz in range(z0, z1 + 1):
                bucket = cells.get((cx, cz))
                if bucket:
                    result.extend(bucket)
        return result


# ─── 抛射体平地可达上限（per-source 弹速） ───────────────────
# history#R4(物理尺度)：弹速改为 per-source（towers.json / weapons 各带
# projectile_speed，弓 60 / 金属塔 90 …），"弹丸物理可达"上限随弹速变化，
# 不再是单一全局常量。按 Projectile 同款物理（重力 + 每秒保留率空气阻力
# + 发射向上补偿）对发射仰角寻优仿真，取弹道穿过"敌人身体带"的最远水平
# 距离。7.6.2：无限模块级 dict 改 lru_cache(maxsize=64)（任意 mod/测试速度
# 也不会无限增长）；缓存键含 drag/gravity/lifetime，monkeypatch config 不会
# 命中旧值。行为逐位不变（纯函数同输入同输出）。


def _ballistic_aim_hit_sim(speed, d, drag, gravity, lifetime):
    """按 Tower._fire 同款弹道补偿瞄准平地敌人身体中心 (d, 1.85)，仿真是否命中。

    命中判定：到达水平距离 d 时弹高落在 [0.7, 3.0]（脚 −余量 ~ tank 头
    +余量）；此前触地（y<1，地面块顶面）或超寿命判未命中。
    drag/gravity/lifetime 由调用方传入（config 值），使缓存键可含物理参数。
    """
    aim_y = 1.85  # 平地敌人脚 1.0 + 身高均值 0.85（regular 1.7/2 的中值）
    dist3 = (d * d + (aim_y - 2.0) ** 2) ** 0.5
    t = dist3 / speed
    vy = (aim_y - 2.0) / t + 0.5 * abs(gravity) * t
    vx = d / dist3 * speed
    dt = 1.0 / 120.0
    keep = drag ** dt
    g = gravity
    x = 0.0
    y = 2.0
    tt = 0.0
    while tt < lifetime:
        vy += g * dt
        vx *= keep
        vy *= keep
        x += vx * dt
        y += vy * dt
        tt += dt
        if y < 1.0:
            return False
        if x >= d:
            return 0.7 <= y <= 3.0
    return False


@functools.lru_cache(maxsize=64)
def _reach_ceiling_cached(speed, drag, gravity, lifetime):
    """给定弹速与物理参数的最大有效命中距离（米，含 5% 安全余量）的纯函数。"""
    best = 0.0
    d = 1.0
    while d <= 400.0:
        if _ballistic_aim_hit_sim(speed, d, drag, gravity, lifetime):
            best = d
        d += 0.5
    return best * 0.95


# 数据里全部 10 个弹速的冷算结果（由 _reach_ceiling_cached 以当前
# config 物参数离线生成；值逐位相同，避免进程内首次开火时对每个弹速
# 跑 799 次弹道仿真——实测 3 个弹速 ~200ms 单帧卡顿）。
# 配置物参数变化时自动回退到运行时仿真。
_REACH_CEILING_TABLE_CFG = (0.94, -9.8, 4.0)
_REACH_CEILING_TABLE = {
    25.0: 35.625,
    30.0: 42.75,
    35.0: 50.349999999999994,
    40.0: 57.474999999999994,
    45.0: 65.075,
    50.0: 72.675,
    60.0: 85.5,
    65.0: 93.57499999999999,
    70.0: 101.175,
    90.0: 130.15,
}


def projectile_reach_ceiling(speed):
    """弹速 speed(m/s) 的平地最大有效命中距离（米，已含 5% 安全余量）。

    R4：瞄准改为弹道补偿（_fire 同款），对逐候选距离仿真
    _ballistic_aim_hit_sim 取最大命中距离（缓存键含物理参数）。
    Tower._find_target 用它过滤"射程内但弹丸必然够不着"的目标
    （防持续空射，R9-T2 语义的 per-speed 版本）。
    """
    if not speed or speed <= 0:
        speed = config.PROJECTILE_SPEED
    speed = float(speed)
    cfg = (config.PROJECTILE_DRAG, config.PROJECTILE_GRAVITY,
           config.PROJECTILE_LIFETIME)
    if cfg == _REACH_CEILING_TABLE_CFG:
        cached = _REACH_CEILING_TABLE.get(speed)
        if cached is not None:
            return cached
    return _reach_ceiling_cached(speed, *cfg)


def projectile_reach_cache_info():
    """LRU 缓存状态（测试用）：{"currsize", "maxsize"}。"""
    i = _reach_ceiling_cached.cache_info()
    return {"currsize": i.currsize, "maxsize": i.maxsize}


def projectile_reach_cache_clear():
    """清空可达上限 LRU 缓存（测试/配置热更用）。"""
    _reach_ceiling_cached.cache_clear()


class Tower:
    """塔（含攻击塔与无攻击的防御塔/城墙）"""

    def __init__(self, tower_type, position, level=1, damage_mult=1.0):
        self.entity_id = 0          # 稳定实体 ID（7.3.5；EntityStore 分配）
        self.type_name = tower_type.type_name
        self.type_def = tower_type
        self.position = position  # (x, y, z)
        self.level = level
        self.damage_mult = damage_mult  # 科技加成(如 handcraft +10%)
        self._init_core_stats(tower_type, level, damage_mult)
        self._init_storage_and_processing(tower_type)
        self._init_mount_hp_recipe(tower_type, level)
        self._init_research_state(tower_type)
        self._init_power_state(tower_type)
        self._init_mining_state(tower_type)

    def body_rect(self):
        """塔体水平矩形 (中心x, 中心z, 半宽, 半深)。

        与渲染/放置预览同源（TowerType.body_dims）。击退占位/敌人站位用
        真实塔体而不是整格：1x1 攻击塔体宽仅 0.5m，按格拦截会过度扩大
        障碍范围。
        """
        if getattr(self, "is_mining", False):
            bw, _bh, bd, _by = self.type_def.body_dims(self.footprint)
        else:
            bw, _bh, bd, _by = self.type_def.body_dims()
        return (self.position[0], self.position[2],
                bw * 0.5, bd * 0.5)

    def _init_core_stats(self, tower_type, level, damage_mult):
        """初始化核心战斗属性（伤害/射程/冷却，按等级与科技加成缩放）。"""
        self.damage = tower_type.base_damage * (config.TOWER_DAMAGE_MULT ** (level - 1)) * damage_mult
        self.range = tower_type.base_range * (config.TOWER_RANGE_MULT ** (level - 1))
        self.cooldown = tower_type.base_cooldown * (config.TOWER_COOLDOWN_MULT ** (level - 1))
        self.cooldown_timer = 0.0
        self.target = None
        self.active = True
        # 防御塔标志与挂载槽位（从类型定义带入）
        self.no_attack = bool(getattr(tower_type, "no_attack", False))
        self.weapon_slots = int(getattr(tower_type, "weapon_slots", 0) or 0)

    def _init_storage_and_processing(self, tower_type):
        """初始化仓储/加工桶与在制任务状态（与 Inventory 同构，共享体积池）。"""
        # 仓储（storage_capacity>0 的仓储塔才有）：容量 m³，材料按 kg 连续记
        self.storage_capacity = float(getattr(tower_type, "storage_capacity", 0) or 0)
        self.storage = {"materials": {}, "weapons": {}, "tools": set()}
        # 加工（processing_capacity>0 的加工塔才有）：容量 m³，桶结构与仓储同构
        self.processing_capacity = float(getattr(tower_type, "processing_capacity", 0) or 0)
        self.processing = {"materials": {}, "weapons": {}, "tools": set()}
        # 在制加工任务：{配方key: 已计时间}；输入在开工时已消耗，完工才产出
        self.process_jobs = {}
        # 在制任务的开工快照：{配方key: {"yield": n, "duration": t}}
        # 中途取走/换选工具不影响在制批次，故产量/耗时在开工时冻结。
        self.process_meta = {}
        # 手动线当前选中的配方（仅无 requires_tool 的配方；None = 停机）
        self.manual_recipe = None

    def _init_mount_hp_recipe(self, tower_type, level):
        """初始化挂载武器、塔体生命值、来源与材料配方。"""
        # 挂载武器列表：[{"wdef": WeaponDef, "damage_mult": float, "timer": float}]
        # 每把武器独立索敌/开火，攻击效果叠加。
        self.weapon_mounts = []
        # 塔体生命值（敌人近战拆塔的目标；每级强化 +30%）
        self.max_hp = gamedata.TOWER_HP.get(tower_type.type_name, 100) \
            * (1.3 ** (level - 1))
        self.hp = self.max_hp
        # 来源：("classic", type_name) 或 ("weapon", weapon_name)
        self.source = ("classic", tower_type.type_name)
        # display_color 缓存：(source, color)；source 变化时自动失效
        self._display_color_cache = None
        # 材料配方（数据保留；v13.1 起拆除只返金币，不返材料）
        self.material_recipe = dict(CLASSIC_TOWER_MATERIALS.get(tower_type.type_name, {}))

    def _init_research_state(self, tower_type):
        """初始化研究塔学识属性与塔研究槽（is_research 才有意义）。

        7.3.5：在研态/队列状态迁入 sim.state.research.ResearchLane
        （EntityStore.research_slots[tower_id] 持有；本字段为对象引用）。
        非研究塔 _research_slot=None，research_* 属性返回 None/0 默认值。
        """
        # 研究塔学识属性（等级制：基础 + 每级增量）
        self.research_attr = int(getattr(tower_type, "research_attr", 0) or 0)
        # ─── 研究塔槽（7.3.5） ─────────────────────────────
        # research_current: 当前正在研究的科技 id（None=空闲）
        # research_timer / research_total: 当前项剩余秒 / 总秒
        # research_queue: FIFO 待研究科技 id 列表（仅当塔空闲时启动队首）
        # research_blocked_reason: 队首无法启动的原因（None=可启动）；逐帧重试
        self._research_slot = ResearchLane() if self.research_attr > 0 else None
        # 传送带导出白名单：仓储塔手工勾选要输出到传送带的材料名（默认空 = 不导出）。
        # 加工塔不在此列（自动输出其 processed 产物）；研究塔默认不导出。
        self.belt_export = set()

    # ── 塔研究槽属性委托（7.3.5；v12 按 ID 序列化） ──────────────
    # ResearchService/tech-tree UI 按原名读写，经属性透明访问 slot。

    @property
    def research_current(self):
        s = self._research_slot
        return s.research_current if s is not None else None

    @research_current.setter
    def research_current(self, v):
        if self._research_slot is not None:
            self._research_slot.research_current = v

    @property
    def research_timer(self):
        s = self._research_slot
        return s.research_timer if s is not None else 0.0

    @research_timer.setter
    def research_timer(self, v):
        if self._research_slot is not None:
            self._research_slot.research_timer = v

    @property
    def research_total(self):
        s = self._research_slot
        return s.research_total if s is not None else 0.0

    @research_total.setter
    def research_total(self, v):
        if self._research_slot is not None:
            self._research_slot.research_total = v

    @property
    def research_queue(self):
        s = self._research_slot
        return s.research_queue if s is not None else []

    @research_queue.setter
    def research_queue(self, v):
        if self._research_slot is not None:
            if isinstance(v, list):
                self._research_slot.research_queue = v
            else:
                self._research_slot.research_queue = list(v)

    @property
    def research_blocked_reason(self):
        s = self._research_slot
        return s.research_blocked_reason if s is not None else None

    @research_blocked_reason.setter
    def research_blocked_reason(self, v):
        if self._research_slot is not None:
            self._research_slot.research_blocked_reason = v

    def _init_power_state(self, tower_type):
        """初始化电力塔字段（电站/电池；0/None 表示非电力塔）。"""
        # ─── 电力塔字段（电站/电池） ──────────────────────────
        self.power_kind = getattr(tower_type, "power_kind", None)
        self.power_class = getattr(tower_type, "power_class", None)
        self.rated_kw = float(getattr(tower_type, "rated_kw", 0.0) or 0.0)
        self.output_voltage_v = float(getattr(tower_type, "output_voltage_v", 0.0) or 0.0)
        self.fuel_types = list(getattr(tower_type, "fuel_types", None) or []) or None
        self.efficiency = float(getattr(tower_type, "efficiency", 1.0) or 1.0)
        self.condition_kind = getattr(tower_type, "condition_kind", None)
        self.cell_voltage_v = float(getattr(tower_type, "cell_voltage_v", 0.0) or 0.0)
        self.cell_energy_j = float(getattr(tower_type, "cell_energy_j", 0.0) or 0.0)
        self.cell_max_current_a = float(getattr(tower_type, "cell_max_current_a", 0.0) or 0.0)
        # 电站燃料桶（燃电站用；经传送带/背包存入）
        self.power_fuel = {}
        # 电池储能（焦）与组归属（本帧求解后回写）
        self.charge_j = 0.0
        self.group_id = None
        self.group_kind = None
        # 电网本帧状态（UI 显示）
        self.in_grid = False
        self.generation_w = 0.0
        self.charge_power_w = 0.0
        self.discharge_power_w = 0.0
        self.grid_message = None

        # Stage 2 公开端口：belts/power 按公开字段读写（告别鸭子类型下划线字段）
        # 传送带端口配额按长度 m 累积（BELT_PORT_RATE m/s）。
        self.belt_in_budget_m = 0.0
        self.belt_out_budget_m = 0.0
        self.belt_export_rot = 0
        self.fuel_need_acc = 0.0

    # ─── 开采（7.2.2c 已函数化；薄转发至 tower_mining 模块函数）──
    def _column_stop_reason(self, *a, **kw):
        from sim.entities.behaviors.tower_mining import _column_stop_reason
        return _column_stop_reason(self, *a, **kw)
    def _update_mining(self, *a, **kw):
        from sim.entities.behaviors.tower_mining import _update_mining
        return _update_mining(self, *a, **kw)
    def _mine_column(self, *a, **kw):
        from sim.entities.behaviors.tower_mining import _mine_column
        return _mine_column(self, *a, **kw)
    def _mine_block(self, *a, **kw):
        from sim.entities.behaviors.tower_mining import _mine_block
        return _mine_block(self, *a, **kw)
    def shaft_cells(self, *a, **kw):
        from sim.entities.behaviors.tower_mining import shaft_cells
        return shaft_cells(self, *a, **kw)
    def mining_tool_stats(self, *a, **kw):
        from sim.entities.behaviors.tower_mining import mining_tool_stats
        return mining_tool_stats(self, *a, **kw)
    def mine_duration(self, *a, **kw):
        from sim.entities.behaviors.tower_mining import mine_duration
        return mine_duration(self, *a, **kw)
    def _init_mining_state(self, *a, **kw):
        from sim.entities.behaviors.tower_mining import _init_mining_state
        return _init_mining_state(self, *a, **kw)

    @property
    def is_research(self):
        """是否为研究塔（research_attr > 0）。"""
        return self.research_attr > 0

    @property
    def is_power(self):
        """是否为电力塔（电站或电池）。"""
        return self.power_kind in ("station", "battery")

    @property
    def is_mining(self):
        """是否为开采塔（mining_cfg 非空）。"""
        return bool(getattr(self.type_def, "mining_cfg", None))

    _LID_OFFSETS = {"_mining_lid_color": (35, 35, 35),
                    "_storage_lid_color": (35, 35, 35),
                    "_research_gem_color": (70, 60, 65),
                    "_battlement_color": (30, 30, 30)}

    def display_palette(self, base_color):
        """渲染配色派生（3.3：渲染侧只读，不再反写塔的 _lid_color 私有缓存）。

        顶盖色只依赖塔本色 base_color（type_def 色调/等级色）；返回
        {属性名: (r,g,b,a)}，2D/3D 共用。原 _tower_lid_color 的按塔缓存
        语义被本派生取代（派生本身廉价，帧内调用次数少）。
        """
        out = {}
        for attr, off in self._LID_OFFSETS.items():
            out[attr] = (min(255, base_color[0] + off[0]),
                         min(255, base_color[1] + off[1]),
                         min(255, base_color[2] + off[2]), 255)
        return out

    def research_attribute(self) -> int:
        """研究塔当前学识属性值（基础 + (等级-1) × 每级增量）。"""
        return self.research_attr + (self.level - 1) * config.RESEARCH_ATTR_PER_LEVEL

    def lane_dict(self):
        """研究通道快照（供科技树面板渲染/ETA 汇总）。

        7.5.2a：增加只读 tower_id（稳定 entity_id），供 UI 取消命令
        （CancelResearch）携带稳定通道标识、不再传对象。
        """
        return {
            "tower": self,
            "tower_id": int(self.entity_id or 0),
            "current": self.research_current,
            "timer": float(self.research_timer),
            "total": float(self.research_total),
            "queue": list(self.research_queue),
            "blocked": self.research_blocked_reason,
        }

    # ─── 开采塔（竖井） ─────────────────────────────────────

    @property
    def footprint_w(self) -> int:
        return int(self.footprint[0])

    @property
    def footprint_h(self) -> int:
        return int(self.footprint[1])

    def footprint_cells(self):
        """足迹全部格 (x, z)，锚点=position 所在格居中。"""
        ax = math.floor(self.position[0])
        az = math.floor(self.position[2])
        m, n = self.footprint_w, self.footprint_h
        return [(ax + dx, az + dz)
                for dx in range(-(m // 2), m - (m // 2))
                for dz in range(-(n // 2), n - (n // 2))]








    @staticmethod
    def from_weapon(weapon_def, position, damage_mult=1.0):
        """从武器定义创建塔"""
        tower_type = _weapon_to_tower_type(weapon_def)
        tower = Tower(tower_type, position, damage_mult=damage_mult)
        tower.source = ("weapon", weapon_def.name)
        tower.material_recipe = dict(weapon_def.recipe)
        return tower

    def mount_weapon(self, weapon_def, damage_mult=1.0):
        """挂载武器到防御塔的槽位。槽位已满或无槽位时返回 False。"""
        if not self.weapon_slots or len(self.weapon_mounts) >= self.weapon_slots:
            return False
        self.weapon_mounts.append({
            "wdef": weapon_def,
            "damage_mult": damage_mult,
            "timer": 0.0,
        })
        return True

    def unmount_weapon(self, index=-1):
        """从指定槽位取下武器，返回其 WeaponDef（供返还背包）。

        index=-1 取最后挂载的那把（LIFO，即玩家最近一次装上去的）。
        无挂载或下标越界返回 None。取下的武器不带走 damage_mult——
        重新挂载时会按当时的 tech_damage_mult 重新结算。
        """
        if not self.weapon_mounts:
            return None
        i = index if index >= 0 else len(self.weapon_mounts) + index
        if not (0 <= i < len(self.weapon_mounts)):
            return None
        return self.weapon_mounts.pop(i)["wdef"]

    def unmount_all(self):
        """取下全部挂载武器，按原顺序返回 WeaponDef 列表。"""
        out = [m["wdef"] for m in self.weapon_mounts]
        self.weapon_mounts.clear()
        return out

    # ─── 仓储（仓储塔） ──────────────────────────────────────
    # 体积桶操作已抽为模块级 _bucket_* 共享辅助（与加工塔 processing 共用）。

    # ─── 仓储/加工（history#T2：逻辑迁至 entities/behaviors/tower_processing.py）──
    # ─── 加工/仓储（7.2.2c 已函数化；薄转发至 tower_processing 模块函数）──
    def _proc(self, name):
        from sim.entities.behaviors import tower_processing as _tp
        return getattr(_tp, name)(self)

    def storage_used(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.storage_used(self, *a, **kw)
    def storage_free(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.storage_free(self, *a, **kw)
    def can_store(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.can_store(self, *a, **kw)
    def deposit(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.deposit(self, *a, **kw)
    def withdraw(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.withdraw(self, *a, **kw)
    def processing_used(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.processing_used(self, *a, **kw)
    def processing_free(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.processing_free(self, *a, **kw)
    def processing_can_store(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.processing_can_store(self, *a, **kw)
    def processing_deposit(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.processing_deposit(self, *a, **kw)
    def processing_withdraw(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.processing_withdraw(self, *a, **kw)
    def process_yield(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.process_yield(self, *a, **kw)
    def process_yield_kg(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.process_yield_kg(self, *a, **kw)
    def process_input_kg(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.process_input_kg(self, *a, **kw)
    def process_duration(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.process_duration(self, *a, **kw)
    def _processing_reserved(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp._processing_reserved(self, *a, **kw)
    def can_start_process(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.can_start_process(self, *a, **kw)
    def process_block_reason(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.process_block_reason(self, *a, **kw)
    def _start_process(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp._start_process(self, *a, **kw)
    def _update_processing(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp._update_processing(self, *a, **kw)
    def cancel_all_process_jobs(self, *a, **kw):
        from sim.entities.behaviors import tower_processing as _tp
        return _tp.cancel_all_process_jobs(self, *a, **kw)


    def _storage_kind(self, name: str) -> str:
        """按物品名归桶：weapon → weapons，tool → tools，其余为材料。"""
        return _bucket_kind(name)




    # ─── 加工（加工塔） ──────────────────────────────────────






    # ─── 加工查询（窗口 UI 与加工 tick 共用） ─────────────────









    def update(self, dt, enemies, enemy_grid=None, universe=None):
        """更新塔逻辑，返回新创建的抛射体列表（可为空列表）。

        防御塔(no_attack)自身不攻击；其攻击完全来自挂载武器，
        每把武器独立冷却、独立索敌，同帧可各发一弹（攻击效果叠加）。
        universe 供开采塔竖井采掘（传 None 则不采掘）。
        """
        if not self.active:
            return []
        fired = []

        if self.no_attack:
            # 加工塔：随时间加工（与挂载武器互不干扰）
            if self.processing_capacity:
                self._update_processing(dt)
            # 开采塔：竖井采掘（需 universe）
            if self.is_mining and universe is not None:
                self._update_mining(dt, universe)
            # 无攻击防御塔：不索敌不开火，仅依赖挂载武器
            if not self.weapon_mounts:
                return []
            for mount in self.weapon_mounts:
                mount["timer"] -= dt
                if mount["timer"] > 0:
                    continue
                wdef = mount["wdef"]
                target = tower_combat._find_target(self, 
                    enemies, enemy_grid, wdef.range, universe=universe,
                    reach_ceiling=projectile_reach_ceiling(
                        wdef.projectile_speed or config.PROJECTILE_SPEED))
                if target:
                    proj = tower_combat._fire(self, target, wdef.range,
                                      wdef.damage * mount["damage_mult"],
                                      special=wdef.special,
                                      cooldown=wdef.cooldown,
                                      speed=wdef.projectile_speed,
                                      knockback=wdef.knockback)
                    if proj:
                        fired.append(proj)
                    mount["timer"] = wdef.cooldown
            return fired

        # 攻击塔：原有索敌/开火逻辑（弹速/击退来自塔类型定义）
        self.cooldown_timer -= dt
        if self.cooldown_timer <= 0:
            self.target = tower_combat._find_target(self, 
                enemies, enemy_grid, self.range, universe=universe,
                reach_ceiling=projectile_reach_ceiling(
                    self.type_def.projectile_speed or config.PROJECTILE_SPEED))
            if self.target:
                proj = tower_combat._fire(self, self.target, self.range, self.damage,
                                  special=self._classic_special(),
                                  cooldown=self.cooldown,
                                  speed=self.type_def.projectile_speed,
                                  knockback=self.type_def.knockback)
                if proj:
                    fired.append(proj)
                self.cooldown_timer = self.cooldown
        return fired

    def _classic_special(self):
        """经典攻击塔的定位属性集合（供 _fire 统一注入抛射体）。"""
        return {
            "slow_factor": self.type_def.slow_factor,
            "slow_duration": self.type_def.slow_duration,
            "splash_radius": self.type_def.splash_radius,
            "splash_falloff": self.type_def.splash_falloff,
            "bonus_vs": self.type_def.bonus_vs,
            "bonus_mult": self.type_def.bonus_mult,
        }

    def _elevation_drop(self, target):
        """塔对目标的"高打低"高度差（格）。

        drop = 塔.y − 目标.y，> 0 表示塔比目标高（高地优势）。
        塔与敌人的 y 均为"脚下地面 + 1"，差值即相对地形高度差。
        返回值已按 TOWER_ELEV_MAX_DROP 封顶，且下坡为 0（上坡无惩罚）。
        """
        drop = self.position[1] - target.position[1]
        if drop <= 0:
            return 0.0
        return min(config.TOWER_ELEV_MAX_DROP, drop)

    def _effective_range(self, target, rng):
        """有效射程：基础射程 + 每下落 1 格的加成（高打低）。"""
        return rng + config.TOWER_ELEV_RANGE_PER_BLOCK * self._elevation_drop(target)

    # 7.2.2c：索敌/开火已函数化（tower_combat 模块函数），Tower 不再保留
    # `_find_target`/`_fire` wrapper；update 内部直调 tower_combat._xxx(t, ...)。

    def _barrel_y(self):
        """炮口/弹丸起始高度（防御塔更高，与其塔身高度一致）"""
        return self.position[1] + (1.6 if self.no_attack else 1.0)


    def take_damage(self, amount):
        """受到伤害。返回是否被摧毁。"""
        self.hp -= amount
        if self.hp <= 0:
            self.hp = 0
            self.active = False
            return True
        return False

    def upgrade(self):
        """升级塔"""
        if self.level < config.MAX_TOWER_LEVEL:
            self.level += 1
            self.damage = self.type_def.base_damage * (config.TOWER_DAMAGE_MULT ** (self.level - 1)) * self.damage_mult
            self.range = self.type_def.base_range * (config.TOWER_RANGE_MULT ** (self.level - 1))
            self.cooldown = self.type_def.base_cooldown * (config.TOWER_COOLDOWN_MULT ** (self.level - 1))
            self.max_hp = gamedata.TOWER_HP.get(self.type_name, 100) * (1.3 ** (self.level - 1))
            self.hp = self.max_hp

    @property
    def display_color(self):
        """获取塔的显示颜色（经典塔用 TOWER_COLORS，武器塔用 WeaponDef.color）

        始终返回 4 元组 (r, g, b, a)。raylib/cffi 的 Color 结构体有 4 个字段，
        若传入 3 元组，缺失的 alpha 字段会被 cffi 填成 0（完全透明），
        塔虽然画出来了却完全看不见。故此处统一补满 alpha=255。

        结果按 source 缓存（source/类型在建成后不变；每帧渲染热点访问）。
        """
        cached = self._display_color_cache
        if cached is not None and cached[0] == self.source:
            return cached[1]
        if self.source and self.source[0] == "weapon":
            from items import WEAPON_TYPES
            wdef = WEAPON_TYPES.get(self.source[1])
            if wdef:
                c = wdef.color
                c = c if len(c) == 4 else (*c, 255)
            else:
                c = gamedata.TOWER_COLORS.get(self.type_name, (128, 128, 128))
                c = c if len(c) == 4 else (*c, 255)
        else:
            c = gamedata.TOWER_COLORS.get(self.type_name, (128, 128, 128))
            c = c if len(c) == 4 else (*c, 255)
        self._display_color_cache = (self.source, c)
        return c

    @property
    def upgrade_cost(self):
        """升级费用"""
        return int(self.type_def.base_cost * (config.UPGRADE_COST_MULT ** (self.level - 1)))


def _weapon_to_tower_type(weapon_def) -> TowerType:
    """
    将 WeaponDef 映射为 TowerType，复用 Tower 的所有机制。
    """
    return TowerType(
        type_name=weapon_def.name,
        name_cn=weapon_def.label_cn,
        base_damage=weapon_def.damage,
        base_range=weapon_def.range,
        base_cooldown=weapon_def.cooldown,
        base_cost=weapon_def.install_fee,
        slow_factor=weapon_def.special.get("slow_factor", 1.0),
        slow_duration=weapon_def.special.get("slow_duration", 0.0),
        splash_radius=weapon_def.special.get("splash_radius", 0.0),
        splash_falloff=weapon_def.special.get("splash_falloff", 0.5),
        bonus_vs=weapon_def.special.get("bonus_vs", None),
        bonus_mult=weapon_def.special.get("bonus_mult", 1.0),
        no_attack=False,          # 武器塔恒可攻击
        weapon_slots=0,           # 武器塔不挂武器
    )


class Enemy:
    """敌人 — 支持多路径选择、地形感知、个性差异"""

    # 敌人性格参数：direct(偏好直线), terrain_aware(避开难走地形), aggressive(偏好开阔)
    # 来自 data/enemies.json 每类型的 personality 字段
    PERSONALITIES = gamedata.ENEMY_PERSONALITIES

    TERRAIN_SPEED_MULTS = gamedata.TERRAIN_SPEED_MULTS
    # 类型级环境响应（天气/群系覆盖/表面方块亲和）与近战攻击配置
    ENVIRONMENTS = gamedata.ENEMY_ENVIRONMENTS
    ATTACKS = gamedata.ENEMY_ATTACKS

    def __init__(self, enemy_type, position, path, all_paths=None, path_index=0, rng=None):
        self.entity_id = 0          # 稳定实体 ID（7.3.5；EntityStore 分配）
        self.type_name = enemy_type.type_name
        self.type_def = enemy_type
        self.position = list(position)  # [x, y, z]
        self.vy = 0.0                   # 垂直速度（格/秒，负值向下；重力下落用）
        self.path = path                # 实际使用的路径
        self.all_paths = all_paths or [path]  # 所有备选路径
        self._init_path_points()
        self.path_index = path_index
        # history#BUG-105：_request_repath 无解清空路径（path_points=()）时置真，
        # 表示"原地等待"而非"已抵达大本营"，避免到达判定误判为 reached_base。
        self.waiting_for_path = False
        self.health = enemy_type.base_health
        self.max_health = enemy_type.base_health
        self.speed = enemy_type.base_speed
        self.reward = enemy_type.base_reward
        self.active = True
        self.slow_timer = 0.0
        self.slow_factor = 1.0
        # history#C1：并存减速效果的附加槽（每个各自独立计时）。主槽
        # slow_factor/slow_timer 始终等于"当前最强(最小 factor)效果"，便于
        # 存档/移动读取；非序列化（读档后仅保留最强效果，见 apply_slow）。
        self._slow_extra = []
        self._init_body(enemy_type)
        self._init_personality()
        self._init_rng_params(rng)
        self._init_pathing_state(rng)
        self._init_behavior_state(rng)

    def _init_path_points(self):
        """从 path 提取路点元组（无路径时置空元组）。"""
        if self.path is None:
            self.path_points = ()
        elif hasattr(self.path, "points"):
            self.path_points = self.path.points
        else:
            self.path_points = tuple(self.path)

    def _init_body(self, enemy_type):
        """初始化形体物理尺度与死亡/硬直/滞空状态。"""
        # 形体（物理尺度，来自 data/enemies.json body 段 → EnemyType）
        self.mass_kg = enemy_type.mass_kg
        self.height_m = enemy_type.height_m
        self.width_m = enemy_type.width_m
        self.fall_damage_mult = enemy_type.fall_damage_mult
        # 死亡原因：None=普通死亡（击杀结算已由弹道/游戏侧处理）；
        # "fall"/"crush"=环境致死（坠落/击退挤压），由 Game 清理循环补结算。
        self.death_cause = None
        # 被击退后的硬直剩余时间（秒）：期间停走停攻，保持 Y 锚定。
        self.stagger_timer = 0.0
        # 滞空下落的峰值 y（None=未在滞空）：_sync_y 落地时按峰值-地面算摔伤。
        self._fall_peak_y = None

    def _init_personality(self):
        """初始化性格/环境/攻击配置及其派生缓存与查找表。"""
        # 个性参数
        self.personality = self.PERSONALITIES.get(self.type_name, self.PERSONALITIES["regular"])
        self.env = self.ENVIRONMENTS.get(self.type_name, {})
        self.attack_cfg = self.ATTACKS.get(self.type_name, {})
        # 性格派生参数缓存：(personality 字典引用, climb_pass, dig_power)。
        # 按引用同一性判失效：读档整体替换 personality 字典后自动重算。
        self._pers_cache = None
        # 下落上限缓存：(personality 字典引用, fall_limit)。与 _pers_cache
        # 同款按引用判失效；单独缓存避免改动既有三元组读取点。
        self._fall_cache = None
        # env 派生查找表（env 仅在此处赋值一次，之后只读）
        self._env_terrain = self.env.get("terrain_speed") or {}
        self._env_affinity = self.env.get("surface_affinity") or {}
        self._env_weather = self.env.get("weather_speed") or {}
        # 环境速度乘数按格缓存：(cell_x, cell_z, 是否有地表覆盖层) →
        # (terrain, surface)。群系/地表方块/浅水判定都是纯地形函数，
        # 覆盖层是否存在的布尔量覆盖了挖掘带来的唯一变化；天气倍率仍每帧
        # 现算（强度连续变化）。结果与逐帧重算逐位一致。
        self._env_bundle_cache = None

    def _init_rng_params(self, rng):
        """初始化个人化随机参数（摆动/相位/路径噪声）。"""
        # 个人化路径参数（每个敌人略有不同）
        rng = rng or _FALLBACK_RNG
        self.rng = rng  # 保存注入的随机源，运行期决策复用以保证种子可复现
        self.wobble_amp = rng.uniform(0.5, 2.0) * self.personality["wobble"]
        self.wobble_freq = rng.uniform(0.3, 1.0)
        self.wobble_phase = rng.uniform(0, math.tau)
        self.time = rng.uniform(0, 10)  # 错开初始相位
        self.path_noise = rng.uniform(-0.3, 0.3)  # 整体法线偏移（限幅后仍 ≤0.45 路径半宽）

    def _init_pathing_state(self, rng):
        """初始化寻路状态与停滞看门狗（瞬态，不落存档）。"""
        rng = rng or _FALLBACK_RNG
        # 寻路状态：变体号 / 分配路径时的 world_version / 过期复查计时
        self.path_variant = 0
        self.path_version = -1
        self.repath_timer = rng.uniform(0, config.PATH_REPATH_CHECK_INTERVAL)
        # history#D2/history#D3 停滞看门狗（瞬态，不落存档）：净位移 + 挖掘进度双判。
        # 窗口 PATH_WAIT_STUCK_SECONDS 内两者都无推进 → 强制重规划（局部
        # 优先）；同版本重试 PATH_WAIT_MAX_ATTEMPTS 次仍无进展 → 清空路径
        # 原地待援（blocked），地形版本变化后自动恢复。
        self._stall_pos = None      # 窗口锚点（世界坐标 xz）
        self._stall_t = 0.0         # 窗口起点（自身时钟秒）
        self._stall_dig = (0.0, 0)  # 窗口起点挖掘进度签名
        self._stall_tries = 0       # 同版本内重试次数
        self._stall_version = -1    # 重试配额所属 world_version
        self._force_local = False   # 下次重规划局部优先（打破采纳同一变体空转）
        self.blocked = False        # 重试耗尽仍无进展（供 Game 汇总/UI）
        self._blocked_t = 0.0       # blocked 进入时刻（周期重试用）
        self._depen_cells = None    # 去穿透本帧推离的墙格 [(cx,cz)]（贴墙触发挖掘用）
        # 攻击塔 / 挖掘子状态
        self.attack_target = None
        self.attack_timer = 0.0
        self.dig_target = None      # (x, z) 目标柱
        self.dig_progress = 0.0
        self._dug_count = 0         # 本次挖掘会话实际削格数（会话结束统一 bump 版本）
        self._dig_marked_passage = False  # 会话是否改低了目标列通行高度（同样要 bump）
        self.dig_y = None           # 掘进会话当前削的高度（base+1 或 base+2）
        self.dig_base_y = None      # 会话基准面：敌人起始所在格的地表高度
        self.dig_passed = False     # 会话是否已打通（只挖 Front/Above 两块后置真）

    def _init_behavior_state(self, rng):
        """初始化行为状态机（wave/scout_*/attack_tower/dig）与侦察兵配置。"""
        rng = rng or _FALLBACK_RNG
        # 行为状态机：wave / scout_wander / scout_return / attack_tower / dig
        self.behavior = "wave"
        self.home_spawner_id = -1
        self.has_message = False
        self.scout_returned_with_message = False
        self.wander_heading = rng.uniform(0, math.tau)
        self.wander_turn_timer = 0.0
        self.wander_lifetime = 0.0
        self.return_path = ()
        self.return_path_index = 0
        # 侦察兵配置（as_scout 时按刷怪点种类注入；无配置用标准种类兜底）
        self.scout_cfg = None

    @staticmethod
    def as_scout(enemy_type, position, home_spawner_id, rng,
                 noise_dir=None, scout_cfg=None):
        """创建侦察怪（scout_wander 行为）—— 由休眠刷怪点触发派出。

        noise_dir: (dx, dz) 噪音方向（朝最大噪音源），若有则初始 heading 偏向它。
        scout_cfg: 刷怪点种类的侦察兵属性（data/spawners.json），None 用标准种类。
        """
        cfg = scout_cfg or gamedata.STANDARD_SCOUT
        scout = Enemy(enemy_type, position, path=None, rng=rng)
        scout.scout_cfg = cfg
        scout.behavior = "scout_wander"
        scout.home_spawner_id = home_spawner_id
        jitter = cfg.get("noise_jitter", 0.5)
        if noise_dir and (noise_dir[0] or noise_dir[1]):
            # 初始方向偏向噪音源 + 随机扰动
            base_heading = math.atan2(noise_dir[1], noise_dir[0])
            scout.wander_heading = base_heading + rng.uniform(-jitter, jitter)
        else:
            scout.wander_heading = rng.uniform(0, math.tau)
        scout.wander_turn_timer = 0.0  # 立刻触发首次换向（含避水纠正）
        scout.wander_lifetime = cfg.get("wander_duration", 60.0)
        scout.speed = enemy_type.base_speed * cfg.get("wander_speed_mult", 0.8)
        return scout

    @property
    def hit_radius(self):
        """抛射体命中半径（米）：盒宽一半 + 弹体余量（委托类型定义）。"""
        return self.type_def.hit_radius

    # ─── 寻路（E2：7.2.2a 已函数化为 enemy_pathing 模块函数）──
    @staticmethod
    def pick_path(*a, **kw):
        # 历史语义：Enemy.pick_path(enemy_type, ...) 未绑定调用，self 实为
        # EnemyType；enemy_pathing.pick_path 按首参 enemy_type 工作。
        from sim.entities.behaviors.enemy_pathing import pick_path
        return pick_path(*a, **kw)
    # 7.2.2a：_request_repath 等 9 个 pathing wrapper 已删；调用方直调
    # enemy_pathing._xxx(e, ...)。

    def update(self, dt, universe, towers=None, base=None,
               towers_by_cell=None, pathfinder=None):
        """更新敌人移动 — 按行为分派：wave / attack_tower / dig / scout_*"""
        if not self.active:
            return

        self.time += dt

        # 更新减速效果（history#C1：各减速独立计时，生效因子取当前最强者）
        from sim.entities.behaviors.enemy_combat import _tick_slows  # 7.2.2b 直调
        _tick_slows(self, dt)

        # 被击退的硬直：暂停走位/攻击/挖掘（apply_knockback 已在命中瞬间
        # 打断 dig 会话并置 path_version=-1，这里只负责停摆时间）。
        # 保持 _sync_y 锚定——被击退腾空时继续物理下落（含坠落伤害判定）。
        if self.stagger_timer > 0:
            self.stagger_timer -= dt
            from sim.entities.behaviors.enemy_physics import _sync_y  # 7.2.1c 直调
            _sync_y(self, dt, universe)
            return None

        if self.behavior == "scout_wander":
            from sim.entities.behaviors.enemy_scout import _update_scout_wander
            return _update_scout_wander(self, dt, universe, towers or [], base)
        elif self.behavior == "scout_return":
            from sim.entities.behaviors.enemy_scout import _update_scout_return
            return _update_scout_return(self, dt, universe)
        elif self.behavior == "attack_tower":
            from sim.entities.behaviors.enemy_combat import _update_attack_tower
            return _update_attack_tower(self, dt, universe, pathfinder)
        elif self.behavior == "dig":
            from sim.entities.behaviors.enemy_dig import _update_dig
            return _update_dig(self, dt, universe, pathfinder)
        else:
            # 7.2.1b：wave 已函数化（enemy_wave 模块函数），不再经行为对象
            from sim.entities.behaviors.enemy_wave import _update_wave
            return _update_wave(self, dt, universe, towers_by_cell, pathfinder)

    def _fall_limit(self):
        """可下落高差上限（格）：来自 personality.fall_limit，按类型区分。

        与 climb_pass 对称：落差超过此值的下行边，寻路已禁行，运行时跨格
        检测兜底拒绝跨入（防旧路/漏判导致强坠）。缓存照 _pers_cache 模式。
        """
        pers = self.personality
        c = self._fall_cache
        if c is not None and c[0] is pers:
            return c[1]
        fl = max(1, int(math.floor(pers.get("fall_limit", 3))))
        self._fall_cache = (pers, fl)
        return fl

    def _dig_power(self):
        """挖掘能力（倍率）：personality.dig_power；旧档缺省回退 dig_speed×2
        （旧 dig_speed 语义为"块/秒"，基准 0.6 块/秒 ≈ 新倍率 1.2）。"""
        pers = self.personality
        return float(pers.get("dig_power",
                              float(pers.get("dig_speed", 0.0)) * 2.0))

    def _enemy_dig_seconds(self, universe, x, y, z):
        """敌人挖掉 (x,y,z) 方块的耗时（秒）＝hardness_s × 0.5 ÷ dig_power。

        方块无硬度数据（非自然块等）按 config.ENEMY_DIG_DEFAULT_HARDNESS 兜底；
        dig_power ≤ 0 返回 inf（不可挖）。"""
        power = self._dig_power()
        if power <= 0:
            return float("inf")
        blk = _block_def(universe.get_block(x, y, z))
        h = blk.hardness_s if blk.hardness_s > 0 else config.ENEMY_DIG_DEFAULT_HARDNESS
        return h * config.ENEMY_DIG_HARDNESS_MULT / power

    # 7.2.1c：physics 行为已函数化（enemy_physics 模块函数），Enemy 不再保留
    # _sync_y 等 9 个 wrapper；调用方直调 enemy_physics._xxx(e, ...)。








    def can_step_aside_to(self, universe, nx, nz, allow_deep_fall=False):
        """分离推挤是否允许把身体移到 (nx, nz)。

        只允许上坡高差不超过 climb_pass；正在挖掘的敌人完全不可被推挤
        （会话基准面/目标柱依赖其所在格）。旧实现只改 x/z，整排敌人会把
        前排挤进高墙格，随后 _sync_y 把身体抬到墙顶（“瞬移到墙顶”）。
        """
        if self.behavior == "dig":
            return False
        ox = math.floor(self.position[0])
        oz = math.floor(self.position[2])
        dxc = math.floor(nx)
        dzc = math.floor(nz)
        if ox == dxc and oz == dzc:
            return True
        pers = self.personality
        c = self._pers_cache
        if c is not None and c[0] is pers:
            climb_pass = c[1]
        else:
            climb_pass = max(1, int(math.floor(
                pers.get("climb_limit", 1.5))))
            self._pers_cache = (pers, climb_pass, self._dig_power())
        own = universe.surface_height_at(ox, oz)
        # 站在拱顶时列顶是洞底，用脚下实际高度作为当前面。
        stand = max(own, int(math.floor(self.position[1] - 1e-6)))
        dest = universe.surface_height_at(dxc, dzc)
        # BUG-#39：下降侧对称校验——与运行时跨格 fall_limit 硬限对齐，推挤
        # 不允许把身体推进"比当前格低超过 fall_limit"的下坡格（否则制造落差
        # > fall_limit 的触发几何，落入下坡死锁）。fall_limit 复用
        # self._fall_limit()（同款 personality 读法 + _fall_cache）。
        # 例外（history#R5）：击退传 allow_deep_fall=True 放行深落差——击退是外力
        # 冲量，落底后强制重算路（path_version=-1）且敌人会挖掘脱困，原
        # "下坡死锁"前提不成立；放行正是"击退推下城墙摔进壕沟"的组合玩法，
        # 深落差由坠落伤害（FALL_*）结算。爬升限与身体扫掠仍照常拒绝。
        fall_limit = self._fall_limit()
        if allow_deep_fall and stand - dest > fall_limit:
            return dest - stand <= climb_pass
        return (dest - stand <= climb_pass) and (stand - dest <= fall_limit)

    # ── 击退（动量守恒 + 落点合法性 + 打断寻路） ──────────────
    # 命中冲量 J(N·s) → Δv = J/mass → 瞬时位移 = Δv × KNOCKBACK_STAGGER_TIME。
    # 落点非法（爬/坠超限或身体挤进实心方块）按比例回退；完全卡死时追加
    # 挤压伤害。位移后强制打断寻路（path_version=-1 + repath_timer=0），
    # 否则敌人会沿旧路"原地反复鬼畜"。



    # ─── dig/combat（7.2.2b 已函数化；scout 待 7.2.2c）───────────
    # 公开 API：Projectile/溅射经 Enemy 调用（薄转发，非一行路由 wrapper）
    def apply_knockback(self, *a, **kw):
        from sim.entities.behaviors.enemy_combat import apply_knockback
        return apply_knockback(self, *a, **kw)

    def apply_slow(self, factor, duration):
        from sim.entities.behaviors.enemy_combat import apply_slow
        return apply_slow(self, factor, duration)

    # 7.2.2c：scout 行为已函数化（enemy_scout 模块函数），Enemy 不再保留
    # _update_scout_* 等 8 个 wrapper；调用方直调 enemy_scout._xxx(e, ...)。
    # 7.2.1b：wave 行为已函数化（enemy_wave 模块函数），Enemy 不再保留
    # 14 个 `_update_wave` 等 wrapper；调用方直调 enemy_wave._xxx(e, ...)。
    # （Enemy.update 的 wave 分支已在内部直调 _update_wave(self, ...)）














    # ─── 攻击塔 / 挖掘状态 ──────────────────────────────────



    def on_removed(self, universe):
        """敌人被移除时清理未结束的挖掘会话（削过格则统一推进版本）。"""
        if self.dig_target is not None or self._dug_count > 0:
            from sim.entities.behaviors.enemy_dig import _end_dig  # 7.2.2b 直调
            _end_dig(self, universe)
            self.behavior = "wave"  # 避免死亡单位被当成侦察兵处理
















    # ─── 类型化环境速度 ────────────────────────────────────









    # ─── 公开端口（存档/测试经公开属性读写瞬态字段，不碰下划线名） ──

    @property
    def dug_count(self):
        """已挖掘格计数。"""
        return self._dug_count

    @dug_count.setter
    def dug_count(self, v):
        self._dug_count = v

    @property
    def dig_marked_passage(self):
        """本轮是否实际削过 passage（地形变化统一 bump 依据）。"""
        return self._dig_marked_passage

    @dig_marked_passage.setter
    def dig_marked_passage(self, v):
        self._dig_marked_passage = v

    @property
    def fall_peak_y(self):
        """滞空期间峰值高度（坠落伤害结算用）。"""
        return self._fall_peak_y

    @fall_peak_y.setter
    def fall_peak_y(self, v):
        self._fall_peak_y = v




    def take_damage(self, amount, cause=None):
        """受到伤害。返回是否被击杀。

        cause: 死亡原因标记（None=普通击杀，弹道/游戏侧已结算；
        "fall"=坠落摔死、"crush"=击退挤压致死 —— 由 Game 清理循环经
        _award_kill 补结算金钱/分数/掉落，未标记的死亡不会重复结算）。
        """
        self.health -= amount
        if self.health <= 0:
            self.active = False
            if cause:
                self.death_cause = cause
            return True
        return False




class Projectile:
    """抛射体"""

    def __init__(self, position, velocity, damage, source=None,
                 splash_radius=0.0, splash_falloff=0.5,
                 slow_factor=1.0, slow_duration=0.0,
                 bonus_vs=None, bonus_mult=1.0, knockback=0.0):
        self.entity_id = 0          # 稳定实体 ID（7.3.5；EntityStore 分配）
        self.position = list(position)  # [x, y, z]
        self.velocity = list(velocity)  # [vx, vy, vz]
        self.damage = damage
        self.source = source
        self.active = True
        self.lifetime = config.PROJECTILE_LIFETIME
        # 定位效果（由 Tower._fire 从 TowerType 注入）
        self.splash_radius = splash_radius
        self.splash_falloff = splash_falloff
        self.slow_factor = slow_factor
        self.slow_duration = slow_duration
        self.bonus_vs = bonus_vs
        self.bonus_mult = bonus_mult
        # 命中冲量(N·s)：按敌人质量动量换算击退位移（0=无击退）
        self.knockback = float(knockback or 0.0)

    def _terrain_swept(self, prev_x, prev_y, prev_z, universe):
        """沿上一帧位置→当前位置的线段做 swept 碰撞检测。

        按 PROJECTILE_COLLISION_STEP 步长线性插值采样，命中任一实体方块
        即停止（active=False，返回 True）。终点必被采样（t=1），因此是原
        "只查终点格"逻辑的严格超集：平地薄墙不再能因单帧大步长被跳过。

        返回 True 表示已命中并停止（调用方直接 return None）。
        """
        step = config.PROJECTILE_COLLISION_STEP
        pos = self.position
        dx = pos[0] - prev_x
        dy = pos[1] - prev_y
        dz = pos[2] - prev_z
        seg = (dx * dx + dy * dy + dz * dz) ** 0.5
        if seg <= 0.0:
            n = 1
        else:
            n = min(128, max(1, int(seg / step) + 1))
        gbs = universe.get_block_safe
        floor = math.floor
        solid = is_solid
        for i in range(n):
            t = i / (n - 1) if n > 1 else 1.0
            x = prev_x + dx * t
            y = prev_y + dy * t
            z = prev_z + dz * t
            if solid(gbs(floor(x), floor(y), floor(z))):
                self.active = False
                return True
        return False

    def update(self, dt, universe, enemies, enemy_grid=None):
        """更新抛射体物理（倍速不变性：内部子步进）。

        游戏倍速（game.Game.time_scale，GAME_SPEEDS 最高 8x）把 sim_dt 整体
        缩放——叠加 main.py 的 1/30 帧时间下限，单步 dt 最大可达 0.267 秒；
        重力/空气阻力按欧拉法单步积分的离散误差随 dt 增大，高倍速下弹道
        整体下压变形：1x 时能命中的近距离弹在 8x 下也插进地里（子弹"打地"
        回归），且单步大位移会直接穿过敌身——命中判定此前只查帧末位置，
        高倍速下漏检。此处把 dt 拆成不超过 PROJECTILE_PHYSICS_MAX_STEP
        （1/60 秒）的子步逐段积分：弹道/地形碰撞/命中判定与 1x 完全一致，
        每子步位移被压到与 1x 同量级（如 PROJECTILE_SPEED=40 时约
        40·(1/60)≈0.67 格；弓/金属塔等更快弹速相应更长），叠加 swept 线段
        扫掠 + per-enemy 命中半径（见 _update_step：上一帧→当前位置水平线段
        到敌人立轴最近距离 ≤ width/2 + PROJECTILE_HIT_RADIUS）后，穿身漏检
        一并消除——判定不再依赖"每子步位移远小于命中半径"这一脆弱前提。
        1x@240fps 时 dt=1/240 小于上限 → 单步直通，行为逐位不变。

        返回值契约不变：命中敌人返回 {"hit": True, ...}；命中地形/寿命耗尽
        /未命中返回 None（active 相应置 False 或保持 True）。
        """
        if not self.active:
            return None
        if dt <= config.PROJECTILE_PHYSICS_MAX_STEP:
            return self._update_step(dt, universe, enemies, enemy_grid)
        n = max(1, int(math.ceil(dt / config.PROJECTILE_PHYSICS_MAX_STEP)))
        sub = dt / n
        for _ in range(n):
            result = self._update_step(sub, universe, enemies, enemy_grid)
            # 命中敌人在子步内即刻返回；地形命中/寿命耗尽由 active=False 表达
            if result is not None:
                return result
            if not self.active:
                return None
        return None

    def _update_step(self, dt, universe, enemies, enemy_grid=None):
        """单步物理：重力 → 空气阻力 → 位移 → 寿命 → 地形扫掠 → 敌人命中。

        dt 必须已由 update 拆分为不超过 PROJECTILE_PHYSICS_MAX_STEP 的子步
        （直接大 dt 调用即回到高倍速打地/穿身的老问题）。"""
        if not self.active:
            return None

        pos = self.position
        vel = self.velocity
        # 上一帧位置（用于 swept 碰撞：避免丢帧时一步跨过薄墙）
        prev_x = pos[0]
        prev_y = pos[1]
        prev_z = pos[2]

        # 应用重力
        vel[1] += config.PROJECTILE_GRAVITY * dt

        # 应用空气阻力（时间基：config.PROJECTILE_DRAG 为每秒保留率）
        d = config.PROJECTILE_DRAG ** dt
        vel[0] *= d
        vel[1] *= d
        vel[2] *= d

        # 更新位置
        pos[0] += vel[0] * dt
        pos[1] += vel[1] * dt
        pos[2] += vel[2] * dt

        # 生命周期
        self.lifetime -= dt
        if self.lifetime <= 0:
            self.active = False
            return None

        # 碰撞检测：地形（swept——沿上一帧→新位置的线段采样，命中即停）
        if self._terrain_swept(prev_x, prev_y, prev_z, universe):
            return None

        enemy = self._scan_hit_enemy(enemies, enemy_grid, prev_x, prev_z)
        if enemy is not None:
            return self._apply_hit(universe, enemies, enemy_grid, enemy)

        return None

    def _scan_hit_enemy(self, enemies, enemy_grid, prev_x, prev_z):
        """扫掠判定敌人命中：返回首个/最近命中的敌人（无则 None）。

        扫掠判定：高弹速（弓 60 / 金属塔 90 m/s）下单个子步位移可达 1~2m，
        逐帧点判定会从身体里"穿过去"。改为"上一帧→当前位置的水平线段到
        敌人立轴的最近距离 ≤ 敌人命中半径（width/2 + 余量）"，且弹的当前
        高度落在敌人身体高度带内。per-enemy 半径替代旧的全局 0.9。
        逐候选循环与 _seg_hit 闭包保持内联（热路径，不做进一步拆分）。
        """
        px, py, pz = self.position
        sdx = px - prev_x
        sdz = pz - prev_z
        seg_bb = sdx * sdx + sdz * sdz  # 线段水平长度平方
        margin = config.PROJECTILE_HIT_RADIUS
        # 网格查询半径：命中半径上限（tank 宽 0.9 → hr 0.75）+ 线段水平长度
        query_r = margin + 0.5 + (seg_bb ** 0.5)

        def _seg_hit(candidate):
            """水平线段-立轴扫掠 + 身体高度带判定。"""
            hr = candidate.hit_radius
            ex, ey, ez = candidate.position
            ax = ex - prev_x
            az = ez - prev_z
            if seg_bb <= 1e-12:
                dxz_sq = ax * ax + az * az
            else:
                t = (ax * sdx + az * sdz) / seg_bb
                if t < 0.0:
                    t = 0.0
                elif t > 1.0:
                    t = 1.0
                cx = ax - sdx * t
                cz = az - sdz * t
                dxz_sq = cx * cx + cz * cz
            if dxz_sq > hr * hr:
                return False
            # 身体高度带：弹的当前高度落在 [脚−余量, 头+余量] 内
            return (ey - margin) <= py <= (ey + candidate.height_m + margin)

        enemy = None
        if enemy_grid is None:
            for candidate in enemies:
                if not candidate.active:
                    continue
                if _seg_hit(candidate):
                    enemy = candidate
                    break
        else:
            best_idx = -1
            for idx in enemy_grid.query(px, pz, query_r):
                candidate = enemies[idx]
                if not candidate.active:
                    continue
                if _seg_hit(candidate) and (best_idx < 0 or idx < best_idx):
                    best_idx = idx
            if best_idx >= 0:
                enemy = enemies[best_idx]
        return enemy

    def _apply_hit(self, universe, enemies, enemy_grid, enemy):
        """命中应用整阶段：增伤 → 直击 → 减速 → 击退 → 溅射 → 结算结果。

        仅在命中时被调用（每子步至多一次）。返回命中结果字典，并置
        active=False（弹体消亡）。
        """
        px, py, pz = self.position[0], self.position[1], self.position[2]
        # 增伤判定（如 metal_tower 打坦克 2x）
        dmg = self.damage
        if self.bonus_vs and enemy.type_name == self.bonus_vs:
            dmg *= self.bonus_mult
        killed = enemy.take_damage(dmg)

        # 减速（sand_trap）
        if self.slow_duration > 0 and self.slow_factor < 1.0:
            enemy.apply_slow(self.slow_factor, self.slow_duration)

        # 击退（动量守恒）：冲量 ÷ 敌人质量 → 位移；射手比目标高一格
        # 以上 = 高地打低地，位移翻倍（重力势能加持）。被方块卡死时
        # 内部按比例追加挤压伤害，并强制打断寻路。死者不再推。
        if (self.knockback > 0 and universe is not None
                and enemy.active):
            shooter_y = (self.source.position[1]
                         if self.source is not None else None)
            enemy.apply_knockback(self.knockback,
                                  self.velocity[0], self.velocity[2],
                                  shooter_y, universe, dmg)

        # 溅射（water_cannon）：按距离线性衰减
        extra_kills = self._apply_splash(universe, enemies, enemy_grid, enemy,
                                         px, py, pz, dmg)

        self.active = False
        result = {"hit": True, "killed": killed, "enemy": enemy}
        if extra_kills:
            result["extra_kills"] = extra_kills
        return result

    def _apply_splash(self, universe, enemies, enemy_grid, enemy,
                      px, py, pz, dmg):
        """溅射整阶段：对爆心半径内其他敌人按距离线性衰减结算伤害/击退。

        返回被溅射击杀的敌人列表。仅在 splash_radius>0 时迭代候选。
        """
        extra_kills = []
        if self.splash_radius <= 0:
            return extra_kills
        sr = self.splash_radius
        sr_sq = sr * sr
        if enemy_grid is None:
            splash_candidates = range(len(enemies))
        else:
            splash_candidates = sorted(
                enemy_grid.query(px, pz, sr))
        shooter_y = (self.source.position[1]
                     if self.source is not None else None)
        for oi in splash_candidates:
            other = enemies[oi]
            if other is enemy or not other.active:
                continue
            odx = px - other.position[0]
            ody = py - other.position[1]
            odz = pz - other.position[2]
            od_sq = odx * odx + ody * ody + odz * odz
            if od_sq > sr_sq:
                continue
            dist = od_sq ** 0.5
            falloff = 1.0 - dist / sr if dist > 0 else 1.0
            odmg = dmg * self.splash_falloff * falloff
            if odmg <= 0:
                continue
            if other.take_damage(odmg):
                extra_kills.append(other)
            # 溅射击退：沿爆心→敌人方向推，冲量按衰减比例缩放
            elif (self.knockback > 0 and universe is not None
                  and other.active):
                other.apply_knockback(
                    self.knockback * self.splash_falloff * falloff,
                    other.position[0] - px,
                    other.position[2] - pz,
                    shooter_y, universe, odmg)
        return extra_kills


class Pickup:
    """地面掉落物 — 可被点击拾取"""

    def __init__(self, position, item_type, item_name, amount=1, rng=None):
        """
        position: (x, y, z)
        item_type: "material" 或 "weapon"
        item_name: 材料名或武器名
        amount: 材料为 kg；武器为件数
        rng: 可选的随机数生成器（种子可复现）
        """
        self.entity_id = 0          # 稳定实体 ID（7.3.5；EntityStore 分配）
        self.position = list(position)  # [x, y, z]
        self.item_type = item_type
        self.item_name = item_name
        self.amount = amount
        self.active = True
        rand = rng or _FALLBACK_RNG
        self.time = rand.uniform(0, 10)

    def update(self, dt):
        self.time += dt
        return self.active


class Base:
    """大本营 — 敌人攻击的目标"""

    def __init__(self, position, max_health=100):
        self.position = list(position)  # [x, y, z]
        self.max_health = max_health
        self.health = max_health
        self.active = True

    def take_damage(self, amount):
        """受到伤害"""
        self.health = max(0, self.health - amount)
        if self.health <= 0:
            self.active = False
            return True  # 已摧毁
        return False
