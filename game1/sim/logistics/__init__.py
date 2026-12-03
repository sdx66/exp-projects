"""sim/logistics/ - 物流包（7.3.3 自顶层 belts.py 迁入）。

- belts.py: 传送带/物品流转（Belt、update_belts 等）

公开 re-export：`from sim.logistics import X` 与旧 `from belts import X`
等价（sim-contract §3.1）；私有/半私有测试符号一并 re-export，与旧
`from belts import _xxx` 兼容。
"""

from sim.logistics.belts import (
    Belt,
    DXDZ,
    N,
    E,
    S,
    W,
    BRIDGE_LANES,
    update_belts,
    opposite,
    left,
    right,
    tower_deposit_from_belt,
    tower_export_candidates,
    tower_export_pick,
    tower_is_belt_input,
    tower_withdraw_for_belt,
    # 私有测试符号（tests 直接引用，与旧 `from belts import _xxx` 兼容）
    _advance_items,
    _belt_can_deposit_tower,
    _can_transfer_to,
    _do_transfer,
    _splitter_actual_out,
    _tower_to_belt,
    _transfer_belt_exits,
)

__all__ = [
    "Belt", "DXDZ", "N", "E", "S", "W", "BRIDGE_LANES", "update_belts",
    "opposite", "left", "right",
    "tower_deposit_from_belt", "tower_export_candidates", "tower_export_pick",
    "tower_is_belt_input", "tower_withdraw_for_belt",
    "_advance_items", "_belt_can_deposit_tower", "_can_transfer_to",
    "_do_transfer", "_splitter_actual_out", "_tower_to_belt", "_transfer_belt_exits",
]