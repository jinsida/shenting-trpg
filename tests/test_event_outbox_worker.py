# -*- coding: utf-8 -*-
"""outbox 单轮 drain worker 测试（2026-12-13）

  1. 成功 ack：handler 收到 in_flight 记录副本，成功后 status→delivered；
  2. handler 抛错 → fail / 重试（attempts+1、error 记类型+原文、下一轮可再取）；
  3. 连续 3 次失败 → dead（MAX_ATTEMPTS），dead 不再被 claim；
  4. 半批成功/失败：一轮里 ack / 抛错 fail / 返回 False fail 三种混跑；
  5. limit<=0 / 空队列 / 非法 handler 的零写入边界；
  6. 不吞异常 + 全走事务：基础设施异常原样上抛、ack 半写回滚、事务标记清掉；
  7. 不 import main / KP / event_apply / game_loop / threading（AST + 运行时双查）。

运行：``python -B tests/test_event_outbox_worker.py``
只依赖 ``coc.event_outbox_worker`` / ``coc.event_outbox`` / ``engine.state_store``；
不装配引擎、不联网、不写存档/日志、不起线程、不碰端口。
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
import coc.event_outbox_worker as worker  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
WORKER_FILE = ROOT / "coc" / "event_outbox_worker.py"
FORBIDDEN_ROOTS = {"main"}
FORBIDDEN_PREFIXES = ("coc.kp", "kp_")
# 运行时只查「业务禁用面」：threading 会被 engine.state_store 自己 import（RLock），
# 不能拿它证明 worker 起线程；worker 源码的 import 集合另行用 AST 卡死。
RUNTIME_FORBIDDEN_MODULES = ("coc.event_apply", "engine.game_loop")
AST_FORBIDDEN_MODULES = RUNTIME_FORBIDDEN_MODULES + ("threading",)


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


def enqueue(store: StateStore, i: int, kind: str = "event_apply") -> str:
    return outbox.enqueue(store, kind, {"i": i}, event_id=f"evt-{i}")


def zero() -> dict:
    return {"claimed": 0, "acked": 0, "failed": 0, "dead": 0}


# ----------------------------------------------------------
# 1. 成功 ack
# ----------------------------------------------------------
def test_success_ack() -> None:
    print("-- 成功 ack --")
    store = StateStore()
    ids = [enqueue(store, i) for i in range(2)]
    seen: list[dict] = []

    def handler(rec):
        seen.append(rec)
        return True if rec["payload"]["i"] == 0 else None

    result = worker.drain_once(store, handler)
    check("成功 ack：claimed=2 / acked=2 / failed=0 / dead=0",
          result == {"claimed": 2, "acked": 2, "failed": 0, "dead": 0},
          brief(result))
    check("成功 ack：两条都 → delivered、pending_count=0",
          all(status_of(store, oid) == outbox.STATUS_DELIVERED for oid in ids)
          and outbox.pending_count(store) == 0,
          f"statuses={[status_of(store, oid) for oid in ids]}")
    check("成功 ack：handler 收到 claim 的 in_flight 副本（id/kind/payload 对得上）",
          len(seen) == 2
          and all(r.get("status") == outbox.STATUS_IN_FLIGHT for r in seen)
          and all(r.get("kind") == "event_apply" for r in seen)
          and sorted(r["payload"]["i"] for r in seen) == [0, 1]
          and {r["outbox_id"] for r in seen} == set(ids),
          brief(seen))
    check("成功 ack：handler 返回 True / None 都算成功（只有显式 False 才 fail）",
          outbox.pending_count(store) == 0, brief(typed(store)))

    second = worker.drain_once(store, handler)
    check("成功 ack：第二轮无到期记录 → 四计数全 0，handler 不再被调",
          second == zero() and len(seen) == 2, brief(second))

    # handler 改 record 不反写队列（claim 返回的是副本）
    store2 = StateStore()
    oid = enqueue(store2, 7)

    def mutating(rec):
        rec["status"] = "hacked"
        rec["payload"]["mutated"] = True
        return None

    worker.drain_once(store2, mutating)
    stored = record(store2, oid)
    check("成功 ack：handler 改 record 不反写队列（payload 仍是原样）",
          stored["status"] == outbox.STATUS_DELIVERED
          and stored["payload"] == {"i": 7},
          brief(stored))


# ----------------------------------------------------------
# 2. handler 抛错 → fail / 重试
# ----------------------------------------------------------
def test_exception_fail_retry() -> None:
    print("-- handler 抛错 → fail / 重试 --")
    store = StateStore()
    oid = enqueue(store, 1)

    def boom(_rec):
        raise RuntimeError("boom-原文")

    result = worker.drain_once(store, boom)
    rec = record(store, oid)
    check("抛错 fail：claimed=1 / failed=1 / acked=0 / dead=0",
          result == {"claimed": 1, "acked": 0, "failed": 1, "dead": 0},
          brief(result))
    check("抛错 fail：状态回 pending、attempts=1",
          rec["status"] == outbox.STATUS_PENDING and rec["attempts"] == 1,
          brief(rec))
    check("抛错 fail：error 记「异常类型 + 原文」，不吞",
          rec["error"] == "RuntimeError: boom-原文", repr(rec.get("error")))

    result2 = worker.drain_once(store, lambda _rec: None)
    rec2 = record(store, oid)
    check("抛错后重试：下一轮可再 claim，成功 ack",
          result2 == {"claimed": 1, "acked": 1, "failed": 0, "dead": 0}
          and rec2["status"] == outbox.STATUS_DELIVERED,
          f"result={brief(result2)} rec={brief(rec2)}")
    check("抛错后重试：ack 清空 error（attempts 历史保留）",
          rec2["error"] == "" and rec2["attempts"] == 1,
          brief(rec2))


# ----------------------------------------------------------
# 3. 3 次失败 → dead
# ----------------------------------------------------------
def test_three_failures_dead() -> None:
    print("-- 3 次失败 → dead --")
    store = StateStore()
    oid = enqueue(store, 2)
    calls = {"n": 0}

    def always_boom(_rec):
        calls["n"] += 1
        raise RuntimeError(f"boom-{calls['n']}")

    first = worker.drain_once(store, always_boom)
    second = worker.drain_once(store, always_boom)
    check("第 1/2 次失败：failed=1、dead=0、状态仍 pending",
          first == {"claimed": 1, "acked": 0, "failed": 1, "dead": 0}
          and second == first
          and status_of(store, oid) == outbox.STATUS_PENDING,
          f"first={brief(first)} second={brief(second)}")
    check("第 1/2 次失败：attempts 依次为 1、2",
          calls["n"] == 2, repr(calls["n"]))

    third = worker.drain_once(store, always_boom)
    rec = record(store, oid)
    check("第 3 次失败（达到 MAX_ATTEMPTS）：dead=1、failed=0",
          third == {"claimed": 1, "acked": 0, "failed": 0, "dead": 1},
          brief(third))
    check("第 3 次失败：状态 dead、attempts=MAX_ATTEMPTS、error=第 3 次原文",
          rec["status"] == outbox.STATUS_DEAD
          and rec["attempts"] == outbox.MAX_ATTEMPTS
          and rec["error"] == "RuntimeError: boom-3",
          brief(rec))

    after = worker.drain_once(store, always_boom)
    check("dead 不再被 claim：claimed=0、handler 不再被调",
          after == zero() and calls["n"] == 3, brief(after))


# ----------------------------------------------------------
# 4. 半批成功 / 失败
# ----------------------------------------------------------
def test_half_batch() -> None:
    print("-- 半批成功 / 失败 --")
    store = StateStore()
    ids = [enqueue(store, i) for i in range(3)]

    def mixed(rec):
        i = rec["payload"]["i"]
        if i == 0:
            return None
        if i == 1:
            raise ValueError("半批-失败")
        return False

    result = worker.drain_once(store, mixed)
    statuses = [status_of(store, oid) for oid in ids]
    check("半批：claimed=3 / acked=1 / failed=2 / dead=0",
          result == {"claimed": 3, "acked": 1, "failed": 2, "dead": 0},
          brief(result))
    check("半批：成功→delivered；抛错/False→pending（可重试）",
          statuses == [outbox.STATUS_DELIVERED,
                       outbox.STATUS_PENDING,
                       outbox.STATUS_PENDING],
          f"statuses={statuses}")
    check("半批：两条失败各记一次 attempts=1",
          record(store, ids[1])["attempts"] == 1
          and record(store, ids[2])["attempts"] == 1,
          f"attempts={[record(store, i)['attempts'] for i in ids]}")
    check("半批：抛错记类型+原文，返回 False 记固定文案",
          record(store, ids[1])["error"] == "ValueError: 半批-失败"
          and record(store, ids[2])["error"] == worker.RETURN_FALSE_ERROR,
          f"errors={[record(store, i)['error'] for i in ids]}")
    check("半批：成功那条不背失败 error",
          record(store, ids[0])["error"] == "",
          repr(record(store, ids[0])["error"]))

    retried = worker.drain_once(store, lambda _rec: None)
    check("半批失败的两条下一轮可重取并 ack",
          retried == {"claimed": 2, "acked": 2, "failed": 0, "dead": 0}
          and outbox.pending_count(store) == 0,
          f"retried={brief(retried)} pending={outbox.pending_count(store)}")


# ----------------------------------------------------------
# 5. limit / 空队列 / 非法 handler 的零写入边界
# ----------------------------------------------------------
def test_limits_and_zero_write() -> None:
    print("-- limit / 零写入边界 --")
    empty = StateStore()
    called: list[dict] = []
    result = worker.drain_once(empty, lambda rec: called.append(rec))
    check("空队列：四计数全 0，handler 不调，零写入（不注册类型）",
          result == zero() and called == [] and typed(empty) == {},
          f"result={brief(result)} typed={brief(typed(empty))}")

    store = StateStore()
    ids = [enqueue(store, i) for i in range(3)]
    before = store.snapshot()
    result0 = worker.drain_once(store, lambda _rec: None, limit=0)
    check("limit=0：四计数全 0、零写入、一条都不 claim",
          result0 == zero() and store.snapshot() == before
          and outbox.pending_count(store) == 3,
          f"result={brief(result0)}")

    result1 = worker.drain_once(store, lambda _rec: None, limit=1)
    check("limit=1：只 claim 一条，其余仍 pending",
          result1 == {"claimed": 1, "acked": 1, "failed": 0, "dead": 0}
          and outbox.pending_count(store) == 2,
          f"result={brief(result1)} pending={outbox.pending_count(store)}")

    rest = worker.drain_once(store, lambda _rec: None, limit=10)
    check("limit 大于剩余：只 claim 剩下的 2 条",
          rest == {"claimed": 2, "acked": 2, "failed": 0, "dead": 0},
          brief(rest))

    bad = StateStore()
    oid = enqueue(bad, 9)
    before_bad = bad.snapshot()
    raised = False
    try:
        worker.drain_once(bad, "not-callable")  # type: ignore[arg-type]
    except TypeError:
        raised = True
    check("handler 不可调用 → TypeError，且在 claim 之前（零写入、仍 pending）",
          raised and bad.snapshot() == before_bad
          and status_of(bad, oid) == outbox.STATUS_PENDING,
          f"raised={raised} status={status_of(bad, oid)}")
    check("limit=1 后剩余 id 没被误 ack",
          all(status_of(store, i) == outbox.STATUS_DELIVERED for i in ids),
          f"statuses={[status_of(store, i) for i in ids]}")


# ----------------------------------------------------------
# 6. 不吞异常 + 全走事务
# ----------------------------------------------------------
def test_not_swallow_and_transaction() -> None:
    print("-- 不吞异常 / 全走事务 --")
    # 6.1 正常一轮：每次 set_data 都必须发生在 StateStore 事务内。
    store = StateStore()
    enqueue(store, 0)
    enqueue(store, 1)
    flags: list[bool] = []
    original = store.set_data

    def watched(*args, **kwargs):
        flags.append(bool(getattr(store, "_in_transaction", False)))
        return original(*args, **kwargs)

    store.set_data = watched

    def half(_rec):
        return False

    try:
        result = worker.drain_once(store, half)
    finally:
        store.set_data = original
    check("全走事务：drain 期间每次 set_data 都在 transaction() 内",
          bool(flags) and all(flags),
          f"flags={flags}")
    check("全走事务：本轮 claimed=2 / failed=2（写入全部提交，无半写）",
          result == {"claimed": 2, "acked": 0, "failed": 2, "dead": 0},
          brief(result))

    # 6.2 ack 的 set_data 抛错：原样上抛，ack 整笔回滚（记录仍 in_flight）。
    store2 = StateStore()
    oid = enqueue(store2, 5)
    before_claim = typed(store2)
    original2 = store2.set_data
    calls = {"n": 0}

    def boom_second(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 2:          # 第 1 次是 claim，第 2 次是 ack
            raise RuntimeError("ack-setdata-boom")
        return original2(*args, **kwargs)

    store2.set_data = boom_second
    raised = False
    try:
        worker.drain_once(store2, lambda _rec: None)
    except RuntimeError as exc:
        raised = "ack-setdata-boom" in str(exc)
    finally:
        store2.set_data = original2

    rec = record(store2, oid)
    check("不吞异常：ack 写入抛错原样上抛（类型/原文不被改写）",
          raised and calls["n"] >= 2, f"raised={raised} calls={calls['n']}")
    check("全走事务：ack 半写回滚——记录仍 in_flight、未 delivered",
          rec["status"] == outbox.STATUS_IN_FLIGHT
          and rec["delivered_at"] == 0.0 and rec["error"] == "",
          brief(rec))
    check("全走事务：claim 的写入在回滚点之前已提交（pending → in_flight）",
          rec["status"] != before_claim["outbox"][oid]["status"],
          f"before={before_claim['outbox'][oid]['status']} after={rec['status']}")
    check("全走事务：回滚后事务标记已清（同一记录可正常 ack）",
          outbox.ack(store2, oid) is True
          and status_of(store2, oid) == outbox.STATUS_DELIVERED,
          brief(record(store2, oid)))


# ----------------------------------------------------------
# 7. 不 import main / KP / apply / 线程
# ----------------------------------------------------------
def test_no_main_kp_threads() -> None:
    print("-- 边界：不 import main / KP / apply / 线程 --")
    new_modules = set(sys.modules) - _MODULES_BEFORE_IMPORT
    forbidden_hits = sorted(
        name for name in new_modules
        if name.split(".")[0] in FORBIDDEN_ROOTS
        or name.startswith(FORBIDDEN_PREFIXES)
        or any(name == m or name.startswith(m + ".") for m in RUNTIME_FORBIDDEN_MODULES)
    )
    check("运行时未 import main / KP / event_apply / game_loop", not forbidden_hits,
          f"new={forbidden_hits}")

    tree = ast.parse(WORKER_FILE.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * int(node.level or 0)
            if node.module:
                imported.append(prefix + node.module)
            else:
                # ``from . import event_outbox`` → 记成 ".event_outbox"
                imported.extend(prefix + alias.name for alias in node.names)
    check("源码 import 集合恰为 {__future__, .event_outbox}",
          set(imported) == {"__future__", ".event_outbox"},
          f"imports={sorted(imported)}")
    check("源码无 main / KP / event_apply / game_loop / threading import",
          not any(
              name.split(".")[0] in FORBIDDEN_ROOTS
              or name.startswith(FORBIDDEN_PREFIXES)
              or any(name.endswith(m) or m in name for m in AST_FORBIDDEN_MODULES)
              for name in imported
          ),
          f"imports={sorted(imported)}")


def main() -> int:
    print("outbox 单轮 drain worker 测试：")
    test_success_ack()
    test_exception_fail_retry()
    test_three_failures_dead()
    test_half_batch()
    test_limits_and_zero_write()
    test_not_swallow_and_transaction()
    test_no_main_kp_threads()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
