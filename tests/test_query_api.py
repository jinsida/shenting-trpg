# -*- coding: utf-8 -*-
"""A2 只读查询 API 测试（2026-12-12）。

覆盖约定 §一.2 / §二.1：
  1. 查询人物 / 物品 / 地点（name 与 id 两种引用、kind 过滤、placement/status）；
  2. 未知 / 空引用 / 类型不匹配 / 歧义 → found=False（不猜）；
  3. 改返回值（含嵌套）不反写状态；
  4. 不写 StateStore、不改审计、不调用任何写接口；
  5. 不 import coc / main；query_api 源码只 import 标准库。

运行：``python -B tests/test_query_api.py``
只依赖 engine.state_store + engine.query_api；不装配引擎、不联网、
不写存档/日志、不碰端口。
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_MODULES_BEFORE_IMPORT = set(sys.modules)

from engine.state_store import StateStore  # noqa: E402
from engine.query_api import QueryAPI  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "engine" / "query_api.py"
TEST_FILE = Path(__file__).resolve()

# 只读探针允许访问的 state 方法（多一个都算越界）
_READ_METHODS = {
    "get_entity", "list_entities", "find_entity_by_name", "get_data",
    "get_tags", "entities_with_tag", "get_events", "get_round",
    "list_types", "audit_tail", "snapshot", "list_foundation",
    "get_foundation_layer",
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


class _ReadOnlyProbe:
    """挡写探针：只放行 _READ_METHODS，其余 state 属性一律报错。"""

    def __init__(self, inner) -> None:
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name: str):
        if name not in _READ_METHODS:
            raise AssertionError(f"只读查询 API 访问了非只读方法：{name}")
        return getattr(object.__getattribute__(self, "_inner"), name)


def _find(items: list[dict], **fields) -> dict:
    """按字段精确值在 items 里找第一条（找不到返回 {}）。"""
    for item in items:
        if all(item.get(key) == value for key, value in fields.items()):
            return item
    return {}


# ============================================================
# 测试夹具：一份完整的世界状态（人物 / 物品 / 地点 / 线索 / 条目）
# ============================================================
def build_state() -> dict:
    store = StateStore()
    store.register_type("clue", 1, "线索板：网状触发 + 反线索分层")
    store.register_type("entity_entry", 1, "实体条目：事实归 entries")

    item1 = store.create_entity(
        "item", {"core": {"name": "手电筒", "brief": "初始携带"}}, source="test")
    item2 = store.create_entity(
        "item", {"core": {"name": "记事本", "brief": "初始携带"}}, source="test")
    place = store.create_entity(
        "place", {"core": {"name": "码头", "brief": "海边的木栈桥"},
                  "placement": {"importance": "major", "scene_id": "",
                                "parent_id": "", "coord": "scene/码头",
                                "identity_key": ""}},
        source="test")
    npc = store.create_entity(
        "npc", {"core": {"name": "老周", "brief": "码头看守"},
                "placement": {"importance": "major", "scene_id": place,
                              "parent_id": "", "coord": "scene/码头/栈桥",
                              "identity_key": ""}},
        source="test")
    pc = store.create_entity(
        "pc",
        {"core": {"name": "林远", "hp": 11, "hp_max": 12, "san": 55,
                  "san_max": 99, "mp": 11, "status": "健康",
                  "possessions": [item1, item2, "item_999"]},
         "rule": {"skills": {"侦查": 50, "聆听": 45},
                  "attributes": {"CON": 50}}},
        source="test")
    store.set_data("world_foundation", "pc_id", pc, source="test")

    # 同名歧义：两条 npc 同名「双影」
    twins = [
        store.create_entity("npc", {"core": {"name": "双影"}}, source="test")
        for _ in range(2)
    ]

    # 线索板：一条普通 + 一条反线索（前置引用第一条）
    store.set_data("clue", "board", {
        "clue_1": {"id": "clue_1", "name": "灯塔日志",
                   "content": "日志最后几页被撕掉", "prereqs": [],
                   "is_counter": False, "counter_layer": "",
                   "linked_entity": npc, "round": 2},
        "clue_2": {"id": "clue_2", "name": "船尾记号",
                   "content": "码头的人说船尾有记号",
                   "prereqs": ["灯塔日志"], "is_counter": True,
                   "counter_layer": "mislead", "linked_entity": "", "round": 3},
    }, source="test")

    # 实体条目：npc 两条 active + 一条已失效；item 一条 active
    store.set_data("entity_entry", npc, {"entries": [
        {"entry_id": f"{npc}_e1", "kind": "identity",
         "content": "老周，码头看守", "quote": "",
         "round": 1, "valid_from": 1, "valid_to": 0, "superseded_by": ""},
        {"entry_id": f"{npc}_e2", "kind": "event",
         "content": "灯塔在沉船那晚熄了", "quote": "那晚灯灭着",
         "round": 2, "valid_from": 2, "valid_to": 0, "superseded_by": ""},
        {"entry_id": f"{npc}_e3", "kind": "event",
         "content": "旧说：灯塔灯一直亮着", "quote": "",
         "round": 3, "valid_from": 3, "valid_to": 4,
         "superseded_by": f"{npc}_e4"},
    ]}, source="test")
    store.set_data("entity_entry", item1, {"entries": [
        {"entry_id": f"{item1}_e1", "kind": "possession",
         "content": "手电筒被玩家收进包里", "quote": "",
         "round": 2, "valid_from": 2, "valid_to": 0, "superseded_by": ""},
    ]}, source="test")

    return {"store": store, "pc": pc, "npc": npc, "item1": item1,
            "item2": item2, "place": place, "twins": twins}


# ============================================================
# 1. self_state
# ============================================================
def test_self_state() -> None:
    fx = build_state()
    api = QueryAPI(fx["store"])
    state = api.self_state()

    check("self_state·found/id/name",
          state.get("found") is True
          and state.get("id") == fx["pc"]
          and state.get("name") == "林远",
          str(state))

    check("self_state·HP/SAN/状态",
          state.get("hp") == 11 and state.get("hp_max") == 12
          and state.get("san") == 55 and state.get("san_max") == 99
          and state.get("status") == "健康",
          str(state))

    check("self_state·技能表（侦查 50 / 聆听 45）",
          state.get("skills") == {"侦查": 50, "聆听": 45},
          str(state.get("skills")))

    possessions = state.get("possessions") or []
    check("self_state·物品栏（ID→名，缺失实体回退 ID）",
          possessions == [
              {"id": fx["item1"], "name": "手电筒"},
              {"id": fx["item2"], "name": "记事本"},
              {"id": "item_999", "name": "item_999"},
          ],
          str(possessions))

    empty = QueryAPI(StateStore()).self_state()
    check("self_state·无 PC → found=False / no_pc",
          empty.get("found") is False and empty.get("reason") == "no_pc",
          str(empty))


# ============================================================
# 2. entity
# ============================================================
def test_entity() -> None:
    fx = build_state()
    api = QueryAPI(fx["store"])

    npc = api.entity("person", "老周")
    check("entity·人物按名称（老周）",
          npc.get("found") is True and npc.get("id") == fx["npc"]
          and npc.get("type") == "npc" and npc.get("name") == "老周"
          and npc.get("brief") == "码头看守",
          str(npc))
    check("entity·人物返回 placement 原样深拷贝",
          npc.get("placement") == {"importance": "major",
                                   "scene_id": fx["place"],
                                   "parent_id": "",
                                   "coord": "scene/码头/栈桥",
                                   "identity_key": ""},
          str(npc.get("placement")))

    check("entity·人物按 ID（pc）",
          api.entity("person", fx["pc"]).get("id") == fx["pc"]
          and api.entity("person", fx["pc"]).get("type") == "pc",
          str(api.entity("person", fx["pc"])))

    check("entity·物品（手电筒）",
          api.entity("item", "手电筒").get("id") == fx["item1"]
          and api.entity("item", "手电筒").get("type") == "item",
          str(api.entity("item", "手电筒")))

    place = api.entity("place", fx["place"])
    check("entity·地点（码头，按 ID）",
          place.get("found") is True and place.get("type") == "place"
          and place.get("name") == "码头"
          and place.get("brief") == "海边的木栈桥",
          str(place))

    miss = api.entity("item", "老周")
    check("entity·kind 过滤：人物名查物品 → found=False / not_found",
          miss.get("found") is False and miss.get("reason") == "not_found",
          str(miss))

    unknown = api.entity("person", "查无此人")
    check("entity·未知名称 → found=False / not_found",
          unknown.get("found") is False
          and unknown.get("reason") == "not_found",
          str(unknown))

    bad_kind = api.entity("monster", "老周")
    check("entity·未知 kind → found=False / unknown_kind",
          bad_kind.get("found") is False
          and bad_kind.get("reason") == "unknown_kind"
          and set(bad_kind.get("allowed") or []) == {"person", "item", "place"},
          str(bad_kind))

    empty_ref = api.entity("person", "")
    check("entity·空引用 → found=False / empty_ref",
          empty_ref.get("found") is False
          and empty_ref.get("reason") == "empty_ref",
          str(empty_ref))

    spaced = api.entity("person", " 老周 ")
    check("entity·引用去首尾空白后精确匹配",
          spaced.get("found") is True and spaced.get("id") == fx["npc"],
          str(spaced))

    ambiguous = api.entity("person", "双影")
    check("entity·同名歧义 → found=False / ambiguous（给候选，不挑）",
          ambiguous.get("found") is False
          and ambiguous.get("reason") == "ambiguous"
          and set(ambiguous.get("candidates") or []) == set(fx["twins"]),
          str(ambiguous))


# ============================================================
# 3. clues
# ============================================================
def test_clues() -> None:
    fx = build_state()
    api = QueryAPI(fx["store"])
    result = api.clues()
    items = result.get("items") or []

    check("clues·全部：found / count / 两类来源",
          result.get("found") is True and result.get("count") == 5
          and len(items) == 5
          and {item.get("source") for item in items} == {"clue", "entity_entry"},
          str(result))

    clue1 = _find(items, source="clue", id="clue_1")
    check("clues·线索板条目字段（灯塔日志）",
          clue1.get("name") == "灯塔日志"
          and clue1.get("content") == "日志最后几页被撕掉"
          and clue1.get("is_counter") is False
          and clue1.get("linked_entity") == fx["npc"]
          and clue1.get("round") == 2,
          str(clue1))

    entry2 = _find(items, source="entity_entry",
                   entry_id=f"{fx['npc']}_e2")
    check("clues·entity_entry 条目字段（含引文/实体名）",
          entry2.get("entity_id") == fx["npc"]
          and entry2.get("entity_type") == "npc"
          and entry2.get("entity_name") == "老周"
          and entry2.get("kind") == "event"
          and entry2.get("content") == "灯塔在沉船那晚熄了"
          and entry2.get("quote") == "那晚灯灭着",
          str(entry2))

    check("clues·已失效条目（superseded/valid_to）不出现",
          not any("旧说" in (item.get("content") or "") for item in items),
          str([item.get("content") for item in items]))

    hit = api.clues("灯塔")
    hit_items = hit.get("items") or []
    check("clues·keyword 命中（灯塔：线索板名称 + 条目内容）",
          hit.get("found") is True and hit.get("count") == 2
          and _find(hit_items, source="clue", id="clue_1")
          and _find(hit_items, source="entity_entry",
                    entry_id=f"{fx['npc']}_e2")
          and not _find(hit_items, source="clue", id="clue_2"),
          str(hit))

    by_entity = api.clues("老周")
    by_entity_items = by_entity.get("items") or []
    check("clues·keyword 命中实体名（老周 → 该实体条目）",
          by_entity.get("found") is True
          and by_entity.get("count") == 2
          and all(item.get("entity_id") == fx["npc"]
                  for item in by_entity_items),
          str(by_entity))

    no_hit = api.clues("不存在的线索")
    check("clues·有登记但 keyword 无命中 → found=False / no_match",
          no_hit.get("found") is False
          and no_hit.get("reason") == "no_match",
          str(no_hit))

    empty = QueryAPI(StateStore()).clues()
    check("clues·无任何登记 → found=False / no_clues",
          empty.get("found") is False
          and empty.get("reason") == "no_clues",
          str(empty))

    try:
        raw = json.dumps(result, ensure_ascii=False)
        ok = json.loads(raw) == result
        err = "" if ok else "往返不一致"
    except (TypeError, ValueError) as exc:     # 不可序列化即失败，报原文
        ok, err = False, f"{type(exc).__name__}: {exc}"
    check("clues·结果可 JSON 序列化（dumps → loads 往返一致）", ok, err)


# ============================================================
# 4. 深拷贝：改返回值不反写状态
# ============================================================
def test_deep_copy() -> None:
    fx = build_state()
    store = fx["store"]
    api = QueryAPI(store)
    before = store.snapshot()

    state = api.self_state()
    state["name"] = "改过的名字"
    state["hp"] = 0
    state["skills"]["侦查"] = 999
    state["possessions"][0]["name"] = "改过的物品"

    npc = api.entity("person", "老周")
    npc["name"] = "改过的 NPC"
    npc["placement"]["coord"] = "改过的坐标"

    clues = api.clues()
    clue1 = _find(clues["items"], source="clue", id="clue_1")
    clue1["content"] = "改过的内容"
    clue1["prereqs"].append("改过的前置")
    clues["items"].append({"source": "clue", "id": "注入"})

    after = store.snapshot()
    check("深拷贝·改返回值（含嵌套/列表）后状态快照逐项不变",
          before == after,
          "snapshot 前后不一致（有反写）")

    again = api.self_state()
    check("深拷贝·self_state 重查仍为原值",
          again.get("name") == "林远" and again.get("hp") == 11
          and again["skills"]["侦查"] == 50
          and again["possessions"][0]["name"] == "手电筒",
          str(again))

    again_npc = api.entity("person", "老周")
    check("深拷贝·entity 重查仍为原值",
          again_npc.get("name") == "老周"
          and again_npc["placement"]["coord"] == "scene/码头/栈桥",
          str(again_npc))

    again_clue = _find(api.clues()["items"], source="clue", id="clue_1")
    check("深拷贝·clues 重查仍为原值",
          again_clue.get("content") == "日志最后几页被撕掉"
          and again_clue.get("prereqs") == [],
          str(again_clue))


# ============================================================
# 5. 只读：不调写接口、不写审计
# ============================================================
def test_no_write() -> None:
    fx = build_state()
    store = fx["store"]
    api = QueryAPI(_ReadOnlyProbe(store))

    before = store.snapshot()
    audit_before = len(store.audit_tail(limit=10 ** 9))

    try:
        api.self_state()
        api.entity("person", "老周")
        api.entity("item", "手电筒")
        api.entity("place", "码头")
        api.entity("person", "查无此人")
        api.clues()
        api.clues("灯塔")
        probe_ok, probe_err = True, ""
    except AssertionError as exc:              # 探针拒绝 = 调了写接口
        probe_ok, probe_err = False, str(exc)

    check("只读·未调用任何非只读 state 方法（挡写探针）",
          probe_ok, probe_err)

    check("只读·查询前后状态快照逐项不变",
          store.snapshot() == before,
          "snapshot 前后不一致（有写入）")

    audit_after = len(store.audit_tail(limit=10 ** 9))
    check("只读·审计条数不变（查询不写审计）",
          audit_after == audit_before,
          f"audit_before={audit_before} audit_after={audit_after}")


# ============================================================
# 6. 不 import coc / main
# ============================================================
def _import_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    return {name.split(".")[0] for name in imported}


def test_no_forbidden_imports() -> None:
    new_modules = set(sys.modules) - _MODULES_BEFORE_IMPORT
    forbidden_modules = sorted(
        name for name in new_modules
        if name == "main" or name == "coc" or name.startswith("coc.")
    )
    check("导入面·未加载 coc / main",
          not forbidden_modules,
          f"new_forbidden={forbidden_modules}")

    engine_roots = _import_roots(ENGINE_FILE)
    check("导入面·query_api.py 只 import 标准库（copy / __future__）",
          engine_roots <= {"copy", "__future__"},
          f"imports={sorted(engine_roots)}")

    test_roots = _import_roots(TEST_FILE)
    check("导入面·测试本体不 import coc / main",
          not (test_roots & {"coc", "main"}),
          f"imports={sorted(test_roots)}")


def main() -> int:
    print("A2 只读查询 API 测试：")
    test_self_state()
    test_entity()
    test_clues()
    test_deep_copy()
    test_no_write()
    test_no_forbidden_imports()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
