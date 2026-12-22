# -*- coding: utf-8 -*-
"""pending_entity 去重与生命周期 v0
=====================================================================

定位
----
`coc/entity_intake.py` 只把 `new_entity` 归属行产出为**当轮提案**
（`pending_entities[]`，一次一份、轮间不合并）。本模块补上提案的**稳定集合**：

  1. 独立状态类型 `entity_intake_pending`（扩展类型，不进实体表）；
  2. 归一 `canonical_key`（去首尾空白/标点、去前置量词）；
  3. 同类型 + 同归一 → 同一 pending（跨轮只更新，不新增）；被语义变体合并
     v1 并进 canonical 行的称呼（在 `variants[]` 里）再出现也归回该行；
  4. 同名不同类型 → 分开（两条 pending 都标 `ambiguous_type` 并互相登记）；
  5. 语义变体（账房先生/姓陆/陆先生）v0 **不自动合并**，只标 `variant_of`
     候选（程序只做字面重叠候选，不做近义判断；合并留人工/AI v1）；
  6. 生命周期 `pending|matched|registered|rejected|expired`，超 N 轮未动
     → expired（N=20，可用 `ENTITY_INTAKE_PENDING_EXPIRE_ROUNDS` 配）；
  7. 全程只读实体表；**不写 entity_entry、不建实体、不注册**。

存储形状
--------
`state.typed_data.entity_intake_pending.store`：:

    {"version": 1, "seq": 3, "raw_total": 46,
     "rows": [{
        "pending_id": "pend_0001",
        "canonical_key": "马灯",
        "name": "马灯",
        "type": "item",                 # npc/place/item/unknown（etype）
        "variants": ["一盏马灯", "马灯"],
        "refs": [{"round": 3, "source": "input",
                  "name": "一盏马灯", "span": [21, 25]}],
        "status": "pending",
        "created_round": 3,
        "last_seen_round": 5,
        "type_hints": ["object"],
        "reason": "……",
        "ambiguous_type": false,        # 同名不同类型时 true
        "ambiguous_with": [],           # 同名不同类型的其它 pending_id
        "variant_of": "",               # 语义变体候选（只标，不合并）
        "matched_entity_id": "",        # matched/registered 时指向实体
        "status_round": 0,
        "status_reason": ""
     }]}

生命周期
----------------------
· 新建 → `pending`；
· 已登记实体名/别名与 pending 归一相同：
  - 实体 `created_round < pending.created_round` → `matched`（早就存在）；
  - 实体 `created_round >= pending.created_round` → `registered`（此后落册）；
· 人工/规则拒绝 → `rejected`（`reject()` / `set_status()`）；
· `round - last_seen_round >= N` → `expired`（只从 pending 过期；N=20）；
· 终态不再流转（重复置同态幂等返回 ok）。

接线
----
`coc/entity_intake.run_intake` 在产出 `pending_entities` 后调用
`pending_entity.ingest(state, rows, round_no, save=save)`；开关
`config.ENTITY_INTAKE_PENDING_ENABLED` 缺省 0：关态一次判断直接返回，
零状态写入、零 trace、报告不追加 `pending_store` 字段（开关法）。
本模块不装配独立阶段钩子——它是 intake 提案面的存储，不是第二个扫描器。

语义变体 v1
------------------------------------------------
`variant_of` 只是字面候选，本身不改集合。高置信的 same/variant 合并由下游
`coc/pending_variant.py` 在本轮 ingest 之后按 AI 判定执行（开关
`ENTITY_INTAKE_PENDING_VARIANT_ENABLED` 缺省 0）；本模块只提供公开的
`read_store` / `save_store` 两个归口读写口，合并后的 `merged_from[]` 仍写在
本存储的行里，不写 entity_entry。

宪法依据
--------------------------------------------------
· 分工原则：程序只做**字面**归一/合并（标点、前置量词、同名同类型），
  「两个称呼是不是同一个人/物」中的语义判断不归程序——语义变体只标候选，
  不合并，判断权留给人/AI v1。
· AI 判断权保留：程序不替 AI 决定 `new_entity`；只消费 AI 已判的提案，
  不新增判定；`variant_of` 仅是重叠候选，不是合并决定。
· 盲 AI 原则：本模块不调 LLM、不改提示词、不进上下文，无新增 AI 可见面。
· 开关法：`ENTITY_INTAKE_PENDING_ENABLED` 缺省 0；关态零写入、零 trace。
· 有序度：坏档/缺字段/单条残缺 → 跳过该条，不抛、不阻断本轮；生命周期
  超时只标 expired，不物理删除（可回看）。
· 剃刀原理：只建「归一 → 合并 → 标歧义/变体候选 → 生命周期」一条链；
  不做语义自动合并、不接落册、不写实体表、不加钩子/工具/ctx 槽位。
"""
from __future__ import annotations

