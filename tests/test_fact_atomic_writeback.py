# -*- coding: utf-8 -*-
"""事实写入原子化测试

  1. `config.FACT_ATOMIC_ENABLED` 缺省 1；显式 env=0 回退；
  2. 原子提示词包含「一条只写一个原子命题 / 复合事实拆成多条 / 数量与原话、
     颜色与形状、位置与状态 / 每条独立 content/quote / quote 逐字 / 不编造」；
  3. 旧 `EXTRACT_SYSTEM` 逐字不变，显式 0 时 `build_extract_messages` 回退旧 prompt；
  4. 上限随开关切换：原子模式 6、旧模式 3（`apply_facts` 与 2.2 钩子两写路径）；
  5. `EXTRACT_MAX_TOKENS` 足够（>=1200）。

运行：``python -B tests/test_fact_atomic_writeback.py``
只依赖 config / engine.state_store / coc.entity_model / coc.fact_writeback；
不装配引擎、不联网、不调用真实 LLM、不写存档/日志。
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

# 旧 EXTRACT_SYSTEM 的快照（= 加 FACT_ATOMIC_ENABLED 之前原文；零漂移锚）
OLD_EXTRACT_SYSTEM = (
    "你是这个跑团故事的记录员。你不写故事，只把已经说定的事实登记下来。\n"
    "从【本轮叙事】里找出**明确说定**的事实，每条给四个字段：\n"
    "  entity —— 这件事是谁 / 什么（照抄【已登记名单】里的名字；名单里没有就不写这条）；\n"
    "  kind —— 事实属于哪一类：identity（身份/特征）/ relation（关系）/ "
    "possession（持有）/ location（位置）/ event（发生的事）；\n"
    "  content —— 这条事实本身，一句短句，只写叙事里说定的，不补充、不推测；\n"
    "  quote —— 叙事里支撑这条事实的原句（照原文逐字摘，不改写、不拼接）。\n"
    "只登记**明确的断言**（叙事直接说定「是 / 有 / 在 / 做了」）：\n"
    "- 猜测（好像 / 也许 / 大概 / 说不定）、否定（不是 / 没有 / 从未）、"
    "假设（如果 / 假如 / 万一）、传闻（听说 / 据说 / 传说）都不登记；\n"
    "- 氛围、情绪、比喻、疑问不登记；\n"
    "- 名单上没有的主体不登记。\n"
    "最多 3 条，宁少不错。\n"
    '只输出 JSON：{"facts":[{"entity":"...","kind":"...","content":"...",'
    '"quote":"..."}]}；不写别的、不要解释。'
)

TEXT7 = "老船工是船工，戴旧帽，手有旧茧，脚穿胶靴，腰挂鱼刀，背渔网，叼烟斗。"
FRAGS7 = ("老船工是船工", "戴旧帽", "手有旧茧", "脚穿胶靴",
          "腰挂鱼刀", "背渔网", "叼烟斗")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _rows7() -> list[dict]:
    return [{"entity": "老船工", "kind": "identity",
             "content": frag, "quote": frag} for frag in FRAGS7]


# ============================================================
# 1. 开关：缺省 1 / 显式 env=0 回退
# ============================================================
def test_switch() -> None:
    original_env = os.environ.pop("FACT_ATOMIC_ENABLED", None)
    try:
        importlib.reload(config)
        check("开关：FACT_ATOMIC_ENABLED 缺省为 1（未设 env）",
              config.FACT_ATOMIC_ENABLED is True,
              f"value={config.FACT_ATOMIC_ENABLED!r}")
        check("开关：默认下 fw.atomic_extraction_enabled()=True",
              fw.atomic_extraction_enabled() is True)
        check("开关：默认上限 max_facts()=6 且 MAX_FACTS=6",
              fw.max_facts() == 6 and fw.MAX_FACTS == 6,
              f"max_facts={fw.max_facts()} MAX_FACTS={fw.MAX_FACTS}")

        os.environ["FACT_ATOMIC_ENABLED"] = "0"
        importlib.reload(config)
        check("显式 env FACT_ATOMIC_ENABLED=0 → 关闭",
              config.FACT_ATOMIC_ENABLED is False,
              f"value={config.FACT_ATOMIC_ENABLED!r}")
        check("显式 0：fw.atomic_extraction_enabled()=False",
              fw.atomic_extraction_enabled() is False)
        check("显式 0：上限回退旧值 max_facts()=3",
              fw.max_facts() == 3 and fw.MAX_FACTS_LEGACY == 3,
              f"max_facts={fw.max_facts()} legacy={fw.MAX_FACTS_LEGACY}")
    finally:
        if original_env is None:
            os.environ.pop("FACT_ATOMIC_ENABLED", None)
        else:
            os.environ["FACT_ATOMIC_ENABLED"] = original_env
        importlib.reload(config)

    # 运行时 patch（测试/开关法）：不 reload 也能切换
    old = config.FACT_ATOMIC_ENABLED
    try:
        config.FACT_ATOMIC_ENABLED = False
        check("运行时 patch 0：max_facts()=3", fw.max_facts() == 3,
              str(fw.max_facts()))
        config.FACT_ATOMIC_ENABLED = True
        check("运行时 patch 1：max_facts()=6", fw.max_facts() == 6,
              str(fw.max_facts()))
    finally:
        config.FACT_ATOMIC_ENABLED = old


# ============================================================
# 2. 提示词：原子规则 / 旧 prompt 不变 / 消息切换
# ============================================================
def test_prompts() -> None:
    check("旧 prompt：EXTRACT_SYSTEM 逐字不变（零漂移锚）",
          fw.EXTRACT_SYSTEM == OLD_EXTRACT_SYSTEM,
          "EXTRACT_SYSTEM changed")
    check("旧 prompt：仍是旧上限 3、不含原子规则",
          "最多 3 条，宁少不错。" in fw.EXTRACT_SYSTEM
          and "原子命题" not in fw.EXTRACT_SYSTEM
          and "原子拆分规则" not in fw.EXTRACT_SYSTEM)

    required = ("原子命题", "拆成多条", "数量", "原话", "颜色", "形状",
                "位置", "状态", "各自独立", "content", "quote", "逐字",
                "不编造", "最多 6 条")
    missing = [w for w in required if w not in fw.EXTRACT_SYSTEM_ATOMIC]
    check("原子 prompt：包含原子/拆分/独立/逐字/不编造规则",
          not missing, f"missing={missing}")
    check("原子 prompt：与旧 prompt 不同",
          fw.EXTRACT_SYSTEM_ATOMIC != fw.EXTRACT_SYSTEM)

    known = [{"name": "老船工", "aliases": []}]
    old = config.FACT_ATOMIC_ENABLED
    try:
        config.FACT_ATOMIC_ENABLED = True
        msgs_on = fw.build_extract_messages(TEXT7, known)
        check("默认：build_extract_messages 用原子 prompt",
              msgs_on[0]["content"] == fw.EXTRACT_SYSTEM_ATOMIC)
        config.FACT_ATOMIC_ENABLED = False
        msgs_off = fw.build_extract_messages(TEXT7, known)
        check("显式 0：build_extract_messages 回退旧 prompt",
              msgs_off[0]["content"] == fw.EXTRACT_SYSTEM)
        check("显式 0：user 消息与默认逐字相同（只切 system prompt）",
              msgs_off[-1] == msgs_on[-1])
    finally:
        config.FACT_ATOMIC_ENABLED = old


# ============================================================
# 3. 抽取调用：token 上限足够、system 随开关切换
# ============================================================
class _RecordingLLM:
    """记录 stream_chat 入参，返回固定 JSON。"""

    def __init__(self, payload: dict | None = None):
        self.calls: list[dict] = []
        self.payload = json.dumps(payload or {"facts": []},
                                  ensure_ascii=False)

    async def stream_chat(self, messages, tools=None, *, temperature=0.0,
                          max_tokens=0, allow_empty=False):
        self.calls.append({"messages": [dict(m) for m in messages],
                           "max_tokens": max_tokens,
                           "temperature": temperature})
        yield {"type": "delta", "text": self.payload}


def test_extract_call() -> None:
    check("EXTRACT_MAX_TOKENS 足够（>=1200）",
          fw.EXTRACT_MAX_TOKENS >= 1200,
          f"value={fw.EXTRACT_MAX_TOKENS}")
    known = [{"name": "老船工", "aliases": []}]
    payload = {"facts": [{"entity": "老船工", "kind": "identity",
                          "content": "老船工是船工", "quote": "老船工是船工"}]}
    old = config.FACT_ATOMIC_ENABLED
    try:
        config.FACT_ATOMIC_ENABLED = True
        llm_on = _RecordingLLM(payload)
        facts, err, meta = asyncio.run(fw.extract_facts(llm_on, TEXT7, known))
        check("默认抽取：成功且 facts 非空",
              not err and len(facts) == 1 and meta.get("attempts") == 1,
              f"err={err} facts={facts} meta={meta}")
        check("默认抽取：请求 system=原子 prompt、max_tokens=EXTRACT_MAX_TOKENS",
              len(llm_on.calls) == 1
              and llm_on.calls[0]["messages"][0]["content"]
              == fw.EXTRACT_SYSTEM_ATOMIC
              and llm_on.calls[0]["max_tokens"] == fw.EXTRACT_MAX_TOKENS)

        config.FACT_ATOMIC_ENABLED = False
        llm_off = _RecordingLLM(payload)
        facts_off, err_off, meta_off = asyncio.run(
            fw.extract_facts(llm_off, TEXT7, known))
        check("显式 0 抽取：system=旧 prompt（旧行为不变）",
              not err_off and len(facts_off) == 1
              and llm_off.calls[0]["messages"][0]["content"]
              == fw.EXTRACT_SYSTEM)
    finally:
        config.FACT_ATOMIC_ENABLED = old


# ============================================================
# 4. 上限随开关切换：apply_facts 旧路径
# ============================================================
def _make_npc_state() -> tuple[StateStore, str]:
    state = StateStore()
    eid = state.create_entity("npc", {"core": {"name": "老船工"}})
    return state, eid


def _limit_probe(atomic_on: bool) -> tuple[int, int, list[str]]:
    state, eid = _make_npc_state()
    old = config.FACT_ATOMIC_ENABLED
    config.FACT_ATOMIC_ENABLED = atomic_on
    try:
        report = fw.apply_facts(state, _rows7(), 1, TEXT7)
    finally:
        config.FACT_ATOMIC_ENABLED = old
    entries = em.list_entries(state, eid, active_only=True)
    reasons = [str(d.get("reason") or "")
               for d in (report.get("dropped") or [])]
    return report["counts"]["written"], len(entries), reasons


def test_limit_apply_facts() -> None:
    written_on, entries_on, reasons_on = _limit_probe(True)
    check("apply_facts 默认（原子）：写 6 条、第 7 条 over_limit",
          written_on == 6 and entries_on == 6
          and reasons_on.count("over_limit") == 1,
          f"written={written_on} entries={entries_on} reasons={reasons_on}")
    written_off, entries_off, reasons_off = _limit_probe(False)
    check("apply_facts 显式 0（旧）：写 3 条、后 4 条 over_limit",
          written_off == 3 and entries_off == 3
          and reasons_off.count("over_limit") == 4,
          f"written={written_off} entries={entries_off} "
          f"reasons={reasons_off}")


# ============================================================
# 5. 上限随开关切换：2.2 钩子（开态提交 / 关态直写）
# ============================================================
class _Bus:
    def __init__(self):
        self.events: list[tuple] = []

    def trace(self, *args):
        self.events.append(args)


class _FakeLLM:
    def __init__(self, payload: dict):
        self.payload = json.dumps(payload, ensure_ascii=False)

    async def stream_chat(self, messages, tools=None, *, temperature=0.0,
                          max_tokens=0, allow_empty=False):
        yield {"type": "delta", "text": self.payload}

    def fork(self):
        return self


class _Ctx:
    def __init__(self, state, facts):
        self.state = state
        self.round_no = 1
        self.round_text = TEXT7
        self.is_ooc = False
        self.llm = _FakeLLM({"facts": facts})
        self.bus = _Bus()
        self.change_applied = []
        self.change_proposals = []
        self.claim_assert_proposals = []


def _hook_probe(commit_on: bool, atomic_on: bool) -> tuple[int, int]:
    state, eid = _make_npc_state()
    ctx = _Ctx(state, _rows7())
    old = (config.FACT_WRITEBACK_ENABLED, config.FACT_COMMIT_ENABLED,
           config.FACT_WRITEBACK_OBJECTIVE, config.FACT_ATOMIC_ENABLED,
           config.FACT_QUOTE_EXPAND_ENABLED)
    config.FACT_WRITEBACK_ENABLED = True
    config.FACT_COMMIT_ENABLED = commit_on
    config.FACT_WRITEBACK_OBJECTIVE = True
    config.FACT_ATOMIC_ENABLED = atomic_on
    config.FACT_QUOTE_EXPAND_ENABLED = False
    try:
        asyncio.run(fw.fact_writeback_hook(ctx))
    finally:
        (config.FACT_WRITEBACK_ENABLED, config.FACT_COMMIT_ENABLED,
         config.FACT_WRITEBACK_OBJECTIVE, config.FACT_ATOMIC_ENABLED,
         config.FACT_QUOTE_EXPAND_ENABLED) = old
    entries = em.list_entries(state, eid, active_only=True)
    return len(entries), len(getattr(ctx, "assert_proposals", []) or [])


def test_limit_hook() -> None:
    for commit_on, path, want_props in (
            (False, "关态 apply_facts", 0),
            (True, "开态提案 → fact_commit", 7)):
        n_on, props_on = _hook_probe(commit_on, True)
        check(f"钩子（{path}）默认原子：落库 6 条",
              n_on == 6 and props_on == want_props,
              f"entries={n_on} proposals={props_on}")
        n_off, props_off = _hook_probe(commit_on, False)
        check(f"钩子（{path}）显式 0 旧上限：落库 3 条",
              n_off == 3 and props_off == want_props,
              f"entries={n_off} proposals={props_off}")


def main() -> int:
    print("事实写入原子化测试：")
    test_switch()
    test_prompts()
    test_extract_call()
    test_limit_apply_facts()
    test_limit_hook()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
