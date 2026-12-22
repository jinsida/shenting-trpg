"""
可插拔模块：时间流管理·简化版
============================================
- 节拍器：按半时段推进（清晨/上午/下午/傍晚/夜间），颗粒度对应"半天或 2-3 小时"（待调优）
- 感应器：基于"实质行动"消耗时间——连续短行动不基于次数消耗时间
- 分工原则落地：AI 通过 advance_time 工具报告语义判断（substantial/brief），
  启发词只做提示与留痕（AI 未报告而启发词命中 → 只 trace，不程序兜底推进）
- 允许"无事发生"：短行动不推进时间，世界状态自然存在
- 通过 register_type 注册扩展类型 clock —— 演示"不修改主干"的状态扩展
"""
from __future__ import annotations

import copy
import re

from clock_text import extract_year, ui_time_line  # noqa: E402  （格式化单点出口；ai_time_line 归 fact_sheet。extract_year：旧档迁移抠年份，随迁移链自 session_manager 移入）
from config import TUNABLE  # noqa: E402
from engine import extract_route as _er  # noqa: E402  （统一提取-路由内核 v0）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）

MODULE_NAME = "time_flow"
WORLD_TIME_EVENT_TYPE = _er.WORLD_TIME_EVENT_TYPE
TIME_OP = "apply_time_action"
AI_TEMPERATURE = 0.0
AI_MAX_TOKENS = 192
AI_TIMEOUT = 30.0


# ---------------------------------------------------------------------------
# 旧档读时迁移链（SessionManager DI）
# 由时间流实例提供（逻辑与 _with_layers 同源、逐项幂等）；
# 由 default_services.build_session_migrations 装配、SessionManager(migrations=...)
# 消费：load 时按序执行、不回写原档（落档时自然带上新形态）。
# ---------------------------------------------------------------------------
def migrate_meta_mode(data: dict) -> dict:
    """旧档 meta 无 mode → 读出补 classic。

    mode 归叙述形态实例；旧档已有值不迁移。幂等：有值即 no-op。
    """
    data.setdefault("meta", {}).setdefault("mode", "classic")
    return data


def migrate_clock_date_desc(data: dict) -> dict:
    """旧档 clock.now 含 date_desc（硬编码绝对日期）→ 读出时转换。

    抽取四位年份 → year_note（抽不出=None）；season 补 None（旧档无此字段）；
    删除 date_desc。幂等：新结构无 date_desc 即 no-op（_load_session 每轮恢复
    快照场景天然安全，首次转换后 _save_session 落盘即新形态）。
    """
    try:
        _now = data["state"]["typed_data"]["clock"]["now"]
    except (KeyError, TypeError):
        _now = None
    if isinstance(_now, dict) and "date_desc" in _now:
        _now.setdefault("year_note", extract_year(_now.get("date_desc", "")))
        _now.setdefault("season", None)
        _now.pop("date_desc", None)
    return data


# 玩家输入明确询问时间上下文（年份/哪年/季节）时，只做字面问句预筛（程序客观层），
# 命中则注入叙事要求：把年份/季节直接写进本轮叙事（后台从 KP 输出抽取并锚定进
# clock）。不再声明工具义务——gen__note_time_context 已退出 KP 调用面。
_YEAR_QUERY_RE = re.compile(
    r"(?:哪一?年|哪年|几几年|什么年(?:份|代)?|年份|"
    r"问.{0,6}(?:哪一?年|什么年|年份))")
_SEASON_QUERY_RE = re.compile(
    r"(?:什么季节|啥季节|哪(?:一)?(?:个)?季节|"
    r"季节(?:是|呢|吗)|问.{0,6}季节|季节.{0,3}[？?])")


def _asks_time_context(text: str) -> bool:
    """玩家输入是否明确询问年份/哪年/季节（只做问句字面预筛）。"""
    s = str(text or "")
    if not s:
        return False
    return bool(_YEAR_QUERY_RE.search(s) or _SEASON_QUERY_RE.search(s))


