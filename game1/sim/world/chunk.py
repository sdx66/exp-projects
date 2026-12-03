"""
chunk.py - 区块系统
无限地形的核心：每个区块 16x16 方块，按需确定性生成。
使用 numpy 向量化生成：256 格点 + 16 高度层一次性计算。
"""

import itertools
import math

import numpy as np
import config
from sim.world.noise import (fbm_levels_2d, fbm_levels_2d_vec,
                   fbm_levels_param_2d, fbm_levels_param_2d_vec)
from blocks import BLOCK_ID
from sim.world.biomes import BIOMES, biome_mask_chain


# 生物群系 → 表面方块 ID 映射（预计算，避免热路径字典查找）
BIOME_SURFACE_BLOCK = {name: b.surface_block for name, b in BIOMES.items()}
# 生物群系 → 近表层地下方块 ID 映射（history#BUG-120：消费 biomes.underground_block）
BIOME_UNDERGROUND_BLOCK = {name: b.underground_block
                           for name, b in BIOMES.items()}


# ─── 自然高度（大本营平整前的地形高度） ──────────────────────
# chunk._generate 与 world._get_height_normalized 共用同一实现，
# 保证"区块表面"与"纯噪声查询"永不脱钩（刷怪点与路径 Y 锚定依赖此一致性）。
#
# 管线（参数全部来自 config.NOISE_CFG["height"]，见 config 内注释）：
#   ① 域扭曲   噪声场推动采样坐标
#   ② 参数噪声 低频场 P 调制高度 FBM 各级振幅/频率
#   ③ 高度 FBM 逐点参数化叠加
#   ④ 山脊混合 r=(1-|2n-1|)^sharpness，强度 = strength·P^a·M^b 联合控制
#   ⑤ 高度曲线 ×1.4−0.28 → 正部^0.7 → clip（改造前原有步骤）
# ①②④ 皆可经配置关闭；全关时逐位还原旧的 3 级 FBM 公式。
# 标量版与向量化版必须逐算术步骤镜像（保证逐位一致）。

def natural_height_vec(x, z, seed, return_river=False):
    """归一化自然高度 [0, 1]，向量化。x/z 为原始世界坐标。

    return_river=True 时返回 (h, river_core)；river_core 是本网格上的河线
    核格（未开启河谷刻挖/河流时为 None）。区块生成可直接复用，避免对
    同一网格再算一遍 river_wet_vec（逐位等价）。
    """
    cfg = config.NOISE_CFG["height"]
    x = np.asarray(x, dtype=np.float64)
    z = np.asarray(z, dtype=np.float64)

    # ① 域扭曲：两组独立噪声 → x/z 各自的位移量（[-strength, +strength]）
    warp_cfg = cfg.get("warp")
    if warp_cfg is not None and warp_cfg.get("strength", 0.0) != 0.0:
        w_levels = warp_cfg["levels"]
        wx = fbm_levels_2d_vec(x, z, seed + warp_cfg["seed_off_x"], w_levels)
        wz = fbm_levels_2d_vec(x, z, seed + warp_cfg["seed_off_z"], w_levels)
        xs = x + (wx * 2.0 - 1.0) * warp_cfg["strength"]
        zs = z + (wz * 2.0 - 1.0) * warp_cfg["strength"]
    else:
        xs, zs = x, z

    # ② 参数噪声：P 在原始（未扭曲）坐标上取值 —— 平缓度是"地面属性"，
    #    不应随采样点被推走而错位。
    #    P 同时供 ③ 的门控与 ④ 的山脊混合使用；param 整体缺席时 P 无定义，
    #    ④ 的控制项退化为 M^mask_pow，③ 的门控一并关闭（门控依赖 P 场）。
    param_cfg = cfg.get("param")
    ridged_cfg = cfg.get("ridged")
    gate_cfg = cfg.get("gate")
    ridged_on = ridged_cfg is not None and ridged_cfg.get("strength", 0.0) != 0.0
    param_on = (param_cfg is not None
                and (param_cfg.get("amp_depth", 0.0) != 0.0
                     or param_cfg.get("freq_depth", 0.0) != 0.0))
    # 门控：仅当 param 在场且 floor < 1.0 时生效（floor=1.0 → 乘恒等 1.0）
    gate_on = (param_cfg is not None and gate_cfg is not None
               and gate_cfg.get("floor", 1.0) < 1.0)
    p = None
    if param_cfg is not None and (param_on or ridged_on or gate_on):
        p = fbm_levels_2d_vec(x, z, seed + param_cfg["seed_off"],
                              param_cfg["levels"])

    # ③ 高度 FBM（param_on 时逐点调制振幅/频率；gate_on 时在调制之上
    #    再乘细节层门控——mod_levels 只覆盖细节层，大陆/基底层不受门控）
    if param_on or gate_on:
        if param_on:
            amp_scale = 1.0 + param_cfg["amp_depth"] * (p * 2.0 - 1.0)
            freq_scale = 1.0 + param_cfg["freq_depth"] * (p * 2.0 - 1.0)
        else:
            amp_scale = 1.0
            freq_scale = 1.0
        if gate_on:
            gl = gate_cfg.get("lo", 0.0)
            gh = gate_cfg.get("hi", 1.0)
            if gh > gl:
                g = np.clip((p - gl) / (gh - gl), 0.0, 1.0)
            elif gh == gl:
                g = np.where(p >= gh, 1.0, 0.0)   # 退化：阶跃门
            else:
                g = np.ones_like(p)               # 非法区间：不门控（防御）
            g = g * g * (3.0 - 2.0 * g)           # smoothstep
            g_floor = gate_cfg.get("floor", 0.0)
            amp_scale = amp_scale * (g_floor + (1.0 - g_floor) * g)
        # ⑦b 各向异性条带（B5 v3，2026-11-23）：带因子**同时**乘 amp_scale
        # （带外细节 ×detail_floor → 平缓）与 ④ 的 ridged blend（带外折叠
        # 关闭，防"细节被压后 n 塌向折叠基底形成直壁台地"——v1/v2 单独用
        # 各有反例：777 型还原原始 FBM 更陡、975 型塌折叠出 45° 墙）。
        band_cfg = cfg.get("bands")
        if band_cfg is not None and band_cfg.get("detail_floor", 1.0) < 1.0:
            amp_scale = amp_scale * band_profile_vec(x, z, seed, band_cfg)
        n = fbm_levels_param_2d_vec(xs, zs, seed, cfg["levels"],
                                    param_cfg["mod_levels"],
                                    amp_scale, freq_scale)
    else:
        n = fbm_levels_2d_vec(xs, zs, seed, cfg["levels"])

    # ④ 山脊混合：blend = strength · P'^param_pow · M^mask_pow
    #    P' 是 P 的重映射：P ≤ param_lo 处 blend 精确为 0（平缓区硬保证）；
    #    M 决定山脊长在哪；smooth_onset=True 时 P' 再过一遍 smoothstep，
    #    使 ridged 在 param_lo 处渐进出现（防"平地撞墙"的阶跃）。
    if ridged_on:
        m = fbm_levels_2d_vec(x, z, seed + ridged_cfg["mask_seed_off"],
                              ridged_cfg["mask_levels"])
        r = 1.0 - np.abs(n * 2.0 - 1.0)
        r = r ** ridged_cfg["sharpness"]
        if p is None:
            control = m ** ridged_cfg["mask_pow"]
        else:
            plo = ridged_cfg.get("param_lo", 0.0)
            phi = ridged_cfg.get("param_hi", 1.0)
            if phi > plo:
                pn = np.clip((p - plo) / (phi - plo), 0.0, 1.0)
            else:
                pn = p
            if ridged_cfg.get("smooth_onset"):
                pn = pn * pn * (3.0 - 2.0 * pn)
            control = pn ** ridged_cfg["param_pow"] * m ** ridged_cfg["mask_pow"]
        blend = ridged_cfg["strength"] * control
        # ④c B5 v3：带外同关 ridged 折叠（防直壁台地；与 ⑦b amp_scale 配套）
        band_cfg = cfg.get("bands")
        if band_cfg is not None and band_cfg.get("detail_floor", 1.0) < 1.0:
            blend = blend * band_profile_vec(x, z, seed, band_cfg)
        n = n * (1.0 - blend) + r * blend

    # ⑤ 高度曲线（curve.offset/power 配置化，缺省 = 历史 -0.28 / 0.7）
    curve_cfg = cfg.get("curve") or {}
    c_off = curve_cfg.get("offset", -0.28)
    c_pow = curve_cfg.get("power", 0.7)
    h_raw = n * 1.4 + c_off
    h = h_raw.copy()
    mask = h_raw > 0
    h[mask] = h_raw[mask] ** c_pow
    # ⑥b 河谷（B6′，2026-11-23）：h -= depth·profile(V)·smoothstep(h,0.1,0.3)
    #    （近海削幅防切穿成新洋；**只做地形形态，不放水**，等 B7 玩法决策）。
    #    缺省 depth=0.0 → 恒等。
    vc = cfg.get("valleys")
    if vc is not None and vc.get("depth", 0.0) > 0.0:
        vp = valley_profile_vec(x, z, seed, vc)
        sh = np.clip((h - 0.1) / 0.2, 0.0, 1.0)
        sh = sh * sh * (3.0 - 2.0 * sh)
        h = h - vc["depth"] * vp * sh

    # ⑨b 河谷沟槽（B6+B7 v2，2026-11-23）：沿零交叉河线刻挖光滑沟槽。
    #    trough=河线核 1 → 半径外 0（纯相对结构，跨窗稳定——§15.4 确认
    #    aniso 谷带漂移、河线零交叉稳定）；smoothstep(h,0.10,0.25) 防低地
    #    切穿成新洋；缺省 carve_depth=0.0 → 恒等（v1 语义）。
    rc = cfg.get("rivers")
    river_core = None
    if (rc is not None and rc.get("wet", True)
            and rc.get("carve_depth", 0.0) > 0.0):
        river_core, tr = river_wet_vec(x, z, seed, rc,
                                       float(rc.get("trough_radius", 3.0)))
        sh = np.clip((h - 0.10) / 0.15, 0.0, 1.0)
        sh = sh * sh * (3.0 - 2.0 * sh)
        h = h - rc["carve_depth"] * tr * sh

    # ⑥ 海岸塑形：乘性压低（coast.floor + (1-floor)·C），C 为独立低频
    #    场（取原始坐标）。floor 越大压得越浅；floor=1.0 或无此键 →
    #    乘恒等 1.0（逐位不变）。
    coast_cfg = cfg.get("coast")
    if coast_cfg is not None and coast_cfg.get("floor", 1.0) < 1.0:
        c = fbm_levels_2d_vec(x, z, seed + coast_cfg["seed_off"],
                              coast_cfg["levels"])
        h = h * (coast_cfg["floor"] + (1.0 - coast_cfg["floor"]) * c)
    h = np.clip(h, 0.0, 1.0)
    if return_river:
        return h, river_core
    return h


