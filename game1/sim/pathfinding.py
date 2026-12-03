"""
pathfinding.py - 敌人寻路系统

表面网格 A*（8 邻接）+ 类型化代价画像 + 约束感知平滑 + 变体管理。

设计要点：
  - 代价单位 = 秒（走过这条边预计花费的时间），使"绕远 vs 拆塔 vs 挖方"
    天然可比：A* 最小化总时间。
  - 边代价 = 距离/移动速度倍率 + 爬升软代价 + 挖方时间 + 拆塔时间×(1-意愿)
    + 拥挤惩罚 + 变体分流惩罚。
  - 硬约束：上行超过爬坡上限且不可挖 → 禁行；海洋禁行；下行超过类型
    fall_limit → 禁行。这保证"高差足够大一定绕行"（下行硬禁与运行时
    _sync_y 重力下落 + fall_limit 跨格硬限对齐，BUG-102）。
  - 搜索限制在刷怪点→大本营直线的走廊内（半宽由类型绕远容忍推导）。
  - 平滑 = string-pulling（LOS 不跨越禁行边/塔/挖方格）+ 转角弦切圆角。
  - Pathfinder 按 (刷怪点×类型) 缓存多条变体；world_version 变化后惰性重算，
    每帧预算限流，避免卡帧。
"""

import heapq
import math
import random
import time

import numpy as np

import config
import gamedata
from sim.world.chunk import (natural_height_vec, base_center_height,
                             base_island_radius, temperature_spatial_vec,
                             snow_cover_vec, river_line_vec, tree_jitter_vec,
                             lake_mask_vec)
from sim.world.noise import fbm_levels_2d_vec
from sim.world.biomes import biome_mask_chain
from sim.world.paths import PathData
from log import get_logger

log = get_logger("pathfinding")

_SQRT2 = math.sqrt(2.0)

# ─── 走廊网格（走廊预计算，与敌人类型无关，可跨类型共享） ──────────


def _corridor_bbox(sx, sz, bx, bz, half_width):
    """走廊包围盒（半宽内扩 pad），返回 (x0, z0, x1, z1)。"""
    pad = half_width + 2
    x0 = int(math.floor(min(sx, bx) - pad))
    z0 = int(math.floor(min(sz, bz) - pad))
    x1 = int(math.ceil(max(sx, bx) + pad))
    z1 = int(math.ceil(max(sz, bz) + pad))
    return x0, z0, x1, z1


def _corridor_mask(X, Z, sx, sz, bx, bz, L, half_width):
    """走廊成员掩码：到起点→终点线段的垂直距离 ≤ half_width。"""
    if L < 1e-6:
        return np.ones(X.shape, dtype=bool)
    vx = bx - sx
    vz = bz - sz
    L2 = vx * vx + vz * vz
    t = ((X - sx) * vx + (Z - sz) * vz) / L2
    t = np.clip(t, 0.0, 1.0)
    px = sx + vx * t
    pz = sz + vz * t
    return (X - px) ** 2 + (Z - pz) ** 2 <= half_width ** 2


def _apply_surface_override(heights, grid, universe):
    """叠加玩家/敌人地形编辑覆盖层（挖低/垫高后的列顶是运行时权威高度）。"""
    for (x, z), y in universe.surface_override.items():
        i = grid.idx(x, z)
        if i >= 0:
            heights.flat[i] = y
    return heights


def _fill_hp_block(hp, universe, wx0, wz0, wpx, wpz, xa, za, step):
    """把 [xa, xa+step)×[za, za+step) 与 hp 网格相交部分填入自然高度。"""
    xb = xa + step
    zb = za + step
    cx0 = max(xa, wx0)
    cx1 = min(xb, wx0 + wpx)
    cz0 = max(za, wz0)
    cz1 = min(zb, wz0 + wpz)
    if cx1 <= cx0 or cz1 <= cz0:
        return
    xs = np.arange(cx0, cx1, dtype=np.float64)
    zs = np.arange(cz0, cz1, dtype=np.float64)
    Xb, Zb = np.meshgrid(xs, zs, indexing="ij")
    hp[cx0 - wx0:cx1 - wx0, cz0 - wz0:cz1 - wz0] = natural_height_vec(
        Xb, Zb, universe.seed)


def _natural_height_blocked(universe, Xp, Zp, corridor, x0, z0, S):
    """分块裁剪的自然高度场（history#PERF；_corridor_heights 内部用）。

    只算与走廊带相交的 128×128 世界坐标块及其 ±1 邻块，其余填 0——A*
    只读走廊带内格，带外格的下游输出（群系/方块/浅水）无效亦无害。
    ±1 邻块覆盖湖池洼盆 ±S 环采样区（STEP=128 ≥ 2S 恒成立），走廊带内
    每格的湖判定邻域高度齐全，逐位结果与全量计算一致。seed42 最远刷怪点
    全网格噪声 8.6s → ~1.5s。
    """
    STEP = 128
    wx0 = x0 - S
    wz0 = z0 - S
    wpx, wpz = Xp.shape[0], Xp.shape[1]
    rows, cols = np.nonzero(corridor)
    blocks = set()
    for r, c in zip(rows.tolist(), cols.tolist()):
        bx = (r + x0) // STEP
        bz = (c + z0) // STEP
        for ox in (-1, 0, 1):
            for oz in (-1, 0, 1):
                blocks.add((bx + ox, bz + oz))
    hp = np.zeros_like(Xp, dtype=np.float64)
    blk_x0 = wx0 // STEP
    blk_z0 = wz0 // STEP
    blk_x1 = (wx0 + wpx - 1) // STEP + 1
    blk_z1 = (wz0 + wpz - 1) // STEP + 1
    for bx, bz in blocks:
        if not (blk_x0 <= bx < blk_x1 and blk_z0 <= bz < blk_z1):
            continue
        _fill_hp_block(hp, universe, wx0, wz0, wpx, wpz,
                       bx * STEP, bz * STEP, STEP)
    return hp


def _corridor_heights(universe, X, Z, grid, corridor):
    """走廊地表高度（含大本营平整 + 地形编辑覆盖层）。

    返回 (heights, hn, in_base, hp, S)：
    - heights/hn/in_base：平整后整数/浮点高度与基地盘掩码（land/群系用，
      未填充网格）；
    - hp：±S 填充高度网格（湖池"洼盆"±sample 环采样用，跨界正确；
      S = lakes.sample）。

    history#PERF：A* 只读走廊带（corridor mask）内格，而斜线走廊只占矩形
    网格 ~10%（seed42 最远刷怪点 1289² 网格实查 16.7 万格）。自然高度按
    128×128 块分块、只算走廊带相交块（见 _natural_height_blocked），
    全网格噪声 8.6s → ~1.5s；带外格填 0 不被 A* 读取，结果逐位一致。
    """
    lc = config.NOISE_CFG.get("lakes") or {}
    S = int(lc.get("sample", 6))
    x0, z0 = grid.x0, grid.z0
    w, h = grid.w, grid.h
    xp = np.arange(x0 - S, x0 + w + S, dtype=np.float64)
    zp = np.arange(z0 - S, z0 + h + S, dtype=np.float64)
    Xp, Zp = np.meshgrid(xp, zp, indexing="ij")
    hp = _natural_height_blocked(universe, Xp, Zp, corridor, x0, z0, S)
    distp = np.hypot(Xp - universe.base_x, Zp - universe.base_z)
    # 半径用 base_island_radius：海洋种子基地岛放大后寻路与 chunk/worldgen
    # 同源（岛内判陆），不再把基地岛误判成海洋而拒行。
    in_base_pad = distp < base_island_radius(universe.base_x, universe.base_z,
                                             universe.seed)
    if in_base_pad.any():
        hp = np.where(in_base_pad, base_center_height(
            universe.base_x, universe.base_z, universe.seed), hp)
    hn = hp[S:S + w, S:S + h]
    in_base = in_base_pad[S:S + w, S:S + h]
    heights = np.floor(hn * universe.height).astype(np.int32)
    # 叠加玩家/敌人地形编辑覆盖层：挖低/垫高后的列顶是运行时权威高度，
    # A* 的爬坡/坠落/挖方决策与敌人逐帧 surface_height_at 保持一致。
    if universe.surface_override:
        _apply_surface_override(heights, grid, universe)
    return heights, hn, in_base, hp, S


def _base_no_dig_mask(grid, universe, shape):
    """大本营 5×5 禁挖区掩码（与 world.dig_forbidden_at 同框），供热循环查表。"""
    mask = np.zeros(shape, dtype=bool)
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            i = grid.idx(universe.base_x + dx, universe.base_z + dz)
            if i >= 0:
                mask.flat[i] = True
    return mask


def _base_dig_floor(X, Z, universe, shape):
    """大本营平台挖掘守卫下限（-1 = 该列无守卫），供热循环判定锁死台阶。"""
    plat = universe.base_platform_height()
    dig_floor = np.full(shape, -1, dtype=np.int64)
    guard = (np.hypot(X - universe.base_x, Z - universe.base_z)
             < config.BASE_DIG_GUARD_RADIUS)
    if guard.any():
        dig_floor[guard] = plat - config.BASE_DIG_GUARD_FLOOR
    return dig_floor


def _climate_fields(universe, X, Z, hn, in_base):
    """湿度（含大本营填平）与海拔温度场。返回 (moist, altitude, temp)。"""
    m_cfg = config.NOISE_CFG["moisture"]
    moist = fbm_levels_2d_vec(X, Z, universe.seed + m_cfg.get("base_seed", 0),
                              m_cfg["levels"])
    if in_base.any():
        m_base = fbm_levels_2d_vec(
            np.array([float(universe.base_x)]),
            np.array([float(universe.base_z)]),
            universe.seed + m_cfg.get("base_seed", 0), m_cfg["levels"])[0]
        moist = np.where(in_base, m_base, moist)
    altitude = hn * universe.height
    temp = (temperature_spatial_vec(X, Z, universe.seed,
                                    universe.base_temperature)
        - altitude * config.TEMPERATURE_LAPSE_RATE)
    return moist, altitude, temp


