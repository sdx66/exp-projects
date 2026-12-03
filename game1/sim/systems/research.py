"""sim/systems/research.py - 研究服务（7.1 之后不再依赖 GameService 代理）。

把 game.py 的研究区段（科技查询/通道/队列/退款/重排）搬入本模块；
7.1 起状态归 ResearchState（sim/state/research.py），服务经构造函数
显式注入全部依赖（towers/inventory/get_money/change_money），
不再经 GameService 的 __getattr__ 转发。
7.5.1 事件完整化：notify（toast 回调）注入删除，sim 内不再直发提示，
全部提示改为 ResearchNotice 事件（`_pending` 队列，drain_events 按
"先 ResearchCompleted 再 ResearchNotice" 分组取出）；tick 产生的由
Simulation 在固定 drain 点聚合进 StepResult.events，用户动作类由调用方
（placement/UI）flush 当场交付。命名：下划线方法保持原名；grant_tech
等公开名供测试/GameDriver 使用。
"""

import config
import gamedata
import tech_tree as tt
from items import MATERIAL_NAMES_CN, TOOL_TYPES, material_count_kg, format_mass
from sim.events import ResearchCompleted, ResearchNotice
from sim.state.research import ResearchState


class ResearchService:
    """研究服务：科技查询/研究通道/队列/退款/搬迁/重排。

    7.1 只做研究；塔研究槽仍留在 Tower（7.2 迁 EntityStore）。
    """

    def __init__(self, state: ResearchState, *, towers, inventory,
                 get_money, change_money):
        self.state = state
        self._towers = towers          # Callable[[], list]
        self._inventory = inventory     # Inventory（背包）
        self._get_money = get_money     # -> int
        self._change_money = change_money  # (delta: int) -> None
        # 7.5.1：待发研究事件（ResearchCompleted/ResearchNotice）。
        # tick 产生的由 Simulation 在固定 drain 点取走；外部调用（placement）
        # 自行 drain 交付（先提示后自身 toast）。
        self._pending: list = []

    # ── 事件出站（7.5.1；替代原 notify 即时 toast） ──────────
    def _lane_tower_id(self, tower) -> int:
        """通道对应塔的稳定 ID（entity_id）；基地手研通道固定 0。"""
        if tower is self.state.base_lane:
            return 0
        return int(getattr(tower, "entity_id", 0) or 0)

    def _emit_notice(self, text: str) -> None:
        """排队一条研究提示（ResearchNotice 事件；由 drain 点交付）。"""
        self._pending.append(ResearchNotice(text))

    def drain_events(self) -> list:
        """取走全部待发研究事件：先 ResearchCompleted 再 ResearchNotice
        （组内保持产生顺序；sim-contract §4.2），并清空队列。

        调用点：Simulation.step（destroyed_towers 前 / research 后）、
        placement flush、重置时丢弃残留。
        """
        out = self._pending
        self._pending = []
        completed = [ev for ev in out if isinstance(ev, ResearchCompleted)]
        notices = [ev for ev in out if isinstance(ev, ResearchNotice)]
        return completed + notices

    def pending_count(self) -> int:
        """待发研究事件队列长度（命令总线取 dispatch 前水位用）。"""
        return len(self._pending)

    def collect_notices_from(self, marker: int) -> tuple:
        """取 `_pending[marker:]` 中 ResearchNotice 的文案并删除该段。

        命令总线用：dispatch 前记 pending_count() 作 marker，handler 后
        只取本次产生的提示（tick 内剩余事件仍在队列，由 Simulation 在
        固定 drain 点取走——两条路径不重叠，sim-contract §4.2）。
        """
        new = self._pending[marker:]
        del self._pending[marker:]
        return tuple(ev.text for ev in new if isinstance(ev, ResearchNotice))

    # ─── 科技 ────────────────────────────────────────────────
    def _has_effect_tech(self, effect_key: str) -> bool:
        """是否已研究"具有某效果键"的科技（按突破点表的 effect 字段查找）。"""
        return any(
            self.has_tech(tid)
            for tid in gamedata.TECH_EFFECT_NODES.get(effect_key, []))

    def has_tech(self, tech_id: str) -> bool:
        """某科技是否已解锁。

        新突破点 ID 直查；legacy ID 经 TECH_LEGACY_MAP 归一后再查
        （旧存档 v3 载入时已迁移，此处兜底）。
        """
        if tech_id in self.state.unlocked:
            return True
        new_id = gamedata.TECH_LEGACY_MAP.get(tech_id)
        return bool(new_id) and new_id in self.state.unlocked

    def tech_label(self, tech_id: str) -> str:
        """科技 ID 的显示名：突破点中文名 → legacy 中文名 → 原始 ID 兜底。"""
        bt = gamedata.TECH_BREAKTHROUGHS.get(tech_id)
        if bt:
            return bt.get("name_cn") or tech_id
        legacy = gamedata.TECH_TREE.get(tech_id)
        if legacy:
            return legacy.get("name_cn") or tech_id
        return tech_id

    def tech_damage_mult(self):
        """科技带来的塔伤害倍率（flint_knapping +10%）"""
        return gamedata.TECH_EFFECTS.get("tower_damage", 1.0) if self._has_effect_tech("tower_damage") else 1.0

    def build_cost_mult(self):
        """科技带来的建造费用倍率（hafting_joinery -15%）"""
        return gamedata.TECH_EFFECTS.get("build_cost", 1.0) if self._has_effect_tech("build_cost") else 1.0

    def tower_cost(self, tower_type, footprint=None):
        """塔造价。开采塔按足迹面积缩放（3×3=基础价，越大越贵）。

        footprint=(m,n) 为开采塔待放足迹；其他塔忽略。
        """
        cost = tower_type.base_cost * self.build_cost_mult()
        if getattr(tower_type, "is_mining", False):
            m, n = footprint or (3, 3)  # 开采塔默认 3×3 足迹（7.1 不读 UI 状态）
            cost *= (int(m) * int(n)) / 9.0
        return int(cost)

    def research_towers(self):
        """所有研究塔（每座是一条独立研究通道）。"""
        return [t for t in self._towers() if getattr(t, "is_research", False)]

    def _active_research(self):
        """全通道（研究塔 + 基地手研）当前在研科技 id 集合。"""
        out = {t.research_current for t in self.research_towers()
               if getattr(t, "research_current", None)}
        if getattr(self.state.base_lane, "research_current", None):
            out.add(self.state.base_lane.research_current)
        return out

    def _queued_research(self):
        """全通道（研究塔 + 基地手研）排队中科技 id 集合。"""
        out = set()
        for t in self.research_towers():
            out.update(getattr(t, "research_queue", ()) or ())
        out.update(getattr(self.state.base_lane, "research_queue", ()) or ())
        return out

    def research_lanes(self):
        """研究通道快照（科技树面板/HUD/ETA 用）。

        研究塔每座一条通道；基地手研通道（tower=None）仅在已有内容
        （在研/排队/阻塞）时出现，避免空转常驻一行。
        """
        lanes = [t.lane_dict() for t in self.research_towers()]
        b = self.state.base_lane
        if (getattr(b, "research_current", None)
                or getattr(b, "research_queue", None)
                or getattr(b, "research_blocked_reason", None)):
            lanes.append(b.lane_dict())
        return lanes

    def _tick_research(self, dt):
        """推进全部研究通道（每塔独立计时 + 基地手研，并行互不阻塞）。

        在研通道：递减计时，归零 → 完成并自动启动队首；
        空闲但有队首：尝试启动（前置失效 → 移除无效项并退款；缺材料/工具等
        站点条件 → 置 blocked_reason 逐帧重试）。
        读档后可能出现 current 为空而队列非空，同样由该分支恢复。
        """
        for tower in self.research_towers() + [self.state.base_lane]:
            if tower.research_current:
                tower.research_timer -= dt
                if tower.research_timer <= 0:
                    self._complete_research(tower)
            elif tower.research_queue:
                self._start_next_in_queue(tower)

    def _complete_research(self, tower):
        """通道内当前研究完成：复验条件/消耗材料 → 解锁 + 复位槽位 + 事件。

        v13.1：mat_req 在完成时消耗（研究期间需持续持有）。完成瞬间材料
        被取走 → 不完成、置 blocked_reason 逐帧重试（不丢进度、不丢材料）。
        工具/学识只作门槛，不消耗。

        7.5.1：先发 ResearchCompleted（事实，带通道 tower_id）再发完成提示
        ResearchNotice（drain_events 分组保证 RC 恒在 N 前）。
        """
        if not getattr(tower, "research_current", None):
            return
        done = tower.research_current
        st_ok, st_reason = self._station_satisfied(done, tower)
        if not st_ok:
            tower.research_timer = 0.0
            tower.research_blocked_reason = st_reason
            return
        tower.research_blocked_reason = None
        consumed = self._consume_research_materials(tower, done)
        tower.research_current = None
        tower.research_timer = 0.0
        tower.research_total = 0.0
        self.state.unlocked.add(done)
        self._pending.append(ResearchCompleted(done, self._lane_tower_id(tower)))
        suffix = f"（消耗 {consumed}）" if consumed else ""
        self._emit_notice(
            f"科技研究完成：{tt.tech_tree().node_name(done)}{suffix}")
        self._start_next_in_queue(tower)

    def _consume_research_materials(self, lane, tech_id) -> str:
        """完成时按 mat_req 扣料（件数→kg），返回消耗文案；无需求返回 ""。

        基地手研从背包扣，研究塔从塔内仓储扣。调用前已通过
        _station_satisfied（数量充足），此处仍按实际取出量记账。
        """
        _attr, _tool, mat_req = tt.tech_tree().node_requirements(tech_id)
        if not mat_req:
            return ""
        is_hand = lane is self.state.base_lane
        parts = []
        for mat, amt in mat_req.items():
            kg = material_count_kg(mat, amt)
            if is_hand:
                got = kg if self._inventory.remove_material(mat, kg) else 0.0
            else:
                got = float(lane.withdraw(mat, kg) or 0.0)
            if got > 0:
                parts.append(
                    f"{MATERIAL_NAMES_CN.get(mat, mat)} {format_mass(got)}")
        return "、".join(parts)

    def _station_satisfied(self, tech_id, tower=None):
        """检查站点的研究条件，返回 (ok, reason)。

        station=false（手研）：无需研究塔/学识/工具，但若该科技定义了
          mat_req（研发材料），需背包持有（完成时消耗）。
        station=true 且 tower 给定 → 只查该塔；tower=None → 任意一座满足即可。
        条件：学识 ≥ attr_req，且塔内存有所需工具(tool_req)与材料(mat_req)。
        工具只检查（可复用）；材料在开始与完成时检查，完成时扣除（v13.1）。
        """
        tree = tt.tech_tree()
        if not tree.node_station(tech_id):
            # 手研：无塔/学识/工具要求；材料从背包检查（配方件数 → kg）
            _attr, _tool, mat_req = tree.node_requirements(tech_id)
            if mat_req and not all(
                    self._inventory.get_material(m) + 1e-9
                    >= material_count_kg(m, amt)
                    for m, amt in mat_req.items()):
                parts = "、".join(
                    f"{MATERIAL_NAMES_CN.get(m, m)} {format_mass(material_count_kg(m, n))}"
                    for m, n in mat_req.items())
                return False, f"需要材料: {parts}"
            return True, ""
        attr_req, tool_req, mat_req = tree.node_requirements(tech_id)
        candidates = [tower] if tower is not None else self.research_towers()
        for t in candidates:
            if not getattr(t, "is_research", False):
                continue
            if t.research_attribute() < attr_req:
                continue
            tools = t.storage.get("tools", ())
            if not all(tool in tools for tool in tool_req):
                continue
            mats = t.storage.get("materials", {})
            if not all(mats.get(mat, 0.0) + 1e-9 >= material_count_kg(mat, amt)
                       for mat, amt in mat_req.items()):
                continue
            return True, ""
        # 收集缺项供提示（用已验证字库字符）
        parts = []
        if attr_req > 0:
            parts.append(f"学识≥{attr_req}")
        if tool_req:
            parts.append("工具:" + ",".join(TOOL_TYPES.get(x, x).label_cn if x in TOOL_TYPES else x
                                            for x in tool_req))
        if mat_req:
            parts.append("材料:" + ",".join(
                f"{MATERIAL_NAMES_CN.get(m, m)} {format_mass(material_count_kg(m, n))}"
                for m, n in mat_req.items()))
        return False, "需要研究塔(" + ";".join(parts) + ")"

    def _pick_research_tower(self, tech_id):
        """从满足 station 条件的研究塔中选目标塔（时间感知并行分摊）。

        优先级（最大化并行吞吐、降低 makespan）：
          1) 排除队列已满的塔（防误点连锁扣钱，与 _can_rehome 同上限）；
          2) 时间负载最小——空闲塔为 0 优先，忙塔按"在研剩余 + 队列预估时长"
             升序（按时间而非项目个数均分，塔越多收益越明显）；
          3) 时间相同时学识高者优先（兼顾后续高学识科技的 station 门槛）。
        手动点通道条指派目标塔的路径不受影响（tower 显式传入）。
        """
        best = None
        best_key = None
        for t in self.research_towers():
            if not self._station_satisfied(tech_id, t)[0]:
                continue
            if self._lane_load(t) >= config.RESEARCH_QUEUE_MAX:
                continue
            key = (self._lane_time_load(t), -t.research_attribute())
            if best_key is None or key < best_key:
                best, best_key = t, key
        return best

    def _lane_time_load(self, tower):
        """时间感知负载：在研项剩余时间 + 队列各项预估时长之和（秒）。

        仅用于 _pick_research_tower（选塔热路径）以最大化并行吞吐——按"项目
        个数"均分在塔多时会浪费空闲（5 塔实测 1.18x makespan，按时间 1.03x）。
        重排/队列上限仍用计数版 _lane_load（其收敛性证明依赖负载为整数）。
        """
        nodes = tt.tech_tree().nodes
        total = 0.0
        if getattr(tower, "research_current", None):
            rem = getattr(tower, "research_timer", 0.0)
            total += rem if rem and rem > 0 else float(
                nodes.get(tower.research_current, {}).get("time", 0) or 0)
        for tid in (getattr(tower, "research_queue", ()) or ()):
            total += float(nodes.get(tid, {}).get("time", 0) or 0)
        return total

    def _find_research_lane(self, tech_id):
        """返回在研/排队该科技的研究通道（研究塔或基地手研；无则 None）。"""
        for t in self.research_towers():
            if (getattr(t, "research_current", None) == tech_id
                    or tech_id in (getattr(t, "research_queue", ()) or ())):
                return t
        b = self.state.base_lane
        if (getattr(b, "research_current", None) == tech_id
                or tech_id in (getattr(b, "research_queue", ()) or ())):
            return b
        return None

    def _refund_tech(self, tech_id):
        """退还该科技研究费用（全额）。"""
        cost = tt.tech_tree().nodes.get(tech_id, {}).get("cost", 0)
        self._change_money(int(cost))
        return int(cost)

    def _research_tech(self, tech_id, tower=None):
        """把科技加入研究通道队列；通道空闲则立即开始。

        station=false（无需研究塔）→ 基地手研通道 base_research，与塔无关；
        station=true → 研究塔队列（tower=None 自动分摊到空闲/最短队列塔）。
        入队即扣钱；取消/拆塔可退款。前置前瞻：要求 当前已解锁 ∪ 目标通道队列
        中更靠前的项（会先完成解锁）满足 requires，否则拒绝入队——防止错序
        导致队列前端永久阻塞。真正开始研究时再以"当下已解锁集合"复验（见
        _start_next_in_queue）。
        """
        tree = tt.tech_tree()
        node = tree.nodes.get(tech_id)
        if not node:
            # 尝试 legacy ID 映射
            legacy_map = gamedata.TECH_LEGACY_MAP
            new_id = legacy_map.get(tech_id)
            if new_id:
                tech_id = new_id
                node = tree.nodes.get(tech_id)
        if not node:
            return False
        # 已解锁 / 全局唯一（在研或已排队）
        if tech_id in self.state.unlocked:
            self._emit_notice("已解锁")
            return False
        if tech_id in self._active_research():
            self._emit_notice("正在研究中")
            return False
        if tech_id in self._queued_research():
            self._emit_notice("已在队列中")
            return False
        # 资金
        cost = node.get("cost", 0)
        if self._get_money() < cost:
            self._emit_notice(f"资金不足 (需要 {cost})")
            return False
        # 通道选择：station=false → 基地手研；否则研究塔
        station = tree.node_station(tech_id)
        if station:
            towers = self.research_towers()
            if tower is None:
                if not towers:
                    self._emit_notice("需要一座研究塔")
                    return False
                tower = self._pick_research_tower(tech_id)
                if tower is None:
                    st_ok, st_reason = self._station_satisfied(tech_id)
                    self._emit_notice(st_reason if not st_ok else "需要一座研究塔")
                    return False
            elif tower not in self._towers() or not getattr(tower, "is_research", False):
                self._emit_notice("需要一座研究塔")
                return False
            lane = tower
        else:
            # station=false：不占研究塔，忽略 tower 参数统一走基地手研
            lane = self.state.base_lane
        # 前置前瞻（history#D9）：requires ⊆ unlocked ∪ {本通道队列更靠前的项 ∪ 当前在研项
        # （当前项先于一切队列项完成、会解锁其前置）}
        ahead = set(getattr(lane, "research_queue", ()) or ())
        if getattr(lane, "research_current", None):
            ahead.add(lane.research_current)
        missing = [r for r in (node.get("requires", []) or [])
                   if r not in self.state.unlocked and r not in ahead]
        if missing:
            self._emit_notice("需要前置: " + "、".join(tree.node_name(m) for m in missing[:3])
                       + "（请先解锁或先排入本通道队列）")
            return False
        # station 条件（学识/工具/材料）校验到目标通道（station=false 恒满足）
        st_ok, st_reason = self._station_satisfied(tech_id, lane)
        if not st_ok:
            self._emit_notice(st_reason)
            return False
        # 队列上限（当前在研 + 排队总数，防误点连锁扣钱）
        total = len(lane.research_queue) + (1 if lane.research_current else 0)
        if total >= config.RESEARCH_QUEUE_MAX:
            self._emit_notice(f"该研究通道队列已满 ({config.RESEARCH_QUEUE_MAX})")
            return False
        self._change_money(-int(cost))
        lane.research_queue.append(tech_id)
        if not getattr(lane, "research_current", None):
            self._start_next_in_queue(lane)
        return True

    def _start_next_in_queue(self, tower):
        """开始时刻校验队首（以当下 unlocked_tech 为准）并启动；失败分两类：

        前置缺失 → 若该前置正被"其它通道"在研/排队（会先完成解锁），保留为
          blocked "等待前置: X(正在Tn/手研)" 等待（逐帧重试自愈）；否则该项目
          已失效（前置被取消或数据异常，永远无法解锁）→ 移除该无效项并全额
          退款，继续处理下一个队首，直到队列清空或有项开工。
        station 条件不足（工具/材料被取走）→ blocked 具体原因，不丢弃不退款，
          逐帧重试（D6）。解锁集只增不减，配合入队前瞻，正常数据下开始时刻
          前置必然满足；本分支是异常数据/取消操作的兜底。
        """
        tree = tt.tech_tree()
        tower.research_blocked_reason = None
        while tower.research_queue and not tower.research_current:
            front = tower.research_queue[0]
            missing = tree.missing_requires(front, self.state.unlocked)
            if missing:
                # 缺失前置能否在"别的通道"推进？本通道队列里的不算：排在
                # 阻塞队首之后永远轮不到；当前项/更靠前项不存在（总是队首
                # 才会走到这里）。
                # 能推进 → 保留等待并标明在哪条通道（区别于"前置彻底无人
                # 研究"的死项，避免玩家误以为卡死）；否则 → 移除退款。
                waiting_src = None
                for r in missing:
                    lane = self._find_research_lane(r)
                    if lane is not None and lane is not tower:
                        waiting_src = lane
                        break
                if waiting_src is not None:
                    if waiting_src is self.state.base_lane:
                        where = "手研"
                    elif waiting_src in self.research_towers():
                        where = "T%d" % (self.research_towers().index(waiting_src) + 1)
                    else:
                        where = "其他通道"
                    tower.research_blocked_reason = (
                        "等待前置: " + tree.node_name(r)
                        + f"(正在{where})")
                    return
                dropped = tower.research_queue.pop(0)
                self._refund_tech(dropped)
                self._emit_notice(f"已移除并退款：{tree.node_name(dropped)}（前置未在研究）")
                continue
            st_ok, st_reason = self._station_satisfied(front, tower)
            if not st_ok:
                tower.research_blocked_reason = st_reason
                return
            tower.research_queue.pop(0)
            node = tree.nodes.get(front, {})
            tower.research_current = front
            tower.research_total = float(node.get("time", 0))
            tower.research_timer = tower.research_total

    def _cancel_research(self, tech_id=None, tower=None):
        """取消某科技的研究（在研或排队均可），全额退款。

        tech_id=None → 取消 tower 的当前在研项。返回是否取消成功。
        """
        tree = tt.tech_tree()
        if tech_id is None:
            if tower is None or not getattr(tower, "research_current", None):
                return False
            tech_id = tower.research_current
            tower.research_current = None
            tower.research_timer = 0.0
            tower.research_total = 0.0
            self._refund_tech(tech_id)
            self._start_next_in_queue(tower)
            self._emit_notice(f"已取消研究：{tree.node_name(tech_id)}（退款）")
            return True
        lane = self._find_research_lane(tech_id)
        if lane is None:
            return False
        if lane.research_current == tech_id:
            lane.research_current = None
            lane.research_timer = 0.0
            lane.research_total = 0.0
        else:
            try:
                lane.research_queue.remove(tech_id)
            except ValueError:
                return False
        self._refund_tech(tech_id)
        self._start_next_in_queue(lane)
        self._emit_notice(f"已取消排队：{tree.node_name(tech_id)}（退款）")
        return True

    def _cancel_tower_research(self, tower, refund=True):
        """塔被拆/毁：取消该塔 current+queue 的全部研究（默认全额退款）。"""
        cancelled = []
        if getattr(tower, "research_current", None):
            cancelled.append(tower.research_current)
            tower.research_current = None
            tower.research_timer = 0.0
            tower.research_total = 0.0
        cancelled.extend(getattr(tower, "research_queue", ()) or ())
        tower.research_queue = []
        tower.research_blocked_reason = None
        if not cancelled:
            return
        if refund:
            for tid in cancelled:
                self._refund_tech(tid)
        names = "、".join(tt.tech_tree().node_name(t) for t in cancelled[:3])
        if len(cancelled) > 3:
            names += f" 等{len(cancelled)}项"
        self._emit_notice(f"研究中断：{names}" + ("（已退款）" if refund else ""))

    # ─── 研究队列重排（增建/拆除研究塔时） ──────────────────────

    def _lane_load(self, tower):
        """研究通道负载：在研 1 分 + 排队项数（与 _pick_research_tower 一致）。"""
        return ((1 if getattr(tower, "research_current", None) else 0)
                + len(getattr(tower, "research_queue", ()) or ()))

    def _can_rehome(self, tech_id, lane):
        """tech_id 可否迁入 lane：不超队列上限 + lane 满足站点条件 + 前置可满足。

        前置可满足 = requires ⊆ unlocked ∪ {lane 在研} ∪ lane 队列（队列为
        FIFO，排前面的项会先完成解锁）。满足后该项迁入必然可直接开工，
        不会因重排产生新的永久阻塞队列（跨通道的前置等待交给既有逐帧
        自动恢复机制兜底）。
        """
        if self._lane_load(lane) >= config.RESEARCH_QUEUE_MAX:
            return False
        if not self._station_satisfied(tech_id, lane)[0]:
            return False
        node = tt.tech_tree().nodes.get(tech_id, {})
        requires = node.get("requires", []) or []
        if not requires:
            return True
        ahead = set(getattr(lane, "research_queue", ()) or ())
        if getattr(lane, "research_current", None):
            ahead.add(lane.research_current)
        return all(r in self.state.unlocked or r in ahead for r in requires)

    def _donor_chain_ok(self, donor, index):
        """源通道链保护：donor.queue[index] 移走后，其后排队项不依赖它。"""
        tree = tt.tech_tree()
        tid = donor.research_queue[index]
        for later in donor.research_queue[index + 1:]:
            if tid in (tree.nodes.get(later, {}).get("requires", []) or []):
                return False
        return True

    def _first_rehomeable(self, donor, acceptor):
        """donor 队首→队尾找第一个可迁往 acceptor 的排队项（受源链保护）。"""
        for i, tid in enumerate(donor.research_queue):
            if not self._can_rehome(tid, acceptor):
                continue
            if not self._donor_chain_ok(donor, i):
                continue
            return tid
        return None

    def rebalance_research_lanes(self):
        """增建研究塔后调用：把排队项从负载重的塔摊到更轻的满足条件塔。

        只移动排队项（在研项不动、不打断源通道前置链）；要求目标塔负载
        至少比源通道轻 2（仅差 1 的移动不改变负载平方和
        ((la+1)²+(ld−1)²−la²−ld² = 2(la−ld)+2 = 0)，会在两塔之间来回搬运
        永不收敛——旧实现实测打满 10000 次 guard 仍不终止且发生在放塔的
        同一帧内）、满足站点条件、不超队列上限、前置可满足。每次移动都使
        各通道负载的平方和严格下降（≤ −2），必然终止，且最终各通道负载
        相差不超过 1（被前置链/站点条件阻止的情况除外；差 1 已算均衡）。
        结束后空转通道立即尝试启动队首（迁入即开工）。
        """
        lanes = self.research_towers()
        if len(lanes) < 2:
            return
        moved_any = False
        guard = 0
        while True:
            guard += 1
            if guard > 10000:
                break
            moved = False
            for donor in sorted(lanes, key=self._lane_load, reverse=True):
                if not donor.research_queue:
                    continue
                ld = self._lane_load(donor)
                for acceptor in sorted(lanes, key=self._lane_load):
                    if acceptor is donor:
                        continue
                    # 只迁往"至少轻 2"的通道（差 1 的移动平方和不下降，
                    # 会来回搬运永不收敛，见函数注释）。
                    if self._lane_load(acceptor) + 1 >= ld:
                        break
                    tid = self._first_rehomeable(donor, acceptor)
                    if tid is None:
                        continue
                    donor.research_queue.remove(tid)
                    acceptor.research_queue.append(tid)
                    moved = moved_any = True
                    break
                if moved:
                    break
            if not moved:
                break
        if moved_any:
            for lane in lanes:
                if not lane.research_current and lane.research_queue:
                    self._start_next_in_queue(lane)

    def remove_research_lane(self, tower, refund=True):
        """研究塔被拆/毁：优先把其研究迁移到其它研究塔，无处承接才取消。

        在研项：按剩余时间迁到空闲（无在研）且满足站点条件、负载最轻的塔；
        排队项：逐个迁到负载最轻且满足站点条件的塔（依赖已迁出/在研/在队
        前置的项只可能落到同一条通道，前置链自动跟随）。
        迁移失败项按 refund 决定是否退款。返回 (migrated, cancelled)。
        """
        tree = tt.tech_tree()
        lanes = [t for t in self.research_towers()
                 if t is not tower and getattr(t, "active", True)]
        migrated, cancelled = [], []
        # 1) 在研项：迁到空闲塔续跑（不打断其它在研项），保留剩余时间
        if getattr(tower, "research_current", None):
            cur = tower.research_current
            rem, tot = tower.research_timer, tower.research_total
            idle = [t for t in lanes if not getattr(t, "research_current", None)]
            home = None
            for t in sorted(idle, key=lambda t: (self._lane_load(t),
                                                 -t.research_attribute())):
                if self._station_satisfied(cur, t)[0]:
                    home = t
                    break
            if home is not None:
                home.research_current = cur
                home.research_timer = rem
                home.research_total = tot
                migrated.append(cur)
            else:
                cancelled.append(cur)
                if refund:
                    self._refund_tech(cur)
            tower.research_current = None
            tower.research_timer = 0.0
            tower.research_total = 0.0
        # 2) 排队项：FIFO 逐个迁移到负载最轻的满足条件塔
        for tid in list(getattr(tower, "research_queue", ()) or ()):
            home = None
            for t in sorted(lanes, key=lambda t: (self._lane_load(t),
                                                  -t.research_attribute())):
                if self._can_rehome(tid, t):
                    home = t
                    break
            if home is None:
                cancelled.append(tid)
                if refund:
                    self._refund_tech(tid)
            else:
                home.research_queue.append(tid)
                migrated.append(tid)
        tower.research_queue = []
        tower.research_blocked_reason = None
        # 3) 空转目标塔立即尝试启动队首（迁入即开工）
        for lane in lanes:
            if not getattr(lane, "research_current", None) and lane.research_queue:
                self._start_next_in_queue(lane)
        # 4) 提示
        if migrated:
            names = "、".join(tree.node_name(t) for t in migrated[:3])
            if len(migrated) > 3:
                names += f" 等{len(migrated)}项"
            self._emit_notice(f"研究迁移：{names}（已移至其他研究塔）")
        if cancelled:
            names = "、".join(tree.node_name(t) for t in cancelled[:3])
            if len(cancelled) > 3:
                names += f" 等{len(cancelled)}项"
            self._emit_notice(f"研究中断：{names}" + ("（已退款）" if refund else ""))
        return migrated, cancelled

    def _tech_gate_ok(self, requires_tech) -> bool:
        """科技前置是否已全部解锁（requires_tech 可为 None/[]/tuple/list）。"""
        if not requires_tech:
            return True
        return all(self.has_tech(t) for t in requires_tech)

    def _craft_tech_missing(self, requires_tech) -> list:
        """返回未解锁的科技前置列表（空 = 已全部解锁）。"""
        if not requires_tech:
            return []
        return [t for t in requires_tech if not self.has_tech(t)]

    # ─── 公开调试/驱动入口（GameDriver 与场景测试用） ──────────

    def grant_tech(self, tech_id: str) -> bool:
        """调试/测试快捷解锁（不涉及资金/队列副作用）。"""
        if tech_id in self.state.unlocked:
            return False
        self.state.unlocked.add(tech_id)
        return True

    def research_tech(self, tech_id: str, tower=None):
        """公开入口：把科技加入研究通道队列。← _research_tech"""
        return self._research_tech(tech_id, tower=tower)

    def cancel_research(self, tech_id=None, tower=None):
        """公开入口：取消在研/排队并全额退款。← _cancel_research"""
        return self._cancel_research(tech_id, tower=tower)

    def cancel_tower_research(self, tower, refund=True):
        """公开入口：塔被拆/毁时取消其全部研究。← _cancel_tower_research"""
        return self._cancel_tower_research(tower, refund=refund)

    def queued_research(self):
        """公开入口：全通道排队科技集合。← _queued_research"""
        return self._queued_research()

    def active_research(self):
        """公开入口：全通道在研科技集合。← _active_research"""
        return self._active_research()

    def lane_load(self, tower):
        """公开入口：通道负载（在研 1 分 + 排队数）。← _lane_load"""
        return self._lane_load(tower)

    def tick_research(self, dt):
        """公开入口：推进全部研究通道。← _tick_research"""
        return self._tick_research(dt)



    def station_satisfied(self, tech_id, tower=None):
        """公开入口：站点研究条件检查。← _station_satisfied"""
        return self._station_satisfied(tech_id, tower=tower)

    def pick_research_tower(self, tech_id):
        """公开入口：为科技挑选研究塔。← _pick_research_tower"""
        return self._pick_research_tower(tech_id)

    def complete_research(self, tower):
        """公开入口：完成通道当前研究。← _complete_research"""
        return self._complete_research(tower)
