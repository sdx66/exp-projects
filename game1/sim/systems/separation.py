"""sim/systems/separation.py - 敌人碰撞分离（7.2.4 迁自 game.py）。

纯 sim 逻辑：不 import game/save/渲染/ui。函数体自 7.2.4 前
game.py 原样搬入（行为零变化）；game.py 保留 re-export 兼容
`from game import separate_enemies`（测试旧导入形态）。
"""

import config
from sim.entities import EnemyGrid


def separate_enemies(enemies, universe, dt):
    """敌人间碰撞分离（对称推挤，地形感知）。

    只改 x/z，但目标格高于自身爬升阈值时取消该侧位移：旧实现仅按空间
    距离推挤，整排敌人会把前排挤进高墙格，随后 _sync_y 把身体抬到墙顶
    （“瞬移到墙顶”）。挖掘中的敌人固定不推，避免破坏挖掘会话基准面。
    """
    if len(enemies) <= 1:
        return
    sep_grid = EnemyGrid(enemies)
    # history#R4(物理尺度)：分离距离按敌人实际盒宽（data/enemies.json body.width_m）
    # 逐对计算——tank(0.9m) 与 regular(0.45m) 不再共用同一半径。
    # 分离距离 = 盒宽均值 + ENEMY_COLLIDE_GAP；查询半径取最大可能值。
    gap = config.ENEMY_COLLIDE_GAP
    max_min_d = 1.2  # tank-tank: (0.9+0.9)/2 + 0.2 = 1.1 上界
    push = config.ENEMY_COLLIDE_STRENGTH * dt
    grid_query = sep_grid.query
    for enemy in enemies:
        if not enemy.active:
            continue
        ex, ez = enemy.position[0], enemy.position[2]
        for idx in grid_query(ex, ez, max_min_d):
            other = enemies[idx]
            if other is enemy or not other.active:
                continue
            min_d = (enemy.width_m + other.width_m) * 0.5 + gap
            op = other.position
            dx = ex - op[0]
            # |dx| > min_d ⇒ d² > min_d²，必然被下方 d2 >= min_d2 跳过
            if dx > min_d or -dx > min_d:
                continue
            dz = ez - op[2]
            d2 = dx * dx + dz * dz
            if d2 >= min_d * min_d or d2 < 1e-8:
                continue
            d = d2 ** 0.5
            overlap = (min_d - d) * 0.5 * push
            nx_ = dx / d
            nz_ = dz / d
            ex_now = enemy.position[0]
            ez_now = enemy.position[2]
            if enemy.can_step_aside_to(universe, ex_now + nx_ * overlap,
                                       ez_now + nz_ * overlap):
                enemy.position[0] = ex_now + nx_ * overlap
                enemy.position[2] = ez_now + nz_ * overlap
            opx = op[0]
            opz = op[2]
            if other.can_step_aside_to(universe, opx - nx_ * overlap,
                                       opz - nz_ * overlap):
                op[0] = opx - nx_ * overlap
                op[2] = opz - nz_ * overlap