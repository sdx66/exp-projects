"""save/restore/towers.py - 读档塔恢复（7.5.3a 拆包）。

塔基础数值/挂载武器/仓储/加工/传送带导出/电力/开采/研究段 + _restore_towers
（列表重建，武器派生塔兜底）。只依赖 tech_tree / sim.entities / items
（惰性）与 common._seg，不 import game/渲染/ui。
"""

from __future__ import annotations

import tech_tree as tt
from log import get_logger
from save.restore.common import _seg
from save.restore.sanitize import apply_tower_stats, number, valid_position

log = get_logger("save.restore")

__all__ = [
    "_restore_tower_stats", "_restore_tower_weapons", "_restore_tower_storage",
    "_restore_tower_processing", "_restore_tower_belt_export",
    "_restore_tower_power", "_restore_tower_mining", "_restore_tower_research",
    "_restore_towers",
]


def _restore_tower_stats(tower, td, type_name):
    """恢复塔的基础数值/塔体 HP/来源/合成配方（R4-03：坏值回落默认）。"""
    apply_tower_stats(tower, td, type_name)


def _restore_tower_weapons(tower, td):
    """恢复防御塔挂载武器（v6+；旧档无此字段 → 空列表，兼容）。"""
    from items import WEAPON_TYPES
    for mw in td.get("mounted_weapons") or []:
        if not isinstance(mw, dict):
            continue
        wdef = WEAPON_TYPES.get(mw.get("weapon"))
        if wdef is None:
            log.warning("跳过未知挂载武器: %r", mw.get("weapon"))
            continue
        if not tower.mount_weapon(
                wdef, damage_mult=number(mw, "damage_mult", 1.0,
                                         minimum=0.0)):
            break  # 槽位已满：不再挂更多
        # 冷却倒计时（history#BUG-074）：mount_weapon 把 timer 归零，会让读档后
        # 武器立刻开火。按存档恢复 mid-cooldown 状态。clamp 到 [0, cooldown]
        # 防御旧档/异常值出现负数或超长冷却。
        mt = mw.get("timer")
        if isinstance(mt, (int, float)) and mt > 0:
            tower.weapon_mounts[-1]["timer"] = min(float(mt),
                                                   float(wdef.cooldown))


def _restore_tower_storage(tower, td):
    """恢复仓储塔存物（v7+；v13 起材料为 kg float）。"""
    storage = td.get("storage")
    if storage and getattr(tower, "storage_capacity", 0):
        st = tower.storage
        st["materials"] = {str(k): float(v)
                           for k, v in (storage.get("materials") or {}).items()}
        st["weapons"] = {str(k): int(v)
                         for k, v in (storage.get("weapons") or {}).items()}
        st["tools"] = set(storage.get("tools") or [])


def _restore_tower_processing(tower, td):
    """恢复加工塔存物/在制任务/手动配方/冻结产量（v6+；v13 起材料为 kg）。"""
    from items import PROCESS_RECIPES, material_unit_mass_kg
    processing = td.get("processing")
    if processing and getattr(tower, "processing_capacity", 0):
        pt = tower.processing
        pt["materials"] = {str(k): float(v)
                           for k, v in (processing.get("materials") or {}).items()}
        pt["weapons"] = {str(k): int(v)
                         for k, v in (processing.get("weapons") or {}).items()}
        pt["tools"] = set(processing.get("tools") or [])
        mr = processing.get("manual_recipe")
        # 只恢复无工具要求的配方（requires_tool 配方须工具在塔，自动线自理）
        if (mr and mr in PROCESS_RECIPES
                and not PROCESS_RECIPES[mr].get("requires_tool")):
            tower.manual_recipe = mr
        for jk, jv in (processing.get("jobs") or {}).items():
            if isinstance(jk, str) and jk in PROCESS_RECIPES \
                    and isinstance(jv, (int, float)) and jv >= 0:
                tower.process_jobs[str(jk)] = float(jv)
        # 恢复开工时冻结的产量/耗时（旧档无此字段 → 缺省，按当前工具重算）
        for mk, mv in (processing.get("meta") or {}).items():
            if not (isinstance(mk, str) and mk in PROCESS_RECIPES
                    and isinstance(mv, dict)):
                continue
            rec = PROCESS_RECIPES[mk]
            d = mv.get("duration")
            if not isinstance(d, (int, float)):
                continue
            out_kg = mv.get("out_kg")
            in_kg = mv.get("in_kg")
            if not isinstance(out_kg, (int, float)):
                # v12 旧档只存 yield（参考件数）→ 换算 kg
                y = mv.get("yield")
                if not isinstance(y, (int, float)):
                    continue
                out_kg = float(y) * material_unit_mass_kg(rec["out"])
            if not isinstance(in_kg, (int, float)):
                in_kg = material_unit_mass_kg(rec["in"])
            tower.process_meta[str(mk)] = {
                "out": rec["out"],
                "in_kg": float(in_kg),
                "out_kg": float(out_kg),
                "duration": float(d),
            }


