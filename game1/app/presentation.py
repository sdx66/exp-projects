"""app/presentation.py - 表现层渲染编排（7.4.3 自 render/game_render.py 迁入）。

本模块不 import game 模块：所有函数以 game 对象为 duck-typed 入参
（renderer/ui/minimap/universe 经 game.* 属性读取），编排行为与
render/game_render.py 原样一致。GameState 比较用字符串常量——
GameState 枚举值即这些字符串（"tech_panel"/"game_over"/
"save_menu"/"playing"）。
"""
import raylib as rl
from rl_utils import begin_drawing, end_drawing


def render_game(game):
    """渲染游戏（按层调度：世界 → HUD → 面板/覆盖层）"""
    begin_drawing()

    render_world(game)
    render_hud(game)
    render_panels(game)

    end_drawing()


def render_world(game):
    """渲染 3D 世界：脏区块移交渲染器；相机内叠加放置/拆除/方块编辑预览。"""
    # 挖掘产生的脏区块转给渲染器（下一帧重建网格）
    if game.universe.dirty_chunks:
        game.renderer.mark_chunks_dirty(game.universe.dirty_chunks)
        game.universe.dirty_chunks.clear()
    entities = {
        "game": game,
        "towers": game.towers,
        "enemies": game.enemies,
        "projectiles": game.projectiles,
        "pickups": game.pickups,
        # 掉落物批量网格重建键（EntityStore 增删/拾取时 +1）
        "pickups_revision": getattr(
            getattr(game, "entities", None), "pickups_revision", 0),
        "belts": game.belts,
        "wires": game.wires,
        "spawners": [(rt, game.universe.spawners.get(rt.spawner_id))
                      for rt in game.spawners.values()
                      if game.universe.spawners.get(rt.spawner_id)],
    }
    # 构建相机内额外渲染回调（放置预览 + 拆除高亮 + 方块编辑预览）
    _need_preview = (game.placing_tower and game.selected_tower_type) \
        or game.selected_weapon \
        or (game.interaction_mode == "belt") or (game.interaction_mode == "power")
    _need_dismantle = (game.interaction_mode == "dismantle")
    _need_block_edit = game.interaction_mode in ("dig", "place")
    camera_extra = None
    if _need_preview or _need_dismantle or _need_block_edit:
        view = game._ctx.view   # 7.4.5：UI 渲染一律收 GameView（只读投影）

        def camera_extra():
            if _need_preview:
                game.ui.preview.render_placement_preview(view)
            if _need_dismantle:
                game.ui.preview.render_dismantle_highlight(view)
            if _need_block_edit:
                game.ui.preview.render_block_edit_preview(view)

    game.renderer.render(game.camera, game.universe, entities, camera_extra)


def render_hud(game):
    """渲染 HUD 层：状态栏、挖掘进度、塔悬停标签、小地图、波次公告。"""
    view = game._ctx.view       # 7.4.5：UI 渲染一律收 GameView（只读投影）
    game.ui.hud.render_hud(view)
    # 挖掘进度条（dig 模式按住左键时显示在光标旁）
    game.ui.hud.render_dig_progress(view)

    # 塔悬停识别标签（光标指向世界里的塔时显示名字+职责，不改外观）
    game.ui.hud.render_tower_hover(view)

    # 渲染小地图（HUD 之上、面板之下；面板打开时会被自然盖住）
    if game.minimap_visible:
        game.minimap.render(view)

    # 渲染波次公告
    if game.wave_announcement_timer > 0:
        game.ui.hud.render_wave_announcement(view)


def render_panels(game):
    """渲染面板与覆盖层（科技树/加工/武器/仓储/加工/刷怪/结束/存档/设置）。

    GameState 相位为字符串常量（"tech_panel"/"game_over"/"save_menu"），
    本模块不 import game 以保持 render/ 依赖表（禁 game）。
    """
    view = game._ctx.view       # 7.4.5：UI 渲染一律收 GameView（只读投影）
    # 渲染科技树面板
    if game.state == "tech_panel":
        panel = game._ctx.tech_panel
        from rl_utils import _get_font
        font = _get_font()
        panel.render(font, rl.GetScreenWidth(), rl.GetScreenHeight(),
                     game_money=game.money,
                     unlocked_tech=game.research.state.unlocked,
                     researching=None,
                     research_timer=0,
                     research_total=0,
                     lanes=game.research.research_lanes())

    # 渲染加工面板
    if game.craft_panel_open:
        game.ui.panels_inv.render_craft_panel(view)

    # 渲染武器库面板
    if game.weapon_panel_open:
        game.ui.panels_inv.render_weapon_panel(view)

    # 渲染仓储面板
    if game.storage_panel_open:
        game.ui.panels_inv.render_storage_panel(view)

    # 渲染加工面板
    if game.processing_panel_open:
        game.ui.panels_inv.render_processing_panel(view)

    # 渲染刷怪点波次面板
    if game.spawner_panel_open:
        game.ui.panels_world.render_spawner_panel(view)

    # 渲染游戏结束
    if game.state == "game_over":
        game.ui.panels_world.render_game_over(view)

    # 渲染存档菜单
    if game.state == "save_menu":
        game.ui.panels_world.render_save_menu(view)

    # 渲染设置面板（最顶层，history#F10 打开）
    if game.settings_panel_open:
        game.ui.panels_world.render_settings_panel(view)