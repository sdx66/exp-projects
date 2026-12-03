"""save/migrate.py - 存档版本迁移链（v1→v13，纯 dict 变换）。

migrate_save 按 MIGRATIONS 表逐级迁移到 config.SAVE_VERSION。纯 dict
变换，不 import game/渲染/ui/sim 对象（sim-contract §6 迁移规则：
旧迁移一字不改，只追加新迁移函数）。
"""

from __future__ import annotations

import math

import config
import gamedata
from log import get_logger
from save.errors import SaveMigrationError, SaveVersionError

log = get_logger("save.migrate")

# 研究塔类型名集合（research_attr > 0）。save 层不 import sim 对象（sim-contract
# §6：迁移为纯 dict 变换），故从 gamedata.TOWERS_RAW（towers.json 的原始属性表，
# TowerType.research_attr 的同一数据源）直接判定研究塔；电站/电池来自 power.json
# 不在 TOWERS_RAW 且 research_attr 恒为 0，本就非研究塔，集合等价于按
# TOWER_TYPES[t].research_attr > 0 过滤。
_RESEARCH_TOWER_NAMES = {
    name for name, td in gamedata.TOWERS_RAW.items()
    if int(td.get("research_attr", 0) or 0) > 0
}


def migrate_v2_to_v3(data: dict) -> dict:
    """将 v2 存档（list-index 刷怪点 id）标记为 v3（粗格编码 id）。

    v2 的 spawners 是 list，id=0..n（距离序），enemy_paths 是 list（按序对齐）。
    v3 的 spawners 用粗格编码 id，enemy_paths 是 dict by spawner_id。
    迁移：给 paths 加 spawner_id（按 list 序），标记 _v2_to_v3，
    实际 id 重映射在 deserialize_game 中按距离排名完成。
    """
    # 给 paths 加 spawner_id（按 list 序对齐）
    paths = data.get("paths", [])
    for i, pd in enumerate(paths):
        pd.setdefault("spawner_id", i)
    # 标记迁移，供 deserialize_game 做 id 重映射
    data["_v2_to_v3"] = True
    data["version"] = 3
    return data


def _mig_section(data, name):
    """v2→v3 重映射在 v11→v12 之后运行：v12 分段优先，旧顶层回退。"""
    v12 = {"spawners": ("waves", "spawners"),
           "paths": ("world", "paths"),
           "enemies": ("entities", "enemies")}
    cur = data
    if name in v12:
        for key in v12[name]:
            if not isinstance(cur, dict):
                cur = None
                break
            cur = cur.get(key)
        if cur is not None:
            return cur
    return data.get(name)


def _remap_spawner_ids_v2_to_v3(data: dict, universe):
    """v2→v3 id 重映射：按距离排名将 list-order id (0..n) 映射到粗格编码 id。

    本函数在 migrate_save 之后调用（此时数据已是 v12 分段结构），故必须经
    `_mig_section` 读 waves.spawners / world.paths / entities.enemies；旧实现
    只读迁移前的顶层键，对 v1/v2 老档恒为 no-op，刷怪点保留 list 索引 id
    （0..n），与当前粗格编码不符 → 读档后 active 刷怪点没有 universe 实体、
    波次永远不出兵（golden_v1_minimal 复现）。
    """
    # 按距离排序新的材料化刷怪点
    new_spawners = sorted(
        universe.spawners.items(),
        key=lambda kv: (kv[1].x - universe.base_x) ** 2
                       + (kv[1].z - universe.base_z) ** 2)
    new_ids_by_rank = [sid for sid, _ in new_spawners]

    # 构建 old_id → new_id 映射（按距离排名）
    old_to_new = {}
    spawners_data = _mig_section(data, "spawners") or []
    for i, sd in enumerate(spawners_data):
        if not isinstance(sd, dict):
            continue
        old_id = sd.get("spawner_id", i)
        if i < len(new_ids_by_rank):
            old_to_new[old_id] = new_ids_by_rank[i]

    # 重映射 spawners
    for sd in spawners_data:
        if not isinstance(sd, dict):
            continue
        old_id = sd.get("spawner_id", 0)
        sd["spawner_id"] = old_to_new.get(old_id, old_id)

    # 重映射 paths（v2 为 list；兼容 v3 dict 形态）
    paths_data = _mig_section(data, "paths") or []
    if isinstance(paths_data, dict):
        paths_data = paths_data.values()
    for pd in paths_data:
        if not isinstance(pd, dict):
            continue
        old_id = pd.get("spawner_id", 0)
        pd["spawner_id"] = old_to_new.get(old_id, old_id)

    # 重映射 enemies
    for ed in _mig_section(data, "enemies") or []:
        if not isinstance(ed, dict):
            continue
        old_sid = ed.get("home_spawner_id", -1)
        if old_sid in old_to_new:
            ed["home_spawner_id"] = old_to_new[old_sid]
        old_pr = ed.get("path_ref", 0)
        if old_pr in old_to_new:
            ed["path_ref"] = old_to_new[old_pr]


