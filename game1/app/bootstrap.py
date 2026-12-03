"""app/bootstrap.py - Game 构造装配（7.3.8 自 game.py _init_* 迁入）。

bootstrap_game(game, universe, camera, renderer) 承接 Game.__init__ 的
构造装配：容器/引用/面板/状态/实体/刷怪/放置/UI/背包 + 研究服务/动作
注册表/模拟驱动。init_spawners(game) 单独暴露（app/reset.py 重开复用）。

7.3 边界：本层是组合根（import game/save/渲染侧），不参与
sim 状态逻辑；Game 保持"构造 + 步进 + 公开 API"的瘦身形态（≤400 行）。
"""

from __future__ import annotations

import math
import time

import config
import settings
from sim.entities import Base
from sim.state.entities import EntityStore
from sim.state.player import PlayerState, DigProgress
from sim.state.research import ResearchState
from sim.state.sim import SimState
from sim.state.waves import WaveState, SpawnerRuntime
from sim.systems.research import ResearchService
from sim.systems.simulation import Simulation
from app.context import GameContext
from fixed_step import FixedStepClock
from app.view import GameView
from ui.renderer import UIRenderer
from ui.minimap import Minimap
from ui.tech_tree import TechTreePanel
from items import Inventory


def bootstrap_game(game, universe, camera, renderer):
    """Game.__init__ 装配主体（构造后调用）。

    与旧 __init__ 逐项等价；game 为待装配实例（已含类级委托属性表）。
    """
    _init_core_refs(game, universe, camera, renderer)
    _init_settings_panel(game)
    _init_game_state(game)
    _init_entities(game)
    _init_spawner_state(game)
    _init_placement_modes(game)
    _init_ui_state(game)
    _init_inventory_interaction(game)

    # 研究服务（7.1：独立状态 + 显式依赖，不再走 GameService 代理）。
    # 7.5.1：notify 注入删除（提示改 ResearchNotice 事件，drain 点交付）。
    # 置于末尾：研究服务持有的 inventory/towers 已就绪。
    game.research = ResearchService(
        ResearchState(),
        towers=lambda: game.towers,
        inventory=game.inventory,
        get_money=lambda: game.money,
        change_money=game._change_money,
    )
    game._ctx.research = game.research
    # 动作注册表（7.2.6a）：服务只经 ctx.actions.<name>() 触发宿主动作。
    # toast：Game 公开方法；save_game：闭包捕获真实 Game（服务不再把
    # self 当 game 传给存档接口）。
    game._ctx.actions.toast = game.toast
    game._ctx.actions.save_game = lambda name=None: _save_game(game, name=name)
    game._ctx.actions.tower_at_cell = game.tower_at_cell
    game._ctx.actions.is_valid_placement = game.is_valid_placement
    game._ctx.actions.register_edit = game.waves._register_edit
    game._ctx.actions.notify_scouts_of_edit = game.waves._notify_scouts_of_edit
    # 造塔触发：waves 服务经 Game 的 waves 惰性属性直达
    game._ctx.actions.register_build = game.waves._register_build
    # 倍速档位切换（会话偏好 _speed_index 留在 Game，经动作暴露给输入服务）
    game._ctx.actions.cycle_time_scale = game._cycle_time_scale
    # 渲染侧对象与 game 表面透传（输入服务把渲染/hit_action 需要的
    # game 对象显式注入 ctx，非代理）
    game._ctx.minimap = game.minimap
    game._ctx.renderer = game.ui
    # UI 只读投影 + 科技树面板所有权（7.4.5）：UI 唯一读入口是 ctx.view；
    # TechTreePanel 构造收 GameView（duck-typed，测试可传 NS(research=...)）。
    game._ctx.view = GameView(game)
    game._ctx.tech_panel = TechTreePanel(game._ctx.view)
    # 命令总线（7.5.2a：input/UI 变更动作唯一写入口；放在 research 与
    # actions.toast 就绪之后——dispatch 当场交付研究提示经 actions.toast）。
    from app.commands import AppCommandBus
    game._ctx.commands = AppCommandBus(game._ctx)

    # 模拟步进驱动（7.2.4 显式 12 phase；7.3.4b 显式依赖注入，
    # 不再持 game；_restart 不重建（无状态装配，容器 reset 原地复用））。
    game.simulation = Simulation(
        state=game.sim, entities=game.entities, player=game.player,
        waves=game.waves, research=game.research,
        pathfinder=game.pathfinder)
    return game


def _save_game(game, name=None):
    import save.io as save_io
    return save_io.save_game(game, name=name)


