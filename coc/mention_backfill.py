# -*- coding: utf-8 -*-
"""mention materialize

定位
----
把 mention_log 里一条尚未落成实体的指代补成世界里的实体：

    mention_log 条目
      → 校验 kind / 场景 / quote
      → state.create_entity（source=backfill）
      → entity_scan._apply_placement（登记落点口 → entity_model.set_placement）
      → identity 写入：FACT_COMMIT_ENABLED=1 时走 fact_commit.commit；
        关态保留 entity_model.add_entry(kind=identity, quote=mention.quote,
        source=backfill)
      → entity_scan._backfill_evidence（既有证据补全口，尽力调用）
      → mention 条目 status=resolved

落点：item / npc 落在 mention.scene；place 按 entity_scan 既有口径「自身即
场景」（scene_id=place 自身）。

place 准入
-----------------------
``PLACE_ADMISSION_ENABLED=1``（缺省）时，place 无既有同名/别名实体 → 不直建：
在既有实体命中分支之后、``state.create_entity`` 之前返回
``_result(False, "", "place_admission_deferred")``，不建实体 / placement /
identity，不改 mention（保持 open）。mention 没有 place_type 输入，直建会绕过
地点准入与 place_tree；交回带 place_type 的合法路径（分工原则 / 开关法）。
已有同名/别名实体仍走原 resolved 幂等分支；item / npc 不变；显式
``PLACE_ADMISSION_ENABLED=0``（回退开关）保留旧 place 直建路径。

· kind 只认 item / place / npc（扫描器写的 person 归 npc）；
  unknown / org / 枚举外 → 不建实体，返回 reason="unresolved_kind"。
· item 名称共享边界：kind=item 且名称命中
  ``entity_scan.item_name_boundary_reason``（附属容器/部件、属性名、编号/刻字）
  → 不建独立 item，返回对应明确 reason，不写状态、保留 mention 原记录；
  独立物品/独立容器（灰石/木箱/背包等不在边界）照常建 item。
  场景/quote 校验先于本边界，既有错误原因顺序不变。
· 无场景、场景未注册或不是 place、无 quote → 拒绝，不建实体、不改 mention。
· 已 resolved、或已存在同名/别名实体 → 幂等返回，不重复建、不覆盖已有实体。
· 不接主链、不注册工具、不注入提示词；不调用即零影响（开关法）。

identity 写入转 fact_commit
----------------------------------------
``FACT_COMMIT_ENABLED=1`` 时，新建实体的 identity 条目不再由本模块直接
``entity_model.add_entry``，改为向 ``fact_commit.commit`` 交一条 assert 提案：
``entity_id`` / ``kind=identity`` / ``content=name`` / ``quote=mention.quote``
（``draft=quote``）；提交器拒绝（引文不成立 / 非断言字面等）→ 不回落直写、
不猜、不改写 quote，mention 不标 resolved。``FACT_COMMIT_ENABLED=0``
（显式回退）保留原 direct 路径，行为逐项不变；alias 不转。

mention_id
----------
mention log 现有条目没有独立 id 字段（字段见 entity_scan 的 mention log
落点）。本模块定位规则：

  1. int（或纯数字字符串）→ mention_log 中**条目**（跳过非 dict）的下标；
     mention_grounding 返回的 ``mention_id`` 即此下标，可按 id 直接补正；
  2. str → 先匹配条目自带的 mention_id 字段；再匹配 normalized / name
     （strip+casefold）；
  3. 同一字符串命中多条 → 返回 reason="ambiguous_mention"，不替调用方挑。

命中后按条目原始位置写回 status="resolved" 与 entity_id，其余字段原样保留。

宪法依据
--------
· 分工原则（程序管客观是否，AI 管叙事应该）：只把 mention 已有的类别 /
  场景 / 原文 quote 落成实体与条目；不生成描述、不判断剧情。
· AI 判断权保留：类型来自扫描标记；unknown / 歧义候选不猜、不兜底，
  原样返回失败原因。
· 有序度：坏档 / 缺字段 / 写失败只返回 ok=False + reason，不抛异常；
  已 resolved / 已有实体幂等返回。
· 剃刀原理：复用 state.create_entity / entity_scan._apply_placement /
  entity_model.add_entry / fill_entry_evidence 与
  entity_scan._backfill_evidence，不新增状态类型、不新增写面、不加开关。
  不直接调 entity_model.set_placement：placement 写点调用资格守卫只登记
  既有 7 个调用模块，复用 entity_scan._apply_placement 即仍走 set_placement
  唯一写面，不新增直接调用方。
· 开关法：本模块不被自动调用（不接主链），不 import 即零影响；
  ``FACT_COMMIT_ENABLED`` 关态保留 direct 旧路径、零 commit 调用。
· 身份写入收口：复用现有 fact_commit 单写入口与 check_fact，
  不新增写面（剃刀原理）；引用是否成立是客观是否，程序校验（分工原则）。
"""
from __future__ import annotations

