"""save/serialize.py - 存档序列化（v12 分段，7.3.7 自旧存档 facade 迁入）。

只读 duck-typed game 对象（不 import game/渲染/ui），输出 v12 分段
（sim-contract §6.1）：sim/player/research/waves/entities/world/ui/camera。
实体段含 entity_id；跨实体引用只写 ID（sim-contract §4.2）。
"""

from __future__ import annotations

import time

import config

# 由旧存档 facade 迁移时保留的模块级引用（迁移后不依赖）
# log = get_logger("save.serialize")


def _serialize_tower(t) -> dict:
    return {
        "type_name": t.type_name,
        "position": list(t.position),
        "level": t.level,
        "damage_mult": t.damage_mult,
        "damage": t.damage,
        "range": t.range,
        "cooldown": t.cooldown,
        "cooldown_timer": t.cooldown_timer,
        "active": t.active,
        "hp": t.hp,
        "max_hp": t.max_hp,
        "source": list(t.source) if t.source else ["classic", t.type_name],
        "material_recipe": dict(t.material_recipe) if t.material_recipe else {},
        # 防御塔挂载的武器（v6+；旧档缺省为空）。timer 为逐帧递减的冷却倒计时
        # （history#BUG-074）：不存会让读档后武器 timer 归零、立即开火白赚一次 DPS。
        "mounted_weapons": [
            {"weapon": m["wdef"].name, "damage_mult": m["damage_mult"],
             "timer": float(m.get("timer", 0.0) or 0.0)}
            for m in getattr(t, "weapon_mounts", [])
        ],
        # 仓储塔存物（v7+；旧档缺省为空）
        "storage": (
            {
                "materials": dict(t.storage["materials"]),
                "weapons": dict(t.storage["weapons"]),
                "tools": sorted(t.storage["tools"]),
            }
            if getattr(t, "storage_capacity", 0) else None
        ),
        # 传送带导出白名单（v7+；旧档缺省为空集）
        "belt_export": sorted(getattr(t, "belt_export", ()) or ()),
        # 加工塔存物与在制任务（v6+；旧档缺省为空）
        "processing": (
            {
                "materials": dict(t.processing["materials"]),
                "weapons": dict(t.processing["weapons"]),
                "tools": sorted(t.processing["tools"]),
                "manual_recipe": t.manual_recipe,
                "jobs": {k: float(v) for k, v in t.process_jobs.items()},
                "meta": {k: dict(v) for k, v in getattr(t, "process_meta", {}).items()},
            }
            if getattr(t, "processing_capacity", 0) else None
        ),
        # 电力塔（v8+）：电站燃料桶 / 电池储能（旧档缺省为空）
        "power_fuel": dict(getattr(t, "power_fuel", {}) or {}),
        "charge_j": float(getattr(t, "charge_j", 0.0) or 0.0),
        # 电站逐帧小数燃料累加器（history#BUG-129）：不存会让每次读档把已累计的
        # 不足一件燃料的消耗义务清零，等于白饶一件燃料。旧档缺省 0.0（兼容）。
        "fuel_need_acc": float(getattr(t, "fuel_need_acc", 0.0) or 0.0),
        # 开采塔（v9+）：足迹 / 竖井前沿与进度（旧档缺省为空）
        "mining": (
            {
                "footprint": [int(t.footprint[0]), int(t.footprint[1])],
                "start_surface": {
                    f"{cx},{cz}": int(sy)
                    for (cx, cz), sy in getattr(t, "mine_start_surface", {}).items()
                },
                "shaft": {
                    f"{cx},{cz}": [int(col["front"]) if col["front"] is not None else -1,
                                   float(col["timer"])]
                    for (cx, cz), col in getattr(t, "mine_shaft", {}).items()
                },
            }
            if getattr(t, "is_mining", False) else None
        ),
    }


def _serialize_base_research(br) -> dict:
    """基地手研通道序列化（station=false 科技，无需研究塔；v11+）。"""
    if br is None:
        return None
    return {
        "current": getattr(br, "research_current", None),
        "timer": float(getattr(br, "research_timer", 0.0) or 0.0),
        "total": float(getattr(br, "research_total", 0.0) or 0.0),
        "queue": list(getattr(br, "research_queue", ()) or ()),
    }


