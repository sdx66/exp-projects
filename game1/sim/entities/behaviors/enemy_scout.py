"""entities/behaviors/enemy_scout.py - Enemy scout 行为（E4）。

把 entities/core.py 的 Enemy scout 方法原样搬入本模块；7.2.2 函数化后
不再有属性代理，e.X 即 enemy.X。Enemy 保留一行委托（temporary_wrappers.md，
Stage 6 删）。
"""

import math
import config
import gamedata
from log import get_logger
from sim.entities.core import _seg_hits_cell
from sim.entities.behaviors.enemy_physics import _sync_y  # 7.2.1c 直调
from sim.entities.behaviors.enemy_pathing import _env_speed_bundle  # 7.2.2a 直调

log = get_logger("entities")


"""Enemy scout 行为。"""

def _update_scout_wander(e, dt, universe, towers, base):
    """侦察怪游荡：噪音导向移动，感知塔/大本营后带消息回巢。

    噪音源 = 塔 + 大本营。距离越近噪音越大（1/dist² 衰减）。
    换向时 heading 偏向噪音方向 + 随机扰动，非纯随机。
    """
    cfg = e.scout_cfg or gamedata.STANDARD_SCOUT
    # 换向计时（噪音导向 / 纯随机，均避水偏转）
    _scout_update_heading(e, dt, universe, towers, base, cfg)
    # 沿 heading 移动（陆地/台阶约束），再同步 Y
    _scout_move_step(e, dt, universe)
    _sync_y(e, dt, universe)
    # 感知检查：塔 + 大本营
    if _scout_perceive(e, towers, base, cfg):
        e.has_message = True
        start_return(e, universe)
        return None
    # 超时检查
    e.wander_lifetime -= dt
    if e.wander_lifetime <= 0:
        start_return(e, universe)
        return None
    return None

def _scout_update_heading(e, dt, universe, towers, base, cfg):
    """换向计时到点后更新游荡朝向：噪音导向（含扰动）或纯随机，均避水。"""
    turn_interval = cfg.get("turn_interval", 1.2)
    noise_jitter = cfg.get("noise_jitter", 0.5)
    wander_turn = cfg.get("wander_turn", 1.0)
    e.wander_turn_timer -= dt
    if e.wander_turn_timer <= 0:
        noise = _noise_direction(e, towers, base)
        if noise and (noise[0] or noise[1]):
            # 噪音导向：heading 偏向噪音源 + 扰动，再避水偏转
            noise_heading = math.atan2(noise[1], noise[0])
            raw_heading = noise_heading + e.rng.uniform(
                -noise_jitter, noise_jitter)
            e.wander_heading = _water_safe_heading(e, 
                universe, raw_heading)
        else:
            # 无噪音源：纯随机 + 避水
            raw_heading = e.wander_heading + e.rng.uniform(
                -wander_turn, wander_turn)
            e.wander_heading = _water_safe_heading(e, 
                universe, raw_heading)
        e.wander_turn_timer = turn_interval

def _scout_move_step(e, dt, universe):
    """沿当前 heading 移动一步（受陆地/台阶约束）。

    避免走入海洋：目标格不是陆地则跳过本步（纯噪声，卸载区也正确）；
    台阶限制：前方抬升超 climb_pass 不走（等下次换向绕行），不穿岩爬坡；
    下落落差超 fall_limit 同样不走（视为墙，BUG-102）。不穿岩爬坡/强坠。
    """
    # R1-B3：与 wave 移动一致，补上 surface/weather 倍率（一次取格）
    terrain_speed, surface_mult, weather_mult = _env_speed_bundle(e, universe)
    speed = (e.speed * e.slow_factor * terrain_speed
             * surface_mult * weather_mult) * dt
    nx = e.position[0] + math.cos(e.wander_heading) * speed
    nz = e.position[2] + math.sin(e.wander_heading) * speed
    cell_x, cell_z = math.floor(nx), math.floor(nz)
    if universe.is_land(cell_x, cell_z):
        climb_pass = max(1, int(math.floor(
            e.personality.get("climb_limit", 1.5))))
        cur_h = universe.surface_height_at(
            math.floor(e.position[0]), math.floor(e.position[2]))
        ent_h = universe.surface_height_at(cell_x, cell_z)
        # 台阶限制：前方抬升超 climb_pass 不走；下落落差超 fall_limit
        # 同样不走（视为墙，等下次换向绕行，BUG-102）。不穿岩爬坡/强坠。
        if (ent_h - cur_h <= climb_pass
                and cur_h - ent_h <= e._fall_limit()):
            e.position[0] = nx
            e.position[2] = nz

