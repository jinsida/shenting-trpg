# -*- coding: utf-8 -*-
"""统一提取-路由内核 v0

所有后台架构本质是 ``Source → Extraction → EventProposal → Router →
Validator → Writer``；区别只在字符串在上下文中的位置与属性（Source）和
业务 schema。本模块只提供这一段共用骨架，不写任何状态：

- ``Source``：来源合同（source_kind / authority / position / round /
  session / quote / provenance）。authority 由 source_kind 决定，调用方
  不能把用户输入抬成事实提案：
  · ``user_input``      → authority = ``proposal``（只触发/提案）
  · ``kp_output``       → authority = ``fact_proposal``（KP 输出才是事实提案）
  · ``tool_result`` /
    ``status_projection`` → authority = ``read_only``（只读，不产事实）
- ``EventProposal``：事件提案（type / payload / quote / modality /
  confidence / source）；quote 必须逐字命中 Source.quote。
- ``Extraction`` / ``extract_events``：统一 LLM 抽取入口；优先
  ``llm.fork()``，只读消费流事件，不写 state、不落盘、不重试、不兜底。
- ``Router``：事件类型 → validator/handler 注册表；dispatch 前统一做
  authority + quote 校验，按 ``EventProposal.type`` 分派。

边界（本轮）
------------
- 只做 location 轨迹 + world.time + world.entity 三个 schema 需要的能力；
  不做 HP/线索 schema，不做通用 RoundChangeSet 提交器，不新建写面。
- 业务域只留 schema / validator / writer：本模块不 import ``coc``，不读
  StateStore；location 的 schema 注册与写面仍归 ``coc.location_verifier``
  （写面仍是 ``location_verifier.apply_write``）；world.time 的字段/引文
  校验在本内核注册，写面归 ``coc.time_flow``；world.entity 的字段/枚举/
  quote 校验在本内核注册，写面仍归 ``coc.entity_scan``（程序 parse/apply
  语义原样保留，不迁 RoundChangeSet）。
- 开关法 / 有序度：坏输入、坏 JSON、缺字段、异常一律返回带错误的结果，
  不抛、不写、不重试（重试策略留在业务调用方，内核本身只调用一次）。
"""
from __future__ import annotations

import asyncio
import json
import math
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable

from .json_extract import extract_json_object

__all__ = [
    "SOURCE_USER_INPUT", "SOURCE_KP_OUTPUT", "SOURCE_TOOL_RESULT",
    "SOURCE_STATUS_PROJECTION",
    "AUTHORITY_PROPOSAL", "AUTHORITY_FACT_PROPOSAL", "AUTHORITY_READ_ONLY",
    "MODALITIES",
    "Source", "EventProposal", "ExtractionResult", "SchemaParseResult",
    "SchemaSpec", "RouteResult", "Router",
    "WORLD_TIME_EVENT_TYPE", "WORLD_TIME_ACTIONS",
    "WORLD_ENTITY_EVENT_TYPE", "WORLD_ENTITY_KINDS",
    "WORLD_ENTITY_IMPORTANCE", "WORLD_ENTITY_KIND_UNKNOWN",
    "WORLD_HP_EVENT_TYPE", "HP_SEVERITIES", "HP_CAUSES",
    "WORLD_NPC_EVENT_TYPE", "NPC_DEPART_STATUSES",
    "WORLD_CLUE_EVENT_TYPE",
    "WORLD_CONTENT_EVENT_TYPE", "CONTENT_TYPES",
    "WORLD_TIME_CONTEXT_EVENT_TYPE", "WORLD_NOTE_TEMP_EVENT_TYPE",
    "WORLD_AMMO_EVENT_TYPE", "WORLD_UNDERCURRENT_EVENT_TYPE",
    "WORLD_MAJOR_EVENT_EVENT_TYPE", "WORLD_BOND_EVENT_EVENT_TYPE",
    "CONTROL_SLICE_MODE_EVENT_TYPE",
    "normalize_entity_mention", "parse_world_entity_scan",
    "parse_world_entity_status_changes",
    "parse_world_entity_item_losses",
    "quote_verbatim", "validate_quote", "validate_authority",
    "validate_proposal",
    "register_schema", "resolve_schema", "extract_events", "Extraction",
    "register_handler", "dispatch", "default_router",
    "set_user_interactions", "get_user_interactions",
    "clear_user_interactions",
]

# ============================================================
# Source 合同
# ============================================================
SOURCE_USER_INPUT = "user_input"
SOURCE_KP_OUTPUT = "kp_output"
SOURCE_TOOL_RESULT = "tool_result"
SOURCE_STATUS_PROJECTION = "status_projection"

AUTHORITY_PROPOSAL = "proposal"
AUTHORITY_FACT_PROPOSAL = "fact_proposal"
AUTHORITY_READ_ONLY = "read_only"

MODALITIES = ("asserted", "hypothetical", "negated", "uncertain", "thought")

_SOURCE_ALIASES = {
    "user_input": SOURCE_USER_INPUT,
    "player_input": SOURCE_USER_INPUT,
    "kp_output": SOURCE_KP_OUTPUT,
    "kp_narrative": SOURCE_KP_OUTPUT,
    "kp": SOURCE_KP_OUTPUT,
    "tool_result": SOURCE_TOOL_RESULT,
    "tool": SOURCE_TOOL_RESULT,
    "status_projection": SOURCE_STATUS_PROJECTION,
    "status": SOURCE_STATUS_PROJECTION,
}
_AUTHORITY_BY_KIND = {
    SOURCE_USER_INPUT: AUTHORITY_PROPOSAL,
    SOURCE_KP_OUTPUT: AUTHORITY_FACT_PROPOSAL,
    SOURCE_TOOL_RESULT: AUTHORITY_READ_ONLY,
    SOURCE_STATUS_PROJECTION: AUTHORITY_READ_ONLY,
}
_DEFAULT_POSITION = {
    SOURCE_USER_INPUT: "player_input",
    SOURCE_KP_OUTPUT: "kp_narrative",
    SOURCE_TOOL_RESULT: "tool_result",
    SOURCE_STATUS_PROJECTION: "status_projection",
}
_READ_ONLY_AUTHORITIES = {AUTHORITY_READ_ONLY}
_KNOWN_AUTHORITIES = {
    AUTHORITY_PROPOSAL, AUTHORITY_FACT_PROPOSAL, AUTHORITY_READ_ONLY,
}

# ============================================================
# 本轮用户输入提案作用域（请求作用域；不写 state / 不落盘）
# ============================================================
# game_loop 在正常轮把 pc.interaction 提取结果放进当前请求作用域，
# location_verifier 的 P1 只读消费同一份提案，不重复调 LLM、不保留并行旧路径。
# 取不到作用域（直调/测试未经过提取）→ None（消费方自行决定回退或跳过）；
# 作用域存在但为空列表（提取失败/无互动）→ []（权威的「本轮没有互动提案」）。
_USER_INTERACTIONS: ContextVar[dict | None] = ContextVar(
    "extract_route_user_interactions", default=None)


def set_user_interactions(proposals, *, round_no: int = 0,
                          player_input: str = "") -> None:
    """把本轮用户输入提案放进当前请求作用域（只存内存/上下文）。

    ``proposals`` 接受 EventProposal 或 to_dict() 后的 dict 列表；
    不写 StateStore、不落盘、不改任何业务状态。
    """
    items = []
    for item in (proposals or []):
        if isinstance(item, EventProposal):
            items.append(item.to_dict())
        elif isinstance(item, dict):
            items.append(dict(item))
    _USER_INTERACTIONS.set({
        "round": _round_of(round_no),
        "player_input": _text(player_input),
        "proposals": items,
    })


def get_user_interactions(*, round_no=None,
                          player_input: str | None = None):
    """只读取本轮用户输入提案；无作用域/不匹配 → None，空提案 → []。"""
    data = _USER_INTERACTIONS.get()
    if not isinstance(data, dict):
        return None
    if round_no is not None and _round_of(data.get("round")) != _round_of(round_no):
        return None
    if player_input is not None and (
            _text(data.get("player_input")) != _text(player_input)):
        return None
    return [dict(p) for p in (data.get("proposals") or [])
            if isinstance(p, dict)]


def clear_user_interactions() -> None:
    """清除当前请求作用域的用户输入提案（测试/轮末清理；不写 state）。"""
    _USER_INTERACTIONS.set(None)


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _norm_ws(text) -> str:
    return re.sub(r"\s+", "", _text(text))


def _round_of(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _confidence(value) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num):
        return 0.0
    return num


