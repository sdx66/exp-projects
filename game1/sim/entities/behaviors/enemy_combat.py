"""entities/behaviors/enemy_combat.py - Enemy combat 行为（E4）。

把 entities/core.py 的 Enemy combat 方法原样搬入本模块；7.2.2 函数化后
不再有属性代理，e.X 即 enemy.X。Enemy 保留一行委托（temporary_wrappers.md，
Stage 6 删）。
"""

import math
import config
import gamedata
from log import get_logger
from sim.entities.core import _seg_hits_cell, _SLOW_EPS
from sim.entities.behaviors._shared import tower_body_half, tower_gap
from sim.entities.behaviors.enemy_physics import _sync_y, _knockback_pos_ok  # 7.2.1c 直调
from sim.entities.behaviors.enemy_pathing import _env_speed_bundle  # 7.2.2a 直调
from sim.entities.behaviors.enemy_dig import _end_dig  # 7.2.2b 直调

log = get_logger("entities")


"""Enemy combat 行为。"""

def _push_out_of_tower(e, t):
    """敌人身体盒与塔体重叠时，沿最小穿透轴把身体推到塔体表面之外。

    只在同层（|dy|<=1.5）调用。用半径 half+margin 推出，留出与
    ENEMY_DEPENETRATE_MARGIN 同口径的间隙；返回是否发生位移。
    """
    margin = config.ENEMY_DEPENETRATE_MARGIN
    hx, hz = tower_body_half(t)
    half = e.width_m * 0.5 + margin
    dx = e.position[0] - t.position[0]
    dz = e.position[2] - t.position[2]
    need_x = hx + half - abs(dx)
    need_z = hz + half - abs(dz)
    if need_x <= 0.0 or need_z <= 0.0:
        return False
    if need_x <= need_z:
        sx = 1.0 if dx >= 0.0 else -1.0
        e.position[0] += sx * (need_x + 1e-6)
    else:
        sz = 1.0 if dz >= 0.0 else -1.0
        e.position[2] += sz * (need_z + 1e-6)
    return True


