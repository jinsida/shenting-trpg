# -*- coding: utf-8 -*-
"""世界自洽性钩子两阶段迁移：consistency_check.on_round_end 验收
================================================================================


覆盖
----
T01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/
    旧假 AI 无访问口：旧直接路径（直接写 consistency_last_day / report / open，
    提示灯 / trace / 同轮报告语义保留）；开关 1 无 builder 不产提案；
T02 开关 1：钩子提案进入同一作用域、提案期不落盘、提案字段与 ops 正确、
    提交落三条 foundation（last_day / report / open）、layer 侧表正确、
    回执 writer/actor/tool/writes/证据正确；
T03 开关 1：读己写（同作用域第二次钩子经 builder 读到前序 last_day / open /
    report 提案：倒流检测命中前序 last_day=5，new 只含新 finding、report 同轮
    累加；已提交仍不变；同批提交后落最终值）；
T04 开关 1：同轮报告语义（同轮无新增/解除、open 未变不重写 report/open、不重复
    注入；下一轮解除时 report findings=[]、resolved=1、open 清空、无注入）；
T05 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、layer 侧表恢复）；
T06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
T07 开关 1：owner 审计（提交写入记在 consistency_check 名下、无 violation）；
T08 静态断言：on_round_end 有 builder 分支且三条 consistency_* foundation 写入
    只经 builder、无 builder 旧路径保留、读取/检测/提示/同轮报告语义保留、
    pre_persist / consistency_check_hook / _emit_extra 不改、不新增 op / 工具 /
    schema、集中清单 EXPECTED_HOOK_TOOLS 与 ROUND1_HOOK_TOOLS 含 consistency_check、
    默认开关仍 0、目标树卫生。

运行：``python -X utf8 -B tests/test_consistency_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态/无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，检测只提示不接管；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder / commit_round，
  不新增 op、不新增通用层；
· 盲 AI：不改工具 schema / 提示词 / 返回值。
"""
from __future__ import annotations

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
from coc.consistency_check import ConsistencyCheck  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "consistency_check"
HOOK_TOOL = "hook__consistency_check__on_round_end"
SID = "s-consistency-hook"
ROUND = 1
PC_NAME = "林远"
HP_FINDING = f"数值冲突：{PC_NAME} HP 12 超过上限 10"
TIME_FINDING = "时间冲突：第 5 天倒流回第 2 天"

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


def make_store(round_no: int = ROUND) -> StateStore:
    store = StateStore()
    store.set_round(round_no)
    store.register_type("clock", version=1, description="时钟（测试）")
    return store


def seed_pc(store: StateStore, *, day: int = 3, hp: int = 12,
            hp_max: int = 10) -> str:
    """种下时钟 + 一个 HP 超过上限的 PC（触发「数值冲突」finding）。"""
    store.set_data("clock", "now", {"day": day}, source="test")
    return store.create_entity("pc", {
        "core": {"name": PC_NAME, "hp": hp, "hp_max": hp_max,
                 "san": 50, "san_max": 99},
    }, source="test")


def build(store: StateStore, round_no: int = ROUND):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = ConsistencyCheck()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
                        bus, SID, round_no)
    module._last_ctx = ctx
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_hooks(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
              text: str = "林远按住流血的手臂。",
              tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = ROUND) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


def drain(bus: ModuleBus) -> list[dict]:
    """取走并清空当前 session 的隐藏指令池（按 priority 升序）。"""
    return bus.arbitrate_constraints(session_id=SID)


def conflict_traces(bus: ModuleBus, since: int = 0) -> list[dict]:
    return [t for t in bus.current_trace()[since:]
            if t.get("module") == MODULE_NAME and t.get("event") == "conflict"]


