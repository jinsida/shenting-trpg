# -*- coding: utf-8 -*-
"""三意图路由 + 前缀注入验收测试
============================================

覆盖
----
1. 纯函数 ``intent_semantic.route``：acquire→acquire、move→move、其余→normal。
2. 纯函数 ``intent_semantic.prefix``：
   - move：含「玩家本轮意图移动至 X」「这是意图不是已到达」「请根据叙事判断是否到达」；
   - acquire：含「玩家本轮意图获取 X」「这是意图不是已完成」；
   - normal / 空 target / 非 asserted → 空串；不写状态、不改输入。
3. ``game_loop._maybe_apply_semantic_intent``：
   - move asserted+target 返回 route 元数据、零状态写入；
   - acquire 保留 take 结果并补 route；
   - normal / 非 asserted / 空 target 不产 route。
4. 整轮：move 前缀只进当前轮 KP user 消息、trace 记录 intent_route_prefix；
   history / display 不含前缀；normal 轮不追加前缀。

运行：``python -X utf8 -B tests/test_intent_route_prefix.py``
不联网（fake/mock）；临时 saves 目录；不写 logs/__pycache__。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine import game_loop  # noqa: E402
from engine import intent_semantic as sem  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.narrative.fact_sheet import is_fact_sheet_head  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


class FakeLLM:
    """最小 fake：fork 后返回同文本子实例；只产 delta + finish_stop。"""

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.forks: list[FakeLLM] = []

    def fork(self):
        child = FakeLLM(self.text)
        self.forks.append(child)
        return child

    async def stream_chat(self, messages, tools=None, **kwargs):
        if self.text:
            yield {"type": "delta", "text": self.text}
        yield {"type": "finish_stop"}


class Trace:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __call__(self, *args) -> None:
        self.calls.append(tuple(args))


def interaction_text(player_input: str, operation: str = "acquire",
                     target: str = "铜牌", *, modality: str = "asserted",
                     completion: str = "attempted",
                     confidence: float = 0.95) -> str:
    return json.dumps({
        "type": "pc.interaction",
        "payload": {
            "actor": "pc",
            "target": target,
            "operation": operation,
            "instrument": "",
            "destination": "",
            "completion": completion,
            "modality": modality,
        },
        "quote": player_input,
        "confidence": confidence,
    }, ensure_ascii=False)


def make_state(*, item_name: str = "铜牌",
               in_scene: bool = True) -> tuple[StateStore, dict]:
    state = StateStore()
    state.register_type("clock")
    state.set_data("clock", "now",
                   {"day": 1, "slot": "夜晚", "place": "旧宅门厅"})
    pid = state.create_entity("place", {"core": {"name": "旧宅门厅"}})
    item_id = state.create_entity(
        "item", {"core": {"name": item_name},
                 "placement": {"scene_id": pid if in_scene else "别处"}})
    pc_id = state.create_entity(
        "pc", {"core": {"name": "林远", "possessions": []}})
    return state, {"place": pid, "item": item_id, "pc": pc_id}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {})
                .get("possessions") or [])


def run_apply(state, llm, player_input, round_no=7, trace=None):
    return asyncio.run(game_loop._maybe_apply_semantic_intent(
        state, llm, player_input, round_no, trace=trace))


# ============================================================
# 1. 纯函数 route / prefix
# ============================================================
def test_pure_route_prefix() -> None:
    print("-- 纯函数 route / prefix --")
    for op, expected in (("acquire", "acquire"), ("move", "move"),
                         ("drop", "normal"), ("place", "normal"),
                         ("use", "normal"), ("examine", "normal"),
                         ("other", "normal"), ("", "normal"),
                         (None, "normal"), ("MOVE", "move"),
                         (" Acquire ", "acquire")):
        got = sem.route(op)
        check(f"route({op!r}) == {expected}", got == expected, got)

    mv = sem.prefix("move", "湖岸旧码头", "asserted")
    check("move 前缀非空", bool(mv), repr(mv))
    check("move 前缀含「玩家本轮意图移动至 湖岸旧码头」",
          "玩家本轮意图移动至 湖岸旧码头" in mv, repr(mv))
    check("move 前缀声明「这是意图不是已到达」",
          "这是意图不是已到达" in mv, repr(mv))
    check("move 前缀含「请根据叙事判断是否到达」",
          "请根据叙事判断是否到达" in mv, repr(mv))
    check("move 前缀不把到达写成既成事实",
          "已经到达" not in mv and "已到达湖岸" not in mv, repr(mv))

    aq = sem.prefix("acquire", "铜牌", "asserted")
    check("acquire 前缀含「玩家本轮意图获取 铜牌」",
          "玩家本轮意图获取 铜牌" in aq, repr(aq))
    check("acquire 前缀声明「这是意图不是已完成」",
          "这是意图不是已完成" in aq, repr(aq))
    check("acquire 前缀不把获取写成既成事实",
          "已经获取" not in aq and "已经拿到" not in aq, repr(aq))

    for op, tgt in (("drop", "铜牌"), ("examine", "铜牌"),
                    ("other", "铜牌"), ("", "铜牌")):
        check(f"normal({op!r}) → 空前缀", sem.prefix(op, tgt) == "")
    check("空 target（move）→ 空前缀", sem.prefix("move", "") == "")
    check("空白 target（acquire）→ 空前缀",
          sem.prefix("acquire", "   ") == "")
    for mod in ("hypothetical", "negated", "uncertain", "thought", ""):
        check(f"非 asserted（{mod or 'missing'}）：move 空前缀",
              sem.prefix("move", "湖岸旧码头", mod) == "")
        check(f"非 asserted（{mod or 'missing'}）：acquire 空前缀",
              sem.prefix("acquire", "铜牌", mod) == "")

    prop = {"payload": {"operation": "move", "target": "湖岸旧码头",
                        "modality": "asserted"}}
    before = json.dumps(prop, ensure_ascii=False, sort_keys=True)
    got_prop = sem.prefix(prop)
    after = json.dumps(prop, ensure_ascii=False, sort_keys=True)
    check("prefix 接受 proposal dict 且不改输入",
          got_prop == mv and before == after, f"{got_prop!r}")
    state, _ids = make_state()
    snap = state.snapshot()
    sem.prefix("move", "湖岸旧码头", "asserted")
    sem.prefix("acquire", "铜牌", "asserted")
    check("prefix 纯函数不写状态", state.snapshot() == snap)


# ============================================================
# 2. helper：normal / move / 空 target / 非 asserted
# ============================================================
def test_helper_routes() -> None:
    print("-- helper：normal / move / 空 target / 非 asserted --")
    state, _ids = make_state()
    before = state.snapshot()

    res_normal = run_apply(
        state, FakeLLM(interaction_text("我查看铜牌。", operation="examine",
                                        target="铜牌")),
        "我查看铜牌。", 7, Trace())
    check("normal（examine）：不返回 route、零写入",
          res_normal == {} and state.snapshot() == before, str(res_normal))

    trace = Trace()
    res_move = run_apply(
        state,
        FakeLLM(interaction_text("我走向湖岸旧码头。", operation="move",
                                 target="湖岸旧码头", completion="attempted")),
        "我走向湖岸旧码头。", 7, trace)
    check("move asserted+target：返回 route 元数据",
          res_move.get("route") == "move"
          and res_move.get("operation") == "move"
          and res_move.get("target") == "湖岸旧码头"
          and res_move.get("modality") == "asserted",
          str(res_move))
    check("move asserted+target：不写状态", state.snapshot() == before)
    check("move：trace 保留 deferred_to_location_pipeline",
          any(t[1] == "intent_semantic"
              and "deferred_to_location_pipeline" in str(t[2])
              for t in trace.calls), str(trace.calls))

    res_empty = run_apply(
        state,
        FakeLLM(interaction_text("我走向。", operation="move",
                                 target="", completion="attempted")),
        "我走向。", 7, Trace())
    check("move 空 target：不返回 route 元数据",
          res_empty == {} and "route" not in res_empty, str(res_empty))

    res_hyp = run_apply(
        state,
        FakeLLM(interaction_text("假如我走向码头。", operation="move",
                                 target="湖岸旧码头",
                                 modality="hypothetical")),
        "假如我走向码头。", 7, Trace())
    check("move 非 asserted：不返回 route 元数据",
          res_hyp == {} and "route" not in res_hyp, str(res_hyp))

    res_claim_move = run_apply(
        state,
        FakeLLM(interaction_text("我已经到码头了。", operation="move",
                                 target="湖岸旧码头",
                                 completion="outcome_claimed")),
        "我已经到码头了。", 7, Trace())
    check("move outcome_claimed：保留既有空结果（不伪造路由）",
          res_claim_move == {}, str(res_claim_move))


# ============================================================
# 3. helper：acquire 保留 take 结果并补 route
# ============================================================
def test_helper_acquire() -> None:
    print("-- helper：acquire 保留 take 结果并补 route --")
    state, ids = make_state(item_name="铜牌")
    before_ids = sorted(str(e.get("id"))
                        for e in state.list_entities(only_world=False))
    trace = Trace()
    res = run_apply(
        state,
        FakeLLM(interaction_text("我拿起铜牌。", operation="acquire",
                                 target="铜牌", completion="attempted")),
        "我拿起铜牌。", 7, trace)
    check("acquire asserted+attempted：applied=True 且 route=acquire",
          res.get("applied") is True and res.get("route") == "acquire",
          str(res))
    check("acquire：possessions 含铜牌",
          ids["item"] in possessions_of(state, ids["pc"]),
          str(possessions_of(state, ids["pc"])))
    check("acquire：不新建物品",
          sorted(str(e.get("id"))
                 for e in state.list_entities(only_world=False)) == before_ids)

    state_h, _ids_h = make_state(item_name="铜牌")
    res_hyp = run_apply(
        state_h,
        FakeLLM(interaction_text("假如我拿起铜牌。", operation="acquire",
                                 target="铜牌", modality="hypothetical")),
        "假如我拿起铜牌。", 7, Trace())
    check("acquire 非 asserted：不返回 route、不入栏",
          res_hyp == {} and possessions_of(state_h, _ids_h["pc"]) == [],
          str(res_hyp))

    state_e, _ids_e = make_state(item_name="铜牌")
    res_empty = run_apply(
        state_e,
        FakeLLM(interaction_text("我拿起。", operation="acquire",
                                 target="", completion="attempted")),
        "我拿起。", 7, Trace())
    check("acquire 空 target：不返回 route、不入栏",
          res_empty == {} and possessions_of(state_e, _ids_e["pc"]) == [],
          str(res_empty))


# ============================================================
# 4. 整轮 e2e：当前轮注入 / history·display 不变 / normal 不追加
# ============================================================
@contextmanager
def semantic_real_mode():
    """mock 后端 + 语义路径按真实模式启用（INTENT_SEMANTIC 缺省 1）。"""
    import engine.llm_client as _llm
    old_engine_mock = getattr(_llm, "ENGINE_MOCK", None)
    old_mock_fn = game_loop.mock_enabled
    _llm.ENGINE_MOCK = "1"
    game_loop.mock_enabled = lambda: False
    try:
        yield
    finally:
        game_loop.mock_enabled = old_mock_fn
        if old_engine_mock is None:
            try:
                delattr(_llm, "ENGINE_MOCK")
            except Exception:
                pass
        else:
            _llm.ENGINE_MOCK = old_engine_mock


@contextmanager
def env_switch(name: str, value: str | None):
    old = os.environ.get(name)
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value
    try:
        yield
    finally:
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old


def _backend(semantic_json: str, capture: dict,
             narrative: str = "你停在原地，没有新的动静。"):
    async def backend(client, messages):
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "语义意图抽取器" in joined:
            capture["semantic_calls"].append(messages)
            text = semantic_json
        else:
            if any(is_fact_sheet_head(m.get("content") or "")
                   for m in messages):
                capture["kp_messages"].append(messages)
            text = narrative
        async for ev in client.emit(text):
            yield ev
    return backend


def _make_engine(tmp_saves: str, backend, *, item_name: str = "铜牌"):
    from config import ERROR_HINTS
    from engine.llm_client import LLMClient
    from coc import take_intent as take_mod
    from coc.assembly import build_coc_engine
    from coc.module_registry import MODULE_CLASSES

    engine = build_coc_engine(
        llm=LLMClient(mock_backend=backend, error_hints=ERROR_HINTS),
        saves_dir=tmp_saves)
    for cls in MODULE_CLASSES:
        mod = cls()
        mod.default_enabled = True
        engine.register_module(mod)
    engine.get_module("module_config_parser").load_config()
    stats = engine.rules.roll_stats()
    sid = engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"], "侦查": 50},
    })
    engine.state.create_entity(
        "place", {"core": {"name": "旧宅门厅"}}, source="test_fixture")
    engine.state.register_type("clock")
    now = dict(engine.state.get_data("clock", "now", {}) or {})
    now["place"] = "旧宅门厅"
    engine.state.set_data("clock", "now", now)
    scene_id, scene_name = take_mod._current_scene(engine.state)
    item_id = engine.state.create_entity(
        "item", {"core": {"name": item_name},
                 "placement": {"scene_id": scene_id or scene_name}},
        source="test_fixture")
    pc = next((e for e in engine.state.list_entities()
               if e.get("type") == "pc"), None)
    pc_id = str((pc or {}).get("id") or "")
    sess = engine.sessions.load(sid)
    engine.sessions.save(
        sid, state_snapshot=engine.state.snapshot(),
        history=sess.get("history") or [],
        switches=sess.get("switches") or {},
        meta=sess.get("meta") or {},
        display=sess.get("display") or [])
    return engine, sid, item_id, pc_id


def _run_round(engine, sid: str, text: str):
    async def _run():
        events = []
        async for ev in engine.process_round(sid, text):
            events.append(ev)
        return events
    return asyncio.run(_run())


def _trace_of(events) -> list[dict]:
    for ev in events:
        if ev.get("type") == "round_end":
            return list(ev.get("trace") or [])
    return []


def _user_contents(capture: dict) -> list[str]:
    out: list[str] = []
    for messages in capture["kp_messages"]:
        for m in messages:
            if m.get("role") == "user":
                out.append(str(m.get("content") or ""))
    return out


def _run_e2e(*, semantic_operation: str, semantic_target: str,
             player_input: str, narrative: str):
    capture = {"semantic_calls": [], "kp_messages": []}
    payload = interaction_text(
        player_input, operation=semantic_operation,
        target=semantic_target, completion="attempted")
    backend = _backend(payload, capture, narrative=narrative)
    with tempfile.TemporaryDirectory(prefix="intent-prefix-e2e-",
                                     ignore_cleanup_errors=True) as tmp:
        with semantic_real_mode():
            with env_switch("INTENT_SEMANTIC", None):
                engine, sid, item_id, pc_id = _make_engine(tmp, backend)
                before_ids = sorted(str(e.get("id"))
                                    for e in engine.state.list_entities(
                                        only_world=False))
                events = _run_round(engine, sid, player_input)
                after_ids = sorted(str(e.get("id"))
                                   for e in engine.state.list_entities(
                                       only_world=False))
                trace = _trace_of(events)
                kinds = [e.get("type") for e in events]
                sess = engine.sessions.load(sid) or {}
                history_blob = json.dumps(sess.get("history") or [],
                                          ensure_ascii=False)
                display_blob = json.dumps(sess.get("display") or [],
                                          ensure_ascii=False)
    return {
        "capture": capture, "trace": trace, "kinds": kinds,
        "users": _user_contents(capture),
        "history": history_blob, "display": display_blob,
        "before_ids": before_ids, "after_ids": after_ids,
    }


def test_e2e_move_prefix() -> None:
    print("-- 整轮 e2e：move 前缀只进当前轮 _llm_input --")
    text = "我走向湖岸旧码头。"
    r = _run_e2e(semantic_operation="move", semantic_target="湖岸旧码头",
                 player_input=text, narrative="你停在门厅里，门外的雨声很密。")
    users = r["users"]
    move_prefix = sem.prefix("move", "湖岸旧码头", "asserted")
    check("整轮 move：语义抽取被调用",
          len(r["capture"]["semantic_calls"]) >= 1,
          str(len(r["capture"]["semantic_calls"])))
    check("整轮 move：KP user 消息追加移动前缀",
          any(move_prefix in c for c in users),
          f"prefix={move_prefix!r} users={users!r}")
    check("整轮 move：KP user 消息仍含玩家原文",
          any(text in c for c in users), str(users))
    check("整轮 move：trace 记录 intent_route_prefix",
          any(t.get("module") == "engine"
              and t.get("event") == "intent_route_prefix"
              and "route=move" in str(t.get("detail") or "")
              for t in r["trace"]),
          str([t for t in r["trace"]
               if t.get("event") == "intent_route_prefix"]))
    check("整轮 move：history 不含前缀",
          move_prefix not in r["history"], r["history"][-300:])
    check("整轮 move：display 不含前缀",
          move_prefix not in r["display"], r["display"][-300:])
    check("整轮 move：不新增实体",
          r["before_ids"] == r["after_ids"],
          f"{r['before_ids']} -> {r['after_ids']}")
    check("整轮 move：正常收尾（done、无 error）",
          "done" in r["kinds"] and "error" not in r["kinds"],
          str(r["kinds"]))


def test_e2e_normal_no_prefix() -> None:
    print("-- 整轮 e2e：normal 不追加任何新前缀 --")
    text = "我查看门厅。"
    r = _run_e2e(semantic_operation="examine", semantic_target="门厅",
                 player_input=text, narrative="门厅里静悄悄的。")
    users = r["users"]
    check("整轮 normal：KP user 消息含玩家原文",
          any(text in c for c in users), str(users))
    check("整轮 normal：KP user 消息不含意图前缀",
          users and not any("玩家本轮意图" in c for c in users),
          str(users))
    check("整轮 normal：无 intent_route_prefix trace",
          not any(t.get("event") == "intent_route_prefix"
                  for t in r["trace"]),
          str([t for t in r["trace"]
               if t.get("event") == "intent_route_prefix"]))
    check("整轮 normal：正常收尾（done、无 error）",
          "done" in r["kinds"] and "error" not in r["kinds"],
          str(r["kinds"]))


def main() -> int:
    test_pure_route_prefix()
    test_helper_routes()
    test_helper_acquire()
    test_e2e_move_prefix()
    test_e2e_normal_no_prefix()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
