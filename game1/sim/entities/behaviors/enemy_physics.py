"""entities/behaviors/enemy_physics.py - Enemy 物理行为（E1）。

把 entities/core.py 的 Enemy 物理方法（地面解析/垂直运动/贯穿/坠落伤害/
立足/阻挡/爬坡）原样搬入本模块；7.2.2 函数化后不再有属性代理，
e.X 即 enemy.X，状态仍留在 Enemy（存档 schema 不变）。
Enemy 上的 _sync_y 等保留一行委托（temporary_wrappers.md，Stage 6 删）。
"""

import math
import config
from blocks import is_solid, get_block, BLOCK_ID


"""Enemy 物理共享。"""

def _sync_y(e, dt, universe):
    """同步 Y 到地形高度（所有行为共用）。

    足迹半径用敌人实际半宽 width_m/2（tank 0.45 / regular 0.225 /
    fast 0.175）：只把敌人盒子真正压住的列算立足点。
    覆盖层感知：挖掘过的柱取削低后的地表。

    防"贴墙被顶到墙顶"：足迹内若有比本列高超过爬升阈值（climb_pass）的相邻格
    （即敌人即将掘进的"墙"），不计入立足点——敌人贴近高墙时保持本列地表高度
    （掘进会话会钉在 base+1），而不是被 _sync_y 瞬间抬到墙顶。
    """
    x, y, z = e.position
    ox = math.floor(x)
    oz = math.floor(z)
    sha = universe.surface_height_at
    own = sha(ox, oz)
    climb_pass = _climb_pass(e, )
    top = _footprint_ground_top(e, sha, x, z, own, climb_pass)
    if top < own:
        top = own
    ground_y = _resolve_ground_y(e, universe, ox, oz, top)
    climbing = _apply_vertical(e, dt, universe, ground_y, climb_pass)
    e._depen_cells = None  # 接触格必须本帧新鲜（滞空/攀爬帧即无接触）
    if not climbing and e.position[1] <= ground_y + 1e-6:
        # 只在落地帧去穿透：空中（下落/下滑）贴壁属正常物理，若在滞空
        # 中水平推离陡坡面，会把敌人推回上坡列、被 ground 逻辑重新抬上
        # 坡顶——下陡坡原地振荡（R5.5 探针实锤，seed79 tank）。
        _depenetrate(e, universe, climb_pass)

def _footprint_ground_top(e, sha, x, z, own, climb_pass):
    """足迹内可作立足点的最高列顶（远高于本列的高墙不计入）。

    足迹半径 = 敌人实际半宽 width_m/2（tank 0.45 / regular 0.225 /
    fast 0.175）：宽体敌人伸进邻列的身体必须参与立足/抬升判定，否则会
    侧身嵌进 1 格高台阶（历史 0.2 是 0.4m 盒宽时代的常量，R4 物理尺度
    改宽后未同步）。

    快路径：足迹未跨格 → 只覆盖 (floor(x), floor(z)) 一格，该格 h=own，
    恒返回 own（与一般路径逐位一致）。
    """
    half = e.width_m * 0.5
    ix0 = math.floor(x - half)
    ix1 = math.floor(x + half)
    iz0 = math.floor(z - half)
    iz1 = math.floor(z + half)
    if ix0 == ix1 and iz0 == iz1:
        # 快路径：足迹未跨格 → 循环体只覆盖 (ox, oz) 一格。
        # 该格 h = own，永不可能触发"高墙不计立足点"（h > own + climb_pass
        # 需 climb_pass < 0），故 top 恒为 own，与一般路径逐位一致。
        return own
    top = 0
    for ix in range(ix0, ix1 + 1):
        for iz in range(iz0, iz1 + 1):
            h = sha(ix, iz)
            # 远高于本列的高墙（无论能否挖）都不算立足点，避免
            # 贴墙/被推挤时 _sync_y 把身体顶到墙顶（“瞬移上墙”）。
            if h > own + climb_pass:
                continue
            if h > top:
                top = h
    return top

