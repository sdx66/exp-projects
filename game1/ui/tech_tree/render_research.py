"""ui/tech_tree/render_research.py - 研究按钮/研究队列渲染（7.4.6 拆包）。
"""


import ui_config as ui
import tech_tree as tt
from rl_utils import (
    color, draw_rect, draw_rect_lines, draw_text, measure_text, rect,
)

class RenderResearchMixin:
    """RenderResearchMixin（mixin，方法自 ui/tech_tree.py 原样搬入）。"""

    def _render_research_button(self, tree, font, viewport_w, viewport_h,
                                game_money, unlocked_tech, lanes):
        """渲染研究按钮（多状态）。

        - 该节点在研 → 进度条 + "研究中 x/y s"（不可点）
        - 该节点已排队 → "取消排队"（点击退款取消）
        - 否则 → "研究 ($cost)"；enabled/灰字原因由 _research_admission
          （与 game._research_tech 同源、与点击闸门共用）判定：前置未解锁
          且未在目标通道排队 / 无研究塔 / 资金不足 / 站点条件不足 / 队列满
          均显示对应原因并禁用。
        """
        bx, by, bw, bh = self.research_button_rect(viewport_w, viewport_h)

        node_id = self.selected_id
        if not node_id:
            return

        node = tree.nodes.get(node_id, {})
        cost = node.get("cost", 0)
        queued_ids = {q for l in lanes for q in (l.get("queue") or ())}

        # 在研本节点 → 进度展示
        if self._render_research_progress(tree, node_id, lanes, bx, by, bw, bh):
            return

        # 已排队 → 取消排队按钮（可点）
        if node_id in queued_ids:
            btn_text = "取消排队"
            enabled = True
            reason = ""
        else:
            # history#TT1 重做：按钮可点性与点击闸门共用同一入队判定 _research_admission
            # （与 game._research_tech 同源，内含 history#D9 队列前瞻、站点条件与
            # history#BUG-117 队列容量）。旧实现先用 can_research（对前置只认已解锁）
            # 定 enabled，再在 `if ok and self.view:` 之下补前瞻——前置未解锁
            # 即短路、前瞻块成死代码，"前置已排队"场景按钮恒灰字，点击闸门
            # 却放行扣款，显示与执行漂移。
            ok, reason = self._research_admission(
                node_id, game_money, unlocked_tech, lanes)
            btn_text = "研究" + (f" ({cost})" if ok else "")
            enabled = ok

        self._draw_research_button_body(bx, by, bw, bh, btn_text, enabled,
                                        reason, cost)
    def _render_research_progress(self, tree, node_id, lanes, bx, by, bw, bh):
        """绘制在研本节点的进度展示，命中则返回 True。"""
        busy_lane = next((l for l in lanes if l.get("current") == node_id), None)
        if busy_lane is not None and busy_lane.get("total", 0) > 0:
            done, total, frac = tree.research_progress(
                node_id, busy_lane.get("timer", 0.0), busy_lane.get("total", 0.0))
            draw_rect(bx, by - 10, bw, 6, color(*ui.TECHTREE_LANE_PROGRESS_BG))
            draw_rect(bx, by - 10, max(1, int(bw * frac)), 6,
                      color(*ui.TECHTREE_LANE_PROGRESS_FG))
            draw_rect(bx, by, bw, bh, color(*ui.TECHTREE_BTN_DISABLED))
            draw_rect_lines(rect(bx, by, bw, bh), 1, color(80, 80, 90))
            btn_text = f"研究中 {done:.0f}/{total:.0f}s"
            self._research_btn_state = (False, btn_text, "")
            self._draw_btn_text(btn_text, bx, by, bw, bh, ok=False)
            return True
        return False
    def _draw_research_button_body(self, bx, by, bw, bh, btn_text, enabled,
                                   reason, cost):
        """绘制按钮主体（背景/边框/文案/准入快照）。"""
        if self._hover_btn and enabled:
            bg = color(*ui.TECHTREE_BTN_HOVER)
        elif enabled:
            bg = color(*ui.TECHTREE_BTN_BG)
        else:
            bg = color(*ui.TECHTREE_BTN_DISABLED)

        draw_rect(bx, by, bw, bh, bg)
        draw_rect_lines(rect(bx, by, bw, bh), 1,
                        color(80, 120, 80) if enabled else color(80, 80, 90))

        if enabled:
            btn_text = f"研究 ({cost})" if btn_text == "研究" else btn_text
        elif reason:
            btn_text = reason
        # 本次渲染的准入快照（enabled, 文案, 原因）——测试/调试观测点，
        # 不钩 draw 调用也能读到按钮真实状态。
        self._research_btn_state = (enabled, btn_text, reason)
        self._draw_btn_text(btn_text, bx, by, bw, bh, ok=enabled)
    def _draw_btn_text(self, btn_text, bx, by, bw, bh, ok=True):
        """按钮文字（超长截断 + 居中绘制，含配色）。"""
        while btn_text and measure_text(btn_text + "…", ui.TECHTREE_BUTTON_SIZE) > bw - 6:
            btn_text = btn_text[:-1]
        if not btn_text:
            btn_text = "…"
        draw_text(btn_text,
                  bx + (bw - measure_text(btn_text, ui.TECHTREE_BUTTON_SIZE)) / 2,
                  by + (bh - ui.TECHTREE_BUTTON_SIZE) / 2,
                  ui.TECHTREE_BUTTON_SIZE,
                  color(*ui.TECHTREE_BTN_TEXT) if ok else color(200, 160, 160))
    def _render_lanes(self, font, viewport_w, viewport_h, lanes):
        """渲染研究通道条（每座研究塔一行：在研/暂停/空闲 + 队列 + 取消按钮）。

        取消按钮坐标须与 lane_buttons() 完全一致（队列 × 自右往左，当前项 × 在其左）。
        """
        rows = self.lane_rows(viewport_w, viewport_h)
        if not rows:
            return
        tree = tt.tech_tree()
        fs = ui.TECHTREE_FOOTER_SIZE
        for x, y, w, h, lane, i in rows:
            self._render_lane_row(tree, x, y, w, h, lane, i, fs)
    def _render_lane_row(self, tree, x, y, w, h, lane, i, fs):
        """绘制一条研究通道行（背景/标题/状态/队列/取消按钮）。"""
        tx, cur, q = self._render_lane_header(x, y, w, h, lane, i, fs)
        tx = self._render_lane_status(tree, tx, y, h, fs, cur, lane)
        self._render_lane_queue(tree, tx, y, w, fs, q)
        self._render_lane_cancel(w, y, h, fs, q, cur)
    def _render_lane_header(self, x, y, w, h, lane, i, fs):
        """绘制通道行背景与标题，返回 (tx, cur, q)。"""
        tower = lane.get("tower")
        hand = lane.get("hand", False)
        lv = getattr(tower, "level", 1)
        attr = getattr(tower, "research_attribute", lambda: 0)() if tower is not None else 0
        sel = self.target_lane_index == i
        draw_rect(int(x), int(y), int(w), int(h),
                  color(*ui.TECHTREE_LANE_BG_SEL) if sel else color(*ui.TECHTREE_LANE_BG))
        if sel:
            draw_rect_lines(rect(x, y, w, h), 1, color(*ui.TECHTREE_LANE_BORDER))

        tx = x + 6
        if hand:
            # 基地手研通道（station=false 科技，无需研究塔）
            head = f"T{i + 1} 手研"
        else:
            head = f"T{i + 1} Lv{lv}(学识{attr})"
        if sel:
            head = "▶" + head
        draw_text(head, int(tx), int(y + 5), fs, color(*ui.TECHTREE_LANE_TEXT))
        tx += measure_text(head, fs) + 12

        cur = lane.get("current")
        q = lane.get("queue") or ()
        return tx, cur, q
    def _render_lane_status(self, tree, tx, y, h, fs, cur, lane):
        """绘制通道行在研/暂停/空闲状态，返回更新后的 tx。"""
        if cur:
            name = tree.node_name(cur)
            total = float(lane.get("total", 0) or 0)
            timer = float(lane.get("timer", 0) or 0)
            frac = max(0.0, min(1.0, 1.0 - timer / total)) if total > 0 else 0.0
            draw_text(f"⇄ {name}", int(tx), int(y + 5), fs, color(255, 220, 150))
            tx += measure_text(f"⇄ {name}", fs) + 8
            pb_w = 110
            draw_rect(int(tx), int(y + h / 2 - 2), pb_w, 5,
                      color(*ui.TECHTREE_LANE_PROGRESS_BG))
            if frac > 0:
                draw_rect(int(tx), int(y + h / 2 - 2), max(1, int(pb_w * frac)), 5,
                          color(*ui.TECHTREE_LANE_PROGRESS_FG))
            tx += pb_w + 8
            draw_text(f"{max(0.0, timer):.0f}s", int(tx), int(y + 5), fs,
                      color(160, 200, 235))
        elif lane.get("blocked"):
            # history#R13：⛔ 不在码点表/字体（GetGlyphIndex 回退），改用表内 ×。
            draw_text(f"× {lane['blocked']}", int(tx), int(y + 5), fs,
                      color(*ui.TECHTREE_LANE_BLOCKED))
        else:
            draw_text("空闲", int(tx), int(y + 5), fs, color(120, 150, 130))
        return tx
    def _render_lane_queue(self, tree, tx, y, w, fs, q):
        """绘制通道行队列文本（右对齐，让开取消按钮区）。

        窄视口下右对齐位置会被钳到 tx+10，与当前项名/进度条重叠——这里按
        可用宽度给队列名截断（剥字符 + 省略号），宽视口不触发、原样显示
        （history#UTT-2）。
        """
        if q:
            names = "、".join(tree.node_name(qq) for qq in q[:3])
            if len(q) > 3:
                names += "…"
            qtext = f"队列{len(q)}: {names}"
            cancel_area = 14 + min(len(q), 2) * 22 + 10
            qx = w - cancel_area - measure_text(qtext, fs)
            # 可用宽度：状态/进度条右缘(tx) 到 队列文本右缘(w-cancel_area)
            avail = (w - cancel_area) - (tx + 10)
            # 逐字符剥离名字直到放下（保留"队列N: "前缀与至少一个省略号）
            while avail > 0 and measure_text(qtext, fs) > avail and len(names) > 1:
                names = names[:-1]
                qtext = f"队列{len(q)}: {names}"
            qx = max(tx + 10, qx)
            draw_text(qtext, int(qx), int(y + 5), fs, color(*ui.TECHTREE_LANE_QLEN))
    def _render_lane_cancel(self, w, y, h, fs, q, cur):
        """绘制通道行取消按钮。"""
        # 取消按钮（与 lane_buttons 命中矩形完全一致，避免 1px 错位（history#BUG-137）：
        # 队列 × 自右往左，当前项 × 在其左）
        bx = w - 15
        for qi in range(min(len(q), 2)):
            draw_rect(bx, int(y + 4), 12, h - 8, color(110, 70, 70))
            draw_text("×", bx + 2, int(y + 6), fs, color(235, 190, 190))
            bx -= 22
        if cur:
            draw_rect(bx, int(y + 4), 12, h - 8, color(*ui.TECHTREE_LANE_CANCEL))
            draw_text("×", bx + 2, int(y + 6), fs, color(255, 210, 210))
    def _render_footer(self, font, viewport_w, viewport_h):
        """渲染底部提示。"""
        fh = ui.TECHTREE_FOOTER_H
        footer_y = viewport_h - fh
        draw_rect(0, footer_y, viewport_w, fh, color(30, 35, 50, 200))

        hint = "拖动:平移 | 滚轮:缩放 | F:适配 | 1:成果 2:技术 | Tab:换时代 | Esc/T:关闭"
        draw_text(hint,
                     viewport_w / 2 - measure_text(hint, ui.TECHTREE_FOOTER_SIZE) / 2,
                     footer_y + 8,
                     ui.TECHTREE_FOOTER_SIZE, color(150, 155, 175))
