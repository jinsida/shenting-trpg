# -*- coding: utf-8 -*-
"""地点准入第一切片测试。

  1. mention prompt/schema 增可选 place_type（region/site/room/threshold/micro）；
  2. apply_mentions / reconcile_pending_entities 新建 place 前过 resident 准入：
     仅 region/site/room 可建；micro/threshold/缺类型/未知类型不建；
     报告记 place_admission_skipped + counts + row，不伪造实体；
  3. 显式 PLACE_ADMISSION_ENABLED=0 回退旧直接创建路径；
  4. 其他 kind 不受影响。

运行：``python -X utf8 -B tests/test_place_admission_scan.py``

边界（不做）：不改 place_tree/C1/召回/前缀、不建 fact_link、不跑 100、
不打包；只用内存 StateStore，不写存档/日志/__pycache__。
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

RESULTS: list[tuple[str, bool, str]] = []
_MISSING = object()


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


def _mention(text: str, place_type=_MISSING, *, kind: str = "place",
             importance: str = "minor", parent_text: str = "") -> dict:
    m: dict = {"text": text, "kind": kind, "importance": importance}
    if place_type is not _MISSING:
        m["place_type"] = place_type
    if parent_text:
        m["parent_text"] = parent_text
    return m


def _entities_named(state: StateStore, name: str) -> list[dict]:
    out = []
    for e in state.list_entities(only_world=False):
        core = ((e.get("data") or {}).get("core") or {})
        if core.get("name") == name:
            out.append(e)
    return out


def _pending(temp_id: str, name: str, place_type=_MISSING) -> dict:
    row = {"id": temp_id, "round": 1, "kind": "pending_entity",
           "name": name, "etype": "place", "brief": "",
           "status": "pending", "refs": 0}
    if place_type is not _MISSING:
        row["place_type"] = place_type
    return row


def test_switch_prompt_and_parse() -> None:
    print("\n[1] 开关默认 / prompt / 解析保留 place_type")
    check("PLACE_ADMISSION_ENABLED 缺省开（bool True）",
          getattr(config, "PLACE_ADMISSION_ENABLED", None) is True,
          repr(getattr(config, "PLACE_ADMISSION_ENABLED", None)))
    enum_ok = all(t in entity_scan.SCAN_SYSTEM
                  for t in ("region", "site", "room", "threshold", "micro"))
    check("SCAN_SYSTEM 增 place_type 字段与五类说明 / JSON 示例",
          "place_type" in entity_scan.SCAN_SYSTEM
          and enum_ok
          and '"place_type":"region|site|room|threshold|micro"'
          in entity_scan.SCAN_SYSTEM,
          "place_type prompt missing")
    raw = json.dumps({"mentions": [
        {"text": "书房", "kind": "place", "importance": "minor",
         "place_type": "ROOM"},
        {"text": "石阶", "kind": "place", "importance": "minor",
         "place_type": "threshold"},
    ]}, ensure_ascii=False)
    mentions, _changes, err = entity_scan.parse_scan(raw)
    check("parse_scan 保留 place_type（小写归一）",
          not err and len(mentions) == 2
          and mentions[0].get("place_type") == "room"
          and mentions[1].get("place_type") == "threshold",
          f"err={err!r} mentions={mentions!r}")


def test_apply_missing_and_detail_types_skipped() -> None:
    print("\n[2] apply_mentions：缺类型 / micro / threshold / 未知类型不建")
    cases = [
        ("缺 place_type", _mention("雾中石阶", _MISSING), "place_type_missing"),
        ("空 place_type", _mention("雾中石阶", ""), "place_type_missing"),
        ("micro", _mention("墙根缝隙", "micro"), "place_type_micro"),
        ("threshold", _mention("门边台阶", "threshold"), "place_type_threshold"),
        ("未知类型", _mention("雾中石阶", "market"), "place_type_unknown"),
    ]
    for label, m, reason in cases:
        state = _new_state()
        before = sorted(e["id"] for e in state.list_entities(only_world=False))
        rep = entity_scan.apply_mentions(
            state, [m], [], round_no=1,
            narrative_text=f"前方是{m['text']}。")
        row = (rep.get("mentions") or [{}])[0]
        hits = _entities_named(state, m["text"])
        after = sorted(e["id"] for e in state.list_entities(only_world=False))
        check(f"{label} → 不建 place、report row/count 留痕",
              hits == [] and before == after
              and row.get("action") == "place_admission_skipped"
              and row.get("place_admission_reason") == reason
              and row.get("place_type") == (
                  "" if m.get("place_type") in (None, "") else m.get("place_type"))
              and rep.get("counts", {}).get("place_admission_skipped") == 1
              and len(rep.get("place_admission_skipped") or []) == 1,
              f"row={row!r} counts={rep.get('counts')!r} hits={hits!r}")

    # micro/threshold 即使有已登记 place 父也不建 resident place
    for ptype, text in (("micro", "墙根缝隙"), ("threshold", "门边台阶")):
        state = _new_state()
        parent_id = state.create_entity(
            "place", {"core": {"name": "旧灯塔"}}, source="test", round_no=0)
        known = [{"id": parent_id, "name": "旧灯塔", "aliases": []}]
        rep = entity_scan.apply_mentions(
            state, [_mention(text, ptype, parent_text="旧灯塔")], known,
            round_no=1, narrative_text=f"旧灯塔的{text}。")
        row = (rep.get("mentions") or [{}])[0]
        check(f"{ptype} + 已有 place 父 → 仍不建独立 place",
              _entities_named(state, text) == []
              and row.get("action") == "place_admission_skipped"
              and rep.get("counts", {}).get("created") == 0
              and rep.get("counts", {}).get("place_admission_skipped") == 1,
              f"row={row!r} counts={rep.get('counts')!r}")


def test_apply_resident_types_allowed() -> None:
    print("\n[3] apply_mentions：region/site/room 可建 place")
    for ptype, name in (("region", "雾港"), ("site", "旧灯塔"), ("room", "书房")):
        state = _new_state()
        rep = entity_scan.apply_mentions(
            state, [_mention(name, ptype)], [], round_no=1,
            narrative_text=f"你来到{name}。")
        row = (rep.get("mentions") or [{}])[0]
        hits = _entities_named(state, name)
        check(f"{ptype} → 创建 place、计入 created",
              len(hits) == 1 and hits[0].get("type") == "place"
              and row.get("action") == "created"
              and row.get("place_type") == ptype
              and rep.get("counts", {}).get("created") == 1
              and rep.get("counts", {}).get("place_admission_skipped") == 0,
              f"row={row!r} hits={hits!r} counts={rep.get('counts')!r}")

    # 其他 kind 不受地点准入影响
    state = _new_state()
    rep = entity_scan.apply_mentions(
        state, [_mention("旧钥匙", "micro", kind="item")], [], round_no=1,
        narrative_text="桌上有一把旧钥匙。")
    row = (rep.get("mentions") or [{}])[0]
    check("其他 kind 不进地点准入（item 照常创建）",
          len(_entities_named(state, "旧钥匙")) == 1
          and row.get("action") == "created"
          and rep.get("counts", {}).get("created") == 1
          and rep.get("counts", {}).get("place_admission_skipped", 0) == 0,
          f"row={row!r} counts={rep.get('counts')!r}")


def test_apply_switch_off_fallback() -> None:
    print("\n[4] apply_mentions：显式 0 回退旧直接创建路径")
    old = config.PLACE_ADMISSION_ENABLED
    config.PLACE_ADMISSION_ENABLED = False
    try:
        state = _new_state()
        rep = entity_scan.apply_mentions(
            state, [_mention("墙根缝隙", "micro")], [], round_no=1,
            narrative_text="墙根缝隙里积着灰。")
        row = (rep.get("mentions") or [{}])[0]
        check("显式 0：micro 仍按旧路径建 place、无准入跳过计数",
              len(_entities_named(state, "墙根缝隙")) == 1
              and row.get("action") == "created"
              and rep.get("counts", {}).get("created") == 1
              and rep.get("counts", {}).get("place_admission_skipped", 0) == 0
              and "place_admission_skipped" not in rep,
              f"row={row!r} counts={rep.get('counts')!r}")
        state2 = _new_state()
        rep2 = entity_scan.apply_mentions(
            state2, [_mention("雾中石阶", _MISSING)], [], round_no=1,
            narrative_text="前方是雾中石阶。")
        check("显式 0：缺 place_type 仍按旧路径建 place",
              len(_entities_named(state2, "雾中石阶")) == 1
              and (rep2.get("mentions") or [{}])[0].get("action") == "created",
              f"rep2={rep2.get('mentions')!r}")
    finally:
        config.PLACE_ADMISSION_ENABLED = old


def test_reconcile_admission_and_fallback() -> None:
    print("\n[5] reconcile_pending_entities：同一准入 / 显式 0 回退")
    cases = [
        ("缺 place_type", _pending("temp_1", "崖下土路", _MISSING),
         "place_type_missing"),
        ("micro", _pending("temp_1", "崖下土路", "micro"), "place_type_micro"),
        ("threshold", _pending("temp_1", "崖下土路", "threshold"),
         "place_type_threshold"),
    ]
    for label, entry, reason in cases:
        state = _new_state(round_no=3)
        state.set_data("extraction", "temp", [entry], source="test")
        rep = entity_scan.reconcile_pending_entities(
            state, 3, narrative_text="他们沿着崖下土路往下走。")
        temp = (state.get_data("extraction", "temp", []) or [{}])[0]
        skipped = rep.get("place_admission_skipped") or []
        check(f"pending {label} → 不建 place、保持 pending、报告留痕",
              _entities_named(state, "崖下土路") == []
              and temp.get("status") == "pending"
              and not (rep.get("created") or [])
              and len(skipped) == 1
              and skipped[0].get("reason") == reason
              and rep.get("counts", {}).get("place_admission_skipped") == 1,
              f"temp={temp!r} rep={rep!r}")

    state = _new_state(round_no=4)
    state.set_data("extraction", "temp", [
        _pending("temp_1", "崖下土路", "room")], source="test")
    rep = entity_scan.reconcile_pending_entities(
        state, 4, narrative_text="他们沿着崖下土路往下走。")
    temp = (state.get_data("extraction", "temp", []) or [{}])[0]
    check("pending room → 建 place、标 resolved",
          len(_entities_named(state, "崖下土路")) == 1
          and temp.get("status") == "resolved"
          and len(rep.get("created") or []) == 1
          and rep.get("counts", {}).get("place_admission_skipped") == 0,
          f"temp={temp!r} rep={rep!r}")

    old = config.PLACE_ADMISSION_ENABLED
    config.PLACE_ADMISSION_ENABLED = False
    try:
        state2 = _new_state(round_no=5)
        state2.set_data("extraction", "temp", [
            _pending("temp_1", "崖下土路", "micro")], source="test")
        rep2 = entity_scan.reconcile_pending_entities(
            state2, 5, narrative_text="他们沿着崖下土路往下走。")
        temp2 = (state2.get_data("extraction", "temp", []) or [{}])[0]
        check("显式 0：pending micro 仍按旧路径建 place",
              len(_entities_named(state2, "崖下土路")) == 1
              and temp2.get("status") == "resolved"
              and not (rep2.get("place_admission_skipped") or []),
              f"temp2={temp2!r} rep2={rep2!r}")
    finally:
        config.PLACE_ADMISSION_ENABLED = old


def test_scanner_end_to_end() -> None:
    print("\n[6] EntityMentionScanner 全链路：place_type 经 prompt/解析到准入")
    state = _new_state(round_no=2)
    payload = {"mentions": [
        {"text": "书房", "kind": "place", "importance": "minor",
         "place_type": "room"},
        {"text": "石阶", "kind": "place", "importance": "minor",
         "place_type": "threshold"},
        {"text": "雾中石阶", "kind": "place", "importance": "minor"},
    ]}
    scanner = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload))
    rep = asyncio.run(scanner.scan_and_apply(
        state, "你走进书房，书房外是石阶；前方还有雾中石阶。",
        round_no=2, known=[], player_input="", bus=None))
    rows = {r.get("text"): r for r in (rep.get("mentions") or [])}
    check("链路：room 建 place；threshold/缺类型 不建且留痕",
          len(_entities_named(state, "书房")) == 1
          and _entities_named(state, "石阶") == []
          and _entities_named(state, "雾中石阶") == []
          and rows.get("书房", {}).get("action") == "created"
          and rows.get("石阶", {}).get("action") == "place_admission_skipped"
          and rows.get("雾中石阶", {}).get("action")
          == "place_admission_skipped"
          and rows.get("石阶", {}).get("place_type") == "threshold"
          and rows.get("雾中石阶", {}).get("place_type") == ""
          and rep.get("counts", {}).get("created") == 1
          and rep.get("counts", {}).get("place_admission_skipped") == 2,
          f"rows={rows!r} counts={rep.get('counts')!r}")


def main() -> int:
    print("地点准入第一切片：")
    test_switch_prompt_and_parse()
    test_apply_missing_and_detail_types_skipped()
    test_apply_resident_types_allowed()
    test_apply_switch_off_fallback()
    test_reconcile_admission_and_fallback()
    test_scanner_end_to_end()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n地点准入 · {passed}/{total} 通过")
    if passed != total:
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  FAIL: {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
