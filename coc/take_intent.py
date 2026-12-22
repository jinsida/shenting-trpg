# -*- coding: utf-8 -*-
"""take_item 意图处理器：``handle_take``（2026-12-13）
=====================================================

把 L1 已解析出的 ``intent`` 落成一条物品获取事件：

    intent（intent=action，verb∈拿取词表）
      → 目标实体解析：
          a. ``intent.target`` 精确 = 已登记 item 名/别名 → 用它（旧行为）；
          b. 否则在 ``text`` 中找**当前场景** item 名/别名的最长命中：
             唯一 → 用它；多个实体同为最长 → ``ambiguous_target``；
             无命中 → ``item_not_in_scene``；
      → 已持有？      是 → no-op
      → 在当前场景？  是 → ``event_apply.apply_event({"type": "acquire_item",
                                                       "item_name": <canonical name>})``
      → 不在/不存在   → ``ok=False reason=item_not_in_scene``

返回形态（固定五键）::

    {"ok": bool,        # 动作是否成功（未处理也算 True：不是失败）
     "handled": bool,   # 是否属于本处理器范围（take 动词 + action 意图）
     "applied": bool,   # 是否发生状态写入（沿用 apply_event 语义）
     "reason": str,     # 未处理/失败原因；成功为 ""
     "event_id": str}   # apply_event 的审计 id；未 apply 为 ""

口径
----
· **只处理形式**：``intent["intent"] == "action"`` 且
  ``intent["action"]["verb"]`` 属于
  拿 / 拿起 / 拿走 / 拿住 / 拾起 / 捡起 / 收起 / 收下 / 取出 / 掏出 / 抓走 / 带走；
  其余意图、非 take 动词 → ``handled=False``，**不写状态**（交给下游/下一个处理器）。
· **目标解析（2026-12-13 实体匹配）**：先 ``intent.target`` 精确对 item 名/别名
  （精确名优先于精确别名，均取登记序首个 = 旧行为）；未命中时在 ``text`` 里找
  **当前场景** item 名/别名，按字面**最长命中**取唯一实体；多个实体同为最长
  → ``ok=False reason=ambiguous_target``；无命中 → ``item_not_in_scene``。
  不靠词性/分词，只做字面匹配（target 被 L1 截短时由完整输入补全）。
· **只认当前场景的 item**：text 候选只取 ``entity.data.placement.scene_id`` 命中
  当前场景 id 或精确名的 item（与 ``engine.narrative.fact_sheet.scene_item_names``
  / ``coc.item_identity`` 的「当前场景物品」同口径；**不沿父链扩展**、不猜别处）。
  精确 target 命中但不在当前场景 → 仍按 ``item_not_in_scene`` 拒绝（不换目标）。
· **写入名用实体 canonical name**：``apply_event`` 只收已登记名；经别名命中时
  以解析到的 ``core.name`` 落 ``acquire_item``（事件链仍走既有唯一写口）。
· **当前场景**：先读场景指针 ``entity_scan.get_active_scene``（与
  ``event_apply._current_scene_id`` 同源），无指针退回 ``clock.now.place``
  （能对上 place 实体就用实体 id/名；对不上则地名同时当 id 与名，只出场景不猜）。
· **已持有 → no-op**：PC ``core.possessions`` 里已有该 item 的 entity_id
  → ``ok=True, applied=False, reason=already_owned``，零写入、不重复入栏。
· **写入只走既有 owner**：场景物品 → 只调 ``event_apply.apply_event`` 落
  ``acquire_item``（物品实体/入栏/坐标仍由 item_entities / inventory /
  entity_model 各自唯一写口负责）；本模块不自己写 state。
· **成功后留 direct_take 记录**：``apply_event`` 返回 ``ok=True, applied=True``
  时写一条 ``direct_takes`` typed_data（``{round, target, item_id, event_id}``）；
  失败 / 不处理 / 已持有 no-op **不写**。记录只作对账依据、不参与入栏写入；
  ``strict_commit`` 按本轮记录把该物品视为「已由拿取意图落库」（免 item check）。
· **不读 KP 正文**、不枚举「收好 / 塞进兜里」等叙事动词、不做语义反推
  （「处理意图，然后处理状态」）。

边界
----
· 不接 ``engine/game_loop``、不改 ``coc/kp_reconcile``、不注册工具、不改提示词；
· 不判成败（拿取能否成功由事件链/检定决定，本模块只落既定意图）；
· 不造物：target 未登记 → 拒绝，不顺手建 item 实体（AI 判断权保留）；
· text 只在**已登记且在当前场景**的 item 名/别名里做字面匹配，不扫 KP 正文、
  不做分词/词性/近义归并；
· 不产叙事、不写 bus trace、不读写存档/日志。

宪法依据
--------
· 分工原则：程序管客观是否（意图形式、物品实体在不在、在不在当前场景、栏里有没有、
  text 里出现的是哪个已登记称呼）；「拿的是什么、怎么拿、叙事结果」归 AI；
  程序不碰剧情、不碰叙事文本。
· AI 判断权保留：只执行已解析的意图；未登记/不在场景/多个实体同为最长 → 拒绝
  （``ambiguous_target``），不替 AI 选、不预判、不兜底。
· 程序=物理支柱：进物品栏必须经既有唯一写路径（``inventory``），本模块不新增写口。
· 开关法：生产路径不 import 本模块时引擎行为逐字不变；删除本文件即退场。
· 剃刀原理：单入口 + 一张拿取词表 + 只读场景判定 + 一次字面最长命中，无缓存、
  无后台、无 IO、不建索引。
· 有序度：坏输入/无场景/读失败一律按「不在场景」拒绝（ok=False），不抛给调用方；
  歧义同样按拒绝处理；已持有重复调用幂等。
· 盲 AI 原则：不注册工具、不注入上下文、不向 AI 输出系统词。
"""
from __future__ import annotations

