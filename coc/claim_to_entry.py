# -*- coding: utf-8 -*-
"""Claim 单源：claim → entry 物化提案
==========================================================================

定位
----
把 `coc/entity_claim.py` 已经抽好、解析好、分类好的 **objective claim**
（possession / location / relation）转成 `ctx.claim_assert_proposals`：

    entity_claim（pre_persist 2.1，唯一 claim 抽取面）
        → **claim_to_entry（2.12，只产 assert 提案，不写库）**
        → fact_commit.commit（2.2 末尾，事实表唯一写入口）
        → entity_model.add_entry（条目唯一写入面，落 claim_id）

本模块**全文件零 `add_entry` / `supersede_entry` / `create_entity` 调用**——
硬约束「claim_to_entry 不得直连 add_entry；必须走 fact_commit」。

物化口径
----------------------
只物化：

· objective：`attribute in (possession, location, relation)`；`status` 不进
  entry（本引擎 ENTRY_KINDS 无 status；status claim 只留在 claim 报告）；
· **asserted**：`modality` 缺省按 asserted；reported/uncertain/negated/
  hypothetical 只进报告层（reason=`modality_<模态>`）——entity_claim 已把
  它们分流到 `report["report_claims"]`，本模块再按字段防御性过滤一次，
  防旧报告/伪造行把传闻送进事实表；
· class=`new`：supported 已有同值 active 条目、conflict 有旧值（候选冲突，
  不覆盖）、unsupported 的值/主体落不到实体——三者都只分析、不写；
· quote 逐字：claim 报告已校验 quote 是 KP 终稿连续子串；本模块再按空口
  归一复核一次（证据面单源）；
· subject/value 可解析：subject 必须是已登记 pc/npc/item 且**名字能解析回
  同一实体**；location 值必须是 place、possession 值必须是 item、relation
  值必须是任一已登记实体（复用 claim 报告的 `value_entity_id`，不重猜）；
· 非重复：同实体同 kind 已有 active 条目（内容同值或 claim 值落在条目里）
  → 不写；同轮同 (subject, kind, value_entity_id) 重复 claim → 只留第一条；
· 物化 `content` = claim 的 `value_text`（**程序不生成叙事、不改写值**——
  分工原则：AI 给值，程序只搬运；subject 由 entity_id 表达）。

宪法依据
--------------------------------------------------
· 分工原则：AI 判「这句话里的 objective 事实是什么、值是什么、引哪句原文、
  属于哪个已登记实体」；程序只判**客观是否**（class=新 / 值实体类型对 /
  引文在原文 / 名字解析回同一实体 / 是否已有重复 active 条目）。不生成叙事、
  不改写 content、不判这条事实真假。
· AI 判断权保留：解析不到 / 校验不过 → 该条不写，不猜、不补、不替 AI
  选值；conflict 只留在 claim 报告，本模块不覆盖旧条目。
· 盲 AI 原则：本模块不接触 KP 提示、不注册工具、不注入描述；报告只落
  state/trace（内部面）。
· 有序度：坏档/旧轮/单条异常 → 只影响该条或本轮提案，不抛、不阻断本轮。
· 剃刀原理：不新增抽取调用（复用 entity_claim 的报告）、不新增字段到
  entity/placement/clock、不改提示词/事件链/槽位；只多一个提案模块与一个
  可选 entry 字段 `claim_id`。
· 开关法：`config.CLAIM_TO_ENTRY_ENABLED` 缺省 0；且要求
  `FACT_WRITEBACK_ENABLED=1 ∧ FACT_COMMIT_ENABLED=1 ∧
  FACT_WRITEBACK_OBJECTIVE=0`（提交调用点 + 唯一写入口 + objective 已停用）。
  任一不满足 → 钩子一次判断直接返回：零读取、零写入、零 trace。

接缝
----
经 `coc/default_services.build_stage_hooks()` 注册为 `pre_persist` 2.12：

    …entity_scan 2.0 → entity_claim 2.1 → placement_guard 2.1 →
    **claim_to_entry 2.12** → location_authority 2.15 →
    location_sync 2.2 / fact_writeback 2.2（合并提案并提交）→ …

2.12 在 2.2 之前：提案必须先于提交点存在；2.15 只读 entity_claim 报告，不受
本模块影响。fact_writeback 2.2 读 `ctx.claim_assert_proposals`，与写回自己的
identity/event 提案合并后**一次** `fact_commit.commit`。

数据落点
--------
`state.typed_data.claim_to_entry`（扩展类型，首次写入 register_type）：

    {"last": {round, claim_report_round, claims_n, objective_claims,
              new_objective, proposed, proposals[], dropped[], counts{}},
     "rounds": [近 KEEP_ROUNDS 轮同形报告，追加序]}

`proposals[]` 是轻量副本（claim_id/entity_id/kind/value/value_entity_id），
供审计对账；`dropped[]` 带 reason（status_not_entry / class_supported /
class_conflict / class_unsupported / duplicate_active / subject_* / value_* /
quote_* 等），是「拒绝路径可见」的报告面。本模块不写条目、不碰实体。
"""
from __future__ import annotations

