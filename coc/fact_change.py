# -*- coding: utf-8 -*-
"""通用变更声明 v0
====================================================

定位
----
给「关系 / 身份 / 位置 / 状态」一类**当前事实**补一个显式变更通道：AI 在叙事里
说定「某主体的某条旧事实变成了新事实」时，调一次 `gen__declare_change` 申报
（旧值 / 新值 / 原文引用 / cause / time）；程序只做客观校验，通过后
**关旧开新**（supersede）并记一条 `fact_change` 台账。

程序只验五件事，**不验** cause 是否合理、变化是否该发生：
  1. `subject` 已登记（`entity_model.resolve_mention` 命中实体/别名）；
  2. 该主体存在 **active** 条目，`content` 与 `old_value` 匹配（空白归一后相等）；
  3. `evidence_quote` 在本轮原文里（空白归一后逐字子串）；
  4. `cause` 非空；
  5. `time` 不倒退（不早于该主体上一次已登记的变更时间）。

执行（拒绝即不写）：
  · 旧条目 `valid_to=本轮`、`superseded_by=新 entry_id`（保留不删，审计可读）；
  · 新条目 `content=new_value`、`source_type=assertion`、`evidence_quote`、
    `cause`（新条目沿用旧条目 kind：变的是同一条事实的值）；
  · 记 `fact_change` 台账（old/new/cause/quote/time + 新旧 entry_id / 轮次）；
  · 任一项校验不过 / 参数不全 / 写入异常 → 返回错误，条目与台账一字不写。

宪法依据
--------------------------------------------------
· 分工原则：AI 判「这句话是不是一次变更、旧值/新值/cause/时间是什么、引哪句
  原文」；程序判「主体在不在已登记表 / 旧值在不在 active 条目里 / 引文在不在
  本轮原文 / cause 空不空 / 时间顺序」。程序不生成叙事、不改写 content、
  不判断 cause 是否合理、不判断这次变化该不该发生（「不验」）。
· AI 判断权保留：校验不过 → **不写**；不推测旧值、不自动改写成「最接近的
  那条」、不替 AI 选值。多条同值 active 条目 → 拒绝并回传候选，不猜。
· 盲 AI 原则：工具描述只讲职责（申报一次事实变更）/ 能力（字段与校验口径）/
  输出规范；不讲系统内部、不讲「下一轮会读」、不注入「程序在核对你」。
· 有序度：匹配不到 / 引文不在原文 / 时间不可解析 → 拒绝并给出**客观**可重试
  信息（该主体当前有效记录、合法时段），不抛、不阻断本轮叙事；台账写入失败
  不影响已落库的条目（结果里带 ledger_error）。
· 剃刀原理：只建「校验 → supersede 一条 → 记台账」一条链；不新建实体、不做
  谓词归并/语义比较、不加新的生成调用；不改 KP 提示 / 事件链 / 槽位 / 实体卡。
· 开关法：`config.DECLARE_CHANGE_ENABLED` 缺省 0。关态 = 工厂不注册本模块：
  工具不存在、`fact_change` 类型不注册、零写入、零 trace。

接缝（engine/ 零 coc import）
---------------------------------
· 工具注册：本文件 `DeclareChange`（BaseModule）经
  `coc/default_services.build_declare_change()` 构造，`coc/assembly.
  build_coc_engine()` 在 `DECLARE_CHANGE_ENABLED=1` 时注册进模块总线；
  `on_register` 注册状态类型与 `gen__declare_change` 工具。
· 本轮原文：工具执行期 handler 拿不到引擎的 `round_text` 局部变量，故读
  `engine/round_scope`（请求作用域 ContextVar，由 game_loop 在每次
  `gateway.execute` 前后 set/clear）；无作用域（直调/旧测试）→ 回退当前
  请求 llm 的 `assistant_text`。只用它做「引文是否原文有据」的客观比对。

数据落点
--------
`state.typed_data.fact_change`（扩展类型，本模块首次写入时 register_type）：

    {"changes": [台账行, ...（追加序，保留最近 KEEP_CHANGES 行）],
     "last":   最近一行台账}

台账行：

    {"change_id", "round", "subject", "subject_id", "predicate",
     "old_entry_id", "old_value", "new_entry_id", "new_value", "kind",
     "evidence_quote", "cause", "time": {day, slot}, "time_raw"}

宪法（状态存储唯一写入）：条目仍只经 `entity_model.supersede_entry`
唯一写入路径失效/追加；本模块只直接写自己的台账类型。
"""
from __future__ import annotations

