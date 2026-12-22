# -*- coding: utf-8 -*-
"""StateStore 事务测试（2026-12-12）。

覆盖：
  1. commit：事务内写入全部保留，审计末尾追加 transaction_commit；
  2. rollback：异常时状态（entities/id_counters/tags/tag_index/typed_data/
     events/foundation_layers/round）恢复到进入前，事务期间新增的审计丢弃，
     末尾追加 transaction_rollback，异常原样继续抛；
  3. 嵌套：已处于事务中再进入抛 StateStoreError，外层事务不受影响、仍可正常提交；
  4. 事务外：普通读写与审计语义不变，不出现 transaction_* 审计。

审计策略（与实现一致）：审计属于状态的一部分；rollback 时事务期间新增的
审计条目一并丢弃，只保留进入前审计 + 一条 transaction_rollback。

运行：``python -B tests/test_state_store_transaction.py``
只依赖 engine.state_store（不装配引擎、不联网、不写存档/日志）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.errors import StateStoreError  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

# 事务快照覆盖的状态面（audit 单独按审计策略断言；types 属进程级 schema）。
_STATE_KEYS = ("entities", "id_counters", "tags", "tag_index",
               "typed_data", "events", "foundation_layers", "round_no")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def ops(store: StateStore) -> list[str]:
    return [a["op"] for a in store.audit_tail(limit=10 ** 9)]


def state(store: StateStore) -> dict:
    snap = store.snapshot()
    return {k: snap[k] for k in _STATE_KEYS}


def make_store() -> StateStore:
    store = StateStore()
    store.register_type("txn_ext", 1, "transaction test extension")
    return store


def seeded() -> tuple[StateStore, str]:
    store = make_store()
    pc = store.create_entity("pc", {"core": {"name": "林远"}}, source="test")
    store.add_tag(pc, "线索")
    store.append_event("pc", "npc", "交谈")
    store.set_round(2)
    store.write_foundation("display_mode", "classic", source="test", layer="module")
    store.set_data("txn_ext", "k", {"v": 1})
    return store, pc


# ----------------------------------------------------------
# 1. commit：写入保留 + transaction_commit 审计
# ----------------------------------------------------------
def test_commit() -> None:
    store = make_store()
    base_ops = ops(store)
    tx_obj = None
    with store.transaction() as tx:
        tx_obj = tx
        eid = store.create_entity("npc", {"core": {"name": "阿福"}}, source="test")
        store.add_tag(eid, "证人")
        store.append_event(eid, "pc", "说话")
        store.set_round(3)
        store.write_foundation("place", "码头", source="test", layer="module")
        store.set_data("txn_ext", "k", {"v": 2})

    check("transaction() 产出 StateStore 自身", tx_obj is store, repr(tx_obj))
    check("commit：实体写入保留",
          store.get_entity(eid) is not None
          and store.get_entity(eid)["data"]["core"]["name"] == "阿福",
          repr(store.get_entity(eid)))
    check("commit：标签/事件/轮次/地基/类型化数据写入保留",
          [t["tag"] for t in store.get_tags(eid)] == ["证人"]
          and store.entities_with_tag("证人") == [eid]
          and len(store.get_events()) == 1
          and store.get_round() == 3
          and "place" in store.list_foundation()
          and store.get_foundation_layer("place") == "module"
          and store.get_data("txn_ext", "k") == {"v": 2},
          f"tags={store.get_tags(eid)} round={store.get_round()} "
          f"foundation={store.list_foundation()} data={store.get_data('txn_ext', 'k')}")
    after = ops(store)
    check("commit：审计保留事务内操作并追加 transaction_commit",
          after == base_ops + ["create_entity", "add_tag", "append_event",
                               "set_data", "set_data", "transaction_commit"],
          repr(after))
    check("commit：最后一条审计是 transaction_commit",
          store.audit_tail(limit=1)[-1]["op"] == "transaction_commit",
          repr(store.audit_tail(limit=1)))


# ----------------------------------------------------------
# 2. rollback：全部状态回退 + transaction_rollback 审计 + 异常继续抛
# ----------------------------------------------------------
def test_rollback() -> None:
    store, pc = seeded()
    baseline = state(store)
    base_ops = ops(store)

    caught = None
    try:
        with store.transaction():
            eid = store.create_entity("npc", {"core": {"name": "阿福"}}, source="test")
            store.add_tag(eid, "txn_new")
            store.update_entity(pc, {"core": {"name": "被改"}}, source="test")
            store.remove_tag(pc, "线索", source="test")
            store.append_event("pc", eid, "失败写")
            store.set_round(9)
            store.write_foundation("txn_new_key", "临时", source="test", layer="module")
            store.set_data("txn_ext", "k2", 2)
            raise RuntimeError("boom")
    except RuntimeError as exc:
        caught = str(exc)

    check("rollback：异常原样继续抛", caught == "boom", repr(caught))
    check("rollback：entities/id_counters/tags/tag_index/typed_data/events/"
          "foundation_layers/round 全部回到进入前",
          state(store) == baseline,
          repr(state(store)))
    check("rollback：失败期间的实体/标签/地基/类型化数据不残留",
          store.get_entity("npc_1") is None
          and store.entities_with_tag("txn_new") == []
          and store.get_data("txn_ext", "k2") is None
          and "txn_new_key" not in store.list_foundation()
          and [t["tag"] for t in store.get_tags(pc)] == ["线索"],
          f"tags={store.get_tags(pc)} foundation={store.list_foundation()}")

    after = ops(store)
    check("rollback：事务期间审计丢弃，只保留进入前审计 + transaction_rollback",
          after == base_ops + ["transaction_rollback"],
          repr(after))
    last = store.audit_tail(limit=1)[-1]
    check("rollback：最后一条审计是 transaction_rollback（带异常类型）",
          last["op"] == "transaction_rollback" and last.get("error") == "RuntimeError",
          repr(last))

    # 回滚后计数器也回退：下一个 npc 仍是 npc_1（失败期间创建的同款 ID 已释放）。
    eid2 = store.create_entity("npc", {"core": {"name": "后来者"}}, source="test")
    check("rollback：ID 计数器回退（重新分配 npc_1）", eid2 == "npc_1", eid2)

    # 回滚后事务标记已清，可再次开启事务。
    with store.transaction():
        store.set_round(10)
    check("rollback：事务标记已清，后续事务可正常提交",
          store.get_round() == 10
          and store.audit_tail(limit=1)[-1]["op"] == "transaction_commit",
          repr(store.audit_tail(limit=1)))


# ----------------------------------------------------------
# 3. 嵌套：明确抛错；外层不受影响
# ----------------------------------------------------------
def test_nested_raises() -> None:
    store = make_store()
    with store.transaction():
        store.create_entity("pc", {"core": {"name": "林远"}}, source="test")
        nested_error = None
        try:
            with store.transaction():
                store.create_entity("npc", {"core": {"name": "不该创建"}},
                                    source="test")
        except StateStoreError as exc:
            nested_error = exc
        # 捕获内层错误后，外层事务照常继续。
        store.create_entity("npc", {"core": {"name": "外层继续"}}, source="test")

    check("嵌套：进入时抛 StateStoreError，且说明不支持嵌套",
          isinstance(nested_error, StateStoreError)
          and "嵌套" in str(nested_error),
          repr(nested_error))
    check("嵌套：内层未落任何状态（外层两次创建生效，共 2 个实体）",
          [e["data"]["core"]["name"] for e in store.list_entities()] == ["林远", "外层继续"]
          and store.get_entity("npc_1")["data"]["core"]["name"] == "外层继续",
          repr(store.list_entities()))
    check("嵌套：外层正常提交（无 rollback，审计以 commit 收尾）",
          ops(store)[-1] == "transaction_commit"
          and "transaction_rollback" not in ops(store),
          repr(ops(store)))


# ----------------------------------------------------------
# 4. 事务外：接口与审计语义不变
# ----------------------------------------------------------
def test_outside_unchanged() -> None:
    store = make_store()
    base_ops = ops(store)
    eid = store.create_entity("pc", {"core": {"name": "林远"}}, source="test")
    store.update_entity(eid, {"core": {"hp": 10}}, source="test")
    store.add_tag(eid, "线索")
    store.set_data("txn_ext", "k", 1)
    store.set_round(5)

    check("事务外：普通写入行为不变",
          store.get_entity(eid)["data"]["core"]["hp"] == 10
          and [t["tag"] for t in store.get_tags(eid)] == ["线索"]
          and store.get_data("txn_ext", "k") == 1
          and store.get_round() == 5,
          repr(store.get_entity(eid)))
    check("事务外：审计逐条记录、无 transaction_* 条目",
          ops(store) == base_ops + ["create_entity", "update_entity",
                                    "add_tag", "set_data"]
          and not any(op.startswith("transaction_") for op in ops(store)),
          repr(ops(store)))
    check("事务外：快照/恢复不被事务改变",
          store.snapshot()["round_no"] == 5
          and "txn_ext" in store.snapshot()["typed_data"],
          repr(store.snapshot()["typed_data"].keys()))


def main() -> int:
    print("StateStore transaction:")
    test_commit()
    test_rollback()
    test_nested_raises()
    test_outside_unchanged()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
