"""
可插拔模块：性格底色与标签沉底
==================================================
- 性格底色：高频标签长期沉淀，形成长期人格——每 N 轮结算一次
  （游戏内换算"每三个月"，结算周期走 config 待调优）
- 标签沉底：动态，权重足够自然沉底，符合人物性格变化；
  多次沉底生成新实体为后置项（需战役长度数据）
- 沉底动作：跨实体高频标签权重 +1（reinforce_tag，唯一写入路径），并写地基留档
- 遗忘接口：状态存储提供 remove_tag（删除面），老化周期待调优后接入
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入：base_module 留 modules/ 包内，不能写包内相对 ".base_module"


class TagSettling(BaseModule):
    name = "tag_settling"
    description = "标签沉底：高频标签沉淀为性格底色（权重沉底+地基留档），遗忘接口预留"
    reads = {"tag", "entity"}
    # writes 声明：on_round_end 在本轮有标签沉底时经
    # ctx.state.write_foundation("settled_tags", ...) 写核心类型 world_foundation，
    # 只声明 tag 会漏掉该写入 → 补 world_foundation。既有 tag 声明保留（实际经
    # reinforce_tag 加权写入，不走 set_data 写入口径，故常规扫描未见——不删）。
    # owner 字段仍归 engine，写入逻辑/值/时机不变。
    writes = {"tag", "world_foundation", "event_log"}
    execution_order = 74
    priority = 5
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
        cfg = TUNABLE["tag_settling"]
        if ctx.round_no % cfg["settle_interval"] != 0:
            return
        _hook = self._hook_proposal(ctx)
        if _hook is not None:
            # 钩子提案态：标签读取 / reinforce_tag / write_foundation /
            # append_event 只经 builder；证据由 game_loop 在钩子收口时统一追加
            # system_record。无 builder 旧直接路径见下。
            self._settle_via_builder(_hook, ctx)
            return
        # ---- 统计标签在多少实体上出现（高频 = 跨实体共识，非单点偶然）----
        tag_owners: dict[str, list[str]] = {}
        for ent in ctx.state.list_entities(only_world=True):
            for t in ctx.state.get_tags(ent["id"]):
                tag_owners.setdefault(t["tag"], []).append(ent["id"])
        settled = {}
        for tag, owners in tag_owners.items():
            if tag == "场外氛围" or len(owners) < cfg["settle_min_entities"]:
                continue
            settled[tag] = len(owners)
            for eid in owners:
                ctx.state.reinforce_tag(eid, tag, amount=1.0, source=self.name)  # 沉底加权
        if settled:
            ctx.state.write_foundation("settled_tags",
                                       {"round": ctx.round_no, "tags": settled},
                                       source=self.name)
            ctx.state.append_event("标签沉底", "世界", "沉底结算",
                                   "、".join(sorted(settled))[:60])
            ctx.bus.trace(self.name, "settle",
                          f"{len(settled)} 个高频标签沉底：{sorted(settled)}")

    def _settle_via_builder(self, builder, ctx: ModuleContext) -> None:
        """钩子提案态：统计 / 加权 / 地基 / 事件只经 builder。

        成熟标签门槛（settle_min_entities / 排除场外氛围）与 trace 与旧路径
        一致；轮次取 builder.scope.round_no；不新增 tag op。
        """
        cfg = TUNABLE["tag_settling"]
        tag_owners: dict[str, list[str]] = {}
        for ent in builder.list_entities(only_world=True):
            for t in builder.get_tags(ent["id"]):
                tag_owners.setdefault(t["tag"], []).append(ent["id"])
        settled = {}
        for tag, owners in tag_owners.items():
            if tag == "场外氛围" or len(owners) < cfg["settle_min_entities"]:
                continue
            settled[tag] = len(owners)
            for eid in owners:
                builder.reinforce_tag(eid, tag, amount=1.0)
        if settled:
            builder.write_foundation("settled_tags",
                                     {"round": builder.scope.round_no,
                                      "tags": settled})
            builder.append_event("标签沉底", "世界", "沉底结算",
                                 "、".join(sorted(settled))[:60])
            ctx.bus.trace(self.name, "settle",
                          f"{len(settled)} 个高频标签沉底：{sorted(settled)}")
