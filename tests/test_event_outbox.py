# -*- coding: utf-8 -*-
"""outbox 队列骨架测试（2026-12-13）

  1. 入队 / 去重（显式 event_id 重复复用、无 id 每次新事件、入参隔离、
     只写 outbox 一个扩展类型）；
  2. claim：取到期的 pending 并标 in_flight，不重复取；无到期 / limit<=0
     零写入返回 []；
  3. ack：delivered 后不再被 claim；重复 ack 幂等且零写入；不存在 / dead 拒；
  4. fail：attempts 递增、retry_after 退避、超 MAX_ATTEMPTS 转 dead、
     dead 不复活、error 原文截断；
  5. 事务回滚：enqueue / claim（半批）/ ack 抛错后状态退回进入前；
  6. 不 import main / KP（AST 源码 + 运行时 sys.modules 双查）。

运行：``python -B tests/test_event_outbox.py``
只依赖 ``coc.event_outbox`` 与 ``engine.state_store``；不装配引擎、不联网、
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

import coc.event_outbox as outbox  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "coc" / "event_outbox.py"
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
        return json.dumps(value, ensure_ascii=False)[:300]
    except (TypeError, ValueError):
        return str(value)[:300]


def record(store: StateStore, outbox_id: str):
    return store.get_data(outbox.STATE_TYPE, outbox_id, None)


def status_of(store: StateStore, outbox_id: str) -> str:
    return str((record(store, outbox_id) or {}).get("status", ""))


def typed(store: StateStore) -> dict:
    return store.snapshot().get("typed_data") or {}


# ----------------------------------------------------------
# 1. 入队 / 去重
# ----------------------------------------------------------
def test_enqueue_dedupe() -> None:
    print("-- 入队 / 去重 --")
    store = StateStore()
    payload = {"type": "item_appeared", "item_name": "手电筒"}
    oid = outbox.enqueue(store, "event_apply", payload, event_id="evt-1")
    rec = record(store, oid)
    check("enqueue：返回 str id，写一条 pending 记录",
          isinstance(oid, str) and oid.startswith(outbox.OUTBOX_ID_PREFIX)
          and isinstance(rec, dict) and rec["status"] == outbox.STATUS_PENDING,
          f"id={oid!r} rec={brief(rec)}")
    check("enqueue：kind/event_id/payload 原样保存，attempts=0",
          rec["kind"] == "event_apply" and rec["event_id"] == "evt-1"
          and rec["payload"] == payload and rec["attempts"] == 0,
          brief(rec))
    check("enqueue：pending_count=1", outbox.pending_count(store) == 1,
          repr(outbox.pending_count(store)))
    check("enqueue：只写 outbox 一个扩展类型",
          set(typed(store)) == {outbox.STATE_TYPE},
          repr(sorted(typed(store))))
    check("enqueue：不建实体 / 不写事件 / 不改轮次",
          store.snapshot()["entities"] == {}
          and store.snapshot()["events"] == []
          and store.snapshot()["round_no"] == 0,
          brief(store.snapshot()["entities"]))

    before = store.snapshot()
    same = outbox.enqueue(store, "event_apply", {"type": "other"},
                          event_id="evt-1")
    check("去重：同一显式 event_id → 返回同一 id，不新增记录",
          same == oid and outbox.pending_count(store) == 1,
          f"id={same!r} count={outbox.pending_count(store)}")
    check("去重：零写入（快照逐字不变，含审计）",
          store.snapshot() == before, brief(store.snapshot()["typed_data"]))

    payload_after = {"n": 1}
    oid_a = outbox.enqueue(store, "audit", payload_after)
    payload_after["n"] = 999
    check("无 event_id：每次新事件（两条不同 id / event_id）",
          oid_a != oid
          and record(store, oid_a)["event_id"] != record(store, oid)["event_id"],
          f"{oid_a} vs {oid}")
    check("入参隔离：payload 事后改不反写队列",
          record(store, oid_a)["payload"] == {"n": 1},
          brief(record(store, oid_a)["payload"]))
    oid_b = outbox.enqueue(store, "audit", {"n": 1})
    check("无 event_id：同 kind/payload 重复入队不去重",
          oid_b not in (oid, oid_a) and outbox.pending_count(store) == 3,
          f"count={outbox.pending_count(store)}")

    before_bad = store.snapshot()
    raised = False
    try:
        outbox.enqueue(store, "   ", {})
    except ValueError:
        raised = True
    check("enqueue：空 kind → ValueError，零写入",
          raised and store.snapshot() == before_bad, brief(store.snapshot()["typed_data"]))


# ----------------------------------------------------------
# 2. claim：不重复取 / 到期过滤
# ----------------------------------------------------------
def test_claim() -> None:
    print("-- claim --")
    store = StateStore()
    ids = [outbox.enqueue(store, "event_apply", {"i": i}, event_id=f"evt-{i}")
           for i in range(3)]

    claimed = outbox.claim(store, limit=2)
    claimed_ids = [r.get("outbox_id") for r in claimed]
    check("claim：最多取 limit 条，全部标 in_flight",
          len(claimed) == 2
          and all(r.get("status") == outbox.STATUS_IN_FLIGHT for r in claimed)
          and all(status_of(store, i) == outbox.STATUS_IN_FLIGHT
                  for i in claimed_ids),
          brief(claimed))
    check("claim：不重复取（两批 id 无交集，总共 3 条且状态正确）",
          len(set(claimed_ids)) == 2
          and outbox.pending_count(store) == 1,
          f"first={claimed_ids} pending={outbox.pending_count(store)}")

    rest = outbox.claim(store, limit=10)
    rest_ids = [r.get("outbox_id") for r in rest]
    check("claim：第二批只取剩下的 pending",
          len(rest) == 1 and rest_ids[0] not in claimed_ids
          and status_of(store, rest_ids[0]) == outbox.STATUS_IN_FLIGHT,
          f"rest={rest_ids}")
    check("claim：取空后 pending_count=0",
          outbox.pending_count(store) == 0, repr(outbox.pending_count(store)))

    before = store.snapshot()
    check("claim：无到期记录 → [] 且零写入",
          outbox.claim(store, limit=10) == [] and store.snapshot() == before,
          brief(store.snapshot()["typed_data"]))
    check("claim：limit<=0 → [] 且零写入",
          outbox.claim(store, limit=0) == [] and store.snapshot() == before,
          brief(store.snapshot()["typed_data"]))

    empty = StateStore()
    check("claim：空队列 → [] 且不注册类型、不写",
          outbox.claim(empty) == [] and typed(empty) == {},
          brief(typed(empty)))


# ----------------------------------------------------------
# 3. ack：投递后不再取
# ----------------------------------------------------------
def test_ack() -> None:
    print("-- ack --")
    store = StateStore()
    oid = outbox.enqueue(store, "event_apply", {"x": 1}, event_id="evt-ack")
    outbox.claim(store, limit=1)

    check("ack：返回 True 且状态→delivered",
          outbox.ack(store, oid) is True
          and status_of(store, oid) == outbox.STATUS_DELIVERED,
          brief(record(store, oid)))
    check("ack：delivered 后不再被 claim、pending_count=0",
          outbox.claim(store, limit=10) == [] and outbox.pending_count(store) == 0,
          brief(record(store, oid)))

    before = store.snapshot()
    check("ack：重复 ack 幂等 True 且零写入",
          outbox.ack(store, oid) is True and store.snapshot() == before,
          brief(store.snapshot()["typed_data"]))
    check("ack：不存在 → False",
          outbox.ack(store, "obx_missing") is False,
          repr(outbox.ack(store, "obx_missing")))

    dead = outbox.enqueue(store, "audit", {"x": 2}, event_id="evt-dead")
    for i in range(outbox.MAX_ATTEMPTS):
        outbox.fail(store, dead, f"boom-{i}")
    before_dead = store.snapshot()
    check("ack：dead 记录 → False 且零写入、不复活",
          outbox.ack(store, dead) is False
          and status_of(store, dead) == outbox.STATUS_DEAD
          and store.snapshot() == before_dead,
          brief(record(store, dead)))

    pending = outbox.enqueue(store, "audit", {"x": 3}, event_id="evt-ack-direct")
    check("ack：未 claim 的 pending 也能直接确认（幂等确认面）",
          outbox.ack(store, pending) is True
          and status_of(store, pending) == outbox.STATUS_DELIVERED,
          brief(record(store, pending)))


# ----------------------------------------------------------
# 4. fail：重试 / 退避 / 超限 dead
# ----------------------------------------------------------
def test_fail_retry_dead() -> None:
    print("-- fail 重试 / 超限 dead --")
    store = StateStore()
    oid = outbox.enqueue(store, "event_apply", {"x": 1}, event_id="evt-fail")

    check("fail：第一次失败 → attempts=1、回 pending、error 原文",
          outbox.fail(store, oid, "boom-1") is True
          and status_of(store, oid) == outbox.STATUS_PENDING
          and record(store, oid)["attempts"] == 1
          and record(store, oid)["error"] == "boom-1",
          brief(record(store, oid)))
    check("fail：pending_count 仍计 1", outbox.pending_count(store) == 1,
          repr(outbox.pending_count(store)))

    retried = outbox.claim(store, limit=1)
    check("fail 后 retry_after=0：可立即再次 claim",
          len(retried) == 1 and retried[0]["outbox_id"] == oid,
          brief(retried))

    check("fail：第二次失败 → attempts=2、回 pending",
          outbox.fail(store, oid, "boom-2") is True
          and status_of(store, oid) == outbox.STATUS_PENDING
          and record(store, oid)["attempts"] == 2,
          brief(record(store, oid)))
    outbox.claim(store, limit=1)
    check("fail：第三次失败（达到 MAX_ATTEMPTS）→ dead",
          outbox.fail(store, oid, "boom-3") is True
          and status_of(store, oid) == outbox.STATUS_DEAD
          and record(store, oid)["attempts"] == outbox.MAX_ATTEMPTS,
          brief(record(store, oid)))
    check("fail：dead 不再被 claim、pending_count=0",
          outbox.claim(store, limit=10) == [] and outbox.pending_count(store) == 0,
          brief(record(store, oid)))
    before_dead = store.snapshot()
    check("fail：dead 再 fail → False 且零写入（不复活）",
          outbox.fail(store, oid, "again") is False
          and store.snapshot() == before_dead,
          brief(store.snapshot()["typed_data"]))

    # retry_after 退避：pending 但未到期 → claim 取不到；pending_count 仍含。
    backoff = outbox.enqueue(store, "audit", {"x": 2}, event_id="evt-backoff")
    check("fail：retry_after=3600 → 回 pending",
          outbox.fail(store, backoff, "later", retry_after=3600) is True
          and status_of(store, backoff) == outbox.STATUS_PENDING,
          brief(record(store, backoff)))
    check("fail：退避未到期 → claim 取不到，但 pending_count 仍计",
          outbox.claim(store, limit=10) == [] and outbox.pending_count(store) == 1,
          f"pending={outbox.pending_count(store)}")
    negative_retry = outbox.fail(store, backoff, "neg", retry_after=-5)
    claimed_backoff = [r["outbox_id"] for r in outbox.claim(store, limit=10)]
    check("fail：retry_after 负数按 0 处理（立即可取）",
          negative_retry is True and claimed_backoff == [backoff],
          f"claimed={claimed_backoff} rec={brief(record(store, backoff))}")

    delivered = outbox.enqueue(store, "audit", {"x": 3}, event_id="evt-delivered")
    outbox.ack(store, delivered)
    before_delivered = store.snapshot()
    check("fail：delivered 记录 → False 且零写入",
          outbox.fail(store, delivered, "nope") is False
          and store.snapshot() == before_delivered,
          brief(store.snapshot()["typed_data"]))

    long_error = "错" * (outbox.ERROR_LIMIT + 100)
    trunc = outbox.enqueue(store, "audit", {"x": 4}, event_id="evt-longerr")
    outbox.fail(store, trunc, long_error)
    check("fail：error 原文超长只截断到 ERROR_LIMIT",
          len(record(store, trunc)["error"]) == outbox.ERROR_LIMIT,
          f"len={len(record(store, trunc)['error'])}")


# ----------------------------------------------------------
# 5. 事务回滚
# ----------------------------------------------------------
def test_transaction_rollback() -> None:
    print("-- 事务回滚 --")
    # 5.1 enqueue：set_data 抛错 → 记录不落，typed_data 回到进入前。
    store = StateStore()
    original = store.set_data

    def boom(*_args, **_kwargs):
        raise RuntimeError("enqueue boom")

    store.set_data = boom
    raised = False
    try:
        outbox.enqueue(store, "event_apply", {"x": 1}, event_id="evt-rb-enqueue")
    except RuntimeError:
        raised = True
    finally:
        store.set_data = original
    outbox_typed = typed(store).get(outbox.STATE_TYPE) or {}
    check("回滚：enqueue 抛错原样上抛",
          raised, f"raised={raised}")
    check("回滚：enqueue 半写不落（无记录、pending_count=0）",
          outbox_typed == {} and outbox.pending_count(store) == 0,
          brief(outbox_typed))
    check("回滚：enqueue 后事务已清、同一 event_id 可重试成功",
          outbox.enqueue(store, "event_apply", {"x": 1},
                         event_id="evt-rb-enqueue").startswith("obx_")
          and outbox.pending_count(store) == 1,
          repr(outbox.pending_count(store)))

    # 5.2 claim：两条 pending，第二条 set_data 抛错 → 第一条也退回 pending。
    store2 = StateStore()
    ids = [outbox.enqueue(store2, "event_apply", {"i": i}, event_id=f"evt-c{i}")
           for i in range(2)]
    before_typed = typed(store2)
    original2 = store2.set_data
    calls = {"n": 0}

    def boom_second(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise RuntimeError("claim boom")
        return original2(*args, **kwargs)

    store2.set_data = boom_second
    raised2 = False
    try:
        outbox.claim(store2, limit=10)
    except RuntimeError:
        raised2 = True
    finally:
        store2.set_data = original2
    check("回滚：claim 半批抛错原样上抛",
          raised2 and calls["n"] >= 2, f"raised={raised2} calls={calls['n']}")
    check("回滚：claim 半批写入整体退回（两条仍 pending、无 in_flight）",
          all(status_of(store2, i) == outbox.STATUS_PENDING for i in ids)
          and outbox.pending_count(store2) == 2,
          f"statuses={[status_of(store2, i) for i in ids]}")
    check("回滚：typed_data 逐字回到 claim 进入前",
          typed(store2) == before_typed, brief(typed(store2)))
    check("回滚：claim 后可正常重取（事务标记已清）",
          {r["outbox_id"] for r in outbox.claim(store2, limit=10)} == set(ids),
          f"ids={ids}")

    # 5.3 ack：set_data 抛错 → 仍 in_flight，不落 delivered。
    store3 = StateStore()
    oid = outbox.enqueue(store3, "event_apply", {"x": 1}, event_id="evt-rb-ack")
    outbox.claim(store3, limit=1)
    before_ack = typed(store3)
    original3 = store3.set_data

    def boom_ack(*_args, **_kwargs):
        raise RuntimeError("ack boom")

    store3.set_data = boom_ack
    raised3 = False
    try:
        outbox.ack(store3, oid)
    except RuntimeError:
        raised3 = True
    finally:
        store3.set_data = original3
    check("回滚：ack 抛错原样上抛且状态仍 in_flight、typed_data 不变",
          raised3
          and status_of(store3, oid) == outbox.STATUS_IN_FLIGHT
          and typed(store3) == before_ack,
          f"raised={raised3} status={status_of(store3, oid)}")


# ----------------------------------------------------------
# 6. 不 import main / KP
# ----------------------------------------------------------
def test_no_main_kp() -> None:
    print("-- 边界：不 import main / KP --")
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
    check("源码只 import 标准库（time/uuid），无 main/KP/coc/engine",
          roots <= {"__future__", "time", "uuid"}
          and not any(name.startswith(("coc.kp", "kp", "main"))
                      for name in imported),
          f"imports={sorted(imported)}")


def main() -> int:
    print("outbox 队列骨架测试：")
    test_enqueue_dedupe()
    test_claim()
    test_ack()
    test_fail_retry_dead()
    test_transaction_rollback()
    test_no_main_kp()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