def _resolve_ground_y(e, universe, ox, oz, top):
    """解析本帧支撑面高度：足迹列顶 + 拱顶站立（悬垂实体顶面）修正。

    拱顶站立：mark_passage 会把整列 surface_override 降到洞底，但
    站在该列上方悬垂实体上的敌人不能跟着沉下去（会穿过完好方块）。
    仅当脚下格是实体、身体所在格不是实体时，把该实体顶面当支撑面；
    被挤进实心柱体时仍走原有攀爬逻辑，避免“站在墙里”。
    """
    ground_y = top + 1
    if e.position[1] > ground_y + 0.05:
        fy = math.floor(e.position[1] - 0.001)
        if fy >= ground_y \
                and is_solid(universe.get_block(ox, fy, oz)) \
                and not is_solid(universe.get_block(ox, fy + 1, oz)):
            ground_y = fy + 1
    return ground_y

def _apply_vertical(e, dt, universe, ground_y, climb_pass):
    """垂直物理（瞬登/沿壁攀爬/重力下落），返回是否为沿壁攀爬帧。

    攀爬帧返回 True：调用方据此跳过本帧水平去穿透。
    """
    if e.position[1] < ground_y:
        e.vy = 0.0  # 瞬登/攀爬上台阶：垂直速度归零
        e._fall_peak_y = None  # 离开滞空态：坠落峰值作废
        if ground_y - e.position[1] <= climb_pass + 1:
            e.position[1] = ground_y  # 台阶（≤爬升阈值+1）：保持瞬登
        else:
            # 大高差（隧道列顶改写/被挤进崖体）：沿壁攀爬而非瞬移。
            # 瞬移会让敌人穿过完整方块凭空弹到地表（"从地里冒出来"，
            # 且没有挖开痕迹——挖掘视觉只属于挖掘会话）。速率与下降一致。
            e.position[1] = min(ground_y, e.position[1] + 12.0 * dt)
            return True  # 身体本该嵌在崖体内抬升：本帧不去穿透
    elif e.position[1] > ground_y:
        # 重力下落（抛物线，取代旧版 12 格/秒匀速"滑翔"）。
        # fall_limit 硬限不在本分支：下方地面比脚下低超过 fall_limit 的格，
        # 寻路已禁行、运行时由跨格检测（wave/scout/attack 推进前查
        # _fall_limit）拒绝跨入；本分支只负责已跨入后的物理下落。
        # 滞空峰值跟踪（坠落伤害）：跨多帧积分取最高点，落地时按
        # "峰值 − 落地面"结算（比用落地 vy 反推更稳，不受分段步长影响）。
        if e._fall_peak_y is None:
            e._fall_peak_y = e.position[1]
        elif e.position[1] > e._fall_peak_y:
            e._fall_peak_y = e.position[1]
        e.vy += config.GRAVITY * dt
        new_y = e.position[1] + e.vy * dt
        if new_y <= ground_y:
            new_y = ground_y
            drop = e._fall_peak_y - ground_y
            e._fall_peak_y = None
            e.vy = 0.0  # 落地：垂直速度归零
            # 坠落伤害：超过安全高度的每格扣血；超过即死高度直接摔死。
            # 重甲怪按 fall_damage_mult 减免（tank 0.5 减半）。
            if drop > config.FALL_SAFE_BLOCKS:
                _apply_fall_damage(e, drop)
        e.position[1] = new_y
    return False

