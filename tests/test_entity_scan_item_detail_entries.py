# -*- coding: utf-8 -*-
"""entity_scan 条目/实体边界：部件→detail 条目不建实体。

  1. ENTRY_KINDS 新增 detail，旧枚举不变；
  2. item + importance=ambient + parent_id 指向现存 item → 不 create_entity，
     写父 item 的 detail 条目（content/quote/source/round），报告
     action=detail_added 与 counts.detail_added；
  3. 不改 placement、不写别名、不把 detail 当独立 item；
  4. parent 非 item / 无 parent → 保持原路径。

运行：``python -X utf8 -B tests/test_entity_scan_item_detail_entries.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _mention(text, *, kind="item", importance="ambient",
             parent_text="", slot="", alias_of=""):
    return {"text": text, "kind": kind, "alias_of": alias_of,
            "importance": importance, "parent_text": parent_text,
            "slot": slot, "identity_slot": "", "slot_evidence": "",
            "user_alias": "", "user_quote": ""}


def _entity_count(state) -> int:
    return len(state.list_entities(only_world=False))


def _entities_named(state, name) -> list[dict]:
    out = []
    for ent in state.list_entities(only_world=False):
        core = ((ent or {}).get("data") or {}).get("core") or {}
        if str(core.get("name") or "") == name:
            out.append(ent)
    return out


def _entries(state, entity_id) -> list[dict]:
    return [dict(r) for r in entity_model.list_entries(state, entity_id)]


def _row(report, text) -> dict:
    for row in report.get("mentions") or []:
        if row.get("text") == text:
            return row
    return {}


def main() -> int:
    print("entity_scan 条目/实体边界（部件→detail）：")

    # ---- 0. 枚举 ----
    check("ENTRY_KINDS 新增 detail 且旧枚举保留",
          "detail" in entity_model.ENTRY_KINDS
          and all(k in entity_model.ENTRY_KINDS
                  for k in ("identity", "relation", "possession",
                            "location", "event", "alias")),
          f"ENTRY_KINDS={entity_model.ENTRY_KINDS!r}")

    # ---- 1. item ambient + 父为现存 item → detail_added，不建实体 ----
    state = StateStore()
    room_id = state.create_entity(
        "place", {"core": {"name": "地窖"}}, source="seed", round_no=0)
    bone_id = state.create_entity(
        "item", {"core": {"name": "骨头"}}, source="seed", round_no=0)
    entity_model.set_placement(
        state, bone_id, importance="minor", scene_id=room_id,
        parent_id=room_id, slot="桌面")
    before_place = entity_model.get_placement(state, bone_id)
    before_count = _entity_count(state)
    before_item_count = sum(
        1 for e in state.list_entities(only_world=False)
        if str((e or {}).get("type") or "") == "item")
    before_entries = _entries(state, bone_id)
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("断口", parent_text="骨头", slot="骨端")],
        known, round_no=6, narrative_text="骨头上有一道断口。")
    row = _row(rep, "断口")
    after = _entries(state, bone_id)
    detail_rows = [e for e in after if e.get("kind") == "detail"]

    check("item ambient 父为 item → 不建实体（action=detail_added）",
          _entity_count(state) == before_count
          and not _entities_named(state, "断口")
          and row.get("action") == "detail_added"
          and row.get("entity_id") == bone_id
          and rep["counts"].get("detail_added") == 1
          and rep["counts"].get("created") == 0,
          f"counts={rep.get('counts')!r} row={row!r} "
          f"entities={state.list_entities(only_world=False)!r}")
    check("detail 条目写入父 item（content/quote/source/round）",
          len(detail_rows) == 1
          and detail_rows[0].get("content") == "断口"
          and detail_rows[0].get("quote") == "断口"
          and detail_rows[0].get("source") == "entity_scan"
          and detail_rows[0].get("round") == 6
          and len(after) == len(before_entries) + 1,
          f"detail_rows={detail_rows!r} before={before_entries!r}")
    check("报告 counts.detail_added 与 details 留痕",
          rep["counts"]["detail_added"] == 1
          and rep["counts"]["created"] == 0
          and len(rep.get("details") or []) == 1
          and (rep.get("details") or [{}])[0].get("entity_id") == bone_id
          and (rep.get("details") or [{}])[0].get("entry_id")
          == detail_rows[0].get("entry_id"),
          f"counts={rep.get('counts')!r} details={rep.get('details')!r}")
    check("不改 placement、不写别名",
          entity_model.get_placement(state, bone_id) == before_place
          and [e for e in after if e.get("kind") == "alias"] == []
          and [e for e in after if e.get("kind") == "identity"] == [],
          f"place={entity_model.get_placement(state, bone_id)!r} "
          f"before={before_place!r} entries={after!r}")
    check("item 实体数不增（detail 不是独立可获取 item）",
          sum(1 for e in state.list_entities(only_world=False)
              if str((e or {}).get("type") or "") == "item")
          == before_item_count,
          f"before_items={before_item_count} "
          f"now={state.list_entities(only_world=False)!r}")

    # ---- 2. parent 非 item → 原路径（仍建 item 实体）----
    state = StateStore()
    state.create_entity("place", {"core": {"name": "地窖"}},
                        source="seed", round_no=0)
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("碎片", parent_text="地窖", slot="地上")],
        known, round_no=7, narrative_text="地窖地上有碎片。")
    row = _row(rep, "碎片")
    frags = _entities_named(state, "碎片")
    check("parent 非 item → 保持原路径（created）",
          rep["counts"]["created"] == 1
          and rep["counts"]["detail_added"] == 0
          and row.get("action") == "created"
          and len(frags) == 1
          and str(frags[0].get("type") or "") == "item",
          f"counts={rep.get('counts')!r} row={row!r} frags={frags!r}")
    check("parent 非 item 不写 detail 条目到父",
          all(e.get("kind") != "detail"
              for ent in state.list_entities(only_world=False)
              for e in _entries(state, ent.get("id"))),
          f"entities={state.list_entities(only_world=False)!r}")

    # ---- 3. 无 parent 的 ambient → 原路径（ambient_skipped）----
    state = StateStore()
    rep = entity_scan.apply_mentions(
        state, [_mention("碎片", parent_text="")],
        [], round_no=8, narrative_text="地窖地上有碎片。")
    row = _row(rep, "碎片")
    check("无 parent 的 ambient → 保持原路径（ambient_skipped）",
          rep["counts"]["ambient_skipped"] == 1
          and rep["counts"]["detail_added"] == 0
          and rep["counts"]["created"] == 0
          and row.get("action") == "ambient_skipped"
          and _entity_count(state) == 0,
          f"counts={rep.get('counts')!r} row={row!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
