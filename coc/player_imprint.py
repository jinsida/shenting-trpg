"""
可插拔模块：玩家行为印记
======================================
- 独立数据类型：通过 register_type 挂载，记录玩家行为、接触对象、地点——世界记住玩家
- 数据结构：actor+action+target+place+intent+importance（importance_tags 预留不填充）
- 重要性评估：AI 初步判断意图（有意/无意），程序按规则校验重要性：
    世界级影响行为（world_verbs）→ 高；涉及关键人物/危险源/线索实体 → 中高；
    有意接触已注册实体 → 中；其余 → 低
- 老化机制：重要性分级遗忘周期走 config（接口预留）；老化时世界地基痕迹不删除
- 双通道采集：AI 主动调用 gen__log_imprint + 程序从工具日志/本轮检定台账自动捕获（检定/SAN/HP/实体接触）
- 下游：世界地基（联动）、世界更新（压缩）、NPC 决策、人格剪影
"""
from __future__ import annotations

import re

from config import TUNABLE  # noqa: E402
from coc import attr_gate  # noqa: E402  本轮检定台账唯一写入方（只读消费；标记协议下检定不经 coc__check 工具）
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules 包内）

# 极端检定档位：规则引擎写「失败大」、骰点解析/外部
# 登记可能写「大失败」，同一档两种写法都认；普通成功/失败不在此列。
EXTREME_LEVELS = ("大成功", "大失败", "失败大")


