# -*- coding: utf-8 -*-
"""Phase5c 物品丢失/移除事件验收。


覆盖：
  1. world.entity schema 抽取 KP 输出 item_losses（source=kp_output，
     authority=fact_proposal，quote 必须逐字命中 KP 叙事；user_input 拒绝）；
  2. event_apply 支持 drop_item：已登记且 PC 已持有 → 经 inventory.remove
     移除 possession，实体仍在、归属转 void；未持有/未登记拒绝零写；
  3. 整条 KP 叙事丢失链路：铜牌从 possessions 移除、实体仍在；
  4. 玩家输入提到丢/拿走不触发（schema quote 拒绝 + 叙事-only 抽取）；
  5. 纳入现有单轮单 scope / 单 commit：提案期零写，提交一次同时落
     实体登记与物品丢失，重复提交幂等。

运行：``python -X utf8 -B tests/test_item_loss_event.py``
只用内存 StateStore；不联网、不写存档/日志/__pycache__。
"""
from __future__ import annotations

import asyncio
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

try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import event_apply  # noqa: E402
from coc import inventory  # noqa: E402
from engine import extract_route as er  # noqa: E402
from engine import tool_proposal as tp  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

ITEM_NAME = "铜牌"
LOSS_NARRATIVE = "你摸了摸内袋，铜牌已经不见了。"
LOSS_QUOTE = "铜牌已经不见了"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def brief(value, limit: int = 460) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def snap(state: StateStore) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


class FakeLLM:
    """只回固定 JSON；记录 stream_chat 调用。"""

    def __init__(self, payload) -> None:
        self._raw = (payload if isinstance(payload, str)
                     else json.dumps(payload, ensure_ascii=False))
        self.calls: list[dict] = []

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages]})
        yield {"type": "delta", "text": self._raw}


class NarrativeOnlyLLM:
    """确定性假 LLM：只从【叙事文本】标注丢失，不读【用户本轮话】。"""

    async def stream_chat(self, messages, tools=None, **kwargs):
        user = str((messages[-1] or {}).get("content") or "")
        narrative = user.split("【叙事文本】", 1)[-1]
        item_losses = []
        if ITEM_NAME in narrative and ("不见" in narrative or "丢失" in narrative):
            item_losses.append({"item_name": ITEM_NAME, "quote": LOSS_QUOTE})
        yield {"type": "delta", "text": json.dumps(
            {"mentions": [], "status_changes": [],
             "item_losses": item_losses}, ensure_ascii=False)}


def make_state(*, held: bool = True, registered: bool = True):
    state = StateStore()
    state.register_type("clock")
    state.set_round(1)
    state.set_data("clock", "now",
                   {"day": 1, "slot": "上午", "place": "码头"}, source="test")
    place_id = state.create_entity("place", {"core": {"name": "码头"}},
                                   source="test")
    pc_id = state.create_entity("pc", {"core": {
        "name": "林远", "hp": 10, "hp_max": 12, "san": 50, "san_max": 50,
        "possessions": []}}, source="test")
    item_id = ""
    if registered:
        item_id = state.create_entity(
            "item", {"core": {"name": ITEM_NAME}}, source="test")
        if held:
            pc = state.get_entity(pc_id)
            inventory.add(state, pc, item_id, source="test")
            entity_model.set_placement(
                state, item_id, owner_kind="holder", owner_id=pc_id)
    return state, pc_id, item_id, place_id


def _messages() -> list[dict]:
    return [{"role": "system", "content": "entity extractor"},
            {"role": "user", "content": "kp narrative"}]


def _extract(llm, source, kp_text: str):
    return asyncio.run(er.extract_events(
        llm, source, "world.entity",
        context={"messages": _messages(), "kp_text": kp_text}))