def _biome_codes(hn, altitude, temp, moist, universe, jitter=0):
    """群系码（覆盖顺序与 chunk._generate 一致：后写覆盖先写）。

    返回 (biome_names, codes, ocean)：ocean 为掩码链首项，供方块映射复用。
    jitter = 林线抖动（格，数组），森林海拔上界软边。
    """
    biome_names = ["plains"]
    codes = np.zeros(hn.shape, dtype=np.uint8)

    def _assign(mask, name):
        nonlocal codes
        if not mask.any():
            return
        if name in biome_names:
            idx = biome_names.index(name)
        else:
            idx = len(biome_names)
            biome_names.append(name)
        codes[mask] = idx

    # 群系掩码链单一事实来源：biomes.biome_mask_chain（覆盖顺序与
    # chunk._generate 一致，history#BUG-125 森林温带低地限制同源；链路首项即
    # 海洋掩码，额外取出供下方海洋柱沙面映射）。
    chain = biome_mask_chain(hn, altitude, temp, moist, universe.height,
                             forest_jitter=jitter)
    ocean = chain[0][0]
    for mask, biome_name in chain:
        _assign(mask, biome_name)
    return biome_names, codes, ocean


def _block_codes(hn, heights, temp, ocean, biome_names, codes, universe,
                 X, Z):
    """表面方块码（海洋柱=沙；雪盖；低地草→沙）。返回 (blk_names, blk_codes)。"""
    from blocks import BLOCK_NAME, BLOCK_ID
    from sim.world.biomes import BIOMES
    blk_names = ["grass"]
    blk_codes = np.zeros(hn.shape, dtype=np.uint8)

    def _assign_blk(mask, name):
        nonlocal blk_codes
        if not mask.any():
            return
        if name in blk_names:
            idx = blk_names.index(name)
        else:
            idx = len(blk_names)
            blk_names.append(name)
        blk_codes[mask] = idx

    biome_surface = {}
    for bn in biome_names:
        bd = BIOMES.get(bn)
        biome_surface[bn] = BLOCK_NAME.get(
            bd.surface_block, "dirt") if bd else "dirt"
    surf = np.empty(hn.shape, dtype=object)
    for i, bn in enumerate(biome_names):
        surf[codes == i] = biome_surface[bn]
    snow_cover = snow_cover_vec(heights, temp, X, Z, universe.seed,
                                universe.height)
    surf = np.where(snow_cover, "snow", surf)
    surf = np.where((hn < 0.25) & (surf == "grass"), "sand", surf)
    surf = np.where(ocean, "sand", surf)
    for name in np.unique(surf):
        _assign_blk(surf == name, str(name))
    return blk_names, blk_codes


class CorridorGrid:
    """刷怪点→大本营走廊的 numpy 预计算。

    持有走廊范围内每格的地表高度 / 可通行 / 群系码 / 表面方块码，
    A* 循环只做数组查表；biome/block 码表供 CostProfile 构建速度数组。
    """

    __slots__ = ("x0", "z0", "w", "h", "heights", "land", "shallow",
                 "_shallow_band", "biome_codes", "biome_names",
                 "blk_codes", "blk_names", "half_width", "corridor",
                 "no_dig_mask", "dig_floor")

    def __init__(self, universe, sx, sz, bx, bz, half_width):
        self.half_width = half_width
        L = math.hypot(bx - sx, bz - sz)
        if L < 1e-6:
            ax0 = az0 = bx0 = bz0 = 0.0
        else:
            ux = (bx - sx) / L
            uz = (bz - sz) / L
        x0, z0, x1, z1 = _corridor_bbox(sx, sz, bx, bz, half_width)
        self.x0 = x0
        self.z0 = z0
        self.w = x1 - x0 + 1
        self.h = z1 - z0 + 1

        xs = np.arange(x0, x1 + 1, dtype=np.float64)
        zs = np.arange(z0, z1 + 1, dtype=np.float64)
        X, Z = np.meshgrid(xs, zs, indexing="ij")

        # 走廊成员掩码：到起点→终点线段的垂直距离 ≤ half_width
        self.corridor = _corridor_mask(X, Z, sx, sz, bx, bz, L, half_width)

        # 高度（含大本营平整）——与 _get_height_with_base_override 一致；
        # hp 为 ±S 填充网格（湖池洼盆环采样用）。分块裁剪见
        # _corridor_heights（history#PERF：只算走廊带相交块）。
        heights, hn, in_base, hp, _lake_S = _corridor_heights(
            universe, X, Z, self, self.corridor)
        self.heights = heights

        # 湿度（含大本营填平）+ 海拔温度场（提前到湖池判定前）
        moist, altitude, temp = _climate_fields(universe, X, Z, hn, in_base)

        # B6+B7（2026-11-23）：land 并入浅水（可涉水但减速）；深水仍不可走
        self._shallow_band = config.SHALLOW_MAX / universe.height
        self.land = hn >= (config.OCEAN_H - self._shallow_band)
        self.shallow = ((hn >= config.OCEAN_H - self._shallow_band)
                        & (hn < config.OCEAN_H))
        # B6+B7 Stage 2：河线格（陆地河）并入浅水（涉水+漂移）
        rc = config.NOISE_CFG["height"].get("rivers") or {}
        if rc and rc.get("wet", True):
            self.shallow = self.shallow | (river_line_vec(X, Z, universe.seed, rc)
                                           & self.land)
        # B7 v2（2026-11-23）：湖池并入浅水（涉水代价；水柱 2 格 ≤ 浅限）
        lc = config.NOISE_CFG.get("lakes") or {}
        if lc:
            lake = lake_mask_vec(hp, moist, lc)
            self.shallow = self.shallow | (lake & self.land)

        # 大本营 5×5 禁挖区（与 world.dig_forbidden_at 同框）：A* 不规划
        # "挖上去进大本营"的边——那种挖掘会被守卫拒绝，敌人只能从地表
        # 接近。不 slam 这条边的话，深隧道会一路挖到基地边上再靠攀爬
        # 兜底钻出地基（"地面完好从地下钻出来"）。掩码数组供 A* 热循环
        # O(1) 查表。
        self.no_dig_mask = _base_no_dig_mask(self, universe, hn.shape)

        # 大本营平台挖掘守卫（history#D2）：平台圆盘内每列的"开挖台阶高度下限"。
        # 与 world.Universe.enemy_dig_floor 同源（同一半径、同一基准面），
        # A* 热循环直接查表判定"这次上行挖掘会不会把敌人锁死在平台边缘"。
        # -1 = 该列无守卫。开挖后台阶高度 = 当前格高度+1（见 _update_dig 的
        # mark_passage(target, base+1) 语义），低于下限即禁行。
        self.dig_floor = _base_dig_floor(X, Z, universe, hn.shape)

        # 群系码 + 表面方块码（方块映射复用群系掩码链的 ocean；林线软边：
        # 森林海拔上界打毛 ±TREE_JITTER_BLOCKS 格）
        biome_names, codes, ocean = _biome_codes(hn, altitude, temp, moist,
                                                 universe,
                                                 jitter=tree_jitter_vec(
                                                     X, Z, universe.seed))
        self.biome_names = biome_names
        self.biome_codes = codes

        blk_names, blk_codes = _block_codes(hn, heights, temp, ocean,
                                            biome_names, codes, universe,
                                            X, Z)
        self.blk_names = blk_names
        self.blk_codes = blk_codes

    def in_bounds(self, x, z):
        return (self.x0 <= x < self.x0 + self.w
                and self.z0 <= z < self.z0 + self.h)

    def idx(self, x, z):
        """世界格 → 扁平数组索引（越界返回 -1）。"""
        dx = x - self.x0
        dz = z - self.z0
        if dx < 0 or dz < 0 or dx >= self.w or dz >= self.h:
            return -1
        return dx * self.h + dz


# ─── 代价画像 ──────────────────────────────────────────────

