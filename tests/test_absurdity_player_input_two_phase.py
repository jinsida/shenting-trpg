# -*- coding: utf-8 -*-
"""on_player_input 钩子两阶段迁移：absurdity_check.on_player_input 验收
================================================================================


覆盖
----
P01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）：
    旧直接路径（wildcard.current 直写、append_event 直写、隐藏指令保留、无提案）；
P02 开关 1：on_player_input 钩子提案进入同一作用域、提案期不落盘、提交
    wildcard.current + event、提案/回执字段与证据正确、隐藏指令/关键词/trace 保留；
P03 开关 1：读己写（同作用域前序提案写 wildcard.current / chaos.current /
    world_foundation.module_config，后续钩子读取其全部字段）；
P04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘）；
P05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
P06 开关 1：owner 审计（提交写入记在 absurdity_check 名下、无 violation）；
P07 开关 1：关键词触发 / 放行概率 / 混沌偏离联动 / 基调联动 / 上限封顶 /
    隐藏指令 / trace 保留；
P08 静态断言：absurdity_check 双路径、on_register 不改、无新 op / 工具 / schema、
    集中清单含 absurdity_check 第 1 轮 player_input 钩子、默认开关仍 0、目标树卫生。

运行：``python -X utf8 -B tests/test_absurdity_player_input_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：程序只裁定放行/婉拒并注入隐藏指令，不改叙事；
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
from coc.absurdity_check import AbsurdityCheck  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "absurdity_check"
HOOK_TOOL = "hook__absurdity_check__on_player_input"
SID = "s-absurdity-player-input-hook"
BASE_WILDCARD = {"triggered": False, "round": 0, "allowed": True}
TRIGGER_TEXT = "我把内裤套在头上。"
PLAIN_TEXT = "我推门进去。"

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


def seed_current(store: StateStore, **overrides) -> dict:
    cur = dict(BASE_WILDCARD)
    cur.update(overrides)
    store.set_data("wildcard", "current", cur, source="test")
    return cur


def build(store: StateStore):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = AbsurdityCheck()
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
                     text: str = PLAIN_TEXT, session_id: str = SID,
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


# ============================================================
# P01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_p01_old_path() -> None:
    print("-- P01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        before = snap(store)
        with patch("coc.absurdity_check.random.random", return_value=0.5):
            run_player_input(bus, gateway, store, TRIGGER_TEXT)
        cons = drain(bus)
        expected = dict(BASE_WILDCARD, triggered=True, round=1, allowed=False)
        events = store.get_events(10)
        check("P01 开关 0：旧路径直接写 wildcard.current、直写事件、无提案",
              before != snap(store)
              and store.get_data("wildcard", "current") == expected
              and len(events) == 1
              and events[0].get("actor") == "离谱行为"
              and events[0].get("target") == "KP"
              and events[0].get("action") == "程序裁定"
              and events[0].get("detail") == "婉拒（p=0.05）"
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": store.get_data("wildcard", "current"),
                     "events": events}))
        check("P01 开关 0：关键词触发 + 婉拒隐藏指令（priority=3）+ ruled trace 保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 3
              and "【离谱行为裁定】程序婉拒" in cons[0].get("content", "")
              and any(t.get("event") == "ruled"
                      and "婉拒（p=0.05）" in t.get("detail", "")
                      for t in module_traces(bus, "ruled")),
              brief({"cons": cons, "trace": module_traces(bus, "ruled")}))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        with patch("coc.absurdity_check.random.random", return_value=0.5):
            run_player_input(bus, gateway, store, PLAIN_TEXT)
        drain(bus)
        expected = dict(BASE_WILDCARD, triggered=False, round=1, allowed=False)
        check("P01 开关 1 无作用域：旧路径直接写 wildcard.current、无事件、无提案",
              store.get_data("wildcard", "current") == expected
              and store.get_events(10) == []
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": store.get_data("wildcard", "current"),
                     "events": store.get_events(10)}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_current(store2)
        scope2 = open_scope(gateway2, store2)
        with patch("coc.absurdity_check.random.random", return_value=0.5):
            module2.on_player_input(ctx2, TRIGGER_TEXT)
        cons2 = drain(bus2)
        expected2 = dict(BASE_WILDCARD, triggered=True, round=1, allowed=False)
        events2 = store2.get_events(10)
        check("P01 开关 1 直接调用（无 builder）：旧路径直接写、直写事件、不产提案",
              store2.get_data("wildcard", "current") == expected2
              and len(events2) == 1
              and events2[0].get("detail") == "婉拒（p=0.05）"
              and scope2 is not None and scope2.proposals == []
              and len(cons2) == 1
              and "【离谱行为裁定】程序婉拒" in cons2[0].get("content", "")
              and any(t.get("event") == "ruled"
                      for t in module_traces(bus2, "ruled")),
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
        seed_current(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        with patch("coc.absurdity_check.random.random", return_value=0.5):
            run_player_input(bus, gateway, store, TRIGGER_TEXT)
        cons = drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        expected = dict(BASE_WILDCARD, triggered=True, round=1, allowed=False)
        expected_ops = [
            {"op": "set_data", "type": "wildcard", "key": "current",
             "value": expected},
            {"op": "append_event", "actor": "离谱行为", "target": "KP",
             "action": "程序裁定", "detail": "婉拒（p=0.05）"},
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
        check("P02 提案 ops 只写 wildcard.current + 离谱行为事件（关键词/放行字段保留）",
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
        check("P02 关键词命中 + 婉拒隐藏指令（priority=3）+ ruled trace 保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 3
              and "【离谱行为裁定】程序婉拒" in cons[0].get("content", "")
              and any(t.get("event") == "ruled"
                      and "婉拒（p=0.05）" in t.get("detail", "")
                      for t in module_traces(bus, "ruled")),
              brief({"cons": cons, "trace": module_traces(bus, "ruled")}))

        rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
        receipt = rep.committed[0] if rep and rep.committed else None
        events = store.get_events(10)
        check("P02 提交成功：wildcard.current 落盘 + 离谱行为事件落盘、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("wildcard", "current") == expected
              and len(events) == 1
              and events[0].get("actor") == "离谱行为"
              and events[0].get("target") == "KP"
              and events[0].get("action") == "程序裁定"
              and events[0].get("detail") == "婉拒（p=0.05）"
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
                  {"op": "append_event", "actor": "离谱行为", "target": "KP",
                   "action": "程序裁定"},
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
    print("-- P03 开关 1：读己写（同作用域前序提案写 wildcard/chaos/world_foundation）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        store.register_type("chaos", version=1, description="chaos（测试）")
        state_access.register_module_writes(
            "wild_reversal", ["wildcard", "event_log"])
        state_access.register_module_writes("chaos_seed", ["chaos"])
        state_access.register_module_writes(
            "module_config_parser", ["world_foundation"])
        scope = open_scope(gateway, store)

        prior_wildcard = {"triggered": False, "round": 0,
                          "allowed": True, "marker": "prior"}
        prior_builder = gateway.begin_hook_proposal(
            module="wild_reversal", hook="on_player_input")
        prior_builder.set_data("wildcard", "current", prior_wildcard)
        prior_builder.add_system_record()
        gateway.finish_hook_proposal(prior_builder)

        prior_chaos = gateway.begin_hook_proposal(
            module="chaos_seed", hook="on_player_input")
        prior_chaos.set_data("chaos", "current", {"deviated": True})
        prior_chaos.add_system_record()
        gateway.finish_hook_proposal(prior_chaos)

        prior_foundation = gateway.begin_hook_proposal(
            module="module_config_parser", hook="on_round_end")
        prior_foundation.write_foundation("module_config", {"tone": "轻松"})
        prior_foundation.add_system_record()
        gateway.finish_hook_proposal(prior_foundation)

        with patch("coc.absurdity_check.random.random", return_value=0.3):
            run_player_input(bus, gateway, store, TRIGGER_TEXT)
        cons = drain(bus)
        props = list(scope.proposals)
        expected = {"triggered": True, "round": 1,
                    "allowed": True, "marker": "prior"}
        expected_event = {
            "op": "append_event", "actor": "离谱行为", "target": "KP",
            "action": "程序裁定", "detail": "放行（p=0.50）"}
        check("P03 读己写：wildcard/chaos/tone 均读前序提案（p=0.05×5×2=0.50）",
              len(props) == 4
              and props[3].ops == [
                  {"op": "set_data", "type": "wildcard", "key": "current",
                   "value": expected},
                  expected_event,
              ]
              and len(cons) == 1
              and "【离谱行为裁定】程序放行" in cons[0].get("content", "")
              and store.get_data("wildcard", "current") == BASE_WILDCARD
              and store.get_data("chaos", "current") is None
              and store.get_data("world_foundation", "module_config") is None,
              brief({"ops": [p.ops for p in props],
                     "committed_wildcard": store.get_data("wildcard", "current"),
                     "cons": cons}))
        rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
        check("P03 同批提交：wildcard/chaos/world_foundation 与前序一致、后写保留 marker",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 4
              and store.get_data("wildcard", "current") == expected
              and store.get_data("chaos", "current") == {"deviated": True}
              and store.get_data("world_foundation", "module_config") == {
                  "tone": "轻松"}
              and store.get_events(10)[-1].get("detail") == "放行（p=0.50）",
              brief({"report": rep.public() if rep else None,
                     "wildcard": store.get_data("wildcard", "current"),
                     "chaos": store.get_data("chaos", "current"),
                     "foundation": store.get_data(
                         "world_foundation", "module_config")}))


# ============================================================
# P04 回滚不落盘
# ============================================================
def test_p04_rollback() -> None:
    print("-- P04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        with patch("coc.absurdity_check.random.random", return_value=0.0):
            run_player_input(bus, gateway, store, TRIGGER_TEXT)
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
        seed_current(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        with patch("coc.absurdity_check.random.random", return_value=0.0):
            run_player_input(bus2, gateway2, store2, TRIGGER_TEXT)
        drain(bus2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="终稿正文。")
        expected = dict(BASE_WILDCARD, triggered=True, round=1, allowed=True)
        check("P04 前置：提交后 wildcard.current.allowed=True 并追加事件",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("wildcard", "current") == expected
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
        seed_current(store)
        scope = open_scope(gateway, store)
        round_scope.clear()
        with patch("coc.absurdity_check.random.random", return_value=0.5):
            run_player_input(bus, gateway, store, TRIGGER_TEXT)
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
        expected = dict(BASE_WILDCARD, triggered=True, round=1, allowed=False)
        check("P05 无叙事引文仍提交成功：wildcard.current/事件落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("wildcard", "current") == expected
              and len(store.get_events(10)) == 1,
              brief({"report": rep.public() if rep else None,
                     "current": store.get_data("wildcard", "current"),
                     "events": store.get_events(10)}))


# ============================================================
# P06 owner 审计
# ============================================================
def test_p06_owner_audit() -> None:
    print("-- P06 开关 1：owner 审计记在 absurdity_check 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store = make_store()
            gateway, bus, module, ctx = build(store)
            seed_current(store)
            scope = open_scope(gateway, store)
            with patch("coc.absurdity_check.random.random", return_value=0.5):
                run_player_input(bus, gateway, store, TRIGGER_TEXT)
            drain(bus)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
            recs = state_access.take_owner_audit()
            receipt = rep.committed[0] if rep and rep.committed else None
            check("P06 回执 writer/actor/tool 记在 absurdity_check 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            wildcard_recs = [r for r in recs if r.get("state_type") == "wildcard"]
            event_recs = [r for r in recs if r.get("state_type") == "event_log"]
            check("P06 wildcard 写入审计归 absurdity_check（非 engine、无 violation）",
                  len(wildcard_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in wildcard_recs),
                  brief(wildcard_recs))
            check("P06 event_log 写入审计归 absurdity_check（非 engine、无 violation）",
                  len(event_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in event_recs),
                  brief(event_recs))
            expected = dict(BASE_WILDCARD, triggered=True, round=1, allowed=False)
            check("P06 ENFORCE=1 提交后 wildcard.current 落盘 + 事件追加（未拦）",
                  scope.status == "committed"
                  and store.get_data("wildcard", "current") == expected
                  and len(store.get_events(10)) == 1,
                  brief({"current": store.get_data("wildcard", "current"),
                         "events": store.get_events(10),
                         "scope": scope.status}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# P07 关键词 / 概率 / 混沌联动 / 基调 / 隐藏指令 / trace
# ============================================================
def test_p07_keyword_probability_tone_trace() -> None:
    print("-- P07 开关 1：关键词 / 概率 / 混沌联动 / 基调 / 隐藏指令 / trace --")
    with env_switch("1"):
        # 1) 关键词未命中：只写 wildcard.current，无事件 / 隐藏指令 / trace
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        scope = open_scope(gateway, store)
        run_player_input(bus, gateway, store, PLAIN_TEXT)
        cons = drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        expected_plain = {"triggered": False, "round": 1, "allowed": False}
        check("P07 关键词未命中：只写 wildcard.current、无事件/指令/trace",
              prop is not None
              and prop.ops == [{"op": "set_data", "type": "wildcard",
                                "key": "current", "value": expected_plain}]
              and cons == []
              and module_traces(bus, "ruled") == []
              and store.get_events(10) == [],
              brief({"ops": prop.ops if prop else None,
                     "cons": cons,
                     "trace": module_traces(bus, "ruled")}))

        # 2) 关键词命中 + 基础概率：random 0.04 < 0.05 → 放行
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_current(store2)
        scope2 = open_scope(gateway2, store2)
        with patch("coc.absurdity_check.random.random", return_value=0.04):
            run_player_input(bus2, gateway2, store2, "我舔了一下墙。")
        cons2 = drain(bus2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        expected2 = {"triggered": True, "round": 1, "allowed": True}
        check("P07 基础概率：random 0.04 < 0.05 → 放行（p=0.05）",
              prop2 is not None
              and prop2.ops == [
                  {"op": "set_data", "type": "wildcard", "key": "current",
                   "value": expected2},
                  {"op": "append_event", "actor": "离谱行为", "target": "KP",
                   "action": "程序裁定", "detail": "放行（p=0.05）"},
              ]
              and len(cons2) == 1
              and cons2[0].get("priority") == 3
              and "【离谱行为裁定】程序放行" in cons2[0].get("content", "")
              and any(t.get("event") == "ruled"
                      and "放行（p=0.05）" in t.get("detail", "")
                      for t in module_traces(bus2, "ruled")),
              brief({"ops": prop2.ops if prop2 else None,
                     "cons": cons2,
                     "trace": module_traces(bus2, "ruled")}))

        # 3) 混沌偏离联动：committed chaos.deviated=True（常规基调）→ p=0.25
        store3 = make_store()
        gateway3, bus3, module3, ctx3 = build(store3)
        seed_current(store3)
        store3.register_type("chaos", version=1, description="chaos（测试）")
        store3.set_data("chaos", "current", {"deviated": True}, source="test")
        scope3 = open_scope(gateway3, store3)
        with patch("coc.absurdity_check.random.random", return_value=0.2):
            run_player_input(bus3, gateway3, store3, TRIGGER_TEXT)
        drain(bus3)
        prop3 = scope3.proposals[0] if scope3.proposals else None
        check("P07 混沌偏离联动：p=0.05×5=0.25，random 0.2 → 放行（p=0.25）",
              prop3 is not None
              and any(op.get("op") == "append_event"
                      and op.get("detail") == "放行（p=0.25）"
                      for op in prop3.ops)
              and any(t.get("event") == "ruled"
                      and "放行（p=0.25）" in t.get("detail", "")
                      for t in module_traces(bus3, "ruled")),
              brief({"ops": prop3.ops if prop3 else None,
                     "trace": module_traces(bus3, "ruled")}))

        # 4) 基调联动：world_foundation.module_config.tone=轻松 → p=0.10
        store4 = make_store()
        gateway4, bus4, module4, ctx4 = build(store4)
        seed_current(store4)
        store4.set_data("world_foundation", "module_config",
                        {"tone": "轻松"}, source="test")
        scope4 = open_scope(gateway4, store4)
        with patch("coc.absurdity_check.random.random", return_value=0.08):
            run_player_input(bus4, gateway4, store4, "我吃掉那只虫子。")
        drain(bus4)
        prop4 = scope4.proposals[0] if scope4.proposals else None
        check("P07 基调联动（轻松×2）：p=0.05×2=0.10，random 0.08 → 放行（p=0.10）",
              prop4 is not None
              and any(op.get("op") == "append_event"
                      and op.get("detail") == "放行（p=0.10）"
                      for op in prop4.ops)
              and any(t.get("event") == "ruled"
                      and "放行（p=0.10）" in t.get("detail", "")
                      for t in module_traces(bus4, "ruled")),
              brief({"ops": prop4.ops if prop4 else None,
                     "trace": module_traces(bus4, "ruled")}))

        # 5) 上限封顶：0.2×5×2=2.0 → min(max_probability=0.6) → p=0.60
        store5 = make_store()
        gateway5, bus5, module5, ctx5 = build(store5)
        seed_current(store5)
        store5.register_type("chaos", version=1, description="chaos（测试）")
        store5.set_data("chaos", "current", {"deviated": True}, source="test")
        store5.set_data("world_foundation", "module_config",
                        {"tone": "轻松"}, source="test")
        scope5 = open_scope(gateway5, store5)
        with patch.dict(config.TUNABLE["absurdity_check"],
                        {"allow_probability": 0.2}):
            with patch("coc.absurdity_check.random.random", return_value=0.59):
                run_player_input(bus5, gateway5, store5, TRIGGER_TEXT)
        drain(bus5)
        prop5 = scope5.proposals[0] if scope5.proposals else None
        check("P07 概率封顶：0.2×5×2=2.0 → p=0.60，random 0.59 → 放行（p=0.60）",
              prop5 is not None
              and any(op.get("op") == "append_event"
                      and op.get("detail") == "放行（p=0.60）"
                      for op in prop5.ops)
              and any(t.get("event") == "ruled"
                      and "放行（p=0.60）" in t.get("detail", "")
                      for t in module_traces(bus5, "ruled")),
              brief({"ops": prop5.ops if prop5 else None,
                     "trace": module_traces(bus5, "ruled")}))


# ============================================================
# P08 静态断言
# ============================================================
def test_p08_static_assertions() -> None:
    print("-- P08 静态断言：absurdity_check 双路径 / 不改 on_register / 集中清单 --")
    source = (ROOT / "coc" / "absurdity_check.py").read_text(encoding="utf-8")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    helper = gl.split("def _run_player_input_hooks", 1)[1].split(
        "    # ======================================================", 1)[0]
    on_register = source.split("def on_register", 1)[1].split(
        "def on_player_input", 1)[0]
    on_input = source.split("def on_player_input", 1)[1]

    check("P08 game_loop on_player_input 执行器绑定 builder、有 ops 才加系统证据并收口",
          'hook="on_player_input"' in helper
          and "with _bind_builder(_hook_builder):" in helper
          and "await self.bus.run_hook_async(" in helper
          and "if _hook_builder.ops:" in helper
          and "_hook_builder.add_system_record()" in helper
          and "self.gateway.finish_hook_proposal(_hook_builder)" in helper
          and "await self._run_player_input_hooks(" in gl,
          helper[:600])
    check("P08 absurdity_check.on_player_input 有 builder 时三处读 + 两处写只经 builder",
          "builder = ctx.ai.current_proposal_builder()" in on_input
          and "if builder is not None:" in on_input
          and 'builder.get_data("wildcard", "current", {})' in on_input
          and 'builder.get_data("chaos", "current", {})' in on_input
          and 'builder.get_data("world_foundation", "module_config", {})'
              in on_input
          and 'builder.set_data("wildcard", "current", cur)' in on_input
          and 'builder.append_event("离谱行为", "KP", "程序裁定",' in on_input,
          on_input[:1200])
    check("P08 absurdity_check.on_player_input 无 builder 旧路径逐字保留",
          'cur = ctx.state.get_data("wildcard", "current", {}) or {}' in on_input
          and 'chaos = ctx.state.get_data("chaos", "current", {}) or {}'
              in on_input
          and 'tone = (ctx.state.get_data("world_foundation", "module_config", {}) or {}).get("tone", "常规")'
              in on_input
          and 'ctx.state.set_data("wildcard", "current", cur, source=self.name)'
              in on_input
          and 'ctx.state.append_event("离谱行为", "KP", "程序裁定",' in on_input,
          on_input[:1200])
    check("P08 关键词触发 / 放行概率 / 混沌联动 / 基调 / 封顶 / 隐藏指令 / trace 保留",
          'cfg["keywords"]' in on_input
          and 'cfg["allow_probability"]' in on_input
          and 'cfg["deviation_multiplier"]' in on_input
          and 'cfg["tone_multiplier"]' in on_input
          and 'cfg["max_probability"]' in on_input
          and "if not triggered:" in on_input
          and "random.random() < prob" in on_input
          and "inject_hidden_instruction(" in on_input
          and 'ctx.bus.trace(self.name, "ruled"' in on_input
          and "【离谱行为裁定】程序放行" in on_input
          and "【离谱行为裁定】程序婉拒" in on_input,
          on_input[:1200])
    check("P08 on_register 不改（无 builder / 无提案概念）",
          "current_proposal_builder" not in on_register
          and "builder" not in on_register
          and 'ctx.state.register_type("wildcard"' in on_register,
          on_register[:400])
    check("P08 不新增 op / 工具 / schema（on_player_input 只用 get_data/set_data/append_event）",
          "write_foundation" not in on_input
          and ".create_entity(" not in on_input
          and ".update_entity(" not in on_input
          and ".add_tag(" not in on_input
          and ".reinforce_tag(" not in on_input
          and ".set_placement(" not in on_input
          and ".apply_event(" not in on_input
          and ".add_entity_entry(" not in on_input
          and "register_tool" not in source
          and "add_system_record" not in source,
          on_input[:1200])
    check("P08 集中清单 ROUND1_PLAYER_INPUT_HOOK_TOOLS 含 absurdity_check",
          HOOK_TOOL in ROUND1_PLAYER_INPUT_HOOK_TOOLS
          and "hook__absurdity_check__on_player_input"
              in ROUND1_PLAYER_INPUT_HOOK_TOOLS
          and "hook__chaos_seed__on_player_input"
              in ROUND1_PLAYER_INPUT_HOOK_TOOLS,
          repr(ROUND1_PLAYER_INPUT_HOOK_TOOLS))
    check("P08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("on_player_input 钩子两阶段迁移（absurdity_check.on_player_input）：")
    test_p01_old_path()
    test_p02_proposal_and_commit()
    test_p03_read_own_write()
    test_p04_rollback()
    test_p05_system_record()
    test_p06_owner_audit()
    test_p07_keyword_probability_tone_trace()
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
