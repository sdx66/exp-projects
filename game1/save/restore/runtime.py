"""save/restore/runtime.py - 读档编排与运行时恢复（7.5.3a 拆包）。

核心字段/刷怪点运行时/大本营背包科技/实体重建与塔格重登记/交互态复位 +
deserialize_into（公开编排入口）。依赖同包 common/research/towers/
logistics/enemies 与 sim.state.waves，不 import game/渲染/ui。
"""

from __future__ import annotations

import math
import time

from sim.state.waves import SpawnerRuntime
from save.restore.common import (
    _seg, _game_money, _game_score, _game_wave, _game_game_time,
    _game_wave_delay, _game_wave_announcement_timer,
)
from save.restore.sanitize import spawner_runtime_fields
from save.restore.research import _restore_base_research, _restore_lane_from_dict
from save.restore.towers import _restore_towers
from save.restore.logistics import _restore_belts, _restore_wires
from save.restore.enemies import (_restore_enemies, _restore_projectiles,
                                  _restore_pickups)

__all__ = [
    "_restore_core_fields", "_restore_spawner_runtimes",
    "_restore_base_inventory_tech", "_register_towers_and_restamp",
    "_restore_entities", "_reset_interaction_state", "deserialize_into",
]


def _restore_core_fields(game, data):
    """恢复核心数值字段（money/score/wave/时间/波次延迟与播报计时；v12 分段）。"""
    game.money = _game_money(data)
    game.score = _game_score(data)
    game.wave = _game_wave(data)
    game.game_time = _game_game_time(data)
    game.wave_delay = _game_wave_delay(data)
    game.wave_announcement_timer = _game_wave_announcement_timer(data)


def _restore_spawner_runtimes(game, spawners_data):
    """恢复刷怪点运行时状态（v2+，dict by spawner_id），并标记哈希待重建。"""
    game.spawners = {}
    if not isinstance(spawners_data, (list, tuple)):
        game.spawner_hash_dirty = True
        return
    for sd in spawners_data:
        fields = spawner_runtime_fields(sd)  # R4-03：逐字段数值/枚举兜底
        if fields is None:
            continue
        sid = fields["spawner_id"]
        # 存档里的刷怪点可能因世界生成规则变化/旧档坐标失效而无法重新
        # 材料化（`_restore_spawner_positions` 会跳过）。保留这类"幽灵"
        # runtime 会让 UI 计数（HUD/刷怪点面板摘要）与实际可用的
        # universe.spawners 不一致，且永远无法出兵，故恢复时直接丢弃。
        if sid not in game.universe.spawners:
            continue
        # 受阻类型（history#R20-spawner-blocked）随 **fields 恢复；旧档无该键
        # 时为空集，由出兵判定/本次会话重估重建。
        game.spawners[sid] = SpawnerRuntime(**fields)
    game.spawner_hash_dirty = True


def _restore_base_inventory_tech(game, data):
    """恢复大本营血量 / 背包 / 科技解锁与基地手研通道（v12 分段）。"""
    # 8) 大本营（v12：sim.base）
    base_data = _seg(data, "base")
    if not isinstance(base_data, dict):
        base_data = {}
    saved_max = base_data.get("max_health")
    if (isinstance(saved_max, (int, float)) and not isinstance(saved_max, bool)
            and math.isfinite(saved_max) and saved_max > 0):
        game.base.max_health = saved_max
    saved_hp = base_data.get("health")
    if (isinstance(saved_hp, (int, float)) and not isinstance(saved_hp, bool)
            and math.isfinite(saved_hp)):
        game.base.health = max(0, min(saved_hp, game.base.max_health))

    # 9) 背包（v12：player.inventory）
    inv = _seg(data, "inventory")
    if not isinstance(inv, dict):
        inv = {}
    materials = inv.get("materials")
    if not isinstance(materials, dict):
        materials = {}
    game.inventory.materials = {
        str(k): max(0.0, float(v)) for k, v in materials.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
        and math.isfinite(v)}
    weapons = inv.get("weapons")
    game.inventory.weapons = dict(weapons) if isinstance(weapons, dict) else {}
    tools = inv.get("tools")
    game.inventory.tools = (set(tools) if isinstance(tools, (list, tuple, set))
                            else set())

    # 10) 科技（v12：research.unlocked + research.base（=旧 base_research）；
    #     研究状态按塔恢复，见 _restore_towers 的 research 段 / research.towers）
    tech = _seg(data, "tech")
    if not isinstance(tech, dict):
        tech = {}
    unlocked = tech.get("unlocked")
    game.research.state.unlocked = (set(unlocked)
                                    if isinstance(unlocked, (list, tuple, set))
                                    else set())
    _restore_base_research(game.research.state.base_lane, tech)


