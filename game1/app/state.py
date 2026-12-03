"""app/state.py - 游戏状态枚举（7.3.8 自 game.py GameState 外移）。

game.py re-export 保持 `from game import GameState` 兼容（调用方/测试
不破）；app/loading、bootstrap 等装配层直接引用本模块，避免 import game
（依赖方向 sim ← app ← game）。
"""


class GameState:
    """游戏状态机"""
    MENU = "menu"
    PLAYING = "playing"
    TECH_PANEL = "tech_panel"
    SAVE_MENU = "save_menu"
    GAME_OVER = "game_over"