# -*- coding: utf-8 -*-
"""HP 举证双收口：负 delta 举证 + apply/claim 同事务（2026-12-13）。


覆盖
----
1. 负 delta 无 evidence → ``rejected / missing_evidence``、零写入；
2. 负 delta 有 evidence → HP + ``injury_claims``（key 缺省
   ``sha256(evidence + cause)``，同一事务）；
3. 主轮 ``delta`` + 对账轮 ``severity`` 引用同 evidence → 第二次
   ``duplicate_injury``、零写入（跨形态双扣收口）；主轮/对账两形态各跑一遍；
4. 工具：``injury_key`` / ``evidence`` 进 ``change_hp`` 事件与 outbox payload，
   claim 由 ``event_apply`` 在**同一事务**写；故障注入 claim 写失败 → HP/claim/
   幂等标记/outbox 整笔回滚；
5. 正 delta（治疗/恢复）不要求 evidence/claim：工具路径不写
   ``injury_claims``，事件里也不带举证字段；
6. schema：``change_hp`` 允许可选 ``injury_key`` / ``evidence``（非空 str）。

运行：``python -X utf8 -B tests/test_hp_claim_atomic.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：AI 举证据（evidence + cause），程序只验「证据在不在 / 是否重复」，
  并做 severity→delta 固定映射；程序不判证据语义。
· 程序=物理支柱：负 delta 的 HP 与 claim 必须原子（apply 同一事务）；
  claim 写失败整笔回滚，不允许「HP 已落、claim 缺失」。
· AI 判断权保留：缺证据/重复 → 拒绝并零写入，由 AI 补证据/改写，不替它编证据。
· 开关退场条款： 删 ``TRUNK_HP_VIA_APPLY`` 与旧直写；HP 只剩
  resource_change 一条路径；正 delta 治疗路径不受举证门槛影响。
· 剃刀原理：复用既有 ``injury_claims`` 表与 key 规则，不新增表/模块/开关。
· 有序度：判重只读快照；坏输入返回结构化拒绝，不抛给对话主流程。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.event_outbox as event_outbox  # noqa: E402
from coc import event_apply  # noqa: E402
from coc import trunk_tools  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import (  # noqa: E402
    INJURY_CLAIMS_TYPE,
    derive_injury_key,
    register_trunk_tools,
)
from engine.event_schema import validate_event  # noqa: E402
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
        return json.dumps(value, ensure_ascii=False)[:400]
    except (TypeError, ValueError):
        return str(value)[:400]


def seeded(hp: int = 10, hp_max: int = 12, round_no: int = 5):
    store = StateStore()
    store.set_round(round_no)
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max}},
        source="test")
    return store, pc


def gateway_for(store: StateStore) -> ToolGateway:
    gateway = ToolGateway()
    rules = RulesEngine()
    rules.setup_tools(gateway, store)
    register_trunk_tools(gateway, store, rules)
    return gateway


def run(gateway: ToolGateway, args: dict) -> dict:
    return asyncio.run(gateway.execute("trunk__change_hp", args))


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def claims_of(store: StateStore) -> dict:
    table = (store.snapshot().get("typed_data") or {}).get(INJURY_CLAIMS_TYPE) or {}
    return dict(table) if isinstance(table, dict) else {}


def outbox_of(store: StateStore) -> dict:
    table = (store.snapshot().get("typed_data") or {}).get(OUTBOX_TYPE) or {}
    return {str(k): v for k, v in table.items() if isinstance(v, dict)}


def marks_of(store: StateStore) -> dict:
    table = (store.snapshot().get("typed_data") or {}).get("event_apply") or {}
    return dict(table) if isinstance(table, dict) else {}


def events_of(store: StateStore) -> list[dict]:
    return list(store.snapshot().get("events") or [])


# ============================================================
# 1. 负 delta 无 evidence → 拒 + 零写入
# ============================================================
def test_negative_delta_missing_evidence() -> None:
    print("-- 负 delta 无 evidence --")
    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    before = store.snapshot()
    out = run(gw, {"delta": -2, "reason": "旧调用"})
    check("delta=-2 无 evidence：rejected / missing_evidence",
          out.get("status") == "rejected"
          and out.get("reason") == "missing_evidence"
          and bool(out.get("error")), brief(out))
    check("delta=-2 无 evidence：HP 不变、零写入",
          hp_of(store, pc) == 10 and store.snapshot() == before,
          "hp=%d" % hp_of(store, pc))
    empty = run(gw, {"delta": -1, "evidence": "   ", "cause": "attack"})
    check("delta=-1 空白 evidence：仍拒、零写入",
          empty.get("reason") == "missing_evidence"
          and store.snapshot() == before, brief(empty))


# ============================================================
# 2. 负 delta 有 evidence → HP + claim（apply 同一事务）
# ============================================================
def test_negative_delta_with_evidence() -> None:
    print("-- 负 delta 有 evidence --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gw = gateway_for(store)
    evidence = "木刺扎进掌心，血珠冒出来"
    cause = "environment"
    want_key = derive_injury_key(evidence, cause)
    out = run(gw, {"delta": -3, "evidence": evidence, "cause": cause,
                   "reason": "木刺扎进掌心"})
    check("delta=-3 + evidence：HP 10→7、返回四键",
          out.get("hp_before") == 10 and out.get("hp_after") == 7
          and set(out) == RESULT_KEYS and hp_of(store, pc) == 7, brief(out))
    claims = claims_of(store)
    rec = claims.get(want_key) or {}
    check("delta=-3 + evidence：claim 记 key/round/evidence/cause",
          rec.get("round") == 5 and rec.get("evidence") == evidence
          and rec.get("cause") == cause, brief(claims))
    check("delta=-3 + evidence：世界事件 1 条 HP变动",
          len(events_of(store)) == 1, "events=%d" % len(events_of(store)))

    before = store.snapshot()
    again = run(gw, {"delta": -2, "evidence": evidence, "cause": cause,
                     "reason": "同一处伤"})
    check("同 evidence 再来：duplicate_injury、零写入",
          again.get("reason") == "duplicate_injury"
          and again.get("matched_key") == want_key
          and hp_of(store, pc) == 7 and store.snapshot() == before,
          brief(again))


# ============================================================
# 3. 主轮 delta + 对账 severity 同 evidence → 第二次拒
# ============================================================
def test_delta_then_severity_same_evidence() -> None:
    print("-- 主轮 delta + 对账 severity 同 evidence --")
    evidence = "爪子抓进肩膀，血把袖子染透"
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gw = gateway_for(store)
    first = run(gw, {"delta": -1, "evidence": evidence, "cause": "attack",
                     "reason": "爪子抓进肩膀"})
    check("主轮 主轮 delta=-1：HP 10→9 + claim",
          first.get("hp_after") == 9 and hp_of(store, pc) == 9
          and claims_of(store) != {}, brief(first))
    before = store.snapshot()
    second = run(gw, {"severity": "minor", "evidence": evidence,
                      "cause": "attack", "reason": "爪子抓进肩膀"})
    check("主轮 对账 severity 同 evidence：duplicate_injury、零写入",
          second.get("status") == "rejected"
          and second.get("reason") == "duplicate_injury"
          and hp_of(store, pc) == 9 and store.snapshot() == before,
          brief(second))

    evidence2 = "肩胛撞在门框上，皮开了一道口子"
    store, pc = seeded(hp=10, hp_max=12, round_no=6)
    gw = gateway_for(store)
    first = run(gw, {"delta": -1, "evidence": evidence2, "cause": "attack",
                     "reason": "肩胛撞门框"})
    recs = outbox_of(store)
    payload = next((r.get("payload") for r in recs.values()
                    if isinstance(r.get("payload"), dict)), {})
    check("工具 主轮 delta=-1：HP 10→9 + apply 写 claim",
          first.get("hp_after") == 9 and hp_of(store, pc) == 9
          and claims_of(store) != {}, brief(first))
    check("工具：event/outbox payload 带 injury_key + evidence",
          payload.get("injury_key") in claims_of(store)
          and payload.get("evidence") == evidence2
          and payload.get("cause") == "attack", brief(payload))
    before = store.snapshot()
    second = run(gw, {"severity": "minor", "evidence": evidence2,
                      "cause": "attack", "reason": "肩胛撞门框"})
    check("工具 对账 severity 同 evidence：duplicate_injury、零写入",
          second.get("reason") == "duplicate_injury"
          and hp_of(store, pc) == 9 and store.snapshot() == before,
          brief(second))
    check("工具：第二次被拒未新增 outbox（仍 1 条）",
          len(outbox_of(store)) == 1, "outbox=%d" % len(outbox_of(store)))


# ============================================================
# 4. apply 路径 claim 同事务（故障注入回滚）
# ============================================================
def test_apply_claim_same_transaction() -> None:
    print("-- apply 路径 claim 同事务 --")
    original = trunk_tools._record_injury_claim

    def boom(*_args, **_kwargs):
        raise RuntimeError("claim 写入故障")

    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    evidence = "刀砍在肩上，血涌出来"
    trunk_tools._record_injury_claim = boom
    try:
        out = run(gw, {"delta": -2, "evidence": evidence, "cause": "attack",
                       "reason": "刀砍在肩上"})
    finally:
        trunk_tools._record_injury_claim = original
    check("工具 claim 写失败：工具返回 error（含原文）",
          bool(out.get("error")) and "claim 写入故障" in str(out.get("error")),
          brief(out))
    check("工具 claim 写失败：HP 未写（仍 10）",
          hp_of(store, pc) == 10, "hp=%d" % hp_of(store, pc))
    check("工具 claim 写失败：claim/幂等标记/outbox/世界事件全回滚",
          claims_of(store) == {} and marks_of(store) == {}
          and outbox_of(store) == {} and events_of(store) == [],
          "claims=%s marks=%s outbox=%d events=%d"
          % (brief(claims_of(store)), brief(marks_of(store)),
             len(outbox_of(store)), len(events_of(store))))

    # 恢复后同一调用成功：HP 与 claim 一起落（同事务的正向证明）。
    retry = run(gw, {"delta": -2, "evidence": evidence, "cause": "attack",
                     "reason": "刀砍在肩上"})
    check("工具 恢复后重试：HP 10→8 + claim + outbox 1",
          retry.get("hp_after") == 8 and hp_of(store, pc) == 8
          and len(claims_of(store)) == 1
          and len(outbox_of(store)) == 1,
          "retry=%s claims=%s outbox=%d"
          % (brief(retry), brief(claims_of(store)), len(outbox_of(store))))

    # 直接 apply 路径：claim 写失败 → 整笔回滚（HP/幂等标记都不落）。
    store2, pc2 = seeded(hp=10, hp_max=12)
    rules = RulesEngine()
    rules.setup_tools(ToolGateway(), store2)     # set_hp 需要绑定 state（同生产装配）
    event = {"type": "change_hp", "delta": -2, "injury_key": "direct-key",
             "evidence": "从二楼摔下，腿骨裂了", "cause": "environment"}
    trunk_tools._record_injury_claim = boom
    try:
        failed = event_apply.apply_event(store2, dict(event), round_no=7, rules=rules)
    finally:
        trunk_tools._record_injury_claim = original
    check("直接 apply claim 写失败：ok=False 且 HP/claim/幂等标记零写入",
          failed.get("ok") is False and hp_of(store2, pc2) == 10
          and claims_of(store2) == {} and marks_of(store2) == {},
          brief(failed))
    ok = event_apply.apply_event(store2, dict(event), round_no=7, rules=rules)
    rec = claims_of(store2).get("direct-key") or {}
    check("直接 apply 成功：HP 10→8、claim 同事务、round=7",
          ok.get("ok") is True and ok.get("applied") is True
          and hp_of(store2, pc2) == 8 and rec.get("round") == 7
          and rec.get("evidence") == "从二楼摔下，腿骨裂了",
          "%s claims=%s" % (brief(ok), brief(claims_of(store2))))


# ============================================================
# 5. 正 delta（治疗/恢复）不受影响
# ============================================================
def test_positive_delta_treatment() -> None:
    print("-- 正 delta 治疗 --")
    store, pc = seeded(hp=5, hp_max=12)
    gw = gateway_for(store)
    out = run(gw, {"delta": 4, "reason": "包扎处理"})
    check("主轮 delta=+4 无 evidence：HP 5→9、不写 claim",
          out.get("hp_after") == 9 and hp_of(store, pc) == 9
          and claims_of(store) == {}, brief(out))
    none_out = run(gw, {"severity": "none", "evidence": "只是擦破皮",
                        "cause": "environment", "reason": "擦破皮"})
    check("severity=none：HP 不变、不写 claim",
          none_out.get("hp_after") == 9 and claims_of(store) == {},
          brief(none_out))

    store, pc = seeded(hp=5, hp_max=12)
    gw = gateway_for(store)
    out = run(gw, {"delta": 4, "reason": "包扎处理"})
    recs = outbox_of(store)
    payload = next((r.get("payload") for r in recs.values()
                    if isinstance(r.get("payload"), dict)), {})
    check("工具 delta=+4 无 evidence：HP 5→9、不写 claim",
          out.get("hp_after") == 9 and hp_of(store, pc) == 9
          and claims_of(store) == {}, brief(out))
    check("工具 治疗事件不带 injury_key/evidence",
          payload.get("type") == "change_hp"
          and "injury_key" not in payload and "evidence" not in payload,
          brief(payload))


# ============================================================
# 6. schema：change_hp 允许可选 injury_key / evidence
# ============================================================
def test_schema_optional_claim_fields() -> None:
    print("-- schema 可选举证字段 --")
    base = {"type": "change_hp", "delta": -1}
    check("schema：裸 change_hp 仍合法（举证字段可选）",
          validate_event(dict(base))["ok"] is True)
    check("schema：带 injury_key + evidence 合法",
          validate_event({**base, "injury_key": "k-1",
                          "evidence": "刀砍在肩上"})["ok"] is True)
    bad = validate_event({**base, "evidence": ""})
    check("schema：空 evidence → 非法（invalid_field）",
          bad["ok"] is False
          and any("invalid_field: evidence" in e for e in bad["errors"]),
          brief(bad))
    bad_key = validate_event({**base, "injury_key": 123})
    check("schema：非 str injury_key → 非法",
          bad_key["ok"] is False, brief(bad_key))


# ============================================================
# main
# ============================================================
def main() -> int:
    print("HP 举证双收口（负 delta 举证 + apply/claim 同事务）：")
    test_negative_delta_missing_evidence()
    test_negative_delta_with_evidence()
    test_delta_then_severity_same_evidence()
    test_apply_claim_same_transaction()
    test_positive_delta_treatment()
    test_schema_optional_claim_fields()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
