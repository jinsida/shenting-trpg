# -*- coding: utf-8 -*-
"""mention grounding v0 测试。

  1. 单候选 → resolved；
  2. 多候选 → ambiguous；
  3. 无候选 → unresolved；
  4. 场景不匹配 → 不命中；
  5. 不写状态（不建实体 / 不改 mention_log）；
  6. 返回字段固定 {span, name, normalized, candidates, status}；casefold 匹配；
  7. 不 import main。

运行：``python -X utf8 -B tests/test_mention_grounding.py``
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model, entity_scan, mention_grounding  # noqa: E402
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


def _place(state, name: str, round_no: int = 0) -> str:
    eid = state.create_entity("place", {"core": {"name": name}},
                              source="seed", round_no=round_no)
    entity_scan.set_scene_active(state, eid, round_no)
    return eid


def _item(state, name: str, scene_id: str) -> str:
    eid = state.create_entity("item", {"core": {"name": name}},
                              source="seed", round_no=0)
    entity_model.set_placement(state, eid, scene_id=scene_id,
                               importance="minor")
    return eid


def _scan(state, text: str, *, round_no: int = 1) -> None:
    """走真实 apply_mentions 入口产生 mention log（含场景）。"""
    entity_scan.apply_mentions(
        state, [_mention(text, kind="item", importance="minor")],
        entity_scan.known_entities(state), round_no=round_no,
        narrative_text=f"桌上放着一只{text}。")


def _imported_top_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def main() -> int:
    print("mention grounding v0：")
    keys = {"mention_id", "span", "name", "normalized", "candidates", "status"}

    # ---- 1. 单候选 → resolved ----
    state = StateStore()
    pid = _place(state, "老码头", 0)
    eid = _item(state, "旧怀表", pid)
    _scan(state, "旧怀表")
    text = "我想看看那只旧怀表。"
    res = mention_grounding.ground_mentions(state, text)
    start = text.find("旧怀表")
    row = res[0] if res else {}
    check("单候选 → resolved（候选=唯一实体 id）",
          len(res) == 1 and row.get("status") == "resolved"
          and row.get("candidates") == [eid]
          and row.get("name") == "旧怀表"
          and row.get("normalized") == "旧怀表",
          f"res={res!r} eid={eid!r}")
    check("返回字段固定 {mention_id, span, name, normalized, candidates, status} 且 span 正确",
          set(row) == keys and row.get("span") == [start, start + 3]
          and row.get("mention_id") == 0
          and text[start:start + 3] == "旧怀表",
          f"row={row!r} start={start}")

    # ---- 2. 多候选 → ambiguous ----
    state = StateStore()
    pid = _place(state, "书房", 0)
    e1 = _item(state, "抽屉", pid)
    e2 = _item(state, "抽屉", pid)
    _scan(state, "抽屉")
    res = mention_grounding.ground_mentions(state, "抽屉里有什么")
    row = res[0] if res else {}
    check("多候选 → ambiguous（候选=同名两实体，不挑）",
          len(res) == 1 and row.get("status") == "ambiguous"
          and row.get("candidates") == [e1, e2]
          and len(row.get("candidates") or []) == 2,
          f"res={res!r} e1={e1!r} e2={e2!r}")

    # ---- 3. 无候选 → unresolved ----
    state = StateStore()
    _place(state, "老码头", 0)
    entity_scan.apply_mentions(
        state, [_mention("灰尘", kind="item", importance="ambient")], [],
        round_no=1, narrative_text="角落里堆着灰尘。")
    res = mention_grounding.ground_mentions(state, "灰尘底下有什么")
    row = res[0] if res else {}
    check("无候选且可补 → resolvable_missing（ambient 未建实体仍在 log）",
          len(res) == 1 and row.get("status") == "resolvable_missing"
          and row.get("mention_id") == 0
          and row.get("candidates") == [] and row.get("name") == "灰尘"
          and row.get("normalized") == "灰尘",
          f"res={res!r}")
    check("无候选不建实体（grounding 后仍无 item）",
          not any(e["type"] == "item"
                  for e in state.list_entities(only_world=False)),
          f"ents={state.list_entities(only_world=False)!r}")

    # ---- 4. 场景不匹配 → 不命中 ----
    state = StateStore()
    p1 = _place(state, "码头", 0)
    _item(state, "旧怀表", p1)
    _scan(state, "旧怀表")
    p2 = _place(state, "地窖", 2)
    active = entity_scan.get_active_scene(state)
    res = mention_grounding.ground_mentions(state, "旧怀表在哪")
    check("场景不匹配 → 不命中（log.scene != 当前场景）",
          res == [] and active.get("entity_id") == p2,
          f"res={res!r} active={active!r} p1={p1!r} p2={p2!r}")
    check("normalized 未出现在输入 → 不命中",
          mention_grounding.ground_mentions(state, "今天天气不错") == [],
          "input=今天天气不错")

    # ---- 5. 不写状态（不建实体 / 不改 mention_log）----
    state = StateStore()
    pid = _place(state, "书房", 0)
    eid = _item(state, "旧怀表", pid)
    _scan(state, "旧怀表")
    before = state.snapshot()
    before_ents = state.list_entities(only_world=False)
    before_log = entity_scan.get_mention_log(state)
    res = mention_grounding.ground_mentions(state, "旧怀表在桌上吗")
    after = state.snapshot()
    check("不写状态（snapshot 前后逐项一致）",
          bool(res) and before == after,
          f"equal={before == after} res={res!r}")
    check("不建实体（实体表前后一致）",
          before_ents == state.list_entities(only_world=False),
          f"before_n={len(before_ents)} after_n={len(state.list_entities(only_world=False))}")
    check("不改 mention_log（条目前后一致）",
          before_log == entity_scan.get_mention_log(state),
          f"before={before_log!r} after={entity_scan.get_mention_log(state)!r}")
    check("grounding 不 register_type / 不新增 typed_data 类型",
          before.get("typed_data") == after.get("typed_data"),
          f"types_before={sorted((before.get('typed_data') or {}))} "
          f"types_after={sorted((after.get('typed_data') or {}))}")

    # ---- 6. 别名候选 / casefold / 空输入 ----
    state = StateStore()
    pid = _place(state, "书房", 0)
    eid = _item(state, "旧怀表", pid)
    entity_scan.apply_mentions(
        state, [_mention("老怀表", kind="item", importance="minor",
                         alias_of="旧怀表")],
        entity_scan.known_entities(state), round_no=1,
        narrative_text="他把老怀表放在桌上。")
    res = mention_grounding.ground_mentions(state, "老怀表呢")
    row = res[0] if res else {}
    check("别名候选 → resolved（名字无命中再走别名）",
          len(res) == 1 and row.get("status") == "resolved"
          and row.get("candidates") == [eid],
          f"res={res!r}")

    state = StateStore()
    pid = _place(state, "码头", 0)
    eid = _item(state, "Lantern", pid)
    _scan(state, "Lantern")
    text = "the lantern is here"
    res = mention_grounding.ground_mentions(state, text)
    row = res[0] if res else {}
    check("casefold 匹配且 span 落回原输入坐标",
          len(res) == 1 and row.get("span") == [4, 11]
          and row.get("normalized") == "lantern"
          and row.get("candidates") == [eid]
          and text[4:11] == "lantern",
          f"res={res!r}")
    check("空输入 → []",
          mention_grounding.ground_mentions(state, "") == []
          and mention_grounding.ground_mentions(state, "   ") == [],
          "empty")

    # ---- 7. 不 import main ----
    check("不 import main（运行期 sys.modules）",
          "main" not in sys.modules,
          f"main_loaded={'main' in sys.modules}")
    test_imports = _imported_top_modules(Path(__file__).resolve())
    mod_imports = _imported_top_modules(
        Path(mention_grounding.__file__).resolve())
    check("不 import main（源码 AST：test 自身 / mention_grounding）",
          "main" not in test_imports and "main" not in mod_imports,
          f"test={sorted(test_imports)} mod={sorted(mod_imports)}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
