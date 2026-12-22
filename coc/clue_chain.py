"""
可插拔模块：线索链管理
====================================
- 网状触发：线索登记时声明前置线索（prereqs），程序校验前置必须已登记——边即触发网，
  线索网只能从已发现节点生长（AI 提议 + 程序校验）
- 反线索：分层"误导面（mislead）/暗流因子（undercurrent）"；暗流因子可成为暗流涌动的素材
  （undercurrent 模块经 clue 状态接口读取——模块间不直接调用，通信墙）
- 与标签联动：线索可关联已注册实体（引用校验走状态存储，引用冲突即拒绝——世界自洽性）
- 线索板每轮注入状态层：已确立线索 AI 可自由引用；登记上限防线索倾倒（护栏）
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402
from engine import extract_route as _er  # noqa: E402  （Phase6 world.clue schema/路由）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入：base_module 留 modules/ 包内，不能写包内相对 ".base_module"


def _viewer_set_data(viewer, type_name, key, value, source):
    try:
        viewer.set_data(type_name, key, value, source=source)
    except TypeError:
        viewer.set_data(type_name, key, value)


def clue_register_core(viewer, args: dict, round_now: int, bus=None) -> dict:
    """线索登记的共享写面（工具提案/直写、提交 writer 共用同一语义）。"""
    board = viewer.get_data("clue", "board", {}) or {}
    cfg = TUNABLE["clue_chain"]
    count_this_round = sum(1 for c in board.values()
                           if c.get("round") == round_now)
    if count_this_round >= cfg["max_clues_per_round"]:
        return {"registered": False,
                "error": f"本轮线索登记已达上限（{cfg['max_clues_per_round']}），"
                         f"请勿一次倾倒过多线索。"}
    known = {c["name"] for c in board.values()}
    missing = [p for p in (args.get("prereqs") or []) if p not in known]
    if missing:
        return {"registered": False,
                "error": f"前置线索尚未登记：{'、'.join(missing)}。"
                         f"线索网只能从已发现节点生长。",
                "known_clues": sorted(known)}
    counter_layer = args.get("counter_layer", "")
    is_counter = bool(args.get("is_counter"))
    if is_counter and counter_layer not in ("mislead", "undercurrent"):
        counter_layer = "mislead"
    linked = args.get("linked_entity", "")
    if linked and viewer.get_entity(linked) is None:
        return {"registered": False, "error": f"引用冲突：实体 {linked} 未注册。"}
    cid = f"clue_{len(board) + 1}"
    board[cid] = {
        "id": cid, "name": (args.get("name") or "")[:20],
        "content": (args.get("content") or "")[:60],
        "prereqs": list(args.get("prereqs") or []),
        "is_counter": is_counter,
        "counter_layer": counter_layer if is_counter else "",
        "linked_entity": linked, "round": round_now,
    }
    _viewer_set_data(viewer, "clue", "board", board, "clue_chain")
    viewer.append_event(
        "线索链", "线索板", "线索登记",
        args["name"] + (f"（反线索·{counter_layer}）" if is_counter else ""))
    if bus is not None:
        try:
            bus.trace("clue_chain", "register_clue",
                      f"[{cid}] {args['name']}")
        except Exception:      # noqa: BLE001 - trace 面零阻断
            pass
    note = "已入线索板。"
    if is_counter:
        note += ("反线索已标记（" + ("误导面：玩家可能先信以为真。"
                 if counter_layer == "mislead" else "暗流因子：可作暗流涌动素材。") + "）")
    return {"registered": True, "clue_id": cid, "note": note}


def commit_world_clue(state, round_no: int, payload: dict) -> dict:
    p = payload if isinstance(payload, dict) else {}
    linked = str(p.get("linked_entity") or "").strip()
    if linked and state.get_entity(linked) is None:
        ent = state.find_entity_by_name(linked)
        if isinstance(ent, dict) and ent.get("id"):
            linked = str(ent["id"])
    args = {
        "name": p.get("name", ""),
        "content": p.get("content", ""),
        "prereqs": list(p.get("prereqs") or []),
        "is_counter": bool(p.get("is_counter")),
        "counter_layer": p.get("counter_layer", ""),
        "linked_entity": linked,
    }
    res = clue_register_core(state, args, int(round_no or 0))
    res["applied"] = bool(res.get("registered"))
    return res


def _route_world_clue(proposal, *, state=None, round_no: int = 0, scope=None,
                      kp_text: str = "", bus=None, **_kwargs) -> dict:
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
    name = str(payload.get("name") or "").strip()
    if not name:
        return {"proposed": False, "reason": "name_missing"}
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=_er.WORLD_CLUE_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=_er.WORLD_CLUE_EVENT_TYPE,
        intent_id=f"clue:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args, writer="clue_chain", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="kp_output", authority="fact_proposal",
        merge_key=(r, "clue", name),
        event_type=_er.WORLD_CLUE_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_clue(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed", "event_type": _er.WORLD_CLUE_EVENT_TYPE,
            "payload": payload}


def _ensure_world_clue_registered() -> None:
    _er.register_handler(
        _er.WORLD_CLUE_EVENT_TYPE, _route_world_clue,
        requires_fact_authority=True)


_ensure_world_clue_registered()


async def extract_clue_event(state, round_no: int, *, kp_text: str = "",
                             llm=None, bus=None, scope=None,
                             session_id: str = "") -> dict:
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {"round": r, "event_type": _er.WORLD_CLUE_EVENT_TYPE,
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
        provenance={"module": "clue_chain", "schema": _er.WORLD_CLUE_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        extractor = getattr(_er, "extract" + chr(95) + "events")
        result = await extractor(
            llm, source, _er.WORLD_CLUE_EVENT_TYPE,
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
        "event_type": _er.WORLD_CLUE_EVENT_TYPE,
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
    report["route"] = routed_out[0] if len(routed_out) == 1 else {"results": routed_out}
    report["write"] = (routed_out[0].get("write") if routed_out
                       else {"proposed": False, "reason": "no_proposal"})
    return report


class ClueChain(BaseModule):
    name = "clue_chain"
    description = "线索链管理：网状触发（前置声明+程序校验）+ 反线索（误导面/暗流因子）+ 线索板"
    reads = {"clue", "entity"}
    # writes 声明：on_round_end 每轮 write_foundation("clue_board", ...) 写核心类型
    # world_foundation；不声明则每轮记一笔跨 owner 写入 → 补 world_foundation。
    # owner 仍归 engine。
    writes = {"clue", "world_foundation", "event_log"}
    execution_order = 42
    priority = 3
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("clue", version=1, description="线索板：网状触发 + 反线索分层")

        def register_clue(args: dict) -> dict:
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：线索板/实体引用只经 builder 读取，set_data/append_event 只进
                # 提案 ops（不碰已提交 StateStore）；拒绝不产提案。
                board = builder.get_data("clue", "board", {}) or {}
                cfg = TUNABLE["clue_chain"]
                round_now = builder.scope.round_no
                count_this_round = sum(1 for c in board.values() if c.get("round") == round_now)
                if count_this_round >= cfg["max_clues_per_round"]:
                    return {"registered": False,
                            "error": f"本轮线索登记已达上限（{cfg['max_clues_per_round']}），"
                                     f"请勿一次倾倒过多线索。"}
                # ---- 网状触发校验：前置线索必须已在板 ----
                known = {c["name"] for c in board.values()}
                missing = [p for p in (args.get("prereqs") or []) if p not in known]
                if missing:
                    return {"registered": False,
                            "error": f"前置线索尚未登记：{'、'.join(missing)}。线索网只能从已发现节点生长。",
                            "known_clues": sorted(known)}
                # ---- 反线索分层 ----
                counter_layer = args.get("counter_layer", "")
                is_counter = bool(args.get("is_counter"))
                if is_counter and counter_layer not in ("mislead", "undercurrent"):
                    counter_layer = "mislead"
                # ---- 实体引用校验（世界自洽性）----
                linked = args.get("linked_entity", "")
                if linked and builder.get_entity(linked) is None:
                    return {"registered": False, "error": f"引用冲突：实体 {linked} 未注册。"}
                cid = f"clue_{len(board) + 1}"
                board[cid] = {
                    "id": cid, "name": (args.get("name") or "")[:20],
                    "content": (args.get("content") or "")[:60],
                    "prereqs": list(args.get("prereqs") or []),
                    "is_counter": is_counter,
                    "counter_layer": counter_layer if is_counter else "",
                    "linked_entity": linked, "round": round_now,
                }
                builder.set_data("clue", "board", board)
                builder.append_event(
                    "线索链", "线索板", "线索登记",
                    args["name"] + (f"（反线索·{counter_layer}）" if is_counter else ""))
                # 工具 schema 不改（盲 AI）。真实轮次里工具常在正文定稿前调用，
                # draft_text 为空时用程序侧 system_record（本次调用的 intent/tool 记录）
                # 作为可定位证据；正文已存在时仍保留叙事引文作为补充证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                ctx.bus.trace(self.name, "register_clue", f"[{cid}] {args['name']}")
                note = "已入线索板。"
                if is_counter:
                    note += ("反线索已标记（" + ("误导面：玩家可能先信以为真。"
                             if counter_layer == "mislead" else "暗流因子：可作暗流涌动素材。") + "）")
                return {"registered": True, "clue_id": cid, "note": note}

            board = ctx.state.get_data("clue", "board", {}) or {}
            cfg = TUNABLE["clue_chain"]
            round_now = ctx.state.get_round()   # 工具 handler 用状态库轮次（boot ctx 轮次陈旧）
            count_this_round = sum(1 for c in board.values() if c.get("round") == round_now)
            if count_this_round >= cfg["max_clues_per_round"]:
                return {"registered": False,
                        "error": f"本轮线索登记已达上限（{cfg['max_clues_per_round']}），"
                                 f"请勿一次倾倒过多线索。"}
            # ---- 网状触发校验：前置线索必须已在板 ----
            known = {c["name"] for c in board.values()}
            missing = [p for p in (args.get("prereqs") or []) if p not in known]
            if missing:
                return {"registered": False,
                        "error": f"前置线索尚未登记：{'、'.join(missing)}。线索网只能从已发现节点生长。",
                        "known_clues": sorted(known)}
            # ---- 反线索分层 ----
            counter_layer = args.get("counter_layer", "")
            is_counter = bool(args.get("is_counter"))
            if is_counter and counter_layer not in ("mislead", "undercurrent"):
                counter_layer = "mislead"
            # ---- 实体引用校验（世界自洽性）----
            linked = args.get("linked_entity", "")
            if linked and ctx.state.get_entity(linked) is None:
                return {"registered": False, "error": f"引用冲突：实体 {linked} 未注册。"}
            cid = f"clue_{len(board) + 1}"
            board[cid] = {
                "id": cid, "name": (args.get("name") or "")[:20],
                "content": (args.get("content") or "")[:60],
                "prereqs": list(args.get("prereqs") or []),
                "is_counter": is_counter,
                "counter_layer": counter_layer if is_counter else "",
                "linked_entity": linked, "round": round_now,
            }
            ctx.state.set_data("clue", "board", board, source=self.name)
            ctx.state.append_event(
                "线索链", "线索板", "线索登记",
                args["name"] + (f"（反线索·{counter_layer}）" if is_counter else ""))
            ctx.bus.trace(self.name, "register_clue", f"[{cid}] {args['name']}")
            note = "已入线索板。"
            if is_counter:
                note += ("反线索已标记（" + ("误导面：玩家可能先信以为真。"
                         if counter_layer == "mislead" else "暗流因子：可作暗流涌动素材。") + "）")
            return {"registered": True, "clue_id": cid, "note": note}

        ctx.ai.register_tool(
            name="gen__register_clue",
            description="登记玩家刚发现/刚确立的线索。prereqs=前置线索名（必须已登记，构成线索网）；"
                        "is_counter=true 标记反线索（counter_layer: mislead=误导面 / undercurrent=暗流因子）。",
            parameters={
                "type": "object", "required": ["name"],
                "properties": {
                    "name": {"type": "string", "description": "线索名（≤20字）"},
                    "content": {"type": "string", "description": "一句话内容（≤60字）"},
                    "prereqs": {"type": "array", "items": {"type": "string"},
                                "description": "前置线索名列表（网状触发）"},
                    "is_counter": {"type": "boolean",
                                   "description": "是否反线索（误导玩家的表面线索；后续揭穿时形成反转）"},
                    "counter_layer": {"type": "string", "enum": ["mislead", "undercurrent"]},
                    "linked_entity": {"type": "string", "description": "关联实体 ID（可选）"},
                },
            },
            handler=register_clue,
            write_mode="proposal")

    @staticmethod
    def _hook_proposal(ctx: ModuleContext):
        """当前 on_round_end 钩子绑定的提案 builder（无作用域 → None）。"""
        return ctx.ai.current_proposal_builder()

    def _foundation_via_builder(self, builder, round_no: int) -> tuple[int, int]:
        """钩子提案态：线索板读取与 clue_board foundation 写入只经 builder。"""
        board = builder.get_data("clue", "board", {}) or {}
        counters = [c for c in board.values() if c["is_counter"]]
        builder.write_foundation(
            "clue_board",
            {"total": len(board), "counters": len(counters), "round": round_no})
        return len(board), len(counters)

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        board = ctx.state.get_data("clue", "board", {}) or {}
        lines = []
        for c in list(board.values())[-TUNABLE["clue_chain"]["board_max_lines"]:]:
            mark = "（反线索）" if c["is_counter"] else ""
            pre = f" ← {'、'.join(c['prereqs'])}" if c["prereqs"] else ""
            lines.append(f"- {c['name']}{mark}{pre}：{c['content']}")
        board_text = "\n".join(lines) if lines else "（暂无已登记线索）"
        ctx.ai.inject_context(
            "state", f"【线索板】已确立的线索（网状结构，← 为前置）：\n{board_text}", priority=2)
        # 常驻不条件化：条件信号在 AI 侧，程序不解析叙事；常驻是红线成本而非浪费。
        # 仅精简：30 字。is_counter 说明已在工具 description（"is_counter=true 标记反线索…"），
        # "后续揭穿形成反转"动机补进参数描述；prereqs 线索网说明同在 description。
        ctx.ai.inject_hidden_instruction(
            "发现或确立新线索时，在叙事中自然写清即可（后台会记录）。",
            priority=4)

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        _hook = self._hook_proposal(ctx)
        if _hook is not None:
            # 钩子提案态：board 读取与 clue_board foundation 写入只经提案 builder；
            # 证据由 game_loop 在钩子收口时统一追加 system_record。
            total, counters_n = self._foundation_via_builder(
                _hook, _hook.scope.round_no)
            if any(tc.get("name") == "gen__register_clue" and (tc.get("result", {}) or {}).get("registered")
                   for tc in tool_calls):
                ctx.bus.trace(self.name, "round_end",
                              f"线索板共 {total} 条（反线索 {counters_n}）")
            return
        board = ctx.state.get_data("clue", "board", {}) or {}
        counters = [c for c in board.values() if c["is_counter"]]
        ctx.state.write_foundation(
            "clue_board",
            {"total": len(board), "counters": len(counters), "round": ctx.round_no},
            source=self.name)
        if any(tc.get("name") == "gen__register_clue" and (tc.get("result", {}) or {}).get("registered")
               for tc in tool_calls):
            ctx.bus.trace(self.name, "round_end", f"线索板共 {len(board)} 条（反线索 {len(counters)}）")
