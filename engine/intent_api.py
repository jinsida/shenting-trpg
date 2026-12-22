# -*- coding: utf-8 -*-
"""A4.2 L1 输入意图解析（2026-12-12）
====================================

把玩家输入解析成 ``intent / action / query / source_span / confidence``。
本模块只做**形式判定**：命中了哪条确定性规则，就报哪一类意图；
拿不准 → ``clarify``，不猜、不补、不调模型。

契约
----

```json
{"intent": "query | action | ooc | meta | clarify",
 "action": {"verb": "", "target": ""},
 "query": {"kind": "person|item|place|event|clue|self|unknown", "ref": ""},
 "source_span": [0, 0], "confidence": 0.0}
```

规则顺序（约定 §一.1，固定不滑动）
----------------------------------
1. 去首尾空白后以 ``//`` 开头（且不是单独 ``//``）→ ``ooc``；
2. 含「规则 / 系统 / 提示词 / 你是不是AI」→ ``meta``；
3. 含疑问形式（谁 / 是什么 / 在哪 / 有什么 / 带了什么 / 多少 …）→ ``query``；
4. 含动作动词（打开 / 推 / 拉 / 搜查 / 查看 / 听 / 拿 / 放 / 走 / 跑 /
   问 / 攻击 / 使用 / 进入 / 离开 …）→ ``action``，目标取动词之后；
5. 都不匹配 → ``clarify``。

先命中先返回：``//`` 里的 meta 仍是 OOC；「系统在哪」仍是 meta；
「打开门后有什么」仍是 query。这是约定给定的优先级，不是语义优选。

``source_span`` 是**证据所在的半开区间** ``[start, end)``：
- 非 clarify：整条输入去首尾空白后的区间（``text[span[0]:span[1]]``
  等于 ``text.strip()``）；
- clarify：``[0, 0]``，没有证据。

``confidence`` 只表「规则命中的确定度」，不是语义置信度：
显式标记（ooc / meta）``1.0``；词表命中（query / action）``0.9``；
clarify ``0.0``。

宪法依据
--------
· 分工原则：程序只判「有没有某个形式」，不判「玩家到底想干什么」；
  语义兜底留给 AI，本层不预判。
· AI 判断权保留：歧义 → ``clarify``，引擎不替 AI 选一个解释。
· 盲 AI 原则：不注册工具、不注入上下文、不向 AI 输出系统词。
· 剃刀原理：纯函数、词表 + 正则、无缓存、无状态、无模型调用。
· 开关法：生产路径不 import 本模块时，引擎行为逐字不变；
  删除本文件即完全退场。
· 有序度：空输入 / 非文本 / 坏输入按 ``clarify`` 处理，不抛异常。

边界
----
· 不写状态、不判成败、不产叙事、不读 StateStore / history；
· 不接 game_loop / KP / 工具 / 提示词；仅标准库（``re``）；
· ``action`` 是「提案」不是事实，前置条件由程序后续校验；
· ``query`` 只给 kind / ref，不访问 QueryAPI（连接由调用方决定）。
"""
from __future__ import annotations

import re

# ============================================================
# 输出骨架
# ============================================================
_INTENT_OOC = "ooc"
_INTENT_META = "meta"
_INTENT_QUERY = "query"
_INTENT_ACTION = "action"
_INTENT_CLARIFY = "clarify"

_QUERY_KIND_UNKNOWN = "unknown"
_PERSON = "person"
_ITEM = "item"
_PLACE = "place"
_EVENT = "event"
_CLUE = "clue"
_SELF = "self"


def _result(
    intent: str,
    *,
    action_verb: str = "",
    action_target: str = "",
    query_kind: str = _QUERY_KIND_UNKNOWN,
    query_ref: str = "",
    source_span: list[int] | None = None,
    confidence: float = 0.0,
) -> dict:
    """构造一份全新的结果 dict（不共享可变对象）。"""
    return {
        "intent": intent,
        "action": {"verb": action_verb, "target": action_target},
        "query": {"kind": query_kind, "ref": query_ref},
        "source_span": list(source_span) if source_span is not None else [0, 0],
        "confidence": float(confidence),
    }


def _span_of(text: str) -> list[int]:
    """整条输入去首尾空白后的半开区间。"""
    return [len(text) - len(text.lstrip()), len(text.rstrip())]


# ============================================================
# meta：规则 / 系统 / 提示词 / AI 身份
# ============================================================
_META_TERM_RE = re.compile(r"规则|系统|提示词")
# 覆盖「你是不是AI」「你是AI吗」「AI是什么」；英文 AI 要求非字母边界，
# 避免误伤普通英文单词。
_META_AI_RE = re.compile(
    r"你是(?:不是)?\s*(?:ai|人工智能)|(?<![a-z])(?:ai|人工智能)(?![a-z])",
    re.IGNORECASE,
)


