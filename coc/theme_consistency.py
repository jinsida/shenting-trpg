"""
可插拔模块：主题一致性
================================================
- 模组配置解析生成"氛围词"，本模块专职消费：AI 自然感受，不做复杂清单（不堆提示词）
- 开场注入一次 + 每 N 轮轻量提醒（提醒间隔走 config，待调优）
- 与场景层细节注入联动：提醒措辞指向"环境与人情的细部"
- 开关法：禁用后控制层不再出现任何氛围词（氛围词只由模组配置解析生成）
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class ThemeConsistency(BaseModule):
    name = "theme_consistency"
    description = "主题一致性：消费模组氛围词，让叙事自然贴近（AI 感受，不清单化）"
    reads = {"world_foundation"}  # 经 world_foundation 状态接口读模组配置
    writes = set()
    execution_order = 12
    priority = 4
    default_enabled = True

    def on_new_session(self, ctx: ModuleContext, character_data: dict) -> None:
        word = self._atmosphere_word(ctx)
        if word:
            ctx.ai.inject_hidden_instruction(
                f"本局氛围词：{word}。让叙事自然贴近这一氛围。", priority=2)
            # 记录本轮氛围注入（new_game 的 on_new_session 轮次为 0，注入由首轮消费）；
            # 同轮 on_player_input 跳过 p4，后续轮按间隔仍注入（同事实去重）。
            self._initial_atmo_round = max(int(ctx.round_no or 0), 1)
            ctx.bus.trace(self.name, "init", f"氛围词生效：{word}")

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        word = self._atmosphere_word(ctx)
        if not word:
            return
        # 同轮已由 on_new_session 注入氛围词（p2）→ 本轮跳过 p4；后续轮按间隔仍注入。
        if int(ctx.round_no or 0) == getattr(self, "_initial_atmo_round", None):
            return
        interval = TUNABLE["theme_consistency"]["reminder_interval"]
        if ctx.round_no > 1 and (ctx.round_no - 1) % interval != 0:
            return
        ctx.ai.inject_hidden_instruction(
            f"【氛围锚点】叙事仍需贴近本局氛围词「{word}」——通过环境与人情的细部呈现。",
            priority=4)

    @staticmethod
    def _atmosphere_word(ctx: ModuleContext) -> str:
        cfg = ctx.state.get_data("world_foundation", "module_config", {}) or {}
        return cfg.get("atmosphere_word", "") or ""