from coc import entity_model
from coc import entity_scan
from coc import event_apply
from coc import inventory

# 拿取动词表（约定 §一.1 逐字）：只收这些 verb，其余不处理。
TAKE_VERBS: tuple[str, ...] = (
    "拿", "拿起", "拿走", "拿住", "拾起", "捡起",
    "收起", "收下", "取出", "掏出", "抓走", "带走",
)
_TAKE_VERB_SET = frozenset(TAKE_VERBS)

REASON_ITEM_NOT_IN_SCENE = "item_not_in_scene"
REASON_ALREADY_OWNED = "already_owned"
REASON_AMBIGUOUS_TARGET = "ambiguous_target"

# direct_take 记录（strict_commit 消费面同源常量）：
# · 类型名 ``direct_takes``、单键 ``records`` 存最近 KEEP_DIRECT_TAKES 条；
# · 每条 ``{round, target, item_id, event_id}``；按 round 精确取本轮。
DIRECT_TAKES_TYPE = "direct_takes"
DIRECT_TAKES_KEY = "records"
KEEP_DIRECT_TAKES = 60


# ============================================================
# 小工具（只读）
# ============================================================
def _text(value) -> str:
    """非字符串/None 归一为空串，其余去首尾空白。"""
    return str(value if value is not None else "").strip()


def _round_no(state, round_no=None) -> int:
    """轮次：显式入参优先，否则 ``state.get_round()``；读不到按 0（只读防呆）。"""
    if round_no is not None:
        try:
            return int(round_no)
        except Exception:      # noqa: BLE001 - 坏轮次按 0
            pass
    try:
        return int(state.get_round())
    except Exception:          # noqa: BLE001 - 只读防呆
        return 0


def _pc(state) -> dict | None:
    """当前玩家角色实体（取第一个 type=pc；只读）。"""
    try:
        for ent in state.list_entities():
            if isinstance(ent, dict) and ent.get("type") == "pc":
                return ent
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无 PC
        pass
    return None


