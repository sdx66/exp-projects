"""entities/behaviors/enemy_wave.py - Enemy 波次移动行为（E3，7.2.1 函数化）。

把 entities/core.py 的 Enemy 波次移动方法原样搬入本模块；7.2.1 起改为
模块级函数（首参 e = Enemy），不再经属性代理。跨行为调用
（physics/pathing/dig/combat）仍经 e._xxx 走 Enemy 一行 wrapper，待 7.2.2
逐个函数化。
"""

import math
import config
import gamedata
from log import get_logger
from sim.entities.behaviors._shared import _seg_hits_cell, tower_gap
from sim.entities.behaviors.enemy_physics import _sync_y, _stand_base_y
from sim.entities.behaviors.enemy_pathing import (_request_repath,
                                              _env_speed_bundle,
                                              apply_water_slip)
from sim.entities.behaviors.enemy_dig import _dig_refused  # 7.2.2b 直调

log = get_logger("entities")


def _update_wave(e, dt, universe, towers_by_cell=None, pathfinder=None):
    """波次怪：沿平滑折线走向大本营；途中遇塔攻击、遇高墙挖掘。

    主流程只做"整帧"级分派：停滞看门狗 → 周期重估 → 途中行走（含脚下
    塔检测/跨入新格检测/墙角侧滑）→ 原地升高挖掘 → 同步 Y → 到达结算。
    各阶段抽成同类私有方法（每次更新各调用一次，内层逐格逻辑保持内联）。
    """
    _stall_watchdog(e, dt, universe, pathfinder)
    pos = e.position
    pp = e.path_points
    px = pos[0]
    pz = pos[2]
    if e.path_index < len(pp):
        # 就近接入后 path_index 已在界内；保留 min 钳制作为重估换路后的
        # 目标刷新（BUG-105 把重估上提，此处统一取当前有效路点）。
        target = pp[min(e.path_index, len(pp) - 1)]
        # ── 前方/脚下塔格检测 → 进入攻击 ──
        if towers_by_cell and _check_tower_cell(e, 
                towers_by_cell, px, pz):
            return None
        tx_w, tz_w, dx, dz = _compute_wave_move(e, universe, pp, target,
                                                     px, pz)
        if dx * dx + dz * dz < 0.25:
            # 已到路点附近：只推进路点索引，本帧不位移（与原逻辑一致）
            e.path_index += 1
        elif _update_new_cell(e, dt, universe, towers_by_cell,
                                   pathfinder, target, tx_w, tz_w, dx, dz):
            return None

    if (e.path_points and e.behavior == "wave"):
        if _update_wave_dig(e, dt, universe, pathfinder):
            return None

    _sync_y(e, dt, universe)

    # 到达大本营——只认地表层抵达：地基下方隧道走到目标格不算攻入，
    # 敌人先被锚定拉回地基面（目标格列顶受 3×3 禁挖守卫，必然可爬回
    # 地表），到位后才结算，防"从大本营下方进入大本营"
    # BUG-105：_request_repath 无解清空路径时 waiting_for_path 为真，
    # 空路径（0>=0）不代表抵达——原地等待，跳过移动与到达结算。
    if not e.waiting_for_path and e.path_index >= len(e.path_points):
        outcome = _settle_reach_base(e, universe)
        if outcome is not None:
            return outcome
    return None

def _settle_reach_base(e, universe):
    """到达大本营结算：竖直隧道守卫 + 水平距离终点校验。

    返回 "reached_base"（已攻入，active 置 False）、None（原地等待/
    未贴近大本营，保持活跃）；脚下低于地基面 2 格以上时先锚定回地表。
    """
    base_y = universe.surface_height_at(
        universe.base_x, universe.base_z) + 1.0
    if e.position[1] < base_y - 2.0:
        return None
    # 终点校验：路径耗尽 ≠ 真到大本营。_generate_path 在无法收敛时会
    # 截断游走（不伪造终点，宁短勿瞬移），敌人停在半路；若仅凭
    # path_index>=len 就结算，会把"半路终点"误判成攻入大本营。
    # 故要求水平距离真的贴近大本营（<2，与 _generate_path 追加目标格
    # 的收敛阈值一致）才结算；否则保持活跃，交由停滞检测→
    # _request_repath 从当前位置重新寻路续接到大本营。
    # 与上方竖直隧道守卫、BUG-105 空路径守卫（waiting_for_path）兼容。
    bdx = e.position[0] - (universe.base_x + 0.5)
    bdz = e.position[2] - (universe.base_z + 0.5)
    if (bdx * bdx + bdz * bdz) ** 0.5 >= 2.0:
        return None
    e.active = False
    return "reached_base"

