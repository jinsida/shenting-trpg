"""
可插拔模块：离谱行为检定
======================================
- 模拟真人 KP 面对离谱请求：以约 5% 随机骰判定"允许"，与性格/情境联动
- 联动：混沌种子偏离 → 放大允许概率（世界本就不对劲）；基调轻松 → 放大
- 限定一次：每轮最多一次裁定；结果写入 wildcard 状态（野性反转读取，实现互斥——
  离谱行为检定 vs 野性反转，互斥/降级，离谱优先）
- 输出：允许/拒绝 + 隐藏指令（AI 只负责演绎，不负责判定——分工原则）
"""
from __future__ import annotations

import random
import re

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class AbsurdityCheck(BaseModule):
    name = "absurdity_check"
    description = "离谱行为检定：约5%放行概率 + 混沌种子/基调联动，程序裁定 AI 演绎"
    reads = {"wildcard", "chaos"}
    writes = {"wildcard", "event_log"}
    requires = ["chaos_seed"]     # 软依赖：偏离联动；禁用时按基础概率
    execution_order = 48
    priority = 3
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("wildcard", version=1,
                                description="KP 层非常规裁定：离谱判定结果 + 剧情停滞计数（7.6/7.11 共用）")

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        cfg = TUNABLE["absurdity_check"]
        builder = ctx.ai.current_proposal_builder()
        triggered = bool(re.search(cfg["keywords"], text or ""))
        if builder is not None:
            cur = builder.get_data("wildcard", "current", {}) or {}
        else:
            cur = ctx.state.get_data("wildcard", "current", {}) or {}
        cur["triggered"] = triggered
        cur["round"] = ctx.round_no
        if not triggered:
            cur["allowed"] = False
            if builder is not None:
                builder.set_data("wildcard", "current", cur)
            else:
                ctx.state.set_data("wildcard", "current", cur, source=self.name)
            return
        # ---- 放行概率：基础 × 混沌偏离联动 × 基调联动，封顶（待调优参数全部走 config）----
        prob = cfg["allow_probability"]
        if builder is not None:
            chaos = builder.get_data("chaos", "current", {}) or {}
        else:
            chaos = ctx.state.get_data("chaos", "current", {}) or {}
        if chaos.get("deviated"):
            prob *= cfg["deviation_multiplier"]
        if builder is not None:
            tone = (builder.get_data("world_foundation", "module_config", {}) or {}).get("tone", "常规")
        else:
            tone = (ctx.state.get_data("world_foundation", "module_config", {}) or {}).get("tone", "常规")
        prob *= cfg["tone_multiplier"].get(tone, 1.0)
        prob = min(prob, cfg["max_probability"])
        allowed = random.random() < prob
        cur["allowed"] = allowed
        if builder is not None:
            builder.set_data("wildcard", "current", cur)
        else:
            ctx.state.set_data("wildcard", "current", cur, source=self.name)
        if allowed:
            ctx.ai.inject_hidden_instruction(
                "【离谱行为裁定】程序放行（小概率）。请一本正经地让这个离谱尝试意外奏效，"
                "给它一套自洽的荒诞逻辑——不要解释机制，不要笑场。", priority=3)
        else:
            ctx.ai.inject_hidden_instruction(
                "【离谱行为裁定】程序婉拒。请以世界逻辑与幽默感挡回（NPC 的反应/物理常识/现实的恶意），"
                "可给玩家留一个台阶。", priority=3)
        if builder is not None:
            builder.append_event("离谱行为", "KP", "程序裁定",
                                 f"{'放行' if allowed else '婉拒'}（p={prob:.2f}）")
        else:
            ctx.state.append_event("离谱行为", "KP", "程序裁定",
                                   f"{'放行' if allowed else '婉拒'}（p={prob:.2f}）")
        ctx.bus.trace(self.name, "ruled", f"离谱请求 {'放行' if allowed else '婉拒'}（p={prob:.2f}）")
