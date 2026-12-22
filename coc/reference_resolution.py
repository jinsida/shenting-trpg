# -*- coding: utf-8 -*-
"""实体指代解析层 · 统一候选目录 / 校验 / 链接辅助

定位
----
本模块是 entity_scan 回检阶段的**候选目录与链接校验层**，不单独调 LLM、
不写实体、不写条目。它只做三件客观事：

  1. ``candidate_catalog(state)`` 统一当前可指代的候选：
     · confirmed —— 已确认实体（``known_entities`` 读回的 id/name/aliases +
       ``state.get_entity`` 读回的 type）；
     · pending   —— ``extraction.temp`` 里 ``kind=pending_entity`` 且
       ``status=pending`` 的行（temp_id/name/etype/source/status）。
     pending 明确是「待确认、不是事实」；它只是给回检 AI 看的候选，
     不因为被看见或被指认就自动变成事实。
  2. ``render_candidates(catalog)`` 渲染【候选名单】（只给回检 AI 看）：
     confirmed 给 id，pending 给 temp_id 并明确标「待确认、不是事实」。
  3. ``validate_candidate`` / ``check_link`` 做客观校验：candidate_id 必须
     在目录里存在；pending 状态必须是 pending（已 resolved 且带 entity_id
     的归到实体）；mention 必须在本轮叙事原文里有逐字证据。校验结果对象
     统一带 ``candidate_links`` 与 ``rejected`` 两个列表。
  4. ``mark_pending_resolved`` 只把 ``extraction.temp`` 里指定 temp 行标
     resolved（写 entity_id / resolved_round / resolved_by）；不建实体、
     不写别名——建实体/写别名由 entity_scan 在证据与状态校验通过后执行。
  5. ``remember_pending_link`` / ``remember_rejection`` 把 pending 非 place 的
     linked_only 关联和拒绝原因写回原 temp 行；状态仍 pending，不建实体、
     不写事实。下一轮 candidate_catalog 以 reference_count/last_reference 读回。

宪法依据
--------
· 分工原则：候选是否存在、状态/类型、证据是否逐字有据是客观是否，程序判；
  「这个称呼指的是哪个候选」是语义判断，留给回检 AI（candidate_id）。
· AI 判断权保留：程序不猜指代、不替 AI 选候选；AI 没给/给错 id → 记
  rejected，保持 pending，不兜底转正。
· 盲 AI 原则：渲染只给「候选 ID/名字/类型/状态/来源」这些职责所需信息，
  不讲程序内部如何写入。
· 有序度：读坏档/坏行一律当空，不抛；单条校验失败只记 rejected 不阻断。
· 剃刀原理：只做候选目录 + 校验 + 链接/拒绝记录；不新建状态类型，复用
  既有 extraction.temp 的 resolved/关联留痕写口。
· 开关法：本层不设独立开关，只在 ``ENTITY_SCAN_ENABLED`` 开态扫描路径内
  被调用；关态钩子直接返回，零读取零写入。

数据形状
--------
``candidate_catalog(state)``::

    {"confirmed": [{"id", "name", "aliases", "type", "status": "confirmed"}],
     "pending":   [{"temp_id", "name", "etype", "source", "status": "pending",
                    "reference_count", "last_reference"}]}

``check_link(...)`` 返回::

    {"ok": bool, "reason": str, "role": "confirmed"|"pending"|"",
     "candidate": dict|None, "candidate_id": str,
     "candidate_links": [ ... ], "rejected": [ ... ]}
"""
from __future__ import annotations

MODULE_NAME = "reference_resolution"

EXTRACTION_TYPE = "extraction"
EXTRACTION_TEMP_KEY = "temp"
PENDING_KIND_ENTITY = "pending_entity"
STATUS_PENDING = "pending"
STATUS_RESOLVED = "resolved"
SOURCE_DEFAULT = "extraction.temp"
ETYPE_PLACE = "place"
ETYPE_UNKNOWN = "unknown"

_TYPE_HINT_TO_ETYPE = {
    "person": "npc",
    "object": "item",
}


def _text(value, limit: int = 200) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _pending_etype(entry: dict) -> str:
    """pending 行的实体类型（只读既有字段，不猜；缺省 unknown）。"""
    for key in ("etype", "etype_hint", "type_hint", "type", "entity_type"):
        raw = str((entry or {}).get(key) or "").strip().lower()
        if raw:
            return _TYPE_HINT_TO_ETYPE.get(raw, raw)
    return ETYPE_UNKNOWN