import re

import config  # noqa: E402  （开关运行时读——测试可 patch）
from coc import entity_claim as _entity_claim  # noqa: E402  （claim 报告单源）
from coc import entity_model as _entity_model  # noqa: E402  （只读解析/查重）
from coc import fact_writeback as _fact_writeback  # noqa: E402  （引文有据单源）

MODULE_NAME = "claim_to_entry"
STATE_TYPE = "claim_to_entry"
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
KEEP_ROUNDS = 20

# 只物化 objective 三类；status 不进 entry（只留 claim 报告）。
OBJECTIVE_KINDS = ("possession", "location", "relation")
STATUS_KIND = "status"
SUBJECT_TYPES = ("pc", "npc", "item")
# 值实体类型（同 entity_claim.resolve_value_entity；relation 任意已登记实体）。
VALUE_ENTITY_TYPES = {"location": ("place",), "possession": ("item",)}

_SPACE_RE = re.compile(r"\s+")


def _text(value, limit: int = 0) -> str:
    s = str(value if value is not None else "").strip()
    return s[:limit] if limit and limit > 0 else s


def _norm(value) -> str:
    """空白归一（只用于「同值/重复」客观比对，不改字）。"""
    return _SPACE_RE.sub("", _text(value))


def enabled() -> bool:
    """Claim 单源是否生效（开关 + 三个前置；缺一即 False）。

    · `CLAIM_TO_ENTRY_ENABLED=1`：开关（缺省 0）；
    · `FACT_WRITEBACK_ENABLED=1`：提交调用点在写回 2.2 末尾（没有它提案无
      人提交）；
    · `FACT_COMMIT_ENABLED=1`：事实表唯一写入口（本模块自己不写库）；
    · `FACT_WRITEBACK_OBJECTIVE=0`：objective 抽取已停用（否则同一 objective
      可能被写回与 claim 各写一次 = 双写）。
    """
    if not bool(getattr(config, "CLAIM_TO_ENTRY_ENABLED", False)):
        return False
    if not bool(getattr(config, "FACT_WRITEBACK_ENABLED", False)):
        return False
    if not bool(getattr(config, "FACT_COMMIT_ENABLED", False)):
        return False
    if bool(getattr(config, "FACT_WRITEBACK_OBJECTIVE", True)):
        return False
    return True


# ============================================================
# 报告（本模块唯一写入面；不碰 entity_entry）
# ============================================================
def _ensure_type(state) -> None:
    state.register_type(
        STATE_TYPE, version=1,
        description="Claim 单源物化提案报告（last/rounds；只读审计）")


def _save_report(state, report: dict) -> None:
    _ensure_type(state)
    rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    rounds = [r for r in rounds if isinstance(r, dict)]
    rounds.append(report)
    state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                   rounds[-KEEP_ROUNDS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, source=MODULE_NAME)