@dataclass(frozen=True)
class Source:
    """字符串在上下文中的位置与属性。

    authority 由 source_kind 决定（不可由调用方抬高）：用户输入=proposal、
    KP 输出=fact_proposal、工具结果/状态投影=read_only。``quote`` 是该来源
    位置的原文（EventProposal.quote 必须逐字命中它）；``provenance`` 记
    谁/哪一轮/哪个模块读到的，供审计复算。
    """

    source_kind: str = SOURCE_USER_INPUT
    authority: str = ""
    position: str = ""
    round: int = 0
    session: str = ""
    quote: str = ""
    provenance: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        kind = _text(self.source_kind).lower()
        kind = _SOURCE_ALIASES.get(kind, kind)
        expected = _AUTHORITY_BY_KIND.get(kind)
        auth = _text(self.authority).lower()
        if expected is not None:
            # 合同优先：不允许调用方把来源抬成更高权限。
            auth = expected
        elif auth not in _KNOWN_AUTHORITIES:
            auth = AUTHORITY_READ_ONLY
        pos = _text(self.position) or _DEFAULT_POSITION.get(kind, "")
        prov = self.provenance if isinstance(self.provenance, dict) else {}
        object.__setattr__(self, "source_kind", kind)
        object.__setattr__(self, "authority", auth)
        object.__setattr__(self, "position", pos)
        object.__setattr__(self, "round", _round_of(self.round))
        object.__setattr__(self, "session", _text(self.session))
        object.__setattr__(self, "quote", _text(self.quote))
        object.__setattr__(self, "provenance", dict(prov))

    # ---- 工厂：四种来源，authority 由合同自动落 ----
    @classmethod
    def user_input(cls, *, position: str = "player_input",
                   round: int = 0, session: str = "", quote: str = "",
                   provenance: dict | None = None) -> "Source":
        return cls(SOURCE_USER_INPUT, AUTHORITY_PROPOSAL, position, round,
                   session, quote, provenance or {})

    @classmethod
    def kp_output(cls, *, position: str = "kp_narrative",
                  round: int = 0, session: str = "", quote: str = "",
                  provenance: dict | None = None) -> "Source":
        return cls(SOURCE_KP_OUTPUT, AUTHORITY_FACT_PROPOSAL, position, round,
                   session, quote, provenance or {})

    @classmethod
    def tool_result(cls, *, position: str = "tool_result",
                    round: int = 0, session: str = "", quote: str = "",
                    provenance: dict | None = None) -> "Source":
        return cls(SOURCE_TOOL_RESULT, AUTHORITY_READ_ONLY, position, round,
                   session, quote, provenance or {})

    @classmethod
    def status_projection(cls, *, position: str = "status_projection",
                          round: int = 0, session: str = "", quote: str = "",
                          provenance: dict | None = None) -> "Source":
        return cls(SOURCE_STATUS_PROJECTION, AUTHORITY_READ_ONLY, position,
                   round, session, quote, provenance or {})

    @property
    def is_fact_authority(self) -> bool:
        return self.authority == AUTHORITY_FACT_PROPOSAL

    def to_dict(self) -> dict:
        return {
            "source_kind": self.source_kind,
            "authority": self.authority,
            "position": self.position,
            "round": self.round,
            "session": self.session,
            "quote": self.quote,
            "provenance": dict(self.provenance),
        }


@dataclass
class EventProposal:
    """一条事件提案；缺省字段按安全值落，校验交给 Router/validate。"""

    type: str = ""
    payload: dict = field(default_factory=dict)
    quote: str = ""
    modality: str = "asserted"
    confidence: float = 0.0
    source: Source | None = None

    def __post_init__(self) -> None:
        self.type = _text(self.type)
        self.payload = dict(self.payload) if isinstance(self.payload, dict) else {}
        self.quote = _text(self.quote)
        mod = _text(self.modality).lower() or "asserted"
        self.modality = mod
        self.confidence = _confidence(self.confidence)

    @property
    def provenance(self) -> dict:
        src = self.source
        return dict(src.provenance) if isinstance(src, Source) else {}

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "payload": dict(self.payload),
            "quote": self.quote,
            "modality": self.modality,
            "confidence": self.confidence,
            "source": (self.source.to_dict()
                       if isinstance(self.source, Source) else None),
            "provenance": self.provenance,
        }


# ============================================================
# 校验：引文 / source authority
# ============================================================
def quote_verbatim(quote, text) -> bool:
    """quote 是否逐字命中 text（只容忍空白差异，与现有地点流水线同口径）。"""
    q = _text(quote)
    if not q:
        return False
    body = str(text if text is not None else "")
    if q in body:
        return True
    qn = _norm_ws(q)
    return bool(qn) and qn in _norm_ws(body)


def validate_quote(proposal: EventProposal, source_text=None) -> tuple[bool, str]:
    """引文校验：proposal.quote 必须逐字命中 source_text（缺省 Source.quote）。"""
    if not isinstance(proposal, EventProposal):
        return False, "not_proposal"
    if source_text is None:
        src = proposal.source
        source_text = src.quote if isinstance(src, Source) else ""
    if not proposal.quote:
        return False, "quote_missing"
    if not _text(source_text):
        return False, "quote_source_missing"
    if not quote_verbatim(proposal.quote, source_text):
        return False, "quote_not_verbatim"
    return True, ""


def validate_authority(source, *, require_fact_authority: bool = False
                       ) -> tuple[bool, str]:
    """source authority 校验。

    - read_only（工具结果/状态投影）永远不产提案；
    - 事实类事件要求 authority=fact_proposal（只有 KP 输出满足）；
    - 用户输入 authority=proposal：只触发/提案，不能造事实。
    """
    if not isinstance(source, Source):
        return False, "source_missing"
    if source.authority in _READ_ONLY_AUTHORITIES:
        return False, "source_read_only"
    if require_fact_authority and source.authority != AUTHORITY_FACT_PROPOSAL:
        return False, "authority_denied"
    return True, ""


def validate_proposal(proposal: EventProposal, *, source_text=None,
                      require_quote: bool = True,
                      require_fact_authority: bool = False
                      ) -> tuple[bool, str]:
    """提案统一校验：结构 + modality/confidence + source authority + quote。"""
    if not isinstance(proposal, EventProposal):
        return False, "not_proposal"
    if not proposal.type:
        return False, "type_missing"
    if not isinstance(proposal.payload, dict):
        return False, "payload_not_dict"
    if proposal.modality not in MODALITIES:
        return False, "modality_invalid"
    conf = _confidence(proposal.confidence)
    if conf < 0.0 or conf > 1.0:
        return False, "confidence_invalid"
    if not isinstance(proposal.source, Source):
        return False, "source_missing"
    ok, why = validate_authority(
        proposal.source,
        require_fact_authority=require_fact_authority)
    if not ok:
        return False, why
    if require_quote:
        ok, why = validate_quote(proposal, source_text=source_text)
        if not ok:
            return False, why
    return True, ""


# ============================================================
# Extraction（LLM fork；不写 state）
# ============================================================
@dataclass
class SchemaParseResult:
    """schema 解析结果（业务域解析器返回，内核再统一校验）。"""

    json_ok: bool = False
    ok: bool = False
    quote_ok: bool = False
    error: str = ""
    proposals: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)


@dataclass
class SchemaSpec:
    """一个事件类型的提取协议：prompt/消息组装 + 解析器。"""

    event_type: str
    build_messages: Callable[[dict], list[dict]]
    parse: Callable[[str, Source, dict], SchemaParseResult]
    requires_fact_authority: bool = True


_SCHEMAS: dict[str, SchemaSpec] = {}


@dataclass
class ExtractionResult:
    raw: str = ""
    error: str = ""
    json_ok: bool = False
    ok: bool = False
    quote_ok: bool = False
    parse_error: str = ""
    proposals: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    llm_calls: int = 0

    def to_dict(self) -> dict:
        return {
            "error": self.error,
            "json_ok": self.json_ok,
            "ok": self.ok,
            "quote_ok": self.quote_ok,
            "parse_error": self.parse_error,
            "proposals": [p.to_dict() for p in self.proposals
                          if isinstance(p, EventProposal)],
            "metadata": dict(self.metadata),
            "llm_calls": self.llm_calls,
        }


def register_schema(event_type: str, *,
                    build_messages: Callable[[dict], list[dict]],
                    parse: Callable[[str, Source, dict], SchemaParseResult],
                    requires_fact_authority: bool = True) -> SchemaSpec:
    """注册一个事件 schema（幂等；后注册覆盖旧 spec）。"""
    spec = SchemaSpec(
        event_type=_text(event_type),
        build_messages=build_messages,
        parse=parse,
        requires_fact_authority=bool(requires_fact_authority),
    )
    if spec.event_type:
        _SCHEMAS[spec.event_type] = spec
    return spec


def resolve_schema(schema) -> SchemaSpec | None:
    """schema 支持事件类型名或 SchemaSpec 本体。"""
    if isinstance(schema, SchemaSpec):
        return schema
    if isinstance(schema, str):
        return _SCHEMAS.get(_text(schema))
    if isinstance(schema, dict):
        return SchemaSpec(**schema)
    return None


