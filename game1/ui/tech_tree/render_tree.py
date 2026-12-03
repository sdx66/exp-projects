"""ui/tech_tree/render_tree.py - 内容树/页签/节点/边渲染（7.4.6 拆包）。
"""


import raylib as rl
import gamedata
import ui_config as ui
import tech_tree as tt
from rl_utils import (
    color, draw_line, draw_rect, draw_rect_lines, draw_text, measure_text, rect,
)

class RenderTreeMixin:
    """RenderTreeMixin（mixin，方法自 ui/tech_tree.py 原样搬入）。"""

    def _render_header(self, font, viewport_w):
        """绘制头部（时代/页面标签、关闭按钮、分隔线）。"""
        # 绘制时代标签
        self._render_era_tabs(font, viewport_w)

        # 绘制页面标签
        self._render_page_tabs(font, viewport_w)

        # 绘制关闭按钮
        self._render_close_button(font, viewport_w)

        # 绘制分隔线
        draw_rect(0, ui.TECHTREE_HEADER_H - 1, viewport_w, 1, color(60, 65, 80))
    def _render_content(self, tree, positions, edges, font, viewport_w,
                        viewport_h, game_money, unlocked_tech, lanes):
        """绘制树内容（裁剪到内容区 + 边 + 节点）。"""
        # 绘制树内容（边+节点），裁剪到内容区，避免 pan 上移后树内容绘制在
        # 头部页签之上、遮挡页签；clamp_pan 为查看大树底部允许内容越过
        # CONTENT_TOP，故此处必须裁剪到 [CONTENT_TOP, viewport_h - CONTENT_BOTTOM
        # - 通道条高度]。
        clip_bottom = ui.TECHTREE_CONTENT_BOTTOM + self.lanes_h()
        rl.BeginScissorMode(
            0, ui.TECHTREE_CONTENT_TOP, viewport_w,
            max(1, viewport_h - ui.TECHTREE_CONTENT_TOP - clip_bottom))
        # 绘制边
        self._render_edges(positions, edges, viewport_w, viewport_h)

        # 绘制节点
        self._render_nodes(tree, positions, edges, font, viewport_w, viewport_h,
                           game_money, unlocked_tech, lanes)
        rl.EndScissorMode()
    def _render_era_tabs(self, font, viewport_w):
        """渲染时代标签。"""
        rects = self.era_tab_rects(viewport_w)
        for i, (r, era) in enumerate(zip(rects, gamedata.TECH_ERAS)):
            x, y, w, h = r
            is_active = (i == self.era_idx)
            is_hover = tt.is_in_rect(rl.GetMouseX(), rl.GetMouseY(), r)

            bg = color(60, 65, 80) if is_active else color(45, 50, 65)
            if is_hover and not is_active:
                bg = color(70, 75, 90)
            draw_rect(x, y, w, h, bg)
            if is_active:
                draw_rect_lines(rect(x, y, w, h), 1, color(100, 150, 200))

            text = era["name_cn"]
            text_color = color(220, 220, 240) if is_active else color(150, 155, 175)
            tx = x + (w - measure_text(text, ui.TECHTREE_CAT_LABEL_SIZE)) / 2
            ty = y + (h - ui.TECHTREE_CAT_LABEL_SIZE) / 2
            draw_text(text, tx, ty, ui.TECHTREE_CAT_LABEL_SIZE, text_color)
    def _render_page_tabs(self, font, viewport_w):
        """渲染页面标签。"""
        rects = self.page_tab_rects(viewport_w)
        labels = {tt.PAGE_ACHIEVEMENTS: "成果", tt.PAGE_BREAKTHROUGHS: "技术"}
        for page_id, r in rects.items():
            x, y, w, h = r
            is_active = (page_id == self.page)
            is_hover = tt.is_in_rect(rl.GetMouseX(), rl.GetMouseY(), r)

            bg = color(60, 65, 80) if is_active else color(45, 50, 65)
            if is_hover and not is_active:
                bg = color(70, 75, 90)
            draw_rect(x, y, w, h, bg)
            if is_active:
                draw_rect_lines(rect(x, y, w, h), 1, color(100, 150, 200))

            text = labels[page_id]
            text_color = color(220, 220, 240) if is_active else color(150, 155, 175)
            tx = x + (w - measure_text(text, ui.TECHTREE_BUTTON_SIZE)) / 2
            ty = y + (h - ui.TECHTREE_BUTTON_SIZE) / 2
            draw_text(text, tx, ty, ui.TECHTREE_BUTTON_SIZE, text_color)
    def _render_close_button(self, font, viewport_w):
        """渲染左上角关闭按钮（main 已 SetExitKey(0)：Esc 由面板输入关闭，T/点击同效）。"""
        x, y, w, h = self.close_button_rect(viewport_w)
        is_hover = tt.is_in_rect(rl.GetMouseX(), rl.GetMouseY(), (x, y, w, h))

        bg = color(95, 62, 68) if is_hover else color(52, 46, 62)
        draw_rect(x, y, w, h, bg)
        draw_rect_lines(rect(x, y, w, h), 1, color(150, 100, 105))

        text = "× 关闭 [T]"
        tw = measure_text(text, ui.TECHTREE_BUTTON_SIZE)
        draw_text(text, x + (w - tw) / 2, y + (h - ui.TECHTREE_BUTTON_SIZE) / 2,
                  ui.TECHTREE_BUTTON_SIZE, color(240, 215, 215))
    def _render_edges(self, positions, edges, viewport_w, viewport_h):
        """渲染连接边。

        tree = 同轨 ├/└ 父子(实线);cross = ⊕ 跨轨硬依赖;
        soft = 概念级软依赖(淡线);ach = 成果间依赖。
        每条边带跨层级数 span，跨层越多透明度越低（不会淡到看不见）。
        """
        if not edges:
            return
        bases = {
            "tree":  color(*ui.TECHTREE_NODE_EDGES_COLOR),
            "cross": color(120, 110, 150, 255),   # ⊕ 跨轨硬依赖
            "soft":  color(120, 120, 140, 150),   # 概念级软依赖(半透明)
            "ach":   color(100, 140, 180, 255),   # 成果间依赖
        }
        # 逐帧常量：graph_to_screen 仅依赖 view 的 zoom/pan（一次渲染内不变），
        # 内联成同序的 乘加；edge 颜色只依赖 (kind, span)（_current_alpha 本次
        # 渲染内不变），按 (kind, span) 缓存，与逐条重算逐位一致。
        zoom = self.viewport.zoom
        pan_x = self.viewport.pan_x
        pan_y = self.viewport.pan_y
        edge_fade = tt.edge_fade
        color_cache = {}
        cget = color_cache.get
        for edge in edges:
            x1, y1, x2, y2 = edge[:4]
            kind = edge[4] if len(edge) > 4 else "tree"
            span = edge[5] if len(edge) > 5 else 1
            ck = (kind, span)
            c = cget(ck)
            if c is None:
                r, g, b, a = bases.get(kind, bases["tree"])
                c = color(r, g, b, int(a * edge_fade(span)))
                color_cache[ck] = c
            sx1 = x1 * zoom + pan_x
            sy1 = y1 * zoom + pan_y
            sx2 = x2 * zoom + pan_x
            sy2 = y2 * zoom + pan_y
            draw_line(sx1, sy1, sx2, sy2, c)
    def _render_nodes(self, tree, positions, edges, font, viewport_w, viewport_h,
                      game_money, unlocked_tech, lanes):
        """渲染节点。lanes 为研究通道列表（含在研/排队集合推导）。"""
        visible = tt.visible_nodes(positions, self.viewport, viewport_w, viewport_h)
        zoom = self.viewport.zoom
        show_desc = zoom >= tt.LOD_THRESHOLD
        label_size = max(9, min(16, round(13 * zoom)))
        inset = 8 * zoom
        info_size = max(8, min(14, round(11 * zoom)))
        active_ids = {l["current"] for l in lanes if l.get("current")}
        queued_ids = {q for l in lanes for q in (l.get("queue") or ())}

        for node_id, x, y, w, h in visible:
            sx, sy = tt.graph_to_screen(self.viewport, x, y)
            sw = w * zoom
            sh = h * zoom

            # 确定节点类型和状态
            if self.page == tt.PAGE_BREAKTHROUGHS:
                node = tree.nodes.get(node_id, {})
                state = tree.node_state(node_id, unlocked_tech or set(),
                                        active_ids, queued_ids)
            else:
                ach = tree.achievements.get(node_id, {})
                state = tree.achievement_state(node_id, unlocked_tech or set())

            # 节点颜色
            bg = self._node_color(state, is_ach=(self.page == tt.PAGE_ACHIEVEMENTS))

            # 绘制背景
            draw_rect(int(sx), int(sy), int(sw), int(sh), bg)

            # 绘制边框
            border_color = self._node_border_color(state, node_id)
            draw_rect_lines(rect(sx, sy, sw, sh), 1, border_color)

            # 绘制文本
            if self.page == tt.PAGE_BREAKTHROUGHS:
                self._render_tech_node_content(
                    tree, node_id, sx, sy, sw, sh, zoom, show_desc,
                    label_size, inset, info_size, state)
            else:
                self._render_ach_node_content(
                    tree, node_id, sx, sy, sw, sh, label_size, inset,
                    info_size, state, unlocked_tech, show_desc)
    def _render_tech_node_content(self, tree, node_id, sx, sy, sw, sh, zoom,
                                  show_desc, label_size, inset, info_size, state):
        """绘制技术节点文本与角标（站/队/材）。"""
        node = tree.nodes.get(node_id, {})
        name = node.get("name_cn", node_id)
        cost = node.get("cost", 0)
        display_text = name if show_desc else name[:12]
        if len(display_text) > 14:
            display_text = display_text[:13] + "…"

        text_color = self._node_text_color(state)
        draw_text(display_text,
                     sx + inset, sy + (sh - label_size) / 2,
                     label_size, text_color)

        if show_desc and zoom >= 1.0:
            cost_text = f"${cost}"
            draw_text(cost_text,
                         sx + sw - measure_text(cost_text, info_size) - 4,
                         sy + (sh - info_size) / 2,
                         info_size, color(255, 215, 0))

        # 站点标记：station=true 需研究塔；station=false 手研即可（右下角小角标）
        if sw >= 26 and sh >= 16:
            bs = max(10, min(16, int(12 * zoom)))
            bx = int(sx + sw - bs - 2)
            byy = int(sy + sh - bs - 2)
            if tree.node_station(node_id):
                draw_rect(bx, byy, bs, bs, color(90, 80, 140, 220))
                draw_text("塔", bx + 1, byy + 1,
                          max(8, min(12, int(9 * zoom))), color(220, 210, 255))
            else:
                draw_rect(bx, byy, bs, bs, color(60, 130, 70, 220))
                draw_text("手", bx + 1, byy + 1,
                          max(8, min(12, int(9 * zoom))), color(210, 255, 220))
        # 排队标记：已在某塔队列等待（左下角小角标）
        if state == tt.STATE_QUEUED and sw >= 26 and sh >= 16:
            bs = max(10, min(16, int(12 * zoom)))
            draw_rect(int(sx + 2), int(sy + sh - bs - 2), bs, bs,
                      color(140, 110, 40, 230))
            draw_text("队", int(sx + 3), int(sy + sh - bs - 1),
                      max(8, min(12, int(9 * zoom))), color(255, 230, 160))
        # 材料标记：研发需要材料（左上角小角标，如 引火法需薪柴）
        _mat = tree.node_requirements(node_id)[2]
        if _mat and sw >= 26 and sh >= 16:
            bs = max(10, min(16, int(12 * zoom)))
            draw_rect(int(sx + 2), int(sy + 2), bs, bs,
                      color(120, 90, 30, 220))
            draw_text("材", int(sx + 3), int(sy + 3),
                      max(8, min(12, int(9 * zoom))), color(255, 235, 180))
    def _render_ach_node_content(self, tree, node_id, sx, sy, sw, sh,
                                 label_size, inset, info_size, state,
                                 unlocked_tech, show_desc):
        """绘制成就节点文本与进度。"""
        ach = tree.achievements.get(node_id, {})
        name = ach.get("name_cn", node_id)
        display_text = name if show_desc else name[:12]
        if len(display_text) > 14:
            display_text = display_text[:13] + "…"

        text_color = self._node_text_color(state)
        draw_text(display_text,
                     sx + inset, sy + (sh - label_size) / 2,
                     label_size, text_color)

        if state != tt.ACH_LOCKED:
            done, total, frac = tree.achievement_progress(node_id, unlocked_tech or set())
            prog_text = f"{done}/{total}"
            draw_text(prog_text,
                         sx + sw - measure_text(prog_text, info_size) - 4,
                         sy + (sh - info_size) / 2,
                         info_size, color(200, 200, 200))
    def _node_color(self, state, is_ach=False):
        """节点背景色。

        is_ach 为成就页时用成就配色；否则用科技配色。
        注意 STATE_* 与 ACH_* 共用同一字符串（unlocked/locked），
        必须按页面分流，否则成就页解锁/锁定节点永远命中科技配色分支。
        """
        if is_ach:
            if state == tt.ACH_UNLOCKED:
                return color(*ui.TECHTREE_ACH_UNLOCKED)
            elif state == tt.ACH_PARTIAL:
                return color(*ui.TECHTREE_ACH_PARTIAL)
            else:
                return color(*ui.TECHTREE_ACH_LOCKED)
        if state == tt.STATE_UNLOCKED:
            return color(*ui.TECHTREE_NODE_UNLOCKED)
        elif state == tt.STATE_RESEARCHING:
            return color(*ui.TECHTREE_NODE_RESEARCHING)
        elif state == tt.STATE_QUEUED:
            return color(110, 95, 40)
        elif state == tt.STATE_AVAILABLE:
            return color(*ui.TECHTREE_NODE_AVAILABLE)
        else:
            return color(*ui.TECHTREE_NODE_LOCKED)
    def _node_border_color(self, state, node_id):
        """节点边框色。"""
        if node_id == self.selected_id:
            return color(*ui.TECHTREE_NODE_SELECTED_BORDER)
        elif state in (tt.STATE_UNLOCKED, tt.ACH_UNLOCKED):
            return color(80, 160, 100)
        elif state == tt.STATE_RESEARCHING:
            return color(200, 150, 50)
        elif state == tt.STATE_QUEUED:
            return color(190, 160, 60)
        elif state in (tt.STATE_AVAILABLE, tt.ACH_PARTIAL):
            return color(100, 130, 160)
        else:
            return color(70, 75, 90)
    def _node_text_color(self, state):
        """节点文本色。"""
        if state in (tt.STATE_UNLOCKED, tt.ACH_UNLOCKED):
            return color(220, 255, 220)
        elif state == tt.STATE_RESEARCHING:
            return color(255, 220, 150)
        elif state == tt.STATE_QUEUED:
            return color(240, 215, 130)
        elif state in (tt.STATE_AVAILABLE, tt.ACH_PARTIAL):
            return color(220, 220, 240)
        else:
            return color(120, 120, 140)
