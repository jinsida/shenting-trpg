# -*- coding: utf-8 -*-
"""gen__acquire_item 归属转 holder


覆盖：
  1. 已登记物品在当前场景 → ensure_owned 入栏成功后 set_placement(holder=PC)，
     scene_id 清空，场景物品投影不再列它；
  2. 原由 NPC 持有 → 获得后归属转 PC（同口径 holder，不保留 NPC 归属）；
  3. 归属写入失败 → 与入栏同事务回滚，不落半写（物品栏/坐标/事件/审计）；
  4. 重复获得幂等（不重复入栏、归属/坐标不抖）；
  5. 与 trunk__add_possession 的 holder 口径逐字段一致；
  6. 未登记/不可达拒绝不变（零写入）。

运行：``python -X utf8 -B tests/test_acquire_item_holder_authority.py``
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

import coc.entity_model as entity_model  # noqa: E402  坐标/归属唯一写口
import coc.entity_scan as entity_scan  # noqa: E402  当前场景指针
import coc.structured_extraction as structured_extraction  # noqa: E402
from coc import trunk_tools  # noqa: E402  同口径对照
from engine.narrative.fact_sheet import scene_item_names  # noqa: E402  只读投影
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402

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


def extraction_gateway(state: StateStore) -> ToolGateway:
    gateway = ToolGateway()
    module = structured_extraction.StructuredExtraction()
    bus = FakeBus()
    ctx = ModuleContext(
        state, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
        bus, "acquire-holder-test", 0)
    module.on_register(ctx)
    return gateway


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


def raw_placement(state: StateStore, item_id: str) -> dict:
    ent = state.get_entity(item_id) or {}
    return ((ent.get("data") or {}).get("placement") or {})


# ============================================================
# 1. 场景物品 → 入栏 + holder=PC
# ============================================================
def test_acquire_sets_holder() -> None:
    print("\n[1] 已登记物品在当前场景 → 入栏并转 holder")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "铜钥匙", scene_id=scene)
    before = entity_model.get_placement(state, item_id) or {}
    check("获得前：item 在场景、无 owner 归属",
          before.get("scene_id") == scene and not before.get("owner_kind"),
          brief(before))

    gateway = extraction_gateway(state)
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "铜钥匙", "source": "pickup"})
    check("已登记且在当前场景：allowed/registered",
          result.get("allowed") is True
          and result.get("status") == "registered", brief(result))
    check("已登记且在当前场景：返回既有实体 id",
          result.get("entity_id") == item_id, brief(result))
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
          [e.get("id") for e in state.list_entities(only_world=False)
           if e.get("type") == "item"] == [item_id])


# ============================================================
# 2. NPC 持有 → 归属转 PC
# ============================================================
def test_acquire_transfers_holder_from_npc() -> None:
    print("\n[2] NPC 持有 → 获得后归属转 PC")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    npc_id = state.create_entity(
        "npc", {"core": {"name": "店主"}}, source="test")
    entity_model.set_placement(state, npc_id, scene_id=scene)
    item_id = add_item(state, "煤油灯")
    entity_model.set_placement(state, item_id,
                               owner_kind="holder", owner_id=npc_id)

    result = run_tool(extraction_gateway(state), "gen__acquire_item",
                      {"item_name": "煤油灯", "source": "reward"})
    placement = entity_model.get_placement(state, item_id) or {}
    check("NPC 持有且在场：放行入栏",
          result.get("allowed") is True
          and result.get("status") == "registered"
          and item_id in possessions(state, pc_id), brief(result))
    check("归属转 PC：owner_kind=holder / owner_id=pc",
          placement.get("owner_kind") == "holder"
          and placement.get("owner_id") == pc_id, brief(placement))
    check("转 PC 后：scene_id 清空",
          str(placement.get("scene_id") or "") == "", brief(placement))


# ============================================================
# 3. 归属失败 → 同事务回滚
# ============================================================
def test_ownership_failure_rolls_back() -> None:
    print("\n[3] 归属写入失败 → 入栏同事务回滚，不落半写")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "铜钥匙", scene_id=scene)
    gateway = extraction_gateway(state)
    before_placement = entity_model.get_placement(state, item_id) or {}
    before_events = list(state.get_events())
    before_audit = [a.get("op") for a in state.audit_tail(limit=10 ** 9)]

    original = entity_model.set_placement

    def boom(*args, **kwargs):
        raise RuntimeError("set_placement boom（测试注入）")

    entity_model.set_placement = boom
    try:
        result = run_tool(gateway, "gen__acquire_item",
                          {"item_name": "铜钥匙", "source": "pickup"})
    finally:
        entity_model.set_placement = original

    check("归属失败：allowed=False/status=rejected",
          result.get("allowed") is False
          and result.get("status") == "rejected", brief(result))
    check("归属失败：沿用原拒绝 reason",
          result.get("reason") == "物品未加入物品栏：「铜钥匙」。", brief(result))
    check("归属失败：detail 带异常原文",
          "RuntimeError" in str(result.get("detail") or "")
          and "set_placement boom" in str(result.get("detail") or ""),
          brief(result))
    check("回滚：物品栏未落（possessions 仍空）",
          not possessions(state, pc_id),
          f"possessions={possessions(state, pc_id)}")
    placement = entity_model.get_placement(state, item_id) or {}
    check("回滚：坐标回到事务前",
          placement == before_placement, brief(placement))
    check("回滚：无事件残留",
          list(state.get_events()) == before_events,
          f"events={len(state.get_events())} before={len(before_events)}")
    after_audit = [a.get("op") for a in state.audit_tail(limit=10 ** 9)]
    check("回滚：审计丢弃事务内写入，只留 transaction_rollback",
          after_audit == before_audit + ["transaction_rollback"],
          f"audit_tail={after_audit[-6:]}")


# ============================================================
# 4. 重复获得幂等
# ============================================================
def test_reacquire_idempotent() -> None:
    print("\n[4] 再获得：幂等，不重复入栏、归属/坐标不抖")
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    entity_scan.set_scene_active(state, scene, 0)
    item_id = add_item(state, "铜钥匙", scene_id=scene)
    gateway = extraction_gateway(state)
    run_tool(gateway, "gen__acquire_item", {"item_name": "铜钥匙"})
    placement_first = entity_model.get_placement(state, item_id) or {}
    poss_first = list(possessions(state, pc_id))

    result = run_tool(gateway, "gen__acquire_item", {"item_name": "铜钥匙"})
    placement_second = entity_model.get_placement(state, item_id) or {}
    check("再获得：allowed/already_owned",
          result.get("allowed") is True
          and result.get("status") == "already_owned", brief(result))
    check("再获得：物品栏不重复",
          possessions(state, pc_id) == poss_first,
          f"first={poss_first} second={possessions(state, pc_id)}")
    check("再获得：归属/坐标不抖",
          placement_second == placement_first, brief(placement_second))


# ============================================================
# 5. 与 trunk 同口径
# ============================================================
def test_same_as_trunk() -> None:
    print("\n[5] 与 trunk__add_possession 的 holder 口径逐字段一致")
    state1, _pc1 = make_store()
    scene1 = add_place(state1, "书房")
    entity_scan.set_scene_active(state1, scene1, 0)
    item1 = add_item(state1, "铜钥匙", scene_id=scene1)
    result1 = run_tool(extraction_gateway(state1), "gen__acquire_item",
                       {"item_name": "铜钥匙", "source": "pickup"})

    state2, _pc2 = make_store()
    scene2 = add_place(state2, "书房")
    entity_scan.set_scene_active(state2, scene2, 0)
    item2 = add_item(state2, "铜钥匙", scene_id=scene2)
    result2 = run_tool(trunk_gateway(state2), "trunk__add_possession",
                       {"name": "铜钥匙"})

    check("两路都成功",
          result1.get("allowed") is True and not result2.get("error"),
          f"acquire={brief(result1)} trunk={brief(result2)}")
    placement1 = entity_model.get_placement(state1, item1) or {}
    placement2 = entity_model.get_placement(state2, item2) or {}
    fields = ("importance", "scene_id", "parent_id", "coord",
              "owner_kind", "owner_id")
    check("两路 placement 同口径（六字段逐项相等）",
          all(placement1.get(k) == placement2.get(k) for k in fields),
          f"acquire={brief(placement1)} trunk={brief(placement2)}")


# ============================================================
# 6. 校验不变
# ============================================================
def test_validation_unchanged() -> None:
    print("\n[6] 未登记/不可达拒绝不变（零写入）")
    # 不可达：物品在别的场景
    state, pc_id = make_store()
    scene = add_place(state, "书房")
    other = add_place(state, "地下室")
    entity_scan.set_scene_active(state, scene, 0)
    add_item(state, "煤油灯", scene_id=other)
    gateway = extraction_gateway(state)
    before = state.snapshot()
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "煤油灯", "source": "exception"})
    check("不可达：仍拒 item_not_in_scene、零写入",
          result.get("allowed") is False
          and result.get("reason") == "item_not_in_scene"
          and state.snapshot() == before, brief(result))

    # 未登记：无检定成功 → 保持原拒绝
    state2, pc2 = make_store()
    scene2 = add_place(state2, "书房")
    entity_scan.set_scene_active(state2, scene2, 0)
    gateway2 = extraction_gateway(state2)
    before2 = state2.snapshot()
    result2 = run_tool(gateway2, "gen__acquire_item",
                       {"item_name": "铜钥匙", "source": "pickup"})
    check("未登记：仍拒 item_not_registered、零写入、不建物",
          result2.get("allowed") is False
          and result2.get("reason") == "item_not_registered"
          and state2.snapshot() == before2
          and not possessions(state2, pc2), brief(result2))


def main() -> int:
    print("=" * 60)
    print("gen__acquire_item 归属转 holder · "
          "tests/test_acquire_item_holder_authority.py")
    print("=" * 60)
    test_acquire_sets_holder()
    test_acquire_transfers_holder_from_npc()
    test_ownership_failure_rolls_back()
    test_reacquire_idempotent()
    test_same_as_trunk()
    test_validation_unchanged()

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