def migrate_v3_to_v4(data: dict) -> dict:
    """将 v3 存档迁移到 v4（科技树 v2 数据，旧科技 ID 别名映射）。

    v3 的 tech.unlocked 是旧科技 ID 列表（如 "flint_knapping"）。
    v4 使用新突破点 ID（如 "stone:B1"），通过 gamedata.TECH_LEGACY_MAP 映射。
    未在映射中的旧 ID 丢弃并打印警告。
    """
    tech = data.get("tech", {})
    if not tech:
        data["version"] = 4
        return data

    legacy_map = gamedata.TECH_LEGACY_MAP

    # 映射 unlocked 列表
    old_unlocked = tech.get("unlocked", [])
    new_unlocked = []
    for old_id in old_unlocked:
        new_id = legacy_map.get(old_id)
        if new_id:
            new_unlocked.append(new_id)
        else:
            log.warning("v3→v4: 未知科技 ID '%s'，已丢弃", old_id)
    tech["unlocked"] = sorted(set(new_unlocked))

    # 映射 researching
    old_researching = tech.get("researching")
    if old_researching:
        new_researching = legacy_map.get(old_researching)
        if new_researching:
            tech["researching"] = new_researching
        else:
            log.warning("v3→v4: 未知研究中科技 '%s'，已清空", old_researching)
            tech["researching"] = None

    data["version"] = 4
    return data


def migrate_v4_to_v5(data: dict) -> dict:
    """将 v4 存档迁移到 v5（寻路系统）。

    v5 新增：地形编辑覆盖层 / 变体路径 / 敌人攻击挖掘状态 / 塔体 HP。
    结构兼容：缺失段全部 .get() 兜底——
      - 地形编辑缺省 = 无挖掘痕迹（v4 世界本来就没有）；
      - 变体路径缺省 = 各 (刷怪点×类型) 首次请求时重新计算；
      - 敌人 path_version 缺省 -1 → 加载即对齐 world_version（P7b），
        使首个目标重估一次后即稳定，不再每帧就近重估；
      - 塔 hp 缺省满血。
    """
    data["version"] = 5
    return data


def migrate_v5_to_v6(data: dict) -> dict:
    """将 v5 存档迁移到 v6（加工塔）。

    v6 新增：processing 存物/在制任务/手动配方字段（旧档缺字段宽松兜底为空）。
    结构兼容：缺失字段由 _restore_towers .get() 兜底，此处仅推进版本号。
    """
    data["version"] = 6
    return data


def migrate_v6_to_v7(data: dict) -> dict:
    """将 v6 存档迁移到 v7（传送带物流）。

    v7 新增：game.belts 列表 + 塔 belt_export 导出白名单（旧档缺省为空）。
    结构兼容：缺失段由 restore_belts / restore_towers .get() 兜底。
    """
    data["belts"] = data.get("belts") or []
    data["version"] = 7
    return data


def migrate_v7_to_v8(data: dict) -> dict:
    """将 v7 存档迁移到 v8（电力系统）。

    v8 新增：game.wires 列表（电线）+ 电力塔（电站/电池）燃料桶/电池储能字段。
    结构兼容：缺失段由 restore_wires / restore_towers .get() 兜底。
    """
    data["wires"] = data.get("wires") or []
    data["version"] = 8
    return data


