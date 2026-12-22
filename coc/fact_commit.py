# -*- coding: utf-8 -*-
"""事实单写入口
====================================================

定位
----
把「事实写回」与「变更声明」从两个各自写条目的写者，收成一个**提交器**：

  · `coc/change_recheck.py`（pre_persist 1.6）只产 `ctx.change_proposals`；
  · `coc/fact_writeback.py`（pre_persist 2.2）只产 `ctx.assert_proposals`；
  · 两者都不再直接写条目；2.2 末尾调本模块 `commit()`，由本模块统一写入。

**开态（`FACT_COMMIT_ENABLED=1`）下，本模块是唯一调用
`entity_model.add_entry` / `entity_model.supersede_entry` /
`fact_change.apply_change` 的地方。** 关态（缺省 0）两个提案方各自走旧路径
（change_recheck 直接 apply_change、fact_writeback 直接 apply_facts），旧行为
逐项不变——本模块开关法见 `enabled()`。

语义同义并入单写入口
-----------------------------------------------------------
`coc/fact_compare.py`（pre_persist 2.3）**只判、只产 relation 提案**
（`ctx.relation_proposals`，字段 `{relation, entity_id, old_entry_id,
new_entry_id, evidence, confidence}`），不再自己折条目。折进动作只由本模块
`apply_relations()` 执行，经 `entity_model.fold_entry_into`（唯一写入路径）：

| relation | 动作 | 条目结果 |
|---|---|---|
| same | 新条目折进旧条目（`entry_id=新, into_entry_id=旧`） | 旧仍 active、新失效（active 集不增） |
| update | 旧条目折进新条目（`entry_id=旧, into_entry_id=新`） | 旧失效保留、新 active |
| conflict | 记 candidate_conflict 候选，不折叠 | 两条都 active、一字不改 |
| unrelated | 不动 | 两条都 active |

**只由 fact_commit 执行**：接线为 pre_persist 2.35 `fact_commit_relations_hook`
（2.3 判定之后、事件链 2.5 之前，同轮应用）；前置 `FACT_COMPARE_ENABLED=1`
（没有判定就没有提案）且 `FACT_COMMIT_ENABLED=1`（本模块是唯一执行面）。
每对失败只记该行（rejected），不抛、不阻断本轮；不猜、不重试改库。

输入
------------------
    {"type":"assert", subject/entity, kind, content, quote, cause?}
    {"type":"change", subject, predicate, old_value, new_value,
     evidence_quote, cause, time?}

合并规则（按序判定）
--------------------------------
1. 同一实体 + 同一 kind 本轮有 change（含已成功提交的变更）；
2. 同 kind 的 assert 若与 change.new_value **语义重叠**（空白 + 句末标点归一后
   双向子串）→ 丢弃（reason=`change_overlap`）；
3. assert 与现有 active 条目同内容（空白 + 句末标点归一）→ 跳过
   （reason=`duplicate`）；
4. change 校验失败（主体未登记 / old 不命中 / quote 不在原文 / cause 空 /
   time 不合法或倒退 / new 为空或超长 / 写入异常）→ 拒绝，不写
   （reason=fact_change 的固定码）；
5. 其余 assert 正常写（`entity_model.add_entry`，source_type=assertion）。
另：assert 先过 fact_writeback 的客观校验（主体/kind/引文有据/非断言词表），
不过 → 拒绝（reason 同 fact_writeback 的固定码）；assert 写满 MAX_ASSERTS
条 → 丢弃（reason=`over_limit`，与旧路径同口径）。

比较归一
--------------------------------------------
规则 2/3 的**比对**用 `_cmp`：空白归一（`_norm`）+ 去句末标点
（。！？；，、）。只抹平书写差异，**不改字、不改存储**——写入一律走 `_text`
（原样，含标点）。避免近失：change 新值 `…空表链` 与写回 assert
`掌柜手里只剩一条空表链。`（句末多「。」）此前不命中子串，致同一事件两条。

处理序：**先 change 后 assert**。change 先落库，assert 的「同内容 active 条目」
判据才能看到本轮新值；同事件的重叠 assert 也才能被规则 2 丢掉。

宪法依据
-------------------------------------------------
· 分工原则：AI 判「这句话是不是变更 / 事实是什么 / 引哪句原文 / cause」；
  本模块只判**客观是否**（主体是否登记 / 旧值是否命中 / 引文是否原文有据 /
  cause 空不空 / 时间顺不顺 / 内容是否同值或重叠）。不生成叙事、不改写
  content、不判 cause 是否合理、不判这次变化该不该发生。
· AI 判断权保留：校验不过 → 不写；不推测旧值、不自动改写、不替 AI 选值。
· 盲 AI 原则：本模块不接触 KP 提示、不注册工具、不注入任何描述；报告只落
  state/trace（内部面）。
· 有序度：单条失败只影响该条（进 dropped/rejected），不抛、不阻断本轮；
  坏档/异常按空处理。
· 剃刀原理：只建「收提案 → 合并 → 写条目 → 出报告」一条链；不新增状态类型
  （复用 entity_entry / fact_change 台账 / fact_writeback 报告），不改事件链 /
  槽位 / 实体卡 / 生成提示词。
· 开关法：`config.FACT_COMMIT_ENABLED` 缺省 0；关态两个提案方照旧各写各的，
  本模块不被调用，行为与不启用本功能时逐项相同（可禁用验证）。

接缝
----
`commit()` 不是阶段钩子、不是总线模块：只由 `fact_writeback_hook`（2.2）在开态
末尾调用（在 2.2 末尾调用 commit）。`change_recheck_hook`（1.6）
开态只产提案。pre_persist 2.25 在 2.2 之后，读到的就是本模块提交后的条目。
开态要求 `FACT_WRITEBACK_ENABLED=1`（提交调用点在写回 2.2 末尾）；写回关时无
提案方，本模块不运行。

本模块的阶段钩子只有一个：`fact_commit_relations_hook`（`pre_persist` 2.35，
经 `coc/default_services.build_stage_hooks()` 注册）——2.3 的 relation 提案在
2.2 之后才存在，故 relation 应用必须排在 2.3 之后；它只读 `ctx.relation_proposals`
调 `apply_relations()`，是 relation 面的唯一执行/写入点。
"""
from __future__ import annotations

