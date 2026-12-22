# -*- coding: utf-8 -*-
"""事实关系判定
====================================================

定位
----
事实写回（`coc/fact_writeback.py`）只做「抽取 → 客观校验 → 追加条目」，它判
不了「这条新事实跟既有事实是什么关系」——同实体同 kind 已有不同内容时它一律记
`candidate_conflict`（字面候选，宁多不漏）。本模块是**写回之后的第二道**：

  程序粗筛候选对（同实体 / 同为属性类 kind / 旧条目 active / 时间窗口重叠）
  → 回检 AI 判 same|update|conflict|unrelated（+ predicate / evidence / confidence）
  → **只产 relation 提案**（`ctx.relation_proposals`），**不写条目**。

**语义同义并入单写入口**：本模块
只判/只产提案，不保留内部写路径；same/update 的折进、
conflict 的候选记录、unrelated 的不动，全部由 `coc/fact_commit.py` 的
`apply_relations()` 在 pre_persist 2.35 同轮执行（唯一执行面）。这样
`fact_compare` 不成为第二个写者，`FACT_COMMIT_ENABLED=1` 仍是「事实表唯一写入口」。

提案字段：`{relation, entity_id, old_entry_id, new_entry_id,
evidence, confidence}`。置信度低于阈值 → `ambiguous`，**不产提案**（程序不自动改，
）；JSON 坏 / 枚举外 / 缺 confidence → `error`，同样不产提案。

输入 / 输出
------------------------
输入：`{context, old:{fact_id,subject,predicate,value,time}, new:{...}}`
（`context` = 本轮叙事定稿；`subject` = 实体名；`predicate` = 条目 kind；`value`
= 条目 content；`time` = `{round, story_time}`——都是条目里既有的客观字段）
输出：`{"relation": "same|update|conflict|unrelated", "predicate": "...",
"evidence": "...", "confidence": 0.0-1.0}`

宪法依据
--------------------------------------------------
· 分工原则：**程序管客观是否，AI 管内容判断**。候选对由程序按客观字段筛（实体
  id / kind / active / 时间窗口），「两条说的是不是同一件事 / 是更新还是相抵 /
  是不是真矛盾」是语义判断，交 AI；程序只把 AI 的判定翻译成固定提案，不改写
  内容、不判真假、不替 AI 选值。
· AI 判断权保留：AI 判 `unrelated`/`same`/`update`/`conflict` 都只被**照录成
  提案**；判不了（JSON 坏 / 枚举外 / 缺 confidence）→ 零提案 + 记 error，不猜、
  不兜底；置信不足 → `ambiguous`（不产提案、不自动改）。
· 盲 AI 原则：判定调用是内部判官；提示词只讲职责（记录核对员）/ 判定口径 /
  输出规范，不讲系统内部（不提「提案会被谁应用/下一轮会读」），也不向 KP 注入
  「有人在比对你说过的话」。
· 有序度：LLM 超时 / JSON 坏 / 单对判定失败 → 只影响该对，不阻断本轮（最多重发
  1 次）；本轮写回报告缺失/坏档 → 该分支空过，不抛异常。
· 剃刀原理：只建「筛候选 → 判一对 → 产一条提案 → 记报告」一条链；不新增状态
  类型、不改 KP 提示、不改事件链/槽位/实体卡/工具面、不做谓词键、不做跨轮重算。
· 开关法：`config.FACT_COMPARE_ENABLED` 缺省 0，且前置 `FACT_COMMIT_ENABLED=1`
  （提案必须由单写入口执行，没有 commit 就没有执行面）+ 前置
  `FACT_WRITEBACK_ENABLED=1`（没有写回就没有「本轮新条目」）。关态 = 钩子一次
  判断直接返回：零 LLM 调用、零状态写入、零 trace，与不启用本钩子时逐项相同。

接缝（engine/ 零 coc import）
--------------------------------
本模块是 COC 侧实现，经 `coc/default_services.build_stage_hooks()` 注册为
`pre_persist` 相位的阶段钩子（order=2.3），紧接事实写回 2.2 之后：

    …round_guards → on_round_end → pre_persist:
    敏感词 1.0 → 实体扫描 2.0 → 事实写回 2.2 → **事实关系判定 2.3·本模块（只判）**
    → **relation 应用 2.35·fact_commit（唯一写）** → 事件链 2.5 → 落档 → strict commit

相位位置（接在事实写回之后、commit 之前）：只处理**本轮**事实写回报告里
`writes[]` 列出的新条目（`round` 必须等于本轮，否则不判——不重算历史轮）。钩子
异常由 `Engine._run_stage_hooks` 统一 trace 后跳过（与实体扫描/写回同款降级）。

数据落点
--------
`state.typed_data.fact_compare`（扩展类型，本模块首次写入时 register_type）：

    {"last":   {round, text_len, writes_n, pairs_n, proposals[], judgments[],
                conflicts[], errors[], counts{}, llm_calls, error},
     "rounds": [近 KEEP_ROUNDS 轮同形报告，追加序]}

`proposals[]` 行 = 交给 fact_commit 的提案（六字段）；`judgments[]` 行：
`{entity_id, entry_kind, old_entry_id, old_content, new_entry_id, new_content,
relation, predicate, evidence, confidence, threshold, proposed, reason,
attempts}`（**每一对**都留痕，含不产提案的）；`conflicts[]` 行即判出的
candidate_conflict 候选：`{kind:"candidate_conflict", entity_id, entry_kind,
old_entry_id, old_content, new_entry_id, new_content, predicate, evidence,
confidence, round}`（**记录面**；实际应用与候选落点是 fact_commit 的报告）。
公开只读面：`last_report(state)` / `list_conflicts(state)`。

带闸动作
--------------------
| relation | 本模块 | fact_commit 2.35 执行后 |
|---|---|---|
| same | 产提案 | 新条目折进旧条目（旧仍 active、新失效） |
| update | 产提案 | 旧条目折进新条目（旧失效保留、新 active） |
| conflict | 产提案 + 候选行 | 记 candidate_conflict finding，不折叠 |
| unrelated | 产提案 | 不动（两条都 active） |
| （置信 < 阈值）| 不产提案，记 ambiguous | 无动作 |
| JSON 坏/枚举外/缺 confidence | 不产提案，记 error | 无动作 |
"""
from __future__ import annotations

