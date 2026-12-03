"""worldgen.py - 世界生成/道具/天气逻辑（3.6，7.3.2 函数化）。

原为 world.py 的 Universe 纯查询、刷怪材料化、路径走查、道具散布与天气
逻辑（WorldGen 类），7.3.2 函数化为模块级函数：首参 `u` 即 Universe 实例，
`u.X` 即旧的 `self.X`（属性代理语义等价）。Universe 保留一行委托
（world.py，7.5 删）。
"""

import math
import random
import zlib
import config
import gamedata
from sim.world.biomes import BIOMES, biome_mask_chain
from blocks import BLOCK_NAME
from sim.world.chunk import (natural_height, base_center_height,
                             base_island_radius, base_island_is_ocean,
                             temperature_spatial, snow_cover_at,
                             river_flow_at, tree_jitter)
from sim.world.noise import fbm_levels_2d
from sim.world.paths import Spawner, PathData, _make_path_data
from sim.world.props import Prop


# ─── terrain ──

def _surface_height_pure(u, x: int, z: int) -> int:
    """纯噪声地表高度（与 chunk.get_surface_height 完全一致，不加载区块）。"""
    h = _get_height_with_base_override(u, x, z)
    # 夹到最高有效格 height-1：h 饱和到 1.0 时 int(h*height)==height 越界，
    # 而 chunk._generate 已把 surface_y 夹到 height-1（history#BUG-019），否则纯查询
    # 比渲染列顶高 1 格（history#BUG-113）。max(0,…) 兜底防负高度。
    return max(0, min(int(h * u.height), u.height - 1))

def _is_land_pure(u, x: int, z: int) -> bool:
    """纯噪声陆地判定：h ≥ OCEAN_H 且非内陆水（河/湖）——建造/刷怪/道具
    与"不可筑于任何水中"（B7 语义）同口径，不加载区块。

    旧值 h>=0.20 已废弃（chunk.py 注释明言 0.20 是废弃值），沿岸
    [OCEAN_H, 0.20) 的格渲染为陆地却不能被挖/放塔/刷怪，故对齐到 OCEAN_H。
    B6+B7 水系后（2026-11-23）：干地上的河线核格/湖池同样非陆地
    （水柱 = 不可筑；浅水仍可涉，见 _is_walkable_pure）。
    """
    if _get_height_with_base_override(u, x, z) < config.OCEAN_H:
        return False
    return not _inland_water_pure(u, x, z)

def _biome_pure(u, x: int, z: int) -> str:
    """纯噪声群系判定（镜像 chunk._generate 的掩码链，不加载区块）。

    后写的掩码覆盖先写的；森林带 temp/海拔界限（BUG-125），不再覆盖
    雪山/苔原/山地，逐级 if 复刻该语义。
    """
    key = (x, z)
    cached = u._biome_cache.get(key)
    if cached is not None:
        return cached[0]
    biome, _ = _biome_and_block_pure(u, x, z)
    return biome

def _surface_block_pure(u, x: int, z: int) -> str:
    """纯噪声表面方块名（草/沙/雪/石…，含雪盖与低地沙规则）。"""
    key = (x, z)
    cached = u._biome_cache.get(key)
    if cached is not None:
        return cached[1]
    _, block = _biome_and_block_pure(u, x, z)
    return block

def _biome_and_block_pure(u, x: int, z: int) -> tuple:
    """一次算出 (群系, 表面方块名) 并写入缓存。"""
    key = (x, z)
    h = _get_height_with_base_override(u, x, z)
    altitude = h * u.height
    temp = (temperature_spatial(x, z, u.seed, u.base_temperature)
        - altitude * config.TEMPERATURE_LAPSE_RATE)
    m_cfg = config.NOISE_CFG["moisture"]
    moisture = fbm_levels_2d(x, z, u.seed + m_cfg.get("base_seed", 0),
                             m_cfg["levels"])
    # 基地范围内湿度同样被填平（与 chunk._generate 一致；半径同 base_island_
    # radius —— 海洋种子基地岛放大后湿度也跟随填平，否则岛心湿度与 chunk 不一致）
    if math.hypot(x - u.base_x, z - u.base_z) < base_island_radius(
            u.base_x, u.base_z, u.seed):
        moisture = fbm_levels_2d(u.base_x, u.base_z,
                                 u.seed + m_cfg.get("base_seed", 0),
                                 m_cfg["levels"])
    # 群系：单一事实来源 biomes.biome_mask_chain（与 chunk._generate /
    # ui_minimap / pathfinding 一致，覆盖顺序即后者覆盖前者）。
    # 林线软边（C14 补）：森林海拔上界打毛（±TREE_JITTER_BLOCKS 格）。
    biome = None
    for mask, biome_name in biome_mask_chain(h, altitude, temp, moisture,
                                             u.height,
                                             forest_jitter=tree_jitter(
                                                 x, z, u.seed)):
        if mask:
            biome = biome_name
    if biome is None:
        biome = "plains"
    # 表面方块：海洋柱为沙；其余按群系映射 + 雪盖 + 低地草→沙
    if h < config.OCEAN_H:
        block = "sand"
    else:
        biome_def = BIOMES.get(biome, BIOMES["plains"])
        block = BLOCK_NAME.get(biome_def.surface_block, "dirt")
        # 夹到 [0, height-1]：altitude=h*height 在 h 饱和 ≥1.0 时越界（==height），
        # 与 _surface_height_pure / chunk 渲染列顶（夹到 height-1）错位 1 格，
        # 雪盖判定因此用越界高度。h<1.0 时夹取无效果（陆地行为不变）。
        surface_y = max(0, min(int(altitude), u.height - 1))
        if snow_cover_at(surface_y, temp, x, z, u.seed, u.height):
            block = "snow"
        if h < 0.25 and block == "grass":
            block = "sand"
    # 内陆水（河/湖）柱床面涂沙（与 chunk._surface_layers 的 inland 覆盖同口径）
    if block != "sand" and _inland_water_pure(u, x, z):
        block = "sand"
    if len(u._biome_cache) >= u._biome_cache_max:
        u._biome_cache.pop(next(iter(u._biome_cache)))
    u._biome_cache[key] = (biome, block)
    return biome, block

