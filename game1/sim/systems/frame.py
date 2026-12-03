"""sim/systems/frame.py - 模拟帧首（7.3.4 自 Game._update_playing_begin_frame 迁入）。

帧首职责：寻路预算/占用快照 + 塔格 → 塔对象映射。纯 sim 逻辑，
不 import game/渲染/ui（sim-contract §3.1、§7）。

注意：增量变体预构建（Pathfinder.pump）**不在这里**——本函数每个 1/60
模拟步都跑，而高倍速单渲染帧最多 8 步，按步给 3ms 预算会放大成 ~24ms/帧。
pump 已移到 Game.end_frame（每渲染帧一次，history#R14-pump）。
"""

from __future__ import annotations

import math


def begin_frame(state, store, pathfinder):
    """帧首：寻路预算/占用快照 + 塔格 → 塔对象映射。

    - state: SimState（本函数未直接使用，签名与 §3.2 契约一致）
    - store: EntityStore（enemies/towers/_towers_by_cell）
    - pathfinder: Pathfinder（begin_frame/occupancy/path_occupancy）
    """
    pathfinder.begin_frame()
    occ = {}
    po = {}
    for e in store.enemies:
        if not e.active:
            continue
        key = (math.floor(e.position[0]), math.floor(e.position[2]))
        occ[key] = occ.get(key, 0) + 1
        if e.behavior == "wave" and e.path is not None:
            pk = id(e.path)
            po[pk] = po.get(pk, 0) + 1
    pathfinder.occupancy = occ
    pathfinder.path_occupancy = po
    # 塔格 → 塔对象映射（敌人攻击目标查询用）。开采塔按足迹映射（敌人
    # 攻击任一格即锁定该塔），其余塔单格。
    store._towers_by_cell = {}
    for t in store.towers:
        if not t.active:
            continue
        if getattr(t, "is_mining", False):
            for (cx, cz) in t.footprint_cells():
                store._towers_by_cell[(cx, cz)] = t
        else:
            store._towers_by_cell[(math.floor(t.position[0]),
                                   math.floor(t.position[2]))] = t