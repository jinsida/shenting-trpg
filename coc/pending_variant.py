# -*- coding: utf-8 -*-
"""pending 语义变体合并 v1
=================================================================

定位
----
`coc/pending_entity.py` 做**机械归一**（去标点/前置量词、同类型同
归一合并）与**变体候选** `variant_of`（只标不并）。本模块补上留给 AI
的判断：

  1. 从 pending store 取候选对：同 type、最近 N 轮（缺省 10）、字面重叠
     （子串 / 最长公共子串 ≥2 字，含同前缀同后缀）或同场景（同一轮出现过）；
     每轮最多 10 对；
  2. 交 AI 判定（一批一次）：
     `{index, relation: same|variant|distinct|unknown, confidence,
       evidence, canonical}`；
  3. 程序只做阈值与合法性校验（不替 AI 判）：
     · `same`/`variant` ∧ `confidence ≥ 0.8` ∧ canonical 能对到这对里的
       一条 → 合并；
     · `distinct` / `unknown` / 低置信 / canonical 对不上 → 不并；
  4. 合并只改 pending store：把被并行的 `variants` / `refs` / `last_seen` /
     `type_hints` / `ambiguous_with` 并进 canonical 行，`pending_id` /
     `canonical_key` / `name` / `created_round` 保持不变；被并行从 rows 移除，
     其 `pending_id` 与判定理由留在 canonical 行的 `merged_from[]`（审计留痕）。

不写实体表
----------
全文件零 `create_entity` / `update_entity` / `set_entity_field` /
`delete_entity` / `entity_model.add_entry` 调用；只经
`coc.pending_entity.read_store` / `save_store` 读写自己的
`entity_intake_pending` 存储，绝不写 `entity_entry`、不建实体、不注册。

接线
----
`coc.entity_intake.run_intake` 在 `pending_entity.ingest` 之后按开关
`config.ENTITY_INTAKE_PENDING_VARIANT_ENABLED`（缺省 0）调用本模块
`merge_variants`；需 `ENTITY_INTAKE_PENDING_ENABLED=1`（没有 store 就没有
候选）。关态一次判断直接返回：零 LLM、零状态写入、零 trace、报告不追加
`pending_variant` 字段（开关法）。不新增阶段钩子——这是 pending 存储的下游。

宪法依据
--------------------------------------------------
· 分工原则：「两个称呼是不是同一个东西」是语义判断，整条交给 AI；程序只
  做字面候选、阈值、合法性校验与合并动作（客观是否）。
· AI 判断权保留：程序不预判 relation、不替 AI 选 canonical、不兜底合并；
  AI 没判 / 判 unknown / 低置信 / canonical 不在候选对内 → 一律不并。
· 盲 AI 原则：提示词只讲职责（称呼整理员）/ 它看到的材料（两个称呼、写法、
  出现轮次）/ 输出规范；不提系统、程序、模块、下游处理、存储。
· 开关法：`ENTITY_INTAKE_PENDING_VARIANT_ENABLED` 缺省 0；关态与加本模块
  之前逐项相同（零 LLM、零写入、零新字段、零 trace）。
· 有序度：LLM 超时 / JSON 坏 / 单条残缺 / 坏行 → 只降级为「本轮不并」，
  不抛、不断轮；重发上限 1 次；合并失败逐条跳过，不整批回滚。
· 剃刀原理：只建「取候选对 → AI 判 → 阈值 → 合并 + 留痕」一条链；
  不写实体表、不接落册、不做 RAG、不做 embedding、不改 KP 提示。
"""
from __future__ import annotations

import asyncio
import json
import re

import config  # noqa: E402  （开关/轮数/对数运行时读——测试可 patch）
from coc import pending_entity as _pe  # noqa: E402  （pending store 唯一读写面）
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先，多实例同进程不串台）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "pending_variant"

