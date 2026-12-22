# -*- coding: utf-8 -*-
"""核心 22 模块 reads 声明合同。


锁定全部 22 个核心模块的 reads 声明（按源码实际 get_data / 状态读口）：
- 审计59 补齐 8 模块：theme_consistency / check_trigger / time_flow /
  chaos_seed / wild_reversal / world_foundation_slice / contact_log /
  consistency_check；
- 审计60 补齐 3 模块：structured_extraction +clock/+entity_entry/
  +world_foundation；world_update +world_foundation；
  world_foundation_slice 去除未实际读取的 tag；
- 其余核心模块锁定既有声明，任何漂移使本测试变红。

依据宪法：
- 完成 = 物理闭环：声明必须能被测试直接证伪，不靠文档措辞；
- 分工原则：程序只锁定读取面合同，不改写路径、默认与钩子；
- 剃刀原理：只扩这一份声明合同测试，不新增测试文件、不扩行为测试范围。

运行：``python -X utf8 -B tests/test_core22_reads_contract.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__`` / ``*.pyc``。）
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc.module_registry import MODULE_CLASSES  # noqa: E402

# 核心 22（A 11 / B 8 / C 3），与 test_core22_reference.py 同一清单。
CORE_A = (
    "module_config_parser", "world_foundation_slice", "time_flow",
    "clue_chain", "structured_extraction", "player_imprint",
    "npc_behavior", "social_rapport", "world_update", "tag_settling",
    "contact_log",
)
CORE_B = (
    "check_trigger", "chaos_seed", "undercurrent", "major_event",
    "threat_rhythm", "wild_reversal", "consistency_check",
    "persona_silhouette",
)
CORE_C = ("theme_consistency", "entity_whitelist", "personality_mimicry")
CORE22 = CORE_A + CORE_B + CORE_C

_READS_BY_NAME = {cls.name: cls.reads for cls in MODULE_CLASSES}

# 合同口径：全部为「原声明 ∪ 源码实际读取面」，不允许额外漂移。
EXPECTED_READS = {
    "module_config_parser": set(),
    "world_foundation_slice": {
        "slice", "entity", "clue", "world_foundation", "npc_bg",
        "imprint", "extraction", "entity_entry",
    },
    "time_flow": {"clock", "world_foundation"},
    "clue_chain": {"clue", "entity"},
    "structured_extraction": {
        "entity", "extraction", "tag", "event_log", "npc_location",
        "clock", "entity_entry", "world_foundation",
    },
    "player_imprint": {"imprint", "entity", "tag"},
    "npc_behavior": {"npc_bg", "entity", "tag"},
    "social_rapport": {"rapport", "entity"},
    "world_update": {"imprint", "world_foundation"},
    "tag_settling": {"tag", "entity"},
    "contact_log": {"clock", "contact_log", "tag", "entity"},
    "check_trigger": {"check_meta"},
    "chaos_seed": {"chaos", "undercurrent", "world_foundation"},
    "undercurrent": {"undercurrent", "clue"},
    "major_event": {"major_event", "undercurrent", "entity"},
    "threat_rhythm": {"threat", "undercurrent", "player_state",
                      "entity", "tag"},
    "wild_reversal": {"wildcard", "world_foundation"},
    "consistency_check": {
        "entity", "tag", "clock", "entity_entry", "entity_card",
        "slot_binding", "world_foundation",
    },
    "persona_silhouette": {"tag", "entity"},
    "theme_consistency": {"world_foundation"},
    "entity_whitelist": {"entity", "extraction", "scene"},
    "personality_mimicry": {"entity", "tag", "chaos"},
}

# 审计59 点名的 8 处缺口：声明必须补上的类型。
AUDIT59_GAP_READS = {
    "theme_consistency": {"world_foundation"},
    "check_trigger": {"check_meta"},
    "time_flow": {"clock", "world_foundation"},
    "chaos_seed": {"world_foundation"},
    "wild_reversal": {"world_foundation"},
    "world_foundation_slice": {
        "world_foundation", "npc_bg", "imprint", "extraction", "entity_entry",
    },
    "contact_log": {"clock", "contact_log", "tag", "entity"},
    "consistency_check": {"world_foundation"},
}

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def main() -> int:
    print("Core22 reads contract（全部22核心模块声明锁定，审计59/60 收口）：")

    check("锁定模块数 = 22 且覆盖核心22清单",
          len(EXPECTED_READS) == 22
          and set(EXPECTED_READS) == set(CORE22),
          f"expected={sorted(EXPECTED_READS)} core22={sorted(CORE22)}")

    for name in CORE22:
        expected = EXPECTED_READS[name]
        actual = _READS_BY_NAME.get(name)
        check(f"{name}.reads 为 set",
              isinstance(actual, set),
              f"type={type(actual).__name__}")
        check(f"{name}.reads == 合同集合",
              isinstance(actual, set) and actual == expected,
              f"missing={sorted(expected - set(actual or ()))} "
              f"extra={sorted(set(actual or ()) - expected)} "
              f"actual={sorted(set(actual or ()))}")
        if name in AUDIT59_GAP_READS:
            gap = AUDIT59_GAP_READS[name]
            check(f"{name}.reads 覆盖审计59缺口",
                  isinstance(actual, set) and gap <= actual,
                  f"missing_gap={sorted(gap - set(actual or ()))}")

    # 审计60 保留项：三处 reads 声明修正。
    check("structured_extraction.reads 补齐 clock/entity_entry/world_foundation",
          {"clock", "entity_entry", "world_foundation"}
          <= set(_READS_BY_NAME.get("structured_extraction") or ()),
          f"actual={sorted(_READS_BY_NAME.get('structured_extraction') or ())}")
    check("world_update.reads 补齐 world_foundation",
          "world_foundation"
          in set(_READS_BY_NAME.get("world_update") or ()),
          f"actual={sorted(_READS_BY_NAME.get('world_update') or ())}")
    check("world_foundation_slice.reads 去除未实际读取的 tag",
          "tag" not in set(_READS_BY_NAME.get("world_foundation_slice") or ()),
          f"actual={sorted(_READS_BY_NAME.get('world_foundation_slice') or ())}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
