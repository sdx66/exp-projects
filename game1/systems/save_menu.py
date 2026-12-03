"""systems/save_menu.py - 存档菜单/设置服务（G6，7.2.6a 去 GameService）。

逻辑自 game.py 原样搬入；7.2.6a 起经 GameContext 装配（构造注入 ctx），
不再继承 GameService、不再经 __getattr__ 代理：
- UI 状态（save_menu_* / settings_row / minimap_visible / state /
  _pending_replace）经 ctx.ui（UiState）；
- 设置 dict 经 ctx.settings；
- 宿主动作（toast / save_game）经 ctx.actions（Game 装配，闭包捕获真实
  Game——服务不再把 self 当 game 传给存档接口）。
"""

import math
import os
import time
import config
import gamedata
import raylib as rl
import settings
import save.io as save_io
from save.errors import SaveWriteError
import app.loading
from game import GameState
from log import get_logger

log = get_logger("save_menu")


class SaveMenuController:
    """save_menu 服务（依赖 game 上下文注入）。"""

    def __init__(self, ctx):
        self.ctx = ctx

    def _safe_save(self):
        """存档写入的 UI 兜底：返回 (path, 错误文案)。

        save/io 在目录不可用/磁盘满/只读时抛 SaveWriteError（history#N2-C3
        已类型化）；本服务是 UI 侧唯一调用方，必须把它转成提示而不是让异常
        逃到主循环——主循环没有 try/except，会直接退出游戏
        （history#R18-io-savefail）。
        """
        try:
            return self.ctx.actions.save_game(), None
        except SaveWriteError as e:
            log.warning("[存档] 写入失败: %s", e)
            return None, getattr(e, "user_message", "写入存档失败")
        except OSError as e:
            log.warning("[存档] 写入失败(OSError): %s", e)
            return None, "写入存档失败"

    def _safe_list_saves(self):
        """存档列表读取的 UI 兜底：失败返回 (None, 错误文案)。"""
        try:
            return save_io.list_saves(), None
        except SaveWriteError as e:
            log.warning("[存档] 列表读取失败: %s", e)
            return None, getattr(e, "user_message", "读取存档目录失败")
        except OSError as e:
            log.warning("[存档] 列表读取失败(OSError): %s", e)
            return None, "读取存档目录失败"

    def _quick_save(self):
        """F5 快速存档（自动命名）"""
        path, err = self._safe_save()
        if path is None:
            self.ctx.actions.toast(f"存档失败：{err}")
            return
        self.ctx.actions.toast(f"已存档: {os.path.basename(path)}")

    def _open_save_menu(self):
        """F8 打开存档管理菜单"""
        ui = self.ctx.ui
        items, err = self._safe_list_saves()
        ui.save_menu_items = items or []
        ui.save_menu_index = 0
        ui.save_menu_scroll = 0
        ui.save_menu_error = err
        ui.save_menu_confirm_delete = None
        ui.state = GameState.SAVE_MENU

    def _settings_apply(self, key):
        """把某项设置的变化同步到运行时对象。

        minimap_enabled → minimap_visible（M 键与面板共用一份状态）；
        show_attack_routes / route_opacity 由 renderer 每帧直接读 settings，
        透明度变化通过 renderer._path_opacity_last 对比自动重烘焙网格。
        """
        if key == "minimap_enabled":
            self.ctx.ui.minimap_visible = bool(self.ctx.settings["minimap_enabled"])

    def _update_settings_panel(self):
        """设置面板输入处理：↑↓ 选行，Enter/Space 切换，←→ 调滑块，F10/Esc 关闭。

        每次改动即时写盘（settings.save 原子写）并同步运行时对象。
        """
        ui = self.ctx.ui
        rows = ui._settings_rows
        n = len(rows)

        if rl.IsKeyPressed(rl.KEY_F10) or rl.IsKeyPressed(rl.KEY_ESCAPE):
            ui.settings_panel_open = False
            return
        if rl.IsKeyPressed(rl.KEY_UP):
            ui.settings_row = (ui.settings_row - 1) % n
        elif rl.IsKeyPressed(rl.KEY_DOWN):
            ui.settings_row = (ui.settings_row + 1) % n
        else:
            key = rows[ui.settings_row]
            # 切换型（布尔）
            if key in ("show_attack_routes", "minimap_enabled"):
                if (rl.IsKeyPressed(rl.KEY_ENTER) or rl.IsKeyPressed(rl.KEY_KP_ENTER)
                        or rl.IsKeyPressed(rl.KEY_SPACE)
                        or rl.IsKeyPressed(rl.KEY_LEFT) or rl.IsKeyPressed(rl.KEY_RIGHT)):
                    self.ctx.settings[key] = not bool(self.ctx.settings[key])
                    settings.save(self.ctx.settings)
                    self._settings_apply(key)
            # 滑块型（0..1 浮点）
            elif key == "route_opacity":
                step = 0.05
                cur = float(self.ctx.settings.get(key, 0.4))
                new = None
                if rl.IsKeyPressed(rl.KEY_LEFT):
                    new = cur - step
                elif rl.IsKeyPressed(rl.KEY_RIGHT):
                    new = cur + step
                elif rl.IsKeyPressed(rl.KEY_ENTER) or rl.IsKeyPressed(rl.KEY_KP_ENTER) \
                        or rl.IsKeyPressed(rl.KEY_SPACE):
                    # 回车循环几个常用档位，便于无方向键时快速切换
                    presets = (0.2, 0.4, 0.6, 0.8, 1.0)
                    new = next((p for p in presets if p > cur + 1e-6), presets[0])
                if new is not None:
                    self.ctx.settings[key] = max(0.0, min(1.0, round(new, 2)))
                    settings.save(self.ctx.settings)
                    self._settings_apply(key)

    def _save_menu_geometry(self):
        """存档菜单几何（渲染与点击共用）：返回
        (panel_w, row_h, row_gap, base_y, panel_h, visible_rows, scroll_max)。

        panel_h 上钳到屏内（底部留 60 给页脚）；可见行数按面板内容区计算。
        """
        ui = self.ctx.ui
        sh = rl.GetScreenHeight()
        panel_w, row_h, row_gap = 560, 36, 6
        base_y = sh // 2 - 140
        total = 1 + len(ui.save_menu_items)
        # 底部额外空间：确认删除条 + 错误文本（避免与页脚重叠）
        bottom_extra = 0
        if ui.save_menu_confirm_delete:
            bottom_extra += 30
        if ui.save_menu_error:
            bottom_extra += 18
        panel_h = 70 + total * (row_h + row_gap) + 40 + bottom_extra
        if panel_h < 120:
            panel_h = 120
        max_panel_h = sh - (base_y - 40) - 60  # 面板顶部 = base_y-40，底部留 60 给页脚
        if panel_h > max_panel_h:
            panel_h = max_panel_h
        avail = panel_h - 70 - 40 - bottom_extra  # 内容区 = 标题 70 + 底部 40 + 额外
        visible_rows = max(1, avail // (row_h + row_gap))
        scroll_max = max(0, total - visible_rows)
        return (panel_w, row_h, row_gap, base_y, panel_h, visible_rows, scroll_max)

    def _clamp_save_menu_scroll(self):
        """滚动跟随选中行，并把滚动/索引夹取到合法范围（BUG-041）。"""
        ui = self.ctx.ui
        _, _, _, _, _, visible_rows, scroll_max = self._save_menu_geometry()
        # 选中索引越界（删除后未夹取）先拉回，避免选中不可见行
        max_idx = len(ui.save_menu_items)
        if ui.save_menu_index > max_idx:
            ui.save_menu_index = max_idx
        if ui.save_menu_index < ui.save_menu_scroll:
            ui.save_menu_scroll = ui.save_menu_index
        elif ui.save_menu_index >= ui.save_menu_scroll + visible_rows:
            ui.save_menu_scroll = ui.save_menu_index - visible_rows + 1
        if ui.save_menu_scroll > scroll_max:
            ui.save_menu_scroll = scroll_max
        if ui.save_menu_scroll < 0:
            ui.save_menu_scroll = 0

    def _update_save_menu(self, dt):
        """存档菜单输入处理。↑↓选择, Enter新建/载入, Del删除, Esc/T关闭。"""
        ui = self.ctx.ui
        ctx = self.ctx
        # Esc/T 返回游戏
        if rl.IsKeyPressed(rl.KEY_ESCAPE) or rl.IsKeyPressed(rl.KEY_T):
            ui.state = GameState.PLAYING
            return

        # ↑↓ 选择（history#R24-savedel-stale：换行即撤销删除确认，否则确认
        # 仍指向旧行，再按 Del 会删掉与高亮行不同的存档——入口页浏览器
        # _update_save_browser 早已有同样守卫，游戏内菜单此前漏了）
        if rl.IsKeyPressed(rl.KEY_UP) or rl.IsKeyPressed(rl.KEY_W):
            if ui.save_menu_index > 0:
                ui.save_menu_index -= 1
                ui.save_menu_confirm_delete = None
        elif rl.IsKeyPressed(rl.KEY_DOWN) or rl.IsKeyPressed(rl.KEY_S):
            max_idx = len(ui.save_menu_items)  # 0=新建, 1..n=存档，下标上限 n
            if ui.save_menu_index < max_idx:
                ui.save_menu_index += 1
                ui.save_menu_confirm_delete = None

        # 滚动跟随选中行（面板上钳后只显示部分行，视窗外的行不可点/不可见）
        self._clamp_save_menu_scroll()

        # Enter 激活
        if rl.IsKeyPressed(rl.KEY_ENTER) or rl.IsKeyPressed(rl.KEY_KP_ENTER):
            if ui.save_menu_index == 0:
                # 新建存档（失败留在菜单显示原因，history#R18-io-savefail）
                path, err = self._safe_save()
                if path is None:
                    ui.save_menu_error = err
                    ui.state = GameState.SAVE_MENU
                    return
                ui.save_menu_items, _ = self._safe_list_saves()
                if ui.save_menu_items is None:
                    ui.save_menu_items = []
                ui.save_menu_scroll = 0
                ui.save_menu_error = None
                # 新建后清掉残留的删除确认（history#BUG-042），否则下一个 Del 误删上一个存档
                ui.save_menu_confirm_delete = None
                ctx.actions.toast(f"已存档: {os.path.basename(path)}")
                ui.state = GameState.PLAYING
            elif ui.save_menu_index <= len(ui.save_menu_items):
                # 载入存档
                item = ui.save_menu_items[ui.save_menu_index - 1]
                log.info("[存档] 载入: %s", os.path.basename(item["path"]))
                res = app.loading.load_game_result(item["path"])
                if res.game is not None:
                    # toast 设在载入后的新 Game 上：旧对象下一帧即被替换丢弃，
                    # 设在 self 上会随对象消失、玩家看不到提示（history#S4）
                    msg = "存档已加载" + (
                        "（已从备份恢复）" if res.recovered_from_bak else "")
                    res.game.toast(msg)
                    ui._pending_replace = res.game
                    ui.state = GameState.PLAYING
                else:
                    # 加载失败：留在存档菜单显示类型化错误（history#BUG-040），不进
                    # PLAYING，否则刚设的 save_menu_error 立刻被丢弃、玩家
                    # 看不到反馈。技术细节进日志。
                    ui.save_menu_error = (
                        res.error.user_message if res.error else "加载失败")
                    log.warning("[存档] 载入失败: %s (%s)",
                                os.path.basename(item["path"]), res.error)
            return

        # Del 删除（二次确认）
        # 确认只对"当前选中行"有效：若确认项不是当前行（换行/点击等任何
        # 改变选中的路径），本次 Del 只重新起确认，不删旧项（history#R24-savedel-stale）。
        if rl.IsKeyPressed(rl.KEY_DELETE):
            cur_path = (ui.save_menu_items[ui.save_menu_index - 1]["path"]
                        if 1 <= ui.save_menu_index <= len(ui.save_menu_items)
                        else None)
            if ui.save_menu_confirm_delete is not None \
                    and ui.save_menu_confirm_delete == cur_path:
                path = ui.save_menu_confirm_delete
                if save_io.delete_save(path):
                    ctx.actions.toast("已删除")
                ui.save_menu_confirm_delete = None
                items, lerr = self._safe_list_saves()
                if items is None:
                    ui.save_menu_error = lerr
                    items = []
                ui.save_menu_items = items
                # 删除后条目数变少，夹取选中索引到合法范围（history#BUG-041），
                # 否则越界后 Enter 静默无效、选中行不可见。
                n = len(ui.save_menu_items)
                if ui.save_menu_index > n:
                    ui.save_menu_index = n
                self._clamp_save_menu_scroll()
            else:
                # 当前行不是已确认项（或没有可删项）：撤销旧确认；当前行是
                # 存档时才为新行起确认。
                ui.save_menu_confirm_delete = cur_path
            return

        # 鼠标点击
        self._handle_save_menu_click()

    def _handle_save_menu_click(self):
        """存档菜单鼠标处理：点击行选中并激活（只命中视窗内可见行）。"""
        ui = self.ctx.ui
        ctx = self.ctx
        mx, my = rl.GetMouseX(), rl.GetMouseY()
        sw, sh = rl.GetScreenWidth(), rl.GetScreenHeight()

        panel_w, row_h, row_gap, base_y, _, visible_rows, _ = self._save_menu_geometry()
        x = (sw - panel_w) // 2

        total = 1 + len(ui.save_menu_items)
        # 只命中视窗内可见行（滚动的首行=save_menu_scroll），视窗外行不可点
        for i in range(ui.save_menu_scroll,
                       min(total, ui.save_menu_scroll + visible_rows)):
            y = base_y + (i - ui.save_menu_scroll) * (row_h + row_gap)
            if x <= mx <= x + panel_w and y <= my <= y + row_h:
                if rl.IsMouseButtonPressed(rl.MOUSE_BUTTON_LEFT):
                    ui.save_menu_index = i
                    # 点行即撤销旧的删除确认（history#R24-savedel-stale）：载入
                    # 失败会留在菜单，旧确认若不清，下一次 Del 会删掉点击前那一条。
                    ui.save_menu_confirm_delete = None
                    if i == 0:
                        path, err = self._safe_save()
                        if path is None:
                            ui.save_menu_error = err
                            return
                        items, lerr = self._safe_list_saves()
                        if items is None:
                            ui.save_menu_error = lerr
                            items = []
                        ui.save_menu_items = items
                        ui.save_menu_scroll = 0
                        # 与 Enter 路径一致：清残留错误与删除确认（history#BUG-042/043），
                        # 否则保存成功后仍显示"加载失败"、下一个 Del 误删上一存档。
                        ui.save_menu_error = None
                        ui.save_menu_confirm_delete = None
                        ctx.actions.toast(f"已存档: {os.path.basename(path)}")
                    elif ui.save_menu_index <= len(ui.save_menu_items):
                        item = ui.save_menu_items[i - 1]
                        res = app.loading.load_game_result(item["path"])
                        if res.game is not None:
                            # toast 设在载入后的新 Game 上（旧对象将被丢弃，history#S4）
                            msg = "存档已加载" + (
                                "（已从备份恢复）" if res.recovered_from_bak else "")
                            res.game.toast(msg)
                            ui._pending_replace = res.game
                            ui.state = GameState.PLAYING
                        else:
                            ui.save_menu_error = (
                                res.error.user_message if res.error else "加载失败")
                            log.warning("[存档] 载入失败: %s (%s)",
                                        os.path.basename(item["path"]), res.error)
                    return