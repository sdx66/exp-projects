"""sim/systems/command_bus.py - SimCommandBus（7.5.2a，sim-contract §4.1）。

同步 dispatch sim 域命令（ResearchTech / CancelResearch）到 ResearchService：
- 供 `Simulation.step(commands=())` 在 tick 起点消费（无头/回放/未来输入录制）；
- app 命令（UI 触发）另走 app/commands.py::AppCommandBus（当场交付提示）。

messages 收集"本次 dispatch 新产生"的研究提示（pending 水位法：
dispatch 前记录队列长度，handler 后只取增量），与 tick 事件路径不重叠。
纯 sim 逻辑：只依赖 sim.commands / sim.state / ResearchService。
"""

from __future__ import annotations

from sim.commands import BASE_LANE_ID, CancelResearch, CommandResult, ResearchTech


class SimCommandBus:
    """sim 域命令总线：研究命令同步 dispatch（handler 只调原服务方法）。"""

    def __init__(self, research):
        self.research = research

    # ── 公开入口 ─────────────────────────────────────────────
    def dispatch(self, cmd) -> CommandResult:
        marker = self.research.pending_count()
        ok = False
        if isinstance(cmd, ResearchTech):
            ok = self._research_tech(cmd)
        elif isinstance(cmd, CancelResearch):
            ok = self._cancel(cmd)
        return CommandResult(ok, self.research.collect_notices_from(marker))

    # ── handler ──────────────────────────────────────────────
    def _tower_for(self, tower_id):
        """按稳定 entity_id 查找研究塔；查不到（已不在场）→ None。"""
        for t in self.research.research_towers():
            if int(getattr(t, "entity_id", 0) or 0) == tower_id:
                return t
        return None

    def _research_tech(self, cmd) -> bool:
        tower = None if cmd.tower_id == BASE_LANE_ID \
            else self._tower_for(cmd.tower_id)
        if cmd.tower_id != BASE_LANE_ID and tower is None:
            return False    # 目标塔已不在场：忽略（与"塔已不在场"一致）
        return bool(self.research.research_tech(cmd.tech_id, tower=tower))

    def _cancel(self, cmd) -> bool:
        if cmd.tech_id is not None:
            return bool(self.research.cancel_research(cmd.tech_id))
        if cmd.tower_id is None:
            return False
        if cmd.tower_id == BASE_LANE_ID:
            lane = self.research.state.base_lane
        else:
            lane = self._tower_for(cmd.tower_id)
        if lane is None:
            return False
        return bool(self.research.cancel_research(None, tower=lane))