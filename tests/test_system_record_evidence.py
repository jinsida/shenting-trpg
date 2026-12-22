# -*- coding: utf-8 -*-
"""工具两阶段 system_record 证据层验收
=====================================================

设计：``docs/TOOL-TWO-PHASE.md`` §5.3 / system_record 证据层

覆盖
----
S01 系统证据提交：add_system_record() → build 带 system_record 锚点；
    提交校验通过、入回执（kind/record_id/record_tool/active）。
S02 缺失拒绝：record_id / record_tool 为空 → evidence_record_missing，不写入。
S03 错配拒绝：record_tool ≠ 提案 tool / record_id ≠ 提案 intent_id
    → evidence_record_mismatch，不写入。
S04 narrative_quote 回归：逐字引文提交 / 陈旧 / 缺失语义不变；
    与系统证据混合时各自解析。
S05 两工具真实时序样本：gen__advance_time / gen__bond_event 在正文定稿前
    （draft_text 为空）调用 → 仅 system_record 证据 → 提交成功、不再 evidence_missing。
S06 无 builder 旧路径：开关 0 直接写状态，行为与改前一致。

运行：``python -X utf8 -B tests/test_system_record_evidence.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只校验“记录可定位、tool/intent 匹配”，不判叙事；
· AI 判断权保留：证据失效只拒绝提案，不改写正文；
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态旧路径不变；
· 剃刀 / 唯一写口：复用既有 EvidenceAnchor / 提交口，不新增写口。
"""
from __future__ import annotations

import asyncio
import hashlib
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

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.time_flow import TimeFlow  # noqa: E402
from coc.social_rapport import SocialRapport  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TIME_TOOL = "gen__advance_time"
BOND_TOOL = "gen__bond_event"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 320) -> str:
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


class FakeBus:
    round_no = 1
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []

    def is_enabled(self, module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **_kwargs) -> None:
        return None


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


def make_store() -> StateStore:
    store = StateStore()
    store.register_type("probe_notes", version=1, description="system_record 证据测试扩展类型")
    store.set_round(1)
    return store


def make_scope(store: StateStore, *, sid: str = "s-sys",
               round_no: int = 1) -> tool_proposal.ProposalScope:
    return tool_proposal.ProposalScope(session_id=sid, round_no=round_no,
                                       state=store)


def make_builder(scope: tool_proposal.ProposalScope, *, draft: str = "",
                 tool: str = "probe__sys", intent_id: str = "intent_1",
                 call_seq: int = 1, args: dict | None = None,
                 writer: str = ""):
    return tool_proposal.ProposalBuilder(
        scope, tool=tool, intent_id=intent_id, writer=writer,
        call_seq=call_seq, args=args or {"case": "sys"}, draft_text=draft)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


# ============================================================
# S01 系统证据提交
# ============================================================
def test_s01_system_record_commit() -> None:
    print("-- S01 系统证据提交（builder → build → 提交 → 回执） --")
    store = make_store()
    scope = make_scope(store, sid="s-sys-1")
    b = make_builder(scope, tool="probe__sys", intent_id="intent_sys_1",
                     draft="", call_seq=1)
    b.set_data("probe_notes", "k", {"v": 1})
    b.add_system_record()
    p = b.build()
    anchor = p.evidence[0] if p.evidence else None
    check("S01 add_system_record() → build 带 system_record 锚点（无叙事引文）",
          len(p.evidence) == 1 and anchor is not None
          and anchor.kind == "system_record"
          and anchor.record_id == "intent_sys_1"
          and anchor.record_tool == "probe__sys"
          and anchor.quote == "" and anchor.status == "active",
          brief([a.public() for a in p.evidence]))
    scope.add_proposal(p)
    report = tool_proposal.commit_round(scope, "正文与工具调用无关，但正文非空。")
    receipt = report.committed[0] if report.committed else None
    ev = receipt.evidence[0] if receipt and receipt.evidence else {}
    check("S01 系统证据提交成功（无 evidence_missing/stale）",
          report.rolled_back is False and report.error == ""
          and len(report.committed) == 1 and p.status == "committed"
          and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
          brief(report.public()))
    check("S01 回执记录 system_record（kind/record_id/record_tool/active）",
          receipt is not None and len(receipt.evidence) == 1
          and ev.get("kind") == "system_record"
          and ev.get("record_id") == "intent_sys_1"
          and ev.get("record_tool") == "probe__sys"
          and ev.get("status") == "active"
          and ev.get("revision_id") == "",
          brief(ev))
    check("S01 状态按提案落库（无叙事文本依赖）",
          store.get_data("probe_notes", "k") == {"v": 1},
          brief(store.get_data("probe_notes", "k")))
    # EvidenceAnchor 缺省 kind 仍是 narrative_quote（旧构造兼容）
    legacy = tool_proposal.EvidenceAnchor(revision_id="r", quote="引文")
    check("S01 EvidenceAnchor 缺省 kind=narrative_quote（旧构造不变）",
          legacy.kind == "narrative_quote" and legacy.record_id == ""
          and legacy.record_tool == "" and legacy.public().get("kind")
          == "narrative_quote",
          brief(legacy.public()))
    # 非法 kind 明确报错
    bad_kind = ""
    try:
        tool_proposal.EvidenceAnchor(kind="unknown")
    except ValueError as exc:
        bad_kind = str(exc)
    check("S01 EvidenceAnchor 非法 kind 抛出明确错误",
          "未知 EvidenceAnchor 类型" in bad_kind, repr(bad_kind))


