"""render/paths.py - Renderer paths 管线（3.5）。

原样搬入；7.4.2 起显式持有 renderer（self._entity.X 即 renderer.X）。
"""

import math
import random
import array
import time
from collections import OrderedDict
import numpy as np
import raylib as rl
import config
import gamedata
from blocks import get_block, is_solid, BLOCK_ID
from sim.world.biomes import BIOMES
from items import MATERIAL_COLORS, WEAPON_TYPES
import sim.logistics as belts_mod
from sim.logistics import Belt, DXDZ, BRIDGE_LANES
from rl_utils import (begin_camera2d, begin_camera3d, clear_background, color,
                      draw_circle, draw_circle_v, draw_cube, draw_line,
                      draw_rect_v, end_camera2d, end_camera3d)
from log import get_logger
log = get_logger("renderer")


class PathsRender:
    """Renderer paths。"""
    def __init__(self, entity):
        self._entity = entity

    def _build_single_path_mesh(self, pd, color=(180, 160, 120, 255)):
        """把单个路径烘成静态网格。

        路径点已带表面锚定 y（= 地表方块顶面 +1），段内位置/高度线性插值，
        不再逐点重算 fbm 地形（旧实现 _build_path_mesh——已删——每个路径点重算一次地形，
        全量重建时随总路径点线性恶化，是游戏后期单帧 1-2 秒卡死的根因）。
        color: 路径带颜色（按敌人类型淡染）。
        """
        points = pd.points
        if len(points) < 2:
            return None
        positions = array.array('f')
        colors = array.array('B')
        cr, cg, cb, ca = color

        for i in range(len(points) - 1):
            x1, y1, z1 = points[i]
            x2, y2, z2 = points[i + 1]
            dx = x2 - x1
            dz = z2 - z1
            seg_len = math.sqrt(dx * dx + dz * dz)
            # 步数保证相邻采样间距 ≤ 0.9（四边形宽 0.9），且采样含端点 t=1：
            # 原实现 range(steps) 采样 [0,1) 漏掉 t=1，对角长段在段间留下
            # spacing-0.9 的断裂缝（对角路径最明显）。
            steps = max(1, int(math.ceil(seg_len / 0.9)))
            for s in range(steps + 1):
                t = s / steps
                # 路径点已是世界坐标（方块中心），x/z 不再 +0.5；
                # y 线性插值保持连续，再抬 0.05 避免贴地 z-fighting
                x = x1 + dx * t
                z = z1 + dz * t
                y = y1 + (y2 - y1) * t + 0.05
                # 完整四边形（两个三角形覆盖整块）
                for dx_c, dy_c, dz_c in [
                    (-0.45, 0, -0.45), (0.45, 0, 0.45), (0.45, 0, -0.45),
                    (-0.45, 0, -0.45), (-0.45, 0, 0.45), (0.45, 0, 0.45),
                ]:
                    positions.extend((x + dx_c, y + dy_c + 0.1, z + dz_c))
                    colors.extend((cr, cg, cb, ca))

        mesh_arr = rl.ffi.new("struct Mesh[]", 1)
        mesh = mesh_arr[0]
        verts_view = rl.ffi.from_buffer("float[]", positions)
        cols_view = rl.ffi.from_buffer("unsigned char[]", colors)

        mesh.vertexCount = len(positions) // 3
        mesh.triangleCount = len(positions) // 9
        mesh.vertices = verts_view
        mesh.normals = rl.ffi.NULL
        mesh.colors = cols_view
        mesh.texcoords = rl.ffi.NULL
        mesh.texcoords2 = rl.ffi.NULL
        mesh.tangents = rl.ffi.NULL
        mesh.indices = rl.ffi.NULL
        mesh.boneCount = 0
        mesh.boneIndices = rl.ffi.NULL
        mesh.boneWeights = rl.ffi.NULL
        mesh.animVertices = rl.ffi.NULL
        mesh.animNormals = rl.ffi.NULL
        mesh.vaoId = 0
        mesh.vboId = rl.ffi.NULL

        rl.UploadMesh(mesh_arr, False)
        mesh.vertices = rl.ffi.NULL
        mesh.colors = rl.ffi.NULL
        mesh.indices = rl.ffi.NULL
        return mesh_arr, self._entity.terrain3d._mesh_bounds(positions)

    @staticmethod
    def _path_color_for(key, opacity=1.0):
        """路径带颜色：主变体 = 类型色与路径色 50% 混合；备用变体更灰。

        opacity（0..1）来自玩家设置 route_opacity，缩放 alpha 通道；
        改变该值会使已烘焙网格失效（见 _sync_path_meshes 的透明度对比），
        逐路径重新烘焙出新的顶点色。
        """
        _, type_name, idx = key
        base = gamedata.ENEMY_COLORS.get(type_name, (200, 50, 50))
        mix = 0.5 if idx == 0 else 0.22
        tan = (180, 160, 120)
        blend = tuple(int(t * (1 - mix) + b * mix) for t, b in zip(tan, base))
        return (*blend, int(round(255 * max(0.0, min(1.0, opacity)))))

    def _desired_paths(self, universe, entities):
        """当前应渲染的路径集 {(sid, type_name, idx): PathData}。"""
        game = entities.get("game") if entities else None
        pf = getattr(game, "pathfinder", None)
        if pf is not None:
            return pf.render_paths()
        # 兜底：legacy 单路径
        return {("legacy", sid, 0): pd
                for sid, pd in universe.enemy_paths.items()}

    def _route_opacity(self, entities):
        """当前路线透明度（0..1），来自玩家设置；无 game 时取 1。"""
        game = entities.get("game") if entities else None
        val = getattr(game, "settings", {}).get("route_opacity", 1.0)
        try:
            return max(0.0, min(1.0, float(val)))
        except (TypeError, ValueError):
            return 1.0

    def _routes_visible(self, entities):
        """主视图进攻路线是否显示（玩家设置 show_attack_routes）。"""
        game = entities.get("game") if entities else None
        return bool(getattr(game, "settings", {}).get("show_attack_routes", True))

    def _sync_path_meshes(self, universe, entities=None):
        """增量同步路径网格：只烘焙新增/失效路径，逐路径缓存。

        失效判定用 PathData 对象同一性（重路由会产生新 PathData 对象）。
        路线透明度变化时整体失效重烘焙（alpha 烘在顶点色里）。
        """
        if not self._routes_visible(entities):
            # 关闭时不卸载网格（避免反复开关抖动重建），仅不绘制；
            # 但要记录当前透明度，重新打开时若已变化会触发重烘焙。
            self._entity._path_opacity_last = self._route_opacity(entities)
            return
        opacity = self._route_opacity(entities)
        force = (opacity != getattr(self._entity, "_path_opacity_last", opacity))
        self._entity._path_opacity_last = opacity
        desired = self._desired_paths(universe, entities)
        meshes = self._entity._path_meshes
        if force:
            for key in list(meshes):
                entry = meshes.pop(key)
                if entry[0] is not None:
                    rl.UnloadMesh(entry[0][0])
        for key in list(meshes):
            if key not in desired or desired[key] is not meshes[key][2]:
                entry = meshes.pop(key)
                if entry[0] is not None:
                    rl.UnloadMesh(entry[0][0])
        baked = 0
        for key, pd in desired.items():
            entry = meshes.get(key)
            if entry is not None and entry[2] is pd:
                continue
            m = self._build_single_path_mesh(pd, self._path_color_for(key, opacity))
            if m is not None:
                meshes[key] = (m[0], m[1], pd)
            else:
                # 退化路径（<2 点）无法烘焙：缓存哨兵 (None,None,pd)，
                # 避免每帧重试并占用烘焙预算（原实现每次 bake 失败仍
                # baked += 1，少量退化路径可吃满每帧 24 的预算）。
                meshes[key] = (None, None, pd)
            baked += 1
            if baked >= 24:
                break

    def _render_path_3d(self, universe, entities=None):
        """逐路径网格绘制（增量缓存，路径数变化不卡帧）。

        受玩家设置 show_attack_routes 控制；关闭时不绘制主视图路线带
        （与小地图路线叠加相互独立）。
        """
        if not self._routes_visible(entities):
            return
        self._sync_path_meshes(universe, entities)
        material = self._entity.terrain3d._get_shared_material()
        for entry in self._entity._path_meshes.values():
            if entry[0] is not None:
                rl.DrawMesh(entry[0][0], material, self._entity._IDENTITY_MATRIX)

    def _unload_path_meshes(self):
        """卸载全部路径网格。"""
        for entry in list(self._entity._path_meshes.values()):
            if entry[0] is not None:
                rl.UnloadMesh(entry[0][0])
        self._entity._path_meshes.clear()

    def _render_path_2d(self, universe, entities=None):
        """2D 路径带绘制。受 show_attack_routes 控制，透明度取 route_opacity。"""
        if not self._routes_visible(entities):
            return
        opacity = self._route_opacity(entities)
        desired = self._desired_paths(universe, entities)
        cache_key = (frozenset(k for k in desired), opacity, universe.world_version)
        if cache_key != self._entity._2d_path_key:
            cached = []
            for key, pd in desired.items():
                # 与 3D _path_color_for 一致（tan 基色 + 类型色混合），
                # alpha = 半透明基准 × 玩家路线透明度设置。
                rgb = self._path_color_for(key)[:3]
                a = int(round(102 * opacity))
                c = (rgb[0], rgb[1], rgb[2], a)
                pts = pd.points
                for i in range(len(pts)):
                    x1, _y1, z1 = pts[i]
                    # 0.4 宽格子，x/z 已是世界坐标（方块中心），故 -0.2 对齐
                    cached.append(((x1 - 0.2, z1 - 0.2), c))
                    # 平滑折线把长直段拉成两端点（pathfinding.smooth_cells），
                    # 逐点画会只剩稀疏点阵；与 3D 侧一致按 <=0.4 间距插值，
                    # 让相邻矩形连成连续路径带（history#BUG-103）。
                    if i + 1 >= len(pts):
                        continue
                    x2, _y2, z2 = pts[i + 1]
                    dist = math.hypot(x2 - x1, z2 - z1)
                    steps = max(1, int(math.ceil(dist / 0.4)))
                    for s in range(1, steps + 1):
                        t = s / steps
                        sx = x1 + (x2 - x1) * t
                        sz = z1 + (z2 - z1) * t
                        cached.append(((sx - 0.2, sz - 0.2), c))
            self._entity._2d_path_cache = cached
            self._entity._2d_path_key = cache_key

        for pos, color in self._entity._2d_path_cache:
            draw_rect_v(pos, (0.4, 0.4), color)
