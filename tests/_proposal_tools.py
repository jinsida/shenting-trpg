# -*- coding: utf-8 -*-
"""模块提案工具单一期望清单（测试静态断言用）。

每迁移一支生产工具到两阶段提案，只在此处登记一次；
B08 / A08 / N08 / L09 等静态断言统一引用 ``PROPOSAL_TOOL_FILES``。

清单是显式期望（非自动发现）：只有被有意迁移的模块工具才允许
在 ``coc/`` 与 ``modules/`` 中声明 ``write_mode="proposal"``。

``PROPOSAL_TOOL_COUNTS`` 是各模块当前已迁移工具的集中计数：
同文件新增/迁移工具时只改此处。

``EXPECTED_HOOK_TOOLS`` 是已迁移到提案通道的 ``on_round_end`` 钩子集中清单：
各钩子专项静态断言引用它，不硬编码钩子工具名。

``ROUND1_HOOK_TOOLS`` 是第 1 轮整机会产出的 ``on_round_end`` 钩子子集：
``world_update.on_round_end`` 受 ``interval=5`` 门控，第 1 轮无提案，

``ROUND1_PLAYER_INPUT_HOOK_TOOLS`` 是第 1 轮整机会产出的 ``on_player_input``
钩子子集：当前迁移 ``chaos_seed.on_player_input``、
``absurdity_check.on_player_input``、
``player_state_awareness.on_player_input`` 与
``threat_rhythm.on_player_input``（每轮都会写
``chaos.current`` / ``wildcard.current`` / ``player_state.current`` /
``threat.level``，因此第 1 轮必产提案）。
"""
from __future__ import annotations

PROPOSAL_TOOL_FILES: tuple[str, ...] = (
    "coc/clue_chain.py",
    "coc/major_event.py",
    "coc/social_rapport.py",
    "coc/time_flow.py",
    "coc/undercurrent.py",
    "coc/npc_behavior.py",
    "coc/player_imprint.py",
    "coc/world_foundation_slice.py",
    "coc/structured_extraction.py",
    "coc/trunk_tools.py",
)

PROPOSAL_TOOL_COUNTS: dict[str, int] = {
    "structured_extraction": 6,
    "trunk_tools": 2,
}

EXPECTED_HOOK_TOOLS: tuple[str, ...] = (
    "hook__clue_chain__on_round_end",
    "hook__undercurrent__on_round_end",
    "hook__check_trigger__on_round_end",
    "hook__wild_reversal__on_round_end",
    "hook__world_update__on_round_end",
    "hook__consistency_check__on_round_end",
    "hook__time_flow__on_round_end",
    "hook__tag_settling__on_round_end",
    "hook__player_imprint__on_round_end",
    "hook__structured_extraction__on_round_end",
    "hook__placement_guard__on_round_end",
)

ROUND1_HOOK_TOOLS: tuple[str, ...] = (
    "hook__clue_chain__on_round_end",
    "hook__undercurrent__on_round_end",
    "hook__check_trigger__on_round_end",
    "hook__wild_reversal__on_round_end",
    "hook__consistency_check__on_round_end",
    "hook__time_flow__on_round_end",
)

ROUND1_PLAYER_INPUT_HOOK_TOOLS: tuple[str, ...] = (
    "hook__chaos_seed__on_player_input",
    "hook__absurdity_check__on_player_input",
    "hook__player_state_awareness__on_player_input",
    "hook__threat_rhythm__on_player_input",
)
