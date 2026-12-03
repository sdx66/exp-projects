"""render/common.py - render/ 层纯绘制 helper（7.4.1）。

自 renderer.py 迁出的模块级绘制助手（传送带 2D/3D、电线 2D/3D、亮度/
连接方向、敌人配色/血条几何），2D/3D 实体管线共用：
- render/entities2d.py / render/entities3d.py 从此处 import（消除
  render → renderer 的反向依赖，import 违规 7.4.1 清零）；
- renderer.py 保留同名 re-export（`from render.common import ...`），
  供 tests/test_renderer_helpers.py 与既有调用方兼容。

本模块只 import 基础层（gamedata / rl_utils / sim.logistics），
禁止 import renderer / game / ui / save / app。
"""

import gamedata
from rl_utils import draw_circle_v, draw_rect_v
import sim.logistics as belts_mod
from sim.logistics import DXDZ
from items import material_volume_m3


def _cargo_length(it, capacity):
    """货物沿带方向的物理长度（米）：体积 ÷ 带截面 1m²。

    head 坐标跨度 1m 对应容量 capacity(m³)，故长度 = v/capacity。
    上/下限防止 0 宽或超过格长（满带包裹最长画 0.9m）。
    """
    mass = it.get("mass")
    if mass is None:  # 旧档/测试桩：按一个参考件质量
        from items import material_unit_mass_kg
        mass = material_unit_mass_kg(it["name"])
    v = material_volume_m3(it["name"], mass)
    return max(0.02, min(0.9, v / max(1e-9, capacity)))


def _cargo_center_s(it, length):
    """货物中心相对格中心的沿带偏移（head 是包裹前缘）。"""
    head = max(0.0, min(1.0, float(it["head"])))
    center = head - length * 0.5 - 0.5
    return max(-0.5 + length * 0.5, min(0.5 - length * 0.5, center))


def _draw_belt_3d(draw, belt, mat_color, belt_colors):
    """3D 画一条传送带（draw = rl.DrawCube；mat_color 材料配色查找）。"""
    base = (*belt_colors.get(belt.kind, (150, 150, 165)), 255)
    cx = belt.cell[0] + 0.5
    cz = belt.cell[1] + 0.5
    y = belt.y
    cap = belt.capacity
    if belt.kind == "bridge":
        for li, lane in enumerate(belt.lanes):
            ly = y + (0.22 if li == 1 else 0.0)
            _draw_belt_lane_3d(draw, lane["direction"], cx, ly, cz, base)
            for it in lane["items"]:
                _draw_belt_cargo_3d(draw, lane["direction"], cx, ly, cz, it,
                                    mat_color, _cargo_length(it, cap))
        return
    draw((cx, y, cz), 0.9, 0.1, 0.9, base)
    d = belt.direction % 4
    draw((cx + DXDZ[d][0] * 0.3, y + 0.09, cz + DXDZ[d][1] * 0.3),
         0.16, 0.06, 0.16, base)
    for it in belt.items:
        _draw_belt_cargo_3d(draw, d, cx, y, cz, it, mat_color,
                            _cargo_length(it, cap))


def _draw_belt_lane_3d(draw, d, cx, y, cz, base):
    """桥单条 lane 的扁长条。"""
    if d in (belts_mod.E, belts_mod.W):
        draw((cx, y, cz), 0.9, 0.08, 0.22, base)
    else:
        draw((cx, y, cz), 0.22, 0.08, 0.9, base)


def _draw_belt_cargo_3d(draw, d, cx, y, cz, it, mat_color, length=0.16):
    """带上一件货物（沿 lane 方向按 head 插值）。

    沿带方向画货物真实占比长度（旧实现固定 0.16m 方块，v13 包裹间距
    可低至 0.02~0.03m，相邻方块互相穿插成一条糊链）。
    """
    c = (*mat_color(it["name"], (200, 200, 200)), 255)
    s = _cargo_center_s(it, length)
    ox = s * DXDZ[d % 4][0]
    oz = s * DXDZ[d % 4][1]
    if d in (belts_mod.E, belts_mod.W):
        size = (length, 0.12, 0.16)
    else:
        size = (0.16, 0.12, length)
    draw((cx + ox, y + 0.16, cz + oz), *size, c)