def _depenetrate(e, universe, climb_pass):
    """水平去穿透（R5.5 安全距离）：把身体盒推出相邻"墙"方块。

    敌人是柱面点模型：垂直由足迹列顶（ground_y）锚定，但盒宽可跨列界——
    下坑贴坑壁、被挤向高墙时盒会插进邻列实心块（视觉穿模）。
    对列顶高于"脚 + 瞬登阈值(climb_pass+1)"的台阶/立足点列允许贴；仅对明显
    墙高（比该阈值还高 ≥1 格，含高 own+2 的邻列，见 J-01）的墙列沿最小穿透
    轴水平推离，
    并留 ENEMY_DEPENETRATE_MARGIN 间隙；可攀爬台阶/立足点列不推（否则
    盒沿先撞墙、中心永远进不了该列，瞬登/沿壁攀爬全废）。滞空帧与攀爬
    上升帧由调用方跳过。掘进会话不跑 _sync_y，天然不受影响。
    """
    margin = config.ENEMY_DEPENETRATE_MARGIN
    half = e.width_m * 0.5
    x, z = e.position[0], e.position[2]
    # 足迹完全落在本格内：唯一候选列就是本列，而本列 surface+1 恒不超过
    # climbable_top（own+cp+1 或 feet+cp），循环必然不推离 → 直接跳过。
    # 与完整循环结果逐位一致（位置不变）。
    x0, x1 = x - half, x + half
    z0, z1 = z - half, z + half
    if (math.floor(x0) == math.floor(x1 - 1e-9)
            and math.floor(z0) == math.floor(z1 - 1e-9)):
        return
    feet = e.position[1]
    y_lo = int(math.floor(feet + 1e-6))
    y_hi = int(math.floor(feet + e.height_m - 0.05))
    gbs = universe.get_block_safe
    # J-01 穿模修复 + seed79 悬崖死锁兜底（按站立姿态分派基准）：
    # 平地/下沉（feet <= own+1）→ 沿用 J-01 的 own 基准 own+cp+1（允许贴
    #   surface <= own+cp，与 _footprint_ground_top 立足门槛 h <= own+cp 严格
    #   一致），精确消除 J-01 的"surface=own+cp+1（cp=1 时 own+2）邻列允许贴却
    #   不抬升"的 1 格持续穿模。此姿态下 feet 基准与 own 基准等价或更严，无需改。
    # 抬升（feet > own+1，敌人立于拱顶/悬空块，如 seed79 tank 立于 (4,8) 悬空
    #   草块 feet=913 而本列地表 own=911）→ own 低估真实支撑高度，会把前方
    #   "相对 feet 可攀"的台阶（surface=914=feet+1）误判为 own+3 墙并推离，
    #   敌人被推离本可迈上的台阶、dig 又因"surface-stand<=cp 视为台阶"从不触发
    #   → 硬死锁（seed79/65536/tank 900s 不到 base）。此姿态改用 feet 基准
    #   feet+cp（允许贴 surface <= feet+cp-1），该台阶不再被推离，敌人贴墙走进
    #   → 跨格进 (4,9) 走既有 dig/瞬登通路抬升，死锁消除。
    # feet 由调用方保证为落地帧支撑面（_sync_y 仅在非攀爬/落地帧调本函数）。
    sha = universe.surface_height_at
    own = sha(math.floor(x), math.floor(z))
    if feet > own + 1:
        climbable_top = feet + climb_pass        # 抬升：按真实支撑面放宽
    else:
        climbable_top = own + climb_pass + 1     # 平地/下沉：J-01 own 基准
    for _ in range(4):  # 角部双墙需序贯收敛，4 轮足够
        moved = False
        x0, x1 = x - half, x + half
        z0, z1 = z - half, z + half
        for cx in range(math.floor(x0), math.floor(x1 - 1e-9) + 1):
            for cz in range(math.floor(z0), math.floor(z1 - 1e-9) + 1):
                if sha(cx, cz) + 1 <= climbable_top:
                    continue  # 台阶/立足点列（surface<=own+cp）：瞬登会抬脚，不水平推
                for cy in range(y_lo, y_hi + 1):
                    if not is_solid(gbs(cx, cy, cz)):
                        continue
                    push_xp = (cx + 1 + margin) - x0  # 向 +x 推出量
                    push_xn = x1 - (cx - margin)      # 向 -x 推出量
                    push_zp = (cz + 1 + margin) - z0
                    push_zn = z1 - (cz - margin)
                    px = min(push_xp, push_xn)
                    pz = min(push_zp, push_zn)
                    if px <= 0.0 and pz <= 0.0:
                        continue  # 已带间隙（余量被上一轮推过）
                    if px <= pz:
                        x += push_xp if push_xp <= push_xn else -push_xn
                    else:
                        z += push_zp if push_zp <= push_zn else -push_zn
                    moved = True
                    if e._depen_cells is None:
                        e._depen_cells = []
                    if (cx, cz) not in e._depen_cells:
                        e._depen_cells.append((cx, cz))
                    break  # 该列已推离：换列
                if moved:
                    break
            if moved:
                break
        e.position[0], e.position[2] = x, z
        if not moved:
            break