# ============================================================
# query：疑问形式 → kind / ref
# ============================================================
# 句首礼貌/请求前缀：只为取 ref，不影响意图判定。
_LEAD_RE = re.compile(
    r"^(?:"
    r"能不能告诉我|可以告诉我|请告诉我|帮我查一下|帮我看看|"
    r"我想问一下|我想问问|我想问|想问一下|想问|问一下|"
    r"我想知道|你知道|告诉我|查一下|看一下|请问|看看"
    r")\s*[，,：:、]?\s*"
)

# kind 的确定性判据（顺序即优先级）：
#   自身状态 → 线索 → 事件 → 人物 → 地点 → 物品 → unknown。
_QUESTION_CUE_RE = re.compile(r"什么|啥|哪|谁|多少|有没有|是否|吗|嘛|呢|[?？]")
_CLUE_WORD_RE = re.compile(r"线索|证据|日志|记号|笔记(?!本)|文件|档案")
_SELF_STATE_RE = re.compile(
    r"(?:我|自己)(?:现在|目前)?(?:还|又)?(?:有|剩|剩下)?"
    r"(?:多少|几)(?:点)?(?:生命|血量|血|hp|san|理智|魔力|mp)"
    r"|(?:我|自己)(?:的)?"
    r"(?:状态|生命|血量|血|hp|san|理智|魔力|mp|技能|属性|物品|装备|名字|姓名|年龄)"
    r"|我是谁",
    re.IGNORECASE,
)
_EVENT_RE = re.compile(r"发生了?什么|出了?什么事|怎么回事|为什么|怎么会|什么事")
_PERSON_WHO_RE = re.compile(
    r"([^，。！？；\s]{1,16}?)(?:到底|究竟)?(?:是|为)(?:谁|何人)"
)
_PERSON_THERE_RE = re.compile(
    r"([^，。！？；\s]{1,16}?)(?:有|来了|站着|坐着|是)?(?:谁|何人)"
)
_PERSON_ASK_RE = re.compile(
    r"谁(?:在|是|会|能|知道|有|拿|看|听|说|做|要|想|去|来|给|把|将)?"
    r"\s*([^，。！？；\s]{0,16})"
)
_PERSON_KIND_RE = re.compile(
    r"([^，。！？；\s]{0,16}?)(?:是|为)?(?:什么|哪)(?:人|人物|角色|位)"
)
_PLACE_RE = re.compile(
    r"([^，。！？；\s]{0,16}?)(?:在|到|去)(?:哪|哪里|哪儿)"
)
_PLACE_KIND_RE = re.compile(
    r"([^，。！？；\s]{0,16}?)(?:什么|哪个|哪)(?:地方|地点|位置)"
)
_ITEM_RE = re.compile(
    r"([^，。！？；\s]{0,12}?)(?:"
    r"有什么东西|有什么物品|有什么|有哪些|有哪样|带了|带着|拿着|拿了|物品|东西"
    r")"
)
_GENERIC_Q_RE = re.compile(
    r"([^，。！？；\s]{0,16}?)(?:到底|究竟)?"
    r"(?:是|叫|为)?(?:什么|啥|多少|怎么|如何)"
)
_DELIMS = "，,。.！!？?；;：:、\n\r"
_REF_STRIP = " \t　，,。.！!？?；;：:、\"'“”‘’（）()[]【】"


def _clean_ref(value: str) -> str:
    """把抽出的 ref 去掉标点、句末语气词和残留助词。"""
    if not isinstance(value, str):
        return ""
    s = value.strip().strip(_REF_STRIP)
    s = re.sub(r"^(?:了|着|过)+", "", s)
    s = re.sub(r"^(?:一下|一眼|一遍|一圈|一会儿)", "", s)
    s = re.sub(r"(?:呢|吗|啊|呀|吧|嘛)+$", "", s)
    s = re.sub(r"(?:有|还|剩)+$", "", s)
    return s.strip().strip(_REF_STRIP)


