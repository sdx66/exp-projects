"""
belts.py - 传送带物流系统模拟核心

纯逻辑、可单测、不依赖 raylib。仅 import config / items / gamedata / math。

方向约定:
  N=0(z-1) E=1(x+1) S=2(z+1) W=3(x-1)
  direction = 物品流动方向（出口侧）；输入侧 = 反方向（opposite）。
  DXDZ[d] = 方向 d 的单位位移。

带类型（data/belts.json）:
  belt     传送带: 一格一段，方向 4 向；货物从入口(反方向)流向出口(direction)。
  splitter 均分器: 一入二出；direction 表示输入侧（货物从该方向进入），
            两条输出为 direction 的左右各 90°（left/right），按 counter 轮转。
  bridge   立交桥: 两条互相垂直的带在同一格交叉互不影响；direction 是
            orientation 0-3，由 BRIDGE_LANES 表给出两条独立 lane 的方向。

规则:
  - 每段带容量 = capacity（m³/格）；带面 1 m²，所以 1 m³ 等价 1 m 带面长度。
  - 货物是 kg 连续包裹（{"name","mass","head"}），体积 = mass / density；
    相邻包裹按体积占带面的比例保持间距，包裹可按目标剩余容量拆分。
  - 带上只运材料（武器/工具不落带）。
  - 塔→带 / 带→塔 均按 config.BELT_PORT_RATE（m/s，每塔共享配额）限速。
  - 加工塔自动输出其 processed 产物；仓储塔仅输出 belt_export 白名单中的材料。
"""

import config
import gamedata
import math
from items import (
    material_density_kg_m3, material_unit_mass_kg, material_volume_m3,
)

_EPS = 1e-9


def _item_mass(it) -> float:
    """取货物质量（kg）；旧档/测试桩缺 mass 时按一个参考件质量补齐。"""
    mass = it.get("mass")
    if mass is None:
        mass = material_unit_mass_kg(it["name"])
        it["mass"] = mass
    return float(mass)

# ─── 方向 ──────────────────────────────────────────────────
N, E, S, W = 0, 1, 2, 3
DXDZ = ((0, -1), (1, 0), (0, 1), (-1, 0))


def opposite(d: int) -> int:
    return (d + 2) % 4


def left(d: int) -> int:
    return (d + 3) % 4


def right(d: int) -> int:
    return (d + 1) % 4


# 立交桥 orientation → (laneA 方向, laneB 方向)
# 0: A=N→S, B=W→E | 1: A=S→N, B=E→W | 2: A=N→S, B=E→W | 3: A=S→N, B=W→E
BRIDGE_LANES = (
    (S, E),
    (N, W),
    (S, W),
    (N, E),
)

# ─── 带类型定义 ─────────────────────────────────────────────
# 直接从 gamedata.BELTS_RAW 取（唯一事实来源在 data/belts.json）


