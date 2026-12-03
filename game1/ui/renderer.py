"""
ui/renderer.py - UI 渲染器（7.4.3 自 ui_renderer.py 迁入 ui/ 包）
从 Game 类中提取的所有 UI 渲染逻辑（HUD、面板、公告、结束界面）
"""

import raylib as rl
import math
import config
import gamedata
import tech_tree as tt
import ui_config
from sim.entities import Tower, Enemy, Projectile, Pickup, Base, TOWER_TYPES, ENEMY_TYPES
from items import (
    MATERIAL_NAMES_CN, MATERIAL_COLORS,
    WEAPON_TYPES, TOOL_TYPES, PROCESS_RECIPES,
    can_craft_weapon, can_craft_tool, item_volume, item_mass_kg,
    material_volume_m3, format_mass, format_volume,
)
from blocks import BLOCK_NAME, get_block_by_name, get_placeable_blocks
import sim.logistics as belts_mod
from sim.logistics import Belt, DXDZ, BRIDGE_LANES
import sim.power as power_mod
from rl_utils import (color, draw_circle_lines_v, draw_circle_v, draw_cube,
                      draw_rect, draw_rect_lines, draw_rect_v, draw_ring_3d,
                      draw_text, draw_text_centered, measure_text, rect,
                      set_alpha, vec2, vec3)


def _fmt_power(w):
    """功率显示：<1kW→W，<1MW→kW，否则 MW。"""
    if w >= 1_000_000:
        return f"{w / 1_000_000:.2f}MW"
    if w >= 1000:
        return f"{w / 1000:.1f}kW"
    return f"{w:.0f}W"


def fit_text(text, max_w, font_size):
    """单行文本截到 max_w 内（超出以 "…" 结尾）；max_w<=0 时整体省略。

    面板行/旁注的通用宽度保护（history#R32-panel-overflow）：长工具清单、
    多科技前置列表、长敌人类型串等单行文本原先直接 draw_text，会把字画到
    面板边框外、盖在遮罩与世界画面上。
    """
    if max_w <= 0:
        return ""
    if measure_text(text, font_size) <= max_w:
        return text
    out = text
    while out and measure_text(out + "…", font_size) > max_w:
        out = out[:-1]
    return (out + "…") if out else ""


def compose_footer(close_text, parts, max_w, font_size, sep=" · "):
    """按优先级拼面板脚注：close_text 永远保留，放不下时从后往前丢 parts。

    与 fit_text 的分工：fit_text 从右端硬截，会把"G/Esc 关闭"这类关窗提示
    一起截掉（history#R35-footer）；脚注里关窗键是必须可见的，所以先按
    优先级裁掉可选片段（右键语义/滚轮提示…），最后才用 fit_text 兜底。
    """
    parts = list(parts)
    while True:
        text = sep.join(parts + [close_text])
        if measure_text(text, font_size) <= max_w or not parts:
            return fit_text(text, max_w, font_size)
        parts.pop()


def _material_order(d):
    """材料按 data/recipes.json 定义顺序展示，未定义名兜底排后。"""
    known = [m for m in MATERIAL_NAMES_CN if m in d]
    extra = sorted(m for m in d if m not in MATERIAL_NAMES_CN)
    return [(m, d[m]) for m in known + extra]


def _item_label_color(kind, name):
    """物品行标签颜色：材料取配色，武器取兵种色，其余灰。"""
    if kind == "materials":
        return MATERIAL_COLORS.get(name, (200, 200, 200))
    if kind == "weapons":
        return WEAPON_TYPES[name].color
    return (180, 180, 200)


def _item_cn(kind, name):
    """物品行显示名：材料/武器/工具的中文名。"""
    if kind == "materials":
        return MATERIAL_NAMES_CN.get(name, name)
    if kind == "weapons":
        return WEAPON_TYPES[name].label_cn
    return TOOL_TYPES[name].label_cn


def _recipe_cn(rec):
    """加工配方显示名：'原料→产物'。"""
    in_cn = MATERIAL_NAMES_CN.get(rec["in"], rec["in"])
    out_cn = MATERIAL_NAMES_CN.get(rec["out"], rec["out"])
    return f"{in_cn}→{out_cn}"


