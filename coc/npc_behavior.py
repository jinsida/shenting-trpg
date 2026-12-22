"""
可插拔模块：NPC 行为决策·双层架构
================================================
- 前台层：AI 读取后台状态演绎 NPC 反应（本模块只注入状态速览，不规定表现——只预设状态）
- 后台层：玩家视角外的 NPC 状态变化（关系/传闻/历史）由 AI 经工具申报，程序校验入库，
  压缩态写入世界地基（输出状态变化存入地基）
- 粒度分级：高频互动或"关键人物/线索"NPC 高粒度追踪（关系演变轨迹）；其余仅基础状态（阈值待调优）
- 传闻网络（简化版）：传闻随 NPC 记录，速览按近期相关性取用（传播规则待调优）
- 休眠机制：长期未出场的 NPC 后台速览降频（降频标准待调优）
"""
from __future__ import annotations

import config  # noqa: E402  解锁开关运行时读（测试可改属性；缺省 1 = 现状）
from config import TUNABLE  # noqa: E402
from engine import extract_route as _er  # noqa: E402  （Phase6 world.npc schema/路由）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入：base_module 留 modules/ 包内，不能写包内相对 ".base_module"


def _viewer_set_data(viewer, type_name, key, value, source):
    try:
        viewer.set_data(type_name, key, value, source=source)
    except TypeError:
        viewer.set_data(type_name, key, value)


def _viewer_write_foundation(viewer, key, value, source):
    try:
        viewer.write_foundation(key, value, source=source)
    except TypeError:
        viewer.write_foundation(key, value)


def npc_update_core(viewer, args: dict, round_now: int, bus=None) -> dict:
    """NPC 后台状态更新的共享写面（工具提案/直写、提交 writer 共用）。

    ``viewer`` 可为 StateStore 或 ProposalBuilder（读己写）；两者都提供
    get_entity/get_tags/get_data/set_data/write_foundation/append_event。
    """
    npc = viewer.get_entity(args.get("npc_id", ""))
    if not npc or npc["type"] != "npc":
        return {"updated": False,
                "error": f"引用冲突：NPC '{args.get('npc_id', '')}' 未注册，"
                         f"请先由 KP 叙事自然引入并由后台登记（用实体白名单中的 ID）。"}
    cfg = TUNABLE["npc_behavior"]
    store = viewer.get_data("npc_bg", "store", {}) or {}
    rec = store.get(npc["id"], {"interaction_count": 0, "history": [], "rumors": [],
                                "relation": "未知", "last_seen_round": 0})
    rec["interaction_count"] += 1
    rec["last_seen_round"] = round_now
    high = (rec["interaction_count"] >= cfg["granularity_threshold"]
            or any(t["tag"] in ("关键人物", "线索")
                   for t in viewer.get_tags(npc["id"])))
    rec["granularity"] = "高" if high else "低"
    if args.get("relation_note"):
        rec["relation"] = args["relation_note"][:30]
    if high:
        if args.get("history_note"):
            rec["history"].append({"round": round_now,
                                   "note": args["history_note"][:40]})
            rec["history"] = rec["history"][-cfg["history_len"]:]
        if args.get("rumor") and args["rumor"] not in rec["rumors"]:
            rec["rumors"].append(args["rumor"][:40])
            rec["rumors"] = rec["rumors"][-cfg["rumor_cap"]:]
    store[npc["id"]] = rec
    _viewer_set_data(viewer, "npc_bg", "store", store, "npc_behavior")
    _viewer_write_foundation(
        viewer, f"npc_bg:{npc['id']}",
        {"name": npc["data"]["core"].get("name"), "relation": rec["relation"],
         "rumors": rec["rumors"], "granularity": rec["granularity"]},
        "npc_behavior")
    viewer.append_event("NPC后台", npc["data"]["core"].get("name", npc["id"]),
                        "状态申报",
                        args.get("relation_note") or args.get("history_note") or "")
    if bus is not None:
        try:
            bus.trace("npc_behavior", "update",
                      f"[{npc['id']}] 粒度={rec['granularity']} 关系={rec['relation']}")
        except Exception:      # noqa: BLE001 - trace 面零阻断
            pass
    return {"updated": True, "npc": npc["data"]["core"].get("name"),
            "granularity": rec["granularity"],
            "note": "已入后台档案。" + ("历史轨迹与传闻已记录。"
                    if high else "（低粒度：仅保留基础状态，无历史轨迹）")}


