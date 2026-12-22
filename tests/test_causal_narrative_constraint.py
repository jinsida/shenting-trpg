# -*- coding: utf-8 -*-
"""KP 因果叙事约束测试。

  1. 因果句逐字在 `kp_general.txt` 与 `kp_general_recheck.txt` 两处；
  2. 因果句紧随记忆自述（位置在记忆自述附近）；
  3. 既有记忆自述仍在（不删现有自述）；
  4. 其他关键提示/工具说明未被删除；
  5. 只读化改写后因果句仍在。

运行：``python -X utf8 -B tests/test_causal_narrative_constraint.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CAUSAL_SENTENCE = (
    "已登记的状态发生变化时，必须有原因和逻辑（A导致B）；"
    "不能无因跳变，也不能改写已发生的事。"
)

OLD_CAUSAL_SENTENCE = (
    "已登记的状态发生变化时，我必须写出因果：因为A，所以B；"
    "不能无因跳变，也不能改写已发生的事。"
)

SELF_NARRATION = (
    "我的记忆有限，于是我会把过去的记录记在角色卡等册子上，"
    "需要调用时我会先去查找，明确未曾发生过的事件，物品我才会去创造。"
)

PROMPTS = {
    "kp_general.txt": (
        "我是一位经验丰富的守秘人（KP）",
        "【世界物理】",
        "【表达】",
        "【语感示例】",
        "【实体命名】",
        "【判断尺度】",
        "【OOC 通道】",
        "玩家没声明的行为，我不替他写",
    ),
    "kp_general_recheck.txt": (
        "我是一位经验丰富的守秘人（KP）",
        "【世界物理】",
        "【身份与表达】",
        "【语感示例】",
        "【实体命名】",
        "【判断尺度】",
        "【第一设计原则：只预设状态，不预设剧情】",
        "【一致性纪律】",
        "【场外发言】",
        "【被追问系统相关问题的标准应对】",
        "玩家没声明的行为，我不替他写",
    ),
}

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def main() -> int:
    print("KP 因果叙事约束：")
    texts: dict[str, str] = {}
    for name in PROMPTS:
        text = (ROOT / "prompts" / name).read_text(encoding="utf-8")
        texts[name] = text
        check(f"{name} 因果句在", CAUSAL_SENTENCE in text,
              "causal narrative sentence missing")
        check(f"{name} 因果句只出现一次",
              text.count(CAUSAL_SENTENCE) == 1,
              f"count={text.count(CAUSAL_SENTENCE)}")
        check(f"{name} 旧因果句不在", OLD_CAUSAL_SENTENCE not in text,
              "old causal sentence still present")
        check(f"{name} 因果句紧随记忆自述",
              (SELF_NARRATION + "\n" + CAUSAL_SENTENCE) in text,
              "causal sentence not adjacent to self narration")
        check(f"{name} 记忆自述仍在", SELF_NARRATION in text,
              "self narration missing")
        missing_kept = [m for m in PROMPTS[name] if m not in text]
        check(f"{name} 其他关键提示仍在",
              not missing_kept,
              f"missing={missing_kept}")

    # 只读化是运行时生效路径之一：因果句与原记忆自述仍在。
    from coc.assembly import kp_readonly_prompt  # noqa: E402
    for name, text in texts.items():
        ro_text, _stats = kp_readonly_prompt(text)
        check(f"{name} 只读化后因果句仍在",
              CAUSAL_SENTENCE in ro_text,
              "causal narrative sentence lost in readonly prompt")
        check(f"{name} 只读化后记忆自述仍在",
              SELF_NARRATION in ro_text,
              "self narration lost in readonly prompt")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
