"""
可插拔模块：野性反转
==================================
- 仅 KP 层：打破剧情僵局（连续 N 轮无实质进展时，允许引入出人意料但可回溯伏笔的转折）
- 与 KP 标签联动：以基调近似承载（诡异更易反转、轻松更难；完整 KP 画像后置）
- 与离谱行为检定互斥/降级（离谱优先）——读 wildcard 状态，本轮已裁定则不反转
- 停滞计数与离谱裁定共用 wildcard 扩展类型（同属 KP 层非常规裁定）
- 进展判定：检定/实体登记/线索登记/暗流揭示 任一发生即视为有进展
"""
from __future__ import annotations

import random

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class WildReversal(BaseModule):
    name = "wild_reversal"
    description = "野性反转：剧情停滞时打破惯性（与离谱检定互斥/降级，离谱优先）"
    reads = {"wildcard", "world_foundation"}
    writes = {"wildcard", "event_log"}
    requires = ["absurdity_check"]   # 软依赖：互斥裁定源；禁用时仅按自身停滞计数
    execution_order = 69
    priority = 3
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        # 自行幂等注册 wildcard（与 absurdity_check 共用同一类型/版本）：
        # 不依赖 absurdity_check 是否启用，避免其禁用时本模块 set_data 抛
        # StateStoreError。开关法只关每轮钩子，不关状态类型注册（见 main.py）。
        ctx.state.register_type(
            "wildcard", version=1,
            description="KP 层非常规裁定：离谱判定结果 + 剧情停滞计数（7.6/7.11 共用）",
        )

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        _proposal = self._player_input_proposal(ctx)
        if _proposal is not None:
            # 钩子提案态：wildcard.current / world_foundation 读取与写入只经
            # 提案捕捉器；证据由 game_loop 在钩子收口时统一追加系统证据。
            self._player_input_via_proposal(_proposal, ctx)
            return
        cur = ctx.state.get_data("wildcard", "current", {}) or {}
        cfg = TUNABLE["wild_reversal"]
        # ---- 互斥/降级：本轮离谱检定已行使 → 不反转（离谱优先）----
        if cur.get("triggered") and cur.get("round") == ctx.round_no:
            ctx.bus.trace(self.name, "mutual", "本轮离谱检定已裁定，野性反转降级不触发")
            return
        stall = int(cur.get("stall_rounds", 0) or 0)
        last = int(cur.get("last_reversal_round", -99) or -99)
        if stall < cfg["stall_rounds"] or ctx.round_no - last < cfg["cooldown_rounds"]:
            return
        tone = (ctx.state.get_data("world_foundation", "module_config", {}) or {}).get("tone", "常规")
        chance = cfg["base_chance"] + cfg["tone_chance"].get(tone, 0.0)
        if random.random() >= chance:
            return
        cur["last_reversal_round"] = ctx.round_no
        cur["stall_rounds"] = 0
        ctx.state.set_data("wildcard", "current", cur, source=self.name)
        ctx.ai.inject_hidden_instruction(
            f"【野性反转】剧情已停滞 {stall} 轮，允许打破惯性：引入一个出人意料但可回溯伏笔的转折"
            f"（只翻转局面——老熟人现身/意料之外的反响/被忽视的线索突然活化）。",
            priority=3)
        ctx.state.append_event("野性反转", "KP", "触发反转", f"停滞 {stall} 轮后")
        ctx.bus.trace(self.name, "reversal", f"停滞 {stall} 轮后触发")

    @staticmethod
    def _hook_proposal(ctx: ModuleContext):
        """当前 on_round_end 钩子绑定的提案 builder。

        无作用域 / 开关 0 → None；旧假 AI 无访问口 → None（走旧直接路径）。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    def _round_end_via_builder(self, builder, ctx: ModuleContext,
                               tool_calls: list[dict]) -> None:
        """钩子提案态：wildcard.current 读取与写入只经 builder。

        停滞规则 / 进度工具判定保留；证据由 game_loop 在钩子收口时统一追加
        system_record。无 builder 旧直接路径见 on_round_end。
        """
        progress_tools = {"coc__check", "coc__san_check", "gen__register_entity",
                          "gen__register_clue", "gen__reveal_undercurrent", "gen__acquire_item"}
        cur = builder.get_data("wildcard", "current", {}) or {}
        if any(tc.get("name") in progress_tools for tc in tool_calls):
            cur["stall_rounds"] = 0
        else:
            cur["stall_rounds"] = int(cur.get("stall_rounds", 0) or 0) + 1
        builder.set_data("wildcard", "current", cur)

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        _hook = self._hook_proposal(ctx)
        if _hook is not None:
            # 钩子提案态：wildcard.current 读写只经 builder；证据由 game_loop
            # 在钩子收口时统一追加 system_record。
            self._round_end_via_builder(_hook, ctx, tool_calls)
            return
        progress_tools = {"coc__check", "coc__san_check", "gen__register_entity",
                          "gen__register_clue", "gen__reveal_undercurrent", "gen__acquire_item"}
        cur = ctx.state.get_data("wildcard", "current", {}) or {}
        if any(tc.get("name") in progress_tools for tc in tool_calls):
            cur["stall_rounds"] = 0
        else:
            cur["stall_rounds"] = int(cur.get("stall_rounds", 0) or 0) + 1
        ctx.state.set_data("wildcard", "current", cur, source=self.name)

    @staticmethod
    def _player_input_proposal(ctx: ModuleContext):
        """当前 on_player_input 钩子绑定的提案捕捉器。

        无作用域 / 开关 0 → None；旧假 AI 无访问口 → None（走旧直接路径）。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    def _player_input_via_proposal(self, builder, ctx: ModuleContext) -> None:
        """钩子提案态：wildcard.current / world_foundation 读取、set_data、
        append_event 只经 builder；互斥 / 停滞 / 冷却 / 基调 / 概率 /
        隐藏指令注入 / trace 保留；无提案捕捉器时旧直接路径见 on_player_input。
        """
        cur = builder.get_data("wildcard", "current", {}) or {}
        cfg = TUNABLE["wild_reversal"]
        # ---- 互斥/降级：本轮离谱检定已行使 → 不反转（离谱优先）----
        if cur.get("triggered") and cur.get("round") == ctx.round_no:
            ctx.bus.trace(self.name, "mutual", "本轮离谱检定已裁定，野性反转降级不触发")
            return
        stall = int(cur.get("stall_rounds", 0) or 0)
        last = int(cur.get("last_reversal_round", -99) or -99)
        if stall < cfg["stall_rounds"] or ctx.round_no - last < cfg["cooldown_rounds"]:
            return
        tone = (builder.get_data("world_foundation", "module_config", {}) or {}).get("tone", "常规")
        chance = cfg["base_chance"] + cfg["tone_chance"].get(tone, 0.0)
        if random.random() >= chance:
            return
        cur["last_reversal_round"] = ctx.round_no
        cur["stall_rounds"] = 0
        builder.set_data("wildcard", "current", cur)
        ctx.ai.inject_hidden_instruction(
            f"【野性反转】剧情已停滞 {stall} 轮，允许打破惯性：引入一个出人意料但可回溯伏笔的转折"
            f"（只翻转局面——老熟人现身/意料之外的反响/被忽视的线索突然活化）。",
            priority=3)
        builder.append_event("野性反转", "KP", "触发反转", f"停滞 {stall} 轮后")
        ctx.bus.trace(self.name, "reversal", f"停滞 {stall} 轮后触发")
