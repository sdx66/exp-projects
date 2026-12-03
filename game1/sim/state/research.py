"""sim/state/research.py - 研究状态（ResearchState 所有权试点，7.1）。

纯数据容器：不 import gamedata / tech_tree / 任何游戏模块，科技合法性
校验仍留在 save/ 层。字段名与 Tower 的研究槽保持一致
（research_current/timer/total/queue/blocked_reason），7.1 不改名；
7.2 引入 EntityStore 时再统一。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class ResearchLane:
    """研究通道数据。字段名与 Tower 的研究槽保持一致，7.1 不改名。

    既是基地手研通道（station=false，无研究塔）的载体，也可在 7.2
    复用于塔研究槽；tower=None 表示"这不是一座塔"（UI lane_dict 契约）。
    """

    research_current: str | None = None
    research_timer: float = 0.0
    research_total: float = 0.0
    research_queue: list[str] = field(default_factory=list)
    research_blocked_reason: str | None = None

    def reset(self) -> None:
        """清空通道（新游戏 / _restart）。"""
        self.research_current = None
        self.research_timer = 0.0
        self.research_total = 0.0
        self.research_queue.clear()
        self.research_blocked_reason = None

    def lane_dict(self) -> dict:
        """UI 快照（科技树面板/ETA 汇总用；tower=None 表示手研，hand=True）。

        7.5.2a 起增加只读 `tower_id`（基地手研通道恒 0 = BASE_LANE_ID），
        供 UI 取消命令（CancelResearch）携带稳定通道标识、不再传对象。
        与旧 BaseResearchLane.lane_dict 逐字节兼容，避免科技树面板改动。
        """
        return {
            "tower": None,
            "hand": True,
            "tower_id": 0,
            "current": self.research_current,
            "timer": float(self.research_timer),
            "total": float(self.research_total),
            "queue": list(self.research_queue),
            "blocked": self.research_blocked_reason,
        }

    def to_dict(self) -> dict:
        """存档形状：current/timer/total/queue。

        不写 blocked——v11 的 tech.base_research 本来就没有该字段；
        阻塞原因读档后由 _start_next_in_queue 在下一 tick 重算。
        """
        return {
            "current": self.research_current,
            "timer": float(self.research_timer or 0.0),
            "total": float(self.research_total or 0.0),
            "queue": list(self.research_queue),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ResearchLane":
        """从存档 dict 重建（形状与 to_dict 对称；缺省字段冗余地用 .get 兜底）。"""
        lane = cls()
        lane.research_current = d.get("current")
        lane.research_timer = float(d.get("timer", 0.0) or 0.0)
        lane.research_total = float(d.get("total", 0.0) or 0.0)
        lane.research_queue = list(d.get("queue", ()) or ())
        return lane


@dataclass(slots=True)
class ResearchState:
    """研究状态：已解锁科技集合 + 基地手研通道。

    Tar 研究槽（Tower research_attr 塔）7.2 才迁入 EntityStore；
    本类只管全局解锁集与基地手研通道。
    """

    unlocked: set[str] = field(default_factory=set)
    base_lane: ResearchLane = field(default_factory=ResearchLane)

    def reset(self) -> None:
        """清空全部研究状态（新游戏 / _restart）。"""
        self.unlocked.clear()
        self.base_lane.reset()

    def unlock(self, tech_id: str) -> bool:
        """解锁科技；已在集合中返回 False（与 Game.grant_tech 语义一致）。"""
        if tech_id in self.unlocked:
            return False
        self.unlocked.add(tech_id)
        return True

    def to_dict(self) -> dict:
        """存档形状：unlocked（排序） + base_research（lane 形状）。"""
        return {
            "unlocked": sorted(self.unlocked),
            "base_research": self.base_lane.to_dict(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ResearchState":
        """从存档 dict 重建（形状与 to_dict 对称）。"""
        st = cls()
        st.unlocked = set(d.get("unlocked", ()) or ())
        br = d.get("base_research")
        st.base_lane = ResearchLane.from_dict(br) if isinstance(br, dict) \
            else ResearchLane()
        return st