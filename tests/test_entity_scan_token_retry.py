# -*- coding: utf-8 -*-
"""entity_scan 重试 token 预算递增测试。

根因：SCAN_MAX_TOKENS=600 在多实体/多线索/状态变化叙事下会中途截断 JSON；
SCAN_ATTEMPTS=3 每次仍用 600，三次均 json_not_found。

本测试固定：
  1. 首次预算仍为 600；后续重试按 2 倍递增（600 → 1200 → 2400），封顶明确；
  2. 首次截断/坏 JSON、后续成功 → 有限次重试内恢复，且 item_losses 可达；
  3. schema 失败（非 JSON）也按旧策略重试并递增；
  4. 超时 / 异常不重试（attempts=1，仅首次预算）；
  5. 持续失败仍按 attempts=3 跳过本轮，不抛异常、不放宽 JSON 门控；
  6. 自定义 max_tokens 不被重试预算压小。

运行：``python -X utf8 -B tests/test_entity_scan_token_retry.py``
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_scan  # noqa: E402

NARRATIVE = "铁栅门旁，林远丢下一枚铜钥匙。"
TRUNCATED = '{"mentions":[{"text":"铁栅门","kind":"place"'
VALID = (
    '{"mentions":[{"text":"铁栅门","kind":"place","alias_of":"",'
    '"importance":"minor","parent_text":"","slot":"",'
    '"identity_slot":"","slot_evidence":""}],'
    '"item_losses":[{"item_name":"铜钥匙","quote":"丢下一枚铜钥匙"}]}'
)
SCHEMA_BAD = '{"mentions":"不是列表"}'
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


class FakeLLM:
    """按顺序返回响应的假 LLM；记录每次请求的 max_tokens 与消息。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.calls.append({
            "messages": [dict(m) for m in messages],
            "tools": tools,
            "kwargs": dict(kwargs),
        })
        item = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, (int, float)):
            await asyncio.sleep(item)
            return
        yield {"type": "delta", "text": str(item)}


def _budgets(llm) -> list:
    return [call["kwargs"].get("max_tokens") for call in llm.calls]


def _user_content(call) -> str:
    msgs = call["messages"]
    return str(msgs[-1].get("content") or "")


