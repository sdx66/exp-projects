"""
world.py - 种子驱动的无限宇宙生成
区块制地形：按需生成、缓存、确定性。
大本营概念：敌人从刷怪点沿路径走向大本营。
"""

import random
import math
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field

import config
import gamedata
from sim.world.biomes import BIOMES, BiomeDef, biome_mask_chain
from sim.world.chunk import Chunk, base_center_height, natural_height
from sim.world.noise import fbm_levels_2d
from blocks import BLOCK_ID, BLOCK_NAME, get_block, is_solid, is_transparent
from sim.world.props import Prop
from log import get_logger
# 7.3.2 拆出独立模块（universe/worldgen 共用，环消除）
from sim.world.paths import PathData, Spawner, _make_path_data  # noqa: F401  (Spawner 于 __init__ 使用)

log = get_logger("world")


# ─── 天气状态 ──────────────────────────────────────────────

@dataclass
class WeatherState:
    """当前天气状态

    intensity/wind_* 是逐帧向 *_target 缓动的"当前值"（R5 渐变：掷骰只改
    目标，不直接写当前值）。flags_target 是待切换的降水旗帜——雨↔雪/停雨
    切换时先淡出 intensity 到 0 再翻旗帜（渲染/减速都按 intensity 插值，
    全程无跳变）；同种天气只调强度时无需翻旗。这些缓动字段是瞬态的，
    不入存档（读档后 target=当前值，从存档状态继续缓动）。
    """
    is_raining: bool = False
    is_snowing: bool = False
    intensity: float = 0.0
    wind_direction: float = 0.0
    wind_strength: float = 0.0
    intensity_target: float = 0.0
    flags_target: tuple | None = None   # (is_raining, is_snowing) 待切换
    flags_target_intensity: float = 0.0
    wind_dir_target: float = 0.0
    wind_str_target: float = 0.0


# ─── 宇宙 ──────────────────────────────────────────────────

class _SurfaceOverrideDict(dict):
    """surface_override 的失效感知字典。

    生产写入走 Universe 的挖掘/放置方法（已显式清缓存），但测试、读档
    恢复和工具会直接 `u.surface_override[(x, z)] = y`。本子类在所有变更
    入口自动清空 surface_height_at 的最终结果缓存，保证直接写入也立刻
    可见（等价于未缓存实现）。
    """

    __slots__ = ("_owner",)

    def __init__(self, owner, initial=None):
        super().__init__(initial or ())
        self._owner = owner

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self._owner._invalidate_surface_at_cache()

    def __delitem__(self, key):
        super().__delitem__(key)
        self._owner._invalidate_surface_at_cache()

    def update(self, *args, **kwargs):
        super().update(*args, **kwargs)
        self._owner._invalidate_surface_at_cache()

    def setdefault(self, key, default=None):
        result = super().setdefault(key, default)
        self._owner._invalidate_surface_at_cache()
        return result

    def pop(self, key, *args):
        result = super().pop(key, *args)
        self._owner._invalidate_surface_at_cache()
        return result

    def popitem(self):
        result = super().popitem()
        self._owner._invalidate_surface_at_cache()
        return result

    def clear(self):
        super().clear()
        self._owner._invalidate_surface_at_cache()

    def __ior__(self, other):
        super().__ior__(other)
        self._owner._invalidate_surface_at_cache()
        return self


def stand_y_scan(solid_at, x: int, z: int, hit_y: float, y_cap: int) -> int:
    """命中点 → 可站立层 Y（方块扫描，Universe.stand_y_for_hit 与无头测试共用）。

    solid_at(x, y, z) -> bool（True=实心）。命中层起向上爬到第一个空气
    下方：普通地表=列顶+1；洞底命中=洞底+1；侧脸命中（上方仍实心）
    爬到柱顶。命中点恰落在方块顶面平面的浮点巧合时 floor 会给出上面的
    空气层，若本层非实心而下一层实心则吸附回命中方块。
    """
    y = int(math.floor(hit_y))
    if y < 0:
        y = 0
    if not solid_at(x, y, z) and y > 0 and solid_at(x, y - 1, z):
        y -= 1
    while y < y_cap and solid_at(x, y + 1, z):
        y += 1
    return y + 1