def _current_scene(state) -> tuple[str, str]:
    """当前场景 ``(id, name)``：场景指针优先，无指针回退 ``clock.now.place``。

    · 指针 = ``entity_scan.get_active_scene`` 的 ``entity_id`` / ``name``；
    · clock.place 能对上 place 实体 → 用实体 id + 实体名；
      对不上 → 地名同时当 id 与名（与 fact_sheet 的 clock 兜底同口径）；
    · 都没有 → ``("", "")``；任何读异常按无场景（有序度：不抛给调用方）。
    """
    try:
        pointer = entity_scan.get_active_scene(state) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        pointer = {}
    if isinstance(pointer, dict):
        scene_id = _text(pointer.get("entity_id"))
        if scene_id:
            return scene_id, _text(pointer.get("name"))

    try:
        now = state.get_data("clock", "now", {}) or {}
        place = _text(now.get("place")) if isinstance(now, dict) else ""
        if not place:
            return "", ""
        ent = state.get_entity(place) or state.find_entity_by_name(place)
        if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
            core = ((ent.get("data") or {}).get("core") or {})
            return _text(ent.get("id")), _text(core.get("name")) or place
        return place, place
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无场景
        return "", ""


def _item_in_scene(state, entity_id: str, scene_id: str, scene_name: str) -> bool:
    """item 的 ``placement.scene_id`` 是否命中当前场景 id 或精确名。

    · 无坐标 / 无当前场景 → False（不猜别处）；
    · 只认当前场景本身，不沿父链扩展（父场景的物品不在眼前）。
    """
    if not scene_id and not scene_name:
        return False
    try:
        placement = entity_model.get_placement(state, entity_id) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return False
    scene = _text(placement.get("scene_id"))
    if not scene:
        return False
    return scene == scene_id or scene == scene_name


def _result(ok: bool, handled: bool, applied: bool, reason: str,
            event_id: str = "") -> dict:
    return {
        "ok": bool(ok),
        "handled": bool(handled),
        "applied": bool(applied),
        "reason": str(reason or ""),
        "event_id": str(event_id or ""),
    }


# ============================================================
# 目标实体匹配（2026-12-13 实体匹配：target 截短时用完整输入补全）
# ============================================================
def _item_entities(state) -> list[dict]:
    """全部已登记 item 实体（含 scene_only；保登记序，只读）。"""
    try:
        entities = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按没有
        return []
    return [ent for ent in entities
            if isinstance(ent, dict) and ent.get("type") == "item"]


def _item_names(state, ent: dict) -> list[str]:
    """item 的已知称呼：``core.name`` + ``core.aliases`` + ``entity_entry`` alias 条目。

    只读别名面（刻意不经 ``entity_model.list_aliases``：后者会 ``ensure_types``
    写注册表，破坏本模块「失败零写入」的口径）；与 ``coc.item_identity._alias_values``
    同一读法。去空、去重、保登记序；不做近义归并（称呼归一仍是 AI 的职责）。
    """
    out: list[str] = []
    try:
        core = ((ent.get("data") or {}).get("core") or {})
    except Exception:      # noqa: BLE001 - 只读防呆
        core = {}
    name = _text(core.get("name"))
    if name:
        out.append(name)
    try:
        raw = core.get("aliases")
        if isinstance(raw, (list, tuple)):
            out.extend(_text(a) for a in raw)
        eid = _text(ent.get("id"))
        if eid:
            data = state.get_data("entity_entry", eid, {}) or {}
            for row in data.get("entries") or []:
                if isinstance(row, dict) and row.get("kind") == "alias":
                    out.append(_text(row.get("content")))
    except Exception:      # noqa: BLE001 - 只读防呆
        pass
    return [n for n in dict.fromkeys(out) if n]


