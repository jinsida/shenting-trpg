# -*- coding: utf-8 -*-
"""完整 quote 写入测试。

  1. `config.FACT_QUOTE_EXPAND_ENABLED` 缺省 1；显式 env=0 → 关闭；
  2. f2 真实样本：原 quote 为 `“我劝过了。”他说，声音散在风里，“劝过三拨了。`
     （第二槽位“他们都说看一眼就回来”缺失）→ 写回时扩展为包含它的完整段落，
     落库 entry.quote 含“他们都说看一眼就回来”，content 不被改写；
  3. 段落只按换行切分：只取命中段原文，不跨段落、不改写；空/定位不到/
     跨段/段落不长于 quote → 保持原 quote；
  4. 显式 FACT_QUOTE_EXPAND_ENABLED=0 回退：保持原逐字 quote（开态提案与
     关态直写两条写路径都逐字不变）；
  5. 旧写路径（FACT_COMMIT_ENABLED=0）同样扩展。

运行：``python -B tests/test_full_quote_writeback.py``
只依赖 config / engine.state_store / coc.entity_model / coc.fact_writeback；
不装配引擎、不联网、不调用 LLM、不写存档/日志。
"""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from coc import entity_model as em  # noqa: E402
from coc import fact_writeback as fw  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

F2_TEXT = "“我劝过了。”他说，声音散在风里，“劝过三拨了。他们都说看一眼就回来。”"
F2_QUOTE = "“我劝过了。”他说，声音散在风里，“劝过三拨了。"
F2_CONTENT = "沈伯劝过三拨人。"
F2_SECOND_SLOT = "他们都说看一眼就回来"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


class _Bus:
    def __init__(self):
        self.events: list[tuple] = []

    def trace(self, *args):
        self.events.append(args)


class _FakeLLM:
    """只回一份固定 JSON 的抽取替身（fork 返回自身）。"""

    def __init__(self, payload: dict):
        self.payload = json.dumps(payload, ensure_ascii=False)

    async def stream_chat(self, messages, tools=None, *, temperature=0.0,
                          max_tokens=0, allow_empty=False):
        yield {"type": "delta", "text": self.payload}

    def fork(self):
        return self


class _Ctx:
    def __init__(self, state, facts, round_text=F2_TEXT, round_no=1):
        self.state = state
        self.round_no = round_no
        self.round_text = round_text
        self.is_ooc = False
        self.llm = _FakeLLM({"facts": facts})
        self.bus = _Bus()
        self.llm_calls = 0
        self.change_applied = []
        self.change_proposals = []
        self.claim_assert_proposals = []


def _f2_fact() -> dict:
    return {"entity": "沈伯", "kind": "event",
            "content": F2_CONTENT, "quote": F2_QUOTE}


def _run_hook(commit_on: bool, expand_on: bool, text: str = F2_TEXT):
    """按开关跑一次 2.2 钩子，返回 (state, eid, ctx)。"""
    state = StateStore()
    eid = state.create_entity("npc", {"core": {"name": "沈伯"}})
    ctx = _Ctx(state, [_f2_fact()], round_text=text)
    old = (config.FACT_WRITEBACK_ENABLED, config.FACT_COMMIT_ENABLED,
           config.FACT_WRITEBACK_OBJECTIVE, config.FACT_QUOTE_EXPAND_ENABLED)
    config.FACT_WRITEBACK_ENABLED = True
    config.FACT_COMMIT_ENABLED = commit_on
    config.FACT_WRITEBACK_OBJECTIVE = True
    config.FACT_QUOTE_EXPAND_ENABLED = expand_on
    try:
        asyncio.run(fw.fact_writeback_hook(ctx))
    finally:
        (config.FACT_WRITEBACK_ENABLED, config.FACT_COMMIT_ENABLED,
         config.FACT_WRITEBACK_OBJECTIVE,
         config.FACT_QUOTE_EXPAND_ENABLED) = old
    return state, eid, ctx


# ============================================================
# 1. 开关：缺省 1 / 显式 env=0 回退
# ============================================================
def test_switch() -> None:
    original_env = os.environ.pop("FACT_QUOTE_EXPAND_ENABLED", None)
    try:
        importlib.reload(config)
        check("开关：FACT_QUOTE_EXPAND_ENABLED 缺省为 1（未设 env）",
              config.FACT_QUOTE_EXPAND_ENABLED is True,
              f"value={config.FACT_QUOTE_EXPAND_ENABLED!r}")
        check("开关：默认下 fw.quote_expand_enabled()=True",
              fw.quote_expand_enabled() is True)
        os.environ["FACT_QUOTE_EXPAND_ENABLED"] = "0"
        importlib.reload(config)
        check("显式 env FACT_QUOTE_EXPAND_ENABLED=0 → 关闭",
              config.FACT_QUOTE_EXPAND_ENABLED is False,
              f"value={config.FACT_QUOTE_EXPAND_ENABLED!r}")
        check("显式 0：fw.quote_expand_enabled()=False",
              fw.quote_expand_enabled() is False)
    finally:
        if original_env is None:
            os.environ.pop("FACT_QUOTE_EXPAND_ENABLED", None)
        else:
            os.environ["FACT_QUOTE_EXPAND_ENABLED"] = original_env
        importlib.reload(config)


