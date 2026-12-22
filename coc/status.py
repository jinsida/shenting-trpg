"""统一状态（status）—— PC `core.conditions` 的通用状态读写面。


语义
----
· 一个状态 = 一条记录；``kind`` 只区分两类：``condition`` / ``equipment``。
· 存储沿用 PC 实体 ``data.core.conditions``（与 ``coc.conditions`` 同一张表、
  同一个写入面 ``StateStore.update_entity``），不另建存储、不建实体。
· 旧四键记录 ``name / source / added_at / round``（无 ``kind``）读出时归一为
  ``kind="condition"``；写回只在 add / remove 时整表落库，读面无副作用。
· ``equipment`` 记录带 ``kind / value / item_id / data``；``item_id`` 只是
  字符串引用，本模块不查、不改、不建物品实体。
· 唯一性按 ``(kind, code)``：同 kind 同 code 重复 ``add`` 幂等（返回 ``False``，
  不追加、不改写第一条记录）。
· ``active`` 默认 ``True``；旧记录缺该键视为 ``True``。``list_status`` 默认只列
  active，``has_status`` 只认 active；``active_only=False`` 可列全部。
· 坏形态（无 PC / 空名 / 非法 kind / 存储非 list）按空 / ``False``，不抛新异常。

宪法依据
--------
· **分工原则**：程序管客观是否（状态在不在、值是什么），AI 管叙事应该
  （怎么来、怎么演），本模块不判断状态语义。
· **程序=物理支柱**：状态是否存在、装备是否在身是客观事实，写入面强制；读面只读。
· **有序度**：坏形态按空 / 跳过读，不抛新异常；无 PC 读空、写 ``False``。
· **剃刀原理**：只加 list / has / add / remove 四个最小面；不做持续时间、叠加、
  装备穿脱效果、中毒 tick、规则/提示词接线。
· **开关法**：纯函数模块，不注册模块、不接 game_loop、不注入提示词；
  不调用即完全退场。

本模块不做（约定边界）
------------------------
· 不做中毒 tick / 装备穿脱效果；
· 不自动从叙事提取“脱鞋”；
· 不建实体、不抢条目、不改 fact / adjudication / fact_sheet 状态投影；
· 不接规则引擎 / 提示词 / game_loop。
"""
from __future__ import annotations

import copy
import time

from coc import conditions

KINDS = ("condition", "equipment")

_CONDITION = "condition"
_EQUIPMENT = "equipment"


def _kind_of(rec) -> str:
    """记录 kind 规整：未知/缺失 → condition（旧四键记录归一）。"""
    if not isinstance(rec, dict):
        return _CONDITION
    kind = rec.get("kind")
    return kind if kind in KINDS else _CONDITION


def _is_active(rec) -> bool:
    """active 缺省视为 True；只有显式 False 才算停用。"""
    return rec.get("active", True) is not False


def _normalize(rec) -> dict:
    """输出副本：补 ``kind``；equipment 补齐 value / item_id / data 缺省键。

    只改返回值，不改存储；旧四键 condition 记录输出带 ``kind="condition"``。
    """
    out = copy.deepcopy(rec)
    kind = _kind_of(out)
    out["kind"] = kind
    if kind == _EQUIPMENT:
        out.setdefault("value", True)
        out.setdefault("item_id", "")
        out.setdefault("data", None)
    return out


def list_status(state, kind=None, active_only=True) -> list[dict]:
    """列出 PC 当前状态（记录副本，保序）；过滤 ``kind`` / active。

    · 无 PC / 非法 kind → 空列表；只读，不写状态。
    · 旧四键记录归一为 ``kind="condition"``。
    """
    if kind is not None and kind not in KINDS:
        return []
    pc = conditions._pc(state)
    if pc is None:
        return []
    out: list[dict] = []
    for rec in conditions._records(pc):
        rec_kind = _kind_of(rec)
        if kind is not None and rec_kind != kind:
            continue
        if active_only and not _is_active(rec):
            continue
        out.append(_normalize(rec))
    return out


def has_status(state, code, kind=None) -> bool:
    """PC 是否带有该 code 的 active 状态（可限定 kind）。只读。"""
    key = conditions._key(code)
    if not key:
        return False
    if kind is not None and kind not in KINDS:
        return False
    for rec in list_status(state, kind=kind, active_only=True):
        if conditions._key(rec.get("name")) == key:
            return True
    return False


def add_status(state, code, kind="condition", value=True, item_id="", data=None,
               source="", round_no=0, active=True) -> bool:
    """添加一条状态；返回是否真的写入。

    · 空名 / 非法 kind / 无 PC → ``False``（不写）；
    · 同 kind 同 code 已存在 → ``False``（幂等，不追加、不改写既有记录）；
    · 成功 → 追加一条带 ``kind / value / item_id / data / name / source /
      added_at / round / active`` 的记录并返回 ``True``；
    · 不建实体，不查改 ``item_id`` 指向的物品。
    """
    key = conditions._key(code)
    if not key or kind not in KINDS:
        return False
    pc = conditions._pc(state)
    if pc is None:
        return False
    records = conditions._records(pc)
    for rec in records:
        if _kind_of(rec) == kind and conditions._key(rec.get("name")) == key:
            return False
    records.append({
        "name": key,
        "kind": kind,
        "value": value,
        "item_id": str(item_id if item_id is not None else ""),
        "data": copy.deepcopy(data),
        "source": str(source if source is not None else ""),
        "added_at": time.time(),
        "round": round_no,
        "active": bool(active),
    })
    conditions._write(state, pc, records, source or "status")
    return True


def remove_status(state, code, kind=None) -> bool:
    """移除该 code 的状态；返回是否真的删掉了记录。

    · 空名 / 非法 kind / 无 PC / 不存在 → ``False``（不写）；
    · ``kind=None`` 删所有 kind 下同 code 的记录；指定 kind 只删该 kind；
    · 存在 → 删掉全部匹配记录，其余保序，返回 ``True``。
    """
    key = conditions._key(code)
    if not key:
        return False
    if kind is not None and kind not in KINDS:
        return False
    pc = conditions._pc(state)
    if pc is None:
        return False
    records = conditions._records(pc)
    kept = [
        rec for rec in records
        if not (conditions._key(rec.get("name")) == key
                and (kind is None or _kind_of(rec) == kind))
    ]
    if len(kept) == len(records):
        return False
    conditions._write(state, pc, kept, source="status")
    return True