def _stall_watchdog(e, dt, universe, pathfinder):
    """D2/D3 停滞看门狗 + 周期性路径重估（每帧调用）。

    判据 = 净位移与挖掘进度在 PATH_WAIT_STUCK_SECONDS 内均无推进
    （长挖掘会话 XZ 钉住属正常，见 _dug_count/dig_progress）。命中后
    强制过期重规划，且下次重规划局部优先（_force_local）；同一
    world_version 内重试配额 PATH_WAIT_MAX_ATTEMPTS，耗尽则清空路径
    原地待援（blocked=True），地形版本变化后自动恢复。
    """
    px, pz = e.position[0], e.position[2]
    dig_sig = (round(e.dig_progress, 3), e._dug_count)
    if e._stall_pos is None:
        e._stall_pos = (px, pz)
        e._stall_t = e.time
        e._stall_dig = dig_sig
    else:
        ddx = px - e._stall_pos[0]
        ddz = pz - e._stall_pos[1]
        if ddx * ddx + ddz * ddz >= 0.25 or dig_sig != e._stall_dig:
            e._stall_pos = (px, pz)
            e._stall_t = e.time
            e._stall_dig = dig_sig
            e.blocked = False
        elif (e.time - e._stall_t
                >= config.PATH_WAIT_STUCK_SECONDS):
            _stall_handle_stuck(e, universe, px, pz)
    e.repath_timer -= dt
    if e.repath_timer <= 0:
        e.repath_timer = config.PATH_REPATH_CHECK_INTERVAL
        if (pathfinder is not None
                and e.path_version != universe.world_version):
            _request_repath(e, universe, pathfinder)

def _stall_handle_stuck(e, universe, px, pz):
    """看门狗判停后的三级处置：限期重规划 / 置阻塞 / 周期性重试。"""
    if e._stall_version != universe.world_version:
        e._stall_version = universe.world_version
        e._stall_tries = 0
    if e._stall_tries < config.PATH_WAIT_MAX_ATTEMPTS:
        e._stall_tries += 1
        e._stall_t = e.time
        e._stall_pos = (px, pz)
        # 强制过期 + 立即触发：本帧走下面的周期重估分支；
        # 局部优先可避开"同一变体被反复采纳"的空转。
        e.path_version = -1
        e.repath_timer = 0.0
        e._force_local = True
    elif not e.blocked:
        e.blocked = True
        e._blocked_t = e.time
        # 停止空转：清空路径原地待援（到达判定据此跳过，BUG-105）
        e.path = None
        e.all_paths = []
        e.path_points = ()
        e.waiting_for_path = True
        e.path_version = universe.world_version
        log.warning("[enemy] 阻塞: %s@(%s,%s) sid=%s 停滞重试 %s 次仍无进展，"
                    "原地待援（地形变化后自动重估）",
                    e.type_name,
                    f"{e.position[0]:.1f}", f"{e.position[2]:.1f}",
                    e.home_spawner_id,
                    config.PATH_WAIT_MAX_ATTEMPTS)
    elif (e.time - e._blocked_t
            >= config.PATH_BLOCKED_RETRY_SECONDS):
        # R5.5：blocked 周期性重试——原地待援不再干等地形版本
        # 变化（击退进坑后没有新地形事件就一直站桩）。每 10s
        # 给一次强制重规划机会；无解会再次走满重试预算回阻塞。
        e._blocked_t = e.time
        e.blocked = False
        e._stall_tries = 0
        e.path_version = -1
        e.repath_timer = 0.0
        e._force_local = True