from coc import entity_model, entity_scan

SOURCE = "backfill"
STATUS_RESOLVED = "resolved"

# mention_log.kind → 实体类型。扫描器把 NPC 标成 person，故 person 也归 npc；
# unknown / org（实体表无对应类型）/ 枚举外一律不建。
KIND_TO_ETYPE = {
    "item": "item",
    "place": "place",
    "npc": "npc",
    "person": "npc",
}

__all__ = [
    "materialize_mention",
    "SOURCE",
    "STATUS_RESOLVED",
    "KIND_TO_ETYPE",
]


def _result(ok: bool, entity_id: str = "", reason: str = "") -> dict:
    """固定返回格式 {ok, entity_id, reason}。"""
    return {
        "ok": bool(ok),
        "entity_id": str(entity_id or ""),
        "reason": str(reason or ""),
    }


def _read_mention_log(state) -> tuple[list, list[tuple[int, dict]]]:
    """读原始 mention_log → (原始列表, [(原始小标, 条目), ...])；坏档按空。"""
    try:
        raw = state.get_data(entity_scan.MENTION_LOG_TYPE,
                             entity_scan.MENTION_LOG_KEY, [])
    except Exception:      # noqa: BLE001 - 只读防呆
        return [], []
    if not isinstance(raw, list):
        return [], []
    return raw, [(i, row) for i, row in enumerate(raw)
                 if isinstance(row, dict)]


def _locate(items: list[tuple[int, dict]], mention_id):
    """定位 mention 条目 → (原始下标, 错误码)。错误码空串表示命中。"""
    if not items:
        return None, "mention_not_found"
    if isinstance(mention_id, bool):
        return None, "mention_not_found"
    if isinstance(mention_id, int):
        if 0 <= mention_id < len(items):
            return items[mention_id][0], ""
        return None, "mention_not_found"
    if not isinstance(mention_id, str):
        return None, "mention_not_found"
    mid = mention_id.strip()
    if not mid:
        return None, "mention_not_found"
    hits = [raw_i for raw_i, row in items
            if str(row.get("mention_id") or "").strip() == mid]
    if not hits:
        key = entity_scan.name_key(mid)
        if key:
            hits = [
                raw_i for raw_i, row in items
                if key in (entity_scan.name_key(row.get("normalized")),
                           entity_scan.name_key(row.get("name")))
            ]
    if len(hits) > 1:
        return None, "ambiguous_mention"
    if len(hits) == 1:
        return hits[0], ""
    if mid.isdigit():
        idx = int(mid)
        if 0 <= idx < len(items):
            return items[idx][0], ""
    return None, "mention_not_found"


def _mention_keys(entry: dict) -> set[str]:
    """mention 名称键（normalized / name，strip+casefold）；空串丢弃。"""
    keys = {
        entity_scan.name_key(entry.get("normalized")),
        entity_scan.name_key(entry.get("name")),
    }
    keys.discard("")
    return keys


def _matching_entity_ids(state, keys: set[str]) -> list[str]:
    """已登记实体里名字/别名键命中 keys 的 id（登记序、去重）；读失败按空。"""
    if not keys:
        return []
    try:
        known = entity_scan.known_entities(state) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[str] = []
    for ent in known:
        if not isinstance(ent, dict):
            continue
        eid = str(ent.get("id") or "").strip()
        if not eid:
            continue
        ent_keys = {entity_scan.name_key(ent.get("name"))}
        for alias in ent.get("aliases") or []:
            ent_keys.add(entity_scan.name_key(alias))
        ent_keys.discard("")
        if keys & ent_keys and eid not in out:
            out.append(eid)
    return out


