"""entities/behaviors/tower_processing.py - Tower 仓储/加工行为（T2）。

把 entities/core.py 的 Tower 仓储/加工方法原样搬入本模块；7.2.2 函数化后
不再有属性代理，t.X 即 tower.X。Tower 保留一行委托（temporary_wrappers.md，
Stage 6 删）。Tower 上的 processing 为数据桶属性，行为经 .logic 挂载。
"""

import math
import config
import gamedata
from items import (
    PROCESS_RECIPES, TOOL_TYPES, item_volume, material_count_kg,
    material_unit_mass_kg, material_volume_m3,
)
from sim.entities.core import (
    _bucket_deposit, _bucket_kind, _bucket_used, _bucket_withdraw,
)

_EPS = 1e-9


"""Tower 仓储/加工行为。材料按 kg 连续记，容量单位 m³。"""

def storage_used(t) -> float:
    """已占用体积合计（m³）。非仓储塔恒为 0。"""
    if not t.storage_capacity:
        return 0.0
    return _bucket_used(t.storage)

def storage_free(t) -> float:
    """剩余可用体积（m³）。"""
    return max(0.0, t.storage_capacity - storage_used(t))

def can_store(t, name: str, amount=1) -> bool:
    """能否再存入 amount（材料 kg / 武器工具件数）。"""
    if not t.storage_capacity or amount <= 0:
        return False
    kind = _bucket_kind(name)
    if kind == "tools" and name in t.storage["tools"]:
        return False
    if kind == "materials":
        return material_volume_m3(name, amount) <= storage_free(t) + _EPS
    vol = item_volume(name)
    return vol * int(amount) <= storage_free(t) + _EPS

def deposit(t, name: str, amount=1):
    """存入最多 amount（材料 kg / 武器工具件数），返回实际存入量。"""
    if not t.storage_capacity or amount <= 0:
        return 0
    return _bucket_deposit(t.storage, t.storage_capacity, name, amount)

def withdraw(t, name: str, amount=1):
    """取出最多 amount（材料 kg / 武器工具件数），返回实际取出量。"""
    if not t.storage_capacity or amount <= 0:
        return 0
    return _bucket_withdraw(t.storage, name, amount)

def processing_used(t) -> float:
    """加工塔已占用体积合计（m³）。非加工塔恒为 0。"""
    if not t.processing_capacity:
        return 0.0
    return _bucket_used(t.processing)

def processing_free(t) -> float:
    """剩余可用体积（m³）。"""
    return max(0.0, t.processing_capacity - processing_used(t))

def processing_can_store(t, name: str, amount=1) -> bool:
    """能否再存入 amount（材料 kg / 武器工具件数）。"""
    if not t.processing_capacity or amount <= 0:
        return False
    kind = _bucket_kind(name)
    if kind == "tools" and name in t.processing["tools"]:
        return False
    if kind == "materials":
        return material_volume_m3(name, amount) <= processing_free(t) + _EPS
    vol = item_volume(name)
    return vol * int(amount) <= processing_free(t) + _EPS

def processing_deposit(t, name: str, amount=1):
    """存入最多 amount（工具即装配），返回实际存入量。"""
    if not t.processing_capacity or amount <= 0:
        return 0
    return _bucket_deposit(t.processing, t.processing_capacity, name, amount)

def processing_withdraw(t, name: str, amount=1):
    """取出最多 amount（取走工具会停用其配方，在制任务照常完工）。"""
    if not t.processing_capacity or amount <= 0:
        return 0
    return _bucket_withdraw(t.processing, name, amount)

def process_yield(t, rkey) -> int:
    """配方本批产量（参考件数）：工具配方恒为 tool 产量；无工具配方看增益工具。

    在制批次使用开工时冻结的产量（取走/换选工具不影响在制任务）。
    """
    if rkey in t.process_jobs and rkey in t.process_meta:
        meta = t.process_meta[rkey]
        out_name = meta.get("out")
        if "out_kg" in meta and out_name:
            return int(round(float(meta["out_kg"])
                             / max(_EPS, material_unit_mass_kg(out_name))))
        return int(meta.get("yield", 0))
    rec = gamedata.PROCESS_RECIPES.get(rkey)
    if rec is None:
        return 0
    if rec.get("requires_tool"):
        return int(rec.get("tool") or 0)
    n = int(rec.get("hand") or 0)
    for tool in t.processing["tools"]:
        tdef = TOOL_TYPES.get(tool)
        if tdef is not None and tdef.applies == rkey:
            return int(rec.get("tool") or n)
    return n

def process_yield_kg(t, rkey) -> float:
    """配方本批产出质量（kg）。"""
    if rkey in t.process_jobs and rkey in t.process_meta:
        meta = t.process_meta[rkey]
        if "out_kg" in meta:
            return float(meta["out_kg"])
    rec = gamedata.PROCESS_RECIPES.get(rkey)
    if rec is None:
        return 0.0
    return material_count_kg(rec["out"], process_yield(t, rkey))

def process_input_kg(t, rkey) -> float:
    """配方本批消耗的输入质量（kg）。"""
    if rkey in t.process_jobs and rkey in t.process_meta:
        meta = t.process_meta[rkey]
        if "in_kg" in meta:
            return float(meta["in_kg"])
    rec = gamedata.PROCESS_RECIPES.get(rkey)
    if rec is None:
        return 0.0
    return material_unit_mass_kg(rec["in"])

