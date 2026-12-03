"""ui/hud.py - hud（3.4）。

把 ui/renderer.py（7.4.3 迁 ui/renderer.py）的 UIRenderer hud 方法原样
搬入本模块；7.4.2 起显式持有 ui（self._entity.X 即 UIRenderer 属性）。
"""

import math
import config
import gamedata
import raylib as rl
import ui_config
import ui.renderer
from sim.power import battery_charge_frac
from items import MATERIAL_NAMES_CN, PROCESS_RECIPES, WEAPON_TYPES, TOOL_TYPES
from rl_utils import measure_text, draw_rect
from ui.renderer import _fmt_power, _material_order, _item_label_color, _item_cn, _recipe_cn, _build_item_rows, _storage_tower_source, _storage_inv_source, _processing_tower_source, _processing_inv_source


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


# 材料栏绘制顺序：核心 8 类优先（保持既有布局），其余材料按 data 顺序补齐。
# history#R27-material-bar：原代码硬编码这 8 类，而 data/recipes.json 有 21 类
# ——铜矿石/粗铜/青铜/煤/铀矿石/核燃料/绳索/胶黏剂/骨器/铁块/兽皮/油脂/兽骨
# 入包后在常驻 HUD 材料栏上完全不可见（要点 B 面板才知道挖到没有）。
_HUD_CORE_MATERIALS = ("dirt", "wood", "stone", "sand", "iron_ore",
                       "plank", "cobble", "iron_ingot")
_HUD_MATERIAL_ORDER = tuple(
    [m for m in _HUD_CORE_MATERIALS if m in MATERIAL_NAMES_CN]
    + [m for m in MATERIAL_NAMES_CN if m not in _HUD_CORE_MATERIALS])


def _fit_hint(text, max_w, font_size, sep=" | "):
    """把 "a | b | c" 形式的提示按分隔符截到 max_w，超出以 "…" 结尾。

    只在窄窗口触发（1280 默认宽度下所有提示原样返回，无行为变化）；
    截断落在分隔符边界，避免把一条说明从中间切断（history#R22-hud720）。
    """
    if ui.renderer.measure_text(text, font_size) <= max_w:
        return text
    parts = text.split(sep)
    out = ""
    for part in parts:
        cand = part if not out else out + sep + part
        if ui.renderer.measure_text(cand + "…", font_size) <= max_w:
            out = cand
        else:
            break
    if not out:  # 单个片段就超宽：按字符硬截
        out = text
        while out and ui.renderer.measure_text(out + "…", font_size) > max_w:
            out = out[:-1]
    return out + "…"


def _current_speed_label(game):
    """当前倍速档标签（"2x"）。只读 GameView.SURFACE 内的 speed_index，
    不读 time_scale（UI 表面白名单外；history#R22-hud720）。"""
    try:
        speed = config.GAME_SPEEDS[game.speed_index]
    except (AttributeError, IndexError):
        speed = 1.0
    return f"{speed:g}x"