def _init_core_refs(game, universe, camera, renderer):
    """核心引用与状态容器：sim 四容器 + 渲染器/UI/小地图/玩家设置。

    7.2.3：SimState 收 universe；PlayerState 收经济/背包/研究/挖掘；
    WaveState 收波次/刷怪；EntityStore 收实体/物流。universe 相同时
    容器一次性构造，_restart 原地 reset（不替换对象、不重建世界）。
    """
    game.sim = SimState(universe=universe)   # 世界/大本营/电力/时钟（7.2.3）
    game.player = PlayerState()              # 经济/背包/研究/倍速/挖掘（7.2.3）
    game.wave_state = WaveState()            # 波次/刷怪/空间哈希（7.2.3）
    game.entities = EntityStore()            # 实体/物流容器（7.2.3）
    # 服务上下文（7.2.6a：显式状态/动作引用，无 __getattr__ 代理）。
    # UI/交互/面板状态归 ctx.ui（UiState），本类保留 @property 委托。
    game._ctx = GameContext()
    game._ctx.player = game.player
    game._ctx.wave_state = game.wave_state
    game._ctx.entities = game.entities
    game._ctx.sim = game.sim
    game._ctx.universe = game.sim.universe
    game._ctx.camera = camera
    # 固定步长时钟（7.2.5：主循环 1/60 累加器；_restart 时清零防追帧）
    game._fixed_clock = FixedStepClock()
    game.camera = camera
    game.renderer = renderer
    game.ui = UIRenderer()

    # 小地图（右上角；构造时同步烘焙，摊入开局世界生成耗时）
    game.minimap = Minimap(universe)
    # 列顶被挖低 → 该格传送带/电线/非开采塔随地形下移（防结构悬空）。
    # 监听器只引用 game，_restart 复用同一 universe 时仍然有效。
    universe.add_surface_lowered_hook(
        lambda x, z, top: _on_surface_lowered(game, x, z, top))
    # 玩家设置（持久化 settings.json；跨对局生效，与种子/存档无关）
    game.settings = settings.load()
    game._ctx.settings = game.settings
    game.minimap_visible = bool(game.settings["minimap_enabled"])


def _on_surface_lowered(game, x, z, new_top):
    """列顶被挖低后的结构跟随：传送带/电线/非开采塔落到新地表。

    开采塔除外：平台锚定足迹、中央井口向下开采，塔体不能跟着井口下沉。
    只处理完全位于该格的单格结构；足迹平台由其它列支撑（不整体下移）。
    """
    y = float(new_top + 1)
    for b in game.entities.belts:
        if b.cell == (x, z):
            b.y = y
    for w in game.entities.wires:
        if w.cell == (x, z):
            w.y = y
    for t in game.entities.towers:
        if not t.active or getattr(t, "is_mining", False):
            continue
        if (math.floor(t.position[0]) == x
                and math.floor(t.position[2]) == z):
            # Tower.position 构造时是 tuple（敌人是 list）；整体替换
            t.position = (t.position[0], y, t.position[2])


def _init_settings_panel(game):
    """设置面板状态（F10 打开；行选择 + 滑块编辑）。"""
    game.settings_panel_open = False
    game.settings_row = 0          # 当前选中行（0..n-1）
    game._settings_rows = ("show_attack_routes", "minimap_enabled",
                           "route_opacity")


def _init_game_state(game):
    """游戏状态与大本营（经济入 PlayerState；大本营入 SimState）。"""
    game.state = "playing"  # GameState.PLAYING
    game.money = config.STARTING_MONEY   # → player.money
    game.wave = 0                        # → wave_state.wave
    game.score = 0                       # → player.score

    # 大本营（逻辑位置与渲染锚点一致，均用纯生成高度——
    # get_surface_height 会被敌人挖掘 mark_passage 改写，导致基地"沉没"）
    universe = game.universe             # → sim.universe
    base_y = universe.surface_height(universe.base_x, universe.base_z)
    game.base = Base((universe.base_x + 0.5, base_y + 1,
                      universe.base_z + 0.5),
                     max_health=config.BASE_HEALTH)   # → sim.base
    game._ctx.base = game.base


def _init_entities(game):
    """实体容器（EntityStore）与寻路管理器。"""
    game.towers = []                    # → entities.towers
    game.enemies = []                   # → entities.enemies
    game.projectiles = []               # → entities.projectiles
    game.pickups = []                   # → entities.pickups（地面掉落物）
    # 从宇宙加载预设宝箱
    if hasattr(game.universe, "loot_pickups"):
        game.pickups.extend(game.universe.loot_pickups)

    # 寻路管理器（变体缓存/拥挤/重算预算）+ 塔格 → 塔对象映射（敌人攻击目标查询）
    from sim.pathfinding import Pathfinder
    game.pathfinder = Pathfinder(game.universe)
    game._ctx.pathfinder = game.pathfinder
    game._towers_by_cell: dict = {}     # → entities._towers_by_cell


def _init_spawner_state(game):
    """刷怪点运行时与全局波次阶段（WaveState 容器）。"""
    game.spawners: dict = {}                    # → wave_state.spawners
    game._spawner_hash: dict = {}               # → wave_state._spawner_hash
    game._spawner_hash_dirty: bool = True       # → wave_state._spawner_hash_dirty
    # history#L0 reflight 记账：上次刷新 blocked_types 时的 world_version
    game._spawner_reach_version: int = -1       # → wave_state._spawner_reach_version
    game.wave = 0                               # → wave_state.wave（全局阶段）
    game.wave_announcement_timer = 0.0  # 最近一次激活公告（UI 计时留 Game）
    game.wave_delay = 3.0  # 每点波次间隔（秒）（UI 计时留 Game）


