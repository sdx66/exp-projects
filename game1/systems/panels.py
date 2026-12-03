"""systems/panels.py - 面板动作服务（G5，7.2.6b 去 GameService）。

逻辑自 game.py 原样搬入；7.2.6b 起经 GameContext 装配（构造注入 ctx），
不再继承 GameService、不再经 __getattr__ 代理：
- 面板开关/交互状态经 ctx.ui（UiState）；
- camera / inventory / research 为显式对象引用；
- tower 命中查询经 ctx.actions.tower_at_cell（Game 装配，闭包路由到放置
  服务）；提示经 ctx.actions.toast。
"""

import math
import config
import gamedata
import raylib as rl
from items import (MATERIAL_NAMES_CN, TOOL_TYPES, WEAPON_TYPES, PROCESS_RECIPES,
                   material_unit_mass_kg, format_mass, process, can_process,
                   can_craft_weapon, craft_weapon, can_craft_tool, craft_tool)


def _resolve_panel_tower(ctx, fallback, tower_id):
    """面板塔解析（模块级函数，7.5.2d）：tower_id 给定 → 按稳定 entity_id
    查场上塔（命令路径；查不到 = 塔已拆除/不在场 → None）；None → fallback
    （ui.storage_tower / ui.processing_tower，旧鼠标路径/tests 直调）。

    模块级而非方法：check 类测试以未绑定方法把 _storage_panel_action /
    _processing_panel_action 绑到轻量桩上，方法体引用的实例 helper 会缺失；
    传 ctx 使桩（ctx=NS(ui=self, ...)）在 tower_id=None 时零额外依赖。
    """
    if tower_id is None:
        return fallback
    for t in ctx.entities.towers:
        if int(getattr(t, "entity_id", 0) or 0) == tower_id:
            return t
    return None


