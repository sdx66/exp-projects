"""save/errors.py - 存档系统类型化错误层级（叶子模块，无任何依赖）。

load_game_result 返回的 error 均为本模块子类：
  - detail（str）进日志/异常消息；
  - user_message（str）可直接展示给玩家（存档菜单 save_menu_error）。
"""


class SaveError(Exception):
    """存档错误基类。detail 记日志，user_message 给玩家。"""

    user_message = "存档操作失败"

    def __init__(self, detail="", user_message=None):
        super().__init__(detail)
        if user_message is not None:
            self.user_message = user_message


class SaveNotFound(SaveError):
    """文件不存在（含读取 IO 失败）。"""

    user_message = "存档文件不存在"


class SaveCorrupt(SaveError):
    """JSON 损坏或顶层不是对象。"""

    user_message = "存档文件损坏"


class SaveVersionError(SaveError):
    """版本高于当前 SAVE_VERSION 且不允许尽力加载（allow_future=False）。"""

    user_message = "存档版本不受支持"


class SaveMigrationError(SaveError):
    """迁移链缺步或迁移后版本未前进。"""

    user_message = "存档版本迁移失败"


class SaveWriteError(SaveError):
    """写盘失败（原子写阶段异常；旧档已保留为 .bak）。"""

    user_message = "写入存档失败"


class SaveDeserializeError(SaveError):
    """JSON 合法但重建 Game 失败。"""

    user_message = "存档数据无法读取"