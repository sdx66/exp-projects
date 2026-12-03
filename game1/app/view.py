"""app/view.py - GameView：UI 唯一读入口（7.4.5，arch-m4）。

GameView 是 Game 的**显式只读投影**：UI（ui/**）经 `game.<attr>` 读状态时
形参保留 `game` 名、实际传入 GameView。规则：
- 禁止 `__getattr__` / `__getattribute__` 动态代理；
- 属性一律动态 `self._game.<attr>` 委托，**不缓存子对象**（读档/重开替换
  容器后视图即时反映）；
- 暴露面 = `SURFACE`（tests/test_game_view.py AST 扫描强制 ui 访问 ⊆ 此集）；
- `GameView.ui` 返回 `UiState`（唯一可变通路）；`spawner_panel_page` 不在
  投影表面（无 setter，翻页走 `view.ui.spawner_panel_page` 写点）；
- `view.dispatch(cmd)`（7.5.2a）：UI 变更动作唯一写入口——转发
  `ctx.commands`（AppCommandBus），不在只读集合之外另开写点。
"""

from __future__ import annotations

# UI 可读表面（58 属性 + 12 方法 + ui/UiState 通路；AST 测试校验）
SURFACE = frozenset({
    # ── 状态/容器 ──
    "universe", "camera", "minimap", "settings", "inventory", "research",
    "base", "towers", "enemies", "projectiles", "pickups", "belts", "wires",
    "spawners", "wave", "money", "score", "game_time", "towers_by_cell",
    "storage_tower", "processing_tower",
    "dig_progress_time", "dig_progress_total", "dig_progress_target",
    "state", "power_state",
    # ── UI 状态 ──
    "ui", "interaction_mode", "selected_tower_type", "selected_weapon",
    "selected_block_id", "selected_belt", "selected_power",
    "selected_mining_footprint", "placing_tower", "placing_belt",
    "placing_wire", "belt_direction", "placement_position", "power_kind_sel",
    "craft_panel_open", "weapon_panel_open", "storage_panel_open",
    "processing_panel_open", "spawner_panel_open", "settings_panel_open",
    "toast_message", "toast_timer", "wave_announcement_timer", "fps",
    "speed_index", "save_menu_scroll", "save_menu_index", "save_menu_error",
    "save_menu_confirm_delete", "save_menu_items", "settings_row",
    "settings_rows",
    # ── 方法 ──
    "tower_at_cell", "cursor_on_minimap", "footprint_cells_for", "belt_cost",
    "belt_placement_reason", "placement_block_reason",
    "footprint_placement_reason", "wire_placement_reason", "power_cost",
    "water_adjacent", "is_valid_placement", "save_menu_geometry",
    "dispatch", "path_variants",
})