# ---- 关系与阈值 ----
REL_SAME = "same"
REL_VARIANT = "variant"
REL_DISTINCT = "distinct"
REL_UNKNOWN = "unknown"
RELATIONS = (REL_SAME, REL_VARIANT, REL_DISTINCT, REL_UNKNOWN)
MERGE_RELATIONS = (REL_SAME, REL_VARIANT)
CONFIDENCE_MERGE = 0.8                 # same/variant 且 ≥ 此值 → 合并

# ---- 候选对 ----
DEFAULT_RECENT_ROUNDS = 10             # 最近 N 轮（默认 10）
DEFAULT_MAX_PAIRS = 10                 # 每轮最多 10 对
MAX_VARIANTS_IN_VIEW = 6               # 送 AI 的写法上限（只截断）
MAX_ROUNDS_IN_VIEW = 8                 # 送 AI 的轮次上限（只截断）
MAX_NAME_CHARS = 40
MAX_EVIDENCE_CHARS = 200
MAX_CANONICAL_CHARS = 40
MAX_MERGED_FROM = 50                   # 单条 pending 保留的合并来源上限

# ---- LLM 调用（一轮一次；JSON 坏重发 1 次）----
AI_TEMPERATURE = 0.0
AI_MAX_TOKENS = 900
AI_TIMEOUT = 25.0
AI_ATTEMPTS = 2
RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"

# AI 偶尔用中文写关系；只做写法归一，不改变判断（非法值仍按 unknown）
RELATION_ALIASES = {
    "same": REL_SAME, "同一": REL_SAME, "同": REL_SAME, "一样": REL_SAME,
    "相同": REL_SAME, "同一个": REL_SAME, "同一实体": REL_SAME,
    "variant": REL_VARIANT, "变体": REL_VARIANT, "同一变体": REL_VARIANT,
    "distinct": REL_DISTINCT, "不同": REL_DISTINCT, "不同实体": REL_DISTINCT,
    "unknown": REL_UNKNOWN, "未知": REL_UNKNOWN, "不确定": REL_UNKNOWN,
    "看不清": REL_UNKNOWN, "无法判断": REL_UNKNOWN,
}

_TYPE_CN = {"npc": "人物", "place": "地点", "item": "物件", "unknown": "说不清"}

_LLM = None


def _text(value, limit: int = MAX_NAME_CHARS) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _clamp_confidence(value) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if num < 0.0:
        return 0.0
    if num > 1.0:
        return 1.0
    return round(num, 4)


def _norm_relation(value) -> str:
    """AI 的 relation → 四值之一；认不出的按 unknown（不猜合并）。"""
    s = _text(value, 20).lower()
    if s in RELATIONS:
        return s
    return RELATION_ALIASES.get(s, REL_UNKNOWN)