def _check_tower_cell(e, towers_by_cell, px, pz):
    """脚下/所在格若有同层活塔且在攻击射程内 → 进入 attack_tower。

    返回 True 表示已切换行为（调用方本帧结束）。同层判定：隧道/拱洞里
    的敌人隔着完整地面，不攻击地表的塔。射程按**塔体表面**间距判定：
    开采塔 3x3 平台半宽 1.35m，按其足迹角落格用塔心距离会漏触发，
    敌人可能横穿平台；表面间距对 1x1 塔与旧口径等效（脚下格就是塔格）。
    """
    ax = math.floor(px)
    az = math.floor(pz)
    tower = towers_by_cell.get((ax, az))
    if tower is not None and tower.active \
            and abs(tower.position[1] - e.position[1]) <= 1.5:
        reach = float(e.attack_cfg.get(
            "range", config.PATH_SIEGE_DEFAULT_RANGE)) + 0.2
        if tower_gap(tower, px, pz) <= reach:
            e.behavior = "attack_tower"
            e.attack_target = tower
            e.attack_timer = 0.0
            return True
    return False

def _compute_wave_move(e, universe, pp, target, px, pz):
    """计算本帧移动目标点与位移向量，含个人化偏移与 R5.5 墙角侧滑。

    返回 (tx_w, tz_w, dx, dz)：目标点世界坐标与指向它的位移向量
    （已含侧滑修正）。最后几格内偏移线性收敛到 0，避免横向噪声把敌人
    甩到大本营外面凭空消失。
    """
    # 个人化偏移：正弦摆动 + 固定偏移，沿路径段法线方向施加
    wobble = math.sin(e.time * e.wobble_freq + e.wobble_phase) * e.wobble_amp
    total = len(pp)
    tail = min(8, total)
    remain = max(0, total - e.path_index - 1)
    converge = 1.0 if tail == 0 else min(1.0, remain / tail)
    nx, nz = _wave_segment_normal(e, pp, total)
    offset = (e.path_noise + wobble * 0.3) * converge
    # 限幅到 0.3：敌人盒 0.4 宽(半宽0.2)，0.3 偏移使敌人完全落在路径
    # 走廊内，不会伸进相邻格的塔体
    offset = max(-0.3, min(0.3, offset))
    tx_w = target[0] + nx * offset
    tz_w = target[2] + nz * offset
    dx = tx_w - px
    dz = tz_w - pz
    dx, dz = _apply_corner_slide(e, pp, px, pz, dx, dz)
    return tx_w, tz_w, dx, dz

def _wave_segment_normal(e, pp, total):
    """路径段方向 → 垂直单位向量（用于施加横向个人化偏移）。"""
    prev = None
    seg = None
    if 0 < e.path_index < total:
        prev = pp[e.path_index - 1]
        seg = pp[e.path_index]
    elif e.path_index + 1 < total:
        prev = pp[e.path_index]
        seg = pp[e.path_index + 1]
    if prev is not None and seg is not None:
        sdx = seg[0] - prev[0]
        sdz = seg[2] - prev[2]
        sdist = (sdx * sdx + sdz * sdz) ** 0.5
        if sdist > 1e-6:
            return -sdz / sdist, sdx / sdist
    return 0.0, 1.0

def _apply_corner_slide(e, pp, px, pz, dx, dz):
    """R5.5 墙角侧滑：贴墙卡盒沿时混入墙面切线分量滑过墙角再直行。

    去穿透把盒沿顶住的墙格若不在路点线段上（路点斜穿可攀格、墙角卡盒
    沿），直行只会被顶回原地抖动 → 取与路点方向同向的切线一支修正位移。
    挡路墙不在此列——交给贴墙触发挖掘/断路重寻路。
    """
    if not (e._depen_cells and pp and e.path_index < len(pp)):
        return dx, dz
    wp0 = pp[min(e.path_index, len(pp) - 1)]
    d_ = math.hypot(dx, dz)
    if d_ <= 1e-6:
        return dx, dz
    ux_, uz_ = dx / d_, dz / d_
    slide_x = slide_z = 0.0
    for (ccx, ccz) in e._depen_cells:
        cx_ = ccx + 0.5 - px
        cz_ = ccz + 0.5 - pz
        if _seg_hits_cell(px, pz, wp0[0] - px,
                                wp0[2] - pz, ccx, ccz):
            continue  # 挡路墙：触发挖掘/断路，不侧滑
        nd_ = math.hypot(cx_, cz_)
        if nd_ <= 1e-6:
            continue
        nx_, nz_ = cx_ / nd_, cz_ / nd_  # 指向墙的法线
        if nx_ * ux_ + nz_ * uz_ <= 0.1:
            continue  # 非迎面墙（身后/纯切向）：无需侧滑
        tx_, tz_ = -nz_, nx_
        if tx_ * ux_ + tz_ * uz_ < 0:
            tx_, tz_ = -tx_, -tz_
        slide_x += tx_
        slide_z += tz_
    if slide_x or slide_z:
        dx += slide_x * d_ * 0.8
        dz += slide_z * d_ * 0.8
    return dx, dz