class GameView:
    """Game 显式只读投影（UI 唯一读入口；无 __getattr__ 代理）。"""

    def __init__(self, game):
        self._game = game

    # ── 状态/容器（动态委托，不缓存子对象）─────────────────────
    @property
    def universe(self):
        return self._game.universe

    @property
    def camera(self):
        return self._game.camera

    @property
    def minimap(self):
        return self._game.minimap

    @property
    def settings(self):
        return self._game.settings

    @property
    def inventory(self):
        return self._game.inventory

    @property
    def research(self):
        return self._game.research

    @property
    def base(self):
        return self._game.base

    @property
    def towers(self):
        return self._game.towers

    @property
    def enemies(self):
        return self._game.enemies

    @property
    def projectiles(self):
        return self._game.projectiles

    @property
    def pickups(self):
        return self._game.pickups

    @property
    def belts(self):
        return self._game.belts

    @property
    def wires(self):
        return self._game.wires

    @property
    def spawners(self):
        return self._game.spawners

    @property
    def wave(self):
        return self._game.wave

    @property
    def money(self):
        return self._game.money

    @property
    def score(self):
        return self._game.score

    @property
    def game_time(self):
        return self._game.game_time

    @property
    def towers_by_cell(self):
        return self._game.towers_by_cell

    @property
    def storage_tower(self):
        return self._game.storage_tower

    @property
    def processing_tower(self):
        return self._game.processing_tower

    @property
    def dig_progress_time(self):
        return self._game.dig_progress_time

    @property
    def dig_progress_total(self):
        return self._game.dig_progress_total

    @property
    def dig_progress_target(self):
        return self._game.dig_progress_target

    @property
    def state(self):
        """当前相位（Game.state ← _ctx.ui.state；hud 悬停判定用）。"""
        return self._game.state

    @property
    def power_state(self):
        """电网状态（Game.power_state ← _ctx.sim.power_state；电网摘要用）。"""
        return self._game.power_state

    def path_variants(self):
        """渲染用路径变体投影：{(sid, type_name, idx): PathData}。

        只递出渲染真正需要的只读快照（minimap 叠线/计数），不把 Pathfinder
        对象本身暴露到 UI 表面——否则 UI 能顺手调 request_variants() /
        force_build() 之类的构建入口，绕过"投影只读"的约定。
        （tests/test_game_view.py 的 SURFACE 校验会强制本方法登记在册。）
        """
        return self._game.pathfinder.render_paths()

    # ── UI 状态（写点收敛到 view.ui.*）─────────────────────────
    @property
    def ui(self):
        """UiState（唯一可变通路；翻页写 view.ui.spawner_panel_page）。"""
        return self._game._ctx.ui

    @property
    def interaction_mode(self):
        return self._game.interaction_mode

    @property
    def selected_tower_type(self):
        return self._game.selected_tower_type

    @property
    def selected_weapon(self):
        return self._game.selected_weapon

    @property
    def selected_block_id(self):
        return self._game.selected_block_id

    @property
    def selected_belt(self):
        return self._game.selected_belt

    @property
    def selected_power(self):
        return self._game.selected_power

    @property
    def selected_mining_footprint(self):
        return self._game.selected_mining_footprint

    @property
    def placing_tower(self):
        return self._game.placing_tower

    @property
    def placing_belt(self):
        return self._game.placing_belt

    @property
    def placing_wire(self):
        return self._game.placing_wire

    @property
    def belt_direction(self):
        return self._game.belt_direction

    @property
    def placement_position(self):
        return self._game.placement_position

    @property
    def power_kind_sel(self):
        return self._game.power_kind_sel

    @property
    def craft_panel_open(self):
        return self._game.craft_panel_open

    @property
    def weapon_panel_open(self):
        return self._game.weapon_panel_open

    @property
    def storage_panel_open(self):
        return self._game.storage_panel_open

    @property
    def processing_panel_open(self):
        return self._game.processing_panel_open

    @property
    def spawner_panel_open(self):
        return self._game.spawner_panel_open

    @property
    def settings_panel_open(self):
        return self._game.settings_panel_open

    @property
    def toast_message(self):
        return self._game.toast_message

    @property
    def toast_timer(self):
        return self._game.toast_timer

    @property
    def wave_announcement_timer(self):
        return self._game.wave_announcement_timer

    @property
    def fps(self):
        return self._game.fps

    @property
    def speed_index(self):
        return self._game.speed_index

    @property
    def save_menu_scroll(self):
        return self._game.save_menu_scroll

    @property
    def save_menu_index(self):
        return self._game.save_menu_index

    @property
    def save_menu_error(self):
        return self._game.save_menu_error

    @property
    def save_menu_confirm_delete(self):
        return self._game.save_menu_confirm_delete

    @property
    def save_menu_items(self):
        return self._game.save_menu_items

    @property
    def settings_row(self):
        return self._game.settings_row

    @property
    def settings_rows(self):
        return self._game.settings_rows

    # ── 方法（显式委托）────────────────────────────────────────
    def tower_at_cell(self, x, z, tol=0.6):
        return self._game.tower_at_cell(x, z, tol=tol)

    def cursor_on_minimap(self):
        return self._game.cursor_on_minimap()

    def footprint_cells_for(self, ax, az, footprint):
        return self._game.footprint_cells_for(ax, az, footprint)

    def belt_cost(self, kind):
        return self._game.belt_cost(kind)

    def belt_placement_reason(self, x, z):
        return self._game.belt_placement_reason(x, z)

    def placement_block_reason(self, x, z, stand_y):
        return self._game.placement_block_reason(x, z, stand_y)

    def footprint_placement_reason(self, ax, az, footprint, stand_y):
        return self._game.footprint_placement_reason(ax, az, footprint, stand_y)

    def wire_placement_reason(self, x, z):
        return self._game.wire_placement_reason(x, z)

    def power_cost(self, name):
        return self._game.power_cost(name)

    def water_adjacent(self, x, z):
        return self._game.water_adjacent(x, z)

    def is_valid_placement(self, x, z, stand_y):
        return self._game.is_valid_placement(x, z, stand_y)

    def save_menu_geometry(self):
        return self._game.save_menu_geometry()

    def dispatch(self, cmd):
        """UI 变更动作唯一写入口（7.5.2a）：转发 ctx.commands（AppCommandBus）。
        返回 CommandResult（研究提示已当场 toast，不由 UI 处理）。"""
        return self._game._ctx.commands.dispatch(cmd)