import re

import config  # noqa: E402  （开关 DECLARE_CHANGE_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （条目唯一写入路径/唯一失效接口）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402

MODULE_NAME = "declare_change"
STATE_TYPE = "fact_change"             # 台账落点（扩展类型，register_type 幂等）
CHANGES_KEY = "changes"
LAST_KEY = "last"
KEEP_CHANGES = 200                     # 台账保留行数（够回看 + 防无限膨胀）
TOOL_NAME = "gen__declare_change"      # AIPrimitives 会再加前缀，这里给全名亦可（幂等）
SOURCE_TYPE = "assertion"              # 知情来源：有人声称（AI 叙事断言）

# 可变更的旧条目类型（「关系/身份/位置/状态一类事实」）：
# · identity / relation / possession / location —— 主体的**属性值**，天然有
#   「旧值 → 新值」；
# · event —— 「时间线上的一次发生」，不是当前值，没有新旧值之分（与
#   coc/fact_writeback.CONFLICT_KINDS 同一语义划分）；
# · alias —— 「称呼的另一种叫法」，改名不是事实变更。
# 这是条目语义的固定划分（不看内容推断）；event / alias 条目不参与旧值匹配。
CHANGEABLE_KINDS = ("identity", "relation", "possession", "location")
MAX_CONTENT_CHARS = 200                # 旧值/新值上限（超了不写，不截断改写）
MAX_CAUSE_CHARS = 200                  # cause 上限（超了不写）
MAX_CANDIDATES = 5                     # 拒绝时回传的「当前有效记录」上限

# 时段枚举单源（config.TUNABLE["time_flow"]["slots"]）；读不到时用同序列兜底。
_FALLBACK_SLOTS = ("清晨", "上午", "下午", "傍晚", "夜间")
_DAY_RE = re.compile(r"第\s*(\d+)\s*天")
_SPACE_RE = re.compile(r"\s+")


# ============================================================
# 小工具
# ============================================================
def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _norm(value) -> str:
    """归一空白（只用于「旧值相等 / 引文原文有据」的客观比对，不改字）。"""
    return _SPACE_RE.sub("", _text(value))


