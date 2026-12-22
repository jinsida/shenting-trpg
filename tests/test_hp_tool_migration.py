# -*- coding: utf-8 -*-
"""HP 工具写路径：`trunk__change_hp` 始终走 resource_change（2026-12-13 迁移；
 删旧直写）
====================================================================


写路径
------
``change_hp`` **只有一条路径**：
构造 ``{"type": "change_hp", "delta": delta, "event_id": "trunk-hp:{round}:{uuid4}"}``
交 ``coc.hp_change.resource_change(state, "hp", delta, source="trunk", ...)``
（统一入口内部再调 ``coc.event_apply.apply_event``；HP 唯一写者仍是
``rules.set_hp``）；每次调用生成唯一 event_id（同轮两次 -3 是两件事）；
apply 失败 → 返回 ``error``，**不回退**（旧直写已删除）；成功 → 与旧路径同格式
（hp_before / hp_after / hp_max / hint）并补记同一条世界事件。

覆盖
----
1. 单一写路径：-3 / +10 clamp / -30 clamp / delta=0 四种输入，HP 与直接
   apply 一致；返回值逐键等于旧四键；apply 收到事件（含唯一 event_id）与
   ``rules``（证明走 owner，不是直写）；世界事件 1 条且 detail 正确；
2. 默认即走 apply：落 ``trunk-hp:`` 幂等标记 + outbox 入队 1 条；
3. apply 失败（返回 ok=False / 抛异常）：返回 error、失败原文保留、
   HP 不动、审计/事件/幂等标记零写入；
4. 幂等键：无显式 id 同轮两次 -3 都生效（HP 10→4）；同一显式 id 重放只应用
   一次（duplicate_event_id）；工具两次 -3 生成两个不同 event_id；
5. 边界：不 import main / engine.game_loop；不碰日志/存档/端口。

运行：``python -X utf8 -B tests/test_hp_tool_migration.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关退场条款（2026-12-13）：默认切换 + 回归绿 + 30 读数后删除旧写路径、
  删除开关、删除测试里的开关分支；本次执行后 HP 只剩 resource_change。
· 唯一写点 / 分工原则：HP 只经 ``rules.set_hp``；统一入口只是「造事件 + 调
  apply」，工具不新增第二条生产写入口（失败不静默退回旧路径）。
· 程序=物理支柱：apply 失败即零写入（apply 自带事务），不做半写兜底。
· 可证伪优先：四种输入的 HP 与返回值逐项对比，任何一条被复跑推翻即可改判。
· 剃刀原理：纯测试，生产路径不 import 它；不新增模块/配置/提示词。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.event_apply as event_apply  # noqa: E402  被测写面（统一入口内部调它）
import coc.event_outbox as event_outbox  # noqa: E402  只读 outbox 入队记录
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import register_trunk_tools  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
RESULT_KEYS = {"hp_before", "hp_after", "hp_max", "hint"}
AUDIT_LIMIT = 100000
EVENT_LIMIT = 100000
HINT = "HP归0即昏迷濒死，请据此叙事。"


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


class SpyApply:
    """把 ``coc.event_apply.apply_event`` 换成记录调用的包装；退出时还原。"""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict] = []

    def __enter__(self):
        self.orig = event_apply.apply_event

        def wrapper(*args, **kwargs):
            self.calls.append({"args": args, "kwargs": kwargs})
            return self.handler(*args, **kwargs)

        event_apply.apply_event = wrapper
        return self

    def __exit__(self, *_exc):
        event_apply.apply_event = self.orig
        return False


def seeded(hp: int = 10, hp_max: int = 12):
    store = StateStore()
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max}},
        source="test")
    return store, pc


def gateway_for(store: StateStore) -> tuple[ToolGateway, RulesEngine]:
    """真实网关 + 真实规则引擎（rules.setup_tools 绑定同一 state）。"""
    gateway = ToolGateway()
    rules = RulesEngine()
    rules.setup_tools(gateway, store)
    register_trunk_tools(gateway, store, rules)
    return gateway, rules


def run(gateway: ToolGateway, args: dict) -> dict:
    return asyncio.run(gateway.execute("trunk__change_hp", args))


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def audit_len(store: StateStore) -> int:
    return len(store.audit_tail(limit=AUDIT_LIMIT))


def event_len(store: StateStore) -> int:
    return len(store.get_events(limit=EVENT_LIMIT))


# ============================================================
# 1. 单一写路径：四种输入 HP 与直接 apply 一致，返回同格式
# ============================================================
def test_single_path_matches_direct_apply() -> None:
    print("-- 单一写路径：HP 与直接 apply 一致 --")
    for delta, expected in ((-3, 7), (10, 12), (-30, 0), (0, 10)):
        reason = f"测试{delta}"
        event = {"type": "change_hp", "delta": delta}
        args = {"delta": delta, "reason": reason}
        if delta < 0:
            # 负 delta 必须举证（双收口）；正 delta/0 不需要。
            args.update({"evidence": f"测试伤害{delta}", "cause": "environment"})

        new_store, new_pc = seeded()
        new_gateway, _new_rules = gateway_for(new_store)
        with SpyApply(event_apply.apply_event) as spy:
            new = run(new_gateway, dict(args))
        new_hp = hp_of(new_store, new_pc)

        apply_store, apply_pc = seeded()
        _apply_gateway, apply_rules = gateway_for(apply_store)
        applied = event_apply.apply_event(
            apply_store, event, round_no=0, rules=apply_rules)
        apply_hp = hp_of(apply_store, apply_pc)

        check(f"change_hp({delta})：工具/直接 apply HP 同为 {expected}",
              new_hp == apply_hp == expected,
              f"new={new_hp} apply={apply_hp} applied={brief(applied)}")
        check(f"change_hp({delta})：返回逐键等于旧工具四键",
              set(new) == RESULT_KEYS and new["hp_before"] == 10
              and new["hp_after"] == expected, brief(new))
        sent = spy.calls[0]["args"][1] if spy.calls else {}
        check(f"change_hp({delta})：apply 被调 1 次且事件/规则正确",
              len(spy.calls) == 1
              and sent.get("type") == "change_hp"
              and sent.get("delta") == delta
              and isinstance(sent.get("event_id"), str)
              and sent["event_id"].startswith("trunk-hp:")
              and spy.calls[0]["kwargs"].get("rules") is not None,
              brief(spy.calls))
        events = new_store.get_events(limit=EVENT_LIMIT)
        check(f"change_hp({delta})：世界事件 1 条且 detail 正确",
              len(events) == 1 and events[0].get("action") == "HP变动"
              and events[0].get("detail") == f"10→{expected}（{reason}）",
              brief(events))
        if delta == 0:
            check("change_hp(0)：apply 按 no-op 接受（applied=False）",
                  applied["ok"] is True and applied["applied"] is False
                  and applied["reason"] == "no_state_change",
                  brief(applied))
        else:
            sent_id = str((sent or {}).get("event_id") or "")
            check(f"change_hp({delta})：apply 按工具显式 id 落标记（证明真走 apply）",
                  new_store.get_data("event_apply", sent_id) is not None,
                  f"event_id={sent_id!r} "
                  f"mark={brief(new_store.get_data('event_apply', sent_id))}")


# ============================================================
# 2. 默认即走 apply（缺省 env 不存在开关）：幂等标记 + outbox
# ============================================================
def test_marks_and_outbox() -> None:
    print("-- 默认：幂等标记 + outbox --")
    store, pc = seeded()
    gateway, _rules = gateway_for(store)
    out = run(gateway, {"delta": -3, "evidence": "缺省对照伤",
                        "cause": "attack", "reason": "缺省对照"})
    marks = store.snapshot()["typed_data"].get("event_apply") or {}
    ids = sorted(k for k in marks if k.startswith("trunk-hp:"))
    outbox = ((store.snapshot()["typed_data"] or {})
              .get(event_outbox.STATE_TYPE) or {})
    check("默认：HP 10→7、返回四键",
          hp_of(store, pc) == 7 and set(out) == RESULT_KEYS,
          f"out={brief(out)} hp={hp_of(store, pc)}")
    check("默认：落 trunk-hp: 幂等标记（真走 apply，不是直写）",
          len(ids) == 1, f"marks={brief(sorted(marks))}")
    check("默认：outbox 入队 1 条（工具不投递，由调用方 drain）",
          len(outbox) == 1, f"outbox={brief(outbox)}")


# ============================================================
# 3. apply 失败：返回 error、不回退、零写入
# ============================================================
def _fail_no_write(case: str, handler) -> dict:
    store, pc = seeded()
    gateway, _rules = gateway_for(store)
    base_audit, base_events = audit_len(store), event_len(store)
    with SpyApply(handler):
        result = run(gateway, {"delta": -3, "evidence": "测试伤害",
                               "cause": "attack", "reason": "测试"})
    audit_delta = audit_len(store) - base_audit
    new_events = store.get_events(limit=EVENT_LIMIT)[base_events:]
    marks = store.snapshot()["typed_data"].get("event_apply") or {}

    check(f"{case}：返回 error（无 hp_after）",
          isinstance(result.get("error"), str) and "hp_after" not in result,
          brief(result))
    check(f"{case}：HP 未写（仍 10）", hp_of(store, pc) == 10,
          f"hp={hp_of(store, pc)}")
    check(f"{case}：零写入（审计/事件/幂等标记全不动）",
          audit_delta == 0 and new_events == [] and not marks,
          f"audit_delta={audit_delta} events={brief(new_events)} "
          f"marks={brief(marks)}")
    return result


def test_apply_failure_no_write() -> None:
    print("-- apply 失败：不直写 --")

    def fail(*_args, **_kwargs):
        return {"ok": False, "applied": False,
                "reason": "apply_error: RuntimeError: boom",
                "event_id": "deadbeef"}

    result = _fail_no_write("apply返回ok=False", fail)
    check("apply返回ok=False：失败原文保留（reason/event_id/error）",
          result.get("reason") == "apply_error: RuntimeError: boom"
          and result.get("event_id") == "deadbeef"
          and "apply_error: RuntimeError: boom" in result.get("error", ""),
          brief(result))

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom-raise")

    result2 = _fail_no_write("apply抛异常", boom)
    check("apply抛异常：原文保留在 error（类名+消息）",
          "RuntimeError: boom-raise" in result2.get("error", ""),
          brief(result2))


# ============================================================
# 4. 幂等键：无 id 每次应用 / 显式 id 只一次 / 工具唯一 id
# ============================================================
def test_idempotency_semantics() -> None:
    print("-- 幂等键：无 id 每次应用 / 显式 id 只一次 --")

    # 4a) 无显式 id：同轮两次同 delta 都生效（HP 10→7→4，减 6）
    store, pc = seeded(hp=10, hp_max=20)
    first = event_apply.apply_event(
        store, {"type": "change_hp", "delta": -3}, round_no=7)
    second = event_apply.apply_event(
        store, {"type": "change_hp", "delta": -3}, round_no=7)
    check("无显式id：同轮两次 -3 都应用，HP 10→4（-6）",
          first["ok"] is True and first["applied"] is True
          and second["ok"] is True and second["applied"] is True
          and hp_of(store, pc) == 4,
          f"first={brief(first)} second={brief(second)} "
          f"hp={hp_of(store, pc)}")
    check("无显式id：两次生成不同 id 且各自落标记",
          first["event_id"] != second["event_id"]
          and all(store.get_data("event_apply", r["event_id"]) is not None
                  for r in (first, second)),
          f"first={first['event_id']} second={second['event_id']}")

    # 4b) 同一显式 id 重放：只应用一次
    store2, pc2 = seeded(hp=10, hp_max=20)
    event = {"type": "change_hp", "delta": -3, "event_id": "explicit-hp-1"}
    first2 = event_apply.apply_event(store2, dict(event), round_no=7)
    snapshot = store2.snapshot()
    second2 = event_apply.apply_event(store2, dict(event), round_no=7)
    check("显式id：首次应用 HP 10→7",
          first2["applied"] is True and hp_of(store2, pc2) == 7,
          brief(first2))
    check("显式id：重放 duplicate_event_id、HP 不变、快照不变",
          second2["ok"] is True and second2["applied"] is False
          and second2["reason"] == "duplicate_event_id"
          and second2["event_id"] == "explicit-hp-1"
          and hp_of(store2, pc2) == 7
          and store2.snapshot() == snapshot,
          f"{brief(second2)} hp={hp_of(store2, pc2)}")

    # 4c) 工具：同轮两次 -3 → HP 减 6，两个不同 event_id
    store3, pc3 = seeded(hp=10, hp_max=20)
    gateway3, _rules3 = gateway_for(store3)
    r1 = run(gateway3, {"delta": -3, "evidence": "第一次受伤",
                        "cause": "attack", "reason": "第一次"})
    r2 = run(gateway3, {"delta": -3, "evidence": "第二次受伤",
                        "cause": "attack", "reason": "第二次"})
    marks = store3.snapshot()["typed_data"].get("event_apply") or {}
    trunk_ids = sorted(k for k in marks if k.startswith("trunk-hp:"))
    check("工具两次 -3 → HP 10→4（-6）",
          r1.get("hp_before") == 10 and r1.get("hp_after") == 7
          and r2.get("hp_before") == 7 and r2.get("hp_after") == 4
          and hp_of(store3, pc3) == 4,
          f"r1={brief(r1)} r2={brief(r2)} hp={hp_of(store3, pc3)}")
    check("工具：每次调用生成不同 event_id（两个标记）",
          len(trunk_ids) == 2 and trunk_ids[0] != trunk_ids[1],
          f"ids={trunk_ids}")


# ============================================================
# 5. 边界
# ============================================================
def test_boundaries() -> None:
    print("-- 边界 --")
    check("运行时未 import main", "main" not in sys.modules)
    check("运行时未 import engine.game_loop",
          "engine.game_loop" not in sys.modules)


def main() -> int:
    print("HP 工具写路径（单一路径，含幂等键修正）：")
    test_single_path_matches_direct_apply()
    test_marks_and_outbox()
    test_apply_failure_no_write()
    test_idempotency_semantics()
    test_boundaries()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
