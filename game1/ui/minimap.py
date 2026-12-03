"""
ui/minimap.py - 小地图（倍程缩放）
以大本营为中心的俯视地图，纹理 1 像素 = step×step 格。

地形烘焙完全复刻 chunk.Chunk._generate() 的向量化管线
（natural_height_vec → 湿度 → 大本营平整 → 群系掩码链 → 表面方块），
不触发区块加载，结果与真实地形逐格一致。烘焙时在高度场上跑
marching squares 叠加等高线（海平面以上，每 N 根一条加粗主线），
每根线沿线印 4×6 点阵海拔数字（标签按服务半径散布、跨线防重叠，
白晕底衬）。地形像素不可变（挖掘不改小地图烘焙），同一倍程
只烘焙一次；敌军路径会随地形编辑改形（不止新增，见 BUG-084），
故叠加缓存键取 (seed, range, path_count, world_version)——条数覆盖
新增、world_version 覆盖改形，变化时仅重做
"像素拷贝 + 路径叠加 + 纹理上传"。

倍程缩放：±128 / 256 / 512 / 1024 四档（ui_config.MINIMAP_LEVELS），
按 max(相机距离, 最远非休眠刷怪点距离) 自动升降档，跨档才重烘焙。
休眠刷怪点画 1px 暗灰（数量随探索增长也不糊图），唤醒点 3px 醒目；
出界的唤醒点用"射线-矩形求交"画真方向边缘点。相机超出最大倍程
时改为沿边缘滑动的方向箭头 + 距离数字，位置信息永远真实。
相机指示与缩放需求半径均锚定**渲染眼位**（get_camera3d 最终结果，
含地形避让/下潜推挤/开局下限）：原地旋转（右键拖拽 / Q·E）语义是
眼位固定、target 绕眼位公转，锚眼位则指示点钉住不动、需求半径不振荡
（不会在倍程临界距离处来回切换档位）；锚 cam.target 会绕圈甩动。
"""

import hashlib
import math
import os
import threading
from collections import OrderedDict

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
import raylib as rl

import config
import gamedata
from sim.world.biomes import BIOMES as _BIOMES, biome_mask_chain
from sim.world.chunk import (BIOME_SURFACE_BLOCK, base_center_height,
                             base_island_radius, natural_height_vec,
                             temperature_spatial_vec, snow_cover_vec,
                             river_wet_vec, lake_mask_vec, tree_jitter_vec)
from sim.world.noise import fbm_levels_2d, fbm_levels_2d_vec
from blocks import BLOCK_ID, get_block
import ui_config as uc
import rl_utils as _rl_utils
from rl_utils import (color, draw_line, draw_rect, draw_rect_lines, rect,
                      draw_text, measure_text, gen_image_color,
                      load_texture_from_image, unload_image,
                      set_texture_filter, unload_texture)

_WHITE = (255, 255, 255, 255)

# 小地图地形像素磁盘缓存：纯 seed/base/config 函数，挖掘不改烘焙。
# 首次算完落盘，后续启动/跨倍程直接读（~10ms），避免 400–500ms 噪声烘焙。
_MINIMAP_CACHE_VERSION = 1
# 绝对路径（与 save/io.py 的 SAVE_DIR 同锚点：项目根/saves）。此前用相对 CWD 的
# "saves/.minimap_cache"：从别的目录启动会写到别处、与正式存档目录不一致，
# 也就永远命中不了已有缓存（每次首次开图都重烘焙 400–500ms）。
_HERE = os.path.dirname(os.path.abspath(__file__))     # .../tower_defense/ui
_TD = os.path.dirname(_HERE)                           # .../tower_defense
_PROJECT_ROOT = os.path.dirname(_TD)                   # 项目根
_MINIMAP_CACHE_DIR = os.path.join(_PROJECT_ROOT, "saves", ".minimap_cache")
# 缓存文件数上限（每个约 256KB）：超出按 mtime 删最旧，防"每次调参换指纹"
# 无限累积（实测 12 个/3MB 就是 3 个指纹攒出来的）。
_MINIMAP_CACHE_MAX_FILES = 32
# 地形/方块像素缓存的后台线程与主线程共享 _terrain_cache，全部读写走此锁。
_TERRAIN_CACHE_LOCK = threading.Lock()


def _stable_repr(obj):
    """跨进程稳定的 repr（排序 dict/set，保证哈希不随 hash 随机化抖动）。"""
    if isinstance(obj, dict):
        items = sorted(obj.items(), key=lambda kv: repr(kv[0]))
        return "{" + ",".join(f"{_stable_repr(k)}:{_stable_repr(v)}"
                              for k, v in items) + "}"
    if isinstance(obj, (list, tuple)):
        return "[" + ",".join(_stable_repr(v) for v in obj) + "]"
    if isinstance(obj, (set, frozenset)):
        return "{" + ",".join(sorted(_stable_repr(v) for v in obj)) + "}"
    return repr(obj)


# 真正会改变烘焙像素的 config 常量（地形/雪线/温度/海平面/群系阈值）。
# 刻意不再"扫描全部大写常量"：那样任何数值调参（敌人速度、塔伤害…）都会换
# 指纹，导致小地图缓存每次调参后全量重烘焙，且旧 .npy 永不复用。
# 新增像素输入时 tests/test_minimap_cache_key.py 的 AST 守护会报红，提醒补进这里。
_PIXEL_CONFIG_KEYS = (
    "NOISE_CFG", "OCEAN_H", "CHUNK_SIZE", "WORLD_HEIGHT",
    "BASE_RADIUS", "BASE_ISLAND_RADIUS", "BASE_ISLAND_HEIGHT",
    "SNOW_SURFACE_RATIO", "TEMPERATURE_LAPSE_RATE", "MOUNTAIN_ALT_RATIO",
    "TREE_JITTER_BLOCKS",
)
# ui_config 里会影响像素的项（纹理尺寸 + 等高线步长/主线间隔/颜色/标签样式）。
_PIXEL_UI_KEYS = (
    "MINIMAP_TEX_PX", "MINIMAP_CONTOUR_STEP", "MINIMAP_CONTOUR_MAJOR_EVERY",
    "MINIMAP_CONTOUR_COLOR", "MINIMAP_CONTOUR_MAJOR_COLOR",
    "MINIMAP_CONTOUR_LABEL_COLOR", "MINIMAP_CONTOUR_LABEL_HALO",
    "MINIMAP_CONTOUR_LABEL_SERVE", "MINIMAP_CONTOUR_LABEL_CAP_RANGE",
)


def _pixel_config_fingerprint():
    """compute_terrain_pixels 的全部非 seed 输入的指纹（磁盘缓存键用）。

    覆盖：_PIXEL_CONFIG_KEYS（地形/雪线/海平面等）、_PIXEL_UI_KEYS（等高线
    样式）、群系表、群系→表面方块映射、方块顶面颜色、缓存格式版本。
    只收真正影响像素的输入——纯 UI 参数（小地图尺寸/边框色/路线透明度、
    塔与刷怪点标记色）不参与，改它们不会让缓存失效（history#R14-minimapcache
    的反面：曾把 config 全量折进来，任何调参都全量重烘焙）。
    """
    parts = [f"v={_MINIMAP_CACHE_VERSION}"]
    for name in _PIXEL_CONFIG_KEYS:
        parts.append(f"config.{name}={_stable_repr(getattr(config, name, None))}")
    for name in _PIXEL_UI_KEYS:
        parts.append(f"uc.{name}={_stable_repr(getattr(uc, name, None))}")
    parts.append(f"biomes={_stable_repr(_BIOMES)}")
    parts.append(f"biome_surface={_stable_repr(BIOME_SURFACE_BLOCK)}")
    parts.append("block_top=" + _stable_repr(
        {bid: get_block(bid).top_color for bid in set(BLOCK_ID.values())}))
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:12]

