"""app/frame.py - 渲染帧驱动与收尾（7.4.7 自 game.py 外移）。

run_frame(game, clock, real_dt) 是渲染帧唯一入口（Game.update 与 main 主循环
共用）：固定步长时钟结算 → 执行 N 个 1/60 模拟步 → end_frame（每渲染帧一次：
相机/状态机/输入/连挖冷却/地形 bump/FPS/天气）。game.update 只留一行委托，
main 循环调用点不变（golden/像素/性能三重门禁验证时序无变化）。
"""

import time

import raylib as rl

import config


def run_frame(game, clock, real_dt):
    """推进一个渲染帧：时钟 → N 个固定步 → end_frame。

    sim_dt（本帧实际模拟时长 = 已执行步数 × 固定步长）传给 end_frame 作天气
    推进量：高倍速 + 低帧率时步数被 clock.max_steps 截断，若按"请求时间"
    推进，天气会比 game_time 快（history#R19-weather，8x/30fps 实测 2×）。
    """
    real = min(real_dt, 1 / 30)
    # world_paused 为 Game 公开只读投影（内部同 _world_paused；此处用公开
    # 属性，避免新增生产代码私有访问计数，history#R19-weather）
    steps = clock.add(real, game.time_scale, game.world_paused)
    alive = True
    ran = 0
    for _ in range(steps):
        if not game.advance_sim(clock.fixed_dt):
            alive = False
            break
        ran += 1
    end_frame(game, real_dt, alive, sim_dt=ran * clock.fixed_dt)


def end_frame(game, real_dt, alive=True, sim_dt=None):
    """渲染帧收尾（每渲染帧一次）：相机/状态机分支/输入/连挖冷却/
    地形 bump/FPS/天气。

    - 输入在模拟之后处理（用户确认语义）；基地被毁帧（alive=False）
      跳过输入/连挖/地形 bump（与旧 _update_playing 提前返回一致）；
    - 相机推进+输入门控沿用 _camera_locked（伪暂停态与刷怪点面板锁死）；
    - 天气每帧一次按帧内累计模拟时间推进（与 game_time 同步；伪暂停冻结，
      history#R9-history#T4 / history#S1）。
    """
    real = min(real_dt, 1 / 30)
    # 相机推进（操作时间；缩放/旋转平滑期间与悬停取格共享同一状态）
    if not game._camera_locked():
        game.camera.update(real)

    if game.state == "playing":
        if game.settings_panel_open:
            # history#F10 设置面板打开：独占键盘、世界/研究/天气全冻结（伪暂停）
            game.save_menu._update_settings_panel()
        elif alive:
            # 连挖冷却计时
            if game.dig_hold_timer > 0:
                game.dig_hold_timer -= real
            # 输入处理（每渲染帧一次，在模拟之后）
            game.input._handle_input(real)
            # 地形编辑批量推进世界版本（一次会话只 bump 一次，寻路变体惰性重估）
            if game._terrain_edit_pending:
                game.universe.bump_world_version()
                game._terrain_edit_pending = False
    elif game.state == "tech_panel":
        game._update_tech_panel(real)
    elif game.state == "save_menu":
        game.save_menu._update_save_menu(real)
    elif game.state == "game_over":
        if game.settings_panel_open:
            # 结算屏仍可 Esc/history#F10 关闭残留设置面板，避免遮挡结算信息（history#G2）
            game.save_menu._update_settings_panel()
        elif rl.IsKeyPressed(rl.KEY_ENTER):
            # 按 Enter 重启
            game._restart()

    # FPS 计数：按真实墙钟时间统计，不能使用被 main 限制过的 dt，
    # 否则首帧长时间生成地形会被少算，显示值会虚高。
    game.frame_count += 1
    now = time.perf_counter()
    elapsed = now - game._fps_window_start
    if elapsed >= config.FPS_UPDATE_INTERVAL:
        game.fps = game.frame_count / elapsed
        game.frame_count = 0
        game._fps_window_start = now

    # 更新天气（history#R9-history#T4：SAVE_MENU 期间天气继续推进会让菜单背后
    # 无声切换天气、恢复 PLAYING 后敌人按新天气取速度倍率——玩家未"经历"该转变
    # 却被带入。与 TECH_PANEL 一样冻结，两伪暂停态口径一致。）
    #
    # 推进量必须是**本帧实际模拟时长**（sim_dt = 已执行步数 × FIXED_DT），
    # 不是 real×time_scale：高倍速 + 低帧率时固定步数被 MAX_STEPS 截断
    # （6x/30fps 实跑 8 步=0.133s，而 real×6=0.2s；8x/30fps 实跑 8 步但
    # 请求 0.267s），按请求时间推进会得到"天气比 game_time 快"（实测 1.5×/
    # 2×，history#R19-weather），从而静默改变敌人速度/能见度。sim_dt=None
    # （直接调用 end_frame 的旧路径）保持原口径。
    if not game._world_paused():
        game.universe.update_weather(
            real * game.time_scale if sim_dt is None else sim_dt)

    # 侦察期增量变体预构建：预算按**渲染帧**给（本函数每渲染帧一次）。
    # 不能放模拟帧首：6–8× 倍速单渲染帧最多 8 步，按步给 3ms 会放大成
    # ~24ms/帧（history#R14-pump）。PATH_BUILD_INCREMENTAL=False 时立即返回。
    pathfinder = getattr(game, "pathfinder", None)
    if pathfinder is not None:
        pathfinder.pump(config.PATH_BUILD_BUDGET_MS)