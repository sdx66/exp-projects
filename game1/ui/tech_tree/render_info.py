"""ui/tech_tree/render_info.py - 信息面板渲染（7.4.6 拆包）。

history#R33-info-wrap：信息面板固定 320px 宽，原先每行 `draw_text` 不换行——
"需: …"（多前置全名）、"塔: 学识≥N、材料:…（完成时消耗）"、"产出: …" 等
最长实测超出面板右缘 251px，直接画到科技树图面上。修后统一走 `_info_line`：
按 token（ASCII 词整体 / 单个 CJK 字符）贪心折行，垂直方向到面板底即裁剪；
面板高 244→320 以容纳折行。行距保持原 18px（单行文本布局逐像素不变）。
"""


import re

import gamedata
import ui_config as ui
import tech_tree as tt
from items import MATERIAL_NAMES_CN, TOOL_TYPES, material_count_kg, format_mass
from rl_utils import (
    color, draw_rect, draw_rect_lines, draw_text, measure_text, rect,
)

# 折行 token：连续 ASCII 词（含括号/数字/符号）不可拆，CJK 逐字可拆
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.+/%()\[\]\-]+|.", re.S)


def _wrap_lines(text, max_w, size):
    """把单行文本折成每行不超过 max_w 的多行（token 级贪心）。"""
    if max_w <= 0 or not text:
        return [text or ""]
    lines = []
    cur = ""
    for tok in _TOKEN_RE.findall(text):
        cand = cur + tok
        if cur and measure_text(cand, size) > max_w:
            lines.append(cur)
            cur = tok
        else:
            cur = cand
        # 单个 token 本身超宽：硬切
        while cur and measure_text(cur, size) > max_w:
            cut = len(cur)
            while cut > 1 and measure_text(cur[:cut], size) > max_w:
                cut -= 1
            lines.append(cur[:cut])
            cur = cur[cut:]
    if cur:
        lines.append(cur)
    return lines or [""]


