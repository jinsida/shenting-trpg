# -*- coding: utf-8 -*-
"""工具两阶段（提案态 → 提交态）P1 最小纵向切片
====================================================

本模块是 ``docs/TOOL-TWO-PHASE.md`` P1 的契约与作用域内核：

  · ``ToolProposal`` / ``ProposalScope`` / ``EvidenceAnchor`` /
    ``CommitReceipt`` / ``RoundCommitReport`` 五个协议对象；
  · 幂等键函数（session/round/call_seq/tool/canonical args）；
  · ``ProposalScope`` 的轮级临时账本与「基线 + 已提案」读己写视图；
  · 单一提交口 ``commit_round``（S6）：整体校验 → 依赖拓扑 → 证据重解析 →
    按序应用 → 回执；应用/存档失败恢复快照、清空回执，可重试；
  · ``rollback_scope``：丢弃未提交提案 / 提交后未落盘回滚；重复调用幂等。

边界（P1 刻意不做）
-------------------
  · 模块加载期不导入 ``coc/``、不读实例 ``config``（只读 env 开关 + 公开 StateStore
    写口）；实体条目/坐标两类 op 在提交口惰性解析 ``coc.entity_model`` 的公开
    写口（add_entry / set_placement）；
  · 不新增状态类型、不把回执写入 StateStore（P1 只在内存/单进程内幂等）；
  · 不迁移任何生产工具、不迁移 S4/S5、不改提示词/schema；
  · 本模块通过 ``StateStore`` 既有公开写方法（create_entity / update_entity /
    set_entity_field / set_data / append_event / write_foundation / add_tag）与
    ``coc.entity_model`` 公开写口（add_entry / set_placement）落库，不直接改
    其内部字典。

依据宪法
--------
· 分工原则：程序只校验「引文逐字存在 / 锚点有效 / 结构合法」并做原子提交，
  不判断叙事上该不该变；
· AI 判断权保留：提案只记录客观写操作与证据，不预判、不接管、不兜底；
· 开关法：``TOOL_TWO_PHASE_ENABLED`` 缺省 0；关态调用面不进入本模块；
· 有序度：依赖失败只拒绝相关提案，不半应用、不循环、不阻断本轮正文；
· 剃刀：复用 StateStore.snapshot/restore 与公开写口，不新增第二套事务/写口。
"""
from __future__ import annotations

import copy
import hashlib
import importlib
import itertools
import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import state_access

# ---------------------------------------------------------------------------
# 开关与常量
# ---------------------------------------------------------------------------
TOOL_TWO_PHASE_ENV = "TOOL_TWO_PHASE_ENABLED"
PROTOCOL_VERSION = 1

PROPOSAL_STATUSES = frozenset({
    "proposed", "validated", "accepted", "deferred", "pending",
    "committed", "rejected", "expired", "merged",
})
OPEN_PROPOSAL_STATUSES = frozenset({
    "proposed", "validated", "accepted", "deferred",
})
ANCHOR_STATUSES = frozenset({"active", "stale", "superseded"})

# ---------------------------------------------------------------------------
# Phase 2 轮级事务内核契约：Source → authority / 合并键 / 生命周期
# ---------------------------------------------------------------------------
SOURCE_USER_INPUT = "user_input"
SOURCE_KP_OUTPUT = "kp_output"
SOURCE_TOOL_RESULT = "tool_result"
SOURCE_STATUS_PROJECTION = "status_projection"
SOURCE_CONTROL = "control"

AUTHORITY_PROPOSAL = "proposal"
AUTHORITY_FACT_PROPOSAL = "fact_proposal"
AUTHORITY_PROGRAM_RESULT = "program_result"
AUTHORITY_READ_ONLY = "read_only"

# authority 由 source_kind 唯一决定，调用方不能抬高（与 extract_route 合同一致；
# tool_result 在轮级提交内核中是程序回执 program_result，不进入 LLM 抽取）。
SOURCE_AUTHORITY_MAP = {
    SOURCE_USER_INPUT: AUTHORITY_PROPOSAL,
    SOURCE_KP_OUTPUT: AUTHORITY_FACT_PROPOSAL,
    SOURCE_TOOL_RESULT: AUTHORITY_PROGRAM_RESULT,
    SOURCE_STATUS_PROJECTION: AUTHORITY_READ_ONLY,
    SOURCE_CONTROL: AUTHORITY_READ_ONLY,
}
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
    "control": SOURCE_CONTROL,
}
KNOWN_AUTHORITIES = frozenset({
    AUTHORITY_PROPOSAL, AUTHORITY_FACT_PROPOSAL,
    AUTHORITY_PROGRAM_RESULT, AUTHORITY_READ_ONLY,
})
# 合并键同键优先级：fact_proposal > program_result > proposal（旧提案按 proposal）。
AUTHORITY_RANK = {
    "": 1,
    AUTHORITY_PROPOSAL: 1,
    AUTHORITY_PROGRAM_RESULT: 2,
    AUTHORITY_FACT_PROPOSAL: 3,
    AUTHORITY_READ_ONLY: 0,
}
# 读己写视图不叠加这些状态的提案（未受理/已终止/已吸收）。
_VIEW_HIDDEN_STATUSES = frozenset({
    "rejected", "expired", "pending", "merged",
})
# 证据来源分层（docs/TOOL-TWO-PHASE.md §5.3）：
#   narrative_quote —— AI 叙事终稿中的逐字引文（绑定文本修订，逐字重解析）；
#   system_record   —— 程序侧产物（本次工具调用的 intent 记录），不参与文本匹配，
#                      提交时校验可定位且与提案 tool/intent 匹配，不是“无证据放行口”。
EVIDENCE_KINDS = frozenset({"narrative_quote", "system_record"})

_PROPOSAL_COUNTER = itertools.count(1)
_RECEIPT_COUNTER = itertools.count(1)
_ANCHOR_COUNTER = itertools.count(1)
_SCOPE_COUNTER = itertools.count(1)


def two_phase_enabled() -> bool:
    """开关判读：缺省 0 → 关；显式 0/false/no → 关；其余（含非法值按开启）。

    与 ``engine.settings._env_flag`` 统一极性一致（回退需显式 0）；
    运行时读 env（测试可即时切换，无需重载）。
    """
    raw = os.environ.get(TOOL_TWO_PHASE_ENV)
    if raw is None:
        raw = "0"
    value = str(raw).strip().lower()
    if value in ("0", "false", "no"):
        return False
    if value in ("1", "true", "yes"):
        return True
    return True