class HudUI:
    """UIRenderer hud。"""
    def __init__(self, entity):
        self._entity = entity

    @staticmethod
    def _day_weather_text(game):
        """HUD 昼夜/天气文本：'第 2 天 14:30  雨 65%'。"""
        u = game.universe
        day = int(game.game_time // config.DAY_LENGTH_S) + 1
        hours = (6.0 + u.day_progress() * 24.0) % 24.0
        hh = int(hours)
        mm = int((hours - hh) * 60)
        w = u.weather
        if w.is_raining and w.is_snowing:
            wt = f"雨夹雪 {int(w.intensity * 100)}%"
        elif w.is_raining:
            wt = f"雨 {int(w.intensity * 100)}%"
        elif w.is_snowing:
            wt = f"雪 {int(w.intensity * 100)}%"
        else:
            wt = "晴"
        return f"第 {day} 天 {hh:02d}:{mm:02d}  {wt}"

    def render_dig_progress(self, game):
        """挖掘进度条（R4 进度挖掘）：dig 模式按住左键且进度进行中时，
        在光标旁画一条小型进度条（绿→黄→红按剩余硬度）。"""
        if game.interaction_mode != "dig" or game.dig_progress_target is None:
            return
        total = game.dig_progress_total
        if total <= 0:
            return
        ratio = max(0.0, min(1.0, game.dig_progress_time / total))
        mx = rl.GetMouseX()
        my = rl.GetMouseY()
        w, h = 56, 6
        x = mx - w // 2
        y = my + 18
        draw_rect(x - 1, y - 1, w + 2, h + 2, color(30, 26, 20))
        if ratio >= 1.0:
            fg = (120, 220, 120)
        elif ratio >= 0.75:
            fg = (255, 200, 100)
        else:
            fg = (230, 90, 70)
        draw_rect(x, y, max(1, int(w * ratio)), h, color(*fg))
        draw_rect_lines(rect(x - 1, y - 1, w + 2, h + 2), 1, color(150, 130, 100))
        # 目标格剩余秒数
        remain = max(0.0, total - game.dig_progress_time)
        txt = f"{remain:.0f}s" if remain >= 1 else "…"
        ui.renderer.draw_text(txt, x + w + 4, y - 3, 11, color(220, 220, 200))

    def render_hud(self, game):
        """渲染 HUD（顶部信息栏 + 材料栏 + 塔选择栏）"""
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        uc = ui_config

        self._render_hud_top_bar(game, screen_w, uc)
        self._render_hud_base_bar(game, uc)

        # 顶栏右侧（history#R22-hud720）：FPS 贴最右；倍速控件优先整条
        # （右缘 = screen_w-300，给 FPS 留位），放不下则收成"当前档"单段，
        # 再放不下就不画（;/, 键仍可切）；Score 自适应左移，至少让开金钱与
        # 倍速控件。720 最小窗口下原布局必然叠字：Score 固定 x=570 压 FPS
        # (x=620)、倍速条 (screen_w-300 起) 横穿大本营血条/金钱。
        fps_txt = f"FPS: {game.fps:.1f}"
        fps_left = screen_w - uc.HUD_FPS_X_OFFSET
        score_txt = f"Score: {game.score}"
        score_w = ui.renderer.measure_text(score_txt, uc.HUD_TEXT_SIZE)
        money_end = uc.HUD_MONEY_X + ui.renderer.measure_text(
            f"Money: {game.money}", uc.HUD_TEXT_SIZE)
        speed_left = self._speed_bar_layout(
            game, screen_w, uc, uc.HUD_SCORE_X + score_w, money_end)[1]
        score_x = min(uc.HUD_SCORE_X, speed_left - 12 - score_w)
        if score_x < money_end + 8:
            score_x = None
        score_end = (score_x + score_w) if score_x is not None else money_end
        if score_x is not None:
            ui.renderer.draw_text(score_txt, score_x, 12, uc.HUD_TEXT_SIZE,
                                  color(*uc.HUD_TEXT_SCORE))
        ui.renderer.draw_text(fps_txt, fps_left, 12, uc.HUD_TEXT_SIZE,
                              color(*uc.HUD_TEXT_FPS))

        # 顶栏倍速分段控件（右对齐，位于 FPS 左侧；点击循环升档）
        self._render_speed_bar(game, screen_w, score_end)

        # 昼夜/天气（history#R4，纯表现）：第 N 天 HH:MM + 晴/雨/雪·强度。
        # history#M3-02：原固定 x=screen_w//2-60 与 Score（左端 x=570）同 y=12、
        # 同帧必然重叠（默认 1280 下 x=580）。改为在 Score 右缘与 FPS 左缘之间的
        # 空档（扣除倍速控件已占区段）里挑最宽且能容纳本行的一段居中放置；仅在
        # 确有足够空档时绘制，避免与 Score/FPS/倍速控件叠字（过窄则整行省略）。
        weather_txt = self._day_weather_text(game)
        weather_w = ui.renderer.measure_text(weather_txt, uc.HUD_TEXT_SIZE)
        pad = 8
        occupied = sorted(
            (max(score_end, r[0]), min(fps_left, r[0] + r[2]))
            for r in getattr(self._entity, "_speed_bar_rects", [])
            if r[0] + r[2] > score_end and r[0] < fps_left)
        gaps, prev = [], score_end
        for s, e in occupied:
            if s - prev > weather_w + 2 * pad:
                gaps.append((prev, s))
            prev = max(prev, e)
        if fps_left - prev > weather_w + 2 * pad:
            gaps.append((prev, fps_left))
        if gaps:
            gl, gr = max(gaps, key=lambda g: g[1] - g[0])
            ui.renderer.draw_text(weather_txt,
                      gl + (gr - gl - weather_w) // 2, 12,
                      uc.HUD_TEXT_SIZE, color(225, 225, 190))

        self._render_hud_material_bar(game, screen_w, uc)
        self._render_hud_weapon_bar(game, screen_w, uc)

        # 塔选择栏（分段按钮：支持鼠标点击选中，用于无热键的防御塔）
        bar_y = screen_h - uc.HUD_BAR_Y_OFFSET
        draw_rect(0, bar_y, screen_w, uc.HUD_BAR_HEIGHT, color(*uc.HUD_BAR_BG))

        self._render_hud_tower_bar(game, bar_y, uc)
        self._render_hud_mode_hint(game, bar_y)

        # 放置模式：方块选择栏（复用塔栏分段样式）
        if game.interaction_mode == "place":
            self._entity.preview._render_block_bar(game, bar_y)

        # 布带模式：传送带选择栏
        if game.interaction_mode == "belt":
            self._entity.preview._render_belt_bar(game, bar_y)

        # 电力模式：电线/电站/电池选择栏 + 电网摘要
        if game.interaction_mode == "power":
            self._entity.preview._render_power_bar(game, bar_y)
            self._entity.preview._render_power_summary(game, bar_y)

        # 当前选择
        if game.selected_tower_type:
            sel = game.selected_tower_type
            tc = color(*sel.color)
            draw_circle_v(vec2(screen_w - 100, bar_y + 15), 8, tc)
            # 开采塔造价按足迹面积缩放（3×3 为基准）：与 placement 同口径传入
            # 当前足迹；只传塔型会恒显示 3×3 基准价（7×7 实测显示 $200、
            # 实扣 $1088，history#R25-mining-cost）。
            fp = (tuple(game.selected_mining_footprint)
                  if getattr(sel, "is_mining", False) else None)
            ui.renderer.draw_text(f"${game.research.tower_cost(sel, fp)}",
                      screen_w - 85, bar_y + 10, uc.HUD_SMALL_TEXT_SIZE, color(*uc.HUD_TEXT_MONEY))

        busy_count, shown_count, max_lines = self._render_hud_research(game, bar_y, uc)
        self._render_hud_toast(game, bar_y, uc, busy_count, shown_count, max_lines)

    def _render_hud_top_bar(self, game, screen_w, uc):
        """HUD 顶部信息栏：刷怪点状态摘要 + 金钱。"""
        draw_rect(0, 0, screen_w, uc.HUD_TOP_HEIGHT, color(*uc.HUD_TOP_BG))
        active_count = sum(1 for rt in game.spawners.values() if rt.mode == "active")
        scouting_count = sum(1 for rt in game.spawners.values() if rt.mode == "scouting")
        dormant_count = sum(1 for rt in game.spawners.values() if rt.mode == "dormant")
        # history#L0 可达性（history#D1a）：受阻点计数（活跃且全部类型不可达）
        blocked_count = sum(
            1 for rt in game.spawners.values()
            if rt.mode == "active" and rt.enemy_types
            and set(rt.enemy_types) <= set(rt.blocked_types))
        blocked_txt = f"  !{blocked_count} blocked" if blocked_count else ""
        # history#M3-04：摘要（含 blocked 后缀/多刷怪点）右端可能越过
        # HUD_BASE_BAR_X 与大本营血条叠字。按可用宽度（到血条左缘留 8px）截断
        # 前缀（保留 "(P:详情)" 提示），保证文本右端不进入血条区。
        prefix = f"Spawners: {active_count}A/{scouting_count}S/{dormant_count}D{blocked_txt}"
        suffix = "  (P:详情)"
        max_w = uc.HUD_BASE_BAR_X - uc.HUD_WAVE_X - 8
        if ui.renderer.measure_text(prefix + suffix, uc.HUD_TEXT_SIZE) > max_w:
            while prefix and ui.renderer.measure_text(prefix + "…" + suffix,
                                                      uc.HUD_TEXT_SIZE) > max_w:
                prefix = prefix[:-1]
            prefix += "…"
        ui.renderer.draw_text(prefix + suffix,
                   uc.HUD_WAVE_X, 12, uc.HUD_TEXT_SIZE, color(*uc.HUD_TEXT_WHITE))
        ui.renderer.draw_text(f"Money: {game.money}", uc.HUD_MONEY_X, 12, uc.HUD_TEXT_SIZE, color(*uc.HUD_TEXT_MONEY))

    def _render_hud_base_bar(self, game, uc):
        """HUD 大本营血条：三色渐变（红 <20% 橙 <50% 绿 >=50%）+ 数值文字。"""
        hp_ratio = game.base.health / game.base.max_health
        bx, by, bw, bh = uc.HUD_BASE_BAR_X, uc.HUD_BASE_BAR_Y, uc.HUD_BASE_BAR_W, uc.HUD_BASE_BAR_H
        # 背景（深色槽）
        draw_rect(bx, by, bw, bh, color(55, 28, 28))
        # 边框
        draw_rect_lines(rect(bx, by, bw, bh), 1, color(130, 75, 75))
        # 前景（三色渐变：红 <20% 橙 <50% 绿 >=50%）
        if hp_ratio < 0.2:
            hp_color = color(230, 70, 70)
        elif hp_ratio < 0.5:
            hp_color = color(230, 190, 70)
        else:
            hp_color = color(90, 220, 90)
        draw_rect(bx + 1, by + 1,
                  max(1, int((bw - 2) * hp_ratio)), bh - 2, hp_color)
        # 数值文字（叠在血条上，白色带描边效果）
        txt = f"Base: {game.base.health}/{game.base.max_health}"
        ui.renderer.draw_text(txt, bx + 3, by + 3, uc.HUD_TINY_TEXT_SIZE,
                  color(*uc.HUD_TEXT_WHITE))

    def _render_hud_material_bar(self, game, screen_w, uc):
        """HUD 材料栏（kg/t 总量）。

        history#R22-hud720：原逐项自左累积、无宽度上限，720 最小窗口下第 7/8
        类材料画出屏右。改为到屏右留 8px 停止，剩余以 "…" 收尾（1280 下 8 类
        材料全部放得下，布局不变）。
        """
        draw_rect(0, uc.HUD_TOP_HEIGHT, screen_w, uc.HUD_MATERIAL_HEIGHT, color(*uc.HUD_MATERIAL_BG))
        mat_x = uc.HUD_MAT_X_START
        limit = screen_w - 8
        # 顺序：核心材料在前（1280 下与原来逐字节一致），其余材料按 data 顺序
        # 补在后面；放不下时仍以 "…" 收尾（history#R22-hud720 的溢出口径不变）。
        for mat_name in _HUD_MATERIAL_ORDER:
            amt = game.inventory.get_material(mat_name)
            if amt > 0:
                mc = MATERIAL_COLORS.get(mat_name, (200, 200, 200))
                cn = MATERIAL_NAMES_CN.get(mat_name, mat_name)
                label = f"{cn}:{format_mass(amt)}"
                lw = ui.renderer.measure_text(label, uc.HUD_SMALL_TEXT_SIZE)
                if mat_x + lw > limit:
                    ui.renderer.draw_text("…", mat_x, uc.HUD_MAT_Y,
                                          uc.HUD_SMALL_TEXT_SIZE,
                                          color(*uc.HUD_TEXT_DIM))
                    break
                ui.renderer.draw_text(label, mat_x, uc.HUD_MAT_Y, uc.HUD_SMALL_TEXT_SIZE, color(*mc))
                mat_x += lw + 12

    def _render_hud_weapon_bar(self, game, screen_w, uc):
        """HUD 武器/工具栏（第 2 行，与材料行分离，避免重叠）。

        history#M3-03：持有武器类多时逐项累积会压到右侧 Tools 标签并溢出屏右。
        接近 Tools 左锚（screen_w-HUD_TOOL_X_OFFSET）时停止绘制剩余项，改以
        "…+N"汇总未显示的武器类数；持有较少武器时布局与原来完全一致。
        history#R22-hud720：Tools 文本原左锚固定，工具多/名字长时自身也会画出
        屏右（1280 下 5 把工具实测 1030+260=1290 > 1280）。改为先量 Tools 宽度，
        放不下时右对齐到屏右留 8px；武器行让到 Tools 左缘。
        """
        tools_txt = ""
        if game.inventory.tools:
            tools_txt = f"Tools:{', '.join(sorted(game.inventory.tools))}"
        tools_w = (ui.renderer.measure_text(tools_txt, uc.HUD_TINY_TEXT_SIZE)
                   if tools_txt else 0)
        tools_x = screen_w - uc.HUD_TOOL_X_OFFSET
        if tools_txt:
            tools_x = min(tools_x, screen_w - 8 - tools_w)
            tools_x = max(10, tools_x)
        limit = screen_w - uc.HUD_TOOL_X_OFFSET - 8
        if tools_txt:
            limit = min(limit, tools_x - 8)
        w_mat_x = uc.HUD_MAT_X_START
        held = [(wn, wd) for wn, wd in WEAPON_TYPES.items()
                if game.inventory.get_weapon(wn) > 0]
        hidden = 0
        for i, (wname, wdef) in enumerate(held):
            label = f"{wdef.label_cn}:{game.inventory.get_weapon(wname)}"
            lw = ui.renderer.measure_text(label, uc.HUD_SMALL_TEXT_SIZE)
            if w_mat_x + lw > limit:
                hidden = len(held) - i
                break
            ui.renderer.draw_text(label, w_mat_x, uc.HUD_MAT_Y2, uc.HUD_SMALL_TEXT_SIZE,
                      color(*wdef.color))
            w_mat_x += lw + 12
        if hidden:
            ui.renderer.draw_text(f"…+{hidden}", w_mat_x, uc.HUD_MAT_Y2,
                      uc.HUD_SMALL_TEXT_SIZE, color(*uc.HUD_TEXT_DIM))
        if tools_txt:
            ui.renderer.draw_text(tools_txt, tools_x, uc.HUD_MAT_Y2,
                      uc.HUD_TINY_TEXT_SIZE, color(*uc.HUD_TEXT_TOOL))

    def _render_hud_tower_bar(self, game, bar_y, uc):
        """HUD 塔选择栏分段按钮：写入 self._entity._tower_bar_rects 供命中测试。

        history#R22-hud720：分段按固定宽度自左串接，720 最小窗口下后 4 段
        （[J]Store/[G]Proc/[L]Lab/[N]Mine）画出屏右。改为到屏右留 6px 停止，
        余量以 "…" 收尾；未绘制的段不写命中矩形（不会出现"看不见但可点"）。
        1280 下 11 段全放得下（全锁定实测 902px），行为不变。
        """
        screen_w = rl.GetScreenWidth()
        if game.interaction_mode in ("place", "belt", "power"):
            # 放置/布带/电力模式：塔栏让位给各自选择栏（各自渲染在下方单独方法里）
            self._entity._tower_bar_rects = []
            return
        self._entity._tower_bar_rects = []
        limit = screen_w - 6

        entries = []
        for key, label, type_name in zip(uc.TOWER_BAR_NUMS, uc.TOWER_BAR_LABELS,
                                          uc.TOWER_BAR_KEYS):
            tdef = TOWER_TYPES[type_name]
            missing = [t for t in tdef.requires_tech if not game.research.has_tech(t)]
            entries.append((key, label, tdef, missing))

        def _segments(with_lock, pad):
            out = []
            for key, label, _tdef, missing in entries:
                text = f"[{key}]{label}" + (" (lock)" if with_lock and missing else "")
                out.append((text,
                            ui.renderer.measure_text(text, uc.HUD_SMALL_TEXT_SIZE) + pad))
            return out

        def _too_wide(segs, caption_w, gap):
            total = 10 + caption_w + sum(w for _t, w in segs)
            return total + gap * (len(segs) - 1) > limit

        caption = "Towers:"
        caption_w = ui.renderer.measure_text(caption, uc.HUD_SMALL_TEXT_SIZE) + 10
        gap = 4
        segments = _segments(True, 8)
        # history#R22-hud720 收口：720 下"全锁定 + (lock) 后缀"总宽超屏（实测 902px）。
        # 依次让位，优先保证 11 段全部可见/可点，而不是把后 4 座塔裁掉：
        #   ① 去掉 " (lock)" 后缀（锁定态已由深色底 + 点击 toast 表达，
        #      与电力选择栏 history#R22-powerbar 同口径）；
        #   ② 省掉 "Towers:" 说明与段间距（4→2），段内边距 8→6。
        # 仍放不下才以 "…" 截断（未绘制的段不写命中矩形）。
        if _too_wide(segments, caption_w, gap):
            segments = _segments(False, 8)
        if _too_wide(segments, caption_w, gap):
            segments = _segments(False, 6)
            caption, caption_w, gap = "", 0, 2

        seg_x = 10
        if caption:
            ui.renderer.draw_text(caption, seg_x, bar_y + 8,
                                  uc.HUD_SMALL_TEXT_SIZE, color(*uc.HUD_TEXT_TOOL))
            seg_x += caption_w

        for (seg_text, seg_w), (key, _label, tdef, missing) in zip(segments, entries):
            if seg_x + seg_w > limit:
                ui.renderer.draw_text("…", seg_x, bar_y + 8, uc.HUD_SMALL_TEXT_SIZE,
                                      color(*uc.HUD_TEXT_DIM))
                break
            seg_y, seg_h = bar_y + 5, 20
            selected = (game.selected_tower_type is tdef)
            if missing:
                seg_bg = uc.TOWER_BAR_LOCK_BG
            elif selected:
                seg_bg = uc.TOWER_BAR_SELECTED_BG
            else:
                seg_bg = uc.TOWER_BAR_SEG_BG
            draw_rect(seg_x, seg_y, seg_w, seg_h, color(*seg_bg))
            if selected:
                draw_rect_lines(rect(seg_x, seg_y, seg_w, seg_h), 1,
                                color(*uc.TOWER_BAR_SELECTED_BORDER))
            seg_color = uc.TOWER_BAR_LOCK_TEXT if missing else uc.HUD_TEXT_TOOL
            ui.renderer.draw_text(seg_text, seg_x + 4, seg_y + 4, uc.HUD_SMALL_TEXT_SIZE,
                      color(*seg_color))
            self._entity._tower_bar_rects.append(
                (seg_x, seg_y, seg_w, seg_h, tdef.type_name))
            seg_x += seg_w + gap

    def _render_hud_mode_hint(self, game, bar_y):
        """HUD 模式提示行（bar_y+28）：按当前交互模式/选择显示操作说明。

        history#R22-hud720：提示行自 x=10 起定宽串接（默认提示实测 977px），
        720 最小窗口下尾部被裁。改为先组文本，再按屏宽用 _fit_hint 在 " | "
        边界截断并补 "…"；1280 下所有提示原样绘制，行为不变。
        """
        uc = ui_config
        color_rgb = (180, 255, 180)
        if game.interaction_mode == "dig":
            text = "[R] Digging: ON | Click/Hold to break top block and harvest"
        elif game.interaction_mode == "place":
            text = ("[F] Placing: ON | [1]泥土 [2]石头 [3]沙子 [4]原木 | "
                    "Click to place (consumes material) | Esc:cancel")
        elif game.interaction_mode == "belt":
            text = ("[K] Belts: ON | [1]传送带 [2]均分器 [3]立交桥 | "
                    "[R]旋转方向 | Click to place | Esc:cancel")
        elif game.interaction_mode == "power":
            text = (f"[{uc.KEY_POWER_MODE}] Power: ON | [1..9]选择电线/电站/电池 | "
                    "Click to place | Esc:cancel")
        elif game.interaction_mode == "dismantle":
            text = "[X] Dismantle: ON | Click tower to remove"
            color_rgb = (255, 120, 120)
        elif game.interaction_mode == "unmount":
            text = "[U] Unmount: ON | Click wall tower to take weapons back (Shift = all)"
            color_rgb = (255, 190, 120)
        elif game.craft_panel_open:
            text = "[B] Craft Panel Open"
            color_rgb = (255, 200, 100)
        elif game.selected_tower_type and game.selected_tower_type.no_attack:
            if getattr(game.selected_tower_type, "is_mining", False):
                text = (f"Placing {game.selected_tower_type.name_cn} | "
                        f"footprint {game.selected_mining_footprint[0]}x"
                        f"{game.selected_mining_footprint[1]} | "
                        f"[/] 宽 [-/=] 长 | needs mining tool inside | "
                        f"click to place | Esc:cancel")
                color_rgb = (200, 225, 190)
            else:
                text = (f"Placing {game.selected_tower_type.name_cn} (no attack) | "
                        f"slots {game.selected_tower_type.weapon_slots} | "
                        f"after placing, click it with a weapon to mount | "
                        f"[U] take weapons back")
                color_rgb = (200, 205, 225)
        elif game.selected_weapon:
            text = (f"Placing: {game.selected_weapon.label_cn} "
                    f"(${game.selected_weapon.install_fee}) | Esc:cancel")
        else:
            # 键名与 ui_config.KEY_* 同源（Y:电力 原为 E，E 已让给相机偏航；
            # 电力模式此前没有任何入口提示，玩家无法得知 Y——history#R21-hints）。
            text = (f"V:2D/3D | T:Tech | B:Craft | H:Weapons | X:Dismantle | "
                    f"U:Unmount | R:Dig | F:Place | {uc.KEY_POWER_MODE}:Power | L:Lab | "
                    "F8:存档 | M:小地图 | "
                    "';'/','倍速 | Click:Harvest/Upgrade | "
                    "Shift+Click:强制升级(加工/仓储塔)")
            color_rgb = uc.HUD_TEXT_DIM
        max_w = rl.GetScreenWidth() - 10 - 6
        text = _fit_hint(text, max_w, uc.HUD_TINY_TEXT_SIZE)
        ui.renderer.draw_text(text, 10, bar_y + 28, uc.HUD_TINY_TEXT_SIZE,
                              color(*color_rgb))

    def _render_hud_research(self, game, bar_y, uc):
        """HUD 研究通道摘要行（每条研究通道逐行显示：塔号/手研 + 科技名 + 进度）。"""
        try:
            lanes = game.research.research_lanes()
        except AttributeError:
            lanes = []
        busy_lines = []
        for i, lane in enumerate(lanes):
            cur = lane.get("current")
            who = "手研" if lane.get("hand") else f"T{i + 1}"
            if cur:
                frac = 1.0 - lane.get("timer", 0.0) / max(1e-6, lane.get("total", 1.0))
                name = tt.tech_tree().node_name(cur)
                line = f"研究 {who}: {name} {frac*100:.0f}%"
                q = lane.get("queue") or ()
                if q:
                    line += f" (+{len(q)}排队)"
                busy_lines.append(line)
            elif lane.get("blocked"):
                # 无在研但排队中被阻塞的通道也显示（× + 折叠原因）
                # history#R13：⛔ 不在码点表/字体（GetGlyphIndex 回退），改用表内 ×。
                brief = str(lane.get("blocked"))
                busy_lines.append(f"研究 {who}: ×{brief[:10]}…" if len(brief) > 10
                                  else f"研究 {who}: ×{brief}")
        max_lines = uc.HUD_RESEARCH_MAX_LINES
        shown = busy_lines[:max_lines]
        for i, line in enumerate(shown):
            ui.renderer.draw_text(line, 10, bar_y - 22 - i * 15,
                      uc.HUD_SMALL_TEXT_SIZE, color(255, 200, 100))
        if len(busy_lines) > max_lines:
            ui.renderer.draw_text(f"… 共{len(busy_lines)}条研究通道",
                      10, bar_y - 22 - max_lines * 15,
                      uc.HUD_SMALL_TEXT_SIZE, color(255, 200, 100))
        return len(busy_lines), len(shown), max_lines

    def _render_hud_toast(self, game, bar_y, uc, busy_count, shown_count, max_lines):
        """HUD 屏幕提示 toast（有研究通道行时上移避开，保证信息完整可读）。"""
        toast_y = bar_y - 22
        if busy_count:
            block_lines = shown_count + (1 if busy_count > max_lines else 0)
            toast_y = bar_y - 22 - block_lines * 15 - 6
        if game.toast_timer > 0 and game.toast_message:
            draw_text_centered(game.toast_message, toast_y, 14, color(255, 220, 140))

    def _tower_hover_text(self, tower):
        """塔悬停标签文本：(名称行, 细节行)。

        塔多后光看方块认不清是哪座（投石/水炮/城墙/仓储/加工/研究/开采/电力
        全是方块+颜色），沿鼠标给一行"塔名 + 关键参数/职责"说明，不改塔外观。
        """
        td = tower.type_def
        name = td.name_cn
        lv = f" Lv{tower.level}" if tower.level > 1 else ""
        # 职责/参数摘要（按塔类特化，复用现有中文文案与字号）
        if tower.is_power:
            if tower.power_kind == "station":
                det = f"电站 · 发电 {_fmt_power(getattr(tower, 'generation_w', 0.0))}"
            else:
                frac = battery_charge_frac(
                    getattr(tower, "charge_j", 0.0),
                    getattr(tower, "cell_energy_j", 1.0))
                det = f"电池 · 储能 {frac * 100:.0f}%"
                # v13.2：短路/断路/未接入等状态可见（无消息时保持原文案）
                msg = getattr(tower, "grid_message", None)
                if msg:
                    det += f" · {msg}"
        elif getattr(tower, "is_mining", False):
            fp = getattr(tower, "footprint", None)
            m, n = (int(fp[0]), int(fp[1])) if fp else (3, 3)
            det = f"开采塔 · 占地{m}×{n}格 · 竖井开采"
        elif getattr(tower, "is_research", False):
            # history#R26-hover-stats：学识是等级制（基础 + (Lv-1)×每级增量，
            # 见 Tower.research_attribute），且与科技树"学识≥N"站点门槛同源。
            # 原读 type_def.research_attr → Lv3 塔悬停恒显示基础学识 1，
            # 与科技树通道条 "T1 Lv3(学识5)" / 实际准入门槛矛盾。
            attr_of = getattr(tower, "research_attribute", None)
            attr = (int(attr_of()) if callable(attr_of)
                    else int(getattr(td, "research_attr", 1) or 0))
            det = f"研究塔 · 学识{attr}"
        elif tower.processing_capacity:
            det = f"加工塔 · 容量{tower.processing_capacity:.1f} m³"
        elif tower.storage_capacity:
            det = f"仓储塔 · 容量{tower.storage_capacity:.1f} m³"
        elif not getattr(tower, "no_attack", False):
            # history#R26-hover-stats：伤害/射程按实体当前值（含等级倍率与建造时
            # 科技加成，即开火判定用的同一份数），原读 type_def 基础值 → Lv3
            # 投石塔实际 31.5/14.52，悬停却显示 14/12.0。减速只在真减速
            # （slow_factor<1）时显示：1.0 是无减速的默认值，原 truthy 判定
            # 让每座攻击塔都多出一句 "减速1.0"。
            dmg = getattr(tower, "damage", None)
            rng = getattr(tower, "range", None)
            det = (f"攻击塔 · 伤害{float(td.base_damage if dmg is None else dmg):.1f}"
                   f" 射程{float(td.base_range if rng is None else rng):.1f}")
            _slow = float(getattr(td, "slow_factor", 1.0) or 1.0)
            if 0.0 < _slow < 1.0:
                det += f" 减速{_slow}"
            if td.splash_radius:
                det += f" 溅射{td.splash_radius}"
        else:
            det = f"防御塔 · 可挂武器{getattr(tower.type_def, 'weapon_slots', 0)}"
        mounts = getattr(tower, "weapon_mounts", ())
        if mounts:
            det += f" · 挂载{len(mounts)}件武器"
        return f"{name}{lv}", det

    @staticmethod
    def _tower_hover_cam_sig(game):
        """塔悬停缓存的相机位姿快照（量化后可比）。

        screen_to_world 的结果只取决于：2D 的 pos_2d/zoom_2d（+屏幕尺寸），
        3D 的 target/distance/altitude/azimuth。把生效分量量化后作键，命中
        要求快照完全相同；相机未动时快照不变，复用照旧生效。
        """
        cam = game.camera
        sw, sh = rl.GetScreenWidth(), rl.GetScreenHeight()
        if cam.is_2d():
            return ("2d", sw, sh,
                    round(cam.pos_2d[0], 1), round(cam.pos_2d[2], 1),
                    round(cam.zoom_2d, 2))
        return ("3d", sw, sh,
                round(cam.target[0], 1), round(cam.target[1], 1),
                round(cam.target[2], 1), round(cam.distance, 1),
                round(cam.altitude, 2), round(cam.azimuth, 2))

    def render_tower_hover(self, game):
        """鼠标指向世界里的塔时，光标旁显示塔名+职责说明（不改外观）。

        仅在正常游玩态绘制：任意面板/模式/小地图/菜单打开时不显示。
        """
        uc = ui_config
        if getattr(game, "state", None) != "playing":
            return
        if (game.processing_panel_open or game.storage_panel_open
                or game.weapon_panel_open or game.craft_panel_open
                or game.spawner_panel_open or game.settings_panel_open
                or game.placing_tower or game.selected_weapon):
            return
        # 布带/电力/放置/挖掘模式下有各自的摆放预览，悬停标签会让画面叠加过
        # 于拥挤；拆除/取下武器时正是需要认塔的场景，保留显示。
        if game.interaction_mode in ("place", "belt", "power", "dig", "place_classic"):
            return
        if game.cursor_on_minimap():
            return
        mx, my = rl.GetMouseX(), rl.GetMouseY()
        if not (0 <= mx < rl.GetScreenWidth() and 0 <= my < rl.GetScreenHeight()):
            return
        # 光标在固定 HUD 栏（顶栏+材料/武器行、屏底底栏）上时栏后世界已被 UI
        # 遮住，不再弹"栏后那座塔"的标签（history#R23-hud-clickthrough 当时的
        # 只读遗留；history#R27-hud-hover-absorb 与点击吸收同口径收口）。
        if self.hud_click_absorbed(mx, my):
            return
        # 悬停世界格缓存：3D 射线每帧全量拾取偏贵，鼠标停在同格时复用。
        # history#R3C-01：缓存键除鼠标像素桶外还需含相机位姿快照——相机平移/
        # 旋转/缩放而鼠标不动时，同像素桶对应的世界格已变，只比像素桶会返回
        # 陈旧塔。位姿量化（位置 0.1 / 角度 0.01）避免平滑插值期间频繁失效。
        cell_key = (mx // 2, my // 2)
        cam_sig = self._tower_hover_cam_sig(game)
        cached = getattr(self._entity, "_tower_hover_cache", None)
        if cached is not None and cached[0] == cell_key and cached[1] == cam_sig:
            tower = cached[2]
        else:
            wx, _wy, wz = game.camera.screen_to_world(mx, my)
            tower = game.tower_at_cell(math.floor(wx), math.floor(wz), tol=0.6)
            self._entity._tower_hover_cache = (cell_key, cam_sig, tower)
        if tower is None:
            return
        line1, line2 = self._tower_hover_text(tower)
        pad = uc.TOWER_HOVER_PAD
        fs1 = uc.TOWER_HOVER_NAME_SIZE
        fs2 = uc.TOWER_HOVER_DETAIL_SIZE
        w1 = ui.renderer.measure_text(line1, fs1)
        w2 = ui.renderer.measure_text(line2, fs2)
        w = max(w1, w2) + pad * 2
        h = fs1 + fs2 + pad * 2 + 4
        ox, oy = uc.TOWER_HOVER_OFFSET
        x = min(mx + ox, rl.GetScreenWidth() - w - 4)
        y = min(my + oy, rl.GetScreenHeight() - h - 4)
        x = max(4, x)
        y = max(4, y)
        draw_rect(x, y, w, h, color(*uc.TOWER_HOVER_BG))
        draw_rect_lines(rect(x, y, w, h), 1, color(*uc.TOWER_HOVER_BORDER))
        ui.renderer.draw_text(line1, x + pad, y + pad, fs1, color(*uc.TOWER_HOVER_NAME))
        ui.renderer.draw_text(line2, x + pad, y + pad + fs1 + 2, fs2, color(*uc.TOWER_HOVER_DETAIL))

    def render_wave_announcement(self, game):
        """渲染波次公告（显示全局阶段 + 刷怪点状态摘要）"""
        screen_h = rl.GetScreenHeight()
        uc = ui_config

        alpha = min(1.0, game.wave_announcement_timer)
        set_alpha(alpha)
        draw_text_centered(f"WAVE {game.wave}",
                           screen_h // 2 - 20, uc.WAVE_ANNOUNCE_TITLE_SIZE, color(255, 255, 255))
        # 刷怪点状态摘要
        active = sum(1 for rt in game.spawners.values() if rt.mode == "active")
        scouting = sum(1 for rt in game.spawners.values() if rt.mode == "scouting")
        dormant = sum(1 for rt in game.spawners.values() if rt.mode == "dormant")
        detail = f"Active: {active} | Scouting: {scouting} | Dormant: {dormant}"
        draw_text_centered(detail, screen_h // 2 + 20,
                           uc.WAVE_ANNOUNCE_DETAIL_SIZE, color(200, 200, 220))
        set_alpha(1.0)

    def tower_hit_type(self, mx, my):
        """塔选择栏鼠标命中：返回被点中的塔类型名，未点中返回 None。

        布局与 render_hud 的塔栏分段完全同构。锁定塔（科技未解锁）同样入
        rects 并返回其类型名——锁定与否由调用方据 has_tech 判定（锁定分段
        以 lock 底色/文字渲染，点击由 game._select_tower_type 走科技门提示）。
        """
        for rx, ry, rw, rh, type_name in getattr(self._entity, "_tower_bar_rects", []):
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                return type_name
        return None

    def _speed_bar_layout(self, game, screen_w, uc, score_end, money_end):
        """倍速控件布局：("full"|"compact"|"none", left, segs, title_w)。

        full：全部挡位并排（右缘 = screen_w-HUD_SPEED_RIGHT_OFFSET），要求整条
              左缘 ≥ score_end+12（不压 Score 文本）；
        compact：只画"当前档"单段（右缘贴 FPS 左缘 8px），要求 ≥ money_end+8；
        none：顶栏实在没位置（理论上 720 以下），不画（;/, 键仍可切）。
        """
        title_w = ui.renderer.measure_text("速度", uc.HUD_SPEED_TITLE_FONT) + 8
        segs = []
        for s in config.GAME_SPEEDS:
            label = f"{s:g}x"
            segs.append((label, ui.renderer.measure_text(label, uc.HUD_SPEED_FONT)
                         + 2 * uc.HUD_SPEED_PAD))
        total = title_w + uc.HUD_SPEED_GAP
        for _l, w in segs:
            total += w + uc.HUD_SPEED_GAP
        right = screen_w - uc.HUD_SPEED_RIGHT_OFFSET
        full_left = right - total
        if full_left >= score_end + 12:
            return "full", full_left, segs, title_w
        cur_label = _current_speed_label(game)
        cur_w = (ui.renderer.measure_text(cur_label, uc.HUD_SPEED_FONT)
                 + 2 * uc.HUD_SPEED_PAD)
        compact_left = (screen_w - uc.HUD_FPS_X_OFFSET - 8) - cur_w
        if compact_left >= money_end + 8:
            return "compact", compact_left, segs, title_w
        return "none", screen_w - uc.HUD_FPS_X_OFFSET, segs, title_w

    def _render_speed_bar(self, game, screen_w, score_end=None):
        """顶栏倍速分段控件：全部挡位并排，当前档高亮，点击循环升档。

        写入 self._entity._speed_bar_rects（与 _tower_bar_rects 同模式）供
        speed_bar_hit 命中测试。默认 score_end=None 时按 Score 的默认锚点
        估算（history#R22-hud720：窄窗口下自动收成单段/不画，避免横穿血条与
        金钱；1280 下仍为原来的整条布局）。
        """
        uc = ui_config
        self._entity._speed_bar_rects = []
        if score_end is None:
            score_end = uc.HUD_SCORE_X + ui.renderer.measure_text(
                f"Score: {game.score}", uc.HUD_TEXT_SIZE)
        money_end = uc.HUD_MONEY_X + ui.renderer.measure_text(
            f"Money: {game.money}", uc.HUD_TEXT_SIZE)
        mode, left, segs, title_w = self._speed_bar_layout(
            game, screen_w, uc, score_end, money_end)
        y = uc.HUD_SPEED_Y
        h = uc.HUD_SPEED_H
        font = uc.HUD_SPEED_FONT
        if mode == "none":
            return left
        if mode == "compact":
            label = _current_speed_label(game)
            w = (ui.renderer.measure_text(label, font) + 2 * uc.HUD_SPEED_PAD)
            draw_rect(left, y, w, h, color(*uc.HUD_SPEED_SEL_BG))
            draw_rect_lines(rect(left, y, w, h), 1,
                            color(*uc.HUD_SPEED_SEL_BORDER))
            ui.renderer.draw_text(label, left + uc.HUD_SPEED_PAD,
                      y + (h - font) // 2, font, color(*uc.HUD_SPEED_SEL_TEXT))
            self._entity._speed_bar_rects.append((left, y, w, h))
            return left

        # full：标题 + 各段（自右向左排布，整条右缘对齐 FPS 左侧）
        x = left
        ui.renderer.draw_text("速度", x, y + (h - uc.HUD_SPEED_TITLE_FONT) // 2,
                  uc.HUD_SPEED_TITLE_FONT, color(*uc.HUD_SPEED_TITLE_COLOR))
        x += title_w + uc.HUD_SPEED_GAP

        for i, (label, w) in enumerate(segs):
            selected = (i == game.speed_index)
            bg = uc.HUD_SPEED_SEL_BG if selected else uc.HUD_SPEED_BG
            draw_rect(x, y, w, h, color(*bg))
            if selected:
                draw_rect_lines(rect(x, y, w, h), 1,
                                color(*uc.HUD_SPEED_SEL_BORDER))
            tcol = uc.HUD_SPEED_SEL_TEXT if selected else uc.HUD_SPEED_TEXT
            ui.renderer.draw_text(label, x + uc.HUD_SPEED_PAD,
                      y + (h - font) // 2, font, color(*tcol))
            self._entity._speed_bar_rects.append((x, y, w, h))
            x += w + uc.HUD_SPEED_GAP
        return left

    def speed_bar_hit(self, mx, my):
        """顶栏倍速分段命中：落在任一挡位上返回 True（调用方升档）。"""
        for rx, ry, rw, rh in getattr(self._entity, "_speed_bar_rects", []):
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                return True
        return False

    def hud_click_absorbed(self, mx, my):
        """该屏幕点是否落在固定 HUD 栏内（应吞掉左键，不再落到世界交互）。

        history#R23-hud-clickthrough：顶栏（刷怪点/金钱/Score/天气）+
        材料/武器两行占满屏顶 78px，底栏（塔栏底图/提示行/各模式选择栏底图）
        占满屏底 60px——这些都是绘制出来的 UI，不是世界画布。此前的点击
        优先级链只拦了具体控件（塔栏分段/倍速段/电力栏/布带栏/方块栏），
        落在栏内空白（顶栏信息、材料行、塔栏底图、提示行）的点击会穿透到
        世界：选中塔时在 HUD 背后放塔并扣钱、挖矿模式按住时在 HUD 背后
        挖方块、拆除/升级模式在 HUD 背后拆/升级。本函数只判定固定栏带；
        各控件仍由调用方在判定前先用自身 hit 函数处理。
        """
        top = ui_config.HUD_TOP_HEIGHT + ui_config.HUD_MATERIAL_HEIGHT
        if my < top:
            return True
        return my >= rl.GetScreenHeight() - ui_config.HUD_BAR_Y_OFFSET
