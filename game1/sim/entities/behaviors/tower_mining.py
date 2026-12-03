"""entities/behaviors/tower_mining.py - Tower 开采行为（T1）。

把 entities/core.py 的 Tower 开采方法原样搬入本模块；7.2.2 函数化后
不再有属性代理，t.X 即 tower.X。Tower 保留一行委托（temporary_wrappers.md，
Stage 6 删）。
"""

import math
import config
import gamedata
from items import TOOL_TYPES, block_harvest_kg, material_volume_m3
from blocks import is_solid, get_block as _block_def, BLOCK_ID


"""Tower 开采行为。"""

def _column_stop_reason(t, universe, x, z):
    """返回该列停采原因（None=可继续开采）。

    条件（对应需求）：
      A. 下方只剩一层实体方块（front 下一格 y-1 为非基岩实体且 y-2 不是实体
         或已是基岩下方）→ 停（保护底层，不挖穿）；
      B. 超出开采范围（放置面高度 - front ≥ mine_range）→ 停；
      C. 下一格不可挖（水/岩浆/基岩/空气）→ 停；
      D. 工具档位不足以挖该方块（mining_tier > 工具档）→ 停。
    """
    ring_range = int(t.type_def.mining_attr("mine_range", 24) or 24)
    start = t.mine_start_surface.get((x, z))
    if start is None:
        return "未初始化"
    col = t.mine_shaft.get((x, z))
    front = col["front"] if col else start
    # B. 超开采范围
    if start - front >= ring_range:
        return f"已达开采深度上限 {ring_range}"
    # 下一块
    nx, ny, nz = x, front, z
    # 先探测下一格是否存在可挖方块
    if ny < 2:
        return "已达基岩层"
    nid = universe.get_block(nx, ny, nz)
    from blocks import BLOCK_ID as _bid
    if nid in (_bid["air"], _bid["water"], _bid["lava"], _bid["bedrock"]):
        return "已挖空/不可挖层"
    # A. 下方只剩一层实体（front-1 实体 且 front-2 非实体或<2）→ 保护底层
    if front - 1 >= 2:
        below_id = universe.get_block(nx, front - 1, nz)
        below_solid = below_id not in (_bid["air"], _bid["water"], _bid["lava"], _bid["bedrock"])
        if below_solid:
            below2_id = universe.get_block(nx, front - 2, nz)
            below2_solid = below2_id not in (_bid["air"], _bid["water"], _bid["lava"], _bid["bedrock"])
            if not below2_solid:
                return "下方仅剩一层，停止开采"
    # D. 工具档位不足
    need_tier = _block_def(nid).mining_tier
    tool_tier, _ = t.mining_tool_stats()
    if need_tier > tool_tier:
        return f"需采掘档位 {need_tier} (当前 {tool_tier})"
    return None

def _update_mining(t, dt, universe):
    """开采塔竖井开采（每帧调用）。"""
    if not t.is_mining:
        return
    from blocks import BLOCK_ID as _bid, get_block as _get_block
    # 全塔工具/仓储先决
    tool_tier, tool_speed = t.mining_tool_stats()
    if tool_speed <= 0:
        t.mining_reason = "无采掘工具"
        return
    # 初始化各列（放置面）
    for (x, z) in t.shaft_cells():
        if (x, z) not in t.mine_start_surface:
            t.mine_start_surface[(x, z)] = int(universe.surface_height_at(x, z))
    reason = None
    progress = False
    global_stop = False  # 全塔级停因（仓储类），不受其他列 progress 掩盖
    for (x, z) in t.shaft_cells():
        stop, stop_all = _mine_column(t, dt, universe, _get_block, x, z,
                                           tool_speed)
        if stop_all:
            # 原实现满仓分支先记录停因文本再 break（仓储已满/仓储空间
            # 不足），否则 post-loop 的 mining_reason 会丢提示（B2 回归）。
            reason = stop
            global_stop = True
            break
        if stop is not None:
            if reason is None:
                reason = stop
            continue
        progress = True
    # BUG-130：本次调用若确实削掉过方块，统一 bump 一次 world_version，
    # 让 pathfinder 版本门控缓存（corridor 高度 / variants）按开采后地形
    # 失效重算。digs 由 mine_duration 间隔，不会每帧触发，无抖动/刷屏风险。
    if t._mining_surface_modified:
        universe.bump_world_version()
        t._mining_surface_modified = False

    # mining_reason 是"全塔暂停原因"（None=运行中）。仓储类是全塔级停因，
    # 直接生效；其余为单列停因，只要还有任一列在推进就不覆盖成"停"（BUG-032）。
    if global_stop:
        t.mining_reason = reason
    else:
        t.mining_reason = None if progress else reason