import copy
import re

import config  # noqa: E402  （开关/过期轮数运行时读——测试可 patch）
from coc.entity_scan import known_entities as _known_entities  # noqa: E402  （已登记名字/别名单源，只读）
from coc.entity_scan import normalize_mention as _normalize_mention  # noqa: E402  （称呼归一同源）

MODULE_NAME = "pending_entity"
STATE_TYPE = "entity_intake_pending"   # 独立扩展类型（不进实体表）
STORE_KEY = "store"
STORE_VERSION = 1

# ---- 生命周期 ----
STATUS_PENDING = "pending"
STATUS_MATCHED = "matched"
STATUS_REGISTERED = "registered"
STATUS_REJECTED = "rejected"
STATUS_EXPIRED = "expired"
STATUSES = (STATUS_PENDING, STATUS_MATCHED, STATUS_REGISTERED,
            STATUS_REJECTED, STATUS_EXPIRED)
TERMINAL_STATUSES = (STATUS_MATCHED, STATUS_REGISTERED,
                     STATUS_REJECTED, STATUS_EXPIRED)
# 允许的流转：pending → 终态；终态不再流转（同态重复置为幂等）
_ALLOWED_TRANSITIONS = {
    STATUS_PENDING: set(TERMINAL_STATUSES),
    STATUS_MATCHED: set(),
    STATUS_REGISTERED: set(),
    STATUS_REJECTED: set(),
    STATUS_EXPIRED: set(),
}

EXPIRE_ROUNDS = 20                     # 默认 N=20（可配）

# ---- 类型（type = 实体类型；type_hint 只做映射提示）----
ENTITY_TYPES = ("npc", "place", "item", "unknown")
TYPE_HINT_TO_ETYPE = {
    "person": "npc",
    "place": "place",
    "object": "item",
    "org": "unknown",
    "pronoun": "unknown",
    "unknown": "unknown",
}

# ---- 归一词表（前置量词；只剥开头一处，可连续）----
QUANTIFIERS = ("一盏", "一个", "一位", "一张", "一条", "一只", "一封",
               "一座", "一间", "一家", "一把", "一支")
_LEFT_TRIM_RE = re.compile(r"^[\s\W_]+", re.UNICODE)
_RIGHT_TRIM_RE = re.compile(r"[\s\W_]+$", re.UNICODE)
_QUANT_RE = re.compile(r"^(?:" + "|".join(QUANTIFIERS) + r")")
_WS_RE = re.compile(r"\s+")

MAX_NAME_CHARS = 40                    # 单条称呼上限（只截断，不改写）
MAX_REFS = 40                          # 单 pending 保留最近 refs 条数
MAX_REASON_CHARS = 200
MAX_STATUS_REASON_CHARS = 200


