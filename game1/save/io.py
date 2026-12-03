"""save/io.py - 存档 IO（原子写/列表/删除/时间格式化；7.3.7 自旧存档 facade 迁入）。

不 import game（序列化经 save.serialize 只读 duck-typed game；加载编排
在 app/loading.py）。对外经 save/__init__ 暴露（facade 7.5.3 删）。
"""

from __future__ import annotations

import json
import math
import os
import time

from log import get_logger
from save.errors import SaveWriteError
from save.serialize import serialize_game

log = get_logger("save.io")

# 存档目录 = <项目根>/saves/（与 tower_defense/ 同级）
# 本文件在 tower_defense/save/io.py → dirname×2 = tower_defense → dirname = 项目根
_HERE = os.path.dirname(os.path.abspath(__file__))        # .../tower_defense/save
_TD = os.path.dirname(_HERE)                              # .../tower_defense
_PROJECT_ROOT = os.path.dirname(_TD)                      # 项目根
SAVE_DIR = os.path.join(_PROJECT_ROOT, "saves")

# 存档列表显示时间的合法上限（2100-01-01）：超过即视为损坏/伪造值。
# 下限用 >0（time 0 = 1970，列表里显示 "?" 也可接受，但不该被当作有效值）。
MAX_TIMESTAMP = 4102444800.0


def ensure_save_dir() -> str:
    """确保存档目录存在，返回绝对路径。"""
    os.makedirs(SAVE_DIR, exist_ok=True)
    return SAVE_DIR


def _auto_name(seed) -> str:
    ts = time.strftime("%Y%m%d_%H%M%S")
    return f"save_{ts}_{seed}.json"


def save_game(game, name=None) -> str:
    """保存游戏到 JSON（原子写：tmp + fsync + os.replace；旧档先转 .bak）。

    序列化在内存完成（失败不碰磁盘）；写盘失败抛 SaveWriteError 并清理
    tmp 残留，此时旧档（若有）已保留为 `<name>.bak`，load_game_result
    会在主档缺失/损坏时自动回退。返回文件绝对路径。
    """
    try:
        ensure_save_dir()
    except OSError as e:
        # SAVE_DIR 路径为文件/无权限等不可创建时，抛文档化类型而非裸 OSError
        raise SaveWriteError(f"存档目录不可用: {SAVE_DIR} ({e})") from e
    data = serialize_game(game)
    if name is None:
        name = _auto_name(game.universe.seed)
    elif not name.endswith(".json"):
        name += ".json"
    path = os.path.join(SAVE_DIR, name)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(path):
            os.replace(path, path + ".bak")
        os.replace(tmp, path)
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise SaveWriteError(
            f"写入存档失败: {path} ({type(e).__name__}: {e})") from e
    size = os.path.getsize(path)
    log.info("[存档] 已保存: %s (%.1f KB)", name, size / 1024.0)
    return path


def _read_wave(data) -> int:
    """从存档 dict 读取当前波次（history#R3D-02）。

    v12 起波次在 data['waves']['wave']；旧 v11 存档可能在 data['game']['wave']。
    两段都需为 dict 才取值，否则跳过；两级都缺/非字典回落 0。
    """
    for section in ("waves", "game"):
        seg = data.get(section)
        if isinstance(seg, dict):
            wave = seg.get("wave", 0)
            if isinstance(wave, (int, float)) and not isinstance(wave, bool):
                return wave
    return 0


def list_saves() -> list:
    """列出所有存档，按修改时间倒序。每项含 name/path/wave/seed/created_at/size。"""
    try:
        ensure_save_dir()
    except OSError as e:
        raise SaveWriteError(f"存档目录不可用: {SAVE_DIR} ({e})") from e
    results = []
    for fname in os.listdir(SAVE_DIR):
        if not fname.endswith(".json"):
            continue
        fpath = os.path.join(SAVE_DIR, fname)
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("存档内容不是对象")
            # 波次读取（history#R3D-02）：v12 分段存档已删除顶层 'game' 键，
            # 波次在 data['waves']['wave']（serialize_game 写入；migrate_v11_to_v12
            # 迁移）；旧 v11 存档仍可能在顶层 game.wave。两级都按 isinstance
            # 短路：段非字典（含 None）时直接跳过，避免链式 .get 抛
            # AttributeError（history#BUG-069）。缺键/两级都缺回落默认 0。
            wave = _read_wave(data)
            seed = data.get("seed", 0)
            # history#R1-A3：created_at 非数值（如字符串）时不得入库——与浮点并存时
            # 下方 sort 混合比较 TypeError；单存档时 format_time→time.localtime(str)
            # 也 TypeError → 入口浏览器/history#F8 菜单崩溃。非数值回落文件 mtime。
            created_at = data.get("created_at", None)
            # history#R1-A3 只挡了非数值（str 等），但 JSON 允许 Infinity/NaN
            # 与超大数：time.localtime 对它们抛 OverflowError/ValueError/OSError
            # （history#R18-io-fmt），而 format_time 在入口页/存档菜单的绘制
            # 路径上 → 一个坏档就能崩整个浏览器。这里连同"非有限/越界"一起兜底。
            # 超大整数（JSON 里 400 位数字）会让 math.isfinite 抛 OverflowError，
            # 同样视为无效。
            try:
                ts_ok = (isinstance(created_at, (int, float))
                         and not isinstance(created_at, bool)
                         and math.isfinite(created_at)
                         and 0 < created_at < MAX_TIMESTAMP)
            except (OverflowError, TypeError):
                ts_ok = False
            if not ts_ok:
                created_at = None
        except (json.JSONDecodeError, OSError, KeyError, ValueError, TypeError):
            wave = 0
            seed = 0
            created_at = None
        # history#R2-history#F1：stat 阶段（getsize/getmtime）与坏 JSON 同容错——open 读到
        # 内容与下方 stat 之间文件被外部删除/锁（外部清理、杀毒扫描）即抛
        # 未捕获 OSError，沿 _open_save_menu/SeedScreen 冒泡崩整个存档浏览器。
        # 同函数对坏 JSON/非 dict 存档都有"跳过坏文件"容错，唯独 stat 漏保护。
        try:
            if created_at is None:
                created_at = os.path.getmtime(fpath)
            size = os.path.getsize(fpath)
        except OSError:
            continue  # 文件刚被外部删除/锁住：跳过该项，不崩浏览器
        results.append({
            "name": fname,
            "path": fpath,
            "wave": wave,
            "seed": seed,
            "created_at": created_at,
            "size": size,
        })
    results.sort(key=lambda x: x["created_at"], reverse=True)
    return results


def delete_save(path) -> bool:
    """删除存档文件。返回是否成功。"""
    try:
        os.remove(path)
        return True
    except OSError as e:
        log.warning("删除失败: %s (%s)", path, e)
        return False


def format_time(ts: float) -> str:
    """时间戳 → 人类可读（存档列表显示用）。

    兜底为全函数：绘制路径不能因坏档里的非有限/越界 created_at 抛
    OverflowError/ValueError/OSError（history#R18-io-fmt）。
    """
    if not ts:
        return "?"
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(ts))
    except (OverflowError, OSError, ValueError, TypeError):
        return "?"