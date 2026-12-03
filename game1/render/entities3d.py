"""render/entities3d.py - Renderer entities3d 管线（3.5）。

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
# history#BUG-138 备忘：_enemy_color/_enemy_bar_geometry/_draw_belt_3d/
# _draw_wire_3d 原为 renderer.py 模块级函数，render/ 搬入后漏掉引用，3D
# 敌人首帧 NameError；7.4.1 起由 render.common 供给（render → renderer 清零）。
from render.common import (_draw_belt_3d, _draw_wire_3d, _enemy_color,
                           _enemy_bar_geometry)


class Entities3D:
    """Renderer entities3d。"""
    def __init__(self, entity):
        self._entity = entity
        # 掉落物批量网格（惰性创建：构造需要 GL 上下文，测试可无窗口导入）
        self._pickup_batch = None

    @staticmethod
    def _tower_lid_color(tower, tc, attr, off):
        """塔顶盖颜色（3.3：经 Tower.display_palette 派生，渲染只读）。

        颜色只依赖塔本色 tc；不再把 _mining_lid_color 等缓存反写到塔实例
        （消除渲染对实体私有字段的写耦合）。7.6.7 自 renderer.py 迁入。
        """
        return tower.display_palette(tc)[attr]

    def _get_entity_color(self, palette, key, fallback):
        cache = self._entity._entity_color_cache
        color = cache.get(key)
        if color is None:
            color = (*palette.get(key, fallback), 255)
            cache[key] = color
        return color

    @staticmethod
    def _mining_depth_frac(tower, pos):
        """开采深度进度 0..1（相对 mine_range）；3D/2D 共用同一口径。"""
        _mr = float(getattr(tower.type_def, "mining_attr", lambda k, d=0: d)(
            "mine_range", 24) or 24)
        _depths = []
        for (_x, _z), _col in getattr(tower, "mine_shaft", {}).items():
            _st = tower.mine_start_surface.get((_x, _z))
            if _st is None:
                continue
            _depths.append(max(0.0, _st - (_col["front"] if _col["front"] is not None else _st)))
        return min(1.0, (max(_depths) / _mr) if _depths else 0.0), _mr

    @staticmethod
    def _tower_weapon_markers_3d(draw, tower, pos, y0, x_off, scale=1.0):
        """3D 挂载武器标记：每把武器在其本色小方块上凸出，便于数槽位。

        y0 为首个标记的中心 y，x_off 为基准横向偏移（负=朝 -x），scale 缩放
        横向偏移与纵向步距（开采塔随足迹放大）。
        """
        for _mi, _m in enumerate(getattr(tower, "weapon_mounts", ())):
            _wc = _m["wdef"].color
            draw((pos[0] + x_off * scale, y0 + _mi * 0.26 * scale, pos[2]),
                 0.12, 0.14, 0.30, (_wc[0], _wc[1], _wc[2], 255))

    def _render_tower_3d(self, draw, tower):
        """分发单个 3D 塔到对应类别绘制，再按需画血条。"""
        tc = tower.display_color
        pos = tower.position
        # 塔身主箱体几何与放置预览/拆除高亮共享（TowerType.body_dims），
        # 改造型只改那一处，避免预览与实塔错位
        sc = getattr(tower, "storage_capacity", 0)
        pc = getattr(tower, "processing_capacity", 0)
        if getattr(tower, "is_mining", False):
            bw, bh, bd, by = tower.type_def.body_dims(tower.footprint)
        else:
            bw, bh, bd, by = tower.type_def.body_dims()
        # 开采塔须先于仓储/加工判定：开采塔 storage_capacity=40，否则永远
        # 落进仓储分支（history#BUG-102）。
        if getattr(tower, "is_mining", False):
            self._render_tower_mining_3d(draw, tower, pos, tc, bw, bh, bd, by)
        elif sc or pc:
            self._render_tower_storage_3d(draw, tower, pos, tc, bw, bh, bd, by,
                                          sc, pc)
        elif getattr(tower, "is_power", False):
            self._render_tower_power_3d(draw, tower, pos, tc, bw, bh, bd, by)
        elif getattr(tower, "no_attack", False):
            self._render_tower_battlement_3d(draw, tower, pos, tc, bw, bh, bd,
                                             by)
        else:
            draw((pos[0], pos[1] + by, pos[2]), bw, bh, bd, tc)
        if tower.hp < tower.max_hp:
            self._render_tower_health_bar_3d(draw, tower, pos)

    def _render_tower_mining_3d(self, draw, tower, pos, tc, bw, bh, bd, by):
        """3D 开采塔：足迹平台 + 顶盖 + 中央井架 + 竖井井口 + 深度条 + 挂架。"""
        draw((pos[0], pos[1] + by, pos[2]), bw, bh, bd, tc)
        # 塔身顶面 y 与半宽/半深（随足迹缩放，井口/深度条/挂架据此定位，
        # 否则按 1x1 写死的偏移会落进塔身立方内被遮挡——history#BUG-064）
        _top = pos[1] + by + bh / 2
        _hw = bw / 2
        _hd = bd / 2
        # 顶盖亮一号色（中心井架）
        lid_y = by + bh / 2 + 0.06
        lc = self._tower_lid_color(tower, tc, "_mining_lid_color", (35, 35, 35))
        draw((pos[0], pos[1] + lid_y, pos[2]), 0.5, 0.5, 0.5, lc)
        # 井架柱（四角 + 中柱），示意"竖井向下采"
        for dx, dz in ((-0.35, -0.35), (0.35, -0.35), (-0.35, 0.35), (0.35, 0.35)):
            draw((pos[0] + dx, pos[1] + 1.4, pos[2] + dz), 0.08, 1.2, 0.08,
                 (min(255, tc[0] + 60), min(255, tc[1] + 60),
                  min(255, tc[2] + 60), 255))
        # 竖井井口：顶面中央凹洞示意（抬到塔身顶面，尺寸随足迹缩放）
        _mw = max(0.6, bw * 0.35)
        _md = max(0.6, bd * 0.35)
        draw((pos[0], _top + 0.03, pos[2]), _mw, 0.06, _md, (30, 30, 34, 255))
        # 开采深度条：塔角细柱，高度 ∝ 当前开采进度（相对 mine_range）
        _frac, _mr = self._mining_depth_frac(tower, pos)
        if _frac > 0.0:
            h = max(0.08, 0.9 * _frac)
            # 深度条立在塔身顶面之上（底面 = _top），角点偏移随足迹缩放
            draw((pos[0] + _hw * 0.8, _top + h * 0.5, pos[2] + _hd * 0.8),
                 0.1, h, 0.1, (120, 200, 255, 255))
        # 挂载武器标记：抬到塔身顶面上方，横向偏移随足迹缩放
        self._tower_weapon_markers_3d(draw, tower, pos, _top + 0.18,
                                      -_hw * 0.8, 1.0)

    def _render_tower_storage_3d(self, draw, tower, pos, tc, bw, bh, bd, by,
                                 sc, pc):
        """3D 仓储/加工塔：矮木箱 + 顶盖 + 学识标记 + 容量/在制进度竖条 + 挂架。"""
        cap = sc or pc
        used = tower.storage_used() if sc else tower.processing_used()
        draw((pos[0], pos[1] + by, pos[2]), bw, bh, bd, tc)
        # 顶盖亮一号色；顶盖贴在塔身顶面（body_dims 中 by 为中心抬升、bh 为
        # 塔身高 → 顶面 = by + bh/2）
        lid_y = by + bh / 2 + 0.06
        lc = self._tower_lid_color(tower, tc, "_storage_lid_color", (35, 35, 35))
        draw((pos[0], pos[1] + lid_y, pos[2]), 0.7, 0.12, 0.7, lc)
        # 研究塔：顶部"学识"亮点 + 侧边学识等级柱
        if getattr(tower, "is_research", False):
            rc = self._tower_lid_color(tower, tc, "_research_gem_color",
                                       (70, 60, 65))
            draw((pos[0], pos[1] + lid_y + 0.30, pos[2]), 0.28, 0.28, 0.28, rc)
            # 学识等级柱：高度 ∝ 当前学识属性（Lv1 短柱 → Lv3 高柱）
            attr = tower.research_attribute()
            # history#RD3-03：int() 归一（research_attribute 理应返回 int，防御
            # 浮点/None 回退）+ 显示上限 10（当前口径上限 Lv3×2+1=5，cap 仅作
            # 大整型/异常配置的兜底，避免每帧大量绘制）。
            pips = max(1, min(int(attr or 0), 10))
            pip_h = 0.10
            base_y = pos[1] + 0.12
            for i in range(pips):
                draw((pos[0] - 0.45, base_y + i * (pip_h + 0.04), pos[2] - 0.45),
                     0.08, pip_h, 0.08, (200, 180, 255, 255))
        # 容量竖条：塔角细柱，高度 ∝ 已用空间（绿→黄→红按占用比）
        ratio = used / cap
        if ratio > 0.0:
            h = max(0.08, 0.9 * ratio)
            fc = self._capacity_bar_color(ratio)
            draw((pos[0] + 0.45, pos[1] + 0.15 + h * 0.5, pos[2] + 0.45),
                 0.1, h, 0.1, fc)
        # 加工塔在制进度竖条：另一侧塔角细柱，高度 ∝ 最近任务进度
        if pc and tower.process_jobs:
            rkey, elapsed = max(tower.process_jobs.items(), key=lambda kv: kv[1])
            dur = tower.process_duration(rkey)
            pr = min(1.0, elapsed / dur) if dur > 0 else 1.0
            h = max(0.08, 0.9 * pr)
            draw((pos[0] - 0.45, pos[1] + 0.15 + h * 0.5, pos[2] + 0.45),
                 0.1, h, 0.1, (255, 190, 90, 255))
        # 挂载武器标记（与城墙一致，位置适配矮箱）
        self._tower_weapon_markers_3d(draw, tower, pos, pos[1] + 0.9, -0.36)

    def _render_tower_power_3d(self, draw, tower, pos, tc, bw, bh, bd, by):
        """3D 电力塔（电站/电池）：本体 + 彩色顶盖 + 储能条/出力指示。"""
        draw((pos[0], pos[1] + by, pos[2]), bw, bh, bd, tc)
        _pk = getattr(tower, "power_kind", "")
        _lid_y = by + bh / 2 + 0.05
        if _pk == "battery":
            # 储能条（绿→黄→红）
            frac = battery_charge_frac(getattr(tower, "charge_j", 0.0),
                                       getattr(tower, "cell_energy_j", 1.0))
            _fc = self._capacity_bar_color(frac)
            h = max(0.10, 0.85 * frac) if frac > 0 else 0.05
            draw((pos[0] + 0.42, pos[1] + 0.12 + h * 0.5, pos[2] + 0.42),
                 0.10, h, 0.10, _fc)
            # 顶盖略暗（电池深色外壳）
            draw((pos[0], pos[1] + _lid_y, pos[2]), 0.62, 0.10, 0.62,
                 (70, 90, 70, 255))
        else:
            # 电站：顶盖亮色 + 出力时顶部指示灯
            _g = float(getattr(tower, "generation_w", 0.0))
            _glow = (min(255, int(90 + _g * 0.4)), 255, 140, 255) if _g > 0 \
                else (120, 130, 140, 255)
            draw((pos[0], pos[1] + _lid_y, pos[2]), 0.62, 0.10, 0.62, _glow)
            # 燃料缺省/欠载提示点
            if not _g and getattr(tower, "fuel_types", None):
                draw((pos[0], pos[1] + _lid_y + 0.28, pos[2]),
                     0.16, 0.16, 0.16, (255, 150, 80, 255))

    def _render_tower_battlement_3d(self, draw, tower, pos, tc, bw, bh, bd, by):
        """3D 防御塔（城墙）：本体更高更粗 + 顶端垛口 + 挂载武器标记。"""
        draw((pos[0], pos[1] + by, pos[2]), bw, bh, bd, tc)
        # 顶端垛口示意（垛口色按塔缓存：颜色只依赖塔本色）
        bc = self._tower_lid_color(tower, tc, "_battlement_color", (30, 30, 30))
        draw((pos[0], pos[1] + 2.3, pos[2]), 0.6, 0.2, 0.6, bc)
        # 挂载武器标记：每把武器在其本色小方块上凸出，便于数槽位
        self._tower_weapon_markers_3d(draw, tower, pos, pos[1] + 1.0, -0.36)

    def _render_tower_health_bar_3d(self, draw, tower, pos):
        """3D 塔体血条（受损时显示）；各类塔血条 y 取各自塔体实际顶面。"""
        bar_w = 0.7
        bar_h = 0.08
        # 开采塔须先于仓储/加工判定：开采塔 storage_capacity=40，
        # 否则永远落进仓储分支、血条埋进塔身（history#BUG-102）。
        if getattr(tower, "is_mining", False):
            # 开采塔血条抬到顶盖之上（history#R2-history#D3）：顶盖（0.5³）从顶面延伸到
            # 顶面+0.31，半宽 0.25 盖住 0.7 宽血条的中段 71%。
            # bar_y = 顶面（by+bh/2）+ 顶盖厚 0.31 + 0.18。
            _b = tower.type_def.body_dims(tower.footprint)
            bar_y = pos[1] + _b[3] + _b[1] / 2 + 0.31 + 0.18
        elif getattr(tower, "storage_capacity", 0) \
                or getattr(tower, "processing_capacity", 0):
            if getattr(tower, "is_research", False):
                # 研究塔血条抬到塔身顶面上方（history#R4-K5：原把 y_off 与体高重复
                # 累加，悬浮约 0.8 格；与开采/电力塔一致取顶面+0.18）。
                _b = tower.type_def.body_dims(tower.footprint)
                bar_y = pos[1] + _b[3] + _b[1] / 2 + 0.18
            else:
                bar_y = pos[1] + 1.35
        elif getattr(tower, "no_attack", False):
            bar_y = self._fortified_bar_y_3d(tower, pos)
        else:
            # 攻击塔（非电力、非开采/仓储/加工）：按塔体实际顶面算血条 y，
            # 顶面 = y_off([3]) + 体高([1])/2（history#BUG-101 公式放错分支，RD2）。
            _b = tower.type_def.body_dims(tower.footprint)
            bar_y = pos[1] + _b[3] + _b[1] / 2 + 0.18
        draw((pos[0], bar_y, pos[2]), bar_w, bar_h, 0.05, (80, 30, 30, 255))
        hp_ratio = max(0.0, tower.hp / tower.max_hp)
        draw((pos[0] - bar_w * (1.0 - hp_ratio) * 0.5, bar_y, pos[2]),
             bar_w * hp_ratio, bar_h, 0.05, (60, 180, 80, 255))

    def _fortified_bar_y_3d(self, tower, pos):
        """城墙/电力塔（no_attack）3D 血条 y：按实际顶面，攻击塔公式统一。"""
        if getattr(tower, "is_power", False):
            # 电力塔（电站/电池）血条按塔体实际顶面（y_off([3])+体高([1])/2）
            # +0.18（BUG history#H13-history#F1：原固定 2.5 在顶面仅 1.2 时浮空约 1.3 格）。
            _b = tower.type_def.body_dims(tower.footprint)
            return pos[1] + _b[3] + _b[1] / 2 + 0.18
        # 城墙/防御塔（no_attack 非 power，顶面 2.2）保持 2.5 合理。
        return pos[1] + 2.5

    @staticmethod
    def _capacity_bar_color(ratio):
        """占用/储能比 → 竖条颜色（绿→黄→红）；3D/2D 共用同一配色。"""
        if ratio >= 1.0:
            return (255, 120, 100, 255)
        if ratio >= 0.75:
            return (255, 200, 100, 255)
        return (120, 220, 120, 255)

    def _render_base_3d(self, universe, camera):
        """ """
        draw_cube = self._entity.effects._tinted_cube()  # history#R4 昼夜：大本营统一乘全局色调
        bx = universe.base_x + 0.5
        bz = universe.base_z + 0.5
        # 锚点必须用纯生成高度：get_surface_height 会读 chunk.surface_height，
        # 而该数组被敌人挖掘（dig_front_block/mark_passage）改写——敌人挖穿
        # 基地列时 base_y 骤降，整个大本营会沉进台地里"消失"（种子 3091 实证）。
        # _surface_height_pure = 纯噪声+基地平整，与 chunk 生成值一致且免疫 override。
        # 返回地表方块的 y 索引，+1 才是方块顶面（世界坐标基准）
        base_y = universe.surface_height(universe.base_x, universe.base_z) + 1

        # 主塔身（2.2 那次注释改写时连代码一起被删，导致塔身"看不到了"，在此恢复）
        draw_cube((bx, base_y + 2.0, bz), 2.0, 4.0, 2.0, (180, 160, 140, 255))
        # Base platform
        draw_cube((bx, base_y + 4.5, bz), 2.4, 0.4, 2.4, (140, 120, 100, 255))
        # Flag pole
        flag_offset = math.sin(self._entity.frame_count * 0.15) * 0.1
        draw_cube((bx + 0.5, base_y + 5.5, bz + flag_offset), 0.3, 1.2, 0.05, (220, 50, 50, 255))
        # Corner pillars
        for dx in (-1.5, 1.5):
            for dz in (-1.5, 1.5):
                draw_cube((bx + dx, base_y + 0.5, bz + dz), 0.5, 1.0, 0.5, (120, 100, 80, 255))
        # Gate
        draw_cube((bx, base_y + 0.75, bz - 1.5), 1.0, 1.5, 0.1, (80, 60, 40, 255))

        # Glow effect
        glow_y = base_y + 0.1 + math.sin(self._entity.frame_count * 0.08) * 0.05
        draw_cube((bx, glow_y, bz), 3.0, 0.1, 3.0, (100, 200, 100, 60))

    def _render_entities_3d(self, entities):
        """ """
        draw = self._entity.effects._tinted_cube()  # history#R4 昼夜：实体统一乘全局色调
        # history#RD3-04：敌人血条沿用塔条配色语义（绿=健康、暗红底），与
        # _render_tower_health_bar_3d 的 (80,30,30) 底 / (60,180,80) 填充一致；
        # 原亮红(200,50,50)填于暗红底对比低、且与"绿=健康"语义冲突。
        health_color = (60, 180, 80, 255)
        health_bg_color = (80, 30, 30, 255)
        projectile_color = (255, 255, 100, 255)
        self._render_towers_3d(draw, entities)
        self._render_belts_3d(draw, entities)
        self._render_wires_3d(draw, entities)
        self._render_enemies_3d(draw, entities, health_bg_color, health_color)
        self._render_projectiles_3d(draw, entities, projectile_color)

    def _render_towers_3d(self, draw, entities):
        """3D 塔分类绘制分发（开采/仓储/电力/城墙/攻击）。"""
        for tower in entities.get("towers", ()):
            self._render_tower_3d(draw, tower)

    @staticmethod
    def _render_belts_3d(draw, entities):
        """3D 传送带（物流）：低扁盒 + 方向箭头 + 带内货物小方块。"""
        mat_color = MATERIAL_COLORS.get
        for belt in entities.get("belts", ()):
            _draw_belt_3d(draw, belt, mat_color, gamedata.BELT_COLORS)

    @staticmethod
    def _render_wires_3d(draw, entities):
        """3D 电线（输电）：沿连接方向的细扁条，按电流亮度/跳闸红。"""
        wire_list = entities.get("wires", ())
        if wire_list:
            # 连接格集合 = 全部电线格 + 电站/电池格（线头贴到建筑边）
            wire_conn = {w.cell for w in wire_list}
            for _t in entities.get("towers", ()):
                if getattr(_t, "is_power", False):
                    wire_conn.add((int(_t.position[0]), int(_t.position[2])))
            for wire in wire_list:
                _draw_wire_3d(draw, wire, wire_conn)

    def _render_enemies_3d(self, draw, entities, health_bg_color, health_color):
        """3D 敌人：按 body 段盒宽/身高绘制立方 + 头顶血条。"""
        enemy_colors = gamedata.ENEMY_COLORS
        ecget = enemy_colors.get
        enemy_fb = (200, 50, 50)
        scout_color = (100, 150, 255, 255)
        # 敌人本色 4 元组按类型缓存（原每敌每帧重建 (*c, 255)）
        ecol_cache = {}
        eget = ecol_cache.get
        for enemy in entities.get("enemies", ()):
            # history#RD3-01：health≤0 的敌人（清理循环漏网的残骸）跳过绘制，
            # 否则 hp_ratio 为负 → 血条负宽反向坏条（弹体循环同款 active 守卫）。
            if enemy.health <= 0:
                continue
            ec = _enemy_color(ecol_cache, eget, enemy, ecget, enemy_fb,
                              scout_color)
            pos = enemy.position
            # history#R4(物理尺度)：敌人立方按 body 段盒宽/身高绘制（1格=1米），
            # 立于地面（中心 = 脚 y + 身高/2）；血条顶在头顶上方。
            e_w = enemy.width_m
            e_h = enemy.height_m
            draw((pos[0], pos[1] + e_h * 0.5, pos[2]), e_w, e_h, e_w, ec)
            # Health bar above enemy（前景左对齐、从左向右递减，history#BUG-066）
            bar_y, bar_w, bar_h = _enemy_bar_geometry(pos[1], e_h, 0.15)
            bar_z = pos[2]
            draw((pos[0], bar_y, bar_z), bar_w, bar_h, 0.05, health_bg_color)
            # history#RD3-01：hp_ratio clamp 到 [0,1]（与塔条 max(0.0,...) 同口径）。
            hp_ratio = max(0.0, min(1.0, enemy.health / enemy.max_health))
            draw((pos[0] - bar_w * (1.0 - hp_ratio) * 0.5, bar_y, bar_z),
                 bar_w * hp_ratio, bar_h, 0.05, health_color)

    @staticmethod
    def _render_projectiles_3d(draw, entities, projectile_color):
        """3D 弹体：仅绘制激活中的弹体小方块。"""
        for proj in entities.get("projectiles", ()):
            if proj.active:
                pos = proj.position
                draw((pos[0], pos[1], pos[2]), 0.15, 0.15, 0.15, projectile_color)

    def _render_spawners_3d(self, universe, entities):
        """刷怪点 3D 标记：颜色区分休眠/侦察/激活状态。"""
        draw_cube = self._entity.effects._tinted_cube()  # history#R4 昼夜：标记统一乘全局色调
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
            # history#R8-history#Q1：标记高度用实时 surface_height_at（覆盖层感知），否则
            # 材料化后该处被挖低/垫高时 3D 标记永久浮空/被埋（surface_y 是
            # 材料化时的冻结快照）。
            cy = universe.surface_height_at(sp.x, sp.z) + 1
            c = mode_colors.get(rt.mode, (120, 120, 120, 200))
            # 底座方块
            draw_cube((cx, cy, cz), 0.8, 0.1, 0.8, c)
            # 状态光柱
            if rt.mode == "active":
                draw_cube((cx, cy + 0.5, cz), 0.2, 1.0, 0.2, (*c[:3], 80))
            elif rt.mode == "scouting":
                draw_cube((cx, cy + 0.3, cz), 0.15, 0.6, 0.15, (*c[:3], 60))

    def _render_pickups_3d(self, entities):
        """掉落物批量网格（按 8m 空间格缓存；逐件绘制实现见
        _render_pickups_3d_immediate，保留供对照/回退）。"""
        if self._pickup_batch is None:
            from render.pickup_batch import PickupBatch3D
            self._pickup_batch = PickupBatch3D(self._entity)
        self._pickup_batch.render(entities)

    def unload_pickup_batch(self):
        """释放掉落物批量网格（Renderer.unload 调用）。"""
        if self._pickup_batch is not None:
            self._pickup_batch.unload()
            self._pickup_batch = None

    def _render_pickups_3d_immediate(self, entities):
        """逐件 DrawCube 的原始实现（像素基线对照/回退用）。"""
        draw = self._entity.effects._tinted_cube()  # history#R4 昼夜：掉落物统一乘全局色调
        cache = self._entity._pickup_color_cache
        bob = 0.3 + math.sin(self._entity.frame_count * 0.1) * 0.1
        for pickup in entities.get("pickups", ()):
            if not pickup.active:
                continue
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
            px, py, pz = pickup.position
            float_y = py + bob
            draw((px, float_y, pz), 0.2, 0.2, 0.2, cols[0])
            draw((px, float_y, pz), 0.35, 0.35, 0.35, cols[1])