def _int_or(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ============================================================
# 开关 / 配置
# ============================================================
def enabled() -> bool:
    """开关：ENTITY_INTAKE_PENDING_VARIANT_ENABLED 缺省 0（运行时读）。"""
    return bool(getattr(config, "ENTITY_INTAKE_PENDING_VARIANT_ENABLED", False))


def recent_rounds() -> int:
    """候选对的「最近 N 轮」；非法值回退 10（不制造新故障）。"""
    raw = getattr(config, "ENTITY_INTAKE_PENDING_VARIANT_RECENT_ROUNDS",
                  DEFAULT_RECENT_ROUNDS)
    n = _int_or(raw, DEFAULT_RECENT_ROUNDS)
    return n if n >= 1 else DEFAULT_RECENT_ROUNDS


def max_pairs() -> int:
    """每轮最多送判的候选对数；非法值回退 10。"""
    raw = getattr(config, "ENTITY_INTAKE_PENDING_VARIANT_MAX_PAIRS",
                  DEFAULT_MAX_PAIRS)
    n = _int_or(raw, DEFAULT_MAX_PAIRS)
    return n if n >= 1 else DEFAULT_MAX_PAIRS


# ============================================================
# LLM 句柄（与 entity_intake / reference_resolver 同款）
# ============================================================
def _llm_now():
    _scoped = _llm_scope.get_current()
    return _scoped if _scoped is not None else _LLM


def bind_llm(llm) -> None:
    """装配时绑定主 llm 实例（测试可直传）。"""
    global _LLM
    _LLM = llm


def _llm_handle(llm):
    return llm if llm is not None else _llm_now()


# ============================================================
# 候选对（纯函数；只读 rows，不读 state、不调 LLM）
# ============================================================
def _row_view(row: dict) -> dict:
    refs = [r for r in (row.get("refs") or []) if isinstance(r, dict)]
    rounds = sorted({_int_or(r.get("round")) for r in refs})
    return {
        "pending_id": str(row.get("pending_id") or ""),
        "name": _text(row.get("name")),
        "canonical_key": str(row.get("canonical_key") or ""),
        "type": str(row.get("type") or "unknown"),
        "variants": [_text(v) for v in (row.get("variants") or [])][
            :MAX_VARIANTS_IN_VIEW],
        "rounds": rounds[-MAX_ROUNDS_IN_VIEW:],
        "refs_n": len(refs),
        "created_round": _int_or(row.get("created_round")),
        "last_seen_round": _int_or(row.get("last_seen_round")),
    }


def _basis(key_a: str, key_b: str) -> tuple[str, int, int]:
    """字面重叠判定 → (basis, score, overlap)。同 type 由调用方保证。

    子串（短键 ≥2 字）与最长公共子串 ≥2 字都算字面重叠；同前缀/同后缀
    必然产生 ≥2 字公共子串，故一并覆盖。只有 1 字重叠不算。
    """
    if not key_a or not key_b or key_a == key_b:
        return "", 0, 0
    short, long = ((key_a, key_b) if len(key_a) <= len(key_b)
                   else (key_b, key_a))
    if len(short) >= 2 and short in long:
        return "literal", 1000 + len(short), len(short)
    lcs = _pe._longest_common_substring_len(key_a, key_b)
    if lcs >= 2:
        return "literal", 100 + lcs, lcs
    return "", 0, 0


def _share_round(view_a: dict, view_b: dict) -> bool:
    """同场景的近似：两条 pending 在同一轮出现过（refs.round 有交集）。

    pending 行没有场景字段，「或同场景」只能按出现轮次近似；
    这只影响「送不送去判」，不影响「并/不并」（并仍由 AI 判）。
    """
    return bool(set(view_a.get("rounds") or []) & set(view_b.get("rounds") or []))


def build_pairs(rows, round_no: int, *,
                recent: int | None = None,
                limit: int | None = None) -> list[dict]:
    """从 pending rows 取候选对（纯函数，测试直调）。

    过滤：`status == pending`、同 type、canonical_key 不同、最近 N 轮内动过；
    入选：字面重叠或同场景。排序：字面优先级 + 重叠长度 + 最近轮次（确定性）；
    截断到每轮上限。返回 pair dict（index 从 1 起），不改任何入参。
    """
    n = recent_rounds() if recent is None else max(1, int(recent))
    cap = max_pairs() if limit is None else max(1, int(limit))
    anchor = int(round_no or 0)
    if anchor <= 0:
        anchor = max([_int_or((r or {}).get("last_seen_round"))
                      for r in (rows or []) if isinstance(r, dict)] or [0])
    views = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "") != _pe.STATUS_PENDING:
            continue
        view = _row_view(row)
        if not view["pending_id"] or not view["canonical_key"]:
            continue
        if anchor - view["last_seen_round"] > n:
            continue
        views.append(view)
    views.sort(key=lambda v: (v["type"], v["created_round"], v["pending_id"]))

    cands: list[dict] = []
    total = len(views)
    for i in range(total):
        a = views[i]
        for j in range(i + 1, total):
            b = views[j]
            if a["type"] != b["type"]:
                continue
            if a["canonical_key"] == b["canonical_key"]:
                continue
            basis, score, overlap = _basis(a["canonical_key"],
                                           b["canonical_key"])
            if not basis and _share_round(a, b):
                basis, score, overlap = "scene", 0, 0
            if not basis:
                continue
            cands.append({
                "a": a, "b": b, "basis": basis,
                "_score": score, "overlap": overlap,
                "_last": max(a["last_seen_round"], b["last_seen_round"]),
            })
    cands.sort(key=lambda c: (-c["_score"], -c["_last"],
                              c["a"]["pending_id"], c["b"]["pending_id"]))
    truncated = len(cands) > cap
    out = []
    for idx, cand in enumerate(cands[:cap], start=1):
        out.append({
            "index": idx,
            "a": cand["a"],
            "b": cand["b"],
            "basis": cand["basis"],
            "overlap": cand["overlap"],
        })
    return out


