"""ui/tech_tree/input.py - 面板输入（7.4.6 拆包）。
process_input + _handle_*。7.5.2a：取消研究写调用改命令 dispatch
（CancelResearch 携带 tower_id/tech_id，不传对象）。
"""


import raylib as rl
import ui_config as ui
import tech_tree as tt
from rl_utils import (
    rect,
)
from sim.commands import CancelResearch

class InputMixin:
    """InputMixin（mixin，方法自 ui/tech_tree.py 原样搬入）。"""

    def process_input(self, viewport_w, viewport_h):
        """处理输入。

        顺序：鼠标释放清理 → 滚轮缩放 → 页签/按钮命中 → 节点命中 →
        空白处按下开始拖动 → 拖动中按 IsMouseButtonDown 持续更新 → 末尾钳制平移。
        """
        if not self.open:
            return

        tree, positions, _ = self.get_layout(viewport_w, viewport_h)

        # 首次打开或切换页面/时代时适配视口
        if not self._fit_done:
            self.fit_view(positions, viewport_w, viewport_h)

        if self._handle_shortcut_keys(positions, viewport_w, viewport_h):
            return

        mouse_x, mouse_y = self._handle_mouse_and_zoom()

        if self._handle_tab_buttons(viewport_w, mouse_x, mouse_y):
            return
        if self._handle_close_button(viewport_w, mouse_x, mouse_y):
            return
        if self._handle_info_panel_click(mouse_x, mouse_y):
            return
        if self._handle_era_tabs(viewport_w, mouse_x, mouse_y):
            return
        if self._handle_lane_buttons(viewport_w, viewport_h, mouse_x, mouse_y):
            return
        if self._handle_research_button(viewport_w, viewport_h, mouse_x, mouse_y):
            return

        self._handle_node_and_drag(tree, positions, mouse_x, mouse_y, viewport_h)

        # 限制平移（扣除表头/底栏/研究通道条预留高度）
        bbox = self.content_bbox(positions)
        tt.clamp_pan(self.viewport, bbox, viewport_w, viewport_h,
                     inset_top=ui.TECHTREE_CONTENT_TOP,
                     inset_bottom=ui.TECHTREE_CONTENT_BOTTOM + self.lanes_h())
    def _handle_shortcut_keys(self, positions, viewport_w, viewport_h):
        """处理键盘快捷键（Esc/Tab/1/2/F），命中则返回 True。"""
        # Esc 关闭面板（main.py 已 SetExitKey(0)，Esc 不再顺带关窗）
        if rl.IsKeyPressed(rl.KEY_ESCAPE):
            self.close_panel()
            return True
        # Shift+Tab 上一个时代，Tab 下一个时代
        if rl.IsKeyPressed(rl.KEY_TAB):
            shift = rl.IsKeyDown(rl.KEY_LEFT_SHIFT) or rl.IsKeyDown(rl.KEY_RIGHT_SHIFT)
            if shift:
                self.switch_era(-1)
            else:
                self.switch_era(1)
            return True
        # 1/2 切换页面
        if rl.IsKeyPressed(rl.KEY_ONE):
            self.switch_page(tt.PAGE_ACHIEVEMENTS)
            return True
        if rl.IsKeyPressed(rl.KEY_TWO):
            self.switch_page(tt.PAGE_BREAKTHROUGHS)
            return True
        # F 重新适配
        if rl.IsKeyPressed(rl.KEY_F):
            self._fit_done = False
            self.fit_view(positions, viewport_w, viewport_h)
            return True
        return False
    def _handle_mouse_and_zoom(self):
        """读取鼠标状态并处理释放拖动/滚轮缩放，返回 (mouse_x, mouse_y)。"""
        mouse_x = rl.GetMouseX()
        mouse_y = rl.GetMouseY()
        wheel = rl.GetMouseWheelMoveV()
        # 释放按钮时立即停止拖动（必须在命中测试之前，否则会被早退路径跳过）
        if rl.IsMouseButtonReleased(rl.MOUSE_BUTTON_LEFT):
            self._dragging = False
        # 滚轮缩放（放在所有命中测试之前，悬停节点/标签上也可缩放）
        wheel_val = wheel.y if hasattr(wheel, 'y') else float(wheel)
        if wheel_val != 0:
            factor = 1.1 if wheel_val > 0 else 0.9
            tt.zoom_at(self.viewport, mouse_x, mouse_y, factor)
        return mouse_x, mouse_y
    def _handle_tab_buttons(self, viewport_w, mouse_x, mouse_y):
        """处理页面标签点击，命中则切换页面并返回 True。"""
        page_rect = self.page_tab_rects(viewport_w)
        for page_id, r in page_rect.items():
            if tt.is_in_rect(mouse_x, mouse_y, r):
                if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                    self.switch_page(page_id)
                    return True
        return False
    def _handle_close_button(self, viewport_w, mouse_x, mouse_y):
        """处理关闭按钮点击，命中则关闭面板并返回 True。"""
        close_rect = self.close_button_rect(viewport_w)
        if tt.is_in_rect(mouse_x, mouse_y, close_rect):
            if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                self.close_panel()
                return True
        return False
    def _handle_info_panel_click(self, mouse_x, mouse_y):
        """处理信息面板覆盖层点击拦截，落在面板内则消费并返回 True。"""
        # 信息面板命中拦截（history#TT2）：面板是不透明覆盖层、绘制在树内容与时代签
        # 之上（时代签 [38,62] 被面板顶缘 [52,...] 压住一段），故拦截须排在
        # 时代签/节点命中之前。落在面板内的点击一律消费：不穿透到 node_at 选
        # 中背后隐藏节点，也不误触时代签切时代；面板内无交互控件（关闭走
        # Esc/T 与关闭按钮），使渲染几何与命中测试同构。
        if self.info_visible and self.selected_id \
                and tt.is_in_rect(mouse_x, mouse_y, self.info_panel_rect()):
            return True
        return False
    def _handle_era_tabs(self, viewport_w, mouse_x, mouse_y):
        """处理时代标签点击，命中则切时代并返回 True。"""
        era_rects = self.era_tab_rects(viewport_w)
        for idx, r in enumerate(era_rects):
            if tt.is_in_rect(mouse_x, mouse_y, r):
                if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                    self.era_idx = idx
                    self.selected_id = None
                    self.info_visible = False
                    self._fit_done = False
                    return True
        return False
    def _handle_lane_buttons(self, viewport_w, viewport_h, mouse_x, mouse_y):
        """处理研究通道条点击（切目标塔/取消当前/取消队列），命中则返回 True。"""
        for rect, action in self.lane_buttons(viewport_w, viewport_h):
            if tt.is_in_rect(mouse_x, mouse_y, rect):
                if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                    if action[0] == "lane":
                        _, i = action
                        # 再次点击已选中行 → 回到自动
                        self.target_lane_index = None if self.target_lane_index == i else i
                        return True
                    if action[0] == "cancel_current":
                        _, i = action
                        lanes = self._lanes()
                        if self.view is not None and 0 <= i < len(lanes):
                            lane = lanes[i]
                            # 7.5.2a：命令携带稳定 tower_id（基地=0），不传对象
                            if lane.get("hand"):
                                self.view.dispatch(CancelResearch(tower_id=0))
                            else:
                                self.view.dispatch(CancelResearch(
                                    tower_id=lane.get("tower_id", 0)))
                        return True
                    if action[0] == "cancel_queued":
                        _, i, qi = action
                        lanes = self._lanes()
                        if self.view is not None and 0 <= i < len(lanes):
                            q = lanes[i].get("queue") or ()
                            if qi < len(q):
                                self.view.dispatch(CancelResearch(tech_id=q[qi]))
                        return True
        return False
    def _handle_research_button(self, viewport_w, viewport_h, mouse_x, mouse_y):
        """处理研究按钮悬停/点击（仅技术页），命中则返回 True。"""
        if self.page == tt.PAGE_BREAKTHROUGHS and self.selected_id:
            btn_rect = self.research_button_rect(viewport_w, viewport_h)
            self._hover_btn = tt.is_in_rect(mouse_x, mouse_y, btn_rect)
            if self._hover_btn and rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                self._on_research_click()
                return True
        else:
            self._hover_btn = False
        return False
    def _handle_node_and_drag(self, tree, positions, mouse_x, mouse_y, viewport_h):
        """处理节点命中与空白处拖动（含拖动中平移更新）。"""
        # 节点命中（node_at 按内容窗口裁剪，镜像绘制 scissor，避免点到被裁剪的不可见节点）
        node_id = tt.node_at(tree, positions, self.viewport, mouse_x, mouse_y, self.page,
                             viewport_h=viewport_h, lanes_h=self.lanes_h())
        self._hover_id = node_id

        if node_id:
            if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                self.selected_id = node_id
                self.info_visible = True
            # 悬停在节点上时不开始拖动，但仍允许上面的滚轮缩放和末尾的钳制
        else:
            # 空白区域：按下开始拖动
            if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                self._dragging = True
                self._drag_start = (mouse_x, mouse_y)
                self._drag_start_pan = (self.viewport.pan_x, self.viewport.pan_y)
                self._drag_engaged = False

        # 拖动中（鼠标持续按住）按位移差更新 pan。
        # 提到 if/else 之外：拖动一旦开始，光标划过节点/边也不能冻结平移（history#BUG-091）。
        if self._dragging and rl.IsMouseButtonDown(rl.MOUSE_BUTTON_LEFT):
            dx = mouse_x - self._drag_start[0]
            dy = mouse_y - self._drag_start[1]
            # 阈值是「启动拖动」的一次性门槛：越过后即视为已启动，
            # 已启动的拖动不再重复做死区判定（否则指针回到按下点会回弹，history#BUG-080）。
            if (not self._drag_engaged
                    and (abs(dx) >= tt.DRAG_THRESHOLD_PX
                         or abs(dy) >= tt.DRAG_THRESHOLD_PX)):
                self._drag_engaged = True
            new_pan = tt.drag_pan(
                self._drag_start_pan, self._drag_start, (mouse_x, mouse_y),
                engaged=self._drag_engaged)
            self.viewport.pan_x = new_pan[0]
            self.viewport.pan_y = new_pan[1]
