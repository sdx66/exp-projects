"""systems/world_interaction.py - 世界交互服务（G4，7.2.6c 去 GameService）。

逻辑自 game.py 原样搬入；7.2.6c 起经 GameContext 装配（构造注入 ctx），
不再继承 GameService、不再经 __getattr__ 代理：
- universe / camera / inventory 为显式引用；地面掉落物经
  ctx.entities.pickups（7.2.3 容器）；格子索引经 ctx.entities 索引；
- 挖掘进度状态经 ctx.player.dig（7.2.3 PlayerState.DigProgress）；
- 交互模式/放置态经 ctx.ui；
- 塔命中/放置合法性经 ctx.actions（路由到对应服务）；地形编辑事件经
  ctx.actions.register_edit / notify_scouts_of_edit；提示经 ctx.actions.toast。
"""

import math
import time
import config
import gamedata
import raylib as rl
from sim.entities import Pickup
from items import (
    MATERIAL_NAMES_CN, WEAPON_TYPES, material_amount_text,
    best_player_dig_speed_mult, material_count_kg, material_unit_mass_kg,
    block_harvest_kg, format_mass,
)
from blocks import BLOCK_ID, BLOCK_NAME, get_placeable_blocks, get_block_by_name, get_block, get_block as get_block_def
from sim.logistics import Belt
from sim.power import CableSegment


