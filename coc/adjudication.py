# -*- coding: utf-8 -*-
"""裁决回流面
================================================

定位
----
补「后台 → 状态」的**裁决回流**契约：`candidate_conflict` / claim conflict
只做到「可见」——谁读、谁裁、supersede 由谁触发，由本模块定义契约：

    AdjudicationRequest   冲突输入（conflict_id / old_entry / new_claim / evidence）
    AdjudicationResult    裁决输出（decision / supersedes_id / reason）
    apply_result          程序执行已裁决结果（只调 entity_model 既有 API）

本模块**已接线**：两个 pre_persist / pre_inject 阶段钩子读冲突源 →
后台 LLM 裁决 → 结果下一次开轮时经 `apply_result` 落既有写面；
`apply_result` 本身仍不接 LLM、不读 state 以外的东西（见文末「接线」节）。
开关 `ADJUDICATION_ENABLED` 缺省 0。

裁决由谁触发（本契约的边界）
----------------------------
· **裁决**是判断「两条事实哪条成立」——归 AI / 规则 / 人工（分工原则：
  AI 管叙事应该，程序管客观是否）。本模块**不产生**裁决、不猜、不兜底；
· **程序**只在拿到 `AdjudicationResult` 后执行落库（`apply_result`）；
· `supersede` 的触发点是 `AdjudicationResult(decision="supersede",
  supersedes_id=...)` 这一条显式裁决，不是「程序看到冲突就自动取代」；
· 后台 LLM 只产 `decision/reason/confidence`，
  低置信/无证据 → `keep_old` + `need_human`（见文末）；程序仍只执行，
  不替 AI 判断、不兜底、不新建写入面。

四种裁决 → 既有 API（不新增写入面）
-----------------------------------
| decision  | 语义                         | 调用的既有 API |
|-----------|------------------------------|----------------|
| keep_old  | 旧条目成立，新主张丢弃       | 无（不写） |
| keep_new  | 新主张成立，旧条目退役       | `entity_model.supersede_entry`（旧 `valid_to` / `superseded_by` 指向新条目） |
| keep_both | 两者并存                     | `entity_model.add_entry`（旧条目一字不动） |
| supersede | 旧条目折进 `supersedes_id` 指定的既有条目 | `entity_model.fold_entry_into`（不新建第三条） |

`keep_new` / `keep_both` 的「新条目」只从 `new_claim` 取既有字段
（kind/attribute、content/value_text、quote、source_type、可选 claim_id /
evidence_quote / cause）——本模块不改写叙事、不做语义归并。

事件级冲突（事件卡 `supersedes`）不在本模块范围：`candidate_conflict` 是条目级
冲突；将来若要执行事件取代，调用方走既有 `event_chain.save_card` / `get_card`
的读改写面，本模块不新增事件写入口。

设计依据
--------
· 分工原则：程序执行客观写入（条目失效/追加），「哪条事实成立」的语义判断
  留在裁决者；本模块不判断冲突内容。
· AI 判断权保留：程序不预判、不接管、不兜底——没有裁决结果就不写。
· 有序度：`keep_old` / 缺字段 / 未知 decision → 明确拒绝或零写入，不静默猜。
· 剃刀原理：只加一个执行函数，不新增状态类型、缓存、工具、LLM 调用。
· 开关法：`ADJUDICATION_ENABLED` 缺省 0。关态 = 两个钩子首行直接返回：
  零读取、零 LLM、零写入、零 trace，等价于未接入；`apply_result` 本身
  的调用面不变（开态才被调用）。
· 盲 AI 原则：不注入、不产生任何给 KP 的文本。后台裁决调用只看两条说法与
  原文引句；提示词只讲职责/输出规范，不讲系统会写什么、下一轮谁读。
· 有序度：LLM 超时/坏 JSON/低置信/无原文证据/写面拒绝 → 只 trace + 落自有
  报告，不阻断本轮；低置信落 `keep_old` + `need_human`，不猜。

队列在 state 之外
------------------------
后台 ready 通常落在「收集轮 save 之后、下一轮 restore 之前」；restore 用
旧快照覆盖 state.typed_data，若队列放在 state 内会被吞，apply 钩子判 lost
（长局下 applied 恒为 0）。因此 ready 结果落 **state 之外的独立队列**
`<saves_dir>/adjudication_pending/<session_id>/adjudication_pending.json`，
key=`session_id|conflict_id|collect_round`；apply 钩子从队列读，应用成功后
删条目（应用后删 = 幂等）。state 里的 `pending` 降级为只读镜像（报告/观测用），
不再是 apply 的判据，因此 save/restore 不再影响结果。

设计依据：
· 程序=物理支柱：程序只执行已裁决结果，队列只搬运数据，不判断哪条成立；
· AI 判断权保留：队列不预判、不兜底，没有 ready 结果就不写；
· 有序度：写面原子替换；失败保留（apply 出错不删条目），连续失败转 need_human
  留队不丢；坏档拒绝覆盖；
· 剃刀原理：只加一个独立文件与读写函数，复用既有 `apply_result` 唯一写面；
· 开关法：`ADJUDICATION_ENABLED` 缺省 0；关态零读取、零写入、零 trace。

写面三校验
----------
`apply_result` 是裁决唯一写入面，写前做三道客观校验
（不改裁决语义，只在写面前加客观校验）：
· quote grounded：`AdjudicationRequest.source_text` 携带收集轮原文；`keep_new` /
  `keep_both` 写前用 `fact_writeback.quote_is_grounded` 逐字核新 claim/新侧证据
  的 quote；核不过 → decision 降级 `keep_old` + `need_human`，零写；
  无 source_text（旧调用/直接 API）时不臆断、不降级。
· duplicate_active：`keep_both` 写前查同实体同 kind 同值（空白归一）的 active
  条目；已存在 → 不新增、记 `duplicate_active`、`new_entry_id` 指向既有条目，
  旧条目仍 active。
· claim_id：`build_request` 把候选 `claim_id` 放进 `new_claim`；`apply_result`
  写 entry 时透传；无 claim_id → 写 entry.conflict_id（不伪造 claim_id）。

设计依据：分工原则（程序只判客观是否）、AI 判断权保留（不替 AI
改判，只拒绝无据写入）、有序度（无据/重复 → 明确标记，不静默写）、剃刀原理
（复用 quote_is_grounded，不新增第二套比对）、开关法（关态行为逐字不变）。

"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Any

import config  # noqa: E402  （开关 ADJUDICATION_ENABLED / MAX_PER_ROUND 运行时读——测试可 patch）
from coc import entity_claim as _entity_claim  # noqa: E402  （claim conflict 报告只读；att→kind）
from coc import entity_model as _entity_model  # noqa: E402  （条目唯一写入路径）
from coc import fact_writeback as _fact_writeback  # noqa: E402  （candidate_conflict 报告只读）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "adjudication"
SOURCE = "adjudication"
# 四种裁决（枚举写死，未知值拒绝——不静默当 keep_old）。
DECISIONS = ("keep_old", "keep_new", "keep_both", "supersede")
DEFAULT_SOURCE_TYPE = "assertion"   # 新主张由叙事断言提出（枚举合法值之一）


# ============================================================
# 契约数据
# ============================================================
@dataclass(frozen=True)
class AdjudicationRequest:
    """一条待执行的冲突输入（只承载数据，不含任何判断）。

    · conflict_id：冲突标识（调用方/候选行给出；只用于 trace 与对账）；
    · old_entry：既有条目的只读快照（至少 entry_id；entity_id 可在 old_entry
      （candidate_conflict 行）或 new_claim 里给出；其余字段原样透传，本模块
      不改写）；
    · new_claim：新主张（claim 报告行或同形 dict：entity_id / kind 或
      attribute / content 或 value_text / quote / source_type / 可选 claim_id …）；
    · evidence：裁决依据（原样保留，只进 trace，不写状态）；
    · source_text：**收集轮原文**。
      只在 `apply_result` 写 keep_new/keep_both 前用于逐字核对新引句；空 = 旧
      调用/直接 API，无原文可核 → 不臆断、不降级（不改变旧调用行为）。
    """

    conflict_id: str
    old_entry: dict
    new_claim: dict
    evidence: Any = ()
    source_text: str = ""

    def __post_init__(self) -> None:
        if not str(self.conflict_id or "").strip():
            raise ValueError("conflict_id 不能为空")
        if not isinstance(self.old_entry, dict):
            raise ValueError("old_entry 必须是 dict")
        if not isinstance(self.new_claim, dict):
            raise ValueError("new_claim 必须是 dict")


@dataclass(frozen=True)
class AdjudicationResult:
    """裁决者给出的结果（本模块不生成；只按它执行）。

    · decision ∈ DECISIONS；
    · supersedes_id：decision=supersede 时必填——被折进/取代的**既有条目** id
      （程序只按它调 fold_entry_into；目标不存在/已失效由既有 API 拒绝）；
    · reason：裁决理由（只进 trace / 返回值，不写条目）。
    """

    decision: str
    supersedes_id: str = ""
    reason: str = ""

    def __post_init__(self) -> None:
        if str(self.decision or "") not in DECISIONS:
            raise ValueError(
                f"未知裁决 '{self.decision}'（合法：{list(DECISIONS)}）")


# ============================================================
# 小工具（只归一，不判断）
# ============================================================
def _trace(trace, event: str, detail: str) -> None:
    """trace 面失败不影响已裁决结果执行（与模块总线同口径）。"""
    if trace is None:
        return
    try:
        trace(MODULE_NAME, event, detail)
    except Exception:       # noqa: BLE001 - 观测面失败不影响执行
        pass


def _round_of(state, round_no) -> int:
    """执行轮次：显式给定优先，否则读 state.get_round()；必须 > 0。

    与 entity_model.supersede_entry / fold_entry_into 的校验同源
    （valid_to=0 表示未失效，用 0 退役会让旧条目仍然有效）。
    """
    if round_no is None:
        try:
            value = int(state.get_round() or 0)
        except Exception:   # noqa: BLE001 - 只读防呆
            value = 0
    else:
        try:
            value = int(round_no or 0)
        except (TypeError, ValueError):
            value = 0
    if value <= 0:
        raise ValueError("裁决执行轮次必须 > 0（valid_to=0 表示未失效）")
    return value


def _ids(request: AdjudicationRequest) -> tuple[str, str]:
    """(entity_id, old_entry_id)：旧条目必须带 entry_id；entity_id 可来自
    old_entry（candidate_conflict 行）或 new_claim（条目行本身不带 entity_id）。"""
    old = request.old_entry or {}
    claim = request.new_claim or {}
    eid = str(old.get("entity_id") or claim.get("entity_id") or "").strip()
    oid = str(old.get("entry_id") or "").strip()
    if not eid:
        raise ValueError("entity_id 不能为空（old_entry 或 new_claim 至少一处给出）")
    if not oid:
        raise ValueError("old_entry.entry_id 不能为空")
    claim_eid = str(claim.get("entity_id") or "").strip()
    if claim_eid and claim_eid != eid:
        raise ValueError(
            f"new_claim.entity_id='{claim_eid}' 与 old_entry.entity_id='{eid}' "
            f"不一致（跨实体冲突不归本接口）")
    return eid, oid


def _claim_entry(request: AdjudicationRequest) -> dict:
    """new_claim → entity_model 新条目实参（只取既有字段，不改写内容）。"""
    claim = dict(request.new_claim or {})
    kind = str(claim.get("kind") or claim.get("attribute") or "").strip()
    if kind not in _entity_model.ENTRY_KINDS:
        raise ValueError(
            f"new_claim 的 kind/attribute='{kind}' 不是合法条目类型"
            f"（合法：{list(_entity_model.ENTRY_KINDS)}）")
    content = claim.get("content")
    if content is None:
        content = claim.get("value_text")
    if content is None:
        content = claim.get("value")
    content = str(content or "").strip()
    if not content:
        raise ValueError("new_claim 无可用 content/value_text（不写空条目）")
    payload = {
        "kind": kind,
        "content": content,
        "quote": str(claim.get("quote") or ""),
        "source": SOURCE,
        "source_type": (str(claim.get("source_type") or "").strip()
                        or DEFAULT_SOURCE_TYPE),
    }
    # claim_id 透传：新 claim 显式带
    # claim_id 就用它；没有 → 透传 conflict_id 溯源（对账口径：objective entry
    # 带 claim_id 或可回溯 conflict_id）。两者都只在显式给出时落键——不伪造
    # claim_id。
    claim_id = _s(claim.get("claim_id"))
    if claim_id:
        payload["claim_id"] = claim_id
    else:
        payload["conflict_id"] = _s(request.conflict_id)
    # 可选扩展字段：只有 new_claim 显式给出才透传（与 entity_model 同口径）。
    for key in ("story_time", "evidence_quote", "cause"):
        if key in claim and claim.get(key) is not None:
            payload[key] = claim[key]
    return payload


def _add_entry_kwargs(payload: dict) -> dict:
    """supersede_entry / add_entry 共用的可选实参（缺省不传 = 不写该键）。"""
    kwargs = {
        "quote": payload.get("quote", ""),
        "source": payload.get("source", SOURCE),
        "source_type": payload.get("source_type", DEFAULT_SOURCE_TYPE),
    }
    for key in ("story_time", "evidence_quote", "cause", "claim_id",
                "conflict_id"):
        if key in payload:
            kwargs[key] = payload[key]
    return kwargs


def _new_side_quotes(request: AdjudicationRequest) -> list[str]:
    """新主张/新侧证据的引句（只读，不改写）。

    · new_claim.quote 必须参与核对（写进条目的就是它）；
    · evidence 里 side=new 的引句参与核对；
    · 旧条目引句（side=old / old_entry.quote）不参与：它来自更早轮，收集轮
      原文里本来就可能没有。
    """
    claim = request.new_claim or {}
    out: list[str] = []
    quote = _s(claim.get("quote"))
    if quote:
        out.append(quote)
    for item in request.evidence if isinstance(request.evidence, (list, tuple)) \
            else ():
        if not isinstance(item, dict):
            continue
        if _s(item.get("side")).lower() != "new":
            continue
        q = _s(item.get("quote"))
        if q:
            out.append(q)
    return list(dict.fromkeys(out))


def _quotes_grounded(request: AdjudicationRequest) -> tuple[bool, list[str]]:
    """写前核对新引句是否在收集轮原文中逐字有据。

    返回 (可写?, 未核过的引句列表)。复用 `fact_writeback.quote_is_grounded`
    （不复制比对逻辑）。无 source_text → 无可核原文，返回 (True, [])：
    旧调用/直接 API 的行为逐字不变（不臆断为无据）。
    """
    text = _s(request.source_text)
    if not text:
        return True, []
    quote = _s((request.new_claim or {}).get("quote"))
    if not quote:
        return False, ["<empty>"]       # 没有引句 = 没有原文依据
    quotes = _new_side_quotes(request)
    bad = [q for q in quotes
           if not _fact_writeback.quote_is_grounded(q, text)]
    return (not bad), bad


def _active_duplicate(state, entity_id: str, kind: str,
                      content: str) -> dict | None:
    """同实体/同 kind/同值（空白归一）的 active 条目；无 → None。

    keep_both 写前查它，已存在就不新增（只读，不改条目）。
    """
    try:
        rows = _entity_model.list_entries(state, entity_id, active_only=True)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按没有重复
        return None
    target = _norm(content)
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(row, dict):
            continue
        if _s(row.get("kind")) != kind:
            continue
        if _norm(row.get("content")) == target:
            return dict(row)
    return None


# ============================================================
# 执行
# ============================================================
def apply_result(state, request: AdjudicationRequest,
                 result: AdjudicationResult, round_no=None,
                 trace=None) -> dict:
    """执行一条**已裁决**结果；只调 entity_model 既有 API，不直写状态。

    返回 `{conflict_id, decision, applied, entity_id, old_entry_id,
    new_entry_id, supersedes_id, reason, round, raw_decision, need_human,
    quote_grounded, duplicate_active, claim_id}`（applied=False = 零写）。
    校验不通过 / 既有 API 拒绝 → ValueError（不落库、不改任何条目）。

    写面三校验（只在写前加客观校验，不改四类裁决语义）：
    · quote grounded：keep_new/keep_both 的新引句不在收集轮原文 → decision 降级
      keep_old + need_human，零写；
    · duplicate_active：keep_both 的新值已 active（同实体/同 kind/同值）→ 不新增，
      new_entry_id 指向既有条目，旧条目仍 active；
    · claim_id：写 entry 时透传 new_claim.claim_id；无 → entry.conflict_id 溯源。
    """
    if not isinstance(request, AdjudicationRequest):
        raise TypeError("request 必须是 AdjudicationRequest")
    if not isinstance(result, AdjudicationResult):
        raise TypeError("result 必须是 AdjudicationResult")
    entity_id, old_entry_id = _ids(request)
    round_no = _round_of(state, round_no)
    decision = str(result.decision or "")
    if decision not in DECISIONS:       # 兜底：绕过 dataclass 的调用方也拒绝
        raise ValueError(f"未知裁决 '{decision}'（合法：{list(DECISIONS)}）")

    out = {
        "conflict_id": str(request.conflict_id or ""),
        "decision": decision,
        "raw_decision": decision,
        "applied": False,
        "entity_id": entity_id,
        "old_entry_id": old_entry_id,
        "new_entry_id": "",
        "supersedes_id": str(result.supersedes_id or ""),
        "reason": str(result.reason or ""),
        "round": round_no,
        "need_human": False,
        "quote_grounded": None,     # None=本裁决不写新条目/无原文可核
        "duplicate_active": False,
        "claim_id": "",
    }

    if decision == "keep_old":
        # 旧条目成立：新主张丢弃；不调用任何写入 API。
        _trace(trace, "keep_old",
               f"conflict={out['conflict_id']} entity={entity_id} "
               f"old={old_entry_id} round={round_no} "
               f"evidence_n={_evidence_n(request.evidence)}")
        return out

    if decision in ("keep_new", "keep_both"):
        payload = _claim_entry(request)
        claim_id = _s(payload.get("claim_id"))
        trace_id = claim_id or _s(payload.get("conflict_id"))
        # ① quote grounded：核不过就不写，降级 keep_old +
        #    need_human（不替 AI 改判内容，只拒绝无据写入）。
        grounded, bad_quotes = _quotes_grounded(request)
        if not grounded:
            out.update({
                "decision": "keep_old",
                "reason": f"need_human|quote_not_grounded|{out['reason']}",
                "need_human": True,
                "quote_grounded": False,
            })
            _trace(trace, "quote_not_grounded",
                   f"conflict={out['conflict_id']} entity={entity_id} "
                   f"old={old_entry_id} raw_decision={decision} "
                   f"bad_n={len(bad_quotes)} round={round_no} 零写")
            return out
        out["quote_grounded"] = (True if _s(request.source_text) else None)
        out["claim_id"] = claim_id

        if decision == "keep_both":
            # ② duplicate_active：同实体/同 kind/同值已
            #    active → 不新增，旧条目一字不动。
            dup = _active_duplicate(state, entity_id, payload["kind"],
                                    payload["content"])
            if dup is not None:
                out.update({
                    "duplicate_active": True,
                    "new_entry_id": _s(dup.get("entry_id")),
                    "reason": f"duplicate_active|{out['reason']}",
                })
                _trace(trace, "duplicate_active",
                       f"conflict={out['conflict_id']} entity={entity_id} "
                       f"old={old_entry_id} existing={out['new_entry_id']} "
                       f"round={round_no} 不新增")
                return out
            row = _entity_model.add_entry(
                state, entity_id, payload["kind"], payload["content"],
                round=round_no, **_add_entry_kwargs(payload))
            out.update({"applied": True,
                        "new_entry_id": str(row.get("entry_id") or "")})
            _trace(trace, "keep_both",
                   f"conflict={out['conflict_id']} entity={entity_id} "
                   f"old={old_entry_id} new={out['new_entry_id']} "
                   f"claim={trace_id} round={round_no}")
            return out

        # decision == "keep_new"
        res = _entity_model.supersede_entry(
            state, entity_id, old_entry_id,
            payload, round=round_no)
        out.update({"applied": True,
                    "new_entry_id": str(res.get("new_entry_id") or "")})
        _trace(trace, "keep_new",
               f"conflict={out['conflict_id']} entity={entity_id} "
               f"old={old_entry_id} new={out['new_entry_id']} "
               f"claim={trace_id} round={round_no}")
        return out

    # decision == "supersede"：旧条目折进既有条目（不新建第三条）。
    supersedes_id = str(result.supersedes_id or "").strip()
    if not supersedes_id:
        raise ValueError("decision=supersede 必须给 supersedes_id"
                         "（被折进的既有条目 id）")
    if supersedes_id == old_entry_id:
        raise ValueError("supersedes_id 不能等于 old_entry_id（旧条目不能折进自己）")
    res = _entity_model.fold_entry_into(
        state, entity_id, entry_id=old_entry_id,
        into_entry_id=supersedes_id, round=round_no, source=SOURCE)
    out.update({"applied": True,
                "supersedes_id": supersedes_id,
                "new_entry_id": ""})
    _trace(trace, "supersede",
           f"conflict={out['conflict_id']} entity={entity_id} "
           f"old={old_entry_id} into={supersedes_id} round={round_no} "
           f"folded={res.get('folded_entry_id')} kept={res.get('kept_entry_id')}")
    return out


def _evidence_n(evidence) -> int:
    """evidence 的条数（只用于 trace；坏值按 0/1）。"""
    if evidence is None:
        return 0
    if isinstance(evidence, (list, tuple, set)):
        return len(evidence)
    return 1


# ============================================================
# 接线
# ------------------------------------------------------------
# 数据流（两个阶段钩子，均由 coc/default_services.build_stage_hooks 注册）：
#
#   pre_persist 2.65  adjudication_hook
#       本轮冲突源（fact_writeback / fact_compare / entity_claim 的本轮报告）
#       → 去重（同实体+旧条目+kind+新值只留一条，已处理过的键不再请求）
#       → 每轮**最多 1 条** AdjudicationRequest
#       → 先落独立队列 `adjudication_pending.json`（status=running）
#       → asyncio.create_task 后台 LLM 裁决（**不 await**；前台/存档不等）
#       → 结果写回独立队列（status=ready）；state pending 只做只读镜像。
#
#   pre_inject 0.5  adjudication_apply_hook
#       下一轮开轮、事实清单构建之前，从独立队列读 ready 结果，经
#       `apply_result` 落到既有条目写面（唯一写入路径不变），成功后删条目。
#       队列在 state 之外，save/restore 覆盖 state 不再吞结果。
#       所以「结果下一轮才可见」，且本轮生成/存档不被裁决阻塞。
#
# 失败路径：LLM 超时/坏 JSON/无原文证据/低置信 → 只 trace + 落自有报告
# （`adjudication` 扩展类型），不抛、不阻断本轮。写面拒绝（apply 失败）→
# 条目留在队列、下轮重试；连续失败转 need_human 留队，不丢。
# 低置信/无证据：decision=keep_old + need_human 标记（不写条目，等人工）。
# ============================================================
STATE_TYPE = "adjudication"          # 报告/镜像落点（扩展类型，register_type 幂等）
LAST_KEY = "last"
ROUNDS_KEY = "rounds"
PENDING_KEY = "pending"
HANDLED_KEY = "handled"
KEEP_ROWS = 80                       # 报告噪声行上限（phase=collect；apply 对账行永不裁）
KEEP_HANDLED = 200                   # 已处理键上限（防无限膨胀）
CONFIDENCE_FLOOR = 0.6               # 低于此置信 → keep_old + need_human（不猜）
MAX_EVIDENCE = 8
MAX_CONTENT = 200
MAX_TARGETS = 5                      # 给裁决者的其它同类条目上限
STALE_ROUNDS = 5                     # pending 跨轮超过此数 → 视为过期（不执行）
ASK_TEMPERATURE = 0.0
ASK_MAX_TOKENS = 400
ASK_TIMEOUT = 20.0                   # 单次裁决超时（秒）；超时只 trace
ASK_ATTEMPTS = 2                     # 坏 JSON 重发 1 次；超时/异常不重发
ASK_RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"

# 后台任务表：id(state) → asyncio.Task（模块级只为保活 + wait_background 测试口；
# 不参与任何状态读写；done 回调清理）。
_LIVE: dict[int, "asyncio.Task"] = {}

# 独立持久队列：放 state 之外，save/restore 不碰。
QUEUE_SCHEMA = 1
QUEUE_DIRNAME = "adjudication_pending"     # <saves>/adjudication_pending/<sid>/
QUEUE_FILENAME = "adjudication_pending.json"
MAX_APPLY_ATTEMPTS = 2                     # apply 重试上限；超限留队转 need_human
_SID_ALLOWED = frozenset("_-")


def enabled() -> bool:
    """开关：ADJUDICATION_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "ADJUDICATION_ENABLED", False))


