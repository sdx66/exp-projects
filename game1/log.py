"""log.py - 统一日志设施（标准库 logging，无其他依赖）。

规则：
- 核心模块一律经 get_logger() 打日志，**不得直接 print**（CLI/工具输出除外，
  见 tests/test_no_print_in_core_modules.py 的允许表）。
- get_logger(name) → logging.getLogger("tower_defense." + name)。
- configure() 在 main 启动时调用一次；level 缺省读 config.LOG_LEVEL
  （"debug/info/warning/error"，默认 "warning"）；未 configure 时用
  NullHandler，库被导入不产生任何输出。
- configure 幂等：重复调用不重复加 handler（测试/重入安全）。
"""

import logging

_ROOT = logging.getLogger("tower_defense")
_ROOT.addHandler(logging.NullHandler())  # 未 configure 时静默
_ROOT.setLevel(logging.DEBUG)            # 过滤交给 handler/传播链

_configured = False

_LEVEL_NAMES = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}


def get_logger(name: str):
    """返回 tower_defense.<name> 命名空间的 logger。"""
    return logging.getLogger("tower_defense." + name)


def _resolve_level(level):
    if isinstance(level, bool):
        return logging.WARNING
    if isinstance(level, int):
        return level
    if isinstance(level, str):
        return _LEVEL_NAMES.get(level.strip().lower(), logging.WARNING)
    return logging.WARNING


def configure(level=None, stream=None):
    """配置根 logger（幂等）。缺省级别读 config.LOG_LEVEL。返回根 logger。"""
    global _configured
    if _configured:
        return _ROOT
    _configured = True
    if level is None:
        try:
            import config
            level = getattr(config, "LOG_LEVEL", "warning")
        except Exception:
            level = "warning"
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(
        fmt="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S"))
    _ROOT.addHandler(handler)
    _ROOT.setLevel(_resolve_level(level))
    return _ROOT