def migrate_v8_to_v9(data: dict) -> dict:
    """将 v8 存档迁移到 v9（开采塔）。

    v9 新增：塔 mining 段（足迹/竖井前沿与进度）。旧档开采塔不存在，
    此段缺省即可，无需改动（restore_towers .get() 兜底为空）。
    """
    data["version"] = 9
    return data


def migrate_v9_to_v10(data: dict) -> dict:
    """将 v9 存档迁移到 v10（按塔研究）。

    v10 结构性变化：研究状态从全局 tech 段迁到各研究塔的 research 段
    （current/timer/total/queue 队列）。旧档只有一个全局在研槽：
      - 有研究塔 → 写入第一座研究塔的 research.current（保留剩余计时）；
      - 无研究塔 → 丢弃并打印警告（旧语义下该研究本来也靠研究塔承载）。
    旧 tech 段 researching/research_timer/research_total 字段删除。
    """
    tech = data.get("tech") or {}
    old_researching = tech.get("researching")
    if old_researching:
        target = None
        for td in data.get("towers") or []:
            # 研究塔判定走 gamedata（save 层不 import sim，见模块头 _RESEARCH_TOWER_NAMES）
            if td.get("type_name", "") in _RESEARCH_TOWER_NAMES:
                target = td
                break
        if target is not None:
            target["research"] = {
                "current": old_researching,
                "timer": float(tech.get("research_timer", 0.0) or 0.0),
                "total": float(tech.get("research_total", 0.0) or 0.0),
                "queue": [],
            }
            log.info("v9→v10: 全局研究 %r 迁入研究塔", old_researching)
        else:
            log.warning("v9→v10: 无研究塔，丢弃在研科技 %r", old_researching)
    # 删除旧全局研究字段
    for k in ("researching", "research_timer", "research_total"):
        tech.pop(k, None)
    data["version"] = 10
    return data


def migrate_v10_to_v11(data: dict) -> dict:
    """将 v10 存档迁移到 v11（基地手研通道）。

    v11 新增：tech.base_research（station=false 科技，无需研究塔）。
    纯增量字段：旧档缺省为空（restore_base_research .get() 兜底），无破坏。
    """
    data["version"] = 11
    return data


