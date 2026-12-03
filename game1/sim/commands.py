"""sim/commands.py - sim 域命令定义（7.5.2a，sim-contract §4.1）。

sim 域命令 = 可进 `Simulation.step(commands=())` 在 tick 起点消费的命令
（研究通道）。数据形状：frozen dataclass，payload 全显式、可 JSON 往返
（`asdict → json.dumps(sort_keys=True) → json.loads → 重建` 逐字节等值）；
实体标识一律用稳定 ID——`tower_id=0` 固定为基地手研通道（`BASE_LANE_ID`）。

app 域命令（UI 触发、世界/面板变更）见 app/commands.py，与 sim 域分离：
app 命令在 input 当帧同步执行，永不同步到 step。
"""

from __future__ import annotations

from dataclasses import dataclass, field

BASE_LANE_ID = 0  # 基地手研通道（tower_id=0 恒指基地）


@dataclass(frozen=True)
class ResearchTech:
    """请求把 tech_id 排入通道：

    - tower_id=BASE_LANE_ID（0）→ 基地手研（station=false 恒走基地；
      station=true 时由服务自动选最优研究塔，与 UI 准入同源）；
    - tower_id>0 → 显式研究塔（按稳定 entity_id 解析，查不到即失败，
      与"塔已不在场"行为一致）。
    """

    tech_id: str
    tower_id: int = BASE_LANE_ID


@dataclass(frozen=True)
class CancelResearch:
    """取消研究（全额退款）：tech_id 给定 → 取消该科技（在研/排队均可）；
    否则按 tower_id 取消该通道当前在研项（0=基地手研）。"""

    tech_id: str | None = None
    tower_id: int | None = None


@dataclass(frozen=True)
class CommandResult:
    """命令执行结果：ok 取 handler 真值；messages 为本次 dispatch 产生的
    提示文案（研究 notices，当场交付；tick 内产生的走事件路径不重叠）。"""

    ok: bool
    messages: tuple = field(default_factory=tuple)