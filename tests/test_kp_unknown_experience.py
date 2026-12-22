# -*- coding: utf-8 -*-
"""KP 未知体验人设测试。

  1. 用户原句（不主动告知所有信息/未知体验）在 `kp_general.txt` 与
     `kp_general_recheck.txt` 两处；
  2. 短约束句（不因助手本能倾倒内情、玩家问才答）在两处；
  3. 既有记忆自述仍在（不删现有自述）；
  4. 其他关键提示/工具说明未被删除；
  5. 只读化改写后两句仍在。

运行：``python -X utf8 -B tests/test_kp_unknown_experience.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

UNKNOWN_SENTENCE = "我没有告知玩家所有信息的义务；未知的体验也是最好的体验。"
UNKNOWN_CONSTRAINT = "不因助手本能主动倾倒全部内情；玩家问才答，保留未知。"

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
    print("KP 未知体验人设：")
    texts: dict[str, str] = {}
    for name in PROMPTS:
        text = (ROOT / "prompts" / name).read_text(encoding="utf-8")
        texts[name] = text
        check(f"{name} 原句在", UNKNOWN_SENTENCE in text,
              "unknown-experience sentence missing")
        check(f"{name} 原句只出现一次",
              text.count(UNKNOWN_SENTENCE) == 1,
              f"count={text.count(UNKNOWN_SENTENCE)}")
        check(f"{name} 短约束句在", UNKNOWN_CONSTRAINT in text,
              "unknown-experience constraint missing")
        check(f"{name} 短约束句只出现一次",
              text.count(UNKNOWN_CONSTRAINT) == 1,
              f"count={text.count(UNKNOWN_CONSTRAINT)}")
        check(f"{name} 记忆自述仍在", SELF_NARRATION in text,
              "self narration missing")
        missing_kept = [m for m in PROMPTS[name] if m not in text]
        check(f"{name} 其他关键提示仍在",
              not missing_kept,
              f"missing={missing_kept}")

    # 只读化是运行时生效路径之一：两句与原记忆自述仍在。
    from coc.assembly import kp_readonly_prompt  # noqa: E402
    for name, text in texts.items():
        ro_text, _stats = kp_readonly_prompt(text)
        check(f"{name} 只读化后原句仍在",
              UNKNOWN_SENTENCE in ro_text,
              "unknown-experience sentence lost in readonly prompt")
        check(f"{name} 只读化后短约束句仍在",
              UNKNOWN_CONSTRAINT in ro_text,
              "unknown-experience constraint lost in readonly prompt")
        check(f"{name} 只读化后记忆自述仍在",
              SELF_NARRATION in ro_text,
              "self narration lost in readonly prompt")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