def natural_height(x: float, z: float, seed: int) -> float:
    """归一化自然高度 [0, 1]，标量版（与向量化版逐算术步骤镜像）。"""
    cfg = config.NOISE_CFG["height"]

    # ① 域扭曲
    warp_cfg = cfg.get("warp")
    if warp_cfg is not None and warp_cfg.get("strength", 0.0) != 0.0:
        w_levels = warp_cfg["levels"]
        wx = fbm_levels_2d(x, z, seed + warp_cfg["seed_off_x"], w_levels)
        wz = fbm_levels_2d(x, z, seed + warp_cfg["seed_off_z"], w_levels)
        xs = x + (wx * 2.0 - 1.0) * warp_cfg["strength"]
        zs = z + (wz * 2.0 - 1.0) * warp_cfg["strength"]
    else:
        xs, zs = x, z

    # ② 参数噪声（P 在原始坐标上取值；缺席时 ④ 退化为 M^mask_pow、
    #    ③ 门控关闭）
    param_cfg = cfg.get("param")
    ridged_cfg = cfg.get("ridged")
    gate_cfg = cfg.get("gate")
    ridged_on = ridged_cfg is not None and ridged_cfg.get("strength", 0.0) != 0.0
    param_on = (param_cfg is not None
                and (param_cfg.get("amp_depth", 0.0) != 0.0
                     or param_cfg.get("freq_depth", 0.0) != 0.0))
    gate_on = (param_cfg is not None and gate_cfg is not None
               and gate_cfg.get("floor", 1.0) < 1.0)
    p = None
    if param_cfg is not None and (param_on or ridged_on or gate_on):
        p = fbm_levels_2d(x, z, seed + param_cfg["seed_off"],
                          param_cfg["levels"])

    # ③ 高度 FBM
    if param_on or gate_on:
        if param_on:
            amp_scale = 1.0 + param_cfg["amp_depth"] * (p * 2.0 - 1.0)
            freq_scale = 1.0 + param_cfg["freq_depth"] * (p * 2.0 - 1.0)
        else:
            amp_scale = 1.0
            freq_scale = 1.0
        if gate_on:
            gl = gate_cfg.get("lo", 0.0)
            gh = gate_cfg.get("hi", 1.0)
            if gh > gl:
                g = max(0.0, min(1.0, (p - gl) / (gh - gl)))
            elif gh == gl:
                g = 1.0 if p >= gh else 0.0
            else:
                g = 1.0
            g = g * g * (3.0 - 2.0 * g)
            g_floor = gate_cfg.get("floor", 0.0)
            amp_scale = amp_scale * (g_floor + (1.0 - g_floor) * g)
        # ⑦b 各向异性条带（B5 v2，同向量版；缺省恒等 1.0）
        band_cfg = cfg.get("bands")
        if band_cfg is not None and band_cfg.get("detail_floor", 1.0) < 1.0:
            amp_scale = amp_scale * band_profile(x, z, seed, band_cfg)
        n = fbm_levels_param_2d(xs, zs, seed, cfg["levels"],
                                param_cfg["mod_levels"],
                                amp_scale, freq_scale)
    else:
        n = fbm_levels_2d(xs, zs, seed, cfg["levels"])

    # ④ 山脊混合
    if ridged_on:
        m = fbm_levels_2d(x, z, seed + ridged_cfg["mask_seed_off"],
                          ridged_cfg["mask_levels"])
        r = 1.0 - abs(n * 2.0 - 1.0)
        r = r ** ridged_cfg["sharpness"]
        if p is None:
            control = m ** ridged_cfg["mask_pow"]
        else:
            plo = ridged_cfg.get("param_lo", 0.0)
            phi = ridged_cfg.get("param_hi", 1.0)
            if phi > plo:
                pn = max(0.0, min(1.0, (p - plo) / (phi - plo)))
            else:
                pn = p
            if ridged_cfg.get("smooth_onset"):
                pn = pn * pn * (3.0 - 2.0 * pn)
            control = pn ** ridged_cfg["param_pow"] * m ** ridged_cfg["mask_pow"]
        blend = ridged_cfg["strength"] * control
        # ④c B5 v3（同向量版；缺省恒等 1.0）
        band_cfg = cfg.get("bands")
        if band_cfg is not None and band_cfg.get("detail_floor", 1.0) < 1.0:
            blend = blend * band_profile(x, z, seed, band_cfg)
        n = n * (1.0 - blend) + r * blend

    # ⑤ 高度曲线（配置化缺省 = 历史 -0.28 / 0.7；仅正部取幂）
    curve_cfg = cfg.get("curve") or {}
    c_off = curve_cfg.get("offset", -0.28)
    c_pow = curve_cfg.get("power", 0.7)
    h_raw = n * 1.4 + c_off
    if h_raw > 0:
        h = h_raw ** c_pow
    else:
        h = h_raw
    # ⑥b 河谷（B6′，同向量版；缺省 depth=0.0 恒等）
    vc = cfg.get("valleys")
    if vc is not None and vc.get("depth", 0.0) > 0.0:
        vp = valley_profile(x, z, seed, vc)
        sh = max(0.0, min(1.0, (h - 0.1) / 0.2))
        sh = sh * sh * (3.0 - 2.0 * sh)
        h = h - vc["depth"] * vp * sh

    # ⑨b 河谷沟槽（B6+B7 v2，同向量版；缺省 carve_depth=0.0 恒等）
    rc = cfg.get("rivers")
    if (rc is not None and rc.get("wet", True)
            and rc.get("carve_depth", 0.0) > 0.0):
        tr = river_trough(x, z, seed, rc,
                          float(rc.get("trough_radius", 3.0)))
        sh = max(0.0, min(1.0, (h - 0.10) / 0.15))
        sh = sh * sh * (3.0 - 2.0 * sh)
        h = h - rc["carve_depth"] * tr * sh

    # ⑥ 海岸塑形（floor=1.0 → 乘恒等 1.0，逐位不变）
    coast_cfg = cfg.get("coast")
    if coast_cfg is not None and coast_cfg.get("floor", 1.0) < 1.0:
        c = fbm_levels_2d(x, z, seed + coast_cfg["seed_off"],
                          coast_cfg["levels"])
        h = h * (coast_cfg["floor"] + (1.0 - coast_cfg["floor"]) * c)
    return max(0.0, min(1.0, h))