def last_report(state) -> dict:
    """读最近一轮 claim_to_entry 报告；无/坏档 → {}（不抛）。"""
    try:
        raw = state.get_data(STATE_TYPE, REPORT_LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return raw if isinstance(raw, dict) else {}


# ============================================================
# 提案构造（纯读 + 报告；无条目写入）
# ============================================================
def _claim_id(claim: dict, round_no: int, index: int) -> str:
    """claim 编号：报告侧 `claim_id` 优先；缺失时按轮/序号补一个稳定编号。"""
    cid = _text((claim or {}).get("claim_id"), 80)
    return cid or _entity_claim.claim_id_for(round_no, index)


def _subject_name(state, claim: dict, subject_id: str) -> str:
    """claim 主体的可解析名字：报告字段优先，其次实体表规范名（只读）。"""
    name = _text(claim.get("entity_name"))
    if name:
        return name
    ent = state.get_entity(subject_id) if subject_id else None
    core = ((ent or {}).get("data") or {}).get("core") or {}
    return _text(core.get("name"))


def _value_type_ok(state, value_entity_id: str, kind: str) -> tuple[bool, str]:
    """值实体是否已登记且类型符合 kind（location→place / possession→item）。"""
    ent = state.get_entity(value_entity_id) if value_entity_id else None
    if not isinstance(ent, dict):
        return False, "value_entity_missing"
    want = VALUE_ENTITY_TYPES.get(kind)
    if want and _text(ent.get("type")) not in want:
        return False, "value_entity_type_invalid"
    return True, ""


def _active_duplicate(state, subject_id: str, kind: str, value_text: str,
                      claim: dict) -> bool:
    """同实体同 kind 已有 active 条目与本 claim 同值/同值实体 → 视为重复。"""
    try:
        rows = [r for r in _entity_model.list_entries(
            state, subject_id, active_only=True)
            if _text(r.get("kind")) == kind]
    except Exception:      # noqa: BLE001 - 只读失败按无旧条目（仍可写）
        return False
    want = _norm(value_text)
    for row in rows:
        if want and _norm(row.get("content")) == want:
            return True
        try:
            if _entity_claim.claim_entry_matches(claim, row):
                return True
        except Exception:      # noqa: BLE001 - 坏档行跳过
            continue
    return False


def _report_base(round_no: int) -> dict:
    return {
        "round": int(round_no or 0), "claim_report_round": 0,
        "claim_report_error": "", "claims_n": 0,
        "objective_claims": 0, "new_objective": 0, "proposed": 0,
        "proposals": [], "dropped": [], "claim_ids": [], "error": "",
        "counts": {},
    }


def _counts(report: dict) -> dict:
    """按 dropped reason / kind / class 汇总（只报告，不改判决）。"""
    dropped = [d for d in (report.get("dropped") or []) if isinstance(d, dict)]
    reasons: dict[str, int] = {}
    for d in dropped:
        r = _text(d.get("reason"), 60)
        reasons[r] = reasons.get(r, 0) + 1
    return {
        "claims": int(report.get("claims_n") or 0),
        "objective": int(report.get("objective_claims") or 0),
        "new_objective": int(report.get("new_objective") or 0),
        "proposed": int(report.get("proposed") or 0),
        "dropped": len(dropped),
        "reasons": reasons,
    }


def build_claim_proposals(state, round_no: int = 0, draft="",
                          trace=None) -> tuple[list[dict], dict]:
    """读 entity_claim.last → 过滤/校验 → (assert 提案, 报告)。

    提案只含 `type=assert` + entity(可解析名字) + kind + content(=value_text)
    + quote + claim_id + 只读溯源字段；**不写条目**。任何单条异常只影响该条。
    """
    r = int(round_no or 0)
    draft_text = str(draft or "")
    report = _report_base(r)
    proposals: list[dict] = []
    seen: set[tuple] = set()
    seen_ids: set[str] = set()

    def _drop(claim, cid, reason, detail=""):
        report["dropped"].append({
            "claim_id": cid, "entity_id": _text(claim.get("entity_id"), 80),
            "attribute": _text(claim.get("attribute"), 40),
            "class": _text(claim.get("class"), 20),
            "value": _text(claim.get("value_text"), 120),
            "reason": reason, "detail": _text(detail, 120)})

    try:
        rep = _entity_claim.last_report(state)
    except Exception as e:      # noqa: BLE001 - 只读防呆
        rep = {}
        report["error"] = f"read_claim_report:{type(e).__name__}"
    if not isinstance(rep, dict) or not rep:
        report["error"] = report["error"] or "no_claim_report"
        report["counts"] = _counts(report)
        return proposals, report

    report["claim_report_round"] = int(rep.get("round") or 0)
    report["claim_report_error"] = _text(rep.get("error"), 200)
    if r > 0 and report["claim_report_round"] > 0 \
            and report["claim_report_round"] != r:
        report["error"] = "stale_claim_report"
        report["counts"] = _counts(report)
        return proposals, report
    claims = rep.get("claims")
    if not isinstance(claims, list):
        report["error"] = "claim_report_invalid"
        report["counts"] = _counts(report)
        return proposals, report
    claims = [c for c in claims if isinstance(c, dict)]
    report["claims_n"] = len(claims)

    for idx, claim in enumerate(claims, start=1):
        cid = _claim_id(claim, r, idx)
        attr = _text(claim.get("attribute")).lower()
        cls = _text(claim.get("class")).lower()
        # 只有 asserted 可物化。entity_claim 已把
        # 非 asserted 分流到 report_claims；这里是字段级防御（旧报告/伪造行）。
        modality = _text(claim.get("modality")
                         or _entity_claim.MODALITY_ASSERTED).lower()
        try:
            if modality != _entity_claim.MODALITY_ASSERTED:
                _drop(claim, cid, f"modality_{modality}")
                continue
            if attr == STATUS_KIND:
                _drop(claim, cid, "status_not_entry")
                continue
            if attr not in OBJECTIVE_KINDS:
                _drop(claim, cid, "not_objective")
                continue
            report["objective_claims"] += 1
            if cls != "new":
                _drop(claim, cid, f"class_{cls or 'missing'}")
                continue
            report["new_objective"] += 1

            sid = _text(claim.get("subject_id") or claim.get("entity_id"), 80)
            if not sid:
                _drop(claim, cid, "subject_unresolved")
                continue
            ent = state.get_entity(sid)
            if not isinstance(ent, dict):
                _drop(claim, cid, "subject_missing")
                continue
            if _text(ent.get("type")) not in SUBJECT_TYPES:
                _drop(claim, cid, "subject_type_invalid",
                      _text(ent.get("type")))
                continue

            name = _subject_name(state, claim, sid)
            if not name:
                _drop(claim, cid, "subject_name_missing")
                continue
            try:
                hit = _entity_model.resolve_mention(state, name)
            except Exception:      # noqa: BLE001 - 解析失败按未命中
                hit = None
            if not hit or _text(hit.get("entity_id")) != sid:
                _drop(claim, cid, "subject_resolve_mismatch", name)
                continue

            vid = _text(claim.get("value_entity_id"), 80)
            if not vid:
                _drop(claim, cid, "value_unresolved")
                continue
            ok, why = _value_type_ok(state, vid, attr)
            if not ok:
                _drop(claim, cid, why, vid)
                continue

            value_text = _text(claim.get("value_text"))
            if not value_text:
                _drop(claim, cid, "value_empty")
                continue
            quote = _text(claim.get("quote"))
            if not quote:
                _drop(claim, cid, "quote_empty")
                continue
            if not _fact_writeback.quote_is_grounded(quote, draft_text):
                _drop(claim, cid, "quote_not_grounded")
                continue
            if _active_duplicate(state, sid, attr, value_text, claim):
                _drop(claim, cid, "duplicate_active")
                continue
            key = (sid, attr, vid)
            if key in seen:
                _drop(claim, cid, "duplicate_claim")
                continue
            if cid in seen_ids:
                _drop(claim, cid, "claim_id_duplicate")
                continue
            seen.add(key)
            seen_ids.add(cid)
            proposals.append({
                "type": "assert",
                "entity": name,
                "kind": attr,
                "content": value_text,
                "quote": quote,
                "claim_id": cid,
                # 只读溯源（fact_commit 报告 applied.row 会原样留副本）
                "claim_subject_id": sid,
                "claim_value_entity_id": vid,
                "claim_class": cls,
                "claim_round": r,
            })
        except Exception as e:      # noqa: BLE001 - 单条失败只影响该条
            _drop(claim, cid, f"error:{type(e).__name__}")

    report["proposed"] = len(proposals)
    report["proposals"] = [{
        "claim_id": p["claim_id"], "entity_id": p["claim_subject_id"],
        "kind": p["kind"], "value": p["content"],
        "value_entity_id": p["claim_value_entity_id"]} for p in proposals]
    report["claim_ids"] = [p["claim_id"] for p in proposals]
    report["counts"] = _counts(report)
    if trace is not None:
        try:
            trace("proposals",
                  f"round={r} claims {report['claims_n']} → objective "
                  f"{report['objective_claims']} / new "
                  f"{report['new_objective']} → 提案 {report['proposed']}，"
                  f"过滤 {report['counts']['dropped']}")
            for d in report["dropped"][:5]:
                trace("claim_drop",
                      f"round={r} reason={d['reason']} "
                      f"kind={d['attribute']} class={d['class']} "
                      f"value={d['value'][:40]}")
        except Exception:      # noqa: BLE001 - trace 面失败不影响提案
            pass
    return proposals, report


# ============================================================
# 接线：pre_persist 2.12（entity_claim 2.1 之后、fact_writeback 2.2 之前）
# ============================================================
async def claim_to_entry_hook(ctx):
    """阶段钩子：claim 报告 → `ctx.claim_assert_proposals`（不写条目）。

    触发门：`enabled()` ∧ 非 OOC 轮 ∧ 正文非空且非 // 场外回应 ∧ round>0。
    关态一次判断直接返回——零读取、零写入、零 trace（开关法）。
    只读 `ctx.round_text`（KP 终稿）与 entity_claim 报告；任何失败只 trace 一条
    warn，不向上抛。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False):
        return
    draft = str(getattr(ctx, "round_text", "") or "")
    if not draft.strip() or draft.lstrip().startswith("//"):
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)
    if round_no <= 0:
        return

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        proposals, report = build_claim_proposals(
            state, round_no, draft, trace=trace)
        ctx.claim_assert_proposals = proposals
        ctx.claim_to_entry_report = report
    except Exception as e:      # noqa: BLE001 - 提案旁路绝不阻断本轮
        trace("warn", f"round={round_no} claim 物化提案异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")
        return
    try:
        _save_report(state, report)
    except Exception as e:      # noqa: BLE001 - 报告落盘失败不影响提案
        trace("warn", f"round={round_no} claim_to_entry 报告落盘失败"
                      f"（{type(e).__name__}: {e}）")
