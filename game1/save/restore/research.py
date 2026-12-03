"""save/restore/research.py - 读档研究恢复（7.5.3a 拆包）。

基地手研通道（station=false）与 EntityStore 研究槽的 dict→ResearchLane
恢复。只依赖 tech_tree 与 common._seg，不 import game/渲染/ui。
"""

from __future__ import annotations

import tech_tree as tt
from log import get_logger
from save.restore.common import _seg

log = get_logger("save.restore")

__all__ = ["_restore_base_research", "_restore_lane_from_dict"]


def _restore_base_research(lane, tech_data):
    """恢复基地手研通道（station=false 科技，无需研究塔；v11+，旧档缺省为空）。

    只接受已知节点；排队去重、剔除已解锁，与塔 research 段同规则。
    lane 为 ResearchLane（7.1 起属 game.research.state.base_lane）。
    """
    if lane is None:
        return
    tree = tt.tech_tree()
    rd = (tech_data.get("base_research") if "base_research" in tech_data
          else tech_data.get("base")) or {}
    if not isinstance(rd, dict):
        return
    cur = rd.get("current")
    if isinstance(cur, str) and cur in tree.nodes:
        lane.research_current = cur
        tmr = rd.get("timer", 0.0)
        ttl = rd.get("total", 0.0)
        if isinstance(tmr, (int, float)) and tmr >= 0:
            lane.research_timer = float(tmr)
        if isinstance(ttl, (int, float)) and ttl > 0:
            lane.research_total = float(ttl)
    # 排队列表：仅保留已知节点、去重、剔除已解锁
    unlocked = set((tech_data.get("unlocked") or []))
    seen = set()
    for qid in (rd.get("queue") or []):
        if not isinstance(qid, str) or qid not in tree.nodes:
            log.warning("跳过未知排队科技: %r", qid)
            continue
        if qid in seen or qid in unlocked:
            continue
        seen.add(qid)
        lane.research_queue.append(qid)


def _restore_lane_from_dict(lane, rd, data):
    """把研究槽 dict 恢复进 ResearchLane（_restore_tower_research 同规则）。"""
    if lane is None or not isinstance(rd, dict):
        return
    tree = tt.tech_tree()
    cur = rd.get("current")
    if isinstance(cur, str) and cur in tree.nodes:
        lane.research_current = cur
        tmr = rd.get("timer", 0.0)
        ttl = rd.get("total", 0.0)
        if isinstance(tmr, (int, float)) and tmr >= 0:
            lane.research_timer = float(tmr)
        if isinstance(ttl, (int, float)) and ttl > 0:
            lane.research_total = float(ttl)
    unlocked = set((_seg(data, "tech") or {}).get("unlocked", []))
    seen = set()
    for qid in (rd.get("queue") or []):
        if not isinstance(qid, str) or qid not in tree.nodes:
            continue
        if qid in seen or qid in unlocked:
            continue
        seen.add(qid)
        lane.research_queue.append(qid)