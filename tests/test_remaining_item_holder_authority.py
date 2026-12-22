# -*- coding: utf-8 -*-
"""strict_commit / character_setup 物品归属转 holder


覆盖：
  1. ``strict_commit._apply_item``：ensure_owned 入栏成功后转 holder=PC，
     scene_id 清空，场景物品投影不再列它；
  2. strict_commit 归属写入失败：与入栏同事务回滚，不落半写（物品栏/坐标/
     实体/审计）；
  3. strict_commit 重复入栏：幂等，不重复入栏、归属/坐标不抖；
  4. ``character_setup.seed_items``：初始物品入栏后转 holder=PC，新卡字段不变；
  5. character_setup 旧语义：缺省两件 / 显式空栏 / 同名实体复用 / 旧档字符串
     不被触碰；
  6. character_setup 归属写入失败：独立调用整笔回滚；外层事务（new_game）
     内不嵌套、由外层事务回滚。

运行：``python -X utf8 -B tests/test_remaining_item_holder_authority.py``
只用 StateStore 造状态 + 直接调真实函数；不装配引擎、不联网、不写存档/日志、
不碰端口。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.entity_model as entity_model  # noqa: E402  坐标/归属唯一写口
import coc.entity_scan as entity_scan  # noqa: E402  当前场景指针
import coc.strict_commit as strict_commit  # noqa: E402  被测写口 1
from coc import character_setup as character_setup_mod  # noqa: E402  被测写口 2
from engine.narrative.fact_sheet import scene_item_names  # noqa: E402  只读投影
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def brief(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)[:260]
    except (TypeError, ValueError):
        return str(value)[:260]


# ============================================================
# 夹具
# ============================================================
def make_store():
    state = StateStore()
    state.register_type("clock", 1, "测试用 clock")
    state.register_type("npc_location", 1, "测试用 npc_location")
    pc_id = state.create_entity(
        "pc", {"core": {"name": "林远", "hp": 10, "hp_max": 12,
                        "possessions": []}},
        source="test")
    return state, pc_id


def add_place(state: StateStore, name: str) -> str:
    return state.create_entity("place", {"core": {"name": name}}, source="test")


def add_item(state: StateStore, name: str, *, scene_id: str = "") -> str:
    item_id = state.create_entity(
        "item", {"core": {"name": name}}, source="test")
    if scene_id:
        entity_model.set_placement(state, item_id, scene_id=scene_id)
    return item_id


def possessions(state: StateStore, pc_id: str) -> list:
    ent = state.get_entity(pc_id) or {}
    return list((((ent.get("data") or {}).get("core") or {})
                 .get("possessions") or []))


def raw_placement(state: StateStore, item_id: str) -> dict:
    ent = state.get_entity(item_id) or {}
    return ((ent.get("data") or {}).get("placement") or {})


def item_entities(state: StateStore) -> list:
    return [e.get("id") for e in state.list_entities(only_world=False)
            if e.get("type") == "item"]


# ============================================================
# 1. strict_commit._apply_item：入栏 + 转 holder
# ============================================================
def test_strict_apply_item_sets_holder() -> None:
    print("\n[1] strict_commit._apply_item：入栏后转 holder，场景坐标清空")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "铜钥匙", scene_id=scene)
    before = entity_model.get_placement(state, item_id) or {}
    check("获得前：item 在场景、无 owner 归属",
          before.get("scene_id") == scene and not before.get("owner_kind"),
          brief(before))

    traces: list[tuple] = []
    result = strict_commit._apply_item(
        state, "铜钥匙", trace=lambda *a: traces.append(a))
    check("apply_item：返回 added=True",
          result.get("item") == "铜钥匙" and result.get("added") is True,
          brief(result))
    check("入栏：possessions 含该实体",
          item_id in possessions(state, pc_id),
          f"possessions={possessions(state, pc_id)}")

    placement = entity_model.get_placement(state, item_id) or {}
    check("归属：owner_kind=holder",
          placement.get("owner_kind") == "holder", brief(placement))
    check("归属：owner_id=pc 实体 id",
          placement.get("owner_id") == pc_id, brief(placement))
    check("坐标：holder 下 scene_id 清空",
          str(placement.get("scene_id") or "") == "", brief(placement))
    check("落库 placement 带 owner_kind=holder",
          raw_placement(state, item_id).get("owner_kind") == "holder",
          brief(raw_placement(state, item_id)))
    check("投影：场景物品不再列该物品",
          scene_item_names(state) == [],
          f"scene_item_names={scene_item_names(state)}")
    check("不新建第二个 item 实体",
          item_entities(state) == [item_id], f"items={item_entities(state)}")
    check("trace 记 settle_item",
          any("settle_item" in str(a) for a in traces), brief(traces))


# ============================================================
# 2. strict_commit 归属失败 → 同事务回滚
# ============================================================
def test_strict_apply_item_failure_rolls_back() -> None:
    print("\n[2] strict_commit._apply_item：归属失败 → 同事务回滚，不落半写")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "铜钥匙", scene_id=scene)
    before_placement = entity_model.get_placement(state, item_id) or {}
    before_events = list(state.get_events())
    before_audit = [a.get("op") for a in state.audit_tail(limit=10 ** 9)]
    before_items = item_entities(state)

    original = entity_model.set_placement

    def boom(*args, **kwargs):
        raise RuntimeError("set_placement boom（测试注入）")

    traces: list[tuple] = []
    entity_model.set_placement = boom
    try:
        result = strict_commit._apply_item(
            state, "铜钥匙", trace=lambda *a: traces.append(a))
    finally:
        entity_model.set_placement = original

    check("归属失败：返回 added=False",
          result.get("added") is False, brief(result))
    check("归属失败：trace 带异常原文",
          any("RuntimeError" in str(a) and "set_placement boom" in str(a)
              for a in traces), brief(traces))
    check("回滚：物品栏未落（possessions 仍空）",
          not possessions(state, pc_id),
          f"possessions={possessions(state, pc_id)}")
    placement = entity_model.get_placement(state, item_id) or {}
    check("回滚：坐标回到事务前",
          placement == before_placement, brief(placement))
    check("回滚：实体集合不变",
          item_entities(state) == before_items,
          f"items={item_entities(state)}")
    check("回滚：无事件残留",
          list(state.get_events()) == before_events,
          f"events={len(state.get_events())} before={len(before_events)}")
    after_audit = [a.get("op") for a in state.audit_tail(limit=10 ** 9)]
    check("回滚：审计丢弃事务内写入，只留 transaction_rollback",
          after_audit == before_audit + ["transaction_rollback"],
          f"audit_tail={after_audit[-6:]}")


# ============================================================
# 3. strict_commit 重复入栏幂等
# ============================================================
def test_strict_apply_item_idempotent() -> None:
    print("\n[3] strict_commit._apply_item：重复调用幂等")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "铜钥匙", scene_id=scene)
    strict_commit._apply_item(state, "铜钥匙")
    first_placement = entity_model.get_placement(state, item_id) or {}
    first_poss = list(possessions(state, pc_id))

    result = strict_commit._apply_item(state, "铜钥匙")
    check("重复调用：added=False",
          result.get("added") is False, brief(result))
    check("重复调用：物品栏不重复",
          possessions(state, pc_id) == first_poss,
          f"first={first_poss} second={possessions(state, pc_id)}")
    check("重复调用：归属/坐标不抖",
          (entity_model.get_placement(state, item_id) or {}) == first_placement,
          brief(entity_model.get_placement(state, item_id)))


# ============================================================
# 4. character_setup.seed_items：初始物品转 holder
# ============================================================
def test_character_setup_seed_items_sets_holder() -> None:
    print("\n[4] character_setup.seed_items：初始物品入栏后转 holder")
    state, pc_id = make_store()
    setup = character_setup_mod.CharacterSetup()
    character = {"name": "林远", "attributes": {"CON": 50, "SIZ": 50, "POW": 50},
                 "possessions": ["手电筒", "记事本"]}
    card = setup.build_card(character)
    card_before = json.loads(json.dumps(card, ensure_ascii=False))
    check("build_card 旧语义：core.possessions 仍为空 ID 列表（不写名字）",
          card.get("core", {}).get("possessions") == [],
          brief(card.get("core", {}).get("possessions")))

    created = setup.seed_items(state, card, character)
    check("seed_items：返回两件新实体",
          len(created) == 2, brief(created))
    check("seed_items：卡片对象未被改写",
          card == card_before, brief(card))
    poss = possessions(state, pc_id)
    check("seed_items：possessions 为实体 ID",
          poss == created, f"possessions={poss} created={created}")
    item_by_name = {}
    for eid in created:
        ent = state.get_entity(eid) or {}
        item_by_name[(ent.get("data") or {}).get("core", {}).get("name")] = eid
    check("seed_items：实体名保留",
          set(item_by_name) == {"手电筒", "记事本"}, brief(item_by_name))
    for label, eid in item_by_name.items():
        placement = entity_model.get_placement(state, eid) or {}
        check(f"初始物品「{label}」：owner_kind=holder",
              placement.get("owner_kind") == "holder", brief(placement))
        check(f"初始物品「{label}」：owner_id=pc",
              placement.get("owner_id") == pc_id, brief(placement))
        check(f"初始物品「{label}」：scene_id 清空",
              str(placement.get("scene_id") or "") == "", brief(placement))


# ============================================================
# 5. character_setup 旧语义 / 同名复用 / 旧档不触碰
# ============================================================
def test_character_setup_old_semantics() -> None:
    print("\n[5] character_setup：缺省两件 / 空栏 / 同名复用 / 旧档不触碰")
    setup = character_setup_mod.CharacterSetup()

    # 5.1 缺省两件（无 possessions 键）
    state1, pc1 = make_store()
    setup.seed_items(state1, {}, {"name": "林远"})
    names1 = []
    for eid in possessions(state1, pc1):
        ent = state1.get_entity(eid) or {}
        names1.append((ent.get("data") or {}).get("core", {}).get("name"))
    check("旧语义：无 possessions 键 → 默认两件（手电筒/记事本）",
          names1 == ["手电筒", "记事本"], brief(names1))
    check("缺省两件：全部转 holder=PC",
          all((entity_model.get_placement(state1, eid) or {}).get("owner_kind")
              == "holder"
              and (entity_model.get_placement(state1, eid) or {}).get("owner_id")
              == pc1 for eid in possessions(state1, pc1)),
          brief([entity_model.get_placement(state1, eid)
                 for eid in possessions(state1, pc1)]))

    # 5.2 显式空栏 → 不建物
    state2, pc2 = make_store()
    created2 = setup.seed_items(state2, {}, {"name": "林远", "possessions": []})
    check("旧语义：显式 possessions=[] → 不建物、返回空",
          created2 == [] and not possessions(state2, pc2)
          and item_entities(state2) == [], brief(created2))

    # 5.3 同名实体复用 + 归属转 PC（不新建第二个 item）
    state3, pc3 = make_store()
    scene3 = add_place(state3, "书房")
    entity_scan.set_scene_active(state3, scene3, 0)
    existing = add_item(state3, "手电筒", scene_id=scene3)
    created3 = setup.seed_items(
        state3, {}, {"name": "林远", "possessions": ["手电筒"]})
    check("同名复用：不新建实体、返回空 created",
          created3 == [] and item_entities(state3) == [existing],
          f"created={created3} items={item_entities(state3)}")
    check("同名复用：入栏为既有实体 ID",
          possessions(state3, pc3) == [existing],
          brief(possessions(state3, pc3)))
    placement3 = entity_model.get_placement(state3, existing) or {}
    check("同名复用：归属转 holder=PC、场景坐标清空",
          placement3.get("owner_kind") == "holder"
          and placement3.get("owner_id") == pc3
          and str(placement3.get("scene_id") or "") == "",
          brief(placement3))

    # 5.4 旧档字符串物品栏不被 seed_items 触碰
    state4, pc4 = make_store()
    state4.update_entity(pc4, {"core": {"name": "林远", "hp": 10, "hp_max": 12,
                                        "possessions": ["旧物品字符串"]}},
                         source="test")
    before4 = state4.snapshot()
    created4 = setup.seed_items(state4, {}, {"name": "林远", "possessions": []})
    check("旧档：空初始物品不触碰既有字符串物品栏",
          created4 == [] and state4.snapshot() == before4
          and possessions(state4, pc4) == ["旧物品字符串"],
          brief(possessions(state4, pc4)))


# ============================================================
# 6. character_setup 归属失败 → 回滚（独立 / 外层事务）
# ============================================================
def test_character_setup_failure_rolls_back() -> None:
    print("\n[6] character_setup.seed_items：归属失败 → 整笔回滚")
    setup = character_setup_mod.CharacterSetup()

    # 6.1 独立调用：本方法开事务，第二件归属失败 → 第一件也回滚
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    existing = add_item(state, "手电筒", scene_id=scene)
    before_placement = entity_model.get_placement(state, existing) or {}
    before_items = item_entities(state)
    before_events = list(state.get_events())
    before_audit = [a.get("op") for a in state.audit_tail(limit=10 ** 9)]

    original = entity_model.set_placement
    calls = {"n": 0}

    def boom_on_second(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise RuntimeError("set_placement boom（测试注入）")
        return original(*args, **kwargs)

    entity_model.set_placement = boom_on_second
    raised = None
    try:
        setup.seed_items(
            state, {}, {"name": "林远", "possessions": ["手电筒", "记事本"]})
    except Exception as exc:      # noqa: BLE001 - 测试断言异常语义
        raised = exc
    finally:
        entity_model.set_placement = original

    check("独立调用失败：异常不被吞（沿用旧语义）",
          isinstance(raised, RuntimeError) and "set_placement boom" in str(raised),
          f"{type(raised).__name__}: {raised}")
    check("独立调用失败：possessions 回到事务前",
          not possessions(state, pc_id), brief(possessions(state, pc_id)))
    check("独立调用失败：不残留半建 item 实体",
          item_entities(state) == before_items,
          f"items={item_entities(state)} before={before_items}")
    check("独立调用失败：既有物品坐标回滚",
          (entity_model.get_placement(state, existing) or {}) == before_placement,
          brief(entity_model.get_placement(state, existing)))
    check("独立调用失败：无事件残留",
          list(state.get_events()) == before_events,
          f"events={len(state.get_events())} before={len(before_events)}")
    after_audit = [a.get("op") for a in state.audit_tail(limit=10 ** 9)]
    check("独立调用失败：审计只留 transaction_rollback",
          after_audit == before_audit + ["transaction_rollback"],
          f"audit_tail={after_audit[-6:]}")

    # 6.2 外层事务（new_game 场景）：不嵌套报错、由外层事务回滚
    state2, pc2 = make_store()
    calls2 = {"n": 0}

    def boom_always(*args, **kwargs):
        calls2["n"] += 1
        raise RuntimeError("set_placement boom（测试注入）")

    raised2 = None
    entity_model.set_placement = boom_always
    try:
        with state2.transaction():
            state2.create_entity("place", {"core": {"name": "走廊"}},
                                 source="test")
            setup.seed_items(
                state2, {}, {"name": "林远", "possessions": ["手电筒"]})
    except Exception as exc:      # noqa: BLE001 - 测试断言异常语义
        raised2 = exc
    finally:
        entity_model.set_placement = original

    check("外层事务：不因嵌套事务报错，原异常冒出",
          isinstance(raised2, RuntimeError)
          and "set_placement boom" in str(raised2)
          and "嵌套" not in str(raised2),
          f"{type(raised2).__name__}: {raised2}")
    check("外层事务：整笔（含外层建物）回滚",
          not possessions(state2, pc2) and item_entities(state2) == []
          and not [e for e in state2.list_entities(only_world=False)
                   if e.get("type") == "place"],
          f"possessions={possessions(state2, pc2)} items={item_entities(state2)}")


def main() -> int:
    print("=" * 60)
    print("strict_commit / character_setup 物品归属 holder · "
          "tests/test_remaining_item_holder_authority.py")
    print("=" * 60)
    test_strict_apply_item_sets_holder()
    test_strict_apply_item_failure_rolls_back()
    test_strict_apply_item_idempotent()
    test_character_setup_seed_items_sets_holder()
    test_character_setup_old_semantics()
    test_character_setup_failure_rolls_back()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("\n" + "-" * 60)
    print(f"TOTAL {total}  PASS {passed}  FAIL {total - passed}")
    failed = [name for name, ok, _ in RESULTS if not ok]
    if failed:
        print("FAILED: " + ", ".join(failed))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
