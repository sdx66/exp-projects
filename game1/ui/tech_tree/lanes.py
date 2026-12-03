"""ui/tech_tree/lanes.py - 研究通道（7.4.6 拆包自 ui/tech_tree.py）。
_lanes/lanes_h/lane_rows/lane_buttons/_target_tower。
"""


import ui_config as ui

class LanesMixin:
    """LanesMixin（mixin，方法自 ui/tech_tree.py 原样搬入）。"""

    def _lanes(self):
        """当前研究通道列表（来自 game；无 game 或场上无研究塔 → 空/仅基地手研）。"""
        if self.view is None:
            return []
        lanes = self.view.research.research_lanes()
        return lanes or []
    def lanes_h(self):
        """研究通道条占用的垂直高度（无研究塔为 0）。"""
        n = len(self._lanes())
        if n <= 0:
            return 0
        return min(n, ui.TECHTREE_LANE_MAX_ROWS) * ui.TECHTREE_LANE_H
    def lane_rows(self, viewport_w, viewport_h):
        """各通道行矩形（自底栏向上排列）：[(x, y, w, h, lane_dict), ...]。"""
        lanes = self._lanes()
        if not lanes:
            return []
        h = ui.TECHTREE_LANE_H
        n = min(len(lanes), ui.TECHTREE_LANE_MAX_ROWS)
        rows = []
        for i in range(n):
            y = viewport_h - ui.TECHTREE_FOOTER_H - (i + 1) * h
            rows.append((0, y, viewport_w, h, lanes[i], i))
        return rows
    def lane_buttons(self, viewport_w, viewport_h):
        """通道行内交互按钮：[(rect, action), ...]。
        action = ("lane", i) 切换目标塔 | ("cancel_current", i)
               | ("cancel_queued", i, queue_index)。
        取消按钮排在行点击之前（按钮优先命中），行点击矩形最后。
        """
        out = []
        for x, y, w, h, lane, i in self.lane_rows(viewport_w, viewport_h):
            # 取消按钮矩形须与 _render_lanes 绘制矩形完全一致（否则 1px 错位
            # 导致边缘点击失灵）：bx=w-15, rect=(y+4, 12, h-8)（history#BUG-137）。
            bx = w - 15
            # 队列项取消按钮（从右往左排）
            qlen = len(lane.get("queue") or ())
            for qi in range(min(qlen, 2)):
                out.append(((bx, y + 4, 12, h - 8), ("cancel_queued", i, qi)))
                bx -= 22
            # 当前项取消按钮
            if lane.get("current"):
                out.append(((bx, y + 4, 12, h - 8), ("cancel_current", i)))
            # 整行点击 = 切换目标塔
            out.append(((x, y, w, h), ("lane", i)))
        return out
    def _target_tower(self):
        """返回研究按钮的目标塔（None=自动选最优）。"""
        lanes = self._lanes()
        if not lanes:
            return None
        if self.target_lane_index is not None and 0 <= self.target_lane_index < len(lanes):
            return lanes[self.target_lane_index]["tower"]
        return None
