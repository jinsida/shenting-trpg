# -*- coding: utf-8 -*-
"""A1 接口 AI 骨架：KP 草稿 → 事件（只检测，不写状态、不裁文本、不产叙事）。

定位
----
``inspect()`` 只回答一件事：这段草稿里有没有「该由程序接手」的显式标记。
它不判断剧情、不判断语义正确、不调用模型、不读 StateStore / history。

- 只检测 ``outcome_claim`` / ``check_request`` / ``handoff_ok``；
- 拿不准 → 不产事件，不猜；
- 输出只含可 JSON 序列化的基础类型。

设计依据（宪法）
----------------
· 分工原则：程序管客观是否（词面命中、标记存在），AI 管叙事应该；
· AI 判断权保留：只标记「这里有一个结果声明」，不裁断行为本身是否成功；
· 剃刀原理：不建状态、不建缓存、不接生产；纯函数、纯标准库；
· 开关法：生产路径不 import 本模块时，引擎行为逐字不变；
· 有序度：空草稿 / 非文本输入按「没有事件」处理，不抛异常。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


# 结果词表：长词优先，避免「大失败」被「失败」拆走、「检定失败」被「失败」拆走。
_OUTCOME_TERMS: tuple[tuple[str, str], ...] = (
    ("大成功", "great_success"),
    ("大失败", "great_failure"),
    ("检定通过", "check_pass"),
    ("检定失败", "check_fail"),
    ("成功了", "success"),
    ("没通过", "not_passed"),
    ("没过", "not_passed"),
    ("失败", "failure"),
)
_OUTCOME_RE = re.compile("|".join(re.escape(term) for term, _ in _OUTCOME_TERMS))
_OUTCOME_MAP = dict(_OUTCOME_TERMS)

# 交棒标记：契约口径 `//骰子给你`；全/半角双斜线，斜线与四字之间允许空白。
# 不识别裸 `骰子给你`（契约 A1 只认 OOC 标记；裸标记兼容属生产截断层）。
_MARKER_RE = re.compile(r"[/／]{2}\s*骰子给你")

# 句子边界：结果词是否处于假设句，按整句判断（条件可跨逗号）。
_SENTENCE_END_RE = re.compile(r"[。！？!?；;\n\r]+")
# 分句边界：猜测词 / 否定前缀只看结果词所在分句，避免误伤后面的真实声明。
_CLAUSE_SEP_RE = re.compile(r"[，,、：:—\n\r]")

# 条件句标记：出现于整句任意位置 → 整句不产 outcome_claim。
_CONDITIONAL_MARKERS = ("如果", "要是", "假如", "假设", "倘若", "若是", "万一")
# 猜测 / 尝试 / 反事实标记：只作用于结果词之前的分句前缀。
_SPECULATIVE_MARKERS = (
    "可能", "也许", "或许", "大概", "说不定", "估计", "应该",
    "试着", "尝试", "差点", "险些", "几乎",
    "未必", "不见得", "是否", "会不会", "能不能", "有没有",
)
# 否定前缀：「没有大成功」「并未失败」不是结果声明。
_NEGATED_PREFIX_RE = re.compile(
    r"(?:没有|没能|未能|并未|并非|不是|不算|谈不上|毫无|不会|不曾|从未|不再|没|未)\s*$"
)


@dataclass(frozen=True)
class InterfaceEvent:
    """接口 AI 的单个检测事件（可 JSON 序列化）。

    ``payload`` 形状跟契约 §2 对齐：
    - outcome_claim: ``{"claimed": "success", "text": "你成功了",
      "source_span": [start, end]}``
    - check_request / handoff_ok: ``{"marker": "//骰子给你", "text": "...",
      "source_span": [start, end]}``

    ``source_span`` 与 ``payload["source_span"]`` 同值：前者是事件的一等字段
    （约定要求），后者保持契约示例的载荷形状。区间为半开 ``[start, end)``。
    """

    type: str
    payload: dict = field(default_factory=dict)
    confidence: float = 1.0
    source_span: list[int] | None = None

    def to_dict(self) -> dict:
        """转成只含基础类型的 dict；``json.dumps`` 可直接序列化。"""
        return {
            "type": self.type,
            "payload": dict(self.payload),
            "confidence": float(self.confidence),
            "source_span": (list(self.source_span)
                            if self.source_span is not None else None),
        }


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """按句末标点切句，返回半开区间列表（不含标点本身）。"""
    spans: list[tuple[int, int]] = []
    start = 0
    for match in _SENTENCE_END_RE.finditer(text):
        if match.start() > start:
            spans.append((start, match.start()))
        start = match.end()
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def _clause_start(sentence: str, rel: int) -> int:
    """结果词在句内的分句起点（相对下标）。"""
    start = 0
    for match in _CLAUSE_SEP_RE.finditer(sentence, 0, rel):
        start = match.end()
    return start


def _outcome_events(draft: str) -> list[InterfaceEvent]:
    """扫描显式结果词；假设句 / 问句 / 否定句 / 猜测句不产事件。"""
    events: list[InterfaceEvent] = []
    for sent_start, sent_end in _sentence_spans(draft):
        sentence = draft[sent_start:sent_end]
        # 条件句：整句（可跨逗号）都不算声明。
        if any(marker in sentence for marker in _CONDITIONAL_MARKERS):
            continue
        # 问句不是断言：「你成功了吗？」不产事件。
        if sent_end < len(draft) and draft[sent_end] in "？?":
            continue
        for match in _OUTCOME_RE.finditer(sentence):
            rel_start = match.start()
            rel_end = match.end()
            clause_start = _clause_start(sentence, rel_start)
            prefix = sentence[clause_start:rel_start]
            # 猜测 / 尝试 / 反事实：只看结果词之前，避免误伤「成功了，可能是运气」。
            if any(marker in prefix for marker in _SPECULATIVE_MARKERS):
                continue
            if _NEGATED_PREFIX_RE.search(prefix):
                continue
            span = [sent_start + rel_start, sent_start + rel_end]
            claimed = _OUTCOME_MAP[match.group(0)]
            events.append(InterfaceEvent(
                type="outcome_claim",
                payload={
                    "claimed": claimed,
                    "text": match.group(0),
                    "source_span": list(span),
                },
                confidence=1.0,
                source_span=span,
            ))
    return events


def _marker_events(draft: str, has_outcome: bool) -> list[InterfaceEvent]:
    """交棒标记 → check_request；无结果声明时再产 handoff_ok。"""
    match = _MARKER_RE.search(draft)
    if match is None:
        return []
    span = [match.start(), match.end()]
    marker = match.group(0)
    base = {
        "marker": marker,
        "text": marker,
        "source_span": list(span),
    }
    events = [InterfaceEvent(
        type="check_request",
        payload=dict(base),
        confidence=1.0,
        source_span=span,
    )]
    if not has_outcome:
        events.append(InterfaceEvent(
            type="handoff_ok",
            payload=dict(base),
            confidence=1.0,
            source_span=span,
        ))
    return events


def inspect(
    draft,
    pending_check=None,
    last_check_result=None,
    state_digest=None,
) -> list[InterfaceEvent]:
    """检测一段 KP 草稿，返回事件列表（无事件 = 空列表）。

    参数
    ----
    draft:
        KP 草稿全文。``str`` 以外的值按空草稿处理，不抛异常。
    pending_check / last_check_result / state_digest:
        A1 契约保留入参，本层不消费、不修改；留给 A2+ 的接账扩展。

    红线
    ----
    不写 StateStore、不裁文本、不读 history、不产叙事、不调用模型。
    """
    if not isinstance(draft, str) or not draft:
        return []
    outcomes = _outcome_events(draft)
    return outcomes + _marker_events(draft, has_outcome=bool(outcomes))