class CostProfile:
    """A* 边代价画像：由敌人类型偏好 + 天气 + 占用快照构建。

    所有代价单位为秒。同一走廊网格可配不同画像跑多次 A*（变体）。
    """

    __slots__ = ("climb_pass", "fall_limit", "dig_block_time", "crowd_cost",
                 "climb_cost", "tower_cost", "wall_cost", "weather_mult",
                 "tower_cells", "wall_cells", "occupancy", "divert", "time1",
                 "terrain_mults", "affinity_mults", "grid")

    def __init__(self, type_name, weather, grid,
                 tower_cells=(), wall_cells=(), occupancy=None, divert=None,
                 variant_rng=None, siege=False):
        pers = gamedata.ENEMY_PERSONALITIES.get(
            type_name, gamedata.ENEMY_PERSONALITIES["regular"])
        env = gamedata.ENEMY_ENVIRONMENTS.get(type_name, {})
        ws = env.get("weather_speed") or {}
        self.grid = grid
        # 爬坡上限：整格通行上限（分数部分向下取整，2.5 → 可直接爬 2 格）
        self.climb_pass = max(1, int(math.floor(pers.get("climb_limit", 1.5))))
        # 下落上限：可下落高差上限（格，超出则下行该边禁行）。按类型
        # personality.fall_limit 读取，与运行时 _sync_y 重力下落对齐。
        self.fall_limit = max(1, int(math.floor(pers.get("fall_limit", 3))))
        # 挖掘能力（倍率）：personality.dig_power，旧档兼容回退 dig_speed×2。
        # A* 挖掘边代价 = 需挖块数 × 平均单块耗时（ENEMY_DIG_AVG_HARDNESS
        # × ENEMY_DIG_HARDNESS_MULT ÷ dig_power）；执行层（Enemy._update_dig）
        # 按实际方块 hardness_s 用同一公式族结算——规划与执行必须对齐，
        # 否则兜底路径就是 bug 的藏身处（history#R4 物理尺度）。
        _dp = float(pers.get("dig_power",
                             float(pers.get("dig_speed", 0.0)) * 2.0))
        self.dig_block_time = (config.ENEMY_DIG_AVG_HARDNESS
                               * config.ENEMY_DIG_HARDNESS_MULT / _dp
                               ) if _dp > 0 else 0.0
        self.crowd_cost = (config.PATH_CROWD_CELL_COST
                           * float(pers.get("crowd_avoidance", 0.5)))
        self.climb_cost = (config.PATH_CLIMB_SOFT_COST
                           * float(pers.get("terrain_aware", 0.5)))
        # 拆塔时间代价：hp/DPS 按 tower_hostility 折减；敌意高 → 几乎无代价
        atk = gamedata.ENEMY_ATTACKS.get(type_name, {})
        dps = (float(atk.get("damage", 4))
               / max(0.1, float(atk.get("cooldown", 1.2))))
        hostility = float(pers.get("tower_hostility", 0.35))
        default_hp = 60.0
        self.tower_cost = max(
            config.PATH_TOWER_CELL_COST_MIN * (1.0 - hostility),
            default_hp / max(0.1, dps) * (1.0 - hostility))
        self.tower_cost *= float(pers.get("aggressive", 0.5)) * 0.5 + 0.75
        # PF2：不再存 self.siege（只写不读的死状态）。siege 仍作为局部参数驱动
        # 下方 tower_cost/wall_cost 归零，逻辑不变。
        if siege:
            self.tower_cost = 0.0
        # 墙格代价：防御塔（城墙）近乎不可通行 —— 连续横竖/对角成墙时，
        # 敌人只能绕行；只有完全无路可绕（被墙围死）时才会选择强攻拆墙。
        # siege 态同样归零（强攻优先于绕行）。
        self.wall_cost = 0.0 if siege else float(config.PATH_WALL_CELL_COST)
        # 天气倍率：满强度倍率随 intensity 线性插值，雨雪取乘积
        rain = float(ws.get("rain", 1.0))
        snow = float(ws.get("snow", 1.0))
        wm = 1.0
        if weather is not None:
            if weather.is_raining and rain != 1.0:
                wm *= 1.0 + (rain - 1.0) * min(1.0, weather.intensity)
            if weather.is_snowing and snow != 1.0:
                wm *= 1.0 + (snow - 1.0) * min(1.0, weather.intensity)
        self.weather_mult = wm
        # 群系/表面方块倍率（类型覆盖 → 全局默认 → 1.0）
        base_ts = gamedata.TERRAIN_SPEED_MULTS
        type_ts = env.get("terrain_speed") or {}
        self.terrain_mults = [type_ts.get(b, base_ts.get(b, 1.0))
                              for b in grid.biome_names]
        aff = env.get("surface_affinity") or {}
        self.affinity_mults = [aff.get(b, 1.0) for b in grid.blk_names]
        self.tower_cells = tower_cells
        self.wall_cells = wall_cells
        self.occupancy = occupancy or {}
        self.divert = divert or {}
        # PF2：不再存 self.rng（只写不读的死状态）。variant_rng 形参保留以兼容
        # 既有构造点（check_defense_towers.py 等），但变体扰动实际由 _build_variants
        # 的局部 rng 驱动，此形参从不消费。

    def build_time1(self):
        """构建走廊内每格"单位距离耗时"数组（含天气，不含拥挤/塔）。"""
        tmult = np.asarray(self.terrain_mults, dtype=np.float64)
        amult = np.asarray(self.affinity_mults, dtype=np.float64)
        mult = tmult[self.grid.biome_codes] * amult[self.grid.blk_codes]
        # B6+B7：浅水涉水代价（速度×WADE_MULT → 耗时 ÷WADE_MULT）
        if self.grid.shallow.any():
            mult[self.grid.shallow] = mult[self.grid.shallow] / config.WADE_MULT
        mult = mult * self.weather_mult
        mult = np.maximum(mult, 0.05)
        self.time1 = (1.0 / mult).ravel()
        return self.time1


# ─── A* ────────────────────────────────────────────────────

# 8 邻接偏移 (dx, dz, 代价, 是否对角)
_NEIGHBORS = ((1, 0, 1.0, False), (-1, 0, 1.0, False), (0, 1, 1.0, False),
              (0, -1, 1.0, False), (1, 1, _SQRT2, True), (1, -1, _SQRT2, True),
              (-1, 1, _SQRT2, True), (-1, -1, _SQRT2, True))


def _astar_prepare(grid: CorridorGrid, profile: CostProfile,
                   start, goal, node_budget):
    """单次搜索的整段准备（每次 astar 调用一次）。

    读取走廊网格数组、预计算 octile 启发式基准与各代价局部量。返回 None
    表示起/终点越界；否则返回主循环与回溯所需的全部量的元组。
    """
    if node_budget is None:
        node_budget = config.PATH_ASTAR_NODE_BUDGET
    sx, sz = start
    gx, gz = goal
    start_i = grid.idx(sx, sz)
    goal_i = grid.idx(gx, gz)
    if start_i < 0 or goal_i < 0:
        return None
    land = grid.land.ravel()
    heights = grid.heights.ravel()
    corridor = grid.corridor.ravel()
    no_dig_mask = grid.no_dig_mask.ravel()
    dig_floor = grid.dig_floor.ravel()
    time1 = profile.time1
    grid_w = grid.h  # 扁平索引步长（dx 方向一行的长度）

    # 可采纳启发式：octile × 最快耗时
    min_t1 = float(time1.min())
    oct_dx = abs(gx - sx)
    oct_dz = abs(gz - sz)
    h0 = (max(oct_dx, oct_dz) + ( _SQRT2 - 1.0) * min(oct_dx, oct_dz)) * min_t1

    tower_cells = profile.tower_cells
    tower_cost = profile.tower_cost
    wall_cells = profile.wall_cells
    wall_cost = profile.wall_cost
    occupancy = profile.occupancy
    crowd_cost = profile.crowd_cost
    divert = profile.divert
    climb_pass = profile.climb_pass
    fall_limit = profile.fall_limit
    dig_block_time = profile.dig_block_time
    climb_cost = profile.climb_cost

    return (node_budget, sx, sz, gx, gz, start_i, goal_i, land, heights,
            corridor, no_dig_mask, dig_floor, time1, grid_w, min_t1, h0,
            tower_cells, tower_cost, wall_cells, wall_cost, occupancy,
            crowd_cost, divert, climb_pass, fall_limit, dig_block_time,
            climb_cost)


def _astar_backtrace(came, node, grid, grid_w):
    """结果路径回溯（每次 astar 命中终点调用一次）：came 链 → 格子路径。"""
    path = []
    while node != -1:
        path.append((grid.x0 + node // grid_w,
                     grid.z0 + node % grid_w))
        node = came[node]
    path.reverse()
    return path


_ASTAR_PENDING = object()


