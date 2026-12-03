"""save/restore/enemy_paths.py - 敌人当前路径的存档往返（R4-01/R4-02）。

`_serialize_enemy` 只写路径引用（主线/变体），但敌人的活体路径还可能是
`enemy_pathing._request_repath` 用 `plan_from` 生成的“从脚下出发”的局部
路径——它不在 `universe.enemy_paths`，也不在 `pathfinder.variants`。读档时
只按引用挂回主线/变体，再套用旧 `path_index`，敌人会朝刷怪点方向倒退
（R4-01）；变体在存档后被丢弃时（R4-02）同样会索引错位。

本模块提供：
- restore_enemy_path：从可选 `path_points` 重建精确 PathData；
- nearest_path_index：把敌人位置投影到最终挂上的路径，得到安全索引；
- variant_path_mismatch：判断“存档在变体上、读档却没挂到同一条变体”。

纯数据层：只依赖 math / common.finite_number，PathData 惰性导入。
"""

from __future__ import annotations

import math

from save.restore.common import finite_number

__all__ = ["restore_enemy_path", "nearest_path_index", "variant_path_mismatch"]


def restore_enemy_path(ed):
    """从存档 `path_points` 重建局部路径；缺失/损坏返回 None。

    字段只在“当前路径不是主线/变体”时由 serialize 写出；旧档没有该字段
    时返回 None，调用方保持原有主线/变体回退语义。
    """
    if not isinstance(ed, dict):
        return None
    raw = ed.get("path_points")
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    points = []
    for pt in raw:
        if (not isinstance(pt, (list, tuple)) or len(pt) != 3
                or not all(finite_number(v) for v in pt)):
            return None
        points.append(tuple(pt))
    length = ed.get("path_length", len(points))
    if not finite_number(length):
        length = len(points)
    avg_slope = ed.get("path_avg_slope", 0.0)
    if not finite_number(avg_slope):
        avg_slope = 0.0
    dig_cells = frozenset()
    raw_dig = ed.get("path_dig_cells")
    if isinstance(raw_dig, (list, tuple)):
        try:
            dig_cells = frozenset(
                (int(c[0]), int(c[1])) for c in raw_dig
                if isinstance(c, (list, tuple)) and len(c) >= 2)
        except (TypeError, ValueError):
            dig_cells = frozenset()
    from sim.world import PathData
    return PathData(points=tuple(points), length=length,
                    avg_slope=avg_slope, dig_cells=dig_cells)


def nearest_path_index(path, position):
    """敌人位置 → 最近折线段的下一路点索引（与 _adopt_path 同规则）。"""
    points = getattr(path, "points", ()) or ()
    n = len(points)
    if n <= 1:
        return 0
    px, pz = position[0], position[2]
    best = 0
    best_d2 = float("inf")
    for i in range(n - 1):
        ax, az = points[i][0], points[i][2]
        bx, bz = points[i + 1][0], points[i + 1][2]
        abx, abz = bx - ax, bz - az
        length2 = abx * abx + abz * abz
        if length2 < 1e-12:
            t = 0.0
        else:
            t = ((px - ax) * abx + (pz - az) * abz) / length2
            t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
        dx = px - (ax + abx * t)
        dz = pz - (az + abz * t)
        d2 = dx * dx + dz * dz
        if d2 < best_d2:
            best_d2 = d2
            best = i
    if not math.isfinite(best_d2):
        return 0
    return min(best + 1, n - 1)


def variant_path_mismatch(ed, path, pathfinder):
    """存档声明“在变体上”，但最终没挂回同一条变体 → True。

    覆盖两种读档情形：变体因版本不符/损坏被丢弃（R4-02），或存档的
    path_variant 下标在恢复后的变体集里已不是同一条路径。此时旧
    path_index 属于另一条几何，必须按位置重新投影。
    """
    if not isinstance(ed, dict) or not ed.get("on_variant", False):
        return False
    if path is None or pathfinder is None:
        return False
    sid = ed.get("home_spawner_id", -1)
    if not isinstance(sid, int) or sid < 0:
        return True
    type_name = ed.get("type_name", "")
    entry = pathfinder.variants.get((sid, type_name))
    if not entry:
        return True
    variants = entry.get("paths") or []
    chosen = next((i for i, cand in enumerate(variants) if cand is path), None)
    if chosen is None:
        return True
    saved = ed.get("path_variant", 0)
    return isinstance(saved, bool) or not isinstance(saved, int) \
        or chosen != saved