async def _stream_text(client, messages: list[dict], *,
                       temperature: float = 0.0,
                       max_tokens: int | None = None) -> str:
    """消费一次流式调用，返回拼接文本；stream_reset 作废此前残段。"""
    raw = ""
    async for ev in client.stream_chat(
            messages, None, temperature=temperature, max_tokens=max_tokens,
            allow_empty=True):
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "delta":
            raw += str(ev.get("text") or "")
        elif ev.get("type") == "stream_reset":
            raw = ""
    return raw


async def extract_events(llm, source: Source, schema, *,
                         context: dict | None = None,
                         timeout: float | None = None,
                         temperature: float = 0.0,
                         max_tokens: int | None = None
                         ) -> ExtractionResult:
    """统一提取：一次 LLM call → schema 解析 → EventProposal 列表。

    只读：不写 state、不落盘、不重试、不兜底。任何失败放进 ``error`` /
    ``parse_error``，不抛异常（有序度）。
    """
    result = ExtractionResult()
    ctx = dict(context or {})
    if not isinstance(source, Source):
        result.error = "no_source"
        return result
    spec = resolve_schema(schema)
    if spec is None:
        result.error = "no_schema"
        return result
    # 事实类 schema 只接受 KP 输出；用户输入只触发/提案，不能造事实。
    ok, why = validate_authority(
        source, require_fact_authority=spec.requires_fact_authority)
    if not ok:
        result.error = why
        return result
    if llm is None:
        result.error = "no_llm"
        return result
    try:
        messages = spec.build_messages(ctx)
    except Exception as e:      # noqa: BLE001 - 组装失败不抛
        result.error = f"build_messages_exception:{type(e).__name__}: {e}"
        return result
    try:
        fork = getattr(llm, "fork", None)
        client = fork() if callable(fork) else llm
    except Exception as e:      # noqa: BLE001 - fork 失败不抛
        result.error = f"llm_fork_exception:{type(e).__name__}: {e}"
        return result
    result.llm_calls = 1
    raw = ""
    try:
        if timeout is not None:
            raw = await asyncio.wait_for(
                _stream_text(client, messages, temperature=temperature,
                             max_tokens=max_tokens), timeout=timeout)
        else:
            raw = await _stream_text(client, messages,
                                     temperature=temperature,
                                     max_tokens=max_tokens)
    except asyncio.TimeoutError:
        result.error = "timeout"
        return result
    except Exception as e:      # noqa: BLE001 - LLM 异常不抛
        result.error = f"llm_exception:{type(e).__name__}: {e}"
        return result
    result.raw = raw
    try:
        parsed = spec.parse(raw, source, ctx)
    except Exception as e:      # noqa: BLE001 - 解析异常不抛
        result.parse_error = f"parse_exception:{type(e).__name__}: {e}"
        return result
    if parsed is None:
        result.parse_error = "parse_returned_none"
        return result
    result.json_ok = bool(parsed.json_ok)
    result.ok = bool(parsed.ok)
    result.quote_ok = bool(parsed.quote_ok)
    result.parse_error = _text(parsed.error)
    result.metadata = dict(parsed.meta or {})
    proposals: list[EventProposal] = []
    for item in (parsed.proposals or []):
        if not isinstance(item, EventProposal):
            result.ok = False
            result.parse_error = result.parse_error or "proposal_not_event"
            result.proposals = []
            return result
        # 结构 + authority + 引文：内核统一再校验一次（schema 内部校验不替代）。
        ok, why = validate_proposal(
            item,
            require_quote=True,
            require_fact_authority=spec.requires_fact_authority)
        if not ok:
            result.ok = False
            if why == "quote_not_verbatim":
                result.quote_ok = False
            result.parse_error = result.parse_error or why
            result.proposals = []
            return result
        proposals.append(item)
    result.proposals = proposals
    return result


class Extraction:
    """统一提取器（可复用同一 LLM/参数；每次调用仍 fork + 不写 state）。"""

    def __init__(self, *, llm=None, temperature: float = 0.0,
                 max_tokens: int | None = None,
                 timeout: float | None = None):
        self.llm = llm
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

    async def run(self, source: Source, schema, *,
                  context: dict | None = None,
                  llm=None) -> ExtractionResult:
        return await extract_events(
            self.llm if llm is None else llm, source, schema,
            context=context, timeout=self.timeout,
            temperature=self.temperature, max_tokens=self.max_tokens)

    async def extract(self, source: Source, schema, *,
                      context: dict | None = None,
                      llm=None) -> ExtractionResult:
        return await self.run(source, schema, context=context, llm=llm)


# ============================================================
# Router 注册表
# ============================================================
@dataclass
class RouteResult:
    ok: bool = False
    event_type: str = ""
    result: Any = None
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "event_type": self.event_type,
            "reason": self.reason,
            "result": (self.result
                       if not hasattr(self.result, "to_dict")
                       else self.result.to_dict()),
        }


@dataclass
class _RouteSpec:
    handler: Callable | None = None
    validator: Callable | None = None
    requires_fact_authority: bool = True


class Router:
    """事件类型 → validator/handler 注册表；按 EventProposal.type 分派。"""

    def __init__(self):
        self._specs: dict[str, _RouteSpec] = {}

    def register(self, event_type: str, handler: Callable | None = None, *,
                 validator: Callable | None = None,
                 requires_fact_authority: bool = True) -> None:
        key = _text(event_type)
        if not key:
            return
        self._specs[key] = _RouteSpec(
            handler=handler, validator=validator,
            requires_fact_authority=bool(requires_fact_authority))

    def unregister(self, event_type: str) -> None:
        self._specs.pop(_text(event_type), None)

    def has(self, event_type: str) -> bool:
        return _text(event_type) in self._specs

    def event_types(self) -> list[str]:
        return sorted(self._specs)

    def dispatch(self, proposal: EventProposal, **kwargs) -> RouteResult:
        if not isinstance(proposal, EventProposal):
            return RouteResult(ok=False, reason="not_proposal")
        event_type = proposal.type
        spec = self._specs.get(event_type)
        if spec is None:
            return RouteResult(ok=False, event_type=event_type,
                               reason="no_handler")
        # 统一门控：结构/authority/quote 在业务 handler 之前校验。
        ok, why = validate_proposal(
            proposal, require_quote=True,
            require_fact_authority=spec.requires_fact_authority)
        if not ok:
            return RouteResult(ok=False, event_type=event_type, reason=why)
        if spec.validator is not None:
            try:
                verdict = spec.validator(proposal, **kwargs)
            except Exception as e:      # noqa: BLE001 - 校验异常按拒绝
                return RouteResult(
                    ok=False, event_type=event_type,
                    reason=f"validator_exception:{type(e).__name__}: {e}")
            if isinstance(verdict, tuple) and len(verdict) >= 2:
                if not verdict[0]:
                    return RouteResult(
                        ok=False, event_type=event_type,
                        reason=_text(verdict[1]) or "validator_rejected")
            elif isinstance(verdict, dict):
                if verdict.get("ok") is False:
                    return RouteResult(
                        ok=False, event_type=event_type,
                        reason=_text(verdict.get("reason"))
                        or "validator_rejected")
            elif verdict is False:
                return RouteResult(ok=False, event_type=event_type,
                                   reason="validator_rejected")
        result = None
        if spec.handler is not None:
            try:
                result = spec.handler(proposal, **kwargs)
            except Exception as e:      # noqa: BLE001 - handler 异常落 reason
                return RouteResult(
                    ok=False, event_type=event_type,
                    reason=f"handler_exception:{type(e).__name__}: {e}")
        return RouteResult(ok=True, event_type=event_type, result=result)

    def route(self, proposal: EventProposal, **kwargs) -> RouteResult:
        return self.dispatch(proposal, **kwargs)


_DEFAULT_ROUTER = Router()


def default_router() -> Router:
    return _DEFAULT_ROUTER


def register_handler(event_type: str, handler: Callable | None = None, *,
                     validator: Callable | None = None,
                     requires_fact_authority: bool = True) -> None:
    _DEFAULT_ROUTER.register(
        event_type, handler, validator=validator,
        requires_fact_authority=requires_fact_authority)


def dispatch(proposal: EventProposal, **kwargs) -> RouteResult:
    return _DEFAULT_ROUTER.dispatch(proposal, **kwargs)


# ============================================================
# world.time 内置 schema（Phase 4；只收 KP 输出 fact_proposal）
# ============================================================
WORLD_TIME_EVENT_TYPE = "world.time"
WORLD_TIME_ACTIONS = ("brief", "substantial", "long_travel")

_WORLD_TIME_SYSTEM = (
    "你是时间消耗抽取器。只从【KP 叙事】判断本轮玩家行动消耗的时间，"
    "输出一个 JSON 对象，不要解释。\n"
    "字段：\n"
    "- action_type: \"brief\"（短距离移动/连续短行动，不消耗时段）、"
    "\"substantial\"（中距离移动/实质行动，消耗 1 时段）、"
    "\"long_travel\"（长距离移动，共消耗 2 时段，分两轮推进）；"
    "本轮没有明显时间消耗时为 null。\n"
    "- reason: 一句话说明判断依据；action_type=long_travel 时必填。\n"
    "- quote: 从【KP 叙事】逐字摘录能支撑该判断的原句；无 action_type 时为空字符串。\n"
    "只输出：{\"action_type\": ..., \"reason\": ..., \"quote\": ...}"
)


