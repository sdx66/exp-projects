"""entities/behaviors/enemy_pathing.py - Enemy 寻路行为（E2，7.2.2a 函数化）。

把 entities/core.py 的 Enemy 寻路/重寻路方法原样搬入本模块；7.2.2a 起
改为模块级函数（首参 e = Enemy）。Enemy 不再保留 _request_repath 等 wrapper；
跨行为（physics/dig/combat）调用仍经 e._xxx 直到各自函数化。
"""

import math
import config
import gamedata
from sim.entities.core import Enemy, _FALLBACK_RNG  # type: ignore  (类常量/静态方法)
from sim.world import worldgen
from sim.world.chunk import river_flow_at


def pick_path(enemy_type, all_paths, occupied_counts=None, rng=None):
    """根据敌人性格、地形偏好和拥挤程度在变体路径中选择。

    all_paths: list[PathData]（同一刷怪点×类型的变体集）
    occupied_counts: {id(PathData): 使用该变体的活跃敌人数}
    返回选中的 PathData（空集返回 None）。
    """
    if not all_paths:
        return None
    if len(all_paths) == 1:
        return all_paths[0]

    personality = Enemy.PERSONALITIES.get(
        enemy_type.type_name, Enemy.PERSONALITIES["regular"])
    occupied_counts = occupied_counts or {}
    rng = rng or _FALLBACK_RNG
    crowd_avoid = float(personality.get("crowd_avoidance", 0.5))

    best_idx = 0
    best_score = -float("inf")
    for i, path in enumerate(all_paths):
        score = 0.0
        # 1. 路径长度（直线型敌人偏好短路径）
        score += float(personality["direct"]) * (-path.length / 50.0)
        # 2. 地形平坦度（地形感知型敌人偏好平缓路径）
        score += float(personality["terrain_aware"]) * (-path.avg_slope / 2.0)
        # 3. 拥挤程度（避开已有敌人多的变体）
        score += -occupied_counts.get(id(path), 0) * 0.5 * crowd_avoid
        # 4. 随机因素
        score += rng.uniform(-0.5, 0.5)

        if score > best_score:
            best_score = score
            best_idx = i

    return all_paths[best_idx]

def _request_repath(e, universe, pathfinder):
    """向 pathfinder 取最新变体并就近换路。

    分派：局部优先（看门狗标记）→ 常规变体选择（只下发首段可通行者）
    → 局部重规划兜底 → 无解则清路径原地等待 → 成功则接入路径。
    """
    sid = e.home_spawner_id
    if sid is None or sid < 0 or sid not in universe.spawners:
        e.path_version = universe.world_version
        return
    # 看门狗标记的"局部优先"：停滞时先试从脚下规划，避开"采纳同一
    # 变体→再空转"的循环；局部无解再落回常规变体流程。
    path = None
    variants = []
    local_from_here = False
    if e._force_local and hasattr(pathfinder, "plan_from"):
        e._force_local = False
        path = pathfinder.plan_from(
            (math.floor(e.position[0]),
             math.floor(e.position[2])),
            e.type_name)
        local_from_here = path is not None
    if path is None:
        path, variants = _select_variant_path(e, 
            universe, pathfinder, sid)
    # D3 局部重规划兜底：spawner 侧无解，或全部候选首段不可走（典型：
    # 敌人已挖到平台边缘/半山腰，任何"从刷怪点出发"的路线都无法就近
    # 接入）。从敌人当前格直接 A* 到大本营——实测证明该局面下局部
    # 常有路（seed3091 (-3,-1)、seed79 (0,3) 均为 5 格路），只是
    # 旧实现从不从"脚下"规划，直接清路径原地等待。
    if path is None and hasattr(pathfinder, "plan_from"):
        local = pathfinder.plan_from(
            (math.floor(e.position[0]),
             math.floor(e.position[2])),
            e.type_name)
        if local is not None:
            # 局部路径从敌人当前格起步：首段可达性由 A* 的边约束
            # 保证（与运行时进格校验同源），不能再过 _approach_ok 的
            # 直线复接检查——敌人恰好站在格边界时（位置 x 为整数），
            # 到最近段端点的直线会擦过相邻危险格（如落差 6 的悬崖边），
            # 把合法局部路径误判不可走（实测 seed148 坑底 tank 因此
            # 永远等待）。
            path = local
            local_from_here = True
    if path is None:
        _repath_no_solution(e, universe)
        return
    _adopt_path(e, universe, pathfinder, path, variants, local_from_here)