# ============================================================
# AI 判定（提示词 / 解析 / 单对判决）
# ============================================================
AI_SYSTEM = (
    "你是这个跑团故事里的称呼核对员。你不写故事，只判断称呼。\n"
    "下面每一条，是故事里同一类东西的两个称呼。逐条判断：这两个称呼说的是"
    "不是同一个东西。\n"
    "\n"
    "规则：\n"
    "- 只看给出的两个称呼、它们出现过的写法和轮次，用故事里的常识判断；"
    "不要引入没给出的世界知识。\n"
    "- relation 四选一：\n"
    "  same=同一个东西的不同叫法；\n"
    "  variant=同一个东西的变体或同一物的不同说法（可以并成一条）；\n"
    "  distinct=不同的东西；\n"
    "  unknown=看不出来、不敢判。\n"
    "- 只有称呼本身就能说明是同一个东西时才判 same/variant：字面包含"
    "（如「掌柜」与「茶馆掌柜」）、简称/全称、同一处的不同说法。只是同一段里"
    "一起出现、或只能靠上下文猜的，不能当依据——判 unknown。\n"
    "- 依据越弱 confidence 越低：只能靠上下文推的，不要给到 0.8 及以上。\n"
    "- confidence 是 0 到 1 的小数；拿不准就写低。\n"
    "- evidence 用一句话点出你根据什么判断；不要用「系统」「程序」「数据库」"
    "「名单」这类词。\n"
    "- canonical 写这两个称呼里你认定作为统称的那一个，必须原样抄其中一个；"
    "判 distinct 或 unknown 时写空字符串。\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"pairs":[{"index":1,"relation":"variant","confidence":0.86,'
    '"evidence":"后一个是在前一个前面加了限定，说的是同一个人",'
    '"canonical":"账房先生"}]}'
)


def _render_pair(pair: dict) -> str:
    a, b = pair.get("a") or {}, pair.get("b") or {}
    kind = _TYPE_CN.get(str(a.get("type") or ""), "说不清")
    a_rounds = "/".join(str(x) for x in (a.get("rounds") or [])) or "—"
    b_rounds = "/".join(str(x) for x in (b.get("rounds") or [])) or "—"
    a_variants = "、".join(a.get("variants") or []) or _text(a.get("name"))
    b_variants = "、".join(b.get("variants") or []) or _text(b.get("name"))
    return "\n".join([
        f"{int(pair.get('index') or 0)}. {kind}："
        f"「{_text(a.get('name'))}」与「{_text(b.get('name'))}」",
        f"   {_text(a.get('name'))}：写法 {a_variants}；出现轮次 {a_rounds}",
        f"   {_text(b.get('name'))}：写法 {b_variants}；出现轮次 {b_rounds}",
    ])


def build_ai_messages(pairs) -> list[dict]:
    """候选对 → 判定 messages（纯函数，测试直调）。"""
    lines = ["【称呼对】"]
    for pair in pairs or []:
        lines.append(_render_pair(pair))
    lines.append("")
    lines.append("请逐条按协议只输出 JSON。")
    return [{"role": "system", "content": AI_SYSTEM},
            {"role": "user", "content": "\n".join(lines)}]


