"""
power.py - 电力系统模拟核心（发电站 · 电网 · 电池储能）

纯逻辑、可单测、不依赖 raylib。仅 import config / gamedata / math。

设计（对应 plan §3）：
  - 电线（CableSegment）一格一段、无方向、4 邻接成网。电流 = 功率 / 电压，
    损耗 = Σ I²·R（每格电阻）。电流超限 → 该段跳闸（暂态断路、自动恢复）。
  - 发电站（Tower.power_kind=="station"）按额定功率 × 环境系数出力
    （光伏随昼夜/雨雪，风电随场址微选址/风况），燃电站消耗燃料：
    消耗 = 产出_w·dt / (效率·热值)。
  - 电池（Tower.power_kind=="battery"）同型 4 邻接成组，按真实串并联/短路/
    断路语义分析（v13.2）：自由端（度=1）= 两极；最长简单路径 = 有效串联串
    （V=N·V₀，E=N·E₀，I_max=I₀）；弦旁路段 = 短路、悬挂支路 = 断路、其余
    回路 = 短路，故障只失效对应电池节（其余节与电网继续工作）；无自由端的
    纯环/实心块整组失效。并联由多条独立串联串接同一电线组件（总线层）实现。
  - 电网组件 = 电线连通块。组件电压级 = 组件内装置/电线的等级；多级混接 →
    "电压冲突"（警告、不传输）。装置电压级与组件级不匹配 → 不挂接。
  - 功率平衡：源（电站发电 + 电池放电）与 汇（电池充电 + 用电端 demand）按
    比例缩放取小，生成树上求各段功率流 → 电流 → 损耗 → 扣损交付/弃电/削峰。
    电池充放电按往返效率 config.POWER_BATTERY_EFF 结算储能。

电压等级标称（gamedata.VOLTAGE_CLASS_NOMINAL）: LV=220V MV=10000V HV=110000V。
"""

import config
import gamedata
import math

# ─── 方向（与 belts 同构） ───────────────────────────────────
N, E, S, W = 0, 1, 2, 3
DXDZ = ((0, -1), (1, 0), (0, 1), (-1, 0))


def wire_def(kind: str) -> dict:
    """电线类型定义（唯一事实来源在 data/wires.json）。"""
    return gamedata.WIRES_RAW.get(kind, {})


def voltage_nominal(vclass: str) -> float:
    """电压等级 → 标称电压（伏）。未知等级回落 LV。"""
    return gamedata.VOLTAGE_CLASS_NOMINAL.get(vclass, 220.0)


def class_of_voltage(v: float) -> str:
    """电压（伏）→ 等级。分类边界只读 gamedata.VOLTAGE_CLASS_MAX_V（7.6.3 单
    一真源；历史上边界数值硬编码于此，与数据表存在两处漂移风险）。"""
    for vc in ("LV", "MV", "HV"):
        if v <= gamedata.VOLTAGE_CLASS_MAX_V[vc]:
            return vc
    return "HV"


# ─── 电线 ────────────────────────────────────────────────────

class CableSegment:
    """一段电线（一格）。kind ∈ wires.json 的键。无方向、4 邻接。"""

    __slots__ = ("entity_id", "kind", "cell", "y", "voltage_class", "rated_voltage_v",
                 "max_current_a", "resistance", "current", "trip_timer",
                 "tripped", "loss_w")

    def __init__(self, kind, cell, y):
        self.entity_id = 0          # 稳定实体 ID（7.3.5；EntityStore 分配）
        self.kind = kind
        self.cell = (int(cell[0]), int(cell[1]))
        self.y = float(y)
        d = gamedata.WIRES_RAW.get(kind, {})
        self.voltage_class = str(d.get("voltage_class", "LV"))
        self.rated_voltage_v = float(d.get("rated_voltage_v", 220.0))
        self.max_current_a = float(d.get("max_current_a", 30.0))
        self.resistance = float(d.get("resistance_per_tile", 0.05))
        self.current = 0.0
        self.trip_timer = 0.0
        self.tripped = False
        self.loss_w = 0.0

    def is_overloaded(self, current_a: float) -> bool:
        """电流是否超额定（跳闸判定）。"""
        return current_a > self.max_current_a


# ─── 塔判定（duck-typing，不 import entities 避免循环） ──────

def is_station(t) -> bool:
    return getattr(t, "power_kind", None) == "station"


def is_battery(t) -> bool:
    return getattr(t, "power_kind", None) == "battery"


def is_power_building(t) -> bool:
    return is_station(t) or is_battery(t)


def battery_charge_frac(charge_j, capacity_j) -> float:
    """电池储能占比（0..1，两端夹取）。

    充放电结算/读档可能留下微小负电量或超容量数值；渲染与 HUD 若只夹
    上界，2D 储能条会画负高度、HUD 会显示负百分比（history#R17-battery-frac）。
    容量下限与各处既有 `max(1e-6, ...)` 口径一致，避免除零。
    """
    cap = max(1e-6, float(capacity_j))
    return max(0.0, min(1.0, float(charge_j) / cap))


# ─── 电池成组 ────────────────────────────────────────────────

def _battery_adj(cells):
    """cells: list[Tower]。返回 {tower: [邻居tower]}（4 邻接）。"""
    pos = {}
    for t in cells:
        pos[(math.floor(t.position[0]), math.floor(t.position[2]))] = t
    adj = {t: [] for t in cells}
    for t in cells:
        tx, tz = math.floor(t.position[0]), math.floor(t.position[2])
        for dx, dz in DXDZ:
            nb = pos.get((tx + dx, tz + dz))
            if nb is not None and nb is not t:
                adj[t].append(nb)
    return adj


# ─── 电池组拓扑（真实电学：串联 / 短路 / 断路，故障局部化） ──
# 4 邻接 = 理想导线；每节 = 理想电源 V₀/E₀/I₀。自由端子 = 度为 1 的节。
# 组内不再有"并联"判定：4 邻接网格上两端子间的点不交路径不可达；并联由
# 多条独立串联串各自接同一段电线（总线层）实现。

_MAX_TERMINALS = 16       # >2 端子时参与"最远一对"搜索的上限
_MAX_PATH_STEPS = 20000   # 最长简单路径 DFS 预算（每帧分析，防大网格爆炸）


def _bfs_distances(adj, start):
    """无权图 BFS 距离表（只用于选最远端子对）。"""
    dist = {start: 0}
    queue = [start]
    for cur in queue:
        for nb in adj.get(cur, ()):
            if nb not in dist:
                dist[nb] = dist[cur] + 1
                queue.append(nb)
    return dist


def _bfs_path(adj, a, b, coord):
    """BFS 最短路径（DFS 超预算时的确定性回退）。"""
    prev = {a: None}
    queue = [a]
    for cur in queue:
        for nb in sorted(adj.get(cur, ()), key=lambda t: coord[t]):
            if nb in prev:
                continue
            prev[nb] = cur
            if nb is b:
                path = []
                node = b
                while node is not None:
                    path.append(node)
                    node = prev[node]
                path.reverse()
                return path
            queue.append(nb)
    return []


