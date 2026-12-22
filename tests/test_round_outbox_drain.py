# -*- coding: utf-8 -*-
"""回合末 outbox drain 测试（2026-12-13）
=========================================


覆盖
----
1. 开关判读：缺省 / 0 → 关，1 → 开，其他值 → 关（只认 1）；
2. 开关 0：回合末 helper 不 drain（worker 零调用、pending 原样、零 trace）；
3. 开关 1：HP 事件 pending → delivered（claim 1 / ack 1、handler no-op 不写状态）；
4. drain 抛异常：helper 不向上抛，只 trace 类型 + 原文（回合主流程不受影响）；
5. 开关 1 但空队列：四计数全 0，不炸；
6. 接线：``_process_round_s1`` 在 pre_persist 之后调用 ``_drain_round_outbox``。

运行：``python -X utf8 -B tests/test_round_outbox_drain.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：OUTBOX_DRAIN 缺省 0；关态不 import worker、零写入；删除本测试/
  开关即退场。
· 分工原则：handler no-op——事件只作审计，drain 不写业务状态；worker 只搬队列。
· 有序度：drain 失败只 trace，不阻断回合；不新建线程 / 定时器。
· 完成 = 物理闭环：用 outbox 的 pending/delivered 读数证伪「已 drain」，
  不信任单端调用。
· 剃刀原理：纯测试，不新增生产模块/配置；不跑 30、不碰 8000。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine.game_loop as game_loop  # noqa: E402  被测回合收尾接线
import coc.event_apply as event_apply  # noqa: E402  造 HP 事件（仅测试）
import coc.event_outbox as event_outbox  # noqa: E402  只读 pending/记录
import coc.event_outbox_worker as worker  # noqa: E402  被 helper 调用；测试可替换
from coc.rules_engine import RulesEngine  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENV = game_loop.OUTBOX_DRAIN_ENV
OUTBOX_TYPE = event_outbox.STATE_TYPE
GAME_LOOP_FILE = ROOT / "engine" / "game_loop.py"


# ============================================================
# 基础工具
# ============================================================
def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else "  " + detail))


def brief(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)[:300]
    except (TypeError, ValueError):
        return str(value)[:300]


class Switch:
    """临时改 ``OUTBOX_DRAIN``；退出时恢复原值（含未设置）。"""

    def __init__(self, value: str | None) -> None:
        self.value = value

    def __enter__(self):
        self.old = os.environ.get(ENV)
        if self.value is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = self.value
        return self

    def __exit__(self, *_exc):
        if self.old is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = self.old
        return False


class Trace:
    """记录 trace(source, kind, content) 调用（模拟 ModuleBus.trace）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, source: str, kind: str, content: str) -> None:
        self.calls.append((str(source), str(kind), str(content)))


def seeded(hp: int = 10, hp_max: int = 12):
    """PC + 真实规则引擎（HP 仍只经 ``rules.set_hp`` 写）。"""
    store = StateStore()
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max}},
        source="test")
    rules = RulesEngine()
    rules.setup_tools(ToolGateway(), store)
    return store, pc, rules


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def outbox_records(store: StateStore) -> dict[str, dict]:
    table = ((store.snapshot().get("typed_data") or {}).get(OUTBOX_TYPE) or {})
    return {str(k): v for k, v in table.items() if isinstance(v, dict)}


def enqueue_hp_event(store: StateStore, rules, delta: int = -3,
                     event_id: str = "round-drain:hp:1") -> str:
    """与 HP 工具同形：change_hp 事件经 apply 入 outbox（同事务）。"""
    result = event_apply.apply_event(
        store,
        {"type": "change_hp", "delta": delta, "event_id": event_id},
        round_no=1, rules=rules, enqueue=True)
    if not (result.get("ok") and result.get("applied")):
        raise AssertionError(f"HP 事件造样失败：{result}")
    return event_id


# ============================================================
# 1. 开关判读
# ============================================================
def test_switch() -> None:
    print("-- 开关判读 --")
    with Switch(None):
        check("缺省未设置 → 关（0）", game_loop.outbox_drain_enabled() is False)
    with Switch("0"):
        check("显式 0 → 关", game_loop.outbox_drain_enabled() is False)
    with Switch("1"):
        check("显式 1 → 开", game_loop.outbox_drain_enabled() is True)
    with Switch("true"):
        check("非 1 值 → 关（只认 1）",
              game_loop.outbox_drain_enabled() is False)


