"""ui/panels_inventory.py - panels_inventory（3.4）。

把 ui/renderer.py 的 UIRenderer panels_inventory 方法原样搬入本模块；经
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
from ui.renderer import _fmt_power, _material_order, _item_label_color, _item_cn, _recipe_cn, _build_item_rows, _storage_tower_source, _storage_inv_source, _processing_tower_source, _processing_inv_source, fit_text, compose_footer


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
                   material_mass_kg, material_count_kg, material_unit_mass_kg,
                   format_mass, format_volume)
from blocks import BLOCK_NAME, get_block_by_name, get_placeable_blocks
import sim.logistics as belts_mod
from sim.logistics import Belt, DXDZ, BRIDGE_LANES
import sim.power as power_mod
from rl_utils import (color, draw_circle_lines_v, draw_circle_v, draw_cube,
                      draw_rect, draw_rect_lines, draw_rect_v, draw_ring_3d,
                      draw_text_centered, rect,
                      set_alpha, vec2, vec3)


class InventoryPanelsUI:
    """UIRenderer panels_inventory。"""
    def __init__(self, entity):
        self._entity = entity

    def craft_hit_action(self, game, mx, my):
        """合成面板鼠标命中：返回 (action_type, target) 或 None。

        布局与 render_craft_panel 完全同构；行数超过数字键(1-9,0)后靠点击补齐。
        """
        uc = ui_config
        sw, sh = rl.GetScreenWidth(), rl.GetScreenHeight()
        pw, ph = uc.CRAFT_PANEL_W, uc.CRAFT_PANEL_H
        px = (sw - pw) // 2
        py = (sh - ph) // 2
        top = py + 50
        bot = py + ph - 32
        mid = pw // 2
        lx = px + 12
        rx = px + mid + 12
        lw = mid - 24           # 左列内容宽度
        rw = pw - mid - 24      # 右列内容宽度
        row_h = uc.CRAFT_PANEL_ITEM_SIZE + 8
        head_h = uc.CRAFT_PANEL_HEADER_SIZE + 8

        # 左列：Processing 配方（每条占 2 行，命中第 1 行）
        hit = self._craft_hit_left(game, mx, my, lx, lw, top, bot, row_h, head_h)
        if hit is not None:
            return hit
        # 右列：Weapons / Tools（各占 1 行）
        return self._craft_hit_right(mx, my, rx, rw, top, bot, row_h, head_h)

    def _craft_hit_left(self, game, mx, my, lx, lw, top, bot, row_h, head_h):
        """合成面板左列命中：Processing 配方行（每条占 2 行，命中第 1 行）。"""
        def in_rect(x, y, w, h):
            return x <= mx <= x + w and y <= my <= y + h

        y = top
        y += head_h  # Materials 标题
        for _mat in MATERIAL_NAMES_CN:
            if y > bot:
                break
            if game.inventory.get_material(_mat) > 0:
                y += row_h
        y += 8
        y += head_h  # Tools: 行
        if y + head_h < bot:
            y += head_h  # Processing: 标题
            for key, _recipe in ui.renderer.PROCESS_RECIPES.items():
                if y + row_h * 2 > bot:
                    break
                if in_rect(lx, y, lw, row_h):
                    return ("process", key)
                y += row_h * 2
        return None

    def _craft_hit_right(self, mx, my, rx, rw, top, bot, row_h, head_h):
        """合成面板右列命中：武器 / 工具合成行（各占 1 行）。"""
        def in_rect(x, y, w, h):
            return x <= mx <= x + w and y <= my <= y + h

        y = top
        y += head_h  # Craft Weapons: 标题
        for _name, _wdef in WEAPON_TYPES.items():
            if y > bot:
                break
            if in_rect(rx, y, rw, row_h):
                return ("weapon", _name)
            y += row_h
        y += 10
        if y + head_h < bot:
            y += head_h  # Craft Tools: 标题
            for tname, _tdef in TOOL_TYPES.items():
                if y > bot:
                    break
                if in_rect(rx, y, rw, row_h):
                    return ("tool", tname)
                y += row_h
        return None

    def render_weapon_panel(self, game):
        """武器库面板：点击选择一把武器用于放置（H 键打开）。"""
        uc = ui_config
        sw, sh = rl.GetScreenWidth(), rl.GetScreenHeight()
        set_alpha(uc.PANEL_BG_ALPHA)
        draw_rect(0, 0, sw, sh, color(*uc.PANEL_OVERLAY_COLOR))
        set_alpha(1.0)
        pw, ph = 400, min(620, sh - 60)
        px = (sw - pw) // 2
        py = (sh - ph) // 2
        draw_rect(px, py, pw, ph, color(35, 40, 55))
        draw_rect_lines(rect(px, py, pw, ph), 2, color(100, 180, 200))
        draw_text_centered("武器库 (ARMORY)", py + 22, 24, color(220, 220, 240))

        y = py + 55
        row_h = 30
        max_w = pw - 24
        for wname, wdef in WEAPON_TYPES.items():
            if y + row_h > py + ph - 10:
                break
            owned = game.inventory.get_weapon(wname)
            missing = [t for t in (wdef.requires_tech or ())
                       if not game.research.has_tech(t)]
            if missing:
                txt = f"  [{wdef.label_cn}]  D{wdef.damage:.0f} R{wdef.range:.1f}  [需科技: {','.join(missing)}]"
                c = color(90, 90, 110)
            elif owned >= 1:
                txt = (f"  [{wdef.label_cn}] x{owned}  D{wdef.damage:.0f} "
                       f"R{wdef.range:.1f} C{wdef.cooldown:.1f}  ${wdef.install_fee}")
                c = color(180, 255, 180)
            else:
                txt = (f"  [{wdef.label_cn}] x0  D{wdef.damage:.0f} "
                       f"R{wdef.range:.1f} C{wdef.cooldown:.1f}  ${wdef.install_fee}")
                c = color(150, 150, 175)
            # 长名/多科技前置单行不截断会画出 400px 面板（history#R32-panel-overflow）
            ui.renderer.draw_text(fit_text(txt, max_w, 14), px + 12, y + 6, 14, c)
            y += row_h
        ui.renderer.draw_text("H / Esc: close   点击选择武器放置", px + 10, py + ph - 26, 13,
                  color(150, 150, 175))

    def weapon_hit_action(self, game, mx, my):
        """武器库面板鼠标命中：返回武器名或 None（布局与 render_weapon_panel 一致）。"""
        uc = ui_config
        sw, sh = rl.GetScreenWidth(), rl.GetScreenHeight()
        pw, ph = 400, min(620, sh - 60)
        px = (sw - pw) // 2
        py = (sh - ph) // 2
        y = py + 55
        row_h = 30
        for wname, _wdef in WEAPON_TYPES.items():
            if y + row_h > py + ph - 10:
                break
            if px + 4 <= mx <= px + pw - 4 and y <= my <= y + row_h:
                return wname
            y += row_h
        return None

    def render_craft_panel(self, game):
        """渲染加工/合成面板"""
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        uc = ui_config

        set_alpha(uc.PANEL_BG_ALPHA)
        draw_rect(0, 0, screen_w, screen_h, color(*uc.PANEL_OVERLAY_COLOR))
        set_alpha(1.0)

        pw, ph = uc.CRAFT_PANEL_W, uc.CRAFT_PANEL_H
        px = (screen_w - pw) // 2
        py = (screen_h - ph) // 2

        draw_rect(px, py, pw, ph, color(*uc.CRAFT_PANEL_BG))
        draw_rect_lines(rect(px, py, pw, ph), 2, color(*uc.CRAFT_PANEL_BORDER))

        draw_text_centered("CRAFT & PROCESS", py + 20, uc.CRAFT_PANEL_TITLE_SIZE, color(*uc.CRAFT_PANEL_TITLE_COLOR))
        ui.renderer.draw_text("B/Esc: close", px + 10, py + ph - 24, uc.CRAFT_PANEL_FOOTER_SIZE, color(*uc.CRAFT_PANEL_FOOTER_COLOR))

        # 双列布局：左列 材料/工具/加工，右列 武器/工具合成
        top = py + 50
        bot = py + ph - 32              # 内容下限（避开底部 footer）
        mid = pw // 2
        lx = px + 12                    # 左列 x
        rx = px + mid + 12              # 右列 x
        row_h = uc.CRAFT_PANEL_ITEM_SIZE + 8      # 行高（随字号缩放）
        head_h = uc.CRAFT_PANEL_HEADER_SIZE + 8   # 标题行高

        # 列分隔线
        draw_rect(px + mid, top - 6, 2, bot - top + 6, color(*uc.CRAFT_PANEL_DIVIDER_COLOR))

        # 每列可用文本宽度（右缘留 6px 进面板内；history#R32-panel-overflow：
        # 工具清单/材料成本/需科技列表原先单行无宽度上限，长列表会把文字画到
        # 面板外、盖在遮罩与世界画面上）。
        lw = mid - 20
        rw = pw - mid - 20
        # ── 左列：材料 / 工具 / 加工 ──
        self._craft_left_column(game, uc, lx, top, bot, row_h, head_h, lw)
        # ── 右列：武器 / 工具合成 ──
        self._craft_right_column(game, uc, rx, top, bot, row_h, head_h, rw)

    def _craft_left_column(self, game, uc, lx, top, bot, row_h, head_h, max_w):
        """合成面板左列：材料清单 + 工具清单，再交由加工区块渲染。"""
        y = top
        ui.renderer.draw_text("Materials:", lx, y, uc.CRAFT_PANEL_HEADER_SIZE, color(*uc.CRAFT_PANEL_HEADER_COLOR))
        y += head_h
        for mat in MATERIAL_NAMES_CN:  # 顺序即 data/recipes.json 中材料的顺序
            if y > bot:
                break
            amt = game.inventory.get_material(mat)
            if amt > 0:
                mc = MATERIAL_COLORS.get(mat, (200, 200, 200))
                cn = MATERIAL_NAMES_CN.get(mat, mat)
                txt = fit_text(f"  {cn}: {format_mass(amt)}", max_w,
                                uc.CRAFT_PANEL_ITEM_SIZE)
                ui.renderer.draw_text(txt, lx, y, uc.CRAFT_PANEL_ITEM_SIZE, color(*mc))
                y += row_h

        y += 8
        if y < bot:
            tool_str = ', '.join(sorted(game.inventory.tools)) if game.inventory.tools else 'None'
            txt = fit_text(f"Tools: {tool_str}", max_w, uc.CRAFT_PANEL_ITEM_SIZE)
            ui.renderer.draw_text(txt, lx, y, uc.CRAFT_PANEL_ITEM_SIZE, color(180, 180, 200))
        y += head_h

        if y + head_h < bot:
            y = self._craft_processing_block(game, uc, lx, y, bot, row_h,
                                             head_h, max_w)

    def _craft_processing_block(self, game, uc, lx, y, bot, row_h, head_h, max_w):
        """合成面板加工区块：逐条加工配方（配方名 + 徒手/工具信息，占 2 行）。"""
        ui.renderer.draw_text("Processing:", lx, y, uc.CRAFT_PANEL_HEADER_SIZE, color(*uc.CRAFT_PANEL_HEADER_COLOR))
        y += head_h
        for recipe in ui.renderer.PROCESS_RECIPES.values():
            if y + row_h * 2 > bot:          # 每条配方占 2 行，放不下就停
                break
            in_mat = recipe["in"]
            out_mat = recipe["out"]
            in_cn = MATERIAL_NAMES_CN.get(in_mat, in_mat)
            out_cn = MATERIAL_NAMES_CN.get(out_mat, out_mat)
            in_amt = game.inventory.get_material(in_mat)
            # 科技前置（data/recipes.json 的 requires_tech）
            missing_tech = [t for t in (recipe.get("requires_tech") or [])
                            if not game.research.has_tech(t)]
            tech_locked = bool(missing_tech)
            in_need = material_unit_mass_kg(in_mat)
            hand_ok = recipe["hand"] > 0 and in_amt + 1e-9 >= in_need
            tool_needed = recipe.get("requires_tool")
            tool_ok = (tool_needed and game.inventory.has_tool(tool_needed)
                       and in_amt + 1e-9 >= in_need)
            hand_out = material_count_kg(out_mat, recipe["hand"])
            tool_out = material_count_kg(out_mat, recipe["tool"])

            # 第 1 行：配方名（有原料则高亮；科技锁定则置灰并标注）
            if tech_locked:
                name_color = uc.CRAFT_PANEL_DISABLED_COLOR
                txt = fit_text(
                    f"  {in_cn} -> {out_cn}  [需科技: {', '.join(missing_tech)}]",
                    max_w, uc.CRAFT_PANEL_ITEM_SIZE)
                ui.renderer.draw_text(txt, lx, y, uc.CRAFT_PANEL_ITEM_SIZE,
                                      color(*name_color))
                y += row_h
                y += row_h  # 锁定配方不再展示产量详情，占 2 行保持对齐
                continue
            name_color = uc.CRAFT_PANEL_HAND_OK_COLOR if in_amt + 1e-9 >= in_need else uc.CRAFT_PANEL_HAND_NA_COLOR
            txt = fit_text(f"  {in_cn} {format_mass(in_need)} -> {out_cn}",
                            max_w, uc.CRAFT_PANEL_ITEM_SIZE)
            ui.renderer.draw_text(txt, lx, y, uc.CRAFT_PANEL_ITEM_SIZE, color(*name_color))
            y += row_h
            # 第 2 行：徒手信息
            if hand_ok:
                txt = fit_text(f"    Hand: →{format_mass(hand_out)} ({recipe['time_hand']}s)",
                                max_w, uc.CRAFT_PANEL_ITEM_SIZE)
                ui.renderer.draw_text(txt, lx, y, uc.CRAFT_PANEL_ITEM_SIZE, color(*uc.CRAFT_PANEL_HAND_OK_COLOR))
            else:
                ui.renderer.draw_text("    Hand: -",
                          lx, y, uc.CRAFT_PANEL_ITEM_SIZE, color(*uc.CRAFT_PANEL_HAND_NA_COLOR))
            # 工具信息（仅 requires_tool 的配方，如炼铁需熔炉）接在同一行右侧
            if tool_needed:
                tdef = TOOL_TYPES.get(tool_needed)
                tlabel = tdef.label_cn if tdef else tool_needed
                if tool_ok:
                    tool_part = f"Tool: →{format_mass(tool_out)} ({recipe['time_tool']}s)"
                    tool_c = uc.CRAFT_PANEL_TOOL_OK_COLOR
                else:
                    tool_part = f"Tool: need {tlabel}"
                    tool_c = uc.CRAFT_PANEL_TOOL_NEED_COLOR
                tool_part = fit_text(tool_part, max_w - 190,
                                      uc.CRAFT_PANEL_ITEM_SIZE)
                ui.renderer.draw_text(tool_part, lx + 190, y, uc.CRAFT_PANEL_ITEM_SIZE, color(*tool_c))
            y += row_h
        return y

    def _craft_right_column(self, game, uc, rx, top, bot, row_h, head_h, max_w):
        """合成面板右列：武器合成 + 工具合成清单。"""
        y = top
        ui.renderer.draw_text("Craft Weapons:", rx, y, uc.CRAFT_PANEL_HEADER_SIZE, color(*uc.CRAFT_PANEL_HEADER_COLOR))
        y += head_h
        for wname, wdef in WEAPON_TYPES.items():
            if y > bot:
                break
            owned = game.inventory.get_weapon(wname)
            missing_tech = [t for t in (wdef.requires_tech or ())
                            if not game.research.has_tech(t)]
            recipe_str = " + ".join(
                f"{MATERIAL_NAMES_CN.get(m, m)} {format_mass(material_count_kg(m, a))}"
                for m, a in wdef.recipe.items())
            if missing_tech:
                txt = fit_text(
                    f"  [{wdef.label_cn}] x{owned}  [需科技: {', '.join(missing_tech)}]",
                    max_w, uc.CRAFT_PANEL_ITEM_SIZE)
                ui.renderer.draw_text(txt, rx, y, uc.CRAFT_PANEL_ITEM_SIZE,
                                      color(*uc.CRAFT_PANEL_DISABLED_COLOR))
            elif can_craft_weapon(wname, game.inventory):
                txt = fit_text(
                    f"  [{wdef.label_cn}] x{owned}  {recipe_str}  [Craft]",
                    max_w, uc.CRAFT_PANEL_ITEM_SIZE)
                ui.renderer.draw_text(txt, rx, y, uc.CRAFT_PANEL_ITEM_SIZE,
                                      color(*uc.CRAFT_PANEL_TOOL_OK_COLOR))
            else:
                txt = fit_text(f"  [{wdef.label_cn}] x{owned}  {recipe_str}",
                                max_w, uc.CRAFT_PANEL_ITEM_SIZE)
                ui.renderer.draw_text(txt, rx, y, uc.CRAFT_PANEL_ITEM_SIZE,
                                      color(*uc.CRAFT_PANEL_DISABLED_COLOR))
            y += row_h

        y += 10
        if y + head_h < bot:
            ui.renderer.draw_text("Craft Tools:", rx, y, uc.CRAFT_PANEL_HEADER_SIZE, color(*uc.CRAFT_PANEL_HEADER_COLOR))
            y += head_h
            for tname, tdef in TOOL_TYPES.items():
                if y > bot:
                    break
                owned = "yes" if tname in game.inventory.tools else "no"
                missing_tech = [t for t in (tdef.requires_tech or ())
                                if not game.research.has_tech(t)]
                recipe_str = " + ".join(
                    f"{MATERIAL_NAMES_CN.get(m, m)} {format_mass(material_count_kg(m, a))}"
                    for m, a in tdef.recipe.items())
                if missing_tech:
                    txt = fit_text(
                        f"  [{tdef.label_cn}] {owned}  [需科技: {', '.join(missing_tech)}]",
                        max_w, uc.CRAFT_PANEL_ITEM_SIZE)
                    ui.renderer.draw_text(txt, rx, y, uc.CRAFT_PANEL_ITEM_SIZE,
                                          color(*uc.CRAFT_PANEL_DISABLED_COLOR))
                elif can_craft_tool(tname, game.inventory):
                    txt = fit_text(
                        f"  [{tdef.label_cn}] {owned}  {recipe_str}  [Craft]",
                        max_w, uc.CRAFT_PANEL_ITEM_SIZE)
                    ui.renderer.draw_text(txt, rx, y, uc.CRAFT_PANEL_ITEM_SIZE,
                                          color(*uc.CRAFT_PANEL_TOOL_OK_COLOR))
                else:
                    txt = fit_text(f"  [{tdef.label_cn}] {owned}  {recipe_str}",
                                    max_w, uc.CRAFT_PANEL_ITEM_SIZE)
                    ui.renderer.draw_text(txt, rx, y, uc.CRAFT_PANEL_ITEM_SIZE,
                                          color(*uc.CRAFT_PANEL_DISABLED_COLOR))
                y += row_h

    def _storage_rows(self, game, uc):
        """仓储面板行布局：render 与 hit-test 共用，保证两处布局一致。

        返回 (px, py, pw, ph, top, bot, mid, row_h, head_h, rows)；
        rows 每项: (side, kind, name, count, label, label_color, x, y, w, h)，
        kind/name 为 None 的行是段标题或空占位，不可点击。
        """
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        pw, ph = uc.STORAGE_PANEL_W, uc.STORAGE_PANEL_H
        px = (screen_w - pw) // 2
        py = (screen_h - ph) // 2
        row_h = uc.STORAGE_PANEL_ITEM_SIZE + 8
        head_h = uc.STORAGE_PANEL_HEADER_SIZE + 8
        top = py + 94
        bot = py + ph - 100   # 底部预留传送带输出勾选带
        mid = pw // 2

        scroll = self._panel_scroll(game, "storage_panel_scroll")
        left_rows, left_max = _build_item_rows(
            "left", lambda k: _storage_tower_source(game, k), "（塔内空空如也）",
            uc.STORAGE_PANEL_HEADER_COLOR, uc.STORAGE_PANEL_NA_COLOR,
            px, mid, top, bot, row_h, head_h, (), scroll=scroll)
        right_rows, right_max = _build_item_rows(
            "right", lambda k: _storage_inv_source(game, k), "（背包没有可存物品）",
            uc.STORAGE_PANEL_HEADER_COLOR, uc.STORAGE_PANEL_NA_COLOR,
            px, mid, top, bot, row_h, head_h, (), scroll=scroll)
        return (px, py, pw, ph, top, bot, mid, row_h, head_h,
                left_rows + right_rows, max(left_max, right_max))

    @staticmethod
    def _panel_scroll(game, attr):
        """读面板滚动行数（UiState 字段；缺失/非法值按 0）。

        真实夹取在 _build_item_rows 内按可见容量做；这里只把外部写坏的
        负值/非数值归一，保证 render 与 hit 拿到同一个偏移。
        """
        try:
            return max(0, int(getattr(game.ui, attr, 0) or 0))
        except (AttributeError, TypeError, ValueError):
            return 0

    def storage_scroll_limit(self, game):
        """仓储面板最大滚动行数（滚轮夹取用；render/hit 同源布局）。"""
        return self._storage_rows(game, ui_config)[-1]

    def processing_scroll_limit(self, game):
        """加工面板最大滚动行数（滚轮夹取用；render/hit 同源布局）。"""
        return self._processing_rows(game, ui_config)[-1]

    def render_storage_panel(self, game):
        """渲染仓储塔操作窗口（左列塔内取出 / 右列背包存入）"""
        uc = ui_config
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()

        set_alpha(uc.PANEL_BG_ALPHA)
        draw_rect(0, 0, screen_w, screen_h, color(*uc.PANEL_OVERLAY_COLOR))
        set_alpha(1.0)

        px, py, pw, ph, top, bot, mid, row_h, head_h, rows, max_scroll = \
            self._storage_rows(game, uc)

        draw_rect(px, py, pw, ph, color(*uc.STORAGE_PANEL_BG))
        draw_rect_lines(rect(px, py, pw, ph), 2, color(*uc.STORAGE_PANEL_BORDER))

        tower = game.storage_tower
        self._storage_panel_header(game, uc, tower, px, py, pw)
        self._storage_panel_columns(game, uc, px, py, top, bot, mid, rows)
        self._storage_panel_export_band(game, uc, tower)

        # 关窗键 Esc/J（原 V→J，V 让给相机 2D/3D；见 input._handle_storage_panel_input）
        # 口径（history#R34-wording）：材料左键 = 1 个「参考件」的质量
        # （石料 2.5t / 矿石 3kg，见 panels._storage_deposit），不是 1 件物品；
        # 武器/工具才是 1 件。原"1 个"让玩家以为只搬一件，实际搬走 2.5 吨。
        # 列表超出可见行时 Footer 追加"滚轮翻页"提示（否则玩家不知道还能翻）。
        # 关窗键必须始终可见，故用 compose_footer（放不下先丢可选片段）。
        parts = ["左键 存/取 1 份（材料=1参考件）", "右键 全部"]
        if max_scroll > 0:
            parts.append("滚轮翻页")
        footer = compose_footer(
            f"{ui_config.KEY_STORAGE_CLOSE}/Esc 关闭", parts,
            pw - 20, uc.STORAGE_PANEL_FOOTER_SIZE)
        ui.renderer.draw_text(
                  footer,
                  px + 10, py + ph - 24, uc.STORAGE_PANEL_FOOTER_SIZE,
                  color(*uc.STORAGE_PANEL_FOOTER_COLOR))

    def _storage_panel_header(self, game, uc, tower, px, py, pw):
        """仓储面板标题 + 容量条（含研究塔学识 / 开采塔足迹状态标注）。"""
        # 容量条（进度条样式：绿 → 黄 → 红）
        # 面板标题：用塔类型显示名（仓储塔/研究塔等共用本窗口）
        title_cn = "仓储塔"
        if tower is not None:
            title_cn = getattr(tower.type_def, "name_cn", "仓储塔")
        draw_text_centered(f"STORAGE  {title_cn}", py + 18,
                           uc.STORAGE_PANEL_TITLE_SIZE,
                           color(*uc.STORAGE_PANEL_TITLE_COLOR))

        # 容量条（进度条样式：绿 → 黄 → 红）
        used = tower.storage_used() if tower else 0
        cap = tower.storage_capacity if tower else 0
        bar_x, bar_y, bar_w, bar_h = px + 14, py + 48, pw - 28, 16
        draw_rect(bar_x, bar_y, bar_w, bar_h, color(*uc.STORAGE_CAP_BG))
        ratio = (used / cap) if cap > 0 else 0.0
        if ratio >= 1.0:
            fg = uc.STORAGE_CAP_FG_FULL
        elif ratio >= 0.75:
            fg = uc.STORAGE_CAP_FG_WARN
        else:
            fg = uc.STORAGE_CAP_FG_OK
        draw_rect(bar_x + 1, bar_y + 1,
                  max(1, int((bar_w - 2) * ratio)), bar_h - 2, color(*fg))
        draw_rect_lines(rect(bar_x, bar_y, bar_w, bar_h), 1, color(140, 120, 90))
        cap_txt = f"{used:.2f}/{cap:.2f} m³"
        cap_w = ui.renderer.measure_text(cap_txt, 12)
        ui.renderer.draw_text(cap_txt, bar_x + bar_w - cap_w - 4,
                  bar_y + 2, 12, color(230, 230, 220))
        # 塔型旁注（研究塔学识 / 开采塔足迹状态）：原先从 bar_x+bar_w+12 起画
        # ——起点已越过面板右边框（面板右缘 = px+pw，旁注起点 = px+pw-2），
        # 文字画在遮罩/世界画面上（history#F4b-panels-01）。改为画在容量条
        # 内部、容量读数左侧，并按可用宽度截断：任何塔型都不越出面板。
        annotation, ann_color = self._storage_header_annotation(tower)
        if annotation:
            avail = bar_w - cap_w - 16     # 与右侧读数之间留 8px
            annotation = fit_text(annotation, avail, 12)
            if annotation:
                ui.renderer.draw_text(annotation, bar_x + 6, bar_y + 2, 12,
                                      color(*ann_color))

    @staticmethod
    def _storage_header_annotation(tower):
        """容量条内的塔型旁注（文本, 颜色）；无旁注返回 (None, None)。

        研究塔学识是"点数"（基础 + (等级-1)×RESEARCH_ATTR_PER_LEVEL），不是
        等级，故文案不带 "Lv"（history#R26 观察项）。
        """
        if tower is not None and getattr(tower, "is_research", False):
            return f"学识 {tower.research_attribute()}", (200, 180, 255)
        if tower is not None and getattr(tower, "is_mining", False):
            _fp = getattr(tower, "footprint", (3, 3))
            _tier, _spd = tower.mining_tool_stats()
            _tool = f"工具档{_tier}" if _tier else "无工具"
            _reason = getattr(tower, "mining_reason", None) or "运行中"
            _mines = len(tower.mine_shaft)
            return (f"{_fp[0]}×{_fp[1]} {_tool} {_mines}井 {_reason}",
                    (180, 230, 170))
        return None, None

    def _storage_panel_columns(self, game, uc, px, py, top, bot, mid, rows):
        """仓储面板双栏列标题 + 分隔线 + 物品行（可点击行加深底色）。"""
        # 列标题与分隔线
        ui.renderer.draw_text("塔内仓储（点击取出）", px + 14, py + 72,
                  uc.STORAGE_PANEL_HEADER_SIZE,
                  color(*uc.STORAGE_PANEL_HEADER_COLOR))
        ui.renderer.draw_text("背包（点击存入）", px + mid + 14, py + 72,
                  uc.STORAGE_PANEL_HEADER_SIZE,
                  color(*uc.STORAGE_PANEL_HEADER_COLOR))
        draw_rect(px + mid, top - 8, 2, bot - top + 14,
                  color(*uc.STORAGE_PANEL_DIVIDER_COLOR))

        # 物品行（可点击行加深底色，便于识别点击区域）
        for side, kind, _name, _count, label, lc, x, y, w, h in rows:
            if kind is not None:
                draw_rect(x - 4, y - 1, w + 8, h - 4, color(*uc.STORAGE_ROW_BG))
            ui.renderer.draw_text(label, x, y, uc.STORAGE_PANEL_ITEM_SIZE, color(*lc))

    def _storage_panel_export_band(self, game, uc, tower):
        """仓储面板底部"传送带输出"勾选带绘制。"""
        # 传送带输出勾选带（仓储塔手工配置：勾选的材料才会输出到传送带）
        ex = self._storage_export_band(game, uc)
        bx, by, bw, bh, chips = ex
        draw_rect(bx, by, bw, bh, color(48, 42, 34))
        draw_rect_lines(rect(bx, by, bw, bh), 1, color(120, 100, 70))
        ui.renderer.draw_text("传送带输出（点选材料勾选/取消；默认不输出）",
                  bx + 2, by + 2, uc.STORAGE_PANEL_HEADER_SIZE,
                  color(*uc.STORAGE_PANEL_HEADER_COLOR))
        for name, cx, cy, cw, ch in chips:
            on = name in (tower.belt_export if tower else set())
            bg = uc.TOWER_BAR_SELECTED_BG if on else uc.TOWER_BAR_SEG_BG
            draw_rect(cx, cy, cw, ch, color(*bg))
            cn = MATERIAL_NAMES_CN.get(name, name)
            ui.renderer.draw_text(f"[{'✓' if on else ' '}]{cn}", cx + 4, cy + 3,
                      uc.STORAGE_PANEL_ITEM_SIZE,
                      color(*uc.STORAGE_PANEL_OK_COLOR if on else uc.HUD_TEXT_TOOL))

    def storage_panel_rect(self, game):
        """仓储面板屏幕矩形 (px, py, pw, ph)，供点击面板外关窗判定。"""
        pw = ui_config.STORAGE_PANEL_W
        ph = ui_config.STORAGE_PANEL_H
        return ((rl.GetScreenWidth() - pw) // 2,
                (rl.GetScreenHeight() - ph) // 2, pw, ph)

    def _storage_export_band(self, game, uc):
        """仓储面板底部"传送带输出"勾选带几何（render 与 hit-test 共用）。

        返回 (x, y, w, h, chips)；chips = [(name, cx, cy, cw, ch), ...]。
        """
        pw, ph = uc.STORAGE_PANEL_W, uc.STORAGE_PANEL_H
        px = (rl.GetScreenWidth() - pw) // 2
        py = (rl.GetScreenHeight() - ph) // 2
        x, y = px + 14, py + ph - 90
        w, h = pw - 28, 58
        tower = game.storage_tower
        mats = dict(tower.storage["materials"]) if tower else {}
        chips = []
        cx = x
        for name in MATERIAL_NAMES_CN:
            if name not in mats:
                continue
            cn = MATERIAL_NAMES_CN.get(name, name)
            # 芯片宽度取"已勾选/未勾选"两种文案的较大者（history#R30-export-chip）：
            # ✓ 与空格的字宽不同，若按当前状态量宽，每次勾选都会让后面所有芯片
            # 右移、末尾芯片被挤出勾选带——已勾选的那一类再也点不到（关不掉）。
            # 固定宽度后布局与勾选状态无关，只有"塔内是否有该材料"会改变布局。
            cw = max(
                ui.renderer.measure_text(f"[✓]{cn}", uc.STORAGE_PANEL_ITEM_SIZE),
                ui.renderer.measure_text(f"[ ]{cn}", uc.STORAGE_PANEL_ITEM_SIZE),
            ) + 10
            if cx + cw > x + w:
                break
            chips.append((name, cx, y + 20, cw, 18))
            cx += cw + 6
        return (x, y, w, h, chips)

    def storage_hit_action(self, game, mx, my):
        """仓储面板鼠标命中：返回 ("withdraw"/"deposit", kind, name) 或
        ("belt_export", "materials", name) 或 None。

        布局与 render_storage_panel 共用 _storage_rows，天然一致。
        存/取数量由调用方按鼠标键位决定：左键 1 份（材料 = 1 个参考件质量，
        武器/工具 1 件），右键整类全部。
        """
        uc = ui_config
        # 传送带输出勾选带优先（点在 chips 上即勾选/取消）
        _, _, _, _, chips = self._storage_export_band(game, uc)
        for name, cx, cy, cw, ch in chips:
            if cx <= mx <= cx + cw and cy <= my <= cy + ch:
                return ("belt_export", "materials", name)
        _, _, _, _, _, _, _, _, _, rows, _max_scroll = self._storage_rows(game, uc)
        for side, kind, name, _count, _label, _lc, x, y, w, h in rows:
            if kind is None:
                continue
            if x - 4 <= mx <= x + w + 4 and y - 1 <= my <= y + h - 5:
                action = "withdraw" if side == "left" else "deposit"
                return (action, kind, name)
        return None

    def _processing_rows(self, game, uc):
        """加工面板行布局：render 与 hit-test 共用，保证两处布局一致。

        返回 (px, py, pw, ph, top, bot, mid, row_h, head_h, rows)。
        rows 每项: (side, kind, name, count, label, label_color, x, y, w, h, rkey)
          side="left"/"right"        双栏物品行（塔内取出 / 背包存入）
          side="mid", kind="tools"   工具架行（点击取下工具；name=工具名）
          side="mid", kind="recipe"  手动配方行（点选/再点取消；name=配方key）
        kind/name 为 None 的行是段标题或空占位，不可点击；rkey 供渲染进度条。
        """
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        pw, ph = uc.PROCESSING_PANEL_W, uc.PROCESSING_PANEL_H
        px = (screen_w - pw) // 2
        py = (screen_h - ph) // 2
        row_h = uc.PROCESSING_PANEL_ITEM_SIZE + 8
        head_h = uc.PROCESSING_PANEL_HEADER_SIZE + 8
        bot = py + ph - 34
        mid = pw // 2

        tower = game.processing_tower
        recipes = ui.renderer.PROCESS_RECIPES

        # 工具 → 配方 key：先按 applies 反查（增益与必需工具都算，与加工塔
        # 自动线口径一致——石锯→木材→木板、块炼炉→铁矿→铁块、核精炼→铀矿→
        # 核燃料 等），采掘工具（石镐/铁镐/凿岩机）applies=None 自然无配方。
        tool_recipe = {}
        for _tn, _td in TOOL_TYPES.items():
            if _td.applies and _td.applies in recipes:
                tool_recipe[_tn] = _td.applies

        rows = []
        x_mid = px + 14
        w_mid = pw - 28
        y = py + 72

        y = self._processing_tool_rows(game, uc, rows, tower, recipes,
                                       tool_recipe, x_mid, w_mid, y, row_h, head_h)
        y = self._processing_recipe_rows(game, uc, rows, tower, recipes,
                                         x_mid, w_mid, y, row_h, head_h)
        top, max_scroll = self._processing_item_rows(
            game, uc, rows, tower, px, mid, y, bot, row_h, head_h)
        return (px, py, pw, ph, top, bot, mid, row_h, head_h, rows, max_scroll)

    def _processing_tool_rows(self, game, uc, rows, tower, recipes,
                              tool_recipe, x_mid, w_mid, y, row_h, head_h):
        """加工面板工具架区块：已装配工具逐行显示对应配方及运行状态。"""
        # ── 工具架 · 自动加工 ──
        rows.append((None, None, None, 0, "工具架 · 自动加工（点击行取下工具）",
                     uc.PROCESSING_PANEL_HEADER_COLOR, x_mid, y, w_mid, head_h, None))
        y += head_h
        tools = sorted(tower.processing["tools"]) if tower else []
        if not tools:
            rows.append((None, None, None, 0,
                         "（未装配工具 — 放入工具即启用其配方自动加工）",
                         uc.PROCESSING_PANEL_NA_COLOR, x_mid, y, w_mid, row_h, None))
            y += row_h
        for t in tools:
            tdef = TOOL_TYPES.get(t)
            tcn = tdef.label_cn if tdef else t
            rkey = tool_recipe.get(t)
            if rkey is None:
                label = f"[{tcn}]  （无对应配方）"
                lc = uc.PROCESSING_PANEL_NA_COLOR
            else:
                rec = recipes[rkey]
                job = tower.process_jobs.get(rkey)
                dur = tower.process_duration(rkey)
                if job is None:
                    reason = tower.process_block_reason(rkey)
                    if reason == "input":
                        lc = uc.PROCESSING_STATUS_BLOCK_COLOR
                        label = f"[{tcn}] ▶ {_recipe_cn(rec)}  — 缺原料"
                    elif reason == "space":
                        lc = uc.PROCESSING_STATUS_BLOCK_COLOR
                        label = f"[{tcn}] ▶ {_recipe_cn(rec)}  — 产物仓容不足"
                    else:
                        lc = uc.PROCESSING_STATUS_IDLE_COLOR
                        label = f"[{tcn}] ▶ {_recipe_cn(rec)}  — 待开工"
                elif job >= dur:
                    lc = uc.PROCESSING_STATUS_BLOCK_COLOR
                    label = f"[{tcn}] ▶ {_recipe_cn(rec)}  — 完成，等待产出仓容"
                else:
                    lc = uc.PROCESSING_STATUS_RUN_COLOR
                    label = f"[{tcn}] ▶ {_recipe_cn(rec)}  {job:.1f}/{dur:.1f}s"
            rows.append(("mid", "tools", t, 1, label, lc, x_mid, y, w_mid, row_h, rkey))
            y += row_h
        return y

    def _processing_recipe_rows(self, game, uc, rows, tower, recipes,
                                x_mid, w_mid, y, row_h, head_h):
        """加工面板手动配方区块：无需工具的配方逐行显示可选/运行状态。"""
        # ── 手动配方 ──
        rows.append((None, None, None, 0, "手动配方（点击选择开工 · 再点一次停机）",
                     uc.PROCESSING_PANEL_HEADER_COLOR, x_mid, y, w_mid, head_h, None))
        y += head_h
        free_recipes = [(rk, rec) for rk, rec in recipes.items()
                        if not rec.get("requires_tool")]
        if not free_recipes:
            rows.append((None, None, None, 0, "（没有可手动选择的配方）",
                         uc.PROCESSING_PANEL_NA_COLOR, x_mid, y, w_mid, row_h, None))
            y += row_h
        for rkey, rec in free_recipes:
            locked = not all(game.research.has_tech(t) for t in rec.get("requires_tech", []))
            selected = tower.manual_recipe == rkey
            job = tower.process_jobs.get(rkey)
            dur = tower.process_duration(rkey)
            _out_fn = getattr(tower, "process_yield_kg", None)
            if _out_fn is not None:
                out_kg = _out_fn(rkey)
            else:  # 轻量桩/旧对象兼容：件数 × 参考件质量
                out_kg = material_count_kg(rec["out"], tower.process_yield(rkey))
            out_txt = format_mass(out_kg)
            if locked:
                lc = uc.PROCESSING_PANEL_NA_COLOR
                label = f"　{_recipe_cn(rec)}  （科技未解锁）"
            elif job is not None:
                lc = uc.PROCESSING_STATUS_RUN_COLOR
                if job >= dur:
                    lc = uc.PROCESSING_STATUS_BLOCK_COLOR
                    label = f"▶ {_recipe_cn(rec)} →{out_txt}  — 完成，等待产出仓容"
                else:
                    label = f"▶ {_recipe_cn(rec)} →{out_txt}  {job:.1f}/{dur:.1f}s"
            elif selected:
                reason = tower.process_block_reason(rkey)
                if reason == "input":
                    lc = uc.PROCESSING_STATUS_BLOCK_COLOR
                    label = f"▶ {_recipe_cn(rec)} →{out_txt}  — 缺原料"
                elif reason == "space":
                    lc = uc.PROCESSING_STATUS_BLOCK_COLOR
                    label = f"▶ {_recipe_cn(rec)} →{out_txt}  — 产物仓容不足"
                else:
                    lc = uc.PROCESSING_STATUS_RUN_COLOR
                    label = f"▶ {_recipe_cn(rec)} →{out_txt}  — 待开工"
            else:
                lc = uc.PROCESSING_PANEL_OK_COLOR
                label = f"　{_recipe_cn(rec)} →{out_txt} ({dur:.1f}s)"
            rows.append(("mid", "recipe", rkey, 1, label, lc,
                         x_mid, y, w_mid, row_h, rkey))
            y += row_h
        return y

    def _processing_item_rows(self, game, uc, rows, tower, px, mid,
                              y, bot, row_h, head_h):
        """加工面板双栏物品区块：列标题并入 rows，再展开塔内/背包物品行。"""
        # ── 双栏物品（列标题并入 rows，不可点击） ──
        col_hdr_y = y
        rows.append((None, None, None, 0, "塔内物品（点击取出）",
                     uc.PROCESSING_PANEL_HEADER_COLOR,
                     px + 14, col_hdr_y, mid - 28, head_h, None))
        rows.append((None, None, None, 0, "背包（点击存入）",
                     uc.PROCESSING_PANEL_HEADER_COLOR,
                     px + mid + 14, col_hdr_y, mid - 28, head_h, None))
        top = col_hdr_y + head_h

        scroll = self._panel_scroll(game, "processing_panel_scroll")
        left_rows, left_max = _build_item_rows(
            "left", lambda k: _processing_tower_source(game, k), "（塔内空空如也）",
            uc.PROCESSING_PANEL_HEADER_COLOR, uc.PROCESSING_PANEL_NA_COLOR,
            px, mid, top, bot, row_h, head_h, (None,), scroll=scroll)
        right_rows, right_max = _build_item_rows(
            "right", lambda k: _processing_inv_source(game, k), "（背包没有可存物品）",
            uc.PROCESSING_PANEL_HEADER_COLOR, uc.PROCESSING_PANEL_NA_COLOR,
            px, mid, top, bot, row_h, head_h, (None,), scroll=scroll)
        rows += left_rows + right_rows
        return top, max(left_max, right_max)

    def render_processing_panel(self, game):
        """渲染加工塔操作窗口（工具架/手动配方 + 左列塔内取出 / 右列背包存入）"""
        uc = ui_config
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()

        set_alpha(uc.PANEL_BG_ALPHA)
        draw_rect(0, 0, screen_w, screen_h, color(*uc.PANEL_OVERLAY_COLOR))
        set_alpha(1.0)

        px, py, pw, ph, top, bot, mid, row_h, head_h, rows, max_scroll = \
            self._processing_rows(game, uc)

        draw_rect(px, py, pw, ph, color(*uc.PROCESSING_PANEL_BG))
        draw_rect_lines(rect(px, py, pw, ph), 2,
                        color(*uc.PROCESSING_PANEL_BORDER))

        tower = game.processing_tower
        self._processing_panel_header(game, uc, tower, px, py, pw)

        # 双栏分隔线
        draw_rect(px + mid, top - 8, 2, bot - top + 14,
                  color(*uc.PROCESSING_PANEL_DIVIDER_COLOR))

        self._processing_panel_rows(game, uc, tower, rows)

        # 关窗键 Esc/G（原 E→G，E 让给相机偏航；见 input._handle_processing_panel_input）
        # 口径同仓储面板：材料左键 = 1 个参考件质量，不是 1 件物品。
        parts = ["左键 存/取/选 1 份（材料=1参考件）", "右键 全部", "点配方选择"]
        if max_scroll > 0:
            parts.append("滚轮翻页")
        footer = compose_footer(
            f"{ui_config.KEY_PROCESSING_CLOSE}/Esc 关闭", parts,
            pw - 20, uc.PROCESSING_PANEL_FOOTER_SIZE)
        ui.renderer.draw_text(
                  footer,
                  px + 10, py + ph - 24, uc.PROCESSING_PANEL_FOOTER_SIZE,
                  color(*uc.PROCESSING_PANEL_FOOTER_COLOR))

    def _processing_panel_header(self, game, uc, tower, px, py, pw):
        """加工面板标题 + 容量条（进度条样式：绿 → 黄 → 红）。"""
        draw_text_centered("PROCESSING  加工塔", py + 18,
                           uc.PROCESSING_PANEL_TITLE_SIZE,
                           color(*uc.PROCESSING_PANEL_TITLE_COLOR))

        # 容量条（进度条样式：绿 → 黄 → 红）
        used = tower.processing_used() if tower else 0
        cap = tower.processing_capacity if tower else 0
        bar_x, bar_y, bar_w, bar_h = px + 14, py + 48, pw - 28, 16
        draw_rect(bar_x, bar_y, bar_w, bar_h, color(*uc.PROCESSING_CAP_BG))
        ratio = (used / cap) if cap > 0 else 0.0
        if ratio >= 1.0:
            fg = uc.PROCESSING_CAP_FG_FULL
        elif ratio >= 0.75:
            fg = uc.PROCESSING_CAP_FG_WARN
        else:
            fg = uc.PROCESSING_CAP_FG_OK
        draw_rect(bar_x + 1, bar_y + 1,
                  max(1, int((bar_w - 2) * ratio)), bar_h - 2, color(*fg))
        draw_rect_lines(rect(bar_x, bar_y, bar_w, bar_h), 1, color(140, 110, 90))
        cap_txt = f"{used:.2f}/{cap:.2f} m³"
        ui.renderer.draw_text(cap_txt, bar_x + bar_w - ui.renderer.measure_text(cap_txt, 12) - 4,
                  bar_y + 2, 12, color(230, 230, 220))

    def _processing_panel_rows(self, game, uc, tower, rows):
        """加工面板行渲染：可点击行加深底色；在制任务行高亮并画进度条。"""
        for side, kind, name, _count, label, lc, x, y, w, h, rkey in rows:
            clickable = kind is not None
            active = (rkey is not None and tower is not None
                      and rkey in tower.process_jobs)
            if active:
                draw_rect(x - 4, y - 1, w + 8, h - 4,
                          color(*uc.PROCESSING_ROW_BG_ACTIVE))
            elif clickable:
                draw_rect(x - 4, y - 1, w + 8, h - 4,
                          color(*uc.PROCESSING_ROW_BG))
            ui.renderer.draw_text(label, x, y, uc.PROCESSING_PANEL_ITEM_SIZE, color(*lc))
            if active and rkey is not None and tower is not None:
                job = tower.process_jobs[rkey]
                dur = tower.process_duration(rkey)
                ratio = (job / dur) if dur > 0 else 1.0
                bw, bh = 120, 8
                bx, by = x + w - bw - 4, y + 6
                draw_rect(bx, by, bw, bh, color(*uc.PROCESSING_PROGRESS_BG))
                draw_rect(bx, by, max(1, int(bw * min(1.0, ratio))), bh,
                          color(*uc.PROCESSING_PROGRESS_FG))

    def processing_panel_rect(self, game):
        """加工面板屏幕矩形 (px, py, pw, ph)，供点击面板外关窗判定。"""
        pw = ui_config.PROCESSING_PANEL_W
        ph = ui_config.PROCESSING_PANEL_H
        return ((rl.GetScreenWidth() - pw) // 2,
                (rl.GetScreenHeight() - ph) // 2, pw, ph)

    def processing_hit_action(self, game, mx, my):
        """加工面板鼠标命中：返回 (action, kind, name) 或 None。

        action ∈ "withdraw"/"deposit"/"select_recipe"；布局与
        render_processing_panel 共用 _processing_rows，天然一致。
        存/取数量由调用方按鼠标键位决定：左键 1 份（材料 = 1 个参考件质量，
        武器/工具 1 件），右键整类全部。
        """
        uc = ui_config
        _, _, _, _, _, _, _, _, _, rows, _max_scroll = self._processing_rows(game, uc)
        for side, kind, name, _count, _label, _lc, x, y, w, h, _rkey in rows:
            if kind is None:
                continue
            if x - 4 <= mx <= x + w + 4 and y - 1 <= my <= y + h - 5:
                if side == "left":
                    return ("withdraw", kind, name)
                if side == "right":
                    return ("deposit", kind, name)
                if kind == "tools":
                    return ("withdraw", "tools", name)
                return ("select_recipe", "recipe", name)
        return None
