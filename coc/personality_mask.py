"""
可插拔模块：性格假面
====================
封存（用户裁定）：最初给 KP 的设想，暂时不做。
原因：标记协议下骰点在程序侧结算，本模块只监听 coc__check/coc__san_check 工具结果，
     默认配置下永远不触发（config.MODULE_DEFAULTS["personality_mask"] = False）。
恢复条件：若改回工具协议（COC_DICE_MARKER=0），或把监听点改到程序侧结算回调。
代码与逻辑保留（只关不删）。

机制
----
- 失败但叙事中营造"即将成功"的错觉（先扬后抑）
- 输入：规则引擎结果（检定在轮内揭晓）+ 性格画像；输出：隐藏指令
- 检定成败在 LLM 工具循环内才揭晓：事件驱动条件注入——on_tool_result 即时捕获
  coc__check/coc__san_check 失败结果 →
  约束入池 → game_loop 工具循环内中途排空（system 追加，仅失败轮当轮在场，
  下一轮重组装自然消失，不进 history）。注入内容零变化（仅去"若"字条件头——
  条件已由程序判定）；无失败轮零注入。轮末 on_round_end 核对留痕保留（观察通道）。
- 失败必注会套路化 → 改为**程序掷骰概率门**：检定失败 →
  random() < mask_probability（默认 0.35，TUNABLE）
  → 掷中才注入「先扬后抑」；掷不中正常演失败。与离谱行为检定同构
  （触发 → 程序掷骰 → 结果注入 → AI 演）；程序只决定**是否走假面**，不决定演法；
  不改检定链路、不改重写守卫。轮末留痕口径：失败+命中 → applied / 失败+未中
  → skipped，detail 均带（p=x.xx）；无失败 → 无 trace（不产噪音）。
"""
from __future__ import annotations

import random

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对引用（base_module 留 modules/ 包内）

# 参数缺省回退（config 无 mask_probability 键时模块用内置默认，不崩溃）。
# 与 config.TUNABLE["personality_mask"]["mask_probability"] 默认值保持一致。
DEFAULT_MASK_PROBABILITY = 0.35

_MASK_TEXT = (
    "【性格假面】本轮检定失败：叙事先扬后抑——先让玩家看到'即将成功'的迹象"
    "（指尖掐住了边缘/话说到一半对方神色松动），再由情境揭示失败；"
    "在场 NPC 可依其性格掩饰真实反应。失败要有信息量（限于过程、环境与感受层面，"
    "遵守失败信息纪律：不得泄露内容信息或线索），不蒸发。")


class PersonalityMask(BaseModule):
    name = "personality_mask"
    description = "性格假面：检定失败按概率注入'先扬后抑'叙事约束（即将成功的错觉）"
    reads = {"entity", "tag"}
    writes = set()
    execution_order = 64
    priority = 3
    default_enabled = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 本轮掷骰记录 [(hit, prob), …]：on_tool_result 记账，on_round_end 汇总留痕后清空
        # （on_player_input 轮初复位兜底——严格单轮语义，防异常路径跨轮残留）。
        self._round_mask_hits: list[tuple[bool, float]] = []

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        self._round_mask_hits = []          # 轮初复位：掷骰记录绝不跨轮

    def on_tool_result(self, ctx: ModuleContext, tool_name: str, result: dict) -> None:
        # 条件信号源（全程序侧）：检定工具结果的 success_level（失败/失败大 两档全覆盖）。
        # 命中概率门才入池；入池后由 game_loop 工具循环内中途排空 → 失败揭晓后的续写即时生效。
        if tool_name not in ("coc__check", "coc__san_check"):
            return
        level = str((result or {}).get("success_level", "") or "")
        if not level.startswith("失败"):
            return
        cfg = TUNABLE.get("personality_mask", {}) or {}
        prob = float(cfg.get("mask_probability", DEFAULT_MASK_PROBABILITY))
        hit = random.random() < prob
        self._round_mask_hits.append((hit, prob))
        if hit:
            ctx.ai.inject_hidden_instruction(_MASK_TEXT, priority=3)

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        try:
            fails = [tc for tc in tool_calls
                     if tc.get("name") in ("coc__check", "coc__san_check")
                     and isinstance(tc.get("result"), dict)
                     and str((tc.get("result") or {}).get("success_level", "")).startswith("失败")]
            if not fails:
                return                      # 无失败 → 无 trace（不产噪音）
            hits = self._round_mask_hits
            prob = hits[0][1] if hits else float((TUNABLE.get("personality_mask", {}) or {})
                                                 .get("mask_probability", DEFAULT_MASK_PROBABILITY))
            n_hit = sum(1 for h, _ in hits if h)
            if any(h for h, _ in hits):
                ctx.bus.trace(self.name, "applied",
                              f"本轮 {len(fails)} 次失败结算，假面命中 {n_hit} 次，"
                              f"先扬后抑已注入（p={prob:.2f}）")
            else:
                ctx.bus.trace(self.name, "skipped",
                              f"本轮 {len(fails)} 次失败结算，假面未命中，正常演失败（p={prob:.2f}）")
        finally:
            self._round_mask_hits = []      # 留痕即清：单轮汇总口径，跨轮零残留
