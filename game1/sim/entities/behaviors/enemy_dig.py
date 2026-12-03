"""entities/behaviors/enemy_dig.py - Enemy dig 行为（E4）。

把 entities/core.py 的 Enemy dig 方法原样搬入本模块；7.2.2 函数化后
不再有属性代理，e.X 即 enemy.X。Enemy 保留一行委托（temporary_wrappers.md，
Stage 6 删）。
"""

import math
import config
import gamedata
from log import get_logger
from blocks import BLOCK_ID, is_solid, get_block
from sim.entities.core import _seg_hits_cell
from sim.entities.behaviors.enemy_physics import _stand_base_y  # 7.2.1c 直调
from sim.entities.behaviors.enemy_pathing import (_request_repath, _env_speed_bundle)  # 7.2.2a 直调

log = get_logger("entities")


"""Enemy dig 行为。"""

def _end_dig(e, universe):
    """结束挖掘会话：本次会话实际改变了地形（削过格或改低了通行高度）
    则统一推进 world_version（BUG-103：mark_passage 单独降列顶也要 bump，
    否则寻路缓存不失效，敌人会拿到过期路径就地断路）。"""
    if e._dug_count > 0 or getattr(e, "_dig_marked_passage", False):
        universe.bump_world_version()
        e._dug_count = 0
        e._dig_marked_passage = False
    e.dig_target = None
    e.dig_y = None
    e.dig_base_y = None
    e.dig_passed = False

def _dig_block_present(e, universe, x, y, z):
    """(x, y, z) 是否为可挖实体方块（非 air/水/岩浆/基岩）。"""
    blk = universe.get_block(x, y, z)
    return blk not in (BLOCK_ID["air"], BLOCK_ID["water"],
                       BLOCK_ID["lava"], BLOCK_ID["bedrock"])

@staticmethod
def _dig_refused(universe, x: int, z: int, stand_y=None) -> bool:
    """(x, z) 列是否属于"挖不动/不该挖"的地方（dig_front_block 必定拒绝，
    或开挖会触发平台守卫）。

    BUG-101/104：与 world.dig_block_id 的守卫对齐——
      1. 大本营 5×5 禁挖区：任何深度不可挖（dig_forbidden_at）；
      2. 非陆地/海洋柱：_is_land_pure 失败，dig_block_id 直接拒绝。
    D2（平台挖掘守卫）：stand_y = 本次挖掘将标记的通行高度（_update_dig
    调用方传 base+1；原地盘山路调用方传 stand+1）。平台圆盘内该高度低于
    平台高度-1 的开挖会把自己锁在平台边缘（回环爬升 >climb_pass 且
    平台内禁挖 → 永久等待），与 pathfinding.astar 的 dig_floor 同源拒绝。
    其余拒绝（基岩 y<2、空气/水/岩浆方块）由 _dig_block_present /
    y>=2 守卫覆盖，不会走到 dig_front_block。
    命中即代表"需要挖的经过那里，然后挖不动/不该挖"——敌人必须改道，
    绝不能原地空转（旧实现会在 dig_progress 循环里永远转圈）。
    """
    if universe.dig_forbidden_at(x, z):
        return True
    if not universe.is_land(x, z):
        return True
    if stand_y is not None and universe.enemy_dig_refused(x, z, stand_y):
        return True
    return False

def _abort_dig_refused(e, universe, pathfinder):
    """目标列"挖不动"：结束会话、断路并强制重寻路（BUG-101）。

    与 wave 级守卫（进入禁挖区断路）语义一致，这里覆盖所有
    dig_block_id 拒绝原因（大本营 5×5 / 海洋柱 / 基岩 / 未来新增
    规则），保证任何"需要挖的经过那里，然后挖不动"的情况都不会
    让敌人空转：重寻路有解 → 绕行；无解 → 清路径原地等待。
    """
    _end_dig(e, universe)
    e.behavior = "wave"
    e.path_version = -1
    if pathfinder is not None:
        _request_repath(e, universe, pathfinder)

def _finish_dig(e, universe, pathfinder):
    """结束掘进会话：地形有变（削过格或改低通行高度）则统一 bump 版本、
    回 wave 并请求重估路线（BUG-103 使 mark_passage 单独降列顶也触发重估）。"""
    changed = e._dug_count > 0 or getattr(e, "_dig_marked_passage", False)
    _end_dig(e, universe)
    e.behavior = "wave"
    e.path_version = -1
    if changed and pathfinder is not None:
        _request_repath(e, universe, pathfinder)

def _dig_session_setup(e, universe):
    """掘进会话前置守卫与基准面初始化。

    返回 (tx, tz, base, climb_pass) 表示会话继续；返回 None 表示会话应
    结束（目标已清空或无挖掘能力 → 回 wave）。会话基准面在触发时已快照，
    旧存档缺该字段时按当前站立面兜底；全程钉住身体高度在通道内
    （不 _sync_y，避免被列顶顶起）。
    """
    if e.dig_target is None:
        _end_dig(e, universe)
        e.behavior = "wave"
        return None
    dig_power = e._dig_power()
    if dig_power <= 0:
        _end_dig(e, universe)
        e.behavior = "wave"
        return None
    climb_pass = max(1, int(math.floor(
        e.personality.get("climb_limit", 1.5))))
    # 会话基准面：触发时已快照；旧存档没有该字段时按当前站立面兜底。
    if e.dig_base_y is None:
        e.dig_base_y = _stand_base_y(e, universe)
    base = e.dig_base_y
    # 掘进全程钉住身体高度在通道内（不 _sync_y，避免被列顶顶起）
    e.position[1] = float(base) + 2.0
    tx, tz = e.dig_target
    return tx, tz, base, climb_pass