def test_schema_extracts_kp_item_loss_with_quote() -> None:
    print("\n[1] world.entity schema：KP 输出 item_losses + quote 校验")
    payload = {
        "mentions": [{"text": ITEM_NAME, "kind": "item",
                      "importance": "minor"}],
        "status_changes": [],
        "item_losses": [{"item_name": ITEM_NAME, "quote": LOSS_QUOTE}],
    }
    llm = FakeLLM(payload)
    src = er.Source.kp_output(round=1, quote=LOSS_NARRATIVE)
    res = _extract(llm, src, LOSS_NARRATIVE)
    losses = res.metadata.get("item_losses") or []
    check("KP 输出 → item_losses 结构化事件（source=kp_output / "
          "authority=fact_proposal / quote 逐字）",
          res.ok and len(losses) == 1
          and losses[0].get("item_name") == ITEM_NAME
          and er.quote_verbatim(losses[0].get("quote") or "", LOSS_NARRATIVE)
          and src.source_kind == "kp_output"
          and src.authority == "fact_proposal"
          and len(llm.calls) == 1,
          brief({"ok": res.ok, "meta": res.metadata,
                 "error": res.error}))

    player_only = "我把铜牌丢了。"
    narrative2 = "你检查了外套，一切如常。"
    payload2 = {
        "mentions": [],
        "status_changes": [],
        "item_losses": [{"item_name": ITEM_NAME, "quote": player_only}],
    }
    llm2 = FakeLLM(payload2)
    res2 = _extract(llm2, er.Source.kp_output(round=1, quote=narrative2),
                    narrative2)
    rejected = res2.metadata.get("item_losses_rejected") or []
    check("item_losses 的 quote 来自玩家原话（非 KP 叙事）→ schema 拒绝、不进事件",
          res2.ok and not (res2.metadata.get("item_losses") or [])
          and len(rejected) == 1
          and rejected[0].get("reason") == "quote_not_verbatim",
          brief({"meta": res2.metadata}))

    llm_u = FakeLLM(payload)
    res_u = _extract(llm_u, er.Source.user_input(quote=player_only),
                     LOSS_NARRATIVE)
    check("user_input 经 world.entity → authority_denied、零 LLM 调用",
          not res_u.ok and res_u.error == "authority_denied"
          and not res_u.proposals and len(llm_u.calls) == 0,
          f"ok={res_u.ok} error={res_u.error} calls={len(llm_u.calls)}")


def test_event_apply_drop_item_and_zero_write_rejects() -> None:
    print("\n[2] event_apply drop_item：inventory.remove；未持有/未登记零写")
    state, pc_id, item_id, _place = make_state(held=True)
    res = event_apply.apply_event(
        state, {"type": "drop_item", "item_name": ITEM_NAME}, round_no=1)
    pc = state.get_entity(pc_id)
    placement = entity_model.get_placement(state, item_id)
    check("drop_item 成功：possessions 移除 / 实体仍在 / 归属 void",
          res.get("ok") is True and res.get("applied") is True
          and ITEM_NAME not in inventory.names(state, pc)
          and item_id not in inventory.ids(pc)
          and state.get_entity(item_id) is not None
          and (state.get_entity(item_id) or {}).get("type") == "item"
          and placement.get("owner_kind") == "void"
          and placement.get("owner_id") == ""
          and placement.get("scene_id") == "",
          brief({"result": res, "poss": inventory.ids(pc),
                 "placement": placement}))

    state_u, _pcu, _iu, _pu = make_state(held=True, registered=False)
    before_u = snap(state_u)
    res_u = event_apply.apply_event(
        state_u, {"type": "drop_item", "item_name": ITEM_NAME}, round_no=1)
    check("drop_item 未登记 → item_not_registered、零写入",
          res_u.get("ok") is False
          and res_u.get("reason") == "item_not_registered"
          and snap(state_u) == before_u,
          brief({"result": res_u}))

    state_n, pc_n, item_n, _pn = make_state(held=False, registered=True)
    before_n = snap(state_n)
    res_n = event_apply.apply_event(
        state_n, {"type": "drop_item", "item_name": ITEM_NAME}, round_no=1)
    pc_n_now = state_n.get_entity(pc_n)
    check("drop_item 未持有 → not_owned、零写入",
          res_n.get("ok") is False
          and res_n.get("reason") == "not_owned"
          and snap(state_n) == before_n
          and not inventory.owns(pc_n_now, item_n),
          brief({"result": res_n}))