class WorldInteractionService:
    """世界交互服务：挖掘/放块/拾取/采集/模式切换（依赖 game 上下文注入）。"""

    def __init__(self, ctx):
        self.ctx = ctx

    def _try_harvest_prop(self, cell=None) -> bool:
        """点击采集地表装饰物。

        7.5.2c：cell=None → 旧路径（方法内 raycast 读鼠标）；命令路径
        传解析后的 (x, z)。成功返回 True，不可采集/无采集物返回 False
        （toast 文案保持原样）。
        """
        ctx = self.ctx
        if cell is not None:
            x, z = cell
        else:
            wx, wy, wz = ctx.camera.screen_to_world(
                rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
        prop = ctx.universe.props_by_cell.get((x, z))
        if prop and prop.prop_type.harvest_material:
            mat_name = prop.prop_type.harvest_material
            mat_kg = material_count_kg(mat_name, prop.prop_type.harvest_amount)
            ctx.inventory.add_material(mat_name, mat_kg)
            # 从全局和区块列表中移除
            prop.harvested = True
            ctx.universe.remove_prop(prop)
            ctx.actions.toast(f"+{material_amount_text(mat_name, mat_kg)}")
            return True
        elif prop:
            ctx.actions.toast("该装饰物不可采集")
            return False
        else:
            ctx.actions.toast("此处没有可采集物")
            return False

    def _pickup_at_cursor(self):
        """只读：光标处最近的地面掉落物（Pickup|None；不改任何状态）。

        7.5.2c：原 _try_pickup 的 raycast + 半径搜索部分原样抽出，
        供 input 在构造 Pickup 命令前解析目标 entity_id（写路径经命令）。
        """
        wx, wy, wz = self.ctx.camera.screen_to_world(
            rl.GetMouseX(), rl.GetMouseY())
        PICKUP_RADIUS_SQ = 1.8 * 1.8  # 半径 1.8 格，吸收悬浮视差
        PICKUP_MAX_DY = 2.5           # Y 上限（history#R10-history#V2）
        nearest = None
        nearest_d2 = PICKUP_RADIUS_SQ
        for pickup in self.ctx.entities.pickups:
            if not pickup.active:
                continue
            dx = pickup.position[0] - wx
            dy = pickup.position[1] - wy
            dz = pickup.position[2] - wz
            # history#R10-history#V2：判定区原本是无限高竖直圆柱（只比 dx/dz）
            # ——物品在崖沿下方/深坑里且 XZ≤1.8 时，点击崖顶/地面即可"隔空
            # 拾取"不可见物品。加 Y 上限：掉落物悬浮约 0.3 格、正常拾取
            # dy≈0.3（坡地/视差略大仍远小于 2.5），2.5 格挡住大落差穿地形
            # 拾取。同标高薄墙后的拾取仍可能（XZ-only 吸收视差属有意设计）。
            if dy > PICKUP_MAX_DY or -dy > PICKUP_MAX_DY:
                continue
            d2 = dx * dx + dz * dz
            if d2 < nearest_d2:
                nearest = pickup
                nearest_d2 = d2
        return nearest

    def _try_pickup(self, pickup_id=None) -> bool:
        """拾取地面掉落物，返回是否拾取成功。

        7.5.2c：pickup_id=None → 旧路径（光标最近拾取，_pickup_at_cursor）；
        命令路径按稳定 entity_id 在 pickups 中精确查（不用鼠标位置）。
        未命中返回 False；入账逻辑两路径共用。
        """
        if pickup_id is None:
            pickup = self._pickup_at_cursor()
        else:
            pickup = next((p for p in self.ctx.entities.pickups
                           if p.active
                           and int(getattr(p, "entity_id", 0) or 0) == pickup_id),
                          None)
        if pickup is None:
            return False
        # 收入背包
        if pickup.item_type == "material":
            self.ctx.inventory.add_material(pickup.item_name, pickup.amount)
            self.ctx.actions.toast(
                f"+{material_amount_text(pickup.item_name, pickup.amount)}")
        elif pickup.item_type == "weapon":
            self.ctx.inventory.add_weapon(pickup.item_name, pickup.amount)
            wdef = WEAPON_TYPES.get(pickup.item_name)
            label = wdef.label_cn if wdef else pickup.item_name
            self.ctx.actions.toast(f"+{pickup.amount} {label}")
        # 失活 + 渲染失效走统一入口（漏 bump 会让掉落的网格多留一帧）
        store = self.ctx.entities
        setter = getattr(store, "set_pickup_active", None)
        if setter is not None:
            setter(pickup, False)
        else:                                    # 测试桩兜底
            pickup.active = False
            rev = getattr(store, "pickups_revision", None)
            if rev is not None:
                store.pickups_revision = rev + 1
        return True

    def _player_dig_target(self):
        """取光标当前挖掘目标。返回 (x, z, y|None, bdef, reason)：
        reason 非 None 表示不可挖（bdef 为 None）。"""
        ctx = self.ctx
        mx, my = rl.GetMouseX(), rl.GetMouseY()
        if ctx.camera.is_3d():
            cell = ctx.camera.screen_to_block(mx, my)
            if cell is None:
                return None, None, None, None, "此处不可挖"
            x, y, z = cell
        else:
            wx, _wy, wz = ctx.camera.screen_to_world(mx, my)
            x, z = math.floor(wx), math.floor(wz)
            y = None  # 2D 无高度信息：沿用列顶语义
        if ctx.actions.tower_at_cell(x, z, tol=0.6) is not None:
            return x, z, y, None, "不能挖塔脚下的方块"
        if abs(x - ctx.universe.base_x) <= 2 and abs(z - ctx.universe.base_z) <= 2:
            return x, z, y, None, "不能挖大本营附近的方块"
        # 该列已放置传送带/电线：拒绝挖掘（与放置守卫对称，SB1）。
        # 否则挖低列顶后 Belt.y/CableSegment.y 仍冻结在放置时高度，3D 下悬浮。
        if (x, z) in ctx.entities._belt_by_cell or (x, z) in ctx.entities._wire_by_cell:
            return x, z, y, None, "不能挖传送带/电线下方的方块"
        # 预读目标方块（进度挖掘需要硬度）：2D 沿列顶语义
        if y is None:
            top = ctx.universe.surface_height_at(x, z)
            bid = ctx.universe.get_block(x, top, z)
        else:
            bid = ctx.universe.get_block(x, y, z)
        bdef = get_block_def(bid)
        if bdef is None or bdef.hardness_s <= 0:
            return x, z, y, None, "此处不可挖"
        return x, z, y, bdef, None

    def _complete_player_dig(self, x, z, y, bdef):
        """挖开目标方块并收获（_try_dig_block / 进度挖掘完成共用）。

        R5 产量按进度比例入账：完成时把该格尚未入账的剩余比例补进
        dig_credit 池，攒满整件即刻发放。frac + (1-frac) 恒等于完整产量，
        跨中断/续挖/工具升级/多格合并都精确结算、不多发不漏发。
        """
        ctx = self.ctx
        if y is None:
            y = ctx.universe.surface_height_at(x, z)  # 2D 列顶语义解析到具体格
        # 挖掉前先取该格进度（break_block→dig_block_id 成功后清键）
        entry = ctx.universe.dig_progress.get((x, y, z))
        frac = entry["frac"] if entry else 0.0
        top_id = ctx.universe.break_block(x, z, y)
        if top_id == 0:
            ctx.actions.toast("此处不可挖")
            return
        mat = bdef.harvest_material if bdef is not None else None
        # v13.1：方块产量按体积（密度 × m³）结算，不再按参考件件数。
        amount_kg = block_harvest_kg(bdef) if bdef is not None else 0.0
        if mat and amount_kg > 0:
            paid = ctx.universe.grant_dig_credit(mat, 1.0 - frac, amount_kg)
            if paid > 0:
                ctx.inventory.add_material(mat, paid)
                ctx.actions.toast(f"+{material_amount_text(mat, paid)}")
            else:
                ctx.actions.toast("已挖开（产量累积中）")
        else:
            ctx.actions.toast("已挖开（无收获）")
        # 挖方是活动事件：唤醒附近休眠刷怪点 + 让附近侦察兵获信息回巢
        ctx.actions.register_edit(x, z)
        ctx.actions.notify_scouts_of_edit(x, z)
        ctx.ui._terrain_edit_pending = True

    def _try_dig_block(self):
        """玩家瞬挖一格（强制路径：tests / smoke 直接调用；交互路径走
        _update_player_dig 进度挖掘——按住左键耗时 = hardness ÷ 工具倍率）。"""
        x, z, y, bdef, reason = self._player_dig_target()
        if reason is not None:
            self.ctx.actions.toast(reason)
            return
        self._complete_player_dig(x, z, y, bdef)

    def _update_player_dig(self, dt):
        """进度挖掘：按住左键持续对准目标格累积进度，满 hardness 后挖开收获。

        R5 进度按格持久化（universe.dig_progress）：中断/换目标/切模式只停手
        不清账，回来自动续挖（换更好工具时已挖秒数不变、总耗时变短，进度
        反而提前）；产量按进度比例入账 dig_credit 池，攒满整件即刻发放——
        徒手挖一半就跑也能逐步收到部分材料。完成后进 PLAYER_DIG_COOLDOWN。
        """
        ctx = self.ctx
        dig = ctx.player.dig
        if dig.dig_hold_timer > 0:
            return
        x, z, y, bdef, reason = self._player_dig_target()
        if reason is not None:
            self._reset_player_dig()
            return
        if y is None:
            y = ctx.universe.surface_height_at(x, z)  # 2D 列顶语义解析到具体格
        if (x, z, y) != dig.target:
            dig.target = (x, z, y)
            mult = best_player_dig_speed_mult(ctx.inventory)
            dig.total = max(0.05, bdef.hardness_s / mult)
            entry = ctx.universe.dig_progress.get((x, y, z))
            dig.time = entry["acc"] if entry else 0.0
        # 累积写进 universe 持久层（中断恢复/存档读档都以它为准）
        entry = ctx.universe.dig_progress.setdefault(
            (x, y, z), {"acc": 0.0, "frac": 0.0})
        entry["acc"] += dt
        dig.time = entry["acc"]
        # 产量按比例入账：攒满整件立刻发放（中断也能逐步收到部分材料）
        amount_kg = block_harvest_kg(bdef)
        if bdef.harvest_material and amount_kg > 0:
            new_frac = min(1.0, entry["frac"] + dt / dig.total)
            paid = ctx.universe.grant_dig_credit(
                bdef.harvest_material, new_frac - entry["frac"],
                amount_kg)
            entry["frac"] = new_frac
            if paid > 0:
                ctx.inventory.add_material(bdef.harvest_material, paid)
                ctx.actions.toast(
                    f"+{material_amount_text(bdef.harvest_material, paid)}"
                    "（部分进度收获）")
        if dig.time >= dig.total:
            self._complete_player_dig(x, z, y, bdef)
            self._reset_player_dig()
            dig.dig_hold_timer = config.PLAYER_DIG_COOLDOWN

    def _reset_player_dig(self):
        """停手（松开左键/换目标/切模式）。进度已按帧写入 universe 持久层，
        此处只清游戏侧光标状态，方块本身的中断进度保留、回来自动续挖。"""
        dig = self.ctx.player.dig
        dig.target = None
        dig.time = 0.0
        dig.total = 0.0

    def _try_place_block(self, cell=None, block_id=None, stand_y=None) -> bool:
        """在鼠标所指列顶放置方块并消耗材料。

        7.5.2c：block_id=None → 沿用 ui.selected_block_id（旧路径含
        "未选择方块"toast 早退）；cell=None → 旧路径（方法内 raycast +
        stand_y_for_hit）；命令路径传解析后的 (x, z)（stand_y=None →
        列顶 surface+1）。成功返回 True，各失败路径返回 False（toast 保持）。
        """
        ctx = self.ctx
        if block_id is None:
            block_id = ctx.ui.selected_block_id
        if block_id is None:
            ctx.actions.toast("未选择方块")
            return False
        bdef = get_block_by_name(BLOCK_NAME.get(block_id, "air"))
        if bdef is None or not bdef.placeable:
            ctx.actions.toast("该方块不可放置")
            return False
        if cell is not None:
            x, z = cell
            if stand_y is None:
                stand_y = float(ctx.universe.surface_height_at(x, z) + 1)
        else:
            wx, wy, wz = ctx.camera.screen_to_world(rl.GetMouseX(), rl.GetMouseY())
            x, z = math.floor(wx), math.floor(wz)
            stand_y = ctx.universe.stand_y_for_hit(x, z, wy)
        if not ctx.actions.is_valid_placement(x, z, stand_y):
            ctx.actions.toast("无法在此放置")
            return False
        mat = bdef.place_material or bdef.harvest_material
        need_kg = material_unit_mass_kg(mat) if mat else 0.0
        if not mat or not ctx.inventory.remove_material(mat, need_kg):
            ctx.actions.toast(f"缺少材料: {MATERIAL_NAMES_CN.get(mat, mat)}")
            return False
        if not ctx.universe.place_block(x, z, block_id):
            ctx.inventory.add_material(mat, need_kg)  # 退还（放置失败）
            ctx.actions.toast("放置失败（高度上限或地形不可放置）")
            return False
        ctx.actions.toast(
            f"已放置 {bdef.name} (-{format_mass(need_kg)} {MATERIAL_NAMES_CN.get(mat, mat)})")
        # 放方是活动事件：唤醒附近休眠刷怪点 + 让附近侦察兵获信息回巢
        ctx.actions.register_edit(x, z)
        ctx.actions.notify_scouts_of_edit(x, z)
        ctx.ui._terrain_edit_pending = True
        return True

    @staticmethod
    def _shift_down():
        """Shift 是否按下（左右 Shift 都算）"""
        return rl.IsKeyDown(rl.KEY_LEFT_SHIFT) or rl.IsKeyDown(rl.KEY_RIGHT_SHIFT)

    def _toggle_dig(self):
        """切换玩家挖掘模式（R 键）"""
        ui = self.ctx.ui
        if ui.interaction_mode == "dig":
            ui.interaction_mode = "none"
            self.ctx.actions.toast("挖掘模式关闭")
        else:
            ui.interaction_mode = "dig"
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.selected_weapon = None
            ui.selected_block_id = None
            self.ctx.actions.toast("挖掘模式开启 - 左键挖方块并收获材料")

    def _toggle_place(self):
        """切换玩家放置模式（F 键）"""
        ui = self.ctx.ui
        if ui.interaction_mode == "place":
            ui.interaction_mode = "none"
            self.ctx.actions.toast("放置模式关闭")
        else:
            ui.interaction_mode = "place"
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.selected_weapon = None
            if ui.selected_block_id is None:
                blocks = get_placeable_blocks()
                if blocks:
                    ui.selected_block_id = blocks[0].id
            self.ctx.actions.toast(
                "放置模式开启 - [1]泥土 [2]石头 [3]沙子 [4]原木 选择方块")

    def _toggle_dismantle(self):
        """切换拆除模式"""
        ui = self.ctx.ui
        if ui.interaction_mode == "dismantle":
            ui.interaction_mode = "none"
            self.ctx.actions.toast("拆除模式关闭")
        else:
            ui.interaction_mode = "dismantle"
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.selected_weapon = None
            self.ctx.actions.toast("拆除模式开启 - 点击塔拆除")

    def _toggle_unmount(self):
        """切换收起武器模式（把防御塔上的武器取回背包，Shift = 全部）"""
        ui = self.ctx.ui
        if ui.interaction_mode == "unmount":
            ui.interaction_mode = "none"
            self.ctx.actions.toast("收起武器模式关闭")
        else:
            ui.interaction_mode = "unmount"
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.selected_weapon = None
            self.ctx.actions.toast("收起武器模式开启 - 点击防御塔取回武器（Shift=全部）")