def _apply_fall_damage(e, drop):
    """按坠落落差结算伤害（落地时刻调用；drop=峰值高度−落地面，米）。

    加速曲线（R5）：dmg = (LINEAR×d + QUADRATIC×d²) × fall_damage_mult，
    d = 落差 − 安全高度。小落差轻、大落差急剧增重（势能随高度累计），
    "摔成肉泥"阈值之前伤害就已对轻怪致命。
    """
    if drop >= config.FALL_INSTAKILL_BLOCKS:
        # 摔成肉泥：无视血量与护甲直接致死（death_cause="fall" → 结算掉落）
        e.take_damage(e.health + 9999.0, cause="fall")
        return
    d = max(0.0, drop - config.FALL_SAFE_BLOCKS)
    dmg = ((config.FALL_DMG_LINEAR * d
            + config.FALL_DMG_QUADRATIC * d * d)
           * e.fall_damage_mult)
    if dmg > 0:
        e.take_damage(dmg, cause="fall")

def _stand_base_y(e, universe):
    """当前实际站立基准面（挖掘会话用）。

    普通情况就是当前列地表；站在拱顶/邻居高台上时，surface_height_at
    可能是洞底，需在足迹内找脚下实体顶面（且身体格非实体），避免把
    通道底当基准、也避免把半空中的插值高度当基准。
    """
    ox = math.floor(e.position[0])
    oz = math.floor(e.position[2])
    own = universe.surface_height_at(ox, oz)
    y = e.position[1]
    if y <= own + 1.05:
        return own
    fy = math.floor(y - 0.001)
    half = e.width_m * 0.5
    ix0 = math.floor(e.position[0] - half)
    ix1 = math.floor(e.position[0] + half)
    iz0 = math.floor(e.position[2] - half)
    iz1 = math.floor(e.position[2] + half)
    for ix in range(ix0, ix1 + 1):
        for iz in range(iz0, iz1 + 1):
            if is_solid(universe.get_block(ix, fy, iz)) \
                    and not is_solid(universe.get_block(ix, fy + 1, iz)):
                return max(own, fy)
    return own

_KNOCK_PEN_EPS = 1e-3


