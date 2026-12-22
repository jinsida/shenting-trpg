# -*- coding: utf-8 -*-
"""item 唯一所属

覆盖：
  1. ``set_placement(owner_kind="holder", owner_id=pc)``：落库 owner_kind=holder、
     owner_id=pc、``scene_id`` 清空（owner_kind=holder 时 scene_id 不作归属）；
  2. 旧调用（不传 owner_*）：落库键集合与语义逐字不变（无 owner 键、坐标照旧）；
  3. ``event_apply`` 的 ``acquire_item``：owner_kind=holder + scene_id 空 + possessions 有；
  4. 事实清单「场景物品」行不列 holder item，随身行仍列；
  5. P1 结构邻域：holder item 不进【在场】、进【随身】；
  6. ``trunk__add_possession`` 获得路径同样转 holder；
  7. 再 acquire 幂等（applied=False、归属与坐标不抖）；
  8. owner_kind 非法 / holder 缺 owner_id → ValueError、不落库。

运行：``python -X utf8 -B tests/test_item_owner.py``
只依赖 StateStore（造状态）+ coc.entity_model / coc.event_apply / coc.trunk_tools /
engine.narrative.fact_sheet / engine.neighborhood；不碰 LLM、不读写 saves / logs。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.state_store import StateStore  # noqa: E402
from engine.narrative.fact_sheet import (  # noqa: E402
    build_fact_sheet, scene_item_names)
from engine.neighborhood import build_neighborhood  # noqa: E402
from coc import entity_model, inventory, trunk_tools  # noqa: E402
from coc.event_apply import apply_event  # noqa: E402

PASS = 0
FAIL = 0
FAILED = []

HEAD_SCENE = "【场景】"
HEAD_PRESENT = "【在场】"
HEAD_OWNED = "【随身】"


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def section(text, head):
    """取 P1 某段正文（不带段头）；段不存在 → ""。"""
    for line in str(text or "").splitlines():
        if line.startswith(head):
            return line[len(head):]
    return ""


def names(text, head):
    """段正文按「、」切名（空段 → []）。"""
    body = section(text, head)
    return [x for x in body.split("、") if x]


def scene_row(text):
    """事实清单里的「场景物品」行（无该行 → ""）。"""
    for line in str(text or "").splitlines():
        if line.startswith("场景物品："):
            return line
    return ""


def poss_line(text):
    """事实清单里的随身行（旧头「物品：」/新头「随身：」，无该行 → ""）。"""
    for line in str(text or "").splitlines():
        if line.startswith(("物品：", "随身：")):
            return line
    return ""


def make_state():
    """最小 COC 状态：clock + 场景（书房）+ PC + 放在场景里的 item（黄铜钥匙）。

    场景同时登记 scene_graph（P1 与事实清单同源）与 clock.now.place。
    """
    state = StateStore()
    state.register_type("clock", 1, "测试用 clock")
    pc_id = state.create_entity(
        "pc", {"core": {"name": "调查员", "hp": 10, "hp_max": 10,
                        "possessions": []}})
    scene_id = state.create_entity("place", {"core": {"name": "书房"}})
    item_id = state.create_entity("item", {"core": {"name": "黄铜钥匙"}})
    entity_model.set_placement(state, item_id, scene_id=scene_id)
    state.register_type("scene_graph")
    state.set_data("scene_graph", "graph", {
        "placement": scene_id, "placement_name": "书房",
        "places": {scene_id: {"id": scene_id, "name": "书房", "parent_id": ""}},
    })
    state.set_data("clock", "now", {
        "place": "书房", "year": 1925, "month": 3, "day": 4,
        "hour": 21, "minute": 30,
    })
    return state, pc_id, scene_id, item_id


def raw_placement(state, entity_id):
    """实体 data.placement 原始落库 dict（读存档，不经 normalize）。"""
    ent = state.get_entity(entity_id) or {}
    return (ent.get("data") or {}).get("placement") or {}


def owns(state, pc_id, item_id):
    pc = state.get_entity(pc_id) or {}
    poss = ((pc.get("data") or {}).get("core") or {}).get("possessions") or []
    return item_id in poss


def acquire(state, name, **extra):
    event = {"type": "acquire_item", "item_name": name}
    event.update(extra)
    return apply_event(state, event, round_no=1)


# ============================================================
# 1. acquire → holder 唯一所属 + 投影互斥
# ============================================================
def test_acquire_owner_holder():
    print("\n[1] acquire：owner_kind=holder、scene_id 空、possessions 有、投影互斥")
    state, pc_id, scene_id, item_id = make_state()

    check("获得前：item 在场景物品投影里",
          scene_item_names(state) == ["黄铜钥匙"],
          f"scene_item_names={scene_item_names(state)}")
    check("获得前：P1【在场】含「黄铜钥匙」",
          "黄铜钥匙" in names(build_neighborhood(state), HEAD_PRESENT),
          str(section(build_neighborhood(state), HEAD_PRESENT)))
    check("获得前：落库 placement 无 owner 键（旧档形态）",
          "owner_kind" not in raw_placement(state, item_id),
          f"raw={raw_placement(state, item_id)}")

    result = acquire(state, "黄铜钥匙")
    check("acquire：ok=True", result["ok"] is True, str(result))
    check("acquire：applied=True", result["applied"] is True, str(result))

    placement = entity_model.get_placement(state, item_id) or {}
    check("acquire 后：owner_kind=holder",
          placement.get("owner_kind") == "holder", f"placement={placement}")
    check("acquire 后：owner_id=pc 实体 id",
          placement.get("owner_id") == pc_id, f"placement={placement}")
    check("acquire 后：scene_id 为空",
          str(placement.get("scene_id") or "") == "", f"placement={placement}")
    check("acquire 后：落库 placement 带 owner_kind=holder",
          raw_placement(state, item_id).get("owner_kind") == "holder",
          f"raw={raw_placement(state, item_id)}")
    check("acquire 后：possessions 有该 item", owns(state, pc_id, item_id),
          f"possessions={((state.get_entity(pc_id) or {}).get('data') or {}).get('core', {}).get('possessions')}")
    check("acquire 后：随身投影含「黄铜钥匙」",
          "黄铜钥匙" in inventory.names(state, state.get_entity(pc_id)),
          f"names={inventory.names(state, state.get_entity(pc_id))}")

    sheet = build_fact_sheet(state)
    check("acquire 后：场景物品投影为空", scene_item_names(state) == [],
          f"scene_item_names={scene_item_names(state)}")
    check("acquire 后：事实清单无「场景物品：黄铜钥匙」",
          "黄铜钥匙" not in scene_row(sheet), f"row={scene_row(sheet)!r}")
    check("acquire 后：事实清单随身行仍列「黄铜钥匙」",
          "黄铜钥匙" in poss_line(sheet), f"row={poss_line(sheet)!r}")

    p1 = build_neighborhood(state)
    check("acquire 后：P1【在场】不列「黄铜钥匙」",
          "黄铜钥匙" not in names(p1, HEAD_PRESENT), str(section(p1, HEAD_PRESENT)))
    check("acquire 后：P1【随身】列「黄铜钥匙」",
          "黄铜钥匙" in names(p1, HEAD_OWNED), str(section(p1, HEAD_OWNED)))


# ============================================================
# 2. 旧调用不变
# ============================================================
def test_legacy_call_unchanged():
    print("\n[2] 旧 set_placement 调用（不传 owner_*）：落库键/语义逐字不变")
    state, pc_id, scene_id, item_id = make_state()
    keys_before = set(raw_placement(state, item_id))
    check("旧调用前：落库键 = 旧五键",
          keys_before == {"importance", "scene_id", "parent_id", "coord",
                          "identity_key"},
          str(keys_before))

    out = entity_model.set_placement(state, item_id, importance="major")
    raw = raw_placement(state, item_id)
    check("旧调用（改重要度）：返回物仍只有旧五键",
          set(out) == keys_before, str(set(out)))
    check("旧调用（改重要度）：落库仍只有旧五键（不新增 owner 键）",
          set(raw) == keys_before, str(set(raw)))
    check("旧调用（改重要度）：scene_id 不变",
          raw.get("scene_id") == scene_id, f"raw={raw}")
    check("旧调用（改重要度）：importance=major",
          raw.get("importance") == "major", f"raw={raw}")
    check("旧调用：读面仍是旧形态（无 owner_kind 键）",
          "owner_kind" not in (entity_model.get_placement(state, item_id) or {}),
          str(entity_model.get_placement(state, item_id)))
    check("旧调用后：item 仍是场景物品", scene_item_names(state) == ["黄铜钥匙"],
          f"scene_item_names={scene_item_names(state)}")

    entity_model.set_placement(state, item_id, slot="桌上")
    raw = raw_placement(state, item_id)
    check("旧调用（改 slot）：落库仍只有旧五键",
          set(raw) == keys_before, str(set(raw)))
    check("旧调用（改 slot）：coord=场景/桌上",
          raw.get("coord") == f"{scene_id}/桌上", f"raw={raw}")


# ============================================================
# 3. holder 显式带 scene_id：scene 不作归属
# ============================================================
def test_holder_ignores_scene():
    print("\n[3] owner_kind=holder 时 scene_id 不作归属（显式传场景也清空）")
    state, pc_id, scene_id, item_id = make_state()
    out = entity_model.set_placement(state, item_id, scene_id=scene_id,
                                     owner_kind="holder", owner_id=pc_id)
    check("holder：返回 scene_id 空", str(out.get("scene_id") or "") == "",
          f"out={out}")
    check("holder：落库 scene_id 空",
          str(raw_placement(state, item_id).get("scene_id") or "") == "",
          f"raw={raw_placement(state, item_id)}")
    check("holder：落库 owner_kind=holder / owner_id=pc",
          (raw_placement(state, item_id).get("owner_kind") == "holder"
           and raw_placement(state, item_id).get("owner_id") == pc_id),
          f"raw={raw_placement(state, item_id)}")
    check("holder：不再是场景物品", scene_item_names(state) == [],
          f"scene_item_names={scene_item_names(state)}")

    # 合并语义：归属给了之后，旧式调用（不传 owner_*）不得把归属抹掉。
    entity_model.set_placement(state, item_id, importance="major")
    raw = raw_placement(state, item_id)
    check("holder 后旧式调用（改重要度）：owner 保留",
          raw.get("owner_kind") == "holder" and raw.get("owner_id") == pc_id,
          f"raw={raw}")
    check("holder 后旧式调用：scene 仍空 / importance=major",
          (str(raw.get("scene_id") or "") == ""
           and raw.get("importance") == "major"), f"raw={raw}")


# ============================================================
# 4. 非法归属：拒且不落库
# ============================================================
def test_invalid_owner_rejected():
    print("\n[4] owner_kind 非法 / holder 缺 owner_id → ValueError、不落库")
    state, pc_id, scene_id, item_id = make_state()
    before = dict(raw_placement(state, item_id))

    raised = ""
    try:
        entity_model.set_placement(state, item_id, owner_kind="bag",
                                   owner_id=pc_id)
    except ValueError as exc:
        raised = str(exc)
    check("owner_kind 非法：抛 ValueError", bool(raised), f"raised={raised!r}")
    check("owner_kind 非法：落库未变",
          raw_placement(state, item_id) == before,
          f"raw={raw_placement(state, item_id)}")

    raised = ""
    try:
        entity_model.set_placement(state, item_id, owner_kind="holder")
    except ValueError as exc:
        raised = str(exc)
    check("holder 缺 owner_id：抛 ValueError", bool(raised), f"raised={raised!r}")
    check("holder 缺 owner_id：落库未变",
          raw_placement(state, item_id) == before,
          f"raw={raw_placement(state, item_id)}")


# ============================================================
# 5. 再 acquire 幂等
# ============================================================
def test_reacquire_idempotent():
    print("\n[5] 再 acquire 幂等：applied=False、归属/坐标不抖")
    state, pc_id, scene_id, item_id = make_state()
    acquire(state, "黄铜钥匙")
    first = dict(entity_model.get_placement(state, item_id) or {})
    names_first = list(inventory.names(state, state.get_entity(pc_id)))

    result = acquire(state, "黄铜钥匙")
    check("再 acquire：ok=True", result["ok"] is True, str(result))
    check("再 acquire：applied=False", result["applied"] is False, str(result))
    check("再 acquire：reason=no_state_change",
          result["reason"] == "no_state_change", str(result))
    check("再 acquire：物品栏不重复",
          inventory.names(state, state.get_entity(pc_id)) == names_first,
          f"before={names_first} after={inventory.names(state, state.get_entity(pc_id))}")
    check("再 acquire：归属/坐标不抖",
          (entity_model.get_placement(state, item_id) or {}) == first,
          f"before={first} after={entity_model.get_placement(state, item_id)}")


# ============================================================
# 6. trunk__add_possession 获得路径
# ============================================================
class _FakeGateway:
    def __init__(self):
        self.tools = {}

    def register_tool(self, name, description, schema, fn, source=None):
        self.tools[name] = fn


def test_trunk_add_possession_owner():
    print("\n[6] trunk__add_possession：获得同样转 holder（入栏 + 归属同事务）")
    state, pc_id, scene_id, item_id = make_state()
    gateway = _FakeGateway()
    trunk_tools.register_trunk_tools(gateway, state, None)
    add = gateway.tools["trunk__add_possession"]

    result = add({"name": "黄铜钥匙"})
    check("trunk add：返回无 error", "error" not in result, str(result))
    placement = entity_model.get_placement(state, item_id) or {}
    check("trunk add：owner_kind=holder",
          placement.get("owner_kind") == "holder", f"placement={placement}")
    check("trunk add：owner_id=pc 实体 id",
          placement.get("owner_id") == pc_id, f"placement={placement}")
    check("trunk add：scene_id 空",
          str(placement.get("scene_id") or "") == "", f"placement={placement}")
    check("trunk add：possessions 有该 item", owns(state, pc_id, item_id),
          f"possessions={((state.get_entity(pc_id) or {}).get('data') or {}).get('core', {}).get('possessions')}")
    check("trunk add：场景物品投影为空", scene_item_names(state) == [],
          f"scene_item_names={scene_item_names(state)}")

    result2 = add({"name": "黄铜钥匙"})
    check("trunk add 再调用：幂等 existing=True",
          result2.get("existing") is True and "error" not in result2,
          str(result2))
    check("trunk add 再调用：归属/坐标不抖",
          (entity_model.get_placement(state, item_id) or {}) == placement,
          f"after={entity_model.get_placement(state, item_id)}")


def main():
    print("=" * 60)
    print("item 唯一所属 · tests/test_item_owner.py")
    print("=" * 60)
    test_acquire_owner_holder()
    test_legacy_call_unchanged()
    test_holder_ignores_scene()
    test_invalid_owner_rejected()
    test_reacquire_idempotent()
    test_trunk_add_possession_owner()
    print("\n" + "-" * 60)
    print(f"TOTAL {PASS + FAIL}  PASS {PASS}  FAIL {FAIL}")
    if FAILED:
        print("FAILED: " + ", ".join(FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
