# -*- coding: utf-8 -*-
"""用户输入统一走 pc.interaction schema 验收测试。

  1. ``pc.interaction`` schema 注册进统一内核；source=user_input →
     authority=proposal；payload 字段（actor/target/operation/instrument/
     destination/completion/modality）与 quote/provenance/confidence 齐全；
  2. 提取只读：不写 state（快照逐项相等）、不登记新物品；
  3. acquire → 既有 take_intent 唯一写面（有效已登记目标入栏）；
  4. 未登记目标拒绝、零写入、不登记新物品；
  5. modify/destroy/drop/place/use/examine/attack/talk/other 无 writer：
     只留提案/拒绝/trace，零 state 写入；
  6. 假设/否定/回想/不确定（modality != asserted）不 acquire；
  7. outcome_claimed 不产生结果；未知 operation 不伪造执行；
  8. location P1 消费同一 pc.interaction 提案触发既有轨迹流水线：
     KP 输出轨迹仍是 fact_proposal、写面仍是 location_verifier.apply_write
     （单写者/单次调用不变）；同一提案的假设/outcome_claimed 不触发。

运行：``python -X utf8 -B tests/test_user_input_pc_interaction.py``
不联网（fake LLM）；不写存档/日志/__pycache__。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import extract_route as er          # noqa: E402
from engine import intent_semantic as sem       # noqa: E402
from engine import game_loop                    # noqa: E402
from engine.state_store import StateStore       # noqa: E402
from coc import intent_pipeline as ip           # noqa: E402
from coc import location_verifier as lv         # noqa: E402
from coc.take_intent import TAKE_VERBS           # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


class _Child:
    def __init__(self, parent):
        self.parent = parent

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.parent.calls.append({"messages": messages, "tools": tools,
                                  "kwargs": kwargs})
        if self.parent.error is not None:
            raise self.parent.error
        text = self.parent.respond(messages)
        if text:
            for part in (text[:len(text) // 2], text[len(text) // 2:]):
                if part:
                    yield {"type": "delta", "text": part}
        yield {"type": "finish_stop"}


class FakeLLM:
    def __init__(self, text: str = "", *, error: Exception | None = None,
                 router=None):
        self.text = text
        self.error = error
        self.router = router
        self.calls: list[dict] = []
        self.forks: list[FakeLLM] = []

    def respond(self, messages) -> str:
        if self.router is not None:
            return self.router(messages)
        return self.text

    def fork(self):
        child = _Child(self)
        self.forks.append(child)
        return child

    async def stream_chat(self, messages, tools=None, **kwargs):
        raise AssertionError("kernel must fork llm; direct stream_chat called")


class Trace:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __call__(self, *args) -> None:
        self.calls.append(tuple(args))


def scene_state(*, item_name: str = "铜牌", item_scene: str = "in_scene",
                current_place: str = "旧宅门厅") -> tuple[StateStore, dict]:
    state = StateStore()
    state.register_type("clock")
    state.set_data("clock", "now",
                   {"day": 1, "slot": "夜晚", "place": current_place})
    pid = state.create_entity("place", {"core": {"name": current_place}})
    other_pid = state.create_entity("place", {"core": {"name": "别处"}})
    scene_id = pid if item_scene == "in_scene" else other_pid
    item_id = state.create_entity(
        "item", {"core": {"name": item_name},
                 "placement": {"scene_id": scene_id}})
    pc_id = state.create_entity(
        "pc", {"core": {"name": "林久", "possessions": []}})
    return state, {"place": pid, "other_place": other_pid,
                   "item": item_id, "pc": pc_id}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {})
                .get("possessions") or [])


def entity_ids(state: StateStore) -> list[str]:
    return sorted(str(e.get("id")) for e in state.list_entities(only_world=False))


def interaction_text(player_input: str, operation: str = "acquire",
                     target: str = "铜牌", *, modality: str = "asserted",
                     completion: str = "attempted",
                     instrument: str = "", destination: str = "",
                     quote: str | None = None, confidence: float = 0.95) -> str:
    return json.dumps({
        "type": "pc.interaction",
        "payload": {
            "actor": "pc",
            "target": target,
            "operation": operation,
            "instrument": instrument,
            "destination": destination,
            "completion": completion,
            "modality": modality,
        },
        "quote": player_input if quote is None else quote,
        "confidence": confidence,
    }, ensure_ascii=False)


def run_apply(state, llm, player_input, round_no=7, trace=None):
    return asyncio.run(game_loop._maybe_apply_semantic_intent(
        state, llm, player_input, round_no, trace=trace))


def test_schema_and_extraction() -> None:
    print("-- pc.interaction schema / Source / 提取零写入 --")
    er.clear_user_interactions()
    check("pc.interaction schema 已注册",
          er.resolve_schema("pc.interaction") is not None,
          str(er.resolve_schema("pc.interaction")))
    check("pc.interaction router handler 已注册",
          er.default_router().has("pc.interaction"),
          str(er.default_router().event_types()))
    text = "我把铜牌揣进内袋。"
    state, ids = scene_state(item_name="铜牌")
    before = state.snapshot()
    before_ids = entity_ids(state)
    res = asyncio.run(sem.extract_interaction(
        FakeLLM(interaction_text(text)), text, round_no=1))
    prop = res.proposals[0] if res.proposals else None
    check("统一 Extraction 产出 EventProposal(pc.interaction)",
          res.ok and prop is not None and prop.type == "pc.interaction",
          f"ok={res.ok} err={res.error} pe={res.parse_error}")
    check("source=user_input → authority=proposal",
          prop is not None
          and prop.source.source_kind == "user_input"
          and prop.source.authority == "proposal"
          and prop.source.position == "player_input",
          str(prop.source.to_dict() if prop else None))
    payload = prop.payload if prop else {}
    check("payload 字段齐全（actor/target/operation/instrument/destination/"
          "completion/modality）",
          payload.get("actor") == "pc"
          and payload.get("target") == "铜牌"
          and payload.get("operation") == "acquire"
          and payload.get("instrument") == ""
          and payload.get("destination") == ""
          and payload.get("completion") == "attempted"
          and payload.get("modality") == "asserted",
          json.dumps(payload, ensure_ascii=False))
    check("quote/provenance/confidence 齐全",
          prop is not None and prop.quote == text
          and abs(float(prop.confidence) - 0.95) < 1e-9
          and prop.provenance.get("module") == "intent_semantic"
          and prop.provenance.get("schema") == "pc.interaction",
          json.dumps(prop.to_dict() if prop else {}, ensure_ascii=False)[:300])
    check("提取不写 state（快照逐项相等）", state.snapshot() == before)
    check("提取不登记新物品（实体集合不变）",
          entity_ids(state) == before_ids, str(entity_ids(state)))
    check("提取不写 possessions", possessions_of(state, ids["pc"]) == [])

    ops = ("acquire", "drop", "place", "use", "move", "modify", "destroy",
           "examine", "attack", "talk", "other")
    state2, _ids2 = scene_state(item_name="铜牌")
    before2 = state2.snapshot()
    ok_all = True
    for op in ops:
        raw = interaction_text("我处理它。", operation=op, target="它")
        r = asyncio.run(er.extract_events(
            FakeLLM(raw),
            er.Source.user_input(quote="我处理它。"),
            "pc.interaction",
            context={"player_input": "我处理它。"}))
        ok_all = ok_all and r.ok and len(r.proposals) == 1 \
            and r.proposals[0].payload.get("operation") == op
    check("11 种 operation 同走一个 schema（均只产提案）", ok_all)
    check("11 种 operation 提取后 state 零变化",
          state2.snapshot() == before2)


def test_acquire_route() -> None:
    print("-- acquire → take_intent（唯一写面）--")
    er.clear_user_interactions()
    text = "我把铜牌揣进内袋。"
    state, ids = scene_state(item_name="铜牌")
    before_ids = entity_ids(state)
    trace = Trace()
    res = run_apply(state, FakeLLM(interaction_text(text)), text, 7, trace)
    check("有效目标：applied=True / PC 物品栏含铜牌",
          res.get("applied") is True
          and possessions_of(state, ids["pc"]) == [ids["item"]],
          f"res={res!r} poss={possessions_of(state, ids['pc'])}")
    check("有效目标：不登记新物品（实体集合不变）",
          entity_ids(state) == before_ids,
          f"{before_ids} -> {entity_ids(state)}")
    check("有效目标：trace 有 intent_semantic + event_id",
          any(t[1] == "intent_semantic" and "event_id=" in str(t[2])
              and "target=铜牌" in str(t[2]) for t in trace.calls),
          str(trace.calls))
    check("TAKE_VERBS 未被扩表（揣进/塞进/放进不进词表）",
          "揣进" not in TAKE_VERBS and "塞进" not in TAKE_VERBS
          and "放进" not in TAKE_VERBS)


def test_rejections_and_no_writer() -> None:
    print("-- 未登记 / outcome_claimed / modality / 无 writer --")
    er.clear_user_interactions()

    state, ids = scene_state(item_name="铜牌")
    before = state.snapshot()
    before_ids = entity_ids(state)
    trace = Trace()
    res = run_apply(state, FakeLLM(interaction_text(
        "我把银钥匙揣进内袋。", target="银钥匙")),
        "我把银钥匙揣进内袋。", 7, trace)
    check("未登记目标：拒绝、零状态写入",
          res.get("applied") is not True and state.snapshot() == before,
          f"res={res!r}")
    check("未登记目标：不登记新物品",
          entity_ids(state) == before_ids)
    check("未登记目标：原因 item_not_in_scene 留 trace",
          any(t[1] == "intent_semantic" and "item_not_in_scene" in str(t[2])
              for t in trace.calls), str(trace.calls))

    state, ids = scene_state(item_name="铜牌")
    before = state.snapshot()
    trace = Trace()
    res = run_apply(state, FakeLLM(interaction_text(
        "我已经把铜牌拿走了。", target="铜牌", completion="outcome_claimed")),
        "我已经把铜牌拿走了。", 7, trace)
    check("outcome_claimed：不产生结果、零写入",
          res.get("applied") is not True and state.snapshot() == before
          and possessions_of(state, ids["pc"]) == [],
          f"res={res!r}")
    check("outcome_claimed：trace 留拒绝原因",
          any(t[1] == "intent_semantic" and "outcome_claimed" in str(t[2])
              for t in trace.calls), str(trace.calls))

    for label, modality in (
            ("假设", "hypothetical"), ("否定", "negated"),
            ("回想", "thought"), ("不确定", "uncertain")):
        state, ids = scene_state(item_name="铜牌")
        before = state.snapshot()
        res = run_apply(state, FakeLLM(interaction_text(
            "我拿着铜牌。", modality=modality)),
            "我拿着铜牌。", 7, Trace())
        check(f"{label}（modality={modality}）：不 acquire、零写入",
              res.get("applied") is not True
              and state.snapshot() == before
              and possessions_of(state, ids["pc"]) == [],
              f"res={res!r} poss={possessions_of(state, ids['pc'])}")

    for op in ("modify", "destroy", "drop", "place", "use", "examine",
               "attack", "talk", "other"):
        state, ids = scene_state(item_name="铜牌")
        before = state.snapshot()
        trace = Trace()
        text = "我动了那个东西。"
        res = run_apply(state, FakeLLM(interaction_text(
            text, operation=op, target="那个东西")), text, 7, trace)
        check(f"{op}：无 writer、零状态写入、留 trace",
              res.get("applied") is not True
              and state.snapshot() == before
              and possessions_of(state, ids["pc"]) == []
              and any(t[1] == "intent_semantic" and "no_writer" in str(t[2])
                      for t in trace.calls),
              f"res={res!r} trace={trace.calls}")

    state, ids = scene_state(item_name="铜牌")
    before = state.snapshot()
    text = "我传送走。"
    res = run_apply(state, FakeLLM(interaction_text(
        text, operation="teleport", target="铜牌")), text, 7, Trace())
    check("未知 operation：helper 不伪造执行、零写入",
          res.get("applied") is not True and state.snapshot() == before,
          f"res={res!r}")
    unknown = er.EventProposal(
        type="pc.interaction",
        payload={"actor": "pc", "target": "铜牌",
                 "operation": "teleport", "completion": "attempted",
                 "modality": "asserted"},
        quote=text, modality="asserted", confidence=0.5,
        source=er.Source.user_input(quote=text))
    routed = er.default_router().dispatch(unknown, state=state, round_no=7)
    check("未知 operation：Router validator 拒绝 unknown_operation",
          routed.ok is False and routed.reason == "unknown_operation",
          routed.to_dict())
    check("未知 operation：dispatch 后 state 零写入",
          state.snapshot() == before)


NARRATIVE = "你沿着街巷快步走向灯塔，海风迎面吹来。"
QUOTE = "你沿着街巷快步走向灯塔"
TRAJ_JSON = json.dumps({
    "trajectory": {
        "from": "码头", "to": "灯塔", "arrived": True,
        "container": None, "quote": QUOTE,
    }
}, ensure_ascii=False)


def _make_loc_state(place: str = "码头") -> StateStore:
    state = StateStore()
    state.register_type("clock")
    state.set_data("clock", "now", {"place": place})
    return state


def test_move_via_pc_interaction() -> None:
    print("-- move → P1 消费 pc.interaction → location 单写面 --")
    er.clear_user_interactions()
    text = "我走向灯塔。"
    state0 = _make_loc_state("码头")
    before0 = state0.snapshot()
    trace = Trace()
    state = _make_loc_state("码头")
    orig_extract = ip.extract_intent

    def _legacy_forbidden(*_a, **_k):
        raise AssertionError("legacy P1 regex must not run with pc.interaction")

    orig_apply = lv.apply_write
    applied_calls: list[dict] = []

    def _fake_apply(state, round_no, report, **kwargs):
        applied_calls.append({"round_no": round_no, "report": report})
        return {"applied": True, "written": True, "reason": "updated",
                "source": "location_verifier",
                "to": (report.get("gate") or {}).get("destination"),
                "to_id": "place_lighthouse", "clock_before": "码头",
                "clock_after": "灯塔", "idempotent": False}

    async def _same_task_case():
        # 真实 process_round 里提取与地点钩子在同一 asyncio 任务/请求作用域。
        res_m = await game_loop._maybe_apply_semantic_intent(
            state0, FakeLLM(interaction_text(
                text, operation="move", target="灯塔", destination="灯塔")),
            text, 1, trace=trace)
        rep = await lv.run_verifier(
            state, 1, player_input=text, kp_text=NARRATIVE,
            llm=FakeLLM(TRAJ_JSON), write=True, save=False)
        return res_m, rep

    try:
        ip.extract_intent = _legacy_forbidden
        lv.apply_write = _fake_apply
        res, report = asyncio.run(_same_task_case())
    finally:
        ip.extract_intent = orig_extract
        lv.apply_write = orig_apply
    check("move 提案在 game_loop 层不写 state（零写入）",
          res.get("applied") is not True and state0.snapshot() == before0,
          f"res={res!r}")
    check("move 提案 trace 标记交由 location 流水线",
          any(t[1] == "intent_semantic"
              and "deferred_to_location_pipeline" in str(t[2])
              for t in trace.calls), str(trace.calls))

    check("P1 走 pc.interaction（不调用旧移动 regex）",
          report.get("interaction_mode") == "pc.interaction.context"
          and (report.get("intent") or {}).get("type") == "pc.interaction"
          and ((report.get("intent") or {}).get("payload") or {})
          .get("operation") == "move",
          json.dumps(report.get("intent"), ensure_ascii=False)[:300])
    check("同轮已提取提案 → P1 不重复调 LLM（llm_calls=1）",
          report.get("llm_calls") == 1,
          f"llm_calls={report.get('llm_calls')}")
    check("move 触发既有轨迹抽取（KP 输出仍 fact_proposal）",
          (report.get("extraction") or {}).get("event_type")
          == "location.trajectory"
          and (report.get("extraction") or {}).get("authority")
          == "fact_proposal"
          and (report.get("event_proposal") or {}).get("type")
          == "location.trajectory",
          json.dumps(report.get("extraction"), ensure_ascii=False)[:260])
    check("写面仍是 location_verifier.apply_write 且本轮恰 1 次",
          len(applied_calls) == 1
          and (report.get("write") or {}).get("source")
          == "location_verifier",
          f"calls={len(applied_calls)} write={report.get('write')!r}")

    for label, kwargs in (
            ("假设 move", {"modality": "hypothetical"}),
            ("outcome_claimed move", {"completion": "outcome_claimed"})):
        er.clear_user_interactions()
        state2 = _make_loc_state("码头")
        before2 = state2.snapshot()
        text2 = "我走向灯塔。"
        calls: list = []
        orig = lv.apply_write
        lv.apply_write = lambda *a, **k: calls.append((a, k)) or {
            "applied": True, "written": True, "source": "location_verifier"}

        async def _case2():
            await game_loop._maybe_apply_semantic_intent(
                state2, FakeLLM(interaction_text(
                    text2, operation="move", target="灯塔",
                    destination="灯塔", **kwargs)),
                text2, 1, trace=Trace())
            return await lv.run_verifier(
                state2, 1, player_input=text2, kp_text=NARRATIVE,
                llm=FakeLLM(TRAJ_JSON), write=True, save=False)

        try:
            rep2 = asyncio.run(_case2())
        finally:
            lv.apply_write = orig
        check(f"{label}：P1 不触发、不写地点",
              rep2.get("triggered") is False
              and not calls and state2.snapshot() == before2
              and (rep2.get("gate") or {}).get("would_write") is False,
              f"triggered={rep2.get('triggered')} calls={len(calls)} "
              f"gate={rep2.get('gate')}")

    er.clear_user_interactions()
    state3 = _make_loc_state("码头")

    def _route(messages):
        blob = "\n".join(str(m.get("content") or "") for m in messages)
        if "叙事事实抽取器" in blob:
            return TRAJ_JSON
        if "语义意图抽取器" in blob:
            return interaction_text(text, operation="move", target="灯塔",
                                    destination="灯塔")
        return ""

    orig_mock = ip.legacy_mode_enabled
    ip.legacy_mode_enabled = lambda: False
    calls3: list = []
    orig_apply3 = lv.apply_write
    lv.apply_write = lambda *a, **k: calls3.append((a, k)) or {
        "applied": True, "written": True, "reason": "updated",
        "source": "location_verifier", "to": "灯塔",
        "to_id": "place_lighthouse", "clock_before": "码头",
        "clock_after": "灯塔", "idempotent": False}
    try:
        rep3 = asyncio.run(lv.run_verifier(
            state3, 1, player_input=text, kp_text=NARRATIVE,
            llm=FakeLLM(router=_route), write=True, save=False))
    finally:
        ip.legacy_mode_enabled = orig_mock
        lv.apply_write = orig_apply3
    check("真实模式直调：P1 用同一 pc.interaction schema 提取（source=user_input）",
          rep3.get("interaction_mode") == "pc.interaction.extract"
          and (rep3.get("interaction_source") or {}).get("source_kind")
          == "user_input"
          and (rep3.get("interaction_source") or {}).get("authority")
          == "proposal"
          and (rep3.get("interaction_extraction") or {}).get("event_type")
          == "pc.interaction",
          json.dumps(rep3.get("interaction_extraction"),
                     ensure_ascii=False)[:300])
    check("真实模式直调：move 触发轨迹 → 写面仍 apply_write 恰 1 次",
          len(calls3) == 1
          and (rep3.get("write") or {}).get("reason") == "updated",
          f"calls={len(calls3)} write={rep3.get('write')!r}")


def main() -> int:
    test_schema_and_extraction()
    test_acquire_route()
    test_rejections_and_no_writer()
    test_move_via_pc_interaction()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