def _init_placement_modes(game):
    """塔/传送带/电力的放置模式状态（放置 UI 留 Game；物流容器入 EntityStore）。"""
    # 塔放置
    game.selected_tower_type = None
    game.placing_tower = False
    game.placement_position = None
    # 开采塔待放足迹（m×n，3..7；[ / ] 调整）。R3B-01：经 Game 委托属性写入
    # ctx.ui（与 selected_tower_type 等放置 UI 状态同一数据源），服务层
    # input/placement 与 view/hud/preview（经同一委托）读同一字段。
    game.selected_mining_footprint = (3, 3)

    # 传送带放置
    game.belts: list = []               # → entities.belts（list[Belt]）
    game._belt_by_cell: dict = {}       # → entities._belt_by_cell
    game.placing_belt = False
    game.selected_belt = None        # belt 类型名（belt/splitter/bridge）
    game.belt_direction = 1          # 放置方向（默认 E；R 旋转）

    # 电力（电线 + 电站/电池）
    game.wires: list = []               # → entities.wires（list[CableSegment]）
    game._wire_by_cell: dict = {}       # → entities._wire_by_cell
    game.placing_wire = False
    game.selected_power = None       # 电力类型名（电线/电站/电池）
    game.power_kind_sel = "wire"     # "wire"|"station"|"battery"
    game.power_state = None          # → sim.power_state（solve_power 结果，UI 显示）
    # 电力塔选择（电站/电池）按类型名；电线有方向概念但电线无向，统一 R 不用。


def _init_ui_state(game):
    """提示/计时/倍速/存档菜单等 UI 状态（sim 时钟入 SimState，倍速入 PlayerState）。"""
    # 屏幕提示
    game.toast_message = None
    game.toast_timer = 0.0

    # 计时（game_time 入 SimState；FPS 统计留 Game）
    game.game_time = 0.0                # → sim.game_time
    game.fps = 0.0
    game.frame_count = 0
    game._fps_window_start = time.perf_counter()

    # 游戏倍速（会话级偏好：1x/1.5x/2x/3x/4x/6x/8x，见 config.GAME_SPEEDS）。
    # 只缩放世界模拟（sim_dt），相机/UI 保持真实时间。
    game.time_scale = 1.0               # → player.time_scale
    game._speed_index = 0

    # 科技（7.1 起研究状态归 ResearchService.state：unlocked + base_lane；
    # 服务在装配末尾构造，因需 inventory/towers 已就绪）
    # 存档菜单
    game.save_menu_index = 0
    game.save_menu_items = []
    game.save_menu_scroll = 0
    game.save_menu_error = None
    game.save_menu_confirm_delete = None
    game._pending_replace = None


def _init_inventory_interaction(game):
    """材料/背包/交互模式/各类面板开关（背包入 PlayerState，挖掘入 DigProgress）。"""
    game.inventory = Inventory()        # → player.inventory
    game._ctx.inventory = game.inventory
    game.interaction_mode = "none"  # "none"|"place_classic"|"place_weapon"|"dismantle"|"unmount"|"dig"|"place"|"belt"|"power"
    game.selected_weapon = None
    game.selected_block_id = None   # 放置模式当前方块 ID（默认 dirt）
    game.dig_hold_timer = 0.0       # → player.dig.dig_hold_timer（连挖冷却）
    # 进度挖掘（history#R4 物理尺度）：按住左键持续挖，耗时 = 方块 hardness_s
    # ÷ 背包最优开采工具倍率（徒手 1.0 / 石镐 2 / 铁镐 4 / 蒸汽 8）。
    game.dig_progress_target = None  # → player.dig.target：(x, z, y|None)
    game.dig_progress_time = 0.0     # → player.dig.time（已累积秒数）
    game.dig_progress_total = 0.0    # → player.dig.total（目标格总耗时）
    game._terrain_edit_pending = False  # 本次地形编辑待批量 bump world_version
    game.craft_panel_open = False
    game.weapon_panel_open = False
    game.spawner_panel_open = False
    game.spawner_panel_page = 0
    game.storage_panel_open = False
    game.storage_tower = None   # 仓储窗口当前对应的塔
    game.processing_panel_open = False
    game.processing_tower = None  # 加工窗口当前对应的塔
    game.craft_timer = 0.0
    game.craft_action = None  # 当前加工/合成动作


def init_spawners(game):
    """构建刷怪点运行时字典，激活最近的 k 个（构造与重开共用）。"""
    import sim.state.waves as _w  # 直接引用 SpawnerRuntime（同源）
    game.spawners = {}
    # 材料化基地周边刷怪点（universe.__init__ 已调，这里兜底再调一次）
    awake_ids = game.universe.materialize_base_spawners()
    for sid in game.universe.spawners:
        rt = _w.SpawnerRuntime(spawner_id=sid)
        if sid in awake_ids:
            rt.mode = "active"
            game.universe.ensure_path(sid)
            game.waves._init_spawner_wave(rt, 1)
        game.spawners[sid] = rt
    game._spawner_hash_dirty = True
    game.waves._update_global_phase()