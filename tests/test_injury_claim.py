# -*- coding: utf-8 -*-
"""受伤举证与验重：`trunk__change_hp` severity 路径 + KP 对账提示（2026-12-13）。


覆盖
----
1. 首次 severity：HP 变、`injury_claims` 记录 key → round/evidence；
2. 同 key 第二次：`status=rejected / reason=duplicate_injury`、HP 不变、
   **零写入**（快照逐项相等）；
3. 同 evidence 不同 key：仍拒（key 之外再按 evidence 验重）、零写入、回报 matched_key；
4. 缺 evidence：拒 `missing_evidence`、零写入；
5. 缺省 injury_key：`derive_injury_key(evidence, cause)` 确定性计算并记录；
6. `severity=none` 不是新伤：HP 不变、不记 claim（evidence 仍按 severity 路径必填）；
7. `delta` 路径跟随负向举证（2026-12-13 双收口）：负 delta 无 evidence → 拒
   `missing_evidence`、零写入；负 delta 有 evidence → HP+claim（key 缺省 hash）；
   正 delta（治疗）不要求 evidence/claim；delta 与 severity 同给 → delta 优先；
8. 首次受伤 HP + claim **同事务**：claim 写失败 → HP/事件整笔回滚；
9. 对账提示：HP 段要求 severity+evidence+cause+injury_key，示例同步。

运行：``python -X utf8 -B tests/test_injury_claim.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 默认无伤：只有 AI 举证的本轮新伤才扣血；程序不猜默认伤害。
· 分工原则：AI 举证据（evidence），程序只验「证据在不在 / 是否重复」，
  并做 severity→delta 固定映射（AI 不碰数值）。
· 程序=物理支柱：重复受伤不二次扣血；首次 HP 与 claim 同事务，不允许半写。
· 开关法：不改 `TRUNK_HP_VIA_APPLY` 缺省（本次不接默认）。
· 剃刀原理：纯测试，生产路径不 import 它；不新增模块/开关。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import kp_reconcile  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402
from coc import trunk_tools  # noqa: E402
from coc.trunk_tools import (  # noqa: E402
    INJURY_CLAIMS_TYPE,
    derive_injury_key,
    register_trunk_tools,
)
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
RESULT_KEYS = {"hp_before", "hp_after", "hp_max", "hint"}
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


def events_of(store: StateStore) -> list[dict]:
    return list(store.snapshot().get("events") or [])


# ============================================================
# 1. 首次 severity：HP 变 + claim 记录
# ============================================================
def test_first_injury() -> None:
    print("-- 首次受伤 --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gw = gateway_for(store)
    out = run(gw, {"severity": "moderate", "evidence": "刀砍在肩上，血涌出来",
                   "cause": "attack", "injury_key": "claw-shoulder",
                   "reason": "刀砍在肩上"})
    check("首次 severity=moderate：HP 10→8、返回四键不变",
          out.get("hp_before") == 10 and out.get("hp_after") == 8
          and set(out) == RESULT_KEYS and out.get("hint") == HINT, brief(out))
    check("首次：HP 实际 8", hp_of(store, pc) == 8, "hp=%d" % hp_of(store, pc))
    claims = claims_of(store)
    rec = claims.get("claw-shoulder") or {}
    check("首次：injury_claims 记录 key → round/evidence",
          rec.get("round") == 5 and rec.get("evidence") == "刀砍在肩上，血涌出来"
          and rec.get("cause") == "attack" and rec.get("severity") == "moderate",
          brief(claims))
    check("首次：世界事件补记 1 条 HP变动", len(events_of(store)) == 1,
          "events=%d" % len(events_of(store)))


# ============================================================
# 2. 同 key 第二次：拒 + 零写入
# ============================================================
def test_duplicate_key() -> None:
    print("-- 同 key 重复 --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gw = gateway_for(store)
    first = run(gw, {"severity": "minor", "evidence": "刀砍在肩上，血涌出来",
                     "cause": "attack", "injury_key": "claw-shoulder",
                     "reason": "刀砍在肩上"})
    before = store.snapshot()
    second = run(gw, {"severity": "critical", "evidence": "刀砍在肩上，血涌出来",
                      "cause": "attack", "injury_key": "claw-shoulder",
                      "reason": "刀砍在肩上"})
    check("同 key 第二次：status=rejected / reason=duplicate_injury",
          second.get("status") == "rejected"
          and second.get("reason") == "duplicate_injury"
          and second.get("matched_key") == "claw-shoulder", brief(second))
    check("同 key 第二次：HP 不变（10→9 后再扣被拒）",
          first.get("hp_after") == 9 and hp_of(store, pc) == 9,
          "hp=%d" % hp_of(store, pc))
    check("同 key 第二次：零写入（快照逐项相等）",
          store.snapshot() == before, "状态发生写入")


# ============================================================
# 3. 同 evidence 不同 key：仍拒
# ============================================================
def test_duplicate_evidence() -> None:
    print("-- 同 evidence 不同 key --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gw = gateway_for(store)
    run(gw, {"severity": "minor", "evidence": "刀砍在肩上，血涌出来",
             "cause": "attack", "injury_key": "key-a", "reason": "刀砍在肩上"})
    before = store.snapshot()
    out = run(gw, {"severity": "minor", "evidence": "刀砍在肩上，血涌出来",
                   "cause": "environment", "injury_key": "key-b",
                   "reason": "刀砍在肩上"})
    check("同 evidence 不同 key：拒 duplicate_injury、回报 matched_key=key-a",
          out.get("status") == "rejected"
          and out.get("reason") == "duplicate_injury"
          and out.get("matched_key") == "key-a", brief(out))
    check("同 evidence 不同 key：HP 不变、零写入",
          hp_of(store, pc) == 9 and store.snapshot() == before,
          "hp=%d" % hp_of(store, pc))


# ============================================================
# 4. 缺 evidence：拒 + 零写入
# ============================================================
def test_missing_evidence() -> None:
    print("-- 缺 evidence --")
    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    before = store.snapshot()
    out = run(gw, {"severity": "minor", "cause": "attack",
                   "injury_key": "only-key", "reason": "刀砍在肩上"})
    check("缺 evidence：status=rejected / reason=missing_evidence",
          out.get("status") == "rejected"
          and out.get("reason") == "missing_evidence"
          and bool(out.get("error")), brief(out))
    check("缺 evidence：HP 不变、零写入",
          hp_of(store, pc) == 10 and store.snapshot() == before,
          "hp=%d" % hp_of(store, pc))
    none_out = run(gw, {"severity": "none", "reason": "擦伤"})
    check("severity=none 也按 severity 路径要求 evidence（缺 → 拒）",
          none_out.get("status") == "rejected"
          and none_out.get("reason") == "missing_evidence"
          and store.snapshot() == before, brief(none_out))


# ============================================================
# 5. 缺省 injury_key：确定性 hash(evidence+cause)
# ============================================================
def test_derived_key() -> None:
    print("-- 缺省 injury_key --")
    evidence, cause = "我从二楼摔下，腿骨裂了", "environment"
    want = derive_injury_key(evidence, cause)
    check("derive_injury_key：确定性（同入参同键）",
          want == derive_injury_key(evidence, cause) and len(want) == 64,
          "key=%s" % want)
    store, pc = seeded(hp=10, hp_max=12, round_no=7)
    gw = gateway_for(store)
    out = run(gw, {"severity": "severe", "evidence": evidence,
                   "cause": cause, "reason": "我从二楼摔下"})
    claims = claims_of(store)
    check("缺省 key：HP 10→7", out.get("hp_after") == 7
          and hp_of(store, pc) == 7, brief(out))
    check("缺省 key：记录的 key = hash(evidence+cause)",
          want in claims and (claims.get(want) or {}).get("evidence") == evidence,
          brief(claims))
    out2 = run(gw, {"severity": "severe", "evidence": evidence,
                    "cause": cause, "reason": "我从二楼摔下"})
    check("缺省 key：同 evidence 再调仍判重（duplicate_injury）",
          out2.get("reason") == "duplicate_injury"
          and out2.get("injury_key") == want, brief(out2))


# ============================================================
# 6. severity=none：不记 claim
# ============================================================
def test_none_no_claim() -> None:
    print("-- severity=none --")
    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    out = run(gw, {"severity": "none", "evidence": "只是擦破皮，没出血",
                   "cause": "environment", "injury_key": "graze",
                   "reason": "只是擦破皮"})
    check("severity=none：HP 不变、返回四键",
          out.get("hp_before") == 10 and out.get("hp_after") == 10
          and hp_of(store, pc) == 10 and set(out) == RESULT_KEYS, brief(out))
    check("severity=none：不记 claim（无新伤）", claims_of(store) == {},
          brief(claims_of(store)))


# ============================================================
# 7. delta 路径：负 delta 也举证；正 delta 治疗不要求
# ============================================================
def test_delta_legacy() -> None:
    print("-- delta 路径（负向举证 / 正向治疗）--")
    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    before = store.snapshot()
    rejected = run(gw, {"delta": -3, "reason": "旧调用"})
    check("delta=-3 无 evidence：拒 missing_evidence、零写入",
          rejected.get("status") == "rejected"
          and rejected.get("reason") == "missing_evidence"
          and hp_of(store, pc) == 10 and store.snapshot() == before,
          brief(rejected))

    evidence = "被木刺划伤，血珠冒出来"
    out = run(gw, {"delta": -3, "evidence": evidence, "cause": "environment",
                   "reason": "旧调用"})
    check("delta=-3 + evidence：HP 10→7、返回四键",
          out.get("hp_before") == 10 and out.get("hp_after") == 7
          and set(out) == RESULT_KEYS, brief(out))
    want_key = derive_injury_key(evidence, "environment")
    check("delta=-3 + evidence：记 claim（key=hash(evidence+cause)）",
          want_key in claims_of(store) and hp_of(store, pc) == 7,
          brief(claims_of(store)))
    out = run(gw, {"delta": 10, "reason": "过量治疗"})
    check("delta=+10：上 clamp 到 hp_max=12（治疗不要求 evidence）",
          out.get("hp_after") == 12 and hp_of(store, pc) == 12
          and len(claims_of(store)) == 1, brief(out))
    out = run(gw, {"delta": -2, "severity": "critical",
                   "evidence": "第二处伤，肋骨折了", "cause": "attack",
                   "reason": "delta 优先"})
    check("delta 与 severity 同给 → delta 优先（12→10），仍记 claim",
          out.get("hp_after") == 10 and hp_of(store, pc) == 10
          and len(claims_of(store)) == 2, brief(out))


# ============================================================
# 8. 首次 HP + claim 同事务（claim 写失败 → HP 回滚）
# ============================================================
def test_same_transaction() -> None:
    print("-- 同事务 --")
    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    original = trunk_tools._record_injury_claim

    def boom(*_args, **_kwargs):
        raise RuntimeError("claim 写入故障")

    trunk_tools._record_injury_claim = boom
    try:
        out = run(gw, {"severity": "moderate", "evidence": "刀砍在肩上，血涌出来",
                       "cause": "attack", "injury_key": "tx-key",
                       "reason": "刀砍在肩上"})
    finally:
        trunk_tools._record_injury_claim = original
    check("claim 写失败：工具返回 error（异常被网关回填）",
          bool(out.get("error")) and "claim 写入故障" in str(out.get("error")),
          brief(out))
    check("claim 写失败：HP 与事件整笔回滚（同事务）",
          hp_of(store, pc) == 10 and events_of(store) == [] and claims_of(store) == {},
          "hp=%d events=%d claims=%s" % (hp_of(store, pc),
                                         len(events_of(store)),
                                         brief(claims_of(store))))


# ============================================================
# 9. 对账提示同步
# ============================================================
def test_prompt() -> None:
    print("-- 对账提示 --")
    p = kp_reconcile.SYSTEM_PROMPT
    for frag in ("severity", "evidence=草稿里逐字引用", "cause=attack/environment/self",
                 "injury_key=这次受伤的稳定短键"):
        check("SYSTEM_PROMPT 要求：%s" % frag, frag in p, "缺少 %r" % frag)
    u = kp_reconcile.USER_TEMPLATE
    for frag in ('change_hp(severity="minor"', 'change_hp(severity="moderate"',
                 "evidence=", "injury_key=", "duplicate_injury"):
        check("USER_TEMPLATE 同步：%s" % frag, frag in u, "缺少 %r" % frag)
    check("USER_TEMPLATE 受伤示例带 evidence/injury_key（两处正例）",
          u.count("evidence=") >= 2 and u.count("injury_key=") >= 2,
          "evidence=%d injury_key=%d" % (u.count("evidence="),
                                         u.count("injury_key=")))


# ============================================================
# main
# ============================================================
def main() -> int:
    print("受伤举证与验重（trunk__change_hp + kp_reconcile 提示）：")
    test_first_injury()
    test_duplicate_key()
    test_duplicate_evidence()
    test_missing_evidence()
    test_derived_key()
    test_none_no_claim()
    test_delta_legacy()
    test_same_transaction()
    test_prompt()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
