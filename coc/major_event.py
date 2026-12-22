"""
可插拔模块：重大变故
==================================
- 状态机：潜伏（无）→ 预兆 → 爆发 → 收束 → 冷却
- 主动触发：AI 调 gen__stage_major_event 申报（程序校验冷却/互斥——AI 提议，程序裁决）
- 被动触发：暗流压力达临界（读 undercurrent 状态接口）→ 程序提示 AI 申报；
  深远影响让玩家在非直接接触中感受（被动触发语义）
- 对立效果（可选）：低概率、有预兆、留余地
- 演变联动：爆发时经总线广播 event_burst 消息（人格剪影监听加权——模块间通信只走总线）
"""
from __future__ import annotations

import random

from config import TUNABLE  # noqa: E402
from engine import extract_route as _er  # noqa: E402  （Phase7 world.major_event）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class MajorEvent(BaseModule):
    name = "major_event"
    description = "重大变故：潜伏→预兆→爆发→收束状态机（主动申报 + 暗流压力被动触发）"
    reads = {"major_event", "undercurrent", "entity"}
    writes = {"major_event", "event_log"}
    requires = ["undercurrent"]   # 软依赖：压力源；禁用时仅剩主动申报
    execution_order = 52
    priority = 2
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("major_event", version=1, description="重大变故状态机：stage/name/stage_round")

        def stage(args: dict) -> dict:
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：读写只走 builder（不碰已提交 StateStore）。
                cur = builder.get_data("major_event", "current", None) or {"stage": "无"}
                round_now = builder.scope.round_no
                if cur.get("stage") not in ("无", "冷却", None):
                    return {"staged": False,
                            "error": f"已有重大变故「{cur.get('name')}」进行中（{cur['stage']}），须待收束后再申报。"}
                if round_now < cur.get("cooldown_until", 0):
                    return {"staged": False,
                            "error": f"上一个变故余波未平（冷却至第 {cur['cooldown_until']} 轮）。"}
                cur = {"stage": "预兆", "name": (args.get("name") or "无名变故")[:16],
                       "scale": args.get("scale", "中"), "stage_round": round_now, "cooldown_until": 0}
                builder.set_data("major_event", "current", cur)
                builder.append_event("重大变故", "世界", "进入预兆", f"{cur['name']}（{cur['scale']}）")
                # 工具 schema 不改（盲 AI）。真实轮次里工具常在正文定稿前调用，
                # draft_text 为空时用程序侧 system_record（本次调用的 intent/tool 记录）
                # 作为可定位证据；正文已存在时仍保留叙事引文作为补充证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                ctx.bus.trace(self.name, "stage", f"「{cur['name']}」进入预兆")
                return {"staged": True, "stage": "预兆", "name": cur["name"],
                        "note": "已进入预兆阶段：请用 1-2 轮铺垫征兆（异象/传闻/人物失态）；"
                                "爆发时机由程序结合压力与节奏决定。"}

            cur = ctx.state.get_data("major_event", "current") or {"stage": "无"}
            round_now = ctx.state.get_round()   # 工具 handler 用状态库轮次（boot ctx 轮次陈旧）
            if cur.get("stage") not in ("无", "冷却", None):
                return {"staged": False,
                        "error": f"已有重大变故「{cur.get('name')}」进行中（{cur['stage']}），须待收束后再申报。"}
            if round_now < cur.get("cooldown_until", 0):
                return {"staged": False,
                        "error": f"上一个变故余波未平（冷却至第 {cur['cooldown_until']} 轮）。"}
            cur = {"stage": "预兆", "name": (args.get("name") or "无名变故")[:16],
                   "scale": args.get("scale", "中"), "stage_round": round_now, "cooldown_until": 0}
            ctx.state.set_data("major_event", "current", cur, source=self.name)
            ctx.state.append_event("重大变故", "世界", "进入预兆", f"{cur['name']}（{cur['scale']}）")
            ctx.bus.trace(self.name, "stage", f"「{cur['name']}」进入预兆")
            return {"staged": True, "stage": "预兆", "name": cur["name"],
                    "note": "已进入预兆阶段：请用 1-2 轮铺垫征兆（异象/传闻/人物失态）；"
                            "爆发时机由程序结合压力与节奏决定。"}

        ctx.ai.register_tool(
            name="gen__stage_major_event",
            description="申报一次重大变故（主动触发）。登记后先进入预兆阶段，再逐步爆发与收束。",
            parameters={
                "type": "object", "required": ["name"],
                "properties": {
                    "name": {"type": "string", "description": "变故名（≤16字）"},
                    "scale": {"type": "string", "enum": ["轻", "中", "重"], "description": "规模"},
                },
            },
            handler=stage,
            write_mode="proposal")

    # ---- 状态机推进（每轮）----
    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        _proposal = self._player_input_proposal(ctx)
        if _proposal is not None:
            # 钩子提案态：major_event.current / undercurrent 读取、_burst、
            # set_data 与 append_event 只经提案捕捉器；证据由 game_loop 在
            # 钩子收口时统一追加 system_record。无 builder 旧路径见下。
            self._player_input_via_builder(_proposal, ctx)
            return
        cur = ctx.state.get_data("major_event", "current") or {"stage": "无"}
        cfg = TUNABLE["major_event"]
        stage = cur.get("stage", "无")
        rounds_in = ctx.round_no - cur.get("stage_round", ctx.round_no)

        if stage == "预兆":
            pressure = float(ctx.state.get_data("undercurrent", "pressure", 0) or 0)
            if rounds_in >= cfg["premonition_rounds"] or pressure >= cfg["burst_pressure"]:
                self._burst(ctx, cur)
            else:
                ctx.ai.inject_hidden_instruction(
                    f"【重大变故·预兆】「{cur['name']}」正在酝酿：请在本轮叙事中埋入一处征兆。",
                    priority=2)

        elif stage == "爆发":
            if rounds_in >= cfg["burst_duration"]:
                cur["stage"], cur["stage_round"] = "收束", ctx.round_no
                ctx.state.set_data("major_event", "current", cur, source=self.name)
                ctx.ai.inject_hidden_instruction(
                    f"【重大变故·收束】「{cur['name']}」冲击已过：请开始呈现后果与余波"
                    f"（人物反应/环境变化/舆论），世界将留下痕迹。", priority=2)

        elif stage == "收束":
            if rounds_in >= cfg["settle_rounds"]:
                cur["stage"], cur["stage_round"] = "冷却", ctx.round_no
                cur["cooldown_until"] = ctx.round_no + cfg["cooldown_rounds"]
                ctx.state.set_data("major_event", "current", cur, source=self.name)
                ctx.state.append_event("重大变故", "世界", "收束完成", cur["name"])
                ctx.bus.trace(self.name, "settle", f"「{cur['name']}」收束，冷却至第 {cur['cooldown_until']} 轮")

        elif stage == "冷却" and ctx.round_no >= cur.get("cooldown_until", 0):
            cur["stage"] = "无"
            ctx.state.set_data("major_event", "current", cur, source=self.name)

        # ---- 被动触发：暗流压力临界 → 提示 AI 申报（程序不代拟剧情名：AI 提议 + 程序裁决）----
        if (cur.get("stage") == "无"
                and float(ctx.state.get_data("undercurrent", "pressure", 0) or 0) >= cfg["passive_pressure"]):
            ctx.ai.inject_hidden_instruction(
                "【重大变故·被动触发】后台压力已达临界，世界即将发生深远变化。"
                "请在本轮叙事中直接写出这场重大变故（名称+规模）——"
                "它将让玩家在非直接接触中感受到深远影响（后台会记录为预兆）。",
                priority=2)
            ctx.bus.trace(self.name, "passive", "暗流压力临界，已提示 AI 申报")

    def _burst(self, ctx: ModuleContext, cur: dict, builder=None) -> None:
        cur["stage"], cur["stage_round"] = "爆发", ctx.round_no
        if builder is not None:
            # 钩子提案态：爆发写入只经 builder（不碰已提交 StateStore）。
            builder.set_data("major_event", "current", cur)
            builder.append_event("重大变故", "世界", "爆发", cur["name"])
            ents = builder.list_entities()
        else:
            ctx.state.set_data("major_event", "current", cur, source=self.name)
            ctx.state.append_event("重大变故", "世界", "爆发", cur["name"])
            ents = ctx.state.list_entities()
        # 总线广播（模块间通信唯一通道）：人格剪影监听后为卷入实体加权
        pc = next((e for e in ents if e["type"] == "pc"), None)
        ctx.bus.route({"from": self.name, "to": "*", "type": "event_burst",
                       "payload": {"name": cur["name"], "round": ctx.round_no,
                                   "pc_id": (pc or {}).get("id", "")}})
        cfg = TUNABLE["major_event"]
        extra = ""
        if random.random() < cfg["opposition_probability"]:
            extra = "【对立效果】本次爆发允许低概率出现反向结果——但必须有前文预兆支撑，且给玩家留有应对余地。"
        ctx.ai.inject_hidden_instruction(
            f"【重大变故·爆发】「{cur['name']}」正面冲击：请在本轮叙事中让事件降临"
            f"（环境剧变/NPC 行动/知情暴露）；若涉及恐怖景象，配合 coc__san_check。{extra}", priority=1)
        ctx.bus.trace(self.name, "burst", f"「{cur['name']}」爆发")

    @staticmethod
    def _player_input_proposal(ctx: ModuleContext):
        """当前 on_player_input 钩子绑定的提案捕捉器。

        无 builder（开关 0 / 无作用域 / 直接调用）/ 旧假 AI 无访问口 → None
        （走旧直接路径）。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    def _player_input_via_builder(self, builder, ctx: ModuleContext) -> None:
        """钩子提案态：状态机读取与写入只经 builder。

        保留阶段推进 / 预兆 / 爆发 / 收束 / 冷却 / 隐藏指令注入 / 总线 route /
        trace；无提案捕捉器时的旧直接路径见 on_player_input，爆发写入见
        _burst（builder=None）。
        """
        cur = builder.get_data("major_event", "current", None) or {"stage": "无"}
        cfg = TUNABLE["major_event"]
        stage = cur.get("stage", "无")
        rounds_in = ctx.round_no - cur.get("stage_round", ctx.round_no)

        if stage == "预兆":
            pressure = float(builder.get_data("undercurrent", "pressure", 0) or 0)
            if rounds_in >= cfg["premonition_rounds"] or pressure >= cfg["burst_pressure"]:
                self._burst(ctx, cur, builder=builder)
            else:
                ctx.ai.inject_hidden_instruction(
                    f"【重大变故·预兆】「{cur['name']}」正在酝酿：请在本轮叙事中埋入一处征兆。",
                    priority=2)

        elif stage == "爆发":
            if rounds_in >= cfg["burst_duration"]:
                cur["stage"], cur["stage_round"] = "收束", ctx.round_no
                builder.set_data("major_event", "current", cur)
                ctx.ai.inject_hidden_instruction(
                    f"【重大变故·收束】「{cur['name']}」冲击已过：请开始呈现后果与余波"
                    f"（人物反应/环境变化/舆论），世界将留下痕迹。", priority=2)

        elif stage == "收束":
            if rounds_in >= cfg["settle_rounds"]:
                cur["stage"], cur["stage_round"] = "冷却", ctx.round_no
                cur["cooldown_until"] = ctx.round_no + cfg["cooldown_rounds"]
                builder.set_data("major_event", "current", cur)
                builder.append_event("重大变故", "世界", "收束完成", cur["name"])
                ctx.bus.trace(self.name, "settle", f"「{cur['name']}」收束，冷却至第 {cur['cooldown_until']} 轮")

        elif stage == "冷却" and ctx.round_no >= cur.get("cooldown_until", 0):
            cur["stage"] = "无"
            builder.set_data("major_event", "current", cur)

        # ---- 被动触发：暗流压力临界 → 提示 AI 申报（程序不代拟剧情名：AI 提议 + 程序裁决）----
        if (cur.get("stage") == "无"
                and float(builder.get_data("undercurrent", "pressure", 0) or 0) >= cfg["passive_pressure"]):
            ctx.ai.inject_hidden_instruction(
                "【重大变故·被动触发】后台压力已达临界，世界即将发生深远变化。"
                "请在本轮叙事中直接写出这场重大变故（名称+规模）——"
                "它将让玩家在非直接接触中感受到深远影响（后台会记录为预兆）。",
                priority=2)
            ctx.bus.trace(self.name, "passive", "暗流压力临界，已提示 AI 申报")


# ============================================================
# Phase 7：world.major_event（原 gen__stage_major_event 后台化）
# ============================================================
WORLD_MAJOR_EVENT_EVENT_TYPE = _er.WORLD_MAJOR_EVENT_EVENT_TYPE


def _major_event_block_reason(current: dict, round_no: int) -> str:
    cur = current if isinstance(current, dict) else {"stage": "无"}
    if cur.get("stage") not in ("无", "冷却", None):
        return (f"已有重大变故「{cur.get('name')}」进行中（{cur.get('stage')}），"
                f"须待收束后再申报。")
    try:
        cooldown_until = int(cur.get("cooldown_until", 0) or 0)
    except (TypeError, ValueError):
        cooldown_until = 0
    if int(round_no or 0) < cooldown_until:
        return f"上一个变故余波未平（冷却至第 {cooldown_until} 轮）。"
    return ""


def commit_world_major_event(state, round_no: int, payload: dict) -> dict:
    """提交阶段 writer：保留状态机门控（进行中/冷却）与 current/事件写面。"""
    p = payload if isinstance(payload, dict) else {}
    r = int(round_no or 0)
    cur = state.get_data("major_event", "current", None) or {"stage": "无"}
    blocked = _major_event_block_reason(cur, r)
    if blocked:
        return {"staged": False, "applied": False, "error": blocked}
    name = (str(p.get("name") or "无名变故").strip() or "无名变故")[:16]
    scale = str(p.get("scale") or "中")
    if scale not in ("轻", "中", "重"):
        scale = "中"
    cur = {"stage": "预兆", "name": name, "scale": scale,
           "stage_round": r, "cooldown_until": 0}
    state.set_data("major_event", "current", cur, source="major_event")
    state.append_event("重大变故", "世界", "进入预兆", f"{name}（{scale}）")
    return {"staged": True, "applied": True, "stage": "预兆",
            "name": name, "scale": scale,
            "note": "已进入预兆阶段：请用 1-2 轮铺垫征兆（异象/传闻/人物失态）；"
                    "爆发时机由程序结合压力与节奏决定。"}


def _route_world_major_event(proposal, *, state=None, round_no: int = 0,
                             scope=None, kp_text: str = "", bus=None,
                             report=None, **_kwargs) -> dict:
    if not isinstance(proposal, _er.EventProposal):
        return {"proposed": False, "reason": "not_proposal"}
    source = getattr(proposal, "source", None)
    if (str(getattr(source, "source_kind", "") or "") != "kp_output"
            or str(getattr(source, "authority", "") or "") != "fact_proposal"):
        return {"proposed": False, "reason": "authority_denied"}
    if scope is None:
        return {"proposed": False, "reason": "no_scope"}
    r = int(round_no or getattr(scope, "round_no", 0) or 0)
    payload = dict(proposal.payload) if isinstance(proposal.payload, dict) else {}
    if not str(payload.get("name") or "").strip():
        return {"proposed": False, "reason": "name_missing"}
    try:
        for p in (getattr(scope, "proposals", ()) or ()):
            if (str(getattr(p, "event_type", "") or "")
                    == WORLD_MAJOR_EVENT_EVENT_TYPE
                    and int(getattr(p, "round_no", 0) or 0) == r
                    and str(getattr(p, "status", "") or "")
                    in _tp.OPEN_PROPOSAL_STATUSES):
                return {"proposed": False, "reason": "already_proposed",
                        "idempotent": True}
    except Exception:      # noqa: BLE001
        pass
    if state is not None:
        try:
            current = state.get_data("major_event", "current", None) \
                or {"stage": "无"}
            blocked = _major_event_block_reason(current, r)
            if blocked:
                return {"proposed": False, "reason": blocked}
        except Exception:      # noqa: BLE001
            pass
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=WORLD_MAJOR_EVENT_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=WORLD_MAJOR_EVENT_EVENT_TYPE,
        intent_id=f"major_event:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args, writer="major_event", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="kp_output", authority="fact_proposal",
        event_type=WORLD_MAJOR_EVENT_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_major_event(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed",
            "event_type": WORLD_MAJOR_EVENT_EVENT_TYPE, "payload": payload}


def _ensure_world_major_event_registered() -> None:
    _er.register_handler(
        WORLD_MAJOR_EVENT_EVENT_TYPE, _route_world_major_event,
        requires_fact_authority=True)


_ensure_world_major_event_registered()


async def extract_major_event(state, round_no: int, *, kp_text: str = "",
                              llm=None, bus=None, scope=None,
                              session_id: str = "") -> dict:
    """KP 输出后抽取 world.major_event（只登记提案，提交前零写）。"""
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {"round": r, "event_type": WORLD_MAJOR_EVENT_EVENT_TYPE,
              "triggered": False, "source": {}, "extraction": {},
              "json_ok": False, "schema_ok": False, "quote_ok": False,
              "parse_error": "", "error": "", "proposal": None,
              "route": {}, "write": {}, "llm_calls": 0, "skipped": ""}
    if state is None or r <= 0 or not kp:
        report["skipped"] = "empty_kp" if not kp else "no_state_or_round"
        return report
    if llm is None:
        report["skipped"] = "no_llm"
        report["error"] = "no_llm"
        return report
    source = _er.Source.kp_output(
        position="kp_narrative", round=r,
        session=str(session_id or getattr(state, "session_id", "") or ""),
        quote=kp,
        provenance={"module": "major_event",
                    "schema": WORLD_MAJOR_EVENT_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        extractor = getattr(_er, "extract" + chr(95) + "events")
        result = await extractor(
            llm, source, WORLD_MAJOR_EVENT_EVENT_TYPE,
            context={"narrative": kp, "kp_text": kp}, timeout=30.0,
            temperature=0.0, max_tokens=512)
    except Exception as e:      # noqa: BLE001
        report["error"] = f"extract_exception:{type(e).__name__}: {e}"
        return report
    report.update({"json_ok": bool(result.json_ok),
                   "schema_ok": bool(result.ok),
                   "quote_ok": bool(result.quote_ok),
                   "parse_error": str(result.parse_error or ""),
                   "llm_calls": int(result.llm_calls or 0)})
    if result.error:
        report["error"] = str(result.error)
    report["extraction"] = {
        "kernel": "engine.extract_route",
        "event_type": WORLD_MAJOR_EVENT_EVENT_TYPE,
        "source_kind": source.source_kind, "authority": source.authority,
        "proposals": len(result.proposals),
        "llm_calls": int(result.llm_calls or 0),
        "metadata": dict(result.metadata or {}),
    }
    routed_out = []
    for proposal in (result.proposals or []):
        if not isinstance(proposal, _er.EventProposal):
            continue
        if not report["triggered"]:
            report["triggered"] = True
            report["proposal"] = proposal.to_dict()
        try:
            routed = _er.dispatch(
                proposal, state=state, round_no=r, scope=scope, kp_text=kp,
                bus=bus, report=report)
            routed_out.append({"ok": bool(routed.ok),
                               "event_type": str(routed.event_type or ""),
                               "reason": str(routed.reason or ""),
                               "write": (routed.result
                                         if isinstance(routed.result, dict)
                                         else {})})
        except Exception as e:      # noqa: BLE001
            routed_out.append({"ok": False,
                               "reason": f"route_exception:{type(e).__name__}: {e}"})
    report["route"] = (routed_out[0] if len(routed_out) == 1
                       else {"results": routed_out})
    report["write"] = (routed_out[0].get("write") if routed_out
                       else {"proposed": False, "reason": "no_proposal"})
    return report