def _pick_terminal_pair(terminals, adj, coord):
    """选有效两极：2 个直接用；>2 选图距离最远的一对（确定性 tie-break）。"""
    cand = sorted(terminals, key=lambda t: coord[t])[:_MAX_TERMINALS]
    if len(cand) < 2:
        return None
    if len(cand) == 2:
        return cand[0], cand[1]
    best = None
    best_d = -1
    for i in range(len(cand)):
        dist = _bfs_distances(adj, cand[i])
        for j in range(i + 1, len(cand)):
            d = dist.get(cand[j], -1)
            if d > best_d:          # 严格大于 → 平局保留坐标序最小的一对
                best = (cand[i], cand[j])
                best_d = d
    return best


def _longest_simple_path(adj, a, b, coord):
    """a→b 最长简单路径（限界 DFS，迭代避免递归深度）。

    返回 (path, limited)。超预算时用当前最优路径（无则 BFS 最短路径），
    保证每帧 O(_MAX_PATH_STEPS) 有界。
    """
    order = {t: sorted(adj.get(t, ()), key=lambda x: coord[x]) for t in adj}
    best = []
    best_len = 0
    path = [a]
    visited = {a}
    stack = [[a, 0]]          # [node, next neighbor index]
    steps = 0
    while stack:
        node, idx = stack[-1]
        nbrs = order.get(node, ())
        if idx >= len(nbrs):
            stack.pop()
            if len(path) > 1:
                visited.discard(path.pop())
            continue
        stack[-1][1] = idx + 1
        steps += 1
        if steps > _MAX_PATH_STEPS:
            if not best:
                return _bfs_path(adj, a, b, coord), True
            return best, True
        nb = nbrs[idx]
        if nb in visited:
            continue
        if nb is b:
            if len(path) + 1 > best_len:
                best = list(path) + [b]
                best_len = len(path) + 1
            continue
        visited.add(nb)
        path.append(nb)
        stack.append([nb, 0])
    if not best:
        return _bfs_path(adj, a, b, coord), False
    return best, False


def _bypass_chords(path, adj, coord):
    """剔除被"弦"旁路的电池节。

    弦 = 连接有效串上两个非相邻节的邻接边（零阻导线）。弦会旁路两节之间
    的电池段：这些节处在闭合回路里（环流/发热），标记为短路并移出有效串。
    重复直到有效串上不再有弦。
    """
    path = list(path)
    bypassed = []
    while True:
        index = {t: i for i, t in enumerate(path)}
        cut = None
        for i, u in enumerate(path):
            for v in sorted(adj.get(u, ()), key=lambda x: coord[x]):
                j = index.get(v)
                if j is None or abs(i - j) <= 1:
                    continue
                lo, hi = (i, j) if i < j else (j, i)
                cut = (lo, hi)
                break
            if cut is not None:
                break
        if cut is None:
            return path, bypassed
        lo, hi = cut
        bypassed.extend(path[lo + 1:hi])
        path = path[:lo + 1] + path[hi:]


def _classify_faults(adj, valid_set, bypassed):
    """把非有效节分类为短路/断路。

    先标旁路段为短路；再从非有效节里反复剪掉度为 1 的（断路 = 开链路），
    剩余非有效节必然处在环/网格里 → 短路。有效串节点受保护、永不剪除。
    """
    faults = {}
    for t in bypassed:
        if t not in valid_set:
            faults[t] = "短路（被旁路）"
    removed = set(faults)
    deg = {}
    for t in adj:
        if t in removed:
            continue
        deg[t] = sum(1 for nb in adj[t] if nb not in removed)
    stack = [t for t in adj
             if t not in valid_set and t not in removed
             and deg.get(t, 0) <= 1]
    while stack:
        t = stack.pop()
        if t in valid_set or t in removed:
            continue
        removed.add(t)
        faults[t] = "断路（未接端子）"
        for nb in adj.get(t, ()):
            if nb in removed or nb in valid_set or nb not in deg:
                continue
            deg[nb] -= 1
            if deg[nb] <= 1:
                stack.append(nb)
    for t in adj:
        if t not in valid_set and t not in removed:
            faults[t] = "短路（回路）"
    return faults


def analyze_battery_group(towers):
    """分析一组同型电池的真实串并联/短路/断路拓扑（v13.2）。

    模型：4 邻接 = 理想导线；每节 = 理想电源 V₀/E₀/I₀；自由端子 = 度为 1。
      - 单节 = single（自身两极）。
      - 自由端子 <2（纯环/实心块）→ 无可用两极，全部节短路失效。
      - 自由端子 >2 → 取图距离最远的一对为两极，其余端子侧按断路处理。
      - 两极间最长简单路径 = 有效串联串；弦旁路段短路失效；
        悬挂支路断路失效；其余非有效节按回路短路失效。
    故障只影响对应电池节，有效串照常充放电（运行时由 valid/faults 驱动）。

    返回：
      {"kind": "series"|"single"|"invalid",
       "v": 组电压(伏), "energy_j": 有效容量(焦), "i_max": 最大电流(安),
       "n": 总节数, "n_valid": 有效节数,
       "valid": [有效 Tower], "faults": {Tower: 原因},
       "warning": 汇总文本或 None}
    """
    if not towers:
        return {"kind": "invalid", "v": 0, "energy_j": 0, "i_max": 0,
                "n": 0, "n_valid": 0, "valid": [], "faults": {},
                "warning": "空组"}
    v0 = float(getattr(towers[0], "cell_voltage_v", 1.0))
    e0 = float(getattr(towers[0], "cell_energy_j", 1.0))
    i0 = float(getattr(towers[0], "cell_max_current_a", 1.0))
    n = len(towers)
    if n == 1:
        return {"kind": "single", "v": v0, "energy_j": e0, "i_max": i0,
                "n": 1, "n_valid": 1, "valid": [towers[0]], "faults": {},
                "warning": None}
    adj = _battery_adj(towers)
    coord = {t: (math.floor(t.position[0]), math.floor(t.position[2]))
             for t in towers}
    terminals = [t for t in towers if len(adj[t]) == 1]
    pair = _pick_terminal_pair(terminals, adj, coord) if len(terminals) >= 2 \
        else None
    if pair is None:
        faults = {t: "短路（闭环/无自由端子）" for t in towers}
        return {"kind": "invalid", "v": 0.0, "energy_j": 0.0, "i_max": 0.0,
                "n": n, "n_valid": 0, "valid": [], "faults": faults,
                "warning": f"电池组无自由端子（闭环短路），{n} 节全部失效"}
    a, b = pair
    path, limited = _longest_simple_path(adj, a, b, coord)
    if len(path) < 2:
        faults = {t: "短路（无法形成通路）" for t in towers}
        return {"kind": "invalid", "v": 0.0, "energy_j": 0.0, "i_max": 0.0,
                "n": n, "n_valid": 0, "valid": [], "faults": faults,
                "warning": f"电池组无法形成通路，{n} 节全部失效"}
    path, bypassed = _bypass_chords(path, adj, coord)
    valid = list(path)
    faults = _classify_faults(adj, set(valid), bypassed)
    n_valid = len(valid)
    warning = None
    if faults:
        n_short = sum(1 for r in faults.values() if r.startswith("短路"))
        n_open = sum(1 for r in faults.values() if r.startswith("断路"))
        parts = []
        if n_short:
            parts.append(f"短路 {n_short} 节")
        if n_open:
            parts.append(f"断路 {n_open} 节")
        warning = "电池组：" + "、".join(parts) + f"（有效 {n_valid} 节）"
        if limited:
            warning += "（组过大，拓扑近似）"
    elif limited:
        warning = "电池组过大，拓扑近似"
    return {"kind": "single" if n_valid == 1 else "series",
            "v": n_valid * v0, "energy_j": n_valid * e0, "i_max": i0,
            "n": n, "n_valid": n_valid, "valid": valid, "faults": faults,
            "warning": warning}


