# -*- coding: utf-8 -*-
""" 父子实体同址

  1. 父实体为 item 时，子 item 显式跨址写入 → scene 对齐父件；父件不被改动；
  2. 既有跨址旧数据不自动迁移（读/父件同场景写都不动），新写入才收口；
  3. 父 item 换场景 → 直接子 item 级联同步，多级嵌套递归同步；
     parent/owner/slot/importance/coord/identity_key 语义保留；
  4. holder 语义不破坏：父受持时子跟随空场景但不发明所有权；
     已受持子件不被级联拉回场景；父件归属显式变更时子件归属不动；
  5. place 父子不套用新约束、非 item 子件不越界；
  6. 旧坏档父子环不导致无限递归；
  7. 显式非法 scene 仍按既有校验抛 ValueError、不落库。

运行：``python -B tests/test_placement_parent_child_coherence.py``
只依赖 engine.state_store（造状态）+ coc.entity_model；不装配引擎、不联网、
不写存档/日志。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.state_store import StateStore  # noqa: E402
from coc import entity_model  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def add_place(state: StateStore, name: str) -> str:
    return state.create_entity("place", {"core": {"name": name}},
                               source="test")


def add_item(state: StateStore, name: str) -> str:
    return state.create_entity("item", {"core": {"name": name}},
                               source="test")


def add_pc(state: StateStore, name: str = "调查员") -> str:
    return state.create_entity("pc", {"core": {"name": name,
                                               "possessions": []}},
                               source="test")


def add_npc(state: StateStore, name: str) -> str:
    return state.create_entity("npc", {"core": {"name": name}},
                               source="test")


def pl(state: StateStore, entity_id: str) -> dict:
    return entity_model.get_placement(state, entity_id)


def raw_pl(state: StateStore, entity_id: str) -> dict:
    ent = state.get_entity(entity_id) or {}
    return (ent.get("data") or {}).get("placement") or {}


# ============================================================
# 1. 子 item 显式跨址 → 对齐父件，不改父
# ============================================================
def test_child_explicit_cross_scene_aligns_parent() -> None:
    print("\n[1] 子 item 显式跨址 → scene 对齐父 item（不改父）")
    state = StateStore()
    place_a = add_place(state, "书房")
    place_b = add_place(state, "地窖")
    parent = add_item(state, "木匣")
    entity_model.set_placement(state, parent, scene_id=place_a,
                               importance="minor")
    parent_before = dict(pl(state, parent))

    child = add_item(state, "钥匙")
    out = entity_model.set_placement(
        state, child, scene_id=place_b, parent_id=parent,
        slot="匣内", importance="major")

    check("显式跨址 scene 被收口为父件场景",
          out.get("scene_id") == place_a, str(out))
    check("parent / slot / importance 保留",
          out.get("parent_id") == parent
          and out.get("coord") == f"{place_a}/{parent}/匣内"
          and out.get("importance") == "major", str(out))
    check("identity_key = 新 coord#entity_id",
          out.get("identity_key") == f"{place_a}/{parent}/匣内#{child}",
          str(out))
    check("读面与落库一致",
          pl(state, child).get("scene_id") == place_a, str(pl(state, child)))
    check("父件 placement 不被子件写入改动",
          dict(pl(state, parent)) == parent_before,
          f"before={parent_before} after={pl(state, parent)}")


# ============================================================
# 2. 既有跨址旧数据不自动迁移；只对新写入生效
# ============================================================
def test_legacy_cross_scene_not_auto_migrated() -> None:
    print("\n[2] 既有跨址旧数据不自动迁移（读 / 父件同场景写）")
    state = StateStore()
    place_a = add_place(state, "书房")
    place_b = add_place(state, "地窖")
    parent = add_item(state, "木匣")
    entity_model.set_placement(state, parent, scene_id=place_a)
    child = add_item(state, "钥匙")

    # 直接播种旧跨址数据（模拟旧档：父在 place_a、子在 place_b）。
    legacy = {
        "importance": "minor",
        "scene_id": place_b,
        "parent_id": parent,
        "coord": f"{place_b}/{parent}/匣内",
        "identity_key": f"{place_b}/{parent}/匣内#{child}",
    }
    state.update_entity(child, {"placement": dict(legacy)},
                        source="test_seed")
    before = state.snapshot()

    check("旧跨址读面原样（不自动迁移）",
          pl(state, child).get("scene_id") == place_b, str(pl(state, child)))
    check("只读不改状态", state.snapshot() == before)

    # 父件同场景写（只改 importance，scene 没变）不迁移旧跨址子件。
    entity_model.set_placement(state, parent, importance="major")
    check("父件未换场景 → 旧跨址子件保持原样",
          pl(state, child).get("scene_id") == place_b, str(pl(state, child)))

    # 新写入子件（没有显式给 scene）才对齐父件，并保留 slot/parent。
    out = entity_model.set_placement(state, child, importance="minor")
    check("新写入子件 → scene 对齐父件",
          out.get("scene_id") == place_a, str(out))
    check("对齐保留 slot / parent / importance",
          out.get("coord") == f"{place_a}/{parent}/匣内"
          and out.get("parent_id") == parent
          and out.get("importance") == "minor", str(out))


# ============================================================
# 3. 父 item 换场景 → 子/孙多级级联，字段语义保留
# ============================================================
def test_parent_move_cascades_multilevel() -> None:
    print("\n[3] 父 item 移动 → 直接子 item 级联 + 多级递归，字段保留")
    state = StateStore()
    place_a = add_place(state, "书房")
    place_b = add_place(state, "地窖")
    box_owner = add_item(state, "外箱")
    entity_model.set_placement(state, box_owner, scene_id=place_a)

    parent = add_item(state, "木匣")
    entity_model.set_placement(state, parent, scene_id=place_a,
                               importance="major", slot="桌上")
    child = add_item(state, "钥匙盒")
    entity_model.set_placement(state, child, parent_id=parent,
                               importance="minor", slot="上层",
                               owner_kind="container", owner_id=box_owner)
    sibling = add_item(state, "印章")
    entity_model.set_placement(state, sibling, parent_id=parent,
                               importance="minor", slot="下层")
    grand = add_item(state, "小钥匙")
    entity_model.set_placement(state, grand, parent_id=child,
                               importance="ambient", slot="内格")

    check("前置：三级初始都在 place_a",
          pl(state, parent)["scene_id"] == place_a
          and pl(state, child)["scene_id"] == place_a
          and pl(state, sibling)["scene_id"] == place_a
          and pl(state, grand)["scene_id"] == place_a,
          f"p={pl(state, parent)} c={pl(state, child)} "
          f"s={pl(state, sibling)} g={pl(state, grand)}")

    entity_model.set_placement(state, parent, scene_id=place_b)

    check("父件换场景（slot / importance 保留）",
          pl(state, parent)["scene_id"] == place_b
          and pl(state, parent)["coord"] == f"{place_b}/桌上"
          and pl(state, parent)["importance"] == "major",
          str(pl(state, parent)))
    check("直接子件场景同步（slot / parent / importance 保留）",
          pl(state, child)["scene_id"] == place_b
          and pl(state, child)["coord"] == f"{place_b}/{parent}/上层"
          and pl(state, child)["parent_id"] == parent
          and pl(state, child)["importance"] == "minor",
          str(pl(state, child)))
    check("直接子件 owner 原样保留（container / owner_id）",
          pl(state, child).get("owner_kind") == "container"
          and pl(state, child).get("owner_id") == box_owner,
          str(pl(state, child)))
    check("同级另一个直接子件也同步",
          pl(state, sibling)["scene_id"] == place_b
          and pl(state, sibling)["coord"] == f"{place_b}/{parent}/下层",
          str(pl(state, sibling)))
    check("孙件递归同步（slot / parent / importance 保留）",
          pl(state, grand)["scene_id"] == place_b
          and pl(state, grand)["coord"] == f"{place_b}/{child}/内格"
          and pl(state, grand)["parent_id"] == child
          and pl(state, grand)["importance"] == "ambient",
          str(pl(state, grand)))
    check("identity_key 随新 coord 更新",
          pl(state, child)["identity_key"] == f"{place_b}/{parent}/上层#{child}"
          and pl(state, grand)["identity_key"]
          == f"{place_b}/{child}/内格#{grand}",
          f"c={pl(state, child).get('identity_key')} "
          f"g={pl(state, grand).get('identity_key')}")


# ============================================================
# 4. holder 语义不破坏 / 不发明所有权
# ============================================================
def test_holder_semantics_preserved() -> None:
    print("\n[4] holder 语义：父受持子跟随、已受持子件不被拉回场景")
    # 4a) 父件受持（scene 空）→ 子件跟随空场景，不复制 holder 所有权。
    state = StateStore()
    place_a = add_place(state, "书房")
    pc = add_pc(state)
    parent = add_item(state, "木匣")
    entity_model.set_placement(state, parent, owner_kind="holder",
                               owner_id=pc)
    child = add_item(state, "钥匙")
    out = entity_model.set_placement(
        state, child, scene_id=place_a, parent_id=parent,
        slot="夹层", importance="minor")

    check("父受持时子件 scene 跟随为空",
          out.get("scene_id") == "", str(out))
    check("子件不发明 holder 所有权（无 owner 键）",
          "owner_kind" not in out and "owner_id" not in out
          and "owner_kind" not in raw_pl(state, child)
          and "owner_id" not in raw_pl(state, child),
          f"out={out} raw={raw_pl(state, child)}")
    check("父件持有语义未被改动",
          pl(state, parent).get("owner_kind") == "holder"
          and pl(state, parent).get("owner_id") == pc
          and pl(state, parent).get("scene_id") == "",
          str(pl(state, parent)))

    # 4b) 已受持子件：父件移动不破坏其 holder 归属与空场景。
    state2 = StateStore()
    place_a2 = add_place(state2, "书房")
    place_b2 = add_place(state2, "地窖")
    pc2 = add_pc(state2)
    parent2 = add_item(state2, "木匣")
    entity_model.set_placement(state2, parent2, scene_id=place_a2)
    child2 = add_item(state2, "钥匙")
    entity_model.set_placement(state2, child2, parent_id=parent2,
                               owner_kind="holder", owner_id=pc2,
                               slot="挂带")
    check("前置：受持子件 scene 空 / owner=holder",
          pl(state2, child2).get("scene_id") == ""
          and pl(state2, child2).get("owner_kind") == "holder"
          and pl(state2, child2).get("owner_id") == pc2,
          str(pl(state2, child2)))

    entity_model.set_placement(state2, parent2, scene_id=place_b2)
    check("父件换场景后受持子件仍 holder / 空场景（不被拉回场景）",
          pl(state2, child2).get("owner_kind") == "holder"
          and pl(state2, child2).get("owner_id") == pc2
          and pl(state2, child2).get("scene_id") == "",
          str(pl(state2, child2)))
    check("受持子件 parent / slot 保留",
          pl(state2, child2).get("parent_id") == parent2
          and pl(state2, child2).get("coord")
          == f"/{parent2}/挂带",
          str(pl(state2, child2)))

    # 4c) 父件从受持显式转回场景：受持子件归属不动（不自动转移所有权）。
    state3 = StateStore()
    place_b3 = add_place(state3, "地窖")
    pc3 = add_pc(state3)
    parent3 = add_item(state3, "木匣")
    entity_model.set_placement(state3, parent3, owner_kind="holder",
                               owner_id=pc3)
    child3 = add_item(state3, "钥匙")
    entity_model.set_placement(state3, child3, parent_id=parent3,
                               owner_kind="holder", owner_id=pc3,
                               slot="挂环")
    entity_model.set_placement(state3, parent3, owner_kind="scene",
                               owner_id=place_b3, scene_id=place_b3)

    check("父件显式转回场景成功",
          pl(state3, parent3).get("owner_kind") == "scene"
          and pl(state3, parent3).get("owner_id") == place_b3
          and pl(state3, parent3).get("scene_id") == place_b3,
          str(pl(state3, parent3)))
    check("受持子件归属不动、仍 holder / 空场景",
          pl(state3, child3).get("owner_kind") == "holder"
          and pl(state3, child3).get("owner_id") == pc3
          and pl(state3, child3).get("scene_id") == "",
          str(pl(state3, child3)))

    # 4d) 父件从场景显式转受持：子件跟随为空场景，不发明 holder 所有权。
    state4 = StateStore()
    place_a4 = add_place(state4, "书房")
    pc4 = add_pc(state4)
    parent4 = add_item(state4, "木匣")
    entity_model.set_placement(state4, parent4, scene_id=place_a4)
    child4 = add_item(state4, "钥匙")
    entity_model.set_placement(state4, child4, parent_id=parent4,
                               slot="夹层", importance="minor")
    entity_model.set_placement(state4, parent4, owner_kind="holder",
                               owner_id=pc4)

    check("父转受持后子件跟随为空场景",
          pl(state4, child4).get("scene_id") == "",
          str(pl(state4, child4)))
    check("子件仍不发明 holder 所有权 / parent 与 slot 保留",
          "owner_kind" not in raw_pl(state4, child4)
          and "owner_id" not in raw_pl(state4, child4)
          and pl(state4, child4).get("parent_id") == parent4
          and pl(state4, child4).get("coord") == f"/{parent4}/夹层",
          f"raw={raw_pl(state4, child4)} pl={pl(state4, child4)}")
    check("父件持有语义生效（scene 空 / owner holder）",
          pl(state4, parent4).get("owner_kind") == "holder"
          and pl(state4, parent4).get("owner_id") == pc4
          and pl(state4, parent4).get("scene_id") == "",
          str(pl(state4, parent4)))


# ============================================================
# 5. place 父子 / 非 item 子件不套用新约束
# ============================================================
def test_scope_place_and_non_item_children() -> None:
    print("\n[5] 不处理 place 父子；非 item 子件不套用新约束")
    state = StateStore()
    place_parent = add_place(state, "房间")
    place_b = add_place(state, "庭院")
    item_child = add_item(state, "钥匙")
    out = entity_model.set_placement(
        state, item_child, scene_id=place_b, parent_id=place_parent,
        slot="门口")
    check("父为 place 时子 item 显式 scene 保持原语义（不对齐 place 父）",
          out.get("scene_id") == place_b
          and out.get("coord") == f"{place_b}/{place_parent}/门口",
          str(out))

    item_parent = add_item(state, "木匣")
    entity_model.set_placement(state, item_parent, scene_id=place_parent)
    npc = add_npc(state, "路人")
    npc_out = entity_model.set_placement(
        state, npc, scene_id=place_b, parent_id=item_parent)
    check("父为 item 但子件非 item（npc）不套用同址约束",
          npc_out.get("scene_id") == place_b, str(npc_out))

    # 父 item 换场景不级联 place / npc 子件（只处理子 item）。
    entity_model.set_placement(state, item_parent, scene_id=place_b)
    check("父 item 换场景不改 place 父/place 子件",
          pl(state, place_parent).get("scene_id") == "",
          str(pl(state, place_parent)))
    check("父 item 换场景不改非 item 子件",
          pl(state, npc).get("scene_id") == place_b, str(pl(state, npc)))


# ============================================================
# 6. 旧坏档父子环：级联不无限递归
# ============================================================
def test_cycle_safety() -> None:
    print("\n[6] 旧坏档父子环（A.parent=B, B.parent=A）级联安全")
    state = StateStore()
    place_a = add_place(state, "书房")
    place_b = add_place(state, "地窖")
    place_c = add_place(state, "阁楼")
    a = add_item(state, "甲")
    b = add_item(state, "乙")

    # 直接播种旧坏档环：A 挂 B、B 挂 A，且 scene 不一致。
    state.update_entity(a, {"placement": {
        "importance": "minor", "scene_id": place_a, "parent_id": b,
        "coord": f"{place_a}/{b}", "identity_key": f"{place_a}/{b}#{a}",
    }}, source="test_seed")
    state.update_entity(b, {"placement": {
        "importance": "minor", "scene_id": place_b, "parent_id": a,
        "coord": f"{place_b}/{a}", "identity_key": f"{place_b}/{a}#{b}",
    }}, source="test_seed")

    # 对齐 A 到父件 B 的场景 place_b；此时 B 是 A 的祖先（环），不得递归。
    out = entity_model.set_placement(state, a, scene_id=place_c)
    check("环上写入不抛异常且 A 对齐到 B 的 scene",
          out.get("scene_id") == place_b, str(out))
    check("环上 B 未被递归破坏（parent 仍 A / scene 仍 place_b）",
          pl(state, b).get("parent_id") == a
          and pl(state, b).get("scene_id") == place_b,
          str(pl(state, b)))
    check("环上 parent 关系保留",
          pl(state, a).get("parent_id") == b, str(pl(state, a)))


# ============================================================
# 7. 显式非法 scene 仍校验、不落库
# ============================================================
def test_explicit_invalid_scene_still_rejected() -> None:
    print("\n[7] 显式非法 scene 仍抛 ValueError、不落库")
    state = StateStore()
    place_a = add_place(state, "书房")
    parent = add_item(state, "木匣")
    entity_model.set_placement(state, parent, scene_id=place_a)
    child = add_item(state, "钥匙")
    other_item = add_item(state, "石头")
    before = state.snapshot()

    raised = ""
    try:
        entity_model.set_placement(state, child, scene_id=other_item,
                                   parent_id=parent)
    except ValueError as exc:
        raised = str(exc)
    check("显式 scene 非 place → 抛 ValueError", bool(raised),
          f"raised={raised!r}")
    check("非法写入不落库", state.snapshot() == before)


# ============================================================
def main() -> int:
    print("=" * 60)
    print(" 父子实体同址 · tests/test_placement_parent_child_coherence.py")
    print("=" * 60)
    test_child_explicit_cross_scene_aligns_parent()
    test_legacy_cross_scene_not_auto_migrated()
    test_parent_move_cascades_multilevel()
    test_holder_semantics_preserved()
    test_scope_place_and_non_item_children()
    test_cycle_safety()
    test_explicit_invalid_scene_still_rejected()
    print("\n" + "-" * 60)
    print(f"TOTAL {PASS + FAIL}  PASS {PASS}  FAIL {FAIL}")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
