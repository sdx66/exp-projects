"""entities/behaviors/_shared.py - 实体共享纯函数（7.2.1 去环）。

从 entities/core.py 提纯搬入的模块级函数/常量：core 与行为模块都从这里
import（避免函数化后 core.py 顶层 import 行为模块时成环）。本模块只依赖
config / blocks / items / math，不依赖 entities / game / render / ui。

搬入清单：
  _bucket_used / _bucket_kind / _bucket_deposit / _bucket_withdraw
  _segment_blocked
  _SLOW_EPS
  _seg_hits_cell
core.py 保留同名 re-export（from sim.entities.core import _xxx 兼容不变）。
"""

import math

import config
from blocks import is_solid
from items import (
    WEAPON_TYPES, TOOL_TYPES, item_volume, material_density_kg_m3,
    material_volume_m3,
)

_EPS = 1e-9


# ─── 体积桶共享操作（仓储塔 storage 与加工塔 processing 共用） ──
# 桶结构 {"materials": {name: kg}, "weapons": {name: count}, "tools": set}；
# 容量单位 m³：材料按 kg/density 折算，武器/工具按固定体积。

def _bucket_used(bucket: dict) -> float:
    """桶内已占用体积合计（m³）。"""
    used = 0.0
    for name, kg in bucket["materials"].items():
        used += material_volume_m3(name, kg)
    for name, count in bucket["weapons"].items():
        used += item_volume(name) * count
    for name in bucket["tools"]:
        used += item_volume(name)
    return used


def _bucket_kind(name: str) -> str:
    """按物品名归桶：weapon → weapons，tool → tools，其余为材料。"""
    if name in WEAPON_TYPES:
        return "weapons"
    if name in TOOL_TYPES:
        return "tools"
    return "materials"


def _bucket_deposit(bucket: dict, cap: float, name: str, amount=1):
    """存入 name，受剩余体积截断，返回实际存入量。

    材料：amount 为 kg（float），按 free_m3 × density 截断；
    武器：amount 为件数；工具：永久唯一物，重复存入返回 0。
    """
    free = max(0.0, float(cap) - _bucket_used(bucket))
    kind = _bucket_kind(name)
    if kind == "tools":
        if name in bucket["tools"] or free + _EPS < item_volume(name):
            return 0
        bucket["tools"].add(name)
        return 1
    vol = item_volume(name)
    if vol <= 0:
        return 0
    if kind == "materials":
        max_kg = free * material_density_kg_m3(name)
        n = min(float(amount), max_kg)
        if n <= _EPS:
            return 0.0
        bucket["materials"][name] = bucket["materials"].get(name, 0.0) + n
        return n
    # 武器：整数件
    n = int(min(int(amount), (free + _EPS) // vol))
    if n <= 0:
        return 0
    bucket["weapons"][name] = bucket["weapons"].get(name, 0) + n
    return n


def _bucket_withdraw(bucket: dict, name: str, amount=1):
    """取出最多 amount 的 name，返回实际取出量（材料 kg / 武器件 / 工具 1）。"""
    kind = _bucket_kind(name)
    if kind == "tools":
        if name in bucket["tools"]:
            bucket["tools"].discard(name)
            return 1
        return 0
    b = bucket[kind]
    have = b.get(name, 0)
    if kind == "materials":
        n = min(float(amount), float(have))
        if n <= _EPS:
            return 0.0
        left = have - n
        if left <= _EPS:
            del b[name]
        else:
            b[name] = left
        return n
    n = int(min(int(amount), have))
    if n <= 0:
        return 0
    left = have - n
    if left <= 0:
        del b[name]
    else:
        b[name] = left
    return n


def tower_body_half(t):
    """塔体水平半宽/半深（米，与渲染/放置预览同源：TowerType.body_dims）。

    开采塔按实际 footprint 取平台尺寸（3x3 平台宽 2.7m）；其余塔取默认
    几何。近战拆塔/站位/推离用同一份几何，避免"按塔心算距离"把敌人
    放进宽平台内部（P2 穿模根因）。
    """
    if getattr(t, "is_mining", False):
        bw, _bh, bd, _by = t.type_def.body_dims(t.footprint)
    else:
        bw, _bh, bd, _by = t.type_def.body_dims()
    return bw * 0.5, bd * 0.5


def tower_gap(t, x, z):
    """(x, z) 到塔体表面的水平间距（米；0=点在塔体投影内）。

    用"到塔体表面"而不是"到塔心"做近战射程/逼近判定：开采塔平台
    半宽 1.35m，按塔心算 0.9m 会让敌人站进平台内部。
    """
    hx, hz = tower_body_half(t)
    gx = abs(x - t.position[0]) - hx
    gz = abs(z - t.position[2]) - hz
    return max(0.0, gx, gz)


def _segment_blocked(universe, x0, y0, z0, x1, y1, z1) -> bool:
    """线段 (x0,y0,z0)→(x1,y1,z1) 是否穿过实心方块。

    与 Projectile._terrain_swept 同采样口径：按 PROJECTILE_COLLISION_STEP
    步长线性插值采样，floor 落入的方块格用 is_solid 判定，终点必被采样。
    用于索敌时的"弹道可及性"预筛：直线弹道上只要有实心方块，抛射体必然
    命中地形停下（子弹浪费），该目标应被跳过——修复"塔打地下/墙后敌人
    永远打不到"的锁死行为。

    universe 为 None 时恒返回 False（旧调用约定：不做视线检查）。
    """
    if universe is None:
        return False
    step = config.PROJECTILE_COLLISION_STEP
    dx = x1 - x0
    dy = y1 - y0
    dz = z1 - z0
    seg = (dx * dx + dy * dy + dz * dz) ** 0.5
    if seg <= 0.0:
        n = 1
    else:
        n = min(128, max(1, int(seg / step) + 1))
    gbs = universe.get_block_safe
    floor = math.floor
    solid = is_solid
    for i in range(n):
        t = i / (n - 1) if n > 1 else 1.0
        x = x0 + dx * t
        y = y0 + dy * t
        z = z0 + dz * t
        if solid(gbs(floor(x), floor(y), floor(z))):
            return True
    return False


# 减速剩余时长的浮点阈值：兜住 dt 累计误差，避免"名义到期"的强减速槽以
# ~1e-17s 残留而迟迟不向弱减速回落（history#C1）。
_SLOW_EPS = 1e-9


def _seg_hits_cell(px, pz, wx_, wz_, ccx, ccz):
    """中心→路点线段（0.2 步长采样）是否穿过格 (ccx,ccz)——挡路墙判定。

    用于区分"正挡在去路上的墙"与"贴墙平行/斜向擦碰的侧壁"。
    （原为 Enemy 静态方法，Stage 2 提为模块级纯函数。）
    """
    d_ = math.hypot(wx_, wz_)
    if d_ <= 1e-6:
        return False
    n_s = int(d_ / 0.2) + 1
    for i in range(1, n_s + 1):
        tt = i / n_s
        if (math.floor(px + wx_ * tt),
                math.floor(pz + wz_ * tt)) == (ccx, ccz):
            return True
    return False