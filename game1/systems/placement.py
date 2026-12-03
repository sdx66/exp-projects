"""systems/placement.py - 放置服务（G3，7.2.6d 去 GameService）。

逻辑自 game.py 原样搬入；7.2.6d 起经 GameContext 装配（构造注入 ctx），
不再继承 GameService、不再经 __getattr__ 代理：
- 实体/物流/格索引经 ctx.entities（7.2.3 EntityStore）；金钱经
  ctx.player；世界/相机经 ctx.universe / ctx.camera；
- research / inventory 为显式对象引用；
- 交互服务跨调用经 ctx.world_interaction（_shift_down）；面板跨调用经
  ctx.panels（_refund_storage）；造塔触发经 ctx.actions.register_build
  （waves 服务仍待迁移，先经 Game 装配闭包）；
- UI 状态经 ctx.ui；提示经 ctx.actions.toast。
"""

import math
import config
import gamedata
import raylib as rl
import sim.logistics as belts_mod
import sim.power as power_mod
from sim.entities import Tower, TOWER_TYPES
from sim.events import ResearchNotice
from items import (
    MATERIAL_NAMES_CN, WEAPON_TYPES, format_mass,
)
from gamedata import (
    BATTERIES_RAW, BELTS_RAW, DISMANTLE_REFUND, STATIONS_RAW, WIRES_RAW,
)
from blocks import get_block_by_name, BLOCK_ID, BLOCK_NAME
from sim.logistics import Belt
from sim.power import CableSegment


