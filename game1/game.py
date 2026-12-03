"""
game.py - 主游戏循环与状态机
管理：游戏状态、波次系统、塔放置、敌人管理、输入处理
"""

import raylib as rl
import config
import gamedata
from sim.entities import (Tower, Enemy, Pickup, Base, EnemyGrid,
                      TOWER_TYPES, ENEMY_TYPES)
from sim.state.research import ResearchState
from sim.state.player import PlayerState, DigProgress
from sim.state.waves import WaveState
from sim.state.entities import EntityStore
from sim.state.sim import SimState
from sim.systems.simulation import Simulation
from sim.systems.research import ResearchService
from sim.events import (BaseDestroyed, ResearchNotice, SpawnerActivated,
                        TowerDestroyed)
from fixed_step import FixedStepClock
from app.context import GameContext
from items import (
    Inventory, MATERIAL_NAMES_CN,
    WEAPON_TYPES, TOOL_TYPES, PROCESS_RECIPES,
    can_process, process, can_craft_weapon, craft_weapon,
    can_craft_tool, craft_tool,
    material_amount_text, best_player_dig_speed_mult,
)
from blocks import (BLOCK_ID, BLOCK_NAME, get_block_by_name,
                    get_placeable_blocks, get_block as get_block_def)
from log import get_logger

log = get_logger("game")


# 加工面板按键顺序（1..9,0）：先加工 → 再武器 → 再工具（顺序即 data/recipes.json 中的顺序）
CRAFT_ACTIONS = (
    [("process", k) for k in gamedata.PROCESS_RECIPES]
    + [("weapon", k) for k in gamedata.WEAPONS_RAW]
    + [("tool", k) for k in gamedata.TOOLS_RAW]
)


# GameState 状态机（7.3.8 移 app/state.py，本处 re-export 兼容历史调用）
from app.state import GameState  # noqa: E402  (装配层引用，避免循环 import)

# SpawnerRuntime re-export（7.2.3 迁 sim.state.waves；game 保持兼容导出，
# 测试/调用方 `from game import SpawnerRuntime` 不破）
from sim.state.waves import SpawnerRuntime  # noqa: E402  (兼容 re-export)


