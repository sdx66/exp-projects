"""app/reset.py - 新游戏重置（7.2.7 自 Game._restart 外移）。

reset_game(game) 原地重置状态容器（不替换对象；外部引用保持有效）。
GameState 相位用字符串常量"playing"（GameState 枚举值即该字符串；
避免本模块顶部 import game 造成环——app 依赖组合根 + 惰性系统导入）。
"""

import time

import config


def reset_game(game):
    """重启游戏 — 原地重置状态容器（不替换对象；外部引用保持有效）。

    7.2.3/7.2.6 系列：player / wave_state / entities / sim 各自 reset()
    原地清空，Game 侧 UI / 交互 / 面板状态逐项复位（最终状态与旧实现
    一致，行为不变；倍速为会话级偏好，重开保持当前挡位）。
    """
    game.state = "playing"  # GameState.PLAYING（枚举值即字符串）
    game.money = config.STARTING_MONEY
    game.wave = 0
    game.score = 0
    # 重置大本营（SimState 保留对象，health/active 原地复位）
    game.base.health = game.base.max_health
    game.base.active = True
    # 重置实体容器（原地清空 towers/enemies/projectiles/pickups/
    # belts/wires 与格索引；再预置宇宙宝箱）
    game.entities.reset()
    # 世界侧回到"同 seed 新局"（history#R31-restart-world）：清上一局的
    # 地形编辑/敌人隧道、已采集道具、塔格、刷怪点材料化与预生成路径、宝箱，
    # 并按构造同序重放刷怪点→路径→宝箱（RNG 从构造记录点回复）。此前只清
    # 实体/波次，重开后的地图仍带着上一局的坑与已采集点（基地旁木料永久
    # 消失、敌人隧道仍在、路径按旧地形生成）。
    game.universe.reset_world_state()
    if hasattr(game.universe, "loot_pickups"):
        game.pickups.extend(game.universe.loot_pickups)
    # 清空塔格注册（reset_world_state 已清；保留兜底，防自定义 Universe 桩）
    for cell in list(game.universe.tower_cells):
        game.universe.remove_tower_cell(*cell)
    # 重置波次/刷怪（wave_state.reset() 清 spawners/hash/reach 记账；
    # wave_delay 与公告计时为 UI 计时，留 Game 并复位）
    game.wave_state.reset()
    game.wave_delay = 3.0
    game.wave_announcement_timer = 0.0
    # 放置模式（UI 状态留 Game；belt/wire 容器已随 entities.reset 清空）
    game.selected_tower_type = None
    game.placing_tower = False
    game.placement_position = None
    game.placing_belt = False
    game.selected_belt = None
    game.belt_direction = 1
    game.placing_wire = False
    game.selected_power = None
    game.power_kind_sel = "wire"
    # 模拟时钟/电力（sim.reset()：power_state=None、game_time=0、entity_seq=0）
    game.sim.reset()
    # 固定步长累计清零（防历史累计追帧）
    game._fixed_clock.reset()
    game.fps = 0.0
    game.frame_count = 0
    game._fps_window_start = time.perf_counter()
    # 会话级偏好：重开保持当前倍速（不随 _restart 重置回 1x）。
    # 研究：7.2.3 修复——7.1.2 引入的 self.research.reset() 因
    # ResearchService 无 reset 而潜伏 AttributeError（重开必崩），
    # 改 state.reset() 恢复 pre-7.1 的"重开清研究"语义。
    game.research.state.reset()
    # 7.5.1：丢弃上个游戏残留的待发研究事件（重开后的第一步不得
    # 弹上局的完成/取消提示）。
    game.research.drain_events()
    # 重置屏幕提示，避免 GAME_OVER 重开后残留上个回合的 toast
    game.toast_message = None
    game.toast_timer = 0.0
    game._init_spawners()
    # 玩家（player.reset()：money=0/score=0/背包/挖掘；保留 research
    # 句柄与倍速；随后补回开局资金）
    game.player.reset()
    game.money = config.STARTING_MONEY
    game.interaction_mode = "none"
    game.selected_weapon = None
    game.selected_block_id = None
    game._terrain_edit_pending = False
    game.craft_panel_open = False
    game.weapon_panel_open = False
    game.spawner_panel_open = False
    game.spawner_panel_page = 0
    # 重开复位设置面板与其独占输入状态，避免结算屏/重开后仍遮挡（history#G2）
    game.settings_panel_open = False
    game.settings_row = 0
    game.storage_panel_open = False
    game.storage_tower = None
    game.processing_panel_open = False
    game.processing_tower = None
    # 面板滚轮偏移是上一局的 UI 状态：不复位会让新局首次开仓储/加工面板
    # 从中间行开始（R35-panel-scroll 新增字段，UiState.reset 不在重开路径上）。
    game.storage_panel_scroll = 0
    game.processing_panel_scroll = 0
    game.craft_timer = 0.0
    game.craft_action = None
    game.save_menu_index = 0
    game.save_menu_items = []
    game.save_menu_scroll = 0
    game.save_menu_error = None
    game.save_menu_confirm_delete = None
    # 科技树面板内部 UI 态（页/时代/视图/选中/研究目标塔）随新游戏复位：
    # 否则重开后停在上一局的页与缩放，target_lane_index 仍指向旧塔下标
    # （history#R8C-03）。
    tech_panel = getattr(game, "tech_panel", None)
    if tech_panel is not None:
        tech_panel.reset_state()
    game._pending_replace = None