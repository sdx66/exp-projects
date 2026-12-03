"""ui/panels_world.py - panels_world（3.4）。

把 ui/renderer.py 的 UIRenderer panels_world 方法原样搬入本模块；经
7.4.2 起显式持有 ui（self._entity.X 即 UIRenderer 属性）。
"""

import math
import config
import gamedata
import raylib as rl
import ui_config
import ui.renderer
from items import MATERIAL_NAMES_CN, PROCESS_RECIPES, WEAPON_TYPES, TOOL_TYPES
from rl_utils import measure_text, draw_rect
from ui.renderer import _fmt_power, _material_order, _item_label_color, _item_cn, _recipe_cn, _build_item_rows, _storage_tower_source, _storage_inv_source, _processing_tower_source, _processing_inv_source, fit_text


import math
import config
import gamedata
import tech_tree as tt
import ui_config
import save
import raylib as rl
from sim.entities import Tower, Enemy, Projectile, Pickup, Base, TOWER_TYPES, ENEMY_TYPES
from items import (MATERIAL_NAMES_CN, MATERIAL_COLORS, WEAPON_TYPES, TOOL_TYPES,
                   can_craft_weapon, can_craft_tool, item_volume,
                   material_mass_kg, format_mass)
from blocks import BLOCK_NAME, get_block_by_name, get_placeable_blocks
import sim.logistics as belts_mod
from sim.logistics import Belt, DXDZ, BRIDGE_LANES
import sim.power as power_mod
from rl_utils import (color, draw_circle_lines_v, draw_circle_v, draw_cube,
                      draw_rect, draw_rect_lines, draw_rect_v, draw_ring_3d,
                      draw_text_centered, rect,
                      set_alpha, vec2, vec3)


