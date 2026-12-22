# -*- coding: utf-8 -*-
"""临时藏身后端骨架测试。


覆盖
----
  · enter 成功：字段精确、默认值、temporary=True、扩展类型已注册；
  · SIZ 失败：返回 ``{ok: False, reason: "siz_failed"}``，整状态不写；
  · source / parent 不存在：返回 reason、不补造、不写；
  · leave：撤销当前 PC、重复 leave 不写、多 PC 互不影响；
  · active / snapshot：缺失与坏档读空、返回副本隔离；
  · 无永久侧写：不创建/修改实体、placement、place_tree、scene active、
    scene_graph；typed_data 只多 temporary_hide.active；
  · 状态往返：snapshot → JSON → 新 StateStore.restore 后 active / leave 可用；
  · 静态边界：模块只 import __future__，不加载 main / KP / game_loop。

运行：``python -X utf8 -B tests/test_temporary_hide.py``
"""
from __future__ import annotations

import ast
import copy
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402
from coc import temporary_hide  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
EXPECTED_FIELDS = {
    "source_entity_id", "source_kind", "slot", "parent_id",
    "visible_on_map", "observation_skill", "declared_duration",
    "pursuit_luck_roll", "round", "temporary",
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else "  " + detail))


def seeded() -> tuple[StateStore, dict]:
    """PC + 父地点 + 木箱载体；另放 place_tree / scene / scene_graph 作为对照面。"""
    store = StateStore()
    store.set_round(3)
    for name in ("place_tree", "scene", "scene_graph"):
        store.register_type(name, version=1, description="测试对照：" + name)
    place = store.create_entity(
        "place", {"core": {"name": "卧室"}}, source="test", round_no=3)
    pc = store.create_entity(
        "pc", {"core": {"name": "林远"}}, source="test", round_no=3)
    box = store.create_entity(
        "item", {
            "core": {"name": "木箱"},
            "placement": {
                "importance": "minor",
                "scene_id": place,
                "parent_id": "",
                "slot": "床底",
                "coord": place + "//床底",
            },
        },
        source="test", round_no=3)
    store.set_data("place_tree", "places", {
        place: {"id": place, "name": "卧室", "parent_id": ""},
    }, source="test")
    store.set_data("scene", "active", {
        "entity_id": place, "name": "卧室", "round": 3,
    }, source="test")
    store.set_data("scene_graph", "graph", {
        "placement": place,
        "places": {place: {"name": "卧室"}},
    }, source="test")
    return store, {"pc": pc, "place": place, "box": box}


def _enter_defaults(store: StateStore, ids: dict) -> dict:
    return temporary_hide.enter(
        store,
        pc_id=ids["pc"],
        source_entity_id=ids["box"],
        parent_id=ids["place"],
        siz_success=True,
    )


# ============================================================
# 1. enter 成功：字段 / 默认值 / 类型注册
# ============================================================
def test_enter_success_fields() -> None:
    store, ids = seeded()
    res = temporary_hide.enter(
        store,
        pc_id=ids["pc"],
        source_entity_id=ids["box"],
        parent_id=ids["place"],
        siz_success=True,
        slot="床底",
        visible_on_map=False,
        observation_skill="潜行",
        declared_duration="10分钟",
        pursuit_luck_roll=True,
        round_no=7,
    )
    rec = temporary_hide.active(store, ids["pc"])

    check("enter 成功 ok=True", res.get("ok") is True, repr(res))
    check("enter 返回 record 副本且与 active 一致",
          isinstance(res.get("record"), dict) and res["record"] == rec,
          repr(res))
    check("active 字段精确为约定十字段", set(rec) == EXPECTED_FIELDS, repr(rec))
    check("slot 原样保留", rec.get("slot") == "床底", repr(rec))
    check("carrier source_entity_id 保留",
          rec.get("source_entity_id") == ids["box"], repr(rec))
    check("source_kind 取载体实体 type=item", rec.get("source_kind") == "item",
          repr(rec))
    check("parent_id 保留", rec.get("parent_id") == ids["place"], repr(rec))
    check("visible_on_map=False 保留", rec.get("visible_on_map") is False, repr(rec))
    check("observation_skill 保留", rec.get("observation_skill") == "潜行", repr(rec))
    check("declared_duration 保留", rec.get("declared_duration") == "10分钟", repr(rec))
    check("pursuit_luck_roll=True 保留", rec.get("pursuit_luck_roll") is True,
          repr(rec))
    check("round 取入参 round_no=7（不是 state 当前轮 3）",
          rec.get("round") == 7, repr(rec))
    check("temporary=True", rec.get("temporary") is True, repr(rec))
    types = store.list_types()
    check("temporary_hide 已注册且 core=False",
          "temporary_hide" in types
          and types["temporary_hide"].get("core") is False,
          repr(types.get("temporary_hide")))


