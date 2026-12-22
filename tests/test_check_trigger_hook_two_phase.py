# -*- coding: utf-8 -*-
"""检定触发钩子两阶段迁移：check_trigger.on_round_end 验收
================================================================================


覆盖
----
C01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）：
    旧直接路径（check_meta 直写、event 直写、候选注入、warn trace 保留、
    实例镜像更新；开关 1 无 builder 不产提案）；
C02 开关 1：钩子提案进入同一作用域、提案期不落盘、提交落 check_meta + event、
    提案/回执字段与顺序正确、实例镜像/隐藏注入/trace 保留；主动检定要求
    （roll_request_hit）提案事件 + 未交棒 warn trace 保留；
C03 开关 1：读己写（同作用域连续两次钩子：基线 5 → 提案 6 → 提案 7，
    已提交仍为 5；同批提交后为 7）；
C04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘，event 不残留）；
C05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
C06 开关 1：owner 审计（提交写入记在 check_trigger 名下，check_meta / event_log
    均无 violation）；
C07 开关 1：注入 / 频率兜底（候选隐藏指令 + 频率提醒 priority=4；已调用检定
    归零不触发频率；主动要求【检定触发】注入不变 + 未交棒 warn trace）；
C08 静态断言：on_round_end 有 builder 分支只经 builder 读写 check_meta /
    append_event、无 builder 旧路径保留、实例镜像/注入/频率/trace 保留、
    on_player_input / on_register 不改、不新增 op、无工具 schema 改动、
    集中清单 EXPECTED_HOOK_TOOLS 含 check_trigger、默认开关仍 0、目标树卫生。

运行：``python -X utf8 -B tests/test_check_trigger_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态/无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，不改叙事、不替 AI 决定是否检定；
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

from _proposal_tools import EXPECTED_HOOK_TOOLS  # noqa: E402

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
from coc.check_trigger import CheckTrigger  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "check_trigger"
HOOK_TOOL = "hook__check_trigger__on_round_end"
SID = "s-check-trigger-hook"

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


def make_store() -> StateStore:
    store = StateStore()
    store.set_round(1)
    return store


def build(store: StateStore):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = CheckTrigger()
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


def run_hooks(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
              text: str = "你环顾四周，注意到门后的痕迹。",
              tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = 1) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


def drain(bus: ModuleBus) -> list[dict]:
    """取走并清空当前 session 的隐藏指令池（按 priority 升序）。"""
    return bus.arbitrate_constraints(session_id=SID)


def warn_traces(bus: ModuleBus, since: int = 0) -> list[dict]:
    return [t for t in bus.current_trace()[since:]
            if t.get("module") == MODULE_NAME and t.get("event") == "warn"]


# ============================================================
# C01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_c01_old_path() -> None:
    print("-- C01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        module.on_player_input(ctx, "我观察四周")
        gateway.begin_round(session_id=SID, round_no=1)
        before_trace = len(bus.current_trace())
        run_hooks(bus, gateway, store, "门后有东西。", [])
        cons = drain(bus)
        check("C01 开关 0：旧路径直接写 check_meta（计数 1 / 候选 ['侦查'] / 实例镜像 1）",
              store.get_data("check_meta", "rounds_since_check") == 1
              and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
              and module._rounds_since_check == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"rounds": store.get_data("check_meta", "rounds_since_check"),
                     "candidates": store.get_data("check_meta", "candidates_last_round")}))
        check("C01 开关 0：直接 append_event 检定候选提示",
              any(e.get("actor") == "检定触发" and e.get("target") == "控制层"
                  and e.get("action") == "检定候选提示"
                  and e.get("detail") == "候选技能: 侦查"
                  for e in store.get_events()),
              brief(store.get_events()))
        check("C01 开关 0：隐藏指令候选 + 未调用 warn trace 保留",
              any(c.get("source") == MODULE_NAME and c.get("priority") == 4
                  and "【检定候选】" in c.get("content", "")
                  and "侦查" in c.get("content", "")
                  for c in cons)
              and any("未调用检定工具" in t.get("detail", "")
                      and "侦查" in t.get("detail", "")
                      for t in warn_traces(bus, before_trace)),
              brief({"cons": cons, "trace": warn_traces(bus, before_trace)}))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        gateway, bus, module, ctx = build(store)
        module.on_player_input(ctx, "我观察四周")
        gateway.begin_round(session_id=SID, round_no=1)
        run_hooks(bus, gateway, store, "码字。", [])
        drain(bus)
        check("C01 开关 1 无作用域：旧路径直接写 check_meta/event、无提案",
              store.get_data("check_meta", "rounds_since_check") == 1
              and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
              and len(store.get_events()) == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"rounds": store.get_data("check_meta", "rounds_since_check"),
                     "events": store.get_events()}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        module2.on_player_input(ctx2, "我观察四周")
        before2 = len(bus2.current_trace())
        with state_access.writer_scope(MODULE_NAME):
            module2.on_round_end(ctx2, "码字。", [])
        cons2 = drain(bus2)
        check("C01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案、trace 保留",
              store2.get_data("check_meta", "rounds_since_check") == 1
              and store2.get_data("check_meta", "candidates_last_round") == ["侦查"]
              and len(store2.get_events()) == 1
              and scope2 is not None and scope2.proposals == []
              and module2._rounds_since_check == 1
              and any("【检定候选】" in c.get("content", "") for c in cons2)
              and any("未调用检定工具" in t.get("detail", "")
                      for t in warn_traces(bus2, before2)),
              brief({"rounds": store2.get_data("check_meta", "rounds_since_check"),
                     "proposals": len(scope2.proposals) if scope2 else None,
                     "trace": warn_traces(bus2, before2)}))


# ============================================================
# C02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_c02_proposal_and_commit() -> None:
    print("-- C02 开关 1：钩子提案同作用域 / 提交 / check_meta + event --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        module.on_player_input(ctx, "我观察四周")
        scope = open_scope(gateway, store)
        draft = "草稿里写了观察。"
        before = snap(store)
        before_trace = len(bus.current_trace())
        run_hooks(bus, gateway, store, draft, [])
        cons = drain(bus)

        prop = scope.proposals[0] if scope.proposals else None
        check("C02 提案期不落盘（check_meta/event 未写、StateStore 快照不变、1 个提案）",
              store.get_data("check_meta", "rounds_since_check") is None
              and store.get_data("check_meta", "candidates_last_round") is None
              and store.get_events() == []
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"rounds": store.get_data("check_meta", "rounds_since_check"),
                     "events": store.get_events(),
                     "proposals": len(scope.proposals)}))
        check("C02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(f"hook:{MODULE_NAME}:on_round_end:r1:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and int(prop.intent_id.rsplit(":", 1)[-1]) >= 1
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key),
              brief(prop.public() if prop else None))
        expected_ops = [
            {"op": "set_data", "type": "check_meta",
             "key": "rounds_since_check", "value": 1},
            {"op": "set_data", "type": "check_meta",
             "key": "candidates_last_round", "value": ["侦查"]},
            {"op": "append_event", "actor": "检定触发", "target": "控制层",
             "action": "检定候选提示", "detail": "候选技能: 侦查"},
        ]
        check("C02 提案 ops 顺序：check_meta rounds/candidates → 检定候选提示 event",
              prop is not None and prop.ops == expected_ops
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        check("C02 实例镜像 / 隐藏注入 / 未调用 warn trace 保留",
              module._rounds_since_check == 1
              and any(c.get("source") == MODULE_NAME and c.get("priority") == 4
                      and "【检定候选】" in c.get("content", "")
                      and "侦查" in c.get("content", "")
                      for c in cons)
              and any("未调用检定工具" in t.get("detail", "")
                      for t in warn_traces(bus, before_trace)),
              brief({"mirror": module._rounds_since_check,
                     "cons": cons,
                     "trace": warn_traces(bus, before_trace)}))
        evid = prop.evidence if prop is not None else []
        check("C02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        events = store.get_events()
        check("C02 提交成功：check_meta 落盘 + event 落盘、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("check_meta", "rounds_since_check") == 1
              and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
              and len(events) == 1
              and events[0].get("actor") == "检定触发"
              and events[0].get("target") == "控制层"
              and events[0].get("action") == "检定候选提示"
              and events[0].get("detail") == "候选技能: 侦查"
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"rounds": store.get_data("check_meta", "rounds_since_check"),
                     "events": events,
                     "report": rep.public() if rep else None}))
        check("C02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [
                  {"op": "set_data", "type": "check_meta",
                   "key": "rounds_since_check"},
                  {"op": "set_data", "type": "check_meta",
                   "key": "candidates_last_round"},
                  {"op": "append_event", "actor": "检定触发",
                   "target": "控制层", "action": "检定候选提示"},
              ]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))

        # ---- 主动检定要求（roll_request_hit）：提案事件 + 未交棒 warn trace ----
        store_r = make_store()
        gateway_r, bus_r, module_r, ctx_r = build(store_r)
        module_r.on_player_input(ctx_r, "让我掷个硬币")
        drain(bus_r)   # on_player_input 的【检定触发】隐藏指令单独在 C07 断言
        scope_r = open_scope(gateway_r, store_r)
        before_trace_r = len(bus_r.current_trace())
        run_hooks(bus_r, gateway_r, store_r, "草稿。", [])
        prop_r = scope_r.proposals[0] if scope_r.proposals else None
        expected_ops_r = [
            {"op": "set_data", "type": "check_meta",
             "key": "rounds_since_check", "value": 1},
            {"op": "set_data", "type": "check_meta",
             "key": "candidates_last_round", "value": []},
            {"op": "append_event", "actor": "检定触发", "target": "控制层",
             "action": "主动检定要求识别", "detail": "命中表述: 让我掷"},
        ]
        check("C02 主动检定要求：提案含 主动检定要求识别 event、候选为空、未交棒 warn 保留",
              prop_r is not None and prop_r.ops == expected_ops_r
              and module_r._rounds_since_check == 1
              and any("未交棒" in t.get("detail", "")
                      for t in warn_traces(bus_r, before_trace_r)),
              brief({"ops": prop_r.ops if prop_r else None,
                     "trace": warn_traces(bus_r, before_trace_r)}))
        rep_r = gateway_r.commit_proposals(state=store_r, final_text="草稿。")
        events_r = store_r.get_events()
        check("C02 主动检定要求提交：事件落盘（主动检定要求识别 / 命中表述: 让我掷）",
              rep_r is not None and rep_r.rolled_back is False
              and len(rep_r.committed) == 1
              and len(events_r) == 1
              and events_r[0].get("action") == "主动检定要求识别"
              and events_r[0].get("detail") == "命中表述: 让我掷",
              brief({"events": events_r,
                     "report": rep_r.public() if rep_r else None}))


# ============================================================
# C03 读己写：同作用域连续钩子
# ============================================================
def test_c03_read_own_write() -> None:
    print("-- C03 开关 1：读己写（基线与同作用域前序提案）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        store.set_data("check_meta", "rounds_since_check", 5, source="test")
        module.on_player_input(ctx, "我观察四周")
        scope = open_scope(gateway, store)
        drain(bus)
        run_hooks(bus, gateway, store, "第一轮。", [])
        run_hooks(bus, gateway, store, "第一轮。", [])
        props = list(scope.proposals)
        check("C03 读己写：第二次钩子读到同作用域前序提案（5→6→7），已提交仍为 5",
              len(props) == 2
              and props[0].ops[0] == {"op": "set_data", "type": "check_meta",
                                      "key": "rounds_since_check", "value": 6}
              and props[1].ops[0] == {"op": "set_data", "type": "check_meta",
                                      "key": "rounds_since_check", "value": 7}
              and store.get_data("check_meta", "rounds_since_check") == 5,
              brief({"ops": [p.ops for p in props],
                     "committed": store.get_data("check_meta", "rounds_since_check")}))
        rep = gateway.commit_proposals(state=store, final_text="第一轮。")
        check("C03 同批提交：最终 check_meta=7、两次候选 event 按序落盘",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and [r.tool for r in rep.committed] == [HOOK_TOOL, HOOK_TOOL]
              and all(r.writer == MODULE_NAME for r in rep.committed)
              and store.get_data("check_meta", "rounds_since_check") == 7
              and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
              and len(store.get_events()) == 2
              and all(e.get("action") == "检定候选提示"
                      for e in store.get_events()),
              brief({"rounds": store.get_data("check_meta", "rounds_since_check"),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))


# ============================================================
# C04 回滚不落盘
# ============================================================
def test_c04_rollback() -> None:
    print("-- C04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        module.on_player_input(ctx, "我观察四周")
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "门后。", [])
        rep = gateway.rollback_proposals(restore=True)
        check("C04 生成期回滚：提案 expired、check_meta/event 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("check_meta", "rounds_since_check") is None
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status,
                     "events": store.get_events()}))

        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        module2.on_player_input(ctx2, "我观察四周")
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2, "门后。", [])
        rep_commit = gateway2.commit_proposals(state=store2, final_text="门后。")
        check("C04 前置：提交后 check_meta/event 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("check_meta", "rounds_since_check") == 1
              and len(store2.get_events()) == 1,
              brief({"rounds": store2.get_data("check_meta", "rounds_since_check"),
                     "events": store2.get_events()}))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("C04 提交后 restore 回滚：check_meta/event 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("check_meta", "rounds_since_check") is None
              and store2.get_data("check_meta", "candidates_last_round") is None
              and store2.get_events() == []
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief({"report": rep_rb.public() if rep_rb else None,
                     "events": store2.get_events()}))


# ============================================================
# C05 system_record 证据
# ============================================================
def test_c05_system_record() -> None:
    print("-- C05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        module.on_player_input(ctx, "我观察四周")
        scope = open_scope(gateway, store)
        round_scope.clear()
        run_hooks(bus, gateway, store, "", [])
        drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        check("C05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and [op.get("op") for op in prop.ops]
              == ["set_data", "set_data", "append_event"],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store, final_text="终稿正文与引文无关。")
        check("C05 无叙事引文仍提交成功：check_meta+event 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("check_meta", "rounds_since_check") == 1
              and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
              and len(store.get_events()) == 1,
              brief({"report": rep.public() if rep else None,
                     "events": store.get_events()}))


# ============================================================
# C06 owner 审计
# ============================================================
def test_c06_owner_audit() -> None:
    print("-- C06 开关 1：owner 审计记在 check_trigger 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            gateway, bus, module, ctx = build(store)
            module.on_player_input(ctx, "我观察四周")
            scope = open_scope(gateway, store)
            drain(bus)
            run_hooks(bus, gateway, store, "门后。", [])
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text="门后。")
            recs = state_access.take_owner_audit()
            receipt = rep.committed[0] if rep and rep.committed else None
            check("C06 回执 writer/actor/tool 记在 check_trigger 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            cm_recs = [r for r in recs if r.get("state_type") == "check_meta"]
            ev_recs = [r for r in recs if r.get("state_type") == "event_log"]
            check("C06 check_meta 写入审计归 check_trigger（非 engine、无 violation）",
                  len(cm_recs) >= 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in cm_recs),
                  brief(cm_recs))
            check("C06 event_log 追加审计归 check_trigger（无 violation）",
                  len(ev_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in ev_recs),
                  brief(ev_recs))
            check("C06 提交后 check_meta/event 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and store.get_data("check_meta", "rounds_since_check") == 1
                  and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
                  and len(store.get_events()) == 1,
                  brief({"rounds": store.get_data("check_meta", "rounds_since_check"),
                         "events": store.get_events()}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# C07 注入 / 频率兜底 / 主动要求
# ============================================================
def test_c07_injection_and_frequency() -> None:
    print("-- C07 开关 1：注入 / 频率兜底 / 已调用归零 / 主动要求 --")
    with env_switch("1"):
        # 候选 + 频率兜底：基线 3 → 4 触发提醒
        store = make_store()
        gateway, bus, module, ctx = build(store)
        store.set_data("check_meta", "rounds_since_check", 3, source="test")
        module.on_player_input(ctx, "我观察四周")
        scope = open_scope(gateway, store)
        drain(bus)
        before_trace = len(bus.current_trace())
        run_hooks(bus, gateway, store, "草稿。", [])
        cons = drain(bus)
        prop = scope.proposals[0] if scope.proposals else None
        check("C07 频率兜底：基线 3→4 触发【频率兜底】；候选【检定候选】均 priority=4",
              prop is not None
              and prop.ops[0] == {"op": "set_data", "type": "check_meta",
                                  "key": "rounds_since_check", "value": 4}
              and module._rounds_since_check == 4
              and len(cons) == 2
              and all(c.get("source") == MODULE_NAME and c.get("priority") == 4
                      for c in cons)
              and "【检定候选】" in cons[0].get("content", "")
              and "侦查" in cons[0].get("content", "")
              and "【频率兜底】" in cons[1].get("content", "")
              and "已经 4 轮" in cons[1].get("content", ""),
              brief({"ops": prop.ops if prop else None, "cons": cons}))
        check("C07 候选 / 未调用 warn trace 保留",
              any("未调用检定工具" in t.get("detail", "")
                  and "侦查" in t.get("detail", "")
                  for t in warn_traces(bus, before_trace)),
              brief(warn_traces(bus, before_trace)))

        # 已调用检定：计数归零、不触发频率兜底、无未调用 warn
        store_c = make_store()
        gateway_c, bus_c, module_c, ctx_c = build(store_c)
        store_c.set_data("check_meta", "rounds_since_check", 3, source="test")
        module_c.on_player_input(ctx_c, "我观察四周")
        scope_c = open_scope(gateway_c, store_c)
        drain(bus_c)
        before_trace_c = len(bus_c.current_trace())
        run_hooks(bus_c, gateway_c, store_c, "草稿。", [{"name": "coc__check"}])
        cons_c = drain(bus_c)
        prop_c = scope_c.proposals[0] if scope_c.proposals else None
        check("C07 已调用检定：计数归零、不触发频率兜底、无未调用 warn",
              prop_c is not None
              and prop_c.ops[0] == {"op": "set_data", "type": "check_meta",
                                    "key": "rounds_since_check", "value": 0}
              and not any("【频率兜底】" in c.get("content", "") for c in cons_c)
              and not warn_traces(bus_c, before_trace_c)
              and any("【检定候选】" in c.get("content", "") for c in cons_c),
              brief({"ops": prop_c.ops if prop_c else None,
                     "cons": cons_c,
                     "trace": warn_traces(bus_c, before_trace_c)}))

        # 主动要求：on_player_input【检定触发】注入不变；轮末事件 + 未交棒 warn + 频率兜底
        store_r = make_store()
        gateway_r, bus_r, module_r, ctx_r = build(store_r)
        store_r.set_data("check_meta", "rounds_since_check", 3, source="test")
        module_r.on_player_input(ctx_r, "让我掷个硬币")
        cons_input = drain(bus_r)
        before_trace_r = len(bus_r.current_trace())
        run_hooks(bus_r, gateway_r, store_r, "草稿。", [])
        cons_hook = drain(bus_r)
        check("C07 主动要求：on_player_input【检定触发】（priority=2）注入不变",
              len(cons_input) == 1
              and cons_input[0].get("source") == MODULE_NAME
              and cons_input[0].get("priority") == 2
              and "【检定触发】" in cons_input[0].get("content", "")
              and "让我掷" in cons_input[0].get("content", ""),
              brief(cons_input))
        check("C07 主动要求轮末：未交棒 warn + 频率兜底（已 4 轮）保留",
              any("未交棒" in t.get("detail", "")
                  for t in warn_traces(bus_r, before_trace_r))
              and any("【频率兜底】" in c.get("content", "")
                      and "已经 4 轮" in c.get("content", "")
                      for c in cons_hook),
              brief({"trace": warn_traces(bus_r, before_trace_r),
                     "cons": cons_hook}))


# ============================================================
# C08 静态断言
# ============================================================
def test_c08_static_assertions() -> None:
    print("-- C08 静态断言：双路径 / 不改 on_player_input / 不新增 op / 集中清单 --")
    source = (ROOT / "coc" / "check_trigger.py").read_text(encoding="utf-8")
    on_player_input = source.split("def on_player_input", 1)[1].split(
        "def _hook_proposal", 1)[0]
    helper = source.split("def _round_end_via_builder", 1)[1].split(
        "def on_round_end", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1]

    check("C08 on_round_end 有 builder 分支（经 _hook_proposal / _round_end_via_builder）",
          "def _hook_proposal(ctx: ModuleContext):" in source
          and "return ctx.ai.current_proposal_builder()" in source
          and "def _round_end_via_builder(self, builder, ctx: ModuleContext," in source
          and "self._hook_proposal(ctx)" in on_round_end
          and "if _hook is not None:" in on_round_end
          and "self._round_end_via_builder(_hook, ctx, tool_calls)" in on_round_end)
    check("C08 builder 分支：check_meta 读取 / set_data / append_event 只经 builder",
          'builder.get_data("check_meta", "rounds_since_check", 0)' in helper
          and 'builder.set_data("check_meta", "rounds_since_check", rounds_since_check)' in helper
          and 'builder.set_data("check_meta", "candidates_last_round", self.candidate_skills_this_round)' in helper
          and 'builder.append_event("检定触发", "控制层", "主动检定要求识别"' in helper
          and 'builder.append_event("检定触发", "控制层", "检定候选提示"' in helper
          and "ctx.state.set_data" not in helper
          and "ctx.state.append_event" not in helper
          and "ctx.state.get_data" not in helper)
    check("C08 builder 分支保留实例镜像 / 隐藏注入 / 频率兜底 / warn trace",
          "self._rounds_since_check = rounds_since_check" in helper
          and "inject_hidden_instruction(" in helper
          and "【检定候选】" in helper and "【频率兜底】" in helper
          and 'ctx.bus.trace(self.name, "warn"' in helper
          and 'TUNABLE["check_trigger"]["frequency_reminder_rounds"]' in helper)
    check("C08 on_round_end 无 builder 旧路径逐字保留",
          'rounds_since_check = int(ctx.state.get_data("check_meta", "rounds_since_check", 0) or 0)' in on_round_end
          and 'ctx.state.set_data("check_meta", "rounds_since_check", rounds_since_check, source=self.name)' in on_round_end
          and 'ctx.state.set_data("check_meta", "candidates_last_round", self.candidate_skills_this_round,' in on_round_end
          and 'ctx.state.append_event("检定触发", "控制层", "主动检定要求识别"' in on_round_end
          and 'ctx.state.append_event("检定触发", "控制层", "检定候选提示"' in on_round_end
          and "source=self.name)" in on_round_end)
    check("C08 on_player_input 不改（无 builder / 仍直接注入与词表匹配）",
          "current_proposal_builder" not in on_player_input
          and "_hook_proposal" not in on_player_input
          and "builder" not in on_player_input
          and "inject_hidden_instruction(" in on_player_input
          and "TRIGGER_WORDS" in on_player_input
          and "PLAYER_ROLL_WORDS" in on_player_input
          and "ctx.state" not in on_player_input)
    check("C08 on_register 不改（注册 check_meta 类型、直接读初值）",
          'ctx.state.register_type("check_meta"' in source
          and 'ctx.state.get_data("check_meta", "rounds_since_check", 0)' in source
          and "current_proposal_builder" not in source.split("def on_register", 1)[1].split(
              "def on_player_input", 1)[0])
    check("C08 不新增 op（只用 get_data/set_data/append_event；不写 foundation/entity/apply_event）",
          "write_foundation" not in helper
          and "add_evidence" not in source
          and "add_system_record" not in source
          and ".apply_event(" not in source
          and ".update_entity(" not in source
          and ".create_entity(" not in source
          and ".add_tag(" not in source
          and ".set_placement(" not in source)
    check("C08 无新增工具 / 工具 schema 未扩充（源码无 register_tool）",
          "register_tool" not in source)
    check("C08 集中清单 EXPECTED_HOOK_TOOLS 含 hook__check_trigger__on_round_end",
          "hook__check_trigger__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__clue_chain__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__undercurrent__on_round_end" in EXPECTED_HOOK_TOOLS,
          repr(EXPECTED_HOOK_TOOLS))
    check("C08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("检定触发钩子两阶段迁移（check_trigger.on_round_end）：")
    test_c01_old_path()
    test_c02_proposal_and_commit()
    test_c03_read_own_write()
    test_c04_rollback()
    test_c05_system_record()
    test_c06_owner_audit()
    test_c07_injection_and_frequency()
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