def _battery_group_class(v: float) -> str:
    """组电压 → 等级（决定能否接入电网电压级）。"""
    return class_of_voltage(v)


# ─── 环境系数 ────────────────────────────────────────────────

def _hash01(x: int, z: int) -> float:
    """确定性 [0,1) 哈希（FNV-1a 精简版）。"""
    h = 2166136261
    for v in (x, z):
        h ^= (v & 0xFFFFFFFF)
        h = (h * 16777619) & 0xFFFFFFFF
    return (h % 100000) / 100000.0


def wind_factor(x: int, z: int) -> float:
    """风电站场址系数（0.35–1.25）：确定性哈希，表示微观选址差异。

    与天气风况解耦：实际出力再乘 wind_weather_factor(universe)。
    """
    return 0.35 + _hash01(x, z) * 0.90


def wind_weather_factor(universe) -> float:
    """风况系数（0.25–1.25）：随 WeatherState.wind_strength(0.1–0.8) 变化。

    universe 无 weather（无头测试）→ 1.0。风力机偏航对风，风向不影响出力。
    """
    if universe is None:
        return 1.0
    w = getattr(universe, "weather", None)
    if w is None:
        return 1.0
    ws = float(getattr(w, "wind_strength", 0.0) or 0.0)
    return 0.25 + min(1.0, max(0.0, ws) / 0.8)


def solar_factor(universe) -> float:
    """光伏出力系数 = 太阳高度角(昼夜) × 云层衰减。

    昼夜相位与 worldgen.day_progress 一致：0=06:00 日出、0.25=正午、
    0.5=18:00 日落、0.75=午夜；夜间出力 0。云层：雨/雪时
    1 - 0.6×intensity。universe 为 None（无头测试）→ 1.0。
    """
    if universe is None:
        return 1.0
    day_time = float(getattr(universe, "day_time", 0.0) or 0.0)
    p = (day_time / config.DAY_LENGTH_S) % 1.0
    sun = math.sin(math.pi * p / 0.5) if p < 0.5 else 0.0
    cloud = 1.0
    w = getattr(universe, "weather", None)
    if w is not None and (getattr(w, "is_raining", False)
                          or getattr(w, "is_snowing", False)):
        cloud = max(0.0, 1.0 - 0.6 * float(
            getattr(w, "intensity", 0.0) or 0.0))
    return max(0.0, min(1.0, sun * cloud))


def env_factor(station, x, z, universe) -> float:
    """电站环境系数。cond 为 water_adjacent(1.0)/wind/solar。"""
    cond = getattr(station, "condition_kind", None)
    if cond == "wind":
        return wind_factor(x, z) * wind_weather_factor(universe)
    if cond == "solar":
        return solar_factor(universe)
    return 1.0


# ─── 电站发电 ────────────────────────────────────────────────

def station_generation_w(station, dt, universe) -> tuple:
    """电站本帧可出力（瓦）→ (gen_w, message)。燃电站受燃料存量限制。"""
    rated = float(getattr(station, "rated_kw", 0.0)) * 1000.0
    x, z = math.floor(station.position[0]), math.floor(station.position[2])
    factor = env_factor(station, x, z, universe)
    gen = rated * factor
    fuels = getattr(station, "fuel_types", None)
    if not fuels:
        return gen, None
    eff = float(getattr(station, "efficiency", 1.0))
    max_by_fuel = 0.0
    fuel = getattr(station, "power_fuel", {})
    for fname in fuels:
        kg = fuel.get(fname, 0.0)
        if kg <= 0:
            continue
        hv = float(gamedata.FUEL_J_PER_KG.get(fname, 0.0) or 0.0)
        if hv <= 0:
            continue
        avail_w = kg * hv * eff / max(dt, 1e-6)
        if avail_w > max_by_fuel:
            max_by_fuel = avail_w
    if max_by_fuel <= 0:
        return 0.0, "缺燃料"
    return min(gen, max_by_fuel), None


def consume_station_fuel(station, gen_w, dt) -> dict:
    """按产出扣燃料（按每 kg 热值降序消耗）。返回实际扣减 dict {fuel: kg}。"""
    if gen_w <= 0 or dt <= 0:
        return {}
    fuels = getattr(station, "fuel_types", None) or []
    eff = float(getattr(station, "efficiency", 1.0))
    if eff <= 0:
        return {}
    # 累积燃料需求（焦耳）：按公式 消耗 = 产出_w·dt/(效率·热值)。
    # 用分数累积器跨帧摊销，避免每帧 ceil 抹平。
    acc = float(getattr(station, "fuel_need_acc", 0.0) or 0.0)
    acc += gen_w * dt / eff
    fuel = getattr(station, "power_fuel", {})
    spent = {}
    for fname in sorted(fuels,
                        key=lambda f: -float(gamedata.FUEL_J_PER_KG.get(f, 0.0) or 0.0)):
        if acc <= 0:
            break
        per_kg = float(gamedata.FUEL_J_PER_KG.get(fname, 0.0) or 0.0)
        if per_kg <= 0:
            continue
        kg = float(fuel.get(fname, 0.0) or 0.0)
        if kg <= 0:
            continue
        n_use = min(kg, acc / per_kg)
        if n_use > 0:
            left = kg - n_use
            if left <= 1e-9:
                fuel.pop(fname, None)
            else:
                fuel[fname] = left
            spent[fname] = spent.get(fname, 0.0) + n_use
            acc -= n_use * per_kg
    # 保留不足一帧的余量到下一帧（仅当仍有燃料可用时累积）
    if any(v > 0 for v in fuel.values()):
        station.fuel_need_acc = max(0.0, acc)
    else:
        station.fuel_need_acc = 0.0
    return spent


# ─── 电网求解 ────────────────────────────────────────────────

class PowerState:
    """一次求解的快照结果（每组件统计 + 全局统计）。"""

    def __init__(self):
        self.components = []
        self.total_generation_w = 0.0
        self.total_charge_w = 0.0
        self.total_discharge_w = 0.0
        self.total_loss_w = 0.0
        self.total_waste_w = 0.0
        self.total_deficit_w = 0.0
        self.tripped_count = 0
        self.warnings = []

    def summarize(self) -> dict:
        return {
            "generation_w": self.total_generation_w,
            "charge_w": self.total_charge_w,
            "discharge_w": self.total_discharge_w,
            "loss_w": self.total_loss_w,
            "waste_w": self.total_waste_w,
            "deficit_w": self.total_deficit_w,
            "tripped": self.tripped_count,
            "warnings": len(self.warnings),
        }