def test_enter_defaults_and_reenter() -> None:
    store, ids = seeded()
    res = _enter_defaults(store, ids)
    rec = temporary_hide.active(store, ids["pc"])
    check("默认 enter 成功", res.get("ok") is True, repr(res))
    check("默认 slot=inside", rec.get("slot") == "inside", repr(rec))
    check("默认 visible_on_map=True", rec.get("visible_on_map") is True, repr(rec))
    check("默认 observation_skill=侦察",
          rec.get("observation_skill") == "侦察", repr(rec))
    check("默认 declared_duration=''", rec.get("declared_duration") == "", repr(rec))
    check("默认 pursuit_luck_roll=False",
          rec.get("pursuit_luck_roll") is False, repr(rec))
    check("默认 round=0", rec.get("round") == 0, repr(rec))

    res2 = temporary_hide.enter(
        store,
        pc_id=ids["pc"],
        source_entity_id=ids["box"],
        parent_id=ids["place"],
        siz_success=True,
        slot="under_bed",
        round_no=8,
    )
    rec2 = temporary_hide.active(store, ids["pc"])
    check("同 PC 再次 enter 覆盖为最新记录",
          res2.get("ok") is True and rec2.get("slot") == "under_bed"
          and rec2.get("round") == 8, repr(rec2))
    check("同 PC 只保留一条 active",
          list(temporary_hide.snapshot(store)) == [ids["pc"]],
          repr(temporary_hide.snapshot(store)))


# ============================================================
# 2. SIZ 失败：精确结果、零写入（含类型/审计）
# ============================================================
def test_siz_failed_no_write() -> None:
    store, ids = seeded()
    before = store.snapshot()
    res = temporary_hide.enter(
        store,
        pc_id=ids["pc"],
        source_entity_id=ids["box"],
        parent_id=ids["place"],
        siz_success=False,
        slot="inside",
    )
    after = store.snapshot()
    check("SIZ 失败返回精确结果",
          res == {"ok": False, "reason": "siz_failed"}, repr(res))
    check("SIZ 失败 active 为空",
          temporary_hide.active(store, ids["pc"]) == {}, "")
    check("SIZ 失败整状态快照不变（含类型/typed_data/审计）",
          after == before, repr(sorted(after.keys())))
    check("SIZ 失败不注册 temporary_hide 类型",
          "temporary_hide" not in store.list_types(), repr(store.list_types()))


# ============================================================
# 3. source / parent 引用校验
# ============================================================
def test_enter_reference_validation() -> None:
    store, ids = seeded()
    before = store.snapshot()

    r_source = temporary_hide.enter(
        store,
        pc_id=ids["pc"],
        source_entity_id="item_999",
        parent_id=ids["place"],
        siz_success=True,
    )
    check("source 不存在 → source_entity_missing",
          r_source == {"ok": False, "reason": "source_entity_missing"},
          repr(r_source))
    check("source 缺失不改变状态", store.snapshot() == before, "")

    r_parent = temporary_hide.enter(
        store,
        pc_id=ids["pc"],
        source_entity_id=ids["box"],
        parent_id="place_999",
        siz_success=True,
    )
    check("parent 不存在 → parent_entity_missing",
          r_parent == {"ok": False, "reason": "parent_entity_missing"},
          repr(r_parent))
    check("parent 缺失不改变状态", store.snapshot() == before, "")

    r_empty_parent = temporary_hide.enter(
        store,
        pc_id=ids["pc"],
        source_entity_id=ids["box"],
        parent_id="",
        siz_success=True,
    )
    check("空 parent 也不写（父地点是临时场景锚点）",
          r_empty_parent == {"ok": False, "reason": "parent_entity_missing"},
          repr(r_empty_parent))
    check("空 parent 不改变状态", store.snapshot() == before, "")
    check("校验失败后 active 仍为空",
          temporary_hide.active(store, ids["pc"]) == {}, "")


