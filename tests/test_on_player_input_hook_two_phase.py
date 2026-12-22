# -*- coding: utf-8 -*-
"""on_player_input 钩子两阶段迁移：chaos_seed.on_player_input 验收
================================================================================


覆盖
----
P01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）：
    旧直接路径（chaos.current 直写、隐藏指令保留、无提案）；
P02 开关 1：on_player_input 钩子提案进入同一作用域、提案期不落盘、提交落
    chaos.current、提案/回执字段与证据正确、倾向隐藏指令保留；
P03 开关 1：读己写（同作用域前序提案写 chaos.current，后续钩子读取其全部字段）；
P04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘）；
P05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
P06 开关 1：owner 审计（提交写入记在 chaos_seed 名下、无 violation）；
P07 开关 1：偏离概率 / 暗流压力 / 隐藏指令 / trace 保留（含 builder 压力读己写）；
P08 静态断言：game_loop 只在 on_player_input 路径绑定 builder / 有 ops 才加
    system_record；chaos_seed 双路径；on_register / on_new_session 不改；
    不新增 op / 工具 / schema；集中清单含 chaos_seed 第 1 轮 player_input 钩子；
    默认开关仍 0；目标树卫生。

运行：``python -X utf8 -B tests/test_on_player_input_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，不改叙事；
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
from coc.chaos_seed import ChaosSeed  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "chaos_seed"
HOOK_TOOL = "hook__chaos_seed__on_player_input"
SID = "s-chaos-player-input-hook"
BASE_CURRENT = {"seed": 1357, "tendency": "偏恐怖",
                "deviated": False, "range": [8000, 9999]}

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
    cur = dict(BASE_CURRENT)
    cur.update(overrides)
    store.set_data("chaos", "current", cur, source="test")
    return cur


def build(store: StateStore):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = ChaosSeed()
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
                     text: str = "我环顾四周。", session_id: str = SID,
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
        with patch("coc.chaos_seed.random.random", return_value=0.5):
            run_player_input(bus, gateway, store)
        cons = drain(bus)
        check("P01 开关 0：旧路径直接写 chaos.current（deviated=False）、无提案",
              before != snap(store)
              and store.get_data("chaos", "current") == BASE_CURRENT
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief(store.get_data("chaos", "current")))
        check("P01 开关 0：倾向隐藏指令（priority=4）保留",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 4
              and "【混沌种子】本轮按倾向演绎：偏恐怖。" in cons[0].get("content", ""),
              brief(cons))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        with patch("coc.chaos_seed.random.random", return_value=0.5):
            run_player_input(bus, gateway, store)
        drain(bus)
        check("P01 开关 1 无作用域：旧路径直接写 chaos.current、无提案",
              store.get_data("chaos", "current") == BASE_CURRENT
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": store.get_data("chaos", "current")}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_current(store2)
        scope2 = open_scope(gateway2, store2)
        with patch("coc.chaos_seed.random.random", return_value=0.5):
            module2.on_player_input(ctx2, "我环顾四周。")
        cons2 = drain(bus2)
        check("P01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案、隐藏指令保留",
              store2.get_data("chaos", "current") == BASE_CURRENT
              and scope2 is not None and scope2.proposals == []
              and len(cons2) == 1
              and "【混沌种子】本轮按倾向演绎：偏恐怖。" in cons2[0].get("content", ""),
              brief({"current": store2.get_data("chaos", "current"),
                     "proposals": len(scope2.proposals) if scope2 else None,
                     "cons": cons2}))


# ============================================================
# P02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_p02_proposal_and_commit() -> None:
    print("-- P02 开关 1：on_player_input 钩子提案同作用域 / 提交 chaos.current --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        with patch("coc.chaos_seed.random.random", return_value=0.5):
            run_player_input(bus, gateway, store)
        cons = drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        check("P02 提案期不落盘（chaos.current 未写、快照不变、1 个提案）",
              store.get_data("chaos", "current") == BASE_CURRENT
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"current": store.get_data("chaos", "current"),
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
        check("P02 提案 ops 只写 chaos.current（读己写保留种子/倾向/范围）",
              prop is not None
              and prop.ops == [{"op": "set_data", "type": "chaos",
                                "key": "current", "value": BASE_CURRENT}]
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
        check("P02 倾向隐藏指令（priority=4）保留、未偏离无 deviate trace",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 4
              and "【混沌种子】本轮按倾向演绎：偏恐怖。" in cons[0].get("content", "")
              and not module_traces(bus, "deviate"),
              brief({"cons": cons, "deviate": module_traces(bus, "deviate")}))

        rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
        receipt = rep.committed[0] if rep and rep.committed else None
        check("P02 提交成功：chaos.current 落盘、种子/倾向/范围不变、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("chaos", "current") == BASE_CURRENT
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"current": store.get_data("chaos", "current"),
                     "report": rep.public() if rep else None}))
        check("P02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [{"op": "set_data", "type": "chaos",
                                      "key": "current"}]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# P03 读己写：同作用域前序提案
# ============================================================
def test_p03_read_own_write() -> None:
    print("-- P03 开关 1：读己写（同作用域前序提案写 chaos.current）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        scope = open_scope(gateway, store)
        prior_cur = {"seed": 2468, "tendency": "中性",
                     "deviated": True, "range": [0, 9999]}
        prior_builder = gateway.begin_hook_proposal(
            module=MODULE_NAME, hook="on_player_input")
        prior_builder.set_data("chaos", "current", prior_cur)
        prior_builder.add_system_record()
        gateway.finish_hook_proposal(prior_builder)
        with patch("coc.chaos_seed.random.random", return_value=0.5):
            run_player_input(bus, gateway, store)
        drain(bus)
        props = list(scope.proposals)
        expected = {"seed": 2468, "tendency": "中性",
                    "deviated": False, "range": [0, 9999]}
        check("P03 读己写：后一次钩子读到前序提案（seed=2468），已提交仍为基线",
              len(props) == 2
              and props[0].ops[0] == {"op": "set_data", "type": "chaos",
                                      "key": "current", "value": prior_cur}
              and props[1].ops[0] == {"op": "set_data", "type": "chaos",
                                      "key": "current", "value": expected}
              and store.get_data("chaos", "current") == BASE_CURRENT,
              brief({"ops": [p.ops for p in props],
                     "committed": store.get_data("chaos", "current")}))
        rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
        check("P03 同批提交：两次钩子提案按序提交，最终 chaos.current 为后写",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and [r.tool for r in rep.committed] == [HOOK_TOOL, HOOK_TOOL]
              and all(r.writer == MODULE_NAME for r in rep.committed)
              and store.get_data("chaos", "current") == expected,
              brief({"current": store.get_data("chaos", "current"),
                     "report": rep.public() if rep else None}))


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
        with patch("coc.chaos_seed.random.random", return_value=0.0):
            run_player_input(bus, gateway, store)
        drain(bus)
        rep = gateway.rollback_proposals(restore=True)
        check("P04 生成期回滚：提案 expired、chaos.current 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("chaos", "current") == BASE_CURRENT,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status,
                     "current": store.get_data("chaos", "current")}))

        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_current(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        with patch("coc.chaos_seed.random.random", return_value=0.0):
            run_player_input(bus2, gateway2, store2)
        drain(bus2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="终稿正文。")
        check("P04 前置：提交后 chaos.current.deviated=True 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("chaos", "current", {}).get("deviated") is True,
              brief(store2.get_data("chaos", "current")))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("P04 提交后 restore 回滚：chaos.current 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("chaos", "current") == BASE_CURRENT
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief({"report": rep_rb.public() if rep_rb else None,
                     "current": store2.get_data("chaos", "current")}))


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
        with patch("coc.chaos_seed.random.random", return_value=0.5):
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
        check("P05 无叙事引文仍提交成功：chaos.current 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("chaos", "current") == BASE_CURRENT,
              brief({"report": rep.public() if rep else None,
                     "current": store.get_data("chaos", "current")}))


# ============================================================
# P06 owner 审计
# ============================================================
def test_p06_owner_audit() -> None:
    print("-- P06 开关 1：owner 审计记在 chaos_seed 名下 --")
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
            with patch("coc.chaos_seed.random.random", return_value=0.5):
                run_player_input(bus, gateway, store)
            drain(bus)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text="终稿正文。")
            recs = state_access.take_owner_audit()
            receipt = rep.committed[0] if rep and rep.committed else None
            check("P06 回执 writer/actor/tool 记在 chaos_seed 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            chaos_recs = [r for r in recs if r.get("state_type") == "chaos"]
            check("P06 chaos 写入审计归 chaos_seed（非 engine、无 violation）",
                  len(chaos_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in chaos_recs),
                  brief(chaos_recs))
            check("P06 ENFORCE=1 提交后 chaos.current 落盘（owner 硬校验未拦）",
                  scope.status == "committed"
                  and store.get_data("chaos", "current") == BASE_CURRENT,
                  brief({"current": store.get_data("chaos", "current"),
                         "scope": scope.status}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# P07 偏离 / 压力 / 隐藏指令 / trace
# ============================================================
def test_p07_deviation_pressure_trace() -> None:
    print("-- P07 开关 1：偏离概率 / 暗流压力 / 隐藏指令 / trace --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        seed_current(store)
        store.register_type("undercurrent", version=1,
                            description="暗流压力（测试）")
        store.set_data("undercurrent", "pressure", 12.0, source="test")
        scope = open_scope(gateway, store)
        before = snap(store)
        with patch("coc.chaos_seed.random.random", return_value=0.0):
            run_player_input(bus, gateway, store)
        cons = drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        expected = dict(BASE_CURRENT, deviated=True)
        check("P07 偏离命中：提案写 deviated=True，种子/倾向/范围保留、状态不落盘",
              prop is not None
              and prop.ops == [{"op": "set_data", "type": "chaos",
                                "key": "current", "value": expected}]
              and store.get_data("chaos", "current") == BASE_CURRENT
              and snap(store) == before
              and store.get_data("undercurrent", "pressure") == 12.0,
              brief({"ops": prop.ops if prop else None,
                     "current": store.get_data("chaos", "current")}))
        check("P07 偏离隐藏指令（priority=2）保留压力提示（压力低→极轻微异样）",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("priority") == 2
              and "【混沌种子】本轮命中偏离概率" in cons[0].get("content", "")
              and "倾向「偏恐怖」" in cons[0].get("content", "")
              and "当前暗流压力 12：预兆不足" in cons[0].get("content", ""),
              brief(cons))
        check("P07 deviate trace 保留（暗流压力 12）",
              any(t.get("event") == "deviate"
                  and "暗流压力 12" in t.get("detail", "")
                  for t in module_traces(bus, "deviate")),
              brief(module_traces(bus, "deviate")))

        # 压力读己写：同作用域前序提案写 pressure=25，钩子应读 builder 视图
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_current(store2)
        store2.register_type("undercurrent", version=1,
                             description="暗流压力（测试）")
        store2.set_data("undercurrent", "pressure", 5.0, source="test")
        scope2 = open_scope(gateway2, store2)
        prior_pressure = gateway2.begin_hook_proposal(
            module="undercurrent", hook="on_round_end")
        prior_pressure.set_data("undercurrent", "pressure", 25.0)
        prior_pressure.add_system_record()
        gateway2.finish_hook_proposal(prior_pressure)
        with patch("coc.chaos_seed.random.random", return_value=0.0):
            run_player_input(bus2, gateway2, store2)
        cons2 = drain(bus2)
        check("P07 压力读取走 builder：读己写看到前序 pressure=25（非已提交 5）",
              len(cons2) == 1
              and "当前暗流压力 25：预兆充足" in cons2[0].get("content", "")
              and store2.get_data("undercurrent", "pressure") == 5.0
              and any("暗流压力 25" in t.get("detail", "")
                      for t in module_traces(bus2, "deviate")),
              brief({"cons": cons2,
                     "committed": store2.get_data("undercurrent", "pressure"),
                     "trace": module_traces(bus2, "deviate")}))


# ============================================================
# P08 静态断言
# ============================================================
def test_p08_static_assertions() -> None:
    print("-- P08 静态断言：on_player_input 通道 / chaos_seed 双路径 / 集中清单 --")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    cs = (ROOT / "coc" / "chaos_seed.py").read_text(encoding="utf-8")
    helper = gl.split("def _run_player_input_hooks", 1)[1].split(
        "    # ======================================================", 1)[0]
    on_round_end = gl.split("def _run_round_end_hooks", 1)[1].split(
        "async def _run_player_input_hooks", 1)[0]
    on_register = cs.split("def on_register", 1)[1].split(
        "def on_new_session", 1)[0]
    on_new_session = cs.split("def on_new_session", 1)[1].split(
        "def on_player_input", 1)[0]
    on_input = cs.split("def on_player_input", 1)[1]

    check("P08 game_loop on_player_input 执行器绑定 builder、有 ops 才加系统证据并收口",
          "hook=\"on_player_input\"" in helper
          and "with _bind_builder(_hook_builder):" in helper
          and "await self.bus.run_hook_async(" in helper
          and "if _hook_builder.ops:" in helper
          and "_hook_builder.add_system_record()" in helper
          and "self.gateway.finish_hook_proposal(_hook_builder)" in helper
          and "await self._run_player_input_hooks(" in gl,
          helper[:600])
    check("P08 on_round_end 执行器保持原路径（不绑定 on_player_input）",
          'hook="on_player_input"' not in on_round_end
          and "def _run_player_input_hooks" not in on_round_end
          and 'hook="on_round_end"' in on_round_end
          and '_hook_builder.add_system_record()' in on_round_end
          and 'self.gateway.finish_hook_proposal(_hook_builder)' in on_round_end,
          on_round_end[:400])
    check("P08 chaos_seed.on_player_input 有 builder 时 chaos.current 只经 builder 读写",
          "builder = ctx.ai.current_proposal_builder()" in on_input
          and "if builder is not None:" in on_input
          and 'builder.get_data("chaos", "current", None)' in on_input
          and 'builder.set_data("chaos", "current", cur)' in on_input
          and 'builder.get_data("undercurrent", "pressure", 0)' in on_input,
          on_input[:900])
    check("P08 chaos_seed.on_player_input 无 builder 旧路径逐字保留",
          'cur = ctx.state.get_data("chaos", "current") or {' in on_input
          and 'ctx.state.set_data("chaos", "current", cur, source=self.name)'
              in on_input
          and 'pressure = float(ctx.state.get_data("undercurrent", "pressure", 0) or 0)'
              in on_input,
          on_input[:900])
    check("P08 偏离概率 / 暗流压力 / 隐藏指令 / trace 保留",
          'TUNABLE["chaos_seed"]["deviation_probability"]' in on_input
          and "render_chaos_pressure_line(pressure)" in on_input
          and "render_chaos_tendency(cur[\"tendency\"])" in on_input
          and "inject_hidden_instruction(" in on_input
          and 'ctx.bus.trace(self.name, "deviate"' in on_input
          and "【混沌种子】本轮命中偏离概率" in on_input,
          on_input[:900])
    check("P08 on_register / on_new_session 不改（无 builder / 无提案概念）",
          "current_proposal_builder" not in on_register
          and "builder" not in on_register
          and "current_proposal_builder" not in on_new_session
          and "builder" not in on_new_session
          and 'ctx.state.register_type("chaos"' in on_register
          and 'ctx.state.set_data("chaos", "current"' in on_new_session,
          on_register[:400]
          + " | " + on_new_session[:400])
    check("P08 不新增 op / 工具 / schema（on_player_input 只用 get_data/set_data）",
          "write_foundation" not in on_input
          and ".append_event(" not in on_input
          and ".create_entity(" not in on_input
          and ".update_entity(" not in on_input
          and ".add_tag(" not in on_input
          and ".set_placement(" not in on_input
          and ".apply_event(" not in on_input
          and "register_tool" not in cs
          and "add_system_record" not in cs,
          on_input[:900])
    check("P08 集中清单 ROUND1_PLAYER_INPUT_HOOK_TOOLS 含 chaos_seed",
          HOOK_TOOL in ROUND1_PLAYER_INPUT_HOOK_TOOLS
          and "hook__chaos_seed__on_player_input" in ROUND1_PLAYER_INPUT_HOOK_TOOLS,
          repr(ROUND1_PLAYER_INPUT_HOOK_TOOLS))
    check("P08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("on_player_input 钩子两阶段迁移（chaos_seed.on_player_input）：")
    test_p01_old_path()
    test_p02_proposal_and_commit()
    test_p03_read_own_write()
    test_p04_rollback()
    test_p05_system_record()
    test_p06_owner_audit()
    test_p07_deviation_pressure_trace()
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