def _write_mention(state, raw: list, raw_index: int, **fields) -> None:
    """按原始位置写回 mention 条目（只改 fields 给出的字段，其余原样）。"""
    updated = list(raw)
    row = dict(raw[raw_index])
    row.update(fields)
    updated[raw_index] = row
    state.set_data(entity_scan.MENTION_LOG_TYPE, entity_scan.MENTION_LOG_KEY,
                   updated, source=SOURCE)


def _round_value(entry: dict, round_no) -> int:
    """轮次：显式 round_no 优先，否则取 mention.round（坏值按 0）。"""
    raw = entry.get("round") if round_no is None else round_no
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def _identity_commit(state, eid: str, name: str, quote: str,
                     round_val: int) -> tuple[bool, str]:
    """identity 提案交 fact_commit.commit → (是否落库, 失败原文)。

    提案字段按约定：entity_id / kind=identity / content=name /
    quote=mention.quote；draft=quote（引文比对原文即本条 quote）。
    提交器拒绝或丢弃 → 返回原因原文，由调用方返回 identity_failed；
    绝不回落 direct add_entry（不猜、不改写）。同内容 duplicate 属幂等已存在。
    """
    try:
        from coc import fact_commit as _fact_commit
    except Exception as e:      # noqa: BLE001 - 取不到提交器按失败返回
        return False, f"{type(e).__name__}: {e}"
    try:
        report = _fact_commit.commit(
            state,
            assert_proposals=[{
                "type": "assert",
                "entity": name,
                "entity_id": eid,
                "kind": "identity",
                "content": name,
                "quote": quote,
            }],
            round_no=round_val,
            draft=quote,
        )
    except Exception as e:      # noqa: BLE001 - 单条提交失败不向上抛
        return False, f"{type(e).__name__}: {e}"
    if not isinstance(report, dict):
        return False, "empty_report"
    for row in report.get("applied") or []:
        if isinstance(row, dict) and str(row.get("type") or "") == "assert":
            return True, ""
    for row in report.get("dropped") or []:
        if (isinstance(row, dict)
                and str(row.get("reason") or "") == "duplicate"):
            return True, ""          # 同内容 identity 已存在：幂等
    for row in list(report.get("rejected") or []) + list(
            report.get("dropped") or []):
        if not isinstance(row, dict):
            continue
        reason = str(row.get("reason") or "").strip()
        err = str(row.get("error") or "").strip()
        detail = reason + (f": {err}" if err else "")
        if detail:
            return False, detail
    return False, "identity_not_applied"