def _pending_rows(state) -> list[dict]:
    """读 ``extraction.temp``（只读防呆；坏档/非列表 → 空）。"""
    try:
        temp = state.get_data(EXTRACTION_TYPE, EXTRACTION_TEMP_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆：读不到当空
        return []
    if not isinstance(temp, list):
        return []
    return [row for row in temp if isinstance(row, dict)]


# ============================================================
# 候选目录
# ============================================================
def candidate_catalog(state) -> dict:
    """统一候选目录：confirmed（已确认实体）＋ pending（extraction.temp）。

    只读；任何读失败降级为空列表，不抛。confirmed 行带实体 type；
    pending 行带 temp_id/name/etype/source/status，明确是待确认候选。
    """
    confirmed: list[dict] = []
    try:
        from coc import entity_scan as _es   # 延迟 import：避免与 entity_scan 循环
        known = _es.known_entities(state) or []
    except Exception:      # noqa: BLE001 - 名册读失败按空
        known = []
    for row in known:
        if not isinstance(row, dict):
            continue
        eid = _text(row.get("id"), 120)
        name = _text(row.get("name"), 120)
        if not eid or not name:
            continue
        etype = ""
        try:
            ent = state.get_entity(eid) or {}
            etype = str(ent.get("type") or "").strip().lower()
        except Exception:      # noqa: BLE001 - 只读防呆
            etype = ""
        aliases: list[str] = []
        for alias in row.get("aliases") or []:
            a = _text(alias, 120)
            if a and a != name and a not in aliases:
                aliases.append(a)
        confirmed.append({
            "id": eid,
            "name": name,
            "aliases": aliases,
            "type": etype,
            "status": "confirmed",
        })

    pending: list[dict] = []
    for entry in _pending_rows(state):
        if str(entry.get("kind") or "") != PENDING_KIND_ENTITY:
            continue
        if str(entry.get("status") or "") != STATUS_PENDING:
            continue
        temp_id = _text(entry.get("id") or entry.get("temp_id"), 120)
        name = _text(entry.get("name"), 120)
        if not temp_id or not name:
            continue
        pending.append({
            "temp_id": temp_id,
            "name": name,
            "etype": _pending_etype(entry),
            "source": _text(entry.get("source"), 80) or SOURCE_DEFAULT,
            "status": STATUS_PENDING,
            "reference_count": len(entry.get("reference_links") or []),
            "last_reference": dict(entry.get("last_reference") or {}),
        })
    return {"confirmed": confirmed, "pending": pending}


def render_candidates(catalog) -> str:
    """渲染【候选名单】文本（只给回检 AI 看）。

    pending 段明确写「待确认、不是事实」，防止 AI 把待确认候选当既成事实。
    """
    cat = catalog if isinstance(catalog, dict) else {}
    confirmed = [c for c in (cat.get("confirmed") or [])
                 if isinstance(c, dict)]
    pending = [c for c in (cat.get("pending") or []) if isinstance(c, dict)]
    lines: list[str] = ["【候选名单】"]
    lines.append("已确认（程序事实）：")
    if confirmed:
        for c in confirmed:
            name = _text(c.get("name"), 120)
            if not name:
                continue
            line = f"- id={_text(c.get('id'), 120)} {name}"
            bits: list[str] = []
            etype = _text(c.get("type"), 40)
            if etype:
                bits.append(f"类型：{etype}")
            aliases = [_text(a, 120) for a in (c.get("aliases") or [])]
            aliases = [a for a in aliases if a]
            if aliases:
                bits.append("别名：" + "、".join(dict.fromkeys(aliases)))
            if bits:
                line += "（" + "；".join(bits) + "）"
            lines.append(line)
    else:
        lines.append("（无）")
    lines.append("待确认（待确认、不是事实；尚未转正的候选，不得当作既成事实）：")
    if pending:
        for c in pending:
            name = _text(c.get("name"), 120)
            if not name:
                continue
            etype = _text(c.get("etype"), 40) or ETYPE_UNKNOWN
            source = _text(c.get("source"), 80) or SOURCE_DEFAULT
            status = _text(c.get("status"), 40) or STATUS_PENDING
            lines.append(
                f"- temp_id={_text(c.get('temp_id'), 120)} {name}"
                f"（类型：{etype}；来源：{source}；状态：{status}；"
                f"待确认、不是事实）")
    else:
        lines.append("（无）")
    return "\n".join(lines)


# ============================================================
# 候选校验 / 链接校验
# ============================================================
def validate_candidate(catalog, candidate_id) -> dict:
    """校验 candidate_id 是否存在于目录且状态/类型可判。

    返回 ``{ok, reason, role, candidate}``：
    · confirmed 目录里按 id 命中 → role=confirmed；
    · pending 目录里按 temp_id 命中且 status=pending → role=pending；
    · pending 已 resolved 且带 entity_id（同轮刚转正）→ role=confirmed，
      candidate 归一为实体 id/name/type；
    · 不存在 / 状态非法 / 空 id → ok=False + reason。
    """
    cid = _text(candidate_id, 120)
    if not cid:
        return {"ok": False, "reason": "empty_candidate_id", "role": "",
                "candidate": None}
    cat = catalog if isinstance(catalog, dict) else {}
    for c in cat.get("confirmed") or []:
        if not isinstance(c, dict):
            continue
        if _text(c.get("id"), 120) == cid:
            return {"ok": True, "reason": "", "role": "confirmed",
                    "candidate": dict(c)}
    for p in cat.get("pending") or []:
        if not isinstance(p, dict):
            continue
        if _text(p.get("temp_id"), 120) != cid:
            continue
        st = _text(p.get("status"), 40).lower()
        if st == STATUS_RESOLVED and _text(p.get("entity_id"), 120):
            cand = dict(p)
            cand["id"] = _text(p.get("entity_id"), 120)
            cand["type"] = _text(p.get("etype"), 40) or ETYPE_UNKNOWN
            cand["status"] = "confirmed"
            return {"ok": True, "reason": "", "role": "confirmed",
                    "candidate": cand}
        if st != STATUS_PENDING:
            return {"ok": False,
                    "reason": f"candidate_status:{st or 'unknown'}",
                    "role": "", "candidate": None}
        etype = _text(p.get("etype"), 40) or ETYPE_UNKNOWN
        if not etype:
            return {"ok": False, "reason": "candidate_type_unknown",
                    "role": "", "candidate": None}
        cand = dict(p)
        cand["etype"] = etype
        return {"ok": True, "reason": "", "role": "pending",
                "candidate": cand}
    return {"ok": False, "reason": "unknown_candidate", "role": "",
            "candidate": None}


def check_link(catalog, candidate_id, mention_text, narrative_text) -> dict:
    """校验 mention → candidate 链接（id 存在 + 状态可判 + 逐字证据）。

    证据 = mention_text 必须逐字出现在本轮叙事原文（narrative_text）里；
    空证据/子串不成立 → rejected（reason=no_evidence），保持 pending。
    返回值统一带 ``candidate_links`` 与 ``rejected``。
    """
    text = _text(mention_text, 200)
    narrative = str(narrative_text or "")
    cid = _text(candidate_id, 120)
    out: dict = {"ok": False, "reason": "", "role": "",
                 "candidate": None, "candidate_id": cid,
                 "candidate_links": [], "rejected": []}
    v = validate_candidate(catalog, cid)
    if not v.get("ok"):
        out["reason"] = str(v.get("reason") or "invalid_candidate")
        out["rejected"].append({
            "candidate_id": cid, "mention": text,
            "reason": out["reason"], "action": "rejected"})
        return out
    cand = v.get("candidate") or {}
    if not text or text not in narrative:
        out["reason"] = "no_evidence"
        out["rejected"].append({
            "candidate_id": cid, "mention": text,
            "reason": "no_evidence", "action": "rejected",
            "candidate_name": _text(cand.get("name"), 120),
            "candidate_status": v.get("role") or ""})
        return out
    role = str(v.get("role") or "")
    etype = _text(cand.get("type") or cand.get("etype"), 40)
    link_row: dict = {
        "candidate_id": cid,
        "mention": text,
        "quote": text,
        "candidate_name": _text(cand.get("name"), 120),
        "candidate_type": etype,
        "candidate_status": role,
        "role": role,
        "action": "linked",
        "reason": "",
    }
    if role == "pending":
        link_row["temp_id"] = cid
    else:
        link_row["entity_id"] = _text(cand.get("id"), 120)
    out.update({
        "ok": True,
        "reason": "",
        "role": role,
        "candidate": cand,
        "candidate_links": [link_row],
    })
    return out


def mark_pending_resolved(state, temp_id, entity_id, round_no: int = 0,
                          matched_by: str = "", catalog=None) -> bool:
    """把 ``extraction.temp`` 里指定 pending 行标 resolved（唯一状态写口）。

    只改该行的 status/entity_id/resolved_round/resolved_by；不建实体、不写
    别名、不碰其他行。若传入 catalog（同轮内存目录），同步把对应 pending
    行标 resolved + entity_id，供同轮后续 mention 归到同一实体。
    返回是否真的改了状态；读/写失败一律 False（调用方记报告，不阻断）。
    """
    tid = _text(temp_id, 120)
    eid = _text(entity_id, 120)
    if not tid or not eid:
        return False
    r = int(round_no or 0)
    changed = False
    try:
        temp = state.get_data(EXTRACTION_TYPE, EXTRACTION_TEMP_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        temp = []
    if isinstance(temp, list):
        for entry in temp:
            if not isinstance(entry, dict):
                continue
            if (str(entry.get("kind") or "") != PENDING_KIND_ENTITY
                    or str(entry.get("status") or "") != STATUS_PENDING):
                continue
            entry_id = _text(entry.get("id") or entry.get("temp_id"), 120)
            if entry_id != tid:
                continue
            entry["status"] = STATUS_RESOLVED
            entry["entity_id"] = eid
            entry["resolved_round"] = r
            if matched_by:
                entry["resolved_by"] = str(matched_by)
            changed = True
            break
        if changed:
            try:
                state.set_data(EXTRACTION_TYPE, EXTRACTION_TEMP_KEY, temp,
                               source=MODULE_NAME)
            except Exception:      # noqa: BLE001 - 写失败调用方记报告
                changed = False
    if isinstance(catalog, dict):
        for row in catalog.get("pending") or []:
            if not isinstance(row, dict):
                continue
            if _text(row.get("temp_id"), 120) == tid:
                row["status"] = STATUS_RESOLVED
                row["entity_id"] = eid
                break
    return changed


def _append_pending_outcome(state, temp_id, outcome: dict, *, field: str) -> bool:
    """把一次候选关联/拒绝留在原 pending 行；不创建实体、不写事实表。"""
    tid = _text(temp_id, 120)
    if not tid or not isinstance(outcome, dict):
        return False
    try:
        temp = state.get_data(EXTRACTION_TYPE, EXTRACTION_TEMP_KEY, []) or []
        if not isinstance(temp, list):
            return False
        changed = False
        for entry in temp:
            if not isinstance(entry, dict):
                continue
            if (str(entry.get("kind") or "") != PENDING_KIND_ENTITY
                    or str(entry.get("status") or "") != STATUS_PENDING):
                continue
            if _text(entry.get("id") or entry.get("temp_id"), 120) != tid:
                continue
            rows = list(entry.get(field) or [])
            signature = (outcome.get("round"), outcome.get("mention"),
                         outcome.get("quote"), outcome.get("action"),
                         outcome.get("reason"))
            duplicate = any(
                (r.get("round"), r.get("mention"), r.get("quote"),
                 r.get("action"), r.get("reason")) == signature
                for r in rows if isinstance(r, dict))
            if not duplicate:
                rows.append(dict(outcome))
                entry[field] = rows[-8:]
                changed = True
            if field == "reference_links":
                entry["last_reference"] = dict(outcome)
            else:
                entry["last_reference_rejection"] = dict(outcome)
            break
        if changed or any(
                isinstance(e, dict)
                and _text(e.get("id") or e.get("temp_id"), 120) == tid
                for e in temp):
            state.set_data(EXTRACTION_TYPE, EXTRACTION_TEMP_KEY, temp,
                           source=MODULE_NAME)
            return True
    except Exception:      # noqa: BLE001 - 关联留痕失败不阻断本轮
        return False
    return False


def remember_pending_link(state, link: dict, *, round_no: int = 0) -> bool:
    """持久化 pending 非 place 的 linked_only 关联，状态仍保持 pending。"""
    row = dict(link or {})
    outcome = {
        "candidate_id": _text(row.get("candidate_id") or row.get("temp_id"), 120),
        "temp_id": _text(row.get("temp_id") or row.get("candidate_id"), 120),
        "mention": _text(row.get("mention"), 120),
        "quote": _text(row.get("quote"), 200),
        "action": "linked_only",
        "status": STATUS_PENDING,
        "round": int(round_no or 0),
        "reason": "",
    }
    if not outcome["temp_id"] or not outcome["mention"] or not outcome["quote"]:
        return False
    return _append_pending_outcome(
        state, outcome["temp_id"], outcome, field="reference_links")


def remember_rejection(state, candidate_id, rejection: dict, *,
                       round_no: int = 0) -> bool:
    """记录可定位 pending 候选的拒绝原因；unknown id 自然无处写入。"""
    row = dict(rejection or {})
    outcome = {
        "candidate_id": _text(candidate_id, 120),
        "mention": _text(row.get("mention"), 120),
        "quote": _text(row.get("quote"), 200),
        "action": "rejected",
        "status": "rejected",
        "round": int(round_no or 0),
        "reason": _text(row.get("reason"), 80) or "invalid_candidate",
    }
    return _append_pending_outcome(
        state, _text(candidate_id, 120), outcome, field="reference_rejections")