class AStarRun:
    """可暂停/恢复的 A* 搜索状态（增量变体构建用）。

    step(max_expansions) 每次最多弹出 max_expansions 个节点；暂停/恢复
    不改变 open_heap/closed/g_score/came 与展开顺序，最终结果与一次跑完
    的 astar() 逐位一致。返回值：路径列表 / None（无路或超节点预算）/
    _ASTAR_PENDING（本次未完成，可继续 step）。
    """

    def __init__(self, grid: CorridorGrid, profile: CostProfile,
                 start, goal, node_budget=None):
        self.grid = grid
        self._p = _astar_prepare(grid, profile, start, goal, node_budget)
        self.done = False
        self.result = None
        self.g_score = None
        self.came = None
        self.open_heap = None
        self.closed = None
        self.expansions = 0
        if self._p is None:
            self.done = True
            return
        (node_budget, sx, sz, gx, gz, start_i, goal_i, land, heights,
         corridor, no_dig_mask, dig_floor, time1, grid_w, min_t1, h0,
         tower_cells, tower_cost, wall_cells, wall_cost, occupancy,
         crowd_cost, divert, climb_pass, fall_limit, dig_block_time,
         climb_cost) = self._p
        self.g_score = {start_i: 0.0}
        self.came = {start_i: -1}
        self.open_heap = [(h0, 0.0, start_i)]
        self.closed = set()

    def _save(self, g_score, came, open_heap, closed, expansions):
        self.g_score = g_score
        self.came = came
        self.open_heap = open_heap
        self.closed = closed
        self.expansions = expansions

    def step(self, max_expansions=None):
        """推进搜索；max_expansions=None 时一次跑完。"""
        if self.done:
            return self.result
        (node_budget, sx, sz, gx, gz, start_i, goal_i, land, heights,
         corridor, no_dig_mask, dig_floor, time1, grid_w, min_t1, h0,
         tower_cells, tower_cost, wall_cells, wall_cost, occupancy,
         crowd_cost, divert, climb_pass, fall_limit, dig_block_time,
         climb_cost) = self._p
        grid = self.grid
        g_score = self.g_score
        came = self.came
        open_heap = self.open_heap
        closed = self.closed
        expansions = self.expansions
        popped = 0

        # 热循环：open 弹出 / g-f 更新 / 邻居展开 / 启发式 / 全部内联，不抽函数
        while open_heap:
            if max_expansions is not None and popped >= max_expansions:
                self._save(g_score, came, open_heap, closed, expansions)
                return _ASTAR_PENDING
            f, g, cur = heapq.heappop(open_heap)
            popped += 1
            if cur in closed:
                continue
            closed.add(cur)
            expansions += 1
            if expansions > node_budget:
                self.done = True
                self.result = None
                self._save(g_score, came, open_heap, closed, expansions)
                return None
            if cur == goal_i:
                self.done = True
                self.result = _astar_backtrace(came, cur, grid, grid_w)
                self._save(g_score, came, open_heap, closed, expansions)
                return self.result

            cx = cur // grid_w
            cz = cur % grid_w
            ch = heights[cur]
            cur_time1 = time1[cur]
            cur_g = g
            for ddx, ddz, base_d, diag in _NEIGHBORS:
                rx = cx + ddx          # 局部格坐标
                rz = cz + ddz
                if rx < 0 or rz < 0 or rx >= grid.w or rz >= grid.h:
                    continue
                ni = rx * grid_w + rz
                if ni in closed or not land[ni] or not corridor[ni]:
                    continue
                if diag:
                    # 禁止对角夹缝斜向穿越（corner cut）。
                    # 斜向走 (cx,cz)→(cx+ddx,cz+ddz) 会擦过 (cx+ddx,cz) 与
                    # (cx,cz+ddz) 两正交格的角。若其中任一格不可通行（墙、
                    # 水域或禁行走廊），此斜步会切过障碍角——必须拒绝。
                    # 原实现只对 wall_cells 检查，未检查陆地/走廊硬约束，
                    # 导致 [陆 水 / 水 陆] 2×2 夹缝中可斜穿海洋/禁行区。
                    oi1 = (cx + ddx) * grid_w + cz
                    oi2 = cx * grid_w + (cz + ddz)
                    if (not land[oi1] or not corridor[oi1]
                            or not land[oi2] or not corridor[oi2]):
                        continue
                    if wall_cells and ((grid.x0 + cx + ddx, grid.z0 + cz) in wall_cells
                                       or (grid.x0 + cx, grid.z0 + cz + ddz) in wall_cells):
                        continue
                    # 扫过格高度也需检查（history#BUG-051）：擦过的正交格若是过高/过深的
                    # 崖体，斜步会切过实心岩体，故按爬升阈值拒绝上爬。
                    # history#F2-corner-fall：下坠同样要按 fall_limit 拒绝——原实现
                    # 只查 climb（注释称"运行时下坠无硬上限"是 BUG-102 之前的旧语义；
                    # 现行 _sync_y 对跨格下坠有 fall_limit 硬限），于是敌人能从高台
                    # 沿对角"斜着滑下"超过自身 fall_limit 的落差，视觉上是擦着崖角滑翔。
                    # 与下方正交边 dh<0 分支对齐后，两条路径的落差判定口径才一致。
                    h1 = heights[oi1]
                    h2 = heights[oi2]
                    if (h1 - ch > climb_pass or h2 - ch > climb_pass
                            or ch - h1 > fall_limit or ch - h2 > fall_limit):
                        continue
                nh = heights[ni]
                dh = nh - ch
                if dh > 0:
                    if dh > climb_pass:
                        if dig_block_time <= 0:
                            continue  # 爬不上去也不能挖 → 绕行
                        if no_dig_mask[ni]:
                            continue  # 大本营 5×5 禁挖区：不能"挖上去"→ 绕行
                        # 平台挖掘守卫（history#D2）：在平台圆盘内开挖会产生"当前格+1"
                        # 的台阶，若低于平台下限则会把敌人锁在平台边缘回不去
                        # （运行时 enemy_dig_refused 同源拒绝）→ 该边禁行。
                        df = dig_floor[ni]
                        if df >= 0 and ch + 1 < df:
                            continue
                        need = dh - climb_pass
                        # 可攀段（climb_pass）同样要计爬升软代价，否则挖坡路线被
                        # 系统性低估、劣于绕行也可能被选中（history#BUG-052）。
                        t = (base_d * (cur_time1 + time1[ni]) * 0.5
                             + climb_pass * climb_cost + need * dig_block_time)
                    else:
                        t = (base_d * (cur_time1 + time1[ni]) * 0.5
                             + dh * climb_cost)
                elif dh < 0:
                    # 下行：超过类型 fall_limit 硬禁行（与运行时 _sync_y 重力下落
                    # + 跨格 fall_limit 硬限对齐，history#BUG-102 改版）。落差 ≤ fall_limit
                    # 的下坡/浅坑正常通行（运行时抛物线落到底），超过则该边视为墙，
                    # A* 绕行——避免敌人从过高高台"滑翔"式强坠。
                    if -dh > fall_limit:
                        continue
                    t = base_d * (cur_time1 + time1[ni]) * 0.5
                else:
                    t = base_d * (cur_time1 + time1[ni]) * 0.5
                cell = (grid.x0 + rx, grid.z0 + rz)  # 世界格（塔/拥挤/分流查表用）
                if tower_cells and cell in tower_cells:
                    t += tower_cost
                if wall_cells and cell in wall_cells:
                    t += wall_cost  # 墙格巨额附加代价：连续成墙即被迫绕行
                if crowd_cost > 0.0:
                    c = occupancy.get(cell)
                    if c:
                        t += c * crowd_cost
                if divert:
                    d = divert.get(cell)
                    if d:
                        t += d
                ng = cur_g + t
                old = g_score.get(ni)
                if old is None or ng < old:
                    g_score[ni] = ng
                    came[ni] = cur
                    hdx = abs(gx - (grid.x0 + rx))
                    hdz = abs(gz - (grid.z0 + rz))
                    hh = (max(hdx, hdz) + (_SQRT2 - 1.0) * min(hdx, hdz)) * min_t1
                    heapq.heappush(open_heap, (ng + hh, ng, ni))

        self.done = True
        self.result = None
        self._save(g_score, came, open_heap, closed, expansions)
        return None


def astar(grid: CorridorGrid, profile: CostProfile,
          start, goal, node_budget=None) -> list | None:
    """走廊网格 A*。返回格子路径 [(x, z), ...]（含起终点）或 None。

    profile.time1 必须已构建。塔格代价/拥挤/分流在循环内查字典。
    增量构建走 AStarRun.step()；本函数一次跑完，行为与旧实现逐位一致。
    """
    run = AStarRun(grid, profile, start, goal, node_budget)
    while not run.done:
        run.step(None)
    return run.result


# ─── 平滑 ──────────────────────────────────────────────────

def _walk_cells(a, b):
    """枚举线段 a→b 穿过的格子序列（DDA，按穿过顺序，含起点；对角同时跨界
    时直接给出对角格——与敌人逐帧"进入格"检测的语义一致）。"""
    ax, az = a
    bx, bz = b
    x = math.floor(ax)
    z = math.floor(az)
    ex = math.floor(bx)
    ez = math.floor(bz)
    dx = bx - ax
    dz = bz - az
    yield (x, z)
    if dx == 0.0 and dz == 0.0:
        return
    step_x = 1 if dx > 0 else -1
    step_z = 1 if dz > 0 else -1
    t_dx = abs(1.0 / dx) if dx != 0.0 else math.inf
    t_dz = abs(1.0 / dz) if dz != 0.0 else math.inf
    if dx != 0.0:
        t_x = ((x + 1 - ax) if dx > 0 else (ax - x)) * t_dx
    else:
        t_x = math.inf
    if dz != 0.0:
        t_z = ((z + 1 - az) if dz > 0 else (az - z)) * t_dz
    else:
        t_z = math.inf
    while (x, z) != (ex, ez):
        if t_x < t_z:
            x += step_x
            t_x += t_dx
        elif t_z < t_x:
            z += step_z
            t_z += t_dz
        else:
            x += step_x
            z += step_z
            t_x += t_dx
            t_z += t_dz
        yield (x, z)


def _los_ok(grid: CorridorGrid, climb_pass: int, fall_limit: int,
            tower_cells, wall_cells=(), a=None, b=None) -> bool:
    """格 a→b 直线是否可走（不跨海洋/塔/超爬升阈值/超下落上限）。

    用 DDA 精确枚举穿过格（与敌人运行时进入格检测一致），逐格校验。
    额外禁止对角夹缝斜穿：斜率恰为 ±1 时 DDA 直接跨对角、跳过两正交格，
    若任一正交格不可通行（海洋/禁行走廊/墙），斜线即切过其角——与 A*
    的 2×2 夹缝 corner-cut 检查（land+corridor+wall）保持一致，否则平滑
    拉直可把两段折线拉成斜穿水/禁行/墙角的直线。
    下坠同样硬限（BUG-102 改版）：相邻两格落差 > fall_limit（下坠方向）
    即拒绝，与 astar 下行硬禁行、运行时跨格 fall_limit 检查对齐；
    上爬仍限 climb_pass（不越过未挖的墙）。
    """
    heights = grid.heights.ravel()
    land = grid.land.ravel()
    corridor = grid.corridor.ravel()
    # 实走的是格心连线（平滑路径点均为 x+0.5/z+0.5），而 _walk_cells 直接以
    # 整数格坐标走线会扫描"格角"而非"格心"穿越的格子集合（例 (0,0)→(3,1)
    # 漏检 (2,1) 却多扫 (2,0)），可错放或误拒直线。故统一用格心坐标走线。
    prev_h = None
    prev_cell = None
    for (cx, cz) in _walk_cells((a[0] + 0.5, a[1] + 0.5), (b[0] + 0.5, b[1] + 0.5)):
        i = grid.idx(cx, cz)
        if i < 0 or not land[i]:
            return False
        if tower_cells and (cx, cz) in tower_cells:
            return False  # 塔格保持为路径顶点（攻击逻辑需要）
        if prev_cell is not None:
            pcx, pcz = prev_cell
            ddx, ddz = cx - pcx, cz - pcz
            if ddx != 0 and ddz != 0:
                # 斜向跨格 (pcx,pcz)→(cx,cz)：检查被擦过的两正交格
                # (pcx+ddx,pcz) 与 (pcx,pcz+ddz)。任一侧不可通行即拒。
                o1 = grid.idx(pcx + ddx, pcz)
                o2 = grid.idx(pcx, pcz + ddz)
                if (o1 < 0 or not land[o1] or not corridor[o1]
                        or o2 < 0 or not land[o2] or not corridor[o2]):
                    return False
                if wall_cells and ((pcx + ddx, pcz) in wall_cells
                                   or (pcx, pcz + ddz) in wall_cells):
                    return False
                # 被擦过格的高度同样受高差阈值约束（history#BUG-053/history#BUG-102）：
                # 上爬限 climb_pass（防 LOS 切过不可攀的崖角）；下坠限
                # fall_limit（与 astar 下行硬禁行一致，不切过超高落差）。
                h1 = heights[o1]
                h2 = heights[o2]
                if (h1 - prev_h > climb_pass
                        or h2 - prev_h > climb_pass
                        or prev_h - h1 > fall_limit
                        or prev_h - h2 > fall_limit):
                    return False
        prev_cell = (cx, cz)
        h = heights[i]
        if prev_h is not None:
            dh = h - prev_h
            if dh > climb_pass:
                return False
            if prev_h - h > fall_limit:
                return False  # 下坠落差超 fall_limit：硬禁（对齐运行时）
        prev_h = h
    return True