# ============================================================
# T01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_t01_old_path() -> None:
    print("-- T01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        seed_pc(store)
        gateway, bus, _module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, "林远按住流血的手臂。", [])

        check("T01 开关 0：旧路径直接写三条 foundation（last_day/report/open）",
              store.get_data("world_foundation", "consistency_last_day") == 3
              and store.get_data("world_foundation", "consistency_open")
              == [HP_FINDING]
              and store.get_data("world_foundation", "consistency_report")
              == {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                  "resolved": 0, "open": 1}
              and store.get_foundation_layer("consistency_last_day") == "global"
              and store.get_foundation_layer("consistency_report") == "global"
              and store.get_foundation_layer("consistency_open") == "global"
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({
                  "last_day": store.get_data("world_foundation",
                                             "consistency_last_day"),
                  "open": store.get_data("world_foundation", "consistency_open"),
                  "report": store.get_data("world_foundation",
                                           "consistency_report")}))
        cons = drain(bus)
        check("T01 开关 0：隐藏指令【自洽性提示灯】注入保留（priority=2）",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("kind") == "hidden"
              and cons[0].get("priority") == 2
              and "【自洽性提示灯】" in cons[0].get("content", "")
              and HP_FINDING in cons[0].get("content", ""),
              brief(cons))
        check("T01 开关 0：冲突 trace 保留（module=consistency_check / conflict）",
              any(t.get("module") == MODULE_NAME and t.get("event") == "conflict"
                  and HP_FINDING in str(t.get("detail", ""))
                  for t in conflict_traces(bus, trace_before)),
              brief(conflict_traces(bus, trace_before)))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        seed_pc(store)
        gateway, bus, _module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus, gateway, store, "林远按住流血的手臂。", [])
        check("T01 开关 1 无作用域：旧路径直接写三条 foundation、无提案",
              store.get_data("world_foundation", "consistency_last_day") == 3
              and store.get_data("world_foundation", "consistency_open")
              == [HP_FINDING]
              and store.get_data("world_foundation", "consistency_report")
              == {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                  "resolved": 0, "open": 1}
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief(store.get_data("world_foundation", "consistency_report")))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        seed_pc(store2)
        gateway2, bus2, module2, ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        trace2 = len(bus2.current_trace())
        with state_access.writer_scope(MODULE_NAME):
            module2.on_round_end(ctx2, "林远按住流血的手臂。", [])
        check("T01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案、trace 保留",
              store2.get_data("world_foundation", "consistency_last_day") == 3
              and store2.get_data("world_foundation", "consistency_open")
              == [HP_FINDING]
              and scope2 is not None and scope2.proposals == []
              and snap(store2) != before2
              and any(t.get("module") == MODULE_NAME and t.get("event") == "conflict"
                      for t in conflict_traces(bus2, trace2)),
              brief({"open": store2.get_data("world_foundation",
                                             "consistency_open"),
                     "proposals": len(scope2.proposals) if scope2 else None}))

        # 旧假 AI 无 current_proposal_builder 访问口 → 旧路径
        store3 = make_store()
        store3.set_data("clock", "now", {"day": 3}, source="test")
        gateway3, bus3, module3, _ctx3 = build(store3)
        ctx_legacy = ModuleContext(store3, LegacyAI(), bus3, SID, ROUND)
        gateway3.begin_round(session_id=SID, round_no=ROUND)
        with state_access.writer_scope(MODULE_NAME):
            module3.on_round_end(ctx_legacy, "旧假 AI。", [])
        check("T01 旧假 AI 无访问口：走旧路径写 last_day、无异常",
              store3.get_data("world_foundation", "consistency_last_day") == 3
              and gateway3.current_proposal_scope() is None,
              brief(store3.get_data("world_foundation",
                                    "consistency_last_day")))


