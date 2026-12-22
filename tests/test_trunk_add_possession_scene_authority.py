# -*- coding: utf-8 -*-
"""trunk__add_possession 程序侧场景校验


覆盖：
  1. 已登记物品在当前场景 → 放行（入栏、复用既有实体、保持原 holder 语义）；
  2. 已登记物品在别的场景 / 无 placement / 无当前场景 →
     拒 ``item_not_in_scene``、零写入（快照逐字不变）；
  3. 未登记物品 → 维持原拒绝 ``item_not_registered``、零写入、不建物；
  4. 场景指针缺失时以 ``clock.now.place`` 兜底（同 acquire_item 口径）；
  5. 玩家可及来源：玩家持有、在场 NPC 持有、当前场景容器/父实体 → 放行；
     不在场 NPC 持有、异场景容器 → 拒 ``item_not_in_scene``；
  6. 已拥有幂等路径维持原逻辑（第二次调用零写入、返回 existing）；
  7. 不改别的写口：拒绝路径快照逐字不变（无事件/物品栏/坐标变化）。

运行：``python -X utf8 -B tests/test_trunk_add_possession_scene_authority.py``
只用 StateStore 造状态 + 真实 ToolGateway 调真实 trunk 工具注册；不装配引擎、
不联网、不写存档/日志、不碰端口。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.entity_model as entity_model  # noqa: E402  坐标读写（唯一写口）
import coc.entity_scan as entity_scan  # noqa: E402  当前场景指针
from coc import trunk_tools  # noqa: E402  被测工具注册
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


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
        "pc", {"core": {"name": "林远", "hp": 10, "hp_max": 12}},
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


def trunk_gateway(state: StateStore) -> ToolGateway:
    gateway = ToolGateway()
    trunk_tools.register_trunk_tools(gateway, state, None)
    return gateway


def run_tool(gateway: ToolGateway, name: str, args: dict) -> dict:
    return asyncio.run(gateway.execute(name, args))


def possessions(state: StateStore, pc_id: str) -> list:
    ent = state.get_entity(pc_id) or {}
    return list((((ent.get("data") or {}).get("core") or {})
                 .get("possessions") or []))


# ============================================================
# 1. 已登记 + 当前场景 → 放行
# ============================================================
def test_registered_in_scene_allowed() -> None:
    print("\n[1] 已登记物品在当前场景 → 放行")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "铜钥匙", scene_id=scene)

    gateway = trunk_gateway(state)
    result = run_tool(gateway, "trunk__add_possession", {"name": "铜钥匙"})

    check("已登记且在当前场景：无 error 且返回既有实体 id",
          not result.get("error") and result.get("entity_id") == item_id,
          brief(result))
    check("已登记且在当前场景：结果给规范名与入栏提示",
          result.get("canonical_name") == "铜钥匙"
          and "已加入物品栏" in str(result.get("note") or ""),
          brief(result))
    check("已登记且在当前场景：入栏（possessions 含该实体）",
          item_id in possessions(state, pc_id),
          f"possessions={possessions(state, pc_id)}")
    check("已登记且在当前场景：不新建第二个 item 实体",
          [e.get("id") for e in state.list_entities(only_world=False)
           if e.get("type") == "item"] == [item_id])
    check("已登记且在当前场景：转 holder=PC、场景坐标清空（原语义不变）",
          (entity_model.get_placement(state, item_id) or {}).get("owner_kind")
          == "holder"
          and (entity_model.get_placement(state, item_id) or {}).get("owner_id")
          == pc_id
          and not (entity_model.get_placement(state, item_id) or {}).get("scene_id"))


# ============================================================
# 2. 已登记 + 别场景 / 无坐标 / 无场景 → 拒
# ============================================================
def test_registered_out_of_scene_rejected() -> None:
    print("\n[2] 已登记物品不在当前场景 → item_not_in_scene、零写入")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    other = add_place(state, "地下室")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "煤油灯", scene_id=other)

    gateway = trunk_gateway(state)
    before = state.snapshot()
    result = run_tool(gateway, "trunk__add_possession", {"name": "煤油灯"})

    check("异场景：status=rejected / reason=item_not_in_scene",
          result.get("status") == "rejected"
          and result.get("reason") == "item_not_in_scene", brief(result))
    check("异场景：零写入（快照逐字不变）", state.snapshot() == before)
    check("异场景：物品栏为空", possessions(state, pc_id) == [])
    check("异场景：物品坐标仍在原场景",
          (entity_model.get_placement(state, item_id) or {}).get("scene_id")
          == other)
    check("异场景：仍带 error 字段（原拒绝返回形状）", bool(result.get("error")))

    # 已登记但无 placement → 也不在当前场景
    state2, pc2 = make_store()
    scene2 = add_place(state2, "书房")
    entity_scan.set_scene_active(state2, scene2, 0)
    add_item(state2, "铜钥匙")          # 无坐标
    gateway2 = trunk_gateway(state2)
    before2 = state2.snapshot()
    result2 = run_tool(gateway2, "trunk__add_possession", {"name": "铜钥匙"})
    check("无坐标：拒 item_not_in_scene、零写入",
          result2.get("status") == "rejected"
          and result2.get("reason") == "item_not_in_scene"
          and state2.snapshot() == before2, brief(result2))
    check("无坐标：物品栏为空", possessions(state2, pc2) == [])

    # 有坐标但无当前场景（指针与 clock 都无）→ 拒
    state3, pc3 = make_store()
    scene3 = add_place(state3, "书房")
    add_item(state3, "铜钥匙", scene_id=scene3)
    gateway3 = trunk_gateway(state3)
    before3 = state3.snapshot()
    result3 = run_tool(gateway3, "trunk__add_possession", {"name": "铜钥匙"})
    check("无当前场景：拒 item_not_in_scene、零写入",
          result3.get("status") == "rejected"
          and result3.get("reason") == "item_not_in_scene"
          and state3.snapshot() == before3, brief(result3))
    check("无当前场景：物品栏为空", possessions(state3, pc3) == [])


# ============================================================
# 3. 未登记 → 维持原拒绝
# ============================================================
def test_unregistered_still_rejected() -> None:
    print("\n[3] 未登记物品 → 维持 item_not_registered")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)

    gateway = trunk_gateway(state)
    before = state.snapshot()
    result = run_tool(gateway, "trunk__add_possession", {"name": "铜钥匙"})

    check("未登记：status=rejected / reason=item_not_registered",
          result.get("status") == "rejected"
          and result.get("reason") == "item_not_registered", brief(result))
    check("未登记：零写入（快照逐字不变）", state.snapshot() == before)
    check("未登记：不建 item 实体、物品栏为空",
          state.find_entity_by_name("铜钥匙") is None
          and possessions(state, pc_id) == [])

    # 未登记且无当前场景：仍先报 item_not_registered（原逻辑在场景校验前）
    state2, pc2 = make_store()
    gateway2 = trunk_gateway(state2)
    before2 = state2.snapshot()
    result2 = run_tool(gateway2, "trunk__add_possession", {"name": "铜钥匙"})
    check("未登记+无场景：仍报 item_not_registered、零写入",
          result2.get("reason") == "item_not_registered"
          and state2.snapshot() == before2, brief(result2))


# ============================================================
# 4. 场景兜底 + 可及来源
# ============================================================
def test_scene_fallback_and_reachable_sources() -> None:
    print("\n[4] 场景兜底与玩家可及来源")
    # 4a) 无场景指针，clock.now.place 兜底
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    state.set_data("clock", "now", {"place": "书房"}, source="test")
    item_id = add_item(state, "黄铜钥匙", scene_id=scene)
    gateway = trunk_gateway(state)
    result = run_tool(gateway, "trunk__add_possession", {"name": "黄铜钥匙"})
    check("clock 兜底（无场景指针）：放行入栏",
          not result.get("error")
          and item_id in possessions(state, pc_id), brief(result))

    # 4b) 玩家持有（holder=pc）→ 可及
    state2, pc2 = make_store()
    scene2 = add_place(state2, "书房")
    entity_scan.set_scene_active(state2, scene2, 0)
    item2 = add_item(state2, "怀表")
    entity_model.set_placement(state2, item2, owner_kind="holder", owner_id=pc2)
    gateway2 = trunk_gateway(state2)
    result2 = run_tool(gateway2, "trunk__add_possession", {"name": "怀表"})
    check("玩家持有（holder=pc）：放行入栏",
          not result2.get("error")
          and item2 in possessions(state2, pc2), brief(result2))

    # 4c) 在场 NPC 持有（holder=npc）→ 可及
    state3, pc3 = make_store()
    scene3 = add_place(state3, "书房")
    entity_scan.set_scene_active(state3, scene3, 0)
    npc3 = state3.create_entity("npc", {"core": {"name": "店主"}}, source="test")
    entity_model.set_placement(state3, npc3, scene_id=scene3)
    item3 = add_item(state3, "煤油灯")
    entity_model.set_placement(state3, item3, owner_kind="holder", owner_id=npc3)
    gateway3 = trunk_gateway(state3)
    result3 = run_tool(gateway3, "trunk__add_possession", {"name": "煤油灯"})
    check("在场 NPC 持有：放行入栏",
          not result3.get("error")
          and item3 in possessions(state3, pc3), brief(result3))

    # 4d) 不在场的 NPC 持有（别场景 + status=unknown）→ 拒
    state4, pc4 = make_store()
    scene4 = add_place(state4, "书房")
    other4 = add_place(state4, "后院")
    entity_scan.set_scene_active(state4, scene4, 0)
    npc4 = state4.create_entity("npc", {"core": {"name": "看门人"}}, source="test")
    entity_model.set_placement(state4, npc4, scene_id=other4)
    state4.set_data("npc_location", "locations",
                    {npc4: {"status": "unknown"}}, source="test")
    item4 = add_item(state4, "铜钥匙")
    entity_model.set_placement(state4, item4, owner_kind="holder", owner_id=npc4)
    gateway4 = trunk_gateway(state4)
    before4 = state4.snapshot()
    result4 = run_tool(gateway4, "trunk__add_possession", {"name": "铜钥匙"})
    check("不在场 NPC 持有：拒 item_not_in_scene、零写入",
          result4.get("status") == "rejected"
          and result4.get("reason") == "item_not_in_scene"
          and state4.snapshot() == before4, brief(result4))
    check("不在场 NPC 持有：物品栏为空", possessions(state4, pc4) == [])

    # 4e) 容器在当前场景 → 可及
    state5, pc5 = make_store()
    scene5 = add_place(state5, "书房")
    entity_scan.set_scene_active(state5, scene5, 0)
    box5 = add_item(state5, "木匣", scene_id=scene5)
    item5 = add_item(state5, "钥匙")
    entity_model.set_placement(state5, item5,
                               owner_kind="container", owner_id=box5)
    gateway5 = trunk_gateway(state5)
    result5 = run_tool(gateway5, "trunk__add_possession", {"name": "钥匙"})
    check("当前场景容器内：放行入栏",
          not result5.get("error")
          and item5 in possessions(state5, pc5), brief(result5))

    # 4f) 父实体在当前场景（ambient 子物品）→ 可及
    state6, pc6 = make_store()
    scene6 = add_place(state6, "书房")
    entity_scan.set_scene_active(state6, scene6, 0)
    box6 = add_item(state6, "木匣", scene_id=scene6)
    item6 = add_item(state6, "印章")
    entity_model.set_placement(state6, item6, parent_id=box6)
    gateway6 = trunk_gateway(state6)
    result6 = run_tool(gateway6, "trunk__add_possession", {"name": "印章"})
    check("父实体在当前场景（parent_id）：放行入栏",
          not result6.get("error")
          and item6 in possessions(state6, pc6), brief(result6))

    # 4g) 容器在异场景 → 拒
    state7, pc7 = make_store()
    scene7 = add_place(state7, "书房")
    other7 = add_place(state7, "地下室")
    entity_scan.set_scene_active(state7, scene7, 0)
    box7 = add_item(state7, "木匣", scene_id=other7)
    item7 = add_item(state7, "钥匙")
    entity_model.set_placement(state7, item7,
                               owner_kind="container", owner_id=box7)
    gateway7 = trunk_gateway(state7)
    before7 = state7.snapshot()
    result7 = run_tool(gateway7, "trunk__add_possession", {"name": "钥匙"})
    check("异场景容器内：拒 item_not_in_scene、零写入",
          result7.get("status") == "rejected"
          and result7.get("reason") == "item_not_in_scene"
          and state7.snapshot() == before7, brief(result7))

    # 4h) scene 归属就是当前场景 → 可及
    state8, pc8 = make_store()
    scene8 = add_place(state8, "书房")
    entity_scan.set_scene_active(state8, scene8, 0)
    item8 = add_item(state8, "钥匙串")
    entity_model.set_placement(state8, item8,
                               owner_kind="scene", owner_id=scene8)
    gateway8 = trunk_gateway(state8)
    result8 = run_tool(gateway8, "trunk__add_possession", {"name": "钥匙串"})
    check("scene 归属当前场景：放行入栏",
          not result8.get("error")
          and item8 in possessions(state8, pc8), brief(result8))


# ============================================================
# 5. 已拥有幂等路径维持原逻辑
# ============================================================
def test_owned_idempotent_preserved() -> None:
    print("\n[5] 已拥有幂等路径")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "铜钥匙", scene_id=scene)
    gateway = trunk_gateway(state)

    first = run_tool(gateway, "trunk__add_possession", {"name": "铜钥匙"})
    check("首次获得（在场景）：放行入栏",
          not first.get("error") and item_id in possessions(state, pc_id),
          brief(first))
    before = state.snapshot()
    second = run_tool(gateway, "trunk__add_possession", {"name": "铜钥匙"})
    check("第二次获得：幂等 existing、零写入",
          not second.get("error")
          and second.get("existing") is True
          and "幂等" in str(second.get("note") or "")
          and state.snapshot() == before, brief(second))


def main() -> int:
    print("=" * 60)
    print("trunk__add_possession 场景权威 · "
          "tests/test_trunk_add_possession_scene_authority.py")
    print("=" * 60)
    test_registered_in_scene_allowed()
    test_registered_out_of_scene_rejected()
    test_unregistered_still_rejected()
    test_scene_fallback_and_reachable_sources()
    test_owned_idempotent_preserved()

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