import asyncio
import json

import config  # noqa: E402  （开关 FACT_COMPARE_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （条目只读面）
from coc import fact_writeback as _writeback  # noqa: E402  （本轮新条目来源 + 名称条目同一判据）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "fact_compare"
STATE_TYPE = "fact_compare"            # 报告落点（扩展类型，register_type 幂等）
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
KEEP_ROUNDS = 20                       # 报告保留轮数（够回看 + 防无限膨胀）
PROPOSALS_ATTR = "relation_proposals"  # ctx 提案槽（fact_commit 2.35 读）
REPORT_ATTR = "fact_compare_report"    # ctx 报告槽（只观测，核心不解释）

# ---- 候选口径 ----
# 属性类 kind（identity/relation/possession/location）。与事实写回的
# 冲突比较面同源：两边一旦分叉，会出现「写回报了候选、关系判定却不看」的空洞。
ATTRIBUTE_KINDS = ("identity", "relation", "possession", "location")
ADJACENT_ROUNDS = 1                    # 无故事时间时的轮次窗口：同轮/邻轮
MAX_PAIRS_PER_NEW = 2                  # 一条新条目最多比较 2 条旧条目（近的优先）
MAX_PAIRS_PER_ROUND = 6                # 每轮最多判 6 对（写回每轮 ≤3 条 → 实际更少）

# ---- 关系枚举与阈值 ----
RELATIONS = ("same", "update", "conflict", "unrelated")
CONFIDENCE_THRESHOLD = 0.6             # confidence < 本值 → ambiguous（不自动改）
CONFLICT_KIND = "candidate_conflict"   # 与事实写回同标签（同一种 finding）

# ---- 调用参数（只判一份，重试仅限 JSON 坏）----
CHECK_TEMPERATURE = 0.0
CHECK_MAX_TOKENS = 400
CHECK_ATTEMPTS = 2                     # JSON 不通过重发 1 次；拿到合法判定即停
CHECK_TIMEOUT = 20.0                   # 单次判定超时（秒）——超时按「判不了」不动作
MAX_CONTEXT_CHARS = 4000               # 送判上下文上限（只截断，不改写）
MAX_FIELD_CHARS = 200
MAX_EVIDENCE_CHARS = 300
CHECK_RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"

