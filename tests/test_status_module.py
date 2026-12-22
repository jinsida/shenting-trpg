# -*- coding: utf-8 -*-
"""统一状态模块 status + conditions 兼容。

本测试只锁状态原语，不接引擎、不跑 50、不打包、不碰 8000：

  · 旧 condition 四键记录兼容：status 读取归一为 kind=condition，conditions
    旧 API 照常读 / 查，add_condition 仍写四键记录；
  · equipment（右鞋已脱，带 item_id）可列、可删、字段齐（kind/value/item_id/data）；
  · condition / equipment 不混查：list_conditions 过滤 equipment，
    status 按 kind 过滤，conditions 的 has/remove/add 判重不碰 equipment；
  · 重复 code 幂等；空名 / 非法 kind / 无 PC / 坏形态返回空 / False；
  · active 过滤；
  · 不建实体、不碰物品实体、不碰 hp/mp/san 等资源；
  · 不 import main / KP / game_loop（AST 静态扫描 + 进程内 sys.modules）。

运行：``python -X utf8 -B tests/test_status_module.py``

边界（不做）：
  · 不做中毒 tick / 装备穿脱效果 / 自动从叙事提取脱鞋；
  · 不改 fact / adjudication / fact_sheet 状态投影；
  · 不联网、不写存档、不碰端口。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402
from coc import conditions, status  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else "  " + detail))


def seeded(*, conditions_value=None) -> tuple[StateStore, str]:
    """带资源的 PC；可种入旧记录 / 坏形态。"""
    store = StateStore()
    store.set_round(7)
    core = {"name": "林远", "hp": 10, "hp_max": 12, "mp": 6, "san": 55}
    if conditions_value is not None:
        core["conditions"] = conditions_value
    pc_id = store.create_entity("pc", {"core": core}, source="test")
    return store, pc_id


def core_of(store: StateStore, pc_id: str) -> dict:
    return store.get_entity(pc_id)["data"]["core"]


# ============================================================
# 1. 旧 condition 四键记录兼容
# ============================================================
def test_old_four_key_compat() -> None:
    old = {"name": "中毒", "source": "event_apply", "added_at": 1712345678.5, "round": 3}
    store, pc_id = seeded(conditions_value=[old])

    listed = status.list_status(store)
    check("status 读出旧四键记录", len(listed) == 1 and listed[0].get("name") == "中毒",
          repr(listed))
    check("旧记录归一 kind=condition", listed[0].get("kind") == "condition", repr(listed[0]))
    check("旧记录 source/round/added_at 保真",
          listed[0].get("source") == "event_apply"
          and listed[0].get("round") == 3
          and listed[0].get("added_at") == 1712345678.5, repr(listed[0]))
    check("status.has_status 命中旧记录", status.has_status(store, "中毒") is True)
    check("status.has_status 限定 kind=condition 命中旧记录",
          status.has_status(store, "中毒", kind="condition") is True)
    check("status.has_status 限定 kind=equipment 不命中旧记录",
          status.has_status(store, "中毒", kind="equipment") is False)

    old_list = conditions.list_conditions(store)
    check("conditions 旧 API 仍读旧记录", old_list == [old], repr(old_list))
    check("conditions.has_condition 命中旧记录", conditions.has_condition(store, "中毒") is True)

    check("读面不写存储（旧记录原样）",
          core_of(store, pc_id)["conditions"] == [old],
          repr(core_of(store, pc_id)["conditions"]))

    # 旧 API 新增仍写四键记录，且 status 可读
    check("add_condition 成功", conditions.add_condition(store, "流血", "injury", 7) is True)
    rec = conditions.list_conditions(store)[-1]
    check("add_condition 仍写四键 name/source/added_at/round",
          set(rec) == {"name", "source", "added_at", "round"}, repr(rec))
    check("status 可读 add_condition 写入的记录",
          status.has_status(store, "流血") is True
          and any(r.get("name") == "流血" and r.get("kind") == "condition"
                  for r in status.list_status(store)), repr(status.list_status(store)))

    # status 写入的 condition，conditions 旧 API 也能读
    check("status.add_status(condition) 成功",
          status.add_status(store, "灼伤", kind="condition", source="test", round_no=7) is True)
    check("conditions 兼容 status 写入的 condition",
          conditions.has_condition(store, "灼伤") is True
          and any(r.get("name") == "灼伤" for r in conditions.list_conditions(store)))


# ============================================================
# 2. equipment：右鞋已脱，可列 / 可删 / 字段齐
# ============================================================
def test_equipment_right_shoe() -> None:
    store, pc_id = seeded()
    item_id = store.create_entity("item", {"core": {"name": "右鞋"}}, source="test")
    entities_before = len(store.list_entities())
    item_before = store.get_entity(item_id)

    ok = status.add_status(store, "右鞋已脱", kind="equipment", value=True,
                           item_id=item_id, data={"side": "right"},
                           source="test", round_no=7)
    check("add equipment 返回 True", ok is True)
    check("不建实体（实体数不变）", len(store.list_entities()) == entities_before,
          repr(len(store.list_entities())))
    check("物品实体未被改",
          store.get_entity(item_id) == item_before, repr(store.get_entity(item_id)))

    eq = status.list_status(store, kind="equipment")
    check("equipment 可列（1 条）", len(eq) == 1 and eq[0].get("name") == "右鞋已脱", repr(eq))
    rec = eq[0]
    check("equipment 带 kind=equipment/value/item_id/data",
          rec.get("kind") == "equipment" and rec.get("value") is True
          and rec.get("item_id") == item_id and rec.get("data") == {"side": "right"},
          repr(rec))
    check("status.has_status 命中 equipment",
          status.has_status(store, "右鞋已脱", kind="equipment") is True)
    check("status.has_status 不带 kind 也命中",
          status.has_status(store, "右鞋已脱") is True)

    check("remove_status(kind=equipment) 返回 True",
          status.remove_status(store, "右鞋已脱", kind="equipment") is True)
    check("删后 equipment 为空", status.list_status(store, kind="equipment") == [])
    check("删后 has_status False", status.has_status(store, "右鞋已脱") is False)
    check("删 equipment 不建 / 不删实体",
          len(store.list_entities()) == entities_before
          and store.get_entity(item_id) == item_before)
    check("重复删返回 False",
          status.remove_status(store, "右鞋已脱", kind="equipment") is False)

    # kind=None 删所有同 code（含 equipment）
    status.add_status(store, "右鞋已脱", kind="equipment", item_id=item_id)
    check("kind=None remove 可删 equipment",
          status.remove_status(store, "右鞋已脱") is True
          and status.list_status(store) == [])


# ============================================================
# 3. condition / equipment 不混查
# ============================================================
def test_kinds_do_not_mix() -> None:
    store, _pc = seeded()
    conditions.add_condition(store, "中毒", "event_apply", 7)
    status.add_status(store, "右鞋已脱", kind="equipment", item_id="item_x")
    status.add_status(store, "灼伤", kind="condition", source="test")

    cond_names = [r.get("name") for r in conditions.list_conditions(store)]
    check("conditions.list_conditions 只读 condition（过滤 equipment）",
          cond_names == ["中毒", "灼伤"], repr(cond_names))
    check("conditions.has_condition 不命中 equipment",
          conditions.has_condition(store, "右鞋已脱") is False)
    check("conditions.add_condition 不被 equipment 同名挡下",
          conditions.add_condition(store, "右鞋已脱", "t", 7) is True)
    # 上一步加了同名的 condition，先删回，避免干扰后续
    conditions.remove_condition(store, "右鞋已脱")

    check("status.list_status(kind=condition) 不含 equipment",
          [r.get("name") for r in status.list_status(store, kind="condition")]
          == ["中毒", "灼伤"],
          repr(status.list_status(store, kind="condition")))
    check("status.list_status(kind=equipment) 不含 condition",
          [r.get("name") for r in status.list_status(store, kind="equipment")]
          == ["右鞋已脱"],
          repr(status.list_status(store, kind="equipment")))
    check("has_status(kind=condition) 不命中 equipment",
          status.has_status(store, "右鞋已脱", kind="condition") is False)
    check("has_status(kind=equipment) 不命中 condition",
          status.has_status(store, "中毒", kind="equipment") is False)

    check("conditions.remove_condition 不删 equipment",
          conditions.remove_condition(store, "右鞋已脱") is False
          and status.has_status(store, "右鞋已脱") is True)
    check("conditions.remove_condition 只删 condition 且保留 equipment",
          conditions.remove_condition(store, "中毒") is True
          and conditions.has_condition(store, "中毒") is False
          and status.has_status(store, "右鞋已脱") is True)

    check("remove_status(kind=condition) 不删 equipment",
          status.remove_status(store, "右鞋已脱", kind="condition") is False
          and status.has_status(store, "右鞋已脱") is True)
    check("remove_status(kind=equipment) 不删同 code condition",
          status.add_status(store, "同名", kind="condition") is True
          and status.add_status(store, "同名", kind="equipment") is True
          and status.remove_status(store, "同名", kind="equipment") is True
          and status.has_status(store, "同名", kind="condition") is True,
          repr(status.list_status(store)))


# ============================================================
# 4. 重复 / 空 / 非法 kind / 无 PC / 坏形态 / active
# ============================================================
def test_duplicates_and_bad_inputs() -> None:
    store, pc_id = seeded()
    check("首次 add condition True", status.add_status(store, "中毒", kind="condition") is True)
    check("重复 add condition False（幂等）",
          status.add_status(store, "中毒", kind="condition") is False)
    check("去空白后同名也判重",
          status.add_status(store, "  中毒  ", kind="condition") is False)
    check("重复后只留一条",
          len([r for r in status.list_status(store) if r.get("name") == "中毒"]) == 1,
          repr(status.list_status(store)))

    check("首次 add equipment True",
          status.add_status(store, "右鞋已脱", kind="equipment", item_id="item_x") is True)
    check("重复 add equipment False（幂等）",
          status.add_status(store, "右鞋已脱", kind="equipment", item_id="other") is False)
    eq = status.list_status(store, kind="equipment")
    check("幂等不改写第一条 equipment（item_id 不变）",
          len(eq) == 1 and eq[0].get("item_id") == "item_x", repr(eq))

    check("空名 add False", status.add_status(store, "", kind="condition") is False)
    check("空白名 add False", status.add_status(store, "   ", kind="condition") is False)
    check("None 名 add False", status.add_status(store, None, kind="condition") is False)
    check("空名 equipment add False",
          status.add_status(store, "", kind="equipment", item_id="i") is False)
    check("非法 kind add False",
          status.add_status(store, "x", kind="poison") is False)
    check("非法 kind list 为空", status.list_status(store, kind="poison") == [])
    check("非法 kind has False", status.has_status(store, "中毒", kind="poison") is False)
    check("非法 kind remove False", status.remove_status(store, "中毒", kind="poison") is False)
    check("空名 has False", status.has_status(store, "") is False)
    check("空名 remove False", status.remove_status(store, "") is False)

    check("status 模块常量 KINDS",
          status.KINDS == ("condition", "equipment"), repr(status.KINDS))

    # active
    check("add active=False True",
          status.add_status(store, "昏睡", kind="condition", active=False) is True)
    check("默认 list 不列 active=False",
          all(r.get("name") != "昏睡" for r in status.list_status(store)),
          repr(status.list_status(store)))
    check("active_only=False 列出 active=False",
          any(r.get("name") == "昏睡" for r in status.list_status(store, active_only=False)))
    check("has_status 不认 active=False", status.has_status(store, "昏睡") is False)

    # 资源隔离
    resources = {k: core_of(store, pc_id).get(k) for k in ("hp", "mp", "san", "hp_max")}
    check("add equipment 后资源不变",
          status.add_status(store, "左鞋已脱", kind="equipment", item_id="item_y") is True
          and {k: core_of(store, pc_id).get(k) for k in resources} == resources,
          repr(core_of(store, pc_id)))
    check("core 只多出 conditions 键",
          set(core_of(store, pc_id)) == {"name", "hp", "hp_max", "mp", "san", "conditions"},
          repr(core_of(store, pc_id)))

    # 无 PC
    empty = StateStore()
    check("无 PC list_status 空", status.list_status(empty) == [])
    check("无 PC list_status(kind=equipment) 空",
          status.list_status(empty, kind="equipment") == [])
    check("无 PC has_status False", status.has_status(empty, "中毒") is False)
    check("无 PC add_status False",
          status.add_status(empty, "中毒", kind="condition") is False)
    check("无 PC remove_status False",
          status.remove_status(empty, "中毒") is False)
    check("无 PC 未被建实体", len(empty.list_entities()) == 0)

    # 坏形态
    bad_state = object()
    check("坏 state list 空", status.list_status(bad_state) == [])
    check("坏 state has False", status.has_status(bad_state, "中毒") is False)
    check("坏 state add False",
          status.add_status(bad_state, "中毒", kind="condition") is False)

    broken, _ = seeded(conditions_value="不是列表")
    check("坏 core.conditions list 读空", status.list_status(broken) == [])
    check("坏 core.conditions conditions 读空", conditions.list_conditions(broken) == [])
    check("坏 core.conditions 仍可 add",
          status.add_status(broken, "中毒", kind="condition") is True
          and status.has_status(broken, "中毒") is True)


# ============================================================
# 5. 不建实体（total / 同名）
# ============================================================
def test_no_entity_created() -> None:
    store, _pc = seeded()
    before = len(store.list_entities())
    status.add_status(store, "右鞋已脱", kind="equipment", item_id="item_x")
    status.add_status(store, "中毒", kind="condition")
    after_entities = store.list_entities()
    check("状态写入不新增实体", len(after_entities) == before,
          "%d -> %d" % (before, len(after_entities)))
    names = [str(e.get("data", {}).get("core", {}).get("name", "")) for e in after_entities]
    check("未建同名实体", "右鞋已脱" not in names and "中毒" not in names, repr(names))
    check("未建 item 实体",
          all(e.get("type") != "item" for e in after_entities), repr(names))


# ============================================================
# 6. 不 import main / KP / game_loop
# ============================================================
def _import_targets(path: Path) -> list[str]:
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


def test_no_main_or_kp_import() -> None:
    for name in ("status.py", "conditions.py"):
        path = ROOT / "coc" / name
        imports = _import_targets(path)
        bad = [m for m in imports if _forbidden(m)]
        check("%s 不 import main / game_loop / KP / companion" % name,
              not bad, "imports=%r bad=%r" % (imports, bad))

    loaded = sorted(m for m in sys.modules if _forbidden(m))
    check("导入 status/conditions 后进程未加载 main / game_loop / KP / companion",
          not loaded, repr(loaded))


def main() -> int:
    print("统一状态模块（status）：")
    test_old_four_key_compat()
    test_equipment_right_shoe()
    test_kinds_do_not_mix()
    test_duplicates_and_bad_inputs()
    test_no_entity_created()
    test_no_main_or_kp_import()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
