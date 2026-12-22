# -*- coding: utf-8 -*-
"""A4.4 工具调用 → 原语事件桥（observe-only，2026-12-12）
=========================================================

把引擎既有的工具调用映射成 ``event_schema`` 认可的原语事件，校验通过后
只写一条 ``bus.trace("event_runtime", ...)`` 事件日志。**本模块不 apply、
不写 StateStore、不产叙事、不改任何行为**——它是事件运行时的观测入口，
不是状态入口。

映射表（首批 6 类事件 / 8 个工具）
----------------------------------
======  ==========================  ==================================
工具名  事件 type                   字段（事件字段 ← 工具参数键）
======  ==========================  ==================================
trunk__change_hp        change_hp        delta ← delta
trunk__add_possession   acquire_item     item_name ← name
gen__acquire_item       acquire_item     item_name ← item_name
gen__advance_time       advance_time     action_type ← action_type
gen__register_entity    register_entity  name ← name, etype ← etype
gen__register_clue      register_clue    name ← name
coc__offer_dice         check_request    skill ← skill, difficulty ← difficulty
coc__check              check_request    skill ← skill, difficulty ← difficulty
======  ==========================  ==================================

参数白名单：只取上表列出的键，工具参数里的其它键（含 ``reason`` 等叙事
依据）不进入事件。这样既不会把 ``inventory`` 一类最终状态字段带进事件，
也让事件形状只由本表决定。

返回形态
--------
``tool_call_to_event(name, args, result=None)``::

    合法 → dict（已过 ``validate_event`` 的事件副本）
    不合法 / 未知工具 / args 非对象 → None

``tool_call_to_event_checked(name, args, result=None)``::

    {"ok": bool, "errors": [str], "event": dict|None}

``observe_tool_call(bus, name, args, result=None)``::

    合法 → 事件 dict（并写一条事件日志）
    不合法 / 未知工具 → None（不写日志）

``result`` 参数保留在签名里但不参与映射：本批 observe-only 只记录
「发生过一次操作」，不判工具成败、不读结果值——成败属于后续 apply 层
（A4.5+）。同一 args 在 result 成功/失败下产出同一事件，这是刻意约束。

宪法依据
--------
· 分工原则：程序只做客观映射与形状校验，不判叙事应该；本模块不产叙事。
· AI 判断权保留：引擎只记录 AI 发起的工具操作，不预判、不接管、不兜底。
· 开关法：生产路径经 game_loop 的可选 import 调用；删除本文件或注释掉
  调用点，引擎行为逐字不变（事件日志消失，文本/状态/事件序不受影响）。
· 剃刀原理：单表驱动、纯函数、无缓存、无 IO、无模型；仅标准库 + schema。
· 盲 AI 原则：不注入提示词、不注册工具、不向 AI 输出系统词。
· 有序度：非 dict / 未知工具 / 非法字段一律返回 None/errors，不抛异常；
  事件日志写失败也只吞异常，不阻塞回合。

边界
----
· 不写状态、不产叙事、不读 StateStore / history / 提示词；
· 不做 apply：不执行变更、不删工具、不改文本；只回答「这次调用对应哪条
  原语事件、形状是否合法」。
"""
from __future__ import annotations

import json

from engine.event_schema import validate_event

# 事件日志的 trace 坐标（单点定义，测试与消费方按常量对齐）。
TRACE_MODULE = "event_runtime"
TRACE_EVENT = "event"

# 工具名 → (事件 type, ((事件字段, 工具参数键), ...))
# 元组顺序即事件字段写入顺序，保证日志形状稳定、可逐字对比。
_TOOL_MAPPINGS: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "trunk__change_hp": (
        "change_hp",
        (("delta", "delta"),),
    ),
    "trunk__add_possession": (
        "acquire_item",
        (("item_name", "name"),),
    ),
    "gen__acquire_item": (
        "acquire_item",
        (("item_name", "item_name"),),
    ),
    "gen__advance_time": (
        "advance_time",
        (("action_type", "action_type"),),
    ),
    "gen__register_entity": (
        "register_entity",
        (("name", "name"), ("etype", "etype")),
    ),
    "gen__register_clue": (
        "register_clue",
        (("name", "name"),),
    ),
    "coc__offer_dice": (
        "check_request",
        (("skill", "skill"), ("difficulty", "difficulty")),
    ),
    "coc__check": (
        "check_request",
        (("skill", "skill"), ("difficulty", "difficulty")),
    ),
}

# 首批映射覆盖的工具名（测试/审计按此集合对表）。
MAPPED_TOOLS: tuple[str, ...] = tuple(_TOOL_MAPPINGS)


def _checked(ok: bool, errors: list[str], event) -> dict:
    return {"ok": bool(ok), "errors": list(errors), "event": event}


def tool_call_to_event_checked(name, args, result=None) -> dict:
    """映射 + ``validate_event`` 校验，返回 ``{"ok","errors","event"}``。

    纯函数：不修改 ``name`` / ``args`` / ``result``，不写状态、不写日志。
    ``result`` 不参与映射（observe-only 只记录操作，不判成败）。
    """
    if not isinstance(name, str) or name not in _TOOL_MAPPINGS:
        return _checked(False, [f"unknown_tool: {name!r}"], None)
    if not isinstance(args, dict):
        return _checked(False, ["args_not_object"], None)

    event_type, fields = _TOOL_MAPPINGS[name]
    event: dict = {"type": event_type}
    for event_field, arg_key in fields:
        if arg_key in args:
            event[event_field] = args[arg_key]

    verdict = validate_event(event)
    if not verdict["ok"]:
        return _checked(False, verdict["errors"], None)
    return _checked(True, [], verdict["event"])


def tool_call_to_event(name, args, result=None) -> dict | None:
    """工具调用 → 合法原语事件；不合法 / 未知工具 / args 非对象 → ``None``。

    合法时返回**新 dict**（``validate_event`` 的副本），可直接 JSON 序列化。
    """
    return tool_call_to_event_checked(name, args, result)["event"]


def observe_tool_call(bus, name, args, result=None) -> dict | None:
    """observe-only 入口：合法事件写一条 ``bus.trace`` 日志并返回事件。

    · 只有 ``validate_event`` 通过的事件才落日志；未知工具/非法事件返回 None
      且不落日志（避免日志里出现半条坏事件）；
    · 日志 detail 是 JSON：``{"tool": 工具名, "event": 事件}``；
    · ``bus.trace`` 异常（含 bus 缺失）一律吞掉——事件运行时故障不得阻塞回合。
    """
    checked = tool_call_to_event_checked(name, args, result)
    event = checked["event"]
    if event is None:
        return None
    payload = {"tool": name, "event": event}
    try:
        bus.trace(TRACE_MODULE, TRACE_EVENT,
                  json.dumps(payload, ensure_ascii=False, sort_keys=True))
    except Exception:
        pass  # 观测是旁路：写日志失败不影响任何行为
    return event