def _repath_no_solution(e, universe):
    """局部也无解：丢弃当前路径原地等待（等待地形编辑或看门狗重试）。

    例如敌人/玩家挖掘把大本营禁挖区四周挖成深坑，基地变成不可达孤岛
    → 保留旧路只会反复走到"需要挖进禁挖区"的位置被运行时
    dig_forbidden_at 断路、再请求重寻路——无限抖动/空挖（BUG-101）。
    """
    e.path = None
    e.all_paths = []
    e.path_points = ()
    # BUG-105：标记"原地等待"，到达判定据此跳过，不再误判为抵达大本营
    e.waiting_for_path = True
    e.path_version = universe.world_version

def _adopt_path(e, universe, pathfinder, path, variants,
                local_from_here):
    """采纳新路径：解除等待/阻塞标记并接入（局部路径直接起步，否则就近投影）。"""
    e.path = path
    # BUG-105：拿到真实路径即解除"原地等待"标记，恢复到达判定
    e.waiting_for_path = False
    # 停滞看门狗：拿到新路径即视为脱离阻塞（若随后仍无进展，
    # 看门狗会按配额再次介入直至 blocked）。
    e.blocked = False
    # BUG-106：fresh 兜底分支选出的 path 来自 rebuild_key 重算，通常不
    # 等于（PathData 按值比较）缓存 variants 中任何一项，直接
    # variants.index(path) 会抛 ValueError 崩掉敌人更新循环。先确保
    # 选中的 path 一定在 variants 里（不在则补进副本），再取下标。
    if path not in variants:
        variants = list(variants) + [path]
    e.all_paths = variants
    e.path_variant = variants.index(path)
    # 局部路径（从脚下起步）直接把敌人真实位置作为首点、从第 1 个路点
    # 开始走——不做就近投影。否则敌人站在格边界时，投影可能选中
    # "绕行后回到敌人附近"的后段，朝错误方向穿越崖边被断路，再规划
    # 又选回同一后段 → 永久空转（实测 seed3091 (36,36) fast 在
    # (26,26) 格边界循环，看门狗介入 3 次仍不动）。
    if local_from_here:
        e.path_points = ((e.position[0], e.position[1],
                             e.position[2]),) + tuple(path.points)
        e.path_index = 1 if len(e.path_points) > 1 else 0
        e.path_version = universe.world_version
        return
    pts = path.points
    # 就近接入：把当前位置投影到各段，取最近段的终点为新目标
    # （平滑路径段可跨几十格，最近顶点会把敌人拉回路径起点）
    px, pz = e.position[0], e.position[2]
    best_seg = _nearest_segment(e, pts, px, pz)
    e.path_index = min(best_seg + 1, len(pts) - 1)
    e.path_points = pts
    e.path_version = universe.world_version

def _select_variant_path(e, universe, pathfinder, sid):
    """常规变体选择：优先选中项，其余按序兜底，只下发首段可通行的路径。

    返回 (path, variants)；无解返回 (None, variants)。缓存变体首段全部
    不可走时强制按当前地形重算一次（rebuild_key），用新路线再验。
    """
    variants = pathfinder.get_variants(sid, e.type_name)
    if not variants:
        return None, variants
    # BUG-103：优先选中项，其余变体按序兜底，只下发首段可通的路径
    picked = Enemy.pick_path(e.type_def, variants,
                             pathfinder.path_occupancy,
                             universe.rng)
    order = variants
    if picked is not None:
        order = [picked] + [v for v in variants if v is not picked]
    for cand in order:
        if _approach_ok(e, universe, cand):
            return cand, variants
    # 缓存变体首段全部不可走：可能是历史版本记账漏洞留下的
    # 过期缓存（mark_passage 改低列顶未 bump world_version，
    # BUG-103）→ 强制按当前地形重算一次，用新路线再验；
    # 新路线仍不可用才试局部。
    fresh = pathfinder.rebuild_key(sid, e.type_name) \
        if hasattr(pathfinder, "rebuild_key") else None
    for cand in (fresh or []):
        if _approach_ok(e, universe, cand):
            return cand, variants
    return None, variants

