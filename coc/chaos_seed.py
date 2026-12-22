"""
可插拔模块：混沌种子
==================================
- 双向偏移：种子范围与基调联动（轻松 0-2000 / 常规 0-9999 / 诡异 8000-9999）——
  经 world_foundation 状态接口读模组配置（通信墙：不直接调用模组配置解析模块）
- 程序输出倾向标签（偏日常/中性/偏恐怖）+ 偏离概率（如 1%）
- AI 绝大多数情况按倾向选择事件；偏离时必须有暗流涌动的预兆——
  程序校验：读暗流压力（状态接口），压力低则要求偏离从极轻微异样开始（不得一步到位）
- 仲裁：模组配置解析 vs 混沌种子 → 种子在基调范围内随机（程序掷种）
"""
from __future__ import annotations

import random

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）

_TENDENCY = {"轻松": "偏日常", "常规": "中性", "诡异": "偏恐怖"}


def render_chaos_pressure_line(pressure: float) -> str:
    """暗流压力提示句（4-B render 接口：数值→注入文本单点，输出与拆分前逐字一致）。
    阈值 20 属触发逻辑原样保留（不改触发约束）；{:.0f} 格式化与拆分前同源。"""
    return ("当前暗流压力 {:.0f}：预兆充足，可放手偏离。".format(pressure)
            if pressure >= 20 else
            "当前暗流压力 {:.0f}：预兆不足，偏离必须从极轻微的异样开始。".format(pressure))


def render_chaos_tendency(tendency: str) -> str:
    """混沌种子常态注入行（4-B render 接口：tendency→注入文本单点）。"""
    return f"【混沌种子】本轮按倾向演绎：{tendency}。"


class ChaosSeed(BaseModule):
    name = "chaos_seed"
    description = "混沌种子：基调范围落种 + 倾向标签 + 偏离概率（偏离须有暗流预兆，程序校验）"
    reads = {"chaos", "undercurrent", "world_foundation"}
    writes = {"chaos"}
    requires = ["module_config_parser"]   # 软依赖：基调决定种子范围；禁用退化为常规全范围
    execution_order = 44
    priority = 3
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("chaos", version=1,
                                description="混沌种子：seed/tendency/deviated/range")

    def on_new_session(self, ctx: ModuleContext, character_data: dict) -> None:
        tone = (ctx.state.get_data("world_foundation", "module_config", {}) or {}).get("tone", "常规")
        ranges = TUNABLE["module_config_parser"]["tone_seed_ranges"]
        lo, hi = ranges.get(tone, [0, 9999])
        seed = random.randint(lo, hi)
        ctx.state.set_data("chaos", "current",
                           {"seed": seed, "tendency": _TENDENCY.get(tone, "中性"),
                            "deviated": False, "range": [lo, hi]}, source=self.name)
        ctx.ai.inject_hidden_instruction(
            f"本局混沌种子已落定：{seed}（基调「{tone}」范围内掷出）。"
            f"整体事件倾向：{_TENDENCY.get(tone, '中性')}。", priority=2)
        # 记录本轮种子注入（new_game 的 on_new_session 轮次为 0，注入由首轮消费）；
        # 同轮非偏离 p4 跳过，偏离分支保留，后续轮仍注入（同事实去重）。
        self._initial_seed_round = max(int(ctx.round_no or 0), 1)
        ctx.bus.trace(self.name, "init", f"种子 {seed}（{tone} → {_TENDENCY.get(tone, '中性')}）")

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        builder = ctx.ai.current_proposal_builder()
        if builder is not None:
            cur = builder.get_data("chaos", "current", None) or {
                "seed": 0, "tendency": "中性", "deviated": False, "range": [0, 9999]}
        else:
            cur = ctx.state.get_data("chaos", "current") or {
                "seed": 0, "tendency": "中性", "deviated": False, "range": [0, 9999]}
        deviated = random.random() < TUNABLE["chaos_seed"]["deviation_probability"]
        cur["deviated"] = deviated
        if builder is not None:
            builder.set_data("chaos", "current", cur)
        else:
            ctx.state.set_data("chaos", "current", cur, source=self.name)
        if deviated:
            # 程序校验偏离合理性：暗流压力低 → 只允许从极轻微异样开始（有预兆原则）
            if builder is not None:
                pressure = float(builder.get_data("undercurrent", "pressure", 0) or 0)
            else:
                pressure = float(ctx.state.get_data("undercurrent", "pressure", 0) or 0)
            hint = render_chaos_pressure_line(pressure)
            ctx.ai.inject_hidden_instruction(
                f"【混沌种子】本轮命中偏离概率（1%级）：允许事件偏离倾向「{cur['tendency']}」。"
                f"偏离前必须有暗流预兆（环境异样/人物失态）。{hint}", priority=2)
            ctx.bus.trace(self.name, "deviate", f"本轮偏离（暗流压力 {pressure:.0f}）")
        else:
            # 同轮已由 on_new_session 注入整体事件倾向（p2）→ 本轮非偏离 p4 跳过；
            # 偏离分支不受影响；后续轮仍注入（同事实去重）。
            same_round = (getattr(self, "_initial_seed_round", None) is not None
                          and int(ctx.round_no or 0) == getattr(self, "_initial_seed_round", None))
            if not same_round:
                ctx.ai.inject_hidden_instruction(
                    render_chaos_tendency(cur["tendency"]), priority=4)
