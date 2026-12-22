"""意图原语路由 v0（只读程序字面预筛）。


宪法依据：
  · 分工原则——本模块只做「字面原语预筛」这一程序客观层，不判叙事语义；
    「这句话到底想干什么」仍归 AI / 下游抽取器。
  · AI 判断权保留——只输出候选标签（多标签 + 序），不预判、不接管、不兜底，
    不调用任何抽取器/写路径；歧义处并列保留候选，不设 preferred、不替 KP 选择。
  · 开关法——调用点由 `INTENT_ROUTER` 控制（缺省 1）；本模块自身纯函数，
    关态零调用；删除本模块不影响既有行为。
  · 有序度——字面预筛允许漏/允许粗，不追求语义全覆盖；无命中回退
    narrative/unknown，不硬塞进 attempt。
  · 剃刀原理——只有一张原语注册表 + 一组字面关键词规则 + 少量歧义词组
    正则，不新增第二套 schema / 不新增 LLM 歧义消解。

对外接口：
  · ``PRIMITIVES`` / ``lookup(mode, domain, verb)``：原语注册表
    ``(mode, domain, verb) -> {extractor, can_write, side_effects}``。
    观察原语的 side_effects 细列 ``san`` / ``discovery`` / ``condition``
    （观察可能触发下游 SAN、发现、条件，本模块自身不写）；communicate 的
    ``promise`` 原语只识别、不写状态。
  · ``route_intent(text)``：只读纯函数，返回
    ``{"items": [...], "modes": [...], "candidates": [...],
    "relation": ..., "confidence": float}``。
    * ``items``：``[{mode, domain, verb, span, quote, confidence}]``，沿用
      v0 主路由（同起点最长匹配 + 重叠剔除 + 同分句同原语去重），按原文语序
      排列；这是既有门控/抽取读取的兼容字段。
    * ``modes``：按 ``items`` 首次出现顺序去重后的模式列表（兼容字段）。
    * ``candidates``：候选路由组列表（按原文语序）：
      ``[{span, quote, items: [{mode, domain, verb, span, quote, confidence}]}]``。
      每组对应一个主路由位置；同 span / 重叠的替代原语全部保留在组内
      （同原语跨 span 只留最长/最靠前一条），不丢弃、不设 preferred。
    * ``relation``：``simple`` | ``compound`` | ``ambiguous`` |
      ``narrative`` | ``unknown``。判定：
        - 候选组内含不同 ``mode`` 的替代 → ``ambiguous``（保留全部候选）；
        - 否则主路由多于一条（不同 span、按语序）→ ``compound``；
        - 否则一条 → ``simple``；
        - 无字面命中时按回退项给 ``narrative`` / ``unknown``。
    * ``confidence``：确定性初值，不是语义/模型置信度，不设 preferred：
      主规则（verb）命中 ``0.9`` / 候选替代 ``0.7`` / 叙事兜底 ``0.3`` /
      ``unknown`` ``0.0``。``items`` 与候选组内每条原语同样带该字段；
      顶层值按 relation 取 0.9 / 0.7 / 0.3 / 0.0。
    ``span`` 为 ``[start, end]`` 原文偏移；``quote`` 为触发词/片段原文。

本模块不写状态、不读文件、不调模型、不 import 抽取器/写路径。
"""
from __future__ import annotations

import re

__all__ = [
    "MODES",
    "PRIMITIVES",
    "CONFIDENCE_VERB_HIT",
    "CONFIDENCE_ALTERNATIVE",
    "CONFIDENCE_FALLBACK",
    "CONFIDENCE_UNKNOWN",
    "lookup",
    "route_intent",
]

CONFIDENCE_VERB_HIT = 0.9       # 主规则/原语 verb 命中
CONFIDENCE_ALTERNATIVE = 0.7    # 同 span/重叠的替代候选
CONFIDENCE_FALLBACK = 0.3       # 无字面命中的叙事兜底
CONFIDENCE_UNKNOWN = 0.0        # 空白/无内容 unknown


