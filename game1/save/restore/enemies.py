"""save/restore/enemies.py - 读档敌人/抛射体/掉落物恢复（7.5.3a 拆包）。

敌人路径解析（变体优先/主线兜底/侦察怪不挂路径）、个体数值/行为状态机/
挖掘进度恢复，抛射体与掉落物列表重建。只依赖 random 与 sim.entities
（惰性），不 import game/渲染/ui。
"""

from __future__ import annotations

import random

from log import get_logger
from save.restore.enemy_paths import (
    nearest_path_index, restore_enemy_path, variant_path_mismatch,
)
from save.restore.sanitize import (
    apply_enemy_dig, apply_enemy_stats, number, sanitized_return_path,
    valid_position,
)

log = get_logger("save.restore")

__all__ = [
    "_resolve_enemy_path", "_restore_enemy_stats", "_restore_enemy_behavior",
    "_restore_enemy_dig", "_restore_enemies", "_restore_projectiles",
    "_restore_pickups",
]


def _resolve_enemy_path(ed, universe, pathfinder, type_name, path_ref):
    """解析敌人读档路径：变体优先、主线兜底；侦察怪不挂路径。

    返回 (path, all_paths, needs_path, waiting_for_path)；返回 None 表示
    该敌人主线缺失需丢弃（BUG-078）。
    """
    # 变体集优先：读档敌人应挂在它实际使用的变体路径上，而非主线。
    # 主线与变体点集不同，把保存的 path_index 直接套到主线上会跳点/跟错路
    # （原实现只存 path_ref=home_spawner_id，读档总是挂主线）。
    sid = ed.get("home_spawner_id", -1)
    if not isinstance(sid, (int, float)):
        sid = -1
    sid = int(sid)
    behavior = ed.get("behavior", "wave")
    path = None
    all_paths = []
    # 侦察怪（history#BUG-075）：活体侦察怪由 Enemy.as_scout 用 path=None、
    # all_paths=[None] 构造（entities.py），路径字段对它无意义——移动只看
    # wander_heading/return_path。这里同样跳过变体/主线解析，保持 path=None。
    # 围攻/挖掘（attack_tower/dig）虽然不靠 path 移动，但它们交战前是沿
    # 本刷怪点路线行走的，且回到 wave 的状态迁移不会重寻路（history#BUG-127）：
    # 不给它们恢复路径会让读档后 path_points=()，下一帧被误判"抵达大本营"
    # 而直接移除。因此除侦察怪外一律恢复变体/主线（含 attack_tower/dig）。
    is_scout = behavior in ("scout_wander", "scout_return")
    needs_path = not is_scout
    if needs_path and pathfinder is not None:
        variant_entry = pathfinder.variants.get((sid, type_name))
        if variant_entry:
            variants = variant_entry.get("paths") or []
            # 仅当敌人存档时真的走在变体路径上才挂变体（history#BUG-076）。
            # 旧档无 on_variant 字段（缺省 False）一律走主线兜底。
            if variants and ed.get("on_variant", False):
                pv = ed.get("path_variant", 0)
                if not isinstance(pv, int) or not (0 <= pv < len(variants)):
                    pv = 0
                path = variants[pv]
                all_paths = variants
    if needs_path and path is None:
        # 主线敌人：只挂自己刷怪点的主线（history#BUG-077），不再展开全部刷怪点路线。
        own = universe.enemy_paths.get(int(path_ref))
        if own is not None:
            path = own
            all_paths = [own]
        else:
            # 自己刷怪点主线缺失（旧/残缺档）→ 丢弃该敌人（history#BUG-078）：
            # 绝不路由到别的刷怪点路线（原 next(iter(paths.values())) 会走错路）；
            # 也不给 None 路径的 wave 怪（会因 path_index>=0 立刻判"抵达大本营"）。
            return None
    # history#R3-history#H1：读档保持"原地等待"（history#BUG-105，无解重寻路清空路径的标记）。
    # 此时不恢复任何路径（path_points=()，同活体等待态语义），否则敌人
    # 恢复出主线末段、walking 态被动走向大本营，走完末段即被结算
    # reached_base。地形编辑（world_version bump）会触发重估自愈。
    waiting_for_path = bool(ed.get("waiting_for_path", False))
    if waiting_for_path and needs_path:
        path = None
        all_paths = []
    return path, all_paths, needs_path, waiting_for_path


