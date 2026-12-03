"""save/restore/world.py - 读档世界恢复（7.5.3a 拆包）。

路径/刷怪点坐标重材料化/刷怪点 id 重编码/地形编辑/寻路变体。环境态
（RNG/天气/相机）在 common.py。纯数据层：只依赖 sim.world（PathData 惰性
导入）与 gamedata，不 import game/渲染/ui。
"""

from __future__ import annotations

import math

import gamedata

from save.restore.common import _seg, finite_number

__all__ = [
    "_restore_paths", "_restore_spawner_positions",
    "_spawner_ids_need_reencode", "_reencode_spawner_ids",
    "_restore_terrain_edits", "_restore_variants",
]


def _restore_paths(universe, paths_data):
    """用存档路径覆盖 enemy_paths；坏点整条跳过（同 BUG-115），兼容 v3 dict。

    路径可由寻路按需重生成，不能因一个坏点把整档判为损坏。
    """
    if not paths_data:
        return  # 旧存档无 paths 段，沿用 Universe 重生成路径
    if isinstance(paths_data, dict):
        paths_data = paths_data.values()
    elif not isinstance(paths_data, (list, tuple)):
        # 可选段容器类型错（数字/字符串）：按缺失处理，不影响其余存档。
        return
    from sim.world import PathData
    restored = {}
    for pd in paths_data:
        if not isinstance(pd, dict):
            continue
        try:
            raw_points = list(pd.get("points", []))
        except TypeError:
            continue
        points = []
        for pt in raw_points:
            if (not isinstance(pt, (list, tuple)) or len(pt) != 3
                    or not all(finite_number(v) for v in pt)):
                points = []
                break
            points.append(tuple(pt))
        if not points:
            continue
        sid = pd.get("spawner_id", 0)
        if isinstance(sid, bool) or not isinstance(sid, int):
            continue
        length = pd.get("length", len(points))
        avg_slope = pd.get("avg_slope", 0.0)
        restored[sid] = PathData(
            points=tuple(points),
            length=length if finite_number(length) else len(points),
            avg_slope=avg_slope if finite_number(avg_slope) else 0.0,
        )
    if not restored:
        return
    universe.enemy_paths = restored
    universe.reset_path_cells({
        (math.floor(x), math.floor(z))
        for path in restored.values() for x, y, z in path.points
    })


def _restore_spawner_positions(universe, spawners_data):
    """重新材料化存档记录过的刷怪点（保存时已材料化的，加载时补回）。

    加载时 Universe 只按基地半径重新材料化（_materialize_base_spawners），
    存档里更远的 dormant 刷怪点不会自动出现，但其 id/坐标已随存档保存。
    这里按粗格坐标直接补材料化，保证 game.spawners 的每个 id 都存在于
    universe.spawners（否则 _rebuild_spawner_hash 会 KeyError）。
    落地校验：存档 id 与坐标推导出的粗格 id 必须一致，缺坐标/不匹配即跳过。
    """
    if not isinstance(spawners_data, (list, tuple)):
        return
    grid = gamedata.SPAWNER_GRID
    for sd in spawners_data:
        if not isinstance(sd, dict):
            continue
        sid = sd.get("spawner_id", 0)
        if not isinstance(sid, int) or sid < 0:
            continue
        if sid in universe.spawners:
            continue
        x, z = sd.get("x"), sd.get("z")
        if not isinstance(x, int) or not isinstance(z, int):
            continue
        gx, gz = x // grid, z // grid
        if universe.spawner_id_for(gx, gz) != sid:
            # 存档 id 与坐标推导不符（旧格式/损坏），跳过
            continue
        if sid in universe.spawners:
            continue
        universe.mark_materialized_coarse(gx, gz)
        universe.materialize_spawner_at_coarse(gx, gz)