def canonical_json(value: Any) -> str:
    """稳定序列化：键排序、无多余空白（幂等键/指纹共用口径）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def idempotency_key(*, session_id: str, round_no: int, call_seq: int,
                    tool: str, args: Any) -> str:
    """单次工具调用的幂等键。

    设计口径：``sha256(session_id | round_no | call_seq | tool | canonical_json(args))``。
    不用进程内 intent_id 单独做键；重放复用同一 intent/调用序号与同一键。
    """
    payload = "|".join((
        str(session_id or ""),
        str(int(round_no or 0)),
        str(int(call_seq or 0)),
        str(tool or ""),
        canonical_json(args if isinstance(args, dict) else {}),
    ))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _text_revision_id(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _normalize_source_kind(source_kind: Any) -> str:
    key = str(source_kind or "").strip().lower()
    return _SOURCE_ALIASES.get(key, key)


def resolve_source_authority(source_kind: Any) -> str:
    """source_kind → authority（未知来源返回空串，绝不授予高权限）。"""
    return SOURCE_AUTHORITY_MAP.get(_normalize_source_kind(source_kind), "")


def _merge_round_int(value: Any) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise ValueError("merge_key_invalid")
    return int(value)


def _normalize_merge_key(value: Any) -> tuple[int, str, str] | None:
    """合并键 ``(round, domain, target)``；缺省 None 表示不参与合并。"""
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        if "domain" not in value or "target" not in value:
            raise ValueError("merge_key_invalid")
        return (_merge_round_int(value.get("round")),
                str(value.get("domain")), str(value.get("target")))
    if isinstance(value, (list, tuple)):
        if len(value) == 2:
            return (0, str(value[0]), str(value[1]))
        if len(value) == 3:
            return (_merge_round_int(value[0]), str(value[1]),
                    str(value[2]))
    raise ValueError("merge_key_invalid")


def _normalize_attributions(items: Any) -> list[dict]:
    out: list[dict] = []
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        entry = copy.deepcopy(item)
        kind = _normalize_source_kind(entry.get("source_kind") or "")
        if kind:
            entry["source_kind"] = kind
            expected = SOURCE_AUTHORITY_MAP.get(kind)
            if expected is not None:
                auth = str(entry.get("authority") or "").strip().lower()
                if auth and auth != expected:
                    raise ValueError(
                        f"authority_elevation_denied: {kind}->{auth}")
                entry["authority"] = expected
        out.append(entry)
    return out


# ---------------------------------------------------------------------------
# 协议对象
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TextRevision:
    """不可变文本修订（草稿 / 最终定稿）；可用 SHA-256 标识。"""

    text: str
    revision_id: str = ""
    kind: str = "draft"

    def __post_init__(self) -> None:
        object.__setattr__(self, "text", str(self.text or ""))
        if not self.revision_id:
            object.__setattr__(self, "revision_id", _text_revision_id(self.text))
        object.__setattr__(self, "kind", str(self.kind or "draft"))

    def public(self) -> dict:
        return {"revision_id": self.revision_id, "kind": self.kind,
                "length": len(self.text)}


@dataclass
class EvidenceAnchor:
    """绑定到不可变文本修订的引文锚点。"""

    anchor_id: str = field(default_factory=lambda: f"anchor_{next(_ANCHOR_COUNTER)}")
    revision_id: str = ""
    quote: str = ""
    span: tuple[int, int] | list | None = None
    status: str = "active"
    raw_quote: str = ""
    raw_span: tuple[int, int] | list | None = None
    raw_revision_id: str = ""
    kind: str = "narrative_quote"
    record_id: str = ""
    record_tool: str = ""

    def __post_init__(self) -> None:
        self.quote = str(self.quote or "")
        self.raw_quote = str(self.raw_quote or self.quote)
        if self.status not in ANCHOR_STATUSES:
            raise ValueError(f"未知 EvidenceAnchor 状态：{self.status}")
        self.kind = str(self.kind or "narrative_quote")
        if self.kind not in EVIDENCE_KINDS:
            raise ValueError(f"未知 EvidenceAnchor 类型：{self.kind}")
        self.record_id = str(self.record_id or "")
        self.record_tool = str(self.record_tool or "")

    def public(self) -> dict:
        return {
            "anchor_id": self.anchor_id,
            "kind": self.kind,
            "revision_id": self.revision_id,
            "quote": self.quote,
            "span": list(self.span) if self.span is not None else None,
            "status": self.status,
            "raw_quote": self.raw_quote,
            "raw_span": list(self.raw_span) if self.raw_span is not None else None,
            "raw_revision_id": self.raw_revision_id,
            "record_id": self.record_id,
            "record_tool": self.record_tool,
        }


@dataclass
class ToolProposal:
    """一次工具调用产生的状态变更候选（只描述客观写操作与证据）。"""

    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    proposal_id: str = field(default_factory=lambda: f"proposal_{next(_PROPOSAL_COUNTER)}")
    intent_id: str = ""
    session_id: str = ""
    round_no: int | None = None
    writer: str = ""
    ops: list[dict] = field(default_factory=list)
    evidence: list[EvidenceAnchor] = field(default_factory=list)
    deps: list[str] = field(default_factory=list)
    temp_ids: list[str] = field(default_factory=list)
    idempotency_key: str = ""
    status: str = "proposed"
    reject_reason: str = ""
    # 提交时对最终修订的解析结果（活跃锚点）；原始 evidence 保留不动/置 stale
    resolved_evidence: list[EvidenceAnchor] = field(default_factory=list)
    receipt: Any = None
    # Phase 2 事件元数据（默认值保持旧工具提案行为不变）
    source_kind: str = ""
    authority: str = ""
    merge_key: Any = None
    attributions: list[dict] = field(default_factory=list)
    event_type: str = ""
    pending_reason: str = ""

    def __post_init__(self) -> None:
        self.tool = str(self.tool or "")
        self.session_id = str(self.session_id or "")
        self.writer = str(self.writer or "")
        self.args = copy.deepcopy(self.args if isinstance(self.args, dict) else {})
        self.ops = copy.deepcopy([o for o in (self.ops or []) if isinstance(o, dict)])
        self.temp_ids = [str(t) for t in (self.temp_ids or [])]
        self.deps = [str(d) for d in (self.deps or [])]
        if self.status not in PROPOSAL_STATUSES:
            raise ValueError(f"未知 ToolProposal 状态：{self.status}")
        self.event_type = str(self.event_type or "").strip()
        self.pending_reason = str(self.pending_reason or "")
        # authority 封闭构造：有 source_kind 时只由合同决定；旧工具提案保持空。
        kind = _normalize_source_kind(self.source_kind)
        declared_auth = str(self.authority or "").strip().lower()
        if kind:
            expected = SOURCE_AUTHORITY_MAP.get(kind)
            if expected is None:
                if declared_auth and declared_auth != AUTHORITY_READ_ONLY:
                    raise ValueError(
                        f"authority_elevation_denied: {kind}->{declared_auth}")
                self.authority = AUTHORITY_READ_ONLY
            else:
                if declared_auth and declared_auth != expected:
                    raise ValueError(
                        f"authority_elevation_denied: {kind}->{declared_auth}")
                self.authority = expected
            self.source_kind = kind
        else:
            if declared_auth:
                raise ValueError("authority_without_source")
            self.source_kind = ""
            self.authority = ""
        self.merge_key = _normalize_merge_key(self.merge_key)
        self.attributions = _normalize_attributions(self.attributions)

    def content_fingerprint(self) -> str:
        """幂等内容指纹：同一调用键下判断「同内容 / 异内容」。"""
        return hashlib.sha256(canonical_json({
            "tool": self.tool,
            "args": self.args,
            "ops": self.ops,
        }).encode("utf-8")).hexdigest()

    def merge_fingerprint(self) -> str:
        """合并内容指纹：同合并键下判断「同内容去重 / 同 authority 冲突」。"""
        return hashlib.sha256(canonical_json({
            "event_type": self.event_type,
            "ops": self.ops,
        }).encode("utf-8")).hexdigest()

    def attribution_records(self) -> list[dict]:
        """保留本提案显式 attribution；有 source_kind 时补一条自身来源记录。"""
        entries = [copy.deepcopy(a) for a in (self.attributions or [])]
        if self.source_kind:
            own = {
                "source_kind": self.source_kind,
                "authority": self.authority,
                "proposal_id": self.proposal_id,
                "event_type": self.event_type,
            }
            if not any(
                    str(a.get("proposal_id") or "") == self.proposal_id
                    and str(a.get("source_kind") or "") == self.source_kind
                    for a in entries):
                entries.insert(0, own)
        return entries

    def mark_pending(self, reason: str = "pending") -> None:
        """显式进入 pending 生命周期（不提交、不写状态，原因随报告输出）。"""
        self.status = "pending"
        self.pending_reason = str(reason or "pending")
        self.reject_reason = ""
        self.receipt = None

    def mark_accepted(self) -> None:
        """路由已受理（待提交）；已拒绝/过期状态不回退。"""
        if self.status in OPEN_PROPOSAL_STATUSES:
            self.status = "accepted"

    def public(self) -> dict:
        return {
            "proposal_id": self.proposal_id,
            "intent_id": self.intent_id,
            "session_id": self.session_id,
            "round_no": self.round_no,
            "tool": self.tool,
            "writer": self.writer,
            "args": copy.deepcopy(self.args),
            "ops": copy.deepcopy(self.ops),
            "evidence": [a.public() for a in self.evidence],
            "resolved_evidence": [a.public() for a in self.resolved_evidence],
            "deps": list(self.deps),
            "temp_ids": list(self.temp_ids),
            "idempotency_key": self.idempotency_key,
            "status": self.status,
            "reject_reason": self.reject_reason,
            "source_kind": self.source_kind,
            "authority": self.authority,
            "merge_key": list(self.merge_key) if self.merge_key else None,
            "attributions": copy.deepcopy(self.attributions),
            "event_type": self.event_type,
            "pending_reason": self.pending_reason,
        }


@dataclass
class CommitReceipt:
    """已提交提案的证明；只对真正落库（或同键同内容复用）的提案生成。"""

    receipt_id: str = field(default_factory=lambda: f"receipt_{next(_RECEIPT_COUNTER)}")
    proposal_id: str = ""
    session_id: str = ""
    round_no: int = 0
    idempotency_key: str = ""
    writes: list[dict] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)
    temp_to_real: dict[str, str] = field(default_factory=dict)
    actor: str = ""
    writer: str = ""
    tool: str = ""
    protocol_version: int = PROTOCOL_VERSION
    fingerprint: str = ""
    status: str = "committed"
    source_kind: str = ""
    authority: str = ""
    event_type: str = ""
    merge_key: Any = None
    attributions: list[dict] = field(default_factory=list)

    def public(self) -> dict:
        return {
            "receipt_id": self.receipt_id,
            "proposal_id": self.proposal_id,
            "session_id": self.session_id,
            "round_no": self.round_no,
            "idempotency_key": self.idempotency_key,
            "writes": copy.deepcopy(self.writes),
            "evidence": copy.deepcopy(self.evidence),
            "temp_to_real": dict(self.temp_to_real),
            "actor": self.actor,
            "writer": self.writer,
            "tool": self.tool,
            "protocol_version": self.protocol_version,
            "fingerprint": self.fingerprint,
            "status": self.status,
            "source_kind": self.source_kind,
            "authority": self.authority,
            "event_type": self.event_type,
            "merge_key": list(self.merge_key) if self.merge_key else None,
            "attributions": copy.deepcopy(self.attributions),
        }


@dataclass
class RoundCommitReport:
    """本轮提交汇总（供 trace/测试/审计读取；不写入提示词）。"""

    round_no: int = 0
    session_id: str = ""
    committed: list[CommitReceipt] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    rolled_back: bool = False
    error: str = ""
    pending: list[dict] = field(default_factory=list)
    merged: list[dict] = field(default_factory=list)

    def receipt_for(self, proposal_id: str) -> CommitReceipt | None:
        return next((r for r in self.committed
                     if r.proposal_id == str(proposal_id)), None)

    def public(self) -> dict:
        return {
            "round_no": self.round_no,
            "session_id": self.session_id,
            "committed": [r.public() for r in self.committed],
            "rejected": copy.deepcopy(self.rejected),
            "rolled_back": self.rolled_back,
            "error": self.error,
            "pending": copy.deepcopy(self.pending),
            "merged": copy.deepcopy(self.merged),
        }


# ---------------------------------------------------------------------------
# 作用域 + 读己写视图
# ---------------------------------------------------------------------------
def _iter_temp_refs(value: Any) -> Iterator[str]:
    """递归提取 ops 中的临时 ID 引用（精确字符串或 dict 键）。"""
    if isinstance(value, str):
        if value.startswith("tmp:"):
            yield value
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and k.startswith("tmp:"):
                yield k
            yield from _iter_temp_refs(v)
        return
    if isinstance(value, (list, tuple)):
        for v in value:
            yield from _iter_temp_refs(v)


def _resolve_value(value: Any, mapping: dict[str, str]) -> Any:
    """把值里精确等于临时 ID 的字符串替换为真实 ID（不猜、不模糊匹配）。"""
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, dict):
        return {
            (_resolve_value(k, mapping) if isinstance(k, str) else k):
            _resolve_value(v, mapping)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_resolve_value(v, mapping) for v in value]
    if isinstance(value, tuple):
        return tuple(_resolve_value(v, mapping) for v in value)
    return value


def _entity_model():
    """惰性解析 ``coc.entity_model``（加载期不导入 coc；只取公开写口/条目构造）。"""
    return importlib.import_module("coc.entity_model")


def _place_tree_module():
    """惰性解析 ``coc.place_tree``（加载期不导入 coc；统一地点准入判定源）。"""
    return importlib.import_module("coc.place_tree")


def _check_place_admission(etype: str, data: dict, op: dict | None = None) -> None:
    """create_entity(place) 提交期准入：无合法 place_type 拒绝 op。

    · 读取可选 ``place_type``：op 级优先（非空时），否则 data 级；
    · ``PLACE_ADMISSION_ENABLED=1``：仅 region/site/room 放行；缺类型/
      unknown/micro/threshold 抛 ValueError（整批回滚，零半写）；
    · 显式 0 回退旧路径；其他 etype 不变（不读/不判）。
    """
    if str(etype or "") != "place":
        return
    place_tree = _place_tree_module()
    if not place_tree.place_admission_enabled():
        return
    raw = ""
    if isinstance(op, dict):
        raw = op.get("place_type")
    if not (isinstance(raw, str) and raw.strip()):
        raw = (data or {}).get("place_type") if isinstance(data, dict) else ""
    decision = place_tree.place_admission(raw)
    if not decision.get("allowed"):
        reason = str(decision.get("reason") or "place_type_unknown")
        raise ValueError(f"place_admission_denied:{reason}")


def _entry_round(op: dict, scope: "ProposalScope") -> int:
    raw = op.get("round")
    if raw is None:
        return int(scope.round_no or 0)
    return int(raw)


def _pending_entry_value(state: Any, value: Any, op: dict, *,
                         target: str, round_no: int) -> Any:
    """读己写视图：按 entity_model 条目 schema 追加一条未提交条目。"""
    model = _entity_model()
    data = value if isinstance(value, dict) else {}
    entries = [dict(e) for e in (data.get("entries") or [])
               if isinstance(e, dict)]
    story = model.story_time_from_state(state) if state is not None else {}
    row = model._make_entry(
        str(target), entries,
        kind=str(op.get("kind") or ""),
        content=str(op.get("content") or ""),
        quote=str(op.get("quote") or ""),
        source=str(op.get("source") or ""),
        round_no=int(round_no), source_type="", story_time=story)
    entries.append(row)
    out = copy.deepcopy(data) if isinstance(data, dict) else {}
    out["entries"] = entries
    return out


@dataclass
class ProposalScope:
    """轮级提案账本：只活在内存/本轮，不写已提交 StateStore。

    ``state`` 仅用于读取已提交基线（读己写视图回落）；写入只发生在 S6 提交口。
    """

    session_id: str = ""
    round_no: int = 0
    state: Any = None
    rules: Any = None
    scope_token: str = ""
    proposals: list[ToolProposal] = field(default_factory=list)
    temp_map: dict[str, str] = field(default_factory=dict)
    temp_seq: int = 0
    temp_owner: dict[str, str] = field(default_factory=dict)
    receipts: dict[str, CommitReceipt] = field(default_factory=dict)
    status: str = "open"
    report: RoundCommitReport | None = None
    _pre_commit_snapshot: dict | None = None
    _pre_commit_statuses: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.session_id = str(self.session_id or "")
        self.round_no = int(self.round_no or 0)
        if not self.scope_token:
            self.scope_token = (f"{self.session_id or 's'}:r{self.round_no}:"
                                f"{next(_SCOPE_COUNTER)}")

    # ------------------------------------------------------
    # 临时 ID
    # ------------------------------------------------------
    def allocate_temp_id(self, kind: str = "entity") -> str:
        self.temp_seq += 1
        return f"tmp:{self.scope_token}:{kind}:{self.temp_seq}"

    def add_proposal(self, proposal: ToolProposal) -> None:
        """登记提案并记下临时 ID 归属（同一 temp 首次登记者为准）。"""
        if proposal.session_id == "":
            proposal.session_id = self.session_id
        if proposal.round_no is None:
            proposal.round_no = self.round_no
        self.proposals.append(proposal)
        for tid in (proposal.temp_ids or []):
            self.temp_owner.setdefault(str(tid), proposal.proposal_id)

    # ------------------------------------------------------
    # Phase 2 生命周期 / 读视图
    # ------------------------------------------------------
    def mark_pending(self, proposal: Any,
                     reason: str = "pending") -> None:
        """把提案（对象或 proposal_id）置入显式 pending 生命周期。"""
        target = proposal
        if isinstance(proposal, str):
            target = next((p for p in self.proposals
                           if p.proposal_id == proposal), None)
        if target is None:
            return
        target.mark_pending(reason)

    def pending_proposals(self) -> list[ToolProposal]:
        return [p for p in self.proposals if p.status == "pending"]

    def read_view(self) -> "RoundReadView":
        """validator/冲突裁决的唯一读面：committed 基线 + 本轮已受理提案。"""
        return RoundReadView(self)

    def committed_snapshot(self) -> dict:
        """已提交 StateStore 基线快照副本（只读；不触碰写入）。"""
        if self.state is None:
            return {}
        return copy.deepcopy(self.state.snapshot())

    # ------------------------------------------------------
    # 读己写视图：基线 + 本作用域未拒绝提案（按调用顺序叠加）
    # ------------------------------------------------------
    def _overlay(self) -> dict[str, dict]:
        overlay: dict[str, dict] = {}
        for p in self.proposals:
            if p.status in _VIEW_HIDDEN_STATUSES:
                continue
            for op in p.ops:
                if not isinstance(op, dict):
                    continue
                kind = str(op.get("op") or "")
                if kind == "create_entity":
                    tid = str(op.get("temp_id") or "")
                    if not tid:
                        continue
                    overlay[tid] = {
                        "id": tid,
                        "type": str(op.get("etype") or ""),
                        "data": copy.deepcopy(op.get("data") or {}),
                        "scene_only": bool(op.get("scene_only")),
                        "created_round": self.round_no,
                    }
                elif kind in ("update_entity", "set_entity_field"):
                    target = str(op.get("target") or "")
                    ent = overlay.get(target)
                    if ent is None and self.state is not None:
                        base = self.state.get_entity(target)
                        if base is not None:
                            ent = copy.deepcopy(base)
                            overlay[target] = ent
                    if ent is None:
                        continue
                    if kind == "update_entity":
                        patch = op.get("patch") or {}
                        if isinstance(patch, dict):
                            for section, fields in patch.items():
                                if isinstance(fields, dict):
                                    ent["data"].setdefault(section, {}).update(
                                        copy.deepcopy(fields))
                    else:
                        ent["data"][str(op.get("field") or "")] = copy.deepcopy(
                            op.get("value"))
                elif kind == "apply_event":
                    # 读己写：item_appeared 造物在提交前以临时实体可见
                    # （供同轮后续工具按称呼/持有判定读到已提案的物品）；
                    # change_hp 在提交前按同一 clamp 口径反映到 PC core.hp
                    # （供同轮后续工具读到已提案的 HP，不提前写 StateStore）。
                    ev = op.get("event") or {}
                    tid = str(op.get("temp_id") or "")
                    if (tid and isinstance(ev, dict)
                            and str(ev.get("type") or "") == "item_appeared"):
                        overlay[tid] = {
                            "id": tid,
                            "type": "item",
                            "data": {"core": {
                                "name": str(ev.get("item_name") or ""),
                                "brief": str(ev.get("brief") or ""),
                            }},
                            "scene_only": False,
                            "created_round": self.round_no,
                        }
                    elif (isinstance(ev, dict)
                          and str(ev.get("type") or "") == "change_hp"):
                        self._overlay_change_hp(overlay, ev)
        return overlay

    def _overlay_change_hp(self, overlay: dict[str, dict],
                           event: dict) -> None:
        """读己写：把一条未提交 change_hp 事件按 event_apply 同口径叠到 PC。

        只读叠加（clamp 0..hp_max、同值不写）；不写已提交 StateStore、不落
        claim/outbox。PC 解析顺序与 ``event_apply._pc`` 一致：先已提交首 PC，
        再无则取作用域新建 pc。
        """
        pc = None
        if self.state is not None:
            for ent in self.state.list_entities():
                if isinstance(ent, dict) and ent.get("type") == "pc":
                    eid = str(ent.get("id") or "")
                    pc = overlay.get(eid)
                    if pc is None:
                        pc = copy.deepcopy(ent)
                        overlay[eid] = pc
                    break
        if pc is None:
            for ent in overlay.values():
                if ent.get("type") == "pc":
                    pc = ent
                    break
        if not isinstance(pc, dict):
            return
        data = pc.get("data")
        if not isinstance(data, dict):
            data = {}
            pc["data"] = data
        core = data.get("core")
        if not isinstance(core, dict):
            core = {}
            data["core"] = core
        cur = core.get("hp")
        delta = event.get("delta")
        if (isinstance(cur, bool) or not isinstance(cur, int)
                or isinstance(delta, bool) or not isinstance(delta, int)):
            return
        hp_max = core.get("hp_max", cur)
        if isinstance(hp_max, bool) or not isinstance(hp_max, int):
            hp_max = cur
        if hp_max < 0:
            hp_max = 0
        core["hp"] = max(0, min(hp_max, cur + int(delta)))

    def get_entity(self, eid: str, scope: str = "default") -> dict | None:
        overlay = self._overlay()
        if eid in overlay:
            return copy.deepcopy(overlay[eid])
        if self.state is not None:
            return self.state.get_entity(eid, scope=scope)
        return None

    def find_entity_by_name(self, name: str) -> dict | None:
        wanted = str(name or "")
        for ent in self._overlay().values():
            if ((ent.get("data") or {}).get("core") or {}).get("name") == wanted:
                return copy.deepcopy(ent)
        if self.state is not None:
            return self.state.find_entity_by_name(wanted)
        return None

    def list_entities(self, only_world: bool = True) -> list[dict]:
        base: dict[str, dict] = {}
        if self.state is not None:
            for ent in self.state.list_entities(only_world=only_world):
                base[str(ent.get("id"))] = ent
        for eid, ent in self._overlay().items():
            base[eid] = ent
        return [copy.deepcopy(e) for e in base.values()
                if not (only_world and e.get("scene_only"))]

    def get_data(self, type_name: str, key: str, default: Any = None) -> Any:
        # 读己写：已提交基线 + 本作用域未拒绝提案的 set_data（后写覆盖前写）；
        # write_foundation 写入 world_foundation，对 world_foundation 的读取可见。
        found = False
        value: Any = default
        for p in self.proposals:
            if p.status in _VIEW_HIDDEN_STATUSES:
                continue
            for op in p.ops:
                if not isinstance(op, dict):
                    continue
                kind = str(op.get("op") or "")
                if kind == "set_data":
                    matches = (str(op.get("type") or "") == str(type_name)
                               and str(op.get("key") or "") == str(key))
                    if matches:
                        value = copy.deepcopy(op.get("value"))
                        found = True
                elif kind == "write_foundation":
                    matches = (str(type_name) == "world_foundation"
                               and str(op.get("key") or "") == str(key))
                    if matches:
                        value = copy.deepcopy(op.get("value"))
                        found = True
                elif (kind == "add_entity_entry"
                      and p.status in OPEN_PROPOSAL_STATUSES
                      and str(type_name) == "entity_entry"
                      and str(op.get("target") or "") == str(key)):
                    if not found:
                        value = (self.state.get_data(type_name, key, default)
                                 if self.state is not None else default)
                    value = _pending_entry_value(
                        self.state, value, op, target=str(key),
                        round_no=_entry_round(op, self))
                    found = True
        if found:
            return value
        if self.state is not None:
            return self.state.get_data(type_name, key, default)
        return default

    def get_tags(self, eid: str) -> list[dict]:
        tags = (self.state.get_tags(eid) if self.state is not None else [])
        tags = [copy.deepcopy(t) for t in tags]
        for p in self.proposals:
            if p.status not in OPEN_PROPOSAL_STATUSES:
                continue
            for op in p.ops:
                if not isinstance(op, dict):
                    continue
                kind = op.get("op")
                if kind == "add_tag":
                    if str(op.get("target") or "") != str(eid):
                        continue
                    tag = str(op.get("tag") or "")
                    if any(str(t.get("tag") or "") == tag for t in tags):
                        continue
                    tags.append({"tag": tag,
                                 "source": p.tool or "tool_proposal",
                                 "weight": 1.0})
                elif kind == "reinforce_tag":
                    if str(op.get("target") or "") != str(eid):
                        continue
                    tag = str(op.get("tag") or "")
                    for t in tags:
                        if str(t.get("tag") or "") != tag:
                            continue
                        t["weight"] = round(
                            float(t.get("weight", 1.0))
                            + float(op.get("amount", 1.0)), 2)
                        break
        return tags

    def temp_reference_owner(self, tid: str) -> str | None:
        return self.temp_owner.get(str(tid))


@dataclass(frozen=True)
class RoundReadView:
    """validator / 冲突裁决唯一读面：committed 基线 + 本轮已受理提案叠加。

    只暴露读方法（不暴露 StateStore、不提供任何写口）；pending/merged/
    rejected/expired 提案不进入叠加。未提交提案不写 StateStore。
    """

    _scope: Any = field(repr=False)

    def get_entity(self, eid: str, scope: str = "default") -> dict | None:
        return self._scope.get_entity(eid, scope=scope)

    def find_entity_by_name(self, name: str) -> dict | None:
        return self._scope.find_entity_by_name(name)

    def list_entities(self, only_world: bool = True) -> list[dict]:
        return self._scope.list_entities(only_world=only_world)

    def get_data(self, type_name: str, key: str,
                 default: Any = None) -> Any:
        return self._scope.get_data(type_name, key, default)

    def get_tags(self, eid: str) -> list[dict]:
        return self._scope.get_tags(eid)

    def committed_snapshot(self) -> dict:
        return self._scope.committed_snapshot()

    def overlay_proposal_ids(self) -> list[str]:
        return [p.proposal_id for p in self._scope.proposals
                if p.status not in _VIEW_HIDDEN_STATUSES]


# ---------------------------------------------------------------------------
# 提案写入捕捉器（handler 经 ContextVar 取得；不改工具 handler 签名）
# ---------------------------------------------------------------------------
class ProposalBuilder:
    """一次工具调用的提案捕捉器：写口只记 ops，不碰已提交 StateStore。"""

    def __init__(self, scope: ProposalScope, *, tool: str, intent_id: str = "",
                 args: dict | None = None, writer: str = "", call_seq: int = 0,
                 draft_text: str = "", idempotency_key_value: str = "",
                 source_kind: str = "", authority: str = "",
                 merge_key: Any = None, attributions: list[dict] | None = None,
                 event_type: str = "") -> None:
        self.scope = scope
        self.tool = str(tool or "")
        self.intent_id = str(intent_id or "")
        self.args = copy.deepcopy(args if isinstance(args, dict) else {})
        self.writer = str(writer or "")
        self.call_seq = int(call_seq or 0)
        self.draft_text = str(draft_text or "")
        self.idempotency_key = idempotency_key_value or idempotency_key(
            session_id=scope.session_id, round_no=scope.round_no,
            call_seq=self.call_seq, tool=self.tool, args=self.args)
        self.source_kind = str(source_kind or "")
        self.authority = str(authority or "")
        self.merge_key = merge_key
        self.attributions = copy.deepcopy(
            attributions if isinstance(attributions, list) else [])
        self.event_type = str(event_type or "")
        self.ops: list[dict] = []
        self.evidence_quotes: list[str] = []
        self.system_records: list[tuple[str, str]] = []
        self.temp_ids: list[str] = []
        self.extra_deps: list[str] = []

    # ---- 作用域写口（只进 ops） ----
    def create_entity(self, etype: str, data: dict, *,
                      scene_only: bool = False,
                      place_type: str = "") -> str:
        tid = self.scope.allocate_temp_id(etype)
        op = {"op": "create_entity", "temp_id": tid,
              "etype": str(etype), "data": copy.deepcopy(data),
              "scene_only": bool(scene_only)}
        if str(etype) == "place" and str(place_type or "").strip():
            op["place_type"] = str(place_type)
        self.ops.append(op)
        self.temp_ids.append(tid)
        return tid

    def update_entity(self, target: str, patch: dict) -> None:
        self.ops.append({"op": "update_entity", "target": str(target),
                         "patch": copy.deepcopy(patch)})

    def set_entity_field(self, target: str, field: str, value: Any) -> None:
        self.ops.append({"op": "set_entity_field", "target": str(target),
                         "field": str(field), "value": copy.deepcopy(value)})

    def set_data(self, type_name: str, key: str, value: Any) -> None:
        self.ops.append({"op": "set_data", "type": str(type_name),
                         "key": str(key), "value": copy.deepcopy(value)})

    def append_event(self, actor: str, target: str, action: str,
                     detail: str = "") -> None:
        self.ops.append({"op": "append_event", "actor": str(actor),
                         "target": str(target), "action": str(action),
                         "detail": str(detail or "")})

    def write_foundation(self, key: str, value: Any,
                         layer: str = "global") -> None:
        self.ops.append({"op": "write_foundation", "key": str(key),
                         "value": copy.deepcopy(value),
                         "layer": str(layer or "global")})

    def add_tag(self, entity_id: str, tag: str) -> None:
        """提案：给实体打标签（提交时经 StateStore.add_tag 公开写口，幂等）。"""
        self.ops.append({"op": "add_tag", "target": str(entity_id),
                         "tag": str(tag)})

    def reinforce_tag(self, entity_id: str, tag: str,
                      amount: float = 1.0) -> None:
        """提案：标签加权（提交时经 StateStore.reinforce_tag 公开写口；
        标签不存在时不隐式创建，与 StateStore.reinforce_tag 语义一致）。"""
        self.ops.append({"op": "reinforce_tag", "target": str(entity_id),
                         "tag": str(tag), "amount": float(amount)})

    def add_entity_entry(self, entity_id: str, kind: str, content: str,
                         quote: str = "", source: str = "",
                         round: int | None = None) -> None:
        """提案：追加实体条目（提交时经 entity_model.add_entry 公开写口）。"""
        self.ops.append({
            "op": "add_entity_entry",
            "target": str(entity_id),
            "kind": str(kind),
            "content": str(content),
            "quote": str(quote or ""),
            "source": str(source or ""),
            "round": None if round is None else int(round),
        })

    def set_placement(self, entity_id: str, **kwargs: Any) -> None:
        """提案：写实体坐标（kwargs 原样记录；提交时经 entity_model.set_placement）。"""
        self.ops.append({"op": "set_placement", "target": str(entity_id),
                         "kwargs": copy.deepcopy(dict(kwargs))})

    def restore_placement(self, entity_id: str, placement: dict) -> dict:
        """提案：按判定点快照恢复实体坐标（只记录 op，不碰已提交 StateStore）。

        提交时经 ``coc.entity_model.restore_placement`` 公开写口落盘（只看
        ``scene_id / parent_id / coord``；importance/owner 规则沿用该写口）。
        返回快照副本，供调用方在提案态记录 ``restored``/trace（最终落库结果
        以提交口回执 ``writes`` 为准；提交失败整批回滚）。
        """
        snap = copy.deepcopy(placement if isinstance(placement, dict) else {})
        self.ops.append({"op": "restore_placement", "target": str(entity_id),
                         "placement": snap})
        return copy.deepcopy(snap)

    def apply_location_trajectory(self, report: dict, *,
                                  rule: dict | None = None,
                                  player_input: str = "",
                                  kp_text: str = "") -> None:
        """提案：应用一条 location.trajectory 事实事件。

        只把业务写面需要的报告/规则快照记录成 op；提交时由
        ``_apply_ops`` 惰性调用 ``coc.location_verifier.apply_write`` 一次。
        依据：分工原则（这里只记录客观写操作，不判叙事/不提前写）；
        开关法（未进入提交口时只留在内存作用域）；剃刀（复用现有
        ProposalScope/commit_round，不新建 location 专用事务层）。
        """
        self.ops.append({
            "op": "apply_location_trajectory",
            "report": copy.deepcopy(report if isinstance(report, dict) else {}),
            "rule": copy.deepcopy(rule if isinstance(rule, dict) else {}),
            "player_input": str(player_input or ""),
            "kp_text": str(kp_text or ""),
        })

    def apply_time_action(self, report: dict) -> None:
        """提案：应用一条 world.time 事实事件（提交阶段写时间）。

        只把时间域 writer 需要的报告快照记录成 op；提交时由 ``_apply_ops``
        惰性调用 ``coc.time_flow.apply_write`` 一次。依据：分工原则（这里
        只记录客观写操作，不判叙事/不提前写）；开关法（未进入提交口时只留
        内存作用域）；剃刀（复用现有 ProposalScope/commit_round，不新建
        时间专用事务层）。
        """
        self.ops.append({
            "op": "apply_time_action",
            "report": copy.deepcopy(report if isinstance(report, dict) else {}),
        })

    def apply_world_hp(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.hp 事实（提交阶段调 HP writer 一次）。"""
        self.ops.append({
            "op": "apply_world_hp",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_npc(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.npc 状态/离场事实（提交阶段写 NPC）。"""
        self.ops.append({
            "op": "apply_world_npc",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_clue(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.clue 事实（提交阶段写线索板）。"""
        self.ops.append({
            "op": "apply_world_clue",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_content(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.content 事实（提交阶段写内容档案）。"""
        self.ops.append({
            "op": "apply_world_content",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_time_context(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.time_context（提交阶段写 clock.now）。"""
        self.ops.append({
            "op": "apply_world_time_context",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_note_temp(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.note_temp（提交阶段写临时便签）。"""
        self.ops.append({
            "op": "apply_world_note_temp",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_ammo(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.ammo（提交阶段调弹药计数写面）。"""
        self.ops.append({
            "op": "apply_world_ammo",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_undercurrent(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.undercurrent（提交阶段调暗流写面）。"""
        self.ops.append({
            "op": "apply_world_undercurrent",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_major_event(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.major_event（提交阶段调重大变故写面）。"""
        self.ops.append({
            "op": "apply_world_major_event",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_world_bond_event(self, payload: dict) -> None:
        """提案：KP 输出抽取的 world.bond_event（提交阶段调社交默契写面）。"""
        self.ops.append({
            "op": "apply_world_bond_event",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_slice_mode(self, payload: dict) -> None:
        """提案：玩家明示的切片取材模式切换（user_input proposal 控制提案）。"""
        self.ops.append({
            "op": "apply_slice_mode",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_entity_scan(self, payload: dict) -> None:
        """提案：按 entity_scan 扫描结果执行实体登记/别名/槽位/日志/状态写入。

        只把提交阶段 writer 需要的扫描结果快照记录成 op；提交时由
        ``_apply_ops`` 惰性调用 ``coc.entity_scan.apply_write`` 一次。
        依据：分工原则（这里只记录客观写操作，不提前写）；开关法（未进入
        提交口时只留在内存作用域）；剃刀（复用现有 ProposalScope/commit_round，
        不新建实体专用事务层）。
        """
        self.ops.append({
            "op": "apply_entity_scan",
            "payload": copy.deepcopy(
                payload if isinstance(payload, dict) else {}),
        })

    def apply_event(self, event: dict, enqueue: bool = False) -> str:
        """提案：应用一条原语事件（提交时经 ``coc.event_apply.apply_event``）。

        · 事件原样记录到 op（``{"op": "apply_event", "event": event}``；
          显式 ``enqueue=True`` 另存 ``"enqueue": True``，提交时透传
          ``event_apply.apply_event(..., enqueue=True)`` 同事务入 outbox）；
        · ``item_appeared`` 造物事件在提交前尚无真实实体 ID：为其分配作用域
          临时 ID（写入 op 的 ``temp_id``，并归入本提案 ``temp_ids``），提交时
          事件成功后映射为真实 item 实体 ID，供同一提案后续 op 解析；
          其他事件不分配临时 ID（不扩事件种类）；
        · 返回该临时 ID（非造物事件返回空串）；事件失败在提交口按提案失败处理。
        """
        ev = copy.deepcopy(event if isinstance(event, dict) else {})
        tid = ""
        if str(ev.get("type") or "") == "item_appeared":
            tid = self.scope.allocate_temp_id("item")
            self.temp_ids.append(tid)
        op: dict[str, Any] = {"op": "apply_event", "event": ev}
        if tid:
            op["temp_id"] = tid
        if enqueue:
            op["enqueue"] = True
        self.ops.append(op)
        return tid

    def add_evidence(self, quote: str) -> None:
        q = str(quote or "")
        if q:
            self.evidence_quotes.append(q)

    def add_system_record(self, record_id: str = "",
                          record_tool: str = "") -> None:
        """登记一条系统记录证据（程序产物；不是叙事引文）。

        缺省指向本次工具调用的系统记录：``record_id`` 取 builder 的 ``intent_id``，
        ``record_tool`` 取 builder 的 ``tool``；提交时由 ``_resolve_evidence`` 校验
        可定位且与提案 tool/intent 匹配（缺失/错配拒绝）。只记锚点元数据，
        不改变 ops、工具 schema 或 AI 可见面。
        """
        rid = str(record_id or "").strip() or str(self.intent_id or "")
        rtool = str(record_tool or "").strip() or str(self.tool or "")
        self.system_records.append((rid, rtool))

    def add_dep(self, proposal_id: str) -> None:
        if proposal_id:
            self.extra_deps.append(str(proposal_id))

    # ---- 读己写 ----
    def get_entity(self, eid: str) -> dict | None:
        return self.scope.get_entity(eid)

    def find_entity_by_name(self, name: str) -> dict | None:
        return self.scope.find_entity_by_name(name)

    def list_entities(self, only_world: bool = True) -> list[dict]:
        return self.scope.list_entities(only_world=only_world)

    def get_data(self, type_name: str, key: str, default: Any = None) -> Any:
        # 同一工具调用内已写未固化的 set_data / write_foundation 也可见
        # （按 ops 顺序后写覆盖；write_foundation 对应 world_foundation）
        for op in reversed(self.ops):
            kind = str(op.get("op") or "")
            if kind == "set_data":
                matches = (str(op.get("type") or "") == str(type_name)
                           and str(op.get("key") or "") == str(key))
            elif kind == "write_foundation":
                matches = (str(type_name) == "world_foundation"
                           and str(op.get("key") or "") == str(key))
            else:
                matches = False
            if matches:
                return copy.deepcopy(op.get("value"))
        value = self.scope.get_data(type_name, key, default)
        if (self.scope.status == "open"
                and str(type_name) == "entity_entry"):
            for op in self.ops:
                if (op.get("op") == "add_entity_entry"
                        and str(op.get("target") or "") == str(key)):
                    value = _pending_entry_value(
                        self.scope.state, value, op, target=str(key),
                        round_no=_entry_round(op, self.scope))
        return value

    def get_tags(self, eid: str) -> list[dict]:
        own = [op for op in self.ops
               if op.get("op") in ("add_tag", "reinforce_tag")
               and str(op.get("target") or "") == str(eid)]
        if not own or self.scope.status != "open":
            return self.scope.get_tags(eid)
        tags = self.scope.get_tags(eid)
        for op in own:
            tag = str(op.get("tag") or "")
            if op.get("op") == "add_tag":
                if any(str(t.get("tag") or "") == tag for t in tags):
                    continue
                tags.append({"tag": tag,
                             "source": self.tool or "tool_proposal",
                             "weight": 1.0})
                continue
            for t in tags:
                if str(t.get("tag") or "") != tag:
                    continue
                t["weight"] = round(
                    float(t.get("weight", 1.0))
                    + float(op.get("amount", 1.0)), 2)
                break
        return tags

    # ---- 固化为 ToolProposal ----
    def build(self) -> ToolProposal:
        revision_id = _text_revision_id(self.draft_text)
        anchors: list[EvidenceAnchor] = []
        for q in self.evidence_quotes:
            idx = self.draft_text.find(q)
            span = [idx, idx + len(q)] if idx >= 0 else None
            anchors.append(EvidenceAnchor(
                revision_id=revision_id, quote=q, span=span, status="active",
                raw_quote=q, raw_span=span, raw_revision_id=revision_id))
        for rid, rtool in self.system_records:
            anchors.append(EvidenceAnchor(
                kind="system_record", record_id=rid, record_tool=rtool,
                status="active"))
        own = set(self.temp_ids)
        deps = set(self.extra_deps)
        for op in self.ops:
            for tid in _iter_temp_refs(op):
                if tid in own:
                    continue
                owner = self.scope.temp_owner.get(tid)
                if owner:
                    deps.add(owner)
        return ToolProposal(
            tool=self.tool, args=self.args, intent_id=self.intent_id,
            session_id=self.scope.session_id, round_no=self.scope.round_no,
            writer=self.writer, ops=self.ops, evidence=anchors,
            deps=sorted(deps), temp_ids=list(self.temp_ids),
            idempotency_key=self.idempotency_key, status="proposed",
            source_kind=self.source_kind, authority=self.authority,
            merge_key=self.merge_key,
            attributions=copy.deepcopy(self.attributions),
            event_type=self.event_type)


_ACTIVE_BUILDER: ContextVar[ProposalBuilder | None] = ContextVar(
    "tool_proposal_builder", default=None)


def current_builder() -> ProposalBuilder | None:
    """当前请求作用域内正在执行的提案捕捉器（无 → None）。"""
    return _ACTIVE_BUILDER.get()


def current_scope() -> ProposalScope | None:
    builder = _ACTIVE_BUILDER.get()
    return builder.scope if builder is not None else None


@contextmanager
def bind_builder(builder: ProposalBuilder) -> Iterator[ProposalBuilder]:
    token = _ACTIVE_BUILDER.set(builder)
    try:
        yield builder
    finally:
        _ACTIVE_BUILDER.reset(token)


# ---------------------------------------------------------------------------
# 提交口（S6 唯一状态提交口）
# ---------------------------------------------------------------------------
def _as_revision(value: Any) -> TextRevision:
    if isinstance(value, TextRevision):
        return value
    return TextRevision(text=str(value or ""), kind="final")


def _effective_deps(proposal: ToolProposal, scope: ProposalScope) -> set[str]:
    deps = {str(d) for d in (proposal.deps or [])}
    own = set(proposal.temp_ids or [])
    for op in proposal.ops:
        for tid in _iter_temp_refs(op):
            if tid in own:
                continue
            owner = scope.temp_owner.get(tid)
            if owner:
                deps.add(str(owner))
    deps.discard(proposal.proposal_id)
    return deps


def _validate_temp_refs(proposal: ToolProposal, scope: ProposalScope) -> str:
    own = set(proposal.temp_ids or [])
    for op in proposal.ops:
        for tid in _iter_temp_refs(op):
            if tid in own:
                continue
            if tid in scope.temp_owner:
                continue
            if tid in scope.temp_map:
                continue
            # 不属于本作用域的临时 ID：跨轮/跨会话引用，一律拒绝不猜
            return "temp_id_scope_mismatch"
    return ""


def _resolve_system_record(proposal: ToolProposal,
                           anchor: EvidenceAnchor) -> str:
    """校验系统记录证据：可定位，且与提案 tool/intent 匹配。

    · 缺失（``record_id`` / ``record_tool`` 为空）→ ``evidence_record_missing``；
    · 错配（``record_tool`` ≠ 提案 tool，或 ``record_id`` ≠ 提案 intent_id）
      → ``evidence_record_mismatch``。
    系统记录是程序侧证据，不用于叙事事实，也不是“无证据放行口”。
    """
    record_id = str(anchor.record_id or "").strip()
    record_tool = str(anchor.record_tool or "").strip()
    if not record_id or not record_tool:
        return "evidence_record_missing"
    if (record_tool != str(proposal.tool or "")
            or not str(proposal.intent_id or "")
            or record_id != str(proposal.intent_id or "")):
        return "evidence_record_mismatch"
    return ""


def _resolve_evidence(proposal: ToolProposal,
                      final_revision: TextRevision) -> tuple[list[EvidenceAnchor], str]:
    """把提案的原始证据锚点重解析到最终修订。

    narrative_quote：逐字存在性/位置匹配是唯一判据；多处出现时优先用原始位置，
    无法客观确定则拒绝（``evidence_ambiguous``），不做语义挑选。
    system_record：程序侧记录，校验可定位且与提案 tool/intent 匹配
    （缺失/错配返回明确错误），不参与文本逐字匹配。
    """
    resolved: list[EvidenceAnchor] = []
    text = final_revision.text
    for anchor in proposal.evidence:
        kind = str(anchor.kind or "narrative_quote")
        if kind == "system_record":
            err = _resolve_system_record(proposal, anchor)
            if err:
                return [], err
            if anchor.status != "active":
                anchor.status = "stale"
                continue
            resolved.append(EvidenceAnchor(
                kind="system_record", record_id=str(anchor.record_id).strip(),
                record_tool=str(anchor.record_tool).strip(), status="active"))
            continue
        if kind != "narrative_quote":
            return [], "evidence_kind_invalid"
        quote = str(anchor.quote or "")
        positions: list[int] = []
        if quote:
            start = text.find(quote)
            while start != -1:
                positions.append(start)
                start = text.find(quote, start + 1)
        raw_span = anchor.raw_span
        chosen: int | None = None
        if len(positions) == 1:
            chosen = positions[0]
        elif len(positions) > 1:
            if (isinstance(raw_span, (list, tuple)) and len(raw_span) == 2
                    and 0 <= int(raw_span[0]) and
                    text[int(raw_span[0]):int(raw_span[1])] == quote):
                chosen = int(raw_span[0])
            else:
                return [], "evidence_ambiguous"
        if chosen is None:
            anchor.status = "stale"
            continue
        span = (chosen, chosen + len(quote))
        if (anchor.revision_id == final_revision.revision_id
                and anchor.status == "active"
                and tuple(anchor.span or ()) == span):
            resolved.append(anchor)
            continue
        if anchor.revision_id != final_revision.revision_id:
            anchor.status = "stale"
        resolved.append(EvidenceAnchor(
            revision_id=final_revision.revision_id, quote=quote, span=span,
            status="active", raw_quote=anchor.raw_quote or quote,
            raw_span=anchor.raw_span if anchor.raw_span is not None else anchor.span,
            raw_revision_id=anchor.raw_revision_id or anchor.revision_id))
    return resolved, ""


def _find_cycle_nodes(nodes: set[str],
                      deps_map: dict[str, set[str]]) -> set[str]:
    color: dict[str, int] = {}
    stack: list[str] = []
    cyclic: set[str] = set()

    def dfs(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for dep in deps_map.get(node, set()):
            if dep not in nodes:
                continue
            state = color.get(dep, 0)
            if state == 0:
                dfs(dep)
            elif state == 1 and dep in stack:
                cyclic.update(stack[stack.index(dep):])
        stack.pop()
        color[node] = 2

    for node in sorted(nodes):
        if color.get(node, 0) == 0:
            dfs(node)
    return cyclic


def _topo_order(order: list[str],
                deps_map: dict[str, set[str]]) -> tuple[list[str], list[str]]:
    remaining = set(order)
    result: list[str] = []
    while remaining:
        ready = [n for n in order
                 if n in remaining and not (deps_map.get(n, set()) & remaining)]
        if not ready:
            break
        for n in ready:
            result.append(n)
            remaining.discard(n)
    return result, [n for n in order if n in remaining]


class _EventApplyChannel:
    """提交段事件通道：把作用域 ``rules`` 与 op 的 ``enqueue`` 透传给
    ``coc.event_apply.apply_event``。

    只做透传（不写状态、不改事件语义）；每次调用按属性取模块当前
    ``apply_event``，测试替换 ``event_apply.apply_event`` 仍然生效。
    """

    def __init__(self, module: Any, rules: Any,
                 enqueue: bool = False) -> None:
        self._module = module
        self._rules = rules
        self._enqueue = bool(enqueue)

    def apply_event(self, state: Any, event: dict,
                    round_no: int = 0) -> dict:
        return self._module.apply_event(
            state, event, round_no=round_no, rules=self._rules,
            enqueue=self._enqueue)


class _TraceCollector:
    """提交段 trace 收集器：location writer 内部 trace 先收集，提交后由
    game_loop/finalizer 回放到真实 bus（不把 bus 塞进可序列化 op）。"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.calls.append([str(module), str(event), str(detail)])


def _apply_ops(state: Any, proposal: ToolProposal, scope: ProposalScope,
               temp_to_real: dict[str, str]) -> tuple[list[dict], dict[str, str]]:
    """按提案 ops 顺序调用 StateStore 公开写口；返回 (writes, 本提案新增映射)。"""
    writes: list[dict] = []
    before = dict(temp_to_real)
    for op in proposal.ops:
        kind = str(op.get("op") or "")
        if kind == "create_entity":
            tid = str(op.get("temp_id") or "")
            if not tid:
                raise ValueError("create_entity 缺少 temp_id")
            if tid in temp_to_real:
                raise ValueError(f"temp_id 重复创建：{tid}")
            data = _resolve_value(copy.deepcopy(op.get("data") or {}), temp_to_real)
            _check_place_admission(str(op.get("etype") or ""), data, op)
            real_id = state.create_entity(
                str(op.get("etype") or ""), data,
                scene_only=bool(op.get("scene_only")),
                source=proposal.tool or "tool_proposal",
                round_no=scope.round_no)
            temp_to_real[tid] = real_id
            scope.temp_map[tid] = real_id
            writes.append({"op": "create_entity", "temp_id": tid,
                           "target": real_id,
                           "etype": str(op.get("etype") or "")})
        elif kind == "update_entity":
            target = str(_resolve_value(str(op.get("target") or ""), temp_to_real))
            if target.startswith("tmp:"):
                raise ValueError(f"temp_id_unresolved：{target}")
            patch = _resolve_value(copy.deepcopy(op.get("patch") or {}), temp_to_real)
            state.update_entity(target, patch,
                                source=proposal.tool or "tool_proposal")
            writes.append({"op": "update_entity", "target": target})
        elif kind == "set_entity_field":
            target = str(_resolve_value(str(op.get("target") or ""), temp_to_real))
            if target.startswith("tmp:"):
                raise ValueError(f"temp_id_unresolved：{target}")
            value = _resolve_value(copy.deepcopy(op.get("value")), temp_to_real)
            state.set_entity_field(target, str(op.get("field") or ""), value,
                                   source=proposal.tool or "tool_proposal")
            writes.append({"op": "set_entity_field", "target": target,
                           "field": str(op.get("field") or "")})
        elif kind == "set_data":
            type_name = str(_resolve_value(str(op.get("type") or ""),
                                           temp_to_real))
            key = str(_resolve_value(str(op.get("key") or ""), temp_to_real))
            value = _resolve_value(copy.deepcopy(op.get("value")), temp_to_real)
            state.set_data(type_name, key, value,
                           source=proposal.tool or "tool_proposal")
            writes.append({"op": "set_data", "type": type_name, "key": key})
        elif kind == "write_foundation":
            key = str(_resolve_value(str(op.get("key") or ""), temp_to_real))
            # 地基键形态 entity:<tmp>：按同一临时映射解析为 entity:<real>
            # （依据：分工原则/唯一写口——临时 ID 不得进入已提交世界地基；
            # 其他键/值解析口径不变，不做模糊匹配）。
            if key.startswith("entity:"):
                _ref = key[len("entity:"):]
                if _ref.startswith("tmp:") and _ref in temp_to_real:
                    key = f"entity:{temp_to_real[_ref]}"
            value = _resolve_value(copy.deepcopy(op.get("value")), temp_to_real)
            layer = str(op.get("layer") or "global")
            state.write_foundation(
                key, value, source=proposal.tool or "tool_proposal",
                layer=layer)
            writes.append({"op": "write_foundation",
                           "type": "world_foundation",
                           "key": key, "layer": layer})
        elif kind == "append_event":
            actor = str(_resolve_value(str(op.get("actor") or ""), temp_to_real))
            target = str(_resolve_value(str(op.get("target") or ""), temp_to_real))
            action = str(_resolve_value(str(op.get("action") or ""), temp_to_real))
            detail = str(_resolve_value(str(op.get("detail") or ""), temp_to_real))
            state.append_event(actor, target, action, detail)
            writes.append({"op": "append_event", "actor": actor,
                           "target": target, "action": action})
        elif kind == "add_tag":
            target = str(_resolve_value(str(op.get("target") or ""),
                                        temp_to_real))
            if target.startswith("tmp:"):
                raise ValueError(f"temp_id_unresolved：{target}")
            tag = str(_resolve_value(str(op.get("tag") or ""), temp_to_real))
            state.add_tag(target, tag,
                          source=proposal.tool or "tool_proposal")
            writes.append({"op": "add_tag", "target": target, "tag": tag})
        elif kind == "reinforce_tag":
            target = str(_resolve_value(str(op.get("target") or ""),
                                        temp_to_real))
            if target.startswith("tmp:"):
                raise ValueError(f"temp_id_unresolved：{target}")
            tag = str(_resolve_value(str(op.get("tag") or ""), temp_to_real))
            amount = float(op.get("amount", 1.0))
            state.reinforce_tag(target, tag, amount=amount,
                                source=proposal.tool or "tool_proposal")
            writes.append({"op": "reinforce_tag", "target": target,
                           "tag": tag, "amount": amount})
        elif kind == "add_entity_entry":
            target = str(_resolve_value(str(op.get("target") or ""),
                                        temp_to_real))
            if target.startswith("tmp:"):
                raise ValueError(f"temp_id_unresolved：{target}")
            entry_kind = str(op.get("kind") or "")
            content = str(_resolve_value(str(op.get("content") or ""),
                                         temp_to_real))
            quote = str(_resolve_value(str(op.get("quote") or ""),
                                       temp_to_real))
            source = str(_resolve_value(str(op.get("source") or ""),
                                        temp_to_real))
            entry = _entity_model().add_entry(
                state, target, entry_kind, content, quote=quote,
                source=source, round=_entry_round(op, scope))
            writes.append({"op": "add_entity_entry", "target": target,
                           "kind": entry_kind,
                           "entry_id": str(entry.get("entry_id") or "")})
        elif kind == "set_placement":
            target = str(_resolve_value(str(op.get("target") or ""),
                                        temp_to_real))
            if target.startswith("tmp:"):
                raise ValueError(f"temp_id_unresolved：{target}")
            kwargs = _resolve_value(copy.deepcopy(op.get("kwargs") or {}),
                                    temp_to_real)
            if not isinstance(kwargs, dict):
                raise ValueError("set_placement kwargs 必须是对象")
            placement = _entity_model().set_placement(state, target, **kwargs)
            writes.append({"op": "set_placement", "target": target,
                           "placement": copy.deepcopy(placement)})
        elif kind == "restore_placement":
            target = str(_resolve_value(str(op.get("target") or ""),
                                        temp_to_real))
            if target.startswith("tmp:"):
                raise ValueError(f"temp_id_unresolved：{target}")
            placement = _resolve_value(copy.deepcopy(op.get("placement") or {}),
                                       temp_to_real)
            if not isinstance(placement, dict):
                raise ValueError("restore_placement placement 必须是对象")
            restored = _entity_model().restore_placement(
                state, target, placement,
                source=proposal.tool or "tool_proposal")
            writes.append({"op": "restore_placement", "target": target,
                           "placement": copy.deepcopy(restored)})
        elif kind == "apply_location_trajectory":
            # 唯一 writer 仍在 coc.location_verifier.apply_write；这里只做
            # 提交口的惰性分派（提交前零写入；apply_write 只在 commit 调一次）。
            location_verifier = importlib.import_module(
                "coc.location_verifier")
            report = copy.deepcopy(op.get("report") or {})
            rule = copy.deepcopy(op.get("rule") or {})
            collector = _TraceCollector()
            result = location_verifier.apply_write(
                state, scope.round_no, report,
                player_input=str(op.get("player_input") or ""),
                kp_text=str(op.get("kp_text") or ""),
                rule=rule, bus=collector)
            writes.append({
                "op": "apply_location_trajectory",
                "result": copy.deepcopy(result if isinstance(result, dict)
                                        else {}),
                "trace": list(collector.calls),
            })
        elif kind == "apply_time_action":
            # world.time 只接受 kp_output fact_proposal（提交口再复核，防绕过
            # Router 抬高/伪造）；唯一 writer 在 coc.time_flow.apply_write，
            # 只在 commit_round 提交阶段调用一次。
            if (str(proposal.source_kind or "") != SOURCE_KP_OUTPUT
                    or str(proposal.authority or "") != AUTHORITY_FACT_PROPOSAL):
                raise ValueError("time_fact_authority_required")
            time_flow = importlib.import_module("coc.time_flow")
            report = copy.deepcopy(op.get("report") or {})
            collector = _TraceCollector()
            result = time_flow.apply_write(
                state, scope.round_no, report, bus=collector)
            writes.append({
                "op": "apply_time_action",
                "result": copy.deepcopy(result if isinstance(result, dict)
                                        else {}),
                "trace": list(collector.calls),
            })
        elif kind == "apply_entity_scan":
            # world.entity 只接受 kp_output fact_proposal（提交口再复核，防
            # 用户输入/伪造抬升为实体事实）；唯一 writer 在 coc.entity_scan.
            # apply_write，只在 commit_round 提交阶段调用一次。
            # 依据：分工原则（挂载的只是扫描结果，客观写入归程序）/ AI 判断权
            # 保留（不预判、不凭空造实体）/ 开关法（未提交零写入）/ 剃刀
            # （复用现有 commit_round，不新建实体专用事务层）。
            if (str(proposal.source_kind or "") != SOURCE_KP_OUTPUT
                    or str(proposal.authority or "") != AUTHORITY_FACT_PROPOSAL):
                raise ValueError("entity_fact_authority_required")
            entity_scan = importlib.import_module("coc.entity_scan")
            payload = copy.deepcopy(op.get("payload") or {})
            result = entity_scan.apply_write(state, scope.round_no, payload)
            writes.append({
                "op": "apply_entity_scan",
                "result": copy.deepcopy(result if isinstance(result, dict)
                                        else {}),
            })
        elif kind in ("apply_world_hp", "apply_world_npc",
                      "apply_world_clue", "apply_world_content"):
            # Phase 6：四个事实域同样只接受 kp_output fact_proposal（提交口
            # 再复核，防 Router 抬高/伪造）；唯一 writer 在各域既有模块，只在
            # commit_round 提交阶段调用一次，不新建事务。
            if (str(proposal.source_kind or "") != SOURCE_KP_OUTPUT
                    or str(proposal.authority or "") != AUTHORITY_FACT_PROPOSAL):
                raise ValueError("world_fact_authority_required: " + kind)
            payload = copy.deepcopy(op.get("payload") or {})
            if kind == "apply_world_hp":
                trunk_tools = importlib.import_module("coc.trunk_tools")
                result = trunk_tools.commit_world_hp(
                    state, scope.round_no, payload, rules=scope.rules)
            elif kind == "apply_world_npc":
                npc_behavior = importlib.import_module("coc.npc_behavior")
                result = npc_behavior.commit_world_npc(
                    state, scope.round_no, payload)
            elif kind == "apply_world_clue":
                clue_chain = importlib.import_module("coc.clue_chain")
                result = clue_chain.commit_world_clue(
                    state, scope.round_no, payload)
            else:
                structured_extraction = importlib.import_module(
                    "coc.structured_extraction")
                result = structured_extraction.commit_world_content(
                    state, scope.round_no, payload)
            writes.append({
                "op": kind,
                "result": copy.deepcopy(result if isinstance(result, dict)
                                        else {}),
            })
        elif kind in ("apply_world_time_context", "apply_world_note_temp",
                      "apply_world_ammo", "apply_world_undercurrent",
                      "apply_world_major_event", "apply_world_bond_event"):
            # Phase 7：六个事实域只接受 kp_output fact_proposal（提交口再复核，
            # 防 Router 抬高/伪造）；唯一 writer 在各域既有模块，只在 commit_round
            # 提交阶段调用一次，不新建事务。
            if (str(proposal.source_kind or "") != SOURCE_KP_OUTPUT
                    or str(proposal.authority or "") != AUTHORITY_FACT_PROPOSAL):
                raise ValueError("world_fact_authority_required: " + kind)
            payload = copy.deepcopy(op.get("payload") or {})
            if kind == "apply_world_time_context":
                time_flow = importlib.import_module("coc.time_flow")
                result = time_flow.commit_world_time_context(
                    state, scope.round_no, payload)
            elif kind == "apply_world_note_temp":
                structured_extraction = importlib.import_module(
                    "coc.structured_extraction")
                result = structured_extraction.commit_world_note_temp(
                    state, scope.round_no, payload)
            elif kind == "apply_world_ammo":
                structured_extraction = importlib.import_module(
                    "coc.structured_extraction")
                result = structured_extraction.commit_world_ammo(
                    state, scope.round_no, payload)
            elif kind == "apply_world_undercurrent":
                undercurrent = importlib.import_module("coc.undercurrent")
                result = undercurrent.commit_world_undercurrent(
                    state, scope.round_no, payload)
            elif kind == "apply_world_major_event":
                major_event = importlib.import_module("coc.major_event")
                result = major_event.commit_world_major_event(
                    state, scope.round_no, payload)
            else:
                social_rapport = importlib.import_module("coc.social_rapport")
                result = social_rapport.commit_world_bond_event(
                    state, scope.round_no, payload)
            writes.append({
                "op": kind,
                "result": copy.deepcopy(result if isinstance(result, dict)
                                        else {}),
            })
        elif kind == "apply_slice_mode":
            # 玩家明示的模式切换是控制提案，不是世界事实：提交口只接受
            # user_input / proposal，拒绝 fact_proposal 或只读来源混入。
            if (str(proposal.source_kind or "") != SOURCE_USER_INPUT
                    or str(proposal.authority or "") != AUTHORITY_PROPOSAL):
                raise ValueError("slice_control_authority_required")
            payload = copy.deepcopy(op.get("payload") or {})
            slice_mod = importlib.import_module(
                "coc.world_foundation_slice")
            result = slice_mod.commit_slice_mode(
                state, scope.round_no, payload)
            writes.append({
                "op": "apply_slice_mode",
                "result": copy.deepcopy(result if isinstance(result, dict)
                                        else {}),
            })
        elif kind == "apply_event":
            event = _resolve_value(copy.deepcopy(op.get("event") or {}),
                                   temp_to_real)
            event_type = str(event.get("type") or "")
            # 资源事件只有 rules.set_hp / set_san / set_mp 一个写者：无 rules
            # 通道时在调用 event_apply 之前拒绝（不走测试直写、零写入）。
            if (event_type in ("change_hp", "change_san", "change_mp")
                    and scope.rules is None):
                raise ValueError("apply_event_rules_missing: " + event_type)
            event_apply = _EventApplyChannel(
                importlib.import_module("coc.event_apply"), scope.rules,
                enqueue=bool(op.get("enqueue")))
            applied = event_apply.apply_event(state, event,
                                              round_no=scope.round_no)
            if not applied.get("ok"):
                raise ValueError(
                    "apply_event_failed: " + str(applied.get("reason") or ""))
            tid = str(op.get("temp_id") or "")
            target_id = ""
            if tid:
                if event_type != "item_appeared":
                    raise ValueError(
                        "apply_event_temp_id_unsupported: " + event_type)
                item_entities = importlib.import_module("coc.item_entities")
                found = item_entities.find_item_entity(
                    state, event.get("item_name"))
                target_id = str((found or {}).get("id") or "")
                if not target_id:
                    raise ValueError("apply_event_entity_missing: "
                                     "item_appeared")
                temp_to_real[tid] = target_id
                scope.temp_map[tid] = target_id
            writes.append({"op": "apply_event",
                           "type": str(event.get("type") or ""),
                           "event_id": str(applied.get("event_id") or ""),
                           "applied": bool(applied.get("applied")),
                           "target": target_id})
        else:
            raise ValueError(f"未知 op：{kind}")
    delta = {k: v for k, v in temp_to_real.items() if k not in before}
    return writes, delta


def _authority_violation(proposal: ToolProposal) -> str:
    """提交时复核 authority（封闭构造 + 变异防御；不允许抬升/只读写入）。"""
    kind = _normalize_source_kind(proposal.source_kind)
    auth = str(proposal.authority or "").strip().lower()
    if not kind:
        if auth:
            return "authority_without_source"
        return ""
    expected = SOURCE_AUTHORITY_MAP.get(kind)
    if expected is None:
        return "authority_denied"
    if auth != expected:
        return "authority_elevation_denied"
    if auth == AUTHORITY_READ_ONLY:
        return "authority_denied"
    return ""


def _is_event_proposal(proposal: ToolProposal) -> bool:
    return bool(proposal.event_type or proposal.source_kind)


def _merge_key_round_error(proposal: ToolProposal,
                           scope: ProposalScope) -> str:
    if not proposal.merge_key:
        return ""
    try:
        round_part = int(proposal.merge_key[0] or 0)
    except (TypeError, ValueError):
        return "merge_key_invalid"
    if round_part not in (0, int(scope.round_no)):
        return "merge_round_mismatch"
    return ""


def _merge_key_for(proposal: ToolProposal,
                   scope: ProposalScope) -> tuple[int, str, str] | None:
    if not proposal.merge_key:
        return None
    round_part = int(proposal.merge_key[0] or 0) or int(scope.round_no)
    return (round_part, str(proposal.merge_key[1]),
            str(proposal.merge_key[2]))


def _dedupe_attributions(entries: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for entry in entries:
        key = canonical_json(entry)
        if key in seen:
            continue
        seen.add(key)
        out.append(copy.deepcopy(entry))
    return out


def _run_validator(validator: Any, proposal: ToolProposal,
                   view: RoundReadView) -> str:
    """validator 只拿得到 RoundReadView（committed 基线 + 已受理提案叠加）。"""
    if validator is None:
        return ""
    try:
        verdict = validator(proposal, view)
    except Exception as exc:  # noqa: BLE001 - 校验异常按拒绝留痕
        return f"validator_exception:{type(exc).__name__}: {exc}"
    if verdict is None or verdict is True:
        return ""
    if verdict is False:
        return "validator_rejected"
    if isinstance(verdict, tuple) and len(verdict) >= 2:
        return "" if verdict[0] else str(verdict[1] or "validator_rejected")
    if isinstance(verdict, dict):
        if verdict.get("ok") is False:
            return str(verdict.get("reason") or "validator_rejected")
        return ""
    return "" if verdict else "validator_rejected"


def commit_round(scope: ProposalScope | None, final_revision: Any, *,
                 decision: bool = True, state: Any = None,
                 persist: Any = None,
                 validator: Any = None) -> RoundCommitReport:
    """S6 唯一提交口：允许提交时整体校验 → 依赖拓扑 → 合并裁决 → 应用 → 回执。

    · ``decision=False``：不提交，丢弃/过期本作用域提案，返回 ``rolled_back``；
    · 最终文本空白：不提交（空正文不补写状态），返回 ``rolled_back``；
    · 单提案校验失败只拒绝该提案及其依赖者，不阻止无依赖提案；
    · 合并键 ``(round, domain, target)``：同键 fact_proposal 优先于 proposal；
      同内容去重、同 authority 内容冲突拒绝（``merge_conflict``）；
      attribution 保留全部来源；只提交胜者一次；
    · pending 生命周期：显式 ``pending`` / 事件提案无 writer（``no_writer``）
      不应用，进入 ``RoundCommitReport.pending`` 并保留原因；
    · 读己写：``validator(proposal, view)`` 只拿到 ``RoundReadView``
      （committed 基线 + 本轮已受理提案叠加），不暴露 StateStore/写口；
    · 应用或 ``persist`` 失败：恢复提交前快照、清空本轮回执、提案状态回退，
      作用域恢复 open（可用同键重试；结果只成功一次）；
    · 幂等：同键同内容返回原回执（不二次写入）；同键异内容拒绝
      ``idempotency_conflict``，不写入。
    """
    if scope is None:
        return RoundCommitReport(rolled_back=True, error="no_scope")
    if scope.report is not None and scope.status == "committed":
        # 重复提交同一作用域：返回原报告/回执，不再写一次
        return scope.report
    if scope.status == "rolled_back":
        # 已回滚作用域再次提交：无操作（幂等），不再写一次
        return scope.report or RoundCommitReport(
            round_no=scope.round_no, session_id=scope.session_id,
            rolled_back=True, error="rolled_back")
    state = state if state is not None else scope.state
    report = RoundCommitReport(round_no=scope.round_no, session_id=scope.session_id)
    open_props = [p for p in scope.proposals
                  if p.status in OPEN_PROPOSAL_STATUSES]
    pending_order = [p.proposal_id for p in open_props]
    by_id = {p.proposal_id: p for p in scope.proposals}
    rejected: dict[str, str] = {}
    pended: dict[str, str] = {}
    merged_into: dict[str, tuple[str, str]] = {}

    def reject(pid: str, reason: str) -> None:
        if pid in rejected:
            return
        rejected[pid] = reason
        p = by_id.get(pid)
        if p is not None:
            p.status = "rejected"
            p.reject_reason = reason
            p.pending_reason = ""
            p.receipt = None

    def mark_pending(pid: str, reason: str) -> None:
        if pid in rejected or pid in pended:
            return
        pended[pid] = reason
        p = by_id.get(pid)
        if p is not None:
            p.mark_pending(reason)

    def pending_entries() -> list[dict]:
        entries: list[dict] = []
        for p in scope.proposals:
            if p.status != "pending":
                continue
            entries.append({
                "proposal_id": p.proposal_id, "tool": p.tool,
                "idempotency_key": p.idempotency_key,
                "reason": p.pending_reason or p.reject_reason or "pending",
                "source_kind": p.source_kind, "event_type": p.event_type,
            })
        return entries

    def _discard_open(reason: str, error: str) -> RoundCommitReport:
        for p in open_props:
            if p.status in OPEN_PROPOSAL_STATUSES:
                p.status = "expired"
                p.reject_reason = reason
                p.receipt = None
                report.rejected.append({
                    "proposal_id": p.proposal_id, "tool": p.tool,
                    "idempotency_key": p.idempotency_key, "reason": reason})
        report.rolled_back = True
        report.error = error
        report.pending = pending_entries()
        scope.receipts.clear()
        scope.temp_map.clear()
        scope.temp_owner.clear()
        scope.report = report
        scope.status = "rolled_back"
        return report

    if not decision:
        return _discard_open("commit_not_allowed", "commit_not_allowed")

    final_rev = _as_revision(final_revision)
    if not final_rev.text.strip():
        return _discard_open("empty_final_text", "empty_final_text")

    view = scope.read_view()

    # ---- 1) 单提案客观校验（scope / 临时 ID / 授权 / 证据 / 读视图） ----
    for p in open_props:
        if (str(p.session_id or "") != str(scope.session_id or "")
                or int(p.round_no if p.round_no is not None else -1)
                != int(scope.round_no)):
            reject(p.proposal_id, "scope_mismatch")
            continue
        bad_temp = _validate_temp_refs(p, scope)
        if bad_temp:
            reject(p.proposal_id, bad_temp)
            continue
        auth_err = _authority_violation(p)
        if auth_err:
            reject(p.proposal_id, auth_err)
            continue
        mk_err = _merge_key_round_error(p, scope)
        if mk_err:
            reject(p.proposal_id, mk_err)
            continue
        if _is_event_proposal(p) and not str(p.writer or "").strip():
            # 没有 writer 的事件提案进入显式 pending，不写状态
            mark_pending(p.proposal_id, "no_writer")
            continue
        if not p.ops:
            # 无写入提案：无需证据；提交阶段不再落库
            continue
        if not p.evidence:
            reject(p.proposal_id, "evidence_missing")
            continue
        resolved, err = _resolve_evidence(p, final_rev)
        if err:
            reject(p.proposal_id, err)
            continue
        if not resolved:
            reject(p.proposal_id, "evidence_stale")
            continue
        p.resolved_evidence = resolved
        if validator is not None:
            verdict_reason = _run_validator(validator, p, view)
            if verdict_reason:
                reject(p.proposal_id, verdict_reason)
                continue

    # ---- 2) 依赖图 / 循环 / 失败传递 ----
    deps_map: dict[str, set[str]] = {}
    known_ids = set(by_id)
    for p in open_props:
        if p.proposal_id in rejected or p.proposal_id in pended:
            continue
        deps = _effective_deps(p, scope)
        # 依赖必须指向本作用域内既有提案（含已提交/已拒绝）或已提交映射
        missing = {d for d in deps if d not in known_ids}
        deps_map[p.proposal_id] = deps - missing
        if missing:
            reject(p.proposal_id, "dependency_unmet")

    valid_ids = {pid for pid in pending_order
                 if pid not in rejected and pid not in pended}
    cyclic = _find_cycle_nodes(valid_ids, deps_map)
    for pid in sorted(cyclic):
        reject(pid, "dependency_cycle")

    changed = True
    while changed:
        changed = False
        for pid in pending_order:
            if pid in rejected or pid in pended:
                continue
            for dep in deps_map.get(pid, set()):
                if dep in rejected or dep in pended:
                    reject(pid, "dependency_unmet")
                    changed = True
                    break
                dep_prop = by_id.get(dep)
                if dep_prop is not None and dep_prop.status in (
                        "expired", "pending"):
                    reject(pid, "dependency_unmet")
                    changed = True
                    break

    # ---- 2.5) 合并键 (round, domain, target) 裁决 ----
    groups: dict[tuple[int, str, str], list[str]] = {}
    for pid in pending_order:
        if pid in rejected or pid in pended:
            continue
        p = by_id[pid]
        mk = _merge_key_for(p, scope)
        if mk is None:
            continue
        groups.setdefault(mk, []).append(pid)

    def _authority_rank(pid: str) -> int:
        auth = str(by_id[pid].authority or "").strip().lower()
        return AUTHORITY_RANK.get(auth, 1)

    for mk in sorted(groups):
        members = [pid for pid in groups[mk]
                   if pid not in rejected and pid not in pended]
        if not members:
            continue
        top_rank = max(_authority_rank(pid) for pid in members)
        top = [pid for pid in members if _authority_rank(pid) == top_rank]
        top_fps = {by_id[pid].merge_fingerprint() for pid in top}
        if len(top_fps) > 1:
            # 同 authority 内容冲突：整组拒绝并留痕（不靠提交顺序裁决）
            for pid in members:
                reject(pid, "merge_conflict")
            continue
        winner_pid = top[0]
        winner = by_id[winner_pid]
        attr_entries: list[dict] = []
        for pid in members:
            attr_entries.extend(by_id[pid].attribution_records())
        winner.attributions = _dedupe_attributions(attr_entries)
        for pid in members:
            if pid == winner_pid:
                continue
            reason = ("merge_duplicate" if pid in top
                      else "merge_overridden")
            merged_into[pid] = (winner_pid, reason)

    # 被合并者的依赖者改指向胜者（不因吸收而误报依赖缺失）
    for pid in list(deps_map):
        if pid in rejected or pid in pended:
            continue
        new_deps: set[str] = set()
        for dep in deps_map.get(pid, set()):
            if dep in merged_into:
                new_deps.add(merged_into[dep][0])
            else:
                new_deps.add(dep)
        deps_map[pid] = new_deps

    # ---- 3) 幂等预扫（既有回执 + 批内重复） ----
    reuse_of: dict[str, str] = {}
    key_first: dict[str, ToolProposal] = {}
    for pid in pending_order:
        if pid in rejected or pid in pended or pid in merged_into:
            continue
        p = by_id[pid]
        key = str(p.idempotency_key or "")
        if not key:
            continue
        existing = scope.receipts.get(key)
        if existing is not None:
            if existing.fingerprint == p.content_fingerprint():
                reuse_of[pid] = "__receipt__"
            else:
                reject(pid, "idempotency_conflict")
            continue
        first = key_first.get(key)
        if first is not None:
            if first.content_fingerprint() == p.content_fingerprint():
                reuse_of[pid] = first.proposal_id
            else:
                reject(pid, "idempotency_conflict")
        else:
            key_first[key] = p

    # 幂等/循环拒绝可能让依赖者失效：再传递一次
    changed = True
    while changed:
        changed = False
        for pid in pending_order:
            if pid in rejected or pid in pended or pid in merged_into:
                continue
            for dep in deps_map.get(pid, set()):
                if dep in rejected or dep in pended:
                    reject(pid, "dependency_unmet")
                    reuse_of.pop(pid, None)
                    changed = True
                    break

    # 胜者被拒时，被吸收者一并拒绝（不留半合并）
    changed = True
    while changed:
        changed = False
        for pid, (winner_pid, _reason) in list(merged_into.items()):
            if pid in rejected:
                continue
            if winner_pid in rejected:
                reject(pid, rejected[winner_pid])
                changed = True
            elif winner_pid in pended:
                reject(pid, "dependency_unmet")
                changed = True

    # ---- 4) 应用（整批快照；任一异常全部恢复） ----
    to_apply = [pid for pid in pending_order
                if pid not in rejected and pid not in pended
                and pid not in merged_into]
    order, leftovers = _topo_order(to_apply, deps_map)
    for pid in leftovers:
        reject(pid, "dependency_unmet")
    # leftovers 的依赖者一并拒绝（防御）
    changed = True
    while changed:
        changed = False
        for pid in to_apply:
            if pid in rejected:
                continue
            if any(d in rejected for d in deps_map.get(pid, set())):
                reject(pid, "dependency_unmet")
                reuse_of.pop(pid, None)
                changed = True
    to_apply = [pid for pid in order if pid not in rejected]
    # leftovers 拒绝的胜者：被吸收者一并拒绝
    changed = True
    while changed:
        changed = False
        for pid, (winner_pid, _reason) in list(merged_into.items()):
            if pid in rejected:
                continue
            if winner_pid in rejected:
                reject(pid, rejected[winner_pid])
                changed = True

    effective_merged = {pid: pair for pid, pair in merged_into.items()
                        if pid not in rejected}
    snapshot = state.snapshot() if state is not None else None
    before_temp_map = dict(scope.temp_map)
    scope._pre_commit_snapshot = snapshot
    pre_status_pids = list(to_apply) + list(effective_merged)
    scope._pre_commit_statuses = {pid: by_id[pid].status
                                  for pid in pre_status_pids}
    temp_to_real: dict[str, str] = dict(scope.temp_map)
    applied_receipts: dict[str, CommitReceipt] = {}
    new_keys: list[str] = []
    try:
        if to_apply and state is None:
            raise RuntimeError("no_state")
        for pid in to_apply:
            p = by_id[pid]
            key = str(p.idempotency_key or "")
            if pid in reuse_of:
                target = reuse_of[pid]
                if target == "__receipt__":
                    receipt = scope.receipts.get(key)
                else:
                    receipt = applied_receipts.get(target)
                if receipt is None:
                    raise RuntimeError("idempotency_receipt_missing")
                p.status = "committed"
                p.reject_reason = ""
                p.pending_reason = ""
                p.receipt = receipt
                if p.resolved_evidence:
                    p.resolved_evidence = list(p.resolved_evidence)
                if all(r.receipt_id != receipt.receipt_id
                       for r in report.committed):
                    report.committed.append(receipt)
                continue
            with state_access.writer_scope(p.writer or None):
                writes, delta = _apply_ops(state, p, scope, temp_to_real)
            receipt = CommitReceipt(
                proposal_id=p.proposal_id, session_id=str(scope.session_id),
                round_no=int(scope.round_no), idempotency_key=key,
                writes=writes,
                evidence=[a.public() for a in p.resolved_evidence],
                temp_to_real=delta, actor=p.writer or "engine",
                writer=p.writer or "engine", tool=p.tool,
                protocol_version=PROTOCOL_VERSION,
                fingerprint=p.content_fingerprint(),
                source_kind=p.source_kind, authority=p.authority,
                event_type=p.event_type, merge_key=p.merge_key,
                attributions=copy.deepcopy(p.attributions))
            p.status = "committed"
            p.reject_reason = ""
            p.pending_reason = ""
            p.receipt = receipt
            applied_receipts[pid] = receipt
            if key:
                scope.receipts[key] = receipt
                new_keys.append(key)
            report.committed.append(receipt)
        # 被吸收者复用胜者回执（不二次写入；attribution 已保留在胜者）
        for pid, (winner_pid, reason) in effective_merged.items():
            winner = by_id.get(winner_pid)
            winner_receipt = winner.receipt if winner is not None else None
            if winner_receipt is None:
                raise RuntimeError("merge_winner_receipt_missing")
            p = by_id[pid]
            p.status = "merged"
            p.reject_reason = ""
            p.pending_reason = ""
            p.receipt = winner_receipt
            report.merged.append({
                "proposal_id": pid, "tool": p.tool,
                "idempotency_key": p.idempotency_key,
                "into": winner_pid, "reason": reason,
            })
        if callable(persist):
            persist()
    except Exception as exc:  # noqa: BLE001 - 提交口失败不反向改写正文
        with state_access.writer_scope(state_access.CORE_OWNER):
            if state is not None and snapshot is not None:
                state.restore(snapshot)
        for key in new_keys:
            scope.receipts.pop(key, None)
        for pid, prev_status in scope._pre_commit_statuses.items():
            p = by_id.get(pid)
            if p is not None and p.status in ("committed", "merged"):
                p.status = prev_status
                p.receipt = None
        scope.temp_map = before_temp_map
        scope._pre_commit_snapshot = None
        scope._pre_commit_statuses = {}
        report.committed = []
        report.merged = []
        report.rolled_back = True
        report.error = f"{type(exc).__name__}: {exc}"
        report.rejected = [
            {"proposal_id": pid, "tool": by_id[pid].tool,
             "idempotency_key": by_id[pid].idempotency_key,
             "reason": rejected[pid]}
            for pid in pending_order if pid in rejected
        ]
        report.pending = pending_entries()
        scope.report = None
        scope.status = "open"
        return report

    # ---- 5) 汇总拒绝 / 待定清单 ----
    for pid in pending_order:
        if pid in rejected:
            p = by_id[pid]
            report.rejected.append({
                "proposal_id": pid, "tool": p.tool,
                "idempotency_key": p.idempotency_key,
                "reason": rejected[pid],
            })
    report.pending = pending_entries()
    scope._pre_commit_statuses = {}
    scope.report = report
    scope.status = "committed"
    return report


def rollback_scope(scope: ProposalScope | None, *,
                   restore: bool = False) -> RoundCommitReport | None:
    """回滚/丢弃本轮提案作用域（幂等）。

    · 未提交：只丢弃作用域提案（标记 expired），已提交 StateStore 从未被触碰；
    · 已提交后回滚（如存档失败）：``restore=True`` 时恢复提交前快照、清空回执、
      提案状态回退；重复调用返回原报告，不再有操作。
    """
    if scope is None:
        return None
    if scope.status == "rolled_back":
        return scope.report
    report = RoundCommitReport(round_no=scope.round_no,
                               session_id=scope.session_id)
    if scope.status == "committed":
        if restore and scope.state is not None \
                and scope._pre_commit_snapshot is not None:
            with state_access.writer_scope(state_access.CORE_OWNER):
                scope.state.restore(scope._pre_commit_snapshot)
        for p in scope.proposals:
            if p.status in ("committed", "merged"):
                p.status = "validated"
                p.receipt = None
        scope.receipts.clear()
        report.rolled_back = True
        report.error = "rolled_back_after_commit"
        scope.report = report
        scope.status = "rolled_back"
        scope._pre_commit_snapshot = None
        scope._pre_commit_statuses = {}
        scope.temp_map.clear()
        scope.temp_owner.clear()
        return report
    for p in scope.proposals:
        if p.status in OPEN_PROPOSAL_STATUSES:
            p.status = "expired"
            p.reject_reason = "round_rolled_back"
            p.receipt = None
            report.rejected.append({
                "proposal_id": p.proposal_id, "tool": p.tool,
                "idempotency_key": p.idempotency_key,
                "reason": "round_rolled_back",
            })
    scope.receipts.clear()
    scope.temp_map.clear()
    scope.temp_owner.clear()
    report.rolled_back = True
    report.error = "rolled_back"
    scope.report = report
    scope.status = "rolled_back"
    scope._pre_commit_snapshot = None
    scope._pre_commit_statuses = {}
    return report