def _mine_column(t, dt, universe, _get_block, x, z, tool_speed):
    """开采单列一格：返回 (单列停因, 是否全塔级停因)。

    单列停因非 None 表示该列本帧不可推进（跳过，不计 progress）；
    全塔级停因为 True 表示仓储满/空间不足，立即终止全塔（break 语义）。
    """
    col = t.mine_shaft.setdefault((x, z), {"front": None, "timer": 0.0})
    if col["front"] is None:
        # 首块 = 该列放置面地表顶方块（从顶向下逐块采）
        col["front"] = t.mine_start_surface[(x, z)]
    # 满仓：全塔暂停（仓储无空间）
    if t.storage_free() <= 0:
        return "仓储已满", True
    stop = _column_stop_reason(t, universe, x, z)
    if stop:
        return stop, False
    col["timer"] -= dt
    if col["timer"] > 0:
        return None, False
    mined = _mine_block(t, universe, _get_block, x, z, col, tool_speed)
    if mined is not None:
        # mined = 全塔级停因文本（仓储空间不足）
        return mined, True
    return None, False

def _mine_block(t, universe, _get_block, x, z, col, tool_speed):
    """削当前格方块并收获（先 peek 确认容量，装得下才真正削方块）。

    返回 None 表示本格已处理（推进或跳过）；返回文本表示全塔级停因
    （仓储空间不足），调用方立即终止全塔。
    """
    # 先非破坏性 peek 当前格（R1-B2：原实现先 dig_block_id（方块已从世界
    # 移除）后查容量，装不下时方块已销毁——注释承诺"装不下则暂停、
    # 不消耗方块"与代码顺序矛盾。改为先 peek 决定收获内容，容量
    # 装得下才真正削方块；满仓停因不消耗任何方块。）
    block_id = universe.get_block(x, col["front"], z)
    if block_id == 0:
        # front 已是空气（或 peek 语义下不可采）：跳过该格继续向下，
        # 避免同格无限空转卡死（BUG-034）。重置计时使下一格按正常节奏开采。
        col["front"] -= 1
        col["timer"] = t.mine_duration(tool_speed)
        return None
    _hb = _get_block(block_id).hardness_s
    bdef = _get_block(block_id)
    mat = bdef.harvest_material
    # v13.1：按产出体积结算（1 格 = 1 m³ → 密度×1 kg），不再按参考件件数。
    mat_kg = block_harvest_kg(bdef)
    # 采集前确认余量装得下本块收获：否则挖了却被 deposit() 截断丢弃
    # （BUG-033 / R1-B2）。装不下则全塔暂停并给出停因，不消耗方块。
    if mat and material_volume_m3(mat, mat_kg) > t.storage_free():
        return "仓容不足"
    # 容量确认后才真正削方块。dig_block_id 返回 0 = 守卫拒绝（非纯
    # 陆地/大本营禁区/基岩/水/岩浆等）：液体/基岩层与 peek 判据不一致
    # 时按 BUG-034 语义跳过推进，不误耗方块。
    dug = universe.dig_block_id(x, col["front"], z)
    if dug == 0:
        col["front"] -= 1
        col["timer"] = t.mine_duration(tool_speed, _hb)
        return None
    # BUG-130：本格确有方块被削 → 该列列顶可能下移。
    # 标记本次会话改过地形，待列循环结束后统一 bump world_version。
    # 依据 world.py dig_block_id 契约（L436-438）：挖掘逐格连续，不
    # 在 dig_block_id 内推进 world_version，会话结束由调用方（开采塔）
    # 统一 bump_world_version，避免逐格 bump 让变体缓存/小地图反复失效。
    t._mining_surface_modified = True
    if mat:
        t.deposit(mat, mat_kg)
    col["front"] -= 1
    col["timer"] = t.mine_duration(tool_speed, _hb)
    return None

