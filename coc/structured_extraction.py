"""
可插拔模块：结构化提取 v2
==========================================================================
三层职责：识别、校验、分级——"不是 AI 说登记就登记"。

一、三级提取分级
  第一级 硬性提取（程序判断，无例外）：
    - 规则引擎检定成功 → 发现的线索/异常现象（轮末程序核对，漏登记则下轮硬性补登记）
    - 玩家主动拾取/交互物品 → 必须走 gen__acquire_item 统一获取路径
    - AI 在叙事中给 NPC 命名 → 后台自动登记（轮末扫描命名模式；gen__register_entity 已从 KP 菜单退役）
    - 明确的可追踪信息（地址/密码/日期）→ gen__register_content 内容记录
    - 玩家到达新地点 → 地点由后台 entity_scan 自动登记
  第二级 软性提取（AI 判断，只写临时记忆）：可疑痕迹/NPC 异常行为/对话关键信息
    → gen__note_temp；后续被引用可升级为正式提取；模组结束（轮数上限）清除
  第三级 不提取：纯氛围描写/检定失败描述/AI 即兴细节

二、来源合法性校验（防 AI 编造污染状态存储）
  合法来源：状态存储已有 / 玩家经游戏内途径引入（检定成功、内容记录、临时记忆）/ 模组预设
  不合法：AI 凭空编造 / 玩家凭空声明 → 不直接登记，写入待确认（pending）
  待确认实体：引用 >= N 次（只计 AI 叙事提及；玩家输入不计）且无冲突 → 自动升级为正式实体；
              从未被引用 → 到期清除；与已有实体冲突 → 标记冲突并经总线广播

三、内容提取：gen__register_content 把日记地址/留言/密码等结构化入库，
  内容档案每轮注入状态层（历史窗口裁剪后依然可查）；gen__query_content 供 AI 检索

四、物品获取统一路径：gen__acquire_item 前置校验
  （已拥有→幂等；**已登记 item 实体** → 先过**程序侧场景校验**：
     物品必须在当前场景（placement.scene_id 命中当前场景 id/精确名）或玩家可及来源
     （玩家/在场 NPC 持有、可及容器/父实体）；不在场景 → 拒 `item_not_in_scene`、
     零写入；已登记且在场景 → ensure_owned 入栏后转 holder（PC 随身），不造物；
    虚拟候选（card:/npc:/virtual:，无实体）不算存在证据；
    未登记时按本轮检定分流：
      · 检定成功 → 骰子授权「凭白出现」：先经 `coc.event_apply` 发
        `item_appeared`（来源=plot_check）造物，成功后仍须过场景校验再入栏；
        造物事件失败 → 拒、不半写（apply 事务整体回滚）；
      · 无检定 → 拒 `item_not_registered`、零写入、不建物。
    输入提及或输入里的获取动词不构成证据）

  剧情造物（2026-12-13 用户裁定）：骰子可授权「凭白出现」（天降线索/物品/人物），
  但不能直接跳过存在——造物与入栏是两步，造物走唯一事件写面 apply_event，
  失败即拒；程序只落「物品已出现在世界」这条客观事实，不判该不该出现。

五、通信协议：工具返回统一 {allowed, status, entity_id, reason}；
  rejected → AI 必须叙事为"未发生"；pending → 可引用但不得作为确定事实

六、弹药计数：`gen__use_ammo(item_id, rounds, quote)`
  只扣 item `core.count`；唯一写面 `coc.inventory.adjust_count`。校验全过才写：
  物品属 PC / count 非空（int）/ rounds 正整数 / quote 逐字摘自本轮叙事 /
  不超额。成功返回 remaining；任一失败回 error、一字不改。AI 不得自行报剩余发数。
"""
from __future__ import annotations

import json
import os
import re
import time

from config import TUNABLE  # noqa: E402
import config  # noqa: E402  （KP_READONLY 开关运行时读）
from coc.personality_pool import draw_seed  # noqa: E402  （性格池抽取，纯函数；同包直连）
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）
from coc import attr_gate  # noqa: E402  本轮检定登记表唯一写入方（只读消费，不改其规则）
from coc import entity_model  # noqa: E402  identity 条目写入（只调公开读写面）
from coc import entity_scan  # noqa: E402  当前场景指针只读面（场景校验同源）
from coc import item_identity  # noqa: E402  写前解析同一物品的不同称呼
from coc import item_entities  # noqa: E402  已登记 item 实体只读查找（存在门槛）
from coc import inventory  # noqa: E402  物品栏唯一读写面（只存 entity_id）
from engine import extract_route as _er  # noqa: E402  （Phase6 world.content schema/路由）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）

# ======================================================
# 意图路由门控（INTENT_ROUTER；缺省 1）
# ======================================================
# 宪法依据：开关法（缺省 1；显式 0 关态零 import/零调用/零 trace，旧路径不变）/
# 分工原则（程序只消费路由的字面 mode 标签这一客观层，不判叙事语义）/
# AI 判断权保留（只做轮末门控，不预判、不接管，路由异常照常处理）/
# 有序度（门控/trace 异常不阻断轮末）/ 剃刀原理（复用 route_intent，不新增路由逻辑）。
INTENT_ROUTER_ENV = "INTENT_ROUTER"


def intent_router_enabled() -> bool:
    """缺省 1 → 开；显式 0/其他非 1 值 → 关（关态零 import/零调用/零 trace）。"""
    return os.environ.get(INTENT_ROUTER_ENV, "1").strip() == "1"


def _intent_route_modes(route_result) -> list[str]:
    """取路由结果里的 mode 列表（modes 优先；缺失/空时回退 items[*].mode）。"""
    if not isinstance(route_result, dict):
        return []
    raw_modes = route_result.get("modes")
    modes: list[str] = []
    if isinstance(raw_modes, (list, tuple)):
        modes = [str(m) for m in raw_modes if str(m or "")]
    if modes:
        return modes
    items = route_result.get("items")
    if isinstance(items, (list, tuple)):
        for it in items:
            if isinstance(it, dict) and str(it.get("mode") or ""):
                modes.append(str(it.get("mode")))
    return modes


def _intent_route_is_meta_only(route_result) -> bool:
    """路由结果是否**仅有 meta**（纯函数；空/非 dict/混合 → False）。"""
    modes = _intent_route_modes(route_result)
    return bool(modes) and set(modes) == {"meta"}

SUCCESS_LEVELS_OK = ("大成功", "极难成功", "困难成功", "常规成功")

# 事件 detail → 等级词。
# 交棒事件尾标由 coc/dice_offer.resolve 写入（「（骰子交给玩家：玩家掷）」），
# 这里只**读**它来认领「骰点结果落在交棒轮」的那一条；不改事件写入格式。
_HANDOFF_DETAIL_MARK = "（骰子交给玩家：玩家掷）"
_TRAILING_PAREN_RE = re.compile(r"\s*[（(][^（()）]*[)）]\s*$")
_LEVEL_WORD_RE = re.compile(r"大成功|极难成功|困难成功|常规成功|大失败|失败")


def detail_level_word(detail: str) -> str:
    """从事件 detail 取等级词：先剥末尾括号段（交棒尾标等），再取等级词。

    交棒事件 detail 形如「45/60 常规成功（骰子交给玩家：玩家掷）」——
    取尾词会拿到「玩家掷）」，等级词丢失；这里按等级词表取，取不到返回空串
    （宁可不判成功，不猜）。
    """
    s = _TRAILING_PAREN_RE.sub("", str(detail or ""))
    m = _LEVEL_WORD_RE.search(s)
    return m.group(0) if m else ""


CONTENT_TYPES = ("address", "message", "clue", "name", "other")

# etype 入参归一：提示词按「人/地点/物品」教，模型常用 person；内部实体类型
# 只认 npc/item/place/unknown（state_store ENTITY_ID_PREFIX 同口径）。
# person 视作 npc（别名不新增实体类型）；其余非法值仍落 unknown（旧行为不变）。
# 归一发生在 handler 入口，后续登记/事件/trace/坐标写全部用归一后的 type。
_ETYPE_ALIASES = {"person": "npc"}
ACCEPTED_ETYPES = ("npc", "item", "place", "unknown")


def normalize_etype(value) -> str:
    """工具入参 etype → 内部实体类型。

    person → npc（提示词用 person、内部实体用 npc）；其余不在白名单的值 →
    unknown（保持旧行为：非法一律 unknown）。非字符串入参同样落 unknown，不抛异常。
    """
    raw = value if isinstance(value, str) else ""
    raw = _ETYPE_ALIASES.get(raw, raw)
    return raw if raw in ACCEPTED_ETYPES else "unknown"

# NPC 登记名尾缀头衔表。
# 剥离守卫：剩余 <2 字符不剥（「秦太太/王太太/老太太」类以头衔为称呼本体，保全不误伤）。
_NPC_TITLE_SUFFIXES = ("先生", "小姐", "女士", "太太", "夫人", "探长", "医生", "警官",
                       "警长", "老师", "教授", "神父", "牧师", "老板", "掌柜", "管家")


def match_npc_naming(text: str, naming_pattern: str) -> str:
    r"""NPC 命名句式捕获 → 返回清洗后的登记名候选（无命中返回空串）。

    命名捕获的两处清洗（已知问题：
      「名叫伍德沃德的人」捕「伍德沃德的人」、「这位是伍德沃德探长」捕「伍德沃德探长」
      → 登记名失真 → 名称审计对不上 + _count_references 子串永失配 → 重复登记风险；
      「这位是 Woodward 先生」因汉英混排空格失配 → 显式命名路径对拉丁名也漏）：
      a) 空格失配：句式与名字间允许空白（[「『\"']? → [「『\"']?\s*）；
      b) 捕获污染：捕获组后停止符断言（头衔词/标点/空白/行尾）+ 捕获后尾缀剥离
         （的-短语整体剥离 + 头衔表循环剥离，均带 ≥2 字符守卫）。
    停止符含头衔词表：保「这位是Woodward先生」（无空格+直接跟头衔）仍命中。
    纯函数、模块级：供 on_round_end 消费 + test_engine 直测。
    """
    if not text:
        return ""
    _tail = (r"[「『\"']?\s*"
             r"([\u4e00-\u9fa5]{2,6}|[A-Za-z·]{2,20})"
             r"(?=(?:" + "|".join(_NPC_TITLE_SUFFIXES) + r")|[「』」\"'，。；：！？\s]|$)")
    m = re.search(naming_pattern + _tail, text)
    if not m:
        return ""
    cand = m.group(1)
    # 的-短语整体剥离：「伍德沃德的人」→ 伍德沃德
    if "的" in cand:
        head = cand.split("的", 1)[0]
        if len(head) >= 2:
            cand = head
    # 尾缀头衔循环剥离（最长匹配由循环收敛；剩余 ≥2 字符才剥）
    changed = True
    while changed:
        changed = False
        for t in _NPC_TITLE_SUFFIXES:
            if cand.endswith(t) and len(cand) - len(t) >= 2:
                cand = cand[: -len(t)]
                changed = True
    return cand


def _viewer_set_data(viewer, type_name, key, value, source):
    try:
        viewer.set_data(type_name, key, value, source=source)
    except TypeError:
        viewer.set_data(type_name, key, value)


def register_content_core(viewer, args: dict, round_now: int, count: int,
                          max_per_round: int,
                          source: str = "structured_extraction") -> dict:
    """可追踪内容登记的共享写面（工具提案/直写、提交 writer 共用）。"""
    if count >= max_per_round:
        return {"allowed": False, "registered": False, "status": "rejected",
                "reason": f"本轮内容记录已达上限（{max_per_round}）。"}
    entity_id = (args.get("entity_id") or "").strip()
    target = viewer.get_entity(entity_id) if entity_id else None
    if target is None:
        return {"allowed": False, "registered": False, "status": "rejected",
                "reason": f"引用冲突：实体 {entity_id or '(空)'} 未注册，"
                          f"内容必须挂在已登记实体上（实体由后台自动登记，"
                          f"或用实体白名单中的 ID）。"}
    ctype = (args.get("content_type")
             if args.get("content_type") in CONTENT_TYPES else "other")
    data = args.get("content_data")
    if isinstance(data, dict):
        data_str = json.dumps(data, ensure_ascii=False)[:120]
    else:
        data_str = str(data or "")[:120]
    if not data_str.strip():
        return {"allowed": False, "registered": False, "status": "rejected",
                "reason": "content_data 不能为空。"}
    contents = viewer.get_data("extraction", "contents", {}) or {}
    cont_id = f"cont_{len(contents) + 1}"
    contents[cont_id] = {
        "content_id": cont_id, "entity_id": entity_id,
        "entity_name": target["data"]["core"].get("name", entity_id),
        "content_type": ctype, "content_data": data_str,
        "discovered_round": round_now, "status": "active",
    }
    _viewer_set_data(viewer, "extraction", "contents", contents, source)
    viewer.append_event("内容提取", target["data"]["core"].get("name", entity_id),
                        ctype, data_str[:40])
    return {"allowed": True, "registered": True, "status": "registered",
            "content_id": cont_id,
            "note": "内容已入档案（历史轮次被裁剪后依然可查、可引用）。"}


def resolve_npc_entity(viewer, args: dict):
    """按 npc_id 优先、name 兜底解析 NPC（viewer=state/builder 通用）。"""
    npc_id = str(args.get("npc_id") or "").strip()
    nm = str(args.get("name") or "").strip()
    ent = viewer.get_entity(npc_id) if npc_id else None
    if ent is None and nm:
        ent = viewer.find_entity_by_name(nm)
    return ent


def _write_npc_location(viewer, npc_id: str, status: str, place: str = "",
                        round_now: int = 0,
                        source: str = "structured_extraction") -> None:
    """npc_location 唯一写面（state/builder 通用；present/nearby/unknown）。"""
    locs = viewer.get_data("npc_location", "locations", {}) or {}
    rec = locs.get(npc_id) or {}
    rec.update({"npc_id": npc_id, "status": status,
                "last_known_place": place or rec.get("last_known_place", ""),
                "last_updated_round": round_now})
    locs[npc_id] = rec
    _viewer_set_data(viewer, "npc_location", "locations", locs, source)


def commit_world_npc_depart(state, round_no: int, payload: dict) -> dict:
    """提交阶段 world.npc depart writer：复用离场写面（位置账本 + 事件）。"""
    p = payload if isinstance(payload, dict) else {}
    ent = resolve_npc_entity(state, {
        "npc_id": p.get("npc_id"), "name": p.get("npc")})
    if not isinstance(ent, dict) or ent.get("type") != "npc" \
            or ent.get("scene_only"):
        return {"allowed": False, "applied": False,
                "reason": "npc_not_registered"}
    r = int(round_no or 0)
    cap = int(TUNABLE["npc_location"].get("max_depart_per_round", 2) or 2)
    used = 0
    try:
        for ev in (state.get_events(limit=200) or []):
            if (int(ev.get("round", -1) or 0) == r
                    and str(ev.get("actor") or "") == "NPC 位置"
                    and str(ev.get("action") or "") == "位置变化"):
                used += 1
    except Exception:      # noqa: BLE001 - 只读防呆
        used = 0
    if used >= cap:
        return {"allowed": False, "applied": False,
                "reason": "depart_limit"}
    to = p.get("to") if p.get("to") in ("nearby", "unknown") else "nearby"
    reason = str(p.get("reason") or "")[:60]
    place = str(p.get("place") or "")[:40]
    npc_name = ent["data"]["core"].get("name", ent["id"])
    _write_npc_location(state, ent["id"], to, place=place, round_now=r,
                        source="structured_extraction")
    state.append_event("NPC 位置", npc_name, "位置变化",
                       f"→ {to}" + (f"（{reason}）" if reason else ""))
    return {"allowed": True, "applied": True, "npc_id": ent["id"],
            "name": npc_name, "status": to,
            "note": "已记录离场（最后已知位置，默认一直在的账本语义）。"}