# ============================================================
# 2. 段落扩展纯函数：只加原文、按换行切分、不跨段落
# ============================================================
def test_expand_paragraph() -> None:
    got = fw.expand_quote_paragraph(F2_QUOTE, F2_TEXT)
    check("f2 原句：扩展为含第二槽位的完整段落",
          got == F2_TEXT and F2_SECOND_SLOT in got, f"got={got!r}")

    multi = "前言不该进。\n" + F2_TEXT + "\n后记不该进。"
    got_multi = fw.expand_quote_paragraph(F2_QUOTE, multi)
    check("按换行切分：只取命中段原文，不跨段落（不含前后段）",
          got_multi == F2_TEXT and F2_SECOND_SLOT in got_multi
          and "前言不该进" not in got_multi and "后记不该进" not in got_multi,
          f"got={got_multi!r}")

    check("空白差异（与 quote_is_grounded 同口径）→ 仍定位到原段落",
          fw.expand_quote_paragraph("劝过三拨了。他们都说看一眼就回来",
                                    F2_TEXT) == F2_TEXT)

    check("空 quote → 保持空（不补造）",
          fw.expand_quote_paragraph("", F2_TEXT) == "")
    check("定位不到 → 保持原 quote",
          fw.expand_quote_paragraph("原文里没有这句", F2_TEXT)
          == "原文里没有这句")
    cross = "前言不该进。\n" + F2_QUOTE
    check("quote 自身跨段 → 不扩展、保持原 quote",
          fw.expand_quote_paragraph(cross, multi) == cross)
    check("段落不长于 quote（整段即 quote）→ 保持原 quote",
          fw.expand_quote_paragraph("整段", "整段") == "整段")


# ============================================================
# 3. f2 钩子端到端：开态提案 / 关态直写都落完整 quote
# ============================================================
def test_hook_f2() -> None:
    for commit_on, path in ((True, "开态提案 → fact_commit"),
                            (False, "关态 apply_facts 直写")):
        state, eid, ctx = _run_hook(commit_on, True)
        entries = em.list_entries(state, eid, active_only=True)
        check(f"f2（{path}）：落库 1 条 event 条目",
              len(entries) == 1 and entries[0].get("kind") == "event",
              str([(e.get("kind"), e.get("content")) for e in entries]))
        quote = entries[0].get("quote") if entries else ""
        content = entries[0].get("content") if entries else ""
        check(f"f2（{path}）：quote 含“他们都说看一眼就回来”",
              F2_SECOND_SLOT in str(quote) and quote == F2_TEXT,
              f"quote={quote!r}")
        check(f"f2（{path}）：content 不改写，仍为原短句",
              content == F2_CONTENT, f"content={content!r}")
        if commit_on:
            props = [p for p in (getattr(ctx, "assert_proposals", []) or [])
                     if isinstance(p, dict)]
            check("f2（开态）：assert_proposals 的 quote 已扩展为完整段落",
                  len(props) == 1 and props[0].get("quote") == F2_TEXT,
                  str([p.get("quote") for p in props]))


def test_hook_multiline() -> None:
    text = "前言不该进。\n" + F2_TEXT + "\n后记不该进。"
    state, eid, ctx = _run_hook(True, True, text=text)
    entries = em.list_entries(state, eid, active_only=True)
    quote = entries[0].get("quote") if entries else ""
    check("多段：落库 quote 只含命中段，不含前后段",
          len(entries) == 1 and quote == F2_TEXT
          and "前言不该进" not in str(quote)
          and "后记不该进" not in str(quote),
          f"quote={quote!r}")


# ============================================================
# 4. 显式 0 回退：保持原逐字 quote（两条写路径）
# ============================================================
def test_explicit_zero_fallback() -> None:
    for commit_on, path in ((True, "开态提案 → fact_commit"),
                            (False, "关态 apply_facts 直写")):
        state, eid, ctx = _run_hook(commit_on, False)
        entries = em.list_entries(state, eid, active_only=True)
        quote = entries[0].get("quote") if entries else ""
        check(f"显式 0（{path}）：entry.quote 逐字等于原 quote",
              len(entries) == 1 and quote == F2_QUOTE,
              f"quote={quote!r}")
        check(f"显式 0（{path}）：不含第二槽位（回退到旧行为）",
              F2_SECOND_SLOT not in str(quote), f"quote={quote!r}")
        if commit_on:
            props = [p for p in (getattr(ctx, "assert_proposals", []) or [])
                     if isinstance(p, dict)]
            check("显式 0（开态）：assert_proposals 的 quote 逐字不变",
                  len(props) == 1 and props[0].get("quote") == F2_QUOTE,
                  str([p.get("quote") for p in props]))

    rows = [_f2_fact()]
    old = config.FACT_QUOTE_EXPAND_ENABLED
    config.FACT_QUOTE_EXPAND_ENABLED = False
    try:
        got = fw.expand_fact_quotes(rows, F2_TEXT)
    finally:
        config.FACT_QUOTE_EXPAND_ENABLED = old
    check("显式 0：expand_fact_quotes 原行原样返回",
          got == rows and got[0].get("quote") == F2_QUOTE,
          str(got))


def main() -> int:
    print("完整 quote 写入（M3）测试：")
    test_switch()
    test_expand_paragraph()
    test_hook_f2()
    test_hook_multiline()
    test_explicit_zero_fallback()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
