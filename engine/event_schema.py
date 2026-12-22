# -*- coding: utf-8 -*-
"""A4.3 原语事件 schema / envelope 校验（2026-12-12）
====================================================

把「KP 叙事 → typed events」的 JSON 形状固定下来：
``validate_event`` 校验单条原语，``validate_envelope`` 校验一轮输出
``{"narrative", "events", "check_request", "outcome_claim"}``。

核心口径（约定 §一）
----------------------
**原语是操作（+），不是结果（C）**：``change_hp(delta=-3)`` 合法；
``hp=7`` / ``inventory=[...]`` / ``current_location=...`` 这种「最终状态」
一律拒绝——状态只能由程序按操作演算，不能由叙事直接宣布结果。

事件表（必填字段对齐引擎现有工具 schema）
-----------------------------------------
======  ==========================================  ============================
type    必填字段                                    对齐来源
======  ==========================================  ============================
item_appeared     item_name: str（brief 可选；     沙盒叙事造物（2026-12-13 拆分）
                  place 可选=指定落点场景）
acquire_item      item_name: str                      gen__acquire_item（只收已登记物品）
drop_item         item_name: str                      对应 trunk__add_possession 的反向
change_hp         delta: 非零 int；可选 injury_key /   trunk__change_hp
                  evidence（均非空 str）
change_san        delta: 非零 int                     SAN 结算同口径
change_mp delta: 非零 int MP 结算
advance_time      action_type: brief/substantial/     gen__advance_time
                  long_travel
change_location   place: str                          gen__note_location
register_entity   name: str, etype: npc/item/place/   gen__register_entity
                  unknown
register_clue     name: str                           gen__register_clue
check_request     skill: str（difficulty 可选          coc__offer_dice
                  常规/困难/极难）
outcome_claim     claimed: 枚举                       A1 接口 AI 契约 §2
move              to: str                             loc__move / 移动原语
open              target: str                         动作原语
======  ==========================================  ============================

``check_request`` / ``outcome_claim`` 也允许作为 envelope 的独立字段出现；
独立字段不带 ``type`` 时按对应类型校验，带了则必须一致。

``item_appeared`` 与 ``acquire_item`` 的分工（2026-12-13）
--------------------------------------------------------
· ``item_appeared``：KP 叙事把一件物品**放进世界**（建 item 实体、归落点场景
  ——``place`` 优先，否则当前场景）；
  **不等于**玩家获得——schema 层只判形状，是否入栏由 apply 决定。
· ``acquire_item``：玩家**获得**一件**已登记**的物品；apply 对未登记物品回
  ``ok=False reason=item_not_registered``。
· 两者都带 ``item_name``（非空 str）；``item_appeared`` 另有可选 ``brief``
  （实体简述）与 ``place``（**指定落点场景**：place 实体 id 或精确名；不给则用
  当前场景；无当前场景 → apply 拒，schema 层只查形状）。

``item_appeared`` 的场景绑定（2026-12-13）
-----------------------------------------
· ``place`` 可选：本层只查「若给则非空 str / 显式 null = 未提供」，不解析、
  不判场景是否存在（形状层不读 StateStore）；
· 解析与拒绝在 ``coc.event_apply``：``place`` 优先（必须解析成已登记 place 实体）
  → 场景指针 → ``clock.now.place``；无场景 → ``ok=False reason=no_current_scene``，
  ``place`` 无效 → ``ok=False reason=invalid_place``；两条都**零写入**、不建实体。

``change_hp`` 的受伤举证字段（2026-12-13，约定
------------------------------------------------------
· ``injury_key`` / ``evidence`` 可选，二者存在时必须是非空 str（显式 None 视为未提供）；
· 形状层只放行这两个字段，**不要求**它们存在——缺证据/重复由工具层
  ``trunk_tools.change_hp`` 判定；apply 只在事件带 ``injury_key``/``evidence``
  且 ``delta < 0`` 时，于同一事务把 claim 落进 ``injury_claims``；
· 依据：结构层只判「字段形状」，不判伤情真假（分工原则 / AI 判断权保留）。

禁用字段（结果值，不是操作值）
------------------------------
``hp / san / inventory / possessions / current_location / location``
只要作为字段名出现就拒绝；扫描是**递归**的（``payload.hp`` 同样拒绝）
且键名大小写不敏感（``HP`` 同拒）。``location`` 被禁，所以地点操作用
``place`` / ``to``，不用 ``location``。

返回形态
--------
``validate_event(ev)``::

    {"ok": bool, "errors": [str], "event": dict|None, "envelope": dict|None}

``event`` 与 ``envelope`` 同值（后者是约定要求的结果键名，前者是语义别名）；
``ok=False`` 时两者都是 ``None``（fail-closed，调用方拿不到半条坏事件）。

``validate_envelope(raw)``::

    {"ok": bool, "errors": [str], "envelope": dict|None}

``raw`` 可以是 dict，也可以是 JSON 文本（str / bytes / bytearray）。
``ok=False`` 时 ``envelope=None``；``errors`` 每条为 ``code: detail`` 字符串，
事件错误带下标前缀 ``events[2].missing_field: item_name``。

宪法依据
--------
· 分工原则：程序只判「形状是否合法」（type / 字段 / 禁用字段），
  不判事件内容真假、不判成败、不写状态；AI 管叙事应该。
· AI 判断权保留：schema 放行「操作」，拒绝「结果」；要不要执行、
  执行成不成功，不在本层决定。
· 剃刀原理：单表驱动、纯函数、无缓存、无模型、无 IO。
· 开关法：生产路径不 import 本模块时引擎行为逐字不变；删除本文件即退场。
· 盲 AI 原则：不注入提示词、不注册工具、不向 AI 输出系统词。
· 有序度：非 JSON / 非 dict / 未知 type 返回错误，不抛异常。

边界
----
· 不写状态、不产叙事、不读 StateStore / history / 提示词；
· 不接 KP / 引擎 / 工具网关；仅标准库（``json``）；
· 不做 apply：本模块只回答「这条事件形状对不对」，不回答「该不该落库」。
"""
from __future__ import annotations