def _update_new_cell(e, dt, universe, towers_by_cell, pathfinder,
                     target, tx_w, tz_w, dx, dz):
    """沿位移推进一格并做"进入新格检测"（塔攻击 / 落差墙 / 触发挖掘）。

    返回 True 表示本帧行为已切换或断路（调用方结束）；False 表示已把
    位置写入平滑步落点（平滑段可跨几十格，必须逐帧查踏入格）。
    """
    px = e.position[0]
    pz = e.position[2]
    # 类型化速度：群系覆盖 × 表面方块亲和 × 天气（一次取格）
    terrain_speed, surface_mult, weather_mult = _env_speed_bundle(e, universe)
    speed = (e.speed * e.slow_factor * terrain_speed
             * surface_mult * weather_mult)
    dist = (dx * dx + dz * dz) ** 0.5
    step = speed * dt
    inv = step / dist
    if inv >= 1.0:
        nx_w, nz_w = tx_w, tz_w
    else:
        nx_w = px + dx * inv
        nz_w = pz + dz * inv
    cur_cx = math.floor(px)
    cur_cz = math.floor(pz)
    ent_cx = math.floor(nx_w)
    ent_cz = math.floor(nz_w)
    if (ent_cx, ent_cz) != (cur_cx, cur_cz):
        stop, nx_w, nz_w = _wave_enter_cell(e, 
            universe, towers_by_cell, pathfinder, target,
            cur_cx, cur_cz, ent_cx, ent_cz, nx_w, nz_w, speed, dt)
        if stop:
            return True
    e.position[0] = nx_w
    e.position[2] = nz_w
    # B6+B7：浅水漂流（Stage 1 海洋流=0 no-op；河流场 Stage 2 生效）
    apply_water_slip(e, universe, dt)
    return False

def _wave_enter_cell(e, universe, towers_by_cell, pathfinder, target,
                     cur_cx, cur_cz, ent_cx, ent_cz, nx_w, nz_w, speed, dt):
    """跨入新格的逐项守卫：塔攻击 → fall_limit 硬限 → 触发挖掘。

    返回 (stop, nx_w, nz_w)：stop=True 表示本帧行为已切换/断路（调用方
    结束）；stop=False 表示放行，nx_w/nz_w 为最终落点（落差重试成功时
    会被改写为无偏移落点，随后照常写回并继续本帧后续流程）。
    """
    if towers_by_cell:
        tower = towers_by_cell.get((ent_cx, ent_cz))
        # 同层判定（同 wave 脚下检测）：跨层（如隧道里经过
        # 地表塔格）不进入攻击，照常通行
        if tower is not None and tower.active \
                and abs(tower.position[1] - e.position[1]) <= 1.5:
            e.behavior = "attack_tower"
            e.attack_target = tower
            e.attack_timer = 0.0
            return True, nx_w, nz_w
    pers = e.personality
    c = e._pers_cache
    if c is not None and c[0] is pers:
        climb_pass = c[1]
        dig_power = c[2]
    else:
        climb_pass = max(1, int(math.floor(
            pers.get("climb_limit", 1.5))))
        dig_power = e._dig_power()
        e._pers_cache = (pers, climb_pass, dig_power)
    h_cur = universe.surface_height_at(cur_cx, cur_cz)
    h_ent = universe.surface_height_at(ent_cx, ent_cz)
    # fall_limit 硬限：目标格比脚下低超过 fall_limit → 视为墙
    # 拒绝跨入（与 A* 下行硬禁行、运行时重力下落对齐，BUG-102）。
    # 断路重寻路（改道），与 climb_pass 的"挖不动"拒绝路径一致。
    if h_cur - h_ent > e._fall_limit():
        retried, nx_w, nz_w = _wave_fall_retry(e, 
            universe, pathfinder, target, cur_cx, cur_cz, h_cur,
            climb_pass, speed, dt)
        if not retried:
            return True, nx_w, nz_w
        # 重试成功：改用无偏移落点，继续本帧爬升判定与写回（不 return）
    if h_ent - h_cur > climb_pass:
        stop = _wave_dig_trigger(e, universe, pathfinder, ent_cx, ent_cz,
                                      h_cur, dig_power)
        if stop:
            return True, nx_w, nz_w
    return False, nx_w, nz_w