class PlacementService:
    """放置服务：塔/带/线/电站校验与落地（依赖 game 上下文注入）。"""

    def __init__(self, ctx):
        self.ctx = ctx

    def _flush_research_notices(self):
        """7.5.1：研究服务外部调用（remove_research_lane / rebalance）产生的
        提示当场交付：先弹研究提示（迁移/中断/取消）再弹本服务自身 toast，
        与旧 notify 即时 toast 的时序一致（sim-contract §4.2 固定 drain 点）。
        """
        for ev in self.ctx.research.drain_events():
            if isinstance(ev, ResearchNotice):
                self.ctx.actions.toast(ev.text)

    def _tower_at_cell(self, x, z, tol=0.6):
        """返回占据格子 (x, z) 的塔，无则 None。

        塔位是世界坐标（方块中心），故与格子中心 (x+0.5, z+0.5) 比较。
        tol 为命中容差：点选/升级收紧到 0.6（避免误抓邻格），挂载/拆除放宽到 1.0。
        开采塔按足迹命中（任一格都算），其余塔单格。
        边界用严格小于：相邻格恰距 1.0，用 <= 会连邻格一起命中，
        导致挂载/拆除/卸下隔一格生效，故此处一律 < tol（tol=1.0 仅命中自身格）。
        """
        for tower in self.ctx.entities.towers:
            if not tower.active:
                continue
            if getattr(tower, "is_mining", False):
                for (cx, cz) in tower.footprint_cells():
                    if abs(cx - x) < tol and abs(cz - z) < tol:
                        return tower
            elif (abs(tower.position[0] - (x + 0.5)) < tol
                    and abs(tower.position[2] - (z + 0.5)) < tol):
                return tower
        return None

    def _try_upgrade_tower(self, cell=None) -> bool:
        """点击已有塔进行升级，返回是否成功。

        cell=(x, z) 时按给定格查塔（命令路径，不读鼠标）；None=旧鼠标路径。
        """
        ctx = self.ctx
        if cell is None:
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        else:
            x, z = cell
        tower = self._tower_at_cell(x, z)
        if tower is None:
            return False
        if tower.level >= config.MAX_TOWER_LEVEL:
            ctx.actions.toast("已达最高等级")
            return True
        cost = tower.upgrade_cost
        if ctx.player.money < cost:
            ctx.actions.toast(f"金钱不足 (需要 {cost})")
            return True
        tower.upgrade()
        ctx.player.money -= cost
        msg = f"升级为 Lv{tower.level}"
        if tower.no_attack and tower.weapon_slots:
            # 防御塔：附上挂载摘要，便于确认攻击来源
            names = [m["wdef"].label_cn for m in tower.weapon_mounts]
            msg += (f" | 挂载 {len(names)}/{tower.weapon_slots}"
                    + (f"（{', '.join(names)}）" if names else ""))
        ctx.actions.toast(msg)
        return True

    def _dismantle_money_refund(self, tower) -> int:
        """拆除金币返还：DISMANTLE_REFUND ×（基础造价 + 各级升级费）。

        造价按当前数据估算（历史科技折扣不回算，见 CHANGELOG v13.1）；
        武器塔建造只扣 install_fee（无科技折扣），按 type_def.base_cost 计。
        """
        td = tower.type_def
        if tower.source and tower.source[0] == "weapon":
            base = int(getattr(td, "base_cost", 0) or 0)
        else:
            footprint = (tower.footprint
                         if getattr(tower, "is_mining", False) else None)
            base = int(self.ctx.research.tower_cost(td, footprint))
        total = base
        # 升级费：升到 L 级累计 Σ_{lvl=1..L-1} int(base_cost × M^(lvl-1))
        for lvl in range(1, int(getattr(tower, "level", 1) or 1)):
            total += int(td.base_cost
                         * (config.UPGRADE_COST_MULT ** (lvl - 1)))
        return int(total * DISMANTLE_REFUND)

    def _try_dismantle_tower(self, cell=None):
        """拆除塔并返还 50% 金币（挂载武器/塔内存物/燃料全额返还）。

        v13.1：建造只扣金币、不扣材料，故拆除不再返还材料（旧行为是
        无限材料源）；武器塔额外返还武器本体。
        先尝试拆除传送带/电线。
        """
        ctx = self.ctx
        if cell is None:
            if self._try_dismantle_belt():
                return True
            if self._try_dismantle_wire():
                return True
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        else:
            if self._try_dismantle_belt(cell):
                return True
            if self._try_dismantle_wire(cell):
                return True
            x, z = cell
        tower = self._tower_at_cell(x, z, tol=1.0)
        if tower is None:
            ctx.actions.toast("未找到可拆除的塔")
            return
        # 研究塔被拆：研究优先迁往其它研究塔，无处承接才取消退款（先于列表移除）
        ctx.research.remove_research_lane(tower, refund=True)
        # 7.5.1：研究提示（迁移/中断）先于拆除 toast 当场交付
        self._flush_research_notices()
        # 先置 active=False：正在围攻此塔的敌人据 active 判断目标是否还在，
        # 不置位会让敌人继续攻击已拆除的"幽灵塔"（history#BUG-128）。
        tower.active = False
        ctx.entities.towers.remove(tower)
        # v13.1：拆除只返 50% 金币（建造只扣金币；材料返还是无限材料源）。
        refund_money = self._dismantle_money_refund(tower)
        if refund_money > 0:
            ctx.player.money += refund_money
        # 武器塔：返还武器本体（建造时消耗一件已合成武器）
        got_weapon = None
        if tower.source and tower.source[0] == "weapon":
            wname = tower.source[1]
            ctx.inventory.add_weapon(wname, 1)
            wdef = WEAPON_TYPES.get(wname)
            got_weapon = wdef.label_cn if wdef else wname
        # 电站燃料桶返还背包（燃电站拆塔时燃料不丢失）
        fuel_refund = dict(getattr(tower, "power_fuel", {}) or {})
        for mat, amt in fuel_refund.items():
            ctx.inventory.add_material(mat, amt)
        # 防御塔挂载的武器全额返还（玩家主动拆除；被敌人摧毁则损失）
        got_weapons = []
        for mount in tower.weapon_mounts:
            ctx.inventory.add_weapon(mount["wdef"].name, 1)
            got_weapons.append(mount["wdef"].label_cn)
        # 仓储塔/加工塔：塔内存物全额返还背包
        got_storage = ctx.panels._refund_storage(tower)
        # 注销塔格（旧版遗漏 → 拆塔后路径仍永久绕行）。
        # 开采塔：足迹所有格注销。
        if getattr(tower, "is_mining", False):
            for (cx, cz) in tower.footprint_cells():
                ctx.universe.remove_tower_cell(cx, cz)
        else:
            ctx.universe.remove_tower_cell(
                math.floor(tower.position[0]), math.floor(tower.position[2]))
        ctx.actions.toast(f"已拆除，返还 {refund_money} 金币"
                          + (f"，返还 {got_weapon}" if got_weapon else "")
                          + (f"，返还 {', '.join(got_weapons)}" if got_weapons else "")
                          + ("，塔内物品已返还背包" if got_storage else ""))
        return True

    def _try_place_weapon_tower(self, cell=None, weapon=None):
        """放置武器塔；若点击的是已放置的防御塔，则把武器挂载上去

        防御塔自身无攻击，攻击效果来自挂载的武器（可同时挂多把，攻击叠加）。
        weapon=None → 沿用 ui.selected_weapon（旧鼠标路径）；命令路径显式传
        weapon def（cell 给定时不读鼠标，站立面取标准地表）。
        """
        ctx = self.ctx
        ui = ctx.ui
        if weapon is None:
            if not ui.selected_weapon:
                return
            weapon = ui.selected_weapon
        if cell is None:
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        else:
            x, z = cell
            wy = None

        # ── 命中防御塔：走挂载而非放置 ──
        wall_tower = self._tower_at_cell(x, z, tol=1.0)
        if wall_tower is not None and wall_tower.no_attack:
            if wall_tower.weapon_slots <= 0:
                ctx.actions.toast("该防御塔无武器槽")
                return
            if len(wall_tower.weapon_mounts) >= wall_tower.weapon_slots:
                ctx.actions.toast(
                    f"挂载已满 ({wall_tower.weapon_slots}/{wall_tower.weapon_slots})")
                return
            if not ctx.inventory.remove_weapon(weapon.name, 1):
                ctx.actions.toast("背包中没有该武器")
                return
            wall_tower.mount_weapon(weapon,
                                    damage_mult=ctx.research.tech_damage_mult())
            ctx.actions.toast(
                f"已挂载 {weapon.label_cn} "
                f"({len(wall_tower.weapon_mounts)}/{wall_tower.weapon_slots})")
            ui.selected_weapon = None
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.interaction_mode = "none"
            return True

        y = ctx.universe.stand_y_for_hit(x, z, wy) if wy is not None \
            else float(ctx.universe.surface_height_at(x, z) + 1)
        reason, _blocker = self._placement_block_reason(x, z, y)
        if reason:
            ctx.actions.toast(f"无法放置：{reason}")
            return
        install_fee = weapon.install_fee
        if ctx.player.money < install_fee:
            ctx.actions.toast(f"安装费不足 (需要 {install_fee})")
            return
        if ctx.inventory.remove_weapon(weapon.name, 1):
            # 站立面取命中方块处（拱洞内命中洞底即放洞底，与预览同源）
            tower = Tower.from_weapon(weapon, (x + 0.5, y, z + 0.5),
                                       damage_mult=ctx.research.tech_damage_mult())
            ctx.entities.towers.append(tower)
            ctx.player.money -= install_fee
            # 注册塔格（延迟路径绕行；body_rect 供击退/占位判定）
            ctx.universe.add_tower_cell(x, z, body_rect=tower.body_rect())
            # 造塔触发
            ctx.actions.register_build(tower.position[0], tower.position[2])
            ctx.actions.toast(
                f"已安装 {weapon.label_cn} 塔 (-{install_fee}$)")
            ui.selected_weapon = None
            return True
        ctx.actions.toast("背包中没有该武器")
        return False

    def _try_unmount_weapon_tower(self, cell=None):
        """收起防御塔上的挂载武器并返还背包。

        普通左键 = 取下最后挂载的那把（LIFO）；Shift+左键 = 全部取下。
        取下只是从槽位回到背包，塔体不受影响。
        cell=(x, z) 时按给定格（命令路径，不读鼠标）；None=旧鼠标路径。
        """
        ctx = self.ctx
        if cell is None:
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        else:
            x, z = cell
        tower = self._tower_at_cell(x, z, tol=1.0)
        if tower is None:
            ctx.actions.toast("未找到可收起武器的塔")
            return False
        if tower.weapon_slots <= 0 or not tower.weapon_mounts:
            ctx.actions.toast("该塔没有挂载武器")
            return False
        if ctx.world_interaction._shift_down():
            wdefs = tower.unmount_all()
        else:
            wdefs = [tower.unmount_weapon(-1)]
        for w in wdefs:
            ctx.inventory.add_weapon(w.name, 1)
        ctx.actions.toast("已收起 " + "、".join(w.label_cn for w in wdefs)
                          + f"（剩余 {len(tower.weapon_mounts)}/{tower.weapon_slots}）")
        return True

    def _select_tower_type(self, type_name):
        """选择塔类型"""
        ctx = self.ctx
        ui = ctx.ui
        tower_type = TOWER_TYPES.get(type_name)
        if not tower_type:
            return

        # 检查科技前置
        if tower_type.requires_tech:
            missing = [t for t in tower_type.requires_tech if not ctx.research.has_tech(t)]
            if missing:
                ctx.actions.toast(
                    f"需要科技: {', '.join(ctx.research.tech_label(t) for t in missing)}"
                    "  (按 T 研究)", 2.5)
                return  # 未解锁

        ui.selected_tower_type = tower_type
        ui.placing_tower = True
        # 切出武器放置/拆除等互斥模式（键盘与塔栏点击两条路径共用）
        ui.selected_weapon = None
        ui.interaction_mode = "none"
        # 开采塔：足迹复位为最小（玩家再用 [ ] - = 调整）
        if getattr(tower_type, "is_mining", False):
            _fmin = int(tower_type.mining_attr("footprint_min", 3))
            ui.selected_mining_footprint = (_fmin, _fmin)
            ctx.actions.toast("开采塔：[[ ]] 调宽度、[- =] 调长度，点击放置", 2.5)

    def _select_weapon(self, weapon_name):
        """选择武器装备放置"""
        ctx = self.ctx
        ui = ctx.ui
        wdef = WEAPON_TYPES.get(weapon_name)
        if not wdef:
            return
        missing = ctx.research._craft_tech_missing(wdef.requires_tech)
        if missing:
            ctx.actions.toast(f"需要科技: {', '.join(missing)}  (按 T 研究)")
            return
        if ctx.inventory.get_weapon(weapon_name) < 1:
            ctx.actions.toast(f"背包中没有 {wdef.label_cn}")
            return
        ui.selected_weapon = wdef
        ui.selected_tower_type = None
        ui.placing_tower = False
        ui.interaction_mode = "none"
        ctx.actions.toast(f"放置 {wdef.label_cn} (${wdef.install_fee})")

    def _select_block(self, block_id):
        """选择放置方块（1-4 数字键或方块栏点击）。"""
        bdef = get_block_by_name(BLOCK_NAME[block_id])
        if bdef is None or not bdef.placeable:
            return
        self.ctx.ui.selected_block_id = block_id
        self.ctx.actions.toast(f"放置方块: {bdef.name}")

    def _toggle_belt_mode(self):
        """切换布带模式：进入时默认选中传送带（若未选），退出清理。"""
        ui = self.ctx.ui
        if ui.interaction_mode == "belt":
            ui.interaction_mode = "none"
            ui.placing_belt = False
            ui.selected_belt = None
            return
        if ui.selected_belt is None:
            self._select_belt("belt")
            # 科技未解锁也允许进入模式（选中失败不退出）：进模式让选择栏显示，
            # 玩家可改选已解锁带型（history#BUG-108）。
        ui.interaction_mode = "belt"
        ui.placing_belt = True
        # 切出互斥模式
        ui.placing_tower = False
        ui.selected_tower_type = None
        ui.selected_weapon = None

    def _select_belt(self, kind):
        """选择带型（科技前置检查）。"""
        ctx = self.ctx
        bdef = gamedata.BELTS_RAW.get(kind)
        if not bdef:
            return
        missing = [t for t in bdef.get("requires_tech", []) if not ctx.research.has_tech(t)]
        if missing:
            ctx.actions.toast(
                f"需要科技: {', '.join(ctx.research.tech_label(t) for t in missing)}"
                "  (按 T 研究)", 2.5)
            return
        ui = ctx.ui
        ui.selected_belt = kind
        ui.placing_belt = True
        ui.interaction_mode = "belt"
        ui.placing_tower = False
        ui.selected_tower_type = None
        ui.selected_weapon = None

    def _belt_cost(self, kind):
        bdef = gamedata.BELTS_RAW.get(kind, {})
        return int(bdef.get("base_cost", 0) * self.ctx.research.build_cost_mult())

    def _try_place_belt(self, cell=None, belt_type=None, direction=None):
        """尝试放置传送带。

        belt_type/direction=None → 沿用 ui.selected_belt / ui.belt_direction
        （旧鼠标路径）；命令路径显式传（cell 给定时不读鼠标）。
        """
        ctx = self.ctx
        if belt_type is None:
            if not ctx.ui.selected_belt:
                return
            belt_type = ctx.ui.selected_belt
        if direction is None:
            direction = ctx.ui.belt_direction
        if cell is None:
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        else:
            x, z = cell
        reason = self._belt_placement_reason(x, z)
        if reason:
            ctx.actions.toast(f"无法放置传送带：{reason}")
            return
        cost = self._belt_cost(belt_type)
        if ctx.player.money < cost:
            ctx.actions.toast(f"金币不足 (需要 {cost})")
            return
        y = float(ctx.universe.surface_height_at(x, z) + 1)
        belt = Belt(belt_type, direction, (x, z), y)
        ctx.entities.belts.append(belt)
        ctx.entities._belt_by_cell[(x, z)] = belt
        # 建筑覆盖格清除装饰物（草/树不能从传送带里长出来）
        ctx.universe.remove_prop_at(x, z)
        ctx.player.money -= cost
        ctx.actions.register_build(x + 0.5, z + 0.5)
        ctx.actions.toast(
            f"已放置 {gamedata.BELTS_RAW[belt_type]['name_cn']}")
        return True

    def _belt_placement_reason(self, x, z):
        """传送带放置位置检查：与塔/带/基地/水域/敌人冲突。返回原因或 None。"""
        ctx = self.ctx
        if not ctx.universe.is_land(x, z):
            return "此处是水域"
        if abs(x - ctx.universe.base_x) <= 2 and abs(z - ctx.universe.base_z) <= 2:
            return "太靠近大本营"
        if (x, z) in ctx.entities._belt_by_cell:
            return "已有传送带"
        if (x, z) in self._tower_occupied_cells():
            return "与塔重叠"
        stand_y = ctx.universe.surface_height_at(x, z) + 1
        for enemy in ctx.entities.enemies:
            if not enemy.active:
                continue
            if (abs(enemy.position[0] - (x + 0.5)) < 1.2
                    and abs(enemy.position[2] - (z + 0.5)) < 1.2
                    and abs(enemy.position[1] - stand_y) <= 1.5):
                return "有敌人挡着"
        return None

    def _power_options(self):
        """电力模式可选类型列表（顺序固定，供 1..9 热键与选择栏）。"""
        opts = list(gamedata.WIRES_RAW.keys())
        opts += list(gamedata.STATIONS_RAW.keys())
        opts += list(gamedata.BATTERIES_RAW.keys())
        return opts

    def _toggle_power_mode(self):
        """切换电力模式：进入时默认选中第一项（若未选），退出清理。"""
        ui = self.ctx.ui
        if ui.interaction_mode == "power":
            ui.interaction_mode = "none"
            ui.placing_wire = False
            ui.selected_power = None
            ui.power_kind_sel = "wire"
            return
        if ui.selected_power is None:
            opts = self._power_options()
            self._select_power(opts[0]) if opts else None
            # 科技未解锁也允许进入模式（选中失败不退出）：进模式让选择栏显示，
            # 玩家可改选已解锁类型（history#BUG-108）。
        ui.interaction_mode = "power"
        ui.placing_wire = True
        # 切出互斥模式
        ui.placing_tower = False
        ui.selected_tower_type = None
        ui.selected_weapon = None
        ui.placing_belt = False
        ui.selected_belt = None

    def _select_power(self, name):
        """选择电力类型（电线/电站/电池；科技前置检查）。"""
        ctx = self.ctx
        is_wire = name in gamedata.WIRES_RAW
        is_station = name in gamedata.STATIONS_RAW
        is_battery = name in gamedata.BATTERIES_RAW
        if not (is_wire or is_station or is_battery):
            return
        req = []
        if is_wire:
            req = gamedata.WIRES_RAW[name].get("requires_tech", [])
        elif is_station:
            req = gamedata.STATIONS_RAW[name].get("requires_tech", [])
        else:
            req = gamedata.BATTERIES_RAW[name].get("requires_tech", [])
        missing = [t for t in req if not ctx.research.has_tech(t)]
        if missing:
            ctx.actions.toast(
                f"需要科技: {', '.join(ctx.research.tech_label(t) for t in missing)}"
                "  (按 T 研究)", 2.5)
            return
        ui = ctx.ui
        ui.selected_power = name
        ui.power_kind_sel = "wire" if is_wire else ("station" if is_station else "battery")
        ui.placing_wire = True
        ui.interaction_mode = "power"
        ui.placing_tower = False
        ui.selected_tower_type = None
        ui.selected_weapon = None
        ui.placing_belt = False
        ui.selected_belt = None

    def _power_cost(self, name):
        """电力类型造价（电线/电站/电池；含科技折扣）。"""
        if name in gamedata.WIRES_RAW:
            base = gamedata.WIRES_RAW[name].get("base_cost", 0)
        elif name in gamedata.STATIONS_RAW:
            base = gamedata.STATIONS_RAW[name].get("base_cost", 0)
        elif name in gamedata.BATTERIES_RAW:
            base = gamedata.BATTERIES_RAW[name].get("base_cost", 0)
        else:
            base = 0
        return int(base * self.ctx.research.build_cost_mult())

    def _try_place_power(self, cell=None):
        """尝试放置当前选中电力类型（电线或电站/电池）。

        cell 参数为命令化占位（命令路径不经过本方法，经 PlaceWire /
        PlacePowerBuilding handler 路由）；None 保留旧鼠标路径。
        """
        if not self.ctx.ui.selected_power:
            return
        wx, wy, wz = self.ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
        x, z = math.floor(wx), math.floor(wz)
        if self.ctx.ui.selected_power in gamedata.WIRES_RAW:
            self._try_place_wire(x, z)
        else:
            self._try_place_power_building(x, z, wy)

    def _try_place_wire(self, x, z, kind=None):
        """放置一格电线。

        kind=None → ui.selected_power（旧路径）；命令路径显式传 kind
        （handler 上下文读取，见 app/commands.py::_on_place_wire）。
        """
        ctx = self.ctx
        if kind is None:
            kind = ctx.ui.selected_power
        reason = self._wire_placement_reason(x, z)
        if reason:
            ctx.actions.toast(f"无法放置电线：{reason}")
            return
        cost = self._power_cost(kind)
        if ctx.player.money < cost:
            ctx.actions.toast(f"金币不足 (需要 {cost})")
            return
        y = float(ctx.universe.surface_height_at(x, z) + 1)
        wire = CableSegment(kind, (x, z), y)
        ctx.entities.wires.append(wire)
        ctx.entities._wire_by_cell[(x, z)] = wire
        # 建筑覆盖格清除装饰物（草/树不能从电线里长出来）
        ctx.universe.remove_prop_at(x, z)
        ctx.player.money -= cost
        ctx.actions.register_build(x + 0.5, z + 0.5)
        ctx.actions.toast(f"已放置 {gamedata.WIRES_RAW[kind]['name_cn']}")
        return True

    def _wire_placement_reason(self, x, z):
        """电线放置检查：与塔/电线/基地/水域/敌人冲突。返回原因或 None。"""
        ctx = self.ctx
        if not ctx.universe.is_land(x, z):
            return "此处是水域"
        if abs(x - ctx.universe.base_x) <= 2 and abs(z - ctx.universe.base_z) <= 2:
            return "太靠近大本营"
        if (x, z) in ctx.entities._wire_by_cell:
            return "已有电线"
        if (x, z) in self._tower_occupied_cells():
            return "与塔重叠"
        stand_y = ctx.universe.surface_height_at(x, z) + 1
        for enemy in ctx.entities.enemies:
            if not enemy.active:
                continue
            if (abs(enemy.position[0] - (x + 0.5)) < 1.2
                    and abs(enemy.position[2] - (z + 0.5)) < 1.2
                    and abs(enemy.position[1] - stand_y) <= 1.5):
                return "有敌人挡着"
        # 耐压校验：目标格与已有电线同组件最高级不得超过本线额定级
        if ctx.ui.selected_power:
            own_class = gamedata.WIRES_RAW[ctx.ui.selected_power].get("voltage_class", "LV")
            adj_class = self._component_wire_max_class(x, z)
            if adj_class and self._class_order(adj_class) > self._class_order(own_class):
                return "耐压不足：邻接电网电压级高于本线"
        return None

    def _component_wire_max_class(self, x, z):
        """目标格 4 邻可达电线组件的最高电压级（None=无邻接电线/电源）。

        除电线本身外，还把组件内任一电线格 4 邻的电站/电池（_towers_by_cell）
        的电压级一并计入——它们是电压源，邻接高压源时低压线应被判"耐压不足"
        （BUG-109）。
        """
        ctx = self.ctx
        best = None
        seen = set()
        stack = []

        def _fold(cls):
            nonlocal best
            if cls is None:
                return
            if best is None or self._class_order(cls) > self._class_order(best):
                best = cls

        for dx, dz in power_mod.DXDZ:
            nb = (x + dx, z + dz)
            w = ctx.entities._wire_by_cell.get(nb)
            if w is not None:
                stack.append(w.cell)
            # 目标格自身的 4 邻电站/电池也算电压源
            t = ctx.entities._towers_by_cell.get(nb)
            if t is not None:
                _fold(getattr(t, "power_class", None) or "LV")
        while stack:
            cell = stack.pop()
            if cell in seen:
                continue
            seen.add(cell)
            w = ctx.entities._wire_by_cell.get(cell)
            if w is None:
                continue
            _fold(w.voltage_class)
            for dx, dz in power_mod.DXDZ:
                nb = (cell[0] + dx, cell[1] + dz)
                if nb in ctx.entities._wire_by_cell and nb not in seen:
                    stack.append(nb)
                # 组件内电线格的 4 邻电站/电池：折入其电压级
                t = ctx.entities._towers_by_cell.get(nb)
                if t is not None:
                    _fold(getattr(t, "power_class", None) or "LV")
        return best

    @staticmethod
    def _class_order(vc):
        return {"LV": 0, "MV": 1, "HV": 2}.get(vc, 0)

    def _try_place_power_building(self, x, z, wy=None, name=None):
        """放置电站/电池塔（复用塔放置规则 + 电力特殊条件）。

        name=None → ui.selected_power（旧路径）；wy=None → 标准地表
        y=surface_height_at+1（命令路径）。
        """
        ctx = self.ctx
        ui = ctx.ui
        if name is None:
            name = ui.selected_power
        is_battery = name in gamedata.BATTERIES_RAW
        tower_type = TOWER_TYPES.get(name)
        if tower_type is None:
            return False
        # 电池异型邻接拒绝：4 邻已有异型电池 → 不可放
        if is_battery:
            for dx, dz in power_mod.DXDZ:
                nb = ctx.entities._towers_by_cell.get((x + dx, z + dz))
                if nb is not None and getattr(nb, "power_kind", None) == "battery" \
                        and nb.type_name != name:
                    ctx.actions.toast("无法放置：异型电池不可混接（邻接为其他电池）")
                    return False
        y = ctx.universe.stand_y_for_hit(x, z, wy) if wy is not None \
            else float(ctx.universe.surface_height_at(x, z) + 1)
        reason, _blocker = self._placement_block_reason(x, z, y)
        if reason:
            ctx.actions.toast(f"无法放置：{reason}")
            return False
        # 电站特殊建设条件
        if not is_battery:
            cond = getattr(tower_type, "condition_kind", None)
            if cond == "water_adjacent" and not self._water_adjacent(x, z):
                ctx.actions.toast("无法放置：水电站须邻接水域")
                return False
        cost = self._power_cost(name)
        if ctx.player.money < cost:
            ctx.actions.toast(f"金币不足 (需要 {cost})")
            return False
        tower = Tower(tower_type, (x + 0.5, y, z + 0.5),
                      damage_mult=ctx.research.tech_damage_mult())
        ctx.entities.towers.append(tower)
        ctx.player.money -= cost
        ctx.universe.add_tower_cell(x, z, is_wall=tower.no_attack,
                                    body_rect=tower.body_rect())
        ctx.actions.register_build(tower.position[0], tower.position[2])
        ctx.entities._towers_by_cell[(x, z)] = tower
        if name in gamedata.STATIONS_RAW:
            cn = gamedata.STATIONS_RAW[name]["name_cn"]
        elif name in gamedata.BATTERIES_RAW:
            cn = gamedata.BATTERIES_RAW[name]["name_cn"]
        else:
            cn = name
        ctx.actions.toast(f"已放置 {cn}")
        return True

    def _water_adjacent(self, x, z):
        """目标格 4 邻是否有水域（海洋列或水面方块）。"""
        from blocks import BLOCK_ID as _bid
        ctx = self.ctx
        for dx, dz in power_mod.DXDZ:
            nx, nz = x + dx, z + dz
            # 海洋列：非陆地即水
            if not ctx.universe.is_land(nx, nz):
                return True
            # 内陆水方块（湖/河）：查地表及上方两层
            top = ctx.universe.get_surface_height(nx, nz)
            for yy in (top, top + 1, top + 2):
                if ctx.universe.get_block_safe(nx, yy, nz) == _bid["water"]:
                    return True
        return False

    def _try_dismantle_wire(self, cell=None) -> bool:
        """拆除命中的电线（无返还）。返回是否命中。

        cell=(x, z) 时按给定格（命令路径，不读鼠标）；None=旧鼠标路径。
        """
        ctx = self.ctx
        if cell is None:
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        else:
            x, z = cell
        wire = ctx.entities._wire_by_cell.get((x, z))
        if wire is None:
            return False
        ctx.entities.wires.remove(wire)
        del ctx.entities._wire_by_cell[(x, z)]
        ctx.actions.toast("已拆除电线")
        return True

    def _try_dismantle_belt(self, cell=None) -> bool:
        """拆除命中的传送带（带内存货全额返背包）。返回是否命中。

        cell=(x, z) 时按给定格（命令路径，不读鼠标）；None=旧鼠标路径。
        """
        ctx = self.ctx
        if cell is None:
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        else:
            x, z = cell
        belt = ctx.entities._belt_by_cell.get((x, z))
        if belt is None:
            return False
        # 带内存货返背包（材料）
        refunded = {}
        if belt.kind == "bridge":
            streams = [l["items"] for l in belt.lanes]
        else:
            streams = [belt.items]
        for items in streams:
            for it in items:
                refunded[it["name"]] = (refunded.get(it["name"], 0.0)
                                        + float(it.get("mass", 0.0)))
        for name, amt in refunded.items():
            ctx.inventory.add_material(name, amt)
        ctx.entities.belts.remove(belt)
        del ctx.entities._belt_by_cell[(x, z)]
        parts = []
        if refunded:
            parts.append("，返还 " + ", ".join(
                f"{MATERIAL_NAMES_CN.get(m, m)} {format_mass(n)}"
                for m, n in refunded.items()))
        ctx.actions.toast("已拆除传送带" + "".join(parts))
        return True

    def _try_rotate_belt(self, cell=None) -> bool:
        """默认点击链：命中已有传送带则旋转其方向/朝向。返回是否命中。

        cell=(x, z) 时按给定格（命令路径，不读鼠标）；None=旧鼠标路径。
        """
        ctx = self.ctx
        if cell is None:
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        else:
            x, z = cell
        belt = ctx.entities._belt_by_cell.get((x, z))
        if belt is None:
            return False
        belt.direction = (belt.direction + 1) % 4
        if belt.kind == "bridge":
            da, db = belts_mod.BRIDGE_LANES[belt.direction]
            belt.lanes[0]["direction"] = da
            belt.lanes[1]["direction"] = db
        ctx.actions.toast(f"{gamedata.BELTS_RAW[belt.kind]['name_cn']} 已旋转")
        return True

    def _try_place_tower(self, cell=None, tower_type=None, footprint=None,
                         stand_y=None):
        """尝试放置塔。

        tower_type=None → 沿用 ui.selected_tower_type（含 ui.placing_tower
        早退判断，旧鼠标路径）；命令路径显式传 tower_type（不再检查
        placing_tower）。cell=None → 现 raycast + stand_y_for_hit；cell 给定时
        stand_y=None → 标准地表 surface_height_at+1。footprint 命令路径显式
        传（is_mining 时由 input 解析）；None → 开采塔用 ui.selected_mining_
        footprint、其余 (1,1)。
        """
        ctx = self.ctx
        ui = ctx.ui
        if tower_type is None:
            if not ui.placing_tower or not ui.selected_tower_type:
                return
            tower_type = ui.selected_tower_type

        if cell is None:
            # 获取鼠标位置的世界坐标
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
            # 站立面先行（world.stand_y_for_hit）：普通地表=列顶+1；拱洞/隧道内
            # 命中洞底即放洞底（堵通道）；侧脸命中爬到柱顶。敌人同层判定需要
            # 塔的落脚高度，且覆盖层感知、不触发区块生成 / LRU 淘汰。
            y = ctx.universe.stand_y_for_hit(x, z, wy)
        else:
            x, z = cell
            y = stand_y if stand_y is not None \
                else float(ctx.universe.surface_height_at(x, z) + 1)

        # 检查位置有效性（拒绝原因直接提示，避免"塔去哪了"的困惑）
        is_mining = getattr(tower_type, "is_mining", False)
        if footprint is not None:
            footprint = tuple(footprint)
        elif is_mining:
            footprint = tuple(ui.selected_mining_footprint)
        else:
            footprint = (1, 1)
        if is_mining:
            reason, _blocker = self._footprint_placement_reason(x, z, footprint, y)
        else:
            reason, _blocker = self._placement_block_reason(x, z, y)
        if reason:
            ctx.actions.toast(f"无法放置：{reason}")
            return

        # 检查金钱
        cost = ctx.research.tower_cost(tower_type,
                                       footprint if is_mining else None)
        if ctx.player.money < cost:
            ctx.actions.toast(f"金币不足 (需要 {cost})")
            return

        # 放置塔（应用科技伤害加成）
        tower = Tower(tower_type, (x + 0.5, y, z + 0.5),
                      damage_mult=ctx.research.tech_damage_mult())
        if is_mining:
            tower.footprint = (int(footprint[0]), int(footprint[1]))
        ctx.entities.towers.append(tower)
        if getattr(tower, "is_research", False):
            # 新增研究塔 → 作为空通道参与队列重排（排队项摊到新塔）
            ctx.research.rebalance_research_lanes()
            # 7.5.1：重排产生的提示（启动即移除退款等）当场交付
            self._flush_research_notices()
        ctx.player.money -= cost
        # 注册塔格（延迟路径绕行）；防御塔额外登记为墙格（寻路近乎不可通行）。
        # 开采塔：足迹所有格都登记为墙格（竖井在塔脚下，路径天然绕行）。
        # body_rect：塔体真实水平矩形（击退/占位判定，与渲染几何同源）
        body_rect = tower.body_rect()
        if is_mining:
            for (cx, cz) in tower.footprint_cells():
                ctx.universe.add_tower_cell(cx, cz, is_wall=tower.no_attack,
                                            body_rect=body_rect)
        else:
            ctx.universe.add_tower_cell(x, z, is_wall=tower.no_attack,
                                        body_rect=body_rect)

        # 造塔触发：检查附近休眠点
        ctx.actions.register_build(tower.position[0], tower.position[2])

        # 取消放置模式
        ui.placing_tower = False
        ui.selected_tower_type = None
        return True

    def _tower_occupied_cells(self):
        """所有塔占据的格集合（开采塔按足迹，其余单格）。"""
        cells = set()
        for t in self.ctx.entities.towers:
            if not t.active:
                continue
            if getattr(t, "is_mining", False):
                cells.update(t.footprint_cells())
            else:
                cells.add((math.floor(t.position[0]), math.floor(t.position[2])))
        return cells

    def _footprint_cells_for(self, ax, az, footprint):
        """锚点 (ax,az) 居中的 m×n 足迹格。"""
        m, n = footprint
        return [(ax + dx, az + dz)
                for dx in range(-(m // 2), m - (m // 2))
                for dz in range(-(n // 2), n - (n // 2))]

    def _footprint_placement_reason(self, ax, az, footprint, stand_y):
        """开采塔足迹放置检查：逐格陆地/基地/塔/带/线/敌人/平整度。

        平整度（P5）：平台几何是 (m*0.9, 1.4, n*0.9)，塔体锚定在 stand_y；
        足迹内任何一格列顶比锚点高/低都会让平台插进山坡或悬空。要求整个
        足迹列顶 == stand_y-1（同一水平面）；不平整由玩家先整平再放。
        """
        ctx = self.ctx
        # 高度守卫（与 _placement_block_reason 一致，history#BUG-135）：开采塔此前缺这两项
        # 判定，导致高堆叠/近世界高度处开采塔可放、普通塔/方块被拒。以锚点列判定
        # 一次（而非逐格 natural），避免崖顶锚点+足迹延伸到低谷的悬挑场景被过度拒绝。
        if stand_y >= ctx.universe.height:
            return "已达世界高度上限", None
        natural = ctx.universe.surface_height(ax, az)
        if stand_y > natural + config.MAX_BLOCK_STACK:
            return "超过堆叠上限（自然地表+%d）" % config.MAX_BLOCK_STACK, None
        expected_top = stand_y - 1.0
        occ = self._tower_occupied_cells()
        for (x, z) in self._footprint_cells_for(ax, az, footprint):
            if not ctx.universe.is_land(x, z):
                return "此处是水域", (x + 0.5, stand_y, z + 0.5)
            if abs(x - ctx.universe.base_x) <= 2 and abs(z - ctx.universe.base_z) <= 2:
                return "太靠近大本营", (x + 0.5, stand_y, z + 0.5)
            if (x, z) in occ:
                return "与已有塔重叠", (x + 0.5, stand_y, z + 0.5)
            if (x, z) in ctx.entities._belt_by_cell:
                return "与传送带重叠", (x + 0.5, stand_y, z + 0.5)
            if (x, z) in ctx.entities._wire_by_cell:
                return "与电线重叠", (x + 0.5, stand_y, z + 0.5)
            if abs(ctx.universe.surface_height_at(x, z)
                   - expected_top) > 1e-6:
                return ("地形不平整（开采塔需要 %d×%d 的平坦足迹）"
                        % (footprint[0], footprint[1]),
                        (x + 0.5, stand_y, z + 0.5))
            for enemy in ctx.entities.enemies:
                if not enemy.active:
                    continue
                if (abs(enemy.position[0] - (x + 0.5)) < 1.2
                        and abs(enemy.position[2] - (z + 0.5)) < 1.2
                        and abs(enemy.position[1] - stand_y) <= 1.5):
                    return "有敌人挡着", enemy.position
        return None, None

    def _placement_block_reason(self, x, z, stand_y):
        """返回 (x, z) 不可放置的 (原因文本, 阻挡实体坐标)；可放置返回 (None, None)。

        stand_y 为塔的落脚高度（stand_y_for_hit），敌人判定要求同层：
        隧道/拱洞里的敌人（低数层）不应挡住地表放塔，反之亦然。
        允许放在路径上挡路（敌人会绕行/拆塔/挖地）；
        仍禁止：海洋、大本营区、与既有塔重叠、敌人正脚下（防卡死）。
        阻挡实体坐标供放置预览把"为什么红"标到具体单位上——远 zoom 下
        敌人只有几个像素，玩家看不到是谁挡的。
        """
        ctx = self.ctx
        # 不能放在海洋/水下（纯噪声判定：与 chunk 海洋列阈值 config.OCEAN_H 一致；
        # 不用 get_biome_safe，它在区块未加载时默认返回 plains 会漏判）
        if not ctx.universe.is_land(x, z):
            return "此处是水域", None

        # 不能放在大本营上
        if abs(x - ctx.universe.base_x) <= 2 and abs(z - ctx.universe.base_z) <= 2:
            return "太靠近大本营", None

        # 高度上限（与 world.place_block 一致，history#BUG-135）：stand_y 即列顶新高度
        # new_y（= surface_height_at + 1）。超过世界高度或自然地表 + 堆叠上限
        # 时必失败，提前判红，避免幽灵框显示绿色但点击总失败。
        if stand_y >= ctx.universe.height:
            return "已达世界高度上限", None
        natural = ctx.universe.surface_height(x, z)
        if stand_y > natural + config.MAX_BLOCK_STACK:
            return "超过堆叠上限（自然地表+%d）" % config.MAX_BLOCK_STACK, None

        # 不能放在已有塔的位置（开采塔按足迹判定，其余单格）
        if (x, z) in self._tower_occupied_cells():
            for tower in ctx.entities.towers:
                if abs(tower.position[0] - (x + 0.5)) < 1 and abs(tower.position[2] - (z + 0.5)) < 1:
                    return "与已有塔重叠", tower.position
            return "与已有塔重叠", (x + 0.5, stand_y, z + 0.5)

        # 不能放在传送带上
        if (x, z) in ctx.entities._belt_by_cell:
            return "与传送带重叠", (x + 0.5, stand_y, z + 0.5)

        # 不能放在电线上（塔与电线互斥；电线与传送带可同格共存）
        if (x, z) in ctx.entities._wire_by_cell:
            return "与电线重叠", (x + 0.5, stand_y, z + 0.5)

        # 不能放在敌人正脚下（敌人会被卡在塔里）——同层判定：position[1]
        # 即敌人立足地表，与塔落脚高差 >1.5 视为不同层互不影响
        for enemy in ctx.entities.enemies:
            if not enemy.active:
                continue
            if (abs(enemy.position[0] - (x + 0.5)) < 1.2
                    and abs(enemy.position[2] - (z + 0.5)) < 1.2
                    and abs(enemy.position[1] - stand_y) <= 1.5):
                return "有敌人挡着", enemy.position

        return None, None

    def _is_valid_placement(self, x, z, stand_y):
        """检查放置位置是否有效（无限地形，无边界限制）。

        stand_y 为落脚高度（stand_y_for_hit），敌人同层判定需要。
        """
        return self._placement_block_reason(x, z, stand_y)[0] is None