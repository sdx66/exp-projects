"""render/terrain3d.py - Renderer terrain3d 管线（3.5）。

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


class Terrain3D:
    """Renderer terrain3d。"""
    def __init__(self, entity):
        self._entity = entity

    def _update_frustum(self, camera):
        cam3d = camera.get_camera3d()
        self._entity._cull_near = 0.1
        # 加载/剔除半径：覆盖到目标的地形，但封顶 CAMERA_VIEW_DISTANCE_MAX，
        # 避免拉远到 2000+ 时一次性生成上万区块。雾远 ≤ 此半径，边缘被满雾盖住。
        view_dist = min(float(camera.distance) + config.CHUNK_SIZE * 2,
                        config.CAMERA_VIEW_DISTANCE_MAX)
        self._entity._cull_far = max(float(self._entity._fog_far_cur), view_dist)
        self._entity._cull_chunk_radius = int(
            math.ceil(self._entity._cull_far / config.CHUNK_SIZE)) + 2

        self._entity._cull_view = rl.GetCameraMatrix(cam3d)
        m = self._entity._cull_view
        self._entity._cull_m = (
            float(m.m0), float(m.m1), float(m.m2),
            float(m.m4), float(m.m5), float(m.m6),
            float(m.m8), float(m.m9), float(m.m10),
            float(m.m12), float(m.m13), float(m.m14),
        )
        tan_y = math.tan(math.radians(cam3d[3]) * 0.5)
        aspect = rl.GetScreenWidth() / max(1, rl.GetScreenHeight())
        self._entity._cull_tan_y = tan_y
        self._entity._cull_tan_x = tan_y * aspect

    @staticmethod
    def _mesh_bounds(positions):
        if positions is None or len(positions) == 0:
            return None
        pts = np.asarray(positions, dtype=np.float32).reshape(-1, 3)
        return (float(pts[:, 0].min()), float(pts[:, 1].min()),
                float(pts[:, 2].min()), float(pts[:, 0].max()),
                float(pts[:, 1].max()), float(pts[:, 2].max()))

    def _aabb_visible(self, bounds):
        if bounds is None or self._entity._cull_m is None:
            return True
        min_x, min_y, min_z, max_x, max_y, max_z = bounds
        cx = (min_x + max_x) * 0.5
        cy = (min_y + max_y) * 0.5
        cz = (min_z + max_z) * 0.5
        ex = (max_x - min_x) * 0.5 + 2.0
        ey = (max_y - min_y) * 0.5 + 2.0
        ez = (max_z - min_z) * 0.5 + 2.0

        m0, m1, m2, m4, m5, m6, m8, m9, m10, m12, m13, m14 = self._entity._cull_m
        vcx = cx * m0 + cy * m4 + cz * m8 + m12
        vcy = cx * m1 + cy * m5 + cz * m9 + m13
        vcz = cx * m2 + cy * m6 + cz * m10 + m14
        vex = abs(m0) * ex + abs(m4) * ey + abs(m8) * ez
        vey = abs(m1) * ex + abs(m5) * ey + abs(m9) * ez
        vez = abs(m2) * ex + abs(m6) * ey + abs(m10) * ez

        tan_x = self._entity._cull_tan_x
        tan_y = self._entity._cull_tan_y
        near = self._entity._cull_near

        if vcx + vcz * tan_x - vex - vez * tan_x > 0.0:
            return False
        if -vcx + vcz * tan_x - vex - vez * tan_x > 0.0:
            return False
        if vcy + vcz * tan_y - vey - vez * tan_y > 0.0:
            return False
        if -vcy + vcz * tan_y - vey - vez * tan_y > 0.0:
            return False
        if vcz - vez > -near:
            return False
        return True

    def _visible_chunks_3d(self, universe, camera):
        cam3d = camera.get_camera3d()
        cache_key = (cam3d, rl.GetScreenWidth(), rl.GetScreenHeight(),
                     self._entity._cull_far, self._entity._cull_near)
        if cache_key == self._entity._visible_cache_key:
            return self._entity._visible_cache

        eye_x = float(cam3d[0][0])
        eye_z = float(cam3d[0][2])
        cs = config.CHUNK_SIZE
        max_dist = self._entity._cull_far
        ecx = math.floor(eye_x / cs)
        ecz = math.floor(eye_z / cs)
        radius = self._entity._cull_chunk_radius
        max_dist_sq = max_dist * max_dist
        world_top = float(config.WORLD_HEIGHT)
        # 视锥剔除内联：区块 bounds 在 x/z 方向恒为 16 宽、y 为 [0, world_top]，
        # 中心/半 extents 均为整数×0.5 的精确运算（≤2^53），预计算后逐格
        # 与 _aabb_visible 完全相同的 5 个比较、相同浮点操作顺序 → 可见区块
        # 集合逐格一致，仅省掉每格的元组构造与方法调用。
        m = self._entity._cull_m
        frustum = m is not None
        if frustum:
            m0, m1, m2, m4, m5, m6, m8, m9, m10, m12, m13, m14 = m
            tan_x = self._entity._cull_tan_x
            tan_y = self._entity._cull_tan_y
            near = self._entity._cull_near
            cy = world_top * 0.5            # (0 + world_top) * 0.5 精确
            ey = cy + 2.0                    # (world_top - 0) * 0.5 + 2 精确
            half = cs * 0.5                  # 8.0
            exz = half + 2.0                 # ex = ez = (cs - 0) * 0.5 + 2 = 10.0
            vex = abs(m0) * exz + abs(m4) * ey + abs(m8) * exz
            vey = abs(m1) * exz + abs(m5) * ey + abs(m9) * exz
            vez = abs(m2) * exz + abs(m6) * ey + abs(m10) * exz
        keys = []
        for dcx in range(-radius, radius + 1):
            for dcz in range(-radius, radius + 1):
                cx = ecx + dcx
                cz = ecz + dcz
                x0 = cx * cs
                z0 = cz * cs
                x1 = x0 + cs
                z1 = z0 + cs
                dx = max(x0 - eye_x, 0.0, eye_x - x1)
                dz = max(z0 - eye_z, 0.0, eye_z - z1)
                if dx * dx + dz * dz > max_dist_sq:
                    continue
                if frustum:
                    # cx_center = (x0 + x1) * 0.5 = x0 + half（精确）
                    vcx = float(x0) + half
                    vcz = float(z0) + half
                    cx_v = vcx * m0 + cy * m4 + vcz * m8 + m12
                    cy_v = vcx * m1 + cy * m5 + vcz * m9 + m13
                    cz_v = vcx * m2 + cy * m6 + vcz * m10 + m14
                    if cx_v + cz_v * tan_x - vex - vez * tan_x > 0.0:
                        continue
                    if -cx_v + cz_v * tan_x - vex - vez * tan_x > 0.0:
                        continue
                    if cy_v + cz_v * tan_y - vey - vez * tan_y > 0.0:
                        continue
                    if -cy_v + cz_v * tan_y - vey - vez * tan_y > 0.0:
                        continue
                    if cz_v - vez > -near:
                        continue
                keys.append((cx, cz))
        self._entity._visible_cache_key = cache_key
        self._entity._visible_cache = keys
        return keys

    def _consume_dirty_chunks(self):
        """地形编辑过的区块转入重建队列；旧网格保留渲染到重建完成。

        不再先卸载：卸载后按预算排队会造成"已卸载未重建"的可见区块
        整帧无网格（挖掘高频标脏时的蓝天闪烁）。延迟 1-3 帧才显示
        挖掘结果，远比真空闪烁不显眼。
        """
        if not self._entity._dirty_chunks:
            return
        for key in self._entity._dirty_chunks:
            if key in self._entity._chunk_meshes:
                self._entity._dirty_pending.add(key)
        self._entity._dirty_chunks.clear()

    def _terrain_rebuild_ctx(self, universe, camera, chunks, chunk_key):
        """地形重建前置阶段：静态相机/无待建块时早退，否则返回重建上下文。

        返回 (chunk_key, ctx)；ctx 为 None 表示本帧无需重建（调用方直接用
        chunk_key 绘制已有网格），否则 ctx 携带相机距离函数、待建队列等，
        供 _build_queued_chunk_meshes 使用。
        """
        if (chunk_key == self._entity._built_key
                and all(k in self._entity._chunk_meshes for k in chunk_key)
                and not self._entity._stale_pending.intersection(chunk_key)
                and not self._entity._dirty_pending.intersection(chunk_key)):
            self._touch_static_camera_lru(universe, chunks)
            return chunk_key, None

        cam3d = camera.get_camera3d()
        cam_x = float(cam3d[0][0])
        cam_z = float(cam3d[0][2])
        cur_keys = set(chunk_key)
        cs = config.CHUNK_SIZE
        half = cs * 0.5

        def dist2(k):
            dx = k[0] * cs + half - cam_x
            dz = k[1] * cs + half - cam_z
            return dx * dx + dz * dz

        # 邻居加载状态变化只需重建受影响区块（顶点/颜色缓存仍是原算法，
        # 单块构建已降到 ~1ms），确认后与缺口一起按预算逐帧重建。
        # 重建完成前旧网格继续渲染：先卸载再排队会让"已卸载未重建"的
        # 可见区块整帧无网格可画，表现为缩放时成片的蓝天闪烁。
        stale = self._collect_stale_neighbors(universe, chunks)

        dirty_queued = [k for k in self._entity._dirty_pending if k in cur_keys]
        missing = [k for k in chunks if k not in self._entity._chunk_meshes]
        if not stale and not missing and not dirty_queued:
            self._entity._built_key = chunk_key
            self._touch_static_camera_lru(universe, chunks)
            return chunk_key, None

        # 近处优先。首帧（无任何网格）一次性建完，保持原有开局体验；
        # 其余情况按每帧时间预算逐帧补齐，避免长卡顿。
        # 优先级：地形编辑（挖掘/放置要及时显示）> 邻接变化 > 新区块。
        entries = [(dist2(k), 0, k) for k in dirty_queued]
        entries += [(dist2(k), 1, k) for k in stale]
        entries += [(dist2(k), 2, k) for k in missing]
        entries.sort()
        return chunk_key, (chunk_key, cur_keys, cam_x, cam_z, dist2, entries)

    def _collect_terrain_3d(self, universe, camera):
        """Per-chunk mesh management with per-frame build budget"""
        self._consume_dirty_chunks()
        chunks = self._visible_chunks_3d(universe, camera)
        chunk_key = frozenset(chunks)
        self._entity._last_visible = chunks
        universe.set_chunk_limit(max(
            config.MAX_LOADED_CHUNKS,
            len(chunks) * config.CACHE_VISIBLE_FACTOR,
        ))

        chunk_key, ctx = self._terrain_rebuild_ctx(universe, camera, chunks,
                                                   chunk_key)
        if ctx is None:
            return chunk_key

        (_, cur_keys, cam_x, cam_z, dist2, entries) = ctx
        sync_all = self._entity._force_sync_builds or not self._entity._chunk_meshes
        budget = config.CHUNK_BUILD_BUDGET_MS / 1000.0
        started = time.perf_counter()
        # 无雾近景（雾近距以内）的缺块不受预算限制：玩家视野内的地形
        # 缺席会直接泛蓝（快速平移时的闪烁）。单帧近景同步构建上限
        # 防止传送时一次性卡顿过长。
        near_d2 = float(self._entity._fog_near_cur) ** 2
        built = self._build_queued_chunk_meshes(
            universe, entries, dist2, cam_x, cam_z, sync_all, budget,
            started, near_d2)

        self._finalize_chunk_meshes(chunk_key, cur_keys)
        return chunk_key

    def _finalize_chunk_meshes(self, chunk_key, cur_keys):
        """构建后收尾：touch LRU、卸载不可见/超限网格，必要时更新 _built_key。"""
        for key in chunk_key:
            if key in self._entity._chunk_meshes:
                self._entity._chunk_meshes.move_to_end(key)

        for key, entry in list(self._entity._chunk_meshes.items()):
            if key not in cur_keys and not entry.get('cacheable'):
                self._unload_chunk_mesh(key)

        self._evict_chunk_meshes(chunk_key, cur_keys)

        # Only update _built_key when all visible chunks have meshes
        if all(k in self._entity._chunk_meshes for k in cur_keys):
            self._entity._built_key = chunk_key

    def _touch_static_camera_lru(self, universe, chunks):
        """静态相机：touch 区块/网格 LRU，防可见区块被淘汰。

        同一相机、同一网格集合且无区块装载/淘汰的帧跳过 touch：可见区块
        的相对 LRU 顺序不变，淘汰只会在新区块装载时发生（装载会推进
        chunk_load_revision，下一帧恢复 touch）。纯缓存新鲜度维护，
        不改变渲染结果。
        """
        key = (self._entity._visible_cache_key,
               self._entity._terrain_draw_rev,
               len(self._entity._chunk_meshes),
               getattr(universe, "chunk_load_revision", 0))
        if self._entity._lru_touch_key == key:
            return
        self._entity._lru_touch_key = key
        for cx, cz in chunks:
            if (cx, cz) in universe.chunks:
                universe.touch_chunk(cx, cz)
            if (cx, cz) in self._entity._chunk_meshes:
                self._entity._chunk_meshes.move_to_end((cx, cz))

    def _build_queued_chunk_meshes(self, universe, entries, dist2, cam_x,
                                   cam_z, sync_all, budget, started, near_d2):
        """按预算逐帧重建排队的区块网格，返回本帧实际构建数。

        近处优先；首帧（无任何网格）一次性建完，保持原有开局体验。
        无雾近景（雾近距以内）的缺块不受预算限制：玩家视野内的地形缺席会
        直接泛蓝（快速平移时的闪烁），单帧近景同步构建上限防止传送时卡顿。
        """
        built = 0
        near_built = 0
        for dist2_key, _prio, key in entries:
            if not sync_all and built > 0:
                over = (time.perf_counter() - started) >= budget
                if over and (dist2_key > near_d2 or near_built >= 16):
                    break
                if dist2_key <= near_d2:
                    near_built += 1
            cx, cz = key
            self._rebuild_chunk_mesh(universe, key, cx, cz, cam_x, cam_z)
            built += 1
        return built

    def _collect_stale_neighbors(self, universe, chunks):
        """检测邻接状态变化的区块，返回需重建的 stale 列表。

        副作用：维护 _stale_pending 集合，并就地更新无需重建条目的
        'neighbors' 签名。
        """
        stale = []
        for key in chunks:
            entry = self._entity._chunk_meshes.get(key)
            if entry is None:
                continue
            sig = self._neighbor_sig(universe, key)
            old_sig = entry.get('neighbors')
            if old_sig == sig:
                # 签名已一致（邻块又卸载/重生成回原状），旧的重建判定作废。
                self._entity._stale_pending.discard(key)
                continue
            if key in self._entity._stale_pending:
                stale.append(key)
                continue
            if self._neighbor_needs_rebuild(universe, key, old_sig):
                self._entity._stale_pending.add(key)
                stale.append(key)
            else:
                # 邻块载入/卸载未改变本块可见面：沿用旧网格，只更新签名。
                entry['neighbors'] = sig
        return stale

    def _rebuild_chunk_mesh(self, universe, key, cx, cz, cam_x, cam_z):
        """重建单个区块网格：先备齐四邻数据再收集几何并构建。

        构建失败时旧网格（若有）原样保留继续渲染，下帧重试；不再卸载，
        避免真空帧。
        """
        # 先备齐四邻数据再收集几何：面剔除结果与邻块加载顺序彻底解耦，
        # 新建/重建的网格永不存在"缺边界墙"，等待重建期间渲染的旧网格
        # 也就没有缺口（消除缩放/传送时的瞬时蓝斑）。
        universe.get_chunk(cx + 1, cz)
        universe.get_chunk(cx - 1, cz)
        universe.get_chunk(cx, cz + 1)
        universe.get_chunk(cx, cz - 1)
        # get_chunk generates the chunk if not present, touches LRU
        chunk = universe.get_chunk(cx, cz)
        geometry = self._collect_chunk_blocks(chunk, universe, cx, cz)
        try:
            self._build_chunk_mesh(key, geometry, cam_x, cam_z,
                                   self._neighbor_sig(universe, key))
        except Exception as e:
            log.warning("[chunk mesh] %s: %s", key, e)
            # 构建失败时旧网格（若有）原样保留继续渲染，下帧重试；
            # 不再卸载，避免真空帧。
        self._entity._stale_pending.discard(key)
        self._entity._dirty_pending.discard(key)

    def _evict_chunk_meshes(self, chunk_key, cur_keys):
        """按 LRU 上限淘汰不可见区块的网格。"""
        limit = max(len(chunk_key), config.MAX_CHUNK_MESHES,
                    len(chunk_key) * config.CACHE_VISIBLE_FACTOR)
        if len(self._entity._chunk_meshes) > limit:
            for key in list(self._entity._chunk_meshes):
                if len(self._entity._chunk_meshes) <= limit:
                    break
                if key not in cur_keys:
                    self._unload_chunk_mesh(key)

    @staticmethod
    def _neighbor_sig(universe, key):
        cx, cz = key
        return (
            (cx + 1, cz) in universe.chunks,
            (cx - 1, cz) in universe.chunks,
            (cx, cz + 1) in universe.chunks,
            (cx, cz - 1) in universe.chunks,
        )

    def _neighbor_needs_rebuild(self, universe, key, old_sig):
        """邻块载入后，本块边界是否真的出现新暴露面。

        缺失邻块在面剔除时按“实心”处理，所以：
        - 邻块卸载（True→False）：本块原边界面的可见性不变，无需重建；
        - 邻块载入（False→True）：本块边界实心、而邻块相邻格非实心处，
          本块的墙面原本被剔除，需要补出朝向邻块的面；邻块边界实心处
          旧网格仍然正确。
        返回 False 时可安全沿用旧网格（并更新邻居签名）。
        """
        if old_sig is None:
            return True
        chunk = universe.get_chunk_safe(*key)
        if chunk is None:
            return False
        cs = chunk.size
        height = chunk.height
        tf = np.frombuffer(chunk.terrain_flat, dtype=np.uint8).reshape(
            cs, cs, height)
        dirs = (
            ((key[0] + 1, key[1]), 0, 1),
            ((key[0] - 1, key[1]), 0, -1),
            ((key[0], key[1] + 1), 1, 1),
            ((key[0], key[1] - 1), 1, -1),
        )
        for i, ((ncx, ncz), axis, sign) in enumerate(dirs):
            if old_sig[i]:
                continue
            neighbor = universe.get_chunk_safe(ncx, ncz)
            if neighbor is None:
                continue
            y1 = min(height, max(chunk.max_y, neighbor.max_y) + 7)
            ntf = np.frombuffer(neighbor.terrain_flat, dtype=np.uint8).reshape(
                cs, cs, neighbor.height)
            if axis == 0:
                ti = cs - 1 if sign > 0 else 0
                ni = 0 if sign > 0 else cs - 1
                tcol = tf[ti, :, :y1]
                ncol = ntf[ni, :, :y1]
            else:
                ti = cs - 1 if sign > 0 else 0
                ni = 0 if sign > 0 else cs - 1
                tcol = tf[:, ti, :y1]
                ncol = ntf[:, ni, :y1]
            if np.any(self._entity._solid_lut[tcol] & ~self._entity._solid_lut[ncol]):
                return True
        return False

    def _neighbor_solid_x(self, universe, ncx, ncz, nlx, y0, y1, cs):
        chunk = universe.get_chunk_safe(ncx, ncz)
        if chunk is None:
            return np.ones((cs, y1 - y0), dtype=bool)
        tf = np.frombuffer(chunk.terrain_flat, dtype=np.uint8).reshape(
            cs, cs, chunk.height)
        return self._entity._solid_lut[tf[nlx, :, y0:y1]]

    def _neighbor_solid_z(self, universe, ncx, ncz, nlz, y0, y1, cs):
        chunk = universe.get_chunk_safe(ncx, ncz)
        if chunk is None:
            return np.ones((cs, y1 - y0), dtype=bool)
        tf = np.frombuffer(chunk.terrain_flat, dtype=np.uint8).reshape(
            cs, cs, chunk.height)
        return self._entity._solid_lut[tf[:, nlz, y0:y1]]

    def _chunk_band_bottom(self, chunk, universe, cx, cz, ch):
        """面可能出现的 y 下界（含下侧邻接检查余量）。

        天然地形是高度图：每列从基岩连续实心到列顶。本块侧面在边界处
        可能一直露到邻块最低列顶（邻块是深谷时），故取本块与已加载四邻
        的最低列顶。挖掘/放置编辑会破坏该结构（竖井、悬垂），编辑区块
        再取自身及四邻最低编辑高度，两者取更小值。
        """
        min_top = min(min(row) for row in chunk.surface_height)
        for ncx, ncz in ((cx + 1, cz), (cx - 1, cz),
                         (cx, cz + 1), (cx, cz - 1)):
            neighbor = universe.get_chunk_safe(ncx, ncz)
            if neighbor is not None:
                m = min(min(row) for row in neighbor.surface_height)
                if m < min_top:
                    min_top = m
        y0 = max(1, min_top - 1)
        edits_by_chunk = getattr(universe, "_edits_by_chunk", None)
        if edits_by_chunk:
            y_edit = ch
            found = False
            for key in ((cx, cz), (cx + 1, cz), (cx - 1, cz),
                        (cx, cz + 1), (cx, cz - 1)):
                edits = edits_by_chunk.get(key)
                if edits:
                    found = True
                    m = min(e[1] for e in edits)
                    if m < y_edit:
                        y_edit = m
            if found:
                y0 = min(y0, max(1, y_edit - 1))
        return y0

    def _collect_chunk_blocks(self, chunk, universe, cx, cz):
        """Collect visible faces for a single chunk as vertex/color buffers."""
        cs = chunk.size
        band = self._chunk_visible_band(chunk, universe, cx, cz)
        if band is None:
            return None
        ts, solid, within, max_top, y0 = band
        fm = self._chunk_neighbor_mask(universe, chunk, cx, cz, solid,
                                       ts, within, max_top, y0)
        if fm is None:
            return None
        return self._build_chunk_face_geometry(chunk, cs, ts, fm, max_top, y0)

    def _chunk_visible_band(self, chunk, universe, cx, cz):
        """阶段一：裁出可能出现暴露面的 y 区间，返回 (ts, solid, within,
        max_top, y0)；无可渲染区间时返回 None。

        面剔除与顶点顺序仍完全沿用原算法，只是裁掉必然无面的深层。
        """
        cs = chunk.size
        ch = chunk.height
        tf_full = np.frombuffer(chunk.terrain_flat, dtype=np.uint8).reshape(
            cs, cs, ch)
        y0 = self._chunk_band_bottom(chunk, universe, cx, cz, ch)
        # 所有非空气方块都低于 chunk.max_y（放置限高 = 自然地表 + 6）。
        y1 = min(ch, chunk.max_y + 7)
        if y1 <= y0:
            return None
        tf = tf_full[:, :, y0:y1]
        solid = self._entity._solid_lut[tf]
        yy = np.arange(y0, y1, dtype=np.int32)[None, None, :]
        # 实际柱顶：每列最高实体方块 y。不要用 chunk.surface_height——敌人掘进
        # mark_passage 会把它降到通道高度，而上方的悬垂（拱/悬崖顶）仍是实体；
        # 若按通道高度裁切（within/max_top）会把悬垂面误删，表现为挖开后
        # 新暴露面/悬崖上部不被渲染。实际柱顶从实体方块求得，天然悬崖、
        # 玩家方块墙、拱门都正确呈现。
        actual_top = np.where(solid, yy, np.int32(0)).max(axis=2)
        max_top = min(ch, int(actual_top.max()) + 7)
        max_top = max(1, max_top)
        keep = max_top - y0
        if keep <= 0:
            return None
        ts = tf[:, :, :keep]
        solid = solid[:, :, :keep]

        yy = yy[:, :, :keep]
        within = yy < (actual_top[:, :, None] + 7)
        return ts, solid, within, max_top, y0

    def _chunk_neighbor_mask(self, universe, chunk, cx, cz, solid, ts,
                             within, max_top, y0):
        """阶段二：按 6 个方向构造暴露面位掩码；返回 (fm, exposed)，
        无暴露面时返回 None。"""
        cs = chunk.size
        tf_full = np.frombuffer(chunk.terrain_flat, dtype=np.uint8).reshape(
            cs, cs, chunk.height)
        air = np.zeros((cs, cs, 1), dtype=bool)
        above = np.concatenate((solid[:, :, 1:], air), axis=2)
        below = np.empty_like(solid)
        below[:, :, 1:] = solid[:, :, :-1]
        if y0 > 0:
            below[:, :, 0] = self._entity._solid_lut[tf_full[:, :, y0 - 1]]
        else:
            below[:, :, 0] = False

        x_plus = np.empty_like(solid)
        x_plus[:-1] = solid[1:]
        x_plus[-1] = self._neighbor_solid_x(universe, cx + 1, cz, 0,
                                           y0, max_top, cs)
        x_minus = np.empty_like(solid)
        x_minus[1:] = solid[:-1]
        x_minus[0] = self._neighbor_solid_x(universe, cx - 1, cz, cs - 1,
                                            y0, max_top, cs)
        z_plus = np.empty_like(solid)
        z_plus[:, :-1] = solid[:, 1:]
        z_plus[:, -1] = self._neighbor_solid_z(universe, cx, cz + 1, 0,
                                               y0, max_top, cs)
        z_minus = np.empty_like(solid)
        z_minus[:, 1:] = solid[:, :-1]
        z_minus[:, 0] = self._neighbor_solid_z(universe, cx, cz - 1, cs - 1,
                                               y0, max_top, cs)

        fm = np.zeros(solid.shape, dtype=np.uint8)
        fm |= (~above).astype(np.uint8) * 1
        fm |= (~below).astype(np.uint8) * 2
        fm |= (~x_plus).astype(np.uint8) * 4
        fm |= (~x_minus).astype(np.uint8) * 8
        fm |= (~z_plus).astype(np.uint8) * 16
        fm |= (~z_minus).astype(np.uint8) * 32

        exposed = (ts != 0) & within & (fm != 0)
        if not exposed.any():
            return None
        return fm, exposed

    def _build_chunk_face_geometry(self, chunk, cs, ts, fm_packed, max_top, y0):
        """阶段三：把暴露面展开为顶点/颜色缓冲并按优先级排序分段。"""
        fm, exposed = fm_packed
        lx, lz, yk = np.nonzero(exposed)
        y = yk + y0
        ids = ts[lx, lz, yk]
        fm_e = fm[lx, lz, yk]
        gx = lx + chunk.gx
        gz = lz + chunk.gz
        lin = (lx * cs + lz) * max_top + y

        # color_idx 对应 _face_color_lut 的朝向：0..5 = +Y, -Y, +X, -X, +Z, -Z
        face_defs = (
            (1, 0, ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0))),
            (2, 1, ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),
            (4, 2, ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),
            (8, 3, ((0, 0, 1), (0, 1, 1), (0, 1, 0), (0, 0, 0))),
            (16, 4, ((1, 0, 1), (1, 1, 1), (0, 1, 1), (0, 0, 1))),
            (32, 5, ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0))),
        )
        pos_parts = []
        col_parts = []
        lin_parts = []
        prio_parts = []
        for prio, (bit, color_idx, corners) in enumerate(face_defs):
            sel = (fm_e & bit) != 0
            if bit == 2:
                sel &= y > 0
            n = int(sel.sum())
            if not n:
                continue
            bx = gx[sel]
            by = y[sel]
            bz = gz[sel]
            c = np.empty((n, 4, 3), dtype=np.float32)
            for vi, (ox, oy, oz) in enumerate(corners):
                c[:, vi, 0] = bx + ox
                c[:, vi, 1] = by + oy
                c[:, vi, 2] = bz + oz
            pos_parts.append(c)
            face_colors = self._entity._face_color_lut[ids[sel], color_idx]
            col_parts.append(np.repeat(face_colors[:, None, :], 4, axis=1))
            lin_parts.append(lin[sel])
            prio_parts.append(np.full(n, prio, dtype=np.uint8))

        if not pos_parts:
            return None

        pos = np.concatenate(pos_parts, axis=0)
        col = np.concatenate(col_parts, axis=0)
        lin_all = np.concatenate(lin_parts)
        prio_all = np.concatenate(prio_parts)
        order = np.lexsort((prio_all, lin_all))
        pos = pos[order]
        col = col[order]
        bounds = self._mesh_bounds(pos.reshape(-1))
        segments = self._segment_chunk_indices(pos, col)
        return segments, bounds

    @staticmethod
    def _segment_chunk_indices(pos, col):
        """把顶点缓冲切成 ≤16383 四边形的索引分段（unsigned short 上限）。"""
        quad = np.array((0, 1, 2, 0, 2, 3), dtype=np.uint16)
        segments = []
        max_quads = 16383
        for start in range(0, pos.shape[0], max_quads):
            end = min(start + max_quads, pos.shape[0])
            base = (np.arange(end - start, dtype=np.uint16) * 4)[:, None]
            idx = quad[None, :] + base
            segments.append((pos[start:end].reshape(-1),
                             col[start:end].reshape(-1),
                             idx.reshape(-1)))
        return segments

    def _draw_terrain_blocks_3d(self, chunk_key):
        """绘制可见区块地形网格。

        静态相机（_visible_cache_key 相同）且无网格增删时，复用上次的
        AABB 过滤 + 字典查询结果，只逐段 DrawMesh；相机移动/网格重建时
        重建列表——绘制顺序、网格指针、材质与逐帧剔除路径完全一致。
        列表仅在 _visible_cache_key 已确定时缓存（直调/测试路径保持旧行为）。
        """
        vis_key = self._entity._visible_cache_key
        if vis_key is None:
            for key in sorted(self._entity._last_visible or ()):
                entry = self._entity._chunk_meshes.get(key)
                if entry is not None and self._aabb_visible(entry.get('bounds')):
                    for mesh_arr in entry['meshes']:
                        rl.DrawMesh(mesh_arr[0], entry['material'],
                                    self._entity._IDENTITY_MATRIX)
            return
        cache_key = (vis_key, self._entity._terrain_draw_rev)
        if self._entity._terrain_draw_key != cache_key:
            draw = []
            for key in sorted(self._entity._last_visible or ()):
                entry = self._entity._chunk_meshes.get(key)
                if entry is not None and self._aabb_visible(entry.get('bounds')):
                    for mesh_arr in entry['meshes']:
                        draw.append((mesh_arr, entry['material']))
            self._entity._terrain_draw_key = cache_key
            self._entity._terrain_draw_list = draw
        ident = self._entity._IDENTITY_MATRIX
        for mesh_arr, material in self._entity._terrain_draw_list:
            rl.DrawMesh(mesh_arr[0], material, ident)

    def _get_shared_material(self):
        """ """
        if self._entity._shared_material is None:
            img = rl.GenImageColor(1, 1, color(255, 255, 255))
            tex = rl.LoadTextureFromImage(img)
            material = rl.LoadMaterialDefault()
            material.maps[0].texture = tex
            material.maps[0].color.r = 255
            material.maps[0].color.g = 255
            material.maps[0].color.b = 255
            material.maps[0].color.a = 255
            material.maps[0].value = 1.0
            material.shader = self._entity._fog_shader
            self._entity._shared_material = material
            self._entity._shared_image = img
            self._entity._shared_texture = tex
        return self._entity._shared_material

    def _build_chunk_mesh(self, key, geometry, cam_x, cam_z, neighbors):
        """构建（或整体替换）区块网格。

        已有旧网格时先安装新条目、再释放旧 GPU 资源：替换过程原子，
        该区块任何一帧都有网格可画。
        """
        material = self._get_shared_material()
        if geometry is not None and not geometry[0]:
            geometry = None
        if geometry is None:
            # 全无暴露面的区块也记录空网格，避免每帧重复尝试构建。
            old = self._entity._chunk_meshes.get(key)
            self._entity._chunk_meshes[key] = {'meshes': [], 'material': material,
                                       'bounds': None, 'neighbors': neighbors,
                                       'cacheable': True}
            self._entity._terrain_draw_rev += 1
            if old is not None:
                self._free_mesh_buffers(old)
            return
        segments, bounds = geometry

        sentinel = self._entity._index_sentinel
        if sentinel is None:
            sentinel = rl.ffi.new("unsigned short[1]")
            self._entity._index_sentinel = sentinel

        meshes = []
        for positions, colors, indices in segments:
            mesh_arr = rl.ffi.new("struct Mesh[]", 1)
            mesh = mesh_arr[0]
            verts_view = rl.ffi.from_buffer("float[]", positions)
            cols_view = rl.ffi.from_buffer("unsigned char[]", colors)
            idx_view = rl.ffi.from_buffer("unsigned short[]", indices)

            mesh.vertexCount = positions.size // 3
            mesh.triangleCount = indices.size // 3
            mesh.vertices = verts_view
            mesh.normals = rl.ffi.NULL
            mesh.colors = cols_view
            mesh.texcoords = rl.ffi.NULL
            mesh.texcoords2 = rl.ffi.NULL
            mesh.tangents = rl.ffi.NULL
            mesh.indices = idx_view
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
            mesh.indices = sentinel
            meshes.append(mesh_arr)

        old = self._entity._chunk_meshes.get(key)
        self._entity._chunk_meshes[key] = {'meshes': meshes, 'material': material,
                                   'bounds': bounds, 'neighbors': neighbors,
                                   'cacheable': True}
        self._entity._terrain_draw_rev += 1
        if old is not None:
            self._free_mesh_buffers(old)

    def _free_mesh_buffers(self, entry):
        """释放一个网格条目的 GPU 资源（不动 _chunk_meshes 字典）。"""
        for mesh_arr in entry['meshes']:
            mesh_arr[0].indices = rl.ffi.NULL
            rl.UnloadMesh(mesh_arr[0])

    def _unload_chunk_mesh(self, key):
        entry = self._entity._chunk_meshes.pop(key, None)
        if self._entity._built_key is not None and key in self._entity._built_key:
            self._entity._built_key = None
        self._entity._stale_pending.discard(key)
        self._entity._dirty_pending.discard(key)
        if entry:
            self._entity._terrain_draw_rev += 1
            self._free_mesh_buffers(entry)

    def _unload_terrain_mesh(self):
        """ """
        self._entity._built_key = None
        self._entity._terrain_draw_key = None
        self._entity._terrain_draw_list = ()
        self._entity._prop_draw_key = None
        self._entity._prop_draw_list = ()
        self._entity._lru_touch_key = None
        self._entity._stale_pending.clear()
        self._entity._dirty_pending.clear()
        self._entity.paths._unload_path_meshes()
        for key in list(self._entity._chunk_meshes.keys()):
            self._unload_chunk_mesh(key)
        for key in list(self._entity._prop_meshes.keys()):
            self._entity.props._unload_prop_mesh(key)
        if self._entity._shared_material is not None:
            rl.UnloadMaterial(self._entity._shared_material)
            self._entity._shared_material = None
            # 注意：stock raylib 的 UnloadMaterial 只释放材质自带的 shader（此处即
            # _fog_shader，见 _get_shared_material 的 material.shader 赋值）和 maps
            # 数组，并不释放 maps[0] 引用的纹理。因此：
            #   · 纹理不是双重释放——下面的显式 UnloadTexture 是它唯一的一次释放；
            #   · 雾着色器已随 UnloadMaterial 内部 UnloadShader 释放，这里只需把
            #     _fog_shader 置 None，避免 unload()/init_3d() 的守卫再次 UnloadShader
            #     同一 id（二次释放 GPU shader）。绝不能再显式 UnloadShader 一次。
            self._entity._fog_shader = None
        elif self._entity._fog_shader is not None:
            # 兜底：材质未建成但雾着色器已建（异常路径），此时无人释放它，显式卸载。
            rl.UnloadShader(self._entity._fog_shader)
            self._entity._fog_shader = None
        if self._entity._shared_texture is not None:
            rl.UnloadTexture(self._entity._shared_texture)
            self._entity._shared_texture = None
        if self._entity._shared_image is not None:
            rl.UnloadImage(self._entity._shared_image)
            self._entity._shared_image = None
        if self._entity._prop_material is not None:
            rl.UnloadMaterial(self._entity._prop_material)
            self._entity._prop_material = None
        if self._entity._prop_texture is not None:
            rl.UnloadTexture(self._entity._prop_texture)
            self._entity._prop_texture = None
        if self._entity._prop_image is not None:
            rl.UnloadImage(self._entity._prop_image)
            self._entity._prop_image = None
