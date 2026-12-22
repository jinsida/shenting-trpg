# -*- coding: utf-8 -*-
"""Phase 4 验收：world.time 迁入 RoundChangeSet / commit_round。

  1. world.time 由 KP 输出抽取（fact_proposal），quote 逐字校验；
  2. user_input 不能产时间事实；brief 不推进；substantial 1 时段；
     long_travel 跨轮（travel_remaining 持久）；单轮上限/同轮幂等；
  3. time writer 只在 commit_round 提交阶段调用一次；提交前零写；
     失败回滚并可在同 scope 重试；
  4. on_round_end 不再依赖 gen__advance_time 工具调用；brief_streak 强制推进保留；
  5. gen__advance_time 退出 KP 菜单/静态提示；内部 handler/gateway 直调保留；
  6. TOOL_TWO_PHASE_ENABLED 默认仍 0，不新建平行事务层。

运行：``python -X utf8 -B tests/test_time_round_changeset.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine import extract_route as er          # noqa: E402
from engine import tool_proposal as tp          # noqa: E402
from engine import state_access                 # noqa: E402
from engine.state_store import StateStore       # noqa: E402
from engine.tool_gateway import ToolGateway     # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc import time_flow as tf                 # noqa: E402
from coc.time_flow import TimeFlow              # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

NARRATIVE = "你沿街快步走向灯塔，天色渐渐亮了起来。"
QUOTE = "你沿街快步走向灯塔"
SID = "s-time-phase4"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 380) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


class _Child:
    def __init__(self, parent):
        self.parent = parent

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.parent.calls.append({"messages": messages, "tools": tools,
                                  "kwargs": kwargs})
        text = self.parent.text
        if text:
            yield {"type": "delta", "text": text}
        yield {"type": "finish_stop"}


class FakeLLM:
    def __init__(self, text: str = ""):
        self.text = text
        self.calls: list[dict] = []
        self.forks = []

    def fork(self):
        child = _Child(self)
        self.forks.append(child)
        return child

    async def stream_chat(self, *args, **kwargs):
        raise AssertionError("extract_route must use fork()")


class FakeBus:
    round_no = 1
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []
        self.constraints: list[dict] = []

    def is_enabled(self, module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **kwargs) -> None:
        self.constraints.append(dict(kwargs))


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


def make_state(slot: str = "清晨") -> StateStore:
    state = StateStore()
    state.register_type("clock")
    state.set_data("clock", "now", {
        "day": 1, "slot": slot, "year_note": None, "season": None})
    state.set_data("clock", "brief_streak", 0)
    state.set_round(1)
    return state


def make_scope(state: StateStore, *, round_no: int = 1,
               sid: str = SID) -> tp.ProposalScope:
    return tp.ProposalScope(session_id=sid, round_no=round_no,
                            state=state, rules=None)


def snap(state: StateStore) -> str:
    data = state.snapshot()
    data.pop("types", None)
    data.pop("audit", None)
    typed = data.get("typed_data")
    if isinstance(typed, dict):
        data["typed_data"] = {
            k: v for k, v in typed.items()
            if v not in ({}, [], "", None)
        }
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)


def raw_action(action_type: str, reason: str, quote: str = QUOTE) -> str:
    return json.dumps({"action_type": action_type, "reason": reason,
                       "quote": quote}, ensure_ascii=False)


def run_extract(state: StateStore, scope, raw: str, narrative: str = NARRATIVE,
                *, round_no: int = 1) -> dict:
    return asyncio.run(tf.extract_world_time(
        state, round_no, kp_text=narrative, llm=FakeLLM(raw),
        scope=scope, session_id=SID))


def time_props(scope) -> list:
    return [p for p in (getattr(scope, "proposals", ()) or ())
            if str(getattr(p, "event_type", "") or "") == "world.time"]


def counting_writer(calls: list):
    original = tf.apply_write

    def wrapped(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    return original, wrapped


# ============================================================
# T1 schema / authority / quote
# ============================================================
def test_schema_fact_only_and_quote() -> None:
    print("-- T1 world.time schema：fact_proposal only / 字段 / 引文 --")
    check("world.time schema 与 Router handler 已注册",
          er.WORLD_TIME_EVENT_TYPE == "world.time"
          and er.resolve_schema("world.time") is not None
          and er.default_router().has("world.time"),
          f"types={er.default_router().event_types()}")
    spec = er.resolve_schema("world.time")
    check("schema requires_fact_authority=True",
          spec is not None and spec.requires_fact_authority is True)
    src_u = er.Source.user_input(round=1, quote="我走向灯塔。")
    res_u = asyncio.run(er.extract_events(
        FakeLLM(raw_action("substantial", "前往灯塔", "我走向灯塔")),
        src_u, "world.time", context={"narrative": "我走向灯塔。"}))
    check("user_input 不能产时间事实（authority_denied）",
          not res_u.ok and res_u.error == "authority_denied"
          and not res_u.proposals,
          brief({"ok": res_u.ok, "error": res_u.error}))
    src_k = er.Source.kp_output(round=1, session=SID, quote=NARRATIVE)
    res_badq = asyncio.run(er.extract_events(
        FakeLLM(raw_action("substantial", "前往灯塔", "你飞到了灯塔")),
        src_k, "world.time", context={"narrative": NARRATIVE}))
    check("非逐字引文 → quote_not_verbatim，不产提案",
          not res_badq.ok and res_badq.parse_error == "quote_not_verbatim"
          and not res_badq.proposals,
          brief({"ok": res_badq.ok, "err": res_badq.parse_error}))
    res_no_reason = asyncio.run(er.extract_events(
        FakeLLM(raw_action("long_travel", "")), src_k, "world.time",
        context={"narrative": NARRATIVE}))
    check("long_travel 缺 reason → 不产提案",
          not res_no_reason.ok
          and res_no_reason.parse_error == "long_travel_reason_missing"
          and not res_no_reason.proposals,
          brief({"ok": res_no_reason.ok, "err": res_no_reason.parse_error}))
    res_ok = asyncio.run(er.extract_events(
        FakeLLM(raw_action("substantial", "前往灯塔")), src_k, "world.time",
        context={"narrative": NARRATIVE}))
    prop = res_ok.proposals[0] if res_ok.proposals else None
    check("KP 输出 → world.time fact_proposal（action_type/reason/quote）",
          res_ok.ok and prop is not None
          and prop.type == "world.time"
          and prop.payload.get("action_type") == "substantial"
          and prop.payload.get("reason") == "前往灯塔"
          and prop.payload.get("quote") == QUOTE
          and prop.source is not None
          and prop.source.source_kind == "kp_output"
          and prop.source.authority == "fact_proposal",
          brief(prop.to_dict() if prop else None))


# ============================================================
# T2 brief 不推进 / 提交前零写 / writer 只在 commit 调
# ============================================================
def test_brief_does_not_advance_and_precommit_zero_write() -> None:
    print("-- T2 brief 不推进；提交前零写；writer 只在 commit 调一次 --")
    state = make_state("清晨")
    scope = make_scope(state)
    before = snap(state)
    report = run_extract(state, scope, raw_action("brief", "环顾四周"))
    props = time_props(scope)
    check("brief 进 scope：fact_proposal + 唯一 time op；提交前零写",
          report.get("write", {}).get("proposed") is True
          and len(props) == 1
          and props[0].source_kind == "kp_output"
          and props[0].authority == "fact_proposal"
          and [op.get("op") for op in props[0].ops]
          == ["apply_time_action"]
          and snap(state) == before,
          brief({"write": report.get("write"),
                 "ops": props[0].ops if props else None}))
    calls: list = []
    original, wrapped = counting_writer(calls)
    tf.apply_write = wrapped
    try:
        rep = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        tf.apply_write = original
    check("brief 提交：writer 仅提交阶段调用一次；时间不推进、无事件",
          len(calls) == 1 and rep.rolled_back is False
          and len(rep.committed) == 1
          and (state.get_data("clock", "now") or {}).get("slot") == "清晨"
          and state.get_events() == []
          and snap(state) == before,
          brief({"calls": len(calls), "report": rep.public(),
                 "now": state.get_data("clock", "now")}))


# ============================================================
# T3 substantial 1 时段 / 提交 / 同轮幂等
# ============================================================
def test_substantial_one_slot_and_idempotent() -> None:
    print("-- T3 substantial 1 时段；提交前零写；提交；同轮幂等 --")
    state = make_state("清晨")
    scope = make_scope(state)
    before = snap(state)
    calls0: list = []
    original0, wrapped0 = counting_writer(calls0)
    tf.apply_write = wrapped0
    try:
        report = run_extract(state, scope, raw_action("substantial", "前往灯塔"))
    finally:
        tf.apply_write = original0
    check("抽取登记提案：提交前零写且 writer 未被调用",
          len(calls0) == 0 and snap(state) == before
          and report.get("write", {}).get("proposed") is True
          and len(time_props(scope)) == 1,
          brief({"calls": len(calls0), "write": report.get("write")}))
    calls: list = []
    original, wrapped = counting_writer(calls)
    tf.apply_write = wrapped
    try:
        rep = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        tf.apply_write = original
    receipt = rep.committed[0] if rep.committed else None
    rows = state.get_events()
    check("提交：writer 调一次；clock 清晨→上午；恰 1 条时段推进事件",
          len(calls) == 1 and rep.rolled_back is False
          and (state.get_data("clock", "now") or {}).get("slot") == "上午"
          and (state.get_data("clock", "now") or {}).get("day") == 1
          and len(rows) == 1 and rows[0].get("action") == "时段推进"
          and rows[0].get("round") == 1
          and "前往灯塔" in str(rows[0].get("detail") or ""),
          brief({"calls": len(calls), "now": state.get_data("clock", "now"),
                 "events": rows}))
    check("回执：fact_proposal / merge_key / writer=time_flow / advanced",
          receipt is not None
          and receipt.source_kind == "kp_output"
          and receipt.authority == "fact_proposal"
          and receipt.event_type == "world.time"
          and receipt.writer == "time_flow"
          and receipt.merge_key == (1, "time", "world")
          and bool(receipt.writes)
          and (receipt.writes[0].get("result") or {}).get("advanced") is True,
          brief(receipt.public() if receipt else None))
    after = snap(state)
    state.set_round(1)
    scope2 = make_scope(state)
    report2 = run_extract(state, scope2, raw_action("substantial", "再次出发"))
    check("同轮幂等：新 scope 同轮不再产提案、不二次推进",
          report2.get("skipped") == "round_idempotent"
          and not time_props(scope2)
          and snap(state) == after,
          brief({"skipped": report2.get("skipped"),
                 "write": report2.get("write")}))


# ============================================================
# T4 long_travel 跨轮
# ============================================================
def test_long_travel_cross_round() -> None:
    print("-- T4 long_travel 共 2 时段分两轮；travel_remaining 跨轮 --")
    state = make_state("清晨")
    scope1 = make_scope(state, round_no=1)
    report1 = run_extract(
        state, scope1, raw_action("long_travel", "从码头去邻镇"), round_no=1)
    rt1 = tp.commit_round(scope1, NARRATIVE, state=state)
    check("第 1 轮：推进 1 段、travel_remaining=1、未伪报完成",
          report1.get("write", {}).get("proposed") is True
          and rt1.rolled_back is False
          and (state.get_data("clock", "now") or {}).get("slot") == "上午"
          and state.get_data("clock", "travel_remaining") == 1
          and len(state.get_events()) == 1,
          brief({"now": state.get_data("clock", "now"),
                 "remaining": state.get_data("clock", "travel_remaining")}))
    state.set_round(2)
    scope2 = make_scope(state, round_no=2)
    before2 = snap(state)
    report2 = run_extract(
        state, scope2, raw_action("long_travel", "从码头去邻镇"), round_no=2)
    check("第 2 轮：提交前仍为上午 / remaining=1（零写）",
          snap(state) == before2
          and report2.get("write", {}).get("proposed") is True
          and (state.get_data("clock", "now") or {}).get("slot") == "上午"
          and state.get_data("clock", "travel_remaining") == 1,
          brief({"now": state.get_data("clock", "now"),
                 "remaining": state.get_data("clock", "travel_remaining")}))
    rt2 = tp.commit_round(scope2, NARRATIVE, state=state)
    receipt2 = rt2.committed[0] if rt2.committed else None
    result2 = ((receipt2.writes[0].get("result") or {})
               if receipt2 and receipt2.writes else {})
    check("第 2 轮提交：读回 remaining=1 → 完成并归 0；上午→下午；2 条事件",
          rt2.rolled_back is False
          and (state.get_data("clock", "now") or {}).get("slot") == "下午"
          and state.get_data("clock", "travel_remaining") == 0
          and len(state.get_events()) == 2
          and "长途旅行完成" in str(result2.get("note") or ""),
          brief({"now": state.get_data("clock", "now"),
                 "remaining": state.get_data("clock", "travel_remaining"),
                 "result": result2}))


# ============================================================
# T5 单轮上限（同 scope 第二次登记被拒）
# ============================================================
def test_single_round_limit() -> None:
    print("-- T5 单轮上限：同轮第二次时间提案不再推进 --")
    state = make_state("清晨")
    scope = make_scope(state)
    first = run_extract(state, scope, raw_action("substantial", "前往灯塔"))
    second = run_extract(state, scope, raw_action("substantial", "再去别处"))
    check("同 scope 第二次抽取：already_proposed、只留 1 个提案",
          first.get("write", {}).get("proposed") is True
          and second.get("write", {}).get("proposed") is False
          and second.get("skipped") == "already_proposed"
          and len(time_props(scope)) == 1,
          brief({"first": first.get("write"),
                 "second": second.get("write")}))
    rep = tp.commit_round(scope, NARRATIVE, state=state)
    check("提交后只推进 1 时段、1 条事件（单轮上限）",
          rep.rolled_back is False
          and (state.get_data("clock", "now") or {}).get("slot") == "上午"
          and len(state.get_events()) == 1,
          brief({"now": state.get_data("clock", "now"),
                 "events": state.get_events()}))


# ============================================================
# T6 失败回滚 + 同 scope 重试
# ============================================================
def test_commit_failure_rolls_back_and_retries() -> None:
    print("-- T6 提交失败恢复快照 + 同 scope 重试 --")
    state = make_state("清晨")
    scope = make_scope(state)
    run_extract(state, scope, raw_action("substantial", "前往灯塔"))
    before = snap(state)
    original = tf.apply_write

    def boom(*args, **kwargs):
        original(*args, **kwargs)          # 先真实写入，再模拟提交失败
        raise RuntimeError("simulated_time_writer_failure")

    tf.apply_write = boom
    try:
        failed = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        tf.apply_write = original
    prop = time_props(scope)[0] if time_props(scope) else None
    check("失败：rolled_back / 快照恢复 / 提案状态回退",
          failed.rolled_back is True
          and "RuntimeError: simulated_time_writer_failure" in failed.error
          and len(failed.committed) == 0
          and snap(state) == before
          and scope.status == "open" and scope.receipts == {}
          and prop is not None and prop.status == "proposed"
          and prop.receipt is None,
          brief({"report": failed.public(),
                 "now": state.get_data("clock", "now"),
                 "events": state.get_events()}))
    retry = tp.commit_round(scope, NARRATIVE, state=state)
    check("重试成功且只写一次：clock 上午 / 1 条事件",
          retry.rolled_back is False and len(retry.committed) == 1
          and (state.get_data("clock", "now") or {}).get("slot") == "上午"
          and len(state.get_events()) == 1,
          brief({"report": retry.public(),
                 "now": state.get_data("clock", "now")}))


# ============================================================
# T7 on_round_end 不依赖工具调用；brief_streak 强制推进保留
# ============================================================
def _hook_builder(scope, round_no: int, draft: str, label: str = "1"):
    return tp.ProposalBuilder(
        scope, tool="hook__time_flow__on_round_end",
        intent_id=f"hook:time_flow:on_round_end:r{round_no}:{label}",
        args={"module": "time_flow", "hook": "on_round_end"},
        writer="time_flow", call_seq=0, draft_text=draft)


def _ctx(state, bus, round_no: int = 1):
    ai = AIPrimitives(bus, ToolGateway(), FakeAssembler(), "time_flow")
    return ModuleContext(state, ai, bus, SID, round_no)


def test_round_end_uses_world_time_and_keeps_forced_advance() -> None:
    print("-- T7 on_round_end 依 world.time 提案；brief_streak 强制推进保留 --")
    # (a) world.time substantial 提案：不因工具调用为空而重复强制推进
    state = make_state("清晨")
    state.set_data("clock", "brief_streak", 2)
    state.set_round(1)
    scope = make_scope(state)
    run_extract(state, scope, raw_action("substantial", "前往灯塔"))
    bus = FakeBus()
    builder = _hook_builder(scope, 1, NARRATIVE)
    with tp.bind_builder(builder):
        TimeFlow().on_round_end(_ctx(state, bus, 1), NARRATIVE, [])
    if builder.ops:
        builder.add_system_record()
        scope.add_proposal(builder.build())
    hook_ops = list(builder.ops)
    rep = tp.commit_round(scope, NARRATIVE, state=state)
    check("world.time 推进已报告：连击清零、不二次强制推进（仅 1 时段）",
          rep.rolled_back is False
          and any(op.get("op") == "set_data"
                  and op.get("key") == "brief_streak"
                  and op.get("value") == 0 for op in hook_ops)
          and (state.get_data("clock", "now") or {}).get("slot") == "上午"
          and len(state.get_events()) == 1,
          brief({"hook_ops": hook_ops,
                 "now": state.get_data("clock", "now"),
                 "events": state.get_events()}))

    # (b) 无 world.time 提案、连续短行动达上限 → 强制推进仍保留
    state2 = make_state("清晨")
    state2.set_data("clock", "brief_streak", 2)
    state2.set_round(1)
    scope2 = make_scope(state2)
    bus2 = FakeBus()
    builder2 = _hook_builder(scope2, 1, "你看了看四周。")
    with tp.bind_builder(builder2):
        TimeFlow().on_round_end(_ctx(state2, bus2, 1), "你看了看四周。", [])
    if builder2.ops:
        builder2.add_system_record()
        scope2.add_proposal(builder2.build())
    forced_ops = list(builder2.ops)
    rep2 = tp.commit_round(scope2, "你看了看四周。", state=state2)
    check("连续短行动达上限：强制推进提案 + 隐藏指令【时间流逝】保留",
          rep2.rolled_back is False
          and any(op.get("op") == "set_data"
                  and op.get("type") == "clock"
                  and op.get("key") == "now" for op in forced_ops)
          and any(op.get("op") == "append_event" for op in forced_ops)
          and (state2.get_data("clock", "now") or {}).get("slot") == "上午"
          and state2.get_data("clock", "brief_streak") == 0
          and len(state2.get_events()) == 1
          and any("【时间流逝】" in str(c.get("content") or "")
                  for c in bus2.constraints),
          brief({"forced_ops": forced_ops,
                 "now": state2.get_data("clock", "now"),
                 "constraints": bus2.constraints}))


# ============================================================
# T8 用户输入隐藏提示 / 菜单 / static / flag
# ============================================================
def test_hidden_hint_menu_static_and_flags() -> None:
    print("-- T8 隐藏提示无工具要求；菜单无 gen__advance_time；static；flag --")
    bus = FakeBus()
    ctx = SimpleNamespace(
        ai=AIPrimitives(bus, ToolGateway(), FakeAssembler(), "time_flow"),
        bus=bus)
    state = make_state("清晨")
    state.set_round(1)
    before = snap(state)
    TimeFlow().on_player_input(ctx, "我前往码头调查。")
    hints = [str(c.get("content") or "") for c in bus.constraints]
    check("on_player_input 隐藏提示不再要求调用 advance_time；不写状态",
          any("【时间感应】" in h for h in hints)
          and all("advance_time" not in h for h in hints)
          and snap(state) == before,
          brief({"hints": hints}))

    # 菜单：构建真实引擎（Temp saves）；TimeFlow 注册工具但 KP 菜单剔除
    from coc.assembly import build_coc_engine  # noqa: E402
    from engine.llm_client import LLMClient  # noqa: E402
    from engine.game_loop import (  # noqa: E402
        _KP_RETIRED_HIDDEN_TOOLS, _KP_RUNTIME_BLOCKED_TOOLS)

    with tempfile.TemporaryDirectory(prefix="time-menu-") as tmp:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=None,
                          error_hints=config.ERROR_HINTS),
            saves_dir=tmp)
        mod = TimeFlow()
        mod.default_enabled = True
        engine.register_module(mod)
        menu = [str(((t or {}).get("function") or {}).get("name") or "")
                for t in engine.kp_tools()]
        check("gen__advance_time 退出 KP 菜单；内部 handler/gateway 直调保留",
              "gen__advance_time" not in menu
              and engine.gateway.has_tool("gen__advance_time")
              and "gen__advance_time" in _KP_RETIRED_HIDDEN_TOOLS
              and "gen__advance_time" in _KP_RUNTIME_BLOCKED_TOOLS,
              brief({"menu": menu,
                     "has_tool": engine.gateway.has_tool("gen__advance_time")}))

    prom = (ROOT / "prompts" / "kp_general.txt").read_text(encoding="utf-8")
    recheck = (ROOT / "prompts" / "kp_general_recheck.txt").read_text(
        encoding="utf-8")
    check("kp_general / recheck 无 advance_time/note_time_context 操作说明（static 不留工具操作段）",
          "advance_time" not in prom and "advance_time" not in recheck
          and "note_time_context" not in prom
          and "note_time_context" not in recheck
          and "【工具调用】" not in prom
          and "【工具调用】" not in recheck
          and "季节/年份在叙事中写清即可" not in recheck,
          brief({"general_has": "advance_time" in prom,
                 "recheck_has": "advance_time" in recheck,
                 "note_time_general": "note_time_context" in prom,
                 "note_time_recheck": "note_time_context" in recheck}))
    check("TOOL_TWO_PHASE_ENABLED 缺省仍 0、环境未残留",
          tp.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False
          and os.environ.get("TOOL_TWO_PHASE_ENABLED") is None,
          f"env={os.environ.get('TOOL_TWO_PHASE_ENABLED')!r}")


# ============================================================
# T9 game_loop 端到端：KP 输出后抽取 → 本轮 min scope → 提交 → 回填
# ============================================================
def test_game_loop_extracts_and_backfills() -> None:
    print("-- T9 game_loop：KP 输出后抽取 world.time → commit → 回填 --")
    from coc.assembly import build_coc_engine  # noqa: E402
    from coc.module_registry import MODULE_CLASSES  # noqa: E402
    from engine.llm_client import LLMClient  # noqa: E402

    flags = ("COC_STRICT_COMMIT", "COC_DICE_RECHECK", "INTENT_ROUTER",
             "ENTITY_SCAN_ENABLED", "LOC_INTENT_PIPELINE",
             "LOCATION_SCENE_GRAPH_ENABLED")
    saved = {name: getattr(config, name, None) for name in flags}
    narrative = "你沿街快步走向灯塔，天色渐渐亮了起来。"
    quote = "你沿街快步走向灯塔"
    raw = json.dumps({"action_type": "substantial", "reason": "前往灯塔",
                      "quote": quote}, ensure_ascii=False)
    main_prompts: list[str] = []

    def backend(client, messages):
        blob = "\n".join(str(m.get("content") or "") for m in messages)
        if "时间消耗抽取器" in blob:
            async def _time():
                async for ev in client.emit(raw):
                    yield ev
            return _time()
        last_user = ""
        for m in reversed(messages or []):
            if m.get("role") == "user":
                last_user = str(m.get("content") or "")
                break
        if "我走向灯塔" in last_user and "【KP 叙事】" not in blob:
            main_prompts.append(blob)

            async def _main():
                async for ev in client.emit(narrative):
                    yield ev
            return _main()

        async def _empty():
            yield {"type": "finish_stop"}
        return _empty()

    try:
        # 隔离无关后台调用：只验证 world.time 一轮接线（不改产品默认值，
        # 测试结束 restore）。
        config.COC_STRICT_COMMIT = False
        config.COC_DICE_RECHECK = False
        config.INTENT_ROUTER = False
        config.ENTITY_SCAN_ENABLED = False
        config.LOC_INTENT_PIPELINE = False
        config.LOCATION_SCENE_GRAPH_ENABLED = False
        with tempfile.TemporaryDirectory(prefix="time-e2e-") as tmp:
            engine = build_coc_engine(
                llm=LLMClient(mock_backend=backend,
                              error_hints=config.ERROR_HINTS),
                saves_dir=tmp)
            for cls in MODULE_CLASSES:
                mod = cls()
                mod.default_enabled = True
                engine.register_module(mod)
            engine.get_module("module_config_parser").load_config()
            stats = engine.rules.roll_stats()
            sid = engine.new_game({
                "name": "林远", "age": 27, "gender": "男",
                "bg": "来查访叔父死因的记者",
                "attributes": stats["attributes"],
                "skills": {**engine.rules.cfg["skills"]["defaults"],
                           "侦查": 50, "聆听": 50},
            })
            before = dict(engine.state.get_data("clock", "now", {}) or {})
            events = []

            async def _run():
                async for ev in engine.process_round(sid, "我走向灯塔。"):
                    events.append(ev)
            asyncio.run(_run())
            after = dict(engine.state.get_data("clock", "now", {}) or {})
            slots = list(config.TUNABLE["time_flow"]["slots"])
            _bi = slots.index(before.get("slot")) if before.get("slot") in slots else 0
            expect_slot = slots[(_bi + 1) % len(slots)]
            schema_rep = engine._last_time_schema_report or {}
            commit_rep = engine._last_time_commit_report or {}
            check("process_round：抽取登记→提交推进 1 时段→报告回填",
                  "done" in [e.get("type") for e in events]
                  and after.get("slot") == expect_slot
                  and (schema_rep.get("write") or {}).get("proposed") is True
                  and (commit_rep.get("write") or {}).get("advanced") is True
                  and (commit_rep.get("commit") or {}).get("rolled_back") is False
                  and any(e.get("action") == "时段推进"
                          for e in engine.state.get_events()),
                  brief({"before": before, "after": after,
                         "schema_write": schema_rep.get("write"),
                         "commit": commit_rep.get("commit")}))
            main_blob = "\n".join(main_prompts)
            check("本轮叙事按当前时间生成；新时间只进下一轮投影（不伪报）",
                  bool(main_prompts)
                  and f"时间：第1天 {before.get('slot')}" in main_blob
                  and f"时间：第1天 {expect_slot}" not in main_blob,
                  brief({"before": before, "expect_slot": expect_slot,
                         "main_prompts": len(main_prompts),
                         "has_before": f"时间：第1天 {before.get('slot')}"
                                       in main_blob,
                         "has_new": f"时间：第1天 {expect_slot}"
                                    in main_blob}))
    finally:
        for name, val in saved.items():
            if val is not None:
                setattr(config, name, val)


def main() -> int:
    state_access.register_module_writes("time_flow", TimeFlow.writes)
    print("Phase 4 world.time → RoundChangeSet / commit_round：")
    test_schema_fact_only_and_quote()
    test_brief_does_not_advance_and_precommit_zero_write()
    test_substantial_one_slot_and_idempotent()
    test_long_travel_cross_round()
    test_single_round_limit()
    test_commit_failure_rolls_back_and_retries()
    test_round_end_uses_world_time_and_keeps_forced_advance()
    test_hidden_hint_menu_static_and_flags()
    test_game_loop_extracts_and_backfills()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