def _build_item_rows(side, source, empty_hint, header_color, na_color,
                     px, mid, top, bot, row_h, head_h, trailing, scroll=0):
    """按材料/武器/工具三段展开双栏物品行（仓储/加工面板共用）。

    source: kind → [(name, count)]；trailing 追加到每行末尾（加工面板传
    (None,) 占位 rkey，仓储面板传 ()）。kind/name 为 None 的行是段标题或
    空占位，不可点击。

    scroll：跳过前 N 行（滚轮翻页，单位是"行"，段标题也算一行）。返回
    (rows, max_scroll)：max_scroll = 全部行数与可见容量之差，调用方据此
    夹取滚动量并决定是否显示"滚轮翻页"提示。容量按 bot 逐行累加实际高度
    判定，与渲染完全同源（render/hit 共用本函数）。
    """
    x = px + 14 if side == "left" else px + mid + 14
    w = mid - 28
    specs = []          # (kind, name, count, label, color, h) —— 无坐标
    any_item = False
    for kind, header in (("materials", "材料"), ("weapons", "武器"),
                         ("tools", "工具")):
        specs.append((None, None, 0, header, header_color, head_h))
        for name, count in source(kind):
            if count <= 0:
                continue
            any_item = True
            cn = _item_cn(kind, name)
            if kind == "materials":
                vol = material_volume_m3(name, count)
                label = f"{cn} {format_mass(count)}  ·{format_volume(vol)}"
            else:
                vol = item_volume(name) * count
                label = (f"{cn} x{int(count)}"
                         f"（{format_mass(item_mass_kg(name) * count)}）"
                         f"  ·{format_volume(vol)}")
            specs.append((kind, name, count, label,
                          _item_label_color(kind, name), row_h))
    if not any_item:
        specs = [(None, None, 0, empty_hint, na_color, row_h)]

    # 可见容量（按实际行高累计到 bot），与渲染同源
    used = 0
    fit = 0
    for spec in specs:
        if top + used + spec[5] > bot:
            break
        used += spec[5]
        fit += 1
    max_scroll = max(0, len(specs) - fit)
    scroll = max(0, min(int(scroll), max_scroll))

    out_rows = []
    cy = top
    for kind, name, count, label, lcolor, h in specs[scroll:scroll + fit]:
        out_rows.append((side, kind, name, count, label, lcolor,
                         x, cy, w, h) + trailing)
        cy += h
    return out_rows, max_scroll


def _storage_tower_source(game, kind):
    """仓储面板左列来源：塔内存储（材料按定义序 / 武器 / 工具）。"""
    st = game.storage_tower.storage if game.storage_tower else None
    if not st:
        return []
    if kind == "tools":
        return [(t, 1) for t in sorted(st["tools"])]
    return _material_order(st[kind]) if kind == "materials" \
        else list(st[kind].items())


def _storage_inv_source(game, kind):
    """仓储面板右列来源：背包（材料按定义序 / 武器 / 工具）。"""
    inv = game.inventory
    if kind == "tools":
        return [(t, 1) for t in sorted(inv.tools)]
    return _material_order(inv.materials) if kind == "materials" \
        else list(inv.weapons.items())


def _processing_tower_source(game, kind):
    """加工面板左列来源：加工塔内存储。"""
    tower = game.processing_tower
    pt = tower.processing if tower else None
    if not pt:
        return []
    if kind == "tools":
        return [(t, 1) for t in sorted(pt["tools"])]
    return _material_order(pt[kind]) if kind == "materials" \
        else list(pt[kind].items())


def _processing_inv_source(game, kind):
    """加工面板右列来源：背包。"""
    inv = game.inventory
    if kind == "tools":
        return [(t, 1) for t in sorted(inv.tools)]
    return _material_order(inv.materials) if kind == "materials" \
        else list(inv.weapons.items())


class UIRenderer:
    """游戏 UI 渲染器，与 Game 分离以保持单一职责。

    7.4.2 起各管线（hud/panels_inv/panels_world/preview）显式持有本实例
    （self._entity）并直接读写状态字段；Stage 6 删除全部一行委托后，
    行为与方法全部落在四个管线对象上，本类仅保留惰性挂载与状态初始化。
    """

    def __init__(self):
        self._tower_bar_rects = []
        self._speed_bar_rects = []
        self._tower_hover_cache = None
        self._block_bar_rects = []
        self._belt_bar_rects = []
        self._power_bar_rects = []

    @property
    def hud(self):
        """ui/hud 行为（惰性挂载）。"""
        b = self.__dict__.get("hud")
        if b is None:
            from ui.hud import HudUI
            b = HudUI(self)
            self.__dict__["hud"] = b
        return b

    @property
    def panels_inv(self):
        """ui/panels_inventory 行为（惰性挂载）。"""
        b = self.__dict__.get("panels_inv")
        if b is None:
            from ui.panels_inventory import InventoryPanelsUI
            b = InventoryPanelsUI(self)
            self.__dict__["panels_inv"] = b
        return b

    @property
    def panels_world(self):
        """ui/panels_world 行为（惰性挂载）。"""
        b = self.__dict__.get("panels_world")
        if b is None:
            from ui.panels_world import WorldPanelsUI
            b = WorldPanelsUI(self)
            self.__dict__["panels_world"] = b
        return b

    @property
    def preview(self):
        """ui/preview 行为（惰性挂载）。"""
        b = self.__dict__.get("preview")
        if b is None:
            from ui.preview import PreviewUI
            b = PreviewUI(self)
            self.__dict__["preview"] = b
        return b