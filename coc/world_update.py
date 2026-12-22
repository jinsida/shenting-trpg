"""
可插拔模块：世界更新
==================================
- 将模组结果融入世界地基：从玩家行为印记中提取关键事件，压缩后写入地基
- 行为印记保留完整因果（imprint 扩展类型），世界地基只保留压缩后的状态（write_foundation）
- 依赖声明：player_imprint（软依赖；禁用/无数据时静默跳过——总线 dependency 通知）
- 压缩策略：按地点聚合、去重行为、限制字数（地基只要状态，不要流水）
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules 包内）


class WorldUpdate(BaseModule):
    name = "world_update"
    description = "世界更新：行为印记压缩后写入世界地基（印记存因果，地基存状态）"
    reads = {"imprint", "world_foundation"}
    # owner 声明：只写核心类型 world_foundation——world_update:<round>、
    # world_update_cursor，均经 ctx.state.write_foundation 落地，故 writes 必须含
    # world_foundation。触发条件 = on_round_end 每 interval 轮且 imprint 有新增。
    # 声明只改审计归属口径（owner 字段仍 engine、写入逻辑/值/时机一字未动）。
    writes = {"world_foundation"}
    requires = ["player_imprint"]
    execution_order = 72
    priority = 4
    default_enabled = True

    @staticmethod
    def _hook_proposal(ctx: ModuleContext):
        """当前 on_round_end 钩子绑定的提案 builder。

        无作用域 / 开关 0 → None；旧假 AI 无访问口 → None（走旧直接路径）。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        interval = TUNABLE["world_update"]["interval"]
        if ctx.round_no % interval != 0:
            return
        _hook = self._hook_proposal(ctx)
        if _hook is not None:
            # 钩子提案态：imprint log / world_update_cursor 读取只经 builder；
            # 两条 foundation 写入只经 builder；证据由 game_loop 在钩子收口时
            # 统一追加 system_record。无 builder 旧直接路径见下。
            log = _hook.get_data("imprint", "log", []) or []
            cursor = int(_hook.get_data("world_foundation", "world_update_cursor", 0) or 0)
            recent = [e for e in log if e.get("round", 0) > cursor]
            if not recent:
                return
            self._round_end_via_builder(_hook, ctx, recent, target_layer="global")
            return
        log = ctx.state.get_data("imprint", "log", []) or []
        cursor = int(ctx.state.get_data("world_foundation", "world_update_cursor", 0) or 0)
        recent = [e for e in log if e.get("round", 0) > cursor]
        if not recent:
            return
        self._write_summary(ctx, recent, target_layer="global")

    def _round_end_via_builder(self, builder, ctx: ModuleContext,
                               recent: list[dict],
                               target_layer: str = "global") -> None:
        """钩子提案态：压缩印记并写入两条 foundation（只经 builder）。

        聚合 / 去重 / 截断 / trace 与旧路径一致；轮次取 builder.scope.round_no；
        证据由 game_loop 在钩子收口时统一追加 system_record。
        """
        # ---- 压缩：按地点聚合，行为去重取末三条，限字数 ----
        by_place: dict[str, list] = {}
        for e in recent:
            by_place.setdefault(e.get("place", "未知"), []).append(e)
        lines = []
        for place, items in by_place.items():
            acts = "、".join(dict.fromkeys(i["action"] for i in items[-3:]))
            lines.append(f"{place}：{acts}（共{len(items)}条）")
        round_no = builder.scope.round_no
        summary = f"至第{round_no}轮：" + "；".join(lines)[:300]
        builder.write_foundation(f"world_update:{round_no}",
                                 {"summary": summary, "cursor": round_no},
                                 layer=target_layer)
        builder.write_foundation("world_update_cursor", round_no,
                                 layer=target_layer)
        ctx.bus.trace(self.name, "update", f"压缩写入 {len(recent)} 条印记（{len(by_place)} 地点）")

    def _write_summary(self, ctx: ModuleContext, recent: list[dict],
                       target_layer: str = "global") -> None:
        """压缩印记并写入地基（自 on_round_end 抽出的私有方法，
        update_foundation(target_layer) 语义以此形式落地——钩子协议签名不动）。
        target_layer 缺省 "global"；经侧表记录，不影响读取方。"""
        # ---- 压缩：按地点聚合，行为去重取末三条，限字数 ----
        by_place: dict[str, list] = {}
        for e in recent:
            by_place.setdefault(e.get("place", "未知"), []).append(e)
        lines = []
        for place, items in by_place.items():
            acts = "、".join(dict.fromkeys(i["action"] for i in items[-3:]))
            lines.append(f"{place}：{acts}（共{len(items)}条）")
        summary = f"至第{ctx.round_no}轮：" + "；".join(lines)[:300]
        ctx.state.write_foundation(f"world_update:{ctx.round_no}",
                                   {"summary": summary, "cursor": ctx.round_no},
                                   source=self.name, layer=target_layer)
        ctx.state.write_foundation("world_update_cursor", ctx.round_no,
                                   source=self.name, layer=target_layer)
        ctx.bus.trace(self.name, "update", f"压缩写入 {len(recent)} 条印记（{len(by_place)} 地点）")