def _body_pen_map(e, universe, sx, sz, tower_bodies):
    """身体盒在 (sx, sz) 处与实心方块 / 塔体 / 大本营的重叠深度表。

    键：``("b", cx, cy, cz)`` 地形块、``("t", rect)`` 塔体真实矩形、
    ``"base"`` 大本营主塔；值 = 最小轴穿透深度（米）。
    击退扫掠用它做"不比起点更差"判定：允许从已有穿插中脱身，但绝不允许
    进入新的方块/塔体（旧实现只看中心列的地形块，宽体与塔体均漏检）。
    """
    half = e.width_m * 0.5
    x0, x1 = sx - half, sx + half
    z0, z1 = sz - half, sz + half
    y0 = e.position[1]
    y1 = y0 + e.height_m
    bad = {}
    gbs = universe.get_block_safe
    solid = is_solid
    lo_y = int(math.floor(y0 + 1e-6))
    hi_y = int(math.floor(y1 - 0.05))
    for cx in range(math.floor(x0), math.floor(x1 - 1e-9) + 1):
        for cz in range(math.floor(z0), math.floor(z1 - 1e-9) + 1):
            rect = tower_bodies.get((cx, cz))
            if rect is not None:
                rcx, rcz, hx, hz = rect
                d = min(min(x1, rcx + hx) - max(x0, rcx - hx),
                        min(z1, rcz + hz) - max(z0, rcz - hz))
                if d > _KNOCK_PEN_EPS:
                    bad[("t", rect)] = d
            for cy in range(lo_y, hi_y + 1):
                if not solid(gbs(cx, cy, cz)):
                    continue
                d = min(min(x1, cx + 1) - max(x0, cx),
                        min(y1, cy + 1) - max(y0, cy),
                        min(z1, cz + 1) - max(z0, cz))
                if d > _KNOCK_PEN_EPS:
                    bad[("b", cx, cy, cz)] = d
    # 大本营主塔（渲染 2.0×4.0 主箱体，中心 base+0.5；5×5 禁挖区保证
    # base_y 稳定）。击退不允许把敌人推进大本营模型。测试桩世界无
    # base_x/base_z 时跳过（仅地形/塔体判定）。
    base_x = getattr(universe, "base_x", None)
    base_z = getattr(universe, "base_z", None)
    if base_x is not None and base_z is not None:
        bx0 = base_x - 0.5
        bx1 = bx0 + 2.0
        bz0 = base_z - 0.5
        bz1 = bz0 + 2.0
        by0 = universe.surface_height_at(base_x, base_z) + 1.0
        by1 = by0 + 4.0
        d = min(min(x1, bx1) - max(x0, bx0),
                min(y1, by1) - max(y0, by0),
                min(z1, bz1) - max(z0, bz0))
        if d > _KNOCK_PEN_EPS:
            bad["base"] = d
    return bad


def _knockback_pos_ok(e, universe, nx, nz):
    """击退落点合法性：地形高差（climb/fall 双限）+ 沿路径身体扫掠。

    击退是大位移瞬时跳变，必须对路径逐段采样查卡方块——否则会被
    "推着瞬移穿墙"（终点合法但中途穿过 1 格厚墙体）。判定口径：
      - 身体盒按 width_m 全宽（旧实现只查中心列，宽体坦克可穿窄墙）；
      - 地形块 + 塔格（含开采塔足迹）+ 大本营主塔都算障碍；
      - 只允许"不比起点更差"：起点已嵌进某格时可脱身，但不能进入新格
        或把已有穿透加深（旧存档/边缘姿态的自愈通道）。
    """
    if not e.can_step_aside_to(universe, nx, nz, allow_deep_fall=True):
        return False
    dx = nx - e.position[0]
    dz = nz - e.position[2]
    dist = (dx * dx + dz * dz) ** 0.5
    steps = max(1, int(dist / 0.25))
    tower_bodies = getattr(universe, "tower_body_rects", None) or {}
    start = _body_pen_map(e, universe, e.position[0], e.position[2],
                          tower_bodies)
    for i in range(1, steps + 1):
        t = i / steps
        bad = _body_pen_map(e, universe,
                            e.position[0] + dx * t,
                            e.position[2] + dz * t, tower_bodies)
        for key, d in bad.items():
            if d > start.get(key, 0.0) + 1e-6:
                return False
    return True

def _climb_pass(e):
    """可攀爬高差阈值（格）：personality.climb_limit 地板取整 + 下限 1。

    与 _dig_power 一并缓存（_pers_cache 按引用同一性判失效）。
    """
    pers = e.personality
    c = e._pers_cache
    if c is not None and c[0] is pers:
        return c[1]
    climb_pass = max(1, int(math.floor(
        pers.get("climb_limit", 1.5))))
    e._pers_cache = (pers, climb_pass, e._dig_power())
    return climb_pass
