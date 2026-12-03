"""sim/systems/simulation.py - 模拟步进驱动（7.2.4；7.3.4b 显式依赖化 + 事件出站）。

把 Game._update_playing 的阶段顺序收敛为 Simulation.step 的显式 12 phase
契约（见 docs/architecture/sim-contract.md §3 实录顺序）。7.3.4a 已把阶段
实现迁入 sim/systems/{combat,cleanup,frame,rewards}.py；本切片（7.3.4b）
让 Simulation 不再持 game，改为显式注入依赖，并将阶段返回值聚合为
StepResult.events（sim→UI 事件出站，sim-contract §4）。

约束：
- 不 import game/save/渲染/ui（依赖表见 docs/architecture/README）；
- stores/state/player/waves/research/pathfinder 显式注入；
- commands=() 预留命令总线接口（7.5 收口，暂不消费）；
- events 由 Game.advance_sim 同帧 drain（保持 toast/状态时序）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sim.events import BaseDestroyed, TowerDestroyed
from sim.logistics import update_belts
from sim.power import solve_power
from sim.systems.cleanup import (cleanup_enemies, remove_destroyed_towers,
                                 update_pickups)
from sim.systems.combat import (update_enemies, update_projectiles,
                                update_towers)
from sim.systems.frame import begin_frame
from sim.systems.separation import separate_enemies

# 显式阶段契约 = sim-contract.md §3 实录更新顺序的 sim 部分（12 phase）。
# 帧首（begin_frame：寻路预算/占用快照/塔格映射）、公告/提示计时、
# 连挖冷却、输入处理与地形编辑 bump 仍在 Game（UI/输入侧，见
# game.advance_sim/end_frame）。
PHASES = (
    "waves", "towers", "belts", "power", "enemies", "separation",
    "destroyed_towers", "scout_messages", "projectiles", "cleanup",
    "pickups", "research",
)


@dataclass(slots=True)
class StepResult:
    """step() 结果：alive=False 表示大本营被摧毁；events 为 sim→UI 事件；
    command_results 为本次 tick 起点的 sim 域命令执行结果（7.5.2a）。"""

    alive: bool = True
    events: list = field(default_factory=list)
    command_results: list = field(default_factory=list)


class Simulation:
    """固定阶段顺序的模拟步进驱动（显式依赖注入，无 game 引用）。

    7.3.4b：构造注入 state/entities/player/waves/research/pathfinder 六依赖
    （不再持 game）；step() 直接调用 sim/systems 阶段函数，并将其返回值
    （基地被毁/塔被毁/刷怪激活）聚合成 StepResult.events。事件在
    Game.advance_sim 内立即 drain（同帧保持 toast/状态时序）。
    7.5.2a：commands=() 真消费——tick 起点经 SimCommandBus 同步 dispatch
    sim 域命令（研究），结果进 StepResult.command_results。
    """

    def __init__(self, state, entities, player, waves, research, pathfinder):
        self.state = state
        self.entities = entities
        self.player = player
        self.waves = waves
        self.research = research
        self.pathfinder = pathfinder
        # 7.5.2a：sim 域命令总线（研究命令；app 命令不经本路径）
        from sim.systems.command_bus import SimCommandBus
        self._sim_bus = SimCommandBus(research)

    def step(self, dt, commands=()):
        """按 PHASES 顺序步进一个模拟 tick（倍速后的 sim_dt）。

        返回 StepResult；commands 为 sim 域命令（tick 起点同步 dispatch，
        结果进 StepResult.command_results；app 命令永不同步到 step——
        科技面板伪暂停态会永不执行）。
        时钟（game_time/universe.day_time）在本方法内推进——这是 sim 的
        职责（7.3.4b，原在 Game.advance_sim）。

        整个 tick 外层开启一次世界查询缓存（tower_defense/sim/world/
        universe.py begin_step_query_cache）：同一帧内敌人/塔对同格
        地表/方块的重复查询只算一次；任何地形/区块变化都会清空缓存，
        返回结果与未缓存逐位一致。
        """
        universe = self.state.universe
        universe.begin_step_query_cache()
        try:
            return self._step_impl(dt, commands)
        finally:
            universe.end_step_query_cache()

    def _step_impl(self, dt, commands=()):
        state, store = self.state, self.entities
        events = []
        command_results = []

        # ── 命令（7.5.2a：tick 起点消费 sim 域命令，同步 dispatch） ──
        for cmd in commands:
            command_results.append(self._sim_bus.dispatch(cmd))

        # ── 时钟（game_time += dt；昼夜喂给 universe） ──
        state.game_time += dt
        state.universe.day_time = state.game_time

        # ── 帧首（7.3.4a：寻路预算/占用快照 + 塔格映射） ──
        begin_frame(state, store, self.pathfinder)

        # ── phase: waves（同步材料化刷怪点 + reflight + 各态推进） ──
        w = self.waves
        w._sync_materialized_spawners()
        w._update_spawner_reflight()
        w._update_active_spawners(dt)
        w._update_dormant_spawners()
        w._update_scouting_spawners()
        events.extend(w.drain_activation_events())

        # ── phase: towers（索敌开火 + 战斗事件触发休眠点） ──
        update_towers(state, store, w, dt)

        # ── phase: belts（段间转运 + 塔↔带） ──
        if store.belts:
            update_belts(dt, store.belts, store.towers)

        # ── phase: power（发电/输电/储能；无电线则置 None） ──
        if store.wires:
            state.power_state = solve_power(dt, store.wires, store.towers,
                                            demand_w=0.0,
                                            universe=state.universe)
        else:
            state.power_state = None

        # ── phase: enemies（True = 大本营被毁；提前返回跳过后续） ──
        if update_enemies(state, store, self.pathfinder, dt):
            events.append(BaseDestroyed())
            return StepResult(alive=False, events=events,
                              command_results=command_results)

        # ── phase: separation（碰撞分离，地形感知，对称推挤） ──
        separate_enemies(store.enemies, state.universe, dt)

        # ── phase: destroyed_towers（研究迁移/退款 + 注销塔格 + 移除）。
        #     先 drain 研究事件（迁移/中断提示）：塔毁提示在 Game 侧合并且
        #     置于全部研究提示之后（保持旧时序），故研究事件须先入 events。 ──
        events.extend(self.research.drain_events())
        removed_ids = remove_destroyed_towers(state, store, self.research)
        for tid in removed_ids:
            events.append(TowerDestroyed(tower_id=tid))

        # ── phase: scout_messages（侦察兵遇正式兵获取信息回巢） ──
        w._update_scout_messages()

        # ── phase: projectiles（命中结算 + EnemyKilled + 回收非活跃弹体） ──
        events.extend(update_projectiles(state, store, w, self.player, dt))

        # ── phase: cleanup（清理非活跃敌人：挖掘会话结束/奖励补发/回巢上报；
        #     返回 (SpawnerActivated[], EnemyKilled[])，真实 ID） ──
        activated, env_killed = cleanup_enemies(state, store, w, self.player)
        events.extend(activated)
        events.extend(env_killed)

        # ── phase: pickups（掉落物动画 + 回收） ──
        update_pickups(store, dt)

        # ── phase: research（各通道并行计时推进；完成后先 ResearchCompleted
        #     再 ResearchNotice 出站，sim-contract §4.2 固定 drain 点） ──
        self.research.tick_research(dt)
        events.extend(self.research.drain_events())

        # ── 稳定实体 ID（7.3.5）：对仍未分配 ID 的实体按列表顺序补发。
        #     顺序固定 = v12 序列化顺序（towers→belts→wires→enemies→
        #     projectiles→pickups）；ID 不进语义快照（golden 不变）。 ──
        store.ensure_ids()

        return StepResult(alive=True, events=events,
                          command_results=command_results)