import json

# ============================================================
# 事件类型白名单（顺序即约定列举顺序，便于人读与逐项对表）
# ============================================================
EVENT_TYPES: tuple[str, ...] = (
    "item_appeared",
    "acquire_item",
    "drop_item",
    "change_hp",
    "change_san",
    "change_mp",
    "advance_time",
    "change_location",
    "register_entity",
    "register_clue",
    "check_request",
    "outcome_claim",
    "move",
    "open",
)
_EVENT_TYPE_SET = frozenset(EVENT_TYPES)

# 最终状态字段：出现即拒（结果值不是操作值）。
FORBIDDEN_STATE_FIELDS: tuple[str, ...] = (
    "hp",
    "san",
    "inventory",
    "possessions",
    "current_location",
    "location",
)
_FORBIDDEN_STATE_SET = frozenset(FORBIDDEN_STATE_FIELDS)

# ============================================================
# 每类事件的字段约束
# ============================================================
# 必填字段（只查存在；存在性之外的类型/取值约束见下面三张表）。
_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "item_appeared": ("item_name",),
    "acquire_item": ("item_name",),
    "drop_item": ("item_name",),
    "change_hp": ("delta",),
    "change_san": ("delta",),
    "change_mp": ("delta",),
    "advance_time": ("action_type",),
    "change_location": ("place",),
    "register_entity": ("name", "etype"),
    "register_clue": ("name",),
    "check_request": ("skill",),
    "outcome_claim": ("claimed",),
    "move": ("to",),
    "open": ("target",),
}

# 非空字符串字段。
_NONEMPTY_STR_FIELDS: dict[str, tuple[str, ...]] = {
    "item_appeared": ("item_name", "brief", "place"),
    "acquire_item": ("item_name",),
    "drop_item": ("item_name",),
    # 受伤举证（可选）：存在就必须是非空 str；缺失/显式 None 不在这里拦。
    "change_hp": ("injury_key", "evidence"),
    "change_location": ("place",),
    "register_entity": ("name",),
    "register_clue": ("name",),
    "check_request": ("skill",),
    "move": ("to",),
    "open": ("target",),
}

