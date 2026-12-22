# -*- coding: utf-8 -*-
"""工具退役第一批/第二批/第三批测试。

  1. KP 默认菜单移除第一批 3 件（coc__check / coc__san_check /
     trunk__add_possession）、第二批 4 件查询工具（gen__query_foundation /
     gen__query_content / gen__query_pc_profile / gen__query_npc_location）
     与第三批 1 件 gen__log_imprint；
  2. 其余 15 件工具不变（含唯一只读入口 gen__query_state，集合与顺序与基线一致）；
  3. 程序实现与状态路径保留：网关仍注册/可直调十一件退役工具；
 4. 提示词不再出现退役工具名；
  5. 退役不受 COC_DICE_PAUSE 开关影响（默认菜单始终剔除）；
 6.：gen__read_context 退出菜单、gen__query_state 加入菜单
     （菜单 15、注册表 26），不恢复已退役的 4 件 query 工具；
 PC 移动收口：LOCATION_SCENE_GRAPH_ENABLED 缺省 1，B=1 时
     gen__note_location 不注册（网关 26 → 25；KP 菜单仍 14），显式 B=0 回退。

口径说明：第一批后默认菜单 21 件（其中 coc__check / coc__san_check 已被
COC_DICE_PAUSE 默认隐藏，实际可见退役 1 件）；第二批再剔除 4 件查询工具，
菜单 21 → 17；第三批剔除 gen__log_imprint（player_imprint 自动捕获保留、
工具实现保留），菜单 17 → 16；只读通道新增 gen__read_context 后菜单 16 → 17
（以实测为准）。

运行：``python -X utf8 -B tests/test_tool_retirement.py``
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

import config  # noqa: E402
from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

RETIRED = (
    "coc__check",
    "coc__san_check",
    "trunk__add_possession",
    "gen__query_foundation",
    "gen__query_content",
    "gen__query_pc_profile",
    "gen__query_npc_location",
    "gen__log_imprint",
    "gen__register_entity",
    "gen__acquire_item",
    "gen__read_context",
    "gen__note_location",
    "gen__advance_time",
    "trunk__change_hp",
    "gen__update_npc_state",
    "gen__npc_depart",
    "gen__register_clue",
    "gen__register_content",
    "gen__note_time_context",
    "gen__set_slice_mode",
    "gen__reveal_undercurrent",
    "gen__use_ammo",
    "gen__note_temp",
    "gen__stage_major_event",
    "gen__bond_event",
)

EXPECTED_MENU = (
    "gen__query_state",
)

# 网关注册表 25 件 = 13 菜单 + 12 退役（退役工具仍注册、可直调）；
# B=1 缺省下 gen__note_location 不注册（game_loop 单写面让位），显式 B=0 回退。
GATEWAY_RETIRED = tuple(n for n in RETIRED if n != "gen__note_location")
EXPECTED_GATEWAY = tuple(sorted((*EXPECTED_MENU, *GATEWAY_RETIRED)))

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
    print("工具退役第一批/第二批：")
    with tempfile.TemporaryDirectory(prefix="tool-retirement-") as tmp_saves:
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
        check("KP 默认菜单 21 → 实测 1（Phase7 后台化后）",
              len(menu) == 1,
              f"menu={len(menu)} names={menu}")
        check("Phase7 后退役二十五件工具不在 KP 默认菜单",
              all(n not in menu for n in RETIRED),
              f"present={[n for n in RETIRED if n in menu]}")
        check("唯一只读入口 gen__query_state 在菜单；gen__read_context 已退出",
              "gen__query_state" in menu and "gen__read_context" not in menu,
              f"menu={menu}")
        check("菜单只保留 gen__query_state（集合与顺序）",
              tuple(menu) == EXPECTED_MENU,
              f"diff_add={[n for n in menu if n not in EXPECTED_MENU]} "
              f"diff_miss={[n for n in EXPECTED_MENU if n not in menu]}")
        check("网关注册表 25 件（B=1 缺省不注册 note_location；其余 24 件退役工具保留）",
              len(gw) == 25
              and tuple(sorted(gw)) == EXPECTED_GATEWAY
              and all(engine.gateway.has_tool(n) for n in GATEWAY_RETIRED)
              and not engine.gateway.has_tool("gen__note_location"),
              f"gw={len(gw)} "
              f"has={[engine.gateway.has_tool(n) for n in GATEWAY_RETIRED]} "
              f"note_location={engine.gateway.has_tool('gen__note_location')}")

        # 程序直调路径仍可用：coc__check 真实执行返回骰值/成败等级。
        stats = engine.rules.roll_stats()
        engine.new_game({
            "name": "林远", "age": 27, "gender": "男",
            "bg": "来查访叔父死因的记者",
            "attributes": stats["attributes"],
            "skills": {**engine.rules.cfg["skills"]["defaults"],
                       "侦查": 50, "聆听": 50},
        })
        check_res = await engine.gateway.execute("coc__check", {"skill": "幸运"})
        check("coc__check 网关直调仍可用（返回骰值/成败等级）",
              isinstance(check_res, dict)
              and "roll" in check_res
              and "success_level" in check_res,
              str(check_res)[:160])

        # COC_DICE_PAUSE=0 是既有回退开关，退役工具仍不回到 KP 菜单（程序路径不动）。
        old_pause = getattr(config, "COC_DICE_PAUSE", True)
        try:
            config.COC_DICE_PAUSE = False
            menu_pause_off = _tool_names(engine.kp_tools())
        finally:
            config.COC_DICE_PAUSE = old_pause
        check("COC_DICE_PAUSE=0 时退役二十五件仍不在 KP 菜单",
              all(n not in menu_pause_off for n in RETIRED)
              and len(menu_pause_off) == 1,
              f"menu={len(menu_pause_off)}")
        check("恢复缺省后菜单仍为 1 件",
              len(_tool_names(engine.kp_tools())) == 1,
              f"menu={len(_tool_names(engine.kp_tools()))}")

        prompt = (ROOT / "prompts" / "kp_general.txt").read_text(encoding="utf-8")
        check("提示词不含退役工具名",
              all(n not in prompt for n in RETIRED),
              f"present={[n for n in RETIRED if n in prompt]}")
        check("提示词不再承载完整工具清单（工具面由菜单/schema 承载）",
              "gen__query_state" not in prompt and "后台会记录" not in prompt,
              "static still carries tool list")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
