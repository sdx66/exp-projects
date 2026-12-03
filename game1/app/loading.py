"""app/loading.py - 游戏加载编排（7.3.7 自旧存档 facade 迁入）。

负责 Game/Camera/Renderer 骨架构造与 deserialize/load 组装（本模块
import game/camera/renderer——save/ 层禁止，构成依赖方向
sim ← app ← save 的关键衔接）。恢复函数在 save/restore.py。
"""

from __future__ import annotations

import json
import math
import os
import dataclasses

import config
import gamedata
from log import get_logger
from save.errors import (
    SaveError, SaveNotFound, SaveCorrupt, SaveVersionError,
    SaveMigrationError, SaveWriteError, SaveDeserializeError,
)
from save.restore import (
    _seg,
    deserialize_into,
    _restore_paths,
    _restore_spawner_positions,
    _restore_terrain_edits,
    _restore_weather,
    _restore_rng,
    _restore_camera,
    _restore_variants,
    _spawner_ids_need_reencode,
    _reencode_spawner_ids,
)
from save.migrate import migrate_save, _remap_spawner_ids_v2_to_v3

log = get_logger("app.loading")


def _build_game_skeleton(data):
    """重建世界/相机/渲染器/Game 骨架，并补材料化刷怪点、恢复路径与变体。

    返回 (universe, camera, renderer, game)。
    """
    from sim.world import Universe
    from camera import Camera
    from renderer import Renderer
    from game import Game

    # 1) 种子 → 重生成 Universe（确定性）
    seed = data.get("seed", config.DEFAULT_SEED)
    universe = Universe(seed)

    # 1.5) v2→v3 迁移：按距离排名重映射刷怪点 id
    if data.get("_v2_to_v3", False):
        _remap_spawner_ids_v2_to_v3(data, universe)

    # 2) 路径覆盖（自包含；旧存档无 paths 段则沿用重生成路径）
    _restore_paths(universe, _seg(data, "paths"))

    # 3) 世界状态恢复（v12：world.state）
    world_data = _seg(data, "world") or {}
    if not isinstance(world_data, dict):
        world_data = {}
    harvested = world_data.get("harvested_cells", [])
    if not isinstance(harvested, (list, tuple)):
        harvested = []
    universe.restore_harvested_cells(harvested)
    _restore_terrain_edits(universe, world_data)
    _restore_weather(universe, world_data.get("weather"))
    # weather_timer 是纯数值：坏档里的字符串会让下一帧天气推进 TypeError。
    wt = world_data.get("weather_timer", 0.0)
    universe.weather_timer = (
        float(wt) if isinstance(wt, (int, float)) and not isinstance(wt, bool)
        and math.isfinite(wt) else 0.0)
    _restore_rng(universe, world_data.get("rng_state"))

    # 4) 相机
    camera = Camera(universe)
    _restore_camera(camera, _seg(data, "camera"))

    # 5) 渲染器
    renderer = Renderer()
    renderer.init_3d()

    # 6) 游戏对象（默认状态构造）
    game = Game(universe, camera, renderer)

    # 6.5) 补材料化存档记录过的刷怪点，并恢复其路径。
    #      Game.__init__ → _init_spawners → _materialize_base_spawners 会清空
    #      universe.spawners / enemy_paths，因此必须在 Game 构造之后执行，
    #      否则远处 dormant 刷怪点的 id 不在 universe.spawners 中，
    #      _rebuild_spawner_hash 会 KeyError。
    spawners_data = _seg(data, "spawners") or []
    _restore_spawner_positions(universe, spawners_data)
    _restore_paths(universe, _seg(data, "paths"))
    _restore_variants(game, _seg(data, "variants"))

    return universe, camera, renderer, game


def _prewarm_scouting_grids(game):
    """读档期预构建 scouting/active 刷怪点的走廊网格（~40ms/个）。

    只为缺失变体的组合填 _grid_cache（纯地形函数），把首次帧的网格构建
    移到加载阶段；之后侦察期增量构建只跑分帧 A*，不再有 40–60ms 卡顿。
    新游戏/新发现刷怪点没有预构建，仍由侦察期 pump 承担（P2b 可再分帧）。
    """
    # 网格构建与占用/时序无关（纯地形/种子函数），无论增量构建是否开启
    # 都在读档期预构建，减少首次出兵同步构建的耗时；不改变任何路径结果。
    pf = getattr(game, "pathfinder", None)
    spawners = getattr(game, "spawners", None)
    if pf is None or not spawners:
        return
    for rt in spawners.values():
        if rt.mode not in ("active", "scouting"):
            continue
        # 只预构建该点实际会出兵的敌人类型；类型尚未分配（空）时退回全表。
        # 按全表预构建会给永不出兵的类型白付 ~40ms/张（history#R14-prewarm）。
        types = tuple(getattr(rt, "enemy_types", ()) or ()) or tuple(
            sorted(gamedata.ENEMY_PERSONALITIES))
        for type_name in sorted(types):
            if pf.variants_ready(rt.spawner_id, type_name):
                continue
            # 网格缓存有上限：预构建超过容量会 FIFO 顶掉先建好的网格，
            # 加载期成本照付、先激活的点仍要重建。到上限即停。
            if pf.prewarm_capacity_left() <= 0:
                return
            try:
                pf.prewarm_grid(rt.spawner_id, type_name)
            except Exception:
                pass