import re

import config  # noqa: E402  （开关 FACT_COMMIT_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （条目唯一写入路径）
from coc import fact_change as _fact_change  # noqa: E402  （变更校验/关旧开新唯一执行面）

MODULE_NAME = "fact_commit"
SOURCE_TYPE = "assertion"                 # 知情来源固定 = 有人声称（AI 叙事断言）
MAX_ASSERTS = 3                           # 每轮最多写回 3 条 assert（与写回同口径）

# ---- relation 提案面 ----
RELATIONS = ("same", "update", "conflict", "unrelated")
# objective 变更必须由当前轮 claim 支撑
# （claim_to_entry 生效时）。identity/event 不受影响。
OBJECTIVE_KINDS = ("possession", "location", "relation")
CONFLICT_KIND = "candidate_conflict"      # 与事实写回/关系判定同一标签
_ACTION = {
    "same": "fold_new_into_old",          # 新折进旧（active 集不增）
    "update": "fold_old_into_new",        # 旧折进新（旧失效保留）
    "conflict": "candidate_conflict",     # 记候选，不折叠
    "unrelated": "keep_both",             # 不动
}

_SPACE_RE = re.compile(r"\s+")

# 句末标点（只用于比对，见 `_cmp`；不改存储）
TRAIL_PUNCT = "。！？；，、"
_TRAIL_PUNCT_RE = re.compile("[" + re.escape(TRAIL_PUNCT) + r"]+$")

# 拒绝原因里「这是 change 还是 assert」的标记（报告逐条原因用）
_TYPE_CHANGE = "change"
_TYPE_ASSERT = "assert"


# ============================================================
# 小工具
# ============================================================
def _text(value, limit: int = 0) -> str:
    """字符串化 + 去首尾空白；`limit>0` 时截断（只用于报告字段，不写库）。"""
    s = str(value if value is not None else "").strip()
    return s[:limit] if limit and limit > 0 else s


def _norm(value) -> str:
    """归一空白（只用于「同内容 / 语义重叠」的客观比对，不改字）。"""
    return _SPACE_RE.sub("", _text(value))


def _cmp(value) -> str:
    """**比对用**归一：空白归一 + 去句末标点（`TRAIL_PUNCT`）；只给
    `overlaps()` / duplicate 用，**不改存储**（写入仍走 `_text`，标点原样落库）。

    只抹平书写差异（空白、句末标点），不做近义匹配、不改字。去标点后为空
    （内容只有标点）→ 回落空白归一结果，免得把「。」和「，」当成同一内容。
    """
    s = _norm(value)
    return _TRAIL_PUNCT_RE.sub("", s) or s