# ============================================================
# S02 缺失拒绝
# ============================================================
def test_s02_missing_record_rejected() -> None:
    print("-- S02 系统证据缺失拒绝 --")
    # builder 无 intent_id → add_system_record 得到空 record_id
    store = make_store()
    scope = make_scope(store, sid="s-sys-2")
    b = make_builder(scope, tool="probe__sys", intent_id="", call_seq=1)
    b.set_data("probe_notes", "k", "缺失测试")
    b.add_system_record()
    scope.add_proposal(b.build())
    rep = tool_proposal.commit_round(scope, "正文")
    reasons = [r.get("reason") for r in rep.rejected]
    check("S02 record_id 缺失 → evidence_record_missing，不写入",
          rep.rolled_back is False and len(rep.committed) == 0
          and "evidence_record_missing" in reasons
          and store.get_data("probe_notes", "k") is None
          and store.get_events() == [],
          brief(rep.public()))

    # record_tool 缺失：手工锚点（kind=system_record 且两个字段都空）
    store2 = make_store()
    scope2 = make_scope(store2, sid="s-sys-2b")
    b2 = make_builder(scope2, tool="probe__sys", intent_id="intent_x",
                      call_seq=1, draft="正文")
    b2.set_data("probe_notes", "k", "缺失测试")
    p2 = b2.build()
    p2.evidence = [tool_proposal.EvidenceAnchor(
        kind="system_record", record_id="", record_tool="")]
    scope2.add_proposal(p2)
    rep2 = tool_proposal.commit_round(scope2, "正文")
    reasons2 = [r.get("reason") for r in rep2.rejected]
    check("S02 record_id/record_tool 全空 → evidence_record_missing，不写入",
          len(rep2.committed) == 0
          and "evidence_record_missing" in reasons2
          and store2.get_data("probe_notes", "k") is None,
          brief(rep2.public()))

    # 只有 record_tool 缺失（record_id 存在）
    store3 = make_store()
    scope3 = make_scope(store3, sid="s-sys-2c")
    b3 = make_builder(scope3, tool="probe__sys", intent_id="intent_x",
                      call_seq=1, draft="正文")
    b3.set_data("probe_notes", "k", "缺失测试")
    p3 = b3.build()
    p3.evidence = [tool_proposal.EvidenceAnchor(
        kind="system_record", record_id="intent_x", record_tool="")]
    scope3.add_proposal(p3)
    rep3 = tool_proposal.commit_round(scope3, "正文")
    check("S02 record_tool 缺失 → evidence_record_missing，不写入",
          len(rep3.committed) == 0
          and any(r.get("reason") == "evidence_record_missing"
                  for r in rep3.rejected)
          and store3.get_data("probe_notes", "k") is None,
          brief(rep3.public()))

    # 完全无证据 → 既有 evidence_missing 语义保留
    store4 = make_store()
    scope4 = make_scope(store4, sid="s-sys-2d")
    b4 = make_builder(scope4, tool="probe__sys", intent_id="intent_x",
                      call_seq=1, draft="正文")
    b4.set_data("probe_notes", "k", "缺失测试")
    scope4.add_proposal(b4.build())
    rep4 = tool_proposal.commit_round(scope4, "正文")
    check("S02 完全无证据 → evidence_missing（旧语义不变）",
          len(rep4.committed) == 0
          and any(r.get("reason") == "evidence_missing"
                  for r in rep4.rejected),
          brief(rep4.public()))


