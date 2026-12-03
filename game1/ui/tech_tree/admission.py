"""ui/tech_tree/admission.py - 研究准入/点击闸门（7.4.6 拆包）。
_research_admission/_admission_*/_on_research_click/_research_click_lane。
7.5.2a：写调用改命令 dispatch（view.dispatch → ctx.commands），
读（pick_research_tower / state.base_lane / queued_research）留在准入内。
"""


import tech_tree as tt
import config
from sim.commands import CancelResearch, ResearchTech

class AdmissionMixin:
    """AdmissionMixin（mixin，方法自 ui/tech_tree.py 原样搬入）。"""

    def _research_click_lane(self, node_id):
        """复现 game._research_tech 的通道选择，返回点击将占用的通道对象。

        station=false → 基地手研通道（不占研究塔）；station=true 且手动指派
        目标塔 → 该塔；否则自动选最优塔（game._pick_research_tower），
        选不到（无研究塔满足站点条件 / 可用塔队列已满）时返回 None。
        供 _research_admission（按钮 enabled 与点击闸门同源判定）解析
        目标通道做 D9 前瞻与 BUG-117 容量预判，不做 station 校验。
        """
        game = self.view
        if game is None:
            return None
        if tt.tech_tree().node_station(node_id):   # 原误用模块级 tt.node_station（不存在）
            tower = self._target_tower()
            if tower is None:
                tower = game.research.pick_research_tower(node_id)
            return tower
        return game.research.state.base_lane
    def _research_admission(self, node_id, game_money=0, unlocked_tech=None,
                            lanes=None):
        """与 game._research_tech 同源的入队准入判定（TT1 重做）。

        返回 (ok, reason)。研究按钮的 enabled/灰字原因与 _on_research_click
        的点击闸门共用本判定这一唯一入口，保证"按钮可点性 == 点击实际准入"
        ——不允许"按钮灰字禁用却能点成功扣款"的漂移。拒绝分支与
        game._research_tech 一一对应（顺序一致）：
          已解锁 / 正在研究中 / 已在队列 → 资金不足 →
          通道选择（station=false → 基地手研通道恒存在；station=true →
          手动指派塔或自动最优塔，选不到可用塔即拒绝）→
          D9 前置前瞻（requires ⊆ 已解锁 ∪ 目标通道队列更靠前项 ∪ 在研项；
          不经 can_research——它对前置只认已解锁，正是旧 bug 的短路源）→
          站点条件（学识/工具/材料，校验到目标通道）→
          队列容量（BUG-117：在研 + 排队 ≥ RESEARCH_QUEUE_MAX 即拒绝）。

        有 self.view 时数据一律取自 game（money/unlocked_tech/research_lanes，
        与点击执行天然同源）；game 为 None（无 game 渲染/脚本）退化为传入
        参数 + lanes 快照的等效判定（station=true 无塔可选即拒绝、站点条件
        跳过）。
        """
        game = self.view
        ok, reason, tree, node, unlocked, lanes = self._admission_setup(
            game, node_id, game_money, unlocked_tech, lanes)
        if not ok:
            return False, reason
        station = tree.node_station(node_id)
        ok, reason, lane, queue, current = self._admission_channel(
            game, station, node_id, lanes)
        if not ok:
            return False, reason
        ok, reason = self._admission_ahead(tree, node, queue, current, unlocked)
        if not ok:
            return False, reason
        ok, reason = self._admission_station(game, node_id, lane)
        if not ok:
            return False, reason
        ok, reason = self._admission_capacity(queue, current)
        if not ok:
            return False, reason
        return True, ""
    def _admission_setup(self, game, node_id, game_money, unlocked_tech, lanes):
        """数据准备与前置拒绝分支：返回 (ok, reason, tree, node, unlocked, lanes)。

        节点存在性、资金/解锁数据源选择（game 优先）、已解锁/在研/已排队/
        资金不足四重前置拒绝，均与 game._research_tech 同源同序。
        """
        tree = tt.tech_tree()
        node = tree.nodes.get(node_id)
        if not node:
            return False, "节点不存在", None, None, None, None
        if game is not None:
            money = game.money
            unlocked = game.research.state.unlocked
            lanes = self._lanes()
        else:
            money = game_money
            unlocked = set(unlocked_tech or ())
            lanes = list(lanes or ())
        active_ids = {l.get("current") for l in lanes if l.get("current")}
        queued_ids = {q for l in lanes for q in (l.get("queue") or ())}
        if node_id in unlocked:
            return False, "已解锁", None, None, None, None
        if node_id in active_ids:
            return False, "正在研究中", None, None, None, None
        if node_id in queued_ids:
            return False, "已在队列中", None, None, None, None   #（按钮层该态改走"取消排队"分支）
        cost = node.get("cost", 0)
        if money < cost:
            return False, f"资金不足 (需要 {cost})", None, None, None, None
        return True, "", tree, node, unlocked, lanes
    def _admission_channel(self, game, station, node_id, lanes):
        """通道选择：返回 (ok, reason, lane, queue, current)。

        通道选择：station=false → 基地手研（忽略指派塔）；station=true →
        指派塔或自动最优塔（无塔满足站点条件 / 可用塔队列已满 → None）。
        """
        if game is not None:
            lane = self._research_click_lane(node_id)
            if station and lane is None:
                st_ok, st_reason = game.research.station_satisfied(node_id)
                if not st_ok:
                    return False, st_reason, None, None, None
                return False, f"该研究通道队列已满 ({config.RESEARCH_QUEUE_MAX})", None, None, None
            queue = tuple(getattr(lane, "research_queue", None) or ())
            current = getattr(lane, "research_current", None)
            return True, "", lane, queue, current
        lane = None
        if station:
            return False, "需要研究塔", None, None, None
        hand = next((l for l in lanes
                     if l.get("hand") or l.get("tower") is None), None) or {}
        queue = tuple(hand.get("queue") or ())
        current = hand.get("current")
        return True, "", lane, queue, current
    def _admission_ahead(self, tree, node, queue, current, unlocked):
        """D9 前置前瞻：返回 (ok, reason)。

        与 game._research_tech 同式内联：本通道队列既有项对新入队项必然"更靠前"、
        会先完成解锁，故 ahead = 队列 ∪ 在研项。
        """
        ahead = set(queue)
        if current:
            ahead.add(current)
        missing = [r for r in (node.get("requires", []) or [])
                   if r not in unlocked and r not in ahead]
        if missing:
            return False, ("需要前置: "
                           + "、".join(tree.node_name(m) for m in missing[:3])
                           + "（请先解锁或先排入本通道队列）")
        return True, ""
    def _admission_station(self, game, node_id, lane):
        """站点条件校验：返回 (ok, reason)。

        game=None 无法查验背包/塔内工具材料，跳过——与旧按钮一致。
        """
        if game is not None:
            st_ok, st_reason = game.research.station_satisfied(node_id, lane)
            if not st_ok:
                return False, st_reason
        return True, ""
    def _admission_capacity(self, queue, current):
        """队列容量校验（BUG-117）：返回 (ok, reason)。

        与 game._research_tech 的上限判定同式同源。
        """
        total = len(queue) + (1 if current else 0)
        if total >= config.RESEARCH_QUEUE_MAX:
            return False, f"该研究通道队列已满 ({config.RESEARCH_QUEUE_MAX})"
        return True, ""
    def _on_research_click(self):
        """研究按钮点击回调。

        已排队 → 取消并退款；否则把选中科技加入目标塔队列（自动选最优塔）。
        入队闸门与按钮禁用判定共用 _research_admission（与 game._research_tech
        同源）：不通过则不 dispatch、不扣款、不入队（TT1）——拒绝原因已由
        按钮灰字显示，此处静默返回即可。
        7.5.2a：写调用改命令（view.dispatch(ResearchTech/CancelResearch)），
        payload 携带解析后的 tower_id（实体 ID；基地/自动 = 0），不读鼠标、
        不传对象。
        """
        if not (self.view and self.selected_id):
            return
        if self.selected_id in self.view.research.queued_research():
            self.view.dispatch(CancelResearch(tech_id=self.selected_id))
            return
        ok, _reason = self._research_admission(self.selected_id)
        if not ok:
            return
        tower = self._target_tower()
        tower_id = 0 if tower is None \
            else int(getattr(tower, "entity_id", 0) or 0)
        self.view.dispatch(ResearchTech(self.selected_id, tower_id=tower_id))
