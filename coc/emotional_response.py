"""
可插拔模块：情感回应
==================================
- 从玩家文本推测情绪（关键词词典走 config 待调优），调整 KP 语气与叙事节奏
- 采用中立描述：呈现世界与 NPC 的反应，不替玩家做决定、不给玩家情绪下结论
- 层级定位：叙事层（场外玩家沟通与游戏内 PC 情绪描述皆可用）
- 仲裁：与社交默契冲突 → 标签优先、玩家状态兜底；
  以约束优先级排序承载（本模块 priority=4 略软于社交默契的 3；
  PL 疲惫（状态感知 priority=1）最硬，冲突时自然让位）
"""
from __future__ import annotations

import re

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）

_PACE = {
    "恐惧": "放慢节奏，放大环境细节与未知感；NPC 的反应克制而真实",
    "愤怒": "节奏可加快，给情绪一个出口；世界如实回应冲撞的后果",
    "悲伤": "放缓节奏，留白多过安慰；NPC 以自己的性格给出笨拙或得体的回应",
    "兴奋": "节奏轻快，鼓励行动",
}


class EmotionalResponse(BaseModule):
    name = "emotional_response"
    description = "情感回应：情绪推测→语气节奏调整（中立描述，不替玩家做决定）"
    reads = set()
    writes = set()
    execution_order = 28
    priority = 4
    default_enabled = True

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        lex: dict = TUNABLE["emotional_response"]["emotion_lexicon"]
        for emotion, pattern in lex.items():
            if re.search(pattern, text or ""):
                ctx.ai.inject_hidden_instruction(
                    f"【情感回应】玩家情绪信号：{emotion}。{_PACE.get(emotion, '')}。"
                    f"以中立描述呈现。玩家的行动由玩家自己说，情绪判断权留给玩家。", priority=4)
                ctx.bus.trace(self.name, "emotion", emotion)
                break