def _register_towers_and_restamp(game, universe):
    """读档后重登记塔格（BUG-017）并重戳变体缓存版本号（BUG-134）。"""
    # 读档后重新登记塔格（history#BUG-017）：Universe(seed) 的 _tower_cells/_wall_cells
    # 为空，寻路读这两个集合，不重登记会让敌人穿塔、城墙失效。
    for _t in game.towers:
        if not getattr(_t, "active", True):
            continue
        _rect = _t.body_rect() if hasattr(_t, "body_rect") else None
        if getattr(_t, "is_mining", False):
            for _cx, _cz in _t.footprint_cells():
                universe.add_tower_cell(_cx, _cz, is_wall=_t.no_attack,
                                        body_rect=_rect)
        else:
            universe.add_tower_cell(math.floor(_t.position[0]),
                                    math.floor(_t.position[2]),
                                    is_wall=_t.no_attack, body_rect=_rect)
    # 重戳变体缓存版本号（history#BUG-134）：上面的 add_tower_cell 会推进
    # universe.world_version，而 pathfinder._seen_version 仍是构造时的 -1。
    # 读档后首次 begin_frame() 会因 -1 != world_version 触发 invalidate()，
    # 把 _restore_variants 刚按旧 version 存入的变体全部标脏、每帧重算一遍，
    # 使存档里的 variants 永远不生效。塔/地形与变体计算时完全一致，重戳合法。
    _pf = getattr(game, "pathfinder", None)
    if _pf is not None:
        _pf.restamp(game.universe.world_version)


def _restore_entities(game, data, universe):
    """重建实体（塔/传送带/电线/敌人/抛射体/掉落物）并重登记塔格（v12 分段）。"""
    entities = game.entities
    entities.towers = _restore_towers(data, _seg(data, "towers") or [])
    _register_towers_and_restamp(game, universe)
    tower_by_id = {t.entity_id: t for t in entities.towers if t.entity_id}
    belt_overflow = {}
    entities.belts = _restore_belts(data, _seg(data, "belts") or [], universe,
                                     overflow=belt_overflow)
    for _m, _kg in belt_overflow.items():
        game.inventory.add_material(_m, _kg)
    entities._belt_by_cell = {b.cell: b for b in entities.belts}
    entities.wires = _restore_wires(data, _seg(data, "wires") or [], universe)
    entities._wire_by_cell = {w.cell: w for w in entities.wires}
    entities.enemies = _restore_enemies(data, universe, _seg(data, "enemies") or [],
                                        pathfinder=game.pathfinder,
                                        towers=tower_by_id)
    entities.projectiles = _restore_projectiles(data, tower_by_id,
                                                 _seg(data, "projectiles") or [])
    entities.pickups = _restore_pickups(_seg(data, "pickups") or [])
    # v12：恢复 next_id 与研究槽（research.towers 按塔 ID 键）
    ents = (data.get("entities") or {})
    next_id = ents.get("next_id")
    if isinstance(next_id, int) and next_id > 0:
        entities.entity_seq = max(entities.entity_seq, next_id - 1)
    entities.research_slots.clear()
    research_seg = (data.get("research") or {}).get("towers") or {}
    for t in entities.towers:
        if not t.entity_id:
            continue
        rd = research_seg.get(str(t.entity_id))
        slot = getattr(t, "_research_slot", None)
        if rd is not None and slot is not None:
            _restore_lane_from_dict(slot, rd, data)
            entities.research_slots[t.entity_id] = slot


def _reset_interaction_state(game):
    """重置读档后的交互/建造/面板/Toast/帧统计等瞬态交互字段。

    game.state 用字符串常量（GameState.PLAYING 即 "playing"，规避
    save/restore 对 game 的 import——sim-contract save/ 边界）。
    """
    game.state = "playing"
    game.placing_tower = False
    game.selected_tower_type = None
    game.placement_position = None
    game.interaction_mode = "none"
    game.selected_weapon = None
    game.placing_belt = False
    game.selected_belt = None
    game.belt_direction = 1
    game.placing_wire = False
    game.selected_power = None
    game.power_kind_sel = "wire"
    game.power_state = None
    game.craft_panel_open = False
    game.craft_timer = 0.0
    game.craft_action = None
    game.toast_message = None
    game.toast_timer = 0.0
    game.fps = 0.0
    game.frame_count = 0
    game.fps_window_start = time.perf_counter()


def deserialize_into(game, data, universe):
    """在已构造的 game 骨架上执行全部恢复步骤（7.3.7 拆自 deserialize_game）。

    app/loading.deserialize_game = 骨架构造（_build_game_skeleton）+
    本函数。恢复步骤与原 deserialize_game 的 7~12 段一致。
    """
    # 7) 核心字段（v12 分段经 _seg/_game_* 读取）
    _restore_core_fields(game, data)

    # 7.5) 刷怪点运行时（v2+，dict by spawner_id；v12：waves.spawners）
    _restore_spawner_runtimes(game, _seg(data, "spawners") or [])

    # 8)~10) 大本营 / 背包 / 科技
    _restore_base_inventory_tech(game, data)

    # 11) 实体（塔/传送带/电线/敌人/抛射体/掉落物）
    _restore_entities(game, data, universe)

    # 12) 重置交互态
    _reset_interaction_state(game)

    return game