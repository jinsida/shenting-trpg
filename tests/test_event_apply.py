# -*- coding: utf-8 -*-
"""M1.3 测试用 apply_event 测试（2026-12-13）

覆盖约定 §一.2：
  1. change_hp：正增量 / 负增量 / 上 clamp / 下 clamp / delta=0 no-op；
  2. item_appeared：建 item 实体 / 归场景（event.place 优先）/ 不进 possessions /
     无场景拒（no_current_scene，零写入）/ 无效 place 拒（invalid_place）/
     clock 兜底 / 同名复用不搬坐标；
  3. acquire_item：已登记物品入栏 / 同事件重复 / 同物品不同事件 /
     未登记 → item_not_registered 零写入 / 不覆盖已登记 brief /
     获得即转 holder 归属（scene 坐标按唯一所属清空）；
  4. 物品名长度帽：41 字拒（name_too_long，零写入）/ 40 字边界接受；
  5. check_request：不写状态；
  6. 幂等：显式 event_id 原样、重复即 applied=False；无 id 每次新事件（uuid4，
     不再是 type+payload+round 的 sha256），同事件同轮两次都应用；
  7. 事务失败回滚：appeared 半写（实体已建、写坐标抛错）整体回退，可重试；
     acquire 入栏抛错同样整体回退；
  8. 不 import main / KP（AST 源码 + 运行时 sys.modules 双查）；
  9. 返回形态固定四键、不产叙事；
 10. rules 注入：change_hp 只调 rules.set_hp(pc, new)（参数/次数正确；同值不调）；
     rules 抛错 → 事务回滚 ok=False；无 rules 保留旧直写（source=event_apply:<id>）；
 11. enqueue=True（2026-12-13）：状态与 outbox 同一事务（同成 / 入队失败连带状态
     回滚 / 同 id 不重复入队 / 默认 False 旧行为 / 无状态事务路径不入队）。

运行：``python -B tests/test_event_apply.py``
只依赖 engine.state_store / engine.event_schema / coc.event_apply / coc.inventory /
coc.item_entities / coc.entity_model / coc.entity_scan / coc.event_outbox；
不装配引擎、不联网、不写存档/日志、不碰端口。
"""
from __future__ import annotations

import ast
import inspect
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_MODULES_BEFORE_IMPORT = set(sys.modules)

import coc.event_apply as event_apply  # noqa: E402
import coc.event_outbox as event_outbox  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import inventory  # noqa: E402
from coc.event_apply import (  # noqa: E402
    SUPPORTED_EVENT_TYPES,
    apply_event,
    event_id_for,
)
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "coc" / "event_apply.py"
RESULT_KEYS = {"ok", "applied", "reason", "event_id"}
FORBIDDEN_ROOTS = {"main"}
FORBIDDEN_PREFIXES = ("coc.kp", "kp_")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def brief(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)[:240]
    except (TypeError, ValueError):
        return str(value)[:240]


def seeded(hp: int = 10, hp_max: int = 12) -> tuple[StateStore, str]:
    store = StateStore()
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max}},
        source="test")
    return store, pc


def with_scene(store: StateStore, name: str = "旧宅") -> str:
    """建一个 place 实体并把当前场景指针指过去（生产侧唯一写入面）。"""
    pid = store.create_entity("place", {"core": {"name": name}}, source="test")
    entity_scan.set_scene_active(store, pid, 0)
    return pid


def hp_of(store: StateStore, pc: str) -> int:
    return store.get_entity(pc)["data"]["core"]["hp"]


def possessions(store: StateStore, pc: str) -> list[str]:
    return inventory.ids(store.get_entity(pc))


def item_entities(store: StateStore) -> list[dict]:
    return [ent for ent in store.list_entities(only_world=False)
            if ent.get("type") == "item"]


def placement_of(store: StateStore, eid: str) -> dict:
    return entity_model.get_placement(store, eid) or {}


class FakeRules:
    """假规则引擎：只实现 HP 写者接口 set_hp，记录每次 (pc_id, new)。"""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.calls: list[tuple[str, int]] = []

    def set_hp(self, pc_entity: dict, new_hp: int) -> None:
        self.calls.append((pc_entity["id"], int(new_hp)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"hp": int(new_hp)}},
                                 source="fake_rules")