def _update_dig(e, dt, universe, pathfinder=None):
    """掘进式爬坡挖掘前方高墙：只挖"紧邻上方头顶"（base+2）与
    "头顶上方第二块"（base+3）两块空间，然后把目标列通行高度标为
    base+1——敌人因此**上抬一层**（BUF-104 盘山路：挖一格升一格，
    连续多格即可沿山坡/崖壁逐级爬升，不再"隧道永远在自己高度"）。
    顺序：先削前方头部空间，削空即向前走；走进墙列后若头顶还压着
    方块（base+3）再挖；两块都空后把目标列通行高度标记为 base+1
    （surface_override），上方悬空块保留（拱门视觉），会话结束统一
    bump 版本。

    相比旧行为（削 base+1/base+2、通行高=base 的等高层隧道）：
    base+1 实心块保留 = 迈上一格的台阶面；敌人从 base 站到 base+1，
    通道截面（base+2/base+3 两块）真实挖空，仍是可见小通道。
    各阶段抽成同类私有方法（每次更新各调用一次，阶段内逻辑保持内联）。
    """
    setup = _dig_session_setup(e, universe)
    if setup is None:
        return None
    tx, tz, base, climb_pass = setup
    # 早退守卫：尚未打通前，目标列顶-基准 ≤ 可爬高差 → 台阶已可上，结束
    # （保持 <= climb_pass：1 格台无需挖掘即可走；≥2 才进入本会话，
    # 否则 2 格台会每帧触发-早退无限循环）。
    # 本会话已经削过块时跳过：削 base+2/base+3 后列顶自然降到 base+1/2，
    # 若此时早退，敌人还没走进墙列就结束（工作顺序改为"先削上方再进列"
    # 后，2/3 格墙会在这里被截断，敌人停在墙外）。
    if (not e.dig_passed and getattr(e, "_dug_count", 0) == 0
            and universe.surface_height_at(tx, tz) - base <= climb_pass):
        _finish_dig(e, universe, pathfinder)
        return None

    # BUG-101/104：目标列属于"挖不动"的地方（大本营 5×5 / 海洋非陆地柱）
    # → 立即断路并请求重寻路，绝不进入挖掘会话空转（方块在、却削不掉）。
    if _dig_refused(universe, tx, tz, base + 1):
        _abort_dig_refused(e, universe, pathfinder)
        return None

    in_cell = (math.floor(e.position[0]) == tx
               and math.floor(e.position[2]) == tz)
    # 阶段 0：未进列时先把身体退到墙列之外（盒边贴墙面 + 间隙）。
    # 旧流程只削 base+2 就允许推进，宽体/高个在 base+3 未削空时整段
    # 挖掘时间头肩都嵌在实心方块里（3 格墙 regular 实测 25s / 0.25m）。
    # 只在头部两块仍有实心时退：两块削空后要放行推进，不能每帧推回。
    head_blocked = (
        _dig_block_present(e, universe, tx, base + 2, tz)
        or (universe.surface_height_at(tx, tz) - base >= 3
            and _dig_block_present(e, universe, tx, base + 3, tz)))
    if not in_cell and head_blocked:
        _dig_stand_off(e, tx, tz)
    # 阶段 1：削前方头顶块（base+2）。返回 True 表示本帧已处理。
    if _dig_phase_front(e, dt, universe, pathfinder, tx, tz, base):
        return None
    # 阶段 2：正前方头部已空 → 先削头顶第二块（base+3），再向墙列推进。
    # 顺序很关键：base+3 必须在身体进入该列之前挖空，否则身体（脚钉在
    # base+2、身高 1.6~2.0）会与 base+3 方块重叠整个挖掘时长。
    if not in_cell:
        if _dig_phase_above(e, dt, universe, pathfinder, tx, tz, base):
            return None
        if not _dig_phase_advance(e, dt, universe, tx, tz, base):
            return None
    # 阶段 3：已在墙列内（或推进后）若头顶还压着方块（base+3），补削。
    if _dig_phase_above(e, dt, universe, pathfinder, tx, tz, base):
        return None
    # 阶段 4：头部两块都空 → 标记通行高度 base+1（台阶）并结束会话。
    # base+1 实心块 = 迈上一格的台阶面（盘山路：每挖一格升一格）；
    # 上方悬空块保留（拱门视觉）。
    if not e.dig_passed:
        if universe.mark_passage(tx, tz, base + 1):
            # BUG-103：passage 实际改低也算地形变化（即使本会话没削块），
            # 由 _end_dig 统一 bump world_version
            e._dig_marked_passage = True
        e.dig_passed = True
    _finish_dig(e, universe, pathfinder)
    return None