def enabled() -> bool:
    """开关：DECLARE_CHANGE_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "DECLARE_CHANGE_ENABLED", False))


def slots() -> tuple:
    """时段枚举（config 单源；坏配置回退内置同序列）。"""
    try:
        raw = ((config.TUNABLE or {}).get("time_flow") or {}).get("slots")
    except Exception:      # noqa: BLE001 - 配置坏按兜底
        raw = None
    out = tuple(str(x) for x in (raw or ()) if str(x))
    return out or _FALLBACK_SLOTS


def parse_time(raw) -> dict:
    """`time` 入参 → ``{"day": int, "slot": str}``（认不出的一律不写，绝不臆造）。

    接受：
      · dict：`{"day": 3, "slot": "上午"}`（day 可写成 "3"）；
      · 文本：`第3天 上午` / `第3天上午` / `3 上午`（时段必须是 slots 之一）。
    只做格式解析（有序度：工具协议容错），不推断「现在该是几点」。
    """
    day_raw, slot_raw = None, ""
    if isinstance(raw, dict):
        day_raw = raw.get("day")
        slot_raw = raw.get("slot")
    else:
        s = _text(raw)
        m = _DAY_RE.search(s)
        if m:
            day_raw = m.group(1)
        for cand in slots():
            if cand and cand in s:
                slot_raw = cand
                break
    try:
        day = int(day_raw)
    except (TypeError, ValueError):
        day = 0
    slot = _text(slot_raw)
    out: dict = {}
    if day >= 1:
        out["day"] = day
    if slot in slots():
        out["slot"] = slot
    return out


def time_key(t) -> tuple | None:
    """时间比较键 ``(day, slot_rank)``；缺 day → None（不可比）。

    slot 缺失 → rank=-1（只比到「第 N 天」；有 slot 的一方在同一天里视为更晚，
    因为无法判断「同一天内更早」——宁可不判倒退，也不拿半个时间去判）。
    """
    if not isinstance(t, dict):
        return None
    try:
        day = int(t.get("day") or 0)
    except (TypeError, ValueError):
        return None
    if day < 1:
        return None
    _slots = slots()
    slot = _text(t.get("slot"))
    rank = _slots.index(slot) if slot in _slots else -1
    return (day, rank)


def time_regressed(new, last) -> bool:
    """新时间是否**倒退**于上一次时间（缺任一边可比值 → False，不误判）。

    同一天：两边都有 slot 才比较 slot 顺序；有一边缺 slot → 不判（同 day 视为
    可比但不更早）。
    """
    nk, lk = time_key(new), time_key(last)
    if nk is None or lk is None:
        return False
    if nk[0] != lk[0]:
        return nk[0] < lk[0]
    if nk[1] >= 0 and lk[1] >= 0:
        return nk[1] < lk[1]
    return False


# ============================================================
# 类型注册 / 台账
# ============================================================
def _ensure_type(state) -> None:
    """注册 fact_change 台账类型（幂等；不进 CORE_STATE_TYPES 冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="事实变更台账：变更声明的 old/new/cause/quote/time（key=changes|last）")