def _serialize_belt(b) -> dict:
    """传送带序列化：cell / kind / direction / 带内货物 / 均分器计数 / 桥两条 lane。"""
    d = {
        "entity_id": getattr(b, "entity_id", 0),
        "cell": [b.cell[0], b.cell[1]],
        "kind": b.kind,
        "direction": b.direction,
        "counter": getattr(b, "counter", 0),
    }
    if b.kind == "bridge":
        d["lanes"] = [
            {"direction": lane["direction"],
             "items": [[it["name"], float(it.get("mass", 0.0)), float(it["head"])]
                       for it in lane["items"]]}
            for lane in b.lanes
        ]
    else:
        d["items"] = [[it["name"], float(it.get("mass", 0.0)), float(it["head"])]
                      for it in b.items]
    return d


def _serialize_wire(w) -> dict:
    """电线序列化：cell / kind / 跳闸计时（电流/损耗为求解结果，不持久化）。"""
    return {
        "entity_id": getattr(w, "entity_id", 0),
        "cell": [w.cell[0], w.cell[1]],
        "kind": w.kind,
        "trip_timer": float(getattr(w, "trip_timer", 0.0) or 0.0),
        "tripped": bool(getattr(w, "tripped", False)),
    }


def _enemy_path_is_canonical(e, universe, pathfinder):
    """敌人的当前路径是否是主线/缓存变体（读档能按引用原样挂回）。

    否 = `enemy_pathing._request_repath` 的局部重规划路径（R4-01）：读档
    没有对应缓存，必须把点集一起存档，否则会挂回主线并套错 path_index。
    """
    cur = getattr(e, "path", None)
    if cur is None:
        return True
    sid = getattr(e, "home_spawner_id", -1)
    paths = getattr(universe, "enemy_paths", None) if universe is not None \
        else None
    if isinstance(paths, dict) and paths.get(sid) is cur:
        return True
    if pathfinder is not None and isinstance(sid, int) and sid >= 0:
        entry = pathfinder.variants.get((sid, getattr(e, "type_name", "")))
        if entry and any(cur is p for p in (entry.get("paths") or ())):
            return True
    return False