class RaisingRules:
    """假规则引擎：记录调用后抛错（验证 owner 抛错 → apply 事务回滚）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def set_hp(self, pc_entity: dict, new_hp: int) -> None:
        self.calls.append((pc_entity["id"], int(new_hp)))
        raise RuntimeError("rules boom")


def last_update_source(store: StateStore) -> str:
    """最后一条 update_entity 审计的 source（判断写者归属用）。"""
    entries = [a for a in store.audit_tail(limit=100)
               if a.get("op") == "update_entity"]
    return str(entries[-1].get("source", "")) if entries else ""


# ----------------------------------------------------------
# 1. change_hp：正 / 负 / 上下 clamp
# ----------------------------------------------------------
def test_change_hp() -> None:
    print("-- change_hp --")
    store, pc = seeded(hp=10, hp_max=12)

    down = apply_event(store, {"type": "change_hp", "delta": -3}, round_no=1)
    check("change_hp：返回固定四键", set(down) == RESULT_KEYS, repr(down))
    check("change_hp：负增量 ok/applied 且 HP 10→7",
          down["ok"] is True and down["applied"] is True and hp_of(store, pc) == 7,
          brief(down) + f" hp={hp_of(store, pc)}")

    up = apply_event(store, {"type": "change_hp", "delta": 2}, round_no=2)
    check("change_hp：正增量 HP 7→9",
          up["ok"] is True and up["applied"] is True and hp_of(store, pc) == 9,
          brief(up) + f" hp={hp_of(store, pc)}")

    capped = apply_event(store, {"type": "change_hp", "delta": 10}, round_no=3)
    check("change_hp：上 clamp 到 hp_max(12)",
          capped["ok"] is True and hp_of(store, pc) == 12,
          brief(capped) + f" hp={hp_of(store, pc)}")

    at_max = apply_event(store, {"type": "change_hp", "delta": 1}, round_no=30)
    check("change_hp：到 hp_max 后正增量 applied=False（new==cur 不 update）",
          at_max["ok"] is True and at_max["applied"] is False
          and at_max["reason"] == "no_state_change"
          and hp_of(store, pc) == 12,
          brief(at_max) + f" hp={hp_of(store, pc)}")

    floored = apply_event(store, {"type": "change_hp", "delta": -30}, round_no=4)
    check("change_hp：下 clamp 到 0",
          floored["ok"] is True and hp_of(store, pc) == 0,
          brief(floored) + f" hp={hp_of(store, pc)}")

    # delta=0：工具接受为同值写入；apply 对齐为 no-op（零写入、无幂等标记）。
    before = store.snapshot()
    zero = apply_event(store, {"type": "change_hp", "delta": 0}, round_no=5)
    check("change_hp：delta=0 返回 ok=True/applied=False（no_state_change）",
          zero["ok"] is True and zero["applied"] is False
          and zero["reason"] == "no_state_change",
          brief(zero))
    check("change_hp：delta=0 零写入（快照逐字不变、无幂等标记）",
          store.snapshot() == before
          and store.get_data(event_apply.APPLIED_TYPE,
                             zero["event_id"], None) is None,
          brief(zero))


# ----------------------------------------------------------
# 2. item_appeared：建实体 / 归场景 / 不进 possessions / 无场景拒 / 不改其他 state
# ----------------------------------------------------------
def test_item_appeared() -> None:
    print("-- item_appeared --")
    store, pc = seeded()
    scene_id = with_scene(store)
    pc_before = store.get_entity(pc)
    clock_before = store.get_data("clock", "now", None)
    types_before = set(store.list_types())

    event = {"type": "item_appeared", "item_name": "手电筒",
             "brief": "铜壳手电，镜片有道裂纹",
             "event_id": "evt-appeared-手电筒-1"}
    first = apply_event(store, event, round_no=1)
    ent = store.find_entity_by_name("手电筒") or {}
    core = ((ent.get("data") or {}).get("core") or {})
    check("item_appeared：ok/applied=True 且建 item 实体",
          first["ok"] is True and first["applied"] is True
          and ent.get("type") == "item",
          brief(first) + f" ent={brief(ent)}")
    check("item_appeared：可选 brief 落到实体 core.brief",
          core.get("brief") == "铜壳手电，镜片有道裂纹", brief(core))

    place = placement_of(store, ent.get("id", ""))
    check("item_appeared：归当前场景（placement.scene_id + coord = 场景 id）",
          place.get("scene_id") == scene_id and place.get("coord") == scene_id,
          brief(place))
    check("item_appeared：不进 possessions",
          possessions(store, pc) == [], repr(possessions(store, pc)))
    check("item_appeared：不改 PC 实体（hp/名称/物品栏逐字不变）",
          store.get_entity(pc) == pc_before, brief(store.get_entity(pc)))
    check("item_appeared：不写 clock.now（不改其他 state）",
          store.get_data("clock", "now", None) == clock_before,
          brief(store.get_data("clock", "now", None)))
    check("item_appeared：只新增幂等标记类型，不新增其他类型/typed_data",
          set(store.list_types()) - types_before == {event_apply.APPLIED_TYPE},
          f"new_types={sorted(set(store.list_types()) - types_before)}")

    snapshot = store.snapshot()
    again = apply_event(store, dict(event), round_no=1)
    check("item_appeared：同一显式 event_id 重复 applied=False 且状态不变",
          again["ok"] is True and again["applied"] is False
          and again["reason"] == "duplicate_event_id"
          and again["event_id"] == event["event_id"]
          and store.snapshot() == snapshot,
          brief(again))

    # 同名不同轮：复用实体（不重复建），坐标已写 → 不再写，无新增。
    same_name = apply_event(
        store, {"type": "item_appeared", "item_name": "手电筒"}, round_no=2)
    check("item_appeared：同名不重复建实体（复用同一 id）",
          same_name["ok"] is True and same_name["applied"] is False
          and len(item_entities(store)) == 1
          and item_entities(store)[0]["id"] == ent.get("id"),
          brief(same_name) + f" items={[e['id'] for e in item_entities(store)]}")

    # 已有坐标不被后来事件搬动（换场景后再 appeared 同名物品）。
    new_scene = with_scene(store, "码头")
    moved = apply_event(
        store, {"type": "item_appeared", "item_name": "手电筒"}, round_no=3)
    check("item_appeared：已有坐标不覆盖（仍停在原场景）",
          moved["ok"] is True
          and placement_of(store, ent.get("id", "")).get("scene_id") == scene_id,
          brief(moved) + brief(placement_of(store, ent.get("id", ""))))

    # 无当前场景：拒绝，零写入（不建实体、不猜坐标、不落幂等标记）。
    bare = StateStore()
    bare_before = bare.snapshot()
    no_scene = apply_event(
        bare, {"type": "item_appeared", "item_name": "旧铜钥匙"}, round_no=1)
    check("item_appeared：无当前场景 → ok=False / reason=no_current_scene",
          no_scene["ok"] is False and no_scene["applied"] is False
          and no_scene["reason"] == "no_current_scene",
          brief(no_scene))
    check("item_appeared：无当前场景零写入（不建实体 / 无幂等标记 / 快照不变）",
          bare.find_entity_by_name("旧铜钥匙") is None
          and event_apply.APPLIED_TYPE not in set(bare.list_types())
          and bare.snapshot() == bare_before,
          brief(no_scene))

    # 无 PC：世界事件不要求 PC。
    no_pc = StateStore()
    pid = no_pc.create_entity("place", {"core": {"name": "灯塔"}}, source="test")
    entity_scan.set_scene_active(no_pc, pid, 0)
    without_pc = apply_event(
        no_pc, {"type": "item_appeared", "item_name": "油灯"}, round_no=1)
    check("item_appeared：无 PC 也接受（世界事件）",
          without_pc["ok"] is True and without_pc["applied"] is True,
          brief(without_pc))

    # 场景指针缺失：clock.now.place 只读兜底。
    clocked = StateStore()
    clocked.register_type("clock", 1, "test clock")
    place_id = clocked.create_entity(
        "place", {"core": {"name": "地窖"}}, source="test")
    clocked.set_data("clock", "now", {"place": "地窖"}, source="test")
    via_clock = apply_event(
        clocked, {"type": "item_appeared", "item_name": "煤油灯"}, round_no=1)
    clocked_ent = clocked.find_entity_by_name("煤油灯") or {}
    check("item_appeared：无场景指针时按 clock.now.place 兜底归场景",
          via_clock["ok"] is True
          and placement_of(clocked, clocked_ent.get("id", "")).get("scene_id")
          == place_id,
          brief(via_clock) + brief(placement_of(clocked,
                                                clocked_ent.get("id", ""))))


# ----------------------------------------------------------
# 2b. item_appeared 场景绑定：event.place 优先 / 无效 place 拒
# ----------------------------------------------------------
def test_item_scene_binding() -> None:
    print("-- item_appeared 场景绑定 --")
    store, _pc = seeded()
    active = with_scene(store, "门厅")
    # 另建一处地点（当前场景指针仍是门厅）。
    attic = store.create_entity("place", {"core": {"name": "阁楼"}}, source="test")

    # event.place 优先于当前场景：物品落到阁楼，不是门厅。
    by_place = apply_event(
        store, {"type": "item_appeared", "item_name": "煤油灯", "place": "阁楼"},
        round_no=1)
    lamp = store.find_entity_by_name("煤油灯") or {}
    check("item_appeared：event.place 优先于当前场景指针（落阁楼而非门厅）",
          by_place["ok"] is True and by_place["applied"] is True and attic != active
          and placement_of(store, lamp.get("id", "")).get("scene_id") == attic,
          brief(by_place) + brief(placement_of(store, lamp.get("id", ""))))

    # event.place 也可以是 place 实体 id（不只名字）。
    by_id = apply_event(
        store, {"type": "item_appeared", "item_name": "烛台", "place": active},
        round_no=2)
    candle = store.find_entity_by_name("烛台") or {}
    check("item_appeared：event.place 接受 place 实体 id",
          by_id["ok"] is True and by_id["applied"] is True
          and placement_of(store, candle.get("id", "")).get("scene_id") == active,
          brief(by_id) + brief(placement_of(store, candle.get("id", ""))))

    # 无场景指针 / 无 clock：event.place 单独成立，按它落点。
    bare = StateStore()
    hall = bare.create_entity("place", {"core": {"name": "偏厅"}}, source="test")
    solo = apply_event(
        bare, {"type": "item_appeared", "item_name": "油壶", "place": "偏厅"},
        round_no=1)
    flask = bare.find_entity_by_name("油壶") or {}
    check("item_appeared：无当前场景 + 有 event.place → 按指定 place 建实体并归场景",
          solo["ok"] is True and solo["applied"] is True
          and placement_of(bare, flask.get("id", "")).get("scene_id") == hall,
          brief(solo) + brief(placement_of(bare, flask.get("id", ""))))

    # 无效 place（查无此地）→ 拒绝且零写入，不退回当前场景。
    before = store.snapshot()
    ghost = apply_event(
        store,
        {"type": "item_appeared", "item_name": "银匙", "place": "不存在的房间"},
        round_no=3)
    check("item_appeared：无效 place（查无此地）→ ok=False / invalid_place",
          ghost["ok"] is False and ghost["applied"] is False
          and ghost["reason"].startswith("invalid_place"),
          brief(ghost))
    check("item_appeared：无效 place 零写入（不建实体 / 不退回当前场景 / 快照不变）",
          store.find_entity_by_name("银匙") is None
          and store.snapshot() == before,
          brief(ghost))

    # 无效 place（同名实体不是 place）→ 同样拒绝。
    store.create_entity("npc", {"core": {"name": "管家"}}, source="test")
    before_npc = store.snapshot()
    npc_place = apply_event(
        store, {"type": "item_appeared", "item_name": "怀炉", "place": "管家"},
        round_no=4)
    check("item_appeared：无效 place（同名非 place 实体）→ 拒绝且零写入",
          npc_place["ok"] is False
          and npc_place["reason"].startswith("invalid_place")
          and store.find_entity_by_name("怀炉") is None
          and store.snapshot() == before_npc,
          brief(npc_place))


# ----------------------------------------------------------
# 3. acquire_item：只收已登记物品
# ----------------------------------------------------------
def test_acquire_item() -> None:
    print("-- acquire_item --")
    store, pc = seeded()
    with_scene(store)

    # 先让物品在世界里出现（未登记物品不允许直接获得）。
    appeared = apply_event(
        store, {"type": "item_appeared", "item_name": "手电筒",
                "brief": "铜壳手电"}, round_no=1)
    ent = store.find_entity_by_name("手电筒") or {}
    item_id = ent.get("id", "")
    scene_before = placement_of(store, item_id)
    check("前置：item_appeared 登记成功且未入栏",
          appeared["applied"] is True and possessions(store, pc) == [],
          brief(appeared))

    event = {"type": "acquire_item", "item_name": "手电筒",
             "event_id": "evt-acquire-手电筒-1"}
    first = apply_event(store, event, round_no=2)
    check("acquire_item：已登记物品入栏（ok/applied，possessions +1）",
          first["ok"] is True and first["applied"] is True
          and possessions(store, pc) == [item_id],
          brief(first) + f" poss={possessions(store, pc)}")
    check("acquire_item：复用已登记实体（不新建 item）",
          len(item_entities(store)) == 1
          and item_entities(store)[0]["id"] == item_id,
          f"items={[e['id'] for e in item_entities(store)]}")
    check("acquire_item：不覆盖已登记 brief（仍是 appeared 的 brief）",
          ((store.get_entity(item_id).get("data") or {}).get("core") or {})
          .get("brief") == "铜壳手电",
          brief(store.get_entity(item_id)))
    # appeared 当时归过的场景不再是归属（持有是「随身」，不是「在场」）。
    held = placement_of(store, item_id)
    check("acquire_item：转 holder 归属，场景坐标按唯一所属清空",
          bool(scene_before.get("scene_id"))          # 前置：appeared 时确在场景里
          and held.get("owner_kind") == "holder"
          and held.get("owner_id") == pc
          and held.get("scene_id") == ""
          and held.get("parent_id") == ""
          and held.get("coord") == "",
          f"before={brief(scene_before)} after={brief(held)}")

    snapshot = store.snapshot()
    again = apply_event(store, event, round_no=2)
    check("acquire_item：同一显式 event_id 重复 applied=False 且状态不变",
          again["ok"] is True and again["applied"] is False
          and again["reason"] == "duplicate_event_id"
          and again["event_id"] == first["event_id"]
          and store.snapshot() == snapshot,
          brief(again))

    # 不同显式 event_id → 新事件，但物品已入栏 → 无新增（ensure_owned 幂等）。
    other_event = dict(event, event_id="evt-acquire-手电筒-2")
    other_id = apply_event(store, other_event, round_no=3)
    check("acquire_item：同物品不同显式 event_id 不重复入栏",
          other_id["ok"] is True and other_id["applied"] is False
          and other_id["reason"] == "no_state_change"
          and other_id["event_id"] == "evt-acquire-手电筒-2"
          and len(possessions(store, pc)) == 1,
          brief(other_id) + f" poss={possessions(store, pc)}")


# ----------------------------------------------------------
# 4. acquire_item：未登记物品拒收（零写入）
# ----------------------------------------------------------
def test_acquire_not_registered() -> None:
    print("-- acquire_item 未登记 --")
    store, pc = seeded()
    with_scene(store)
    before = store.snapshot()

    rejected = apply_event(
        store, {"type": "acquire_item", "item_name": "绳索"}, round_no=1)
    check("acquire_item：未登记 → ok=False/applied=False/item_not_registered",
          rejected["ok"] is False and rejected["applied"] is False
          and rejected["reason"] == "item_not_registered",
          brief(rejected))
    check("acquire_item：未登记零写入（快照逐字不变）",
          store.snapshot() == before, brief(rejected))
    check("acquire_item：未登记不建实体、不入栏",
          store.find_entity_by_name("绳索") is None
          and possessions(store, pc) == [],
          repr(possessions(store, pc)))

    # 同名但类型不是 item（npc）也不算已登记。
    store.create_entity("npc", {"core": {"name": "绳索"}}, source="test")
    before_npc = store.snapshot()
    npc_named = apply_event(
        store, {"type": "acquire_item", "item_name": "绳索"}, round_no=2)
    check("acquire_item：同名非 item 实体（npc）仍按未登记拒",
          npc_named["ok"] is False
          and npc_named["reason"] == "item_not_registered"
          and store.snapshot() == before_npc,
          brief(npc_named))

    # 无 PC 的 acquire：拒绝且零写入（PC 事件）。
    no_pc_store = StateStore()
    no_pc_store.create_entity(
        "item", {"core": {"name": "绳索", "brief": ""}}, source="test")
    empty_before = no_pc_store.snapshot()
    no_pc = apply_event(
        no_pc_store, {"type": "acquire_item", "item_name": "绳索"}, round_no=1)
    check("acquire_item：无 PC → no_pc，零写入",
          no_pc["ok"] is False and no_pc["reason"] == "no_pc"
          and no_pc_store.snapshot() == empty_before,
          brief(no_pc))


# ----------------------------------------------------------
# 5. 物品名长度帽：41 字拒 / 40 字边界
# ----------------------------------------------------------
def test_name_too_long() -> None:
    print("-- 物品名长度帽 --")
    store, pc = seeded()
    with_scene(store)
    before = store.snapshot()
    too_long = "长" * 41

    rejected = apply_event(
        store, {"type": "acquire_item", "item_name": too_long}, round_no=1)
    check("acquire_item：41 字未登记 → 先按 name_too_long 拒（帽先于登记）",
          rejected["ok"] is False and rejected["applied"] is False
          and rejected["reason"] == "name_too_long",
          brief(rejected))
    check("acquire_item：41 字零写入（快照逐字不变）",
          store.snapshot() == before, brief(rejected))
    check("acquire_item：41 字未建物品实体、未入栏",
          store.find_entity_by_name(too_long) is None
          and possessions(store, pc) == [],
          brief(possessions(store, pc)))

    name40 = "长" * 40
    apply_event(store, {"type": "item_appeared", "item_name": name40},
                round_no=2)
    ok40 = apply_event(
        store, {"type": "acquire_item", "item_name": name40}, round_no=3)
    check("acquire_item：40 字边界（已登记）接受并入栏",
          ok40["ok"] is True and ok40["applied"] is True
          and store.find_entity_by_name(name40) is not None
          and len(possessions(store, pc)) == 1,
          brief(ok40) + f" poss={possessions(store, pc)}")


# ----------------------------------------------------------
# 6. check_request：不写状态
# ----------------------------------------------------------
def test_check_request() -> None:
    print("-- check_request --")
    store, _pc = seeded()
    before = store.snapshot()

    result = apply_event(
        store, {"type": "check_request", "skill": "侦查", "difficulty": "困难"},
        round_no=3)
    check("check_request：ok=True / applied=False",
          result["ok"] is True and result["applied"] is False
          and result["reason"] == "check_request",
          brief(result))
    check("check_request：快照逐字不变（不写状态/审计）",
          store.snapshot() == before, brief(result))

    bare = apply_event(store, {"type": "check_request", "skill": "聆听"},
                       round_no=4)
    check("check_request：difficulty 可省略且仍不写",
          bare["ok"] is True and bare["applied"] is False
          and store.snapshot() == before,
          brief(bare))


# ----------------------------------------------------------
# 7. event_id：显式 id 原样 + 无 id uuid4 唯一（不按 sha256 去重）
# ----------------------------------------------------------
def test_event_id() -> None:
    print("-- event_id / 幂等 --")
    base = {"type": "change_hp", "delta": -2}
    explicit = dict(base, event_id="evt-hp-1")
    check("event_id：显式 id 原样返回（不同轮 / 不同 payload 也不变）",
          event_id_for(explicit, 5) == "evt-hp-1"
          and event_id_for(dict(explicit, delta=-99), 6) == "evt-hp-1",
          event_id_for(explicit, 5))

    first_no_id = event_id_for(dict(base), 5)
    second_no_id = event_id_for(dict(base), 5)
    try:
        uuid_hex = uuid.UUID(hex=first_no_id).hex == first_no_id
    except ValueError:
        uuid_hex = False
    check("event_id：无显式 id → uuid4 hex（32 位，不再是 sha256 64 位）",
          len(first_no_id) == 32 and uuid_hex, first_no_id)
    check("event_id：同事件同轮两次无 id → id 不同（每次新事件）",
          first_no_id != second_no_id,
          f"{first_no_id} != {second_no_id}")
    check("event_id：显式 id 优先于 payload / 轮次",
          event_id_for({"type": "change_hp", "delta": -3,
                        "event_id": "evt-explicit"}, 5) == "evt-explicit"
          and event_id_for({"type": "change_hp", "delta": -4,
                            "event_id": "evt-explicit"}, 9) == "evt-explicit",
          event_id_for({"type": "change_hp", "delta": -3,
                        "event_id": "evt-explicit"}, 5))

    store, pc = seeded(hp=10)
    event = {"type": "change_hp", "delta": -4, "event_id": "evt-hp-dup-1"}
    first = apply_event(store, event, round_no=7)
    snapshot = store.snapshot()
    second = apply_event(store, dict(event), round_no=8)
    check("幂等：同一显式 event_id 第二次 duplicate，HP / 快照不变",
          first["applied"] is True and second["applied"] is False
          and second["reason"] == "duplicate_event_id"
          and hp_of(store, pc) == 6 and store.snapshot() == snapshot,
          brief(second) + f" hp={hp_of(store, pc)}")

    # 无显式 id：同事件同轮两次都生效（旧口径会按 payload 判重吞掉）。
    store2, pc2 = seeded(hp=10)
    plain = {"type": "change_hp", "delta": -4}
    one = apply_event(store2, dict(plain), round_no=7)
    two = apply_event(store2, dict(plain), round_no=7)
    check("无显式 id：同轮同 delta 两次都应用（HP 10→2，id 各不同）",
          one["applied"] is True and two["applied"] is True
          and one["event_id"] != two["event_id"] and hp_of(store2, pc2) == 2,
          brief(one) + brief(two) + f" hp={hp_of(store2, pc2)}")


# ----------------------------------------------------------
# 8. 事务失败回滚（item_appeared 半写 / acquire 入栏失败）
# ----------------------------------------------------------
def test_rollback() -> None:
    print("-- 事务回滚 --")
    store, pc = seeded()
    scene_id = with_scene(store)
    baseline = store.snapshot()
    original = event_apply.entity_model.set_placement

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    event_apply.entity_model.set_placement = boom
    appear_event = {"type": "item_appeared", "item_name": "定时炸弹",
                    "event_id": "evt-rollback-appear-1"}
    try:
        failed = apply_event(store, appear_event, round_no=1)
    finally:
        event_apply.entity_model.set_placement = original

    check("回滚：item_appeared ok=False 且 reason 带异常类型",
          failed["ok"] is False and failed["applied"] is False
          and "RuntimeError" in failed["reason"],
          brief(failed))
    check("回滚：半写实体已消失",
          store.find_entity_by_name("定时炸弹") is None,
          brief(store.find_entity_by_name("定时炸弹")))
    check("回滚：entities / id_counters 回到进入前",
          store.snapshot()["entities"] == baseline["entities"]
          and store.snapshot()["id_counters"] == baseline["id_counters"],
          brief(store.snapshot()["id_counters"]))
    check("回滚：幂等标记未落",
          store.get_data(event_apply.APPLIED_TYPE, failed["event_id"],
                         None) is None,
          brief(failed["event_id"]))
    check("回滚：审计以 transaction_rollback 收尾",
          store.audit_tail(limit=1)[-1]["op"] == "transaction_rollback",
          brief(store.audit_tail(limit=1)))

    # 事务标记已清 + 同一显式 event_id 可重试成功（坐标照常归场景）。
    retry = apply_event(store, dict(appear_event), round_no=1)
    retry_ent = store.find_entity_by_name("定时炸弹") or {}
    check("回滚：事务已清、同事件重试成功并归当前场景",
          retry["ok"] is True and retry["applied"] is True
          and placement_of(store, retry_ent.get("id", "")).get("scene_id")
          == scene_id,
          brief(retry) + brief(placement_of(store, retry_ent.get("id", ""))))

    # acquire：已登记物品，入栏抛错 → 整体回退（物品栏/快照不变），可重试。
    store2, pc2 = seeded()
    with_scene(store2)
    apply_event(store2, {"type": "item_appeared", "item_name": "绳索"},
                round_no=1)
    before_acquire = store2.snapshot()
    original_add = inventory.add

    def boom_add(*_args, **_kwargs):
        raise RuntimeError("boom")

    inventory.add = boom_add
    acquire_event = {"type": "acquire_item", "item_name": "绳索",
                     "event_id": "evt-rollback-acquire-1"}
    try:
        failed2 = apply_event(store2, acquire_event, round_no=2)
    finally:
        inventory.add = original_add

    check("回滚：acquire 入栏抛错 → ok=False 且 reason 带异常类型",
          failed2["ok"] is False and failed2["applied"] is False
          and "RuntimeError" in failed2["reason"],
          brief(failed2))
    check("回滚：acquire 失败后物品栏未变、实体/扩展数据回到进入前",
          possessions(store2, pc2) == []
          and store2.snapshot()["entities"] == before_acquire["entities"]
          and store2.snapshot()["typed_data"] == before_acquire["typed_data"]
          and store2.snapshot()["id_counters"] == before_acquire["id_counters"],
          repr(possessions(store2, pc2)))
    check("回滚：acquire 失败后幂等标记未落",
          store2.get_data(event_apply.APPLIED_TYPE, failed2["event_id"],
                          None) is None,
          brief(failed2["event_id"]))

    retry2 = apply_event(store2, dict(acquire_event), round_no=2)
    check("回滚：同一显式 event_id 的 acquire 重试成功入栏",
          retry2["ok"] is True and retry2["applied"] is True
          and len(possessions(store2, pc2)) == 1,
          brief(retry2) + f" poss={possessions(store2, pc2)}")


# ----------------------------------------------------------
# 9. rules 注入：HP 只经 rules.set_hp（唯一写者）
# ----------------------------------------------------------
def test_rules_owner() -> None:
    print("-- rules 注入（HP 归属）--")
    store, pc = seeded(hp=10, hp_max=12)
    rules = FakeRules(store)

    down = apply_event(store, {"type": "change_hp", "delta": -3},
                       round_no=1, rules=rules)
    check("rules：change_hp 调用 rules.set_hp(pc, 7)，HP 10→7",
          down["ok"] is True and down["applied"] is True
          and hp_of(store, pc) == 7 and rules.calls == [(pc, 7)],
          brief(down) + f" calls={rules.calls} hp={hp_of(store, pc)}")
    check("rules：写入审计 source=fake_rules（不是 apply 直写）",
          last_update_source(store) == "fake_rules",
          f"source={last_update_source(store)!r}")

    capped = apply_event(store, {"type": "change_hp", "delta": 10},
                         round_no=2, rules=rules)
    check("rules：clamp 后的值交给 rules.set_hp（7→12）",
          capped["ok"] is True and hp_of(store, pc) == 12
          and rules.calls[-1] == (pc, 12),
          brief(capped) + f" calls={rules.calls} hp={hp_of(store, pc)}")

    calls_before = len(rules.calls)
    at_max = apply_event(store, {"type": "change_hp", "delta": 1},
                         round_no=3, rules=rules)
    zero = apply_event(store, {"type": "change_hp", "delta": 0},
                       round_no=4, rules=rules)
    check("rules：同值 / delta=0 不调 set_hp（applied=False）",
          at_max["applied"] is False and zero["applied"] is False
          and len(rules.calls) == calls_before and hp_of(store, pc) == 12,
          brief(at_max) + brief(zero) + f" calls={rules.calls}")

    # 无 rules：保留旧直写（代码内标 test-only）。
    plain, plain_pc = seeded(hp=10, hp_max=12)
    old = apply_event(plain, {"type": "change_hp", "delta": -3}, round_no=1)
    check("无 rules：旧直写仍生效，source=event_apply:<id>（test-only）",
          old["ok"] is True and hp_of(plain, plain_pc) == 7
          and last_update_source(plain) == f"event_apply:{old['event_id']}",
          brief(old) + f" source={last_update_source(plain)!r}")

    # rules 抛错：事务回滚、幂等标记不落、同事件可重试。
    boom_store, boom_pc = seeded(hp=10, hp_max=12)
    boom = RaisingRules()
    before = boom_store.snapshot()
    failed = apply_event(boom_store, {"type": "change_hp", "delta": -3},
                         round_no=1, rules=boom)
    check("rules 抛错：ok=False 且 reason 带异常类型",
          failed["ok"] is False and failed["applied"] is False
          and "RuntimeError" in failed["reason"], brief(failed))
    check("rules 抛错：HP 未变、实体/扩展数据回到进入前",
          hp_of(boom_store, boom_pc) == 10
          and boom_store.snapshot()["entities"] == before["entities"]
          and boom_store.snapshot()["typed_data"] == before["typed_data"],
          f"hp={hp_of(boom_store, boom_pc)}")
    check("rules 抛错：幂等标记未落、审计以 transaction_rollback 收尾",
          boom_store.get_data(event_apply.APPLIED_TYPE,
                              failed["event_id"], None) is None
          and boom_store.audit_tail(limit=1)[-1]["op"] == "transaction_rollback",
          brief(boom_store.audit_tail(limit=1)))
    check("rules 抛错发生在 owner 内：set_hp 确实被调用（pc, 7）",
          boom.calls == [(boom_pc, 7)], f"calls={boom.calls}")

    # rules 只服务 HP：非 change_hp 事件不碰 rules（先 appeared 登记再获得）。
    item_store, item_pc = seeded(hp=10)
    with_scene(item_store)
    apply_event(item_store, {"type": "item_appeared", "item_name": "绳索"},
                round_no=0)
    item_rules = FakeRules(item_store)
    item = apply_event(item_store, {"type": "acquire_item", "item_name": "绳索"},
                       round_no=1, rules=item_rules)
    check("rules 只服务 HP：acquire_item 不调 set_hp",
          item["ok"] is True and item_rules.calls == []
          and len(possessions(item_store, item_pc)) == 1,
          brief(item) + f" calls={item_rules.calls}")


# ----------------------------------------------------------
# 11. enqueue=True：状态与 outbox 同事务
# ----------------------------------------------------------
def outbox_records(store: StateStore) -> list[dict]:
    table = ((store.snapshot().get("typed_data") or {})
             .get(event_outbox.STATE_TYPE) or {})
    return [rec for rec in table.values() if isinstance(rec, dict)]


def test_apply_enqueue() -> None:
    print("-- enqueue=True：同事务入队 --")

    # 11.1 同成：状态 + 幂等标记 + outbox 在同一事务里一起提交。
    store, pc = seeded(hp=10, hp_max=12)
    commits_before = sum(1 for a in store.audit_tail(limit=200)
                         if a.get("op") == "transaction_commit")
    event = {"type": "change_hp", "delta": -3, "event_id": "evt-outbox-ok-1"}
    result = apply_event(store, event, round_no=1, enqueue=True)
    records = outbox_records(store)
    rec = records[0] if records else {}
    commits_after = sum(1 for a in store.audit_tail(limit=200)
                        if a.get("op") == "transaction_commit")
    set_data_sources = [a.get("source") for a in store.audit_tail(limit=200)
                        if a.get("op") == "set_data"]

    check("同成：ok/applied=True、HP 10→7、显式 id 原样",
          result["ok"] is True and result["applied"] is True
          and hp_of(store, pc) == 7
          and result["event_id"] == "evt-outbox-ok-1",
          brief(result) + f" hp={hp_of(store, pc)}")
    check("同成：outbox 落 1 条 pending，kind=event_applied / event_id / payload 原样",
          event_outbox.pending_count(store) == 1
          and rec.get("status") == event_outbox.STATUS_PENDING
          and rec.get("kind") == event_apply.OUTBOX_KIND
          and rec.get("event_id") == "evt-outbox-ok-1"
          and rec.get("payload") == {"type": "change_hp", "delta": -3,
                                     "event_id": "evt-outbox-ok-1"},
          brief(rec))
    check("同成：状态与 outbox 同一事务提交（只多 1 条 transaction_commit）",
          commits_after - commits_before == 1,
          f"{commits_before} -> {commits_after}")
    check("同成：同事务内先写幂等标记、后写 outbox（两条 set_data，顺序固定）",
          set_data_sources[-2:] == [f"event_apply:evt-outbox-ok-1",
                                    event_outbox.SOURCE],
          repr(set_data_sources[-2:]))
    check("同成：幂等标记与 outbox 记录同在一个快照里",
          store.get_data(event_apply.APPLIED_TYPE, "evt-outbox-ok-1", None)
          is not None and bool(rec),
          brief(store.get_data(event_apply.APPLIED_TYPE, "evt-outbox-ok-1",
                               None)))

    event["delta"] = 99                     # 入参隔离：事后改 event 不反写队列
    check("同成：payload 与事件入参隔离（事后改 event 不反写 outbox）",
          outbox_records(store)[0].get("payload") == {
              "type": "change_hp", "delta": -3, "event_id": "evt-outbox-ok-1"},
          brief(outbox_records(store)[0].get("payload")))

    # 11.2 入队失败 → 状态整笔回滚，ok=False，可重试。
    store2, pc2 = seeded(hp=10)
    baseline = store2.snapshot()
    original = store2.set_data

    def boom_outbox(type_name, *args, **kwargs):
        if type_name == event_outbox.STATE_TYPE:
            raise RuntimeError("outbox boom")
        return original(type_name, *args, **kwargs)

    store2.set_data = boom_outbox
    try:
        failed = apply_event(store2, {"type": "change_hp", "delta": -3,
                                      "event_id": "evt-outbox-boom-1"},
                             round_no=1, enqueue=True)
    finally:
        store2.set_data = original

    check("回滚：入队抛错 → ok=False 且 reason 带异常类型",
          failed["ok"] is False and failed["applied"] is False
          and "RuntimeError" in failed["reason"], brief(failed))
    check("回滚：状态回滚（HP 仍 10、幂等标记未落、outbox 无记录）",
          hp_of(store2, pc2) == 10
          and store2.get_data(event_apply.APPLIED_TYPE,
                              failed["event_id"], None) is None
          and outbox_records(store2) == []
          and event_outbox.pending_count(store2) == 0,
          f"hp={hp_of(store2, pc2)} records={outbox_records(store2)}")
    check("回滚：实体 / 扩展数据 / id_counters 逐字回到进入前",
          store2.snapshot()["entities"] == baseline["entities"]
          and store2.snapshot()["typed_data"] == baseline["typed_data"]
          and store2.snapshot()["id_counters"] == baseline["id_counters"],
          brief(store2.snapshot()["typed_data"]))
    check("回滚：审计以 transaction_rollback 收尾",
          store2.audit_tail(limit=1)[-1]["op"] == "transaction_rollback",
          brief(store2.audit_tail(limit=1)))

    retry = apply_event(store2, {"type": "change_hp", "delta": -3,
                                 "event_id": "evt-outbox-boom-1"},
                        round_no=1, enqueue=True)
    check("回滚：同事件重试成功（状态 + outbox 同落，事务标记已清）",
          retry["ok"] is True and retry["applied"] is True
          and hp_of(store2, pc2) == 7
          and event_outbox.pending_count(store2) == 1,
          brief(retry) + f" hp={hp_of(store2, pc2)}")

    # 11.3 同 id 不重复入队：apply 层幂等 + outbox 层去重双保险。
    store3, pc3 = seeded(hp=10)
    ev = {"type": "change_hp", "delta": -2, "event_id": "evt-outbox-dup-1"}
    first = apply_event(store3, ev, round_no=1, enqueue=True)
    snapshot = store3.snapshot()
    second = apply_event(store3, dict(ev), round_no=2, enqueue=True)
    check("同 id：第二次 applied=False(duplicate)、outbox 仍 1 条、快照不变",
          first["applied"] is True and second["applied"] is False
          and second["reason"] == "duplicate_event_id"
          and event_outbox.pending_count(store3) == 1
          and store3.snapshot() == snapshot,
          brief(second) + f" count={event_outbox.pending_count(store3)}")

    # outbox 里已有该 event_id（先手动排队）：apply 照常写状态，但不重复入队。
    store4, pc4 = seeded(hp=10)
    pre_id = event_outbox.enqueue(store4, "audit", {"note": "已排队"},
                                  event_id="evt-outbox-preexist")
    applied = apply_event(store4, {"type": "change_hp", "delta": -2,
                                   "event_id": "evt-outbox-preexist"},
                          round_no=1, enqueue=True)
    records4 = outbox_records(store4)
    check("同 id：outbox 已有该 event_id → 不重复入队、不改写已有记录",
          applied["ok"] is True and applied["applied"] is True
          and hp_of(store4, pc4) == 8
          and len(records4) == 1
          and records4[0]["outbox_id"] == pre_id
          and records4[0]["kind"] == "audit"
          and records4[0]["payload"] == {"note": "已排队"},
          brief(records4))

    # 11.4 默认 enqueue=False：旧行为逐字不变，outbox 零写入。
    store5, pc5 = seeded(hp=10)
    default = apply_event(store5, {"type": "change_hp", "delta": -3}, round_no=1)
    check("默认 enqueue=False：签名默认 False、行为旧、outbox 零写入",
          inspect.signature(apply_event).parameters["enqueue"].default is False
          and default["ok"] is True and default["applied"] is True
          and hp_of(store5, pc5) == 7
          and event_outbox.STATE_TYPE not in set(store5.list_types())
          and outbox_records(store5) == []
          and not any(a.get("source") == event_outbox.SOURCE
                      for a in store5.audit_tail(limit=200)),
          brief(default) + f" types={sorted(store5.list_types())}")

    # 11.5 无状态事务的路径不入队（check_request / delta=0 捷径）。
    store6, _pc6 = seeded(hp=10)
    cr = apply_event(store6, {"type": "check_request", "skill": "侦查"},
                     round_no=1, enqueue=True)
    zero = apply_event(store6, {"type": "change_hp", "delta": 0},
                       round_no=2, enqueue=True)
    check("无状态事务：check_request / delta=0 不入队（outbox 零写入）",
          cr["ok"] is True and cr["applied"] is False
          and zero["reason"] == "no_state_change"
          and outbox_records(store6) == []
          and event_outbox.pending_count(store6) == 0,
          brief(cr) + brief(zero))

    # 11.6 已受理但无状态变化：事务照样开，事件与幂等标记同成 → 也入队。
    store7, _pc7 = seeded(hp=12, hp_max=12)
    noop = apply_event(store7, {"type": "change_hp", "delta": 1,
                                "event_id": "evt-outbox-noop-1"},
                       round_no=1, enqueue=True)
    check("无状态变化但已受理：仍入队（事件已应用，与幂等标记同成）",
          noop["ok"] is True and noop["applied"] is False
          and noop["reason"] == "no_state_change"
          and event_outbox.pending_count(store7) == 1,
          brief(noop) + f" count={event_outbox.pending_count(store7)}")

    # 11.7 世界事件（item_appeared）：建实体与入队同成，payload=event 原样。
    store8, _pc8 = seeded()
    with_scene(store8)
    appeared = apply_event(store8, {"type": "item_appeared", "item_name": "怀表",
                                    "event_id": "evt-outbox-item-1"},
                           round_no=1, enqueue=True)
    item_payload = (outbox_records(store8) or [{}])[0].get("payload")
    check("item_appeared：实体落库与 outbox 入队同成（payload=event 原样）",
          appeared["ok"] is True and appeared["applied"] is True
          and store8.find_entity_by_name("怀表") is not None
          and item_payload == {"type": "item_appeared", "item_name": "怀表",
                               "event_id": "evt-outbox-item-1"},
          brief(appeared) + brief(item_payload))


# ----------------------------------------------------------
# 10. 不 import main / KP；不产叙事
# ----------------------------------------------------------
def test_no_main_kp_and_no_narrative() -> None:
    print("-- 边界 --")
    check("本批类型表固定七类（Phase5c 含 drop_item）",
          tuple(SUPPORTED_EVENT_TYPES) ==
          ("change_hp", "change_san", "change_mp", "acquire_item",
           "drop_item", "check_request", "item_appeared"),
          repr(SUPPORTED_EVENT_TYPES))

    new_modules = set(sys.modules) - _MODULES_BEFORE_IMPORT
    forbidden_hits = sorted(
        name for name in new_modules
        if name.split(".")[0] in FORBIDDEN_ROOTS
        or name.startswith(FORBIDDEN_PREFIXES)
    )
    check("运行时未 import main / KP 模块", not forbidden_hits,
          f"new={forbidden_hits}")

    tree = ast.parse(ENGINE_FILE.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    roots = {name.split(".")[0] for name in imported}
    check("源码只 import 标准库 + coc/engine（无 main/KP）",
          not (roots & FORBIDDEN_ROOTS)
          and not any(name.startswith(("coc.kp", "kp", "main"))
                      for name in imported)
          and roots <= {"__future__", "uuid", "coc", "engine"},
          f"imports={sorted(imported)}")

    store, _pc = seeded()
    result = apply_event(store, {"type": "change_hp", "delta": -1}, round_no=1)
    check("返回不产叙事：只有 ok/applied/reason/event_id",
          set(result) == RESULT_KEYS
          and all(isinstance(result[k], (bool, str)) for k in RESULT_KEYS),
          brief(result))

    rejected = apply_event(store, {"type": "register_entity",
                                   "name": "阿福", "etype": "npc"}, round_no=2)
    check("本批未支持类型被拒且零写入",
          rejected["ok"] is False and rejected["applied"] is False
          and "unsupported_event_type" in rejected["reason"],
          brief(rejected))


def main() -> int:
    print("M1.3 apply_event 测试：")
    test_change_hp()
    test_item_appeared()
    test_item_scene_binding()
    test_acquire_item()
    test_acquire_not_registered()
    test_name_too_long()
    test_check_request()
    test_event_id()
    test_rollback()
    test_rules_owner()
    test_apply_enqueue()
    test_no_main_kp_and_no_narrative()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
