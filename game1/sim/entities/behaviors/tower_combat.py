"""entities/behaviors/tower_combat.py - Tower 索敌/开火行为（T3）。

把 entities/core.py 的 Tower _find_target/_fire 原样搬入本模块；经
不再有属性代理，t.X 即 tower.X。Tower 保留一行委托
（temporary_wrappers.md，Stage 6 删）。
"""

import math
import config
import gamedata
from sim.entities.behaviors._shared import _segment_blocked


"""Tower 索敌/开火。"""

def _find_target(t, enemies, enemy_grid=None, rng=None, universe=None,
                 reach_ceiling=None):
    """寻找射程内最近的可及敌人（有效射程含高度差加成）。

    universe 非 None 时做弹道可及性（视线）检查：炮口→敌人中心的直线
    弹道被实心方块挡住的目标直接跳过（抛射体必然命中地形停下，子弹
    只会在那里浪费），宁可不打也不把火力锁死在打不到的目标上。
    universe 为 None 保持旧行为（不做视线检查）。
    reach_ceiling: 本塔弹速对应的"弹丸物理可达上限"（米）——调用方按
    projectile_reach_ceiling(speed) 传入；None 回退 config 常量（旧约定）。
    """
    if not rng or rng <= 0:
        return None
    best = None
    best_idx = -1
    pos = t.position
    px = pos[0]
    py = pos[1]
    pz = pos[2]
    # 炮口高度（弹道可及性检测的起点；防御塔的炮口更高）
    barrel_y = t._barrel_y()
    if enemy_grid is not None:
        # 网格粗筛用最大可能射程，防止高度差加成后的目标被粗筛漏掉
        query_rng = rng + (
            config.TOWER_ELEV_RANGE_PER_BLOCK * config.TOWER_ELEV_MAX_DROP)
        candidates = enemy_grid.query(px, pz, query_rng)
    else:
        candidates = range(len(enemies))
    best_dist_sq = float("inf")
    epb = config.TOWER_ELEV_RANGE_PER_BLOCK
    epmax = config.TOWER_ELEV_MAX_DROP
    for idx in candidates:
        enemy = enemies[idx]
        if not enemy.active:
            continue
        epos = enemy.position
        dx = epos[0] - px
        # 高度差加成内联（与 _elevation_drop/_effective_range 逐位一致）：
        # drop = py - 目标y；≤0 无加成；min(封顶, drop) 逐位同值
        drop = py - epos[1]
        if drop <= 0:
            drop = 0.0
        elif drop > epmax:
            drop = epmax
        eff = rng + epb * drop
        # 轴向粗筛：|dx| > eff ⇒ dx² > eff² ⇒ dist² > eff²，必被下方跳过
        if dx > eff or -dx > eff:
            continue
        dz = epos[2] - pz
        if dz > eff or -dz > eff:
            continue
        dist_sq = dx * dx + dz * dz
        eff_sq = eff * eff
        if dist_sq > eff_sq:
            continue
        # 弹丸可达上限（R9-T2 语义，R4 改 per-source 弹速）：即使高度差
        # 加成把 eff 撑得很大，抛射体物理上也够不着超出本弹速可达上限
        # 的目标——只按 _effective_range+LOS 过滤会选到"射程内但弹丸
        # 必然半路坠地"的敌人，塔持续空射。上限由调用方按弹速仿真传入。
        reach_ceil = (reach_ceiling if reach_ceiling is not None
                      else config.PROJECTILE_REACH_CEILING)
        if dist_sq >= reach_ceil * reach_ceil:
            continue
        # 已有更优目标时，更远（或等距但索引更小、按下方 tie-break 不可能
        # 胜出）的候选无需做弹道可及性检测：它即使可及也改变不了选择。
        # 判定条件与下方 best 更新规则严格互补，选择结果逐位不变。
        if best is not None and (
                dist_sq > best_dist_sq
                or (dist_sq == best_dist_sq and idx <= best_idx)):
            continue
        # 弹道可及性：炮口→敌人中心的直线被实心方块挡住 → 打不到，
        # 跳过（防空耗子弹；地下/墙后敌人不再锁死塔的火力）。
        if (universe is not None
                and _segment_blocked(universe, px, barrel_y, pz,
                                     epos[0], epos[1], epos[2])):
            continue
        if best is None:
            best_dist_sq = dist_sq
            best = enemy
            best_idx = idx
        elif dist_sq < best_dist_sq or (dist_sq == best_dist_sq
                                        and idx > best_idx):
            best_dist_sq = dist_sq
            best = enemy
            best_idx = idx
    return best

