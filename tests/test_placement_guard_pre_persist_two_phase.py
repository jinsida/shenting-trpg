# -*- coding: utf-8 -*-
"""位移守卫 pre_persist 主判定两阶段迁移验收
=======================================================================


覆盖
----
P01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/
    钩子 ctx 无 gateway 访问口：旧直接路径（报告 rounds/last 直接落
    StateStore、修复开时直接 entity_model.restore_placement、trace 保留）；
    开关 1 无 builder 不产提案；
P02 开关 1：pre_persist 钩子提案进入同一作用域、提案期不落盘、提案字段与
    ops 正确（rounds/last 两次 set_data）、提交落盘、回执与 system_record
    证据正确；
P03 开关 1：读己写（同作用域连续两次钩子读到前序 rounds/last 提案并追加）；
P04 开关 1：修复开关开时 restore_placement 只经 builder、提案期不落盘、
    提交恢复坐标、report repaired/restored 与 finding/repair trace 保留；
P05 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、快照恢复）；
P06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
P07 开关 1：owner 审计（提交写入 placement_guard / entity 记在
    placement_guard 名下、无 violation）；
P08 开关 1：事件放行 / echo 不作凭据 / 已判段不双报 / 基线门 / 无变化 /
    judge_count 保留；
P09 静态断言：check_pre_persist 透传 builder、pre_persist 钩子按需创建
    builder 并绑定/收口、有 ops 才加 system_record、report/repair 只经
    builder、无 builder 旧路径保留、未新增 op / 工具 / schema、文档记录、
    默认开关仍 0。

运行：``python -X utf8 -B tests/test_placement_guard_pre_persist_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：守卫只判客观坐标是否变化 / 有无事件，钩子只产
  提案，程序统一提交，不预判剧情；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder / commit_round /
  既有钩子 builder 协议，只把 pre_persist 主判接进同一作用域，不新增通用层；
· 盲 AI：不改工具 schema / 提示词 / 返回值 / trace 语义。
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
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import state_access  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import movement  # noqa: E402
from coc import placement_guard as pg  # noqa: E402
from coc.placement_guard import PlacementGuard  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "placement_guard"
HOOK_TOOL = "hook__placement_guard__pre_persist"
SID = "s-placement-guard-pre-persist"
ROUND = 3

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None
_MISSING = object()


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


@contextmanager
def guard_switches(guard: bool = True, repair: bool = False):
    """位移守卫自身开关（PLACEMENT_GUARD_ENABLED / PLACEMENT_REPAIR_ENABLED）。"""
    old_guard = getattr(config, "PLACEMENT_GUARD_ENABLED", False)
    old_repair = getattr(config, "PLACEMENT_REPAIR_ENABLED", False)
    config.PLACEMENT_GUARD_ENABLED = bool(guard)
    config.PLACEMENT_REPAIR_ENABLED = bool(repair)
    try:
        yield
    finally:
        config.PLACEMENT_GUARD_ENABLED = old_guard
        config.PLACEMENT_REPAIR_ENABLED = old_repair


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


class HookCtx:
    """pre_persist 阶段钩子上下文的最小假体（无 ai 字段，只读 state/bus/gateway）。"""

    def __init__(self, state, bus, round_no=ROUND, gateway=_MISSING):
        self.state = state
        self.bus = bus
        self.round_no = round_no
        if gateway is not _MISSING:
            self.gateway = gateway


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(round_no: int = ROUND):
    """建两处 place + 一个 PC（初始在大厅）；预注册报告类型（schema 幂等）。"""
    store = StateStore()
    store.register_type(pg.STATE_TYPE, version=1,
                        description="未解释位移 finding 报告测试")
    store.set_round(round_no)
    place_a = store.create_entity("place", {"core": {"name": "大厅"}},
                                  source="test")
    place_b = store.create_entity("place", {"core": {"name": "地窖"}},
                                  source="test")
    pc_id = store.create_entity("pc", {"core": {"name": "林远"}}, source="test")
    entity_model.set_placement(store, pc_id, scene_id=place_a,
                               importance="major")
    return store, pc_id, place_a, place_b


def build(store: StateStore, round_no: int = ROUND):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = PlacementGuard()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(
        store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
        bus, SID, round_no)
    module._last_ctx = ctx
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def set_baseline(module: PlacementGuard, ctx: ModuleContext) -> dict:
    module.on_player_input(ctx, "我环顾四周。")
    return dict(module._baseline or {})


def move_pc(store: StateStore, pc_id: str, place_id: str) -> dict:
    with state_access.writer_scope(MODULE_NAME):
        return entity_model.set_placement(store, pc_id, scene_id=place_id)


def run_pre_persist(bus: ModuleBus, store: StateStore,
                    gateway=_MISSING, round_no: int = ROUND) -> None:
    """直接执行 pre_persist 钩子（async 钩子用 asyncio.run 驱动）。"""
    ctx = HookCtx(store, bus, round_no=round_no, gateway=gateway)
    asyncio.run(pg.placement_guard_hook(ctx))


def has_trace_event(bus: ModuleBus, event: str, start: int = 0) -> bool:
    return any(t.get("module") == MODULE_NAME and t.get("event") == event
               for t in bus.current_trace()[start:])


def has_trace(bus: ModuleBus, event: str, detail: str,
              start: int = 0) -> bool:
    return any(t.get("module") == MODULE_NAME and t.get("event") == event
               and t.get("detail") == detail
               for t in bus.current_trace()[start:])


# ============================================================
# P01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_p01_old_path() -> None:
    print("-- P01 开关 0 / 开关 1 无作用域 / 无 builder / 无 gateway：旧直接路径 --")
    with guard_switches(True, False), env_switch("0"):
        store, pc, _pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        baseline = set_baseline(module, ctx)
        move_pc(store, pc, pb)
        after_place = pg.placement_snapshot(store, pc)
        before_state = snap(store)
        trace_before = len(bus.current_trace())
        run_pre_persist(bus, store, gateway=gateway)
        rep = store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
        rounds = store.get_data(pg.STATE_TYPE, pg.REPORT_ROUNDS_KEY)
        finding = (rep or {}).get("findings", [""])[0]
        check("P01 开关 0：旧路径直接写报告 rounds/last（同段 finding）",
              isinstance(rep, dict) and rep.get("round") == ROUND
              and rep.get("entity_id") == pc and rep.get("name") == "林远"
              and rep.get("before") == baseline["placement"]
              and rep.get("after") == after_place
              and rep.get("move") == {}
              and rounds == [rep]
              and rep.get("findings")
              == [pg.describe_finding(store, entity_id=pc, name="林远",
                                      round_no=ROUND,
                                      before=baseline["placement"],
                                      after=after_place)],
              brief({"last": rep}))
        check("P01 开关 0：直写 StateStore、无提案作用域/提交报告，trace 保留",
              snap(store) != before_state
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None
              and module.judge_count == 1
              and has_trace(bus, pg.FINDING_KIND,
                            finding[:pg.MAX_TRACE_CHARS], trace_before),
              brief(bus.current_trace()[trace_before:]))

    # 开关 0 + 修复开：旧路径直接 restore_placement
    with guard_switches(True, True), env_switch("0"):
        store, pc, _pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        baseline = set_baseline(module, ctx)
        move_pc(store, pc, pb)
        trace_before = len(bus.current_trace())
        run_pre_persist(bus, store, gateway=gateway)
        rep = store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
        check("P01 开关 0 + 修复开：旧路径直接恢复坐标、report repaired/restored",
              pg.placement_snapshot(store, pc) == baseline["placement"]
              and isinstance(rep, dict) and rep.get("repaired") is True
              and rep.get("restored", {}).get("scene_id")
              == baseline["placement"]["scene_id"]
              and rep.get("restored", {}).get("parent_id")
              == baseline["placement"]["parent_id"]
              and rep.get("restored", {}).get("coord")
              == baseline["placement"]["coord"]
              and len(rep.get("findings") or []) == 1
              and has_trace_event(bus, "unexplained_move_repair",
                                  trace_before),
              brief({"restored": pg.placement_snapshot(store, pc),
                     "report": rep}))

    with guard_switches(True, False), env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store, pc, _pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        baseline = set_baseline(module, ctx)
        move_pc(store, pc, pb)
        run_pre_persist(bus, store, gateway=gateway)
        rep = store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
        check("P01 开关 1 无作用域：旧路径直写报告、不产提案/不提交",
              isinstance(rep, dict)
              and rep.get("before") == baseline["placement"]
              and len(store.get_data(pg.STATE_TYPE,
                                     pg.REPORT_ROUNDS_KEY) or []) == 1
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"last": rep}))

        # 开关 1 有作用域但直接调用 check_pre_persist（无 builder）→ 旧路径
        store2, pc2, _pa2, pb2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        baseline2 = set_baseline(module2, ctx2)
        move_pc(store2, pc2, pb2)
        before2 = snap(store2)
        with state_access.writer_scope(MODULE_NAME):
            called = module2.check_pre_persist(ctx2)
        rep2 = store2.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
        check("P01 开关 1 有作用域但直接调用（无 builder）：旧路径直写、不产提案",
              called is True and isinstance(rep2, dict)
              and rep2.get("before") == baseline2["placement"]
              and snap(store2) != before2
              and scope2 is not None and scope2.proposals == [],
              brief({"proposals": len(scope2.proposals) if scope2 else None,
                     "last": rep2}))

        # 开关 1 有作用域、钩子 ctx 无 gateway 访问口 → 按需取 builder 得 None
        store3, pc3, _pa3, pb3 = make_store()
        gateway3, bus3, module3, ctx3 = build(store3)
        scope3 = open_scope(gateway3, store3)
        baseline3 = set_baseline(module3, ctx3)
        move_pc(store3, pc3, pb3)
        run_pre_persist(bus3, store3)          # 不传 gateway 字段
        rep3 = store3.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
        check("P01 开关 1 有作用域但无 gateway 访问口：旧路径直写、不产提案",
              isinstance(rep3, dict)
              and rep3.get("before") == baseline3["placement"]
              and len(store3.get_data(pg.STATE_TYPE,
                                      pg.REPORT_ROUNDS_KEY) or []) == 1
              and scope3 is not None and scope3.proposals == [],
              brief({"proposals": len(scope3.proposals) if scope3 else None,
                     "last": rep3}))


# ============================================================
# P02 钩子提案 report rounds/last / 提交 / 字段 / 证据 / trace
# ============================================================
def test_p02_hook_proposal_report() -> None:
    print("-- P02 开关 1：pre_persist 钩子提案 report rounds/last / 提交 / 字段 --")
    with guard_switches(True, False), env_switch("1"):
        store, pc, _pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        baseline = set_baseline(module, ctx)
        before_place = dict(baseline["placement"])
        move_pc(store, pc, pb)
        after_place = pg.placement_snapshot(store, pc)
        scope = open_scope(gateway, store)
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_pre_persist(bus, store, gateway=gateway)

        prop = scope.proposals[0] if scope.proposals else None
        finding = pg.describe_finding(store, entity_id=pc, name="林远",
                                      round_no=ROUND, before=before_place,
                                      after=after_place)
        expected_report = {
            "round": ROUND, "entity_id": pc, "name": "林远",
            "before": before_place, "after": after_place,
            "move": {}, "findings": [finding],
        }
        expected_ops = [
            {"op": "set_data", "type": pg.STATE_TYPE, "key": "rounds",
             "value": [expected_report]},
            {"op": "set_data", "type": pg.STATE_TYPE, "key": "last",
             "value": expected_report},
        ]
        check("P02 提案期不落盘（快照不变、rounds/last 未写、1 个提案）",
              snap(store) == before
              and store.get_data(pg.STATE_TYPE, pg.REPORT_ROUNDS_KEY) is None
              and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY) is None
              and len(scope.proposals) == 1
              and pg.placement_snapshot(store, pc) == after_place,
              brief({"proposals": len(scope.proposals),
                     "last": store.get_data(pg.STATE_TYPE,
                                            pg.REPORT_LAST_KEY)}))
        check("P02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:pre_persist:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and prop.args == {"module": MODULE_NAME, "hook": "pre_persist"}
              and bool(prop.idempotency_key)
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        check("P02 提案 ops：rounds 追加 + last 覆盖（各一次 set_data）",
              prop is not None and prop.ops == expected_ops,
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
        check("P02 提案期 trace finding 保留（finding 文本同口径）",
              has_trace(bus, pg.FINDING_KIND,
                        finding[:pg.MAX_TRACE_CHARS], trace_before)
              and not has_trace_event(bus, "unexplained_move_repair",
                                      trace_before),
              brief(bus.current_trace()[trace_before:]))

        draft = "你已经在潮湿的地窖里。"
        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        landed = store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
        check("P02 提交成功：report rounds/last 落盘（finding 照落）、坐标不改",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and landed == expected_report
              and store.get_data(pg.STATE_TYPE, pg.REPORT_ROUNDS_KEY)
              == [expected_report]
              and pg.placement_snapshot(store, pc) == after_place
              and prop is not None and prop.status == "committed"
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep.rejected),
              brief({"last": landed,
                     "report": rep.public() if rep else None}))
        check("P02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "set_data"]
              and receipt.writes[0].get("type") == pg.STATE_TYPE
              and receipt.writes[0].get("key") == "rounds"
              and receipt.writes[1].get("key") == "last"
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# P03 读己写（同作用域第二次钩子读到前序 rounds）
# ============================================================
def test_p03_read_own_write() -> None:
    print("-- P03 开关 1：读己写（pre_persist 钩子 rounds 追加）--")
    with guard_switches(True, False), env_switch("1"):
        store, pc, pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        set_baseline(module, ctx)
        move_pc(store, pc, pb)
        scope = open_scope(gateway, store)
        before1 = snap(store)
        run_pre_persist(bus, store, gateway=gateway)
        hook1_unchanged = snap(store) == before1
        r1 = scope.proposals[0].ops[1]["value"] if scope.proposals else None
        # 同轮玩家又被无事件搬回大厅 → 第二次钩子应经 builder 读到前序提案
        move_pc(store, pc, pa)
        before2 = snap(store)
        run_pre_persist(bus, store, gateway=gateway)
        hook2_unchanged = snap(store) == before2
        r2 = scope.proposals[1].ops[1]["value"] if len(scope.proposals) > 1 \
            else None
        rounds_scope = scope.get_data(pg.STATE_TYPE, pg.REPORT_ROUNDS_KEY, [])
        check("P03 读己写：第二次钩子读到前序 rounds 提案并追加（rounds 2 条）",
              len(scope.proposals) == 2
              and all(p.tool == HOOK_TOOL for p in scope.proposals)
              and isinstance(r1, dict) and isinstance(r2, dict)
              and r2.get("before") == r1.get("after")
              and r2.get("round") == ROUND
              and scope.proposals[1].ops == [
                  {"op": "set_data", "type": pg.STATE_TYPE, "key": "rounds",
                   "value": [r1, r2]},
                  {"op": "set_data", "type": pg.STATE_TYPE, "key": "last",
                   "value": r2},
              ]
              and rounds_scope == [r1, r2]
              and scope.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY) == r2
              and store.get_data(pg.STATE_TYPE, pg.REPORT_ROUNDS_KEY) is None
              and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY) is None
              and hook1_unchanged and hook2_unchanged,
              brief({"rounds": rounds_scope,
                     "proposals": [p.public() for p in scope.proposals]}))
        rep = gateway.commit_proposals(state=store, final_text="终稿。")
        check("P03 同批提交：两条报告按序落盘（rounds 2 条、last 第二条）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and store.get_data(pg.STATE_TYPE, pg.REPORT_ROUNDS_KEY)
              == [r1, r2]
              and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY) == r2,
              brief({"last": store.get_data(pg.STATE_TYPE,
                                            pg.REPORT_LAST_KEY),
                     "report": rep.public() if rep else None}))


# ============================================================
# P04 repair 开启时 restore_placement 只经 builder
# ============================================================
def test_p04_repair_via_builder() -> None:
    print("-- P04 开关 1：修复开 restore_placement 只经 builder / trace 保留 --")
    with guard_switches(True, True), env_switch("1"):
        store, pc, _pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        baseline = set_baseline(module, ctx)
        before_place = dict(baseline["placement"])
        move_pc(store, pc, pb)
        after_place = pg.placement_snapshot(store, pc)
        scope = open_scope(gateway, store)
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_pre_persist(bus, store, gateway=gateway)

        prop = scope.proposals[0] if scope.proposals else None
        finding = pg.describe_finding(store, entity_id=pc, name="林远",
                                      round_no=ROUND, before=before_place,
                                      after=after_place)
        expected_report = {
            "round": ROUND, "entity_id": pc, "name": "林远",
            "before": before_place, "after": after_place,
            "move": {}, "findings": [finding],
            "repaired": True, "restored": before_place,
        }
        expected_ops = [
            {"op": "restore_placement", "target": pc,
             "placement": before_place},
            {"op": "set_data", "type": pg.STATE_TYPE, "key": "rounds",
             "value": [expected_report]},
            {"op": "set_data", "type": pg.STATE_TYPE, "key": "last",
             "value": expected_report},
        ]
        check("P04 修复开提案：restore_placement + rounds/last 只经 builder、提案期不落盘",
              prop is not None and prop.ops == expected_ops
              and snap(store) == before
              and pg.placement_snapshot(store, pc) == after_place
              and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY) is None,
              brief(prop.public() if prop else None))
        check("P04 finding + repair trace 保留、report repaired/restored",
              prop is not None
              and prop.ops[1]["value"][0].get("repaired") is True
              and prop.ops[1]["value"][0].get("restored") == before_place
              and len(prop.ops[1]["value"][0].get("findings") or []) == 1
              and has_trace(bus, pg.FINDING_KIND,
                            finding[:pg.MAX_TRACE_CHARS], trace_before)
              and has_trace_event(bus, "unexplained_move_repair",
                                  trace_before),
              brief(bus.current_trace()[trace_before:]))

        rep = gateway.commit_proposals(state=store, final_text="地窖正文。")
        receipt = rep.committed[0] if rep and rep.committed else None
        check("P04 修复提交：坐标恢复到判定点、report 落盘、回执含 restore_placement",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and pg.placement_snapshot(store, pc) == before_place
              and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
              == expected_report
              and receipt is not None
              and [w.get("op") for w in receipt.writes]
              == ["restore_placement", "set_data", "set_data"]
              and receipt.writes[0].get("target") == pc
              and receipt.writes[0].get("placement", {}).get("scene_id")
              == before_place["scene_id"]
              and receipt.writes[0].get("placement", {}).get("coord")
              == before_place["coord"]
              and receipt.writer == MODULE_NAME
              and receipt.tool == HOOK_TOOL,
              brief({"restored": pg.placement_snapshot(store, pc),
                     "receipt": receipt.public() if receipt else None,
                     "report": rep.public() if rep else None}))


# ============================================================
# P05 回滚
# ============================================================
def test_p05_rollback() -> None:
    print("-- P05 开关 1：回滚（生成期 / 提交后 restore，含 restore_placement）--")
    with guard_switches(True, True), env_switch("1"):
        store, pc, _pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        set_baseline(module, ctx)
        move_pc(store, pc, pb)
        after_place = pg.placement_snapshot(store, pc)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_pre_persist(bus, store, gateway=gateway)
        rep = gateway.rollback_proposals(restore=True)
        check("P05 生成期回滚：提案 expired、坐标/报告不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and pg.placement_snapshot(store, pc) == after_place
              and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY) is None
              and store.get_data(pg.STATE_TYPE, pg.REPORT_ROUNDS_KEY) is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("P05 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：坐标与报告回到提交前
        store2, pc2, _pa2, pb2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        set_baseline(module2, ctx2)
        move_pc(store2, pc2, pb2)
        after2 = pg.placement_snapshot(store2, pc2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_pre_persist(bus2, store2, gateway=gateway2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="地窖。")
        check("P05 前置：提交后坐标已恢复、report 已落盘",
              rep_commit is not None and rep_commit.rolled_back is False
              and pg.placement_snapshot(store2, pc2) != after2
              and store2.get_data(pg.STATE_TYPE,
                                  pg.REPORT_LAST_KEY) is not None,
              brief({"report": rep_commit.public() if rep_commit else None}))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("P05 提交后 restore 回滚：坐标/报告回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and pg.placement_snapshot(store2, pc2) == after2
              and store2.get_data(pg.STATE_TYPE,
                                  pg.REPORT_LAST_KEY) is None
              and store2.get_data(pg.STATE_TYPE,
                                  pg.REPORT_ROUNDS_KEY) is None
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# P06 system_record 证据
# ============================================================
def test_p06_system_record() -> None:
    print("-- P06 开关 1：system_record 证据（草稿为空仍可提交）--")
    with guard_switches(True, False), env_switch("1"):
        store, pc, _pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        baseline = set_baseline(module, ctx)
        before_place = dict(baseline["placement"])
        move_pc(store, pc, pb)
        scope = open_scope(gateway, store)
        run_pre_persist(bus, store, gateway=gateway)
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        check("P06 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == ""
              and prop.ops[1].get("op") == "set_data"
              and prop.ops[1].get("key") == "last"
              and prop.ops[1].get("value", {}).get("before") == before_place,
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store,
                                       final_text="终稿正文与引文无关。")
        check("P06 无叙事引文仍提交成功：rounds/last 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep.rejected)
              and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
              is not None
              and len(store.get_data(pg.STATE_TYPE,
                                     pg.REPORT_ROUNDS_KEY) or []) == 1,
              brief({"report": rep.public() if rep else None,
                     "last": store.get_data(pg.STATE_TYPE,
                                            pg.REPORT_LAST_KEY)}))


# ============================================================
# P07 owner 审计
# ============================================================
def test_p07_owner_audit() -> None:
    print("-- P07 开关 1：owner 审计记在 placement_guard 名下 --")
    old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
    old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
    old_guard = getattr(config, "PLACEMENT_GUARD_ENABLED", False)
    old_repair = getattr(config, "PLACEMENT_REPAIR_ENABLED", False)
    state_access.reset_owner_registry()
    try:
        config.STATE_OWNER_AUDIT = True
        config.STATE_OWNER_ENFORCE = True
        config.PLACEMENT_GUARD_ENABLED = True
        config.PLACEMENT_REPAIR_ENABLED = True
        with env_switch("1"):
            store, pc, _pa, pb = make_store()
            gateway, bus, module, ctx = build(store)
            baseline = set_baseline(module, ctx)
            before_place = dict(baseline["placement"])
            move_pc(store, pc, pb)
            scope = open_scope(gateway, store)
            state_access.take_owner_audit()    # 丢弃准备期旧审计
            run_pre_persist(bus, store, gateway=gateway)
            rep = gateway.commit_proposals(state=store, final_text="火光。")
            recs = state_access.take_owner_audit()
            report_recs = [r for r in recs
                           if r.get("state_type") == pg.STATE_TYPE]
            entity_recs = [r for r in recs if r.get("state_type") == "entity"]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("P07 回执 writer/actor/tool 记在 placement_guard 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("P07 placement_guard set_data 审计归 placement_guard（无 violation）",
                  len(report_recs) >= 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in report_recs),
                  brief(report_recs))
            check("P07 restore_placement 的 entity 写入审计归 placement_guard（无 violation）",
                  len(entity_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in entity_recs),
                  brief(entity_recs))
            check("P07 提交后坐标恢复 + report 落盘（owner 硬校验未拦）",
                  scope.status == "committed"
                  and pg.placement_snapshot(store, pc) == before_place
                  and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY)
                  is not None
                  and store.get_data(pg.STATE_TYPE,
                                     pg.REPORT_LAST_KEY).get("repaired")
                  is True,
                  brief({"placement": pg.placement_snapshot(store, pc),
                         "last": store.get_data(pg.STATE_TYPE,
                                                pg.REPORT_LAST_KEY)}))
    finally:
        config.STATE_OWNER_AUDIT = old_audit
        config.STATE_OWNER_ENFORCE = old_enforce
        config.PLACEMENT_GUARD_ENABLED = old_guard
        config.PLACEMENT_REPAIR_ENABLED = old_repair
        state_access.reset_owner_registry()


# ============================================================
# P08 事件放行 / echo / 已判段 / 基线门 / 无变化
# ============================================================
def test_p08_guard_semantics() -> None:
    print("-- P08 开关 1：事件放行 / echo 不作凭据 / 已判段 / 基线门 / 无变化 --")
    with guard_switches(True, False), env_switch("1"):
        # 真 move_event → 放行：零提案、零报告、零 finding trace
        store, pc, _pa, pb = make_store()
        gateway, bus, module, ctx = build(store)
        baseline = set_baseline(module, ctx)
        before_place = dict(baseline["placement"])
        move_pc(store, pc, pb)
        after_place = pg.placement_snapshot(store, pc)
        movement.record_move(store, who=pc, round_no=ROUND,
                             from_place=before_place, to_place=after_place,
                             cause="active", means="walk")
        scope = open_scope(gateway, store)
        before = snap(store)
        trace_before = len(bus.current_trace())
        judge_before = module.judge_count
        run_pre_persist(bus, store, gateway=gateway)
        check("P08 事件放行：有真 move_event → 零提案/零报告/零 finding trace",
              scope.proposals == []
              and snap(store) == before
              and store.get_data(pg.STATE_TYPE, pg.REPORT_LAST_KEY) is None
              and module.judge_count == judge_before + 1
              and not has_trace_event(bus, pg.FINDING_KIND, trace_before)
              and module._judged == {"round": ROUND, "after": after_place},
              brief({"proposals": len(scope.proposals),
                     "judged": module._judged,
                     "trace": bus.current_trace()[trace_before:]}))
        # 同段已判再跑：跳过，不加 judge_count、不产提案
        run_pre_persist(bus, store, gateway=gateway)
        check("P08 已判段：同轮同坐标再次 pre_persist 钩子跳过（不双报/不加计数）",
              scope.proposals == []
              and module.judge_count == judge_before + 1,
              brief({"proposals": len(scope.proposals),
                     "judge_count": module.judge_count}))

        # 只有 echo 事件：不算凭据 → 照报 finding
        store2, pc2, _pa2, pb2 = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        baseline2 = set_baseline(module2, ctx2)
        move_pc(store2, pc2, pb2)
        after2 = pg.placement_snapshot(store2, pc2)
        movement.record_move(store2, who=pc2, round_no=ROUND,
                             from_place=baseline2["placement"],
                             to_place=after2, echo=True)
        scope2 = open_scope(gateway2, store2)
        run_pre_persist(bus2, store2, gateway=gateway2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        check("P08 echo 事件不算凭据：照报 finding（钩子提案 rounds/last）",
              prop2 is not None and prop2.tool == HOOK_TOOL
              and [op.get("key") for op in prop2.ops] == ["rounds", "last"]
              and len(prop2.ops[1]["value"].get("findings") or []) == 1,
              brief(prop2.public() if prop2 else None))

        # 已判段（钩子提案已判）→ 同轮再跑不双报、不新增提案
        store3, pc3, _pa3, pb3 = make_store()
        gateway3, bus3, module3, ctx3 = build(store3)
        set_baseline(module3, ctx3)
        move_pc(store3, pc3, pb3)
        scope3 = open_scope(gateway3, store3)
        run_pre_persist(bus3, store3, gateway=gateway3)
        first_rounds = (
            scope3.proposals[0].ops[0]["value"]
            if scope3.proposals else None)
        run_pre_persist(bus3, store3, gateway=gateway3)
        check("P08 已判段：pre_persist 钩子提案后同轮再判跳过、不产第二条提案",
              len(scope3.proposals) == 1
              and scope3.proposals[0].ops[0]["value"] == first_rounds
              and module3.judge_count == 1,
              brief({"proposals": len(scope3.proposals),
                     "judge_count": module3.judge_count}))

        # 基线门：无基线 / 上一轮基线 都不判（不产提案/不写报告）
        store4, pc4, _pa4, pb4 = make_store()
        gateway4, bus4, module4, ctx4 = build(store4)
        scope4 = open_scope(gateway4, store4)
        before4 = snap(store4)
        run_pre_persist(bus4, store4, gateway=gateway4)
        check("P08 基线门：无基线（OOC）→ 不判、不产提案、零写入",
              scope4.proposals == []
              and snap(store4) == before4
              and module4._baseline is None
              and module4.judge_count == 0,
              brief({"proposals": len(scope4.proposals)}))
        store5, pc5, _pa5, pb5 = make_store()
        gateway5, bus5, module5, ctx5 = build(store5)
        module5._baseline = {"round": ROUND - 1, "entity_id": pc5,
                             "name": "林远",
                             "placement": pg.placement_snapshot(store5, pc5)}
        move_pc(store5, pc5, pb5)
        scope5 = open_scope(gateway5, store5)
        before5 = snap(store5)
        run_pre_persist(bus5, store5, gateway=gateway5)
        check("P08 基线门：上一轮基线 → 不判、不产提案、零写入",
              scope5.proposals == [] and snap(store5) == before5
              and module5.judge_count == 0,
              brief({"proposals": len(scope5.proposals)}))

        # 坐标没变 → 不判（无报告/无提案）
        store6, pc6, _pa6, _pb6 = make_store()
        gateway6, bus6, module6, ctx6 = build(store6)
        set_baseline(module6, ctx6)
        scope6 = open_scope(gateway6, store6)
        before6 = snap(store6)
        run_pre_persist(bus6, store6, gateway=gateway6)
        check("P08 无变化：坐标同值 → 不产提案/不写报告（judge_count 不变）",
              scope6.proposals == [] and snap(store6) == before6
              and module6.judge_count == 0
              and module6._judged is not None
              and module6._judged.get("round") == ROUND,
              brief({"proposals": len(scope6.proposals),
                     "judged": module6._judged}))


# ============================================================
# P09 静态断言
# ============================================================
def test_p09_static_assertions() -> None:
    print("-- P09 静态断言：pre_persist 透传 builder / 钩子收口 / 双路径 / 文档 / 默认开关 --")
    source = (ROOT / "coc" / "placement_guard.py").read_text(encoding="utf-8")
    tp = (ROOT / "engine" / "tool_proposal.py").read_text(encoding="utf-8")
    docs = (ROOT / "docs" / "TOOL-TWO-PHASE.md").read_text(encoding="utf-8")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")

    check_pre = source.split("def check_pre_persist", 1)[1].split(
        "def _judge", 1)[0]
    judge = source.split("def _judge", 1)[1].split("def _mark", 1)[0]
    hook_fn = source.split("async def placement_guard_hook", 1)[1]
    begin_fn = source.split("def _begin_pre_persist_builder", 1)[1].split(
        "async def placement_guard_hook", 1)[0]
    save = source.split("def _save_report", 1)[1].split("def last_report", 1)[0]

    check("P09 check_pre_persist(ctx, builder=None) 透传 _judge",
          "(self, ctx" in check_pre
          and "builder=None" in check_pre
          and "return self._judge(ctx, builder)" in check_pre,
          check_pre)
    check("P09 pre_persist 钩子按需取 hook builder（hook='pre_persist'）",
          "def _begin_pre_persist_builder(ctx)" in source
          and "begin_hook_proposal" in begin_fn
          and 'hook="pre_persist"' in begin_fn
          and "module=MODULE_NAME" in begin_fn,
          begin_fn)
    check("P09 钩子绑定/透传/有 ops 才 system_record + 收口",
          "with tool_proposal.bind_builder(builder):" in hook_fn
          and "mod.check_pre_persist(ctx, builder=builder)" in hook_fn
          and "mod.check_pre_persist(ctx)" in hook_fn
          and "if builder.ops:" in hook_fn
          and "builder.add_system_record()" in hook_fn
          and "ctx.gateway.finish_hook_proposal(builder)" in hook_fn,
          hook_fn[:1800])
    check("P09 _judge：report 经 builder；repair 经 builder.restore_placement",
          "_save_report(ctx.state, report, builder=builder)" in judge
          and "restored = builder.restore_placement(eid, before)" in judge
          and "entity_model.restore_placement(" in judge
          and "source=self.name" in judge
          and "if repair_enabled():" in judge
          and "if builder is not None:" in judge,
          judge[:1400])
    check("P09 _save_report：builder 分支 rounds/last 只经 builder，无 builder 旧路径保留",
          'builder.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, [])' in save
          and 'builder.set_data(STATE_TYPE, REPORT_LAST_KEY, report)' in save
          and 'state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, [])' in save
          and 'state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, '
              'source=MODULE_NAME)' in save,
          save[:1600])
    check("P09 未新增 op / 工具 / schema（无 register_tool / append_event，on_round_end 仍 1 个）",
          "register_tool(" not in source
          and "append_event" not in source
          and source.count("def on_round_end") == 1
          and "def _hook_proposal" in source
          and "def placement_guard_hook" in source.replace("async ", ""),
          "")
    check("P09 不改其他 pre_persist / game_loop 绑定（仍只 on_round_end）",
          "begin_hook_proposal" in gl
          and 'hook="pre_persist"' not in gl
          and "def placement_guard_hook" in source.replace("async ", ""),
          "")
    check("P09 文档记录 placement_guard pre_persist 主判迁移",
          "placement_guard.pre_persist" in docs
          and "pre_persist 主判定" in docs
          and HOOK_TOOL in docs,
          "")
    check("P09 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False
          and bool(getattr(config, "PLACEMENT_GUARD_ENABLED", False)) is False
          and bool(getattr(config, "PLACEMENT_REPAIR_ENABLED", False)) is False,
          brief({"tp": os.environ.get("TOOL_TWO_PHASE_ENABLED"),
                 "guard": getattr(config, "PLACEMENT_GUARD_ENABLED", None),
                 "repair": getattr(config, "PLACEMENT_REPAIR_ENABLED", None)}))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("位移守卫 pre_persist 主判定两阶段迁移（placement_guard.pre_persist）：")
    test_p01_old_path()
    test_p02_hook_proposal_report()
    test_p03_read_own_write()
    test_p04_repair_via_builder()
    test_p05_rollback()
    test_p06_system_record()
    test_p07_owner_audit()
    test_p08_guard_semantics()
    test_p09_static_assertions()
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
