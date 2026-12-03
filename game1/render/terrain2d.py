"""render/terrain2d.py - Renderer terrain2d 管线（3.5）。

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


class Terrain2D:
    """Renderer terrain2d。"""
    def __init__(self, entity):
        self._entity = entity

    def _get_2d_chunk_colors(self, universe, cx, cz):
        """获取区块的 2D 地表绘制缓存（16 行 run-length 段 + 垂直合并矩形）。"""
        key = (cx, cz)
        entry = self._entity._2d_chunk_colors.get(key)
        if entry is not None:
            self._entity._2d_chunk_colors.move_to_end(key)
            return entry[1]
        rows = self._build_2d_chunk_colors(universe, cx, cz)
        merged = self._merge_rows_vertical(rows)
        self._entity._2d_chunk_colors[key] = (rows, merged)
        if len(self._entity._2d_chunk_colors) > self._entity._2d_chunk_color_cache_max:
            self._entity._2d_chunk_colors.popitem(last=False)
        return merged

    @staticmethod
    def _merge_rows_vertical(rows):
        """把逐行 run 合并成垂直矩形 (lx, lz, w, h, color)。

        2D 地形层颜色恒为 alpha=255（_top_color_lut 第 4 通道恒 255），
        且矩形互不重叠——合并后任一像素仍被同色矩形恰好覆盖一次，
        逐像素结果与逐行绘制一致（不透明矩形与绘制顺序无关）。
        """
        merged = []
        consumed = [set() for _ in rows]  # consumed[lz]: 该行已并入上方矩形的 run 下标
        for lz, runs in enumerate(rows):
            for ri, (start, length, rcolor) in enumerate(runs):
                if ri in consumed[lz]:
                    continue
                h = 1
                if rcolor[3] == 255:
                    while lz + h < len(rows):
                        nxt = rows[lz + h]
                        # 行内 run 起点互不相同，同 (start, length, color) 至多一个
                        for rj, (s2, l2, c2) in enumerate(nxt):
                            if (s2 == start and l2 == length and c2 is rcolor
                                    and rj not in consumed[lz + h]):
                                consumed[lz + h].add(rj)
                                h += 1
                                break
                        else:
                            break
                merged.append((start, lz, length, h, rcolor))
        return merged

    def _build_2d_chunk_colors(self, universe, cx, cz):
        """烘焙一个区块 16x16 的地表顶面色（与原逐格 get_block 逻辑一致）。

        返回 16 行、每行若干 (起始 lx, 长度, 颜色) 段；同色连续格已合并。
        """
        cs = config.CHUNK_SIZE
        chunk = universe.get_chunk(cx, cz)
        size = chunk.size
        height = chunk.height
        blocks = np.frombuffer(chunk.terrain_flat, dtype=np.uint8).reshape(
            size, size, height)
        surface = np.asarray(chunk.surface_height, dtype=np.int64)
        ix = np.arange(size, dtype=np.int64)[:, None]
        iz = np.arange(size, dtype=np.int64)[None, :]

        # 原逻辑：top = get_block(surface)；若为 air 再取 surface-1。
        # surface 可能等于 height（越界），此时 get_block 返回 air。
        top = np.zeros((size, size), dtype=np.uint8)
        ok_top = (surface >= 0) & (surface < height)
        if ok_top.any():
            y_top = np.clip(surface, 0, height - 1)
            top[ok_top] = blocks[ix, iz, y_top][ok_top]
        second = np.zeros((size, size), dtype=np.uint8)
        y2 = surface - 1
        ok_second = (y2 >= 0) & (y2 < height)
        if ok_second.any():
            y2c = np.clip(y2, 0, height - 1)
            second[ok_second] = blocks[ix, iz, y2c][ok_second]
        ids = np.where(top != 0, top, second)

        # #3 深洋柱三路不一致（渲染侧）：chunk.surface_height 对海洋柱存的是
        # 海底高度（floor(altitude)），顶块是海底沙；2D 主视图若直接用它取色，
        # 海洋会画成沙色，与 3D 视图（水块）、小地图（水色）不一致。海洋柱的
        # "视觉表面"应是水面（sea_top 处的水块），故海洋列统一用水色顶面。
        ocean_cols = getattr(chunk, "_ocean_cols", None)
        if ocean_cols is not None and ocean_cols.any():
            ids = np.where(ocean_cols, BLOCK_ID["water"], ids)

        lut = self._entity._top_color_tuples
        # ids 以 [lx, lz] 排列；转成 [lz, lx] 后逐行做 run-length。
        flat_ids = ids.T.ravel().tolist()
        rows = []
        for lz in range(size):
            runs = []
            base = lz * size
            run_color = None
            run_start = 0
            run_len = 0
            for lx in range(size):
                bid = flat_ids[base + lx]
                color = lut[bid] if bid else None
                if color is None:
                    if run_len:
                        runs.append((run_start, run_len, run_color))
                    run_color = None
                    run_len = 0
                elif run_len and color == run_color:
                    run_len += 1
                else:
                    if run_len:
                        runs.append((run_start, run_len, run_color))
                    run_color = color
                    run_start = lx
                    run_len = 1
            if run_len:
                runs.append((run_start, run_len, run_color))
            rows.append(runs)
        return rows

    def _render_terrain_2d(self, camera, universe):
        screen_w = rl.GetScreenWidth()
        screen_h = rl.GetScreenHeight()
        zoom = camera.zoom_2d
        half_w = screen_w / (2 * zoom)
        half_h = screen_h / (2 * zoom)
        # 可见裁剪：限制到 RENDER_DISTANCE 区块范围，防止低 zoom 下遍历数亿格
        max_half = config.RENDER_DISTANCE * config.CHUNK_SIZE
        half_w = min(half_w, max_half)
        half_h = min(half_h, max_half)
        cx = math.floor(camera.pos_2d[0])
        cz = math.floor(camera.pos_2d[2])
        x_min = math.floor(cx - half_w) - 1
        z_min = math.floor(cz - half_h) - 1
        # 右/下缘用 ceil(相机真实中心 + 半宽) 向上取整再 +1，覆盖最右侧/最下侧
        # 像素中心（floor 会少一格 → 屏幕边缘 1 像素天空条，history#BUG-067）
        x_max = math.ceil(camera.pos_2d[0] + half_w) + 1
        z_max = math.ceil(camera.pos_2d[2] + half_h) + 1

        cs = config.CHUNK_SIZE
        draw_rect = rl.DrawRectangleV
        get_merged = self._get_2d_chunk_colors
        c0x = x_min // cs
        c1x = (x_max - 1) // cs
        c0z = z_min // cs
        c1z = (z_max - 1) // cs
        for czc in range(c0z, c1z + 1):
            chunk_z0 = czc * cs
            for cxc in range(c0x, c1x + 1):
                chunk_x0 = cxc * cs
                for lx, lz, w, h, run_color in get_merged(universe, cxc, czc):
                    wx0 = chunk_x0 + lx
                    wz0 = chunk_z0 + lz
                    wx1 = wx0 + w
                    wz1 = wz0 + h
                    # 裁剪到可见窗口（与原先逐行 [x, end) 裁剪覆盖完全一致）
                    if wx1 <= x_min or wx0 >= x_max \
                            or wz1 <= z_min or wz0 >= z_max:
                        continue
                    if wx0 < x_min:
                        wx0 = x_min
                    if wz0 < z_min:
                        wz0 = z_min
                    if wx1 > x_max:
                        wx1 = x_max
                    if wz1 > z_max:
                        wz1 = z_max
                    draw_rect((wx0, wz0),
                              (float(wx1 - wx0), float(wz1 - wz0)), run_color)