def _exact_item(state, target: str) -> dict | None:
    """``intent.target`` 精确匹配 item 名/别名（只读）。

    · 精确名优先：取登记序首个（沿用旧 ``item_entities.find_item_entity`` 行为）；
    · 名字都不中 → 再按精确别名取登记序首个（新增；别名只用于定位实体，
      落事件时仍用 ``core.name``）。
    """
    if not target:
        return None
    items = _item_entities(state)
    for ent in items:
        core = ((ent.get("data") or {}).get("core") or {})
        if _text(core.get("name")) == target:
            return ent
    for ent in items:
        if target in _item_names(state, ent):
            return ent
    return None


def _scene_items(state, scene_id: str, scene_name: str) -> list[dict]:
    """当前场景的 item：``[{entity_id, entity, names}]``（保登记序，只读）。"""
    if not scene_id and not scene_name:
        return []
    out: list[dict] = []
    for ent in _item_entities(state):
        eid = _text(ent.get("id"))
        if not eid or not _item_in_scene(state, eid, scene_id, scene_name):
            continue
        out.append({"entity_id": eid, "entity": ent,
                    "names": _item_names(state, ent)})
    return out


def _match_text(state, text: str, scene_id: str,
                scene_name: str) -> tuple[dict | None, str]:
    """在 ``text`` 里找当前场景 item 名/别名的最长字面命中。

    返回 ``(item_entity, "")``；**多个实体同为最长** → ``(None, ambiguous_target)``
    （不替 AI 选）；无命中 → ``(None, item_not_in_scene)``。只认当前场景，
    不靠词性/分词；短名被更长名遮住时取更长名（最长命中）。
    """
    if not text:
        return None, REASON_ITEM_NOT_IN_SCENE
    hits: list[tuple[int, dict]] = []
    for row in _scene_items(state, scene_id, scene_name):
        for name in row["names"]:
            if name and name in text:
                hits.append((len(name), row))
    if not hits:
        return None, REASON_ITEM_NOT_IN_SCENE
    longest = max(length for length, _row in hits)
    best = [row for length, row in hits if length == longest]
    if len({row["entity_id"] for row in best}) > 1:
        return None, REASON_AMBIGUOUS_TARGET
    return best[0]["entity"], ""


# ============================================================
# direct_take 记录（apply 成功后唯一写点 / 只读消费面）
# ============================================================
def note_direct_take(state, round_no, target, item_id, event_id="") -> dict | None:
    """写一条 direct_take 记录（**只在 apply 成功后调用**；失败/不处理不调）。

    记录形如 ``{"round", "target", "item_id", "event_id"}``，存
    ``direct_takes.records`` 最近 :data:`KEEP_DIRECT_TAKES` 条（有界，不随轮次
    无限增长）。类型按需注册；任何读写异常都不抛给调用方（入栏已经成功，
    记录失败只会让 strict_commit 退回「要求 check」——安全方向）。
    """
    rec = {"round": _round_no(state, round_no),
           "target": _text(target),
           "item_id": _text(item_id),
           "event_id": _text(event_id)}
    try:
        state.register_type(
            DIRECT_TAKES_TYPE, version=1,
            description="直接拿取（take_intent 已成功落地）：round/target/item_id/event_id")
        recs = list(state.get_data(DIRECT_TAKES_TYPE, DIRECT_TAKES_KEY, []) or [])
        recs.append(rec)
        state.set_data(DIRECT_TAKES_TYPE, DIRECT_TAKES_KEY,
                       recs[-KEEP_DIRECT_TAKES:], source="take_intent")
        return rec
    except Exception:          # noqa: BLE001 - 记录失败不回滚入栏
        return None


def direct_takes(state, round_no=None) -> list[dict]:
    """只读：本轮已成功落地的 direct_take 记录（按 round 精确过滤）。

    无记录 / 类型未注册 / 读异常 → 空表；不写 state、不抛。
    """
    r = _round_no(state, round_no)
    try:
        recs = list(state.get_data(DIRECT_TAKES_TYPE, DIRECT_TAKES_KEY, []) or [])
    except Exception:          # noqa: BLE001 - 只读防呆
        return []
    out = []
    for rec in recs:
        if not isinstance(rec, dict):
            continue
        try:
            if int(rec.get("round", -1)) == r:
                out.append(dict(rec))
        except Exception:      # noqa: BLE001 - 坏记录跳过
            continue
    return out


