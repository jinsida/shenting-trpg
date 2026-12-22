"""
可插拔模块：模组配置解析
======================================
- 双层 module_config：固定通用字段 + 模式专属嵌套字段
- AI 理解语义，输出受 schema 约束，程序校验（本模块负责 schema 校验加载）
- 沙盒模式：加载 scenarios/sandbox.json 作为默认配置；保留自定义模组加载接口
- 与混沌种子联动：透传基调 → 种子范围（轻松 0-2000 / 常规 0-9999 / 诡异 8000-9999）
"""
from __future__ import annotations

import json
import os

import jsonschema

from config import SANDBOX_CONFIG_PATH, TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules 包内）

MODULE_CONFIG_SCHEMA = {
    "type": "object",
    "required": ["module_id", "name", "tone"],
    "properties": {
        "module_id": {"type": "string"},
        "name": {"type": "string"},
        "version": {"type": "string"},
        "tone": {"type": "string", "enum": ["轻松", "常规", "诡异"]},
        "atmosphere_word": {"type": ["string", "null"]},
        "era": {"type": "string"},
        "region": {"type": "string"},
        "world_setting": {"type": "string"},
        "time": {
            "type": "object",
            "properties": {"start_date": {"type": "string"}, "start_slot": {"type": "string"}},
        },
        "chaos_seed": {"type": "object"},   # 模式专属嵌套字段（混沌种子启用）
        "dynamic_adjust": {"type": "object"},
        "_说明": {"type": "string"},
    },
}


class ModuleConfigParser(BaseModule):
    name = "module_config_parser"
    description = "模组配置解析：加载并校验模组/沙盒配置，向静态层注入世界设定与基调约束"
    reads = set()
    # owner 声明：本模块经 ctx.state.write_foundation 写世界地基（核心类型
    # world_foundation）。on_new_session 写两笔：module_config=global、time_start=module。
    # writes 必须含 world_foundation，否则算声明缺口；触发条件 = load_config /
    # 冷加载（启动期 on_new_session）。声明只改审计归属
    # 口径（owner 字段仍 engine、写入逻辑/值/时机一字未动）。
    writes = {"world_foundation"}
    execution_order = 10
    priority = 1          # 模组基调是最硬的叙事边界之一
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self.config: dict | None = None
        self.config_path: str = SANDBOX_CONFIG_PATH
        # on_new_session 基调注入落定的轮次（0 → 首轮 1）；同轮 on_player_input
        # 不再重复 p2，后续轮恢复浮动基调注入（同事实去重）。
        self._initial_tone_round: int | None = None

    # ---- 加载与校验（AI/程序分工：程序校验 schema）----
    def load_config(self, path: str | None = None) -> dict:
        if path:
            self.config_path = path
        with open(self.config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        try:
            jsonschema.validate(cfg, MODULE_CONFIG_SCHEMA)
        except jsonschema.ValidationError as e:
            raise ValueError(f"模组配置校验失败：{e.message}（路径 {'/'.join(map(str, e.absolute_path))}）")
        self.config = cfg
        return cfg

    # ---- 世界状态接口（只暴露状态，不暴露剧情）----
    def get_base_config(self) -> dict:
        return dict(self.config or {})

    def get_tone(self) -> str:
        return (self.config or {}).get("tone", "常规")

    def get_chaos_seed_range(self) -> list:
        tone = self.get_tone()
        ranges = TUNABLE["module_config_parser"]["tone_seed_ranges"]
        return (self.config or {}).get("chaos_seed", {}).get("range") or ranges.get(tone, [0, 9999])

    # ---- 生命周期 ----
    def on_new_session(self, ctx: ModuleContext, character_data: dict) -> None:
        if self.config is None:
            self.load_config()
        cfg = self.config
        # 模组自带的背景三行不在此注入：背景卡（background_canon）是运行时唯一背景源，
        # 由编剧源消化后每轮固定注入。本钩子只保留控制层基调与地基写入
        # （foundation 落库 = 程序侧消费与编剧采样源，保留面不回退）。
        # 控制层：基调（氛围词职责归 theme_consistency 模块、种子范围归 chaos_seed；
        # 开关法：各自禁用后互不残留）。
        ctx.ai.inject_hidden_instruction(f"本局叙事基调：{cfg['tone']}。", priority=1)
        # 记录本轮基调注入（new_game 的 on_new_session 轮次为 0，注入由首轮消费）。
        self._initial_tone_round = max(int(ctx.round_no or 0), 1)
        # 地基写入：模组配置全量透传（供主题一致性/混沌种子/离谱检定等经状态接口消费——通信墙）
        # 沙盒贴标签：module_config=世界档案=跨模组=global
        ctx.state.write_foundation(
            "module_config",
            {"name": cfg["name"], "tone": cfg["tone"],
             "atmosphere_word": cfg.get("atmosphere_word", ""),
             "era": cfg.get("era", ""), "region": cfg.get("region", ""),
             # world_setting 键：背景卡的世界设定字段以本键为源；缺键则该字段恒空，
             # 故在此全量落库（编剧源 3 采样的世界设定也读它）。
             "world_setting": cfg.get("world_setting", "")},
            source=self.name, layer="global")
        # 起始时段经状态接口传递（时间流模块读取；不直接调用其他模块——通信墙）。
        # 去 date/start_date——系统层不预设年份；年份/季节由 AI 经 gen__note_time_context
        # 按需写入 clock.year_note/season。缺省空串：时段兜底链路单一化（time_flow slots[0]）。
        # schema 保留 start_date 声明（宽容校验，含该字段的旧模组配置仍合法）；sandbox.json 同值不再被读取，保留。
        t = cfg.get("time", {})
        # 沙盒贴标签：time_start=时间起点=本局数据=module（同上表）
        ctx.state.write_foundation(
            "time_start", {"slot": t.get("start_slot", "")},
            source=self.name, layer="module")

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        # 模组三行静态度不在本钩子注入：运行时背景唯一源 = 编剧背景卡
        # （background_canon），模组档案经编剧源消化进背景卡后每轮固定注入。
        # 钩子本体保留 = 时序位不空（供 tone_floating 与后续扩展）；保留面：config
        # None 冷加载守卫（tone_floating 依赖）与 tone_floating 控制层逻辑。
        # 存档恢复：背景卡随 state 快照持久（读档不重跑编剧），旧档无卡 = 背景盲。
        if self.config is None:
            self.load_config()   # 续跑进程冷加载（沙盒单模组现状；自定义路径加载为预留接口）
        # 动态调整：以 base_config 为基线在允许范围内浮动（透传基调约束）
        # tone_floating 缺失/空/单值 = 无真实浮动 → 不注
        # （基调由 on_new_session 的「本局叙事基调」在第 1 轮落定）；≥2 个选项才
        # 算「浮动」，保持每轮注入。falsy 兜底覆盖空串/None。
        if self.config:
            floating = (self.config.get("dynamic_adjust", {}) or {}).get("tone_floating") or []
            # 同轮已由 on_new_session 注入基调（p1）→ 本轮跳过 p2；后续轮仍注入。
            same_round = (self._initial_tone_round is not None
                          and int(ctx.round_no or 0) == self._initial_tone_round)
            if len(floating) >= 2 and not same_round:
                ctx.ai.inject_hidden_instruction(
                    f"叙事基调：{self.config['tone']}（浮动范围：{floating}）",
                    priority=2)