def _restore_enemy_stats(enemy, ed):
    """恢复敌人数值属性（R4-03：坏值回落默认，不进入速度/血量热路径）。"""
    apply_enemy_stats(enemy, ed)


def _restore_enemy_behavior(enemy, ed, towers, universe, needs_path):
    """恢复行为状态机/攻击目标/侦察消息/寻路版本字段（v2+/v5+/SV1）。

    towers: 要么 v11 列表（attack_target 按索引还原），要么 v12
    {entity_id: Tower} 映射（attack_target_id 还原）——见 _restore_enemies。
    """
    # 行为状态机字段（v2+，旧存档用 getattr 兜底默认值）
    behavior = ed.get("behavior", "wave")
    enemy.behavior = behavior if isinstance(behavior, str) else "wave"
    # 攻击目标（history#BUG-070）：不还原会让攻塔中的敌人读档后
    # attack_target=None，下一帧弃攻回 wave。v12 按 entity_id 建索引；
    # 旧档（v11 及更早）按 towers 列表索引。
    if enemy.behavior == "attack_tower":
        at_id = ed.get("attack_target_id")
        if isinstance(at_id, int) and at_id > 0 and isinstance(towers, dict):
            enemy.attack_target = towers.get(at_id)
        else:
            at_idx = ed.get("attack_target")
            if (isinstance(at_idx, int) and isinstance(towers, (list, tuple))
                    and 0 <= at_idx < len(towers)):
                enemy.attack_target = towers[at_idx]
    home_sid = ed.get("home_spawner_id", -1)
    enemy.home_spawner_id = (home_sid if isinstance(home_sid, int)
                             and not isinstance(home_sid, bool) else -1)
    enemy.has_message = bool(ed.get("has_message", False))
    enemy.scout_returned_with_message = bool(
        ed.get("scout_returned_with_message", False))
    enemy.wander_heading = number(ed, "wander_heading", enemy.wander_heading)
    enemy.wander_turn_timer = number(ed, "wander_turn_timer",
                                     enemy.wander_turn_timer)
    enemy.wander_lifetime = number(ed, "wander_lifetime", 0.0, minimum=0.0)
    rp = sanitized_return_path(ed.get("return_path"))
    if rp is not None:
        enemy.return_path = rp
    enemy.return_path_index = number(ed, "return_path_index", 0, integer=True,
                                     minimum=0)
    # 寻路状态（v5+，旧存档用默认值）
    enemy.path_variant = number(ed, "path_variant", 0, integer=True, minimum=0)
    # history#SV1（A 类行为 bug）：读档时 world_version 已被抬升（为失效缓存），
    # pathfinder._seen_version 也已重戳（history#BUG-134），但敌人 path_version 若
    # 沿用存档旧值，会与当前 world_version 恒失配——读档后带路径敌人
    # ≤PATH_REPATH_CHECK_INTERVAL(2s) 内全部多余重寻路、可能换变体路线
    # （"读档后走位飘"的真实来源）。与 pathfinder 重戳同口径：非侦察敌人
    # （needs_path，含已恢复路径与原地等待 waiting_for_path 两类）把
    # path_version 对齐到当前 world_version。这与活体 _request_repath 的
    # 不变式一致——无论拿到路径还是进入等待，均置 path_version=
    # world_version（entities.py 两分支）。侦察怪路径字段无意义，保持存档值。
    # 后续地形再变化（world_version bump）仍会正常触发重估自愈。
    if needs_path:
        enemy.path_version = universe.world_version
    else:
        enemy.path_version = number(ed, "path_version", -1, integer=True)
    enemy.attack_timer = number(ed, "attack_timer", 0.0)


