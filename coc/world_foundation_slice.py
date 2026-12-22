"""
可插拔模块：世界地基切片
============================================
- 三种模式：详细提取（深挖地基）/ 完全独立（仅规则层）/ 混合（默认）
- 选择规则：玩家明确需求优先（AI 判断后用工具切换）；无明确需求 AI 自行演绎；
  开场叙事暗示模式；模式不互斥，允许局部动态切换（scope 字段承载）
- 动态查询接口：玩家触发时检索旧信息——世界地基 + PC 之外的世界记忆
  （实体/线索/NPC 后台/行为印记/内容档案协同检索）
- 写入规则：模式2（完全独立）写入地基 = 新增数据，不是污染（工具返回中说明）
"""
from __future__ import annotations

import re

from coc import entity_model  # noqa: E402  （coord/别名解析）
from config import TUNABLE  # noqa: E402
from engine import extract_route as _er  # noqa: E402  （Phase7 控制提案）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402  （跨包绝对 import：base_module 留 modules/，不走包内相对）

_MODE_NOTES = {
    "详细提取": "本场景优先从世界地基深挖取材：引用已注册实体/线索/印记与旧事，细节仅作补充。",
    "完全独立": "本场景不依赖旧地基：仅依据规则层与玩家当前输入演绎；新内容写入地基为新增数据。",
    "混合": "本场景部分参考世界地基，部分自行设计；与既有实体/线索保持一致。",
}


