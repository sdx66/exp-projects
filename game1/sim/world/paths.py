"""sim/world/paths.py - 路径/刷怪点纯数据类型（7.3.2 拆自 world.py）。

Spawner/PathData/_make_path_data 原定义于 world.py，universe 与 worldgen
共用；拆为独立模块消除包内环（universe.py ↔ worldgen.py 互引）。
纯数据 + 构造函数，不 import 任何游戏模块。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PathData:
    """敌人路径及预计算元数据。

    points: 世界坐标折线 (x, y, z)，已平滑；dig_cells: 沿线需要挖掘才能
    通过的格（相邻点爬升超过该类型爬坡上限，A* 已折算挖方时间代价）。
    """
    points: tuple
    length: int
    avg_slope: float
    dig_cells: frozenset = frozenset()


@dataclass(frozen=True)
class Spawner:
    """刷怪点（确定性，由 seed 决定位置；运行时状态见 game.SpawnerRuntime）。

    id 与 universe.enemy_paths[id] 对齐，0 = 离大本营最近。
    kind: 刷怪点种类（data/spawners.json），由所在生物群系决定。
    """
    id: int
    x: int          # 世界格坐标
    z: int
    surface_y: int  # 格表面高度
    biome: str      # 格生物群系
    kind: str = "standard"  # 刷怪点种类


def _make_path_data(points: list, dig_cells=frozenset()) -> PathData:
    """预计算路径坡度。"""
    if not points:
        return PathData((), 0, 0.0)
    slope_sum = 0
    for i in range(len(points) - 1):
        slope_sum += abs(points[i + 1][1] - points[i][1])
    return PathData(tuple(points), len(points), slope_sum / max(1, len(points) - 1),
                    frozenset(dig_cells))