def max_per_round() -> int:
    """每轮请求上限：读 config.ADJUDICATION_MAX_PER_ROUND，**硬上限 1**。

    「每轮最多 1 条」：即使 env 配成 3，本函数也只返回 1/0；
    配置 0 = 暂停收集（开关仍开，只应用上一轮已就绪结果）。
    """
    try:
        n = int(getattr(config, "ADJUDICATION_MAX_PER_ROUND", 1))
    except (TypeError, ValueError):
        n = 1
    return min(1, max(0, n))


# ------------------------------------------------------------
# 自有报告（只写本模块扩展类型；不碰 entity/entry）
# ------------------------------------------------------------
def _ensure_type(state) -> None:
    state.register_type(
        STATE_TYPE, version=1,
        description="裁决回流：请求/后台结果/下一轮应用/已处理键（last|rounds|pending|handled）")


def _rows(state) -> list[dict]:
    try:
        rows = state.get_data(STATE_TYPE, ROUNDS_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, (list, tuple)) else []


def last_report(state) -> dict:
    """最近一条裁决回流报告行；无/坏档 → {}（不抛）。"""
    try:
        row = state.get_data(STATE_TYPE, LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return dict(row) if isinstance(row, dict) else {}


def _append_row(state, row: dict) -> None:
    _ensure_type(state)
    rows = _rows(state)
    rows.append(dict(row))
    # 报告行上限只裁“逐轮噪声行”
    # （phase=collect，多为 no_conflict），**apply 对账行永不裁**——否则长局
    # （>KEEP_ROWS 轮）后每次 apply 都被上限挤掉，apply_rows 出现漏记。
    excess = len(rows) - KEEP_ROWS
    if excess > 0:
        kept: list[dict] = []
        for r in rows:
            if excess > 0 and str(r.get("phase")) != "apply":
                excess -= 1          # 从最早的非 apply 行开始丢
                continue
            kept.append(r)
        rows = kept
    state.set_data(STATE_TYPE, ROUNDS_KEY, rows, source=MODULE_NAME)
    state.set_data(STATE_TYPE, LAST_KEY, dict(row), source=MODULE_NAME)


def read_pending(state) -> dict | None:
    """state 里的 pending **只读镜像**（报告/观测用；无 → None）。

    apply 的唯一判据是独立队列
    （`read_queue(session_id)`）；本镜像会随 save/restore 丢失，不参与应用。
    """
    try:
        row = state.get_data(STATE_TYPE, PENDING_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    return dict(row) if isinstance(row, dict) else None


def _set_pending(state, value) -> None:
    _ensure_type(state)
    state.set_data(STATE_TYPE, PENDING_KEY, value, source=MODULE_NAME)


def handled_keys(state) -> set[str]:
    """已处理过的冲突键（跨轮去重；只读本模块报告）。"""
    try:
        rows = state.get_data(STATE_TYPE, HANDLED_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return set()
    out: set[str] = set()
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if isinstance(row, dict) and str(row.get("key") or "").strip():
            out.add(str(row["key"]))
    return out


def _mark_handled(state, key: str, row: dict) -> None:
    _ensure_type(state)
    try:
        rows = state.get_data(STATE_TYPE, HANDLED_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        rows = []
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, (list, tuple)) else []
    rows.append(dict(row, key=str(key or "")))
    state.set_data(STATE_TYPE, HANDLED_KEY, rows[-KEEP_HANDLED:], source=MODULE_NAME)


# ------------------------------------------------------------
# 独立持久队列
# ------------------------------------------------------------
# 落点：`<saves_dir>/adjudication_pending/<session_id>/adjudication_pending.json`
#       （会话目录；与 npc_pool_store 的 `<saves>/npc_pool/<sid>/` 同构）
# key ：`<session_id>|<conflict_id>|<collect_round>`
#
# 为什么不在 state：后台 ready 通常落在「收集轮 save 之后、下一轮 restore 之前」；
# restore 用旧快照覆盖 state.typed_data，ready 被吞，apply 钩子判 lost。
# 队列是 state 之外的独立文件，save/restore 都不碰它；apply 只认队列。
#
# 文件：{"schema":1, "session_id":..., "entries":[...]}
#   entries —— 待应用条目（running/ready/failed/apply_error/needs_human），
#              按收集轮升序；应用成功后删条目 = 幂等（重放看不到条目）。
# 不做持久「已应用台账」：队列跨 save/restore，state 却可能读回更早的档；
# 永久台账会吞掉「读旧档后同一轮重放」的合法裁决，这正是要治的丢结果。
# 写面：只有 _write_queue（同目录 tmp + os.replace 原子替换，不半写）。
# 失败保留：apply_result 抛错 → 条目留在队里（status=apply_error，attempts+1），
# 下一轮继续；连续 MAX_APPLY_ATTEMPTS 次仍失败 → status=needs_human 留队不再
# 自动重试（不丢，等人工）。
# ------------------------------------------------------------
def _saves_dir() -> str:
    """档池根目录（运行时读 config.SAVES_DIR；测试可 patch）。"""
    return str(getattr(config, "SAVES_DIR", "") or "saves")


def _clean_session_id(session_id) -> str:
    """会话标识清洗（与 SessionManager / npc_pool_store 同口径）。"""
    sid = _s(session_id)
    if not sid or any(c not in _SID_ALLOWED and not c.isalnum() for c in sid):
        raise ValueError(f"非法的会话标识（裁决队列）：{session_id!r}")
    return sid


def queue_path(session_id, saves_dir=None) -> str:
    """本会话队列文件的绝对路径（不创建目录、不碰文件）。"""
    sid = _clean_session_id(session_id)
    return os.path.join(str(saves_dir or _saves_dir()), QUEUE_DIRNAME, sid,
                        QUEUE_FILENAME)


def _queue_key(session_id, conflict_id, round_no) -> str:
    """队列入队键：key = session_id + conflict_id + round。"""
    return f"{_s(session_id)}|{_s(conflict_id)}|{int(round_no or 0)}"


def _read_queue(session_id, saves_dir=None) -> dict:
    """读整条队列；文件不存在 → 空队列；坏档 → 空 + error（读面不抛）。

    `exists` 区分「本来就没有」与「有但坏了」——写面据此拒绝覆盖坏档
    （失败保留：坏档也不能被一次盲写清空）。
    """
    path = queue_path(session_id, saves_dir)
    empty = {"schema": QUEUE_SCHEMA, "session_id": _s(session_id),
             "entries": [], "exists": False, "error": ""}
    if not os.path.exists(path):
        return empty
    empty["exists"] = True
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        empty["error"] = f"{type(exc).__name__}: {exc}"
        return empty
    if not isinstance(raw, dict):
        empty["error"] = "坏队列：顶层不是 dict"
        return empty
    entries = raw.get("entries")
    try:
        empty["schema"] = int(raw.get("schema") or QUEUE_SCHEMA)
    except (TypeError, ValueError):
        empty["schema"] = QUEUE_SCHEMA
    empty["entries"] = [dict(e) for e in entries
                        if isinstance(e, dict)] if isinstance(entries, list) else []
    return empty


def _write_queue(session_id, data: dict, saves_dir=None) -> None:
    """唯一写面：同目录 tmp + os.replace；条目重新清洗，不落坏值。"""
    path = queue_path(session_id, saves_dir)
    entries = [dict(e) for e in (data.get("entries") or [])
               if isinstance(e, dict) and _s(e.get("key"))]
    entries.sort(key=lambda e: (int(e.get("collect_round") or 0),
                                float(e.get("created_at") or 0.0)))
    payload = {"schema": QUEUE_SCHEMA, "session_id": _s(session_id),
               "entries": entries}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _queue_read_or_raise(session_id, saves_dir=None) -> dict:
    data = _read_queue(session_id, saves_dir)
    if data.get("error"):
        raise RuntimeError(f"裁决队列读取失败：{data['error']}")
    return data


def read_queue(session_id, saves_dir=None) -> dict:
    """只读面（测试 / 报告）：返回 {entries, exists, error, path}。"""
    data = _read_queue(session_id, saves_dir)
    try:
        data["path"] = queue_path(session_id, saves_dir)
    except ValueError:
        data["path"] = ""
    return data


def queued_entries(session_id, status=None, saves_dir=None) -> list[dict]:
    """队列条目副本（可按 status 过滤）；无会话/坏档 → []（读面不抛）。"""
    if not _s(session_id):
        return []
    try:
        rows = _read_queue(session_id, saves_dir).get("entries") or []
    except ValueError:      # 非法会话标识
        return []
    rows = [dict(e) for e in rows if isinstance(e, dict)]
    if status is not None:
        rows = [e for e in rows if _s(e.get("status")) == _s(status)]
    return rows


def queued_dedupe_keys(session_id, saves_dir=None) -> set[str]:
    """队列里未应用的冲突键（entity|old|kind|new）——收集去重用。

    覆盖「apply 失败留队」的情形：同一冲突在队列里等待重试时，不重复请求，
    避免同一条冲突排两条、应用时双写。
    """
    out: set[str] = set()
    for row in queued_entries(session_id, saves_dir=saves_dir):
        key = _s(row.get("dedupe_key"))
        if key:
            out.add(key)
    return out


def _queue_put(session_id, entry: dict, saves_dir=None) -> None:
    """入队（幂等：同 key 覆盖；同 dedupe_key 也只留一条；坏档拒绝覆盖）。

    「同一 conflict 只应用一次」——
    dedupe_key（entity|old|kind|new）是冲突身份；即使收集轮不同导致 key
    （session|conflict|round）不同，同一冲突也只允许一条在队，避免排两条、
    应用时双写。
    """
    if not _s(session_id):
        raise ValueError("入队需要 session_id")
    data = _queue_read_or_raise(session_id, saves_dir)
    key = _s(entry.get("key"))
    if not key:
        raise ValueError("队列条目缺少 key")
    dedupe = _s(entry.get("dedupe_key"))
    data["entries"] = [
        e for e in data["entries"]
        if _s(e.get("key")) != key
        and not (dedupe and _s(e.get("dedupe_key")) == dedupe)]
    data["entries"].append(dict(entry, key=key))
    _write_queue(session_id, data, saves_dir)


def _queue_update(session_id, key, *, saves_dir=None, **fields) -> bool:
    """更新条目字段；条目不存在 → False（不新建）。"""
    if not _s(session_id) or not _s(key):
        return False
    data = _queue_read_or_raise(session_id, saves_dir)
    for entry in data["entries"]:
        if _s(entry.get("key")) == _s(key):
            entry.update(fields)
            _write_queue(session_id, data, saves_dir)
            return True
    return False


def _queue_remove(session_id, key, saves_dir=None) -> bool:
    """删条目（应用成功后）；条目本就不在 → False（幂等重放零写入）。"""
    if not _s(session_id) or not _s(key):
        return False
    data = _queue_read_or_raise(session_id, saves_dir)
    before = len(data["entries"])
    data["entries"] = [e for e in data["entries"]
                       if _s(e.get("key")) != _s(key)]
    if len(data["entries"]) == before:
        return False
    _write_queue(session_id, data, saves_dir)
    return True


def _queue_update_safe(session_id, key, trace, saves_dir=None, **fields) -> bool:
    """后台/应用面的队列更新：失败只 trace，不阻断本轮。"""
    if not _s(session_id) or not _s(key):
        return False
    try:
        return _queue_update(session_id, key, saves_dir=saves_dir,
                             updated_at=time.time(), **fields)
    except Exception as exc:      # noqa: BLE001 - 观测/持久面失败不影响主流程
        trace("warn", f"裁决队列更新失败（{type(exc).__name__}: {exc}）")
        return False


# ------------------------------------------------------------
# 冲突收集（三个只读来源 → 统一候选行）
# ------------------------------------------------------------
def _s(value) -> str:
    return str(value if value is not None else "").strip()


def _norm(value) -> str:
    """只抹平空白，用于「是不是同一个值」的客观比较（不改字）。"""
    return "".join(_s(value).split())


def _entry_active(row) -> bool:
    row = row if isinstance(row, dict) else {}
    try:
        valid_to = int(row.get("valid_to") or 0)
    except (TypeError, ValueError):
        valid_to = 0
    return valid_to == 0 and not _s(row.get("superseded_by"))


def _snapshot_entry(state, entity_id: str, entry_id: str) -> dict | None:
    """按 (entity_id, entry_id) 读条目快照；不存在/坏档 → None（不抛）。"""
    try:
        rows = _entity_model.list_entries(state, entity_id, active_only=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if isinstance(row, dict) and _s(row.get("entry_id")) == entry_id:
            return dict(row)
    return None


def _report_evidence(raw) -> list[dict]:
    """把上游报告里的 evidence 归一成 [{side,entry_id,content,quote,...}]（只读）。"""
    items = raw if isinstance(raw, (list, tuple)) else ([raw] if raw else [])
    out: list[dict] = []
    for item in items:
        if isinstance(item, dict):
            row = {k: item[k] for k in
                   ("side", "entry_id", "content", "quote", "text", "cause")
                   if item.get(k)}
            if row:
                out.append(row)
        else:
            text = _s(item)
            if text:
                out.append({"side": "report", "quote": text})
    return out


def candidates_from_fact_writeback(state, round_no: int) -> list[dict]:
    """fact_writeback 本轮 candidate_conflict 行 → 候选（只读报告）。"""
    rep = _fact_writeback.last_report(state)
    if not rep or int(rep.get("round") or 0) != int(round_no or 0):
        return []
    out: list[dict] = []
    for row in rep.get("conflicts") or []:
        if not isinstance(row, dict):
            continue
        out.append({
            "source": "fact_writeback", "round": int(round_no or 0),
            "entity_id": _s(row.get("entity_id")),
            "old_entry_id": _s(row.get("old_entry_id")),
            "new_entry_id": _s(row.get("new_entry_id")),
            "entry_kind": _s(row.get("entry_kind")),
            "new_content": _s(row.get("new_content")),
            "quote": _s(row.get("quote")),
            "claim_id": _s(row.get("claim_id")),
            "report_evidence": [],
            "confidence": row.get("confidence"),
        })
    return out


def candidates_from_relation(ctx, round_no: int) -> list[dict]:
    """fact_commit.apply_relations 本轮 conflict 提案 → 候选（只读 ctx 报告）。"""
    rep = getattr(ctx, "relation_commit_report", None) or {}
    if not isinstance(rep, dict):
        return []
    out: list[dict] = []
    for row in rep.get("conflicts") or []:
        if not isinstance(row, dict):
            continue
        r = int(row.get("round") or 0)
        if r and r != int(round_no or 0):
            continue
        out.append({
            "source": "fact_compare", "round": int(round_no or 0),
            "entity_id": _s(row.get("entity_id")),
            "old_entry_id": _s(row.get("old_entry_id")),
            "new_entry_id": _s(row.get("new_entry_id")),
            "entry_kind": _s(row.get("entry_kind")),
            "new_content": _s(row.get("new_content")),
            "quote": _s(row.get("quote")),
            "claim_id": _s(row.get("claim_id")),
            "report_evidence": _report_evidence(row.get("evidence")),
            "confidence": row.get("confidence"),
        })
    return out


def candidates_from_claim(state, round_no: int) -> list[dict]:
    """entity_claim 本轮 conflict 行 → 候选（每条旧条目一候选；只读报告）。

    只有 ``modality=asserted`` 的 claim 冲突
    可进人工裁决；reported/uncertain/negated/hypothetical 只留报告层。
    entity_claim 已只把 asserted 放进 ``report["conflicts"]``；这里再按
    字段过滤一次（旧报告/伪造行防御），非 asserted 行直接跳过、不产候选。
    """
    rep = _entity_claim.last_report(state)
    if not rep or int(rep.get("round") or 0) != int(round_no or 0):
        return []
    out: list[dict] = []
    for row in rep.get("conflicts") or []:
        if not isinstance(row, dict):
            continue
        modality = _s(row.get("modality")
                      or _entity_claim.MODALITY_ASSERTED).lower()
        if modality != _entity_claim.MODALITY_ASSERTED:
            continue
        eid = _s(row.get("entity_id") or row.get("subject_id"))
        attr = _s(row.get("attribute"))
        content = _s(row.get("value_text") or row.get("value"))
        quote = _s(row.get("quote"))
        kinds = _entity_claim.ATTR_ENTRY_KINDS.get(attr, ())
        kind = kinds[0] if kinds else ""
        ev = [{"side": "new", "content": _s(row.get("text")),
               "quote": quote, "cause": _s(row.get("cause_text"))}]
        for old in row.get("old_entries") or []:
            if not isinstance(old, dict):
                continue
            out.append({
                "source": "entity_claim", "round": int(round_no or 0),
                "entity_id": eid,
                "old_entry_id": _s(old.get("entry_id")),
                "new_entry_id": "",
                "entry_kind": _s(old.get("kind")) or kind,
                "new_content": content,
                "quote": quote,
                "claim_id": _s(row.get("claim_id")),
                "modality": modality,
                "report_evidence": list(ev),
                "confidence": row.get("confidence"),
            })
    return out


def _normalize_candidate(state, cand,
                         source_text: str = "") -> tuple[dict | None, str]:
    """候选 → 可执行候选（旧条目必须**当前 active**且同实体同 kind）。

    返回 (候选, "") 或 (None, 不请求原因)。只做客观校验，不判语义。
    `source_text` = 收集轮原文，随候选带到 AdjudicationRequest，
    下一轮 apply_result 写前核引句用。
    """
    cand = cand if isinstance(cand, dict) else {}
    eid = _s(cand.get("entity_id"))
    oid = _s(cand.get("old_entry_id"))
    if not eid:
        return None, "no_entity"
    if not oid:
        return None, "no_old_entry"
    new_content = _s(cand.get("new_content"))[:MAX_CONTENT]
    if not new_content:
        return None, "no_new_value"
    snap = _snapshot_entry(state, eid, oid)
    if not snap:
        return None, "old_missing"
    if not _entry_active(snap):
        return None, "old_inactive"
    snap = dict(snap, entity_id=eid)
    kind = _s(cand.get("entry_kind")) or _s(snap.get("kind"))
    if kind != _s(snap.get("kind")):
        return None, "kind_mismatch"
    if kind not in _entity_model.ENTRY_KINDS:
        return None, "bad_kind"
    old_content = _s(snap.get("content"))[:MAX_CONTENT]
    if _norm(old_content) == _norm(new_content):
        return None, "same_value"
    # 新条目的 quote/claim_id 可来自 new_entry 快照（旧报告
    # 行没带这两列时仍能透传；只读，不改条目）。
    new_id = _s(cand.get("new_entry_id"))
    new_snap = _snapshot_entry(state, eid, new_id) if new_id else None
    quote = _s(cand.get("quote")) or _s((new_snap or {}).get("quote"))
    claim_id = (_s(cand.get("claim_id"))
                or _s((new_snap or {}).get("claim_id")))
    evidence: list[dict] = [{
        "side": "old", "entry_id": oid, "content": old_content,
        "quote": _s(snap.get("quote")),
    }, {
        "side": "new", "entry_id": new_id,
        "content": new_content, "quote": quote,
    }]
    evidence.extend(_report_evidence(cand.get("report_evidence")))
    seen_ev: set[tuple] = set()
    dedup_ev: list[dict] = []
    for item in evidence:
        key_ev = (_s(item.get("side")), _s(item.get("entry_id")),
                  _norm(item.get("quote")), _norm(item.get("content")),
                  _norm(item.get("cause")))
        if key_ev in seen_ev:
            continue
        seen_ev.add(key_ev)
        dedup_ev.append(item)
        if len(dedup_ev) >= MAX_EVIDENCE:
            break
    key = f"{eid}|{oid}|{kind}|{_norm(new_content)}"
    raw_id = f"{cand.get('source')}|{cand.get('round')}|{key}|" \
             f"{new_id}"
    conflict_id = (f"{_s(cand.get('source')) or 'conflict'}_r"
                   f"{int(cand.get('round') or 0)}_"
                   f"{hashlib.sha1(raw_id.encode('utf-8')).hexdigest()[:12]}")
    return {
        **cand,
        "entity_id": eid, "old_entry_id": oid,
        "new_entry_id": new_id,
        "entry_kind": kind, "new_content": new_content,
        "quote": quote, "claim_id": claim_id,
        "source_text": _s(source_text),
        "old_entry": snap, "evidence": dedup_ev,
        "key": key, "conflict_id": conflict_id,
    }, ""


def collect_candidates(state, ctx, round_no: int) -> tuple[list[dict], list[dict]]:
    """本轮三个冲突源 → (已归一候选, 跳过行)；不写 state。

    源顺序固定：fact_writeback → fact_compare（ctx）→ entity_claim；
    同一 (实体,旧条目,kind,新值) 后出现者合并进第一条（sources 追加、
    evidence 合并），保证「去重」只看事实对、不看来源标签。
    """
    raw: list[dict] = []
    raw.extend(candidates_from_fact_writeback(state, round_no))
    raw.extend(candidates_from_relation(ctx, round_no))
    raw.extend(candidates_from_claim(state, round_no))
    # 收集轮原文随候选走（下一轮 apply 写前核新引句）。
    source_text = _s(getattr(ctx, "round_text", "") or "")
    out: list[dict] = []
    skipped: list[dict] = []
    by_key: dict[str, dict] = {}
    for cand in raw:
        norm, reason = _normalize_candidate(state, cand, source_text)
        if norm is None:
            skipped.append({"source": _s(cand.get("source")),
                            "old_entry_id": _s(cand.get("old_entry_id")),
                            "reason": reason})
            continue
        key = norm["key"]
        if key in by_key:
            first = by_key[key]
            src = _s(norm.get("source"))
            if src and src not in first["sources"]:
                first["sources"].append(src)
            for item in norm.get("evidence") or []:
                if item not in first["evidence"]:
                    first["evidence"].append(item)
            continue
        norm["sources"] = [_s(norm.get("source"))]
        by_key[key] = norm
        out.append(norm)
    return out, skipped


def dedupe_candidates(candidates, handled: set[str] | None = None,
                      queued: set[str] | None = None) -> tuple[list[dict], list[dict]]:
    """去掉「已处理 / 已在队列」的键；返回 (可请求, 跳过行)。

    handled 里的键来自 `handled_keys(state)`：同一冲突（同实体+旧条目+kind+
    新值）裁决过就不再请求，避免 keep_old 后每轮重复问同一个问题；
    queued 里的键来自独立队列：apply 失败留队的冲突在等待重试期间不重复请求
    （否则同一冲突会排两条，应用时双写）。
    """
    handled = set(handled or ())
    queued = set(queued or ())
    keep: list[dict] = []
    skipped: list[dict] = []
    seen: set[str] = set()
    for cand in candidates or []:
        if not isinstance(cand, dict):
            continue
        key = _s(cand.get("key"))
        if not key or key in seen:
            skipped.append({"source": _s(cand.get("source")),
                            "old_entry_id": _s(cand.get("old_entry_id")),
                            "reason": "duplicate"})
            continue
        seen.add(key)
        if key in handled:
            skipped.append({"source": _s(cand.get("source")),
                            "old_entry_id": _s(cand.get("old_entry_id")),
                            "reason": "already_handled"})
            continue
        if key in queued:
            skipped.append({"source": _s(cand.get("source")),
                            "old_entry_id": _s(cand.get("old_entry_id")),
                            "reason": "already_queued"})
            continue
        keep.append(cand)
    return keep, skipped


def build_request(candidate: dict) -> AdjudicationRequest:
    """归一候选 → AdjudicationRequest（只搬运字段，不做判断）。

    候选的 `claim_id` 放进 `new_claim`，apply_result 写 entry
    时透传；无则由 apply_result 用 conflict_id 溯源。
    候选携带的收集轮原文放进 `source_text`，写前核引句。
    """
    cand = candidate if isinstance(candidate, dict) else {}
    eid = _s(cand.get("entity_id"))
    old_entry = dict(cand.get("old_entry") or {})
    old_entry["entity_id"] = eid
    old_entry["entry_id"] = _s(cand.get("old_entry_id"))
    new_claim = {
        "entity_id": eid,
        "kind": _s(cand.get("entry_kind")),
        "content": _s(cand.get("new_content")),
        "quote": _s(cand.get("quote")),
        "source_type": DEFAULT_SOURCE_TYPE,
    }
    if cand.get("new_entry_id"):
        new_claim["new_entry_id"] = _s(cand.get("new_entry_id"))
    if cand.get("claim_id"):
        new_claim["claim_id"] = _s(cand.get("claim_id"))
    return AdjudicationRequest(
        conflict_id=_s(cand.get("conflict_id")) or "conflict",
        old_entry=old_entry, new_claim=new_claim,
        evidence=list(cand.get("evidence") or []),
        source_text=_s(cand.get("source_text")))


def _request_to_dict(request: AdjudicationRequest,
                     *, with_source_text: bool = True) -> dict:
    """请求 → 可落盘 dict；报告行可不带 source_text（避免逐轮存整段原文）。"""
    evidence = request.evidence
    if isinstance(evidence, (list, tuple)):
        evidence = [dict(x) if isinstance(x, dict) else x for x in evidence]
    data = {"conflict_id": request.conflict_id,
            "old_entry": dict(request.old_entry or {}),
            "new_claim": dict(request.new_claim or {}),
            "evidence": evidence}
    if with_source_text:
        data["source_text"] = str(request.source_text or "")
    return data


def _request_from_dict(data) -> AdjudicationRequest:
    data = data if isinstance(data, dict) else {}
    return AdjudicationRequest(
        conflict_id=_s(data.get("conflict_id")),
        old_entry=dict(data.get("old_entry") or {}),
        new_claim=dict(data.get("new_claim") or {}),
        evidence=data.get("evidence") or [],
        source_text=_s(data.get("source_text")))


# ------------------------------------------------------------
# 后台 LLM 裁决（只产 decision/reason/confidence；不写条目）
# ------------------------------------------------------------
ASK_SYSTEM = (
    "你是这个跑团故事的记录员。现在同一个实体的同一类事实出现两种说法，"
    "你只判断哪一种成立。\n"
    "规则：\n"
    "1. 只看给出的两条说法、原文引句和其它同类说法；没有依据不要猜。\n"
    "2. keep_old = 旧说法成立，新说法不采纳；\n"
    "   keep_new = 新说法成立，旧说法作废；\n"
    "   keep_both = 两种说法都成立、并存；\n"
    "   supersede = 旧说法应并进另一条已有说法（supersedes_id 填那条编号）。\n"
    "3. 证据不足或拿不准：decision=keep_old，confidence 给低分（0 到 1）。\n"
    '只输出 JSON：{"decision":"keep_old|keep_new|keep_both|supersede",'
    '"supersedes_id":"...","reason":"...","confidence":0.0}；不写别的、不要解释。'
)


def _entity_name(state, entity_id: str) -> str:
    try:
        ent = state.get_entity(entity_id) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return entity_id
    core = (ent.get("data") or {}).get("core") or {}
    return _s(core.get("name")) or entity_id


def _supersede_targets(state, request: AdjudicationRequest) -> list[dict]:
    """同实体同 kind 的其它 active 条目（只作 supersede 目标，不改）。"""
    try:
        eid, oid = _ids(request)
    except ValueError:
        return []
    kind = _s((request.new_claim or {}).get("kind"))
    try:
        rows = _entity_model.list_entries(state, eid, active_only=True)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out = []
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(row, dict):
            continue
        rid = _s(row.get("entry_id"))
        if not rid or rid == oid or _s(row.get("kind")) != kind:
            continue
        out.append({"entry_id": rid, "content": _s(row.get("content"))[:MAX_CONTENT]})
        if len(out) >= MAX_TARGETS:
            break
    return out


def _render_evidence(evidence) -> str:
    lines = []
    for item in evidence if isinstance(evidence, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        quote = _s(item.get("quote"))
        if quote:
            side = _s(item.get("side")) or "report"
            lines.append(f"- {side}：{quote[:200]}")
    return "\n".join(lines) if lines else "（无原文引句）"


def build_messages(state, request: AdjudicationRequest) -> list[dict]:
    """裁决请求消息（system + user）；纯函数，无副作用。"""
    eid, oid = _ids(request)
    name = _entity_name(state, eid)
    old = request.old_entry or {}
    claim = request.new_claim or {}
    targets = _supersede_targets(state, request)
    target_lines = "\n".join(
        f"- {t['entry_id']}：{t['content']}" for t in targets) or "（无）"
    user = (
        f"【实体】{name}\n"
        f"【事实类别】{_s(claim.get('kind'))}\n"
        f"【旧说法】编号 {oid}：{_s(old.get('content'))[:MAX_CONTENT]}\n"
        f"  引句：{_s(old.get('quote'))[:200] or '（无）'}\n"
        f"【新说法】{_s(claim.get('content'))[:MAX_CONTENT]}\n"
        f"  引句：{_s(claim.get('quote'))[:200] or '（无）'}\n"
        f"【其它同类说法（supersede 候选）】\n{target_lines}\n"
        f"【原文证据】\n{_render_evidence(request.evidence)}")
    return [{"role": "system", "content": ASK_SYSTEM},
            {"role": "user", "content": user}]


async def _stream_text(llm, messages) -> tuple[str, str]:
    """聚合一次非流式消费的裁决文本 → ``(raw, err)``；永不抛。

    **故障**（异常/超时）返回
    ``err="llm_failure:<类型>"``，与**不合规**（raw 空/JSON 坏，由调用方判）
    分开；不再用「"" + 下游统一 empty_response」掩盖故障类型。
    """
    raw = ""

    async def _run():
        nonlocal raw
        async for ev in llm.stream_chat(
                messages, None, temperature=ASK_TEMPERATURE,
                max_tokens=ASK_MAX_TOKENS, allow_empty=True):
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "delta":
                raw += str(ev.get("text") or "")
            elif ev.get("type") == "stream_reset":
                raw = ""

    try:
        await asyncio.wait_for(_run(), timeout=ASK_TIMEOUT)
    except asyncio.TimeoutError:
        return "", "llm_failure:TimeoutError"
    except Exception as e:      # noqa: BLE001 - 裁决失败按「本轮不执行」处理
        return "", f"llm_failure:{type(e).__name__}"
    return raw, ""


def parse_decision(raw) -> tuple[dict | None, str]:
    """LLM 原文 → ({decision,supersedes_id,reason,confidence}, "") 或 (None,error)。

    只解析结构，不判断内容；未知 decision 拒绝（不静默当 keep_old）。
    """
    obj = _extract_json(str(raw or ""))
    if not obj:
        return None, "json_not_found"
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return None, f"json_decode:{e}"
    if not isinstance(data, dict):
        return None, "not_object"
    decision = _s(data.get("decision")).lower()
    if decision not in DECISIONS:
        return None, f"bad_decision:{decision or '-'}"
    try:
        confidence = float(data.get("confidence"))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    return {
        "decision": decision,
        "supersedes_id": _s(data.get("supersedes_id")),
        "reason": _s(data.get("reason"))[:300],
        "confidence": confidence,
    }, ""


def result_from_parsed(state, request: AdjudicationRequest, parsed: dict) -> tuple[AdjudicationResult, bool, str]:
    """解析结果 → (AdjudicationResult, need_human, note)。

    · confidence < CONFIDENCE_FLOOR → keep_old + need_human（不采纳低置信判断）；
    · supersede 但目标不是本实体同 kind 的其它 active 条目 → keep_old + need_human；
    · 其余按 AI 的 decision 原样交给 apply_result（不预判内容）。
    """
    decision = _s(parsed.get("decision"))
    reason = _s(parsed.get("reason"))
    confidence = float(parsed.get("confidence") or 0.0)
    note = ""
    if confidence < CONFIDENCE_FLOOR:
        note = f"low_confidence:{confidence:.2f}"
        return AdjudicationResult(
            "keep_old", reason=f"need_human|{note}|{reason}"), True, note
    if decision == "supersede":
        sid = _s(parsed.get("supersedes_id"))
        valid = {t["entry_id"] for t in _supersede_targets(state, request)}
        if not sid or sid not in valid:
            note = "invalid_supersedes_id"
            return AdjudicationResult(
                "keep_old",
                reason=f"need_human|{note}|{reason}"), True, note
        return AdjudicationResult(decision, supersedes_id=sid,
                                  reason=reason), False, ""
    return AdjudicationResult(decision, reason=reason), False, ""


async def decide(llm, state, request: AdjudicationRequest) -> tuple[dict | None, str]:
    """一次裁决：无原文证据 → keep_old+need_human（不调 LLM）；否则调 LLM。

    返回 (parsed, "") 或 (None, error)。永不抛。
    """
    quotes = [x for x in (request.evidence or [])
              if isinstance(x, dict) and _s(x.get("quote"))]
    if not quotes:
        return {"decision": "keep_old", "supersedes_id": "",
                "reason": "need_human|no_evidence", "confidence": 0.0,
                "need_human": True, "note": "no_evidence"}, ""
    if llm is None:
        return None, "no_llm"
    call_llm = llm.fork() if hasattr(llm, "fork") else llm
    msgs = build_messages(state, request)
    err = "no_attempt"
    for attempt in range(ASK_ATTEMPTS):
        raw, lerr = await _stream_text(call_llm, msgs)
        if lerr:
            err = lerr              # 故障（异常/超时）≠ 不合规，保留类型
            break
        if not raw.strip():
            err = "empty_response"
            break                  # 空响应不重发
        parsed, err = parse_decision(raw)
        if not err:
            result, need_human, note = result_from_parsed(state, request, parsed)
            parsed.update({"need_human": need_human,
                           "note": note,
                           "result_decision": result.decision,
                           "result_reason": result.reason,
                           "result_supersedes_id": result.supersedes_id})
            return parsed, ""
        if attempt + 1 < ASK_ATTEMPTS:
            msgs = [dict(m) for m in msgs]
            msgs[-1]["content"] = str(msgs[-1]["content"]) + ASK_RETRY_NUDGE
    return None, err


# ------------------------------------------------------------
# 后台任务
# ------------------------------------------------------------
def _bus_trace(bus):
    """bus.trace 适配器：钩子内 2 参 (event, detail) / apply_result 3 参
    (module, event, detail) 都接；trace 面失败不影响执行。"""
    def _t(*args):
        try:
            if bus is None:
                return
            if len(args) >= 3:
                bus.trace(args[0], args[1], args[2])
            elif len(args) == 2:
                bus.trace(MODULE_NAME, args[0], args[1])
            elif len(args) == 1:
                bus.trace(MODULE_NAME, args[0], "")
        except Exception:      # noqa: BLE001 - 观测面失败不影响执行
            pass
    return _t


def _forget_task(state_id: int, task) -> None:
    if _LIVE.get(state_id) is task:
        _LIVE.pop(state_id, None)


async def _adjudicate_in_background(state, pending: dict, llm, trace) -> None:
    """后台：LLM 裁决 → **写独立队列**（ready/failed）+ state 只读镜像。

    队列是 apply 的唯一判据；镜像只给报告/观测（restore 覆盖镜像不影响 apply）。
    绝不 apply、绝不抛。
    """
    session_id = _s(pending.get("session_id"))
    queue_key = _s(pending.get("queue_key"))
    saves_dir = _s(pending.get("saves_dir")) or None
    try:
        request = _request_from_dict(pending.get("request"))
        parsed, err = await decide(llm, state, request)
        if parsed is None:
            _set_pending(state, dict(pending, status="failed", error=err))
            _queue_update_safe(session_id, queue_key, trace,
                               saves_dir=saves_dir,
                               status="failed", error=_s(err))
            trace("failed", f"round={pending.get('collect_round')} "
                            f"conflict={pending.get('conflict_id')} err={err}")
            return
        decision = _s(parsed.get("result_decision") or parsed.get("decision"))
        ready_fields = dict(
            status="ready",
            decision=decision,
            raw_decision=_s(parsed.get("decision")),
            supersedes_id=_s(parsed.get("result_supersedes_id")
                             or parsed.get("supersedes_id")),
            reason=_s(parsed.get("result_reason") or parsed.get("reason")),
            confidence=float(parsed.get("confidence") or 0.0),
            need_human=bool(parsed.get("need_human")),
            note=_s(parsed.get("note")))
        _set_pending(state, dict(pending, **ready_fields))
        _queue_update_safe(session_id, queue_key, trace, saves_dir=saves_dir,
                           **ready_fields)
        trace("decision",
              f"round={pending.get('collect_round')} "
              f"conflict={pending.get('conflict_id')} decision={decision} "
              f"confidence={float(parsed.get('confidence') or 0.0):.2f}"
              f"{' need_human' if parsed.get('need_human') else ''}")
        if parsed.get("need_human"):
            trace("need_human",
                  f"round={pending.get('collect_round')} "
                  f"conflict={pending.get('conflict_id')} "
                  f"note={_s(parsed.get('note'))}")
    except Exception as e:      # noqa: BLE001 - 后台任务失败只 trace
        err = f"{type(e).__name__}: {e}"
        try:
            _set_pending(state, dict(pending, status="failed", error=err))
        except Exception:       # noqa: BLE001 - 落报告失败不影响主流程
            pass
        _queue_update_safe(session_id, queue_key, trace,
                           saves_dir=saves_dir,
                           status="failed", error=err)
        trace("warn", f"round={pending.get('collect_round')} 后台裁决异常"
                      f"（{err}）")


async def wait_background(timeout: float = 5.0) -> list:
    """等当前所有后台裁决任务结束（测试/脚本用；生产不调用）。"""
    tasks = [t for t in list(_LIVE.values()) if not t.done()]
    if not tasks:
        return []
    try:
        return await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True), timeout=timeout)
    except asyncio.TimeoutError:
        return []


# ------------------------------------------------------------
# 阶段钩子 1：pre_inject（下一轮开轮、事实清单之前）应用 ready 结果
# ------------------------------------------------------------
def _clear_mirror(state, queue_key: str) -> None:
    """清 state pending 镜像（只清与当前条目对应的那条；镜像不是 apply 判据）。"""
    pend = read_pending(state)
    if not pend or _s(pend.get("queue_key")) == _s(queue_key):
        _set_pending(state, None)


def _apply_pending(state, round_no: int, trace, session_id=None,
                   saves_dir=None) -> dict | None:
    """从独立队列读 ready 结果 → `apply_result` → 应用后删；同步、幂等。

    · 唯一写入调用 = `apply_result`（不直连 entity_model.add_entry 等）；
    · 队列是 state 之外的独立文件，save/restore 覆盖 state 不影响它；
    · 幂等：成功后删条目 → 重复调用看不到条目、零写入；
    · running 且后台还在 → 本轮不应用（下轮再看）；
    · running 但任务丢失 / 跨轮过久 → 标 lost/expired 并从队列删（无结果可应用）；
    · apply 抛错 → 条目**留在队里**（attempts+1），下轮重试；连续
      MAX_APPLY_ATTEMPTS 次仍失败 → needs_human 留队、不再自动重试（不丢）；
    · 后台 LLM 失败（failed，无结果）→ 落报告 + 已处理键，删条目（与既有口径一致）。
    """
    sid = _s(session_id)
    if not sid:
        trace("warn", "无 session_id，无法定位独立裁决队列，本轮不应用")
        return None
    sdir = _s(saves_dir) or None      # 本实例档池根（缺省 → config.SAVES_DIR）
    try:
        data = _read_queue(sid, sdir)
    except ValueError as exc:
        trace("warn", f"裁决队列不可用（{exc}），本轮不应用")
        return None
    if data.get("error"):
        trace("warn", f"裁决队列读取失败（{data['error']}），本轮不应用")
        return None
    entries = list(data.get("entries") or [])
    if not entries:
        return None
    last = None
    # 本趟已应用的冲突身份（conflict_id / dedupe_key 任一相同即同冲突）
    applied_cids: set[str] = set()
    applied_dkeys: set[str] = set()
    for entry in entries:
        key = _s(entry.get("key"))
        if not key:
            continue
        conflict_id = _s(entry.get("conflict_id"))
        dedupe_key = _s(entry.get("dedupe_key"))
        collect_round = int(entry.get("collect_round") or 0)
        status = _s(entry.get("status"))
        attempts = int(entry.get("attempts") or 0)
        row = {"phase": "apply", "round": int(round_no or 0),
               "collect_round": collect_round, "conflict_id": conflict_id,
               "key": key, "status": status,
               "need_human": bool(entry.get("need_human"))}
        # 队列若因外部写/旧档残留出现
        # 同一冲突两条（conflict_id 或 dedupe_key 相同），本趟只应用第一条；
        # 后续重复条目删掉并留一行 duplicate，绝不二次写条目。
        _dup = ((conflict_id and conflict_id in applied_cids)
                or (dedupe_key and dedupe_key in applied_dkeys))
        if _dup:
            row.update({"status": "duplicate", "applied": False,
                        "decision": _s(entry.get("decision")),
                        "error": "同一冲突已在本趟应用，重复条目跳过"})
            try:
                _queue_remove(sid, key, sdir)
            except Exception as exc:      # noqa: BLE001 - 清理失败不阻断
                trace("warn", f"裁决队列清理失败（{type(exc).__name__}: {exc}）")
            _clear_mirror(state, key)
            _append_row(state, row)
            trace("duplicate", f"round={round_no} conflict={conflict_id} "
                               f"同一冲突已应用，跳过重复条目")
            last = row
            continue
        if status == "running":
            task = _LIVE.get(id(state))
            if task is not None and not task.done():
                trace("busy", f"round={round_no} conflict={conflict_id} "
                              f"后台未完成，本轮不应用")
                return last
            if collect_round and round_no - collect_round > STALE_ROUNDS:
                row.update({"status": "expired",
                            "error": f"队列条目跨 {round_no - collect_round} 轮"})
            else:
                row.update({"status": "lost", "error": "后台任务不在了"})
            try:
                _queue_remove(sid, key, sdir)
            except Exception as exc:      # noqa: BLE001 - 清理失败不阻断
                trace("warn", f"裁决队列清理失败（{type(exc).__name__}: {exc}）")
            _clear_mirror(state, key)
            _append_row(state, row)
            trace(row["status"], f"round={round_no} conflict={conflict_id} "
                                 f"error={row['error']}")
            last = row
            continue
        if status == "failed":
            row.update({"status": "failed", "error": _s(entry.get("error"))})
            try:
                _queue_remove(sid, key, sdir)
            except Exception as exc:      # noqa: BLE001 - 清理失败不阻断
                trace("warn", f"裁决队列清理失败（{type(exc).__name__}: {exc}）")
            _mark_handled(state, dedupe_key,
                          {"conflict_id": conflict_id, "round": round_no,
                           "status": "failed", "decisions": ""})
            _clear_mirror(state, key)
            _append_row(state, row)
            trace("failed", f"round={round_no} conflict={conflict_id} "
                            f"error={row['error']}")
            last = row
            continue
        if status == "needs_human":
            # apply 已连续失败，条目留队（不丢）等人工；不反复刷报告
            continue
        if status == "applying":
            # 上次进程在「登记 applying 后、删条目/落 error 前」中断：
            # 不能确定写面是否已提交 → 留队转人工，绝不重复执行。
            row.update({"status": "needs_human", "applied": False,
                        "decision": _s(entry.get("decision")),
                        "error": "上次应用中断（applying 未落定）"})
            _queue_update_safe(sid, key, trace, saves_dir=sdir,
                               status="needs_human",
                               error=row["error"],
                               last_round=int(round_no or 0))
            _append_row(state, row)
            trace("needs_human", f"round={round_no} conflict={conflict_id} "
                                 f"applying 未落定，留队等人工")
            last = row
            continue
        if status == "apply_error" and attempts >= MAX_APPLY_ATTEMPTS:
            row.update({"status": "needs_human", "applied": False,
                        "decision": _s(entry.get("decision")),
                        "attempts": attempts,
                        "error": _s(entry.get("error"))})
            _queue_update_safe(sid, key, trace, saves_dir=sdir,
                               status="needs_human")
            _append_row(state, row)
            trace("needs_human", f"round={round_no} conflict={conflict_id} "
                                 f"已失败 {attempts} 次，留队等人工")
            last = row
            continue
        if status not in ("ready", "apply_error"):
            row.update({"status": "dropped", "error": f"unknown_status:{status}"})
            try:
                _queue_remove(sid, key, sdir)
            except Exception as exc:      # noqa: BLE001 - 清理失败不阻断
                trace("warn", f"裁决队列清理失败（{type(exc).__name__}: {exc}）")
            _clear_mirror(state, key)
            _append_row(state, row)
            trace("warn", f"round={round_no} 未知队列状态 {status!r}，已丢弃")
            last = row
            continue
        # ready / apply_error(未超限) → 执行（唯一写入面）
        decision = _s(entry.get("decision"))
        attempts += 1
        try:
            result = AdjudicationResult(
                decision,
                supersedes_id=_s(entry.get("supersedes_id")),
                reason=_s(entry.get("reason")))
            request = _request_from_dict(entry.get("request"))
        except Exception as exc:      # noqa: BLE001 - 契约级失败：保留条目
            err = f"{type(exc).__name__}: {exc}"
            next_status = ("needs_human" if attempts >= MAX_APPLY_ATTEMPTS
                           else "apply_error")
            _queue_update_safe(sid, key, trace, saves_dir=sdir,
                               status=next_status,
                               attempts=attempts, error=err,
                               last_round=int(round_no or 0))
            row.update({"status": next_status, "decision": decision,
                        "attempts": attempts, "error": err})
            _append_row(state, row)
            trace(next_status, f"round={round_no} conflict={conflict_id} "
                               f"decision={decision} error={err}（条目保留）")
            last = row
            continue
        # 先登记 applying（中断留痕）；写失败不阻断执行（内存态仍继续）
        _queue_update_safe(sid, key, trace, saves_dir=sdir,
                           status="applying",
                           attempts=attempts, last_round=int(round_no or 0))
        try:
            out = apply_result(state, request, result, round_no=round_no,
                               trace=trace)
        except Exception as exc:      # noqa: BLE001 - 单条失败只影响该条
            err = f"{type(exc).__name__}: {exc}"
            next_status = ("needs_human" if attempts >= MAX_APPLY_ATTEMPTS
                           else "apply_error")
            _queue_update_safe(sid, key, trace, saves_dir=sdir,
                               status=next_status,
                               attempts=attempts, error=err,
                               last_round=int(round_no or 0))
            row.update({"status": next_status, "decision": decision,
                        "attempts": attempts, "error": err})
            _append_row(state, row)
            trace(next_status, f"round={round_no} conflict={conflict_id} "
                               f"decision={decision} error={err}"
                               f"（条目保留，不丢）")
            last = row
            continue
        # 成功：删条目（应用后删 = 幂等；重放看不到条目）
        if conflict_id:
            applied_cids.add(conflict_id)
        if dedupe_key:
            applied_dkeys.add(dedupe_key)
        try:
            _queue_remove(sid, key, sdir)
        except Exception as exc:      # noqa: BLE001 - 写面已提交，删条目失败只 trace
            trace("warn", f"round={round_no} conflict={conflict_id} 应用成功但"
                          f"队列删条目失败（{type(exc).__name__}: {exc}）")
        # 写面三校验结果落 apply 对账行（decision 用执行后口径：
        # quote 不 grounded 时已降级 keep_old；claim_id 供对账回溯）。
        applied_decision = _s(out.get("decision")) or decision
        row.update({"status": "applied", "decision": applied_decision,
                    "raw_decision": _s(out.get("raw_decision")) or decision,
                    "applied": bool(out.get("applied")),
                    "need_human": bool(out.get("need_human")),
                    "quote_grounded": out.get("quote_grounded"),
                    "duplicate_active": bool(out.get("duplicate_active")),
                    "claim_id": _s(out.get("claim_id")),
                    "entity_id": _s(out.get("entity_id")),
                    "old_entry_id": _s(out.get("old_entry_id")),
                    "new_entry_id": _s(out.get("new_entry_id")),
                    "supersedes_id": _s(out.get("supersedes_id")),
                    "reason": _s(out.get("reason")),
                    "confidence": float(entry.get("confidence") or 0.0)})
        _mark_handled(state, dedupe_key,
                      {"conflict_id": conflict_id, "round": round_no,
                       "status": "applied", "decision": applied_decision})
        _clear_mirror(state, key)
        _append_row(state, row)
        trace("applied", f"round={round_no} conflict={conflict_id} "
                         f"decision={applied_decision} "
                         f"applied={row['applied']} "
                         f"quote_grounded={row['quote_grounded']} "
                         f"dup_active={row['duplicate_active']} "
                         f"claim={row['claim_id']} "
                         f"old={row['old_entry_id']} new={row['new_entry_id']}")
        last = row
    return last


async def adjudication_apply_hook(ctx) -> None:
    """阶段钩子（pre_inject 0.5）：从独立队列应用上一轮后台裁决结果。

    开关关/无 session/无队列 → 一次判断直接返回（零读取、零写入、零 trace）。
    队列落点与 ctx.session_id 绑定；state 快照不参与判据（restore 不影响）。
    """
    if not enabled():
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    session_id = _s(getattr(ctx, "session_id", ""))
    saves_dir = _s(getattr(ctx, "saves_dir", "")) or None
    trace = _bus_trace(getattr(ctx, "bus", None))
    try:
        round_no = int(getattr(ctx, "round_no", 0) or 0)
        if round_no <= 0:
            round_no = _round_of(state, None)
        _apply_pending(state, round_no, trace, session_id=session_id,
                       saves_dir=saves_dir)
    except Exception as e:      # noqa: BLE001 - 应用旁路绝不阻断本轮
        trace("warn", f"裁决结果应用异常（{type(e).__name__}: {e}），本轮跳过")


# ------------------------------------------------------------
# 阶段钩子 2：pre_persist 2.65（本轮冲突收集 + 后台裁决调度）
# ------------------------------------------------------------
async def adjudication_hook(ctx) -> None:
    """阶段钩子（pre_persist 2.65）：收集本轮冲突 → 每轮≤1 → 后台裁决。

    触发门：开关开 ∧ 非 OOC 轮 ∧ state/round 可用。关态一次判断直接返回：
    零读取、零 LLM、零写入、零 trace（开关法）。后台任务不 await；失败只 trace。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False):
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)
    if round_no <= 0:
        return
    trace = _bus_trace(getattr(ctx, "bus", None))
    session_id = _s(getattr(ctx, "session_id", ""))
    saves_dir = _s(getattr(ctx, "saves_dir", "")) or None
    report = {"round": round_no, "phase": "collect",
              "max_per_round": max_per_round(), "status": "",
              "candidates": 0, "unique": 0, "skipped": [], "request": None,
              "conflict_id": "", "error": ""}
    try:
        budget = max_per_round()
        if budget <= 0:
            report["status"] = "budget0"
            trace("budget", f"round={round_no} 每轮上限 0，本轮不收集")
            _append_row(state, report)
            return
        # 独立队列：在途/就绪条目是收集闸门（state pending 镜像不参与判据）
        queue_error = ""
        queue_entries: list[dict] = []
        if not session_id:
            queue_error = "no_session_id"
        else:
            try:
                q = read_queue(session_id, saves_dir=saves_dir)
                queue_entries = q.get("entries") or []
                queue_error = _s(q.get("error"))
            except ValueError as exc:
                queue_error = str(exc)
        if queue_error:
            report["status"] = "queue_error"
            report["error"] = queue_error
            trace("warn", f"round={round_no} 裁决队列不可用（{queue_error}），"
                          f"本轮不收集")
            _append_row(state, report)
            return
        blocking = [e for e in queue_entries
                    if _s(e.get("status")) in ("running", "ready")]
        if blocking:
            blocking.sort(key=lambda e: int(e.get("collect_round") or 0))
            entry = blocking[0]
            pstat = _s(entry.get("status"))
            report["conflict_id"] = _s(entry.get("conflict_id"))
            task = _LIVE.get(id(state))
            if pstat == "running" and task is not None and not task.done():
                report["status"] = "busy"
                trace("busy", f"round={round_no} 上一条仍在后台裁决"
                              f"（conflict={report['conflict_id']}），本轮不收集")
                _append_row(state, report)
                return
            if pstat == "ready":
                report["status"] = "pending_ready"
                trace("busy", f"round={round_no} 上一条已就绪未应用"
                              f"（conflict={report['conflict_id']}），"
                              f"本轮不收集")
                _append_row(state, report)
                return
            # running 但任务不在了：留给 pre_inject 清理；本轮不收集。
            report["status"] = "pending_" + (pstat or "unknown")
            _append_row(state, report)
            return
        candidates, skipped = collect_candidates(state, ctx, round_no)
        unique, dedup_skipped = dedupe_candidates(
            candidates, handled_keys(state),
            queued_dedupe_keys(session_id, saves_dir=saves_dir))
        report["candidates"] = len(candidates)
        report["unique"] = len(unique)
        report["skipped"] = skipped + dedup_skipped
        if not unique:
            report["status"] = "no_conflict"
            _append_row(state, report)
            return
        candidate = unique[0]
        request = build_request(candidate)
        # 报告行不存整段收集轮原文（逐轮噪声）；队列条目存全量（apply 要用）。
        report["request"] = _request_to_dict(request, with_source_text=False)
        report["conflict_id"] = request.conflict_id
        report["status"] = "scheduled"
        report["sources"] = list(candidate.get("sources") or [])
        report["overflow"] = max(0, len(unique) - budget)
        llm = getattr(ctx, "llm", None)
        if llm is None:
            report["status"] = "no_llm"
            trace("skip_no_llm", f"round={round_no} 无 llm 实例，不裁决")
            _append_row(state, report)
            return
        pending_row = {
            "status": "running", "collect_round": round_no,
            "conflict_id": request.conflict_id, "key": candidate["key"],
            "queue_key": _queue_key(session_id, request.conflict_id, round_no),
            "session_id": session_id, "saves_dir": saves_dir or "",
            "request": _request_to_dict(request), "decision": "",
            "supersedes_id": "", "reason": "", "confidence": 0.0,
            "need_human": False, "error": "",
        }
        queue_entry = {
            "key": pending_row["queue_key"], "session_id": session_id,
            "saves_dir": saves_dir or "",
            "conflict_id": request.conflict_id, "collect_round": round_no,
            "dedupe_key": candidate["key"], "status": "running",
            "request": pending_row["request"], "decision": "",
            "raw_decision": "", "supersedes_id": "", "reason": "",
            "confidence": 0.0, "need_human": False, "note": "",
            "error": "", "attempts": 0,
            "created_at": time.time(), "updated_at": time.time(),
        }
        # 先落队列再派发：队列写失败则本轮不裁决（不派发没有持久落点的结果）
        try:
            _queue_put(session_id, queue_entry, saves_dir=saves_dir)
        except Exception as e:      # noqa: BLE001 - 旁路失败只 trace
            report["status"] = "queue_error"
            report["error"] = f"{type(e).__name__}: {e}"
            trace("warn", f"round={round_no} 裁决队列写入失败"
                          f"（{report['error']}），本轮不派发")
            _append_row(state, report)
            return
        _set_pending(state, pending_row)
        task = asyncio.create_task(
            _adjudicate_in_background(state, pending_row, llm, trace))
        _LIVE[id(state)] = task
        task.add_done_callback(
            lambda t, _sid=id(state): _forget_task(_sid, t))
        report["llm_scheduled"] = True
        try:
            ctx.llm_calls = int(getattr(ctx, "llm_calls", 0) or 0) + 1
        except Exception:      # noqa: BLE001 - 观测面失败不影响调度
            pass
        trace("request",
              f"round={round_no} conflict={request.conflict_id} "
              f"candidates={report['candidates']} unique={report['unique']} "
              f"old={candidate['old_entry_id']} kind={candidate['entry_kind']} "
              f"evidence_n={_evidence_n(request.evidence)} 后台裁决已派发")
    except Exception as e:      # noqa: BLE001 - 裁决旁路绝不阻断本轮
        report["status"] = "error"
        report["error"] = f"{type(e).__name__}: {e}"
        trace("warn", f"round={round_no} 裁决收集异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")
    try:
        _append_row(state, report)
    except Exception as e:      # noqa: BLE001 - 报告落盘失败不影响已派发任务
        trace("warn", f"round={round_no} 裁决报告落盘失败"
                      f"（{type(e).__name__}: {e}）")
