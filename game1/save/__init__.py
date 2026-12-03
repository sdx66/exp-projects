"""save/ - 存档子系统包（Stage 1 起；7.3.7 纯层拆分完成）。

模块：
- errors.py：SaveError 类型化层级
- migrate.py：v1→v12 迁移链 + migrate_save
- serialize.py：serialize_game + _serialize_*（v12 分段，只读 duck-typed game）
- restore/：deserialize_into + _restore_*（纯 sim 依赖；7.5.3a 拆包
  common/world/research/towers/logistics/enemies/runtime，__init__ re-export）
- io.py：原子写/列表/删除/格式化 + SAVE_DIR（目录事实源）

对外 API（存查/删除/时间格式化）在此 re-export；加载编排在
app/loading.py（save/ 层不 import game/渲染/ui/app——依赖方向
sim ← app ← save）。
"""

from save.errors import (
    SaveError,
    SaveNotFound,
    SaveCorrupt,
    SaveVersionError,
    SaveMigrationError,
    SaveWriteError,
    SaveDeserializeError,
)
from save.io import (
    SAVE_DIR,
    ensure_save_dir,
    save_game,
    list_saves,
    delete_save,
    format_time,
)

__all__ = [
    "SAVE_DIR", "ensure_save_dir", "save_game", "list_saves", "delete_save",
    "format_time",
    "SaveError", "SaveNotFound", "SaveCorrupt", "SaveVersionError",
    "SaveMigrationError", "SaveWriteError", "SaveDeserializeError",
]