def _spawner_ids_need_reencode(data: dict) -> bool:
    """检测存档刷怪点 id 是否仍是 BUG-098 修复前的 base-65536 编码。

    新编码 (gx&0xFFFF)<<16|(gz&0xFFFF) 对负格号与旧编码取值不同。
    任一存档刷怪点：用其坐标重算新编码，若与存储 id 不符 → 需要重编码；
    全部相符（已是新档）则返回 False，避免无谓重映射。

    经 _seg 读 waves.spawners（v12）或顶层 spawners（旧版）：迁移后前者为准，
    故本函数在 migrate_save 之后调用也能真正生效（history#F4a-save2-01）。
    """
    grid = gamedata.SPAWNER_GRID
    for sd in _seg(data, "spawners") or ():
        if not isinstance(sd, dict):
            continue
        sid, x, z = sd.get("spawner_id"), sd.get("x"), sd.get("z")
        if not (isinstance(sid, int) and isinstance(x, int) and isinstance(z, int)):
            continue
        if sid != ((x // grid) & 0xFFFF) << 16 | ((z // grid) & 0xFFFF):
            return True
    return False


def _remap_spawner_refs(container, old_to_new):
    """就地重映射容器里的 spawner_id；v3 的 paths 是 dict 时连 key 一起换。"""
    if isinstance(container, dict):
        remapped = {}
        for key, value in container.items():
            if isinstance(key, int):
                new_key = old_to_new.get(key, key)
            elif isinstance(key, str) and key.lstrip("-").isdigit():
                kid = int(key)
                new_key = str(old_to_new.get(kid, kid))
            else:
                new_key = key
            if isinstance(value, dict) and value.get("spawner_id") in old_to_new:
                value["spawner_id"] = old_to_new[value["spawner_id"]]
            remapped[new_key] = value
        container.clear()
        container.update(remapped)
        return
    for item in container:
        if isinstance(item, dict) and item.get("spawner_id") in old_to_new:
            item["spawner_id"] = old_to_new[item["spawner_id"]]


def _reencode_spawner_ids(data: dict):
    """BUG-098 存档兼容：把旧 base-65536 刷怪点 id 重映射为当前定宽编码。

    刷怪点坐标随存档保存且稳定，故以坐标重算新 id，建立 old→new 映射后
    同步更新 spawners / paths / variants / enemies 里的所有 spawner_id 引用，
    保证读档后 id 与当前 _spawner_id_for 一致（否则 _restore_spawner_positions
    会因 id 不符丢弃刷怪点，敌人/路径随之失联）。

    容器位置经 _seg 兼容 v12（waves/world/entities）与旧版顶层布局；paths 为
    dict（v3 形态）时连 key 一并重映射。
    """
    grid = gamedata.SPAWNER_GRID
    old_to_new = {}
    for sd in _seg(data, "spawners") or ():
        if not isinstance(sd, dict):
            continue
        x, z = sd.get("x"), sd.get("z")
        if not isinstance(x, int) or not isinstance(z, int):
            continue
        old = sd.get("spawner_id")
        new = ((x // grid) & 0xFFFF) << 16 | ((z // grid) & 0xFFFF)
        if isinstance(old, int):
            old_to_new[old] = new
        sd["spawner_id"] = new
    if not old_to_new:
        return
    for key in ("paths", "variants"):
        container = _seg(data, key)
        if container is not None:
            _remap_spawner_refs(container, old_to_new)
    for ed in _seg(data, "enemies") or ():
        if not isinstance(ed, dict):
            continue
        for field in ("home_spawner_id", "path_ref"):
            old = ed.get(field)
            if isinstance(old, int) and old in old_to_new:
                ed[field] = old_to_new[old]


def _restore_terrain_edits(universe, world_data):
    """恢复地形编辑覆盖层（挖掘痕迹）。v5+，旧存档无此段则跳过。"""
    if not isinstance(world_data, dict):
        return
    universe.block_edits = {}
    block_edits = world_data.get("block_edits")
    if not isinstance(block_edits, (list, tuple)):
        block_edits = ()
    for item in block_edits:
        try:
            x, y, z, b = int(item[0]), int(item[1]), int(item[2]), int(item[3])
        except (TypeError, ValueError, IndexError):
            continue
        universe.block_edits[(x, y, z)] = b
    # 原地清空（保留 _SurfaceOverrideDict 的缓存失效钩子）
    universe.surface_override.clear()
    surface_override = world_data.get("surface_override")
    if not isinstance(surface_override, (list, tuple)):
        surface_override = ()
    for item in surface_override:
        try:
            x, z, y = int(item[0]), int(item[1]), int(item[2])
        except (TypeError, ValueError, IndexError):
            continue
        universe.surface_override[(x, z)] = y
    # history#R5：玩家挖掘中断进度与部分产量池（旧档无此段 → 空，从头挖）
    universe.dig_progress = {}
    dig_progress = world_data.get("dig_progress")
    if not isinstance(dig_progress, (list, tuple)):
        dig_progress = ()
    for item in dig_progress:
        try:
            x, y, z = int(item[0]), int(item[1]), int(item[2])
            acc = max(0.0, float(item[3]))
            frac = min(1.0, max(0.0, float(item[4])))
        except (TypeError, ValueError, IndexError):
            continue
        universe.dig_progress[(x, y, z)] = {"acc": acc, "frac": frac}
    universe.dig_credit = {}
    dig_credit = world_data.get("dig_credit")
    if not isinstance(dig_credit, dict):
        dig_credit = {}
    for mat, val in dig_credit.items():
        try:
            universe.dig_credit[str(mat)] = max(0.0, float(val))
        except (TypeError, ValueError):
            continue
    wv = world_data.get("world_version", 0)
    universe.world_version = wv if isinstance(wv, int) and not isinstance(wv, bool) else 0
    # 重建区块索引并即时重放已加载区块（挖掘痕迹不缺失）
    universe.rebuild_edit_index()


def _restore_variants(game, variants_data):
    """恢复寻路变体缓存。v5+，缺省时各变体惰性重算。"""
    pf = getattr(game, "pathfinder", None)
    if pf is None or not variants_data:
        return
    from sim.world import PathData
    if isinstance(variants_data, dict):
        # 兼容 v3 形态的 dict 容器（与 _restore_paths 同口径）；JSON 载入后
        # key 变字符串，value 才是变体数据。
        variants_data = variants_data.values()
    elif not isinstance(variants_data, (list, tuple)):
        return  # 可选段容器类型错：按缺失处理，不拒整档
    grouped = {}
    for vd in variants_data:
        if not isinstance(vd, dict):
            # 单个坏元素跳过，保留其余（history#BUG-115 同口径）。
            continue
        try:
            sid = int(vd.get("spawner_id", 0))
            type_name = str(vd.get("type_name", ""))
            idx = int(vd.get("index", 0))
            # 每个点必须恰好 3 元素 (x,y,z)：下面 `for x, _y, z in pd.points`
            # 的解包在 try/except 之外，一个 2 元素的坏点会抛 ValueError 并
            # 让整个存档被拒（history#BUG-115）。这里过滤掉非 3 元素的点，若有脏数据
            # （过滤后数量与原始数量不一致）则整条变体跳过，沿用防御性 continue。
            raw_points = list(vd.get("points", []))
            points = tuple(
                tuple(pt) for pt in raw_points
                if isinstance(pt, (list, tuple)) and len(pt) == 3
                and all(finite_number(v) for v in pt))
        except (TypeError, ValueError):
            continue
        if len(points) != len(raw_points):
            continue
        if not points or not type_name:
            continue
        try:
            raw_dig = vd.get("dig_cells") or ()
            dig_cells = frozenset(
                (int(c[0]), int(c[1])) for c in raw_dig
                if isinstance(c, (list, tuple)) and len(c) >= 2)
            bad_dig = any(not (isinstance(c, (list, tuple)) and len(c) >= 2)
                          for c in raw_dig)
        except (TypeError, ValueError):
            continue
        if bad_dig:
            continue
        version = vd.get("version", -1)
        if not isinstance(version, int):
            try:
                version = int(version)
            except (TypeError, ValueError):
                version = -1
        # 陈旧变体（存档时已被 invalidate 标脏，version=-1）不复活：
        # 否则读档会把旧世界算出的路径当成当前版本，敌人沿它穿过新塔/新挖地形
        # （history#BUG-072）。缺省让它惰性重算。
        if version < 0 or version != game.universe.world_version:
            continue
        # 与 _restore_paths 对齐：length/avg_slope 也必须是有限数值。此前只
        # 校验点，坏值（字符串/NaN）会一路进 PathData，敌人选路时
        # `-path.length / 50.0` 抛未捕获 TypeError 崩主循环
        # （history#R36-restore-type）。
        length = vd.get("length", len(points))
        if not finite_number(length):
            length = len(points)
        avg_slope = vd.get("avg_slope", 0.0)
        if not finite_number(avg_slope):
            avg_slope = 0.0
        pd = PathData(
            points=points,
            length=length,
            avg_slope=avg_slope,
            dig_cells=dig_cells,
        )
        grouped.setdefault((sid, type_name), {})[idx] = pd
    for (sid, type_name), by_idx in grouped.items():
        paths = [by_idx[i] for i in sorted(by_idx)]
        pf.variants[(sid, type_name)] = {
            "version": game.universe.world_version,
            "paths": paths,
        }
    # 路径格并入全局集合（道具避让语义沿用）
    for entry in pf.variants.values():
        for pd in entry["paths"]:
            for x, _y, z in pd.points:
                game.universe.add_path_cell(x, z)