def _build_wire_graph(wires):
    """电线连通块（跳过跳闸中的）。返回 (cell→idx, {idx: [(nb_idx, wire)]})。"""
    active_idx = [i for i, w in enumerate(wires) if not w.tripped]
    cell_to_idx = {wires[i].cell: i for i in active_idx}
    adj = {i: [] for i in active_idx}
    for i in active_idx:
        w = wires[i]
        for dx, dz in DXDZ:
            nb_cell = (w.cell[0] + dx, w.cell[1] + dz)
            j = cell_to_idx.get(nb_cell)
            if j is not None:
                adj[i].append((j, w))
    return cell_to_idx, adj


def _connected_components(node_indices, adj):
    seen = set()
    comps = []
    for start in node_indices:
        if start in seen:
            continue
        comp = []
        stack = [start]
        seen.add(start)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nb, _w in adj.get(cur, ()):
                if nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        comps.append(comp)
    return comps


def _spanning_tree(comp, adj):
    parent = {}
    children = {i: [] for i in comp}
    root = comp[0]
    parent[root] = (None, None)
    seen = {root}
    queue = [root]
    while queue:
        cur = queue.pop(0)
        for nb, wire in adj.get(cur, ()):
            if nb not in seen:
                seen.add(nb)
                parent[nb] = (cur, wire)
                children[cur].append(nb)
                queue.append(nb)
    return parent, children


def _component_voltage_class(wire_idxs, wires):
    """组件电压级 = 组件内电线的等级（BUG-132：不再折叠装置等级）。

    只由电线决定组件级。若组件内电线本身多级混接（LV+MV 电线在同一连通块）
    才算真正的电压冲突（警告、不传输）。装置与组件级不匹配由挂接阶段
    逐装置过滤（不挂接），不再因单个错级装置黑掉整个组件。
    """
    classes = set()
    for i in wire_idxs:
        classes.add(wires[i].voltage_class)
    classes.discard(None)
    if len(classes) > 1:
        return None, True
    return (classes.pop() if classes else "LV"), False


class _BatteryGroup:
    """电池组运行时（组内同型、4 邻接）。"""

    __slots__ = ("id", "type", "towers", "valid_towers", "faults", "analysis",
                 "charge_j", "in_grid", "message", "charge_rate",
                 "discharge_rate", "charge_power_w", "discharge_power_w",
                 "claimed")

    def __init__(self, gid, towers, analysis):
        self.id = gid
        self.type = towers[0].type_name
        self.towers = towers
        self.valid_towers = list(analysis.get("valid") or ())
        self.faults = dict(analysis.get("faults") or {})
        self.analysis = analysis
        # 只统计有效节的储能；故障节保留各自 charge_j 但不计入组容量。
        self.charge_j = sum(float(getattr(t, "charge_j", 0.0))
                            for t in self.valid_towers)
        self.in_grid = False
        self.message = None
        self.charge_rate = 0.0
        self.discharge_rate = 0.0
        # 本帧是否已被某个连通块领走结算（history#BUG-057）。组可能 4 邻接两个不相连
        # 组件，无标记会被两个组件各结算一次，导致 charge_j 同帧双重充/放电。
        # 组对象每帧由 _group_batteries 重建，故无需额外跨帧复位。
        self.claimed = False
        # 预置回写字段：_settle_batteries 会跳过 rate<=0 的组，
        # 不预置会在回写循环读到未赋值槽位而崩溃（history#BUG-003）。
        self.charge_power_w = 0.0
        self.discharge_power_w = 0.0


def _group_batteries(towers):
    """同型电池 4 邻接成组（BFS）。返回 list[_BatteryGroup]。"""
    bats = [t for t in towers if is_battery(t)]
    if not bats:
        return []
    pos = {}
    for t in bats:
        pos[(math.floor(t.position[0]), math.floor(t.position[2]))] = t
    seen = set()
    groups = []
    for t in bats:
        if t in seen:
            continue
        comp = []
        stack = [t]
        seen.add(t)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            cx, cz = math.floor(cur.position[0]), math.floor(cur.position[2])
            for dx, dz in DXDZ:
                nb = pos.get((cx + dx, cz + dz))
                if nb is not None and nb not in seen and nb.type_name == cur.type_name:
                    seen.add(nb)
                    stack.append(nb)
        analysis = analyze_battery_group(comp)
        groups.append(_BatteryGroup(len(groups), comp, analysis))
    return groups


def _reset_power_towers(towers, universe):
    """复位本帧电力塔（电站/电池）的每帧状态字段。"""
    for t in towers:
        if is_station(t):
            t.generation_w = 0.0
            t.in_grid = False
            t.grid_message = None
        elif is_battery(t):
            t.charge_power_w = 0.0
            t.discharge_power_w = 0.0
            t.in_grid = False
            t.grid_message = None
            t.group_id = None
            t.group_kind = None


def _reset_power_wires(wires):
    """复位本帧电线电流/损耗（BUG-056），避免非传输组件残留陈旧值。"""
    # 复位本帧电线状态（history#BUG-056）：非传输组件（电压冲突/无流动早退）的电线
    # 不应残留上一帧的电流与损耗，否则渲染的负载比与损耗会显示陈旧值。
    # 真正参与传输的组件会在 _balance_and_flow 里覆写这些字段。
    for w in wires:
        w.current = 0.0
        w.loss_w = 0.0


def _build_components(wires):
    """构建电线图并返回连通块列表（跳过跳闸中的电线）。"""
    cell_to_idx, adj = _build_wire_graph(wires)
    active_idx = [i for i, w in enumerate(wires) if not w.tripped]
    comps = _connected_components(active_idx, adj)
    return comps, adj


def _map_power_buildings(towers):
    """电力塔按所在格索引，供组件按 4 邻接挂接装置。"""
    tower_by_cell = {}
    for t in towers:
        if is_power_building(t):
            tower_by_cell[(math.floor(t.position[0]), math.floor(t.position[2]))] = t
    return tower_by_cell


def _tag_battery_groups(battery_groups):
    """把电池组的组号/组型回写到组内各塔（供 UI 显示）。"""
    for grp in battery_groups:
        kind = grp.analysis["kind"]
        for bt in grp.valid_towers:
            bt.group_id = grp.id
            bt.group_kind = kind
        for bt in grp.faults:
            bt.group_id = grp.id
            bt.group_kind = "fault"


def _plan_components(comps, wires, tower_by_cell, battery_groups, dt, universe):
    """规划阶段（7.6.4）：每组件做一次冲突判定/装置挂接/电站出力/电池组挂接。

    存 plans（等长 comps）+ 共享 claimed_devices。语义与旧 _solve_component +
    _alloc_demands 预扫逐位等价（tower_by_cell 迭代序、先到先得、电压级过滤、
    冲突组件不领设备）。station_generation_w 只在此调用一次（纯函数；燃料扣减
    仍在结算阶段 consume_station_fuel）。电池组 claim 推迟到结算（history#BUG-133）。
    """
    claimed_devices: set = set()
    plans = []
    for comp in comps:
        comp_cells, level, v, _stats, conflict = _init_component_ctx(comp, wires)
        if conflict:
            plans.append({"conflict": True, "cells": comp_cells, "level": level,
                          "voltage_v": v, "devices": [], "gen_list": [],
                          "gen_total": 0.0, "bat_groups": []})
            continue
        devices = _attach_devices(tower_by_cell, comp_cells, level, claimed_devices)
        gen_list = _collect_station_generation(devices, dt, universe)
        bat_groups = _attach_battery_groups(battery_groups, comp_cells, level, dt)
        plans.append({"conflict": False, "cells": comp_cells, "level": level,
                      "voltage_v": v, "devices": devices, "gen_list": gen_list,
                      "gen_total": sum(g for _t, g in gen_list),
                      "bat_groups": bat_groups})
    return plans, claimed_devices


