"""sim/state/entities.py - 实体与物流状态容器（EntityStore，7.2.3；7.3.5 稳定 ID）。

纯数据容器：不 import 任何游戏模块。7.2.3 从 Game 收编（此前为
game.towers/enemies/projectiles/pickups/belts/wires/_towers_by_cell/
_belt_by_cell/_wire_by_cell 直接字段）。塔研究槽（Tower 内 research_*）
7.3.5 迁入本容器（research_slots，见 sim-contract.md §2/§6.1）。

7.3.5 稳定实体 ID：
- entity_seq/next_id()：实体显式 ID 分配器（所有权自 SimState 移入，
  sim-contract §5 修订）；每个实体 entity_id != 0；
- add_tower/add_belt/add_wire/add_enemy/add_projectile/add_pickup：统一
  构造入口（分配 ID + append）；replace 系列供读档恢复；
- ensure_ids()：对 entity_id 仍为 0 的实体按列表顺序补 ID（测试直接
  append 的场景兜底；Simulation.step 末尾调用）；
- research_slots: {tower_id: ResearchLane}——v12 存档按 ID 序列化研究。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class EntityStore:
    """实体与物流容器（实体引用列表 + 格索引 + ID 分配 + 研究槽）。

    reset() 原地清空（不替换列表/字典对象）：外部持有的引用（寻路预算/
    渲染帧参照/服务 lambda）在 _restart 后依然指向同一容器。
    """

    towers: list = field(default_factory=list)        # list[Tower]
    enemies: list = field(default_factory=list)       # list[Enemy]
    projectiles: list = field(default_factory=list)   # list[Projectile]
    pickups: list = field(default_factory=list)       # list[Pickup]（地面掉落物）
    # 掉落物集合变更版本：增删/拾取时 +1，渲染层据此重建批量网格
    # （掉落物位置静态，只有集合变化才需要重烘焙）。
    pickups_revision: int = 0
    belts: list = field(default_factory=list)         # list[Belt]
    wires: list = field(default_factory=list)         # list[CableSegment]
    _towers_by_cell: dict = field(default_factory=dict)  # {(x,z): Tower}
    _belt_by_cell: dict = field(default_factory=dict)    # {(x,z): Belt}
    _wire_by_cell: dict = field(default_factory=dict)    # {(x,z): CableSegment}
    # ── 7.3.5 稳定实体 ID ──
    entity_seq: int = 0            # 单调递增分配器（reset 归零）
    research_slots: dict = field(default_factory=dict)  # {tower_id: ResearchLane}

    # ── ID 分配 ──────────────────────────────────────────

    def next_id(self) -> int:
        """分配下一个实体 ID（1 起单调递增）。"""
        self.entity_seq += 1
        return self.entity_seq

    def _ensure_id(self, e) -> int:
        """实体无 ID 则分配；返回实体 ID。

        无 entity_id 属性的对象（测试桩/临时占位）跳过且不消耗 ID
        （ensure_ids 兜底只服务真实实体）。
        """
        if not hasattr(e, "entity_id"):
            return 0
        eid = getattr(e, "entity_id", 0) or 0
        if eid <= 0:
            e.entity_id = eid = self.next_id()
        return eid

    def ensure_ids(self) -> None:
        """对仍为 0 的实体按列表顺序补 ID（测试直接 append 的兜底）。

        Simulation.step 末尾调用；ID 不进语义快照（golden 不变）。
        顺序固定：towers → belts → wires → enemies → projectiles → pickups
        （与 v12 序列化顺序一致）。

        已分配实体的检查走单次 getattr 快路径（无函数调用）；只有真的
        缺 ID 才进 _ensure_id。分配顺序/结果与逐实体调用完全一致。
        """
        eid = getattr
        ensure = self._ensure_id
        for e in self.towers:
            v = eid(e, "entity_id", 0)
            if v is None or v <= 0:
                ensure(e)
        for b in self.belts:
            v = eid(b, "entity_id", 0)
            if v is None or v <= 0:
                ensure(b)
        for w in self.wires:
            v = eid(w, "entity_id", 0)
            if v is None or v <= 0:
                ensure(w)
        for e in self.enemies:
            v = eid(e, "entity_id", 0)
            if v is None or v <= 0:
                ensure(e)
        for p in self.projectiles:
            v = eid(p, "entity_id", 0)
            if v is None or v <= 0:
                ensure(p)
        for p in self.pickups:
            v = eid(p, "entity_id", 0)
            if v is None or v <= 0:
                ensure(p)

    # ── 统一添加入口（分配 ID + append） ──────────────────

    def add_tower(self, t) -> int:
        """添加塔：分配 entity_id 并注册研究槽（Tower._research_slot）。"""
        eid = self._ensure_id(t)
        self.towers.append(t)
        slot = getattr(t, "_research_slot", None)
        if slot is not None:
            self.research_slots[eid] = slot
        return eid

    def add_belt(self, b) -> int:
        eid = self._ensure_id(b)
        self.belts.append(b)
        return eid

    def add_wire(self, w) -> int:
        eid = self._ensure_id(w)
        self.wires.append(w)
        return eid

    def add_enemy(self, e) -> int:
        eid = self._ensure_id(e)
        self.enemies.append(e)
        return eid

    def add_projectile(self, p) -> int:
        eid = self._ensure_id(p)
        self.projectiles.append(p)
        return eid

    def add_pickup(self, p) -> int:
        eid = self._ensure_id(p)
        self.pickups.append(p)
        self.pickups_revision += 1
        return eid

    def set_pickup_active(self, pickup, active: bool) -> None:
        """拾取/失活的统一入口：改 active 的同时推进 pickups_revision。

        渲染侧（render/pickup_batch）按 pickups_revision 重建掉落物网格，
        契约是"任何 active/成员变化都必须 bump"。直接写 `pickup.active =
        False` 漏 bump 时，靠 update_pickups 的数量比对在下一 tick 兜底
        （16ms 后自愈），但那一帧会多画一个已经消失的掉落物。新代码请走这里。
        """
        pickup.active = bool(active)
        self.pickups_revision += 1

    # ── 读档恢复（7.3.6 v12 用） ──────────────────────────

    def replace_belts(self, items) -> None:
        self.belts[:] = items

    def replace_wires(self, items) -> None:
        self.wires[:] = items

    def replace_enemies(self, items) -> None:
        self.enemies[:] = items

    def replace_projectiles(self, items) -> None:
        self.projectiles[:] = items

    def replace_pickups(self, items) -> None:
        self.pickups[:] = items
        self.pickups_revision += 1

    # ── 研究槽清理（塔摧毁 / _restart） ────────────────────

    def remove_research_slot(self, tower_id) -> None:
        """按 tower_id 从 research_slots 移除该塔的研究槽。

        调用方职责：塔被摧毁 / 移除时，由执行拆除的路径负责调用本方法，
        使 research_slots 与存活塔保持一致（v12 序列化按存活塔重建、
        不直接落盘本 dict，陈旧键不致命，但会话内累积属契约泄漏）。
        当前生产拆除路径尚未接入本方法（sim/systems/cleanup 只调
        research.remove_research_lane），陈旧键由 reset() / 读档 restore
        的 research_slots.clear() 兜底清空；接入点归 cleanup，不在本容器。
        """
        self.research_slots.pop(tower_id, None)

    def reset(self) -> None:
        """清空全部实体与索引（新游戏 / _restart）。"""
        self.towers.clear()
        self.enemies.clear()
        self.projectiles.clear()
        self.pickups.clear()
        self.pickups_revision += 1
        self.belts.clear()
        self.wires.clear()
        self._towers_by_cell.clear()
        self._belt_by_cell.clear()
        self._wire_by_cell.clear()
        self.entity_seq = 0
        self.research_slots.clear()