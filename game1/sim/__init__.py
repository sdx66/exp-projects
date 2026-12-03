"""sim/ - 纯逻辑包（7.1 起）。

目标：可 C++ 移植的 sim 层。禁止 import raylib / renderer / render / ui /
ui_renderer / game / save（见 docs/architecture/README.md 依赖表）。

7.1 只落地 ResearchState（状态所有权试点），其余切片后续迁入。
"""