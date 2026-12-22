# -*- coding: utf-8 -*-
"""时间流钩子两阶段迁移：time_flow.on_round_end 验收
============================================================================


覆盖
----
F01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/
    旧假 AI 无访问口：旧直接路径（直接读/写 clock.now、brief_streak，
    直接 append_event；强制推进 / 隐藏指令 / trace 保留）；开关 1 无 builder
    不产提案；
F02 开关 1：钩子提案进入同一作用域、提案期不落盘、提案字段与 ops 正确
    （clock.now / brief_streak / append_event）、提交落盘、回执 writer/actor/
    tool/writes/证据正确；
F03 开关 1：读己写（同作用域先走 gen__advance_time 工具提案，再走钩子：
    钩子经 builder 读到未提交的 clock.now，强制推进从“上午”推到“下午”；
    已提交 StateStore 不变；同批提交两条提案）；
F04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、快照恢复）；
F05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
F06 开关 1：owner 审计（提交写入 clock / event_log 记在 time_flow 名下、
    无 violation）；
F07 开关 1：连续短行动上限 / 隐藏指令【时间流逝】（priority=2）/ AI 报告
    advanced 重置连击 / 启发词未报告只 trace 不兜底推进保留；
F08 静态断言：on_round_end 有 builder 分支且 brief_streak / clock.now /
    _advance(builder) / set_data 只经 builder、无 builder 旧路径逐字保留、
    on_player_input 不改、不新增 op / 工具 / schema、集中清单
    EXPECTED_HOOK_TOOLS 与 ROUND1_HOOK_TOOLS 含 time_flow、默认开关仍 0。

运行：``python -X utf8 -B tests/test_time_flow_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态/无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交；时间由 AI 报告或
  连续短行动上限决定，不读输入内容兜底推进；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder / commit_round，
  不新增 op、不新增通用层；
· 盲 AI：不改工具 schema / 提示词 / 返回值。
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

from _proposal_tools import EXPECTED_HOOK_TOOLS, ROUND1_HOOK_TOOLS  # noqa: E402

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.time_flow import TimeFlow  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "time_flow"
TOOL_NAME = "gen__advance_time"
HOOK_TOOL = "hook__time_flow__on_round_end"
SID = "s-time-flow-hook"
ROUND = 1
NOW0 = {"day": 1, "slot": "清晨", "year_note": None, "season": None}
NOW1 = {"day": 1, "slot": "上午", "year_note": None, "season": None}
NOW2 = {"day": 1, "slot": "下午", "year_note": None, "season": None}
FORCE_DETAIL = "第1天 下午（连续短行动达到上限，强制推进）"

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 360) -> str:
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


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


class LegacyAI:
    """旧假 AI：无 current_proposal_builder 访问口。"""

    def inject_hidden_instruction(self, _content: str, priority: int = 2) -> None:
        return None


class FakeEngine:
    """只提供 _run_round_end_hooks 需要的属性；避免整机装配。"""

    def __init__(self, bus: ModuleBus, gateway: ToolGateway, store: StateStore):
        self.bus = bus
        self.gateway = gateway
        self._store = store
        self._asm = FakeAssembler()

    def module_ctx(self, module_name: str, session_id: str, round_no: int) -> ModuleContext:
        return ModuleContext(
            self._store,
            AIPrimitives(self.bus, self.gateway, self._asm, module_name),
            self.bus, session_id, round_no)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(*, brief_streak: int = 0,
               now: dict | None = None) -> StateStore:
    store = StateStore()
    store.set_round(ROUND)
    store.register_type("clock", version=1, description="时钟（测试）")
    store.set_data("clock", "now", dict(now or NOW0), source="test")
    store.set_data("clock", "brief_streak", brief_streak, source="test")
    return store


def build(store: StateStore, round_no: int = ROUND, *,
          register_tool: bool = False):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = TimeFlow()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
                        bus, SID, round_no)
    module._last_ctx = ctx
    if register_tool:
        bus.run_hook(module.name, "on_register", ctx)
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_hooks(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
              text: str = "推开门，屋里一片安静。",
              tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = ROUND) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


def drain(bus: ModuleBus) -> list[dict]:
    """取走并清空当前 session 的隐藏指令池（按 priority 升序）。"""
    return bus.arbitrate_constraints(session_id=SID)


def execute_tool(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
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


def forced_ops(now_after: dict) -> list[dict]:
    return [
        {"op": "set_data", "type": "clock", "key": "now", "value": now_after},
        {"op": "append_event", "actor": "时间流", "target": "时钟",
         "action": "时段推进",
         "detail": f"第{now_after['day']}天 {now_after['slot']}（连续短行动达到上限，强制推进）"},
        {"op": "set_data", "type": "clock", "key": "brief_streak", "value": 0},
    ]


# ============================================================
# F01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_f01_old_path() -> None:
    print("-- F01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store(brief_streak=2)
        gateway, bus, _module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, "推开门。", [])
        events = store.get_events()
        check("F01 开关 0：旧路径直接写 clock.now（清晨→上午）/ brief_streak=0 / append_event",
              store.get_data("clock", "now") == NOW1
              and store.get_data("clock", "brief_streak") == 0
              and len(events) == 1
              and events[0].get("actor") == "时间流"
              and events[0].get("target") == "时钟"
              and events[0].get("action") == "时段推进"
              and events[0].get("detail") == "第1天 上午（连续短行动达到上限，强制推进）"
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"now": store.get_data("clock", "now"),
                     "brief": store.get_data("clock", "brief_streak"),
                     "events": events}))
        cons = drain(bus)
        check("F01 开关 0：强制推进隐藏指令保留（priority=2 / 【时间流逝】）",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("kind") == "hidden"
              and cons[0].get("priority") == 2
              and "【时间流逝】世界时间已推进至第1天 上午" in cons[0].get("content", "")
              and "连续进行短行动" in cons[0].get("content", ""),
              brief(cons))
        check("F01 开关 0：advance trace 保留（module=time_flow / advance）",
              any(t.get("module") == MODULE_NAME and t.get("event") == "advance"
                  for t in bus.current_trace()[trace_before:]),
              brief(bus.current_trace()[trace_before:]))

        # 未达上限：只累加 brief_streak，不推进、不注入
        store_n = make_store(brief_streak=0)
        gateway_n, bus_n, _m_n, _c_n = build(store_n)
        gateway_n.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus_n, gateway_n, store_n, "看了看四周。", [])
        check("F01 开关 0：未达上限（0→1）不推进、无事件、无隐藏指令",
              store_n.get_data("clock", "now") == NOW0
              and store_n.get_data("clock", "brief_streak") == 1
              and store_n.get_events() == []
              and drain(bus_n) == [],
              brief({"now": store_n.get_data("clock", "now"),
                     "brief": store_n.get_data("clock", "brief_streak"),
                     "events": store_n.get_events()}))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store(brief_streak=2)
        gateway, bus, _module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus, gateway, store, "推开门。", [])
        check("F01 开关 1 无作用域：旧路径直接写 clock.now / brief_streak / event",
              store.get_data("clock", "now") == NOW1
              and store.get_data("clock", "brief_streak") == 0
              and len(store.get_events()) == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"now": store.get_data("clock", "now"),
                     "events": store.get_events()}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store(brief_streak=2)
        gateway2, bus2, module2, ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        with state_access.writer_scope(MODULE_NAME):
            module2.on_round_end(ctx2, "推开门。", [])
        check("F01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案",
              store2.get_data("clock", "now") == NOW1
              and store2.get_data("clock", "brief_streak") == 0
              and len(store2.get_events()) == 1
              and scope2 is not None and scope2.proposals == []
              and snap(store2) != before2,
              brief({"now": store2.get_data("clock", "now"),
                     "proposals": len(scope2.proposals) if scope2 else None}))

        # 旧假 AI 无 current_proposal_builder 访问口 → 旧路径
        store3 = make_store(brief_streak=2)
        gateway3, bus3, module3, _ctx3 = build(store3)
        ctx_legacy = ModuleContext(store3, LegacyAI(), bus3, SID, ROUND)
        gateway3.begin_round(session_id=SID, round_no=ROUND)
        with state_access.writer_scope(MODULE_NAME):
            module3.on_round_end(ctx_legacy, "旧假 AI。", [])
        check("F01 旧假 AI 无访问口：旧路径写 clock.now / brief_streak、无异常",
              store3.get_data("clock", "now") == NOW1
              and store3.get_data("clock", "brief_streak") == 0
              and len(store3.get_events()) == 1
              and gateway3.current_proposal_scope() is None,
              brief({"now": store3.get_data("clock", "now"),
                     "events": store3.get_events()}))


# ============================================================
# F02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_f02_proposal_and_commit() -> None:
    print("-- F02 开关 1：钩子提案同作用域 / 提交 / clock.now+brief_streak+event --")
    with env_switch("1"):
        store = make_store(brief_streak=2)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        draft = "门轴发出一声轻响，天光已经换了一个时段。"
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, draft, [])

        prop = scope.proposals[0] if scope.proposals else None
        check("F02 提案期不落盘（clock.now / brief_streak / event 未写、快照不变、1 个提案）",
              store.get_data("clock", "now") == NOW0
              and store.get_data("clock", "brief_streak") == 2
              and store.get_events() == []
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"now": store.get_data("clock", "now"),
                     "proposals": len(scope.proposals)}))
        check("F02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:on_round_end:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and int(prop.intent_id.rsplit(":", 1)[-1]) >= 1
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key),
              brief(prop.public() if prop else None))
        check("F02 提案 ops：clock.now + append_event + brief_streak（顺序不变）",
              prop is not None and prop.ops == forced_ops(NOW1)
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("F02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))
        check("F02 提案期作用域读己写可见新 clock.now / brief_streak；隐藏指令与 trace 保留",
              scope.get_data("clock", "now") == NOW1
              and scope.get_data("clock", "brief_streak") == 0
              and any("【时间流逝】世界时间已推进至第1天 上午" in c.get("content", "")
                      for c in drain(bus))
              and any(t.get("module") == MODULE_NAME and t.get("event") == "advance"
                      for t in bus.current_trace()[trace_before:]),
              brief({"scope_now": scope.get_data("clock", "now"),
                     "trace": bus.current_trace()[trace_before:]}))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        events = store.get_events()
        check("F02 提交成功：clock.now=上午 / brief_streak=0 / event 落盘、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("clock", "now") == NOW1
              and store.get_data("clock", "brief_streak") == 0
              and len(events) == 1
              and events[0].get("detail") == "第1天 上午（连续短行动达到上限，强制推进）"
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"now": store.get_data("clock", "now"),
                     "events": events,
                     "report": rep.public() if rep else None}))
        check("F02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [
                  {"op": "set_data", "type": "clock", "key": "now"},
                  {"op": "append_event", "actor": "时间流",
                   "target": "时钟", "action": "时段推进"},
                  {"op": "set_data", "type": "clock", "key": "brief_streak"},
              ]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# F03 读己写
# ============================================================
def test_f03_read_own_write() -> None:
    print("-- F03 开关 1：读己写（工具提案先写 clock.now，钩子从提案态续推）--")
    with env_switch("1"):
        store = make_store(brief_streak=2)
        gateway, bus, module, _ctx = build(store, register_tool=True)
        scope = open_scope(gateway, store)
        before = snap(store)

        res = execute_tool(gateway, {"action_type": "substantial",
                                     "reason": "调查房间"})
        tool_prop = scope.proposals[0] if scope.proposals else None
        check("F03 前置：工具提案写 clock.now=上午 + event，尚未落盘",
              res.get("advanced") is True
              and module._advance_count_this_round == 1
              and len(scope.proposals) == 1
              and tool_prop is not None and tool_prop.tool == TOOL_NAME
              and scope.get_data("clock", "now") == NOW1
              and store.get_data("clock", "now") == NOW0
              and store.get_events() == []
              and snap(store) == before,
              brief({"res": res,
                     "scope_now": scope.get_data("clock", "now"),
                     "proposals": len(scope.proposals)}))

        # 钩子不把工具调用结果当 advanced 传入，并保留上限连击=2：
        # 若经 builder 读己写看到工具未提交的“上午”，强制推进应为“下午”。
        run_hooks(bus, gateway, store, "木门后面是另一间屋子。", [])
        hook_prop = scope.proposals[1] if len(scope.proposals) > 1 else None
        expected = forced_ops(NOW2)
        check("F03 钩子读己写：从工具提案的“上午”续推到“下午”，事件/连击同经 builder",
              len(scope.proposals) == 2
              and hook_prop is not None
              and hook_prop.tool == HOOK_TOOL
              and hook_prop.ops == expected
              and scope.get_data("clock", "now") == NOW2
              and store.get_data("clock", "now") == NOW0
              and store.get_data("clock", "brief_streak") == 2
              and store.get_events() == []
              and any("世界时间已推进至第1天 下午" in c.get("content", "")
                      for c in drain(bus)),
              brief({"hook_ops": hook_prop.ops if hook_prop else None,
                     "scope_now": scope.get_data("clock", "now"),
                     "committed_now": store.get_data("clock", "now")}))

        rep = gateway.commit_proposals(
            state=store, final_text="木门后面是另一间屋子。")
        events = store.get_events()
        check("F03 同批提交：工具 + 钩子按序落盘，最终 clock.now=下午 / brief_streak=0 / 2 事件",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and [r.tool for r in rep.committed] == [TOOL_NAME, HOOK_TOOL]
              and all(r.writer == MODULE_NAME for r in rep.committed)
              and store.get_data("clock", "now") == NOW2
              and store.get_data("clock", "brief_streak") == 0
              and len(events) == 2
              and events[0].get("detail") == "第1天 上午（AI报告实质行动: 调查房间）"
              and events[1].get("detail") == FORCE_DETAIL,
              brief({"now": store.get_data("clock", "now"),
                     "events": events,
                     "report": rep.public() if rep else None}))


# ============================================================
# F04 回滚不落盘
# ============================================================
def test_f04_rollback() -> None:
    print("-- F04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store(brief_streak=2)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "推开门。", [])
        rep = gateway.rollback_proposals(restore=True)
        check("F04 生成期回滚：提案 expired、clock / 事件不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("clock", "now") == NOW0
              and store.get_data("clock", "brief_streak") == 2
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))

        store2 = make_store(brief_streak=2)
        gateway2, bus2, _m2, _c2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2, "推开门。", [])
        rep_commit = gateway2.commit_proposals(state=store2, final_text="推开门。")
        check("F04 前置：提交后 clock.now=上午 / brief_streak=0 / 1 事件已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("clock", "now") == NOW1
              and store2.get_data("clock", "brief_streak") == 0
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("F04 提交后 restore 回滚：clock / 事件回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("clock", "now") == NOW0
              and store2.get_data("clock", "brief_streak") == 2
              and store2.get_events() == []
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# F05 system_record 证据
# ============================================================
def test_f05_system_record() -> None:
    print("-- F05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store(brief_streak=0)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        round_scope.clear()
        run_hooks(bus, gateway, store, "", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("F05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and prop.ops == [{"op": "set_data", "type": "clock",
                                "key": "brief_streak", "value": 1}],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store,
                                       final_text="终稿正文与引文无关。")
        check("F05 无叙事引文仍提交成功：brief_streak 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("clock", "brief_streak") == 1
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "brief": store.get_data("clock", "brief_streak")}))


# ============================================================
# F06 owner 审计
# ============================================================
def test_f06_owner_audit() -> None:
    print("-- F06 开关 1：owner 审计记在 time_flow 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store = make_store(brief_streak=2)
            gateway, bus, _module, _ctx = build(store)
            scope = open_scope(gateway, store)
            draft = "推开门，天色已从清晨滑到上午。"
            run_hooks(bus, gateway, store, draft, [])
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            clock_recs = [r for r in recs if r.get("state_type") == "clock"]
            event_recs = [r for r in recs if r.get("state_type") == "event_log"]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("F06 回执 writer/actor/tool 记在 time_flow 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("F06 clock set_data 审计归 time_flow（now + brief_streak，无 violation）",
                  len(clock_recs) >= 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in clock_recs),
                  brief(clock_recs))
            check("F06 event_log append_event 审计归 time_flow（无 violation）",
                  len(event_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in event_recs),
                  brief(event_recs))
            check("F06 提交后 clock.now=上午 / brief_streak=0 / 1 事件（owner 硬校验未拦）",
                  scope.status == "committed"
                  and store.get_data("clock", "now") == NOW1
                  and store.get_data("clock", "brief_streak") == 0
                  and len(store.get_events()) == 1,
                  brief({"now": store.get_data("clock", "now"),
                         "events": store.get_events()}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# F07 强制推进 / 隐藏指令 / AI 报告 / 启发词 trace
# ============================================================
def test_f07_force_and_hidden() -> None:
    print("-- F07 开关 1：强制推进 / 隐藏指令 / AI 报告重置 / 启发词只 trace --")
    with env_switch("1"):
        # 下限：未达上限不强制、不注入
        store = make_store(brief_streak=1)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        run_hooks(bus, gateway, store, "看了看四周。", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("F07 连击 1→2 未达上限：只写 brief_streak=2，不推进/不注入",
              prop is not None
              and prop.ops == [{"op": "set_data", "type": "clock",
                                "key": "brief_streak", "value": 2}]
              and drain(bus) == []
              and store.get_events() == [],
              brief(prop.public() if prop else None))

        # 达上限：强制推进 + 隐藏指令 priority=2
        store2 = make_store(brief_streak=2)
        gateway2, bus2, module2, _ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        run_hooks(bus2, gateway2, store2, "又看了看四周。", [])
        cons = drain(bus2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        check("F07 连击 2→3 达上限：_advance(builder) 推进并注入【时间流逝】（priority=2）",
              prop2 is not None and prop2.ops == forced_ops(NOW1)
              and module2._brief_streak == 0
              and len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("kind") == "hidden"
              and cons[0].get("priority") == 2
              and "【时间流逝】世界时间已推进至第1天 上午" in cons[0].get("content", ""),
              brief({"ops": prop2.ops if prop2 else None,
                     "cons": cons}))

        # AI 报告 advanced：重置连击（0），不强制、不注入
        store3 = make_store(brief_streak=1)
        gateway3, bus3, module3, _ctx3 = build(store3)
        scope3 = open_scope(gateway3, store3)
        run_hooks(bus3, gateway3, store3, "我推门进入屋内。",
                  [{"name": TOOL_NAME, "result": {"advanced": True}}])
        prop3 = scope3.proposals[0] if scope3.proposals else None
        check("F07 AI 报告 advanced：连击重置为 0，不强制推进、不注入",
              prop3 is not None
              and prop3.ops == [{"op": "set_data", "type": "clock",
                                 "key": "brief_streak", "value": 0}]
              and module3._brief_streak == 0
              and drain(bus3) == []
              and store3.get_data("clock", "now") == NOW0,
              brief(prop3.public() if prop3 else None))

        # 启发词命中但 AI 未报告：只 trace，不兜底推进
        store4 = make_store(brief_streak=0)
        gateway4, bus4, module4, _ctx4 = build(store4)
        scope4 = open_scope(gateway4, store4)
        module4._last_heuristic_hit = True
        trace_before = len(bus4.current_trace())
        run_hooks(bus4, gateway4, store4, "我调查房间。", [])
        prop4 = scope4.proposals[0] if scope4.proposals else None
        check("F07 启发词命中未报告：只留 time_heuristic_unreported trace，不兜底推进",
              prop4 is not None
              and prop4.ops == [{"op": "set_data", "type": "clock",
                                 "key": "brief_streak", "value": 1}]
              and store4.get_data("clock", "now") == NOW0
              and store4.get_events() == []
              and any(t.get("module") == MODULE_NAME
                      and t.get("event") == "time_heuristic_unreported"
                      for t in bus4.current_trace()[trace_before:]),
              brief({"trace": bus4.current_trace()[trace_before:],
                     "ops": prop4.ops if prop4 else None}))


# ============================================================
# F08 静态断言
# ============================================================
def test_f08_static_assertions() -> None:
    print("-- F08 静态断言：双路径 / builder 只读写 / on_player_input 不改 / 集中清单 --")
    source = (ROOT / "coc" / "time_flow.py").read_text(encoding="utf-8")
    on_round_end = source.split("    def on_round_end", 1)[1].split(
        "    def _advance", 1)[0]
    on_player_input = source.split("    def on_player_input", 1)[1].split(
        "    def _hook_proposal", 1)[0]
    advance = source.split("    def _advance", 1)[1]
    hook_proposal = source.split("    def _hook_proposal", 1)[1].split(
        "    def on_round_end", 1)[0]
    schema_block = source.split("parameters={", 1)[1].split(
        "handler=advance_time", 1)[0]

    check("F08 on_round_end 有 builder 分支（经 _hook_proposal，brief_streak/now/_advance 走 builder）",
          "def _hook_proposal(self, ctx: ModuleContext):" in source
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in hook_proposal
          and "builder = self._hook_proposal(ctx)" in on_round_end
          and 'brief_streak = int(builder.get_data("clock", "brief_streak", 0) or 0)'
          in on_round_end
          and 'now = builder.get_data("clock", "now")' in on_round_end
          and 'self._advance(ctx, reason="连续短行动达到上限，强制推进",'
          in on_round_end
          and "builder=builder)" in on_round_end
          and 'builder.set_data("clock", "brief_streak", brief_streak)'
          in on_round_end)
    check("F08 builder 分支的 clock.now / append_event 只经 builder（_advance）",
          'builder.get_data("clock", "now")' in advance
          and 'builder.set_data("clock", "now", now)' in advance
          and 'builder.append_event("时间流", "时钟", "时段推进"' in advance
          and "if builder is not None:" in advance)
    check("F08 无 builder 旧路径逐字保留（直接读/写 ctx.state）",
          'brief_streak = int(ctx.state.get_data("clock", "brief_streak", 0) or 0)'
          in on_round_end
          and 'now = ctx.state.get_data("clock", "now")' in on_round_end
          and 'ctx.state.set_data("clock", "brief_streak", brief_streak, source=self.name)'
          in on_round_end
          and 'ctx.state.get_data("clock", "now")' in advance
          and 'ctx.state.set_data("clock", "now", now, source=self.name)' in advance
          and 'ctx.state.append_event("时间流", "时钟", "时段推进"' in advance)
    check("F08 AI 报告 / 连续短行动上限 / 隐藏指令 / trace 保留",
          'if tc.get("name") == "gen__advance_time":' in on_round_end
          and "self._ai_reported = True" in on_round_end
          and 'TUNABLE["time_flow"]["brief_action_limit"]' in on_round_end
          and "ctx.ai.inject_hidden_instruction(" in on_round_end
          and "【时间流逝】" in on_round_end
          and 'ctx.bus.trace(self.name, "time_heuristic_unreported"' in on_round_end
          and 'ctx.bus.trace(self.name, "advance"' in advance)
    check("F08 on_player_input 只注入叙事要求（不再 require_tool）",
          "current_proposal_builder" not in on_player_input
          and "builder" not in on_player_input
          and "ctx.ai.inject_hidden_instruction(" in on_player_input
          and "【时间上下文】" in on_player_input
          and 'ctx.ai.require_tool("gen__note_time_context")'
          not in on_player_input
          and "_asks_time_context(text)" in on_player_input)
    check("F08 不新增 op（钩子/_advance 只用 get_data/set_data/append_event）",
          all(name not in on_round_end
              for name in (".write_foundation(", ".update_entity(", ".add_tag(",
                           ".add_entity_entry(", ".set_placement(", ".apply_event(",
                           ".create_entity(", ".add_evidence(", ".add_system_record("))
          and all(name not in advance
                  for name in (".write_foundation(", ".update_entity(", ".add_tag(",
                               ".add_entity_entry(", ".set_placement(", ".apply_event(",
                               ".create_entity(", ".add_evidence(",
                               ".add_system_record(")))
    check("F08 工具 schema 未扩充（gen__advance_time 参数不变）",
          '"required": ["action_type"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block
          and 'enum": ["brief", "substantial", "long_travel"]' in schema_block)
    check("F08 集中清单 EXPECTED_HOOK_TOOLS / ROUND1_HOOK_TOOLS 含 time_flow",
          "hook__time_flow__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__time_flow__on_round_end" in ROUND1_HOOK_TOOLS
          and "hook__clue_chain__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__undercurrent__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__check_trigger__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__wild_reversal__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__world_update__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__consistency_check__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__world_update__on_round_end" not in ROUND1_HOOK_TOOLS,
          repr({"expected": EXPECTED_HOOK_TOOLS,
                "round1": ROUND1_HOOK_TOOLS}))
    check("F08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("时间流钩子两阶段迁移（time_flow.on_round_end）：")
    test_f01_old_path()
    test_f02_proposal_and_commit()
    test_f03_read_own_write()
    test_f04_rollback()
    test_f05_system_record()
    test_f06_owner_audit()
    test_f07_force_and_hidden()
    test_f08_static_assertions()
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