class Game:
    """游戏主类"""

    @property
    def waves(self):
        """波次/刷怪服务（惰性挂载；7.2.6f 迁 sim 并显式注入 14 依赖，无代理）。"""
        svc = self.__dict__.get("waves")
        if svc is None:
            from sim.systems.waves import WavesService
            svc = WavesService(wave_state=self.wave_state,
                               entities=self.entities,
                               player=self.player,
                               universe=self.universe,
                               base=self.base,
                               pathfinder=self.pathfinder)
            self.__dict__["waves"] = svc
        return svc

    @property
    def placement(self):
        """放置服务（惰性挂载；7.2.6d 起经 GameContext 装配，无代理）。"""
        return self._ctx.placement

    @property
    def interaction(self):
        """世界交互服务（惰性挂载；7.2.6c 起经 GameContext 装配，无代理）。"""
        return self._ctx.world_interaction

    @property
    def panels(self):
        """panels 服务（惰性挂载；7.2.6b 起经 GameContext 装配，无代理）。"""
        return self._ctx.panels

    @property
    def input(self):
        """input 服务（惰性挂载；7.2.6e 起经 GameContext 装配，无代理）。"""
        return self._ctx.input

    @property
    def save_menu(self):
        """save_menu 服务（惰性挂载；7.2.6a 起经 GameContext 装配，无代理）。"""
        return self._ctx.save_menu

    # ─── 研究（7.1：ResearchState 所有权） ─────────────────────
    # 7.1.4 已删除 unlocked_tech/base_research 兼容属性与全部研究 wrapper：
    # 调用方一律走 game.research.*（state.unlocked / state.base_lane）。
    def _change_money(self, delta: int):
        """给服务注入的资金变更入口（研究入队扣钱 / 取消退款）。"""
        self.money += int(delta)

    def __init__(self, universe, camera, renderer):
        """构造装配（7.3.8 委托 app/bootstrap.py::bootstrap_game）。7.2.3 起可模拟状态
        收进 sim/state 四容器，7.3.8 起构造逻辑（容器/面板/状态/实体/刷怪/放置/UI/背包 +
        研究服务/动作表/模拟驱动）移 app/bootstrap.py——Game 保持"构造+步进+公开 API"瘦身形态。"""
        from app.bootstrap import bootstrap_game
        bootstrap_game(self, universe, camera, renderer)
        self._init_spawners()

    def _init_spawners(self):
        """构建刷怪点运行时字典（7.3.8 委托 app/bootstrap.py::init_spawners）。"""
        from app.bootstrap import init_spawners
        init_spawners(self)

    def _restart(self):
        """重启游戏 — 原地重置状态容器（7.2.7 外移 app/reset.py）。"""
        from app.reset import reset_game
        reset_game(self)


    # ─── 刷怪点种类触发半径（来自 data/spawners.json） ─────────


    # ─── 科技（7.1.4：研究逻辑/状态已全部归 ResearchService，见
    #      docs/refactor/temporary_wrappers.md——Game 不再保留研究 wrapper）─


    def _world_paused(self):
        """伪暂停（世界/研究/天气/game_time 全冻结）：科技面板/存档菜单/结算屏
        （GAME_OVER）/F10 设置面板，及 craft/weapon/storage/processing 四个模态
        操作面板（GP-1：独占输入却未冻结世界）打开时成立；口径同 TECH_PANEL
        （S1/FX-SETTINGS-NOPAUSE）。刷怪点面板只读、不冻结世界，故不在此列。
        """
        return (self.state in (GameState.TECH_PANEL, GameState.SAVE_MENU,
                               GameState.GAME_OVER) or self.settings_panel_open
                or self.craft_panel_open or self.weapon_panel_open
                or self.storage_panel_open or self.processing_panel_open)

    def _camera_locked(self):
        """相机输入/推进是否锁死：伪暂停态之外，刷怪点面板（←/→ 翻页）也
        独占方向键，需挡掉相机平移，避免同帧双触发（S2/S3）。"""
        return self._world_paused() or self.spawner_panel_open

    def update(self, dt):
        """渲染帧驱动（7.2.5 固定步长；编排在 app/frame.run_frame）。

        真实帧时间 dt → 固定步长时钟 → N×`advance_sim(1/60)` → `end_frame`
        （每渲染帧一次：相机/输入/FPS/天气）。倍速只放大入时钟的时间（×
        time_scale），步长恒为 1/60；暂停态 0 步。dt=1/60、1x 时与旧逐帧语义
        逐字节等价（golden replay 验证）。
        """
        from app.frame import run_frame
        run_frame(self, self._fixed_clock, dt)

    def advance_sim(self, fixed_dt):
        """执行一个固定步长模拟步（1/60），返回 alive（大本营被毁=False）。
        7.3.4b 瘦身：时钟/帧首/12 phase 已迁 Simulation.step（sim 职责）；本方法只留
        公告/提示计时递减 → step → drain_events（同帧消费 sim→UI 事件）→ GAME_OVER。
        不含输入/相机/天气——这些每渲染帧只做一次（end_frame）。"""
        # ── 波次公告/屏幕提示计时（纯 UI 计时，不参与模拟判定） ──
        # history#R29-toast-realtime：固定步长 1/60 下 8x 每渲染帧跑 8 步，
        # 直接减 fixed_dt 会让 2s 提示只显示 0.25s（实测 1x=2.02s / 8x=0.27s，
        # 玩家在 6x/8x 根本读不完提示）。按倍速折算成"真实时间"递减：每真实秒
        # 的递减量 ≈ 1s；1x 时 time_scale=1，逐字节不变（golden replay 零漂移）。
        # 低帧率触发 MAX_STEPS 截断时实际步数少于倍速，提示会略多显示一会儿
        # （偏"看得更久"，不丢信息）。
        _ui_dt = fixed_dt / max(1e-9, float(self.time_scale))
        if self.wave_announcement_timer > 0:
            self.wave_announcement_timer -= _ui_dt
        if self.toast_timer > 0:
            self.toast_timer -= _ui_dt
        # ── 12 个模拟阶段（Simulation.step：waves→research；enemies 阶段
        #     大本营被毁时 alive=False 提前返回，events 携带 BaseDestroyed） ──
        result = self.simulation.step(fixed_dt)
        self._drain_events(result.events)
        return result.alive

    def _drain_events(self, events):
        """同帧消费 sim→UI 事件（sim-contract §4.2）：保持 toast/状态时序。
        BaseDestroyed → GAME_OVER；ResearchNotice → toast（按事件序）；
        ResearchCompleted/EnemyKilled → ABI 完整性（当前无消费方）；
        SpawnerActivated → 公告计时 3.0（按 ID 去重）；TowerDestroyed → 同一步多塔
        合并成一条且置于全部研究提示之后（塔毁提示覆盖同帧研究提示）。"""
        announced = set()
        tower_destroyed = False
        for ev in events:
            if isinstance(ev, BaseDestroyed):
                self.state = GameState.GAME_OVER
            elif isinstance(ev, TowerDestroyed):
                tower_destroyed = True
            elif isinstance(ev, SpawnerActivated):
                if ev.spawner_id not in announced:
                    announced.add(ev.spawner_id)
                    self.wave_announcement_timer = 3.0  # 全局公告计时（独立单次递减）
            elif isinstance(ev, ResearchNotice):
                self.toast(ev.text)
        if tower_destroyed:
            self.toast("一座塔被摧毁了！")

    def end_frame(self, real_dt, alive=True, sim_dt=None):
        """渲染帧收尾（7.4.7 外移 app/frame.py：相机/状态机/输入/FPS/天气）。

        每渲染帧一次（输入在模拟之后）；main 循环调用点不变。
        sim_dt=本帧实际模拟时长（步数×FIXED_DT），供天气同步推进
        （history#R19-weather）；None 时退回 real×time_scale 的旧口径。
        """
        from app.frame import end_frame
        end_frame(self, real_dt, alive=alive, sim_dt=sim_dt)

    @property
    def world_paused(self):
        """公开只读投影：伪暂停（世界/研究/天气/game_time 全冻结）。主循环
        固定步长时钟暂停判定用（7.2.5）。"""
        return self._world_paused()

    def _cycle_time_scale(self, delta=1):
        """切换游戏倍速挡位（循环：8x → 下一档回 1x）。

        只改世界模拟倍率（见 update），对游戏内容/存档无副作用；重开游戏
        （_restart）保持当前挡位（会话级偏好）。
        """
        n = len(config.GAME_SPEEDS)
        self._speed_index = (self._speed_index + delta) % n
        self.time_scale = config.GAME_SPEEDS[self._speed_index]
        label = f"{self.time_scale:g}x"
        self.toast(f"倍速: {label}")


    def _update_tech_panel(self, dt):
        """科技树面板输入（7.4.5 经 ctx.tech_panel；T 关闭，Esc 由面板自处理）。"""
        panel = self._ctx.tech_panel
        if rl.IsKeyPressed(rl.KEY_T):
            panel.close_panel()
            self._leave_tech_panel_to_playing()
            return
        panel.process_input(rl.GetScreenWidth(), rl.GetScreenHeight())
        if not panel.open:
            self._leave_tech_panel_to_playing()

    def _leave_tech_panel_to_playing(self):
        """关科技面板回 PLAYING 并对称清放置态（T 键/Esc 两关闭路径共用；与 systems/panels.py 进面板清 placing_tower/selected_tower_type/interaction_mode 对称，防关面板后残留放置态误落塔 R3B-03）。"""
        self.placing_tower = False
        self.selected_tower_type = None
        self.interaction_mode = "none"
        self.state = GameState.PLAYING


    # ─── 仓储塔窗口 ──────────────────────────────────────────


    # ─── 加工塔窗口 ──────────────────────────────────────────


    # ─── 传送带（物流） ──────────────────────────────────────


    # ─── 电力模式（电线 / 电站 / 电池） ────────────────────────


    def toast(self, message, duration=2.0):
        """屏幕提示"""
        self.toast_message = message
        self.toast_timer = duration


    def render(self):
        """渲染游戏（7.2.7 外移 render/game_render.py：世界 → HUD → 面板）。"""
        from app.presentation import render_game
        return render_game(self)

    # ─── 存档管理 ────────────────────────────────────────────


    # ─── 设置面板（history#F10；持久化 settings.json） ────────────────

    def _open_settings_panel(self):
        """打开设置面板，行选择复位到首行。"""
        self.settings_panel_open = True
        self.settings_row = 0

    def _close_settings_panel(self):
        """关闭设置面板（改动已在每次调节时落盘，无需额外保存）。"""
        self.settings_panel_open = False


    # ─── 状态容器 / UI 委托属性（第 7.2.7 批量生成，见文件尾部生成器与表） ───
    # ─── Stage 2 公开 API（薄委托；Stage 3 搬家后成为真实入口） ─────

    def cursor_on_minimap(self):
        """鼠标是否在小地图上。← _cursor_on_minimap"""
        return self.input._cursor_on_minimap()

    def tower_at_cell(self, x, z, tol=0.6):
        """取 (x, z) 处的塔。← placement._tower_at_cell"""
        return self.placement._tower_at_cell(x, z, tol=tol)

    def belt_cost(self, kind):
        """传送带造价。← _belt_cost"""
        return self.placement._belt_cost(kind)

    def belt_placement_reason(self, x, z):
        """传送带放置检查（返回原因或 None）。← placement._belt_placement_reason"""
        return self.placement._belt_placement_reason(x, z)

    def placement_block_reason(self, x, z, stand_y):
        """放置占位检查（返回 (原因, 阻挡物)）。← placement._placement_block_reason"""
        return self.placement._placement_block_reason(x, z, stand_y)

    def footprint_placement_reason(self, ax, az, footprint, stand_y):
        """足迹放置检查。← placement._footprint_placement_reason"""
        return self.placement._footprint_placement_reason(ax, az, footprint, stand_y)

    def footprint_cells_for(self, ax, az, footprint):
        """足迹占据格列表。← placement._footprint_cells_for"""
        return self.placement._footprint_cells_for(ax, az, footprint)

    def wire_placement_reason(self, x, z):
        """电线放置检查。← _wire_placement_reason"""
        return self.placement._wire_placement_reason(x, z)

    def power_cost(self, name):
        """电力设备造价。← _power_cost"""
        return self.placement._power_cost(name)

    def water_adjacent(self, x, z):
        """是否邻水。← _water_adjacent"""
        return self.placement._water_adjacent(x, z)

    def is_valid_placement(self, x, z, stand_y):
        """放置合法性（UI 预览用）。← _is_valid_placement"""
        return self.placement._is_valid_placement(x, z, stand_y)

    def save_menu_geometry(self):
        """存档菜单面板几何。← save_menu._save_menu_geometry"""
        return self.save_menu._save_menu_geometry()

    @property
    def speed_index(self):
        """倍速档位索引。"""
        return self._speed_index

    @speed_index.setter
    def speed_index(self, v):
        self._speed_index = v

    @property
    def settings_rows(self):
        """设置面板行键表（只读约定）。"""
        return self._settings_rows

    @property
    def towers_by_cell(self):
        """塔格 → 塔索引（只读约定）。"""
        return self._towers_by_cell

    @property
    def spawner_hash_dirty(self):
        """刷怪点哈希待重建标志。"""
        return self._spawner_hash_dirty

    @spawner_hash_dirty.setter
    def spawner_hash_dirty(self, v):
        self._spawner_hash_dirty = v

    @property
    def belt_by_cell(self):
        """格 → 传送带索引（读取；重建用 setter，存档恢复用）。"""
        return self._belt_by_cell

    @belt_by_cell.setter
    def belt_by_cell(self, v):
        self._belt_by_cell = v

    @property
    def wire_by_cell(self):
        """格 → 电线索引（读取；重建用 setter，存档恢复用）。"""
        return self._wire_by_cell

    @wire_by_cell.setter
    def wire_by_cell(self, v):
        self._wire_by_cell = v

    @property
    def fps_window_start(self):
        """FPS 统计窗口起点。"""
        return self._fps_window_start

    @fps_window_start.setter
    def fps_window_start(self, v):
        self._fps_window_start = v