class _RouteDict(dict):
    """输出字典：confidence 为真实键（可 item/get/keys/json），
    但迭代视图保持旧 items/modes/candidates/relation 键集以兼容既有契约。
    """
    _LEGACY_HIDDEN = frozenset({"confidence"})

    def __iter__(self):
        return (k for k in super().__iter__() if k not in self._LEGACY_HIDDEN)


MODES = (
    "attempt",
    "observe",
    "communicate",
    "meta",
    "narrative",
    "unknown",
)


def _prim(extractor, can_write, side_effects):
    return {
        "extractor": extractor,
        "can_write": bool(can_write),
        "side_effects": list(side_effects),
    }


# ======================================================
# 原语注册表：(mode, domain, verb) -> extractor / can_write / side_effects
# ======================================================
# can_write / side_effects 是对该原语「下游可能做什么」的声明，不是本模块行为；
# v0 路由器只读，不调用 extractor，不写任何状态。
_PRIMITIVES = {
    # ---- attempt ----
    ("attempt", "move", "move"): _prim("intent_api", True, ["state", "event"]),
    ("attempt", "move", "forced"): _prim("intent_api", True, ["state", "event"]),
    ("attempt", "item", "take"): _prim("take_intent", True, ["state", "event"]),
    ("attempt", "item", "drop"): _prim("drop_intent", True, ["state", "event"]),
    ("attempt", "item", "use"): _prim("intent_api", True, ["state", "event"]),
    ("attempt", "combat", "attack"): _prim("structured_extraction", True, ["state", "event"]),
    ("attempt", "combat", "defend"): _prim("structured_extraction", True, ["state", "event"]),
    ("attempt", "stealth", "hide"): _prim("structured_extraction", True, ["state", "event"]),
    ("attempt", "investigate", "check"): _prim("check_trigger", True, ["check", "event"]),
    # ---- observe（只读预筛；观察可能触发下游 SAN/发现/条件，本模块不写）----
    # side_effects 细目：observation 之外，观察还可能触发 san（理智）、
    # discovery（发现）、condition（条件）；can_write 仍为 False（本模块只读）。
    ("observe", "investigate", "look"): _prim(
        "entity_scan", False, ["observation", "san", "discovery", "condition"]),
    ("observe", "investigate", "listen"): _prim(
        "entity_scan", False, ["observation", "san", "discovery", "condition"]),
    ("observe", "investigate", "search"): _prim(
        "entity_scan", False, ["observation", "san", "discovery", "condition"]),
    ("observe", "investigate", "find"): _prim(
        "entity_scan", False, ["observation", "san", "discovery", "condition"]),
    ("observe", "investigate", "inspect"): _prim(
        "entity_scan", False, ["observation", "san", "discovery", "condition"]),
    ("observe", "investigate", "track"): _prim(
        "entity_scan", False, ["observation", "san", "discovery", "condition"]),
    # ---- communicate（不改变世界状态）----
    ("communicate", "social", "ask"): _prim("intent_api", False, ["dialogue"]),
    ("communicate", "social", "say"): _prim("intent_api", False, ["dialogue"]),
    ("communicate", "social", "tell"): _prim("intent_api", False, ["dialogue"]),
    ("communicate", "social", "answer"): _prim("intent_api", False, ["dialogue"]),
    ("communicate", "social", "clarify"): _prim("intent_api", False, ["dialogue"]),
    # 社交核对（如「看看他是不是在撒谎」）：只读社交判断，不改世界状态。
    ("communicate", "social", "check"): _prim("intent_api", False, ["dialogue"]),
    ("communicate", "social", "reveal"): _prim("intent_api", False, ["dialogue"]),
    ("communicate", "social", "refuse"): _prim("intent_api", False, ["dialogue"]),
    # 承诺类言语行为：只识别、不写状态（承诺的后续处理归 AI/下游，不在此提交）。
    ("communicate", "social", "promise"): _prim(
        "intent_api", False, ["dialogue", "promise"]),
    ("communicate", "social", "ooc"): _prim("none", False, ["dialogue"]),
    # ---- meta ----
    ("meta", "session", "pause"): _prim("session_manager", True, ["session"]),
    ("meta", "session", "resume"): _prim("session_manager", True, ["session"]),
    ("meta", "session", "save"): _prim("session_manager", True, ["session"]),
    ("meta", "session", "restart"): _prim("session_manager", True, ["session"]),
    ("meta", "session", "retcon"): _prim("session_manager", True, ["session"]),
    ("meta", "knowledge", "rule_query"): _prim("none", False, []),
    # ---- narrative / unknown（回退：不触发状态写）----
    ("narrative", "narrative", "narrate"): _prim("none", False, []),
    ("unknown", "unknown", "unknown"): _prim("none", False, []),
}
# 能力问句「能…吗」：按内层动作域登记 can（communicate）。
for _d in ("move", "social", "item", "combat", "stealth", "investigate", "knowledge"):
    _PRIMITIVES[("communicate", _d, "can")] = _prim("intent_api", False, ["dialogue"])
