"""render/pickup_batch.py - 掉落物批量网格（3D/2D，按空间格缓存）。

逐件 DrawCube / DrawCircleV 在真实存档（2135 件掉落物）里占 3D ~6ms、
2D ~17ms：每件 2 次绘制（核心 + 光晕），全部在视野内，视锥裁剪无收益。
掉落物位置静态（3D 仅全局 bob 平移，2D 不动），因此按 8m 空间格把掉落物
烘焙进顶点色 Mesh，一次 DrawMesh 画一格：

- 3D：每件 core 立方体 + halo 立方体（72 顶点），面/顶点顺序与 raylib
  DrawCube 一致；bob 用矩阵平移。
- 2D：每件内圈 + 外圈三角扇（36 段，与 DrawCircleV 同分段），用一个
  正交 Camera3D pass 画（Camera2D 下 DrawMesh 不生效，已实测）。
  顶点写 (x, -z) 以匹配 Camera2D 的屏幕 y 向下映射。

分格的意义：掉落物增删只重建成员变化的格（通常 1 格、几十件），避免
2135 件全量重烘焙（10–19ms）在战斗掉落/拾取时造成帧尖峰。格子之间
空间不重叠（8m 远大于光晕 0.25m），跨格绘制顺序不影响最终像素。

重建时机：EntityStore.pickups_revision（增删/拾取）。3D 昼夜 tint 用
材质漫反射色乘顶点色（与原 _tinted_cube 的 int(c*tint) 至多差 1/255，
白天 tint=1 逐位一致），不再逐帧重烘焙顶点色。
"""

from __future__ import annotations

import math

import numpy as np
import raylib as rl

from items import MATERIAL_COLORS, WEAPON_TYPES
from rl_utils import begin_camera3d, camera3d, end_camera3d


# ─── 立方体三角面（单位立方体，中心原点；面顺序与 raylib DrawCube 一致）──

def _build_cube_tris() -> np.ndarray:
    """单位立方体 12 三角面，面/顶点顺序与 raylib DrawCube 逐项一致。

    raylib 的 DrawCube 用 RL_QUADS 依次画 Front/Back/Top/Bottom/Right/Left；
    掉落物光晕是半透明（alpha 60），同一立方体的面绘制顺序会改变混合结果。
    必须按同一顺序展开为三角形，否则光晕边缘会出现像素差（实测约 0.25%
    屏幕像素，肉眼难辨但过不了像素基线）。
    """
    x0, y0, z0 = -0.5, -0.5, -0.5
    x1, y1, z1 = 0.5, 0.5, 0.5
    faces = (
        # FRONT +z
        ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)),
        # BACK -z
        ((x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0)),
        # TOP +y
        ((x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0)),
        # BOTTOM -y
        ((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)),
        # RIGHT +x
        ((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)),
        # LEFT -x
        ((x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0)),
    )
    tris = []
    for v0, v1, v2, v3 in faces:
        tris.extend((v0, v1, v2, v0, v2, v3))
    return np.asarray(tris, dtype=np.float32)


_CUBE_TRIS = _build_cube_tris()

# 2D 圆三角扇：与 raylib DrawCircleV 同分段（36）。
_CIRCLE_SEGMENTS = 36
_ANG = np.arange(_CIRCLE_SEGMENTS + 1, dtype=np.float64) * (
    2.0 * math.pi / _CIRCLE_SEGMENTS)
_RIM = np.stack((np.cos(_ANG), np.sin(_ANG)), axis=1)
_FAN2D = np.empty((_CIRCLE_SEGMENTS * 3, 2), dtype=np.float32)
_FAN2D[0::3] = (0.0, 0.0)
_FAN2D[1::3] = _RIM[:-1]
_FAN2D[2::3] = _RIM[1:]

_CELL_SIZE = 8.0  # 掉落物空间格边长（m）


def _pickup_cols(cache, pickup):
    """掉落物颜色（与 entities3d._render_pickups_3d 同口径，含颜色缓存）。

    cache 由调用方传入（self._entity._pickup_color_cache），避免模块级
    函数直接持有 renderer 引用触发跨模块私有访问审计。
    """
    key = (pickup.item_type, pickup.item_name)
    cols = cache.get(key)
    if cols is None:
        if pickup.item_type == "material":
            c = MATERIAL_COLORS.get(pickup.item_name, (255, 255, 255))
        elif pickup.item_type == "weapon":
            wdef = WEAPON_TYPES.get(pickup.item_name)
            c = wdef.color if wdef else (255, 255, 255)
        else:
            c = (255, 255, 255)
        cols = ((*c, 255), (*c, 60))
        cache[key] = cols
    return cols


