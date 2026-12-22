"""
可插拔模块：人格剪影
==================================
- 目标：让角色表现接近真人反应。三层架构：
  ① 冲突面：检测矛盾标签（config 对表），程序提供触发条件，AI 结合情境综合决定表现
  ② 世界人格：地点标签 → 地区性格，主要影响环境叙事与氛围
  ③ 演变：监听总线 event_burst 消息（重大变故爆发），为 PC 加权"经历"标签——
     标签沉底机制处理高频标签，本模块提供事件加权源
- 模块间通信经总线（on_message），状态读写走状态存储（通信墙）
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class PersonaSilhouette(BaseModule):
    name = "persona_silhouette"
    description = "人格剪影：冲突面（矛盾标签）+ 世界人格（地点标签）+ 演变（变故事件加权）"
    reads = {"tag", "entity"}
    writes = {"tag"}
    execution_order = 70
    priority = 4
    default_enabled = True

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        pairs = TUNABLE["persona_silhouette"]["conflict_pairs"]
        conflicts, place_notes = [], []
        for ent in ctx.state.list_entities(only_world=True):
            tags = [t["tag"] for t in ctx.state.get_tags(ent["id"])]
            # ① 冲突面：矛盾标签共存
            for a, b in pairs:
                if a in tags and b in tags:
                    name = ent["data"]["core"].get("name", ent["id"])
                    conflicts.append(f"{name}（{ent['id']}）：「{a}」×「{b}」")
                    break
            # ② 世界人格：地点标签 → 地区性格
            if ent["type"] == "place" and tags:
                name = ent["data"]["core"].get("name", ent["id"])
                place_notes.append(f"{name}：{'、'.join(tags[:3])}")
        if conflicts:
            ctx.ai.inject_hidden_instruction(
                f"【人格剪影·冲突面】以下角色带有矛盾标签，当情境压迫其中一面时另一面可能浮现"
                f"（表现时机由你结合情境决定）：{'；'.join(conflicts[:2])}。", priority=4)
        if place_notes:
            ctx.ai.inject_hidden_instruction(
                f"【人格剪影·世界人格】地点性格：{'；'.join(place_notes[:1])}——"
                f"环境叙事可带上这层性格。", priority=5)

    # ---- ③ 演变：重大变故爆发 → 为 PC 加权经历标签（模块间通信经总线）----
    def on_message(self, msg: dict) -> None:
        if msg.get("type") != "event_burst":
            return
        ctx = self._last_ctx
        if ctx is None:
            return
        payload = msg.get("payload") or {}
        name = payload.get("name", "无名变故")
        eid = payload.get("pc_id", "")
        ent = ctx.state.get_entity(eid) if eid else None
        if ent is None:
            return
        tag = f"经历:{name}"[:20]
        if any(t["tag"] == tag for t in ctx.state.get_tags(eid)):
            ctx.state.reinforce_tag(eid, tag, amount=1.0, source=self.name)
        else:
            ctx.state.add_tag(eid, tag, source=self.name, weight=1.5)  # 事件加权
        ctx.bus.trace(self.name, "evolve", f"[{eid}] 获得经历标签「{tag}」（重大事件加权）")