def _draw_belt_2d(belt, mat_color, belt_colors):
    """2D 画一条传送带（draw_rect_v / draw_circle_v）。"""
    base = (*belt_colors.get(belt.kind, (150, 150, 165)), 255)
    cx = belt.cell[0] + 0.5
    cz = belt.cell[1] + 0.5
    cap = belt.capacity
    if belt.kind == "bridge":
        for li, lane in enumerate(belt.lanes):
            _draw_belt_lane_2d(lane["direction"], cx, cz, base,
                               bright=li == 1)
            for it in lane["items"]:
                _draw_belt_cargo_2d(lane["direction"], cx, cz, it, mat_color,
                                    _cargo_length(it, cap))
        return
    draw_rect_v((cx - 0.45, cz - 0.45), (0.9, 0.9), base)
    d = belt.direction % 4
    ax = cx + DXDZ[d][0] * 0.3
    az = cz + DXDZ[d][1] * 0.3
    draw_rect_v((ax - 0.08, az - 0.08), (0.16, 0.16), base)
    for it in belt.items:
        _draw_belt_cargo_2d(d, cx, cz, it, mat_color, _cargo_length(it, cap))


def _draw_belt_lane_2d(d, cx, cz, base, bright=False):
    """桥单条 lane 的扁条（2D）；bright 抬高一条以示立交。"""
    c = base if not bright else (min(255, base[0] + 40),
                                 min(255, base[1] + 40),
                                 min(255, base[2] + 40), 255)
    if d in (belts_mod.E, belts_mod.W):
        draw_rect_v((cx - 0.45, cz - 0.11), (0.9, 0.22), c)
    else:
        draw_rect_v((cx - 0.11, cz - 0.45), (0.22, 0.9), c)


def _draw_belt_cargo_2d(d, cx, cz, it, mat_color, length=0.16):
    """带上一件货物（2D 小圆点，沿 lane 方向插值；半径按包裹长度缩放）。"""
    c = (*mat_color(it["name"], (200, 200, 200)), 255)
    s = _cargo_center_s(it, length)
    ox = s * DXDZ[d % 4][0]
    oz = s * DXDZ[d % 4][1]
    draw_circle_v((cx + ox, cz + oz), max(0.02, min(0.09, length * 0.5)), c)


def _enemy_color(ecol_cache, eget, enemy, ecget, enemy_fb, scout_color):
    """取敌人本色（4 元组），按类型缓存到 ecol_cache。

    侦察行为用固定 scout_color；其余类型查 ENEMY_COLORS（缺键回退 enemy_fb），
    首次命中写入缓存（3D/2D 实体绘制共用，避免每敌每帧重建 (*c, 255)）。
    """
    if enemy.behavior in ("scout_wander", "scout_return"):
        return scout_color
    tn = enemy.type_name
    ec = eget(tn)
    if ec is None:
        ec = (*ecget(tn, enemy_fb), 255)
        ecol_cache[tn] = ec
    return ec


def _enemy_bar_geometry(pos_y, e_h, top_offset):
    """敌人血条几何 (bar_y, bar_w, bar_h)。

    pos_y 为脚部 y，e_h 为身高；top_offset 为血条相对头顶的抬升。
    3D 传 (foot_y, e_h, 0.15)；2D 传 (z, 0.0, -0.4)（2D 血条固定在
    圆点下方，身高不参与，与原实现一致）。
    """
    return pos_y + e_h + top_offset, 0.6, 0.08


def _wire_brightness(wire):
    """电线亮度/过载状态 → (亮暗系数, 过载红)。"""
    if wire.tripped:
        return 1.0, True
    # 按电流占比给亮度（0.4–1.0），带流越强越亮
    ratio = min(1.0, wire.current / max(1e-6, wire.max_current_a)) if wire.max_current_a > 0 else 0.0
    return 0.4 + 0.6 * ratio, ratio >= 0.9


def _wire_conn_dirs(cell, conn):
    """电线 4 邻接的连接方向（'N'/'S'/'E'/'W'），conn 为可连接格集合。

    电线一格一段、4 邻接成网，且 4 邻接电站/电池也算连接（线头贴到建筑边）。
    渲染据此把细条画在"实际连着的方向"上——早先恒画横向条导致南北向
    电线朝向失真（BUG：电线连上了但朝向不好看）。
    """
    x, z = cell
    dirs = []
    if (x, z - 1) in conn:
        dirs.append("N")
    if (x, z + 1) in conn:
        dirs.append("S")
    if (x - 1, z) in conn:
        dirs.append("W")
    if (x + 1, z) in conn:
        dirs.append("E")
    return dirs


