# -*- coding: utf-8 -*-
"""KP 记忆自述测试。

  1. 用户原句（第一人称 KP 记忆自述）在 `kp_general.txt` 与
     `kp_general_recheck.txt` 两处；
  2. 旧「无中生有」句不在两处，且经只读化改写后仍不出现；
  3. 其他关键提示/工具说明未被删除；
  4. 只读化改写后原句仍在。

运行：``python -X utf8 -B tests/test_kp_memory_self.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SELF_NARRATION = (
    "我的记忆有限，于是我会把过去的记录记在角色卡等册子上，"
    "需要调用时我会先去查找，明确未曾发生过的事件，物品我才会去创造。"
)
OLD_PHRASE = "无中生有"
OLD_PHRASES = (
    "没有的，用时即无中生有",
    "清单里没有的，用时即无中生有",
    "用时即无中生有",
)
# 被替换掉的原第三人称事实约束，不应残留。
OLD_CLAUSES = (
    "已存在、已发生的事实不得编造、改写",
    "可以创造新人物、新细节，但只能作为新事实",
    "先查 gen__read_context 通道",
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
    print("KP 记忆自述：")
    texts: dict[str, str] = {}
    for name in PROMPTS:
        text = (ROOT / "prompts" / name).read_text(encoding="utf-8")
        texts[name] = text
        check(f"{name} 原句在", SELF_NARRATION in text,
              "self narration missing")
        check(f"{name} 原句只出现一次",
              text.count(SELF_NARRATION) == 1,
              f"count={text.count(SELF_NARRATION)}")
        check(f"{name} 旧「无中生有」句不在",
              OLD_PHRASE not in text and
              not any(s in text for s in OLD_PHRASES),
              "old phrase still present")
        missing_old = [c for c in OLD_CLAUSES if c in text]
        check(f"{name} 原第三人称事实约束已移除",
              not missing_old,
              f"still present={missing_old}")
        missing_kept = [
            m for m in PROMPTS[name] if m not in text
        ]
        check(f"{name} 其他关键提示仍在",
              not missing_kept,
              f"missing={missing_kept}")

    # 只读化是运行时生效路径之一：原句仍在、旧句不得被重新带回。
    from coc.assembly import kp_readonly_prompt  # noqa: E402
    for name, text in texts.items():
        ro_text, _stats = kp_readonly_prompt(text)
        check(f"{name} 只读化后原句仍在",
              SELF_NARRATION in ro_text,
              "self narration lost in readonly prompt")
        check(f"{name} 只读化后旧句仍不出现",
              OLD_PHRASE not in ro_text and
              not any(s in ro_text for s in OLD_PHRASES),
              "old phrase reintroduced by kp_readonly_prompt")
        missing_ro = [c for c in OLD_CLAUSES if c in ro_text]
        check(f"{name} 只读化后旧第三人称事实约束不残留",
              not missing_ro,
              f"still present={missing_ro}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