def _string_pull(grid, cells, climb_pass, fall_limit, tower_cells, wall_cells):
    """string-pulling 拉直（LOS 约束：不跨海/塔/超限高差），返回拉直后格序列。"""
    pulled = [cells[0]]
    i = 0
    n = len(cells)
    while i < n - 1:
        j = n - 1
        while j > i + 1 and not _los_ok(grid, climb_pass, fall_limit,
                                        tower_cells, wall_cells,
                                        cells[i], cells[j]):
            j -= 1
        pulled.append(cells[j])
        i = j
    return pulled


def _corner_shaping(grid, pulled, climb_pass, fall_limit, tower_cells,
                    wall_cells):
    """大转角弦切圆角（仅在约束允许处切），返回折线顶点序列 [(x, z), ...]。"""
    pts = [(x + 0.5, z + 0.5) for x, z in pulled]
    cut = config.PATH_SMOOTH_CORNER_CUT
    ang_min = config.PATH_SMOOTH_CORNER_ANGLE
    shaped = [pts[0]]
    for k in range(1, len(pts) - 1):
        px, pz = pts[k - 1]
        vx, vz = pts[k]
        nx_, nz_ = pts[k + 1]
        a1 = math.atan2(vz - pz, vx - px)
        a2 = math.atan2(nz_ - vz, nx_ - vx)
        turn = abs((a2 - a1 + math.pi) % (2 * math.pi) - math.pi)
        if turn < ang_min:
            shaped.append((vx, vz))
            continue
        # 弦切点：向转角两侧各收 cut 比例
        d1 = math.hypot(vx - px, vz - pz)
        d2 = math.hypot(nx_ - vx, nz_ - vz)
        if d1 < 0.3 or d2 < 0.3:
            shaped.append((vx, vz))
            continue
        ax_ = vx + (px - vx) * cut
        az_ = vz + (pz - vz) * cut
        bx_ = vx + (nx_ - vx) * cut
        bz_ = vz + (nz_ - vz) * cut
        # 弦切点须仍可走（LOS 检查两段新短线 + 弦本身），否则保留原顶点
        if (_los_ok(grid, climb_pass, fall_limit, tower_cells, wall_cells,
                    _cell_of(pts[k - 1]), _cell_of((ax_, az_)))
                and _los_ok(grid, climb_pass, fall_limit, tower_cells, wall_cells,
                            _cell_of((ax_, az_)), _cell_of((bx_, bz_)))
                and _los_ok(grid, climb_pass, fall_limit, tower_cells, wall_cells,
                            _cell_of((bx_, bz_)), _cell_of(pts[k + 1]))):
            shaped.append((ax_, az_))
            shaped.append((bx_, bz_))
        else:
            shaped.append((vx, vz))
    shaped.append(pts[-1])
    return shaped


def _anchor_world_points(grid, shaped):
    """世界点 + Y 锚定（双线性插值走廊高度）+ 去密，返回 [(x, y+1, z), ...]。"""
    heights = grid.heights.ravel()
    land = grid.land.ravel()
    out = []
    min_d2 = config.PATH_MIN_POINT_DIST ** 2
    last = None
    for (wx, wz) in shaped:
        if last is not None:
            dx = wx - last[0]
            dz = wz - last[2]  # 点是 (x, y+1, z)，z 分量是 [2]（原误用 [1] 高度分量，去密失效）
            if dx * dx + dz * dz < min_d2:
                continue
        gx = wx - grid.x0
        gz = wz - grid.z0
        ix = int(math.floor(gx))
        iz = int(math.floor(gz))
        if ix < 0 or iz < 0 or ix >= grid.w or iz >= grid.h:
            continue
        i00 = ix * grid.h + iz
        if not land[i00]:
            continue
        y = _bilinear_y(heights, land, grid.w, grid.h, ix, iz,
                        gx - ix, gz - iz)
        p = (wx, float(y + 1), wz)
        out.append(p)
        last = p
    return out


def smooth_cells(grid: CorridorGrid, cells: list, climb_pass: int,
                 fall_limit: int, tower_cells, wall_cells=()) -> tuple:
    """A* 格路径 → 平滑世界点折线 ((x, y, z), ...)。

    1) string-pulling 拉直（LOS 约束：不跨海/塔/超限高差）
    2) 大转角弦切圆角（仅在约束允许处切）
    3) 逐点重锚 Y（双线性插值走廊高度）+ 去密
    """
    if len(cells) < 2:
        return tuple()
    # 1. 拉直
    pulled = _string_pull(grid, cells, climb_pass, fall_limit,
                          tower_cells, wall_cells)
    # 2. 转角弦切
    shaped = _corner_shaping(grid, pulled, climb_pass, fall_limit,
                             tower_cells, wall_cells)
    # 3. 世界点 + Y 锚定 + 去密
    out = _anchor_world_points(grid, shaped)
    if not out:
        return tuple()
    return tuple(out)


def _cell_of(pt):
    return (int(math.floor(pt[0])), int(math.floor(pt[1])))


def _bilinear_y(heights, land, w, h, ix, iz, fx, fz):
    """走廊网格内双线性插值地表高度。

    不可通行（非陆地/越界）的邻居列取主列高度 h00（docstring 原述
    "不可通行列取主列值"），避免海岸格的插值 Y 被海底高度拉低。
    """
    h00 = heights[ix * h + iz]
    h10 = h01 = h11 = h00
    if ix + 1 < w and land[(ix + 1) * h + iz]:
        h10 = heights[(ix + 1) * h + iz]
    if iz + 1 < h and land[ix * h + iz + 1]:
        h01 = heights[ix * h + iz + 1]
    if ix + 1 < w and iz + 1 < h and land[(ix + 1) * h + iz + 1]:
        h11 = heights[(ix + 1) * h + iz + 1]
    return (h00 * (1 - fx) * (1 - fz) + h10 * fx * (1 - fz)
            + h01 * (1 - fx) * fz + h11 * fx * fz)


# ─── 变体管理器 ────────────────────────────────────────────

class _VariantBuild:
    """一次 (刷怪点×类型) 的多条变体增量构建状态机。

    与旧 _build_variants 的差别仅在"暂停点"：走廊网格/代价画像/单条 A* 的
    展开可分帧推进，路径数据/分流加罚/升级回退顺序完全一致。侦察期入队
    （Pathfinder.request_variants），每帧 pump 在预算内推进，出兵前就绪。
    """

    __slots__ = ("pf", "sid", "type_name", "version", "stage", "done",
                 "paths", "divert", "widened", "k", "u", "grid", "start",
                 "goal", "budget", "profile", "run", "rng")

    def __init__(self, pathfinder, sid, type_name):
        self.pf = pathfinder
        self.sid = sid
        self.type_name = type_name
        self.version = pathfinder.universe.world_version
        self.stage = "prep"
        self.done = False
        self.paths = []
        self.divert = {}
        self.widened = False
        self.k = 0
        self.u = None
        self.grid = None
        self.start = None
        self.goal = None
        self.budget = config.PATH_ASTAR_NODE_BUDGET
        self.profile = None
        self.run = None
        self.rng = None

    def step(self, max_nodes=None):
        """推进一个阶段；astar 阶段最多展开 max_nodes 个节点。"""
        if self.done:
            return
        pf = self.pf
        if self.stage == "prep":
            prep = self.pf._prepare_corridor(self.sid, self.type_name)
            if prep is None:
                self.done = True
                return
            self.u, self.grid, self.start, self.goal = prep
            # 预算按走廊面积自适应（与旧 _build_variants 同式）
            self.budget = max(
                config.PATH_ASTAR_NODE_BUDGET,
                min(config.PATH_ASTAR_ADAPTIVE_MAX,
                    config.PATH_ASTAR_ADAPTIVE_FACTOR
                    * int(self.grid.corridor.sum())))
            self.stage = "profile"
            return

        if self.stage == "profile":
            u = self.u
            seed_str = f"{u.seed}|{self.sid}|{self.type_name}|{self.k}"
            rng = random.Random(seed_str)
            profile = CostProfile(
                self.type_name, u.weather, self.grid,
                tower_cells=u.tower_cells,
                wall_cells=u.wall_cells,
                occupancy=pf.occupancy,
                divert=self.divert,
                variant_rng=rng)
            profile.build_time1()
            self.rng = rng
            self.profile = profile
            self.run = AStarRun(self.grid, profile, self.start, self.goal,
                                node_budget=self.budget)
            self.stage = "astar"
            return

        # astar 阶段
        cells = self.run.step(max_nodes)
        if cells is _ASTAR_PENDING:
            return
        if cells is None:
            cells = self.pf._retry_siege(self.type_name, self.u, self.grid,
                                    self.rng, self.divert,
                                    self.start, self.goal)
            if cells is None and not self.widened:
                cells, grid, esc = self.pf._escalate_corridor(
                    self.sid, self.type_name, self.u, self.grid,
                    self.rng, self.divert, self.start, self.goal)
                self.widened = self.widened or esc
                self.grid = grid
            if cells is None:
                if not self.paths:
                    self.pf._log_path_failure(self.sid, self.type_name)
                self.done = True
                return
        pd = self.pf._assemble_variant(self.sid, self.type_name, self.u,
                                  self.grid, cells, self.profile, self.k)
        if pd is None:
            self.done = True
            return
        self.paths.append(pd)
        for c in cells:
            self.divert[c] = (self.divert.get(c, 0.0)
                              + config.PATH_VARIANT_DIVERSION)
        if self.k == 0 and cells:
            # 变体 1 额外加随机扰动（种子稳定）——与旧实现逐项一致
            for (jx, jz) in cells:
                if self.rng.random() < 0.25:
                    self.divert[(jx, jz)] = (
                        self.divert.get((jx, jz), 0.0)
                        + self.rng.uniform(0.3, 1.0))
        self.k += 1
        if self.k >= config.PATH_VARIANT_COUNT:
            if self.paths and not self.widened:
                pf.widened.discard((self.sid, self.type_name))
            self.done = True
        else:
            self.stage = "profile"