# 刷怪点状态颜色（与 renderer._render_spawners_2d/_render_spawners_3d
# 的 mode_colors 保持一致：scouting/active 取 3D 底座色 alpha=200；
# 休眠色取 renderer 的 dormant 值，覆盖 ui_config 中偏紫的旧值）。
_SPAWNER_COLORS = {
    "scouting": (255, 220, 0, 200),
    "active": (255, 50, 50, 200),
}
# 休眠刷怪点：与 renderer 的 dormant (120,120,120,200) 对齐
# （ui_config.MINIMAP_SPAWNER_DORMANT 的 (110,110,125,190) 已弃用）。
_SPAWNER_DORMANT_COLOR = (120, 120, 120, 200)


def _step_for(world_range):
    """倍程 → 采样步长（1 像素代表 step×step 格）"""
    return max(1, (2 * world_range) // uc.MINIMAP_TEX_PX)


def pick_level(need, current):
    """带迟滞的倍程选择。need 为原始需求半径（格，无余量系数）。

    升档：need > 当前档（当前档装不下）→ 取 ≥ need 的最小档；
    降档：need ≤ 下一档 / MINIMAP_ZOOM_MARGIN（留余量防边界抖动）。
    """
    levels = uc.MINIMAP_LEVELS
    if need > current:
        for lv in levels:
            if need <= lv:
                return lv
        return levels[-1]
    try:
        idx = levels.index(current)
    except ValueError:
        idx = len(levels) - 1
    while idx > 0 and need <= levels[idx - 1] / uc.MINIMAP_ZOOM_MARGIN:
        idx -= 1
    return levels[idx]


# ─── 地形像素计算（纯 numpy，不依赖 raylib，可独立测试） ─────

def compute_surface_blocks(universe, size, world_range=None):
    """复刻 chunk._generate() 推导表面方块 ID。

    world_range 为半边长（格），默认取最小倍程；1 像素代表
    step×step 格，采样点取该像素中心的整格坐标（与 chunk 的
    整数格点采样一致）。返回 (surface_blocks, h, biome_arr)，
    行随 z（北在上）、列随 x。海洋格给出"视觉表面"水色
    （实际表层为沙，上方覆盖 2..6 层水，见 chunk._generate）。
    """
    if world_range is None:
        world_range = uc.MINIMAP_LEVELS[0]
    seed = universe.seed
    height = universe.height
    base_x = universe.base_x
    base_z = universe.base_z
    step = _step_for(world_range)
    half = (size // 2) * step
    origin_x = base_x - half
    origin_z = base_z - half

    # 采样点：像素中心所在的整格（保持与 chunk 一致的整数格点）
    offsets = np.arange(size, dtype=np.float64) * step + (step // 2)
    x_vals = origin_x + offsets
    z_vals = origin_z + offsets
    # 'xy' 索引：行随 z、列随 x —— 与图像行主序一致
    x, z = np.meshgrid(x_vals, z_vals)  # [size, size]

    # ─── 1. 高度 & 湿度（chunk._generate 第 2-3 步） ──────
    # 湖池"洼盆"±sample 环采样需要区块边界外的真实高度：把高度网格按
    # 环半径像素向四周外扩一次算完（步长 > 1 时环半径按格≈像素折算，
    # 视觉一致即可——小地图是概览，不是逐格语义）。大本营平整在外扩
    # 网格上同源执行（环样本与区块内一致填平）。
    lc = config.NOISE_CFG.get("lakes") or {}
    step_lake = 0
    if lc:
        step_lake = max(1, round(int(lc.get("sample", 6)) / step))
    h_base = base_center_height(base_x, base_z, seed)
    if step_lake:
        x_full = x_vals[0] - step_lake * step + np.arange(
            size + 2 * step_lake, dtype=np.float64) * step
        z_full = z_vals[0] - step_lake * step + np.arange(
            size + 2 * step_lake, dtype=np.float64) * step
        xf, zf = np.meshgrid(x_full, z_full)
        hp_full = natural_height_vec(xf, zf, seed)
        dist_full = np.sqrt((xf - base_x) ** 2 + (zf - base_z) ** 2)
        in_base_full = dist_full < base_island_radius(base_x, base_z, seed)
        if in_base_full.any():
            hp_full = np.where(in_base_full, h_base, hp_full)
        h = hp_full[step_lake:step_lake + size, step_lake:step_lake + size]
    else:
        h = natural_height_vec(x, z, seed)
        hp_full = None
    m_cfg = config.NOISE_CFG["moisture"]
    moisture = fbm_levels_2d_vec(x, z, seed + m_cfg.get("base_seed", 0),
                                 m_cfg["levels"])

    # ─── 2. 大本营区域平整（第 4 步） ─────────────────────
    # 半径用 base_island_radius（海洋种子基地岛放大后小地图与 chunk 渲染同源，
    # 不再出现"小地图画海水、3D 是陆地"的 split-brain）。
    dist_to_base = np.sqrt((x - base_x) ** 2 + (z - base_z) ** 2)
    in_base_area = dist_to_base < base_island_radius(base_x, base_z, seed)
    m_base = fbm_levels_2d(base_x, base_z, seed + m_cfg.get("base_seed", 0),
                           m_cfg["levels"])
    if not step_lake:
        h = np.where(in_base_area, h_base, h)
    moisture = np.where(in_base_area, m_base, moisture)
    # 内陆水（河线核格 + 湖池）：表面涂水色（与 chunk 水方块同源掩码）
    inland_water = np.zeros((size, size), dtype=bool)
    rc = config.NOISE_CFG["height"].get("rivers") or {}
    if rc and rc.get("wet", True):
        core, _ = river_wet_vec(x, z, seed, rc,
                                float(rc.get("trough_radius", 3.0)))
        inland_water |= core & (h >= config.OCEAN_H)
    if step_lake and lc:
        inland_water |= (lake_mask_vec(hp_full, moisture, lc,
                                       sample_px=step_lake)
                         & (h >= config.OCEAN_H))

    # ─── 3. 海拔 & 温度（第 5 步） ────────────────────────
    altitude = h * height
    temp = (temperature_spatial_vec(x, z, universe.seed,
                                    universe.base_temperature)
            - altitude * config.TEMPERATURE_LAPSE_RATE)

    # ─── 4. 群系掩码链（第 6 步；单真源 biomes.biome_mask_chain）───
    biome_arr = np.full((size, size), "plains", dtype=object)
    for mask, biome_name in biome_mask_chain(h, altitude, temp, moisture,
                                             height,
                                             forest_jitter=tree_jitter_vec(
                                                 x, z, universe.seed)):
        biome_arr[mask] = biome_name

    # ─── 5. 表面方块（第 7 步：群系映射 + 雪盖 + 低草变沙） ─
    surface_blocks = _apply_surface_blocks(biome_arr, h, altitude, temp,
                                           height, size, x, z, seed,
                                           inland_water=inland_water)

    # 饱和列已由上方 surface_y 夹到 height-1 处理（history#BUG-116），取群系表面
    # 方块，与 chunk._generate 的夹制（history#BUG-019）语义一致，不再涂成泥土。
    return surface_blocks, h, biome_arr


def _apply_surface_blocks(biome_arr, h, altitude, temp, height, size,
                          x, z, seed, inland_water=None):
    """第 7 步：群系映射 + 雪盖 + 低草变沙 → 表面方块 ID 数组。

    饱和列（h 饱和到 1.0 → altitude==height）夹到最高有效格 height-1，
    与 chunk._generate 的 surface_y 钳制（BUG-019）一致（BUG-116），
    由此饱和列取群系表面方块（雪/石…），不再被涂成泥土。
    inland_water：内陆水（河/湖）列，涂水色（概览可见；与 chunk 水方块
    同源掩码）。
    """
    surface_y = np.minimum(np.floor(altitude).astype(np.int32), height - 1)
    surface_blocks = np.zeros((size, size), dtype=np.uint8)
    for biome_name, block_id in BIOME_SURFACE_BLOCK.items():
        surface_blocks[biome_arr == biome_name] = block_id
    # C14 雪线软边（与 chunk/worldgen/pathfinding 单源）
    snow_cover = snow_cover_vec(surface_y, temp, x, z, seed, height)
    surface_blocks[snow_cover] = BLOCK_ID["snow"]
    low_grass = (h < 0.25) & (surface_blocks == BLOCK_ID["grass"])
    surface_blocks[low_grass] = BLOCK_ID["sand"]
    # 内陆水（河/湖）列 → 水色（覆盖在地表材质之后，水体语义优先）
    if inland_water is not None and inland_water.any():
        surface_blocks[inland_water] = BLOCK_ID["water"]
    return surface_blocks


def compute_terrain_pixels(universe, size, world_range=None):
    """计算小地图地形 RGBA 像素（含高度明暗 + 等高线叠加）。

    返回 np.uint8 [size, size, 4]，行 = z（北在上）、列 = x。
    """
    surface_blocks, h, biome_arr = compute_surface_blocks(universe, size,
                                                          world_range)

    # ─── 6. 方块 → 顶面颜色 ──────────────────────────────
    rgb = np.zeros((size, size, 3), dtype=np.float64)
    for block_id in np.unique(surface_blocks):
        rgb[surface_blocks == block_id] = get_block(int(block_id)).top_color

    # 高度明暗（山体立体感）；海洋改用深度明暗（海岸线可读）。
    # 深度分母与海洋阈值同为 config.OCEAN_H（history#R3-I1：原 0.004 残留副本，与
    # _generate 的 h<OCEAN_H 不一致）。
    shade = 1.0 + (h - 0.5) * 0.24
    ocean = biome_arr == "ocean"
    depth = np.clip(h / config.OCEAN_H, 0.0, 1.0)
    shade[ocean] = 0.55 + 0.45 * depth[ocean]
    rgb *= np.clip(shade, 0.55, 1.3)[:, :, None]

    pixels = np.empty((size, size, 4), dtype=np.uint8)
    pixels[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    pixels[:, :, 3] = 255
    _overlay_contours(pixels, h, universe.height)
    return pixels


# ─── 等高线（marching squares + 线性插值，纯 numpy） ─────────

# 跨层单元 case（tl·8 + tr·4 + br·2 + bl·1）→ 线段的边索引对。
# 边索引：0=上 1=右 2=下 3=左；线段两侧把"高于层级"的角隔在同一侧。
# 鞍点 case（5/10）直接画两段，小地图尺度下免中心判向。
_MS_SEGMENTS = {
    1: ((3, 2),), 2: ((2, 1),), 3: ((3, 1),), 4: ((0, 1),),
    5: ((0, 1), (2, 3)),
    6: ((0, 2),), 7: ((0, 3),), 8: ((0, 3),), 9: ((0, 2),),
    10: ((0, 3), (2, 1)),
    11: ((0, 1),), 12: ((3, 1),), 13: ((2, 1),), 14: ((3, 2),),
}


def _overlay_contours(pixels, h, height, labels=True):
    """等高线叠加进地形像素。层级取 MINIMAP_CONTOUR_STEP 的等差序列，
    海平面（h < config.OCEAN_H 为海洋，与 chunk 同阈值）以上才画——海底保持
    深度明暗；每 MINIMAP_CONTOUR_MAJOR_EVERY 根一条主线（加粗到 2px，
    与细线一眼可辨）。所有层级沿线烘焙海拔数字（按服务半径散布；
    height 为世界最大高度，标签值 = 层级 × height）。
    跨层单元由 numpy 圈出，逐 case 取边交点连段，按 ~1 像素步长采样
    后与 _overlay_paths 同式 alpha 混合写入 pixels。
    """
    step = uc.MINIMAP_CONTOUR_STEP
    major_every = uc.MINIMAP_CONTOUR_MAJOR_EVERY
    size = pixels.shape[0]

    major_entries = []  # (层级值, 线像素 rows, cols, 是否主线)，标签用
    n_levels = max(0, int(round(1.0 / step)))    # v < 1.0（饱和平台不画顶线）
    k0 = max(1, math.ceil(config.OCEAN_H / step - 1e-9))  # 跳过海平面以下层级
    for k in range(k0, n_levels):
        v = k * step
        hit = _overlay_contour_level(pixels, h, v, k, major_every)
        if hit is not None and labels:
            lrows, lcols, is_major = hit
            major_entries.append((v, lrows, lcols, is_major))
    if not major_entries:
        return []
    return _stamp_contour_labels(pixels, major_entries, height)


def _overlay_contour_level(pixels, h, v, k, major_every):
    """单个等高线层级 v（k 为层级序号）：圈跨层单元、取边交点连段、
    光栅化后返回 (rows, cols, 是否主线) 供标签用；无线段时返回 None。"""
    # 四角高度视图：0=左上 1=右上 2=右下 3=左下（行随 z、列随 x）
    h_tl, h_tr = h[:-1, :-1], h[:-1, 1:]
    h_br, h_bl = h[1:, 1:], h[1:, :-1]
    above = h >= v
    tl, tr = above[:-1, :-1], above[:-1, 1:]
    br, bl = above[1:, 1:], above[1:, :-1]
    ii, jj = np.nonzero((tl != tr) | (tr != br) | (br != bl) | (bl != tl))
    if ii.size == 0:
        return None
    c_tl, c_tr = h_tl[ii, jj], h_tr[ii, jj]
    c_br, c_bl = h_br[ii, jj], h_bl[ii, jj]
    case = tl[ii, jj] * 8 + tr[ii, jj] * 4 + br[ii, jj] * 2 + bl[ii, jj]
    # 四边交点参数：变号边分母必非 0；未变号边不入选，分母置 1 防 0/0
    d = np.where(c_tr == c_tl, 1.0, c_tr - c_tl)
    t_top = (v - c_tl) / d
    d = np.where(c_br == c_bl, 1.0, c_br - c_bl)
    t_bot = (v - c_bl) / d
    d = np.where(c_bl == c_tl, 1.0, c_bl - c_tl)
    t_left = (v - c_tl) / d
    d = np.where(c_br == c_tr, 1.0, c_br - c_tr)
    t_right = (v - c_tr) / d
    # 边 → 交点像素坐标（x=列，y=行）
    ex = (jj + t_top, jj + 1.0, jj + t_bot, jj + 0.0)
    ey = (ii + 0.0, ii + t_right, ii + 1.0, ii + t_left)
    is_major = k % major_every == 0
    rgba = (uc.MINIMAP_CONTOUR_MAJOR_COLOR if is_major
            else uc.MINIMAP_CONTOUR_COLOR)
    segs = []
    for cv, pairs in _MS_SEGMENTS.items():
        sel = case == cv
        if not sel.any():
            continue
        for a, b in pairs:
            segs.append(np.stack(
                (ex[a][sel], ey[a][sel], ex[b][sel], ey[b][sel]), axis=1))
    if not segs:
        return None
    lrows, lcols = _rasterize_segments(
        pixels, np.concatenate(segs), rgba, width=2 if is_major else 1)
    return lrows, lcols, is_major


def _rasterize_segments(pixels, segs, rgba, width=1):
    """线段集 [N,4]（x0,y0,x1,y1，像素坐标）→ ~1 像素步长采样，
    与 _overlay_paths 同式 alpha 混合写入 pixels 的 RGB（alpha 不动）。
    width=2 时每采样点盖 2×2（主线加粗）。返回实际写入的 (rows, cols)。"""
    pr, pg, pb, pa = rgba
    a = pa / 255.0
    x0, y0, x1, y1 = segs[:, 0], segs[:, 1], segs[:, 2], segs[:, 3]
    counts = np.ceil(
        np.maximum(np.abs(x1 - x0), np.abs(y1 - y0))).astype(np.int64) + 1
    total = int(counts.sum())
    starts = np.repeat(np.cumsum(counts) - counts, counts)
    t = (np.arange(total, dtype=np.float64) - starts) / np.repeat(counts, counts)
    xr0, xr1 = np.repeat(x0, counts), np.repeat(x1, counts)
    yr0, yr1 = np.repeat(y0, counts), np.repeat(y1, counts)
    cols = (xr0 + (xr1 - xr0) * t).astype(np.int64)
    rows = (yr0 + (yr1 - yr0) * t).astype(np.int64)
    if width == 2:
        rows = np.concatenate((rows, rows + 1, rows, rows + 1))
        cols = np.concatenate((cols, cols, cols + 1, cols + 1))
    ok = ((rows >= 0) & (rows < pixels.shape[0])
          & (cols >= 0) & (cols < pixels.shape[1]))
    rows, cols = rows[ok], cols[ok]
    base = pixels[rows, cols, :3].astype(np.float64)
    pixels[rows, cols, 0] = np.rint(base[:, 0] * (1 - a) + pr * a)
    pixels[rows, cols, 1] = np.rint(base[:, 1] * (1 - a) + pg * a)
    pixels[rows, cols, 2] = np.rint(base[:, 2] * (1 - a) + pb * a)
    return rows, cols


# 0-9 数字 4×6 点阵（'#'=点亮），标签沿主线横排、字距 1 像素
_DIGIT_FONT = {
    "0": (".##.",
          "#..#",
          "#..#",
          "#..#",
          "#..#",
          ".##."),
    "1": ("..#.",
          ".##.",
          "..#.",
          "..#.",
          "..#.",
          ".##."),
    "2": (".##.",
          "#..#",
          "..#.",
          ".#..",
          "#...",
          "####"),
    "3": (".##.",
          "#..#",
          "..#.",
          "..#.",
          "#..#",
          ".##."),
    "4": ("#..#",
          "#..#",
          "#..#",
          "####",
          "...#",
          "...#"),
    "5": ("####",
          "#...",
          "###.",
          "...#",
          "#..#",
          ".##."),
    "6": (".##.",
          "#...",
          "###.",
          "#..#",
          "#..#",
          ".##."),
    "7": ("####",
          "...#",
          "...#",
          "..#.",
          ".#..",
          ".#.."),
    "8": (".##.",
          "#..#",
          ".##.",
          "#..#",
          "#..#",
          ".##."),
    "9": (".##.",
          "#..#",
          ".###",
          "...#",
          "...#",
          ".##."),
}
# 预展开为每个数字的点亮偏移 (dr, dc) 数组
_DIGIT_PIX = {
    ch: np.array([(r, c) for r, row in enumerate(bm) for c, s in enumerate(row)
                  if s == "#"], dtype=np.int64)
    for ch, bm in _DIGIT_FONT.items()
}


def _stamp_contour_labels(pixels, level_pixels, height):
    """等高线沿线烘焙海拔数字（4×6 点阵，白晕底衬）。

    level_pixels: [(层级值, 线像素 rows, cols, 是否主线), ...]。主线
    先印（读数锚点优先占位），组内按海拔升序。锚点按"水平度"（同行
    ±4px 线像素数 − 同列 ±4px，越大越平缓、数字横排越自然）打分，
    确定性排序（分数降序 → 坐标字典序）。放置用"服务半径"机制：
    served 掩码记录同线已覆盖区域，每盖一个章就把服务半径内的候选
    从候选数组中向量化过滤——任意两标签的 Chebyshev 距离严格大于
    SERVE，同高程的每条线段（每个山头）各自获得标签；数量硬上限
    CAP_RANGE 防极端密度。所有线共用一张占格掩码：标签矩形（含
    1px 晕边）与已印标签重叠的候选永久跳过（占格只增不减）。光晕
    先把标签矩形向白混合（顺带盖掉穿过的等高线，仿地形图留白），
    再点亮墨色数字。标签值 = 层级值 × height（格）。返回盖章锚点
    [(层级值, 行, 列, 是否主线), ...]（候选坐标，未钳制；测试断言
    间距不变量用）。
    """
    size = pixels.shape[0]
    occupied = np.zeros((size, size), dtype=bool)
    anchors = []  # (层级值, 行, 列, 是否主线)，返回给调用方
    # 主线先印（读数锚点优先占位），组内按海拔升序
    ordered = sorted(level_pixels, key=lambda e: (not e[3], e[0]))
    for v, rows, cols, is_major in ordered:
        _stamp_contour_label_level(
            pixels, v, rows, cols, is_major, height, size, occupied, anchors)
    return anchors


def _contour_label_candidates(rows, cols, size):
    """锚点打分：水平度（同行 ±4px 线像素数 − 同列 ±4px）→ 确定性排序。
    分数降序 → 坐标字典序，返回 (rows_idx, cols_idx, 排序索引)。"""
    inner = slice(4, size - 4)  # 打分窗口 ±4px，边距内不做候选
    mask = np.zeros((size, size), dtype=bool)
    mask[rows, cols] = True
    row_win = sliding_window_view(mask, 9, axis=1).sum(axis=-1)
    col_win = sliding_window_view(mask, 9, axis=0).sum(axis=-1)
    score = np.full((size, size), -(1 << 62), dtype=np.int64)
    score[inner, inner] = row_win[inner, :] - col_win[:, inner]
    cr, cc = np.nonzero(mask)
    cand = np.lexsort((cc, cr, -score[cr, cc]))
    return cr, cc, cand


def _stamp_contour_label_level(pixels, v, rows, cols, is_major, height, size,
                               occupied, anchors):
    """单个等高线层级：锚点打分 + 贪心盖章（占格检查 + 光晕 + 印字 +
    服务半径向量化过滤），盖章锚点追加进 anchors。"""
    lr, lg, lb, _ = uc.MINIMAP_CONTOUR_LABEL_COLOR
    halo_a = uc.MINIMAP_CONTOUR_LABEL_HALO
    serve = uc.MINIMAP_CONTOUR_LABEL_SERVE
    cap_lo, cap_hi = uc.MINIMAP_CONTOUR_LABEL_CAP_RANGE
    text = str(int(round(v * height)))
    w = 5 * len(text) - 1
    cap = int(min(max(len(rows) // 150, cap_lo), cap_hi))

    # ── 锚点打分 ─────────────────────────────────────
    cr, cc, cand = _contour_label_candidates(rows, cols, size)

    # ── 盖章（占格检查 + 光晕 + 印字） ────────────────
    def stamp_at(r, c):
        r0 = min(max(r - 3, 1), size - 8)
        c0 = min(max(c - w // 2, 1), size - 1 - w)
        hr, hc = slice(r0 - 1, r0 + 7), slice(c0 - 1, c0 + w + 1)
        if occupied[hr, hc].any():
            return False  # 与其他线的标签重叠
        occupied[hr, hc] = True
        base = pixels[hr, hc, :3].astype(np.float64)
        pixels[hr, hc, 0] = np.rint(
            base[:, :, 0] * (1 - halo_a) + 255 * halo_a)
        pixels[hr, hc, 1] = np.rint(
            base[:, :, 1] * (1 - halo_a) + 255 * halo_a)
        pixels[hr, hc, 2] = np.rint(
            base[:, :, 2] * (1 - halo_a) + 255 * halo_a)
        for s, ch in enumerate(text):
            drs, dcs = _DIGIT_PIX[ch][:, 0], _DIGIT_PIX[ch][:, 1]
            pixels[r0 + drs, c0 + s * 5 + dcs, 0] = lr
            pixels[r0 + drs, c0 + s * 5 + dcs, 1] = lg
            pixels[r0 + drs, c0 + s * 5 + dcs, 2] = lb
        return True

    # ── 贪心：分数序扫描 + 服务半径向量化过滤 ─────────
    served = np.zeros((size, size), dtype=bool)
    i = 0
    placed = 0
    while i < cand.size and placed < cap:
        r, c = int(cr[cand[i]]), int(cc[cand[i]])
        if not stamp_at(r, c):
            i += 1  # 占格只增不减，此处碰撞则永久放不下
            continue
        placed += 1
        anchors.append((v, r, c, is_major))
        served[max(0, r - serve):r + serve + 1,
               max(0, c - serve):c + serve + 1] = True
        rest = cand[i + 1:]
        cand = rest[~served[cr[rest], cc[rest]]] if rest.size else rest
        i = 0


class Minimap:
    """右上角小地图：倍程缩放烘焙地形 + 每帧实体叠加 + 点击跳转相机"""

    def __init__(self, universe):
        self._tex = None
        self._terrain_pixels = None
        self._baked_key = None      # (seed, range, path_count, world_version)
        # 地形像素缓存：地形只由 seed+倍程决定（挖掘不改小地图烘焙），
        # 四档倍程首次访问后复用，避免每次跨档重跑 50-70ms 的噪声烘焙。
        self._terrain_cache = OrderedDict()
        self._terrain_cache_max = 8
        # 合成纹理缓存：key=(seed, range, path_count, world_version) → Texture。
        # 跨倍程来回切换直接复用，不再每次 copy/叠加/上传（~15–200ms）。
        self._tex_cache = OrderedDict()
        self._tex_cache_max = 4
        self._precompute_started = False
        self.range = uc.MINIMAP_LEVELS[0]
        self._step = _step_for(self.range)
        self._span = uc.MINIMAP_TEX_PX * self._step   # 覆盖的世界边长（格）
        self._origin_x = universe.base_x - self.range
        self._origin_z = universe.base_z - self.range
        self._need_raw = 0.0        # 本帧原始需求半径（箭头/调试用）
        # CM5-3：本帧复用的 camera3d（仅 render 期间非 None）。render 每帧
        # 只取一次 cam.get_camera3d()（带缓存副作用 + tuple 分配），供本帧
        # 相机锚点（_cam_xz）与 3D 视野框（_render_camera_indicator）复用，
        # 避免渲染链内多次副作用/分配。render 结束即清空——单测直接调
        # _cam_xz/_raw_need_radius 时该值为 None，_cam_xz 回退到自行调用
        # get_camera3d，行为与旧实现完全一致。
        self._frame_cam3d = None
        self._compute_terrain(universe)

    # ─── 地形像素磁盘缓存 / 后台预计算 ─────────────────────

    def _cache_path(self, universe, world_range):
        """磁盘缓存文件路径（seed/base/像素相关配置/倍程 哈希）。

        像素不仅由 seed/NOISE_CFG 决定：等高线参数、雪线/温度/浅水阈值、
        群系→表面方块映射、方块顶面颜色、群系表颜色都会改变烘焙结果。
        这些曾未进哈希 → 调参/升级后旧 .npy 仍被命中，小地图显示旧样式
        （history#R14-minimapcache）。这里把全部像素输入折进指纹。
        """
        h = hashlib.md5(
            (f"{_MINIMAP_CACHE_VERSION}|{universe.seed}|"
             f"{universe.height}|{universe.base_x}|{universe.base_z}|"
             f"{universe.base_temperature:.6f}|"
             f"{universe.moisture_base:.6f}|"
             f"{config.OCEAN_H}|{repr(config.NOISE_CFG)}|"
             f"{uc.MINIMAP_TEX_PX}|{world_range}|"
             f"{_pixel_config_fingerprint()}").encode("utf-8")
        ).hexdigest()[:16]
        return os.path.join(_MINIMAP_CACHE_DIR, f"{h}.npy")

    def _load_cached_pixels(self, universe, world_range):
        path = self._cache_path(universe, world_range)
        try:
            px = np.load(path)
        except Exception:
            return None
        if (px.shape != (uc.MINIMAP_TEX_PX, uc.MINIMAP_TEX_PX, 4)
                or px.dtype != np.uint8):
            return None
        return px

    def _save_cached_pixels(self, universe, world_range, pixels):
        path = self._cache_path(universe, world_range)
        try:
            os.makedirs(_MINIMAP_CACHE_DIR, exist_ok=True)
            # 文件名必须以 .npy 结尾，否则 np.save 会自动追加 .npy，
            # os.replace 找不到临时文件（静默丢缓存）。
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp.npy"
            np.save(tmp, pixels)
            os.replace(tmp, path)
        except Exception:
            pass

    def _prune_cache_dir(self):
        """磁盘缓存按 mtime 保留最新 _MINIMAP_CACHE_MAX_FILES 个，其余删除。

        指纹收敛后旧文件不会被命中（也读不到），但会一直占盘：调参/换
        _MINIMAP_CACHE_VERSION 都会产生新指纹。实测曾攒到 12 个/3MB。
        """
        try:
            names = [n for n in os.listdir(_MINIMAP_CACHE_DIR)
                     if n.endswith(".npy")]
        except OSError:
            return
        if len(names) <= _MINIMAP_CACHE_MAX_FILES:
            return
        def _mtime(n):
            try:
                return os.path.getmtime(os.path.join(_MINIMAP_CACHE_DIR, n))
            except OSError:
                return 0.0
        for name in sorted(names, key=_mtime, reverse=True)[
                _MINIMAP_CACHE_MAX_FILES:]:
            try:
                os.remove(os.path.join(_MINIMAP_CACHE_DIR, name))
            except OSError:
                pass

    def start_background_precompute(self, universe):
        """启动后台线程预计算其余倍程（main.py 开局/读档后调用）。

        首次运行：各倍程 400–500ms 噪声烘焙在后台完成，避免快速平移时
        500ms 卡顿；后续运行直接命中磁盘缓存（~10ms）。主线程在未就绪
        时仍按需计算（正确性优先，重复计算无害）。
        """
        if self._precompute_started:
            return
        self._precompute_started = True
        self._prune_cache_dir()

        def _work():
            for world_range in uc.MINIMAP_LEVELS:
                key = (universe.seed, world_range)
                with _TERRAIN_CACHE_LOCK:
                    if key in self._terrain_cache:
                        continue
                try:
                    pixels = self._load_cached_pixels(universe, world_range)
                    if pixels is None:
                        pixels = compute_terrain_pixels(
                            universe, uc.MINIMAP_TEX_PX, world_range)
                        self._save_cached_pixels(universe, world_range, pixels)
                    with _TERRAIN_CACHE_LOCK:
                        self._terrain_cache[key] = pixels
                        while len(self._terrain_cache) > self._terrain_cache_max:
                            self._terrain_cache.popitem(last=False)
                except Exception:
                    continue

        threading.Thread(target=_work, name="minimap-precompute",
                         daemon=True).start()

    # ─── 烘焙 ────────────────────────────────────────────

    def _path_count(self, game, universe):
        """实际会被叠加绘制的路径条数（新刷怪点激活/变体生成时递增）。

        _ensure_path 新增路径并不递增 world_version，故烘焙缓存键若只含
        world_version，则新激活刷怪点的路径不会触发重烘焙，直到塔放置/
        挖掘/变焦等无关事件。用路径条数作为键的第三元即可覆盖新增。
        """
        variants = None
        if game is not None:
            fn = getattr(game, "path_variants", None)
            if fn is not None:
                variants = fn()
        if variants is not None:
            return len(variants)
        return len(universe.enemy_paths)

    def _compute_terrain(self, universe, game=None):
        """按当前倍程取地形像素；首次烘焙后按 (seed, range) 缓存复用。"""
        self._step = _step_for(self.range)
        self._span = uc.MINIMAP_TEX_PX * self._step
        half = self._span // 2
        self._origin_x = universe.base_x - half
        self._origin_z = universe.base_z - half
        key = (universe.seed, self.range)
        with _TERRAIN_CACHE_LOCK:
            pixels = self._terrain_cache.get(key)
            if pixels is not None:
                self._terrain_cache.move_to_end(key)
        if pixels is None:
            # 先读磁盘缓存（纯 seed/倍程函数），未命中才跑 400–500ms 噪声
            pixels = self._load_cached_pixels(universe, self.range)
            if pixels is None:
                pixels = compute_terrain_pixels(
                    universe, uc.MINIMAP_TEX_PX, self.range)
                self._save_cached_pixels(universe, self.range, pixels)
            with _TERRAIN_CACHE_LOCK:
                self._terrain_cache[key] = pixels
                while len(self._terrain_cache) > self._terrain_cache_max:
                    self._terrain_cache.popitem(last=False)
        self._terrain_pixels = pixels

        self._baked_key = (universe.seed, self.range,
                           self._path_count(game, universe),
                           universe.world_version)
        self._upload(universe, game)

    def _upload(self, universe, game=None):
        """缓存像素 + 路径叠加 → 纹理；按烘焙键缓存合成纹理。

        跨倍程切回时直接复用已叠加路径的纹理（不再 copy/overlay/上传）。
        缓存键含 path_count/world_version，路径/地形变化会生成新纹理；
        旧的按 LRU 淘汰并释放。
        """
        key = self._baked_key
        tex = self._tex_cache.get(key)
        if tex is not None:
            self._tex_cache.move_to_end(key)
            self._tex = tex
            return

        tex_px = uc.MINIMAP_TEX_PX
        pixels = self._terrain_pixels.copy()
        self._overlay_paths(pixels, universe, game)

        img = gen_image_color(tex_px, tex_px, (0, 0, 0, 255))
        buf = rl.ffi.buffer(img.data, tex_px * tex_px * 4)
        buf[:] = pixels.tobytes()
        tex = load_texture_from_image(img)
        unload_image(img)
        set_texture_filter(tex, rl.TEXTURE_FILTER_BILINEAR)
        self._tex = tex
        self._tex_cache[key] = tex
        while len(self._tex_cache) > self._tex_cache_max:
            _old_key, old_tex = self._tex_cache.popitem(last=False)
            if old_tex is not self._tex:
                unload_texture(old_tex)

    def unload(self):
        """释放 GPU 纹理。读档替换 Game 时须调用，否则每次读档泄漏纹理。"""
        seen = set()
        for tex in self._tex_cache.values():
            tid = id(tex)
            if tid in seen:
                continue
            seen.add(tid)
            unload_texture(tex)
        self._tex_cache.clear()
        self._tex = None

    def _overlay_paths(self, pixels, universe, game=None):
        """敌军路径叠加进像素数组（半透明，色与 renderer._path_color_for
        同口径：tan(180,160,120) × 敌人类型色 50% 混合）。

        有寻路管理器时只画各 (刷怪点×类型) 的主变体（idx=0）。
        """
        a = uc.MINIMAP_PATH_ALPHA / 255.0
        tex_px = uc.MINIMAP_TEX_PX
        variants = None
        if game is not None:
            fn = getattr(game, "path_variants", None)
            if fn is not None:
                variants = fn()
        if variants is not None:
            items = [(key, pd) for key, pd in variants.items()
                     if key[2] == 0]
        else:
            items = [(("unknown", getattr(pd, "type_name", "regular"), 0), pd)
                     for pd in universe.enemy_paths.values()]
        # history#R1-A4：与 renderer._path_color_for 完全一致（tan 基色 + 类型色
        # 50% 混合），同一路线两视图颜色一致——原来固定 (255,200,50) 与
        # renderer 的类型混合色不一致。
        _TAN = (180, 160, 120)
        for (key, path_data) in items:
            _base = gamedata.ENEMY_COLORS.get(key[1], (200, 50, 50))
            pr, pg, pb = (int(_t * 0.5 + _b * 0.5)
                          for _t, _b in zip(_TAN, _base))

            def _blend(wx, wz):
                # 路径点是世界坐标（方块中心）→ 采样纹理像素
                px = int((wx - self._origin_x) // self._step)
                pz = int((wz - self._origin_z) // self._step)
                if 0 <= px < tex_px and 0 <= pz < tex_px:
                    base = pixels[pz, px]
                    pixels[pz, px] = (
                        round(base[0] * (1 - a) + pr * a),
                        round(base[1] * (1 - a) + pg * a),
                        round(base[2] * (1 - a) + pb * a),
                        255,
                    )

            # history#R1：path_data.points 是平滑拉直后的折线顶点（长直段仅两端点），
            # 逐点写单像素会在低倍程（_step 大）下于两端点间留空 → 断点虚线。
            # 与 renderer 的 2D 路径叠加同口径：按世界坐标 ≤0.4 格步进补插值点
            # （0.4 < _step 恒成立，故任何倍程下不会跳像素），再映射到纹理像素，
            # 保证连续段在纹理上连续。
            _STEP_W = 0.4
            _prev = None
            for x, _y, z in path_data.points:
                if _prev is None:
                    _blend(x, z)
                else:
                    _x1, _z1 = _prev
                    _dist = math.hypot(x - _x1, z - _z1)
                    _steps = max(1, int(math.ceil(_dist / _STEP_W)))
                    for _s in range(1, _steps + 1):
                        _t = _s / _steps
                        _blend(_x1 + (x - _x1) * _t, _z1 + (z - _z1) * _t)
                _prev = (x, z)

    # ─── 倍程管理 ────────────────────────────────────────

    def _cam_xz(self, cam):
        """相机锚点世界 XZ（缩放需求半径与相机指示共用）。

        2D：相机位置 pos_2d。
        3D：**渲染眼位**（get_camera3d 的最终结果，含地形避让/下潜推挤/
        开局下限）——原地旋转（右键拖拽 / Q·E）语义是"眼位固定、视线方向
        绕相机旋转"，眼位不动、target 绕眼位公转；若锚在 cam.target，原地
        旋转时指示点会绕圈甩动、需求半径振荡导致倍程来回切换。
        """
        if cam.is_2d():
            return cam.pos_2d[0], cam.pos_2d[2]
        # CM5-3：render 期间复用本帧已取的 camera3d（避免渲染链内重复副作用/
        # 分配）；render 之外（单测直调）回退到自行调用，行为不变。
        cam3d = getattr(self, "_frame_cam3d", None)
        if cam3d is None:
            cam3d = cam.get_camera3d()
        eye = cam3d[0]
        return eye[0], eye[2]

    def _raw_need_radius(self, game):
        """缩放需求半径（格）：相机锚点与大本营距离、最远非休眠刷怪点距离的较大者"""
        cam = game.camera
        cx, cz = self._cam_xz(cam)
        bx = game.universe.base_x
        bz = game.universe.base_z
        need = math.hypot(cx - bx, cz - bz)
        for rt in game.spawners.values():
            if rt.mode == "dormant":
                continue  # 休眠点不触发缩放（数量随探索无界增长）
            sp = game.universe.spawners.get(rt.spawner_id)
            if sp is None:
                continue
            d = math.hypot(sp.x - bx, sp.z - bz)
            if d > need:
                need = d
        return need

    def _update_level(self, game):
        """每帧：按需求半径升降倍程，跨档重烘焙；路径条数或世界版本变化
        （地形编辑触发重寻路，改形或新增）时重上传路径叠加。"""
        self._need_raw = self._raw_need_radius(game)
        level = pick_level(self._need_raw, self.range)
        range_changed = level != self.range
        if range_changed:
            self.range = level
        universe = game.universe
        path_count = self._path_count(game, universe)
        if range_changed or universe.seed != self._baked_key[0]:
            self._compute_terrain(universe, game)
        elif (path_count != self._baked_key[2]
              or universe.world_version != self._baked_key[3]):
            # world_version 覆盖"改形不换数"的地形编辑重寻路（history#BUG-084）
            self._baked_key = (universe.seed, self.range, path_count,
                               universe.world_version)
            self._upload(universe, game)

    # ─── 布局与坐标 ──────────────────────────────────────

    def get_rect(self):
        """屏幕矩形 (x, y, w, h)，随窗口尺寸动态计算"""
        x = rl.GetScreenWidth() - uc.MINIMAP_SIZE - uc.MINIMAP_MARGIN
        return x, uc.MINIMAP_Y, uc.MINIMAP_SIZE, uc.MINIMAP_SIZE

    def _world_to_minimap(self, wx, wz, mx, my, size):
        """世界坐标 → 小地图屏幕坐标"""
        u = (wx - self._origin_x) / self._span
        v = (wz - self._origin_z) / self._span
        return mx + u * size, my + v * size

    # ─── 渲染 ────────────────────────────────────────────

    def render(self, game):
        # CM5-3：每帧只取一次 camera3d，本帧内的相机锚点与 3D 视野框复用。
        # 2D 模式无眼位概念，置 None（_cam_xz 走 pos_2d 分支，不触及）。
        self._frame_cam3d = (None if game.camera.is_2d()
                             else game.camera.get_camera3d())
        try:
            self._render_frame(game)
        finally:
            self._frame_cam3d = None

    def _render_frame(self, game):
        self._update_level(game)
        mx, my, size, _ = self.get_rect()

        # 烘焙地形纹理（缩放到显示尺寸）
        tex_px = uc.MINIMAP_TEX_PX
        rl.DrawTexturePro(self._tex, (0, 0, tex_px, tex_px),
                          (mx, my, size, size), (0, 0), 0.0, _WHITE)

        # 动态层（Scissor 裁剪到地图矩形，范围外自动裁掉）
        rl.BeginScissorMode(mx, my, size, size)
        self._render_markers(game, mx, my, size)
        rl.EndScissorMode()

        # 边框 + 底部提示条（显示当前倍程）
        draw_rect_lines(rect(mx - 1, my - 1, size + 2, size + 2), 1,
                        color(*uc.MINIMAP_BORDER_COLOR))
        draw_rect(mx, my + size + 2, size, uc.MINIMAP_BORDER_H,
                  color(*uc.MINIMAP_HINT_BG))
        draw_text(f"[M]地图 ±{self.range} | 点击跳转", mx + 4, my + size + 5,
                  uc.MINIMAP_HINT_SIZE, color(*uc.MINIMAP_HINT_COLOR))

    def _render_markers(self, game, mx, my, size):
        universe = game.universe
        self._render_entities(game, universe, mx, my, size)
        self._render_spawners(game, universe, mx, my, size)
        self._render_camera_indicator(game, universe, mx, my, size)

    def _render_entities(self, game, universe, mx, my, size):
        """大本营 + 塔标记（热路径，与敌人共享内联颜色缓存）。"""
        # 热路径（大本营 + 塔 + 敌人，占标记数 ~97%）内联：
        # 坐标运算与 _world_to_minimap 完全同序（(wx-ox)/span 后 *size），
        # 颜色按 (原色元组, 当前全局 alpha) 缓存，等价于每次 color(*c)。
        dr = rl.DrawRectangle
        ox = self._origin_x
        oz = self._origin_z
        span = self._span
        _alpha = _rl_utils.get_alpha()
        ccache = {}
        cget = ccache.get
        base_c = color(*uc.MINIMAP_BASE_COLOR)
        base_s = uc.MINIMAP_BASE_SIZE
        tower_s = uc.MINIMAP_TOWER_SIZE

        def mm_rect(wx, wz, s, c):
            key = (c, _alpha)
            cc = cget(key)
            if cc is None:
                cc = color(*c)
                ccache[key] = cc
            u = (wx - ox) / span
            x = mx + u * size
            v = (wz - oz) / span
            y = my + v * size
            dr(int(x - s // 2), int(y - s // 2), s, s, cc)

        # 大本营（世界原点，白色块）
        mm_rect(universe.base_x + 0.5, universe.base_z + 0.5,
                base_s, uc.MINIMAP_BASE_COLOR)

        # 塔（用塔自身显示色）— 内联 mm_rect 体（坐标运算同序，省闭包调用）
        for tower in game.towers:
            c = tower.display_color
            key = (c, _alpha)
            cc = cget(key)
            if cc is None:
                cc = color(*c)
                ccache[key] = cc
            wx = tower.position[0]
            wz = tower.position[2]
            u = (wx - ox) / span
            x = mx + u * size
            v = (wz - oz) / span
            y = my + v * size
            dr(int(x - tower_s // 2), int(y - tower_s // 2), tower_s, tower_s, cc)

        self._render_enemies(game, mx, my, size, dr, ox, oz, span, _alpha,
                             ccache, cget)

    def _render_enemies(self, game, mx, my, size, dr, ox, oz, span, _alpha,
                        ccache, cget):
        """敌人标记（与塔同序的内联颜色缓存）。"""
        enemy_s = uc.MINIMAP_ENEMY_SIZE
        ecget = gamedata.ENEMY_COLORS.get
        enemy_fb = (255, 80, 80)
        # 敌人（按类型配色，未知类型红色兜底）— 同样内联
        for enemy in game.enemies:
            c = ecget(enemy.type_name, enemy_fb)
            key = (c, _alpha)
            cc = cget(key)
            if cc is None:
                cc = color(*c)
                ccache[key] = cc
            wx = enemy.position[0]
            wz = enemy.position[2]
            u = (wx - ox) / span
            x = mx + u * size
            v = (wz - oz) / span
            y = my + v * size
            dr(int(x - enemy_s // 2), int(y - enemy_s // 2), enemy_s, enemy_s, cc)

    def _render_spawners(self, game, universe, mx, my, size):
        """刷怪点分级标记。"""
        # 刷怪点分级：休眠 1px 暗灰（图内）；唤醒 3px 醒目色，
        # 出界的唤醒点用真方向边缘点（射线-矩形求交）
        for rt in game.spawners.values():
            sp = universe.spawners.get(rt.spawner_id)
            if sp is None:
                continue
            x, y = self._world_to_minimap(sp.x + 0.5, sp.z + 0.5, mx, my, size)
            if rt.mode in _SPAWNER_COLORS:
                if self._in_map(x, y, mx, my, size):
                    draw_rect(x - uc.MINIMAP_SPAWNER_SIZE // 2,
                              y - uc.MINIMAP_SPAWNER_SIZE // 2,
                              uc.MINIMAP_SPAWNER_SIZE,
                              uc.MINIMAP_SPAWNER_SIZE,
                              color(*_SPAWNER_COLORS[rt.mode]))
                else:
                    ex, ey = self._clip_to_rect(mx, my, size, x, y)
                    if ex is not None:
                        c = (uc.MINIMAP_EDGE_DOT_ACTIVE if rt.mode == "active"
                             else uc.MINIMAP_EDGE_DOT_SCOUTING)
                        draw_rect(ex - 1, ey - 1, 2, 2, color(*c))
            elif self._in_map(x, y, mx, my, size):
                draw_rect(x, y, 1, 1, color(*_SPAWNER_DORMANT_COLOR))

    def _render_camera_indicator(self, game, universe, mx, my, size):
        """相机指示标记。"""
        # 相机指示：图内画十字/视野框；图外画边缘方向箭头 + 距离
        cam = game.camera
        cx, cz = self._cam_xz(cam)
        if cam.is_2d():
            half_w = rl.GetScreenWidth() / (2 * cam.zoom_2d)
            half_h = rl.GetScreenHeight() / (2 * cam.zoom_2d)
            x0, y0 = self._world_to_minimap(cx - half_w, cz - half_h,
                                            mx, my, size)
            x1, y1 = self._world_to_minimap(cx + half_w, cz + half_h,
                                            mx, my, size)
        cam_dist = math.hypot(cx - universe.base_x, cz - universe.base_z)
        tx, ty = self._world_to_minimap(cx, cz, mx, my, size)
        if self._in_map(tx, ty, mx, my, size):
            if cam.is_2d():
                # 2D：视野矩形（世界半宽高 → 小地图），Scissor 自动裁剪
                draw_rect_lines(rect(x0, y0, x1 - x0, y1 - y0), 1,
                                color(*uc.MINIMAP_CAMERA_COLOR))
            else:
                # 3D：**渲染眼位**十字 + 按 distance 缩放的示意框。
                # 原地旋转（右键拖拽 / Q·E）语义是眼位固定、target 绕眼位
                # 公转——锚点必须用眼位（_cam_xz），勿回退 cam.target，否则
                # 指示点会绕圈甩动（用户所见"点来回转"）。
                # MM1：cam.distance 是世界单位，须先按视场角换算成地面半宽
                # （distance·tan(fov/2)），再乘小地图世界→像素比 size/span，
                # 否则把世界单位当像素、各倍程下示意框与真实视口严重不符
                # （与 2D 分支用 to_mm 换算的口径一致）。
                # CM5-3：复用本帧已取的 camera3d（render 顶部一次性取用），
                # 渲染链内不再二次调用 get_camera3d（带缓存副作用/分配）；
                # render 之外回退自行调用，行为不变。
                _cam3d = getattr(self, "_frame_cam3d", None)
                if _cam3d is None:
                    _cam3d = cam.get_camera3d()
                _eye, _tgt, _up, _fovy, _proj = _cam3d
                _world_half = cam.distance * math.tan(math.radians(_fovy) * 0.5)
                r = max(4.0, min(size // 5, _world_half * size / self._span))
                c = color(*uc.MINIMAP_CAMERA_3D_COLOR)
                draw_line(tx - r, ty, tx + r, ty, c)
                draw_line(tx, ty - r, tx, ty + r, c)
                draw_rect_lines(rect(tx - r, ty - r, 2 * r, 2 * r), 1, c)
        else:
            self._draw_edge_arrow(mx, my, size, tx, ty, cam_dist)

    def _in_map(self, x, y, mx, my, size):
        """屏幕点是否落在小地图矩形内（含上/左边，不含右/下边）"""
        return 0 <= x - mx < size and 0 <= y - my < size

    @staticmethod
    def _clip_to_rect(mx, my, size, x, y):
        """图外点 → 从矩形中心引射线与内缩边界求交，返回边缘点。

        保持真实方向（区别于两轴独立钳制的方向歪曲）。
        """
        inset = 3
        lo_x, hi_x = mx + inset, mx + size - inset
        lo_y, hi_y = my + inset, my + size - inset
        cx, cy = mx + size / 2.0, my + size / 2.0
        dx, dy = x - cx, y - cy
        if dx == 0 and dy == 0:
            return None
        t = float("inf")
        if dx > 0:
            t = min(t, (hi_x - cx) / dx)
        elif dx < 0:
            t = min(t, (lo_x - cx) / dx)
        if dy > 0:
            t = min(t, (hi_y - cy) / dy)
        elif dy < 0:
            t = min(t, (lo_y - cy) / dy)
        if t == float("inf") or t <= 0:
            return None
        return cx + dx * t, cy + dy * t

    def _draw_edge_arrow(self, mx, my, size, tx, ty, dist):
        """相机出界：沿边缘滑动的方向箭头 + 距离数字（格）"""
        ex, ey = self._clip_to_rect(mx, my, size, tx, ty)
        if ex is None:
            return
        dx, dy = tx - (mx + size / 2.0), ty - (my + size / 2.0)
        n = math.hypot(dx, dy)
        if n < 1e-6:
            return
        ux, uy = dx / n, dy / n
        c = color(*uc.MINIMAP_ARROW_COLOR)
        # 短杆 + 三角尖（指向图外方向）
        bx, by = ex - ux * 9, ey - uy * 9
        draw_line(bx, by, ex, ey, c)
        px_, py_ = -uy, ux
        draw_line(ex, ey, ex - ux * 5 + px_ * 4, ey - uy * 5 + py_ * 4, c)
        draw_line(ex, ey, ex - ux * 5 - px_ * 4, ey - uy * 5 - py_ * 4, c)
        # 距离文字（≥1000 显示 1.2k），贴边时翻到内侧
        label = f"{int(round(dist))}" if dist < 1000 else f"{dist / 1000:.1f}k"
        tw = measure_text(label, uc.MINIMAP_HINT_SIZE)
        lx = int(ex) + 6 if ex <= mx + size - tw - 10 else int(ex) - tw - 6
        ly = int(ey) - 14 if ey >= my + 20 else int(ey) + 6
        draw_text(label, lx, ly, uc.MINIMAP_HINT_SIZE, c)

    # ─── 交互 ────────────────────────────────────────────

    def handle_click(self, game, mouse_x, mouse_y) -> bool:
        """点击落在小地图内则跳转相机，返回是否命中（命中时调用方不再下发）"""
        mx, my, size, _ = self.get_rect()
        if not (mx <= mouse_x < mx + size and my <= mouse_y < my + size):
            return False
        wx = self._origin_x + (mouse_x - mx) / size * self._span
        wz = self._origin_z + (mouse_y - my) / size * self._span

        cam = game.camera
        if cam.is_2d():
            cam.pos_2d = (wx, 0, wz)
        else:
            # history#R1-A5：未加载区块 get_surface_height_smooth_safe 返回默认 5.0，
            # 初始倍程 128 可点远处未加载区 → target 锁死 y≈6、视线垂直错位
            # 不自校正。已加载区块保持平滑插值；未加载改用纯噪声+覆盖层查询
            # （不触发生成、与烘焙同源），始终精确。
            u = game.universe
            _cx = int(wx // config.CHUNK_SIZE)
            _cz = int(wz // config.CHUNK_SIZE)
            if u.get_chunk_safe(_cx, _cz) is not None:
                wy = u.get_surface_height_smooth_safe(wx, wz) + 1
            else:
                wy = u.get_surface_top_over_footprint_pure(wx, wz, 0.0) + 1.0
            cam.target = (wx, wy, wz)
        return True
