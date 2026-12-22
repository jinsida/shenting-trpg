# -*- coding: utf-8 -*-
"""物品注册放置断点：gen__register_entity(etype=item) → placement → acquire


覆盖：
  1. 有当前场景（scene.active 指针 / clock.now.place 兜底）：world item 正式登记
     后 placement.scene_id = 当前场景 → gen__acquire_item 成功入栏；
  2. 无当前场景（指针与 clock 均无，或 clock 指向未登记地名）：登记成功但
     placement 保持空（不伪造），acquire 仍拒 item_not_in_scene；
  3. NPC 注册行为不变（placement + npc_location=present）；item 不写位置账本；
     scope=scene 的物品不写场景坐标（保持原语义）；
  4. 既有 acquire 拒绝语义保留：异场景 / 未登记 / 无坐标 → 拒且零写入；
  5. 两阶段提案态（TOOL_TWO_PHASE_ENABLED=1）：登记提案 commit 后 placement 落地。

运行：``python -X utf8 -B tests/test_item_register_placement.py``
只用 StateStore 造状态 + 最小 ModuleContext 调真实 ToolGateway；不装配引擎、
不联网、不写存档/日志、不碰端口。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
import coc.entity_model as entity_model  # noqa: E402
import coc.entity_scan as entity_scan  # noqa: E402
import coc.structured_extraction as structured_extraction  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def brief(value, limit: int = 300) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


@contextmanager
def env_switch(value: str | None):
    old = os.environ.get("TOOL_TWO_PHASE_ENABLED")
    if value is None:
        os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
    else:
        os.environ["TOOL_TWO_PHASE_ENABLED"] = str(value)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
        else:
            os.environ["TOOL_TWO_PHASE_ENABLED"] = old


class FakeBus:
    round_no = 1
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


# ============================================================
# 夹具
# ============================================================
def make_store() -> tuple[StateStore, str]:
    state = StateStore()
    state.set_round(1)
    state.register_type("clock", 1, "测试用 clock")
    pc_id = state.create_entity(
        "pc", {"core": {"name": "林远", "hp": 10, "hp_max": 12}},
        source="test")
    return state, pc_id


def add_place(state: StateStore, name: str) -> str:
    return state.create_entity("place", {"core": {"name": name}}, source="test")


def set_clock_place(state: StateStore, place: str) -> None:
    state.set_data("clock", "now", {"place": place}, source="test")


def seed_temp(state: StateStore, name: str) -> None:
    """临时记忆已有该名称 → register_entity 走既有合法来源（升级为正式提取）。"""
    temp = list(state.get_data("extraction", "temp", []) or [])
    temp.append({"id": f"temp_{len(temp) + 1}", "round": 0,
                 "kind": "note_temp", "text": name})
    state.set_data("extraction", "temp", temp, source="test")


def extraction_gateway(state: StateStore):
    gateway = ToolGateway()
    module = structured_extraction.StructuredExtraction()
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ctx = ModuleContext(
        state, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
        bus, "item-register-placement-test", 0)
    module.on_register(ctx)
    return gateway, module, bus


def execute(gateway: ToolGateway, tool: str, args: dict,
            text: str = "") -> dict:
    async def _go():
        round_scope.set_text(text)
        try:
            with state_access.writer_scope(gateway.writer_of(tool)):
                return await gateway.execute(tool, args)
        finally:
            round_scope.clear()
    return asyncio.run(_go())


def register_item(gateway: ToolGateway, state: StateStore, name: str,
                  *, scope: str = "world") -> dict:
    seed_temp(state, name)
    return execute(gateway, "gen__register_entity",
                   {"etype": "item", "name": name, "brief": f"{name}（测试）",
                    "scope": scope})


def placement_of(state: StateStore, eid: str) -> dict:
    return entity_model.get_placement(state, eid)


def locations(state: StateStore) -> dict:
    return state.get_data("npc_location", "locations", {}) or {}


def possessions(state: StateStore, pc_id: str) -> list:
    ent = state.get_entity(pc_id) or {}
    return list((((ent.get("data") or {}).get("core") or {})
                 .get("possessions") or []))


def open_scope(gateway: ToolGateway, state: StateStore,
               sid: str = "s-item-register", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no,
                                 state=state)
    return gateway.current_proposal_scope()


# ============================================================
# 1. 有当前场景（场景指针）→ placement=当前场景 → acquire 成功
# ============================================================
def test_item_with_scene_acquire_succeeds() -> None:
    print("\n[1] 有当前场景（scene.active 指针）→ placement → acquire 成功")
    with env_switch(None):
        state, pc_id = make_store()
        scene = add_place(state, "六号房")
        entity_scan.set_scene_active(state, scene, 1)
        gateway, _module, _bus = extraction_gateway(state)

        res = register_item(gateway, state, "铜牌")
        item_id = str(res.get("entity_id") or "")
        pl = placement_of(state, item_id)
        check("world item 正式登记成功（registered，item_ 前缀）",
              res.get("registered") is True and res.get("status") == "registered"
              and item_id.startswith("item_"), brief(res))
        check("登记后 placement.scene_id = 当前场景",
              pl.get("scene_id") == scene,
              f"placement={pl} scene={scene}")
        check("item 登记不写 npc_location（位置账本只归 NPC）",
              item_id not in locations(state), brief(locations(state)))

        acquire = execute(gateway, "gen__acquire_item",
                          {"item_name": "铜牌", "source": "pickup"})
        check("有场景登记后 acquire 成功（allowed/registered）",
              acquire.get("allowed") is True
              and acquire.get("status") == "registered", brief(acquire))
        check("acquire 复用既有 item 实体并入栏",
              acquire.get("entity_id") == item_id
              and item_id in possessions(state, pc_id),
              brief({"acquire": acquire, "possessions": possessions(state, pc_id)}))
        check("不新建第二个 item 实体",
              [e.get("id") for e in state.list_entities(only_world=False)
               if e.get("type") == "item"] == [item_id])


# ============================================================
# 2. 有当前场景（clock 兜底）→ placement=当前场景 → acquire 成功
# ============================================================
def test_item_with_clock_scene_acquire_succeeds() -> None:
    print("\n[2] 有当前场景（无指针，clock.now.place 兜底）→ acquire 成功")
    with env_switch(None):
        state, pc_id = make_store()
        scene = add_place(state, "书房")
        set_clock_place(state, "书房")
        gateway, _module, _bus = extraction_gateway(state)

        res = register_item(gateway, state, "黄铜钥匙")
        item_id = str(res.get("entity_id") or "")
        check("clock 兜底：placement.scene_id = 当前场景",
              res.get("status") == "registered"
              and placement_of(state, item_id).get("scene_id") == scene,
              brief({"res": res, "placement": placement_of(state, item_id)}))
        acquire = execute(gateway, "gen__acquire_item", {"item_name": "黄铜钥匙"})
        check("clock 兜底：登记后 acquire 成功入栏",
              acquire.get("allowed") is True
              and acquire.get("status") == "registered"
              and item_id in possessions(state, pc_id), brief(acquire))


# ============================================================
# 3. 无当前场景 → 不伪造 placement；acquire 仍拒 item_not_in_scene
# ============================================================
def test_item_without_scene_no_fake_placement() -> None:
    print("\n[3] 无当前场景 → placement 不伪造；acquire 仍拒 item_not_in_scene")
    with env_switch(None):
        state, pc_id = make_store()
        gateway, _module, _bus = extraction_gateway(state)
        res = register_item(gateway, state, "铜牌")
        item_id = str(res.get("entity_id") or "")
        check("无场景：登记本身仍成功",
              res.get("status") == "registered" and item_id.startswith("item_"),
              brief(res))
        check("无场景：placement.scene_id 保持为空（不伪造）",
              placement_of(state, item_id).get("scene_id") == "",
              brief(placement_of(state, item_id)))
        check("无场景：item 不写 npc_location",
              item_id not in locations(state), brief(locations(state)))

        before = state.snapshot()
        acquire = execute(gateway, "gen__acquire_item", {"item_name": "铜牌"})
        check("无场景登记后 acquire 仍拒 item_not_in_scene",
              acquire.get("allowed") is False
              and acquire.get("reason") == "item_not_in_scene", brief(acquire))
        check("无场景 acquire 拒绝零写入（快照不变）",
              state.snapshot() == before, "")
        check("无场景 acquire 拒绝后物品栏为空",
              possessions(state, pc_id) == [],
              brief(possessions(state, pc_id)))

        # clock.now.place 指向未登记地名 → 同样不写假 placement
        state2, _pc2 = make_store()
        set_clock_place(state2, "未登记的街口")
        gateway2, _m2, _b2 = extraction_gateway(state2)
        res2 = register_item(gateway2, state2, "火柴")
        item2 = str(res2.get("entity_id") or "")
        check("clock 指向未登记地名：不写假 placement",
              res2.get("status") == "registered"
              and placement_of(state2, item2).get("scene_id") == "",
              brief({"res": res2, "placement": placement_of(state2, item2)}))


# ============================================================
# 4. NPC / scope=scene 既有行为不变
# ============================================================
def test_npc_and_scope_behavior_unchanged() -> None:
    print("\n[4] NPC 注册行为不变 / scope=scene 物品不写场景坐标")
    with env_switch(None):
        state, _pc_id = make_store()
        scene = add_place(state, "六号房")
        entity_scan.set_scene_active(state, scene, 1)
        set_clock_place(state, "六号房")   # NPC 出现事件按 clock.now.place 取场景
        gateway, _module, _bus = extraction_gateway(state)

        seed_temp(state, "老板娘")
        npc_res = execute(gateway, "gen__register_entity",
                          {"etype": "npc", "name": "老板娘",
                           "brief": "旅店老板娘", "scope": "world"})
        npc_id = str(npc_res.get("entity_id") or "")
        loc = (locations(state).get(npc_id) or {})
        check("NPC：placement.scene_id = 当前场景",
              npc_res.get("status") == "registered"
              and placement_of(state, npc_id).get("scene_id") == scene,
              brief({"res": npc_res, "placement": placement_of(state, npc_id)}))
        check("NPC：npc_location=present + 场景名（行为不变）",
              loc.get("status") == "present"
              and loc.get("last_known_place") == "六号房", brief(loc))

        # scope=scene 的 item 属于场外氛围，不写场景坐标（只 world 补 placement）
        scene_item = register_item(gateway, state, "旧火柴", scope="scene")
        scene_item_id = str(scene_item.get("entity_id") or "")
        check("scope=scene 物品：不写场景坐标（不猜）",
              scene_item.get("status") == "registered"
              and placement_of(state, scene_item_id).get("scene_id") == "",
              brief({"res": scene_item,
                     "placement": placement_of(state, scene_item_id)}))
        check("scope=scene 物品：不写 npc_location",
              scene_item_id not in locations(state), brief(locations(state)))


# ============================================================
# 5. 既有 acquire 拒绝语义保留
# ============================================================
def test_existing_acquire_rejections_preserved() -> None:
    print("\n[5] 既有 acquire 拒绝语义保留（异场景 / 未登记）")
    with env_switch(None):
        state, pc_id = make_store()
        scene_a = add_place(state, "六号房")
        scene_b = add_place(state, "码头")
        entity_scan.set_scene_active(state, scene_a, 1)
        gateway, _module, _bus = extraction_gateway(state)

        res = register_item(gateway, state, "黄铜钥匙")
        item_id = str(res.get("entity_id") or "")
        check("[前置] 登记后 item 在六号房",
              placement_of(state, item_id).get("scene_id") == scene_a,
              brief(placement_of(state, item_id)))

        # 场景切到码头：物品仍在六号房 → 异场景拒、零写入
        entity_scan.set_scene_active(state, scene_b, 2)
        before = state.snapshot()
        acquire = execute(gateway, "gen__acquire_item", {"item_name": "黄铜钥匙"})
        check("异场景：拒 item_not_in_scene",
              acquire.get("allowed") is False
              and acquire.get("reason") == "item_not_in_scene", brief(acquire))
        check("异场景：零写入（快照不变）", state.snapshot() == before, "")
        check("异场景：物品栏为空", possessions(state, pc_id) == [],
              brief(possessions(state, pc_id)))

        # 未登记物品 → 仍拒 item_not_registered、零写入
        before2 = state.snapshot()
        unreg = execute(gateway, "gen__acquire_item", {"item_name": "不存在的东西"})
        check("未登记：拒 item_not_registered",
              unreg.get("allowed") is False
              and unreg.get("reason") == "item_not_registered", brief(unreg))
        check("未登记：零写入（快照不变）", state.snapshot() == before2, "")


# ============================================================
# 6. 两阶段提案态：commit 后 placement 落地
# ============================================================
def test_two_phase_item_placement_lands_on_commit() -> None:
    print("\n[6] 两阶段提案态：item 登记提案 commit 后 placement 落地")
    with env_switch("1"):
        state, pc_id = make_store()
        scene = add_place(state, "六号房")
        entity_scan.set_scene_active(state, scene, 1)
        gateway, _module, _bus = extraction_gateway(state)
        open_scope(gateway, state)

        seed_temp(state, "铜牌")
        draft = "桌上放着一枚铜牌。"
        res = execute(gateway, "gen__register_entity",
                      {"etype": "item", "name": "铜牌", "brief": "桌上铜牌",
                       "scope": "world"}, text=draft)
        item_tmp = str(res.get("entity_id") or "")
        check("提案期：返回 registered + 临时 ID，未落盘",
              res.get("status") == "registered" and item_tmp.startswith("tmp:")
              and state.find_entity_by_name("铜牌") is None, brief(res))

        rep = gateway.commit_proposals(state=state, final_text=draft)
        ent = state.find_entity_by_name("铜牌")
        real_id = str((ent or {}).get("id") or "")
        check("提案提交成功（未回滚）",
              rep is not None and rep.rolled_back is False
              and real_id != "" and not real_id.startswith("tmp:"),
              brief(rep.public() if rep else None))
        check("commit 后 placement.scene_id = 当前场景",
              placement_of(state, real_id).get("scene_id") == scene,
              brief({"id": real_id, "placement": placement_of(state, real_id)}))

        acquire = execute(gateway, "gen__acquire_item", {"item_name": "铜牌"})
        check("commit 后 acquire 成功入栏",
              acquire.get("allowed") is True
              and acquire.get("entity_id") == real_id
              and real_id in possessions(state, pc_id), brief(acquire))


def main() -> int:
    print("=" * 60)
    print("物品注册放置断点 · tests/test_item_register_placement.py")
    print("=" * 60)
    test_item_with_scene_acquire_succeeds()
    test_item_with_clock_scene_acquire_succeeds()
    test_item_without_scene_no_fake_placement()
    test_npc_and_scope_behavior_unchanged()
    test_existing_acquire_rejections_preserved()
    test_two_phase_item_placement_lands_on_commit()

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