def migrate_v11_to_v12(data: dict) -> dict:
    """将 v11 存档迁移到 v12（分段重组 + 稳定实体 ID，sim-contract §6.1）。

    纯 dict 变换，不读游戏对象、不 import game：
    - game.money/score/inventory → player；game.wave → waves.wave，
      wave_delay → waves.wave_delay；game.game_time + base → sim；
      wave_announcement_timer → ui；
    - tech → research（base_research → research.base）；
    - 6 类实体表 → entities 按序分配 ID（towers→belts→wires→enemies→
      projectiles→pickups；next_id = max+1）；
    - towers[i].research → research.towers[str(id)]（塔段移除 research）；
    - projectiles[i].source_tower 索引 → source_tower_id；
    - enemies[i].attack_target 索引 → attack_target_id；
    - paths/variants/world → world 三子段；camera 原样。
    旧 v1–v11 链式迁移后再走本步；migrate_save 表驱动。
    """
    g = data.get("game") or {}
    base = data.get("base") or {}
    tech = data.get("tech") or {}
    towers = data.get("towers") or []
    belts = data.get("belts") or []
    wires = data.get("wires") or []
    enemies = data.get("enemies") or []
    projectiles = data.get("projectiles") or []
    pickups = data.get("pickups") or []

    # 按 v12 顺序分配 ID（towers→belts→wires→enemies→projectiles→pickups）
    seq = 0
    tower_ids = {}          # v11 列表索引 → v12 entity_id

    def _assign(items, index_map=None):
        nonlocal seq
        out = []
        for i, d in enumerate(items):
            seq += 1
            d["entity_id"] = seq
            if index_map is not None:
                index_map[i] = seq
            out.append(d)
        return out

    towers = _assign(towers, tower_ids)
    belts = _assign(belts)
    wires = _assign(wires)
    enemies = _assign(enemies)
    projectiles = _assign(projectiles)
    pickups = _assign(pickups)

    # 塔研究：towers[i].research → research.towers[str(id)]
    research_towers = {}
    for td in towers:
        eid = td.get("entity_id", 0)
        rd = td.pop("research", None)
        if isinstance(rd, dict) and eid:
            research_towers[str(eid)] = {
                "current": rd.get("current"),
                "timer": float(rd.get("timer", 0.0) or 0.0),
                "total": float(rd.get("total", 0.0) or 0.0),
                "queue": list(rd.get("queue", []) or []),
            }

    # 引用重写（v11 列表索引 → v12 entity_id）
    for pd in projectiles:
        src = pd.get("source_tower")
        pd["source_tower_id"] = (
            tower_ids.get(src, 0) if isinstance(src, int) else 0)
        pd.pop("source_tower", None)
    for ed in enemies:
        at = ed.get("attack_target")
        ed["attack_target_id"] = (
            tower_ids.get(at, 0) if isinstance(at, int) else 0)
        ed.pop("attack_target", None)

    # 分段重组（旧 v11 顶层键移除；seed/created_at/camera 保留）
    paths_old = data.get("paths") or []
    variants_old = data.get("variants") or []
    world_old = data.get("world") or {}
    spawners_old = data.get("spawners") or []
    inventory_old = data.get("inventory") or {}
    for k in ("game", "base", "tech", "towers", "belts", "wires",
              "enemies", "projectiles", "pickups", "spawners",
              "inventory", "paths", "variants", "world"):
        data.pop(k, None)
    data["sim"] = {
        "game_time": float(g.get("game_time", 0.0) or 0.0),
        "base": {
            "health": base.get("health", 100),
            "max_health": base.get("max_health", 100),
        },
    }
    data["player"] = {
        "money": g.get("money", 0),
        "score": g.get("score", 0),
        "inventory": inventory_old,
    }
    data["research"] = {
        "unlocked": sorted(tech.get("unlocked", [])),
        "base": tech.get("base_research"),
        "towers": research_towers,
    }
    data["waves"] = {
        "wave": g.get("wave", 1),
        "wave_delay": float(g.get("wave_delay", 3.0) or 3.0),
        "spawners": spawners_old,
    }
    data["entities"] = {
        "next_id": seq + 1,
        "towers": towers,
        "belts": belts,
        "wires": wires,
        "enemies": enemies,
        "projectiles": projectiles,
        "pickups": pickups,
    }
    data["world"] = {
        "paths": paths_old,
        "variants": variants_old,
        "state": world_old,
    }
    data["ui"] = {
        "wave_announcement_timer": float(
            g.get("wave_announcement_timer", 0.0) or 0.0),
    }
    data["version"] = 12
    return data


def migrate_v1_to_v2(data: dict) -> dict:
    """将 v1 存档（全局波次）迁移到 v2（刷怪点独立波次）。

    v1 的 wave_state 映射到 spawners[0]（最近基地的刷怪点）：
    - between_waves / wave_timer → spawners[0].between_wave / between_timer
    - wave_enemy_count / max_enemies → spawners[0].enemy_count / max_enemies
    - wave_enemy_types → spawners[0].enemy_types
    - wave (全局) → spawners[0].wave_num
    其余刷怪点保持 dormant 初始状态。
    """
    g = data.get("game", {})
    ws = g.get("wave_state")
    if ws is None:
        return data  # 已是 v2 或无 wave_state，无需迁移

    wave = g.get("wave", 1)
    g.pop("wave_state", None)
    g["wave_delay"] = ws.get("wave_delay", 3.0)
    g["wave_announcement_timer"] = ws.get("wave_announcement_timer", 0.0)

    # 构造 spawners[0]（最近基地的刷怪点，活跃态）
    between_wave = ws.get("between_waves", True)
    rt0 = {
        "spawner_id": 0,
        "mode": "active",
        "wave_num": wave,
        "spawn_timer": ws.get("wave_spawn_timer", 0.0),
        "spawn_interval": ws.get("wave_spawn_interval", 0.5),
        "enemy_count": ws.get("wave_enemy_count", 0),
        "max_enemies": ws.get("wave_max_enemies", 0),
        "enemy_types": list(ws.get("wave_enemy_types", [])),
        "between_wave": between_wave,
        "between_timer": ws.get("wave_timer", 0.0),
        "scout_batch_spawned": False,
        "scouts_pending": 0,
        "message_received": False,
    }
    data["spawners"] = [rt0]
    data["version"] = 2
    return data