# ============================================================
# T02 钩子提案同作用域 / 提交 / 三条 foundation
# ============================================================
def test_t02_proposal_and_commit() -> None:
    print("-- T02 开关 1：钩子提案同作用域 / 提交 / 三条 foundation --")
    with env_switch("1"):
        store = make_store()
        seed_pc(store)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        draft = "林远的手臂在流血，他咬着牙按住伤口。"
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, draft, [])

        prop = scope.proposals[0] if scope.proposals else None
        check("T02 提案期不落盘（三条 foundation 未写、快照不变、1 个提案）",
              store.get_data("world_foundation", "consistency_last_day") is None
              and store.get_data("world_foundation", "consistency_report") is None
              and store.get_data("world_foundation", "consistency_open") is None
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"last_day": store.get_data("world_foundation",
                                                "consistency_last_day"),
                     "proposals": len(scope.proposals)}))
        check("T02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:on_round_end:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and int(prop.intent_id.rsplit(":", 1)[-1]) >= 1
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key),
              brief(prop.public() if prop else None))
        expected_ops = [
            {"op": "write_foundation", "key": "consistency_last_day",
             "value": 3, "layer": "global"},
            {"op": "write_foundation", "key": "consistency_report",
             "value": {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                       "resolved": 0, "open": 1},
             "layer": "global"},
            {"op": "write_foundation", "key": "consistency_open",
             "value": [HP_FINDING], "layer": "global"},
        ]
        check("T02 提案 ops：三条 write_foundation（last_day/report/open，layer=global）",
              prop is not None and prop.ops == expected_ops
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("T02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))
        check("T02 提示灯与 trace 在提案期保留",
              any("【自洽性提示灯】" in c.get("content", "")
                  and HP_FINDING in c.get("content", "")
                  for c in drain(bus))
              and any(t.get("module") == MODULE_NAME and t.get("event") == "conflict"
                      for t in conflict_traces(bus, trace_before)),
              brief({"trace": conflict_traces(bus, trace_before)}))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        check("T02 提交成功：三条 foundation 落盘、layer=global、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("world_foundation", "consistency_last_day") == 3
              and store.get_data("world_foundation", "consistency_report")
              == {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                  "resolved": 0, "open": 1}
              and store.get_data("world_foundation", "consistency_open")
              == [HP_FINDING]
              and store.get_foundation_layer("consistency_last_day") == "global"
              and store.get_foundation_layer("consistency_report") == "global"
              and store.get_foundation_layer("consistency_open") == "global"
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"report": rep.public() if rep else None,
                     "last_day": store.get_data("world_foundation",
                                                "consistency_last_day")}))
        check("T02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [
                  {"op": "write_foundation", "type": "world_foundation",
                   "key": "consistency_last_day", "layer": "global"},
                  {"op": "write_foundation", "type": "world_foundation",
                   "key": "consistency_report", "layer": "global"},
                  {"op": "write_foundation", "type": "world_foundation",
                   "key": "consistency_open", "layer": "global"},
              ]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# T03 读己写
