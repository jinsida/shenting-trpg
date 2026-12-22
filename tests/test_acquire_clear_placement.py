# -*- coding: utf-8 -*-
"""获得物品移出场景

覆盖：
  1. ``event_apply._acquire_item``：``ensure_owned`` 成功后 ``placement.scene_id`` 为空；
  2. 同一事实在事实清单里不再列「场景物品」（P1/fact_sheet 投影），随身行仍在；
  3. ``possessions`` 仍有该物品（入栏没被清坐标影响）；
  4. 再 acquire 幂等（applied=False、物品栏不重复、坐标仍空）；
  5. 清坐标失败 → 整笔回滚（物品栏/幂等标记/坐标全部回到事务前）；
  6. ``trunk__add_possession`` 获得路径同样清场景（入栏 + 清坐标同事务）。

运行：``python -X utf8 -B tests/test_acquire_clear_placement.py``
只依赖 StateStore（造状态）+ coc.event_apply / coc.trunk_tools / entity_model /
inventory / engine.narrative.fact_sheet；不碰 LLM、不读写 saves / logs。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.state_store import StateStore  # noqa: E402
from engine.narrative.fact_sheet import (  # noqa: E402
    build_fact_sheet, scene_item_names)
from coc import entity_model, inventory, trunk_tools  # noqa: E402
from coc.event_apply import apply_event  # noqa: E402

PASS = 0
FAIL = 0
FAILED = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  [FAIL] {name}  {detail}")


def make_state():
    """一套最小 COC 状态：PC + 场景（书房）+ 已放在场景里的 item。"""
    state = StateStore()
    state.register_type("clock", 1, "测试用 clock")
    pc_id = state.create_entity(
        "pc", {"core": {"name": "调查员", "hp": 10, "hp_max": 10,
                        "possessions": []}})
    scene_id = state.create_entity("place", {"core": {"name": "书房"}})
    item_id = state.create_entity("item", {"core": {"name": "黄铜钥匙"}})
    entity_model.set_placement(state, item_id, scene_id=scene_id)
    state.set_data("clock", "now", {
        "place": "书房", "year": 1925, "month": 3, "day": 4,
        "hour": 21, "minute": 30,
    })
    return state, pc_id, scene_id, item_id


def scene_row(text):
    """事实清单里的「场景物品」行（无该行 → ""）。"""
    for line in str(text or "").splitlines():
        if line.startswith("场景物品："):
            return line
    return ""


def owns(state, pc_id, item_id):
    pc = state.get_entity(pc_id) or {}
    poss = ((pc.get("data") or {}).get("core") or {}).get("possessions") or []
    return item_id in poss


def acquire(state, name, **extra):
    event = {"type": "acquire_item", "item_name": name}
    event.update(extra)
    return apply_event(state, event, round_no=1)


def test_acquire_clears_placement():
    print("\n[1] event_apply acquire：清场景坐标 + 入栏 + 事实清单不列场景物品")
    state, pc_id, scene_id, item_id = make_state()

    sheet_before = build_fact_sheet(state)
    check("获得前：item 在场景物品投影里",
          scene_item_names(state) == ["黄铜钥匙"],
          f"scene_item_names={scene_item_names(state)}")
    check("获得前：事实清单有「场景物品：黄铜钥匙」",
          "黄铜钥匙" in scene_row(sheet_before),
          f"row={scene_row(sheet_before)!r}")

    result = acquire(state, "黄铜钥匙")
    check("acquire：ok=True", result["ok"] is True, str(result))
    check("acquire：applied=True（入栏）", result["applied"] is True, str(result))

    placement = entity_model.get_placement(state, item_id) or {}
    check("acquire 后：placement.scene_id 为空",
          str(placement.get("scene_id") or "") == "",
          f"placement={placement}")
    check("acquire 后：possessions 仍有该 item",
          owns(state, pc_id, item_id),
          f"possessions={((state.get_entity(pc_id) or {}).get('data') or {}).get('core', {}).get('possessions')}")
    check("acquire 后：随身投影含「黄铜钥匙」",
          "黄铜钥匙" in inventory.names(state, state.get_entity(pc_id)),
          f"names={inventory.names(state, state.get_entity(pc_id))}")

    sheet_after = build_fact_sheet(state)
    check("acquire 后：场景物品投影为空", scene_item_names(state) == [],
          f"scene_item_names={scene_item_names(state)}")
    check("acquire 后：事实清单无「场景物品」行（或行内无该物品）",
          "黄铜钥匙" not in scene_row(sheet_after),
          f"row={scene_row(sheet_after)!r}")
    check("acquire 后：物品仍出现在事实清单（随身行）",
          "黄铜钥匙" in sheet_after, "事实清单未含物品名")


def test_reacquire_idempotent():
    print("\n[2] 再 acquire 幂等：applied=False、物品栏不重复、坐标仍空")
    state, pc_id, scene_id, item_id = make_state()
    acquire(state, "黄铜钥匙")
    names_first = list(inventory.names(state, state.get_entity(pc_id)))

    result = acquire(state, "黄铜钥匙")
    check("再 acquire：ok=True", result["ok"] is True, str(result))
    check("再 acquire：applied=False", result["applied"] is False, str(result))
    check("再 acquire：reason=no_state_change",
          result["reason"] == "no_state_change", str(result))
    check("再 acquire：物品栏不重复",
          inventory.names(state, state.get_entity(pc_id)) == names_first,
          f"before={names_first} after={inventory.names(state, state.get_entity(pc_id))}")
    placement = entity_model.get_placement(state, item_id) or {}
    check("再 acquire：placement.scene_id 仍为空",
          str(placement.get("scene_id") or "") == "",
          f"placement={placement}")


def test_clear_failure_rolls_back():
    print("\n[3] 清坐标失败：整笔回滚（物品栏/坐标/幂等标记）")
    state, pc_id, scene_id, item_id = make_state()
    original = entity_model.set_placement

    def boom(*args, **kwargs):
        raise RuntimeError("set_placement boom（测试注入）")

    entity_model.set_placement = boom
    try:
        result = acquire(state, "黄铜钥匙")
    finally:
        entity_model.set_placement = original

    check("清坐标失败：ok=False", result["ok"] is False, str(result))
    check("清坐标失败：reason 是 apply_error",
          str(result.get("reason") or "").startswith("apply_error"),
          str(result))
    check("回滚：物品栏未落（possessions 仍空）",
          not owns(state, pc_id, item_id),
          f"possessions={((state.get_entity(pc_id) or {}).get('data') or {}).get('core', {}).get('possessions')}")
    placement = entity_model.get_placement(state, item_id) or {}
    check("回滚：坐标回到事务前（scene_id 仍是书房）",
          str(placement.get("scene_id") or "") == scene_id,
          f"placement={placement}")
    try:
        marker = state.get_data("event_apply", result["event_id"], None)
    except Exception:               # noqa: BLE001 - 类型未注册 = 没有标记
        marker = None
    check("回滚：幂等标记未落", marker is None, f"marker={marker}")
    check("回滚：事实清单仍把物品列在场景物品", scene_item_names(state) == ["黄铜钥匙"],
          f"scene_item_names={scene_item_names(state)}")


class _FakeGateway:
    def __init__(self):
        self.tools = {}

    def register_tool(self, name, description, schema, fn, source=None):
        self.tools[name] = fn


def test_trunk_add_possession_clears_placement():
    print("\n[4] trunk__add_possession：获得同样移出场景（入栏 + 清坐标同事务）")
    state, pc_id, scene_id, item_id = make_state()
    gateway = _FakeGateway()
    trunk_tools.register_trunk_tools(gateway, state, None)
    add = gateway.tools["trunk__add_possession"]

    result = add({"name": "黄铜钥匙"})
    check("trunk add：返回无 error", "error" not in result, str(result))
    placement = entity_model.get_placement(state, item_id) or {}
    check("trunk add：placement.scene_id 为空",
          str(placement.get("scene_id") or "") == "",
          f"placement={placement}")
    check("trunk add：possessions 有该 item", owns(state, pc_id, item_id),
          f"possessions={((state.get_entity(pc_id) or {}).get('data') or {}).get('core', {}).get('possessions')}")
    check("trunk add：场景物品投影为空", scene_item_names(state) == [],
          f"scene_item_names={scene_item_names(state)}")

    result2 = add({"name": "黄铜钥匙"})
    check("trunk add 再调用：幂等 existing=True",
          result2.get("existing") is True and "error" not in result2,
          str(result2))
    placement2 = entity_model.get_placement(state, item_id) or {}
    check("trunk add 再调用：坐标仍空",
          str(placement2.get("scene_id") or "") == "",
          f"placement={placement2}")


def main():
    print("=" * 60)
    print("获得物品移出场景 · tests/test_acquire_clear_placement.py")
    print("=" * 60)
    test_acquire_clears_placement()
    test_reacquire_idempotent()
    test_clear_failure_rolls_back()
    test_trunk_add_possession_clears_placement()
    print("\n" + "-" * 60)
    print(f"TOTAL {PASS + FAIL}  PASS {PASS}  FAIL {FAIL}")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