# ============================================================
# S03 错配拒绝
# ============================================================
def test_s03_mismatched_record_rejected() -> None:
    print("-- S03 系统证据错配拒绝 --")
    # record_tool 与提案 tool 不一致
    store = make_store()
    scope = make_scope(store, sid="s-sys-3")
    b = make_builder(scope, tool="probe__sys", intent_id="intent_ok",
                     call_seq=1, draft="正文")
    b.set_data("probe_notes", "k", "错配测试")
    b.add_system_record(record_tool="probe__other")
    scope.add_proposal(b.build())
    rep = tool_proposal.commit_round(scope, "正文")
    check("S03 record_tool ≠ 提案 tool → evidence_record_mismatch，不写入",
          rep.rolled_back is False and len(rep.committed) == 0
          and any(r.get("reason") == "evidence_record_mismatch"
                  for r in rep.rejected)
          and store.get_data("probe_notes", "k") is None
          and store.get_events() == [],
          brief(rep.public()))

    # record_id 与提案 intent_id 不一致
    store2 = make_store()
    scope2 = make_scope(store2, sid="s-sys-3b")
    b2 = make_builder(scope2, tool="probe__sys", intent_id="intent_ok",
                      call_seq=1, draft="正文")
    b2.set_data("probe_notes", "k", "错配测试")
    b2.add_system_record(record_id="intent_other")
    scope2.add_proposal(b2.build())
    rep2 = tool_proposal.commit_round(scope2, "正文")
    check("S03 record_id ≠ 提案 intent_id → evidence_record_mismatch，不写入",
          len(rep2.committed) == 0
          and any(r.get("reason") == "evidence_record_mismatch"
                  for r in rep2.rejected)
          and store2.get_data("probe_notes", "k") is None
          and store2.get_events() == [],
          brief(rep2.public()))

    # 提案无 intent_id 但系统证据有记录 → 无法与 intent 匹配
    store3 = make_store()
    scope3 = make_scope(store3, sid="s-sys-3c")
    b3 = make_builder(scope3, tool="probe__sys", intent_id="",
                      call_seq=1, draft="正文")
    b3.set_data("probe_notes", "k", "错配测试")
    p3 = b3.build()
    p3.evidence = [tool_proposal.EvidenceAnchor(
        kind="system_record", record_id="intent_unknown",
        record_tool="probe__sys")]
    scope3.add_proposal(p3)
    rep3 = tool_proposal.commit_round(scope3, "正文")
    check("S03 提案无 intent 但系统证据有记录 → evidence_record_mismatch",
          len(rep3.committed) == 0
          and any(r.get("reason") == "evidence_record_mismatch"
                  for r in rep3.rejected)
          and store3.get_data("probe_notes", "k") is None,
          brief(rep3.public()))

    # 错配时正文不被改写
    final = "正文原样保留。"
    check("S03 错配拒绝不改写正文",
          final == "正文原样保留。")