def _world_time_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    return [
        {"role": "system", "content": _WORLD_TIME_SYSTEM},
        {"role": "user", "content": "【KP 叙事】\n" + _text(narrative)},
    ]


def _world_time_parse(raw: str, source, context: dict) -> SchemaParseResult:
    """world.time schema 解析：字段/引文校验；坏输入不抛、不产提案。"""
    ctx = context if isinstance(context, dict) else {}
    kp_text = _text(ctx.get("kp_text"))
    if not kp_text:
        kp_text = _text(ctx.get("narrative"))
    if not kp_text and isinstance(source, Source):
        kp_text = source.quote
    blob = extract_json_object(raw)
    if not blob:
        return SchemaParseResult(json_ok=False, ok=False, error="json_invalid")
    try:
        data = json.loads(blob)
    except (TypeError, ValueError):
        return SchemaParseResult(json_ok=False, ok=False, error="json_invalid")
    if not isinstance(data, dict):
        return SchemaParseResult(json_ok=False, ok=False, error="json_invalid")
    obj = data
    for key in (WORLD_TIME_EVENT_TYPE, "world_time", "time", "action"):
        val = data.get(key)
        if isinstance(val, dict):
            obj = val
            break
    action = _text(obj.get("action_type")).lower()
    reason = _text(obj.get("reason"))
    quote = _text(obj.get("quote"))
    meta = {"action_type": action, "reason": reason}
    if not action or action in ("null", "none"):
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta=meta)
    if action not in WORLD_TIME_ACTIONS:
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="action_type_invalid", meta=meta)
    if action == "long_travel" and not reason:
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="long_travel_reason_missing", meta=meta)
    if not quote:
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="quote_missing", meta=meta)
    if not quote_verbatim(quote, kp_text):
        return SchemaParseResult(json_ok=True, ok=False, quote_ok=False,
                                 error="quote_not_verbatim", meta=meta)
    proposal = EventProposal(
        type=WORLD_TIME_EVENT_TYPE,
        payload={"action_type": action, "reason": reason, "quote": quote},
        quote=quote,
        modality="asserted",
        confidence=0.5,
        source=source if isinstance(source, Source) else None,
    )
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=[proposal], meta=meta)


register_schema(
    WORLD_TIME_EVENT_TYPE,
    build_messages=_world_time_messages,
    parse=_world_time_parse,
    requires_fact_authority=True,
)


# ============================================================
# world.entity 内置 schema（Phase 5；只收 KP 输出 fact_proposal）
# ============================================================
# 字段/枚举/quote 按 coc.entity_scan 现有 scan JSON：
#   {"mentions": [{text, kind, alias_of, candidate_id, preferred_name,
#                  importance, parent_text, slot, identity_slot,
#                  slot_evidence, user_alias, user_quote, negated, (quote)}],
#    "status_changes": [{code, kind, value, item_id, quote}],
#    "item_losses": [{item_name, quote}]}
# item_losses 是 Phase5c 的物品丢失/移除事实提案（只从 KP 叙事抽取，
# quote 必须逐字命中 KP 叙事；程序侧提交阶段经 drop_item → inventory.remove）。
# 本模块只做 schema 解析/必填与引文校验；别名/归一/否定/计划/槽位/
# mention_log/登记权仍在 coc.entity_scan 的程序侧 apply_mentions。
WORLD_ENTITY_EVENT_TYPE = "world.entity"
WORLD_ENTITY_KINDS = ("person", "place", "item", "org")
WORLD_ENTITY_KIND_UNKNOWN = "unknown"
WORLD_ENTITY_IMPORTANCE = ("major", "minor", "ambient")
_WORLD_ENTITY_SLOT_MAX = 60          # 与 entity_model.MAX_SLOT_CHARS 同口径
_WORLD_ENTITY_TRIM_CHARS = (
    " \t\r\n\u3000「」『』“”\"'‘’《》〈〉()（）[]【】{}"
    ",，.。;；:：!！?？、…—-–")


def normalize_entity_mention(text) -> str:
    """称呼归一：去两端空白 + 剥引号/括号/句读（与 entity_scan 同口径）。"""
    return str(text or "").strip().strip(_WORLD_ENTITY_TRIM_CHARS).strip()