class RenderInfoMixin:
    """RenderInfoMixin（mixin，方法自 ui/tech_tree.py 原样搬入）。"""

    def _render_info_panel(self, tree, font, viewport_w, viewport_h,
                           game_money, unlocked_tech, lanes):
        """渲染信息面板。"""
        panel_w = ui.TECHTREE_INFO_W
        panel_h = ui.TECHTREE_INFO_H
        panel_x = ui.TECHTREE_INFO_X
        panel_y = ui.TECHTREE_INFO_Y

        # 背景
        draw_rect(panel_x, panel_y, panel_w, panel_h, ui.TECHTREE_INFO_BG)
        draw_rect_lines(rect(panel_x, panel_y, panel_w, panel_h), 1, color(*ui.TECHTREE_INFO_BORDER))

        node_id = self.selected_id
        if not node_id:
            return

        if self.page == tt.PAGE_BREAKTHROUGHS:
            self._render_info_tech(tree, panel_x, panel_y, node_id,
                                   unlocked_tech, lanes)
        else:
            self._render_info_ach(tree, panel_x, panel_y, node_id,
                                  unlocked_tech, lanes)

    def _info_line(self, text, panel_x, y, size, col):
        """折行绘制一段信息文本，按实际行高推进 y（面板底即裁剪）。

        返回下一行的 y；若整段放不下，返回的值已越底，后续区块同样被裁剪，
        不会画出面板。
        """
        bottom = ui.TECHTREE_INFO_Y + ui.TECHTREE_INFO_H - 6
        max_w = ui.TECHTREE_INFO_W - 20
        lines = _wrap_lines(text, max_w, size)
        drawn = 0
        for line in lines:
            if y + size > bottom:
                break
            draw_text(line, panel_x + 10, y, size, col)
            y += size + 3
            drawn += 1
        if drawn == 0:
            return bottom
        return y + 3

    def _render_info_tech(self, tree, panel_x, panel_y, node_id,
                          unlocked_tech, lanes):
        """渲染技术页信息（数据准备 + 各信息区按序绘制）。"""
        node = tree.nodes.get(node_id, {})
        name = node.get("name_cn", node_id)
        era_id = node.get("era", "")
        track = node.get("track", "")
        era_info = next((e for e in gamedata.TECH_ERAS if e["id"] == era_id), {})
        era_name = era_info.get("name_cn", era_id)
        cat_info = gamedata.TECH_CATEGORIES.get(era_id, {}).get(track, {})
        track_name = cat_info.get("name_cn", track)

        state = tree.node_state(node_id, unlocked_tech or set(),
                            {l["current"] for l in lanes if l.get("current")},
                            {q for l in lanes for q in (l.get("queue") or ())})
        cost = node.get("cost", 0)
        time = node.get("time", 0)
        requires = node.get("requires", [])
        outputs = node.get("outputs", [])
        tags = node.get("tags", [])
        group = node.get("group", "")
        ach_id = node.get("achievement", "")
        ach = tree.achievements.get(ach_id, {}) if ach_id else {}

        y = panel_y + 12
        # 名称
        y = self._draw_info_name(name, panel_x, y)
        # 时代·分类·组
        y = self._draw_info_head(
            f"{era_name}·{track_name}" + (f"·{group}" if group else ""),
            panel_x, y)
        # 标签（闭合 / 晚 / soft / 非火 / prototype…）
        y = self._draw_info_tags(tags, panel_x, y)
        # 状态
        y = self._draw_info_state(
            {"unlocked": "✓ 已解锁", "available": "◉ 可研究",
             "queued": "… 已排队", "researching": "⇄ 研究中",
             "locked": "× 未解锁"}.get(state, state), panel_x, y)
        # 在研进度 / 排队位次（定位到具体通道）
        y = self._draw_info_lane_status(tree, node_id, lanes, panel_x, y)
        # 费用/时间
        y = self._draw_info_cost(f"${cost}  {time:.1f}s", panel_x, y)
        # 站点条件（研究塔）：station=true 需研究塔学识/工具/材料；
        # station=false 无需研究塔，基地手研即可（有 mat_req 则需背包材料）
        y = self._draw_info_station(tree, node_id, panel_x, y)
        # 前置（中文名；有未解锁的前置则标红）
        y = self._draw_info_requires(tree, requires, unlocked_tech, panel_x, y)
        # 产出（→ 流向的下游节点）
        y = self._draw_info_outputs(tree, outputs, panel_x, y)
        # 所属成果
        self._draw_info_ach(ach, panel_x, y)

    def _render_info_ach(self, tree, panel_x, panel_y, node_id,
                         unlocked_tech, lanes):
        """渲染成果页信息（数据准备 + 各信息区按序绘制）。"""
        ach = tree.achievements.get(node_id, {})
        name = ach.get("name_cn", node_id)
        era_id = ach.get("era", "")
        track = ach.get("track", "")
        era_info = next((e for e in gamedata.TECH_ERAS if e["id"] == era_id), {})
        era_name = era_info.get("name_cn", era_id)
        cat_info = gamedata.TECH_CATEGORIES.get(era_id, {}).get(track, {})
        track_name = cat_info.get("name_cn", track)

        state = tree.achievement_state(node_id, unlocked_tech or set())
        done, total, frac = tree.achievement_progress(node_id, unlocked_tech or set())
        eta = tree.eta_seconds(node_id, unlocked_tech or set(),
                               lanes=lanes)

        y = panel_y + 12
        # 名称
        y = self._draw_info_name(name, panel_x, y)
        # 时代·分类
        y = self._draw_info_head(f"{era_name}·{track_name}", panel_x, y)
        # 进度
        y = self._draw_info_state(
            {"locked": "× 未开始", "partial": "◐ 进行中",
             "unlocked": "✓ 已完成"}.get(state, state), panel_x, y)
        # 突破点进度
        y = self._draw_info_progress(f"突破: {done}/{total} ({frac:.0%})", panel_x, y)
        # 预计时间
        self._draw_info_eta(eta, panel_x, y)

    def _draw_info_name(self, name, panel_x, y):
        """绘制信息面板名称行。"""
        return self._info_line(name, panel_x, y, ui.TECHTREE_INFO_SIZE,
                               color(220, 220, 240))

    def _draw_info_head(self, head, panel_x, y):
        """绘制信息面板时代·分类行。"""
        return self._info_line(head, panel_x, y, ui.TECHTREE_DESC_SIZE,
                               color(150, 155, 175))

    def _draw_info_tags(self, tags, panel_x, y):
        """绘制信息面板标签行（无标签则跳过）。"""
        if tags:
            return self._info_line("标签: " + " ".join(tags), panel_x, y,
                                   ui.TECHTREE_DESC_SIZE, color(195, 165, 225))
        return y

    def _draw_info_state(self, state_text, panel_x, y):
        """绘制信息面板状态行。"""
        return self._info_line(state_text, panel_x, y, ui.TECHTREE_DESC_SIZE,
                               color(200, 200, 220))

    def _draw_info_lane_status(self, tree, node_id, lanes, panel_x, y):
        """绘制信息面板在研进度/排队位次行（定位到具体通道）。"""
        for li, lane in enumerate(lanes):
            if lane.get("current") == node_id and lane.get("total", 0) > 0:
                done, total, frac = tree.research_progress(
                    node_id, lane.get("timer", 0.0), lane.get("total", 0.0))
                y = self._info_line(
                    f"T{li + 1} 进度 {frac:.0%}（{done:.0f}/{total:.0f}s）",
                    panel_x, y, ui.TECHTREE_DESC_SIZE, color(120, 200, 255))
            q = lane.get("queue") or ()
            if node_id in q:
                pos = q.index(node_id) + 1
                y = self._info_line(f"T{li + 1} 队列第 {pos} 位", panel_x, y,
                                    ui.TECHTREE_DESC_SIZE, color(240, 215, 130))
        return y

    def _draw_info_cost(self, cost_text, panel_x, y):
        """绘制信息面板费用/时间行。"""
        return self._info_line(cost_text, panel_x, y, ui.TECHTREE_DESC_SIZE,
                               color(255, 215, 0))

    def _draw_info_station(self, tree, node_id, panel_x, y):
        """绘制信息面板站点条件行（研究塔/手研）。"""
        if tree.node_station(node_id):
            attr_req, tool_req, mat_req = tree.node_requirements(node_id)
            req_bits = []
            if attr_req > 0:
                req_bits.append(f"学识≥{attr_req}")
            if tool_req:
                req_bits.append("工具:" + ",".join(
                    TOOL_TYPES.get(t, None).label_cn if t in TOOL_TYPES else t
                    for t in tool_req))
            if mat_req:
                req_bits.append("材料:" + ",".join(
                    f"{MATERIAL_NAMES_CN.get(m, m)} {format_mass(material_count_kg(m, n))}"
                    for m, n in mat_req.items()) + "（完成时消耗）")
            cond_text = "塔: " + ("、".join(req_bits) if req_bits else "研究塔")
            return self._info_line(cond_text, panel_x, y, ui.TECHTREE_DESC_SIZE,
                                   color(180, 170, 255))
        attr_req, tool_req, mat_req = tree.node_requirements(node_id)
        bits = []
        if mat_req:
            bits.append("材料:" + ",".join(
                f"{MATERIAL_NAMES_CN.get(m, m)} {format_mass(material_count_kg(m, n))}"
                for m, n in mat_req.items()) + "（完成时消耗）")
        if bits:
            return self._info_line("手研: 无需研究塔，需" + "、".join(bits),
                                   panel_x, y, ui.TECHTREE_DESC_SIZE,
                                   color(170, 220, 180))
        return self._info_line("手研: 无需研究塔", panel_x, y,
                               ui.TECHTREE_DESC_SIZE, color(170, 220, 180))

    def _draw_info_requires(self, tree, requires, unlocked_tech, panel_x, y):
        """绘制信息面板前置行（有未解锁的前置则标红）。"""
        if requires:
            req_text = "需: " + "、".join(tree.node_name(r) for r in requires[:3])
            if len(requires) > 3:
                req_text += "…"
            missing = any(r not in (unlocked_tech or set()) for r in requires)
            return self._info_line(
                req_text, panel_x, y, ui.TECHTREE_DESC_SIZE,
                color(255, 140, 140) if missing else color(150, 155, 175))
        return y

    def _draw_info_outputs(self, tree, outputs, panel_x, y):
        """绘制信息面板产出行（→ 流向的下游节点）。"""
        if outputs:
            out_text = "产出: " + "、".join(tree.node_name(o) for o in outputs[:3])
            if len(outputs) > 3:
                out_text += "…"
            return self._info_line(out_text, panel_x, y, ui.TECHTREE_DESC_SIZE,
                                   color(150, 200, 220))
        return y

    def _draw_info_ach(self, ach, panel_x, y):
        """绘制信息面板所属成果行。"""
        if ach:
            ach_text = f"成果: {ach.get('name_cn', '')}"
            return self._info_line(ach_text, panel_x, y, ui.TECHTREE_DESC_SIZE,
                                   color(180, 200, 180))
        return y

    def _draw_info_progress(self, prog_text, panel_x, y):
        """绘制信息面板突破点进度行。"""
        return self._info_line(prog_text, panel_x, y, ui.TECHTREE_DESC_SIZE,
                               color(200, 200, 200))

    def _draw_info_eta(self, eta, panel_x, y):
        """绘制信息面板预计时间行（eta≤0 跳过）。"""
        if eta > 0:
            return self._info_line(f"预计: {eta:.0f}s", panel_x, y,
                                   ui.TECHTREE_DESC_SIZE, color(255, 200, 100))
        return y