# ============================================================
def test_t03_read_own_write() -> None:
    print("-- T03 开关 1：读己写（同作用域第二次钩子读到前序提案）--")
    with env_switch("1"):
        store = make_store()
        seed_pc(store, day=5, hp=12, hp_max=10)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        draft = "林远在第五天按住伤口。"
        before = snap(store)

        run_hooks(bus, gateway, store, draft, [])
        prop1 = scope.proposals[0] if scope.proposals else None
        check("T03 第一次钩子：提案写 last_day=5/report/open，作用域可读、已提交未写",
              prop1 is not None and len(prop1.ops) == 3
              and scope.get_data("world_foundation", "consistency_last_day") == 5
              and scope.get_data("world_foundation", "consistency_open")
              == [HP_FINDING]
              and scope.get_data("world_foundation", "consistency_report")
              == {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                  "resolved": 0, "open": 1}
              and store.get_data("world_foundation", "consistency_last_day",
                                 None) is None
              and store.get_data("world_foundation", "consistency_open",
                                 None) is None
              and snap(store) == before,
              brief({"ops": prop1.ops if prop1 else None,
                     "scope_last_day": scope.get_data(
                         "world_foundation", "consistency_last_day")}))
        drain(bus)   # 清掉第一次的新增提示灯

        # 同一作用域内把时钟拨回第 2 天：若读己写生效（last_day 读到前序提案 5）
        # 应检测到倒流；若只读已提交 state（last_day 缺省 0）则不会报时间冲突。
        store.set_data("clock", "now", {"day": 2}, source="test")
        before_second = snap(store)
        run_hooks(bus, gateway, store, draft, [])
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        expected2 = [
            {"op": "write_foundation", "key": "consistency_last_day",
             "value": 2, "layer": "global"},
            {"op": "write_foundation", "key": "consistency_report",
             "value": {"round": ROUND,
                       "findings": [HP_FINDING, TIME_FINDING], "new": 2,
                       "resolved": 0, "open": 2},
             "layer": "global"},
            {"op": "write_foundation", "key": "consistency_open",
             "value": [HP_FINDING, TIME_FINDING], "layer": "global"},
        ]
        check("T03 第二次钩子读己写：last_day=5 检出倒流、open=[HP] 使 new 只含时间冲突",
              prop2 is not None and prop2.ops == expected2
              and "时间冲突：第 5 天倒流回第 2 天" in str(prop2.ops)
              and scope.get_data("world_foundation", "consistency_last_day") == 2
              and snap(store) == before_second
              and store.get_data("world_foundation", "consistency_last_day",
                                 None) is None,
              brief({"ops": prop2.ops if prop2 else None,
                     "committed_last_day": store.get_data(
                         "world_foundation", "consistency_last_day", None)}))
        cons2 = drain(bus)
        check("T03 第二次钩子只对新增的倒流 finding 注入提示灯一次",
              len(cons2) == 1
              and TIME_FINDING in cons2[0].get("content", "")
              and HP_FINDING not in cons2[0].get("content", ""),
              brief(cons2))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("T03 同批提交：两条提案按序落盘，最终 last_day=2 / open 两条 / report 累加",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and [r.tool for r in rep.committed] == [HOOK_TOOL, HOOK_TOOL]
              and store.get_data("world_foundation", "consistency_last_day") == 2
              and store.get_data("world_foundation", "consistency_open")
              == [HP_FINDING, TIME_FINDING]
              and store.get_data("world_foundation", "consistency_report")
              == {"round": ROUND,
                  "findings": [HP_FINDING, TIME_FINDING], "new": 2,
                  "resolved": 0, "open": 2},
              brief({"report": rep.public() if rep else None,
                     "open": store.get_data("world_foundation",
                                            "consistency_open")}))