class Pathfinder:
    """变体缓存 + 惰性重算 + 每帧预算。

    game 每帧调 begin_frame()；出生/敌人过期重估走 get_variants()。
    occupancy 由 game 每帧刷新（{(x,z): 敌人数}）。
    """

    def __init__(self, universe):
        self.universe = universe
        self.variants: dict = {}   # (sid, type_name) -> {"version", "paths"}
        self.occupancy: dict = {}  # {(x,z): 敌人数}，game 每帧刷新（A* 拥挤代价）
        self.path_occupancy: dict = {}  # {id(PathData): 敌人数}，game 每帧刷新（选路拥挤）
        self.tower_cells: set = set()   # 与 universe._tower_cells 同步引用
        self.wall_cells: set = set()    # 与 universe._wall_cells 同步引用（防御塔格）
        self._grid_cache: dict = {}     # (sid, half) -> CorridorGrid（宽度因类型 detour 而异）
        self.widened: set = set()       # (sid, type_name) 升级加宽走廊后才有路的键
        self._fail_logged: dict = {}    # (sid, type_name) -> 已告警的 world_version
        self._budget = 0
        self._seen_version = -1
        # history#D3 局部重规划缓存：((sx,sz), type_name) -> (world_version, PathData|None)
        # 有界（PATH_LOCAL_GRID_CACHE_MAX），FIFO 淘汰；版本变化整体失效。
        self._local_cache: dict = {}
        # 升级阶梯记忆：(sid, type_name) -> 上次成功的最小走廊半宽。
        # 地形版本变化后优先按它重试，避免每次 bump 都全阶梯重跑（深层
        # 阶梯是秒级开销，挖掘频繁的坑底世界依赖此记忆）。
        self._pref_half: dict = {}
        # 侦察期预构建队列（冷变体增量构建）：key -> _VariantBuild
        self._pending: dict = {}
        self._pending_order: list = []
        self._pending_since: dict = {}   # key -> perf_counter 入队时间

    def restamp(self, version) -> None:
        """读档后把缓存感知版本重戳到当前 world_version（BUG-134 公开入口）。

        塔/地形与变体计算完全一致时重戳，使存档里的 variants 立即生效，
        避免首次 begin_frame() 把全部变体标脏、每帧重算一遍。
        """
        self._seen_version = version
        for _entry in self.variants.values():
            _entry["version"] = version

    def begin_frame(self):
        self._budget = config.PATH_REPATH_BUDGET_PER_FRAME
        self.tower_cells = self.universe._tower_cells
        self.wall_cells = self.universe._wall_cells
        # world_version 变化（塔/方块增减）→ 全部变体与走廊网格惰性失效
        if self._seen_version != self.universe.world_version:
            self._seen_version = self.universe.world_version
            self.invalidate()

    def invalidate(self):
        """world_version 变化后：全部变体与走廊网格标脏（惰性重算）。"""
        self._grid_cache.clear()
        self._local_cache.clear()
        # 正在构建的变体基于旧地形/塔格，直接丢弃；出兵门会重新入队
        self._pending.clear()
        self._pending_order.clear()
        self._pending_since.clear()
        for key, entry in self.variants.items():
            entry["version"] = -1

    def _corridor_half_width(self, sx, sz, bx, bz, detour_tolerance):
        L = math.hypot(bx - sx, bz - sz)
        r = max(1.0, float(detour_tolerance))
        half = 4 + int(math.ceil(L * math.sqrt(max(0.0, r * r - 1.0)) / 3.0))
        return max(3, min(config.PATH_CORRIDOR_MAX_HALF, half))

    def _get_grid(self, sid: int, half: int):
        """取 (sid, half) 走廊网格，缺失则构建。

        half 由调用方按该类型的 detour_tolerance 预先算好——不同类型
        各用自己的走廊宽度，不能互相覆盖（曾因按 sid 缓存导致 tank
        被先算的 regular 窄走廊顶掉唯一陆路）。
        """
        key = (sid, half)
        grid = self._grid_cache.get(key)
        if grid is not None:
            return grid
        sp = self.universe.spawners.get(sid)
        if sp is None:
            return None
        u = self.universe
        grid = CorridorGrid(u, sp.x, sp.z, u.base_x, u.base_z, half)
        self._grid_cache[key] = grid
        # FIFO 有界（history#D1b 放宽走廊后同一点会缓存多个宽度，防内存膨胀）
        while len(self._grid_cache) > config.PATH_GRID_CACHE_MAX:
            oldest = next(iter(self._grid_cache))
            if oldest == key:
                break
            del self._grid_cache[oldest]
        return grid

    # ─── 冷变体增量构建（侦察期预构建） ──────────────────────

    def variants_ready(self, sid: int, type_name: str) -> bool:
        """该 (刷怪点×类型) 是否已有当前版本的变体缓存。"""
        entry = self.variants.get((sid, type_name))
        return (entry is not None
                and entry["version"] == self.universe.world_version)

    def is_pending(self, sid: int, type_name: str) -> bool:
        """该 (刷怪点×类型) 是否有排队中/构建中的增量任务。

        对外只读入口：出兵门（WavesService）用它决定"等构建"还是"按旧语义
        同步补算"，避免外部直接读 `_pending`（跨对象私有访问，且会随内部
        队列结构变化而静默失效）。
        """
        return (sid, type_name) in self._pending

    def prewarm_grid(self, sid: int, type_name: str) -> None:
        """预构建走廊网格（读档期调用，把 ~40ms 网格构建移出游戏帧）。

        只填 _grid_cache；后续 _VariantBuild.prep 命中缓存，prep 阶段变快。
        网格是纯地形/种子函数，预构建不改变任何路径结果。
        """
        if self.variants_ready(sid, type_name):
            return
        self._prepare_corridor(sid, type_name)

    def prewarm_capacity_left(self) -> int:
        """预构建还能再放入多少张网格而不触发 _get_grid 的 FIFO 淘汰。

        读档预热按此上限截断：超过 PATH_GRID_CACHE_MAX 时继续预构建会把
        先建好的网格顶掉——加载期成本照付，先激活的刷怪点仍要在帧内重建
        （history#R14-prewarm）。
        """
        return max(0, config.PATH_GRID_CACHE_MAX - len(self._grid_cache))

    def request_variants(self, sid: int, type_name: str) -> None:
        """请求在后台（每帧 pump 预算内）构建该组合的变体。

        幂等；已有当前版本缓存/已在队列中则忽略。侦察开始时调用，
        把原本首次出兵时的同步硬算摊到侦察往返的多个帧里。
        """
        if not config.PATH_BUILD_INCREMENTAL:
            return
        key = (sid, type_name)
        if key in self._pending or self.variants_ready(sid, type_name):
            return
        if sid not in self.universe.spawners:
            return
        self._pending[key] = _VariantBuild(self, sid, type_name)
        self._pending_order.append(key)
        self._pending_since[key] = time.perf_counter()

    def build_wait_seconds(self, sid: int, type_name: str) -> float:
        """该组合已等待构建的秒数（未入队返回 0）。"""
        since = self._pending_since.get((sid, type_name))
        if since is None:
            return 0.0
        return time.perf_counter() - since

    def pump(self, budget_ms=None) -> int:
        """在预算内推进待构建变体；返回推进的阶段/切片次数。

        由 Game.end_frame 每渲染帧调用一次（history#R14-pump：不能放在模拟
        帧首，否则 6–8× 倍速单渲染帧 8 步会把 3ms 预算放大成 ~24ms）。
        单个阶段（走廊网格/代价画像/A* 切片）是原子的；通常几个帧内完成，
        不阻塞出兵（出兵门等待就绪）。
        """
        if not config.PATH_BUILD_INCREMENTAL or not self._pending:
            return 0
        if budget_ms is None:
            budget_ms = config.PATH_BUILD_BUDGET_MS
        deadline = time.perf_counter() + max(0.0, budget_ms) / 1000.0
        advanced = 0
        for key in list(self._pending_order):
            build = self._pending.get(key)
            if build is None:
                continue
            while not build.done:
                build.step(config.PATH_BUILD_NODE_CAP)
                advanced += 1
                if time.perf_counter() >= deadline:
                    break
            if build.done:
                self.variants[key] = {"version": build.version,
                                      "paths": build.paths}
                self._pending.pop(key, None)
                self._pending_since.pop(key, None)
                self._rebuild_path_cells()
            if time.perf_counter() >= deadline:
                break
        if self._pending_order:
            self._pending_order = [k for k in self._pending_order
                                   if k in self._pending]
        return advanced

    def force_build(self, sid: int, type_name: str) -> list:
        """同步构建（等待超时兜底）：行为与旧 get_variants 冷启动一致。"""
        key = (sid, type_name)
        build = self._pending.pop(key, None)
        if build is None:
            build = _VariantBuild(self, sid, type_name)
        while not build.done:
            build.step(None)
        self.variants[key] = {"version": build.version,
                              "paths": build.paths}
        self._pending_since.pop(key, None)
        if self._pending_order:
            self._pending_order = [k for k in self._pending_order
                                   if k in self._pending]
        self._rebuild_path_cells()
        return build.paths

    def get_variants(self, sid: int, type_name: str) -> list:
        """取该刷怪点×类型的路径变体（过期则预算内重算）。

        返回可能为 stale 列表或空（调用方兜底）。仅当该键从未计算过时
        才同步补算（保证出生有路）；失败结果同样缓存到当前版本，
        避免无解场景每帧重跑 A*。
        """
        key = (sid, type_name)
        version = self.universe.world_version
        entry = self.variants.get(key)
        if entry is not None and entry["version"] == version:
            return entry["paths"]
        if entry is None and key in self._pending:
            # 侦察期增量构建中：不要同步硬算（会把构建预算打回卡顿）。
            # 出兵侧由 WavesService 的就绪门等待；其他调用方按空结果兜底。
            return []
        # 硬组合（升级阶梯才有路的组合）版本变化时不立即重建：它们每次
        # 重算都要跑秒级阶梯 A*，而挖掘频繁的世界（敌人自己挖台阶）每个
        # 挖掘会话都会 bump 版本，逐 bump 重算会把帧时间吃光（坑底/高山
        # 世界的仿真因此慢到不可用）。沿用旧变体，直到首段不可走
        # （_request_repath 里 _approach_ok 失败 → rebuild_key 强制重算）
        # 或停滞看门狗介入（局部优先）。普通组合保持原有"版本变化即重算"。
        if (entry is not None and entry["paths"]
                and key in self._pref_half):
            return entry["paths"]
        if self._budget > 0:
            self._budget -= 1
            paths = self._build_variants(sid, type_name)
            self.variants[key] = {"version": version, "paths": paths}
            # 变体已写回缓存，此时重建路径格集合才包含本次路线（history#BUG-110）
            self._rebuild_path_cells()
            return paths
        if entry is not None:
            return entry["paths"]  # stale 或上次失败的空结果，敌人稍后重估
        # 从未有路径：同步补算（出生必须有路）
        paths = self._build_variants(sid, type_name)
        self.variants[key] = {"version": version, "paths": paths}
        # 同步补算分支同样写回后再重建（history#BUG-110）
        self._rebuild_path_cells()
        return paths

    def _rebuild_path_cells(self):
        """按当前存活路线整体重建 u._path_cells（BUG-110）。

        原实现在 _build_variants 循环内重建，但那时本次刚算出的变体尚未写回
        self.variants（get_variants/rebuild_key 在调用返回后才赋值），且
        enemy_paths 也不含变体路线——结果路径格集合里只有上一版本的陈旧格、
        缺本次路线的格子，道具/物品避让会躲开旧路却正好压在新路上（BUG-055
        想消除的缺陷以另一种形式复现）。改为在变体写回缓存后统一调用本方法：
        清空后从 enemy_paths 各点 + self.variants 全部路线重新收集，成为
        唯一事实来源。
        """
        u = self.universe
        fresh = set()
        for route in u.enemy_paths.values():
            fresh.update((math.floor(x), math.floor(z))
                         for x, _y, z in route.points)
        for entry in self.variants.values():
            for variant in entry.get("paths") or []:
                fresh.update((math.floor(x), math.floor(z))
                             for x, _y, z in variant.points)
        u.reset_path_cells(fresh)

    def _prepare_corridor(self, sid, type_name):
        """解析刷怪点/类型、选基础走廊半宽并取网格；不可达返回 None。

        返回 (u, grid, start, goal)；刷怪点缺失/网格构建失败/起终点格
        非陆地均返回 None（与原早退语义一致）。
        """
        u = self.universe
        sp = u.spawners.get(sid)
        if sp is None:
            return None
        pers = gamedata.ENEMY_PERSONALITIES.get(
            type_name, gamedata.ENEMY_PERSONALITIES["regular"])
        detour = pers.get("detour_tolerance", 1.5)
        half = self._corridor_half_width(sp.x, sp.z, u.base_x, u.base_z,
                                         detour)
        grid = self._get_grid(sid, half)
        if grid is None:
            return None
        start = (sp.x, sp.z)
        goal = (u.base_x, u.base_z)
        if not grid.land.ravel()[grid.idx(*goal)]:
            # 大本营格必须可走（正常世界生成保证），保险兜底
            return None
        if not grid.land.ravel()[grid.idx(*start)]:
            return None
        return u, grid, start, goal

    def _retry_siege(self, type_name, u, grid, rng, divert, start, goal):
        """常规失败 → 攻城模式重试（塔格零代价，穿塔自动触发攻击）。"""
        siege_profile = CostProfile(
            type_name, u.weather, grid,
            tower_cells=u.tower_cells,
            wall_cells=u.wall_cells,
            occupancy=self.occupancy,
            divert=divert,
            variant_rng=rng, siege=True)
        siege_profile.build_time1()
        return astar(grid, siege_profile, start, goal,
                     node_budget=config.PATH_ASTAR_NODE_BUDGET * 2)

    def _escalate_corridor(self, sid, type_name, u, grid, rng, divert,
                           start, goal):
        """攻城仍无解 → 走廊升级阶梯逐级放宽重试（D1b）。

        返回 (cells, grid, widened)：成功时 grid 为放宽后走廊、widened=True
        并记录记忆宽度；全部失败返回 (None, 原 grid, False)。
        """
        # 实测（反向 BFS 穷举交叉验证）seed3091 有 23 个组合
        # 地形可达却被判"无解"，逐项放宽实验证明瓶颈是走廊半宽
        # 与节点预算两者（half=160 需 9.6 万展开、360 需 36 万，
        # 见 _probe_escalation_need.py 与 config 阶梯注释）。
        # detour_tolerance 是代价偏好，硬无路时放宽优先于让
        # 敌人退回不懂地形的 legacy 路径。深层升级仅在本版本
        # 首次构建时发生，结果随变体缓存复用。
        # 性能：记住该 (sid,type) 上次成功的最小半宽（_pref_half），
        # 地形版本变化后优先按它重试——挖掘频繁的世界里阶梯全量
        # 重跑是秒级开销（坑底世界每次 bump 都会重算），命中
        # 记忆宽度可把多次尝试压成一次。记忆宽度失败再走全阶梯。
        ladder = list(config.PATH_CORRIDOR_ESCALATION)
        pref = self._pref_half.get((sid, type_name))
        if pref is not None:
            ladder.sort(key=lambda hb: 0 if hb[0] == pref else 1
                        if hb[0] < pref else 2)
        for esc_half, esc_budget in ladder:
            if esc_half <= grid.half_width:
                continue
            wide_grid = self._get_grid(sid, esc_half)
            if wide_grid is None or wide_grid is grid:
                continue
            wide_profile = CostProfile(
                type_name, u.weather, wide_grid,
                tower_cells=u.tower_cells,
                wall_cells=u.wall_cells,
                occupancy=self.occupancy,
                divert=divert,
                variant_rng=rng, siege=True)
            wide_profile.build_time1()
            cells = astar(wide_grid, wide_profile, start, goal,
                          node_budget=esc_budget)
            if cells is not None:
                self.widened.add((sid, type_name))
                self._pref_half[(sid, type_name)] = esc_half
                return cells, wide_grid, True
        return None, grid, False

    def _assemble_variant(self, sid, type_name, u, grid, cells, profile, k):
        """校验禁挖边 → 平滑 → 构建 PathData；触发禁挖边返回 None（调用方 break）。"""
        dig_cells = self._extract_dig_cells(grid, cells, profile.climb_pass)
        if self._has_forbidden_dig_edge(grid, cells, profile.climb_pass):
            # history#BUG-101 规划一致性防线：A* 理论上不可能产出"挖进禁挖区"
            # 的边，此处若触发说明规划/运行时守卫脱节——弃用该变体。
            log.warning("[pathfinding] 警告: %s@sid=%s 规划含禁挖区"
                        "挖掘边，变体 %s 已弃用（version=%s）",
                        type_name, sid, k, u.world_version)
            return None
        pts = smooth_cells(grid, cells, profile.climb_pass,
                           profile.fall_limit, u.tower_cells, u.wall_cells)
        if len(pts) < 2:
            pts = tuple(
                (x + 0.5, float(grid.heights.ravel()[grid.idx(x, z)]) + 1.0,
                 z + 0.5) for x, z in cells)
        slope_sum = sum(abs(pts[i + 1][1] - pts[i][1])
                        for i in range(len(pts) - 1))
        return PathData(pts, len(pts), slope_sum / max(1, len(pts) - 1),
                        frozenset(dig_cells))

    def _build_variants(self, sid, type_name) -> list:
        """同步构建（旧入口兼容）：内部走 _VariantBuild 状态机一次跑完。"""
        build = _VariantBuild(self, sid, type_name)
        while not build.done:
            build.step(None)
        return build.paths

    def _log_path_failure(self, sid, type_name):
        """完全无解时告警一次（同版本不重复）。敌人将退回 legacy 路径。"""
        v = self.universe.world_version
        if self._fail_logged.get((sid, type_name)) == v:
            return
        self._fail_logged[(sid, type_name)] = v
        sp = self.universe.spawners.get(sid)
        log.warning("[pathfinding] 无解: seed=%s sid=%s(%s,%s) "
                    "类型=%s version=%s（升级走廊仍不可达，疑似孤岛刷怪点）",
                    self.universe.seed, sid,
                    sp.x if sp else "?", sp.z if sp else "?",
                    type_name, v)

    @staticmethod
    def _extract_dig_cells(grid, cells, climb_pass) -> set:
        """相邻格上行超过通行上限的目标格 = 需要挖掘的格。

        BUG-101 一致化：跳过禁挖区（大本营 5×5）内的格。A* 主循环本身就
        不产生"挖进禁挖区"的边（no_dig_mask，见 astar），这里是防御性兜底，
        保证 dig_cells（渲染挖掘标记 / 道具避让用）永远不把禁挖格标成待挖。
        D2 同理跳过会触发平台守卫的格（astar 已禁行，这里保证标记一致）。
        """
        heights = grid.heights.ravel()
        ndm = grid.no_dig_mask.ravel()
        dfl = grid.dig_floor.ravel()
        digs = set()
        for i in range(len(cells) - 1):
            x0, z0 = cells[i]
            x1, z1 = cells[i + 1]
            h0 = heights[grid.idx(x0, z0)]
            h1 = heights[grid.idx(x1, z1)]
            if h1 - h0 > climb_pass:
                i1 = grid.idx(x1, z1)
                if i1 >= 0 and ndm[i1]:
                    continue
                if i1 >= 0 and dfl[i1] >= 0 and h0 + 1 < dfl[i1]:
                    continue
                digs.add((x1, z1))
        return digs

    @staticmethod
    def _has_forbidden_dig_edge(grid, cells, climb_pass) -> bool:
        """规划出的路线是否包含"挖到拒挖列"的边（理论上不应发生）。

        BUG-101：A* 主循环对所有上行超限边检查 dig 约束并拒绝——
          1. 挖进大本营 5×5 禁挖区（no_dig_mask）；
          2. 目标格非陆地/海洋柱（land 掩码直接排除该格）。
        D2：平台守卫区内会破坏回环台阶的开挖（astar 的 dig_floor 检查）。
        此检查是规划层的一致性断言：一旦出现，说明规划与运行时
        的守卫（dig_block_id / enemy_dig_refused）脱节，该变体必须作废
        而不是下发（否则敌人会走到"需要挖的经过那里，然后挖不动"的死路）。
        """
        heights = grid.heights.ravel()
        land = grid.land.ravel()
        ndm = grid.no_dig_mask.ravel()
        dfl = grid.dig_floor.ravel()
        for i in range(len(cells) - 1):
            x0, z0 = cells[i]
            x1, z1 = cells[i + 1]
            i1 = grid.idx(x1, z1)
            if i1 < 0 or not land[i1]:
                continue
            h0 = heights[grid.idx(x0, z0)]
            h1 = heights[i1]
            if h1 - h0 <= climb_pass:
                continue   # 不是挖掘边
            # history#D2 断言：平台区开挖会把敌人锁在平台边缘
            if dfl[i1] >= 0 and h0 + 1 < dfl[i1]:
                return True
            # history#BUG-101 断言：挖进大本营 5×5 禁挖区
            if ndm[i1]:
                return True
        return False

    def render_paths(self) -> dict:
        """渲染用：{(sid, type_name, idx): PathData}（仅缓存中的变体）。"""
        out = {}
        for (sid, type_name), entry in self.variants.items():
            if not entry["paths"]:
                continue
            for i, pd in enumerate(entry["paths"]):
                out[(sid, type_name, i)] = pd
        return out

    def rebuild_key(self, sid: int, type_name: str) -> list:
        """强制同步重算该 (sid, type) 的全部变体并覆盖缓存，返回新列表。

        BUG-103：敌人重寻路时若缓存变体"首段全部不可走"（通常是历史版本
        记账漏洞：mark_passage 改低列顶未 bump world_version，缓存路径
        过期却仍被视为当前版本），需要跳过缓存/预算直接按当前地形重算，
        用新路线判断敌人能否继续走；重算结果同样缓存（含无解）。
        """
        version = self.universe.world_version
        paths = self._build_variants(sid, type_name)
        self.variants[(sid, type_name)] = {"version": version, "paths": paths}
        # 强制重算已写回缓存，重建路径格集合（history#BUG-110）
        self._rebuild_path_cells()
        return paths

    # ─── 局部重规划（history#D3：从敌人当前格而非刷怪点出发） ──────────

    def plan_from(self, start, type_name: str):
        """从任意世界格规划到大本营的局部路径（D2/D3 卡死自救）。

        与 _build_variants 的区别：起点是敌人当前格而非刷怪点，结果不进
        变体缓存、不影响变体分流；按 ((起点格, 类型), 版本) 小缓存去重
        （同一敌人看门狗重试不会重复跑 A*）。

        背景：spawner 侧路线的首段接入检查（_approach_ok）从敌人当前位置
        出发，一旦敌人已挖到平台边缘/半山腰，所有"从刷怪点出发"的路线都
        无法就近接入 → 旧实现直接清路径原地等待。实测证明该局面下从脚下
        出发局部必有路（seed3091 (-3,-1)、seed79 (0,3) 均为 5 格路）。

        返回 PathData 或 None（无解）。失败结果同样入缓存（同版本不重算）。
        """
        u = self.universe
        sx, sz = start
        gx, gz = u.base_x, u.base_z
        key = ((sx, sz), type_name)
        hit = self._local_cache.get(key)
        if hit is not None and hit[0] == u.world_version:
            return hit[1]

        path = None
        if (sx, sz) != (gx, gz):
            L = math.hypot(gx - sx, gz - sz)
            base_half = max(4, min(config.PATH_LOCAL_CORRIDOR_MAX,
                                   8 + int(L * 0.6)))
            # 局部规划同样逐级放宽：实测 seed148 坑底 tank 从 (54,20) 回
            # 基地需 half=160（绕坑壁 353 格），基础半宽无解。
            attempts = [(base_half, config.PATH_ASTAR_NODE_BUDGET)]
            for esc_half, esc_budget in config.PATH_LOCAL_ESCALATION:
                if esc_half > base_half:
                    attempts.append((esc_half, esc_budget))
            for half, budget in attempts:
                grid = CorridorGrid(u, sx, sz, gx, gz, half)
                start_i = grid.idx(sx, sz)
                goal_i = grid.idx(gx, gz)
                land = grid.land.ravel()
                if not (start_i >= 0 and goal_i >= 0
                        and land[start_i] and land[goal_i]):
                    continue
                profile = CostProfile(
                    type_name, u.weather, grid,
                    tower_cells=u.tower_cells,
                    wall_cells=u.wall_cells,
                    occupancy=self.occupancy)
                profile.build_time1()
                cells = astar(grid, profile, (sx, sz), (gx, gz),
                              node_budget=budget)
                if cells is None:
                    # 攻城重试（塔/墙零代价），与 _build_variants 同款回退
                    siege_profile = CostProfile(
                        type_name, u.weather, grid,
                        tower_cells=u.tower_cells,
                        wall_cells=u.wall_cells,
                        occupancy=self.occupancy, siege=True)
                    siege_profile.build_time1()
                    cells = astar(grid, siege_profile, (sx, sz), (gx, gz),
                                  node_budget=budget * 2)
                if cells is None or self._has_forbidden_dig_edge(
                        grid, cells, profile.climb_pass):
                    continue
                pts = smooth_cells(grid, cells, profile.climb_pass,
                                   profile.fall_limit,
                                   u.tower_cells, u.wall_cells)
                if len(pts) < 2:
                    pts = tuple(
                        (x + 0.5,
                         float(grid.heights.ravel()[grid.idx(x, z)]) + 1.0,
                         z + 0.5) for x, z in cells)
                slope_sum = sum(abs(pts[i + 1][1] - pts[i][1])
                                for i in range(len(pts) - 1))
                path = PathData(pts, len(pts),
                                slope_sum / max(1, len(pts) - 1),
                                frozenset(self._extract_dig_cells(
                                    grid, cells, profile.climb_pass)))
                break

        # 入缓存（有界 FIFO；含 None 失败结果，同版本不重算）
        if len(self._local_cache) >= config.PATH_LOCAL_GRID_CACHE_MAX:
            self._local_cache.pop(next(iter(self._local_cache)))
        self._local_cache[key] = (u.world_version, path)
        return path

    # ─── history#L0 可达性判定（供 Game 守卫/UI/诊断共用） ─────────────

    def reachability(self, sid: int, type_name: str) -> bool:
        """该 (刷怪点×类型) 当前是否可达大本营（与出兵判定同一口径）。

        结果与变体缓存同版本：有缓存直接查，无缓存触发补算（受每帧预算
        约束，预算耗尽返回上次已知值——Game 守卫调用频率低，通常立即补上）。
        """
        entry = self.variants.get((sid, type_name))
        version = self.universe.world_version
        if entry is not None and entry["version"] == version:
            return bool(entry["paths"])
        if entry is None and (sid, type_name) in self._pending:
            # 增量构建中：不提前标 blocked（出兵门会等就绪再判定）
            return True
        if entry is not None and self._budget <= 0:
            return bool(entry["paths"])  # 预算耗尽：先按上次结果（帧内稍后再算）
        paths = self.get_variants(sid, type_name)
        return bool(paths)

    def blocked_types(self, sid: int) -> list:
        """该刷怪点当前不可达的类型列表（UI/诊断用）。"""
        u = self.universe
        if sid not in u.spawners:
            return []
        return [t for t in gamedata.ENEMY_PERSONALITIES
                if not self.reachability(sid, t)]