class WorldPanelsUI:
    """UIRenderer panels_world。"""
    def __init__(self, entity):
        self._entity = entity

    def render_spawner_panel(self, game):
        """渲染刷怪点波次面板（各点独立波次状态，分页）"""
        import math as _math
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        uc = ui_config

        # 半透明遮罩
        set_alpha(uc.PANEL_BG_ALPHA)
        draw_rect(0, 0, screen_w, screen_h, color(*uc.PANEL_OVERLAY_COLOR))
        set_alpha(1.0)

        # 面板
        pw, ph = 520, min(580, screen_h - 60)
        px = (screen_w - pw) // 2
        py = (screen_h - ph) // 2

        draw_rect(px, py, pw, ph, color(20, 20, 30, 235))
        draw_rect_lines(rect(px, py, pw, ph), 2, color(120, 140, 180))

        # 标题
        draw_text_centered("SPAWNER WAVES", py + 22, 22, color(220, 220, 240))

        # 摘要
        active = sum(1 for rt in game.spawners.values() if rt.mode == "active")
        scouting = sum(1 for rt in game.spawners.values() if rt.mode == "scouting")
        dormant = sum(1 for rt in game.spawners.values() if rt.mode == "dormant")
        ui.renderer.draw_text(f"Active: {active}  |  Scouting: {scouting}  |  Dormant: {dormant}",
                   px + 10, py + 50, 16, color(180, 200, 220))

        sorted_spawners = self._spawner_panel_sorted(game, _math)
        rows_top = py + 80
        rows_bottom = py + ph - 40
        pages = self._spawner_pages(sorted_spawners, rows_bottom - rows_top)
        total = len(sorted_spawners)
        total_pages = len(pages)
        # 仅在本地 clamp 会让计数器越界后「←」黏滞；把钳制值写回计数器，
        # 使 game.spawner_panel_page 与显示页保持一致（history#BUG-085）
        page = max(0, min(int(game.ui.spawner_panel_page), total_pages - 1))
        game.ui.spawner_panel_page = page
        page_spawners = pages[page]

        # 页码指示（右对齐：旧实现固定 x=px+pw-200，而提示文案量得 ~260px，
        # 右端会画出面板右边框 60px——history#R32-panel-overflow）
        ui.renderer.draw_text(f"Page {page + 1}/{total_pages}  ({total} spawners)",
                   px + 10, py + ph - 26, 14, color(150, 150, 175))
        hint = "P / Esc: close   ← →: pages"
        ui.renderer.draw_text(
            hint, px + pw - 10 - ui.renderer.measure_text(hint, 14),
            py + ph - 26, 14, color(150, 150, 175))

        # 各刷怪点状态
        mode_colors = {
            "dormant": (150, 150, 160),
            "scouting": (255, 220, 0),
            "active": (255, 80, 80),
        }
        mode_labels = {"dormant": "DORMANT", "scouting": "SCOUTING", "active": "ACTIVE"}

        y = rows_top
        for rt in page_spawners:
            if y + self._spawner_row_height(rt) - 4 > rows_bottom:
                break
            sp = game.universe.spawners.get(rt.spawner_id)
            if sp is None:
                continue  # 追踪器引用了已不存在的 spawner：跳过该行
            y = self._spawner_panel_row(game, rt, sp, px, y, pw,
                                        mode_colors, mode_labels, _math)

    def _spawner_panel_sorted(self, game, _math):
        """按距基地距离排序刷怪点（跳过追踪器引用了已不存在 spawner 的项）。"""
        # 按距离排序（防御：追踪器引用了已不存在的 spawner 时跳过，避免 KeyError）
        valid_spawners = [
            rt for rt in game.spawners.values()
            if rt.spawner_id in game.universe.spawners]
        return sorted(
            valid_spawners,
            key=lambda rt: _math.hypot(
                game.universe.spawners[rt.spawner_id].x - game.universe.base_x,
                game.universe.spawners[rt.spawner_id].z - game.universe.base_z))

    # 每行高度预算（与 _spawner_panel_row 的 y 推进同口径）：基础两行 20+22，
    # 受阻提示 +16，active 进度条 +10，行尾 +4。
    def _spawner_row_height(self, rt) -> int:
        h = 42
        if rt.blocked_types:
            h += 16
        if rt.mode == "active" and rt.max_enemies > 0:
            h += 10
        return h + 4

    def _spawner_pages(self, spawners, avail_h):
        """按可用高度把刷怪点分页：返回 list[list[rt]]（每页至少 1 项）。

        history#F4b-panels-02：原实现固定 PAGE_SIZE=8，而一行在"受阻提示 +
        进度条"时高 72px、8 行超出面板可用高度→绘制循环 `break` 掉页内后几项
        （第 7/8 个刷怪点在本页永远看不见，翻页又从头 8 项开始）。改为按每行
        实际高度做像素分页，页内每一项都会占到一个能画下的槽位。
        """
        pages, cur, used = [], [], 0
        for rt in spawners:
            h = self._spawner_row_height(rt)
            if cur and used + h > avail_h:
                pages.append(cur)
                cur, used = [], 0
            cur.append(rt)
            used += h
        if cur or not pages:
            pages.append(cur)
        return pages

    def _spawner_panel_row(self, game, rt, sp, px, y, pw,
                           mode_colors, mode_labels, _math):
        """单个刷怪点状态块：状态/距离 + 波次详情 + 受阻提示 + 进度条。"""
        dist = _math.hypot(sp.x - game.universe.base_x, sp.z - game.universe.base_z)
        mc = mode_colors.get(rt.mode, (150, 150, 160))
        max_w = pw - 20          # 行内文本可用宽度（history#R32-panel-overflow）

        # 第1行：状态 + 距离 + 坐标
        label = mode_labels.get(rt.mode, rt.mode.upper())
        ui.renderer.draw_text(
            fit_text(f"[{label}]  dist={dist:.0f}  ({sp.x},{sp.z})", max_w, 15),
            px + 10, y, 15, color(*mc))
        y += 20

        # 第2行：波次详情
        if rt.mode == "active":
            if rt.between_wave:
                detail = f"  Wave {rt.wave_num} -> {rt.wave_num + 1}  (between: {rt.between_timer:.1f}s)  enemies: {rt.enemy_count}/{rt.max_enemies}"
            else:
                detail = f"  Wave {rt.wave_num}  spawning: {rt.enemy_count}/{rt.max_enemies}  interval: {rt.spawn_interval:.1f}s  types: {','.join(rt.enemy_types)}"
        elif rt.mode == "scouting":
            detail = f"  scouts pending: {rt.scouts_pending}  message: {'YES' if rt.message_received else 'no'}"
        else:
            detail = f"  (waiting for trigger: enemy/build/combat nearby)"
        ui.renderer.draw_text(fit_text(detail, max_w, 13), px + 10, y, 13,
                              color(160, 170, 185))
        y += 22

        # history#L0 可达性（history#D1a）：受阻类型提示——全部受阻时该点不出兵
        if rt.blocked_types:
            all_blocked = set(rt.enemy_types) <= set(rt.blocked_types) \
                if rt.enemy_types else False
            if all_blocked:
                note = f"  PATH BLOCKED: no reachable route ({','.join(sorted(rt.blocked_types))})"
                nc = (255, 120, 60)
            else:
                note = f"  path blocked for: {','.join(sorted(rt.blocked_types))}"
                nc = (230, 200, 90)
            ui.renderer.draw_text(fit_text(note, max_w, 12), px + 10, y, 12,
                                  color(*nc))
            y += 16

        # 波次进度条（仅 active）
        if rt.mode == "active" and rt.max_enemies > 0:
            frac = min(1.0, rt.enemy_count / rt.max_enemies)
            bar_w = pw - 30
            draw_rect(px + 15, y + 2, bar_w, 6, color(40, 40, 50))
            draw_rect(px + 15, y + 2, int(bar_w * frac), 6, color(*mc))
            y += 10

        y += 4
        return y

    def render_settings_panel(self, game):
        """渲染设置面板（F10 打开；持久化 settings.json）。

        三行：显示进攻路线 / 显示小地图 / 路线透明度。
        ↑↓ 选行；Enter/Space 切换开关；←→ 调滑块；F10/Esc 关闭。
        仅渲染，输入在 game._update_settings_panel 处理（几何函数本处复刻）。
        """
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        uc = ui_config

        set_alpha(uc.PANEL_BG_ALPHA)
        draw_rect(0, 0, screen_w, screen_h, color(*uc.PANEL_OVERLAY_COLOR))
        set_alpha(1.0)

        pw = uc.SETTINGS_PANEL_W
        rows = game.settings_rows
        n = len(rows)
        content_h = n * uc.SETTINGS_PANEL_ROW_H + (n - 1) * uc.SETTINGS_PANEL_ROW_GAP
        header = 64
        footer = 34
        ph = header + content_h + footer
        px = (screen_w - pw) // 2
        py = (screen_h - ph) // 2

        draw_rect(px, py, pw, ph, color(*uc.SETTINGS_PANEL_BG, 240))
        draw_rect_lines(rect(px, py, pw, ph), 2, color(*uc.SETTINGS_PANEL_BORDER))

        draw_text_centered("设置", py + 18, uc.SETTINGS_PANEL_TITLE_SIZE,
                           color(*uc.SETTINGS_PANEL_TITLE_COLOR))

        base_y = py + header
        sel = game.settings_row
        for i, key in enumerate(rows):
            self._settings_panel_row(game, uc, key, i, sel, px, base_y, pw)

        footer_y = py + ph - footer + 6
        ui.renderer.draw_text("↑↓ 选择   Enter/Space 切换   ←→ 调节   F10/Esc 关闭",
                  px + 16, footer_y, uc.SETTINGS_PANEL_FOOTER_SIZE,
                  color(*uc.SETTINGS_PANEL_FOOTER_COLOR))
        ui.renderer.draw_text("改动即时保存到 settings.json",
                  px + pw - 16 - ui.renderer.measure_text("改动即时保存到 settings.json",
                                              uc.SETTINGS_PANEL_FOOTER_SIZE),
                  footer_y, uc.SETTINGS_PANEL_FOOTER_SIZE,
                  color(*uc.SETTINGS_PANEL_HINT_COLOR))

    def _settings_panel_row(self, game, uc, key, i, sel, px, base_y, pw):
        """设置面板单行：行底色/边框 + 按键类型分派（开关行 / 滑块行）。"""
        ry = base_y + i * (uc.SETTINGS_PANEL_ROW_H + uc.SETTINGS_PANEL_ROW_GAP)
        selected = (i == sel)
        bg = (uc.SETTINGS_PANEL_ROW_SELECTED_BG if selected
              else uc.SETTINGS_PANEL_ROW_BG)
        draw_rect(px + 12, ry, pw - 24, uc.SETTINGS_PANEL_ROW_H,
                  color(*bg, 230))
        if selected:
            draw_rect_lines(rect(px + 12, ry, pw - 24, uc.SETTINGS_PANEL_ROW_H),
                            2, color(*uc.SETTINGS_PANEL_ROW_BORDER))

        label_y = ry + (uc.SETTINGS_PANEL_ROW_H - uc.SETTINGS_PANEL_ITEM_SIZE) // 2
        if key in ("show_attack_routes", "minimap_enabled"):
            label = "显示进攻路线" if key == "show_attack_routes" else "显示小地图"
            self._settings_panel_row_toggle(game, uc, key, label, selected,
                                            px, pw, label_y)
        elif key == "route_opacity":
            self._settings_panel_row_slider(game, uc, key, px, pw, ry, label_y)

    def _settings_panel_row_toggle(self, game, uc, key, label, selected,
                                   px, pw, label_y):
        """设置面板开关行（显示进攻路线 / 显示小地图）：开/关 + ◀▶ 提示。"""
        s = game.settings
        on = bool(s.get(key, True))
        val_color = (uc.SETTINGS_PANEL_VALUE_ON if on
                     else uc.SETTINGS_PANEL_VALUE_OFF)
        val = "开" if on else "关"
        ui.renderer.draw_text(label, px + 28, label_y, uc.SETTINGS_PANEL_ITEM_SIZE,
                  color(*uc.SETTINGS_PANEL_LABEL_COLOR))
        vt = f"◀ {val} ▶" if selected else f"  {val}  "
        vw = ui.renderer.measure_text(vt, uc.SETTINGS_PANEL_ITEM_SIZE)
        ui.renderer.draw_text(vt, px + pw - 40 - vw, label_y,
                  uc.SETTINGS_PANEL_ITEM_SIZE, color(*val_color))

    def _settings_panel_row_slider(self, game, uc, key, px, pw, ry, label_y):
        """设置面板滑块行（路线透明度）：轨道 + 填充 + 旋钮 + 百分比。"""
        s = game.settings
        label = "路线透明度"
        ui.renderer.draw_text(label, px + 28, label_y, uc.SETTINGS_PANEL_ITEM_SIZE,
                  color(*uc.SETTINGS_PANEL_LABEL_COLOR))
        # 滑块（右侧 180px 区域）
        track_x = px + pw - 220
        track_w = 170
        track_y = ry + uc.SETTINGS_PANEL_ROW_H // 2 - 5
        frac = max(0.0, min(1.0, float(s.get(key, 0.4))))
        draw_rect(track_x, track_y, track_w, 10,
                  color(*uc.SETTINGS_PANEL_SLIDER_TRACK))
        fill_w = max(2, int(track_w * frac))
        draw_rect(track_x, track_y, fill_w, 10,
                  color(*uc.SETTINGS_PANEL_SLIDER_FILL))
        knob_x = track_x + fill_w - 5
        draw_rect(knob_x, track_y - 4, 10, 18,
                  color(*uc.SETTINGS_PANEL_SLIDER_KNOB))
        pct = f"{int(round(frac * 100))}%"
        pw_text = ui.renderer.measure_text(pct, uc.SETTINGS_PANEL_ITEM_SIZE)
        ui.renderer.draw_text(pct, track_x + track_w + 8, label_y,
                  uc.SETTINGS_PANEL_ITEM_SIZE,
                  color(*uc.SETTINGS_PANEL_LABEL_COLOR))

    def render_game_over(self, game):
        """渲染游戏结束界面"""
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        uc = ui_config

        set_alpha(uc.GAMEOVER_ALPHA)
        draw_rect(0, 0, screen_w, screen_h, color(0, 0, 0))
        set_alpha(1.0)

        draw_text_centered("GAME OVER", screen_h // 2 - 40, uc.GAMEOVER_TITLE_SIZE, color(*uc.GAMEOVER_TITLE_COLOR))
        draw_text_centered("大本营已被摧毁!", screen_h // 2 - 5, uc.GAMEOVER_SUBTITLE_SIZE, color(*uc.GAMEOVER_SUBTITLE_COLOR))
        draw_text_centered(f"Final Score: {game.score}", screen_h // 2 + 25, uc.GAMEOVER_SCORE_SIZE, color(*uc.GAMEOVER_SCORE_COLOR))
        draw_text_centered(f"Reached Wave: {game.wave}", screen_h // 2 + 55, uc.GAMEOVER_WAVE_SIZE, color(*uc.GAMEOVER_WAVE_COLOR))
        draw_text_centered("Press Enter to restart", screen_h // 2 + 85, uc.GAMEOVER_HINT_SIZE, color(*uc.GAMEOVER_HINT_COLOR))

    def render_save_menu(self, game):
        """渲染存档管理菜单（F8 打开）"""
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()

        # 半透明遮罩
        set_alpha(0.7)
        draw_rect(0, 0, screen_w, screen_h, color(0, 0, 0))
        set_alpha(1.0)

        # 面板
        (panel_w, row_h, row_gap, base_y, panel_h,
         visible_rows, _scroll_max) = game.save_menu_geometry()
        px = (screen_w - panel_w) // 2

        draw_rect(px, base_y - 40, panel_w, panel_h, color(30, 35, 50))
        draw_rect_lines(rect(px, base_y - 40, panel_w, panel_h), 2, color(80, 100, 140))

        # 标题
        draw_text_centered("存档管理", base_y - 20, 22, color(220, 220, 240))

        self._save_menu_rows(game, px, panel_w, base_y, row_h, row_gap, visible_rows)
        self._save_menu_footer(game, px, panel_w, base_y, panel_h, row_h, row_gap,
                               visible_rows)

    def _save_menu_rows(self, game, px, panel_w, base_y, row_h, row_gap, visible_rows):
        """存档菜单行（只画视窗内可见行，滚动跟随 save_menu_scroll）。"""
        # 菜单行（只画视窗内可见行，滚动跟随 save_menu_scroll）
        total = 1 + len(game.save_menu_items)
        for i in range(game.save_menu_scroll,
                       min(total, game.save_menu_scroll + visible_rows)):
            y = base_y + (i - game.save_menu_scroll) * (row_h + row_gap)
            selected = (i == game.save_menu_index)

            if i == 0:
                label = "+ 新建存档"
                desc = "(Enter 保存当前进度)"
            else:
                item = game.save_menu_items[i - 1]
                time_str = save.format_time(item["created_at"])
                size_kb = item["size"] / 1024
                label = f"W{item['wave']}  |  种子 {item['seed']}  |  {time_str}  |  {size_kb:.1f}KB"
                desc = ""

            # 行背景
            row_x = px + 16
            row_w = panel_w - 32
            bg = color(55, 65, 90) if selected else color(40, 45, 60)
            draw_rect(row_x, y, row_w, row_h, bg)
            if selected:
                draw_rect_lines(rect(row_x, y, row_w, row_h), 1, color(100, 150, 200))

            # 文本
            text_color = color(240, 240, 255) if selected else color(180, 185, 200)
            ui.renderer.draw_text(label, row_x + 12, y + 7, 15, text_color)
            if desc:
                ui.renderer.draw_text(desc, row_x + 12 + ui.renderer.measure_text(label, 15) + 8, y + 9, 12,
                          color(130, 135, 150))

    def _save_menu_footer(self, game, px, panel_w, base_y, panel_h, row_h,
                          row_gap, visible_rows):
        """存档菜单删除确认提示 + 错误提示 + 底部按键提示。"""
        # 删除确认提示
        if game.save_menu_confirm_delete:
            confirm_y = base_y + visible_rows * (row_h + row_gap) + 8
            draw_rect(px + 16, confirm_y, panel_w - 32, 28, color(60, 30, 30))
            draw_text_centered("按 Del 确认删除该存档", confirm_y + 4, 14, color(255, 180, 180))

        # 错误提示
        if game.save_menu_error:
            err_y = base_y + visible_rows * (row_h + row_gap) + (40 if game.save_menu_confirm_delete else 12)
            draw_text_centered(f"! {game.save_menu_error}", err_y, 14, color(255, 150, 150))

        # 底部提示
        footer_y = base_y - 40 + panel_h - 28
        draw_text_centered("↑↓ 选择   Enter 新建/载入   Del 删除   Esc/T 返回",
                           footer_y, 13, color(150, 155, 175))
