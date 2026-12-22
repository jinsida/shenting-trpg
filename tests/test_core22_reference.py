# -*- coding: utf-8 -*-
"""核心 22 模块参考配置契约测试。

1. `config.MODULE_DEFAULTS` 共 26 个模块；
2. 22 个核心模块默认开、4 个封存模块默认关；
3. 四个封存模块名精确；
4. `start_reference.bat` 存在且含五个 R5 env 开关；
5. 默认 `TOOL_TWO_PHASE_ENABLED=0` 不变。

依据宪法：开关法（参考配置显式 opt-in、默认不变、可显式回退）、
分工原则（测试只锁定配置口径，不替代运行时状态往返与 KP 对照证据）。

运行：``python -B tests/test_core22_reference.py``
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 默认口径 = 不设开关 env；清掉外部 shell 可能带进来的覆盖后再 import config。
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)

import config  # noqa: E402

CORE_A = (
    "module_config_parser",
    "world_foundation_slice",
    "time_flow",
    "clue_chain",
    "structured_extraction",
    "player_imprint",
    "npc_behavior",
    "social_rapport",
    "world_update",
    "tag_settling",
    "contact_log",
)
CORE_B = (
    "check_trigger",
    "chaos_seed",
    "undercurrent",
    "major_event",
    "threat_rhythm",
    "wild_reversal",
    "consistency_check",
    "persona_silhouette",
)
CORE_C = (
    "theme_consistency",
    "entity_whitelist",
    "personality_mimicry",
)
CORE22 = CORE_A + CORE_B + CORE_C

# 封存 4 个，参考配置中保持关闭。
SEALED = (
    "player_state_awareness",
    "emotional_response",
    "absurdity_check",
    "personality_mask",
)

# R5 五个目标开关（`docs/REFERENCE_PROFILE.md` / `start_reference.bat`）。
R5_SWITCHES = (
    "FACT_WRITEBACK_ENABLED",
    "FACT_COMMIT_ENABLED",
    "ADJUDICATION_ENABLED",
    "SCENE_SCOPED_ENTITIES",
    "LOC_INTENT_PIPELINE",
)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def main() -> int:
    print("Core22 Reference Profile (26 modules / 22 on / 4 sealed off / R5):")

    defaults = config.MODULE_DEFAULTS

    check("config.MODULE_DEFAULTS 共 26 个模块",
          len(defaults) == 26,
          f"count={len(defaults)} keys={sorted(defaults)}")

    on = sorted(k for k, v in defaults.items() if v)
    off = sorted(k for k, v in defaults.items() if not v)
    check("22 个核心模块默认开",
          len(CORE22) == 22
          and len(on) == 22
          and set(on) == set(CORE22),
          f"on_count={len(on)} expected={sorted(CORE22)} actual={on}")
    check("4 个封存模块默认关",
          len(SEALED) == 4
          and len(off) == 4
          and set(off) == set(SEALED),
          f"off_count={len(off)} expected={sorted(SEALED)} actual={off}")
    check("四个封存模块名精确（且 22/4 无重叠、覆盖全部 26）",
          tuple(sorted(SEALED)) == (
              "absurdity_check", "emotional_response",
              "personality_mask", "player_state_awareness",
          )
          and set(CORE22).isdisjoint(SEALED)
          and set(CORE22) | set(SEALED) == set(defaults),
          f"sealed={sorted(SEALED)} "
          f"overlap={sorted(set(CORE22) & set(SEALED))} "
          f"missing={sorted(set(defaults) - set(CORE22) - set(SEALED))}")

    bat = ROOT / "start_reference.bat"
    bat_text = bat.read_text(encoding="utf-8") if bat.is_file() else ""
    missing = [name for name in R5_SWITCHES
               if f'set "{name}=1"' not in bat_text]
    check("start_reference.bat 存在且含五个 R5 env 开关",
          bat.is_file() and not missing,
          f"exists={bat.is_file()} missing={missing}")

    check("默认 TOOL_TWO_PHASE_ENABLED=0 不变",
          config.TOOL_TWO_PHASE_ENABLED is False,
          f"got={config.TOOL_TWO_PHASE_ENABLED!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
