# -*- coding: utf-8 -*-
"""severity 分级：`trunk__change_hp` + KP 对账提示（2026-12-13）。


覆盖
----
1. severity 五档：none/minor/moderate/severe/critical → 0/-1/-2/-3/-4（经真实
   gateway + jsonschema + handler；每档新建 PC，读回 HP 与 hp_before/hp_after）；
2. delta 路径：正向治疗逐字不变（不要求 evidence）；负 delta 按双收口要求
   evidence+claim（无 evidence → 拒；有 → HP+claim）；
3. 两者都无 → 拒绝（零写入）；delta 与 severity 同时给 → delta 优先；
4. severity 先映射成 delta 再进 apply（outbox payload 的 delta 是映射值）；
5. 对账轮纯函数：severity 调用通过 `_valid_args`/`sanitize_calls`/
   `collect_changes`（无需 delta 参数）；
6. 提示词断言：HP 对账只报 severity（不写 delta），受伤建模区间/示例仍在。

运行：``python -X utf8 -B tests/test_severity_hp.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：AI 只报 severity，程序映射 delta（AI 不碰数值）。
· 程序=物理支柱：映射表是程序侧固定表；非法/缺失参数拒绝，不猜默认伤害。
· 开关退场条款： 删 ``TRUNK_HP_VIA_APPLY`` 与旧直写；HP 只剩
  resource_change 一条路径。
· 剃刀原理：纯测试，生产路径不 import 它；不新增模块/开关/默认值。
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
from coc import kp_reconcile  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import (  # noqa: E402
    HP_SEVERITIES,
    HP_SEVERITY_DELTA,
    register_trunk_tools,
)
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
RESULT_KEYS = {"hp_before", "hp_after", "hp_max", "hint"}
HINT = "HP归0即昏迷濒死，请据此叙事。"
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


def outbox_records(store: StateStore) -> dict[str, dict]:
    return {
        str(k): v
        for k, v in ((store.snapshot().get("typed_data") or {}).get(OUTBOX_TYPE) or {}).items()
        if isinstance(v, dict)
    }


# ============================================================
# 1. severity 五档（默认路径）
# ============================================================
def test_severity_mapping() -> None:
    print("-- severity 五档 --")
    for sev in HP_SEVERITIES:
        want = HP_SEVERITY_DELTA[sev]
        store, pc = seeded(hp=10, hp_max=12)
        gw = gateway_for(store)
        out = run(gw, {"severity": sev, "evidence": "测试伤害",
                       "cause": "attack", "reason": "测试伤害"})
        check("severity=%s → delta=%+d" % (sev, want),
              out.get("hp_before") == 10 and out.get("hp_after") == 10 + want,
              brief(out))
        check("severity=%s：HP 实际 %d → %d" % (sev, 10, 10 + want),
              hp_of(store, pc) == 10 + want,
              "hp=%d" % hp_of(store, pc))
        check("severity=%s：返回四键不变" % sev,
              set(out) == RESULT_KEYS and out.get("hint") == HINT, brief(out))
    # HP 下限 clamp：critical 在 2 HP 上落到 0，不越界
    store, pc = seeded(hp=2, hp_max=12)
    gw = gateway_for(store)
    out = run(gw, {"severity": "critical", "evidence": "致命伤",
                   "cause": "attack", "reason": "致命伤"})
    check("severity=critical 在下限 clamp 到 0",
          out.get("hp_after") == 0 and hp_of(store, pc) == 0, brief(out))


# ============================================================
# 2. delta 路径：正向治疗不变；负向按双收口举证
# ============================================================
def test_delta_legacy() -> None:
    print("-- delta 路径 --")
    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    rejected = run(gw, {"delta": -3, "reason": "旧调用"})
    check("delta=-3 无 evidence → rejected / missing_evidence、零写入",
          rejected.get("status") == "rejected"
          and rejected.get("reason") == "missing_evidence"
          and hp_of(store, pc) == 10, brief(rejected))
    out = run(gw, {"delta": -3, "evidence": "被木刺划伤",
                   "cause": "environment", "reason": "旧调用"})
    check("delta=-3 + evidence：HP 10→7、返回四键",
          out.get("hp_before") == 10 and out.get("hp_after") == 7
          and set(out) == RESULT_KEYS, brief(out))
    check("delta=-3 + evidence：HP 实际 7", hp_of(store, pc) == 7,
          "hp=%d" % hp_of(store, pc))

    out = run(gw, {"delta": 10, "reason": "过量治疗"})
    check("delta=+10：上 clamp 到 hp_max=12（治疗不要求 evidence）",
          out.get("hp_after") == 12 and hp_of(store, pc) == 12, brief(out))

    out = run(gw, {"delta": -30, "evidence": "被重物砸中，失去意识",
                   "cause": "environment", "reason": "过量伤害"})
    check("delta=-30：下 clamp 到 0",
          out.get("hp_after") == 0 and hp_of(store, pc) == 0, brief(out))


# ============================================================
# 3. 两者都无拒绝 / delta 优先
# ============================================================
def test_reject_and_priority() -> None:
    print("-- 拒绝与优先级 --")
    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    out = run(gw, {})
    check("delta 与 severity 都无 → error/rejected",
          bool(out.get("error")) and out.get("status") == "rejected"
          and out.get("reason") == "missing_delta_or_severity", brief(out))
    check("两者都无 → HP 不动、事件零新增",
          hp_of(store, pc) == 10 and not outbox_records(store),
          "hp=%d events=%d" % (hp_of(store, pc), len(outbox_records(store))))

    out = run(gw, {"severity": "bogus"})
    check("非法 severity → rejected（schema 或 handler 拒）",
          bool(out.get("error")), brief(out))
    check("非法 severity → HP 不动", hp_of(store, pc) == 10,
          "hp=%d" % hp_of(store, pc))

    out = run(gw, {"delta": -3, "severity": "critical",
                   "evidence": "被伏击者刺中", "cause": "attack",
                   "reason": "优先 delta"})
    check("delta 与 severity 同给 → delta 优先（10→7，不是 6）",
          out.get("hp_after") == 7 and hp_of(store, pc) == 7, brief(out))


# ============================================================
# 4. severity 映射后进 apply/outbox
# ============================================================
def test_apply_path_with_severity() -> None:
    print("-- severity → apply → outbox --")
    store, pc = seeded(hp=10, hp_max=12)
    gw = gateway_for(store)
    out = run(gw, {"severity": "moderate", "evidence": "被撞",
                   "cause": "attack", "reason": "被撞"})
    recs = outbox_records(store)
    payload = next((r.get("payload") for r in recs.values()
                    if isinstance(r.get("payload"), dict)), {})
    check("severity=moderate → HP 10→8",
          out.get("hp_before") == 10 and out.get("hp_after") == 8
          and hp_of(store, pc) == 8, brief(out))
    check("apply：outbox payload.delta = 映射值 -2",
          payload.get("type") == "change_hp" and payload.get("delta") == -2,
          brief(payload))
    check("apply：成功且只有 1 条 outbox", len(recs) == 1,
          "records=%d" % len(recs))


# ============================================================
# 5. 对账轮纯函数：severity 参数可落库
# ============================================================
def test_reconcile_functions() -> None:
    print("-- 对账轮纯函数 --")
    check("_valid_args：severity 五档都合法",
          all(kp_reconcile._valid_args(kp_reconcile.TOOL_HP, {"severity": s})
              for s in HP_SEVERITIES))
    check("_valid_args：delta 旧参数合法",
          kp_reconcile._valid_args(kp_reconcile.TOOL_HP, {"delta": -3}))
    check("_valid_args：两者都无 / 非法 severity → 不合法",
          not kp_reconcile._valid_args(kp_reconcile.TOOL_HP, {})
          and not kp_reconcile._valid_args(kp_reconcile.TOOL_HP, {"severity": "bogus"}))
    check("_valid_args：delta 优先（delta=0 即使带 severity 也不合法）",
          not kp_reconcile._valid_args(kp_reconcile.TOOL_HP,
                                       {"delta": 0, "severity": "minor"}))

    draft = "刀又砍在肩上，血涌出来。"
    calls = [{"id": "c1", "name": kp_reconcile.TOOL_HP,
              "arguments": json.dumps({"severity": "minor", "cause": "attack",
                                       "reason": "刀又砍在肩上，血涌出来"}, ensure_ascii=False)}]
    out = kp_reconcile.sanitize_calls(calls, draft_text=draft)
    check("sanitize_calls：severity 调用保留（无需 delta）",
          len(out) == 1 and json.loads(out[0]["arguments"]).get("severity") == "minor",
          brief(out))

    bad = [{"id": "c2", "name": kp_reconcile.TOOL_HP,
            "arguments": json.dumps({"severity": "bogus", "reason": "刀又砍在肩上"}, ensure_ascii=False)}]
    check("sanitize_calls：非法 severity 丢弃",
          kp_reconcile.sanitize_calls(bad, draft_text=draft) == [])

    ledger = kp_reconcile.collect_changes([{
        "name": kp_reconcile.TOOL_HP,
        "args": {"severity": "moderate", "cause": "attack", "reason": "x"},
        "result": {"hp_before": 10, "hp_after": 8},
    }])
    check("collect_changes：severity 调用按结果前后值记 -2",
          ledger.get("hp_calls") == 1 and ledger.get("hp_net") == -2, brief(ledger))


# ============================================================
# 6. 提示词断言
# ============================================================
def test_prompt() -> None:
    print("-- 提示词 --")
    p = kp_reconcile.SYSTEM_PROMPT
    for sev in HP_SEVERITIES:
        check("SYSTEM_PROMPT 含 severity 档位：%s" % sev, sev in p,
              "缺少 %s" % sev)
    check("SYSTEM_PROMPT 明确只报 severity、不写 delta",
          "只报 severity" in p and "不自己写 delta" in p,
          "未找到输出约束")
    for keep in ("HP 受伤建模区间", "严重度区间", "轻伤 -1",
                 "中度 -2", "重伤 -3～-4", "默认 -1", "证据"):
        check("保留受伤建模区间片段：%s" % keep, keep in p, "缺少 %r" % keep)

    u = kp_reconcile.USER_TEMPLATE
    check("USER_TEMPLATE 示例用 severity=minor",
          'change_hp(severity="minor"' in u, "示例未同步")
    check("USER_TEMPLATE 示例用 severity=moderate",
          'change_hp(severity="moderate"' in u, "示例未同步")
    check("USER_TEMPLATE 受伤示例不再写 delta=负数",
          "change_hp(-" not in u, "仍存在负数 delta 示例")


# ============================================================
# main
# ============================================================
def main() -> int:
    print("severity 分级（trunk__change_hp + kp_reconcile 提示）：")
    test_severity_mapping()
    test_delta_legacy()
    test_reject_and_priority()
    test_apply_path_with_severity()
    test_reconcile_functions()
    test_prompt()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
