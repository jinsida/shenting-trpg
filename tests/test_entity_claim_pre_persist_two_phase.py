# -*- coding: utf-8 -*-
"""entity_claim pre_persist 报告环两阶段迁移验收
=======================================================================


覆盖
----
E01 开关 0 / 开关 1 无作用域 / 无 builder / 钩子 ctx 无 gateway 访问口 /
    触发门：旧直接路径（报告 rounds/last 直接落 StateStore、LLM 调用与 trace
    保留）；开关 1 无 builder 不产提案；
E02 开关 1：pre_persist 钩子提案进入同一作用域、提案期不落盘、提案字段与
    ops 正确（rounds/last 两次 set_data）、报告内容（claims/counts/attributes）、
    提交落盘、回执与 system_record 证据正确；
E03 开关 1：读己写（同作用域连续两次钩子读到前序 rounds/last 提案并追加）；
E04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、快照恢复）；
E05 开关 1：system_record 证据（草稿为空/无关仍可提交，不 evidence_missing）；
E06 开关 1：异常降级（LLM 抛异常 / 坏 JSON / 无 LLM：钩子不抛、报告照落、
    error/parse_error 与 llm_calls 保留）；
E07 开关 1：owner 审计（提交写入 entity_claim 记在 entity_claim 名下、无 violation）；
E08 静态断言：run_claim/_save_report 透传 builder、report rounds/last 只经
    builder、pre_persist 钩子按需创建 builder 并绑定/收口、有 ops 才加
    system_record、无 builder 旧路径保留、未新增 op / 工具 / schema、文档记录、
    默认开关仍 0。

运行：``python -X utf8 -B tests/test_entity_claim_pre_persist_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做报告校验收口，claim 内容由 AI 给出；
  钩子只产提案，程序统一提交；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder / commit_round /
  既有钩子 builder 协议，只把 pre_persist 报告环接进同一作用域，不新增通用层；
· 盲 AI：不改工具 schema / 提示词 / 返回值 / trace 语义。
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
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import state_access  # noqa: E402
from coc import entity_claim as ec  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "entity_claim"
HOOK_TOOL = "hook__entity_claim__pre_persist"
SID = "s-entity-claim-pre-persist"
ROUND = 3
DRAFT = "林远站在大厅里，手里握着黄铜钥匙。"
DRAFT2 = "林远站在大厅里。"

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None
_MISSING = object()


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 420) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    """本轮测试运行前后对照：logs/saves 运行时文件 + pyc/__pycache__。"""
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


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


@contextmanager
def claim_switch(enabled: bool = True):
    """entity_claim 自身开关（ENTITY_CLAIM_ENABLED）。"""
    old = bool(getattr(config, "ENTITY_CLAIM_ENABLED", False))
    config.ENTITY_CLAIM_ENABLED = bool(enabled)
    try:
        yield
    finally:
        config.ENTITY_CLAIM_ENABLED = old


class TraceBus:
    """最小 trace 总线（记录 module/event/detail）。"""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def trace(self, module, event, detail="") -> None:
        self.events.append({"module": module, "event": event,
                            "detail": detail})

    def current_trace(self) -> list[dict]:
        return list(self.events)


class FakeLLM:
    """stream_chat 假体：按序返回 delta 文本，或抛指定异常。"""

    def __init__(self, raw: str = "", error: BaseException | None = None):
        self.raw = raw
        self.error = error
        self.calls = 0

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        yield {"type": "delta", "text": self.raw}


class HookCtx:
    """pre_persist 阶段钩子上下文的最小假体（只读 state/bus/llm/gateway）。"""

    def __init__(self, state, bus, llm=None, round_text=DRAFT,
                 round_no=ROUND, gateway=_MISSING, is_ooc=False):
        self.state = state
        self.bus = bus
        self.llm = llm
        self.round_text = round_text
        self.round_no = round_no
        self.is_ooc = is_ooc
        self.llm_calls = 0
        if gateway is not _MISSING:
            self.gateway = gateway


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(round_no: int = ROUND):
    """建一个 place + 一个 PC + 一个 item；预注册报告类型并预热只读索引。

    预热 ``entity_coref.build_entity_index`` / ``entity_claim.build_active_entries``
    触发的 entity_model 懒注册扩展类型（读侧幂等 schema 注册），让后续
    「提案期不落盘」的快照对照只反映报告写入。
    """
    state_access.register_module_writes(MODULE_NAME, (ec.STATE_TYPE,))
    store = StateStore()
    store.register_type(ec.STATE_TYPE, version=1,
                        description="EntityClaim 报告测试")
    store.set_round(round_no)
    place_id = store.create_entity("place", {"core": {"name": "大厅"}},
                                   source="test")
    pc_id = store.create_entity("pc", {"core": {"name": "林远"}}, source="test")
    item_id = store.create_entity("item", {"core": {"name": "黄铜钥匙"}},
                                  source="test")
    index = ec.build_entity_index(store).get("index") or []
    ec.build_active_entries(store, index)
    return store, pc_id, place_id, item_id


def payload(pc_id: str, place_id: str, item_id: str,
            draft: str = DRAFT) -> str:
    """两条合法 asserted claim（location + possession），text/quote 逐字引 draft。"""
    return json.dumps({"claims": [
        {"subject_id": pc_id, "entity_text": "林远",
         "attribute": "location", "value_text": "大厅",
         "value_entity_id": place_id, "text": draft, "occurrence": 1,
         "quote": draft, "cause_text": "", "confidence": 0.9,
         "modality": "asserted"},
        {"subject_id": pc_id, "entity_text": "林远",
         "attribute": "possession", "value_text": "黄铜钥匙",
         "value_entity_id": item_id, "text": draft, "occurrence": 1,
         "quote": draft, "cause_text": "", "confidence": 0.8,
         "modality": "asserted"},
    ]}, ensure_ascii=False)


def build(store: StateStore):
    gateway = ToolGateway()
    bus = TraceBus()
    return gateway, bus


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_hook(bus, store: StateStore, llm, gateway=_MISSING, *,
             round_text: str = DRAFT, round_no: int = ROUND,
             is_ooc: bool = False) -> HookCtx:
    ctx = HookCtx(store, bus, llm=llm, round_text=round_text,
                  round_no=round_no, gateway=gateway, is_ooc=is_ooc)
    asyncio.run(ec.entity_claim_hook(ctx))
    return ctx


def has_trace_event(bus: TraceBus, event: str, start: int = 0) -> bool:
    return any(t.get("module") == MODULE_NAME and t.get("event") == event
               for t in bus.current_trace()[start:])


# ============================================================
# E01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_e01_old_path() -> None:
    print("-- E01 开关 0 / 开关 1 无作用域 / 无 builder / 无 gateway：旧直接路径 --")
    with claim_switch(True), env_switch("0"):
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        llm = FakeLLM(payload(pc, place, item))
        before = snap(store)
        trace_before = len(bus.current_trace())
        ctx = run_hook(bus, store, llm, gateway=gateway)
        rep = store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        rounds = store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY)
        check("E01 开关 0：旧路径直接写报告 rounds/last、LLM 1 次、trace 保留",
              isinstance(rep, dict) and rep.get("round") == ROUND
              and len(rep.get("claims") or []) == 2
              and rep.get("error") == ""
              and rounds == [rep]
              and llm.calls == 1
              and ctx.llm_calls == 1
              and has_trace_event(bus, "extract", trace_before)
              and snap(store) != before
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"last": rep, "calls": llm.calls,
                     "trace": bus.current_trace()[trace_before:]}))

    with claim_switch(True), env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        llm = FakeLLM(payload(pc, place, item))
        run_hook(bus, store, llm, gateway=gateway)
        rep = store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        check("E01 开关 1 无作用域：旧路径直写报告、不产提案/不提交",
              isinstance(rep, dict) and rep.get("round") == ROUND
              and len(rep.get("claims") or []) == 2
              and len(store.get_data(ec.STATE_TYPE,
                                     ec.REPORT_ROUNDS_KEY) or []) == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None
              and llm.calls == 1,
              brief({"last": rep}))

        # 开关 1 有作用域、钩子 ctx 无 gateway 访问口 → 按需取 builder 得 None
        store3, pc3, place3, item3 = make_store()
        gateway3, bus3 = build(store3)
        scope3 = open_scope(gateway3, store3)
        llm3 = FakeLLM(payload(pc3, place3, item3))
        run_hook(bus3, store3, llm3)          # 不传 gateway 字段
        rep3 = store3.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        check("E01 开关 1 有作用域但无 gateway 访问口：旧路径直写、不产提案",
              isinstance(rep3, dict) and rep3.get("round") == ROUND
              and len(store3.get_data(ec.STATE_TYPE,
                                      ec.REPORT_ROUNDS_KEY) or []) == 1
              and scope3 is not None and scope3.proposals == []
              and llm3.calls == 1,
              brief({"proposals": len(scope3.proposals) if scope3 else None,
                     "last": rep3}))

        # 开关 1 有作用域但直接调用 run_claim（无 builder）→ 旧路径直写
        store2, pc2, place2, item2 = make_store()
        gateway2, bus2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        llm2 = FakeLLM(payload(pc2, place2, item2))
        before2 = snap(store2)
        rep2 = asyncio.run(ec.run_claim(store2, DRAFT, ROUND, llm=llm2,
                                        bus=bus2))
        check("E01 开关 1 有作用域直接 run_claim（无 builder）：旧路径直写、不产提案",
              isinstance(rep2, dict) and rep2.get("round") == ROUND
              and len(rep2.get("claims") or []) == 2
              and store2.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) == rep2
              and snap(store2) != before2
              and scope2 is not None and scope2.proposals == [],
              brief({"proposals": len(scope2.proposals) if scope2 else None,
                     "last": rep2}))

    # 触发门：开关关 / OOC / 空正文 / // 场外回应 / round<=0 零动作
    with claim_switch(False), env_switch("1"):
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        scope = open_scope(gateway, store)
        llm = FakeLLM(payload(pc, place, item))
        before = snap(store)
        run_hook(bus, store, llm, gateway=gateway)
        check("E01 开关 0（ENTITY_CLAIM_ENABLED=0）：零 LLM、零写入、零提案",
              llm.calls == 0 and snap(store) == before
              and scope.proposals == []
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None,
              brief({"calls": llm.calls}))

    with claim_switch(True), env_switch("1"):
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        scope = open_scope(gateway, store)
        llm = FakeLLM(payload(pc, place, item))
        before = snap(store)
        run_hook(bus, store, llm, gateway=gateway, is_ooc=True)
        run_hook(bus, store, llm, gateway=gateway, round_text="  ")
        run_hook(bus, store, llm, gateway=gateway, round_text="// 场外")
        run_hook(bus, store, llm, gateway=gateway, round_no=0)
        check("E01 触发门（OOC/空正文///场外/round<=0）：零 LLM、零写入、零提案",
              llm.calls == 0 and snap(store) == before
              and scope.proposals == []
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None,
              brief({"calls": llm.calls,
                     "proposals": len(scope.proposals)}))


# ============================================================
# E02 钩子提案 report rounds/last / 提交 / 字段 / 证据 / trace
# ============================================================
def test_e02_hook_proposal_report() -> None:
    print("-- E02 开关 1：pre_persist 钩子提案 report rounds/last / 提交 / 字段 --")
    with claim_switch(True), env_switch("1"):
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        scope = open_scope(gateway, store)
        llm = FakeLLM(payload(pc, place, item))
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hook(bus, store, llm, gateway=gateway)

        prop = scope.proposals[0] if scope.proposals else None
        expected_report = (prop.ops[0]["value"][0]
                           if prop is not None and prop.ops else None)
        expected_ops = [
            {"op": "set_data", "type": ec.STATE_TYPE, "key": "rounds",
             "value": [expected_report]},
            {"op": "set_data", "type": ec.STATE_TYPE, "key": "last",
             "value": expected_report},
        ]
        check("E02 提案期不落盘（快照不变、rounds/last 未写、1 个提案）",
              snap(store) == before
              and store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY) is None
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None
              and len(scope.proposals) == 1
              and llm.calls == 1,
              brief({"proposals": len(scope.proposals),
                     "last": store.get_data(ec.STATE_TYPE,
                                            ec.REPORT_LAST_KEY)}))
        check("E02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:pre_persist:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and prop.args == {"module": MODULE_NAME, "hook": "pre_persist"}
              and bool(prop.idempotency_key)
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        check("E02 提案 ops：rounds 追加 + last 覆盖（各一次 set_data）",
              prop is not None and prop.ops == expected_ops,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("E02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))
        check("E02 提案期 trace extract 保留",
              has_trace_event(bus, "extract", trace_before),
              brief(bus.current_trace()[trace_before:]))
        check("E02 报告内容：round/claims/counts/attributes/rates 正确",
              isinstance(expected_report, dict)
              and expected_report.get("round") == ROUND
              and expected_report.get("error") == ""
              and expected_report.get("parse_error") == ""
              and expected_report.get("llm_calls") == 1
              and len(expected_report.get("claims") or []) == 2
              and expected_report.get("report_claims") == []
              and expected_report.get("counts", {}).get("kept") == 2
              and expected_report.get("counts", {}).get("new") == 2
              and expected_report.get("attributes")
              == {"possession": 1, "location": 1, "relation": 0,
                  "status": 0}
              and expected_report.get("index_count") == 3
              and all(c.get("class") == "new"
                      and c.get("entity_status") == "id"
                      and c.get("value_entity_id")
                      for c in expected_report.get("claims") or [])
              and expected_report.get("rates", {}).get("quote_verbatim") == 1.0,
              brief(expected_report))

        rep = gateway.commit_proposals(state=store, final_text="终稿。")
        receipt = rep.committed[0] if rep and rep.committed else None
        landed = store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        check("E02 提交成功：report rounds/last 落盘、报告内容照落",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and landed == expected_report
              and store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY)
              == [expected_report]
              and ec.last_report(store) == expected_report
              and prop is not None and prop.status == "committed"
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep.rejected),
              brief({"last": landed,
                     "report": rep.public() if rep else None}))
        check("E02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "set_data"]
              and receipt.writes[0].get("type") == ec.STATE_TYPE
              and receipt.writes[0].get("key") == "rounds"
              and receipt.writes[1].get("key") == "last"
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# E03 读己写（同作用域第二次钩子读到前序 rounds）
# ============================================================
def test_e03_read_own_write() -> None:
    print("-- E03 开关 1：读己写（pre_persist 钩子 rounds 追加）--")
    with claim_switch(True), env_switch("1"):
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        scope = open_scope(gateway, store)
        before1 = snap(store)
        llm1 = FakeLLM(payload(pc, place, item, DRAFT))
        run_hook(bus, store, llm1, gateway=gateway, round_text=DRAFT)
        hook1_unchanged = snap(store) == before1
        r1 = scope.proposals[0].ops[1]["value"] if scope.proposals else None
        before2 = snap(store)
        llm2 = FakeLLM(payload(pc, place, item, DRAFT2))
        run_hook(bus, store, llm2, gateway=gateway, round_text=DRAFT2)
        hook2_unchanged = snap(store) == before2
        r2 = scope.proposals[1].ops[1]["value"] if len(scope.proposals) > 1 \
            else None
        rounds_scope = scope.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY, [])
        check("E03 读己写：第二次钩子读到前序 rounds 提案并追加（rounds 2 条）",
              len(scope.proposals) == 2
              and all(p.tool == HOOK_TOOL for p in scope.proposals)
              and isinstance(r1, dict) and isinstance(r2, dict)
              and r1.get("draft_len") == len(DRAFT)
              and r2.get("draft_len") == len(DRAFT2)
              and r2.get("round") == ROUND
              and scope.proposals[1].ops == [
                  {"op": "set_data", "type": ec.STATE_TYPE, "key": "rounds",
                   "value": [r1, r2]},
                  {"op": "set_data", "type": ec.STATE_TYPE, "key": "last",
                   "value": r2},
              ]
              and rounds_scope == [r1, r2]
              and scope.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) == r2
              and store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY) is None
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None
              and hook1_unchanged and hook2_unchanged,
              brief({"rounds": rounds_scope,
                     "proposals": [p.public() for p in scope.proposals]}))
        rep = gateway.commit_proposals(state=store, final_text="终稿。")
        check("E03 同批提交：两条报告按序落盘（rounds 2 条、last 第二条）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY)
              == [r1, r2]
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) == r2,
              brief({"last": store.get_data(ec.STATE_TYPE,
                                            ec.REPORT_LAST_KEY),
                     "report": rep.public() if rep else None}))


# ============================================================
# E04 回滚
# ============================================================
def test_e04_rollback() -> None:
    print("-- E04 开关 1：回滚（生成期 / 提交后 restore）--")
    with claim_switch(True), env_switch("1"):
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        llm = FakeLLM(payload(pc, place, item))
        run_hook(bus, store, llm, gateway=gateway)
        rep = gateway.rollback_proposals(restore=True)
        check("E04 生成期回滚：提案 expired、报告不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None
              and store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY) is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("E04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：报告回到提交前
        store2, pc2, place2, item2 = make_store()
        gateway2, bus2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        llm2 = FakeLLM(payload(pc2, place2, item2))
        run_hook(bus2, store2, llm2, gateway=gateway2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="终稿。")
        check("E04 前置：提交后 report 已落盘",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data(ec.STATE_TYPE,
                                  ec.REPORT_LAST_KEY) is not None
              and len(store2.get_data(ec.STATE_TYPE,
                                      ec.REPORT_ROUNDS_KEY) or []) == 1,
              brief({"report": rep_commit.public() if rep_commit else None}))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("E04 提交后 restore 回滚：报告回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None
              and store2.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY) is None
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# E05 system_record 证据
# ============================================================
def test_e05_system_record() -> None:
    print("-- E05 开关 1：system_record 证据（草稿为空/无关仍可提交）--")
    with claim_switch(True), env_switch("1"):
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        scope = open_scope(gateway, store)
        llm = FakeLLM(payload(pc, place, item))
        run_hook(bus, store, llm, gateway=gateway)
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        check("E05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == ""
              and prop.ops[1].get("op") == "set_data"
              and prop.ops[1].get("key") == "last"
              and prop.ops[1].get("value", {}).get("round") == ROUND,
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store,
                                       final_text="与引文无关的终稿。")
        check("E05 无叙事引文仍提交成功：rounds/last 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep.rejected)
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
              is not None
              and len(store.get_data(ec.STATE_TYPE,
                                     ec.REPORT_ROUNDS_KEY) or []) == 1,
              brief({"report": rep.public() if rep else None,
                     "last": store.get_data(ec.STATE_TYPE,
                                            ec.REPORT_LAST_KEY)}))


# ============================================================
# E06 报告内容 / 异常降级
# ============================================================
def test_e06_degradation() -> None:
    print("-- E06 开关 1：异常降级（LLM 异常 / 坏 JSON / 无 LLM）--")
    with claim_switch(True), env_switch("1"):
        # LLM 抛异常 → 钩子不抛，报告照落（error=llm_exception），仍经 builder
        store, pc, place, item = make_store()
        gateway, bus = build(store)
        scope = open_scope(gateway, store)
        llm = FakeLLM(error=RuntimeError("boom"))
        run_hook(bus, store, llm, gateway=gateway)
        prop = scope.proposals[0] if scope.proposals else None
        rep = prop.ops[0]["value"][0] if prop is not None and prop.ops else None
        check("E06 LLM 异常降级：钩子不抛、提案照产、error 原文保留",
              prop is not None
              and isinstance(rep, dict)
              and rep.get("error") == "llm_exception:RuntimeError: boom"
              and rep.get("llm_calls") == 1
              and rep.get("claims") == []
              and rep.get("counts", {}).get("parsed") == 0
              and llm.calls == 1
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None,
              brief(rep))
        commit = gateway.commit_proposals(state=store, final_text="终稿。")
        landed = store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        check("E06 LLM 异常报告提交落盘（error/llm_calls/rounds 保留）",
              commit is not None and commit.rolled_back is False
              and isinstance(landed, dict)
              and landed.get("error") == "llm_exception:RuntimeError: boom"
              and landed.get("round") == ROUND
              and len(store.get_data(ec.STATE_TYPE,
                                     ec.REPORT_ROUNDS_KEY) or []) == 1,
              brief({"last": landed,
                     "report": commit.public() if commit else None}))

        # 坏 JSON → parse_error/error=json_not_found，报告照落
        store2, pc2, place2, item2 = make_store()
        gateway2, bus2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        llm2 = FakeLLM(raw="这不是 JSON。")
        run_hook(bus2, store2, llm2, gateway=gateway2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        rep2 = (prop2.ops[0]["value"][0]
                if prop2 is not None and prop2.ops else None)
        check("E06 坏 JSON 降级：parse_error/error=json_not_found、提案照产",
              prop2 is not None and isinstance(rep2, dict)
              and rep2.get("parse_error") == "json_not_found"
              and rep2.get("error") == "json_not_found"
              and rep2.get("llm_calls") == 1
              and rep2.get("claims") == []
              and llm2.calls == 1,
              brief(rep2))

        # 无 llm → no_llm，报告照落（仍经 builder）
        store3, pc3, place3, item3 = make_store()
        gateway3, bus3 = build(store3)
        scope3 = open_scope(gateway3, store3)
        run_hook(bus3, store3, None, gateway=gateway3)
        prop3 = scope3.proposals[0] if scope3.proposals else None
        rep3 = (prop3.ops[0]["value"][0]
                if prop3 is not None and prop3.ops else None)
        check("E06 无 LLM：error=no_llm、llm_calls=0、提案照产",
              prop3 is not None and isinstance(rep3, dict)
              and rep3.get("error") == "no_llm"
              and rep3.get("llm_calls") == 0
              and rep3.get("claims") == [],
              brief(rep3))

        # 空正文不产报告（由 E01 触发门覆盖；此处确认无 LLM 也不误触发）
        store4, pc4, place4, item4 = make_store()
        gateway4, bus4 = build(store4)
        scope4 = open_scope(gateway4, store4)
        before4 = snap(store4)
        run_hook(bus4, store4, None, gateway=gateway4, round_text="")
        check("E06 空正文 + 无 LLM：零提案、零写入（不误产 no_llm 报告）",
              scope4.proposals == [] and snap(store4) == before4
              and store4.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None,
              brief({"proposals": len(scope4.proposals)}))


# ============================================================
# E07 owner 审计
# ============================================================
def test_e07_owner_audit() -> None:
    print("-- E07 开关 1：owner 审计记在 entity_claim 名下 --")
    old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
    old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
    old_claim = bool(getattr(config, "ENTITY_CLAIM_ENABLED", False))
    state_access.reset_owner_registry()
    try:
        config.STATE_OWNER_AUDIT = True
        config.STATE_OWNER_ENFORCE = True
        config.ENTITY_CLAIM_ENABLED = True
        state_access.register_module_writes(MODULE_NAME, (ec.STATE_TYPE,))
        with env_switch("1"):
            store, pc, place, item = make_store()
            gateway, bus = build(store)
            scope = open_scope(gateway, store)
            state_access.take_owner_audit()    # 丢弃准备期旧审计
            llm = FakeLLM(payload(pc, place, item))
            run_hook(bus, store, llm, gateway=gateway)
            rep = gateway.commit_proposals(state=store, final_text="终稿。")
            recs = state_access.take_owner_audit()
            report_recs = [r for r in recs
                           if r.get("state_type") == ec.STATE_TYPE]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("E07 回执 writer/actor/tool 记在 entity_claim 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("E07 entity_claim set_data 审计归 entity_claim（无 violation）",
                  len(report_recs) >= 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in report_recs),
                  brief(report_recs))
            check("E07 提交后 report 落盘（owner 硬校验未拦）",
                  scope.status == "committed"
                  and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
                  is not None
                  and len(store.get_data(ec.STATE_TYPE,
                                         ec.REPORT_ROUNDS_KEY) or []) == 1,
                  brief({"proposals": len(scope.proposals),
                         "last": store.get_data(ec.STATE_TYPE,
                                                ec.REPORT_LAST_KEY)}))
    finally:
        config.STATE_OWNER_AUDIT = old_audit
        config.STATE_OWNER_ENFORCE = old_enforce
        config.ENTITY_CLAIM_ENABLED = old_claim
        state_access.reset_owner_registry()


# ============================================================
# E08 静态断言
# ============================================================
def test_e08_static_assertions() -> None:
    print("-- E08 静态断言：run_claim/_save_report 透传 builder / 钩子收口 / 双路径 / 文档 / 默认开关 --")
    source = (ROOT / "coc" / "entity_claim.py").read_text(encoding="utf-8")
    docs = (ROOT / "docs" / "TOOL-TWO-PHASE.md").read_text(encoding="utf-8")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")

    hook_fn = source.split("async def entity_claim_hook", 1)[1]
    begin_fn = source.split("def _begin_pre_persist_builder", 1)[1].split(
        "async def entity_claim_hook", 1)[0]
    run_fn = source.split("async def run_claim", 1)[1].split(
        "def _begin_pre_persist_builder", 1)[0]
    save = source.split("def _save_report", 1)[1].split(
        "def last_report", 1)[0]

    check("E08 run_claim 增加 builder 并透传 _save_report",
          "builder=None" in run_fn
          and "_save_report(state, report, builder=builder)" in run_fn,
          run_fn[:900])
    check("E08 pre_persist 钩子按需取 hook builder（hook='pre_persist'）",
          "def _begin_pre_persist_builder(ctx)" in source
          and "begin_hook_proposal" in begin_fn
          and 'hook="pre_persist"' in begin_fn
          and "module=MODULE_NAME" in begin_fn,
          begin_fn)
    check("E08 钩子绑定/透传/有 ops 才 system_record + 收口",
          "with tool_proposal.bind_builder(builder):" in hook_fn
          and "builder=builder" in hook_fn
          and "if builder.ops:" in hook_fn
          and "builder.add_system_record()" in hook_fn
          and "ctx.gateway.finish_hook_proposal(builder)" in hook_fn,
          hook_fn[:1600])
    check("E08 _save_report：builder 分支 rounds/last 只经 builder，无 builder 旧路径保留",
          'builder.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, [])' in save
          and 'builder.set_data(STATE_TYPE, REPORT_ROUNDS_KEY' in save
          and 'builder.set_data(STATE_TYPE, REPORT_LAST_KEY, report)' in save
          and 'state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, [])' in save
          and 'state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY' in save
          and 'state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, '
              'source=MODULE_NAME)' in save,
          save[:1800])
    check("E08 未新增 op / 工具 / schema（无 register_tool / append_event，hook 仍 1 个）",
          "register_tool(" not in source
          and "append_event" not in source
          and source.count("async def entity_claim_hook") == 1
          and "def entity_claim_hook" in source,
          "")
    check("E08 不改其他 pre_persist / game_loop 绑定（仍只 on_round_end）",
          "begin_hook_proposal" in gl
          and 'hook="pre_persist"' not in gl
          and "def entity_claim_hook" in source,
          "")
    check("E08 文档记录 entity_claim pre_persist 迁移",
          "entity_claim.pre_persist" in docs
          and "entity_claim pre_persist报告环" in docs
          and HOOK_TOOL in docs,
          "")
    check("E08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False
          and bool(getattr(config, "ENTITY_CLAIM_ENABLED", False)) is False,
          brief({"tp": os.environ.get("TOOL_TWO_PHASE_ENABLED"),
                 "claim": getattr(config, "ENTITY_CLAIM_ENABLED", None)}))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("entity_claim pre_persist 报告环两阶段迁移（entity_claim.pre_persist）：")
    test_e01_old_path()
    test_e02_hook_proposal_report()
    test_e03_read_own_write()
    test_e04_rollback()
    test_e05_system_record()
    test_e06_degradation()
    test_e07_owner_audit()
    test_e08_static_assertions()
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（只用临时目录）",
          _TREE_BEFORE is not None and after == _TREE_BEFORE,
          brief({"before": _TREE_BEFORE, "after": after}))
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