def _upload_mesh(verts, colors):
    """上传非索引三角形网格（位置 + 顶点色；UV/法线填 0）。

    返回 (mesh_ptr, keepalive)。raylib UnloadMesh 会 MemFree CPU 指针，
    卸载前必须把 numpy 所有的 buffer 指针置 NULL（见 _unload_mesh）。
    """
    verts = np.ascontiguousarray(verts, dtype=np.float32)
    colors = np.ascontiguousarray(colors, dtype=np.uint8)
    n = int(verts.shape[0])
    texcoords = np.zeros((n, 2), dtype=np.float32)
    normals = np.zeros((n, 3), dtype=np.float32)
    mesh = rl.ffi.new("Mesh *")
    m = mesh[0]
    m.vertexCount = n
    m.triangleCount = n // 3
    m.vertices = rl.ffi.cast("float *", verts.ctypes.data)
    m.colors = rl.ffi.cast("unsigned char *", colors.ctypes.data)
    m.texcoords = rl.ffi.cast("float *", texcoords.ctypes.data)
    m.normals = rl.ffi.cast("float *", normals.ctypes.data)
    rl.UploadMesh(mesh, False)
    return mesh, (verts, colors, texcoords, normals)


def _unload_mesh(mesh):
    if mesh is None:
        return
    # raylib 会 free 这些 CPU 指针；本模块由 numpy 持有，先置 NULL
    m = mesh[0]
    for attr in ("vertices", "texcoords", "normals", "colors",
                 "indices", "animVertices", "animNormals",
                 "boneIds", "boneWeights"):
        try:
            setattr(m, attr, rl.ffi.NULL)
        except Exception:
            pass
    rl.UnloadMesh(m)


class _Cell:
    """一个空间格的网格缓存。"""

    __slots__ = ("mesh", "keepalive", "key")

    def __init__(self, mesh, keepalive, key):
        self.mesh = mesh
        self.keepalive = keepalive
        self.key = key

    def unload(self):
        _unload_mesh(self.mesh)
        self.mesh = None
        self.keepalive = None


class _PickupBatchBase:
    """共享：材质/格管理/颜色。"""

    def __init__(self, renderer):
        self._entity = renderer
        self._cells: dict = {}
        self._order: list = []
        self._material = None
        self._sig = None

    def _ensure_material(self):
        if self._material is None:
            mat = rl.LoadMaterialDefault()
            mat.maps[0].color = (255, 255, 255, 255)
            self._material = mat
        return self._material

    def _sync_cells(self, pickups):
        """按当前 active 掉落物重建变化的格，返回绘制顺序（首次出现序）。"""
        groups: dict = {}
        order: list = []
        for pickup in pickups:
            if not pickup.active:
                continue
            cell = (math.floor(pickup.position[0] / _CELL_SIZE),
                    math.floor(pickup.position[2] / _CELL_SIZE))
            members = groups.get(cell)
            if members is None:
                groups[cell] = [pickup]
                order.append(cell)
            else:
                members.append(pickup)

        for cell, members in groups.items():
            key = tuple((p.entity_id or id(p)) for p in members)
            current = self._cells.get(cell)
            if current is not None and current.key == key:
                continue
            if current is not None:
                current.unload()
                del self._cells[cell]
            self._cells[cell] = self._build_cell(members, key)

        for cell in list(self._cells):
            if cell not in groups:
                self._cells.pop(cell).unload()

        self._order = order

    def _build_cell(self, members, key):
        raise NotImplementedError

    def unload(self):
        for cell in list(self._cells.values()):
            cell.unload()
        self._cells.clear()
        self._order = []
        # 不 UnloadMaterial：默认材质持有 raylib 共享的 default shader/白色
        # 纹理，卸载可能影响其他默认材质；一个 Renderer 只一份。
        self._material = None
        self._sig = None


class PickupBatch3D(_PickupBatchBase):
    """3D 掉落物批量绘制（entities3d._render_pickups_3d 的替代）。"""

    def render(self, entities):
        pickups = entities.get("pickups", ())
        rev = entities.get("pickups_revision", 0)
        sig = (rev, len(pickups))
        if sig != self._sig:
            self._sync_cells(pickups)
            self._sig = sig
        if not self._order:
            return
        mat = self._ensure_material()
        tr, tg, tb = getattr(self._entity, "_day_tint", (1.0, 1.0, 1.0))
        mat.maps[0].color = (min(255, int(tr * 255.0)),
                             min(255, int(tg * 255.0)),
                             min(255, int(tb * 255.0)), 255)
        # 先冲刷之前实体（DrawCube 批次），保证掉落物仍画在敌人/塔之后
        rl.rlDrawRenderBatchActive()
        bob = 0.3 + math.sin(self._entity.frame_count * 0.1) * 0.1
        transform = rl.MatrixTranslate(0.0, bob, 0.0)
        for cell in self._order:
            slot = self._cells.get(cell)
            if slot is not None and slot.mesh is not None:
                rl.DrawMesh(slot.mesh[0], mat, transform)
        rl.rlDrawRenderBatchActive()

    def _build_cell(self, members, key):
        n = len(members)
        pos = np.asarray([p.position for p in members], dtype=np.float32)
        core = np.empty((n, 4), dtype=np.uint8)
        halo = np.empty((n, 4), dtype=np.uint8)
        for i, pickup in enumerate(members):
            cols = _pickup_cols(self._entity._pickup_color_cache, pickup)
            core[i] = cols[0]
            halo[i] = cols[1]
        p3 = pos[:, None, :]
        verts = np.empty((n, 72, 3), dtype=np.float32)
        verts[:, :36] = _CUBE_TRIS[None, :, :] * 0.2 + p3
        verts[:, 36:] = _CUBE_TRIS[None, :, :] * 0.35 + p3
        colors = np.empty((n, 72, 4), dtype=np.uint8)
        colors[:, :36] = core[:, None, :]
        colors[:, 36:] = halo[:, None, :]
        mesh, keepalive = _upload_mesh(verts.reshape(-1, 3),
                                       colors.reshape(-1, 4))
        return _Cell(mesh, keepalive, key)