# ============================================================
# Phase 4：world.time（KP 输出 fact_proposal）→ 提交阶段 time writer
# ============================================================
# 分工原则：AI 从 KP 叙事里判断时间消耗（schema/抽取），程序只校验引文与
# 规则并在提交阶段落盘；AI 判断权保留：程序不预判本轮耗时、不凭玩家输入
# 造时间事实；剃刀：复用 ProposalScope/commit_round，不新建第二套时间流水线。
def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _round_of(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _time_written_in_round(state, round_no: int) -> bool:
    """同轮是否已有时段推进事件（同轮幂等；只读）。"""
    r = _round_of(round_no)
    if state is None or r <= 0:
        return False
    try:
        getter = getattr(state, "get" + chr(95) + "events", None)
        rows = getter(limit=200) if callable(getter) else []
        for ev in (rows or []):
            if (str(ev.get("actor") or "") == "时间流"
                    and str(ev.get("target") or "") == "时钟"
                    and str(ev.get("action") or "") == "时段推进"
                    and _round_of(ev.get("round")) == r):
                return True
    except Exception:      # noqa: BLE001 - 只读防呆
        return False
    return False


def _time_proposal_exists(scope, round_no: int) -> bool:
    """本轮 scope 里是否已有未决的 world.time 事实提案。"""
    if scope is None:
        return False
    r = _round_of(round_no)
    try:
        return any(
            str(getattr(p, "event_type", "") or "") == WORLD_TIME_EVENT_TYPE
            and _round_of(getattr(p, "round_no", 0)) == r
            and str(getattr(p, "status", "") or "") in _tp.OPEN_PROPOSAL_STATUSES
            for p in (getattr(scope, "proposals", ()) or ()))
    except Exception:      # noqa: BLE001 - 坏对象按无提案
        return False


def _proposed_time_action(builder, round_no: int) -> str:
    """从本轮 scope 的 world.time 提案读 action_type（无 → ""）。"""
    if builder is None:
        return ""
    scope = getattr(builder, "scope", None)
    if scope is None:
        return ""
    r = _round_of(round_no)
    try:
        for p in (getattr(scope, "proposals", ()) or ()):
            if (str(getattr(p, "event_type", "") or "")
                    != WORLD_TIME_EVENT_TYPE):
                continue
            if _round_of(getattr(p, "round_no", 0)) != r:
                continue
            if str(getattr(p, "status", "") or "") \
                    not in _tp.OPEN_PROPOSAL_STATUSES:
                continue
            for op in (getattr(p, "ops", ()) or ()):
                if str((op or {}).get("op") or "") != TIME_OP:
                    continue
                report = (op or {}).get("report") or {}
                if isinstance(report, dict):
                    act = _text(report.get("action_type")).lower()
                    if act:
                        return act
    except Exception:      # noqa: BLE001 - 坏对象按无提案
        return ""
    return ""


def apply_write(state, round_no: int, report: dict, *, bus=None) -> dict:
    """提交阶段 time writer：唯一时间写入面（只由 commit_round 调用一次）。

    只经 StateStore 公开写口写 clock / event_log；brief 不推进；substantial
    推进 1 时段；long_travel 共 2 时段分两轮（travel_remaining 跨轮持久）；
    单轮最多由提案登记层保证一次。无 clock.now → 不写、不伪报。
    """
    r = _round_of(round_no)
    rep = report if isinstance(report, dict) else {}
    action = _text(rep.get("action_type")).lower()
    reason = _text(rep.get("reason"))
    out = {
        "round": r, "action_type": action, "reason": reason,
        "source": MODULE_NAME, "applied": False, "written": False,
        "advanced": False, "rejected": False, "note": "",
    }
    tf = TUNABLE["time_flow"]
    if action not in tuple(_er.WORLD_TIME_ACTIONS):
        out.update({"rejected": True, "reason_code": "action_type_invalid",
                    "note": "时间动作类型无效，时间未变化。"})
        return out
    if action == "long_travel" and not reason:
        out.update({
            "rejected": True, "reason_code": "long_travel_reason_missing",
            "note": "长距离移动需要叙事理由：请在 reason 中说明目的地与缘由后重新调用。",
        })
        return out
    try:
        now = state.get_data("clock", "now", None)
    except Exception:      # noqa: BLE001 - 只读防呆
        now = None
    if not isinstance(now, dict) or not now:
        out["note"] = "时间未变化。"
        return out
    try:
        remaining = int(state.get_data("clock", "travel_remaining", 0) or 0)
    except (TypeError, ValueError):
        remaining = 0
    if action == "brief":
        out["note"] = "短距离移动/连续短行动，不消耗时间。"
        out["travel_remaining"] = remaining
        if remaining > 0:
            out["note"] += "（注意：尚有一段未完成的长途旅途，请在后续轮次中继续。）"
        return out
    slots = tf["slots"]
    now = copy.deepcopy(now)
    idx = slots.index(now.get("slot")) if now.get("slot") in slots else 0
    if idx + 1 < len(slots):
        now["slot"] = slots[idx + 1]
    else:
        now["slot"] = slots[0]
        try:
            now["day"] = int(now.get("day", 1) or 1) + 1
        except (TypeError, ValueError):
            now["day"] = 2
    label = ("AI报告长距离移动: " if action == "long_travel"
             else "AI报告实质行动: ") + reason
    state.set_data("clock", "now", now, source=MODULE_NAME)
    state.append_event("时间流", "时钟", "时段推进",
                       f"第{now['day']}天 {now['slot']}（{label}）")
    out.update({
        "now": ui_time_line(now),
        "advanced": True, "written": True, "applied": True,
    })
    if action == "long_travel":
        if remaining > 0:
            state.set_data("clock", "travel_remaining", 0,
                           source=MODULE_NAME)
            out["travel_remaining"] = 0
            out["note"] = (f"长途旅行完成（共 {tf['long_travel_cost']} 时段，"
                           f"分两次推进）。")
        else:
            rem = int(tf["long_travel_cost"]) - 1
            state.set_data("clock", "travel_remaining", rem,
                           source=MODULE_NAME)
            out["travel_remaining"] = rem
            out["note"] = (
                f"长距离移动共消耗 {tf['long_travel_cost']} 时段：本轮已推进第 1 段"
                f"（单次行动最多 {int(tf.get('max_advance_per_round', 1))} 时段）。")
    else:
        note = "时间已推进一个时段。"
        if remaining > 0:
            rem = remaining - 1
            state.set_data("clock", "travel_remaining", rem,
                           source=MODULE_NAME)
            out["travel_remaining"] = rem
            note += "（途中顺带完成了此前长途旅行的剩余时段。）"
        else:
            out["travel_remaining"] = remaining
        out["note"] = note
    if bus is not None:
        try:
            bus.trace(MODULE_NAME, "advance",
                      f"时间推进 → 第{now['day']}天 {now['slot']}（{label}）")
        except Exception:      # noqa: BLE001 - trace 面零阻断
            pass
    return out


def _route_world_time(proposal, *, state=None, round_no: int = 0,
                      scope=None, kp_text: str = "", bus=None,
                      report: dict | None = None, **_kwargs) -> dict:
    """Router 的 world.time handler：只把 fact_proposal 登记进本轮 scope。

    gate（authority / action_type / 同轮幂等）在这里做；真正写时间由
    commit_round 在提交阶段调用 time writer 完成。
    """
    if not isinstance(proposal, _er.EventProposal):
        return {"applied": False, "written": False, "proposed": False,
                "reason": "not_proposal"}
    r = _round_of(round_no) or _round_of(getattr(scope, "round_no", 0))
    payload = (dict(proposal.payload)
               if isinstance(getattr(proposal, "payload", None), dict) else {})
    action = _text(payload.get("action_type")).lower()
    reason = _text(payload.get("reason"))
    quote = _text(getattr(proposal, "quote", ""))
    if action not in tuple(_er.WORLD_TIME_ACTIONS):
        return {"applied": False, "written": False, "proposed": False,
                "reason": "action_type_invalid"}
    if action == "long_travel" and not reason:
        return {"applied": False, "written": False, "proposed": False,
                "reason": "long_travel_reason_missing"}
    source = getattr(proposal, "source", None)
    source_kind = _text(getattr(source, "source_kind", ""))
    authority = _text(getattr(source, "authority", ""))
    if source_kind != "kp_output" or authority != "fact_proposal":
        return {"applied": False, "written": False, "proposed": False,
                "reason": "authority_denied"}
    if scope is None:
        return {"applied": False, "written": False, "proposed": False,
                "reason": "no_scope"}
    if _time_written_in_round(state, r):
        return {"applied": False, "written": False, "proposed": False,
                "reason": "round_idempotent", "idempotent": True}
    if _time_proposal_exists(scope, r):
        return {"applied": False, "written": False, "proposed": False,
                "reason": "already_proposed"}
    args = {"action_type": action, "reason": reason, "quote": quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=WORLD_TIME_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=WORLD_TIME_EVENT_TYPE, intent_id=f"time:{r}",
        args=args, writer=MODULE_NAME, call_seq=0,
        draft_text=_text(kp_text), idempotency_key_value=key,
        source_kind=source_kind, authority=authority,
        merge_key=(r, "time", "world"),
        event_type=WORLD_TIME_EVENT_TYPE)
    builder.add_evidence(quote)
    builder.apply_time_action({"action_type": action, "reason": reason,
                               "quote": quote, "round": r})
    prop = builder.build()
    scope.add_proposal(prop)
    return {"applied": False, "written": False, "proposed": True,
            "proposal_id": prop.proposal_id, "reason": "proposed",
            "source": MODULE_NAME, "event_type": WORLD_TIME_EVENT_TYPE,
            "action_type": action, "quote": quote}


async def extract_world_time(state, round_no: int, *, kp_text: str = "",
                             llm=None, bus=None, scope=None,
                             session_id: str = "") -> dict:
    """KP 输出后抽取 world.time（Source=kp_output / fact_proposal）。

    只读抽取 + Router 登记提案；不写 StateStore、不重试、不阻断本轮。
    """
    r = _round_of(round_no)
    kp = _text(kp_text)
    report = {
        "round": r, "event_type": WORLD_TIME_EVENT_TYPE, "triggered": False,
        "source": {}, "extraction": {}, "json_ok": False, "schema_ok": False,
        "quote_ok": False, "parse_error": "", "error": "", "raw_text": "",
        "proposal": None, "route": {}, "write": {}, "llm_calls": 0,
        "skipped": "",
    }
    if state is None or r <= 0:
        report["skipped"] = "no_state_or_round"
        report["write"] = {"applied": False, "written": False, "proposed": False,
                           "reason": "no_state_or_round"}
        return report
    if not kp:
        report["skipped"] = "empty_kp"
        report["write"] = {"applied": False, "written": False, "proposed": False,
                           "reason": "empty_kp"}
        return report
    if _time_written_in_round(state, r):
        report["skipped"] = "round_idempotent"
        report["write"] = {"applied": False, "written": False, "proposed": False,
                           "reason": "round_idempotent", "idempotent": True}
        return report
    if _time_proposal_exists(scope, r):
        report["skipped"] = "already_proposed"
        report["write"] = {"applied": False, "written": False, "proposed": False,
                           "reason": "already_proposed"}
        return report
    if llm is None:
        report["skipped"] = "no_llm"
        report["error"] = "no_llm"
        report["write"] = {"applied": False, "written": False, "proposed": False,
                           "reason": "no_llm"}
        return report
    source = _er.Source.kp_output(
        position="kp_narrative", round=r,
        session=_text(session_id) or _text(getattr(state, "session_id", "")),
        quote=kp,
        provenance={"module": MODULE_NAME, "schema": WORLD_TIME_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    context = {"narrative": kp, "kp_text": kp}
    try:
        extractor = getattr(_er, "extract" + chr(95) + "events")
        result = await extractor(
            llm, source, WORLD_TIME_EVENT_TYPE, context=context,
            timeout=AI_TIMEOUT, temperature=AI_TEMPERATURE,
            max_tokens=AI_MAX_TOKENS)
    except Exception as e:      # noqa: BLE001 - 抽取异常不阻断本轮
        report["error"] = f"extract_exception:{type(e).__name__}: {e}"
        report["write"] = {"applied": False, "written": False, "proposed": False,
                           "reason": "extract_exception"}
        return report
    report.update({
        "raw_text": result.raw,
        "json_ok": bool(result.json_ok),
        "schema_ok": bool(result.ok),
        "quote_ok": bool(result.quote_ok),
        "parse_error": _text(result.parse_error),
        "llm_calls": int(result.llm_calls or 0),
    })
    if result.error:
        report["error"] = _text(result.error)
    report["extraction"] = {
        "kernel": "engine.extract_route",
        "event_type": WORLD_TIME_EVENT_TYPE,
        "source_kind": source.source_kind,
        "authority": source.authority,
        "proposals": len(result.proposals),
        "llm_calls": int(result.llm_calls or 0),
    }
    proposal = next((p for p in (result.proposals or [])
                     if isinstance(p, _er.EventProposal)), None)
    if proposal is not None:
        report["triggered"] = True
        report["proposal"] = proposal.to_dict()
    if result.error or result.parse_error:
        if bus is not None:
            try:
                bus.trace(
                    MODULE_NAME, "time_schema_warn",
                    f"round={r} world.time 抽取未通过（{_text(result.error) or _text(result.parse_error)}）")
            except Exception:      # noqa: BLE001 - trace 面零阻断
                pass
    if proposal is None:
        report["write"] = {
            "applied": False, "written": False, "proposed": False,
            "reason": (_text(result.parse_error) or _text(result.error)
                       or "no_proposal"),
        }
        return report
    try:
        routed = _er.dispatch(
            proposal, state=state, round_no=r, scope=scope, kp_text=kp,
            bus=bus, report=report)
    except Exception as e:      # noqa: BLE001 - 路由异常不阻断本轮
        report["error"] = f"route_exception:{type(e).__name__}: {e}"
        report["route"] = {"ok": False, "event_type": WORLD_TIME_EVENT_TYPE,
                           "reason": report["error"]}
        report["write"] = {"applied": False, "written": False, "proposed": False,
                           "reason": "route_exception"}
        return report
    report["route"] = {
        "ok": bool(routed.ok), "event_type": _text(routed.event_type),
        "reason": _text(routed.reason),
    }
    if not routed.ok:
        report["write"] = {
            "applied": False, "written": False, "proposed": False,
            "reason": _text(routed.reason) or "route_denied",
        }
        if bus is not None:
            try:
                bus.trace(MODULE_NAME, "time_schema_warn",
                          f"round={r} world.time 路由拒绝"
                          f"（{report['write']['reason']}）")
            except Exception:      # noqa: BLE001
                pass
        return report
    report["write"] = (
        routed.result if isinstance(routed.result, dict) else
        {"applied": False, "written": False, "proposed": False,
         "reason": "handler_no_result"})
    return report


def _ensure_extract_route_registered() -> None:
    """把 world.time handler 注册进统一内核（schema 已由内核内置；幂等）。"""
    _er.register_handler(
        WORLD_TIME_EVENT_TYPE, _route_world_time,
        requires_fact_authority=True)


_ensure_extract_route_registered()


# ============================================================
# Phase 7：world.time_context（原 gen__note_time_context 后台化）
# ============================================================
WORLD_TIME_CONTEXT_EVENT_TYPE = _er.WORLD_TIME_CONTEXT_EVENT_TYPE


def commit_world_time_context(state, round_no: int, payload: dict) -> dict:
    """提交阶段 writer：写 clock.now 的 year_note/season（唯一写面）。

    保留既有规则：两参可独立可同时；各自截断为 note_context_max_chars；
    写入覆盖旧值；clock.now 缺失时不写、不伪报。
    """
    p = payload if isinstance(payload, dict) else {}
    year = _text(p.get("year"))
    season = _text(p.get("season"))
    out = {"round": _round_of(round_no), "updated": False, "applied": False,
           "changed": [], "source": MODULE_NAME, "note": ""}
    if not year and not season:
        out["note"] = "year 与 season 均为空，未写入。"
        return out
    try:
        now = state.get_data("clock", "now", None)
    except Exception:      # noqa: BLE001 - 只读防呆
        now = None
    if not isinstance(now, dict) or not now:
        out["error"] = "时钟不可用（time_flow 禁用或未初始化），无法锚定时间上下文。"
        return out
    tmax = int(TUNABLE["time_flow"].get("note_context_max_chars", 12))
    now = copy.deepcopy(now)
    changed: list[str] = []
    if year:
        now["year_note"] = year[:tmax]
        changed.append("year_note")
    if season:
        now["season"] = season[:tmax]
        changed.append("season")
    state.set_data("clock", "now", now, source=MODULE_NAME)
    out.update({"updated": True, "applied": True, "changed": changed,
                "now": {"day": now.get("day"), "slot": now.get("slot"),
                        "year_note": now.get("year_note"),
                        "season": now.get("season")}})
    return out


def _route_world_time_context(proposal, *, state=None, round_no: int = 0,
                              scope=None, kp_text: str = "", bus=None,
                              report=None, **_kwargs) -> dict:
    """Router world.time_context handler：只登记提案（提交前零写）。"""
    if not isinstance(proposal, _er.EventProposal):
        return {"proposed": False, "reason": "not_proposal"}
    source = getattr(proposal, "source", None)
    if (str(getattr(source, "source_kind", "") or "") != "kp_output"
            or str(getattr(source, "authority", "") or "") != "fact_proposal"):
        return {"proposed": False, "reason": "authority_denied"}
    if scope is None:
        return {"proposed": False, "reason": "no_scope"}
    r = _round_of(round_no) or _round_of(getattr(scope, "round_no", 0))
    payload = dict(proposal.payload) if isinstance(proposal.payload, dict) else {}
    if not _text(payload.get("year")) and not _text(payload.get("season")):
        return {"proposed": False, "reason": "empty_time_context"}
    try:
        for p in (getattr(scope, "proposals", ()) or ()):
            if (str(getattr(p, "event_type", "") or "")
                    == WORLD_TIME_CONTEXT_EVENT_TYPE
                    and _round_of(getattr(p, "round_no", 0)) == r
                    and str(getattr(p, "status", "") or "")
                    in _tp.OPEN_PROPOSAL_STATUSES):
                return {"proposed": False, "reason": "already_proposed",
                        "idempotent": True}
    except Exception:      # noqa: BLE001 - 坏对象按无提案
        pass
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=WORLD_TIME_CONTEXT_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=WORLD_TIME_CONTEXT_EVENT_TYPE,
        intent_id=f"time_context:{r}", args=args, writer=MODULE_NAME,
        call_seq=0, draft_text=str(kp_text or ""),
        idempotency_key_value=key, source_kind="kp_output",
        authority="fact_proposal",
        event_type=WORLD_TIME_CONTEXT_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_time_context(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed",
            "event_type": WORLD_TIME_CONTEXT_EVENT_TYPE, "payload": payload}


def _ensure_time_context_registered() -> None:
    _er.register_handler(
        WORLD_TIME_CONTEXT_EVENT_TYPE, _route_world_time_context,
        requires_fact_authority=True)


_ensure_time_context_registered()


async def extract_time_context_event(state, round_no: int, *, kp_text: str = "",
                                     llm=None, bus=None, scope=None,
                                     session_id: str = "") -> dict:
    """KP 输出后抽取 world.time_context（只登记提案，提交前零写）。"""
    r = _round_of(round_no)
    kp = _text(kp_text)
    report = {"round": r, "event_type": WORLD_TIME_CONTEXT_EVENT_TYPE,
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
        session=_text(session_id) or _text(getattr(state, "session_id", "")),
        quote=kp,
        provenance={"module": MODULE_NAME,
                    "schema": WORLD_TIME_CONTEXT_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        extractor = getattr(_er, "extract" + chr(95) + "events")
        result = await extractor(
            llm, source, WORLD_TIME_CONTEXT_EVENT_TYPE,
            context={"narrative": kp, "kp_text": kp}, timeout=30.0,
            temperature=0.0, max_tokens=256)
    except Exception as e:      # noqa: BLE001
        report["error"] = f"extract_exception:{type(e).__name__}: {e}"
        return report
    report.update({"json_ok": bool(result.json_ok),
                   "schema_ok": bool(result.ok),
                   "quote_ok": bool(result.quote_ok),
                   "parse_error": _text(result.parse_error),
                   "llm_calls": int(result.llm_calls or 0)})
    if result.error:
        report["error"] = _text(result.error)
    report["extraction"] = {
        "kernel": "engine.extract_route",
        "event_type": WORLD_TIME_CONTEXT_EVENT_TYPE,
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


class TimeFlow(BaseModule):
    name = "time_flow"
    # 场景层不注入时间——AI 面时间事实改由主干事实清单尾插统一承载
    #（同源同值 ai_time_line；双载体重复注入已去重）
    description = "时间流管理（简化版）：基于实质行动的半时段推进"
    reads = {"clock", "world_foundation"}
    writes = {"clock", "event_log"}
    requires = []                 # 无硬依赖；被禁用时其余模块不受影响（软依赖声明位）
    execution_order = 40
    priority = 4
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._ai_reported = False
        self._brief_streak = 0
        self._last_heuristic_hit = False
        self._advance_count_this_round = 0   # 单轮护栏：本轮已推进时段数
        self._last_time_report = None        # Phase4：world.time 抽取/提交报告

    # ---- 扩展类型注册（不修改主干）----
    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("clock", version=1,
                                description="游戏内时间：day/slot/year_note/season"
                                            "+place（place=AI 锚定当前地点，经 gen__note_location 写入）")

        # 注册受控工具：AI 通过工具报告语义判断（分工原则：AI 管语义，程序校验+执行）
        def advance_time(args: dict) -> dict:
            self._ai_reported = True
            builder = ctx.ai.current_proposal_builder()
            tf = TUNABLE["time_flow"]
            max_per_round = int(tf.get("max_advance_per_round", 1))
            action_type = args.get("action_type", "brief")
            reason = (args.get("reason") or "").strip()

            # 提案态读写只走 builder（不碰已提交 StateStore）；无 builder 走旧路径。
            def _get(key, default=None):
                if builder is not None:
                    return builder.get_data("clock", key, default)
                return ctx.state.get_data("clock", key, default)

            def _set(key, value):
                if builder is not None:
                    builder.set_data("clock", key, value)
                else:
                    ctx.state.set_data("clock", key, value, source=self.name)

            def _now_desc():
                n = _get("now") or {}
                return ui_time_line(n)   # 与状态栏同源同句（AI 与玩家看到同一句话）

            def _remaining():
                return int(_get("travel_remaining", 0) or 0)

            # 工具 schema 不改（盲 AI）。真实轮次里工具常在正文定稿前调用，
            # 此时 draft_text 为空：用程序侧 system_record（本次调用的 intent/tool 记录）
            # 作为可定位证据；正文已存在时仍保留叙事引文作为补充证据。
            if builder is not None:
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()

            # 程序护栏：单次行动（每轮）最多消耗 max_advance_per_round 个时段
            if self._advance_count_this_round >= max_per_round:
                return {"advanced": False,
                        "note": f"本轮时间已推进 {self._advance_count_this_round} 时段"
                                f"（单次行动最多消耗 {max_per_round} 时段），本次报告不再重复推进。"}

            if action_type == "long_travel":
                # 长距离移动：共消耗 long_travel_cost 个时段，分轮推进，需叙事理由
                if not reason:
                    return {"advanced": False, "rejected": True,
                            "note": "长距离移动需要叙事理由：请在 reason 中说明目的地与缘由后重新调用。"}
                remaining = _remaining()
                if self._advance(ctx, reason=f"AI报告长距离移动: {reason}",
                                 builder=builder):
                    self._advance_count_this_round += 1
                    if remaining > 0:   # 长途第二段（跨轮完成）
                        _set("travel_remaining", 0)
                        return {"advanced": True, "travel_remaining": 0, "now": _now_desc(),
                                "note": f"长途旅行完成（共 {tf['long_travel_cost']} 时段，"
                                        f"分两次推进）。"}
                    _set("travel_remaining", int(tf["long_travel_cost"]) - 1)
                    return {"advanced": True,
                            "travel_remaining": int(tf["long_travel_cost"]) - 1,
                            "now": _now_desc(),
                            "note": f"长距离移动共消耗 {tf['long_travel_cost']} 时段：本轮已推进第 1 段"
                                    f"（单次行动最多 {max_per_round} 时段）；请在下一轮叙事旅途过程后"
                                    f"再次调用 advance_time（action_type=long_travel）完成剩余时段。"}
                return {"advanced": False, "note": "时间未变化。"}

            if action_type == "substantial":
                # 中距离移动/实质行动：消耗 1 时段
                if self._advance(ctx, reason=f"AI报告实质行动: {reason}",
                                 builder=builder):
                    self._advance_count_this_round += 1
                    note = "时间已推进一个时段。"
                    remaining = _remaining()
                    if remaining > 0:
                        # 未完成的长途尾巴随本次推进消耗（账面 2 时段 = 跨两次调用）
                        _set("travel_remaining", remaining - 1)
                        note += "（途中顺带完成了此前长途旅行的剩余时段。）"
                    return {"advanced": True, "now": _now_desc(), "note": note}
                return {"advanced": False, "note": "时间未变化。"}

            # brief：短距离移动/连续短行动，不消耗时间
            self._brief_streak = 0
            # 真源在 state：本轮"短行动重置连击"必须同步写回，
            # 否则 on_round_end 从 state 读到的是上一轮的旧值（同 session 行为会变）。
            _set("brief_streak", 0)
            note = "短距离移动/连续短行动，不消耗时间。"
            if _remaining() > 0:
                note += "（注意：尚有一段未完成的长途旅途，请在后续轮次中继续。）"
            return {"advanced": False, "note": note}

        ctx.ai.register_tool(
            name="gen__advance_time",
            description="报告本轮时间消耗。时间规则：短距离移动=brief（不消耗时段）；"
                        "中距离移动/实质行动=substantial（消耗 1 时段）；"
                        "长距离移动=long_travel（共消耗 2 时段，但单次行动最多推进 1 时段，"
                        "分两轮完成，且必须在 reason 中说明旅行理由）。请在叙事开始前调用。",
            parameters={
                "type": "object", "required": ["action_type"],
                "properties": {
                    "action_type": {"type": "string", "enum": ["brief", "substantial", "long_travel"]},
                    "reason": {"type": "string", "description": "一句话说明（长距离移动必填）"},
                },
            },
            handler=advance_time,
            write_mode="proposal")

    def on_new_session(self, ctx: ModuleContext, character_data: dict) -> None:
        tf = TUNABLE["time_flow"]
        # 起始时段：优先读模组配置写入的地基数据（状态接口），缺省用本模块枚举首段
        # 系统层不预设年份/日期——clock 只记「第 N 天 + 时段」；年份由 AI 在玩家
        # 问及时经 gen__note_time_context 写入 year_note（一次），季节同理（season）。
        # 旧档年份在读取时转换（本文件 migrate_clock_date_desc，经 SessionManager
        # 迁移链在 load 时执行），不在此处理。
        start = ctx.state.get_data("world_foundation", "time_start", {}) or {}
        start_slot = start.get("slot") or tf["slots"][0]
        ctx.state.set_data("clock", "now",
                           {"day": 1, "slot": start_slot, "year_note": None, "season": None},
                           source=self.name)
        ctx.bus.trace(self.name, "init", f"时钟初始化：第1天 {start_slot}")

    # ---- Phase4：KP 输出后的 world.time 抽取 / 提交通知 ----
    async def extract_time_event(self, *, state, round_no: int, kp_text: str,
                                 llm=None, bus=None, scope=None,
                                 session_id: str = "") -> dict:
        """调用统一内核抽取 KP 叙事中的 world.time（只登记提案、不写状态）。"""
        report = await extract_world_time(
            state, round_no, kp_text=kp_text, llm=llm, bus=bus,
            scope=scope, session_id=session_id)
        self._last_time_report = report
        return report

    def finalize_commit(self, round_no: int, result: dict, *,
                        trace_calls=None, bus=None) -> dict:
        """提交成功后回填时间报告并回放提交段 trace（不写业务状态）。"""
        report = (copy.deepcopy(self._last_time_report)
                  if isinstance(self._last_time_report, dict)
                  else {"round": _round_of(round_no), "event_type":
                        WORLD_TIME_EVENT_TYPE})
        report["round"] = _round_of(round_no)
        report["write"] = copy.deepcopy(result if isinstance(result, dict)
                                        else {})
        if bus is not None:
            for item in (trace_calls or ()):
                try:
                    if isinstance(item, (list, tuple)) and len(item) >= 3:
                        bus.trace(str(item[0]), str(item[1]), str(item[2]))
                except Exception:      # noqa: BLE001 - trace 面零阻断
                    pass
        self._last_time_report = report
        return report

    # ---- 感应器：启发词 + AI 工具报告双通道 ----
    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        self._ai_reported = False
        self._advance_count_this_round = 0   # 新的一轮，重置单轮推进护栏
        # scene 层不注入【当前时间】行——事实清单尾插每轮承载同源同值时间行
        # （ai_time_line 同函数），避免双载体重复注入；scene 层仍有 npc_behavior
        # 速览，不空层。clock 读写语义不变，仅注入面收敛。
        # 启发词命中 → 提示 AI 在叙事中写清时间消耗（语义判断仍由 AI 完成；
        # 不再要求 KP 调用时间工具——后台从 KP 叙事抽取 world.time）。
        self._last_heuristic_hit = bool(re.search(TUNABLE["time_flow"]["substantial_keywords"], text))
        if self._last_heuristic_hit:
            ctx.ai.inject_hidden_instruction(
                "【时间感应】玩家行动疑似实质推进。请在叙事中写清行动的过程与耗时"
                "（短距离移动/连续短行动耗时很短；中距离移动/实质行动会跨过一个时段；"
                "长距离移动路途漫长，共耗两个时段、分两轮体现，并写明目的地与缘由）。",
                priority=3)
        # Phase7：玩家明确问年份/哪年/季节 → 注入叙事要求（不声明工具义务，
        # 不替 AI 作答、不直接写状态）。年份/季节由后台 world.time_context 抽取，
        # 提交阶段写 clock；gen__note_time_context 已退出 KP 调用面。
        if _asks_time_context(text):
            ctx.ai.inject_hidden_instruction(
                "【时间上下文】玩家问及年份或季节：请直接在本轮叙事中写出当前"
                "年份/季节（后台会记录为世界时间上下文）。",
                priority=3)

    def _hook_proposal(self, ctx: ModuleContext):
        """取当前钩子绑定的提案捕捉器（无访问口 / 无 builder → None）。

        开关法：开关 0 / 无作用域 / 旧假 AI 无访问口时返回 None，走旧直接路径。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        # `_brief_streak` 是实例字段——模块实例在引擎
        # 进程内只建一次（state 每局 reset/restore），连击会跨 session 带进下一局
        # （A 连跑 2 轮后，B 新局第一轮就按 3 触发强制推进，玩家看到"凭空跳时间"）。
        # 所以**每轮开头从本局 state 读、轮末写回**：真源是 state（随存档走），实例只留镜像。
        # 依据：分工原则（"这笔计数属于哪一局"是客观事实，程序强制标定）+ 状态存储
        # 唯一写入（真源在 state）。轮内字段（_last_heuristic_hit / _advance_count_this_round）
        # 不动；本轮 AI 报告 brief（advance_time 内 self._brief_streak = 0）时同步写回 state，
        # 保证"短行动重置连击"的语义一致。
        # 提案态（有 builder）：brief_streak / clock.now 读取与 _advance / set_data 只经
        # builder（不碰已提交 StateStore）；无 builder 走旧直接路径（开关法）。
        builder = self._hook_proposal(ctx)
        if builder is not None:
            brief_streak = int(builder.get_data("clock", "brief_streak", 0) or 0)
        else:
            brief_streak = int(ctx.state.get_data("clock", "brief_streak", 0) or 0)
        advanced = False
        # 1) AI 报告优先（语义判断由 AI）——Phase4：KP 输出的 world.time
        #    fact_proposal 先登记进本轮 scope，钩子不再只依赖工具调用结果。
        _time_prop_action = _proposed_time_action(
            builder, getattr(ctx, "round_no", 0))
        if _time_prop_action:
            self._ai_reported = True
            if _time_prop_action in ("substantial", "long_travel"):
                advanced = True
        #    兼容内部 handler：旧工具调用结果仍可核对（KP 菜单不再提供）。
        for tc in tool_calls:
            if tc.get("name") == "gen__advance_time":
                self._ai_reported = True
                if tc.get("result", {}).get("advanced"):
                    advanced = True
        # 2) 启发词命中但 AI 未报告：只留痕，不程序兜底推进（输入无事实裁决权）。
        #    时间推进只由 AI 的 world.time/报告或
        #    下方 brief_action_limit 强制推进（引擎确定性规则，不读输入内容）决定。
        if not self._ai_reported and self._last_heuristic_hit:
            ctx.bus.trace(self.name, "time_heuristic_unreported",
                          "启发词命中但 AI 未报告时间动作；"
                          "不兜底推进，时间由 AI 报告/连续短行动上限决定")
        if advanced:
            brief_streak = 0
        else:
            brief_streak += 1
            # 连续短行动上限：防止时间停滞（待调优）
            if brief_streak >= TUNABLE["time_flow"]["brief_action_limit"]:
                # 只有成功推进才清连击并注入【时间流逝】；clock.now 缺失 / 推进
                # 失败时保持连击计数、不访问 now['day']、不注入（分工原则：没有
                # 客观推进就不伪报时间流逝；有序度：缺时钟是边界失误，不扩大成
                # 模块崩溃）。
                if self._advance(ctx, reason="连续短行动达到上限，强制推进",
                                 builder=builder):
                    brief_streak = 0
                    # 强制推进发生在叙事之后，若不提示，玩家会感到"凭空跳时间"。
                    # 向下一轮控制层注入隐藏指令，让 KP 在叙事开头自然体现时间流逝。
                    if builder is not None:
                        now = builder.get_data("clock", "now")
                    else:
                        now = ctx.state.get_data("clock", "now")
                    ctx.ai.inject_hidden_instruction(
                        f"【时间流逝】世界时间已推进至第{now['day']}天 {now['slot']}（因玩家连续进行短行动）。"
                        f"请在本次叙事开头用一两句环境描写自然体现这一变化（光线、街道氛围、人物状态），"
                        f"让玩家体感到天色流转。",
                        priority=2)
        self._brief_streak = brief_streak                    # 实例镜像（与 state 同值）
        if builder is not None:
            builder.set_data("clock", "brief_streak", brief_streak)
        else:
            ctx.state.set_data("clock", "brief_streak", brief_streak, source=self.name)

    def _advance(self, ctx: ModuleContext, reason: str, builder=None) -> bool:
        # 工具调用（handler）传入 builder：提案态读写只走 builder；
        # 非工具路径（on_round_end 等）不传 builder，走下方旧直接路径。
        if builder is not None:
            now = builder.get_data("clock", "now")
        else:
            now = ctx.state.get_data("clock", "now")
        if not now:
            return False
        slots = TUNABLE["time_flow"]["slots"]
        idx = slots.index(now["slot"]) if now["slot"] in slots else 0
        if idx + 1 < len(slots):
            now["slot"] = slots[idx + 1]
        else:
            now["slot"] = slots[0]
            now["day"] += 1
        if builder is not None:
            builder.set_data("clock", "now", now)
            builder.append_event("时间流", "时钟", "时段推进",
                                 f"第{now['day']}天 {now['slot']}（{reason}）")
        else:
            ctx.state.set_data("clock", "now", now, source=self.name)
            ctx.state.append_event("时间流", "时钟", "时段推进",
                                   f"第{now['day']}天 {now['slot']}（{reason}）")
        ctx.bus.trace(self.name, "advance", f"时间推进 → 第{now['day']}天 {now['slot']}（{reason}）")
        return True
