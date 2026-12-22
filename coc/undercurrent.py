"""
可插拔模块：暗流涌动
==================================
- L5 级叙事：潜在事件在后台积聚（压力值 0-100），玩家主动关注时揭示（AI 建议 + 程序校验压力）
- 默认不主动影响线索链，仅以微小随机值增添风味（"暗流风味"）
- 两类触发路径：
    ① 主动关注：AI 调 gen__reveal_undercurrent → 程序校验压力是否足够 → 揭示并扣压
    ② 微小随机风味：每轮小概率注入氛围素材（不触发事件、不占篇幅）
- 与线索链联动：clue 状态里的"暗流因子"反线索会加速压力积聚（状态接口读取，通信墙）
- 时间流联动：允许"无事发生"（短行动不推进时间），但压力照常积聚——后台世界暗流涌动
"""
from __future__ import annotations

import random

from config import TUNABLE  # noqa: E402
from engine import extract_route as _er  # noqa: E402  （Phase7 world.undercurrent）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class Undercurrent(BaseModule):
    name = "undercurrent"
    description = "暗流涌动：后台压力积聚 + 主动关注揭示（程序校验）+ 微小随机风味"
    reads = {"undercurrent", "clue"}
    writes = {"undercurrent", "event_log"}
    requires = ["clue_chain"]     # 软依赖：反线索素材；禁用时退化为纯压力积聚
    execution_order = 46
    priority = 4
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("undercurrent", version=1, description="暗流压力与揭示记录")

        def reveal(args: dict) -> dict:
            cfg = TUNABLE["undercurrent"]
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：压力与线索板只经 builder 读取，写入只进提案 ops（不碰已提交 StateStore）。
                pressure = float(builder.get_data("undercurrent", "pressure", 0) or 0)
                # 程序校验：压力不足且未命中小型风味概率 → 尚未到揭示时机（AI 建议被驳回）
                if pressure < cfg["reveal_threshold"] and random.random() >= cfg["flavor_chance"] * 0.5:
                    ctx.bus.trace(self.name, "reveal_denied",
                                  f"压力 {pressure:.0f} < {cfg['reveal_threshold']}，驳回揭示")
                    return {"revealed": False, "pressure": round(pressure, 1),
                            "note": "暗流仍在水下积聚，此刻揭示为时过早。请继续以氛围渲染。"}
                material = self._gather_material(ctx, builder)
                new_pressure = max(0.0, pressure - cfg["reveal_cost"])
                builder.set_data("undercurrent", "pressure", new_pressure)
                builder.append_event("暗流涌动", "玩家", "主动关注揭示",
                                     (args.get("query") or "")[:40])
                # 工具 schema 不改（盲 AI）。真实轮次里工具常在正文定稿前调用，
                # draft_text 为空时用程序侧 system_record（本次调用的 intent/tool 记录）
                # 作为可定位证据；正文已存在时仍保留叙事引文作为补充证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                ctx.bus.trace(self.name, "reveal",
                              f"揭示一次，压力 {pressure:.0f}→{new_pressure:.0f}")
                return {"revealed": True, "pressure": round(new_pressure, 1), "material": material,
                        "note": "请将素材以环境细节/旁人闲谈/物品痕迹的方式自然揭示，不要点破机制。"}

            pressure = float(ctx.state.get_data("undercurrent", "pressure", 0) or 0)
            # 程序校验：压力不足且未命中小型风味概率 → 尚未到揭示时机（AI 建议被驳回）
            if pressure < cfg["reveal_threshold"] and random.random() >= cfg["flavor_chance"] * 0.5:
                ctx.bus.trace(self.name, "reveal_denied",
                              f"压力 {pressure:.0f} < {cfg['reveal_threshold']}，驳回揭示")
                return {"revealed": False, "pressure": round(pressure, 1),
                        "note": "暗流仍在水下积聚，此刻揭示为时过早。请继续以氛围渲染。"}
            material = self._gather_material(ctx)
            new_pressure = max(0.0, pressure - cfg["reveal_cost"])
            ctx.state.set_data("undercurrent", "pressure", new_pressure, source=self.name)
            ctx.state.append_event("暗流涌动", "玩家", "主动关注揭示", (args.get("query") or "")[:40])
            ctx.bus.trace(self.name, "reveal", f"揭示一次，压力 {pressure:.0f}→{new_pressure:.0f}")
            return {"revealed": True, "pressure": round(new_pressure, 1), "material": material,
                    "note": "请将素材以环境细节/旁人闲谈/物品痕迹的方式自然揭示，不要点破机制。"}

        ctx.ai.register_tool(
            name="gen__reveal_undercurrent",
            description="玩家主动关注环境异样/打听闲话/追查背景时调用：根据暗流压力"
                        "决定是否揭示暗中积聚的素材。",
            parameters={
                "type": "object", "required": ["query"],
                "properties": {"query": {"type": "string", "description": "玩家在关注什么（一句话）"}},
            },
            handler=reveal,
            write_mode="proposal")

    @staticmethod
    def _hook_proposal(ctx: ModuleContext):
        """当前 on_round_end 钩子绑定的提案 builder（无作用域 → None）。"""
        return ctx.ai.current_proposal_builder()

    @staticmethod
    def _pressure_gain(cfg: dict, tool_calls: list[dict], board: dict) -> float:
        gain = cfg["base_gain"]
        if any(tc.get("name") in ("coc__check", "coc__san_check") for tc in tool_calls):
            gain += cfg["check_bonus"]                       # 调查加热
        if any(c.get("counter_layer") == "undercurrent" for c in board.values()):
            gain += cfg["counter_clue_bonus"]                # 反线索（暗流因子）加速积聚
        return gain

    def _pressure_via_builder(self, cfg: dict, tool_calls: list[dict], builder) -> None:
        """钩子提案态：压力/线索板读取与压力写入只经 builder（不碰已提交 StateStore）。"""
        pressure = float(builder.get_data("undercurrent", "pressure", 0) or 0)
        gain = self._pressure_gain(
            cfg, tool_calls, builder.get_data("clue", "board", {}) or {})
        builder.set_data("undercurrent", "pressure",
                         round(min(100.0, pressure + gain), 1))

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        cfg = TUNABLE["undercurrent"]
        _hook = self._hook_proposal(ctx)
        if _hook is not None:
            # 钩子提案态：证据由 game_loop 在钩子收口时统一追加 system_record。
            self._pressure_via_builder(cfg, tool_calls, _hook)
        else:
            pressure = float(ctx.state.get_data("undercurrent", "pressure", 0) or 0)
            gain = self._pressure_gain(
                cfg, tool_calls, ctx.state.get_data("clue", "board", {}) or {})
            pressure = min(100.0, pressure + gain)
            ctx.state.set_data("undercurrent", "pressure", round(pressure, 1), source=self.name)
        # 微小随机风味：偶尔让玩家不主动探索也能感到暗流（6.5）
        if random.random() < cfg["flavor_chance"]:
            flavor = random.choice(cfg["flavor_pool"])
            ctx.ai.inject_hidden_instruction(
                f"【暗流风味】下一轮叙事可择机埋入：{flavor}（作为背景细节）。",
                priority=4)
            ctx.bus.trace(self.name, "flavor", flavor)

    @staticmethod
    def _gather_material(ctx: ModuleContext, builder=None) -> list[str]:
        board = (builder.get_data("clue", "board", {}) if builder is not None
                 else ctx.state.get_data("clue", "board", {})) or {}
        pool = [f"线索回响：{c['name']}——{c['content']}"
                for c in board.values() if c.get("counter_layer") == "undercurrent"]
        pool += list(TUNABLE["undercurrent"]["ambient_pool"])
        random.shuffle(pool)
        return pool[:2]


