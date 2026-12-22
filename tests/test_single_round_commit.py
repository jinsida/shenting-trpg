# -*- coding: utf-8 -*-
"""Phase5b 验收：每轮唯一 ProposalScope + 一次 commit。

  1. 每轮只建一个 ProposalScope（entity/location/time 共用）；
  2. 抽取/路由前移到提交点前，在 pre_persist 2.0 后 / 2.1 前一次性 commit；
  3. 2.1+ 钩子读到已提交 state（顺序语义保持）；
  4. 2.16/2.17 location 提取钩子前移后不在原位置重复执行（只跑一次）；
  5. entity/location/time 三事件同 scope；三个 writer 各只调一次；
  6. 提交前业务状态零写（元数据/观测报告除外）；失败整批回滚；重复提交幂等；
  7. 全量 208+ 不退化；不改 menu/static/flag；不打包。

运行：``python -X utf8 -B tests/test_single_round_commit.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
os.environ["ENGINE_MOCK"] = "1"
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine import tool_proposal as tp            # noqa: E402
from engine.game_loop import Engine, HookContext  # noqa: E402
from engine.round_stage import StageRegistry      # noqa: E402
from engine.state_store import StateStore         # noqa: E402
from engine.tool_gateway import ToolGateway       # noqa: E402
from coc import entity_scan                       # noqa: E402
from coc import location_verifier as lv           # noqa: E402
from coc import time_flow as tf                   # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

SID = "s-single-round-commit"
ROUND = 1
PLAYER_INPUT = "我走向灯塔。"
QUOTE = "你沿着街巷快步走向灯塔"
NARRATIVE = (
    "你沿着街巷快步走向灯塔，海风迎面吹来。你把铜哨攥在手心，天色渐渐亮了起来。"
)
ENTITY_PAYLOAD = {
    "mentions": [{"text": "铜哨", "kind": "item", "importance": "minor"}],
    "status_changes": [],
}
TRAJ = {"from": "码头", "to": "灯塔", "arrived": True,
        "container": None, "quote": QUOTE}
TRAJ_JSON = json.dumps({"trajectory": TRAJ}, ensure_ascii=False)
TIME_JSON = json.dumps(
    {"action_type": "substantial", "reason": "走向灯塔", "quote": QUOTE},
    ensure_ascii=False)
ENTITY_JSON = json.dumps(ENTITY_PAYLOAD, ensure_ascii=False)
MOVE_JSON = json.dumps({
    "type": "pc.interaction",
    "payload": {"actor": "pc", "target": "灯塔", "operation": "move",
                "instrument": "", "destination": "灯塔",
                "completion": "attempted", "modality": "asserted"},
    "quote": PLAYER_INPUT, "confidence": 0.9,
}, ensure_ascii=False)


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 460) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def snap(state: StateStore) -> str:
    """业务状态快照：排除进程级 schema（types）与写审计（audit）。"""
    data = state.snapshot()
    data.pop("types", None)
    data.pop("audit", None)
    typed = data.get("typed_data")
    if isinstance(typed, dict):
        data["typed_data"] = {
            k: v for k, v in typed.items()
            if v not in ({}, [], "", None)
        }
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)


class FakeBus:
    def __init__(self) -> None:
        self.traces: list[tuple] = []
        self.round_no = ROUND
        self.current_module = None

    def trace(self, module, event, detail="") -> None:
        self.traces.append((module, event, detail))

    def is_enabled(self, _name: str) -> bool:
        return True

    def get_module(self, _name: str):
        return None


# ============================================================
# 直接层：单 scope / 单提交边界 / 前移钩子只跑一次 / 2.1+ 已提交
# ============================================================
def make_direct_state() -> tuple[StateStore, str, str]:
    state = StateStore()
    state.register_type("clock")
    state.set_round(ROUND)
    state.set_data("clock", "now",
                   {"day": 1, "slot": "清晨", "place": "码头"},
                   source="test")
    state.set_data("clock", "brief_streak", 0, source="test")
    dock_id = state.create_entity("place", {"core": {"name": "码头"}},
                                  source="test")
    state.create_entity("place", {"core": {"name": "灯塔"}},
                        source="test")
    state.create_entity("pc", {"core": {
        "name": "林远", "hp": 10, "hp_max": 12, "possessions": []}},
        source="test")
    state.register_type("scene_graph")
    state.set_data("scene_graph", "graph", {"placement": dock_id},
                   source="test")
    state.set_data("scene_graph", "transfers", [], source="test")
    return state, dock_id, "灯塔"


def add_entity_proposal(scope, *, round_no: int = ROUND) -> None:
    if str(getattr(scope, "status", "")) != "open":
        return
    b = tp.ProposalBuilder(
        scope, tool="world.entity", intent_id=f"entity_scan:{round_no}",
        args={"round": round_no, "mentions": [{"text": "铜哨"}],
              "status_changes": []},
        writer="engine", call_seq=0, draft_text=NARRATIVE,
        source_kind=tp.SOURCE_KP_OUTPUT,
        authority=tp.AUTHORITY_FACT_PROPOSAL,
        merge_key=(round_no, "entity", "scan"),
        event_type="world.entity")
    b.add_evidence(NARRATIVE)
    b.apply_entity_scan({
        "round": round_no, "narrative_text": NARRATIVE,
        "player_input": "", "report": ENTITY_PAYLOAD,
        "known": [], "candidates": {}})
    scope.add_proposal(b.build())


def add_location_proposal(scope, *, round_no: int = ROUND) -> None:
    if str(getattr(scope, "status", "")) != "open":
        return
    report = {
        "round": round_no, "current_place": "码头",
        "gate": {"would_write": True, "destination": "灯塔",
                 "from_scene": "码头", "to_scene": "灯塔",
                 "crossed_scene_boundary": True,
                 "passage": {"type": "none", "owner_scene": None},
                 "movement_type": "enter"},
        "pred": {"evidence": QUOTE, "movement_type": "enter"},
        "rule": {},
    }
    b = tp.ProposalBuilder(
        scope, tool="location.trajectory", intent_id=f"location:{round_no}",
        args={"trajectory": dict(TRAJ), "quote": QUOTE},
        writer="engine", call_seq=0, draft_text=NARRATIVE,
        source_kind=tp.SOURCE_KP_OUTPUT,
        authority=tp.AUTHORITY_FACT_PROPOSAL,
        merge_key=(round_no, "location", "pc"),
        event_type="location.trajectory")
    b.add_evidence(QUOTE)
    b.apply_location_trajectory(report, rule={}, player_input=PLAYER_INPUT,
                                kp_text=NARRATIVE)
    scope.add_proposal(b.build())


def add_time_proposal(scope, *, round_no: int = ROUND) -> None:
    b = tp.ProposalBuilder(
        scope, tool="world.time", intent_id=f"time:{round_no}",
        args={"action_type": "substantial", "reason": "走向灯塔",
              "quote": QUOTE},
        writer="time_flow", call_seq=0, draft_text=NARRATIVE,
        source_kind=tp.SOURCE_KP_OUTPUT,
        authority=tp.AUTHORITY_FACT_PROPOSAL,
        merge_key=(round_no, "time", "world"),
        event_type="world.time")
    b.add_evidence(QUOTE)
    b.apply_time_action({"action_type": "substantial", "reason": "走向灯塔",
                         "quote": QUOTE, "round": round_no})
    scope.add_proposal(b.build())


def _direct_engine(state: StateStore, scope) -> Engine:
    eng = object.__new__(Engine)
    eng.state = state
    eng.rules = None
    eng.gateway = ToolGateway()
    eng.llm = None
    eng.bus = FakeBus()
    eng._stage_hooks = {"pre_persist": []}
    eng._stage_registry = StageRegistry()
    eng._round_scope = scope
    eng._last_round_commit_report = None
    eng._last_entity_scan_report = None
    eng._last_time_schema_report = None
    eng._last_time_commit_report = None
    eng._entity_scan_commit_attempted = False
    return eng


def _direct_ctx(state: StateStore, eng: Engine,
                scope) -> HookContext:
    return HookContext(
        state=state, rules=None, gateway=eng.gateway, llm=None,
        bus=eng.bus, services={}, fact_sheet_builder=None,
        session_id=SID, saves_dir="", player_input=PLAYER_INPUT,
        round_no=ROUND, is_ooc=False, is_start=False,
        round_text=NARRATIVE, messages=[], llm_calls=0,
        proposal_scope=scope, entity_scan_scope=None,
        entity_scan_report=None)


def test_direct_single_scope_one_commit_and_order() -> None:
    print("-- 直接层：单 scope 一次 commit；三事件同 scope；2.1+ 读已提交 --")
    state, _dock, _dest = make_direct_state()
    scope = tp.ProposalScope(session_id=SID, round_no=ROUND,
                             state=state, rules=None)
    eng = _direct_engine(state, scope)
    add_time_proposal(scope)
    calls = {"entity": 0, "location": 0, "scene": 0, "probe": 0,
             "commit": 0, "pre": {}, "seen": {}}

    async def entity_hook(ctx):
        calls["entity"] += 1
        add_entity_proposal(ctx.proposal_scope)

    async def scene_graph_hook(ctx):
        # 前移后在原 2.16 位置必须被跳过，只应跑一次
        calls["scene"] += 1

    async def location_verifier_hook(ctx):
        calls["location"] += 1
        add_location_proposal(ctx.proposal_scope)

    async def probe_21(ctx):
        calls["probe"] += 1
        now = ctx.state.get_data("clock", "now", {}) or {}
        calls["seen"] = {
            "entity": bool(ctx.state.find_entity_by_name("铜哨")),
            "place": now.get("place"),
            "slot": now.get("slot"),
            "scope_status": getattr(ctx.proposal_scope, "status", ""),
            "event_types": sorted(
                str(getattr(p, "event_type", "") or "")
                for p in (ctx.proposal_scope.proposals or [])
                if str(getattr(p, "event_type", "") or "")),
            "statuses": sorted(set(
                str(getattr(p, "status", "") or "")
                for p in (ctx.proposal_scope.proposals or []))),
        }

    eng.add_stage_hook("pre_persist", entity_hook, 2.0)
    eng.add_stage_hook("pre_persist", probe_21, 2.1)
    eng.add_stage_hook("pre_persist", scene_graph_hook, 2.16)
    eng.add_stage_hook("pre_persist", location_verifier_hook, 2.17)

    ctx = _direct_ctx(state, eng, scope)
    before = snap(state)
    writer_calls = {"entity": 0, "location": 0, "time": 0}
    originals = {
        "entity": entity_scan.apply_write,
        "location": lv.apply_write,
        "time": tf.apply_write,
    }

    def wrap_entity(*a, **k):
        writer_calls["entity"] += 1
        return originals["entity"](*a, **k)

    def wrap_location(*a, **k):
        writer_calls["location"] += 1
        return originals["location"](*a, **k)

    def wrap_time(*a, **k):
        writer_calls["time"] += 1
        return originals["time"](*a, **k)

    orig_commit = tp.commit_round

    def counting_commit(scp, final_revision, **kwargs):
        calls["commit"] += 1
        now = state.get_data("clock", "now", {}) or {}
        calls["pre"] = {
            "entity": bool(state.find_entity_by_name("铜哨")),
            "place": now.get("place"),
            "slot": now.get("slot"),
            "transfers": list(state.get_data("scene_graph", "transfers", [])
                              or []),
            "writers": dict(writer_calls),
        }
        return orig_commit(scp, final_revision, **kwargs)

    entity_scan.apply_write = wrap_entity
    lv.apply_write = wrap_location
    tf.apply_write = wrap_time
    tp.commit_round = counting_commit
    try:
        async def _run():
            async for _ in eng._pre_persist_with_entity_commit(
                    ctx, SID, ROUND):
                pass
        asyncio.run(_run())
        # 幂等：已提交 scope 再调提交口不产生第二次 commit/写入
        again = asyncio.run(eng._commit_round_scope_once(
            ctx, session_id=SID, round_no=ROUND))
    finally:
        tp.commit_round = orig_commit
        entity_scan.apply_write = originals["entity"]
        lv.apply_write = originals["location"]
        tf.apply_write = originals["time"]

    event_types = sorted(str(getattr(p, "event_type", "") or "")
                         for p in scope.proposals
                         if str(getattr(p, "event_type", "") or ""))
    check("每轮一个 scope；一次 commit（entity/location/time 同 scope）",
          calls["commit"] == 1 and scope.status == "committed"
          and event_types == ["location.trajectory", "world.entity",
                              "world.time"],
          brief({"commit": calls["commit"], "status": scope.status,
                 "event_types": event_types}))
    check("前置提取钩子各只跑一次（2.16/2.17 原位置被跳过，不重复提取）",
          calls["entity"] == 1 and calls["scene"] == 1
          and calls["location"] == 1,
          brief({k: calls[k] for k in ("entity", "scene", "location")}))
    check("三个 writer 各只调用一次（apply_entity_scan/apply_location/"
          "apply_time_action）",
          writer_calls == {"entity": 1, "location": 1, "time": 1},
          brief(writer_calls))
    check("提交前业务状态零写（entity/place/slot/transfers 均未变）",
          calls["pre"].get("entity") is False
          and calls["pre"].get("place") == "码头"
          and calls["pre"].get("slot") == "清晨"
          and calls["pre"].get("transfers") == []
          and calls["pre"].get("writers") == {"entity": 0, "location": 0,
                                              "time": 0},
          brief(calls["pre"]))
    check("2.1 钩子读到已提交 entity/place/time，且 scope 已 committed",
          calls["probe"] == 1
          and calls["seen"].get("entity") is True
          and calls["seen"].get("place") == "灯塔"
          and calls["seen"].get("slot") == "上午"
          and calls["seen"].get("scope_status") == "committed"
          and calls["seen"].get("event_types")
          == ["location.trajectory", "world.entity", "world.time"]
          and calls["seen"].get("statuses") == ["committed"],
          brief(calls["seen"]))
    check("幂等：同一 scope 重复提交返回 None，不二次提交/不二次写",
          again is None and calls["commit"] == 1
          and writer_calls == {"entity": 1, "location": 1, "time": 1}
          and snap(state) != before,
          brief({"again": again, "commit": calls["commit"]}))


def test_direct_failure_rolls_back() -> None:
    print("-- 直接层：三事件同 scope 提交失败整批回滚 --")
    state, _dock, _dest = make_direct_state()
    scope = tp.ProposalScope(session_id=SID, round_no=ROUND,
                             state=state, rules=None)
    eng = _direct_engine(state, scope)
    add_time_proposal(scope)
    add_location_proposal(scope)
    add_entity_proposal(scope)

    ctx = _direct_ctx(state, eng, scope)
    before = snap(state)
    original_time = tf.apply_write
    seen = {"time_calls": 0}

    def boom_time(*a, **k):
        seen["time_calls"] += 1
        original_time(*a, **k)      # 先真实写入，再模拟提交失败
        raise RuntimeError("simulated_time_writer_failure")

    tf.apply_write = boom_time
    try:
        report = asyncio.run(eng._commit_round_scope_once(
            ctx, session_id=SID, round_no=ROUND))
    finally:
        tf.apply_write = original_time

    check("提交失败：rolled_back / 整批快照恢复 / 无业务写入残留",
          report is not None and bool(getattr(report, "rolled_back", False))
          and "RuntimeError: simulated_time_writer_failure"
          in str(getattr(report, "error", ""))
          and snap(state) == before
          and state.find_entity_by_name("铜哨") is None
          and (state.get_data("clock", "now", {}) or {}).get("place") == "码头"
          and (state.get_data("clock", "now", {}) or {}).get("slot") == "清晨"
          and list(state.get_data("scene_graph", "transfers", []) or []) == []
          and scope.status == "rolled_back",
          brief({"error": getattr(report, "error", ""),
                 "entity": state.find_entity_by_name("铜哨"),
                 "clock": state.get_data("clock", "now", {}),
                 "status": scope.status}))
    check("失败后不再有第二次提交（已 rolled_back scope 直接跳过）",
          asyncio.run(eng._commit_round_scope_once(
              ctx, session_id=SID, round_no=ROUND)) is None
          and seen["time_calls"] == 1,
          brief({"time_calls": seen["time_calls"]}))


# ============================================================
# 整机层：默认开态 process_round（entity/location/time 真实抽取）
# ============================================================
def _e2e_backend(prompt_calls: dict):
    from coc import coc_mock

    async def backend(client, messages):
        blob = "\n".join(str(m.get("content") or "") for m in messages)
        if "时间消耗抽取器" in blob:
            prompt_calls["time"] = prompt_calls.get("time", 0) + 1
            async for ev in client.emit(TIME_JSON):
                yield ev
            return
        if "实体指代标注器" in blob:
            prompt_calls["entity"] = prompt_calls.get("entity", 0) + 1
            async for ev in client.emit(ENTITY_JSON):
                yield ev
            return
        if "叙事事实抽取器" in blob:
            prompt_calls["location"] = prompt_calls.get("location", 0) + 1
            async for ev in client.emit(TRAJ_JSON):
                yield ev
            return
        if "玩家输入的语义意图抽取器" in blob:
            prompt_calls["interaction"] = (
                prompt_calls.get("interaction", 0) + 1)
            async for ev in client.emit(MOVE_JSON):
                yield ev
            return
        if "守秘人" in blob:
            prompt_calls["main"] = prompt_calls.get("main", 0) + 1
            async for ev in client.emit(NARRATIVE):
                yield ev
            return
        async for ev in coc_mock.mock_stream(client, messages):
            yield ev
    return backend


def _build_engine(tmp: str, backend):
    from engine.llm_client import LLMClient
    from coc.assembly import build_coc_engine
    from coc.module_registry import MODULE_CLASSES

    engine = build_coc_engine(
        llm=LLMClient(mock_backend=backend, error_hints=config.ERROR_HINTS),
        saves_dir=tmp)
    for cls in MODULE_CLASSES:
        mod = cls()
        mod.default_enabled = True
        engine.register_module(mod)
    engine.get_module("module_config_parser").load_config()
    return engine


def _new_game(engine) -> str:
    stats = engine.rules.roll_stats()
    return engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "聆听": 50},
    })


def _seed_state(engine, sid: str) -> None:
    state = engine.state
    state.set_round(0)
    dock_id = state.create_entity("place", {"core": {"name": "码头"}},
                                  source="test")
    state.create_entity("place", {"core": {"name": "灯塔"}},
                        source="test")
    now = dict(state.get_data("clock", "now", {}) or {})
    now["place"] = "码头"
    state.set_data("clock", "now", now, source="test")
    state.set_data("clock", "brief_streak", 0, source="test")
    if "scene_graph" not in state.list_types():
        state.register_type("scene_graph")
    graph = dict(state.get_data("scene_graph", "graph", {}) or {})
    graph["placement"] = dock_id
    state.set_data("scene_graph", "graph", graph, source="test")
    state.set_data("scene_graph", "transfers", [], source="test")
    engine._save_session(sid, history=[], round_no=0)


def test_e2e_one_scope_one_commit_three_events() -> None:
    print("-- 整机：默认开态一轮真实 process_round（三事件/一 scope/一 commit）--")
    prompt_calls: dict = {}
    with tempfile.TemporaryDirectory(prefix="single-round-") as tmp:
        engine = _build_engine(tmp, _e2e_backend(prompt_calls))
        sid = _new_game(engine)
        _seed_state(engine, sid)

        seen = {"commit": 0, "pre": {}, "probe": {}, "writer_at_commit": {}}
        writers = {"entity": 0, "location": 0, "time": 0}
        scope_created: list = []
        orig = {
            "commit": tp.commit_round,
            "scope_init": tp.ProposalScope.__init__,
            "entity": entity_scan.apply_write,
            "location": lv.apply_write,
            "time": tf.apply_write,
        }

        def counting_scope_init(self, *a, **k):
            scope_created.append(1)
            return orig["scope_init"](self, *a, **k)

        def wrap_entity(*a, **k):
            writers["entity"] += 1
            return orig["entity"](*a, **k)

        def wrap_location(*a, **k):
            writers["location"] += 1
            return orig["location"](*a, **k)

        def wrap_time(*a, **k):
            writers["time"] += 1
            return orig["time"](*a, **k)

        def counting_commit(scope, final_revision, **kwargs):
            seen["commit"] += 1
            st = engine.state
            now = st.get_data("clock", "now", {}) or {}
            seen["pre"] = {
                "entity": bool(st.find_entity_by_name("铜哨")),
                "place": now.get("place"),
                "slot": now.get("slot"),
                "transfers": len(st.get_data("scene_graph", "transfers", [])
                                 or []),
            }
            seen["writer_at_commit"] = dict(writers)
            return orig["commit"](scope, final_revision, **kwargs)

        def probe_21(ctx):
            st = ctx.state
            now = st.get_data("clock", "now", {}) or {}
            scp = getattr(ctx, "proposal_scope", None)
            seen["probe"] = {
                "entity": bool(st.find_entity_by_name("铜哨")),
                "place": now.get("place"),
                "slot": now.get("slot"),
                "scope_status": getattr(scp, "status", ""),
                "event_types": sorted(
                    str(getattr(p, "event_type", "") or "")
                    for p in (getattr(scp, "proposals", ()) or [])
                    if str(getattr(p, "event_type", "") or "")),
            }

        engine.add_stage_hook("pre_persist", probe_21, 2.1)
        tp.commit_round = counting_commit
        tp.ProposalScope.__init__ = counting_scope_init
        entity_scan.apply_write = wrap_entity
        lv.apply_write = wrap_location
        tf.apply_write = wrap_time
        try:
            before = dict(engine.state.get_data("clock", "now", {}) or {})
            events: list[dict] = []

            async def _run():
                async for ev in engine.process_round(sid, PLAYER_INPUT):
                    events.append(ev)
            asyncio.run(_run())
        finally:
            tp.commit_round = orig["commit"]
            tp.ProposalScope.__init__ = orig["scope_init"]
            entity_scan.apply_write = orig["entity"]
            lv.apply_write = orig["location"]
            tf.apply_write = orig["time"]

        kinds = [e.get("type") for e in events]
        state = engine.state
        after = dict(state.get_data("clock", "now", {}) or {})
        transfers = state.get_data("scene_graph", "transfers", []) or []
        rows = [r for r in transfers
                if isinstance(r, dict) and int(r.get("round") or 0) == 1]
        time_events = [e for e in state.get_events()
                       if e.get("action") == "时段推进"]
        check("整机轮完成、无 error；每轮只建 1 个 scope、恰好一次 commit、"
              "三个 writer 各一次",
              "done" in kinds and "error" not in kinds
              and len(scope_created) == 1
              and seen["commit"] == 1
              and writers == {"entity": 1, "location": 1, "time": 1},
              brief({"kinds": kinds[:12], "scopes": len(scope_created),
                     "commit": seen["commit"], "writers": writers}))
        check("提交前业务状态零写：铜哨未登记 / 地点仍码头 / 时段/Transfer 未变",
              seen["pre"].get("entity") is False
              and seen["pre"].get("place") == "码头"
              and seen["pre"].get("slot") == before.get("slot")
              and seen["pre"].get("transfers") == 0
              and seen["writer_at_commit"]
              == {"entity": 0, "location": 0, "time": 0},
              brief(seen["pre"]))
        check("2.1+ 钩子读到已提交 entity/place/time，三事件同 scope 已 committed",
              seen["probe"].get("entity") is True
              and seen["probe"].get("place") == "灯塔"
              and seen["probe"].get("slot") != before.get("slot")
              and seen["probe"].get("scope_status") == "committed"
              and seen["probe"].get("event_types")
              == ["location.trajectory", "world.entity", "world.time"],
              brief(seen["probe"]))
        check("提交后：铜哨已登记 / clock 地点=灯塔 / 时段推进 1 次 / Transfer 1 条",
              state.find_entity_by_name("铜哨") is not None
              and after.get("place") == "灯塔"
              and after.get("slot") != before.get("slot")
              and len(time_events) == 1
              and len(rows) == 1
              and str(rows[0].get("source") or "") == "location_verifier",
              brief({"entity": bool(state.find_entity_by_name("铜哨")),
                     "before": before, "after": after,
                     "time_events": len(time_events),
                     "transfers": rows}))
        check("抽取各只一次（entity/time/location 提示词各 1，无重复提取）",
              prompt_calls.get("entity") == 1
              and prompt_calls.get("time") == 1
              and prompt_calls.get("location") == 1,
              brief({k: prompt_calls.get(k) for k in
                     ("entity", "time", "location")}))
        check("不产生第二次提交（重复 commit 幂等 / scope 已退出）",
              seen["commit"] == 1
              and engine._round_scope is None
              and engine._last_round_commit_report is not None
              and bool(getattr(engine._last_round_commit_report,
                               "rolled_back", False)) is False,
              brief({"commit": seen["commit"],
                     "round_scope": engine._round_scope}))


def main() -> int:
    from engine import state_access
    state_access.register_module_writes("time_flow", tf.TimeFlow.writes)
    print("Phase5b 单轮单提交收口：")
    test_direct_single_scope_one_commit_and_order()
    test_direct_failure_rolls_back()
    test_e2e_one_scope_one_commit_three_events()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAIL: {name} | {detail}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
