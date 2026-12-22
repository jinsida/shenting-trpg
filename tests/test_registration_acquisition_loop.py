# -*- coding: utf-8 -*-
"""M5 登记-获取回路


覆盖：
  1. KP 叙事描述物品 → 后台 ``entity_scan`` 登记 → 真实
     ``trunk__add_possession`` 获取回路成功（不调用已退出 KP 菜单的
     ``gen__register_entity``）；
  2. 玩家输入单独提到物品不登记：扫描只从【叙事文本】标注，玩家原话单列；
     未登记时 ``trunk__add_possession`` 仍拒 ``item_not_registered``、零写入、不建物；
  3. 拒绝文案（trunk / npc_behavior / social_rapport）不再含
     ``gen__register_entity``，只指 KP 叙事 / 后台事实路径；
  4. 获取写面不变量：仍唯一经 ``inventory.ensure_owned``，不建第二个 item。

运行：``python -X utf8 -B tests/test_registration_acquisition_loop.py``
只用 StateStore + 真实 ToolGateway / ``entity_scan.scan_and_apply``；假 LLM
确定性只做标注（从【叙事文本】段识别物品），不联网、不写存档/日志/目标树产物。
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

from engine import state_access  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import inventory  # noqa: E402
from coc import trunk_tools  # noqa: E402
from coc.npc_behavior import NpcBehavior  # noqa: E402
from coc.social_rapport import SocialRapport  # noqa: E402

ITEM_NAME = "铜钥匙"
HIDDEN_TOOL = "gen__register_entity"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def brief(value, limit: int = 320) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


@contextmanager
def _env_switch(value: str | None):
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


# ============================================================
# 夹具
# ============================================================
def _make_state():
    state = StateStore()
    state.set_round(1)
    state.register_type("clock", 1, "测试用 clock")
    state.register_type("npc_location", 1, "测试用 npc_location")
    pc_id = state.create_entity(
        "pc", {"core": {"name": "林远", "hp": 10, "hp_max": 12,
                        "possessions": []}}, source="test")
    scene_id = state.create_entity(
        "place", {"core": {"name": "书房"}}, source="test")
    entity_scan.set_scene_active(state, scene_id, 1)
    return state, pc_id, scene_id


def _trunk_gateway(state):
    gateway = ToolGateway()
    trunk_tools.register_trunk_tools(gateway, state, None)
    return gateway


def _run_tool(gateway, tool, args):
    return asyncio.run(gateway.execute(tool, args))


class _FakeBus:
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


class _FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


def _module_gateway(store, module):
    gateway = ToolGateway()
    state_access.register_module_writes(module.name, module.writes)
    bus = _FakeBus()
    ai = AIPrimitives(bus, gateway, _FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "m5-registration-test", 0)
    module.on_register(ctx)
    return gateway


def _execute_with_writer(gateway, tool, args):
    async def _go():
        with state_access.writer_scope(gateway.writer_of(tool)):
            return await gateway.execute(tool, args)
    return asyncio.run(_go())


class _NarrativeOnlyLLM:
    """确定性假 LLM：按 SCAN_SYSTEM 的职责只从【叙事文本】标注实体；
    【用户本轮话】段里的称呼不作为新建实体来源。"""

    async def stream_chat(self, messages, tools=None, **_kwargs):
        user = str((messages[-1] or {}).get("content") or "")
        narrative = user.split("【叙事文本】", 1)[-1]
        mentions = []
        if ITEM_NAME in narrative:
            mentions.append({"text": ITEM_NAME, "kind": "item",
                             "importance": "minor", "slot": "桌上",
                             "quote": narrative.strip()[:20]})
        yield {"type": "delta", "text": json.dumps(
            {"mentions": mentions, "status_changes": []},
            ensure_ascii=False)}


def _scan(state, narrative, player_input):
    scanner = entity_scan.EntityMentionScanner(llm=_NarrativeOnlyLLM())
    return asyncio.run(scanner.scan_and_apply(
        state, narrative, round_no=1, known=None,
        player_input=player_input, bus=None))


# ============================================================
# 1. KP 叙事 → 后台登记 → 获取成功
# ============================================================
def test_kp_narrative_registers_item_then_acquire() -> None:
    print("-- 1. KP 叙事描述物品 → 后台 entity_scan 登记 → 获取回路成功 --")
    state, pc_id, scene_id = _make_state()
    narrative = "书房的桌上放着一把铜钥匙，钥匙齿磨得发圆。"
    player_input = "我伸手把桌上的东西拿起来塞进兜里。"
    rep = _scan(state, narrative, player_input)
    item = state.find_entity_by_name(ITEM_NAME)
    item_id = str((item or {}).get("id") or "")
    created = [c for c in (rep.get("created") or [])
               if c.get("name") == ITEM_NAME]
    audit = state.audit_tail(200)
    src_audit = [a for a in audit
                 if a.get("op") == "create_entity"
                 and a.get("type") == "item"
                 and a.get("source") == entity_scan.MODULE_NAME]
    check("KP 叙事描述物品 → 后台扫描创建 item 实体（报告 created/审计 source=entity_scan）",
          item is not None and item.get("type") == "item"
          and len(created) == 1 and created[0].get("entity_id") == item_id
          and rep.get("counts", {}).get("created") == 1
          and len(src_audit) >= 1,
          brief({"created": rep.get("created"), "counts": rep.get("counts"),
                 "item": item, "src_audit": src_audit}))
    place = entity_model.get_placement(state, item_id) or {}
    check("后台登记落当前场景坐标（物品在玩家可及来源内）",
          place.get("scene_id") == scene_id, brief(place))

    before_entities = [e.get("id") for e in state.list_entities(only_world=False)
                       if e.get("type") == "item"]
    gateway = _trunk_gateway(state)
    calls = []
    orig = inventory.ensure_owned

    def _spy(*args, **kwargs):
        calls.append((args, kwargs))
        return orig(*args, **kwargs)

    inventory.ensure_owned = _spy
    try:
        result = _run_tool(gateway, "trunk__add_possession", {"name": ITEM_NAME})
    finally:
        inventory.ensure_owned = orig
    pc_ent = state.get_entity(pc_id) or {}
    raw_poss = list((((pc_ent.get("data") or {}).get("core") or {})
                     .get("possessions") or []))
    after_entities = [e.get("id") for e in state.list_entities(only_world=False)
                      if e.get("type") == "item"]
    final_place = entity_model.get_placement(state, item_id) or {}
    check("获取成功（真实 trunk__add_possession 入栏、复用同一 item）",
          not result.get("error")
          and result.get("entity_id") == item_id
          and result.get("canonical_name") == ITEM_NAME
          and inventory.ids(pc_ent) == [item_id]
          and inventory.names(state, pc_ent) == [ITEM_NAME]
          and raw_poss == [item_id],
          brief({"result": result, "raw_poss": raw_poss}))
    check("获取写面仍唯一经 inventory.ensure_owned（调用 1 次、不建第二个 item）",
          len(calls) == 1
          and before_entities == [item_id] and after_entities == [item_id],
          brief({"calls": len(calls), "before": before_entities,
                 "after": after_entities}))
    check("获得后转 holder=PC、场景坐标清空（快照语义不变）",
          final_place.get("owner_kind") == "holder"
          and final_place.get("owner_id") == pc_id
          and not final_place.get("scene_id"),
          brief(final_place))


# ============================================================
# 2. 玩家输入单独提到物品不登记；未登记仍拒
# ============================================================
def test_player_input_alone_does_not_register() -> None:
    print("-- 2. 玩家输入单独提到物品不登记；未登记仍拒 item_not_registered --")
    state, pc_id, _scene_id = _make_state()
    narrative = "你环顾书房，四下一切如常。"
    player_input = f"我抓起桌上的{ITEM_NAME}塞进外套内袋。"
    rep = _scan(state, narrative, player_input)
    items = [e for e in state.list_entities(only_world=False)
             if e.get("type") == "item"]
    check("玩家输入单独提到物品 → 不登记 item、不建实体",
          state.find_entity_by_name(ITEM_NAME) is None
          and items == [] and not (rep.get("created") or [])
          and rep.get("counts", {}).get("created", 0) == 0,
          brief({"created": rep.get("created"), "items": items}))

    contract = entity_scan.scan_messages(narrative, [], player_input=player_input)
    system = str(contract[0].get("content") or "")
    user = str(contract[1].get("content") or "")
    user_part = user.split("【用户本轮话】", 1)[-1]
    user_only = user_part.split("【叙事文本】", 1)[0]
    narrative_part = user_part.split("【叙事文本】", 1)[-1]
    check("扫描契约：实体只从【叙事文本】标注，玩家原话单列不作叙事来源",
          "从【叙事文本】里标出所有实体指代" in system
          and "user_alias" in system and "user_quote" in system
          and ITEM_NAME in user_only and ITEM_NAME not in narrative_part,
          brief({"narrative_segment_has_item": ITEM_NAME in narrative_part,
                 "user_segment_has_item": ITEM_NAME in user_only}))

    gateway = _trunk_gateway(state)
    before = state.snapshot()
    result = _run_tool(gateway, "trunk__add_possession", {"name": ITEM_NAME})
    items2 = [e for e in state.list_entities(only_world=False)
              if e.get("type") == "item"]
    check("玩家输入不放松门槛：仍拒 item_not_registered、零写入、不建物",
          result.get("status") == "rejected"
          and result.get("reason") == "item_not_registered"
          and HIDDEN_TOOL not in str(result.get("error") or "")
          and items2 == [] and state.snapshot() == before,
          brief({"result": result, "items": items2}))


# ============================================================
# 3. 拒绝文案不含已退出 KP 菜单的隐藏工具
# ============================================================
def test_reject_text_has_no_hidden_tool_guidance() -> None:
    print("-- 3. 拒绝文案不含 gen__register_entity（只指 KP 叙事/后台事实路径） --")
    state, _pc_id, _scene_id = _make_state()
    gateway = _trunk_gateway(state)
    before = state.snapshot()
    r = _run_tool(gateway, "trunk__add_possession", {"name": ITEM_NAME})
    err = str(r.get("error") or "")
    check("trunk item_not_registered：拒绝语义不变、文案无隐藏工具",
          r.get("status") == "rejected"
          and r.get("reason") == "item_not_registered"
          and HIDDEN_TOOL not in err
          and "KP" in err and "后台" in err
          and state.snapshot() == before,
          brief(r))

    with _env_switch("0"):
        store, _pc, _scene = _make_state()
        gw = _module_gateway(store, NpcBehavior())
        npc_r = _execute_with_writer(gw, "gen__update_npc_state",
                                     {"npc_id": "npc_missing",
                                      "relation_note": "x"})
        npc_err = str(npc_r.get("error") or "")
        check("npc_behavior 未登记 NPC：文案指向 KP 叙事/后台、无隐藏工具",
              npc_r.get("updated") is False
              and HIDDEN_TOOL not in npc_err
              and "KP" in npc_err and "后台" in npc_err,
              brief(npc_r))

        store2, _pc2, _scene2 = _make_state()
        gw2 = _module_gateway(store2, SocialRapport())
        bond_r = _execute_with_writer(gw2, "gen__bond_event",
                                      {"npc_id": "npc_missing",
                                       "event_type": "共历危机"})
        bond_err = str(bond_r.get("error") or "")
        check("social_rapport 未登记 NPC：文案指向 KP 叙事/后台、无隐藏工具",
              bond_r.get("bonded") is False
              and HIDDEN_TOOL not in bond_err
              and "KP" in bond_err and "后台" in bond_err,
              brief(bond_r))

    for rel in ("coc/trunk_tools.py", "coc/npc_behavior.py",
                "coc/social_rapport.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        check(f"{rel} 源文件不含 gen__register_entity（两分支文案同步）",
              HIDDEN_TOOL not in text,
              f"count={text.count(HIDDEN_TOOL)}")


# ============================================================
# 4. 获取写面不变量：inventory.ensure_owned 唯一写口
# ============================================================
def test_inventory_ensure_owned_single_write_surface() -> None:
    print("-- 4. 获取写面不变量：inventory.ensure_owned 仍是唯一写口 --")
    trunk_src = (ROOT / "coc" / "trunk_tools.py").read_text(encoding="utf-8")
    inv_src = (ROOT / "coc" / "inventory.py").read_text(encoding="utf-8")
    check("trunk_tools.add_possession 旧路径仍调用 inventory.ensure_owned（无直写 possessions）",
          "inventory.ensure_owned(" in trunk_src
          and "state.update_entity(" not in trunk_src,
          f"ensure_owned={'inventory.ensure_owned(' in trunk_src} "
          f"direct_update={'state.update_entity(' in trunk_src}")
    check("inventory.ensure_owned 仍是物品栏写入口（def 保留）",
          "def ensure_owned(" in inv_src, "")


def main() -> int:
    print("M5 登记-获取回路：")
    test_kp_narrative_registers_item_then_acquire()
    test_player_input_alone_does_not_register()
    test_reject_text_has_no_hidden_tool_guidance()
    test_inventory_ensure_owned_single_write_surface()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\nM5 登记-获取回路 · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