def _scout_perceive(e, towers, base, cfg):
    """感知检查：大本营或任一活塔进入感知半径则返回 True（带消息回巢）。"""
    perception = cfg.get("perception_radius", 20.0)
    perception_sq = perception * perception
    if base:
        bd = ((e.position[0] - base.position[0]) ** 2 +
              (e.position[2] - base.position[2]) ** 2)
        if bd < perception_sq:
            return True
    for tower in towers or ():
        if not tower.active:
            continue  # 已被摧毁的塔当帧不再感知
        td = ((e.position[0] - tower.position[0]) ** 2 +
              (e.position[2] - tower.position[2]) ** 2)
        if td < perception_sq:
            return True
    return False

def start_return(e, universe):
    """开始回巢：生成从当前位置到 home 刷怪点的路径。"""
    sid = e.home_spawner_id
    if sid is None or sid < 0 or sid not in universe.spawners:
        return
    spawner = universe.spawners[sid]
    dx = e.position[0] - (spawner.x + 0.5)
    dz = e.position[2] - (spawner.z + 0.5)
    if dx * dx + dz * dz < 2.0:
        # 已在 home 附近，直接消失
        e.active = False
        e.scout_returned_with_message = e.has_message
        return
    path_points = universe.generate_path(
        math.floor(e.position[0]), math.floor(e.position[2]),
        spawner.x, spawner.z,
        e.home_spawner_id * 100 + 7,
        universe.seed + 777 + e.home_spawner_id * 333)
    if not path_points:
        # ET2b-2：可达性无解（home 与当前位置被海洋/地形隔断，寻路返回空）
        # → 视为"侦察怪失联、未能带信回巢"。保持 return_path=()（区别于正常
        # 回程的非空元组）：下一帧 _update_scout_return 首帧 index>=len 立即
        # 结算，据 return_path 为空判定无情报（没真正回到基地就不算带回），
        # cleanup 据此走无情报分支（decrement scouts_pending → 归 dormant），
        # 不误触发带信回巢（避免"任意位置瞬间回巢并结算带回情报"的跳程作弊）。
        # 不选"保持 active 重试"：无解时永远无路径，scout 永不回巢 →
        # scouts_pending 不减 → spawner 卡在 scouting（死锁）。
        e.return_path = ()
        e.return_path_index = 0
        e.behavior = "scout_return"
        return
    e.return_path = tuple(path_points)
    e.return_path_index = 0
    e.behavior = "scout_return"