class WorldFoundationSlice(BaseModule):
    name = "world_foundation_slice"
    description = "世界地基切片：三模式切换（玩家需求优先，可局部动态切换）+ 动态查询接口"
    reads = {"slice", "entity", "clue", "world_foundation", "npc_bg", "imprint", "extraction", "entity_entry"}
    writes = {"slice", "event_log"}
    execution_order = 14
    priority = 3
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("slice", version=1, description="地基切片模式：详细提取/完全独立/混合")

        def set_mode(args: dict) -> dict:
            mode = args["mode"]
            scope_name = (args.get("scope") or "全局")[:20]
            note = _MODE_NOTES[mode]
            if mode == "完全独立":
                note += "写入规则：本模式下玩家的新行为写入地基是新增，不是污染。"
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：slice 当前记录与事件写入只进 builder 的 ops（不碰已提交
                # StateStore）；轮次取 builder.scope.round_no，不读 boot ctx。
                cur = {"mode": mode, "scope": scope_name,
                       "round": builder.scope.round_no}
                builder.set_data("slice", "current", cur)
                builder.append_event("地基切片", "AI", "模式切换",
                                     f"{mode}（{cur['scope']}）")
                ctx.bus.trace(self.name, "mode", f"切换为 {mode}（{cur['scope']}）")
                # 工具 schema 不改（盲 AI）。真实轮次里工具常早于正文定稿，
                # draft_text 为空时用程序侧 system_record（本次调用的 intent/tool
                # 记录）作为可定位证据；正文已存在时保留叙事引文作为补充证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                return {"mode": mode, "scope": cur["scope"], "note": note}

            cur = {"mode": mode, "scope": scope_name,
                   "round": ctx.state.get_round()}   # 工具 handler 用状态库轮次（boot ctx 陈旧）
            ctx.state.set_data("slice", "current", cur, source=self.name)
            ctx.state.append_event("地基切片", "AI", "模式切换", f"{mode}（{cur['scope']}）")
            ctx.bus.trace(self.name, "mode", f"切换为 {mode}（{cur['scope']}）")
            return {"mode": mode, "scope": cur["scope"], "note": note}

        def query(args: dict) -> dict:
            kw = (args.get("keyword") or "").strip()
            if not kw:
                return {"error": "keyword 不能为空。"}
            hits = []
            entity_hit_ids: set[str] = set()

            def _entity_hit(ent: dict) -> str:
                core = ent["data"].get("core", {})
                return (f"[实体] {core.get('name')}（{ent['id']}）："
                        f"{core.get('brief', '')[:30]}")

            # 实体检索（名称/简介/背景 + 坐标/别名）。
            # 命中实体时先按 coord、再按别名/全局解析——
            # 坐标或别名不是简介内容也要能查到（跨场景检索可查）；同一实体只出一条。
            # 解析先 identity_key 精确、再 coord
            # 候选；**多候选全列**（不硬选首个）——程序不替 AI 判断「说的是哪一个」。
            # 依据宪法「分工原则 / AI 判断权保留」：检索面只把客观命中原样交还。
            resolved = entity_model.resolve_coord(ctx.state, kw)
            if isinstance(resolved, list):
                resolved_list = [e for e in resolved if isinstance(e, dict)]
            elif isinstance(resolved, dict):
                resolved_list = [resolved]
            else:
                resolved_list = []
            for _hit in resolved_list:
                resolved_id = str(_hit.get("id") or "")
                if not resolved_id or resolved_id in entity_hit_ids:
                    continue
                ent = ctx.state.get_entity(resolved_id) or _hit
                hits.append(_entity_hit(ent))
                entity_hit_ids.add(resolved_id)
            for ent in ctx.state.list_entities(only_world=True):
                if ent["id"] in entity_hit_ids:
                    continue
                core = ent["data"].get("core", {})
                placement = entity_model.get_placement(ctx.state, ent["id"])
                alias_blob = "|".join(entity_model.list_aliases(ctx.state, ent["id"]))
                blob = (f"{core.get('name', '')}|{core.get('brief', '')}|{core.get('bg', '')}"
                        f"|{placement.get('coord', '')}|{alias_blob}")
                if kw in blob:
                    hits.append(_entity_hit(ent))
                    entity_hit_ids.add(ent["id"])
            # 线索板检索
            board = ctx.state.get_data("clue", "board", {}) or {}
            for c in board.values():
                if kw in c["name"] or kw in c["content"]:
                    hits.append(f"[线索] {c['name']}：{c['content']}")
            # NPC 后台检索（关系/传闻）
            store_bg = ctx.state.get_data("npc_bg", "store", {}) or {}
            for nid, rec in store_bg.items():
                if kw in rec.get("relation", "") or any(kw in r for r in rec.get("rumors", [])):
                    ent = ctx.state.get_entity(nid)
                    name = (ent or {}).get("data", {}).get("core", {}).get("name", nid)
                    hits.append(f"[NPC后台] {name}：关系 {rec['relation']}"
                                + (f"；{rec['rumors'][-1]}" if rec.get("rumors") else ""))
            # 行为印记检索（近 20 条）
            imprint_log = ctx.state.get_data("imprint", "log", []) or []
            for e in imprint_log[-20:]:
                if kw in e.get("action", "") or kw in e.get("target", ""):
                    hits.append(f"[印记] 第{e['round']}轮：{e['action']}")
            # 内容档案检索
            contents = ctx.state.get_data("extraction", "contents", {}) or {}
            for c in contents.values():
                if kw in c.get("content_data", "") or kw in c.get("entity_name", ""):
                    hits.append(f"[内容] [{c.get('entity_name')}·{c.get('content_type')}] {c.get('content_data')}")
            # 实体条目检索（entity_entry：事实归条目，append-only；卡不参与事实检索）
            # StateStore 无「枚举某类型全部 key」公开接口，与 entity_model.get_cards 同款，
            # 经公开只读 state.snapshot() 取 typed_data 的 entity_entry 表（查询非热路径）。
            entry_tables = ((ctx.state.snapshot().get("typed_data", {}) or {})
                            .get("entity_entry", {}) or {})
            for eid, rec in entry_tables.items():
                ent = ctx.state.get_entity(eid)
                name = ((ent or {}).get("data", {}).get("core", {}).get("name") or eid)
                for e in ((rec or {}).get("entries") or []):
                    content = str(e.get("content") or "")
                    quote = str(e.get("quote") or "")
                    if kw in content or kw in quote:
                        hits.append(f"[条目] {name}（{eid}）·{e.get('kind', '')}：{content}")
            # 世界更新检索（world_update 写 world_update:<round>，值为 {summary, cursor}）
            for key in ctx.state.list_foundation():
                if not key.startswith("world_update:"):
                    continue
                rec = ctx.state.get_data("world_foundation", key) or {}
                if not isinstance(rec, dict):
                    continue
                summary = rec.get("summary", "")
                if kw in summary:
                    hits.append(f"[地基] 世界更新·第{rec.get('cursor', '?')}轮：{summary}")
            # 沉淀标签检索（tag_settling 写 settled_tags，值为 {round, tags:{标签: 实体数}}）
            settled = ctx.state.get_data("world_foundation", "settled_tags") or {}
            if isinstance(settled, dict):
                for tag, n in (settled.get("tags") or {}).items():
                    if kw in tag:
                        hits.append(f"[地基] 标签沉底·第{settled.get('round', '?')}轮：{tag}（{n} 实体）")
            hits = hits[:TUNABLE["world_foundation_slice"]["query_max_results"]]
            return {"hits": hits, "count": len(hits),
                    "note": "检索自世界记忆（实体/线索/后台/印记/内容协同）。"
                            "无结果 = 旧档中确无此信息，可如实回应。"}

        ctx.ai.register_tool(
            name="gen__set_slice_mode",
            description="切换世界背景细节的取材方式（玩家明确需求时使用）：详细提取/完全独立/混合。运行中可局部调整。",
            parameters={
                "type": "object", "required": ["mode"],
                "properties": {
                    "mode": {"type": "string", "enum": ["详细提取", "完全独立", "混合"]},
                    "scope": {"type": "string", "description": "适用范围（如：本场景/全局限定）"},
                },
            },
            handler=set_mode,
            write_mode="proposal")

        ctx.ai.register_tool(
            name="gen__query_foundation",
            description="检索此前登记的旧信息：实体/线索/NPC背景/行为印记/内容档案。"
                        "玩家追问旧事、回忆前情时使用。",
            parameters={
                "type": "object", "required": ["keyword"],
                "properties": {"keyword": {"type": "string", "description": "检索关键词"}},
            },
            handler=query)

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        # ---- 世界近况：最近一次 world_update 摘要压成一行注入 ----
        # 依据宪法「分工原则 / AI 判断权保留」：程序只给"世界已发生到哪一步"的压缩事实，
        # 剧情怎么写仍归 AI（注入是提示，不是强制，不替 AI 判断）；
        # 依据「剃刀原理」只注最近一次、限 160 字、不重复历史 summary（多了就是提示词泥沼）；
        # 依据「有序度（不做全覆盖防御）」：过期 / 无记录 / 无 summary 一律静默跳过、不报错。
        # 只读消费 world_update 的写入（world_update_cursor + world_update:<round>），本处零写入；
        # 必须置于下方默认态早退之前——切片处于默认态时也要有世界近况。
        try:
            cursor = int(ctx.state.get_data("world_foundation", "world_update_cursor", 0) or 0)
        except (TypeError, ValueError):
            cursor = 0                       # 旧档/外部写入的非数值 cursor：当作"无记录"
        if cursor > 0 and int(ctx.round_no or 0) - cursor <= 5:
            rec = ctx.state.get_data("world_foundation", f"world_update:{cursor}")
            summary = str((rec or {}).get("summary") or "").strip() if isinstance(rec, dict) else ""
            if summary:
                ctx.ai.inject_hidden_instruction(f"【世界近况】{summary[:160]}", priority=2)
        # 默认态不注入——无记录 或 显式等于默认（混合+全局）时，
        # "混合模式部分参考地基"本就是 AI 无指令时的默认行为，提醒是零信息量成本；
        # 机制可发现性由工具列表常驻保障（gen__set_slice_mode description）。
        # 切换态（模式≠混合 或 scope 局部）每轮照注——AI 需持续知道当前取材口径。
        cur = ctx.state.get_data("slice", "current")
        if not cur or (cur.get("mode") == "混合" and (cur.get("scope") or "全局") == "全局"):
            return
        scope = "" if cur.get("scope") == "全局" else f"（范围：{cur['scope']}）"
        ctx.ai.inject_hidden_instruction(
            f"【地基切片】{cur['mode']}{scope}：{_MODE_NOTES[cur['mode']]}", priority=3)