def _dig_stand_off(e, tx, tz):
    """把身体盒退到目标墙列之外（盒边贴墙面 + ENEMY_DEPENETRATE_MARGIN）。

    掘进会话把身体高度钉在 base+2 且不跑 _sync_y；若中心已贴近/跨过
    墙列边界，宽体（tank 半宽 0.45）会与未挖的 base+2/base+3 方块重叠
    整个挖掘时长。这里只处理"中心尚在列外"的情况：沿最小穿透轴把
    身体盒推出目标格，保证相位 0/1/2 的挖掘过程中身体不插进方块。
    中心已在列内（被击退/挤压进入）时不强推——相位 1 之后列内
    base+2 已空，身体本就该站进去。
    """
    margin = config.ENEMY_DEPENETRATE_MARGIN
    half = e.width_m * 0.5
    x0, x1 = e.position[0] - half, e.position[0] + half
    z0, z1 = e.position[2] - half, e.position[2] + half
    ox = min(x1, tx + 1) - max(x0, tx)
    oz = min(z1, tz + 1) - max(z0, tz)
    if ox <= 1e-9 or oz <= 1e-9:
        return  # 身体盒未压进目标列
    push_xp = (tx + 1 + margin) - x0  # 向 +x 推出量
    push_xn = x1 - (tx - margin)      # 向 -x 推出量
    push_zp = (tz + 1 + margin) - z0  # 向 +z 推出量
    push_zn = z1 - (tz - margin)      # 向 -z 推出量
    px = min(push_xp, push_xn)
    pz = min(push_zp, push_zn)
    if px <= 0.0 and pz <= 0.0:
        return
    if px <= pz:
        e.position[0] += push_xp if push_xp <= push_xn else -push_xn
    else:
        e.position[2] += push_zp if push_zp <= push_zn else -push_zn

def _dig_phase_front(e, dt, universe, pathfinder, tx, tz, base):
    """阶段 1：削前方头顶块（base+2）。

    R4(物理尺度)：单块耗时 = 方块 hardness_s × 0.5 ÷ dig_power（挖石
    十几~几十秒，挖土几秒），不再与"块/秒"的均匀速度挂钩。
    返回 True 表示本帧已处理（仍在挖或已断路），调用方结束本帧。
    """
    if not _dig_block_present(e, universe, tx, base + 2, tz):
        return False
    e.dig_y = base + 2
    e.dig_progress += dt / e._enemy_dig_seconds(
        universe, tx, base + 2, tz)
    while e.dig_progress >= 1.0:
        e.dig_progress -= 1.0
        if _dig_block_present(e, universe, tx, base + 2, tz):
            if not universe.dig_front_block(tx, base + 2, tz):
                # 兜底：方块在但拒挖（任何禁挖原因）→ 改道，不空转
                _abort_dig_refused(e, universe, pathfinder)
                return True
            e._dug_count += 1
    return True

def _dig_phase_advance(e, dt, universe, tx, tz, base):
    """阶段 2：向墙列推进（尚未进入则每帧走一步）。

    返回 True 表示本帧已跨入目标列（继续处理上方方块）；False 表示仍在
    路上（调用方结束本帧）。与其他移动路径一致：挖掘推进也受地形速度
    倍率影响（R1-B3：与 wave 移动一致，补上 surface/weather 倍率）。
    """
    tcx = tx + 0.5
    tcz = tz + 0.5
    dx = tcx - e.position[0]
    dz = tcz - e.position[2]
    d = (dx * dx + dz * dz) ** 0.5
    if d > 1e-4:
        terrain_speed, surface_mult, weather_mult = _env_speed_bundle(e, universe)
        step = min(e.speed * e.slow_factor
                   * terrain_speed
                   * surface_mult
                   * weather_mult * dt, d)
        e.position[0] += dx / d * step
        e.position[2] += dz / d * step
    e.position[1] = float(base) + 2.0
    # 跨入目标列后本帧继续处理上方方块
    return (math.floor(e.position[0]) == tx
            and math.floor(e.position[2]) == tz)

def _dig_phase_above(e, dt, universe, pathfinder, tx, tz, base):
    """阶段 3：已在墙列内 → 若头顶还压着方块（base+3），挖"头上第二块"。

    返回 True 表示本帧已处理（仍在挖或已断路），调用方结束本帧。
    """
    if not (universe.surface_height_at(tx, tz) - base >= 3
            and _dig_block_present(e, universe, tx, base + 3, tz)):
        return False
    e.dig_y = base + 3
    e.dig_progress += dt / e._enemy_dig_seconds(
        universe, tx, base + 3, tz)
    while e.dig_progress >= 1.0:
        e.dig_progress -= 1.0
        if _dig_block_present(e, universe, tx, base + 3, tz):
            if not universe.dig_front_block(tx, base + 3, tz):
                # 兜底：方块在但拒挖（任何禁挖原因）→ 改道，不空转
                _abort_dig_refused(e, universe, pathfinder)
                return True
            e._dug_count += 1
    return True