class Universe:
    """
    种子驱动的无限宇宙。
    区块按需生成，确定性输出。
    大本营在原点 (0, 0)，敌人沿路径从刷怪点走向大本营。
    """

    def __init__(self, seed):
        # 种子处理
        if isinstance(seed, str):
            import zlib
            seed = zlib.crc32(seed.encode("utf-8")) & 0xFFFFFFFF
        self.seed = int(seed)
        self.height = config.WORLD_HEIGHT
        self.rng = random.Random(seed)

        # 宇宙参数（由种子决定）
        # 基准温度：原 [-5,15) 加成使 base_temperature<25，而 temp≤base_temperature
        # 恒成立，desert 阈值 temp>25 永不可达（history#BUG-006）。上限抬到 35 使
        # 低地（altitude→0, temp→base）可跨过 25，沙漠群系得以生成。
        self.base_temperature = 10.0 + self.rng.uniform(-5.0, 35.0)
        self.moisture_base = self.rng.uniform(0.3, 0.7)

        # 大本营位置（世界原点）
        self.base_x = 0
        self.base_z = 0

        # 区块缓存: (cx, cz) -> Chunk
        self.chunks: dict = {}
        self.max_chunks = config.MAX_LOADED_CHUNKS
        self._loaded_chunk_count = 0
        self._chunk_order: OrderedDict = OrderedDict()  # LRU（move_to_end O(1)）
        # 区块装载/淘汰版本：渲染层静态相机 LRU touch 门控用（区块集合变了
        # 才需要重新 touch，纯渲染计数、不进存档）。
        self.chunk_load_revision = 0

        # 全局道具列表（从已加载区块聚合）
        self.props: set = set()
        self.props_by_cell: dict = {}  # (x, z) -> Prop
        self._harvested_cells: set = set()  # 持久化采集状态，区块重生成后不复活
        self.loot_pickups: list = []
        self._height_cache: dict = {}
        self._height_cache_max = 200000
        # 最终地表高度缓存：surface_height_at 的结果（覆盖层优先 + 纯高度），
        # 敌人每帧数千次查询（足迹/锚定/去穿透/寻路）同格大量重复。只缓存
        # 最终 int，地形编辑（surface_override 写入）时整体失效。
        self._surface_at_cache: dict = {}
        self._surface_at_cache_max = 200000
        # 方块查询 per-step 缓存：一次模拟步内 get_block_safe 的重复查询
        # （索敌视线/去穿透/跨格）共享；挖掘/放置/区块装载时整表清空。
        # None = 未启用（渲染/UI 查询不缓存，行为不变）。
        self._step_block_cache: dict | None = None
        # 内陆水（河/湖）按格缓存：worldgen._inland_water_pure 的逐格判定
        # 会被敌人逐帧查询（涉水/漂移热路径），首次计算后缓存命中近免费。
        self._inland_cache: dict = {}      # (x, z) -> bool
        self._inland_cache_max = 50000
        # 浅水判定缓存：_is_shallow_water_pure 是纯地形函数（高度 + 内陆水，
        # 与挖掘/建造无关），敌人每帧每只查询 1-2 次。只缓存最终 bool。
        self._shallow_cache: dict = {}     # (x, z) -> bool
        self._shallow_cache_max = 200000

        # 天气
        self.weather = WeatherState()
        self.weather_timer = 0.0

        # 昼夜时钟（秒）：Game.update 每帧写入 game_time（存档已含 game_time，
        # 读档后由下一帧赋值自动恢复相位，无需新增持久化字段）。纯表现用。
        self.day_time = 0.0

        # 世界版本号：塔/方块增减时 +1，敌人据此检测"路线可能已改变"
        self.world_version = 0
        # 道具内容版本（渲染侧）：remove_prop / 道具随地形下沉都会改变
        # 区块道具网格内容，递增后 render/props 的静态绘制列表缓存失效。
        # 纯渲染计数，不进存档、不参与 sim 语义。
        self.props_render_revision = 0

        # 地形编辑覆盖层（柱面模型：挖掘=削低目标柱地表，不做 3D 隧道）
        self.block_edits: dict = {}       # (x, y, z) -> block_id（挖穿=air）
        # (x, z) -> 挖掘后的地表 y；子类在直接写入时自动失效高度缓存
        self.surface_override = _SurfaceOverrideDict(self)
        self._edits_by_chunk: dict = {}   # (cx, cz) -> set[(x, y, z)]，区块重生成后重放
        self.dirty_chunks: set = set()    # 待渲染重建的区块（game 每帧转给 renderer）
        self._biome_cache: dict = {}      # (x, z) -> (biome, surface_block) 纯噪声缓存
        self._biome_cache_max = 200000

        # 玩家挖掘进度（history#R5：可中断 + 恢复）。dig_progress 按 (x,y,z) 记
        # {"acc": 已挖秒数, "frac": 已入账产量比例}——中断后保留，回来自动
        # 续挖（换更好工具 acc 不变、总耗时变短，进度反而提前）。方块被
        # 任何途径挖掉/重放时在 dig_block_id/place_block 清键。
        # dig_credit 按材料记"不足一个参考件的部分产量"池（kg）：挖掘按进度
        # 比例入账，攒满一个参考件质量即刻发放——中断只挖到一半也能逐步收到材料。
        self.dig_progress: dict = {}      # (x, y, z) -> {"acc": float, "frac": float}
        self.dig_credit: dict = {}        # material -> float（kg）

        # 刷怪点 / 路径（确定性，seed 决定；spawner_id = 粗格编码）
        self.spawners: dict = {}          # {spawner_id: Spawner}
        self.enemy_paths: dict = {}        # {spawner_id: PathData}（延迟生成，仅激活的有）
        self._path_cells: set = set()      # 预计算的路径格集合 O(1) 查询
        self._materialized_coarse: set = set()  # 已材料化的粗格，防重复
        self._tower_cells: set = set()     # 已放置塔的格子，延迟路径绕行用
        self._wall_cells: set = set()     # 防御塔(城墙)格，寻路近乎不可通行
        # 塔体水平矩形 (中心x, 中心z, 半宽, 半深)：按塔占据的每个格登记
        # （开采塔足迹 9 格共用同一矩形）。击退/占位判定用真实塔体而非
        # 整格，避免把 0.5m 宽的塔当成 1m 宽的障碍过度拦截。
        self._tower_body_by_cell: dict = {}
        # 列顶被挖低后的回调（x, z, new_top）：Game 装配层注册，用于把
        # 该格的传送带/电线/非开采塔随地形下移（避免结构悬空）。纯运行时
        # 监听器，不进存档。
        self._surface_lowered_hooks: list = []

        # 材料化基地周边刷怪点（纯噪声，不触发区块生成）
        awake_ids = self._materialize_base_spawners()
        # 关键顺序：先为清醒刷怪点生成路径，再散布道具/宝箱，
        # 否则 _path_cells 为空，_is_on_path 检查失效，道具会刷在敌人路线上。
        for sid in awake_ids:
            self._ensure_path(sid)
        self._awake_ids = awake_ids

        # 重开复位用：记录"世界内容（宝箱）尚未散布"时的 RNG 状态。
        # reset_world_state() 从这里重放 刷怪点→路径→宝箱 三步，保证同 seed
        # 重开与全新 Universe 的宝箱/刷怪点/后续 RNG 序列逐位一致
        # （history#R31-restart-world）。
        self._world_init_rng_state = self.rng.getstate()

        # 生成世界宝箱
        self._scatter_loot()

        # 初始化天气
        self._update_weather()

    # ─── 区块管理 ──────────────────────────────────────────

    def get_chunk(self, cx: int, cz: int) -> Chunk:
        """获取区块，不存在则生成。LRU 淘汰超出上限的旧区块。"""
        key = (cx, cz)
        if key in self.chunks:
            # O(1) 标记为最近访问
            self._chunk_order.move_to_end(key)
            return self.chunks[key]

        # 新块生成前，检查是否需要淘汰
        self._evict_if_needed()

        chunk = Chunk(
            cx=cx, cz=cz,
            seed=self.seed, height=self.height,
            base_temperature=self.base_temperature,
            moisture_base=self.moisture_base,
            base_x=self.base_x, base_z=self.base_z,
        )
        self.chunks[key] = chunk
        self._chunk_order[key] = True
        self._loaded_chunk_count += 1
        self.chunk_load_revision += 1
        # 新块可用：本步内 get_block_safe 的 miss(0) 可能已被缓存，清空
        self.invalidate_step_block_cache()
        # 重放该区块的地形编辑（挖掘痕迹在区块 LRU 淘汰重生成后不丢失）
        self._replay_chunk_edits(chunk)
        # 材料化该区块覆盖的粗格刷怪点（先于道具散布：刷怪点路径计入
        # _path_cells，道具才不会刷在敌人路线上）
        self._materialize_chunk_spawners(cx, cz)
        # 生成道具
        props = self._scatter_props_for_chunk(cx, cz)
        # 聚合道具到全局列表
        for prop in props:
            cell_key = (prop.x, prop.z)
            if not prop.harvested and cell_key not in self._harvested_cells:
                self.props.add(cell_key)
                self.props_by_cell[cell_key] = prop
        return chunk

    def set_chunk_limit(self, limit: int):
        """调整常驻区块上限；用于按当前可见区放大旋转工作集。"""
        limit = max(1, int(limit))
        if limit == self.max_chunks:
            return
        self.max_chunks = limit
        while len(self.chunks) > self.max_chunks and self._chunk_order:
            self._evict_oldest()

    def _evict_if_needed(self):
        """当区块数超过上限时，淘汰最旧的区块"""
        while len(self.chunks) >= self.max_chunks and self._chunk_order:
            self._evict_oldest()

    def _evict_oldest(self):
        """淘汰最旧的区块，清理关联道具"""
        key, _ = self._chunk_order.popitem(last=False)
        chunk = self.chunks.pop(key)
        self._loaded_chunk_count -= 1
        self.chunk_load_revision += 1
        # 区块消失：本步 get_block_safe 缓存中的旧方块值作废
        self.invalidate_step_block_cache()
        # 清理该区块的道具
        for prop in chunk.props:
            cell = (prop.x, prop.z)
            if cell in self.props_by_cell:
                del self.props_by_cell[cell]
                self.props.discard(cell)

    def get_visible_chunks(self, cam_x: float, cam_z: float,
                           distance: int = None) -> list:
        """获取可见区块列表"""
        distance = distance or config.RENDER_DISTANCE
        ccx = math.floor(cam_x) // config.CHUNK_SIZE
        ccz = math.floor(cam_z) // config.CHUNK_SIZE
        result = []
        for dcx in range(-distance, distance + 1):
            for dcz in range(-distance, distance + 1):
                # 圆形裁剪，减少角落区块
                dist_sq = dcx * dcx + dcz * dcz
                if dist_sq <= distance * distance:
                    cx, cz = ccx + dcx, ccz + dcz
                    result.append((cx, cz))
        return result

    def generate_visible_chunks(self, cam_x: float, cam_z: float,
                                 distance: int = None):
        """确保可见区块已生成"""
        for cx, cz in self.get_visible_chunks(cam_x, cam_z, distance):
            self.get_chunk(cx, cz)

    # ─── 全局坐标查询 ──────────────────────────────────────

    def _to_local(self, x: int, z: int):
        """全局坐标 → (cx, cz, lx, lz)"""
        cx = x // config.CHUNK_SIZE
        cz = z // config.CHUNK_SIZE
        lx = x - cx * config.CHUNK_SIZE
        lz = z - cz * config.CHUNK_SIZE
        return cx, cz, lx, lz

    def get_chunk_safe(self, cx: int, cz: int) -> Chunk | None:
        """获取已加载区块，不触发生成。用于面剔除的跨区块邻居查询。"""
        return self.chunks.get((cx, cz))

    def add_tower_cell(self, x: int, z: int, is_wall: bool = False,
                       body_rect=None) -> None:
        """注册已放置塔的格子（路线阻塞源），并推进世界版本。

        is_wall=True 表示防御塔（城墙类）：除进入塔格集合外，还登记为墙格，
        寻路时给予近乎不可通行的巨额代价（连续横竖/对角成墙即无法从缝隙穿过）。
        建筑覆盖格同步清除该格装饰物（树/岩石不能从塔里长出来）。
        body_rect=(中心x, 中心z, 半宽, 半深)：塔体真实水平矩形，供击退/占位
        判定（None=未提供，该格不参与塔体碰撞，仅保留寻路语义）。
        """
        if (x, z) not in self._tower_cells:
            self._tower_cells.add((x, z))
            self.world_version += 1
        if body_rect is not None:
            self._tower_body_by_cell[(x, z)] = tuple(body_rect)
        # 建筑覆盖：清掉该格道具（塔格由 _scatter_props_for_chunk 的
        # _tower_cells 检查持久屏蔽，未加载格不必写 harvested）
        self.remove_prop_at(x, z, persist_missing=False)
        if is_wall and (x, z) not in self._wall_cells:
            self._wall_cells.add((x, z))
            # 与 remove_tower_cell 对称：墙化改变 _wall_cells（寻路代价），
            # 即使该格已在 _tower_cells 也必须 bump，使寻路缓存失效。
            self.world_version += 1

    def remove_tower_cell(self, x: int, z: int) -> None:
        """注销塔格（拆除/被摧毁），并推进世界版本。"""
        changed = (x, z) in self._tower_cells or (x, z) in self._wall_cells
        if (x, z) in self._tower_cells:
            self._tower_cells.discard((x, z))
        if (x, z) in self._wall_cells:
            self._wall_cells.discard((x, z))
        self._tower_body_by_cell.pop((x, z), None)
        if changed:
            self.world_version += 1

    def reset_world_state(self) -> None:
        """新游戏/重开：把世界恢复成"同 seed 全新 Universe"的状态（原地）。

        背景（history#R31-restart-world）：`_restart` 复用同一个 Universe 对象
        （不重建世界/大本营对象），但此前只清实体与波次——上一局挖出的坑/敌人
        隧道、已采集的道具、已材料化的刷怪点、按旧地形预生成的路径、已捡走的
        宝箱全部留到新一局。重开后的地图因此不是新地图：基地旁的树永久消失、
        坑/隧道仍在、路径与宝箱也按旧局状态。本方法把世界侧状态清回构造完成
        时的样子，并按构造同序重放"刷怪点→路径→宝箱"三步；RNG 从
        `_world_init_rng_state`（宝箱散布前）回复，保证与全新 Universe 逐位一致。

        保留：seed/base/地形噪声参数、`_surface_lowered_hooks`（Game 装配层
        注册的结构跟随回调，重开后仍要用）。区块不预生成——清空后由下次
        `get_chunk` 惰性重建（与全新 Universe 相同）；已加载过的区块键标脏，
        让渲染层下一帧按新地形重建网格。
        """
        # 1) 地形编辑 / 采集标记 / 玩家挖掘进度
        self.block_edits.clear()
        self._edits_by_chunk.clear()
        self.surface_override.clear()
        self._harvested_cells.clear()
        self.dig_progress.clear()
        self.dig_credit.clear()
        # 2) 已加载区块与全局道具（区块之后惰性重建；旧网格靠标脏重建）
        loaded_keys = set(self.chunks)
        self.chunks.clear()
        self._chunk_order.clear()
        self._loaded_chunk_count = 0
        self.chunk_load_revision += 1
        self.props.clear()
        self.props_by_cell.clear()
        # 3) 塔格注册（重开时实体已清空，这里兜底）
        self._tower_cells.clear()
        self._wall_cells.clear()
        self._tower_body_by_cell.clear()
        # 4) 刷怪点 / 路径 / 宝箱：按构造同序重放（RNG 从记录点回复）
        self.spawners.clear()
        self._materialized_coarse.clear()
        self.enemy_paths.clear()
        self._path_cells.clear()
        self.rng.setstate(self._world_init_rng_state)
        awake_ids = self._materialize_base_spawners()
        for sid in awake_ids:
            self._ensure_path(sid)
        self._awake_ids = awake_ids
        self._scatter_loot()
        # 5) 天气 / 昼夜时钟回到新局初始（天气是环境状态，不应跨局延续）
        self.weather = WeatherState()
        self.weather_timer = 0.0
        self.day_time = 0.0
        # 6) 纯地形缓存（高度 / 群系 / 内陆水 / 浅水）全部作废
        self._height_cache.clear()
        self._surface_at_cache.clear()
        self._biome_cache.clear()
        self._inland_cache.clear()
        self._shallow_cache.clear()
        self.invalidate_step_block_cache()
        self._step_block_cache = None
        # 7) 版本推进：寻路/渲染缓存按新世界失效；可见过的区块网格重建
        self.props_render_revision += 1
        self.dirty_chunks.update(loaded_keys)
        self.bump_world_version()

    # ─── 公开查询 / 恢复面（重构 Stage 2） ──────────────────
    # 供 pathfinding/entities/renderer/save 使用；旧私有名保留为
    # 别名至 Stage 6（docs/refactor/plan.md §2.2）。

    def surface_height(self, x: int, z: int) -> int:
        """纯噪声地表高度（不含覆盖层）。← _surface_height_pure"""
        return self._surface_height_pure(x, z)

    def surface_block(self, x: int, z: int) -> str:
        """纯噪声地表方块。← _surface_block_pure"""
        return self._surface_block_pure(x, z)

    def is_land(self, x: int, z: int) -> bool:
        """陆地判定（与 config.OCEAN_H 对齐的纯查询）。← _is_land_pure"""
        return self._is_land_pure(x, z)

    def ensure_path(self, spawner_id: int) -> None:
        """确保刷怪点已有可用路径。← _ensure_path"""
        return self._ensure_path(spawner_id)

    def generate_path(self, *args, **kwargs):
        """刷怪点→大本营路径生成（worldgen 走查器）。← _generate_path"""
        return self._generate_path(*args, **kwargs)

    def materialize_base_spawners(self) -> list:
        """材料化基地周边刷怪点。← _materialize_base_spawners"""
        return self._materialize_base_spawners()

    def materialize_around_spawner(self, sx: int, sz: int, radius: int):
        """材料化刷怪点周边区块刷怪点。← _materialize_around_spawner"""
        return self._materialize_around_spawner(sx, sz, radius)

    def spawner_id_for(self, gx: int, gz: int) -> int:
        """粗格坐标 → 刷怪点 id。← _spawner_id_for"""
        return self._spawner_id_for(gx, gz)

    def materialize_spawner_at_coarse(self, gx: int, gz: int) -> bool:
        """按粗格坐标补材料化刷怪点。← _materialize_spawner_at_coarse"""
        return self._materialize_spawner_at_coarse(gx, gz)

    @property
    def tower_cells(self):
        """已放置塔格只读视图（frozenset）。"""
        return frozenset(self._tower_cells)

    @property
    def tower_body_rects(self):
        """塔格 → 塔体水平矩形 (中心x, 中心z, 半宽, 半深)（只读视图）。

        击退/敌人站位判定用真实塔体而非整格；未提供 body_rect 的测试桩
        塔格不在此表（仅保留寻路语义）。
        """
        return self._tower_body_by_cell

    @property
    def wall_cells(self):
        """防御塔墙格只读视图（frozenset）。"""
        return frozenset(self._wall_cells)

    @property
    def path_cells(self):
        """预计算路径格只读视图（frozenset）。"""
        return frozenset(self._path_cells)

    @property
    def awake_spawner_ids(self):
        """已苏醒刷怪点 id 只读视图。"""
        return tuple(self._awake_ids)

    @property
    def chunk_order(self):
        """区块 LRU 顺序容器（只读约定；改写请用 touch_chunk）。"""
        return self._chunk_order

    @property
    def harvested_cells(self):
        """已采集格只读视图（frozenset）。"""
        return frozenset(self._harvested_cells)

    def touch_chunk(self, cx: int, cz: int) -> None:
        """把区块标记为最近使用（LRU 顶）。← _chunk_order.move_to_end"""
        self._chunk_order.move_to_end((cx, cz))

    def add_path_cell(self, x: float, z: float) -> None:
        """登记路径格（坐标 floor 后入集）。存档/寻路写入用。"""
        self._path_cells.add((math.floor(x), math.floor(z)))

    def reset_path_cells(self, fresh) -> None:
        """整集替换路径格（寻路重建路线格集合；BUG-110）。"""
        self._path_cells.clear()
        self._path_cells.update(fresh)

    def restore_harvested_cells(self, cells) -> None:
        """恢复已采集格集合（存档恢复用）。"""
        self._harvested_cells = set(tuple(c) for c in cells)

    def mark_materialized_coarse(self, gx: int, gz: int) -> None:
        """登记某粗格已材料化（存档恢复用）。"""
        self._materialized_coarse.add((gx, gz))

    def rebuild_edit_index(self) -> None:
        """从 block_edits 重建 _edits_by_chunk 索引并即时重放已加载区块

        （存档恢复用；区块重生成后也走 _replay_chunk_edits 同源逻辑）。
        """
        cs = config.CHUNK_SIZE
        idx = {}
        for (x, y, z) in self.block_edits:
            idx.setdefault((x // cs, z // cs), set()).add((x, y, z))
        self._edits_by_chunk = idx
        for key in list(self.chunks):
            if key in idx:
                self._replay_chunk_edits(self.chunks[key])

    def replay_chunk_edits(self, cx: int, cz: int) -> None:
        """重放某区块的挖掘/放置编辑（区块重生/存档恢复共用）。"""
        chunk = self.chunks.get((cx, cz))
        if chunk is not None:
            self._replay_chunk_edits(chunk)

    # ─── 地形编辑覆盖层（柱面挖掘模型） ────────────────────

    def _replay_chunk_edits(self, chunk: Chunk) -> None:
        """区块生成/重生成后，重放落入其范围的挖掘/放置编辑。"""
        # _edits_by_chunk 以区块索引 (cx, cz) 为键（见 dig_front_block/break_block/
        # place_block），故这里用 chunk.cx/chunk.cz 而非世界原点 gx/gz 查询。
        edits = self._edits_by_chunk.get((chunk.cx, chunk.cz))
        if not edits:
            return
        for (x, y, z) in edits:
            # chunk.gx/gz 已是世界原点（=cx*size），本地坐标 = 世界坐标 - 原点
            lx = x - chunk.gx
            lz = z - chunk.gz
            if 0 <= lx < chunk.size and 0 <= lz < chunk.size:
                chunk.set_block(lx, y, lz, self.block_edits[(x, y, z)])
        # 该列若有覆盖层编辑，列顶以 surface_override 为权威（挖低或垫高都适用；
        # 同列多次编辑/挖后再放也一致）。区块重生成后渲染锚定才不会回退。
        for (x, z), ov in self.surface_override.items():
            lx = x - chunk.gx
            lz = z - chunk.gz
            if 0 <= lx < chunk.size and 0 <= lz < chunk.size:
                chunk.surface_height[lx][lz] = ov

    def surface_height_at(self, x: int, z: int) -> int:
        """统一地表查询入口：挖掘覆盖层优先，否则纯噪声高度。

        游戏逻辑（敌人 Y 锚定、寻路、挖控行为）必须走这里，
        不能直接用 _surface_height_pure / chunk.get_surface_height。

        热路径缓存：同一步内敌人足迹/锚定/去穿透/索敌会反复查同一批格
        （实测 400 敌单帧 3486 次查询仅 946 个不同格），缓存最终 int 可
        省掉 surface_override 查找 + _surface_height_pure 调用链。
        失效由 surface_override 的字典子类（_SurfaceOverrideDict）在所有写入
        入口统一触发，故任何写入方式（生产/读档/工具脚本直接赋值）都立即可见；
        返回值为逐位相同的历史结果。
        """
        key = (x, z)
        cached = self._surface_at_cache.get(key)
        if cached is not None:
            return cached
        # 覆盖层为空（从未挖掘）时跳过逐格 tuple 构造与 dict 查找
        if self.surface_override:
            ov = self.surface_override.get(key)
            if ov is not None:
                self._store_surface_at_cache(key, ov)
                return ov
        h = self._surface_height_pure(x, z)
        self._store_surface_at_cache(key, h)
        return h

    def _store_surface_at_cache(self, key, value: int) -> None:
        cache = self._surface_at_cache
        if len(cache) >= self._surface_at_cache_max:
            # FIFO 淘汰（与 _height_cache 同款 O(1)，防探索世界无界增长）
            cache.pop(next(iter(cache)))
        cache[key] = value

    def _invalidate_surface_at_cache(self) -> None:
        """地形覆盖层变化后清空最终地表高度缓存（纯函数缓存失效）。"""
        if self._surface_at_cache:
            self._surface_at_cache.clear()

    # ─── 一次模拟步内的方块查询缓存（热路径去重） ──────────────

    def begin_step_query_cache(self) -> None:
        """开启一次模拟步的方块查询缓存（Simulation.step 包一层）。"""
        self._step_block_cache = {}

    def end_step_query_cache(self) -> None:
        """关闭并释放本步方块缓存（无论是否异常都调用）。"""
        self._step_block_cache = None

    def invalidate_step_block_cache(self) -> None:
        """方块/区块状态变化时清空本步缓存（挖掘/放置/区块装载/淘汰）。"""
        cache = self._step_block_cache
        if cache:
            cache.clear()

    def spawn_y_at(self, x: float, z: float) -> float:
        """世界坐标处的地面出生/站立 Y（列顶 + 1，覆盖层感知）。"""
        return float(self.surface_height_at(
            math.floor(x), math.floor(z)) + 1)

    def spawn_point_for(self, path) -> tuple:
        """路径起点的出生坐标：XZ 取路径起点，Y 取真实列顶。

        路径点 Y 来自平滑阶段的双线性插值，跨越高差时可能比真实地表
        低/高数格；直接当出生 Y 会让敌人从地下爬出或从空中掉落。
        """
        points = getattr(path, "points", path)
        p = points[0]
        return (p[0], self.spawn_y_at(p[0], p[2]), p[2])

    def ray_block_solid(self, x: int, y: int, z: int):
        """射线拾取用方块实心查询：已加载区块返回 bool，未加载返回 None。

        实心判定复用 blocks.is_solid（空气/水/岩浆不实心——射线穿过水面
        命中海底，与列顶模型一致）。未加载区块返回 None，调用方（相机
        拾取）退化为列顶判定——surface_height_at 永远可得，不会引入假平面。
        """
        if y < 0:
            return True  # 基岩以下
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        chunk = self.chunks.get((cx, cz))
        if chunk is None:
            return None
        return is_solid(chunk.get_block(x - cx * cs, y, z - cz * cs))

    def stand_y_for_hit(self, x: int, z: int, hit_y: float) -> int:
        """点击命中处的可站立地表 Y（放置与预览共用，与方块级拾取同模型）。

        - 普通地表命中 = 列顶+1（与 surface_height_at+1 一致）；
        - 拱洞/洞穴内地板命中 = 洞底+1（塔能放进通道堵路）；
        - 命中侧脸（同列上方仍实心）= 爬到柱顶（塔立在崖顶而非嵌进崖体）；
        - 区块未加载（拾取走列顶兜底）= 列顶+1。
        """
        cs = config.CHUNK_SIZE
        if self.chunks.get((x // cs, z // cs)) is None:
            return self.surface_height_at(x, z) + 1
        return stand_y_scan(self.ray_block_solid, x, z, hit_y,
                            config.WORLD_HEIGHT)

    def surface_height_footprint(self, x: float, z: float, r: float = 0.2) -> int:
        """足迹覆盖列的地表最大值（覆盖层感知），供敌人 Y 锚定。"""
        ix0 = math.floor(x - r)
        ix1 = math.floor(x + r)
        iz0 = math.floor(z - r)
        iz1 = math.floor(z + r)
        top = 0
        for ix in range(ix0, ix1 + 1):
            for iz in range(iz0, iz1 + 1):
                h = self.surface_height_at(ix, iz)
                if h > top:
                    top = h
        return top

    # ─── 世界生成/道具/天气（3.6：逻辑迁至 worldgen.py；7.3.2 函数化后
    #      直接委托模块级函数，首参 self 即 u；7.5 删这些一行委托）──
    def _surface_height_pure(self, *a, **kw): return worldgen._surface_height_pure(self, *a, **kw)
    def _is_land_pure(self, *a, **kw): return worldgen._is_land_pure(self, *a, **kw)
    def _biome_pure(self, *a, **kw): return worldgen._biome_pure(self, *a, **kw)
    def _surface_block_pure(self, *a, **kw): return worldgen._surface_block_pure(self, *a, **kw)
    def _biome_and_block_pure(self, *a, **kw): return worldgen._biome_and_block_pure(self, *a, **kw)
    def _get_height_normalized(self, *a, **kw): return worldgen._get_height_normalized(self, *a, **kw)
    def _get_height_with_base_override(self, *a, **kw): return worldgen._get_height_with_base_override(self, *a, **kw)
    def _mark_chunks_dirty(self, *a, **kw): return worldgen._mark_chunks_dirty(self, *a, **kw)
    @staticmethod
    def _spawner_id_for(*a, **kw):
        from sim.world.worldgen import _spawner_id_for
        return _spawner_id_for(*a, **kw)
    def _spawner_roll(self, *a, **kw): return worldgen._spawner_roll(self, *a, **kw)
    def _materialize_spawner_at_coarse(self, *a, **kw): return worldgen._materialize_spawner_at_coarse(self, *a, **kw)
    def _materialize_base_spawners(self, *a, **kw): return worldgen._materialize_base_spawners(self, *a, **kw)
    def _materialize_chunk_spawners(self, *a, **kw): return worldgen._materialize_chunk_spawners(self, *a, **kw)
    def _materialize_around_spawner(self, *a, **kw): return worldgen._materialize_around_spawner(self, *a, **kw)
    def _ensure_path(self, *a, **kw): return worldgen._ensure_path(self, *a, **kw)
    def _is_walkable_pure(self, *a, **kw): return worldgen._is_walkable_pure(self, *a, **kw)
    def _generate_path(self, *a, **kw): return worldgen._generate_path(self, *a, **kw)
    def _generate_path_to_base(self, *a, **kw): return worldgen._generate_path_to_base(self, *a, **kw)
    def _find_land_toward(self, *a, **kw): return worldgen._find_land_toward(self, *a, **kw)
    def _is_on_path(self, *a, **kw): return worldgen._is_on_path(self, *a, **kw)
    def _scatter_props_for_chunk(self, *a, **kw): return worldgen._scatter_props_for_chunk(self, *a, **kw)
    def _scatter_loot(self, *a, **kw): return worldgen._scatter_loot(self, *a, **kw)
    def _update_weather(self, *a, **kw): return worldgen._update_weather(self, *a, **kw)
    def _smooth_weather(self, *a, **kw): return worldgen._smooth_weather(self, *a, **kw)
    @staticmethod
    def _smooth01(*a, **kw):
        from sim.world.worldgen import _smooth01
        return _smooth01(*a, **kw)
    def day_progress(self, *a, **kw): return worldgen.day_progress(self, *a, **kw)
    def day_brightness(self, *a, **kw): return worldgen.day_brightness(self, *a, **kw)
    def visibility_fog_mult(self, *a, **kw): return worldgen.visibility_fog_mult(self, *a, **kw)
    def update_weather(self, *a, **kw): return worldgen.update_weather(self, *a, **kw)

    def dig_forbidden_at(self, x: int, z: int) -> bool:
        """该位置是否禁止挖掘（dig_front_block 与挖掘会话触发共用）。

        唯一守卫：大本营 5×5 放置禁区（与 _is_valid_placement 同框）正下方
        任何深度不可挖——防止敌人紧挨大本营钻出来。其余位置挖掘完全不受限
        （含基座环：敌人可用"挖台阶"逐级爬上环/山坡，见 _update_dig 的
        盘山路语义，BUG-104）。
        """
        return abs(x - self.base_x) <= 2 and abs(z - self.base_z) <= 2

    # ─── 大本营平台挖掘守卫（history#D2：防"挖低平台边缘后回不去"）──────

    def base_platform_height(self) -> int:
        """大本营平台高度（挖掘守卫的基准面）。

        与 Game.base_y 同口径取纯噪声列顶：5×5 禁挖区保证该列不会被
        挖掘改写，故可安全地作为常量基准。
        """
        h = getattr(self, "_base_platform_h", None)
        if h is None:
            h = self._surface_height_pure(self.base_x, self.base_z)
            self._base_platform_h = h
        return h

    def enemy_dig_floor(self, x: int, z: int):
        """平台区敌挖列顶下限；None 表示该列不受守卫限制。

        平台 = 半径 BASE_DIG_GUARD_RADIUS（= BASE_RADIUS+3，与 chunk 平整圆盘
        同半径）的圆盘。敌人挖平台列时会产生"站位+1"的台阶，若台阶低于
        平台高度-1，回环需要爬 >climb_pass 且平台内 5×5 禁挖 → 永久卡死。
        """
        if math.hypot(x - self.base_x, z - self.base_z) >= config.BASE_DIG_GUARD_RADIUS:
            return None
        return self.base_platform_height() - config.BASE_DIG_GUARD_FLOOR

    def enemy_dig_refused(self, x: int, z: int, passage_y) -> bool:
        """敌人在 (x, z) 列开挖是否会破坏回环台阶（D2 守卫）。

        passage_y = 本次挖掘将标记的通行高度（_update_dig 的
        mark_passage(target, base+1)，即调用方传入 base+1）。平台区内若
        该高度低于 平台高度-1，开挖即会把自己锁在平台边缘回不去（实测
        seed3091 (-36,0) regular 停在 (-3,-1)、seed79 悬崖 tank 停在
        (0,3)）→ 拒绝并要求改道。
        规划层（pathfinding.astar 的 dig_floor 数组，检查 ch+1 < floor）
        与本函数必须同源：那里 ch+1 即此处的 passage_y。
        """
        floor = self.enemy_dig_floor(x, z)
        if floor is None:
            return False
        return passage_y < floor

    def dig_block_id(self, x: int, y: int, z: int) -> int:
        """削掉 (x, z) 柱上高度 y 的方块（任意高度），返回被挖掉的方块 ID。

        0 表示未挖（陆地/大本营/基岩/空气/水/岩浆守卫不通过）。这是玩家开采塔
        竖井逐块向下采的入口；敌人掘进（dig_front_block）与玩家挖掘
        （break_block）复用同一实现。
        柱面模型：只削方块、不做隧道；海洋柱不挖（不模拟水位）；基岩不挖。
        若削到的是当前列顶（y == surface_height_at），则向下扫描求新的最高
        实体方块作为列顶并更新 surface_override；内部掏洞不改列顶。
        不在此处推进 world_version：挖掘逐格连续（一次会话几十格），逐格
        bump 会让全体变体缓存失效、小地图重烘焙，敌人路线反复横跳；会话
        结束由调用方（entities._update_dig / 开采塔）统一 bump_world_version。
        渲染仍逐格标脏 dirty_chunks，视觉实时。
        """
        if not self._is_land_pure(x, z):
            return 0
        if self.dig_forbidden_at(x, z):
            # 大本营 5×5 放置禁区：任何深度不可挖，见 dig_forbidden_at
            return 0
        if y < 2:
            return 0  # 基岩不可挖
        block_id = self.get_block(x, y, z)
        if block_id in (BLOCK_ID["air"], BLOCK_ID["water"],
                        BLOCK_ID["lava"], BLOCK_ID["bedrock"]):
            return 0
        self.block_edits[(x, y, z)] = BLOCK_ID["air"]
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        self._edits_by_chunk.setdefault((cx, cz), set()).add((x, y, z))
        chunk = self.chunks.get((cx, cz))
        if chunk is not None:
            lx = x - cx * cs
            lz = z - cz * cs
            chunk.set_block(lx, y, lz, BLOCK_ID["air"])
        # 方块已消失：本步方查缓存中的旧值作废
        self.invalidate_step_block_cache()
        # 削到当前列顶：重算列顶（跳过已空/液体，找新的最高实体方块）。
        # 内部掏洞（y < 列顶）不影响列顶，surface_override 保持权威。
        if y == self.surface_height_at(x, z):
            new_y = y - 1
            # 扫描到 y>=1：y=1 是基岩之上的实心泥土顶（不可挖，恒存在），
            # 可作为列顶；原兜底把列顶钉在 y=2（刚挖开的空气格）（history#BUG-095）。
            while new_y >= 1 and self.get_block(x, new_y, z) in (
                    BLOCK_ID["air"], BLOCK_ID["water"], BLOCK_ID["lava"]):
                new_y -= 1
            if new_y < 1:
                new_y = 1  # 基岩面兜底（基岩不可挖，列顶不低于 1）
            # 缓存失效由 _SurfaceOverrideDict.__setitem__ 统一负责，不再逐点调用
            self.surface_override[(x, z)] = new_y
            # 注意：上面的 get_block 可能触发懒加载（区块原本未载入时
            # chunk 仍是 None）。重取一次，保证刚载入的区块列顶也被修正，
            # 否则其 surface_height 停留在挖掘前的噪声值（history#BUG-114）。
            chunk = self.chunks.get((cx, cz))
            if chunk is not None:
                lx = x - cx * cs
                lz = z - cz * cs
                if chunk.surface_height[lx][lz] >= y:
                    chunk.surface_height[lx][lz] = new_y
            # 列顶降低后的联动：
            #  1. 该格装饰物落到新地表（否则树/岩石悬空）；
            #  2. Game 注册的结构回调把传送带/电线/非开采塔随地形下移。
            self._drop_props_to_surface(x, z, new_y, chunk)
            for hook in self._surface_lowered_hooks:
                hook(x, z, new_y)
        # 方块已消失：该格的玩家挖掘进度随之作废（敌人/开采塔挖掉同格、
        # 玩家完成挖掘都汇聚到本入口，进度键集中清理）
        self.dig_progress.pop((x, y, z), None)
        self._mark_chunks_dirty(x, z)
        return block_id

    def grant_dig_credit(self, material, frac, amount_kg):
        """挖掘按进度比例入账部分产量，攒满参考件即刻发放（kg）。

        frac: 本帧新增的产量比例（0~1）；amount_kg: 该方块完整产量（kg）。
        返回本帧实际发放的质量 kg（0 或若干参考件的质量）。
        跨方块共享同一材料池——徒手挖石头中断若干次，碎片会在后续挖掘中
        逐步凑整发放，保持每次 toast 的节奏。
        """
        from items import material_unit_mass_kg
        amount_kg = float(amount_kg)
        if amount_kg <= 0 or frac <= 0.0:
            return 0.0
        unit = max(1e-9, material_unit_mass_kg(material))
        pool = self.dig_credit.get(material, 0.0) + frac * amount_kg
        paid_units = int(pool / unit + 1e-6)  # ε 抵消浮点尾差
        paid_kg = paid_units * unit
        if paid_kg > 0:
            pool -= paid_kg
        self.dig_credit[material] = pool
        return paid_kg

    def dig_front_block(self, x: int, y: int, z: int) -> bool:
        """削掉 (x, z) 柱上高度 y 的方块（任意高度，敌人掘进自下而上用）。

        柱面模型：只削方块、不做隧道；海洋柱不挖（不模拟水位）；基岩不挖。
        若削到的是当前列顶（y == surface_height_at），则向下扫描求新的最高
        实体方块作为列顶并更新 surface_override；内部掏洞不改列顶。
        不在此处推进 world_version：挖掘逐格连续（一次会话几十格），逐格
        bump 会让全体变体缓存失效、小地图重烘焙，敌人路线反复横跳；会话
        结束由调用方（entities._update_dig）统一 bump_world_version。
        渲染仍逐格标脏 dirty_chunks，视觉实时。
        """
        return self.dig_block_id(x, y, z) != 0

    def mark_passage(self, x: int, z: int, y: int) -> bool:
        """把 (x, z) 列的通行高度标记为 y（打通通道用），返回是否实际改动。

        与 dig_front_block 挖掉 Front/Above 配合：敌人"开洞"后，该列实体方块
        可能仍悬在 y+2 以上（拱门视觉），但通行/锚定按 y 处理。写 surface_override
        并标脏 chunk 触发 mesh 重建（暴露面由 6 面邻接掩码自动呈现）。
        不在此处推进 world_version：会话结束由调用方统一 bump——但调用方必须在
        "passage 实际被改低"时也 bump（BUG-103：只削空腔、不削块的会话同样改变
        通行高度，若漏 bump 寻路缓存不会失效，敌人会一直拿到过期路径就地断路）。

        只降不升：同列可能已有别处会话挖出的更深通道（override 更低）。
        若被更高基准的会话抬高列顶，敌人锚定会跳进未挖开的实心里
        （瞬间穿方块弹起——"敌人从地里冒出来"）。与下方 chunk.surface_height
        的 only-lower 语义保持一致。
        """
        changed = False
        cur = self.surface_override.get((x, z))
        if cur is None or y < cur:
            self.surface_override[(x, z)] = y  # 失效由字典子类负责
            changed = True
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        chunk = self.chunks.get((cx, cz))
        if chunk is not None:
            lx = x - cx * cs
            lz = z - cz * cs
            if chunk.surface_height[lx][lz] > y:
                chunk.surface_height[lx][lz] = y
                changed = True
        self._mark_chunks_dirty(x, z)
        return changed

    # ─── 玩家挖/放方块 API ────────────────────────────────

    def top_block_id(self, x: int, z: int) -> int:
        """列顶方块 ID（覆盖层感知，点击处区块必然已加载）。"""
        y = self.surface_height_at(x, z)
        return self.get_block(x, y, z)

    def break_block(self, x: int, z: int, y: int | None = None) -> int:
        """玩家挖掉方块，返回被挖掉的方块 ID，0 表示未挖。

        y=None：旧柱面语义，挖 (x, z) 的通行列顶（2D 视图无高度信息）。
        y 给定：挖射线命中的那一格（3D 挖掘），可挖侧面/拱洞悬垂/洞底；
        交给 dig_front_block 记账——只有该格正好是当前通行列顶时才降低
        surface_override，挖悬垂/侧壁不会改变敌人通行高度。

        世界版本由调用方批量 bump（见 game._try_dig_block）。
        """
        if not self._is_land_pure(x, z):
            return 0
        cur = self.surface_height_at(x, z) if y is None else int(y)
        if cur <= 1:
            return 0  # 基岩不可挖
        top_id = self.get_block(x, cur, z)
        if top_id in (BLOCK_ID["air"], BLOCK_ID["water"],
                      BLOCK_ID["lava"], BLOCK_ID["bedrock"]):
            return 0
        if not self.dig_front_block(x, cur, z):
            return 0
        return top_id

    def place_block(self, x: int, z: int, block_id: int) -> bool:
        """玩家在 (x, z) 列顶放置方块（垫高 1 格）。返回是否成功。

        允许放在挖低后的柱上继续堆（列顶=surface_override，权威）。
        限高：不超过该列自然地表 + MAX_BLOCK_STACK，且不超世界高度。
        世界版本由调用方批量 bump。
        """
        if not self._is_land_pure(x, z):
            return False
        cur = self.surface_height_at(x, z)
        new_y = cur + 1
        if new_y >= self.height:
            return False
        natural = self._surface_height_pure(x, z)
        if new_y > natural + config.MAX_BLOCK_STACK:
            return False
        self.surface_override[(x, z)] = new_y  # 失效由字典子类负责
        self.block_edits[(x, new_y, z)] = block_id
        # 新方块替换旧格：旧进度作废（防止给新方块继承上一块的挖掘进度）
        self.dig_progress.pop((x, new_y, z), None)
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        self._edits_by_chunk.setdefault((cx, cz), set()).add((x, new_y, z))
        chunk = self.get_chunk(cx, cz)
        lx = x - cx * cs
        lz = z - cz * cs
        chunk.set_block(lx, new_y, lz, block_id)
        self.invalidate_step_block_cache()
        chunk.surface_height[lx][lz] = new_y
        # 方块落到该格：装饰物（树/草/岩石）与方块不能共存——清除，
        # 否则树穿进放置的方块里（`tree` 干 0.3s 宽 / 方块满格必重叠）。
        self.remove_prop_at(x, z)
        self._mark_chunks_dirty(x, z)
        return True

    def bump_world_version(self) -> None:
        """推进世界版本（批量地形变更如挖掘会话结束后调用一次）。

        使寻路变体与敌人路线惰性重估、小地图重烘焙。
        """
        self.world_version += 1

    def get_block(self, x: int, y: int, z: int) -> int:
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        chunk = self.get_chunk(cx, cz)
        return chunk.get_block(x - cx * cs, y, z - cz * cs)

    def set_block(self, x: int, y: int, z: int, block_id: int):
        """直接写一格方块到已加载区块（仅测试/工具构造场景用，无生产调用方）。

        注意：这与生产编辑路径（dig_block_id / place_block）不同——本方法**只写
        chunk**，不登记 block_edits / _edits_by_chunk、不标脏 dirty_chunks、不
        bump world_version。因此经此写入的方块不进存档覆盖层，寻路/小地图缓存也
        不会因它失效；区块重生成时会被原始地形覆盖。需要"真实地形编辑"语义时，
        请走 dig_block_id / place_block，并按其约定在会话结束统一 bump_world_version。
        """
        cx, cz, lx, lz = self._to_local(x, z)
        chunk = self.get_chunk(cx, cz)
        chunk.set_block(lx, y, lz, block_id)
        self.invalidate_step_block_cache()

    def get_surface_height(self, x: int, z: int) -> int:
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        chunk = self.get_chunk(cx, cz)
        return chunk.get_surface_height(x - cx * cs, z - cz * cs)

    def get_surface_height_smooth(self, x: float, z: float) -> float:
        cx = math.floor(x) // config.CHUNK_SIZE
        cz = math.floor(z) // config.CHUNK_SIZE
        # 传小数世界本地坐标（x - 原点），区块内双线性插值的 tfx/tfz 才非 0；
        # 原实现传 floor 后的整数，插值退化成整格高度（history#BUG-096）。
        lx = x - cx * config.CHUNK_SIZE
        lz = z - cz * config.CHUNK_SIZE
        chunk = self.get_chunk(cx, cz)
        return chunk.get_surface_height_smooth(lx, lz)

    def get_biome(self, x: int, z: int) -> str:
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        chunk = self.get_chunk(cx, cz)
        return chunk.get_biome(x - cx * cs, z - cz * cs)

    def get_temperature(self, x: int, z: int) -> float:
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        chunk = self.get_chunk(cx, cz)
        return chunk.get_temperature(x - cx * cs, z - cz * cs)

    # ─── 安全查询（不触发生成，用于热路径）─────────────────

    def get_block_safe(self, x: int, y: int, z: int) -> int:
        """获取方块，不触发生成。未加载返回 air(0)。

        一次模拟步内（begin_step_query_cache 开启后）缓存结果：索敌视线
        采样/敌人去穿透/跨格检测会反复查同一批方块（实测 400 敌单帧
        2246 次查询仅 313 个不同格）。任何方块/区块变化都会清空缓存，
        未加载返回 0 的 miss 也不会在同一步内被区块装载改变（装载时清空）。
        """
        cache = self._step_block_cache
        if cache is not None:
            key = (x, y, z)
            cached = cache.get(key)
            if cached is not None:
                return cached
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        chunk = self.chunks.get((cx, cz))
        value = 0 if chunk is None else chunk.get_block(
            x - cx * cs, y, z - cz * cs)
        if cache is not None:
            cache[(x, y, z)] = value
        return value

    def get_surface_height_smooth_safe(self, x: float, z: float) -> float:
        """获取平滑表面高度，不触发生成。"""
        cx = math.floor(x) // config.CHUNK_SIZE
        cz = math.floor(z) // config.CHUNK_SIZE
        # 同 history#BUG-096：传小数本地坐标，保留 x/z 的小数部分供双线性插值。
        lx = x - cx * config.CHUNK_SIZE
        lz = z - cz * config.CHUNK_SIZE
        chunk = self.get_chunk_safe(cx, cz)
        if chunk is None:
            return 5.0
        return chunk.get_surface_height_smooth(lx, lz)

    def get_surface_top_over_footprint_pure(self, x: float, z: float,
                                            r: float = 0.5) -> int:
        """足迹覆盖列的地表最大值（纯噪声 + 挖掘覆盖层，不加载区块）。

        与 get_surface_top_over_footprint 语义一致，但用 surface_height_at
        （surface_override 优先 + _surface_height_pure），不存在"未加载区块
        返回默认 5"的退化；供相机眼位避让使用 —— 开局时地形区块尚未生成
        也能得到精确高度，避免相机埋进山体。
        """
        ix0 = math.floor(x - r)
        ix1 = math.floor(x + r)
        iz0 = math.floor(z - r)
        iz1 = math.floor(z + r)
        top = 0
        for ix in range(ix0, ix1 + 1):
            for iz in range(iz0, iz1 + 1):
                h = self.surface_height_at(ix, iz)
                if h > top:
                    top = h
        return top

    def get_biome_safe(self, x: int, z: int) -> str:
        """获取群系，不触发生成。未加载返回 plains。"""
        cs = config.CHUNK_SIZE
        cx = x // cs
        cz = z // cs
        chunk = self.chunks.get((cx, cz))
        if chunk is None:
            return "plains"
        return chunk.get_biome(x - cx * cs, z - cz * cs)

    # ─── 刷怪点 / 路径生成 ──────────────────────────────────

    # ─── 纯噪声地形查询（不加载区块，游戏逻辑与 chunk LRU 脱钩） ───







    # ─── 刷怪点确定性涌现（粗格网） ──────────────────────────













    # ─── 道具生成（按区块） ──────────────────────────────────



    # ─── 世界宝箱 ──────────────────────────────────────────


    # ─── 天气 ──────────────────────────────────────────────




    # ─── 昼夜（纯表现：渲染变暗 + 雾距收紧，不影响索敌/侦察数值） ──





    # ─── 采集后清理 ────────────────────────────────────────

    def remove_prop(self, prop):
        """从全局列表中移除已采集的道具"""
        cell = (prop.x, prop.z)
        self._harvested_cells.add(cell)  # 持久化：区块重生成后不复活
        if cell in self.props_by_cell:
            del self.props_by_cell[cell]
        self.props.discard(cell)
        # 也从区块中移除
        cx = prop.x // config.CHUNK_SIZE
        cz = prop.z // config.CHUNK_SIZE
        if (cx, cz) in self.chunks:
            chunk = self.chunks[(cx, cz)]
            if prop in chunk.props:
                chunk.props.remove(prop)
                chunk.props_revision += 1  # 渲染道具缓存失效（7.6.1）
                self.props_render_revision += 1  # 全局道具绘制列表失效

    def remove_prop_at(self, x: int, z: int, persist_missing: bool = True) -> bool:
        """清除 (x, z) 的装饰物（建筑覆盖/方块放置用，不给采集产物）。

        persist_missing=True 时即使该格没有已加载道具也写入
        _harvested_cells：区块之后材料化时 _scatter_props_for_chunk 会
        跳过（传送带/电线/放置方块格靠它持久屏蔽）。塔格不需要——道具
        散布本身会跳过 _tower_cells，故 add_tower_cell 传 False，避免每次
        读档给上百个塔格塞进 harvested_cells。
        返回是否真的移除了一个已加载的道具。
        """
        prop = self.props_by_cell.get((x, z))
        if prop is None:
            if persist_missing:
                self._harvested_cells.add((x, z))
            return False
        self.remove_prop(prop)
        return True

    def add_surface_lowered_hook(self, hook) -> None:
        """注册"列顶被挖低"回调 hook(x, z, new_top)。

        仅供 Game 装配层把传送带/电线/非开采塔随地形下移；重复注册幂等。
        纯运行时监听，不进存档。
        """
        if hook not in self._surface_lowered_hooks:
            self._surface_lowered_hooks.append(hook)

    def _drop_props_to_surface(self, x: int, z: int, new_top: int,
                               chunk=None) -> None:
        """列顶被挖低后把该格道具落到新地表（树随地形下移，不悬空）。"""
        prop = self.props_by_cell.get((x, z))
        if prop is None:
            return
        prop.y = float(new_top + 1)
        if chunk is not None:
            chunk.props_revision += 1  # 道具网格重建
            self.props_render_revision += 1  # 全局道具绘制列表失效

    def __repr__(self):
        return (f"Universe(seed={self.seed}, infinite, "
                f"chunks={len(self.chunks)}, base=({self.base_x},{self.base_z}))")


# ─── 辅助：打印地形概览 ──────────────────────────────────────

def print_terrain_overview(universe: Universe):
    """在控制台打印地形概览（调试用）"""
    print(f"\n=== 宇宙概览 (种子: {universe.seed}) ===")
    print(f"无限地形, 区块大小: {config.CHUNK_SIZE}x{config.CHUNK_SIZE}")
    print(f"高度: {universe.height}, 基准温度: {universe.base_temperature:.1f}°C")
    print(f"大本营: ({universe.base_x}, {universe.base_z})")
    print(f"已加载区块: {len(universe.chunks)}")
    print(f"刷怪点: {len(universe.spawners)} 个（材料化）")
    for sid in sorted(universe.spawners.keys(),
                       key=lambda s: (
                           universe.spawners[s].x - universe.base_x) ** 2
                           + (universe.spawners[s].z - universe.base_z) ** 2):
        sp = universe.spawners[sid]
        d = math.hypot(sp.x - universe.base_x, sp.z - universe.base_z)
        path_info = ""
        if sid in universe.enemy_paths:
            path_info = f" 路径 {len(universe.enemy_paths[sid].points)} 格"
        print(f"  spawner[{sid}]: ({sp.x},{sp.z}) 距基地 {d:.1f} "
              f"biome={sp.biome}{path_info}")
    print(f"总道具数: {len(universe.props)}")
    print(f"世界宝箱: {len(universe.loot_pickups)}")


# 延迟导入（文件尾）：worldgen 顶部 `from sim.world import ...` 与本模块互引，
# 放末尾避免循环导入；本文件内一行委托在调用期引用 worldgen 全局名。
from sim.world import worldgen  # noqa: E402  (F401 未直接使用：模块级函数经 worldgen.X 访问)