def parse_results(raw, pairs) -> tuple[dict, str]:
    """AI 自由文本 → ({index: {relation,confidence,evidence,canonical}}, error)。

    · 用 `engine.json_extract.extract_json_object` 抠第一个平衡 JSON；
    · 按 index 对齐（1-based）；缺 index / 越界只丢该条，不影响其它条；
    · 永远不抛出。
    """
    obj = _extract_json(str(raw or ""))
    if not obj:
        return {}, "no_json"
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return {}, f"json_decode:{type(e).__name__}"
    if not isinstance(data, dict):
        return {}, "not_object"
    items = data.get("pairs")
    if not isinstance(items, (list, tuple)):
        return {}, "pairs_not_list"
    total = len(pairs or [])
    out: dict[int, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        if not (1 <= idx <= total) or idx in out:
            continue
        out[idx] = {
            "relation": _norm_relation(item.get("relation")),
            "confidence": _clamp_confidence(item.get("confidence")),
            "evidence": _text(item.get("evidence"), MAX_EVIDENCE_CHARS),
            "canonical": _text(item.get("canonical"), MAX_CANONICAL_CHARS),
        }
    return out, ""


def _canonical_target(pair: dict, canonical: str) -> tuple[dict | None, dict | None]:
    """canonical 文本 → (target, source)；对不上这对里的任何一条 → (None,None)。

    AI 可以写原称呼，也可以写归一后的叫法；只与这对里的两条比，不引入第三条
    （程序不替 AI 另指一个统称）。
    """
    key = _pe.canonical_key(canonical)
    if not key:
        return None, None
    a, b = pair.get("a") or {}, pair.get("b") or {}
    if key == str(a.get("canonical_key") or ""):
        return a, b
    if key == str(b.get("canonical_key") or ""):
        return b, a
    return None, None


def judge_pair(pair: dict, item: dict | None, error: str = "") -> dict:
    """单对候选 + AI 结果 → 判决行（merge 只表示「够条件并」，不落库）。"""
    a, b = pair.get("a") or {}, pair.get("b") or {}
    row = {
        "index": int(pair.get("index") or 0),
        "a_pending_id": str(a.get("pending_id") or ""),
        "a_name": _text(a.get("name")),
        "b_pending_id": str(b.get("pending_id") or ""),
        "b_name": _text(b.get("name")),
        "type": str(a.get("type") or ""),
        "basis": str(pair.get("basis") or ""),
        "relation": REL_UNKNOWN,
        "confidence": 0.0,
        "evidence": "",
        "canonical": "",
        "merge": False,
        "target_pending_id": "",
        "source_pending_id": "",
        "reason": "",
    }
    if not item:
        row["reason"] = f"no_judgement:{error}" if error else "no_judgement"
        return row
    row["relation"] = _norm_relation(item.get("relation"))
    row["confidence"] = _clamp_confidence(item.get("confidence"))
    row["evidence"] = _text(item.get("evidence"), MAX_EVIDENCE_CHARS)
    row["canonical"] = _text(item.get("canonical"), MAX_CANONICAL_CHARS)
    if row["relation"] not in MERGE_RELATIONS:
        row["reason"] = f"relation_{row['relation']}"
        return row
    if row["confidence"] < CONFIDENCE_MERGE:
        row["reason"] = "low_confidence"
        return row
    target, source = _canonical_target(pair, row["canonical"])
    if target is None or source is None:
        row["reason"] = "canonical_unresolved"
        return row
    row["merge"] = True
    row["target_pending_id"] = str(target.get("pending_id") or "")
    row["source_pending_id"] = str(source.get("pending_id") or "")
    row["reason"] = "merge"
    return row


# ============================================================
# 合并（只动 pending store 的 rows）
# ============================================================
def _ref_key(ref: dict) -> tuple:
    span = ref.get("span")
    return (_int_or(ref.get("round")), str(ref.get("source") or ""),
            str(ref.get("name") or ""),
            tuple(span) if isinstance(span, (list, tuple)) else None)


def _merge_into(target: dict, source: dict, decision: dict,
                round_no: int) -> None:
    """把 source 并进 target：variants/refs/轮次/type_hints/歧义链 + merged_from。"""
    variants = list(target.get("variants") or [])
    for v in source.get("variants") or []:
        if v and v not in variants:
            variants.append(v)
    target["variants"] = variants

    refs = list(target.get("refs") or [])
    seen = {_ref_key(r) for r in refs if isinstance(r, dict)}
    for ref in source.get("refs") or []:
        if not isinstance(ref, dict):
            continue
        key = _ref_key(ref)
        if key in seen:
            continue
        seen.add(key)
        refs.append(ref)
    if len(refs) > _pe.MAX_REFS:
        refs = refs[len(refs) - _pe.MAX_REFS:]
    target["refs"] = refs

    target["created_round"] = min(_int_or(target.get("created_round")),
                                  _int_or(source.get("created_round")))
    target["last_seen_round"] = max(_int_or(target.get("last_seen_round")),
                                    _int_or(source.get("last_seen_round")))

    hints = list(target.get("type_hints") or [])
    for hint in source.get("type_hints") or []:
        if hint and hint not in hints:
            hints.append(hint)
    target["type_hints"] = hints

    if source.get("ambiguous_type"):
        target["ambiguous_type"] = True
    with_ids = list(target.get("ambiguous_with") or [])
    for oid in source.get("ambiguous_with") or []:
        if oid and oid not in with_ids:
            with_ids.append(oid)
    target["ambiguous_with"] = with_ids

    merged_from = list(target.get("merged_from") or [])
    for old in source.get("merged_from") or []:
        if isinstance(old, dict):
            merged_from.append(dict(old))
    merged_from.append({
        "pending_id": str(source.get("pending_id") or ""),
        "canonical_key": str(source.get("canonical_key") or ""),
        "name": _text(source.get("name")),
        "variants": list(source.get("variants") or [])[:MAX_VARIANTS_IN_VIEW],
        "refs_n": len(source.get("refs") or []),
        "relation": str(decision.get("relation") or ""),
        "confidence": _clamp_confidence(decision.get("confidence")),
        "evidence": _text(decision.get("evidence"), MAX_EVIDENCE_CHARS),
        "round": int(round_no or 0),
    })
    if len(merged_from) > MAX_MERGED_FROM:
        merged_from = merged_from[len(merged_from) - MAX_MERGED_FROM:]
    target["merged_from"] = merged_from


def _relink(rows: list[dict], source_id: str, target_id: str) -> None:
    """被并行移除后，把指向它的 variant_of / ambiguous_with 改指 canonical。"""
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("variant_of") or "") == source_id:
            row["variant_of"] = ("" if str(row.get("pending_id") or "")
                                 == target_id else target_id)
        with_ids = row.get("ambiguous_with")
        if isinstance(with_ids, list) and source_id in with_ids:
            new_ids: list[str] = []
            for oid in with_ids:
                mapped = target_id if oid == source_id else oid
                if mapped and mapped not in new_ids:
                    new_ids.append(mapped)
            row["ambiguous_with"] = new_ids