def _update_scout_return(e, dt, universe):
    """侦察怪回巢：沿路径回到刷怪点，到达后消失。"""
    if e.return_path_index >= len(e.return_path):
        e.active = False
        # ET2b-2：return_path 为空（start_return 寻路无解）→ 没真正回到基地，
        # 不结算带回情报；正常回程（非空路径走完）仍按 has_message 结算。
        e.scout_returned_with_message = False if not e.return_path else e.has_message
        return None

    target = e.return_path[e.return_path_index]
    dx = target[0] - e.position[0]
    dz = target[2] - e.position[2]
    dist_sq = dx * dx + dz * dz

    if dist_sq < 0.25:
        e.return_path_index += 1
        if e.return_path_index >= len(e.return_path):
            e.active = False
            e.scout_returned_with_message = e.has_message
            return None
    else:
        dist_xz = dist_sq ** 0.5
        # 回程速度与游荡一致：叠加地形速度倍率（BUG-029）；
        # R1-B3：与 wave 移动一致，补上 surface/weather 倍率（一次取格）。
        terrain_speed, surface_mult, weather_mult = _env_speed_bundle(e, universe)
        speed = (e.speed * e.slow_factor
                 * terrain_speed * surface_mult * weather_mult) * dt
        inv_dist = min(speed / dist_xz, 1.0)
        nx = e.position[0] + dx * inv_dist
        nz = e.position[2] + dz * inv_dist
        cell_x, cell_z = math.floor(nx), math.floor(nz)
        # 避免走入海洋（同游荡）：目标格不是陆地则跳过本步（BUG-031）
        if universe.is_land(cell_x, cell_z):
            # 台阶限制（同游荡）：前方抬升超过爬升阈值则不穿岩爬坡；
            # 下落落差超过 fall_limit 同样不跨（视为墙，BUG-102）
            climb_pass = max(1, int(math.floor(
                e.personality.get("climb_limit", 1.5))))
            cur_h = universe.surface_height_at(
                math.floor(e.position[0]), math.floor(e.position[2]))
            ent_h = universe.surface_height_at(cell_x, cell_z)
            if (ent_h - cur_h <= climb_pass
                    and cur_h - ent_h <= e._fall_limit()):
                e.position[0] = nx
                e.position[2] = nz
            else:
                # 回程遇不可爬/不可下台阶：跳到下一路点（侦察怪无挖掘能力，
                # 跳步避免永久卡死；回归行为无敌方目标，影响可忽略）
                e.return_path_index += 1
        else:
            # BUG-104：插值落点非纯陆地（回程直线跨过海洋/海岸格，或
            # 地形在生成回程路后变化）→ 原先无 else 分支：既不移动也不
            # 推进 return_path_index，本分支仅在 dist_sq>=0.25 时到达，
            # 且回程无生命周期/转向超时，侦察怪会永久冻结在原地，永不
            # 回巢、永不置 scout_returned_with_message。跳到下一路点，
            # 与上方不可爬台阶的恢复一致，让回程得以继续或终止。
            e.return_path_index += 1

    _sync_y(e, dt, universe)
    return None

def _noise_direction(e, towers, base):
    """计算噪音方向（指向噪音最大的源）。

    噪音源 = 塔 + 大本营。1/dist² 衰减加权合成方向。
    返回 (dx, dz) 单位不归一化（方向 + 强度）。
    """
    total_dx, total_dz = 0.0, 0.0
    sources = []
    if base and base.active:
        sources.append((base.position[0], base.position[2]))
    for tower in towers:
        if not tower.active:
            continue  # 已被摧毁的塔当帧不再感知/产生噪音
        sources.append((tower.position[0], tower.position[2]))
    if not sources:
        return (0.0, 0.0)
    for sx, sz in sources:
        dx = sx - e.position[0]
        dz = sz - e.position[2]
        dist_sq = dx * dx + dz * dz
        if dist_sq < 1.0:
            return (dx, dz)  # 极近，直接朝它
        w = 1.0 / dist_sq  # 1/dist² 衰减
        total_dx += dx * w
        total_dz += dz * w
    return (total_dx, total_dz)

def _water_safe_heading(e, universe, heading):
    """给定目标 heading，若前方落水则偏转找沿岸方向（不朝海里走）。

    沿 heading 探测前方 PROBE_DIST 格，若任一格是海，
    依次尝试 ±30°/60°/90°/120°/150° 偏转，取第一个前方全陆地的方向。
    全失败则返回原 heading（走到海边再被避水逻辑拦住）。
    """
    cfg = e.scout_cfg or gamedata.STANDARD_SCOUT
    probe = cfg.get("probe_dist", 4)
    cx, cz = math.floor(e.position[0]), math.floor(e.position[2])

    def direction_clear(h):
        dx = math.cos(h)
        dz = math.sin(h)
        for s in range(1, probe + 1):
            ix = cx + int(round(dx * s))
            iz = cz + int(round(dz * s))
            if not universe.is_land(ix, iz):
                return False
        return True

    if direction_clear(heading):
        return heading
    for deg in (30, 60, 90, 120, 150, -30, -60, -90, -120, -150):
        rad = math.radians(deg)
        h2 = heading + rad
        if direction_clear(h2):
            return h2
    return heading