def _approach_ok(e, universe, path):
    """候选路径首段（当前格→最近段终点）是否可通行（BUG-103 守卫）。

    当前格到接入点的首段若立刻需要"挖进禁挖区/海洋柱"（运行时逐帧断路
    守卫必拒），敌人会每帧被断路且位置不更新，原地"走不动"（有路径但
    零位移）。故只对首段做爬升/落差/开挖可行性预筛。
    """
    from sim.pathfinding import _walk_cells
    pts = path.points
    if not pts:
        return True
    px, pz = e.position[0], e.position[2]
    # 就近投影（与下方接入一致）：目标 = 最近段终点
    best_seg = _nearest_segment(e, pts, px, pz)
    tgt = pts[min(best_seg + 1, len(pts) - 1)]
    climb_pass = max(1, int(math.floor(
        e.personality.get("climb_limit", 1.5))))
    # BUG-#39（敌人下坡死锁）：下降侧与上爬对称的安全网补齐。
    # 原先本函数只拒上爬，对首段含落差 > fall_limit 下坡的候选恒返回
    # True → 运行时（_update_wave 内 h_cur - h_ent > _fall_limit()
    # 断路）每帧断路重寻路 → 又选回同一变体 → 位置永不更新（局部硬
    # 冻结）。fall_limit 用 e._fall_limit()（与运行时同一读法：
    # personality.fall_limit 地板取整+下限 1，且带 _fall_cache），
    # 与 pathfinding.py 下行硬禁行、运行时断路语义对齐：落差超限即
    # 拒绝该候选。
    fall_limit = e._fall_limit()
    h_prev = None
    for (wx, wz) in _walk_cells((px, pz), (tgt[0], tgt[2])):
        h_ent = universe.surface_height_at(wx, wz)
        # 下降校验：上一格比当前格高出超过 fall_limit → 该候选不可走
        # （与运行时"当前格高 - 目标格高 > fall_limit ⇒ 断路拒跨入"一致）
        if h_prev is not None and h_prev - h_ent > fall_limit:
            return False
        if h_prev is not None and h_ent - h_prev > climb_pass:
            if (universe.dig_forbidden_at(wx, wz)
                    or not universe.is_land(wx, wz)):
                return False
            # D2 平台守卫（与 astar 的 dig_floor、_update_dig 的
            # _dig_refused 同源）：此处上爬需开挖，通行高度 = h_prev+1；
            # 平台区内低于平台-1 的开挖必被运行时守卫拒绝。若不在此
            # 拒绝，敌人会"接入→跨入→挖被拒→中止→再接入"无限循环
            # （实测 seed79 tank 在崖壁 (4,891) 对 (3,5) 循环 4 万+ 次）。
            if universe.enemy_dig_refused(wx, wz, h_prev + 1):
                return False
        h_prev = h_ent
    return True

def _nearest_segment(e, pts, px, pz):
    """把 (px, pz) 投影到折线各段，返回最近段的下标。"""
    best_seg = 0
    best_d2 = float("inf")
    for i in range(len(pts) - 1):
        ax, az = pts[i][0], pts[i][2]
        bx, bz = pts[i + 1][0], pts[i + 1][2]
        abx, abz = bx - ax, bz - az
        L2 = abx * abx + abz * abz
        if L2 < 1e-9:
            t = 0.0
        else:
            t = ((px - ax) * abx + (pz - az) * abz) / L2
            t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
        qx = ax + abx * t
        qz = az + abz * t
        dx = px - qx
        dz = pz - qz
        d2 = dx * dx + dz * dz
        if d2 < best_d2:
            best_d2 = d2
            best_seg = i
    return best_seg

def _get_surface_mult(e, universe):
    """表面方块亲和（脚下方块类型 → 速度倍率）。

    B6+B7（2026-11-23）：浅水涉水 = 速度 ×WADE_MULT（surface_block 在海洋
    柱返回 sand，故显式判定浅水、查 "water" 亲和，缺省回退 config.WADE_MULT）。
    """
    pos = e.position
    x = math.floor(pos[0])
    z = math.floor(pos[2])
    if worldgen._is_shallow_water_pure(universe, x, z):
        return e._env_affinity.get("water", config.WADE_MULT)
    # 覆盖层为空（未挖掘）时跳过逐格 tuple 构造与成员测试
    if universe.surface_override and (x, z) in universe.surface_override:
        blk = "dirt"  # 挖开的柱暴露亚表层
    else:
        blk = universe.surface_block(x, z)
    return e._env_affinity.get(blk, 1.0)


def water_flow_at(universe, x: int, z: int):
    """浅水流速（x,z 分量，米/秒）。

    Stage 2：河线格返回河道流向（切线×下游符号）×SLIP_SPEED；海洋浅滩
    无恒定流 → (0,0)。
    """
    rc = config.NOISE_CFG["height"].get("rivers") or {}
    if not (rc and rc.get("wet", True)):
        return 0.0, 0.0
    is_r, fx, fz = river_flow_at(x, z, universe.seed, rc)
    if not is_r:
        return 0.0, 0.0
    s = config.SLIP_SPEED
    return fx * s, fz * s


def apply_water_slip(e, universe, dt):
    """浅水漂流：站在浅水中逐物理帧沿流场被推移（"被冲走一些距离"）。

    位置更新后校验新格非深水/实心（不可被冲进墙）；Stage 1 海洋流为 0，
    为 no-op——机制随河流场（Stage 2）生效。
    """
    if dt <= 0.0:
        return
    pos = e.position
    x = math.floor(pos[0])
    z = math.floor(pos[2])
    if not worldgen._is_shallow_water_pure(universe, x, z):
        return
    fx, fz = water_flow_at(universe, x, z)
    inv = math.hypot(fx, fz)
    if inv <= 1e-9:
        return
    ux, uz = fx / inv, fz / inv
    d = config.SLIP_SPEED * dt
    nx, nz = pos[0] + ux * d, pos[2] + uz * d
    if worldgen._is_deep_water_pure(universe, math.floor(nx), math.floor(nz)):
        return
    if universe._is_walkable_pure(math.floor(nx), math.floor(nz)):
        pos[0], pos[2] = nx, nz