def migrate_v12_to_v13(data: dict) -> dict:
    """将 v12 存档迁移到 v13（材料连续 kg / 传送带 kg 包裹）。

    旧档所有材料数量都是“参考件数”；v13 起库存/桶/燃料/掉落按 kg，传送带
    货物带 mass。换算统一用旧参考件质量（现 recipes.json 的 mass_kg 数值不变）：
      - player.inventory.materials：件 → kg
      - 塔 storage/processing.materials：件 → kg
      - processing.meta.yield：件 → out_kg（并补 in_kg/out）
      - power_fuel：件 → kg
      - pickups（item_type=material）：件 → kg
      - belts items：旧 [name, head] → 新 [name, mass_kg, head]
      - world.state.dig_credit：旧“不足一件的比例” → kg
    """
    def unit(name):
        return float(gamedata.MATERIAL_MASS_KG.get(name, 1.0))

    def _finite(v):
        """合法数值（bool/字符串/NaN/Inf 均视为坏值）。"""
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        try:
            return math.isfinite(v)
        except (OverflowError, ValueError):
            return False

    def mats_to_kg(materials):
        """件 → kg；逐个值容错，坏值跳过而不是让整档迁移失败。"""
        if not isinstance(materials, dict):
            return {}
        out = {}
        for k, v in materials.items():
            if not _finite(v):
                continue
            try:
                kg = float(v) * unit(str(k))
            except (OverflowError, ValueError):
                continue
            if math.isfinite(kg):
                out[str(k)] = kg
        return out

    # 背包（player/inventory 段类型错时按缺失处理，迁移不该因坏段整档失败）
    player = data.get("player")
    inv = player.get("inventory") if isinstance(player, dict) else None
    if isinstance(inv, dict) and isinstance(inv.get("materials"), dict):
        inv["materials"] = mats_to_kg(inv["materials"])

    ents = data.get("entities")
    if not isinstance(ents, dict):
        ents = {}
    towers = ents.get("towers")
    if not isinstance(towers, (list, tuple)):
        towers = ()
    # 塔仓储/加工/燃料/在制产量
    for td in towers:
        if not isinstance(td, dict):
            continue
        for seg in ("storage", "processing"):
            sd = td.get(seg)
            if isinstance(sd, dict) and isinstance(sd.get("materials"), dict):
                sd["materials"] = mats_to_kg(sd["materials"])
        proc = td.get("processing")
        if isinstance(proc, dict):
            meta = proc.get("meta")
            if not isinstance(meta, dict):
                meta = {}
            for rk, mv in meta.items():
                rec = gamedata.PROCESS_RECIPES.get(rk)
                if not (isinstance(mv, dict) and rec):
                    continue
                if "out_kg" not in mv and _finite(mv.get("yield")):
                    mv["out_kg"] = float(mv["yield"]) * unit(rec["out"])
                mv.setdefault("out", rec["out"])
                mv.setdefault("in_kg", unit(rec["in"]))
                mv.pop("yield", None)
        pf = td.get("power_fuel")
        if isinstance(pf, dict):
            td["power_fuel"] = mats_to_kg(pf)

    # 地面掉落物（材料按 kg；武器仍是件数）
    pickups = ents.get("pickups")
    if not isinstance(pickups, (list, tuple)):
        pickups = ()
    for pd in pickups:
        if isinstance(pd, dict) and pd.get("item_type") == "material":
            name = str(pd.get("item_name", ""))
            raw = pd.get("amount", 0)
            if _finite(raw):
                pd["amount"] = float(raw) * unit(name)
            else:
                pd["amount"] = 0.0

    # 传送带货物：[name, head] → [name, mass, head]
    def convert_items(items):
        out = []
        for it in items or ():
            if not isinstance(it, (list, tuple)):
                continue
            try:
                name = str(it[0])
                if len(it) >= 3:
                    out.append([name, float(it[1]), float(it[2])])
                else:
                    out.append([name, unit(name), float(it[1])])
            except (TypeError, ValueError, IndexError):
                continue
        return out

    belts = ents.get("belts")
    if not isinstance(belts, (list, tuple)):
        belts = ()
    for bd in belts:
        if not isinstance(bd, dict):
            continue
        if isinstance(bd.get("items"), list):
            bd["items"] = convert_items(bd["items"])
        lanes = bd.get("lanes")
        if not isinstance(lanes, (list, tuple)):
            continue
        for lane in lanes:
            if isinstance(lane, dict) and isinstance(lane.get("items"), list):
                lane["items"] = convert_items(lane["items"])

    # 玩家挖掘“不足一件”的累积池：旧值是件数比例 → kg
    world = data.get("world")
    if not isinstance(world, dict):
        world = {}
    state = world.get("state") if isinstance(world.get("state"), dict) else None
    if state and isinstance(state.get("dig_credit"), dict):
        state["dig_credit"] = mats_to_kg(state["dig_credit"])

    data["version"] = 13
    return data