def apply_merges(store: dict, decisions, round_no: int) -> dict:
    """按判决行把 source 并进 target；返回 {merged: [...], skipped: [...]}。

    逐条执行：某条失败（行已被并走 / 非 pending / 类型不符）只跳过该条，
    不整批回滚（有序度：一条坏不阻断其余）。
    """
    rows = [r for r in (store.get("rows") or []) if isinstance(r, dict)]
    by_id = {str(r.get("pending_id") or ""): r for r in rows}
    merged: list[dict] = []
    skipped: list[dict] = []
    for decision in decisions or []:
        if not decision.get("merge"):
            continue
        tid = str(decision.get("target_pending_id") or "")
        sid = str(decision.get("source_pending_id") or "")
        target, source = by_id.get(tid), by_id.get(sid)
        reason = ""
        if target is None or source is None or target is source:
            reason = "row_gone"
        elif str(target.get("status") or "") != _pe.STATUS_PENDING \
                or str(source.get("status") or "") != _pe.STATUS_PENDING:
            reason = "not_pending"
        elif str(target.get("type") or "") != str(source.get("type") or ""):
            reason = "type_mismatch"
        if reason:
            skipped.append({
                "index": decision.get("index"),
                "target_pending_id": tid,
                "source_pending_id": sid,
                "reason": reason,
            })
            continue
        _merge_into(target, source, decision, round_no)
        rows = [r for r in rows if r is not source]
        by_id.pop(sid, None)
        _relink(rows, sid, tid)
        merged.append({
            "target_pending_id": tid,
            "target_name": _text(target.get("name")),
            "source_pending_id": sid,
            "source_name": _text(source.get("name")),
            "type": str(target.get("type") or ""),
            "relation": str(decision.get("relation") or ""),
            "confidence": _clamp_confidence(decision.get("confidence")),
            "evidence": _text(decision.get("evidence"), MAX_EVIDENCE_CHARS),
            "round": int(round_no or 0),
        })
    store["rows"] = rows
    return {"merged": merged, "skipped": skipped}


