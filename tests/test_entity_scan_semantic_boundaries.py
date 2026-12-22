# -*- coding: utf-8 -*-
"""entity_scan 语义边界：独立实体 / 编号刻字 / 部件容器 / 误记 / 真别名。

  1. SCAN_SYSTEM 先判独立世界实体；编号/刻字/部件/容器/描述不新建 item；
  2. K-731 归铜牌刻字 detail，不是独立 held item / 规范名；
  3. K-137 是角色误记，negated=true 或不标，不登记世界 item；
  4. 内袋/口袋挂外套，不作为持有物 item；
  5. 真别名用 alias_of，不新建；
  6. 顶层属性名/编号/部件（无 parent/slot）也不新建 item；独立物品/容器仍可建；
  7. 既有 detail/negated/alias 行为不破。
 8. 编号单字与部件边界：K/单字母、七/三/一（中文数字
     序列）、缝/槽（含缝口/槽口/接缝/盖缝/沟槽）、以痕结尾的属性名不建独立
     item；板子/木箱/背包/灰石（以及缝纫机/槽钢）仍可建。

运行：``python -X utf8 -B tests/test_entity_scan_semantic_boundaries.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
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


def _mention(text, *, kind="item", importance="", parent_text="", slot="",
             alias_of="", preferred_name=False, negated=False):
    return {"text": text, "kind": kind, "alias_of": alias_of,
            "candidate_id": "", "preferred_name": preferred_name,
            "importance": importance, "parent_text": parent_text,
            "slot": slot, "identity_slot": "", "slot_evidence": "",
            "user_alias": "", "user_quote": "", "negated": negated}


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


def _create_item(state, name) -> str:
    return state.create_entity(
        "item", {"core": {"name": name}}, source="seed", round_no=0)


def main() -> int:
    print("entity_scan 语义边界：")

    check("ENTITY_SCAN_ENABLED 缺省为 True",
          getattr(config, "ENTITY_SCAN_ENABLED", None) is True,
          f"ENTITY_SCAN_ENABLED={getattr(config, 'ENTITY_SCAN_ENABLED', None)!r}")

    # ---- 0. 提示词边界存在 ----
    prompt = entity_scan.SCAN_SYSTEM
    markers = ("独立世界实体", "编号", "刻字", "K-731", "K-137",
               "内袋", "口袋", "parent_text", "importance=ambient",
               "preferred_name", "alias_of", "negated=true", "detail")
    check("SCAN_SYSTEM 含独立实体/编号刻字/部件容器/误记/别名边界",
          all(m in prompt for m in markers),
          "missing=" + repr([m for m in markers if m not in prompt]))

    # ---- 1. 铜牌 + K-731：AI 按新边界标 ambient → detail ----
    state = StateStore()
    plaque_id = _create_item(state, "铜牌")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("K-731", importance="ambient", parent_text="铜牌",
                  slot="背面")],
        known, round_no=2, narrative_text="铜牌背面刻着 K-731。")
    row = _row(rep, "K-731")
    details = [e for e in _entries(state, plaque_id)
               if e.get("kind") == "detail"]
    check("K-731 ambient + parent=铜牌 → detail_added，不新建 item",
          row.get("action") == "detail_added"
          and row.get("entity_id") == plaque_id
          and not _entities_named(state, "K-731")
          and rep["counts"].get("created") == 0
          and rep["counts"].get("detail_added") == 1,
          f"row={row!r} counts={rep.get('counts')!r}")
    check("K-731 写入铜牌 detail 条目（content/quote/source）",
          len(details) == 1
          and details[0].get("content") == "K-731"
          and details[0].get("quote") == "K-731"
          and details[0].get("source") == "entity_scan"
          and len(_entities_named(state, "铜牌")) == 1,
          f"details={details!r}")

    # ---- 2. 程序兜底：AI 把 K-731 标 minor，仍不得建顶层 item ----
    state = StateStore()
    plaque_id = _create_item(state, "铜牌")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("K-731", importance="minor", parent_text="铜牌",
                  slot="背面")],
        known, round_no=3, narrative_text="铜牌背面刻着 K-731。")
    row = _row(rep, "K-731")
    check("K-731 被误标 minor 时程序兜底仍走 detail（不建顶层 item）",
          row.get("action") == "detail_added"
          and row.get("entity_id") == plaque_id
          and not _entities_named(state, "K-731")
          and rep["counts"].get("created") == 0
          and rep["counts"].get("detail_added") == 1,
          f"row={row!r} counts={rep.get('counts')!r}")

    # ---- 3. K-731：父铜牌尚未登记（如仍 pending）→ 不建顶层 item ----
    state = StateStore()
    rep = entity_scan.apply_mentions(
        state,
        [_mention("K-731", importance="minor", parent_text="铜牌",
                  slot="背面")],
        [], round_no=4, narrative_text="铜牌背面刻着 K-731。")
    row = _row(rep, "K-731")
    check("K-731 父铜牌未登记时也不退化成顶层 item",
          row.get("action") == "ambient_skipped"
          and row.get("boundary") == "item_attribute_no_item_parent"
          and rep["counts"].get("created") == 0
          and not _entities_named(state, "K-731")
          and len(state.list_entities(only_world=False)) == 0,
          f"row={row!r} counts={rep.get('counts')!r}")

    # ---- 3b. 共享名称边界：顶层属性名/编号/部件不建 item，独立物品/容器仍可建 ----
    boundary_cases = (
        ("内袋", "container_part_not_entity"),
        ("口袋", "container_part_not_entity"),
        ("K-731", "code_or_engraving_not_entity"),
        ("K-137", "code_or_engraving_not_entity"),
        ("编号", "code_or_engraving_not_entity"),
        ("刻字", "code_or_engraving_not_entity"),
        ("痕", "item_attribute_not_entity"),
        ("刻痕", "item_attribute_not_entity"),
        ("细痕", "item_attribute_not_entity"),
        ("印记", "item_attribute_not_entity"),
        ("K", "code_or_engraving_not_entity"),
        ("x", "code_or_engraving_not_entity"),
        ("七", "code_or_engraving_not_entity"),
        ("三", "code_or_engraving_not_entity"),
        ("一", "code_or_engraving_not_entity"),
        ("七三一", "code_or_engraving_not_entity"),
        ("缝", "container_part_not_entity"),
        ("槽", "container_part_not_entity"),
        ("缝口", "container_part_not_entity"),
        ("槽口", "container_part_not_entity"),
        ("接缝", "container_part_not_entity"),
        ("盖缝", "container_part_not_entity"),
        ("沟槽", "container_part_not_entity"),
        ("槽沿", "container_part_not_entity"),
        # 痕类属性名（含默认 50 轮观察到的 三道浅痕/三道浅浅的痕）
        ("三道浅痕", "item_attribute_not_entity"),
        ("三道浅浅的痕", "item_attribute_not_entity"),
        ("弧痕", "item_attribute_not_entity"),
    )
    independent_names = ("灰石", "木箱", "背包", "板子", "缝纫机", "槽钢")
    check("共享名称边界 helper：三类 reason 明确，独立物品/容器不命中",
          all(entity_scan.item_name_boundary_reason(name) == reason
              for name, reason in boundary_cases)
          and all(entity_scan.item_name_boundary_reason(name) == ""
                  for name in independent_names),
          f"cases={[(n, entity_scan.item_name_boundary_reason(n)) for n, _ in boundary_cases]!r} "
          f"independent={[(n, entity_scan.item_name_boundary_reason(n)) for n in independent_names]!r}")

    for name, expected_boundary in boundary_cases:
        state = StateStore()
        rep = entity_scan.apply_mentions(
            state,
            [_mention(name, importance="minor")],
            [], round_no=8, narrative_text=f"物品上只留下{name}。")
        row = _row(rep, name)
        check(f"顶层边界「{name}」：无 parent/slot 也不建独立 item",
              row.get("action") == "ambient_skipped"
              and row.get("boundary") == expected_boundary
              and rep["counts"].get("created") == 0
              and not _entities_named(state, name)
              and len(state.list_entities(only_world=False)) == 0,
              f"row={row!r} counts={rep.get('counts')!r}")

    for name in independent_names:
        state = StateStore()
        rep = entity_scan.apply_mentions(
            state,
            [_mention(name, importance="minor")],
            [], round_no=9, narrative_text=f"那里有一块{name}。")
        row = _row(rep, name)
        check(f"独立物品/容器「{name}」：仍可建顶层 item",
              row.get("action") == "created"
              and rep["counts"].get("created") == 1
              and len(_entities_named(state, name)) == 1
              and entity_scan.item_name_boundary_reason(name) == "",
              f"row={row!r} counts={rep.get('counts')!r}")

    state = StateStore()
    plaque_id = _create_item(state, "铜牌")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("细痕", importance="minor", parent_text="铜牌", slot="背面")],
        known, round_no=10, narrative_text="铜牌背面有一道细痕。")
    row = _row(rep, "细痕")
    detail_contents = [e.get("content") for e in _entries(state, plaque_id)
                       if e.get("kind") == "detail"]
    check("属性名带 parent/slot：仍走父物品 detail，不新建 item",
          row.get("action") == "detail_added"
          and row.get("entity_id") == plaque_id
          and not _entities_named(state, "细痕")
          and "细痕" in detail_contents
          and rep["counts"].get("created") == 0,
          f"row={row!r} details={detail_contents!r} counts={rep.get('counts')!r}")

    # ---- 3c. 中文数字残片 / 缝槽带 parent/slot：落父物品 detail，不建 item ----
    state = StateStore()
    plaque_id = _create_item(state, "铜牌")
    board_id = _create_item(state, "板子")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("七", importance="minor", parent_text="铜牌", slot="背面"),
         _mention("缝", importance="minor", parent_text="板子", slot="边缘")],
        known, round_no=11, narrative_text="铜牌背面刻着七，板子边缘有一道缝。")
    row_seven = _row(rep, "七")
    row_seam = _row(rep, "缝")
    plaque_details = [e.get("content") for e in _entries(state, plaque_id)
                      if e.get("kind") == "detail"]
    board_details = [e.get("content") for e in _entries(state, board_id)
                     if e.get("kind") == "detail"]
    check("中文数字残片/缝带 parent/slot：走父物品 detail，不新建 item",
          row_seven.get("action") == "detail_added"
          and row_seven.get("entity_id") == plaque_id
          and row_seam.get("action") == "detail_added"
          and row_seam.get("entity_id") == board_id
          and not _entities_named(state, "七")
          and not _entities_named(state, "缝")
          and "七" in plaque_details
          and "缝" in board_details
          and rep["counts"].get("created") == 0
          and rep["counts"].get("detail_added") == 2,
          f"rows={(row_seven, row_seam)!r} "
          f"details={(plaque_details, board_details)!r} "
          f"counts={rep.get('counts')!r}")

    # ---- 4. K-137：角色误记 negated=true → 整条跳过 ----
    state = StateStore()
    plaque_id = _create_item(state, "铜牌")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("K-137", importance="minor", parent_text="铜牌",
                  negated=True)],
        known, round_no=26, narrative_text="角色把铜牌上的编号记成了 K-137。")
    row = _row(rep, "K-137")
    check("K-137 误记 negated=true → negated_skipped，不建 item/detail",
          row.get("action") == "negated_skipped"
          and rep["counts"].get("negated_skipped") == 1
          and rep["counts"].get("created") == 0
          and rep["counts"].get("detail_added") == 0
          and not _entities_named(state, "K-137")
          and all(e.get("content") != "K-137"
                  for e in _entries(state, plaque_id)),
          f"row={row!r} counts={rep.get('counts')!r}")

    # ---- 5. K-137：AI 未标 negated 时，编号兜底也不登记世界 item ----
    state = StateStore()
    plaque_id = _create_item(state, "铜牌")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("K-137", importance="minor", parent_text="铜牌")],
        known, round_no=27, narrative_text="角色把铜牌上的编号记成了 K-137。")
    row = _row(rep, "K-137")
    check("K-137 漏标 negated 时仍不新建世界 item",
          not _entities_named(state, "K-137")
          and rep["counts"].get("created") == 0
          and row.get("action") in ("detail_added", "ambient_skipped"),
          f"row={row!r} counts={rep.get('counts')!r}")

    # ---- 6. 内袋/口袋：挂外套 detail，不入 possessions ----
    state = StateStore()
    coat_id = _create_item(state, "外套")
    pc_id = state.create_entity(
        "pc", {"core": {"name": "Vivian", "possessions": [coat_id]}},
        source="seed", round_no=0)
    before_entities = len(state.list_entities(only_world=False))
    before_items = sum(1 for e in state.list_entities(only_world=False)
                       if str(e.get("type") or "") == "item")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("内袋", importance="ambient", parent_text="外套",
                  slot="内袋"),
         _mention("口袋", importance="minor", parent_text="外套",
                  slot="口袋")],
        known, round_no=2, narrative_text="铜牌在外套内袋里，手电在口袋。")
    row_inner = _row(rep, "内袋")
    row_pocket = _row(rep, "口袋")
    detail_contents = [e.get("content") for e in _entries(state, coat_id)
                       if e.get("kind") == "detail"]
    pc_core = ((state.get_entity(pc_id) or {}).get("data") or {}).get("core") or {}
    after_items = sum(1 for e in state.list_entities(only_world=False)
                      if str(e.get("type") or "") == "item")
    check("内袋/口袋 ambient 或误标 minor 都走外套 detail，不建 item",
          row_inner.get("action") == "detail_added"
          and row_pocket.get("action") == "detail_added"
          and row_inner.get("entity_id") == coat_id
          and row_pocket.get("entity_id") == coat_id
          and not _entities_named(state, "内袋")
          and not _entities_named(state, "口袋")
          and rep["counts"].get("detail_added") == 2
          and rep["counts"].get("created") == 0,
          f"rows={(row_inner, row_pocket)!r} counts={rep.get('counts')!r}")
    check("内袋/口袋写入外套 detail 且实体/item 数不增",
          sorted(detail_contents) == ["内袋", "口袋"]
          and len(state.list_entities(only_world=False)) == before_entities
          and after_items == before_items,
          f"details={detail_contents!r} before={before_entities}/{before_items} "
          f"after={len(state.list_entities(only_world=False))}/{after_items}")
    check("内袋/口袋不入 possessions",
          list(pc_core.get("possessions") or []) == [coat_id]
          and all(str(x) not in ("内袋", "口袋")
                  for x in (pc_core.get("possessions") or [])),
          f"possessions={pc_core.get('possessions')!r}")

    # ---- 7. 真别名：alias_of 指向铜牌，不新建实体 ----
    state = StateStore()
    plaque_id = _create_item(state, "铜牌")
    before = len(state.list_entities(only_world=False))
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("铜色铭牌", importance="minor", alias_of="铜牌")],
        known, round_no=4, narrative_text="那块铜色铭牌就是铜牌。")
    row = _row(rep, "铜色铭牌")
    aliases = [e.get("content") for e in _entries(state, plaque_id)
               if e.get("kind") == "alias"]
    check("真别名 alias_of → alias_added，不新建实体",
          row.get("action") == "alias_added"
          and row.get("matched_id") == plaque_id
          and not _entities_named(state, "铜色铭牌")
          and len(state.list_entities(only_world=False)) == before
          and "铜色铭牌" in aliases,
          f"row={row!r} aliases={aliases!r}")

    # ---- 8. preferred_name：编号不得提升为规范名 ----
    state = StateStore()
    plaque_id = _create_item(state, "铜牌")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("K-731", importance="minor", alias_of="铜牌",
                  preferred_name=True)],
        known, round_no=6, narrative_text="铜牌上的编号是 K-731。")
    row = _row(rep, "K-731")
    core = ((state.get_entity(plaque_id) or {}).get("data") or {}).get("core") or {}
    check("preferred_name 遇到编号/刻字不替换规范名",
          core.get("name") == "铜牌"
          and rep["counts"].get("preferred_name_applied") == 0
          and row.get("preferred_name_blocked") == "code_or_engraving"
          and not _entities_named(state, "K-731"),
          f"core={core!r} row={row!r} counts={rep.get('counts')!r}")

    # ---- 9. 回归：普通自然短名仍可 preferred_name 提升 ----
    state = StateStore()
    torch_id = _create_item(state, "旧手电")
    known = entity_scan.known_entities(state)
    rep = entity_scan.apply_mentions(
        state,
        [_mention("手电", importance="minor", alias_of="旧手电",
                  preferred_name=True)],
        known, round_no=7, narrative_text="那支旧手电就是手电。")
    core = ((state.get_entity(torch_id) or {}).get("data") or {}).get("core") or {}
    check("普通自然短名 preferred_name 行为不破",
          core.get("name") == "手电"
          and rep["counts"].get("preferred_name_applied") == 1,
          f"core={core!r} counts={rep.get('counts')!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