def _get_weather_mult(e, universe):
    """天气速度倍率（雨/雪随强度连续插值，取乘积）。"""
    ws = e._env_weather
    if not ws:
        return 1.0
    w = universe.weather
    wm = 1.0
    rain = float(ws.get("rain", 1.0))
    snow = float(ws.get("snow", 1.0))
    intensity = min(1.0, getattr(w, "intensity", 0.0))
    if w.is_raining and rain != 1.0:
        wm *= 1.0 + (rain - 1.0) * intensity
    if w.is_snowing and snow != 1.0:
        wm *= 1.0 + (snow - 1.0) * intensity
    return wm

def _biome_pure(universe, x, z):
    """纯噪声群系（与 chunk._generate 同源；不依赖区块是否已加载）。

    history#R16：原用 universe.get_biome_safe——未加载区块回退 "plains"，
    使敌人速度乘数随**渲染端区块 LRU**（相机视锥/读档后的区块集）变化：
    读档后区块集重置，同格同一敌人速度从 1.1(savanna) 变 1.25(plains)，
    与不读档的继续游戏从第 1 tick 起分歧（实测 600 tick 内 24 个敌人
    位置全部漂移）。群系在 sim 中必须是地形纯函数。
    """
    return worldgen._biome_and_block_pure(universe, x, z)[0]


def _get_terrain_speed(e, universe):
    """根据当前地形获取速度乘数（类型覆盖 → 全局默认 → 1.0）"""
    pos = e.position
    x, z = math.floor(pos[0]), math.floor(pos[2])
    biome = _biome_pure(universe, x, z)
    return e._env_terrain.get(biome,
                                 e.TERRAIN_SPEED_MULTS.get(biome, 1.0))


def _env_speed_bundle(e, universe):
    """一次取当前格全部环境速度乘数（地形/表面/天气）。

    history#PERF：wave/dig/scout 移动计算原逐帧各调 _get_terrain_speed /
    _get_surface_mult / _get_weather_mult 三次（重复 floor 与群系/浅水查询，
    400 敌压力场景成倍放大）。合并后一次取格、结果与原三个函数逐位一致。

    地形/表面乘数按 (格坐标, 是否有地表覆盖层) 缓存在敌人身上：群系、
    纯噪声地表方块、浅水判定都是纯地形函数，挖掘只可能通过 surface_override
    的"存在性"改变表面乘数（覆盖层存在即按 dirt 亲和）。天气倍率仍每帧
    按当前强度现算。缓存命中与逐帧重算结果逐位一致。

    history#R16：群系改用 `_biome_pure`（纯噪声），不再依赖区块是否加载。
    原实现在缓存键里塞 chunk_load_revision 只是让"装载后乘数跳变"被及时
    刷新，跳变本身仍在——读档区块集重置即与不读档分歧（走位飘）。
    现缓存键不含该版本：区块装载/淘汰不影响 sim 速度。
    """
    x, z = math.floor(e.position[0]), math.floor(e.position[2])
    has_ov = bool(universe.surface_override) and (x, z) in universe.surface_override
    cache = getattr(e, "_env_bundle_cache", None)
    if cache is not None and cache[0] == (x, z, has_ov):
        terrain, surface = cache[1], cache[2]
    else:
        biome = _biome_pure(universe, x, z)
        terrain = e._env_terrain.get(biome,
                                     e.TERRAIN_SPEED_MULTS.get(biome, 1.0))
        if worldgen._is_shallow_water_pure(universe, x, z):
            surface = e._env_affinity.get("water", config.WADE_MULT)
        elif has_ov:
            surface = e._env_affinity.get("dirt", 1.0)
        else:
            surface = e._env_affinity.get(universe.surface_block(x, z), 1.0)
        try:
            setattr(e, "_env_bundle_cache",
                    ((x, z, has_ov), terrain, surface))
        except AttributeError:
            pass
    ws = e._env_weather
    wm = 1.0
    if ws:
        w = universe.weather
        rain = float(ws.get("rain", 1.0))
        snow = float(ws.get("snow", 1.0))
        intensity = min(1.0, getattr(w, "intensity", 0.0))
        if w.is_raining and rain != 1.0:
            wm *= 1.0 + (rain - 1.0) * intensity
        if w.is_snowing and snow != 1.0:
            wm *= 1.0 + (snow - 1.0) * intensity
    return terrain, surface, wm
