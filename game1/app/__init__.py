"""app/ - 装配/上下文层（7.2.6 起）。

入口侧组合根（Game/主循环装配）与显式服务上下文。app 位于依赖树顶层：
可引用基础模块与 systems/sim（经惰性 import），不被 game/渲染/render/ui
反向引用。
"""