# -*- coding: utf-8 -*-
"""advance_time 提示词退役测试。

Phase4 把 gen__advance_time 退出 KP 菜单与静态提示：时间由后台从 KP 叙事
抽取 world.time fact_proposal，经 ProposalScope/commit_round 提交阶段写。
本文件原“提示词枚举对齐”断言随之更新为：
  1. prompts/kp_general.txt / kp_general_recheck.txt 不再出现 advance_time；
  2. 内部工具契约（event_schema 枚举）保留，不因退役删除；
  3. static 不再承载工具清单（Phase8：工具面由菜单/schema 承载）；
  4. 时间规则（brief/substantial/long_travel、单轮上限、长途跨轮）仍在
     coc/time_flow.py 的运行时代码里。

运行：``python -X utf8 -B tests/test_prompt_advance_time_enum.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.event_schema import _ENUM_FIELDS  # noqa: E402

NEW_ENUM = ("brief", "substantial", "long_travel")

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def main() -> int:
    print("advance_time 提示词退役：")
    prompt = (ROOT / "prompts" / "kp_general.txt").read_text(encoding="utf-8")
    recheck = (ROOT / "prompts" / "kp_general_recheck.txt").read_text(
        encoding="utf-8")
    time_flow = (ROOT / "coc" / "time_flow.py").read_text(encoding="utf-8")

    check("两份提示词均不再出现 advance_time 操作说明",
          "advance_time" not in prompt and "advance_time" not in recheck,
          f"general={'advance_time' in prompt} "
          f"recheck={'advance_time' in recheck}")

    schema_enum = tuple(_ENUM_FIELDS.get("advance_time", {}).get(
        "action_type", ()))
    check("内部工具契约保留（event_schema 枚举不变）",
          schema_enum == NEW_ENUM,
          f"schema={schema_enum}")

    check("时间三值规则仍在 time_flow 运行时代码（brief/substantial/long_travel）",
          all(v in time_flow for v in NEW_ENUM)
          and "long_travel_cost" in time_flow
          and "max_advance_per_round" in time_flow
          and "travel_remaining" in time_flow,
          "time rules missing in time_flow.py")

    check("static 不再承载工具清单（工具面由菜单/schema 承载）",
          all(token not in prompt and token not in recheck for token in
              ("gen__query_state", "【工具调用】",
               "地点由后台按叙事/移动意图更新"))
          and "季节/年份在叙事中写清即可" not in recheck,
          "static still carries tool manual")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