def process_duration(t, rkey) -> float:
    """配方本批耗时：工具配方恒为 time_tool；无工具配方装配增益工具后提速。

    在制批次使用开工时冻结的耗时（取走/换选工具不影响在制任务）。
    """
    if rkey in t.process_jobs and rkey in t.process_meta:
        return float(t.process_meta[rkey].get("duration", 0.0))
    rec = gamedata.PROCESS_RECIPES.get(rkey)
    if rec is None:
        return 0.0
    if rec.get("requires_tool"):
        return float(rec.get("time_tool") or 0.0)
    hand_t = float(rec.get("time_hand") or 0.0)
    for tool in t.processing["tools"]:
        tdef = TOOL_TYPES.get(tool)
        if tdef is not None and tdef.applies == rkey:
            return float(rec.get("time_tool") or hand_t)
    return hand_t

def _processing_reserved(t) -> float:
    """在制批次全部完工后将要占用的体积（m³，跨批次预留）。"""
    recipes = gamedata.PROCESS_RECIPES
    total = 0.0
    for rkey in t.process_jobs:
        rec = recipes.get(rkey)
        if rec is None:
            continue
        total += material_volume_m3(rec["out"], process_yield_kg(t, rkey))
    return total

def can_start_process(t, rkey) -> bool:
    """开工条件：原料够一批(kg)、产量>0、（消耗输入腾位后）产物放得下。"""
    rec = gamedata.PROCESS_RECIPES.get(rkey)
    if rec is None:
        return False
    in_kg = material_unit_mass_kg(rec["in"])
    if t.processing["materials"].get(rec["in"], 0.0) + _EPS < in_kg:
        return False
    out_kg = process_yield_kg(t, rkey)
    if out_kg <= _EPS:
        return False
    need = (material_volume_m3(rec["out"], out_kg)
            - material_volume_m3(rec["in"], in_kg))
    return need <= processing_free(t) - _processing_reserved(t) + _EPS

def process_block_reason(t, rkey):
    """当前不能开工的原因："input" 缺原料 / "space" 产物仓容不足 / None 可开工。"""
    rec = gamedata.PROCESS_RECIPES.get(rkey)
    if rec is None:
        return "input"
    in_kg = material_unit_mass_kg(rec["in"])
    if t.processing["materials"].get(rec["in"], 0.0) + _EPS < in_kg:
        return "input"
    return None if can_start_process(t, rkey) else "space"

def _start_process(t, rkey, rec):
    """开工：消耗一批输入(kg)，登记在制任务（任务 key 即配方 key）。

    开工时冻结本批产量/耗时并存入 process_meta，中途取走/换选工具
    不影响在制批次。
    """
    b = t.processing["materials"]
    in_kg = material_unit_mass_kg(rec["in"])
    left = b.get(rec["in"], 0.0) - in_kg
    if left <= _EPS:
        b.pop(rec["in"], None)
    else:
        b[rec["in"]] = left
    out_kg = process_yield_kg(t, rkey)
    t.process_meta[rkey] = {
        "out": rec["out"],
        "in_kg": in_kg,
        "out_kg": out_kg,
        "duration": process_duration(t, rkey),
    }
    t.process_jobs[rkey] = 0.0

def _update_processing(t, dt):
    """加工塔随时间加工（每帧调用）。

    任务来源：塔内每把工具自动启用其对应配方（自动线）——既有
    `requires_tool` 必需工具配方，也有 `applies` 增益工具配方。输入开工即
    消耗一批(kg)，完工产出放回同一体积池；产物暂放不下时任务停在完工态
    等空间。中途取走工具/换选配方不影响在制批次。
    """
    if not t.processing_capacity:
        return
    recipes = gamedata.PROCESS_RECIPES

    # 在制任务推进（含无主旧任务：换选/取工具不让半成品消失）
    for rkey in t.process_jobs:
        t.process_jobs[rkey] += dt

    # 期望任务集：
    # 1) 自动线：工具反查配方（requires_tool 必需工具 + applies 增益工具）
    # 2) 手动线：窗口点选的一条无工具配方
    want = {}
    for tool in t.processing["tools"]:
        tdef = TOOL_TYPES.get(tool)
        if tdef is None:
            continue
        rkey = tdef.applies
        if rkey and rkey in recipes:
            want[rkey] = recipes[rkey]
    for rkey, rec in recipes.items():
        rt = rec.get("requires_tool")
        if rt:
            if rt in t.processing["tools"]:
                want[rkey] = rec
        elif rkey == t.manual_recipe:
            want[rkey] = rec
    for rkey, rec in want.items():
        if rkey not in t.process_jobs and can_start_process(t, rkey):
            _start_process(t, rkey, rec)

    # 完工产出：放得下才交付，否则保持完工态等待空间
    for rkey in list(t.process_jobs):
        rec = recipes.get(rkey)
        if rec is None:
            # 配方已不存在（理论不该发生）：丢弃任务避免卡死
            del t.process_jobs[rkey]
            t.process_meta.pop(rkey, None)
            continue
        if t.process_jobs[rkey] < process_duration(t, rkey):
            continue
        out_kg = process_yield_kg(t, rkey)
        if out_kg <= _EPS or _processing_reserved(t) > processing_free(t) + _EPS:
            continue
        del t.process_jobs[rkey]
        t.process_meta.pop(rkey, None)
        m = t.processing["materials"]
        m[rec["out"]] = m.get(rec["out"], 0.0) + out_kg

def cancel_all_process_jobs(t):
    """取消全部在制任务并返还已消耗的输入（kg，调用方负责腾空间）。"""
    recipes = gamedata.PROCESS_RECIPES
    refunded = {}
    for rkey in list(t.process_jobs):
        rec = recipes.get(rkey)
        if rec is not None:
            name = rec["in"]
            meta = t.process_meta.get(rkey, {})
            kg = float(meta.get("in_kg", material_unit_mass_kg(name)))
            refunded[name] = refunded.get(name, 0.0) + kg
        del t.process_jobs[rkey]
        t.process_meta.pop(rkey, None)
    t.manual_recipe = None
    return refunded
