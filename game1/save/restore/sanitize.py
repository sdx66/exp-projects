"""save/restore/sanitize.py - 读档字段类型兜底（R4-03，7.x 拆包）。

读档路径不能把 JSON 里的坏值（字符串/None/NaN/Infinity）原样写进
模拟字段：载入本身可能成功，但下一帧 `+= dt` / 乘法 / 比较会抛未捕获
TypeError 崩主循环（history#R36-restore-type）。本模块集中提供：
- number：有限数值 → 指定类型，否则回退默认；
- valid_position：三个有限数值的坐标；
- spawner_runtime_fields：SpawnerRuntime 构造参数；
- apply_enemy_stats / apply_enemy_dig：敌人数值/挖掘瞬态；
- apply_tower_stats：塔基础数值；
- sanitized_return_path：敌人回巢路径点。

纯数据层：只依赖 common.finite_number 与 math；不 import game/渲染/ui。
"""

from __future__ import annotations

from save.restore.common import finite_number

__all__ = [
    "number", "valid_position", "spawner_runtime_fields",
    "apply_enemy_stats", "apply_enemy_dig", "apply_tower_stats",
    "sanitized_return_path",
]


def number(mapping, key, default, *, integer=False, minimum=None,
           maximum=None):
    """从 mapping 取有限数值；坏值/缺失 → default。可夹取上下限。"""
    value = mapping.get(key, default)
    if not finite_number(value):
        return default
    if integer:
        value = int(value)
    # 非 integer 字段保留原 int/float 类型：旧实现直接 .get() 赋值，golden
    # 语义快照按数值类型序列化（50 与 50.0 哈希不同）。仅在越界夹取时
    # 才可能改变类型。
    if minimum is not None and value < minimum:
        value = minimum
    if maximum is not None and value > maximum:
        value = maximum
    return value


def valid_position(raw):
    """JSON 坐标 → 3 元有限数值 tuple；否则 None（调用方丢弃该实体）。"""
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return None
    if not all(finite_number(v) for v in raw):
        return None
    return tuple(raw)


def spawner_runtime_fields(sd):
    """把存档里的刷怪点运行时记录清洗成 SpawnerRuntime 构造参数。

    返回 None 表示该记录连 spawner_id 都不是合法整数，调用方跳过。
    mode 只接受三种合法态；坏值按 dormant 处理（不会让刷怪点卡在
    永不推进的未知态）。
    """
    if not isinstance(sd, dict):
        return None
    sid = sd.get("spawner_id", 0)
    if isinstance(sid, bool) or not isinstance(sid, int):
        return None
    mode = sd.get("mode", "dormant")
    if mode not in ("dormant", "scouting", "active"):
        mode = "dormant"

    def _types(value):
        if not isinstance(value, (list, tuple)):
            return []
        return [v for v in value if isinstance(v, str)]

    def _flag(value, default):
        return value if isinstance(value, bool) else default

    return {
        "spawner_id": sid,
        "mode": mode,
        "wave_num": number(sd, "wave_num", 0, integer=True, minimum=0),
        # spawn_timer/between_timer 允许负值：存档点可能正处在“计时已过、
        # 尚未被下一帧消费”的合法瞬态（v4 golden 实测 -13.2s）。
        "spawn_timer": number(sd, "spawn_timer", 0.0),
        "spawn_interval": number(sd, "spawn_interval", 0.5, minimum=0.001),
        "enemy_count": number(sd, "enemy_count", 0, integer=True, minimum=0),
        "max_enemies": number(sd, "max_enemies", 0, integer=True, minimum=0),
        "enemy_types": _types(sd.get("enemy_types")),
        "between_wave": _flag(sd.get("between_wave"), True),
        "between_timer": number(sd, "between_timer", 3.0),
        "scout_batch_spawned": _flag(sd.get("scout_batch_spawned"), False),
        "scouts_pending": number(sd, "scouts_pending", 0, integer=True,
                                 minimum=0),
        "message_received": _flag(sd.get("message_received"), False),
        "blocked_types": set(_types(sd.get("blocked_types"))),
    }