# ============================================================
# T04 同轮报告语义 / 解除
# ============================================================
def test_t04_same_round_report_semantics() -> None:
    print("-- T04 开关 1：同轮报告语义（不重写、不重复注入；下一轮解除）--")
    with env_switch("1"):
        store = make_store()
        eid = seed_pc(store)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        draft = "林远按住伤口。"
        run_hooks(bus, gateway, store, draft, [])
        drain(bus)
        trace_after_first = len(bus.current_trace())

        # 同轮第二次：无新增/解除、open 未变 → report/open 不重写、不重复注入
        run_hooks(bus, gateway, store, draft, [])
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        check("T04 同轮第二次：不重写 report/open、不重复注入（仅 last_day 同值写）",
              len(scope.proposals) == 2
              and prop2 is not None
              and prop2.ops == [{"op": "write_foundation",
                                 "key": "consistency_last_day",
                                 "value": 3, "layer": "global"}]
              and scope.get_data("world_foundation", "consistency_report")
              == {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                  "resolved": 0, "open": 1}
              and drain(bus) == []
              and all(p.status == "proposed" for p in scope.proposals),
              brief({"ops": prop2.ops if prop2 else None,
                     "proposals": [p.ops for p in scope.proposals]}))
        check("T04 同轮第二次仍 trace（findings 非空）",
              any(t.get("module") == MODULE_NAME and t.get("event") == "conflict"
                  for t in bus.current_trace()[trace_after_first:]),
              brief(bus.current_trace()[trace_after_first:]))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("T04 前置：同轮提交后 open=[HP]、report open=1",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and store.get_data("world_foundation", "consistency_open")
              == [HP_FINDING]
              and store.get_data("world_foundation", "consistency_report")
              == {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                  "resolved": 0, "open": 1},
              brief({"report": rep.public() if rep else None}))

        # 下一轮：冲突解除 → findings=[]、resolved=1、open 清空、无注入、无 trace
        gateway.finish_proposal_scope()   # 存档确认后本轮作用域退场（不恢复快照）
        store.update_entity(eid, {"core": {"hp": 10}}, source="test")
        store.set_round(2)
        scope2 = open_scope(gateway, store, round_no=2)
        trace_before2 = len(bus.current_trace())
        run_hooks(bus, gateway, store, draft, [], round_no=2)
        prop_res = scope2.proposals[0] if scope2.proposals else None
        expected_res = [
            {"op": "write_foundation", "key": "consistency_last_day",
             "value": 3, "layer": "global"},
            {"op": "write_foundation", "key": "consistency_report",
             "value": {"round": 2, "findings": [], "new": 0,
                       "resolved": 1, "open": 0},
             "layer": "global"},
            {"op": "write_foundation", "key": "consistency_open",
             "value": [], "layer": "global"},
        ]
        check("T04 解除轮：report findings=[]/resolved=1/open=0、open 清空写提案",
              prop_res is not None and prop_res.ops == expected_res
              and drain(bus) == []
              and not any(t.get("module") == MODULE_NAME
                          and t.get("event") == "conflict"
                          for t in bus.current_trace()[trace_before2:]),
              brief({"ops": prop_res.ops if prop_res else None,
                     "trace": bus.current_trace()[trace_before2:]}))
        rep2 = gateway.commit_proposals(state=store, final_text=draft)
        check("T04 解除轮提交：open=[]、report 记 resolved=1",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and store.get_data("world_foundation", "consistency_open") == []
              and store.get_data("world_foundation", "consistency_report")
              == {"round": 2, "findings": [], "new": 0,
                  "resolved": 1, "open": 0},
              brief({"report": rep2.public() if rep2 else None}))