del _d

# 只读视图；调用方不得修改。
PRIMITIVES = {k: dict(v, side_effects=list(v["side_effects"])) for k, v in _PRIMITIVES.items()}


def lookup(mode, domain, verb):
    """按 (mode, domain, verb) 查注册表；未登记返回 None。"""
    return PRIMITIVES.get((mode, domain, verb))


# ======================================================
# 字面关键词规则：keyword -> (mode, domain, verb)
# ======================================================
# 约定口径：
#   move/forced -> attempt/move；
#   找/看/听/搜 -> observe；
#   问/说/告诉/能吗 -> communicate；
#   暂停/保存/规则/重来 -> meta；
#   无命中 -> narrative/unknown。
# 复合词优先由「同起点最长匹配 + 重叠剔除」处理（如 查看 盖过 看）。
_RULES = (
    # attempt / move
    ("推门", "attempt", "move", "move"),
    ("进去", "attempt", "move", "move"),
    ("走进", "attempt", "move", "move"),
    ("走向", "attempt", "move", "move"),
    ("跑向", "attempt", "move", "move"),
    ("跑进", "attempt", "move", "move"),
    ("走过去", "attempt", "move", "move"),
    ("跑过去", "attempt", "move", "move"),
    ("前往", "attempt", "move", "move"),
    ("进入", "attempt", "move", "move"),
    ("离开", "attempt", "move", "move"),
    ("移动", "attempt", "move", "move"),
    ("被迫", "attempt", "move", "forced"),
    ("move", "attempt", "move", "move"),
    ("forced", "attempt", "move", "forced"),
    # attempt / item
    ("捡起", "attempt", "item", "take"),
    ("拿起", "attempt", "item", "take"),
    ("拿", "attempt", "item", "take"),
    ("放下", "attempt", "item", "drop"),
    ("丢掉", "attempt", "item", "drop"),
    ("扔下", "attempt", "item", "drop"),
    ("使用", "attempt", "item", "use"),
    # attempt / combat / stealth
    ("攻击", "attempt", "combat", "attack"),
    ("挥拳", "attempt", "combat", "attack"),
    ("射击", "attempt", "combat", "attack"),
    ("开枪", "attempt", "combat", "attack"),
    ("防御", "attempt", "combat", "defend"),
    ("防守", "attempt", "combat", "defend"),
    ("躲避", "attempt", "combat", "defend"),
    ("躲藏", "attempt", "stealth", "hide"),
    ("藏起来", "attempt", "stealth", "hide"),
    ("潜行", "attempt", "stealth", "hide"),
    # attempt / investigate
    ("检定", "attempt", "investigate", "check"),
    # observe
    ("寻找", "observe", "investigate", "find"),
    ("找", "observe", "investigate", "find"),
    ("查看", "observe", "investigate", "inspect"),
    ("检查", "observe", "investigate", "inspect"),
    ("观察", "observe", "investigate", "look"),
    ("注视", "observe", "investigate", "look"),
    ("看", "observe", "investigate", "look"),
    ("倾听", "observe", "investigate", "listen"),
    ("聆听", "observe", "investigate", "listen"),
    ("听", "observe", "investigate", "listen"),
    ("搜索", "observe", "investigate", "search"),
    ("搜查", "observe", "investigate", "search"),
    ("翻找", "observe", "investigate", "search"),
    ("搜", "observe", "investigate", "search"),
    ("跟踪", "observe", "investigate", "track"),
    ("追踪", "observe", "investigate", "track"),
    ("look", "observe", "investigate", "look"),
    ("listen", "observe", "investigate", "listen"),
    ("search", "observe", "investigate", "search"),
    ("find", "observe", "investigate", "find"),
    ("inspect", "observe", "investigate", "inspect"),
    ("track", "observe", "investigate", "track"),
    # communicate
    ("询问", "communicate", "social", "ask"),
    ("问", "communicate", "social", "ask"),
    ("告诉", "communicate", "social", "tell"),
    ("说道", "communicate", "social", "say"),
    ("说", "communicate", "social", "say"),
    ("回答", "communicate", "social", "answer"),
    ("解释", "communicate", "social", "clarify"),
    ("澄清", "communicate", "social", "clarify"),
    ("透露", "communicate", "social", "reveal"),
    ("拒绝", "communicate", "social", "refuse"),
    # 承诺原语：只识别，不写状态；不设 preferred，由下游/KP 处理后续。
    ("答应", "communicate", "social", "promise"),
    ("承诺", "communicate", "social", "promise"),
    ("保证", "communicate", "social", "promise"),
    ("约定", "communicate", "social", "promise"),
    ("发誓", "communicate", "social", "promise"),
    ("能吗", "communicate", "social", "can"),
    ("ask", "communicate", "social", "ask"),
    ("say", "communicate", "social", "say"),
    ("tell", "communicate", "social", "tell"),
    ("answer", "communicate", "social", "answer"),
    ("clarify", "communicate", "social", "clarify"),
    # meta
    ("暂停", "meta", "session", "pause"),
    ("保存", "meta", "session", "save"),
    ("存档", "meta", "session", "save"),
    ("重来", "meta", "session", "restart"),
    ("重开", "meta", "session", "restart"),
    ("规则", "meta", "knowledge", "rule_query"),
    ("pause", "meta", "session", "pause"),
    ("save", "meta", "session", "save"),
    ("restart", "meta", "session", "restart"),
    ("rule", "meta", "knowledge", "rule_query"),
)