def _restore_tower_belt_export(tower, td):
    """恢复传送带导出白名单（v7+；旧档无此字段 → 空集，兼容）。"""
    for mat in td.get("belt_export") or ():
        if isinstance(mat, str) and mat:
            tower.belt_export.add(mat)


def _restore_tower_power(tower, td):
    """恢复电力塔燃料桶/电池储能/燃料累加器（v8+；旧档缺省为空）。"""
    pf = td.get("power_fuel")
    if isinstance(pf, dict):
        for k, v in pf.items():
            if isinstance(k, str) and isinstance(v, (int, float)) and v > 0:
                tower.power_fuel[k] = float(v)
    cj = td.get("charge_j")
    if isinstance(cj, (int, float)) and cj >= 0:
        tower.charge_j = float(cj)
    # 电站逐帧小数燃料累加器（history#BUG-129）：与 power_fuel 一同恢复，避免读档
    # 把累计的不足一件燃料的消耗义务清零。旧档无此字段 → 保持默认 0.0。
    fa = td.get("fuel_need_acc")
    if isinstance(fa, (int, float)):
        tower.fuel_need_acc = float(fa)


def _restore_tower_mining(tower, td):
    """恢复开采塔足迹/竖井前沿与进度（v9+；旧档缺省 → 默认与空）。"""
    mining = td.get("mining")
    if mining and getattr(tower, "is_mining", False):
        fp = mining.get("footprint")
        if isinstance(fp, (list, tuple)) and len(fp) == 2:
            try:
                m, n = int(fp[0]), int(fp[1])
            except (TypeError, ValueError):
                m = n = 0
            fmin = int(tower.type_def.mining_attr("footprint_min", 3))
            fmax = int(tower.type_def.mining_attr("footprint_max", 7))
            if fmin <= m <= fmax and fmin <= n <= fmax:
                tower.footprint = (m, n)
        for k, v in (mining.get("start_surface") or {}).items():
            if isinstance(k, str) and "," in k:
                try:
                    cx, cz = (int(p) for p in k.split(",", 1))
                    tower.mine_start_surface[(cx, cz)] = int(v)
                except (TypeError, ValueError):
                    continue
        for k, v in (mining.get("shaft") or {}).items():
            if isinstance(k, str) and "," in k and isinstance(v, (list, tuple)) and len(v) == 2:
                try:
                    cx, cz = (int(p) for p in k.split(",", 1))
                    front = int(v[0])
                    tower.mine_shaft[(cx, cz)] = {
                        "front": front if front >= 0 else None,
                        "timer": float(v[1]),
                    }
                except (TypeError, ValueError):
                    continue


