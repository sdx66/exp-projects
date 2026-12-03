"""ui/tech_tree/panel.py - 面板状态/生命周期/布局/渲染编排（7.4.6 拆包）。
TechTreePanel = 各 mixin 组合（方法原样搬入，逻辑不变）。
"""


import gamedata
import ui_config as ui
import tech_tree as tt
from rl_utils import (
    draw_rect,
)

from .lanes import LanesMixin
from .admission import AdmissionMixin
from .input import InputMixin
from .render_tree import RenderTreeMixin
from .render_info import RenderInfoMixin
from .render_research import RenderResearchMixin

class PanelBase:
    """面板基座：状态字段、生命周期、布局矩形、render 编排。"""

    def __init__(self, view=None):
        self.open = False
        self.view = view  # GameView 引用（只读投影，7.4.5）
        self.page = tt.PAGE_ACHIEVEMENTS  # 'ach' or 'tech'
        self.era_idx = 0
        self.viewport = tt.Viewport(0, 0, 1.0)
        self.selected_id = None
        self.info_visible = False
        self._dragging = False
        self._drag_start = (0, 0)
        self._drag_start_pan = (0, 0)
        self._drag_engaged = False
        self._hover_id = None
        self._hover_btn = False
        self._fit_done = False
        # 最近一次研究按钮渲染的准入快照 (enabled, 文案, 原因)（history#TT1 观测点）
        self._research_btn_state = None
        # 研究目标塔：None=自动(学识最高且满足条件)；否则为研究塔下标（点通道行切换）
        self.target_lane_index = None
    @property
    def era_id(self):
        return gamedata.TECH_ERAS[self.era_idx]["id"]
    def open_panel(self):
        """打开面板。"""
        self.open = True
        self._fit_done = False
        self._dragging = False
    def close_panel(self):
        """关闭面板。"""
        self.open = False
        self.selected_id = None
        self.info_visible = False
        self._dragging = False
    def reset_state(self):
        """回到全新面板状态（新游戏重开；保留 self.view 只读投影引用）。

        history#R8C-03：_restart 原先只复位 Game 的 UI 字段，面板内部
        页/时代/视图/选中/研究目标塔沿用上一局——重开后停在旧页与旧缩放，
        target_lane_index 还可能指向已不存在的塔（读取处有范围守卫，
        仅残留高亮，故为 C 级）。
        """
        self.open = False
        self.page = tt.PAGE_ACHIEVEMENTS
        self.era_idx = 0
        self.viewport = tt.Viewport(0, 0, 1.0)
        self.selected_id = None
        self.info_visible = False
        self._dragging = False
        self._drag_start = (0, 0)
        self._drag_start_pan = (0, 0)
        self._drag_engaged = False
        self._hover_id = None
        self._hover_btn = False
        self._fit_done = False
        self._research_btn_state = None
        self.target_lane_index = None
    def toggle(self):
        """切换面板。"""
        if self.open:
            self.close_panel()
        else:
            self.open_panel()
    def switch_page(self, page):
        """切换页面。"""
        self.page = page
        self.selected_id = None
        self.info_visible = False
        self._fit_done = False
        self._dragging = False
    def switch_era(self, direction):
        """切换时代（direction: -1 上一个，+1 下一个）。"""
        self.era_idx = (self.era_idx + direction) % len(gamedata.TECH_ERAS)
        self.selected_id = None
        self.info_visible = False
        self._fit_done = False
        self._dragging = False
    def get_layout(self, viewport_w, viewport_h):
        """获取当前布局。"""
        tree = tt.tech_tree()
        positions, edges = tt.compute_layout(tree, self.era_id, self.page, viewport_w, viewport_h)
        return tree, positions, edges
    def content_bbox(self, positions):
        """计算内容包围盒。"""
        if not positions:
            return tt.EMPTY_CONTENT_BBOX
        min_x = min(p[0] for p in positions.values())
        min_y = min(p[1] for p in positions.values())
        max_x = max(p[0] + p[2] for p in positions.values())
        max_y = max(p[1] + p[3] for p in positions.values())
        return (min_x, min_y, max_x - min_x, max_y - min_y)
    def fit_view(self, positions, viewport_w, viewport_h):
        """适配视口（扣除表头/底栏/研究通道条预留高度后居中）。"""
        bbox = self.content_bbox(positions)
        tt.fit_view(self.viewport, bbox, viewport_w, viewport_h,
                    inset_top=ui.TECHTREE_CONTENT_TOP,
                    inset_bottom=ui.TECHTREE_CONTENT_BOTTOM + self.lanes_h())
        self._fit_done = True
    def page_tab_rects(self, viewport_w):
        """页面标签矩形。"""
        tab_w = 100
        tab_h = 30
        y = 4
        x = viewport_w - tab_w * 2 - 20
        return {
            tt.PAGE_ACHIEVEMENTS: (x, y, tab_w, tab_h),
            tt.PAGE_BREAKTHROUGHS: (x + tab_w + 10, y, tab_w, tab_h),
        }
    def close_button_rect(self, viewport_w):
        """左上角关闭按钮矩形（Esc/T/点击均可关闭；main 已 SetExitKey(0)，Esc 不再退窗口）。"""
        return (12, 4, 108, 30)
    def era_tab_rects(self, viewport_w):
        """时代标签矩形。"""
        era_w = 60
        era_h = 24
        y = 38
        x = 12
        return [(x + i * (era_w + 6), y, era_w, era_h) for i in range(len(gamedata.TECH_ERAS))]
    def research_button_rect(self, viewport_w, viewport_h):
        """研究按钮矩形（让开底栏与研究通道条）。"""
        return tt.research_button_rect(self.viewport, viewport_w,
                                       viewport_h - self.lanes_h(),
                                       ui.TECHTREE_FOOTER_H)
    def info_panel_rect(self):
        """信息面板矩形（屏幕坐标）。

        渲染（_render_info_panel）与命中测试（process_input）共用同一矩形，
        保证不透明覆盖层的几何与命中同构（TT2）。
        """
        return (ui.TECHTREE_INFO_X, ui.TECHTREE_INFO_Y,
                ui.TECHTREE_INFO_W, ui.TECHTREE_INFO_H)
    def render(self, font, viewport_w, viewport_h, game_money=0,
               unlocked_tech=None, researching=None,
               research_timer=0, research_total=0, lanes=None):
        """渲染面板。

        lanes（可选）：[lane_dict, ...] 每座研究塔一条通道（多塔并行/队列）；
        None 时回退旧单槽参数（researching/timer/total）兼容测试与 profile。

        researching/research_timer/research_total 三形参只在 lanes is None 时经
        _resolve_lanes 生效（旧单槽回退，测试/profile 走此路径）。game 主路径
        （app/presentation.py）恒传非空 lanes + researching=None，此时 lanes
        优先、三形参对该调用方是惰性的——保留形参以不破坏该调用方签名
        （history#UTT-1），数据始终以 lanes 为准。
        """
        if not self.open:
            return

        lanes = self._resolve_lanes(lanes, researching, research_timer,
                                    research_total)

        tree, positions, edges = self.get_layout(viewport_w, viewport_h)
        bbox = self.content_bbox(positions)

        # 背景
        draw_rect(0, 0, viewport_w, viewport_h, ui.TECHTREE_PANEL_BG)

        # 绘制头部（时代/页面/关闭 + 分隔线）
        self._render_header(font, viewport_w)

        # 绘制树内容（裁剪 + 边 + 节点）
        self._render_content(tree, positions, edges, font, viewport_w, viewport_h,
                             game_money, unlocked_tech, lanes)

        # 绘制信息面板
        if self.info_visible and self.selected_id:
            self._render_info_panel(tree, font, viewport_w, viewport_h,
                                    game_money, unlocked_tech, lanes)

        # 绘制研究按钮
        if self.page == tt.PAGE_BREAKTHROUGHS and self.selected_id:
            self._render_research_button(tree, font, viewport_w, viewport_h,
                                         game_money, unlocked_tech, lanes)

        # 绘制研究通道条（研究塔队列/并行状态）
        if lanes:
            self._render_lanes(font, viewport_w, viewport_h, lanes)

        # 底部提示
        self._render_footer(font, viewport_w, viewport_h)
    def _resolve_lanes(self, lanes, researching, research_timer, research_total):
        """解析渲染用的研究通道列表（None → 旧单槽回退；game 优先）。"""
        if lanes is None:
            # 旧单槽回退：在研注入单通道
            if researching:
                return [{"tower": None, "current": researching,
                         "timer": research_timer, "total": research_total,
                         "queue": [], "blocked": None}]
            return []
        elif hasattr(self, "view") and self.view is not None:
            # 数据始终以 game 为准（读档后 Game 被整体替换，lanes 缓存会过期）
            return self._lanes()
        return lanes


class TechTreePanel(LanesMixin, AdmissionMixin, InputMixin,
                     RenderTreeMixin, RenderInfoMixin,
                     RenderResearchMixin, PanelBase):
    """科技树面板（7.4.6 拆包后组合；公开 API 不变）。"""
    pass