def _alloc_demands(plans, demand_w):
    """把全局需求按各组件实际发电比例分摊（BUG-058 + BUG-111）。

    返回与 plans 等长的 comp_demands 列表。gen_total 来自规划阶段的唯一一次
    station_generation_w 调用，不再重复预扫（旧实现此处与 _solve_component 各
    算一次）；无发电时回落均摊。
    """
    # 需求分摊（history#BUG-058 + history#BUG-111）：单一全局 demand_w 若原样传给每个组件，
    # N 个组件会各自吃一整份需求，合计 N×demand_w，故必须拆分。但按 1/N 均摊
    # 会让无发电组件静默吞掉份额（不报缺口）、发电组件被 1/N 截断（余量变弃电），
    # 导致总交付 < min(总发电, demand)。改为按各组件实际发电比例分摊：
    #   per_comp_i = demand × (gen_i / total_gen)  （total_gen > 0 时）
    # 使总交付 = min(总发电, demand)；无发电组件份额为 0（其本地需求不被满足）；
    # total_gen == 0 时回落均摊（此时全部需求都转为 deficit，见 _balance_and_flow）。
    n_comp = len(plans)
    demand_total = float(demand_w or 0.0)
    comp_demands = [0.0] * n_comp
    if demand_total > 0 and n_comp:
        total_gen = sum(p["gen_total"] for p in plans)
        for i, p in enumerate(plans):
            if total_gen > 0:
                comp_demands[i] = demand_total * (p["gen_total"] / total_gen)
            else:
                comp_demands[i] = demand_total / n_comp
    return comp_demands


def _aggregate_component(state, comp_stats):
    """把单组件统计累加进全局 PowerState。"""
    state.components.append(comp_stats)
    state.total_generation_w += comp_stats["generation_w"]
    state.total_charge_w += comp_stats["charge_w"]
    state.total_discharge_w += comp_stats["discharge_w"]
    state.total_loss_w += comp_stats["loss_w"]
    state.total_waste_w += comp_stats["waste_w"]
    state.total_deficit_w += comp_stats["deficit_w"]
    state.tripped_count += comp_stats["tripped"]


def _settle_components(dt, comps, wires, adj, tower_by_cell, battery_groups,
                       plans, comp_demands, universe, state, claimed_devices):
    """结算阶段（7.6.4）：冲突标记、早退消息、电池组 claim、功率平衡与燃料扣减。

    与旧 _solve_component 逐位等价，但选择/出力全部来自规划计划（单次调用）：
      - 冲突组件：_mark_conflict_devices（不领设备）；
      - 无发电且无需求：早退消息（设备标记"无功率流动"，不 claim 电池组）；
      - 其余：按 comps 迭代序过滤未 claim 的电池组并 claim（history#BUG-133 迟到 claim，
        保证 history#BUG-057 组的单次结算），_dispatch_charge_or_discharge（含
        consume_station_fuel 扣减，plan 只读不扣）。
    """
    for ci, comp in enumerate(comps):
        plan = plans[ci]
        comp_stats = {
            "wires": [wires[i] for i in comp], "level": plan["level"],
            "voltage_v": plan["voltage_v"], "generation_w": 0.0,
            "charge_w": 0.0, "discharge_w": 0.0, "loss_w": 0.0,
            "waste_w": 0.0, "deficit_w": 0.0, "tripped": 0,
        }
        if plan["conflict"]:
            _mark_conflict_devices(tower_by_cell, plan["cells"], claimed_devices,
                                   comp_stats, state)
            _aggregate_component(state, comp_stats)
            continue
        gen_total = plan["gen_total"]
        demand = float(comp_demands[ci] or 0.0)
        if gen_total <= 0 and demand <= 0:
            for t in plan["devices"]:
                t.in_grid = False
                # 已有具体原因（如燃料耗尽的"缺燃料"）的装置不被通用消息覆盖（BUG-059）
                t.grid_message = t.grid_message or "无功率流动"
            _aggregate_component(state, comp_stats)
            continue
        bat_groups = [g for g in plan["bat_groups"] if not g.claimed]
        # history#BUG-133：只有真正会结算的组件才 claim 电池组（放在早退之后）。
        for grp in bat_groups:
            grp.claimed = True
        _dispatch_charge_or_discharge(dt, comp, wires, adj, plan["gen_list"],
                                      bat_groups, demand, gen_total,
                                      plan["voltage_v"], comp_stats, state)
        _aggregate_component(state, comp_stats)


def _recover_trips(wires, dt):
    """跳闸计时与自动恢复（暂态断路）。"""
    # 跳闸计时与恢复
    for w in wires:
        if w.tripped:
            w.trip_timer -= dt
            if w.trip_timer <= 0:
                w.tripped = False
                w.trip_timer = 0.0


def _mark_offgrid_towers(towers):
    """未接入电网标记（回写 UI）。"""
    # 未接入电网标记（回写 UI）
    for t in towers:
        if is_power_building(t) and not getattr(t, "in_grid", False):
            t.grid_message = t.grid_message or "未接入电网"


def solve_power(dt, wires, towers, demand_w=0.0, universe=None):
    """求解电网一帧。返回 PowerState，并回写各塔/各电线字段。"""
    state = PowerState()
    state.demand_w = float(demand_w or 0.0)

    # 复位本帧电力塔状态
    _reset_power_towers(towers, universe)

    if not wires:
        return state

    _reset_power_wires(wires)

    comps, adj = _build_components(wires)

    tower_by_cell = _map_power_buildings(towers)

    battery_groups = _group_batteries(towers)
    _tag_battery_groups(battery_groups)
    # 电池组拓扑告警（短路/断路/局部失效）汇总到 PowerState，供 UI 显示。
    for grp in battery_groups:
        w = grp.analysis.get("warning")
        if w and w not in state.warnings:
            state.warnings.append(w)

    # 7.6.4：plan → allocate → settle 三段。每座电站 station_generation_w 每帧
    # 只调用一次（旧 _alloc_demands 预扫 + _solve_component 各算一次为两次；
    # 纯函数无副作用故结果逐位一致）。电站/装置 claim 去重（history#BUG-012）在规划阶段
    # 完成（先到先得），结算阶段只做标记/扣减。
    plans, claimed_devices = _plan_components(
        comps, wires, tower_by_cell, battery_groups, dt, universe)

    # 故障节状态最后写回（覆盖掉“电压级不匹配/无功率流动”等组级通用消息；
    # 短路/断路是更具体、更优先的原因）。
    for grp in battery_groups:
        for bt, reason in grp.faults.items():
            bt.in_grid = False
            bt.grid_message = reason

    comp_demands = _alloc_demands(plans, demand_w)

    _settle_components(dt, comps, wires, adj, tower_by_cell, battery_groups,
                       plans, comp_demands, universe, state, claimed_devices)

    _recover_trips(wires, dt)
    _mark_offgrid_towers(towers)

    return state


