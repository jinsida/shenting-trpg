"""
可插拔模块：社交默契
==================================
- 程序识别"此处应有默契"的时机，AI 自行选择表现方式（层级定位：游戏内角色互动层）
- 共享默契事件（数据层独立类型）：关系对 + 事件类型，由 AI 经 gen__bond_event 登记
- 检测：玩家输入提及已建立默契的 NPC 且默契等级达标 → 注入"此处可有默契流露"
- 仲裁：与情感回应冲突 → 标签优先、玩家状态兜底，以约束优先级排序承载
  （本模块 priority=3 硬于情感回应的 4；玩家疲惫（状态感知 priority=1）更硬）
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402
from engine import extract_route as _er  # noqa: E402  （Phase7 world.bond_event）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）


class SocialRapport(BaseModule):
    name = "social_rapport"
    description = "社交默契：共享默契事件登记 + 程序识别默契时机（AI 决定表现）"
    reads = {"rapport", "entity"}
    writes = {"rapport", "event_log"}
    execution_order = 66
    priority = 3
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("rapport", version=1, description="共享默契事件：关系对+事件类型+等级")

        def bond(args: dict) -> dict:
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：读写只走 builder（不碰已提交 StateStore）。
                npc = builder.get_entity(args.get("npc_id", ""))
                if not npc or npc["type"] != "npc":
                    return {"bonded": False,
                            "error": "引用冲突：NPC 未注册，请先由 KP 叙事自然引入并由后台登记。"}
                store = builder.get_data("rapport", "store", {}) or {}
                pair = store.get(npc["id"], {"npc_name": npc["data"]["core"].get("name", npc["id"]),
                                             "events": [], "level": 0})
                event = (args.get("event_type") or "共处经历")[:16]
                pair["events"].append({"round": builder.scope.round_no, "type": event,
                                       "note": (args.get("note") or "")[:30]})
                pair["events"] = pair["events"][-8:]
                pair["level"] += 1
                store[npc["id"]] = pair
                builder.set_data("rapport", "store", store)
                builder.append_event("社交默契", "PC", "共享事件", f"与 {pair['npc_name']}：{event}")
                # 工具 schema 不改（盲 AI）。真实轮次里工具常在正文定稿前调用，
                # draft_text 为空时用程序侧 system_record（本次调用的 intent/tool 记录）
                # 作为可定位证据；正文已存在时仍保留叙事引文作为补充证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                # 同调用读己写：刚 set_data 的值应可经 builder 视图读回。
                visible = builder.get_data("rapport", "store", {}) or {}
                shown = visible.get(npc["id"]) or pair
                ctx.bus.trace(self.name, "bond", f"与 {shown['npc_name']} 默契等级 → {shown['level']}")
                return {"bonded": True, "npc": shown["npc_name"], "level": shown["level"],
                        "note": "共享默契事件已记录；此后提及该 NPC 时程序会识别默契时机。"}

            npc = ctx.state.get_entity(args.get("npc_id", ""))
            if not npc or npc["type"] != "npc":
                return {"bonded": False,
                        "error": "引用冲突：NPC 未注册，请先由 KP 叙事自然引入并由后台登记。"}
            store = ctx.state.get_data("rapport", "store", {}) or {}
            pair = store.get(npc["id"], {"npc_name": npc["data"]["core"].get("name", npc["id"]),
                                         "events": [], "level": 0})
            event = (args.get("event_type") or "共处经历")[:16]
            pair["events"].append({"round": ctx.state.get_round(), "type": event,
                                   "note": (args.get("note") or "")[:30]})
            pair["events"] = pair["events"][-8:]
            pair["level"] += 1
            store[npc["id"]] = pair
            ctx.state.set_data("rapport", "store", store, source=self.name)
            ctx.state.append_event("社交默契", "PC", "共享事件", f"与 {pair['npc_name']}：{event}")
            ctx.bus.trace(self.name, "bond", f"与 {pair['npc_name']} 默契等级 → {pair['level']}")
            return {"bonded": True, "npc": pair["npc_name"], "level": pair["level"],
                    "note": "共享默契事件已记录；此后提及该 NPC 时程序会识别默契时机。"}

        ctx.ai.register_tool(
            name="gen__bond_event",
            description="记录 PC 与 NPC 的'默契瞬间'（共同秘密/相视一笑/共历危机），供日后默契识别。",
            parameters={
                "type": "object", "required": ["npc_id", "event_type"],
                "properties": {
                    "npc_id": {"type": "string"},
                    "event_type": {"type": "string", "description": "如：共历危机/共同秘密/心照不宣"},
                    "note": {"type": "string", "description": "一句话备注"},
                },
            },
            handler=bond,
            write_mode="proposal")

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        store = ctx.state.get_data("rapport", "store", {}) or {}
        threshold = TUNABLE["social_rapport"]["trigger_level"]
        for rec in store.values():
            if rec.get("level", 0) < threshold:
                continue
            if rec.get("npc_name") and rec["npc_name"] in (text or ""):
                recent = "、".join(e["type"] for e in rec["events"][-3:])
                ctx.ai.inject_hidden_instruction(
                    f"【社交默契】此处应有默契：PC 与 {rec['npc_name']} 已有共享经历（{recent}）。"
                    f"可选择自然流露——一个眼神、一句只有彼此懂的话；表现方式由你决定。",
                    priority=3)
                ctx.bus.trace(self.name, "detected", f"默契时机：提及 {rec['npc_name']}")
                break

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        ctx.bus.trace(self.name, "round_end", "默契模块待命（识别发生在玩家输入时点）")


# ============================================================
# Phase 7：world.bond_event（原 gen__bond_event 后台化）
# ============================================================
WORLD_BOND_EVENT_EVENT_TYPE = _er.WORLD_BOND_EVENT_EVENT_TYPE


def _resolve_bond_npc(state, payload: dict):
    p = payload if isinstance(payload, dict) else {}
    npc_id = str(p.get("npc_id") or "").strip()
    npc_name = str(p.get("npc_name") or p.get("npc") or "").strip()
    ent = state.get_entity(npc_id) if npc_id else None
    if ent is None and npc_name:
        ent = state.find_entity_by_name(npc_name)
    return ent


def commit_world_bond_event(state, round_no: int, payload: dict) -> dict:
    """提交阶段 writer：保留 NPC 门控与 rapport.store/事件写面。"""
    p = payload if isinstance(payload, dict) else {}
    r = int(round_no or 0)
    npc = _resolve_bond_npc(state, p)
    if not isinstance(npc, dict) or npc.get("type") != "npc":
        return {"bonded": False, "applied": False,
                "error": "引用冲突：NPC 未注册，请先由 KP 叙事自然引入并由后台登记。"}
    store = state.get_data("rapport", "store", {}) or {}
    pair = store.get(npc["id"], {
        "npc_name": npc["data"]["core"].get("name", npc["id"]),
        "events": [], "level": 0})
    event = str(p.get("event_type") or "共处经历")[:16]
    note = str(p.get("note") or "")[:30]
    pair["events"].append({"round": r, "type": event, "note": note})
    pair["events"] = pair["events"][-8:]
    pair["level"] = int(pair.get("level", 0) or 0) + 1
    store[npc["id"]] = pair
    state.set_data("rapport", "store", store, source="social_rapport")
    state.append_event("社交默契", "PC", "共享事件",
                       f"与 {pair['npc_name']}：{event}")
    return {"bonded": True, "applied": True,
            "npc": pair["npc_name"], "level": pair["level"],
            "note": "共享默契事件已记录；此后提及该 NPC 时程序会识别默契时机。"}


def _route_world_bond_event(proposal, *, state=None, round_no: int = 0,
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
    if not (payload.get("npc_id") or payload.get("npc_name")):
        return {"proposed": False, "reason": "npc_missing"}
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=WORLD_BOND_EVENT_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=WORLD_BOND_EVENT_EVENT_TYPE,
        intent_id=f"bond_event:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args, writer="social_rapport", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="kp_output", authority="fact_proposal",
        event_type=WORLD_BOND_EVENT_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_bond_event(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed",
            "event_type": WORLD_BOND_EVENT_EVENT_TYPE, "payload": payload}


def _ensure_world_bond_event_registered() -> None:
    _er.register_handler(
        WORLD_BOND_EVENT_EVENT_TYPE, _route_world_bond_event,
        requires_fact_authority=True)


_ensure_world_bond_event_registered()


async def extract_bond_event(state, round_no: int, *, kp_text: str = "",
                             llm=None, bus=None, scope=None,
                             session_id: str = "") -> dict:
    """KP 输出后抽取 world.bond_event（只登记提案，提交前零写）。"""
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {"round": r, "event_type": WORLD_BOND_EVENT_EVENT_TYPE,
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
    known: list[dict] = []
    try:
        for e in state.list_entities():
            if (isinstance(e, dict) and e.get("type") == "npc"
                    and not e.get("scene_only")):
                core = ((e.get("data") or {}).get("core") or {})
                known.append({"id": e.get("id", ""),
                              "name": core.get("name", "")})
    except Exception:      # noqa: BLE001 - 只读名单失败按空，不阻断
        known = []
    source = _er.Source.kp_output(
        position="kp_narrative", round=r,
        session=str(session_id or getattr(state, "session_id", "") or ""),
        quote=kp,
        provenance={"module": "social_rapport",
                    "schema": WORLD_BOND_EVENT_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        extractor = getattr(_er, "extract" + chr(95) + "events")
        result = await extractor(
            llm, source, WORLD_BOND_EVENT_EVENT_TYPE,
            context={"narrative": kp, "kp_text": kp,
                     "known_npcs": known},
            timeout=30.0, temperature=0.0, max_tokens=512)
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
        "event_type": WORLD_BOND_EVENT_EVENT_TYPE,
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
