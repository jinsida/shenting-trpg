# -*- coding: utf-8 -*-
"""on_player_input 钩子两阶段迁移：threat_rhythm.on_player_input 验收
================================================================================


覆盖
----
P01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）：
    旧直接路径（threat.level 直写、隐藏指令 / trace 保留、无提案）；
P02 开关 1：on_player_input 钩子提案进入同一作用域、提案期不落盘、提交
    threat.level、提案/回执字段与证据正确；
P03 开关 1：读己写（同作用域前序提案写 threat.level / player_state.current /
    undercurrent.pressure，钩子读到前序提案视图）；
P04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘）；
P05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
P06 开关 1：owner 审计（提交写入记在 threat_rhythm 名下、无 violation）；
P07 开关 1：PL 疲惫让位 / 压力 / PC HP/SAN / 危险源 / 威胁等级 / 注入 / trace；
P08 静态断言：threat_rhythm 双路径、on_register 不改、无新 op / 工具 / schema、
    集中清单含 threat_rhythm 第 1 轮 player_input 钩子、默认开关仍 0、目标树卫生。

运行：``python -X utf8 -B tests/test_threat_rhythm_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：程序只计算威胁等级并注入建议，不改叙事；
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
from coc.threat_rhythm import ThreatRhythm, render_threat_level  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "threat_rhythm"
HOOK_TOOL = "hook__threat_rhythm__on_player_input"
SID = "s-threat-rhythm-hook"
PLAYER_INPUT = "我环顾四周。"
BASE_PLAYER_STATE = {"fatigue": False}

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
    # 本钩子读取的输入类型（威胁类型由 on_register 注册）。
    store.register_type("player_state", version=1,
                        description="玩家状态（测试）")
    store.register_type("undercurrent", version=1,
                        description="暗流压力（测试）")
    return store


def build(store: StateStore):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = ThreatRhythm()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
                        bus, SID, 1)
    module._last_ctx = ctx
    bus.run_hook(module.name, "on_register", ctx)
    return gateway, bus, module, ctx


def seed_world(store: StateStore, *, level: int | None = None,
               fatigue: bool = False, pressure: float = 0.0,
               hp: int = 100, hp_max: int = 100,
               san: int = 60, san_max: int = 60,
               danger: bool = False) -> None:
    store.set_data("player_state", "current",
                   {"fatigue": fatigue}, source="test")
    store.set_data("undercurrent", "pressure", pressure, source="test")
    store.create_entity("pc", {"core": {
        "name": "测试PC", "hp": hp, "hp_max": hp_max,
        "san": san, "san_max": san_max}}, source="test")
    if danger:
        npc_id = store.create_entity(
            "npc", {"core": {"name": "危险源"}}, source="test")
        store.add_tag(npc_id, "危险源", source="test")
    if level is not None:
        store.set_data("threat", "level", level, source="test")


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


def hook_case(**seed_kwargs):
    """开关 1 下的单次钩子场景：返回 store/gateway/scope/提案/隐藏指令。"""
    store = make_store()
    gateway, bus, _module, _ctx = build(store)
    seed_world(store, **seed_kwargs)
    scope = open_scope(gateway, store)
    run_player_input(bus, gateway, store)
    cons = drain(bus)
    prop = scope.proposals[0] if scope.proposals else None
    return {"store": store, "gateway": gateway, "bus": bus,
            "scope": scope, "prop": prop, "cons": cons}


def level_op(level: int) -> list[dict]:
    return [{"op": "set_data", "type": "threat", "key": "level",
             "value": level}]


# ============================================================
# P01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_p01_old_path() -> None:
    print("-- P01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, level=2, pressure=60.0)
        before = snap(store)
        run_player_input(bus, gateway, store)
        cons = drain(bus)
        check("P01 开关 0：旧路径直接写 threat.level=1、无提案",
              before != snap(store)
              and store.get_data("threat", "level") == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"level": store.get_data("threat", "level")}))
        check("P01 开关 0：等级 1 隐藏指令（priority=3）与 trace 保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 3
              and render_threat_level(1) in cons[0].get("content", "")
              and any(t.get("event") == "level"
                      and "危机等级 2 → 1" in t.get("detail", "")
                      for t in module_traces(bus, "level")),
              brief({"cons": cons, "trace": module_traces(bus, "level")}))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, level=2, pressure=60.0)
        run_player_input(bus, gateway, store)
        drain(bus)
        check("P01 开关 1 无作用域：旧路径直接写 threat.level=1、无提案",
              store.get_data("threat", "level") == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"level": store.get_data("threat", "level")}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_world(store2, level=2, pressure=60.0)
        scope2 = open_scope(gateway2, store2)
        module2.on_player_input(ctx2, PLAYER_INPUT)
        cons2 = drain(bus2)
        check("P01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案",
              store2.get_data("threat", "level") == 1
              and scope2 is not None and scope2.proposals == []
              and len(cons2) == 1
              and cons2[0].get("priority") == 3
              and render_threat_level(1) in cons2[0].get("content", "")
              and any(t.get("event") == "level"
                      and "危机等级 2 → 1" in t.get("detail", "")
                      for t in module_traces(bus2, "level")),
              brief({"level": store2.get_data("threat", "level"),
                     "proposals": len(scope2.proposals) if scope2 else None,
                     "cons": cons2}))


# ============================================================
# P02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_p02_proposal_and_commit() -> None:
    print("-- P02 开关 1：on_player_input 钩子提案同作用域 / 提交 threat.level --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, level=2, pressure=60.0)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_player_input(bus, gateway, store)
        cons = drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        check("P02 提案期不落盘（threat.level 未写、快照不变、1 个提案）",
              store.get_data("threat", "level") == 2
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"level": store.get_data("threat", "level"),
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
        check("P02 提案 ops 只写 threat.level（压力 60 → 等级 1）",
              prop is not None
              and prop.ops == level_op(1)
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
        check("P02 等级 1 隐藏指令（priority=3）+ level trace 保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 3
              and render_threat_level(1) in cons[0].get("content", "")
              and any(t.get("event") == "level"
                      and "危机等级 2 → 1" in t.get("detail", "")
                      for t in module_traces(bus, "level")),
              brief({"cons": cons, "trace": module_traces(bus, "level")}))

        rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
        receipt = rep.committed[0] if rep and rep.committed else None
        check("P02 提交成功：threat.level=1 落盘、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("threat", "level") == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"level": store.get_data("threat", "level"),
                     "report": rep.public() if rep else None}))
        check("P02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [{"op": "set_data", "type": "threat",
                                      "key": "level"}]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# P03 读己写：同作用域前序提案
# ============================================================
def test_p03_read_own_write() -> None:
    print("-- P03 开关 1：读己写（前序提案 threat.level / player_state / undercurrent）--")
    with env_switch("1"):
        # 1) threat.level：前序提案 2，已提交基线 0 → trace 应按 2 → 1
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, level=0, pressure=60.0)
        scope = open_scope(gateway, store)
        prior_level = gateway.begin_hook_proposal(
            module=MODULE_NAME, hook="on_player_input")
        prior_level.set_data("threat", "level", 2)
        prior_level.add_system_record()
        gateway.finish_hook_proposal(prior_level)
        run_player_input(bus, gateway, store)
        cons = drain(bus)
        props = list(scope.proposals)
        check("P03 读己写：threat.level 读前序提案 2（非已提交 0），trace 2 → 1",
              len(props) == 2
              and props[1].ops == level_op(1)
              and store.get_data("threat", "level") == 0
              and any(t.get("event") == "level"
                      and "危机等级 2 → 1" in t.get("detail", "")
                      for t in module_traces(bus, "level"))
              and len(cons) == 1
              and render_threat_level(1) in cons[0].get("content", ""),
              brief({"ops": [p.ops for p in props],
                     "committed": store.get_data("threat", "level"),
                     "trace": module_traces(bus, "level")}))

        # 2) player_state.current：前序提案 fatigue=True，基线 False → 疲惫让位
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_world(store2, level=2, pressure=60.0, fatigue=False)
        scope2 = open_scope(gateway2, store2)
        prior_state = gateway2.begin_hook_proposal(
            module="player_state_awareness", hook="on_player_input")
        prior_state.set_data("player_state", "current",
                             {"fatigue": True, "marker": "prior"})
        prior_state.add_system_record()
        gateway2.finish_hook_proposal(prior_state)
        run_player_input(bus2, gateway2, store2)
        cons2 = drain(bus2)
        props2 = list(scope2.proposals)
        check("P03 读己写：player_state 读前序提案 fatigue=True → 疲惫让位 level=0",
              len(props2) == 2
              and props2[1].ops == level_op(0)
              and store2.get_data("threat", "level") == 2
              and store2.get_data("player_state", "current") == BASE_PLAYER_STATE
              and len(cons2) == 1
              and cons2[0].get("priority") == 1
              and "【节奏控制·让位】玩家疲惫信号优先" in cons2[0].get("content", "")
              and module_traces(bus2) == [],
              brief({"ops": [p.ops for p in props2],
                     "committed_level": store2.get_data("threat", "level"),
                     "cons": cons2}))

        # 3) undercurrent.pressure：前序提案 60，基线 0 → 等级 1
        store3 = make_store()
        gateway3, bus3, module3, ctx3 = build(store3)
        seed_world(store3, level=2, pressure=0.0)
        scope3 = open_scope(gateway3, store3)
        prior_pressure = gateway3.begin_hook_proposal(
            module="undercurrent", hook="on_round_end")
        prior_pressure.set_data("undercurrent", "pressure", 60.0)
        prior_pressure.add_system_record()
        gateway3.finish_hook_proposal(prior_pressure)
        run_player_input(bus3, gateway3, store3)
        drain(bus3)
        props3 = list(scope3.proposals)
        check("P03 读己写：undercurrent.pressure 读前序提案 60（非已提交 0）→ 等级 1",
              len(props3) == 2
              and props3[1].ops == level_op(1)
              and store3.get_data("undercurrent", "pressure") == 0.0
              and any(t.get("event") == "level"
                      and "危机等级 2 → 1" in t.get("detail", "")
                      for t in module_traces(bus3, "level")),
              brief({"ops": [p.ops for p in props3],
                     "committed_pressure": store3.get_data("undercurrent", "pressure"),
                     "trace": module_traces(bus3, "level")}))


# ============================================================
# P04 回滚不落盘
# ============================================================
def test_p04_rollback() -> None:
    print("-- P04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, level=2, pressure=60.0)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_player_input(bus, gateway, store)
        drain(bus)
        rep = gateway.rollback_proposals(restore=True)
        check("P04 生成期回滚：提案 expired、threat.level 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("threat", "level") == 2,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status,
                     "level": store.get_data("threat", "level")}))

        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_world(store2, level=2, pressure=60.0)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_player_input(bus2, gateway2, store2)
        drain(bus2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="终稿正文。")
        check("P04 前置：提交后 threat.level=1 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("threat", "level") == 1,
              brief(store2.get_data("threat", "level")))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("P04 提交后 restore 回滚：threat.level 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("threat", "level") == 2
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief({"report": rep_rb.public() if rep_rb else None,
                     "level": store2.get_data("threat", "level")}))


# ============================================================
# P05 system_record 证据
# ============================================================
def test_p05_system_record() -> None:
    print("-- P05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_world(store, level=2, pressure=60.0)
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
              and [op.get("op") for op in prop.ops] == ["set_data"],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(
            state=store, final_text="终稿正文与引文无关。")
        check("P05 无叙事引文仍提交成功：threat.level 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("threat", "level") == 1,
              brief({"report": rep.public() if rep else None,
                     "level": store.get_data("threat", "level")}))


# ============================================================
# P06 owner 审计
# ============================================================
def test_p06_owner_audit() -> None:
    print("-- P06 开关 1：owner 审计记在 threat_rhythm 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store = make_store()
            gateway, bus, module, ctx = build(store)
            seed_world(store, level=2, pressure=60.0)
            scope = open_scope(gateway, store)
            run_player_input(bus, gateway, store)
            drain(bus)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
            recs = state_access.take_owner_audit()
            receipt = rep.committed[0] if rep and rep.committed else None
            check("P06 回执 writer/actor/tool 记在 threat_rhythm 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            threat_recs = [r for r in recs if r.get("state_type") == "threat"]
            check("P06 threat 写入审计归 threat_rhythm（非 engine、无 violation）",
                  len(threat_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in threat_recs),
                  brief(threat_recs))
            check("P06 ENFORCE=1 提交后 threat.level 落盘（owner 硬校验未拦）",
                  scope.status == "committed"
                  and store.get_data("threat", "level") == 1,
                  brief({"level": store.get_data("threat", "level"),
                         "scope": scope.status}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# P07 PL 疲惫让位 / 压力 / PC HP/SAN / 危险源 / 等级 / 注入 / trace
# ============================================================
def test_p07_semantics_and_traces() -> None:
    print("-- P07 开关 1：PL 疲惫让位 / 压力 / PC HP/SAN / 危险源 / 等级 / 注入 / trace --")
    with env_switch("1"):
        # 1) PL 疲惫：即使压力/PC/危险源都推高，也让位 level=0 + priority=1 指令
        case = hook_case(level=3, fatigue=True, pressure=60.0,
                         hp=10, hp_max=100, san=10, san_max=100, danger=True)
        check("P07 PL 疲惫让位：level=0、priority=1 指令、无等级注入/无 trace（提前返回）",
              case["prop"] is not None
              and case["prop"].ops == level_op(0)
              and case["store"].get_data("threat", "level") == 3
              and len(case["cons"]) == 1
              and case["cons"][0].get("source") == MODULE_NAME
              and case["cons"][0].get("priority") == 1
              and "【节奏控制·让位】玩家疲惫信号优先：本轮压低威胁感" in case["cons"][0].get("content", "")
              and module_traces(case["bus"]) == [],
              brief({"ops": case["prop"].ops if case["prop"] else None,
                     "cons": case["cons"], "trace": module_traces(case["bus"])}))

        # 2) 无压力 / 正常 PC / 无危险源 → level=0（不注入，等级回落 trace 保留）
        case0 = hook_case(level=2, pressure=0.0, hp=100, hp_max=100,
                          san=60, san_max=60)
        check("P07 无信号：level=0、不注入等级指令、trace 2 → 0 保留",
              case0["prop"] is not None
              and case0["prop"].ops == level_op(0)
              and case0["cons"] == []
              and any(t.get("event") == "level"
                      and "危机等级 2 → 0" in t.get("detail", "")
                      for t in module_traces(case0["bus"], "level")),
              brief({"ops": case0["prop"].ops if case0["prop"] else None,
                     "cons": case0["cons"],
                     "trace": module_traces(case0["bus"], "level")}))

        # 3) 暗流压力达阈值 → +1
        case_p = hook_case(level=2, pressure=50.0)
        check("P07 压力 50：level=1、priority=3 注入、trace 2 → 1",
              case_p["prop"] is not None
              and case_p["prop"].ops == level_op(1)
              and len(case_p["cons"]) == 1
              and case_p["cons"][0].get("priority") == 3
              and case_p["cons"][0].get("content") == render_threat_level(1)
              and any(t.get("event") == "level"
                      and "危机等级 2 → 1" in t.get("detail", "")
                      for t in module_traces(case_p["bus"], "level")),
              brief({"ops": case_p["prop"].ops if case_p["prop"] else None,
                     "cons": case_p["cons"],
                     "trace": module_traces(case_p["bus"], "level")}))

        # 4) PC HP 低 / SAN 低 → 各 +1；同时低只算一次（OR）
        case_hp = hook_case(level=2, pressure=0.0,
                            hp=50, hp_max=100, san=60, san_max=60)
        check("P07 PC HP 50/100：level=1",
              case_hp["prop"] is not None
              and case_hp["prop"].ops == level_op(1),
              brief(case_hp["prop"].ops if case_hp["prop"] else None))
        case_san = hook_case(level=2, pressure=0.0,
                             hp=100, hp_max=100, san=30, san_max=60)
        check("P07 PC SAN 30/60：level=1",
              case_san["prop"] is not None
              and case_san["prop"].ops == level_op(1),
              brief(case_san["prop"].ops if case_san["prop"] else None))
        case_both = hook_case(level=2, pressure=0.0,
                              hp=50, hp_max=100, san=30, san_max=60)
        check("P07 PC HP 与 SAN 同时低：只 +1（OR，非 +2）",
              case_both["prop"] is not None
              and case_both["prop"].ops == level_op(1),
              brief(case_both["prop"].ops if case_both["prop"] else None))

        # 5) 危险源实体 tag → +1
        case_danger = hook_case(level=2, pressure=0.0, danger=True)
        check("P07 危险源 tag：level=1",
              case_danger["prop"] is not None
              and case_danger["prop"].ops == level_op(1),
              brief(case_danger["prop"].ops if case_danger["prop"] else None))

        # 6) 三信号齐全 → level=3（封顶）；等级 3 注入 + trace
        case_all = hook_case(level=1, pressure=60.0,
                             hp=50, hp_max=100, san=30, san_max=60,
                             danger=True)
        check("P07 压力 + PC 低 + 危险源：level=3 封顶、priority=3 注入、trace 1 → 3",
              case_all["prop"] is not None
              and case_all["prop"].ops == level_op(3)
              and len(case_all["cons"]) == 1
              and case_all["cons"][0].get("priority") == 3
              and case_all["cons"][0].get("content") == render_threat_level(3)
              and any(t.get("event") == "level"
                      and "危机等级 1 → 3" in t.get("detail", "")
                      for t in module_traces(case_all["bus"], "level")),
              brief({"ops": case_all["prop"].ops if case_all["prop"] else None,
                     "cons": case_all["cons"],
                     "trace": module_traces(case_all["bus"], "level")}))

        # 7) 等级未变：仍注入（等级>0），但不 trace
        case_same = hook_case(level=1, pressure=50.0)
        check("P07 等级未变 1 → 1：仍注入、无 level trace",
              case_same["prop"] is not None
              and case_same["prop"].ops == level_op(1)
              and len(case_same["cons"]) == 1
              and render_threat_level(1) in case_same["cons"][0].get("content", "")
              and module_traces(case_same["bus"], "level") == [],
              brief({"ops": case_same["prop"].ops if case_same["prop"] else None,
                     "cons": case_same["cons"],
                     "trace": module_traces(case_same["bus"], "level")}))


# ============================================================
# P08 静态断言
# ============================================================
def test_p08_static_assertions() -> None:
    print("-- P08 静态断言：threat_rhythm 双路径 / on_register 不改 / 集中清单 --")
    source = (ROOT / "coc" / "threat_rhythm.py").read_text(encoding="utf-8")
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
    check("P08 threat_rhythm.on_player_input 有 builder 时输入读取与 threat.level 读写经 builder",
          "builder = ctx.ai.current_proposal_builder()" in on_input
          and "if builder is not None:" in on_input
          and 'builder.get_data("player_state", "current", {})' in on_input
          and 'builder.get_data("undercurrent", "pressure", 0)' in on_input
          and "builder.list_entities()" in on_input
          and "builder.list_entities(only_world=False)" in on_input
          and 'builder.get_tags(e["id"])' in on_input
          and 'builder.get_data("threat", "level", -1)' in on_input
          and on_input.count('builder.set_data("threat", "level", 0)') == 1
          and on_input.count('builder.set_data("threat", "level", level)') == 1,
          on_input[:1800])
    check("P08 无 builder 旧路径逐字保留（两处 threat.level 直写 + 信号直读）",
          'ctx.state.get_data("player_state", "current", {})' in on_input
          and 'ctx.state.get_data("undercurrent", "pressure", 0)' in on_input
          and "ctx.state.list_entities()" in on_input
          and 'ctx.state.entities_with_tag("危险源")' in on_input
          and 'ctx.state.get_data("threat", "level", -1)' in on_input
          and on_input.count(
              'ctx.state.set_data("threat", "level", 0, source=self.name)') == 1
          and on_input.count(
              'ctx.state.set_data("threat", "level", level, source=self.name)') == 1,
          on_input[:1800])
    check("P08 PL 疲惫让位 / 压力 / PC HP/SAN / 危险源 / 等级 / 注入 / trace 保留",
          'cfg["pressure_level"]' in on_input
          and 'cfg["low_ratio"]' in on_input
          and 'core.get("hp"' in on_input
          and 'core.get("hp_max"' in on_input
          and 'core.get("san"' in on_input
          and 'core.get("san_max"' in on_input
          and '"危险源"' in on_input
          and "render_threat_level(level)" in on_input
          and "inject_hidden_instruction(" in on_input
          and "【节奏控制·让位】玩家疲惫信号优先：本轮压低威胁感，" in on_input
          and 'ctx.bus.trace(self.name, "level"' in on_input
          and "if level > 0:" in on_input
          and "if level != prev:" in on_input,
          on_input[:1800])
    check("P08 on_register 不改（无 builder / 无提案概念）",
          "current_proposal_builder" not in on_register
          and "builder" not in on_register
          and 'ctx.state.register_type("threat"' in on_register,
          on_register[:400])
    check("P08 不新增 op / 工具 / schema（只用 get_data / list_entities / get_tags / set_data）",
          "append_event" not in on_input
          and "write_foundation" not in on_input
          and ".create_entity(" not in on_input
          and ".update_entity(" not in on_input
          and ".add_tag(" not in on_input
          and ".reinforce_tag(" not in on_input
          and ".set_placement(" not in on_input
          and ".apply_event(" not in on_input
          and ".add_entity_entry(" not in on_input
          and "register_tool" not in source
          and "add_system_record" not in source,
          on_input[:1800])
    check("P08 集中清单 ROUND1_PLAYER_INPUT_HOOK_TOOLS 含 threat_rhythm",
          HOOK_TOOL in ROUND1_PLAYER_INPUT_HOOK_TOOLS
          and "hook__chaos_seed__on_player_input"
              in ROUND1_PLAYER_INPUT_HOOK_TOOLS
          and "hook__absurdity_check__on_player_input"
              in ROUND1_PLAYER_INPUT_HOOK_TOOLS
          and "hook__player_state_awareness__on_player_input"
              in ROUND1_PLAYER_INPUT_HOOK_TOOLS,
          repr(ROUND1_PLAYER_INPUT_HOOK_TOOLS))
    check("P08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("on_player_input 钩子两阶段迁移（threat_rhythm.on_player_input）：")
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