def _serialize_enemy(e, tower_ids=None, pathfinder=None, tower_by_id=None,
                     universe=None) -> dict:
    """序列化敌人。v12 引用 ID 化：attack_target_id 按塔实体 ID（不再列表索引）。

    tower_ids: 兼容旧调用（{id(Tower): 索引}，v11 及更早）；v12 起用
    tower_by_id: {entity_id: Tower}（sim-contract §6.1）。读档按 ID 建索引。
    pathfinder: 用于判定敌人是否真走在变体路径上（BUG-076）。
    universe: 提供后，非主线/非变体的局部路径把点集一并写档（R4-01）。"""
    path_extra = {}
    cur_path = getattr(e, "path", None)
    if (cur_path is not None and universe is not None
            and not _enemy_path_is_canonical(e, universe, pathfinder)):
        path_extra = {
            "path_points": [list(pt) for pt in cur_path.points],
            "path_length": cur_path.length,
            "path_avg_slope": cur_path.avg_slope,
            "path_dig_cells": [list(c) for c in cur_path.dig_cells],
        }
    at = getattr(e, "attack_target", None)
    attack_target = None
    attack_target_id = 0
    if at is not None:
        if tower_by_id is not None:
            attack_target_id = getattr(at, "entity_id", 0)
        elif tower_ids:
            attack_target = tower_ids.get(id(at))
    # 是否真用变体路径（history#BUG-076）：存档格式里 path_variant=0 既可能是变体 0，
    # 也可能是出生时寻路失败退回主线的敌人。按对象同一性比对当前变体集，
    # 只在确实命中变体时置 True，读档才挂变体，否则保持主线。
    on_variant = False
    sid = getattr(e, "home_spawner_id", -1)
    if pathfinder is not None and isinstance(sid, int) and sid >= 0:
        entry = pathfinder.variants.get((sid, e.type_name))
        if entry:
            cur = getattr(e, "path", None)
            on_variant = any(cur is vp for vp in (entry.get("paths") or []))
    return {
        "type_name": e.type_name,
        "entity_id": getattr(e, "entity_id", 0),
        "position": list(e.position),
        "path_ref": getattr(e, "home_spawner_id", -1),
        "path_index": e.path_index,
        "health": e.health,
        "max_health": e.max_health,
        "speed": e.speed,
        "reward": e.reward,
        # 历史字段（#2 遗留）：仅往返保存，无玩法消费方。R4 已移除掉落波次
        # 加成（rewards.award_kill 只用 enemy.reward + DROP_TABLES rng），故本
        # 字段不再影响击杀掉落；保留以维持 v12 存档格式与 golden fixture 稳定。
        "spawn_wave": getattr(e, "spawn_wave", 0),
        "active": e.active,
        "slow_timer": e.slow_timer,
        "slow_factor": e.slow_factor,
        "wobble_amp": e.wobble_amp,
        "wobble_freq": e.wobble_freq,
        "wobble_phase": e.wobble_phase,
        "time": e.time,
        "path_noise": e.path_noise,
        "personality": dict(e.personality) if e.personality else None,
        # 行为状态机字段（v2+）
        "behavior": getattr(e, "behavior", "wave"),
        # 攻击目标（v10+ 列表索引；v12 起 entity_id，None = 无目标）
        "attack_target": attack_target,
        "attack_target_id": attack_target_id,
        "home_spawner_id": getattr(e, "home_spawner_id", -1),
        "has_message": getattr(e, "has_message", False),
        "scout_returned_with_message": getattr(e, "scout_returned_with_message", False),
        "wander_heading": getattr(e, "wander_heading", 0.0),
        "wander_turn_timer": getattr(e, "wander_turn_timer", 0.0),
        "wander_lifetime": getattr(e, "wander_lifetime", 0.0),
        "return_path": [list(pt) for pt in getattr(e, "return_path", ())],
        "return_path_index": getattr(e, "return_path_index", 0),
        # 寻路状态（v5+）
        "path_variant": getattr(e, "path_variant", 0),
        # 是否真用变体路径（v10+，history#BUG-076）：读档据此决定挂变体还是保持主线
        "on_variant": on_variant,
        "path_version": getattr(e, "path_version", -1),
        "attack_timer": getattr(e, "attack_timer", 0.0),
        "dig_target": list(getattr(e, "dig_target", None) or []),
        "dig_progress": getattr(e, "dig_progress", 0.0),
        "dig_y": getattr(e, "dig_y", None),
        "dig_base_y": getattr(e, "dig_base_y", None),
        "dig_passed": bool(getattr(e, "dig_passed", False)),
        "dug_count": getattr(e, "_dug_count", 0),
        # history#BUG-103：会话是否改低了目标列通行高度（读档续挖时需保留，否则
        # 地形变化漏 bump world_version）
        "dig_marked_passage": bool(getattr(e, "_dig_marked_passage", False)),
        "repath_timer": getattr(e, "repath_timer", 0.0),
        # history#R3-history#H1：history#BUG-105"原地等待"标记必须进存档——否则读档后等待态敌人变
        # 主动攻基地（恢复主线末段 + waiting=False → 走完末段即结算 reached_base）。
        "waiting_for_path": bool(getattr(e, "waiting_for_path", False)),
        # 非标准侦察兵配置（v6+）：丢失会让高地带/森林哨兵读档后退回标准侦察兵
        "scout_cfg": (dict(getattr(e, "scout_cfg", None))
                      if getattr(e, "scout_cfg", None) else None),
        # history#F1：新物理瞬态字段。vy（垂直速度）与 _fall_peak_y（滞空期间的
        # 坠落峰值，用于"峰值−落地面"结算）丢失会让读档后半空敌人按
        # 新峰值重新累计，坠落伤害漏算；stagger_timer 丢失让击退硬直清零。
        "vy": getattr(e, "vy", 0.0),
        "_fall_peak_y": getattr(e, "_fall_peak_y", None),
        "stagger_timer": getattr(e, "stagger_timer", 0.0),
        # 非主线/非变体的局部路径点（R4-01；空 dict = 引用可原样恢复）
        **path_extra,
    }


def _serialize_projectile(p) -> dict:
    return {
        "position": list(p.position),
        "velocity": list(p.velocity),
        "damage": p.damage,
        "lifetime": p.lifetime,
        "active": p.active,
        "splash_radius": p.splash_radius,
        "splash_falloff": p.splash_falloff,
        "slow_factor": p.slow_factor,
        "slow_duration": p.slow_duration,
        "bonus_vs": p.bonus_vs,
        "bonus_mult": p.bonus_mult,
        # 命中冲量(N·s)：_fire 从塔/武器定义注入（stone_thrower 260 等）。
        # 漏写会让读档时仍在飞的弹丢失击退（history#R18-proj-kb）——
        # 位移 = J/mass×KNOCKBACK_STAGGER_TIME，落点/挤压伤害随之改变。
        "knockback": float(getattr(p, "knockback", 0.0) or 0.0),
        # source_tower_id 在 _serialize_projectiles_v12 中填充（需查 towers 映射）
    }


def _serialize_pickup(p) -> dict:
    return {
        "position": list(p.position),
        "item_type": p.item_type,
        "item_name": p.item_name,
        "amount": p.amount,
        "active": p.active,
        "time": p.time,
    }