class PlayerImprint(BaseModule):
    name = "player_imprint"
    description = "玩家行为印记：记录行为/接触/地点 + 程序重要性校验 + 老化（世界记住玩家）"
    reads = {"imprint", "entity", "tag"}
    # owner 声明：importance=高 的印记在 _append 里经
    # ctx.state.write_foundation(f"imprint:{id}", ...) 写核心类型
    # world_foundation，所以 writes 必须含 world_foundation。声明只改审计归属
    # 口径（owner 字段仍 engine、写入逻辑/值/时机一字未动）；触发条件 = 印记
    # 重要性=高（world_verbs / SAN·HP 变化 / 极端检定）。
    writes = {"imprint", "world_foundation"}
    execution_order = 56
    priority = 4
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("imprint", version=1,
                                description="玩家行为印记：actor/action/target/place/intent/importance")

        def log_imprint(args: dict) -> dict:
            action = (args.get("action") or "").strip()
            if not action:
                return {"logged": False, "error": "行为描述不能为空。"}
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：entity/tags 读取、imprint log/counter 读写、高重要性
                # foundation 写入只经 builder（不碰已提交 StateStore）；拒绝不产提案。
                importance = self._judge_importance(ctx, action, args.get("target", ""),
                                                    args.get("intent", "有意"),
                                                    builder=builder)
                entry = self._make(ctx, action[:30], (args.get("target") or "无")[:20],
                                   (args.get("place") or "未知")[:20],
                                   args.get("intent", "有意"), importance,
                                   builder=builder)
                self._append(ctx, entry, builder=builder)
                # 工具 schema 不改（盲 AI）。真实轮次里工具常在正文定稿前调用，
                # draft_text 为空时用程序侧 system_record（本次调用的 intent/tool 记录）
                # 作为可定位证据；正文已存在时仍保留叙事引文作为补充证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                note = f"印记已记录（重要性：{importance}）。"
                if importance == "高":
                    note += "世界已记住这一行为（写入地基，不随老化删除）。"
                return {"logged": True, "importance": importance, "note": note}

            importance = self._judge_importance(ctx, action, args.get("target", ""),
                                                args.get("intent", "有意"))
            entry = self._make(ctx, action[:30], (args.get("target") or "无")[:20],
                               (args.get("place") or "未知")[:20],
                               args.get("intent", "有意"), importance)
            self._append(ctx, entry)
            note = f"印记已记录（重要性：{importance}）。"
            if importance == "高":
                note += "世界已记住这一行为（写入地基，不随老化删除）。"
            return {"logged": True, "importance": importance, "note": note}

        ctx.ai.register_tool(
            name="gen__log_imprint",
            description="记录玩家的标志性/有后果的行为（世界会记住）。intent: 有意=蓄意为之 / 无意=顺带或失误。",
            parameters={
                "type": "object", "required": ["action"],
                "properties": {
                    "action": {"type": "string", "description": "行为（≤30字）"},
                    "target": {"type": "string", "description": "对象（人/物/地点）"},
                    "place": {"type": "string", "description": "地点"},
                    "intent": {"type": "string", "enum": ["有意", "无意"]},
                },
            },
            handler=log_imprint,
            write_mode="proposal")

    @staticmethod
    def _hook_proposal(ctx: ModuleContext):
        """当前 on_round_end 钩子绑定的提案 builder。

        无作用域 / 开关 0 → None；旧假 AI 无访问口 → None（走旧直接路径）。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    # ---- 程序自动捕获（8.3 的程序面：工具日志 → 印记）----
    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        seen = set()   # 本轮已记的极端检定 (skill, level)：tool_calls 与检定台账同轮去重
        _hook = self._hook_proposal(ctx)
        for tc in tool_calls:
            res = tc.get("result", {}) or {}
            name = tc.get("name", "")
            if name == "coc__san_check" and res.get("loss", 0) > 0:
                self._append(ctx, self._make(ctx, f"目睹恐怖（SAN-{res['loss']}）", "自身", "由叙事推断",
                                             "无意", "高", _hook), _hook)
            elif name == "trunk__change_hp":
                delta = int(res.get("hp_after", 0)) - int(res.get("hp_before", 0))
                if delta != 0:
                    self._append(ctx, self._make(ctx, f"{'受伤' if delta < 0 else '恢复'}（HP {delta:+d}）",
                                                 "自身", "由叙事推断", "无意", "高", _hook), _hook)
            elif name == "coc__check" and res.get("success_level") in ("大成功", "失败大"):
                seen.add((str(res.get("skill", "检定")), str(res["success_level"])))
                self._append(ctx, self._make(ctx, f"{res.get('skill', '检定')}极端结果（{res['success_level']}）",
                                             "自身", "由叙事推断", "有意", "中高", _hook), _hook)
            elif name == "gen__register_entity" and res.get("registered"):
                self._append(ctx, self._make(ctx, f"接触新对象：{res.get('entity_id', '')}",
                                             "世界", "由叙事推断", "有意", "中", _hook), _hook)
        self._capture_extreme_checks(ctx, seen, _hook)
        self._age(ctx, _hook)

    def _capture_extreme_checks(self, ctx: ModuleContext, seen: set, hook=None) -> None:
        """补读本轮检定台账。

        标记协议下检定不走 coc__check 工具：玩家掷骰结果作为 user 消息注入下一轮时，
        由 dice_offer.note_resume → attr_gate.note_check 登记进 round_checks；工具日志
        里没有这次检定。故此处只读 attr_gate.checks_this_round，补记极端档位。

        去重：同轮同 (skill, level) 只记一条；seen 由 on_round_end 的 tool_calls 分支
        预置，同一次检定同时出现在工具结果与台账时不会重复。台账未装配/读取失败 →
        空表。
        """
        try:
            checks = attr_gate.checks_this_round(ctx.state)
        except Exception:
            return
        for rec in checks or ():
            if not isinstance(rec, dict):
                continue
            level = str(rec.get("level") or "")
            if level not in EXTREME_LEVELS:
                continue
            skill = str(rec.get("skill") or "")
            key = (skill, level)
            if key in seen:
                continue
            seen.add(key)
            self._append(ctx, self._make(ctx, f"{skill or '检定'}极端结果（{level}）",
                                         "自身", "由叙事推断", "有意", "中高", hook), hook)

    # ---- 重要性程序校验（8.3 四条规则，不穷举）----
    def _judge_importance(self, ctx: ModuleContext, action: str, target: str, intent: str,
                          builder=None) -> str:
        cfg = TUNABLE["player_imprint"]
        # 1) 世界级影响行为 → 高
        if re.search(cfg["world_verbs"], action):
            return "高"
        # 2) 主线节点状态变化（关键人物/危险源/线索实体）→ 中高
        if builder is not None:
            ent = builder.find_entity_by_name(target) if target else None
            tags = builder.get_tags(ent["id"]) if ent else []
        else:
            ent = ctx.state.find_entity_by_name(target) if target else None
            tags = ctx.state.get_tags(ent["id"]) if ent else []
        if ent and any(t["tag"] in ("关键人物", "危险源", "线索") for t in tags):
            return "中高"
        # 3/4) 仅影响当前模组：强度不高 → 低；有意接触已注册对象 → 中
        if intent == "有意" and ent is not None:
            return "中"
        return "低"

    # ---- 老化机制（8.4：周期走 config；地基痕迹不删除）----
    def _age(self, ctx: ModuleContext, hook=None) -> None:
        cfg = TUNABLE["player_imprint"]
        if hook is not None:
            log = hook.get_data("imprint", "log", []) or []
            round_no = hook.scope.round_no
        else:
            log = ctx.state.get_data("imprint", "log", []) or []
            round_no = ctx.round_no
        keep = [e for e in log if not (
            (e["importance"] == "低" and round_no - e["round"] > cfg["aging_low_rounds"])
            or (e["importance"] == "中" and round_no - e["round"] > cfg["aging_mid_rounds"]))]
        if len(keep) != len(log):
            if hook is not None:
                hook.set_data("imprint", "log", keep)
            else:
                ctx.state.set_data("imprint", "log", keep, source=self.name)
            ctx.bus.trace(self.name, "age", f"老化清理 {len(log) - len(keep)} 条印记（地基痕迹保留）")

    def _make(self, ctx: ModuleContext, action: str, target: str, place: str,
              intent: str, importance: str, builder=None) -> dict:
        if builder is not None:
            round_no = builder.scope.round_no
        else:
            round_no = ctx.state.get_round()
        return {"id": self._next_id(ctx, builder=builder), "round": round_no, "actor": "PC",
                "action": action[:30], "target": target[:20], "place": place[:20],
                "intent": intent, "importance": importance, "importance_tags": []}  # 8.2 预留

    def _append(self, ctx: ModuleContext, entry: dict, builder=None) -> None:
        if builder is not None:
            log = builder.get_data("imprint", "log", []) or []
            log.append(entry)
            log = log[-TUNABLE["player_imprint"]["max_log"]:]
            builder.set_data("imprint", "log", log)
            if entry["importance"] == "高":
                builder.write_foundation(
                    f"imprint:{entry['id']}",
                    {k: entry[k] for k in ("round", "action", "target", "place")})
            ctx.bus.trace(self.name, "imprint",
                          f"[{entry['id']}] {entry['action']}（{entry['importance']}）")
            return
        log = ctx.state.get_data("imprint", "log", []) or []
        log.append(entry)
        log = log[-TUNABLE["player_imprint"]["max_log"]:]
        ctx.state.set_data("imprint", "log", log, source=self.name)
        if entry["importance"] == "高":
            ctx.state.write_foundation(f"imprint:{entry['id']}",
                                       {k: entry[k] for k in ("round", "action", "target", "place")},
                                       source=self.name)
        ctx.bus.trace(self.name, "imprint", f"[{entry['id']}] {entry['action']}（{entry['importance']}）")

    def _next_id(self, ctx: ModuleContext, builder=None) -> int:
        if builder is not None:
            n = int(builder.get_data("imprint", "counter", 0) or 0) + 1
            builder.set_data("imprint", "counter", n)
            return n
        n = int(ctx.state.get_data("imprint", "counter", 0) or 0) + 1
        ctx.state.set_data("imprint", "counter", n, source=self.name)
        return n
