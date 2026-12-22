# -*- coding: utf-8 -*-
"""entity_scan 新地点登记测试。

  1. pending place 且 name 在叙事 → 建 place 实体（source=entity_scan）、
     标 resolved/注册；
  2. 非 place pending 不自动登记（保持 pending）；
  3. pending place 名不在叙事 → 保持 pending；
  4. 新 place 建立后 deferred replay 仍走统一入口，note_location 重放成功；
  5. 既有精确命中不重复建；旧签名（无叙事）不建。

运行：``python -X utf8 -B tests/test_entity_scan_new_place.py``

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

from coc import entity_scan  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeLLM:
    """只回固定 JSON 的判定桩（与生产 llm 同形）。"""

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


def main() -> int:
    print("entity_scan 新地点：")

    # ---- 1. 直接对账：pending place + name 在叙事 → 建 place ----
    state = _new_state(round_no=3)
    state.set_data("extraction", "temp", [
        _pending("temp_1", "崖下土路", "place")], source="test")
    before = sorted(e["id"] for e in state.list_entities(only_world=False))
    rep = entity_scan.reconcile_pending_entities(
        state, 3, narrative_text="他们沿着崖下土路往下走。")
    temp = state.get_data("extraction", "temp", []) or []
    ent_row = temp[0] if temp else {}
    hits = _entities_named(state, "崖下土路")
    audit = state.audit_tail(100)
    created_audit = [a for a in audit
                     if a.get("op") == "create_entity"
                     and a.get("type") == "place"
                     and a.get("source") == entity_scan.MODULE_NAME]
    resolved = rep.get("resolved") or []
    check("pending place + name 在叙事 → 建 place 实体",
          len(hits) == 1 and hits[0].get("type") == "place"
          and len(before) + 1 == len(state.list_entities(only_world=False)),
          f"hits={hits!r} before={before!r}")
    check("source=entity_scan（create_entity 审计）",
          len(created_audit) >= 1, f"audit={audit!r}")
    check("temp 标 resolved + entity_id + resolved_round",
          ent_row.get("status") == "resolved"
          and ent_row.get("entity_id") == (hits[0].get("id") if hits else "")
          and ent_row.get("resolved_round") == 3,
          repr(ent_row))
    check("报告 created/resolved 记录 place_created",
          len(rep.get("created") or []) == 1
          and len(resolved) == 1
          and resolved[0].get("matched_by") == "place_created"
          and resolved[0].get("created") is True,
          repr(rep))

    # ---- 2. 非 place pending 不自动登记 ----
    state2 = _new_state(round_no=2)
    state2.set_data("extraction", "temp", [
        _pending("temp_1", "阿七", "npc"),
        _pending("temp_2", "旧钥匙", "item"),
        _pending("temp_3", "崖下土路", "place"),
    ], source="test")
    rep2 = entity_scan.reconcile_pending_entities(
        state2, 2,
        narrative_text="阿七拿着旧钥匙走过崖下土路。")
    temp2 = {t.get("id"): t for t in
             (state2.get_data("extraction", "temp", []) or [])}
    check("非 place pending 保持 pending，不建实体",
          temp2["temp_1"].get("status") == "pending"
          and temp2["temp_2"].get("status") == "pending"
          and not _entities_named(state2, "阿七")
          and not _entities_named(state2, "旧钥匙"),
          f"temp={temp2!r}")
    check("同批 place pending 仍正常登记",
          temp2["temp_3"].get("status") == "resolved"
          and len(_entities_named(state2, "崖下土路")) == 1,
          repr(temp2.get("temp_3")))
    check("报告 unmatched 含非 place 两条",
          {u.get("name") for u in (rep2.get("unmatched") or [])}
          == {"阿七", "旧钥匙"},
          repr(rep2.get("unmatched")))

    # ---- 3. pending place 名不在叙事 → 保持 pending ----
    state3 = _new_state(round_no=4)
    state3.set_data("extraction", "temp", [
        _pending("temp_1", "崖下土路", "place")], source="test")
    rep3 = entity_scan.reconcile_pending_entities(
        state3, 4, narrative_text="他们停在原地。")
    ent3 = (state3.get_data("extraction", "temp", []) or [{}])[0]
    check("name 不在叙事 → 不建 place、保持 pending",
          ent3.get("status") == "pending"
          and not _entities_named(state3, "崖下土路")
          and not (rep3.get("created") or []),
          f"entry={ent3!r} rep={rep3!r}")

    # ---- 4. 全链路 + 统一 deferred replay：note_location 重放成功 ----
    old_scan = getattr(config, "ENTITY_SCAN_ENABLED", False)
    config.ENTITY_SCAN_ENABLED = True
    try:
        state4 = _new_state(round_no=5)
        state4.set_data("extraction", "temp", [
            _pending("temp_1", "崖下土路", "place")], source="test")
        gw = ToolGateway()
        called = {"n": 0}

        def note_location(args):
            """假 gen__note_location：place 未登记 → place_not_registered。"""
            place = str(args.get("place") or "")
            ok = any(e.get("type") == "place"
                     and ((e.get("data") or {}).get("core") or {})
                     .get("name") == place
                     for e in state4.list_entities(only_world=False))
            if not ok:
                return {"updated": False, "allowed": False,
                        "status": "rejected", "reason": "place_not_registered"}
            called["n"] += 1
            return {"updated": True, "place": place}

        gw.register_tool(
            "gen__note_location", "测试用地点锚定",
            {"type": "object",
             "properties": {"place": {"type": "string"}}},
            note_location, source="trunk")
        first = asyncio.run(gw.execute(
            "gen__note_location", {"place": "崖下土路"}))
        check("准备：未登记时工具拒绝并入延迟队列",
              first.get("reason") == "place_not_registered"
              and len(getattr(gw, "_deferred", [])) == 1,
              f"first={first!r}")
        scanner = entity_scan.EntityMentionScanner(
            llm=_FakeLLM({"mentions": []}))
        rep4 = asyncio.run(scanner.scan_and_apply(
            state4, "前方就是崖下土路，往下走。", round_no=5,
            known=[], player_input="", bus=None, gateway=gw))
        replay = rep4.get("deferred_replay") or {}
        replay_rows = replay.get("results") or []
        ent4 = (state4.get_data("extraction", "temp", []) or [{}])[0]
        check("全链路：pending place 登记并 resolved",
              len(_entities_named(state4, "崖下土路")) == 1
              and ent4.get("status") == "resolved"
              and bool(ent4.get("entity_id")),
              f"ent={ent4!r}")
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
        again = asyncio.run(gw.replay_deferred())
        check("队列已清空（同一轮不重复重放）",
              again.get("attempted") == 0,
              repr(again))
    finally:
        config.ENTITY_SCAN_ENABLED = old_scan

    # ---- 5. 既有精确命中不重复建 ----
    state5 = _new_state(round_no=6)
    existing = state5.create_entity(
        "place", {"core": {"name": "崖下土路"}}, source="test", round_no=0)
    state5.set_data("extraction", "temp", [
        _pending("temp_1", "崖下土路", "place")], source="test")
    count_before = len(state5.list_entities(only_world=False))
    rep5 = entity_scan.reconcile_pending_entities(
        state5, 6, narrative_text="他们沿着崖下土路往下走。")
    ent5 = (state5.get_data("extraction", "temp", []) or [{}])[0]
    resolved5 = (rep5.get("resolved") or [{}])[0]
    check("既有精确命中 → resolved 指向既有实体、不重复建",
          ent5.get("status") == "resolved"
          and ent5.get("entity_id") == existing
          and resolved5.get("matched_by") == "name"
          and len(state5.list_entities(only_world=False)) == count_before
          and not (rep5.get("created") or []),
          f"ent={ent5!r} rep={rep5!r}")

    # ---- 6. 旧签名（不传叙事）不建 place ----
    state6 = _new_state(round_no=7)
    state6.set_data("extraction", "temp", [
        _pending("temp_1", "崖下土路", "place")], source="test")
    rep6 = entity_scan.reconcile_pending_entities(state6, 7)
    ent6 = (state6.get_data("extraction", "temp", []) or [{}])[0]
    check("旧签名无叙事：不建 place，保持 pending",
          ent6.get("status") == "pending"
          and not _entities_named(state6, "崖下土路")
          and not (rep6.get("created") or []),
          f"ent={ent6!r} rep={rep6!r}")

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n新地点 · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