# ============================================================
# T05 回滚不落盘
# ============================================================
def test_t05_rollback() -> None:
    print("-- T05 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        seed_pc(store)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "林远按住伤口。", [])
        rep = gateway.rollback_proposals(restore=True)
        check("T05 生成期回滚：提案 expired、三条 foundation 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("world_foundation", "consistency_last_day") is None
              and store.get_data("world_foundation", "consistency_report") is None
              and store.get_data("world_foundation", "consistency_open") is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))

        store2 = make_store()
        seed_pc(store2)
        gateway2, bus2, _m2, _c2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2, "林远按住伤口。", [])
        rep_commit = gateway2.commit_proposals(state=store2,
                                               final_text="林远按住伤口。")
        check("T05 前置：提交后三条 foundation 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("world_foundation", "consistency_last_day") == 3
              and store2.get_data("world_foundation", "consistency_report")
              == {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                  "resolved": 0, "open": 1}
              and store2.get_data("world_foundation", "consistency_open")
              == [HP_FINDING],
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("T05 提交后 restore 回滚：foundation / layer 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("world_foundation", "consistency_last_day") is None
              and store2.get_data("world_foundation", "consistency_report") is None
              and store2.get_data("world_foundation", "consistency_open") is None
              and store2.get_foundation_layer("consistency_last_day", None) is None
              and store2.get_foundation_layer("consistency_report", None) is None
              and store2.get_foundation_layer("consistency_open", None) is None
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# T06 system_record 证据
# ============================================================
def test_t06_system_record() -> None:
    print("-- T06 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        store.set_data("clock", "now", {"day": 2}, source="test")
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        round_scope.clear()
        run_hooks(bus, gateway, store, "", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("T06 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and prop.ops == [{"op": "write_foundation",
                                "key": "consistency_last_day",
                                "value": 2, "layer": "global"}],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store,
                                       final_text="终稿正文与引文无关。")
        check("T06 无叙事引文仍提交成功：last_day 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("world_foundation", "consistency_last_day") == 2,
              brief({"report": rep.public() if rep else None,
                     "last_day": store.get_data("world_foundation",
                                                "consistency_last_day")}))


# ============================================================
# T07 owner 审计
# ============================================================
def test_t07_owner_audit() -> None:
    print("-- T07 开关 1：owner 审计记在 consistency_check 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store = make_store()
            seed_pc(store)
            gateway, bus, _module, _ctx = build(store)
            scope = open_scope(gateway, store)
            draft = "林远按住伤口。"
            run_hooks(bus, gateway, store, draft, [])
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            found_recs = [r for r in recs
                          if r.get("state_type") == "world_foundation"]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("T07 回执 writer/actor/tool 记在 consistency_check 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("T07 world_foundation 写入审计归 consistency_check（无 violation）",
                  len(found_recs) >= 3
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in found_recs),
                  brief(found_recs))
            check("T07 提交后三条 foundation 落盘（owner 硬校验未拦）",
                  scope.status == "committed"
                  and store.get_data("world_foundation", "consistency_last_day") == 3
                  and store.get_data("world_foundation", "consistency_report")
                  == {"round": ROUND, "findings": [HP_FINDING], "new": 1,
                      "resolved": 0, "open": 1}
                  and store.get_data("world_foundation", "consistency_open")
                  == [HP_FINDING],
                  brief(store.get_data("world_foundation", "consistency_report")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# T08 静态断言
# ============================================================
def test_t08_static_assertions() -> None:
    print("-- T08 静态断言：双路径 / builder 只写 foundation / 其他钩子不改 / 集中清单 --")
    source = (ROOT / "coc" / "consistency_check.py").read_text(encoding="utf-8")
    on_round_end = source.split("    def on_round_end", 1)[1].split(
        "    # ======================================================", 1)[0]
    via_builder = source.split("    def _round_end_via_builder", 1)[1].split(
        "    def _round_end_output", 1)[0]
    output = source.split("    def _round_end_output", 1)[1].split(
        "    def on_round_end", 1)[0]
    carried = source.split("    def _carried_assertion_findings", 1)[1].split(
        "    def check_pre_persist", 1)[0]
    pre_persist = source.split("    def check_pre_persist", 1)[1].split(
        "    def _emit_extra", 1)[0]
    emit_extra = source.split("    def _emit_extra", 1)[1].split(
        "    def _inject", 1)[0]
    stage_hook = source.split("async def consistency_check_hook", 1)[1]

    check("T08 on_round_end 有 builder 分支（经 _hook_proposal / _round_end_via_builder）",
          "def _hook_proposal(ctx):" in source
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in source
          and "return accessor()" in source
          and "self._hook_proposal(ctx)" in on_round_end
          and "if _hook is not None:" in on_round_end
          and "self._round_end_via_builder(_hook, ctx, ai_text, tool_calls)"
          in on_round_end)
    check("T08 builder 分支：三条 foundation 读写只经 builder、不碰 ctx.state 地基写口",
          'builder.get_data("world_foundation",' in via_builder
          and '"consistency_last_day"' in via_builder
          and 'builder.write_foundation("consistency_last_day", day)' in via_builder
          and "builder.get_data," in via_builder
          and "lambda key, value: builder.write_foundation(key, value)"
          in via_builder
          and "ctx.state.write_foundation" not in via_builder
          and 'ctx.state.get_data("world_foundation"' not in via_builder
          and 'get_data("world_foundation", "consistency_open", [])' in output
          and 'get_data("world_foundation", "consistency_report", None)' in output
          and 'write_foundation("consistency_report", report)' in output
          and 'write_foundation("consistency_open", findings)' in output
          and "ctx.state." not in output)
    check("T08 无 builder 旧路径逐字保留（直接读/写 ctx.state 三条 consistency_*）",
          'ctx.state.get_data("world_foundation", "consistency_last_day", 0)'
          in on_round_end
          and 'ctx.state.write_foundation("consistency_last_day", day, source=self.name)'
          in on_round_end
          and "ctx.state.get_data," in on_round_end
          and "ctx.state.write_foundation(" in on_round_end
          and "source=self.name))" in on_round_end)
    check("T08 读己写：carried_assertion_findings 可选经 builder 读 consistency_open",
          "if builder is not None:" in carried
          and 'builder.get_data("world_foundation", "consistency_open", [])'
          in carried
          and 'ctx.state.get_data("world_foundation", "consistency_open", [])'
          in carried)
    check("T08 检测/提示/同轮报告语义保留",
          "ctx.ai.inject_hidden_instruction(" in source
          and "【自洽性提示灯】" in source
          and 'ctx.bus.trace(self.name, "conflict"' in source
          and "new_findings" in output and "resolved" in output
          and '_int_or_zero(prev_report.get("round")) == _int_or_zero(ctx.round_no)'
          in output
          and "self._assertion_already_checked(ctx)" in via_builder
          and "self._entry_findings(ctx, typed)" in via_builder
          and "self._card_findings(ctx, typed)" in via_builder
          and "self._slot_findings(ctx, typed)" in via_builder
          and "self._assertion_findings(ctx, typed, ai_text)" in via_builder)
    check("T08 其他钩子不改（pre_persist / _emit_extra / consistency_check_hook 无 builder）",
          "builder" not in pre_persist
          and "current_proposal_builder" not in pre_persist
          and "builder" not in emit_extra
          and "builder" not in stage_hook
          and 'ctx.state.write_foundation("consistency_report", report, source=self.name)'
          in emit_extra
          and 'ctx.state.write_foundation("consistency_open", open_now, source=self.name)'
          in emit_extra)
    check("T08 不新增 op / 工具 / schema / 其他钩子",
          "register_tool" not in source
          and "def on_player_input" not in source
          and "def on_register" not in source
          and "add_evidence" not in source
          and "add_system_record" not in source
          and ".set_data(" not in source
          and ".append_event(" not in source
          and ".apply_event(" not in source
          and ".update_entity(" not in source
          and ".create_entity(" not in source
          and ".add_tag(" not in source
          and ".set_placement(" not in source
          and 'writes = {"world_foundation", "entity_entry"}' in source
          and 'reads = {"entity", "tag", "clock", "entity_entry", "entity_card", "slot_binding"}'
          in source)
    check("T08 集中清单 EXPECTED_HOOK_TOOLS / ROUND1_HOOK_TOOLS 含 consistency_check",
          "hook__consistency_check__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__consistency_check__on_round_end" in ROUND1_HOOK_TOOLS
          and "hook__clue_chain__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__undercurrent__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__check_trigger__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__wild_reversal__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__world_update__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__world_update__on_round_end" not in ROUND1_HOOK_TOOLS,
          repr({"expected": EXPECTED_HOOK_TOOLS,
                "round1": ROUND1_HOOK_TOOLS}))
    check("T08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("世界自洽性钩子两阶段迁移（consistency_check.on_round_end）：")
    test_t01_old_path()
    test_t02_proposal_and_commit()
    test_t03_read_own_write()
    test_t04_same_round_report_semantics()
    test_t05_rollback()
    test_t06_system_record()
    test_t07_owner_audit()
    test_t08_static_assertions()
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
