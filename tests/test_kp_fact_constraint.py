# -*- coding: utf-8 -*-
"""KP 事实约束测试。

原第三人称事实约束已由用户第一人称记忆自述替换（约定
  1. `prompts/kp_general.txt` 不含旧句「没有的，用时即无中生有」；
  2. 用户原句（第一人称记忆自述）在提示词里；
  3. 原第三人称事实约束已移除；
  4. 其他关键提示/工具说明未被删除；
  5. 运行时只读化改写（既有纯函数）不重新引入旧句，原句仍在。

运行：``python -X utf8 -B tests/test_kp_fact_constraint.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OLD_SENTENCE = "没有的，用时即无中生有"
OLD_PHRASE = "用时即无中生有"

# 新的第一人称记忆自述必须逐字出现在提示词里。
SELF_NARRATION = (
    "我的记忆有限，于是我会把过去的记录记在角色卡等册子上，"
    "需要调用时我会先去查找，明确未曾发生过的事件，物品我才会去创造。"
)

# 原第三人称事实约束已替换，不应残留。
OLD_CLAUSES = (
    "已存在、已发生的事实不得编造、改写",
    "可以创造新人物、新细节，但只能作为新事实",
    "先查 gen__read_context 通道",
)

# 不改其他提示：原有身份 / 世界物理 / 文风 / 叙事边界 / OOC / 判断尺度仍在。
KEPT_MARKERS = (
    "我是一位经验丰富的守秘人（KP）",
    "【世界物理】",
    "【表达】",
    "【语感示例】",
    "【实体命名】",
    "【判断尺度】",
    "【OOC 通道】",
)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def main() -> int:
    print("KP 事实约束：")
    prompt = (ROOT / "prompts" / "kp_general.txt").read_text(encoding="utf-8")

    check("旧句「没有的，用时即无中生有」不在提示词",
          OLD_SENTENCE not in prompt,
          "old sentence still present")
    check("旧短语「用时即无中生有」不在提示词",
          OLD_PHRASE not in prompt,
          "old phrase still present")

    check("第一人称记忆自述原句在提示词",
          SELF_NARRATION in prompt,
          "self narration missing")

    leftover = [c for c in OLD_CLAUSES if c in prompt]
    check("原第三人称事实约束已移除",
          not leftover,
          f"still present={leftover}")

    missing_kept = [m for m in KEPT_MARKERS if m not in prompt]
    check("其他关键提示未删除",
          not missing_kept,
          f"missing={missing_kept}")

    # 既有只读化改写路径不能把旧句重新带回生效文本（不改代码，只调用纯函数）。
    from coc.assembly import kp_readonly_prompt  # noqa: E402
    ro_text, _stats = kp_readonly_prompt(prompt)
    check("只读化改写后旧句仍不出现",
          OLD_SENTENCE not in ro_text and OLD_PHRASE not in ro_text,
          "old phrase reintroduced by kp_readonly_prompt")
    check("只读化改写后原句仍在",
          SELF_NARRATION in ro_text,
          "self narration lost by kp_readonly_prompt")
    leftover_ro = [c for c in OLD_CLAUSES if c in ro_text]
    check("只读化改写后旧第三人称事实约束不残留",
          not leftover_ro,
          f"still present={leftover_ro}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