# 判定提示词（内部判官：只判关系，不写叙事；只讲职责/口径/输出规范）
CHECK_SYSTEM = (
    "你是这个跑团故事的记录核对员。你不写故事，只判断两条记录之间的关系。\n"
    "给你的两条记录来自同一个对象、同一类属性（predicate 是属性类别）。\n"
    "\n"
    "先问一句：**新的这条会不会让旧的那条不再成立？**\n"
    "- 不会（两条可以各自成立）→ 它们是不同的事，选 unrelated；即使一前一后发生，"
    "也只是各发生了一次，不算同一属性被改写（例：「在倒茶」/「在擦桌子」；"
    "「腰上挂钥匙」/「桌角放油灯」）。\n"
    "- 会（旧说法被新说法取代）→ 同一属性被改写，再看时间：\n"
    "  · 有先后 → update（例：「跛脚」/「腿好了」；「在码头」/「在船上」）；\n"
    "  · 同一时间、不能同时成立 → conflict（例：同一块表「是掌柜的」/「是艾琳的」）。\n"
    "- 两条是同一件事的两种说法、意思等价、可以合成一条 → same"
    "（例：「跛脚」/「腿有点瘸」）。\n"
    "\n"
    "补充口径：\n"
    "- 只是同一类别下的两件不同的事（同一类属性、不同的具体内容）→ unrelated，"
    "不要因为「类别相同」就判 update/conflict。\n"
    "- 拿不准、信息不足、上下文看不清 → 按最保守的判断，并把 confidence 给低"
    "（低于 0.6 会被当成拿不准）。\n"
    "- evidence 引用两条记录里的原话各一小段。\n"
    "- predicate 用一两个词概括这两条讲的属性（不要求与输入完全一致）。\n"
    "\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"relation":"same|update|conflict|unrelated","predicate":"...",'
    '"evidence":"...","confidence":0.0}'
)


# ============================================================
# 小工具
# ============================================================
def _text(value, limit: int = MAX_FIELD_CHARS) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def enabled() -> bool:
    """开关：FACT_COMPARE_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "FACT_COMPARE_ENABLED", False))


def _entry_is_active(row) -> bool:
    """条目是否仍然有效（只读判定，与 entity_model 同口径：valid_to<=0 且未被取代）。"""
    row = _as_dict(row)
    if _text(row.get("superseded_by")):
        return False
    try:
        return int(row.get("valid_to") or 0) <= 0
    except (TypeError, ValueError):
        return True                    # 坏档容错：认不出失效轮次 → 按有效（旧档同义）


def _get_entry(state, entity_id, entry_id) -> dict:
    """按 (entity_id, entry_id) 读一条条目副本；不存在/坏档 → {}（不抛）。"""
    try:
        rows = _entity_model.list_entries(state, str(entity_id or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    want = _text(entry_id, 80)
    for row in rows:
        if _text(_as_dict(row).get("entry_id"), 80) == want:
            return dict(row)
    return {}


def _entity_name(state, entity_id) -> str:
    """读实体登记名（core.name）；不存在/坏档 → ""（不抛）。"""
    try:
        ent = _as_dict(state.get_entity(str(entity_id or "")))
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    return _text(_as_dict(_as_dict(ent.get("data")).get("core")).get("name"), 80)


# ============================================================
# 类型注册 / 报告
# ============================================================
def _ensure_type(state) -> None:
    """注册 fact_compare 报告类型（幂等；不进 CORE_STATE_TYPES 冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="事实关系判定报告：候选对/关系判定/程序执行（key=last|rounds）")


def _save_report(state, report: dict) -> None:
    """落报告：rounds 追加（保留最近 KEEP_ROUNDS 轮）+ last 覆盖。"""
    _ensure_type(state)
    rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    rounds = [r for r in rounds if isinstance(r, dict)]
    rounds.append(report)
    state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                   rounds[-KEEP_ROUNDS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, source=MODULE_NAME)