def _serialize_camera(cam) -> dict:
    return {
        "mode": cam.mode,
        "target": list(cam.target),
        "distance": cam.distance,
        "altitude": cam.altitude,
        "azimuth": cam.azimuth,
        "pos_2d": list(cam.pos_2d),
        "zoom_2d": cam.zoom_2d,
    }


def _serialize_rng(rng) -> list:
    """random.Random.getstate() → JSON 可序列化列表。"""
    state = rng.getstate()
    return [state[0], list(state[1]), state[2]]


def _serialize_paths(universe) -> list:
    """序列化主线刷怪路径（dict by spawner_id → 自包含扁平列表）。"""
    paths_data = []
    for sid, pd in universe.enemy_paths.items():
        paths_data.append({
            "spawner_id": sid,
            "points": [list(pt) for pt in pd.points],
            "length": pd.length,
            "avg_slope": pd.avg_slope,
        })
    return paths_data


def _serialize_variants(game) -> list:
    """序列化寻路变体路径（v5+，{(sid,type): [PathData]} → 扁平列表）。"""
    variants_data = []
    pf = getattr(game, "pathfinder", None)
    if pf is not None:
        for (sid, type_name), entry in pf.variants.items():
            for idx, pd in enumerate(entry.get("paths", [])):
                variants_data.append({
                    "spawner_id": sid,
                    "type_name": type_name,
                    "index": idx,
                    "points": [list(pt) for pt in pd.points],
                    "length": pd.length,
                    "avg_slope": pd.avg_slope,
                    "dig_cells": [list(c) for c in pd.dig_cells],
                    # 变体版本号（history#BUG-072）：-1 = 存档时已失效（陈旧路径）。
                    # 不存会让读档把陈旧变体当成当前版本复活。
                    "version": entry.get("version", -1),
                })
    return variants_data


def _serialize_spawners(game, universe) -> list:
    """序列化刷怪点运行时状态（dict by spawner_id → 扁平列表，附坐标）。"""
    return [
        {
            "spawner_id": rt.spawner_id,
            "mode": rt.mode,
            "wave_num": rt.wave_num,
            "spawn_timer": rt.spawn_timer,
            "spawn_interval": rt.spawn_interval,
            "enemy_count": rt.enemy_count,
            "max_enemies": rt.max_enemies,
            "enemy_types": list(rt.enemy_types),
            "between_wave": rt.between_wave,
            "between_timer": rt.between_timer,
            "scout_batch_spawned": rt.scout_batch_spawned,
            "scouts_pending": rt.scouts_pending,
            "message_received": rt.message_received,
            # 受阻类型集合（history#R20-spawner-blocked）：UI 的 "PATH BLOCKED"
            # 标注与 HUD 阻塞计数读它；不落盘会让读档后阻塞提示消失（要到下一
            # 次出兵尝试才由 _type_reachable 重新填）。旧档缺键 → 空集。
            "blocked_types": sorted(rt.blocked_types),
            "x": universe.spawners[rt.spawner_id].x if rt.spawner_id in universe.spawners else 0,
            "z": universe.spawners[rt.spawner_id].z if rt.spawner_id in universe.spawners else 0,
        }
        for rt in game.spawners.values()
    ]


def _serialize_world(universe) -> dict:
    """序列化世界状态：RNG / 已采集格 / 地形编辑 / 挖掘进度 / 天气。"""
    return {
        "rng_state": _serialize_rng(universe.rng),
        "harvested_cells": [list(c) for c in universe.harvested_cells],
        "world_version": universe.world_version,
        "block_edits": [[x, y, z, b]
                        for (x, y, z), b in universe.block_edits.items()],
        "surface_override": [[x, z, y]
                             for (x, z), y in universe.surface_override.items()],
        # history#R5：玩家挖掘中断进度（按格）与部分产量池（按材料）。旧档缺省
        # → 空（读档 .get 兜底），无需升 SAVE_VERSION。
        "dig_progress": [[x, y, z, round(v["acc"], 3), round(v["frac"], 6)]
                         for (x, y, z), v in universe.dig_progress.items()],
        "dig_credit": dict(universe.dig_credit),
        "weather": {
            "is_raining": universe.weather.is_raining,
            "is_snowing": universe.weather.is_snowing,
            "intensity": universe.weather.intensity,
            "wind_direction": universe.weather.wind_direction,
            "wind_strength": universe.weather.wind_strength,
        },
        "weather_timer": universe.weather_timer,
    }