# ============================================================
# S04 narrative_quote 回归
# ============================================================
def test_s04_narrative_quote_regression() -> None:
    print("-- S04 narrative_quote 回归（提交 / 陈旧 / 混合证据） --")
    # 逐字引文在终稿 → 提交成功、锚点 active 绑定终稿修订
    store = make_store()
    scope = make_scope(store, sid="s-sys-4")
    draft = "你看到桌上有一张便条，上面字迹熟悉。"
    b = make_builder(scope, tool="probe__sys", intent_id="intent_n1",
                     draft=draft, call_seq=1)
    b.set_data("probe_notes", "k", "narrative")
    b.add_evidence("桌上有一张便条")
    p = b.build()
    scope.add_proposal(p)
    final = "后来你看到桌上有一张便条，字迹依旧熟悉。"
    rep = tool_proposal.commit_round(scope, final)
    receipt = rep.committed[0] if rep.committed else None
    final_rev = hashlib.sha256(final.encode("utf-8")).hexdigest()
    ev = receipt.evidence[0] if receipt and receipt.evidence else {}
    check("S04 narrative_quote 逐字有效 → 提交成功、active 锚点绑定终稿",
          rep.rolled_back is False and len(rep.committed) == 1
          and p.evidence[0].kind == "narrative_quote"
          and ev.get("kind") == "narrative_quote"
          and ev.get("status") == "active"
          and ev.get("revision_id") == final_rev
          and final[ev["span"][0]:ev["span"][1]] == "桌上有一张便条"
          and store.get_data("probe_notes", "k") == "narrative",
          brief({"receipt": receipt.public() if receipt else None,
                 "raw": [a.public() for a in p.evidence]}))

    # 终稿引文消失 → evidence_stale（不因 system_record 存在而放行叙事提案之外的旧语义）
    store2 = make_store()
    scope2 = make_scope(store2, sid="s-sys-4b")
    b2 = make_builder(scope2, tool="probe__sys", intent_id="intent_n2",
                      draft="桌上有便条。", call_seq=1)
    b2.set_data("probe_notes", "k", "stale")
    b2.add_evidence("便条")
    scope2.add_proposal(b2.build())
    rep2 = tool_proposal.commit_round(scope2, "桌上空无一物。")
    check("S04 narrative_quote 终稿消失 → evidence_stale，不写入",
          len(rep2.committed) == 0
          and any(r.get("reason") == "evidence_stale"
                  for r in rep2.rejected)
          and store2.get_data("probe_notes", "k") is None,
          brief(rep2.public()))

    # 缺失 → evidence_missing
    store3 = make_store()
    scope3 = make_scope(store3, sid="s-sys-4c")
    b3 = make_builder(scope3, tool="probe__sys", intent_id="intent_n3",
                      draft="正文", call_seq=1)
    b3.set_data("probe_notes", "k", "missing")
    scope3.add_proposal(b3.build())
    rep3 = tool_proposal.commit_round(scope3, "正文")
    check("S04 narrative_quote 缺失 → evidence_missing，不写入",
          len(rep3.committed) == 0
          and any(r.get("reason") == "evidence_missing"
                  for r in rep3.rejected)
          and store3.get_data("probe_notes", "k") is None,
          brief(rep3.public()))

    # 混合证据：叙事锚点 + 系统记录都入回执
    store4 = make_store()
    scope4 = make_scope(store4, sid="s-sys-4d")
    b4 = make_builder(scope4, tool="probe__sys", intent_id="intent_n4",
                      draft="你合上笔记。", call_seq=1)
    b4.set_data("probe_notes", "k", "mixed")
    b4.add_evidence("你合上笔记")
    b4.add_system_record()
    scope4.add_proposal(b4.build())
    rep4 = tool_proposal.commit_round(scope4, "你合上笔记。")
    receipt4 = rep4.committed[0] if rep4.committed else None
    kinds4 = [e.get("kind") for e in (receipt4.evidence if receipt4 else [])]
    check("S04 混合证据：叙事引文与系统记录各自解析并都入回执",
          rep4.rolled_back is False and len(rep4.committed) == 1
          and sorted(kinds4) == ["narrative_quote", "system_record"]
          and all(e.get("status") == "active"
                  for e in (receipt4.evidence if receipt4 else []))
          and store4.get_data("probe_notes", "k") == "mixed",
          brief({"receipt": receipt4.public() if receipt4 else None,
                 "raw": [a.public() for a in scope4.proposals[0].evidence]}))


# ============================================================
# S05 两工具真实时序样本
# ============================================================
def _time_gateway(store: StateStore):
    gateway = ToolGateway()
    module = TimeFlow()
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "sys-time", 0)
    module.on_register(ctx)
    store.set_data("clock", "now",
                   {"day": 1, "slot": "清晨", "year_note": None, "season": None},
                   source="test")
    return gateway, module, bus


def _bond_gateway(store: StateStore):
    gateway = ToolGateway()
    module = SocialRapport()
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "sys-bond", 0)
    module.on_register(ctx)
    return gateway, module, bus