# ─── 空间温度场（C8 气候区，2026-11-22） ────────────────────
# temp(x, z) = base_temperature ± amp°，低频场决定（λ 10000/3300 格）；
# 消费方再减海拔递减。标量/向量双实现镜像，四路消费方（chunk._generate /
# ui.minimap / worldgen._biome_and_block_pure / pathfinding._climate_fields）
# 统一经此函数——群系掩码链与雪山回归（寒带 temp<−10/−3）由此驱动。
# 新基座：base 为各宇宙种子独有的基准温度（10 + uniform(-5,35)）。

def temperature_spatial(x: float, z: float, seed: int,
                        base_temperature: float) -> float:
    """空间温度场（标量）：base 上叠加低频 ±amp°。"""
    tc = config.NOISE_CFG["temperature"]
    n = fbm_levels_2d(x, z, seed + tc["seed_off"], tc["levels"])
    return base_temperature + (n * 2.0 - 1.0) * tc["amp"]


def temperature_spatial_vec(x, z, seed: int, base_temperature: float):
    """空间温度场（向量化，与标量版逐算术镜像）。"""
    tc = config.NOISE_CFG["temperature"]
    n = fbm_levels_2d_vec(x, z, seed + tc["seed_off"], tc["levels"])
    return base_temperature + (n * 2.0 - 1.0) * tc["amp"]


# ─── 雪线软边（C14，2026-11-22） ────────────────────────────
# 雪盖判定四路单源：硬阈值 temp<2 改为 temp < 2 + ±1.2° 确定性抖动
# （20 格尺度噪声，seed_off 41000），硬雪线变毛线。标量/向量镜像，
# 消费方：chunk._surface_layers / ui.minimap / pathfinding._block_codes /
# worldgen._biome_and_block_pure。

def snow_jitter(x: float, z: float, seed: int) -> float:
    """雪线抖动（±1.2°）：20 格尺度确定性噪声（标量）。"""
    n = fbm_levels_2d(x, z, seed + 41000, [(0.05, 1.0, 0)])
    return (n - 0.5) * 2.4


def snow_jitter_vec(x, z, seed: int):
    """雪线抖动（±1.2°）：20 格尺度确定性噪声（向量化）。"""
    n = fbm_levels_2d_vec(x, z, seed + 41000, [(0.05, 1.0, 0)])
    return (n - 0.5) * 2.4


def snow_cover_at(surface_y, temp, x, z, seed, height) -> bool:
    """雪盖判定（标量，含软边抖动）。"""
    return (surface_y > config.SNOW_SURFACE_RATIO * height
            and temp < 2.0 + snow_jitter(x, z, seed))


def snow_cover_vec(surface_y_arr, temp, x, z, seed, height):
    """雪盖判定（向量化，含软边抖动，与标量版逐算术镜像）。"""
    return ((surface_y_arr > config.SNOW_SURFACE_RATIO * height)
            & (temp < 2.0 + snow_jitter_vec(x, z, seed)))


def tree_jitter(x: float, z: float, seed: int) -> float:
    """林线抖动（格，标量）：20 格尺度确定性噪声 ×±TREE_JITTER_BLOCKS。"""
    n = fbm_levels_2d(x, z, seed + 41200, [(0.05, 1.0, 0)])
    return (n - 0.5) * (2.0 * config.TREE_JITTER_BLOCKS)


def tree_jitter_vec(x, z, seed: int):
    """林线抖动（格，向量化，与标量版逐算术镜像）。"""
    n = fbm_levels_2d_vec(x, z, seed + 41200, [(0.05, 1.0, 0)])
    return (n - 0.5) * (2.0 * config.TREE_JITTER_BLOCKS)


# ─── 各向异性条带山脉（B5，2026-11-23） ─────────────────────
# θ(x,z)：低频慢变方位角（λ~20000 格）；沿 θ 轴慢变、垂直方向快变的
# 拉伸噪声 D → 条带，band=smoothstep(D) 乘到 ④ ridged 的 blend 上：
# 带内山脊成条、带外（floor 低位）山脊关闭 → 平原/丘陵。
# 纯 (x,z,seed) 函数 → chunk 独立生成不变式保持。缺省 floor=1.0 恒等。

def _band_theta(x: float, z: float, seed: int, band_cfg) -> float:
    """方位角 θ（弧度）：低频 fbm × 2π（标量）。"""
    a = fbm_levels_2d(x, z, seed + band_cfg["azimuth_seed_off"],
                      band_cfg["azimuth_levels"])
    return a * (2.0 * math.pi)


def _band_theta_vec(x, z, seed: int, band_cfg):
    """方位角 θ（弧度，向量化）。"""
    a = fbm_levels_2d_vec(x, z, seed + band_cfg["azimuth_seed_off"],
                          band_cfg["azimuth_levels"])
    return a * (2.0 * math.pi)


def band_profile(x, z, seed: int, band_cfg):
    """带 profile（标量）∈ [detail_floor, 1]：带内 1、带外 detail_floor。"""
    th = _band_theta(x, z, seed, band_cfg)
    aniso = band_cfg.get("anisotropy", 1.0)
    u = x * math.cos(th) - z * math.sin(th)
    v = (x * math.sin(th) + z * math.cos(th)) * aniso
    d = fbm_levels_2d(u, v, seed + band_cfg["stretch_seed_off"],
                      band_cfg["stretch_levels"])
    lo = band_cfg.get("lo", 0.45)
    hi = band_cfg.get("hi", 0.62)
    if hi > lo:
        t = max(0.0, min(1.0, (d - lo) / (hi - lo)))
    elif hi == lo:
        t = 1.0 if d >= lo else 0.0
    else:
        t = 1.0
    t = t * t * (3.0 - 2.0 * t)                      # smoothstep
    fl = band_cfg.get("detail_floor", 1.0)
    return fl + (1.0 - fl) * t


def band_profile_vec(x, z, seed: int, band_cfg):
    """带 profile（向量化，与标量版逐算术镜像）。"""
    th = _band_theta_vec(x, z, seed, band_cfg)
    aniso = band_cfg.get("anisotropy", 1.0)
    u = x * np.cos(th) - z * np.sin(th)
    v = (x * np.sin(th) + z * np.cos(th)) * aniso
    d = fbm_levels_2d_vec(u, v, seed + band_cfg["stretch_seed_off"],
                          band_cfg["stretch_levels"])
    lo = band_cfg.get("lo", 0.45)
    hi = band_cfg.get("hi", 0.62)
    if hi > lo:
        t = np.clip((d - lo) / (hi - lo), 0.0, 1.0)
    elif hi == lo:
        t = (d >= lo).astype(np.float64)
    else:
        t = np.ones_like(d)
    t = t * t * (3.0 - 2.0 * t)
    fl = band_cfg.get("detail_floor", 1.0)
    return fl + (1.0 - fl) * t


# ─── 河谷地形（B6′, 2026-11-23） ─────────────────────────────
# 复用带结构：各向异性拉伸场 D（与 bands 同构，θ/anisotropy/levels 独立
# 配置）的低值带 = 山带间峡谷走廊——谷带窗内分布稳定（各向异性保证窗内
# 横跨多带，避开了"绝对阈值跨窗漂移"：单频/双场差分实测均不稳定）。
# 纯 (x,z,seed) 函数 → chunk 独立生成不变式保持。缺省 depth=0.0 恒等。

