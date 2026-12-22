# -*- coding: utf-8 -*-
"""on_player_input 钩子两阶段迁移：wild_reversal.on_player_input 验收
================================================================================


覆盖
----
P01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）：
    旧直接路径（wildcard.current 直写、append_event 直写、隐藏指令 / trace 保留、无提案）；
P02 开关 1：on_player_input 钩子提案进入同一作用域、提案期不落盘、提交
    wildcard.current + event、提案 / 回执字段与证据正确、隐藏指令 / trace 保留；
P03 开关 1：读己写（同作用域前序提案写 wildcard.current / world_foundation.module_config，
    后续钩子读取其字段并用于停滞 / 基调判定）；
P04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘）；
P05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
P06 开关 1：owner 审计（提交写入记在 wild_reversal 名下、无 violation）；
P07 开关 1：互斥 / 停滞阈值 / 冷却 / 基调概率 / 概率阈值 / 隐藏指令 / trace 保留；
P08 静态断言：wild_reversal 双路径、on_round_end 已迁移分支不改、on_register 不改、
    无新 op / 工具 / schema、第 1 轮 player_input 清单不含本支、默认开关仍 0、目标树卫生。

运行：``python -X utf8 -B tests/test_wild_reversal_player_input_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：程序只判定是否触发并注入隐藏指令，不改叙事；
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
from unittest.mock import patch

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from _proposal_tools import ROUND1_PLAYER_INPUT_HOOK_TOOLS  # noqa: E402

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
from coc.wild_reversal import WildReversal  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "wild_reversal"
HOOK_TOOL = "hook__wild_reversal__on_player_input"
SID = "s-wild-reversal-player-input-hook"
BASE_WILDCARD = {"stall_rounds": 4, "last_reversal_round": -99}
TRIGGER_CHANCE = 0.5
INSTRUCTION_HEAD = "【野性反转】剧情已停滞 4 轮，允许打破惯性"

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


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
    return store


def seed_world(store: StateStore, current: dict | None = None,
               tone: str | None = None) -> None:
    if current is not None:
        store.set_data("wildcard", "current", current, source="test")
    if tone is not None:
        store.set_data("world_foundation", "module_config",
                       {"tone": tone}, source="test")


def build(store: StateStore):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = WildReversal()
    module.default_enabled = True
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
                        bus, SID, 1)
    module._last_ctx = ctx
    bus.run_hook(module.name, "on_register", ctx)
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_player_input(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
                     session_id: str = SID, round_no: int = 1) -> None:
    asyncio.run(Engine._run_player_input_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, "我继续观察。"))


def drain(bus: ModuleBus) -> list[dict]:
    """取走并清空当前 session 的隐藏指令池（按 priority 升序）。"""
    return bus.arbitrate_constraints(session_id=SID)


def module_traces(bus: ModuleBus, event: str = "") -> list[dict]:
    return [t for t in bus.current_trace()
            if t.get("module") == MODULE_NAME
            and (not event or t.get("event") == event)]


def expected_event(detail: str = "停滞 4 轮后") -> dict:
    return {"op": "append_event", "actor": "野性反转", "target": "KP",
            "action": "触发反转", "detail": detail}


def hook_case(current: dict, *, tone: str | None = None,
              random_value: float = 0.0, round_no: int = 1) -> dict:
    """开关 1 下的单次 player_input 钩子场景。"""
    store = make_store()
    gateway, bus, _module, _ctx = build(store)
    seed_world(store, current, tone)
    scope = open_scope(gateway, store, round_no=round_no)
    with patch("coc.wild_reversal.random.random", return_value=random_value):
        run_player_input(bus, gateway, store, round_no=round_no)
    cons = drain(bus)
    prop = scope.proposals[0] if scope.proposals else None
    return {"store": store, "gateway": gateway, "bus": bus,
            "scope": scope, "prop": prop, "cons": cons}


# ============================================================
# P01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_p01_old_path() -> None:
    print("-- P01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, dict(BASE_WILDCARD), tone="常规")
        before = snap(store)
        with patch("coc.wild_reversal.random.random", return_value=0.0):
            run_player_input(bus, gateway, store)
        cons = drain(bus)
        cur = store.get_data("wildcard", "current")
        events = store.get_events(10)
        check("P01 开关 0：旧路径直接写 wildcard.current、直写事件、无提案",
              before != snap(store)
              and cur == {"stall_rounds": 0, "last_reversal_round": 1}
              and len(events) == 1
              and events[0].get("actor") == "野性反转"
              and events[0].get("target") == "KP"
              and events[0].get("action") == "触发反转"
              and events[0].get("detail") == "停滞 4 轮后"
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": cur, "events": events}))
        check("P01 开关 0：隐藏指令（priority=3）+ reversal trace 保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 3
              and INSTRUCTION_HEAD in cons[0].get("content", "")
              and "老熟人现身" in cons[0].get("content", "")
              and any(t.get("event") == "reversal"
                      and "停滞 4 轮后触发" in t.get("detail", "")
                      for t in module_traces(bus, "reversal")),
              brief({"cons": cons, "trace": module_traces(bus, "reversal")}))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, dict(BASE_WILDCARD), tone="常规")
        with patch("coc.wild_reversal.random.random", return_value=0.0):
            run_player_input(bus, gateway, store)
        drain(bus)
        check("P01 开关 1 无作用域：旧路径直接写 wildcard.current、无提案",
              store.get_data("wildcard", "current") == {
                  "stall_rounds": 0, "last_reversal_round": 1}
              and len(store.get_events(10)) == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": store.get_data("wildcard", "current"),
                     "events": store.get_events(10)}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_world(store2, dict(BASE_WILDCARD), tone="常规")
        scope2 = open_scope(gateway2, store2)
        with patch("coc.wild_reversal.random.random", return_value=0.0):
            module2.on_player_input(ctx2, "我继续观察。")
        cons2 = drain(bus2)
        events2 = store2.get_events(10)
        check("P01 开关 1 直接调用（无 builder）：旧路径直接写、直写事件、不产提案",
              store2.get_data("wildcard", "current") == {
                  "stall_rounds": 0, "last_reversal_round": 1}
              and len(events2) == 1
              and events2[0].get("detail") == "停滞 4 轮后"
              and scope2 is not None and scope2.proposals == []
              and len(cons2) == 1
              and INSTRUCTION_HEAD in cons2[0].get("content", "")
              and any(t.get("event") == "reversal"
                      for t in module_traces(bus2, "reversal")),
              brief({"current": store2.get_data("wildcard", "current"),
                     "events": events2,
                     "proposals": len(scope2.proposals) if scope2 else None,
                     "cons": cons2}))


# ============================================================
# P02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_p02_proposal_and_commit() -> None:
    print("-- P02 开关 1：on_player_input 钩子提案同作用域 / 提交 wildcard.current + event --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, dict(BASE_WILDCARD), tone="常规")
        scope = open_scope(gateway, store)
        before = snap(store)
        with patch("coc.wild_reversal.random.random", return_value=0.0):
            run_player_input(bus, gateway, store)
        cons = drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        expected_ops = [
            {"op": "set_data", "type": "wildcard", "key": "current",
             "value": {"stall_rounds": 0, "last_reversal_round": 1}},
            expected_event(),
        ]
        check("P02 提案期不落盘（wildcard.current 未写、无事件、快照不变、1 个提案）",
              store.get_data("wildcard", "current") == BASE_WILDCARD
              and store.get_events(10) == []
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"current": store.get_data("wildcard", "current"),
                     "events": store.get_events(10),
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
        check("P02 提案 ops：只写 wildcard.current + 触发反转事件",
              prop is not None
              and prop.ops == expected_ops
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
        check("P02 隐藏指令（priority=3）+ reversal trace 保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 3
              and INSTRUCTION_HEAD in cons[0].get("content", "")
              and any(t.get("event") == "reversal"
                      and "停滞 4 轮后触发" in t.get("detail", "")
                      for t in module_traces(bus, "reversal")),
              brief({"cons": cons, "trace": module_traces(bus, "reversal")}))

        rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
        receipt = rep.committed[0] if rep and rep.committed else None
        events = store.get_events(10)
        check("P02 提交成功：wildcard.current 落盘 + 触发反转事件落盘、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("wildcard", "current") == {
                  "stall_rounds": 0, "last_reversal_round": 1}
              and len(events) == 1
              and events[0].get("actor") == "野性反转"
              and events[0].get("target") == "KP"
              and events[0].get("action") == "触发反转"
              and events[0].get("detail") == "停滞 4 轮后"
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"current": store.get_data("wildcard", "current"),
                     "events": events,
                     "report": rep.public() if rep else None}))
        check("P02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [
                  {"op": "set_data", "type": "wildcard", "key": "current"},
                  {"op": "append_event", "actor": "野性反转", "target": "KP",
                   "action": "触发反转"},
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
    print("-- P03 开关 1：读己写（同作用域前序提案写 wildcard / world_foundation）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        state_access.register_module_writes(
            "module_config_parser", ["world_foundation"])
        # 已提交基线：停滞不足、常规基调、无前序字段
        seed_world(store, {"stall_rounds": 0, "last_reversal_round": -99})
        scope = open_scope(gateway, store)

        # 前序提案：wildcard.current 停滞 4（基线为 0）
        prior_wildcard = {"stall_rounds": 4, "last_reversal_round": -99,
                          "marker": "prior"}
        prior_builder = gateway.begin_hook_proposal(
            module="wild_reversal", hook="on_player_input")
        prior_builder.set_data("wildcard", "current", prior_wildcard)
        prior_builder.add_system_record()
        gateway.finish_hook_proposal(prior_builder)

        # 前序提案：world_foundation.module_config 基调 诡异（基础 0.5 + 0.2 = 0.7）
        prior_foundation = gateway.begin_hook_proposal(
            module="module_config_parser", hook="on_round_end")
        prior_foundation.write_foundation("module_config", {"tone": "诡异"})
        prior_foundation.add_system_record()
        gateway.finish_hook_proposal(prior_foundation)

        # random 0.6：若读不到前序停滞 4 则不触发；若读不到前序基调 诡异
        # （常规 0.5）也不触发；两处都读到（0.6 < 0.7）才产提案
        with patch("coc.wild_reversal.random.random", return_value=0.6):
            run_player_input(bus, gateway, store)
        cons = drain(bus)
        props = list(scope.proposals)
        expected = {"stall_rounds": 0, "last_reversal_round": 1,
                    "marker": "prior"}
        check("P03 读己写：wildcard / tone 均读前序提案（0.6 < 0.5+0.2 → 触发）",
              len(props) == 3
              and props[2].ops == [
                  {"op": "set_data", "type": "wildcard", "key": "current",
                   "value": expected},
                  expected_event(),
              ]
              and len(cons) == 1
              and INSTRUCTION_HEAD in cons[0].get("content", "")
              and store.get_data("wildcard", "current") == {
                  "stall_rounds": 0, "last_reversal_round": -99}
              and store.get_data("world_foundation", "module_config") is None,
              brief({"ops": [p.ops for p in props],
                     "committed_wildcard": store.get_data("wildcard", "current"),
                     "cons": cons}))
        rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
        check("P03 同批提交：wildcard / world_foundation 与前序一致、marker 保留",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 3
              and store.get_data("wildcard", "current") == expected
              and store.get_data("world_foundation", "module_config") == {
                  "tone": "诡异"}
              and store.get_events(10)[-1].get("detail") == "停滞 4 轮后",
              brief({"report": rep.public() if rep else None,
                     "wildcard": store.get_data("wildcard", "current"),
                     "foundation": store.get_data(
                         "world_foundation", "module_config")}))

        # 读己写（冷却字段）：基线 last_reversal_round=-99，前序提案改成 0 →
        # 本轮 round 1 冷却 1-0<8 应拦截（若读不到前序会误触发）
        store_c = make_store()
        gateway_c, bus_c, module_c, ctx_c = build(store_c)
        seed_world(store_c, {"stall_rounds": 4, "last_reversal_round": -99})
        scope_c = open_scope(gateway_c, store_c)
        prior_cd = gateway_c.begin_hook_proposal(
            module="wild_reversal", hook="on_round_end")
        prior_cd.set_data("wildcard", "current",
                          {"stall_rounds": 4, "last_reversal_round": 1})
        prior_cd.add_system_record()
        gateway_c.finish_hook_proposal(prior_cd)
        with patch("coc.wild_reversal.random.random", return_value=0.0):
            run_player_input(bus_c, gateway_c, store_c)
        drain(bus_c)
        check("P03 读己写（冷却字段）：前序 last_reversal_round=1 被读到并拦截",
              len(scope_c.proposals) == 1
              and module_traces(bus_c, "reversal") == []
              and store_c.get_data("wildcard", "current") == {
                  "stall_rounds": 4, "last_reversal_round": -99},
              brief({"proposals": len(scope_c.proposals),
                     "trace": module_traces(bus_c),
                     "current": store_c.get_data("wildcard", "current")}))


# ============================================================
# P04 回滚不落盘
# ============================================================
def test_p04_rollback() -> None:
    print("-- P04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, dict(BASE_WILDCARD))
        scope = open_scope(gateway, store)
        before = snap(store)
        with patch("coc.wild_reversal.random.random", return_value=0.0):
            run_player_input(bus, gateway, store)
        drain(bus)
        rep = gateway.rollback_proposals(restore=True)
        check("P04 生成期回滚：提案 expired、wildcard.current/事件不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("wildcard", "current") == BASE_WILDCARD
              and store.get_events(10) == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status,
                     "current": store.get_data("wildcard", "current"),
                     "events": store.get_events(10)}))

        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_world(store2, dict(BASE_WILDCARD))
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        with patch("coc.wild_reversal.random.random", return_value=0.0):
            run_player_input(bus2, gateway2, store2)
        drain(bus2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="终稿正文。")
        check("P04 前置：提交后 wildcard.current 落盘并追加事件",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("wildcard", "current") == {
                  "stall_rounds": 0, "last_reversal_round": 1}
              and len(store2.get_events(10)) == 1,
              brief({"current": store2.get_data("wildcard", "current"),
                     "events": store2.get_events(10)}))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("P04 提交后 restore 回滚：wildcard.current/事件回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("wildcard", "current") == BASE_WILDCARD
              and store2.get_events(10) == []
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief({"report": rep_rb.public() if rep_rb else None,
                     "current": store2.get_data("wildcard", "current"),
                     "events": store2.get_events(10)}))


# ============================================================
# P05 system_record 证据
# ============================================================
def test_p05_system_record() -> None:
    print("-- P05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, dict(BASE_WILDCARD))
        scope = open_scope(gateway, store)
        round_scope.clear()
        with patch("coc.wild_reversal.random.random", return_value=0.0):
            run_player_input(bus, gateway, store)
        drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        check("P05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and not any(a.kind == "narrative_quote" for a in prop.evidence)
              and [op.get("op") for op in prop.ops]
              == ["set_data", "append_event"],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(
            state=store, final_text="终稿正文与引文无关。")
        check("P05 无叙事引文仍提交成功：wildcard.current/事件落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("wildcard", "current") == {
                  "stall_rounds": 0, "last_reversal_round": 1}
              and len(store.get_events(10)) == 1,
              brief({"report": rep.public() if rep else None,
                     "current": store.get_data("wildcard", "current"),
                     "events": store.get_events(10)}))


# ============================================================
# P06 owner 审计
# ============================================================
def test_p06_owner_audit() -> None:
    print("-- P06 开关 1：owner 审计记在 wild_reversal 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store = make_store()
            gateway, bus, module, ctx = build(store)
            seed_world(store, dict(BASE_WILDCARD))
            scope = open_scope(gateway, store)
            with patch("coc.wild_reversal.random.random", return_value=0.0):
                run_player_input(bus, gateway, store)
            drain(bus)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
            recs = state_access.take_owner_audit()
            receipt = rep.committed[0] if rep and rep.committed else None
            check("P06 回执 writer/actor/tool 记在 wild_reversal 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            wildcard_recs = [r for r in recs if r.get("state_type") == "wildcard"]
            event_recs = [r for r in recs if r.get("state_type") == "event_log"]
            check("P06 wildcard 写入审计归 wild_reversal（非 engine、无 violation）",
                  len(wildcard_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in wildcard_recs),
                  brief(wildcard_recs))
            check("P06 event_log 写入审计归 wild_reversal（非 engine、无 violation）",
                  len(event_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in event_recs),
                  brief(event_recs))
            check("P06 ENFORCE=1 提交后 wildcard.current 落盘 + 事件追加（未拦）",
                  scope.status == "committed"
                  and store.get_data("wildcard", "current") == {
                      "stall_rounds": 0, "last_reversal_round": 1}
                  and len(store.get_events(10)) == 1,
                  brief({"current": store.get_data("wildcard", "current"),
                         "events": store.get_events(10),
                         "scope": scope.status}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# P07 互斥 / 停滞 / 冷却 / 基调 / 概率 / 注入 / trace
# ============================================================
def test_p07_semantics_and_traces() -> None:
    print("-- P07 开关 1：互斥 / 停滞 / 冷却 / 基调 / 概率 / 注入 / trace --")
    with env_switch("1"):
        # 1) 互斥：本轮离谱检定已裁定（triggered=True 且 round==当前轮）
        case_m = hook_case({"stall_rounds": 4, "last_reversal_round": -99,
                            "triggered": True, "round": 1})
        check("P07 互斥：本轮离谱已裁定 → 不触发、不写、不注入；mutual trace 保留",
              case_m["prop"] is None
              and case_m["cons"] == []
              and case_m["store"].get_data("wildcard", "current") == {
                  "stall_rounds": 4, "last_reversal_round": -99,
                  "triggered": True, "round": 1}
              and case_m["store"].get_events(10) == []
              and module_traces(case_m["bus"], "reversal") == []
              and any(t.get("event") == "mutual"
                      and "本轮离谱检定已裁定，野性反转降级不触发"
                      in t.get("detail", "")
                      for t in module_traces(case_m["bus"], "mutual")),
              brief({"ops": case_m["prop"].ops if case_m["prop"] else None,
                     "cons": case_m["cons"],
                     "trace": module_traces(case_m["bus"])}))

        # 2) 互斥只在同一轮成立：triggered 属上一轮 → 正常触发
        case_prev = hook_case({"stall_rounds": 4, "last_reversal_round": -99,
                               "triggered": True, "round": 0})
        check("P07 互斥仅同轮：上一轮 triggered 不拦截（本轮仍触发）",
              case_prev["prop"] is not None
              and module_traces(case_prev["bus"], "mutual") == []
              and any(t.get("event") == "reversal"
                      for t in module_traces(case_prev["bus"], "reversal")),
              brief({"ops": case_prev["prop"].ops if case_prev["prop"] else None,
                     "trace": module_traces(case_prev["bus"])}))

        # 3) 停滞阈值：stall < stall_rounds(4) → 不触发
        case_s = hook_case({"stall_rounds": 3, "last_reversal_round": -99})
        check("P07 停滞不足：stall 3 < 阈值 4 → 不触发、无提案/注入/trace",
              case_s["prop"] is None and case_s["cons"] == []
              and module_traces(case_s["bus"]) == []
              and case_s["store"].get_events(10) == [],
              brief({"ops": case_s["prop"].ops if case_s["prop"] else None,
                     "trace": module_traces(case_s["bus"])}))

        # 4) 冷却：round_no - last_reversal_round < 8 → 不触发
        case_cd = hook_case({"stall_rounds": 4, "last_reversal_round": 1})
        check("P07 冷却：round 1 - last 1 < 8 → 不触发、无提案/注入/trace",
              case_cd["prop"] is None and case_cd["cons"] == []
              and module_traces(case_cd["bus"]) == []
              and case_cd["store"].get_events(10) == [],
              brief({"ops": case_cd["prop"].ops if case_cd["prop"] else None,
                     "trace": module_traces(case_cd["bus"])}))

        # 5) 基调联动：常规 0.5 / 轻松 0.3 / 诡异 0.7（random 0.4）
        case_normal = hook_case(dict(BASE_WILDCARD), tone="常规",
                                random_value=0.4)
        case_light = hook_case(dict(BASE_WILDCARD), tone="轻松",
                               random_value=0.4)
        check("P07 基调联动：random 0.4 → 常规(0.5)触发、轻松(0.3)不触发",
              case_normal["prop"] is not None
              and case_light["prop"] is None
              and case_light["cons"] == [],
              brief({"normal": case_normal["prop"].ops if case_normal["prop"] else None,
                     "light": case_light["prop"].ops if case_light["prop"] else None}))
        case_weird = hook_case(dict(BASE_WILDCARD), tone="诡异",
                               random_value=0.65)
        check("P07 基调联动：random 0.65 < 诡异(0.7) → 触发",
              case_weird["prop"] is not None
              and case_weird["prop"].ops == [
                  {"op": "set_data", "type": "wildcard", "key": "current",
                   "value": {"stall_rounds": 0, "last_reversal_round": 1}},
                  expected_event(),
              ],
              brief(case_weird["prop"].ops if case_weird["prop"] else None))

        # 6) 概率阈值：random >= chance 不触发、random < chance 触发
        case_fail = hook_case(dict(BASE_WILDCARD), tone="常规",
                              random_value=TRIGGER_CHANCE)
        case_ok = hook_case(dict(BASE_WILDCARD), tone="常规",
                            random_value=0.49)
        check("P07 概率阈值：random 0.5(>=0.5) 不触发、0.49 触发",
              case_fail["prop"] is None
              and case_ok["prop"] is not None
              and case_ok["cons"] and
              INSTRUCTION_HEAD in case_ok["cons"][0].get("content", ""),
              brief({"fail": case_fail["prop"].ops if case_fail["prop"] else None,
                     "ok": case_ok["prop"].ops if case_ok["prop"] else None}))

        # 7) 注入与 trace 明细（含停滞轮数）
        case_tr = hook_case({"stall_rounds": 6, "last_reversal_round": -99},
                            tone="常规", random_value=0.0)
        check("P07 注入与 trace：停滞 6 轮、priority=3、reversal trace 明细保留",
              case_tr["prop"] is not None
              and len(case_tr["cons"]) == 1
              and case_tr["cons"][0].get("source") == MODULE_NAME
              and case_tr["cons"][0].get("priority") == 3
              and "【野性反转】剧情已停滞 6 轮" in case_tr["cons"][0].get("content", "")
              and any(t.get("event") == "reversal"
                      and t.get("detail") == "停滞 6 轮后触发"
                      for t in module_traces(case_tr["bus"], "reversal")),
              brief({"cons": case_tr["cons"],
                     "trace": module_traces(case_tr["bus"], "reversal")}))


# ============================================================
# P08 静态断言
# ============================================================
def test_p08_static_assertions() -> None:
    print("-- P08 静态断言：wild_reversal 双路径 / 不改 on_round_end / 集中清单 --")
    source = (ROOT / "coc" / "wild_reversal.py").read_text(encoding="utf-8")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    helper = gl.split("def _run_player_input_hooks", 1)[1].split(
        "    # ======================================================", 1)[0]
    on_register = source.split("def on_register", 1)[1].split(
        "def on_player_input", 1)[0]
    on_input = source.split("def on_player_input", 1)[1].split(
        "def _hook_proposal", 1)[0]
    via_prop = source.split("def _player_input_via_proposal", 1)[1]

    check("P08 game_loop on_player_input 执行器绑定 builder、有 ops 才加系统证据并收口",
          'hook="on_player_input"' in helper
          and "with _bind_builder(_hook_builder):" in helper
          and "await self.bus.run_hook_async(" in helper
          and "if _hook_builder.ops:" in helper
          and "_hook_builder.add_system_record()" in helper
          and "self.gateway.finish_hook_proposal(_hook_builder)" in helper
          and "await self._run_player_input_hooks(" in gl,
          helper[:600])
    check("P08 wild_reversal.on_player_input 有提案时转交提案路径、无提案走旧路径",
          "self._player_input_proposal(ctx)" in on_input
          and "if _proposal is not None:" in on_input
          and "self._player_input_via_proposal(_proposal, ctx)" in on_input
          and "current_proposal_builder" not in on_input
          and "builder" not in on_input,
          on_input[:900])
    check("P08 提案路径三处读 + 两处写只经 builder（wildcard / world_foundation）",
          'builder.get_data("wildcard", "current", {})' in via_prop
          and 'builder.get_data("world_foundation", "module_config", {})'
              in via_prop
          and 'builder.set_data("wildcard", "current", cur)' in via_prop
          and 'builder.append_event("野性反转", "KP", "触发反转",' in via_prop
          and "ctx.state.get_data" not in via_prop
          and "ctx.state.set_data" not in via_prop
          and "ctx.state.append_event" not in via_prop,
          via_prop[:1200])
    check("P08 无提案旧路径逐字保留（直读直写 + 直写事件）",
          'cur = ctx.state.get_data("wildcard", "current", {}) or {}' in on_input
          and 'ctx.state.set_data("wildcard", "current", cur, source=self.name)'
              in on_input
          and 'tone = (ctx.state.get_data("world_foundation", "module_config", {}) or {}).get("tone", "常规")'
              in on_input
          and 'ctx.state.append_event("野性反转", "KP", "触发反转",'
              in on_input,
          on_input[:1200])
    check("P08 互斥 / 停滞 / 冷却 / 基调 / 概率 / 注入 / trace 两路保留",
          'ctx.bus.trace(self.name, "mutual"' in via_prop
          and 'cfg["stall_rounds"]' in via_prop
          and 'cfg["cooldown_rounds"]' in via_prop
          and 'cfg["base_chance"]' in via_prop
          and 'cfg["tone_chance"]' in via_prop
          and "random.random() >= chance" in via_prop
          and "inject_hidden_instruction(" in via_prop
          and 'ctx.bus.trace(self.name, "reversal"' in via_prop
          and "【野性反转】剧情已停滞" in via_prop
          and "【野性反转】剧情已停滞" in on_input
          and 'ctx.bus.trace(self.name, "mutual"' in on_input
          and "if stall < cfg[\"stall_rounds\"] or ctx.round_no - last < cfg[\"cooldown_rounds\"]:"
              in on_input
          and "if cur.get(\"triggered\") and cur.get(\"round\") == ctx.round_no:"
              in on_input,
          via_prop[:1400])
    check("P08 on_round_end 已迁移分支不改（经 _hook_proposal / _round_end_via_builder）",
          "def _hook_proposal(ctx: ModuleContext):" in source
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in source
          and "return accessor()" in source
          and "def _round_end_via_builder(self, builder, ctx: ModuleContext,"
              in source
          and "self._hook_proposal(ctx)" in source
          and 'builder.get_data("wildcard", "current", {})' in source
          and 'builder.set_data("wildcard", "current", cur)' in source
          and 'progress_tools = {"coc__check", "coc__san_check", "gen__register_entity",'
              in source
          and 'ctx.state.set_data("wildcard", "current", cur, source=self.name)'
              in source,
          source[:1200])
    check("P08 on_register 不改（无 builder / 无提案概念）",
          "current_proposal_builder" not in on_register
          and "builder" not in on_register
          and 'ctx.state.register_type(' in on_register
          and '"wildcard", version=1,' in on_register,
          on_register[:400])
    check("P08 不新增 op / 工具 / schema（只用 get_data / set_data / append_event）",
          "write_foundation" not in source
          and "add_evidence" not in source
          and "add_system_record" not in source
          and ".apply_event(" not in source
          and ".update_entity(" not in source
          and ".create_entity(" not in source
          and ".add_tag(" not in source
          and ".set_placement(" not in source
          and "register_tool" not in source,
          source[:1200])
    check("P08 集中清单 ROUND1_PLAYER_INPUT_HOOK_TOOLS 不含本支（第 1 轮不产提案）",
          HOOK_TOOL not in ROUND1_PLAYER_INPUT_HOOK_TOOLS
          and "hook__chaos_seed__on_player_input"
              in ROUND1_PLAYER_INPUT_HOOK_TOOLS
          and "hook__threat_rhythm__on_player_input"
              in ROUND1_PLAYER_INPUT_HOOK_TOOLS,
          repr(ROUND1_PLAYER_INPUT_HOOK_TOOLS))
    check("P08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("on_player_input 钩子两阶段迁移（wild_reversal.on_player_input）：")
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
