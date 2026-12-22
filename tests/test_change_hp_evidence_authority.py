# -*- coding: utf-8 -*-
"""change_hp evidence 原文校验。


覆盖
----
1. 本轮原文存在时：负 delta / severity 路径的 evidence 是原文子串 → 放行；
   空白书写差异按 ``quote_is_grounded`` 同口径放行（不改字、不做近义匹配）。
2. 非子串（编造 / 近义复述 / 旧伤原句但不在本轮原文）→ 拒绝
   ``evidence_not_in_text``、零写入（HP / claim / outbox / 事件全不动）。
3. 取不到本轮原文（空 / ``current_round_text`` 读失败）→ 保留旧行为。
4. 正 delta（治疗/恢复）不要求 evidence，也不做原文校验（不变）。
5. 拒绝不预判：被拒后本轮原文补上同一句，再调用可按旧口径入账（无残留 claim）。

运行：``python -X utf8 -B tests/test_change_hp_evidence_authority.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只判客观是否（evidence 在不在本轮原文），不判伤情合理性。
· AI 判断权保留：校验只做事前拒绝，拒后由 AI 自己改写引文，不替它编证据。
· 程序=物理支柱：非子串拒绝且零写入，不落半写状态。
· 剃刀原理：复用 ``fact_change.current_round_text`` 与
  ``fact_writeback.quote_is_grounded``，不新增表/开关/模块。
· 有序度：取不到原文按旧行为，不把读失败变成工具故障。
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
from coc import fact_change, trunk_tools  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import (  # noqa: E402
    INJURY_CLAIMS_TYPE,
    register_trunk_tools,
)
from engine import round_scope  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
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


def events_of(store: StateStore) -> list[dict]:
    return list(store.snapshot().get("events") or [])


def set_text(text: str) -> None:
    round_scope.set_text(text)


def clear_text() -> None:
    round_scope.clear()


TEXT = "刀砍在肩上，血涌出来。他后退两步，撞在门框上。"


# ============================================================
# 1. 原文子串 → 放行（负 delta 与 severity 两条路径）
# ============================================================
def test_substring_allowed() -> None:
    print("-- 原文子串放行 --")
    try:
        round_scope.clear()
        store, pc = seeded(hp=10, hp_max=12)
        gw = gateway_for(store)
        set_text(TEXT)
        out = run(gw, {"delta": -2, "evidence": "刀砍在肩上，血涌出来",
                       "cause": "attack", "reason": "刀砍在肩上"})
        check("负 delta + 原文子串 evidence：放行（HP 10→8）",
              out.get("hp_before") == 10 and out.get("hp_after") == 8
              and hp_of(store, pc) == 8, brief(out))
        check("负 delta + 原文子串 evidence：claim 正常落账",
              len(claims_of(store)) == 1, brief(claims_of(store)))

        store2, pc2 = seeded(hp=10, hp_max=12, round_no=6)
        gw2 = gateway_for(store2)
        set_text(TEXT)
        out2 = run(gw2, {"severity": "minor", "evidence": "他后退两步",
                         "cause": "environment", "reason": "后退撞门框"})
        check("severity + 原文子串 evidence：放行（HP 10→9）",
              out2.get("hp_before") == 10 and out2.get("hp_after") == 9
              and hp_of(store2, pc2) == 9, brief(out2))
        check("severity + 原文子串 evidence：claim 正常落账",
              len(claims_of(store2)) == 1, brief(claims_of(store2)))

        # 空白书写差异：原文无空格，evidence 多一个空格 → 仍按同口径放行
        store3, pc3 = seeded(hp=10, hp_max=12, round_no=7)
        gw3 = gateway_for(store3)
        set_text(TEXT)
        out3 = run(gw3, {"delta": -1, "evidence": "刀砍在肩上， 血涌出来",
                         "cause": "attack", "reason": "空白差异"})
        check("原文子串：空白归一后一致 → 放行（HP 10→9）",
              out3.get("hp_after") == 9 and hp_of(store3, pc3) == 9, brief(out3))
    finally:
        round_scope.clear()


# ============================================================
# 2. 非子串 → 拒绝 evidence_not_in_text、零写入
# ============================================================
def test_not_in_text_rejected() -> None:
    print("-- 非子串拒绝 --")
    try:
        round_scope.clear()
        store, pc = seeded(hp=10, hp_max=12)
        gw = gateway_for(store)
        set_text(TEXT)
        before = store.snapshot()
        out = run(gw, {"delta": -2, "evidence": "他被巨斧劈中肩膀",
                       "cause": "attack", "reason": "编造证据"})
        check("负 delta + 编造 evidence：rejected / evidence_not_in_text",
              out.get("status") == "rejected"
              and out.get("reason") == "evidence_not_in_text"
              and bool(out.get("error")), brief(out))
        check("负 delta + 编造 evidence：HP 不变、零写入",
              hp_of(store, pc) == 10 and store.snapshot() == before
              and claims_of(store) == {} and outbox_of(store) == {}
              and events_of(store) == [],
              "hp=%d claims=%s outbox=%d events=%d"
              % (hp_of(store, pc), brief(claims_of(store)),
                 len(outbox_of(store)), len(events_of(store))))

        before2 = store.snapshot()
        out2 = run(gw, {"severity": "moderate",
                        "evidence": "他后退了两步，撞在门框上",
                        "cause": "environment", "reason": "近义复述"})
        check("severity + 近义复述（加「了」）：rejected / evidence_not_in_text、零写入",
              out2.get("reason") == "evidence_not_in_text"
              and hp_of(store, pc) == 10 and store.snapshot() == before2,
              brief(out2))

        before3 = store.snapshot()
        out3 = run(gw, {"delta": -1, "evidence": "刀砍在肩上，血涌出来",
                        "cause": "attack", "reason": "旧伤原句"})
        # 当前原文仍是 TEXT（含该句）→ 这里应放行；换一段不含该句的原文再验旧伤
        check("同一句仍在原文 → 放行（不是按 evidence 历史误杀）",
              out3.get("hp_after") == 9 and hp_of(store, pc) == 9, brief(out3))

        store2, pc2 = seeded(hp=10, hp_max=12, round_no=6)
        gw2 = gateway_for(store2)
        set_text("他后退两步，撞在门框上。")
        before4 = store2.snapshot()
        out4 = run(gw2, {"delta": -1, "evidence": "刀砍在肩上，血涌出来",
                         "cause": "attack", "reason": "旧伤证据"})
        check("旧伤 evidence 不在本轮原文：rejected / evidence_not_in_text、零写入",
              out4.get("reason") == "evidence_not_in_text"
              and hp_of(store2, pc2) == 10 and store2.snapshot() == before4,
              brief(out4))
        check("拒绝未落 claim / outbox / 事件",
              claims_of(store2) == {} and outbox_of(store2) == {}
              and events_of(store2) == [],
              "claims=%s outbox=%d events=%d"
              % (brief(claims_of(store2)), len(outbox_of(store2)),
                 len(events_of(store2))))

        # 拒绝不预判：原文补上同一句后可正常入账（无残留 claim 触发 duplicate）
        round_scope.clear()
        round_scope.set_text("刀砍在肩上，血涌出来。")
        out5 = run(gw2, {"delta": -2, "evidence": "刀砍在肩上，血涌出来",
                         "cause": "attack", "reason": "补原文后重试"})
        check("被拒后补上原文：同一调用可入账（HP 10→8 + claim）",
              out5.get("hp_after") == 8 and hp_of(store2, pc2) == 8
              and len(claims_of(store2)) == 1, brief(out5))
    finally:
        round_scope.clear()


# ============================================================
# 3. 取不到原文 → 旧行为
# ============================================================
def test_no_round_text_legacy() -> None:
    print("-- 取不到原文旧行为 --")
    original = fact_change.current_round_text
    try:
        round_scope.clear()
        store, pc = seeded(hp=10, hp_max=12)
        gw = gateway_for(store)
        out = run(gw, {"delta": -2, "evidence": "未出现在任何原文里的句子",
                       "cause": "attack", "reason": "无原文"})
        check("本轮原文为空：保留旧行为（evidence 非空即放行，HP 10→8）",
              out.get("hp_after") == 8 and hp_of(store, pc) == 8, brief(out))

        store2, pc2 = seeded(hp=10, hp_max=12, round_no=6)
        gw2 = gateway_for(store2)
        round_scope.set_text(TEXT)

        def boom():
            raise RuntimeError("原文不可读")

        fact_change.current_round_text = boom
        try:
            out2 = run(gw2, {"delta": -2, "evidence": "同样不在原文里的句子",
                             "cause": "attack", "reason": "读原文失败"})
        finally:
            fact_change.current_round_text = original
        check("current_round_text 读失败：保留旧行为（放行，HP 10→8）",
              out2.get("hp_after") == 8 and hp_of(store2, pc2) == 8, brief(out2))
    finally:
        fact_change.current_round_text = original
        round_scope.clear()


# ============================================================
# 4. 正 delta（治疗/恢复）不做 evidence 原文校验
# ============================================================
def test_positive_delta_unaffected() -> None:
    print("-- 正 delta 不受影响 --")
    try:
        round_scope.clear()
        store, pc = seeded(hp=5, hp_max=12)
        gw = gateway_for(store)
        set_text(TEXT)
        out = run(gw, {"delta": 3, "reason": "包扎处理"})
        check("正 delta 无 evidence：仍放行（HP 5→8）",
              out.get("hp_after") == 8 and hp_of(store, pc) == 8
              and claims_of(store) == {}, brief(out))

        store2, pc2 = seeded(hp=5, hp_max=12, round_no=6)
        gw2 = gateway_for(store2)
        set_text(TEXT)
        out2 = run(gw2, {"delta": 2, "evidence": "完全不在原文里的治疗描述",
                         "cause": "heal", "reason": "治疗"})
        check("正 delta 带非原文 evidence：不做原文校验（HP 5→7）",
              out2.get("hp_after") == 7 and hp_of(store2, pc2) == 7
              and claims_of(store2) == {}, brief(out2))
    finally:
        round_scope.clear()


# ============================================================
# main
# ============================================================
def main() -> int:
    print("change_hp evidence 原文校验：")
    test_substring_allowed()
    test_not_in_text_rejected()
    test_no_round_text_legacy()
    test_positive_delta_unaffected()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