# ============================================================
# LLM 调用（一次非流式消费；失败不抛）
# ============================================================
async def _stream_text(llm, messages, *, temperature, max_tokens,
                       timeout) -> tuple[str, str]:
    """聚合一次非流式消费的 LLM 文本 → ``(raw, err)``；异常/超时不抛。

    故障返回 ``llm_failure:<类型>``，与「空响应/JSON 不合规」分开
    （报告 parse_error 可归因）。
    """
    raw = ""

    async def _run():
        nonlocal raw
        async for ev in llm.stream_chat(
                messages, None, temperature=temperature,
                max_tokens=max_tokens, allow_empty=True):
            if ev.get("type") == "delta":
                raw += str(ev.get("text") or "")
            elif ev.get("type") == "stream_reset":
                raw = ""

    try:
        await asyncio.wait_for(_run(), timeout=timeout)
    except asyncio.TimeoutError:
        return "", "llm_failure:TimeoutError"
    except Exception as e:      # noqa: BLE001 - 判读失败按「本轮不并」处理
        return "", f"llm_failure:{type(e).__name__}"
    return raw, ""


async def _ai_results(llm, messages) -> tuple[dict, str, int]:
    """调一次判定（JSON 坏最多重发 1 次）→ (pack, error, calls)。永不抛。"""
    err = "no_attempt"
    calls = 0
    msgs = messages
    for attempt in range(AI_ATTEMPTS):
        calls += 1
        raw, lerr = await _stream_text(llm, msgs, temperature=AI_TEMPERATURE,
                                       max_tokens=AI_MAX_TOKENS,
                                       timeout=AI_TIMEOUT)
        if lerr:
            err = lerr                 # 故障 ≠ 不合规
            break
        if not raw.strip():
            err = "empty_response"
            break
        obj = _extract_json(str(raw or ""))
        if obj:
            try:
                data = json.loads(obj)
            except (json.JSONDecodeError, TypeError):
                data = None
            if isinstance(data, dict) and isinstance(
                    data.get("pairs"), (list, tuple)):
                return {"raw": raw}, "", calls
            err = "pairs_not_list"
        else:
            err = "no_json"
        if attempt + 1 < AI_ATTEMPTS:
            msgs = [dict(m) for m in msgs]
            msgs[-1]["content"] = str(msgs[-1]["content"]) + RETRY_NUDGE
    return {}, err, calls