def valley_profile(x: float, z: float, seed: int, vc) -> float:
    """谷深 profile（标量）∈ [0,1]：带间谷线 1、带内 0。"""
    th = _band_theta(x, z, seed, vc)
    aniso = vc.get("anisotropy", 1.0)
    u = x * math.cos(th) - z * math.sin(th)
    v = (x * math.sin(th) + z * math.cos(th)) * aniso
    d = fbm_levels_2d(u, v, seed + vc["stretch_seed_off"],
                      vc["stretch_levels"])
    lo = vc.get("lo", 0.30)
    hi = vc.get("hi", 0.50)
    if hi > lo:
        t = max(0.0, min(1.0, (hi - d) / (hi - lo)))
    elif hi == lo:
        t = 1.0 if d <= lo else 0.0
    else:
        t = 0.0
    return t * t * (3.0 - 2.0 * t)


def valley_profile_vec(x, z, seed: int, vc):
    """谷深 profile（向量化，与标量版逐算术镜像）。"""
    th = _band_theta_vec(x, z, seed, vc)
    aniso = vc.get("anisotropy", 1.0)
    u = x * np.cos(th) - z * np.sin(th)
    v = (x * np.sin(th) + z * np.cos(th)) * aniso
    d = fbm_levels_2d_vec(u, v, seed + vc["stretch_seed_off"],
                          vc["stretch_levels"])
    lo = vc.get("lo", 0.30)
    hi = vc.get("hi", 0.50)
    if hi > lo:
        t = np.clip((hi - d) / (hi - lo), 0.0, 1.0)
    elif hi == lo:
        t = (d <= lo).astype(np.float64)
    else:
        t = np.zeros_like(d)
    return t * t * (3.0 - 2.0 * t)


# ─── 河流（B6+B7 Stage 2，2026-11-23） ───────────────────────
# 河线 = 河源场 F 相对 0.5 的零交叉（邻格变号）——结构相对量、跨窗稳定，
# 绕开 §15.4 的窗级绝对阈值漂移。河线格视为浅水（涉水减速 + 沿流场漂移）。
# v1 不刻挖地形（河槽沟廓后续）；流场 B 决定下游符号（沿切线 B 下降侧）。

def river_flow_at(x: float, z: float, seed: int, rc):
    """(is_river, fx, fz)：河线判定 + 河道流向（切线×下游符号，单位向）。

    标量版（漂移/纯查询热路径单点用；5 次 fbm）。
    """
    lv = rc["levels"]
    s0 = seed + rc["seed_off"]
    f_c = fbm_levels_2d(x, z, s0, lv)
    f_xm = fbm_levels_2d(x - 1, z, s0, lv)
    f_xp = fbm_levels_2d(x + 1, z, s0, lv)
    f_zm = fbm_levels_2d(x, z - 1, s0, lv)
    f_zp = fbm_levels_2d(x, z + 1, s0, lv)
    is_line = ((f_c - 0.5) * (f_xm - 0.5) < 0.0
               or (f_c - 0.5) * (f_xp - 0.5) < 0.0
               or (f_c - 0.5) * (f_zm - 0.5) < 0.0
               or (f_c - 0.5) * (f_zp - 0.5) < 0.0)
    if not is_line:
        return False, 0.0, 0.0
    gx = (f_xp - f_xm) * 0.5
    gz = (f_zp - f_zm) * 0.5
    tx, tz = -gz, gx
    n = math.hypot(tx, tz)
    if n < 1e-9:
        return True, 0.0, 0.0
    tx /= n
    tz /= n
    bs = seed + rc["flow_seed_off"]
    blv = rc["flow_levels"]
    b_along = (fbm_levels_2d(x + tx, z + tz, bs, blv)
               - fbm_levels_2d(x - tx, z - tz, bs, blv))
    sign = 1.0 if b_along < 0.0 else -1.0
    return True, tx * sign, tz * sign


def river_line_vec(x, z, seed: int, rc):
    """河线掩码（向量化，含 line_pad 膨胀）。漂移/寻路/统计用。"""
    f = fbm_levels_2d_vec(x, z, seed + rc["seed_off"], rc["levels"])
    m = np.zeros_like(f, dtype=bool)
    m[1:, :] |= (f[1:, :] - 0.5) * (f[:-1, :] - 0.5) < 0.0     # x 向交叉
    m[:, 1:] |= (f[:, 1:] - 0.5) * (f[:, :-1] - 0.5) < 0.0     # z 向交叉
    for _ in range(int(rc.get("line_pad", 0))):
        m = (m | np.roll(m, 1, 0) | np.roll(m, -1, 0)
             | np.roll(m, 1, 1) | np.roll(m, -1, 1))
    return m


def _ij_unit_grid(x, z):
    """识别"ij 索引、单位步长"的规则网格，返回 (x0, z0, nx, nz)；否则 None。

    只用于 river_wet_vec 的加速路径：规则网格上 x±1 / z±1 的邻点就是扩展
    一圈后的切片，可把 5 次完整 FBM 合并成 1 次。判定失败退回逐点实现。
    """
    xa = np.asarray(x)
    za = np.asarray(z)
    if xa.ndim != 2 or za.ndim != 2 or xa.shape != za.shape:
        return None
    nx, nz = xa.shape
    if nx < 1 or nz < 1:
        return None
    x0 = xa[0, 0]
    z0 = za[0, 0]
    if not np.array_equal(xa, x0 + np.arange(nx).reshape(-1, 1)):
        return None
    if not np.array_equal(za, z0 + np.arange(nz).reshape(1, -1)):
        return None
    return float(x0), float(z0), nx, nz


def river_wet_vec(x, z, seed: int, rc, radius: float = 3.0):
    """(core, trough)：河线核格 + 沟槽 profile（向量，跨块一致）。

    - core：零交叉**核格**（无膨胀）——用 ±1 真实邻格判定交叉，与标量
      river_flow_at 的 is_line 逐格一致（v1 的 river_line_vec 用盘内邻格，
      跨块边界的交叉两邻块都检测不到 → 湿带在块界断开；水方块渲染必须
      用本函数，避免每 16 格一个缺口）。
    - trough ∈ [0,1]：到河线的**噪声空间距离** dist=|F−0.5|/|∇F|（≈格数）
      沿半径 smoothstep 降 0 → 沿河线光滑沟槽（v2 刻挖用）。
    纯 (x,z,seed) 函数。

    FBM 是逐坐标确定性的：输入为 ij 单位步长规则网格时，先在四周扩展一圈
    的网格上算一次 F，再用切片取 f / ±1 邻点（结果与 5 次独立 FBM 逐位
    相同），区块生成的河谷开销约降到 1/3。非规则输入保持原逐点计算。
    """
    s0 = seed + rc["seed_off"]
    lv = rc["levels"]
    grid = _ij_unit_grid(x, z)
    if grid is not None:
        x0, z0, nx, nz = grid
        xb = np.arange(x0 - 1.0, x0 + nx + 1.0, dtype=np.float64)
        zb = np.arange(z0 - 1.0, z0 + nz + 1.0, dtype=np.float64)
        Xp, Zp = np.meshgrid(xb, zb, indexing='ij')
        F = fbm_levels_2d_vec(Xp, Zp, s0, lv)
        f = F[1:-1, 1:-1]
        fp = F[2:, 1:-1]
        fm = F[:-2, 1:-1]
        gp = F[1:-1, 2:]
        gm = F[1:-1, :-2]
    else:
        f = fbm_levels_2d_vec(x, z, s0, lv)
        fp = fbm_levels_2d_vec(x + 1, z, s0, lv)
        fm = fbm_levels_2d_vec(x - 1, z, s0, lv)
        gp = fbm_levels_2d_vec(x, z + 1, s0, lv)
        gm = fbm_levels_2d_vec(x, z - 1, s0, lv)
    d = f - 0.5
    core = (((d * (fp - 0.5)) < 0.0) | ((d * (fm - 0.5)) < 0.0)
            | ((d * (gp - 0.5)) < 0.0) | ((d * (gm - 0.5)) < 0.0))
    gx = (fp - fm) * 0.5
    gz = (gp - gm) * 0.5
    n = np.hypot(gx, gz)
    dist = np.where(n > 1e-9, np.abs(d) / np.maximum(n, 1e-9),
                    np.full_like(n, 1e9))
    t = np.clip((radius - dist) / radius, 0.0, 1.0)
    trough = t * t * (3.0 - 2.0 * t)
    return core, trough


