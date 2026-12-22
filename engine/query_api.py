# -*- coding: utf-8 -*-
"""A2 只读查询 API（2026-12-12）
=============================

给 KP / 接口 AI 一个「追索人物、物品、地点、线索」的只读面；写仍归程序。
本模块只读 StateStore 的公开读口，把已登记状态投影成摘要字典。

接口
----
``QueryAPI(state)``

``self_state()``
    PC 的姓名 / HP / SAN / 技能 / 物品 / 状态（只读摘要）。
    返回 ``{"found": True, "id", "name", "hp", "hp_max", "san", "san_max",
    "mp", "skills", "possessions", "status"}``；
    物品 ``possessions`` 形如 ``[{"id": 实体ID, "name": 显示名}]``，
    实体缺失时 name 回退原 ID（与 engine/entity_names 同口径）；
    无 PC → ``{"found": False, "reason": "no_pc"}``；
    多 PC 且地基 ``pc_id`` 无法唯一定位 → ``{"found": False,
    "reason": "ambiguous_pc"}``（不猜）。

``entity(kind, ref)``
    kind = ``person``（pc/npc）| ``item`` | ``place``；按 **ID 或 core.name**
    查（名称去首尾空白后精确匹配，不做别名/大小写归一）。
    返回 ``{"found": True, "id", "type", "name", "brief", "placement",
    "status"}``；
    未知 / 空引用 / 类型不匹配 / 歧义 →
    ``{"found": False, "reason": ...}``（歧义另带 ``candidates`` 实体 ID 列表）。

``clues(keyword="")``
    从已登记 ``clue``（线索板 board）与 ``entity_entry``（实体条目，
    仅 active 条目）读摘要，按 keyword 在名称 / 内容 / 引文 / 实体名上做
    大小写不敏感子串过滤（空 keyword = 全部）。
    返回 ``{"found": True, "keyword", "count", "items": [...]}``；
    无任何已登记 → ``found=False, reason="no_clues"``；
    有登记但 keyword 无命中 → ``found=False, reason="no_match"``。

条目 ``items`` 元素：
  · 线索板：``{"source": "clue", "id", "name", "content", "prereqs",
    "is_counter", "counter_layer", "linked_entity", "round"}``；
  · 实体条目：``{"source": "entity_entry", "entity_id", "entity_type",
    "entity_name", "entry_id", "kind", "content", "quote", "round"}``。

宪法依据
--------
· 分工原则：程序只把**已登记**的客观状态原样读出；不做「这个名字指谁」的
  语义消解（名称精确匹配，不做别名猜测），不产叙事。
· AI 判断权保留：本模块给事实，不给结论；线索是什么、要不要追，仍由 AI 判。
· 盲 AI 原则：不注册工具、不注入上下文、不向 AI 输出系统词；本模块只被
  程序侧按需调用。
· 剃刀原理：只加三个只读方法，不建索引、不做缓存、不复制 coc 的数据模型；
  知识范围以 StateStore 现有读口为限。
· 开关法：本模块不是独立开关模块；不接入任何订阅/注入路径，删除本文件即
  完全退场（引擎零改动）。
· 有序度：读坏档按「没有 / 缺省」处理（缺字段给空值、不判真假），不把坏档
  放大成整轮失败；不追求全量（已删实体的遗留条目不在查询面）。

边界（约定 §一.3）
--------------------
· 不 import ``coc`` / ``main`` / ``engine.state_store``，只用传入 state 的公开
  只读方法（get/list/get_data/snapshot 之一并不需要——本模块不调用 snapshot）；
· 不写 StateStore、不 append_event、不写审计、不产叙事；
· 不接 KP 工具、不改提示词、不改引擎行为；不打包。
"""
from __future__ import annotations

import copy

# kind → 允许的实体类型（person 同时覆盖 PC 与 NPC）
_PERSON_TYPES: tuple[str, ...] = ("pc", "npc")
_KIND_TYPES: dict[str, tuple[str, ...]] = {
    "person": _PERSON_TYPES,
    "item": ("item",),
    "place": ("place",),
}
_KNOWN_KINDS: tuple[str, ...] = tuple(_KIND_TYPES)


# ============================================================
# 防御式取值（只读投影，不改写任何存储值）
# ============================================================
def _as_dict(value) -> dict:
    """dict 原样返回，其余类型当空字典（坏档容错，不抛异常）。"""
    return value if isinstance(value, dict) else {}


def _as_text(value) -> str:
    """任意值 → str（None → ""）；不做 strip，保留存档原文。"""
    return "" if value is None else str(value)