# 非零整数字段（bool 是 int 子类，必须单独排除）。
_NONZERO_INT_FIELDS: dict[str, tuple[str, ...]] = {
    "change_hp": ("delta",),
    "change_san": ("delta",),
    "change_mp": ("delta",),
}

# 枚举字段：required 的字段缺失时已另有 missing_field，这里只查存在值。
_ENUM_FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    "advance_time": {
        "action_type": ("brief", "substantial", "long_travel"),
    },
    "register_entity": {
        "etype": ("npc", "item", "place", "unknown"),
    },
    "check_request": {
        # difficulty 可选；显式 None 视为未提供。
        "difficulty": ("常规", "困难", "极难"),
    },
    "outcome_claim": {
        # 取值与 A1 接口 AI 契约 §2 的 claimed 枚举一致。
        "claimed": (
            "success",
            "failure",
            "great_success",
            "great_failure",
            "check_pass",
            "check_fail",
            "not_passed",
        ),
    },
}

# envelope 四键；缺键即错（约定给定的形状）。
_ENVELOPE_KEYS: tuple[str, ...] = (
    "narrative",
    "events",
    "check_request",
    "outcome_claim",
)


# ============================================================
# 小工具
# ============================================================
def _is_nonempty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_nonzero_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value != 0


def _forbidden_errors(node, path: str = "") -> list[str]:
    """递归找禁用字段名；返回带路径的错误（``payload.hp`` / ``events.hp``）。"""
    errors: list[str] = []
    if isinstance(node, dict):
        for key, child in node.items():
            if isinstance(key, str) and key.lower() in _FORBIDDEN_STATE_SET:
                errors.append(f"forbidden_state_field: {path}{key}")
            errors.extend(_forbidden_errors(child, f"{path}{key}."))
    elif isinstance(node, (list, tuple)):
        for index, child in enumerate(node):
            errors.extend(_forbidden_errors(child, f"{path}{index}."))
    return errors


def _required_errors(event_type: str, event: dict) -> list[str]:
    """按事件类型查必填、类型与枚举。"""
    errors: list[str] = []

    for field in _REQUIRED_FIELDS.get(event_type, ()):
        if field not in event:
            errors.append(f"missing_field: {field}")

    for field in _NONEMPTY_STR_FIELDS.get(event_type, ()):
        if field not in event:
            continue
        # 可选字段允许显式 None（= 未提供），与可选枚举同口径；必填字段已另行拦缺失。
        if event[field] is None and field not in _REQUIRED_FIELDS.get(event_type, ()):
            continue
        if not _is_nonempty_str(event[field]):
            errors.append(f"invalid_field: {field} (expected non-empty str)")

    for field in _NONZERO_INT_FIELDS.get(event_type, ()):
        if field in event and not _is_nonzero_int(event[field]):
            errors.append(f"invalid_field: {field} (expected non-zero int)")

    for field, allowed in _ENUM_FIELDS.get(event_type, {}).items():
        if field not in event:
            continue
        # 可选枚举允许显式 None（= 未提供）；必填字段已由上面拦缺失。
        if event[field] is None and field not in _REQUIRED_FIELDS.get(event_type, ()):
            continue
        if event[field] not in allowed:
            errors.append(f"invalid_enum: {field}={event[field]!r}")

    return errors


def _event_result(ok: bool, errors: list[str], event) -> dict:
    """单事件结果：event / envelope 同值（fail 时都为 None）。"""
    return {
        "ok": bool(ok),
        "errors": list(errors),
        "event": event,
        "envelope": event,
    }


def _envelope_result(ok: bool, errors: list[str], envelope) -> dict:
    return {
        "ok": bool(ok),
        "errors": list(errors),
        "envelope": envelope,
    }


