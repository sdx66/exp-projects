"""render/props.py - Renderer props 管线（3.5）。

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


class PropsRender:
    """Renderer props。"""

    # 立方体 8 角点顺序：bit0=x1, bit1=y1, bit2=z1
    # （7.6.7 自 renderer.py 迁入：_prop_geometry 需经 cls 取用）
    _CUBE_FACE_CORNERS = np.array([
        [2, 6, 7, 3],   # TOP    +y
        [0, 1, 5, 4],   # BOTTOM -y
        [1, 3, 7, 5],   # RIGHT  +x
        [4, 6, 2, 0],   # LEFT   -x
        [5, 7, 6, 4],   # FRONT  +z
        [0, 2, 3, 1],   # BACK   -z
    ], dtype=np.intp)

    def __init__(self, entity):
        self._entity = entity

    def _render_props_3d(self, universe, camera):
        """绘制道具（区块级烘焙网格，取代逐道具即时 DrawCube）。

        静态相机（_visible_cache_key 相同）且道具/地形/网格集合未变时，
        复用上次扫描得到的绘制列表；其余情况逐区块扫描（命中缓存则只
        记录网格，缺失/失效则重建）。两条路径的绘制顺序与网格指针完全
        一致，纯粹是绘制侧记忆化。
        """
        material = self._get_prop_material()
        # history#BUG-140：道具材质漫反射色每帧乘昼夜色调（道具用默认 shader
        # 无 dayTint uniform；白天 (1,1,1) 写入 255 与旧观感逐位一致，夜晚与
        # 地形/实体同口径变暗，避免"天黑了树还亮着"。默认 shader 中
        # maps[0].color 与顶点色相乘，改动仅作用于道具网格）。
        tint = self._entity._day_tint
        material.maps[0].color.r = min(255, int(tint[0] * 255.0))
        material.maps[0].color.g = min(255, int(tint[1] * 255.0))
        material.maps[0].color.b = min(255, int(tint[2] * 255.0))
        vis_key = self._entity._visible_cache_key
        if vis_key is None:
            draw = self._scan_props_3d(universe, camera, material)
        else:
            key = (vis_key, self._entity._terrain_draw_rev,
                   self._entity._prop_draw_rev,
                   getattr(universe, "props_render_revision", 0),
                   len(universe.chunks), len(self._entity._chunk_meshes))
            if self._entity._prop_draw_key == key:
                draw = self._entity._prop_draw_list
            else:
                draw = self._scan_props_3d(universe, camera, material)
                # 扫描中若重建了网格，_prop_draw_rev 已递增，本键自然过期：
                # 新建网格下一帧才绘制（与旧实现"构建当帧不画"一致）。
                self._entity._prop_draw_key = key
                self._entity._prop_draw_list = draw
        ident = self._entity._IDENTITY_MATRIX
        for mesh_arr in draw:
            rl.DrawMesh(mesh_arr[0], material, ident)

    def _scan_props_3d(self, universe, camera, material):
        """逐区块校验道具网格缓存，返回本帧可绘制网格列表（按可见区块序）。"""
        chunks = self._entity._last_visible or self._entity.terrain3d._visible_chunks_3d(universe, camera)
        draw = []
        live = set()
        for cx, cz in chunks:
            chunk = universe.chunks.get((cx, cz))
            if not chunk:
                continue
            key = (cx, cz)
            if key not in self._entity._chunk_meshes:
                continue
            live.add(key)
            props = chunk.props
            n = len(props)
            entry = self._entity._prop_meshes.get(key)
            rev = getattr(chunk, "props_revision", None)
            # props_revision 折进有效键：柱顶挖掘会原地改 prop.y 且只递增
            # props_revision（列表身份/长度均不变），不校验会一直画旧高度（R11-inv-3），
            # 与 2D 路径的 sig 保持一致。缺 rev 的旧条目/无该属性的区块视为有效。
            if (entry is not None and entry["props"] is props and entry["n"] == n
                    and entry.get("rev", rev) == rev):
                if entry.get("mesh") is not None:
                    draw.append(entry["mesh"])
                self._entity._prop_meshes.move_to_end(key)
                continue
            self._build_prop_mesh(key, props, material)
            built = self._entity._prop_meshes.get(key)
            if built is not None:
                built["rev"] = rev

        limit = max(config.MAX_PROP_MESHES,
                    len(chunks) * config.CACHE_VISIBLE_FACTOR)
        if len(self._entity._prop_meshes) > limit:
            for key in list(self._entity._prop_meshes):
                if len(self._entity._prop_meshes) <= limit:
                    break
                if key not in live:
                    self._unload_prop_mesh(key)
        return draw

    @staticmethod
    def _to_color4(c):
        """道具颜色统一为 4 元组（与 rl_utils.color 对 3 元组的约定一致：alpha=255）"""
        if len(c) == 3:
            return (*c, 255)
        return c

    @staticmethod
    def _emit_cube(positions, colors, x, y, z, w, h, d, c):
        """输出居中方块的 6 个面顶点；面片顺序/缠绕保证外法线朝外
        （与块网格面片规则一致）。"""
        x0, x1 = x - w * 0.5, x + w * 0.5
        y0, y1 = y - h * 0.5, y + h * 0.5
        z0, z1 = z - d * 0.5, z + d * 0.5
        faces = (
            ((x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0)),   # TOP    +y
            ((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)),   # BOTTOM -y
            ((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)),   # RIGHT  +x
            ((x0, y0, z1), (x0, y1, z1), (x0, y1, z0), (x0, y0, z0)),   # LEFT   -x
            ((x1, y0, z1), (x1, y1, z1), (x0, y1, z1), (x0, y0, z1)),   # FRONT  +z
            ((x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0)),   # BACK   -z
        )
        for v0, v1, v2, v3 in faces:
            positions.extend((*v0, *v1, *v2, *v0, *v2, *v3))
        colors.extend(c * 36)

    def _emit_prop_3d(self, prop, positions, colors):
        """把单个道具的几何写入顶点缓冲（几何/颜色与旧的逐道具绘制实现一致）"""
        shape = prop.prop_type.shape
        x, y, z = prop.x + 0.5, prop.y, prop.z + 0.5
        s = prop.size

        if shape == "tree":
            self._emit_cube(positions, colors, x, y + 0.5, z,
                            0.3 * s, 1.0 * s, 0.3 * s, (100, 75, 40, 255))
            canopy_h = 1.0 + s * 0.5
            self._emit_cube(positions, colors, x, y + 1.5 * s, z,
                            1.0 * s, canopy_h, 1.0 * s, (60, 140, 50, 255))
            self._emit_cube(positions, colors, x, y + 2.2 * s, z,
                            0.6 * s, 0.5 * s, 0.6 * s, (80, 160, 60, 255))
        elif shape == "dead_tree":
            self._emit_cube(positions, colors, x, y + 0.5 * s, z,
                            0.2 * s, 1.2 * s, 0.2 * s, (80, 70, 55, 255))
            self._emit_cube(positions, colors, x - 0.2, y + 1.0 * s, z,
                            0.15 * s, 0.3 * s, 0.15 * s, (80, 70, 55, 255))
        elif shape == "cactus":
            self._emit_cube(positions, colors, x, y + 0.5 * s, z,
                            0.35 * s, 1.0 * s, 0.35 * s, (60, 130, 60, 255))
            self._emit_cube(positions, colors, x + 0.2 * s, y + 0.7 * s, z,
                            0.2 * s, 0.4 * s, 0.2 * s, (60, 130, 60, 255))
            self._emit_cube(positions, colors, x - 0.2 * s, y + 0.9 * s, z,
                            0.2 * s, 0.3 * s, 0.2 * s, (60, 130, 60, 255))
        elif shape == "rock":
            self._emit_cube(positions, colors, x, y + 0.25 * s, z,
                            s, 0.5 * s, s, (145, 145, 145, 255))
            self._emit_cube(positions, colors, x + 0.15 * s, y + 0.5 * s, z - 0.1 * s,
                            0.6 * s, 0.35 * s, 0.6 * s, (120, 120, 120, 255))
        elif shape == "ore_vein":
            self._emit_cube(positions, colors, x, y + 0.3 * s, z,
                            s, 0.6 * s, s, (160, 140, 120, 255))
            self._emit_cube(positions, colors, x, y + 0.5 * s, z,
                            0.4 * s, 0.3 * s, 0.4 * s, (200, 180, 140, 255))
        elif shape == "sand_mound":
            self._emit_cube(positions, colors, x, y + 0.15 * s, z,
                            s, 0.3 * s, s, (219, 207, 163, 255))
        elif shape == "bush":
            self._emit_cube(positions, colors, x, y + 0.25 * s, z,
                            0.6 * s, 0.5 * s, 0.6 * s, (50, 120, 40, 255))
            self._emit_cube(positions, colors, x + 0.15 * s, y + 0.45 * s, z,
                            0.3 * s, 0.25 * s, 0.3 * s, (70, 140, 50, 255))
        elif shape == "grass_tuft":
            self._emit_cube(positions, colors, x, y + 0.1 * s, z,
                            0.15 * s, 0.2 * s, 0.15 * s, (76, 175, 80, 255))
            self._emit_cube(positions, colors, x + 0.1 * s, y + 0.08 * s, z + 0.08 * s,
                            0.1 * s, 0.15 * s, 0.1 * s, (100, 190, 90, 255))
        elif shape == "flower":
            c = self._to_color4(prop.prop_type.color)
            self._emit_cube(positions, colors, x, y + 0.05 * s, z,
                            0.08 * s, 0.1 * s, 0.08 * s, c)
            self._emit_cube(positions, colors, x - 0.08 * s, y + 0.02 * s, z,
                            0.04 * s, 0.06 * s, 0.04 * s, (76, 175, 80, 255))
        elif shape == "snow_patch":
            self._emit_cube(positions, colors, x, y + 0.02 * s, z,
                            s, 0.04 * s, s, (240, 245, 255, 255))

    def _get_prop_material(self):
        """道具共享材质：顶点色着色、默认着色器（无雾），保持与即时模式一致的观感"""
        if self._entity._prop_material is None:
            img = rl.GenImageColor(1, 1, color(255, 255, 255))
            tex = rl.LoadTextureFromImage(img)
            material = rl.LoadMaterialDefault()
            material.maps[0].texture = tex
            material.maps[0].color.r = 255
            material.maps[0].color.g = 255
            material.maps[0].color.b = 255
            material.maps[0].color.a = 255
            material.maps[0].value = 1.0
            self._entity._prop_material = material
            self._entity._prop_image = img
            self._entity._prop_texture = tex
        return self._entity._prop_material

    def _prop_cubes(self, prop, out):
        """把单个道具拆成若干立方体参数 (x, y, z, w, h, d, rgba)。

        与 _emit_prop_3d 的几何表达式逐项一致，供向量化烘焙使用。
        """
        shape = prop.prop_type.shape
        x, y, z = prop.x + 0.5, prop.y, prop.z + 0.5
        s = prop.size

        if shape == "tree":
            out.append((x, y + 0.5, z,
                        0.3 * s, 1.0 * s, 0.3 * s, (100, 75, 40, 255)))
            canopy_h = 1.0 + s * 0.5
            out.append((x, y + 1.5 * s, z,
                        1.0 * s, canopy_h, 1.0 * s, (60, 140, 50, 255)))
            out.append((x, y + 2.2 * s, z,
                        0.6 * s, 0.5 * s, 0.6 * s, (80, 160, 60, 255)))
        elif shape == "dead_tree":
            out.append((x, y + 0.5 * s, z,
                        0.2 * s, 1.2 * s, 0.2 * s, (80, 70, 55, 255)))
            out.append((x - 0.2, y + 1.0 * s, z,
                        0.15 * s, 0.3 * s, 0.15 * s, (80, 70, 55, 255)))
        elif shape == "cactus":
            out.append((x, y + 0.5 * s, z,
                        0.35 * s, 1.0 * s, 0.35 * s, (60, 130, 60, 255)))
            out.append((x + 0.2 * s, y + 0.7 * s, z,
                        0.2 * s, 0.4 * s, 0.2 * s, (60, 130, 60, 255)))
            out.append((x - 0.2 * s, y + 0.9 * s, z,
                        0.2 * s, 0.3 * s, 0.2 * s, (60, 130, 60, 255)))
        elif shape == "rock":
            out.append((x, y + 0.25 * s, z,
                        s, 0.5 * s, s, (145, 145, 145, 255)))
            out.append((x + 0.15 * s, y + 0.5 * s, z - 0.1 * s,
                        0.6 * s, 0.35 * s, 0.6 * s, (120, 120, 120, 255)))
        elif shape == "ore_vein":
            out.append((x, y + 0.3 * s, z,
                        s, 0.6 * s, s, (160, 140, 120, 255)))
            out.append((x, y + 0.5 * s, z,
                        0.4 * s, 0.3 * s, 0.4 * s, (200, 180, 140, 255)))
        elif shape == "sand_mound":
            out.append((x, y + 0.15 * s, z,
                        s, 0.3 * s, s, (219, 207, 163, 255)))
        elif shape == "bush":
            out.append((x, y + 0.25 * s, z,
                        0.6 * s, 0.5 * s, 0.6 * s, (50, 120, 40, 255)))
            out.append((x + 0.15 * s, y + 0.45 * s, z,
                        0.3 * s, 0.25 * s, 0.3 * s, (70, 140, 50, 255)))
        elif shape == "grass_tuft":
            out.append((x, y + 0.1 * s, z,
                        0.15 * s, 0.2 * s, 0.15 * s, (76, 175, 80, 255)))
            out.append((x + 0.1 * s, y + 0.08 * s, z + 0.08 * s,
                        0.1 * s, 0.15 * s, 0.1 * s, (100, 190, 90, 255)))
        elif shape == "flower":
            c = self._to_color4(prop.prop_type.color)
            out.append((x, y + 0.05 * s, z,
                        0.08 * s, 0.1 * s, 0.08 * s, c))
            out.append((x - 0.08 * s, y + 0.02 * s, z,
                        0.04 * s, 0.06 * s, 0.04 * s, (76, 175, 80, 255)))
        elif shape == "snow_patch":
            out.append((x, y + 0.02 * s, z,
                        s, 0.04 * s, s, (240, 245, 255, 255)))

    @classmethod
    def _prop_geometry(cls, cubes):
        """向量化生成道具顶点/颜色缓冲（与逐顶点 _emit_cube 字节一致）。

        空输入返回空缓冲（R2-F4：原实现对 [] 抛 IndexError——生产路径
        _build_prop_mesh 有空哨兵守卫兜住，但函数本体应保持全函数语义）。
        """
        if not cubes:
            return (np.array([], dtype=np.float32),
                    np.array([], dtype=np.uint8))
        geom = np.array([c[:6] for c in cubes], dtype=np.float64)
        cols = np.array([c[6] for c in cubes], dtype=np.uint8)
        x0 = geom[:, 0] - geom[:, 3] * 0.5
        x1 = geom[:, 0] + geom[:, 3] * 0.5
        y0 = geom[:, 1] - geom[:, 4] * 0.5
        y1 = geom[:, 1] + geom[:, 4] * 0.5
        z0 = geom[:, 2] - geom[:, 5] * 0.5
        z1 = geom[:, 2] + geom[:, 5] * 0.5
        corners = np.stack([
            x0, y0, z0, x1, y0, z0, x0, y1, z0, x1, y1, z0,
            x0, y0, z1, x1, y0, z1, x0, y1, z1, x1, y1, z1,
        ], axis=1).reshape(-1, 8, 3)
        quads = corners[:, cls._CUBE_FACE_CORNERS, :]
        tris = quads[:, :, [0, 1, 2, 0, 2, 3], :]
        positions = tris.reshape(-1).astype(np.float32)
        colors = np.repeat(cols, 36, axis=0).reshape(-1)
        return positions, colors

    def _build_prop_mesh(self, key, props, material):
        """把整个区块的道具烘成单个网格（仅在道具数量变化时重建）"""
        old = self._entity._prop_meshes.pop(key, None)
        if old is not None and old.get("mesh") is not None:
            # 空哨兵条目 mesh=None（道具全采空），不能下标访问（history#BUG-004）
            rl.UnloadMesh(old["mesh"][0])

        cubes = []
        for prop in props:
            if prop.harvested:
                continue
            self._prop_cubes(prop, cubes)

        if not cubes:
            # 区块道具已全部采空：写空缓存条目（mesh=None），
            # 避免每帧重复 pop/unload/重建尝试。
            self._entity._prop_meshes[key] = {"mesh": None, "props": props,
                                      "n": len(props), "bounds": None}
            self._entity._prop_draw_rev += 1
            return

        positions, colors = self._prop_geometry(cubes)
        mesh_arr = rl.ffi.new("struct Mesh[]", 1)
        mesh = mesh_arr[0]
        verts_view = rl.ffi.from_buffer("float[]", positions)
        cols_view = rl.ffi.from_buffer("unsigned char[]", colors)

        mesh.vertexCount = positions.size // 3
        mesh.triangleCount = positions.size // 9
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

        self._entity._prop_meshes[key] = {"mesh": mesh_arr, "props": props,
                                  "n": len(props),
                                  "bounds": self._entity.terrain3d._mesh_bounds(positions)}
        self._entity._prop_draw_rev += 1

    def _unload_prop_mesh(self, key):
        entry = self._entity._prop_meshes.pop(key, None)
        if entry and entry.get("mesh") is not None:
            rl.UnloadMesh(entry["mesh"][0])
        if entry is not None:
            self._entity._prop_draw_rev += 1

    def _render_props_2d(self, universe, camera=None):
        """绘制可见区块道具（按区块缓存绘制数据，移动时直接重画）"""
        if not camera:
            # 无相机（测试/离屏）：逐道具即时绘制
            for prop in universe.props_by_cell.values():
                if not prop.harvested:
                    self._draw_prop_2d(prop)
            return
        if camera.zoom_2d == 1.0:
            # 快速路径：zoom=1 时圆心恒在格心，屏幕偏移整帧只算一次
            self._render_props_2d_fast(universe, camera)
        else:
            self._render_props_2d_general(universe, camera)

    def _render_props_2d_fast(self, universe, camera):
        """快速路径（zoom=1）：圆心恒在格心 (x+0.5, z+0.5)，到最近像素中心的
        偏移只取决于相机小数部分，可整帧只算一次。"""
        chunks = universe.get_visible_chunks(camera.pos_2d[0], camera.pos_2d[2])
        draw_circle = rl.DrawCircleV
        draw_rect = rl.DrawRectangleV
        cache = self._entity._2d_prop_cache
        cam_x = camera.pos_2d[0]
        cam_z = camera.pos_2d[2]
        half_w = rl.GetScreenWidth() * 0.5
        half_h = rl.GetScreenHeight() * 0.5
        screen_w = half_w * 2.0
        screen_h = half_h * 2.0
        cs = config.CHUNK_SIZE
        # 道具几何最大偏离格心 0.6 世界单位（max_size=2.0：圆 0.3*2 / cactus
        # 0.6*2），2.0 边距保守覆盖；整块在屏幕外时跳过其全部图元（像素不变）。
        zoom = camera.zoom_2d
        margin = 2.0 * zoom
        floor = math.floor
        eps = 1e-3
        bfx = half_w - cam_x
        bfy = half_h - cam_z
        gdx = bfx - floor(bfx + 0.5)
        gdy = bfy - floor(bfy + 0.5)
        gdist2 = gdx * gdx + gdy * gdy
        aligned = (gdx == 0.0 and gdy == 0.0)
        for cx, cz in chunks:
            chunk = universe.chunks.get((cx, cz))
            if not chunk or not chunk.props:
                continue
            if self._cull_2d_prop_chunk(cx, cz, cs, cam_x, cam_z, camera.zoom_2d,
                                        half_w, half_h, screen_w, screen_h,
                                        margin):
                continue
            prims = self._get_2d_prop_prims(cache, chunk)
            for kind, p1, p2, c in prims:
                if kind == 0:
                    r = p2
                    if gdist2 > (r + eps) * (r + eps):
                        continue
                    if aligned and r < 0.5 - eps:
                        # 圆心恰在像素中心且半径 < 半个像素：扇形只覆盖该像素，
                        # 用 1x1 方片等价替换（像素完全一致）。
                        draw_rect((p1[0] - 0.5, p1[1] - 0.5), (1.0, 1.0), c)
                    else:
                        draw_circle(p1, p2, c)
                else:
                    self._draw_2d_prop_rect(draw_rect, p1, p2, c, cam_x, cam_z,
                                            camera.zoom_2d, half_w, half_h, eps)

    def _render_props_2d_general(self, universe, camera):
        """慢速路径（zoom≠1）：逐图元做亚像素剔除（必然不改像素的跳过）。"""
        chunks = universe.get_visible_chunks(camera.pos_2d[0], camera.pos_2d[2])
        draw_circle = rl.DrawCircleV
        draw_rect = rl.DrawRectangleV
        cache = self._entity._2d_prop_cache
        zoom = camera.zoom_2d
        cam_x = camera.pos_2d[0]
        cam_z = camera.pos_2d[2]
        half_w = rl.GetScreenWidth() * 0.5
        half_h = rl.GetScreenHeight() * 0.5
        screen_w = half_w * 2.0
        screen_h = half_h * 2.0
        cs = config.CHUNK_SIZE
        # 道具几何最大偏离格心 0.6 世界单位，2.0 边距保守覆盖；zoom 缩放后
        # 边距按比例 → 始终 ≥ 实际像素 extent。整块屏外时跳过其全部图元。
        margin = 2.0 * zoom
        eps = 1e-3
        for cx, cz in chunks:
            chunk = universe.chunks.get((cx, cz))
            if not chunk or not chunk.props:
                continue
            if self._cull_2d_prop_chunk(cx, cz, cs, cam_x, cam_z, zoom,
                                        half_w, half_h, screen_w, screen_h,
                                        margin):
                continue
            prims = self._get_2d_prop_prims(cache, chunk)
            for kind, p1, p2, c in prims:
                if kind == 0:
                    # 亚像素圆：raylib 用 36 边内接扇形光栅化，只有像素中心落
                    # 在圆内才可能着色。若最近像素中心距离 > 半径，跳过必然
                    # 不改变任何像素（保守判定，半径用外接圆）。
                    sx = (p1[0] - cam_x) * zoom + half_w
                    sy = (p1[1] - cam_z) * zoom + half_h
                    r = p2 * zoom
                    fx = sx - 0.5
                    fy = sy - 0.5
                    dx = fx - math.floor(fx + 0.5)
                    dy = fy - math.floor(fy + 0.5)
                    if dx * dx + dy * dy > (r + eps) * (r + eps):
                        continue
                    if dx == 0.0 and dy == 0.0 and r < 0.5 - eps:
                        draw_rect((p1[0] - 0.5 / zoom, p1[1] - 0.5 / zoom),
                                  (1.0 / zoom, 1.0 / zoom), c)
                    else:
                        draw_circle(p1, p2, c)
                else:
                    self._draw_2d_prop_rect(draw_rect, p1, p2, c, cam_x, cam_z,
                                            zoom, half_w, half_h, eps)

    @staticmethod
    def _draw_2d_prop_rect(draw_rect, p1, p2, c, cam_x, cam_z, zoom,
                           half_w, half_h, eps):
        """绘制一个矩形图元（屏外整片跳过；像素与 raylib 本就裁剪的等价）。"""
        sx = (p1[0] - cam_x) * zoom + half_w
        sy = (p1[1] - cam_z) * zoom + half_h
        ex = sx + p2[0] * zoom
        ey = sy + p2[1] * zoom
        i0 = math.ceil(sx - 0.5 - eps)
        i1 = math.floor(ex - 0.5 + eps)
        j0 = math.ceil(sy - 0.5 - eps)
        j1 = math.floor(ey - 0.5 + eps)
        if i0 > i1 or j0 > j1:
            return
        draw_rect(p1, p2, c)

    def _get_2d_prop_prims(self, cache, chunk):
        """取区块的 2D 道具图元缓存（未命中/失效时重建并做 LRU 淘汰）。"""
        cx = chunk.gx
        cz = chunk.gz
        key = (cx, cz)
        props = chunk.props
        # 7.6.1：稳定键替代 id()——区块卸载重建后 render_uid 必变（id 可被复用），
        # 采集移除道具使 props_revision 递增（len 也可能不变）。杜绝命中旧缓存
        # 画出已不存在的 prop；三字段均不进 sim 语义/存档。
        sig = (chunk.render_uid, chunk.props_revision, len(props))
        entry = cache.get(key)
        if entry is not None and entry[0] == sig:
            prims = entry[1]
            cache.move_to_end(key)
            return prims
        prims = self._build_2d_prop_prims(props)
        cache[key] = (sig, prims)
        cache.move_to_end(key)
        if len(cache) > self._entity._2d_prop_cache_max:
            cache.popitem(last=False)
        return prims

    @staticmethod
    def _cull_2d_prop_chunk(cx, cz, cs, cam_x, cam_z, zoom, half_w, half_h,
                            screen_w, screen_h, margin):
        """区块级屏外剔除（边距已含最大道具 extent）：True=整块屏外可跳过。"""
        wx0 = cx * cs
        wz0 = cz * cs
        return ((wx0 + cs - cam_x) * zoom + half_w + margin < 0.0
                or (wx0 - cam_x) * zoom + half_w - margin > screen_w
                or (wz0 + cs - cam_z) * zoom + half_h + margin < 0.0
                or (wz0 - cam_z) * zoom + half_h - margin > screen_h)

    def _build_2d_prop_prims(self, props):
        """把区块道具展开为绘制图元（形状/颜色与 _draw_prop_2d 完全一致）"""
        prims = []
        for prop in props:
            if prop.harvested:
                continue
            x, z = prop.x + 0.5, prop.z + 0.5
            s = prop.size
            shape = prop.prop_type.shape
            c = prop.prop_type.color
            # raylib 的 Color 需要 4 通道：3 元组会被 cffi 置 alpha=0。
            if len(c) == 3:
                c = (*c, 255)
            if shape in ("tree", "dead_tree"):
                prims.append((0, (x, z), 0.25 * s, c))
            elif shape == "cactus":
                prims.append((1, (x - 0.08, z - 0.3 * s),
                              (0.16, 0.6 * s), c))
            elif shape in ("rock", "ore_vein"):
                prims.append((0, (x, z), 0.3 * s, c))
            elif shape == "sand_mound":
                prims.append((0, (x, z), 0.2 * s, c))
            elif shape == "bush":
                prims.append((0, (x, z), 0.2 * s, c))
            elif shape == "grass_tuft":
                prims.append((0, (x, z), 0.08 * s, c))
            elif shape == "flower":
                prims.append((0, (x, z), 0.06 * s, c))
            elif shape == "snow_patch":
                prims.append((0, (x, z), 0.15 * s, (*c[:3], 128)))
        return prims

    def _draw_prop_2d(self, prop):
        """ """
        x, z = prop.x + 0.5, prop.z + 0.5
        s = prop.size
        shape = prop.prop_type.shape
        c = prop.prop_type.color
        # raylib 的 Color 需要 4 通道：3 元组会被 cffi 置 alpha=0 → 完全透明，
        # 2D 视图下所有植被/道具不可见。补默认 alpha=255。
        if len(c) == 3:
            c = (*c, 255)

        if shape in ("tree", "dead_tree"):
            draw_circle_v((x, z), 0.25 * s, c)
        elif shape == "cactus":
            draw_rect_v((x - 0.08, z - 0.3 * s), (0.16, 0.6 * s), c)
        elif shape in ("rock", "ore_vein"):
            draw_circle_v((x, z), 0.3 * s, c)
        elif shape == "sand_mound":
            draw_circle_v((x, z), 0.2 * s, c)
        elif shape == "bush":
            draw_circle_v((x, z), 0.2 * s, c)
        elif shape == "grass_tuft":
            draw_circle_v((x, z), 0.08 * s, c)
        elif shape == "flower":
            draw_circle_v((x, z), 0.06 * s, c)
        elif shape == "snow_patch":
            draw_circle_v((x, z), 0.15 * s, (*c[:3], 128))