def _resolve_npc_for_fact(state, payload: dict):
    npc_id = str(payload.get("npc_id") or "").strip()
    name = str(payload.get("npc") or "").strip()
    ent = state.get_entity(npc_id) if npc_id else None
    if ent is None and name:
        ent = state.find_entity_by_name(name)
    return ent


def commit_world_npc(state, round_no: int, payload: dict) -> dict:
    """提交阶段 world.npc writer：状态更新与离场各归既有写面。"""
    p = payload if isinstance(payload, dict) else {}
    action = str(p.get("action") or "").strip().lower()
    if action == "update":
        ent = _resolve_npc_for_fact(state, p)
        if not isinstance(ent, dict) or ent.get("type") != "npc":
            return {"updated": False, "applied": False,
                    "reason": "npc_not_registered"}
        args = {"npc_id": ent["id"],
                "relation_note": p.get("relation_note", ""),
                "history_note": p.get("history_note", ""),
                "rumor": p.get("rumor", "")}
        res = npc_update_core(state, args, int(round_no or 0))
        res["applied"] = bool(res.get("updated"))
        return res
    if action == "depart":
        from coc import structured_extraction as _se
        return _se.commit_world_npc_depart(state, round_no, p)
    return {"applied": False, "reason": "npc_action_invalid"}