def _entity_bool(value) -> bool:
    """解析 AI 布尔字段（negated/preferred_name）：缺省/其他文本一律 false。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    if isinstance(value, (int, float)):
        return bool(value)
    return False


def parse_world_entity_status_changes(raw_changes) -> list[dict]:
    """解析 status_changes 数组（只取字段，不在这里判合法性/落账）。"""
    if not isinstance(raw_changes, list):
        return []
    out: list[dict] = []
    for it in raw_changes:
        if not isinstance(it, dict):
            continue
        value = it.get("value", True)
        if value is None:
            value = True
        out.append({
            "code": str(it.get("code") or "").strip(),
            "kind": str(it.get("kind") or "").strip().lower(),
            "value": value,
            "item_id": str(it.get("item_id") or "").strip(),
            # quote 只去两端空白，保留字面供程序做「叙事原文逐字」校验。
            "quote": str(it.get("quote") or "").strip(),
        })
    return out


def parse_world_entity_item_losses(raw_losses) -> list[dict]:
    """解析 item_losses 数组（只取字段，不在这里判合法性/落账）。

    每条 ``{item_name, quote}``：item_name 只去两端空白（兼容 name 键），
    quote 只 strip 保留字面——是否逐字命中 KP 叙事、物品是否已持有，
    归 schema 解析（quote）与程序侧 apply（归属）校验。
    """
    if not isinstance(raw_losses, list):
        return []
    out: list[dict] = []
    for it in raw_losses:
        if not isinstance(it, dict):
            continue
        item_name = str(it.get("item_name") or it.get("name") or "").strip()
        quote = str(it.get("quote") or "").strip()
        out.append({"item_name": item_name, "quote": quote})
    return out


def _world_entity_item_losses_from_raw(raw: str) -> list[dict]:
    """从 scan JSON 顶层取 item_losses（缺省/坏 JSON → []，不抛）。"""
    blob = extract_json_object(raw)
    if not blob:
        return []
    try:
        data = json.loads(blob)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    return parse_world_entity_item_losses(data.get("item_losses"))


def parse_world_entity_scan(raw: str) -> tuple[list[dict], list[dict], str]:
    """解析 entity_scan 的 scan JSON → (mentions, status_changes, error)。

    与旧 ``entity_scan.parse_scan`` 同口径：单条非 dict / text 为空 → 丢弃该条；
    kind 枚举外 → unknown；importance 枚举外 → ""；布尔缺省 → false；
    ``user_quote`` 只 strip 保留字面（逐字校验在程序侧）。结构错误码保留旧名。
    """
    blob = extract_json_object(raw)
    if not blob:
        return [], [], "json_not_found"
    try:
        data = json.loads(blob)
    except (TypeError, ValueError) as e:
        return [], [], f"json_decode:{e}"
    if not isinstance(data, dict):
        return [], [], "not_object"
    items = data.get("mentions")
    if not isinstance(items, list):
        return [], [], "mentions_not_list"
    mentions: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        text = normalize_entity_mention(it.get("text"))
        if not text:
            continue
        kind = str(it.get("kind") or "").strip().lower()
        if kind not in WORLD_ENTITY_KINDS:
            kind = WORLD_ENTITY_KIND_UNKNOWN
        importance = str(it.get("importance") or "").strip().lower()
        if importance not in WORLD_ENTITY_IMPORTANCE:
            importance = ""
        mention = {
            "text": text,
            "kind": kind,
            "alias_of": normalize_entity_mention(it.get("alias_of")),
            "candidate_id": normalize_entity_mention(
                it.get("candidate_id")),
            "preferred_name": _entity_bool(it.get("preferred_name")),
            "importance": importance,
            "parent_text": normalize_entity_mention(it.get("parent_text")),
            "slot": normalize_entity_mention(
                it.get("slot"))[:_WORLD_ENTITY_SLOT_MAX],
            "identity_slot": normalize_entity_mention(
                it.get("identity_slot"))[:_WORLD_ENTITY_SLOT_MAX],
            "slot_evidence": normalize_entity_mention(
                it.get("slot_evidence")),
            "user_alias": normalize_entity_mention(it.get("user_alias")),
            "user_quote": str(it.get("user_quote") or "").strip(),
            "negated": _entity_bool(it.get("negated")),
        }
        if "quote" in it:
            mention["quote"] = str(it.get("quote") or "").strip()
        mentions.append(mention)
    changes = parse_world_entity_status_changes(data.get("status_changes"))
    return mentions, changes, ""


def _world_entity_messages(context: dict) -> list[dict]:
    """消息由业务侧（entity_scan.scan_messages）组装，内核只透传。

    保留 context.system_prompt/user_content 兜底，便于直接单测 schema。
    """
    ctx = context if isinstance(context, dict) else {}
    messages = ctx.get("messages")
    if isinstance(messages, (list, tuple)) and messages:
        return [dict(m) for m in messages if isinstance(m, dict)]
    system_prompt = _text(ctx.get("system_prompt"))
    user_content = str(ctx.get("user_content") or "")
    if system_prompt or user_content:
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
    return []


def _world_entity_parse(raw: str, source, context: dict) -> SchemaParseResult:
    """world.entity schema 解析：必填/枚举归口 + 引文校验 → EventProposal。

    引文口径（保留 entity_scan 既有语义）：
    · mention 自带的 ``quote`` 若给出且非空，必须逐字命中 KP 叙事，否则该条
      不产提案（单条拒绝，不拖垮整批）；
    · 未给 ``quote`` 时：mention text 命中叙事则用它作 quote，否则用 KP 叙事
      原文作 quote（保留「候选 no_evidence / mention_log / 证据链」程序侧
      后续拒绝语义——这些既有测试要求非逐字提及仍能到达 apply 被拒）；
    · status_changes 原样进 metadata（quote/kind/code 由程序侧既有的
      ``_apply_status_changes`` 逐条校验并记 rejected，不在这里整批丢弃）；
    · item_losses 走 schema 层 quote 校验：quote 非逐字/缺失的行进
      metadata.item_losses_rejected（不产事件行），逐字行进 metadata.item_losses，
      提交阶段由程序侧 drop_item 校验持有/登记并写 possessions。
    """
    ctx = context if isinstance(context, dict) else {}
    kp_text = _text(ctx.get("kp_text"))
    if not kp_text and isinstance(source, Source):
        kp_text = _text(source.quote)
    mentions, status_changes, err = parse_world_entity_scan(raw)
    meta = {
        "status_changes": status_changes,
        "mentions_parsed": len(mentions),
        "quote_rejected": 0,
        "item_losses": [],
        "item_losses_rejected": [],
    }
    if err:
        json_ok = not (err == "json_not_found"
                       or err.startswith("json_decode:"))
        return SchemaParseResult(json_ok=json_ok, ok=False, error=err,
                                 meta=meta)
    # 物品丢失/移除事件：只在 KP 叙事里有逐字 quote 才产结构化事件行；
    # 非逐字/缺 quote 的行进 rejected（程序侧落报告，不写 possessions）。
    valid_losses: list[dict] = []
    rejected_losses: list[dict] = []
    for row in _world_entity_item_losses_from_raw(raw):
        name = _text(row.get("item_name"))
        quote = _text(row.get("quote"))
        if not name:
            rejected_losses.append({"item_name": "", "quote": quote,
                                    "reason": "item_name_missing"})
        elif not quote:
            rejected_losses.append({"item_name": name, "quote": "",
                                    "reason": "quote_missing"})
        elif not quote_verbatim(quote, kp_text):
            rejected_losses.append({"item_name": name, "quote": quote,
                                    "reason": "quote_not_verbatim"})
        else:
            valid_losses.append({"item_name": name, "quote": quote})
    meta["item_losses"] = valid_losses
    meta["item_losses_rejected"] = rejected_losses
    proposals: list[EventProposal] = []
    for m in mentions:
        explicit_quote = _text(m.get("quote"))
        if explicit_quote and not quote_verbatim(explicit_quote, kp_text):
            meta["quote_rejected"] = int(meta.get("quote_rejected") or 0) + 1
            continue
        if explicit_quote:
            quote = explicit_quote
        elif quote_verbatim(m.get("text"), kp_text):
            quote = _text(m.get("text"))
        else:
            # 保留程序侧 no-evidence / 证据链拒绝语义（不在这里整批丢弃）。
            quote = kp_text
        modality = "negated" if _entity_bool(m.get("negated")) else "asserted"
        proposals.append(EventProposal(
            type=WORLD_ENTITY_EVENT_TYPE,
            payload=m,
            quote=quote,
            modality=modality,
            confidence=0.5,
            source=source if isinstance(source, Source) else None,
        ))
    return SchemaParseResult(
        json_ok=True, ok=True, quote_ok=True,
        proposals=proposals, meta=meta)


register_schema(
    WORLD_ENTITY_EVENT_TYPE,
    build_messages=_world_entity_messages,
    parse=_world_entity_parse,
    requires_fact_authority=True,
)


# ============================================================
# Phase 6：HP / NPC / 线索 / 内容 内置 schema
# ============================================================
# 统一约束：只收 KP 输出（source=kp_output → authority=fact_proposal），
# quote 必须逐字命中 KP 叙事；用户输入（proposal）与工具结果（read_only）
# 在 extract_events / Router 两层都被拒。schema 只做形状与引文校验，业务
# 门控/写面仍归各域现有 writer（提交阶段经 commit_round 调一次）。
WORLD_HP_EVENT_TYPE = "world.hp"
HP_SEVERITIES = ("none", "minor", "moderate", "severe", "critical")
HP_CAUSES = ("attack", "environment", "self", "heal", "other")

WORLD_NPC_EVENT_TYPE = "world.npc"
NPC_DEPART_STATUSES = ("nearby", "unknown")

WORLD_CLUE_EVENT_TYPE = "world.clue"

WORLD_CONTENT_EVENT_TYPE = "world.content"
CONTENT_TYPES = ("address", "message", "clue", "name", "other")

# Phase 7：剩余 KP 工具的后台 schema（只收 KP 输出 fact_proposal）。
# 控制类（玩家明示的模式切换）单独走 user_input proposal，不进入事实 schema。
WORLD_TIME_CONTEXT_EVENT_TYPE = "world.time_context"
WORLD_NOTE_TEMP_EVENT_TYPE = "world.note_temp"
WORLD_AMMO_EVENT_TYPE = "world.ammo"
WORLD_UNDERCURRENT_EVENT_TYPE = "world.undercurrent"
WORLD_MAJOR_EVENT_EVENT_TYPE = "world.major_event"
WORLD_BOND_EVENT_EVENT_TYPE = "world.bond_event"
CONTROL_SLICE_MODE_EVENT_TYPE = "control.slice_mode"


def _unwrap_json(raw: str, keys: tuple[str, ...]):
    """取 JSON 对象（可包一层域键）；失败返回 (None, false, error)。"""
    blob = extract_json_object(raw)
    if not blob:
        return None, False, "json_invalid"
    try:
        data = json.loads(blob)
    except (TypeError, ValueError):
        return None, False, "json_invalid"
    if not isinstance(data, dict):
        return None, False, "json_invalid"
    obj = data
    for key in keys:
        val = data.get(key)
        if isinstance(val, dict):
            obj = val
            break
    return obj, True, ""


def _kp_text_of(context: dict, source) -> str:
    ctx = context if isinstance(context, dict) else {}
    kp = _text(ctx.get("kp_text"))
    if not kp:
        kp = _text(ctx.get("narrative"))
    if not kp and isinstance(source, Source):
        kp = _text(source.quote)
    return kp


def _known_npc_lines(context: dict) -> str:
    ctx = context if isinstance(context, dict) else {}
    rows = ctx.get("known_npcs")
    lines = []
    for row in (rows if isinstance(rows, (list, tuple)) else ()):
        if isinstance(row, dict):
            nm = _text(row.get("name"))
            nid = _text(row.get("id") or row.get("npc_id"))
        else:
            nm, nid = _text(row), ""
        if nm or nid:
            lines.append(f"- {nm}（{nid}）" if nid else f"- {nm}")
    return "\n".join(lines)


# ---- world.hp ----
_HP_SYSTEM = (
    "你是 HP 变化抽取器。只从【KP 叙事】判断玩家角色本轮是否发生 HP 变化，"
    "输出一个 JSON 对象，不要解释。字段：\n"
    "- severity: 受伤严重度 none/minor/moderate/severe/critical；无受伤填 null。\n"
    "- delta: 仅治疗/恢复用正整数；受伤不要填 delta。无变化填 null。\n"
    "- evidence: 支撑受伤的【KP 叙事】逐字原句（severity 非 none 或 delta<0 时必填）。\n"
    "- quote: 支撑 HP 变化判断的【KP 叙事】逐字原句（有变化时必填）。\n"
    "- cause: attack/environment/self/heal/other（可空）。\n"
    "- reason: 一句话说明；injury_key: 可空。\n"
    "没有 HP 变化时 severity/delta 都为 null。只输出："
    "{\"severity\":...,\"delta\":...,\"evidence\":...,\"quote\":...,"
    "\"cause\":...,\"reason\":...,\"injury_key\":...}"
)


def _world_hp_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    return [
        {"role": "system", "content": _HP_SYSTEM},
        {"role": "user", "content": "【KP 叙事】\n" + _text(narrative)},
    ]


def _world_hp_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_HP_EVENT_TYPE, "world_hp", "hp"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    severity = _text(obj.get("severity")).lower()
    raw_delta = obj.get("delta")
    evidence = _text(obj.get("evidence"))
    quote = _text(obj.get("quote"))
    cause = _text(obj.get("cause")).lower()
    reason = _text(obj.get("reason"))
    injury_key = _text(obj.get("injury_key"))
    meta = {"severity": severity, "delta": raw_delta, "cause": cause,
            "reason": reason}
    delta = None
    if raw_delta is not None:
        if isinstance(raw_delta, bool) or not isinstance(raw_delta, int):
            return SchemaParseResult(json_ok=True, ok=False,
                                     error="delta_invalid", meta=meta)
        delta = raw_delta
        if delta == 0:
            return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                     proposals=[], meta=meta)
    else:
        if not severity:
            return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                     proposals=[], meta=meta)
        if severity not in HP_SEVERITIES:
            return SchemaParseResult(json_ok=True, ok=False,
                                     error="severity_invalid", meta=meta)
        if severity == "none":
            return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                     proposals=[], meta=meta)
    if cause and cause not in HP_CAUSES:
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="cause_invalid", meta=meta)
    # 受伤（severity 非 none / 负 delta）必须有逐字证据；正 delta 只需逐字
    # 支撑句（quote），不伪造受伤 claim。
    needs_evidence = (delta is None and severity not in ("", "none")) or (
        delta is not None and delta < 0)
    if needs_evidence:
        if not evidence:
            return SchemaParseResult(json_ok=True, ok=False,
                                     error="evidence_missing", meta=meta)
        if not quote_verbatim(evidence, kp_text):
            return SchemaParseResult(json_ok=True, ok=False, quote_ok=False,
                                     error="quote_not_verbatim", meta=meta)
        quote = evidence
    if not quote:
        if delta is not None and delta > 0:
            quote = reason
        if not quote:
            return SchemaParseResult(json_ok=True, ok=False,
                                     error="quote_missing", meta=meta)
    if not quote_verbatim(quote, kp_text):
        return SchemaParseResult(json_ok=True, ok=False, quote_ok=False,
                                 error="quote_not_verbatim", meta=meta)
    payload = {
        "severity": severity,
        "delta": delta,
        "evidence": evidence if needs_evidence else _text(obj.get("evidence")),
        "quote": quote,
        "cause": cause,
        "reason": reason,
        "injury_key": injury_key,
    }
    proposal = EventProposal(
        type=WORLD_HP_EVENT_TYPE, payload=payload, quote=quote,
        modality="asserted", confidence=0.6,
        source=source if isinstance(source, Source) else None)
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=[proposal], meta=meta)


register_schema(
    WORLD_HP_EVENT_TYPE,
    build_messages=_world_hp_messages,
    parse=_world_hp_parse,
    requires_fact_authority=True,
)


# ---- world.npc ----
_NPC_SYSTEM = (
    "你是 NPC 后台状态抽取器。只从【KP 叙事】抽取玩家视角外的 NPC 状态变化"
    "与离场，输出一个 JSON 对象，不要解释。字段：\n"
    "- updates: 数组，每项 {npc: 登记名, npc_id: 可空, relation_note: 关系状态（≤30字）,"
    " history_note: 视角外事件（≤40字）, rumor: 传闻（≤40字）, quote: 逐字原句}。\n"
    "- departures: 数组，每项 {npc: 登记名, npc_id: 可空, to: nearby/unknown,"
    " reason: 原因（≤60字）, place: 最后已知地点（≤40字）, quote: 逐字原句}。\n"
    "只记录 KP 叙事里明确写出的变化；quote 必须逐字摘录【KP 叙事】原句。"
    "没有就输出 {\"updates\":[],\"departures\":[]}。"
)


def _world_npc_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    known = _known_npc_lines(ctx)
    user = "【KP 叙事】\n" + _text(narrative)
    if known:
        user += "\n\n【已登记 NPC】\n" + known
    return [
        {"role": "system", "content": _NPC_SYSTEM},
        {"role": "user", "content": user},
    ]


def _world_npc_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_NPC_EVENT_TYPE, "world_npc", "npc"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    proposals: list[EventProposal] = []
    rejected: list[dict] = []
    updates = obj.get("updates")
    departures = obj.get("departures")
    for kind, rows in (("update", updates), ("depart", departures)):
        if rows is None:
            continue
        if not isinstance(rows, list):
            return SchemaParseResult(json_ok=True, ok=False,
                                     error=f"{kind}s_not_list")
        for row in rows:
            if not isinstance(row, dict):
                continue
            npc = _text(row.get("npc") or row.get("name"))
            npc_id = _text(row.get("npc_id"))
            quote = _text(row.get("quote"))
            if not npc and not npc_id:
                rejected.append({"action": kind, "reason": "npc_missing"})
                continue
            if not quote:
                rejected.append({"action": kind, "npc": npc or npc_id,
                                 "reason": "quote_missing"})
                continue
            if not quote_verbatim(quote, kp_text):
                rejected.append({"action": kind, "npc": npc or npc_id,
                                 "reason": "quote_not_verbatim"})
                continue
            if kind == "update":
                payload = {
                    "action": "update", "npc": npc, "npc_id": npc_id,
                    "relation_note": _text(row.get("relation_note"))[:30],
                    "history_note": _text(row.get("history_note"))[:40],
                    "rumor": _text(row.get("rumor"))[:40],
                    "quote": quote,
                }
            else:
                to = _text(row.get("to")).lower()
                if to not in NPC_DEPART_STATUSES:
                    to = "nearby"
                payload = {
                    "action": "depart", "npc": npc, "npc_id": npc_id,
                    "to": to,
                    "reason": _text(row.get("reason"))[:60],
                    "place": _text(row.get("place"))[:40],
                    "quote": quote,
                }
            proposals.append(EventProposal(
                type=WORLD_NPC_EVENT_TYPE, payload=payload, quote=quote,
                modality="asserted", confidence=0.5,
                source=source if isinstance(source, Source) else None))
    meta = {"updates": len(updates or []) if isinstance(updates, list) else 0,
            "departures": len(departures or [])
            if isinstance(departures, list) else 0,
            "rejected": rejected}
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=proposals, meta=meta)


register_schema(
    WORLD_NPC_EVENT_TYPE,
    build_messages=_world_npc_messages,
    parse=_world_npc_parse,
    requires_fact_authority=True,
)


# ---- world.clue ----
_CLUE_SYSTEM = (
    "你是线索抽取器。只从【KP 叙事】抽取玩家本轮新发现或确立的线索，"
    "输出一个 JSON 对象，不要解释。字段：\n"
    "- clues: 数组，每项 {name: 线索名（≤20字）, content: 一句话内容（≤60字）,"
    " prereqs: 前置线索名数组, is_counter: 布尔, counter_layer: mislead/undercurrent,"
    " linked_entity: 关联实体名或 ID（可空）, quote: 逐字原句}。\n"
    "只记录叙事里确实确立的线索；quote 必须逐字摘录【KP 叙事】原句。"
    "没有新线索就输出 {\"clues\":[]}。"
)


def _world_clue_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    return [
        {"role": "system", "content": _CLUE_SYSTEM},
        {"role": "user", "content": "【KP 叙事】\n" + _text(narrative)},
    ]


def _world_clue_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_CLUE_EVENT_TYPE, "world_clue", "clue"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    rows = obj.get("clues")
    if rows is None:
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta={"clues": 0,
                                                     "rejected": []})
    if not isinstance(rows, list):
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="clues_not_list")
    proposals: list[EventProposal] = []
    rejected: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = _text(row.get("name"))
        quote = _text(row.get("quote"))
        if not name:
            rejected.append({"name": "", "reason": "name_missing"})
            continue
        if not quote:
            rejected.append({"name": name, "reason": "quote_missing"})
            continue
        if not quote_verbatim(quote, kp_text):
            rejected.append({"name": name, "reason": "quote_not_verbatim"})
            continue
        counter_layer = _text(row.get("counter_layer")).lower()
        if counter_layer not in ("mislead", "undercurrent"):
            counter_layer = "mislead" if bool(row.get("is_counter")) else ""
        payload = {
            "name": name[:20],
            "content": _text(row.get("content"))[:60],
            "prereqs": [str(p) for p in (row.get("prereqs") or [])
                        if str(p or "").strip()],
            "is_counter": bool(row.get("is_counter")),
            "counter_layer": counter_layer,
            "linked_entity": _text(row.get("linked_entity")),
            "quote": quote,
        }
        proposals.append(EventProposal(
            type=WORLD_CLUE_EVENT_TYPE, payload=payload, quote=quote,
            modality="asserted", confidence=0.5,
            source=source if isinstance(source, Source) else None))
    meta = {"clues": len(rows), "rejected": rejected}
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=proposals, meta=meta)


register_schema(
    WORLD_CLUE_EVENT_TYPE,
    build_messages=_world_clue_messages,
    parse=_world_clue_parse,
    requires_fact_authority=True,
)


# ---- world.content ----
_CONTENT_SYSTEM = (
    "你是可追踪内容抽取器。只从【KP 叙事】抽取可追踪内容（地址/留言/密码/日期/人名等），"
    "输出一个 JSON 对象，不要解释。字段：\n"
    "- contents: 数组，每项 {entity: 挂靠实体名或 ID, entity_id: 可空,"
    " content_type: address/message/clue/name/other, content_data: 字符串或对象,"
    " quote: 逐字原句}。\n"
    "只记录叙事里明确出现的内容；quote 必须逐字摘录【KP 叙事】原句。"
    "没有就输出 {\"contents\":[]}。"
)


def _world_content_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    return [
        {"role": "system", "content": _CONTENT_SYSTEM},
        {"role": "user", "content": "【KP 叙事】\n" + _text(narrative)},
    ]


def _world_content_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_CONTENT_EVENT_TYPE, "world_content", "content"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    rows = obj.get("contents")
    if rows is None:
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta={"contents": 0,
                                                     "rejected": []})
    if not isinstance(rows, list):
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="contents_not_list")
    proposals: list[EventProposal] = []
    rejected: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entity = _text(row.get("entity"))
        entity_id = _text(row.get("entity_id"))
        quote = _text(row.get("quote"))
        data = row.get("content_data")
        ctype = _text(row.get("content_type")).lower()
        if not entity and not entity_id:
            rejected.append({"entity": "", "reason": "entity_missing"})
            continue
        if not quote:
            rejected.append({"entity": entity or entity_id,
                             "reason": "quote_missing"})
            continue
        if not quote_verbatim(quote, kp_text):
            rejected.append({"entity": entity or entity_id,
                             "reason": "quote_not_verbatim"})
            continue
        if ctype not in CONTENT_TYPES:
            ctype = "other"
        if isinstance(data, dict):
            if not data:
                rejected.append({"entity": entity or entity_id,
                                 "reason": "content_data_missing"})
                continue
        elif not _text(data):
            rejected.append({"entity": entity or entity_id,
                             "reason": "content_data_missing"})
            continue
        payload = {
            "entity": entity,
            "entity_id": entity_id,
            "content_type": ctype,
            "content_data": data,
            "quote": quote,
        }
        proposals.append(EventProposal(
            type=WORLD_CONTENT_EVENT_TYPE, payload=payload, quote=quote,
            modality="asserted", confidence=0.5,
            source=source if isinstance(source, Source) else None))
    meta = {"contents": len(rows), "rejected": rejected}
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=proposals, meta=meta)


register_schema(
    WORLD_CONTENT_EVENT_TYPE,
    build_messages=_world_content_messages,
    parse=_world_content_parse,
    requires_fact_authority=True,
)


# ============================================================
# Phase 7：剩余 KP 工具内置 schema（只收 KP 输出 fact_proposal）
# ============================================================
# 统一约束：source=kp_output → authority=fact_proposal；quote 必须逐字命中
# KP 叙事。业务门控/写面仍归各域现有 writer（提交阶段经 commit_round 调一次）。

# ---- world.time_context（原 gen__note_time_context）----
_TIME_CONTEXT_SYSTEM = (
    "你是时间上下文抽取器。只从【KP 叙事】抽取本轮明确写出的当前季节/年份"
    "（例如「深秋」「1926年」），输出一个 JSON 对象，不要解释。字段：\n"
    "- year: 字符串，可空；\n"
    "- season: 字符串，可空；\n"
    "- quote: 支撑判断的【KP 叙事】逐字原句；year/season 都为空时留空。\n"
    "只记录叙事里明确出现的年份/季节；没有就输出 "
    "{\"year\":\"\",\"season\":\"\",\"quote\":\"\"}。"
)


def _time_context_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    return [
        {"role": "system", "content": _TIME_CONTEXT_SYSTEM},
        {"role": "user", "content": "【KP 叙事】\n" + _text(narrative)},
    ]


def _world_time_context_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_TIME_CONTEXT_EVENT_TYPE, "world_time_context",
              "time_context"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    year = _text(obj.get("year"))
    season = _text(obj.get("season"))
    quote = _text(obj.get("quote"))
    if not year and not season:
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta={"year": "", "season": ""})
    if not quote:
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="quote_missing",
                                 meta={"year": year, "season": season})
    if not quote_verbatim(quote, kp_text):
        return SchemaParseResult(json_ok=True, ok=False, quote_ok=False,
                                 error="quote_not_verbatim",
                                 meta={"year": year, "season": season})
    proposal = EventProposal(
        type=WORLD_TIME_CONTEXT_EVENT_TYPE,
        payload={"year": year, "season": season, "quote": quote},
        quote=quote, modality="asserted", confidence=0.5,
        source=source if isinstance(source, Source) else None)
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=[proposal],
                             meta={"year": year, "season": season})


register_schema(
    WORLD_TIME_CONTEXT_EVENT_TYPE,
    build_messages=_time_context_messages,
    parse=_world_time_context_parse,
    requires_fact_authority=True,
)


# ---- world.note_temp（原 gen__note_temp）----
_NOTE_TEMP_SYSTEM = (
    "你是临时便签抽取器。只从【KP 叙事】抽取值得记入临时便签的痕迹/异常行为/"
    "关键信息，输出一个 JSON 对象，不要解释。字段：\n"
    "- notes: 数组，每项 {text: 便签内容（≤60字）, kind: 临时线索/异常行为/"
    "对话信息/观察, quote: 逐字原句}。\n"
    "只记录叙事里确实写出的内容；quote 必须逐字摘录【KP 叙事】原句。"
    "没有就输出 {\"notes\":[]}。"
)


def _note_temp_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    return [
        {"role": "system", "content": _NOTE_TEMP_SYSTEM},
        {"role": "user", "content": "【KP 叙事】\n" + _text(narrative)},
    ]


def _world_note_temp_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_NOTE_TEMP_EVENT_TYPE, "world_note_temp", "note_temp"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    rows = obj.get("notes")
    if rows is None:
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta={"notes": 0,
                                                     "rejected": []})
    if not isinstance(rows, list):
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="notes_not_list")
    proposals: list[EventProposal] = []
    rejected: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = _text(row.get("text"))[:60]
        quote = _text(row.get("quote"))
        if not text:
            rejected.append({"text": "", "reason": "text_missing"})
            continue
        if not quote:
            rejected.append({"text": text, "reason": "quote_missing"})
            continue
        if not quote_verbatim(quote, kp_text):
            rejected.append({"text": text, "reason": "quote_not_verbatim"})
            continue
        kind = _text(row.get("kind")) or "观察"
        payload = {"text": text, "kind": kind, "quote": quote}
        proposals.append(EventProposal(
            type=WORLD_NOTE_TEMP_EVENT_TYPE, payload=payload, quote=quote,
            modality="asserted", confidence=0.5,
            source=source if isinstance(source, Source) else None))
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=proposals,
                             meta={"notes": len(rows), "rejected": rejected})


register_schema(
    WORLD_NOTE_TEMP_EVENT_TYPE,
    build_messages=_note_temp_messages,
    parse=_world_note_temp_parse,
    requires_fact_authority=True,
)


# ---- world.ammo（原 gen__use_ammo）----
_AMMO_SYSTEM = (
    "你是弹药消耗抽取器。只从【KP 叙事】抽取本轮明确写出的弹药消耗"
    "（开火/换弹/清点等实际扣减的发数），输出一个 JSON 对象，不要解释。字段：\n"
    "- shots: 数组，每项 {item_id: 可空, item_name: 物品名, rounds: 正整数,"
    " quote: 逐字原句}。\n"
    "只记录【已登记可计数物品】中本轮确实消耗的弹药；quote 必须逐字摘录"
    "【KP 叙事】原句。不要把玩家输入当事实，没有就输出 {\"shots\":[]}。"
)


def _known_ammo_lines(context: dict) -> str:
    ctx = context if isinstance(context, dict) else {}
    rows = ctx.get("known_items")
    lines = []
    for row in (rows if isinstance(rows, (list, tuple)) else ()):
        if not isinstance(row, dict):
            continue
        nm = _text(row.get("name"))
        iid = _text(row.get("id") or row.get("item_id"))
        count = row.get("count")
        if nm or iid:
            lines.append(f"- {nm}（{iid}）：余 {count}")
    return "\n".join(lines)


def _ammo_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    user = "【KP 叙事】\n" + _text(narrative)
    known = _known_ammo_lines(ctx)
    if known:
        user += "\n\n【已登记可计数物品】\n" + known
    return [
        {"role": "system", "content": _AMMO_SYSTEM},
        {"role": "user", "content": user},
    ]


def _world_ammo_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_AMMO_EVENT_TYPE, "world_ammo", "ammo"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    rows = obj.get("shots")
    if rows is None:
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta={"shots": 0,
                                                     "rejected": []})
    if not isinstance(rows, list):
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="shots_not_list")
    proposals: list[EventProposal] = []
    rejected: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        item_id = _text(row.get("item_id"))
        item_name = _text(row.get("item_name") or row.get("name"))
        quote = _text(row.get("quote"))
        raw_rounds = row.get("rounds")
        if not item_id and not item_name:
            rejected.append({"item": "", "reason": "item_missing"})
            continue
        if isinstance(raw_rounds, bool) or not isinstance(raw_rounds, int) \
                or raw_rounds <= 0:
            rejected.append({"item": item_id or item_name,
                             "reason": "rounds_invalid"})
            continue
        if not quote:
            rejected.append({"item": item_id or item_name,
                             "reason": "quote_missing"})
            continue
        if not quote_verbatim(quote, kp_text):
            rejected.append({"item": item_id or item_name,
                             "reason": "quote_not_verbatim"})
            continue
        payload = {"item_id": item_id, "item_name": item_name,
                   "rounds": int(raw_rounds), "quote": quote}
        proposals.append(EventProposal(
            type=WORLD_AMMO_EVENT_TYPE, payload=payload, quote=quote,
            modality="asserted", confidence=0.5,
            source=source if isinstance(source, Source) else None))
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=proposals,
                             meta={"shots": len(rows), "rejected": rejected})


register_schema(
    WORLD_AMMO_EVENT_TYPE,
    build_messages=_ammo_messages,
    parse=_world_ammo_parse,
    requires_fact_authority=True,
)


# ---- world.undercurrent（原 gen__reveal_undercurrent）----
_UNDERCURRENT_SYSTEM = (
    "你是暗流揭示抽取器。只从【KP 叙事】抽取本轮是否把玩家对异样/闲话/背景的"
    "主动关注落成了具体揭示（环境异样/旁人闲谈/物品痕迹/旧事线索），"
    "输出一个 JSON 对象，不要解释。字段：\n"
    "- reveals: 数组，每项 {query: 玩家关注什么（≤40字）, quote: 逐字原句}。\n"
    "只记录叙事中实际揭示的内容；quote 必须逐字摘录【KP 叙事】原句。"
    "没有就输出 {\"reveals\":[]}。"
)


def _undercurrent_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    return [
        {"role": "system", "content": _UNDERCURRENT_SYSTEM},
        {"role": "user", "content": "【KP 叙事】\n" + _text(narrative)},
    ]


def _world_undercurrent_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_UNDERCURRENT_EVENT_TYPE, "world_undercurrent",
              "undercurrent"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    rows = obj.get("reveals")
    if rows is None:
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta={"reveals": 0,
                                                     "rejected": []})
    if not isinstance(rows, list):
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="reveals_not_list")
    proposals: list[EventProposal] = []
    rejected: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        query = _text(row.get("query"))[:40]
        quote = _text(row.get("quote"))
        if not quote:
            rejected.append({"query": query, "reason": "quote_missing"})
            continue
        if not quote_verbatim(quote, kp_text):
            rejected.append({"query": query, "reason": "quote_not_verbatim"})
            continue
        payload = {"query": query, "quote": quote}
        proposals.append(EventProposal(
            type=WORLD_UNDERCURRENT_EVENT_TYPE, payload=payload, quote=quote,
            modality="asserted", confidence=0.5,
            source=source if isinstance(source, Source) else None))
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=proposals,
                             meta={"reveals": len(rows), "rejected": rejected})


register_schema(
    WORLD_UNDERCURRENT_EVENT_TYPE,
    build_messages=_undercurrent_messages,
    parse=_world_undercurrent_parse,
    requires_fact_authority=True,
)


# ---- world.major_event（原 gen__stage_major_event）----
_MAJOR_EVENT_SYSTEM = (
    "你是重大变故抽取器。只从【KP 叙事】抽取本轮明确宣告或落定的重大变故"
    "（影响世界的大事件），输出一个 JSON 对象，不要解释。字段：\n"
    "- events: 数组，每项 {name: 变故名（≤16字）, scale: 轻/中/重（缺省中）,"
    " quote: 逐字原句}。\n"
    "只记录叙事中明确发生的重大变故，不把比喻/假设/传闻当变故；"
    "quote 必须逐字摘录【KP 叙事】原句。没有就输出 {\"events\":[]}。"
)


def _major_event_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    return [
        {"role": "system", "content": _MAJOR_EVENT_SYSTEM},
        {"role": "user", "content": "【KP 叙事】\n" + _text(narrative)},
    ]


def _world_major_event_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_MAJOR_EVENT_EVENT_TYPE, "world_major_event",
              "major_event"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    rows = obj.get("events")
    if rows is None:
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta={"events": 0,
                                                     "rejected": []})
    if not isinstance(rows, list):
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="events_not_list")
    proposals: list[EventProposal] = []
    rejected: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = _text(row.get("name"))[:16]
        quote = _text(row.get("quote"))
        if not name:
            rejected.append({"name": "", "reason": "name_missing"})
            continue
        if not quote:
            rejected.append({"name": name, "reason": "quote_missing"})
            continue
        if not quote_verbatim(quote, kp_text):
            rejected.append({"name": name, "reason": "quote_not_verbatim"})
            continue
        scale = _text(row.get("scale"))
        if scale not in ("轻", "中", "重"):
            scale = "中"
        payload = {"name": name, "scale": scale, "quote": quote}
        proposals.append(EventProposal(
            type=WORLD_MAJOR_EVENT_EVENT_TYPE, payload=payload, quote=quote,
            modality="asserted", confidence=0.5,
            source=source if isinstance(source, Source) else None))
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=proposals,
                             meta={"events": len(rows), "rejected": rejected})


register_schema(
    WORLD_MAJOR_EVENT_EVENT_TYPE,
    build_messages=_major_event_messages,
    parse=_world_major_event_parse,
    requires_fact_authority=True,
)


# ---- world.bond_event（原 gen__bond_event）----
_BOND_SYSTEM = (
    "你是社交默契抽取器。只从【KP 叙事】抽取 PC 与已登记 NPC 之间本轮新发生的"
    "关系质变或默契瞬间（共同秘密/相视一笑/共历危机等），输出一个 JSON 对象，"
    "不要解释。字段：\n"
    "- bonds: 数组，每项 {npc_id: 可空, npc_name: 登记名, event_type: 事件类型"
    "（≤16字）, note: 备注（≤30字，可空）, quote: 逐字原句}。\n"
    "只记录叙事中明确写出、对象是具体 NPC 的默契；quote 必须逐字摘录"
    "【KP 叙事】原句。没有就输出 {\"bonds\":[]}。"
)


def _bond_messages(context: dict) -> list[dict]:
    ctx = context if isinstance(context, dict) else {}
    narrative = ctx.get("narrative")
    if narrative is None:
        narrative = ctx.get("kp_text", "")
    known = _known_npc_lines(ctx)
    user = "【KP 叙事】\n" + _text(narrative)
    if known:
        user += "\n\n【已登记 NPC】\n" + known
    return [
        {"role": "system", "content": _BOND_SYSTEM},
        {"role": "user", "content": user},
    ]


def _world_bond_event_parse(raw: str, source, context: dict) -> SchemaParseResult:
    ctx = context if isinstance(context, dict) else {}
    kp_text = _kp_text_of(ctx, source)
    obj, ok, err = _unwrap_json(
        raw, (WORLD_BOND_EVENT_EVENT_TYPE, "world_bond_event", "bond_event"))
    if not ok:
        return SchemaParseResult(json_ok=False, ok=False, error=err)
    rows = obj.get("bonds")
    if rows is None:
        return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                 proposals=[], meta={"bonds": 0,
                                                     "rejected": []})
    if not isinstance(rows, list):
        return SchemaParseResult(json_ok=True, ok=False,
                                 error="bonds_not_list")
    proposals: list[EventProposal] = []
    rejected: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        npc_id = _text(row.get("npc_id"))
        npc_name = _text(row.get("npc_name") or row.get("npc"))
        quote = _text(row.get("quote"))
        if not npc_id and not npc_name:
            rejected.append({"npc": "", "reason": "npc_missing"})
            continue
        if not quote:
            rejected.append({"npc": npc_name or npc_id,
                             "reason": "quote_missing"})
            continue
        if not quote_verbatim(quote, kp_text):
            rejected.append({"npc": npc_name or npc_id,
                             "reason": "quote_not_verbatim"})
            continue
        event_type = _text(row.get("event_type"))[:16] or "共处经历"
        note = _text(row.get("note"))[:30]
        payload = {"npc_id": npc_id, "npc_name": npc_name,
                   "event_type": event_type, "note": note, "quote": quote}
        proposals.append(EventProposal(
            type=WORLD_BOND_EVENT_EVENT_TYPE, payload=payload, quote=quote,
            modality="asserted", confidence=0.5,
            source=source if isinstance(source, Source) else None))
    return SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                             proposals=proposals,
                             meta={"bonds": len(rows), "rejected": rejected})


register_schema(
    WORLD_BOND_EVENT_EVENT_TYPE,
    build_messages=_bond_messages,
    parse=_world_bond_event_parse,
    requires_fact_authority=True,
)