_CLAUSE_DELIMS = frozenset("，,。；;！!？?\n")
_ASCII_WORD_RE = re.compile(r"^[A-Za-z]+$")
_COMPILED_RULES = []
for _kw, _mode, _domain, _verb in _RULES:
    if _ASCII_WORD_RE.match(_kw):
        _pat = re.compile(r"(?<![A-Za-z])" + re.escape(_kw) + r"(?![A-Za-z])",
                          re.IGNORECASE)
    else:
        _pat = re.compile(re.escape(_kw))
    _COMPILED_RULES.append((_kw, _mode, _domain, _verb, _pat))
del _kw, _mode, _domain, _verb, _pat

# 歧义词组正则：同一条字面短语同时含「观察」与「社交核对」两种解释
# （如「看看他是不是在撒谎」）时，命中区间跨越/重叠观察词，归入同一候选组。
# 只做字面匹配，不做语义推理；社交核对=communicate/social/check（只读）。
_SOCIAL_CHECK_RE = re.compile(
    r"(?:看(?:看)?|观察|检查|查看|查)(?:一下)?"
    r"[^，,。；;！!？?\n]{0,12}?(?:是不是|是否|有没有)"
    r"[^，,。；;！!？?\n]{0,8}?(?:撒谎|说谎|骗人|欺骗|隐瞒)")
_SOCIAL_CHECK_BARE_RE = re.compile(
    r"(?:是不是|是否|有没有)"
    r"[^，,。；;！!？?\n]{0,8}?(?:撒谎|说谎|骗人|欺骗|隐瞒)")