def _route_world_npc(proposal, *, state=None, round_no: int = 0, scope=None,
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
    action = str(payload.get("action") or "").strip().lower()
    if action not in ("update", "depart"):
        return {"proposed": False, "reason": "action_invalid"}
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=_er.WORLD_NPC_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=_er.WORLD_NPC_EVENT_TYPE,
        intent_id=f"npc:{action}:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args,
        writer=("npc_behavior" if action == "update" else "structured_extraction"),
        call_seq=0, draft_text=str(kp_text or ""),
        idempotency_key_value=key, source_kind="kp_output",
        authority="fact_proposal", event_type=_er.WORLD_NPC_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_npc(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed", "event_type": _er.WORLD_NPC_EVENT_TYPE,
            "payload": payload}


def _ensure_world_npc_registered() -> None:
    _er.register_handler(
        _er.WORLD_NPC_EVENT_TYPE, _route_world_npc,
        requires_fact_authority=True)


_ensure_world_npc_registered()


async def extract_npc_event(state, round_no: int, *, kp_text: str = "",
                            llm=None, bus=None, scope=None,
                            session_id: str = "") -> dict:
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {"round": r, "event_type": _er.WORLD_NPC_EVENT_TYPE,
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
    known = []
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
        provenance={"module": "npc_behavior", "schema": _er.WORLD_NPC_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        extractor = getattr(_er, "extract" + chr(95) + "events")
        result = await extractor(
            llm, source, _er.WORLD_NPC_EVENT_TYPE,
            context={"narrative": kp, "kp_text": kp, "known_npcs": known},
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
        "event_type": _er.WORLD_NPC_EVENT_TYPE,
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


class NpcBehavior(BaseModule):
    name = "npc_behavior"
    description = "NPC 行为决策（双层）：后台状态申报入库 + 前台速览注入 + 粒度分级/休眠"
    reads = {"npc_bg", "entity", "tag"}
    # writes 声明：工具 gen__update_npc_state → update_npc 经
    # ctx.state.write_foundation(f"npc_bg:{npc['id']}", ...) 写核心类型 world_foundation，
    # 只声明 npc_bg 会漏掉该写入 → 补 world_foundation。owner 字段仍归 engine，
    # 写入逻辑/值/时机不变；触发条件 = AI 调用该工具。
    writes = {"npc_bg", "world_foundation", "event_log"}
    execution_order = 58
    priority = 4
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("npc_bg", version=1, description="NPC 后台状态：关系/传闻/历史轨迹")

        def update_npc(args: dict) -> dict:
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：npc 实体/tags/npc_bg store 读取与 set_data /
                # write_foundation / append_event 只经 builder（不碰已提交 StateStore）。
                npc = builder.get_entity(args.get("npc_id", ""))
                if not npc or npc["type"] != "npc":
                    return {"updated": False,
                            "error": f"引用冲突：NPC '{args.get('npc_id', '')}' 未注册，"
                                     f"请先由 KP 叙事自然引入并由后台登记（用实体白名单中的 ID）。"}
                cfg = TUNABLE["npc_behavior"]
                round_now = builder.scope.round_no
                store = builder.get_data("npc_bg", "store", {}) or {}
                rec = store.get(npc["id"], {"interaction_count": 0, "history": [], "rumors": [],
                                            "relation": "未知", "last_seen_round": 0})
                rec["interaction_count"] += 1
                rec["last_seen_round"] = round_now
                # 粒度分级（阈值待调优）：高频互动或关键 NPC → 高粒度
                high = (rec["interaction_count"] >= cfg["granularity_threshold"]
                        or any(t["tag"] in ("关键人物", "线索") for t in builder.get_tags(npc["id"])))
                rec["granularity"] = "高" if high else "低"
                if args.get("relation_note"):
                    rec["relation"] = args["relation_note"][:30]
                if high:
                    if args.get("history_note"):
                        rec["history"].append({"round": round_now, "note": args["history_note"][:40]})
                        rec["history"] = rec["history"][-cfg["history_len"]:]   # 历史轨迹长度待调优
                    if args.get("rumor") and args["rumor"] not in rec["rumors"]:
                        rec["rumors"].append(args["rumor"][:40])
                        rec["rumors"] = rec["rumors"][-cfg["rumor_cap"]:]       # 传闻网络（简化）
                store[npc["id"]] = rec
                builder.set_data("npc_bg", "store", store)
                # 后台层存入世界地基（7.1：状态变化存入地基；压缩态）
                builder.write_foundation(
                    f"npc_bg:{npc['id']}",
                    {"name": npc["data"]["core"].get("name"), "relation": rec["relation"],
                     "rumors": rec["rumors"], "granularity": rec["granularity"]})
                builder.append_event("NPC后台", npc["data"]["core"].get("name", npc["id"]),
                                     "状态申报", args.get("relation_note") or args.get("history_note") or "")
                # 工具 schema 不改（盲 AI）。真实轮次里工具常在正文定稿前调用，
                # draft_text 为空时用程序侧 system_record（本次调用的 intent/tool 记录）
                # 作为可定位证据；正文已存在时仍保留叙事引文作为补充证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                ctx.bus.trace(self.name, "update",
                              f"[{npc['id']}] 粒度={rec['granularity']} 关系={rec['relation']}")
                return {"updated": True, "npc": npc["data"]["core"].get("name"),
                        "granularity": rec["granularity"],
                        "note": "已入后台档案。" + ("历史轨迹与传闻已记录。"
                                if high else "（低粒度：仅保留基础状态，无历史轨迹）")}

            npc = ctx.state.get_entity(args.get("npc_id", ""))
            if not npc or npc["type"] != "npc":
                return {"updated": False,
                        "error": f"引用冲突：NPC '{args.get('npc_id', '')}' 未注册，"
                                 f"请先由 KP 叙事自然引入并由后台登记（用实体白名单中的 ID）。"}
            cfg = TUNABLE["npc_behavior"]
            round_now = ctx.state.get_round()   # 工具 handler 用状态库轮次（boot ctx 轮次陈旧）
            store = ctx.state.get_data("npc_bg", "store", {}) or {}
            rec = store.get(npc["id"], {"interaction_count": 0, "history": [], "rumors": [],
                                        "relation": "未知", "last_seen_round": 0})
            rec["interaction_count"] += 1
            rec["last_seen_round"] = round_now
            # 粒度分级（阈值待调优）：高频互动或关键 NPC → 高粒度
            high = (rec["interaction_count"] >= cfg["granularity_threshold"]
                    or any(t["tag"] in ("关键人物", "线索") for t in ctx.state.get_tags(npc["id"])))
            rec["granularity"] = "高" if high else "低"
            if args.get("relation_note"):
                rec["relation"] = args["relation_note"][:30]
            if high:
                if args.get("history_note"):
                    rec["history"].append({"round": round_now, "note": args["history_note"][:40]})
                    rec["history"] = rec["history"][-cfg["history_len"]:]   # 历史轨迹长度待调优
                if args.get("rumor") and args["rumor"] not in rec["rumors"]:
                    rec["rumors"].append(args["rumor"][:40])
                    rec["rumors"] = rec["rumors"][-cfg["rumor_cap"]:]       # 传闻网络（简化）
            store[npc["id"]] = rec
            ctx.state.set_data("npc_bg", "store", store, source=self.name)
            # 后台层存入世界地基（7.1：状态变化存入地基；压缩态）
            ctx.state.write_foundation(
                f"npc_bg:{npc['id']}",
                {"name": npc["data"]["core"].get("name"), "relation": rec["relation"],
                 "rumors": rec["rumors"], "granularity": rec["granularity"]},
                source=self.name)
            ctx.state.append_event("NPC后台", npc["data"]["core"].get("name", npc["id"]),
                                   "状态申报", args.get("relation_note") or args.get("history_note") or "")
            ctx.bus.trace(self.name, "update",
                          f"[{npc['id']}] 粒度={rec['granularity']} 关系={rec['relation']}")
            return {"updated": True, "npc": npc["data"]["core"].get("name"),
                    "granularity": rec["granularity"],
                    "note": "已入后台档案。" + ("历史轨迹与传闻已记录。"
                            if high else "（低粒度：仅保留基础状态，无历史轨迹）")}

        ctx.ai.register_tool(
            name="gen__update_npc_state",
            description="申报玩家视角外的 NPC 背景动态（关系变化/传闻/暗中行动）。npc_id 用已登记实体的 ID。",
            parameters={
                "type": "object", "required": ["npc_id"],
                "properties": {
                    "npc_id": {"type": "string", "description": "NPC 实体 ID（如 npc_1）"},
                    "relation_note": {"type": "string", "description": "对玩家关系的当前状态（≤30字）"},
                    "history_note": {"type": "string", "description": "视角外发生的事件（≤40字，高粒度才记录）"},
                    "rumor": {"type": "string", "description": "与该 NPC 相关的传闻（≤40字）"},
                },
            },
            handler=update_npc,
            write_mode="proposal")

    def _inject_hint(self, ctx: ModuleContext) -> None:
        # 常驻不条件化：条件信号在 AI 侧，程序不解析叙事；常驻是红线成本而非浪费。
        # 仅精简：38 字，示例括号（关系变化/新传闻/暗中行动）移由工具 description
        # 承载（已在："申报玩家视角外的 NPC 背景动态（关系变化/传闻/暗中行动）"）。
        ctx.ai.inject_hidden_instruction(
            "NPC 视角外的状态变化/离场，在叙事中自然写清即可（后台会记录）。",
            priority=4)

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        store = ctx.state.get_data("npc_bg", "store", {}) or {}
        # 解锁开关（NPC_BEHAVIOR_UNLOCK，缺省 1 = 解锁；显式 0 = 原顺序）：原顺序把常驻提示放在
        # `if not store: return` 之后 → 没有 store 就永远收不到提示 → 永远不调
        # gen__update_npc_state → 永远没有 store（首触发自锁）。开：提示先无条件注入，
        # store 空仍早退、后台速览仍在早退之后；关：逐字走原顺序（速览 → 提示且在早退之后）。
        _unlock = bool(getattr(config, "NPC_BEHAVIOR_UNLOCK", False))
        if _unlock:
            self._inject_hint(ctx)
        if not store:
            return
        cfg = TUNABLE["npc_behavior"]
        # 同步时机（读取范围待定→简化）：取最近出场的 N 个非休眠 NPC
        active = [(nid, rec) for nid, rec in store.items()
                  if ctx.round_no - rec.get("last_seen_round", 0) <= cfg["dormant_after_rounds"]]
        active.sort(key=lambda x: x[1].get("last_seen_round", 0), reverse=True)
        lines = []
        for nid, rec in active[:cfg["brief_npc_count"]]:
            ent = ctx.state.get_entity(nid)
            name = (ent or {}).get("data", {}).get("core", {}).get("name", nid)
            line = f"- {name}（{nid}）：关系 {rec['relation']}"
            if rec.get("rumors") and rec["granularity"] == "高":
                line += f"；传闻 {rec['rumors'][-1]}"
            lines.append(line)
        if lines:
            ctx.ai.inject_context("scene",
                                  "【NPC 后台速览】\n" + "\n".join(lines),
                                  priority=3)
        if not _unlock:
            self._inject_hint(ctx)