# ============================================================
# 一轮完整流程（取候选对 → AI 判 → 阈值 → 合并 + 留痕）
# ============================================================
async def merge_variants(state, round_no: int = 0, *, llm=None,
                         save: bool = True) -> dict:
    """跑一轮 pending 语义变体合并；返回报告 dict，永不抛异常。

    报告结构::

        {round, enabled, rows_before, rows_after, candidate_total, pairs[],
         truncated, decisions[], merges[], skipped[], llm_calls, parse_error,
         counts{pairs,same,variant,distinct,unknown,merged,skipped}, saved}

    只改 `entity_intake_pending` 的 rows（variants/refs/merged_from 等）；
    不写实体表、不建实体、不注册。关态/无候选/无 llm 都返回空动作报告。
    """
    r = int(round_no or 0)
    report: dict = {
        "round": r,
        "enabled": enabled(),
        "rows_before": 0,
        "rows_after": 0,
        "candidate_total": 0,
        "pairs": [],
        "truncated": False,
        "decisions": [],
        "merges": [],
        "skipped": [],
        "llm_calls": 0,
        "parse_error": "",
        "counts": dict({rel: 0 for rel in RELATIONS},
                       merged=0, skipped=0),
        "saved": False,
    }
    if not report["enabled"]:
        return report
    try:
        store = _pe.read_store(state)
    except Exception as e:      # noqa: BLE001 - 读失败按「本轮不并」处理
        report["parse_error"] = f"read_store:{type(e).__name__}: {e}"
        return report
    rows = [row for row in (store.get("rows") or []) if isinstance(row, dict)]
    report["rows_before"] = len(rows)
    report["rows_after"] = len(rows)
    if len(rows) < 2:
        return report

    # ① 程序取候选对（同类型 / 近 N 轮 / 字面重叠或同场景 / 每轮上限）
    try:
        cap = max_pairs()
        all_pairs = build_pairs(rows, r, limit=1000000)
    except Exception as e:      # noqa: BLE001 - 候选失败不阻断本轮
        report["parse_error"] = f"build_pairs:{type(e).__name__}: {e}"
        return report
    report["candidate_total"] = len(all_pairs)
    report["truncated"] = len(all_pairs) > cap
    pairs = all_pairs[:cap]
    report["pairs"] = pairs
    if not pairs:
        return report

    # ② AI 判定（一批一次；失败/缺项只降级为不并）
    call_llm = _llm_handle(llm)
    if call_llm is None:
        report["parse_error"] = "no_llm"
        report["decisions"] = [judge_pair(p, None, "no_llm") for p in pairs]
        for row in report["decisions"]:
            report["counts"][REL_UNKNOWN] += 1
        return report
    parsed: dict = {}
    try:
        if hasattr(call_llm, "fork"):
            call_llm = call_llm.fork()
        pack, err, calls = await _ai_results(
            call_llm, build_ai_messages(pairs))
        report["llm_calls"] = int(calls)
        report["parse_error"] = err
        if pack.get("raw"):
            parsed, perr = parse_results(pack["raw"], pairs)
            if perr:
                report["parse_error"] = perr
    except Exception as e:      # noqa: BLE001 - 旁路绝不抛
        report["parse_error"] = f"{type(e).__name__}: {e}"
        parsed = {}
    decisions = [judge_pair(pair, parsed.get(pair["index"]),
                            report["parse_error"])
                 for pair in pairs]
    report["decisions"] = decisions
    for row in decisions:
        report["counts"][row["relation"]] = \
            report["counts"].get(row["relation"], 0) + 1

    # ③ 程序执行合并（只改 pending store；保留 merged_from）
    try:
        applied = apply_merges(store, decisions, r)
    except Exception as e:      # noqa: BLE001 - 合并失败按「本轮不并」处理
        report["parse_error"] = f"apply_merges:{type(e).__name__}: {e}"
        return report
    report["merges"] = applied["merged"]
    report["skipped"] = applied["skipped"]
    report["counts"]["merged"] = len(applied["merged"])
    report["counts"]["skipped"] = len(applied["skipped"])
    report["rows_after"] = len(store.get("rows") or [])
    if save and applied["merged"]:
        try:
            _pe.save_store(state, store)
            report["saved"] = True
        except Exception as e:      # noqa: BLE001 - 落盘失败不影响本轮
            report["parse_error"] = f"save:{type(e).__name__}: {e}"
    return report