def deserialize_game(data: dict):
    """从存档 dict 重建完整 Game 对象。全程 .get() 兜底。失败抛异常由 load_game 捕获。"""
    # 1)~6.5) 世界/相机/渲染器/Game 骨架 + 刷怪点材料化与路径/变体恢复
    universe, _camera, _renderer, game = _build_game_skeleton(data)
    # 7)~12) 核心字段 / 刷怪点运行时 / 大本营背包科技 / 实体 / 交互态
    game = deserialize_into(game, data, universe)
    # 13) 读档期预构建侦察中/已激活刷怪点的走廊网格（移出游戏帧）
    _prewarm_scouting_grids(game)
    return game


@dataclasses.dataclass
class LoadResult:
    """load_game_result 的结果。game 为 None 时 error 为具体 SaveError 子类；
    recovered_from_bak=True 表示主档失败后已从 <path>.bak 恢复。"""

    game: "Game | None"
    error: "SaveError | None"
    recovered_from_bak: bool = False


def _load_impl(path):
    """单文件加载（不尝试 .bak）。返回 (game, error|None)，不抛。"""
    if not os.path.isfile(path):
        return None, SaveNotFound(f"文件不存在: {path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        return None, SaveCorrupt(f"JSON 损坏: {path} ({e})")
    except OSError as e:
        return None, SaveNotFound(f"读取失败: {path} ({e})")
    # 合法 JSON 但不是对象（数组/字符串等）：按契约报错返回，
    # 避免 data.get() 抛未捕获 AttributeError
    if not isinstance(data, dict):
        return None, SaveCorrupt(f"存档内容不是对象: {path}")
    try:
        data = migrate_save(data)
    except (SaveVersionError, SaveMigrationError) as e:
        return None, e
    except Exception as e:
        # 迁移链只对旧版本存档运行，且内部大量按 list/dict 形状迭代；坏档
        # （合法 JSON 但段类型错）会抛 TypeError/AttributeError 等裸异常。
        # 契约：load_game_result 永不抛，加载失败一律走 SaveError
        # （history#R18-load-migrate，此前会崩入口页/存档菜单/--load）。
        return None, SaveCorrupt(
            f"存档结构损坏（迁移失败）: {path} ({type(e).__name__}: {e})")
    try:
        # history#BUG-098 存档兼容：刷怪点 id 编码变更后，旧档 id 需重映射为新编码，
        # 否则 restore_spawner_positions 会因 id 不符丢弃刷怪点。
        # history#F4a-save2-01：migrate_save 已把顶层 spawners 移入 waves，
        # 故这里改由 save/restore/world.py 的容器感知访问器（waves.spawners /
        # world.paths / entities.enemies）读写——旧 base-65536 id 才真正能被
        # 重编码回当前定宽编码（tests/test_spawner_id_reencode.py 覆盖）。
        if _spawner_ids_need_reencode(data):
            _reencode_spawner_ids(data)
        game = deserialize_game(data)
    except Exception as e:
        return None, SaveDeserializeError(
            f"反序列化失败: {path} ({type(e).__name__}: {e})")
    return game, None


def load_game_result(path):
    """加载存档，返回 LoadResult(game, error, recovered_from_bak)。

    - 成功：error=None。
    - 主档缺失或损坏但存在 <path>.bak（原子写阶段主档被写盘中断截断）：
      从备份恢复，recovered_from_bak=True，error=None。
    - 其余失败：error 为具体 SaveError 子类（SaveNotFound/SaveCorrupt/
      SaveVersionError/SaveMigrationError/SaveDeserializeError）。
    """
    game, err = _load_impl(path)
    if game is not None or err is None:
        return LoadResult(game, err, False)
    if isinstance(err, (SaveNotFound, SaveCorrupt)):
        bak = path + ".bak"
        if os.path.isfile(bak):
            g2, err2 = _load_impl(bak)
            if g2 is not None:
                log.warning("主档 %s 读取失败（%s），已从备份 %s 恢复",
                            os.path.basename(path), err,
                            os.path.basename(bak))
                return LoadResult(g2, None, True)
    return LoadResult(None, err, False)


def load_game(path) -> "Game | None":
    """从 JSON 加载游戏。失败返回 None（类型化细节经 load_game_result 获取）。"""
    res = load_game_result(path)
    if res.error is not None:
        log.info("[存档] 加载失败: %s (%s)", path, res.error)
        return None
    return res.game