# ============================================================
# 公开入口 1：单条事件
# ============================================================
def validate_event(ev) -> dict:
    """校验一条原语事件。

    返回 ``{"ok", "errors", "event", "envelope"}``；``ok=False`` 时
    ``event`` / ``envelope`` 为 ``None``。纯函数：不修改入参、不写状态。
    """
    if not isinstance(ev, dict):
        return _event_result(False, ["event_not_object"], None)

    errors: list[str] = []

    event_type = ev.get("type")
    if not isinstance(event_type, str) or not event_type.strip():
        errors.append("missing_field: type")
    elif event_type not in _EVENT_TYPE_SET:
        errors.append(f"unknown_event_type: {event_type}")

    # 禁用字段与 type 是否合法无关，一律先扫（hp=7 + 未知 type 报两条）。
    errors.extend(_forbidden_errors(ev))

    if isinstance(event_type, str) and event_type in _EVENT_TYPE_SET:
        errors.extend(_required_errors(event_type, ev))

    if errors:
        return _event_result(False, errors, None)

    return _event_result(True, [], dict(ev))


# ============================================================
# 公开入口 2：一轮 envelope
# ============================================================
def _validate_tagged(value, expected_type: str) -> tuple[dict | None, list[str]]:
    """校验 envelope 的独立 check_request / outcome_claim 字段。

    对象没写 ``type`` 时按 ``expected_type`` 补一个**临时** type 再校验；
    返回的仍是原对象副本（不把补的 type 写进结果 envelope）。
    """
    if not isinstance(value, dict):
        return None, [f"invalid_key: {expected_type} (expected object|null)"]

    candidate = dict(value)
    declared = candidate.get("type")
    if declared is None:
        candidate["type"] = expected_type
    elif declared != expected_type:
        return None, [f"type_mismatch: {expected_type} (got {declared})"]

    result = validate_event(candidate)
    if not result["ok"]:
        return None, list(result["errors"])
    return dict(value), []


def validate_envelope(raw) -> dict:
    """校验一轮输出 envelope。

    ``raw`` 可以是 dict，也可以是 JSON 文本（str / bytes / bytearray）。
    返回 ``{"ok", "errors", "envelope"}``；``ok=False`` 时 ``envelope=None``。
    纯函数：不修改入参、不写状态、不产叙事。
    """
    errors: list[str] = []

    data = raw
    if isinstance(raw, (str, bytes, bytearray)):
        try:
            data = json.loads(raw)
        except ValueError as exc:
            return _envelope_result(False, [f"invalid_json: {exc}"], None)

    if not isinstance(data, dict):
        return _envelope_result(False, ["envelope_not_object"], None)

    for key in _ENVELOPE_KEYS:
        if key not in data:
            errors.append(f"missing_key: {key}")

    narrative = data.get("narrative")
    if "narrative" in data and not isinstance(narrative, str):
        errors.append("invalid_key: narrative (expected str)")

    events = data.get("events")
    if "events" in data and not isinstance(events, list):
        errors.append("invalid_key: events (expected list)")

    normalized_events: list[dict] = []
    if isinstance(events, list):
        for index, event in enumerate(events):
            result = validate_event(event)
            if result["ok"]:
                normalized_events.append(result["event"])
            else:
                errors.extend(
                    f"events[{index}].{error}" for error in result["errors"]
                )

    check_request = data.get("check_request")
    if "check_request" in data and check_request is not None:
        _, cr_errors = _validate_tagged(check_request, "check_request")
        errors.extend(f"check_request.{error}" for error in cr_errors)

    outcome_claim = data.get("outcome_claim")
    if "outcome_claim" in data and outcome_claim is not None:
        _, oc_errors = _validate_tagged(outcome_claim, "outcome_claim")
        errors.extend(f"outcome_claim.{error}" for error in oc_errors)

    if errors:
        return _envelope_result(False, errors, None)

    envelope = {
        "narrative": narrative,
        "events": normalized_events,
        "check_request": dict(check_request) if check_request is not None else None,
        "outcome_claim": dict(outcome_claim) if outcome_claim is not None else None,
    }
    return _envelope_result(True, [], envelope)
