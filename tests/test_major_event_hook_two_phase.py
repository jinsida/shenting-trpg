# -*- coding: utf-8 -*-
"""on_player_input 钩子两阶段迁移：major_event.on_player_input 验收
================================================================================


覆盖
----
P01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）：
    旧直接路径（major_event.current 直写、_burst 直写 + 事件、隐藏指令 /
    route / trace 保留、无提案）；
P02 开关 1：on_player_input 钩子提案进入同一作用域、提案期不落盘、提交
    major_event.current + 爆发事件、提案/回执字段与证据正确；
P03 开关 1：读己写（前序提案写 major_event.current / undercurrent.pressure，
    钩子读到前序提案视图并推进状态机）；
P04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘）；
P05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
P06 开关 1：owner 审计（提交写入记在 major_event 名下、无 violation）；
P07 开关 1：阶段推进（预兆 / 爆发 / 收束 / 冷却 / 无）/ 注入 / bus route /
    trace；
P08 静态断言：major_event 双路径、on_register / 工具 handler 不改、
    无新 op / 工具 / schema、开关缺省 0、目标树卫生。

运行：``python -X utf8 -B tests/test_major_event_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：程序只推进客观阶段并注入提示，不代拟剧情名；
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
from coc.major_event import MajorEvent  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "major_event"
HOOK_TOOL = "hook__major_event__on_player_input"
SID = "s-major-event-hook"
PLAYER_INPUT = "我环顾四周。"
BASE_CURRENT = {
    "stage": "预兆", "name": "异变", "scale": "中",
    "stage_round": 1, "cooldown_until": 0,
}

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 480) -> str:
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


class FakeEngine:
    """只提供 _run_player_input_hooks 需要的属性；避免整机装配。"""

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


def make_store() -> StateStore:
    store = StateStore()
    store.set_round(1)
    store.register_type("undercurrent", version=1,
                        description="暗流压力（测试）")
    return store


def build(store: StateStore):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = MajorEvent()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
                        bus, SID, 1)
    module._last_ctx = ctx
    bus.run_hook(module.name, "on_register", ctx)
    return gateway, bus, module, ctx


def seed(store: StateStore, *, current=None, pressure: float = 0.0,
         pc: bool = False) -> str:
    store.set_data("undercurrent", "pressure", pressure, source="test")
    if current is not None:
        store.set_data("major_event", "current", current, source="test")
    if pc:
        return store.create_entity("pc", {"core": {"name": "测试PC"}}, source="test")
    return ""


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_player_input(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
                     text: str = PLAYER_INPUT, session_id: str = SID,
                     round_no: int = 1) -> None:
    asyncio.run(Engine._run_player_input_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text))


def drain(bus: ModuleBus) -> list[dict]:
    """取走并清空当前 session 的隐藏指令池（按 priority 升序）。"""
    return bus.arbitrate_constraints(session_id=SID)


def module_traces(bus: ModuleBus, event: str = "") -> list[dict]:
    return [t for t in bus.current_trace()
            if t.get("module") == MODULE_NAME
            and (not event or t.get("event") == event)]


def hook_case(*, current=None, pressure: float = 0.0, round_no: int = 1,
              pc: bool = False, text: str = PLAYER_INPUT):
    """开关 1 下的单次钩子场景：返回 store/gateway/scope/提案/注入/route/trace。"""
    store = make_store()
    gateway, bus, _module, _ctx = build(store)
    store.set_round(round_no)
    pc_id = seed(store, current=current, pressure=pressure, pc=pc)
    routes: list[dict] = []
    orig_route = bus.route

    def _spy(msg):
        routes.append(msg)
        return orig_route(msg)

    bus.route = _spy
    scope = open_scope(gateway, store, round_no=round_no)
    before = snap(store)
    run_player_input(bus, gateway, store, text=text, round_no=round_no)
    cons = drain(bus)
    prop = scope.proposals[0] if scope.proposals else None
    return {"store": store, "gateway": gateway, "bus": bus, "scope": scope,
            "prop": prop, "cons": cons, "routes": routes, "before": before,
            "pc_id": pc_id}


def burst_ops(stage_round: int, name: str = "异变") -> list[dict]:
    return [
        {"op": "set_data", "type": "major_event", "key": "current",
         "value": {"stage": "爆发", "name": name, "scale": "中",
                   "stage_round": stage_round, "cooldown_until": 0}},
        {"op": "append_event", "actor": "重大变故", "target": "世界",
         "action": "爆发", "detail": name},
    ]


def has_event(store: StateStore, action: str, detail: str = "") -> bool:
    return any(e.get("action") == action
               and (not detail or e.get("detail") == detail)
               for e in store.get_events())


# ============================================================
# P01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_p01_old_path() -> None:
    print("-- P01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        store.set_round(1)
        seed(store, current=dict(BASE_CURRENT), pressure=75.0)
        before = snap(store)
        run_player_input(bus, gateway, store)
        cons = drain(bus)
        check("P01 开关 0：旧路径直接写 major_event.current=爆发 + 爆发事件、无提案",
              before != snap(store)
              and (store.get_data("major_event", "current") or {}).get("stage") == "爆发"
              and has_event(store, "爆发", "异变")
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": store.get_data("major_event", "current")}))
        check("P01 开关 0：爆发隐藏指令（priority=1）与 burst trace 保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 1
              and "【重大变故·爆发】「异变」" in cons[0].get("content", "")
              and any(t.get("event") == "burst"
                      and "「异变」爆发" in t.get("detail", "")
                      for t in module_traces(bus, "burst")),
              brief({"cons": cons, "trace": module_traces(bus, "burst")}))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        gateway, bus, module, ctx = build(store)
        store.set_round(1)
        seed(store, current=dict(BASE_CURRENT), pressure=75.0)
        run_player_input(bus, gateway, store)
        drain(bus)
        check("P01 开关 1 无作用域：旧路径直接写 major_event=爆发、无提案",
              (store.get_data("major_event", "current") or {}).get("stage") == "爆发"
              and has_event(store, "爆发", "异变")
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": store.get_data("major_event", "current")}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        store2.set_round(1)
        seed(store2, current=dict(BASE_CURRENT), pressure=75.0)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        module2.on_player_input(ctx2, PLAYER_INPUT)
        cons2 = drain(bus2)
        check("P01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案",
              before2 != snap(store2)
              and (store2.get_data("major_event", "current") or {}).get("stage") == "爆发"
              and has_event(store2, "爆发", "异变")
              and scope2 is not None and scope2.proposals == []
              and len(cons2) == 1
              and cons2[0].get("priority") == 1
              and "【重大变故·爆发】「异变」" in cons2[0].get("content", "")
              and any(t.get("event") == "burst"
                      for t in module_traces(bus2, "burst")),
              brief({"current": store2.get_data("major_event", "current"),
                     "proposals": len(scope2.proposals) if scope2 else None,
                     "cons": cons2}))


# ============================================================
# P02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_p02_proposal_and_commit() -> None:
    print("-- P02 开关 1：on_player_input 钩子提案同作用域 / 提交 major_event.current + event --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_round(1)
        pc_id = seed(store, current=dict(BASE_CURRENT), pressure=75.0, pc=True)
        routes: list[dict] = []
        orig_route = bus.route

        def _spy(msg):
            routes.append(msg)
            return orig_route(msg)

        bus.route = _spy
        scope = open_scope(gateway, store)
        before = snap(store)
        run_player_input(bus, gateway, store)
        cons = drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        check("P02 提案期不落盘（major_event.current 未写、快照不变、1 个提案）",
              (store.get_data("major_event", "current") or {}).get("stage") == "预兆"
              and snap(store) == before
              and not has_event(store, "爆发")
              and len(scope.proposals) == 1,
              brief({"current": store.get_data("major_event", "current"),
                     "proposals": len(scope.proposals)}))
        check("P02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:on_player_input:r1:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and int(prop.intent_id.rsplit(":", 1)[-1]) >= 1
              and prop.args == {"module": MODULE_NAME, "hook": "on_player_input"}
              and bool(prop.idempotency_key),
              brief(prop.public() if prop else None))
        check("P02 提案 ops 写 major_event.current + 爆发事件（仅 set_data / append_event）",
              prop is not None
              and prop.ops == burst_ops(1)
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("P02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))
        check("P02 爆发隐藏指令（priority=1）/ bus route / burst trace 保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 1
              and "【重大变故·爆发】「异变」" in cons[0].get("content", "")
              and any(r.get("from") == MODULE_NAME and r.get("to") == "*"
                      and r.get("type") == "event_burst"
                      and r.get("payload") == {"name": "异变", "round": 1,
                                               "pc_id": pc_id}
                      for r in routes)
              and any(t.get("event") == "burst"
                      and "「异变」爆发" in t.get("detail", "")
                      for t in module_traces(bus, "burst")),
              brief({"cons": cons, "routes": routes,
                     "trace": module_traces(bus, "burst")}))

        rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
        receipt = rep.committed[0] if rep and rep.committed else None
        check("P02 提交成功：major_event.current=爆发 + 事件落盘、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and (store.get_data("major_event", "current") or {}).get("stage") == "爆发"
              and has_event(store, "爆发", "异变")
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"current": store.get_data("major_event", "current"),
                     "report": rep.public() if rep else None}))
        check("P02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [
                  {"op": "set_data", "type": "major_event", "key": "current"},
                  {"op": "append_event", "actor": "重大变故", "target": "世界",
                   "action": "爆发"},
              ]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# P03 读己写：同作用域前序提案
# ============================================================
def test_p03_read_own_write() -> None:
    print("-- P03 开关 1：读己写（前序提案 major_event.current / undercurrent.pressure）--")
    with env_switch("1"):
        # 1) major_event.current：前序提案 预兆/stage_round=1，基线无，
        #    第 3 轮 rounds_in=2 → 读到前序阶段并爆发
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_round(3)
        seed(store, current=None, pressure=0.0)
        scope = open_scope(gateway, store, round_no=3)
        prior = gateway.begin_hook_proposal(module=MODULE_NAME, hook="on_player_input")
        prior.set_data("major_event", "current", {
            "stage": "预兆", "name": "前序变故", "scale": "中",
            "stage_round": 1, "cooldown_until": 0})
        prior.add_system_record()
        gateway.finish_hook_proposal(prior)
        run_player_input(bus, gateway, store, round_no=3)
        cons = drain(bus)
        props = list(scope.proposals)
        check("P03 读己写：major_event.current 读前序提案（预兆），第 3 轮推进爆发",
              len(props) == 2
              and props[1].ops == burst_ops(3, name="前序变故")
              and store.get_data("major_event", "current") is None
              and not has_event(store, "爆发")
              and len(cons) == 1
              and cons[0].get("priority") == 1
              and "【重大变故·爆发】「前序变故」" in cons[0].get("content", "")
              and any(t.get("event") == "burst"
                      and "「前序变故」爆发" in t.get("detail", "")
                      for t in module_traces(bus, "burst")),
              brief({"ops": [p.ops for p in props],
                     "committed": store.get_data("major_event", "current"),
                     "trace": module_traces(bus, "burst")}))

        # 2) undercurrent.pressure：前序提案 75，基线 0 → 预兆提前爆发
        store2 = make_store()
        gateway2, bus2, _module2, _ctx2 = build(store2)
        store2.set_round(1)
        seed(store2, current=dict(BASE_CURRENT), pressure=0.0)
        scope2 = open_scope(gateway2, store2, round_no=1)
        prior_p = gateway2.begin_hook_proposal(
            module="undercurrent", hook="on_round_end")
        prior_p.set_data("undercurrent", "pressure", 75.0)
        prior_p.add_system_record()
        gateway2.finish_hook_proposal(prior_p)
        run_player_input(bus2, gateway2, store2, round_no=1)
        cons2 = drain(bus2)
        props2 = list(scope2.proposals)
        check("P03 读己写：undercurrent.pressure 读前序提案 75（非已提交 0）→ 提前爆发",
              len(props2) == 2
              and props2[1].ops == burst_ops(1)
              and store2.get_data("undercurrent", "pressure") == 0.0
              and (store2.get_data("major_event", "current") or {}).get("stage") == "预兆"
              and len(cons2) == 1
              and cons2[0].get("priority") == 1
              and any(t.get("event") == "burst"
                      for t in module_traces(bus2, "burst")),
              brief({"ops": [p.ops for p in props2],
                     "committed_pressure": store2.get_data("undercurrent", "pressure"),
                     "trace": module_traces(bus2, "burst")}))


# ============================================================
# P04 回滚不落盘
# ============================================================
def test_p04_rollback() -> None:
    print("-- P04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_round(1)
        seed(store, current=dict(BASE_CURRENT), pressure=75.0)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_player_input(bus, gateway, store)
        drain(bus)
        rep = gateway.rollback_proposals(restore=True)
        check("P04 生成期回滚：提案 expired、major_event.current 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and (store.get_data("major_event", "current") or {}).get("stage") == "预兆"
              and not has_event(store, "爆发"),
              brief({"report": rep.public() if rep else None,
                     "status": scope.status,
                     "current": store.get_data("major_event", "current")}))

        store2 = make_store()
        gateway2, bus2, _module2, _ctx2 = build(store2)
        store2.set_round(1)
        seed(store2, current=dict(BASE_CURRENT), pressure=75.0)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_player_input(bus2, gateway2, store2)
        drain(bus2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="终稿正文。")
        check("P04 前置：提交后 major_event.current=爆发 + 事件已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and (store2.get_data("major_event", "current") or {}).get("stage") == "爆发"
              and has_event(store2, "爆发", "异变"),
              brief(store2.get_data("major_event", "current")))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("P04 提交后 restore 回滚：major_event.current 回到提交前、事件清空、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and (store2.get_data("major_event", "current") or {}).get("stage") == "预兆"
              and not has_event(store2, "爆发")
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief({"report": rep_rb.public() if rep_rb else None,
                     "current": store2.get_data("major_event", "current")}))


# ============================================================
# P05 system_record 证据
# ============================================================
def test_p05_system_record() -> None:
    print("-- P05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_round(1)
        seed(store, current=dict(BASE_CURRENT), pressure=75.0)
        scope = open_scope(gateway, store)
        round_scope.clear()
        run_player_input(bus, gateway, store, "")
        drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        check("P05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and not any(a.kind == "narrative_quote" for a in prop.evidence)
              and [op.get("op") for op in prop.ops] == ["set_data", "append_event"],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(
            state=store, final_text="终稿正文与引文无关。")
        check("P05 无叙事引文仍提交成功：major_event.current + 事件落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and (store.get_data("major_event", "current") or {}).get("stage") == "爆发"
              and has_event(store, "爆发", "异变"),
              brief({"report": rep.public() if rep else None,
                     "current": store.get_data("major_event", "current")}))


# ============================================================
# P06 owner 审计
# ============================================================
def test_p06_owner_audit() -> None:
    print("-- P06 开关 1：owner 审计记在 major_event 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store = make_store()
            gateway, bus, _module, _ctx = build(store)
            store.set_round(1)
            seed(store, current=dict(BASE_CURRENT), pressure=75.0)
            scope = open_scope(gateway, store)
            run_player_input(bus, gateway, store)
            drain(bus)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
            recs = state_access.take_owner_audit()
            receipt = rep.committed[0] if rep and rep.committed else None
            check("P06 回执 writer/actor/tool 记在 major_event 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            major_recs = [r for r in recs
                          if r.get("state_type") == "major_event"]
            check("P06 major_event 写入审计归 major_event（非 engine、无 violation）",
                  len(major_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in major_recs),
                  brief(major_recs))
            check("P06 ENFORCE=1 提交后 major_event.current=爆发（owner 硬校验未拦）",
                  scope.status == "committed"
                  and (store.get_data("major_event", "current") or {}).get("stage") == "爆发"
                  and has_event(store, "爆发", "异变"),
                  brief({"current": store.get_data("major_event", "current"),
                         "scope": scope.status}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# P07 阶段推进 / 预兆 / 爆发 / 收束 / 冷却 / 注入 / route / trace
# ============================================================
def test_p07_semantics_and_traces() -> None:
    print("-- P07 开关 1：阶段推进（预兆/爆发/收束/冷却/无）/ 注入 / route / trace --")
    with env_switch("1"):
        # 1) 预兆未达阈值：只注入征兆（priority=2），不产提案、不写
        case = hook_case(current={
            "stage": "预兆", "name": "异变", "scale": "中",
            "stage_round": 1, "cooldown_until": 0}, pressure=0.0, round_no=1)
        check("P07 预兆未达阈值：无提案、不改状态、priority=2 征兆指令",
              case["prop"] is None
              and case["store"].get_data("major_event", "current") == BASE_CURRENT
              and len(case["cons"]) == 1
              and case["cons"][0].get("source") == MODULE_NAME
              and case["cons"][0].get("priority") == 2
              and "【重大变故·预兆】「异变」正在酝酿" in case["cons"][0].get("content", "")
              and module_traces(case["bus"]) == [],
              brief({"cons": case["cons"], "trace": module_traces(case["bus"])}))

        # 2) 预兆轮数达标：爆发（current + 事件 + route + 注入 + trace）
        case_b = hook_case(current={
            "stage": "预兆", "name": "异变", "scale": "中",
            "stage_round": 0, "cooldown_until": 0},
            pressure=0.0, round_no=2, pc=True)
        check("P07 预兆达标（第 2 轮）：爆发提案写 current+event、route 带 pc_id、priority=1 注入、burst trace",
              case_b["prop"] is not None
              and case_b["prop"].ops == burst_ops(2)
              and len(case_b["cons"]) == 1
              and case_b["cons"][0].get("priority") == 1
              and "【重大变故·爆发】「异变」" in case_b["cons"][0].get("content", "")
              and any(r.get("from") == MODULE_NAME and r.get("to") == "*"
                      and r.get("type") == "event_burst"
                      and r.get("payload") == {"name": "异变", "round": 2,
                                               "pc_id": case_b["pc_id"]}
                      for r in case_b["routes"])
              and any(t.get("event") == "burst"
                      and "「异变」爆发" in t.get("detail", "")
                      for t in module_traces(case_b["bus"]))
              and (case_b["store"].get_data("major_event", "current") or {}).get("stage") == "预兆",
              brief({"ops": case_b["prop"].ops if case_b["prop"] else None,
                     "cons": case_b["cons"], "routes": case_b["routes"],
                     "trace": module_traces(case_b["bus"])}))

        # 3) 爆发达持续轮数 → 收束（只写 current，收束指令 priority=2）
        case_s = hook_case(current={
            "stage": "爆发", "name": "异变", "scale": "中",
            "stage_round": 1, "cooldown_until": 0}, pressure=0.0, round_no=2)
        check("P07 爆发持续 1 轮 → 收束：提案只写 current、priority=2 收束指令、无 trace",
              case_s["prop"] is not None
              and case_s["prop"].ops == [{
                  "op": "set_data", "type": "major_event", "key": "current",
                  "value": {"stage": "收束", "name": "异变", "scale": "中",
                            "stage_round": 2, "cooldown_until": 0}}]
              and len(case_s["cons"]) == 1
              and case_s["cons"][0].get("priority") == 2
              and "【重大变故·收束】「异变」冲击已过" in case_s["cons"][0].get("content", "")
              and module_traces(case_s["bus"]) == []
              and (case_s["store"].get_data("major_event", "current") or {}).get("stage") == "爆发",
              brief({"ops": case_s["prop"].ops if case_s["prop"] else None,
                     "cons": case_s["cons"], "trace": module_traces(case_s["bus"])}))

        # 4) 收束达 2 轮 → 冷却（current + 收束完成事件 + settle trace）
        case_c = hook_case(current={
            "stage": "收束", "name": "异变", "scale": "中",
            "stage_round": 1, "cooldown_until": 0}, pressure=0.0, round_no=3)
        check("P07 收束第 3 轮 → 冷却：提案写 current(冷却至 9)+收束完成事件、settle trace、无注入",
              case_c["prop"] is not None
              and case_c["prop"].ops == [
                  {"op": "set_data", "type": "major_event", "key": "current",
                   "value": {"stage": "冷却", "name": "异变", "scale": "中",
                             "stage_round": 3, "cooldown_until": 9}},
                  {"op": "append_event", "actor": "重大变故", "target": "世界",
                   "action": "收束完成", "detail": "异变"},
              ]
              and case_c["cons"] == []
              and any(t.get("event") == "settle"
                      and "「异变」收束，冷却至第 9 轮" in t.get("detail", "")
                      for t in module_traces(case_c["bus"]))
              and (case_c["store"].get_data("major_event", "current") or {}).get("stage") == "收束"
              and not has_event(case_c["store"], "收束完成"),
              brief({"ops": case_c["prop"].ops if case_c["prop"] else None,
                     "trace": module_traces(case_c["bus"])}))

        # 5) 冷却未到 → 无写入、无注入、无提案
        case_lock = hook_case(current={
            "stage": "冷却", "name": "异变", "scale": "中",
            "stage_round": 5, "cooldown_until": 9}, pressure=0.0, round_no=8)
        check("P07 冷却未到（第 8 轮）：无提案、无注入、无 trace",
              case_lock["prop"] is None
              and case_lock["cons"] == []
              and module_traces(case_lock["bus"]) == [],
              brief({"cons": case_lock["cons"],
                     "trace": module_traces(case_lock["bus"])}))

        # 6) 冷却到期 → 无（只写 current）
        case_u = hook_case(current={
            "stage": "冷却", "name": "异变", "scale": "中",
            "stage_round": 5, "cooldown_until": 9}, pressure=0.0, round_no=9)
        check("P07 冷却到期（第 9 轮）→ 无：提案只写 current、无注入、无 trace",
              case_u["prop"] is not None
              and case_u["prop"].ops == [{
                  "op": "set_data", "type": "major_event", "key": "current",
                  "value": {"stage": "无", "name": "异变", "scale": "中",
                            "stage_round": 5, "cooldown_until": 9}}]
              and case_u["cons"] == []
              and module_traces(case_u["bus"]) == []
              and (case_u["store"].get_data("major_event", "current") or {}).get("stage") == "冷却",
              brief({"ops": case_u["prop"].ops if case_u["prop"] else None,
                     "cons": case_u["cons"]}))

        # 7) 无阶段 + 暗流压力临界 → 被动触发提示（不产提案、不写）
        case_p = hook_case(current={"stage": "无"}, pressure=85.0, round_no=1)
        check("P07 被动触发（压力 85）：无提案、priority=2 叙事提示、passive trace",
              case_p["prop"] is None
              and (case_p["store"].get_data("major_event", "current") or {}).get("stage") == "无"
              and len(case_p["cons"]) == 1
              and case_p["cons"][0].get("priority") == 2
              and "【重大变故·被动触发】" in case_p["cons"][0].get("content", "")
              and "直接写出这场重大变故" in case_p["cons"][0].get("content", "")
              and "gen__stage_major_event" not in case_p["cons"][0].get("content", "")
              and any(t.get("event") == "passive"
                      and "暗流压力临界" in t.get("detail", "")
                      for t in module_traces(case_p["bus"])),
              brief({"cons": case_p["cons"],
                     "trace": module_traces(case_p["bus"])}))

        # 8) 无阶段 + 压力不足 → 无注入、无提案
        case_none = hook_case(current={"stage": "无"}, pressure=0.0, round_no=1)
        check("P07 无阶段 + 压力 0：无提案、无注入、无 trace",
              case_none["prop"] is None
              and case_none["cons"] == []
              and module_traces(case_none["bus"]) == [],
              brief({"cons": case_none["cons"],
                     "trace": module_traces(case_none["bus"])}))


# ============================================================
# P08 静态断言
# ============================================================
def test_p08_static_assertions() -> None:
    print("-- P08 静态断言：major_event 双路径 / on_register 与 handler 不改 / 无新 op --")
    source = (ROOT / "coc" / "major_event.py").read_text(encoding="utf-8")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    helper = gl.split("def _run_player_input_hooks", 1)[1].split(
        "    # ======================================================", 1)[0]
    handler = source.split("def stage(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_input = source.split("def on_player_input", 1)[1].split(
        "def _burst", 1)[0]
    burst = source.split("def _burst", 1)[1].split(
        "def _player_input_proposal", 1)[0]
    via_builder = source.split("def _player_input_via_builder", 1)[1]
    proposal_helper = source.split("def _player_input_proposal", 1)[1].split(
        "def _player_input_via_builder", 1)[0]
    on_register = source.split("def on_register", 1)[1].split(
        "def on_player_input", 1)[0]

    check("P08 game_loop on_player_input 执行器绑定 builder、有 ops 才加系统证据并收口",
          'hook="on_player_input"' in helper
          and "with _bind_builder(_hook_builder):" in helper
          and "await self.bus.run_hook_async(" in helper
          and "if _hook_builder.ops:" in helper
          and "_hook_builder.add_system_record()" in helper
          and "self.gateway.finish_hook_proposal(_hook_builder)" in helper
          and "await self._run_player_input_hooks(" in gl,
          helper[:600])
    check("P08 major_event.on_player_input 经钩子提案入口分派（旧假 AI 无访问口安全）",
          "self._player_input_proposal(ctx)" in on_input
          and "if _proposal is not None:" in on_input
          and "self._player_input_via_builder(_proposal, ctx)" in on_input
          and "current_proposal_builder" in proposal_helper
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in proposal_helper
          and ".current_proposal_builder()" in handler,
          proposal_helper[:600])
    check("P08 无 builder 旧路径逐字保留（直接读 current/undercurrent、直写 current/事件）",
          'cur = ctx.state.get_data("major_event", "current") or {"stage": "无"}' in on_input
          and 'ctx.state.get_data("undercurrent", "pressure", 0)' in on_input
          and 'ctx.state.set_data("major_event", "current", cur, source=self.name)' in on_input
          and 'ctx.state.append_event("重大变故", "世界", "收束完成", cur["name"])' in on_input
          and 'if (cur.get("stage") == "无"' in on_input,
          on_input[:1800])
    check("P08 on_player_input 本身不含 builder 访问（既有 M08 静态断言不回归）",
          "current_proposal_builder" not in on_input
          and "builder." not in on_input,
          on_input[:1200])
    check("P08 提案态 via_builder：current/undercurrent 读取、set_data、append_event 只经 builder",
          'builder.get_data("major_event", "current", None)' in via_builder
          and 'builder.get_data("undercurrent", "pressure", 0)' in via_builder
          and 'builder.set_data("major_event", "current", cur)' in via_builder
          and 'builder.append_event("重大变故", "世界", "收束完成", cur["name"])' in via_builder
          and "self._burst(ctx, cur, builder=builder)" in via_builder,
          via_builder[:1800])
    check("P08 提案态 via_builder：阶段推进/预兆/爆发/收束/冷却/被动触发/注入/trace 保留",
          'if stage == "预兆":' in via_builder
          and 'elif stage == "爆发":' in via_builder
          and 'elif stage == "收束":' in via_builder
          and 'elif stage == "冷却" and ctx.round_no >= cur.get("cooldown_until", 0):' in via_builder
          and 'cfg["premonition_rounds"]' in via_builder
          and 'cfg["burst_pressure"]' in via_builder
          and 'cfg["burst_duration"]' in via_builder
          and 'cfg["settle_rounds"]' in via_builder
          and 'cfg["cooldown_rounds"]' in via_builder
          and 'cfg["passive_pressure"]' in via_builder
          and "【重大变故·预兆】" in via_builder
          and "【重大变故·收束】" in via_builder
          and "【重大变故·被动触发】" in via_builder
          and 'ctx.bus.trace(self.name, "settle",' in via_builder
          and 'ctx.bus.trace(self.name, "passive",' in via_builder,
          via_builder[:1800])
    check("P08 _burst 双路径：有 builder 只经 builder，旧路径逐字保留",
          'def _burst(self, ctx: ModuleContext, cur: dict, builder=None) -> None:' in source
          and 'if builder is not None:' in burst
          and 'builder.set_data("major_event", "current", cur)' in burst
          and 'builder.append_event("重大变故", "世界", "爆发", cur["name"])' in burst
          and "ents = builder.list_entities()" in burst
          and 'ctx.state.set_data("major_event", "current", cur, source=self.name)' in burst
          and 'ctx.state.append_event("重大变故", "世界", "爆发", cur["name"])' in burst
          and "ents = ctx.state.list_entities()" in burst
          and 'ctx.bus.route({"from": self.name, "to": "*", "type": "event_burst",' in burst
          and 'ctx.bus.trace(self.name, "burst", f"「{cur[\'name\']}」爆发")' in burst,
          burst[:1800])
    check("P08 on_register / stage handler 不改（write_mode 仍 proposal、schema 未扩）",
          'ctx.state.register_type("major_event", version=1, '
          'description="重大变故状态机：stage/name/stage_round")' in on_register
          and 'write_mode="proposal"' in source
          and 'builder.get_data("major_event", "current", None)' in handler
          and 'builder.set_data("major_event", "current", cur)' in handler
          and 'builder.append_event("重大变故", "世界", "进入预兆",' in handler
          and "builder.add_system_record()" in handler
          and '"required": ["name"]' in source,
          handler[:800])
    check("P08 不新增 op / 工具 / schema（只用 get_data/list_entities/set_data/append_event）",
          "apply_event" not in source
          and "write_foundation" not in source
          and "reinforce_tag" not in source
          and "add_entity_entry" not in source
          and "set_placement" not in source
          and "create_entity" not in source
          and "update_entity" not in source
          and "add_tag(" not in source
          and source.count("register_tool(") == 1
          and source.count('write_mode="proposal"') == 1
          and "_typed_data" not in source and "_events" not in source,
          source[:1200])
    check("P08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("on_player_input 钩子两阶段迁移（major_event.on_player_input）：")
    test_p01_old_path()
    test_p02_proposal_and_commit()
    test_p03_read_own_write()
    test_p04_rollback()
    test_p05_system_record()
    test_p06_owner_audit()
    test_p07_semantics_and_traces()
    test_p08_static_assertions()
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（只用内存状态）",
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
