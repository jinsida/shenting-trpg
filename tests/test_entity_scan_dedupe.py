# -*- coding: utf-8 -*-
"""entity_scan 重复/别名收口测试。

  1. 同名不重复：创建前按规范化名（strip/casefold）匹配既有实体 → 复用，不新建；
  2. 别名超限拒绝：每实体别名上限 3（按实体计，不是本轮）；
  3. 别名过长拒绝：别名长度上限 20（拒绝，不截断）；
  4. 旧匹配不退化：精确名 / 已知别名 / alias_of / confirm_existing / ambient 跳过；
  5. ambient / 漏抽策略未改（ambient 无父仍跳过、不建顶级）。

运行：``python -X utf8 -B tests/test_entity_scan_dedupe.py``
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


def _mention(text, *, kind="item", alias_of="", importance="minor",
             parent_text="", slot="", identity_slot="", slot_evidence=""):
    return {"text": text, "kind": kind, "alias_of": alias_of,
            "importance": importance, "parent_text": parent_text,
            "slot": slot, "identity_slot": identity_slot,
            "slot_evidence": slot_evidence}


def _new_state(*, kind="item", name="Lantern", aliases=None) -> tuple:
    state = StateStore()
    etype = entity_scan.KIND_TO_ETYPE.get(kind, kind)
    eid = state.create_entity(etype, {"core": {"name": name}},
                              source="seed", round_no=0)
    for a in aliases or []:
        entity_model.add_entry(state, eid, "alias", a, quote="",
                               source="seed", round=0)
    return state, eid


def _alias_entries(state, eid) -> list[str]:
    return [str((r or {}).get("content") or "")
            for r in entity_model.list_entries(state, eid)
            if str((r or {}).get("kind") or "") == "alias"]


def _entity_count(state) -> int:
    return len(state.list_entities(only_world=False))


def _row(report, text) -> dict:
    for row in report.get("mentions") or []:
        if row.get("text") == text:
            return row
    return {}


def main() -> int:
    print("entity_scan 重复/别名收口：")

    # ---- 0. 规范化键：strip + casefold ----
    check("name_key: strip + casefold",
          entity_scan.name_key("  Lantern  ") == "lantern"
          and entity_scan.name_key("  「提灯」 ") == "提灯",
          f"{entity_scan.name_key('  Lantern  ')!r} / "
          f"{entity_scan.name_key('  「提灯」 ')!r}")
    by_n, by_a = entity_scan._build_index(
        [{"id": "item_1", "name": "Lantern", "aliases": ["Lamp"]}])
    check("_build_index: 键按 strip+casefold",
          by_n.get("lantern") == "item_1"
          and by_a.get("lamp") == "item_1",
          f"by_name={by_n!r} by_alias={by_a!r}")
    check("常量：别名上限 3 / 长度上限 20",
          entity_scan.MAX_ALIASES_PER_ENTITY == 3
          and entity_scan.MAX_ALIAS_CHARS == 20,
          f"{entity_scan.MAX_ALIASES_PER_ENTITY}/{entity_scan.MAX_ALIAS_CHARS}")

    # ---- 1. 同名不重复（known 覆盖）----
    state, eid = _new_state(name="Lantern")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state, [_mention("  LANTERN  ")], known, round_no=1)
    row = _row(rep, "LANTERN")
    check("同名不重复：大小写/空白差异命中既有实体",
          rep["counts"]["created"] == 0
          and _entity_count(state) == 1
          and row.get("matched_id") == eid
          and row.get("matched_by") == "name"
          and row.get("action") == "none",
          f"created={rep['counts']['created']} count={_entity_count(state)} "
          f"row={row!r}")
    check("同名不重复：不新增 identity/别名",
          _alias_entries(state, eid) == [],
          f"aliases={_alias_entries(state, eid)!r}")

    # ---- 1b. 同名不重复（known 落后，按状态库规范化名补查）----
    state, eid = _new_state(name="Lantern")
    rep = entity_scan.apply_mentions(
        state, [_mention("  lantern  ")], [], round_no=2)
    row = _row(rep, "lantern")
    check("同名不重复：known 为空仍按状态库匹配（复用不新建）",
          rep["counts"]["created"] == 0
          and _entity_count(state) == 1
          and row.get("matched_id") == eid
          and row.get("action") == "confirm_existing",
          f"created={rep['counts']['created']} count={_entity_count(state)} "
          f"row={row!r}")

    # ---- 1c. 既有别名（规范化）命中 → 复用不新建 ----
    state, eid = _new_state(name="Lantern", aliases=["Lamp"])
    rep = entity_scan.apply_mentions(
        state, [_mention("  LAMP ")], [], round_no=3)
    row = _row(rep, "LAMP")
    check("同名不重复：既有别名按 strip+casefold 命中复用",
          rep["counts"]["created"] == 0
          and _entity_count(state) == 1
          and row.get("matched_id") == eid
          and row.get("matched_by") == "alias",
          f"created={rep['counts']['created']} count={_entity_count(state)} "
          f"row={row!r}")

    # ---- 2. 别名超限拒绝（已有 3 条）----
    state, eid = _new_state(name="Lantern", aliases=["a1", "a2", "a3"])
    rep = entity_scan.apply_mentions(
        state, [_mention("a4", alias_of="lantern")], [], round_no=4)
    row = _row(rep, "a4")
    check("别名超限：第 4 条被拒绝（不写条目/不新建实体）",
          row.get("action") == "alias_rejected"
          and row.get("alias_reject_reason") == "limit"
          and row.get("matched_id") == eid
          and rep["counts"]["created"] == 0
          and rep["counts"]["alias_rejected"] == 1
          and _alias_entries(state, eid) == ["a1", "a2", "a3"]
          and _entity_count(state) == 1,
          f"row={row!r} count={rep['counts']} "
          f"aliases={_alias_entries(state, eid)!r}")
    check("别名超限：拒绝记录进报告 aliases_rejected",
          rep.get("aliases_rejected") == [
              {"entity_id": eid, "alias": "a4", "reason": "limit"}],
          f"rejected={rep.get('aliases_rejected')!r}")

    # ---- 2b. 别名上限边界：已有 2 条 → 第 3 条允许；第 4 条拒绝 ----
    state, eid = _new_state(name="Lantern", aliases=["a1", "a2"])
    rep = entity_scan.apply_mentions(
        state, [_mention("a3", alias_of="Lantern"),
                _mention("a4", alias_of="Lantern")], [], round_no=5)
    check("别名上限边界：第 3 条写入、第 4 条拒绝",
          _row(rep, "a3").get("action") == "alias_added"
          and _row(rep, "a4").get("action") == "alias_rejected"
          and _alias_entries(state, eid) == ["a1", "a2", "a3"]
          and rep["counts"]["llm_alias"] == 1
          and rep["counts"]["alias_rejected"] == 1
          and rep["counts"]["created"] == 0,
          f"a3={_row(rep, 'a3').get('action')} "
          f"a4={_row(rep, 'a4').get('action')} "
          f"aliases={_alias_entries(state, eid)!r} counts={rep['counts']}")

    # ---- 3. 别名过长拒绝（>20 字拒绝，不截断）----
    state, eid = _new_state(name="Lantern")
    over = "长" * 21
    rep = entity_scan.apply_mentions(
        state, [_mention(over, alias_of="Lantern")], [], round_no=6)
    row = _row(rep, over)
    check("别名过长：21 字被拒绝（不截断、不写条目）",
          row.get("action") == "alias_rejected"
          and row.get("alias_reject_reason") == "too_long"
          and rep["counts"]["created"] == 0
          and rep["counts"]["alias_rejected"] == 1
          and _alias_entries(state, eid) == []
          and _entity_count(state) == 1,
          f"row={row!r} aliases={_alias_entries(state, eid)!r} "
          f"counts={rep['counts']}")
    state, eid = _new_state(name="Lantern")
    exactly = "长" * 20
    rep = entity_scan.apply_mentions(
        state, [_mention(exactly, alias_of="Lantern")], [], round_no=7)
    check("别名长度边界：20 字允许写入",
          _row(rep, exactly).get("action") == "alias_added"
          and _alias_entries(state, eid) == [exactly],
          f"row={_row(rep, exactly)!r} aliases={_alias_entries(state, eid)!r}")

    # ---- 4. 旧匹配不退化 ----
    # 4a. 已知名精确命中
    state, eid = _new_state(name="Lantern")
    rep = entity_scan.apply_mentions(
        state, [_mention("Lantern")], entity_scan.known_entities(state),
        round_no=8)
    row = _row(rep, "Lantern")
    check("旧匹配：已知名精确命中（matched_by=name/action=none）",
          row.get("matched_id") == eid
          and row.get("matched_by") == "name"
          and row.get("action") == "none"
          and rep["counts"]["name"] == 1
          and rep["counts"]["created"] == 0,
          f"row={row!r} counts={rep['counts']}")

    # 4b. 已知别名命中
    state, eid = _new_state(name="Lantern", aliases=["Lamp"])
    rep = entity_scan.apply_mentions(
        state, [_mention("Lamp")], entity_scan.known_entities(state),
        round_no=9)
    row = _row(rep, "Lamp")
    check("旧匹配：已知别名命中（matched_by=alias/action=none）",
          row.get("matched_id") == eid
          and row.get("matched_by") == "alias"
          and row.get("action") == "none"
          and rep["counts"]["alias"] == 1
          and rep["counts"]["created"] == 0,
          f"row={row!r} counts={rep['counts']}")

    # 4c. alias_of 正常新增（未超限/未超长）
    state, eid = _new_state(name="Lantern")
    rep = entity_scan.apply_mentions(
        state, [_mention("提灯", alias_of="Lantern")],
        entity_scan.known_entities(state), round_no=10)
    row = _row(rep, "提灯")
    check("旧匹配：alias_of 正常写别名（alias_added）",
          row.get("matched_id") == eid
          and row.get("matched_by") == "llm_alias"
          and row.get("action") == "alias_added"
          and _alias_entries(state, eid) == ["提灯"]
          and rep["counts"]["llm_alias"] == 1
          and rep["counts"]["created"] == 0,
          f"row={row!r} aliases={_alias_entries(state, eid)!r} "
          f"counts={rep['counts']}")

    # 4d. 既有实体 exact find 路径（known 为空，状态库精确名）
    state, eid = _new_state(name="Lantern")
    rep = entity_scan.apply_mentions(
        state, [_mention("Lantern")], [], round_no=11)
    row = _row(rep, "Lantern")
    check("旧匹配：known 为空时精确名仍走 confirm_existing",
          row.get("matched_id") == eid
          and row.get("matched_by") == "name"
          and row.get("action") == "confirm_existing"
          and rep["counts"]["created"] == 0,
          f"row={row!r} counts={rep['counts']}")

    # 4e. 重复别名不重复写（已有别名再被 alias_of 指认）
    state, eid = _new_state(name="Lantern", aliases=["Lamp"])
    rep = entity_scan.apply_mentions(
        state, [_mention("Lamp", alias_of="Lantern")], [], round_no=12)
    row = _row(rep, "Lamp")
    check("旧匹配：重复别名不重复写（alias_known）",
          row.get("action") == "alias_known"
          and _alias_entries(state, eid) == ["Lamp"]
          and rep["counts"]["llm_alias"] == 0
          and rep["counts"]["created"] == 0,
          f"row={row!r} aliases={_alias_entries(state, eid)!r} "
          f"counts={rep['counts']}")

    # 4f. ambient 无父仍跳过（策略不改）
    state = StateStore()
    rep = entity_scan.apply_mentions(
        state, [_mention("灰尘", importance="ambient")], [], round_no=13)
    row = _row(rep, "灰尘")
    check("ambient 不改：无父仍 ambient_skipped、不建顶级实体",
          row.get("action") == "ambient_skipped"
          and rep["counts"]["ambient_skipped"] == 1
          and rep["counts"]["created"] == 0
          and _entity_count(state) == 0,
          f"row={row!r} counts={rep['counts']} count={_entity_count(state)}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
