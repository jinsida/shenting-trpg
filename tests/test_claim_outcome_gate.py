# -*- coding: utf-8 -*-
"""玩家 outcome_claimed 声明程序闸门验收测试
============================================================


覆盖
----
1. 无据 outcome_claimed（target 不在 possessions 且不在当前场景）：
   helper 只回 claim 描述、零写入；闸门返回 claim conflict，
   focused_input 不等于原文/角色名前缀版；trace 留 claim_conflict。
2. 有据 outcome_claimed（target 在 PC possessions）：
   闸门不冲突、verdict 原样、零写入。
3. 场景内未持有 outcome_claimed（M3）：
   不再判 claim conflict；转既有 take_intent.handle_take 单通道获取，
   成功则 possessions/placement 合法落库；失败只 trace、不伪造并回退
   hard conflict。
4. attempted acquire：仍走既有 take_intent（一次调用、入栏、不新建物品）。
5. 其他 operation（非 acquire）：不触发 claim 冲突。
6. 整轮 e2e：场景外 claim 经既有 coc/guards.py::_fact_cover_hook 输入覆盖 +
   事实行进 KP，possessions/物品实体集合不变；场景内 claim 走 take_intent
   合法获取；有据 claim 零覆盖零写；attempted 仍走 take_intent；other 不触发。
7. OOC / __START__ / injected / INTENT_SEMANTIC=0：语义抽取不触发，
   claim 闸门零变化。

运行：``python -X utf8 -B tests/test_claim_outcome_gate.py``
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
                     target: str = "黄铜钥匙", *,
                     modality: str = "asserted",
                     completion: str = "outcome_claimed",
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


def make_state(*, item_name: str = "黄铜钥匙",
               held: bool = False,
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
        "pc", {"core": {"name": "林久",
                        "possessions": [item_id] if held else []}})
    return state, {"place": pid, "item": item_id, "pc": pc_id}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {})
                .get("possessions") or [])


def placement_of(state: StateStore, item_id: str) -> dict:
    ent = state.get_entity(item_id) or {}
    return dict(((ent.get("data") or {}).get("placement") or {}))


def entity_ids(state: StateStore) -> list[str]:
    return sorted(str(e.get("id")) for e in state.list_entities(only_world=False))


def run_apply(state, llm, player_input, round_no=7, trace=None):
    return asyncio.run(game_loop._maybe_apply_semantic_intent(
        state, llm, player_input, round_no, trace=trace))


def empty_verdict() -> dict:
    return {"conflict": False, "reason": "", "focused_input": "",
            "actions": [], "is_meta": False}


def apply_gate(state, semantic_result, text, *, pc_name="林久",
               verdict=None, trace=None):
    if verdict is None:
        verdict = empty_verdict()
    return game_loop._maybe_apply_claim_gate(
        state, semantic_result, text, f"{pc_name}：{text}", pc_name,
        verdict, 7, trace=trace)


# ============================================================
# 1. 无据 outcome_claimed：claim 成立失败 → 冲突 + 覆盖输入 + 零写
# ============================================================
def test_unowned_claim_conflict() -> None:
    print("-- 无据 outcome_claimed：claim conflict / 零写入 --")
    # 1a. target 完全未登记
    state, ids = make_state(item_name="黄铜钥匙")
    before = state.snapshot()
    before_ids = entity_ids(state)
    trace = Trace()
    text = "我拎着银钥匙。"
    res = run_apply(
        state,
        FakeLLM(interaction_text(text, target="银钥匙",
                                 completion="outcome_claimed")),
        text, 7, trace)
    check("未登记 target：helper 返回 claim 描述且不 applied",
          res.get("claim") is True
          and res.get("operation") == "acquire"
          and res.get("modality") == "asserted"
          and res.get("completion") == "outcome_claimed"
          and res.get("target") == "银钥匙"
          and res.get("applied") is not True,
          str(res))
    check("未登记 target：helper 零写入/不新建物品",
          state.snapshot() == before
          and entity_ids(state) == before_ids
          and possessions_of(state, ids["pc"]) == [])
    check("未登记 target：trace 保留 outcome_claimed 跳过原因",
          any(t[1] == "intent_semantic" and "outcome_claimed" in str(t[2])
              for t in trace.calls),
          str(trace.calls))
    conflict, verdict = apply_gate(state, res, text, trace=trace)
    focused = str((verdict or {}).get("focused_input") or "")
    check("未登记 target：claim 闸门判冲突",
          conflict is True and verdict.get("conflict") is True,
          f"conflict={conflict} verdict={verdict!r}")
    check("focused_input 非空且不等于原文/角色名前缀版",
          bool(focused) and focused != text and focused != f"林久：{text}",
          repr(focused))
    check("claim verdict 仍为 fact_checker 五键",
          isinstance(verdict, dict)
          and {"conflict", "reason", "focused_input",
               "actions", "is_meta"} <= set(verdict.keys())
          and verdict.get("actions") == []
          and verdict.get("is_meta") is False,
          str(verdict))
    check("无据 claim：trace 留 claim_conflict",
          any(t[1] == "claim_conflict" and "target=银钥匙" in str(t[2])
              for t in trace.calls),
          str(trace.calls))
    check("无据 claim：闸门零写入", state.snapshot() == before)

    # 1b. target 已登记但不在当前场景（也不在 PC possessions）
    state2, ids2 = make_state(item_name="黄铜钥匙", in_scene=False)
    before2 = state2.snapshot()
    text2 = "我已经拿到黄铜钥匙。"
    res2 = run_apply(
        state2,
        FakeLLM(interaction_text(text2, target="黄铜钥匙",
                                 completion="outcome_claimed")),
        text2, 7, Trace())
    conflict2, verdict2 = apply_gate(state2, res2, text2)
    check("已登记但不在 possessions/不在场景：仍判 claim conflict",
          conflict2 is True and verdict2.get("conflict") is True
          and possessions_of(state2, ids2["pc"]) == []
          and state2.snapshot() == before2,
          f"conflict={conflict2} verdict={verdict2!r}")
    check("场景外 target：闸门零写入/不入栏/坐标不变",
          state2.snapshot() == before2
          and "别处" == str(placement_of(state2, ids2["item"])
                             .get("scene_id") or ""),
          str(placement_of(state2, ids2["item"])))


# ============================================================
# 1c. 场景内未持有 outcome_claimed：转 take_intent 单通道合法获取
# ============================================================
def test_in_scene_claim_redirects_to_take() -> None:
    print("-- 场景内未持有 claim：转 take_intent 合法获取 --")
    import coc.take_intent as take_mod
    state, ids = make_state(item_name="黄铜钥匙", held=False)
    before_ids = entity_ids(state)
    calls: list[dict] = []
    orig_take = take_mod.handle_take

    def _take_spy(state_arg, intent, round_no=0, rules=None, text=None):
        calls.append({"intent": intent, "round_no": round_no,
                      "rules": rules, "text": text})
        return orig_take(state_arg, intent, round_no=round_no,
                         rules=rules, text=text)

    take_mod.handle_take = _take_spy
    try:
        text = "我拎着黄铜钥匙。"
        trace = Trace()
        res = run_apply(
            state,
            FakeLLM(interaction_text(text, target="黄铜钥匙",
                                     completion="outcome_claimed")),
            text, 7, trace)
        verdict0 = empty_verdict()
        conflict, verdict = apply_gate(state, res, text, verdict=verdict0,
                                       trace=trace)
    finally:
        take_mod.handle_take = orig_take
    check("场景内 claim：helper 返回 claim 描述且不 applied",
          res.get("claim") is True and res.get("applied") is not True,
          str(res))
    check("场景内 claim：handle_take 恰调用一次",
          len(calls) == 1, f"calls={len(calls)}")
    intent = calls[0]["intent"] if calls else {}
    check("场景内 claim：意图为 action+拿起+target，text=''",
          intent == {"intent": "action",
                     "action": {"verb": "拿起", "target": "黄铜钥匙"}}
          and calls[0]["text"] == "" and calls[0]["round_no"] == 7,
          str(calls))
    check("场景内 claim：不再 hard conflict，verdict 原样",
          conflict is False and verdict is verdict0,
          f"conflict={conflict} verdict={verdict!r}")
    check("场景内 claim：trace 留 claim_redirect_take 且无 claim_conflict",
          any(t[1] == "claim_redirect_take" and "target=黄铜钥匙" in str(t[2])
              for t in trace.calls)
          and not any(t[1] == "claim_conflict" for t in trace.calls),
          str(trace.calls))
    check("场景内 claim：possessions 合法入栏",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids["pc"])))
    pl = placement_of(state, ids["item"])
    check("场景内 claim：placement 转 holder/本 PC/清场景坐标",
          pl.get("owner_kind") == "holder"
          and pl.get("owner_id") == ids["pc"]
          and not str(pl.get("scene_id") or "").strip(),
          str(pl))
    check("场景内 claim：不新建物品（实体集合不变）",
          entity_ids(state) == before_ids,
          f"{before_ids} -> {entity_ids(state)}")


def test_in_scene_claim_take_failure_hard_conflict() -> None:
    print("-- 场景内 handle_take 失败：只 trace/不伪造，回退 hard conflict --")
    import coc.take_intent as take_mod

    def _return_fail(_state, _intent, **_kwargs):
        return {"ok": False, "handled": True, "applied": False,
                "reason": "apply_error: simulated", "event_id": ""}

    def _raise_fail(_state, _intent, **_kwargs):
        raise RuntimeError("simulated take failure")

    for label, failure in (("返回失败", _return_fail), ("抛异常", _raise_fail)):
        state, ids = make_state(item_name="黄铜钥匙", held=False)
        before = state.snapshot()
        calls: list[dict] = []
        orig_take = take_mod.handle_take

        def _take_spy(state_arg, intent, round_no=0, rules=None, text=None,
                      _failure=failure, _calls=calls):
            _calls.append({"intent": intent, "text": text})
            return _failure(state_arg, intent, round_no=round_no,
                            rules=rules, text=text)

        take_mod.handle_take = _take_spy
        try:
            text = "我拎着黄铜钥匙。"
            trace = Trace()
            res = run_apply(
                state,
                FakeLLM(interaction_text(text, target="黄铜钥匙",
                                         completion="outcome_claimed")),
                text, 7, Trace())
            verdict0 = empty_verdict()
            conflict, verdict = apply_gate(state, res, text, verdict=verdict0,
                                           trace=trace)
        finally:
            take_mod.handle_take = orig_take
        check(f"{label}：handle_take 被尝试一次", len(calls) == 1,
              f"calls={len(calls)}")
        check(f"{label}：回退 hard conflict verdict",
              conflict is True and verdict.get("conflict") is True,
              f"conflict={conflict} verdict={verdict!r}")
        check(f"{label}：不伪造成功（possessions/placement/snapshot 不变）",
              possessions_of(state, ids["pc"]) == []
              and placement_of(state, ids["item"]).get("scene_id") == ids["place"]
              and state.snapshot() == before,
              f"poss={possessions_of(state, ids['pc'])} "
              f"place={placement_of(state, ids['item'])}")
        check(f"{label}：trace 留 redirect_take 与 claim_conflict",
              any(t[1] == "claim_redirect_take" for t in trace.calls)
              and any(t[1] == "claim_conflict" for t in trace.calls),
              str(trace.calls))


# ============================================================
# 2. 有据 outcome_claimed：不冲突、零写
# ============================================================
def test_owned_claim_no_conflict() -> None:
    print("-- 有据 outcome_claimed：不冲突 / 零写入 --")
    state, ids = make_state(item_name="黄铜钥匙", held=True)
    before = state.snapshot()
    before_ids = entity_ids(state)
    trace = Trace()
    text = "我拎着黄铜钥匙。"
    res = run_apply(
        state,
        FakeLLM(interaction_text(text, target="黄铜钥匙",
                                 completion="outcome_claimed")),
        text, 7, trace)
    check("有据 claim：helper 返回 claim 描述且不 applied",
          res.get("claim") is True and res.get("applied") is not True,
          str(res))
    check("有据 claim：helper 零写入/不新建物品",
          state.snapshot() == before
          and entity_ids(state) == before_ids
          and possessions_of(state, ids["pc"]) == [ids["item"]])
    verdict0 = empty_verdict()
    conflict, verdict = apply_gate(state, res, text, verdict=verdict0,
                                   trace=trace)
    check("有据 claim：不冲突、verdict 原样",
          conflict is False and verdict is verdict0,
          f"conflict={conflict} verdict={verdict!r}")
    check("有据 claim：无 claim_conflict/claim_redirect_take trace",
          not any(t[1] == "claim_conflict" for t in trace.calls)
          and not any(t[1] == "claim_redirect_take" for t in trace.calls),
          str(trace.calls))
    check("有据 claim：闸门零写入", state.snapshot() == before)


# ============================================================
# 3. attempted acquire：仍走既有 take_intent 单通道
# ============================================================
def test_attempted_uses_take_intent() -> None:
    print("-- attempted acquire：仍走既有 take_intent --")
    import coc.take_intent as take_mod
    state, ids = make_state(item_name="铜牌", held=False)
    before_ids = entity_ids(state)
    calls: list[tuple] = []
    orig_take = take_mod.handle_take

    def _take_spy(*args, **kwargs):
        calls.append((args, kwargs))
        return orig_take(*args, **kwargs)

    take_mod.handle_take = _take_spy
    try:
        text = "我把铜牌揣进内袋。"
        trace = Trace()
        res = run_apply(
            state,
            FakeLLM(interaction_text(text, target="铜牌",
                                     completion="attempted")),
            text, 7, trace)
    finally:
        take_mod.handle_take = orig_take
    check("attempted：handle_take 恰调用一次",
          len(calls) == 1, f"calls={len(calls)}")
    check("attempted：applied=True / possessions 含目标",
          res.get("applied") is True
          and possessions_of(state, ids["pc"]) == [ids["item"]],
          str(res))
    check("attempted：不登记新物品（实体集合不变）",
          entity_ids(state) == before_ids,
          f"{before_ids} -> {entity_ids(state)}")
    verdict0 = empty_verdict()
    conflict, verdict = apply_gate(state, res, text, verdict=verdict0)
    check("attempted：不触发 claim 闸门（verdict 原样）",
          conflict is False and verdict is verdict0,
          f"conflict={conflict} verdict={verdict!r}")
    check("attempted：无 claim_redirect_take（不二次拿取）",
          not any(t[1] == "claim_redirect_take" for t in trace.calls),
          str(trace.calls))


# ============================================================
# 4. 其他 operation：不触发 claim 冲突
# ============================================================
def test_other_operations_no_claim_conflict() -> None:
    print("-- 其他 operation：不触发 claim 冲突 --")
    for op in ("other", "drop", "place", "use", "move", "examine",
               "attack", "talk", "modify", "destroy"):
        state, ids = make_state(item_name="铜牌", held=False)
        before = state.snapshot()
        text = "我动了铜牌。"
        trace = Trace()
        res = run_apply(
            state,
            FakeLLM(interaction_text(text, operation=op, target="铜牌",
                                     completion="outcome_claimed")),
            text, 7, trace)
        verdict0 = empty_verdict()
        conflict, verdict = apply_gate(state, res, text, verdict=verdict0,
                                       trace=trace)
        check(f"{op}：helper 不返回 claim、闸门不冲突/不重定向、零写入",
              res == {} and conflict is False and verdict is verdict0
              and state.snapshot() == before
              and not any(t[1] == "claim_conflict" for t in trace.calls)
              and not any(t[1] == "claim_redirect_take"
                          for t in trace.calls),
              f"res={res!r} conflict={conflict} trace={trace.calls}")


# ============================================================
# 5. 整轮 e2e：fact_cover 输入覆盖 + 事实行 / 有据零覆盖 / attempted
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
             narrative: str = "你摸了摸口袋，什么也没有。"):
    async def backend(client, messages):
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "语义意图抽取器" in joined:
            capture["semantic_calls"].append(messages)
            text = semantic_json
        else:
            if any(is_fact_sheet_head(m.get("content")) for m in messages):
                capture["kp_messages"].append(messages)
            text = narrative
        async for ev in client.emit(text):
            yield ev
    return backend


def _make_engine(tmp_saves: str, backend, *, held: bool,
                 item_name: str = "黄铜钥匙"):
    from config import ERROR_HINTS
    from engine.llm_client import LLMClient
    from coc import inventory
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
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50},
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
    if held and pc_id:
        inventory.add(engine.state, pc, item_id, source="test_fixture")
    sess = engine.sessions.load(sid)
    engine.sessions.save(
        sid, state_snapshot=engine.state.snapshot(),
        history=sess.get("history") or [],
        switches=sess.get("switches") or {},
        meta=sess.get("meta") or {},
        display=sess.get("display") or [])
    return engine, sid, item_id, pc_id


def _run_round(engine, sid: str, text: str, *, injected: bool = False):
    async def _run():
        events = []
        async for ev in engine.process_round(sid, text, injected=injected):
            events.append(ev)
        return events
    return asyncio.run(_run())


def _trace_of(events) -> list[dict]:
    for ev in events:
        if ev.get("type") == "round_end":
            return list(ev.get("trace") or [])
    return []


def _has_trace(trace, event: str) -> bool:
    return any(t.get("module") == "engine" and t.get("event") == event
               for t in trace)


def _kp_user_contents(capture: dict) -> list[str]:
    out: list[str] = []
    for messages in capture["kp_messages"]:
        for m in messages:
            if m.get("role") == "user":
                out.append(str(m.get("content") or ""))
    return out


def _run_e2e_case(*, held: bool, semantic_input: str, semantic_target: str,
                  semantic_operation: str, semantic_completion: str,
                  player_input: str, item_name: str = "黄铜钥匙",
                  injected: bool = False, switch_off: bool = False):
    capture = {"semantic_calls": [], "kp_messages": []}
    payload = interaction_text(
        semantic_input, operation=semantic_operation,
        target=semantic_target, completion=semantic_completion)
    backend = _backend(payload, capture)
    with tempfile.TemporaryDirectory(prefix="claim-gate-e2e-",
                                     ignore_cleanup_errors=True) as tmp:
        with semantic_real_mode():
            env = env_switch("INTENT_SEMANTIC", "0") if switch_off \
                else env_switch("INTENT_SEMANTIC", None)
            with env:
                engine, sid, item_id, pc_id = _make_engine(
                    tmp, backend, held=held, item_name=item_name)
                from coc import inventory
                pc_ent = engine.state.get_entity(pc_id) or {}
                before_ids = entity_ids(engine.state)
                before_poss = possessions_of(engine.state, pc_id)
                before_poss_names = inventory.names(engine.state, pc_ent)
                events = _run_round(engine, sid, player_input,
                                    injected=injected)
                after_ids = entity_ids(engine.state)
                after_poss = possessions_of(engine.state, pc_id)
                after_placement = placement_of(engine.state, item_id)
                trace = _trace_of(events)
                kinds = [e.get("type") for e in events]
    return {
        "capture": capture, "trace": trace, "kinds": kinds,
        "item_id": item_id, "pc_id": pc_id, "before_ids": before_ids,
        "after_ids": after_ids, "before_poss": before_poss,
        "after_poss": after_poss, "before_poss_names": before_poss_names,
        "after_placement": after_placement,
        "user_contents": _kp_user_contents(capture),
    }


def test_full_round_unowned_claim_override() -> None:
    print("-- 整轮 e2e：场景外/未登记 claim → fact_cover 输入覆盖 + 事实行 --")
    text = "我拎着银钥匙。"
    r = _run_e2e_case(
        held=False, semantic_input=text, semantic_target="银钥匙",
        semantic_operation="acquire", semantic_completion="outcome_claimed",
        player_input=text)
    trace = r["trace"]
    users = r["user_contents"]
    expected_fact = (
        "事实：林远持有的是" + "、".join(r["before_poss_names"]) + "。"
        if r["before_poss_names"]
        else "事实：林远没有持有任何物品。")
    check("整轮无据：语义抽取被调用",
          len(r["capture"]["semantic_calls"]) >= 1,
          str(len(r["capture"]["semantic_calls"])))
    check("整轮无据：trace 留 claim_conflict",
          _has_trace(trace, "claim_conflict"), str(trace[-20:]))
    check("整轮无据：未走场景内重定向 take_intent",
          not _has_trace(trace, "claim_redirect_take"),
          str(trace[-20:]))
    check("整轮无据：走既有 fact_cover 输入覆盖（trace）",
          _has_trace(trace, "fact_cover"), str(trace[-20:]))
    check("整轮无据：KP user 消息为覆盖后文本（含试图/事实行）",
          any("试图拎着银钥匙" in c and expected_fact in c
              for c in users),
          f"expected_fact={expected_fact!r} users={users!r}")
    check("整轮无据：KP user 消息不含原文/角色名前缀版",
          users
          and not any(c.strip() == text or c.strip() == f"林远：{text}"
                      for c in users),
          str(users))
    check("整轮无据：possessions 不变",
          r["after_poss"] == r["before_poss"]
          and r["item_id"] not in r["after_poss"],
          f"{r['before_poss']} -> {r['after_poss']}")
    check("整轮无据：placement 未转 holder（不伪造获取）",
          str(r["after_placement"].get("owner_kind") or "") != "holder",
          str(r["after_placement"]))
    check("整轮无据：实体集合不变（不新建物品）",
          r["before_ids"] == r["after_ids"],
          f"{r['before_ids']} -> {r['after_ids']}")
    check("整轮无据：正常收尾（done、无 error）",
          "done" in r["kinds"] and "error" not in r["kinds"],
          str(r["kinds"]))


def test_full_round_in_scene_claim_redirects() -> None:
    print("-- 整轮 e2e：场景内未持有 claim → take_intent 合法获取 --")
    text = "我拎着黄铜钥匙。"
    r = _run_e2e_case(
        held=False, semantic_input=text, semantic_target="黄铜钥匙",
        semantic_operation="acquire", semantic_completion="outcome_claimed",
        player_input=text)
    trace = r["trace"]
    users = r["user_contents"]
    check("整轮场景内：语义抽取被调用",
          len(r["capture"]["semantic_calls"]) >= 1,
          str(len(r["capture"]["semantic_calls"])))
    check("整轮场景内：trace 留 claim_redirect_take，无 conflict/fact_cover",
          _has_trace(trace, "claim_redirect_take")
          and not _has_trace(trace, "claim_conflict")
          and not _has_trace(trace, "fact_cover"),
          str(trace[-20:]))
    check("整轮场景内：KP user 消息为正常前缀版（未被覆盖）",
          any(c.strip() == f"林远：{text}" for c in users),
          str(users))
    check("整轮场景内：possessions 经 take_intent 合法入栏",
          r["after_poss"] == r["before_poss"] + [r["item_id"]],
          f"{r['before_poss']} -> {r['after_poss']} item={r['item_id']}")
    pl = r["after_placement"]
    check("整轮场景内：placement 转 holder/本 PC/清场景坐标",
          pl.get("owner_kind") == "holder"
          and pl.get("owner_id") == r["pc_id"]
          and not str(pl.get("scene_id") or "").strip(),
          str(pl))
    check("整轮场景内：不新建物品（实体集合不变）",
          r["before_ids"] == r["after_ids"],
          f"{r['before_ids']} -> {r['after_ids']}")
    check("整轮场景内：正常收尾（done、无 error）",
          "done" in r["kinds"] and "error" not in r["kinds"],
          str(r["kinds"]))


def test_full_round_owned_claim_no_override() -> None:
    print("-- 整轮 e2e：有据 claim → 不冲突、不覆盖、零写 --")
    text = "我拎着黄铜钥匙。"
    r = _run_e2e_case(
        held=True, semantic_input=text, semantic_target="黄铜钥匙",
        semantic_operation="acquire", semantic_completion="outcome_claimed",
        player_input=text)
    trace = r["trace"]
    users = r["user_contents"]
    check("整轮有据：语义抽取被调用",
          len(r["capture"]["semantic_calls"]) >= 1,
          str(len(r["capture"]["semantic_calls"])))
    check("整轮有据：无 claim_conflict / redirect / fact_cover trace",
          not _has_trace(trace, "claim_conflict")
          and not _has_trace(trace, "claim_redirect_take")
          and not _has_trace(trace, "fact_cover"),
          str(trace[-20:]))
    check("整轮有据：KP user 消息为正常前缀版（未被覆盖）",
          any(c.strip() == f"林远：{text}" for c in users),
          str(users))
    check("整轮有据：KP user 消息无 试图/事实行 覆盖",
          not any("试图拎着" in c or "事实：" in c for c in users),
          str(users))
    check("整轮有据：possessions 保持持有该物品（零写）",
          r["after_poss"] == r["before_poss"]
          and r["item_id"] in r["after_poss"],
          f"{r['before_poss']} -> {r['after_poss']} item={r['item_id']}")
    check("整轮有据：实体集合不变（不新建物品）",
          r["before_ids"] == r["after_ids"],
          f"{r['before_ids']} -> {r['after_ids']}")
    check("整轮有据：正常收尾（done、无 error）",
          "done" in r["kinds"] and "error" not in r["kinds"],
          str(r["kinds"]))


def test_full_round_attempted_still_take_intent() -> None:
    print("-- 整轮 e2e：attempted → 仍走 take_intent --")
    text = "我拿起黄铜钥匙。"
    r = _run_e2e_case(
        held=False, semantic_input=text, semantic_target="黄铜钥匙",
        semantic_operation="acquire", semantic_completion="attempted",
        player_input=text)
    trace = r["trace"]
    check("整轮 attempted：语义抽取被调用",
          len(r["capture"]["semantic_calls"]) >= 1,
          str(len(r["capture"]["semantic_calls"])))
    check("整轮 attempted：无 claim_conflict / redirect / fact_cover",
          not _has_trace(trace, "claim_conflict")
          and not _has_trace(trace, "claim_redirect_take")
          and not _has_trace(trace, "fact_cover"),
          str(trace[-20:]))
    check("整轮 attempted：trace 含 intent_semantic event_id",
          any(t.get("module") == "engine"
              and t.get("event") == "intent_semantic"
              and "event_id=" in str(t.get("detail") or "")
              for t in trace),
          str([t for t in trace if t.get("event") == "intent_semantic"]))
    check("整轮 attempted：物品经 take_intent 入栏",
          r["after_poss"] == r["before_poss"] + [r["item_id"]],
          f"{r['before_poss']} -> {r['after_poss']} item={r['item_id']}")
    check("整轮 attempted：不新建物品（实体集合不变）",
          r["before_ids"] == r["after_ids"],
          f"{r['before_ids']} -> {r['after_ids']}")
    check("整轮 attempted：正常收尾（done、无 error）",
          "done" in r["kinds"] and "error" not in r["kinds"],
          str(r["kinds"]))


def test_full_round_other_no_claim() -> None:
    print("-- 整轮 e2e：other operation → 不触发 claim 冲突 --")
    text = "我盯着黄铜钥匙。"
    r = _run_e2e_case(
        held=False, semantic_input=text, semantic_target="黄铜钥匙",
        semantic_operation="other", semantic_completion="outcome_claimed",
        player_input=text)
    trace = r["trace"]
    users = r["user_contents"]
    check("整轮 other：语义抽取被调用",
          len(r["capture"]["semantic_calls"]) >= 1,
          str(len(r["capture"]["semantic_calls"])))
    check("整轮 other：无 claim_conflict / redirect / fact_cover trace",
          not _has_trace(trace, "claim_conflict")
          and not _has_trace(trace, "claim_redirect_take")
          and not _has_trace(trace, "fact_cover"),
          str(trace[-20:]))
    check("整轮 other：KP user 消息为正常前缀版（未触发覆盖）",
          any(c.strip() == f"林远：{text}" for c in users),
          str(users))
    check("整轮 other：possessions/实体集合不变",
          r["after_poss"] == r["before_poss"]
          and r["before_ids"] == r["after_ids"],
          f"poss {r['before_poss']}->{r['after_poss']} "
          f"ids {r['before_ids']}->{r['after_ids']}")
    check("整轮 other：正常收尾（done、无 error）",
          "done" in r["kinds"] and "error" not in r["kinds"],
          str(r["kinds"]))


def test_special_paths_zero_change() -> None:
    print("-- OOC / __START__ / injected / 开关关：claim 闸门零变化 --")
    cases = (
        ("OOC", {"held": False, "player_input": "//我拎着黄铜钥匙。",
                 "semantic_input": "我拎着黄铜钥匙。",
                 "semantic_target": "黄铜钥匙",
                 "semantic_operation": "acquire",
                 "semantic_completion": "outcome_claimed",
                 "injected": False, "switch_off": False}),
        ("__START__", {"held": False, "player_input": "__START__",
                       "semantic_input": "我拎着黄铜钥匙。",
                       "semantic_target": "黄铜钥匙",
                       "semantic_operation": "acquire",
                       "semantic_completion": "outcome_claimed",
                       "injected": False, "switch_off": False}),
        ("injected", {"held": False, "player_input": "（骰点结果：成功）请继续。",
                      "semantic_input": "我拎着黄铜钥匙。",
                      "semantic_target": "黄铜钥匙",
                      "semantic_operation": "acquire",
                      "semantic_completion": "outcome_claimed",
                      "injected": True, "switch_off": False}),
        ("INTENT_SEMANTIC=0", {"held": False,
                               "player_input": "我拎着黄铜钥匙。",
                               "semantic_input": "我拎着黄铜钥匙。",
                               "semantic_target": "黄铜钥匙",
                               "semantic_operation": "acquire",
                               "semantic_completion": "outcome_claimed",
                               "injected": False, "switch_off": True}),
    )
    for label, kwargs in cases:
        r = _run_e2e_case(**kwargs)
        trace = r["trace"]
        users = r["user_contents"]
        check(f"{label}：语义抽取未触发",
              r["capture"]["semantic_calls"] == [],
              str(r["capture"]["semantic_calls"]))
        check(f"{label}：无 claim_conflict / claim_outcome / redirect / fact_cover",
              not _has_trace(trace, "claim_conflict")
              and not _has_trace(trace, "claim_outcome")
              and not _has_trace(trace, "claim_redirect_take")
              and not _has_trace(trace, "fact_cover"),
              str(trace[-20:]))
        check(f"{label}：无 试图/事实行 覆盖文本",
              not any("试图拎着" in c or "事实：林远没有持有任何物品。"
                      in c for c in users),
              str(users))
        check(f"{label}：possessions/实体集合不变",
              r["after_poss"] == r["before_poss"]
              and r["before_ids"] == r["after_ids"],
              f"poss {r['before_poss']}->{r['after_poss']} "
              f"ids {r['before_ids']}->{r['after_ids']}")
        if label == "INTENT_SEMANTIC=0":
            check("开关关：KP user 消息仍是正常前缀版",
                  any(c.strip() == "林远：我拎着黄铜钥匙。" for c in users),
                  str(users))


# ============================================================
# 6. 接线 / 不改面静态检查
# ============================================================
def test_wiring_static() -> None:
    print("-- 接线 / 不改面 --")
    import ast
    import inspect
    src = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    check("接线：捕获 semantic helper 返回值",
          "_semantic_result = await _maybe_apply_semantic_intent(" in src,
          "")
    check("接线：claim 闸门 helper 定义并调用",
          "def _maybe_apply_claim_gate(" in src
          and "_maybe_apply_claim_gate(" in src)
    _call_nl = "await _maybe_apply_semantic_intent(\n"
    check("接线：原有语义调用点计数不变（换行调用点唯一）",
          src.count(_call_nl) == 1,
          f"count={src.count(_call_nl)}")
    helper_src = inspect.getsource(
        game_loop._maybe_apply_semantic_intent)
    helper_calls = {
        node.func.id for node in ast.walk(ast.parse(helper_src))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    } | {
        node.func.attr for node in ast.walk(ast.parse(helper_src))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    check("不改面：语义 helper 仍只经 handle_take 写状态",
          "handle_take" in helper_calls
          and not ({"set_data", "create_entity", "update_entity",
                    "register_type", "ensure_owned", "apply_event"}
                   & helper_calls),
          str(sorted(helper_calls)))
    gate_src = inspect.getsource(game_loop._maybe_apply_claim_gate)
    gate_calls = {
        node.func.id for node in ast.walk(ast.parse(gate_src))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    } | {
        node.func.attr for node in ast.walk(ast.parse(gate_src))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    check("不改面：claim 闸门只经 handle_take 写状态，不直接写 state/不建物品",
          "handle_take" in gate_calls
          and not ({"set_data", "create_entity", "update_entity", "register_type",
                    "ensure_owned", "apply_event"} & gate_calls),
          str(sorted(gate_calls)))
    check("不改面：drop helper 调用点仍在且未被 claim 分支替代",
          "_maybe_apply_drop_intent(" in src
          and "def _maybe_apply_drop_intent(" in src)


def main() -> int:
    print("player outcome_claimed claim gate:")
    test_unowned_claim_conflict()
    test_in_scene_claim_redirects_to_take()
    test_in_scene_claim_take_failure_hard_conflict()
    test_owned_claim_no_conflict()
    test_attempted_uses_take_intent()
    test_other_operations_no_claim_conflict()
    test_full_round_unowned_claim_override()
    test_full_round_in_scene_claim_redirects()
    test_full_round_owned_claim_no_override()
    test_full_round_attempted_still_take_intent()
    test_full_round_other_no_claim()
    test_special_paths_zero_change()
    test_wiring_static()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
