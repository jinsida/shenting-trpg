# -*- coding: utf-8 -*-
"""临时藏身后端骨架（纯状态 API）
=====================================


定位
----
把「PC 临时藏进某个载体（木箱 / 衣柜 / 床底等）」落成 ``state.typed_data``
里的一条**临时记录**，不是永久 place。本模块只做状态读写：

    · ``enter``：接收 SIZ 结果与载体/父级等字段，成功时写一条 active 记录；
    · ``leave``：撤销该 PC 的 active 记录；
    · ``active``：只读当前 PC 的 active 记录；
    · ``snapshot``：只读全部 PC 的 active 映射（便于检查/往返）。

落点
----
扩展类型 ``temporary_hide``，key ``active``::

    {"active": {
        pc_id: {
            "source_entity_id": "item_1",   # 载体实体 id
            "source_kind": "item",          # 载体实体类型（取自实体 type）
            "slot": "inside",               # 藏身槽位
            "parent_id": "place_1",         # 父地点实体 id
            "visible_on_map": True,         # 地图可见性字段（本刀只存不执行）
            "observation_skill": "侦察",    # 箱内观察技能字段（本刀只存不执行）
            "declared_duration": "",        # 声明时长字段（本刀只存不执行）
            "pursuit_luck_roll": False,     # 追索标记字段（本刀只存不执行）
            "round": 0,                     # 进入轮次
            "temporary": True,              # 永久地点为 False；本模块恒 True
        }
    }}

同一 PC 再次 ``enter`` → 覆盖为最新记录；``leave`` 只删该 PC。

宪法依据
--------
· **分工原则**：程序只记「哪一轮、藏在哪个载体的哪个槽位」这一客观状态；
  是否藏、怎么藏、SIZ 是否通过由调用方/KP 判断，本模块不生成叙事。
· **AI 判断权保留**：本模块不预判、不拦截、不接管玩家的藏身意图；SIZ
  结果与载体/父级均由调用方显式传入，本模块只做事后状态记账。
· **有序度**：坏档 / 非 dict 记录按无记录读、不抛；source/parent 找不到
  就返回 reason，不补造实体、不猜替代。
· **剃刀原理**：只加一张 active 表与四个最小读写口，不建场景树、不建
  地图前端、不建骰子逻辑、不新增通用层。
· **开关法**：本模块不注册模块、不接 game_loop / 玩家输入路由 / 提示词
  / 地图；不调用即完全退场，删除本文件不影响既有行为。
· **逻辑锚**：SIZ 失败与引用缺失只返回明确 reason；成功后的字段可经
  ``active`` / ``snapshot`` / 状态快照复算。

本模块不做（约定边界）
------------------------
不创建 / 修改实体、placement、place_tree、scene active；不掷骰；不接
玩家输入路由 / 检定结算 / 地图前端 / KP 退出 / P2b / 召回 / 前缀 / 事实 /
旧档；不创建永久 place。
"""
from __future__ import annotations

MODULE_NAME = "temporary_hide"
STATE_TYPE = "temporary_hide"      # 扩展类型（register_type 幂等）
KEY_ACTIVE = "active"
FIELDS = (
    "source_entity_id",
    "source_kind",
    "slot",
    "parent_id",
    "visible_on_map",
    "observation_skill",
    "declared_duration",
    "pursuit_luck_roll",
    "round",
    "temporary",
)


def _text(value) -> str:
    """标量 → 去首尾空白字符串；None → 空串。"""
    return str(value if value is not None else "").strip()


def _int(value) -> int:
    """轮次规整：不可转 int 按 0（不抛、不猜）。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _ensure_type(state) -> None:
    """注册临时藏身类型（幂等；扩展类型，不进 CORE_STATE_TYPES 冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="临时藏身 active 记录（载体/槽位/父级/可见性/侦察/时长/追索）")


def _read_active(state) -> dict:
    """读取全部 active 记录副本；未注册 / 坏档 / 非 dict → {}（只读防呆）。"""
    try:
        raw = state.get_data(STATE_TYPE, KEY_ACTIVE, {})
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按没有
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for key, value in raw.items():
        if isinstance(value, dict):
            out[str(key)] = dict(value)
    return out


def enter(state, *, pc_id, source_entity_id, parent_id, siz_success,
          slot="inside", visible_on_map=True, observation_skill="侦察",
          declared_duration="", pursuit_luck_roll=False, round_no=0) -> dict:
    """进入临时藏身；成功写 active 记录，返回 ``{ok, record}``。

    规则（约定）：
      · ``siz_success`` 为假 → 立即返回 ``{ok: False, reason: "siz_failed"}``，
        不注册类型、不写 state；
      · ``source_entity_id`` / ``parent_id`` 必须是已存在实体；父级必须
        非空（父地点是临时场景的锚点）；缺失只返回 reason，不补造；
      · 成功 → 在 ``typed_data.temporary_hide.active[pc_id]`` 写一条记录；
        同 PC 再次进入覆盖旧记录；
      · 不创建 / 修改实体、placement、place_tree、scene active；不掷骰。
    """
    if not siz_success:
        return {"ok": False, "reason": "siz_failed"}

    pc = _text(pc_id)
    if not pc:
        return {"ok": False, "reason": "pc_missing"}
    source = _text(source_entity_id)
    parent = _text(parent_id)
    try:
        source_ent = state.get_entity(source) if source else None
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按不存在
        source_ent = None
    if source_ent is None:
        return {"ok": False, "reason": "source_entity_missing"}
    try:
        parent_ent = state.get_entity(parent) if parent else None
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按不存在
        parent_ent = None
    if parent_ent is None:
        return {"ok": False, "reason": "parent_entity_missing"}

    record = {
        "source_entity_id": source,
        "source_kind": _text(source_ent.get("type")),
        "slot": _text(slot),
        "parent_id": parent,
        "visible_on_map": bool(visible_on_map),
        "observation_skill": _text(observation_skill),
        "declared_duration": _text(declared_duration),
        "pursuit_luck_roll": bool(pursuit_luck_roll),
        "round": _int(round_no),
        "temporary": True,
    }
    active_map = _read_active(state)
    active_map[pc] = record
    _ensure_type(state)
    state.set_data(STATE_TYPE, KEY_ACTIVE, active_map, source=MODULE_NAME)
    return {"ok": True, "record": dict(record)}


def leave(state, *, pc_id) -> dict:
    """撤销该 PC 的 active 记录；不存在 → ``not_hidden``（不写）。"""
    pc = _text(pc_id)
    if not pc:
        return {"ok": False, "reason": "pc_missing"}
    active_map = _read_active(state)
    if pc not in active_map:
        return {"ok": False, "reason": "not_hidden"}
    removed = active_map.pop(pc)
    _ensure_type(state)
    state.set_data(STATE_TYPE, KEY_ACTIVE, active_map, source=MODULE_NAME)
    return {"ok": True, "record": dict(removed)}


def active(state, pc_id) -> dict:
    """只读当前 PC 的 active 记录；无记录 / 坏档 → {}（不抛）。"""
    pc = _text(pc_id)
    if not pc:
        return {}
    record = _read_active(state).get(pc)
    return dict(record) if isinstance(record, dict) else {}


def snapshot(state) -> dict:
    """只读全部 active 映射副本 ``{pc_id: record}``；无记录 / 坏档 → {}。"""
    return _read_active(state)