def _wave_fall_retry(e, universe, pathfinder, target, cur_cx, cur_cz,
                     h_cur, climb_pass, speed, dt):
    """跨入格落差超 fall_limit：退回无偏移瞄准重试本步，仍非法才断路。

    D5 偏移瞄准副作用：法线摆动偏移（±0.3）会把瞄准点从路径点侧移，可能
    让"这一步"落进相邻的非法落差格；而 A*/_approach_ok 校验的是**无偏移
    直线**（路径点本身可达）。若因此每帧断路→重规划→投影回同一路径点→
    再偏移，敌人会"有路径却零位移"永久空转（实测 seed3091 高山区域
    23 个组合）。

    返回 (retried, nx0, nz0)：retried=True 时 (nx0, nz0) 为无偏移合法落点
    （调用方改写本帧落点并继续）；retried=False 表示已断路重寻路。
    """
    px = e.position[0]
    pz = e.position[2]
    ddx0 = target[0] - px
    ddz0 = target[2] - pz
    dist0 = (ddx0 * ddx0 + ddz0 * ddz0) ** 0.5
    if dist0 > 1e-6:
        step0 = min(speed * dt, dist0)
        nx0 = px + ddx0 / dist0 * step0
        nz0 = pz + ddz0 / dist0 * step0
        c0x = math.floor(nx0)
        c0z = math.floor(nz0)
        if (c0x, c0z) == (cur_cx, cur_cz):
            return True, nx0, nz0
        h0 = universe.surface_height_at(c0x, c0z)
        if (h_cur - h0 <= e._fall_limit()
                and h0 - h_cur <= climb_pass):
            return True, nx0, nz0
    # 重试失败：断路重规划
    e.path_version = -1
    if pathfinder is not None:
        _request_repath(e, universe, pathfinder)
    return False, px, pz

def _wave_dig_trigger(e, universe, pathfinder, ent_cx, ent_cz, h_cur,
                      dig_power):
    """跨入格抬升超爬升阈值 → 触发挖掘会话，或"挖不动"则断路重寻路。

    返回 True 表示本帧行为已切换（进挖掘）或断路；None 表示不能挖但理论
    上 A* 已保证不发生（兜底照常通过）。
    """
    if (universe.dig_forbidden_at(ent_cx, ent_cz)
            or not universe.is_land(ent_cx, ent_cz)
            or universe.enemy_dig_refused(
                ent_cx, ent_cz, h_cur + 1)):
        # "挖不动/不该挖"的地方（大本营 5×5 禁挖区 / 海洋
        # 非陆地柱 / D2 平台守卫区低于平台-1 的开挖，
        # dig_front_block 或 _update_dig 守卫必拒）：不挖
        # 也不穿。穿过去会靠锚定从地基里攀爬钻出（"地面
        # 完好从地下钻出来"）或进入注定空转的挖掘会话；
        # A* 的 no_dig_mask / land / dig_floor 约束已不
        # 规划这种边（BUG-101/D2），这里属旧路/平滑侧漏
        # 兜底——断路并立即强制重寻路（若重寻路也无解，
        # _request_repath 会清空路径让敌人原地等待）。
        e.path_version = -1
        if pathfinder is not None:
            _request_repath(e, universe, pathfinder)
        return True
    if dig_power > 0:
        # 基准面必须在触发当帧快照：下一帧再按"当前格"
        # 采样会把拥挤推挤后的高柱地表当成通道底，导致
        # 挖高处方块/被顶到墙顶（_update_dig 只保留旧存档
        # 兜底）。_stand_base_y 会区分拱顶站立与半空。
        base_y = _stand_base_y(e, universe)
        e.behavior = "dig"
        e.dig_target = (ent_cx, ent_cz)
        e.dig_progress = 0.0
        e._dug_count = 0
        e.dig_y = None
        e.dig_base_y = base_y
        e.dig_passed = False
        # 立即钉住身体高度到起始地表（修复被 _sync_y 顶到墙顶）
        e.position[1] = base_y + 1.0
        return True
    # 不能挖：理论上 A* 已保证不发生（兜底照常通过）
    return None