def _query_kind_ref(text: str) -> tuple[str, str] | None:
    """按固定优先级判定 query kind；不是 query → ``None``。"""
    body = _LEAD_RE.sub("", text).strip()
    if not body:
        body = text

    if _SELF_STATE_RE.search(body):
        return _SELF, "我"

    clue = _CLUE_WORD_RE.search(body)
    if clue is not None and _QUESTION_CUE_RE.search(body):
        return _CLUE, _clean_query_ref(clue.group(0))

    event = _EVENT_RE.search(body)
    if event is not None:
        return _EVENT, _clean_query_ref(body[:event.start()])

    person = _PERSON_WHO_RE.search(body)
    if person is not None:
        return _PERSON, _clean_query_ref(person.group(1))

    person = _PERSON_THERE_RE.search(body)
    if person is not None:
        return _PERSON, _clean_query_ref(person.group(1))

    person = _PERSON_KIND_RE.search(body)
    if person is not None:
        return _PERSON, _clean_query_ref(person.group(1))

    person = _PERSON_ASK_RE.search(body)
    if person is not None:
        return _PERSON, _clean_query_ref(person.group(1))

    place = _PLACE_RE.search(body)
    if place is not None:
        return _PLACE, _clean_query_ref(place.group(1))

    place = _PLACE_KIND_RE.search(body)
    if place is not None:
        return _PLACE, _clean_query_ref(place.group(1))

    item = _ITEM_RE.search(body)
    if item is not None:
        raw = item.group(0)
        ref = _clean_query_ref(item.group(1))
        if ref in ("这个", "那个", "这", "那") and raw.endswith(("东西", "物品")):
            ref = ref + raw[-2:]
        elif not ref:
            ref = "物品" if "物品" in raw else ("东西" if "东西" in raw else "")
        return _ITEM, ref

    generic = _GENERIC_Q_RE.search(body)
    if generic is not None:
        ref = _clean_query_ref(generic.group(1))
        if not ref:
            ref = _clean_query_ref(body[:generic.start()])
        return _QUERY_KIND_UNKNOWN, ref

    if "?" in body or "？" in body:
        return _QUERY_KIND_UNKNOWN, _clean_query_ref(re.split(r"[?？]", body, 1)[0])
    if body.endswith(("吗", "嘛")):
        return _QUERY_KIND_UNKNOWN, _clean_query_ref(body[:-1])
    return None


# ============================================================
# action：动作动词 → 动词 / 目标
# ============================================================
# 词表宁可保守：没命中 → clarify，不靠猜补。
_VERBS: tuple[str, ...] = (
    # 多字动词（优先于同起始的单字动词）
    "看了看", "听了听", "闻了闻", "摸了摸", "翻了翻", "想了想",
    "走过去", "跑过去", "走上前", "站起来", "坐下来", "爬起来",
    "躲起来", "藏起来", "拿出来", "放回去", "递过去",
    "打开", "推开", "拉开", "拉上", "关上", "敲开", "撬开", "撞开",
    "踢开", "翻开", "翻找", "搜查", "搜索", "寻找", "找到", "查看",
    "观察", "检查", "聆听", "倾听", "询问", "问道", "喊道", "叫道",
    "进入", "离开", "攻击", "使用", "拿住", "拿起", "拿走", "放下",
    "放回", "掏出", "递给", "交给", "抓住", "抱住", "爬上", "跳下",
    "躲在", "藏起", "看看", "听听", "闻闻", "摸摸", "试试",
    "走进", "走出", "跑进", "跑出", "穿过", "跪下", "起身", "醒来",
    "敲门", "开门", "关门", "喝下", "吃下", "戴上", "脱下", "捡起",
    "捡到", "扔出", "扔下", "射击", "开车", "骑车", "上楼", "下楼",
    "回头", "转身", "靠近", "后退", "前进", "跟随", "跟踪", "保护",
    "扶起", "按住", "握住", "背起", "打听", "问候", "看守", "看病",
    "走向", "跑向", "冲向", "走到", "跑到", "回到", "来到",
    "放进", "扔进", "塞进", "装进", "拿出", "取出", "躲到", "藏到",
    # 单字动词
    "推", "拉", "听", "看", "拿", "放", "走", "跑", "问", "打",
    "抓", "踢", "砍", "扔", "爬", "跳", "躲", "藏", "追", "逃",
    "喝", "吃", "闻", "摸", "翻", "搜", "撬", "搬", "举", "递",
    "交", "坐", "站", "醒", "敲", "喊", "叫", "找", "查", "买",
    "卖", "借", "还", "抱", "背", "扛", "抬", "踹", "咬", "挥",
    "甩", "塞", "掏", "戴", "脱", "穿", "擦", "扫", "切", "倒",
)
# 长词优先：同一位置「打开」不会被「打」抢先。
_VERBS_SORTED: tuple[str, ...] = tuple(sorted(set(_VERBS), key=lambda v: (-len(v), v)))

# 单字动词后接这些字时不是动作（「问题」「看来」「走廊」「放心」「打算」…）。
_BLOCKED_NEXT: dict[str, tuple[str, ...]] = {
    "问": ("题",),
    "看": ("法", "来", "起", "台"),
    "听": ("说", "起"),
    "走": ("廊", "势"),
    "放": ("心",),
    "打": ("算",),
    "翻": ("译",),
    "背": ("景", "包"),
    "倒": ("影",),
}

