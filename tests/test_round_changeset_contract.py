# -*- coding: utf-8 -*-
"""Phase 2 轮级事务内核纯契约测试
================================================

审计必须项 M1-M4：方案 A = 扩展 ``engine/tool_proposal.py`` 的
``ProposalScope`` / ``commit_round`` 为唯一轮级事务内核；不接业务 schema。

覆盖（纯契约，不接 time/HP/线索/实体）
--------------------------------------
C01 source→authority 映射 + user_input 抬升 fact 拒绝（构造期 + 提交期）；
C02 多事件合并：同合并键同内容去重，只提交胜者一次；
C03 双 Source 合并键：fact_proposal 优先于 proposal，attribution 保留双来源；
C04 同 authority 内容冲突拒绝并留痕，不阻断其他合并键；
C05 pending 生命周期：显式 pending / no_writer / report.pending 保留原因；
C06 读己写视图：committed 基线 + 本轮已受理提案叠加，validator 只读该视图；
C07 提交前零写入 + 未提交读视图不写 StateStore；
C08 原子失败恢复快照 + 重试成功；
C09 同轮幂等：同键同内容只写一次、同键异内容拒绝；
C10 开关缺省不变（TOOL_TWO_PHASE_ENABLED 仍 0）。

运行：``python -X utf8 -B tests/test_round_changeset_contract.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做客观校验（authority / 引文 / 合并键 / 幂等）与原子提交，
  不判叙事；
· AI 判断权保留：提案不预判、不接管；冲突只拒绝留痕，不改写正文；
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，不迁移业务 schema；
· 有序度：冲突/无 writer 只影响相关提案，不半应用、不阻断本轮正文；
· 剃刀/唯一写口：复用既有 ProposalScope / commit_round / snapshot / restore，
  不新建平行事务层。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
# 缺省 0：先清环境再导入 config（与独立进程回归一致）
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import state_access  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 360) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def make_store() -> tuple[StateStore, str]:
    store = StateStore()
    # 纯契约测试的占位 writer（STATE_OWNER_ENFORCE 缺省开，需显式登记写面）
    state_access.register_module_writes(
        "probe_writer", ("probe_round", "event_log"))
    store.register_type("probe_round", version=1,
                        description="Phase2 轮级事务内核契约测试类型")
    pc = store.create_entity("pc", {"core": {"name": "林远", "hp": 10}},
                             source="test")
    store.set_data("probe_round", "base", {"v": "committed"}, source="test")
    store.set_round(1)
    return store, pc


def make_scope(store: StateStore, *, sid: str = "s-phase2",
               round_no: int = 1) -> tool_proposal.ProposalScope:
    return tool_proposal.ProposalScope(session_id=sid, round_no=round_no,
                                       state=store)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def anchor_for(draft: str, quote: str) -> tool_proposal.EvidenceAnchor:
    revision_id = hashlib.sha256(draft.encode("utf-8")).hexdigest()
    idx = draft.find(quote)
    span = [idx, idx + len(quote)] if idx >= 0 else None
    return tool_proposal.EvidenceAnchor(
        revision_id=revision_id, quote=quote, span=span, status="active",
        raw_quote=quote, raw_span=span, raw_revision_id=revision_id)


def set_op(key: str = "k", value=None) -> dict:
    return {"op": "set_data", "type": "probe_round", "key": key,
            "value": copy.deepcopy(value)}


def event_op(action: str = "事件") -> dict:
    return {"op": "append_event", "actor": "甲", "target": "乙",
            "action": action, "detail": ""}


def make_proposal(scope: tool_proposal.ProposalScope, *, tool: str = "probe__event",
                  ops=None, draft: str = "正文。", quote: str = "正文",
                  source_kind: str = "kp_output", writer: str = "probe_writer",
                  event_type: str = "probe.event", merge_key=None,
                  attributions=None, status: str = "proposed", key: str = "",
                  args: dict | None = None, pending_reason: str = "",
                  deps=None) -> tool_proposal.ToolProposal:
    proposal = tool_proposal.ToolProposal(
        tool=tool,
        args=copy.deepcopy(args if isinstance(args, dict) else
                           {"event": event_type or tool}),
        session_id=scope.session_id,
        round_no=scope.round_no,
        writer=writer,
        ops=copy.deepcopy(list(ops or [])),
        evidence=[anchor_for(draft, quote)] if quote else [],
        deps=list(deps or []),
        source_kind=source_kind,
        event_type=event_type,
        merge_key=merge_key,
        attributions=copy.deepcopy(list(attributions or [])),
        status=status,
        idempotency_key=key,
        pending_reason=pending_reason,
    )
    return proposal


def report_entry(entries: list[dict], proposal_id: str) -> dict:
    return next((e for e in entries
                 if str(e.get("proposal_id") or "") == str(proposal_id)), {})


# ============================================================
# C01 source→authority 映射 + 抬升拒绝
# ============================================================
def test_source_authority_and_elevation_rejection() -> None:
    print("-- C01 source→authority 映射 + user_input 不可抬升 fact --")
    mapping = {
        "user_input": "proposal",
        "kp_output": "fact_proposal",
        "tool_result": "program_result",
        "status_projection": "read_only",
        "control": "read_only",
    }
    resolved = {}
    for source_kind in mapping:
        p = tool_proposal.ToolProposal(tool="probe__meta",
                                       source_kind=source_kind)
        resolved[source_kind] = p.authority
    check("C01 source→authority 由来源合同唯一决定",
          resolved == mapping, brief(resolved))
    check("C01 缺省新字段保持旧工具提案行为（source/authority 空）",
          tool_proposal.ToolProposal(tool="probe__legacy").authority == ""
          and tool_proposal.ToolProposal(tool="probe__legacy").source_kind == "")
    check("C01 status 支持显式 pending / accepted",
          tool_proposal.ToolProposal(tool="p", status="pending").status
          == "pending"
          and tool_proposal.ToolProposal(tool="a", status="accepted").status
          == "accepted")

    raised = ""
    try:
        tool_proposal.ToolProposal(
            tool="probe__elevate", source_kind="user_input",
            authority="fact_proposal")
    except ValueError as exc:
        raised = str(exc)
    check("C01 构造期拒绝 user_input→fact_proposal 抬升",
          "authority_elevation_denied" in raised, raised)

    store, _pc = make_store()
    before = snap(store)
    scope = make_scope(store, sid="s-elevate")
    p = make_proposal(
        scope, ops=[set_op("elevated", "bad")], source_kind="user_input",
        event_type="pc.interaction", writer="probe_writer",
        draft="我走向门口。", quote="我走向门口", key="elevate-1")
    # 模拟绕过构造器直接变异对象（提交口仍须运行时复核）
    p.authority = "fact_proposal"
    scope.add_proposal(p)
    rep = tool_proposal.commit_round(scope, "我走向门口。")
    entry = report_entry(rep.rejected, p.proposal_id)
    check("C01 提交期复核拒绝变异抬升并留痕、无写入",
          rep.rolled_back is False and len(rep.committed) == 0
          and entry.get("reason") == "authority_elevation_denied"
          and p.status == "rejected"
          and snap(store) == before
          and store.get_data("probe_round", "elevated") is None,
          brief({"report": rep.public(), "p": p.public()}))

    store2, _pc2 = make_store()
    before2 = snap(store2)
    scope2 = make_scope(store2, sid="s-readonly")
    p2 = make_proposal(
        scope2, ops=[set_op("ro", "bad")],
        source_kind="status_projection", event_type="status.projection",
        writer="probe_writer", key="readonly-1")
    scope2.add_proposal(p2)
    rep2 = tool_proposal.commit_round(scope2, "正文。")
    entry2 = report_entry(rep2.rejected, p2.proposal_id)
    check("C01 read_only 来源不得写入（拒绝留痕、零写入）",
          rep2.rolled_back is False and len(rep2.committed) == 0
          and entry2.get("reason") == "authority_denied"
          and snap(store2) == before2
          and store2.get_data("probe_round", "ro") is None,
          brief({"report": rep2.public(), "p": p2.public()}))


# ============================================================
# C02 多事件合并：同合并键同内容去重
# ============================================================
def test_multi_event_merge_dedup() -> None:
    print("-- C02 多事件合并：同键同内容去重、只提交胜者一次 --")
    store, _pc = make_store()
    scope = make_scope(store, sid="s-merge")
    draft = "你听见钟声响起。"
    merge_key = (1, "world", "bell")
    p1 = make_proposal(
        scope, ops=[event_op("钟声")], draft=draft, quote="钟声",
        event_type="world.event", merge_key=merge_key, key="merge-a")
    p2 = make_proposal(
        scope, ops=[event_op("钟声")], draft=draft, quote="钟声",
        event_type="world.event", merge_key=merge_key, key="merge-b")
    scope.add_proposal(p1)
    scope.add_proposal(p2)
    before = snap(store)
    check("C02 登记两个同键同内容事件后提交前零写入",
          snap(store) == before and len(scope.proposals) == 2,
          brief([p.public() for p in scope.proposals]))
    rep = tool_proposal.commit_round(scope, draft)
    merged_entry = report_entry(rep.merged, p2.proposal_id)
    check("C02 多事件合并为一个提交：只提交胜者一次",
          rep.rolled_back is False and len(rep.committed) == 1
          and rep.committed[0].proposal_id == p1.proposal_id
          and p1.status == "committed" and p2.status == "merged"
          and p2.receipt is not None
          and p1.receipt is not None
          and p2.receipt.receipt_id == p1.receipt.receipt_id
          and merged_entry.get("reason") == "merge_duplicate"
          and merged_entry.get("into") == p1.proposal_id,
          brief({"report": rep.public(), "p1": p1.public(),
                 "p2": p2.public()}))
    events = store.get_events()
    check("C02 合并后只落库一次（事件日志 1 条）",
          len(events) == 1 and events[0].get("action") == "钟声",
          brief(events))
    check("C02 胜者 attribution 保留两个提案来源（不丢来源）",
          len(p1.attributions) >= 2
          and {a.get("proposal_id") for a in p1.attributions}
          >= {p1.proposal_id, p2.proposal_id},
          brief(p1.attributions))


# ============================================================
# C03 双 Source 合并键 + fact 优先 + attribution
# ============================================================
def test_dual_source_fact_priority_and_attribution() -> None:
    print("-- C03 双 Source 合并键：fact_proposal 优先 + attribution 保留 --")
    store, _pc = make_store()
    scope = make_scope(store, sid="s-dual")
    draft = "你向门口走去，随后你来到了门口。"
    merge_key = (1, "location", "pc")

    user_prop = make_proposal(
        scope, tool="probe__user_input",
        ops=[set_op("dest", "user_input")], draft=draft,
        quote="你向门口走去", source_kind="user_input",
        event_type="pc.interaction", merge_key=merge_key,
        attributions=[{"source_kind": "user_input",
                       "position": "player_input",
                       "quote": "你向门口走去"}],
        key="dual-user")
    kp_fact = make_proposal(
        scope, tool="probe__kp_output",
        ops=[set_op("dest", "fact")], draft=draft,
        quote="随后你来到了门口", source_kind="kp_output",
        event_type="location.trajectory", merge_key=merge_key,
        attributions=[{"source_kind": "kp_output",
                       "position": "kp_narrative",
                       "quote": "随后你来到了门口"}],
        key="dual-kp")
    # 故意先加入低 authority 提案，证明裁决不靠加入/提交顺序
    scope.add_proposal(user_prop)
    scope.add_proposal(kp_fact)
    before = snap(store)
    rep = tool_proposal.commit_round(scope, draft)
    receipt = rep.committed[0] if rep.committed else None
    merged_entry = report_entry(rep.merged, user_prop.proposal_id)
    sources = {a.get("source_kind") for a in (receipt.attributions
                                              if receipt else [])}
    check("C03 fact_proposal 胜出、proposal 被吸收（不写低权限内容）",
          rep.rolled_back is False and len(rep.committed) == 1
          and receipt is not None and receipt.authority == "fact_proposal"
          and receipt.source_kind == "kp_output"
          and user_prop.status == "merged" and kp_fact.status == "committed"
          and merged_entry.get("reason") == "merge_overridden"
          and merged_entry.get("into") == kp_fact.proposal_id
          and store.get_data("probe_round", "dest") == "fact"
          and before != snap(store),
          brief({"report": rep.public(), "receipt": receipt.public()
                 if receipt else None}))
    check("C03 胜者 attribution 与回执保留双 Source",
          sources == {"user_input", "kp_output"}
          and {a.get("source_kind") for a in kp_fact.attributions}
          == {"user_input", "kp_output"}
          and {a.get("authority") for a in kp_fact.attributions}
          == {"proposal", "fact_proposal"},
          brief({"receipt": receipt.attributions if receipt else None,
                 "winner": kp_fact.attributions}))
    check("C03 只应用胜者 ops（被吸收者的写入不落库）",
          [w.get("op") for w in (receipt.writes if receipt else [])]
          == ["set_data"]
          and store.get_data("probe_round", "dest") == "fact",
          brief(receipt.writes if receipt else None))


# ============================================================
# C04 同 authority 内容冲突拒绝
# ============================================================
def test_same_authority_conflict_rejected() -> None:
    print("-- C04 同 authority 内容冲突拒绝并留痕 --")
    store, _pc = make_store()
    scope = make_scope(store, sid="s-conflict")
    draft = "钟声响起，桌上放着一封信。"
    merge_key = (1, "world", "conflict")
    p1 = make_proposal(
        scope, ops=[set_op("conflict", 1)], draft=draft,
        quote="钟声响起", event_type="world.event",
        merge_key=merge_key, key="conflict-a")
    p2 = make_proposal(
        scope, ops=[set_op("conflict", 2)], draft=draft,
        quote="桌上放着一封信", event_type="world.event",
        merge_key=merge_key, key="conflict-b")
    other = make_proposal(
        scope, ops=[set_op("other", "ok")], draft=draft,
        quote="桌上放着一封信", event_type="world.event",
        merge_key=(1, "world", "other"), key="conflict-other")
    for p in (p1, p2, other):
        scope.add_proposal(p)
    before = snap(store)
    rep = tool_proposal.commit_round(scope, draft)
    e1 = report_entry(rep.rejected, p1.proposal_id)
    e2 = report_entry(rep.rejected, p2.proposal_id)
    check("C04 同 authority 冲突整组拒绝 merge_conflict、零写入",
          rep.rolled_back is False
          and e1.get("reason") == "merge_conflict"
          and e2.get("reason") == "merge_conflict"
          and p1.status == "rejected" and p2.status == "rejected"
          and store.get_data("probe_round", "conflict") is None
          and before != snap(store),
          brief({"report": rep.public(), "e1": e1, "e2": e2}))
    check("C04 冲突不阻断其他合并键（无依赖提案仍提交）",
          len(rep.committed) == 1
          and rep.committed[0].proposal_id == other.proposal_id
          and store.get_data("probe_round", "other") == "ok"
          and other.status == "committed",
          brief({"report": rep.public(), "other": other.public()}))


# ============================================================
# C05 pending 生命周期 + RoundCommitReport.pending
# ============================================================
def test_pending_lifecycle_and_report() -> None:
    print("-- C05 pending 生命周期（显式 / no_writer / 报告原因） --")
    store, _pc = make_store()
    scope = make_scope(store, sid="s-pending")
    draft = "时间悄悄流逝。"
    explicit = make_proposal(
        scope, ops=[set_op("pending_key", "bad")], draft=draft,
        quote="时间悄悄流逝", event_type="world.time",
        status="pending", pending_reason="awaiting_writer",
        key="pending-explicit")
    no_writer = make_proposal(
        scope, ops=[set_op("no_writer", "bad")], draft=draft,
        quote="时间悄悄流逝", event_type="world.time",
        writer="", key="pending-no-writer")
    marked = make_proposal(
        scope, ops=[set_op("marked", "bad")], draft=draft,
        quote="时间悄悄流逝", event_type="world.time",
        key="pending-marked")
    ok = make_proposal(
        scope, ops=[set_op("ok", "yes")], draft=draft,
        quote="时间悄悄流逝", event_type="world.other", key="pending-ok")
    for p in (explicit, no_writer, marked, ok):
        scope.add_proposal(p)
    scope.mark_pending(marked, "manual_hold")
    view = scope.read_view()
    before = snap(store)
    rep = tool_proposal.commit_round(scope, draft)
    pend = rep.public().get("pending", [])
    e_explicit = report_entry(pend, explicit.proposal_id)
    e_no_writer = report_entry(pend, no_writer.proposal_id)
    e_marked = report_entry(pend, marked.proposal_id)
    check("C05 显式 pending / no_writer / 手工 pending 均不应用并进入报告",
          rep.rolled_back is False and len(rep.committed) == 1
          and rep.committed[0].proposal_id == ok.proposal_id
          and explicit.status == "pending" and no_writer.status == "pending"
          and marked.status == "pending"
          and e_explicit.get("reason") == "awaiting_writer"
          and e_no_writer.get("reason") == "no_writer"
          and e_marked.get("reason") == "manual_hold"
          and scope.pending_proposals()
          and len(pend) == 3,
          brief({"report": rep.public(), "pending": pend}))
    check("C05 pending 不写 StateStore、不阻断其他已受理提案",
          store.get_data("probe_round", "pending_key") is None
          and store.get_data("probe_round", "no_writer") is None
          and store.get_data("probe_round", "marked") is None
          and store.get_data("probe_round", "ok") == "yes"
          and before != snap(store),
          brief({"pending_key": store.get_data("probe_round",
                                               "pending_key"),
                 "ok": store.get_data("probe_round", "ok")}))
    check("C05 pending 不进入读己写视图（未受理不叠加）",
          view.get_data("probe_round", "pending_key") is None
          and view.get_data("probe_round", "ok") == "yes",
          brief(view.overlay_proposal_ids()))


# ============================================================
# C06 读己写视图 + validator 只读该视图
# ============================================================
def test_read_own_write_view_and_validator() -> None:
    print("-- C06 读己写视图（committed + 本轮已受理叠加）+ validator 契约 --")
    store, _pc = make_store()
    scope = make_scope(store, sid="s-view")
    draft = "你把笔记翻到新的一页。"
    accepted = make_proposal(
        scope, ops=[set_op("base", {"v": "overlay"})], draft=draft,
        quote="你把笔记翻到新的一页", event_type="probe.event",
        key="view-accepted")
    pending = make_proposal(
        scope, ops=[set_op("pending_only", "hidden")], draft=draft,
        quote="你把笔记翻到新的一页", event_type="probe.event",
        status="pending", pending_reason="no_writer", key="view-pending")
    scope.add_proposal(accepted)
    scope.add_proposal(pending)
    before = snap(store)
    view = scope.read_view()
    check("C06 视图叠加本轮已受理提案（读己写），不写 committed",
          view.get_data("probe_round", "base") == {"v": "overlay"}
          and view.get_data("probe_round", "missing", "缺省") == "缺省"
          and view.get_data("probe_round", "pending_only") is None
          and snap(store) == before,
          brief({"view_base": view.get_data("probe_round", "base"),
                 "store_base": store.get_data("probe_round", "base")}))
    check("C06 视图只暴露读方法（无 StateStore / 无写口）",
          not hasattr(view, "state")
          and not hasattr(view, "set_data")
          and not hasattr(view, "update_entity")
          and not hasattr(view, "snapshot_restore"),
          brief(sorted(view.__dataclass_fields__)))
    baseline = view.committed_snapshot()
    check("C06 视图 committed_snapshot 仍是已提交基线（未被叠加污染）",
          baseline.get("typed_data", {}).get("probe_round", {})
          .get("base") == {"v": "committed"}
          and snap(store) == before,
          brief(baseline.get("typed_data", {}).get("probe_round", {})))

    seen: list[dict] = []

    def validator(proposal, v):
        seen.append({
            "proposal_id": proposal.proposal_id,
            "base": v.get_data("probe_round", "base"),
            "pending": v.get_data("probe_round", "pending_only"),
            "has_state": hasattr(v, "state"),
        })
        return (True, "")

    rep = tool_proposal.commit_round(scope, draft, validator=validator)
    check("C06 validator 只拿到读视图并读到 committed+叠加",
          rep.rolled_back is False and len(rep.committed) == 1
          and len(seen) == 1
          and seen[0]["proposal_id"] == accepted.proposal_id
          and seen[0]["base"] == {"v": "overlay"}
          and seen[0]["pending"] is None
          and seen[0]["has_state"] is False
          and store.get_data("probe_round", "base") == {"v": "overlay"},
          brief({"seen": seen, "report": rep.public()}))

    store2, _pc2 = make_store()
    scope2 = make_scope(store2, sid="s-validator-deny")
    before2 = snap(store2)
    p2 = make_proposal(
        scope2, ops=[set_op("base", {"v": "rejected"})], draft=draft,
        quote="你把笔记翻到新的一页", event_type="probe.event",
        key="view-deny")
    scope2.add_proposal(p2)

    def deny_validator(proposal, v):
        return (False, "validator_denied")

    rep2 = tool_proposal.commit_round(scope2, draft,
                                      validator=deny_validator)
    entry = report_entry(rep2.rejected, p2.proposal_id)
    check("C06 validator 拒绝走运行时拒绝并留痕、零写入",
          rep2.rolled_back is False and len(rep2.committed) == 0
          and entry.get("reason") == "validator_denied"
          and p2.status == "rejected"
          and snap(store2) == before2,
          brief({"report": rep2.public(), "p": p2.public()}))


# ============================================================
# C07 提交前零写入 + 未提交读视图不写 state
# ============================================================
def test_pre_commit_zero_write_and_uncommitted_view() -> None:
    print("-- C07 提交前零写入 / 未提交读视图不写 StateStore --")
    store, _pc = make_store()
    before = snap(store)
    scope = make_scope(store, sid="s-zero")
    draft = "你看到桌上有封信。"
    p1 = make_proposal(
        scope, ops=[set_op("zero", "not-yet"), event_op("未提交")],
        draft=draft, quote="你看到桌上有封信", event_type="probe.event",
        key="zero-1")
    p2 = make_proposal(
        scope, ops=[set_op("zero_pending", "hidden")], draft=draft,
        quote="你看到桌上有封信", event_type="probe.event",
        status="pending", pending_reason="no_writer", key="zero-2")
    scope.add_proposal(p1)
    scope.add_proposal(p2)
    view = scope.read_view()
    _ = (view.get_data("probe_round", "zero"),
         view.get_data("probe_round", "base"),
         view.get_entity("missing"), view.find_entity_by_name("无人"),
         view.list_entities(only_world=False), view.get_tags("missing"),
         view.committed_snapshot(), scope.committed_snapshot())
    check("C07 提案登记 + 读视图读取均不写 StateStore（快照不变）",
          snap(store) == before
          and store.get_data("probe_round", "zero") is None
          and store.get_data("probe_round", "zero_pending") is None
          and store.get_events() == [],
          brief({"base": store.get_data("probe_round", "base"),
                 "events": store.get_events()}))
    check("C07 未提交视图可见已受理、不可见 pending 且 statuses 未提交",
          view.get_data("probe_round", "zero") == "not-yet"
          and view.get_data("probe_round", "zero_pending") is None
          and p1.status == "proposed" and p2.status == "pending"
          and p1.receipt is None and p2.receipt is None,
          brief({"p1": p1.public(), "p2": p2.public()}))
    rep = tool_proposal.commit_round(scope, draft)
    check("C07 仅在 commit_round 后写 StateStore",
          rep.rolled_back is False and len(rep.committed) == 1
          and store.get_data("probe_round", "zero") == "not-yet"
          and len(store.get_events()) == 1
          and store.get_data("probe_round", "zero_pending") is None,
          brief(rep.public()))


# ============================================================
# C08 原子失败恢复快照 + 重试
# ============================================================
def test_atomic_failure_restore_and_retry() -> None:
    print("-- C08 原子失败恢复快照 + 同作用域重试 --")
    store, _pc = make_store()
    scope = make_scope(store, sid="s-atomic")
    draft = "你写下第一行，又写下第二行。"
    p1 = make_proposal(
        scope, ops=[set_op("a", "first")], draft=draft,
        quote="你写下第一行", event_type="probe.event", key="atomic-a")
    p2 = make_proposal(
        scope, ops=[set_op("b", "second")], draft=draft,
        quote="又写下第二行", event_type="probe.event", key="atomic-b")
    scope.add_proposal(p1)
    scope.add_proposal(p2)
    before = snap(store)

    def bad_persist():
        raise RuntimeError("disk_full")

    failed = tool_proposal.commit_round(scope, draft, persist=bad_persist)
    check("C08 提交失败：恢复快照、清空回执、提案状态回退、作用域 open",
          failed.rolled_back is True
          and "RuntimeError: disk_full" in failed.error
          and len(failed.committed) == 0
          and snap(store) == before
          and store.get_data("probe_round", "a") is None
          and store.get_data("probe_round", "b") is None
          and scope.receipts == {}
          and scope.status == "open"
          and p1.status == "proposed" and p2.status == "proposed"
          and p1.receipt is None and p2.receipt is None,
          brief({"report": failed.public(), "p1": p1.status,
                 "p2": p2.status}))

    retry = tool_proposal.commit_round(scope, draft)
    check("C08 同作用域重试成功且只写一次",
          retry.rolled_back is False and len(retry.committed) == 2
          and store.get_data("probe_round", "a") == "first"
          and store.get_data("probe_round", "b") == "second"
          and scope.status == "committed"
          and p1.status == "committed" and p2.status == "committed",
          brief(retry.public()))
    after = snap(store)
    again = tool_proposal.commit_round(scope, draft)
    check("C08 重试成功后重复提交返回原报告、不二次写入",
          again is retry and snap(store) == after,
          brief(again.public()))


# ============================================================
# C09 同轮幂等
# ============================================================
def test_same_round_idempotency() -> None:
    print("-- C09 同轮幂等（同键同内容 / 同键异内容） --")
    store, _pc = make_store()
    scope = make_scope(store, sid="s-idem")
    draft = "你记下这一笔。"
    p1 = make_proposal(
        scope, ops=[event_op("记下")], draft=draft, quote="你记下这一笔",
        event_type="probe.event", key="round-key")
    p2 = make_proposal(
        scope, ops=[event_op("记下")], draft=draft, quote="你记下这一笔",
        event_type="probe.event", key="round-key")
    scope.add_proposal(p1)
    scope.add_proposal(p2)
    before = snap(store)
    rep = tool_proposal.commit_round(scope, draft)
    check("C09 同键同内容只写一次并复用同一回执",
          rep.rolled_back is False and len(rep.committed) == 1
          and p1.status == "committed" and p2.status == "committed"
          and p1.receipt is not None and p2.receipt is not None
          and p1.receipt.receipt_id == p2.receipt.receipt_id
          and len(store.get_events()) == 1
          and before != snap(store),
          brief({"report": rep.public(), "p1": p1.public(),
                 "p2": p2.public()}))
    after = snap(store)
    again = tool_proposal.commit_round(scope, draft)
    check("C09 重复提交同作用域返回原报告、不二次写入",
          again is rep and len(store.get_events()) == 1
          and snap(store) == after,
          brief(again.public()))

    store2, _pc2 = make_store()
    scope2 = make_scope(store2, sid="s-idem-conflict")
    p3 = make_proposal(
        scope2, ops=[event_op("甲")], draft=draft, quote="你记下这一笔",
        event_type="probe.event", key="round-conflict-key")
    p4 = make_proposal(
        scope2, ops=[event_op("乙")], draft=draft, quote="你记下这一笔",
        event_type="probe.event", key="round-conflict-key")
    scope2.add_proposal(p3)
    scope2.add_proposal(p4)
    before2 = snap(store2)
    rep2 = tool_proposal.commit_round(scope2, draft)
    entry = report_entry(rep2.rejected, p4.proposal_id)
    check("C09 同键异内容拒绝 idempotency_conflict、不写入第二份",
          rep2.rolled_back is False and len(rep2.committed) == 1
          and entry.get("reason") == "idempotency_conflict"
          and p4.status == "rejected"
          and len(store2.get_events()) == 1
          and before2 != snap(store2),
          brief({"report": rep2.public(), "p4": p4.public()}))


# ============================================================
# C10 开关缺省不变
# ============================================================
def test_switch_default_unchanged() -> None:
    print("-- C10 开关法：TOOL_TWO_PHASE_ENABLED 缺省仍 0 --")
    check("C10 缺省 two_phase_enabled()=False",
          tool_proposal.two_phase_enabled() is False)
    check("C10 config.TOOL_TWO_PHASE_ENABLED 缺省 False",
          bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)
    check("C10 环境未残留 TOOL_TWO_PHASE_ENABLED",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)


def main() -> int:
    print("Phase 2 轮级事务内核纯契约（tool_proposal 扩展）：")
    test_source_authority_and_elevation_rejection()
    test_multi_event_merge_dedup()
    test_dual_source_fact_priority_and_attribution()
    test_same_authority_conflict_rejected()
    test_pending_lifecycle_and_report()
    test_read_own_write_view_and_validator()
    test_pre_commit_zero_write_and_uncommitted_view()
    test_atomic_failure_restore_and_retry()
    test_same_round_idempotency()
    test_switch_default_unchanged()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