# ============================================================
# 4. leave：撤销 / 重复 leave / 多 PC 隔离
# ============================================================
def test_leave_and_repeat() -> None:
    store, ids = seeded()
    _enter_defaults(store, ids)
    rec = temporary_hide.active(store, ids["pc"])

    res = temporary_hide.leave(store, pc_id=ids["pc"])
    check("leave 成功 ok=True 且返回被撤记录",
          res.get("ok") is True and res.get("record") == rec, repr(res))
    check("leave 后 active 为空",
          temporary_hide.active(store, ids["pc"]) == {}, "")
    check("leave 后 snapshot 为空",
          temporary_hide.snapshot(store) == {}, repr(temporary_hide.snapshot(store)))

    before = store.snapshot()
    res2 = temporary_hide.leave(store, pc_id=ids["pc"])
    check("重复 leave → not_hidden",
          res2 == {"ok": False, "reason": "not_hidden"}, repr(res2))
    check("重复 leave 不写状态", store.snapshot() == before, "")


def test_multi_pc_and_snapshot_copy() -> None:
    store, ids = seeded()
    pc2 = store.create_entity(
        "pc", {"core": {"name": "周"}}, source="test", round_no=3)
    box2 = store.create_entity(
        "item", {"core": {"name": "衣柜"}}, source="test", round_no=3)
    _enter_defaults(store, ids)
    temporary_hide.enter(
        store,
        pc_id=pc2,
        source_entity_id=box2,
        parent_id=ids["place"],
        siz_success=True,
        slot="inside",
        round_no=4,
    )

    snap = temporary_hide.snapshot(store)
    check("snapshot 含两个 PC",
          set(snap) == {ids["pc"], pc2}, repr(sorted(snap)))
    snap[ids["pc"]]["slot"] = "mutated"
    check("snapshot 返回值与 state 隔离",
          temporary_hide.active(store, ids["pc"]).get("slot") == "inside",
          repr(temporary_hide.active(store, ids["pc"])))
    active_copy = temporary_hide.active(store, ids["pc"])
    active_copy["slot"] = "mutated-again"
    check("active 返回值与 state 隔离",
          temporary_hide.active(store, ids["pc"]).get("slot") == "inside",
          repr(temporary_hide.active(store, ids["pc"])))

    temporary_hide.leave(store, pc_id=ids["pc"])
    check("leave 一个 PC 不影响另一个 PC",
          temporary_hide.active(store, ids["pc"]) == {}
          and temporary_hide.active(store, pc2).get("source_entity_id") == box2,
          repr(temporary_hide.snapshot(store)))
    check("snapshot 只剩另一个 PC",
          set(temporary_hide.snapshot(store)) == {pc2},
          repr(sorted(temporary_hide.snapshot(store))))


# ============================================================
# 5. active 读取：缺失 / 坏档
# ============================================================
def test_active_missing_and_bad_shape() -> None:
    store, ids = seeded()
    check("未 enter 时 active 为空",
          temporary_hide.active(store, ids["pc"]) == {}, "")
    check("未 enter 时 snapshot 为空",
          temporary_hide.snapshot(store) == {}, "")
    check("空 pc_id 读空", temporary_hide.active(store, "") == {}, "")
    check("未注册临时类型时也不抛（只读防呆）",
          temporary_hide.active(store, "pc_999") == {}, "")

    store.register_type("temporary_hide", version=1, description="测试坏档")
    store.set_data("temporary_hide", "active", ["not", "a", "dict"],
                   source="test")
    check("active 记录表为非 dict → 读空",
          temporary_hide.active(store, ids["pc"]) == {}, "")
    check("snapshot 遇坏档 → 读空",
          temporary_hide.snapshot(store) == {}, "")
    before = store.snapshot()
    res = temporary_hide.leave(store, pc_id=ids["pc"])
    check("坏档 leave → not_hidden 且不写状态",
          res == {"ok": False, "reason": "not_hidden"}
          and store.snapshot() == before, repr(res))


