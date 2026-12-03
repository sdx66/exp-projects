"""app/context.py - 服务上下文（7.2.6a）。

GameContext 是各业务服务（save_menu/panels/world_interaction/input/
placement/waves）的**显式**依赖：只有本文件声明过的属性可用，无
`__getattr__` 转发（systems/base.py 的 GameService 在 7.2.6 系列切片中
逐个退役）。分组：
- state：sim 四容器（player/wave_state/entities/sim）+ universe/base/
  pathfinder 便利引用；
- ui：UiState（UI/交互/面板/存档菜单/提示/FPS 状态，7.2.6a 从 Game 收编，
  Game 保留 @property 委托兼容既有调用与测试）；
- camera / inventory / research：显式对象引用；
- actions：动作注册表（Game 装配；服务只经 ctx.actions.<name>() 触发宿主
  动作，如 toast/save_game——避免服务直接持有 Game 或把自己的 `self`
  当 game 传给存档/渲染接口）。
- services：惰性显式属性（首次访问构造对应 ctx 版服务，替代 Game 的
  惰性 @property + GameService 代理）。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class UiState:
    """UI/交互/面板状态（7.2.6a 从 Game 收编）。

    state 存 GameState 枚举的字符串值（"playing"/"tech_panel"/
    "save_menu"/"game_over"/"menu"）；不 import game 以避环。
    reset() 对应旧 _restart 的 UI 复位段（倍速档位 _speed_index 与
    常量 _settings_rows 属会话偏好/常量，留在 Game）。
    """

    state: str = "playing"               # GameState 枚举值
    # ── 设置面板（F10；持久化 settings.json） ──
    _settings_rows: tuple = ("show_attack_routes", "minimap_enabled",
                             "route_opacity")
    settings_panel_open: bool = False
    settings_row: int = 0
    # ── 存档菜单 ──
    save_menu_index: int = 0
    save_menu_items: list = field(default_factory=list)
    save_menu_scroll: int = 0
    save_menu_error: object = None
    save_menu_confirm_delete: object = None
    _pending_replace: object = None      # main 循环帧末存档替换（F8 载入）
    # ── 屏幕提示 ──
    toast_message: object = None
    toast_timer: float = 0.0
    # ── FPS 统计 ──
    fps: float = 0.0
    frame_count: int = 0
    _fps_window_start: float = 0.0       # time.perf_counter() 值
    # ── 小地图可见性（M 键/设置面板共用；会话偏好） ──
    minimap_visible: bool = True
    # ── 交互模式 ──
    interaction_mode: str = "none"       # none/place_classic/place_weapon/dismantle/...
    selected_weapon: object = None
    selected_block_id: object = None     # 放置模式当前方块 ID
    _terrain_edit_pending: bool = False  # 本次地形编辑待批量 bump world_version
    # ── 塔放置 ──
    selected_tower_type: object = None
    placing_tower: bool = False
    placement_position: object = None
    # 开采塔待放足迹（m×n，3..7；[ / ] 调整）。R3B-01：随 7.2.6a 收编
    # ctx.ui（此前 Game 实例直挂、服务层 ctx.ui 读即 AttributeError）；
    # 默认 (3,3) 与 bootstrap 初值一致，按会话偏好不随 UiState.reset() 复位。
    selected_mining_footprint: tuple = (3, 3)
    # ── 传送带放置 ──
    placing_belt: bool = False
    selected_belt: object = None
    belt_direction: int = 1              # 放置方向（默认 E；R 旋转）
    # ── 电力放置 ──
    placing_wire: bool = False
    selected_power: object = None
    power_kind_sel: str = "wire"         # wire/station/battery
    # ── 波次 UI 计时（公告计时为 UI 投影；节奏 wave_delay 已归 WaveState，
    #     由 SpawnerActivated 事件在 Game 侧驱动公告计时） ──
    wave_announcement_timer: float = 0.0
    # ── 面板开关 ──
    craft_panel_open: bool = False
    weapon_panel_open: bool = False
    spawner_panel_open: bool = False
    spawner_panel_page: int = 0
    storage_panel_open: bool = False
    storage_tower: object = None
    storage_panel_scroll: int = 0        # 仓储双栏列表滚轮偏移（行）
    processing_panel_open: bool = False
    processing_tower: object = None
    processing_panel_scroll: int = 0     # 加工双栏列表滚轮偏移（行）
    craft_timer: float = 0.0
    craft_action: object = None          # 当前加工/合成动作

    def reset(self) -> None:
        """新游戏 / _restart：复位面板/交互/存档菜单/提示/FPS。

        与旧 Game._restart 的 UI 复位段逐项一致；倍速档位 _speed_index、
        settings 行表 _settings_rows、小地图可见性与放置足迹
        selected_mining_footprint 按会话偏好/常量保留（不在此复位）。
        """
        self.state = "playing"
        self.settings_panel_open = False
        self.settings_row = 0
        self.save_menu_index = 0
        self.save_menu_items.clear()
        self.save_menu_scroll = 0
        self.save_menu_error = None
        self.save_menu_confirm_delete = None
        self._pending_replace = None
        self.toast_message = None
        self.toast_timer = 0.0
        self.fps = 0.0
        self.frame_count = 0
        self._fps_window_start = 0.0     # Game._restart 随后填 perf_counter()
        self.interaction_mode = "none"
        self.selected_weapon = None
        self.selected_block_id = None
        self._terrain_edit_pending = False
        self.selected_tower_type = None
        self.placing_tower = False
        self.placement_position = None
        self.placing_belt = False
        self.selected_belt = None
        self.belt_direction = 1
        self.placing_wire = False
        self.selected_power = None
        self.power_kind_sel = "wire"
        self.wave_announcement_timer = 0.0
        self.craft_panel_open = False
        self.weapon_panel_open = False
        self.spawner_panel_open = False
        self.spawner_panel_page = 0
        self.storage_panel_open = False
        self.storage_tower = None
        self.storage_panel_scroll = 0
        self.processing_panel_open = False
        self.processing_tower = None
        self.processing_panel_scroll = 0
        self.craft_timer = 0.0
        self.craft_action = None


class Actions:
    """动作注册表（Game 装配后赋值；服务只经 ctx.actions.<name>() 触发）。

    显式属性（None=未装配即被调用会在装配期暴露）；Game 在 __init__ 末尾
    装配：toast、save_game 等（闭包捕获真实 Game，替代服务把 self 当 game）。
    """

    def __init__(self) -> None:
        self.toast: object = None                 # (message, duration?) -> None
        self.save_game: object = None             # (name=None) -> path
        self.tower_at_cell: object = None         # (x, z, tol=0.6) -> Tower|None
        self.is_valid_placement: object = None    # (x, z, stand_y) -> bool
        self.register_edit: object = None         # (x, z) -> None（唤醒休眠刷怪点）
        self.notify_scouts_of_edit: object = None  # (x, z) -> None（侦察兵获信息回巢）
        self.register_build: object = None        # (x, z) -> None（造塔/带/线触发）
        self.cycle_time_scale: object = None  # (delta) -> None（倍速档位切换）


class GameContext:
    """服务上下文：显式状态/动作引用（无 __getattr__ 代理）。

    由 Game 装配（sim 四容器与 research 就绪后）；各服务构造注入本实例。
    服务访问约定：状态走 state 组与 ui；宿主动作走 actions；跨服务调用经
    services 组的惰性显式属性（未来切片逐步把实现搬入 sim）。
    """

    def __init__(self) -> None:
        # ── state 组：sim 四容器（Game 装配） ──
        self.player = None          # PlayerState
        self.wave_state = None      # WaveState
        self.entities = None        # EntityStore
        self.sim = None             # SimState
        # 便利引用（同一容器对象的投影）
        self.universe = None
        self.base = None
        self.pathfinder = None
        # ── ui 组 ──
        self.ui = UiState()
        # ── 对象引用 ──
        self.camera = None
        self.inventory = None
        self.research = None
        self.settings = None        # 玩家设置 dict（settings.json，会话级）
        self.minimap = None         # Minimap（渲染侧对象）
        self.renderer = None        # UIRenderer（渲染侧对象）
        # ── UI 只读投影（7.4.5）：view = GameView(game)，tech_panel 面板
        #     所有权；UI 一律经 view 读状态，ctx.game 已删除 ──
        self.view = None
        self.tech_panel = None
        # ── 命令总线（7.5.2a）：input/UI 变更动作唯一写入口 ──
        self.commands = None        # AppCommandBus（bootstrap 装配）
        # ── 动作注册表（Game 装配） ──
        self.actions = Actions()
        # ── services（惰性显式属性：已迁移到 ctx 的服务在此装配） ──
        self._save_menu = None
        self._panels = None
        self._world_interaction = None
        self._placement = None
        self._input = None

    # ── services 惰性属性（替代 GameService 代理的装配点；逐服务迁移） ──

    @property
    def save_menu(self):
        """存档菜单/设置服务（惰性构造，7.2.6a 已迁移到 ctx）。"""
        if self._save_menu is None:
            from systems.save_menu import SaveMenuController
            self._save_menu = SaveMenuController(self)
        return self._save_menu

    @property
    def panels(self):
        """面板服务（惰性构造，7.2.6b 已迁移到 ctx）。"""
        if self._panels is None:
            from systems.panels import PanelsService
            self._panels = PanelsService(self)
        return self._panels

    @property
    def world_interaction(self):
        """世界交互服务（惰性构造，7.2.6c 已迁移到 ctx）。"""
        if self._world_interaction is None:
            from systems.world_interaction import WorldInteractionService
            self._world_interaction = WorldInteractionService(self)
        return self._world_interaction

    @property
    def placement(self):
        """放置服务（惰性构造，7.2.6d 已迁移到 ctx）。"""
        if self._placement is None:
            from systems.placement import PlacementService
            self._placement = PlacementService(self)
        return self._placement

    @property
    def input(self):
        """输入服务（惰性构造，7.2.6e 已迁移到 ctx）。"""
        if self._input is None:
            from systems.input import InputController
            self._input = InputController(self)
        return self._input