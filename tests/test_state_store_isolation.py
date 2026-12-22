# -*- coding: utf-8 -*-
"""StateStore 读/写入参隔离测试（P0，2026-12-11）。

验证读边界不再把内部可变结构暴露给调用方（改返回值不能反写内部状态），
以及写入口不再按引用保存调用方传入的可变对象（事后改入参不能反写）：
  1. create_entity 入参深拷贝：入参后续修改 → 内部不变；
  2. get_entity / find_entity_by_name / list_entities：改返回物嵌套 → 内部不变；
  3. snapshot：改实体/标签/事件/审计/typed_data/foundation → 内部不变；
  4. restore：入参快照后续修改 → 内部不变；
  5. update_entity：patch 后续修改 → 已写入值 / 审计内容不变；
  6. get_tags / get_events / audit_tail / get_data：改返回物 → 内部不变；
  7. 以上读操作不新增审计（读不新增审计语义）；
  8. set_data / set_entity_field / write_foundation 入参深拷贝：传可变对象，
     调用方事后改入参 → 内部值与审计均不变。

运行：``python -B tests/test_state_store_isolation.py``
只依赖 engine.state_store（不装配引擎、不联网、不写存档/日志）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def audit_len(store: StateStore) -> int:
    """审计条数（audit_tail 是只读口，取全量不截断）。"""
    return len(store.audit_tail(limit=10 ** 9))


def make_store() -> StateStore:
    store = StateStore()
    store.register_type("iso_ext", 1, "isolation test extension")
    return store


def nested_data() -> dict:
    return {
        "core": {"name": "阿福", "nested": {"tags": ["甲"], "meta": {"k": 1}}},
        "attr": {"hp": 10, "san": 60},
    }


def seeded() -> tuple[StateStore, str]:
    store = make_store()
    eid = store.create_entity("npc", nested_data())
    return store, eid


def test_create_input_isolated() -> None:
    store = make_store()
    data = nested_data()
    eid = store.create_entity("npc", data)
    # 调用方事后改入参（含三层的嵌套可变）
    data["core"]["name"] = "外部改名"
    data["core"]["nested"]["tags"].append("乙")
    data["core"]["nested"]["meta"]["k"] = 99
    data["attr"]["hp"] = 0
    ent = store.get_entity(eid)
    check("create_entity 入参改 → 内部 data 不变",
          ent["data"]["core"]["name"] == "阿福"
          and ent["data"]["core"]["nested"]["tags"] == ["甲"]
          and ent["data"]["core"]["nested"]["meta"]["k"] == 1
          and ent["data"]["attr"]["hp"] == 10,
          repr(ent["data"]))


def test_get_entity_isolated() -> None:
    store, eid = seeded()
    before = audit_len(store)
    ent = store.get_entity(eid)
    ent["data"]["core"]["name"] = "外部改"
    ent["data"]["core"]["nested"]["tags"].append("乙")
    ent["data"]["core"]["nested"]["meta"]["k"] = 42
    ent["data"]["attr"]["hp"] = 1
    ent["data"]["extra_section"] = {"x": 1}
    ent["type"] = "place"
    after = store.get_entity(eid)
    check("get_entity 改返回物嵌套 → 内部不变",
          after["data"]["core"]["name"] == "阿福"
          and after["data"]["core"]["nested"]["tags"] == ["甲"]
          and after["data"]["core"]["nested"]["meta"]["k"] == 1
          and after["data"]["attr"]["hp"] == 10
          and "extra_section" not in after["data"]
          and after["type"] == "npc",
          repr(after["data"]))
    check("get_entity 读不新增审计", audit_len(store) == before)


def test_find_entity_by_name_isolated() -> None:
    store, eid = seeded()
    before = audit_len(store)
    ent = store.find_entity_by_name("阿福")
    ent["data"]["core"]["nested"]["meta"]["k"] = 42
    ent["data"]["attr"]["hp"] = 1
    after = store.find_entity_by_name("阿福")
    check("find_entity_by_name 改返回物嵌套 → 内部不变",
          after["data"]["core"]["nested"]["meta"]["k"] == 1
          and after["data"]["attr"]["hp"] == 10,
          repr(after["data"]))
    check("find_entity_by_name 读不新增审计", audit_len(store) == before)


def test_list_entities_isolated() -> None:
    store, eid = seeded()
    before = audit_len(store)
    rows = store.list_entities(only_world=False)
    row = next(r for r in rows if r["id"] == eid)
    row["data"]["core"]["nested"]["meta"]["k"] = 42
    row["data"]["attr"]["hp"] = 1
    row["data"]["core"]["nested"]["tags"].append("乙")
    after = store.get_entity(eid)
    check("list_entities 改返回物 data 嵌套 → 内部不变",
          after["data"]["core"]["nested"]["meta"]["k"] == 1
          and after["data"]["attr"]["hp"] == 10
          and after["data"]["core"]["nested"]["tags"] == ["甲"],
          repr(after["data"]))
    check("list_entities 读不新增审计", audit_len(store) == before)


def test_snapshot_isolated() -> None:
    store, eid = seeded()
    store.add_tag(eid, "护身符", weight=0.8)
    store.append_event("玩家", "阿福", "交谈", "快照隔离测试")
    store.set_data("iso_ext", "blob", {"nested": {"v": 1}})
    store.write_foundation("iso_key", {"deep": {"v": 2}}, layer="module")
    before = audit_len(store)
    before_ops = [a["op"] for a in store.audit_tail(limit=10 ** 9)]

    snap = store.snapshot()
    # 改快照里每一类可变嵌套
    snap["entities"][eid]["data"]["core"]["name"] = "快照改"
    snap["entities"][eid]["data"]["attr"]["hp"] = -1
    snap["tags"][eid][0]["tag"] = "外部标签"
    snap["tags"][eid][0]["weight"] = 99.0
    snap["events"][0]["action"] = "篡改"
    snap["typed_data"]["iso_ext"]["blob"]["nested"]["v"] = 99
    snap["typed_data"]["world_foundation"]["iso_key"]["deep"]["v"] = 99
    snap["foundation_layers"]["iso_key"] = "external"
    snap["audit"][0]["op"] = "篡改"

    fresh = store.snapshot()
    check("snapshot 改实体/标签/事件/typed_data/foundation/审计 → 内部不变",
          store.get_entity(eid)["data"]["core"]["name"] == "阿福"
          and store.get_entity(eid)["data"]["attr"]["hp"] == 10
          and store.get_tags(eid)[0]["tag"] == "护身符"
          and store.get_tags(eid)[0]["weight"] == 0.8
          and store.get_events()[-1]["action"] == "交谈"
          and store.get_data("iso_ext", "blob")["nested"]["v"] == 1
          and store.get_data("world_foundation", "iso_key")["deep"]["v"] == 2
          and store.get_foundation_layer("iso_key") == "module"
          and [a["op"] for a in fresh["audit"]] == before_ops,
          repr(fresh["entities"][eid]["data"]))
    check("snapshot 读不新增审计", audit_len(store) == before)


def test_restore_isolated() -> None:
    store, eid = seeded()
    store.add_tag(eid, "护身符", weight=0.8)
    store.append_event("玩家", "阿福", "交谈", "恢复隔离测试")
    store.set_data("iso_ext", "blob", {"nested": {"v": 1}})
    snap = store.snapshot()

    target = make_store()
    target.restore(snap)
    before = audit_len(target)
    snap_audit_len = len(snap["audit"])
    snap_ops = [a["op"] for a in snap["audit"]]

    # 恢复后外部再改快照（含实体/标签/事件/typed_data/审计）
    snap["entities"][eid]["data"]["core"]["name"] = "外部改"
    snap["entities"][eid]["data"]["attr"]["hp"] = 555
    snap["tags"][eid][0]["tag"] = "外部标签"
    snap["events"][0]["action"] = "篡改"
    snap["typed_data"]["iso_ext"]["blob"]["nested"]["v"] = 555
    snap["audit"][0]["op"] = "篡改"

    check("restore 入参快照事后改 → 内部实体/标签/事件/typed_data 不变",
          target.get_entity(eid)["data"]["core"]["name"] == "阿福"
          and target.get_entity(eid)["data"]["attr"]["hp"] == 10
          and target.get_tags(eid)[0]["tag"] == "护身符"
          and target.get_events()[-1]["action"] == "交谈"
          and target.get_data("iso_ext", "blob")["nested"]["v"] == 1,
          repr(target.get_entity(eid)["data"]))
    check("restore 入参快照事后改 → 内部审计不变",
          [a["op"] for a in target.audit_tail(limit=10 ** 9)] == snap_ops)
    check("restore 读不新增审计（审计数 = 快照审计数）",
          before == snap_audit_len == audit_len(target))


def test_update_patch_isolated() -> None:
    store = make_store()
    eid = store.create_entity("npc", {"core": {"name": "甲"}})
    patch = {"core": {"name": "乙", "bag": {"items": ["剑"]}}}
    store.update_entity(eid, patch)
    before = audit_len(store)

    # 外部事后改 patch（含嵌套）
    patch["core"]["name"] = "丙"
    patch["core"]["bag"]["items"].append("盾")

    ent = store.get_entity(eid)
    last = store.audit_tail(limit=1)[-1]
    check("update_entity 后外部改 patch → 已写入值不变",
          ent["data"]["core"]["name"] == "乙"
          and ent["data"]["core"]["bag"]["items"] == ["剑"],
          repr(ent["data"]["core"]))
    check("update_entity 后外部改 patch → 审计内容不变",
          last["op"] == "update_entity"
          and last["patch"]["core"]["name"] == "乙"
          and last["patch"]["core"]["bag"]["items"] == ["剑"],
          repr(last))
    check("update_entity 后外部改 patch 不新增审计",
          audit_len(store) == before)


def test_set_data_input_isolated() -> None:
    store = make_store()
    value = {"nested": {"v": 1}, "items": [1, 2]}
    store.set_data("iso_ext", "blob", value)
    audit_before = store.audit_tail(limit=10 ** 9)

    # 调用方事后改入参（嵌套 dict/list 全改，并新增键）
    value["nested"]["v"] = 99
    value["items"].append(3)
    value["extra"] = {"x": 1}

    got = store.get_data("iso_ext", "blob")
    check("set_data 入参 dict 事后改 → 内部值不变",
          got == {"nested": {"v": 1}, "items": [1, 2]}
          and "extra" not in got,
          repr(got))
    check("set_data 入参 dict 事后改 → 审计不变",
          store.audit_tail(limit=10 ** 9) == audit_before,
          repr(store.audit_tail(limit=1)))

    # list 入参单独覆盖一层
    items = [{"n": 1}, [2]]
    store.set_data("iso_ext", "list_blob", items)
    audit_after_write = store.audit_tail(limit=10 ** 9)
    items[0]["n"] = 99
    items[1].append(3)
    items.append({"new": True})

    got_list = store.get_data("iso_ext", "list_blob")
    check("set_data 入参 list 事后改 → 内部值不变",
          got_list == [{"n": 1}, [2]],
          repr(got_list))
    check("set_data 入参 list 事后改 → 审计不变",
          store.audit_tail(limit=10 ** 9) == audit_after_write,
          repr(store.audit_tail(limit=1)))


def test_set_entity_field_input_isolated() -> None:
    store, eid = seeded()
    value = {"bag": {"items": ["剑"]}, "meta": {"k": 1}}
    store.set_entity_field(eid, "profile", value)
    audit_before = store.audit_tail(limit=10 ** 9)

    # 调用方事后改入参（嵌套 dict/list 全改，并新增键）
    value["bag"]["items"].append("盾")
    value["meta"]["k"] = 99
    value["extra"] = [1]

    ent = store.get_entity(eid)
    check("set_entity_field 入参事后改 → 内部字段不变",
          ent["data"]["profile"] == {"bag": {"items": ["剑"]}, "meta": {"k": 1}},
          repr(ent["data"].get("profile")))
    check("set_entity_field 入参事后改 → 审计不变",
          store.audit_tail(limit=10 ** 9) == audit_before,
          repr(store.audit_tail(limit=1)))


def test_write_foundation_input_isolated() -> None:
    store = make_store()
    value = {"deep": {"v": 2}, "arr": [1]}
    store.write_foundation("iso_found", value, layer="module")
    audit_before = store.audit_tail(limit=10 ** 9)

    # 调用方事后改入参（嵌套 dict/list 全改，并新增键）
    value["deep"]["v"] = 99
    value["arr"].append(2)
    value["extra"] = {"x": 1}

    got = store.get_data("world_foundation", "iso_found")
    check("write_foundation 入参事后改 → 内部值不变",
          got == {"deep": {"v": 2}, "arr": [1]}
          and "extra" not in got,
          repr(got))
    check("write_foundation 入参事后改 → layer 不变",
          store.get_foundation_layer("iso_found") == "module",
          store.get_foundation_layer("iso_found"))
    check("write_foundation 入参事后改 → 审计不变",
          store.audit_tail(limit=10 ** 9) == audit_before,
          repr(store.audit_tail(limit=1)))


def test_read_views_isolated() -> None:
    store, eid = seeded()
    store.add_tag(eid, "护身符", weight=0.8)
    store.append_event("玩家", "阿福", "交谈", "读接口隔离测试")
    store.set_data("iso_ext", "blob", {"nested": {"v": 1}})
    before = audit_len(store)

    tags = store.get_tags(eid)
    tags[0]["tag"] = "外部"
    tags[0]["weight"] = 99.0
    tags.append({"tag": "外部新增"})
    events = store.get_events()
    events[-1]["action"] = "外部"
    events.append({"action": "外部新增"})
    audit = store.audit_tail(limit=10 ** 9)
    audit[-1]["op"] = "外部"
    blob = store.get_data("iso_ext", "blob")
    blob["nested"]["v"] = -1

    check("get_tags / get_events / audit_tail / get_data 改返回物 → 内部不变",
          store.get_tags(eid) == [{"tag": "护身符", "source": "module", "weight": 0.8}]
          and store.get_events()[-1]["action"] == "交谈"
          and len(store.get_events()) == 1
          and store.audit_tail(limit=1)[-1]["op"] == "set_data"
          and store.get_data("iso_ext", "blob")["nested"]["v"] == 1,
          repr((store.get_tags(eid), store.get_events(),
                store.audit_tail(limit=1), store.get_data("iso_ext", "blob"))))
    check("get_tags / get_events / audit_tail / get_data 读不新增审计",
          audit_len(store) == before)


def main() -> int:
    print("StateStore 读隔离：")
    test_create_input_isolated()
    test_get_entity_isolated()
    test_find_entity_by_name_isolated()
    test_list_entities_isolated()
    test_snapshot_isolated()
    test_restore_isolated()
    test_update_patch_isolated()
    test_set_data_input_isolated()
    test_set_entity_field_input_isolated()
    test_write_foundation_input_isolated()
    test_read_views_isolated()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