def _get_height_normalized(u, x: int, z: int) -> float:
    """获取归一化自然高度 [0, 1]（无大本营平整）。

    实现见 chunk.natural_height —— chunk 表面与纯噪声查询共用同一公式，
    刷怪点与路径的 Y 锚定因此不会错位。
    """
    return natural_height(x, z, u.seed)

def _get_height_with_base_override(u, x: int, z: int) -> float:
    """归一化高度（含大本营区域平整），与 chunk 完全一致，不加载区块。

    chunk 在 base_island_radius 内取"周围自然高度的平均值"填满该区域
    （不强制海拔、不设下限；海洋种子该半径放大到 BASE_ISLAND_RADIUS 且高度
    垫成陆地，见 chunk.base_center_height），_surface_height_pure /
    _is_land_pure 必须复用此逻辑。
    """
    key = (x, z)
    cached = u._height_cache.get(key)
    if cached is not None:
        return cached
    dist_to_base = math.sqrt((x - u.base_x) ** 2
                             + (z - u.base_z) ** 2)
    if dist_to_base < base_island_radius(u.base_x, u.base_z, u.seed):
        h = base_center_height(u.base_x, u.base_z, u.seed)
    else:
        h = natural_height(x, z, u.seed)
    u._height_cache[key] = h
    if len(u._height_cache) > u._height_cache_max:
        u._height_cache.pop(next(iter(u._height_cache)))
    return h

def _mark_chunks_dirty(u, x: int, z: int) -> None:
    """标脏受影响区块（列在边界时邻块的面剔除也受影响）。"""
    cs = config.CHUNK_SIZE
    cx = x // cs
    cz = z // cs
    dirty = {(cx, cz)}
    lx = x - cx * cs
    lz = z - cz * cs
    if lx == 0:
        dirty.add((cx - 1, cz))
    elif lx == cs - 1:
        dirty.add((cx + 1, cz))
    if lz == 0:
        dirty.add((cx, cz - 1))
    elif lz == cs - 1:
        dirty.add((cx, cz + 1))
    if len(dirty) > 1:
        for dx in (-1, 1):
            for dz in (-1, 1):
                if ((dx < 0 and lx == 0) or (dx > 0 and lx == cs - 1)) \
                        and ((dz < 0 and lz == 0) or (dz > 0 and lz == cs - 1)):
                    dirty.add((cx + dx, cz + dz))
    u.dirty_chunks.update(dirty)

# ─── spawner/path ──

def _spawner_id_for(gx: int, gz: int) -> int:
    """粗格坐标 → 确定性刷怪点 id（稳定、与材料化顺序无关）。

    两个 16 位定宽字段 (gx&0xFFFF)<<16 | (gz&0xFFFF)：原 base-65536 编码
    (gx+32768)*65536+(gz+32768) 的低位 (gz+32768) 会溢出到高位，使
    |gz|>=32768 的相异粗格碰撞、刷怪点被静默丢弃（BUG-098）；定宽掩码对
    任意 65536×65536 窗口单射，远超可达网格。
    """
    return ((gx & 0xFFFF) << 16) | (gz & 0xFFFF)

def _spawner_roll(u, gx: int, gz: int) -> bool:
    """粗格 (gx,gz) 是否产生刷怪点。纯函数，与扫描顺序无关。

    掷骰用独立 Random(zlib.crc32("seed|gx|gz"))，确保每个粗格独立确定。
    命中密度 + 中心格陆地 + 3×3 多数陆地（防 1 格小岛）。
    """
    cell_rng = random.Random(
        zlib.crc32(f"{u.seed}|{gx}|{gz}".encode("utf-8")))
    if cell_rng.random() >= gamedata.DISTRIBUTION_CFG["density"]:
        return False
    # 粗格中心世界坐标
    cx = gx * gamedata.SPAWNER_GRID
    cz = gz * gamedata.SPAWNER_GRID
    # 排除大本营所在粗格：基地恒为平整陆地，否则会生成退化路径的
    # 刷怪点在 (0,0)，敌人出生即抵达营地。
    if math.hypot(cx - u.base_x, cz - u.base_z) < gamedata.SPAWNER_GRID:
        return False
    if not _is_land_pure(u, cx, cz):
        return False
    # 3×3 多数陆地
    land_count = 0
    for dx in (-1, 0, 1):
        for dz in (-1, 0, 1):
            if _is_land_pure(u, cx + dx, cz + dz):
                land_count += 1
    return land_count >= 5

