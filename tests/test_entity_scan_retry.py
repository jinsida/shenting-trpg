# -*- coding: utf-8 -*-
"""entity_scan JSON 重试测试（SCAN_ATTEMPTS 2→3）。

覆盖：
  1. SCAN_ATTEMPTS = 3（默认 attempts 3）；
  2. 仅 JSON 不通过时重发，第 3 次成功可恢复；
  3. 超时 / 异常不重发（attempts=1）；
  4. JSON 持续失败仍只跳过本轮，不抛异常、不阻断。

运行：``python -X utf8 -B tests/test_entity_scan_retry.py``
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

VALID = (
    '{"mentions":[{"text":"铁栅门","kind":"place","alias_of":"",'
    '"importance":"minor","parent_text":"","slot":"",'
    '"identity_slot":"","slot_evidence":""}]}'
)
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


class FakeLLM:
    """按顺序返回响应的假 LLM；记录每次请求消息。"""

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


class FakeState:
    """只提供 _ensure_type / _save_report 所需接口的最小状态。"""

    def __init__(self):
        self.types: dict[str, int] = {}
        self.data: dict[tuple[str, str], object] = {}

    def register_type(self, name, version=1, description=""):
        self.types[name] = version

    def get_data(self, type_name, key, default=None):
        return self.data.get((type_name, key), default)

    def set_data(self, type_name, key, value, source=None):
        self.data[(type_name, key)] = value


def _user_content(call) -> str:
    msgs = call["messages"]
    return str(msgs[-1].get("content") or "")


async def main() -> int:
    print("entity_scan JSON 重试：")

    # ---- 1. attempts 默认 3 ----
    check("SCAN_ATTEMPTS == 3",
          entity_scan.SCAN_ATTEMPTS == 3,
          f"got={entity_scan.SCAN_ATTEMPTS!r}")
    scanner_default = entity_scan.EntityMentionScanner()
    check("默认构造 attempts=3",
          scanner_default._attempts == 3,
          f"got={scanner_default._attempts!r}")

    # ---- 2. 第 3 次成功可恢复 ----
    llm = FakeLLM(["不是 JSON", "仍然不是 JSON", VALID])
    scanner = entity_scan.EntityMentionScanner(llm=llm, timeout=5.0)
    mentions, err, meta = await scanner.judge("正文", [])
    check("第三次成功：调用 3 次",
          len(llm.calls) == 3,
          f"calls={len(llm.calls)}")
    check("第三次成功：无 error",
          err == "",
          f"err={err!r}")
    check("第三次成功：解析出 mentions",
          len(mentions) == 1 and mentions[0].get("text") == "铁栅门",
          f"mentions={mentions!r}")
    check("第三次成功：meta.attempts=3",
          meta.get("attempts") == 3,
          f"meta={meta!r}")
    nudge = entity_scan.SCAN_RETRY_NUDGE
    check("重试消息带 nudge（第 2/3 次）",
          nudge in _user_content(llm.calls[1])
          and nudge in _user_content(llm.calls[2]),
          f"c2={_user_content(llm.calls[1])[-40:]!r} "
          f"c3={_user_content(llm.calls[2])[-40:]!r}")
    check("首次请求不带 nudge",
          nudge not in _user_content(llm.calls[0]),
          f"c1={_user_content(llm.calls[0])[-40:]!r}")

    # ---- 3. 超时不重发 ----
    llm_to = FakeLLM([5.0])       # stream_chat 挂起，触发 wait_for 超时
    scanner_to = entity_scan.EntityMentionScanner(llm=llm_to, timeout=0.05)
    mentions_to, err_to, meta_to = await scanner_to.judge("正文", [])
    check("超时：只调用 1 次",
          len(llm_to.calls) == 1,
          f"calls={len(llm_to.calls)}")
    check("超时：error=timeout",
          err_to == "timeout" and mentions_to == [],
          f"err={err_to!r} mentions={mentions_to!r}")
    check("超时：attempts=1",
          meta_to.get("attempts") == 1,
          f"meta={meta_to!r}")

    # ---- 4. 异常不重发 ----
    llm_ex = FakeLLM([ValueError("boom")])
    scanner_ex = entity_scan.EntityMentionScanner(llm=llm_ex, timeout=5.0)
    mentions_ex, err_ex, meta_ex = await scanner_ex.judge("正文", [])
    check("异常：只调用 1 次",
          len(llm_ex.calls) == 1,
          f"calls={len(llm_ex.calls)}")
    check("异常：error 保留类型与原文",
          err_ex == "ValueError: boom" and mentions_ex == [],
          f"err={err_ex!r} mentions={mentions_ex!r}")
    check("异常：attempts=1",
          meta_ex.get("attempts") == 1,
          f"meta={meta_ex!r}")

    # ---- 5. JSON 持续失败：跳过本轮、不阻断 ----
    llm_bad = FakeLLM(["完全不是 JSON"])
    scanner_bad = entity_scan.EntityMentionScanner(llm=llm_bad, timeout=5.0)
    report = await scanner_bad.scan("正文", [], round_no=7)
    check("失败跳过：默认 attempts 调用 3 次",
          len(llm_bad.calls) == 3,
          f"calls={len(llm_bad.calls)}")
    check("失败跳过：report.error=json_not_found",
          report.get("error") == "json_not_found",
          f"error={report.get('error')!r}")
    check("失败跳过：mentions 为空、attempts=3",
          report.get("mentions") == [] and report.get("attempts") == 3,
          f"mentions={report.get('mentions')!r} "
          f"attempts={report.get('attempts')!r}")

    # scan_and_apply 在 JSON 失败时不落账、不抛异常，只保存失败报告。
    llm_bad2 = FakeLLM(["完全不是 JSON"])
    scanner_bad2 = entity_scan.EntityMentionScanner(llm=llm_bad2, timeout=5.0)
    state = FakeState()
    raised = ""
    report2 = {}
    try:
        report2 = await scanner_bad2.scan_and_apply(
            state, "正文", round_no=9, known=[])
    except Exception as exc:      # 失败不阻断：这里不应有异常
        raised = f"{type(exc).__name__}: {exc}"
    check("失败跳过：scan_and_apply 不抛异常",
          raised == "",
          f"raised={raised!r}")
    check("失败跳过：scan_and_apply 返回失败报告并落盘",
          report2.get("error") == "json_not_found"
          and report2.get("attempts") == 3
          and len(llm_bad2.calls) == 3
          and any(k[0] == entity_scan.STATE_TYPE for k in state.data),
          f"error={report2.get('error')!r} "
          f"attempts={report2.get('attempts')!r} "
          f"calls={len(llm_bad2.calls)} keys={list(state.data)}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