def shaft_cells(t):
    """内部竖井格 = 足迹去掉外围 ring 圈（默认 ring=1）。

    以足迹格包围盒计算边缘距离，奇/偶足迹都正确。
    """
    ring = int(t.type_def.mining_attr("ring", 1) or 1)
    cells = t.footprint_cells()
    if not cells:
        return []
    xs = [c[0] for c in cells]
    zs = [c[1] for c in cells]
    x0, x1 = min(xs), max(xs)
    z0, z1 = min(zs), max(zs)
    out = []
    for (x, z) in cells:
        edx = min(x - x0, x1 - x)
        edz = min(z - z0, z1 - z)
        if edx >= ring and edz >= ring:
            out.append((x, z))
    return out

def mining_tool_stats(t):
    """返回 (max_tier, max_speed)：塔内仓储挂载的采掘工具最高档与速度系数。

    无采掘工具返回 (0, 0.0)。多把工具取最高档；同档取最快速度。
    """
    best_tier, best_speed = 0, 0.0
    for tool in t.storage.get("tools", ()):  # type: ignore
        tdef = TOOL_TYPES.get(tool)
        if tdef is None or tdef.mining_speed <= 0:
            continue
        if tdef.mining_tier > best_tier or (tdef.mining_tier == best_tier and tdef.mining_speed > best_speed):
            best_tier, best_speed = tdef.mining_tier, tdef.mining_speed
    return best_tier, best_speed

def mine_duration(t, tool_speed: float, hardness_s: float = None) -> float:
    """开采一块的耗时（秒，工业级：hardness_s ÷ (tool_speed × 3)）。

    石镐挖石 20s / 铁镐 10s / 蒸汽凿岩机 5s——比玩家徒手（60s）与敌人
    （tank 10s）快，体现工业化开采。方块无硬度数据时回退 mining 段的
    base_mine_time。随升级提速、随 mine_speed_mult 缩放。
    """
    if hardness_s is not None and hardness_s > 0:
        base = hardness_s / config.MINING_TOWER_HARDNESS_DIV
    else:
        base = float(t.type_def.mining_attr("base_mine_time", 2.0) or 2.0)
    mult = float(t.type_def.mining_attr("mine_speed_mult", 1.0) or 1.0)
    speed_up = 1.0 - 0.12 * (t.level - 1)
    return max(0.2, base * mult / max(0.01, tool_speed) * speed_up)

def _init_mining_state(t, tower_type):
    """初始化开采塔字段（is_mining 才有意义）。"""
    # ─── 开采塔字段（is_mining 才有意义） ─────────────────
    # footprint: 放置时选定的足迹 (m, n)，锚点=position 所在格居中。
    # mine_start_surface: {列(x,z): 放置面高度}，开采深度相对它算。
    # mine_shaft: {列(x,z): {"front": y 当前挖到的格, "timer": 计时}}。
    t.footprint = (int(tower_type.mining_attr("footprint_min", 3)),
                      int(tower_type.mining_attr("footprint_min", 3)))
    t.mine_start_surface = {}
    t.mine_shaft = {}
    t._mining_surface_modified = False  # 本次会话是否改过列顶（统一 bump）
    t.mining_reason = None  # 全塔暂停原因（None=运行；文本=停采原因）