def _rows(state) -> list[dict]:
    """台账行（只读；坏档 → []）。"""
    try:
        rows = state.get_data(STATE_TYPE, CHANGES_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    return [dict(r) for r in rows if isinstance(r, dict)]


def _next_change_id(rows: list[dict]) -> str:
    """按已有台账生成不重复 change_id（扫描而非仅数长度，容忍外部删行）。"""
    seen = {_text(r.get("change_id")) for r in rows}
    n = len(rows) + 1
    while f"fc_{n:04d}" in seen:
        n += 1
    return f"fc_{n:04d}"


def _save_change(state, row: dict) -> None:
    """落台账：changes 追加（保留最近 KEEP_CHANGES 行）+ last 覆盖。"""
    _ensure_type(state)
    rows = _rows(state)
    rows.append(dict(row))
    state.set_data(STATE_TYPE, CHANGES_KEY, rows[-KEEP_CHANGES:],
                   source=MODULE_NAME)
    state.set_data(STATE_TYPE, LAST_KEY, dict(row), source=MODULE_NAME)


def list_changes(state, subject_id: str = "", limit: int = 0) -> list[dict]:
    """读台账（追加序）；subject_id 非空只取该主体；limit>0 只取最近 N 行。

    只读本模块台账（超过 KEEP_CHANGES 的更早行自然滚出）；空/坏档 → []。
    """
    rows = _rows(state)
    wanted = _text(subject_id)
    if wanted:
        rows = [r for r in rows if _text(r.get("subject_id")) == wanted]
    if limit and int(limit) > 0:
        rows = rows[-int(limit):]
    return rows


def last_change(state, subject_id: str = "") -> dict:
    """最近一行台账（可按 subject_id 过滤）；没有 → {}。"""
    rows = list_changes(state, subject_id=subject_id)
    return rows[-1] if rows else {}


def _last_time_for(state, entity_id: str) -> dict:
    """该主体上一次已登记的变更时间（time 不倒退的基线）；没有 → {}。"""
    row = last_change(state, subject_id=entity_id)
    t = row.get("time") if isinstance(row.get("time"), dict) else {}
    return dict(t)


# ============================================================
# 旧值匹配 / 候选回传
# ============================================================
def _active_rows(state, entity_id: str) -> list[dict]:
    """该主体 active 且类型可变更的条目（只读；异常 → []）。"""
    try:
        rows = _entity_model.list_entries(state, entity_id, active_only=True)
    except Exception:      # noqa: BLE001 - 只读失败按「没有旧条目」（不猜）
        return []
    return [dict(r) for r in (rows or [])
            if _text(r.get("kind")) in CHANGEABLE_KINDS]


def _candidates(rows) -> list[dict]:
    """拒绝时回传的客观候选（只给 kind/content，不给内部 entry_id——盲 AI）。"""
    out: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        out.append({"kind": _text(row.get("kind")),
                    "content": _text(row.get("content"))})
        if len(out) >= MAX_CANDIDATES:
            break
    return out


def _reject(out: dict, reason: str, error: str, rows=None) -> dict:
    """填拒绝结果（不写任何状态）。"""
    out["ok"] = False
    out["reason"] = reason
    out["error"] = error
    if rows is not None:
        out["candidates"] = _candidates(rows)
    return out


def _values_hint(rows) -> str:
    """「当前有效记录」提示文本（AI 可照抄重试；空 → 明确说没有）。"""
    cands = _candidates(rows)
    if not cands:
        return "该主体目前没有可变更的记录。"
    return "当前有效的记录：" + "；".join(
        f"{c['content']}（{c['kind']}）" for c in cands)


# ============================================================
# 校验（纯客观：只判客观是否，不改内容）
# ============================================================
def quote_is_grounded(quote, text) -> bool:
    """引文是否原文有据：空白归一后，quote 必须是本轮原文的**连续子串**。

    只抹平空白（换行/全角空格）造成的书写差异，不改字、不做近义匹配。
    空引文 → False（没有原文依据就不写）。
    """
    q = _norm(quote)
    return bool(q) and q in _norm(text)


def validate_change(state, *, subject, old_value, evidence_quote, cause="",
                    time=None, round_text="", predicate="") -> dict:
    """五道客观校验 → 结果 dict（**只读 state，不写任何状态**）。

    返回：``{ok, reason, error, subject, predicate, entity_id, old_entry,
    candidates, time}``。ok=False 时 reason 为固定码、error 为 AI 可读的一句
    话（不含系统内部信息），candidates 为客观候选（kind/content，≤5 条）。

    校验顺序（不通过即停，按固定顺序）：
      subject_empty → subject_not_registered → old_value_empty →
      old_not_matched / old_ambiguous → quote_empty → quote_not_in_text →
      cause_empty → time_invalid → time_regressed。
    参数尺寸保护（new_value/cause 长度）在 apply_change 里；本函数不读 new_value。
    """
    subj = _text(subject)
    out = {"ok": False, "reason": "", "error": "", "subject": subj,
           "predicate": _text(predicate), "entity_id": "", "old_entry": {},
           "candidates": [], "time": {}}

    # 1）subject 已登记
    if not subj:
        return _reject(out, "subject_empty",
                       "未记录：subject 不能为空——请写主体已登记的名字。")
    try:
        hit = _entity_model.resolve_mention(state, subj)
    except Exception:      # noqa: BLE001 - 解析失败按未命中（不写）
        hit = None
    eid = _text((hit or {}).get("entity_id"))
    if not eid:
        return _reject(out, "subject_not_registered",
                       f"未记录：主体「{subj}」没有登记。请先登记，或换用已登记的名字/称呼。")
    out["entity_id"] = eid
    active = _active_rows(state, eid)

    # 2）存在 active 条目，content 与 old_value 匹配
    old_c = _text(old_value)
    if not old_c:
        return _reject(out, "old_value_empty",
                       "未记录：old_value 不能为空——请照抄变化前那条记录的说法。",
                       active)
    if len(old_c) > MAX_CONTENT_CHARS:
        return _reject(out, "old_value_too_long",
                       f"未记录：old_value 超过 {MAX_CONTENT_CHARS} 字，请照抄更短的一条记录。",
                       active)
    same = [r for r in active if _norm(r.get("content")) == _norm(old_c)]
    if not same:
        return _reject(out, "old_not_matched",
                       f"未记录：主体「{subj}」现有记录里没有「{old_c}」这一条。"
                       f"{_values_hint(active)}照抄其中一条再试。", active)
    if len(same) > 1 and _text(predicate) in CHANGEABLE_KINDS:
        # predicate 恰好是条目类型名 → 只按这个机械标签收窄（不做语义映射）。
        same = [r for r in same if _text(r.get("kind")) == _text(predicate)]
    if len(same) > 1:
        # 同一说法对应多条 active（例如同内容挂在两个 kind 下）：程序不猜改哪条。
        return _reject(out, "old_ambiguous",
                       f"未记录：有 {len(same)} 条记录都写着「{old_c}」，程序不替你选。"
                       "请在 predicate 里写明类别（identity/relation/possession/location）后重试。",
                       same)
    old = same[0]
    out["old_entry"] = dict(old)

    # 3）evidence_quote 在本轮原文
    quote = _text(evidence_quote)
    if not quote:
        return _reject(out, "quote_empty",
                       "未记录：evidence_quote 不能为空——请逐字摘本轮叙事里支持这次变化的那句原话。")
    if not quote_is_grounded(quote, round_text):
        return _reject(out, "quote_not_in_text",
                       "未记录：evidence_quote 必须逐字摘自本轮叙事（原文里找不到这句，"
                       "不要改写、拼接或引用上一轮的话）。")

    # 4）cause 非空
    cause_c = _text(cause)
    if not cause_c:
        return _reject(out, "cause_empty",
                       "未记录：cause 不能为空——请用一句话写清这次变化的原因/经过。")
    if len(cause_c) > MAX_CAUSE_CHARS:
        return _reject(out, "cause_too_long",
                       f"未记录：cause 超过 {MAX_CAUSE_CHARS} 字，请压成一句话。")

    # 5）time 不倒退
    t = parse_time(time)
    if not t.get("day"):
        return _reject(out, "time_invalid",
                       "未记录：time 需要写清「第N天 时段」（时段："
                       + "/".join(slots()) + "），例如「第3天 上午」。")
    out["time"] = t
    last_t = _last_time_for(state, eid)
    if time_regressed(t, last_t):
        return _reject(out, "time_regressed",
                       f"未记录：time「第{t.get('day')}天 {t.get('slot') or '—'}」早于该主体"
                       f"上一次登记的变更时间（第{last_t.get('day')}天 "
                       f"{last_t.get('slot') or '—'}）。时间不能倒退。")

    out["ok"] = True
    return out


# ============================================================
# 执行（supersede + 台账；拒绝不写）
# ============================================================
def apply_change(state, *, subject, predicate, old_value, new_value,
                 evidence_quote, cause, time, round_text="",
                 round_no=None, claim_id=None, _via_fact_commit=False) -> dict:
    """校验 + 关旧开新 + 记台账 → 结果 dict（**拒绝时状态一字不写**）。

    写入口收口（开关法）：`FACT_COMMIT_ENABLED=1` 且非内部调用（
    `_via_fact_commit=False`）→ 把同字段 change 提案交
    `fact_commit.commit(change_proposals=[...])`，由单写入口执行；开关 0 或
    `fact_commit` 内部回写（`_via_fact_commit=True`，防递归）→ 仍走本函数
    直写路径。两条路径的校验/拒绝/台账语义一致。

    成功：``{ok: True, applied: True, change: 台账行, old_entry, new_entry}``；
    失败：``{ok: False, applied: False, reason, error, candidates}``。
    写入走 `entity_model.supersede_entry` 唯一路径（新旧同一次 set_data 落库，
    不会出现「旧的失效了、新的没写进」）；台账随后写，台账失败只带
    `ledger_error`，不回滚已落库的条目（与 fact_writeback 报告同款降级）。

    `claim_id`（单源模式）：可选；单源模式下由
    `fact_commit` 从当前轮 claim 报告匹配后透传，新条目落 `claim_id`（同
    `add_entry` 的可选扩展字段）。缺省 None = 不写该键。
    """
    if not _via_fact_commit and bool(getattr(config, "FACT_COMMIT_ENABLED", False)):
        return _apply_change_via_commit(
            state, subject=subject, predicate=predicate,
            old_value=old_value, new_value=new_value,
            evidence_quote=evidence_quote, cause=cause, time=time,
            round_text=round_text, round_no=round_no)
    v = validate_change(state, subject=subject, old_value=old_value,
                        evidence_quote=evidence_quote, cause=cause, time=time,
                        round_text=round_text, predicate=predicate)
    if not v.get("ok"):
        return {"ok": False, "applied": False, "reason": v.get("reason", ""),
                "error": v.get("error", ""),
                "candidates": v.get("candidates") or [],
                "subject": v.get("subject", "")}

    new_c = _text(new_value)
    if not new_c:
        return _reject(dict(v, ok=False), "new_value_empty",
                       "未记录：new_value 不能为空——请写变化后的事实（一句话）。")
    if len(new_c) > MAX_CONTENT_CHARS:
        return _reject(dict(v, ok=False), "new_value_too_long",
                       f"未记录：new_value 超过 {MAX_CONTENT_CHARS} 字，请写成一句短句。")

    try:
        round_no_int = int(round_no if round_no is not None else state.get_round())
    except Exception:      # noqa: BLE001 - 取不到轮次按 0（随后拒绝）
        round_no_int = 0
    if round_no_int <= 0:
        return _reject(dict(v, ok=False), "round_invalid",
                       "未记录：当前不在有效轮次内，无法登记变更。")

    old = dict(v["old_entry"])
    quote = _text(evidence_quote)
    cause_c = _text(cause)
    t = dict(v["time"])
    try:
        new_entry = {"kind": _text(old.get("kind")), "content": new_c,
                     "quote": quote, "source": MODULE_NAME,
                     "source_type": SOURCE_TYPE, "story_time": dict(t),
                     "evidence_quote": quote, "cause": cause_c}
        if claim_id is not None:
            new_entry["claim_id"] = str(claim_id or "")
        sup = _entity_model.supersede_entry(
            state, v["entity_id"], _text(old.get("entry_id")),
            new_entry, round=round_no_int)
    except Exception as e:      # noqa: BLE001 - 写入失败不写台账（拒绝不写）
        return {"ok": False, "applied": False, "reason": "write_error",
                "error": f"未记录：写入失败（{type(e).__name__}: {e}），状态未改。",
                "candidates": [], "subject": _text(subject)}

    new = dict(sup.get("new_entry") or {})
    row = {
        "change_id": _next_change_id(_rows(state)),
        "round": round_no_int,
        "subject": _text(subject),
        "subject_id": v["entity_id"],
        "predicate": _text(predicate),
        "old_entry_id": _text(old.get("entry_id")),
        "old_value": _text(old.get("content")),
        "new_entry_id": _text(new.get("entry_id")),
        "new_value": new_c,
        "kind": _text(new.get("kind")),
        "evidence_quote": quote,
        "cause": cause_c,
        "time": dict(t),
        "time_raw": _text(time) if not isinstance(time, dict) else dict(time),
    }
    ledger_error = ""
    try:
        _save_change(state, row)
    except Exception as e:      # noqa: BLE001 - 台账失败不影响已落库条目
        ledger_error = f"{type(e).__name__}: {e}"
    result = {"ok": True, "applied": True, "reason": "", "error": "",
              "subject": _text(subject), "change": dict(row),
              "old_entry": dict(sup.get("superseded") or {}),
              "new_entry": dict(new), "candidates": []}
    if ledger_error:
        result["ledger_error"] = ledger_error
    return result


def _entry_by_id(state, entity_id: str, entry_id) -> dict:
    """按 (entity_id, entry_id) 读条目副本（只读；不存在/坏档 → {}）。"""
    if not _text(entity_id) or not _text(entry_id):
        return {}
    try:
        rows = _entity_model.list_entries(state, _text(entity_id))
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    want = _text(entry_id)
    for row in rows or ():
        if isinstance(row, dict) and _text(row.get("entry_id")) == want:
            return dict(row)
    return {}


def _apply_change_via_commit(state, *, subject, predicate, old_value,
                             new_value, evidence_quote, cause, time,
                             round_text="", round_no=None) -> dict:
    """`FACT_COMMIT_ENABLED=1`：change 提案交 `fact_commit.commit` 单写入口。

    提案字段与 `fact_commit` 的 change 提案同形；提交器回写本函数时带
    `_via_fact_commit=True`（防递归）。成功/拒绝结果按 `apply_change` 原返回
    面还原：成功带 `change` 台账行与新旧条目副本；拒绝把提交器报告的
    reason/error/candidates 原样带回（拒绝时状态一字不写）。
    """
    from coc import fact_commit as _fact_commit

    proposal = {
        "type": "change",
        "subject": subject,
        "predicate": predicate,
        "old_value": old_value,
        "new_value": new_value,
        "evidence_quote": evidence_quote,
        "cause": cause,
        "time": time,
    }
    report = _fact_commit.commit(
        state, change_proposals=[proposal], round_no=round_no,
        draft=round_text,
        now=time if isinstance(time, dict) else None)
    applied = [x for x in (report.get("applied") or ())
               if isinstance(x, dict) and _text(x.get("type")) == "change"]
    if applied:
        row = applied[0]
        change = dict(row.get("change") or {})
        eid = _text(change.get("subject_id"))
        out = {
            "ok": True, "applied": True, "reason": "", "error": "",
            "subject": _text(change.get("subject") or subject),
            "change": change,
            "old_entry": _entry_by_id(state, eid, change.get("old_entry_id")),
            "new_entry": _entry_by_id(state, eid, change.get("new_entry_id")),
            "candidates": [],
        }
        ledger_error = _text(row.get("ledger_error"))
        if ledger_error:
            out["ledger_error"] = ledger_error
        return out
    rejected = [x for x in (report.get("rejected") or ())
                if isinstance(x, dict)]
    if rejected:
        x = rejected[0]
        return {
            "ok": False, "applied": False,
            "reason": _text(x.get("reason")),
            "error": _text(x.get("error")),
            "candidates": list(x.get("candidates") or []),
            "subject": _text(x.get("subject") or subject),
        }
    return {"ok": False, "applied": False, "reason": "not_applied",
            "error": "未记录：变更未提交。", "candidates": [],
            "subject": _text(subject)}


# ============================================================
# 本轮原文（工具执行期作用域；取不到回退当前 llm 的当前跳正文）
# ============================================================
def current_round_text() -> str:
    """工具执行期的「本轮原文」：round_scope 优先，回退 llm.assistant_text。

    直调/旧测试没有引擎工具循环 → round_scope 为空 → 回退当前请求 llm 的
    当前跳正文（可见面更小：跨跳引文会判不中——这是取不到完整面时的保守降级）。
    """
    try:
        from engine import round_scope as _rs
        text = _rs.get_text()
    except Exception:      # noqa: BLE001 - 作用域不可用按无原文
        text = ""
    if text:
        return text
    try:
        from engine import llm_scope as _ls
        llm = _ls.get_current()
        return str(getattr(llm, "assistant_text", "") or "")
    except Exception:      # noqa: BLE001 - 取不到 llm 按无原文
        return ""


# ============================================================
# 模块（工具注册 / 开关在工厂层）
# ============================================================
TOOL_DESCRIPTION = (
    "申报一条事实变更：叙事里说定某个主体（人物/地点/物件）的身份、关系、位置或"
    "持有从旧说法变成新说法时，就在本轮调用一次，把这次变化记下来。\n"
    "以下情况出现就说定了一次变化，应当调用：\n"
    "- 身份/职业换了（「他原先是灯塔看守，如今在码头搬货」）；\n"
    "- 关系变了（结仇、和好、断绝来往、认亲、散伙）；\n"
    "- 位置搬了（「他搬去了码头」「这店交给阿棠管了」）；\n"
    "- 持有的东西易手、丢了、当了、送人了；\n"
    "- 叙事推翻了某条旧说法（「其实他早就不在那里了」）。\n"
    "字段：\n"
    "- subject：主体（照抄已登记的名字/称呼）\n"
    "- predicate：变的是哪一类；同一说法对应多条记录时用它指明类别"
    "（identity/relation/possession/location），也可写「身份/关系/位置/持有」\n"
    "- old_value：变化前那条记录的原话（照抄现有记录里的说法，一字不差）\n"
    "- new_value：变化后的事实，一句短句\n"
    "- evidence_quote：你**本轮自己写的叙事**里说定这次变化的原句（逐字摘，不改写、"
    "不拼接；不要抄玩家这一轮说的话）\n"
    "- cause：这次变化的原因/经过，一句话\n"
    "- time：变化发生的时间，写成「第N天 时段」（时段：" + "/".join(slots())
    + "），例如「第3天 上午」\n"
    "记不清旧值原话也可以先调一次：核对不过会回传该主体当前有效的记录，照抄其中"
    "一条再调一次即可。程序只核对：主体已登记 / 旧值与现有记录一致 / 引文在本轮"
    "原文里 / cause 非空 / 时间不早于该主体上次登记的变更时间；核对不过不记录"
    "（不猜、不改写）。"
)

TOOL_PARAMETERS = {
    "type": "object",
    "required": ["subject", "predicate", "old_value", "new_value",
                 "evidence_quote", "cause", "time"],
    "properties": {
        "subject": {"type": "string", "description": "主体（照抄已登记的名字/称呼）"},
        "predicate": {"type": "string",
                      "description": "变了哪一类：identity/relation/possession/location，"
                                     "或身份/关系/位置/持有等中文标签"},
        "old_value": {"type": "string",
                      "description": "变化前那条事实的原文（与现有记录一字不差）"},
        "new_value": {"type": "string", "description": "变化后的事实（一句话）"},
        "evidence_quote": {"type": "string",
                           "description": "本轮叙事里支持这次变化的原句（逐字摘）"},
        "cause": {"type": "string", "description": "变化的原因/经过（一句话）"},
        "time": {"type": "string",
                 "description": "变化发生的时间：「第N天 时段」，如「第3天 上午」"},
    },
}


class DeclareChange(BaseModule):
    """通用变更声明模块：注册 `gen__declare_change` 工具（开关在工厂层）。

    模块本身零每轮钩子（不注入、不改叙事）；工具被调用时才读 state。
    关态（DECLARE_CHANGE_ENABLED=0）由 `coc/assembly.build_coc_engine` 不注册
    本模块实现——工具不存在、类型不注册、零行为。
    """
    name = MODULE_NAME
    description = ("通用变更声明：申报「某条事实从旧值变成新值」+ 原文引用 + cause；"
                   "程序只做客观校验，通过后关旧开新并记台账")
    reads = {"entity", "entity_entry"}
    writes = {"entity_entry", STATE_TYPE}
    execution_order = 72
    priority = 4
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        _ensure_type(ctx.state)

        def declare(args: dict) -> dict:
            args = args if isinstance(args, dict) else {}
            result = apply_change(
                ctx.state,
                subject=args.get("subject"),
                predicate=args.get("predicate"),
                old_value=args.get("old_value"),
                new_value=args.get("new_value"),
                evidence_quote=args.get("evidence_quote"),
                cause=args.get("cause"),
                time=args.get("time"),
                round_text=current_round_text())
            try:
                if result.get("ok"):
                    c = result.get("change") or {}
                    ctx.bus.trace(MODULE_NAME, "change",
                                  f"round={c.get('round')} {c.get('subject')} · "
                                  f"{c.get('kind')}：{c.get('old_value')} → "
                                  f"{c.get('new_value')}")
                else:
                    ctx.bus.trace(MODULE_NAME, "reject",
                                  f"reason={result.get('reason')} "
                                  f"subject={result.get('subject')}")
            except Exception:      # noqa: BLE001 - trace 面失败不影响工具结果
                pass
            return result

        ctx.ai.register_tool(name=TOOL_NAME, description=TOOL_DESCRIPTION,
                             parameters=TOOL_PARAMETERS, handler=declare)
