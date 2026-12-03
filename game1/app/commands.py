"""app/commands.py - AppCommandBus + app 域命令（7.5.2a ABI，sim-contract §4.1）。

app 域命令 = input/UI 触发的**全部状态变更动作**（世界/放置/交互/面板/研究），
经 `ctx.commands.dispatch(cmd)`（唯一写入口）在 input 当帧**同步执行**；
与 sim 域命令（研究，可进 `Simulation.step(commands=())`）分离——
**app 命令永不同步到 step**（科技面板伪暂停态下排队会永不执行）。

- 命令 dataclass：frozen；payload 携带解析后的实体标识（cell / tower_id /
  entity_id / direction / count），**不含屏幕坐标**（raycast/命中测试留在
  input/UI 只读）；
- handler 只调原服务方法（"显式参数可选 + None 回退旧行为"，命令路径必须
  传全 payload，不读鼠标）；world/panel handler 随 7.5.2b–2d 注册；
- 研究命令转发 SimCommandBus，本次 dispatch 产生的提示**当场** toast
  （tick 内产生的仍由 Game._drain_events 消费，两条路径不重叠）；
- 命令日志：`_log_buffer` 环形 4096（seq/name/payload，内存态），
  `AdvanceDig` 不记录；`dump_log()` 导出（C++ 回放输入参考，不做磁盘 IO）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import gamedata

from sim.commands import CancelResearch, CommandResult, ResearchTech
from sim.systems.command_bus import SimCommandBus
from sim.entities import TOWER_TYPES
from items import WEAPON_TYPES


# ─── app 域命令（ABI，7.5.2a 定稿；handler 随 7.5.2b–2d 注册） ─────────
# payload 一律 JSON 可往返（str/int/float/None / tuple→asdict 变 list）；
# 类型标识用稳定字符串名（handler 侧解析为游戏对象，命令路径不读鼠标）。

@dataclass(frozen=True)
class PlaceTower:
    """放塔（普通/武器/开采/研究）。tower_type 为塔型稳定名。"""
    tower_type: str
    x: int
    z: int
    y: object = None
    footprint: object = None


@dataclass(frozen=True)
class PlaceWeaponTower:
    """放武器塔。weapon 为武器稳定名。"""
    weapon: str
    x: int
    z: int


@dataclass(frozen=True)
class UpgradeTower:
    x: int
    z: int


@dataclass(frozen=True)
class DismantleAt:
    """拆除（保持现有顺序：带 → 线 → 塔）。"""
    x: int
    z: int


@dataclass(frozen=True)
class UnmountWeapon:
    """收起武器。"""
    x: int
    z: int


@dataclass(frozen=True)
class PlaceBelt:
    """放传送带。belt_type 为带型稳定名。"""
    belt_type: str
    x: int
    z: int
    direction: int


@dataclass(frozen=True)
class RotateBelt:
    x: int
    z: int


@dataclass(frozen=True)
class PlacePowerBuilding:
    power_type: str
    x: int
    z: int


@dataclass(frozen=True)
class PlaceWire:
    """放置一格电线（电力模式点击）。

    from_*/to_* 为线段起止格：当前发送方（systems/input.py）恒 from==to（单格
    放置），handler 以 from_* 为放置锚点（R3B-06：避免 from_* 成永被忽略的死
    字段）；to_* 保留为线段终点契约，供将来多格拉线扩展（届时 from_*→to_* 逐
    格放置）。语义占位，非 ABI 预留借口。
    """
    from_x: int
    from_z: int
    to_x: int
    to_z: int


@dataclass(frozen=True)
class PlaceBlock:
    block_name: str
    x: int
    y: int
    z: int


@dataclass(frozen=True)
class HarvestProp:
    x: int
    z: int


@dataclass(frozen=True)
class Pickup:
    """拾取掉落物。payload 携带实体 ID（stable），不用鼠标位置。"""
    entity_id: int


@dataclass(frozen=True)
class AdvanceDig:
    """挖掘推进（按住语义）：连续帧 dispatch，`record=False` 不入命令日志。"""

    dt: float
    _no_command_log: bool = True


@dataclass(frozen=True)
class StorageAction:
    tower_id: int
    action: str          # deposit / withdraw / belt_export
    kind: object = None
    name: object = None
    count: int = 0


@dataclass(frozen=True)
class ProcessingAction:
    tower_id: int
    action: str          # select_recipe / deposit / withdraw
    kind: object = None
    name: object = None
    count: int = 0


@dataclass(frozen=True)
class CraftAction:
    action_type: str     # process / weapon / tool
    target: object


# ─── AppCommandBus ───────────────────────────────────────────────────

class AppCommandBus:
    """app 命令总线：input/UI 变更动作的唯一写入口（同步 dispatch）。

    构造注入 ctx（research/actions.services 惰性可达）；handler 注册表
    按命令类型路由。7.5.2a 注册研究命令；world/panel 命令随 7.5.2b–2d。
    """

    _LOG_MAX = 4096

    def __init__(self, ctx):
        self.ctx = ctx
        self._sim_bus = SimCommandBus(ctx.research)
        self._handlers = {
            ResearchTech: self._on_research_tech,
            CancelResearch: self._on_cancel_research,
            # ── 世界/放置命令（7.5.2b） ──
            PlaceTower: self._on_place_tower,
            PlaceWeaponTower: self._on_place_weapon_tower,
            UpgradeTower: self._on_upgrade_tower,
            DismantleAt: self._on_dismantle_at,
            UnmountWeapon: self._on_unmount_weapon,
            PlaceBelt: self._on_place_belt,
            RotateBelt: self._on_rotate_belt,
            PlacePowerBuilding: self._on_place_power_building,
            PlaceWire: self._on_place_wire,
            # ── 世界交互命令（7.5.2c） ──
            PlaceBlock: self._on_place_block,
            HarvestProp: self._on_harvest_prop,
            Pickup: self._on_pickup,
            AdvanceDig: self._on_advance_dig,
            # ── 面板命令（7.5.2d） ──
            StorageAction: self._on_storage_action,
            ProcessingAction: self._on_processing_action,
            CraftAction: self._on_craft_action,
        }
        self._log_buffer: list = []
        self._seq: int = 0

    # ── 唯一写入口 ───────────────────────────────────────────
    def dispatch(self, cmd) -> CommandResult:
        """同步执行命令并返回结果；研究提示当场 toast（不落事件队列）。"""
        handler = self._handlers.get(type(cmd))
        result = handler(cmd) if handler is not None \
            else CommandResult(False, ())
        for message in result.messages:
            self.ctx.actions.toast(message)   # 当场交付（UI dispatch 提示）
        self._log(cmd)
        return result

    # ── 研究命令（7.5.2a） ───────────────────────────────────
    def _on_research_tech(self, cmd):
        return self._sim_bus.dispatch(cmd)

    def _on_cancel_research(self, cmd):
        return self._sim_bus.dispatch(cmd)

    # ── 世界/放置命令（7.5.2b：cell 由 input 解析入 payload；handler 只传已解析值） ──

    def _on_place_tower(self, cmd):
        tt = TOWER_TYPES.get(cmd.tower_type)
        if tt is None:
            return CommandResult(False, ())
        ok = self.ctx.placement._try_place_tower(
            cell=(cmd.x, cmd.z), tower_type=tt,
            footprint=cmd.footprint, stand_y=cmd.y)
        return CommandResult(bool(ok), ())

    def _on_place_weapon_tower(self, cmd):
        wd = WEAPON_TYPES.get(cmd.weapon)
        if wd is None:
            return CommandResult(False, ())
        ok = self.ctx.placement._try_place_weapon_tower(
            cell=(cmd.x, cmd.z), weapon=wd)
        return CommandResult(bool(ok), ())

    def _on_upgrade_tower(self, cmd):
        ok = self.ctx.placement._try_upgrade_tower(cell=(cmd.x, cmd.z))
        return CommandResult(bool(ok), ())

    def _on_dismantle_at(self, cmd):
        ok = self.ctx.placement._try_dismantle_tower(cell=(cmd.x, cmd.z))
        return CommandResult(bool(ok), ())

    def _on_unmount_weapon(self, cmd):
        ok = self.ctx.placement._try_unmount_weapon_tower(cell=(cmd.x, cmd.z))
        return CommandResult(bool(ok), ())

    def _on_place_belt(self, cmd):
        ok = self.ctx.placement._try_place_belt(
            cell=(cmd.x, cmd.z), belt_type=cmd.belt_type,
            direction=cmd.direction)
        return CommandResult(bool(ok), ())

    def _on_rotate_belt(self, cmd):
        ok = self.ctx.placement._try_rotate_belt(cell=(cmd.x, cmd.z))
        return CommandResult(bool(ok), ())

    def _on_place_power_building(self, cmd):
        if cmd.power_type is None or TOWER_TYPES.get(cmd.power_type) is None:
            return CommandResult(False, ())
        ok = self.ctx.placement._try_place_power_building(
            cmd.x, cmd.z, None, name=cmd.power_type)
        return CommandResult(bool(ok), ())

    def _on_place_wire(self, cmd):
        # kind 上下文读取（记录在案）：ui.selected_power 为电线型则用之，
        # 否则回落 "wire"（非 WIRES_RAW 键 → 命中的是电站/电池或空选择，判失败）
        sel = self.ctx.ui.selected_power
        kind = sel if sel in gamedata.WIRES_RAW else "wire"
        if kind not in gamedata.WIRES_RAW:
            return CommandResult(False, ())
        ok = self.ctx.placement._try_place_wire(cmd.from_x, cmd.from_z, kind=kind)
        return CommandResult(True, ()) if ok else CommandResult(False, ())

    # ── 世界交互命令（7.5.2c：PlaceBlock/HarvestProp/Pickup/AdvanceDig） ──

    def _on_place_block(self, cmd):
        ok = self.ctx.world_interaction._try_place_block(
            cell=(cmd.x, cmd.z), block_id=cmd.block_name, stand_y=cmd.y)
        return CommandResult(bool(ok), ())

    def _on_harvest_prop(self, cmd):
        ok = self.ctx.world_interaction._try_harvest_prop(cell=(cmd.x, cmd.z))
        return CommandResult(bool(ok), ())

    def _on_pickup(self, cmd):
        ok = self.ctx.world_interaction._try_pickup(pickup_id=cmd.entity_id)
        return CommandResult(bool(ok), ())

    def _on_advance_dig(self, cmd):
        # 连续帧按住语义：目标解析在服务内部每帧随光标进行（不读 payload
        # 的坐标），dt 即 payload；无失败语义。不记录命令日志由
        # AdvanceDig._no_command_log 保证。
        self.ctx.world_interaction._update_player_dig(cmd.dt)
        return CommandResult(True, ())

    # ── 面板命令（7.5.2d：tower_id 由 input 解析入 payload，服务按 ID 查塔） ──

    def _on_storage_action(self, cmd):
        ok = self.ctx.panels._storage_panel_action(
            cmd.action, cmd.kind, cmd.name, count=cmd.count,
            tower_id=cmd.tower_id)
        return CommandResult(bool(ok), ())

    def _on_processing_action(self, cmd):
        ok = self.ctx.panels._processing_panel_action(
            cmd.action, cmd.kind, cmd.name, count=cmd.count,
            tower_id=cmd.tower_id)
        return CommandResult(bool(ok), ())

    def _on_craft_action(self, cmd):
        # 合成面板动作本身已是纯 payload（无塔引用），直接路由。
        self.ctx.panels._craft_panel_action(cmd.action_type, cmd.target)
        return CommandResult(True, ())

    # ── 命令日志（内存态环形缓冲；AdvanceDig 不记录） ────────
    def _log(self, cmd) -> None:
        if getattr(cmd, "_no_command_log", False):
            return
        self._seq += 1
        self._log_buffer.append({
            "seq": self._seq,
            "name": type(cmd).__name__,
            "payload": asdict(cmd),
        })
        if len(self._log_buffer) > self._LOG_MAX:
            del self._log_buffer[:len(self._log_buffer) - self._LOG_MAX]

    def dump_log(self) -> list:
        """命令日志（seq/name/payload；C++ 回放输入参考）。"""
        return list(self._log_buffer)