# ============================================================
# Phase 7：control.slice_mode（原 gen__set_slice_mode 后台化）
# ============================================================
# 玩家明示的模式切换是控制提案（source=user_input / authority=proposal），
# 不是世界事实；只在提交阶段写 slice.current + 模式切换事件（与工具共用写面）。
CONTROL_SLICE_MODE_EVENT_TYPE = _er.CONTROL_SLICE_MODE_EVENT_TYPE
_SLICE_MODE_RE = re.compile(r"(详细提取|完全独立|混合)")
_SLICE_LOCAL_RE = re.compile(r"(本场景|这个场景|当前场景|局部)")


def commit_slice_mode(state, round_no: int, payload: dict) -> dict:
    """提交阶段 writer：写 slice.current 与模式切换事件（玩家控制提案）。"""
    p = payload if isinstance(payload, dict) else {}
    mode = str(p.get("mode") or "").strip()
    if mode not in _MODE_NOTES:
        return {"applied": False, "error": "模式无效"}
    scope_name = (str(p.get("scope") or "全局")[:20]) or "全局"
    note = _MODE_NOTES[mode]
    if mode == "完全独立":
        note += "写入规则：本模式下玩家的新行为写入地基是新增，不是污染。"
    cur = {"mode": mode, "scope": scope_name, "round": int(round_no or 0)}
    state.set_data("slice", "current", cur, source="world_foundation_slice")
    state.append_event("地基切片", "AI", "模式切换",
                       f"{mode}（{cur['scope']}）")
    return {"applied": True, "mode": mode, "scope": scope_name,
            "note": note}


