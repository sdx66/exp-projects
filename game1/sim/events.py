"""sim/events.py - sim→UI 事件类型（7.3.4 事件出站）。

StepResult.events 携带；Game.advance_sim 内同帧 drain（保持 toast/状态
时序，sim-contract §4）。dataclass 冻结、纯数据，不 import 任何游戏模块。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EnemyKilled:
    """敌人被击杀（弹道/环境致死）。reward 已在 sim 内入账（rewards.award_kill）。"""

    enemy_id: int
    reward: int


@dataclass(frozen=True)
class TowerDestroyed:
    """塔被摧毁（研究迁移/退款 + 塔格注销已在 sim 内完成）。"""

    tower_id: int


@dataclass(frozen=True)
class SpawnerActivated:
    """刷怪点激活（侦察完成/回巢上报）。Game 侧据此设置公告计时。"""

    spawner_id: int


@dataclass(frozen=True)
class BaseDestroyed:
    """大本营被摧毁（alive=False；Game 侧置 GAME_OVER）。"""

    pass


@dataclass(frozen=True)
class ResearchCompleted:
    """研究完成（7.5.1 事件完整化）。tower_id=0 为基地手研通道。

    与 ResearchNotice 配对：本事件是"事实"（ABI/未来消费方），提示文案在
    ResearchNotice 中。Game 当前只消费 ResearchNotice（toast）。
    """

    tech_id: str
    tower_id: int


@dataclass(frozen=True)
class ResearchNotice:
    """研究提示文案（7.5.1 事件完整化；Game 侧 toast）。

    来源：tick 完成提示（"科技研究完成：…"）、队列启动失败（"已移除并
    退款：…"）、取消/迁移/中断提示，以及外部调用（placement）产生的
    研究提示。用户动作类提示由调用方 flush 当场交付。
    """

    text: str