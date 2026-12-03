"""ui/preview.py - preview（3.4）。

把 ui/renderer.py 的 UIRenderer preview 方法原样搬入本模块；经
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
                   material_mass_kg, format_mass, material_unit_mass_kg)
from blocks import BLOCK_NAME, get_block_by_name, get_placeable_blocks
import sim.logistics as belts_mod
from sim.logistics import Belt, DXDZ, BRIDGE_LANES
import sim.power as power_mod
from rl_utils import (color, draw_circle_lines_v, draw_circle_v, draw_cube,
                      draw_rect, draw_rect_lines, draw_rect_v, draw_ring_3d,
                      draw_text_centered, rect,
                      set_alpha, vec2, vec3)


class PreviewUI:
    """UIRenderer preview。"""
    def __init__(self, entity):
        self._entity = entity

    def render_placement_preview(self, game):
        """渲染塔放置预览（经典/武器/仓储/加工/城墙）。

        幽灵立方体几何取自 TowerType.body_dims，与实塔渲染完全同锚同尺寸，
        避免斜视角下"塔出现在光标旁边"。2D 视图下 camera_extra 处于
        begin_camera2d 内（renderer._render_2d 末段、地形之后），改画
        世界坐标 2D 图元（格子矩形 + 射程圆线）。
        """
        uc = ui_config
        wx, wy, wz = game.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
        x, z = math.floor(wx), math.floor(wz)
        is_3d = game.camera.is_3d()

        # 电力放置预览（电线 / 电站 / 电池）
        if game.interaction_mode == "power" and game.selected_power:
            self._render_power_preview(game, x, z, wy, is_3d, uc)
            return

        # 传送带放置预览
        if game.interaction_mode == "belt" and game.selected_belt:
            self._placement_preview_belt(game, x, z, is_3d, uc)
            return

        # 武器放置预览
        if game.selected_weapon:
            self._placement_preview_weapon(game, x, z, wy, is_3d, uc)
            return

        # 塔（经典/开采/城墙等）放置预览
        if not game.placing_tower or not game.selected_tower_type:
            return
        info = self._placement_preview_tower_info(game, x, z, wy)
        self._placement_preview_tower_render(game, x, z, wy, is_3d, uc, info)

    def _placement_preview_belt(self, game, x, z, is_3d, uc):
        """传送带放置预览：有效/无效配色 + 3D 带型示意或 2D 格子。"""
        reason = game.belt_placement_reason(x, z)
        valid = reason is None
        ok = valid and game.money >= game.belt_cost(game.selected_belt)
        y = float(game.universe.surface_height_at(x, z) + 1)
        c = color(*uc.PLACE_PREVIEW_VALID_COLOR) if ok else color(*uc.PLACE_PREVIEW_INVALID_COLOR)
        if is_3d:
            set_alpha(uc.PLACE_PREVIEW_ALPHA_VALID if ok else uc.PLACE_PREVIEW_ALPHA_INVALID)
            self._draw_belt_shape(game, game.selected_belt, game.belt_direction,
                                  x + 0.5, y, z + 0.5, c)
            set_alpha(1.0)
            if not valid:
                self._draw_blocker_marker(game, (x + 0.5, y, z + 0.5))
        else:
            self._draw_2d_preview(x, z, 0.0, ok)

    def _placement_preview_weapon(self, game, x, z, wy, is_3d, uc):
        """武器放置预览：底格高亮 + 幽灵身体 + 阻挡标记 + 射程环。"""
        gy = float(game.universe.stand_y_for_hit(x, z, wy))
        reason, blocker = game.placement_block_reason(x, z, gy)
        valid = reason is None
        ok = valid and game.money >= game.selected_weapon.install_fee
        rng = game.selected_weapon.range if valid else 0.0
        if is_3d:
            c = color(*uc.PLACE_PREVIEW_VALID_COLOR) if ok else color(*uc.PLACE_PREVIEW_INVALID_COLOR)
            set_alpha(uc.PLACE_PREVIEW_ALPHA_VALID if ok else uc.PLACE_PREVIEW_ALPHA_INVALID)
            # 底格高亮：实际占格是光标命中的基座格（塔身有高度，斜视角下
            # 身体在光标上方，底板标出真正要填的格子）
            draw_cube(vec3(x + 0.5, gy + 0.03, z + 0.5), 0.96, 0.05, 0.96, c)
            sz = uc.PLACE_PREVIEW_CUBE_SIZE
            draw_cube(vec3(x + 0.5, gy, z + 0.5), sz[0], sz[1], sz[2], c)
            set_alpha(1.0)
            if not valid:
                self._draw_blocker_marker(game, blocker)
            if rng > 0:
                set_alpha(uc.PLACE_PREVIEW_RANGE_ALPHA)
                draw_ring_3d(vec3(x + 0.5, gy + 0.05, z + 0.5), rng,
                             color(*uc.PLACE_PREVIEW_RANGE_COLOR))
                set_alpha(1.0)
        else:
            self._draw_2d_preview(x, z, rng, ok)

    def _placement_preview_tower_info(self, game, x, z, wy):
        """塔放置预览前置计算：返回 (tdef, footprint, blocker, valid, ok, bw, bh, bd, by, rng)。"""
        tdef = game.selected_tower_type
        gy = float(game.universe.stand_y_for_hit(x, z, wy))
        is_mining = getattr(tdef, "is_mining", False)
        if is_mining:
            footprint = tuple(game.selected_mining_footprint)
            reason, blocker = game.footprint_placement_reason(x, z, footprint, gy)
            valid = reason is None
            ok = valid and game.money >= game.research.tower_cost(tdef, footprint)
            bw, bh, bd, by = tdef.body_dims(footprint)
            rng = 0.0
        else:
            footprint = None
            reason, blocker = game.placement_block_reason(x, z, gy)
            valid = reason is None
            ok = valid and game.money >= game.research.tower_cost(tdef)
            bw, bh, bd, by = tdef.body_dims()
            rng = tdef.base_range if valid else 0.0
        return (tdef, footprint, blocker, valid, ok, bw, bh, bd, by, rng, gy)

    def _placement_preview_tower_render(self, game, x, z, wy, is_3d, uc, info):
        """塔放置预览绘制：3D 幽灵（开采塔含竖井格）/ 2D 格子 + 射程环。"""
        tdef, footprint, blocker, valid, ok, bw, bh, bd, by, rng, gy = info
        if not is_3d:
            self._draw_2d_preview(x, z, rng, ok)
            return
        c = color(*uc.PLACE_PREVIEW_VALID_COLOR) if ok else color(*uc.PLACE_PREVIEW_INVALID_COLOR)
        set_alpha(uc.PLACE_PREVIEW_ALPHA_VALID if ok else uc.PLACE_PREVIEW_ALPHA_INVALID)
        is_mining = getattr(tdef, "is_mining", False)
        if is_mining:
            # 开采塔：足迹逐格底格高亮 + 内部竖井格稍亮 + 幽灵平台
            for (cx, cz) in game.footprint_cells_for(x, z, footprint):
                draw_cube(vec3(cx + 0.5, gy + 0.03, cz + 0.5), 0.96, 0.05, 0.96, c)
            draw_cube(vec3(x + 0.5, gy + by, z + 0.5), bw, bh, bd, c)
            set_alpha(1.0)
            # 竖井格：略高的绿色小柱，示意可向下开采
            ring = int(tdef.mining_attr("ring", 1) or 1)
            m, n = footprint
            for (cx, cz) in game.footprint_cells_for(x, z, footprint):
                if (ring <= cx - (x - (m // 2)) < m - ring
                        and ring <= cz - (z - (n // 2)) < n - ring):
                    set_alpha(0.55)
                    draw_cube(vec3(cx + 0.5, gy + 0.12, cz + 0.5), 0.5, 0.18, 0.5, c)
                    set_alpha(1.0)
        else:
            # 底格高亮（同武器分支）：底板 = 实际占格，幽灵身体只是造型
            draw_cube(vec3(x + 0.5, gy + 0.03, z + 0.5), 0.96, 0.05, 0.96, c)
            draw_cube(vec3(x + 0.5, gy + by, z + 0.5), bw, bh, bd, c)
            set_alpha(1.0)
        if not valid:
            self._draw_blocker_marker(game, blocker)
        # 射程环：防御塔无射程（base_range=0）不画，避免出现退化/异常圆环
        if rng > 0:
            set_alpha(uc.PLACE_PREVIEW_RANGE_ALPHA)
            draw_ring_3d(vec3(x + 0.5, gy + 0.05, z + 0.5), rng,
                         color(*uc.PLACE_PREVIEW_RANGE_COLOR))
            set_alpha(1.0)

    def _render_power_preview(self, game, x, z, wy, is_3d, uc):
        """电力放置预览：电线幽灵（有效绿/无效红）；电站/电池沿用塔幽灵 + 条件。"""
        name = game.selected_power
        if name in gamedata.WIRES_RAW:
            reason = game.wire_placement_reason(x, z)
            valid = reason is None
            ok = valid and game.money >= game.power_cost(name)
            y = float(game.universe.surface_height_at(x, z) + 1)
            c = color(*uc.PLACE_PREVIEW_VALID_COLOR) if ok else color(*uc.PLACE_PREVIEW_INVALID_COLOR)
            if is_3d:
                set_alpha(uc.PLACE_PREVIEW_ALPHA_VALID if ok else uc.PLACE_PREVIEW_ALPHA_INVALID)
                # 电线：细扁长条（横向），示意输电介质
                draw_cube(vec3(x + 0.5, y + 0.05, z + 0.5), 0.9, 0.06, 0.18, c)
                set_alpha(1.0)
                if not valid:
                    self._draw_blocker_marker(game, (x + 0.5, y, z + 0.5))
            else:
                self._draw_2d_preview(x, z, 0.0, ok)
            return
        # 电站/电池
        tower_type = TOWER_TYPES.get(name)
        if tower_type is None:
            return
        gy = float(game.universe.stand_y_for_hit(x, z, wy))
        reason, blocker = game.placement_block_reason(x, z, gy)
        # 电站特殊条件（水电站贴水）预览也标红
        cond_reason = None
        if name in gamedata.STATIONS_RAW:
            cond = getattr(tower_type, "condition_kind", None)
            if cond == "water_adjacent" and not game.water_adjacent(x, z):
                cond_reason = "水电站须邻接水域"
        # 电池异型邻接拒绝预览
        if name in gamedata.BATTERIES_RAW:
            for dx, dz in power_mod.DXDZ:
                nb = game.towers_by_cell.get((x + dx, z + dz))
                if nb is not None and getattr(nb, "power_kind", None) == "battery" \
                        and nb.type_name != name:
                    cond_reason = "异型电池不可混接"
                    break
        valid = reason is None and cond_reason is None
        ok = valid and game.money >= game.power_cost(name)
        bw, bh, bd, by = tower_type.body_dims()
        if is_3d:
            c = color(*uc.PLACE_PREVIEW_VALID_COLOR) if ok else color(*uc.PLACE_PREVIEW_INVALID_COLOR)
            set_alpha(uc.PLACE_PREVIEW_ALPHA_VALID if ok else uc.PLACE_PREVIEW_ALPHA_INVALID)
            draw_cube(vec3(x + 0.5, gy + 0.03, z + 0.5), 0.96, 0.05, 0.96, c)
            draw_cube(vec3(x + 0.5, gy + by, z + 0.5), bw, bh, bd, c)
            set_alpha(1.0)
            if not valid:
                self._draw_blocker_marker(game, blocker or (x + 0.5, gy, z + 0.5))
        else:
            self._draw_2d_preview(x, z, 0.0, ok)

    def _draw_blocker_marker(self, game, blocker):
        """把"为什么红"标到阻挡单位所在格子（敌人/已有塔）。

        远 zoom 下敌人只有几个像素；敌人还可能在隧道/拱洞内（地表看不到），
        所以除红色底板外加一根短光柱，穿出地形便于定位。
        """
        if blocker is None:
            return
        fx, fz = math.floor(blocker[0]), math.floor(blocker[2])
        gy = game.universe.surface_height_at(fx, fz) + 1.0
        c = color(*ui_config.PLACE_PREVIEW_INVALID_COLOR)
        set_alpha(ui_config.PLACE_PREVIEW_ALPHA_INVALID)
        draw_cube(vec3(fx + 0.5, gy + 0.06, fz + 0.5), 0.96, 0.06, 0.96, c)
        set_alpha(1.0)
        set_alpha(0.45)
        draw_cube(vec3(fx + 0.5, gy + 1.3, fz + 0.5), 0.14, 2.6, 0.14, c)
        set_alpha(1.0)

    def _draw_belt_shape(self, game, kind, direction, cx, y, cz, c):
        """按带型在 (cx,y,cz) 处画传送带示意（预览与实塔共用几何）。

        仅画造型，颜色/透明度由调用方设置。kind ∈ belt/splitter/bridge。
        """
        if kind == "bridge":
            da, db = BRIDGE_LANES[direction % 4]
            # 两条正交 lane：沿其轴向画长条；第二条抬高以示立交
            self._draw_lane_strip(da, cx, y, cz, c)
            self._draw_lane_strip(db, cx, y + 0.22, cz, c)
            return
        # belt / splitter：底部主体扁盒
        draw_cube(vec3(cx, y, cz), 0.9, 0.1, 0.9, c)
        if kind == "splitter":
            d = direction % 4
            # 输入箭头（朝输入侧，即反方向）+ 两路输出箭头（左右各 90°）
            _ix, _iz = -DXDZ[d][0], -DXDZ[d][1]
            draw_cube(vec3(cx + _ix * 0.3, y + 0.09, cz + _iz * 0.3), 0.16, 0.06, 0.16, c)
            for od in (belts_mod.left(d), belts_mod.right(d)):
                draw_cube(vec3(cx + DXDZ[od][0] * 0.3, y + 0.09, cz + DXDZ[od][1] * 0.3),
                          0.16, 0.06, 0.16, c)
        else:
            d = direction % 4
            draw_cube(vec3(cx + DXDZ[d][0] * 0.3, y + 0.09, cz + DXDZ[d][1] * 0.3),
                      0.16, 0.06, 0.16, c)

    def _draw_lane_strip(self, lane_dir, cx, y, cz, c):
        """桥单条 lane 的扁长条（沿 lane_dir 轴向）。"""
        if lane_dir in (belts_mod.E, belts_mod.W):
            draw_cube(vec3(cx, y, cz), 0.9, 0.08, 0.22, c)
        else:
            draw_cube(vec3(cx, y, cz), 0.22, 0.08, 0.9, c)

    def _draw_2d_preview(self, x, z, rng, ok):
        """2D 视图放置预览：格子矩形 + 射程圆线。

        camera_extra 在 begin_camera2d 世界变换内被调用，与
        _render_entities_2d 同约定（世界坐标，z 当屏幕 y）。
        """
        uc = ui_config
        set_alpha(uc.PLACE_PREVIEW_ALPHA_VALID if ok else uc.PLACE_PREVIEW_ALPHA_INVALID)
        c = color(*uc.PLACE_PREVIEW_VALID_COLOR) if ok else color(*uc.PLACE_PREVIEW_INVALID_COLOR)
        draw_rect_v(vec2(x + 0.05, z + 0.05), vec2(0.9, 0.9), c)
        set_alpha(1.0)
        if rng > 0:
            set_alpha(uc.PLACE_PREVIEW_RANGE_ALPHA)
            draw_circle_lines_v(vec2(x + 0.5, z + 0.5), rng, color(*uc.PLACE_PREVIEW_RANGE_COLOR))
            set_alpha(1.0)

    def render_dismantle_highlight(self, game):
        """渲染拆除模式高亮（按各塔自身箱体几何包住塔身）"""
        # 仅 3D 相机绘制：2D 正交投影下 DrawCube 是 3D 图元，画不出正确高亮。
        # 与 render_block_edit_preview 一致，2D 交由地形渲染覆盖（history#BUG-086）。
        if not game.camera.is_3d():
            return
        uc = ui_config
        color_val = uc.DISMANTLE_HIGHLIGHT_COLOR
        for tower in game.towers:
            pos = tower.position
            # 按塔实际足迹取箱体（开采塔默认用 footprint_min 会画小、包不住真实平台，history#BUG-087）
            bw, bh, bd, by = tower.type_def.body_dims(getattr(tower, "footprint", None))
            draw_cube((pos[0], pos[1] + by, pos[2]), bw + 0.1, bh + 0.1, bd + 0.1, color_val)

    def _render_block_bar(self, game, bar_y):
        """放置模式的方块选择栏（复用塔栏分段样式，布局与 block_bar_hit 同构）。"""
        uc = ui_config
        self._entity._block_bar_rects = []
        seg_x = 10
        ui.renderer.draw_text("Blocks:", seg_x, bar_y + 8, uc.HUD_SMALL_TEXT_SIZE,
                  color(*uc.HUD_TEXT_TOOL))
        seg_x += ui.renderer.measure_text("Blocks:", uc.HUD_SMALL_TEXT_SIZE) + 10
        for i, bdef in enumerate(get_placeable_blocks()):
            label = bdef.name
            seg_text = f"[{i + 1}]{label}"
            seg_w = ui.renderer.measure_text(seg_text, uc.HUD_SMALL_TEXT_SIZE) + 8
            seg_y, seg_h = bar_y + 5, 20
            selected = (game.selected_block_id == bdef.id)
            if selected:
                seg_bg = uc.TOWER_BAR_SELECTED_BG
            else:
                seg_bg = uc.TOWER_BAR_SEG_BG
            draw_rect(seg_x, seg_y, seg_w, seg_h, color(*seg_bg))
            if selected:
                draw_rect_lines(rect(seg_x, seg_y, seg_w, seg_h), 1,
                                color(*uc.TOWER_BAR_SELECTED_BORDER))
            ui.renderer.draw_text(seg_text, seg_x + 4, seg_y + 4, uc.HUD_SMALL_TEXT_SIZE,
                      color(*uc.HUD_TEXT_TOOL))
            self._entity._block_bar_rects.append((seg_x, seg_y, seg_w, seg_h, bdef.id))
            seg_x += seg_w + 4

    def block_bar_hit(self, mx, my):
        """方块选择栏鼠标命中：返回方块 ID 或 None。"""
        for rx, ry, rw, rh, block_id in getattr(self._entity, "_block_bar_rects", []):
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                return block_id
        return None

    def _render_belt_bar(self, game, bar_y):
        """布带模式的传送带选择栏（复用塔栏分段样式，布局与 belt_bar_hit 同构）。"""
        uc = ui_config
        self._entity._belt_bar_rects = []
        seg_x = 10
        ui.renderer.draw_text("Belts:", seg_x, bar_y + 8, uc.HUD_SMALL_TEXT_SIZE,
                  color(*uc.HUD_TEXT_TOOL))
        seg_x += ui.renderer.measure_text("Belts:", uc.HUD_SMALL_TEXT_SIZE) + 10
        for i, kind in enumerate(("belt", "splitter", "bridge")):
            bdef = gamedata.BELTS_RAW.get(kind, {})
            label = bdef.get("name_cn", kind)
            missing = [t for t in bdef.get("requires_tech", []) if not game.research.has_tech(t)]
            seg_text = f"[{i + 1}]{label}" + (" (lock)" if missing else "")
            seg_w = ui.renderer.measure_text(seg_text, uc.HUD_SMALL_TEXT_SIZE) + 8
            seg_y, seg_h = bar_y + 5, 20
            selected = (game.selected_belt == kind)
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
            self._entity._belt_bar_rects.append((seg_x, seg_y, seg_w, seg_h, kind))
            seg_x += seg_w + 4

    def belt_bar_hit(self, mx, my):
        """传送带选择栏鼠标命中：返回带型（belt/splitter/bridge）或 None。"""
        for rx, ry, rw, rh, kind in getattr(self._entity, "_belt_bar_rects", []):
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                return kind
        return None

    def _power_options(self, game):
        """电力模式可选类型（与 game._power_options 一致，避免重复）。"""
        opts = list(gamedata.WIRES_RAW.keys())
        opts += list(gamedata.STATIONS_RAW.keys())
        opts += list(gamedata.BATTERIES_RAW.keys())
        return opts

    def _power_label(self, name):
        """电力类型显示名。"""
        if name in gamedata.WIRES_RAW:
            return gamedata.WIRES_RAW[name].get("name_cn", name)
        if name in gamedata.STATIONS_RAW:
            return gamedata.STATIONS_RAW[name].get("name_cn", name)
        if name in gamedata.BATTERIES_RAW:
            return gamedata.BATTERIES_RAW[name].get("name_cn", name)
        return name

    def _power_requires(self, name):
        """电力类型科技前置。"""
        if name in gamedata.WIRES_RAW:
            return gamedata.WIRES_RAW[name].get("requires_tech", [])
        if name in gamedata.STATIONS_RAW:
            return gamedata.STATIONS_RAW[name].get("requires_tech", [])
        if name in gamedata.BATTERIES_RAW:
            return gamedata.BATTERIES_RAW[name].get("requires_tech", [])
        return []

    def _render_power_bar(self, game, bar_y):
        """电力模式的电线/电站/电池选择栏（分段样式，布局与 power_bar_hit 同构）。

        history#R22-powerbar：11 个选项（3 线 + 6 电站 + 2 电池）带 " (lock)"
        后缀时总宽 ~1290px，默认 1280 下最后一段"锂电池 (lock)"被屏右裁掉
        （720 最小窗口更甚，6 段出屏）。改为两段式：
          1) 先按完整文案排版；超出可用宽度就去掉 " (lock)" 后缀（锁定已由
             深色底 + 点击 toast 表达），通常即可放下；
          2) 仍放不下时在屏右前停止并补 "…"，未绘制的段不写命中矩形。
        1280 下 1) 即放得下，所有选项恢复完整可见/可点。
        """
        uc = ui_config
        self._entity._power_bar_rects = []
        seg_x = 10
        ui.renderer.draw_text("Power:", seg_x, bar_y + 8, uc.HUD_SMALL_TEXT_SIZE,
                  color(*uc.HUD_TEXT_TOOL))
        seg_x += ui.renderer.measure_text("Power:", uc.HUD_SMALL_TEXT_SIZE) + 10
        available = rl.GetScreenWidth() - 6

        entries = []
        for i, name in enumerate(self._power_options(game)):
            missing = [t for t in self._power_requires(name)
                       if not game.research.has_tech(t)]
            # 仅前 9 项标数字热键（game.py 电力模式键处理只支持 1..9）；
            # 电池等后续项仅鼠标点选，不显示不存在的热键（history#BUG-088）。
            seg_label = (f"[{i + 1}]" if i < 9 else "") + self._power_label(name)
            entries.append((name, seg_label, bool(missing)))

        def _rows(with_lock):
            out = []
            for name, seg_label, missing in entries:
                text = seg_label + (" (lock)" if with_lock and missing else "")
                out.append((name, text, missing,
                            ui.renderer.measure_text(text,
                                                     uc.HUD_SMALL_TEXT_SIZE) + 8))
            return out

        rows = _rows(True)
        if seg_x + sum(w + 4 for _n, _t, _m, w in rows) - 4 > available:
            rows = _rows(False)
        seg_y, seg_h = bar_y + 5, 20
        for name, seg_text, missing, seg_w in rows:
            if seg_x + seg_w > available:
                ui.renderer.draw_text("…", seg_x, bar_y + 8,
                                      uc.HUD_SMALL_TEXT_SIZE,
                                      color(*uc.HUD_TEXT_DIM))
                break
            selected = (game.selected_power == name)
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
            self._entity._power_bar_rects.append((seg_x, seg_y, seg_w, seg_h, name))
            seg_x += seg_w + 4

    def power_bar_hit(self, mx, my):
        """电力选择栏鼠标命中：返回电力类型名（电线/电站/电池）或 None。"""
        for rx, ry, rw, rh, name in getattr(self._entity, "_power_bar_rects", []):
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                return name
        return None

    def _render_power_summary(self, game, bar_y):
        """电网摘要行（电力模式下显示活动组件/电压/发电/损耗/弃电/跳闸）。"""
        uc = ui_config
        st = getattr(game, "power_state", None)
        if st is None:
            return
        s = st.summarize()
        txt = (f"电网: 发电 {_fmt_power(s['generation_w'])} | "
               f"充电 {_fmt_power(s['charge_w'])} | "
               f"损耗 {_fmt_power(s['loss_w'])} | "
               f"弃电 {_fmt_power(s['waste_w'])} | "
               f"跳闸 {s['tripped']} 段")
        if s.get("warnings"):
            txt += f" | 告警 {s['warnings']}"
        # 抬到研究摘要行（bar_y-22）之上，避免两行 2px 间距内的字形重叠（history#BUG-136）
        ui.renderer.draw_text(txt, 10, bar_y - 36, uc.HUD_TINY_TEXT_SIZE, color(200, 220, 255))

    def render_block_edit_preview(self, game):
        """挖掘/放置模式的方块编辑预览（仅 3D 相机绘制，2D 由地形渲染覆盖）。"""
        uc = ui_config
        if not game.camera.is_3d():
            return
        if game.interaction_mode == "dig":
            # 与 _try_dig_block 同源：预览射线命中的那一格，而不是通行列顶
            # （敌人隧道列顶覆盖层会低于悬垂，避免高亮/挖掘落进洞里）。
            cell = game.camera.screen_to_block(rl.GetMouseX(), rl.GetMouseY())
            if cell is None:
                return
            x, y, z = cell
            top_id = game.universe.get_block(x, y, z)
            bdef = get_block_by_name(BLOCK_NAME.get(top_id, "air"))
            harvestable = (bdef is not None and bdef.harvest_material is not None)
            c = color(*uc.PLACE_PREVIEW_VALID_COLOR) if harvestable \
                else color(*uc.PLACE_PREVIEW_INVALID_COLOR)
            set_alpha(uc.PLACE_PREVIEW_ALPHA_VALID if harvestable
                      else uc.PLACE_PREVIEW_ALPHA_INVALID)
            sz = uc.BLOCK_EDIT_PREVIEW_CUBE_SIZE
            # 方块 y 占 [y, y+1]，中心 y+0.5；略放大让高亮面探出地形，
            # 否则整格嵌在实心体里会被深度遮挡（侧脸命中尤其明显）。
            draw_cube(vec3(x + 0.5, y + 0.5, z + 0.5), sz[0], sz[1], sz[2], c)
            set_alpha(1.0)
        else:  # place
            if game.selected_block_id is None:
                return
            wx, _wy, wz = game.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
            bdef = get_block_by_name(BLOCK_NAME.get(game.selected_block_id, "air"))
            if bdef is None or not bdef.placeable:
                return
            # _is_valid_placement 需要落脚高度 stand_y（三参必填），
            # 原两参调用每帧抛 TypeError 崩溃（history#BUG-005），与 game.py 放置路径
            # 一致地用 stand_y_for_hit 取列顶+1 / 洞底。
            stand_y = game.universe.stand_y_for_hit(x, z, _wy)
            valid = game.is_valid_placement(x, z, stand_y)
            mat = bdef.place_material or bdef.harvest_material
            has_mat = bool(mat) and game.inventory.get_material(mat) + 1e-9 >= material_unit_mass_kg(mat)
            ok = valid and has_mat
            c = color(*uc.PLACE_PREVIEW_VALID_COLOR) if ok \
                else color(*uc.PLACE_PREVIEW_INVALID_COLOR)
            set_alpha(uc.PLACE_PREVIEW_ALPHA_VALID if ok
                      else uc.PLACE_PREVIEW_ALPHA_INVALID)
            # 放置方块占 [surface+1, surface+2]，中心 surface+1.5；
            # 原用 +1.0 使幽灵半格陷入地面，误导落点。
            y = game.universe.surface_height_at(x, z) + 1.5
            sz = uc.PLACE_PREVIEW_CUBE_SIZE
            draw_cube(vec3(x + 0.5, y, z + 0.5), sz[0], sz[1], sz[2], c)
            set_alpha(1.0)
