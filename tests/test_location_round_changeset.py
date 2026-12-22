# -*- coding: utf-8 -*-
"""Phase 3 验收：location 迁入现有 RoundChangeSet / commit_round。

  1. location.trajectory 作为 kp_output/fact_proposal 进入 ProposalScope；
  2. pc.interaction move 只作为 user_input/proposal（无 ops），不写；
  3. apply_write 只在 commit_round 提交阶段被调用一次；
  4. 双 Source attribution：同 merge key 下 fact_proposal 胜出、proposal 被吸收；
  5. 提交前零业务写入；失败恢复快照并可重试；同轮幂等；
  6. TOOL_TWO_PHASE_ENABLED 默认仍为 0，不新建平行事务层。

运行：``python -X utf8 -B tests/test_location_round_changeset.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
os.environ["LOC_INTENT_PIPELINE"] = "1"
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine import extract_route as er          # noqa: E402
from engine import tool_proposal as tp          # noqa: E402
from engine.state_store import StateStore       # noqa: E402
from coc import location_verifier as lv         # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

PLAYER_INPUT = "我走向灯塔。"
NARRATIVE = "你沿着街巷快步走向灯塔，海风迎面吹来。"
QUOTE = "你沿着街巷快步走向灯塔"
TRAJ = {"from": "码头", "to": "灯塔", "arrived": True,
        "container": None, "quote": QUOTE}
TRAJ_JSON = json.dumps({"trajectory": TRAJ}, ensure_ascii=False)
NO_TRAJ_JSON = json.dumps({"trajectory": None}, ensure_ascii=False)
MOVE_PROP = {
    "type": "pc.interaction",
    "payload": {
        "actor": "pc", "target": "灯塔", "operation": "move",
        "instrument": "", "destination": "灯塔",
        "completion": "attempted", "modality": "asserted",
    },
    "quote": PLAYER_INPUT,
    "confidence": 0.9,
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 360) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


class _Child:
    def __init__(self, parent):
        self.parent = parent

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.parent.calls.append({"messages": messages, "tools": tools,
                                  "kwargs": kwargs})
        text = self.parent.text
        if text:
            yield {"type": "delta", "text": text}
        yield {"type": "finish_stop"}


class FakeLLM:
    def __init__(self, text: str = ""):
        self.text = text
        self.calls: list[dict] = []
        self.forks: list[_Child] = []

    def fork(self):
        child = _Child(self)
        self.forks.append(child)
        return child

    async def stream_chat(self, *args, **kwargs):
        raise AssertionError("extract_route must use fork()")


def make_state(place: str = "码头", dest: str = "灯塔") -> StateStore:
    state = StateStore()
    state.register_type("clock")
    state.set_data("clock", "now",
                   {"day": 1, "slot": "夜晚", "place": place})
    place_id = state.create_entity("place", {"core": {"name": place}})
    state.create_entity("place", {"core": {"name": dest}})
    state.create_entity("pc", {
        "core": {"name": "林久", "possessions": []}})
    state.register_type("scene_graph")
    state.set_data("scene_graph", "graph", {"placement": place_id})
    state.set_data("scene_graph", "transfers", [])
    return state


def snap(state: StateStore) -> str:
    """业务状态快照：排除进程级 schema（types）与写审计（audit）。

    StateStore.restore 按设计合并 types（旧档兼容）、写审计随操作追加；
    地点业务状态（clock/scene_graph/entities/events/typed_data 等）必须
    可复算且提交前零变化，因此单独做稳定哈希。
    """
    data = state.snapshot()
    data.pop("types", None)
    data.pop("audit", None)
    # 读路径会惰性登记实体模型类型的空槽（typed_data[x] == {}），不是业务写入。
    typed = data.get("typed_data")
    if isinstance(typed, dict):
        data["typed_data"] = {
            k: v for k, v in typed.items()
            if v not in ({}, [], "", None)
        }
    return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)


def make_scope(state: StateStore, *, round_no: int = 1) -> tp.ProposalScope:
    return tp.ProposalScope(session_id="s-location-phase3",
                            round_no=round_no, state=state, rules=None)


def run_location(state: StateStore, scope, *, traj_json: str = TRAJ_JSON,
                 write: bool = True, save: bool = False) -> dict:
    er.clear_user_interactions()
    er.set_user_interactions([copy.deepcopy(MOVE_PROP)],
                             round_no=int(scope.round_no),
                             player_input=PLAYER_INPUT)
    try:
        return asyncio.run(lv.run_verifier(
            state, int(scope.round_no), player_input=PLAYER_INPUT,
            kp_text=NARRATIVE, llm=FakeLLM(traj_json), write=write,
            save=save, scope=scope))
    finally:
        er.clear_user_interactions()


def proposals(scope) -> list:
    return list(getattr(scope, "proposals", ()) or ())


def proposal_by_event(scope, event_type: str):
    return next((p for p in proposals(scope)
                 if str(p.event_type or "") == event_type), None)


def counting_apply(calls: list):
    original = lv.apply_write

    def wrapped(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    return original, wrapped


def test_location_event_enters_scope_and_commits_once() -> None:
    print("-- location 进 RoundChangeSet；apply_write 只在 commit 调一次 --")
    state = make_state()
    scope = make_scope(state)
    before = snap(state)
    report = run_location(state, scope)
    check("proposal-only：提交前业务 state 零变化",
          snap(state) == before and (report.get("write") or {}).get("applied")
          is False,
          brief({"write": report.get("write"), "state_changed":
                 snap(state) != before}))
    trigger = proposal_by_event(scope, "pc.interaction")
    fact = proposal_by_event(scope, "location.trajectory")
    check("user_input move 是 proposal（无 ops，只触发）",
          trigger is not None
          and trigger.source_kind == "user_input"
          and trigger.authority == "proposal"
          and trigger.ops == []
          and trigger.writer == "engine",
          brief(trigger.public() if trigger else None))
    check("kp_output 轨迹是 fact_proposal 且携带唯一 location op",
          fact is not None
          and fact.source_kind == "kp_output"
          and fact.authority == "fact_proposal"
          and fact.event_type == "location.trajectory"
          and [op.get("op") for op in fact.ops]
          == ["apply_location_trajectory"]
          and fact.merge_key == (1, "location", "pc"),
          brief(fact.public() if fact else None))
    check("提交前 proposer 仍为 proposed（未写回执）",
          trigger is not None and fact is not None
          and trigger.status == "proposed" and fact.status == "proposed"
          and fact.receipt is None)

    calls: list = []
    original, wrapped = counting_apply(calls)
    lv.apply_write = wrapped
    try:
        rep = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        lv.apply_write = original
    receipt = rep.committed[0] if rep.committed else None
    rows = state.get_data("scene_graph", "transfers", []) or []
    check("apply_write 只由 commit_round 调用一次",
          len(calls) == 1 and rep.rolled_back is False
          and len(rep.committed) == 1 and len(rows) == 1,
          brief({"calls": len(calls), "report": rep.public(),
                 "transfers": rows}))
    check("commit 后 state 真实变化：clock/Transfer/place 来源",
          (state.get_data("clock", "now", {}) or {}).get("place") == "灯塔"
          and str(rows[0].get("from") or "") == "码头"
          and str(rows[0].get("to") or "") == "灯塔"
          and str(rows[0].get("source") or "") == "location_verifier"
          and snap(state) != before,
          brief({"clock": state.get_data("clock", "now", {}),
                 "transfers": rows}))
    check("回执保留 fact_proposal / merge_key / 双 Source attribution",
          receipt is not None
          and receipt.source_kind == "kp_output"
          and receipt.authority == "fact_proposal"
          and receipt.event_type == "location.trajectory"
          and receipt.merge_key == (1, "location", "pc")
          and {a.get("source_kind") for a in receipt.attributions}
          == {"user_input", "kp_output"}
          and {a.get("authority") for a in receipt.attributions}
          == {"proposal", "fact_proposal"},
          brief(receipt.public() if receipt else None))
    merged = {e.get("proposal_id") for e in rep.merged}
    check("同 merge key：fact_proposal 胜出、user_input proposal 被吸收",
          fact is not None and trigger is not None
          and fact.status == "committed" and trigger.status == "merged"
          and trigger.proposal_id in merged
          and fact.proposal_id == (receipt.proposal_id if receipt else ""),
          brief({"merged": rep.merged, "trigger": trigger.public(),
                 "fact": fact.public()}))
    check("location op 的 writer 结果 applied=True / source=location_verifier",
          bool(receipt and receipt.writes
               and (receipt.writes[0].get("result") or {}).get("applied")
               and (receipt.writes[0].get("result") or {}).get("source")
               == "location_verifier"),
          brief(receipt.writes if receipt else None))


def test_user_input_move_only_does_not_write() -> None:
    print("-- user_input move-only 不写；无 fact_proposal 时 pending --")
    state = make_state()
    scope = make_scope(state)
    before = snap(state)
    report = run_location(state, scope, traj_json=NO_TRAJ_JSON)
    trigger = proposal_by_event(scope, "pc.interaction")
    fact = proposal_by_event(scope, "location.trajectory")
    check("move-only：无 location fact_proposal；trigger pending proposal_only",
          fact is None and trigger is not None
          and trigger.status == "pending"
          and trigger.pending_reason == "proposal_only",
          brief(trigger.public() if trigger else None))
    calls: list = []
    original, wrapped = counting_apply(calls)
    lv.apply_write = wrapped
    try:
        rep = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        lv.apply_write = original
    check("move-only：commit 不调用 apply_write、不写业务 state",
          len(calls) == 0 and snap(state) == before
          and len(rep.committed) == 0 and len(rep.pending) == 1
          and bool((report.get("write") or {}).get("applied")) is False,
          brief({"calls": len(calls), "report": rep.public(),
                 "write": report.get("write")}))


def test_commit_failure_rolls_back_and_retries() -> None:
    print("-- 提交失败恢复快照 + 同 scope 重试 --")
    state = make_state()
    scope = make_scope(state)
    run_location(state, scope)
    before = snap(state)
    original = lv.apply_write

    def boom(*args, **kwargs):
        original(*args, **kwargs)          # 先真实写入，再模拟提交失败
        raise RuntimeError("simulated_writer_failure")

    lv.apply_write = boom
    try:
        failed = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        lv.apply_write = original
    fact = proposal_by_event(scope, "location.trajectory")
    trigger = proposal_by_event(scope, "pc.interaction")
    check("失败：rolled_back / 快照恢复 / 回执清空 / 提案状态回退",
          failed.rolled_back is True
          and "RuntimeError: simulated_writer_failure" in failed.error
          and len(failed.committed) == 0
          and snap(state) == before
          and scope.status == "open" and scope.receipts == {}
          and fact is not None and fact.status == "proposed"
          and fact.receipt is None,
          brief({"report": failed.public(),
                 "fact": fact.public() if fact else None,
                 "transfer": state.get_data("scene_graph", "transfers", [])}))
    calls: list = []
    original2, wrapped = counting_apply(calls)
    lv.apply_write = wrapped
    try:
        retry = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        lv.apply_write = original2
    check("重试成功且只写一次；trigger 归并、fact 胜出",
          retry.rolled_back is False and len(calls) == 1
          and len(retry.committed) == 1
          and len(state.get_data("scene_graph", "transfers", []) or []) == 1
          and trigger is not None and trigger.status == "merged"
          and fact is not None and fact.status == "committed",
          brief({"calls": len(calls), "report": retry.public()}))


def test_same_round_idempotency() -> None:
    print("-- 同轮幂等：第二次不调用 writer、不写第二条 Transfer --")
    state = make_state()
    scope1 = make_scope(state)
    run_location(state, scope1)
    calls1: list = []
    original, wrapped = counting_apply(calls1)
    lv.apply_write = wrapped
    try:
        first = tp.commit_round(scope1, NARRATIVE, state=state)
    finally:
        lv.apply_write = original
    after_first = snap(state)
    transfers1 = state.get_data("scene_graph", "transfers", []) or []
    scope2 = make_scope(state)
    report2 = run_location(state, scope2)
    calls2: list = []
    original2, wrapped2 = counting_apply(calls2)
    lv.apply_write = wrapped2
    try:
        second = tp.commit_round(scope2, NARRATIVE, state=state)
    finally:
        lv.apply_write = original2
    transfers2 = state.get_data("scene_graph", "transfers", []) or []
    trigger2 = proposal_by_event(scope2, "pc.interaction")
    check("第一轮写入恰好一次",
          len(calls1) == 1 and first.rolled_back is False
          and len(transfers1) == 1,
          brief({"calls": len(calls1), "transfers": transfers1}))
    check("同轮第二次：round_idempotent、零 writer 调用、state 不变",
          (report2.get("write") or {}).get("reason") == "round_idempotent"
          and len(calls2) == 0 and second.committed == []
          and snap(state) == after_first and len(transfers2) == 1
          and trigger2 is not None and trigger2.status == "pending",
          brief({"calls": len(calls2), "write": report2.get("write"),
                 "report2": second.public()}))


def test_switch_default_unchanged() -> None:
    print("-- 开关法：TOOL_TWO_PHASE_ENABLED 缺省仍 0 --")
    check("缺省 two_phase_enabled()=False（location 不等同于全量工具两阶段）",
          tp.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False
          and os.environ.get("TOOL_TWO_PHASE_ENABLED") is None,
          f"env={os.environ.get('TOOL_TWO_PHASE_ENABLED')!r}")


def main() -> int:
    print("Phase 3 location → RoundChangeSet / commit_round：")
    test_location_event_enters_scope_and_commits_once()
    test_user_input_move_only_does_not_write()
    test_commit_failure_rolls_back_and_retries()
    test_same_round_idempotency()
    test_switch_default_unchanged()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