def test_kp_narrative_loss_removes_possession() -> None:
    print("\n[3] KP 叙事丢失 → 铜牌从 possessions 移除、实体仍在")
    state, pc_id, item_id, _place = make_state(held=True)
    narrative = "你摸了摸内袋，铜牌已经不见了。"
    payload = {
        "mentions": [{"text": ITEM_NAME, "kind": "item",
                      "importance": "minor"}],
        "status_changes": [],
        "item_losses": [{"item_name": ITEM_NAME, "quote": LOSS_QUOTE}],
    }
    scanner = entity_scan.EntityMentionScanner(llm=FakeLLM(payload))
    report = asyncio.run(scanner.scan_and_apply(
        state, narrative, round_no=1, known=None,
        player_input="我检查内袋。", bus=None))
    pc = state.get_entity(pc_id)
    rows = report.get("item_losses") or []
    check("KP 叙事丢失：possessions 不再含铜牌、item 实体仍在",
          item_id not in inventory.ids(pc)
          and state.get_entity(item_id) is not None
          and report.get("counts", {}).get("item_loss_applied") == 1
          and len(rows) == 1 and rows[0].get("action") == "applied"
          and rows[0].get("item_name") == ITEM_NAME,
          brief({"counts": report.get("counts"), "rows": rows,
                 "poss": inventory.ids(pc),
                 "entity": state.get_entity(item_id)}))


def test_player_input_does_not_trigger_loss() -> None:
    print("\n[4] 玩家输入提丢/拿走 → 不触发物品丢失")
    state, pc_id, item_id, _place = make_state(held=True)
    # (a) 忠实抽取只读【叙事文本】；玩家原话里的“丢了”不作为事实
    scanner = entity_scan.EntityMentionScanner(llm=NarrativeOnlyLLM())
    report = asyncio.run(scanner.scan_and_apply(
        state, "你检查了外套，一切如常。", round_no=1, known=None,
        player_input="我把铜牌丢了。", bus=None))
    pc = state.get_entity(pc_id)
    check("玩家原话含“丢了”但 KP 叙事无丢失 → 零丢失事件、possessions 保留",
          item_id in inventory.ids(pc)
          and not (report.get("item_losses") or [])
          and report.get("counts", {}).get("item_loss_applied", 0) == 0,
          brief({"counts": report.get("counts"),
                 "rows": report.get("item_losses"),
                 "poss": inventory.ids(pc)}))

    # (b) 即使抽取器把玩家原话当 quote 输出，schema quote 校验也拒绝
    state2, pc2, item2, _place2 = make_state(held=True)
    bad_payload = {
        "mentions": [],
        "status_changes": [],
        "item_losses": [{"item_name": ITEM_NAME, "quote": "我把铜牌丢了"}],
    }
    scanner2 = entity_scan.EntityMentionScanner(llm=FakeLLM(bad_payload))
    report2 = asyncio.run(scanner2.scan_and_apply(
        state2, "你检查了外套，一切如常。", round_no=1, known=None,
        player_input="我把铜牌丢了。", bus=None))
    pc2_now = state2.get_entity(pc2)
    check("抽取器误把玩家原话作 quote → quote 拒绝、零移除",
          item2 in inventory.ids(pc2_now)
          and not (report2.get("item_losses_applied") or [])
          and report2.get("counts", {}).get("item_loss_rejected") == 1
          and report2.get("counts", {}).get("item_loss_applied", 0) == 0,
          brief({"counts": report2.get("counts"),
                 "rows": report2.get("item_losses"),
                 "poss": inventory.ids(pc2_now)}))


