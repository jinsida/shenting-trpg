# -*- coding: utf-8 -*-
"""线索钩子两阶段迁移：clue_chain.on_round_end 验收
=========================================================================


覆盖
----
K01 开关 0 / 开关 1 无作用域 / 直接调用无 builder：旧直接路径（直接读 clue
    board、直接写 clue_board foundation、trace 保留）；开关 1 有作用域但无
    builder 不产提案；
K02 开关 1：钩子提案进入同一作用域、提案期不落盘、提交落 clue_board
    foundation、回执 writer/actor/tool/writes/证据正确、layer 正确；
K03 开关 1：与 gen__register_clue 工具提案同作用域（钩子读己写看到工具未
    提交的 board；提交顺序工具 → 钩子；foundation 反映合并后线索板）；
K04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、layer 侧表恢复）；
K05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
K06 开关 1：owner 审计（提交写入记在 clue_chain 名下）；
K07 静态断言：on_round_end 有 builder 分支只经 builder 读写、无 builder 旧路径
    保留、on_player_input 不改、不新增 op、schema 不改、默认开关仍 0。

运行：``python -X utf8 -B tests/test_clue_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态/无 builder 逐字旧路径；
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
from coc.clue_chain import ClueChain  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__register_clue"
MODULE_NAME = "clue_chain"
HOOK_TOOL = "hook__clue_chain__on_round_end"
SID = "s-clue-hook"
BOARD_FOUNDATION = {"total": 2, "counters": 1, "round": 1}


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
    return store


def seed_board(store: StateStore) -> None:
    """已提交基线：一条普通线索 + 一条反线索（round=0，不计入本轮上限）。"""
    store.set_data("clue", "board", {
        "clue_1": {"id": "clue_1", "name": "旧血迹", "content": "门后干涸的血迹",
                   "prereqs": [], "is_counter": False, "counter_layer": "",
                   "linked_entity": "", "round": 0},
        "clue_2": {"id": "clue_2", "name": "假信", "content": "写着错误地名的信",
                   "prereqs": [], "is_counter": True, "counter_layer": "mislead",
                   "linked_entity": "", "round": 0},
    }, source="test")


def build(store: StateStore):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = ClueChain()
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
              text: str = "线索在旧宅里慢慢浮现。", tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = 1) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


def execute_tool(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
                return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


# ============================================================
# K01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_k01_old_path() -> None:
    print("-- K01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_board(store)
        before_trace = len(bus.current_trace())
        gateway.begin_round(session_id=SID, round_no=1)
        run_hooks(bus, gateway, store, "血在门后。",
                  [{"name": TOOL_NAME, "result": {"registered": True}}])
        check("K01 开关 0：旧路径直接写 clue_board foundation（2 条 / 1 反线索 / round 1）",
              store.get_data("world_foundation", "clue_board") == BOARD_FOUNDATION
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None
              and store.get_foundation_layer("clue_board") == "global",
              brief(store.get_data("world_foundation", "clue_board")))
        check("K01 开关 0：trace 保留（module=clue_chain / round_end / 明细）",
              any(t.get("module") == MODULE_NAME and t.get("event") == "round_end"
                  and t.get("detail") == "线索板共 2 条（反线索 1）"
                  for t in bus.current_trace()[before_trace:]),
              brief(bus.current_trace()[before_trace:]))
        # 无工具调用时旧路径照写 foundation，但不 trace
        store_n = make_store()
        gateway_n, bus_n, _m_n, _c_n = build(store_n)
        seed_board(store_n)
        gateway_n.begin_round(session_id=SID, round_no=1)
        trace_n = len(bus_n.current_trace())
        run_hooks(bus_n, gateway_n, store_n, "没有工具调用。", [])
        check("K01 开关 0：无工具调用仍写 foundation、不 trace",
              store_n.get_data("world_foundation", "clue_board") == BOARD_FOUNDATION
              and not any(t.get("module") == MODULE_NAME
                          and t.get("event") == "round_end"
                          for t in bus_n.current_trace()[trace_n:]),
              brief(bus_n.current_trace()[trace_n:]))

    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_board(store)
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        gateway.begin_round(session_id=SID, round_no=1)
        run_hooks(bus, gateway, store, "血在门后。",
                  [{"name": TOOL_NAME, "result": {"registered": True}}])
        check("K01 开关 1 无作用域：旧路径直接写 clue_board foundation",
              store.get_data("world_foundation", "clue_board") == BOARD_FOUNDATION
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief(store.get_data("world_foundation", "clue_board")))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        seed_board(store2)
        gateway2.begin_round(session_id=SID, round_no=1)
        gateway2.begin_proposal_scope(session_id=SID, round_no=1, state=store2)
        scope2 = gateway2.current_proposal_scope()
        before2 = len(bus2.current_trace())
        with state_access.writer_scope(MODULE_NAME):
            module2.on_round_end(ctx2, "血在门后。",
                                 [{"name": TOOL_NAME, "result": {"registered": True}}])
        check("K01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案、trace 保留",
              store2.get_data("world_foundation", "clue_board") == BOARD_FOUNDATION
              and scope2 is not None and scope2.proposals == []
              and any(t.get("module") == MODULE_NAME and t.get("event") == "round_end"
                      and t.get("detail") == "线索板共 2 条（反线索 1）"
                      for t in bus2.current_trace()[before2:]),
              brief({"foundation": store2.get_data("world_foundation", "clue_board"),
                     "proposals": len(scope2.proposals) if scope2 else None}))


# ============================================================
# K02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_k02_proposal_and_commit() -> None:
    print("-- K02 开关 1：钩子提案同作用域 / 提交 / clue_board foundation --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_board(store)
        scope = open_scope(gateway, store)
        draft = "门后的血已经发黑，旁边压着一封写错地名的信。"
        before = snap(store)
        run_hooks(bus, gateway, store, draft)

        prop = scope.proposals[0] if scope.proposals else None
        check("K02 提案期不落盘（foundation 未写、StateStore 快照不变）",
              store.get_data("world_foundation", "clue_board") is None
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"foundation": store.get_data("world_foundation", "clue_board"),
                     "proposals": len(scope.proposals)}))
        check("K02 钩子提案字段唯一：tool/intent/writer/call_seq/args",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(f"hook:{MODULE_NAME}:on_round_end:r1:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and int(prop.intent_id.rsplit(":", 1)[-1]) >= 1
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key),
              brief(prop.public() if prop else None))
        check("K02 提案 ops 只含 clue_board write_foundation（layer=global）",
              prop is not None
              and prop.ops == [{"op": "write_foundation", "key": "clue_board",
                                "value": BOARD_FOUNDATION, "layer": "global"}]
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("K02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        check("K02 提交成功：clue_board foundation 落盘、layer=global、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("world_foundation", "clue_board") == BOARD_FOUNDATION
              and store.get_foundation_layer("clue_board") == "global"
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"foundation": store.get_data("world_foundation", "clue_board"),
                     "report": rep.public() if rep else None}))
        check("K02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [{"op": "write_foundation",
                                      "type": "world_foundation",
                                      "key": "clue_board", "layer": "global"}]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("K02 钩子只写 foundation（未写 clue board / 无 event）",
              store.get_data("clue", "board") == {
                  "clue_1": {"id": "clue_1", "name": "旧血迹",
                             "content": "门后干涸的血迹", "prereqs": [],
                             "is_counter": False, "counter_layer": "",
                             "linked_entity": "", "round": 0},
                  "clue_2": {"id": "clue_2", "name": "假信",
                             "content": "写着错误地名的信", "prereqs": [],
                             "is_counter": True, "counter_layer": "mislead",
                             "linked_entity": "", "round": 0}}
              and store.get_events() == [],
              brief({"events": store.get_events()}))


# ============================================================
# K03 与工具提案同作用域（读己写 + 提交顺序）
# ============================================================
def test_k03_same_scope_read_own_write() -> None:
    print("-- K03 开关 1：工具提案 → 钩子提案同作用域（读己写 + 同批提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_board(store)
        scope = open_scope(gateway, store)
        draft = "新线索压在旧血迹旁边，那是一封反着写的信。"

        res = execute_tool(gateway, {"name": "反信", "is_counter": True,
                                     "counter_layer": "undercurrent"}, text=draft)
        check("K03 前置：工具提案新增 clue_3 且尚未落盘",
              res.get("registered") is True and res.get("clue_id") == "clue_3"
              and len(scope.proposals) == 1
              and len(store.get_data("clue", "board") or {}) == 2
              and store.get_data("world_foundation", "clue_board") is None,
              brief({"res": res, "proposals": len(scope.proposals)}))

        run_hooks(bus, gateway, store, draft)
        hook_prop = scope.proposals[1] if len(scope.proposals) > 1 else None
        check("K03 钩子读到工具未提交提案（board 3 条 / 2 反线索），同作用域追加",
              len(scope.proposals) == 2
              and scope.proposals[0].tool == TOOL_NAME
              and scope.proposals[1].tool == HOOK_TOOL
              and hook_prop is not None
              and hook_prop.ops == [{"op": "write_foundation", "key": "clue_board",
                                     "value": {"total": 3, "counters": 2, "round": 1},
                                     "layer": "global"}]
              and store.get_data("world_foundation", "clue_board") is None,
              brief({"ops": [p.ops for p in scope.proposals]}))
        check("K03 读己写：作用域读取 world_foundation 看到钩子待提交 foundation",
              scope.get_data("world_foundation", "clue_board")
              == {"total": 3, "counters": 2, "round": 1}
              and store.get_data("world_foundation", "clue_board") is None)

        rep = gateway.commit_proposals(state=store, final_text=draft)
        board = store.get_data("clue", "board") or {}
        check("K03 同批提交：工具 + 钩子按序落盘（board 3 条 + foundation 3/2）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and [r.tool for r in rep.committed] == [TOOL_NAME, HOOK_TOOL]
              and all(r.writer == MODULE_NAME for r in rep.committed)
              and len(board) == 3
              and board.get("clue_3", {}).get("name") == "反信"
              and store.get_data("world_foundation", "clue_board")
              == {"total": 3, "counters": 2, "round": 1}
              and len(store.get_events()) == 1,
              brief({"foundation": store.get_data("world_foundation", "clue_board"),
                     "board": board,
                     "report": rep.public() if rep else None}))


# ============================================================
# K04 回滚不落盘
# ============================================================
def test_k04_rollback() -> None:
    print("-- K04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_board(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "线索。")
        rep = gateway.rollback_proposals(restore=True)
        check("K04 生成期回滚：提案 expired、已提交状态不变、无 foundation",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("world_foundation", "clue_board") is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))

        store2 = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        seed_board(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2, "线索。")
        rep_commit = gateway2.commit_proposals(
            state=store2, final_text="线索在雨里散开。")
        check("K04 前置：提交后 clue_board foundation 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("world_foundation", "clue_board") == BOARD_FOUNDATION,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("K04 提交后 restore 回滚：foundation/layer 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("world_foundation", "clue_board") is None
              and store2.get_foundation_layer("clue_board", None) is None
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# K05 system_record 证据
# ============================================================
def test_k05_system_record() -> None:
    print("-- K05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_board(store)
        scope = open_scope(gateway, store)
        round_scope.clear()
        run_hooks(bus, gateway, store, "", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("K05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and prop.ops[0].get("op") == "write_foundation",
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store, final_text="终稿正文与引文无关。")
        check("K05 无叙事引文仍提交成功：foundation 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("world_foundation", "clue_board") == BOARD_FOUNDATION,
              brief(rep.public() if rep else None))


# ============================================================
# K06 owner 审计
# ============================================================
def test_k06_owner_audit() -> None:
    print("-- K06 开关 1：owner 审计记在 clue_chain 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            gateway, bus, _module, _ctx = build(store)
            seed_board(store)
            scope = open_scope(gateway, store)
            run_hooks(bus, gateway, store, "线索。")
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(
                state=store, final_text="线索在暗处响了一声。")
            recs = state_access.take_owner_audit()
            found_recs = [r for r in recs
                          if r.get("state_type") == "world_foundation"]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("K06 回执 writer/actor/tool 记在 clue_chain 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("K06 钩子提案 foundation 审计归 clue_chain（非 engine）",
                  len(found_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in found_recs),
                  brief(found_recs))
            check("K06 提交后 clue_board foundation 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and store.get_data("world_foundation", "clue_board")
                  == BOARD_FOUNDATION,
                  brief(store.get_data("world_foundation", "clue_board")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# K07 静态断言
# ============================================================
def test_k07_static_assertions() -> None:
    print("-- K07 静态断言：on_round_end 双路径 / 不改 on_player_input / 不新增 op --")
    source = (ROOT / "coc" / "clue_chain.py").read_text(encoding="utf-8")
    handler = source.split("def register_clue(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1]
    on_player_input = source.split("def on_player_input", 1)[1].split(
        "def on_round_end", 1)[0]
    schema_block = source.split('name="gen__register_clue",', 1)[1].split(
        "handler=register_clue,", 1)[0]

    check("K07 on_round_end 有 builder 分支（经 _hook_proposal / _foundation_via_builder）",
          "def _hook_proposal(ctx: ModuleContext):" in source
          and "return ctx.ai.current_proposal_builder()" in source
          and "def _foundation_via_builder(self, builder, round_no: int)" in source
          and 'board = builder.get_data("clue", "board", {}) or {}' in source
          and 'builder.write_foundation(\n            "clue_board",' in source
          and "self._hook_proposal(ctx)" in on_round_end
          and "self._foundation_via_builder(" in on_round_end)
    check("K07 on_round_end 无 builder 旧路径逐字保留",
          "if _hook is not None:" in on_round_end
          and 'ctx.state.get_data("clue", "board", {})' in on_round_end
          and 'ctx.state.write_foundation(\n            "clue_board",' in on_round_end
          and "source=self.name)" in on_round_end
          and 'ctx.bus.trace(self.name, "round_end", f"线索板共 {len(board)} 条（反线索 {len(counters)}）")'
              in on_round_end)
    check("K07 builder 分支 trace 保留（total/counters_n 明细）",
          'f"线索板共 {total} 条（反线索 {counters_n}）"' in on_round_end)
    check("K07 on_player_input 不改（无 builder / 仍直接读 clue board）",
          "current_proposal_builder" not in on_player_input
          and "builder" not in on_player_input
          and 'ctx.state.get_data("clue", "board", {})' in on_player_input)
    check("K07 工具 handler 未改（gen__register_clue 仍走 proposal + 旧路径）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and 'builder.set_data("clue", "board", board)' in handler
          and 'ctx.state.set_data("clue", "board", board, source=self.name)' in handler
          and 'write_mode="proposal"' in source)
    check("K07 不新增 op（钩子只用 write_foundation；handler op 面不变）",
          "builder.write_foundation(" in source
          and "_typed_data" not in source and "_events" not in source
          and ".update_entity(" not in source and ".add_tag(" not in source
          and ".set_placement(" not in source
          and ".apply_event(" not in source
          and ".create_entity(" not in source
          and 'builder.write_foundation(\n            "clue_board",' in source)
    check("K07 工具 schema 未扩充（无 evidence/system_record）",
          '"required": ["name"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("K07 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("线索钩子两阶段迁移（clue_chain.on_round_end）：")
    test_k01_old_path()
    test_k02_proposal_and_commit()
    test_k03_same_scope_read_own_write()
    test_k04_rollback()
    test_k05_system_record()
    test_k06_owner_audit()
    test_k07_static_assertions()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
