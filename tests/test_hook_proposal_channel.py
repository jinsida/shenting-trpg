# -*- coding: utf-8 -*-
"""S4/S5 钩子提案通道最小验收
========================================================================


覆盖
----
H01 开关 0 / 开关 1 无作用域 / 直接调用无 builder：旧直接路径逐字兼容；
H02 开关 1：钩子提案进入同一作用域、提案期不落盘、提交落 pressure、
    system_record 证据、writer/actor/tool 正确、每次钩子调用唯一
    tool/intent/writer/call_seq；
H03 开关 1：与工具提案同作用域（读己写 + 提交顺序：工具 → 钩子）；
H04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘）；
H05 开关 1：随机风味 / 隐藏指令 / trace 保留；
H06 开关 1：owner 审计归 undercurrent；
H07 开关 1：其他钩子不破坏（直写钩子仍直写、无 ops 钩子不产提案、
    异常钩子降级不阻断）；
H08 静态断言：只覆盖 on_round_end，不改 pre_persist / on_player_input，
    默认开关仍 0。

运行：``python -X utf8 -B tests/test_hook_proposal_channel.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态/无作用域逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，不改叙事；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder /
  commit_round，不新增 op、不新增通用层；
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

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, BaseModule, ModuleContext  # noqa: E402
from coc.undercurrent import Undercurrent  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__reveal_undercurrent"
MODULE_NAME = "undercurrent"
HOOK_TOOL = "hook__undercurrent__on_round_end"
SID = "s-hook-channel"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 360) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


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


class DirectHookModule(BaseModule):
    """其他钩子（未迁移）：仍然直接写 StateStore，不碰 builder。"""

    name = "probe_direct"
    description = "其他钩子直写探针"
    reads: set = set()
    writes: set = {"probe_direct_type"}
    execution_order = 90
    default_enabled = True

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        ctx.state.set_data("probe_direct_type", "flag", True, source=self.name)


class NoOpHookModule(BaseModule):
    """其他钩子：不写任何状态（无 ops）。"""

    name = "probe_noop"
    description = "无 ops 钩子"
    reads: set = set()
    writes: set = set()
    execution_order = 91
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        self.calls += 1


class ErrorHookModule(BaseModule):
    """其他钩子：抛异常（应被总线降级，不阻断其余钩子）。"""

    name = "probe_error"
    description = "异常钩子"
    reads: set = set()
    writes: set = set()
    execution_order = 92
    default_enabled = True

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        raise RuntimeError("probe hook boom")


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
    store.register_type("clue", version=1, description="线索板（测试）")
    store.register_type("probe_direct_type", version=1, description="直写钩子探针")
    return store


def build(store: StateStore, extra_modules=()):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = Undercurrent()
    bus.register(module)
    for extra in extra_modules:
        bus.register(extra)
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
              text: str = "潮水在暗处涌动。", tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = 1) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


# ============================================================
# H01 开关 0 / 无作用域 / 无 builder：旧路径
# ============================================================
def test_h01_old_path() -> None:
    print("-- H01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_data("undercurrent", "pressure", 10.0, source="test")
        before_trace = len(bus.current_trace())
        gateway.begin_round(session_id=SID, round_no=1)
        with patch("coc.undercurrent.random.random", return_value=1.0):
            run_hooks(bus, gateway, store, "潮声。")
        check("H01 开关 0：旧路径直接写 pressure（10 → 12）、无作用域/无报告",
              store.get_data("undercurrent", "pressure") == 12.0
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"pressure": store.get_data("undercurrent", "pressure")}))
        check("H01 开关 0：未注入风味（random=1.0）、无 flaw trace",
              not any(t.get("event") == "flavor"
                      for t in bus.current_trace()[before_trace:]))
        check("H01 开关 0：工具写模式声明仍在（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_data("undercurrent", "pressure", 10.0, source="test")
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        gateway.begin_round(session_id=SID, round_no=1)
        with patch("coc.undercurrent.random.random", return_value=1.0):
            run_hooks(bus, gateway, store, "潮声。")
        check("H01 开关 1 无作用域：旧路径直接写 pressure（10 → 12）",
              store.get_data("undercurrent", "pressure") == 12.0
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"pressure": store.get_data("undercurrent", "pressure")}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        store2.set_data("undercurrent", "pressure", 10.0, source="test")
        gateway2.begin_round(session_id=SID, round_no=1)
        gateway2.begin_proposal_scope(session_id=SID, round_no=1, state=store2)
        scope2 = gateway2.current_proposal_scope()
        with patch("coc.undercurrent.random.random", return_value=1.0):
            module2.on_round_end(ctx2, "潮声。", [])
        check("H01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案",
              store2.get_data("undercurrent", "pressure") == 12.0
              and scope2 is not None and scope2.proposals == [])


# ============================================================
# H02 钩子提案进入同一作用域 / 提交 / 证据 / 唯一性
# ============================================================
def test_h02_proposal_and_commit() -> None:
    print("-- H02 开关 1：钩子提案同作用域 / 提交 / system_record --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_data("undercurrent", "pressure", 10.0, source="test")
        scope = open_scope(gateway, store)
        draft = "暗流在码头下翻涌，潮声压得很低。"
        with patch("coc.undercurrent.random.random", return_value=1.0):
            run_hooks(bus, gateway, store, draft)

        prop = scope.proposals[0] if scope.proposals else None
        check("H02 提案期不落盘（StateStore 快照不变，无 events）",
              store.get_data("undercurrent", "pressure") == 10.0
              and store.get_events() == []
              and len(scope.proposals) == 1,
              brief({"pressure": store.get_data("undercurrent", "pressure"),
                     "proposals": len(scope.proposals)}))
        check("H02 钩子提案字段唯一：tool/intent/writer/call_seq",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:undercurrent:on_round_end:r1:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and int(prop.intent_id.rsplit(":", 1)[-1]) >= 1
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key),
              brief(prop.public() if prop else None))
        check("H02 提案 ops 只含 pressure set_data（不再直接写 StateStore）",
              prop is not None
              and prop.ops == [{"op": "set_data", "type": "undercurrent",
                                "key": "pressure", "value": 12.0}]
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("H02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        check("H02 提交成功：pressure 落盘 10 → 12、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("undercurrent", "pressure") == 12.0
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief(rep.public() if rep else None))
        check("H02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and [w.get("op") for w in receipt.writes] == ["set_data"]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))

        # 同一作用域内两次钩子调用：intent_id / call_seq / 压力递进唯一
        store2 = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        store2.set_data("undercurrent", "pressure", 10.0, source="test")
        scope2 = open_scope(gateway2, store2)
        with patch("coc.undercurrent.random.random", return_value=1.0):
            run_hooks(bus2, gateway2, store2, draft)
            run_hooks(bus2, gateway2, store2, draft)
        props = scope2.proposals
        seqs = [int(p.intent_id.rsplit(":", 1)[-1]) for p in props
                if p.intent_id.rsplit(":", 1)[-1].isdigit()]
        check("H02 同作用域两次钩子：提案两条、intent/call_seq 唯一、读己写递进",
              len(props) == 2
              and len({p.intent_id for p in props}) == 2
              and len(seqs) == 2 and len(set(seqs)) == 2
              and [p.ops[0].get("value") for p in props] == [12.0, 14.0]
              and len({p.idempotency_key for p in props}) == 2,
              brief({"intents": [p.intent_id for p in props],
                     "values": [p.ops[0].get("value") for p in props]}))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft)
        check("H02 两次钩子提案同批提交（12 → 14）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 2
              and store2.get_data("undercurrent", "pressure") == 14.0,
              brief({"pressure": store2.get_data("undercurrent", "pressure"),
                     "report": rep2.public() if rep2 else None}))


# ============================================================
# H03 与工具提案同作用域（读己写 + 提交顺序）
# ============================================================
def test_h03_same_scope_with_tool() -> None:
    print("-- H03 开关 1：工具提案 → 钩子提案同作用域（读己写 + 同批提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_data("undercurrent", "pressure", 50.0, source="test")
        scope = open_scope(gateway, store)
        draft = "你听见暗处有人低声提起潮水。"

        async def _execute():
            with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
                return await gateway.execute(TOOL_NAME, {"query": "侧耳倾听"})

        round_scope.set_text(draft)
        try:
            res = asyncio.run(_execute())
        finally:
            round_scope.clear()
        check("H03 前置：工具提案 50 → 35 且尚未落盘",
              res.get("revealed") is True and res.get("pressure") == 35.0
              and len(scope.proposals) == 1
              and store.get_data("undercurrent", "pressure") == 50.0,
              brief({"res": res, "pressure": store.get_data("undercurrent", "pressure")}))

        with patch("coc.undercurrent.random.random", return_value=1.0):
            run_hooks(bus, gateway, store, draft)
        check("H03 钩子读到工具未提交提案（35 + 2 → 37），同作用域追加",
              len(scope.proposals) == 2
              and scope.proposals[0].tool == TOOL_NAME
              and scope.proposals[1].tool == HOOK_TOOL
              and scope.proposals[1].ops[0].get("value") == 37.0
              and store.get_data("undercurrent", "pressure") == 50.0,
              brief({"ops": [p.ops[0] for p in scope.proposals]}))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("H03 同批提交：工具 + 钩子按序落盘（pressure=37、event 保留）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and [r.tool for r in rep.committed] == [TOOL_NAME, HOOK_TOOL]
              and all(r.writer == MODULE_NAME for r in rep.committed)
              and store.get_data("undercurrent", "pressure") == 37.0
              and len(store.get_events()) == 1
              and store.get_events()[0].get("detail") == "侧耳倾听",
              brief({"pressure": store.get_data("undercurrent", "pressure"),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))


# ============================================================
# H04 回滚不落盘
# ============================================================
def test_h04_rollback() -> None:
    print("-- H04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        store.set_data("undercurrent", "pressure", 10.0, source="test")
        scope = open_scope(gateway, store)
        before = snap(store)
        with patch("coc.undercurrent.random.random", return_value=1.0):
            run_hooks(bus, gateway, store, "潮声。")
        rep = gateway.rollback_proposals(restore=True)
        check("H04 生成期回滚：提案 expired、已提交状态不变（pressure=10）",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("undercurrent", "pressure") == 10.0,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))

        store2 = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        store2.set_data("undercurrent", "pressure", 10.0, source="test")
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        with patch("coc.undercurrent.random.random", return_value=1.0):
            run_hooks(bus2, gateway2, store2, "潮声。")
        rep_commit = gateway2.commit_proposals(
            state=store2, final_text="潮声在石阶上散开。")
        check("H04 前置：提交后 pressure=12 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("undercurrent", "pressure") == 12.0,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("H04 提交后 restore 回滚：回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and snap(store2) == before2
              and store2.get_data("undercurrent", "pressure") == 10.0
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# H05 随机风味 / 隐藏指令 / trace 保留
# ============================================================
def test_h05_flavor_preserved() -> None:
    print("-- H05 开关 1：随机风味 / 隐藏指令 / trace 保留 --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        flavor = config.TUNABLE["undercurrent"]["flavor_pool"][0]
        bus.begin_round(SID)
        with patch("coc.undercurrent.random.random", return_value=0.0), \
                patch("coc.undercurrent.random.choice", return_value=flavor):
            run_hooks(bus, gateway, store, "潮声。")
        check("H05 风味命中：仍产压力提案（0 → 2），提交前不落盘",
              len(scope.proposals) == 1
              and scope.proposals[0].ops[0].get("value") == 2.0
              and store.get_data("undercurrent", "pressure") is None)
        traces = bus.current_trace()
        check("H05 trace 保留（module=undercurrent / event=flavor）",
              any(t.get("module") == MODULE_NAME and t.get("event") == "flavor"
                  and t.get("detail") == flavor for t in traces),
              brief(traces))
        cons = bus.arbitrate_constraints(SID)
        hidden = [c for c in cons if c.get("kind") == "hidden"
                  and "【暗流风味】" in str(c.get("content") or "")]
        check("H05 隐藏指令保留（priority=4 / 含风味文案）",
              len(hidden) == 1
              and hidden[0].get("priority") == 4
              and hidden[0].get("source") == MODULE_NAME
              and flavor in hidden[0].get("content", ""),
              brief(cons))


# ============================================================
# H06 owner 审计
# ============================================================
def test_h06_owner_audit() -> None:
    print("-- H06 开关 1：owner 审计记在 undercurrent 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            gateway, bus, _module, _ctx = build(store)
            store.set_data("undercurrent", "pressure", 10.0, source="test")
            scope = open_scope(gateway, store)
            with patch("coc.undercurrent.random.random", return_value=1.0):
                run_hooks(bus, gateway, store, "潮声。")
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(
                state=store, final_text="潮声在暗处回响。")
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs
                        if r.get("state_type") == "undercurrent"]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("H06 回执 writer/actor/tool 记在 undercurrent 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("H06 钩子提案 set_data 审计归 undercurrent（非 engine）",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("H06 提交后 pressure 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and store.get_data("undercurrent", "pressure") == 12.0,
                  brief(store.get_data("undercurrent", "pressure")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# H07 其他钩子不破坏 / 无 ops 不改
# ============================================================
def test_h07_other_hooks() -> None:
    print("-- H07 开关 1：其他钩子不破坏（直写/无 ops/异常）--")
    with env_switch("1"):
        store = make_store()
        direct = DirectHookModule()
        noop = NoOpHookModule()
        err = ErrorHookModule()
        gateway, bus, _module, _ctx = build(
            store, extra_modules=(direct, noop, err))
        store.set_data("undercurrent", "pressure", 10.0, source="test")
        scope = open_scope(gateway, store)
        with patch("coc.undercurrent.random.random", return_value=1.0):
            run_hooks(bus, gateway, store, "潮声。")
        check("H07 未迁移钩子仍直写（不经 builder，立即落盘）",
              store.get_data("probe_direct_type", "flag") is True,
              brief(store.get_data("probe_direct_type", "flag")))
        check("H07 无 ops 钩子仍执行且不产提案",
              noop.calls == 1
              and len(scope.proposals) == 1
              and scope.proposals[0].tool == HOOK_TOOL,
              brief({"calls": noop.calls,
                     "tools": [p.tool for p in scope.proposals]}))
        check("H07 异常钩子降级不阻断后续（undercurrent 提案照常生成）",
              any(t.get("event") == "fault"
                  and "probe_error" in str(t.get("detail") or "")
                  for t in bus.current_trace())
              and scope.proposals[0].tool == HOOK_TOOL
              and store.get_data("undercurrent", "pressure") == 10.0,
              brief(bus.current_trace()))


# ============================================================
# H08 静态断言
# ============================================================
def test_h08_static_assertions() -> None:
    print("-- H08 静态断言：只覆盖 on_round_end / 不改其他钩子 / 默认关 --")
    gw = (ROOT / "engine" / "tool_gateway.py").read_text(encoding="utf-8")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    uc = (ROOT / "coc" / "undercurrent.py").read_text(encoding="utf-8")
    helper = gl.split("def _run_round_end_hooks", 1)[1]
    on_round_end = uc.split("def on_round_end", 1)[1].split(
        "def _gather_material", 1)[0]

    check("H08 gateway 提供钩子 builder 创建/收口（唯一 tool/intent/writer/call_seq）",
          "def begin_hook_proposal(self, *, module: str, hook: str):" in gw
          and "def finish_hook_proposal(self, builder):" in gw
          and 'tool=f"hook__{mod}__{hook_name}"' in gw
          and 'intent_id=f"hook:{mod}:{hook_name}:r{int(scope.round_no)}:{seq}"' in gw
          and "writer=mod, call_seq=seq" in gw
          and 'scope is None or scope.status != "open"' in gw)
    check("H08 game_loop 只在 on_round_end 执行器绑定 builder / 有 ops 才加系统证据",
          "self.gateway.begin_hook_proposal(" in helper
          and "with tool_proposal.bind_builder(_hook_builder):" in helper
          and "if _hook_builder.ops:" in helper
          and "_hook_builder.add_system_record()" in helper
          and "self.gateway.finish_hook_proposal(_hook_builder)" in helper
          and gl.count("begin_hook_proposal(") == 1
          and gl.count("tool_proposal.bind_builder(") == 1
          and "self._run_round_end_hooks(session_id, round_no, round_text, tool_log)" in gl)
    check("H08 不改 pre_persist / on_player_input（钩子 builder 只在 on_round_end）",
          gl.count("begin_hook_proposal(") == 1
          and gl.count("tool_proposal.bind_builder(") == 1
          and 'async for _ev in self._run_stage_hooks("pre_persist", _ctx):' in gl
          and "await self.bus.run_hook_async(" in gl
          and "def _run_round_end_hooks" in gl)
    check("H08 undercurrent.on_round_end 有 builder 走 _pressure_via_builder、无 builder 旧路径",
          "self._hook_proposal(ctx)" in on_round_end
          and "self._pressure_via_builder(cfg, tool_calls, _hook)" in on_round_end
          and "def _hook_proposal(ctx: ModuleContext):" in uc
          and "return ctx.ai.current_proposal_builder()" in uc
          and 'builder.get_data("undercurrent", "pressure", 0)' in uc
          and 'builder.get_data("clue", "board", {})' in uc
          and 'builder.set_data("undercurrent", "pressure",' in uc
          and 'ctx.state.set_data("undercurrent", "pressure", round(pressure, 1), source=self.name)'
              in on_round_end)
    check("H08 随机风味 / 隐藏指令 / trace 保留",
          'random.random() < cfg["flavor_chance"]' in on_round_end
          and "ctx.ai.inject_hidden_instruction(" in on_round_end
          and 'ctx.bus.trace(self.name, "flavor", flavor)' in on_round_end)
    check("H08 不新增 op / 不改工具 schema / 无私有写口",
          "builder.create_entity" not in uc and "_typed_data" not in uc
          and "_events" not in uc
          and '"required": ["query"]' in uc
          and "system_record" not in uc.split('name="gen__reveal_undercurrent",', 1)[1]
          .split("handler=reveal,", 1)[0])
    check("H08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("S4/S5 钩子提案通道（undercurrent.on_round_end）：")
    test_h01_old_path()
    test_h02_proposal_and_commit()
    test_h03_same_scope_with_tool()
    test_h04_rollback()
    test_h05_flavor_preserved()
    test_h06_owner_audit()
    test_h07_other_hooks()
    test_h08_static_assertions()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