def _update_attack_tower(e, dt, universe, pathfinder=None):
    """近战拆塔：贴身并按 attack 配置周期伤害，塔倒后回 wave。

    站位口径：`gap` = 敌人中心到**塔体表面**的水平间距（不是塔心）。
    开采塔平台半宽 1.35m，按塔心 reach*0.6≈0.9m 会把敌人放进平台内部；
    改为表面间距后敌人站到平台外沿攻击。被击退/旧档挤进塔体的敌人
    先沿最小穿透轴推出到表面外，再进入正常逼近/攻击流程。
    """
    tower = e.attack_target
    if tower is None or not tower.active:
        e.attack_target = None
        e.behavior = "wave"
        e.path_version = -1  # 塔已不在，尽快重估路线
        return None
    reach = float(e.attack_cfg.get("range",
                                      config.PATH_SIEGE_DEFAULT_RANGE))
    dy = tower.position[1] - e.position[1]
    # 身体嵌进塔体（被击退/旧逻辑推进/开采塔宽平台）：先推出到表面外。
    if abs(dy) <= 1.5 and _push_out_of_tower(e, tower):
        _sync_y(e, dt, universe)
    gap = tower_gap(tower, e.position[0], e.position[2])
    if abs(dy) > 1.5 or gap > reach + 1.0:
        # 目标超出追击范围或不在同层（锚定跨层变化）：回 wave 重新判定
        e.attack_target = None
        e.behavior = "wave"
        return None
    if gap > reach * 0.6:
        # 贴身移动（R1-B3：与 wave 移动一致，补上 surface/weather 倍率）。
        # 朝塔体表面最近点走：宽平台从任一侧都能贴到外沿，而不是挤向塔心。
        hx, hz = tower_body_half(tower)
        tcx = min(max(e.position[0], tower.position[0] - hx),
                  tower.position[0] + hx)
        tcz = min(max(e.position[2], tower.position[2] - hz),
                  tower.position[2] + hz)
        dx = tcx - e.position[0]
        dz = tcz - e.position[2]
        d = (dx * dx + dz * dz) ** 0.5
        terrain_speed, surface_mult, weather_mult = _env_speed_bundle(e, universe)
        step = (e.speed * e.slow_factor
                * terrain_speed * surface_mult * weather_mult) * dt
        adv = min(step, d)
        nx = e.position[0] + dx / d * adv
        nz = e.position[2] + dz / d * adv
        # 追击不经跨入检测：前方若抬升超过爬升阈值，不穿岩追击——
        # 断路回 wave 重寻路（A* 会给出含挖掘的可行围攻路线）
        c = e._pers_cache
        if c is not None and c[0] is e.personality:
            climb_pass = c[1]
        else:
            climb_pass = max(1, int(math.floor(
                e.personality.get("climb_limit", 1.5))))
        if (universe.surface_height_at(math.floor(nx), math.floor(nz))
                - universe.surface_height_at(math.floor(e.position[0]),
                                             math.floor(e.position[2]))
                > climb_pass):
            e.attack_target = None
            e.behavior = "wave"
            e.path_version = -1
            return None
        # fall_limit 硬限：追击前方下落落差超限 → 同样不跨（视为墙），
        # 弃攻回 wave 重寻路，与上爬拒绝对称（BUG-102）。
        if (universe.surface_height_at(math.floor(e.position[0]),
                                       math.floor(e.position[2]))
                - universe.surface_height_at(math.floor(nx), math.floor(nz))
                > e._fall_limit()):
            e.attack_target = None
            e.behavior = "wave"
            e.path_version = -1
            return None
        e.position[0] = nx
        e.position[2] = nz
        _sync_y(e, dt, universe)
        # 移动后重算表面间距：伤害只在实际射程内生效（避免探测圈边缘开火）
        gap = tower_gap(tower, e.position[0], e.position[2])
    e.attack_timer -= dt
    if e.attack_timer <= 0 and gap <= reach:
        e.attack_timer = float(e.attack_cfg.get("cooldown", 1.2))
        destroyed = tower.take_damage(float(e.attack_cfg.get("damage", 4)))
        if destroyed:
            # 塔倒：游戏侧清理塔格并 bump world_version，这里只切回行走
            e.attack_target = None
            e.behavior = "wave"
            e.path_version = -1
    return None

def apply_knockback(e, impulse, dir_x, dir_z, shooter_y,
                    universe, damage=0.0):
    """按命中冲量击退敌人（Projectile 命中时调用）。

    impulse: 冲量(N·s)；(dir_x, dir_z): 弹道水平方向（不需归一）；
    shooter_y: 射手 y——比目标高 ≥KNOCKBACK_HIGHGROUND_DROP 视为
    "高地打低地"，位移 ×KNOCKBACK_HIGHGROUND_MULT（重力势能加持）；
    damage: 本次命中伤害（被完全卡死时按比例追加挤压伤害）。
    返回实际位移（米，0=卡死未动）。
    """
    kb = impulse
    if kb <= 0:
        return 0.0
    if (shooter_y is not None
            and shooter_y - e.position[1] >= config.KNOCKBACK_HIGHGROUND_DROP):
        kb *= config.KNOCKBACK_HIGHGROUND_MULT
    dist = kb / max(1.0, e.mass_kg) * config.KNOCKBACK_STAGGER_TIME
    n = (dir_x * dir_x + dir_z * dir_z) ** 0.5
    if dist <= 1e-4 or n <= 1e-6:
        return 0.0
    ux = dir_x / n
    uz = dir_z / n
    # dig 会话先结束（会话基准面绑定所在格，被推走会破坏会话），
    # 之后 can_step_aside_to 的 dig 拒推分支也不再触发。
    if e.behavior == "dig":
        _end_dig(e, universe)
        e.behavior = "wave"
    moved = 0.0
    for frac in (1.0,) + tuple(config.KNOCKBACK_FALLBACK_STEPS):
        cand = frac * dist
        nx = e.position[0] + ux * cand
        nz = e.position[2] + uz * cand
        if _knockback_pos_ok(e, universe, nx, nz):
            e.position[0] = nx
            e.position[2] = nz
            moved = cand
            break
    if moved <= 0.0 and damage > 0:
        # 完全卡死（贴墙角/隧道内）：挤压伤害（撞出内伤）
        e.take_damage(damage * config.KNOCKBACK_CRUSH_DMG_RATIO,
                         cause="crush")
    # 强制打断寻路：下一帧重算（-1 仅标记过期，置 repath_timer=0 加速）
    e.path_version = -1
    e.repath_timer = 0.0
    e.stagger_timer = config.ENEMY_STAGGER_TIME
    # 被击退即位移≥回退步长或原地：看门狗判据（0.25m 净位移）大概率
    # 复位，但 blocked 态还要显式解除——原地待援的敌人被轰一炮后应当
    # 立刻重新寻路，而不是干等 10s 周期重试。
    e.blocked = False
    return moved

