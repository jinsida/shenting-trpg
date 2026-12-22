# -*- coding: utf-8 -*-
"""entity_coref pre_persist 报告环两阶段迁移验收
=======================================================================


覆盖
----
C01 开关 0 / 开关 1 无作用域 / 无 builder / 钩子 ctx 无 gateway 访问口 /
    触发门：旧直接路径（报告 rounds/last 直接落 StateStore、LLM 调用与 trace
    保留）；开关 1 无 builder 不产提案；
C02 开关 1：pre_persist 钩子提案进入同一作用域、提案期不落盘、提案字段与
    ops 正确（rounds/last 两次 set_data）、报告内容（mentions/counts/rates/
    entity_texts）、提交落盘、回执与 system_record 证据正确；
C03 开关 1：读己写（同作用域连续两次钩子读到前序 rounds/last 提案并追加）；
C04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、快照恢复）；
C05 开关 1：system_record 证据（草稿为空/无关仍可提交，不 evidence_missing）；
C06 开关 1：异常降级（LLM 抛异常 / 坏 JSON / 无 LLM / 空正文：钩子不抛、
    报告照落、error/parse_error 与 llm_calls 保留）；
C07 开关 1：owner 审计（提交写入 entity_coref 记在 entity_coref 名下、无 violation）；
C08 静态断言：run_coref/_save_report 透传 builder、report rounds/last 只经
    builder、pre_persist 钩子按需创建 builder 并绑定/收口、有 ops 才加
    system_record、无 builder 旧路径保留、未新增 op / 工具 / schema、文档记录、
    默认开关仍 0。

运行：``python -X utf8 -B tests/test_entity_coref_pre_persist_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED / ENTITY_COREF_ENABLED 缺省 0，关态 /
  无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做 span / entity_id / 先行词的客观校验与
  报告汇总，指认内容由 AI 给出；钩子只产提案，程序统一提交；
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
from coc import entity_coref as ec  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "entity_coref"
HOOK_TOOL = "hook__entity_coref__pre_persist"
SID = "s-entity-coref-pre-persist"
ROUND = 3
DRAFT = "林远站在大厅里，他手里握着黄铜钥匙。"
DRAFT2 = "林远站在大厅里，手里握着黄铜钥匙。"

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
def coref_switch(enabled: bool = True):
    """entity_coref 自身开关（ENTITY_COREF_ENABLED）。"""
    old = bool(getattr(config, "ENTITY_COREF_ENABLED", False))
    config.ENTITY_COREF_ENABLED = bool(enabled)
    try:
        yield
    finally:
        config.ENTITY_COREF_ENABLED = old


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
                 round_no=ROUND, gateway=_MISSING, is_ooc=False,
                 player_input=""):
        self.state = state
        self.bus = bus
        self.llm = llm
        self.round_text = round_text
        self.round_no = round_no
        self.is_ooc = is_ooc
        self.player_input = player_input
        self.llm_calls = 0
        if gateway is not _MISSING:
            self.gateway = gateway


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(round_no: int = ROUND):
    """建一个 place + 一个 PC + 一个 item；预注册报告类型并预热只读索引。

    预热 ``entity_coref.build_entity_index`` 触发的 entity_scan / entity_model
    懒注册扩展类型（读侧幂等 schema 注册），让后续「提案期不落盘」的快照对照
    只反映报告写入。
    """
    state_access.register_module_writes(MODULE_NAME, (ec.STATE_TYPE,))
    store = StateStore()
    store.register_type(ec.STATE_TYPE, version=1,
                        description="Entity/Coref 报告测试")
    store.set_round(round_no)
    store.create_entity("place", {"core": {"name": "大厅"}},
                        source="test")
    pc_id = store.create_entity("pc", {"core": {"name": "林远"}},
                                source="test")
    item_id = store.create_entity("item", {"core": {"name": "黄铜钥匙"}},
                                  source="test")
    ec.build_entity_index(store)
    return store, pc_id, item_id


def payload(pc_id: str, item_id: str, with_ref: bool = True) -> str:
    """合法 mentions：实体命中 + 代词经 antecedent_text 字面解析。"""
    mentions = [
        {"text": "林远", "span": None, "type": "person",
         "entity_id": pc_id, "alias_of": "", "confidence": 0.9,
         "evidence": "林远站在大厅里", "antecedent_text": "",
         "unresolved": False, "ambiguous": False},
        {"text": "黄铜钥匙", "span": None, "type": "item",
         "entity_id": item_id, "alias_of": "", "confidence": 0.8,
         "evidence": "他手里握着黄铜钥匙", "antecedent_text": "",
         "unresolved": False, "ambiguous": False},
    ]
    if with_ref:
        mentions.append(
            {"text": "他", "span": None, "type": "pronoun",
             "entity_id": "", "alias_of": "", "confidence": 0.7,
             "evidence": "他手里握着黄铜钥匙", "antecedent_text": "林远",
             "unresolved": False, "ambiguous": False})
    return json.dumps({"mentions": mentions}, ensure_ascii=False)


def build():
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
             is_ooc: bool = False, player_input: str = "") -> HookCtx:
    ctx = HookCtx(store, bus, llm=llm, round_text=round_text,
                  round_no=round_no, gateway=gateway, is_ooc=is_ooc,
                  player_input=player_input)
    asyncio.run(ec.entity_coref_hook(ctx))
    return ctx


def has_trace_event(bus: TraceBus, event: str, start: int = 0) -> bool:
    return any(t.get("module") == MODULE_NAME and t.get("event") == event
               for t in bus.current_trace()[start:])


# ============================================================
# C01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_c01_old_path() -> None:
    print("-- C01 开关 0 / 开关 1 无作用域 / 无 builder / 无 gateway：旧直接路径 --")
    with coref_switch(True), env_switch("0"):
        store, pc, item = make_store()
        gateway, bus = build()
        gateway.begin_round(session_id=SID, round_no=ROUND)
        llm = FakeLLM(payload(pc, item))
        before = snap(store)
        trace_before = len(bus.current_trace())
        ctx = run_hook(bus, store, llm, gateway=gateway)
        rep = store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        rounds = store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY)
        check("C01 开关 0：旧路径直接写报告 rounds/last、LLM 1 次、trace 保留",
              isinstance(rep, dict) and rep.get("round") == ROUND
              and len(rep.get("mentions") or []) == 3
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

    with coref_switch(True), env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store, pc, item = make_store()
        gateway, bus = build()
        gateway.begin_round(session_id=SID, round_no=ROUND)
        llm = FakeLLM(payload(pc, item))
        run_hook(bus, store, llm, gateway=gateway)
        rep = store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        check("C01 开关 1 无作用域：旧路径直写报告、不产提案/不提交",
              isinstance(rep, dict) and rep.get("round") == ROUND
              and len(rep.get("mentions") or []) == 3
              and len(store.get_data(ec.STATE_TYPE,
                                     ec.REPORT_ROUNDS_KEY) or []) == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None
              and llm.calls == 1,
              brief({"last": rep}))

        # 开关 1 有作用域、钩子 ctx 无 gateway 访问口 → 按需取 builder 得 None
        store3, pc3, item3 = make_store()
        gateway3, bus3 = build()
        scope3 = open_scope(gateway3, store3)
        llm3 = FakeLLM(payload(pc3, item3))
        run_hook(bus3, store3, llm3)          # 不传 gateway 字段
        rep3 = store3.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        check("C01 开关 1 有作用域但无 gateway 访问口：旧路径直写、不产提案",
              isinstance(rep3, dict) and rep3.get("round") == ROUND
              and len(store3.get_data(ec.STATE_TYPE,
                                      ec.REPORT_ROUNDS_KEY) or []) == 1
              and scope3 is not None and scope3.proposals == []
              and llm3.calls == 1,
              brief({"proposals": len(scope3.proposals) if scope3 else None,
                     "last": rep3}))

        # 开关 1 有作用域但直接调用 run_coref（无 builder）→ 旧路径直写
        store2, pc2, item2 = make_store()
        gateway2, bus2 = build()
        scope2 = open_scope(gateway2, store2)
        llm2 = FakeLLM(payload(pc2, item2))
        before2 = snap(store2)
        rep2 = asyncio.run(ec.run_coref(store2, "", DRAFT, ROUND, llm=llm2,
                                        bus=bus2))
        check("C01 开关 1 有作用域直接 run_coref（无 builder）：旧路径直写、不产提案",
              isinstance(rep2, dict) and rep2.get("round") == ROUND
              and len(rep2.get("mentions") or []) == 3
              and store2.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) == rep2
              and snap(store2) != before2
              and scope2 is not None and scope2.proposals == [],
              brief({"proposals": len(scope2.proposals) if scope2 else None,
                     "last": rep2}))

    # 触发门：开关关 / OOC / 空正文 / // 场外回应 / round<=0 零动作
    with coref_switch(False), env_switch("1"):
        store, pc, item = make_store()
        gateway, bus = build()
        scope = open_scope(gateway, store)
        llm = FakeLLM(payload(pc, item))
        before = snap(store)
        run_hook(bus, store, llm, gateway=gateway)
        check("C01 开关 0（ENTITY_COREF_ENABLED=0）：零 LLM、零写入、零提案",
              llm.calls == 0 and snap(store) == before
              and scope.proposals == []
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None,
              brief({"calls": llm.calls}))

    with coref_switch(True), env_switch("1"):
        store, pc, item = make_store()
        gateway, bus = build()
        scope = open_scope(gateway, store)
        llm = FakeLLM(payload(pc, item))
        before = snap(store)
        run_hook(bus, store, llm, gateway=gateway, is_ooc=True)
        run_hook(bus, store, llm, gateway=gateway, round_text="  ")
        run_hook(bus, store, llm, gateway=gateway, round_text="// 场外")
        run_hook(bus, store, llm, gateway=gateway, round_no=0)
        check("C01 触发门（OOC/空正文///场外/round<=0）：零 LLM、零写入、零提案",
              llm.calls == 0 and snap(store) == before
              and scope.proposals == []
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None,
              brief({"calls": llm.calls,
                     "proposals": len(scope.proposals)}))


# ============================================================
# C02 钩子提案 report rounds/last / 提交 / 字段 / 证据 / trace
# ============================================================
def test_c02_hook_proposal_report() -> None:
    print("-- C02 开关 1：pre_persist 钩子提案 report rounds/last / 提交 / 字段 --")
    with coref_switch(True), env_switch("1"):
        store, pc, item = make_store()
        gateway, bus = build()
        scope = open_scope(gateway, store)
        llm = FakeLLM(payload(pc, item))
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hook(bus, store, llm, gateway=gateway, player_input="我看看那把钥匙。")

        prop = scope.proposals[0] if scope.proposals else None
        expected_report = (prop.ops[0]["value"][0]
                           if prop is not None and prop.ops else None)
        expected_ops = [
            {"op": "set_data", "type": ec.STATE_TYPE, "key": "rounds",
             "value": [expected_report]},
            {"op": "set_data", "type": ec.STATE_TYPE, "key": "last",
             "value": expected_report},
        ]
        check("C02 提案期不落盘（快照不变、rounds/last 未写、1 个提案）",
              snap(store) == before
              and store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY) is None
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None
              and len(scope.proposals) == 1
              and llm.calls == 1,
              brief({"proposals": len(scope.proposals),
                     "last": store.get_data(ec.STATE_TYPE,
                                            ec.REPORT_LAST_KEY)}))
        check("C02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:pre_persist:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and prop.args == {"module": MODULE_NAME, "hook": "pre_persist"}
              and bool(prop.idempotency_key)
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        check("C02 提案 ops：rounds 追加 + last 覆盖（各一次 set_data）",
              prop is not None and prop.ops == expected_ops,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("C02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))
        check("C02 提案期 trace extract 保留",
              has_trace_event(bus, "extract", trace_before),
              brief(bus.current_trace()[trace_before:]))
        check("C02 报告内容：round/mentions/counts/rates/entity_texts 正确",
              isinstance(expected_report, dict)
              and expected_report.get("round") == ROUND
              and expected_report.get("input_len") > 0
              and expected_report.get("draft_len") == len(DRAFT)
              and expected_report.get("error") == ""
              and expected_report.get("parse_error") == ""
              and expected_report.get("llm_calls") == 1
              and len(expected_report.get("mentions") or []) == 3
              and expected_report.get("counts", {}).get("kept") == 3
              and expected_report.get("counts", {}).get("bound") == 3
              and expected_report.get("counts", {}).get("new_entity") == 0
              and expected_report.get("counts", {}).get("unresolved") == 0
              and expected_report.get("index_count") == 3
              and expected_report.get("bound_entity_ids")
              == [pc, item]
              and expected_report.get("rates", {}).get("span_locate") == 1.0
              and expected_report.get("rates", {}).get("ai_span") == 0.0
              and all(m.get("status") == "bound"
                      for m in expected_report.get("mentions") or []),
              brief(expected_report))

        rep = gateway.commit_proposals(state=store, final_text="终稿。")
        receipt = rep.committed[0] if rep and rep.committed else None
        landed = store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        check("C02 提交成功：report rounds/last 落盘、报告内容照落",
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
        check("C02 回执 writer/actor/tool/writes/证据正确",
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
# C03 读己写（同作用域第二次钩子读到前序 rounds）
# ============================================================
def test_c03_read_own_write() -> None:
    print("-- C03 开关 1：读己写（pre_persist 钩子 rounds 追加）--")
    with coref_switch(True), env_switch("1"):
        store, pc, item = make_store()
        gateway, bus = build()
        scope = open_scope(gateway, store)
        before1 = snap(store)
        llm1 = FakeLLM(payload(pc, item))
        run_hook(bus, store, llm1, gateway=gateway, round_text=DRAFT)
        hook1_unchanged = snap(store) == before1
        r1 = scope.proposals[0].ops[1]["value"] if scope.proposals else None
        before2 = snap(store)
        llm2 = FakeLLM(payload(pc, item, with_ref=False))
        run_hook(bus, store, llm2, gateway=gateway, round_text=DRAFT2)
        hook2_unchanged = snap(store) == before2
        r2 = scope.proposals[1].ops[1]["value"] if len(scope.proposals) > 1 \
            else None
        rounds_scope = scope.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY, [])
        check("C03 读己写：第二次钩子读到前序 rounds 提案并追加（rounds 2 条）",
              len(scope.proposals) == 2
              and all(p.tool == HOOK_TOOL for p in scope.proposals)
              and isinstance(r1, dict) and isinstance(r2, dict)
              and r1.get("draft_len") == len(DRAFT)
              and r2.get("draft_len") == len(DRAFT2)
              and r2.get("round") == ROUND
              and len(r2.get("mentions") or []) == 2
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
        check("C03 同批提交：两条报告按序落盘（rounds 2 条、last 第二条）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY)
              == [r1, r2]
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) == r2,
              brief({"last": store.get_data(ec.STATE_TYPE,
                                            ec.REPORT_LAST_KEY),
                     "report": rep.public() if rep else None}))


# ============================================================
# C04 回滚
# ============================================================
def test_c04_rollback() -> None:
    print("-- C04 开关 1：回滚（生成期 / 提交后 restore）--")
    with coref_switch(True), env_switch("1"):
        store, pc, item = make_store()
        gateway, bus = build()
        scope = open_scope(gateway, store)
        before = snap(store)
        llm = FakeLLM(payload(pc, item))
        run_hook(bus, store, llm, gateway=gateway)
        rep = gateway.rollback_proposals(restore=True)
        check("C04 生成期回滚：提案 expired、报告不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None
              and store.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY) is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("C04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：报告回到提交前
        store2, pc2, item2 = make_store()
        gateway2, bus2 = build()
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        llm2 = FakeLLM(payload(pc2, item2))
        run_hook(bus2, store2, llm2, gateway=gateway2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="终稿。")
        check("C04 前置：提交后 report 已落盘",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data(ec.STATE_TYPE,
                                  ec.REPORT_LAST_KEY) is not None
              and len(store2.get_data(ec.STATE_TYPE,
                                      ec.REPORT_ROUNDS_KEY) or []) == 1,
              brief({"report": rep_commit.public()
                     if rep_commit else None}))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("C04 提交后 restore 回滚：报告回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None
              and store2.get_data(ec.STATE_TYPE, ec.REPORT_ROUNDS_KEY) is None
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# C05 system_record 证据
# ============================================================
def test_c05_system_record() -> None:
    print("-- C05 开关 1：system_record 证据（草稿为空/无关仍可提交）--")
    with coref_switch(True), env_switch("1"):
        store, pc, item = make_store()
        gateway, bus = build()
        scope = open_scope(gateway, store)
        llm = FakeLLM(payload(pc, item))
        run_hook(bus, store, llm, gateway=gateway)
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        check("C05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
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
        check("C05 无叙事引文仍提交成功：rounds/last 落盘、不 evidence_missing",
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
# C06 报告内容 / 异常降级
# ============================================================
def test_c06_degradation() -> None:
    print("-- C06 开关 1：异常降级（LLM 异常 / 坏 JSON / 无 LLM / 空正文）--")
    with coref_switch(True), env_switch("1"):
        # LLM 抛异常 → 钩子不抛，报告照落（error=llm_exception），仍经 builder
        store, pc, item = make_store()
        gateway, bus = build()
        scope = open_scope(gateway, store)
        llm = FakeLLM(error=RuntimeError("boom"))
        run_hook(bus, store, llm, gateway=gateway)
        prop = scope.proposals[0] if scope.proposals else None
        rep = prop.ops[0]["value"][0] if prop is not None and prop.ops else None
        check("C06 LLM 异常降级：钩子不抛、提案照产、error 原文保留",
              prop is not None
              and isinstance(rep, dict)
              and rep.get("error") == "llm_exception:RuntimeError: boom"
              and rep.get("llm_calls") == 1
              and rep.get("mentions") == []
              and rep.get("counts", {}).get("parsed") == 0
              and llm.calls == 1
              and store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None,
              brief(rep))
        commit = gateway.commit_proposals(state=store, final_text="终稿。")
        landed = store.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY)
        check("C06 LLM 异常报告提交落盘（error/llm_calls/rounds 保留）",
              commit is not None and commit.rolled_back is False
              and isinstance(landed, dict)
              and landed.get("error") == "llm_exception:RuntimeError: boom"
              and landed.get("round") == ROUND
              and len(store.get_data(ec.STATE_TYPE,
                                     ec.REPORT_ROUNDS_KEY) or []) == 1,
              brief({"last": landed,
                     "report": commit.public() if commit else None}))

        # 坏 JSON → parse_error/error=json_not_found，报告照落
        store2, pc2, item2 = make_store()
        gateway2, bus2 = build()
        scope2 = open_scope(gateway2, store2)
        llm2 = FakeLLM(raw="这不是 JSON。")
        run_hook(bus2, store2, llm2, gateway=gateway2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        rep2 = (prop2.ops[0]["value"][0]
                if prop2 is not None and prop2.ops else None)
        check("C06 坏 JSON 降级：parse_error/error=json_not_found、提案照产",
              prop2 is not None and isinstance(rep2, dict)
              and rep2.get("parse_error") == "json_not_found"
              and rep2.get("error") == "json_not_found"
              and rep2.get("llm_calls") == 1
              and rep2.get("mentions") == []
              and llm2.calls == 1,
              brief(rep2))

        # 无 llm → no_llm，报告照落（仍经 builder）
        store3, pc3, item3 = make_store()
        gateway3, bus3 = build()
        scope3 = open_scope(gateway3, store3)
        run_hook(bus3, store3, None, gateway=gateway3)
        prop3 = scope3.proposals[0] if scope3.proposals else None
        rep3 = (prop3.ops[0]["value"][0]
                if prop3 is not None and prop3.ops else None)
        check("C06 无 LLM：error=no_llm、llm_calls=0、提案照产",
              prop3 is not None and isinstance(rep3, dict)
              and rep3.get("error") == "no_llm"
              and rep3.get("llm_calls") == 0
              and rep3.get("mentions") == [],
              brief(rep3))

        # 空正文不产报告（由 C01 触发门覆盖；此处确认无 LLM 也不误触发）
        store4, pc4, item4 = make_store()
        gateway4, bus4 = build()
        scope4 = open_scope(gateway4, store4)
        before4 = snap(store4)
        run_hook(bus4, store4, None, gateway=gateway4, round_text="")
        check("C06 空正文 + 无 LLM：零提案、零写入（不误产 no_llm 报告）",
              scope4.proposals == [] and snap(store4) == before4
              and store4.get_data(ec.STATE_TYPE, ec.REPORT_LAST_KEY) is None,
              brief({"proposals": len(scope4.proposals)}))


# ============================================================
# C07 owner 审计
# ============================================================
def test_c07_owner_audit() -> None:
    print("-- C07 开关 1：owner 审计记在 entity_coref 名下 --")
    old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
    old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
    old_coref = bool(getattr(config, "ENTITY_COREF_ENABLED", False))
    state_access.reset_owner_registry()
    try:
        config.STATE_OWNER_AUDIT = True
        config.STATE_OWNER_ENFORCE = True
        config.ENTITY_COREF_ENABLED = True
        state_access.register_module_writes(MODULE_NAME, (ec.STATE_TYPE,))
        with env_switch("1"):
            store, pc, item = make_store()
            gateway, bus = build()
            scope = open_scope(gateway, store)
            state_access.take_owner_audit()    # 丢弃准备期旧审计
            llm = FakeLLM(payload(pc, item))
            run_hook(bus, store, llm, gateway=gateway)
            rep = gateway.commit_proposals(state=store, final_text="终稿。")
            recs = state_access.take_owner_audit()
            report_recs = [r for r in recs
                           if r.get("state_type") == ec.STATE_TYPE]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("C07 回执 writer/actor/tool 记在 entity_coref 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("C07 entity_coref set_data 审计归 entity_coref（无 violation）",
                  len(report_recs) >= 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in report_recs),
                  brief(report_recs))
            check("C07 提交后 report 落盘（owner 硬校验未拦）",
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
        config.ENTITY_COREF_ENABLED = old_coref
        state_access.reset_owner_registry()


# ============================================================
# C08 静态断言
# ============================================================
def test_c08_static_assertions() -> None:
    print("-- C08 静态断言：run_coref/_save_report 透传 builder / 钩子收口 / 双路径 / 文档 / 默认开关 --")
    source = (ROOT / "coc" / "entity_coref.py").read_text(encoding="utf-8")
    docs = (ROOT / "docs" / "TOOL-TWO-PHASE.md").read_text(encoding="utf-8")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")

    hook_fn = source.split("async def entity_coref_hook", 1)[1]
    begin_fn = source.split("def _begin_pre_persist_builder", 1)[1].split(
        "async def entity_coref_hook", 1)[0]
    run_fn = source.split("async def run_coref", 1)[1].split(
        "def _begin_pre_persist_builder", 1)[0]
    save = source.split("def _save_report", 1)[1].split(
        "def last_report", 1)[0]

    check("C08 run_coref 增加 builder 并透传 _save_report",
          "builder=None" in run_fn
          and "_save_report(state, report, builder=builder)" in run_fn,
          run_fn[:900])
    check("C08 pre_persist 钩子按需取 hook builder（hook='pre_persist'）",
          "def _begin_pre_persist_builder(ctx)" in source
          and "begin_hook_proposal" in begin_fn
          and 'hook="pre_persist"' in begin_fn
          and "module=MODULE_NAME" in begin_fn,
          begin_fn)
    check("C08 钩子绑定/透传/有 ops 才 system_record + 收口",
          "with tool_proposal.bind_builder(builder):" in hook_fn
          and "builder=builder" in hook_fn
          and "if builder.ops:" in hook_fn
          and "builder.add_system_record()" in hook_fn
          and "ctx.gateway.finish_hook_proposal(builder)" in hook_fn,
          hook_fn[:1800])
    check("C08 _save_report：builder 分支 rounds/last 只经 builder，无 builder 旧路径保留",
          'builder.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, [])' in save
          and 'builder.set_data(STATE_TYPE, REPORT_ROUNDS_KEY' in save
          and 'builder.set_data(STATE_TYPE, REPORT_LAST_KEY, report)' in save
          and 'state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, [])' in save
          and 'state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY' in save
          and 'state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, '
              'source=MODULE_NAME)' in save,
          save[:1800])
    check("C08 未新增 op / 工具 / schema（无 register_tool / append_event，hook 仍 1 个）",
          "register_tool(" not in source
          and "append_event" not in source
          and source.count("async def entity_coref_hook") == 1
          and "def entity_coref_hook" in source,
          "")
    check("C08 不改其他 pre_persist / game_loop 绑定（仍只 on_round_end）",
          "begin_hook_proposal" in gl
          and 'hook="pre_persist"' not in gl
          and "def entity_coref_hook" in source,
          "")
    check("C08 文档记录 entity_coref pre_persist 迁移",
          "entity_coref.pre_persist" in docs
          and "entity_coref pre_persist报告环" in docs
          and HOOK_TOOL in docs,
          "")
    check("C08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False
          and bool(getattr(config, "ENTITY_COREF_ENABLED", False)) is False,
          brief({"tp": os.environ.get("TOOL_TWO_PHASE_ENABLED"),
                 "coref": getattr(config, "ENTITY_COREF_ENABLED", None)}))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("entity_coref pre_persist 报告环两阶段迁移（entity_coref.pre_persist）：")
    test_c01_old_path()
    test_c02_hook_proposal_report()
    test_c03_read_own_write()
    test_c04_rollback()
    test_c05_system_record()
    test_c06_degradation()
    test_c07_owner_audit()
    test_c08_static_assertions()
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