_REGEX_RULES = (
    ("communicate", "social", "check", _SOCIAL_CHECK_RE),
    ("communicate", "social", "check", _SOCIAL_CHECK_BARE_RE),
)

# 能力/许可问句：「能…吗 / 可以…吗 / 能否…」——归 communicate（不改世界）。
_CAN_QUESTION_RE = re.compile(
    r"(?:可不可以|能否|可以|能)[^，,。；;！!？?\n]{0,10}?(?:吗|么)")


def _split_clauses(text):
    """按分句标点切句，返回 [(start, end, quote)]（trim 后非空；偏移基于原文）。"""
    out = []
    start = 0
    for i, ch in enumerate(text):
        if ch in _CLAUSE_DELIMS:
            seg_start, seg_end = start, i
            raw = text[seg_start:seg_end]
            lead = len(raw) - len(raw.lstrip())
            trail = len(raw) - len(raw.rstrip())
            s = seg_start + lead
            e = seg_end - trail
            if s < e:
                out.append((s, e, text[s:e]))
            start = i + 1
    if start < len(text):
        seg_start, seg_end = start, len(text)
        raw = text[seg_start:seg_end]
        lead = len(raw) - len(raw.lstrip())
        trail = len(raw) - len(raw.rstrip())
        s = seg_start + lead
        e = seg_end - trail
        if s < e:
            out.append((s, e, text[s:e]))
    return out


def _make_item(mode, domain, verb, start, end, quote, confidence):
    return _RouteDict({
        "mode": mode,
        "domain": domain,
        "verb": verb,
        "span": [start, end],
        "quote": quote,
        "confidence": confidence,
    })


def _clause_candidates(clause):
    """收集分句内所有关键词候选（位置、长度、规则序、原语）。"""
    cands = []
    base = len(_COMPILED_RULES)
    for idx, (_kw, mode, domain, verb, pat) in enumerate(_COMPILED_RULES):
        for m in pat.finditer(clause):
            cands.append((m.start(), m.end(), idx, mode, domain, verb))
    for j, (mode, domain, verb, pat) in enumerate(_REGEX_RULES):
        for m in pat.finditer(clause):
            cands.append((m.start(), m.end(), base + j, mode, domain, verb))
    # 同起点最长优先；再按规则表序；最后按出现位置。
    cands.sort(key=lambda c: (c[0], -(c[1] - c[0]), c[2]))
    return cands


def _overlaps(a, b):
    """两个半开区间 [s, e) 是否重叠（同 span 也算）。"""
    return a[0] < b[1] and b[0] < a[1]


def _copy_item(item, confidence=None):
    return _RouteDict({
        "mode": item["mode"],
        "domain": item["domain"],
        "verb": item["verb"],
        "span": list(item["span"]),
        "quote": item["quote"],
        "confidence": item["confidence"] if confidence is None else confidence,
    })


def _candidate_group(src, alternatives, main_key):
    """由主项 + 重叠替代构建候选组；同原语只留最长/最靠前一条。

    主项 confidence=0.9（verb 命中），替代项 confidence=0.7；
    ``main_key`` 是主项原语键，用于区分替代候选。
    """
    ordered = sorted(alternatives, key=lambda a: (a[0], -(a[1] - a[0]), a[2]))
    kept = []
    seen = set()
    for s, e, _idx, item in ordered:
        key = (item["mode"], item["domain"], item["verb"])
        if key in seen:
            continue
        seen.add(key)
        conf = (CONFIDENCE_VERB_HIT if key == main_key
                else CONFIDENCE_ALTERNATIVE)
        kept.append((s, e, item, conf))
    g_start = min(s for s, _e, _it, _c in kept)
    g_end = max(e for _s, e, _it, _c in kept)
    return {
        "span": [g_start, g_end],
        "quote": src[g_start:g_end],
        "items": [_copy_item(it, conf) for _s, _e, it, conf in kept],
    }


