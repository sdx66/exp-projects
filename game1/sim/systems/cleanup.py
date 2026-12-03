"""sim/systems/cleanup.py - 清理阶段实现（7.3.4 自 Game 迁入）。

cleanup_enemies / update_pickups / remove_destroyed_towers 原为 Game 方法：
- 塔销毁（研究迁移/退款 + 塔格注销）→ 返回被毁塔的稳定 ID 列表，
  Simulation 据此发真实 TowerDestroyed 事件（Game 侧合并 toast）；
- 侦察回巢激活 → 返回 list[SpawnerActivated]（真实 spawner_id，与 waves
  路径去重）；环境致死（death_cause 非 None）→ 返回 list[EnemyKilled]
  补发（弹道击杀已在 projectile 阶段结算并出站，不重复）；
- 侦察上报与 hash 记账留在 waves 服务（wave_state 容器）。
纯 sim 逻辑，不 import game/渲染/ui。
"""

from __future__ import annotations

import math

from sim.events import EnemyKilled, SpawnerActivated
from sim.systems.rewards import award_kill


def update_pickups(store, dt):
    """更新掉落物（上下浮动动画）并回收非活跃项。"""
    if not store.pickups:
        return
    active_pickups = []
    for pickup in store.pickups:
        if pickup.active:
            pickup.update(dt)
            active_pickups.append(pickup)
    if len(active_pickups) != len(store.pickups):
        _rev = getattr(store, "pickups_revision", None)
        if _rev is not None:
            store.pickups_revision = _rev + 1
    store.pickups = active_pickups


def remove_destroyed_towers(state, store, research) -> list:
    """被摧毁的塔：研究优先迁移，无处承接才取消（退款）再注销塔格、移除。

    返回被毁塔的稳定 ID 列表（Simulation 据此发真实 TowerDestroyed 事件；
    Game 同一步合并去重 toast）。
    """
    destroyed = [t for t in store.towers if not t.active]
    removed_ids = []
    if not destroyed:
        return removed_ids
    for t in destroyed:
        removed_ids.append(int(getattr(t, "entity_id", 0) or 0))
        research.remove_research_lane(t, refund=True)
        if getattr(t, "is_mining", False):
            for (cx, cz) in t.footprint_cells():
                state.universe.remove_tower_cell(cx, cz)
        else:
            state.universe.remove_tower_cell(math.floor(t.position[0]),
                                             math.floor(t.position[2]))
    store.towers = [t for t in store.towers if t.active]
    return removed_ids


def cleanup_enemies(state, store, waves, player):
    """清理非活跃敌人（先回收侦察怪回巢结果再移除）。

    返回 (list[SpawnerActivated], list[EnemyKilled])：
    - 激活：侦察怪带回消息 → 刷怪点 mode=active（真实 spawner_id，
      Simulation 聚合，Game 按 ID 与 waves 路径去重设置公告计时）；
    - 击杀补发：环境致死（death_cause 非 None → 奖励结算 + EnemyKilled），
      弹道击杀的 death_cause 为 None（弹道路径已直接结算），不重复。
    """
    if all(enemy.active for enemy in store.enemies):
        return [], []
    activated: list = []
    killed: list = []
    for enemy in store.enemies:
        if enemy.active:
            continue
        # 死亡/移除时若仍在挖掘，统一结束会话（削过格则 bump 版本）
        enemy.on_removed(state.universe)
        # 环境致死（坠落摔死/击退挤压致死）在此补结算金钱/分数/掉落 + 事件：
        # 弹道击杀的 death_cause 为 None（弹道路径已直接结算），不重复。
        if enemy.death_cause is not None:
            enemy.death_cause = None
            award_kill(player, state.universe, store, enemy)
            killed.append(EnemyKilled(
                enemy_id=int(getattr(enemy, "entity_id", 0) or 0),
                reward=int(getattr(enemy, "reward", 0) or 0)))
        if enemy.behavior == "wave":
            continue
        # 侦察怪：上报回巢结果
        sid = enemy.home_spawner_id
        if sid in waves.wave_state.spawners:
            rt = waves.wave_state.spawners[sid]
            if rt.mode == "scouting":
                if enemy.scout_returned_with_message:
                    rt.message_received = True
                    # 立即激活，不必等全部侦察怪返回
                    rt.mode = "active"
                    state.universe.ensure_path(rt.spawner_id)
                    waves._init_spawner_wave(
                        rt, max(1, waves.wave_state.wave))
                    activated.append(SpawnerActivated(spawner_id=rt.spawner_id))
                    waves._update_global_phase()
                    waves.wave_state._spawner_hash_dirty = True
                elif rt.scouts_pending > 0:
                    rt.scouts_pending -= 1
                    if rt.scouts_pending <= 0:
                        rt.mode = "dormant"
                        waves.wave_state._spawner_hash_dirty = True
    store.enemies = [enemy for enemy in store.enemies if enemy.active]
    return activated, killed