def _init_component_ctx(comp, wires):
    """初始化组件上下文：电线列表、格集合、电压级、标称电压、统计字典。"""
    comp_wires = [wires[i] for i in comp]
    comp_cells = {wires[i].cell for i in comp}
    level, conflict = _component_voltage_class(comp, wires)
    v = voltage_nominal(level)
    comp_stats = {
        "wires": comp_wires, "level": level, "voltage_v": v,
        "generation_w": 0.0, "charge_w": 0.0, "discharge_w": 0.0,
        "loss_w": 0.0, "waste_w": 0.0, "deficit_w": 0.0, "tripped": 0,
    }
    return comp_cells, level, v, comp_stats, conflict


def _mark_conflict_devices(tower_by_cell, comp_cells, claimed_devices,
                           comp_stats, state):
    """电压冲突组件：标记邻接装置"电压冲突"并记警告（不占 claimed_devices）。"""
    # 真正的多级电线混接（LV+MV 电线在同一连通块）→ 整组件冲突、不传输。
    # N1：标记邻接装置为"电压冲突"，但**不**占用 claimed_devices——冲突组件
    # 本就不结算/不发电，无需占位。否则电站同时邻接本冲突组件与一座正常匹配
    # 组件时，冲突组件先处理即永久占位，正常组件在下方挂接阶段因 id(t) in
    # claimed_devices 永久跳过 → 电站整帧搁浅（与 history#R1-history#C1/history#BUG-133"claim 推迟
    # 到确认结算之后"对齐）。保留 claimed 跳过检查：若电站已被先处理的正常
    # 组件 claim+发电，这里不把它的 in_grid/grid_message 回写成"电压冲突"。
    for (tx, tz), t in tower_by_cell.items():
        if id(t) in claimed_devices:
            continue
        for dx, dz in DXDZ:
            if (tx + dx, tz + dz) in comp_cells:
                t.in_grid = False
                t.grid_message = "电压冲突"
                break
    comp_stats["conflict"] = True
    state.warnings.append("电压级混接：组件含多级电线，未传输")


def _attach_devices(tower_by_cell, comp_cells, level, claimed_devices):
    """挂接 4 邻接本组件的装置并按电压级过滤（BUG-012/BUG-132），返回 devices。"""
    # 挂接装置：电力塔 4 邻接本组件任意电线格。claimed_devices 去重
    # （history#BUG-012）：跨两个不相连组件的电站只被首个组件结算，避免双发电+双烧
    # 燃料。history#R1-history#C1：claim 推迟到电压级匹配确认之后——原实现挂接阶段即 claim，
    # 电压过滤（history#BUG-132）在其后且不释放：电站 4 邻接两个互不相连、电压级不同
    # 的组件且先处理的组件与其不匹配时，先处理组件 claim 它并判"电压级不匹
    # 配"，真正匹配的组件因 id(t) in claimed_devices 永久跳过 → 电站整帧不
    # 发电（搁浅）。与电池组 history#BUG-133"claim 推迟到确认结算之后"对齐。
    devices = []
    for (tx, tz), t in tower_by_cell.items():
        if id(t) in claimed_devices:
            continue
        for dx, dz in DXDZ:
            if (tx + dx, tz + dz) in comp_cells:
                devices.append(t)
                break

    # history#BUG-132：装置电压级与组件级（由电线决定）不匹配 → 仅该装置不挂接
    # （与下方电池组挂接处的逐组跳过同理），组件继续用匹配的装置运行，
    # 不再因单个错级装置黑掉整个组件（设计文档 history#L14-15）。
    matched_devices = []
    for t in devices:
        dclass = getattr(t, "power_class", None) or "LV"
        if dclass != level:
            t.in_grid = False
            t.grid_message = "电压级不匹配"
        else:
            claimed_devices.add(id(t))
            matched_devices.append(t)
    return matched_devices


def _collect_station_generation(devices, dt, universe):
    """收集组件内电站出力，返回 [(tower, gen_w)]；零出力电站标记无出力。"""
    # 电站出力
    gen_list = []  # [(tower, gen_w)]
    for t in devices:
        if is_station(t):
            g, msg = station_generation_w(t, dt, universe)
            if g > 0:
                gen_list.append((t, g))
            else:
                t.in_grid = False
                t.grid_message = msg or "无出力"
    return gen_list


def _attach_battery_groups(battery_groups, comp_cells, level, dt):
    """挂接组压匹配且邻接本组件的电池组，计算充/放电率，返回 bat_groups。

    v13.2：只有有效串联串参与挂接/充放电；故障节已由 solve_power 标好原因，
    被排除且不阻塞其他组/组件。
    """
    # 电池组挂接（组压与组件级匹配）
    bat_groups = []  # [_BatteryGroup]
    for grp in battery_groups:
        # 已被另一连通块领走结算的组不再处理（history#BUG-057）：
        # 组可能 4 邻接两个不相连组件，若都挂接会同帧结算两次。
        if grp.claimed:
            continue
        ana = grp.analysis
        if ana["kind"] == "invalid" or not grp.valid_towers:
            continue
        if _battery_group_class(ana["v"]) != level:
            for bt in grp.valid_towers:
                bt.in_grid = False
                bt.grid_message = "组压与电网电压级不匹配"
            continue
        # 组需与组件邻接（有效串中任一节 4 邻接本组件电线格）
        attached = False
        for bt in grp.valid_towers:
            bx, bz = math.floor(bt.position[0]), math.floor(bt.position[2])
            for dx, dz in DXDZ:
                if (bx + dx, bz + dz) in comp_cells:
                    attached = True
                    break
            if attached:
                break
        if not attached:
            continue
        # 组当前储能（仅有效节；故障节储能冻结）
        grp.charge_j = sum(float(getattr(bt, "charge_j", 0.0))
                           for bt in grp.valid_towers)
        vg, imax, cap = ana["v"], ana["i_max"], ana["energy_j"]
        max_power = vg * imax
        grp.charge_rate = max(0.0, min(max_power, (cap - grp.charge_j) / max(dt, 1e-6))) \
            if grp.charge_j < cap else 0.0
        # 放电率上限含往返效率因子（history#R5-M1）：要交付 P 需从储能扣 P/eff，故
        # 能量受限时最多只能交付 charge_j·eff（而非 charge_j）。否则每个放空
        # 末帧按 charge_j 全额入账交付、实际只耗出 charge_j 储能——按效率模型
        # 只应交付 charge_j×0.92，凭空多交付约 8%。
        grp.discharge_rate = max(
            0.0, min(max_power,
                     grp.charge_j * config.POWER_BATTERY_EFF / max(dt, 1e-6))) \
            if grp.charge_j > 0 else 0.0
        bat_groups.append(grp)
        # 注意：此处不再立即 grp.claimed = True（history#BUG-133）。claim 推迟到确认本
        # 组件会真正结算（通过下方 gen/demand 早退）之后，避免无站无需求的死支路
        # 先领走电池组又遗弃，导致活组件因 grp.claimed 永久跳过、电池永不充放。
    return bat_groups