# ============================================================
# 开关 / 配置
# ============================================================
def enabled() -> bool:
    """开关：ENTITY_INTAKE_PENDING_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "ENTITY_INTAKE_PENDING_ENABLED", False))


def expire_rounds() -> int:
    """过期轮数 N：config 缺省 20；非法值回退 20（不制造新故障）。"""
    raw = getattr(config, "ENTITY_INTAKE_PENDING_EXPIRE_ROUNDS", EXPIRE_ROUNDS)
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return EXPIRE_ROUNDS
    return n if n >= 1 else EXPIRE_ROUNDS


# ============================================================
# 归一（纯函数，测试直调）
# ============================================================
def _strip_edges(text: str) -> str:
    """去首尾空白 + 标点/括号/引号/句读（中文标点属 \\W，不会被当字）。"""
    return _RIGHT_TRIM_RE.sub("", _LEFT_TRIM_RE.sub("", str(text or "")))


def clean_name(text) -> str:
    """展示名：去首尾空白/标点 + 去前置量词（可连续，最多 4 轮）。"""
    s = str(text or "").strip()[:MAX_NAME_CHARS]
    for _ in range(4):
        t = _strip_edges(s)
        u = _strip_edges(_QUANT_RE.sub("", t))
        if u == s:
            break
        s = u
    return s


def canonical_key(text) -> str:
    """比较键：展示名再去全部空白并小写（只做书写差异归一，不做近义归并）。"""
    return _WS_RE.sub("", clean_name(text)).lower()


def normalize_type(row) -> str:
    """归属行 → 实体类型（npc/place/item/unknown）。

    优先 `etype_hint`（intake 已把 person→npc / object→item 等），缺省按
    `type_hint` 映射；两处都没有/非法 → unknown（不猜）。
    """
    row = row or {}
    etype = str(row.get("etype_hint") or "").strip().lower()
    if etype in ENTITY_TYPES:
        return etype
    hint = str(row.get("type_hint") or "").strip().lower()
    return TYPE_HINT_TO_ETYPE.get(hint, "unknown")


def _longest_common_substring_len(a: str, b: str) -> int:
    """最长公共子串长度（仅用于 variant_of 候选；O(len(a)*len(b))）。"""
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, start=1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def is_variant_candidate(key_a: str, key_b: str) -> bool:
    """语义变体**候选**判据（只标，不合并）：同类型由调用方保证。

    只认字面重叠：较短键（≥2 字）是较长键的子串，或最长公共子串 ≥2 字。
    「账房先生 / 陆先生」共享「先生」→ 候选；「姓陆 / 陆先生」只共享 1 字
    → 不标（程序不猜姓氏指代，留 AI v1）。候选会有误报，故只作候选。
    """
    if not key_a or not key_b or key_a == key_b:
        return False
    short, long = ((key_a, key_b) if len(key_a) <= len(key_b)
                   else (key_b, key_a))
    if len(short) >= 2 and short in long:
        return True
    return _longest_common_substring_len(key_a, key_b) >= 2


def _best_variant(rows: list[dict], key: str, etype: str) -> dict | None:
    """在既有 pending 里挑一个最相关的语义变体候选（同类型，字面重叠最长）。"""
    best = None
    best_score = (0, 0, 0)
    for order, row in enumerate(rows or []):
        if not isinstance(row, dict) or row.get("type") != etype:
            continue
        other = str(row.get("canonical_key") or "")
        if not is_variant_candidate(key, other):
            continue
        short, long = ((key, other) if len(key) <= len(other) else (other, key))
        score = (1000 + len(short) if len(short) >= 2 and short in long
                 else _longest_common_substring_len(key, other))
        cand = (score, -order, order)
        if cand > best_score:
            best_score = cand
            best = row
    return best


def _match_by_variant(rows: list[dict], key: str, etype: str) -> dict | None:
    """合并后的变体再出现 → 归回 canonical 行（语义变体合并 v1 的下游约定）。

    `pending_variant` 把被并行并进 canonical 后，canonical 行的 `variants[]`
    留着被并行的称呼；后续轮同一称呼再被提为提案时，按 variants 的归一键
    命中即回到 canonical 行（只更新），不再新开一条把合并结果冲掉。
    只认同类型；只读，不改任何行。
    """
    if not key:
        return None
    for row in rows or []:
        if not isinstance(row, dict) or row.get("type") != etype:
            continue
        for variant in row.get("variants") or []:
            if canonical_key(variant) == key:
                return row
    return None


# ============================================================
# 存储读写（唯一写入面 = 本模块的 STATE_TYPE）
# ============================================================
def _empty_store() -> dict:
    return {"version": STORE_VERSION, "seq": 0, "raw_total": 0, "rows": []}


def _ensure_type(state) -> None:
    """注册扩展状态类型（幂等；不进冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="pending_entity 提案稳定集合（去重/生命周期；只读审计，"
                    "不写实体表、不参与叙事）")