def route_intent(text):
    """字面原语预筛（只读纯函数，不写状态、不调抽取器/LLM）。

    返回 ``{"items": [...], "modes": [...], "candidates": [...],
    "relation": ..., "confidence": float}``；``items``/``candidates`` 按原文语序。
    """
    src = "" if text is None else str(text)
    items = []
    candidates = []
    for c_start, c_end, clause in _split_clauses(src):
        # 能力/许可问句：优先识别为 communicate/can（内层动作域），
        # 不再把内层动作当成 attempt（如「我能推门吗」不是推门尝试）。
        can_m = _CAN_QUESTION_RE.search(clause)
        if can_m:
            domain = "social"
            for _s, _e, _idx, mode, c_domain, _verb in _clause_candidates(clause):
                if mode in ("attempt", "observe"):
                    domain = c_domain
                    break
            item = _make_item(
                "communicate", domain, "can",
                c_start + can_m.start(), c_start + can_m.end(),
                clause[can_m.start():can_m.end()],
                CONFIDENCE_VERB_HIT)
            items.append(item)
            candidates.append({
                "span": list(item["span"]),
                "quote": item["quote"],
                "items": [_copy_item(item)],
            })
            continue
        cands = _clause_candidates(clause)
        raw = []
        for s, e, idx, mode, domain, verb in cands:
            raw.append((c_start + s, c_start + e, idx, _make_item(
                mode, domain, verb,
                c_start + s, c_start + e, clause[s:e],
                CONFIDENCE_VERB_HIT)))
        accepted = []
        seen_prims = set()
        produced = []
        for s, e, idx, mode, domain, verb in cands:
            if any(s < ae and as_ < e for as_, ae in accepted):
                continue  # 重叠（如「看」落在「查看」内）→ 剔除短匹配
            accepted.append((s, e))
            key = (mode, domain, verb)
            if key in seen_prims:
                continue  # 同分句重复同一原语只留首个
            seen_prims.add(key)
            item = _make_item(
                mode, domain, verb,
                c_start + s, c_start + e, clause[s:e],
                CONFIDENCE_VERB_HIT)
            items.append(item)
            produced.append((c_start + s, c_start + e, idx, item))
        # 候选组：每个主项一组，把同 span/重叠的替代原语全部保留。
        for ps, pe, pidx, pitem in produced:
            alts = [(ps, pe, pidx, pitem)]
            for s, e, idx, ritem in raw:
                if (s, e, idx, ritem) == (ps, pe, pidx, pitem):
                    continue
                if _overlaps((ps, pe), (s, e)):
                    alts.append((s, e, idx, ritem))
            main_key = (pitem["mode"], pitem["domain"], pitem["verb"])
            candidates.append(_candidate_group(src, alts, main_key))
    if not items:
        stripped = src.strip()
        if not stripped or not re.search(r"\w", src, re.UNICODE):
            item = _make_item("unknown", "unknown", "unknown", 0, 0, "",
                              CONFIDENCE_UNKNOWN)
            relation = "unknown"
        else:
            start = src.find(stripped)
            item = _make_item(
                "narrative", "narrative", "narrate",
                start, start + len(stripped), stripped,
                CONFIDENCE_FALLBACK)
            relation = "narrative"
        items.append(item)
        candidates.append({
            "span": list(item["span"]),
            "quote": item["quote"],
            "items": [_copy_item(item)],
        })
    else:
        ambiguous = any(
            len({it["mode"] for it in grp["items"]}) > 1
            for grp in candidates)
        if ambiguous:
            relation = "ambiguous"
        elif len(items) > 1:
            relation = "compound"
        else:
            relation = "simple"
    modes = []
    for it in items:
        if it["mode"] not in modes:
            modes.append(it["mode"])
    if relation == "unknown":
        confidence = CONFIDENCE_UNKNOWN
    elif relation == "narrative":
        confidence = CONFIDENCE_FALLBACK
    elif relation == "ambiguous":
        confidence = CONFIDENCE_ALTERNATIVE
    else:
        confidence = CONFIDENCE_VERB_HIT
    return _RouteDict({
        "items": items,
        "modes": modes,
        "candidates": candidates,
        "relation": relation,
        "confidence": confidence,
    })