def river_trough(x: float, z: float, seed: int, rc, radius: float = 3.0) -> float:
    """河槽 profile（标量，与 river_wet_vec 的 trough 逐算术镜像；natural_height
    标量/向量逐位一致必需）。"""
    s0 = seed + rc["seed_off"]
    lv = rc["levels"]
    f = fbm_levels_2d(x, z, s0, lv)
    fp = fbm_levels_2d(x + 1, z, s0, lv)
    fm = fbm_levels_2d(x - 1, z, s0, lv)
    gp = fbm_levels_2d(x, z + 1, s0, lv)
    gm = fbm_levels_2d(x, z - 1, s0, lv)
    d = f - 0.5
    gx = (fp - fm) * 0.5
    gz = (gp - gm) * 0.5
    n = math.hypot(gx, gz)
    if n > 1e-9:
        dist = abs(d) / n
    else:
        dist = 1e9
    t = max(0.0, min(1.0, (radius - dist) / radius))
    return t * t * (3.0 - 2.0 * t)


# ─── 内陆湖（缺失清单 7 号，2026-11-23） ─────────────────────
# 湖池 = 湿度高 ∧ 干地 ∧ 洼盆：h < ±sample 环最小（结构相对量，跨窗稳定）。
# 湖面 = 地表 + fill 格（浅水，全可涉）。纯 (x,z,seed)；向量版供 chunk /
# minimap / 寻路（各自传入已有网格），标量版在 worldgen（复用高度缓存）。

def lake_ring_min_vec(hp, sample: int):
    """环最小（向量）：hp 为 (N+2S, N+2S) 填充高度网格 → 返回同形环最小。

    填充网格在 ±sample 处是**真实**地形高度（消费者用自然高度在填充坐标上
    重采样），环采样因此不跨界、无 roll 回绕污染（与 lake_mask_vec 约定：
    hp 中心 N×N = x/z 网格本身）。
    """
    m = np.minimum.reduce([
        np.minimum(np.roll(hp, sample, 0), np.roll(hp, -sample, 0)),
        np.minimum(np.roll(hp, sample, 1), np.roll(hp, -sample, 1)),
    ])
    return m


def lake_mask_vec(hp, moist, lc, sample_px=None):
    """湖池掩码（向量）。hp (N+2S)² 填充高度、moist (N,M) 湿度、lc lakes 配置。

    返回 (N,M)：干地 ∧ 湿度 > lc.moist ∧ h < ±sample 环最小。
    sample_px：环半径像素覆盖（minimap 步长 > 1 时像素级环 ≠ 格级环，
    按 round(sample/step) 传；缺省 = lc.sample 格）。支持矩形网格
    （寻路走廊 w×h）。
    """
    sample = int(sample_px if sample_px is not None else lc.get("sample", 6))
    P = sample
    ring = lake_ring_min_vec(hp, P)
    ni, nj = moist.shape[0], moist.shape[1]
    h_center = hp[P:P + ni, P:P + nj]
    basin = h_center < ring[P:P + ni, P:P + nj]
    return (h_center >= config.OCEAN_H) & (moist > lc.get("moist", 0.6)) & basin


def lake_fill_ratio(lc) -> float:
    """湖水柱归一化深度（fill 格 / 世界高度）。"""
    return float(lc.get("fill", 2.0)) / config.WORLD_HEIGHT


# 大本营平整高度的缓存：key = (base_x, base_z, seed)。
# 平均一圈需要上百次标量噪声采样（~1ms），而 _get_height_with_base_override
# 会被刷怪点/路径逻辑逐格调用，不缓存会把这成本乘上调用次数。
# value = 平整圆盘高度；ocean = 该种子大本营是否落海（决定基地岛半径）。
_BASE_CENTER_HEIGHT_CACHE: dict = {}

# O1-02：判海不能只看平整内盘（r<BASE_RADIUS+3）均值。"勉强非海洋"的碎岸种子
# 内盘均值 0.005~0.02 微超 OCEAN_H，被判陆地不垫岛，但 base 实际是海面沙洲、
# 周边以海洋为主 → 开局 0 刷怪点。故内盘判陆后，再加一条碎岸兜底：内盘均值仍
# 极低（< _BASE_COASTAL_INNER_MAX）且更大半径外环（r∈[内盘, _BASE_OCEAN_PROBE_RADIUS)）
# 陆地占比 < _BASE_COASTAL_LAND_FRAC → 判为海洋（走基地岛分支）。
# 实测 1..300：真海洋种子内盘本已 <OCEAN_H 不受影响；该兜底只翻碎岸种子
# 68/74/77/148（外环陆地占比 0.38~0.65、内盘 <0.02）；正常陆地种子外环占比
# ≥0.825（下一个海岸种子 225）乃至 ≈1.0，不会被误判。步长 _BASE_OCEAN_PROBE_STEP 降本。
# （第一批 OCEAN_H 抬到 0.04 后：内盘 <0.04 直接判海洋走基地岛，本兜底
# 覆盖的碎岸带 [0.02, 0.04) 已并入海洋——此分支变为死分支，常量与注释保留作历史。）
_BASE_OCEAN_PROBE_RADIUS = 40.0
_BASE_COASTAL_INNER_MAX = 0.02
_BASE_COASTAL_LAND_FRAC = 0.8
_BASE_OCEAN_PROBE_STEP = 2


def base_island_is_ocean(base_x: int, base_z: int, seed: int) -> bool:
    """大本营是否落海（base_center_height 自然值 < OCEAN_H）。结果随高度缓存。"""
    base_island_radius(base_x, base_z, seed)
    key = (base_x, base_z, seed)
    return _BASE_CENTER_HEIGHT_CACHE[key][1]


def base_island_radius(base_x: int, base_z: int, seed: int) -> float:
    """大本营平整/基地岛半径（世界高度共享源，chunk 与 worldgen 必须同源）。

    陆地种子（base_center_height 自然值 ≥ OCEAN_H）→ BASE_RADIUS+3（原值，
    保证陆地种子世界生成零变化）；海洋种子（原本落海）→ 放大到
    BASE_ISLAND_RADIUS，把基地周边整片垫成陆地（N2-01：否则刷怪点粗格
    _is_land_pure 判海、宝箱判 ocean，世界不可玩）。
    """
    key = (base_x, base_z, seed)
    cached = _BASE_CENTER_HEIGHT_CACHE.get(key)
    if cached is not None:
        return (config.BASE_ISLAND_RADIUS if cached[1]
                else config.BASE_RADIUS + 3)
    _compute_base_center_height(base_x, base_z, seed)
    cached = _BASE_CENTER_HEIGHT_CACHE[key]
    return (config.BASE_ISLAND_RADIUS if cached[1]
            else config.BASE_RADIUS + 3)


