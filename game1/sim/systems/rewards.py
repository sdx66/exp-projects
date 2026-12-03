"""sim/systems/rewards.py - 击杀结算（7.3.4 自 Game._award_kill 迁入）。

奖励只改 sim 状态（player.money/score + store.pickups），不触 UI；
EnemyKilled 事件由 Simulation 在 phase 结果中聚合（sim-contract §4）。
"""

from __future__ import annotations

import gamedata
from items import material_count_kg
from sim.entities import Pickup


def award_kill(player, universe, store, enemy):
    """击杀结算：金钱 + 分数 + 掉落物（掉落表来自 data/enemies.json）

    R4(数据合理化)：怪物只掉少量材料（表内 1 件），移除旧的
    "+wave//10" 波次膨胀——怪尸体不再随波次掉出一堆方块。
    v13：掉落表仍按件书写，Pickup 材料量换算为 kg。
    """
    player.money += enemy.reward
    player.score += enemy.reward * 2

    drops = gamedata.DROP_TABLES.get(enemy.type_name, [("wood", 1)])
    drop = universe.rng.choice(drops)
    amount = material_count_kg(drop[0], max(1, drop[1]))
    pickup = Pickup(
        position=(enemy.position[0], enemy.position[1] + 0.3,
                  enemy.position[2]),
        item_type="material",
        item_name=drop[0],
        amount=amount,
        rng=universe.rng,
    )
    store.pickups.append(pickup)
    _rev = getattr(store, "pickups_revision", None)
    if _rev is not None:
        store.pickups_revision = _rev + 1