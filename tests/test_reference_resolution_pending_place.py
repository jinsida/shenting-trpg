# -*- coding: utf-8 -*-
"""实体指代解析层 · pending place 语境关联转正 + deferred replay

  1. 语境 mention「缺口边」→ pending「坡脊南端缺口」→ 创建 place、写 alias、
     标 resolved、报告 candidate_links（pending promotion）；
  2. deferred note_location 仍走统一入口 replay_deferred 可重放；
  3. 无证据不创建、保持 pending、记 rejected；
  4. 既有同名 place 不重复创建；
  5. 旧 B 逐字门（pending place 名出现在叙事）不回归。

运行：``python -X utf8 -B tests/test_reference_resolution_pending_place.py``

边界（不做）：不改 fact/adjudication；不跑 50；不打包；不碰 8000。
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

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许内存产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeLLM:
    """只回固定 JSON 的判定桩。"""

    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False)

    async def stream_chat(self, messages, tools=None, **_kwargs):
        yield {"type": "delta", "text": self._raw}


def _new_state(round_no: int = 1) -> StateStore:
    state = StateStore()
    state.set_round(round_no)
    state.register_type("extraction", 1, "测试用 extraction")
    return state


def _pending(temp_id: str, name: str, etype: str) -> dict:
    row = {"id": temp_id, "round": 1, "kind": "pending_entity",
           "name": name, "etype": etype, "brief": "",
           "status": "pending", "refs": 0}
    if etype == "place":
        row["place_type"] = "room"
    return row


def _entities_named(state: StateStore, name: str) -> list[dict]:
    out = []
    for e in state.list_entities(only_world=False):
        core = ((e.get("data") or {}).get("core") or {})
        if core.get("name") == name:
            out.append(e)
    return out


def _alias_contents(state: StateStore, eid: str) -> list[str]:
    return [str(r.get("content") or "")
            for r in entity_model.list_entries(state, eid)
            if r.get("kind") == "alias"]


def _run(coro):
    return asyncio.run(coro)


def _place_payload(temp_id: str, mention: str = "缺口边") -> dict:
    return {"mentions": [{
        "text": mention, "kind": "place", "candidate_id": temp_id,
        "importance": "minor", "place_type": "room"}]}


def main() -> int:
    print("实体指代解析层 · pending place：")

    # ---- 1. 语境「缺口边」→ pending「坡脊南端缺口」→ 创建/alias/resolved ----
    state1 = _new_state(round_no=8)
    state1.set_data("extraction", "temp", [
        _pending("temp_1", "坡脊南端缺口", "place")], source="test")
    before1 = sorted(e["id"] for e in state1.list_entities(only_world=False))
    scanner1 = entity_scan.EntityMentionScanner(
        llm=_FakeLLM(_place_payload("temp_1")))
    rep1 = _run(scanner1.scan_and_apply(
        state1, "他们停在坡脊南端的缺口边，风雪灌了进来。",
        round_no=8, player_input="", bus=None))
    row1 = (rep1.get("mentions") or [{}])[0]
    temp1 = (state1.get_data("extraction", "temp", []) or [{}])[0]
    hits1 = _entities_named(state1, "坡脊南端缺口")
    after1 = sorted(e["id"] for e in state1.list_entities(only_world=False))
    check("pending place 语境关联 → 创建 place 实体",
          len(hits1) == 1 and hits1[0].get("type") == "place"
          and len(before1) + 1 == len(after1)
          and row1.get("action") == "candidate_place_promoted"
          and row1.get("entity_id") == (hits1[0].get("id") if hits1 else ""),
          f"row={row1!r} hits={hits1!r} before={before1} after={after1}")
    eid1 = hits1[0].get("id") if hits1 else ""
    check("写 alias：mention「缺口边」挂到新 place",
          "缺口边" in _alias_contents(state1, eid1)
          and row1.get("alias_written") is True,
          f"aliases={_alias_contents(state1, eid1)!r} row={row1!r}")
    check("temp 标 resolved + entity_id + resolved_round",
          temp1.get("status") == "resolved"
          and temp1.get("entity_id") == eid1
          and temp1.get("resolved_round") == 8,
          repr(temp1))
    links1 = rep1.get("candidate_links") or []
    check("报告 candidate_links 记 pending promotion",
          len(links1) == 1
          and links1[0].get("candidate_id") == "temp_1"
          and links1[0].get("temp_id") == "temp_1"
          and links1[0].get("candidate_status") == "pending"
          and links1[0].get("action") == "promoted_place"
          and links1[0].get("entity_id") == eid1
          and links1[0].get("created") is True
          and links1[0].get("resolved") is True
          and rep1.get("counts", {}).get("candidate_place_promoted") == 1,
          f"links={links1!r} counts={rep1.get('counts')!r}")
    check("新 place 可被 known_entities 读回（名 + alias 闭环）",
          any(k.get("id") == eid1 and k.get("name") == "坡脊南端缺口"
              and "缺口边" in (k.get("aliases") or [])
              for k in entity_scan.known_entities(state1)),
          repr(entity_scan.known_entities(state1)))

    # ---- 2. deferred note_location 统一入口重放 ----
    old_scan = getattr(config, "ENTITY_SCAN_ENABLED", False)
    config.ENTITY_SCAN_ENABLED = True
    try:
        state2 = _new_state(round_no=9)
        state2.set_data("extraction", "temp", [
            _pending("temp_1", "坡脊南端缺口", "place")], source="test")
        gw = ToolGateway()
        called = {"n": 0}

        def note_location(args):
            """假 gen__note_location：place 未登记 → place_not_registered。"""
            place = str(args.get("place") or "")
            ok = any(e.get("type") == "place"
                     and ((e.get("data") or {}).get("core") or {})
                     .get("name") == place
                     for e in state2.list_entities(only_world=False))
            if not ok:
                return {"updated": False, "allowed": False,
                        "status": "rejected",
                        "reason": "place_not_registered"}
            called["n"] += 1
            return {"updated": True, "place": place}

        gw.register_tool(
            "gen__note_location", "测试用地点锚定",
            {"type": "object",
             "properties": {"place": {"type": "string"}}},
            note_location, source="trunk")
        first = _run(gw.execute(
            "gen__note_location", {"place": "坡脊南端缺口"}))
        check("准备：未登记时工具拒绝并入延迟队列",
              first.get("reason") == "place_not_registered"
              and len(getattr(gw, "_deferred", [])) == 1,
              f"first={first!r}")
        scanner2 = entity_scan.EntityMentionScanner(
            llm=_FakeLLM(_place_payload("temp_1")))
        rep2 = _run(scanner2.scan_and_apply(
            state2, "他们停在坡脊南端的缺口边。", round_no=9,
            known=[], player_input="", bus=None, gateway=gw))
        replay = rep2.get("deferred_replay") or {}
        replay_rows = replay.get("results") or []
        temp2 = (state2.get_data("extraction", "temp", []) or [{}])[0]
        check("全链路：pending place 转正并 resolved",
              len(_entities_named(state2, "坡脊南端缺口")) == 1
              and temp2.get("status") == "resolved"
              and bool(temp2.get("entity_id")),
              f"temp={temp2!r}")
        check("统一 deferred replay：note_location 重放成功",
              replay.get("attempted") == 1
              and replay.get("succeeded") == 1
              and replay.get("failed") == 0
              and len(replay_rows) == 1
              and replay_rows[0].get("tool") == "gen__note_location"
              and replay_rows[0].get("ok") is True
              and (replay_rows[0].get("result") or {}).get("updated") is True
              and called["n"] == 1,
              f"replay={replay!r} called={called!r}")
        again = _run(gw.replay_deferred())
        check("队列已清空（同一轮不重复重放）",
              again.get("attempted") == 0, repr(again))
    finally:
        config.ENTITY_SCAN_ENABLED = old_scan

    # ---- 3. 无证据（mention 不在叙事）→ 不创建、保持 pending、rejected ----
    state3 = _new_state(round_no=10)
    state3.set_data("extraction", "temp", [
        _pending("temp_1", "坡脊南端缺口", "place")], source="test")
    scanner3 = entity_scan.EntityMentionScanner(
        llm=_FakeLLM(_place_payload("temp_1")))
    rep3 = _run(scanner3.scan_and_apply(
        state3, "他们停在原地，谁也没有动。", round_no=10,
        player_input="", bus=None))
    row3 = (rep3.get("mentions") or [{}])[0]
    temp3 = (state3.get_data("extraction", "temp", []) or [{}])[0]
    check("无逐字证据 → 不创建 place、保持 pending、rejected",
          row3.get("action") == "candidate_rejected"
          and row3.get("candidate_reject_reason") == "no_evidence"
          and temp3.get("status") == "pending"
          and not _entities_named(state3, "坡脊南端缺口")
          and len(rep3.get("candidate_rejected") or []) == 1,
          f"row={row3!r} temp={temp3!r} rej={rep3.get('candidate_rejected')!r}")

    # ---- 4. 既有同名 place 不重复创建 ----
    state4 = _new_state(round_no=11)
    existing4 = state4.create_entity(
        "place", {"core": {"name": "坡脊南端缺口"}},
        source="test", round_no=0)
    state4.set_data("extraction", "temp", [
        _pending("temp_1", "坡脊南端缺口", "place")], source="test")
    before4 = sorted(e["id"] for e in state4.list_entities(only_world=False))
    scanner4 = entity_scan.EntityMentionScanner(
        llm=_FakeLLM(_place_payload("temp_1")))
    rep4 = _run(scanner4.scan_and_apply(
        state4, "他们停在坡脊南端的缺口边。", round_no=11,
        player_input="", bus=None))
    row4 = (rep4.get("mentions") or [{}])[0]
    temp4 = (state4.get_data("extraction", "temp", []) or [{}])[0]
    after4 = sorted(e["id"] for e in state4.list_entities(only_world=False))
    check("既有同名 place → 复用、不重复创建，仍标 resolved + alias",
          before4 == after4
          and row4.get("matched_id") == existing4
          and row4.get("matched_by") == "candidate_existing"
          and temp4.get("status") == "resolved"
          and temp4.get("entity_id") == existing4
          and "缺口边" in _alias_contents(state4, existing4),
          f"row={row4!r} temp={temp4!r} before={before4} after={after4}")

    # ---- 5. 旧 B 逐字门不回归：pending place 名在叙事 → reconcile 仍转正 ----
    state5 = _new_state(round_no=12)
    state5.set_data("extraction", "temp", [
        _pending("temp_1", "坡脊南端缺口", "place")], source="test")
    scanner5 = entity_scan.EntityMentionScanner(
        llm=_FakeLLM({"mentions": []}))
    rep5 = _run(scanner5.scan_and_apply(
        state5, "前方就是坡脊南端缺口，风雪更急了。", round_no=12,
        player_input="", bus=None))
    temp5 = (state5.get_data("extraction", "temp", []) or [{}])[0]
    rec5 = rep5.get("pending_reconcile") or {}
    check("旧 B 逐字门：pending place 名在叙事 → reconcile 仍转正",
          temp5.get("status") == "resolved"
          and len(_entities_named(state5, "坡脊南端缺口")) == 1
          and len(rec5.get("resolved") or []) == 1
          and (rec5.get("resolved") or [{}])[0].get("matched_by")
          == "place_created",
          f"temp={temp5!r} rec={rec5!r}")

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\npending place · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