# ─── 迁移表（唯一事实来源：MIGRATIONS 表驱动版本迁移）─────────

MIGRATIONS = {
    1: migrate_v1_to_v2,
    2: migrate_v2_to_v3,
    3: migrate_v3_to_v4,
    4: migrate_v4_to_v5,
    5: migrate_v5_to_v6,
    6: migrate_v6_to_v7,
    7: migrate_v7_to_v8,
    8: migrate_v8_to_v9,
    9: migrate_v9_to_v10,
    10: migrate_v10_to_v11,
    11: migrate_v11_to_v12,
    12: migrate_v12_to_v13,
}


def _coerce_version(data) -> int:
    """存档 version → int（bool 除外）。非 int 尽力 int()，失败按 0。"""
    ver = data.get("version", 0)
    if isinstance(ver, bool) or not isinstance(ver, int):
        try:
            ver = int(ver)
        except (TypeError, ValueError):
            ver = 0
    return ver


def migrate_save(data: dict, allow_future: bool = True) -> dict:
    """按 MIGRATIONS 表把存档迁移到 config.SAVE_VERSION。

    - 整数版本：从当前版本循环逐级迁移；缺步或迁移后版本不前进 →
      SaveMigrationError。
    - 未来版本（ver > SAVE_VERSION）：allow_future=True（默认）记录警告并
      保持数据原样返回（历史 best-effort）；False → SaveVersionError。
    - 非 int 版本（"abc"/1.5 等）：保持历史行为——跳过迁移，直接交给
      反序列化尽力处理（旧实现迁移链各步都要求版本精确等于整数，不会前进）。
    """
    raw = data.get("version", 0)
    ver = _coerce_version(data)
    if not isinstance(raw, bool) and isinstance(raw, int):
        if ver > config.SAVE_VERSION:
            if allow_future:
                log.warning("存档版本 v%s 高于当前 v%d，尽力加载",
                            ver, config.SAVE_VERSION)
                return data
            raise SaveVersionError(
                f"存档版本 v{ver} 高于当前 v{config.SAVE_VERSION}")
        if ver <= 0:
            return data  # 版本缺失/非法整数：跳过迁移，交反序列化
        while ver < config.SAVE_VERSION:
            fn = MIGRATIONS.get(ver)
            if fn is None:
                raise SaveMigrationError(f"缺少迁移步骤: v{ver} → v{ver + 1}")
            data = fn(data)
            new_ver = _coerce_version(data)
            if new_ver <= ver:
                raise SaveMigrationError(
                    f"迁移 v{ver} 后版本未前进 (v{new_ver})")
            ver = new_ver
        return data
    # 非 int 版本（"abc" / 1.5 / [..]）：历史 best-effort
    if ver > config.SAVE_VERSION and not allow_future:
        raise SaveVersionError(
            f"存档版本 v{ver} 高于当前 v{config.SAVE_VERSION}")
    return data