def _dispatch_charge_or_discharge(dt, comp, wires, adj, gen_list, bat_groups,
                                  demand, gen_total, v, comp_stats, state):
    """电池角色决策：源≥需求→充电，否则放电补缺；驱动功率平衡与流计算。"""
    # 电池角色决策：源≥需求 → 充电；否则放电补缺
    if gen_total >= demand:
        for grp in bat_groups:
            grp.in_grid = True
            grp.message = "充电中"
        _balance_and_flow(dt, comp, wires, adj, gen_list, bat_groups,
                          demand, charge=True, v=v, comp_stats=comp_stats,
                          state=state)
    else:
        for grp in bat_groups:
            grp.in_grid = True
            grp.message = "放电中"
        _balance_and_flow(dt, comp, wires, adj, gen_list, bat_groups,
                          demand, charge=False, v=v, comp_stats=comp_stats,
                          state=state)


def _writeback_battery_towers(bat_groups):
    """回写电池塔显示字段（有效节写组状态；故障节写各自原因）。"""
    for grp in bat_groups:
        for tower, reason in grp.faults.items():
            tower.in_grid = False
            tower.grid_message = reason
            tower.charge_power_w = 0.0
            tower.discharge_power_w = 0.0
        for bt in grp.valid_towers:
            bt.in_grid = grp.in_grid
            bt.grid_message = grp.message
            bt.charge_power_w = grp.charge_power_w
            bt.discharge_power_w = grp.discharge_power_w


def _inject_device_power(cell_node, inj_src, inj_sink, t, power, is_src):
    """把装置功率注入其邻接电线节点（src/sink 分开）。返回是否注入成功。

    设计约定：每个装置在其所属组件内只接入单一节点（BUG-014）。
    装置可能 4 邻接多个本组件电线格，若逐格累加会把同一份功率计入 k 次，
    而 gross_src/gross_sink 只计一次，导致电流/损耗虚高、误跳闸。
    故只选一个确定性的主接入格（节点序号最小）注入。
    """
    tx, tz = math.floor(t.position[0]), math.floor(t.position[2])
    dst = inj_src if is_src else inj_sink
    hit = [i for dx, dz in DXDZ
           if (i := cell_node.get((tx + dx, tz + dz))) is not None]
    if hit:
        dst[min(hit)] += power
        return True
    return False


def _inject_group_share(cell_node, inj_src, inj_sink, members, rate, is_src):
    """把一份组功率注入组件，保证总量守恒（BUG-013 副作用修正）。

    组挂接只要求"组内任一塔邻接本组件"，串链电池的中段成员四面都是电池、
    不邻接任何电线格。若对不邻接成员直接跳过注入（返回 False），
    它的份额 rate/n 就既不注入也不报错，而 gross 仍按整组 rate 计 → 功率凭空
    消失（能量不守恒）。故：先注入各邻接成员的自身份额，再把不邻接成员的
    份额按比例摊给同组内"可注入"的成员，使实际注入总量恰等于 gross 计的 rate。
    """
    n = max(1, len(members))
    share = rate / n
    orphan = 0.0
    donors = []
    for t in members:
        if _inject_device_power(cell_node, inj_src, inj_sink, t, share, is_src):
            donors.append(t)
        else:
            orphan += share
    if orphan > 0 and donors:
        per = orphan / len(donors)
        for t in donors:
            # 摊给已注入的成员（它们在本组件内确有接入节点）
            _inject_device_power(cell_node, inj_src, inj_sink, t, per, is_src)


def _inject_sources_and_sinks(comp, wires, gen_list, bat_groups, demand, charge):
    """把源/汇功率注入各电线节点（就地传递），返回注入表与 gross 源/汇总量。"""
    cell_node = {wires[i].cell: i for i in comp}
    inj_src = {i: 0.0 for i in comp}
    inj_sink = {i: 0.0 for i in comp}
    gross_src = 0.0
    gross_sink = 0.0

    # 源：电站（电站恒邻接其组件，直接注入）
    for t, g in gen_list:
        _inject_device_power(cell_node, inj_src, inj_sink, t, g, True)
        gross_src += g
    # 汇/源：电池（charge=汇，discharge=源；只注入有效节）
    for grp in bat_groups:
        rate = grp.charge_rate if charge else grp.discharge_rate
        _inject_group_share(cell_node, inj_src, inj_sink,
                            grp.valid_towers, rate, not charge)
        if charge:
            gross_sink += rate
        else:
            gross_src += rate
    # demand：汇（平均摊到各节点）
    if demand > 0 and comp:
        per = demand / len(comp)
        for i in comp:
            inj_sink[i] += per
        gross_sink += demand

    return inj_src, inj_sink, gross_src, gross_sink


def _handle_no_flow(gen_list, bat_groups, gross_src, gross_sink, comp_stats):
    """无流动早退：标记源/汇为"无功率流动"，源 0 汇 >0 时记 deficit（BUG-111）。"""
    for t, _g in gen_list:
        t.in_grid = False
        t.grid_message = "无功率流动"
    for grp in bat_groups:
        grp.in_grid = False
        grp.message = "无功率流动"
    # 仍要回写电池塔显示字段（history#BUG-060），否则已接入但闲置的电池
    # 保持每帧复位值 in_grid=False，被 solve_power 标为“未接入电网”。
    _writeback_battery_towers(bat_groups)
    # history#BUG-111：源为 0 而汇（demand/充电电池）> 0 时，本组件的需求无法满足，
    # 必须记入 deficit_w，避免静默丢失（交付 < 需求却不报缺口）。
    # 典型触发：total_gen == 0 时按均摊分到需求的组件（无任何发电）。
    if gross_src <= 0 and gross_sink > 0:
        comp_stats["deficit_w"] += gross_sink


