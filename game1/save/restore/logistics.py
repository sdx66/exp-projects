"""save/restore/logistics.py - 读档物流恢复（7.5.3a 拆包）。

传送带（含桥式双车道）与电线列表重建。只依赖 gamedata 与 sim.logistics /
sim.power（惰性），不 import game/渲染/ui。
"""

from __future__ import annotations

import gamedata
from log import get_logger

log = get_logger("save.restore")

__all__ = ["_restore_belts", "_restore_wires"]


def _restore_belts(data, belts_data, universe, overflow=None):
    """从存档重建传送带列表。未知类型跳过+警告；y 由地表重算。

    v13：货物是 kg 包裹 [name, mass, head]；v12 旧档 [name, head] 按参考件
    质量换算。新容量 1 m³/格可能装不下旧档整段货，超出的尾件写入
    overflow（{材料: kg}，由调用方退回背包），不静默丢失。
    """
    from sim.logistics import Belt
    from items import material_unit_mass_kg
    if overflow is None:
        overflow = {}

    def _parse_item(it):
        if not isinstance(it, (list, tuple)):
            return None
        try:
            name = str(it[0])
            if len(it) >= 3:
                mass = float(it[1])
                head = float(it[2])
            else:
                mass = material_unit_mass_kg(name)
                head = float(it[1])
        except (TypeError, ValueError, IndexError):
            return None
        if mass <= 0:
            return None
        return {"name": name, "mass": mass, "head": head}

    def _trim(items, cap):
        # 超容量时从尾端（head 最小）卸货，退回背包
        from items import material_volume_m3
        def _used(seq):
            return sum(material_volume_m3(it["name"], it["mass"]) for it in seq)
        while items and _used(items) > cap + 1e-9:
            tail = min(items, key=lambda it: it["head"])
            items.remove(tail)
            name = tail["name"]
            overflow[name] = overflow.get(name, 0.0) + float(tail["mass"])
            log.warning("传送带超容量，退回背包: %s %.3f kg", name, tail["mass"])

    belts = []
    for bd in belts_data:
        kind = bd.get("kind", "")
        if kind not in ("belt", "splitter", "bridge"):
            log.warning("跳过未知传送带类型: %r", kind)
            continue
        try:
            cell = (int(bd["cell"][0]), int(bd["cell"][1]))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        direction = int(bd.get("direction", 1)) % 4
        y = float(universe.surface_height_at(cell[0], cell[1]) + 1)
        belt = Belt(kind, direction, cell, y)
        # 建筑覆盖格不留装饰物（与放置路径一致；未加载格也持久屏蔽）。
        # 测试桩 universe 可能没有该 API，按可选能力处理。
        clear_prop = getattr(universe, "remove_prop_at", None)
        if clear_prop is not None:
            clear_prop(cell[0], cell[1])
        # v12：恢复实体 ID（写档前 ensure_ids，读档按原值——不恢复会
        # 让 ensure_ids 重分配、next_id 跨往返漂移）
        eid = bd.get("entity_id")
        if isinstance(eid, int) and eid > 0:
            belt.entity_id = eid
        belt.counter = int(bd.get("counter", 0) or 0)
        if kind == "bridge":
            lanes_data = bd.get("lanes") or []
            for li, lane_data in enumerate(lanes_data):
                if li >= len(belt.lanes):
                    break
                items = [x for x in (_parse_item(it) for it in (lane_data.get("items") or ()))
                         if x is not None]
                _trim(items, belt.capacity)
                belt.lanes[li]["items"] = items
        else:
            items = [x for x in (_parse_item(it) for it in (bd.get("items") or ()))
                     if x is not None]
            _trim(items, belt.capacity)
            belt.items = items
        belts.append(belt)
    return belts


def _restore_wires(data, wires_data, universe):
    """从存档重建电线列表。未知类型跳过+警告；y 由地表重算。"""
    from sim.power import CableSegment
    wires = []
    for wd in wires_data:
        kind = wd.get("kind", "")
        if kind not in gamedata.WIRES_RAW:
            log.warning("跳过未知电线类型: %r", kind)
            continue
        try:
            cell = (int(wd["cell"][0]), int(wd["cell"][1]))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        y = float(universe.surface_height_at(cell[0], cell[1]) + 1)
        wire = CableSegment(kind, cell, y)
        # 建筑覆盖格不留装饰物（同传送带；测试桩可选能力）
        clear_prop = getattr(universe, "remove_prop_at", None)
        if clear_prop is not None:
            clear_prop(cell[0], cell[1])
        # v12：恢复实体 ID（同 belts，防 ensure_ids 重分配漂移 next_id）
        eid = wd.get("entity_id")
        if isinstance(eid, int) and eid > 0:
            wire.entity_id = eid
        wire.trip_timer = float(wd.get("trip_timer", 0.0) or 0.0)
        wire.tripped = bool(wd.get("tripped", False))
        wires.append(wire)
    return wires