def materialize_mention(state, mention_id, round_no=None) -> dict:
    """把一条 mention 落成实体（建实体 + 场景 + identity 证据 + 状态 resolved）。

    参数
    ----
    state       : StateStore。
    mention_id  : mention_log 条目定位（下标 / mention_id / normalized / name，
                  见模块文档；mention_grounding 返回的 ``mention_id`` 可直接传入）。
    round_no    : 写入轮次；None → 取 mention 条目的 round。

    返回
    ----
    ``{"ok": bool, "entity_id": str, "reason": str}``。

    reason 取值：
      · 成功：``created`` / ``already_resolved`` / ``already_exists``；
      · 拒绝：``mention_not_found`` / ``ambiguous_mention`` / ``unresolved_kind`` /
        ``no_name`` / ``no_scene`` / ``no_quote`` / ``scene_not_found`` /
        ``scene_not_place`` / ``container_part_not_entity`` /
        ``item_attribute_not_entity`` / ``code_or_engraving_not_entity`` /
        ``ambiguous_entity`` / ``place_admission_deferred``；
      · 写入异常：``create_failed`` / ``placement_failed`` / ``identity_failed`` /
        ``mention_update_failed``（后接异常类型与文本）。
    """
    raw, items = _read_mention_log(state)
    raw_index, err = _locate(items, mention_id)
    if raw_index is None:
        return _result(False, "", err)
    entry = raw[raw_index]

    # 已 resolved → 幂等返回（能取到 entity_id 就原样带回）。
    if str(entry.get("status") or "") == STATUS_RESOLVED:
        eid = str(entry.get("entity_id") or "").strip()
        if not eid:
            hits = _matching_entity_ids(state, _mention_keys(entry))
            if len(hits) == 1:
                eid = hits[0]
        return _result(True, eid, "already_resolved")

    kind = str(entry.get("kind") or "").strip().lower()
    etype = KIND_TO_ETYPE.get(kind)
    if not etype:
        return _result(False, "", "unresolved_kind")

    name = str(entry.get("name") or "").strip()
    if not name:
        name = str(entry.get("normalized") or "").strip()
    if not name:
        return _result(False, "", "no_name")
    name = name[:entity_scan.MAX_NAME_CHARS]

    scene = str(entry.get("scene") or "").strip()
    if not scene:
        return _result(False, "", "no_scene")
    quote = str(entry.get("quote") or "")
    if not quote.strip():
        return _result(False, "", "no_quote")

    # 不凭空造场景：场景必须是已登记的 place 实体。
    try:
        scene_ent = state.get_entity(scene)
    except Exception:      # noqa: BLE001 - 只读防呆
        scene_ent = None
    if not isinstance(scene_ent, dict):
        return _result(False, "", "scene_not_found")
    if str(scene_ent.get("type") or "") != "place":
        return _result(False, "", "scene_not_place")

    # 独立世界实体；复用 entity_scan 同一判据，不补登独立 item、不写假实体，
    # 也不改 mention 原记录。独立物品/容器（灰石/木箱/背包…）不命中，照常继续。
    if etype == "item":
        boundary_reason = entity_scan.item_name_boundary_reason(name)
        if boundary_reason:
            return _result(False, "", boundary_reason)

    keys = _mention_keys(entry) or {entity_scan.name_key(name)}
    keys.discard("")
    hits = _matching_entity_ids(state, keys)
    if len(hits) > 1:
        return _result(False, "", "ambiguous_entity")
    if len(hits) == 1:
        # 已有实体：不覆盖、不重复建，只把 mention 标成 resolved（幂等绑定）。
        eid = hits[0]
        try:
            _write_mention(state, raw, raw_index,
                           status=STATUS_RESOLVED, entity_id=eid)
        except Exception as e:      # noqa: BLE001 - 写失败返回原因，不抛
            return _result(False, eid,
                           f"mention_update_failed: {type(e).__name__}: {e}")
        return _result(True, eid, "already_exists")

    # mention 无 place_type 输入，直建会绕过地点准入与 place_tree（分工原则）；
    # 显式 PLACE_ADMISSION_ENABLED=0 回退旧直建路径（开关法）。
    if etype == "place" and entity_scan.place_admission_enabled():
        return _result(False, "", "place_admission_deferred")

    round_val = _round_value(entry, round_no)
    try:
        eid = state.create_entity(etype, {"core": {"name": name}},
                                  source=SOURCE, round_no=round_val)
    except Exception as e:      # noqa: BLE001
        return _result(False, "", f"create_failed: {type(e).__name__}: {e}")

    importance = "major" if etype == "place" else "minor"
    try:
        placement, perr = entity_scan._apply_placement(
            state, eid, kind=kind, importance=importance,
            parent_id="", slot="", active_id=scene, is_new=True)
    except Exception as e:      # noqa: BLE001
        return _result(False, eid,
                       f"placement_failed: {type(e).__name__}: {e}")
    if perr or not placement:
        return _result(False, eid,
                       f"placement_failed: {perr or 'empty_placement'}")

    from coc import fact_commit as _fact_commit
    if _fact_commit.enabled():
        ok, why = _identity_commit(state, eid, name, quote, round_val)
        if not ok:
            return _result(False, eid, f"identity_failed: {why}")
    else:
        try:
            entity_model.add_entry(state, eid, "identity", name, quote=quote,
                                   source=SOURCE, round=round_val)
        except Exception as e:      # noqa: BLE001
            return _result(False, eid,
                           f"identity_failed: {type(e).__name__}: {e}")

    # 复用既有证据补全口（只补 source=entity_scan 的空条目；本实体
    # identity 已带 quote（source=fact_commit 或 backfill），此调用对它是
    # 无操作 / 兼容升级点）。
    try:
        entity_scan._backfill_evidence(state, eid, name, quote, scene,
                                       round_val)
    except Exception:      # noqa: BLE001 - 证据补全失败不影响已落的实体
        pass

    try:
        _write_mention(state, raw, raw_index,
                       status=STATUS_RESOLVED, entity_id=eid)
    except Exception as e:      # noqa: BLE001
        return _result(False, eid,
                       f"mention_update_failed: {type(e).__name__}: {e}")
    return _result(True, eid, "created")
