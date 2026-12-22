"""
可插拔模块：玩家状态感知
========================================
- 检测"投入度""即兴倾向""疲惫"等信号（关键词启发，规则走 config 待调优）
- 重复输入语义分流：
    叙事层面重复 → 信息缺口（给新信息/明确阻碍/换路径）
    完全无变化的刁民输入 → 刁民确认（世界以自身逻辑回应，不惩罚玩家）
- 区分 PC 疲惫（游戏内休息→正常推进）与 PL 疲惫（玩家想收→节奏让位）
- 投入度：连续超短输入 → 投入度下降信号（抛具体钩子）
- 仲裁：本模块的 PL 疲惫信号优先于 KP 标签（priority=1 硬约束，威胁评估让位）
"""
from __future__ import annotations

import re

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class PlayerStateAwareness(BaseModule):
    name = "player_state_awareness"
    description = "玩家状态感知：投入度/即兴/疲惫信号 + 重复输入分流（PL疲惫优先于KP标签）"
    reads = {"player_state"}
    writes = {"player_state"}
    execution_order = 25
    priority = 1          # PL 疲惫是硬约束（玩家状态优先于 KP 标签）
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("player_state", version=1,
                                description="玩家状态信号：fatigue/improv/repeat/engagement")

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        cfg = TUNABLE["player_state_awareness"]
        builder = ctx.ai.current_proposal_builder()
        if builder is not None:
            st = builder.get_data("player_state", "current", {}) or {
                "last_input": "", "repeat_count": 0, "short_streak": 0,
                "fatigue": False, "improv": False}
        else:
            st = ctx.state.get_data("player_state", "current", {}) or {
                "last_input": "", "repeat_count": 0, "short_streak": 0,
                "fatigue": False, "improv": False}

        # ---- PC 疲惫（游戏内休息）≠ PL 疲惫（玩家想收）----
        if re.search(cfg["pc_rest_words"], text or ""):
            st["fatigue"] = False
            if builder is not None:
                builder.set_data("player_state", "current", st)
            else:
                ctx.state.set_data("player_state", "current", st, source=self.name)
            ctx.ai.inject_hidden_instruction(
                "玩家角色在游戏内休息：正常推进时间与恢复描写即可。", priority=4)
            return
        if re.search(cfg["fatigue_words"], text or ""):
            st["fatigue"] = True
            if builder is not None:
                builder.set_data("player_state", "current", st)
            else:
                ctx.state.set_data("player_state", "current", st, source=self.name)
            ctx.ai.inject_hidden_instruction(
                "【玩家状态·疲惫】玩家（PL）发出疲惫信号，优先级高于一切 KP 节奏安排："
                "放缓节奏、收敛悬念、给出安全的收束段落，可自然地问一句今天是否到此。", priority=1)
            ctx.bus.trace(self.name, "fatigue", "PL 疲惫信号，节奏让位")
            return
        st["fatigue"] = False

        # ---- 重复输入分流 ----
        trimmed = (text or "").strip()
        if trimmed and trimmed == st.get("last_input", ""):
            st["repeat_count"] = int(st.get("repeat_count", 0)) + 1
        else:
            st["repeat_count"] = 0
        st["last_input"] = trimmed[:80]

        # ---- 投入度：连续超短输入 ----
        st["short_streak"] = int(st.get("short_streak", 0)) + 1 if 0 < len(trimmed) <= cfg["short_input_len"] else 0
        st["improv"] = bool(re.search(cfg["improv_words"], text or ""))
        if builder is not None:
            builder.set_data("player_state", "current", st)
        else:
            ctx.state.set_data("player_state", "current", st, source=self.name)

        if st["repeat_count"] >= cfg["delinquent_threshold"]:
            ctx.ai.inject_hidden_instruction(
                "【玩家状态·刁民确认】玩家连续多次提交完全相同的行动。请让世界以自身逻辑回应"
                "（NPC 失去耐心/环境变化/时间流逝），用世界本身的反应推动变化。", priority=2)
        elif st["repeat_count"] >= cfg["repeat_hint_threshold"]:
            ctx.ai.inject_hidden_instruction(
                "【玩家状态·信息缺口】玩家在重复同一尝试，多半是没得到想要的信息："
                "请给出新的信息、明确的阻碍，或换一条可走的路径。", priority=2)
            ctx.bus.trace(self.name, "repeat", f"重复 {st['repeat_count']} 次 → 信息缺口提示")
        elif st["short_streak"] >= cfg["short_streak_threshold"]:
            ctx.ai.inject_hidden_instruction(
                "【玩家状态·投入度】玩家输入持续简短，可能游离了：请抛出一个具体钩子"
                "（人物/异响/时限），把选择权交回玩家。", priority=4)
        elif st["improv"]:
            ctx.ai.inject_hidden_instruction(
                "【玩家状态·即兴】玩家即兴倾向上升：可留出即兴空间，对突发奇想给真实反馈。", priority=4)
