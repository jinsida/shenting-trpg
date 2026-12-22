# -*- coding: utf-8 -*-
"""玩家印记钩子两阶段迁移：player_imprint.on_round_end 验收
========================================================================


覆盖
----
T01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/
    旧假 AI 无访问口：旧直接路径（tool_calls 捕获、extreme checks 台账补记、
    去重、imprint log/counter、高重要性 foundation、trace event 保留）；
    开关 1 无 builder 不产提案；
T02 开关 1：钩子提案进入同一作用域、提案期不落盘、提案字段与 ops 正确
    （imprint log/counter + 高重要性 foundation）、提交落盘、回执与证据正确、
    trace event 保留；
T03 开关 1：读己写（同作用域连续两次钩子读到前序 counter/log 提案；
    第二次提案 counter=2、log 累积；已提交状态不变）；
T04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、快照恢复）；
T05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
T06 开关 1：owner 审计（提交写入 imprint / world_foundation 记在
    player_imprint 名下、无 violation）；
T07 开关 1 / 开关 0：seen 去重（tool_calls 与检定台账同轮去重）、极端档位、
    importance 分级（SAN/HP=高、极端检定=中高、接触新对象=中）、aging 阈值
    （低 30 / 中 60）、地基痕迹不随老化删除、age/imprint trace 保留；
T08 静态断言：on_round_end 经 _hook_proposal 取得 builder 且捕获/老化/读写
    只经 builder、无 builder 旧路径保留、on_player_input 不改、schema / 工具
    不扩充、未新增 op / event_log 写口、集中清单 EXPECTED_HOOK_TOOLS 含
    player_imprint 且 ROUND1 不含、默认开关仍 0。

运行：``python -X utf8 -B tests/test_player_imprint_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，不预判剧情；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder / commit_round，
  不新增 op / 通用层；
· 盲 AI：不改工具 schema / 提示词 / 返回值 / trace 语义。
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
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from _proposal_tools import (  # noqa: E402
    EXPECTED_HOOK_TOOLS, PROPOSAL_TOOL_FILES, ROUND1_HOOK_TOOLS)

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import state_access  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc import attr_gate  # noqa: E402
from coc.player_imprint import PlayerImprint  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "player_imprint"
HOOK_TOOL = "hook__player_imprint__on_round_end"
SID = "s-player-imprint-hook"
ROUND = 1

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
    attr_gate.register(store)      # 检定台账类型（extreme checks 捕获用）
    store.set_round(round_no)
    return store


def build(store: StateStore, round_no: int = ROUND):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = PlayerImprint()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
                        bus, SID, round_no)
    module.on_register(ctx)        # 注册 imprint 类型与 gen__log_imprint 工具
    module._last_ctx = ctx
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_hooks(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
              text: str = "走廊尽头传来水滴声。",
              tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = ROUND) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


def hp_call(before: int = 10, after: int = 8) -> dict:
    return {"name": "trunk__change_hp",
            "result": {"hp_before": before, "hp_after": after}}


def entry(i: int, round_no: int, action: str, target: str, intent: str,
          importance: str) -> dict:
    return {"id": i, "round": round_no, "actor": "PC", "action": action,
            "target": target, "place": "由叙事推断", "intent": intent,
            "importance": importance, "importance_tags": []}


def has_trace(bus: ModuleBus, event: str, detail: str, start: int = 0) -> bool:
    return any(t.get("module") == MODULE_NAME and t.get("event") == event
               and t.get("detail") == detail
               for t in bus.current_trace()[start:])


# ============================================================
# T01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_t01_old_path() -> None:
    print("-- T01 开关 0 / 开关 1 无作用域 / 无 builder / 旧假 AI：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, "火光。", [hp_call()])
        log = store.get_data("imprint", "log", []) or []
        e1 = entry(1, ROUND, "受伤（HP -2）", "自身", "无意", "高")
        check("T01 开关 0：旧路径直接落 imprint log+counter+高重要性 foundation",
              log == [e1]
              and store.get_data("imprint", "counter") == 1
              and store.get_data("world_foundation", "imprint:1")
              == {"round": ROUND, "action": "受伤（HP -2）",
                  "target": "自身", "place": "由叙事推断"}
              and store.get_foundation_layer("imprint:1") == "global",
              brief({"log": log, "counter": store.get_data("imprint", "counter"),
                     "found": store.get_data("world_foundation", "imprint:1")}))
        check("T01 开关 0：trace event 保留、无作用域/无提交报告",
              has_trace(bus, "imprint", "[1] 受伤（HP -2）（高）", trace_before)
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief(bus.current_trace()[trace_before:]))

        # tool_calls（coc__check）与检定台账同一次检定：seen 去重只记 1 条
        store2 = make_store()
        gateway2, bus2, _module2, _ctx2 = build(store2)
        attr_gate.note_check(store2, "侦查", True, "大成功", "test",
                             round_no=ROUND)
        gateway2.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus2, gateway2, store2, "老周掷骰。", [
            {"name": "coc__check",
             "result": {"skill": "侦查", "success_level": "大成功"}}])
        log2 = store2.get_data("imprint", "log", []) or []
        check("T01 开关 0：极端检定去重（tool_calls + 台账只记 1 条、中高、无地基）",
              log2 == [entry(1, ROUND, "侦查极端结果（大成功）", "自身", "有意", "中高")]
              and store2.get_data("imprint", "counter") == 1
              and store2.get_data("world_foundation", "imprint:1") is None,
              brief(log2))

        # 仅台账（大失败）也补记
        store3 = make_store()
        gateway3, bus3, _module3, _ctx3 = build(store3)
        attr_gate.note_check(store3, "聆听", False, "大失败", "test",
                             round_no=ROUND)
        gateway3.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus3, gateway3, store3, "什么都没听见。", [])
        log3 = store3.get_data("imprint", "log", []) or []
        check("T01 开关 0：检定台账补记极端档位（大失败→中高、无地基）",
              log3 == [entry(1, ROUND, "聆听极端结果（大失败）", "自身", "有意", "中高")]
              and store3.get_data("world_foundation", "imprint:1") is None,
              brief(log3))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store4 = make_store()
        gateway4, bus4, _module4, _ctx4 = build(store4)
        gateway4.begin_round(session_id=SID, round_no=ROUND)
        before4 = snap(store4)
        run_hooks(bus4, gateway4, store4, "无作用域。", [hp_call()])
        check("T01 开关 1 无作用域：旧路径直接写、不产提案/不提交",
              before4 != snap(store4)
              and store4.get_data("imprint", "counter") == 1
              and len(store4.get_data("imprint", "log", []) or []) == 1
              and store4.get_data("world_foundation", "imprint:1") is not None
              and gateway4.current_proposal_scope() is None
              and gateway4.last_commit_report is None,
              brief({"log": store4.get_data("imprint", "log")}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store5 = make_store()
        gateway5, bus5, module5, ctx5 = build(store5)
        scope5 = open_scope(gateway5, store5)
        before5 = snap(store5)
        with state_access.writer_scope(MODULE_NAME):
            module5.on_round_end(ctx5, "直接调用。", [hp_call()])
        check("T01 开关 1 有作用域但直接调用（无 builder）：旧路径直接写、不产提案",
              before5 != snap(store5)
              and store5.get_data("imprint", "counter") == 1
              and store5.get_data("world_foundation", "imprint:1") is not None
              and scope5 is not None and scope5.proposals == [],
              brief({"proposals": len(scope5.proposals) if scope5 else None}))

        # 旧假 AI 无 current_proposal_builder 访问口 → 旧路径
        store6 = make_store()
        gateway6, bus6, module6, _ctx6 = build(store6)
        gateway6.begin_round(session_id=SID, round_no=ROUND)
        ctx_legacy = ModuleContext(store6, LegacyAI(), bus6, SID, ROUND)
        with state_access.writer_scope(MODULE_NAME):
            module6.on_round_end(ctx_legacy, "旧假 AI。", [hp_call()])
        check("T01 旧假 AI 无访问口：旧路径写、无异常",
              store6.get_data("imprint", "counter") == 1
              and len(store6.get_data("imprint", "log", []) or []) == 1
              and store6.get_data("world_foundation", "imprint:1") is not None
              and gateway6.current_proposal_scope() is None,
              brief({"log": store6.get_data("imprint", "log")}))


# ============================================================
# T02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_t02_proposal_and_commit() -> None:
    print("-- T02 开关 1：钩子提案同作用域 / log+counter+foundation / 提交 --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        attr_gate.note_check(store, "侦查", True, "大成功", "test",
                             round_no=ROUND)
        scope = open_scope(gateway, store)
        draft = "火光里，灯塔的轮廓塌了下去。"
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, draft, [hp_call()])

        prop = scope.proposals[0] if scope.proposals else None
        e1 = entry(1, ROUND, "受伤（HP -2）", "自身", "无意", "高")
        e2 = entry(2, ROUND, "侦查极端结果（大成功）", "自身", "有意", "中高")
        expected_ops = [
            {"op": "set_data", "type": "imprint", "key": "counter", "value": 1},
            {"op": "set_data", "type": "imprint", "key": "log", "value": [e1]},
            {"op": "write_foundation", "key": "imprint:1",
             "value": {"round": ROUND, "action": "受伤（HP -2）",
                       "target": "自身", "place": "由叙事推断"},
             "layer": "global"},
            {"op": "set_data", "type": "imprint", "key": "counter", "value": 2},
            {"op": "set_data", "type": "imprint", "key": "log",
             "value": [e1, e2]},
        ]
        check("T02 提案期不落盘（快照不变、log/counter/foundation 未写、1 个提案）",
              snap(store) == before
              and store.get_data("imprint", "log") is None
              and store.get_data("imprint", "counter") is None
              and store.get_data("world_foundation", "imprint:1") is None
              and store.get_events() == []
              and len(scope.proposals) == 1,
              brief({"proposals": len(scope.proposals),
                     "log": store.get_data("imprint", "log")}))
        check("T02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:on_round_end:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key)
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        check("T02 提案 ops：counter/log 各两次 + 高重要性 foundation（顺序不变）",
              prop is not None and prop.ops == expected_ops,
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
        check("T02 提案期 trace event 保留（两条 imprint 捕获事件）",
              has_trace(bus, "imprint", "[1] 受伤（HP -2）（高）", trace_before)
              and has_trace(bus, "imprint", "[2] 侦查极端结果（大成功）（中高）",
                            trace_before),
              brief(bus.current_trace()[trace_before:]))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        log = store.get_data("imprint", "log", []) or []
        check("T02 提交成功：log/counter/高重要性 foundation 落盘、无 event_log 写",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("imprint", "counter") == 2
              and log == [e1, e2]
              and store.get_data("world_foundation", "imprint:1")
              == {"round": ROUND, "action": "受伤（HP -2）",
                  "target": "自身", "place": "由叙事推断"}
              and store.get_foundation_layer("imprint:1") == "global"
              and store.get_data("world_foundation", "imprint:2") is None
              and store.get_events() == []
              and prop is not None and prop.status == "committed"
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected),
              brief({"log": log, "counter": store.get_data("imprint", "counter"),
                     "found": store.get_data("world_foundation", "imprint:1"),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))
        check("T02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "set_data", "write_foundation",
                  "set_data", "set_data"]
              and receipt.writes[2].get("type") == "world_foundation"
              and receipt.writes[2].get("key") == "imprint:1"
              and receipt.writes[2].get("layer") == "global"
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# T03 读己写
# ============================================================
def test_t03_read_own_write() -> None:
    print("-- T03 开关 1：读己写（连续钩子 counter 1→2、log 累积）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        e1 = entry(1, ROUND, "受伤（HP -2）", "自身", "无意", "高")
        e2 = entry(2, ROUND, "恢复（HP +1）", "自身", "无意", "高")

        run_hooks(bus, gateway, store, "第一轮。", [hp_call(10, 8)])
        check("T03 第一次钩子：作用域读到 counter=1 / log 1 条、已提交未写",
              len(scope.proposals) == 1
              and scope.get_data("imprint", "counter") == 1
              and scope.get_data("imprint", "log", []) == [e1]
              and store.get_data("imprint", "counter") is None
              and store.get_data("imprint", "log") is None
              and snap(store) == before,
              brief({"scope_log": scope.get_data("imprint", "log", []),
                     "store_log": store.get_data("imprint", "log")}))

        run_hooks(bus, gateway, store, "第二轮。", [hp_call(8, 9)])
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        check("T03 第二次钩子读己写：前序提案可见 → counter=2、log 2 条",
              len(scope.proposals) == 2
              and all(p.tool == HOOK_TOOL for p in scope.proposals)
              and scope.get_data("imprint", "counter") == 2
              and scope.get_data("imprint", "log", []) == [e1, e2]
              and prop2 is not None
              and prop2.ops[0] == {"op": "set_data", "type": "imprint",
                                   "key": "counter", "value": 2}
              and prop2.ops[1] == {"op": "set_data", "type": "imprint",
                                   "key": "log", "value": [e1, e2]}
              and prop2.ops[2].get("op") == "write_foundation"
              and prop2.ops[2].get("key") == "imprint:2"
              and store.get_data("imprint", "counter") is None
              and store.get_data("world_foundation", "imprint:1") is None
              and snap(store) == before,
              brief(prop2.public() if prop2 else None))

        rep = gateway.commit_proposals(state=store, final_text="终稿。")
        log = store.get_data("imprint", "log", []) or []
        check("T03 同批提交：两次提案按序落盘（counter=2、log 2 条、两条地基）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and all(r.tool == HOOK_TOOL for r in rep.committed)
              and store.get_data("imprint", "counter") == 2
              and log == [e1, e2]
              and store.get_data("world_foundation", "imprint:1") is not None
              and store.get_data("world_foundation", "imprint:2") is not None
              and store.get_events() == [],
              brief({"log": log, "events": store.get_events(),
                     "report": rep.public() if rep else None}))


# ============================================================
# T04 回滚
# ============================================================
def test_t04_rollback() -> None:
    print("-- T04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "火光。", [hp_call()])
        rep = gateway.rollback_proposals(restore=True)
        check("T04 生成期回滚：提案 expired、log/counter/foundation 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("imprint", "log") is None
              and store.get_data("imprint", "counter") is None
              and store.list_foundation() == {},
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("T04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 log/counter/foundation
        store2 = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2, "火光。", [hp_call()])
        rep_commit = gateway2.commit_proposals(state=store2, final_text="火光。")
        check("T04 前置：提交后 log/counter/foundation 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("imprint", "counter") == 1
              and len(store2.get_data("imprint", "log", []) or []) == 1
              and store2.get_data("world_foundation", "imprint:1") is not None,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("T04 提交后 restore 回滚：log/counter/foundation 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("imprint", "log") is None
              and store2.get_data("imprint", "counter") is None
              and store2.list_foundation() == {}
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# T05 system_record 证据
# ============================================================
def test_t05_system_record() -> None:
    print("-- T05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        run_hooks(bus, gateway, store, "", [hp_call()])
        prop = scope.proposals[0] if scope.proposals else None
        e1 = entry(1, ROUND, "受伤（HP -2）", "自身", "无意", "高")
        check("T05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and prop.evidence[0].quote == ""
              and prop.ops[1] == {"op": "set_data", "type": "imprint",
                                  "key": "log", "value": [e1]},
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store,
                                       final_text="终稿正文与引文无关。")
        check("T05 无叙事引文仍提交成功：log/counter/foundation 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("imprint", "counter") == 1
              and store.get_data("imprint", "log", []) == [e1]
              and store.get_data("world_foundation", "imprint:1") is not None,
              brief({"report": rep.public() if rep else None,
                     "log": store.get_data("imprint", "log")}))


# ============================================================
# T06 owner 审计
# ============================================================
def test_t06_owner_audit() -> None:
    print("-- T06 开关 1：owner 审计记在 player_imprint 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store = make_store()
            gateway, bus, _module, _ctx = build(store)
            attr_gate.note_check(store, "侦查", True, "大成功", "test",
                                 round_no=ROUND)
            scope = open_scope(gateway, store)
            draft = "火光里，灯塔的轮廓塌了下去。"
            run_hooks(bus, gateway, store, draft, [hp_call()])
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            imp_recs = [r for r in recs if r.get("state_type") == "imprint"]
            foundation_recs = [r for r in recs
                               if r.get("state_type") == "world_foundation"]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("T06 回执 writer/actor/tool 记在 player_imprint 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("T06 imprint set_data 审计归 player_imprint（无 violation）",
                  len(imp_recs) >= 4
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in imp_recs),
                  brief(imp_recs))
            check("T06 world_foundation 审计归 player_imprint（无 violation）",
                  len(foundation_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in foundation_recs),
                  brief(foundation_recs))
            check("T06 提交后 log/counter/foundation 落盘（owner 硬校验未拦）",
                  scope.status == "committed"
                  and store.get_data("imprint", "counter") == 2
                  and len(store.get_data("imprint", "log", []) or []) == 2
                  and store.get_data("world_foundation", "imprint:1") is not None,
                  brief({"counter": store.get_data("imprint", "counter"),
                         "log": store.get_data("imprint", "log")}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# T07 seen 去重 / importance / aging / 地基痕迹
# ============================================================
def test_t07_capture_importance_aging() -> None:
    print("-- T07 开关 1/0：seen 去重 / importance / aging / 地基痕迹 --")
    with env_switch("1"):
        # tool_calls 与台账同轮去重；接触新对象=中；台账大失败=中高
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        attr_gate.note_check(store, "侦查", True, "大成功", "test",
                             round_no=ROUND)
        attr_gate.note_check(store, "聆听", False, "大失败", "test",
                             round_no=ROUND)
        scope = open_scope(gateway, store)
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, "检定。", [
            {"name": "coc__check",
             "result": {"skill": "侦查", "success_level": "大成功"}},
            {"name": "gen__register_entity",
             "result": {"registered": True, "entity_id": "npc_9"}}])
        e1 = entry(1, ROUND, "侦查极端结果（大成功）", "自身", "有意", "中高")
        e2 = {**entry(2, ROUND, "接触新对象：npc_9", "世界", "有意", "中"),
              "place": "由叙事推断"}
        e3 = entry(3, ROUND, "聆听极端结果（大失败）", "自身", "有意", "中高")
        prop = scope.proposals[0] if scope.proposals else None
        check("T07 seen 去重（tool_calls 与台账同轮只记 1 条）+ 接触新对象/大失败",
              prop is not None
              and prop.ops == [
                  {"op": "set_data", "type": "imprint", "key": "counter", "value": 1},
                  {"op": "set_data", "type": "imprint", "key": "log", "value": [e1]},
                  {"op": "set_data", "type": "imprint", "key": "counter", "value": 2},
                  {"op": "set_data", "type": "imprint", "key": "log", "value": [e1, e2]},
                  {"op": "set_data", "type": "imprint", "key": "counter", "value": 3},
                  {"op": "set_data", "type": "imprint", "key": "log", "value": [e1, e2, e3]},
              ]
              and [e["importance"] for e in (e1, e2, e3)] == ["中高", "中", "中高"]
              and snap(store) == before
              and has_trace(bus, "imprint", "[1] 侦查极端结果（大成功）（中高）",
                            trace_before)
              and has_trace(bus, "imprint", "[2] 接触新对象：npc_9（中）",
                            trace_before)
              and has_trace(bus, "imprint", "[3] 聆听极端结果（大失败）（中高）",
                            trace_before),
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store, final_text="检定。")
        check("T07 中/中高条目提交后不写 foundation、counter/log 落盘",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and store.get_data("imprint", "counter") == 3
              and store.get_data("imprint", "log", []) == [e1, e2, e3]
              and store.list_foundation() == {},
              brief({"log": store.get_data("imprint", "log"),
                     "foundation": store.list_foundation()}))

        # SAN 损失 → 高重要性 + 地基
        store2 = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        run_hooks(bus2, gateway2, store2, "恐怖。", [
            {"name": "coc__san_check", "result": {"loss": 3}}])
        prop2 = scope2.proposals[0] if scope2.proposals else None
        san_ok = (prop2 is not None
                  and prop2.ops[2].get("op") == "write_foundation"
                  and prop2.ops[2].get("key") == "imprint:1")
        rep2 = gateway2.commit_proposals(state=store2, final_text="恐怖。")
        check("T07 SAN 损失 → 高重要性条目 + 地基 foundation",
              san_ok and rep2 is not None and rep2.rolled_back is False
              and store2.get_data("imprint", "log", [])
              == [entry(1, ROUND, "目睹恐怖（SAN-3）", "自身", "无意", "高")]
              and store2.get_data("world_foundation", "imprint:1")
              == {"round": ROUND, "action": "目睹恐怖（SAN-3）",
                  "target": "自身", "place": "由叙事推断"},
              brief(prop2.public() if prop2 else None))

        # aging（提案态）：低 30 / 中 60；高地基痕迹保留；老化只经 builder
        store3 = make_store(40)
        gateway3, bus3, _m3, _c3 = build(store3, round_no=40)
        old_low = {"id": 1, "round": 5, "actor": "PC", "action": "旧低危",
                   "target": "无", "place": "旧地", "intent": "无意",
                   "importance": "低", "importance_tags": []}
        old_mid = {**old_low, "id": 2, "importance": "中", "action": "旧中危"}
        old_high = {**old_low, "id": 3, "round": 1, "importance": "高",
                    "action": "旧高危"}
        keep_low = {**old_low, "id": 4, "round": 15, "action": "近低危"}
        kept = [old_mid, old_high, keep_low]
        store3.set_data("imprint", "log", [old_low, old_mid, old_high, keep_low],
                        source="test")
        store3.set_data("imprint", "counter", 4, source="test")
        store3.write_foundation(
            "imprint:3",
            {"round": 1, "action": "旧高危", "target": "无", "place": "旧地"},
            source="test")
        scope3 = open_scope(gateway3, store3, round_no=40)
        before3 = snap(store3)
        trace_before3 = len(bus3.current_trace())
        run_hooks(bus3, gateway3, store3, "旧事。", [], round_no=40)
        prop3 = scope3.proposals[0] if scope3.proposals else None
        check("T07 aging 提案：低 30/中 60 过滤；仅 set_data log 一条 op；不写 counter/foundation",
              prop3 is not None
              and prop3.ops == [{"op": "set_data", "type": "imprint",
                                 "key": "log", "value": kept}]
              and snap(store3) == before3
              and store3.get_data("imprint", "log") == [old_low, old_mid,
                                                         old_high, keep_low]
              and has_trace(bus3, "age", "老化清理 1 条印记（地基痕迹保留）",
                            trace_before3),
              brief(prop3.public() if prop3 else None))
        rep3 = gateway3.commit_proposals(state=store3, final_text="旧事。")
        check("T07 aging 提交：log 保留中/高/近低，地基痕迹不删除",
              rep3 is not None and rep3.rolled_back is False
              and store3.get_data("imprint", "log", []) == kept
              and store3.get_data("imprint", "counter") == 4
              and store3.get_data("world_foundation", "imprint:3")
              == {"round": 1, "action": "旧高危", "target": "无", "place": "旧地"}
              and store3.get_foundation_layer("imprint:3") == "global"
              and store3.get_data("world_foundation", "imprint:1") is None,
              brief({"log": store3.get_data("imprint", "log"),
                     "foundation": store3.list_foundation()}))

    with env_switch("0"):
        # aging 旧路径保留（无 builder 直接写）
        store4 = make_store(40)
        gateway4, bus4, _m4, _c4 = build(store4, round_no=40)
        old_low4 = {"id": 1, "round": 5, "actor": "PC", "action": "旧低危",
                    "target": "无", "place": "旧地", "intent": "无意",
                    "importance": "低", "importance_tags": []}
        old_mid4 = {**old_low4, "id": 2, "importance": "中", "action": "旧中危"}
        old_high4 = {**old_low4, "id": 3, "round": 1, "importance": "高",
                     "action": "旧高危"}
        keep_low4 = {**old_low4, "id": 4, "round": 15, "action": "近低危"}
        kept4 = [old_mid4, old_high4, keep_low4]
        store4.set_data("imprint", "log",
                        [old_low4, old_mid4, old_high4, keep_low4],
                        source="test")
        store4.set_data("imprint", "counter", 4, source="test")
        store4.write_foundation(
            "imprint:3",
            {"round": 1, "action": "旧高危", "target": "无", "place": "旧地"},
            source="test")
        gateway4.begin_round(session_id=SID, round_no=40)
        trace_before4 = len(bus4.current_trace())
        run_hooks(bus4, gateway4, store4, "旧事。", [], round_no=40)
        check("T07 开关 0 aging 旧路径：log 过滤 + 地基痕迹保留 + age trace",
              store4.get_data("imprint", "log", []) == kept4
              and store4.get_data("imprint", "counter") == 4
              and store4.get_data("world_foundation", "imprint:3")
              == {"round": 1, "action": "旧高危", "target": "无", "place": "旧地"}
              and store4.get_data("world_foundation", "imprint:1") is None
              and has_trace(bus4, "age", "老化清理 1 条印记（地基痕迹保留）",
                            trace_before4)
              and gateway4.current_proposal_scope() is None,
              brief({"log": store4.get_data("imprint", "log"),
                     "trace": bus4.current_trace()[trace_before4:]}))


# ============================================================
# T08 静态断言
# ============================================================
def test_t08_static_assertions() -> None:
    print("-- T08 静态断言：双路径 / 清单 / schema / 默认开关 --")
    source = (ROOT / "coc" / "player_imprint.py").read_text(encoding="utf-8")
    docs_src = (ROOT / "docs" / "TOOL-TWO-PHASE.md").read_text(encoding="utf-8")
    hook_prop = source.split("def _hook_proposal", 1)[1].split(
        "def on_round_end", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1].split(
        "def _capture_extreme_checks", 1)[0]
    capture_block = source.split("def _capture_extreme_checks", 1)[1].split(
        "def _judge_importance", 1)[0]
    age_block = source.split("def _age(", 1)[1].split("def _make(", 1)[0]
    make_block = source.split("def _make(", 1)[1].split("def _append(", 1)[0]
    append_block = source.split("def _append(", 1)[1].split("def _next_id(", 1)[0]
    next_id_block = source.split("def _next_id(", 1)[1]
    schema_block = source.split('name="gen__log_imprint",', 1)[1].split(
        "handler=log_imprint,", 1)[0]

    check("T08 on_round_end 经 _hook_proposal 取得 builder（旧假 AI 无访问口 → None）",
          "def _hook_proposal(ctx: ModuleContext):" in source
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in hook_prop
          and "if accessor is None:" in hook_prop
          and "return accessor()" in hook_prop
          and "_hook = self._hook_proposal(ctx)" in on_round_end
          and "current_proposal_builder" not in on_round_end
          and "builder" not in on_round_end,
          brief({"hook_prop": hook_prop}))
    check("T08 on_round_end 全部分支把同一个 _hook 传给 _make/_append/_capture/_age",
          on_round_end.count(", _hook), _hook)") == 4
          and "self._capture_extreme_checks(ctx, seen, _hook)" in on_round_end
          and "self._age(ctx, _hook)" in on_round_end
          and "self._make(ctx," in on_round_end
          and "self._append(ctx," in on_round_end,
          on_round_end[:600])
    check("T08 extreme checks 捕获：hook 参数透传、不直接在捕获块读写 state",
          "def _capture_extreme_checks(self, ctx: ModuleContext, seen: set, hook=None)"
          in source
          and '"有意", "中高", hook), hook)' in capture_block
          and "builder" not in capture_block,
          capture_block[:600])
    check("T08 _age 提案态只经 hook 读写 log、轮次取 hook.scope.round_no",
          "def _age(self, ctx: ModuleContext, hook=None)" in source
          and 'hook.get_data("imprint", "log", [])' in age_block
          and 'hook.set_data("imprint", "log", keep)' in age_block
          and "round_no = hook.scope.round_no" in age_block
          and "builder" not in age_block,
          age_block[:800])
    check("T08 _age 无 builder 旧路径逐字保留（ctx.state 直接写、ctx.round_no）",
          'ctx.state.get_data("imprint", "log", [])' in age_block
          and 'ctx.state.set_data("imprint", "log", keep, source=self.name)'
          in age_block
          and "round_no = ctx.round_no" in age_block,
          age_block[:800])
    check("T08 _make 轮次：builder.scope.round_no / ctx.state.get_round()",
          "builder.scope.round_no" in make_block
          and "ctx.state.get_round()" in make_block)
    check("T08 _append builder 分支：log/foundation 只经 builder",
          'builder.get_data("imprint", "log", [])' in append_block
          and 'builder.set_data("imprint", "log", log)' in append_block
          and "builder.write_foundation(" in append_block
          and "ctx.state" not in append_block.split("if builder is not None:", 1)[1]
          .split("return", 1)[0],
          append_block[:900])
    check("T08 _append 无 builder 旧路径逐字保留",
          'ctx.state.get_data("imprint", "log", [])' in append_block
          and 'ctx.state.set_data("imprint", "log", log, source=self.name)'
          in append_block
          and "ctx.state.write_foundation(" in append_block)
    check("T08 _next_id builder 分支：counter 只经 builder；旧路径保留",
          'builder.get_data("imprint", "counter", 0)' in next_id_block
          and 'builder.set_data("imprint", "counter", n)' in next_id_block
          and 'ctx.state.get_data("imprint", "counter", 0)' in next_id_block
          and 'ctx.state.set_data("imprint", "counter", n, source=self.name)'
          in next_id_block)
    check("T08 trace event 保留、未新增 event_log 写口 / op",
          'ctx.bus.trace(self.name, "imprint"' in source
          and 'ctx.bus.trace(self.name, "age"' in source
          and "append_event" not in source
          and "_typed_data" not in source and "_events" not in source,
          "")
    check("T08 gen__log_imprint handler / schema / write_mode 不改",
          'write_mode="proposal"' in source
          and "handler=log_imprint," in source
          and '"action"' in schema_block and '"target"' in schema_block
          and '"place"' in schema_block and '"intent"' in schema_block
          and '"required": ["action"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block,
          schema_block)
    check("T08 on_player_input / 其他工具不改（无 on_player_input，仅 1 次注册）",
          "def on_player_input" not in source
          and source.count("register_tool(") == 1
          and "def _capture_extreme_checks" in source
          and "def on_round_end" in source)
    check("T08 集中清单 EXPECTED_HOOK_TOOLS 含 player_imprint、ROUND1 不含",
          HOOK_TOOL in EXPECTED_HOOK_TOOLS
          and HOOK_TOOL not in ROUND1_HOOK_TOOLS
          and "hook__tag_settling__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__tag_settling__on_round_end" not in ROUND1_HOOK_TOOLS
          and "hook__time_flow__on_round_end" in ROUND1_HOOK_TOOLS
          and "coc/player_imprint.py" in PROPOSAL_TOOL_FILES,
          repr({"expected": EXPECTED_HOOK_TOOLS,
                "round1": ROUND1_HOOK_TOOLS}))
    check("T08 文档记录 player_imprint 钩子迁移",
          "player_imprint.on_round_end" in docs_src
          and HOOK_TOOL in docs_src
          and "印记钩子迁移" in docs_src)
    check("T08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("玩家印记钩子两阶段迁移（player_imprint.on_round_end）：")
    test_t01_old_path()
    test_t02_proposal_and_commit()
    test_t03_read_own_write()
    test_t04_rollback()
    test_t05_system_record()
    test_t06_owner_audit()
    test_t07_capture_importance_aging()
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
