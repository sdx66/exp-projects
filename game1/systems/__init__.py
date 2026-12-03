"""systems/ - Game 业务服务包（Stage 3.1 → 7.2.6 显式化）。

7.2.6 系列完成：6 个服务全部移除 GameService 代理，改经 app/context.py
GameContext 构造注入（save_menu/panels/world_interaction/input/placement）
或显式依赖注入（waves 迁 sim/systems/）；systems/base.py（GameService
代理基类）已删除，依赖方向 services → 领域模块（不反向 import game.py）。
"""