def _balance_and_flow(dt, comp, wires, adj, gen_list, bat_groups, demand,
                      charge, v, comp_stats, state):
    """功率平衡 + 生成树流 + 损耗 + 跳闸 + 电池结算。

    源/汇分开累计（inj_src / inj_sink），再用源使用系数 scale 与汇满足系数
    sink_scale 各自缩放：
      - scale      = min(1, 总汇/总源)   → 源侧(电站/放电电池) 节流系数
      - sink_scale = min(1, 总源/总汇)   → 汇侧(充电电池/demand) 满足系数
    这样电站与电池共挂同一节点时，节点净注入可抵消（就地传递不经电线），
    但 gross 值仍决定总缩放，树枝流动由净注入决定。
    """
    inj_src, inj_sink, gross_src, gross_sink = _inject_sources_and_sinks(
        comp, wires, gen_list, bat_groups, demand, charge)

    if gross_src <= 0 or gross_sink <= 0:
        _handle_no_flow(gen_list, bat_groups, gross_src, gross_sink, comp_stats)
        return
    scale = min(1.0, gross_sink / gross_src)      # 源使用系数
    sink_scale = min(1.0, gross_src / gross_sink)  # 汇满足系数
    if gross_src >= gross_sink:
        comp_stats["waste_w"] = gross_src - gross_sink
    else:
        comp_stats["deficit_w"] = gross_sink - gross_src

    inj = {i: inj_src[i] * scale - inj_sink[i] * sink_scale for i in comp}
    loss_total = _apply_edge_currents(comp, wires, adj, v, inj, comp_stats)

    delivered = gross_src * scale
    delivered = max(0.0, delivered - loss_total)
    # 发电统计只计电站出力，电池放电单独由 discharge_w 报告（history#BUG-061）
    station_gen = sum(g for _t, g in gen_list)
    comp_stats["generation_w"] = station_gen * scale
    comp_stats["loss_w"] = loss_total

    # 分配：先满足 demand（按汇侧满足系数），余量给电池
    # （history#R8-history#Q3：gross_src<gross_sink 时物理流已按 sink_scale 同比例压缩全部
    # 汇——demand 与充电电池；结算若"需求优先"会让电池吃剩余并报满供，
    # 与物理流口径不一致。按 demand×sink_scale 分配使两者一致。游戏内
    # demand_w 恒为 0 走不到，属潜伏路径，check_power.py 覆盖。）
    if demand > 0:
        given_demand = min(delivered, demand * sink_scale)
        comp_stats["demand_delivered"] = given_demand
        charge_pool = max(0.0, delivered - given_demand)
    else:
        charge_pool = delivered

    # 结算电池（按组容量比例分配 charge_pool 或放电补缺）
    _settle_batteries(dt, bat_groups, charge_pool, charge, scale,
                      sink_scale, comp_stats, state)

    # 发电结算（扣燃料 + 回写）
    for t, g in gen_list:
        actual = g * scale
        t.generation_w = actual
        consume_station_fuel(t, actual, dt)
        t.in_grid = True
        t.grid_message = "发电中"

    # 回写电池塔显示字段
    _writeback_battery_towers(bat_groups)


def _apply_edge_currents(comp, wires, adj, v, inj, comp_stats):
    """建生成树、累加子树注入、逐边算电流/损耗并跳闸，返回总损耗 loss_total。"""
    parent, children = _spanning_tree(comp, adj)
    subtree = {i: inj[i] for i in comp}
    for node in _postorder(comp, children):
        for child in children[node]:
            subtree[node] += subtree[child]

    loss_total = 0.0
    edge_flow = {}  # node -> 流入该节点的边流量（history#BUG-015）
    for node in comp:
        p, _wire = parent[node]
        if p is None:
            continue
        edge_flow[node] = abs(subtree[node])

    # 每格电线承载“流入本格”的电流（含经本格流向其所有子树的总流量）。
    # 旧实现写到父格电线，导致多子节点的分支线被最后一个子边覆写（history#BUG-015）。
    for node in comp:
        if node in edge_flow:
            flow = edge_flow[node]
        elif parent[node][0] is None:
            # 根：无流入边。真实净流 = |Σ 子边净流|（history#R5-M4）：守恒使子树净流
            # 在根交汇时符号相反（源支 +、汇支 −），绝对值之和会高估（极端
            # 2×），损耗 4× 并可误跳闸。old 实现用 Σ|subtree[child]|。
            # history#H11-A：|Σ subtree| 在「一源支 +X、一汇支 −X」异号交汇时归零 → 根线
            # 电流显示 0、根线损耗缺失、总损耗低估（且建序依赖）。取 |异号和| 与
            # 单侧子边最大幅值中较大者：异号交汇取单边幅值（物理连续电流 X），
            # 同号多支取和（X1+X2）。不用 Σ|subtree|（重蹈 history#R5-M4 的 2× 高估）。
            flow = max(abs(sum(subtree[c] for c in children[node])),
                       max((abs(subtree[c]) for c in children[node]), default=0.0))
        else:
            continue
        wire = wires[node]
        i_a = flow / max(v, 1e-6)
        wire.current = i_a
        wire.loss_w = i_a * i_a * wire.resistance
        loss_total += wire.loss_w
        if wire.is_overloaded(i_a):
            wire.tripped = True
            wire.trip_timer = config.POWER_TRIP_TIME
            comp_stats["tripped"] += 1
    return loss_total


def _postorder(comp, children):
    """后序遍历（子先于父），供 _balance_and_flow 自底向上累加 subtree。

    PW1：改为显式栈迭代——直线/链式电线组件的 BFS 生成树深度≈节点数，递归版在
    链长≥约 991 时触发 RecursionError 崩帧（默认递归上限 1000，全库未抬高）。
    迭代版遍历顺序与原递归 dfs 完全等价。
    """
    order = []
    seen = set()

    for root in comp:
        if root in seen:
            continue
        # 栈元素 (node, 已处理子节点数)。出栈时若还有未处理子节点则回推自身并
        # 压入下一个子节点；子节点全部处理完才 append，保证后序语义不变。
        seen.add(root)
        stack = [(root, 0)]
        while stack:
            n, i = stack.pop()
            kids = children[n]
            if i < len(kids):
                stack.append((n, i + 1))
                c = kids[i]
                if c not in seen:
                    seen.add(c)
                    stack.append((c, 0))
            else:
                order.append(n)
    return order


def _settle_batteries(dt, bat_groups, charge_pool, charge, scale, sink_scale,
                      comp_stats, state):
    """结算电池储能。

    charge=True：把 charge_pool（满足 demand 后的余量）按组充电上限比例分配给
    各组（汇侧；sink_scale 已体现在 charge_pool 中）。
    charge=False：各组放电（源侧；按 scale 节流）。
    """
    if charge:
        total_rate = sum(g.charge_rate for g in bat_groups)
        if total_rate <= 0:
            return
        # 组按容量比例分 charge_pool（≤各组 charge_rate）
        applied_w = 0.0
        for grp in bat_groups:
            if grp.charge_rate <= 0:
                continue
            share = charge_pool * (grp.charge_rate / total_rate)
            share = min(share, grp.charge_rate)
            applied_w += share
            eff = config.POWER_BATTERY_EFF
            gain = share * dt * eff
            _add_group_energy(grp, gain)
            grp.charge_power_w = share
            grp.discharge_power_w = 0.0
        comp_stats["charge_w"] = applied_w
    else:
        for grp in bat_groups:
            if grp.discharge_rate <= 0:
                continue
            share = grp.discharge_rate * scale
            # 从储能取（交付能量，往返效率在储能侧按 1/eff 反向扣除）
            draw = share * dt / max(config.POWER_BATTERY_EFF, 1e-6)
            _draw_group_energy(grp, draw)
            grp.discharge_power_w = share
            grp.charge_power_w = 0.0
        comp_stats["discharge_w"] = sum(g.discharge_rate * scale for g in bat_groups)


def _add_group_energy(grp, gain_j):
    """给组加储能（只分摊到有效节；故障节储能冻结）。"""
    ana = grp.analysis
    cap = ana["energy_j"]
    grp.charge_j = min(cap, grp.charge_j + gain_j)
    n = len(grp.valid_towers)
    # 均分到有效节（单体同型同容）
    for bt in grp.valid_towers:
        bt.charge_j = grp.charge_j / max(1, n)


def _draw_group_energy(grp, draw_j):
    """从组扣除储能（只从有效节扣；交付能量按往返效率反向扣除）。"""
    grp.charge_j = max(0.0, grp.charge_j - draw_j)
    n = len(grp.valid_towers)
    for bt in grp.valid_towers:
        bt.charge_j = grp.charge_j / max(1, n)
