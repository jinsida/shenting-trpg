# -*- coding: utf-8 -*-
"""工具退役第三批测试。

  1. KP 默认菜单移除 gen__log_imprint；
  2. 菜单 17 → 16，再新增只读通道 gen__read_context 后为 17；
     其余 17 件工具不变（集合与顺序与基线一致）；
  3. 程序实现保留：网关仍注册/可直调 gen__log_imprint（注册表 25 件）；
  4. player_imprint 自动捕获保留（工具日志 → 印记仍生效）；
  5. 提示词不再出现 gen__log_imprint，其余关键工具说明仍在。

运行：``python -X utf8 -B tests/test_tool_retirement_batch3.py``
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

RETIRED_BATCH3 = (
    "gen__log_imprint",
)

# 第一、二批已退役（仍在注册表，仅不在 KP 菜单）。
RETIRED_BATCH1 = (
    "coc__check",
    "coc__san_check",
    "trunk__add_possession",
)
RETIRED_BATCH2 = (
    "gen__query_foundation",
    "gen__query_content",
    "gen__query_pc_profile",
    "gen__query_npc_location",
)
RETIRED_BATCH4 = (
    "gen__register_entity",
)
RETIRED_BLUEPRINT = (
    "gen__acquire_item",
    "gen__read_context",
)
RETIRED_EARLIER = RETIRED_BATCH1 + RETIRED_BATCH2

# 该工具（网关 26 → 25），显式 B=0 回退保留注册。
RETIRED_PC_MOVE = (
    "gen__note_location",
)
# 接管；内部 handler / gateway 直调保留）。
RETIRED_TIME = (
    "gen__advance_time",
)
RETIRED_PHASE6 = (
    "trunk__change_hp",
    "gen__update_npc_state",
    "gen__npc_depart",
    "gen__register_clue",
    "gen__register_content",
)
RETIRED_PHASE7 = (
    "gen__note_time_context",
    "gen__set_slice_mode",
    "gen__reveal_undercurrent",
    "gen__use_ammo",
    "gen__note_temp",
    "gen__stage_major_event",
    "gen__bond_event",
)

# Phase7 后 KP 默认菜单只保留唯一只读入口 gen__query_state。
EXPECTED_MENU = (
    "gen__query_state",
)

# 网关注册表 25 件 = 1 菜单 + 本批 1 件 + 前两批 7 件 + 第四批 1 件 +
# B=1 缺省下 gen__note_location 不注册。
EXPECTED_GATEWAY = tuple(sorted((*EXPECTED_MENU, *RETIRED_BATCH3, *RETIRED_EARLIER, *RETIRED_BATCH4, *RETIRED_BLUEPRINT, *RETIRED_TIME, *RETIRED_PHASE6, *RETIRED_PHASE7)))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _tool_names(tools: list[dict]) -> list[str]:
    return [str(((t or {}).get("function") or {}).get("name") or "") for t in tools]


async def main() -> int:
    print("工具退役第三批：")
    with tempfile.TemporaryDirectory(prefix="tool-retirement-3-") as tmp_saves:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=ERROR_HINTS),
            saves_dir=tmp_saves,
        )
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        engine.get_module("module_config_parser").load_config()

        menu = _tool_names(engine.kp_tools())
        gw = _tool_names(engine.gateway.openai_tools())

        check("29 模块仍注册（26 MODULE_CLASSES + scene_graph + recall_contract + location_authority 装配模块）",
              len(engine.bus.all_modules()) == 29,
              f"modules={len(engine.bus.all_modules())}")
        check("KP 默认菜单 17 → 实测 1（Phase7 后台化后）",
              len(menu) == 1,
              f"menu={len(menu)} names={menu}")
        check("gen__log_imprint 不在 KP 默认菜单",
              all(n not in menu for n in RETIRED_BATCH3),
              f"present={[n for n in RETIRED_BATCH3 if n in menu]}")
        check("第四批 gen__register_entity 不在 KP 默认菜单",
              all(n not in menu for n in RETIRED_BATCH4),
              f"present={[n for n in RETIRED_BATCH4 if n in menu]}")
        check("前两批 7 件退役工具仍不在 KP 默认菜单",
              all(n not in menu for n in RETIRED_EARLIER),
              f"present={[n for n in RETIRED_EARLIER if n in menu]}")
        check("蓝图批次 gen__acquire_item/gen__read_context 不在 KP 菜单",
              all(n not in menu for n in RETIRED_BLUEPRINT),
              f"present={[n for n in RETIRED_BLUEPRINT if n in menu]}")
        check("架构收口 gen__note_location 不在 KP 菜单",
              all(n not in menu for n in RETIRED_PC_MOVE),
              f"present={[n for n in RETIRED_PC_MOVE if n in menu]}")
        check("Phase4 gen__advance_time 不在 KP 菜单",
              all(n not in menu for n in RETIRED_TIME),
              f"present={[n for n in RETIRED_TIME if n in menu]}")
        check("Phase6 五件工具不在 KP 菜单",
              all(n not in menu for n in RETIRED_PHASE6),
              f"present={[n for n in RETIRED_PHASE6 if n in menu]}")
        check("Phase7 七件工具不在 KP 菜单",
              all(n not in menu for n in RETIRED_PHASE7),
              f"present={[n for n in RETIRED_PHASE7 if n in menu]}")
        check("唯一只读入口 gen__query_state 在菜单",
              "gen__query_state" in menu,
              f"menu={menu}")
        check("菜单只保留 gen__query_state（集合与顺序）",
              tuple(menu) == EXPECTED_MENU,
              f"diff_add={[n for n in menu if n not in EXPECTED_MENU]} "
              f"diff_miss={[n for n in EXPECTED_MENU if n not in menu]}")
        check("网关注册表 25 件且含 gen__log_imprint（B=1 缺省不注册 note_location）",
              len(gw) == 25
              and tuple(sorted(gw)) == EXPECTED_GATEWAY
              and all(engine.gateway.has_tool(n) for n in RETIRED_BATCH3)
              and not engine.gateway.has_tool("gen__note_location"),
              f"gw={len(gw)} has={[engine.gateway.has_tool(n) for n in RETIRED_BATCH3]} "
              f"note_location={engine.gateway.has_tool('gen__note_location')}")

        # player_imprint 自动捕获保留：工具日志 → 印记仍生效。
        imprint = engine.get_module("player_imprint")
        ctx = engine.module_ctx("player_imprint", "retirement-3", 1)
        imprint.on_round_end(
            ctx, "",
            [{"name": "trunk__change_hp",
              "result": {"hp_before": 10, "hp_after": 8}}],
        )
        log = engine.state.get_data("imprint", "log", []) or []
        check("player_imprint 自动捕获保留（HP 变化自动生成印记）",
              any(e.get("action") == "受伤（HP -2）" for e in log),
              f"log={log}")

        # 程序直调路径仍可用：gen__log_imprint 真实执行并写入印记。
        direct = await engine.gateway.execute("gen__log_imprint",
                                              {"action": "测试行为"})
        check("gen__log_imprint 网关直调仍可用（返回 logged=True）",
              isinstance(direct, dict) and direct.get("logged") is True,
              str(direct)[:160])

        prompt = (ROOT / "prompts" / "kp_general.txt").read_text(encoding="utf-8")
        check("提示词不含 gen__log_imprint",
              "gen__log_imprint" not in prompt,
              f"present={'gen__log_imprint' in prompt}")
        check("提示词不再承载完整工具清单（工具面由菜单/schema 承载）",
              "gen__query_state" not in prompt and "后台会记录" not in prompt,
              "static still carries tool list")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
