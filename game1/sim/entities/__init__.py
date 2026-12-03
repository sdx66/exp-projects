"""sim/entities/ - 游戏实体包（7.3.1 自 entities/ 迁入 sim/）。

原 entities.py 整体在 core.py；本模块兼容导出，`from sim.entities import X`
用法与旧 `from entities import X` 等价。Enemy/Tower 行为逻辑在
behaviors/（7.2.2 函数化）。属性代理基类 7.3.1 迁 app/、7.4.2 删除。
"""

from sim.entities.core import *  # noqa: history#F401,history#F403

# 显式补导出核心模块被下划线命名的内部符号（tests/其他模块直接引用）
from sim.entities.core import (  # noqa: history#F401
    _bucket_kind,
    _bucket_deposit,
    _bucket_withdraw,
    _segment_blocked,
    _seg_hits_cell,
)