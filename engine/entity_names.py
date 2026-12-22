# -*- coding: utf-8 -*-
"""entity_id → 显示名投影（只读，engine 层，零 coc import）。

背景
----
`core.possessions` 只存 entity_id，
显示 / 提示词 / 事实清单的「名字」由实体表 `core.name` 投影得到。本模块是
「ID → 名字」的唯一实现，位于 engine 层——`engine/` 不得反向 import `coc/`，
而 fact_sheet / game_loop 都在 engine 层消费。

`coc/inventory.names(state, pc)` 复用本模块（coc→engine 是合法方向），
所以事实清单、角色卡、物品栏 UI 看到的是同一套投影语义。

语义
----
· 值本身就是实体表里存在的 entity_id → 取该实体 `data.core.name`；
· 缺失 / 空名 / 读失败 → **回退原值**（缺失回退 ID）；
· 空值跳过；不做别名解析、不做大小写归一（那是 item_identity 的事）。

设计取向
--------
· 分工原则：程序管客观投影（entity_id 对应哪条实体、名字是什么），
  不判断「这件东西该叫什么」；
· 有序度：读坏档按「回退原值」处理，不抛异常、不阻断本轮；
· 剃刀原理：只加一个只读投影函数，不建缓存、不建索引；
· 盲 AI 原则：本模块不注入、不注册工具、不向 AI 输出系统词。
"""
from __future__ import annotations


def entity_name(state, entity_id) -> str:
    """单个 entity_id 的显示名（查不到 → 空串；读失败 → 空串）。只读。"""
    eid = str(entity_id if entity_id is not None else "").strip()
    if not eid:
        return ""
    ent = None
    try:
        getter = getattr(state, "get_entity", None)
        if callable(getter):
            ent = getter(eid)
    except Exception:      # noqa: BLE001 - 只读防呆：坏档按没有处理
        ent = None
    if not isinstance(ent, dict):
        # 兼容只提供 list_entities 的只读替身（测试假 state / 快照适配）
        try:
            lister = getattr(state, "list_entities", None)
            if callable(lister):
                for row in (lister(only_world=False) or []):
                    if isinstance(row, dict) and str(row.get("id") or "") == eid:
                        ent = row
                        break
        except Exception:      # noqa: BLE001 - 只读防呆
            ent = None
    if not isinstance(ent, dict):
        return ""
    core = ((ent.get("data") or {}).get("core") or {})
    return str(core.get("name") if core.get("name") is not None else "").strip()


def display_names(state, values) -> list[str]:
    """entity_id 列表 → 显示名列表（缺失回退原 ID；空值跳过）。只读。"""
    out: list[str] = []
    for value in (values or []):
        raw = str(value if value is not None else "").strip()
        if not raw:
            continue
        out.append(entity_name(state, raw) or raw)
    return out


def display_names_from_entities(entities, values) -> list[str]:
    """快照实体表（{id: entity}）→ 显示名列表（main.py 存档详情只读面用）。

    语义与 `display_names` 一致：存在的实体取 `core.name`，否则回退原值。
    """
    table = entities if isinstance(entities, dict) else {}
    out: list[str] = []
    for value in (values or []):
        raw = str(value if value is not None else "").strip()
        if not raw:
            continue
        ent = table.get(raw)
        name = ""
        if isinstance(ent, dict):
            core = ((ent.get("data") or {}).get("core") or {})
            name = str(core.get("name") if core.get("name") is not None else "").strip()
        out.append(name or raw)
    return out