def _draw_wire_3d(draw, wire, conn):
    """3D 画一段电线（沿连接方向的细扁条 + 端点小墩，按电流亮度/跳闸红）。

    每格向"连着的方向"伸半段（0.5 长），相邻格的半段在格边汇合成连续线；
    只有开路端（该方向无邻居/无电力建筑）才画收口小墩，不再每格都画两根。
    """
    base = (*gamedata.WIRE_COLORS.get(wire.kind, (180, 180, 200)), 255)
    bright, trip = _wire_brightness(wire)
    cx = wire.cell[0] + 0.5
    cz = wire.cell[1] + 0.5
    y = wire.y
    if trip:
        c = (255, 80, 80, 255)
    else:
        c = (min(255, int(base[0] * bright)),
             min(255, int(base[1] * bright)),
             min(255, int(base[2] * bright)), 255)
    dirs = _wire_conn_dirs(wire.cell, conn)
    if not dirs:
        # 孤立线头：小圆点，避免整格消失
        draw((cx, y + 0.05, cz), 0.24, 0.07, 0.24, c)
        return
    has_x = "E" in dirs or "W" in dirs
    has_z = "N" in dirs or "S" in dirs
    if has_x:
        # 东西向连续细条（半段由本格与邻格各自画出，格边相接）
        draw((cx, y + 0.05, cz), 1.0, 0.06, 0.18, c)
    if has_z:
        # 南北向细条
        draw((cx, y + 0.05, cz), 0.18, 0.06, 1.0, c)
    # 中央节点（同色稍高，示意接线点）
    draw((cx, y + 0.07, cz), 0.2, 0.06, 0.2, c)
    # 开路端小墩：只在该方向没有连接时画，收口
    if "E" not in dirs and has_x:
        draw((cx + 0.44, y + 0.10, cz), 0.12, 0.16, 0.12, c)
    if "W" not in dirs and has_x:
        draw((cx - 0.44, y + 0.10, cz), 0.12, 0.16, 0.12, c)
    if "S" not in dirs and has_z:
        draw((cx, y + 0.10, cz + 0.44), 0.12, 0.16, 0.12, c)
    if "N" not in dirs and has_z:
        draw((cx, y + 0.10, cz - 0.44), 0.12, 0.16, 0.12, c)


def _draw_wire_2d(wire, conn):
    """2D 画一段电线（沿连接方向的分支条，开路端小方点）。"""
    base = (*gamedata.WIRE_COLORS.get(wire.kind, (180, 180, 200)), 255)
    bright, trip = _wire_brightness(wire)
    cx = wire.cell[0] + 0.5
    cz = wire.cell[1] + 0.5
    if trip:
        c = (255, 80, 80, 255)
    else:
        c = (min(255, int(base[0] * bright)),
             min(255, int(base[1] * bright)),
             min(255, int(base[2] * bright)), 255)
    dirs = _wire_conn_dirs(wire.cell, conn)
    if not dirs:
        draw_rect_v((cx - 0.12, cz - 0.12), (0.24, 0.24), c)
        return
    has_x = "E" in dirs or "W" in dirs
    has_z = "N" in dirs or "S" in dirs
    if has_x:
        draw_rect_v((cx - 0.5, cz - 0.09), (1.0, 0.18), c)
    if has_z:
        draw_rect_v((cx - 0.09, cz - 0.5), (0.18, 1.0), c)
    draw_rect_v((cx - 0.10, cz - 0.10), (0.20, 0.20), c)
    if "E" not in dirs and has_x:
        draw_rect_v((cx + 0.40, cz - 0.07), (0.12, 0.14), c)
    if "W" not in dirs and has_x:
        draw_rect_v((cx - 0.52, cz - 0.07), (0.12, 0.14), c)
    if "S" not in dirs and has_z:
        draw_rect_v((cx - 0.07, cz + 0.40), (0.14, 0.12), c)
    if "N" not in dirs and has_z:
        draw_rect_v((cx - 0.07, cz - 0.52), (0.14, 0.12), c)