class Belt:
    """一段传送带（一格）。kind ∈ belt/splitter/bridge。"""

    __slots__ = ("entity_id", "kind", "direction", "cell", "y", "speed",
                 "capacity", "items", "counter", "lanes")

    def __init__(self, kind, direction, cell, y,
                 speed=None, capacity=None, counter=0):
        self.entity_id = 0          # 稳定实体 ID（7.3.5；EntityStore 分配）
        self.kind = kind
        self.direction = int(direction) % 4
        self.cell = (int(cell[0]), int(cell[1]))
        self.y = float(y)
        d = gamedata.BELTS_RAW.get(kind, {})
        self.speed = float(speed if speed is not None else d.get("speed", 1.5))
        cap = capacity if capacity is not None else d.get("capacity", 1.0)
        self.capacity = float(cap if cap is not None else 1.0)
        # 货物：[{"name": str, "mass": kg, "head": float}]  belt/splitter
        self.items = []
        self.counter = int(counter or 0)   # splitter 轮转计数
        if kind == "bridge":
            da, db = BRIDGE_LANES[self.direction]
            self.lanes = [
                {"direction": da, "items": []},
                {"direction": db, "items": []},
            ]
        else:
            self.lanes = None

    # ── 流查询 ──────────────────────────────────────────────
    def _stream_for_input(self, from_dir):
        """接收来自 from_dir 的流 → (items_list, 该流容量)。"""
        if self.kind == "bridge":
            for l in self.lanes:
                if l["direction"] == from_dir:
                    return l["items"], self.capacity
            return None, 0.0
        return self.items, self.capacity

    def accepts_input_from(self, from_dir) -> bool:
        """该带能否接收从 from_dir 方向来的货物（即其入口侧）。"""
        if self.kind == "bridge":
            return any(l["direction"] == from_dir for l in self.lanes)
        return from_dir == self.direction

    @staticmethod
    def _stream_used(items) -> float:
        return sum(material_volume_m3(it["name"], _item_mass(it)) for it in items)

    def free_volume(self, from_dir=None) -> float:
        """该流向剩余可接受体积（m³）。"""
        if from_dir is None:
            items, cap = self.items, self.capacity
        else:
            items, cap = self._stream_for_input(from_dir)
        if items is None:
            return 0.0
        return max(0.0, cap - self._stream_used(items))

    # ── 插入 ────────────────────────────────────────────────
    def can_insert(self, name, mass=None, from_dir=None) -> bool:
        """能否从 from_dir 侧放入 mass kg 的 name（容量足够 + 尾部间距允许）。

        兼容旧签名 can_insert(name, from_dir)：mass 缺省按一个参考件质量。
        """
        if from_dir is None:
            from_dir = mass
            mass = material_unit_mass_kg(name)
        if mass is None or mass <= _EPS:
            return False
        items, cap = self._stream_for_input(from_dir)
        if items is None:
            return False
        v = material_volume_m3(name, mass)
        if self._stream_used(items) + v > cap + _EPS:
            return False
        if items:
            tail = min(items, key=lambda it: it["head"])
            # 新件头部=0，需尾件完全进入（尾件头部 ≥ 其体积/容量）才不重叠
            tail_v = material_volume_m3(tail["name"], _item_mass(tail))
            if tail["head"] + _EPS < tail_v / cap:
                return False
        return True

    def insert(self, name, mass=None, from_dir=None) -> bool:
        """从 from_dir 侧放入 mass kg 的 name（头部=0）。

        兼容旧签名 insert(name, from_dir)：mass 缺省按一个参考件质量。
        """
        if from_dir is None:
            from_dir = mass
            mass = material_unit_mass_kg(name)
        items, _cap = self._stream_for_input(from_dir)
        if items is None or mass is None or mass <= _EPS:
            return False
        items.append({"name": name, "mass": float(mass), "head": 0.0})
        return True

    # ── 推进 ────────────────────────────────────────────────
    def advance(self, dt):
        """所有货物按带速推进（间距 clamp；前件封顶在 1.0）。"""
        step = self.speed * dt
        if self.kind == "bridge":
            for l in self.lanes:
                _advance_items(l["items"], step, self.capacity)
        else:
            _advance_items(self.items, step, self.capacity)

    # ── 出口就绪 ────────────────────────────────────────────
    def ready_exits(self):
        """返回 [(name, mass, out_dir, key)] 出口就绪（head ≥ 1.0）的货物。

        out_dir: belt/bridge 为固定出口方向；splitter 为 None（由调用方按
        counter 轮转解析）。key 供 take_at/remove_at 定位。
        """
        out = []
        if self.kind == "bridge":
            for li, l in enumerate(self.lanes):
                for idx, it in enumerate(l["items"]):
                    if it["head"] >= 1.0:
                        out.append((it["name"], _item_mass(it), l["direction"],
                                    ("lane", li, idx)))
        elif self.kind == "splitter":
            for idx, it in enumerate(self.items):
                if it["head"] >= 1.0:
                    out.append((it["name"], _item_mass(it), None, ("items", idx)))
        else:
            for idx, it in enumerate(self.items):
                if it["head"] >= 1.0:
                    out.append((it["name"], _item_mass(it), self.direction,
                                ("items", idx)))
        return out

    def _items_for_key(self, key):
        if key[0] == "lane":
            _, li, _idx = key
            return self.lanes[li]["items"]
        return self.items

    def take_at(self, key, mass=None):
        """按 key 取走最多 mass kg（None=整件），返回实际取走质量。"""
        items = self._items_for_key(key)
        idx = key[2] if key[0] == "lane" else key[1]
        if not (0 <= idx < len(items)):
            return 0.0
        it = items[idx]
        have = _item_mass(it)
        moved = have if mass is None else min(have, max(0.0, float(mass)))
        if moved <= _EPS:
            return 0.0
        left = have - moved
        if left <= _EPS:
            items.pop(idx)
        else:
            it["mass"] = left
        return moved

    def remove_at(self, key):
        """按 key 移除整件货物（兼容旧调用）。"""
        self.take_at(key, None)

    # ── 拆分出口方向 ────────────────────────────────────────
    def pick_splitter_out(self):
        """splitter 当前首选出口方向（left 或 right，按 counter 奇偶）。"""
        return left(self.direction) if self.counter % 2 == 0 else right(self.direction)


