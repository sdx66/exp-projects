"""sim/systems/waves.py - 波次/刷怪服务（G2，7.2.6f 迁入 sim 并去 GameService）。

把 game.py 的波次/刷怪点运行时（刷怪、侦察、哈希、注册、阶段推进）原样搬入。
7.2.6f：从 systems/ 迁入 sim/systems/，移除 GameService 继承与 __getattr__
代 理，14 个依赖全部构造注入（与 7.1 ResearchService 同模板）：
- wave_state._spawner_hash/_spawner_hash_dirty/_spawner_reach_version/
  spawners/wave/wave_delay（6）
- entities.enemies/towers（2）
- player.money/score（2）
- universe / base / pathfinder（3）
7.3.4c：去掉 ui 依赖（12 依赖；wave_delay 归 WaveState，wave_announcement_timer
改由 SpawnerActivated 事件经 Simulation 在 Game 侧设置）。
本模块不 import game/save/渲染/ui（依赖表见 docs/architecture/README）。
"""

import math
import config
import gamedata
from sim.entities import Enemy, ENEMY_TYPES
from sim.events import SpawnerActivated
from sim.state.waves import SpawnerRuntime


class WavesService:
    """波次/刷怪服务：刷怪点运行时/侦察/注册/阶段推进（依赖显式注入）。"""

    def __init__(self, *, wave_state, entities, player, universe, base,
                 pathfinder):
        self.wave_state = wave_state
        self.entities = entities
        self.player = player
        self.universe = universe
        self.base = base
        self.pathfinder = pathfinder
        # 7.3.4b 事件出站：刷怪点激活（侦察完成）记录为 SpawnerActivated，
        # Simulation.step 经 drain_activation_events() 取出聚合进 StepResult
        # （Game 侧据此设 wave_announcement_timer，不再直写 ui）。
        self._activation_events = []

    def drain_activation_events(self):
        """取走本 tick 记录的全部刷怪点激活事件并清空。"""
        evs = list(self._activation_events)
        self._activation_events.clear()
        return evs

    def _init_spawner_wave(self, rt, wave_num):
        """初始化单个刷怪点的波次（构成来自 data/waves.json）。"""
        wf = gamedata.WAVE_FALLBACK
        wdef = gamedata.wave_def(wave_num)
        rt.wave_num = wave_num
        rt.max_enemies = wdef["count"]
        rt.enemy_count = 0
        rt.spawn_timer = 0.0
        rt.spawn_interval = max(
            wf["interval_min"],
            wf["interval_base"] - wave_num * wf["interval_decay"])
        rt.enemy_types = list(wdef["enemy_types"])
        rt.between_wave = False

    def _type_reachable(self, rt, type_name) -> bool:
        """该刷怪点×类型当前能否到达大本营（L0 守卫，同步维护阻塞集合）。

        结果与出兵判定同一口径（Pathfinder.reachability = 变体缓存非空），
        缓存后为 O(1) 查表；首次/版本变化后的重算受每帧预算摊帧。
        """
        ok = self.pathfinder.reachability(rt.spawner_id, type_name)
        if ok:
            rt.blocked_types.discard(type_name)
        else:
            rt.blocked_types.add(type_name)
        return ok

    def _spawn_enemy_for(self, rt):
        """为指定刷怪点生成一个波次敌人（按类型偏好从变体集中选路）。

        返回 True=已生成；False=等待变体增量构建（下一帧重试）；
        None=本 tick 不出兵（波次满/全部受阻/数据缺失，按原间隔重试）。
        """
        if rt.enemy_count >= rt.max_enemies:
            return None

        # history#L0 守卫（history#D1a）：轮换顺序内跳过当前不可达的类型——不可达组合
        # 出生即"原地等待"（重寻路无解），不盲目出兵。所有类型都受阻时
        # 本 tick 不出（波次暂停，UI 标记"路径受阻"，地形变化自动恢复）。
        n_types = len(rt.enemy_types)
        type_name = None
        pf = self.pathfinder
        for i in range(n_types):
            cand = rt.enemy_types[(rt.enemy_count + i) % n_types]
            if not pf.variants_ready(rt.spawner_id, cand):
                # 只有"侦察期已入队"的构建才等待；未入队（直接调用/读档
                # active 缺变体）保持旧同步补算语义，避免死等。
                if (config.PATH_BUILD_INCREMENTAL
                        and pf.is_pending(rt.spawner_id, cand)):
                    if (pf.build_wait_seconds(rt.spawner_id, cand)
                            >= config.PATH_BUILD_FALLBACK_SECONDS):
                        pf.force_build(rt.spawner_id, cand)
                    else:
                        # 保持原类型轮换顺序：首个未就绪类型不跳过
                        return False
            if self._type_reachable(rt, cand):
                type_name = cand
                break
        if type_name is None:
            return None
        enemy_type = ENEMY_TYPES.get(type_name)
        if not enemy_type:
            return None

        # 从寻路管理器取该刷怪点×类型的变体路径；无则兜底 legacy 噪声路径
        variants = self.pathfinder.get_variants(rt.spawner_id, type_name)
        path = None
        if variants:
            path = Enemy.pick_path(enemy_type, variants,
                                   self.pathfinder.path_occupancy,
                                   self.universe.rng)
        if path is None:
            if rt.spawner_id not in self.universe.enemy_paths:
                self.universe.ensure_path(rt.spawner_id)
            path = self.universe.enemy_paths.get(rt.spawner_id)
            if not path or not path.points:
                return None
            variants = [path]

        # 路径点 Y 是平滑阶段的双线性插值，跨越高差时可能比真实列顶低/高
        # 数格（出生即埋在地下爬出，或从空中掉落）。出生 Y 必须以列顶为准。
        start = self.universe.spawn_point_for(path)
        wave = rt.wave_num

        eg = gamedata.ENEMY_GLOBAL
        health_mult = eg.get("health_growth", 1.08) ** (wave - 1)
        speed_mult = 1.0 + (wave - 1) * eg.get("speed_growth", 0.0)
        # history#R9-history#T3：奖励成长与血量/速度同为 wave-1 口径——原实现用 wave
        # （wave1 regular=11 而非 10，+10%），与相邻行不对称系笔误。
        # wave>=1 时 wave-1>=0，安全。
        reward = int(enemy_type.base_reward
                     * (1 + (wave - 1) * eg.get("reward_growth", 0.1)))

        enemy = Enemy(enemy_type, start, path, all_paths=variants,
                      rng=self.universe.rng)
        enemy.home_spawner_id = rt.spawner_id
        enemy.path_variant = variants.index(path)
        enemy.path_version = self.universe.world_version
        enemy.health = int(enemy.health * health_mult)
        enemy.max_health = enemy.health
        enemy.speed = enemy_type.base_speed * speed_mult
        enemy.reward = reward
        # #2 掉落波次口径：记录生成时所属刷怪点的 wave，供击杀掉落加成使用。
        # 掉落量与奖励/血量/速度必须同一波次口径（生成时 rt.wave_num），
        # 不能回落全局 self.wave_state.wave（= max active spawner）——多刷怪点独立波次
        # 时，击杀低波次点的敌人掉落加成会被高波次点推高（口径脱节）。
        enemy.spawn_wave = wave
        self.entities.enemies.append(enemy)
        rt.enemy_count += 1
        return True

    def _check_spawner_wave_complete(self, rt):
        """检查单个刷怪点的波次是否完成。"""
        if rt.enemy_count < rt.max_enemies:
            return
        # 统计仍在推进波次的敌人。侦察兵（scout_*）也带 home_spawner_id，若一并
        # 计入会让波次奖励/推进被残留侦察怪卡住（history#BUG-044）。但攻塔（attack_tower）
        # 与挖地（dig）的敌人仍存活且归属本刷怪点，若不计数会过早判波次完成、
        # 发奖励并让下一波与仍在围攻/挖地的残敌重叠（history#BUG-126）。
        still_active = any(
            e.active and e.home_spawner_id == rt.spawner_id
            and getattr(e, "behavior", "wave") in ("wave", "attack_tower", "dig")
            for e in self.entities.enemies)
        if still_active:
            return
        rt.between_wave = True
        rt.between_timer = self.wave_state.wave_delay
        wf = gamedata.WAVE_FALLBACK
        self.player.money += (wf["bonus_base"] + rt.wave_num * wf["bonus_per_wave"])
        self.player.score += wf["score_per_wave"] * rt.wave_num

    def _enter_scouting(self, rt):
        """休眠点被触发，进入侦察态。材料化周边刷怪点让侦察兵有目标。"""
        rt.mode = "scouting"
        rt.scout_batch_spawned = False
        rt.message_received = False
        rt.scouts_pending = 0
        # 材料化周边（半径90格），侦察兵派出前周边刷怪点已确定
        sp = self.universe.spawners.get(rt.spawner_id)
        if sp is None:
            # 刷怪点不存在（缺材料化/存档不同步），退回休眠，避免卡在 scouting
            rt.mode = "dormant"
            self.wave_state._spawner_hash_dirty = True
            return
        radius = gamedata.DISTRIBUTION_CFG.get("materialize_radius", 90)
        self.universe.materialize_around_spawner(sp.x, sp.z, radius)
        # 侦察期预构建该点可能出兵类型的路径变体：侦察兵往返通常有数秒
        # 到数十秒提前量，3ms/帧的增量构建可在激活前完成，首次出兵不再
        # 同步硬算（原实测 160–180ms 单帧卡顿）。
        self._request_path_builds(rt)

    def _request_path_builds(self, rt):
        """入队该刷怪点所有敌人类型的变体预构建（幂等，已就绪/已入队忽略）。"""
        if not config.PATH_BUILD_INCREMENTAL:
            return
        for type_name in sorted(gamedata.ENEMY_PERSONALITIES):
            if not self.pathfinder.variants_ready(rt.spawner_id, type_name):
                self.pathfinder.request_variants(rt.spawner_id, type_name)

    def _spawner_noise_direction(self, sp):
        """从刷怪点位置计算噪音方向（朝最大噪音源：基地 + 已建塔）。

        1/dist² 衰减加权。返回 (dx, dz) 或 (0,0)。
        """
        sx, sz = sp.x + 0.5, sp.z + 0.5
        total_dx, total_dz = 0.0, 0.0
        # 基地
        if self.base and self.base.active:
            dx = self.base.position[0] - sx
            dz = self.base.position[2] - sz
            dsq = dx * dx + dz * dz
            if dsq < 1:
                return (dx, dz)
            w = 1.0 / dsq
            total_dx += dx * w
            total_dz += dz * w
        # 塔
        for tower in self.entities.towers:
            dx = tower.position[0] - sx
            dz = tower.position[2] - sz
            dsq = dx * dx + dz * dz
            if dsq < 1:
                return (dx, dz)
            w = 1.0 / dsq
            total_dx += dx * w
            total_dz += dz * w
        return (total_dx, total_dz)

    def _rebuild_spawner_hash(self):
        """重建 dormant 刷怪点空间哈希（格 16）。"""
        self.wave_state._spawner_hash = {}
        cell = 16
        for sid, rt in self.wave_state.spawners.items():
            if rt.mode != "dormant":
                continue
            sp = self.universe.spawners.get(sid)
            if sp is None:
                continue  # 存档/运行时不同步，跳过该 id
            hx, hz = sp.x // cell, sp.z // cell
            key = (hx, hz)
            if key not in self.wave_state._spawner_hash:
                self.wave_state._spawner_hash[key] = []
            self.wave_state._spawner_hash[key].append(sid)
        self.wave_state._spawner_hash_dirty = False

    def _query_spawner_hash(self, x, z, radius, check_dormant=True):
        """查询空间哈希中半径内的 dormant 刷怪点 id 列表。"""
        sp_hash = self.wave_state._spawner_hash
        if not sp_hash:
            return []
        cell = 16
        r = int(math.ceil(radius / cell))
        hx, hz = int(math.floor(x)) // cell, int(math.floor(z)) // cell
        get = sp_hash.get
        result = []
        for dx in range(-r, r + 1):
            for dz in range(-r, r + 1):
                bucket = get((hx + dx, hz + dz))
                if bucket:
                    result.extend(bucket)
        return result

    @staticmethod
    def _trigger_max_radius(key):
        """所有刷怪点种类中某类触发半径的最大值（用于空间哈希查询半径）。"""
        radii = [
            gamedata.spawner_kind(k)["trigger_radii"].get(key, 15.0)
            for k in gamedata.SPAWNERS_CFG.get("kinds", {})]
        return max(radii) if radii else 15.0

    def _kind_radius_of(self, sp, key):
        """刷怪点对象按种类取触发半径。"""
        if sp is None:
            return 15.0
        kind = getattr(sp, "kind", "standard") or "standard"
        return gamedata.spawner_kind(kind)["trigger_radii"].get(key, 15.0)

    def _register_combat(self, x, z):
        """战斗事件：检查附近休眠点是否被触发。"""
        r = self._trigger_max_radius("combat")
        if self.wave_state._spawner_hash_dirty:
            self._rebuild_spawner_hash()
        for sid in self._query_spawner_hash(x, z, r):
            rt = self.wave_state.spawners.get(sid)
            if not rt or rt.mode != "dormant":
                continue
            sp = self.universe.spawners.get(sid)
            if sp is None:
                continue
            kr = self._kind_radius_of(sp, "combat")
            # x 为塔世界中心格心，spawner 中心 sp.x+0.5，
            # 故中心距 dx = sp.x + 0.5 - x。
            dx = sp.x + 0.5 - x
            dz = sp.z + 0.5 - z
            if dx * dx + dz * dz <= kr * kr:
                self._enter_scouting(rt)
                self.wave_state._spawner_hash_dirty = True

    def _register_build(self, x, z):
        """造塔事件：检查附近休眠点是否被触发。"""
        r = self._trigger_max_radius("build")
        if self.wave_state._spawner_hash_dirty:
            self._rebuild_spawner_hash()
        for sid in self._query_spawner_hash(x, z, r):
            rt = self.wave_state.spawners.get(sid)
            if not rt or rt.mode != "dormant":
                continue
            sp = self.universe.spawners.get(sid)
            if sp is None:
                continue
            kr = self._kind_radius_of(sp, "build")
            # x 为塔世界中心格心，spawner 中心 sp.x+0.5，
            # 故中心距 dx = sp.x + 0.5 - x。
            dx = sp.x + 0.5 - x
            dz = sp.z + 0.5 - z
            if dx * dx + dz * dz <= kr * kr:
                self._enter_scouting(rt)
                self.wave_state._spawner_hash_dirty = True

    def _register_edit(self, x, z):
        """挖/放方块事件：像造塔一样唤醒 edit 半径内的休眠刷怪点进入侦察。

        连挖/连放同一区域时，刷怪点被唤醒一次后即非 dormant，不会重复触发。
        """
        r = self._trigger_max_radius("edit")
        if self.wave_state._spawner_hash_dirty:
            self._rebuild_spawner_hash()
        for sid in self._query_spawner_hash(x, z, r):
            rt = self.wave_state.spawners.get(sid)
            if not rt or rt.mode != "dormant":
                continue
            sp = self.universe.spawners.get(sid)
            if sp is None:
                continue
            kr = self._kind_radius_of(sp, "edit")
            # 仅此分支 x 为 math.floor 格索引：编辑格心与刷怪点格心相消，
            # 故中心距 dx = sp.x - x（combat/build/presence 传世界坐标，用 sp.x + 0.5 - x）。
            dx = sp.x - x
            dz = sp.z - z
            if dx * dx + dz * dz <= kr * kr:
                self._enter_scouting(rt)
                self.wave_state._spawner_hash_dirty = True

    def _notify_scouts_of_edit(self, x, z):
        """挖/放方块瞬间：edit_radius 内的侦察兵获得信息并立刻带消息回巢。

        游荡态直接 start_return；回巢态只补标 has_message（到达即上报激活）。
        距离以编辑点 (x+0.5, z+0.5) 到侦察兵世界坐标为平方距离判定。
        """
        ex, ez = x + 0.5, z + 0.5
        for enemy in self.entities.enemies:
            if not enemy.active:
                continue
            if enemy.behavior not in ("scout_wander", "scout_return"):
                continue
            cfg = getattr(enemy, "scout_cfg", None) or gamedata.STANDARD_SCOUT
            radius = float(cfg.get("edit_radius", 12.0))
            dx = enemy.position[0] - ex
            dz = enemy.position[2] - ez
            if dx * dx + dz * dz <= radius * radius:
                enemy.has_message = True
                if enemy.behavior == "scout_wander":
                    from sim.entities.behaviors.enemy_scout import start_return  # 7.2.2c 直调
                    start_return(enemy, self.universe)

    def _update_global_phase(self):
        """更新全局阶段 = max active spawner wave_num。"""
        self.wave_state.wave = 0
        for rt in self.wave_state.spawners.values():
            if rt.mode == "active" and rt.wave_num > self.wave_state.wave:
                self.wave_state.wave = rt.wave_num

    def _sync_materialized_spawners(self):
        """同步 universe 新材料化的刷怪点到 game（dormant）。"""
        added = False
        for sid in self.universe.spawners:
            if sid not in self.wave_state.spawners:
                # 7.2.6f：SpawnerRuntime 已迁 sim.state.waves 并在模块顶部导入
                self.wave_state.spawners[sid] = SpawnerRuntime(spawner_id=sid)
                added = True
        if added:
            self.wave_state._spawner_hash_dirty = True

    def _update_spawner_reflight(self):
        """L0 reflight（D1a）：世界版本变化后刷新受阻刷怪点的可达性。"""
        # 玩家拆墙/挖通新路线后，被标记 blocked 的类型在此自动解除
        # （reachability 缓存已随版本失效，重算受每帧预算 ≤1 次摊帧，
        # 多个受阻点会在后续帧内陆续刷新，UI 状态随之更新）。
        if (self.wave_state._spawner_reach_version != self.universe.world_version):
            self.wave_state._spawner_reach_version = self.universe.world_version
            for rt in self.wave_state.spawners.values():
                if rt.mode == "active" and rt.blocked_types:
                    for t in list(rt.blocked_types):
                        self._type_reachable(rt, t)

    def _update_active_spawners(self, dt):
        """已激活刷怪点：各自独立波次推进与出兵。"""
        for rt in self.wave_state.spawners.values():
            if rt.mode != "active":
                continue
            # 读档/旧档 active 点可能缺变体：入队增量构建，出兵门会等就绪
            self._request_path_builds(rt)
            if rt.between_wave:
                rt.between_timer -= dt
                if rt.between_timer <= 0:
                    self._init_spawner_wave(rt, rt.wave_num + 1)
                    # 已激活刷怪点推进波次时刷新全局阶段（否则 self.wave_state.wave 冻结）
                    self._update_global_phase()
            else:
                rt.spawn_timer -= dt
                if (rt.spawn_timer <= 0
                        and rt.enemy_count < rt.max_enemies):
                    spawned = self._spawn_enemy_for(rt)
                    # False = 等待变体增量构建：下一帧重试；其余按原间隔
                    rt.spawn_timer = (1.0 / 60.0 if spawned is False
                                      else rt.spawn_interval)
                self._check_spawner_wave_complete(rt)

    def _update_dormant_spawners(self):
        """休眠刷怪点：正式兵 presence 触发检测（侦察兵路过不触发）。"""
        presence_r = self._trigger_max_radius("presence")
        if self.wave_state._spawner_hash_dirty:
            self._rebuild_spawner_hash()
        sp_hash = self.wave_state._spawner_hash
        if not sp_hash:
            return
        # 帧内按敌人格哈希键记忆查询结果：本循环期间 sp_hash 不被修改
        #（_enter_scouting 只置脏标记，重建发生在下一帧开头），
        # 同格敌人共享一次窗口扫描。sid 列表只读，dormant 过滤在下方照旧
        # 逐敌执行（先触发者改掉 rt.mode 后，同格后续敌人不再命中）。
        cell = 16
        r = int(math.ceil(presence_r / cell))
        floor = math.floor
        hget = sp_hash.get
        qmemo = {}
        mget = qmemo.get
        for enemy in self.entities.enemies:
            if not enemy.active:
                continue
            if enemy.behavior != "wave":
                continue  # 侦察兵/侦察回巢不算触发
            ex, ez = enemy.position[0], enemy.position[2]
            hx = int(floor(ex)) // cell
            hz = int(floor(ez)) // cell
            ck = (hx, hz)
            near = mget(ck)
            if near is None:
                near = []
                for dx in range(-r, r + 1):
                    for dz in range(-r, r + 1):
                        bucket = hget((hx + dx, hz + dz))
                        if bucket:
                            near.extend(bucket)
                qmemo[ck] = near
            for sid in near:
                rt = self.wave_state.spawners.get(sid)
                if not rt or rt.mode != "dormant":
                    continue
                sp = self.universe.spawners.get(sid)
                if sp is None:
                    continue
                kr = self._kind_radius_of(sp, "presence")
                # spawner 世界中心 sp.x+0.5；敌人 position 为世界坐标，
                # 故中心距 dx = sp.x + 0.5 - ex。
                dx = sp.x + 0.5 - ex
                dz = sp.z + 0.5 - ez
                if dx * dx + dz * dz <= kr * kr:
                    self._enter_scouting(rt)
                    self.wave_state._spawner_hash_dirty = True
                    break

    def _update_scouting_spawners(self):
        """侦察中刷怪点：派出侦察怪 + 全部回报后做最终判定。"""
        for rt in self.wave_state.spawners.values():
            if rt.mode != "scouting":
                continue
            # 读档时已在侦察态的点：立即入队，利用剩余侦察时间构建
            self._request_path_builds(rt)
            if not rt.scout_batch_spawned:
                sp = self.universe.spawners.get(rt.spawner_id)
                if sp is None:
                    continue  # 刷怪点缺失，等 hash 重建后再处理
                # 侦察兵配置按刷怪点种类（data/spawners.json）
                kind_cfg = gamedata.spawner_kind(getattr(sp, "kind", "standard"))
                scout_cfg = kind_cfg["scout"]
                scout_type_name = scout_cfg.get("enemy_type", "regular")
                scout_type = ENEMY_TYPES.get(scout_type_name, ENEMY_TYPES["regular"])
                # 计算噪音方向（从刷怪点位置朝最大噪音源）
                noise_dir = self._spawner_noise_direction(sp)
                batch = max(1, int(scout_cfg.get("batch", 3)))
                base_h = self.universe.surface_height_at(sp.x, sp.z)
                for i in range(batch):
                    # history#R8-history#Q1：出生 Y 用实时 surface_height_at（覆盖层感知）而非
                    # 材料化时的 surface_y 快照——否则材料化后挖低/垫高该处
                    # 地形，侦察怪出生 Y 陈旧（靠 _sync_y 每帧 ~12/s 纠正），
                    # 与波次敌实时出生路径不一致。
                    # 批次分散（P7）：同批 3~4 只若同点出生会完全重叠
                    # （模型互穿 ~0.3m）；按环均匀铺开 0.35m，斜角/贴墙格
                    # 回退到中心点（不引入落点非法）。
                    ox = oz = 0.0
                    if batch > 1:
                        ang = 2.0 * math.pi * i / batch
                        cand_x = sp.x + 0.5 + math.cos(ang) * 0.35
                        cand_z = sp.z + 0.5 + math.sin(ang) * 0.35
                        if (self.universe.is_land(math.floor(cand_x),
                                                  math.floor(cand_z))
                                and abs(self.universe.surface_height_at(
                                    math.floor(cand_x), math.floor(cand_z))
                                    - base_h) <= 1):
                            ox = cand_x - (sp.x + 0.5)
                            oz = cand_z - (sp.z + 0.5)
                    scout = Enemy.as_scout(
                        scout_type,
                        (sp.x + 0.5 + ox,
                         self.universe.surface_height_at(
                             math.floor(sp.x + 0.5 + ox),
                             math.floor(sp.z + 0.5 + oz)) + 1,
                         sp.z + 0.5 + oz),
                        rt.spawner_id, self.universe.rng,
                        noise_dir=noise_dir, scout_cfg=scout_cfg)
                    self.entities.enemies.append(scout)
                    rt.scouts_pending += 1
                rt.scout_batch_spawned = True
            # 全部侦察怪已决后做最终判定（cleanup 已设 mode 则跳过）
            if rt.scouts_pending <= 0 and rt.scout_batch_spawned:
                if rt.message_received:
                    rt.mode = "active"
                    self.universe.ensure_path(rt.spawner_id)
                    self._init_spawner_wave(rt, max(1, self.wave_state.wave))
                    # 7.3.4b 事件出站：激活记录交由 Simulation 聚合，
                    # Game 侧设公告计时（不再直写 ui.wave_announcement_timer）
                    self._activation_events.append(
                        SpawnerActivated(spawner_id=rt.spawner_id))
                    self._update_global_phase()
                    self.wave_state._spawner_hash_dirty = True
                else:
                    rt.mode = "dormant"
                    self.wave_state._spawner_hash_dirty = True

    def _update_scout_messages(self):
        """侦察兵遇到正式兵获取信息（回巢上报；正式兵不受影响）。

        history#PERF：原实现 O(S×W) 双重循环，侦察兵与正式兵并存且都多时
        （400 敌人压力场景曾稳定 4.8ms/帧 cProfile）逐对判定。改用空间桶
        （cell = 2×最大相遇半径）：wave 敌人分桶后每个 scout 只查 3×3
        邻桶——任何距 scout ≤ 相遇半径的 wave 必在同桶或邻桶（桶边长
        ≥ 2×半径），行为等价（命中即触发回巢，与命中的具体对象无关）。
        """
        enemies = self.entities.enemies
        scouts = []
        waves = []
        for e in enemies:
            if not e.active:
                continue
            if e.behavior == "scout_wander":
                scouts.append(e)
            elif e.behavior == "wave":
                waves.append(e)
        if not scouts or not waves:
            return
        meet_max = 0.0
        for s in scouts:
            r = gamedata.scout_cfg_of(s).get("meet_radius", 8.0)
            if r > meet_max:
                meet_max = r
        cell = max(meet_max * 2.0, 1.0)
        inv = 1.0 / cell
        buckets = {}
        for w in waves:
            key = (int(w.position[0] * inv), int(w.position[2] * inv))
            lst = buckets.get(key)
            if lst is None:
                buckets[key] = [w]
            else:
                lst.append(w)
        for scout in scouts:
            if not scout.active or scout.behavior != "scout_wander":
                continue  # 可能已被前面的循环改为回巢
            r2 = gamedata.scout_cfg_of(scout).get("meet_radius", 8.0) ** 2
            sx, sz = scout.position[0], scout.position[2]
            bx = int(sx * inv)
            bz = int(sz * inv)
            done = False
            for ox in (-1, 0, 1):
                if done:
                    break
                for oz in (-1, 0, 1):
                    for wave in buckets.get((bx + ox, bz + oz), ()):
                        if not wave.active:
                            continue
                        dx = sx - wave.position[0]
                        dz = sz - wave.position[2]
                        if dx * dx + dz * dz <= r2:
                            scout.has_message = True
                            from sim.entities.behaviors.enemy_scout import start_return  # 7.2.2c 直调
                            start_return(scout, self.universe)
                            done = True
                            break
                    if done:
                        break

    # ─── 公开调试/驱动入口（GameDriver 与场景测试用） ──────────

    def init_spawner_wave(self, rt, wave_num):
        """公开入口：为刷怪点初始化一波。← _init_spawner_wave"""
        return self._init_spawner_wave(rt, wave_num)

    def spawn_enemy_for(self, rt):
        """公开入口：按刷怪点运行时生成敌人。← _spawn_enemy_for"""
        return self._spawn_enemy_for(rt)