def last_report(state) -> dict:
    """读最近一轮关系判定报告；无/坏档 → {}（不抛，只读防呆）。"""
    try:
        rep = state.get_data(STATE_TYPE, REPORT_LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return dict(rep) if isinstance(rep, dict) else {}


def list_conflicts(state) -> list[dict]:
    """列出已落库的**全部** candidate_conflict finding（追加序，只读）。

    只读本模块报告 `rounds`（超过 KEEP_ROUNDS 的更早轮自然滚出）；空/坏档 → []。
    **本模块不据此改任何条目**——冲突候选只是可见证据，交回检/审计裁决。
    """
    try:
        rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    for rep in rounds if isinstance(rounds, (list, tuple)) else []:
        for row in _as_dict(rep).get("conflicts") or []:
            if isinstance(row, dict):
                out.append(dict(row))
    return out


# ============================================================
# 候选粗筛（纯函数：只判客观字段，不判内容）
# ============================================================
def is_attribute_kind(kind) -> bool:
    """该 kind 是否参与关系比较（属性类；event/alias 不是属性值）。"""
    return _text(kind, 40) in ATTRIBUTE_KINDS


def time_overlap(old, new, max_round_gap: int = ADJACENT_ROUNDS) -> bool:
    """两条条目的时间窗口是否重叠（程序侧客观判据）。

    · 两侧都记了故事时间（有 day）→ **同一天**才算重叠（slot 不细拆：同一天里的
      先后正是 update 的常见形态；跨天不比较）；
    · 否则（任一侧无故事时间）退回轮次窗口：`|Δround| <= max_round_gap`
      = 「同轮/邻轮」。
    """
    told = _entity_model.normalize_story_time(_as_dict(old).get("story_time"))
    tnew = _entity_model.normalize_story_time(_as_dict(new).get("story_time"))
    day_old, day_new = told.get("day"), tnew.get("day")
    if day_old and day_new:
        try:
            return int(day_old) == int(day_new)
        except (TypeError, ValueError):
            return True
    try:
        gap = abs(int(_as_dict(new).get("round") or 0)
                  - int(_as_dict(old).get("round") or 0))
    except (TypeError, ValueError):
        return True
    return gap <= max(0, int(max_round_gap or 0))


def find_candidates(state, entity_id, new_entry, *,
                    limit: int = MAX_PAIRS_PER_NEW) -> list[dict]:
    """程序粗筛：返回可与**新条目**成对的旧条目列表（近的在前）。

    条件（全是客观字段）：
      · 同 entity_id（条目表天然同实体）；
      · 同为属性类 kind（identity/relation/possession/location，`event` 不比）；
      · 旧条目 active 且追加序在**新条目之前**（只看历史，不看同轮更晚写入的）；
      · 时间窗口重叠（`time_overlap`）；
      · 不是 `entity_scan` 的登记层名称条目（那不是事实值）→ `is_name_record`。
    不判内容真假、不做语义相似度、不调 LLM——粗筛只决定「要不要请 AI 看」。
    """
    eid = _text(entity_id, 80)
    row = _as_dict(new_entry)
    new_id = _text(row.get("entry_id"), 80)
    if not eid or not new_id or not is_attribute_kind(row.get("kind")):
        return []
    try:
        rows = _entity_model.list_entries(state, eid, active_only=True)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    rows = [dict(r) for r in rows if isinstance(r, dict)]
    idx = next((i for i, r in enumerate(rows)
                if _text(r.get("entry_id"), 80) == new_id), None)
    if idx is None:
        return []                      # 新条目已失效/不存在 → 无可比
    kind = _text(row.get("kind"), 40)
    out: list[dict] = []
    for old in reversed(rows[:idx]):   # 追加序在前的历史条目，近的优先
        if _text(old.get("kind"), 40) != kind:
            continue
        if _writeback.is_name_record(old):
            continue
        if not time_overlap(old, row):
            continue
        out.append(old)
        if len(out) >= max(1, int(limit or 1)):
            break
    return out


# ============================================================
# 提示词组装 / 解析（纯函数）
# ============================================================
def fact_view(entity_name, row) -> dict:
    """条目 → 判定输入里的一条事实视图（只用已落库的客观字段）。"""
    row = _as_dict(row)
    return {
        "fact_id": _text(row.get("entry_id"), 80),
        "subject": _text(entity_name, 80),
        "predicate": _text(row.get("kind"), 40),
        "value": _text(row.get("content"), MAX_FIELD_CHARS),
        "time": {"round": int(row.get("round") or 0),
                 "story_time": _entity_model.normalize_story_time(
                     row.get("story_time"))},
    }


def build_payload(context, old_fact, new_fact) -> dict:
    """输入结构：`{context, old:{...}, new:{...}}`（纯函数）。"""
    return {"context": str(context or "")[:MAX_CONTEXT_CHARS],
            "old": dict(old_fact or {}),
            "new": dict(new_fact or {})}


def build_messages(context, old_fact, new_fact) -> list[dict]:
    """判定请求消息（system + user）；纯函数，无副作用。"""
    payload = build_payload(context, old_fact, new_fact)
    user = "\n".join([
        "【上下文】",
        payload["context"] or "（空）",
        "",
        "【旧事实】",
        json.dumps(payload["old"], ensure_ascii=False),
        "",
        "【新事实】",
        json.dumps(payload["new"], ensure_ascii=False),
        "",
        "请按协议只输出 JSON。",
    ])
    return [{"role": "system", "content": CHECK_SYSTEM},
            {"role": "user", "content": user}]


def parse_relation(raw) -> dict:
    """判定原文 → `{relation, predicate, evidence, confidence, valid, parsed, reason, raw}`。

    · 用 `engine.json_extract.extract_json_object` 抠第一个平衡 JSON；
    · relation 归一为小写并限定在 `RELATIONS`（`same|update|conflict|unrelated`）；
    · confidence 必须给且可转 float（钳到 0~1）；缺/坏 → `valid=False`
      （协议不完整不猜——由调用方重发一次或记 error，绝不当作判定执行）；
    · evidence 收字符串或列表（列表以「；」拼），predicate 截断；
    · 永不抛出；`valid=False` 由调用方决定是否重发。
    """
    txt = str(raw or "")
    out = {"relation": "", "predicate": "", "evidence": "", "confidence": 0.0,
           "valid": False, "parsed": False, "reason": "", "raw": txt[:400]}
    obj = _extract_json(txt)
    if not obj:
        out["reason"] = "no_json"
        return out
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        out["parsed"] = True
        out["reason"] = f"json_error:{type(e).__name__}"
        return out
    if not isinstance(data, dict):
        out["parsed"] = True
        out["reason"] = "not_object"
        return out
    out["parsed"] = True
    rel = _text(data.get("relation"), 20).lower()
    if rel not in RELATIONS:
        out["reason"] = "bad_relation"
        return out
    out["relation"] = rel
    out["predicate"] = _text(data.get("predicate"), 40)
    ev = data.get("evidence")
    if isinstance(ev, (list, tuple)):
        ev = "；".join(x for x in (_text(e, 160) for e in ev) if x)
    out["evidence"] = _text(ev, MAX_EVIDENCE_CHARS)
    conf = data.get("confidence")
    try:
        conf_f = float(conf)
    except (TypeError, ValueError):
        out["reason"] = "confidence_missing"
        return out
    if conf_f != conf_f:               # NaN
        out["reason"] = "confidence_missing"
        return out
    out["confidence"] = min(1.0, max(0.0, conf_f))
    out["valid"] = True
    return out


def decide(parsed) -> tuple[str, str]:
    """判定 → (可执行的 relation, 不执行的理由)。

    `relation` 非空 = 程序应照做；空 = 不动作（`low_confidence` → ambiguous；
    其余 → error）。置信低于阈值一律不自动改。
    """
    p = _as_dict(parsed)
    if not p.get("valid"):
        return "", _text(p.get("reason"), 40) or "invalid"
    rel = _text(p.get("relation"), 20)
    if rel not in RELATIONS:
        return "", "bad_relation"
    try:
        conf = float(p.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    if conf < CONFIDENCE_THRESHOLD:
        return "", "low_confidence"
    return rel, ""


# ============================================================
# 判定 → 提案（AI 判、本模块只产提案；折进由 fact_commit 唯一执行）
# ============================================================
# ============================================================
# LLM 判定（独立调用；失败不抛）
# ============================================================
async def _stream_text(llm, messages, *, temperature, max_tokens,
                       timeout) -> tuple[str, str]:
    """聚合一次非流式消费的 LLM 文本 → ``(raw, err)``；异常/超时不抛。

    故障返回 ``llm_failure:<类型>``，与
    「空响应/JSON 不合规」分开（下游 errors[].reason 可归因）。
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
    except Exception as e:      # noqa: BLE001 - 判定失败按「判不了」处理
        return "", f"llm_failure:{type(e).__name__}"
    return raw, ""


async def judge_pair(llm, context, old_fact, new_fact, *, trace=None) -> tuple[dict, int]:
    """判一对 → (parsed, 调用次数)。JSON 坏/协议不全最多重发 1 次；永不抛。"""
    if llm is None:
        return parse_relation(""), 0
    msgs = build_messages(context, old_fact, new_fact)
    calls = 0
    parsed = parse_relation("")
    for attempt in range(CHECK_ATTEMPTS):
        calls += 1
        raw, lerr = await _stream_text(llm, msgs, temperature=CHECK_TEMPERATURE,
                                       max_tokens=CHECK_MAX_TOKENS,
                                       timeout=CHECK_TIMEOUT)
        if lerr:
            parsed = parse_relation("")
            parsed["reason"] = lerr      # 故障 ≠ 不合规（报告 errors 可归因）
            parsed["llm_failure"] = lerr
            if trace is not None:
                trace("llm_failure", f"关系判定 {lerr}")
            break
        parsed = parse_relation(raw)
        if parsed.get("valid"):
            return parsed, calls
        if trace is not None:
            trace("judge_retry",
                  f"判定不可用（{parsed.get('reason') or 'empty'}），"
                  f"attempt={attempt + 1}")
        if attempt + 1 < CHECK_ATTEMPTS:
            msgs = [dict(m) for m in msgs]
            msgs[-1]["content"] = (str(msgs[-1].get("content") or "")
                                   + CHECK_RETRY_NUDGE)
    return parsed, calls


# ============================================================
# 只判：候选对 → 判定 → relation 提案（**不写条目**）
# ============================================================
async def judge_proposals(state, writes, *, round_no, text="", llm=None,
                          trace=None) -> dict:
    """对本轮写回的新条目判候选对，返回关系判定 + **提案**（不写条目）。

    `writes` = 本轮事实写回报告的 `writes[]`（每行 `{entry_id, entity_id, ...}`）。
    本函数只读条目表、只调判官 LLM、只组装提案；**不调用任何写入路径**
    （`add_entry` / `supersede_entry` / `fold_entry_into` / `apply_change` 一律不碰），
    也不写 state（报告由钩子落）。条目的折进由 `coc/fact_commit.py` 的
    `apply_relations()` 在同轮 2.35 执行。

    返回：
      ``{round, text_len, writes_n, pairs_n, llm_calls, proposals[], judgments[],
      conflicts[], errors[], counts{same/update/conflict/unrelated/ambiguous/error},
      error}``
      · `proposals[]` 只含六字段；
      · `judgments[]` 每对留痕（含不产提案的），`proposed` 标记是否成提案；
      · `conflicts[]` 是判出的候选（记录面；实际候选落点在 fact_commit 报告）。
    判官不可用 / 低置信 → 该对不进提案（ambiguous/error），不猜、不兜底。
    """
    r = int(round_no or 0)
    text = str(text or "")
    ws = [w for w in (writes or ())
          if isinstance(w, dict) and _text(w.get("entry_id"), 80)]
    # 本轮新条目 id：候选只取**本轮之前**的历史条目（不拿同轮另一条新条目当
    # 「旧事实」比）——否则同轮两条新条目会互相成链（A 折进旧、B 又折进 A），
    # 2.35 应用时后一条的旧/新已被前一条折掉 → 出现「判了 update 却没折」。
    round_new_ids = {_text(w.get("entry_id"), 80) for w in ws}
    report = {
        "round": r, "text_len": len(text), "writes_n": len(ws),
        "pairs_n": 0, "llm_calls": 0, "proposals": [],
        "judgments": [], "conflicts": [], "errors": [],
        "counts": {"same": 0, "update": 0, "conflict": 0, "unrelated": 0,
                   "ambiguous": 0, "error": 0},
        "error": "",
    }

    def _tr(event, detail=""):
        if trace is not None:
            try:
                trace(event, detail)
            except Exception:      # noqa: BLE001 - trace 面失败不影响判定
                pass

    for w in ws[:MAX_PAIRS_PER_ROUND]:
        if report["pairs_n"] >= MAX_PAIRS_PER_ROUND:
            break
        eid = _text(w.get("entity_id"), 80)
        new_id = _text(w.get("entry_id"), 80)
        if not eid or not new_id:
            continue
        new_row = _get_entry(state, eid, new_id)
        if not new_row or not _entry_is_active(new_row):
            continue               # 条目已被别处改动/失效 → 跳过
        name = _entity_name(state, eid)
        for old_row in find_candidates(state, eid, new_row):
            if report["pairs_n"] >= MAX_PAIRS_PER_ROUND:
                break
            # 只读重读两条条目（判官并行/异常不改变条目；判为 same/update 后
            # 也只是产提案，真正折进在 2.35，故此处条目始终是判定前的状态）
            cur_new = _get_entry(state, eid, new_id)
            old_id = _text(old_row.get("entry_id"), 80)
            if old_id in round_new_ids and old_id != new_id:
                continue           # 同轮另一条新条目不是「旧事实」（防折进链）
            cur_old = _get_entry(state, eid, old_id)
            if not cur_new or not cur_old:
                continue
            if not _entry_is_active(cur_new) or not _entry_is_active(cur_old):
                continue
            if not time_overlap(cur_old, cur_new):
                continue
            old_fact = fact_view(name, cur_old)
            new_fact = fact_view(name, cur_new)
            parsed, n = await judge_pair(llm, text, old_fact, new_fact,
                                         trace=trace)
            report["llm_calls"] += int(n)
            report["pairs_n"] += 1
            rel, why = decide(parsed)
            confidence = float(parsed.get("confidence") or 0.0)
            row = {
                "entity_id": eid,
                "entry_kind": _text(cur_new.get("kind"), 40),
                "old_entry_id": old_id,
                "old_content": _text(cur_old.get("content"), MAX_FIELD_CHARS),
                "new_entry_id": new_id,
                "new_content": _text(cur_new.get("content"), MAX_FIELD_CHARS),
                "relation": _text(parsed.get("relation"), 20),
                "predicate": _text(parsed.get("predicate"), 40),
                "evidence": _text(parsed.get("evidence"), MAX_EVIDENCE_CHARS),
                "confidence": confidence,
                "threshold": CONFIDENCE_THRESHOLD,
                "proposed": bool(rel),
                "reason": why,
                "attempts": int(n),
            }
            report["judgments"].append(row)
            if not rel:
                if why == "low_confidence":
                    report["counts"]["ambiguous"] += 1
                    _tr("ambiguous", f"round={r} {eid} · {row['entry_kind']}："
                                     f"置信 {confidence:.2f} < "
                                     f"{CONFIDENCE_THRESHOLD}，不产提案")
                else:
                    report["counts"]["error"] += 1
                    report["errors"].append({
                        "reason": why, "entity_id": eid,
                        "old_entry_id": old_id, "new_entry_id": new_id})
                    _tr("warn", f"round={r} {eid} 判定不可用（{why}），不产提案")
                continue
            proposal = {
                "relation": rel,
                "entity_id": eid,
                "old_entry_id": old_id,
                "new_entry_id": new_id,
                "evidence": row["evidence"],
                "confidence": confidence,
            }
            report["proposals"].append(proposal)
            report["counts"][rel] += 1
            if rel == "conflict":
                report["conflicts"].append({
                    "kind": CONFLICT_KIND,
                    "entity_id": eid,
                    "entry_kind": row["entry_kind"],
                    "old_entry_id": old_id,
                    "old_content": row["old_content"],
                    "new_entry_id": new_id,
                    "new_content": row["new_content"],
                    "predicate": row["predicate"],
                    "evidence": row["evidence"],
                    "confidence": confidence,
                    "round": r,
                })
            _tr(rel, f"round={r} {eid} · {row['entry_kind']}：proposal "
                     f"（{confidence:.2f}）")
            if rel in ("same", "update"):
                break              # 一条新事实只折一次（折进在 2.35 执行）
    return report


# ============================================================
# 接线：pre_persist 2.3（只判；折进由 fact_commit 2.35 执行）
# ============================================================

async def fact_compare_hook(ctx):
    """阶段钩子（pre_persist 2.3）：只判、只产 relation 提案，**不写条目**。

    触发门：FACT_COMPARE_ENABLED=1 ∧ FACT_COMMIT_ENABLED=1（提案必须由单写入口
    执行）∧ FACT_WRITEBACK_ENABLED=1 ∧ 非 OOC 轮 ∧ 本轮写回报告 `round == 本轮`
    且 `writes[]` 非空 ∧ 有 llm。关态一次判断直接返回——零 LLM 调用、零状态写入、
    零 trace（开关法）。提案落 `ctx.relation_proposals`（2.35 `fact_commit`
    应用），报告落 `ctx.fact_compare_report` + `fact_compare` 报告类型。
    任何异常只 trace 一条 warn，绝不向上抛（不阻断本轮）。
    """
    if not enabled():
        return
    # 前置：提案只由 fact_commit 执行；commit 关着 → 判定无执行面。
    if not bool(getattr(config, "FACT_COMMIT_ENABLED", False)):
        return
    # 前置：没有事实写回就没有「本轮新条目」，本模块无事可做。
    if not bool(getattr(config, "FACT_WRITEBACK_ENABLED", False)):
        return
    if getattr(ctx, "is_ooc", False):
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        wb = _writeback.last_report(state)
    except Exception as e:      # noqa: BLE001 - 报告读失败按「本轮无写回」跳过
        trace("warn", f"round={round_no} 写回报告读取失败"
                      f"（{type(e).__name__}: {e}），本轮跳过")
        return
    if int(_as_dict(wb).get("round") or 0) != round_no:
        return                  # 不是本轮写回：不判（不重算历史轮）
    writes = [w for w in (_as_dict(wb).get("writes") or [])
              if isinstance(w, dict) and _text(w.get("entry_id"), 80)]
    if not writes:
        return

    llm = getattr(ctx, "llm", None)
    if llm is None:
        trace("skip_no_llm", f"round={round_no} 无 llm 实例")
        return
    # 独立 fork：判定不覆盖主生成实例的 assistant_text/tool_calls
    # （LLMClient.fork；测试替身无 fork 时直用原实例）
    call_llm = llm.fork() if hasattr(llm, "fork") else llm
    text = str(getattr(ctx, "round_text", "") or "")

    try:
        report = await judge_proposals(state, writes, round_no=round_no,
                                       text=text, llm=call_llm, trace=trace)
    except Exception as e:      # noqa: BLE001 - 判定旁路绝不阻断本轮
        report = {"round": round_no, "text_len": len(text),
                  "writes_n": len(writes), "pairs_n": 0, "llm_calls": 0,
                  "proposals": [], "judgments": [], "conflicts": [],
                  "errors": [], "counts": {"same": 0, "update": 0,
                                           "conflict": 0, "unrelated": 0,
                                           "ambiguous": 0, "error": 0},
                  "error": f"{type(e).__name__}: {e}"}
        trace("warn", f"round={round_no} 关系判定异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")
    try:
        ctx.relation_proposals = report["proposals"]
        ctx.fact_compare_report = report
    except Exception:      # noqa: BLE001 - 槽位写入失败不影响判定结果
        pass
    try:
        cur = int(getattr(ctx, "llm_calls", 0) or 0)
        ctx.llm_calls = cur + int(report.get("llm_calls") or 0)
    except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
        pass
    try:
        _save_report(state, report)
    except Exception as e:      # noqa: BLE001 - 报告落盘失败不影响判定
        trace("warn", f"round={round_no} 报告落盘失败"
                      f"（{type(e).__name__}: {e}）")