class PanelsService:
    """panels 服务（依赖 game 上下文注入）。"""

    def __init__(self, ctx):
        self.ctx = ctx

    def _try_open_storage(self) -> bool:
        """默认点击链：命中仓储塔则打开其仓储窗口，返回是否命中。"""
        ui = self.ctx.ui
        wx, wy, wz = self.ctx.camera.screen_to_world(
            rl.GetMouseX(), rl.GetMouseY())
        x, z = math.floor(wx), math.floor(wz)
        tower = self.ctx.actions.tower_at_cell(x, z)
        if tower is None or tower.storage_capacity <= 0:
            return False
        ui.storage_panel_open = True
        ui.storage_tower = tower
        return True

    def _close_storage_panel(self):
        ui = self.ctx.ui
        ui.storage_panel_open = False
        ui.storage_tower = None

    def _storage_item_cn(self, kind, name) -> str:
        if kind == "materials":
            return MATERIAL_NAMES_CN.get(name, name)
        if kind == "weapons":
            return WEAPON_TYPES[name].label_cn
        return TOOL_TYPES[name].label_cn

    def _storage_panel_action(self, action, kind, name, count=1, tower_id=None):
        """仓储窗口动作：kind ∈ materials/weapons/tools。

        count=1（左键）或 "all"（右键，整类全部存/取）。
        7.5.2d：tower_id 给定 → 按稳定 entity_id 解析塔（命令路径，不读
        ui）；None → 沿用 ui.storage_tower（旧路径，tests 直调不受影响）。
        返回是否成功路由（塔不在场 → False；动作失败 toast 保持）。
        """
        tower = _resolve_panel_tower(self.ctx, self.ctx.ui.storage_tower,
                                     tower_id)
        if tower is None:
            return False
        inv = self.ctx.inventory
        cn = self._storage_item_cn(kind, name)

        # 传送带输出：勾选/取消该材料导出到传送带（仅材料；仓储塔手工配置）
        if action == "belt_export":
            self._storage_belt_export(tower, kind, name, cn)
            return True

        if action == "deposit":
            self._storage_deposit(tower, inv, kind, name, cn, count)
        else:  # withdraw
            self._storage_withdraw(tower, inv, kind, name, cn, count)
        return True

    def _storage_belt_export(self, tower, kind, name, cn):
        """仓储塔传送带输出开关（仅材料）。"""
        if kind != "materials":
            return
        if name in tower.belt_export:
            tower.belt_export.discard(name)
            self.ctx.actions.toast(f"已关闭 {cn} 传送带输出")
        else:
            tower.belt_export.add(name)
            self.ctx.actions.toast(f"已开启 {cn} 传送带输出")

    def _storage_deposit(self, tower, inv, kind, name, cn, count):
        """从背包存入仓储塔（工具唯一；材料按 kg，武器按件）。"""
        # 背包持有量（工具唯一，按 1 件计）
        if kind == "materials":
            have = inv.get_material(name)
        elif kind == "weapons":
            have = inv.get_weapon(name)
        else:
            have = 1 if name in inv.tools else 0
        if count == "all":
            count = have
        elif kind == "materials" and count == 1:
            # 左键“1 个”= 1 个参考件质量（如石料 2.5t / 矿石 3kg）
            count = min(have, material_unit_mass_kg(name))
        if kind == "tools":
            if have <= 0:
                self.ctx.actions.toast("背包里没有该工具")
                return
            if name in tower.storage["tools"]:
                self.ctx.actions.toast("该工具已在塔内")
                return
            if not tower.can_store(name, 1):
                self.ctx.actions.toast("塔内仓容不足")
                return
            inv.tools.discard(name)
            tower.deposit(name, 1)
            self.ctx.actions.toast(f"已存入 {cn}")
            return
        count = min(count, have)
        if count <= 0:
            self.ctx.actions.toast("背包里没有该物品")
            return
        stored = tower.deposit(name, count)
        if stored <= 0:
            self.ctx.actions.toast("塔内仓容不足")
            return
        if kind == "materials":
            inv.remove_material(name, stored)
            self.ctx.actions.toast(
                f"已存入 {cn} {format_mass(stored)}" +
                ("（仓容不足，仅存入部分）" if stored + 1e-9 < count else ""))
        else:
            inv.remove_weapon(name, stored)
            self.ctx.actions.toast(
                f"已存入 {cn} x{int(stored)}" +
                ("（仓容不足，仅存入部分）" if stored < count else ""))

    def _storage_withdraw(self, tower, inv, kind, name, cn, count):
        """从仓储塔取出到背包（工具唯一；材料按 kg，武器按件）。"""
        if kind == "materials":
            have = tower.storage["materials"].get(name, 0.0)
        elif kind == "weapons":
            have = tower.storage["weapons"].get(name, 0)
        else:
            have = 1 if name in tower.storage["tools"] else 0
        if count == "all":
            count = have
        elif kind == "materials" and count == 1:
            count = min(have, material_unit_mass_kg(name))
        count = min(count, have)
        if count <= 0:
            self.ctx.actions.toast("塔内没有该物品")
            return
        taken = tower.withdraw(name, count)
        if taken <= 0:
            return
        if kind == "materials":
            inv.add_material(name, taken)
            self.ctx.actions.toast(f"已取出 {cn} {format_mass(taken)}")
        elif kind == "weapons":
            inv.add_weapon(name, int(taken))
            self.ctx.actions.toast(f"已取出 {cn} x{int(taken)}")
        else:
            inv.add_tool(name)
            self.ctx.actions.toast(f"已取出 {cn}")

    def _try_open_processing(self) -> bool:
        """默认点击链：命中加工塔则打开其加工窗口，返回是否命中。"""
        ui = self.ctx.ui
        wx, wy, wz = self.ctx.camera.screen_to_world(
            rl.GetMouseX(), rl.GetMouseY())
        x, z = math.floor(wx), math.floor(wz)
        tower = self.ctx.actions.tower_at_cell(x, z)
        if tower is None or tower.processing_capacity <= 0:
            return False
        ui.processing_panel_open = True
        ui.processing_tower = tower
        return True

    def _close_processing_panel(self):
        ui = self.ctx.ui
        ui.processing_panel_open = False
        ui.processing_tower = None


    def _process_recipe_cn(self, rkey) -> str:
        """配方的中文摘要，如 '木材→木板'（产物数量由窗口进度行单独标注）。"""
        rec = gamedata.PROCESS_RECIPES.get(rkey)
        if rec is None:
            return rkey
        in_cn = MATERIAL_NAMES_CN.get(rec["in"], rec["in"])
        out_cn = MATERIAL_NAMES_CN.get(rec["out"], rec["out"])
        return f"{in_cn}→{out_cn}"

    def _processing_panel_action(self, action, kind, name, count=1, tower_id=None):
        """加工窗口动作：kind ∈ materials/weapons/tools/recipe。

        deposit/withdraw 与仓储窗口同语义（count=1 左键 / "all" 右键整类）；
        kind="recipe" 为手动配方点选（再点一次已选配方 = 停机）。
        7.5.2d：tower_id 给定 → 按稳定 entity_id 解析塔（命令路径）；
        None → 沿用 ui.processing_tower（旧路径）。返回是否成功路由。
        """
        tower = _resolve_panel_tower(self.ctx, self.ctx.ui.processing_tower,
                                     tower_id)
        if tower is None:
            return False
        if action == "select_recipe":
            self._processing_select_recipe(tower, name)
            return True

        inv = self.ctx.inventory
        cn = self._storage_item_cn(kind, name)

        if action == "deposit":
            self._processing_deposit(tower, inv, kind, name, cn, count)
        else:  # withdraw
            self._processing_withdraw(tower, inv, kind, name, cn, count)
        return True

    def _processing_select_recipe(self, tower, name):
        """手动配方点选：科技/工具前置门控；再点已选配方 = 停机。"""
        rec = gamedata.PROCESS_RECIPES.get(name)
        if rec is None:
            return
        # 科技前置门控：未解锁（如核燃料循环 eX2）时拒绝选中，防止徒手白嫖
        missing = self.ctx.research._craft_tech_missing(rec.get("requires_tech"))
        if missing:
            self.ctx.actions.toast(f"需要科技: {', '.join(missing)}  (按 T 研究)")
            return
        if rec.get("requires_tool"):
            tool_cn = TOOL_TYPES[rec["requires_tool"]].label_cn
            self.ctx.actions.toast(f"该配方需要先装配工具: {tool_cn}")
            return
        if tower.manual_recipe == name:
            tower.manual_recipe = None
            self.ctx.actions.toast("已停止手动加工")
        else:
            tower.manual_recipe = name
            self.ctx.actions.toast(f"开始加工: {self._process_recipe_cn(name)}")

    def _processing_deposit(self, tower, inv, kind, name, cn, count):
        """从背包存入加工塔（工具唯一装配；材料按 kg，武器按件）。"""
        if kind == "materials":
            have = inv.get_material(name)
        elif kind == "weapons":
            have = inv.get_weapon(name)
        else:
            have = 1 if name in inv.tools else 0
        if count == "all":
            count = have
        elif kind == "materials" and count == 1:
            count = min(have, material_unit_mass_kg(name))
        if kind == "tools":
            if have <= 0:
                self.ctx.actions.toast("背包里没有该工具")
                return
            if name in tower.processing["tools"]:
                self.ctx.actions.toast("该工具已在塔内")
                return
            if not tower.processing_can_store(name, 1):
                self.ctx.actions.toast("塔内仓容不足")
                return
            inv.tools.discard(name)
            tower.processing_deposit(name, 1)
            self.ctx.actions.toast(f"已装配 {cn}")
            return
        count = min(count, have)
        if count <= 0:
            self.ctx.actions.toast("背包里没有该物品")
            return
        stored = tower.processing_deposit(name, count)
        if stored <= 0:
            self.ctx.actions.toast("塔内仓容不足")
            return
        if kind == "materials":
            inv.remove_material(name, stored)
            self.ctx.actions.toast(
                f"已存入 {cn} {format_mass(stored)}" +
                ("（仓容不足，仅存入部分）" if stored + 1e-9 < count else ""))
        else:
            inv.remove_weapon(name, stored)
            self.ctx.actions.toast(
                f"已存入 {cn} x{int(stored)}" +
                ("（仓容不足，仅存入部分）" if stored < count else ""))

    def _processing_withdraw(self, tower, inv, kind, name, cn, count):
        """从加工塔取出到背包（工具唯一；材料按 kg，武器按件）。"""
        if kind == "materials":
            have = tower.processing["materials"].get(name, 0.0)
        elif kind == "weapons":
            have = tower.processing["weapons"].get(name, 0)
        else:
            have = 1 if name in tower.processing["tools"] else 0
        if count == "all":
            count = have
        elif kind == "materials" and count == 1:
            count = min(have, material_unit_mass_kg(name))
        count = min(count, have)
        if count <= 0:
            self.ctx.actions.toast("塔内没有该物品")
            return
        taken = tower.processing_withdraw(name, count)
        if taken <= 0:
            return
        if kind == "materials":
            inv.add_material(name, taken)
            self.ctx.actions.toast(f"已取出 {cn} {format_mass(taken)}")
        elif kind == "weapons":
            inv.add_weapon(name, int(taken))
            self.ctx.actions.toast(f"已取出 {cn} x{int(taken)}")
        else:
            inv.add_tool(name)
            self.ctx.actions.toast(f"已取出 {cn}")

    def _refund_storage(self, tower) -> bool:
        """仓储塔/加工塔存物全额返还背包（玩家主动拆除；被敌人摧毁则损失）。

        加工塔另取消在制任务，已消耗的输入一并返还。返回是否有返还。
        """
        ui = self.ctx.ui
        got = False
        if getattr(tower, "storage_capacity", 0):
            got = self._drain_bucket_to_inventory(tower.storage)
            if tower is ui.storage_tower:
                self._close_storage_panel()
        if getattr(tower, "processing_capacity", 0):
            for mat, amt in tower.cancel_all_process_jobs().items():
                self.ctx.inventory.add_material(mat, amt)
                got = True
            if self._drain_bucket_to_inventory(tower.processing):
                got = True
            if tower is ui.processing_tower:
                self._close_processing_panel()
        return got

    def _drain_bucket_to_inventory(self, bucket) -> bool:
        """把一个体积桶（storage/processing 同构）全额转入背包并清空。

        返回是否有返还。
        """
        got = False
        for mat, amt in list(bucket["materials"].items()):
            self.ctx.inventory.add_material(mat, amt)
            got = True
        for wn, amt in list(bucket["weapons"].items()):
            self.ctx.inventory.add_weapon(wn, amt)
            got = True
        for tl in list(bucket["tools"]):
            self.ctx.inventory.add_tool(tl)
            got = True
        bucket["materials"].clear()
        bucket["weapons"].clear()
        bucket["tools"].clear()
        return got

    def _toggle_craft_panel(self):
        """切换加工/合成面板"""
        ui = self.ctx.ui
        ui.craft_panel_open = not ui.craft_panel_open
        if ui.craft_panel_open:
            ui.interaction_mode = "none"
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.selected_weapon = None

    def _toggle_spawner_panel(self):
        """切换刷怪点波次面板"""
        ui = self.ctx.ui
        ui.spawner_panel_open = not ui.spawner_panel_open
        if ui.spawner_panel_open:
            ui.spawner_panel_page = 0
            ui.interaction_mode = "none"
            ui.placing_tower = False
            ui.selected_tower_type = None
            ui.selected_weapon = None

    def _craft_panel_action(self, action_type: str, target: str):
        """加工面板内的操作（科技前置在 data/*.json 的 requires_tech 字段）"""
        ui = self.ctx.ui
        ctx = self.ctx
        if action_type == "process":
            recipe = PROCESS_RECIPES.get(target)
            if not recipe:
                return
            missing = ctx.research._craft_tech_missing(recipe.get("requires_tech"))
            if missing:
                ctx.actions.toast(f"需要科技: {', '.join(missing)}  (按 T 研究)")
                return
            # 检查是否有适用工具
            required_tool = recipe.get("requires_tool")
            use_tool = False
            if required_tool:
                # 必需工具：没有就不能加工
                if not ctx.inventory.has_tool(required_tool):
                    ctx.actions.toast(f"需要工具: {TOOL_TYPES[required_tool].label_cn}")
                    return
                use_tool = True
            else:
                # 可选工具：有就加速/增产
                for tname, tdef in TOOL_TYPES.items():
                    if tdef.applies == target and ctx.inventory.has_tool(tname):
                        use_tool = True
                        break
            if not use_tool:
                # 没有工具时，检查徒手是否可行
                if recipe["hand"] <= 0:
                    ctx.actions.toast("需要工具才能加工")
                    return
            ok, out_mat, amt = process(target, ctx.inventory, use_tool=use_tool)
            if ok:
                mode = "工具" if use_tool else "徒手"
                ctx.actions.toast(
                    f"+{format_mass(amt)} {MATERIAL_NAMES_CN.get(out_mat, out_mat)} ({mode})")
            else:
                ctx.actions.toast("材料不足或条件不满足")

        elif action_type == "weapon":
            wdef = WEAPON_TYPES.get(target)
            if wdef is None:
                return
            missing = ctx.research._craft_tech_missing(wdef.requires_tech)
            if missing:
                ctx.actions.toast(f"需要科技: {', '.join(missing)}  (按 T 研究)")
                return
            if can_craft_weapon(target, ctx.inventory):
                craft_weapon(target, ctx.inventory)
                ctx.actions.toast(f"合成 {wdef.label_cn} 成功")
            else:
                ctx.actions.toast(f"无法合成 {wdef.label_cn}: 材料不足")

        elif action_type == "tool":
            tdef = TOOL_TYPES.get(target)
            if tdef is None:
                return
            missing = ctx.research._craft_tech_missing(tdef.requires_tech)
            if missing:
                ctx.actions.toast(f"需要科技: {', '.join(missing)}  (按 T 研究)")
                return
            if can_craft_tool(target, ctx.inventory):
                craft_tool(target, ctx.inventory)
                ctx.actions.toast(f"合成 {tdef.label_cn} 成功")
            else:
                ctx.actions.toast(f"无法合成 {tdef.label_cn}: 材料不足")