def _fire(t, target, rng, damage, special=None, cooldown=None,
          speed=0.0, knockback=0.0):
    """发射抛射体：向 target 方向生成一枚弹丸。

    target/rng/damage 由调用方指定（经典塔传自身属性，
    防御塔挂载武器传武器定义属性）；special 为定位属性字典
    （slow_*/splash_*/bonus_*），缺省为无特效。
    speed: 弹速(m/s，0=回退 config.PROJECTILE_SPEED)；
    knockback: 命中冲量(N·s，0=无击退)。

    高度差威力加成：塔比目标每下落 1 格，伤害 ×(1 + drop×DMG_PER_BLOCK)，
    封顶于 TOWER_ELEV_MAX_DROP。平地/上坡不变。
    """
    if target is None or not rng or rng <= 0 or not damage:
        return None
    drop = t._elevation_drop(target)
    if drop > 0:
        damage *= 1.0 + config.TOWER_ELEV_DMG_PER_BLOCK * drop
    special = special or {}
    dx = target.position[0] - t.position[0]
    # 瞄准敌人身体中心（脚 y + 身高/2）：per-enemy 命中带后瞄脚的弹
    # 到达高度 ≈ 地表顶面（浮点抖到面下即触地判挡），瞄胸腹稳健。
    aim_y = target.position[1] + getattr(target, "height_m", 1.5) * 0.5
    dy_raw = aim_y - t._barrel_y()
    dz = target.position[2] - t.position[2]
    dist3 = (dx * dx + dy_raw * dy_raw + dz * dz) ** 0.5
    if dist3 <= 1e-6:
        dist3 = 1e-6
    # 单位方向水平分量（vy 由弹道补偿单独求解，不归一化 dy_raw）
    nx = dx / dist3
    nz = dz / dist3
    if not speed or speed <= 0:
        speed = config.PROJECTILE_SPEED
    barrel_y = t._barrel_y()
    # 弹道补偿瞄准（R4）：飞行时间 flt = 3D 距离/弹速，vy 取抛物线恰好
    # 过目标点的解 vy = dy/flt + 0.5·|g|·flt。dy 必须是原始高度差（米），
    # 不能是归一化后的分量——否则 vy 被额外除以 dist（v6.0 引入的回归：
    # 高打低/低打高弹道到目标水平位置时仍差数格、从头顶/脚下飞过）。
    # 空气阻力留余量：阻力使弹道略低于补偿解，但命中带（身高+余量）
    # 覆盖该偏差。
    flt = dist3 / speed
    vy_aim = dy_raw / flt + 0.5 * abs(config.PROJECTILE_GRAVITY) * flt
    # 创建抛射体 — 把定位属性传下去（击退冲量一并携带，命中时应用）
    from sim.entities.core import Projectile  # 7.2.2c 函数内延迟（避环）
    proj = Projectile(
        position=(t.position[0], barrel_y, t.position[2]),
        velocity=(nx * speed, vy_aim, nz * speed),
        damage=damage,
        source=t,  # 7.2.2c 函数化：t 即塔本体（原经行为代理 object.__getattribute__ 取）
        splash_radius=float(special.get("splash_radius", 0.0)),
        splash_falloff=float(special.get("splash_falloff", 0.5)),
        slow_factor=float(special.get("slow_factor", 1.0)),
        slow_duration=float(special.get("slow_duration", 0.0)),
        bonus_vs=special.get("bonus_vs"),
        bonus_mult=float(special.get("bonus_mult", 1.0)),
        knockback=float(knockback or 0.0),
    )
    return proj