# ============================================================
# 2. 开关 0：不 drain
# ============================================================
def test_switch_off_no_drain() -> None:
    print("-- 开关 0：不 drain --")
    store, pc, rules = seeded()
    enqueue_hp_event(store, rules)
    before = store.snapshot()
    calls: list[dict] = []
    original = worker.drain_once

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    trace = Trace()
    worker.drain_once = spy
    try:
        with Switch("0"):
            result = game_loop._drain_round_outbox(store, trace)
    finally:
        worker.drain_once = original

    check("开关 0：helper 直接返回 {}（未调用 worker）",
          result == {} and calls == [], f"result={brief(result)} calls={calls}")
    check("开关 0：pending 原样、状态未变（零写入）",
          event_outbox.pending_count(store) == 1
          and store.snapshot() == before,
          f"pending={event_outbox.pending_count(store)}")
    check("开关 0：零 trace", trace.calls == [], brief(trace.calls))
    check("开关 0：HP 未被 drain 触碰", hp_of(store, pc) == 7,
          f"hp={hp_of(store, pc)}")


# ============================================================
# 3. 开关 1：pending → delivered
# ============================================================
def test_switch_on_drains() -> None:
    print("-- 开关 1：pending → delivered --")
    store, pc, rules = seeded()
    enqueue_hp_event(store, rules)
    record = next(iter(outbox_records(store).values()), {})
    oid = str(record.get("outbox_id") or "")

    trace = Trace()
    with Switch("1"):
        result = game_loop._drain_round_outbox(store, trace)

    check("开关 1：claimed=1 / acked=1 / failed=0 / dead=0",
          result == {"claimed": 1, "acked": 1, "failed": 0, "dead": 0},
          brief(result))
    check("开关 1：pending=0、记录终态 delivered / delivered_at>0",
          event_outbox.pending_count(store) == 0
          and outbox_records(store).get(oid, {}).get("status") == "delivered"
          and float(outbox_records(store)[oid].get("delivered_at") or 0.0) > 0.0,
          brief(outbox_records(store).get(oid)))
    check("开关 1：handler no-op——HP 不变（7）",
          hp_of(store, pc) == 7, f"hp={hp_of(store, pc)}")
    check("开关 1：成功计数进 trace（outbox_drain）",
          any(kind == "outbox_drain" for _src, kind, _txt in trace.calls),
          brief(trace.calls))

    with Switch("1"):
        empty = game_loop._drain_round_outbox(store, Trace())
    check("开关 1 空队列：四计数全 0、不炸",
          empty == {"claimed": 0, "acked": 0, "failed": 0, "dead": 0},
          brief(empty))


# ============================================================
# 4. drain 异常：不炸回合，只 trace
# ============================================================
def test_drain_exception_not_fatal() -> None:
    print("-- drain 异常不炸 --")
    store, pc, rules = seeded()
    enqueue_hp_event(store, rules)
    original = worker.drain_once

    def boom(*_args, **_kwargs):
        raise RuntimeError("drain-boom-原文")

    trace = Trace()
    worker.drain_once = boom
    raised = None
    try:
        with Switch("1"):
            result = game_loop._drain_round_outbox(store, trace)
    except BaseException as exc:        # noqa: BLE001 - 测试判据：不得有异常逃出
        raised = exc
    finally:
        worker.drain_once = original

    check("drain 异常：helper 不向上抛（回合主流程可继续）",
          raised is None and result == {},
          f"raised={type(raised).__name__ if raised else None} result={brief(result)}")
    check("drain 异常：trace 一条 warn，含异常类型 + 原文",
          len(trace.calls) == 1
          and trace.calls[0][0] == "engine" and trace.calls[0][1] == "warn"
          and "RuntimeError" in trace.calls[0][2]
          and "drain-boom-原文" in trace.calls[0][2],
          brief(trace.calls))
    check("drain 异常：状态未被半写（pending=1、HP=7）",
          event_outbox.pending_count(store) == 1 and hp_of(store, pc) == 7,
          f"pending={event_outbox.pending_count(store)} hp={hp_of(store, pc)}")


# ============================================================
# 5. 接线：回合收尾调用 helper
# ============================================================
def test_wiring() -> None:
    print("-- 接线 --")
    src = GAME_LOOP_FILE.read_text(encoding="utf-8")
    call = "_drain_round_outbox(self.state, self.bus.trace)"
    pre_persist = 'async for _ev in self._run_stage_hooks("pre_persist", _ctx)'
    history_gate = "            if not is_start:"
    check("源码含回合收尾调用 _drain_round_outbox",
          src.count(call) == 1, f"count={src.count(call)}")
    check("调用位置在 pre_persist 之后、history 落地之前",
          -1 < src.find(pre_persist) < src.find(call) < src.find(history_gate),
          f"pre={src.find(pre_persist)} call={src.find(call)} "
          f"history={src.find(history_gate)}")


def main() -> int:
    print("回合末 outbox drain：")
    test_switch()
    test_switch_off_no_drain()
    test_switch_on_drains()
    test_drain_exception_not_fatal()
    test_wiring()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
