"""save/restore/ - 存档反序列化恢复包（7.5.3a 拆包，原 save/restore.py）。

纯数据恢复：只依赖 sim.*（不 import game/renderer/ui/app）。骨架构造在
app/loading.py（需 game/camera/renderer）；本包提供 dict→对象恢复函数 +
deserialize_into(game, data, universe)（在已构造的 game 上恢复全部阶段，
app/loading.deserialize_game 调用）。

拆包布局（固定导入顺序 common → world → research → towers → logistics →
enemies → runtime，模块间无环）：
- common.py：_seg（v12 分段读取）+ _game_*（核心数值段访问器）
- world.py：路径/刷怪点坐标与 id 重编码/RNG/天气/地形编辑/变体/相机
- research.py：基地手研通道与 EntityStore 研究槽
- towers.py：塔数值/挂载/仓储/加工/电力/开采/研究 + 列表重建
- logistics.py：传送带/电线
- enemies.py：敌人/抛射体/掉落物
- runtime.py：编排（_restore_core_fields...deserialize_into）

本 __init__ 仅 re-export 全部原 save.restore 名字（形态不变，facade 与
app/loading 的 `from save.restore import ...` 原样工作）。
"""

from save.restore.common import (
    _seg, finite_number, _restore_rng, _restore_weather, _restore_camera,
    _game_money, _game_score, _game_wave, _game_game_time,
    _game_wave_delay, _game_wave_announcement_timer,
)
from save.restore.world import (
    _restore_paths, _restore_spawner_positions, _spawner_ids_need_reencode,
    _reencode_spawner_ids, _restore_terrain_edits, _restore_variants,
)
from save.restore.research import _restore_base_research, _restore_lane_from_dict
from save.restore.towers import (
    _restore_tower_stats, _restore_tower_weapons, _restore_tower_storage,
    _restore_tower_processing, _restore_tower_belt_export, _restore_tower_power,
    _restore_tower_mining, _restore_tower_research, _restore_towers,
)
from save.restore.logistics import _restore_belts, _restore_wires
from save.restore.enemies import (
    _resolve_enemy_path, _restore_enemy_stats, _restore_enemy_behavior,
    _restore_enemy_dig, _restore_enemies, _restore_projectiles, _restore_pickups,
)
from save.restore.runtime import (
    _restore_core_fields, _restore_spawner_runtimes,
    _restore_base_inventory_tech, _register_towers_and_restamp, _restore_entities,
    _reset_interaction_state, deserialize_into,
)

__all__ = [
    "_seg", "_game_money", "_game_score", "_game_wave", "_game_game_time",
    "_game_wave_delay", "_game_wave_announcement_timer",
    "_restore_paths", "_restore_spawner_positions", "_spawner_ids_need_reencode",
    "_reencode_spawner_ids", "_restore_rng", "_restore_weather",
    "_restore_terrain_edits", "_restore_variants", "_restore_camera",
    "_restore_tower_stats", "_restore_tower_weapons", "_restore_tower_storage",
    "_restore_tower_processing", "_restore_tower_belt_export",
    "_restore_tower_power", "_restore_tower_mining", "_restore_tower_research",
    "_restore_towers", "_restore_base_research", "_restore_belts",
    "_restore_wires", "_resolve_enemy_path", "_restore_enemy_stats",
    "_restore_enemy_behavior", "_restore_enemy_dig", "_restore_enemies",
    "_restore_projectiles", "_restore_pickups", "_restore_core_fields",
    "_restore_spawner_runtimes", "_restore_base_inventory_tech",
    "_register_towers_and_restamp", "_restore_entities",
    "_restore_lane_from_dict", "_reset_interaction_state", "deserialize_into",
]