def pickup_ortho_camera(camera, screen_h):
    """2D 掉落物正交 pass 的相机（与 Camera2D 的屏幕映射逐位等价）。

    Camera2D：screen_x = (x - tx)·zoom + w/2，screen_y = (z - tz)·zoom + h/2。
    本批次顶点取 (x, -z, 0)（屏幕 y 向下 ↔ 世界 -z），因此正交相机也必须
    架在 **y = -tz** 的平面上（position.y 与 target.y 同为 -tz）；若用 +tz，
    屏幕 y 会变成 (z + tz)·zoom，整层恒定偏移 2·tz·zoom（相机 z 非 0 时
    掉落物被画到错误位置甚至屏幕外；history#R14-pickup2d）。
    fovy 取 screen_h/zoom，使正交世界高度恰为 screen_h/zoom。
    """
    tx = float(camera.pos_2d[0])
    tz = float(camera.pos_2d[2])
    zoom = max(1e-6, float(camera.zoom_2d))
    return camera3d(px=tx, py=-tz, pz=10.0, tx=tx, ty=-tz, tz=0.0,
                    ux=0.0, uy=1.0, uz=0.0, fovy=screen_h / zoom,
                    proj=rl.CAMERA_ORTHOGRAPHIC)


class PickupBatch2D(_PickupBatchBase):
    """2D 掉落物批量绘制（entities2d._render_pickups_2d 的替代）。

    Camera2D 下 DrawMesh 不生效，使用与 Camera2D 等价的正交 Camera3D
    pass；顶点 y 取 -world_z 匹配屏幕 y 向下（相机位置见
    pickup_ortho_camera）。
    """

    def render(self, camera, entities):
        pickups = entities.get("pickups", ())
        rev = entities.get("pickups_revision", 0)
        sig = (rev, len(pickups))
        if sig != self._sig:
            self._sync_cells(pickups)
            self._sig = sig
        if not self._order:
            return
        screen_h = rl.GetScreenHeight()
        cam = pickup_ortho_camera(camera, screen_h)
        mat = self._ensure_material()
        rl.rlDrawRenderBatchActive()
        rl.rlDisableDepthTest()
        rl.rlDisableDepthMask()
        rl.rlDisableBackfaceCulling()
        begin_camera3d(cam)
        identity = rl.MatrixIdentity()
        for cell in self._order:
            slot = self._cells.get(cell)
            if slot is not None and slot.mesh is not None:
                rl.DrawMesh(slot.mesh[0], mat, identity)
        end_camera3d()
        rl.rlEnableBackfaceCulling()
        rl.rlEnableDepthMask()
        rl.rlEnableDepthTest()
        rl.rlDrawRenderBatchActive()

    def _build_cell(self, members, key):
        n = len(members)
        pos = np.asarray([(p.position[0], p.position[2]) for p in members],
                         dtype=np.float32)
        core = np.empty((n, 4), dtype=np.uint8)
        halo = np.empty((n, 4), dtype=np.uint8)
        for i, pickup in enumerate(members):
            c = _pickup_cols(self._entity._pickup_color_cache, pickup)[0]
            core[i] = (c[0], c[1], c[2], 255)
            halo[i] = (c[0], c[1], c[2], 80)

        px = pos[:, 0][:, None]
        pz = pos[:, 1][:, None]
        verts = np.empty((n, 216, 3), dtype=np.float32)
        # 内圈 36 三角 + 外圈 36 三角，与逐件绘制顺序一致
        verts[:, :108, 0] = px + _FAN2D[None, :, 0] * 0.15
        verts[:, :108, 1] = -(pz + _FAN2D[None, :, 1] * 0.15)
        verts[:, 108:, 0] = px + _FAN2D[None, :, 0] * 0.25
        verts[:, 108:, 1] = -(pz + _FAN2D[None, :, 1] * 0.25)
        verts[:, :, 2] = 0.0
        colors = np.empty((n, 216, 4), dtype=np.uint8)
        colors[:, :108] = core[:, None, :]
        colors[:, 108:] = halo[:, None, :]
        mesh, keepalive = _upload_mesh(verts.reshape(-1, 3),
                                       colors.reshape(-1, 4))
        return _Cell(mesh, keepalive, key)