# ─── 兼容委托属性生成器（7.2.7；与 7.2.3 逐字 @property 块完全等价） ──
# 生成的是显式 property（每名一个，非 __getattr__ 代理）：行为/访问路径
# 与手写块逐一对应（holder = 实例属性链，attr = 容器内属性链）。

def _delegate_prop(holder, attr, readonly=False):
    """构建 host.<holder>.<attr> 读写委托的 property（支持点号链）。"""

    def _resolve(self):
        o = self
        for part in holder.split("."):
            o = getattr(o, part)
        parts = attr.split(".")
        for part in parts[:-1]:
            o = getattr(o, part)
        return o, parts[-1]

    def getter(self):
        o, a = _resolve(self)
        return getattr(o, a)

    if readonly:
        return property(getter)

    def setter(self, v):
        o, a = _resolve(self)
        setattr(o, a, v)

    return property(getter, setter)


# (属性名, holder 实例属性链, 容器内属性链)
Game._CONTAINER_DELEGATES = (
    # PlayerState（经济/背包/研究/倍速）
    ("money", "_ctx.player", "money"),
    ("score", "_ctx.player", "score"),
    ("inventory", "_ctx.player", "inventory"),
    ("research", "_ctx.player", "research"),
    ("time_scale", "_ctx.player", "time_scale"),
    # PlayerState.dig（挖掘进度）
    ("dig_hold_timer", "_ctx.player.dig", "dig_hold_timer"),
    ("dig_progress_target", "_ctx.player.dig", "target"),
    ("dig_progress_time", "_ctx.player.dig", "time"),
    ("dig_progress_total", "_ctx.player.dig", "total"),
    # WaveState（波次/刷怪/空间哈希记账）
    ("wave", "_ctx.wave_state", "wave"),
    ("spawners", "_ctx.wave_state", "spawners"),
    ("_spawner_hash", "_ctx.wave_state", "_spawner_hash"),
    ("_spawner_hash_dirty", "_ctx.wave_state", "_spawner_hash_dirty"),
    ("_spawner_reach_version", "_ctx.wave_state", "_spawner_reach_version"),
    # EntityStore（实体/物流容器 + 格索引）
    ("towers", "_ctx.entities", "towers"),
    ("enemies", "_ctx.entities", "enemies"),
    ("projectiles", "_ctx.entities", "projectiles"),
    ("pickups", "_ctx.entities", "pickups"),
    ("belts", "_ctx.entities", "belts"),
    ("wires", "_ctx.entities", "wires"),
    ("_towers_by_cell", "_ctx.entities", "_towers_by_cell"),
    ("_belt_by_cell", "_ctx.entities", "_belt_by_cell"),
    ("_wire_by_cell", "_ctx.entities", "_wire_by_cell"),
    # SimState（世界/大本营/电力/时钟）
    ("universe", "_ctx.sim", "universe"),
    ("base", "_ctx.sim", "base"),
    ("power_state", "_ctx.sim", "power_state"),
    ("game_time", "_ctx.sim", "game_time"),
)