def commit_world_content(state, round_no: int, payload: dict) -> dict:
    p = payload if isinstance(payload, dict) else {}
    entity_id = str(p.get("entity_id") or "").strip()
    if not entity_id:
        name = str(p.get("entity") or "").strip()
        if name:
            ent = state.get_entity(name) or state.find_entity_by_name(name)
            if isinstance(ent, dict):
                entity_id = str(ent.get("id") or "")
    r = int(round_no or 0)
    contents = state.get_data("extraction", "contents", {}) or {}
    count = sum(1 for c in contents.values()
                if int((c or {}).get("discovered_round", -1) or 0) == r)
    args = {"entity_id": entity_id,
            "content_type": p.get("content_type"),
            "content_data": p.get("content_data")}
    res = register_content_core(
        state, args, r, count,
        int(TUNABLE["structured_extraction"]["max_contents_per_round"]))
    res["applied"] = bool(res.get("registered"))
    return res


def _route_world_content(proposal, *, state=None, round_no: int = 0, scope=None,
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
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=_er.WORLD_CONTENT_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=_er.WORLD_CONTENT_EVENT_TYPE,
        intent_id=f"content:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args, writer="structured_extraction", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="kp_output", authority="fact_proposal",
        event_type=_er.WORLD_CONTENT_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_content(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed", "event_type": _er.WORLD_CONTENT_EVENT_TYPE,
            "payload": payload}


def _ensure_world_content_registered() -> None:
    _er.register_handler(
        _er.WORLD_CONTENT_EVENT_TYPE, _route_world_content,
        requires_fact_authority=True)


_ensure_world_content_registered()


async def extract_content_event(state, round_no: int, *, kp_text: str = "",
                                llm=None, bus=None, scope=None,
                                session_id: str = "") -> dict:
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {"round": r, "event_type": _er.WORLD_CONTENT_EVENT_TYPE,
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
        provenance={"module": "structured_extraction",
                    "schema": _er.WORLD_CONTENT_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        result = await _er.extract_events(
            llm, source, _er.WORLD_CONTENT_EVENT_TYPE,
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
        "event_type": _er.WORLD_CONTENT_EVENT_TYPE,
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


# ============================================================
# Phase 7：world.note_temp / world.ammo（后台化；提交阶段走既有写面）
# ============================================================
WORLD_NOTE_TEMP_EVENT_TYPE = _er.WORLD_NOTE_TEMP_EVENT_TYPE
WORLD_AMMO_EVENT_TYPE = _er.WORLD_AMMO_EVENT_TYPE


def commit_world_note_temp(state, round_no: int, payload: dict) -> dict:
    """提交阶段 world.note_temp writer：保留 temp/temp_counter 唯一写面。"""
    p = payload if isinstance(payload, dict) else {}
    text = str(p.get("text") or "").strip()[:60]
    if not text:
        return {"allowed": False, "status": "rejected", "applied": False,
                "reason": "内容不能为空。"}
    r = int(round_no or 0)
    kind = str(p.get("kind") or "观察")
    temp = state.get_data("extraction", "temp", []) or []
    n = int(state.get_data("extraction", "temp_counter", 0) or 0) + 1
    state.set_data("extraction", "temp_counter", n,
                   source="structured_extraction")
    temp.append({"id": f"note_{n}", "round": r, "kind": kind,
                 "text": text, "refs": 0})
    state.set_data("extraction", "temp", temp,
                   source="structured_extraction")
    return {"allowed": True, "status": "registered", "applied": True,
            "note_id": f"note_{n}",
            "note": "已写入临时记忆（仅当前模组有效，到期清除；被引用后可升级为正式提取）。"}


def _route_world_note_temp(proposal, *, state=None, round_no: int = 0,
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
    if not str(payload.get("text") or "").strip():
        return {"proposed": False, "reason": "text_missing"}
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=WORLD_NOTE_TEMP_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=WORLD_NOTE_TEMP_EVENT_TYPE,
        intent_id=f"note_temp:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args, writer="structured_extraction", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="kp_output", authority="fact_proposal",
        event_type=WORLD_NOTE_TEMP_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_note_temp(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed",
            "event_type": WORLD_NOTE_TEMP_EVENT_TYPE, "payload": payload}


def _ensure_world_note_temp_registered() -> None:
    _er.register_handler(
        WORLD_NOTE_TEMP_EVENT_TYPE, _route_world_note_temp,
        requires_fact_authority=True)


_ensure_world_note_temp_registered()


def _find_owned_ammo_item(viewer, pc, payload: dict):
    """在 PC 随身物品里按 id（优先）或精确名称定位可计数物品。"""
    p = payload if isinstance(payload, dict) else {}
    item_id = str(p.get("item_id") or "").strip()
    item_name = str(p.get("item_name") or p.get("name") or "").strip()
    if item_id:
        ent = viewer.get_entity(item_id)
        if (isinstance(ent, dict) and ent.get("type") == "item"
                and inventory.owns(pc, str(ent.get("id") or item_id))):
            return ent
    if item_name:
        for eid in inventory.ids(pc):
            ent = viewer.get_entity(eid)
            if not isinstance(ent, dict):
                continue
            core = ((ent.get("data") or {}).get("core") or {})
            if (str(core.get("name") or "") == item_name
                    or str(ent.get("id") or "") == item_name):
                return ent
    return None


def commit_world_ammo(state, round_no: int, payload: dict) -> dict:
    """提交阶段 world.ammo writer：复用 inventory.adjust_count 唯一计数写面。"""
    p = payload if isinstance(payload, dict) else {}
    pc = next((e for e in state.list_entities() if e["type"] == "pc"), None)
    if pc is None:
        return {"allowed": False, "status": "rejected", "applied": False,
                "error": "无玩家角色。"}
    ent = _find_owned_ammo_item(state, pc, p)
    if not isinstance(ent, dict) or ent.get("type") != "item":
        return {"allowed": False, "status": "rejected", "applied": False,
                "error": f"没有找到物品「{p.get('item_id') or p.get('item_name') or '(空)'}」；"
                         f"item_id 需用物品实体 ID（如 item_12）。"}
    item_id = str(ent.get("id") or "")
    if not inventory.owns(pc, item_id):
        return {"allowed": False, "status": "rejected", "applied": False,
                "error": "这件物品不在玩家随身物品里。"}
    core = ((ent.get("data") or {}).get("core") or {})
    cur = core.get("count")
    if isinstance(cur, bool) or not isinstance(cur, int):
        return {"allowed": False, "status": "rejected", "applied": False,
                "error": "这件物品没有可计数的弹药；只做定性描述即可。"}
    rounds = p.get("rounds")
    if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds <= 0:
        return {"allowed": False, "status": "rejected", "applied": False,
                "error": "rounds 必须是正整数（这一次用掉几发）。"}
    if rounds > cur:
        return {"allowed": False, "status": "rejected", "applied": False,
                "error": f"弹药不足：当前只有 {cur} 发。"}
    try:
        remaining = inventory.adjust_count(
            state, pc, item_id, -rounds,
            source="structured_extraction")
    except Exception as exc:      # noqa: BLE001 - 写入面拒绝 = 不改
        return {"allowed": False, "status": "rejected", "applied": False,
                "error": f"弹药计数未更新：{type(exc).__name__}: {str(exc)[:80]}"}
    item_name = str(core.get("name") or item_id)
    try:
        state.append_event(
            "弹药消耗", pc["data"]["core"].get("name", "PC"),
            "消耗弹药", f"{item_name} -{rounds} → 剩 {remaining}")
    except Exception:      # noqa: BLE001 - 旁路留痕失败不影响已落库计数
        pass
    return {"allowed": True, "status": "used", "applied": True,
            "item_id": item_id, "item_name": item_name,
            "rounds": rounds, "remaining": remaining}


def _route_world_ammo(proposal, *, state=None, round_no: int = 0,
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
    if not (payload.get("item_id") or payload.get("item_name")):
        return {"proposed": False, "reason": "item_missing"}
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=WORLD_AMMO_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=WORLD_AMMO_EVENT_TYPE,
        intent_id=f"ammo:{r}:{len(getattr(scope, 'proposals', ()) or ())}",
        args=args, writer="structured_extraction", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="kp_output", authority="fact_proposal",
        event_type=WORLD_AMMO_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_ammo(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed",
            "event_type": WORLD_AMMO_EVENT_TYPE, "payload": payload}


def _ensure_world_ammo_registered() -> None:
    _er.register_handler(
        WORLD_AMMO_EVENT_TYPE, _route_world_ammo,
        requires_fact_authority=True)


_ensure_world_ammo_registered()


async def extract_note_temp_event(state, round_no: int, *, kp_text: str = "",
                                  llm=None, bus=None, scope=None,
                                  session_id: str = "") -> dict:
    """KP 输出后抽取 world.note_temp（只登记提案，提交前零写）。"""
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {"round": r, "event_type": WORLD_NOTE_TEMP_EVENT_TYPE,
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
        provenance={"module": "structured_extraction",
                    "schema": WORLD_NOTE_TEMP_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        result = await _er.extract_events(
            llm, source, WORLD_NOTE_TEMP_EVENT_TYPE,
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
        "event_type": WORLD_NOTE_TEMP_EVENT_TYPE,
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


async def extract_ammo_event(state, round_no: int, *, kp_text: str = "",
                             llm=None, bus=None, scope=None,
                             session_id: str = "") -> dict:
    """KP 输出后抽取 world.ammo（只登记提案，提交前零写）。"""
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {"round": r, "event_type": WORLD_AMMO_EVENT_TYPE,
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
        pc = next((e for e in state.list_entities()
                   if isinstance(e, dict) and e.get("type") == "pc"), None)
        for eid in (inventory.ids(pc) if pc is not None else []):
            ent = state.get_entity(eid)
            if not isinstance(ent, dict):
                continue
            core = ((ent.get("data") or {}).get("core") or {})
            count = core.get("count")
            if isinstance(count, int) and not isinstance(count, bool):
                known.append({"id": eid,
                              "name": str(core.get("name") or eid),
                              "count": count})
    except Exception:      # noqa: BLE001 - 只读名单失败按空，不阻断
        known = []
    source = _er.Source.kp_output(
        position="kp_narrative", round=r,
        session=str(session_id or getattr(state, "session_id", "") or ""),
        quote=kp,
        provenance={"module": "structured_extraction",
                    "schema": WORLD_AMMO_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        result = await _er.extract_events(
            llm, source, WORLD_AMMO_EVENT_TYPE,
            context={"narrative": kp, "kp_text": kp,
                     "known_items": known},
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
        "event_type": WORLD_AMMO_EVENT_TYPE,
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


class StructuredExtraction(BaseModule):
    name = "structured_extraction"
    description = ("结构化提取 v2：三级提取分级 + 来源合法性校验（待确认/升级/冲突）"
                   "+ 内容记录 + 物品统一获取路径")
    reads = {"entity", "extraction", "tag", "event_log", "npc_location",
             "clock", "entity_entry", "world_foundation"}
    # owner 声明：本轮经 gen__register_entity 成功登记且非 scene_only 的实体经
    # ctx.state.write_foundation(...) 写核心类型 world_foundation；既有声明
    # entity / tag 保留（实际经 create_entity / add_tag 写入，不在 set_data
    # 审计口径内，故扫描「未观察到」也不删）。声明只改审计归属口径（owner
    # 字段仍 engine、写入逻辑/值/时机不变）。register_entity 成功后经
    # coc.entity_model 追加一条 identity 条目，落扩展类型 entity_entry——
    # 同样在此声明（owner 审计口径；不改实体/标签/事件写入语义，也不改任何
    # 工具返回）。
    writes = {"entity", "extraction", "tag", "npc_location", "world_foundation",
              "entity_entry", "event_log", "event_apply"}
    execution_order = 50
    priority = 4
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._count_this_round = 0      # 本轮正式+待确认登记数（防实体爆炸）
        self._departs_this_round = 0    # 本轮 NPC 离场标记数（防 depart 刷写）
        self._contents_this_round = 0
        self._player_input = ""         # 本轮玩家输入（工具 handler 校验来源用）
        self._names_this_round: list[str] = []  # 本轮新登记/待确认的实体名（轮末名称一致性审计用）
        self._round_route = None        # 本轮意图路由结果（仅内存，不写 state；轮末消费）

    # ======================================================
    # 工具注册（AI 只能调用注册过的工具——通信墙）
    # ======================================================
    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("extraction", version=1,
                                description="提取档案：待确认实体/临时记忆/内容记录")
        # NPC 位置字段（独立扩展类型，不进 CORE_STATE_TYPES 冻结表——config L74 规则）
        ctx.state.register_type("npc_location", version=1,
                                description="NPC 位置字段：最后已知位置账本（present/nearby/unknown，默认一直在）")
        # 实体条目/卡两个扩展类型随模块
        # 装配注册（ensure_types 幂等；不在本模块读写卡，卡接口供后台/未来 UI）。
        entity_model.ensure_types(ctx.state)

        # ---- 实体登记（带来源合法性校验）----
        def register_entity(args: dict) -> dict:
            # 提案态（开关 1 + 作用域 open + 声明 proposal）：写只经 builder 进提案 ops；
            # 无 builder（开关 0 / 无作用域 / 旧假 AI 无该访问口）→ 旧直接路径逐字保留。
            builder = (ctx.ai.current_proposal_builder()
                       if hasattr(ctx.ai, "current_proposal_builder") else None)
            cfg = TUNABLE["structured_extraction"]
            name = (args.get("name") or "").strip()[:20]
            if not name:
                return {"allowed": False, "registered": False, "status": "rejected",
                        "reason": "实体名不能为空。"}
            if self._count_this_round >= cfg["max_entities_per_round"]:
                return {"allowed": False, "registered": False, "status": "rejected",
                        "reason": f"本轮提取已达上限（{cfg['max_entities_per_round']}）。"}
            etype = normalize_etype(args.get("etype"))
            scope = args.get("scope", "world")

            # ---- 来源合法性校验 ----
            existing = (builder.find_entity_by_name(name) if builder is not None
                        else ctx.state.find_entity_by_name(name))
            # find_entity_by_name 只查核心名；未命中时走 entity_model.resolve_mention
            # 的统一只读解析口。仅 matched_by=name/alias 且归一后 matched 与归一后
            # 入参名完全相等的精确命中 → 视为已有实体（confirmed_existing，不新建、
            # 不重复写 identity）；子串/非精确/未命中/解析异常 → 原路径 pending/legal，
            # 不猜、不自动转正。
            # 依据：分工原则（归一是程序客观层，指代判断仍归 AI）/ AI 判断权保留
            # （不做近义归并、不接管）/ 剃刀（复用 resolve_mention 与既有确认路径）/
            # 开关法（只读解析，不新增开关）/ 有序度（解析异常按未命中降级）。
            if existing is None:
                try:
                    hit = entity_model.resolve_mention(ctx.state, name)
                    norm_name = entity_model._normalize_mention_text(name)
                    matched = entity_model._normalize_mention_text(
                        (hit or {}).get("matched") if isinstance(hit, dict) else "")
                    exact = (isinstance(hit, dict)
                             and str(hit.get("matched_by") or "") in ("name", "alias")
                             and bool(norm_name) and matched == norm_name)
                    if exact:
                        ent = ctx.state.get_entity(str(hit.get("entity_id") or ""))
                        if isinstance(ent, dict):
                            existing = ent
                except Exception:      # noqa: BLE001 - 只读防呆：解析失败按未命中
                    existing = None
            if existing is not None:
                self._count_this_round += 1
                # 同名确认=重新出现 → 与正式登记/转正共用同一出现事件：
                # 一次 _record_appearance 在同一 StateStore 事务里写 placement + npc_location。
                if existing["type"] == "npc" and not existing.get("scene_only"):
                    if builder is not None:
                        self._record_appearance(ctx, existing["id"], builder=builder)
                    else:
                        self._record_appearance(ctx, existing["id"])
                ctx.bus.trace(self.name, "confirm", f"[{existing['id']}] {name} 已存在，确认为同一实体")
                # 同名确认只在旧实体尚无 identity 条目时补写（幂等，不重复追加）
                if builder is not None:
                    self._write_identity_entry(
                        ctx, existing["id"], name, existing["type"],
                        str(((existing.get("data") or {}).get("core") or {}).get("brief") or ""),
                        builder=builder)
                else:
                    self._write_identity_entry(
                        ctx, existing["id"], name, existing["type"],
                        str(((existing.get("data") or {}).get("core") or {}).get("brief") or ""))
                if builder is not None:
                    if builder.draft_text:
                        builder.add_evidence(builder.draft_text)
                    builder.add_system_record()
                return {"allowed": True, "registered": True, "status": "confirmed_existing",
                        "entity_id": existing["id"],
                        "note": "同名实体已存在于状态存储，本次视为确认引用（未重复登记）。"}
            if builder is not None:
                verdict, reason = self._validate_source(ctx, name, builder=builder)
            else:
                verdict, reason = self._validate_source(ctx, name)
            if verdict == "pending":
                if builder is not None:
                    temp_id = self._mark_pending(ctx, name, etype,
                                                 (args.get("brief") or "")[:40],
                                                 builder=builder)
                else:
                    temp_id = self._mark_pending(ctx, name, etype,
                                                 (args.get("brief") or "")[:40])
                self._names_this_round.append(name)
                ctx.bus.trace(self.name, "pending", f"[{temp_id}] {name}（{reason}）")
                if builder is not None:
                    if builder.draft_text:
                        builder.add_evidence(builder.draft_text)
                    builder.add_system_record()
                return {"allowed": True, "registered": False, "status": "pending",
                        "entity_id": temp_id, "reason": reason,
                        "note": "已写入待确认名单：你可以继续提及该名称，但在转正前不得作为确定事实"
                                "（不进入实体白名单、不写入世界地基）；被多次引用后将自动转正。"
                                "请在叙事中自然使用该登记名（融入行文即可）。"}
            # ---- 合法来源 → 正式登记 ----
            core = {"name": name, "brief": (args.get("brief") or "")[:40]}
            # 直登 NPC 同抽（转正/直登双挂点，「已登记不重抽」由唯一写点保证）
            _data: dict = {"core": core}
            if etype == "npc" and scope == "world":
                _round = (builder.scope.round_no if builder is not None
                          else ctx.state.get_round())
                _data["personality_seed"] = draw_seed(_round)
            if builder is not None:
                ent_id = builder.create_entity(
                    etype, _data, scene_only=(scope == "scene"))
            else:
                ent_id = ctx.state.create_entity(
                    etype, _data, scene_only=(scope == "scene"), source=self.name)
            importance = args.get("importance", "")
            if importance:
                if builder is not None:
                    builder.add_tag(ent_id, importance)
                else:
                    ctx.state.add_tag(ent_id, importance, source=self.name)  # source 字段预留
            if scope == "scene":
                if builder is not None:
                    builder.add_tag(ent_id, "场外氛围")
                else:
                    ctx.state.add_tag(ent_id, "场外氛围", source=self.name)
            if etype == "unknown":
                if builder is not None:
                    builder.add_tag(ent_id, "未知实体")
                else:
                    ctx.state.add_tag(ent_id, "未知实体", source=self.name)
            self._count_this_round += 1
            self._names_this_round.append(name)
            if builder is not None:
                builder.append_event("结构化提取", name, "实体登记",
                                     f"{etype}/{scope}（{reason}）")
            else:
                ctx.state.append_event("结构化提取", name, "实体登记",
                                       f"{etype}/{scope}（{reason}）")
            # 正式登记成功后写 identity 条目
            # （事实归 entries；register_entity 返回值/叙事面零变化）
            if builder is not None:
                self._write_identity_entry(ctx, ent_id, name, etype,
                                           str(core.get("brief") or ""), builder=builder)
            else:
                self._write_identity_entry(ctx, ent_id, name, etype,
                                           str(core.get("brief") or ""))
            ctx.bus.trace(self.name, "register_entity", f"[{ent_id}] {name}（{etype}/{scope}）")
            # 正式登记（有来源依据）→ 统一出现事件：
            # 一次 _record_appearance 在同一 StateStore 事务里写 placement + npc_location。
            # scope=scene（场外氛围）不进 only_world 白名单，也不进位置账本。
            if etype == "npc" and scope == "world":
                if builder is not None:
                    self._record_appearance(ctx, ent_id, builder=builder)
                else:
                    self._record_appearance(ctx, ent_id)
            # 只落「登记这一刻物品在当前场景」这条客观事实，坐标经唯一写面
            # set_placement；无当前场景不写假 placement（保持未放置）。场景口径与
            # acquire_item / event_apply 同源（scene.active → clock.now.place），
            # 避免登记后 acquire 仍因场景不匹配拒 item_not_in_scene。
            # 依据：分工原则（程序只判客观所在，不判叙事）/ AI 判断权保留（之后
            # 归属与移动仍归 AI）/ 剃刀（复用 _event_scene_id 与唯一写面）/
            # 开关法（读不到场景按未放置降级，不新增开关）；item 不写 npc_location。
            if etype == "item" and scope == "world":
                _item_viewer = builder if builder is not None else ctx.state
                _item_scene = _event_scene_id(_item_viewer)
                if _item_scene:
                    try:
                        if builder is not None:
                            builder.set_placement(ent_id, scene_id=_item_scene)
                        else:
                            entity_model.set_placement(ctx.state, ent_id,
                                                       scene_id=_item_scene)
                    except Exception as exc:    # noqa: BLE001 - 坐标写失败不阻断登记
                        ctx.bus.trace(
                            self.name, "item_placement",
                            f"[{ent_id}] 场景坐标写入失败：{type(exc).__name__}: "
                            f"{str(exc)[:60]}（保持未放置）")
            if builder is not None:
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
            return {"allowed": True, "registered": True, "status": "registered",
                    "entity_id": ent_id,
                    "note": ("已登记。后续叙事提及请自然使用登记名（融入行文即可）。"
                             if scope == "world" else
                             "已登记为场外氛围信息，不影响世界状态；提及可自然使用该名称。")}

        # ---- 内容记录 ----
        def register_content(args: dict) -> dict:
            cfg = TUNABLE["structured_extraction"]
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：实体引用 / extraction contents 只经 builder 读取，set_data /
                # append_event 只进提案 ops（不碰已提交 StateStore）；拒绝不产提案。
                round_now = builder.scope.round_no
                if self._contents_this_round >= cfg["max_contents_per_round"]:
                    return {"allowed": False, "registered": False, "status": "rejected",
                            "reason": f"本轮内容记录已达上限（{cfg['max_contents_per_round']}）。"}
                entity_id = (args.get("entity_id") or "").strip()
                target = builder.get_entity(entity_id) if entity_id else None
                if target is None:
                    return {"allowed": False, "registered": False, "status": "rejected",
                            "reason": f"引用冲突：实体 {entity_id or '(空)'} 未注册，"
                                      f"内容必须挂在已登记实体上（实体由后台自动登记，或用实体白名单中的 ID）。"}
                ctype = args.get("content_type") if args.get("content_type") in CONTENT_TYPES else "other"
                data = args.get("content_data")
                if isinstance(data, dict):
                    data_str = json.dumps(data, ensure_ascii=False)[:120]
                else:
                    data_str = str(data or "")[:120]
                if not data_str.strip():
                    return {"allowed": False, "registered": False, "status": "rejected",
                            "reason": "content_data 不能为空。"}
                contents = builder.get_data("extraction", "contents", {}) or {}
                cont_id = f"cont_{len(contents) + 1}"
                contents[cont_id] = {
                    "content_id": cont_id, "entity_id": entity_id,
                    "entity_name": target["data"]["core"].get("name", entity_id),
                    "content_type": ctype, "content_data": data_str,
                    "discovered_round": round_now, "status": "active",
                }
                builder.set_data("extraction", "contents", contents)
                self._contents_this_round += 1
                builder.append_event("内容提取", target["data"]["core"].get("name", entity_id),
                                     ctype, data_str[:40])
                # 工具 schema 不改（盲 AI）。真实轮次里工具常早于正文定稿，
                # draft_text 为空时用程序侧 system_record（本次调用的 intent/tool 记录）
                # 作为可定位证据；正文已存在时仍保留叙事引文作为补充证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                ctx.bus.trace(self.name, "register_content", f"[{cont_id}] {ctype} → {entity_id}")
                return {"allowed": True, "registered": True, "status": "registered",
                        "content_id": cont_id,
                        "note": "内容已入档案（历史轮次被裁剪后依然可查、可引用）。"}

            round_now = ctx.state.get_round()   # 工具 handler 用状态库轮次（boot ctx 轮次陈旧）
            if self._contents_this_round >= cfg["max_contents_per_round"]:
                return {"allowed": False, "registered": False, "status": "rejected",
                        "reason": f"本轮内容记录已达上限（{cfg['max_contents_per_round']}）。"}
            entity_id = (args.get("entity_id") or "").strip()
            target = ctx.state.get_entity(entity_id) if entity_id else None
            if target is None:
                return {"allowed": False, "registered": False, "status": "rejected",
                        "reason": f"引用冲突：实体 {entity_id or '(空)'} 未注册，"
                                  f"内容必须挂在已登记实体上（实体由后台自动登记，或用实体白名单中的 ID）。"}
            ctype = args.get("content_type") if args.get("content_type") in CONTENT_TYPES else "other"
            data = args.get("content_data")
            if isinstance(data, dict):
                data_str = json.dumps(data, ensure_ascii=False)[:120]
            else:
                data_str = str(data or "")[:120]
            if not data_str.strip():
                return {"allowed": False, "registered": False, "status": "rejected",
                        "reason": "content_data 不能为空。"}
            contents = ctx.state.get_data("extraction", "contents", {}) or {}
            cont_id = f"cont_{len(contents) + 1}"
            contents[cont_id] = {
                "content_id": cont_id, "entity_id": entity_id,
                "entity_name": target["data"]["core"].get("name", entity_id),
                "content_type": ctype, "content_data": data_str,
                "discovered_round": round_now, "status": "active",
            }
            ctx.state.set_data("extraction", "contents", contents, source=self.name)
            self._contents_this_round += 1
            ctx.state.append_event("内容提取", target["data"]["core"].get("name", entity_id),
                                   ctype, data_str[:40])
            ctx.bus.trace(self.name, "register_content", f"[{cont_id}] {ctype} → {entity_id}")
            return {"allowed": True, "registered": True, "status": "registered",
                    "content_id": cont_id,
                    "note": "内容已入档案（历史轮次被裁剪后依然可查、可引用）。"}

        # ---- 物品获取统一路径 ----
        # 存在前提（2026-12-13 用户裁定）：世界里先有 item 实体，玩家才能获得。
        # 已拥有 → 幂等；称呼归一命中虚拟候选（card:/npc:/virtual:，无 item 实体）
        # → 不算存在证据；已登记 → ensure_owned 只加归属（同名实体复用，created 恒 False）；
        # 未登记 → 见 _plot_create_item：本轮检定成功才可造物，无检定拒、零写入。
        def _registered_item(name: str, identity, viewer=None) -> tuple:
            """解析「世界里已存在的这件物品」→ `(entity_id, canonical_name)`；未登记 → `("", "")`。

            先取 item_identity 的解析结果（同名/别名/显著中心词 → 既有 item 实体；
            `card:` / `npc:` / `virtual:` 虚拟候选不算物品实体）；解析不中（或开关关闭）
            再按 `core.name` 精确查 `item_entities.find_item_entity`——与 apply
            `acquire_item` / `trunk__add_possession` 的登记门槛同源（同一物理事实，
            两种入口同口径）。只读：不建实体、不写物品栏、不改 state。
            提案态（viewer=builder）：读取走 builder 读己写视图。
            """
            viewer = viewer if viewer is not None else ctx.state
            eid = str((identity or {}).get("entity_id") or "").strip()
            canonical = str((identity or {}).get("canonical_name") or "").strip()
            if eid and not eid.startswith(("card:", "npc:", "virtual:")):
                try:
                    ent = viewer.get_entity(eid)
                except Exception:      # noqa: BLE001 - 只读防呆：读不到按未登记
                    ent = None
                if isinstance(ent, dict) and ent.get("type") == "item":
                    core = ((ent.get("data") or {}).get("core") or {})
                    return eid, str(core.get("name") or "").strip() or canonical
            found = item_entities.find_item_entity(viewer, canonical or name)
            if found is not None:
                core = ((found.get("data") or {}).get("core") or {})
                return (str(found.get("id") or "").strip(),
                        str(core.get("name") or "").strip())
            return "", ""

        def _reject_not_registered(label: str, viewer=None,
                                   round_no=None) -> dict:
            """未登记 → 拒（`item_not_registered`）、零写入；附带历史缺口提示。"""
            res = {"allowed": False, "status": "rejected",
                   "reason": "item_not_registered",
                   "note": f"「{label}」尚未在世界中登记，不能直接获得。"
                           f"请先在叙事中让这件物品自然出现（后台会自动登记），"
                           f"再调用本工具。"}
            rn = round_no if round_no is not None else ctx.state.get_round()
            # 历史缺口提示读已提交事件日志（与旧路径同口径；提案未提交事件不入此面）
            _hist = (item_identity.history_status(ctx.state, round_no=rn)
                     if item_identity.enabled() else {})
            if _hist.get("gap"):
                res["history_gap"] = _hist["gap"]
            return res

        def _active_scene_pair(viewer=None) -> tuple:
            """当前场景 ``(place id, 场景名)``：场景指针优先，无指针退回 clock.now.place。

            口径与 ``coc.event_apply._current_scene_id`` / ``coc.take_intent._current_scene``
            同源（同一物理事实、只读取消费）；解析不到 → ``("", "")``，不猜别处。
            提案态（viewer=builder）：读取走 builder 读己写视图。
            """
            viewer = viewer if viewer is not None else ctx.state
            try:
                pointer = entity_scan.get_active_scene(viewer) or {}
            except Exception:      # noqa: BLE001 - 只读防呆：读不到按无场景
                pointer = {}
            if isinstance(pointer, dict):
                scene_id = str(pointer.get("entity_id") or "").strip()
                if scene_id:
                    return scene_id, str(pointer.get("name") or "").strip()
            try:
                now = viewer.get_data("clock", "now", {}) or {}
                place = (str(now.get("place") or "").strip()
                         if isinstance(now, dict) else "")
                if not place:
                    return "", ""
                ent = viewer.get_entity(place) or viewer.find_entity_by_name(place)
                if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
                    core = ((ent.get("data") or {}).get("core") or {})
                    return (str(ent.get("id") or "").strip(),
                            str(core.get("name") or "").strip() or place)
                return place, place
            except Exception:      # noqa: BLE001 - 只读防呆：读不到按无场景
                return "", ""

        def _event_scene_id(viewer) -> str:
            """当前场景的 place 实体 id（与 ``event_apply._current_scene_id`` 同口径）。

            只读取消费（场景指针 → clock.now.place）；解析不到 → ``""``。
            """
            try:
                pointer = entity_scan.get_active_scene(viewer) or {}
                sid = str(pointer.get("entity_id") or "").strip()
            except Exception:      # noqa: BLE001 - 只读防呆
                sid = ""
            if sid:
                return sid
            try:
                now = viewer.get_data("clock", "now", {}) or {}
                place = (str(now.get("place") or "").strip()
                         if isinstance(now, dict) else "")
                if not place:
                    return ""
                ent = viewer.get_entity(place) or viewer.find_entity_by_name(place)
                if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
                    return str(ent.get("id") or "")
            except Exception:      # noqa: BLE001 - 只读防呆
                pass
            return ""

        def _present_npc_ids(scene: tuple, viewer=None) -> set:
            """在场 NPC 的实体 id 集合（只读；与 ``item_identity._present_npcs`` 同口径）。

            ``npc_location`` 缺省 present + 坐标命中当前场景的 NPC；只读，不写状态。
            提案态（viewer=builder）：读取走 builder 读己写视图。
            """
            viewer = viewer if viewer is not None else ctx.state
            scene_id, scene_name = scene
            try:
                locs = viewer.get_data("npc_location", "locations", {}) or {}
            except Exception:      # noqa: BLE001 - 只读防呆
                locs = {}
            out: set = set()
            try:
                entities = viewer.list_entities(only_world=False) or []
            except Exception:      # noqa: BLE001 - 只读防呆：读不到按无在场 NPC
                return out
            for ent in entities:
                if (not isinstance(ent, dict) or ent.get("type") != "npc"
                        or ent.get("scene_only")):
                    continue
                eid = str(ent.get("id") or "").strip()
                if not eid:
                    continue
                rec = locs.get(eid) or {}
                status = (rec.get("status")
                          if rec.get("status") in ("present", "nearby", "unknown")
                          else "present")
                placed = ""
                try:
                    placed = str((entity_model.get_placement(viewer, eid) or {})
                                 .get("scene_id") or "").strip()
                except Exception:      # noqa: BLE001 - 只读防呆
                    placed = ""
                if status == "present" or (placed and placed in (scene_id, scene_name)):
                    out.add(eid)
            return out

        def _item_reachable(item_id: str, pc_id: str, scene: tuple,
                            seen=None, depth: int = 0, viewer=None) -> bool:
            """物品是否位于当前场景或玩家可及来源（只读，不写 state）。

            可及来源 = 坐标 ``placement.scene_id`` 命中当前场景 id/精确名；
            或归属为玩家 / 在场 NPC（holder）；或 scene 归属就是当前场景；
            或容器 / 父实体可及（沿 owner/parent 递归，深度上限 4）。
            无场景 / 无坐标 / 读失败 → False（有序度：按不在场景拒绝，不抛给调用方）。
            提案态（viewer=builder）：读取走 builder 读己写视图。
            """
            viewer = viewer if viewer is not None else ctx.state
            scene_id, scene_name = scene
            if not scene_id and not scene_name:
                return False
            if not item_id or depth > 4:
                return False
            seen = set() if seen is None else seen
            if item_id in seen:
                return False
            seen.add(item_id)
            try:
                p = entity_model.get_placement(viewer, item_id) or {}
            except Exception:      # noqa: BLE001 - 只读防呆
                return False
            placed = str(p.get("scene_id") or "").strip()
            if placed and (placed == scene_id or placed == scene_name):
                return True
            kind = str(p.get("owner_kind") or "").strip()
            owner = str(p.get("owner_id") or "").strip()
            if kind == "holder":
                return bool(owner and (owner == pc_id
                                       or owner in _present_npc_ids(scene, viewer=viewer)))
            if kind == "container":
                return bool(owner and _item_reachable(owner, pc_id, scene,
                                                      seen, depth + 1, viewer=viewer))
            if kind == "scene":
                return bool(owner and (owner == scene_id or owner == scene_name))
            if kind == "void":
                return False
            parent = str(p.get("parent_id") or "").strip()
            if parent:
                if parent == scene_id or parent == scene_name:
                    return True
                return _item_reachable(parent, pc_id, scene, seen, depth + 1,
                                       viewer=viewer)
            return False

        def _plot_create_item(name: str, source: str, builder=None) -> tuple:
            """未登记 + 本轮检定成功 → 剧情造物：经 `event_apply` 发 `item_appeared`。

            依据用户 2026-12-13 裁定：骰子可授权「凭白出现」（线索/物品/人物），
            但不能直接跳过存在——造物与入栏拆成两步，本函数只做第一步。

            · 造物走唯一事件写面 `coc.event_apply.apply_event`：建 item 实体并归
              当前场景；apply 在顶层事务里，任一步失败整体回滚（**不半写**）；
            · 事件 id 取 `plot_check:{轮}:{名}` → StateStore 审计 source 记为
              `event_apply:plot_check:...`（apply 的 source 由 event_id 派生，
              事件里另写 source 字段不会被落库，故用 id 前缀标注来源）；
              同名同轮是同一件事，失败不留幂等标记 → 可重试；
            · 返回造物后**重新解析**的 `(entity_id, canonical_name, fail_reason)`；
              失败 → `("", "", 失败原文)`，调用方按未登记拒。
            · 提案态（builder）：场景读取经 builder；item_appeared 经
              ``builder.apply_event`` 记录为 apply_event op（提交时经
              ``event_apply.apply_event`` 落库；失败按提案失败回滚）；返回该事件
              的临时实体 ID（提交时映射真实 item ID）与名称；无当前场景先在
              handler 拒绝（与旧路径失败原文一致）。
            """
            if builder is not None:
                round_no = builder.scope.round_no
                if not _event_scene_id(builder):
                    detail = "no_current_scene"
                    ctx.bus.trace(self.name, "plot_check_fail", f"{name}：{detail}")
                    return "", "", detail
                try:
                    created_id = builder.apply_event(
                        {"type": "item_appeared", "item_name": name,
                         "brief": f"检定发现（来源：{source}）",
                         "event_id": f"plot_check:{round_no}:{name}"})
                except Exception as exc:      # noqa: BLE001 - 提案记录失败 → 拒
                    detail = f"{type(exc).__name__}: {exc}"
                    ctx.bus.trace(self.name, "plot_check_fail", f"{name}：{detail}")
                    return "", "", detail
                if not created_id:
                    detail = "item_appeared_no_temp_id"
                    ctx.bus.trace(self.name, "plot_check_fail", f"{name}：{detail}")
                    return "", "", detail
                ctx.bus.trace(self.name, "plot_check",
                              f"{name}（{source}）→ {created_id} 造物登记")
                return created_id, name, ""
            round_no = ctx.state.get_round()
            try:
                from coc import event_apply     # 同族惰性导入（与 trunk HP 迁移同姿势）
                applied = event_apply.apply_event(
                    ctx.state,
                    {"type": "item_appeared", "item_name": name,
                     "brief": f"检定发现（来源：{source}）",
                     "event_id": f"plot_check:{round_no}:{name}"},
                    round_no=round_no)
            except Exception as exc:      # noqa: BLE001 - 写面异常 → 拒（不半写、不冒进）
                detail = f"{type(exc).__name__}: {exc}"
                ctx.bus.trace(self.name, "plot_check_fail", f"{name}：{detail}")
                return "", "", detail
            if not applied.get("ok"):
                detail = str(applied.get("reason") or "")
                ctx.bus.trace(self.name, "plot_check_fail", f"{name}：{detail}")
                return "", "", detail
            # 造物成功 → 重新解析（新实体已入库，称呼归一此时应命中它）
            identity_after = (item_identity.resolve_item_mention(
                                  ctx.state, name, round_no=round_no)
                              if item_identity.enabled() else None)
            if identity_after and identity_after.get("ambiguous"):
                identity_after = None       # 造物后歧义：只按精确名认刚建的那件
            created_id, created_name = _registered_item(name, identity_after)
            if created_id:
                ctx.bus.trace(self.name, "plot_check",
                              f"{name}（{source}）→ {created_id} 造物登记")
            return created_id, created_name, ""

        def acquire_item(args: dict) -> dict:
            # 提案态（开关 1 + 作用域 open + 声明 proposal）：身份/场景/物品读取、
            # PC possessions、placement、item_appeared、获得事件只经 builder（不碰
            # 已提交 StateStore）；无 builder（开关 0 / 无作用域）旧直接路径逐字
            # 保留。依据：开关法（关态旧路径）/ 分工原则（程序只判客观存在、身份、
            # 场景、归属，不判叙事）/ AI 判断权保留（写入前校验，不接管叙事）/
            # 有序度（拒绝不产提案、失败回滚不半写）/ 剃刀（复用既有 builder op
            # 与 apply_event 最小 op，不新增表/开关）/ 盲 AI（工具名/schema/返回
            # 形状不变）。
            builder = ctx.ai.current_proposal_builder()
            viewer = builder if builder is not None else ctx.state
            round_no = (builder.scope.round_no if builder is not None
                        else ctx.state.get_round())
            pc = next((e for e in viewer.list_entities()
                       if e["type"] == "pc"), None)
            if pc is None:
                return {"allowed": False, "status": "rejected", "reason": "无玩家角色。"}
            name = (args.get("item_name") or "").strip()[:20]
            if not name:
                return {"allowed": False, "status": "rejected", "reason": "物品名不能为空。"}
            source = args.get("source", "pickup")

            # 物品身份：写前先解析——
            # 同一物品的全名/短名/通名先归一到既有实体；歧义即拒（不猜、不合并）。
            identity = (item_identity.resolve_item_mention(
                            viewer, name, round_no=round_no)
                        if item_identity.enabled() else None)
            if identity and identity.get("ambiguous"):
                return {"allowed": False, "status": "rejected",
                        "ambiguous": True,
                        "reason": "当前有多件相似物品，请说明是哪一件。",
                        "candidates": identity.get("candidates", []),
                        "item_identity": identity}
            # 1) 已拥有 → 幂等（不建物、零写入；含旧档字符串/卡面名字）
            if identity and item_identity.pc_owns(viewer, identity):
                canonical = str(identity.get("canonical_name") or name)
                return {"allowed": True, "status": "already_owned",
                        "entity_id": identity.get("entity_id", ""),
                        "canonical_name": canonical,
                        "reason": f"已拥有「{canonical}」（同一物品的不同称呼归一到同一实体，"
                                  f"未重复入栏）。"}
            if name in inventory.names(viewer, pc):
                return {"allowed": True, "status": "already_owned",
                        "reason": "已拥有该物品（无需重复获取）。"}
            # 2) 存在前提：只认「已登记的 item 实体」。
            #    未登记时按本轮检定分流（2026-12-13 用户裁定）：
            #      · 检定成功 = 骰子授权凭白出现 → 先造物（item_appeared / plot_check），
            #        造物成功后重新解析再入栏；造物失败 → 拒、不半写；
            #      · 无检定 → 拒、不建物、零写入。
            #    虚拟候选（卡面/NPC 物品名，无实体）同样不算存在 → 无检定则拒。
            registered_id, canonical = _registered_item(name, identity,
                                                        viewer=viewer)
            display = canonical or name
            if not registered_id:
                if not self._check_success_this_round(ctx):
                    return _reject_not_registered(display, viewer=viewer,
                                                  round_no=round_no)
                if builder is not None:
                    created_id, created_name, fail_reason = _plot_create_item(
                        name, source, builder=builder)
                else:
                    created_id, created_name, fail_reason = _plot_create_item(
                        name, source)
                if not created_id:
                    res = _reject_not_registered(display, viewer=viewer,
                                                 round_no=round_no)
                    res["detail"] = fail_reason
                    return res
                registered_id, canonical = created_id, created_name
                display = canonical or name
            #    依据分工原则（程序只判客观是否：物品在不在当前场景/可及来源，
            #    「怎么拿/拿到后怎么叙事」归 AI）；AI 判断权保留（写入前校验，
            #    不预判、不接管叙事）；有序度（无场景/读失败按不在场景拒绝，
            #    不抛给调用方）；剃刀（复用 placement 与场景指针，不新增表/开关）。
            _scene = _active_scene_pair(viewer=viewer)
            _pc_id = str(pc.get("id") or "").strip()
            # 提案态新造物（tmp:）由 item_appeared 在提交时归当前场景（handler
            # 已按 event_apply 同口径校验当前场景存在）；已登记物品照旧走可达校验。
            if not (builder is not None and registered_id.startswith("tmp:")):
                if not _item_reachable(registered_id, _pc_id, _scene,
                                       viewer=viewer):
                    return {"allowed": False, "status": "rejected",
                            "reason": "item_not_in_scene",
                            "note": f"「{display}」不在当前场景，也不在玩家可及来源，"
                                    f"不能获得。请先让这件物品出现在当前场景"
                                    f"（或由在场者持有），再调用本工具。"}
            # 4) 已登记 → 入栏 + 转 holder：ensure_owned 复用既有实体（不造物），
            #    归属/坐标只经 entity_model.set_placement（唯一写者，同 trunk 口径）。
            #    依据分工原则（程序维护获得即持有的归属/坐标一致，不替 AI 叙事）/
            #    有序度（同事务：入栏或归属任一失败整笔回滚，不落半写）/
            #    剃刀（复用 placement，不新增 owner 表/开关）。
            item_id = registered_id
            if builder is not None:
                # 提案态：PC possessions / placement / 获得事件只进 builder ops
                # （不碰已提交 StateStore）；同一提案内的 tmp: 物品 ID 提交时解析。
                try:
                    fresh_pc = builder.get_entity(_pc_id) or pc
                    cur_ids = inventory.ids(fresh_pc)
                    if registered_id not in cur_ids:
                        cur_ids = cur_ids + [registered_id]
                        builder.update_entity(
                            _pc_id, {"core": {"possessions": cur_ids}})
                    builder.set_placement(
                        registered_id, owner_kind="holder", owner_id=_pc_id)
                except Exception as exc:      # noqa: BLE001 - 入栏/写归属失败 = 拒绝
                    return {"allowed": False, "status": "rejected",
                            "reason": f"物品未加入物品栏：「{display}」。",
                            "detail": f"{type(exc).__name__}: {str(exc)[:80]}"}
                builder.append_event(
                    "物品获取", pc["data"]["core"].get("name", "PC"),
                    "获得物品", f"{display}（{source}）")
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                ctx.bus.trace(self.name, "acquire_item",
                              f"{name}（{source}）→ {registered_id}")
                return {"allowed": True, "status": "registered",
                        "entity_id": registered_id,
                        "canonical_name": display,
                        "reason": f"已加入物品栏（「{display}」已登记）。",
                        "note": "物品上如有可读内容，请继续 register_content。"}
            try:
                with ctx.state.transaction():
                    item_id, _created, _added = inventory.ensure_owned(
                        ctx.state, pc, display,
                        brief=f"玩家获得（来源：{source}）", source=self.name)
                    entity_model.set_placement(
                        ctx.state, item_id,
                        owner_kind="holder", owner_id=_pc_id)
            except Exception as exc:      # noqa: BLE001 - 入栏/写归属失败 = 拒绝（已回滚，不写裸字符串）
                return {"allowed": False, "status": "rejected",
                        "reason": f"物品未加入物品栏：「{display}」。",
                        "detail": f"{type(exc).__name__}: {str(exc)[:80]}"}
            ctx.state.append_event("物品获取", pc["data"]["core"].get("name", "PC"),
                                   "获得物品", f"{display}（{source}）")
            ctx.bus.trace(self.name, "acquire_item", f"{name}（{source}）→ {item_id}")
            return {"allowed": True, "status": "registered", "entity_id": item_id,
                    "canonical_name": display,
                    "reason": f"已加入物品栏（「{display}」已登记）。",
                    "note": "物品上如有可读内容，请继续 register_content。"}

        # ---- 弹药计数 ----
        # 程序只判客观是否：属 PC / count 非空 / rounds 正整数 / quote 在本轮原文 /
        # 不超额；「这一枪打掉几发」由 AI 从叙事里给出（AI 判断权保留），程序不改写。
        # 有 builder：PC/item 读取、count 更新、append_event 只经 builder（不碰已提交
        # StateStore）；无 builder：旧直接路径（计数唯一走 inventory.adjust_count，
        # 成功才写、失败一字不改）。
        def use_ammo(args: dict) -> dict:
            from coc.fact_change import current_round_text      # 本轮原文（工具执行期作用域）
            from coc.fact_writeback import quote_is_grounded     # 与事实写回同口径：空白归一后逐字子串

            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：PC/item 读取、count 更新、事件只经 builder；校验顺序/拒绝原文/
                # 数量语义与旧路径一致。依据：开关法（关态旧路径）/ 分工原则（程序只判
                # 客观数量，不改写 AI 叙事）/ 剃刀（复用既有 update_entity / append_event，
                # 不新增 op）。
                pc = next((e for e in builder.list_entities() if e["type"] == "pc"), None)
                if pc is None:
                    return {"allowed": False, "status": "rejected", "error": "无玩家角色。"}
                item_id = str(args.get("item_id") or "").strip()
                ent = builder.get_entity(item_id) if item_id else None
                if not isinstance(ent, dict) or ent.get("type") != "item":
                    return {"allowed": False, "status": "rejected",
                            "error": f"没有找到物品「{item_id or '(空)'}」；item_id 需用物品实体 ID"
                                     f"（如 item_12）。"}
                if not inventory.owns(pc, item_id):
                    return {"allowed": False, "status": "rejected",
                            "error": "这件物品不在玩家随身物品里。"}
                core = ((ent.get("data") or {}).get("core") or {})
                cur = core.get("count")
                if isinstance(cur, bool) or not isinstance(cur, int):
                    return {"allowed": False, "status": "rejected",
                            "error": "这件物品没有可计数的弹药；只做定性描述即可。"}
                rounds = args.get("rounds")
                if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds <= 0:
                    return {"allowed": False, "status": "rejected",
                            "error": "rounds 必须是正整数（这一次用掉几发）。"}
                quote = str(args.get("quote") or "").strip()
                if not quote or not quote_is_grounded(quote, current_round_text()):
                    return {"allowed": False, "status": "rejected",
                            "error": "quote 必须逐字摘自你本轮写出的叙事（写清这次消耗弹药的那句原文）。"}
                if rounds > cur:
                    return {"allowed": False, "status": "rejected",
                            "error": f"弹药不足：当前只有 {cur} 发。"}
                remaining = cur - rounds
                try:
                    builder.update_entity(item_id, {"core": {"count": remaining}})
                except Exception as exc:      # noqa: BLE001 - 写入面拒绝 = 工具回 error（不改）
                    return {"allowed": False, "status": "rejected",
                            "error": f"弹药计数未更新：{type(exc).__name__}: {str(exc)[:80]}"}
                item_name = str(core.get("name") or item_id)
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                # 事件/trace 是旁路留痕，写失败不得把成功改成 error
                # （否则「失败不改」的契约会被旁路异常破坏）。
                try:
                    builder.append_event("弹药消耗", pc["data"]["core"].get("name", "PC"),
                                         "消耗弹药", f"{item_name} -{rounds} → 剩 {remaining}")
                    ctx.bus.trace(self.name, "use_ammo",
                                  f"{item_id}（{item_name}）-{rounds} → {remaining}"
                                  f"（quote={quote[:24]}）")
                except Exception:      # noqa: BLE001 - 旁路留痕失败不影响已提案计数
                    pass
                return {"allowed": True, "status": "used", "item_id": item_id,
                        "item_name": item_name, "rounds": rounds, "remaining": remaining}

            pc = next((e for e in ctx.state.list_entities() if e["type"] == "pc"), None)
            if pc is None:
                return {"allowed": False, "status": "rejected", "error": "无玩家角色。"}
            item_id = str(args.get("item_id") or "").strip()
            ent = ctx.state.get_entity(item_id) if item_id else None
            if not isinstance(ent, dict) or ent.get("type") != "item":
                return {"allowed": False, "status": "rejected",
                        "error": f"没有找到物品「{item_id or '(空)'}」；item_id 需用物品实体 ID"
                                 f"（如 item_12）。"}
            if not inventory.owns(pc, item_id):
                return {"allowed": False, "status": "rejected",
                        "error": "这件物品不在玩家随身物品里。"}
            core = ((ent.get("data") or {}).get("core") or {})
            cur = core.get("count")
            if isinstance(cur, bool) or not isinstance(cur, int):
                return {"allowed": False, "status": "rejected",
                        "error": "这件物品没有可计数的弹药；只做定性描述即可。"}
            rounds = args.get("rounds")
            if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds <= 0:
                return {"allowed": False, "status": "rejected",
                        "error": "rounds 必须是正整数（这一次用掉几发）。"}
            quote = str(args.get("quote") or "").strip()
            if not quote or not quote_is_grounded(quote, current_round_text()):
                return {"allowed": False, "status": "rejected",
                        "error": "quote 必须逐字摘自你本轮写出的叙事（写清这次消耗弹药的那句原文）。"}
            if rounds > cur:
                return {"allowed": False, "status": "rejected",
                        "error": f"弹药不足：当前只有 {cur} 发。"}
            try:
                remaining = inventory.adjust_count(
                    ctx.state, pc, item_id, -rounds, source=self.name)
            except Exception as exc:      # noqa: BLE001 - 写入面拒绝 = 工具回 error（不改）
                return {"allowed": False, "status": "rejected",
                        "error": f"弹药计数未更新：{type(exc).__name__}: {str(exc)[:80]}"}
            item_name = str(core.get("name") or item_id)
            # 计数已落库 = 成功；事件/trace 是旁路留痕，写失败不得把成功改成 error
            # （否则「失败不改」的契约会被旁路异常破坏）。
            try:
                ctx.state.append_event("弹药消耗", pc["data"]["core"].get("name", "PC"),
                                       "消耗弹药", f"{item_name} -{rounds} → 剩 {remaining}")
                ctx.bus.trace(self.name, "use_ammo",
                              f"{item_id}（{item_name}）-{rounds} → {remaining}"
                              f"（quote={quote[:24]}）")
            except Exception:      # noqa: BLE001 - 旁路留痕失败不影响已落库计数
                pass
            return {"allowed": True, "status": "used", "item_id": item_id,
                    "item_name": item_name, "rounds": rounds, "remaining": remaining}

        # ---- 软性提取：临时记忆（第二级）----
        def note_temp(args: dict) -> dict:
            text = (args.get("text") or "").strip()[:60]
            if not text:
                return {"allowed": False, "status": "rejected", "reason": "内容不能为空。"}
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：extraction temp/temp_counter 只经 builder 读写，不碰已提交
                # StateStore；拒绝不产提案。依据：开关法（关态走旧路径）/
                # 剃刀（复用现有 builder，不新增 op）/ 分工原则（不判叙事）。
                temp = builder.get_data("extraction", "temp", []) or []
                n = int(builder.get_data("extraction", "temp_counter", 0) or 0) + 1
                builder.set_data("extraction", "temp_counter", n)
                temp.append({"id": f"note_{n}", "round": builder.scope.round_no,
                             "kind": args.get("kind", "观察"), "text": text, "refs": 0})
                builder.set_data("extraction", "temp", temp)
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                ctx.bus.trace(self.name, "note_temp", text[:30])
                return {"allowed": True, "status": "registered", "note_id": f"note_{n}",
                        "note": "已写入临时记忆（仅当前模组有效，到期清除；被引用后可升级为正式提取）。"}
            temp = ctx.state.get_data("extraction", "temp", []) or []
            n = int(ctx.state.get_data("extraction", "temp_counter", 0) or 0) + 1
            ctx.state.set_data("extraction", "temp_counter", n, source=self.name)
            temp.append({"id": f"note_{n}", "round": ctx.state.get_round(),
                         "kind": args.get("kind", "观察"), "text": text, "refs": 0})
            ctx.state.set_data("extraction", "temp", temp, source=self.name)
            ctx.bus.trace(self.name, "note_temp", text[:30])
            return {"allowed": True, "status": "registered", "note_id": f"note_{n}",
                    "note": "已写入临时记忆（仅当前模组有效，到期清除；被引用后可升级为正式提取）。"}

        # ---- 内容查询（query_content）----
        def query_content(args: dict) -> dict:
            contents = ctx.state.get_data("extraction", "contents", {}) or {}
            eid = (args.get("entity_id") or "").strip()
            kw = (args.get("keyword") or "").strip()
            hits = []
            for c in contents.values():
                if eid and c["entity_id"] != eid and c.get("entity_name") != eid:
                    continue
                if kw and kw not in c["content_data"] and kw not in c.get("entity_name", ""):
                    continue
                hits.append({k: c[k] for k in ("content_id", "entity_id", "entity_name",
                                               "content_type", "content_data", "discovered_round")})
            return {"contents": hits[:10], "count": len(hits),
                    "note": "检索自内容档案。" if hits else "内容档案中暂无匹配记录（无结果=确实没有）。"}

        ctx.ai.register_tool(
            name="gen__register_entity",
            description="登记新发现的具名实体（NPC/物品/地点/未知）。引入新的具名实体前必须先调用。"
                        "检定成功/玩家引入/已有记录的正式登记；凭空编造的进入待确认（可提及，不得当作事实）。"
                        "name 用玩家会说的自然短名，描述放 brief。",
            parameters={
                "type": "object", "required": ["etype", "name"],
                "properties": {
                    "etype": {"type": "string", "enum": ["npc", "person", "item", "place", "unknown"]},
                    "name": {"type": "string", "description": "实体名：用玩家会说的自然短名（如「手电」「纸」「骨头」「崖下土路」）；颜色/质地/形状/状态的堆叠描述（如「虫蜕状褐色小段」）不是名字，不要放进 name；没看清/没名字时不要硬造复合名"},
                    "brief": {"type": "string", "description": "一句话描述（≤40字）；颜色、质地、形状、状态等描述放这里，不放进 name"},
                    "importance": {"type": "string", "description": "标签：线索/关键人物/危险源/普通 等"},
                    "scope": {"type": "string", "enum": ["world", "scene"], "description": "world=持久；scene=场外氛围"},
                },
            },
            handler=register_entity,
            write_mode="proposal")

        ctx.ai.register_tool(
            name="gen__register_content",
            description="登记可追踪内容（地址/留言/密码/日期/人名等），挂到已登记实体上。"
                        "检定成功后的异常现象、物品上的文字、NPC 明确告知的信息，必须调用。",
            parameters={
                "type": "object", "required": ["entity_id", "content_type", "content_data"],
                "properties": {
                    "entity_id": {"type": "string", "description": "关联实体 ID（如 item_3）"},
                    "content_type": {"type": "string", "enum": list(CONTENT_TYPES),
                                     "description": "address/message/clue/name/other"},
                    "content_data": {"type": ["string", "object"], "description": "结构化内容"},
                },
            },
            handler=register_content,
            write_mode="proposal")

        ctx.ai.register_tool(
            name="gen__acquire_item",
            description="玩家获得物品的唯一路径（捡/买/偷/奖励等）。场景中不存在或无合法获取行为时将被拒绝。",
            parameters={
                "type": "object", "required": ["item_name"],
                "properties": {
                    "item_name": {"type": "string"},
                    "source": {"type": "string",
                               "enum": ["search", "pickup", "purchase", "steal", "reward", "exception"],
                               "description": "获取来源"},
                    # 不把例外场景写进 AI 可见描述：AI 读到即学会走捷径；
                    # enum 含 exception 不变（走捷径与否由 AI 自主决定，程序两道校验零改动）。
                },
            },
            handler=acquire_item,
            write_mode="proposal")

        ctx.ai.register_tool(
            name="gen__use_ammo",
            description="消耗弹药时调用（开火/换弹/清点）：从随身物品的计数量里扣掉这一次"
                        "用掉的发数，返回剩余发数。物品须在随身、且启用计数；发数不足或"
                        "没有计数会被拒绝、数量不变。成功后可照常叙事，但不要自行报剩余发数。",
            parameters={
                "type": "object", "required": ["item_id", "rounds", "quote"],
                "properties": {
                    "item_id": {"type": "string",
                                "description": "物品实体 ID（如 item_12；见身边的物品条）"},
                    "rounds": {"type": "integer", "minimum": 1,
                               "description": "这一次用掉几发（正整数）"},
                    "quote": {"type": "string",
                              "description": "你本轮叙事里写清这次消耗弹药的原句（逐字摘，"
                                             "不改写、不拼接；不要抄玩家这一轮说的话）"},
                },
            },
            handler=use_ammo,
            write_mode="proposal")

        ctx.ai.register_tool(
            name="gen__note_temp",
            description="记录可疑痕迹/NPC 异常行为/对话关键信息到临时便签（不进正式记录，到期清除）。",
            parameters={
                "type": "object", "required": ["text"],
                "properties": {
                    "text": {"type": "string", "description": "≤60字"},
                    "kind": {"type": "string", "description": "临时线索/异常行为/对话信息"},
                },
            },
            handler=note_temp,
            write_mode="proposal")

        ctx.ai.register_tool(
            name="gen__query_content",
            description="查询内容档案（按实体或关键词），找回此前登记的地址/留言/密码等。",
            parameters={
                "type": "object", "required": [],
                "properties": {
                    "entity_id": {"type": "string", "description": "按实体过滤（可选）"},
                    "keyword": {"type": "string", "description": "按关键词过滤（可选）"},
                },
            },
            handler=query_content)

        # ---- NPC 位置字段工具（AI 侧离场标记 + 按需查询）----
        def _resolve_npc(args: dict, builder=None):
            npc_id = str(args.get("npc_id") or "").strip()
            nm = str(args.get("name") or "").strip()
            if builder is not None:
                ent = builder.get_entity(npc_id) if npc_id else None
                if ent is None and nm:
                    ent = builder.find_entity_by_name(nm)   # 按名兑底（注入行只列名字）
                return ent
            ent = ctx.state.get_entity(npc_id) if npc_id else None
            if ent is None and nm:
                ent = ctx.state.find_entity_by_name(nm)   # 按名兑底（注入行只列名字）
            return ent

        def npc_depart(args: dict) -> dict:
            builder = ctx.ai.current_proposal_builder()
            if builder is not None:
                # 提案态：NPC 读取 / npc_location 读写 / append_event 只经 builder，
                # 不碰已提交 StateStore；拒绝不产提案。依据：开关法（关态旧路径）/
                # 分工原则（只落客观位置字段与事件，不判叙事）/
                # 剃刀（复用现有 builder 与 _loc_write，不新增 op）/
                # 盲 AI（工具名/描述/schema/返回形状不变）。
                ent = _resolve_npc(args, builder)
                if ent is None or ent["type"] != "npc" or ent.get("scene_only"):
                    return {"allowed": False, "error": "npc_id/name 未命中已登记的世界级 NPC。"}
                if self._departs_this_round >= TUNABLE["npc_location"]["max_depart_per_round"]:
                    return {"allowed": False, "error": "本轮离场标记已达上限。"}
                to = args.get("to") if args.get("to") in ("nearby", "unknown") else "nearby"
                reason = str(args.get("reason") or "")[:60]
                self._loc_write(ctx, ent["id"], to,
                                place=str(args.get("place") or "")[:40], builder=builder)
                self._departs_this_round += 1
                npc_name = ent["data"]["core"].get("name", ent["id"])
                builder.append_event("NPC 位置", npc_name, "位置变化",
                                     f"→ {to}" + (f"（{reason}）" if reason else ""))
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
                ctx.bus.trace(self.name, "npc_depart",
                              f"[{ent['id']}] {npc_name} → {to}（{reason}）")
                return {"allowed": True, "npc_id": ent["id"], "name": npc_name,
                        "status": to,
                        "note": "已记录离场（最后已知位置，默认一直在的账本语义）。"}
            ent = _resolve_npc(args)
            if ent is None or ent["type"] != "npc" or ent.get("scene_only"):
                return {"allowed": False, "error": "npc_id/name 未命中已登记的世界级 NPC。"}
            if self._departs_this_round >= TUNABLE["npc_location"]["max_depart_per_round"]:
                return {"allowed": False, "error": "本轮离场标记已达上限。"}
            to = args.get("to") if args.get("to") in ("nearby", "unknown") else "nearby"
            reason = str(args.get("reason") or "")[:60]
            self._loc_write(ctx, ent["id"], to, place=str(args.get("place") or "")[:40])
            self._departs_this_round += 1
            npc_name = ent["data"]["core"].get("name", ent["id"])
            ctx.state.append_event("NPC 位置", npc_name, "位置变化",
                                   f"→ {to}" + (f"（{reason}）" if reason else ""))
            ctx.bus.trace(self.name, "npc_depart", f"[{ent['id']}] {npc_name} → {to}（{reason}）")
            return {"allowed": True, "npc_id": ent["id"], "name": npc_name, "status": to,
                    "note": "已记录离场（最后已知位置，默认一直在的账本语义）。"}

        def query_npc_location(args: dict) -> dict:
            ent = _resolve_npc(args)
            if ent is None:
                return {"error": "npc_id/name 未命中任何实体。"}
            rec = (ctx.state.get_data("npc_location", "locations", {}) or {}).get(ent["id"])
            npc_name = ent["data"]["core"].get("name", ent["id"])
            if not rec:
                return {"npc_id": ent["id"], "name": npc_name, "status": "present",
                        "last_known_place": "", "last_updated_round": 0,
                        "note": "无位置记录，按默认「一直在场」处理（旧档兼容同源）。"}
            return {**rec, "name": npc_name}

        ctx.ai.register_tool(
            name="gen__npc_depart",
            description="标记 NPC 离场或位置变化（npc_id 优先、name 兑底；to: nearby=他处/unknown=下落不明）。"
                        "叙事演到 NPC 转身离开/回去/消失时调用；NPC 行为决策模块后续批接入。",
            parameters={
                "type": "object", "required": [],
                "properties": {
                    "npc_id": {"type": "string", "description": "NPC 实体 ID（如 npc_2），与 name 二选一"},
                    "name": {"type": "string", "description": "NPC 登记名（兑底方式）"},
                    "to": {"type": "string", "enum": ["nearby", "unknown"],
                           "description": "nearby=他处（默认）/ unknown=下落不明"},
                    "reason": {"type": "string", "description": "一句话原因（≤60字）"},
                    "place": {"type": "string", "description": "最后已知地点描述（可选，≤40字）"},
                },
            },
            handler=npc_depart,
            write_mode="proposal")

        ctx.ai.register_tool(
            name="gen__query_npc_location",
            description="查询 NPC 当前位置状态（present=此处/nearby=他处/unknown=下落不明）与最后已知地点。"
                        "玩家问「他在吗/他去哪了」而上下文没有现成答案时调用。",
            parameters={
                "type": "object", "required": [],
                "properties": {
                    "npc_id": {"type": "string", "description": "NPC 实体 ID，与 name 二选一"},
                    "name": {"type": "string", "description": "NPC 登记名（兑底方式）"},
                },
            },
            handler=query_npc_location)

        # ---- KP 只读化：只读查旧记录/旧事原文 ----
        # 取数面直接复用 coc/recall_contract 的只读函数（条目/伤痕/事件卡/旧事原文），
        # 本 handler 只读 state、不调 LLM、不写任何类型——「只读工具」由实现保证，
        # 不是靠提示词约束 AI（分工原则：程序管客观是否）。
        def query_his(args: dict) -> dict:
            q = str(args.get("question") or "").strip()
            if not q:
                return {"error": "question 不能为空。"}
            ent = str(args.get("entity") or "").strip()
            eid = ""
            if ent:
                hit = ctx.state.get_entity(ent)
                if hit is None:
                    hit = ctx.state.find_entity_by_name(ent)
                if hit is None:
                    return {"records": [], "history": [], "count": 0,
                            "note": f"没有找到「{ent}」的对象；可按问题关键词直接问。"}
                eid = hit["id"]
            from coc import recall_contract as _rc  # 惰性：只读取数面
            round_now = ctx.state.get_round()
            records: list[str] = []
            try:
                if eid:
                    ids = [eid]
                else:
                    ids = _rc.collect_entities(ctx.state, q)
                if ids:
                    records = _rc.collect_record_lines(
                        ctx.state, ids, limit=_rc.MAX_LINES, question=q)
                elif _rc.mentions_past(q):
                    records = _rc.keyword_fallback_lines(
                        ctx.state, q, _rc.FALLBACK_LINES)
            except Exception as e:  # noqa: BLE001 - 只读防呆：取不到就是没有，不炸工具
                return {"records": [], "history": [], "count": 0,
                        "note": f"这次没能取到记录（{type(e).__name__}）；照常叙事即可。"}
            try:
                history = _rc.history_fragment_lines(
                    ctx.state, q, round_now, _rc.HISTORY_MAX_FRAGS)
            except Exception:  # noqa: BLE001 - 只读防呆
                history = []
            total = len(records) + len(history)
            return {"records": records, "history": history, "count": total,
                    "note": ("以上是已有的记录与旧事原文；按它叙事，不要补写新的设定。"
                             if total else "没有找到相关记录；可以用角色口吻带过，不要编。")}

        # 写工具退场：KP_READONLY=1 时
        # 注册只读 gen__query_his；开关缺省 0 → 工具面与不启用时
        # 逐字相同（开关法）。程序侧抽取/入册不依赖它。
        if config.kp_write_tools_off():
            ctx.ai.register_tool(
                name="gen__query_his",
                description="查询已有的记录与旧事原文（只读）：玩家追问前情/旧事、"
                            "或需要核对此前说过的事时调用。返回记录行与旧事原文片段；"
                            "没有就是没有（不写库、不生成新设定）。",
                parameters={
                    "type": "object", "required": ["question"],
                    "properties": {
                        "question": {"type": "string",
                                     "description": "要查的问题（照玩家问法即可）"},
                        "entity": {"type": "string",
                                   "description": "限定对象的名字或 ID（可选）"},
                    },
                },
                handler=query_his)

    # ======================================================
    # 实体条目
    # ======================================================
    def _write_identity_entry(self, ctx: ModuleContext, entity_id: str, name: str,
                              etype: str, brief: str = "", builder=None) -> None:
        """register_entity 成功路径写一条 identity 条目（幂等：已有则不重写）。

        依据宪法分工原则：程序只落「该实体已登记」这条客观事实；内容仍取 AI
        在 register_entity 参数里给的 name/brief，本函数不生成叙事、不做判断。
        同名确认（confirmed_existing）只在旧实体尚无 identity 时补写，避免
        每次确认都追加重复事实。

        开关法（FACT_COMMIT_ENABLED）：开态（缺省 1）把登记提案交 fact_commit
        单写入口（提案带 entity_id，避免同名解析错误；quote/draft=name 是程序
        登记面，不是叙事引文）；关态保留原 direct add_entry 路径，行为不变。

        提案态（传入 builder）：条目存在性读与 add_entity_entry 写只经 builder
        （不碰已提交 StateStore / 不新增 builder op）；无 builder 旧路径保留。
        """
        if builder is not None:
            entry_data = builder.get_data("entity_entry", entity_id, {}) or {}
            entries = (entry_data.get("entries")
                       if isinstance(entry_data, dict) else []) or []
            if any(isinstance(e, dict) and e.get("kind") == "identity"
                   for e in entries):
                return
            raw_name = str(name or "").strip()
            content = raw_name
            brief = str(brief or "").strip()
            if brief:
                content = f"{content}：{brief}" if content else brief
            builder.add_entity_entry(entity_id, "identity", content,
                                     quote="", source=self.name,
                                     round=builder.scope.round_no)
            return
        if any(e.get("kind") == "identity"
               for e in entity_model.list_entries(ctx.state, entity_id)):
            return
        raw_name = str(name or "").strip()
        content = raw_name
        brief = str(brief or "").strip()
        if brief:
            content = f"{content}：{brief}" if content else brief
        if bool(getattr(config, "FACT_COMMIT_ENABLED", False)):
            from coc import fact_commit as _fact_commit
            _fact_commit.commit(
                ctx.state,
                assert_proposals=[{
                    "type": "assert",
                    "entity": raw_name,
                    "entity_id": entity_id,
                    "kind": "identity",
                    "content": content,
                    "quote": raw_name,
                }],
                round_no=ctx.state.get_round(),
                draft=raw_name,
            )
            return
        entity_model.add_entry(
            ctx.state, entity_id, "identity", content,
            quote="", source=self.name, round=ctx.state.get_round())

    # ======================================================
    # 来源合法性校验（validate_source）
    # ======================================================
    def _validate_source(self, ctx: ModuleContext, name: str,
                         builder=None) -> tuple[str, str]:
        """返回 (verdict, reason)。verdict: legal / pending。

 来源 C（「新实体来源C（经KP检验）」）：
        · 玩家输入单独提及、本轮 KP 输出/叙事未提及 → 维持 pending；
        · 名字出现在本轮 KP 输出/叙事（current_round_text）→ 经 KP 检验，legal；
        · 玩家输入 + KP 叙事 → 走 KP 叙事合法；不自动转正。
        依据：分工原则（程序只核「本轮原文是否提及」这一客观文本事实，不判叙事语义）/
        AI 判断权保留（不预判、不接管、不自动转正）/ 有序度（取不到本轮原文按原
        pending 降级）/ 剃刀（复用 fact_change.current_round_text，不新增状态与开关）。

        提案态（传入 builder）：extraction 记录 / 预设名读取走 builder 的读己写；
        无 builder 旧路径保留（ctx.state 直读）。
        """
        cfg = TUNABLE["structured_extraction"]
        # 1) 玩家经游戏内途径引入：本轮检定成功（发现预算）
        if self._check_success_this_round(ctx):
            return "legal", "本轮规则引擎检定成功，视为合法发现"
        # 2) 来源 C：名字出现在本轮 KP 输出/叙事（经 KP 检验）→ legal
        #    current_round_text 取不到（直调/旧路径）→ 空串，按原来源规则降级。
        try:
            from coc.fact_change import current_round_text
            _kp_text = current_round_text()
        except Exception:      # noqa: BLE001 - 有序度：取不到本轮原文按无提及
            _kp_text = ""
        if name and name in _kp_text:
            return "legal", "本轮 KP 叙事提及（经 KP 检验）"
        # 3) 玩家输入提及（玩家引入）：有依据→合法；纯凭空声明→待确认
        if name in self._player_input:
            if self._name_in_records(ctx, name, builder=builder):
                return "legal", "玩家引入且已有内容/临时记忆佐证"
            return "pending", "玩家凭空声明，暂无游戏内依据（待确认）"
        # 4) 临时记忆已有（软性提取升级为硬性提取的通道）
        if self._name_in_records(ctx, name, builder=builder):
            return "legal", "临时记忆/内容档案已有记录，升级为正式提取"
        # 5) 模组配置预设实体
        presets = ((builder.get_data("world_foundation", "preset_entity_names", [])
                    if builder is not None
                    else ctx.state.get_data("world_foundation", "preset_entity_names", []))
                   or [])
        if name in presets:
            return "legal", "模组配置预设实体"
        # 6) AI 新引入且无来源依据 → 待确认
        return "pending", "AI 新引入且暂无来源依据（待确认）"

    def _check_success_this_round(self, ctx: ModuleContext) -> bool:
        """本轮是否有规则引擎检定成功。

        判定单源化：
        ① 首选 `attr_gate.checks_this_round` 本轮登记表（含 note_resume 提前登记的
           骰点检定）：任一 success=True 即 True；登记表在场即单源——有登记但全失败
           则 False，不再回看事件（防两源打架）。
        ② 无登记（门禁/严格提交都关、旧档）才回退事件解析：先剥 detail 末尾括号段
           再取等级词。骰点结果事件落在**交棒轮**（上一轮）且带交棒尾标——本轮工具
           依据就是它，按尾标认领；其余轮次的事件不越界计入。
        """
        try:
            checks = attr_gate.checks_this_round(ctx.state)
        except Exception:
            checks = []
        if checks:
            return any(bool(c.get("success")) for c in checks)
        cur = ctx.state.get_round()
        for ev in ctx.state.get_events(limit=24):
            action = ev.get("action", "")
            detail = str(ev.get("detail", "") or "")
            if not (action.endswith("检定") and detail):
                continue
            rnd = ev.get("round")
            if rnd != cur and not (
                    _HANDOFF_DETAIL_MARK in detail and rnd == cur - 1):
                continue
            if detail_level_word(detail) in SUCCESS_LEVELS_OK:
                return True
        return False

    @staticmethod
    def _name_in_records(ctx: ModuleContext, name: str, builder=None) -> bool:
        if builder is not None:
            temp = builder.get_data("extraction", "temp", []) or []
            if any(name in t.get("text", "") for t in temp):
                return True
            contents = builder.get_data("extraction", "contents", {}) or {}
            return any(name in json.dumps(c, ensure_ascii=False)
                       for c in contents.values())
        temp = ctx.state.get_data("extraction", "temp", []) or []
        if any(name in t.get("text", "") for t in temp):
            return True
        contents = ctx.state.get_data("extraction", "contents", {}) or {}
        return any(name in json.dumps(c, ensure_ascii=False) for c in contents.values())

    # ======================================================
    # 待确认实体（mark_pending / upgrade_pending / 冲突）
    # ======================================================
    def _mark_pending(self, ctx: ModuleContext, name: str, etype: str, brief: str,
                      builder=None) -> str:
        """写入待确认实体（temp_counter / temp）。

        提案态（传入 builder）：读写与轮次只经 builder（不碰已提交 StateStore）；
        无 builder 旧路径保留。两路 temp_id/字段/计数语义一致。
        """
        if builder is not None:
            temp = builder.get_data("extraction", "temp", []) or []
            n = int(builder.get_data("extraction", "temp_counter", 0) or 0) + 1
            builder.set_data("extraction", "temp_counter", n)
            temp_id = f"temp_{n}"
            temp.append({"id": temp_id, "round": builder.scope.round_no,
                         "kind": "pending_entity",
                         "name": name, "etype": etype, "brief": brief,
                         "status": "pending", "refs": 0})
            builder.set_data("extraction", "temp", temp)
            return temp_id
        temp = ctx.state.get_data("extraction", "temp", []) or []
        n = int(ctx.state.get_data("extraction", "temp_counter", 0) or 0) + 1
        ctx.state.set_data("extraction", "temp_counter", n, source=self.name)
        temp_id = f"temp_{n}"
        temp.append({"id": temp_id, "round": ctx.state.get_round(), "kind": "pending_entity",
                     "name": name, "etype": etype, "brief": brief,
                     "status": "pending", "refs": 0})
        ctx.state.set_data("extraction", "temp", temp, source=self.name)
        return temp_id

    def _try_upgrade(self, ctx: ModuleContext, name: str, builder=None) -> None:
        """引用达标且无冲突 → 升级为正式实体；冲突 → 标记并经总线通知（KP 发言模块后置）。

        提案态（传入 builder）：extraction temp/conflicts/contents 读写、实体查找、
        create_entity/add_tag/append_event 与 _record_appearance 只经 builder
        （不碰已提交 StateStore）；无 builder 旧路径逐字保留。
        """
        cfg = TUNABLE["structured_extraction"]
        round_no = (builder.scope.round_no if builder is not None
                    else ctx.state.get_round())
        if builder is not None:
            temp = builder.get_data("extraction", "temp", []) or []
        else:
            temp = ctx.state.get_data("extraction", "temp", []) or []
        for entry in temp:
            if entry.get("kind") != "pending_entity" or entry.get("name") != name:
                continue
            if entry.get("status") == "conflict":
                continue
            if entry.get("refs", 0) < cfg["upgrade_references"]:
                continue
            existing = (builder.find_entity_by_name(name) if builder is not None
                        else ctx.state.find_entity_by_name(name))
            if existing is not None:  # 冲突：同名实体已在状态存储
                entry["status"] = "conflict"
                if builder is not None:
                    builder.set_data("extraction", "temp", temp)
                    conflicts = builder.get_data("extraction", "conflicts", []) or []
                else:
                    ctx.state.set_data("extraction", "temp", temp, source=self.name)
                    conflicts = ctx.state.get_data("extraction", "conflicts", []) or []
                # 冲突落账本（消费方=entity_whitelist）。
                # 只记录客观事实（name/temp_id/entity_id/round/status=open/at），不自动消解、
                # 不改原广播/隐藏指令/trace；extraction 已在类 reads/writes 内，无新模块/新类型。
                conflicts.append({
                    "name": name, "temp_id": entry["id"], "entity_id": existing["id"],
                    "round": round_no, "status": "open",
                    "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                })
                if builder is not None:
                    builder.set_data("extraction", "conflicts", conflicts)
                else:
                    ctx.state.set_data("extraction", "conflicts", conflicts, source=self.name)
                ctx.bus.route({"from": self.name, "to": "*", "type": "entity_conflict",
                               "payload": {"name": name, "temp_id": entry["id"],
                                           "entity_id": existing["id"]}})
                # 冲突事实照旧落账 + 广播 + trace；
                # 只不再向 KP 注「请在叙事中澄清」这类写工具时代的指令。
                if not bool(getattr(config, "KP_READONLY", False)):
                    ctx.ai.inject_hidden_instruction(
                        f"【提取冲突】待确认实体「{name}」与已登记实体 {existing['id']} 撞名："
                        f"请在叙事中自然澄清两者关系（同一人/重名/误会）。", priority=2)
                ctx.bus.trace(self.name, "conflict", f"{name} ↔ {existing['id']}")
                continue
            # 地点准入（P2b）：pending place 转正读取既有 place_type；仅
            # region/site/room 可转正为 resident place。缺类型/unknown/
            # micro/threshold 不转正（保持 pending，不半写）。显式 0 回退旧路径。
            if (entry.get("etype") == "place"
                    and entity_scan.place_admission_enabled()):
                _pt_ok, _pt_reason = entity_scan.place_admission_decision(
                    entry.get("place_type"))
                if not _pt_ok:
                    ctx.bus.trace(
                        self.name, "place_admission_skipped",
                        f"[{entry['id']}] {name}（{_pt_reason}）")
                    continue
            # 性格池一抽定终身——pending 转正那一刻，与位置字段同步（下方 _loc_write 同段）
            _data: dict = {"core": {"name": name, "brief": entry.get("brief", "")}}
            if entry.get("etype") == "npc":
                _data["personality_seed"] = draw_seed(round_no)
            if builder is not None:
                _etype = entry.get("etype", "unknown")
                ent_id = builder.create_entity(_etype, _data)
                # 转正成功 → 补写世界级实体地基（与直接登记路径同一 payload/同一
                # 写口）。依据：分工原则（程序只落「该实体已存在」这一客观事实，
                # 不判叙事）/ 唯一写口（builder.write_foundation 进同一提交口）/
                # 剃刀（复用既有 write_foundation 与 payload 形状，不新增类型/op/层）。
                # 与直接登记路径同口径：仅世界级实体 item/npc/place（unknown 不写）。
                if _etype in ("item", "npc", "place"):
                    builder.write_foundation(
                        f"entity:{ent_id}",
                        {"name": name, "type": _etype,
                         "brief": entry.get("brief", ""), "round": round_no})
                builder.add_tag(ent_id, "待确认转正")
                temp.remove(entry)
                builder.set_data("extraction", "temp", temp)
                # 挂在待确认 ID 上的内容记录改挂正式实体
                contents = builder.get_data("extraction", "contents", {}) or {}
                for c in contents.values():
                    if c["entity_id"] == entry["id"]:
                        c["entity_id"] = ent_id
                builder.set_data("extraction", "contents", contents)
                # 事件 detail 用登记名，不把提案临时 ID 写进已提交事件账本。
                builder.append_event("结构化提取", name, "待确认转正",
                                     f"{entry['id']} → {name}")
                ctx.bus.trace(self.name, "upgrade",
                              f"[{entry['id']}] {name} → {ent_id}（引用达标）")
                # pending 转正那一刻 → 统一出现事件（与直登/同名确认同一入口）：
                # 同事务写 placement + npc_location；无当前场景 → unknown（不冒充 present）。
                if entry.get("etype") == "npc":
                    self._record_appearance(ctx, ent_id, builder=builder)
                continue
            _etype = entry.get("etype", "unknown")
            ent_id = ctx.state.create_entity(_etype, _data, source=self.name)
            # 转正成功 → 补写世界级实体地基（与直接登记路径同一 payload/同一
            # 写口）。依据：分工原则（程序只落「该实体已存在」这一客观事实，
            # 不判叙事）/ 唯一写口（StateStore.write_foundation 公开写口）/
            # 剃刀（复用既有 write_foundation 与 payload 形状，不新增类型/op/层）。
            # 与直接登记路径同口径：仅世界级实体 item/npc/place（unknown 不写）。
            if _etype in ("item", "npc", "place"):
                ctx.state.write_foundation(
                    f"entity:{ent_id}",
                    {"name": name, "type": _etype,
                     "brief": entry.get("brief", ""), "round": round_no},
                    source=self.name)
            ctx.state.add_tag(ent_id, "待确认转正", source=self.name)
            temp.remove(entry)
            ctx.state.set_data("extraction", "temp", temp, source=self.name)
            # 挂在待确认 ID 上的内容记录改挂正式实体
            contents = ctx.state.get_data("extraction", "contents", {}) or {}
            for c in contents.values():
                if c["entity_id"] == entry["id"]:
                    c["entity_id"] = ent_id
            ctx.state.set_data("extraction", "contents", contents, source=self.name)
            ctx.state.append_event("结构化提取", name, "待确认转正", f"{entry['id']} → {ent_id}")
            ctx.bus.trace(self.name, "upgrade", f"[{entry['id']}] {name} → {ent_id}（引用达标）")
            # pending 转正那一刻 → 统一出现事件（与直登/同名确认同一入口）：
            # 同事务写 placement + npc_location；无当前场景 → unknown（不冒充 present）。
            if entry.get("etype") == "npc":
                self._record_appearance(ctx, ent_id)

    # ======================================================
    # NPC 位置字段（唯一写路径；账本语义=最后已知位置，默认一直在）
    # ======================================================
    def _loc_write(self, ctx: ModuleContext, npc_id: str, status: str, place: str = "",
                   builder=None) -> None:
        """写/重置 npc_location 记录（status: present|nearby|unknown）。
        独立类型自有键空间，不动 world_foundation（与地基平级不混入）。
        提案态传入 builder 时读/写/轮次只经 builder（不碰已提交 StateStore）；
        无 builder（默认）保持旧直接写路径。"""
        if builder is not None:
            locs = builder.get_data("npc_location", "locations", {}) or {}
            rec = locs.get(npc_id) or {}
            rec.update({"npc_id": npc_id, "status": status,
                        "last_known_place": place or rec.get("last_known_place", ""),
                        "last_updated_round": builder.scope.round_no})
            locs[npc_id] = rec
            builder.set_data("npc_location", "locations", locs)
            return
        locs = ctx.state.get_data("npc_location", "locations", {}) or {}
        rec = locs.get(npc_id) or {}
        rec.update({"npc_id": npc_id, "status": status,
                    "last_known_place": place or rec.get("last_known_place", ""),
                    "last_updated_round": ctx.state.get_round()})
        locs[npc_id] = rec
        ctx.state.set_data("npc_location", "locations", locs, source=self.name)

    # ======================================================
    # 统一出现事件（placement + npc_location 同事务写）
    # ======================================================
    # 依据宪法分工原则：程序只落「登记 / 转正 / 同名确认这一刻该实体是否在当前场景」
    # 这条客观事实；「之后谁去哪」仍归 AI（AI 判断权保留：引擎不预判、不接管）。
    # 剃刀：三个挂点共用这一个入口，只写 NPC；item / place / unknown 不猜——
    # item 的所在由 AI 叙事 / 后续扫描给出，place 自己就是场景（坐标是 parent_id）。
    # 有序度：无当前场景 → unknown（不冒充 present）；已有坐标不覆盖（只补空）；
    # 写失败 → 事务回滚、不半写，再显式落 unknown（不留「无记录=默认 present」的假象）。
    def _current_scene_place_id(self, ctx: ModuleContext, builder=None) -> str:
        """当前场景的 place 实体 id：`clock.now.place` 按「id / 精确名」解析。

        只认已登记的 place 实体；无 clock、无地点、对不上 → ""（不猜别处）。
        纯读取，不写状态。提案态（传入 builder）clock / 实体读取走 builder 读己写。
        """
        try:
            now = ((builder.get_data("clock", "now", {})
                    if builder is not None
                    else ctx.state.get_data("clock", "now", {})) or {})
        except Exception:      # noqa: BLE001 - 只读防呆：读不到按「无当前场景」
            return ""
        place = str(now.get("place") or "").strip() if isinstance(now, dict) else ""
        if not place:
            return ""
        if builder is not None:
            ent = builder.get_entity(place) or builder.find_entity_by_name(place)
        else:
            ent = ctx.state.get_entity(place) or ctx.state.find_entity_by_name(place)
        if not isinstance(ent, dict) or str(ent.get("type") or "") != "place":
            return ""
        return str(ent.get("id") or "")

    def _record_appearance(self, ctx: ModuleContext, ent_id: str, builder=None) -> None:
        """统一出现事件：一次调用、同一 StateStore 事务，写两张投影。

        有当前场景：`set_placement(scene_id)` 只补空 + `_loc_write(present, place=场景名)`；
        无当前场景：不写 placement + `_loc_write(unknown, place="")`（不冒充 present）。
        两写在同一个 ``state.transaction()`` 内：任一失败 → 整体回滚，不半写。
        回滚后再显式落 unknown——位置账本缺省语义是「无记录 = present」，
        不显式改写会留下「placement 写失败但仍在场」的假象。

        提案态（传入 builder）：placement / npc_location 写与场景读只经 builder
        （不碰已提交 StateStore）；无 builder 旧路径逐字保留。
        """
        if builder is not None:
            scene_id = self._current_scene_place_id(ctx, builder=builder)
            scene_name = ""
            if scene_id:
                _sent = builder.get_entity(scene_id) or {}
                _core = ((_sent.get("data") or {}).get("core") or {})
                scene_name = str(_core.get("name") or "")
            try:
                if scene_id:
                    _ent = builder.get_entity(ent_id) or {}
                    _pl = (((_ent.get("data") or {}) if isinstance(_ent, dict)
                            else {}).get("placement") or {})
                    if not str((_pl or {}).get("scene_id") or ""):
                        builder.set_placement(ent_id, scene_id=scene_id)
                    self._loc_write(ctx, ent_id, "present", place=scene_name,
                                    builder=builder)
                else:
                    self._loc_write(ctx, ent_id, "unknown", place="", builder=builder)
            except Exception as exc:    # noqa: BLE001 - 出现事件失败不阻断登记/转正
                try:
                    self._loc_write(ctx, ent_id, "unknown", place="", builder=builder)
                except Exception:       # noqa: BLE001 - 兜底不阻断调用方
                    pass
                ctx.bus.trace(self.name, "npc_location",
                              f"[{ent_id}] 出现事件回滚：{type(exc).__name__}: "
                              f"{str(exc)[:60]} → unknown（不写 present）")
                return
            if scene_id:
                ctx.bus.trace(self.name, "npc_location",
                              f"[{ent_id}] present @ {scene_name}"
                              f"（placement.scene_id={scene_id}）")
            else:
                ctx.bus.trace(self.name, "npc_location",
                              f"[{ent_id}] 无当前场景 → unknown（不冒充 present）")
            return
        scene_id = self._current_scene_place_id(ctx)
        scene_name = ""
        if scene_id:
            _sent = ctx.state.get_entity(scene_id) or {}
            _core = ((_sent.get("data") or {}).get("core") or {})
            scene_name = str(_core.get("name") or "")
        try:
            with ctx.state.transaction():
                if scene_id:
                    cur = entity_model.get_placement(ctx.state, ent_id)
                    if not str(cur.get("scene_id") or ""):
                        entity_model.set_placement(ctx.state, ent_id, scene_id=scene_id)
                    self._loc_write(ctx, ent_id, "present", place=scene_name)
                else:
                    self._loc_write(ctx, ent_id, "unknown", place="")
        except Exception as exc:        # noqa: BLE001 - 出现事件失败不阻断登记/转正
            # 事务已回滚（两写都没留下）→ 显式 unknown，杜绝「present + 空坐标」和
            # 「无记录=默认 present」两种假在场；账本也写不了时只留 trace。
            try:
                self._loc_write(ctx, ent_id, "unknown", place="")
            except Exception:           # noqa: BLE001 - 兜底不阻断调用方
                pass
            ctx.bus.trace(self.name, "npc_location",
                          f"[{ent_id}] 出现事件回滚：{type(exc).__name__}: "
                          f"{str(exc)[:60]} → unknown（不写 present）")
            return
        if scene_id:
            ctx.bus.trace(self.name, "npc_location",
                          f"[{ent_id}] present @ {scene_name}"
                          f"（placement.scene_id={scene_id}）")
        else:
            ctx.bus.trace(self.name, "npc_location",
                          f"[{ent_id}] 无当前场景 → unknown（不冒充 present）")

    # ======================================================
    # 每轮流程
    # ======================================================
    @staticmethod
    def _hook_proposal(ctx: ModuleContext):
        """当前 on_round_end 钩子绑定的提案 builder（无 → None）。

        开关 0 / 无作用域 / 旧假 AI 无访问口 → None（走旧直接路径）。
        依据：开关法（关态旧路径）/ 通信墙（只经 ctx.ai 访问口）/ 剃刀
        （复用 S4/S5 钩子通道，不新增构造层）。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        cfg = TUNABLE["structured_extraction"]
        self._count_this_round = 0
        self._departs_this_round = 0
        self._contents_this_round = 0
        self._player_input = (text or "")[:500]
        # 意图路由门控：INTENT_ROUTER=1（缺省）时记录本轮 route（仅内存，不写 state）；
        # 显式 0 不 import、不调用、不记录（旧路径不变）。轮末由 on_round_end 消费。
        self._round_route = None
        if intent_router_enabled():
            try:
                from coc.intent_router import route_intent
                self._round_route = route_intent(text)
            except Exception as e:      # noqa: BLE001 - 路由失败照常处理（有序度）
                try:
                    round_no = int(getattr(ctx, "round_no", 0) or 0)
                    ctx.bus.trace(self.name, "intent_router_gate",
                                  f"round={round_no} router_failed "
                                  f"{type(e).__name__}: {e}（照常处理）")
                except Exception:       # noqa: BLE001 - trace 不可用也不抛
                    pass

        # KP 只读化：
        # 写工具退场（KP_READONLY=1）时不再向 KP 注入任何
        # 「写工具/提取协议/硬性提取」指令——入册改由程序侧从草稿抽取
        # （entity_scan/entity_intake/reference_resolver/change_recheck/fact_commit），
        # KP 只叙事 + 只读查旧记录（gen__query_his）。开关缺省 0 → 旧注入面逐字不变。
        if config.kp_write_tools_off():
            return

        # ---- 硬性提取·事前触发（第一级：程序检测关键词，无例外）----
        # 物品获取由程序侧既有触发面（take_intent/kp_reconcile/event_apply）
        # 汇入 inventory 唯一写面；不再向 KP 注入「调用 acquire_item」的指令。
        if re.search(cfg["content_words"], text):
            ctx.ai.inject_hidden_instruction(
                "【硬性提取】本行动涉及可追踪信息（地址/密码/日期等）："
                "在叙事中自然写清即可（后台会记录）。", priority=2)
        if re.search(r"前往|进入|到达|走进|来到|赶去", text):
            ctx.ai.inject_hidden_instruction(
                "【硬性提取】玩家正在移动：到达新地点在叙事中自然写出即可"
                "（地点实体由后台自动登记）。",
                priority=3)

        # ---- 通信协议总则 + 档案注入 ----
        # 触发面记录，叙事中自然写出即可）。
        ctx.ai.inject_hidden_instruction(
            "【提取协议】新具名实体（NPC/物品/地点）在叙事中自然写出即可，后台会自动登记；"
            "可追踪内容在叙事中写清即可（后台会记录）；可疑细节→gen__note_temp。"
            "叙事中首次命名的具名地点（旅店/店铺/街区等，含开场即身处其中）无需手工登记；"
            "无名但会再出场的 NPC 先 gen__note_temp 记特征，待叙事命名后由后台登记。"
            "工具返回 rejected = 该事未发生，叙事中不得保留；pending = 可提及但不得作为确定事实。",
            priority=4)
        self._inject_archive(ctx)

        # ---- 待确认实体：玩家输入**不**计入引用 ----
        # 输入没有事实裁决权：pending 的 refs 只由 KP 叙事（on_round_end 的 ai_text）计数。

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        cfg = TUNABLE["structured_extraction"]
        _kp_ro = config.kp_write_tools_off()
        # 提案态：开关 1 + 作用域 open 时钩子通道绑定提案捕捉器（写只进 ops）；
        # 无提案捕捉器（开关 0 / 无作用域 / 旧假 AI 无访问口）旧直接路径逐字保留。
        # 依据：开关法（关态旧路径）/ 分工原则（程序只落客观事实，不判剧情）/
        # AI 判断权保留（钩子只产提案，统一提交，不预判叙事）/
        # 有序度（失败走既有提交回滚，不半写）/ 剃刀（复用 S4/S5 通道与既有 op）/
        # 盲 AI（提示词 / schema / 返回不改）。
        _hook = self._hook_proposal(ctx)
        _hook_round = (_hook.scope.round_no if _hook is not None
                       else ctx.round_no)
        # 意图路由门控：INTENT_ROUTER=1 且本轮路由仅 meta → 跳过「待确认/内容处理」
        # （待确认实体叙事引用计数 + 升级判定，含转正时挂在待确认 ID 上的内容记录改挂）；
        # 其他模式照常；显式 0 不调路由、不跳（旧路径不变）。路由取 on_player_input
        # 的本轮内存记录，消费后清空（仅本轮有效）。
        _route_result = self._round_route
        self._round_route = None
        _skip_meta = (intent_router_enabled()
                      and _intent_route_is_meta_only(_route_result))
        if _skip_meta:
            try:
                _modes = ",".join(_intent_route_modes(_route_result))
                ctx.bus.trace(self.name, "intent_router_gate",
                              f"round={getattr(ctx, 'round_no', 0)} skipped "
                              f"modes={_modes} reason=only_meta")
            except Exception:       # noqa: BLE001 - trace 不可用也不阻断轮末
                pass
        if not _skip_meta:
            # ---- 待确认实体：叙事提及计入引用 + 升级判定 ----
            if _hook is not None:
                self._count_references(ctx, ai_text, builder=_hook)
                temp = _hook.get_data("extraction", "temp", []) or []
                for entry in list(temp):
                    if entry.get("kind") == "pending_entity" and entry.get("status") == "pending":
                        self._try_upgrade(ctx, entry["name"], builder=_hook)
            else:
                self._count_references(ctx, ai_text)
                temp = ctx.state.get_data("extraction", "temp", []) or []
                for entry in list(temp):
                    if entry.get("kind") == "pending_entity" and entry.get("status") == "pending":
                        self._try_upgrade(ctx, entry["name"])
        # ---- 最近交流轮扫描（状态账本键；机械字符串扫描，_count_references 同款）----
        # 状态信号红线：只记录事实（哪轮叙事提及过），零场景类型判断；只更新已有
        # locs 记录（转正/直登必建记录），无记录 NPC 不动（不触碰位置行节奏语义）；
        # 改状态不改池：本段只写 last_interact_round，personality_seed 全库零回写。
        if _hook is not None:
            _locs = _hook.get_data("npc_location", "locations", {}) or {}
            _scan_entities = _hook.list_entities()
        else:
            _locs = ctx.state.get_data("npc_location", "locations", {}) or {}
            _scan_entities = ctx.state.list_entities()
        _touched = False
        for _e in _scan_entities:
            if _e["type"] != "npc" or _e.get("scene_only"):
                continue
            _nm = _e["data"]["core"].get("name")
            _rec = _locs.get(_e["id"])
            if _nm and _nm in (ai_text or "") and _rec is not None:
                _rec["last_interact_round"] = _hook_round
                _touched = True
        if _touched:
            if _hook is not None:
                _hook.set_data("npc_location", "locations", _locs)
            else:
                ctx.state.set_data("npc_location", "locations", _locs, source=self.name)
        # ---- 临时记忆到期清除（按 temp_ttl_rounds 轮数上限）----
        if _hook is not None:
            temp = _hook.get_data("extraction", "temp", []) or []
        else:
            temp = ctx.state.get_data("extraction", "temp", []) or []
        keep = [t for t in temp if _hook_round - t.get("round", 0) <= cfg["temp_ttl_rounds"]]
        if len(keep) != len(temp):
            if _hook is not None:
                _hook.set_data("extraction", "temp", keep)
            else:
                ctx.state.set_data("extraction", "temp", keep, source=self.name)
            ctx.bus.trace(self.name, "expire", f"清除 {len(temp) - len(keep)} 条过期临时记忆")

        # ---- 硬性提取·事后核对（第一级：检定成功/物品/NPC 命名，漏登记 → 按语义补记）----
        # KP 只读化：写工具退场
        # （KP_READONLY=1）时 KP 已无写工具，补登记指令只会在 KP 侧
        # 指向不存在的工具（且把「登记」话术塞回提示词），整段跳过。
        # 状态记账（引用计数 / 位置账本 / 临时记忆到期 / 名称审计清空）仍照旧。
        # 第四批：gen__register_entity 已从 KP 菜单退役，实体/地点登记由后台
        # entity_scan 自动完成；此处不再要求 KP 手工调用登记工具。
        if not _kp_ro:
            registered_any = any(
                tc.get("name") in ("gen__register_entity", "gen__register_clue", "gen__acquire_item")
                and (tc.get("result", {}) or {}).get("registered", (tc.get("result", {}) or {}).get("allowed"))
                for tc in tool_calls)
            check_ok = self._check_success_this_round(ctx)
            if check_ok and not registered_any:
                ctx.ai.inject_hidden_instruction(
                    "【硬性提取·补登记】上轮检定成功，发现尚未结构化。实体、线索与"
                    "可追踪内容由后台从叙事自动记录；照常叙事即可。",
                    priority=2)
                ctx.bus.trace(self.name, "hard", "检定成功但未登记 → 已注入补登记指令")
            # AI 给 NPC 命名 → 后台自动登记（扫描叙事命名模式）
            # 捕获链为模块级纯函数 match_npc_naming
            # （空格失配 + 捕获污染停止符/尾缀剥离）
            if _hook is not None:
                _known_ents = _hook.list_entities()
                _known_pending = {
                    t["name"] for t in (_hook.get_data("extraction", "temp", []) or [])
                    if t.get("kind") == "pending_entity"}
            else:
                _known_ents = ctx.state.list_entities()
                _known_pending = {
                    t["name"] for t in (ctx.state.get_data("extraction", "temp", []) or [])
                    if t.get("kind") == "pending_entity"}
            cand = match_npc_naming(ai_text or "", cfg["npc_naming_pattern"])
            if cand:
                known = {e["data"]["core"].get("name", "") for e in _known_ents}
                known |= _known_pending
                known |= {pc["data"]["core"]["name"] for pc in _known_ents if pc["type"] == "pc"}
                if cand and cand not in known:
                    ctx.ai.inject_hidden_instruction(
                        f"【提取·NPC 命名】上轮叙事给 NPC 命名「{cand}」；"
                        f"后台会自动登记（无需手工登记）。", priority=2)
                    ctx.bus.trace(self.name, "hard", f"NPC 命名漏登记：{cand}")

            # ---- 已出场 NPC 提前登记：叙事中出现未登记 NPC 指称 → 提醒下轮登记 ----
            # 泛称/身份词（老板娘、守灯塔的老人等）首次出场即提醒，避免 NPC 出场多轮仍无档案；
            # 已命名 → 后台自动登记；未命名 → 提醒 note_temp 记特征。
            known_names = {e["data"]["core"].get("name", "") for e in _known_ents}
            known_names |= _known_pending
            if _hook is not None:
                mentions = _hook.get_data("extraction", "npc_mentions", {}) or {}
            else:
                mentions = ctx.state.get_data("extraction", "npc_mentions", {}) or {}
            new_refs = []
            for m2 in re.finditer(cfg["npc_reference_pattern"], ai_text or ""):
                ref = m2.group(0)
                if ref in known_names or ref in mentions:
                    continue
                mentions[ref] = {"first_round": _hook_round}
                new_refs.append(ref)
            if new_refs:
                if _hook is not None:
                    _hook.set_data("extraction", "npc_mentions", mentions)
                else:
                    ctx.state.set_data("extraction", "npc_mentions", mentions, source=self.name)
                for ref in new_refs[:2]:
                    ctx.ai.inject_hidden_instruction(
                        f"【NPC 提前登记】出现未登记 NPC 指称「{ref}」。若会继续出场："
                        f"已命名 → 在叙事中自然使用即可，后台会自动登记（无需手工登记）；"
                        f"尚未命名 → 先用 gen__note_temp 记录特征。", priority=3)
                    ctx.bus.trace(self.name, "npc_ref", f"新 NPC 指称出场：{ref}")

            # ---- 名称一致性审计（登记名与叙事用名脱节 → 玩家看到的称呼与档案不一致）----
            # 本轮新登记/待确认的名字若未进入叙事，则提示下轮自然采用登记名统一称呼；
            # 叙事已使用则不骚扰（自然使用导向，不强制每轮复读）。计数已在 _count_references 完成。
            unstated = [nm for nm in self._names_this_round if nm not in (ai_text or "")][:3]
            for nm in unstated:
                ctx.ai.inject_hidden_instruction(
                    f"【提取】本轮新登记/待确认「{nm}」尚未在叙事中出现。"
                    f"后续叙事提及它时，请自然使用登记名「{nm}」统一称呼"
                    f"（自然融入行文即可）。", priority=3)
                ctx.bus.trace(self.name, "audit", f"登记名未入叙事：{nm}")
        self._names_this_round = []

        # ---- 世界级实体写入地基（单一事实来源）----
        for tc in tool_calls:
            res = tc.get("result", {}) or {}
            if tc.get("name") == "gen__register_entity" and res.get("registered") and res.get("entity_id", "").startswith(("item", "npc", "place")):
                if _hook is not None:
                    ent = _hook.get_entity(res["entity_id"])
                else:
                    ent = ctx.state.get_entity(res["entity_id"])
                if ent and not ent.get("scene_only"):
                    _found = {"name": ent["data"]["core"].get("name"), "type": ent["type"],
                              "brief": ent["data"]["core"].get("brief", ""), "round": _hook_round}
                    if _hook is not None:
                        _hook.write_foundation(f"entity:{res['entity_id']}", _found)
                    else:
                        ctx.state.write_foundation(
                            f"entity:{res['entity_id']}", _found, source=self.name)

    # ======================================================
    # 档案注入（待确认名单 + 内容档案 → 状态层）
    # ======================================================
    def _inject_archive(self, ctx: ModuleContext) -> None:
        temp = ctx.state.get_data("extraction", "temp", []) or []
        pend = [t for t in temp if t.get("kind") == "pending_entity" and t.get("status") == "pending"]
        notes = [t for t in temp if t.get("kind") != "pending_entity"][-4:]
        contents = ctx.state.get_data("extraction", "contents", {}) or {}
        lines = []
        if pend:
            # 自然语序：{名}（被提 N 次）——去内部 id（未注册实体 id 对 AI 零用途：
            # 挂靠工具全拒收）＝盲 AI 同向；「被提 N 次」= AI 叙事提及计数
            # （_count_references 唯一入口=on_round_end 的 ai_text；玩家输入不计）；
            # content_type 英文枚举直出、多条连接符保留「；」。行头括注与
            # 【提取协议】口径呼应不动。
            plist = "；".join(f"{t['name']}（被提 {t.get('refs', 0)} 次）"
                              for t in pend[-4:])
            lines.append(f"待确认实体（可提及、不得作为确定事实）: {plist}")
        # 内容行：- {名}·{类型}：{内容}（去数据库记录风方括号）。
        # 注入上限 6（config.TUNABLE 无对应参数，故写代码常量）。
        # 兜底：全量档案经 gen__query_content 按需可查，砍可见量不丢信息；
        # brief/线索板不裁剪（无查询兜底，砍了永久失去）。
        lines += [f"- {c['entity_name']}·{c['content_type']}：{c['content_data']}"
                  for c in list(contents.values())[-6:]]
        if notes:
            lines.append("临时记忆: " + "；".join(t["text"] for t in notes))
        if lines:
            ctx.ai.inject_context("state", "【提取档案】\n" + "\n".join(lines), priority=3)

    def _count_references(self, ctx: ModuleContext, text: str,
                          builder=None) -> None:
        """待确认实体引用计数：只由 on_round_end(ctx, ai_text) 调用。

        玩家输入不参与计数——输入没有事实裁决权，pending 转正只认 KP 叙事提及。
        提案态（传入 builder）：temp 读写只经 builder（不碰已提交 StateStore）；
        无 builder 旧路径保留。
        """
        if not text:
            return
        if builder is not None:
            temp = builder.get_data("extraction", "temp", []) or []
        else:
            temp = ctx.state.get_data("extraction", "temp", []) or []
        changed = False
        for t in temp:
            if t.get("kind") == "pending_entity" and t.get("status") == "pending" \
                    and t.get("name") and t["name"] in text:
                t["refs"] = t.get("refs", 0) + 1
                changed = True
        if changed:
            if builder is not None:
                builder.set_data("extraction", "temp", temp)
            else:
                ctx.state.set_data("extraction", "temp", temp, source=self.name)