def _advance_items(items, step, capacity):
    """单流货物推进（间距 clamp）。items 为 [{"name","mass","head"}]。"""
    if not items:
        return
    items.sort(key=lambda it: it["head"], reverse=True)
    items[0]["head"] = min(1.0, items[0]["head"] + step)
    for i in range(1, len(items)):
        front = items[i - 1]
        # 后件头部 ≤ 前件尾部（前件头部 - 前件体积/容量）
        limit = front["head"] - material_volume_m3(front["name"], _item_mass(front)) / capacity
        cur = items[i]["head"] + step
        items[i]["head"] = min(limit, cur)


# ─── 塔↔带通用 ──────────────────────────────────────────────

def tower_is_belt_input(tower) -> bool:
    """塔能否接受传送带输入（有存储/加工容量，或为燃电站燃料桶）。"""
    return (getattr(tower, "storage_capacity", 0) > 0
            or getattr(tower, "processing_capacity", 0) > 0
            or getattr(tower, "power_kind", None) == "station")


def tower_deposit_from_belt(tower, name, mass=None):
    """带→塔：存入最多 mass kg 的 name，返回实际存入 kg。

    燃电站进 power_fuel 桶（无容量上限）；加工塔优先 processing 池，
    其余进 storage 池。目标容量不足时按剩余体积截断（拆分包裹）。
    mass 缺省按一个参考件质量（兼容旧调用）。
    """
    if mass is None:
        mass = material_unit_mass_kg(name)
    mass = float(mass)
    if mass <= _EPS:
        return 0.0
    if getattr(tower, "power_kind", None) == "station":
        fuels = getattr(tower, "fuel_types", None) or []
        if name not in fuels:
            return 0.0
        fuel = getattr(tower, "power_fuel", None)
        if fuel is None:
            return 0.0
        fuel[name] = fuel.get(name, 0.0) + mass
        return mass
    dens = material_density_kg_m3(name)
    pc = getattr(tower, "processing_capacity", 0)
    if pc:
        free = tower.processing_free()
        moved = min(mass, free * dens)
        if moved > _EPS:
            got = tower.processing_deposit(name, moved)
            if got > 0:
                return got
    sc = getattr(tower, "storage_capacity", 0)
    if sc:
        free = tower.storage_free()
        moved = min(mass, free * dens)
        if moved > _EPS:
            got = tower.deposit(name, moved)
            if got > 0:
                return got
    return 0.0


def tower_export_candidates(tower):
    """塔→带候选材料名（有序可遍历，供 _tower_to_belt 依次尝试）；空 = 无货可出。

    加工塔：自动输出 processed 产物（raw 原料保留用于加工）。
    仓储塔：仅输出 belt_export 白名单中的材料（默认空 = 不导出）。
    研究塔：默认不导出（belt_export 空）。

    返回按名称排序的稳定列表（H7-1），并按塔内 _belt_export_rot 游标轮转
    起点，避免固定优先级材料饿死其它材料（见 _tower_to_belt）。
    """
    pc = getattr(tower, "processing_capacity", 0)
    if pc:
        mats = getattr(tower, "processing", {}).get("materials", {})
        cands = [name for name in sorted(mats)
                 if name in gamedata.PROCESSED and mats[name] > _EPS]
    else:
        sc = getattr(tower, "storage_capacity", 0)
        if not sc:
            return []
        export = getattr(tower, "belt_export", None) or set()
        mats = getattr(tower, "storage", {}).get("materials", {})
        cands = [name for name in sorted(export)
                 if mats.get(name, 0.0) > _EPS]
    # history#H7-1 轮转：按旋转游标错开起点，避免固定优先级材料饿死其它材料。
    rot = getattr(tower, "belt_export_rot", 0) % len(cands) if cands else 0
    if rot:
        cands = cands[rot:] + cands[:rot]
    return cands


def tower_export_pick(tower):
    """塔→带：选一个可输出的材料名（None = 无货可出）。"""
    cands = tower_export_candidates(tower)
    return cands[0] if cands else None


def tower_withdraw_for_belt(tower, name, mass):
    """塔→带：从塔取走最多 mass kg 的 name（加工池优先，其次存储池）。

    返回实际取走 kg（容量/存量不足时可能少于 mass）。
    """
    mass = float(mass)
    if mass <= _EPS:
        return 0.0
    pc = getattr(tower, "processing_capacity", 0)
    if pc:
        got = tower.processing_withdraw(name, mass)
        if got > 0:
            return got
    sc = getattr(tower, "storage_capacity", 0)
    if sc:
        got = tower.withdraw(name, mass)
        if got > 0:
            return got
    return 0.0


