# -*- coding: utf-8 -*-
"""布尔条件 add/list/幂等/remove/资源隔离。

本测试只锁 ``coc/conditions.py`` 的四件最小面，不接引擎、不跑 30、不碰 8000：

  · add / list：四键记录（name / source / added_at / round）、保序、has；
  · 重复 add：唯一名幂等（不追加、不改写第一条记录）；
  · remove：删掉同名、其余保序；不存在的 remove → False；
  · 无 PC：读空、写 False（有序度，不抛新异常）；
  · 不碰资源：add/remove 前后 ``core.hp`` / ``core.mp`` / ``core.san``
    与其它 core 字段不变；
  · 不 import main / KP / game_loop（AST 静态扫描 + 进程内 sys.modules）。

运行：``python -X utf8 -B tests/test_conditions.py``

边界（不做）：
  · 不做持续时间 / 叠加（条件只有布尔存在）；
  · 不测规则 / 提示词接线（本刀未接）；
  · 不 import main / KP / game_loop；不联网、不写存档、不碰端口。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402
from coc import conditions  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else "  " + detail))


def seeded() -> tuple[StateStore, str]:
    """一个带资源字段的 PC：hp / mp / san 是「不许碰」的对照面。"""
    store = StateStore()
    store.set_round(5)
    pc_id = store.create_entity(
        "pc",
        {"core": {"name": "林远", "hp": 10, "hp_max": 12, "mp": 6, "san": 55}},
        source="test",
    )
    return store, pc_id


def core_of(store: StateStore, pc_id: str) -> dict:
    return store.get_entity(pc_id)["data"]["core"]


def names_of(store: StateStore) -> list[str]:
    return [rec.get("name") for rec in conditions.list_conditions(store)]


# ============================================================
# 1. add / list
# ============================================================
def test_add_and_list() -> None:
    store, _pc = seeded()
    check("首次 add 返回 True", conditions.add_condition(store, "中毒", "event_apply", 5) is True)
    check("第二个 add 返回 True", conditions.add_condition(store, "流血", "injury", 6) is True)

    conds = conditions.list_conditions(store)
    check("list 两条、保序", names_of(store) == ["中毒", "流血"],
          repr(names_of(store)))
    check("has 命中已加条件",
          conditions.has_condition(store, "中毒") and conditions.has_condition(store, "流血"))

    rec = conds[0]
    check("记录恰为四键 name/source/added_at/round",
          set(rec) == {"name", "source", "added_at", "round"}, repr(rec))
    check("记录字段值正确",
          rec.get("name") == "中毒" and rec.get("source") == "event_apply"
          and rec.get("round") == 5,
          repr(rec))
    check("added_at 为时间戳（float > 0）",
          isinstance(rec.get("added_at"), float) and rec["added_at"] > 0,
          repr(rec.get("added_at")))


# ============================================================
# 2. 重复 add 幂等
# ============================================================
def test_duplicate_add_idempotent() -> None:
    store, _pc = seeded()
    check("先加「掩护」", conditions.add_condition(store, "掩护", "first", 1) is True)
    stamp = conditions.list_conditions(store)[0]["added_at"]

    check("同名 add 返回 False（幂等）",
          conditions.add_condition(store, "掩护", "second", 2) is False)
    check("去空白后同名也判重",
          conditions.add_condition(store, "  掩护  ", "third", 3) is False)

    conds = conditions.list_conditions(store)
    check("同名只留一条", len(conds) == 1 and names_of(store) == ["掩护"],
          repr(conds))
    check("幂等不改写第一条（source/round/added_at 不变）",
          conds[0].get("source") == "first" and conds[0].get("round") == 1
          and conds[0].get("added_at") == stamp,
          repr(conds[0]))

    check("名字两端空白被规整", conditions.add_condition(store, " 烟雾 ", "", 0) is True
          and "烟雾" in names_of(store), repr(names_of(store)))


# ============================================================
# 3. remove（含不存在 / 无 PC）
# ============================================================
def test_remove() -> None:
    store, _pc = seeded()
    conditions.add_condition(store, "甲", "t", 1)
    conditions.add_condition(store, "乙", "t", 2)

    check("remove 已存在 → True", conditions.remove_condition(store, "甲") is True)
    check("remove 后只剩另一条且保序", names_of(store) == ["乙"], repr(names_of(store)))
    check("remove 后 has 为 False",
          conditions.has_condition(store, "甲") is False
          and conditions.has_condition(store, "乙") is True)
    check("再次 remove 同一条 → False", conditions.remove_condition(store, "甲") is False)


def test_remove_missing_and_no_pc() -> None:
    store, _pc = seeded()
    check("remove 不存在的名字 → False",
          conditions.remove_condition(store, "从没加过") is False)
    check("失败的 remove 不写 state", conditions.list_conditions(store) == [])

    bare = StateStore()
    check("无 PC：list 为空", conditions.list_conditions(bare) == [])
    check("无 PC：has 为 False", conditions.has_condition(bare, "中毒") is False)
    check("无 PC：add 为 False", conditions.add_condition(bare, "中毒") is False)
    check("无 PC：remove 为 False", conditions.remove_condition(bare, "中毒") is False)


# ============================================================
# 4. 不碰资源（hp / mp / san / 其它 core 字段）
# ============================================================
def test_resources_untouched() -> None:
    store, pc_id = seeded()
    before = core_of(store, pc_id)
    resources = {k: before[k] for k in ("name", "hp", "hp_max", "mp", "san")}

    conditions.add_condition(store, "中毒", "event_apply", 5)
    mid = core_of(store, pc_id)
    check("add 后 hp/mp/san 等资源不变",
          {k: mid[k] for k in resources} == resources, repr(mid))

    conditions.add_condition(store, "流血", "injury", 6)
    conditions.remove_condition(store, "中毒")
    after = core_of(store, pc_id)
    check("remove 后 hp/mp/san 等资源不变",
          {k: after[k] for k in resources} == resources, repr(after))
    check("remove 后剩余条件正确", names_of(store) == ["流血"], repr(names_of(store)))

    conditions.remove_condition(store, "流血")
    final = core_of(store, pc_id)
    check("清空条件后 resources 仍不变",
          {k: final[k] for k in resources} == resources, repr(final))
    check("core 只多出 conditions 键（无其它字段被写）",
          set(final) == set(before) | {"conditions"}, repr(final))


# ============================================================
# 5. 不 import main / KP / game_loop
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
    """只认本项目入口/主干：顶层 main / game_loop / companion，engine 下同名子模块，
    以及 kp_* 模块；``dotenv.main`` 这类第三方同名子模块不算。"""
    parts = module.split(".")
    if parts and parts[0] in {"main", "game_loop", "companion"}:
        return True
    if len(parts) >= 2 and parts[0] == "engine" and parts[1] in {"main", "game_loop"}:
        return True
    return any(p.startswith("kp_") for p in parts)


def test_no_main_or_kp_import() -> None:
    path = ROOT / "coc" / "conditions.py"
    imports = _import_targets(path)
    bad = [m for m in imports if _forbidden(m)]
    check("conditions.py 不 import main / game_loop / KP / companion",
          not bad, "imports=%r bad=%r" % (imports, bad))

    loaded = sorted(m for m in sys.modules if _forbidden(m))
    check("导入 conditions 后进程未加载 main / game_loop / KP / companion",
          not loaded, repr(loaded))


def main() -> int:
    print("布尔条件（conditions）：")
    test_add_and_list()
    test_duplicate_add_idempotent()
    test_remove()
    test_remove_missing_and_no_pc()
    test_resources_untouched()
    test_no_main_or_kp_import()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
