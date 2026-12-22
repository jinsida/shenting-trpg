# -*- coding: utf-8 -*-
"""野性反转钩子两阶段迁移：wild_reversal.on_round_end 验收
================================================================================


覆盖
----
C01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）：
    旧直接路径（wildcard.current 直写、停滞计数规则保留、开关 1 无 builder
    不产提案）；
C02 开关 1：钩子提案进入同一作用域、提案期不落盘、提交落 wildcard.current、
    hook 提案字段与 ops 正确、进度工具重置 / 非进度工具递增 / 其余字段保留；
C03 开关 1：读己写（同作用域连续两次钩子：基线 5 → 提案 6 → 提案 7，
    已提交仍为 5；同批提交后为 7；进度工具读到前序提案并归零）；
C04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘）；
C05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
C06 开关 1：owner 审计（提交写入记在 wild_reversal 名下、无 violation）；
C07 停滞规则 / 进度工具判定：六个进度工具均归零、非进度工具递增，
    开关 0 与开关 1 结果一致；on_player_input 不改（无 builder、直接写入）；
C08 静态断言：on_round_end 有 builder 分支只经 builder 读写 wildcard.current、
    无 builder 旧路径保留、on_player_input / on_register 不改、不新增 op、
    无工具 schema 改动、集中清单 EXPECTED_HOOK_TOOLS 含 wild_reversal、
    默认开关仍 0、目标树卫生。

运行：``python -X utf8 -B tests/test_wild_reversal_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态/无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，不改叙事、不预判剧情；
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
from coc.wild_reversal import WildReversal  # noqa: E402
from coc import wild_reversal  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "wild_reversal"
HOOK_TOOL = "hook__wild_reversal__on_round_end"
SID = "s-wild-reversal-hook"
PROGRESS_TOOLS = ("coc__check", "coc__san_check", "gen__register_entity",
                  "gen__register_clue", "gen__reveal_undercurrent", "gen__acquire_item")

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
    module = WildReversal()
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


# ============================================================
# C01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_c01_old_path() -> None:
    print("-- C01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=1)
        run_hooks(bus, gateway, store, "门后有东西。", [])
        check("C01 开关 0：旧路径直接写 wildcard.current（stall_rounds = 1）",
              store.get_data("wildcard", "current") == {"stall_rounds": 1}
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": store.get_data("wildcard", "current")}))

        store_p = make_store()
        gateway_p, bus_p, module_p, ctx_p = build(store_p)
        store_p.set_data("wildcard", "current", {"stall_rounds": 3}, source="test")
        gateway_p.begin_round(session_id=SID, round_no=1)
        run_hooks(bus_p, gateway_p, store_p, "码字。", [{"name": "coc__check"}])
        check("C01 开关 0：进度工具判定保留（stall_rounds 3 → 0）",
              store_p.get_data("wildcard", "current") == {"stall_rounds": 0},
              brief(store_p.get_data("wildcard", "current")))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        gateway, bus, module, ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=1)
        run_hooks(bus, gateway, store, "码字。", [])
        check("C01 开关 1 无作用域：旧路径直接写 wildcard.current、无提案",
              store.get_data("wildcard", "current") == {"stall_rounds": 1}
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"current": store.get_data("wildcard", "current")}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        with state_access.writer_scope(MODULE_NAME):
            module2.on_round_end(ctx2, "码字。", [])
        check("C01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案",
              store2.get_data("wildcard", "current") == {"stall_rounds": 1}
              and scope2 is not None and scope2.proposals == []
              and snap(store2) != before2,
              brief({"current": store2.get_data("wildcard", "current"),
                     "proposals": len(scope2.proposals) if scope2 else None}))


# ============================================================
# C02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_c02_proposal_and_commit() -> None:
    print("-- C02 开关 1：钩子提案同作用域 / 提交 / wildcard.current --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        scope = open_scope(gateway, store)
        draft = "草稿里写了观察。"
        before = snap(store)
        run_hooks(bus, gateway, store, draft, [])
        drain(bus)

        prop = scope.proposals[0] if scope.proposals else None
        check("C02 提案期不落盘（wildcard.current 未写、StateStore 快照不变、1 个提案）",
              store.get_data("wildcard", "current", None) is None
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"current": store.get_data("wildcard", "current", None),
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
            {"op": "set_data", "type": "wildcard", "key": "current",
             "value": {"stall_rounds": 1}},
        ]
        check("C02 提案 ops：只写 wildcard.current（stall_rounds = 1）",
              prop is not None and prop.ops == expected_ops
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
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
        check("C02 提交成功：wildcard.current 落盘、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("wildcard", "current") == {"stall_rounds": 1}
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"current": store.get_data("wildcard", "current"),
                     "report": rep.public() if rep else None}))
        check("C02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [
                  {"op": "set_data", "type": "wildcard", "key": "current"},
              ]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))

        # ---- 进度工具重置 + 其余字段保留（提案态） ----
        store_p = make_store()
        gateway_p, bus_p, module_p, ctx_p = build(store_p)
        store_p.set_data("wildcard", "current",
                         {"stall_rounds": 2, "last_reversal_round": 7,
                          "triggered": False}, source="test")
        scope_p = open_scope(gateway_p, store_p)
        run_hooks(bus_p, gateway_p, store_p, "草稿。", [{"name": "gen__register_entity"}])
        prop_p = scope_p.proposals[0] if scope_p.proposals else None
        check("C02 进度工具提案：stall_rounds 归零、last_reversal_round/triggered 保留",
              prop_p is not None
              and prop_p.ops == [{"op": "set_data", "type": "wildcard",
                                  "key": "current",
                                  "value": {"stall_rounds": 0,
                                            "last_reversal_round": 7,
                                            "triggered": False}}]
              and store_p.get_data("wildcard", "current") == {
                  "stall_rounds": 2, "last_reversal_round": 7, "triggered": False},
              brief(prop_p.public() if prop_p else None))
        rep_p = gateway_p.commit_proposals(state=store_p, final_text="草稿。")
        check("C02 进度工具提交：wildcard.current 归零并保留其余字段",
              rep_p is not None and rep_p.rolled_back is False
              and len(rep_p.committed) == 1
              and store_p.get_data("wildcard", "current") == {
                  "stall_rounds": 0, "last_reversal_round": 7, "triggered": False},
              brief({"current": store_p.get_data("wildcard", "current"),
                     "report": rep_p.public() if rep_p else None}))


# ============================================================
# C03 读己写：同作用域连续钩子
# ============================================================
def test_c03_read_own_write() -> None:
    print("-- C03 开关 1：读己写（基线与同作用域前序提案）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        store.set_data("wildcard", "current", {"stall_rounds": 5}, source="test")
        scope = open_scope(gateway, store)
        drain(bus)
        run_hooks(bus, gateway, store, "第一轮。", [])
        run_hooks(bus, gateway, store, "第一轮。", [])
        props = list(scope.proposals)
        check("C03 读己写：第二次钩子读到同作用域前序提案（5→6→7），已提交仍为 5",
              len(props) == 2
              and props[0].ops[0] == {"op": "set_data", "type": "wildcard",
                                      "key": "current", "value": {"stall_rounds": 6}}
              and props[1].ops[0] == {"op": "set_data", "type": "wildcard",
                                      "key": "current", "value": {"stall_rounds": 7}}
              and store.get_data("wildcard", "current") == {"stall_rounds": 5},
              brief({"ops": [p.ops for p in props],
                     "committed": store.get_data("wildcard", "current")}))
        rep = gateway.commit_proposals(state=store, final_text="第一轮。")
        check("C03 同批提交：最终 wildcard.current.stall_rounds=7、两条回执均为钩子",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and [r.tool for r in rep.committed] == [HOOK_TOOL, HOOK_TOOL]
              and all(r.writer == MODULE_NAME for r in rep.committed)
              and store.get_data("wildcard", "current") == {"stall_rounds": 7},
              brief({"current": store.get_data("wildcard", "current"),
                     "report": rep.public() if rep else None}))

        # 读己写 + 进度工具：第二次钩子读到前序提案并归零
        store_r = make_store()
        gateway_r, bus_r, module_r, ctx_r = build(store_r)
        store_r.set_data("wildcard", "current", {"stall_rounds": 5}, source="test")
        scope_r = open_scope(gateway_r, store_r)
        run_hooks(bus_r, gateway_r, store_r, "第一轮。", [])
        run_hooks(bus_r, gateway_r, store_r, "第一轮。", [{"name": "coc__check"}])
        props_r = list(scope_r.proposals)
        check("C03 读己写（进度工具）：前序提案 6 被读到后归零",
              len(props_r) == 2
              and props_r[0].ops[0]["value"] == {"stall_rounds": 6}
              and props_r[1].ops[0]["value"] == {"stall_rounds": 0}
              and store_r.get_data("wildcard", "current") == {"stall_rounds": 5},
              brief({"ops": [p.ops for p in props_r],
                     "committed": store_r.get_data("wildcard", "current")}))


# ============================================================
# C04 回滚不落盘
# ============================================================
def test_c04_rollback() -> None:
    print("-- C04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "门后。", [])
        rep = gateway.rollback_proposals(restore=True)
        check("C04 生成期回滚：提案 expired、wildcard.current 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("wildcard", "current", None) is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status,
                     "current": store.get_data("wildcard", "current", None)}))

        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2, "门后。", [])
        rep_commit = gateway2.commit_proposals(state=store2, final_text="门后。")
        check("C04 前置：提交后 wildcard.current 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("wildcard", "current") == {"stall_rounds": 1},
              brief(store2.get_data("wildcard", "current")))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("C04 提交后 restore 回滚：wildcard.current 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("wildcard", "current", None) is None
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief({"report": rep_rb.public() if rep_rb else None,
                     "current": store2.get_data("wildcard", "current", None)}))


# ============================================================
# C05 system_record 证据
# ============================================================
def test_c05_system_record() -> None:
    print("-- C05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, module, ctx = build(store)
        scope = open_scope(gateway, store)
        round_scope.clear()
        run_hooks(bus, gateway, store, "", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("C05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and [op.get("op") for op in prop.ops] == ["set_data"],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store, final_text="终稿正文与引文无关。")
        check("C05 无叙事引文仍提交成功：wildcard.current 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("wildcard", "current") == {"stall_rounds": 1},
              brief({"report": rep.public() if rep else None,
                     "current": store.get_data("wildcard", "current")}))


# ============================================================
# C06 owner 审计
# ============================================================
def test_c06_owner_audit() -> None:
    print("-- C06 开关 1：owner 审计记在 wild_reversal 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            gateway, bus, module, ctx = build(store)
            scope = open_scope(gateway, store)
            drain(bus)
            run_hooks(bus, gateway, store, "门后。", [])
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text="门后。")
            recs = state_access.take_owner_audit()
            receipt = rep.committed[0] if rep and rep.committed else None
            check("C06 回执 writer/actor/tool 记在 wild_reversal 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            wc_recs = [r for r in recs if r.get("state_type") == "wildcard"]
            check("C06 wildcard 写入审计归 wild_reversal（非 engine、无 violation）",
                  len(wc_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in wc_recs),
                  brief(wc_recs))
            check("C06 提交后 wildcard.current 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and store.get_data("wildcard", "current") == {"stall_rounds": 1},
                  brief(store.get_data("wildcard", "current")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# C07 停滞规则 / 进度工具判定 / on_player_input 不改
# ============================================================
def test_c07_stall_rules() -> None:
    print("-- C07 停滞规则 / 进度工具判定（两路一致）/ on_player_input 不改 --")
    # 六个进度工具：开关 1 提案路径均归零
    for tool_name in PROGRESS_TOOLS:
        with env_switch("1"):
            store = make_store()
            gateway, bus, module, ctx = build(store)
            store.set_data("wildcard", "current", {"stall_rounds": 4}, source="test")
            scope = open_scope(gateway, store)
            run_hooks(bus, gateway, store, "草稿。", [{"name": tool_name}])
            prop = scope.proposals[0] if scope.proposals else None
            check(f"C07 进度工具 {tool_name}：提案 stall_rounds 4 → 0",
                  prop is not None
                  and prop.ops[0] == {"op": "set_data", "type": "wildcard",
                                      "key": "current", "value": {"stall_rounds": 0}}
                  and store.get_data("wildcard", "current") == {"stall_rounds": 4},
                  brief(prop.public() if prop else None))

    with env_switch("1"):
        # 非进度工具：递增
        store = make_store()
        gateway, bus, module, ctx = build(store)
        store.set_data("wildcard", "current", {"stall_rounds": 4}, source="test")
        scope = open_scope(gateway, store)
        run_hooks(bus, gateway, store, "草稿。", [{"name": "gen__log_imprint"}])
        prop = scope.proposals[0] if scope.proposals else None
        check("C07 非进度工具：提案 stall_rounds 4 → 5",
              prop is not None
              and prop.ops[0]["value"] == {"stall_rounds": 5},
              brief(prop.public() if prop else None))

        # 旧路径与提案路径一致（开关 0 非进度递增）
        store_o = make_store()
        gateway_o, bus_o, module_o, ctx_o = build(store_o)
        store_o.set_data("wildcard", "current", {"stall_rounds": 4}, source="test")
        gateway_o.begin_round(session_id=SID, round_no=1)
        run_hooks(bus_o, gateway_o, store_o, "草稿。", [{"name": "gen__log_imprint"}])
        check("C07 旧路径：非进度工具 stall_rounds 4 → 5（两路一致）",
              store_o.get_data("wildcard", "current") == {"stall_rounds": 5},
              brief(store_o.get_data("wildcard", "current")))

        # on_player_input 不改：即使作用域 open 且 env=1，仍直接读/写 state、不产提案
        store_i = make_store()
        gateway_i, bus_i, module_i, ctx_i = build(store_i)
        scope_i = open_scope(gateway_i, store_i)
        drain(bus_i)
        cfg = wild_reversal.TUNABLE["wild_reversal"]
        store_i.set_data("wildcard", "current",
                         {"stall_rounds": cfg["stall_rounds"],
                          "last_reversal_round": -99}, source="test")
        orig_random = wild_reversal.random.random
        wild_reversal.random.random = lambda: 0.0
        try:
            with state_access.writer_scope(MODULE_NAME):
                module_i.on_player_input(ctx_i, "继续")
        finally:
            wild_reversal.random.random = orig_random
        cur_i = store_i.get_data("wildcard", "current")
        check("C07 on_player_input 不改：作用域 open 时仍直接写 wildcard / 发事件 / 不产提案",
              scope_i is not None and scope_i.proposals == []
              and cur_i.get("last_reversal_round") == ctx_i.round_no
              and cur_i.get("stall_rounds") == 0
              and any(e.get("actor") == "野性反转" and e.get("action") == "触发反转"
                      for e in store_i.get_events()),
              brief({"current": cur_i, "events": store_i.get_events(),
                     "proposals": len(scope_i.proposals) if scope_i else None}))
        module_i.on_register(ctx_i)  # 幂等重注册不产生写入 / 不改数据
        check("C07 on_register 幂等重注册：wildcard.current 不变、无提案",
              store_i.get_data("wildcard", "current") == cur_i
              and scope_i.proposals == [],
              brief({"current": store_i.get_data("wildcard", "current"),
                     "proposals": len(scope_i.proposals)}))


# ============================================================
# C08 静态断言
# ============================================================
def test_c08_static_assertions() -> None:
    print("-- C08 静态断言：双路径 / 不改 on_player_input / 不新增 op / 集中清单 --")
    source = (ROOT / "coc" / "wild_reversal.py").read_text(encoding="utf-8")
    on_player_input = source.split("def on_player_input", 1)[1].split(
        "def _hook_proposal", 1)[0]
    helper = source.split("def _round_end_via_builder", 1)[1].split(
        "def on_round_end", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1]
    on_register = source.split("def on_register", 1)[1].split(
        "def on_player_input", 1)[0]

    check("C08 on_round_end 有 builder 分支（经 _hook_proposal / _round_end_via_builder）",
          "def _hook_proposal(ctx: ModuleContext):" in source
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in source
          and "return accessor()" in source
          and "def _round_end_via_builder(self, builder, ctx: ModuleContext," in source
          and "self._hook_proposal(ctx)" in on_round_end
          and "if _hook is not None:" in on_round_end
          and "self._round_end_via_builder(_hook, ctx, tool_calls)" in on_round_end
          and "return" in on_round_end.split("if _hook is not None:", 1)[1].split(
              "progress_tools", 1)[0])
    check("C08 builder 分支：wildcard.current 读取 / 写入只经 builder",
          'builder.get_data("wildcard", "current", {})' in helper
          and 'builder.set_data("wildcard", "current", cur)' in helper
          and "ctx.state.set_data" not in helper
          and "ctx.state.get_data" not in helper
          and "ctx.state.append_event" not in helper)
    check("C08 builder 分支保留停滞规则 / 进度工具判定",
          'progress_tools = {"coc__check", "coc__san_check", "gen__register_entity",' in helper
          and '"gen__register_clue", "gen__reveal_undercurrent", "gen__acquire_item"}' in helper
          and "any(tc.get(\"name\") in progress_tools for tc in tool_calls)" in helper
          and 'cur["stall_rounds"] = 0' in helper
          and 'cur["stall_rounds"] = int(cur.get("stall_rounds", 0) or 0) + 1' in helper)
    check("C08 on_round_end 无 builder 旧路径逐字保留",
          'progress_tools = {"coc__check", "coc__san_check", "gen__register_entity",' in on_round_end
          and '"gen__register_clue", "gen__reveal_undercurrent", "gen__acquire_item"}' in on_round_end
          and 'cur = ctx.state.get_data("wildcard", "current", {}) or {}' in on_round_end
          and "any(tc.get(\"name\") in progress_tools for tc in tool_calls)" in on_round_end
          and 'cur["stall_rounds"] = 0' in on_round_end
          and 'cur["stall_rounds"] = int(cur.get("stall_rounds", 0) or 0) + 1' in on_round_end
          and 'ctx.state.set_data("wildcard", "current", cur, source=self.name)' in on_round_end)
    check("C08 on_player_input 不改（无 builder / 仍直接读写与注入）",
          "current_proposal_builder" not in on_player_input
          and "_hook_proposal" not in on_player_input
          and "builder" not in on_player_input
          and 'ctx.state.get_data("wildcard", "current", {})' in on_player_input
          and 'ctx.state.set_data("wildcard", "current", cur, source=self.name)' in on_player_input
          and "inject_hidden_instruction(" in on_player_input
          and 'ctx.state.append_event("野性反转", "KP", "触发反转"' in on_player_input
          and 'ctx.bus.trace(self.name, "reversal"' in on_player_input)
    check("C08 on_register 不改（注册 wildcard 类型、无 builder 访问）",
          'ctx.state.register_type(' in on_register
          and '"wildcard", version=1,' in on_register
          and "current_proposal_builder" not in on_register
          and "builder" not in on_register)
    check("C08 不新增 op（只用 get_data/set_data；不写 foundation/entity/apply_event）",
          "write_foundation" not in source
          and "add_evidence" not in source
          and "add_system_record" not in source
          and ".apply_event(" not in source
          and ".update_entity(" not in source
          and ".create_entity(" not in source
          and ".add_tag(" not in source
          and ".set_placement(" not in source
          and ".append_event(" not in helper)
    check("C08 无新增工具 / 工具 schema 未扩充（源码无 register_tool）",
          "register_tool" not in source)
    check("C08 集中清单 EXPECTED_HOOK_TOOLS 含 hook__wild_reversal__on_round_end",
          "hook__wild_reversal__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__clue_chain__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__undercurrent__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__check_trigger__on_round_end" in EXPECTED_HOOK_TOOLS,
          repr(EXPECTED_HOOK_TOOLS))
    check("C08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("野性反转钩子两阶段迁移（wild_reversal.on_round_end）：")
    test_c01_old_path()
    test_c02_proposal_and_commit()
    test_c03_read_own_write()
    test_c04_rollback()
    test_c05_system_record()
    test_c06_owner_audit()
    test_c07_stall_rules()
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