def _serialize_projectiles_v12(entities, tower_by_id) -> list:
    """序列化抛射体（v12：source_tower_id 按实体 ID，不再用列表索引）。"""
    projectiles = []
    for p in entities.projectiles:
        pd = _serialize_projectile(p)
        pd["entity_id"] = p.entity_id
        pd["source_tower_id"] = (
            getattr(p.source, "entity_id", 0) if p.source else 0)
        projectiles.append(pd)
    return projectiles


def serialize_game(game) -> dict:
    """遍历 game.* 提取全部可保存状态（v12 分段格式，sim-contract §6.1）。

    分段：sim/player/research/waves/entities/world/ui/camera。实体段含
    entity_id（写前 ensure_ids 补发）；跨实体引用只写 ID（projectile
    source_tower_id / enemy attack_target_id / research.towers 键）。
    """
    universe = game.universe
    pf = getattr(game, "pathfinder", None)
    entities = getattr(game, "entities", None)
    if entities is None:
        # 兼容无容器对象（make_test_saves FakeGame 等工具结构）：
        # 用列表直挂字段临时包一个 EntityStore
        from sim.state.entities import EntityStore
        entities = EntityStore()
        entities.towers = list(getattr(game, "towers", ()))
        entities.enemies = list(getattr(game, "enemies", ()))
        entities.projectiles = list(getattr(game, "projectiles", ()))
        entities.pickups = list(getattr(game, "pickups", ()))
        entities.belts = list(getattr(game, "belts", ()))
        entities.wires = list(getattr(game, "wires", ()))

    # 写档前确保实体 ID 齐全（v12：引用只写 ID，不许 0）
    entities.ensure_ids()

    # 路径/变体/世界状态
    paths_data = _serialize_paths(universe)
    variants_data = _serialize_variants(game)
    world_state = _serialize_world(universe)

    # 实体按 ID 序列化（塔研究槽进 research.towers，塔段不写 research）
    tower_by_id = {}
    towers_data = []
    research_towers = {}
    for t in entities.towers:
        td = _serialize_tower(t)
        # v12（§4.3）：研究状态不再写塔段——写入 research.towers[str(id)]
        td.pop("research", None)
        td["entity_id"] = t.entity_id
        towers_data.append(td)
        tower_by_id[t.entity_id] = t
        slot = getattr(t, "_research_slot", None)
        if slot is not None and t.entity_id:
            research_towers[str(t.entity_id)] = {
                "current": getattr(slot, "research_current", None),
                "timer": float(getattr(slot, "research_timer", 0.0) or 0.0),
                "total": float(getattr(slot, "research_total", 0.0) or 0.0),
                "queue": list(getattr(slot, "research_queue", ()) or ()),
            }

    # 敌人/弹丸/拾取/物流（v12 引用 ID 化）
    enemies_data = []
    for e in entities.enemies:
        ed = _serialize_enemy(e, tower_by_id=tower_by_id, pathfinder=pf,
                              universe=universe)
        ed["entity_id"] = e.entity_id
        enemies_data.append(ed)
    projectiles_data = _serialize_projectiles_v12(entities, tower_by_id)
    pickups_data = []
    for p in entities.pickups:
        pd = _serialize_pickup(p)
        pd["entity_id"] = p.entity_id
        pickups_data.append(pd)

    game_state = getattr(game, "sim", None)
    base = game.base or (game_state.base if game_state else None)

    return {
        "version": config.SAVE_VERSION,
        "created_at": time.time(),
        "seed": universe.seed,
        "sim": {
            "game_time": game.game_time,
            "base": {
                "health": base.health,
                "max_health": base.max_health,
            },
        },
        "player": {
            "money": game.money,
            "score": game.score,
            "inventory": {
                "materials": dict(game.inventory.materials),
                "weapons": dict(game.inventory.weapons),
                "tools": sorted(game.inventory.tools),
            },
        },
        "research": {
            "unlocked": sorted(game.research.state.unlocked),
            "base": _serialize_base_research(game.research.state.base_lane),
            "towers": research_towers,
        },
        "waves": {
            "wave": game.wave,
            "wave_delay": game.wave_delay,
            "spawners": _serialize_spawners(game, universe),
        },
        "entities": {
            "next_id": entities.entity_seq + 1,
            "towers": towers_data,
            "belts": [_serialize_belt(b) for b in entities.belts],
            "wires": [_serialize_wire(w) for w in entities.wires],
            "enemies": enemies_data,
            "projectiles": projectiles_data,
            "pickups": pickups_data,
        },
        "world": {
            "paths": paths_data,
            "variants": variants_data,
            "state": world_state,
        },
        "ui": {
            "wave_announcement_timer": game.wave_announcement_timer,
        },
        "camera": _serialize_camera(game.camera),
    }