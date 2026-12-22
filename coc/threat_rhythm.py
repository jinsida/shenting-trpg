"""
可插拔模块：威胁评估与节奏控制
============================================
- 协同：威胁评估提供危机等级（程序计算），节奏控制按玩家状态调节叙事节奏
- 危机等级输入（程序侧客观信号）：暗流压力（状态接口）/ PC 的 HP、SAN 比例 / 危险源实体存在
- 仲裁：玩家疲惫信号优先于 KP 标签 → PL 疲惫时节奏让位（硬优先级 1）
- 输出：威胁等级 + 预兆/检定密度建议（状态注入，不代写剧情）
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入：base_module 留 modules/ 包内，不能写包内相对 ".base_module"

_LEVELS = {
    0: "平静：正常节奏",
    1: "微澜：可埋一处不安细节，检定密度如常",
    2: "逼近：环境威胁感增强，建议本轮安排 1 个成败检定与危险预兆",
    3: "临界：威胁迫在眉睫，检定密度可提高，但给玩家留应对窗口",
}


def render_threat_level(level: int) -> str:
    """威胁评估注入行（render 接口：level→注入文本单点）。"""
    return f"【威胁评估】危机等级 {level}/3：{_LEVELS[level]}"


class ThreatRhythm(BaseModule):
    name = "threat_rhythm"
    description = "威胁评估与节奏控制：危机等级计算 + 玩家疲惫优先的节奏让位"
    reads = {"threat", "undercurrent", "player_state", "entity", "tag"}
    writes = {"threat"}
    requires = ["undercurrent"]   # 软依赖：压力源；禁用时等级只看 PC 状态与危险源
    execution_order = 68
    priority = 3
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("threat", version=1, description="威胁评估：危机等级 0-3")

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        cfg = TUNABLE["threat_rhythm"]
        builder = ctx.ai.current_proposal_builder()
        # ---- 仲裁：PL 疲惫信号优先于 KP 标签/威胁安排 ----
        if builder is not None:
            st = builder.get_data("player_state", "current", {}) or {}
        else:
            st = ctx.state.get_data("player_state", "current", {}) or {}
        if st.get("fatigue"):
            ctx.ai.inject_hidden_instruction(
                "【节奏控制·让位】玩家疲惫信号优先：本轮压低威胁感，"
                "以喘息与收束为主。", priority=1)
            if builder is not None:
                builder.set_data("threat", "level", 0)
            else:
                ctx.state.set_data("threat", "level", 0, source=self.name)
            return

        # ---- 危机等级计算（程序侧客观信号）----
        level = 0
        if builder is not None:
            pressure = float(builder.get_data("undercurrent", "pressure", 0) or 0)
        else:
            pressure = float(ctx.state.get_data("undercurrent", "pressure", 0) or 0)
        if pressure >= cfg["pressure_level"]:
            level += 1
        if builder is not None:
            ents = builder.list_entities()
        else:
            ents = ctx.state.list_entities()
        pcs = [e for e in ents if e["type"] == "pc"]
        if pcs:
            core = pcs[0]["data"]["core"]
            hp, hp_max = int(core.get("hp", 1)), max(1, int(core.get("hp_max", 1)))
            san, san_max = int(core.get("san", 1)), max(1, int(core.get("san_max", 99)))
            if hp / hp_max <= cfg["low_ratio"] or san / san_max <= cfg["low_ratio"]:
                level += 1
        if builder is not None:
            danger = any(
                any(t.get("tag") == "危险源" for t in builder.get_tags(e["id"]))
                for e in builder.list_entities(only_world=False))
        else:
            danger = bool(ctx.state.entities_with_tag("危险源"))
        if danger:
            level += 1
        level = min(3, level)
        if builder is not None:
            prev = int(builder.get_data("threat", "level", -1) or -1)
        else:
            prev = int(ctx.state.get_data("threat", "level", -1) or -1)
        if builder is not None:
            builder.set_data("threat", "level", level)
        else:
            ctx.state.set_data("threat", "level", level, source=self.name)
        # 条件化注入：L0（平静）不注入——"正常节奏，无需刻意加压"是零信息量
        # 指令（不注=默认行为本身）；等级≥1 才有真实指导语义。等级计算与 state 落档照旧，
        # 变更 trace 照旧（L0 轮可经 trace 查等级回落）；疲劳让位分支（p1 替换注入）不变。
        if level > 0:
            ctx.ai.inject_hidden_instruction(
                render_threat_level(level), priority=3)
        if level != prev:
            ctx.bus.trace(self.name, "level", f"危机等级 {prev} → {level}")
