# -*- coding: utf-8 -*-
"""条件派生同步：hp0→downed / san0→insane / 恢复移除 / 不改资源 / 幂等。

本测试只锁 ``coc/condition_rules.py`` 一条纯函数，不接引擎、不跑 30、不碰 8000：

  · hp == 0 → 加 downed；hp > 0 → 移除 downed；
  · san == 0 → 加 insane；san > 0 → 移除 insane；
  · 恢复移除（0 → 正数清标记，正数 → 0 重新挂上）；
  · 不碰资源：同步前后 ``core.hp`` / ``core.mp`` / ``core.san`` 等逐键不变；
  · 幂等：同状态重复调用零写入（返回空表、审计不增、记录四键不改）；
  · 有序度：无 PC / 缺 hp 或 san / 非数值 → 不派生也不移除、不抛新异常；
  · 不 import main / game_loop / KP / companion，不 import engine（AST + sys.modules）。

运行：``python -X utf8 -B tests/test_condition_rules.py``

边界（不做）：
  · 不做持续时间 / 叠加（条件只有布尔存在）；
  · 不测规则 / 提示词 / game_loop 接线（本刀未接）；
  · 不联网、不写存档/日志、不碰端口。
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
from coc import condition_rules  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else "  " + detail))


# ------------------------------------------------------------
# 夹具：只走 StateStore 既有写口造状态（不装配引擎）
# ------------------------------------------------------------
def seeded(hp=10, san=55, mp=6) -> tuple[StateStore, str]:
    """一个带资源字段的 PC：hp / mp / san 是「不许碰」的对照面。"""
    store = StateStore()
    store.set_round(7)
    pc_id = store.create_entity(
        "pc",
        {"core": {"name": "林远", "hp": hp, "hp_max": 12, "mp": mp, "san": san}},
        source="test",
    )
    return store, pc_id


def set_core(store: StateStore, pc_id: str, **fields) -> None:
    """改资源走唯一写入路径（测试造 0 / 正数用）。"""
    store.update_entity(pc_id, {"core": dict(fields)}, source="test")


def core_of(store: StateStore, pc_id: str) -> dict:
    return store.get_entity(pc_id)["data"]["core"]


def names_of(store: StateStore) -> list[str]:
    return [rec.get("name") for rec in conditions.list_conditions(store)]


def sync(store: StateStore) -> dict:
    return condition_rules.sync_derived_conditions(store)


def audit_len(store: StateStore) -> int:
    return len(store.audit_tail(limit=10_000))


# ============================================================
# 1. hp == 0 → downed
# ============================================================
def test_hp_zero_adds_downed() -> None:
    store, _pc = seeded(hp=0)
    result = sync(store)
    check("hp=0 → added=[downed]、removed=[]",
          result == {"added": ["downed"], "removed": []}, repr(result))
    check("hp=0 后条件表恰为 [downed]", names_of(store) == ["downed"], repr(names_of(store)))
    check("downed 已可 has 查询", conditions.has_condition(store, "downed") is True)

    rec = conditions.list_conditions(store)[0]
    check("记录四键 name/source/added_at/round",
          set(rec) == {"name", "source", "added_at", "round"}, repr(rec))
    check("source=condition_rules / round=当前轮",
          rec.get("source") == "condition_rules" and rec.get("round") == 7, repr(rec))


# ============================================================
# 2. hp > 0 → 移除 downed
# ============================================================
def test_hp_positive_removes_downed() -> None:
    store, pc_id = seeded(hp=0)
    sync(store)
    set_core(store, pc_id, hp=4)
    result = sync(store)
    check("hp 恢复 >0 → removed=[downed]", result == {"added": [], "removed": ["downed"]},
          repr(result))
    check("恢复后条件表为空", names_of(store) == [], repr(names_of(store)))
    check("恢复后 has(downed)=False", conditions.has_condition(store, "downed") is False)


# ============================================================
# 3. san == 0 → insane
# ============================================================
def test_san_zero_adds_insane() -> None:
    store, _pc = seeded(san=0)
    result = sync(store)
    check("san=0 → added=[insane]", result == {"added": ["insane"], "removed": []},
          repr(result))
    check("san=0 后条件表恰为 [insane]", names_of(store) == ["insane"],
          repr(names_of(store)))


# ============================================================
# 4. san > 0 → 移除 insane（恢复）
# ============================================================
def test_san_positive_removes_insane() -> None:
    store, pc_id = seeded(san=0)
    sync(store)
    set_core(store, pc_id, san=3)
    result = sync(store)
    check("san 恢复 >0 → removed=[insane]",
          result == {"added": [], "removed": ["insane"]}, repr(result))
    check("恢复后 has(insane)=False", conditions.has_condition(store, "insane") is False)


# ============================================================
# 5. 双零 / 双恢复
# ============================================================
def test_both_zero_and_both_recover() -> None:
    store, pc_id = seeded(hp=0, san=0)
    result = sync(store)
    check("hp=0 且 san=0 → added=[downed, insane]（hp 在前）",
          result == {"added": ["downed", "insane"], "removed": []}, repr(result))
    check("双零条件表保序 [downed, insane]", names_of(store) == ["downed", "insane"],
          repr(names_of(store)))

    set_core(store, pc_id, hp=7, san=20)
    result = sync(store)
    check("双恢复 → removed=[downed, insane]",
          result == {"added": [], "removed": ["downed", "insane"]}, repr(result))
    check("双恢复后条件表为空", names_of(store) == [], repr(names_of(store)))

    # 只恢复一半：hp 仍 0，san 恢复
    set_core(store, pc_id, hp=0, san=20)
    result = sync(store)
    check("半恢复（hp=0/san>0）→ added=[downed]、removed=[]",
          result == {"added": ["downed"], "removed": []}, repr(result))
    check("半恢复后只有 downed", names_of(store) == ["downed"], repr(names_of(store)))


# ============================================================
# 6. 不碰资源（hp / mp / san / 其它 core 字段）
# ============================================================
def test_resources_untouched() -> None:
    store, pc_id = seeded(hp=0, san=0)
    before = core_of(store, pc_id)
    guarded = {k: before[k] for k in ("name", "hp", "hp_max", "mp", "san")}

    sync(store)
    mid = core_of(store, pc_id)
    check("派生后 hp/mp/san/name 等不变",
          {k: mid[k] for k in guarded} == guarded, repr(mid))
    check("core 只多出 conditions 键",
          set(mid) == set(before) | {"conditions"}, repr(mid))

    set_core(store, pc_id, hp=9, san=9)
    before2 = core_of(store, pc_id)
    sync(store)
    after2 = core_of(store, pc_id)
    check("移除派生条件后资源仍不变",
          {k: after2[k] for k in guarded} == {k: before2[k] for k in guarded},
          repr(after2))
    check("core 键集合不变（conditions 键仍在）",
          set(after2) == set(before2), repr(after2))


def test_other_conditions_preserved() -> None:
    store, pc_id = seeded(hp=0)
    conditions.add_condition(store, "中毒", "event_apply", 3)
    conditions.add_condition(store, "流血", "injury", 4)

    result = sync(store)
    check("派生只加 downed", result == {"added": ["downed"], "removed": []}, repr(result))
    check("既有条件保序、downed 追加在后",
          names_of(store) == ["中毒", "流血", "downed"], repr(names_of(store)))

    set_core(store, pc_id, hp=5)
    result = sync(store)
    check("恢复只移除 downed、不碰既有条件",
          result == {"added": [], "removed": ["downed"]}
          and names_of(store) == ["中毒", "流血"], repr((result, names_of(store))))


# ============================================================
# 7. 幂等（重复调用零写入）
# ============================================================
def test_idempotent() -> None:
    store, pc_id = seeded(hp=0, san=0)
    first = sync(store)
    stamp = conditions.list_conditions(store)[0]["added_at"]
    audit_after_first = audit_len(store)

    second = sync(store)
    check("第二遍调用返回空表（added/removed 均空）",
          second == {"added": [], "removed": []}, repr(second))
    check("第二遍不增审计（零写入）", audit_len(store) == audit_after_first,
          "audit %d → %d" % (audit_after_first, audit_len(store)))
    check("第二遍不改写记录（added_at 不变）",
          conditions.list_conditions(store)[0]["added_at"] == stamp,
          repr(conditions.list_conditions(store)[0]))
    check("第二遍条件表不变", names_of(store) == ["downed", "insane"],
          repr(names_of(store)))

    # 恢复后连调两遍：第一遍移除，第二遍空
    set_core(store, pc_id, hp=3, san=4)
    third = sync(store)
    fourth = sync(store)
    check("恢复后首调 removed=[downed, insane]",
          third == {"added": [], "removed": ["downed", "insane"]}, repr(third))
    check("恢复后再调为空表", fourth == {"added": [], "removed": []}, repr(fourth))
    check("恢复后条件表为空且幂等", names_of(store) == [], repr(names_of(store)))

    # 反复切换：不出现重复记录
    for hp in (0, 6, 0, 6):
        set_core(store, pc_id, hp=hp)
        sync(store)
    check("反复切换后 downed 至多一条",
          names_of(store).count("downed") <= 1, repr(names_of(store)))


# ============================================================
# 8. 无 PC / 坏形态（有序度）
# ============================================================
def test_no_pc() -> None:
    bare = StateStore()
    result = sync(bare)
    check("无 PC → 空结果", result == {"added": [], "removed": []}, repr(result))
    check("无 PC → 零写入", audit_len(bare) == 0, repr(bare.audit_tail(10)))


def test_missing_or_bad_resources() -> None:
    store = StateStore()
    store.set_round(9)
    store.create_entity("pc", {"core": {"name": "无资源"}}, source="test")
    before_audit = audit_len(store)
    result = sync(store)
    check("缺 hp / san → 不派生（空结果）",
          result == {"added": [], "removed": []}, repr(result))
    check("缺 hp / san → 零写入", audit_len(store) == before_audit)

    for bad in ("0", None, True, [], {}):
        store2, pc2 = seeded()
        set_core(store2, pc2, hp=bad)
        result = sync(store2)
        check("hp 非数值 %r → 不派生" % (bad,),
              result == {"added": [], "removed": []}
              and conditions.has_condition(store2, "downed") is False, repr(result))

    store3, pc3 = seeded()
    conditions.add_condition(store3, "downed", "manual", 2)
    set_core(store3, pc3, hp=None)
    result = sync(store3)
    check("hp 读不到时不移除已有 downed（不猜）",
          result == {"added": [], "removed": []}
          and names_of(store3) == ["downed"], repr((result, names_of(store3))))

    store4, _pc4 = seeded(hp=-3, san=-1)
    result = sync(store4)
    check("负数按「为空」处理 → 双派生",
          result == {"added": ["downed", "insane"], "removed": []}, repr(result))

    store5, _pc5 = seeded(hp=0.0, san=0.0)
    result = sync(store5)
    check("float 0.0 同样派生", result == {"added": ["downed", "insane"], "removed": []},
          repr(result))


# ============================================================
# 9. 不 import main / game_loop / KP / companion / engine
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


def test_no_engine_import() -> None:
    path = ROOT / "coc" / "condition_rules.py"
    imports = _import_targets(path)
    bad = [m for m in imports if _forbidden(m)]
    check("condition_rules.py 不 import main / game_loop / KP / companion",
          not bad, "imports=%r bad=%r" % (imports, bad))
    check("condition_rules.py 不 import engine（纯函数、零装配）",
          not [m for m in imports if m == "engine" or m.startswith("engine.")],
          repr(imports))
    check("condition_rules.py 只依赖 coc.conditions（除 __future__）",
          set(imports) <= {"__future__", "coc", "coc.conditions"}, repr(imports))
    check("导入后 coc.conditions 在进程内（派生确实走条件模块）",
          "coc.conditions" in sys.modules)

    loaded = sorted(m for m in sys.modules if _forbidden(m))
    check("导入后进程未加载 main / game_loop / KP / companion",
          not loaded, repr(loaded))

    check("派生条件名常量对得上约定",
          (condition_rules.DOWNED, condition_rules.INSANE) == ("downed", "insane"),
          repr((condition_rules.DOWNED, condition_rules.INSANE)))
    check("规则表恰为 hp→downed / san→insane",
          condition_rules.DERIVED_RULES == (("hp", "downed"), ("san", "insane")),
          repr(condition_rules.DERIVED_RULES))


def main() -> int:
    print("条件派生（condition_rules）：")
    test_hp_zero_adds_downed()
    test_hp_positive_removes_downed()
    test_san_zero_adds_insane()
    test_san_positive_removes_insane()
    test_both_zero_and_both_recover()
    test_resources_untouched()
    test_other_conditions_preserved()
    test_idempotent()
    test_no_pc()
    test_missing_or_bad_resources()
    test_no_engine_import()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