def _route_slice_mode_control(proposal, *, state=None, round_no: int = 0,
                              scope=None, kp_text: str = "", bus=None,
                              report=None, **_kwargs) -> dict:
    if not isinstance(proposal, _er.EventProposal):
        return {"proposed": False, "reason": "not_proposal"}
    source = getattr(proposal, "source", None)
    if (str(getattr(source, "source_kind", "") or "") != "user_input"
            or str(getattr(source, "authority", "") or "") != "proposal"):
        return {"proposed": False, "reason": "authority_denied"}
    if scope is None:
        return {"proposed": False, "reason": "no_scope"}
    r = int(round_no or getattr(scope, "round_no", 0) or 0)
    payload = dict(proposal.payload) if isinstance(proposal.payload, dict) else {}
    mode = str(payload.get("mode") or "").strip()
    if mode not in _MODE_NOTES:
        return {"proposed": False, "reason": "mode_invalid"}
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=CONTROL_SLICE_MODE_EVENT_TYPE, args=args)
    _pb = _tp.ProposalBuilder(
        scope, tool=CONTROL_SLICE_MODE_EVENT_TYPE,
        intent_id=f"slice_mode:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args, writer="world_foundation_slice", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="user_input", authority="proposal",
        event_type=CONTROL_SLICE_MODE_EVENT_TYPE)
    _pb.add_system_record()
    _pb.apply_slice_mode(payload)
    prop = _pb.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed",
            "event_type": CONTROL_SLICE_MODE_EVENT_TYPE, "payload": payload}


def _ensure_slice_mode_control_registered() -> None:
    _er.register_handler(
        CONTROL_SLICE_MODE_EVENT_TYPE, _route_slice_mode_control,
        requires_fact_authority=False)


_ensure_slice_mode_control_registered()


def extract_slice_mode_event(state, round_no: int, *, player_input: str = "",
                             llm=None, bus=None, scope=None,
                             session_id: str = "") -> dict:
    """从玩家输入抽取明示的切片模式切换（user_input 控制提案，零 LLM）。

    只匹配玩家明确说出的三种模式名（详细提取/完全独立/混合）；quote 取该模式
    原词，必须逐字命中玩家输入。用户输入不产世界事实。
    """
    r = int(round_no or 0)
    text = str(player_input or "").strip()
    report = {"round": r, "event_type": CONTROL_SLICE_MODE_EVENT_TYPE,
              "triggered": False, "source": {}, "extraction": {},
              "json_ok": True, "schema_ok": True, "quote_ok": True,
              "parse_error": "", "error": "", "proposal": None,
              "route": {}, "write": {}, "llm_calls": 0, "skipped": ""}
    if state is None or r <= 0:
        report["skipped"] = "no_state_or_round"
        return report
    if not text:
        report["skipped"] = "empty_input"
        return report
    m = _SLICE_MODE_RE.search(text)
    if not m:
        report["skipped"] = "no_explicit_mode"
        return report
    mode = m.group(1)
    scope_name = "本场景" if _SLICE_LOCAL_RE.search(text) else "全局"
    source = _er.Source.user_input(
        position="player_input", round=r,
        session=str(session_id or getattr(state, "session_id", "") or ""),
        quote=text,
        provenance={"module": "world_foundation_slice",
                    "schema": CONTROL_SLICE_MODE_EVENT_TYPE,
                    "pipeline": "user_control", "round": r})
    report["source"] = source.to_dict()
    payload = {"mode": mode, "scope": scope_name, "quote": mode}
    proposal = _er.EventProposal(
        type=CONTROL_SLICE_MODE_EVENT_TYPE, payload=payload,
        quote=mode, modality="asserted", confidence=0.8, source=source)
    report["triggered"] = True
    report["proposal"] = proposal.to_dict()
    report["extraction"] = {
        "kernel": "engine.extract_route",
        "event_type": CONTROL_SLICE_MODE_EVENT_TYPE,
        "source_kind": source.source_kind, "authority": source.authority,
        "proposals": 1, "llm_calls": 0,
    }
    try:
        routed = _er.dispatch(
            proposal, state=state, round_no=r, scope=scope, kp_text="",
            bus=bus, report=report)
        report["route"] = {"ok": bool(routed.ok),
                           "event_type": str(routed.event_type or ""),
                           "reason": str(routed.reason or "")}
        report["write"] = (routed.result if isinstance(routed.result, dict)
                           else {"proposed": False, "reason": "handler_no_result"})
    except Exception as e:      # noqa: BLE001
        report["error"] = f"route_exception:{type(e).__name__}: {e}"
        report["route"] = {"ok": False, "reason": report["error"]}
        report["write"] = {"proposed": False, "reason": "route_exception"}
    return report