def _load(state) -> dict:
    """读 store；缺档/坏档/旧版 → 空 store（有序度：不为读失败制造故障）。"""
    try:
        raw = state.get_data(STATE_TYPE, STORE_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        raw = None
    if not isinstance(raw, dict):
        return _empty_store()
    try:
        store = copy.deepcopy(raw)
    except Exception:      # noqa: BLE001 - 坏档不抛
        return _empty_store()
    if not isinstance(store.get("rows"), list):
        store["rows"] = []
    try:
        store["seq"] = int(store.get("seq") or 0)
    except (TypeError, ValueError):
        store["seq"] = 0
    try:
        store["raw_total"] = int(store.get("raw_total") or 0)
    except (TypeError, ValueError):
        store["raw_total"] = 0
    store.setdefault("version", STORE_VERSION)
    return store


def _save(state, store: dict) -> None:
    _ensure_type(state)
    state.set_data(STATE_TYPE, STORE_KEY, store, source=MODULE_NAME)


def read_store(state) -> dict:
    """公开只读口：pending store 的深拷贝（变体合并 v1 消费；本模块仍唯一归口）。

    缺档/坏档 → 空 store（与内部 `_load` 同口径），不抛。
    """
    return _load(state)


def save_store(state, store: dict) -> None:
    """公开写口：把 store 落回 `entity_intake_pending`。

    只供本存储的维护方（语义变体合并 v1）在同一归口下写回；写入面仍是
    `entity_intake_pending`，不碰 entity/entity_entry。
    """
    _save(state, store)



def _ref_from_row(row: dict, round_no: int) -> dict:
    span = (row or {}).get("span")
    return {"round": int(round_no or 0),
            "source": str((row or {}).get("source") or "")[:20],
            "name": str((row or {}).get("name")
                        or (row or {}).get("text") or "")[:MAX_NAME_CHARS],
            "span": list(span) if isinstance(span, (list, tuple))
            and len(span) == 2 else None}


def _new_record(store: dict, raw_name: str, row: dict,
                round_no: int) -> dict:
    store["seq"] = int(store.get("seq") or 0) + 1
    etype = normalize_type(row)
    hint = str((row or {}).get("type_hint") or "").strip().lower()
    return {
        "pending_id": f"pend_{store['seq']:04d}",
        "canonical_key": canonical_key(raw_name),
        "name": clean_name(raw_name),
        "type": etype,
        "variants": [str(raw_name)[:MAX_NAME_CHARS]],
        "refs": [_ref_from_row(row, round_no)],
        "status": STATUS_PENDING,
        "created_round": int(round_no or 0),
        "last_seen_round": int(round_no or 0),
        "type_hints": [hint] if hint else [],
        "reason": str((row or {}).get("reason") or "")[:MAX_REASON_CHARS],
        "ambiguous_type": False,
        "ambiguous_with": [],
        "variant_of": "",
        "matched_entity_id": "",
        "status_round": 0,
        "status_reason": "",
    }


def _touch(record: dict, raw_name: str, row: dict, round_no: int) -> None:
    """同一 pending 的跨轮/同轮更新：variants/refs/type_hints/理由/最后出现轮。"""
    variant = str(raw_name)[:MAX_NAME_CHARS]
    if variant and variant not in record["variants"]:
        record["variants"].append(variant)
    hint = str((row or {}).get("type_hint") or "").strip().lower()
    if hint and hint not in record["type_hints"]:
        record["type_hints"].append(hint)
    ref = _ref_from_row(row, round_no)
    if not any(r.get("round") == ref["round"]
               and r.get("source") == ref["source"]
               and r.get("name") == ref["name"]
               and r.get("span") == ref["span"]
               for r in record["refs"]):
        record["refs"].append(ref)
        if len(record["refs"]) > MAX_REFS:
            del record["refs"][:len(record["refs"]) - MAX_REFS]
    record["last_seen_round"] = max(int(record.get("last_seen_round") or 0),
                                    int(round_no or 0))
    reason = str((row or {}).get("reason") or "")[:MAX_REASON_CHARS]
    if reason:
        record["reason"] = reason


def _status_counts(rows: list[dict]) -> dict:
    counts = {s: 0 for s in STATUSES}
    for row in rows or []:
        st = (row or {}).get("status")
        if st in counts:
            counts[st] += 1
    counts["total"] = len(rows or [])
    counts["ambiguous_type"] = sum(
        1 for row in rows or [] if row.get("ambiguous_type"))
    counts["variant_candidates"] = sum(
        1 for row in rows or [] if row.get("variant_of"))
    return counts


def list_rows(state, status: str = "") -> list[dict]:
    """只读：全部 pending 行（可按 status 过滤），按创建顺序。"""
    rows = [r for r in _load(state).get("rows") or [] if isinstance(r, dict)]
    st = str(status or "").strip().lower()
    if st:
        rows = [r for r in rows if r.get("status") == st]
    return rows


def get_row(state, pending_id: str) -> dict | None:
    """只读：按 pending_id 取一行；无 → None。"""
    pid = str(pending_id or "").strip()
    for row in _load(state).get("rows") or []:
        if isinstance(row, dict) and row.get("pending_id") == pid:
            return row
    return None


def status_counts(state) -> dict:
    """只读：当前状态分布（含 total/ambiguous_type/variant_candidates）。"""
    return _status_counts(list_rows(state))


# ============================================================
# 生命周期：匹配 / 落册 / 拒绝 / 过期
# ============================================================
def _type_compatible(pending_type: str, entity_type: str) -> bool:
    """类型对齐：同类型，或任一侧 unknown（不因类型缺失阻断匹配）。"""
    if pending_type == entity_type:
        return True
    return pending_type == "unknown" or entity_type == "unknown"


def _registered_index(state) -> dict:
    """已登记名字/别名 → {canonical_key: [{entity_id, type, created_round, display}]}。

    只读：单源 `entity_scan.known_entities`（名字 + core.aliases + alias 条目），
    类型/创建轮从 `state.get_entity` 取；读失败跳过，不抛。
    """
    index: dict[str, list[dict]] = {}
    try:
        known = _known_entities(state) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return index
    for ent in known:
        if not isinstance(ent, dict):
            continue
        eid = str(ent.get("id") or "").strip()
        if not eid:
            continue
        try:
            full = state.get_entity(eid) or {}
        except Exception:      # noqa: BLE001 - 只读防呆
            full = {}
        etype = str(full.get("type") or "unknown").strip().lower()
        try:
            created = int(full.get("created_round") or 0)
        except (TypeError, ValueError):
            created = 0
        displays = [ent.get("name")] + list(ent.get("aliases") or [])
        seen: set[str] = set()
        for disp in displays:
            key = canonical_key(disp)
            if not key or key in seen:
                continue
            seen.add(key)
            index.setdefault(key, []).append({
                "entity_id": eid,
                "type": etype,
                "created_round": created,
                "display": _normalize_mention(disp) or clean_name(disp),
            })
    return index


def _apply_status(row: dict, status: str, round_no: int,
                  reason: str = "", entity_id: str = "") -> None:
    row["status"] = status
    row["status_round"] = int(round_no or 0)
    row["status_reason"] = str(reason or "")[:MAX_STATUS_REASON_CHARS]
    if entity_id:
        row["matched_entity_id"] = str(entity_id)


def _reconcile(store: dict, state, round_no: int,
               limit: int | None = None) -> dict:
    """把 pending 对账到 matched/registered/expired；返回本轮各流转计数。

    只读实体表：不建实体、不写条目。终态行不再流转。
    """
    r = int(round_no or 0)
    n = expire_rounds() if limit is None else max(1, int(limit))
    index = _registered_index(state)
    moved = {"matched": 0, "registered": 0, "expired": 0}
    for row in store.get("rows") or []:
        if not isinstance(row, dict) or row.get("status") != STATUS_PENDING:
            continue
        key = str(row.get("canonical_key") or "")
        etype = str(row.get("type") or "unknown")
        hits = [h for h in (index.get(key) or [])
                if _type_compatible(etype, str(h.get("type") or "unknown"))]
        if hits:
            created = int(row.get("created_round") or 0)
            new_hits = [h for h in hits
                        if int(h.get("created_round") or 0) >= created]
            pool = new_hits or hits
            pool.sort(key=lambda h: (int(h.get("created_round") or 0),
                                     str(h.get("entity_id") or "")))
            hit = pool[0]
            status = STATUS_REGISTERED if new_hits else STATUS_MATCHED
            reason = ("此后已落册：" if status == STATUS_REGISTERED
                      else "已登记实体命中：")
            _apply_status(row, status, r,
                          reason=reason + str(hit.get("display") or ""),
                          entity_id=str(hit.get("entity_id") or ""))
            moved[status] += 1
            continue
        last_seen = int(row.get("last_seen_round") or 0)
        if r - last_seen >= n:
            _apply_status(row, STATUS_EXPIRED, r,
                          reason=f"连续 {n} 轮未再出现")
            moved[STATUS_EXPIRED] += 1
    return moved


def set_status(state, pending_id: str, status: str, *,
               reason: str = "", entity_id: str = "",
               round_no: int | None = None, save: bool = True) -> dict:
    """显式状态流转（人工/规则）：校验状态与 allowed transition。

    返回 `{ok, pending_id, from, to}`；非法/未找到 → `{ok: False, error: ...}`，
    不写状态（不抛）。
    """
    st = str(status or "").strip().lower()
    if st not in STATUSES:
        return {"ok": False, "error": "invalid_status", "to": st}
    store = _load(state)
    row = None
    for item in store.get("rows") or []:
        if isinstance(item, dict) and item.get("pending_id") == str(pending_id):
            row = item
            break
    if row is None:
        return {"ok": False, "error": "not_found", "pending_id": pending_id}
    old = row.get("status")
    if st != old and st not in _ALLOWED_TRANSITIONS.get(old, set()):
        return {"ok": False, "error": "invalid_transition",
                "from": old, "to": st, "pending_id": pending_id}
    r = int(state.get_round() if round_no is None
            else round_no) if hasattr(state, "get_round") else int(round_no or 0)
    if st == old:
        return {"ok": True, "pending_id": pending_id,
                "from": old, "to": st, "unchanged": True}
    _apply_status(row, st, r, reason=reason, entity_id=entity_id)
    if save:
        _save(state, store)
    return {"ok": True, "pending_id": pending_id, "from": old, "to": st}


def reject(state, pending_id: str, reason: str = "",
           round_no: int | None = None, save: bool = True) -> dict:
    """人工/规则拒绝 → rejected（生命周期终态）。"""
    return set_status(state, pending_id, STATUS_REJECTED, reason=reason,
                      round_no=round_no, save=save)


def reconcile(state, round_no: int, *, save: bool = True,
              expire_rounds_override: int | None = None) -> dict:
    """公开对账口：pending → matched/registered/expired。只读实体表。"""
    store = _load(state)
    moved = _reconcile(store, state, round_no, expire_rounds_override)
    if save and any(moved.values()):
        _save(state, store)
    return {"round": int(round_no or 0), "transitions": dict(moved),
            "status_counts": _status_counts(store.get("rows") or []),
            "saved": bool(save and any(moved.values()))}


# ============================================================
# 一轮摄取：归一 → 合并 → 歧义/变体候选 → 生命周期 → 报告
# ============================================================
def ingest(state, rows, round_no: int = 0, *, save: bool = True,
           expire_rounds_override: int | None = None) -> dict:
    """把本轮 `pending_entities` 提案并入稳定集合；返回本轮报告。

    · 同一 (canonical_key, type) → 更新既有行（variants/refs/last_seen）；
    · 同名不同类型 → 新建行 + 双方 `ambiguous_type=True`；
    · 语义变体 → 新建行 + `variant_of` 候选指针（**不合并**）；
    · 空称呼/归一后空 → 丢弃并计数（不抛）；
    · `save=True` 才写 `entity_intake_pending`；`save=False` 供测试/离线复核，
      返回同一份报告但不落状态。
    永不抛异常（坏行跳过；存储读写异常由调用方兜底）。
    """
    r = int(round_no or 0)
    store = _load(state)
    all_rows = [row for row in store.get("rows") or [] if isinstance(row, dict)]
    store["rows"] = all_rows
    report = {
        "round": r, "input": len(rows or []), "added": 0, "merged": 0,
        "dropped": 0, "ambiguous_type": 0, "variant_candidates": 0,
        "raw_total": int(store.get("raw_total") or 0),
        "deduped_total": len(all_rows), "status_counts": {},
        "transitions": {"matched": 0, "registered": 0, "expired": 0},
        "new_pending_ids": [],
    }
    by_key_type = {(row.get("canonical_key"), row.get("type")): row
                   for row in all_rows}
    for raw_row in rows or []:
        if not isinstance(raw_row, dict):
            report["dropped"] += 1
            continue
        raw_name = str(raw_row.get("name") or raw_row.get("text") or "").strip()
        key = canonical_key(raw_name)
        if not key:
            report["dropped"] += 1
            continue
        etype = normalize_type(raw_row)
        store["raw_total"] = int(store.get("raw_total") or 0) + 1
        existing = by_key_type.get((key, etype))
        if existing is None:
            # 语义变体合并 v1：被并进 canonical 的称呼再出现 → 归回该行更新
            existing = _match_by_variant(all_rows, key, etype)
            if existing is not None:
                by_key_type[(key, etype)] = existing
        if existing is not None:
            _touch(existing, raw_name, raw_row, r)
            report["merged"] += 1
            continue
        # 同名不同类型：分开，双方标 ambiguous_type
        same_key_other_type = [
            row for row in all_rows
            if row.get("canonical_key") == key and row.get("type") != etype]
        new_row = _new_record(store, raw_name, raw_row, r)
        if same_key_other_type:
            new_row["ambiguous_type"] = True
            for other in same_key_other_type:
                other["ambiguous_type"] = True
                oid = str(other.get("pending_id") or "")
                if oid and oid not in new_row["ambiguous_with"]:
                    new_row["ambiguous_with"].append(oid)
                if new_row["pending_id"] not in (
                        other.get("ambiguous_with") or []):
                    other.setdefault("ambiguous_with", []).append(
                        new_row["pending_id"])
            report["ambiguous_type"] += 1
        # 语义变体：只标候选，不合并
        best = _best_variant(all_rows, key, etype)
        if best is not None:
            new_row["variant_of"] = str(best.get("pending_id") or "")
            report["variant_candidates"] += 1
        all_rows.append(new_row)
        by_key_type[(key, etype)] = new_row
        report["added"] += 1
        report["new_pending_ids"].append(new_row["pending_id"])
    moved = _reconcile(store, state, r, expire_rounds_override)
    report["transitions"] = dict(moved)
    report["deduped_total"] = len(all_rows)
    report["raw_total"] = int(store.get("raw_total") or 0)
    report["status_counts"] = _status_counts(all_rows)
    report["total"] = len(all_rows)
    if save:
        _save(state, store)
    report["saved"] = bool(save)
    return report