def test_single_scope_single_commit_with_entity_write() -> None:
    print("\n[5] 单轮单 scope / 单 commit：实体登记 + 物品丢失同批提交")
    state, pc_id, item_id, _place = make_state(held=True)
    narrative = "你发现铜牌已经不见了，桌上多了一只铜哨。"
    payload = {
        "mentions": [{"text": "铜哨", "kind": "item",
                      "importance": "minor"}],
        "status_changes": [],
        "item_losses": [{"item_name": ITEM_NAME, "quote": LOSS_QUOTE}],
    }
    scope = tp.ProposalScope(session_id="s-item-loss", round_no=1,
                             state=state, rules=None)
    calls: list[int] = []
    original_commit = tp.commit_round

    def counting_commit(*args, **kwargs):
        calls.append(1)
        return original_commit(*args, **kwargs)

    tp.commit_round = counting_commit
    try:
        report = asyncio.run(entity_scan.EntityMentionScanner(
            llm=FakeLLM(payload)).scan_and_apply(
                state, narrative, round_no=1, known=None,
                player_input="我摸了摸口袋。", bus=None, scope=scope))
        pc_before = state.get_entity(pc_id)
        pre_ok = (
            len(calls) == 0
            and scope.status == "open"
            and len(scope.proposals) == 1
            and report.get("proposed") is True
            and item_id in inventory.ids(pc_before)
            and state.find_entity_by_name("铜哨") is None
        )
        before_snap = snap(state)
        commit = tp.commit_round(scope, narrative, state=state)
        calls_after_commit = len(calls)
        after_snap = snap(state)
        again = tp.commit_round(scope, narrative, state=state)
        calls_after_again = len(calls)
    finally:
        tp.commit_round = original_commit

    pc_after = state.get_entity(pc_id)
    writers = [w for receipt in (commit.committed or [])
               for w in (receipt.writes or [])
               if str(w.get("op") or "") == "apply_entity_scan"]
    result = (writers[0].get("result") if writers else {}) or {}
    check("提案期零写：铜牌仍在 possessions、铜哨未登记、scope 仍 open",
          pre_ok,
          brief({"calls": calls, "status": scope.status,
                 "props": len(scope.proposals),
                 "poss": inventory.ids(pc_before)}))
    check("一次 commit 同时落实体登记 + 物品丢失（同 scope 单提案）",
          calls_after_commit == 1
          and commit.rolled_back is False
          and len(commit.committed) == 1
          and len(scope.proposals) == 1
          and str(scope.proposals[0].event_type) == "world.entity"
          and scope.status == "committed"
          and state.find_entity_by_name("铜哨") is not None
          and item_id not in inventory.ids(pc_after)
          and state.get_entity(item_id) is not None
          and result.get("counts", {}).get("item_loss_applied") == 1,
          brief({"calls": calls_after_commit,
                 "result_counts": result.get("counts"),
                 "poss": inventory.ids(pc_after),
                 "commit_error": commit.error}))
    check("重复提交幂等：返回原报告、状态不再变化（不二次写）",
          again is commit and snap(state) == after_snap
          and calls_after_again == calls_after_commit + 1
          and len(commit.committed) == 1,
          brief({"same": again is commit, "calls": calls,
                 "committed": len(commit.committed)}))


def main() -> int:
    print("Phase5c 物品丢失/移除事件：")
    test_schema_extracts_kp_item_loss_with_quote()
    test_event_apply_drop_item_and_zero_write_rejects()
    test_kp_narrative_loss_removes_possession()
    test_player_input_does_not_trigger_loss()
    test_single_scope_single_commit_with_entity_write()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n物品丢失/移除事件 · {passed}/{total} 通过")
    if passed != total:
        print("失败项：")
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  - {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
