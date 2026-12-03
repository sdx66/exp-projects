"""render/effects.py - Renderer effects 管线（3.5）。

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


class EffectsRender:
    """Renderer effects。"""
    def __init__(self, entity):
        self._entity = entity

    def _tint_rgb(self, rgb):
        """实体颜色 × 昼夜全局色调（白天恒等 → 原元组直返，零开销）。

        rgb 3/4 元组；alpha 不受色调影响。"""
        t = self._entity._day_tint
        if t == (1.0, 1.0, 1.0):
            return rgb
        r = min(255, int(rgb[0] * t[0]))
        g = min(255, int(rgb[1] * t[1]))
        b = min(255, int(rgb[2] * t[2]))
        if len(rgb) > 3:
            return (r, g, b) + tuple(rgb[3:])
        return (r, g, b)

    def _tinted_cube(self):
        """带昼夜色调的 DrawCube 包装；白天恒等时直接返回原函数（零开销）。"""
        if self._entity._day_tint == (1.0, 1.0, 1.0):
            return rl.DrawCube
        tint = self._entity._day_tint
        tr, tg, tb = tint

        def _draw(pos, w, h, d, c):
            rl.DrawCube(pos, w, h, d,
                        (min(255, int(c[0] * tr)), min(255, int(c[1] * tg)),
                         min(255, int(c[2] * tb)),
                         c[3] if len(c) > 3 else 255))
        return _draw

    def _fog_range(self, camera):
        """按相机距离计算当前雾近/远。

        基准：默认相机距离（CAMERA_DISTANCE_DEFAULT）下雾 = FOG_NEAR/FOG_FAR
        （保持原有观感）；拉远时随距离等比放大，封顶 CAMERA_VIEW_DISTANCE_MAX，
        保证雾距始终不超过地形加载半径（无露边）。
        """
        d = camera.distance
        far = config.FOG_FAR * max(1.0, d / config.CAMERA_DISTANCE_DEFAULT)
        far = min(far, config.CAMERA_VIEW_DISTANCE_MAX)
        near = config.FOG_NEAR * (far / config.FOG_FAR)
        return near, far

    def _render_weather(self, camera, universe):
        weather = universe.weather
        if weather.is_raining and weather.intensity > 0:
            self._render_rain(camera, universe,
                              int(weather.intensity * config.RAIN_PARTICLE_COUNT))
        elif weather.is_snowing and weather.intensity > 0:
            # history#R5：雪量随 intensity 缩放（此前雪无强度掷骰，粒子恒满额）
            self._render_snow(camera, universe,
                              int(weather.intensity * config.SNOW_PARTICLE_COUNT))

    def _render_rain(self, camera, universe, count):
        # history#BUG-140：粒子颜色同样乘昼夜色调（默认 shader 无 tint；
        # 雨天/雪天夜晚不再亮白刺眼，与地形/实体同一口径）。
        tint = self._entity._day_tint
        rain_color = (min(255, int(150 * tint[0])), min(255, int(180 * tint[1])),
                      min(255, int(220 * tint[2])), 76)
        if camera.is_3d():
            base_x, base_z = camera.target[0], camera.target[2]
            wind_dx = math.cos(universe.weather.wind_direction) * universe.weather.wind_strength
            wind_dz = math.sin(universe.weather.wind_direction) * universe.weather.wind_strength
            for i in range(count // 4):
                x = base_x + (i % 11 - 5) * 1.2 + wind_dx
                # 3D 世界 +y 向上，帧数项取负使粒子随时间下落（history#BUG-068）。
                # 高度带必须相对相机焦点（地表）而非绝对世界高度：陆地表典型
                # 数百格高，旧的绝对带 [5,20) 使粒子埋在焦点正下方实心地形内
                # （history#R2-history#D2）。以 camera.target[1]=地表+1 为基准向上铺 15 格。
                y = (camera.target[1] + 4.0
                     + ((i * 7.3 - self._entity.frame_count * 0.7) % 15 + 15) % 15)
                z = base_z + ((i * 3 + 2) % 11 - 5) * 1.2 + wind_dz
                draw_cube((x, y, z), 0.02, 0.5, 0.02, rain_color)
        else:
            for i in range(count // 2):
                sx = (i * 17 + self._entity.frame_count * 3) % rl.GetScreenWidth()
                sy = (i * 13 + self._entity.frame_count * 8) % rl.GetScreenHeight()
                draw_line(sx, sy, sx - 2, sy + 10, rain_color)

    def _render_snow(self, camera, universe, count):
        # history#BUG-140：粒子颜色同样乘昼夜色调（见 _render_rain 说明）。
        tint = self._entity._day_tint
        snow_color = (min(255, int(240 * tint[0])), min(255, int(245 * tint[1])),
                      min(255, int(255 * tint[2])), 128)
        if camera.is_3d():
            base_x, base_z = camera.target[0], camera.target[2]
            wind_dx = math.cos(universe.weather.wind_direction) * universe.weather.wind_strength
            wind_dz = math.sin(universe.weather.wind_direction) * universe.weather.wind_strength
            for i in range(count // 4):
                x = base_x + (i % 7 - 3) * 2.0 + wind_dx * 0.8
                # 3D 世界 +y 向上，帧数项取负使雪花随时间下落（history#BUG-068）。
                # 高度带相对相机焦点（地表，见 _render_rain 的 history#R2-history#D2 说明）。
                y = (camera.target[1] + 4.0
                     + ((i * 5.9 - self._entity.frame_count * 0.4) % 15 + 15) % 15)
                z = base_z + ((i * 3 + 2) % 7 - 3) * 2.0 + wind_dz * 0.8
                draw_cube((x, y, z), 0.1, 0.1, 0.1, snow_color)
        else:
            for i in range(count // 2):
                sx = (i * 23 + self._entity.frame_count * 2) % rl.GetScreenWidth()
                sy = (i * 11 + self._entity.frame_count * 5) % rl.GetScreenHeight()
                draw_circle(sx, sy, 2, snow_color)
