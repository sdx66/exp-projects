"""sim/systems/combat.py - 战斗阶段实现（7.3.4 自 Game 迁入）。

update_towers / update_enemies / update_projectiles 原为 Game 方法，
迁入时 self.X → 显式参数（state/store/waves/player/pathfinder）。
纯 sim 逻辑：不 import game/渲染/ui。基地被毁用返回 True 表达
（原 Game._update_enemies 置 GAME_OVER 并提前返回；状态迁移改由
Simulation 生成 BaseDestroyed 事件，Game 侧统一处理）。
7.5.1 事件完整化：update_projectiles 返回本次击杀的 EnemyKilled 列表
（弹道击杀；环境致死由 cleanup_enemies 补发，death_cause 标记不重复）。
"""

from __future__ import annotations

import gamedata
from sim.entities import EnemyGrid
from sim.events import EnemyKilled
from sim.systems.rewards import award_kill


def update_towers(state, store, waves, dt):
    """更新塔并收集新抛射体；Tower.update 可同帧各发一弹（攻击叠加）。"""
    new_projectiles = []
    tower_grid = EnemyGrid(store.enemies) if store.towers else None
    for tower in store.towers:
        projs = tower.update(dt, store.enemies, tower_grid,
                             universe=state.universe)
        if projs:
            new_projectiles.extend(projs)
            waves._register_combat(tower.position[0], tower.position[2])
    store.projectiles.extend(new_projectiles)


def update_enemies(state, store, pathfinder, dt) -> bool:
    """更新敌人；返回 True 表示大本营被摧毁（调用方须立即返回）。"""
    for enemy in store.enemies:
        result = enemy.update(dt, state.universe,
                              towers=store.towers, base=state.base,
                              towers_by_cell=store._towers_by_cell,
                              pathfinder=pathfinder)
        if result == "reached_base":
            killed = state.base.take_damage(
                gamedata.ENEMY_GLOBAL.get("base_damage", 5))
            if killed:
                return True
    return False


def update_projectiles(state, store, waves, player, dt) -> list:
    """更新抛射体并结算命中/击杀；回收非活跃弹体。

    击杀入账（金钱/分数/掉落）原为 Game._award_kill（现 rewards.award_kill）；
    7.5.1：返回本次击杀的 EnemyKilled 列表（enemy_id + reward），由
    Simulation 聚合进 StepResult.events（sim-contract §4.2）。
    """
    killed_events: list = []
    if not store.projectiles:
        return killed_events
    proj_grid = EnemyGrid(store.enemies)
    active_projectiles = []
    for proj in store.projectiles:
        if not proj.active:
            continue
        result = proj.update(dt, state.universe, store.enemies, proj_grid)
        if result and result.get("hit"):
            if result.get("killed"):
                award_kill(player, state.universe, store, result["enemy"])
                killed_events.append(EnemyKilled(
                    enemy_id=int(getattr(result["enemy"], "entity_id", 0) or 0),
                    reward=int(getattr(result["enemy"], "reward", 0) or 0)))
            for extra in result.get("extra_kills", []):
                award_kill(player, state.universe, store, extra)
                killed_events.append(EnemyKilled(
                    enemy_id=int(getattr(extra, "entity_id", 0) or 0),
                    reward=int(getattr(extra, "reward", 0) or 0)))
            e = result.get("enemy")
            if e:
                waves._register_combat(e.position[0], e.position[2])
        if proj.active:
            active_projectiles.append(proj)
    store.projectiles = active_projectiles
    return killed_events