# ============================================================
# 6. 无永久侧写（实体 / placement / place_tree / scene active / 图）
# ============================================================
def test_no_permanent_state_written() -> None:
    store, ids = seeded()
    before = store.snapshot()
    res = temporary_hide.enter(
        store,
        pc_id=ids["pc"],
        source_entity_id=ids["box"],
        parent_id=ids["place"],
        siz_success=True,
        slot="床底",
        visible_on_map=True,
        round_no=7,
    )
    after = store.snapshot()
    rec = temporary_hide.active(store, ids["pc"])

    check("无永久侧写测试：enter 成功", res.get("ok") is True, repr(res))
    for key in ("entities", "id_counters", "tags", "tag_index", "events",
                "foundation_layers", "round_no"):
        check("enter 不改 " + key, after[key] == before[key],
              repr({key: after[key]}))
    check("实体 id 集合不变（无永久 place 新建）",
          set(after["entities"]) == set(before["entities"]),
          repr(sorted(after["entities"])))
    check("source 载体 placement 不变",
          after["entities"][ids["box"]]["data"].get("placement")
          == before["entities"][ids["box"]]["data"].get("placement"),
          repr(after["entities"][ids["box"]]["data"].get("placement")))
    check("place_tree 不变",
          after["typed_data"].get("place_tree")
          == before["typed_data"].get("place_tree"), "")
    check("scene active 不变",
          after["typed_data"].get("scene")
          == before["typed_data"].get("scene"), "")
    check("scene_graph 不变",
          after["typed_data"].get("scene_graph")
          == before["typed_data"].get("scene_graph"), "")

    expected_typed = copy.deepcopy(before["typed_data"])
    expected_typed["temporary_hide"] = {"active": {ids["pc"]: rec}}
    check("typed_data 只新增 temporary_hide.active（临时记录，非永久实体）",
          after["typed_data"] == expected_typed,
          repr(sorted(after["typed_data"].keys())))


# ============================================================
# 7. 状态往返：snapshot → JSON → restore
# ============================================================
def test_state_roundtrip() -> None:
    store, ids = seeded()
    _enter_defaults(store, ids)
    rec = temporary_hide.active(store, ids["pc"])

    raw = json.dumps(store.snapshot(), ensure_ascii=False)
    snap = json.loads(raw)
    restored = StateStore()
    restored.restore(snap)

    check("snapshot JSON 往返后 active 与写入一致",
          temporary_hide.active(restored, ids["pc"]) == rec,
          repr(temporary_hide.active(restored, ids["pc"])))
    check("restored 类型含 temporary_hide",
          "temporary_hide" in restored.list_types(),
          repr(restored.list_types().keys()))
    check("restored snapshot 与写入一致",
          temporary_hide.snapshot(restored) == {ids["pc"]: rec},
          repr(temporary_hide.snapshot(restored)))
    res = temporary_hide.leave(restored, pc_id=ids["pc"])
    check("restore 后可 leave 且 active 清空",
          res.get("ok") is True
          and temporary_hide.active(restored, ids["pc"]) == {},
          repr(res))


# ============================================================
# 8. 静态边界：不 import 随机/骰子/玩家输入/地图/KP
# ============================================================
def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(node.module)
    return out


def _forbidden(module: str) -> bool:
    parts = module.split(".")
    if parts and parts[0] in {"main", "game_loop", "companion"}:
        return True
    if len(parts) >= 2 and parts[0] == "engine" and parts[1] in {"main", "game_loop"}:
        return True
    return any(p.startswith("kp_") for p in parts)


def test_no_runtime_imports_or_dice() -> None:
    path = ROOT / "coc" / "temporary_hide.py"
    mods = _imports(path)
    check("temporary_hide.py 只有 __future__ import（无 random/骰子/地图/KP）",
          set(mods) <= {"__future__"}, repr(mods))
    loaded = sorted(m for m in sys.modules if _forbidden(m))
    check("导入 temporary_hide 后进程未加载 main / game_loop / KP / companion",
          not loaded, repr(loaded))


def main() -> int:
    print("临时藏身后端骨架（temporary_hide）：")
    test_enter_success_fields()
    test_enter_defaults_and_reenter()
    test_siz_failed_no_write()
    test_enter_reference_validation()
    test_leave_and_repeat()
    test_multi_pc_and_snapshot_copy()
    test_active_missing_and_bad_shape()
    test_no_permanent_state_written()
    test_state_roundtrip()
    test_no_runtime_imports_or_dice()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