Game._UI_DELEGATES = (
    # UiState（7.2.6a：GameState 相位/设置/面板/交互/放置/波次 UI 计时）
    ("state", "_ctx.ui", "state"),
    # 科技树面板对象（ctx.tech_panel，非 UiState 容器）：新游戏重开需复位
    # 其内部 UI 态（history#R8C-03），故公开委托而非让 reset 直取 _ctx。
    ("tech_panel", "_ctx", "tech_panel"),
    ("_settings_rows", "_ctx.ui", "_settings_rows"),
    ("settings_panel_open", "_ctx.ui", "settings_panel_open"),
    ("settings_row", "_ctx.ui", "settings_row"),
    ("save_menu_index", "_ctx.ui", "save_menu_index"),
    ("save_menu_items", "_ctx.ui", "save_menu_items"),
    ("save_menu_scroll", "_ctx.ui", "save_menu_scroll"),
    ("save_menu_error", "_ctx.ui", "save_menu_error"),
    ("save_menu_confirm_delete", "_ctx.ui", "save_menu_confirm_delete"),
    ("_pending_replace", "_ctx.ui", "_pending_replace"),
    ("toast_message", "_ctx.ui", "toast_message"),
    ("toast_timer", "_ctx.ui", "toast_timer"),
    ("fps", "_ctx.ui", "fps"),
    ("frame_count", "_ctx.ui", "frame_count"),
    ("_fps_window_start", "_ctx.ui", "_fps_window_start"),
    ("minimap_visible", "_ctx.ui", "minimap_visible"),
    ("interaction_mode", "_ctx.ui", "interaction_mode"),
    ("selected_weapon", "_ctx.ui", "selected_weapon"),
    ("selected_block_id", "_ctx.ui", "selected_block_id"),
    ("_terrain_edit_pending", "_ctx.ui", "_terrain_edit_pending"),
    ("selected_tower_type", "_ctx.ui", "selected_tower_type"),
    # 开采塔待放足迹（R3B-01：随 7.2.6a 收编 ctx.ui；此前漏在委托表外，
    # bootstrap 直挂 Game 实例、服务层 ctx.ui 读即 AttributeError）。
    ("selected_mining_footprint", "_ctx.ui", "selected_mining_footprint"),
    ("placing_tower", "_ctx.ui", "placing_tower"),
    ("placement_position", "_ctx.ui", "placement_position"),
    ("placing_belt", "_ctx.ui", "placing_belt"),
    ("selected_belt", "_ctx.ui", "selected_belt"),
    ("belt_direction", "_ctx.ui", "belt_direction"),
    ("placing_wire", "_ctx.ui", "placing_wire"),
    ("selected_power", "_ctx.ui", "selected_power"),
    ("power_kind_sel", "_ctx.ui", "power_kind_sel"),
    ("wave_delay", "_ctx.wave_state", "wave_delay"),
    ("wave_announcement_timer", "_ctx.ui", "wave_announcement_timer"),
    ("craft_panel_open", "_ctx.ui", "craft_panel_open"),
    ("weapon_panel_open", "_ctx.ui", "weapon_panel_open"),
    ("spawner_panel_open", "_ctx.ui", "spawner_panel_open"),
    ("spawner_panel_page", "_ctx.ui", "spawner_panel_page"),
    ("storage_panel_open", "_ctx.ui", "storage_panel_open"),
    ("storage_tower", "_ctx.ui", "storage_tower"),
    ("storage_panel_scroll", "_ctx.ui", "storage_panel_scroll"),
    ("processing_panel_open", "_ctx.ui", "processing_panel_open"),
    ("processing_tower", "_ctx.ui", "processing_tower"),
    ("processing_panel_scroll", "_ctx.ui", "processing_panel_scroll"),
    ("craft_timer", "_ctx.ui", "craft_timer"),
    ("craft_action", "_ctx.ui", "craft_action"),
)

for _n, _h, _a in Game._CONTAINER_DELEGATES + Game._UI_DELEGATES:
    setattr(Game, _n, _delegate_prop(_h, _a))


# ─── 业务服务导入（置于类定义之后，避免与 game 模块的循环依赖）───
from sim.systems.research import ResearchService
from sim.systems.separation import separate_enemies  # noqa: F401  7.2.4 迁址后兼容 re-export