# ============================================================
# 公开入口
# ============================================================
def handle_take(state, intent, round_no: int = 0, rules=None,
                text=None) -> dict:
    """处理一条 take_item 意图（见模块 docstring 的口径与返回形态）。

    只处理 ``intent=action`` 且 verb 属于 :data:`TAKE_VERBS`；其余返回
    ``handled=False``（不写状态）。take 意图下：

    · 目标解析：``intent.target`` 精确对 item 名/别名；未命中时在 ``text``
      （完整玩家输入）里找当前场景 item 名/别名的**最长命中**；
    · 目标为空且 text 无命中 / 未登记 item / 不在当前场景 →
      ``ok=False reason=item_not_in_scene``，零写入；
    · 多个实体同为最长命中 → ``ok=False reason=ambiguous_target``，零写入（不猜）；
    · PC 已持有该 item → ``ok=True, applied=False``，``reason=already_owned``，零写入；
    · 当前场景物品 → ``event_apply.apply_event`` 落 ``acquire_item``
      （``item_name`` 用实体 canonical name），返回 apply_event 的
      ``ok/applied/reason/event_id``（失败原文照传，不改造）。

    ``text`` 是可选完整输入（game_loop 传 ``_llm_input``）；缺省/None 时行为
    与旧版一致：只按 ``intent.target`` 精确匹配。

    ``rules`` 原样传给 ``apply_event``（``acquire_item`` 不使用；只为与事件写面
    同签名，HP 等其它事件才消费）。
    """
    if not isinstance(intent, dict) or intent.get("intent") != "action":
        return _result(True, False, False, "")

    action = intent.get("action")
    if not isinstance(action, dict):
        return _result(True, False, False, "")

    verb = _text(action.get("verb"))
    if verb not in _TAKE_VERB_SET:
        return _result(True, False, False, "")

    target = _text(action.get("target"))
    text = _text(text)
    if not target and not text:
        return _result(False, True, False, REASON_ITEM_NOT_IN_SCENE)

    scene_id, scene_name = _current_scene(state)

    # ① 精确 target（名优先、别名次之，取登记序首个 = 旧行为）；
    # ② 精确未命中才用完整输入做当前场景内的最长字面命中。
    item = _exact_item(state, target)
    if item is None:
        item, reason = _match_text(state, text, scene_id, scene_name)
        if item is None:
            return _result(False, True, False, reason)

    item_id = _text(item.get("id"))
    core = ((item.get("data") or {}).get("core") or {})
    item_name = _text(core.get("name")) or target
    pc = _pc(state)
    if pc is not None and inventory.owns(pc, item_id):
        return _result(True, True, False, REASON_ALREADY_OWNED)

    if not _item_in_scene(state, item_id, scene_id, scene_name):
        # 精确 target 命中但不在当前场景：拒绝，不换目标（只认当前场景）。
        return _result(False, True, False, REASON_ITEM_NOT_IN_SCENE)

    applied = event_apply.apply_event(
        state,
        {"type": "acquire_item", "item_name": item_name},
        round_no=round_no,
        rules=rules,
    )
    result = _result(
        bool(applied.get("ok")),
        True,
        bool(applied.get("applied")),
        str(applied.get("reason") or ""),
        str(applied.get("event_id") or ""),
    )
    # 只有「apply 成功且真的写入了状态」才留 direct_take 记录；
    # 失败（含 apply_event 拒绝）与 no-op 一律不写（约定 §一.1）。
    if result["ok"] and result["applied"]:
        note_direct_take(state, round_no, item_name, item_id, result["event_id"])
    return result
