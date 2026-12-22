# -*- coding: utf-8 -*-
"""A5.1 事实索引测试（2026-12-12）
================================
覆盖约定 §三.1：
  1. 人物 / 地点 / 物品 / 线索四类都能投影；
  2. 上限：人物 ≤8、地点 ≤4、物品 ≤6、线索 ≤4、整块 ≤450 字；
  3. 空状态 → 空串（不注空标题）；
  4. 无写：调用前后 StateStore 快照（含审计）逐项相等；
  5. 不 import ``coc`` / ``main``；源码只 import 标准库（本模块仅 ``__future__``）；
  6. 坏档/缺读口 → 返回空串或跳过，不抛异常。

运行：``python -B tests/test_fact_index.py``
只依赖 engine.state_store（造状态）+ engine.fact_index；不装配引擎、不联网、
不写存档/日志。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_MODULES_BEFORE_IMPORT = set(sys.modules)
from engine.state_store import StateStore  # noqa: E402
from engine import fact_index as _fact_index_mod  # noqa: E402
from engine.fact_index import (  # noqa: E402
    MAX_CLUES,
    MAX_ITEMS,
    MAX_PEOPLE,
    MAX_PLACES,
    MAX_TOTAL_CHARS,
    build_fact_index,
)

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "engine" / "fact_index.py"
HEAD_PEOPLE = "【已知人物】"
HEAD_PLACES = "【已知地点】"
HEAD_ITEMS = "【随身物品】"
HEAD_CLUES = "【未解线索】"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def section(text: str, head: str) -> list[str]:
    """取某段的名字列表（段不存在 → []）。"""
    for line in str(text or "").splitlines():
        if line.startswith(head):
            body = line[len(head):]
            return [x for x in body.split("；") if x]
    return []


def make_state() -> StateStore:
    """四类齐全的小世界：1 PC / 3 NPC / 3 地点 / 3 物品 / 3 线索。"""
    state = StateStore()
    for type_name in ("npc_location", "clock", "clue"):
        state.register_type(type_name)
    state.set_round(6)

    book = state.create_entity("item", {"core": {"name": "灯室记录簿"}})
    key = state.create_entity("item", {"core": {"name": "铜钥匙"}})
    tide = state.create_entity("item", {"core": {"name": "潮汐表"}})
    state.create_entity("pc", {"core": {
        "name": "林远", "possessions": [book, key, tide]}})

    thomas = state.create_entity("npc", {"core": {"name": "托马斯·格林"}})
    fisherman = state.create_entity("npc", {"core": {"name": "老渔夫"}})
    boatman = state.create_entity("npc", {"core": {"name": "船工"}})

    state.set_data("npc_location", "locations", {
        thomas: {"status": "present", "last_interact_round": 5,
                 "last_updated_round": 6},
        fisherman: {"status": "nearby", "last_known_place": "码头",
                    "last_interact_round": 3, "last_updated_round": 3},
        boatman: {"status": "unknown", "last_interact_round": 1,
                  "last_updated_round": 1},
    })
    state.set_data("clock", "now", {"day": 2, "slot": "夜晚",
                                    "place": "海鸥旅社"})

    state.create_entity("place", {"core": {"name": "海鸥旅社"}})
    state.create_entity("place", {"core": {"name": "灯塔"}})
    state.create_entity("place", {"core": {"name": "警察局"}})

    state.set_data("clue", "board", {
        "clue_1": {"id": "clue_1", "name": "船尾鱼形记号", "round": 2},
        "clue_2": {"id": "clue_2", "name": "十点十分停摆", "round": 4},
        "clue_3": {"id": "clue_3", "name": "旧报纸剪角", "round": 3},
    })
    return state


# ============================================================
# 1. 四类投影
# ============================================================
def test_sections() -> None:
    state = make_state()
    text = build_fact_index(state)

    people = section(text, HEAD_PEOPLE)
    places = section(text, HEAD_PLACES)
    items = section(text, HEAD_ITEMS)
    clues = section(text, HEAD_CLUES)
    check("人物段：在场/他处/下落不明三态齐、PC 不入人物段",
          people == ["托马斯·格林（在场·海鸥旅社）", "老渔夫（他处·码头）",
                     "船工（下落不明）"]
          and all("林远" not in p for p in people),
          str(people))
    check("地点段：当前所在（海鸥旅社）首位，其余地点在",
          places[:1] == ["海鸥旅社"] and set(places) == {"海鸥旅社", "灯塔", "警察局"},
          str(places))
    check("物品段：PC possessions 投影成名字（顺序不变）",
          items == ["灯室记录簿", "铜钥匙", "潮汐表"], str(items))
    check("线索段：按登记轮次从近到远（4→3→2）",
          clues == ["十点十分停摆", "旧报纸剪角", "船尾鱼形记号"], str(clues))
    check("整块是四行短块、段头固定顺序",
          [ln.split("】")[0] + "】" for ln in text.splitlines()]
          == [HEAD_PEOPLE, HEAD_PLACES, HEAD_ITEMS, HEAD_CLUES],
          text.replace("\n", "⏎"))
    check("总长 ≤450 字", len(text) <= MAX_TOTAL_CHARS, f"len={len(text)}")


def test_default_present() -> None:
    state = StateStore()
    state.register_type("npc_location")
    state.create_entity("npc", {"core": {"name": "无名氏"}})
    text = build_fact_index(state)
    # 无位置记录 = 默认在场；无地点 → 只注「在场」，不注空「·」
    check("无位置记录默认在场、无地点不注空·",
          section(text, HEAD_PEOPLE) == ["无名氏（在场）"], text)


# ============================================================
# 2. 上限
# ============================================================
def test_limits() -> None:
    state = StateStore()
    for type_name in ("npc_location", "clock", "clue"):
        state.register_type(type_name)
    state.set_data("clock", "now", {"place": "当前地点"})
    locs = {}
    for i in range(12):
        eid = state.create_entity("npc", {"core": {"name": f"人物{i:02d}"}})
        locs[eid] = {"status": "present"}
    state.set_data("npc_location", "locations", locs)
    for i in range(8):
        state.create_entity("place", {"core": {"name": f"地点{i:02d}"}})
    items = [state.create_entity("item", {"core": {"name": f"物品{i:02d}"}})
             for i in range(10)]
    state.create_entity("pc", {"core": {"name": "测试员", "possessions": items}})
    state.set_data("clue", "board", {
        f"c{i}": {"id": f"c{i}", "name": f"线索{i:02d}", "round": i}
        for i in range(8)
    })

    text = build_fact_index(state)
    people = section(text, HEAD_PEOPLE)
    places = section(text, HEAD_PLACES)
    its = section(text, HEAD_ITEMS)
    clues = section(text, HEAD_CLUES)
    check("上限：人物 ≤8",
          0 < len(people) <= MAX_PEOPLE, f"people={len(people)}")
    check("上限：地点 ≤4",
          0 < len(places) <= MAX_PLACES, f"places={len(places)}")
    check("上限：物品 ≤6",
          0 < len(its) <= MAX_ITEMS, f"items={len(its)}")
    check("上限：线索 ≤4",
          0 < len(clues) <= MAX_CLUES, f"clues={len(clues)}")
    check("上限：总长 ≤450 字", len(text) <= MAX_TOTAL_CHARS, f"len={len(text)}")


def test_budget_trim_long_names() -> None:
    """超长名字压测：逐条让位后仍守住 450 字硬上限。"""
    state = StateStore()
    state.register_type("npc_location")
    long_name = "很长的名字" * 10          # 50 字
    locs = {}
    for i in range(10):
        eid = state.create_entity("npc", {"core": {"name": f"{long_name}{i}"}})
        locs[eid] = {"status": "present"}
    state.set_data("npc_location", "locations", locs)
    text = build_fact_index(state)
    check("超长名字：总长仍 ≤450 字",
          bool(text) and len(text) <= MAX_TOTAL_CHARS, f"len={len(text)}")
    check("超长名字：不注空标题（无人物则整块空）",
          bool(section(text, HEAD_PEOPLE)) or text == "", text[:60])


# ============================================================
# 3. 空 / 坏档
# ============================================================
def test_empty() -> None:
    check("空 StateStore → 空串", build_fact_index(StateStore()) == "")
    check("无读口替身 → 空串", build_fact_index(object()) == "")


class _BrokenState:
    def list_entities(self):
        raise RuntimeError("坏档：实体表读失败")

    def get_data(self, *args, **kwargs):
        raise RuntimeError("坏档：typed_data 读失败")


class _WeirdState:
    def list_entities(self):
        return [None, 42, {"id": "npc_1", "type": "npc", "data": None},
                {"id": "place_1", "type": "place", "data": {"core": {}}}]

    def get_data(self, *args, **kwargs):
        return "不是字典"          # 坏类型应被 _as_dict 吞掉


class _NonIterableState:
    def list_entities(self):
        return 42                 # 坏表类型：不可迭代 → 按空表处理

    def get_data(self, *args, **kwargs):
        return {}


def test_broken_state() -> None:
    check("读口全抛异常 → 空串（不抛出）",
          build_fact_index(_BrokenState()) == "")
    check("坏实体行/坏字段 → 跳过（不抛、不编）",
          build_fact_index(_WeirdState()) == "")
    check("实体表返回不可迭代值 → 空串（不抛出）",
          build_fact_index(_NonIterableState()) == "")


# ============================================================
# 4. 无写
# ============================================================
def test_readonly() -> None:
    state = make_state()
    snap_before = state.snapshot()
    audit_before = len(snap_before["audit"])
    round_before = state.get_round()

    first = build_fact_index(state)
    second = build_fact_index(state)
    snap_after = state.snapshot()

    check("无写：两次调用输出一致", first == second)
    check("无写：StateStore 快照逐项相等（实体/标签/事件/typed_data/审计/轮次）",
          snap_after == snap_before,
          "snapshot changed")
    check("无写：审计条数不增、轮次不变",
          len(snap_after["audit"]) == audit_before
          and state.get_round() == round_before)


# ============================================================
# 5. import 边界
# ============================================================
def test_import_boundary() -> None:
    new_modules = set(sys.modules) - _MODULES_BEFORE_IMPORT
    forbidden = sorted(
        name for name in new_modules
        if name in {"main", "coc"} or name.startswith("coc."))
    check("未 import coc / main", not forbidden, f"new_forbidden={forbidden}")

    tree = ast.parse(ENGINE_FILE.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    roots = {name.split(".")[0] for name in imported}
    check("源码只 import 标准库（本模块仅 __future__；无 coc/main）",
          roots <= {"__future__"} and not (roots & {"coc", "main"}),
          f"imports={sorted(imported)}")
    check("fact_index 可被独立导入（无引擎装配副作用）",
          callable(_fact_index_mod.build_fact_index))


def main() -> int:
    print("A5.1 事实索引测试：")
    test_sections()
    test_default_present()
    test_limits()
    test_budget_trim_long_names()
    test_empty()
    test_broken_state()
    test_readonly()
    test_import_boundary()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