# 动词后、目标前的助词 / 动量词。
_TARGET_LEAD_RE = re.compile(
    r"^(?:(?:了|着|过)|(?:一下|一眼|一遍|一圈|一会儿|一次|一声|一脚|一把))+"
)


def _verb_blocked(text: str, index: int, verb: str) -> bool:
    """单字动词的常见非动作接续过滤。"""
    if len(verb) != 1:
        return False
    nxt = text[index + 1] if index + 1 < len(text) else ""
    return nxt in _BLOCKED_NEXT.get(verb, ())


def _clean_query_ref(value: str) -> str:
    """query ref 的收尾：去掉「我 + 动作动词」这类前缀。

    只为 surface ref 可读，不改变 kind；例如「我查看门后有什么」的 ref
    从「我查看门后」收成「门后」，「打开门后有什么」收成「门后」。
    """
    s = _clean_ref(value)
    if not s:
        return ""
    for pronoun in ("我", "你", "他", "她", "它"):
        if not s.startswith(pronoun):
            continue
        rest = s[len(pronoun):].strip()
        for verb in _VERBS_SORTED:
            if not rest.startswith(verb) or _verb_blocked(rest, 0, verb):
                continue
            after = _TARGET_LEAD_RE.sub("", rest[len(verb):]).strip()
            if after:
                return _clean_ref(after)
            break
        break
    for verb in _VERBS_SORTED:
        if not s.startswith(verb) or _verb_blocked(s, 0, verb):
            continue
        after = _TARGET_LEAD_RE.sub("", s[len(verb):]).strip()
        if len(after) >= 2:
            return _clean_ref(after)
        break
    return s


def _cut_target(value: str) -> str:
    """目标在第一个分句/句末标点处截断；再在下一个动作动词前截断。"""
    s = value
    for index, char in enumerate(s):
        if char in _DELIMS:
            s = s[:index]
            break
    for index in range(1, len(s)):
        for verb in _VERBS_SORTED:
            if s.startswith(verb, index) and not _verb_blocked(s, index, verb):
                return s[:index].strip().strip(_REF_STRIP)
    return s.strip().strip(_REF_STRIP)


def _target_from_ba(prefix: str) -> str:
    """把字句 / 将字句：目标在动词前（「把门打开」→ 门）。"""
    match = re.search(r"[把將将]\s*([^，。！？；\s]{1,16})$", prefix)
    return _clean_ref(match.group(1)) if match is not None else ""


def _action_verb_target(text: str) -> tuple[str, str] | None:
    """扫最早出现的动作动词；返回 (verb, target)。"""
    for index in range(len(text)):
        for verb in _VERBS_SORTED:
            if not text.startswith(verb, index):
                continue
            if _verb_blocked(text, index, verb):
                continue
            rest = text[index + len(verb):].lstrip(" \t　")
            target = _TARGET_LEAD_RE.sub("", rest)
            target = _cut_target(target)
            if not target:
                target = _target_from_ba(text[:index])
            return verb, target
    return None


# ============================================================
# 公开入口
# ============================================================
def parse_intent(text: str) -> dict:
    """解析一条玩家输入，返回可 JSON 序列化的意图 dict。

    纯函数：不写状态、不读 StateStore / history、不调用模型、不产叙事。
    ``text`` 之外的类型或空输入 → ``clarify``，不抛异常。
    """
    if not isinstance(text, str):
        return _result(_INTENT_CLARIFY)

    stripped = text.strip()
    if not stripped:
        return _result(_INTENT_CLARIFY)

    span = _span_of(text)

    # 1. OOC：与 game_loop._is_ooc_input 同口径——单独 "//" 不是合法 OOC。
    if stripped != "//" and stripped.startswith("//"):
        return _result(_INTENT_OOC, source_span=span, confidence=1.0)

    # 2. meta：显式提到规则 / 系统 / 提示词 / AI 身份。
    if _META_TERM_RE.search(stripped) or _META_AI_RE.search(stripped):
        return _result(_INTENT_META, source_span=span, confidence=1.0)

    # 3. query：疑问形式。
    query = _query_kind_ref(stripped)
    if query is not None:
        kind, ref = query
        return _result(
            _INTENT_QUERY,
            query_kind=kind,
            query_ref=ref,
            source_span=span,
            confidence=0.9,
        )

    # 4. action：动作动词。
    action = _action_verb_target(stripped)
    if action is not None:
        verb, target = action
        return _result(
            _INTENT_ACTION,
            action_verb=verb,
            action_target=target,
            source_span=span,
            confidence=0.9,
        )

    # 5. 不猜。
    return _result(_INTENT_CLARIFY)
