# -*- coding: utf-8 -*-
"""HP 切片两阶段迁移：trunk__change_hp 验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``

覆盖
----
H01 开关 0 / 开关 1 无作用域：旧直接路径逐字兼容（resource_change →
    event_apply → rules.set_hp、HP差异/世界事件/claim/outbox/标记/返回形状
    不变；无作用域/无提交报告；声明仍为 proposal）；schema 不扩充（盲 AI）。
H02 开关 1：提案期不落盘；ops=apply_event(change_hp, enqueue=True)→
    append_event(HP变动)；证据=叙事引文+system_record；S6 提交落 HP（经
    rules.set_hp）+ claim + outbox + HP变动事件；回执/event_id/owner 正确。
H03 回滚：生成期回滚不落盘；提交后 restore 回滚恢复 HP/claim/outbox/事件；
    事件 apply 失败按提案失败整体回滚、可重试；提交段透传 rules+enqueue。
H04 读己写：同作用域连续两次 change_hp 读到前序 HP（hp_before/hp_after 与
    HP变动事件 detail 顺延）；pending claim 判重（同 evidence 第二次
    duplicate_injury、零写入、不产第二提案）。
H05 system_record：草稿为空仅 system_record 可提交；草稿非空保留叙事引文；
    终稿改写使叙事锚点 stale 时 system_record 仍有效。
H06 owner 审计：trunk 工具无模块 owner → engine；提交写入记 engine 名下。
H07 错误语义：无角色 / 缺 delta 或 severity / 缺 evidence / evidence 非原文 /
    已入账重复伤 / rules 通道缺失（apply_event_rules_missing）；拒绝不产
    提案、不写；与开关 0 旧路径原文一致。
H08 静态断言：apply_event 可选 enqueue、op 保存、通道与提交段透传 rules+
    enqueue；trunk__change_hp 声明 proposal；builder 分支只经 builder；
    无 builder 旧路径保留；不改其他事件/工具；schema 不改；开关缺省 0。

运行：``python -X utf8 -B tests/test_change_hp_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只判客观数值/证据/判重并做原子提交，
  不预判伤情真假、不替 AI 写叙事；
· 唯一写口：HP 仍只经 rules.set_hp；claim/outbox 仍由 event_apply 同事务写；
· 有序度：拒绝不产提案、不半写；提交失败整批快照回滚可重试；
· 剃刀 / 盲 AI：复用既有 builder.apply_event/append_event，工具名/参数
  schema/结果形状不变。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from coc import event_apply, event_outbox, trunk_tools  # noqa: E402
from coc.trunk_tools import register_trunk_tools  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "trunk__change_hp"
HINT = "HP归0即昏迷濒死，请据此叙事。"
RESULT_KEYS = {"hp_before", "hp_after", "hp_max", "hint"}
DRAFT = "怪物的爪子划伤了你，鲜血直流。"
EVIDENCE = "怪物的爪子划伤了你"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 400) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


@contextmanager
def env_switch(value: str | None):
    old = os.environ.get("TOOL_TWO_PHASE_ENABLED")
    if value is None:
        os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
    else:
        os.environ["TOOL_TWO_PHASE_ENABLED"] = str(value)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
        else:
            os.environ["TOOL_TWO_PHASE_ENABLED"] = old


class FakeRules:
    """假规则引擎：只实现 set_hp 写者口并记录调用（HP 唯一写者）。"""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.hp: list[tuple[str, int]] = []

    def set_hp(self, pc_entity: dict, new_hp: int) -> None:
        self.hp.append((pc_entity["id"], int(new_hp)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"hp": int(new_hp)}},
                                 source="fake_rules")


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(*, hp: int = 10, hp_max: int = 12,
               with_pc: bool = True):
    """最小物理基线：PC（hp/hp_max 为整数）；HP 事件不需要场景。"""
    store = StateStore()
    store.set_round(1)
    pc_id = ""
    if with_pc:
        pc_id = store.create_entity(
            "pc", {"core": {"name": "调查员", "hp": hp,
                            "hp_max": hp_max}}, source="test")
    return store, pc_id


def build_gateway(store: StateStore, rules=None):
    gateway = ToolGateway()
    register_trunk_tools(gateway, store, rules)
    if rules is not None:
        gateway.set_rules(rules)
    return gateway


def execute(gateway: ToolGateway, args: dict,
            text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
                return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-change-hp", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def typed(store: StateStore, name: str) -> dict:
    return (store.snapshot().get("typed_data") or {}).get(name) or {}


def claims(store: StateStore) -> dict:
    return typed(store, trunk_tools.INJURY_CLAIMS_TYPE)


def outbox(store: StateStore) -> dict:
    return typed(store, event_outbox.STATE_TYPE)


def marks(store: StateStore) -> dict:
    return typed(store, "event_apply")


def world_events(store: StateStore) -> list[dict]:
    return store.get_events(limit=1000)


def injury_args(evidence: str = EVIDENCE, reason: str = "爪伤") -> dict:
    return {"severity": "minor", "evidence": evidence,
            "cause": "attack", "reason": reason}


# ============================================================
# H01 开关 0 / 开关 1 无作用域：旧直接路径 + schema
# ============================================================
def test_h01_switch_zero_old_path() -> None:
    print("-- H01 开关 0 / 开关 1 无作用域：旧直接路径与 schema --")
    with env_switch("0"):
        store, pc_id = make_store()
        rules = FakeRules(store)
        gateway = build_gateway(store, rules)
        before = snap(store)
        res = execute(gateway, injury_args(), text=DRAFT)
        events = world_events(store)
        claim_key = trunk_tools.derive_injury_key(EVIDENCE, "attack")
        ev_id = next((r.get("event_id") for r in outbox(store).values()), "")
        check("H01 开关 0：旧路径直接落 HP + rules.set_hp + 事件/claim/outbox",
              before != snap(store)
              and res == {"hp_before": 10, "hp_after": 9, "hp_max": 12,
                          "hint": HINT}
              and hp_of(store, pc_id) == 9
              and rules.hp == [(pc_id, 9)]
              and len(events) == 1
              and events[0].get("actor") == "调查员"
              and events[0].get("target") == "自身"
              and events[0].get("action") == "HP变动"
              and events[0].get("detail") == "10→9（爪伤）"
              and len(claims(store)) == 1
              and claims(store).get(claim_key, {}).get("evidence") == EVIDENCE
              and len(outbox(store)) == 1
              and bool(ev_id) and ev_id.startswith("trunk-hp:1:")
              and marks(store).get(ev_id, {}).get("type") == "change_hp",
              brief({"res": res, "events": events, "claims": claims(store),
                     "outbox": list(outbox(store).values()),
                     "rules": rules.hp}))
        check("H01 开关 0：无提案作用域、无提交报告；声明仍为 proposal",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None
              and gateway.write_mode_of(TOOL_NAME) == "proposal")
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("H01 schema 不扩充（原 6 字段，无 system_record/提案词）",
              names == ["cause", "delta", "evidence", "injury_key",
                        "reason", "severity"]
              and (params or {}).get("required") in (None, [])
              and "system_record" not in schema_text
              and "proposal" not in schema_text
              and "tmp:" not in schema_text,
              brief({"names": names, "params": params}))

    with env_switch("1"):
        store2, pc2 = make_store()
        rules2 = FakeRules(store2)
        gateway2 = build_gateway(store2, rules2)
        before2 = snap(store2)
        res2 = execute(gateway2, injury_args(), text=DRAFT)
        check("H01 开关 1 无作用域（无 builder）：旧路径直接落盘",
              before2 != snap(store2)
              and res2 == {"hp_before": 10, "hp_after": 9, "hp_max": 12,
                           "hint": HINT}
              and hp_of(store2, pc2) == 9
              and rules2.hp == [(pc2, 9)]
              and len(world_events(store2)) == 1
              and len(claims(store2)) == 1 and len(outbox(store2)) == 1
              and gateway2.current_proposal_scope() is None
              and gateway2.last_commit_report is None,
              brief({"res2": res2, "hp": hp_of(store2, pc2)}))


# ============================================================
# H02 提案不落盘 + 提交 HP+rules.set_hp+claim+outbox+event
# ============================================================
def test_h02_proposal_and_commit() -> None:
    print("-- H02 开关 1：提案不落盘 / 提交 HP+claim+outbox+event --")
    with env_switch("1"):
        store, pc_id = make_store()
        rules = FakeRules(store)
        gateway = build_gateway(store, rules)
        scope = open_scope(gateway, store)
        before = snap(store)
        res = execute(gateway, injury_args(), text=DRAFT)
        claim_key = trunk_tools.derive_injury_key(EVIDENCE, "attack")
        check("H02 提案期不落盘（StateStore 快照不变）；返回形状不变",
              before == snap(store)
              and scope is not None and scope.rules is rules
              and res == {"hp_before": 10, "hp_after": 9, "hp_max": 12,
                          "hint": HINT}
              and hp_of(store, pc_id) == 10
              and rules.hp == []
              and world_events(store) == []
              and claims(store) == {} and outbox(store) == {}
              and marks(store) == {},
              brief({"res": res, "hp": hp_of(store, pc_id),
                     "rules": rules.hp}))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        op0 = ops[0] if ops else {}
        event = op0.get("event") if isinstance(op0, dict) else {}
        check("H02 提案 ops=apply_event(change_hp, enqueue=True)→append_event",
              len(scope.proposals) == 1 and prop is not None
              and len(ops) == 2
              and op0.get("op") == "apply_event"
              and op0.get("enqueue") is True
              and isinstance(event, dict)
              and event.get("type") == "change_hp"
              and event.get("delta") == -1
              and event.get("source") == "trunk"
              and str(event.get("event_id") or "").startswith("trunk-hp:1:")
              and event.get("cause") == "attack"
              and event.get("evidence") == EVIDENCE
              and event.get("injury_key") == claim_key
              and event.get("severity") == "minor"
              and ops[1].get("op") == "append_event"
              and ops[1].get("actor") == "调查员"
              and ops[1].get("target") == "自身"
              and ops[1].get("action") == "HP变动"
              and ops[1].get("detail") == "10→9（爪伤）"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == "",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("H02 提案证据=叙事引文 + system_record",
              sorted(a.kind for a in evid)
              == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == DRAFT
                      and a.status == "active" for a in evid)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop.intent_id
                      and a.status == "active" for a in evid),
              brief([a.public() for a in evid]))

        report = gateway.commit_proposals(state=store, final_text=DRAFT)
        receipt = report.committed[0] if report and report.committed else None
        event_id = str(event.get("event_id") or "")
        check("H02 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("H02 提交落 HP（经 rules.set_hp）+ claim + outbox + HP变动事件",
              hp_of(store, pc_id) == 9
              and rules.hp == [(pc_id, 9)]
              and len(claims(store)) == 1
              and claims(store).get(claim_key, {}).get("round") == 1
              and claims(store).get(claim_key, {}).get("evidence") == EVIDENCE
              and claims(store).get(claim_key, {}).get("cause") == "attack"
              and claims(store).get(claim_key, {}).get("severity") == "minor"
              and len(outbox(store)) == 1
              and next(iter(outbox(store).values())).get("event_id") == event_id
              and next(iter(outbox(store).values())).get("kind")
              == "event_applied"
              and marks(store).get(event_id, {}).get("type") == "change_hp"
              and len(world_events(store)) == 1
              and world_events(store)[0].get("action") == "HP变动"
              and world_events(store)[0].get("detail") == "10→9（爪伤）"
              and world_events(store)[0].get("round") == 1,
              brief({"hp": hp_of(store, pc_id), "rules": rules.hp,
                     "claims": claims(store), "outbox": outbox(store),
                     "marks": marks(store), "events": world_events(store)}))
        check("H02 回执记录工具/writer/writes（apply_event→append_event）",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == "engine" and receipt.actor == "engine"
              and [w.get("op") for w in receipt.writes]
              == ["apply_event", "append_event"]
              and receipt.writes[0].get("type") == "change_hp"
              and receipt.writes[0].get("event_id") == event_id
              and receipt.writes[0].get("applied") is True
              and receipt.writes[1].get("action") == "HP变动"
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("H02 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))


# ============================================================
# H03 回滚 + 提交段透传 rules/enqueue
# ============================================================
def test_h03_rollback_and_channel() -> None:
    print("-- H03 开关 1：回滚（生成期/提交后/事件失败）+ rules+enqueue 透传 --")
    with env_switch("1"):
        # 生成期回滚
        store, pc_id = make_store()
        rules = FakeRules(store)
        gateway = build_gateway(store, rules)
        scope = open_scope(gateway, store)
        before = snap(store)
        execute(gateway, injury_args(), text=DRAFT)
        rep = gateway.rollback_proposals(restore=True)
        check("H03 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and hp_of(store, pc_id) == 10 and rules.hp == []
              and world_events(store) == [] and claims(store) == {}
              and outbox(store) == {} and marks(store) == {},
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("H03 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交段透传 rules + enqueue；提交后 restore 回滚
        store2, pc2 = make_store()
        rules2 = FakeRules(store2)
        gateway2 = build_gateway(store2, rules2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        execute(gateway2, injury_args(), text=DRAFT)
        calls: list[dict] = []
        original_apply = event_apply.apply_event

        def _spy(*args, **kwargs):
            calls.append({"args": args, "kwargs": kwargs})
            return original_apply(*args, **kwargs)

        event_apply.apply_event = _spy
        try:
            rep2 = gateway2.commit_proposals(state=store2, final_text=DRAFT)
        finally:
            event_apply.apply_event = original_apply
        check("H03 提交段透传 rules+enqueue（event_apply.apply_event）",
              len(calls) == 1
              and calls[0]["kwargs"].get("rules") is rules2
              and calls[0]["kwargs"].get("enqueue") is True
              and calls[0]["kwargs"].get("round_no") == 1
              and calls[0]["args"][1].get("type") == "change_hp"
              and calls[0]["args"][1].get("delta") == -1,
              brief(calls))
        check("H03 前置：提交后 HP/claim/outbox/事件已落地",
              rep2 is not None and rep2.rolled_back is False
              and hp_of(store2, pc2) == 9 and rules2.hp == [(pc2, 9)]
              and len(claims(store2)) == 1 and len(outbox(store2)) == 1
              and len(world_events(store2)) == 1,
              brief(rep2.public() if rep2 else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        before_obj = json.loads(before2)
        after_obj = json.loads(snap(store2))
        # StateStore.snapshot()/restore() 不回退扩展类型注册表（types 元数据：
        # event_apply / injury_claims 仍登记），世界状态本身必须回到提交前。
        before_obj.pop("types", None)
        after_obj.pop("types", None)
        check("H03 提交后 restore 回滚：HP/claim/outbox/事件回到提交前",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before_obj == after_obj
              and hp_of(store2, pc2) == 10
              and world_events(store2) == [] and claims(store2) == {}
              and outbox(store2) == {} and marks(store2) == {}
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))

        # 事件 apply 失败 → 整批回滚、无回执、可重试
        store3, pc3 = make_store()
        rules3 = FakeRules(store3)
        gateway3 = build_gateway(store3, rules3)
        scope3 = open_scope(gateway3, store3)
        before3 = snap(store3)
        execute(gateway3, injury_args(), text=DRAFT)
        original3 = event_apply.apply_event

        def _boom(*_args, **_kwargs):
            return {"ok": False, "applied": False,
                    "reason": "boom_event_failure", "event_id": ""}

        event_apply.apply_event = _boom
        try:
            rep_fail = gateway3.commit_proposals(state=store3,
                                                 final_text=DRAFT)
        finally:
            event_apply.apply_event = original3
        check("H03 事件失败按提案失败：rolled_back、错误带事件原因、状态回滚",
              rep_fail is not None and rep_fail.rolled_back is True
              and "apply_event_failed: boom_event_failure"
              in str(rep_fail.error or "")
              and rep_fail.committed == []
              and before3 == snap(store3)
              and hp_of(store3, pc3) == 10 and rules3.hp == []
              and world_events(store3) == [] and claims(store3) == {}
              and outbox(store3) == {},
              brief({"report": rep_fail.public() if rep_fail else None,
                     "hp": hp_of(store3, pc3)}))
        check("H03 事件失败后作用域可重试（open、无回执、提案未 committed）",
              scope3.status == "open"
              and scope3.receipts == {}
              and all(p.status != "committed" for p in scope3.proposals),
              brief({"status": scope3.status,
                     "props": [p.public() for p in scope3.proposals]}))


# ============================================================
# H04 读己写（HP 连续 + pending claim 判重）
# ============================================================
def test_h04_read_own_write() -> None:
    print("-- H04 开关 1：读己写（连续 HP / pending claim 判重） --")
    with env_switch("1"):
        store, pc_id = make_store()
        rules = FakeRules(store)
        gateway = build_gateway(store, rules)
        scope = open_scope(gateway, store)
        draft = "第一处伤口在手臂，第二处伤口在肩膀。"
        e1, e2 = "第一处伤口在手臂", "第二处伤口在肩膀"
        before = snap(store)
        r1 = execute(gateway, {"severity": "minor", "evidence": e1,
                               "cause": "attack", "reason": "第一次"},
                     text=draft)
        r2 = execute(gateway, {"severity": "minor", "evidence": e2,
                               "cause": "attack", "reason": "第二次"},
                     text=draft)
        props = scope.proposals
        details = [op.get("detail") for p in props for op in p.ops
                   if op.get("op") == "append_event"]
        check("H04 连续两次调用读到前序 HP（hp_before/hp_after 顺延）",
              r1 == {"hp_before": 10, "hp_after": 9, "hp_max": 12,
                     "hint": HINT}
              and r2 == {"hp_before": 9, "hp_after": 8, "hp_max": 12,
                         "hint": HINT}
              and len(props) == 2
              and details == ["10→9（第一次）", "9→8（第二次）"],
              brief({"r1": r1, "r2": r2, "details": details}))
        check("H04 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store) and hp_of(store, pc_id) == 10
              and rules.hp == [] and world_events(store) == []
              and claims(store) == {} and outbox(store) == {})
        rep = gateway.commit_proposals(state=store, final_text=draft)
        details_after = [e.get("detail") for e in world_events(store)]
        check("H04 提交后两次 HP 按提案顺序落盘（rules.set_hp 两次）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and hp_of(store, pc_id) == 8
              and rules.hp == [(pc_id, 9), (pc_id, 8)]
              and len(claims(store)) == 2 and len(outbox(store)) == 2
              and details_after == ["10→9（第一次）", "9→8（第二次）"],
              brief({"hp": hp_of(store, pc_id), "rules": rules.hp,
                     "events": world_events(store),
                     "projects": [p.public() for p in props]}))

        # pending claim 判重（读己写）
        store2, pc2 = make_store()
        rules2 = FakeRules(store2)
        gateway2 = build_gateway(store2, rules2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "同一处伤口连续被描述两次。"
        evidence2 = "同一处伤口连续被描述两次"
        before2 = snap(store2)
        p1 = execute(gateway2, {"severity": "minor", "evidence": evidence2,
                                "cause": "attack", "reason": "受伤"},
                     text=draft2)
        p2 = execute(gateway2, {"severity": "minor", "evidence": evidence2,
                                "cause": "attack", "reason": "受伤"},
                     text=draft2)
        key2 = trunk_tools.derive_injury_key(evidence2, "attack")
        check("H04 pending claim 判重：同 evidence 第二次 duplicate_injury、不产提案",
              p1 == {"hp_before": 10, "hp_after": 9, "hp_max": 12,
                     "hint": HINT}
              and p2 == {"error": "这处伤已经入账，本轮不重复扣血。",
                         "status": "rejected", "reason": "duplicate_injury",
                         "injury_key": key2, "matched_key": key2,
                         "matched_round": 1}
              and len(scope2.proposals) == 1
              and before2 == snap(store2),
              brief({"p1": p1, "p2": p2,
                     "proposals": len(scope2.proposals)}))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("H04 pending 判重后提交：只扣一次（HP 10→9、claim/outbox 各 1）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and hp_of(store2, pc2) == 9 and rules2.hp == [(pc2, 9)]
              and len(claims(store2)) == 1 and len(outbox(store2)) == 1
              and len(world_events(store2)) == 1,
              brief({"hp": hp_of(store2, pc2), "claims": claims(store2),
                     "outbox": outbox(store2)}))


# ============================================================
# H05 system_record 证据
# ============================================================
def test_h05_system_record_evidence() -> None:
    print("-- H05 开关 1：system_record 证据（草稿为空/混合/终稿改写） --")
    with env_switch("1"):
        # 草稿为空：只有 system_record
        store, pc_id = make_store()
        rules = FakeRules(store)
        gateway = build_gateway(store, rules)
        scope = open_scope(gateway, store)
        round_scope.clear()
        res = execute(gateway, {"severity": "minor",
                                "evidence": "某处伤口",
                                "cause": "attack", "reason": "受伤"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        check("H05 草稿为空：提案证据仅有 system_record",
              res == {"hp_before": 10, "hp_after": 9, "hp_max": 12,
                      "hint": HINT}
              and prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_tool == TOOL_NAME
              and evid[0].record_id == prop.intent_id
              and evid[0].status == "active",
              brief({"res": res,
                     "evidence": [a.public() for a in evid]}))
        rep = gateway.commit_proposals(
            state=store, final_text="黑暗里传来一声轻响。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        check("H05 草稿为空提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and hp_of(store, pc_id) == 9,
              brief(rep.public() if rep else None))

        # 草稿非空：叙事引文 + system_record
        store2, pc2 = make_store()
        rules2 = FakeRules(store2)
        gateway2 = build_gateway(store2, rules2)
        scope2 = open_scope(gateway2, store2)
        execute(gateway2, injury_args(), text=DRAFT)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("H05 草稿非空：叙事引文 + system_record 混合证据",
              prop2 is not None
              and sorted(a.kind for a in evid2)
              == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == DRAFT
                      and a.status == "active" for a in evid2)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop2.intent_id
                      and a.status == "active" for a in evid2),
              brief([a.public() for a in evid2]))
        rep2 = gateway2.commit_proposals(state=store2, final_text=DRAFT)
        check("H05 混合证据提交成功",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and hp_of(store2, pc2) == 9,
              brief(rep2.public() if rep2 else None))

        # 终稿改写：system_record 仍有效、叙事锚点 stale
        store3, pc3 = make_store()
        rules3 = FakeRules(store3)
        gateway3 = build_gateway(store3, rules3)
        scope3 = open_scope(gateway3, store3)
        execute(gateway3, injury_args(), text=DRAFT)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("H05 终稿改写：system_record 仍有效、叙事锚点标 stale、仍提交",
              rep3 is not None and rep3.rolled_back is False
              and len(rep3.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev3)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev3)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors3)
              and hp_of(store3, pc3) == 9,
              brief({"receipt_ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# H06 owner 审计
# ============================================================
def test_h06_owner_audit() -> None:
    print("-- H06 开关 1：owner 审计（trunk 工具无模块 owner → engine） --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store, pc_id = make_store()
            rules = FakeRules(store)
            gateway = build_gateway(store, rules)
            scope = open_scope(gateway, store)
            execute(gateway, injury_args(), text=DRAFT)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=DRAFT)
            recs = state_access.take_owner_audit()
            upd_recs = [r for r in recs if r.get("op") == "update_entity"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("H06 工具归属/声明未改（无模块 owner → engine）",
                  gateway.writer_of(TOOL_NAME) is None
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("H06 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == "engine"
                  and rep.committed[0].actor == "engine"
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("H06 HP（rules.set_hp）与 HP变动事件审计记在 engine 名下",
                  len(upd_recs) >= 1 and len(evt_recs) == 1
                  and all(r.get("writer") == "engine"
                          and r.get("violation") is False
                          for r in upd_recs + evt_recs)
                  and all(r.get("state_type") == "entity" for r in upd_recs)
                  and evt_recs[0].get("state_type") == "event_log",
                  brief({"upd": upd_recs, "evt": evt_recs}))
            check("H06 提交后 HP/claim/outbox/事件已落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and hp_of(store, pc_id) == 9
                  and rules.hp == [(pc_id, 9)]
                  and len(claims(store)) == 1 and len(outbox(store)) == 1
                  and len(world_events(store)) == 1,
                  brief({"hp": hp_of(store, pc_id),
                         "events": world_events(store)}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# H07 错误语义（拒绝不产提案、不写；双臂原文一致）
# ============================================================
def test_h07_error_semantics() -> None:
    print("-- H07 开关 1：错误语义（拒绝不产提案、不写；与开关 0 原文一致） --")
    with env_switch("1"):
        # 无角色
        s1, _pc1 = make_store(with_pc=False)
        r1 = FakeRules(s1)
        g1 = build_gateway(s1, r1)
        sc1 = open_scope(g1, s1)
        b1 = snap(s1)
        res1 = execute(g1, {"delta": 1}, text=DRAFT)
        s1o, _pc1o = make_store(with_pc=False)
        r1o = FakeRules(s1o)
        g1o = build_gateway(s1o, r1o)
        with env_switch("0"):
            res1o = execute(g1o, {"delta": 1}, text=DRAFT)
        check("H07 无玩家角色拒绝原文不变、不产提案不写、双臂一致",
              res1 == {"error": "无玩家角色"} and res1 == res1o
              and sc1.proposals == [] and b1 == snap(s1),
              brief({"proposal": res1, "old": res1o}))

        # 缺 delta/severity
        s2, pc2 = make_store()
        r2 = FakeRules(s2)
        g2 = build_gateway(s2, r2)
        sc2 = open_scope(g2, s2)
        b2 = snap(s2)
        res2 = execute(g2, {"reason": "没给数值"}, text=DRAFT)
        s2o, _pc2o = make_store()
        r2o = FakeRules(s2o)
        g2o = build_gateway(s2o, r2o)
        with env_switch("0"):
            res2o = execute(g2o, {"reason": "没给数值"}, text=DRAFT)
        check("H07 缺 delta/severity：拒绝原文两路一致、不产提案不写",
              res2 == res2o
              and res2.get("status") == "rejected"
              and res2.get("reason") == "missing_delta_or_severity"
              and res2.get("error") == ("需要 delta 或 severity（none/minor/"
                                        "moderate/severe/critical）：受伤请报 "
                                        "severity，治疗/恢复用正数 delta。")
              and sc2.proposals == [] and b2 == snap(s2),
              brief({"proposal": res2, "old": res2o}))

        # 负 delta 缺 evidence
        s3, _pc3 = make_store()
        r3 = FakeRules(s3)
        g3 = build_gateway(s3, r3)
        sc3 = open_scope(g3, s3)
        b3 = snap(s3)
        res3 = execute(g3, {"delta": -1}, text=DRAFT)
        s3o, _pc3o = make_store()
        r3o = FakeRules(s3o)
        g3o = build_gateway(s3o, r3o)
        with env_switch("0"):
            res3o = execute(g3o, {"delta": -1}, text=DRAFT)
        check("H07 负 delta 缺 evidence：拒绝原文两路一致、不产提案不写",
              res3 == res3o
              and res3.get("status") == "rejected"
              and res3.get("reason") == "missing_evidence"
              and "受伤必须带 evidence" in str(res3.get("error") or "")
              and sc3.proposals == [] and b3 == snap(s3),
              brief({"proposal": res3, "old": res3o}))

        # evidence 非本轮原文
        s4, _pc4 = make_store()
        r4 = FakeRules(s4)
        g4 = build_gateway(s4, r4)
        sc4 = open_scope(g4, s4)
        b4 = snap(s4)
        res4 = execute(g4, {"severity": "minor", "evidence": "你被利爪撕伤",
                            "cause": "attack"}, text="你毫发无伤。")
        s4o, _pc4o = make_store()
        r4o = FakeRules(s4o)
        g4o = build_gateway(s4o, r4o)
        with env_switch("0"):
            res4o = execute(g4o, {"severity": "minor",
                                  "evidence": "你被利爪撕伤",
                                  "cause": "attack"}, text="你毫发无伤。")
        check("H07 evidence 非原文：拒绝原文两路一致、不产提案不写",
              res4 == res4o
              and res4.get("status") == "rejected"
              and res4.get("reason") == "evidence_not_in_text"
              and res4.get("error") == "evidence 必须是本轮原文中的原句（逐字引用）。"
              and sc4.proposals == [] and b4 == snap(s4),
              brief({"proposal": res4, "old": res4o}))

        # 已入账重复伤（提交后的 claim；与开关 0 旧路径原文一致）
        s5, _pc5 = make_store()
        r5 = FakeRules(s5)
        g5 = build_gateway(s5, r5)
        with env_switch("0"):
            execute(g5, injury_args(), text=DRAFT)
            old_dup = execute(g5, injury_args(), text=DRAFT)
        s5b, pc5b = make_store()
        r5b = FakeRules(s5b)
        g5b = build_gateway(s5b, r5b)
        with env_switch("0"):
            execute(g5b, injury_args(), text=DRAFT)
        sc5b = open_scope(g5b, s5b)
        b5b = snap(s5b)
        new_dup = execute(g5b, injury_args(), text=DRAFT)
        check("H07 已入账重复伤：两路原文一致、不产提案不写",
              new_dup == old_dup
              and new_dup.get("status") == "rejected"
              and new_dup.get("reason") == "duplicate_injury"
              and new_dup.get("error") == "这处伤已经入账，本轮不重复扣血。"
              and new_dup.get("matched_key")
              == trunk_tools.derive_injury_key(EVIDENCE, "attack")
              and sc5b.proposals == [] and b5b == snap(s5b)
              and hp_of(s5b, pc5b) == 9,
              brief({"proposal": new_dup, "old": old_dup}))

        # rules 通道缺失：提交前拒绝 apply_event_rules_missing
        s6, pc6 = make_store()
        r6 = FakeRules(s6)
        g6 = ToolGateway()               # 不注入 rules
        register_trunk_tools(g6, s6, r6)
        sc6 = open_scope(g6, s6)
        b6 = snap(s6)
        res6 = execute(g6, injury_args(), text=DRAFT)
        rep6 = g6.commit_proposals(state=s6, final_text=DRAFT)
        check("H07 无 rules：提案期不写，提交拒绝 apply_event_rules_missing、零写入",
              res6 == {"hp_before": 10, "hp_after": 9, "hp_max": 12,
                       "hint": HINT}
              and rep6 is not None and rep6.rolled_back is True
              and "apply_event_rules_missing: change_hp"
              in str(rep6.error or "")
              and rep6.committed == []
              and b6 == snap(s6)
              and hp_of(s6, pc6) == 10 and r6.hp == []
              and world_events(s6) == [] and claims(s6) == {}
              and outbox(s6) == {},
              brief({"res": res6,
                     "report": rep6.public() if rep6 else None}))
        check("H07 无 rules 拒绝后作用域可重试（open、无回执）",
              sc6 is not None and sc6.status == "open"
              and sc6.receipts == {}
              and all(p.status != "committed" for p in sc6.proposals),
              brief({"status": sc6.status if sc6 else None}))


# ============================================================
# H08 静态断言
# ============================================================
def test_h08_static_assertions() -> None:
    print("-- H08 静态断言：只迁移 change_hp / apply_event enqueue / schema 不改 --")
    source = (ROOT / "coc" / "trunk_tools.py").read_text(encoding="utf-8")
    handler = source.split("def change_hp(args: dict) -> dict:", 1)[1].split(
        "def add_possession_tool", 1)[0]
    proposal = (ROOT / "engine" / "tool_proposal.py").read_text(
        encoding="utf-8")
    check("H08 trunk__change_hp 以 write_mode=\"proposal\" 声明（同一 gateway 口）",
          'gateway.set_tool_write_mode("trunk__add_possession", "proposal")'
          in source
          and 'gateway.set_tool_write_mode("trunk__change_hp", "proposal")'
          in source
          and source.count("set_tool_write_mode(") == 2
          and gateway_declared_proposal(source),
          brief({"set_tool_write_mode": source.count("set_tool_write_mode(")}))
    check("H08 handler 有 builder 分支（PC/HP 读取经 builder 读己写）",
          "builder = tool_proposal.current_builder()" in handler
          and "pc = _first_pc(builder)" in handler
          and "_injury_claims(state, builder)" in handler,
          brief(handler[:420]))
    check("H08 提案态写：change_hp 事件/HP变动事件/system_record 只经 builder",
          "builder.apply_event(event, enqueue=True)" in handler
          and 'builder.append_event(str(core.get("name") or ""), "自身",'
          in handler
          and '"HP变动"' in handler
          and "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler,
          brief(handler[:420]))
    check("H08 无 builder 旧路径逐字保留（resource_change/rules/enqueue/事件）",
          "from coc import hp_change" in handler
          and "hp_change.resource_change(" in handler
          and "state, \"hp\", delta, source=\"trunk\", event_id=event_id,"
          in handler
          and "round_no=round_no, rules=rules, enqueue=True," in handler
          and 'state.append_event(str(core.get("name") or ""), "自身", "HP变动",'
          in handler
          and "entity = state.get_entity(pc[\"id\"]) or pc" in handler,
          brief(handler[-460:]))
    check("H08 错误原文保留（缺证据/原文/重复/缺 rules 两路一致）",
          handler.count('"status": "rejected", "reason": "missing_evidence"')
          == 1
          and handler.count('"status": "rejected", "reason": "evidence_not_in_text"')
          == 1
          and handler.count('"status": "rejected", "reason": "duplicate_injury",')
          == 1
          and handler.count('"error": "无玩家角色"') == 1
          and "return {\"error\": \"无玩家角色\"}" in handler
          and handler.count('f"HP 事件应用失败：{type(exc).__name__}: {exc}"')
          == 2,
          brief(handler[:420]))
    check("H08 apply_event 可选 enqueue、op 保存、通道/提交段透传 rules+enqueue",
          "def apply_event(self, event: dict, enqueue: bool = False) -> str:"
          in proposal
          and 'op["enqueue"] = True' in proposal
          and "def __init__(self, module: Any, rules: Any,\n"
              "                 enqueue: bool = False) -> None:" in proposal
          and "self._enqueue = bool(enqueue)" in proposal
          and "rules=self._rules,\n            enqueue=self._enqueue)" in proposal
          and "enqueue=bool(op.get(\"enqueue\")))" in proposal,
          brief(proposal[:420]))
    check("H08 读己写叠加只新增 change_hp（item_appeared 及其他 op 不变）",
          'str(ev.get("type") or "") == "item_appeared"' in proposal
          and "def _overlay_change_hp(" in proposal
          and 'str(ev.get("type") or "") == "change_hp"' in proposal
          and all(tok in proposal for tok in (
              'kind == "create_entity"', 'kind == "update_entity"',
              'kind == "set_entity_field"', 'kind == "set_data"',
              'kind == "write_foundation"', 'kind == "append_event"',
              'kind == "add_tag"', 'kind == "add_entity_entry"',
              'kind == "set_placement"', 'kind == "apply_event"')),
          brief(proposal[:420]))
    check("H08 不改其他事件/工具（handler 只组 change_hp 事件与 HP变动事件）",
          '"type": "change_hp"' in handler
          and handler.count("builder.apply_event(") == 1
          and all(tok not in handler for tok in (
              '"change_san"', '"change_mp"', '"item_appeared"',
              '"acquire_item"', '"check_request"')))
    register_block = source.split('"trunk__change_hp",', 1)[1].split(
        "change_hp, source=\"trunk\")", 1)[0]
    check("H08 工具 schema 未扩充（原 6 字段，无 system_record/提案词）",
          '"delta"' in register_block and '"severity"' in register_block
          and '"evidence"' in register_block
          and '"injury_key"' in register_block
          and '"cause"' in register_block and '"reason"' in register_block
          and '"enum": ["none", "minor", "moderate", "severe", "critical"]'
          in register_block
          and '"enum": ["attack", "environment", "self", "heal", "other"]'
          in register_block
          and "system_record" not in register_block
          and "proposal" not in register_block
          and "tmp:" not in register_block)
    check("H08 清单登记 coc/trunk_tools.py 且不新增私有写口",
          "coc/trunk_tools.py" in PROPOSAL_TOOL_FILES
          and "_typed_data" not in handler and "._events" not in handler)
    check("H08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("H08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def gateway_declared_proposal(source: str) -> bool:
    """静态确认两处声明都在 hasattr(gateway, "set_tool_write_mode") 门内。"""
    block = source.split('if hasattr(gateway, "set_tool_write_mode"):', 1)
    if len(block) < 2:
        return False
    body = block[1].split("\n\n", 1)[0]
    return ('gateway.set_tool_write_mode("trunk__add_possession", "proposal")'
            in body
            and 'gateway.set_tool_write_mode("trunk__change_hp", "proposal")'
            in body)


def main() -> int:
    print("HP 切片两阶段迁移 trunk__change_hp（coc/trunk_tools + tool_proposal enqueue）：")
    test_h01_switch_zero_old_path()
    test_h02_proposal_and_commit()
    test_h03_rollback_and_channel()
    test_h04_read_own_write()
    test_h05_system_record_evidence()
    test_h06_owner_audit()
    test_h07_error_semantics()
    test_h08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