def apply_enemy_stats(enemy, ed):
    """敌人数值/外观/性格恢复（坏值回落到构造器默认值）。"""
    enemy.health = number(ed, "health", enemy.health, minimum=0.0)
    enemy.max_health = number(ed, "max_health", enemy.max_health, minimum=0.0)
    enemy.speed = number(ed, "speed", enemy.speed, minimum=0.0)
    enemy.reward = number(ed, "reward", enemy.reward, minimum=0.0)
    enemy.spawn_wave = number(ed, "spawn_wave", 0, integer=True, minimum=0)
    active = ed.get("active", True)
    enemy.active = active if isinstance(active, bool) else True
    enemy.slow_timer = number(ed, "slow_timer", 0.0, minimum=0.0)
    enemy.slow_factor = number(ed, "slow_factor", 1.0, minimum=0.0, maximum=1.0)
    enemy.wobble_amp = number(ed, "wobble_amp", enemy.wobble_amp)
    enemy.wobble_freq = number(ed, "wobble_freq", enemy.wobble_freq)
    enemy.wobble_phase = number(ed, "wobble_phase", enemy.wobble_phase)
    enemy.time = number(ed, "time", enemy.time, minimum=0.0)
    enemy.path_noise = number(ed, "path_noise", enemy.path_noise)
    personality = ed.get("personality")
    if isinstance(personality, dict):
        enemy.personality = dict(personality)
    scout_cfg = ed.get("scout_cfg")
    if isinstance(scout_cfg, dict):
        enemy.scout_cfg = dict(scout_cfg)


def apply_enemy_dig(enemy, ed, waiting_for_path):
    """挖掘目标/进度与物理瞬态（F1）恢复；坏值回落默认。"""
    dig_t = ed.get("dig_target")
    enemy.dig_target = None
    if isinstance(dig_t, (list, tuple)) and len(dig_t) >= 2:
        try:
            enemy.dig_target = (int(dig_t[0]), int(dig_t[1]))
        except (TypeError, ValueError):
            enemy.dig_target = None
    enemy.dig_progress = number(ed, "dig_progress", 0.0, minimum=0.0)
    # dig_y/dig_base_y 直接作为方块 Y 参与整数运算（base+2 等），必须落成
    # int：JSON 的 604.0/number() 的 float 会让 chunk 索引 TypeError。
    dig_y = ed.get("dig_y")
    enemy.dig_y = int(dig_y) if finite_number(dig_y) else None
    dig_base_y = ed.get("dig_base_y")
    enemy.dig_base_y = int(dig_base_y) if finite_number(dig_base_y) else None
    enemy.dig_passed = bool(ed.get("dig_passed", False))
    enemy.dug_count = number(ed, "dug_count", 0, integer=True, minimum=0)
    enemy.dig_marked_passage = bool(ed.get("dig_marked_passage", False))
    enemy.repath_timer = number(ed, "repath_timer", 0.0)
    enemy.waiting_for_path = bool(waiting_for_path)
    enemy.vy = number(ed, "vy", 0.0)
    peak = ed.get("_fall_peak_y")
    enemy.fall_peak_y = peak if finite_number(peak) else None
    enemy.stagger_timer = number(ed, "stagger_timer", 0.0, minimum=0.0)


def sanitized_return_path(raw):
    """回巢路径点：全部为 3 元有限数值才接受，否则返回 None（保持空）。"""
    if not isinstance(raw, (list, tuple)) or not raw:
        return ()
    points = []
    for pt in raw:
        if (not isinstance(pt, (list, tuple)) or len(pt) != 3
                or not all(finite_number(v) for v in pt)):
            return None
        points.append(tuple(pt))
    return tuple(points)


def apply_tower_stats(tower, td, type_name):
    """塔基础数值恢复（R4-03）：坏值不进入伤害/冷却/血量热路径。"""
    from items import CLASSIC_TOWER_MATERIALS
    tower.damage = number(td, "damage", tower.damage, minimum=0.0)
    tower.range = number(td, "range", tower.range, minimum=0.0)
    tower.cooldown = number(td, "cooldown", tower.cooldown, minimum=0.0)
    # cooldown_timer 允许负值：负 = 冷却已过、下一帧可开火（正常瞬态）。
    tower.cooldown_timer = number(td, "cooldown_timer", 0.0)
    active = td.get("active", True)
    tower.active = active if isinstance(active, bool) else True
    saved_max = number(td, "max_hp", None, minimum=0.0)
    if saved_max is not None and saved_max > 0:
        tower.max_hp = float(saved_max)
    hp = td.get("hp")
    if finite_number(hp):
        tower.hp = max(0.0, min(float(hp), tower.max_hp))
    else:
        tower.hp = tower.max_hp
    src = td.get("source")
    if isinstance(src, (list, tuple)) and len(src) >= 2:
        tower.source = (str(src[0]), str(src[1]))
    mat_recipe = td.get("material_recipe")
    if isinstance(mat_recipe, dict):
        tower.material_recipe = dict(mat_recipe)
    elif not tower.material_recipe:
        tower.material_recipe = dict(CLASSIC_TOWER_MATERIALS.get(type_name, {}))
