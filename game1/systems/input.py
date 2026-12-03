"""systems/input.py - 输入服务（G6，7.2.6e 去 GameService）。

把 game.py 的键鼠输入分发逻辑原样搬入；7.2.6e 起经 GameContext 装配
（构造注入 ctx），不再继承 GameService、不再经 __getattr__ 代理。
56 个依赖按计划拆三组：
- state：ctx.player（挖掘进度）/ ctx.entities（塔/敌人）/ ctx.ui（交互
  模式/面板开关/放置态/state 相位）等容器；
- actions：ctx.actions（toast / cycle_time_scale）；跨服务直调
  ctx.save_menu / ctx.panels / ctx.world_interaction / ctx.placement /
  ctx.research；
- ui（渲染侧对象）：ctx.renderer（UIRenderer）/ ctx.minimap；渲染/科技树
  面板/小地图 API 的 "game 表面"（hit_action / handle_click）经
  ctx.view（GameView 只读投影，7.4.5）；科技树面板经 ctx.tech_panel。
"""

import math
import time
import config
import gamedata
import raylib as rl
import settings
import ui_config
from game import GameState, CRAFT_ACTIONS  # CRAFT_ACTIONS：7.2.6e 修复 G6 提取漏导入
from blocks import get_placeable_blocks  # 7.2.6c 修复：G6 提取漏掉的导入（放置模式 NameError）
# 7.5.2b/7.5.2c/7.5.2d 世界/放置/交互/面板命令（唯一写入口经
# ctx.commands.dispatch；systems 层无层约束）
from app.commands import (AdvanceDig, CraftAction, DismantleAt, HarvestProp,
                          Pickup, PlaceBelt, PlaceBlock, PlacePowerBuilding,
                          PlaceTower, PlaceWeaponTower, PlaceWire,
                          ProcessingAction, RotateBelt, StorageAction,
                          UnmountWeapon, UpgradeTower)


