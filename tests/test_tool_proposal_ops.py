# -*- coding: utf-8 -*-
"""工具两阶段 P1.5：set_data / append_event 契约测试
=================================================================

设计：``docs/TOOL-TWO-PHASE.md`` P1 / P1.5 状态

覆盖（仅契约，不迁移生产工具）
------------------------------
O01 提案期隔离：builder.set_data / append_event 只进 ops，StateStore 快照不变；
O02 读己写：作用域 get_data 先看未拒绝提案 set_data，再回落已提交基线；
O03 提交落地：set_data / append_event 按 ops 顺序调用 StateStore 公开写口，
    回执 writes/evidence/temp_to_real 保持；
O04 临时 ID：set_data 值 / append_event 目标中的 tmp: 在提交时解析为真实 ID；
O05 回滚：生成期回滚与提交后 restore 回滚均不留下 data/events；
O06 幂等：同键同内容只写一次复用原回执；同键异内容 idempotency_conflict；
O07 证据保持：缺证据 / 终稿陈旧拒绝；终稿重解析 active 锚点入回执；
O08 owner 审计：提交沿用原 writer，set_data 记 probe_mod、append_event 记其名下；
O09 开关法：缺省/0 时 two_phase_enabled() 与既有路径不变；
O10 静态断言：只调 StateStore 公开写口，不碰私有字典。

运行：``python -X utf8 -B tests/test_tool_proposal_ops.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做客观校验与原子提交，不判叙事；
· AI 判断权保留：提案不预判、不接管；证据失效只拒绝提案，不改写正文；
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态既有路径不变；
· 剃刀/唯一写口：复用 StateStore 公开写口与 snapshot/restore，不新增第二套事务层。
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


def brief(value, limit: int = 300) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def make_store() -> StateStore:
    store = StateStore()
    store.register_type("probe_notes", version=1, description="P1.5 测试扩展类型")
    store.create_entity("pc", {"core": {"name": "林远", "hp": 10}},
                        source="test")
    store.set_round(1)
    return store


def make_scope(store: StateStore, *, sid: str = "s-ops",
               round_no: int = 1) -> tool_proposal.ProposalScope:
    return tool_proposal.ProposalScope(session_id=sid, round_no=round_no,
                                       state=store)


def make_builder(scope: tool_proposal.ProposalScope, *, draft: str,
                 tool: str = "probe__ops", writer: str = "",
                 call_seq: int = 1, args: dict | None = None,
                 key: str = "") -> tool_proposal.ProposalBuilder:
    return tool_proposal.ProposalBuilder(
        scope, tool=tool, writer=writer, call_seq=call_seq,
        args=args or {"case": "ops"}, draft_text=draft,
        idempotency_key_value=key)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


# ============================================================
# O01/O02 提案期隔离 + 读己写
# ============================================================
def test_proposal_not_persisted_and_read_own_write() -> None:
    print("-- O01/O02 提案期隔离 + 读己写 --")
    store = make_store()
    store.set_data("probe_notes", "base", "已提交", source="test")
    before = snap(store)
    scope = make_scope(store, sid="s1")
    draft = "你翻开笔记，看到一行字。"
    b = make_builder(scope, draft=draft, args={"case": "isolation"})
    b.set_data("probe_notes", "note", {"text": "第一版"})
    b.set_data("probe_notes", "note", {"text": "第二版"})
    b.append_event("林远", "笔记", "翻看", "看到一行字")
    b.add_evidence("你翻开笔记")
    after = snap(store)
    check("O01 set_data/append_event 提案期不落盘（StateStore 快照不变）",
          before == after, brief({"before": before[:120], "after": after[:120]}))
    check("O01 已提交 typed_data 未被提案覆盖",
          store.get_data("probe_notes", "note") is None
          and store.get_data("probe_notes", "base") == "已提交")
    check("O01 事件日志未被提案追加",
          store.get_events() == [], brief(store.get_events()))
    p = b.build()
    check("O01 ops 按调用顺序进入提案（只进账本）",
          [op["op"] for op in p.ops]
          == ["set_data", "set_data", "append_event"]
          and p.status == "proposed",
          brief(p.public()))
    check("O02 读己写：作用域 get_data 读到提案最新 set_data",
          b.get_data("probe_notes", "note") == {"text": "第二版"},
          brief(b.get_data("probe_notes", "note")))
    check("O02 读己写：未提案 key 回落已提交基线",
          b.get_data("probe_notes", "base") == "已提交"
          and b.get_data("probe_notes", "missing", "缺省") == "缺省",
          brief([b.get_data("probe_notes", "base"),
                 b.get_data("probe_notes", "missing", "缺省")]))
    check("O02 读己写只在作用域可见（其他作用域/已提交看不到）",
          make_scope(store, sid="s2").get_data("probe_notes", "note") is None
          and store.get_data("probe_notes", "note") is None)


# ============================================================
# O03/O04 提交落地 + 临时 ID 解析
# ============================================================
def test_commit_applies_ops_and_resolves_temp_ids() -> None:
    print("-- O03/O04 提交落地 + 临时 ID 解析 --")
    store = make_store()
    scope = make_scope(store, sid="s2")
    draft = "你遇见阿青，记下她的名字。"
    b = make_builder(scope, draft=draft, args={"case": "commit"})
    tid = b.create_entity("npc", {"core": {"name": "阿青"}})
    b.set_data("probe_notes", "latest", {"ref": tid, "order": 1})
    b.set_data("probe_notes", "latest", {"ref": tid, "order": 2})
    b.append_event("林远", tid, "记下名字", "阿青")
    b.add_evidence("你遇见阿青")
    p = b.build()
    scope.add_proposal(p)
    pre_data = store.get_data("probe_notes", "latest")
    pre_events = store.get_events()
    report = tool_proposal.commit_round(scope, draft)
    receipt = report.committed[0] if report.committed else None
    check("O03 提交成功并生成回执",
          report.rolled_back is False and report.error == ""
          and receipt is not None and len(report.committed) == 1,
          brief(report.public()))
    check("O03 提交前提案期不落盘（无 typed_data / 无事件）",
          pre_data is None and pre_events == [],
          brief({"data": pre_data, "events": pre_events}))
    if receipt is None:
        check("O03 回执缺失（后续断言不可达）", False, brief(report.public()))
        return
    real = receipt.temp_to_real.get(tid, "")
    check("O04 提交时临时 ID 解析为真实 ID",
          bool(real) and real.startswith("npc_"),
          brief(receipt.public()))
    check("O03 ops 按顺序应用（create→set_data×2→append_event）",
          [w.get("op") for w in receipt.writes]
          == ["create_entity", "set_data", "set_data", "append_event"],
          brief(receipt.writes))
    check("O03 set_data 按顺序落库（后写覆盖前写）",
          store.get_data("probe_notes", "latest")
          == {"ref": real, "order": 2},
          brief(store.get_data("probe_notes", "latest")))
    events = store.get_events()
    check("O04 append_event 落地且目标 tmp: 解析为真实 ID",
          len(events) == 1 and events[0].get("actor") == "林远"
          and events[0].get("target") == real
          and events[0].get("action") == "记下名字"
          and events[0].get("detail") == "阿青"
          and events[0].get("round") == 1,
          brief(events))
    final_rev_id = hashlib.sha256(draft.encode("utf-8")).hexdigest()
    check("O03 回执保留 writer/actor/tool 与证据",
          receipt.writer == "engine" and receipt.actor == "engine"
          and receipt.tool == "probe__ops"
          and len(receipt.evidence) >= 1
          and receipt.evidence[0].get("status") == "active"
          and receipt.evidence[0].get("revision_id") == final_rev_id
          and receipt.idempotency_key == p.idempotency_key,
          brief(receipt.public()))
    check("O04 临时 ID 不进入已提交状态",
          tid not in json.dumps(store.snapshot(), ensure_ascii=False,
                                default=str),
          repr(tid))


# ============================================================
# O05 回滚不落地
# ============================================================
def test_rollback_does_not_persist() -> None:
    print("-- O05 回滚（生成期 / 提交后 restore） --")
    store = make_store()
    before = snap(store)
    scope = make_scope(store, sid="s3")
    draft = "你翻开笔记。"
    b = make_builder(scope, draft=draft, args={"case": "rollback"})
    b.set_data("probe_notes", "k", {"v": 1})
    b.append_event("林远", "笔记", "翻看", "")
    b.add_evidence("你翻开笔记")
    scope.add_proposal(b.build())
    rep = tool_proposal.rollback_scope(scope, restore=True)
    check("O05 生成期回滚：提案 expired、状态不变",
          rep is not None and rep.rolled_back is True
          and scope.status == "rolled_back"
          and all(p.status == "expired" for p in scope.proposals)
          and before == snap(store),
          brief(rep.public() if rep else None))
    check("O05 生成期回滚后 typed_data/events 为空",
          store.get_data("probe_notes", "k") is None
          and store.get_events() == [])
    check("O05 重复回滚幂等（返回原报告）",
          tool_proposal.rollback_scope(scope, restore=True) is rep)

    # 提交后回滚（如存档失败）：restore 快照、清空回执
    store2 = make_store()
    before2 = snap(store2)
    scope2 = make_scope(store2, sid="s4")
    b2 = make_builder(scope2, draft=draft, args={"case": "rollback2"})
    b2.set_data("probe_notes", "k", {"v": 2})
    b2.append_event("林远", "笔记", "翻看", "")
    b2.add_evidence("你翻开笔记")
    scope2.add_proposal(b2.build())
    rep_commit = tool_proposal.commit_round(scope2, draft)
    check("O05 前置：提交后 data/events 已落地",
          rep_commit.rolled_back is False
          and store2.get_data("probe_notes", "k") == {"v": 2}
          and len(store2.get_events()) == 1,
          brief(rep_commit.public()))
    rep_rb = tool_proposal.rollback_scope(scope2, restore=True)
    check("O05 提交后 restore 回滚：data/events 回到提交前、回执清空",
          rep_rb is not None and rep_rb.rolled_back is True
          and rep_rb.error == "rolled_back_after_commit"
          and before2 == snap(store2)
          and scope2.receipts == {}
          and scope2.status == "rolled_back",
          brief(rep_rb.public() if rep_rb else None))
    check("O05 提交后重复回滚幂等（返回原报告，无二次操作）",
          tool_proposal.rollback_scope(scope2, restore=True) is rep_rb
          and before2 == snap(store2))


# ============================================================
# O06 幂等
# ============================================================
def test_idempotency_new_ops() -> None:
    print("-- O06 幂等（同键同内容 / 同键异内容 / 重复提交） --")
    store = make_store()
    scope = make_scope(store, sid="s5")
    draft = "你记下这一笔。"
    b = make_builder(scope, draft=draft, args={"case": "idem"}, key="ops-key")
    b.set_data("probe_notes", "k", {"v": 1})
    b.append_event("林远", "笔记", "记下", "")
    b.add_evidence("你记下这一笔")
    p1 = b.build()
    scope.add_proposal(p1)
    p2 = copy.deepcopy(p1)
    p2.proposal_id = "proposal_ops_dup_same"
    p2.status = "proposed"
    p2.receipt = None
    scope.proposals.append(p2)
    rep = tool_proposal.commit_round(scope, draft)
    check("O06 同键同内容：只写一次、复用原回执",
          rep.rolled_back is False and len(rep.committed) == 1
          and p1.status == "committed" and p2.status == "committed"
          and p1.receipt is not None and p2.receipt is not None
          and p1.receipt.receipt_id == p2.receipt.receipt_id
          and store.get_data("probe_notes", "k") == {"v": 1}
          and len(store.get_events()) == 1,
          brief(rep.public()))
    rid = rep.committed[0].receipt_id if rep.committed else ""
    rep_again = tool_proposal.commit_round(scope, draft)
    check("O06 重复提交同作用域返回原回执、不二次写入",
          rep_again is rep and rep_again.committed[0].receipt_id == rid
          and len(store.get_events()) == 1,
          brief(rep_again.public()))

    # 同键异内容 → idempotency_conflict，不写入
    store2 = make_store()
    scope2 = make_scope(store2, sid="s6")
    b1 = make_builder(scope2, draft=draft, args={"case": "conflict"},
                      key="ops-conflict-key")
    b1.set_data("probe_notes", "k", {"v": 1})
    b1.add_evidence("你记下这一笔")
    p1b = b1.build()
    scope2.add_proposal(p1b)
    b2 = make_builder(scope2, draft=draft, args={"case": "conflict"},
                      key="ops-conflict-key")
    b2.set_data("probe_notes", "k", {"v": 2})
    b2.add_evidence("你记下这一笔")
    p2b = b2.build()
    p2b.proposal_id = "proposal_ops_dup_conflict"
    scope2.add_proposal(p2b)
    rep2 = tool_proposal.commit_round(scope2, draft)
    check("O06 同键异内容：idempotency_conflict，不写入",
          rep2.rolled_back is False and len(rep2.committed) == 1
          and any(r["proposal_id"] == p2b.proposal_id
                  and r["reason"] == "idempotency_conflict"
                  for r in rep2.rejected)
          and store2.get_data("probe_notes", "k") == {"v": 1}
          and store2.get_events() == [],
          brief(rep2.public()))


# ============================================================
# O07 证据保持
# ============================================================
def test_evidence_preserved() -> None:
    print("-- O07 证据（缺失 / 陈旧 / 终稿重解析） --")
    # 无证据 → evidence_missing
    store = make_store()
    scope = make_scope(store, sid="s7")
    draft = "你看到桌上有一张便条。"
    b = make_builder(scope, draft=draft, args={"case": "no-ev"})
    b.set_data("probe_notes", "k", "v")
    b.append_event("林远", "便条", "注意", "")
    scope.add_proposal(b.build())
    rep = tool_proposal.commit_round(scope, draft)
    check("O07 新写口无证据 → evidence_missing，不写入",
          rep.rolled_back is False and len(rep.committed) == 0
          and any(r["reason"] == "evidence_missing" for r in rep.rejected)
          and store.get_data("probe_notes", "k") is None
          and store.get_events() == [],
          brief(rep.public()))

    # 终稿引文消失 → evidence_stale
    store2 = make_store()
    scope2 = make_scope(store2, sid="s8")
    b2 = make_builder(scope2, draft="你看到便条。", args={"case": "stale"})
    b2.set_data("probe_notes", "k", "v")
    b2.append_event("林远", "便条", "注意", "")
    b2.add_evidence("便条")
    scope2.add_proposal(b2.build())
    rep2 = tool_proposal.commit_round(scope2, "你看到桌上空无一物。")
    check("O07 终稿引文消失 → evidence_stale，不写入且不改写正文",
          len(rep2.committed) == 0
          and any(r["reason"] == "evidence_stale" for r in rep2.rejected)
          and store2.get_data("probe_notes", "k") is None
          and store2.get_events() == [],
          brief(rep2.public()))

    # 引文仍在终稿但位置变化 → 重解析 active 锚点入回执
    store3 = make_store()
    scope3 = make_scope(store3, sid="s9")
    b3 = make_builder(scope3, draft="桌上有便条。", args={"case": "reparse"})
    b3.set_data("probe_notes", "k", "v")
    b3.append_event("林远", "便条", "注意", "")
    b3.add_evidence("便条")
    p3 = b3.build()
    scope3.add_proposal(p3)
    final3 = "后来你把桌上那张便条收好了。"
    rep3 = tool_proposal.commit_round(scope3, final3)
    receipt3 = rep3.committed[0] if rep3.committed else None
    final_rev_id = hashlib.sha256(final3.encode("utf-8")).hexdigest()
    resolved = receipt3.evidence if receipt3 else []
    check("O07 引文仍在终稿 → 重解析 active 锚点入回执",
          rep3.rolled_back is False and receipt3 is not None
          and len(resolved) == 1
          and resolved[0].get("status") == "active"
          and resolved[0].get("revision_id") == final_rev_id
          and final3[resolved[0]["span"][0]:resolved[0]["span"][1]] == "便条"
          and any(a.status == "stale" for a in p3.evidence)
          and store3.get_data("probe_notes", "k") == "v"
          and len(store3.get_events()) == 1,
          brief({"receipt": receipt3.public() if receipt3 else None,
                 "raw": [a.public() for a in p3.evidence]}))


# ============================================================
# O08 owner 审计
# ============================================================
def test_owner_audit_and_writer_attribution() -> None:
    print("-- O08 owner 审计：提交写入沿用原 writer --")
    old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
    old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
    state_access.reset_owner_registry()
    try:
        config.STATE_OWNER_AUDIT = True
        config.STATE_OWNER_ENFORCE = False
        store = make_store()
        state_access.register_module_writes(
            "probe_mod", ("probe_notes", "event_log"))
        state_access.take_owner_audit()
        scope = make_scope(store, sid="sown")
        draft = "你遇见阿青。"
        b = make_builder(scope, draft=draft, args={"case": "owner"},
                         writer="probe_mod")
        b.set_data("probe_notes", "k", "v")
        b.append_event("林远", "阿青", "遇见", "")
        b.add_evidence("你遇见阿青")
        p = b.build()
        scope.add_proposal(p)
        rep = tool_proposal.commit_round(scope, draft)
        recs = state_access.take_owner_audit()
        set_recs = [r for r in recs
                    if r.get("state_type") == "probe_notes"]
        evt_recs = [r for r in recs if r.get("op") == "append_event"]
        check("O08 回执 actor/writer 记原 writer（probe_mod）",
              rep.rolled_back is False and len(rep.committed) == 1
              and p.writer == "probe_mod"
              and rep.committed[0].writer == "probe_mod"
              and rep.committed[0].actor == "probe_mod"
              and rep.committed[0].tool == "probe__ops",
              brief(rep.committed[0].public() if rep.committed else rep.public()))
        check("O08 set_data 审计记在 probe_mod 名下（非 engine）",
              len(set_recs) >= 1
              and all(r.get("writer") == "probe_mod"
                      and r.get("violation") is False for r in set_recs)
              and any(r.get("owner") == "probe_mod" for r in set_recs),
              brief(set_recs))
        check("O08 append_event 审计记在 probe_mod 名下（event_log）",
              len(evt_recs) >= 1
              and all(r.get("writer") == "probe_mod"
                      and r.get("violation") is False
                      and r.get("state_type") == "event_log"
                      for r in evt_recs),
              brief(evt_recs))
    finally:
        config.STATE_OWNER_AUDIT = old_audit
        config.STATE_OWNER_ENFORCE = old_enforce
        state_access.reset_owner_registry()


# ============================================================
# O09 开关法
# ============================================================
def test_switch_zero_unchanged() -> None:
    print("-- O09 开关法：缺省/0 既有路径不变 --")
    old = os.environ.get("TOOL_TWO_PHASE_ENABLED")
    try:
        os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
        check("O09 缺省 two_phase_enabled()=False",
              tool_proposal.two_phase_enabled() is False)
        check("O09 config.TOOL_TWO_PHASE_ENABLED 缺省 False",
              bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)
        os.environ["TOOL_TWO_PHASE_ENABLED"] = "0"
        check("O09 显式 0：two_phase_enabled()=False 且无活动 builder",
              tool_proposal.two_phase_enabled() is False
              and tool_proposal.current_builder() is None
              and tool_proposal.current_scope() is None)
    finally:
        if old is None:
            os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
        else:
            os.environ["TOOL_TWO_PHASE_ENABLED"] = old
    check("O09 本次测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)


# ============================================================
# O10 静态断言
# ============================================================
def test_static_public_ports() -> None:
    print("-- O10 静态断言：公开写口 / 不碰私有字典 --")
    tp = (ROOT / "engine" / "tool_proposal.py").read_text(encoding="utf-8")
    check("O10 ProposalBuilder 提供 set_data / append_event 写口",
          "def set_data(" in tp and "def append_event(" in tp)
    check("O10 _apply_ops 支持两种 op 且只走 StateStore 公开口",
          '"set_data"' in tp and '"append_event"' in tp
          and "state.set_data(" in tp and "state.append_event(" in tp
          and "_typed_data" not in tp and "_events" not in tp)
    check("O10 不 import coc / 不读实例 config",
          "import coc" not in tp and "from coc" not in tp
          and "import config" not in tp)


def main() -> int:
    print("工具两阶段 P1.5（set_data / append_event）：")
    test_proposal_not_persisted_and_read_own_write()
    test_commit_applies_ops_and_resolves_temp_ids()
    test_rollback_does_not_persist()
    test_idempotency_new_ops()
    test_evidence_preserved()
    test_owner_audit_and_writer_attribution()
    test_switch_zero_unchanged()
    test_static_public_ports()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