async def main() -> int:
    print("entity_scan token 预算递增重试：")

    # ---- 1. 常量与默认预算 ----
    check("SCAN_MAX_TOKENS == 600（首次预算不变）",
          entity_scan.SCAN_MAX_TOKENS == 600,
          f"got={entity_scan.SCAN_MAX_TOKENS!r}")
    check("SCAN_ATTEMPTS == 3（调用次数不变）",
          entity_scan.SCAN_ATTEMPTS == 3,
          f"got={entity_scan.SCAN_ATTEMPTS!r}")
    check("SCAN_RETRY_MAX_TOKENS == 2400（上限明确）",
          entity_scan.SCAN_RETRY_MAX_TOKENS == 2400,
          f"got={entity_scan.SCAN_RETRY_MAX_TOKENS!r}")
    scanner_default = entity_scan.EntityMentionScanner()
    check("默认构造 max_tokens=600 / attempts=3",
          scanner_default._max_tokens == 600
          and scanner_default._attempts == 3,
          f"max_tokens={scanner_default._max_tokens!r} "
          f"attempts={scanner_default._attempts!r}")

    # ---- 2. 首次截断、第二次成功：预算 600 → 1200，item_losses 可达 ----
    llm = FakeLLM([TRUNCATED, VALID])
    scanner = entity_scan.EntityMentionScanner(llm=llm, timeout=5.0)
    report = await scanner.scan(NARRATIVE, [], round_no=3)
    check("截断后成功：调用 2 次（未增加次数）",
          len(llm.calls) == 2,
          f"calls={len(llm.calls)}")
    check("截断后成功：预算 600 → 1200 递增",
          _budgets(llm) == [600, 1200],
          f"budgets={_budgets(llm)!r}")
    check("截断后成功：无 error、mentions 解析成功",
          report.get("error") == ""
          and len(report.get("mentions") or []) == 1
          and report["mentions"][0].get("text") == "铁栅门",
          f"error={report.get('error')!r} "
          f"mentions={report.get('mentions')!r}")
    check("截断后成功：item_losses 可达且 quote 逐字命中",
          report.get("item_losses") == [
              {"item_name": "铜钥匙", "quote": "丢下一枚铜钥匙"}],
          f"item_losses={report.get('item_losses')!r}")
    check("截断后成功：attempts=2",
          report.get("attempts") == 2,
          f"attempts={report.get('attempts')!r}")
    nudge = entity_scan.SCAN_RETRY_NUDGE
    check("重试消息仍带 nudge，首次不带",
          nudge in _user_content(llm.calls[1])
          and nudge not in _user_content(llm.calls[0]),
          f"c1={_user_content(llm.calls[0])[-40:]!r} "
          f"c2={_user_content(llm.calls[1])[-40:]!r}")

    # ---- 3. 第一次截断、第二次 schema 失败、第三次成功：600 → 1200 → 2400 ----
    llm3 = FakeLLM([TRUNCATED, SCHEMA_BAD, VALID])
    scanner3 = entity_scan.EntityMentionScanner(llm=llm3, timeout=5.0)
    mentions3, err3, meta3 = await scanner3.judge(NARRATIVE, [])
    check("三次恢复：预算 600 → 1200 → 2400",
          _budgets(llm3) == [600, 1200, 2400],
          f"budgets={_budgets(llm3)!r}")
    check("三次恢复：最终成功且 attempts=3",
          err3 == "" and len(mentions3) == 1
          and meta3.get("attempts") == 3,
          f"err={err3!r} mentions={mentions3!r} meta={meta3!r}")

    # ---- 4. 持续失败：三次预算封顶、错误口径保持 ----
    llm_bad = FakeLLM([TRUNCATED])
    scanner_bad = entity_scan.EntityMentionScanner(llm=llm_bad, timeout=5.0)
    mentions_bad, err_bad, meta_bad = await scanner_bad.judge(NARRATIVE, [])
    check("持续失败：仍只调用 3 次",
          len(llm_bad.calls) == 3,
          f"calls={len(llm_bad.calls)}")
    check("持续失败：预算 600 → 1200 → 2400（封顶 2400）",
          _budgets(llm_bad) == [600, 1200, 2400],
          f"budgets={_budgets(llm_bad)!r}")
    check("持续失败：error=json_not_found、attempts=3",
          err_bad == "json_not_found" and mentions_bad == []
          and meta_bad.get("attempts") == 3,
          f"err={err_bad!r} mentions={mentions_bad!r} meta={meta_bad!r}")

    # ---- 5. 超时不重试 ----
    llm_to = FakeLLM([5.0])
    scanner_to = entity_scan.EntityMentionScanner(llm=llm_to, timeout=0.05)
    mentions_to, err_to, meta_to = await scanner_to.judge(NARRATIVE, [])
    check("超时：只调用 1 次且只用首次预算 600",
          len(llm_to.calls) == 1 and _budgets(llm_to) == [600],
          f"calls={len(llm_to.calls)} budgets={_budgets(llm_to)!r}")
    check("超时：error=timeout、attempts=1",
          err_to == "timeout" and mentions_to == []
          and meta_to.get("attempts") == 1,
          f"err={err_to!r} mentions={mentions_to!r} meta={meta_to!r}")

    # ---- 6. 非 JSON 异常不重试 ----
    llm_ex = FakeLLM([ValueError("boom")])
    scanner_ex = entity_scan.EntityMentionScanner(llm=llm_ex, timeout=5.0)
    mentions_ex, err_ex, meta_ex = await scanner_ex.judge(NARRATIVE, [])
    check("异常：只调用 1 次且只用首次预算 600",
          len(llm_ex.calls) == 1 and _budgets(llm_ex) == [600],
          f"calls={len(llm_ex.calls)} budgets={_budgets(llm_ex)!r}")
    check("异常：error 保留类型与原文、attempts=1",
          err_ex == "ValueError: boom" and mentions_ex == []
          and meta_ex.get("attempts") == 1,
          f"err={err_ex!r} mentions={mentions_ex!r} meta={meta_ex!r}")

    # ---- 7. 自定义 max_tokens 不被压小 / 按配置递增 ----
    llm_hi = FakeLLM([TRUNCATED, VALID])
    scanner_hi = entity_scan.EntityMentionScanner(
        llm=llm_hi, timeout=5.0, max_tokens=5000)
    await scanner_hi.judge(NARRATIVE, [])
    check("自定义高预算：5000 → 5000（不被上限压小）",
          _budgets(llm_hi) == [5000, 5000],
          f"budgets={_budgets(llm_hi)!r}")
    llm_lo = FakeLLM([TRUNCATED, VALID])
    scanner_lo = entity_scan.EntityMentionScanner(
        llm=llm_lo, timeout=5.0, max_tokens=300)
    await scanner_lo.judge(NARRATIVE, [])
    check("自定义低预算：300 → 600（同一递增规则）",
          _budgets(llm_lo) == [300, 600],
          f"budgets={_budgets(llm_lo)!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
