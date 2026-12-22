# -*- coding: utf-8 -*-
"""HP 端到端：工具 → resource_change → outbox → worker → ack（2026-12-13；
 删旧直写后只剩这条路径）
=====================================================================


链路
----
    trunk__change_hp(-3)
      → hp_change.resource_change(state, "hp", delta, source="trunk", ...)
      → event_apply.apply_event(..., enqueue=True)
      → StateStore 事务：HP + 幂等标记 + outbox(kind=event_applied) 同成
      → event_outbox_worker.drain_once(state, no-op handler)
      → claim → handler → ack(delivered)

覆盖
----
1. 首次 -3：HP 10→7，outbox pending=1（payload 是 change_hp 事件、显式
   ``trunk-hp:`` event_id、与幂等标记一致）；
2. drain_once（no-op handler）：claimed=1 / acked=1 / failed=0 / dead=0，
   delivered=1、pending=0、attempts=0，handler 收到同一 outbox_id，HP 不变；
3. 再 -3：HP 7→4，新 outbox 记录（pending=1、不同 event_id/outbox_id），
   第一条仍 delivered；
4. 边界：不 import main / engine.game_loop；不投递、不起线程、不接 game_loop。

运行：``python -X utf8 -B tests/test_hp_end_to_end.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关退场条款： 删 ``TRUNK_HP_VIA_APPLY`` 与旧直写，工具始终走
  resource_change；旧直写路径的 outbox 对照已随旧路径一起删除。
· 唯一写点 / 分工原则：HP 仍只经 ``rules.set_hp``；outbox 只存事件，worker
  只搬队列，不解释内容。
· 完成 = 物理闭环：状态写入之外，用 outbox 的 pending→delivered 读数证伪
  「已端到端」，不信任单端调用。
· 可证伪优先：HP / pending / delivered / event_id 都是可复跑的客观读数。
· 剃刀原理：纯测试，不新增生产模块/配置/后台线程；不接 game_loop。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.event_outbox as event_outbox  # noqa: E402  只读 pending/记录
import coc.event_outbox_worker as worker  # noqa: E402  单轮 drain（测试注入 no-op）
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import register_trunk_tools  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
RESULT_KEYS = {"hp_before", "hp_after", "hp_max", "hint"}
OUTBOX_TYPE = event_outbox.STATE_TYPE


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


def outbox_records(store: StateStore) -> dict[str, dict]:
    return {
        str(k): v
        for k, v in ((store.snapshot().get("typed_data") or {}).get(OUTBOX_TYPE) or {}).items()
        if isinstance(v, dict)
    }


def outbox_by_event(store: StateStore, event_id: str) -> list[dict]:
    return [r for r in outbox_records(store).values()
            if str(r.get("event_id")) == event_id]


# ============================================================
# 1. 首次 -3：HP7 + pending1 → drain → delivered1/pending0；
#    再 -3 → HP4 + 新事件
# ============================================================
def test_hp_end_to_end() -> None:
    print("-- 工具 → apply → outbox → worker --")
    store, pc = seeded(hp=10, hp_max=12)
    gateway, _rules = gateway_for(store)

    first = run(gateway, {"delta": -3, "evidence": "被木刺划伤",
                          "cause": "environment", "reason": "被木刺划伤"})

    records = outbox_records(store)
    record_1 = next(iter(records.values()), {})
    event_id_1 = str(record_1.get("event_id") or "")

    check("首次 -3：HP 10→7（工具返回与状态一致）",
          first.get("hp_before") == 10 and first.get("hp_after") == 7
          and hp_of(store, pc) == 7 and set(first) == RESULT_KEYS,
          f"result={brief(first)} hp={hp_of(store, pc)}")
    check("首次 -3：outbox pending=1",
          event_outbox.pending_count(store) == 1,
          f"pending={event_outbox.pending_count(store)}")
    check("首次 -3：1 条 pending 记录（kind/status/attempts）",
          len(records) == 1 and record_1.get("kind") == "event_applied"
          and record_1.get("status") == "pending"
          and int(record_1.get("attempts", -1)) == 0,
          brief(record_1))
    check("首次 -3：payload 是 change_hp 事件（delta=-3）",
          isinstance(record_1.get("payload"), dict)
          and record_1["payload"].get("type") == "change_hp"
          and record_1["payload"].get("delta") == -3,
          brief(record_1.get("payload")))
    check("首次 -3：event_id 为 trunk-hp: 显式 id，且落 apply 幂等标记",
          event_id_1.startswith("trunk-hp:")
          and store.get_data("event_apply", event_id_1) is not None,
          f"event_id={event_id_1!r} mark="
          f"{brief(store.get_data('event_apply', event_id_1))}")
    check("首次 -3：同一 event_id 在 outbox 只 1 条（显式 id 去重口径）",
          len(outbox_by_event(store, event_id_1)) == 1,
          f"matches={len(outbox_by_event(store, event_id_1))}")

    received: list[dict] = []
    drained = worker.drain_once(store, lambda rec: received.append(rec))

    check("drain_once(no-op)：claimed=1 / acked=1 / failed=0 / dead=0",
          drained == {"claimed": 1, "acked": 1, "failed": 0, "dead": 0},
          brief(drained))
    check("drain_once 后：pending=0",
          event_outbox.pending_count(store) == 0,
          f"pending={event_outbox.pending_count(store)}")
    after = outbox_records(store)
    record_1_after = after.get(str(record_1.get("outbox_id") or ""), {})
    check("drain_once 后：delivered=1，记录终态 delivered / delivered_at>0 / attempts=0",
          record_1_after.get("status") == "delivered"
          and float(record_1_after.get("delivered_at") or 0.0) > 0.0
          and int(record_1_after.get("attempts", -1)) == 0
          and sum(1 for r in after.values()
                  if r.get("status") == "delivered") == 1,
          brief(record_1_after))
    check("drain_once：handler 收到同一 outbox_id 的记录副本",
          len(received) == 1
          and str(received[0].get("outbox_id")) == str(record_1.get("outbox_id"))
          and str(received[0].get("event_id")) == event_id_1,
          brief(received))
    check("drain_once 不碰 HP（no-op handler）", hp_of(store, pc) == 7,
          f"hp={hp_of(store, pc)}")

    second = run(gateway, {"delta": -3, "evidence": "再挨一下，血顺着胳膊流",
                           "cause": "attack", "reason": "再挨一下"})

    records_2 = outbox_records(store)
    new_records = [r for r in records_2.values()
                   if str(r.get("outbox_id")) != str(record_1.get("outbox_id"))]
    record_2 = new_records[0] if new_records else {}
    event_id_2 = str(record_2.get("event_id") or "")

    check("再次 -3：HP 7→4（工具返回与状态一致）",
          second.get("hp_before") == 7 and second.get("hp_after") == 4
          and hp_of(store, pc) == 4,
          f"result={brief(second)} hp={hp_of(store, pc)}")
    check("再次 -3：新事件 pending=1、outbox 共 2 条",
          event_outbox.pending_count(store) == 1 and len(records_2) == 2,
          f"pending={event_outbox.pending_count(store)} records={len(records_2)}")
    check("再次 -3：新 event_id / outbox_id 与首条不同",
          bool(event_id_2) and event_id_2 != event_id_1
          and str(record_2.get("outbox_id")) != str(record_1.get("outbox_id")),
          f"first={event_id_1!r}/{record_1.get('outbox_id')!r} "
          f"second={event_id_2!r}/{record_2.get('outbox_id')!r}")
    check("再次 -3：新记录为 pending、payload delta=-3",
          record_2.get("status") == "pending"
          and isinstance(record_2.get("payload"), dict)
          and record_2["payload"].get("type") == "change_hp"
          and record_2["payload"].get("delta") == -3,
          brief(record_2))
    still = outbox_records(store).get(str(record_1.get("outbox_id") or ""), {})
    check("再次 -3：首条仍 delivered（drain 结果不被回写）",
          still.get("status") == "delivered",
          brief(still))


# ============================================================
# 3. 边界
# ============================================================
def test_boundaries() -> None:
    print("-- 边界 --")
    check("运行时未 import main", "main" not in sys.modules)
    check("运行时未 import engine.game_loop",
          "engine.game_loop" not in sys.modules)


def main() -> int:
    print("HP 端到端（工具 → apply → outbox → worker）：")
    test_hp_end_to_end()
    test_boundaries()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