def _restore_tower_research(tower, td, data):
    """恢复研究塔 current/timer/total + 排队列表（v10+；旧档缺省 → 空）。"""
    if not getattr(tower, "is_research", False):
        return
    tree = tt.tech_tree()
    rd = td.get("research")
    if isinstance(rd, dict):
        cur = rd.get("current")
        if isinstance(cur, str) and cur in tree.nodes:
            tower.research_current = cur
            tmr = rd.get("timer", 0.0)
            ttl = rd.get("total", 0.0)
            if isinstance(tmr, (int, float)) and tmr >= 0:
                tower.research_timer = float(tmr)
            if isinstance(ttl, (int, float)) and ttl > 0:
                tower.research_total = float(ttl)
        # 排队列表：仅保留已知节点、去重、剔除已解锁
        unlocked = set(((_seg(data, "tech") or {}).get("unlocked") or []))
        seen = set()
        for qid in (rd.get("queue") or []):
            if not isinstance(qid, str) or qid not in tree.nodes:
                log.warning("跳过未知排队科技: %r", qid)
                continue
            if qid in seen or qid in unlocked:
                continue
            seen.add(qid)
            tower.research_queue.append(qid)
    # v12：塔段不再写 research（挪 research.towers，_restore_entities 统一恢复）；
    # 此处 rd=None 属正常（新档），研究经 _restore_lane_from_dict 恢复。


def _restore_towers(data, towers_data):
    """从存档重建塔列表。未知类型跳过+警告。（v12：恢复 entity_id，研究走
    research.towers，见 _restore_entities 的槽恢复。）"""
    from sim.entities import TOWER_TYPES, Tower
    from items import WEAPON_TYPES
    towers = []
    if not isinstance(towers_data, (list, tuple)):
        return towers
    for td in towers_data:
        if not isinstance(td, dict):
            continue
        type_name = td.get("type_name", "")
        tdef = TOWER_TYPES.get(type_name)
        pos = valid_position(td.get("position"))
        if pos is None:
            continue  # 坐标坏值：丢弃该塔（R4-03）
        level = number(td, "level", 1, integer=True, minimum=1)
        damage_mult = number(td, "damage_mult", 1.0, minimum=0.0)
        if tdef is not None:
            tower = Tower(tdef, pos, level, damage_mult)
        else:
            # 武器派生塔：type_name 是武器名（如 wood_club），不在 TOWER_TYPES 中，
            # 需按 WEAPON_TYPES 重建，否则武器塔会在读档时被静默丢弃。
            wdef = WEAPON_TYPES.get(type_name)
            if wdef is None:
                log.warning("跳过未知塔类型: %s", type_name)
                continue
            tower = Tower.from_weapon(wdef, pos, damage_mult)
            tower.level = level
        # v12：恢复实体 ID（写档前 ensure_ids，读档按原值）
        eid = td.get("entity_id")
        if isinstance(eid, int) and eid > 0:
            tower.entity_id = eid
        # 覆盖存档中的实际数值（可能与重算不同，如升级/科技加成后）
        _restore_tower_stats(tower, td, type_name)
        # 防御塔挂载武器（v6+；旧档无此字段 → 空列表，兼容）
        _restore_tower_weapons(tower, td)
        # 仓储塔存物（v7+；旧档无此字段 → 空，兼容）
        _restore_tower_storage(tower, td)
        # 加工塔存物与在制任务（v6+；旧档无此字段 → 空，兼容）
        _restore_tower_processing(tower, td)
        # 传送带导出白名单（v7+；旧档无此字段 → 空集，兼容）
        _restore_tower_belt_export(tower, td)
        # 电力塔（v8+）：电站燃料桶 / 电池储能（旧档缺省为空）
        _restore_tower_power(tower, td)
        # 开采塔（v9+）：足迹 / 竖井前沿与进度（旧档缺省 → 默认与空）
        _restore_tower_mining(tower, td)
        # 研究塔（v10+ 塔内 research 段；v12 起研究走 research.towers，
        #     塔内段仅旧档兼容——_restore_entities 按槽统一恢复）
        _restore_tower_research(tower, td, data)
        towers.append(tower)
    return towers