def _update_wave_dig(e, dt, universe, pathfinder):
    """原地升高（盘山路/坑内兜底）与 R5.5 贴墙触发挖掘。

    返回 True 表示已进入挖掘会话或断路重寻路（本帧结束）。挖掘每次只抬
    1 层（_update_dig 的 base+1 台阶语义），多列/单列高崖可由此逐级爬上
    ——否则敌人会陷在柱/坑内永远"走不动"。
    """
    pers = e.personality
    c = e._pers_cache
    if c is not None and c[0] is pers:
        climb_pass = c[1]
        dig_power = c[2]
    else:
        climb_pass = max(1, int(math.floor(
            pers.get("climb_limit", 1.5))))
        dig_power = e._dig_power()
        e._pers_cache = (pers, climb_pass, dig_power)
    if dig_power <= 0:
        return False
    ox = math.floor(e.position[0])
    oz = math.floor(e.position[2])
    stand = _stand_base_y(e, universe)
    if (universe.surface_height_at(ox, oz) - stand > climb_pass
            and not _dig_refused(universe, ox, oz,
                                      stand + 1)):
        e.behavior = "dig"
        e.dig_target = (ox, oz)
        e.dig_progress = 0.0
        e._dug_count = 0
        e.dig_y = None
        e.dig_base_y = stand
        e.dig_passed = False
        return True
    return _wave_dig_wallside(e, universe, pathfinder, stand, climb_pass)

def _wave_dig_wallside(e, universe, pathfinder, stand, climb_pass):
    """R5.5 贴墙触发挖掘：卡在"我→路点"线段上的可挖高墙即刻开挖。

    安全距离去穿透把盒沿挡在墙面外 half+margin 处，中心永远进不了墙格 →
    上方"跨格进墙才挖"的触发永不命中，敌人贴墙站桩（探针 seed79 tank 实
    锤）。返回 True 表示已进挖掘或断路重寻路。
    """
    if not (e._depen_cells and e.path_points
            and e.path_index < len(e.path_points)):
        return False
    wp = e.path_points[min(e.path_index,
                              len(e.path_points) - 1)]
    wx_ = wp[0] - e.position[0]
    wz_ = wp[2] - e.position[2]
    for (ccx, ccz) in e._depen_cells:
        if universe.surface_height_at(ccx, ccz) - stand \
                <= climb_pass:
            continue  # 台阶/立足点：瞬登可达，不该被推离
        if not _seg_hits_cell(e.position[0],
                                    e.position[2],
                                    wx_, wz_, ccx, ccz):
            continue  # 不在路点线段上：贴墙平行/斜擦的侧壁
        if (universe.dig_forbidden_at(ccx, ccz)
                or not universe.is_land(ccx, ccz)
                or _dig_refused(universe, ccx, ccz,
                                     stand + 1)):
            # 不可挖高墙挡路：与跨格触发的拒绝路径一致，
            # 立即断路重寻路（改道），绝不贴墙抖动空转。
            e.path_version = -1
            if pathfinder is not None:
                _request_repath(e, universe, pathfinder)
            return True
        e.behavior = "dig"
        e.dig_target = (ccx, ccz)
        e.dig_progress = 0.0
        e._dug_count = 0
        e.dig_y = None
        e.dig_base_y = stand
        e.dig_passed = False
        return True
    return False