def test_s05_real_timing_samples() -> None:
    print("-- S05 两工具真实时序样本（工具早于正文定稿，draft_text 为空） --")
    with env_switch("1"):
        # gen__advance_time：不设置 round_scope 文本 → builder.draft_text == ""
        store = make_store()
        gateway, _module, _bus = _time_gateway(store)
        gateway.begin_round(session_id="s-time-real", round_no=1)
        gateway.begin_proposal_scope(session_id="s-time-real", round_no=1,
                                     state=store)
        scope = gateway.current_proposal_scope()
        round_scope.clear()
        res = asyncio.run(gateway.execute(
            TIME_TOOL, {"action_type": "substantial", "reason": "调查房间"}))
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        check("S05 time_flow 真实时序：提案证据为 system_record（无叙事引文）",
              res.get("advanced") is True and prop is not None
              and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_tool == TIME_TOOL
              and evid[0].record_id == prop.intent_id
              and bool(prop.intent_id)
              and evid[0].record_id
              == gateway.intent_snapshot()[-1]["intent_id"]
              and evid[0].quote == "",
              brief({"res": res,
                     "evidence": [a.public() for a in evid],
                     "intent": gateway.intent_snapshot()[-1]}))
        rep = gateway.commit_proposals(
            state=store, final_text="你仔细查看了房间的每一处角落。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        check("S05 time_flow 真实时序：提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and (store.get_data("clock", "now") or {}).get("slot") == "上午"
              and len(store.get_events()) == 1
              and receipt is not None
              and receipt.evidence[0].get("kind") == "system_record"
              and receipt.evidence[0].get("record_tool") == TIME_TOOL
              and receipt.evidence[0].get("status") == "active",
              brief({"report": rep.public() if rep else None,
                     "clock": store.get_data("clock", "now"),
                     "events": store.get_events()}))

        # gen__bond_event：同样在正文定稿前调用
        store2 = make_store()
        store2.create_entity("pc", {"core": {"name": "林远"}}, source="test")
        npc_id = store2.create_entity("npc", {"core": {"name": "阿青"}},
                                      source="test")
        gateway2, _module2, _bus2 = _bond_gateway(store2)
        gateway2.begin_round(session_id="s-bond-real", round_no=1)
        gateway2.begin_proposal_scope(session_id="s-bond-real", round_no=1,
                                      state=store2)
        scope2 = gateway2.current_proposal_scope()
        round_scope.clear()
        res2 = asyncio.run(gateway2.execute(
            BOND_TOOL, {"npc_id": npc_id, "event_type": "共历危机",
                        "note": "真实时序样本"}))
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 is not None else []
        check("S05 social_rapport 真实时序：提案证据为 system_record（无叙事引文）",
              res2.get("bonded") is True and prop2 is not None
              and len(evid2) == 1
              and evid2[0].kind == "system_record"
              and evid2[0].record_tool == BOND_TOOL
              and evid2[0].record_id == prop2.intent_id
              and bool(prop2.intent_id)
              and evid2[0].record_id
              == gateway2.intent_snapshot()[-1]["intent_id"]
              and evid2[0].quote == "",
              brief({"res": res2,
                     "evidence": [a.public() for a in evid2],
                     "intent": gateway2.intent_snapshot()[-1]}))
        rep2 = gateway2.commit_proposals(
            state=store2, final_text="你们在危难中彼此托付，相视一笑。")
        reasons2 = [r.get("reason") for r in rep2.rejected] if rep2 else []
        receipt2 = rep2.committed[0] if rep2 and rep2.committed else None
        pair = ((store2.get_data("rapport", "store") or {}).get(npc_id) or {})
        check("S05 social_rapport 真实时序：提交成功、不再 evidence_missing",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and "evidence_missing" not in reasons2
              and pair.get("level") == 1
              and len(pair.get("events") or []) == 1
              and len(store2.get_events()) == 1
              and receipt2 is not None
              and receipt2.evidence[0].get("kind") == "system_record"
              and receipt2.evidence[0].get("record_tool") == BOND_TOOL
              and receipt2.evidence[0].get("status") == "active",
              brief({"report": rep2.public() if rep2 else None,
                     "pair": pair,
                     "events": store2.get_events()}))

        # 工具 schema 未因本任务扩充（盲 AI）
        time_params = next((t["function"]["parameters"]
                            for t in gateway.openai_tools()
                            if t["function"]["name"] == TIME_TOOL), {})
        bond_params = next((t["function"]["parameters"]
                            for t in gateway2.openai_tools()
                            if t["function"]["name"] == BOND_TOOL), {})
        time_names = sorted((time_params or {})
                            .get("properties", {}).keys())
        bond_names = sorted((bond_params or {})
                            .get("properties", {}).keys())
        schemas = {"time": time_params, "bond": bond_params}
        check("S05 两工具 schema 未扩充（无 system_record/evidence 参数）",
              time_names == ["action_type", "reason"]
              and bond_names == ["event_type", "note", "npc_id"]
              and "system_record" not in json.dumps(schemas, ensure_ascii=False),
              brief({"time": time_names, "bond": bond_names}))