def _tick_slows(e, dt):
    """推进所有减速效果并重算生效因子（C1 修复的核心）。

    语义：每个减速效果拥有**自己的剩余时长**，互不拉长/缩短。任一时刻
    敌人实际以"当前所有未到期效果中 factor 最小(最强)"者移动；该最强
    效果到期后自动回落到次强(或 1.0)，不会把强因子锁到弱减速的时长上。
    主槽 slow_factor/slow_timer 始终重算为当前最强效果（供移动/存档）；
    其余并存效果保留在非序列化的 _slow_extra 各自独立计时。
    """
    slots = []
    # 主槽（可能与存档直接恢复的值一致）；EPS 兜住浮点累计误差
    if e.slow_timer > _SLOW_EPS and e.slow_factor < 1.0:
        rem = e.slow_timer - dt
        if rem > _SLOW_EPS:
            slots.append([e.slow_factor, rem])
    # 附加槽各自独立计时
    for f, rem in getattr(e, "_slow_extra", ()):
        r = rem - dt
        if r > _SLOW_EPS and f < 1.0:
            slots.append([f, r])
    if slots:
        strongest = min(slots, key=lambda s: s[0])
        e.slow_factor = strongest[0]
        e.slow_timer = strongest[1]
        e._slow_extra = [s for s in slots if s is not strongest]
    else:
        e.slow_factor = 1.0
        e.slow_timer = 0.0
        e._slow_extra = []

def apply_slow(e, factor, duration):
    """应用减速效果（C1：多减速各自独立计时，生效因子取最强）。

    语义：新效果加入"活跃减速集合"，每个效果保留自己的时长。敌人随后
    以集合中 factor 最小(最强)者移动；最强效果到期后回落到次强/1.0，
    既不会把强因子锁到弱减速的时长(超减速)，也不会因强效果清零而丢掉
    已生效的弱减速(欠减速)。factor>=1.0 或 duration<=0 视为非减速忽略。
    兼容性：不新增序列化字段——主槽 slow_factor/slow_timer 即当前最强
    效果（旧格式直接可读）；并存弱效果存于非序列化 _slow_extra，读档后
    仅恢复最强效果（并存弱减速丢失，属可接受的轻微损失）。
    """
    factor = float(factor)
    duration = float(duration)
    if factor >= 1.0 or duration <= 0.0:
        return  # 非减速或无时长：不产生效果
    slots = []
    if e.slow_timer > _SLOW_EPS and e.slow_factor < 1.0:
        slots.append([e.slow_factor, e.slow_timer])
    slots.extend([s for s in getattr(e, "_slow_extra", ())
                  if s[1] > _SLOW_EPS and s[0] < 1.0])
    slots.append([factor, duration])
    strongest = min(slots, key=lambda s: s[0])
    e.slow_factor = strongest[0]
    e.slow_timer = strongest[1]
    e._slow_extra = [s for s in slots if s is not strongest]
