"""render/entities2d.py - Renderer entities2d 管线（3.5）。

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
from sim.power import battery_charge_frac
from sim.logistics import Belt, DXDZ, BRIDGE_LANES
from rl_utils import (begin_camera2d, begin_camera3d, clear_background, color,
                      draw_circle, draw_circle_v, draw_cube, draw_line,
                      draw_rect_v, end_camera2d, end_camera3d)
from log import get_logger
log = get_logger("renderer")
# 共享模块级绘制助手（7.4.1 迁 render/common.py）：
# history#BUG-138 备忘：_enemy_color/_draw_belt_2d/_draw_wire_2d 原为
# renderer.py 模块级函数，render/ 搬入后漏掉引用，2D 敌人/传送带/电线
# 同源 NameError；7.4.1 起由 render.common 供给（render → renderer 清零）。
from render.common import _draw_belt_2d, _draw_wire_2d, _enemy_color


class Entities2D:
    """Renderer entities2d。"""
    def __init__(self, entity):
        self._entity = entity
        # 掉落物批量网格（惰性创建：需要 GL 上下文）
        self._pickup_batch = None

    def _render_pickups_batch_2d(self, camera, entities):
        """掉落物批量网格（正交 Camera3D pass；逐件实现见 _render_pickups_2d）。"""
        if self._pickup_batch is None:
            from render.pickup_batch import PickupBatch2D
            self._pickup_batch = PickupBatch2D(self._entity)
        self._pickup_batch.render(camera, entities)

    def unload_pickup_batch(self):
        """释放掉落物批量网格（Renderer.unload 调用）。"""
        if self._pickup_batch is not None:
            self._pickup_batch.unload()
            self._pickup_batch = None

    @staticmethod
    def _tower_weapon_markers_2d(draw_rect_v, draw_circle_v, tower, pos, y0):
        """2D 挂载武器标记：暗色底条 + 武器本色小点（最多显示 3 个）。"""
        _mounts = getattr(tower, "weapon_mounts", ())
        if not _mounts:
            return
        draw_rect_v((pos[0] - 0.30, y0 - 0.08), (0.60, 0.16),
                    (20, 22, 30, 210))
        for _mi, _m in enumerate(_mounts[:3]):
            _wc = _m["wdef"].color
            draw_circle_v((pos[0] - 0.20 + _mi * 0.20, y0), 0.06,
                          (_wc[0], _wc[1], _wc[2], 255))

    def _render_tower_2d(self, tower):
        """分发单个 2D 塔到对应类别绘制，再按需画血条。"""
        tc = tower.display_color
        pos = (tower.position[0], tower.position[2])
        sc = getattr(tower, "storage_capacity", 0)
        pc = getattr(tower, "processing_capacity", 0)
        _bar_y_2d = None  # history#R2：开采塔足迹放大 → 血条 y 单独计算
        if getattr(tower, "is_mining", False):
            _bar_y_2d = self._render_tower_mining_2d(tower, pos, tc)
        elif sc or pc:
            self._render_tower_storage_2d(tower, pos, tc, sc, pc)
        elif getattr(tower, "is_power", False):
            self._render_tower_power_2d(tower, pos, tc)
        elif getattr(tower, "no_attack", False):
            self._render_tower_battlement_2d(tower, pos, tc)
        else:
            draw_circle_v(pos, 0.3, tc)
        if tower.hp < tower.max_hp:
            self._render_tower_health_bar_2d(tower, pos, _bar_y_2d)

    def _render_tower_mining_2d(self, tower, pos, tc):
        """2D 开采塔：按足迹画占地 + 井口标记 + 深度条 + 挂架，返回血条 y。"""
        _fp = getattr(tower, "footprint", None)
        m, n = (int(_fp[0]), int(_fp[1])) if _fp else (3, 3)
        w2 = m * 0.5
        h2 = n * 0.5
        # history#R2：血条抬到足迹顶边（pos[1]-h2+0.06）之上——原 by=pos[1]-0.5
        # 落进放大后的 3×3 足迹内部、被塔身遮挡。取 pos[1]-h2-0.12：
        # 位于足迹顶边之上、挂载武器标记（pos[1]-h2-0.30~-0.14）之下，
        # 与两者均不重叠（其余塔血条本就在足迹上方，口径一致）。
        _bar_y_2d = pos[1] - h2 - 0.12
        draw_rect_v((pos[0] - w2 + 0.06, pos[1] - h2 + 0.06),
                    (w2 * 2 - 0.12, h2 * 2 - 0.12), tc)
        # 中央井口标记（同 3D 顶盖凹洞语义）
        draw_rect_v((pos[0] - 0.14, pos[1] - 0.14), (0.28, 0.28),
                    (30, 30, 34, 255))
        # 开采深度条：底部着色条高度 ∝ 当前进度（与 3D 深度条同口径）
        _frac, _mr = self._entity.entities3d._mining_depth_frac(tower, pos)
        if _frac > 0.0:
            fh = max(0.06, (h2 * 2 - 0.2) * _frac)
            draw_rect_v((pos[0] - w2 + 0.12, pos[1] + h2 - 0.12 - fh),
                        (w2 * 2 - 0.24, fh), (120, 200, 255, 220))
        # 挂载武器标记（放足迹上方）
        _mounts = getattr(tower, "weapon_mounts", ())
        if _mounts:
            draw_rect_v((pos[0] - 0.30, pos[1] - h2 - 0.30), (0.60, 0.16),
                        (20, 22, 30, 210))
            for _mi, _m in enumerate(_mounts[:3]):
                _wc = _m["wdef"].color
                draw_circle_v((pos[0] - 0.20 + _mi * 0.20,
                               pos[1] - h2 - 0.22), 0.06,
                              (_wc[0], _wc[1], _wc[2], 255))
        return _bar_y_2d

    def _render_tower_storage_2d(self, tower, pos, tc, sc, pc):
        """2D 仓储/加工塔：小方块 + 占用比填充条 + 学识标记 + 挂架。"""
        cap = sc or pc
        used = tower.storage_used() if sc else tower.processing_used()
        w = 0.38
        draw_rect_v((pos[0] - w, pos[1] - w), (w * 2, w * 2), tc)
        ratio = used / cap
        if ratio > 0.0:
            fh = (w * 2 - 0.1) * ratio
            fc = self._entity.entities3d._capacity_bar_color(ratio)
            draw_rect_v((pos[0] - w + 0.05, pos[1] + w - 0.05 - fh),
                        (w * 2 - 0.1, fh), fc)
        # 研究塔：顶心亮点标记（与仓储/加工塔区分）
        if getattr(tower, "is_research", False):
            draw_rect_v((pos[0] - 0.08, pos[1] - 0.08), (0.16, 0.16),
                        (230, 210, 255, 255))
        # 挂载武器标记（与城墙一致）
        self._tower_weapon_markers_2d(draw_rect_v, draw_circle_v, tower, pos,
                                      pos[1] - 0.62)

    def _render_tower_power_2d(self, tower, pos, tc):
        """2D 电力塔：方块 + 电池储能条/电站发电标记。"""
        w = 0.45
        draw_rect_v((pos[0] - w, pos[1] - w), (w * 2, w * 2), tc)
        _pk = getattr(tower, "power_kind", "")
        if _pk == "battery":
            frac = battery_charge_frac(getattr(tower, "charge_j", 0.0),
                                       getattr(tower, "cell_energy_j", 1.0))
            if frac >= 0.75:
                _fc = (110, 220, 120, 255)
            elif frac >= 0.35:
                _fc = (255, 200, 100, 255)
            else:
                _fc = (255, 120, 100, 255)
            fh = (w * 2 - 0.08) * frac
            draw_rect_v((pos[0] - w + 0.04, pos[1] + w - 0.04 - fh),
                        (w * 2 - 0.08, fh), _fc)
        else:
            if float(getattr(tower, "generation_w", 0.0)) > 0:
                draw_circle_v((pos[0], pos[1]), 0.12, (150, 255, 170, 255))

    def _render_tower_battlement_2d(self, tower, pos, tc):
        """2D 防御塔（城墙）：方块 + 挂载武器标记。"""
        w = 0.45
        draw_rect_v((pos[0] - w, pos[1] - w), (w * 2, w * 2), tc)
        # 挂载武器标记：方块上方一条暗色底 + 武器本色小点，可数槽位
        self._tower_weapon_markers_2d(draw_rect_v, draw_circle_v, tower, pos,
                                      pos[1] - 0.62)

    def _render_tower_health_bar_2d(self, tower, pos, _bar_y_2d):
        """2D 塔体血条（受损时显示）。开采塔用足迹顶边之上的 y，其余 pos-0.5。"""
        hp_ratio = max(0.0, tower.hp / tower.max_hp)
        bw = 0.6
        by = _bar_y_2d if _bar_y_2d is not None else pos[1] - 0.5
        draw_rect_v((pos[0] - bw / 2, by), (bw, 0.08), (80, 30, 30, 255))
        draw_rect_v((pos[0] - bw / 2, by), (bw * hp_ratio, 0.08),
                    (60, 180, 80, 255))

    def _render_base_2d(self, universe, camera):
        """ """
        bx = universe.base_x + 0.5
        bz = universe.base_z + 0.5
        # 主基地外圈（2.2 注释改写时被误删，恢复）
        draw_circle_v((bx, bz), 1.2, (180, 160, 140, 255))
        # 内圈
        draw_circle_v((bx, bz), 0.8, (140, 120, 100, 255))
        # 发光标记
        glow_r = 1.5 + math.sin(self._entity.frame_count * 0.08) * 0.2
        draw_circle_v((bx, bz), glow_r, (100, 200, 100, 60))

    def _render_entities_2d(self, entities, skip_pickups=False):
        """2D 实体绘制入口：按类别分发（塔/带/线/敌人/弹体/掉落）。

        skip_pickups=True 时跳过逐件掉落物绘制，由 renderer 在 Camera2D
        批次之后用 PickupBatch2D 一次画完（顺序仍保持在敌人/弹体之后）。
        """
        self._render_towers_2d(entities)
        self._render_belts_2d(entities)
        self._render_wires_2d(entities)
        self._render_enemies_2d(entities)
        self._render_projectiles_2d(entities)
        if not skip_pickups:
            self._render_pickups_2d(entities)

    def _render_towers_2d(self, entities):
        """2D 塔分类绘制分发（开采/仓储/电力/城墙/攻击）+ 受损血条。"""
        for tower in entities.get("towers", []):
            self._render_tower_2d(tower)

    @staticmethod
    def _render_belts_2d(entities):
        """2D 传送带（物流）：扁色块 + 方向箭头 + 带内货物小点。"""
        _mc = MATERIAL_COLORS.get
        for belt in entities.get("belts", []):
            _draw_belt_2d(belt, _mc, gamedata.BELT_COLORS)

    @staticmethod
    def _render_wires_2d(entities):
        """2D 电线（输电）：沿连接方向的分支条，跳闸变红。"""
        wire_list = entities.get("wires", [])
        if wire_list:
            wire_conn = {w.cell for w in wire_list}
            for _t in entities.get("towers", []):
                if getattr(_t, "is_power", False):
                    wire_conn.add((int(_t.position[0]), int(_t.position[2])))
            for wire in wire_list:
                _draw_wire_2d(wire, wire_conn)

    @staticmethod
    def _render_enemies_2d(entities):
        """2D 敌人：圆点本体（按类型染色）+ 头顶/脚下血条。"""
        # history#RD3-04：敌人血条沿用塔条配色语义（绿=健康、暗红底），
        # 与 _render_tower_health_bar_2d 的 (80,30,30) 底 / (60,180,80) 填充一致；
        # 原亮红(200,50,50)填于暗红底对比低、且与"绿=健康"语义冲突。
        health_bg_color = (80, 30, 30, 255)
        health_color = (60, 180, 80, 255)
        scout_color = (100, 150, 255, 255)
        ecget = gamedata.ENEMY_COLORS.get
        enemy_fb = (200, 50, 50)
        ecol_cache = {}
        eget = ecol_cache.get
        for enemy in entities.get("enemies", []):
            # history#RD3-01：health≤0 的敌人（清理循环漏网的残骸）跳过绘制，
            # 否则 hp_ratio 为负 → 血条负宽反向坏条（弹体循环同款 active 守卫）。
            if enemy.health <= 0:
                continue
            ec = _enemy_color(ecol_cache, eget, enemy, ecget, enemy_fb,
                              scout_color)
            epos = enemy.position
            draw_circle_v((epos[0], epos[2]), enemy.width_m * 0.5, ec)
            bar_x = epos[0] - 0.3
            bar_y = epos[2] - 0.4
            draw_rect_v((bar_x, bar_y), (0.6, 0.1), health_bg_color)
            # history#RD3-01：hp_ratio clamp 到 [0,1]（与塔条 max(0.0,...) 同口径）。
            hp_ratio = max(0.0, min(1.0, enemy.health / enemy.max_health))
            draw_rect_v((bar_x, bar_y), (0.6 * hp_ratio, 0.1), health_color)

    @staticmethod
    def _render_projectiles_2d(entities):
        """2D 弹体：仅绘制激活中的弹体小圆点。"""
        for proj in entities.get("projectiles", []):
            if proj.active:
                draw_circle_v((proj.position[0], proj.position[2]), 0.1,
                              (255, 255, 100, 255))

    @staticmethod
    def _render_pickups_2d(entities):
        """2D 掉落物：内圈实体色点 + 外圈淡色光环。"""
        for pickup in entities.get("pickups", []):
            if not pickup.active:
                continue
            px, pz = pickup.position[0], pickup.position[2]
            if pickup.item_type == "material":
                c = MATERIAL_COLORS.get(pickup.item_name, (255, 255, 255))
            elif pickup.item_type == "weapon":
                wdef = WEAPON_TYPES.get(pickup.item_name)
                c = wdef.color if wdef else (255, 255, 255)
            else:
                c = (255, 255, 255)
            draw_circle_v((px, pz), 0.15, (*c, 255))
            draw_circle_v((px, pz), 0.25, (*c, 80))

    def _render_spawners_2d(self, universe, entities):
        """刷怪点 2D 标记。"""
        spawners = entities.get("spawners", [])
        if not spawners:
            return
        mode_colors = {
            "dormant": (120, 120, 120, 200),
            "scouting": (255, 220, 0, 200),
            "active": (255, 50, 50, 200),
        }
        for rt, sp in spawners:
            cx, cz = sp.x + 0.5, sp.z + 0.5
            c = mode_colors.get(rt.mode, (120, 120, 120, 200))
            draw_circle_v((cx, cz), 0.4, c)
            if rt.mode == "active":
                draw_circle_v((cx, cz), 0.6, (*c[:3], 60))