# ============================================================
# Phase 7：world.undercurrent（原 gen__reveal_undercurrent 后台化）
# ============================================================
WORLD_UNDERCURRENT_EVENT_TYPE = _er.WORLD_UNDERCURRENT_EVENT_TYPE


def commit_world_undercurrent(state, round_no: int, payload: dict) -> dict:
    """提交阶段 writer：保留压力阈值/随机风味门控与扣压/事件写面。"""
    p = payload if isinstance(payload, dict) else {}
    query = str(p.get("query") or "")[:40]
    cfg = TUNABLE["undercurrent"]
    try:
        pressure = float(state.get_data("undercurrent", "pressure", 0) or 0)
    except (TypeError, ValueError):
        pressure = 0.0
    if (pressure < cfg["reveal_threshold"]
            and random.random() >= cfg["flavor_chance"] * 0.5):
        return {"revealed": False, "applied": False,
                "pressure": round(pressure, 1),
                "reason": "pressure_insufficient",
                "note": "暗流仍在水下积聚，此刻揭示为时过早。"}
    new_pressure = max(0.0, pressure - cfg["reveal_cost"])
    state.set_data("undercurrent", "pressure", new_pressure,
                   source="undercurrent")
    state.append_event("暗流涌动", "玩家", "主动关注揭示", query)
    return {"revealed": True, "applied": True,
            "pressure": round(new_pressure, 1), "query": query}


def _route_world_undercurrent(proposal, *, state=None, round_no: int = 0,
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
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=WORLD_UNDERCURRENT_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=WORLD_UNDERCURRENT_EVENT_TYPE,
        intent_id=f"undercurrent:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args, writer="undercurrent", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="kp_output", authority="fact_proposal",
        event_type=WORLD_UNDERCURRENT_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_undercurrent(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed",
            "event_type": WORLD_UNDERCURRENT_EVENT_TYPE, "payload": payload}


def _ensure_world_undercurrent_registered() -> None:
    _er.register_handler(
        WORLD_UNDERCURRENT_EVENT_TYPE, _route_world_undercurrent,
        requires_fact_authority=True)


_ensure_world_undercurrent_registered()


async def extract_undercurrent_event(state, round_no: int, *, kp_text: str = "",
                                     llm=None, bus=None, scope=None,
                                     session_id: str = "") -> dict:
    """KP 输出后抽取 world.undercurrent（只登记提案，提交前零写）。"""
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {"round": r, "event_type": WORLD_UNDERCURRENT_EVENT_TYPE,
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
        provenance={"module": "undercurrent",
                    "schema": WORLD_UNDERCURRENT_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        extractor = getattr(_er, "extract" + chr(95) + "events")
        result = await extractor(
            llm, source, WORLD_UNDERCURRENT_EVENT_TYPE,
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
        "event_type": WORLD_UNDERCURRENT_EVENT_TYPE,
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