class InputController:
    """input 服务（依赖 game 上下文注入）。"""

    def __init__(self, ctx):
        self.ctx = ctx

    def _handle_input(self, dt):
        """处理输入（按打开的面板/交互模式分派到 _handle_*_input 子例程）"""
        ui = self.ctx.ui
        ctx = self.ctx
        # 设置面板打开时（history#F10）：独占键盘，只处理面板输入
        if ui.settings_panel_open:
            ctx.save_menu._update_settings_panel()
            return

        # 科技树面板打开时，只处理面板输入（在 _update_tech_panel 中处理）
        if ui.state == GameState.TECH_PANEL:
            return

        if ui.spawner_panel_open:
            self._handle_spawner_panel_input()
            return

        if ui.craft_panel_open:
            self._handle_craft_panel_input()
            return

        if ui.weapon_panel_open:
            self._handle_weapon_panel_input()
            return

        if ui.storage_panel_open:
            self._handle_storage_panel_input()
            return

        if ui.processing_panel_open:
            self._handle_processing_panel_input()
            return

        # T 键打开科技树面板（面板打开时再按 T 关闭，见 _update_tech_panel）。
        # GP-3：开面板即清交互/放置态，与 panels._toggle_craft_panel 及
        # game._leave_tech_panel_to_playing（关闭路径）对称，防残留误落塔。
        if rl.IsKeyPressed(rl.KEY_T) and ui.state == GameState.PLAYING:
            ctx.tech_panel.open_panel()
            ui.state = GameState.TECH_PANEL
            ui.interaction_mode = "none"
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.selected_weapon = None

        self._handle_global_hotkeys()
        self._handle_playing_input(dt)

    def _handle_spawner_panel_input(self):
        """刷怪点波次面板（只读）：P/Esc 关闭，左右翻页。"""
        ui = self.ctx.ui
        if rl.IsKeyPressed(rl.KEY_P) or rl.IsKeyPressed(rl.KEY_ESCAPE):
            ui.spawner_panel_open = False
        elif rl.IsKeyPressed(rl.KEY_LEFT):
            ui.spawner_panel_page = max(0, ui.spawner_panel_page - 1)
        elif rl.IsKeyPressed(rl.KEY_RIGHT):
            ui.spawner_panel_page += 1  # 渲染时 clamp

    def _handle_craft_panel_input(self):
        """加工面板：B/Esc 关闭，点击行或 1-9,0 触发加工动作。"""
        ctx = self.ctx
        if rl.IsKeyPressed(rl.KEY_B) or rl.IsKeyPressed(rl.KEY_ESCAPE):
            ctx.ui.craft_panel_open = False
            return
        # 鼠标点击行（支持超过 10 个数字键的动作）
        if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
            hit = ctx.renderer.panels_inv.craft_hit_action(
                ctx.view, rl.GetMouseX(), rl.GetMouseY())
            if hit:
                ctx.commands.dispatch(CraftAction(*hit))
                return
        # 1-9,0: 依次对应 CRAFT_ACTIONS（加工→武器→工具）
        idx = None
        for _i in range(10):
            key = rl.KEY_ONE + _i if _i < 9 else rl.KEY_ZERO
            if rl.IsKeyPressed(key):
                idx = _i
                break
        if idx is not None and idx < len(CRAFT_ACTIONS):
            ctx.commands.dispatch(CraftAction(*CRAFT_ACTIONS[idx]))

    def _handle_weapon_panel_input(self):
        """武器库面板：H/Esc 关闭，点击选择武器。"""
        ctx = self.ctx
        # GP-2：面板只在游玩态有效；离开 PLAYING（存档菜单/结算屏等）→ 关窗并清
        # 选中武器。武器面板为 H 键全局面板、无来源塔绑定（不同于 storage/
        # processing 的 ui.storage_tower/processing_tower），故以"游戏相位失效"
        # 作关窗条件（对照 storage 的"来源塔不在场→关窗"守卫），避免非游玩态
        # 仍可点选武器放置。关窗走内联字段写（ctx.ui.*），不新增私有访问。
        if ctx.ui.state != GameState.PLAYING:
            ctx.ui.weapon_panel_open = False
            ctx.ui.selected_weapon = None
            return
        if rl.IsKeyPressed(rl.KEY_H) or rl.IsKeyPressed(rl.KEY_ESCAPE):
            ctx.ui.weapon_panel_open = False
            ctx.ui.selected_weapon = None
            return
        if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
            wname = ctx.renderer.panels_inv.weapon_hit_action(
                ctx.view, rl.GetMouseX(), rl.GetMouseY())
            if wname:
                ctx.ui.weapon_panel_open = False
                ctx.placement._select_weapon(wname)

    def _panel_wheel_scroll(self, ctx, attr, mx, my, panel_rect, limit_fn):
        """面板内滚轮翻页：按行累加并夹到布局给的 max_scroll。

        raylib 滚轮上滚为正值 → 行号减小。只在光标位于面板矩形内时生效，
        避免在面板外滚动误改偏移。limit_fn 惰性求值：没有滚动事件时不跑
        布局计算（面板每帧都开着的常态下零额外开销）。
        """
        wheel = rl.GetMouseWheelMove()
        if not wheel:
            return
        bx, by, bw, bh = panel_rect
        if not (bx <= mx <= bx + bw and by <= my <= by + bh):
            return
        cur = int(getattr(ctx.ui, attr, 0) or 0)
        setattr(ctx.ui, attr, max(0, min(cur - int(round(wheel)),
                                         int(limit_fn()))))

    def _handle_storage_panel_input(self):
        """仓储面板：Esc/J 关窗，左键取/存 1 份（材料=1 个参考件质量），右键整类。"""
        ctx = self.ctx
        # 仓储塔已不在场上（被拆/被毁）→ 关窗
        if ctx.ui.storage_tower is None or ctx.ui.storage_tower not in ctx.entities.towers:
            ctx.panels._close_storage_panel()
            return
        # 关窗键 V→J：原 V 已是相机 2D/3D 切换，按 V 关窗会误触相机翻转（history#R6-003）。
        # E 已让给相机偏航（history#R9-history#T1），关窗只保留 Esc/J。
        if (rl.IsKeyPressed(rl.KEY_ESCAPE)
                or rl.IsKeyPressed(rl.KEY_J)):
            ctx.panels._close_storage_panel()
            return
        hx, hy = rl.GetMouseX(), rl.GetMouseY()
        # 滚轮翻页（history#R35-panel-scroll）：双栏物品列表超出可见行时，
        # 后端条目原先永远不可达；这里只在面板内滚，按行夹取到布局给的上限。
        self._panel_wheel_scroll(
            ctx, "storage_panel_scroll", hx, hy,
            ctx.renderer.panels_inv.storage_panel_rect(ctx.view),
            lambda: ctx.renderer.panels_inv.storage_scroll_limit(ctx.view))
        hit = ctx.renderer.panels_inv.storage_hit_action(ctx.view, hx, hy)
        if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
            if hit:
                # 7.5.2d：面板打开时 ui.storage_tower 解析为 tower_id 入 payload
                ctx.commands.dispatch(StorageAction(
                    ctx.ui.storage_tower.entity_id, *hit, count=1))
            else:
                # 点在面板外：关窗
                bx, by, bw, bh = ctx.renderer.panels_inv.storage_panel_rect(ctx.view)
                if not (bx <= hx <= bx + bw and by <= hy <= by + bh):
                    ctx.panels._close_storage_panel()
            return
        if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_RIGHT) and hit:
            ctx.commands.dispatch(StorageAction(
                ctx.ui.storage_tower.entity_id, *hit, count="all"))

    def _handle_processing_panel_input(self):
        """加工面板：Esc/G 关窗，左键取/存 1 份（材料=1 个参考件质量），右键整类。"""
        ctx = self.ctx
        # 加工塔已不在场上（被拆/被毁）→ 关窗
        if ctx.ui.processing_tower is None or ctx.ui.processing_tower not in ctx.entities.towers:
            ctx.panels._close_processing_panel()
            return
        # 加工面板关窗：Esc/G（E 已让给相机偏航，history#R9-history#T1）。
        if (rl.IsKeyPressed(rl.KEY_ESCAPE)
                or rl.IsKeyPressed(rl.KEY_G)):
            ctx.panels._close_processing_panel()
            return
        hx, hy = rl.GetMouseX(), rl.GetMouseY()
        self._panel_wheel_scroll(
            ctx, "processing_panel_scroll", hx, hy,
            ctx.renderer.panels_inv.processing_panel_rect(ctx.view),
            lambda: ctx.renderer.panels_inv.processing_scroll_limit(ctx.view))
        hit = ctx.renderer.panels_inv.processing_hit_action(ctx.view, hx, hy)
        if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
            if hit:
                # 7.5.2d：面板打开时 ui.processing_tower 解析为 tower_id 入 payload
                ctx.commands.dispatch(ProcessingAction(
                    ctx.ui.processing_tower.entity_id, *hit, count=1))
            else:
                # 点在面板外：关窗
                bx, by, bw, bh = ctx.renderer.panels_inv.processing_panel_rect(ctx.view)
                if not (bx <= hx <= bx + bw and by <= hy <= by + bh):
                    ctx.panels._close_processing_panel()
            return
        if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_RIGHT) and hit:
            ctx.commands.dispatch(ProcessingAction(
                ctx.ui.processing_tower.entity_id, *hit, count="all"))

    def _handle_global_hotkeys(self):
        """游戏中的全局快捷键：存档 F5/F8、设置 F10、倍速 ;/,。"""
        ctx = self.ctx
        if ctx.ui.state != GameState.PLAYING:
            return
        if rl.IsKeyPressed(rl.KEY_F5):
            ctx.save_menu._quick_save()
        elif rl.IsKeyPressed(rl.KEY_F8):
            ctx.save_menu._open_save_menu()
        elif rl.IsKeyPressed(rl.KEY_F10):
            # 7.2.6e：原 Game._open_settings_panel 内联（ui 复位选中行）
            ctx.ui.settings_panel_open = True
            ctx.ui.settings_row = 0
        elif rl.IsKeyPressed(rl.KEY_SEMICOLON):
            # 下一档倍速（; 全库未占用，且避开相机/挖矿足迹独占分支）
            ctx.actions.cycle_time_scale(+1)
        elif rl.IsKeyPressed(rl.KEY_COMMA):
            # 上一档倍速
            ctx.actions.cycle_time_scale(-1)

    def _handle_playing_input(self, dt):
        """游戏进行中的键盘选择 + 鼠标点击 + 进度挖掘。"""
        if self.ctx.ui.state != GameState.PLAYING:
            return
        self._handle_mode_keys()
        self._handle_mouse_click()
        self._handle_dig_hold(dt)

    def _handle_mode_keys(self):
        """交互模式的键盘分支：电力/布带/放置/开采足迹独占，否则选塔热键。"""
        ui = self.ctx.ui
        # 电力模式：1/2/... 选电力类型（电线/电站/电池），Esc 退出（独占键盘）
        if ui.interaction_mode == "power":
            self._handle_power_mode_keys()
        # 布带模式：1/2/3 选带型，R 旋转，K/Esc 退出（独占键盘）
        elif ui.interaction_mode == "belt":
            self._handle_belt_mode_keys()
        # 放置模式下：1-4 选方块（泥土/石头/沙子/原木）
        elif ui.interaction_mode == "place":
            self._handle_place_mode_keys()
        # 开采塔放置中：[/] 调宽(米)、[-/=] 调长(高)，范围 3..7
        elif (ui.placing_tower and ui.selected_tower_type
                and getattr(ui.selected_tower_type, "is_mining", False)):
            self._handle_mining_footprint_keys()
        else:
            self._handle_tower_select_keys()

    def _handle_power_mode_keys(self):
        """电力模式键盘：数字选电力类型，Esc/Y 退出。"""
        ctx = self.ctx
        _opts = ctx.placement._power_options()
        for i in range(min(len(_opts), 9)):
            if rl.IsKeyPressed(rl.KEY_ONE + i):
                ctx.placement._select_power(_opts[i])
                break
        else:
            # Esc 或 Y 退出电力模式（原 E 被本分支遮蔽，只能进不能出
            # history#BUG-035；E 已让给相机左偏航，history#R9-history#T1）
            if rl.IsKeyPressed(rl.KEY_ESCAPE) or rl.IsKeyPressed(rl.KEY_Y):
                ctx.placement._toggle_power_mode()

    def _handle_belt_mode_keys(self):
        """布带模式键盘：1/2/3 选带型，R 旋转，K/Esc 退出。"""
        ctx = self.ctx
        if rl.IsKeyPressed(rl.KEY_ONE):
            ctx.placement._select_belt("belt")
        elif rl.IsKeyPressed(rl.KEY_TWO):
            ctx.placement._select_belt("splitter")
        elif rl.IsKeyPressed(rl.KEY_THREE):
            ctx.placement._select_belt("bridge")
        elif rl.IsKeyPressed(rl.KEY_R):
            ctx.ui.belt_direction = (ctx.ui.belt_direction + 1) % 4
        elif rl.IsKeyPressed(rl.KEY_K) or rl.IsKeyPressed(rl.KEY_ESCAPE):
            ctx.placement._toggle_belt_mode()

    def _handle_place_mode_keys(self):
        """放置模式键盘：1-4 选方块，F/Esc 退出。"""
        ctx = self.ctx
        _placeable = get_placeable_blocks()
        if rl.IsKeyPressed(rl.KEY_ONE) and len(_placeable) > 0:
            ctx.placement._select_block(_placeable[0].id)
        elif rl.IsKeyPressed(rl.KEY_TWO) and len(_placeable) > 1:
            ctx.placement._select_block(_placeable[1].id)
        elif rl.IsKeyPressed(rl.KEY_THREE) and len(_placeable) > 2:
            ctx.placement._select_block(_placeable[2].id)
        elif rl.IsKeyPressed(rl.KEY_FOUR) and len(_placeable) > 3:
            ctx.placement._select_block(_placeable[3].id)
        # F/Esc 退出放置模式（原分支独占键盘，F/Esc 被遮蔽无法退出 history#BUG-009）
        elif rl.IsKeyPressed(rl.KEY_F) or rl.IsKeyPressed(rl.KEY_ESCAPE):
            ctx.world_interaction._toggle_place()

    def _handle_mining_footprint_keys(self):
        """开采塔放置：[/] 调宽、[-/=] 调长，范围 3..7。"""
        ctx = self.ctx
        ui = ctx.ui
        _fmin = int(ui.selected_tower_type.mining_attr("footprint_min", 3))
        _fmax = int(ui.selected_tower_type.mining_attr("footprint_max", 7))
        m, n = ui.selected_mining_footprint
        _changed = False
        if rl.IsKeyPressed(rl.KEY_ESCAPE):
            # 开采塔放置分支独占键盘，Esc 原被遮蔽无法取消（history#BUG-036）
            ui.placing_tower = False
            ui.selected_tower_type = None
        elif rl.IsKeyPressed(rl.KEY_LEFT_BRACKET):
            m = m - 1 if m > _fmin else _fmax
            _changed = True
        elif rl.IsKeyPressed(rl.KEY_RIGHT_BRACKET):
            m = m + 1 if m < _fmax else _fmin
            _changed = True
        elif rl.IsKeyPressed(rl.KEY_MINUS):
            n = n - 1 if n > _fmin else _fmax
            _changed = True
        elif rl.IsKeyPressed(rl.KEY_EQUAL):
            n = n + 1 if n < _fmax else _fmin
            _changed = True
        if _changed:
            ui.selected_mining_footprint = (m, n)
            cost = ctx.research.tower_cost(
                ui.selected_tower_type, footprint=(m, n))
            ctx.actions.toast(f"开采塔足迹 {m}×{n} (${cost})")

    def _handle_tower_select_keys(self):
        """默认模式键盘：先处理塔/武器选择热键，再处理模式切换热键。"""
        if self._handle_tower_hotkeys():
            return
        self._handle_mode_toggle_hotkeys()

    def _handle_tower_hotkeys(self) -> bool:
        """数字/字母选择塔或武器类型；返回是否消费了某个选择热键。"""
        sel = self.ctx.placement._select_tower_type
        sel_w = self.ctx.placement._select_weapon
        # 数字键: 选择经典塔
        if rl.IsKeyPressed(rl.KEY_ONE):
            sel("stone_thrower")
            return True
        elif rl.IsKeyPressed(rl.KEY_TWO):
            sel("water_cannon")
            return True
        elif rl.IsKeyPressed(rl.KEY_THREE):
            sel("sand_trap")
            return True
        elif rl.IsKeyPressed(rl.KEY_FOUR):
            sel("metal_tower")
            return True
        # 5-8: 选择武器装备放置
        elif rl.IsKeyPressed(rl.KEY_FIVE):
            sel_w("wood_club")
            return True
        elif rl.IsKeyPressed(rl.KEY_SIX):
            sel_w("stone_axe")
            return True
        elif rl.IsKeyPressed(rl.KEY_SEVEN):
            sel_w("iron_sword")
            return True
        elif rl.IsKeyPressed(rl.KEY_EIGHT):
            sel_w("sand_sling")
            return True
        # 9/0: 选择防御塔（无攻击，可挂载武器）
        elif rl.IsKeyPressed(rl.KEY_NINE):
            sel("palisade_wall")
            return True
        elif rl.IsKeyPressed(rl.KEY_ZERO):
            sel("city_wall")
            return True
        # .（句点）: 选择星堡（无攻击要塞；原仅鼠标点选，补回键盘热键 history#R9-004）
        elif rl.IsKeyPressed(rl.KEY_PERIOD):
            sel("star_fort")
            return True
        # J: 选择仓储塔（无攻击，固定容量仓库）。
        # 原 V 与相机 2D/3D 切换冲突，改用 J（history#R6-003）
        elif rl.IsKeyPressed(rl.KEY_J):
            sel("storage_tower")
            return True
        # G: 选择加工塔（无攻击，放入物品随时间加工）
        elif rl.IsKeyPressed(rl.KEY_G):
            sel("processing_tower")
            return True
        # L: 选择研究塔（station 科技的研究条件塔；无科技前置）。
        # 原 S 与相机后退（WASD）冲突，改用 L（history#BUG-081）
        elif rl.IsKeyPressed(rl.KEY_L):
            sel("research_tower")
            return True
        # N: 选择开采塔（竖井采掘，可挂工具/武器；需 steam:sE11）。
        # 原 D 与相机右移（WASD）冲突，改用 N（history#BUG-081）
        elif rl.IsKeyPressed(rl.KEY_N):
            sel("mining_tower")
            return True
        return False

    def _handle_mode_toggle_hotkeys(self):
        """模式切换热键：B/H/P/X/U/R/F/K/Y/M/Esc。"""
        ctx = self.ctx
        ui = ctx.ui
        # B 键: 打开加工/合成面板
        if rl.IsKeyPressed(rl.KEY_B):
            ctx.panels._toggle_craft_panel()
        # H 键: 打开武器库（选择武器装备放置；C 已让给相机下潜）
        elif rl.IsKeyPressed(rl.KEY_H):
            ui.weapon_panel_open = True
            ui.interaction_mode = "none"
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.selected_weapon = None
        # P 键: 打开刷怪点波次面板
        elif rl.IsKeyPressed(rl.KEY_P):
            ctx.panels._toggle_spawner_panel()
        # X 键: 切换拆除模式
        elif rl.IsKeyPressed(rl.KEY_X):
            ctx.world_interaction._toggle_dismantle()
        # U 键: 切换收起武器模式（把防御塔上挂着的武器取回背包）
        elif rl.IsKeyPressed(rl.KEY_U):
            ctx.world_interaction._toggle_unmount()
        # R 键: 切换挖掘模式
        elif rl.IsKeyPressed(rl.KEY_R):
            ctx.world_interaction._toggle_dig()
        # F 键: 切换放置模式
        elif rl.IsKeyPressed(rl.KEY_F):
            ctx.world_interaction._toggle_place()
        # K 键: 切换布带模式
        elif rl.IsKeyPressed(rl.KEY_K):
            ctx.placement._toggle_belt_mode()
        # Y 键: 切换电力模式（电线/电站/电池）。
        # 原 E 与相机左偏航 IsKeyDown(KEY_E) 双重绑定——按 E 进/出电力
        # 模式的同时视线左转（按住连续偏航），违反 ui_config.py 自述
        # 不变量"热键须避开相机 Q/E 偏航"（history#R9-history#T1）。E 改为相机独占。
        elif rl.IsKeyPressed(rl.KEY_Y):
            ctx.placement._toggle_power_mode()
        # M 键: 开关小地图（与 history#F10 面板共用 settings["minimap_enabled"] 这一
        # 份状态源，并即时落盘，保证 M 键/面板/重开三方向一致，history#G1）
        elif rl.IsKeyPressed(rl.KEY_M):
            ctx.settings["minimap_enabled"] = not bool(
                ctx.settings["minimap_enabled"])
            ui.minimap_visible = bool(ctx.settings["minimap_enabled"])
            settings.save(ctx.settings)
        elif rl.IsKeyPressed(rl.KEY_ESCAPE):
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.interaction_mode = "none"
            ui.selected_weapon = None

    def _handle_mouse_click(self):
        """左键点击优先级链：顶栏倍速 → 电力/布带栏 → 默认世界交互。"""
        ctx = self.ctx
        if not rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
            return
        # 顶栏倍速分段优先（顶栏点击原本不参与世界交互，插在最前安全）
        if ctx.renderer.hud.speed_bar_hit(rl.GetMouseX(), rl.GetMouseY()):
            ctx.actions.cycle_time_scale(+1)
        elif ctx.ui.interaction_mode == "power":
            self._handle_power_click()
        elif ctx.ui.interaction_mode == "belt":
            self._handle_belt_click()
        else:
            self._handle_default_click()

    def _handle_power_click(self):
        """电力模式点击：选择栏优先，其次小地图跳转，否则放电力。"""
        ctx = self.ctx
        mx, my = rl.GetMouseX(), rl.GetMouseY()
        # 电力类型选择栏点击优先；小地图点击仅跳转相机（history#BUG-037）；
        # 否则放置当前选中电力类型（命令路径：cell 解析入 payload）
        pname = ctx.renderer.preview.power_bar_hit(mx, my)
        if pname:
            ctx.placement._select_power(pname)
        elif ctx.ui.minimap_visible and ctx.minimap.handle_click(
                ctx.view, mx, my):
            pass
        elif self._hud_absorbed(mx, my):
            # 固定 HUD 底栏空白（非选择栏）：吸收点击，不在栏背后放电力
            # （history#R23-hud-clickthrough）
            return
        else:
            x, z = self._mouse_cell()
            if ctx.ui.selected_power in gamedata.WIRES_RAW:
                ctx.commands.dispatch(PlaceWire(x, z, x, z))
            else:
                ctx.commands.dispatch(PlacePowerBuilding(ctx.ui.selected_power, x, z))

    def _handle_belt_click(self):
        """布带模式点击：选择栏优先，其次小地图跳转，否则放带。"""
        ctx = self.ctx
        mx, my = rl.GetMouseX(), rl.GetMouseY()
        # 带型选择栏点击优先；小地图点击仅跳转相机（history#BUG-037）；否则放带
        bname = ctx.renderer.preview.belt_bar_hit(mx, my)
        if bname:
            ctx.placement._select_belt(bname)
        elif ctx.ui.minimap_visible and ctx.minimap.handle_click(
                ctx.view, mx, my):
            pass
        elif self._hud_absorbed(mx, my):
            # 固定 HUD 底栏空白（非选择栏）：吸收点击，不在栏背后放带
            # （history#R23-hud-clickthrough）
            return
        else:
            x, z = self._mouse_cell()
            ctx.commands.dispatch(
                PlaceBelt(ctx.ui.selected_belt, x, z, ctx.ui.belt_direction))

    def _handle_default_click(self):
        """默认点击链：塔栏 → 小地图 → 挖掘/放置/拆除/收起 → 放塔 → 拾取等。"""
        ctx = self.ctx
        ui = ctx.ui
        mx, my = rl.GetMouseX(), rl.GetMouseY()
        # 塔选择栏优先：点中分段按钮即选中该塔类型（含无热键的星形要塞）
        tname = ctx.renderer.hud.tower_hit_type(mx, my)
        if tname:
            ctx.placement._select_tower_type(tname)
            return
        if ui.minimap_visible and ctx.minimap.handle_click(ctx.view, mx, my):
            # 点击落在小地图上：仅跳转相机。同帧置连挖冷却，
            # 避免下方 hold 分支在按下帧挖到光标下世界格（history#BUG-038）。
            ctx.player.dig.dig_hold_timer = config.PLAYER_DIG_COOLDOWN
            return
        # 放置模式：方块选择栏是底栏内的控件，须先于"底栏吸收"判定
        if ui.interaction_mode == "place":
            bname = ctx.renderer.preview.block_bar_hit(mx, my)
            if bname:
                ctx.placement._select_block(bname)
                return
        # 固定 HUD 栏（顶栏/材料武器栏/底栏空白）吸收点击：不再落到世界交互。
        # 否则选中塔时点 HUD 会在栏背后放塔扣钱、挖矿模式按住会在栏背后挖
        # 方块、拆除/升级模式会在栏背后拆/升级（history#R23-hud-clickthrough）。
        if self._hud_absorbed(mx, my):
            return
        if ui.interaction_mode == "dig":
            # history#R4 进度挖掘：点击帧不再瞬挖——由下方按住分支持续
            # 累积进度（按下帧 IsMouseButtonDown 即为真，同帧开始）。
            pass
        elif ui.interaction_mode == "place":
            x, z = self._mouse_cell()
            y = self._mouse_stand_y(x, z)
            ctx.commands.dispatch(PlaceBlock(ui.selected_block_id, x, y, z))
        elif ui.interaction_mode == "dismantle":
            x, z = self._mouse_cell()
            ctx.commands.dispatch(DismantleAt(x, z))
        elif ui.interaction_mode == "unmount":
            x, z = self._mouse_cell()
            ctx.commands.dispatch(UnmountWeapon(x, z))
        elif ui.placing_tower and ui.selected_tower_type:
            x, z = self._mouse_cell()
            y = self._mouse_stand_y(x, z)
            is_mining = getattr(ui.selected_tower_type, "is_mining", False)
            ctx.commands.dispatch(PlaceTower(
                ui.selected_tower_type.type_name, x, z, y,
                footprint=tuple(ui.selected_mining_footprint) if is_mining else None))
        elif ui.selected_weapon:
            x, z = self._mouse_cell()
            ctx.commands.dispatch(PlaceWeaponTower(ui.selected_weapon.name, x, z))
        else:
            # 默认: 拾取 → 加工塔开窗 → 仓储塔开窗 → 升级塔 → 采集道具
            # 拾取优先:掉落物常落在塔脚下,先拾取可避免被升级逻辑截胡
            # （7.5.2c：命中查询保留只读 _pickup_at_cursor，写路径经命令
            #  Pickup(entity_id)，不用鼠标位置）
            pc = ctx.world_interaction._pickup_at_cursor()
            picked = bool(pc) and ctx.commands.dispatch(Pickup(pc.entity_id)).ok
            # Shift+点击 = 强制升级：拾取仍先执行（不可跳过），随后跳过
            # 加工开窗/仓储开窗直接升级，让加工塔/仓储塔（默认点击会开面板，
            # 平时升不了级）也能升级。
            if ctx.world_interaction._shift_down():
                x, z = self._mouse_cell()
                ctx.commands.dispatch(UpgradeTower(x, z))
            elif not picked:
                if ctx.panels._try_open_processing():
                    pass
                elif ctx.panels._try_open_storage():
                    pass
                else:
                    x, z = self._mouse_cell()
                    upgraded = ctx.commands.dispatch(UpgradeTower(x, z)).ok
                    if not upgraded:
                        if not ctx.commands.dispatch(RotateBelt(x, z)).ok:
                            ctx.commands.dispatch(HarvestProp(x, z))

    def _hud_absorbed(self, mx, my):
        """点击是否落在固定 HUD 栏内（顶栏+材料/武器行、屏底 60px 底栏）。

        栏内的具体控件（塔栏分段/倍速段/电力栏/布带栏/方块栏）由调用方在
        本判定之前用各自 hit 函数处理；这里只吞掉落在栏内空白的点击。
        """
        return self.ctx.renderer.hud.hud_click_absorbed(mx, my)

    def _handle_dig_hold(self, dt):
        """R4 进度挖掘（dig 模式）：按住左键持续挖；切出/松开即清进度。"""
        ctx = self.ctx
        ui = ctx.ui
        # 光标在小地图上时不挖（同 history#BUG-038 按下帧守卫）。
        # 固定 HUD 栏内按住也不挖：否则光标停在顶栏/底栏时会在栏背后持续
        # 累积挖掘进度（history#R23-hud-clickthrough）。
        # 挖完进 PLAYER_DIG_COOLDOWN 冷却。
        if ui.interaction_mode == "dig":
            if (rl.IsMouseButtonDown(rl.MOUSE_BUTTON_LEFT)
                    and not self._cursor_on_minimap()
                    and not self._hud_absorbed(rl.GetMouseX(), rl.GetMouseY())):
                # 7.5.2c：按住语义每帧 dispatch AdvanceDig(dt)（不入命令日志）；
                # 完成挖掘仍在服务内 _complete_player_dig 结算
                ctx.commands.dispatch(AdvanceDig(dt))
            elif ctx.player.dig.target is not None:
                ctx.world_interaction._reset_player_dig()
        elif ctx.player.dig.target is not None:
            ctx.world_interaction._reset_player_dig()  # 切出挖掘模式：进度作废

    def _mouse_cell(self):
        """鼠标指向的世界格 (x, z)（命令 payload 解析用；只读不写状态）。"""
        wx, wy, wz = self.ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
        return math.floor(wx), math.floor(wz)

    def _mouse_stand_y(self, x, z):
        """鼠标指向格的站立面 y（stand_y_for_hit，含拱洞洞底/柱顶语义）。"""
        _wx, wy, _wz = self.ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
        return self.ctx.universe.stand_y_for_hit(x, z, wy)

    def _cursor_on_minimap(self):
        """光标是否落在小地图矩形内（仅在小地图可见时可能为 True）。

        与 ui.minimap.Minimap.handle_click 的命中判定一致：
        get_rect() 返回 (mx, my, size, _)，矩形为 [mx, mx+size) × [my, my+size)。
        """
        if not self.ctx.ui.minimap_visible:
            return False
        mx, my, size, _ = self.ctx.minimap.get_rect()
        mouse_x = rl.GetMouseX()
        mouse_y = rl.GetMouseY()
        return mx <= mouse_x < mx + size and my <= mouse_y < my + size