# -*- coding: utf-8 -*-
"""Phase 5 验收：entity_scan 写面迁入 RoundChangeSet / commit_round。

  1. 扫描结果生成 world.entity 事件提案（fact_proposal，kp_output）进入本轮
     ProposalScope（RoundChangeSet）；
  2. 提交前零状态写入、state_hash 不变；apply_mentions 及登记/别名/槽位/
     mention_log/状态变化只在提交阶段执行一次；
  3. 提交后登记/别名/槽位/mention_log/状态变化符合原语义；报告回填；
  4. 提交失败整批回滚、同 scope 可重试；同轮幂等（重复提交/重入不二次写）；
  5. fact-only：用户输入不能产实体事实；用户输入单独提到实体不登记；
  6. game_loop：entity_scan 提案在 pre_persist 实体扫描钩子后经同一
     commit_round 提交一次，后续同相钩子（2.1+）能读到本轮实体写入；
  7. 复用现有 ProposalScope/commit_round，不新建事务层；不改其他 flag 默认。

运行：``python -X utf8 -B tests/test_entity_scan_round_changeset.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine import tool_proposal as tp              # noqa: E402
from engine.game_loop import Engine, HookContext    # noqa: E402
from engine.round_stage import StageRegistry        # noqa: E402
from engine.state_store import StateStore           # noqa: E402
from engine.tool_gateway import ToolGateway         # noqa: E402
from coc import entity_model                        # noqa: E402
from coc import entity_scan                         # noqa: E402
from coc import status as _status                   # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SID = "s-entity-phase5"
ROUND = 1
NARRATIVE = "周叔擦着杯子，是茶馆掌柜。桌上放着一只铁盒。林远中了毒。"
PAYLOAD = {
    "mentions": [
        {"text": "周叔", "kind": "person", "importance": "minor",
         "alias_of": "老周", "identity_slot": "茶馆掌柜",
         "slot_evidence": "是茶馆掌柜"},
        {"text": "铁盒", "kind": "item", "importance": "minor"},
    ],
    "status_changes": [
        {"code": "中毒", "kind": "condition", "value": True,
         "quote": "林远中了毒"},
    ],
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 420) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


class FakeLLM:
    """只回固定 scan JSON；记录每次 stream_chat 调用。"""

    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False)
        self.calls: list[list[dict]] = []

    async def stream_chat(self, messages, tools=None, **_kwargs):
        self.calls.append([dict(m) for m in (messages or [])])
        yield {"type": "delta", "text": self._raw}


class NarrativeOnlyLLM:
    """只在【叙事文本】段标注物品的确定性假 LLM（不读用户原话）。"""

    ITEM_NAME = "铜钥匙"

    async def stream_chat(self, messages, tools=None, **_kwargs):
        user = str((messages[-1] or {}).get("content") or "")
        narrative = user.split("【叙事文本】", 1)[-1]
        mentions = []
        if self.ITEM_NAME in narrative:
            mentions.append({"text": self.ITEM_NAME, "kind": "item",
                             "importance": "minor"})
        yield {"type": "delta", "text": json.dumps(
            {"mentions": mentions, "status_changes": []},
            ensure_ascii=False)}


class FakeBus:
    def __init__(self) -> None:
        self.traces: list[tuple] = []

    def trace(self, module, event, detail="") -> None:
        self.traces.append((module, event, detail))

    def is_enabled(self, _name: str) -> bool:
        return True


def make_state(round_no: int = ROUND):
    state = StateStore()
    state.set_round(round_no)
    state.register_type("clock", 1, "测试用 clock")
    state.register_type("extraction", 1, "测试用 extraction")
    state.create_entity(
        "pc", {"core": {"name": "林远", "hp": 10, "hp_max": 12}},
        source="test", round_no=0)
    place_id = state.create_entity(
        "place", {"core": {"name": "书房"}}, source="test", round_no=0)
    entity_scan.set_scene_active(state, place_id, round_no)
    npc_id = state.create_entity(
        "npc", {"core": {"name": "老周"}}, source="test", round_no=0)
    return state, place_id, npc_id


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


def state_hash(state: StateStore) -> str:
    return hashlib.sha256(snap(state).encode("utf-8")).hexdigest()


def make_scope(state: StateStore, *, round_no: int = ROUND,
               sid: str = SID) -> tp.ProposalScope:
    return tp.ProposalScope(session_id=sid, round_no=round_no,
                            state=state, rules=None)


def entity_props(scope) -> list:
    return [p for p in (getattr(scope, "proposals", ()) or ())
            if str(getattr(p, "event_type", "") or "") == "world.entity"]


def counting_apply(calls: list):
    original = entity_scan.apply_mentions

    def wrapped(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    return original, wrapped


def alias_entries(state, entity_id: str) -> list[dict]:
    return [e for e in entity_model.list_entries(state, entity_id)
            if e.get("kind") == "alias"]


def run_scan(state, payload: dict, scope, *, text: str = NARRATIVE,
             round_no: int = ROUND, player_input: str = ""):
    scanner = entity_scan.EntityMentionScanner(llm=FakeLLM(payload))
    return asyncio.run(scanner.scan_and_apply(
        state, text, round_no, known=[], player_input=player_input,
        scope=scope))


# ============================================================
# T1/T2 事件进 RoundChangeSet；提交前零写；apply 只在提交阶段一次
# ============================================================
def test_proposal_precommit_zero_write_and_commit_once() -> None:
    print("-- 事件进 RoundChangeSet；提交前零写；apply 只一次 --")
    state, _place, npc_id = make_state()
    scope = make_scope(state)
    before = snap(state)
    before_hash = state_hash(state)
    calls: list = []
    original, wrapped = counting_apply(calls)
    entity_scan.apply_mentions = wrapped
    try:
        rep = run_scan(state, PAYLOAD, scope)
        props = entity_props(scope)
        prop = props[0] if props else None
        check("扫描后生成 world.entity 事件提案（仅登记，不写状态）",
              rep.get("proposed") is True
              and rep.get("proposal_id") == (prop.proposal_id if prop else "")
              and len(props) == 1
              and prop is not None
              and prop.source_kind == "kp_output"
              and prop.authority == "fact_proposal"
              and prop.writer == "engine"
              and prop.merge_key == (ROUND, "entity", "scan")
              and [op.get("op") for op in prop.ops]
              == ["apply_entity_scan"]
              and prop.status == "proposed"
              and prop.receipt is None,
              brief(prop.public() if prop else rep))
        check("提案带逐字叙事证据（active narrative_quote，不补造）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "narrative_quote"
              and prop.evidence[0].status == "active"
              and prop.evidence[0].quote
              == NARRATIVE[:entity_scan.MAX_TEXT_CHARS],
              brief([a.public() for a in (prop.evidence if prop else [])]))
        check("提交前零写：apply_mentions 0 次 / state_hash 不变",
              len(calls) == 0 and snap(state) == before
              and state_hash(state) == before_hash,
              brief({"apply_calls": len(calls),
                     "state_changed": snap(state) != before}))
        check("提交前无实体/别名/槽位/mention_log/状态/报告写入",
              state.find_entity_by_name("铁盒") is None
              and alias_entries(state, npc_id) == []
              and entity_model.get_slot_binding(state, "茶馆掌柜") is None
              and entity_scan.get_mention_log(state) == []
              and _status.has_status(state, "中毒") is False
              and state.get_data("entity_scan", "last") is None,
              brief({"item": state.find_entity_by_name("铁盒"),
                     "aliases": alias_entries(state, npc_id),
                     "log": entity_scan.get_mention_log(state),
                     "report": state.get_data("entity_scan", "last")}))

        commit_rep = tp.commit_round(scope, NARRATIVE, state=state)
        receipt = commit_rep.committed[0] if commit_rep.committed else None
        result = {}
        if receipt is not None and receipt.writes:
            result = receipt.writes[0].get("result") or {}
        check("提交阶段 apply_mentions 只调用一次；回执 fact_proposal/kp_output",
              len(calls) == 1
              and commit_rep.rolled_back is False
              and len(commit_rep.committed) == 1
              and receipt is not None
              and receipt.source_kind == "kp_output"
              and receipt.authority == "fact_proposal"
              and receipt.event_type == "world.entity"
              and [w.get("op") for w in receipt.writes]
              == ["apply_entity_scan"]
              and result.get("counts", {}).get("created") == 1
              and result.get("counts", {}).get("llm_alias") == 1
              and result.get("counts", {}).get("slot_bound") == 1
              and result.get("counts", {}).get("status_change_applied") == 1,
              brief({"calls": len(calls),
                     "report": commit_rep.public()}))
        item = state.find_entity_by_name("铁盒")
        aliases = alias_entries(state, npc_id)
        slot = entity_model.get_slot_binding(state, "茶馆掌柜")
        log = entity_scan.get_mention_log(state)
        saved = state.get_data("entity_scan", "last", {}) or {}
        check("提交后原语义：实体/别名/槽位/mention_log/状态变化齐备",
              item is not None
              and [e.get("content") for e in aliases] == ["周叔"]
              and slot is not None
              and slot.get("entity_id") == npc_id
              and slot.get("status") == "bound"
              and {row.get("name") for row in log} >= {"周叔", "铁盒"}
              and _status.has_status(state, "中毒", kind="condition") is True,
              brief({"item": item, "aliases": aliases, "slot": slot,
                     "log": log}))
        check("提交后报告落盘：last 含 round/计数（commit 回填见 game_loop）",
              saved.get("round") == ROUND
              and saved.get("counts", {}).get("created") == 1
              and snap(state) != before,
              brief({"saved_round": saved.get("round"),
                     "counts": saved.get("counts")}))
        prop = entity_props(scope)[0]
        check("提交后提案状态 committed + 回执挂载",
              prop.status == "committed"
              and prop.receipt is not None
              and prop.receipt.receipt_id == receipt.receipt_id,
              brief(prop.public()))
    finally:
        entity_scan.apply_mentions = original


# ============================================================
# T3 同轮幂等：重复提交 / 同 scope 重入不二次写
# ============================================================
def test_same_round_idempotency() -> None:
    print("-- 同轮幂等：重复 commit / 同 scope 重入不二次写 --")
    state, _place, _npc = make_state()
    scope = make_scope(state)
    run_scan(state, PAYLOAD, scope)
    first = tp.commit_round(scope, NARRATIVE, state=state)
    after_first = snap(state)
    before_count = len(state.list_entities(only_world=False))
    calls: list = []
    original, wrapped = counting_apply(calls)
    entity_scan.apply_mentions = wrapped
    try:
        again = tp.commit_round(scope, NARRATIVE, state=state)
        check("同 scope 重复 commit：返回原报告、apply 0 次、state 不变",
              again is first
              and len(calls) == 0
              and snap(state) == after_first
              and len(state.list_entities(only_world=False)) == before_count,
              brief({"same_report": again is first, "calls": len(calls)}))
        rep2 = run_scan(state, PAYLOAD, scope)
        check("同 scope 重入扫描：already_proposed、不新增提案、不二次写",
              rep2.get("already_proposed") is True
              and len(calls) == 0
              and len(entity_props(scope)) == 1
              and snap(state) == after_first
              and _status.has_status(state, "中毒", kind="condition") is True,
              brief({"rep2": rep2.get("already_proposed"),
                     "props": len(entity_props(scope)),
                     "calls": len(calls)}))
    finally:
        entity_scan.apply_mentions = original


# ============================================================
# T4 提交失败：整批回滚快照；同 scope 重试成功且只写一次
# ============================================================
def test_commit_failure_rolls_back_and_retries() -> None:
    print("-- 提交失败恢复快照 + 同 scope 重试 --")
    state, _place, npc_id = make_state()
    scope = make_scope(state)
    run_scan(state, PAYLOAD, scope)
    before = snap(state)
    original = entity_scan.apply_mentions

    def boom(*args, **kwargs):
        original(*args, **kwargs)      # 先真实写入，再模拟提交失败
        raise RuntimeError("simulated_entity_apply_failure")

    entity_scan.apply_mentions = boom
    try:
        failed = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        entity_scan.apply_mentions = original
    prop = entity_props(scope)[0] if entity_props(scope) else None
    check("失败：rolled_back / 快照恢复 / 回执清空 / 提案回退",
          failed.rolled_back is True
          and "RuntimeError: simulated_entity_apply_failure" in failed.error
          and len(failed.committed) == 0
          and snap(state) == before
          and scope.status == "open" and scope.receipts == {}
          and prop is not None and prop.status == "proposed"
          and prop.receipt is None
          and state.find_entity_by_name("铁盒") is None
          and alias_entries(state, npc_id) == []
          and entity_scan.get_mention_log(state) == []
          and _status.has_status(state, "中毒") is False,
          brief({"report": failed.public(),
                 "prop": prop.public() if prop else None,
                 "log": entity_scan.get_mention_log(state)}))
    calls: list = []
    original2, wrapped = counting_apply(calls)
    entity_scan.apply_mentions = wrapped
    try:
        retry = tp.commit_round(scope, NARRATIVE, state=state)
    finally:
        entity_scan.apply_mentions = original2
    check("重试成功且只写一次；状态/回执/报告补齐",
          retry.rolled_back is False and len(calls) == 1
          and len(retry.committed) == 1
          and state.find_entity_by_name("铁盒") is not None
          and [e.get("content") for e in alias_entries(state, npc_id)]
          == ["周叔"]
          and _status.has_status(state, "中毒", kind="condition") is True
          and prop is not None and prop.status == "committed",
          brief({"calls": len(calls), "report": retry.public()}))


# ============================================================
# T5 fact-only：用户输入不能产实体事实；用户输入单独提到实体不登记
# ============================================================
def test_fact_only_and_user_input_no_entity_fact() -> None:
    print("-- fact-only：用户输入 proposal 不产实体事实 --")
    state, _place, _npc = make_state()
    scope = make_scope(state, sid="s-user")
    user_text = "你看到一只用户造物。"
    builder = tp.ProposalBuilder(
        scope, tool="world.entity", intent_id="user:1",
        args={"round": ROUND, "mentions": [], "status_changes": []},
        writer="engine", call_seq=0, draft_text=user_text,
        source_kind=tp.SOURCE_USER_INPUT, event_type="world.entity")
    builder.add_evidence(user_text)
    builder.apply_entity_scan({
        "round": ROUND, "narrative_text": user_text,
        "player_input": user_text,
        "report": {"mentions": [{"text": "用户造物", "kind": "item",
                                 "importance": "minor"}],
                   "status_changes": []},
        "known": [], "candidates": {}})
    prop = builder.build()
    scope.add_proposal(prop)
    before = snap(state)
    rep = tp.commit_round(scope, user_text, state=state)
    check("user_input + apply_entity_scan op：提交拒绝（entity_fact_authority_required）",
          rep.rolled_back is True
          and "entity_fact_authority_required" in rep.error
          and state.find_entity_by_name("用户造物") is None
          and snap(state) == before
          and len(rep.committed) == 0,
          brief({"report": rep.public(),
                 "item": state.find_entity_by_name("用户造物")}))

    # 用户原话含物品名、KP 叙事不含 → 零登记（抽取只读 KP 叙事）
    state2, _p2, _n2 = make_state()
    scanner = entity_scan.EntityMentionScanner(llm=NarrativeOnlyLLM())
    rep2 = asyncio.run(scanner.scan_and_apply(
        state2, "你环顾书房，四下一切如常。", ROUND,
        known=None, player_input="我抓起桌上的铜钥匙塞进外套内袋。",
        bus=None))
    items = [e for e in state2.list_entities(only_world=False)
             if e.get("type") == "item"]
    check("用户输入单独提到实体 → 不登记、零 created",
          state2.find_entity_by_name("铜钥匙") is None
          and items == []
          and not (rep2.get("created") or [])
          and rep2.get("counts", {}).get("created", 0) == 0,
          brief({"created": rep2.get("created"),
                 "items": items, "error": rep2.get("error")}))


# ============================================================
# T6 game_loop：pre_persist 钩子后同一 commit_round 提交一次；
#    后续 2.1 钩子读到本轮实体写入；提交后回填报告
# ============================================================
def test_game_loop_pre_persist_commit_order_and_backfill() -> None:
    print("-- game_loop：实体提案提交在 2.0 之后、2.1 之前；报告回填 --")
    state, _place, _npc = make_state()
    bus = FakeBus()
    gateway = ToolGateway()
    scope = make_scope(state, sid="s-entity-loop")
    seen: list[dict] = []

    def probe_hook(ctx):
        ent = ctx.state.find_entity_by_name("铁盒")
        seen.append({
            "entity": bool(ent),
            "log": len(entity_scan.get_mention_log(ctx.state)),
            "aliases": len(alias_entries(ctx.state, _npc)),
        })
        return None

    engine = object.__new__(Engine)
    engine.state = state
    engine.rules = None
    engine.gateway = gateway
    engine.llm = None
    engine.bus = bus
    engine._entity_scan_scope = scope
    engine._entity_scan_commit_attempted = False
    engine._last_entity_scan_report = None
    engine._location_scope = None
    engine._stage_hooks = {"pre_persist": []}
    engine._stage_registry = StageRegistry()
    engine.add_stage_hook("pre_persist", entity_scan.entity_scan_hook, 2.0)
    engine.add_stage_hook("pre_persist", probe_hook, 2.1)
    ctx = HookContext(
        state=state, rules=None, gateway=gateway, llm=None, bus=bus,
        services={}, fact_sheet_builder=None, session_id="s-entity-loop",
        saves_dir="", player_input="", round_no=ROUND, is_ooc=False,
        is_start=False, round_text=NARRATIVE, messages=[], llm_calls=0,
        proposal_scope=None, entity_scan_scope=scope,
        entity_scan_report=None)

    old_scan = getattr(config, "ENTITY_SCAN_ENABLED", None)
    old_scanner = entity_scan.scanner
    old_router = os.environ.get("INTENT_ROUTER")
    fake_scanner = entity_scan.EntityMentionScanner(llm=FakeLLM(PAYLOAD))
    calls: list = []
    original, wrapped = counting_apply(calls)
    entity_scan.apply_mentions = wrapped
    entity_scan.scanner = lambda: fake_scanner
    config.ENTITY_SCAN_ENABLED = True
    os.environ["INTENT_ROUTER"] = "0"
    before = snap(state)
    try:
        async def _run():
            async for _ev in engine._pre_persist_with_entity_commit(
                    ctx, "s-entity-loop", ROUND):
                pass
        asyncio.run(_run())
    finally:
        entity_scan.apply_mentions = original
        entity_scan.scanner = old_scanner
        if old_scan is None:
            try:
                delattr(config, "ENTITY_SCAN_ENABLED")
            except AttributeError:
                pass
        else:
            config.ENTITY_SCAN_ENABLED = old_scan
        if old_router is None:
            os.environ.pop("INTENT_ROUTER", None)
        else:
            os.environ["INTENT_ROUTER"] = old_router

    final = ctx.entity_scan_report or {}
    saved = state.get_data("entity_scan", "last", {}) or {}
    check("2.0 之后、2.1 之前实体已提交一次；后续钩子读到本轮写入",
          len(seen) == 1
          and seen[0].get("entity") is True
          and seen[0].get("log", 0) >= 2
          and seen[0].get("aliases", 0) == 1
          and len(calls) == 1
          and scope.status == "committed"
          and snap(state) != before,
          brief({"seen": seen, "calls": len(calls),
                 "scope_status": scope.status}))
    check("提交后回填报告：ctx/engine/state 三处一致且含 commit",
          final.get("round") == ROUND
          and (final.get("commit") or {}).get("committed") == 1
          and (final.get("counts") or {}).get("created") == 1
          and engine._last_entity_scan_report is not None
          and engine._last_entity_scan_report.get("round") == ROUND
          and saved.get("round") == ROUND
          and (saved.get("commit") or {}).get("committed") == 1
          and saved.get("counts", {}).get("created") == 1,
          brief({"ctx_report": final.get("commit"),
                 "saved_commit": saved.get("commit"),
                 "saved_counts": saved.get("counts")}))
    check("提交后补发 scan trace（不丢失 hook 观测面）",
          any(m == entity_scan.MODULE_NAME and ev == "scan"
              for m, ev, _d in bus.traces),
          brief(bus.traces))


def main() -> int:
    print("Phase 5 entity_scan → RoundChangeSet / commit_round：")
    test_proposal_precommit_zero_write_and_commit_once()
    test_same_round_idempotency()
    test_commit_failure_rolls_back_and_retries()
    test_fact_only_and_user_input_no_entity_fact()
    test_game_loop_pre_persist_commit_order_and_backfill()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    if passed != total:
        for _n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {_n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