def _materialize_spawner_at_coarse(u, gx: int, gz: int) -> bool:
    """在粗格 (gx,gz) 材料化刷怪点（若未材料化）。返回是否新增。"""
    sid = _spawner_id_for(gx, gz)
    if sid in u.spawners:
        return False
    # 粗格中心
    sx = gx * gamedata.SPAWNER_GRID
    sz = gz * gamedata.SPAWNER_GRID
    # 保险：排除大本营所在粗格（防绕过 _spawner_roll 直接材料化）
    if math.hypot(sx - u.base_x, sz - u.base_z) < gamedata.SPAWNER_GRID:
        return False
    # 保险：确保落在可站立陆地（中心格已验证，但再保险一次）
    if not _is_land_pure(u, sx, sz):
        return False
    # 列顶用统一地表查询入口（覆盖层感知），随挖掘/垫高更新；
    # 原取纯噪声快照 _surface_height_pure，挖低刷怪点下方后侦察怪/标记
    # 的 Y 会陈旧（history#BUG-099）。
    surface_y = u.surface_height_at(sx, sz)
    # biome 从 chunk 取（材料化时 chunk 已加载），若未加载则用 "plains"
    chunk_key = (sx // config.CHUNK_SIZE, sz // config.CHUNK_SIZE)
    chunk = u.chunks.get(chunk_key)
    if chunk:
        lx = sx - chunk_key[0] * config.CHUNK_SIZE
        lz = sz - chunk_key[1] * config.CHUNK_SIZE
        biome = chunk.get_biome(lx, lz)
    else:
        # chunk 未加载（Universe.__init__ 材料化基地刷怪点时 chunks 为空、
        # 存档重材料化远处 dormant 刷怪点）时用纯噪声群系查询兜底，
        # 而非硬编码 "plains"，否则 kind 被锁成 standard（history#BUG-100）。
        # _biome_pure 不依赖已加载区块，早于区块生成也安全。
        biome = _biome_pure(u, sx, sz)
    # 刷怪点种类：由生物群系决定（data/spawners.json）
    kind = gamedata.spawner_kind_for(biome)
    u.spawners[sid] = Spawner(
        id=sid, x=sx, z=sz, surface_y=surface_y, biome=biome, kind=kind)
    return True

def _materialize_base_spawners(u) -> list:
    """开局材料化基地周边刷怪点，返回清醒 id 列表（最近 awake_count 个）。"""
    u.spawners.clear()
    u.enemy_paths.clear()
    u._path_cells.clear()
    u._materialized_coarse.clear()

    dist = gamedata.DISTRIBUTION_CFG
    grid = dist["grid"]
    r = dist["base_materialize_radius"]
    # 基地所在的粗格中心半径（粗格索引）
    bgx = u.base_x // grid
    bgz = u.base_z // grid
    r_gx = int(r / grid) + 1
    for gx in range(bgx - r_gx, bgx + r_gx + 1):
        for gz in range(bgz - r_gx, bgz + r_gx + 1):
            if (gx, gz) in u._materialized_coarse:
                continue
            if _spawner_roll(u, gx, gz):
                u._materialized_coarse.add((gx, gz))
                _materialize_spawner_at_coarse(u, gx, gz)

    # 基地岛种子保底：密度掷骰全落空（岛内粗格没掷中、掷中的全在岛外海里）
    # 时补 ≥2 个刷怪点，保证开局可玩。陆地/深洋种子 spawners 非空，恒为 no-op。
    _ensure_min_base_spawners(u)

    # 按距大本营升序排序，取前 awake_count 个清醒
    sorted_ids = sorted(
        u.spawners.keys(),
        key=lambda sid: (
            u.spawners[sid].x - u.base_x) ** 2
            + (u.spawners[sid].z - u.base_z) ** 2)
    awake = sorted_ids[:dist.get("awake_count", 3)]
    return awake

def _ensure_min_base_spawners(u, min_count: int = 2) -> int:
    """基地岛种子刷怪点保底（O1-02 跟进）：材料化后为 0 时强制补点。

    仅当 (a) 常规密度掷骰扫描后 u.spawners 为空，且 (b) 大本营是基地岛种子
    （base_island_is_ocean，含 N2-01 深洋与 O1-02 碎岸兜底翻的岛）时触发。
    陆地种子永不触发（base_island_is_ocean 为 False）；深洋种子本就 spawners>0
    也永不触发——二者行为逐位不变。

    根因：基地岛半径 BASE_ISLAND_RADIUS=72 内的粗格（中心距 base
    18/36/51/72…）全是陆地，但 _spawner_roll 还要过 6% density 掷骰；seed 68
    恰好岛内所有粗格都没掷中，而掷中的 4 个粗格全在 72 岛外的海里（中心距
    76~141、3×3 邻域 land=0）→ 0 刷怪点。此保底跳过 density，在基地岛陆地
    范围内按距 base 升序确定性补 min_count 个刷怪点（仍走
    _materialize_spawner_at_coarse，中心格 _is_land_pure 已验证为陆地）。

    返回实际新增数量。
    """
    if u.spawners:
        return 0
    if not base_island_is_ocean(u.base_x, u.base_z, u.seed):
        return 0
    grid = gamedata.SPAWNER_GRID
    island_r = base_island_radius(u.base_x, u.base_z, u.seed)
    bgx = u.base_x // grid
    bgz = u.base_z // grid
    # 候选粗格索引范围：中心距 base 不超过基地岛半径（再放一圈索引余量，
    # 由下面的距离过滤 + 中心格陆地检测把关，绝不落到岛外海面）。
    r_gx = int(island_r / grid) + 2
    cands = []
    for gx in range(bgx - r_gx, bgx + r_gx + 1):
        for gz in range(bgz - r_gx, bgz + r_gx + 1):
            cx = gx * grid
            cz = gz * grid
            d = math.hypot(cx - u.base_x, cz - u.base_z)
            if d >= island_r or d < grid:
                continue  # 岛外 / 大本营所在粗格
            # 3×3 多数陆地（与 _spawner_roll 同判据，避免 1 格小岛刷怪点）。
            land_count = 0
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    if _is_land_pure(u, cx + dx, cz + dz):
                        land_count += 1
            if land_count >= 5:
                cands.append((d, gx, gz))
    # 距 base 升序、同距按 (gx,gz) 字典序：确定性，不依赖扫描顺序。
    cands.sort()
    added = 0
    for _, gx, gz in cands:
        if added >= min_count:
            break
        if _materialize_spawner_at_coarse(u, gx, gz):
            u.mark_materialized_coarse(gx, gz)
            added += 1
    return added

def _materialize_chunk_spawners(u, cx: int, cz: int) -> None:
    """chunk 加载时材料化其覆盖的粗格刷怪点（纯噪声，不淘汰）。"""
    grid = gamedata.SPAWNER_GRID
    # chunk 覆盖的世界坐标范围
    x_min = cx * config.CHUNK_SIZE
    z_min = cz * config.CHUNK_SIZE
    x_max = x_min + config.CHUNK_SIZE - 1
    z_max = z_min + config.CHUNK_SIZE - 1
    # 覆盖的粗格范围
    gx_min = x_min // grid
    gx_max = x_max // grid
    gz_min = z_min // grid
    gz_max = z_max // grid
    for gx in range(gx_min, gx_max + 1):
        for gz in range(gz_min, gz_max + 1):
            if (gx, gz) in u._materialized_coarse:
                continue
            if _spawner_roll(u, gx, gz):
                u._materialized_coarse.add((gx, gz))
                _materialize_spawner_at_coarse(u, gx, gz)

def _materialize_around_spawner(u, sx: int, sz: int,
                                radius: int = 90) -> int:
    """材料化以 (sx,sz) 为中心、半径 radius 内的粗格刷怪点。

    侦察激活时调用，让侦察兵有明确目标。返回新增数量。
    """
    grid = gamedata.SPAWNER_GRID
    r_gx = int(radius / grid) + 1
    gx_center = sx // grid
    gz_center = sz // grid
    added = 0
    for gx in range(gx_center - r_gx, gx_center + r_gx + 1):
        for gz in range(gz_center - r_gx, gz_center + r_gx + 1):
            if (gx, gz) in u._materialized_coarse:
                continue
            if _spawner_roll(u, gx, gz):
                u._materialized_coarse.add((gx, gz))
                if _materialize_spawner_at_coarse(u, gx, gz):
                    added += 1
    return added

def _ensure_path(u, spawner_id: int) -> None:
    """延迟生成刷怪点→大本营路径（纯噪声，不加载区块；绕开已有塔）。"""
    if spawner_id in u.enemy_paths:
        return
    sp = u.spawners.get(spawner_id)
    if not sp:
        return
    path_points = _generate_path_to_base(u, 
        sp.x, sp.z, spawner_id,
        u.seed + 555 + spawner_id * 222)
    if not path_points:
        # 兜底：直线路径
        surface_y = _surface_height_pure(u, sp.x, sp.z)
        base_y = _surface_height_pure(u, u.base_x, u.base_z)
        path_points = [(sp.x + 0.5, surface_y + 1, sp.z + 0.5),
                       (u.base_x + 0.5, base_y + 1, u.base_z + 0.5)]
    u.enemy_paths[spawner_id] = _make_path_data(path_points)
    # 预计算路径格集合
    for px, py, pz in path_points:
        ix = math.floor(px)
        iz = math.floor(pz)
        u._path_cells.add((ix, iz))
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                _surface_height_pure(u, ix + dx, iz + dz)

def _is_walkable_pure(u, x: int, z: int) -> bool:
    """纯噪声可通行判定：陆地或浅水（深水不可走），且无塔（不加载区块）。

    B6+B7（2026-11-23）：深海（h < OCEAN_H − 浅带）= 墙；浅水可涉水。
    """
    if _get_height_with_base_override(u, x, z) < config.OCEAN_H - _shallow_band(u):
        return False
    return (x, z) not in u._tower_cells


def _shallow_band(u) -> float:
    """浅水归一化带宽（SHALLOW_MAX 格 / 世界高度）。"""
    return config.SHALLOW_MAX / u.height


def _is_lake_pure(u, x: int, z: int) -> bool:
    """湖池判定（纯噪声）：湿度高 ∧ 干地 ∧ 洼盆（h < ±sample 环最小）。

    洼盆是**结构相对量**（跨窗稳定，见 §17）；与 chunk.lake_mask_vec /
    minimap / 寻路逐算术同源（同样的 h 值、同样的比较）。环高用
    _get_height_with_base_override（复用高度缓存，首次后近乎免费）。
    """
    lc = config.NOISE_CFG.get("lakes") or {}
    if not lc:
        return False
    m_cfg = config.NOISE_CFG["moisture"]
    moisture = fbm_levels_2d(x, z, u.seed + m_cfg.get("base_seed", 0),
                             m_cfg["levels"])
    if math.hypot(x - u.base_x, z - u.base_z) < base_island_radius(
            u.base_x, u.base_z, u.seed):
        moisture = fbm_levels_2d(u.base_x, u.base_z,
                                 u.seed + m_cfg.get("base_seed", 0),
                                 m_cfg["levels"])
    if moisture <= lc.get("moist", 0.6):
        return False
    h = _get_height_with_base_override(u, x, z)
    if h < config.OCEAN_H:
        return False
    S = int(lc.get("sample", 6))
    ring = min(_get_height_with_base_override(u, x - S, z),
               _get_height_with_base_override(u, x + S, z),
               _get_height_with_base_override(u, x, z - S),
               _get_height_with_base_override(u, x, z + S))
    return h < ring


def _inland_water_pure(u, x: int, z: int) -> bool:
    """内陆水（河线核格 或 湖池）：干地上的水域（浅水、不可筑）。

    结果按格缓存（敌人逐帧查询同一格；首次计算后近乎免费）。基地平整盘
    内排除（与 chunk 水方块掩码 ~in_base 同口径：基地上有河 → 平台无河）。
    """
    key = (x, z)
    cached = u._inland_cache.get(key)
    if cached is not None:
        return cached
    res = False
    if math.hypot(x - u.base_x, z - u.base_z) < base_island_radius(
            u.base_x, u.base_z, u.seed):
        res = False
    else:
        rc = config.NOISE_CFG["height"].get("rivers") or {}
        if rc and rc.get("wet", True):
            is_r, _, _ = river_flow_at(x, z, u.seed, rc)
            res = bool(is_r)
        if not res:
            res = _is_lake_pure(u, x, z)
    if len(u._inland_cache) >= u._inland_cache_max:
        u._inland_cache.pop(next(iter(u._inland_cache)))
    u._inland_cache[key] = res
    return res


def _is_shallow_water_pure(u, x: int, z: int) -> bool:
    """浅水判定：海洋浅带 或 内陆水（河/湖，水柱 fill 格 ≤ 浅限，全可涉）。
    深水优先排除。

    纯地形函数（高度 + 内陆水），与挖掘/建造无关；敌人逐帧每只查询 1-2 次，
    按格缓存最终 bool 后近乎免费。缓存挂在 Universe 上（FIFO 上限），
    不改变任何调用方的可见结果。
    """
    key = (x, z)
    cache = getattr(u, "_shallow_cache", None)
    if cache is not None:
        cached = cache.get(key)
        if cached is not None:
            return cached
    h = _get_height_with_base_override(u, x, z)
    if h < config.OCEAN_H - _shallow_band(u):
        res = False
    elif config.OCEAN_H - _shallow_band(u) <= h < config.OCEAN_H:
        res = True
    else:
        res = _inland_water_pure(u, x, z)
    if cache is not None:
        if len(cache) >= getattr(u, "_shallow_cache_max", 200000):
            cache.pop(next(iter(cache)))
        cache[key] = res
    return res


def _is_deep_water_pure(u, x: int, z: int) -> bool:
    """深水判定（h < OCEAN_H − 浅带）：不可走（寻路同口径）。"""
    return _get_height_with_base_override(u, x, z) < config.OCEAN_H - _shallow_band(u)

def _generate_path(u, start_x: int, start_z: int,
                   target_x: int, target_z: int,
                   path_index: int, noise_seed: int) -> list:
    """从起点沿噪声路径走向目标点。

    返回路径点列表 [(x, y, z), ...]。仅当游走终点距目标足够近时才追加
    目标格中心；否则不伪造终点（避免产生可横穿海洋/塔的瞬移直线段）。
    刷怪点→大本营路径与侦察怪→回巢路径共用此游走器。
    """
    path = []
    cx, cz = start_x, start_z

    max_steps = gamedata.DISTRIBUTION_CFG["path_max_steps"]
    steps = 0
    visited = set()

    def try_step(from_x, from_z, step_dx, step_dz):
        nx = from_x + int(round(step_dx))
        nz = from_z + int(round(step_dz))
        if _is_walkable_pure(u, nx, nz):
            return nx, nz
        return None

    while steps < max_steps:
        steps += 1

        dx_t = target_x - cx
        dz_t = target_z - cz
        dist_t = (dx_t ** 2 + dz_t ** 2) ** 0.5

        if dist_t < 2:
            break

        dx = dx_t / dist_t
        dz = dz_t / dist_t

        # 噪声偏移（垂直于方向）；多级噪声参数见 config.NOISE_CFG["path"]
        p_cfg = config.NOISE_CFG["path"]
        noise_val = fbm_levels_2d(cx * 0.06, cz * 0.06 + path_index * 10,
                                   noise_seed, p_cfg["levels"])
        noise_offset = (noise_val - 0.5) * 5.0
        px = -dz * noise_offset
        pz = dx * noise_offset

        step_x = int(round(dx + px * 0.1))
        step_z = int(round(dz + pz * 0.1))

        new_x = cx + step_x
        new_z = cz + step_z

        def _try(step_dx, step_dz):
            return try_step(cx, cz, step_dx, step_dz)

        cand = None
        if not _is_walkable_pure(u, new_x, new_z):
            # 噪声步落入海洋/塔时，依次尝试：直走 → 左垂直 → 右垂直 → 找陆地
            cand = _try(dx, dz)
            if cand is None:
                cand = _try(-dz, dx)
            if cand is None:
                cand = _try(dz, -dx)
            if cand is None:
                # 4) 朝目标方向找陆地（兜底）；无解时返回 None
                cand = _find_land_toward(u, cx, cz, target_x, target_z)
        else:
            cand = (new_x, new_z)

        if cand is None:
            # 周围半径内全是海洋/塔：放弃本次推进，保留已有真实路径点
            # （不再把不可通行入口格当作游走点，也不伪造终点）。
            break

        new_x, new_z = cand

        if (new_x, new_z) in visited:
            # 原地重复：优先向相邻可通行格逃逸一次，避免烧完 max_steps；
            # 全部邻居都已访问/不可通行时直接退出（保留现有真实路径）。
            escaped = False
            for ex_d, ez_d in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                if (cx + ex_d, cz + ez_d) not in visited and \
                        _is_walkable_pure(u, cx + ex_d, cz + ez_d):
                    new_x, new_z = cx + ex_d, cz + ez_d
                    escaped = True
                    break
            if not escaped:
                break

        visited.add((new_x, new_z))
        cx, cz = new_x, new_z

        # 世界坐标：方块中心 = 索引 + 0.5（纯噪声高度）
        surface_y = _surface_height_pure(u, cx, cz)
        path.append((cx + 0.5, surface_y + 1, cz + 0.5))

    # 仅当游走终点已足够接近目标时才追加目标格中心（对齐渲染基准）；
    # 否则不伪造终点——宁短勿瞬移（避免与真实游走点之间形成一条可横穿
    # 海洋/塔/山体的直线段）。
    if path:
        dx_t = target_x - cx
        dz_t = target_z - cz
        if (dx_t ** 2 + dz_t ** 2) ** 0.5 < 2:
            target_surface_y = _surface_height_pure(u, target_x, target_z)
            path.append((target_x + 0.5, target_surface_y + 1,
                         target_z + 0.5))

    return path

def _generate_path_to_base(u, start_x: int, start_z: int,
                            path_index: int, noise_seed: int) -> list:
    """从起点沿噪声路径走向大本营（_generate_path 的特例）。"""
    return _generate_path(u, 
        start_x, start_z, u.base_x, u.base_z, path_index, noise_seed)

def _find_land_toward(u, x: int, z: int,
                       tx: int, tz: int):
    """从 (x, z) 搜索最近的非海洋格子，优先朝目标 (tx, tz) 方向。

    用于路径游走：落水后拉回陆地时不反向跳（避免路径振荡卡死）。
    搜索半径 3（walker 每步最多走 1 格，3 足够找邻岸陆地）。
    评分 = 距目标 + 2×距当前（避免跳到远处陆地导致瞬移）。
    找不到任何可通行格时返回 None（明确"无解"信号），由调用方放弃
    本次推进，避免把已知不可通行的入口格当作结果。
    """
    if _is_walkable_pure(u, x, z):
        return x, z
    best = None
    best_score = float("inf")
    for d in range(1, 4):
        for sign in (1, -1):
            for dx_d, dz_d in [(sign * d, 0), (0, sign * d),
                                (sign * d, sign * d), (sign * d, -sign * d)]:
                nx, nz = x + dx_d, z + dz_d
                if not _is_walkable_pure(u, nx, nz):
                    continue
                dist_target = (nx - tx) ** 2 + (nz - tz) ** 2
                dist_from_here = (nx - x) ** 2 + (nz - z) ** 2
                score = dist_target + 2 * dist_from_here
                if score < best_score:
                    best_score = score
                    best = (nx, nz)
    return best

def _is_on_path(u, x: int, z: int, margin: int = 1) -> bool:
    """检查格子是否在任何路径上（O(1) 预计算集合查询）"""
    # margin<=0 才是"仅查本格"；margin=1 走下方邻域循环（3×3 缓冲），
    # 否则 margin=1 与 0 等价，路径旁 1 格的缓冲失效（history#BUG-093）。
    if margin <= 0:
        return (x, z) in u._path_cells
    for dx in range(-margin, margin + 1):
        for dz in range(-margin, margin + 1):
            if (x + dx, z + dz) in u._path_cells:
                return True
    return False

# ─── props/loot ──

def _scatter_props_for_chunk(u, cx: int, cz: int):
    """为指定区块生成装饰物（使用区块独立 RNG，确保确定性）"""
    from sim.world.props import PROP_TYPES

    chunk = u.chunks[(cx, cz)]
    props = []
    # 每格独立 RNG 在格内循环创建（见下）；不再用区块级 chunk_rng，
    # 避免 path_cells/harvested_cells 跳过格时改变整块随机序列。

    # 按群系预筛候选道具（每个区块只算一次，避免 256 格重复遍历 PROP_TYPES）。
    # 顺序与逐格 [pt for pt in PROP_TYPES.values() if biome in pt.biomes]
    # 完全一致，RNG 调用序列不变。
    candidates_by_biome = {}
    for biome_name in BIOMES:
        candidates_by_biome[biome_name] = [
            pt for pt in PROP_TYPES.values() if biome_name in pt.biomes]

    surface = chunk.surface_height
    biomes = chunk.biomes
    path_cells = u._path_cells
    harvested_cells = u._harvested_cells
    tower_cells = u.tower_cells
    chunk_height = chunk.height
    gx = chunk.gx
    gz = chunk.gz

    for lx in range(chunk.size):
        srow = surface[lx]
        brow = biomes[lx]
        x = gx + lx
        for lz in range(chunk.size):
            surface_y = srow[lz]
            h_norm = surface_y / chunk_height
            # 与陆地判定 _is_land_pure 的海洋阈值 config.OCEAN_H 对齐：旧值 0.20
            # 是废弃值（见 _is_land_pure 注释），否则沿岸 [OCEAN_H, 0.20)
            # 可挖可建可刷怪却刷不出道具。
            if h_norm < config.OCEAN_H:
                continue

            z = gz + lz
            # 跳过路径
            if (x, z) in path_cells:
                continue

            # 跳过已采集的格子（持久化）
            if (x, z) in harvested_cells:
                continue

            # 跳过建筑/塔格（存档读入后区块可能才材料化，塔位不能长树；
            # 单塔/开采塔足迹均登记在 tower_cells）
            if (x, z) in tower_cells:
                continue

            biome = brow[lz]
            candidates = candidates_by_biome.get(biome)
            if candidates is None:
                candidates = [pt for pt in PROP_TYPES.values()
                              if biome in pt.biomes]
                candidates_by_biome[biome] = candidates

            # 每格独立 RNG：道具只依赖本格坐标，path_cells/harvested_cells
            # 的跳过不再影响其他格的随机序列 → 同种子同坐标同道具，区块
            # LRU 淘汰再生成也不变（原 chunk_rng 序列随跳过格数变化，
            # 破坏"同种子同坐标同道具"不变式）。
            # int() 强转：get_chunk 可能收到 np.int64 坐标（numpy2 的
            # random.Random 拒绝非 Python int 种子，2026-11-22 地形配置
            # 变更后命中的潜伏缺陷）。
            cell_rng = random.Random(
                int(u.seed) ^ (int(cx) * 7919 + int(cz) * 104729)
                ^ (int(lx) * 131 + int(lz) * 17))
            for pt in candidates:
                if cell_rng.random() < pt.spawn_chance:
                    size_val = cell_rng.uniform(pt.min_size, pt.max_size)
                    prop = Prop(
                        x=x, z=z, y=surface_y + 1.0,
                        prop_type=pt, size=size_val,
                    )
                    props.append(prop)

    chunk.props = props
    return props

def _scatter_loot(u):
    """生成世界宝箱（在大本营附近区域）"""
    from sim.entities import Pickup

    u.loot_pickups = []

    loot_tables = {
        "forest": [("material", "wood", 3), ("material", "plank", 2),
                   ("weapon", "wood_club", 1)],
        "desert": [("material", "sand", 5), ("material", "iron_ore", 1),
                   ("weapon", "sand_sling", 1)],
        "mountain": [("material", "iron_ore", 2), ("material", "cobble", 3),
                     ("weapon", "stone_axe", 1)],
        "savanna": [("material", "wood", 2), ("material", "sand", 3),
                    ("weapon", "wood_club", 1)],
        "plains": [("material", "wood", 2), ("material", "stone", 2),
                   ("weapon", "wood_club", 1)],
        "tundra": [("material", "stone", 3), ("material", "iron_ore", 1)],
        "snowy": [("material", "iron_ore", 1), ("material", "stone", 2)],
        "ocean": [],
    }

    loot_count = u.rng.randint(10, 18)
    attempts = 0
    while len(u.loot_pickups) < loot_count and attempts < 300:
        attempts += 1
        # 在大本营周围搜索
        angle = u.rng.uniform(0, math.tau)
        dist = u.rng.uniform(10, 45)
        x = math.floor(u.base_x + math.cos(angle) * dist)
        z = math.floor(u.base_z + math.sin(angle) * dist)

        if u.get_biome(x, z) == "ocean":
            continue
        if _is_on_path(u, x, z):
            continue

        biome = u.get_biome(x, z)
        drops = loot_tables.get(biome, [])
        if not drops:
            continue

        drop = u.rng.choice(drops)
        surface_y = u.get_surface_height(x, z)
        if drop[0] == "material":
            from items import material_count_kg
            amount = material_count_kg(drop[1], drop[2])
        else:
            amount = drop[2]
        pickup = Pickup(
            # 宝箱落在地表之上（surface_y 是表面方块索引，其顶面在
            # surface_y+1），与 _scatter_props_for_chunk 的 surface_y+1.0
            # 一致；原 surface_y+0.5 是不透明表面方块中心，宝箱被埋（history#BUG-094）。
            position=(x + 0.5, surface_y + 1.0, z + 0.5),
            item_type=drop[0],
            item_name=drop[1],
            amount=amount,
            rng=u.rng,
        )
        u.loot_pickups.append(pickup)

# ─── weather ──

def _update_weather(u, dt=1.0/60):
    u.weather_timer += dt
    if u.weather_timer >= 60.0:
        u.weather_timer = 0

        # 基于大本营附近的生物群系决定天气（只写目标值，缓动见下方）
        biome = u.get_biome(u.base_x, u.base_z)
        biome_def = BIOMES.get(biome, BIOMES["plains"])

        if u.rng.random() < biome_def.rain_chance:
            new_rain = True
            rain_intensity = u.rng.uniform(0.3, 1.0)
        else:
            new_rain = False
            rain_intensity = 0.0

        # 雪有独立的强度掷骰（history#R5 前雪只翻旗帜、intensity 恒 0，
        # 雪的雾距/减速/幕布从未生效）
        if u.rng.random() < biome_def.snow_chance:
            new_snow = True
            snow_intensity = u.rng.uniform(0.3, 1.0)
        else:
            new_snow = False
            snow_intensity = 0.0

        # 雨/雪可同时为真（雨夹雪）：取较强者作强度目标
        new_intensity = max(rain_intensity, snow_intensity)

        w = u.weather
        if (new_rain, new_snow) == (w.is_raining, w.is_snowing):
            # 同种天气：强度直接缓动到新目标
            w.flags_target = None
            w.intensity_target = new_intensity
        else:
            # 天气类型切换：先淡出当前降水到 0，再翻旗帜、升新强度
            w.flags_target = (new_rain, new_snow)
            w.flags_target_intensity = new_intensity
            w.intensity_target = 0.0

        w.wind_dir_target = u.rng.uniform(0, math.pi * 2)
        w.wind_str_target = u.rng.uniform(0.1, 0.8)

    _smooth_weather(u, dt)

def _smooth_weather(u, dt):
    """天气缓动：强度线性趋近目标；降水类型切换先淡出再翻旗；风向按
    最短弧、风力线性趋近。渲染/雾距/敌速都读当前值 → 全程连续无跳变。"""
    w = u.weather
    rate = config.WEATHER_INTENSITY_RATE * dt
    if w.flags_target is not None:
        # 淡出阶段：intensity → 0，到底后翻旗帜并把目标切到新强度
        w.intensity = max(0.0, w.intensity - rate)
        if w.intensity <= 1e-3:
            w.is_raining, w.is_snowing = w.flags_target
            w.flags_target = None
            w.intensity_target = w.flags_target_intensity
    elif w.intensity < w.intensity_target:
        w.intensity = min(w.intensity_target, w.intensity + rate)
    elif w.intensity > w.intensity_target:
        w.intensity = max(w.intensity_target, w.intensity - rate)
    # 风：方向走最短弧，风力线性
    d = ((w.wind_dir_target - w.wind_direction + math.pi)
         % (math.pi * 2)) - math.pi
    step = config.WEATHER_WIND_DIR_RATE * dt
    if abs(d) <= step:
        w.wind_direction = w.wind_dir_target
    else:
        w.wind_direction = (w.wind_direction
                            + math.copysign(step, d)) % (math.pi * 2)
    ds = config.WEATHER_WIND_STR_RATE * dt
    if w.wind_strength < w.wind_str_target:
        w.wind_strength = min(w.wind_str_target, w.wind_strength + ds)
    elif w.wind_strength > w.wind_str_target:
        w.wind_strength = max(w.wind_str_target, w.wind_strength - ds)

def _smooth01(t):
    """clamp+smoothstep（0→1 平滑过渡）。"""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return t * t * (3.0 - 2.0 * t)

def day_progress(u):
    """昼夜相位 [0,1)：0=06:00 日出，0.25=正午，0.5=18:00 日落，0.75=午夜。"""
    return (u.day_time / config.DAY_LENGTH_S) % 1.0

def day_brightness(u):
    """全局亮度 [NIGHT_TINT_MIN, 1]。

    06:00~16:48 全亮；16:48~19:12 黄昏 smoothstep 渐暗（R5 加宽：
    渐变更缓）；夜晚谷值 NIGHT_TINT_MIN；04:48~06:00 黎明渐亮。
    白天恒 1.0 —— 渲染逐位不变。
    """
    p = day_progress(u, )
    lo = config.NIGHT_TINT_MIN
    if p < 0.46:
        b = 1.0
    elif p < 0.56:
        b = 1.0 - _smooth01((p - 0.46) / 0.10)
    elif p < 0.94:
        b = 0.0
    else:
        b = _smooth01((p - 0.94) / 0.06)
    return lo + (1.0 - lo) * b

def visibility_fog_mult(u):
    """表现用雾距倍率：夜晚收紧 + 雨/雪按强度衰减（不影响玩法数值）。"""
    b = day_brightness(u, )
    lo = config.NIGHT_TINT_MIN
    # 夜越深雾越近（亮度线性映射回雾距倍率）
    mult = config.NIGHT_FOG_MULT + (1.0 - config.NIGHT_FOG_MULT) * (
        (b - lo) / (1.0 - lo))
    w = u.weather
    if w.is_raining and w.intensity > 0:
        mult *= 1.0 - config.RAIN_FOG_PER_INTENSITY * w.intensity
    elif w.is_snowing and w.intensity > 0:
        mult *= 1.0 - config.SNOW_FOG_PER_INTENSITY * w.intensity
    return max(0.15, mult)

def update_weather(u, dt=1.0/60):
    """每帧调用"""
    _update_weather(u, dt)