def _compute_base_center_height(base_x: int, base_z: int, seed: int):
    """计算并缓存 (平整高度, 是否落海)。见 base_center_height。"""
    key = (base_x, base_z, seed)
    radius = config.BASE_RADIUS + 3
    r = int(math.ceil(radius))
    total = 0.0
    count = 0
    for dx in range(-r, r + 1):
        for dz in range(-r, r + 1):
            if math.hypot(dx, dz) < radius:
                total += natural_height(base_x + dx, base_z + dz, seed)
                count += 1
    value = total / count
    ocean = value < config.OCEAN_H
    if not ocean and value < _BASE_COASTAL_INNER_MAX:
        # O1-02：内盘均值勉强非海洋（仍极低）的碎岸种子，再看更大半径的陆地
        # 占比兜底。base 实际周边以海洋为主（陆地占比低）→ 判海洋，垫基地岛
        # 保证开局可玩；正常陆地种子外环陆地占比高，不受影响。
        r_probe = int(math.ceil(_BASE_OCEAN_PROBE_RADIUS))
        r_inner = radius  # 平整内盘半径（已判陆，排除在探针外环之外）
        land = 0
        probe_count = 0
        step = _BASE_OCEAN_PROBE_STEP
        for dx in range(-r_probe, r_probe + 1, step):
            for dz in range(-r_probe, r_probe + 1, step):
                d = math.hypot(dx, dz)
                if d < _BASE_OCEAN_PROBE_RADIUS and d >= r_inner:
                    probe_count += 1
                    if natural_height(base_x + dx, base_z + dz, seed) >= config.OCEAN_H:
                        land += 1
        if probe_count > 0 and (land / probe_count) < _BASE_COASTAL_LAND_FRAC:
            ocean = True
    if ocean:
        # N2-01：大本营落海的种子把平整高度垫到陆地（BASE_ISLAND_HEIGHT），
        # 使 chunk 渲染 / worldgen 纯查询 / 群系掩码链（h<OCEAN_H→ocean）
        # 三路同源判陆——biome、水面、表面方块自然跟随，无 split-brain。
        value = config.BASE_ISLAND_HEIGHT
    _BASE_CENTER_HEIGHT_CACHE[key] = (value, ocean)


def base_center_height(base_x: int, base_z: int, seed: int) -> float:
    """大本营平整区的高度：取周围自然高度的平均值。

    取样半径与平整半径相同（BASE_RADIUS + 3）—— 平台高度即该圆盘内
    自然高度的均值，再据此把圆盘内平整成同一高度。
    chunk._generate 与 world._get_height_with_base_override 共用同一实现。

    N2-01：均值 < OCEAN_H（大本营落海）时垫到 BASE_ISLAND_HEIGHT 成陆地，
    陆地种子（均值 ≥ OCEAN_H）逐位不变。
    """
    key = (base_x, base_z, seed)
    cached = _BASE_CENTER_HEIGHT_CACHE.get(key)
    if cached is not None:
        return cached[0]
    _compute_base_center_height(base_x, base_z, seed)
    return _BASE_CENTER_HEIGHT_CACHE[key][0]


# 7.6.1 渲染缓存稳定键：区块实例唯一 id（仅渲染缓存用；非存档字段、不进 sim
# 语义、不参与确定性——golden 无感知）。
_CHUNK_RENDER_UIDS = itertools.count(1)


