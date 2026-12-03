"""save/restore/common.py - 读档共用小件（7.5.3a 拆包）。

_seg（v12 分段读取，双路兼容旧顶层字段回退）、_game_*（核心数值段访问器，
带 JSON 类型兜底）、环境态恢复（RNG/天气/相机）与 finite_number（跨模块
数值校验）。纯数据层：只依赖 config/math，不 import game/渲染/ui。
"""

from __future__ import annotations

import math

import config

__all__ = [
    "_seg", "finite_number", "_restore_rng", "_restore_weather",
    "_restore_camera",
    "_game_money", "_game_score", "_game_wave", "_game_game_time",
    "_game_wave_delay", "_game_wave_announcement_timer",
]


def _seg(data, name):
    """v12 分段读取（双路兼容：v12 分段优先，旧顶层字段回退）。

    迁移 v11→v12 后 data 恒为分段结构；本 helper 同时容忍未迁移/旧结构
    （测试构造的旧形状），避免读档路径对结构形态敏感。
    """
    v12 = {
        "paths": ("world", "paths"),
        "variants": ("world", "variants"),
        "world": ("world", "state"),
        "camera": ("camera",),
        "spawners": ("waves", "spawners"),
        "game": ("player", "waves", "sim", "ui"),  # 旧 game 段已拆分
        "base": ("sim", "base"),
        "inventory": ("player", "inventory"),
        "tech": ("research",),
        "towers": ("entities", "towers"),
        "belts": ("entities", "belts"),
        "wires": ("entities", "wires"),
        "enemies": ("entities", "enemies"),
        "projectiles": ("entities", "projectiles"),
        "pickups": ("entities", "pickups"),
    }
    if name == "game":
        # 旧 game 段拆为多段，逐项经访问器取（不在此合成 dict）
        return None
    path = v12.get(name)
    if path:
        cur = data
        for key in path:
            if not isinstance(cur, dict):
                cur = None
                break
            cur = cur.get(key)
        if cur is not None:
            return cur
    return data.get(name)  # 旧顶层回退（含"分段键缺失"的半旧结构）


def _seg_dict(data, name):
    """_seg 的 dict-only 版本：段类型错（数字/字符串）时按缺失处理。"""
    seg = _seg(data, name)
    return seg if isinstance(seg, dict) else {}


def finite_number(v) -> bool:
    """是否为有限数值（JSON 可带 NaN/Infinity；bool 不算数值）。

    跨模块公共小件：world.py 的路径/变体校验与 common 的天气/相机
    恢复共用同一口径。
    """
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)
    except (OverflowError, ValueError):
        return False


def _restore_number(value, default, *, integer=False):
    """JSON 数值兜底：非数值/bool/非有限 → default，避免坏档写进数值字段。

    读档路径此前只 `.get()`：存档里一个 "x"/None 会以 error=None 载入，随后
    在 `game_time += dt`、`money < cost`、`intensity < 0` 等消费点抛未捕获
    TypeError 崩掉主循环（history#R36-restore-type）。返回 int/float 与字段
    既有类型一致（money/wave/score 为 int，计时为 float）。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        if not math.isfinite(value):
            return default
    except (OverflowError, ValueError):
        return default
    return int(value) if integer else float(value)


def _game_money(data):
    return _restore_number(
        _seg_dict(data, "player").get("money"),
        config.STARTING_MONEY, integer=True)


def _game_score(data):
    return _restore_number(
        _seg_dict(data, "player").get("score", 0), 0, integer=True)


def _game_wave(data):
    return _restore_number(
        _seg_dict(data, "waves").get("wave", 1), 1, integer=True)


def _game_game_time(data):
    return _restore_number(
        _seg_dict(data, "sim").get("game_time", 0.0), 0.0)


def _game_wave_delay(data):
    return _restore_number(
        _seg_dict(data, "waves").get("wave_delay", 3.0), 3.0)


def _game_wave_announcement_timer(data):
    return _restore_number(
        _seg_dict(data, "ui").get("wave_announcement_timer", 0.0), 0.0)


def _restore_rng(universe, rng_state_data):
    """恢复 random.Random 内部状态。失败则保持重生成的 RNG。"""
    if not isinstance(rng_state_data, (list, tuple)) or len(rng_state_data) < 3:
        return
    try:
        state = (rng_state_data[0], tuple(rng_state_data[1]), rng_state_data[2])
        universe.rng.setstate(state)
    except (ValueError, TypeError):
        pass  # 状态不合法，保持重生成的 RNG


def _restore_weather(universe, weather_data):
    w = universe.weather
    if not isinstance(weather_data, dict):
        return
    # 逐字段类型守卫：坏档里的字符串/NaN 直接赋给 intensity 会让下一帧天气
    # 结算（`intensity < 0.05` 等）抛 TypeError 崩主循环（history#R36-restore-type）。
    for name in ("is_raining", "is_snowing"):
        value = weather_data.get(name, getattr(w, name))
        if isinstance(value, bool):
            setattr(w, name, value)
    for name in ("intensity", "wind_direction", "wind_strength"):
        value = weather_data.get(name, getattr(w, name))
        if finite_number(value):
            setattr(w, name, float(value))
    w.intensity = max(0.0, min(1.0, w.intensity))
    w.wind_strength = max(0.0, w.wind_strength)
    # history#R5 缓动字段为瞬态：读档后以存档状态为当前值继续（目标=当前，无跳变；
    # 下一次 60s 掷骰再写新目标）
    w.intensity_target = w.intensity
    w.flags_target = None
    w.wind_dir_target = w.wind_direction
    w.wind_str_target = w.wind_strength


def _restore_camera(cam, cam_data):
    """恢复相机状态。缺失/非法字段保持默认，*_target 设为当前值避免平滑过渡。"""
    if not isinstance(cam_data, dict):
        return
    # 模式允许任意字符串（历史存档/测试用 "free" 等自定义态）；非字符串忽略。
    mode = cam_data.get("mode")
    if isinstance(mode, str):
        cam.mode = mode
    for name in ("target", "pos_2d"):
        value = cam_data.get(name, getattr(cam, name))
        if (isinstance(value, (list, tuple)) and len(value) == 3
                and all(finite_number(v) for v in value)):
            setattr(cam, name, tuple(value))
    distance = cam_data.get("distance", cam.distance)
    if finite_number(distance):
        cam.distance = max(config.CAMERA_DISTANCE_MIN,
                           min(config.CAMERA_DISTANCE_MAX, float(distance)))
    altitude = cam_data.get("altitude", cam.altitude)
    if finite_number(altitude):
        cam.altitude = max(config.CAMERA_ALTITUDE_MIN,
                           min(config.CAMERA_ALTITUDE_MAX, float(altitude)))
    azimuth = cam_data.get("azimuth", cam.azimuth)
    if finite_number(azimuth):
        cam.azimuth = float(azimuth)
    cam.distance_target = cam.distance
    cam.altitude_target = cam.altitude
    cam.azimuth_target = cam.azimuth
    zoom_2d = cam_data.get("zoom_2d", cam.zoom_2d)
    if finite_number(zoom_2d):
        cam.zoom_2d = max(config.CAMERA_2D_ZOOM_MIN,
                          min(config.CAMERA_2D_ZOOM_MAX, float(zoom_2d)))
    cam.zoom_2d_target = cam.zoom_2d