def enabled() -> bool:
    """开关：FACT_COMMIT_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "FACT_COMMIT_ENABLED", False))


def overlaps(a, b) -> bool:
    """两个说法是否**语义重叠**：空白 + 句末标点归一后双向子串（规则 2）。

    只抹平空白与句末标点造成的书写差异（如 `…空表链` vs `…空表链。`），
    不做近义匹配、不判语义（分工原则：程序只判字面）。只去**句末**标点，
    句中标点保留（「在码，头」≠「在码头」）。任一边去归一后为空 → False。
    """
    na, nb = _cmp(a), _cmp(b)
    if not na or not nb:
        return False
    return na in nb or nb in na


def proposal_type(row) -> str:
    """提案类型：显式 ``type`` 优先；缺省按字段形态推断（兼容旧调用面）。

    · `type` 为 change/assert → 原样返回；
    · 无 type：带 old_value / new_value → change（变更声明形态）；
      否则 → assert（写回形态：entity/kind/content/quote）。
    """
    row = row if isinstance(row, dict) else {}
    t = _text(row.get("type")).lower()
    if t in (_TYPE_CHANGE, _TYPE_ASSERT):
        return t
    if _text(row.get("new_value")) or _text(row.get("old_value")):
        return _TYPE_CHANGE
    return _TYPE_ASSERT


def _writeback_module():
    """惰性取 fact_writeback 模块（复用其客观校验/词表单源，避免模块级循环）。"""
    from coc import fact_writeback as _fw
    return _fw


def _assert_row(row) -> dict:
    """assert 提案字段归一：兼容 writeback 形态（entity/quote）与通用形态
    （subject/evidence_quote）。只做键名映射，不改内容。"""
    row = row if isinstance(row, dict) else {}
    return {
        "entity": row.get("entity") if row.get("entity") is not None
        else row.get("subject"),
        # 可选的直接实体 id（程序登记类提案用：避免同名/子串解析到别的实体）；
        # 缺省 None → 走原 resolve_mention，行为不变。
        "entity_id": row.get("entity_id"),
        "kind": row.get("kind"),
        "content": row.get("content") if row.get("content") is not None
        else row.get("new_value"),
        "quote": row.get("quote") if row.get("quote") is not None
        else row.get("evidence_quote"),
        # claim 物化提案带 claim_id，
        # 提交成功后原样落 entry（add_entry 可选扩展字段）。
        "claim_id": row.get("claim_id"),
    }


def _change_row(row) -> dict:
    """change 提案字段归一（只取 fact_change.apply_change 认识的键）。"""
    row = row if isinstance(row, dict) else {}
    return {
        "subject": row.get("subject"),
        "predicate": row.get("predicate"),
        "old_value": row.get("old_value"),
        "new_value": row.get("new_value"),
        "evidence_quote": row.get("evidence_quote"),
        "cause": row.get("cause"),
        "time": row.get("time"),
    }


def _counts(applied, dropped, rejected) -> dict:
    """报告计数（逐条原因面在 applied/dropped/rejected 列表里）。"""
    def _n(seq, key, val):
        return sum(1 for x in seq if _text(x.get(key)) == val)

    out = {
        "applied": len(applied),
        "applied_change": _n(applied, "type", _TYPE_CHANGE),
        "applied_change_claim": sum(
            1 for x in applied if _text(x.get("type")) == _TYPE_CHANGE
            and _text(x.get("claim_id"))),
        "applied_assert": _n(applied, "type", _TYPE_ASSERT),
        # claim 物化成功条数（带 claim_id）。
        "applied_claim": sum(1 for x in applied
                             if _text(x.get("claim_id"))),
        "dropped": len(dropped),
        "dropped_change_overlap": _n(dropped, "reason", "change_overlap"),
        "dropped_duplicate": _n(dropped, "reason", "duplicate"),
        "dropped_over_limit": _n(dropped, "reason", "over_limit"),
        "rejected": len(rejected),
        "rejected_change": _n(rejected, "type", _TYPE_CHANGE),
        "rejected_assert": _n(rejected, "type", _TYPE_ASSERT),
    }
    return out


# ============================================================
# change：校验 + 关旧开新 + 台账（拒绝不写）
# ============================================================
def _claim_single_source_active() -> bool:
    """Claim 单源是否生效（惰性 import，避免 fact_commit ↔ claim_to_entry 环）。"""
    try:
        from coc import claim_to_entry as _cte
        return bool(_cte.enabled())
    except Exception:      # noqa: BLE001 - 取不到按未开启
        return False


def _supporting_claim(state, entity_id: str, kind: str, new_value: str,
                      round_no: int) -> dict | None:
    """当前轮 entity_claim 报告里支撑 (entity, kind, new_value) 的 claim。

    复用 `entity_model._claim_supports` 的字符面匹配（value_entity_id 非空 +
    值实体 canonical name/value_text 落在 new_value）；报告轮次必须等于本轮
    （旧报告不追认）。取不到 → None（调用方在单源模式下拒绝该 change）。
    """
    try:
        rep = _entity_model._read_claim_report(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    if not isinstance(rep, dict) or not rep:
        return None
    try:
        if int(rep.get("round") or 0) != int(round_no or 0):
            return None
    except (TypeError, ValueError):
        return None
    claims = rep.get("claims")
    if not isinstance(claims, list):
        return None
    for idx, claim in enumerate(claims, start=1):
        if not isinstance(claim, dict):
            continue
        try:
            ok, _why = _entity_model._claim_supports(
                claim, _text(entity_id, 80), kind, new_value, state)
        except Exception:      # noqa: BLE001 - 坏 claim 跳过
            continue
        if ok:
            out = dict(claim)
            if not _text(out.get("claim_id")):
                # 与 claim_to_entry 的缺省编号一致（旧报告无 claim_id 时）。
                out["claim_id"] = f"clm_r{int(round_no or 0)}_{idx:02d}"
            return out
    return None


def _commit_change(state, row, *, round_no, draft, now, applied, rejected,
                   changed) -> None:
    """提交一条 change；成功记进 applied + changed，失败进 rejected。

    `changed` 是 ``{(entity_id, kind): [new_value, ...]}``——供后续 assert 判
    「同实体同 kind 本轮有 change」并做语义重叠丢弃。

    Claim 单源：`claim_to_entry.enabled()` 时，objective
    change 必须有当前轮 claim 支撑；匹配到 → 新条目落该 claim_id；匹配不到 →
    拒绝（reason=`no_supporting_claim`，不写）。identity/event 不受影响；单源
    关态行为逐字回旧路径。
    """
    c = _change_row(row)
    t = c.get("time")
    if not t:
        t = dict(now or {}) if isinstance(now, dict) else {}
    claim_id = None
    if _claim_single_source_active():
        # 只读预校验拿到 eid/kind/new_value（不写库；失败仍走 apply_change
        # 自己的拒绝路径，错误码保持单源）。
        try:
            probe = _fact_change.validate_change(
                state, subject=c["subject"], old_value=c["old_value"],
                evidence_quote=c["evidence_quote"], cause=c["cause"],
                time=t, round_text=draft, predicate=c["predicate"])
        except Exception:      # noqa: BLE001 - 预校验失败交给 apply_change
            probe = {}
        if probe.get("ok"):
            old = dict(probe.get("old_entry") or {})
            kind = _text(old.get("kind"), 40)
            new_c = _text(c.get("new_value"))
            if kind in OBJECTIVE_KINDS:
                hit = _supporting_claim(
                    state, _text(probe.get("entity_id"), 80), kind, new_c,
                    round_no)
                if not hit:
                    rejected.append({
                        "type": _TYPE_CHANGE, "reason": "no_supporting_claim",
                        "error": "objective 变更无当前轮 claim 支撑（单源）",
                        "subject": _text(c.get("subject")), "row": dict(row)})
                    return
                claim_id = _text(hit.get("claim_id"), 80)
    try:
        res = _fact_change.apply_change(
            state,
            subject=c["subject"], predicate=c["predicate"],
            old_value=c["old_value"], new_value=c["new_value"],
            evidence_quote=c["evidence_quote"], cause=c["cause"],
            time=t, round_text=draft, round_no=round_no,
            claim_id=claim_id, _via_fact_commit=True)
    except Exception as e:      # noqa: BLE001 - 单条失败不阻断（拒绝不写）
        rejected.append({"type": _TYPE_CHANGE, "reason": "apply_error",
                         "error": f"{type(e).__name__}: {e}",
                         "subject": _text(c.get("subject")), "row": dict(row)})
        return
    if not res.get("ok"):
        rejected.append({"type": _TYPE_CHANGE,
                         "reason": _text(res.get("reason"), 60),
                         "error": _text(res.get("error"), 300),
                         "subject": _text(c.get("subject")), "row": dict(row),
                         "candidates": list(res.get("candidates") or [])})
        return
    change = dict(res.get("change") or {})
    eid = _text(change.get("subject_id"), 80)
    kind = _text(change.get("kind"), 40)
    new_value = _text(change.get("new_value"))
    applied_row = {
        "type": _TYPE_CHANGE,
        "entity_id": eid, "kind": kind,
        "subject": _text(change.get("subject")),
        "old_value": _text(change.get("old_value")),
        "new_value": new_value,
        "claim_id": _text(claim_id, 80),
        "change": change,
    }
    if res.get("ledger_error"):
        applied_row["ledger_error"] = _text(res.get("ledger_error"))
    applied.append(applied_row)
    if eid and kind and new_value:
        changed.setdefault((eid, kind), []).append(new_value)


# ============================================================
# assert：客观校验 + 合并 + 追加（拒绝/丢弃不写）
# ============================================================
def _commit_assert(state, row, *, round_no, draft, changed, applied, dropped,
                   rejected, max_asserts, trace=None) -> None:
    """提交一条 assert；按规则 2/3/5 决定丢弃、跳过或追加。"""
    a = _assert_row(row)
    fw = _writeback_module()
    ok, reason = fw.check_fact(a, draft)
    if not ok:
        rejected.append({"type": _TYPE_ASSERT, "reason": reason,
                         "error": "", "subject": _text(a.get("entity")),
                         "row": dict(row)})
        return
    entity = _text(a.get("entity"))
    kind = _text(a.get("kind"))
    content = _text(a.get("content"))
    quote = _text(a.get("quote"))
    claim_id = _text(a.get("claim_id"), 80)
    # 提案可带 entity_id：先做存在校验，命中则直接用（不猜、不解析同名）；
    # 缺失/校验不过 → 回落原 resolve_mention 路径（其他行为不变）。
    eid = ""
    raw_eid = _text(a.get("entity_id"), 80)
    if raw_eid:
        try:
            if state.get_entity(raw_eid) is not None:
                eid = raw_eid
        except Exception:      # noqa: BLE001 - 存在校验失败按未命中
            eid = ""
    if not eid:
        try:
            hit = _entity_model.resolve_mention(state, entity)
        except Exception:      # noqa: BLE001 - 解析失败按未命中（不写）
            hit = None
        eid = _text((hit or {}).get("entity_id"), 80)
    if not eid:
        rejected.append({"type": _TYPE_ASSERT, "reason": "unresolved_entity",
                         "error": "", "subject": entity, "row": dict(row)})
        return
    # 规则 1+2：同实体同 kind 本轮有 change，且 assert 与 change.new_value 重叠
    for new_value in changed.get((eid, kind), ()) or ():
        if overlaps(content, new_value):
            dropped.append({"type": _TYPE_ASSERT, "reason": "change_overlap",
                            "entity_id": eid, "kind": kind,
                            "content": content, "overlap_value": new_value,
                            "row": dict(row)})
            return
    try:
        active = [e for e in _entity_model.list_entries(state, eid,
                                                        active_only=True)
                  if _text(e.get("kind"), 40) == kind]
    except Exception:      # noqa: BLE001 - 只读失败按没有旧条目（仍可写）
        active = []
    # 规则 3：与现有 active 条目同内容（空白 + 句末标点归一）→ 跳过
    if any(_cmp(e.get("content")) == _cmp(content) for e in active):
        dropped.append({"type": _TYPE_ASSERT, "reason": "duplicate",
                        "entity_id": eid, "kind": kind, "content": content,
                        "row": dict(row)})
        return
    # 规则 5 的容量上限（与旧路径同口径）
    if len(applied) - _counts_change_applied(applied) >= max_asserts:
        dropped.append({"type": _TYPE_ASSERT, "reason": "over_limit",
                        "entity_id": eid, "kind": kind, "content": content,
                        "row": dict(row)})
        return
    try:
        # 物品旧条目退役：kind=possession 且主体是 item
        # 实体时，旧 possession 条由 entity_model.add_entry 在**同一次落库**内
        # 按 POSSESSION_RETIRE_ENABLED（缺省开；0 回旧行为）退役——提交器不
        # 复制一份退役逻辑，保持条目唯一写入路径。
        entry = _entity_model.add_entry(
            state, eid, kind, content, quote=quote,
            source=MODULE_NAME, round=round_no, source_type=SOURCE_TYPE,
            claim_id=(claim_id or None), trace=trace)
    except Exception as e:      # noqa: BLE001 - 单条失败只影响该条
        rejected.append({"type": _TYPE_ASSERT,
                         "reason": f"write_error:{type(e).__name__}: {e}",
                         "error": "", "subject": entity, "row": dict(row)})
        return
    applied.append({
        "type": _TYPE_ASSERT,
        "entry_id": _text(entry.get("entry_id")),
        "entity_id": eid, "kind": kind, "content": content,
        "quote": quote, "source_type": SOURCE_TYPE,
        "claim_id": claim_id,
        "story_time": dict(entry.get("story_time") or {}),
        "row": dict(row),
    })


def _counts_change_applied(applied) -> int:
    """已提交的 change 条数（assert 容量上限只数 assert）。"""
    return sum(1 for x in applied if _text(x.get("type")) == _TYPE_CHANGE)


# ============================================================
# relation：AI 判、程序执行（折进只走 entity_model.fold_entry_into）
# ============================================================
def _round_of(state, round_no) -> int:
    """解析本轮轮次（同 commit：取不到按 0；0 会让折进被拒，不写）。"""
    r = round_no
    if r is None:
        try:
            r = int(state.get_round() or 0)
        except Exception:      # noqa: BLE001 - 取不到轮次按 0
            r = 0
    try:
        return int(r or 0)
    except (TypeError, ValueError):
        return 0


def _entry_row(state, entity_id, entry_id) -> dict:
    """按 (entity_id, entry_id) 读一条条目副本；不存在/坏档 → {}（不抛）。"""
    try:
        rows = _entity_model.list_entries(state, _text(entity_id, 80))
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    want = _text(entry_id, 80)
    for row in rows:
        if isinstance(row, dict) and _text(row.get("entry_id"), 80) == want:
            return dict(row)
    return {}


def _entry_active(row) -> bool:
    """条目是否仍有效（与 entity_model 同口径：valid_to<=0 且未被取代）。"""
    row = row if isinstance(row, dict) else {}
    if _text(row.get("superseded_by")):
        return False
    try:
        return int(row.get("valid_to") or 0) <= 0
    except (TypeError, ValueError):
        return True                    # 坏档容错：认不出失效轮次 → 按有效


def _relation_base(row) -> dict:
    """提案 → 报告行的公共字段（只取提案六字段，不采纳任何额外写库字段）。"""
    row = row if isinstance(row, dict) else {}
    try:
        conf = float(row.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    return {"relation": _text(row.get("relation"), 20).lower(),
            "entity_id": _text(row.get("entity_id"), 80),
            "old_entry_id": _text(row.get("old_entry_id"), 80),
            "new_entry_id": _text(row.get("new_entry_id"), 80),
            "evidence": _text(row.get("evidence"), 300),
            "confidence": min(1.0, max(0.0, conf))}


def _relation_counts(report) -> dict:
    """relation 报告计数（逐条原因在 applied/conflicts/unrelated/rejected）。"""
    applied = report.get("applied") or []
    rejected = report.get("rejected") or []

    def _n(seq, val):
        return sum(1 for x in seq if _text(x.get("relation"), 20) == val)

    return {
        "proposals": int(report.get("proposals_n") or 0),
        "applied": len(applied),
        "applied_same": _n(applied, "same"),
        "applied_update": _n(applied, "update"),
        "conflict": len(report.get("conflicts") or []),
        "unrelated": len(report.get("unrelated") or []),
        "rejected": len(rejected),
    }


def apply_relations(state, proposals=None, *, round_no=None) -> dict:
    """执行 relation 提案（**唯一执行面**；条目变动只经 fold_entry_into）。

    · same     → 新条目折进旧条目（`entry_id=新, into_entry_id=旧`）
    · update   → 旧条目折进新条目（`entry_id=旧, into_entry_id=新`）
    · conflict → 记 candidate_conflict 候选，不折叠
    · unrelated → 不动

    只读提案的六字段（relation/entity_id/old_entry_id/new_entry_id/evidence/
    confidence），不采纳任何 AI 给的条目字段（content/quote/entry_id 改写一律
    忽略）；折进哪条由 relation 决定。每对先做客观校验（实体/两条都存在/
    都 active/同 kind/不是同一条），不过 → 该行进 rejected，不猜测、不重试改库。
    关态（`FACT_COMMIT_ENABLED=0`）→ 零动作（`skipped=disabled`）。

    执行序：**先 same 后 update**（再 conflict/unrelated），同 relation 内保提案
    原序。理由：same 只让新条目失效、旧条目仍 active；若同一旧条目还被另一条
    update 折进新条目，先做 same 才能让 update 的源（旧条目）仍 active（反之
    update 已让旧失效 → same 折进目标失效 → 拒）。这是程序对**既定动作**的
    排序，不改判定、不改内容。

    返回报告：`{round, proposals_n, applied[], conflicts[], unrelated[],
    rejected[], counts}`；`applied` 行带 `action/folded_entry_id/kept_entry_id`
    与条目内容副本，`conflicts` 行即 candidate_conflict finding。
    """
    r = _round_of(state, round_no)
    rows = [row for row in (proposals or ()) if isinstance(row, dict)]
    order = {"same": 0, "update": 1, "conflict": 2, "unrelated": 3}
    rows = sorted(rows, key=lambda x: order.get(
        _text(x.get("relation"), 20).lower(), 4))      # sorted 稳定，同 relation 保序
    report = {"round": r, "proposals_n": len(rows), "applied": [],
              "conflicts": [], "unrelated": [], "rejected": [], "skipped": ""}
    if not enabled():
        report["skipped"] = "disabled"
        report["counts"] = _relation_counts(report)
        return report

    for row in rows:
        base = _relation_base(row)
        rel = base["relation"]
        eid = base["entity_id"]
        old_id = base["old_entry_id"]
        new_id = base["new_entry_id"]

        def _reject(reason, error=""):
            report["rejected"].append(dict(base, reason=reason,
                                           error=_text(error, 300)))

        if rel not in RELATIONS:
            _reject("bad_relation")
            continue
        if not eid or not old_id or not new_id:
            _reject("missing_ids")
            continue
        if old_id == new_id:
            _reject("same_entry")
            continue
        old = _entry_row(state, eid, old_id)
        new = _entry_row(state, eid, new_id)
        old_content = _text(old.get("content"), 200)
        new_content = _text(new.get("content"), 200)
        # 条目内容副本只进报告（不改 content/quote）
        base.update({"old_content": old_content, "new_content": new_content,
                     "entry_kind": _text(new.get("kind") or old.get("kind"), 40)})

        if rel == "conflict":
            report["conflicts"].append({
                "kind": CONFLICT_KIND,
                "entity_id": eid,
                "entry_kind": base["entry_kind"],
                "old_entry_id": old_id, "old_content": old_content,
                "new_entry_id": new_id, "new_content": new_content,
                # 新条目已有的 quote /
                # claim_id 原样透传给裁决候选（只读副本，不改条目）；旧报告
                # 没有这两列时由 adjudication 侧从 new_entry 快照兜底。
                "quote": _text(new.get("quote"), 200),
                "claim_id": _text(new.get("claim_id"), 80),
                "predicate": "", "evidence": base["evidence"],
                "confidence": base["confidence"], "round": r,
            })
            continue
        if rel == "unrelated":
            report["unrelated"].append(dict(base, action=_ACTION["unrelated"]))
            continue

        # same / update：先客观校验，再折进（失败只影响该对）
        if not old or not new:
            _reject("entry_missing")
            continue
        if not _entry_active(old) or not _entry_active(new):
            _reject("entry_inactive")
            continue
        if _text(old.get("kind"), 40) != _text(new.get("kind"), 40):
            _reject("kind_mismatch")
            continue
        try:
            if rel == "same":
                res = _entity_model.fold_entry_into(
                    state, eid, entry_id=new_id, into_entry_id=old_id,
                    round=r, source=MODULE_NAME)
            else:
                res = _entity_model.fold_entry_into(
                    state, eid, entry_id=old_id, into_entry_id=new_id,
                    round=r, source=MODULE_NAME)
        except Exception as e:      # noqa: BLE001 - 单对失败只影响该对
            _reject(f"execute_error:{type(e).__name__}", str(e))
            continue
        report["applied"].append(dict(
            base, action=_ACTION[rel],
            folded_entry_id=_text(res.get("folded_entry_id"), 80),
            kept_entry_id=_text(res.get("kept_entry_id"), 80)))

    report["counts"] = _relation_counts(report)
    return report


async def fact_commit_relations_hook(ctx):
    """阶段钩子（pre_persist 2.35）：把 2.3 的 relation 提案同轮应用。

    触发门：`FACT_COMMIT_ENABLED=1` ∧ `FACT_COMPARE_ENABLED=1` ∧ 非 OOC 轮 ∧
    `ctx.relation_proposals` 非空。2.3 只判不写，本钩子在其后执行折进/
    记候选；关态一次判断直接返回（零写入、零 trace）。任何异常只 trace 一条
    warn，不向上抛；单对失败只进报告 rejected。
    """
    if not enabled():
        return
    # 前置：提案只来自 fact_compare；它关着就没有任何提案。
    if not bool(getattr(config, "FACT_COMPARE_ENABLED", False)):
        return
    if getattr(ctx, "is_ooc", False):
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    rows = [row for row in (getattr(ctx, "relation_proposals", None) or ())
            if isinstance(row, dict)]
    if not rows:
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        rep = apply_relations(state, rows, round_no=round_no)
        ctx.relation_commit_report = rep
        c = rep["counts"]
        trace("relations",
              f"round={round_no} 提案 {c['proposals']} → 折叠 {c['applied']}"
              f"（same {c['applied_same']} / update {c['applied_update']}），"
              f"冲突候选 {c['conflict']}，不动 {c['unrelated']}，"
              f"拒绝 {c['rejected']}")
        for a in rep["applied"]:
            trace(a["relation"],
                  f"round={round_no} {a['entity_id']} · {a['entry_kind']}："
                  f"{a['action']}（{a['confidence']:.2f}）")
        for x in rep["conflicts"]:
            trace("candidate_conflict",
                  f"round={round_no} {x['entity_id']} · {x['entry_kind']}："
                  f"旧「{x['old_content'][:40]}」/ 新「{x['new_content'][:40]}」"
                  f"（{x['confidence']:.2f}）")
        for d in rep["rejected"][:3]:
            trace("relation_reject",
                  f"round={round_no} reason={d['reason']} "
                  f"relation={d['relation']} error={d.get('error', '')[:120]}")
    except Exception as e:      # noqa: BLE001 - 应用旁路绝不阻断本轮
        trace("warn", f"round={round_no} relation 应用异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")



# ============================================================
# alias 单写入口（entity_scan 专用；不并入 FACT_KINDS / check_fact）
# ============================================================
def commit_alias(state, entity_id: str, alias: str, quote: str = "",
                 round_no: int = 0, source: str = "") -> dict:
    """写一条 alias 条目：只调 ``entity_model.add_entry('alias')``。

    调用方（``entity_scan._write_alias``）已先做拒绝校验（空/重复/长度/
    上限），这里**不改拒绝语义**、不判别名内容、不截断、不回落；保留与旧
    直写路径相同的 quote / source / round 字段（原样透传）。返回落库后的
    条目副本。

    宪法依据：分工原则（程序只记条目，不判别名是否该有）/
    AI 判断权保留（别名由扫描判定，提交器不猜不补）/
    开关法（是否调用本函数由调用方按 FACT_COMMIT_ENABLED 选，关态零调用）/
    剃刀原理（只包一层既有 add_entry 写口，不新增校验/状态/提示词）。
    """
    return _entity_model.add_entry(
        state, entity_id, "alias", alias,
        quote=str(quote or ""), source=source, round=round_no)


# ============================================================
# 提交入口（唯一写事实表的入口）
# ============================================================
def commit(state, assert_proposals=None, change_proposals=None, *,
           round_no=None, draft="", now=None, max_asserts=None,
           trace=None) -> dict:
    """收提案 → 合并 → 写事实表 → 返回报告（不抛；单条失败只影响该条）。

    参数：
      · `change_proposals`：change 提案（dict 列表；见模块头注输入形态）；
      · `assert_proposals`：assert 提案（dict 列表）；
      · `round_no`：本轮轮次；None → ``state.get_round()``；
      · `draft`：本轮原文（只用于「引文是否原文有据」的客观比对）；
      · `now`：当前故事时间 ``{day, slot}``（change 的 time 缺省时用）；
      · `max_asserts`：本次提交的 assert 容量上限；None → MAX_ASSERTS。
        claim 单源由写回钩子传 ``MAX_FACTS + len(claim_proposals)``，
        使 claim 物化条目不占用写回 identity/event 的 3 条额度。
      · `trace`：可选三参 trace 回调（module, event, detail），透传给
        ``entity_model.add_entry`` 的 Claim Gate（ENFORCE 拒绝时记
        ``claim_gate/claim_gate_blocked``）；缺省 None = 不 trace。

    返回报告：
      ``{round, text_len, proposal_counts, applied, dropped, rejected, counts}``；
      `applied` / `dropped` / `rejected` 逐条带 `type` 与 `reason`（applied 无
      reason）；change 成功行带 fact_change 台账行 `change`，assert 成功行带
      `entry_id` / `story_time`。异常只在单条粒度捕获，本函数不向上抛。

    relation 提案不走本函数：由同相位的 2.35 `fact_commit_relations_hook` 在
    2.3 判定之后调 `apply_relations()`（或 2.35 单独 commit relations——
    2.2 末尾时 2.3 还没判，提案尚不存在）。
    """
    r = _round_of(state, round_no)
    text = str(draft or "")
    applied: list[dict] = []
    dropped: list[dict] = []
    rejected: list[dict] = []
    changed: dict = {}

    change_rows = [row for row in (change_proposals or ())
                   if isinstance(row, dict)]
    assert_rows = [row for row in (assert_proposals or ())
                   if isinstance(row, dict)]
    try:
        assert_limit = (MAX_ASSERTS if max_asserts is None
                        else max(1, int(max_asserts)))
    except (TypeError, ValueError):
        assert_limit = MAX_ASSERTS

    # 先 change（新值先落库，后续 assert 的重复/重叠判据才完整）
    for row in change_rows:
        _commit_change(state, row, round_no=r, draft=text, now=now,
                       applied=applied, rejected=rejected, changed=changed)
    for row in assert_rows:
        _commit_assert(state, row, round_no=r, draft=text, changed=changed,
                       applied=applied, dropped=dropped, rejected=rejected,
                       max_asserts=assert_limit, trace=trace)

    report = {
        "round": r,
        "text_len": len(text),
        "proposal_counts": {"change": len(change_rows),
                            "assert": len(assert_rows)},
        "applied": applied,
        "dropped": dropped,
        "rejected": rejected,
    }
    report["counts"] = _counts(applied, dropped, rejected)
    return report
