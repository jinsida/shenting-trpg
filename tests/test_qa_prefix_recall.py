# -*- coding: utf-8 -*-
"""QA 回忆前缀注入测试。

覆盖：
  1. config.QA_PREFIX_ENABLED 缺省 1；显式 env=0 时回退；
  2. config.CONTEXT_BUDGET["static"]=12000，其余层预算不变；
  3. 问答命中 recall_contract 默认注入 static 层 priority=0；
  4. 显式 QA_PREFIX_ENABLED=0 回退 state 层 priority=INJECT_PRIORITY；
  5. 两种模式注入的 block 文本一致（内容/检索/触发不变）；
  6. 非问句不注入；static 只注入一个 block（不重复）；
  7. trace 的 inject 行标注注入层。

运行：``python -B tests/test_qa_prefix_recall.py``
只依赖 config / engine.state_store / coc.entity_model / coc.recall_contract；
不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import recall_contract  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

QUESTION = "老周住在哪里？"
STATEMENT = "老周住在码头附近。"
BASE_PROMPT_CHARS = 6864   # settings 注释：基础提示最坏组合实长


class _FakeAI:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    def inject_context(self, layer: str, content: str, priority: int = 5) -> None:
        self.calls.append((layer, content, priority))


class _FakeBus:
    def __init__(self) -> None:
        self.traces: list[tuple[str, str, str]] = []

    def trace(self, source: str, kind: str, message: str) -> None:
        self.traces.append((source, kind, message))


class _Ctx:
    def __init__(self, state, ai: _FakeAI, bus: _FakeBus, round_no: int = 1) -> None:
        self.state = state
        self.ai = ai
        self.bus = bus
        self.round_no = round_no


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _seed_state():
    state = StateStore()
    eid = state.create_entity("npc", {"core": {"name": "老周"}})
    entity_model.add_entry(
        state, eid, "identity", "住在码头附近",
        quote="老周住在码头附近。", source="test", round=1,
        source_type="witness", story_time={"day": 1, "slot": "上午"})
    return state


def _run(state, text: str, prefix_enabled: bool):
    """固定开关调 RecallContract.on_player_input，返回 (ai 调用, trace)。"""
    saved = (config.QA_PREFIX_ENABLED, config.RECALL_CONTRACT_ENABLED,
             config.RECALL_HISTORY_ENABLED, config.RECALL_CONTEXT_FIRST)
    try:
        config.QA_PREFIX_ENABLED = prefix_enabled
        config.RECALL_CONTRACT_ENABLED = True
        config.RECALL_HISTORY_ENABLED = True
        config.RECALL_CONTEXT_FIRST = False
        ai, bus = _FakeAI(), _FakeBus()
        recall_contract.RecallContract().on_player_input(
            _Ctx(state, ai, bus), text)
        return ai.calls, bus.traces
    finally:
        (config.QA_PREFIX_ENABLED, config.RECALL_CONTRACT_ENABLED,
         config.RECALL_HISTORY_ENABLED,
         config.RECALL_CONTEXT_FIRST) = saved


def main() -> int:
    # ---- 1. env 缺省 / 显式 0（重载 config 验证统一 env 出口）----
    original_env = os.environ.pop("QA_PREFIX_ENABLED", None)
    other_before = {k: v for k, v in config.CONTEXT_BUDGET.items()
                    if k != "static"}
    try:
        importlib.reload(config)
        check("QA_PREFIX_ENABLED 缺省为 1（未设 env）",
              bool(config.QA_PREFIX_ENABLED) is True,
              f"value={config.QA_PREFIX_ENABLED!r}")
        check("CONTEXT_BUDGET['static'] == 12000",
              config.CONTEXT_BUDGET.get("static") == 12000,
              f"budget={config.CONTEXT_BUDGET.get('static')!r}")
        other_after = {k: v for k, v in config.CONTEXT_BUDGET.items()
                       if k != "static"}
        check("CONTEXT_BUDGET 其余层不变（只扩 static）",
              other_after == other_before,
              f"before={other_before} after={other_after}")

        os.environ["QA_PREFIX_ENABLED"] = "0"
        importlib.reload(config)
        check("显式 env QA_PREFIX_ENABLED=0 → 关闭前缀",
              bool(config.QA_PREFIX_ENABLED) is False,
              f"value={config.QA_PREFIX_ENABLED!r}")
    finally:
        if original_env is None:
            os.environ.pop("QA_PREFIX_ENABLED", None)
        else:
            os.environ["QA_PREFIX_ENABLED"] = original_env
        importlib.reload(config)

    # ---- 2. 触发 / 内容基线（build_injection_text 不改）----
    state = _seed_state()
    block = recall_contract.build_injection_text(state, QUESTION, 1)
    check("问答命中产出回忆块（含老周/记录）",
          isinstance(block, str) and "老周" in block
          and block.startswith(recall_contract.HEADER_RECORDS),
          f"block={block!r}")
    check("非问句（陈述句）不触发",
          recall_contract.build_injection_text(state, STATEMENT, 1) is None)
    check("static 预算覆盖基础提示 6864 + 回忆块",
          config.CONTEXT_BUDGET["static"] >= BASE_PROMPT_CHARS + len(block),
          f"budget={config.CONTEXT_BUDGET['static']} need="
          f"{BASE_PROMPT_CHARS + len(block)}")

    # ---- 3. 默认 static / 显式 0 回退 state ----
    static_calls, static_traces = _run(state, QUESTION, True)
    state_calls, state_traces = _run(state, QUESTION, False)

    check("默认：问答命中注入 static 层",
          len(static_calls) == 1 and static_calls[0][0] == "static",
          f"calls={static_calls!r}")
    check("默认：static priority=0",
          len(static_calls) == 1 and static_calls[0][2] == 0,
          f"calls={static_calls!r}")
    check("默认：注入内容 == build_injection_text 结果",
          len(static_calls) == 1 and static_calls[0][1] == block,
          f"got={static_calls[0][1] if static_calls else None!r}")
    check("默认：static 只注入一个 block（不重复）",
          len(static_calls) == 1,
          f"call_count={len(static_calls)}")
    check("默认：trace 标注 layer=static",
          any(kind == "inject" and "layer=static" in msg
              for _, kind, msg in static_traces),
          f"traces={static_traces!r}")

    check("显式 0：回退注入 state 层",
          len(state_calls) == 1 and state_calls[0][0] == "state",
          f"calls={state_calls!r}")
    check("显式 0：priority=INJECT_PRIORITY（=1）",
          len(state_calls) == 1
          and state_calls[0][2] == recall_contract.INJECT_PRIORITY == 1,
          f"calls={state_calls!r}")
    check("显式 0：注入内容与默认一致（内容/触发不变）",
          len(state_calls) == 1 and len(static_calls) == 1
          and state_calls[0][1] == static_calls[0][1] == block,
          f"state={state_calls[0][1] if state_calls else None!r}")
    check("显式 0：trace 标注 layer=state",
          any(kind == "inject" and "layer=state" in msg
              for _, kind, msg in state_traces),
          f"traces={state_traces!r}")

    # ---- 4. 非问句不注入（两模式一致）----
    ns_static, _ = _run(state, STATEMENT, True)
    ns_state, _ = _run(state, STATEMENT, False)
    check("非问句不注入（默认/回退一致）",
          not ns_static and not ns_state,
          f"static={ns_static!r} state={ns_state!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
