# -*- coding: utf-8 -*-
"""OOC 限 3 条进 KP 上下文测试（2026-12-12）。

覆盖：
  1. history 含 5 条 type=ooc → 只保留最近 3 条（裁掉最旧两条）；
  2. 保留的 3 条 OOC 顺序不变；
  3. 普通 user / assistant 消息全保留（一条不动）；
  4. 当前 OOC 输入仍作为最后一条 user（本轮 // 仍能触发场外回应）；
  5. assemble 不修改入参 history；
  6. OOC 不足 3 条时全保留；
  7. 开关法：OOC_WINDOW_ENABLED=0 回旧行为（OOC 条目原样进 messages）。

运行：``python -B tests/test_ooc_context.py``
只依赖 engine.context_assembler；不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine.context_assembler import ContextAssembler  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

# 存档里的 history 形状：场外发言 = {"role": "user", "content": ..., "type": "ooc"}
# 5 条 OOC 交错在普通对白里；期望只保留最近 3 条（三/四/五）。
HISTORY = [
    {"role": "user", "content": "我推开门。"},
    {"role": "assistant", "content": "门后很安静。"},
    {"role": "user", "content": "//场外提问一", "type": "ooc"},
    {"role": "assistant", "content": "KP 回答一。"},
    {"role": "user", "content": "//场外提问二", "type": "ooc"},
    {"role": "assistant", "content": "KP 回答二。"},
    {"role": "user", "content": "我走进去。"},
    {"role": "assistant", "content": "屋里有一股霉味。"},
    {"role": "user", "content": "//场外提问三", "type": "ooc"},
    {"role": "assistant", "content": "KP 回答三。"},
    {"role": "user", "content": "//场外提问四", "type": "ooc"},
    {"role": "assistant", "content": "KP 回答四。"},
    {"role": "user", "content": "//场外提问五", "type": "ooc"},
    {"role": "assistant", "content": "KP 回答五。"},
]
OOC_TEXTS = ["//场外提问一", "//场外提问二", "//场外提问三",
             "//场外提问四", "//场外提问五"]
NORMAL_TEXTS = ["我推开门。", "门后很安静。", "我走进去。", "屋里有一股霉味。",
                "KP 回答一。", "KP 回答二。", "KP 回答三。", "KP 回答四。",
                "KP 回答五。"]
CURRENT = "//本轮的场外提问：这个技能怎么用？"

# OOC 不足 3 条：两条都要保留。
HISTORY_TWO_OOC = [
    {"role": "user", "content": "我推开门。"},
    {"role": "assistant", "content": "门后很安静。"},
    {"role": "user", "content": "//只有一条", "type": "ooc"},
    {"role": "assistant", "content": "KP 回答。"},
    {"role": "user", "content": "//只有两条", "type": "ooc"},
]


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _contents(messages: list[dict]) -> list[str]:
    return [m.get("content", "") for m in messages]


def main() -> int:
    origin = config.OOC_WINDOW_ENABLED
    try:
        # ---- 默认（开关=1）：OOC 只保留最近 3 条 ----
        config.OOC_WINDOW_ENABLED = True
        history = copy.deepcopy(HISTORY)
        before = copy.deepcopy(history)
        messages = ContextAssembler().assemble(history, CURRENT)
        texts = _contents(messages)

        kept = [t for t in OOC_TEXTS if t in texts]
        check("5 条 OOC 只保留最近 3 条（裁掉最旧两条）",
              kept == OOC_TEXTS[-3:],
              f"kept={kept} texts={texts}")

        check("保留的 3 条 OOC 顺序不变",
              [texts.index(t) for t in OOC_TEXTS[-3:]]
              == sorted(texts.index(t) for t in OOC_TEXTS[-3:]),
              f"texts={texts}")

        check("普通 user / assistant 消息全保留",
              all(t in texts for t in NORMAL_TEXTS),
              f"missing={[t for t in NORMAL_TEXTS if t not in texts]}")

        check("当前 OOC 输入仍作为最后一条 user",
              bool(messages)
              and messages[-1] == {"role": "user", "content": CURRENT},
              f"last={messages[-1] if messages else None!r}")

        check("assemble 不修改入参 history",
              history == before,
              f"before={before} after={history}")

        # ---- OOC 不足 3 条：全保留 ----
        history_two = copy.deepcopy(HISTORY_TWO_OOC)
        texts_two = _contents(ContextAssembler().assemble(history_two, CURRENT))
        check("OOC 不足 3 条时全保留",
              "//只有一条" in texts_two and "//只有两条" in texts_two,
              f"texts={texts_two}")

        # ---- 开关法：=0 回旧行为 ----
        config.OOC_WINDOW_ENABLED = False
        history_off = copy.deepcopy(HISTORY)
        texts_off = _contents(ContextAssembler().assemble(history_off, CURRENT))
        check("OOC_WINDOW_ENABLED=0 回旧行为（5 条 OOC 原样进 messages）",
              all(t in texts_off for t in OOC_TEXTS),
              f"missing={[t for t in OOC_TEXTS if t not in texts_off]}")
    finally:
        config.OOC_WINDOW_ENABLED = origin

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