def _as_name(value) -> str:
    """匹配用名称（去首尾空白）；展示仍用 ``_as_text`` 原文。"""
    return _as_text(value).strip()


def _core(entity: dict) -> dict:
    """实体 data.core（缺失 / 非 dict → {}）。"""
    return _as_dict(_as_dict(entity.get("data")).get("core"))


def _entry_is_active(row: dict) -> bool:
    """实体条目是否仍有效：``valid_to <= 0`` 且未被取代（缺字段 → 有效）。

    与 coc/entity_model 的 active 口径一致；本模块不 import coc，故就地重写
    这一条只读判定（只有一个 if，重复成本低于新增依赖）。
    """
    if _as_name(row.get("superseded_by")):
        return False
    try:
        valid_to = int(row.get("valid_to") or 0)
    except (TypeError, ValueError):
        valid_to = 0                    # 坏档容错：认不出失效轮次 → 按未失效
    return valid_to <= 0


def _keyword_hit(needle: str, *texts) -> bool:
    """大小写不敏感子串命中；needle 为空 → 全部命中。"""
    if not needle:
        return True
    return any(needle in _as_text(text).casefold() for text in texts)


class QueryAPI:
    """只读查询面。只读 state，返回深拷贝；未知/歧义不猜。"""

    def __init__(self, state) -> None:
        self._state = state

    # --------------------------------------------------
    # 内部只读助手
    # --------------------------------------------------
    def _entities(self) -> list[dict]:
        """当前实体表（含场外实体；只读深拷贝，由 StateStore 保证）。"""
        rows = self._state.list_entities(only_world=False) or []
        return [row for row in rows if isinstance(row, dict)]

    def _foundation_pc_id(self) -> str:
        """世界地基里的 pc_id（只读；缺失/坏档 → ""）。"""
        try:
            value = self._state.get_data("world_foundation", "pc_id", "")
        except Exception:      # noqa: BLE001 - 只读防呆：读不到按没有
            return ""
        return _as_name(value)

    def _select_pc(self) -> tuple[dict | None, str]:
        """定位唯一 PC：单 PC 直接用；多 PC 只认地基 pc_id；否则不猜。"""
        pcs = [ent for ent in self._entities()
               if _as_name(ent.get("type")) == "pc"]
        if len(pcs) == 1:
            return pcs[0], ""
        if not pcs:
            return None, "no_pc"
        pc_id = self._foundation_pc_id()
        for ent in pcs:
            if _as_name(ent.get("id")) == pc_id:
                return ent, ""
        return None, "ambiguous_pc"

    def _item_name(self, entity_id: str) -> str:
        """物品 ID → 显示名；实体缺失 → 回退原 ID（不猜、不造名）。"""
        eid = _as_name(entity_id)
        if not eid:
            return ""
        try:
            ent = self._state.get_entity(eid)
        except Exception:      # noqa: BLE001 - 只读防呆：读失败按缺失处理
            ent = None
        if isinstance(ent, dict):
            name = _as_text(_core(ent).get("name"))
            if name:
                return name
        return eid

    def _project_entity(self, entity: dict) -> dict:
        """实体 → 六字段摘要（+ found）。placement 原样深拷贝，不做语义归一。"""
        data = _as_dict(entity.get("data"))
        core = _core(entity)
        placement = data.get("placement")
        if not isinstance(placement, dict):
            placement = {}
        return {
            "found": True,
            "id": _as_text(entity.get("id")),
            "type": _as_text(entity.get("type")),
            "name": _as_text(core.get("name")),
            "brief": _as_text(core.get("brief")),
            "placement": copy.deepcopy(placement),
            "status": _as_text(core.get("status")),
        }

    # --------------------------------------------------
    # 1. PC 摘要
    # --------------------------------------------------
    def self_state(self) -> dict:
        """PC 只读摘要；无 PC / 多 PC 无法唯一定位 → found=False。"""
        pc, reason = self._select_pc()
        if pc is None:
            return {"found": False, "reason": reason}

        data = _as_dict(pc.get("data"))
        core = _core(pc)
        rule = _as_dict(data.get("rule"))

        possessions: list[dict] = []
        raw_possessions = core.get("possessions")
        if isinstance(raw_possessions, (list, tuple)):
            for raw in raw_possessions:
                pid = _as_name(raw)
                if not pid:
                    continue
                possessions.append({"id": pid, "name": self._item_name(pid)})

        return {
            "found": True,
            "id": _as_text(pc.get("id")),
            "name": _as_text(core.get("name")),
            "hp": copy.deepcopy(core.get("hp")),
            "hp_max": copy.deepcopy(core.get("hp_max")),
            "san": copy.deepcopy(core.get("san")),
            "san_max": copy.deepcopy(core.get("san_max")),
            "mp": copy.deepcopy(core.get("mp")),
            "skills": copy.deepcopy(_as_dict(rule.get("skills"))),
            "possessions": possessions,
            "status": _as_text(core.get("status")),
        }

    # --------------------------------------------------
    # 2. 实体查询
    # --------------------------------------------------
    def entity(self, kind, ref) -> dict:
        """按 kind（person/item/place）+ ID/名称查实体；未知/歧义不猜。"""
        wanted_kind = _as_name(kind).lower()
        allowed = _KIND_TYPES.get(wanted_kind)
        if allowed is None:
            return {"found": False, "reason": "unknown_kind",
                    "allowed": list(_KNOWN_KINDS)}

        wanted = _as_name(ref)
        if not wanted:
            return {"found": False, "reason": "empty_ref"}

        entities = [ent for ent in self._entities()
                    if _as_text(ent.get("type")) in allowed]

        # ① 精确 ID（全局唯一，命中即无歧义）
        for ent in entities:
            if _as_text(ent.get("id")) == wanted:
                return self._project_entity(ent)

        # ② 精确名称（不做别名 / 大小写归一；多个同名 → 歧义，不挑）
        hits = [ent for ent in entities
                if _as_name(_core(ent).get("name")) == wanted]
        if not hits:
            return {"found": False, "reason": "not_found"}
        if len(hits) > 1:
            return {"found": False, "reason": "ambiguous",
                    "candidates": [_as_text(ent.get("id")) for ent in hits]}
        return self._project_entity(hits[0])

    # --------------------------------------------------
    # 3. 线索摘要
    # --------------------------------------------------
    def clues(self, keyword="") -> dict:
        """读已登记 clue / entity_entry 摘要；keyword 为空 = 全部。"""
        kw = _as_name(keyword)
        needle = kw.casefold()
        items: list[dict] = []

        # ① 线索板（已登记 clue.board）
        board = self._state.get_data("clue", "board", {}) or {}
        if isinstance(board, dict):
            for cid, record in board.items():
                if not isinstance(record, dict):
                    continue
                raw_prereqs = record.get("prereqs")
                if not isinstance(raw_prereqs, (list, tuple)):
                    raw_prereqs = []
                item = {
                    "source": "clue",
                    "id": _as_text(record.get("id") or cid),
                    "name": _as_text(record.get("name")),
                    "content": _as_text(record.get("content")),
                    "prereqs": [_as_text(p) for p in raw_prereqs
                                if _as_name(p)],
                    "is_counter": bool(record.get("is_counter")),
                    "counter_layer": _as_text(record.get("counter_layer")),
                    "linked_entity": _as_text(record.get("linked_entity")),
                    "round": copy.deepcopy(record.get("round", 0)),
                }
                if _keyword_hit(needle, item["name"], item["content"],
                                item["id"]):
                    items.append(item)

        # ② 实体条目（entity_entry；只取 active、有内容的条目）
        for ent in self._entities():
            eid = _as_text(ent.get("id"))
            if not eid:
                continue
            record = self._state.get_data("entity_entry", eid, {}) or {}
            entries = _as_dict(record).get("entries")
            if not isinstance(entries, (list, tuple)):
                continue
            entity_name = _as_text(_core(ent).get("name"))
            entity_type = _as_text(ent.get("type"))
            for row in entries:
                if not isinstance(row, dict) or not _entry_is_active(row):
                    continue
                content = _as_text(row.get("content"))
                quote = _as_text(row.get("quote"))
                if not content and not quote:
                    continue            # 空条目不是可用摘要
                item = {
                    "source": "entity_entry",
                    "entity_id": eid,
                    "entity_type": entity_type,
                    "entity_name": entity_name,
                    "entry_id": _as_text(row.get("entry_id")),
                    "kind": _as_text(row.get("kind")),
                    "content": content,
                    "quote": quote,
                    "round": copy.deepcopy(row.get("round", 0)),
                }
                if _keyword_hit(needle, content, quote, entity_name):
                    items.append(item)

        if not items:
            return {"found": False,
                    "reason": "no_clues" if not kw else "no_match",
                    "keyword": kw}
        return {"found": True, "keyword": kw,
                "count": len(items), "items": items}