# ─── 每帧更新 ──────────────────────────────────────────────

def update_belts(dt, belts, towers):
    """推进所有带 + 段间转运 + 塔↔带。返回 None。

    belts: list[Belt]；towers: list[Tower]。塔的格位取 floor(position)。
    """
    if not belts:
        return
    # 占用者表：格 → ("belt"|"tower", obj)。带与塔互斥占格（放带时已校验）。
    occupant = {}
    for b in belts:
        occupant[b.cell] = ("belt", b)
    for t in towers:
        if getattr(t, "is_mining", False):
            for (cx, cz) in t.footprint_cells():
                occupant[(cx, cz)] = ("tower", t)
        else:
            occupant[(math.floor(t.position[0]), math.floor(t.position[2]))] = ("tower", t)

    # 端口配额按长度累积（m）：BELT_PORT_RATE 是 m/s，不是件/秒。
    # 上限压到 1m，避免掉帧/暂停后一帧爆量。
    rate = float(config.BELT_PORT_RATE)
    for t in towers:
        t.belt_in_budget_m = min(1.0, float(getattr(t, "belt_in_budget_m", 0.0) or 0.0) + rate * dt)
        t.belt_out_budget_m = min(1.0, float(getattr(t, "belt_out_budget_m", 0.0) or 0.0) + rate * dt)

    # 1. 推进
    for b in belts:
        b.advance(dt)

    # 2. 段间转运 + 带→塔（背压：前方无接收方/满/配额不足则留在出口等待）
    for b in belts:
        _transfer_belt_exits(b, occupant)

    # 3. 塔→带（限速 BELT_PORT_RATE，每塔共享配额）
    _tower_to_belt(dt, towers, occupant)


def _transfer_belt_exits(b, occupant):
    """把 b 上就绪的出口货物转移到相邻带/塔（可按目标容量拆分）。"""
    for name, mass, out_dir, key in b.ready_exits():
        if b.kind == "splitter":
            actual = _splitter_actual_out(b, name, mass, occupant)
            if actual is None:
                continue  # 两路都堵，留在出口等待
        else:
            actual = out_dir
            if not _can_transfer_to(name, mass, actual, b.cell, occupant):
                continue
        moved = _do_transfer(name, mass, actual, b.cell, occupant)
        if moved > _EPS:
            b.take_at(key, moved)
            if b.kind == "splitter":
                b.counter += 1


def _splitter_actual_out(b, name, mass, occupant):
    """均分器首选出口，被堵则走另一侧；全堵返回 None。"""
    pref = b.pick_splitter_out()
    if _can_transfer_to(name, mass, pref, b.cell, occupant):
        return pref
    alt = right(b.direction) if pref == left(b.direction) else left(b.direction)
    if _can_transfer_to(name, mass, alt, b.cell, occupant):
        return alt
    return None


def _can_transfer_to(name, mass, out_dir, src_cell, occupant) -> bool:
    """能否把 mass kg 的 name 从 src_cell 沿 out_dir 转移（允许拆分）。"""
    if mass <= _EPS:
        return False
    dx, dz = DXDZ[out_dir]
    occ = occupant.get((src_cell[0] + dx, src_cell[1] + dz))
    if occ is None:
        return False
    kind, obj = occ
    if kind == "belt":
        if not obj.accepts_input_from(out_dir):
            return False
        free = obj.free_volume(out_dir)
        if free <= _EPS:
            return False
        moved = min(float(mass), free * material_density_kg_m3(name))
        return moved > _EPS and obj.can_insert(name, moved, out_dir)
    if not tower_is_belt_input(obj):
        return False
    if not _belt_can_deposit_tower(obj, name):
        return False
    # 塔端口配额（m）必须还有余量
    return float(getattr(obj, "belt_in_budget_m", 0.0) or 0.0) > _EPS


def _tower_max_accept_mass(tower, name) -> float:
    """塔当前还能接收的该材料质量（kg）；电站无上限返回 inf。"""
    if getattr(tower, "power_kind", None) == "station":
        fuels = getattr(tower, "fuel_types", None) or []
        return float("inf") if name in fuels else 0.0
    dens = material_density_kg_m3(name)
    free = 0.0
    pc = getattr(tower, "processing_capacity", 0)
    if pc:
        free = max(free, tower.processing_free())
    sc = getattr(tower, "storage_capacity", 0)
    if sc:
        free = max(free, tower.storage_free())
    return free * dens