def _restore_enemy_dig(enemy, ed, waiting_for_path):
    """恢复挖掘进度与瞬态字段（dig_* / repath_timer / waiting_for_path / F1 物理）。"""
    apply_enemy_dig(enemy, ed, waiting_for_path)


def _restore_enemies(data, universe, enemies_data, pathfinder=None, towers=None):
    """从存档重建敌人列表。未知类型/路径越界兜底。

    towers: v11 列表（attack_target 按索引还原，BUG-070）或 v12
    {entity_id: Tower} 映射（attack_target_id 还原）——_restore_enemy_behavior
    按容器类型分支。
    """
    from sim.entities import ENEMY_TYPES, Enemy
    enemies = []
    tower_by_id = towers if isinstance(towers, dict) else None
    if not isinstance(enemies_data, (list, tuple)):
        return enemies
    for ed in enemies_data:
        if not isinstance(ed, dict):
            continue
        type_name = ed.get("type_name", "")
        et = ENEMY_TYPES.get(type_name)
        if et is None:
            log.warning("跳过未知敌人类型: %s", type_name)
            continue
        pos = valid_position(ed.get("position"))
        if pos is None:
            continue  # 坐标坏值：丢弃该敌人（R4-03）
        path_ref = ed.get("path_ref", 0)
        if not isinstance(path_ref, (int, float)):
            path_ref = -1
        resolved = _resolve_enemy_path(ed, universe, pathfinder, type_name,
                                       path_ref)
        if resolved is None:
            # 局部路径自带点集：即使该刷怪点主线缺失也可独立恢复。
            if (ed.get("behavior") not in ("scout_wander", "scout_return")
                    and not ed.get("waiting_for_path", False)):
                exact = restore_enemy_path(ed)
                if exact is not None:
                    resolved = (exact, [exact], True, False)
        if resolved is None:
            continue
        path, all_paths, needs_path, waiting_for_path = resolved
        # R4-01：非主线/非变体的局部路径带点集进档，优先原样恢复。
        exact_path = None
        if needs_path and not waiting_for_path:
            exact_path = restore_enemy_path(ed)
        if exact_path is not None:
            path = exact_path
            all_paths = [exact_path]
        saved_index = ed.get("path_index", 0)
        if isinstance(saved_index, bool) or not isinstance(saved_index, int):
            saved_index = 0
        path_index = saved_index
        if path is not None and path.points:
            # R4-02：存档在变体上、读档没挂回同一条变体时，旧索引属于
            # 另一条几何，按敌人位置投影到实际挂上的路径。
            if exact_path is None and variant_path_mismatch(ed, path, pathfinder):
                path_index = nearest_path_index(path, pos)
            # history#BUG-103：越界/负索引夹到合法范围。
            path_index = min(max(0, path_index), len(path.points) - 1)
        if waiting_for_path and needs_path:
            path_index = 0
        # 注入 universe 的种子随机源（history#BUG-131）：不传 rng 会让 Enemy 内部回退到
        # 模块级 random，破坏活体敌人（game 传入 universe.rng）的种子可复现性。
        # 个体 wobble 参数另行从存档覆盖（下方），此处只保证运行时随机流一致。
        # #4 读档 RNG 脱同步：不能直接把 universe.rng 传给构造器——Enemy.__init__
        # 会消费 8 个随机数（wobble_amp/freq/phase/time/path_noise/repath_timer/
        # wander_heading），而这些值随后被存档覆盖；若用 universe.rng 构造，
        # 读档后随机流被额外推进 N×8 步，与"存档点继续在线播放"脱同步。
        # 因此构造用一次性独立 rng（只生成会被覆盖的占位值），之后再把手动
        # 选择的种子源挂回 enemy.rng，运行时决策由此继续从 universe.rng 取数。
        enemy = Enemy(et, pos, path,
                      all_paths=(all_paths if path is not None else None),
                      path_index=path_index,
                      rng=random.Random())
        # v12：恢复实体 ID（写档前 ensure_ids，读档按原值）
        eid = ed.get("entity_id")
        if isinstance(eid, int) and eid > 0:
            enemy.entity_id = eid
        enemy.rng = universe.rng
        # 覆盖所有个体属性
        _restore_enemy_stats(enemy, ed)
        _restore_enemy_behavior(enemy, ed,
                                tower_by_id if tower_by_id is not None else towers,
                                universe, needs_path)
        _restore_enemy_dig(enemy, ed, waiting_for_path)
        enemies.append(enemy)
    return enemies