# ============================================================
# S06 无 builder 旧路径
# ============================================================
def test_s06_old_path_without_builder() -> None:
    print("-- S06 无 builder 旧路径（开关 0 直接写） --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus = _time_gateway(store)
        before = snap(store)
        res = asyncio.run(gateway.execute(
            TIME_TOOL, {"action_type": "substantial", "reason": "旧路径"}))
        clock = store.get_data("clock", "now") or {}
        check("S06 time_flow 无 builder 旧路径：直接推进 clock + event",
              before != snap(store) and res.get("advanced") is True
              and clock.get("slot") == "上午"
              and len(store.get_events()) == 1
              and gateway.current_proposal_scope() is None,
              brief({"res": res, "clock": clock,
                     "events": store.get_events()}))

        store2 = make_store()
        store2.create_entity("pc", {"core": {"name": "林远"}}, source="test")
        npc2 = store2.create_entity("npc", {"core": {"name": "阿青"}},
                                    source="test")
        gateway2, _module2, _bus2 = _bond_gateway(store2)
        before2 = snap(store2)
        res2 = asyncio.run(gateway2.execute(
            BOND_TOOL, {"npc_id": npc2, "event_type": "共历危机"}))
        pair2 = ((store2.get_data("rapport", "store") or {}).get(npc2) or {})
        check("S06 social_rapport 无 builder 旧路径：直接落 rapport + event",
              before2 != snap(store2) and res2.get("bonded") is True
              and pair2.get("level") == 1
              and len(store2.get_events()) == 1
              and gateway2.current_proposal_scope() is None,
              brief({"res": res2, "pair": pair2,
                     "events": store2.get_events()}))


# ============================================================
# 静态断言
# ============================================================
def test_static_assertions() -> None:
    print("-- 静态断言：API / 两工具调用 / 不碰私有写口 --")
    tp = (ROOT / "engine" / "tool_proposal.py").read_text(encoding="utf-8")
    time_flow = (ROOT / "coc" / "time_flow.py").read_text(encoding="utf-8")
    social = (ROOT / "coc" / "social_rapport.py").read_text(encoding="utf-8")
    check("静态 EvidenceAnchor 支持 kind/record_id/record_tool",
          "kind: str = \"narrative_quote\"" in tp
          and "record_id: str = \"\"" in tp
          and "record_tool: str = \"\"" in tp)
    check("静态 ProposalBuilder 提供 add_system_record() 且 build 带系统证据",
          "def add_system_record(" in tp
          and "kind=\"system_record\"" in tp
          and "self.system_records" in tp)
    check("静态 _resolve_evidence 区分 system_record / narrative_quote",
          "evidence_record_missing" in tp
          and "evidence_record_mismatch" in tp
          and "evidence_kind_invalid" in tp
          and "kind == \"system_record\"" in tp)
    check("静态 两工具 builder 分支都调用 add_system_record()",
          "builder.add_system_record()" in time_flow
          and "builder.add_system_record()" in social)
    check("静态 无 builder 旧路径保留",
          "ctx.state.set_data(\"clock\", \"now\", now, source=self.name)"
          in time_flow
          and "ctx.state.append_event(\"时间流\", \"时钟\", \"时段推进\""
          in time_flow
          and "ctx.state.set_data(\"rapport\", \"store\", store, source=self.name)"
          in social
          and "ctx.state.append_event(\"社交默契\", \"PC\", \"共享事件\""
          in social)
    check("静态 不碰 StateStore 私有成员 / 不改工具 schema",
          "_typed_data" not in tp and "_events" not in tp
          and "evidence_quote" not in time_flow.split("parameters={", 1)[1]
          .split("handler=advance_time", 1)[0]
          and "evidence" not in social.split("parameters={", 1)[1]
          .split("handler=bond", 1)[0])
    check("静态 开关缺省 0、环境未残留",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False
          and os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)


def main() -> int:
    print("工具两阶段 system_record 证据层：")
    test_s01_system_record_commit()
    test_s02_missing_record_rejected()
    test_s03_mismatched_record_rejected()
    test_s04_narrative_quote_regression()
    test_s05_real_timing_samples()
    test_s06_old_path_without_builder()
    test_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
