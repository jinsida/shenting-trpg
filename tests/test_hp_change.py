# -*- coding: utf-8 -*-
"""hp_change 统一入口测试
=========================================


覆盖
----
1. ``coc.hp_change.change_hp`` 正/负 delta、上/下限 clamp、delta=0 no-op；
   返回 apply 的四键（ok/applied/reason/event_id），HP 只经 ``rules.set_hp``；
2. 举证字段透传：evidence / injury_key / severity / cause 进事件与 claim；
3. **trunk 等价**：``trunk__change_hp`` 与直接 ``hp_change.change_hp`` 对同一
   输入 HP、injury_claims 逐项相同（世界事件由工具补记，故只比 HP/claim）；
4. **trunk 确实改调 resource_change**：resource / event_id / round_no /
   rules / enqueue / source / injury_key / evidence / cause / severity 原样透传；
5. 边界：不 import main / engine.game_loop / coc.kp_reconcile /
   coc.strict_commit（facade 不属于生产接线）。

运行：``python -X utf8 -B tests/test_hp_change.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关退场条款： 删除 trunk 的旧直写与 ``TRUNK_HP_VIA_APPLY`` 开关，
  HP 只剩 ``resource_change("hp")``；本测试不再有开关分支。
· 唯一写点 / 分工原则：HP 只经 ``rules.set_hp``；facade 只是「造事件 +
  调 apply」，不新增直写、不判伤情真假。
· 可证伪优先：trunk 与直接 facade 逐项对比 + 事件字段断言，任一条被复跑
  推翻即改判。
· 剃刀原理：纯测试，生产不 import；不新增配置/提示词/后台。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.event_apply as event_apply  # noqa: E402,F401  （被测写面；本测试只经 hp_change 调用）
import coc.event_outbox as event_outbox  # noqa: E402
from coc import hp_change  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import (  # noqa: E402
    HP_SEVERITY_DELTA,
    INJURY_CLAIMS_TYPE,
    derive_injury_key,
    register_trunk_tools,
)
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
FACADE_KEYS = {"ok", "applied", "reason", "event_id"}
TOOL_KEYS = {"hp_before", "hp_after", "hp_max", "hint"}
HINT = "HP归0即昏迷濒死，请据此叙事。"
OUTBOX_TYPE = event_outbox.STATE_TYPE
EVENT_LIMIT = 100000


# ============================================================
# 基础工具
# ============================================================
def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else "  " + detail))


def brief(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)[:360]
    except (TypeError, ValueError):
        return str(value)[:360]


def seeded(hp: int = 10, hp_max: int = 12, round_no: int = 5):
    store = StateStore()
    store.set_round(round_no)
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max}},
        source="test")
    return store, pc


def gateway_for(store: StateStore):
    gateway = ToolGateway()
    rules = RulesEngine()
    rules.setup_tools(gateway, store)
    register_trunk_tools(gateway, store, rules)
    return gateway, rules


def run(gateway: ToolGateway, args: dict) -> dict:
    return asyncio.run(gateway.execute("trunk__change_hp", args))


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def typed(store: StateStore, name: str) -> dict:
    table = (store.snapshot().get("typed_data") or {}).get(name) or {}
    return dict(table) if isinstance(table, dict) else {}


def claims_of(store: StateStore) -> dict:
    return typed(store, INJURY_CLAIMS_TYPE)


def marks_of(store: StateStore) -> dict:
    return typed(store, "event_apply")


def outbox_of(store: StateStore) -> dict:
    return {k: v for k, v in typed(store, OUTBOX_TYPE).items()
            if isinstance(v, dict)}


def world_events(store: StateStore) -> list[dict]:
    return [dict(e) for e in store.get_events(limit=EVENT_LIMIT)]


def first_payload(store: StateStore) -> dict:
    recs = outbox_of(store)
    for rec in recs.values():
        payload = rec.get("payload")
        if isinstance(payload, dict):
            return payload
    return {}


# ============================================================
# 1. hp_change：正 delta
# ============================================================
def test_positive_delta() -> None:
    print("-- hp_change 正 delta --")
    store, pc = seeded(hp=5, hp_max=12)
    _gateway, rules = gateway_for(store)
    res = hp_change.change_hp(
        store, 4, cause="treatment", source="test", round_no=5, rules=rules)

    check("正 delta：四键 + ok/applied 为真",
          set(res) == FACADE_KEYS and res.get("ok") is True
          and res.get("applied") is True and res.get("reason") == "",
          brief(res))
    check("正 delta：HP 5→9（只经 rules.set_hp）",
          hp_of(store, pc) == 9, "hp=%d" % hp_of(store, pc))
    check("正 delta：apply 幂等标记落在同一 event_id",
          res.get("event_id") != ""
          and store.get_data("event_apply", res["event_id"]) is not None,
          "event_id=%r" % res.get("event_id"))


# ============================================================
# 2. hp_change：负 delta + 举证
# ============================================================
def test_negative_delta_with_evidence() -> None:
    print("-- hp_change 负 delta + 举证 --")
    store, pc = seeded(hp=10, hp_max=12)
    _gateway, rules = gateway_for(store)
    evidence = "刀砍在肩上，血涌出来"
    res = hp_change.change_hp(
        store, -3, cause="attack", source="test", evidence=evidence,
        round_no=5, rules=rules, enqueue=True)

    key = derive_injury_key(evidence, "attack")
    claim = claims_of(store).get(key) or {}
    payload = first_payload(store)
    check("负 delta：HP 10→7 且 applied 为真",
          res.get("ok") is True and res.get("applied") is True
          and hp_of(store, pc) == 7, brief(res))
    check("负 delta：claim 按 evidence+cause 派生键落账",
          claim.get("round") == 5 and claim.get("evidence") == evidence
          and claim.get("cause") == "attack", brief(claims_of(store)))
    check("负 delta：outbox payload 是 change_hp 且带 evidence/cause/source",
          payload.get("type") == "change_hp"
          and payload.get("delta") == -3
          and payload.get("evidence") == evidence
          and payload.get("cause") == "attack"
          and payload.get("source") == "test", brief(payload))


def test_injury_fields_passthrough() -> None:
    print("-- hp_change 举证字段透传 --")
    store, pc = seeded(hp=10, hp_max=12)
    _gateway, rules = gateway_for(store)
    evidence = "肩胛撞在门框上，皮开了一道口子"
    hp_change.change_hp(
        store, -2, cause="attack", source="test", evidence=evidence,
        injury_key="explicit-key", severity="severe",
        round_no=5, rules=rules, enqueue=True)

    claim = claims_of(store).get("explicit-key") or {}
    payload = first_payload(store)
    check("举证字段：显式 injury_key 作 claim 键 + severity 落账",
          claim.get("severity") == "severe"
          and claim.get("evidence") == evidence, brief(claims_of(store)))
    check("举证字段：outbox payload 带 injury_key / severity",
          payload.get("injury_key") == "explicit-key"
          and payload.get("severity") == "severe", brief(payload))
    check("举证字段：HP 10→8", hp_of(store, pc) == 8,
          "hp=%d" % hp_of(store, pc))


# ============================================================
# 3. hp_change：clamp / no-op
# ============================================================
def test_clamp() -> None:
    print("-- hp_change clamp --")
    store, pc = seeded(hp=10, hp_max=12)
    _gateway, rules = gateway_for(store)
    res = hp_change.change_hp(
        store, -30, cause="environment", evidence="从二楼摔下，腿骨裂了",
        round_no=5, rules=rules)
    check("clamp 下限：HP 10→0", res.get("ok") is True
          and hp_of(store, pc) == 0, "hp=%d" % hp_of(store, pc))

    store2, pc2 = seeded(hp=10, hp_max=12)
    _gateway2, rules2 = gateway_for(store2)
    res2 = hp_change.change_hp(store2, 10, cause="treatment",
                               round_no=5, rules=rules2)
    check("clamp 上限：HP 10→12", res2.get("ok") is True
          and hp_of(store2, pc2) == 12, "hp=%d" % hp_of(store2, pc2))


def test_zero_delta_noop() -> None:
    print("-- hp_change delta=0 --")
    store, pc = seeded(hp=10, hp_max=12)
    _gateway, rules = gateway_for(store)
    res = hp_change.change_hp(store, 0, round_no=5, rules=rules)
    check("delta=0：ok=True / applied=False / no_state_change / HP 不动",
          res.get("ok") is True and res.get("applied") is False
          and res.get("reason") == "no_state_change"
          and hp_of(store, pc) == 10, brief(res))
    check("delta=0：仍返回 event_id（apply 生成）",
          isinstance(res.get("event_id"), str) and res["event_id"] != "",
          brief(res))


# ============================================================
# 4. trunk 等价：工具 vs 直接 hp_change
# ============================================================
def _tool_case(args: dict):
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gateway, _rules = gateway_for(store)
    result = run(gateway, dict(args))
    return store, pc, result


def _direct_case(args: dict):
    """同一输入直接调统一入口；severity 先映射成 delta（与工具同口径）。"""
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = gateway_for(store)
    delta = args.get("delta")
    if delta is None:
        delta = HP_SEVERITY_DELTA[str(args.get("severity") or "").strip().lower()]
    res = hp_change.change_hp(
        store, delta, cause=str(args.get("cause") or ""),
        source="trunk", evidence=args.get("evidence"),
        round_no=5, rules=rules, enqueue=True,
        severity=args.get("severity"))
    return store, pc, res


def test_trunk_equivalence() -> None:
    print("-- trunk 等价（工具 vs 直接统一入口）--")
    cases = [
        ("显式 -3 + 证据",
         {"delta": -3, "evidence": "测试伤害-3", "cause": "attack",
          "reason": "测试"}),
        ("+10 上限 clamp", {"delta": 10, "reason": "恢复"}),
        ("-30 下限 clamp",
         {"delta": -30, "evidence": "测试伤害-30", "cause": "environment",
          "reason": "测试"}),
        ("delta=0 同值", {"delta": 0, "reason": "同值"}),
        ("severity=minor",
         {"severity": "minor", "evidence": "测试轻伤", "cause": "attack",
          "reason": "测试"}),
    ]
    for name, args in cases:
        tool_store, tool_pc, tool_out = _tool_case(args)
        direct_store, direct_pc, direct_out = _direct_case(args)
        check(f"trunk 等价[{name}]：HP 与返回前后值相同",
              hp_of(tool_store, tool_pc) == hp_of(direct_store, direct_pc)
              and tool_out.get("hp_before") == 10
              and tool_out.get("hp_after") == hp_of(direct_store, direct_pc)
              and set(tool_out) == TOOL_KEYS
              and direct_out.get("ok") is True,
              f"tool={brief(tool_out)} direct={brief(direct_out)} "
              f"hp_tool={hp_of(tool_store, tool_pc)} "
              f"hp_direct={hp_of(direct_store, direct_pc)}")
        check(f"trunk 等价[{name}]：injury_claims 相同",
              claims_of(tool_store) == claims_of(direct_store),
              f"tool={brief(claims_of(tool_store))} "
              f"direct={brief(claims_of(direct_store))}")
        check(f"trunk 等价[{name}]：世界事件由工具补记 1 条",
              len(world_events(tool_store)) == 1
              and world_events(direct_store) == [],
              f"tool={brief([e.get('detail') for e in world_events(tool_store)])} "
              f"direct={brief([e.get('detail') for e in world_events(direct_store)])}")


# ============================================================
# 5. trunk：确实改调 resource_change + 字段保留
# ============================================================
def test_trunk_routes_through_hp_change() -> None:
    print("-- trunk 改调 resource_change --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gateway, rules = gateway_for(store)
    evidence = "爪子抓进肩膀，血把袖子染透"
    calls: list[dict] = []
    original = hp_change.resource_change

    def spy(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return original(*args, **kwargs)

    hp_change.resource_change = spy
    try:
        out = run(gateway, {"severity": "minor", "evidence": evidence,
                            "cause": "attack", "reason": "爪子抓进肩膀"})
    finally:
        hp_change.resource_change = original

    sent = calls[0] if calls else {"args": (), "kwargs": {}}
    kw = sent.get("kwargs") or {}
    check("trunk：恰调 resource_change 1 次（state/resource/delta 正确）",
          len(calls) == 1 and sent["args"][0] is store
          and sent["args"][1] == "hp" and sent["args"][2] == -1, brief(kw))
    check("trunk：event_id/round/rules/enqueue/source 透传",
          str(kw.get("event_id") or "").startswith("trunk-hp:5:")
          and kw.get("round_no") == 5
          and kw.get("rules") is rules
          and kw.get("enqueue") is True
          and kw.get("source") == "trunk", brief(kw))
    check("trunk：injury_key/evidence/cause/severity 保留",
          kw.get("injury_key") == derive_injury_key(evidence, "attack")
          and kw.get("evidence") == evidence
          and kw.get("cause") == "attack"
          and kw.get("severity") == "minor", brief(kw))
    check("trunk：结果仍是旧四键 + HP 10→9 + hint",
          set(out) == TOOL_KEYS and out.get("hp_after") == 9
          and out.get("hint") == HINT and hp_of(store, pc) == 9,
          brief(out))


# ============================================================
# 6. 边界：不 import 生产接线
# ============================================================
def test_scope_and_imports() -> None:
    print("-- 边界：不 import 生产接线 --")
    check("不 import main", "main" not in sys.modules,
          str([m for m in sys.modules if m == "main"]))
    check("不 import engine.game_loop",
          "engine.game_loop" not in sys.modules)
    check("不 import coc.kp_reconcile",
          "coc.kp_reconcile" not in sys.modules)
    check("不 import coc.strict_commit",
          "coc.strict_commit" not in sys.modules)


def main() -> int:
    print("hp_change 统一入口测试：")
    test_positive_delta()
    test_negative_delta_with_evidence()
    test_injury_fields_passthrough()
    test_clamp()
    test_zero_delta_noop()
    test_trunk_equivalence()
    test_trunk_routes_through_hp_change()
    test_scope_and_imports()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
