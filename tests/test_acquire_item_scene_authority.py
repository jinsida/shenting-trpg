# -*- coding: utf-8 -*-
"""gen__acquire_item 程序侧场景校验


覆盖：
  1. 已登记物品在当前场景 → 放行（入栏、复用既有实体）；
  2. 已登记物品在别的场景 → 拒 ``item_not_in_scene``、零写入；
     source 参数（含 exception）不改变结果；
  3. 已登记物品无 placement / 无当前场景 → 拒 ``item_not_in_scene``、零写入；
  4. 未登记物品 → 维持原拒绝 ``item_not_registered``、零写入、不建物；
  5. 场景指针缺失时以 ``clock.now.place`` 兜底（同 event_apply/take_intent 口径）；
  6. 玩家可及来源：玩家持有、在场 NPC 持有、容器/父实体在当前场景 → 放行；
     在场 NPC 在别处且 status=unknown → 拒；
  7. 不改别的写口：失败路径快照逐字不变（无 audit/事件/物品栏变化）。

运行：``python -X utf8 -B tests/test_acquire_item_scene_authority.py``
只用 StateStore 造状态 + 最小 ModuleContext 调真实 ToolGateway；不装配引擎、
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
import coc.structured_extraction as structured_extraction  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402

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
class FakeBus:
    round_no = 0
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []

    def is_enabled(self, module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **_kwargs) -> None:
        return None


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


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


def extraction_gateway(state: StateStore) -> ToolGateway:
    gateway = ToolGateway()
    module = structured_extraction.StructuredExtraction()
    bus = FakeBus()
    ctx = ModuleContext(
        state, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
        bus, "acquire-scene-test", 0)
    module.on_register(ctx)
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

    gateway = extraction_gateway(state)
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "铜钥匙", "source": "pickup"})

    check("已登记且在当前场景：allowed/registered",
          result.get("allowed") is True
          and result.get("status") == "registered", brief(result))
    check("已登记且在当前场景：返回既有实体 id",
          result.get("entity_id") == item_id, brief(result))
    check("已登记且在当前场景：入栏（possessions 含该实体）",
          item_id in possessions(state, pc_id),
          f"possessions={possessions(state, pc_id)}")
    check("已登记且在当前场景：不新建第二个 item 实体",
          [e.get("id") for e in state.list_entities(only_world=False)
           if e.get("type") == "item"] == [item_id])


# ============================================================
# 2. 已登记 + 别的场景 / 无坐标 / 无场景 → 拒
# ============================================================
def test_registered_out_of_scene_rejected() -> None:
    print("\n[2] 已登记物品不在当前场景 → item_not_in_scene、零写入")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    other = add_place(state, "地下室")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "煤油灯", scene_id=other)

    gateway = extraction_gateway(state)
    before = state.snapshot()
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "煤油灯", "source": "exception"})

    check("异场景：allowed=False/status=rejected/item_not_in_scene",
          result.get("allowed") is False
          and result.get("status") == "rejected"
          and result.get("reason") == "item_not_in_scene", brief(result))
    check("异场景：source=exception 也不放行（不依赖 KP 参数声明）",
          result.get("reason") == "item_not_in_scene", brief(result))
    check("异场景：零写入（快照逐字不变）",
          state.snapshot() == before)
    check("异场景：物品栏为空", possessions(state, pc_id) == [])
    check("异场景：物品坐标仍在原场景",
          (entity_model.get_placement(state, item_id) or {}).get("scene_id") == other)

    # 已登记但无 placement → 也不在当前场景
    state2, pc2 = make_store()
    scene2 = add_place(state2, "书房")
    entity_scan.set_scene_active(state2, scene2, 0)
    add_item(state2, "铜钥匙")          # 无坐标
    gateway2 = extraction_gateway(state2)
    before2 = state2.snapshot()
    result2 = run_tool(gateway2, "gen__acquire_item",
                       {"item_name": "铜钥匙", "source": "pickup"})
    check("无坐标：拒 item_not_in_scene、零写入",
          result2.get("allowed") is False
          and result2.get("reason") == "item_not_in_scene"
          and state2.snapshot() == before2, brief(result2))
    check("无坐标：物品栏为空", possessions(state2, pc2) == [])

    # 有坐标但无当前场景（指针与 clock 都无）→ 拒
    state3, pc3 = make_store()
    scene3 = add_place(state3, "书房")
    add_item(state3, "铜钥匙", scene_id=scene3)
    gateway3 = extraction_gateway(state3)
    before3 = state3.snapshot()
    result3 = run_tool(gateway3, "gen__acquire_item", {"item_name": "铜钥匙"})
    check("无当前场景：拒 item_not_in_scene、零写入",
          result3.get("allowed") is False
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

    gateway = extraction_gateway(state)
    before = state.snapshot()
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "铜钥匙", "source": "pickup"})

    check("未登记：allowed=False/status=rejected/item_not_registered",
          result.get("allowed") is False
          and result.get("status") == "rejected"
          and result.get("reason") == "item_not_registered", brief(result))
    check("未登记：零写入（快照逐字不变）",
          state.snapshot() == before)
    check("未登记：不建 item 实体、物品栏为空",
          state.find_entity_by_name("铜钥匙") is None
          and possessions(state, pc_id) == [])


# ============================================================
# 4. 场景解析兜底 + 可及来源
# ============================================================
def test_scene_fallback_and_reachable_sources() -> None:
    print("\n[4] 场景兜底与玩家可及来源")
    # 4a) 无场景指针，clock.now.place 兜底
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    state.set_data("clock", "now", {"place": "书房"}, source="test")
    item_id = add_item(state, "黄铜钥匙", scene_id=scene)
    gateway = extraction_gateway(state)
    result = run_tool(gateway, "gen__acquire_item", {"item_name": "黄铜钥匙"})
    check("clock 兜底（无场景指针）：放行入栏",
          result.get("allowed") is True
          and result.get("status") == "registered"
          and item_id in possessions(state, pc_id), brief(result))

    # 4b) 玩家持有（holder=pc）→ 可及
    state2, pc2 = make_store()
    scene2 = add_place(state2, "书房")
    entity_scan.set_scene_active(state2, scene2, 0)
    item2 = add_item(state2, "怀表")
    entity_model.set_placement(state2, item2, owner_kind="holder", owner_id=pc2)
    gateway2 = extraction_gateway(state2)
    result2 = run_tool(gateway2, "gen__acquire_item", {"item_name": "怀表"})
    check("玩家持有（holder=pc）：放行入栏",
          result2.get("allowed") is True
          and result2.get("status") == "registered"
          and item2 in possessions(state2, pc2), brief(result2))

    # 4c) 在场 NPC 持有（holder=npc）→ 可及（奖励/偷取来源）
    state3, pc3 = make_store()
    scene3 = add_place(state3, "书房")
    entity_scan.set_scene_active(state3, scene3, 0)
    npc3 = state3.create_entity("npc", {"core": {"name": "店主"}}, source="test")
    entity_model.set_placement(state3, npc3, scene_id=scene3)
    item3 = add_item(state3, "煤油灯")
    entity_model.set_placement(state3, item3, owner_kind="holder", owner_id=npc3)
    gateway3 = extraction_gateway(state3)
    result3 = run_tool(gateway3, "gen__acquire_item",
                       {"item_name": "煤油灯", "source": "reward"})
    check("在场 NPC 持有：放行入栏",
          result3.get("allowed") is True
          and result3.get("status") == "registered"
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
    gateway4 = extraction_gateway(state4)
    before4 = state4.snapshot()
    result4 = run_tool(gateway4, "gen__acquire_item",
                       {"item_name": "铜钥匙", "source": "steal"})
    check("不在场 NPC 持有：拒 item_not_in_scene、零写入",
          result4.get("allowed") is False
          and result4.get("reason") == "item_not_in_scene"
          and state4.snapshot() == before4, brief(result4))

    # 4e) 容器在当前场景 → 可及
    state5, pc5 = make_store()
    scene5 = add_place(state5, "书房")
    entity_scan.set_scene_active(state5, scene5, 0)
    box5 = add_item(state5, "木匣", scene_id=scene5)
    item5 = add_item(state5, "钥匙")
    entity_model.set_placement(state5, item5,
                               owner_kind="container", owner_id=box5)
    gateway5 = extraction_gateway(state5)
    result5 = run_tool(gateway5, "gen__acquire_item", {"item_name": "钥匙"})
    check("当前场景容器内：放行入栏",
          result5.get("allowed") is True
          and result5.get("status") == "registered"
          and item5 in possessions(state5, pc5), brief(result5))


def main() -> int:
    print("=" * 60)
    print("gen__acquire_item 场景权威 · tests/test_acquire_item_scene_authority.py")
    print("=" * 60)
    test_registered_in_scene_allowed()
    test_registered_out_of_scene_rejected()
    test_unregistered_still_rejected()
    test_scene_fallback_and_reachable_sources()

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