def _belt_can_deposit_tower(tower, name) -> bool:
    """塔是否有空间接收该材料（带→塔容量检查，不实际存入）。"""
    return _tower_max_accept_mass(tower, name) > _EPS


def _do_transfer(name, mass, out_dir, src_cell, occupant):
    """实际转移最多 mass kg 到相邻格，返回实际转移 kg（0=未转移）。"""
    dx, dz = DXDZ[out_dir]
    occ = occupant.get((src_cell[0] + dx, src_cell[1] + dz))
    if occ is None:
        return 0.0
    kind, obj = occ
    dens = material_density_kg_m3(name)
    if kind == "belt":
        if not obj.accepts_input_from(out_dir):
            return 0.0
        free = obj.free_volume(out_dir)
        if free <= _EPS:
            return 0.0
        moved = min(float(mass), free * dens)
        if moved <= _EPS:
            return 0.0
        if not obj.can_insert(name, moved, out_dir):
            return 0.0
        obj.insert(name, moved, out_dir)
        return moved
    # 塔：同时受塔容量和端口长度配额限制
    budget = float(getattr(obj, "belt_in_budget_m", 0.0) or 0.0)
    if budget <= _EPS:
        return 0.0
    max_mass = min(_tower_max_accept_mass(obj, name), budget * dens)
    moved = min(float(mass), max_mass)
    if moved <= _EPS:
        return 0.0
    got = tower_deposit_from_belt(obj, name, moved)
    if got <= _EPS:
        return 0.0
    length = material_volume_m3(name, got)
    obj.belt_in_budget_m = max(0.0, budget - length)
    return got


def _tower_to_belt(dt, towers, occupant):
    """塔→带：各塔按 BELT_PORT_RATE（m/s）把可输出材料送到相邻接收带。"""
    for t in towers:
        if not tower_is_belt_input(t):
            continue
        budget = float(getattr(t, "belt_out_budget_m", 0.0) or 0.0)
        if budget <= _EPS:
            continue
        cands = tower_export_candidates(t)
        if not cands:
            continue
        # 轮转游标前移：下帧从下一候选开始尝试，公平导出（history#H7-1）
        t.belt_export_rot = (t.belt_export_rot + 1) % len(cands)
        # 开采塔按足迹周边找带（锚点单格不覆盖全部外沿），其余塔单格
        if getattr(t, "is_mining", False):
            cells = [(math.floor(px), math.floor(pz)) for (px, pz) in t.footprint_cells()]
        else:
            cells = [(math.floor(t.position[0]), math.floor(t.position[2]))]
        # 一帧最多做 8 次投递，避免极小包裹在单帧内长循环
        for _ in range(8):
            if budget <= _EPS:
                break
            placed = False
            for name in cands:
                dens = material_density_kg_m3(name)
                for (tx, tz) in cells:
                    for d in (N, E, S, W):
                        dx, dz = DXDZ[d]
                        occ = occupant.get((tx + dx, tz + dz))
                        if occ is None or occ[0] != "belt":
                            continue
                        belt = occ[1]
                        if not belt.accepts_input_from(d):
                            continue
                        free = belt.free_volume(d)
                        if free <= _EPS:
                            continue
                        stock = _tower_material_stock(t, name)
                        if stock <= _EPS:
                            continue
                        stock_vol = stock / dens
                        min_vol = min(float(config.BELT_MIN_PARCEL_M3), stock_vol)
                        # 库存够一个最小包裹时，等端口配额攒够再发，避免碎包刷屏
                        if budget + _EPS < min_vol:
                            continue
                        want_vol = min(free, budget)
                        if stock_vol > want_vol and want_vol < min_vol:
                            want_vol = min(min_vol, free, budget)
                        want = min(want_vol * dens, stock)
                        if want <= _EPS:
                            continue
                        if not belt.can_insert(name, want, d):
                            continue
                        got = tower_withdraw_for_belt(t, name, want)
                        if got <= _EPS:
                            continue
                        belt.insert(name, got, d)
                        budget = max(0.0, budget - material_volume_m3(name, got))
                        placed = True
                        break
                    if placed:
                        break
                if placed:
                    break
            if not placed:
                break
        t.belt_out_budget_m = budget


def _tower_material_stock(tower, name) -> float:
    """塔内某材料存量（kg）；加工塔优先加工池，其余仓储池。"""
    pc = getattr(tower, "processing_capacity", 0)
    if pc:
        return float(getattr(tower, "processing", {}).get("materials", {}).get(name, 0.0))
    sc = getattr(tower, "storage_capacity", 0)
    if sc:
        return float(getattr(tower, "storage", {}).get("materials", {}).get(name, 0.0))
    return 0.0