def _restore_projectiles(data, towers, projectiles_data):
    """从存档重建抛射体列表。towers: v11 列表或 v12 {entity_id: Tower} 映射。"""
    from sim.entities import Projectile
    tower_by_id = towers if isinstance(towers, dict) else None
    projectiles = []
    for pd in projectiles_data:
        try:
            pos = tuple(pd.get("position", [0, 0, 0]))
            vel = tuple(pd.get("velocity", [0, 0, 0]))
        except (TypeError, ValueError):
            continue
        damage = pd.get("damage", 0)
        proj = Projectile(pos, vel, damage)
        # v12：恢复实体 ID
        eid = pd.get("entity_id")
        if isinstance(eid, int) and eid > 0:
            proj.entity_id = eid
        proj.lifetime = pd.get("lifetime", proj.lifetime)
        proj.active = pd.get("active", True)
        proj.splash_radius = pd.get("splash_radius", 0.0)
        proj.splash_falloff = pd.get("splash_falloff", 0.0)
        proj.slow_factor = pd.get("slow_factor", 1.0)
        proj.slow_duration = pd.get("slow_duration", 0.0)
        proj.bonus_vs = pd.get("bonus_vs")
        proj.bonus_mult = pd.get("bonus_mult", 1.0)
        # 旧档无 knockback 键 → 0（与 v12 及更早的"无击退"行为一致）
        proj.knockback = float(pd.get("knockback", 0.0) or 0.0)
        # 弹源塔（v12 按 entity_id；旧档 source_tower 是列表索引）
        src_id = pd.get("source_tower_id")
        if isinstance(src_id, int) and src_id > 0 and tower_by_id is not None:
            proj.source = tower_by_id.get(src_id)
        else:
            src_tower = pd.get("source_tower")
            if (isinstance(src_tower, int) and isinstance(towers, (list, tuple))
                    and 0 <= src_tower < len(towers)):
                proj.source = towers[src_tower]
            else:
                proj.source = None
        projectiles.append(proj)
    return projectiles


def _restore_pickups(pickups_data):
    """从存档重建掉落物列表。

    只按已知键构造 Pickup，未知/多余键被显式忽略——这是有意为之，非疏漏：
    v4–v11 旧档 pickups[*] 含 bob_phase/bob_speed（旧 bob 视觉参数），现
    Pickup 已无这两个字段（bob 视觉改由累加的 time / frame_count 驱动，
    history#R4 P8c-b）。读档时丢弃它们无功能损失；下次存档
    _serialize_pickup 也不再写出，旧字段自然清除，无需改数据、不破坏 round-trip。
    """
    from sim.entities import Pickup
    pickups = []
    for pd in pickups_data:
        try:
            pos = tuple(pd.get("position", [0, 0, 0]))
        except (TypeError, ValueError):
            continue
        item_type = pd.get("item_type", "material")
        item_name = pd.get("item_name", "wood")
        amount = pd.get("amount", 1)
        pickup = Pickup(pos, item_type, item_name, amount)
        # v12：恢复实体 ID（写档前 ensure_ids，读档按原值）
        eid = pd.get("entity_id")
        if isinstance(eid, int) and eid > 0:
            pickup.entity_id = eid
        pickup.active = pd.get("active", True)
        pickup.time = pd.get("time", pickup.time)
        pickups.append(pickup)
    return pickups