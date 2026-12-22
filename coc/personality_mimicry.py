"""
可插拔模块：性格拟态
==================================
- 覆盖 NPC 性格表现：输入 = 角色标签 + 行为事件 + 混沌种子状态，输出 = 控制层隐藏指令
- 常面：按标签倾向演绎；偏离面（混沌种子命中偏离时）：允许与标签相反的失态（需情境合理）
- 只提供状态演绎指引，不规定台词（分工原则：叙事应该由 AI 管）
- 性能红线：最多取 2 个有标签 NPC，注入保持轻量
"""
from __future__ import annotations

from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class PersonalityMimicry(BaseModule):
    name = "personality_mimicry"
    description = "性格拟态：基于标签+混沌种子计算当前性格侧面（常面/偏离面），输出隐藏指令"
    reads = {"entity", "tag", "chaos"}
    writes = set()
    requires = ["chaos_seed"]     # 软依赖：偏离面联动；禁用时恒为常面
    execution_order = 62
    priority = 4
    default_enabled = True

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        chaos = ctx.state.get_data("chaos", "current", {}) or {}
        deviated = bool(chaos.get("deviated"))
        npcs = []
        for ent in ctx.state.list_entities(only_world=True):
            if ent["type"] != "npc":
                continue
            tags = [t["tag"] for t in ctx.state.get_tags(ent["id"])
                    if t["tag"] not in ("场外氛围", "未知实体", "待确认转正", "已接触")]
            if tags:
                npcs.append((ent["data"]["core"].get("name", ent["id"]), tags[:3]))
            if len(npcs) >= 2:
                break
        if not npcs and not deviated:
            return
        face = ("偏离面（混沌种子命中：可让某位 NPC 出现与其标签相反的失态，须情境合理）"
                if deviated else "常面（按各自标签倾向演绎）")
        parts = [f"{name}［{'/'.join(tags)}］" for name, tags in npcs]
        ctx.ai.inject_hidden_instruction(
            f"【性格拟态】当前性格侧面：{face}。"
            + (f"在场性格画像：{'；'.join(parts)}。" if parts else ""), priority=4)