class Chunk:
    """
    16x16 地形区块。
    确定性生成：同一种子 + 同一坐标 → 同一区块。
    生成使用 numpy 向量化。
    """

    def __init__(self, cx: int, cz: int, seed: int, height: int,
                 base_temperature: float, moisture_base: float,
                 base_x: int, base_z: int):
        self.cx = cx
        self.cz = cz
        self.size = config.CHUNK_SIZE
        self.height = height
        self.seed = seed
        self.base_temperature = base_temperature
        self.moisture_base = moisture_base
        self.base_x = base_x
        self.base_z = base_z

        # 全局偏移
        self.gx = cx * self.size
        self.gz = cz * self.size

        # 数据
        self.terrain_flat = bytearray()
        self.biomes = []
        self.temperatures = []
        self.surface_height = []
        self.props = []
        self.max_y = 0
        self._ocean_cols = None
        self._river_water = None    # 内陆水列掩码（河线核格 & 干地）
        self._lake_water = None     # 内陆水列掩码（湖池 & 干地）
        self._ore_ready = False

        # 仅渲染缓存用（7.6.1）：区块卸载重建后 render_uid 必变，杜绝渲染层
        # `id(chunk)` 复用命中旧道具缓存画出已不存在的 prop。二者均非存档字段、
        # 不进 sim 语义、不参与确定性（golden 无感知）。
        self.render_uid = next(_CHUNK_RENDER_UIDS)
        self.props_revision = 0
        self._generate()

    def _generate(self):
        """确定性生成本区块的地形（numpy 向量化）"""
        size = self.size
        height = self.height
        gx = self.gx
        gz = self.gz

        # ─── 1. 坐标网格 ──────────────────────────────────
        x, z = self._coord_grid(size, gx, gz)

        # ─── 2. 高度图（多级噪声，参数见 config.NOISE_CFG["height"]）
        # 在 ±S 填充网格上计算（湖池"洼盆"需 ±sample 环采样，跨界正确）；
        # 环采样的自然高度必须与区块内同源（同一 pipeline 一次性算完再切片）。
        lc = config.NOISE_CFG.get("lakes") or {}
        S = int(lc.get("sample", 6))
        N = size + 2 * S
        xp = gx - S + np.arange(N, dtype=np.float64)
        zp = gz - S + np.arange(N, dtype=np.float64)
        Xp, Zp = np.meshgrid(xp, zp, indexing='ij')
        # 河谷刻挖已在此次高度计算内部做过；河核一并带出，4b 直接复用，
        # 不再对同一网格重算一遍 river_wet_vec（结果逐位相同）。
        hp, river_core_p = natural_height_vec(Xp, Zp, self.seed,
                                              return_river=True)

        # ─── 3. 湿度（多级噪声，见 config.NOISE_CFG["moisture"]；填充同网格）──
        moistp = self._moisture_field(Xp, Zp)

        # ─── 4. 大本营区域平整（填充网格上 → 湖环样本与区块内同源填平）──
        hp, moistp, oceanp = self._base_flatten(Xp, Zp, hp, moistp)
        h = hp[S:S + size, S:S + size]
        moisture = moistp[S:S + size, S:S + size]
        self._ocean_cols = oceanp[S:S + size, S:S + size]

        # ─── 4b. 内陆水掩码（河线核格 + 湖池，均在干地上；基地平整盘内排除）──
        dist_to_base = np.sqrt((x - self.base_x) ** 2 + (z - self.base_z) ** 2)
        in_base = dist_to_base < base_island_radius(self.base_x, self.base_z,
                                                    self.seed)
        rc = config.NOISE_CFG["height"].get("rivers") or {}
        if rc and rc.get("wet", True):
            if river_core_p is not None:
                # 填充网格上的河核切片即区块内的逐格结果（逐坐标确定性）。
                core = river_core_p[S:S + size, S:S + size]
            else:
                core, _ = river_wet_vec(x, z, self.seed, rc,
                                        float(rc.get("trough_radius", 3.0)))
            self._river_water = core & (h >= config.OCEAN_H) & ~in_base
        if lc:
            lakep = lake_mask_vec(hp, moisture, lc)
            self._lake_water = lakep & ~in_base

        # ─── 5. 高度 & 温度 ───────────────────────────────
        altitude = h * height
        temp = (temperature_spatial_vec(x, z, self.seed,
                                        self.base_temperature)
                - altitude * config.TEMPERATURE_LAPSE_RATE)

        # ─── 6. 生物群系判定（掩码链单真源：biomes.biome_mask_chain）──
        biome_arr = self._biome_grid(h, altitude, temp, moisture, height, size,
                                     x, z)

        # ─── 7. 表面高度 & 表面方块 ──────────────────────
        surface_y_arr, surface_blocks, underground_blocks = (
            self._surface_layers(size, height, altitude, temp, h, biome_arr,
                                 x, z))

        # ─── 9. 构建 3D 区块数组 ──────────────────────────
        blocks = self._build_blocks(size, height, self.max_y, surface_y_arr,
                                    underground_blocks, surface_blocks)

        # ─── 10. 写入平坦数组 ─────────────────────────────
        # terrain_flat 布局: [lx * (size * height) + lz * height + y]
        # blocks 布局:       [lx, lz, y]
        # C 顺序 reshape 正好匹配
        self.terrain_flat = bytearray(blocks.reshape(-1))

        # ─── 11. 存储元数据 ───────────────────────────────
        self.biomes = biome_arr.tolist()
        self.temperatures = temp.tolist()
        self.surface_height = surface_y_arr.tolist()

    def _coord_grid(self, size, gx, gz):
        """生成 [size, size] 的世界坐标网格（段 1：坐标网格）。"""
        x_vals = gx + np.arange(size, dtype=np.float64)
        z_vals = gz + np.arange(size, dtype=np.float64)
        return np.meshgrid(x_vals, z_vals, indexing='ij')  # [size, size]

    def _moisture_field(self, x, z):
        """生成湿度场（段 3：多级噪声，见 config.NOISE_CFG["moisture"]）。"""
        m_cfg = config.NOISE_CFG["moisture"]
        return fbm_levels_2d_vec(x, z, self.seed + m_cfg.get("base_seed", 0),
                                 m_cfg["levels"])

    def _base_flatten(self, x, z, h, moisture):
        """大本营区域平整，返回平整后的高度/湿度与海洋列掩码（段 4）。

        N2-01：平整半径用 base_island_radius（陆地种子 BASE_RADIUS+3 原值；
        海洋种子放大到 BASE_ISLAND_RADIUS 成"基地岛"），高度取 base_center_
        height（海洋种子已垫成陆地），故基地岛整片判陆、biome/水面/表面方块
        随高度自然跟随。
        """
        # 不强制海拔：取大本营中心的自然高度/湿度填满半径内，基地坐落在
        # 其自然地形高度上。温度由平整后的高度推导，不再单独覆盖。
        m_cfg = config.NOISE_CFG["moisture"]
        flatten_radius = base_island_radius(self.base_x, self.base_z, self.seed)
        dist_to_base = np.sqrt((x - self.base_x) ** 2 + (z - self.base_z) ** 2)
        in_base_area = dist_to_base < flatten_radius
        h_base = base_center_height(self.base_x, self.base_z, self.seed)
        m_base = fbm_levels_2d(self.base_x, self.base_z,
                               self.seed + m_cfg.get("base_seed", 0),
                               m_cfg["levels"])
        h = np.where(in_base_area, h_base, h)
        moisture = np.where(in_base_area, m_base, moisture)
        return h, moisture, h < config.OCEAN_H

    def _biome_grid(self, h, altitude, temp, moisture, height, size, x, z):
        """生物群系判定（段 6，掩码链单真源：biomes.biome_mask_chain）。"""
        # 与 _ocean_cols 阈值一致（config.OCEAN_H），渲染/群系/纯查询三路
        # 由同一函数驱动，不再出现沿岸格"渲染海水但 get_biome 说 plains"。
        biome_arr = np.full((size, size), "plains", dtype=object)
        for mask, biome_name in biome_mask_chain(
                h, altitude, temp, moisture, height,
                forest_jitter=tree_jitter_vec(x, z, self.seed)):
            biome_arr[mask] = biome_name
        return biome_arr

    def _surface_layers(self, size, height, altitude, temp, h, biome_arr,
                        x, z):
        """表面高度/表面方块/近表层方块，并写入 self.max_y（段 7）。"""
        surface_y_arr = np.floor(altitude).astype(np.int32)  # [size, size]
        # 饱和列（h_raw^0.7 ≥1 → altitude==height）会得到 surface_y==height，
        # 越界（有效格 [0,height)）：表面方块永不写入（col_pos==0 需 y==height，
        # 落在 blocks[:,:,:max_y] 之外）、surface_height 越界、峰顶不可采/建。
        # 夹到最高有效格 height-1，保证表面方块落地、列顶在界内（history#BUG-019）；
        # ui.minimap.compute_surface_blocks 同样夹到 height-1（history#BUG-116），
        # 饱和列由此取群系表面方块，minimap 与 3D 一致。
        surface_y_arr = np.minimum(surface_y_arr, height - 1)
        max_y = min(height, int(surface_y_arr.max()) + 7)
        # 恒定海平面（history#BUG-007）需要 y 轴覆盖到 sea_top，否则沿岸区块（海底浅）
        # 的 max_y 装不下水面格
        if self._ocean_cols is not None and self._ocean_cols.any():
            max_y = max(max_y, min(height, int(config.OCEAN_H * height) + 2))
        max_y = max(1, max_y)
        self.max_y = max_y

        # 表面方块：按生物群系映射
        surface_blocks = np.zeros((size, size), dtype=np.uint8)
        for biome_name, block_id in BIOME_SURFACE_BLOCK.items():
            surface_blocks[biome_arr == biome_name] = block_id

        # 近表层地下方块：按生物群系映射（history#BUG-120，消费 biomes.underground_block）
        underground_blocks = np.zeros((size, size), dtype=np.uint8)
        for biome_name, block_id in BIOME_UNDERGROUND_BLOCK.items():
            underground_blocks[biome_arr == biome_name] = block_id

        # 高海拔寒冷 → 雪覆盖（C14 软边：阈值按格抖动 ±1.2°，硬线变毛线）
        snow_cover = snow_cover_vec(surface_y_arr, temp, x, z, self.seed,
                                    height)
        surface_blocks[snow_cover] = BLOCK_ID['snow']

        # 低海拔草地 → 沙
        low_grass = (h < 0.25) & (surface_blocks == BLOCK_ID['grass'])
        surface_blocks[low_grass] = BLOCK_ID['sand']

        # 内陆水（河/湖）柱：床面涂沙（河床/湖底沙滩；在雪/低草之后覆盖，
        # 水体语义优先于地表材质——与海洋柱"水顶之下为沙"同口径）
        inland = np.zeros((size, size), dtype=bool)
        if self._river_water is not None:
            inland |= self._river_water
        if self._lake_water is not None:
            inland |= self._lake_water
        if inland.any():
            surface_blocks[inland] = BLOCK_ID['sand']

        return surface_y_arr, surface_blocks, underground_blocks

    def _build_blocks(self, size, height, max_y, surface_y_arr,
                      underground_blocks, surface_blocks):
        """构建 3D 区块数组：海洋/陆地柱按掩码回填并写基岩（段 9）。"""
        # blocks[lx, lz, y]
        blocks = np.zeros((size, size, height), dtype=np.uint8)
        b = blocks[:, :, :max_y]
        # col_pos 用 int16：高度 <= WORLD_HEIGHT(2048)，差值不会溢出；
        # 内存带宽减半，且 y=0 最终会被基岩覆盖，无需 valid 掩码。
        yy = np.arange(max_y, dtype=np.int16)[None, None, :]
        col_pos = yy - surface_y_arr.astype(np.int16, copy=False)[:, :, None]
        ocean_cols = self._ocean_cols
        if ocean_cols.any():
            is_ocean = ocean_cols[:, :, None]
            non_ocean = ~is_ocean
            b[(col_pos < 0) & is_ocean] = BLOCK_ID['stone']
            b[(col_pos >= 0) & (col_pos <= 1) & is_ocean] = BLOCK_ID['sand']
            # 海面锚定恒定海平面而非海底：原实现水位 = 海底+6，随海底抬升，
            # 造成沿岸水墙高于滩面、深海水位低于近岸（history#BUG-007）。
            # 海平面取海/陆阈值 config.OCEAN_H 对应的高度 floor(OCEAN_H*height)，
            # 水顶面与相邻滩面（h≥OCEAN_H → surface_y≥10）齐平，不再淹岸。
            sea_top = int(config.OCEAN_H * height)
            # 浅洋柱（surface_y ∈ {sea_top-1, sea_top}）原 water 掩码
            # [surface_y+2, sea_top] 为空 → 干沙无水、看着像陆地（history#BUG-118）。
            # 保底：每根海洋柱在 y==sea_top 处恒为水（col_pos 0..1 的海床沙
            # 仍在水面之下）；深洋柱仍由 col_pos>=2 掩码覆盖，并集后不变。
            water = ((col_pos >= 2) & (yy <= sea_top) | (yy == sea_top)) & is_ocean
            b[water] = BLOCK_ID['water']
            deep = (col_pos < -3) & non_ocean
            dirt = (col_pos >= -3) & (col_pos < 0) & non_ocean
            surf = (col_pos == 0) & non_ocean
        else:
            # 常见情况：无海洋列，跳过全部海洋掩码/赋值（省约 0.5ms）。
            deep = col_pos < -3
            dirt = (col_pos >= -3) & (col_pos < 0)
            surf = col_pos == 0
        b[deep] = BLOCK_ID['stone']
        # 近表层泥土带按群系 underground_block（history#BUG-120）：沙漠→沙、雪原→冰、
        # 山脉→石、其余→泥土；深层（col_pos<-3）恒为石头；海洋柱走上面的
        # 显式路径（石头/沙/水），不用 underground_block。
        np.copyto(b, underground_blocks[:, :, None], where=dirt)
        np.copyto(b, surface_blocks[:, :, None], where=surf)
        # 内陆水（河/湖，2026-11-23）：水方块填在地表 +1..+2（浅 2 格，全可涉）。
        # 河槽由 natural_height ⑨b 刻挖，水在槽底；湖池在洼盆。床面已涂沙
        # （_surface_layers），上与海洋柱"水顶之下为沙"同口径。
        inland = np.zeros((size, size), dtype=bool)
        if self._river_water is not None:
            inland |= self._river_water
        if self._lake_water is not None:
            inland |= self._lake_water
        if inland.any():
            b[(col_pos >= 1) & (col_pos <= 2) & inland[:, :, None]] = \
                BLOCK_ID['water']
        b[:, :, 0] = BLOCK_ID['bedrock']
        return blocks

    def _ensure_ore(self):
        """Generate ore blocks on first deep-block access."""
        if self._ore_ready:
            return
        size = self.size
        height = self.height
        max_y = self.max_y
        if max_y <= 4 or self._ocean_cols is None:
            self._ore_ready = True
            return

        surface_y = np.asarray(self.surface_height, dtype=np.int32)
        x_vals = self.gx + np.arange(size, dtype=np.float64)
        z_vals = self.gz + np.arange(size, dtype=np.float64)
        x, z = np.meshgrid(x_vals, z_vals, indexing='ij')
        ore_cfg = config.NOISE_CFG["ore"]
        yy = np.arange(max_y, dtype=np.int32)[None, None, :]
        y_ore = (np.arange(max_y, dtype=np.float64) * 0.3)[None, None, :]
        ore_noise = fbm_levels_2d_vec(
            np.broadcast_to((x * 0.5)[:, :, None], (size, size, max_y)),
            np.broadcast_to((z * 0.5)[:, :, None], (size, size, max_y)) + y_ore,
            self.seed + ore_cfg.get("base_seed", 0),
            ore_cfg["levels"],
        )
        # 矿带门控（15 号，2026-11-22）：band 独立横向低频场，rich=
        # smoothstep(lo→hi) 作乘法门 → 带内产量正常、带外接近 0，矿成"带"。
        # 缺 band 键 → 逐位等旧（乘恒等 1.0）。
        band_cfg = ore_cfg.get("band")
        if band_cfg is not None and band_cfg.get("floor", 0.0) < 1.0:
            b = fbm_levels_2d_vec(
                x * 0.5, z * 0.5,
                self.seed + ore_cfg.get("base_seed", 0) + band_cfg["seed_off"],
                band_cfg["levels"])
            blo = band_cfg.get("lo", 0.30)
            bhi = band_cfg.get("hi", 0.55)
            if bhi > blo:
                rich = np.clip((b - blo) / (bhi - blo), 0.0, 1.0)
            elif bhi == blo:
                rich = (b >= blo).astype(np.float64)     # 退化：阶跃
            else:
                rich = np.ones_like(b)                    # 非法区间：不门控
            rich = rich * rich * (3.0 - 2.0 * rich)       # smoothstep
            fl = band_cfg.get("floor", 0.0)
            ore_noise = ore_noise * (fl + (1.0 - fl) * rich[:, :, None])
        # 25 号 矿带挂山脉（2026-11-23）：mountain_bias>0 → 再乘
        # (1−bias) + bias·B5band_profile —— 矿沿各向异性山脉带富集
        # （带内 ×1、带外 ×(1−bias+bias·floor)），带外保留少量产出不杀矿带
        # 基线；0/缺省，或带门关闭（floor=1.0 恒等）→ 乘恒等 1.0（逐位等旧）。
        mb = 0.0
        if band_cfg is not None and band_cfg.get("floor", 0.0) < 1.0:
            mb = band_cfg.get("mountain_bias", 0.0)
        if mb > 0.0:
            b5 = config.NOISE_CFG["height"].get("bands")
            if b5 is not None and b5.get("detail_floor", 1.0) < 1.0:
                bp = band_profile_vec(x, z, self.seed, b5)
                ore_noise = ore_noise * ((1.0 - mb) + mb * bp[:, :, None])
        deep = ((yy - surface_y[:, :, None] < -3)
                & (yy != 0)
                & ~self._ocean_cols[:, :, None])
        blocks = np.frombuffer(self.terrain_flat, dtype=np.uint8).reshape(
            size, size, height)
        b = blocks[:, :, :max_y]
        unmodified = b == BLOCK_ID["stone"]
        coal = deep & (ore_noise > 0.85) & (yy > 4) & unmodified
        iron = deep & (ore_noise > 0.90) & (yy > 6) & unmodified
        uranium = deep & (ore_noise > 0.97) & (yy > 12) & unmodified
        b[coal] = BLOCK_ID["coal_ore"]
        b[iron] = BLOCK_ID["iron_ore"]
        b[uranium] = BLOCK_ID["uranium_ore"]
        self._ore_ready = True

    def _is_deep_ore_cell(self, lx, y, lz):
        if self._ore_ready or y <= 0:
            return False
        surface_y = self.surface_height[lx][lz]
        if y > surface_y - 4:
            return False
        return not self._ocean_cols[lx, lz]

    # 注：标量版 _determine_biome/_determine_block 已删除——它们从未被调用，
    # 且其阈值（ocean h<0.18/0.20，水 y<=surface+5）与现行向量路径
    # （_generate 海洋阈值 config.OCEAN_H、水掩码走 _ocean_cols + 恒定海平面
    # sea_top 逻辑）不一致，一旦误用会几乎全判为海洋。

    # ─── 查询接口 ──────────────────────────────────────────

    def get_block(self, lx: int, y: int, lz: int) -> int:
        """获取本地坐标的方块（平坦数组访问）"""
        if 0 <= lx < self.size and 0 <= lz < self.size and 0 <= y < self.height:
            if self._is_deep_ore_cell(lx, y, lz):
                self._ensure_ore()
            return self.terrain_flat[lx * (self.size * self.height) + lz * self.height + y]
        return BLOCK_ID["air"]

    def set_block(self, lx: int, y: int, lz: int, block_id: int):
        """设置方块"""
        if 0 <= lx < self.size and 0 <= lz < self.size and 0 <= y < self.height:
            if self._is_deep_ore_cell(lx, y, lz):
                self._ensure_ore()
            self.terrain_flat[lx * (self.size * self.height) + lz * self.height + y] = block_id

    def get_surface_height(self, lx: int, lz: int) -> int:
        """获取本地坐标的表面高度"""
        if 0 <= lx < self.size and 0 <= lz < self.size:
            return self.surface_height[lx][lz]
        return 0

    def get_surface_height_smooth(self, fx: float, fz: float) -> float:
        """双线性插值获取表面高度"""
        lx = max(0, min(self.size - 1, int(fx)))
        lz = max(0, min(self.size - 1, int(fz)))
        lx1 = min(lx + 1, self.size - 1)
        lz1 = min(lz + 1, self.size - 1)
        tfx = fx - int(fx)
        tfz = fz - int(fz)

        h00 = float(self.surface_height[lx][lz])
        h10 = float(self.surface_height[lx1][lz])
        h01 = float(self.surface_height[lx][lz1])
        h11 = float(self.surface_height[lx1][lz1])

        top = h00 * (1.0 - tfx) + h10 * tfx
        bot = h01 * (1.0 - tfx) + h11 * tfx
        return top * (1.0 - tfz) + bot * tfz

    def get_biome(self, lx: int, lz: int) -> str:
        if 0 <= lx < self.size and 0 <= lz < self.size:
            return self.biomes[lx][lz]
        return "plains"

    def get_temperature(self, lx: int, lz: int) -> float:
        if 0 <= lx < self.size and 0 <= lz < self.size:
            return self.temperatures[lx][lz]
        return 15.0

    @property
    def is_loaded(self):
        return True

    def __repr__(self):
        return f"Chunk(cx={self.cx}, cz={self.cz}, size={self.size})"
