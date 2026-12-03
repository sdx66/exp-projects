"""sim/entities/behaviors/ - 实体行为模块（7.3.1 自 entities/behaviors 迁入）。

7.2.1–7.2.2 已把全部敌人/塔行为类函数化为模块级函数（首参 e/t = 实体）：
enemy_wave/enemy_pathing/enemy_physics/enemy_dig/enemy_combat/enemy_scout
+ tower_combat/tower_mining/tower_processing。本包不再含行为类定义；
base.py（属性代理基类）7.3.1 迁 app/entity_behavior.py，7.4.2 随管线类
显式化删除（render/ui 管线类直接持有 _entity/cam，不再代理）。
"""
