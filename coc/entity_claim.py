# -*- coding: utf-8 -*-
"""EntityClaim 实体主张抽取（只产报告）
=====================================================

定位
----
在实体扫描之后（pre_persist 2.1），从 **KP 终稿** 抽「实体 + 属性 + 值 +
证据」的 claim，为条目写入/冲突检测提供 claim 级基础读数。**本模块只产报告**：
不写条目、不建实体、不改坐标/正文/条目，唯一写入面是自有报告类型
``state.typed_data.entity_claim``（last/rounds，保留 20 轮）。

一次 LLM
--------
一次 LLM 调用：只发一次 ``stream_chat``，JSON 不通过不重发、
不重试循环；失败只落报告、不阻断本轮（有序度）。

输入
----
``draft``（KP 终稿，唯一事实来源）+ 实体索引（``entity_coref.build_entity_index``）
+ ``entity_coref`` 最近一轮报告的 mentions/entity_id（本轮指认，若有）+ 当前
active 条目（``entity_model.list_entries(active_only=True)``）。**玩家输入不进
提示词、不参与抽取**——「玩家输入只作意图，不作事实来源」由结构保证。

输出
----
``{"claims":[{subject_id, entity_text, attribute, value_text, value_entity_id,
text, occurrence, quote, cause_text, confidence, modality}]}``；属性枚举
``possession / location / relation / status``，模态枚举
``asserted / reported / uncertain / negated / hypothetical``（缺省
``asserted``）。``subject_id`` 必须是 pc/npc/item；``location`` 的
``value_entity_id`` 必须解析到 place，``possession`` 必须解析到 item，
``relation`` 给对象实体；``status`` 只给 ``value_text``。**旧键
``entity_id / value`` 只做读取兼容与向下游的别名**，输出语义同
``subject_id / value_text``。``text`` + ``occurrence``（第几次出现，1 起）
由程序定位 span，**AI 不给字符下标**；定位不到丢弃（见下）。

模态分流
--------
只有 ``asserted`` 是事实层：可 ``supported/new/conflict``、可物化
（``claim_to_entry``）、可进裁决（``adjudication``）；报告仍放在
``report["claims"]``（既有下游只读这个列表，行为逐字不变）。
``reported / uncertain / negated / hypothetical`` 是报告层：只落在
``report["report_claims"]``，``class`` 记模态本身（不再判
supported/new/conflict），**不进** ``report["conflicts"]``、不物化、不裁决、
不覆盖地点/条目等事实面。AI 没给 ``modality`` → ``asserted``；AI 给了
``asserted`` 但证据正文/引句里有传闻词（听说/据说/…）→ 程序降级为
``reported``，有不确定词（好像/似乎/也许/可能/记不清/…）→ ``uncertain``
（``modality_source="hedge"``，防 AI 漏标把传闻送进事实层）。

程序校验
--------
· ``attribute`` 必须在枚举内（含中文别名的字面归一）；``value_text`` 非空；
  ``text`` 非空且能按 occurrence 定位（第 n 次找不到时退回首现，记 relocated；
  原文根本没有 → 丢弃）；``quote`` 必须非空且是原文逐字子串（否则丢弃）；
· ``subject_id`` 必须存在于「coref 本轮指认 ∪ 实体表」且类型是 pc/npc/item；
  AI 给的 id 不存在 → **不抢救**，claim 落 ``unsupported``；id 为空时按
  ``entity_text`` 与实体表规范名/别名做**字面精确**解析（唯一 → 采用；
  多候选 → 不猜，``unsupported``）；
· ``value_entity_id`` 优先；为空时按 ``value_text`` 精确解析；编号不存在 /
  类型不符（location 非 place、possession 非 item）/ 描述句 value → 落
  ``unsupported``（只报告，不猜、不补）；
· 分类 ``supported / new / conflict / unsupported`` **只报告、不修**：
  - ``supported``：同实体同属性有 active 条目，且条目内容含 claim 的值实体
    规范名/别名或 value_text；
  - ``conflict``：**只在单值属性**（location；subject=item 的 possession）
    有 active 条目但值与条目对不上（真候选冲突）；relation/status 多值/无
    独立 kind，不拿其他条目互比制造假冲突；
  - ``new``：同实体同属性没有可对齐的 active 条目；
  - ``unsupported``：subject 落不到 pc/npc/item，或 location/possession/
    relation 的值解析不到对应实体（含描述句 value）——只留“真无实体”。
  「值是否字面出现在 text/quote 里」只记 ``value_grounded`` 旗标，不改变分类。

不写库
------
全文件零 ``create_entity`` / ``add_entry`` / ``update_entity`` /
``set_placement`` 调用；``run_claim(save=False)`` 连报告也不写。报告面之外，
``entities / entity_entry / placement / clock / tags / events`` 一字不动。

接线（pre_persist 2.1）
------------------------
经 ``coc/default_services.build_stage_hooks()`` 装配
``("pre_persist", entity_claim_hook, 2.1)``，在 Entity/Coref 1.3 / 候选归属 1.4 /
实体扫描 2.0 之后、LocationAuthority 2.15 之前（本轮新登记的
place/item 先落实体表，claim 才解析得到；同一轮 coref 的
mentions 仍可读）。开关
``config.ENTITY_CLAIM_ENABLED`` 缺省 **0**；关态钩子首行返回：零 LLM、零状态
写入、零 trace（开关法：可禁用验证）。两阶段提案：提案作用域内按需创建 hook
builder（``gateway.begin_hook_proposal(module="entity_claim", hook="pre_persist")``），
``bind_builder`` 执行，报告 rounds/last 读写只经 builder，有 ops 才追加
``system_record`` 并 ``finish_hook_proposal`` 收口；无 builder / 开关 0 走旧直接
路径（``TOOL_TWO_PHASE_ENABLED`` 缺省 0）。

宪法依据
--------
· 分工原则：程序管客观是否——枚举、非空、span/quote 是否落在原文、entity_id
  是否存在、值与条目内容是否字面一致；「这条事实是什么属性、值是什么」整条
  交给 AI，程序不猜、不补、不从玩家输入推事实。
· AI 判断权保留：程序不预判属性/值，不给空字段兜底；AI 给空/给集外 id/给多
  候选 → 只记 unsupported，不替它选；字面解析只做客观映射，不生成新指认。
· 盲 AI 原则：提示词只讲职责/材料/输出规范；不提系统、模块、程序、下游处理、
  分类结果；AI 只看到叙事正文、实体编号/名字、本轮指认与现有记录。
· 有序度：LLM 超时/坏 JSON/单条残缺/读档失败 → 只记报告，不抛、不断轮；
  单轮最多一次调用。
· 剃刀原理：只建「一次抽取 → 程序定位/校验 → 分类报告」一条链；不改 KP 提示、
  不改 entity_scan/intake/fact_* 落册路径、不新增工具、不加 ctx 槽位。
· 开关法：``ENTITY_CLAIM_ENABLED`` 缺省 0；关态等价于未接入。

"""
from __future__ import annotations

import asyncio
import json
import re
import time

import config  # noqa: E402  （开关 ENTITY_CLAIM_ENABLED 运行时读——测试可 patch）
from coc import entity_coref as _coref  # noqa: E402  （实体索引 / 本轮指认复用）
from coc import entity_model as _entity_model  # noqa: E402  （active 条目只读）
from coc import entity_scan as _entity_scan  # noqa: E402  （称呼归一同源）
from coc.fact_writeback import is_name_record as _is_name_record  # noqa: E402
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先）
from engine import tool_proposal  # noqa: E402  （pre_persist 钩子提案 builder 绑定）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402

MODULE_NAME = "entity_claim"
STATE_TYPE = "entity_claim"          # 报告落点（扩展类型，register_type 幂等）
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
KEEP_ROUNDS = 20                     # 报告保留轮数（与 coref/intake 同口径）

# ---- 属性枚举 ----
ATTR_POSSESSION = "possession"
ATTR_LOCATION = "location"
ATTR_RELATION = "relation"
ATTR_STATUS = "status"
ATTRIBUTES = (ATTR_POSSESSION, ATTR_LOCATION, ATTR_RELATION, ATTR_STATUS)
ATTR_ALIASES = {
    "possession": ATTR_POSSESSION, "持有": ATTR_POSSESSION, "拥有": ATTR_POSSESSION,
    "携带": ATTR_POSSESSION, "归属物": ATTR_POSSESSION, "物品": ATTR_POSSESSION,
    "location": ATTR_LOCATION, "位置": ATTR_LOCATION, "所在": ATTR_LOCATION,
    "地点": ATTR_LOCATION, "所在地": ATTR_LOCATION,
    "relation": ATTR_RELATION, "关系": ATTR_RELATION, "关联": ATTR_RELATION,
    "称呼": ATTR_RELATION, "亲属": ATTR_RELATION,
    "status": ATTR_STATUS, "状态": ATTR_STATUS, "伤势": ATTR_STATUS,
    "健康": ATTR_STATUS, "生死": ATTR_STATUS, "身份": ATTR_STATUS,
}

# ---- 模态枚举 ----
# asserted 是唯一事实层；其余只进报告层（report["report_claims"]）。
MODALITY_ASSERTED = "asserted"
MODALITY_REPORTED = "reported"
MODALITY_UNCERTAIN = "uncertain"
MODALITY_NEGATED = "negated"
MODALITY_HYPOTHETICAL = "hypothetical"
MODALITIES = (MODALITY_ASSERTED, MODALITY_REPORTED, MODALITY_UNCERTAIN,
              MODALITY_NEGATED, MODALITY_HYPOTHETICAL)
MODALITY_ALIASES = {
    "asserted": MODALITY_ASSERTED, "断言": MODALITY_ASSERTED,
    "明确": MODALITY_ASSERTED, "事实": MODALITY_ASSERTED,
    "reported": MODALITY_REPORTED, "传闻": MODALITY_REPORTED,
    "转述": MODALITY_REPORTED, "据说": MODALITY_REPORTED,
    "听说": MODALITY_REPORTED, "rumor": MODALITY_REPORTED,
    "hearsay": MODALITY_REPORTED,
    "uncertain": MODALITY_UNCERTAIN, "不确定": MODALITY_UNCERTAIN,
    "存疑": MODALITY_UNCERTAIN, "猜测": MODALITY_UNCERTAIN,
    "可能": MODALITY_UNCERTAIN, "也许": MODALITY_UNCERTAIN,
    "maybe": MODALITY_UNCERTAIN, "speculation": MODALITY_UNCERTAIN,
    "negated": MODALITY_NEGATED, "否定": MODALITY_NEGATED,
    "否认": MODALITY_NEGATED, "未发生": MODALITY_NEGATED,
    "denied": MODALITY_NEGATED,
    "hypothetical": MODALITY_HYPOTHETICAL, "假设": MODALITY_HYPOTHETICAL,
    "假如": MODALITY_HYPOTHETICAL, "如果": MODALITY_HYPOTHETICAL,
    "设想": MODALITY_HYPOTHETICAL,
}
LAYER_FACT = "fact"                  # asserted：事实层（可物化/裁决）
LAYER_REPORT = "report"              # 其余：报告/传闻层（只报告）

# 传闻/不确定词（只用于「AI 标 asserted 但证据里明显是传闻/猜测」的降级，
# 业务语义仍归 AI；这里只做客观字面兜底，不改原文、不改值）。
REPORT_HEDGES = ("听说", "据说", "据传", "据闻", "传说", "传言", "传闻",
                 "谣传", "风闻", "相传", "听闻", "有人说", "有人称",
                 "转述", "道听途说")
UNCERTAIN_HEDGES = ("好像", "像是", "似乎", "也许", "或许", "可能", "大概",
                    "恐怕", "说不定", "疑似", "记不清", "不记得", "不确定",
                    "不知是不是", "不知是否", "未必", "兴许")

# ---- 属性 → 可对照的 active 条目 kind（程序侧字符面比较；不判语义）----
ATTR_ENTRY_KINDS = {
    ATTR_POSSESSION: ("possession",),
    ATTR_LOCATION: ("location",),
    ATTR_RELATION: ("relation",),
    # 状态没有独立 kind：对照 identity 事实条目（登记层名称条目已排除）
    ATTR_STATUS: ("identity",),
}
ENTRY_KINDS_FOR_CLAIM = tuple(sorted({
    kind for kinds in ATTR_ENTRY_KINDS.values() for kind in kinds}))

# ---- 主体 / 值实体类型 ----
# subject_id 必须是 PC/NPC/item；location/possession 的值必须解析到 place/item。
# relation 的值是对象实体（pc/npc/item/place 之一）；status 只要文本，不要实体。
SUBJECT_TYPES = ("pc", "npc", "item")
VALUE_ENTITY_TYPES = {
    ATTR_LOCATION: ("place",),
    ATTR_POSSESSION: ("item",),
    ATTR_RELATION: ("pc", "npc", "item", "place"),
}
# 描述句 value 的客观形态：带句读/分句标点，或长到不像一个值。
# 单字/短语（「受伤」「父女」「七号仓库」）不命中；「两处都在港口那头」这类
# 方位描述在 location/possession 上会因解析不到 place/item 落 unsupported。
_DESCRIPTION_PUNCT = "，。！？；：\n"
MAX_VALUE_TEXT_CHARS = 24

# ---- 分类（只报告，不修）----
CLS_SUPPORTED = "supported"
CLS_NEW = "new"
CLS_CONFLICT = "conflict"
CLS_UNSUPPORTED = "unsupported"
CLASSES = (CLS_SUPPORTED, CLS_NEW, CLS_CONFLICT, CLS_UNSUPPORTED)

# ---- 上限（防 prompt / 报告无限膨胀）----
MAX_DRAFT_CHARS = 6000
MAX_INDEX_ENTITIES = 120
MAX_ENTRIES = 120
MAX_ENTRIES_PER_ENTITY = 8
MAX_ENTRY_CHARS = 200        # 条目内容保留给比较的字符数
MAX_ENTRY_DISPLAY_CHARS = 80  # 条目内容渲染字符数
MAX_CLAIMS = 40
MAX_ENTITY_TEXT_CHARS = 60
MAX_VALUE_CHARS = 120
MAX_TEXT_CHARS = 300
MAX_QUOTE_CHARS = 400
MAX_CAUSE_CHARS = 300
MAX_ID_CHARS = 80
MAX_COREF_TEXTS = 40
MAX_DROPPED_RECORDS = 40

# ---- LLM 调用参数（一轮一次；JSON 不通过不重发）----
AI_TEMPERATURE = 0.0
AI_MAX_TOKENS = 2000
AI_TIMEOUT = 30.0

# 两端常带的引号/括号/句读（只用于比较归一与定位容错，不改写原报告字段）
_TRIM_CHARS = (" \t\r\n\u3000「」『』“”\"'‘’《》〈〉()（）[]【】{}"
               ",，.。;；:：!！?？、…—-–")
_WS_RE = re.compile(r"\s+")


# ============================================================
# 开关 / LLM 句柄（与 entity_coref / entity_intake 同款）
# ============================================================
def enabled() -> bool:
    """开关：ENTITY_CLAIM_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "ENTITY_CLAIM_ENABLED", False))


_LLM = None


def bind_llm(llm) -> None:
    """装配时绑定主 llm 实例（测试可直传）。"""
    global _LLM
    _LLM = llm


def _llm_now():
    """当前该用的 llm：请求作用域（llm_scope）优先，无作用域回退 bind_llm。"""
    scoped = _llm_scope.get_current()
    return scoped if scoped is not None else _LLM


def _llm_handle(llm):
    """调用方直传的 llm 优先；无则走当前作用域/绑定的兜底。"""
    return llm if llm is not None else _llm_now()


# ============================================================
# 小工具 / 归一 / 解析
# ============================================================
def _text(value, limit: int | None = None) -> str:
    s = str(value if value is not None else "").strip()
    return s if limit is None else s[:limit]


def _norm_name(value) -> str:
    """名字/称呼显示归一（单源 = entity_scan.normalize_mention）。"""
    try:
        s = _entity_scan.normalize_mention(str(value or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        s = str(value or "").strip()
    return _WS_RE.sub("", s)


def _cmp(value) -> str:
    """比较 key：去空白 + 去标点/括号/引号 + casefold（不改写原文）。"""
    s = _WS_RE.sub("", str(value if value is not None else ""))
    return "".join(ch for ch in s if ch not in _TRIM_CHARS).casefold()


def _clamp_confidence(value) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if num < 0.0:
        return 0.0
    if num > 1.0:
        return 1.0
    return round(num, 4)


def _parse_occurrence(value) -> int:
    """occurrence → 1 起的正整数；缺省/非法/<=0 → 1（首现）。"""
    if isinstance(value, bool):
        return 1
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 1
    return n if n > 0 else 1


def _normalize_attribute(value) -> str:
    raw = str(value if value is not None else "").strip().lower()
    return ATTR_ALIASES.get(raw, "")


def normalize_modality(value) -> str:
    """modality → 五值枚举；缺省/空/集外 → asserted。

    集外值不丢 claim：按「无明确传闻/不确定 → asserted」回缺省；是否该降级
    由 ``detect_hedge_modality`` 在证据正文上再兜一层。
    """
    raw = str(value if value is not None else "").strip().lower()
    if not raw:
        return MODALITY_ASSERTED
    if raw in MODALITIES:
        return raw
    return MODALITY_ALIASES.get(raw, MODALITY_ASSERTED)


def detect_hedge_modality(*texts) -> str:
    """证据正文/引句里的传闻/不确定词 → reported/uncertain；无 → ""。

    只做字面命中（不改写、不推断）：传闻词优先于不确定词；空文本不命中。
    """
    basis = "".join(str(t or "") for t in texts)
    if not basis:
        return ""
    for word in REPORT_HEDGES:
        if word in basis:
            return MODALITY_REPORTED
    for word in UNCERTAIN_HEDGES:
        if word in basis:
            return MODALITY_UNCERTAIN
    return ""


def parse_claims(raw: str) -> tuple[list[dict], str, int]:
    """解析 LLM 原文 → (claims, error, non_dict_count)。

    只做格式解析与字段归一；不校验枚举/定位/实体（见 ``run_claim`` 主循环）。
    非 dict 条目丢弃并计数；其余条目即使字段残缺也保留，由程序统一记 drop 原因。
    """
    obj = _extract_json(raw)
    if not obj:
        return [], "json_not_found", 0
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return [], f"json_decode:{e}", 0
    if not isinstance(data, dict):
        return [], "not_object", 0
    items = data.get("claims")
    if not isinstance(items, list):
        return [], "claims_not_list", 0
    out: list[dict] = []
    non_dict = 0
    for item in items:
        if not isinstance(item, dict):
            non_dict += 1
            continue
        out.append({
            # 新口径字段（subject_id / value_text / value_entity_id）；旧键
            # （entity_id / value / object_id）只做读取兼容，不改变输出规范。
            "subject_id_raw": _text(item.get("subject_id")
                                    or item.get("entity_id")),
            "entity_id_raw": _text(item.get("subject_id")
                                   or item.get("entity_id")),
            "entity_text": _text(item.get("entity_text")),
            "attribute_raw": _text(item.get("attribute")),
            "attribute": _normalize_attribute(item.get("attribute")),
            "value_text": _text(item.get("value_text") or item.get("value")),
            "value": _text(item.get("value_text") or item.get("value")),
            "value_entity_id_raw": _text(item.get("value_entity_id")
                                         or item.get("object_id")),
            "text": _text(item.get("text")),
            "occurrence": _parse_occurrence(item.get("occurrence")),
            "quote": _text(item.get("quote")),
            "cause_text": _text(item.get("cause_text")),
            "confidence": _clamp_confidence(item.get("confidence")),
            # 只归一，不在这里判（证据正文还没定位）
            "modality_raw": _text(item.get("modality")),
            "modality": normalize_modality(item.get("modality")),
        })
    return out, "", non_dict


# ============================================================
# 只读取数：实体索引 / coref 本轮指认 / active 条目
# ============================================================
def build_entity_index(state) -> dict:
    """读实体索引（复用 entity_coref.build_entity_index；只读、坏档容错）。"""
    return _coref.build_entity_index(state)


def read_coref(state, round_no: int = 0) -> dict:
    """读 entity_coref 最近一轮报告 → 本轮指认的实体编号/称呼（只读）。

    只认**同一轮**的 coref 报告（``round_no > 0`` 且报告 round 不等 → 视为
    未跑，避免拿上一轮指认冒充本轮）；``round_no <= 0`` 供离线直调。
    返回 ``{used, round, mentions, entity_ids, bound_ids, texts}``。
    coref 未跑/无报告 → used=False；坏档 → 空集合，不抛。
    """
    pack = {"used": False, "round": 0, "mentions": 0,
            "entity_ids": [], "bound_ids": [], "texts": {}}
    try:
        rep = _coref.last_report(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return pack
    if not isinstance(rep, dict) or not rep:
        return pack
    rep_round = int(rep.get("round") or 0)
    if int(round_no or 0) > 0 and rep_round != int(round_no):
        return pack
    pack["used"] = True
    pack["round"] = rep_round
    mentions = [m for m in (rep.get("mentions") or []) if isinstance(m, dict)]
    pack["mentions"] = len(mentions)
    ids: list[str] = []
    bound: list[str] = []
    texts: dict[str, list[str]] = {}
    for m in mentions:
        eid = _text(m.get("entity_id"), MAX_ID_CHARS)
        if not eid:
            continue
        if eid not in ids:
            ids.append(eid)
        if m.get("status") == "bound" and eid not in bound:
            bound.append(eid)
        if len(texts.get(eid, [])) < MAX_COREF_TEXTS:
            label = _text(m.get("text"), MAX_ENTITY_TEXT_CHARS)
            if label and label not in texts.setdefault(eid, []):
                texts[eid].append(label)
    pack["entity_ids"] = ids
    pack["bound_ids"] = bound
    pack["texts"] = {eid: v for eid, v in texts.items()
                     if eid in ids}
    return pack


def build_active_entries(state, index: list[dict]) -> dict:
    """读索引内实体的 active 条目（只读）→ ``{by_entity, total, truncated}``。

    · 只取 ``ATTR_ENTRY_KINDS`` 覆盖的 kind；登记层名称条目不进（不是事实值）；
    · ``valid_to > 0`` / ``superseded_by`` 双保险排除；
    · 每实体最多 ``MAX_ENTRIES_PER_ENTITY`` 条（保留靠后的最近条目）、总上限
      ``MAX_ENTRIES``；超限只影响对照面，记 ``truncated``。
    元素 ``{entry_id, kind, content}``；``content`` 至多 ``MAX_ENTRY_CHARS``。
    """
    by_entity: dict[str, list[dict]] = {}
    total = 0
    truncated = False
    for ent in index or []:
        if not isinstance(ent, dict):
            continue
        eid = _text(ent.get("id"), MAX_ID_CHARS)
        if not eid:
            continue
        try:
            rows = _entity_model.list_entries(state, eid, active_only=True)
        except Exception:      # noqa: BLE001 - 只读失败按无条目（分类落 new）
            rows = []
        picked: list[dict] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            try:
                valid_to = int(row.get("valid_to") or 0)
            except (TypeError, ValueError):
                valid_to = 0
            if valid_to > 0 or _text(row.get("superseded_by")):
                continue
            kind = _text(row.get("kind"), 40)
            if kind not in ENTRY_KINDS_FOR_CLAIM:
                continue
            if _is_name_record(row):
                continue
            content = _text(row.get("content"))
            if not content:
                continue
            picked.append({
                "entry_id": _text(row.get("entry_id"), MAX_ID_CHARS),
                "kind": kind,
                "content": content[:MAX_ENTRY_CHARS],
            })
        if len(picked) > MAX_ENTRIES_PER_ENTITY:
            truncated = True
            picked = picked[-MAX_ENTRIES_PER_ENTITY:]
        if not picked:
            continue
        if total >= MAX_ENTRIES:
            truncated = True
            break
        picked = picked[:MAX_ENTRIES - total]
        by_entity[eid] = picked
        total += len(picked)
    return {"by_entity": by_entity, "total": total, "truncated": truncated}


# ============================================================
# 提示词
# ============================================================
SYSTEM_PROMPT = (
    "你是记录整理员。只做一件事：从【叙事正文】里把关于实体的陈述摘成条目。"
    "不写叙事、不改写原文、不补全、不推断、不决定剧情。\n"
    "材料有：一段叙事正文、一份实体表（每条有编号和类型）、一份本轮已指认"
    "实体、一份现有记录（供核对，不是本轮事实）。\n"
    "只把叙事正文里**明确写出来**的陈述记下；正文没写的不要记。\n"
    "对每条陈述输出：\n"
    "  subject_id —— 这条事实说的实体编号，从实体表里照抄；这个实体必须是 "
    "pc / npc / item 之一，不能是 place；\n"
    "  entity_text —— 正文里对这个实体的称呼，照原文逐字摘出；\n"
    "  attribute —— 只能是 possession（持有/携带某物）/ location（所在位置）/ "
    "relation（与其他实体的关系、归属、称呼）/ status（状态：伤势、生死、"
    "清醒/昏迷、情绪、身份、外观）；\n"
    "  value_text —— 事实值：用正文里的词或一个短名称；不要写成整句或描述"
    "（「桌上摊着」「两处都在港口那头」都不算值）；\n"
    "  value_entity_id —— 当值是实体时，写那个实体在实体表里的编号：\n"
    "      location：值必须是 place 实体（人/物在哪个地点）；\n"
    "      possession：值必须是 item 实体（持有/携带的东西）；\n"
    "      relation：值是关系对象，写对象实体的编号；\n"
    "      status：不要填编号，留空字符串；\n"
    "      正文里的词在实体表里找不到对应编号时就留空字符串；不要编编号。\n"
    "  text —— 包含这条事实的正文原句，照原文逐字摘出，不改写、不拼接；\n"
    "  occurrence —— 这个原句在正文里第几次出现（从 1 开始；只出现一次就填 1）；\n"
    "  quote —— 支撑这条事实的原文片段，照原文逐字摘出；\n"
    "  cause_text —— 这条事实是一次变化、正文写了原因时，摘出写原因的那段"
    "原文；没有就空字符串；\n"
    "  confidence —— 0 到 1 的数字；\n"
    "  modality —— 这条事实在正文里的确定方式，只能五选一：\n"
    "      asserted（正文把它当成已经发生/成立的事实）/ reported（正文只是"
    "转述、听说、据说、传言）/ uncertain（正文说不确定：好像、似乎、也许、"
    "可能、记不清、不知是不是）/ negated（正文说的是否定、没有发生）/ "
    "hypothetical（正文是如果、假如、设想）。\n"
    "      正文只是转述或猜测、没有确认的，不要写成 asserted。\n"
    "规则：\n"
    "1. 同一实体同一属性本轮只记一条；正文里这个值若变了，记最后的值。\n"
    "2. 只记正文明确写出的；推测、常识补全都不算。\n"
    "3. location 的值是地点（place），possession 的值是物品（item）；不要把"
    "方位短语（「在门边」「桌上」）或描述句当成值——表里没有对应地点/物品就"
    "把 value_entity_id 留空。\n"
    "4. occurrence 必须与 text 在正文里实际出现的次序一致。\n"
    "5. 最多 40 条；没有就输出 {\"claims\":[]}。\n"
    "6. 传闻/猜测/假设不要标 asserted；拿不准就标 uncertain；否定标 "
    "negated。\n"
    "只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"
)


def _render_index(index: list[dict]) -> str:
    lines: list[str] = []
    for ent in index or []:
        parts = [f"编号：{ent.get('id', '')}",
                 f"类型：{ent.get('type', 'unknown')}",
                 f"名字：{ent.get('name', '')}"]
        aliases = list(ent.get("aliases") or [])
        if aliases:
            parts.append("别名：" + "、".join(aliases))
        lines.append("- " + "｜".join(parts))
    return "\n".join(lines) if lines else "（空）"


def _render_coref(coref: dict) -> str:
    if not coref.get("used"):
        return "（无）"
    texts = coref.get("texts") or {}
    lines: list[str] = []
    for eid in coref.get("entity_ids") or []:
        labels = texts.get(eid) or []
        line = f"- 编号：{eid}"
        if labels:
            line += "｜称呼：" + "、".join(labels)
        lines.append(line)
    return "\n".join(lines) if lines else "（无）"


def _render_entries(by_entity: dict, index: list[dict]) -> str:
    lines: list[str] = []
    for ent in index or []:
        eid = _text(ent.get("id"), MAX_ID_CHARS)
        rows = by_entity.get(eid) or []
        if not rows:
            continue
        parts = [f"{r.get('kind')}：{_text(r.get('content'), MAX_ENTRY_DISPLAY_CHARS)}"
                 for r in rows]
        lines.append(f"- 编号：{eid}｜" + "；".join(parts))
    return "\n".join(lines) if lines else "（空）"


def build_messages(draft, index: list[dict], coref: dict,
                   by_entity: dict) -> list[dict]:
    """构造一次调用的消息（system + user）；纯函数，无副作用。

    **只含 KP 终稿**（``draft``）与只读索引/记录；玩家输入不进消息。
    """
    user = (f"【叙事正文】\n{str(draft or '') or '（空）'}\n\n"
            f"【实体表】\n{_render_index(index)}\n\n"
            f"【本轮已指认实体】\n{_render_coref(coref)}\n\n"
            f"【现有记录】\n{_render_entries(by_entity, index)}")
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


# ============================================================
# 程序定位 / 实体解析 / 分类
# ============================================================
def locate_occurrence(text: str, occurrence: int, blob: str) -> dict | None:
    """按 ``text`` + ``occurrence`` 在原文定位 span。

    ① 第 occurrence 次逐字出现 → ``span_status="occurrence"``；
    ② 次数对不上（例如 AI 数错）但原文有该句 → 退回首现，
       ``span_status="relocated"``（只改位置，不改 text）；
    ③ 原文根本没有 → None（调用方丢弃）。
    """
    if not text or not blob:
        return None
    nth = max(1, int(occurrence or 1))
    start = 0
    found = -1
    for _ in range(nth):
        idx = blob.find(text, start)
        if idx < 0:
            found = -1
            break
        found = idx
        start = idx + 1
    if found >= 0:
        return {"span": [found, found + len(text)],
                "span_status": "occurrence", "occurrence_used": nth}
    first = blob.find(text)
    if first >= 0:
        return {"span": [first, first + len(text)],
                "span_status": "relocated", "occurrence_used": 1}
    return None


def locate_quote(quote: str, text_span, blob: str) -> dict | None:
    """quote 逐字定位（必须原文子串）。

    多处出现时取与 text span 重叠的那一次，否则取首现；返回
    ``{span, covers_text}``。找不到 → None（调用方丢弃）。
    """
    if not quote or not blob:
        return None
    if quote not in blob:
        return None
    q_start, q_end = 0, len(quote)
    t_span = text_span if isinstance(text_span, (list, tuple)) else None
    best = None
    start = 0
    while True:
        idx = blob.find(quote, start)
        if idx < 0:
            break
        span = [idx, idx + q_end]
        covers = bool(t_span and span[0] < int(t_span[1])
                      and int(t_span[0]) < span[1])
        if covers:
            best = {"span": span, "covers_text": True}
            break
        if best is None:
            best = {"span": span, "covers_text": False}
        start = idx + 1
    return best


def _value_in(value: str, blob: str) -> bool:
    """值的**字面**出现在文本里（去空白/标点后包含；单字只认全等）。"""
    v, b = _cmp(value), _cmp(blob)
    if not v or not b:
        return False
    if v == b:
        return True
    return len(v) >= 2 and v in b


def value_matches_entry(value: str, content: str) -> bool:
    """claim 值与 active 条目内容是否**字面**一致（分类用；不判语义）。

    归一后全等 → 是；任一方（长度 ≥2）包含另一方 → 是。程序不猜近义。
    """
    v, c = _cmp(value), _cmp(content)
    if not v or not c:
        return False
    if v == c:
        return True
    if len(v) >= 2 and v in c:
        return True
    if len(c) >= 2 and c in v:
        return True
    return False


def resolve_entity(index: list[dict], raw_id: str, entity_text: str,
                   known_ids: set[str]) -> dict:
    """claim 的实体落点（只做客观映射）。

    · ``raw_id`` 在 known_ids（coref ∪ 实体表）内 → 采用（status="id"）；
    · ``raw_id`` 非空但不在 → 不抢救，status="entity_id_not_found"；
    · ``raw_id`` 为空 → 按 entity_text 精确名/别名解析：唯一 → 采用
      （status="name"）；多候选 → ambiguous；无命中 → not_found。
    返回 ``{entity_id, status, matches}``。
    """
    raw = _text(raw_id, MAX_ID_CHARS)
    if raw:
        if raw in (known_ids or set()):
            return {"entity_id": raw, "status": "id", "matches": [raw]}
        return {"entity_id": "", "status": "entity_id_not_found",
                "matches": []}
    name = _text(entity_text, MAX_ENTITY_TEXT_CHARS)
    if not name:
        return {"entity_id": "", "status": "entity_text_missing", "matches": []}
    try:
        hit = _coref.resolve_exact(index, name)
    except Exception:      # noqa: BLE001 - 只读防呆
        hit = {"entity_id": "", "matches": []}
    matches = list(hit.get("matches") or [])
    if len(matches) == 1:
        return {"entity_id": _text(matches[0], MAX_ID_CHARS),
                "status": "name", "matches": matches}
    if len(matches) > 1:
        return {"entity_id": "", "status": "entity_text_ambiguous",
                "matches": matches}
    return {"entity_id": "", "status": "entity_text_not_found", "matches": []}


def _type_from_id(entity_id: str) -> str:
    """按编号前缀推断类型（只用于实体不在索引时的客观兜底）。"""
    eid = _text(entity_id, MAX_ID_CHARS)
    for prefix, etype in (("pc_", "pc"), ("npc_", "npc"),
                          ("item_", "item"), ("place_", "place")):
        if eid.startswith(prefix):
            return etype
    return ""


def entity_type_of(by_id: dict, entity_id: str) -> str:
    """实体类型：索引内取 type，索引外按编号前缀（都认不出 → ""）。"""
    ent = (by_id or {}).get(_text(entity_id, MAX_ID_CHARS)) or {}
    return _text(ent.get("type"), 40) or _type_from_id(entity_id)


def lookup_entity_names(by_id: dict, entity_id: str) -> list[str]:
    """实体规范名 + 别名（去空去重；不在索引 → []）。"""
    ent = (by_id or {}).get(_text(entity_id, MAX_ID_CHARS)) or {}
    names: list[str] = []
    for raw in [ent.get("name")] + list(ent.get("aliases") or []):
        name = _text(raw, MAX_ENTITY_TEXT_CHARS)
        if name and name not in names:
            names.append(name)
    return names


def looks_like_description(value) -> bool:
    """value 是否客观形态上像“描述句”而非一个值。

    只做形态判定（句读/长度），不做语义理解：带分句标点或超过
    ``MAX_VALUE_TEXT_CHARS`` → 是。给分类面留 ``value_is_description``。
    """
    s = _text(value)
    if not s:
        return False
    if any(ch in s for ch in _DESCRIPTION_PUNCT):
        return True
    return len(s) > MAX_VALUE_TEXT_CHARS


def resolve_value_entity(by_id: dict, raw_id: str, value_text: str,
                         attribute: str) -> dict:
    """claim 的值落点（只做客观映射）。

    · location 只认 place；possession 只认 item；relation 认任一已登记实体；
      status 不要实体（给了也不参与分类）；
    · ``value_entity_id`` 优先；为空时按 ``value_text`` 与实体表规范名/别名
      做**字面精确**解析（唯一 → 采用；多候选 → 不猜）；
    · 编号不存在 / 名字解析不到 / 类型不符 → 返回空 id + 具体 status
      （调用方据此落 unsupported，不抢救）。
    """
    attr = str(attribute or "")
    allowed = VALUE_ENTITY_TYPES.get(attr)
    if not allowed:
        return {"value_entity_id": "", "value_entity_status": "",
                "value_entity_type": "", "value_entity_names": [],
                "value_entity_matches": []}
    raw = _text(raw_id, MAX_ID_CHARS)
    matches: list[str] = []
    if raw:
        if raw not in (by_id or {}):
            return {"value_entity_id": "", "value_entity_status":
                    "value_entity_id_not_found", "value_entity_type": "",
                    "value_entity_names": [], "value_entity_matches": []}
        eid = raw
    else:
        name = _text(value_text, MAX_VALUE_CHARS)
        if not name:
            return {"value_entity_id": "", "value_entity_status":
                    "value_entity_text_missing", "value_entity_type": "",
                    "value_entity_names": [], "value_entity_matches": []}
        try:
            hit = _coref.resolve_exact(list((by_id or {}).values()), name)
        except Exception:      # noqa: BLE001 - 只读防呆
            hit = {"matches": []}
        matches = list(hit.get("matches") or [])
        if len(matches) > 1:
            return {"value_entity_id": "", "value_entity_status":
                    "value_entity_ambiguous", "value_entity_type": "",
                    "value_entity_names": [], "value_entity_matches": matches}
        if not matches:
            return {"value_entity_id": "", "value_entity_status":
                    "value_entity_text_not_found", "value_entity_type": "",
                    "value_entity_names": [], "value_entity_matches": []}
        eid = _text(matches[0], MAX_ID_CHARS)
    etype = entity_type_of(by_id, eid)
    if etype not in allowed:
        return {"value_entity_id": "", "value_entity_status":
                "value_entity_type_invalid", "value_entity_type": etype,
                "value_entity_names": [], "value_entity_matches": matches}
    return {"value_entity_id": eid, "value_entity_status": "id",
            "value_entity_type": etype,
            "value_entity_names": lookup_entity_names(by_id, eid),
            "value_entity_matches": matches or [eid]}


def _entry_views(row: dict) -> str:
    return f"{row.get('kind')}：{_text(row.get('content'), MAX_ENTRY_DISPLAY_CHARS)}"


def claim_entry_matches(row: dict, entry: dict) -> bool:
    """claim 的值是否落在一条 active 条目里（只做字符面比较）。

    · 有 value_entity_id：拿该实体的规范名/别名与条目内容比；
    · 否则/同时：拿 value_text 与条目内容比（短值包含需 ≥2 字）。
    """
    content = _text((entry or {}).get("content"), MAX_ENTRY_CHARS)
    if not content:
        return False
    names = list(row.get("value_entity_names") or [])
    name0 = _text(row.get("value_entity_name"), MAX_ENTITY_TEXT_CHARS)
    if name0 and name0 not in names:
        names.insert(0, name0)
    for name in names:
        if value_matches_entry(name, content):
            return True
    value_text = _text(row.get("value_text"), MAX_VALUE_CHARS)
    if value_text and value_matches_entry(value_text, content):
        return True
    return False


def classify_claim(row: dict, entries_by_entity: dict) -> dict:
    """给一条已定位/已解析的 claim 打 supported/new/conflict/unsupported。

    口径（只做字符面比较，不判语义）：
      · **只有 asserted 进事实分类**；reported/uncertain/negated/hypothetical
        直接落 ``class=模态``、``class_reason="modality_<模态>"``，不比对条目、
        不产生 conflict（它们只进报告层）；
      · unsupported：subject 落不到 pc/npc/item，或 location/possession 的
        value 解析不到 place/item（含描述句 value），或 relation 没有可解析
        对象——即“真无实体”，不再拿字面差异冒充冲突；
      · supported：同实体同属性有 active 条目，且条目内容含 claim 的值实体
        规范名/别名或 value_text；
      · conflict：**只在单值属性**（location；以及 subject 是 item 的
        possession）上，有 active 条目但无一与值对上——真候选冲突；
        relation/status 是多值/无独立 kind，不与条目互比制造冲突（new）。
    """
    notes: list[str] = []
    modality = str(row.get("modality") or MODALITY_ASSERTED)
    if modality != MODALITY_ASSERTED:
        row.update({
            "layer": LAYER_REPORT,
            "class": modality,
            "class_reason": f"modality_{modality}",
            "old_entries": [], "matched_entry_ids": [],
            "intra_round_conflict": False,
            "notes": notes,
        })
        return row
    row["layer"] = LAYER_FACT
    eid = _text(row.get("entity_id"), MAX_ID_CHARS)
    attr = row.get("attribute") or ""
    if not eid:
        row.update({"class": CLS_UNSUPPORTED,
                    "class_reason": row.get("entity_status")
                    or "entity_unresolved",
                    "old_entries": [], "matched_entry_ids": [],
                    "intra_round_conflict": False})
        return row
    subject_type = _text(row.get("subject_type"), 20) \
        or entity_type_of({}, row.get("entity_id"))
    if subject_type and subject_type not in SUBJECT_TYPES:
        row.update({"class": CLS_UNSUPPORTED,
                    "class_reason": "subject_type_invalid",
                    "old_entries": [], "matched_entry_ids": [],
                    "intra_round_conflict": False})
        return row
    if row.get("value_is_description") and attr in VALUE_ENTITY_TYPES:
        row.update({"class": CLS_UNSUPPORTED,
                    "class_reason": "value_is_description",
                    "old_entries": [], "matched_entry_ids": [],
                    "intra_round_conflict": False})
        return row
    if attr in VALUE_ENTITY_TYPES and not row.get("value_entity_id"):
        row.update({"class": CLS_UNSUPPORTED,
                    "class_reason": row.get("value_entity_status")
                    or "value_entity_unresolved",
                    "old_entries": [], "matched_entry_ids": [],
                    "intra_round_conflict": False})
        return row
    kinds = ATTR_ENTRY_KINDS.get(attr, ())
    entries = [e for e in (entries_by_entity.get(eid) or [])
               if e.get("kind") in kinds]
    matched = [e for e in entries if claim_entry_matches(row, e)]
    if matched:
        cls = CLS_SUPPORTED
        reason = "same_value_entry"
    elif entries and (attr == ATTR_LOCATION
                      or (attr == ATTR_POSSESSION
                          and subject_type == "item")):
        # 单值属性：有同属性 active 条目但值对不上 → 真候选冲突。
        cls = CLS_CONFLICT
        reason = "value_differs_from_entry"
    else:
        # 多值（relation/持有人对多个物品）或无对应条目 → 新事实。
        cls = CLS_NEW
        reason = "no_entry_for_attribute"
    has_same_round = bool(row.get("intra_round_conflict"))
    if has_same_round:
        cls = CLS_CONFLICT
        reason = "intra_round_value_differs"
        notes.append("intra_round_conflict")
    row.update({
        "class": cls, "class_reason": reason, "notes": notes,
        "old_entries": [{"entry_id": e.get("entry_id"),
                         "kind": e.get("kind"),
                         "content": _text(e.get("content"),
                                          MAX_ENTRY_CHARS)} for e in entries],
        "matched_entry_ids": [e.get("entry_id") for e in matched],
        "intra_round_conflict": has_same_round,
    })
    return row


# ============================================================
# 报告落盘（本模块自有扩展类型；不碰 entity/entity_entry）
# ============================================================
def _ensure_type(state) -> None:
    state.register_type(
        STATE_TYPE, version=1,
        description="EntityClaim 影子报告（last/rounds；只读审计）")


def _save_report(state, report: dict, builder=None) -> None:
    """落报告：rounds 追加（保留最近 KEEP_ROUNDS 轮）+ last 覆盖。

    有 builder（pre_persist 钩子提案）时 rounds/last 的读写只经 builder
    （读己写看到同作用域前序报告提案；不碰已提交 StateStore）；无 builder
    （开关 0 / 无作用域 / 直接调用）走原直接路径。
    ``_ensure_type`` 是幂等 schema 注册（非 rounds/last 报告数据；已注册时
    直接返回），提交口 ``set_data`` 需要类型先注册。
    """
    _ensure_type(state)
    if builder is not None:
        rounds = builder.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
        rounds = [r for r in rounds if isinstance(r, dict)]
        rounds.append(report)
        builder.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                         rounds[-KEEP_ROUNDS:])
        builder.set_data(STATE_TYPE, REPORT_LAST_KEY, report)
        return
    rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    rounds = [r for r in rounds if isinstance(r, dict)]
    rounds.append(report)
    state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                   rounds[-KEEP_ROUNDS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, source=MODULE_NAME)


def last_report(state) -> dict:
    """读最近一轮报告（只读；无记录/坏档 → {}）。"""
    try:
        raw = state.get_data(STATE_TYPE, REPORT_LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return raw if isinstance(raw, dict) else {}


# ============================================================
# 一轮：一次 LLM → 解析 → 定位/校验 → 分类 → 报告
# ============================================================
def _drop_record(item: dict, reason: str) -> dict:
    return {"reason": reason,
            "subject_id_raw": _text(item.get("subject_id_raw"), MAX_ID_CHARS),
            "entity_id_raw": _text(item.get("entity_id_raw"), MAX_ID_CHARS),
            "entity_text": _text(item.get("entity_text"),
                                 MAX_ENTITY_TEXT_CHARS),
            "attribute_raw": _text(item.get("attribute_raw"), 40),
            "modality": item.get("modality") or MODALITY_ASSERTED,
            "modality_raw": _text(item.get("modality_raw"), 40),
            "value_text": _text(item.get("value_text"), MAX_VALUE_CHARS),
            "value": _text(item.get("value"), MAX_VALUE_CHARS),
            "value_entity_id_raw": _text(item.get("value_entity_id_raw"),
                                         MAX_ID_CHARS),
            "text": _text(item.get("text"), MAX_TEXT_CHARS),
            "quote": _text(item.get("quote"), MAX_QUOTE_CHARS)}


def claim_id_for(round_no, index) -> str:
    """报告内稳定的 claim 编号。

    格式 ``clm_r{轮}_{序号:02d}``（序号从 1 起，按 kept 列表顺序）；claim 物化
    条目落同一个 `claim_id`，用于「objective 新 entry 100% 带 claim_id」验收。
    只由报告侧调用，不参与抽取/分类，不改条目内容。
    """
    return f"clm_r{int(round_no or 0)}_{int(index or 0):02d}"


def _claim_row(item: dict, loc: dict, quote_pack: dict) -> dict:
    value_text = _text(item.get("value_text"), MAX_VALUE_CHARS)
    return {
        # 新口径
        "subject_id_raw": _text(item.get("subject_id_raw"), MAX_ID_CHARS),
        "subject_id": "",
        "subject_status": "",
        "subject_type": "",
        "value_text": value_text,
        "value_entity_id_raw": _text(item.get("value_entity_id_raw"),
                                     MAX_ID_CHARS),
        "value_entity_id": "",
        "value_entity_status": "",
        "value_entity_type": "",
        "value_entity_name": "",
        "value_entity_names": [],
        "value_entity_matches": [],
        "value_is_description": looks_like_description(value_text),
        # 旧键保留为兼容别名（下游 location_authority 只读 entity_id/value）；
        # 语义与 subject_id/value_text 相同，不另造值。
        "entity_id_raw": _text(item.get("entity_id_raw"), MAX_ID_CHARS),
        "entity_text": _text(item.get("entity_text"), MAX_ENTITY_TEXT_CHARS),
        "attribute": item.get("attribute") or "",
        "attribute_raw": _text(item.get("attribute_raw"), 40),
        "value": value_text,
        "text": _text(item.get("text"), MAX_TEXT_CHARS),
        "occurrence": int(item.get("occurrence") or 1),
        "occurrence_used": int(loc.get("occurrence_used") or 1),
        "span": [int(loc["span"][0]), int(loc["span"][1])],
        "span_status": loc.get("span_status") or "",
        "quote": _text(item.get("quote"), MAX_QUOTE_CHARS),
        "quote_span": [int(quote_pack["span"][0]),
                       int(quote_pack["span"][1])],
        "quote_covers_text": bool(quote_pack.get("covers_text")),
        "cause_text": _text(item.get("cause_text"), MAX_CAUSE_CHARS),
        "confidence": _clamp_confidence(item.get("confidence")),
        # 模态 + 来源（ai/default/hedge）+ 层。
        # 缺省 asserted；hedge 降级在正文/引句定位后由调用方补（见 run_claim）。
        "modality": item.get("modality") or MODALITY_ASSERTED,
        "modality_raw": _text(item.get("modality_raw"), 40),
        "modality_source": ("ai" if _text(item.get("modality_raw"))
                            else "default"),
        "layer": LAYER_FACT,
        "entity_id": "",
        "entity_status": "",
        "entity_matches": [],
        "value_grounded": False,
        "entity_text_grounded": False,
        "cause_grounded": False,
        "intra_round_conflict": False,
    }


def _summarize(rows: list[dict], counts: dict) -> dict:
    """按 kept 行汇总分类/属性/旗标；counts 里的定位计数由调用方维护。"""
    counts = dict(counts)
    counts.update({
        "kept": len(rows),
        # 事实层/报告层分流读数（只报告）。
        "asserted_kept": sum(1 for r in rows
                             if (r.get("layer") or LAYER_FACT) == LAYER_FACT),
        "report_kept": sum(1 for r in rows
                           if r.get("layer") == LAYER_REPORT),
        "modality_asserted": sum(
            1 for r in rows
            if (r.get("modality") or MODALITY_ASSERTED) == MODALITY_ASSERTED),
        "modality_reported": sum(1 for r in rows
                                 if r.get("modality") == MODALITY_REPORTED),
        "modality_uncertain": sum(1 for r in rows
                                  if r.get("modality") == MODALITY_UNCERTAIN),
        "modality_negated": sum(1 for r in rows
                                if r.get("modality") == MODALITY_NEGATED),
        "modality_hypothetical": sum(
            1 for r in rows if r.get("modality") == MODALITY_HYPOTHETICAL),
        "modality_downgraded": sum(
            1 for r in rows if r.get("modality_source") == "hedge"),
        "supported": sum(1 for r in rows if r.get("class") == CLS_SUPPORTED),
        "new": sum(1 for r in rows if r.get("class") == CLS_NEW),
        "conflict": sum(1 for r in rows if r.get("class") == CLS_CONFLICT),
        "unsupported": sum(1 for r in rows
                           if r.get("class") == CLS_UNSUPPORTED),
        "intra_round_conflict": sum(1 for r in rows
                                    if r.get("intra_round_conflict")),
        "entity_resolved_by_name": sum(1 for r in rows
                                       if r.get("entity_status") == "name"),
        "invalid_entity_id": sum(1 for r in rows
                                 if r.get("entity_status")
                                 == "entity_id_not_found"),
        "entity_ambiguous": sum(1 for r in rows
                                if r.get("entity_status")
                                == "entity_text_ambiguous"),
        # 值实体落点读数（只报告）。
        "value_entity_resolved": sum(1 for r in rows
                                     if r.get("value_entity_id")),
        "value_entity_unresolved": sum(
            1 for r in rows
            if r.get("attribute") in VALUE_ENTITY_TYPES
            and not r.get("value_entity_id")),
        "value_entity_type_invalid": sum(
            1 for r in rows
            if r.get("value_entity_status") == "value_entity_type_invalid"),
        "subject_type_invalid": sum(
            1 for r in rows if r.get("subject_status") == "subject_type_invalid"),
        "value_is_description": sum(
            1 for r in rows if r.get("value_is_description")),
        "value_ungrounded": sum(1 for r in rows
                                if r.get("value_grounded") is False),
        "entity_text_ungrounded": sum(1 for r in rows
                                      if r.get("entity_text_grounded") is False),
        "cause_ungrounded": sum(1 for r in rows if r.get("cause_text")
                                and not r.get("cause_grounded")),
        "quote_not_covering_text": sum(1 for r in rows
                                       if r.get("quote")
                                       and not r.get("quote_covers_text")),
    })
    attributes = {attr: sum(1 for r in rows if r.get("attribute") == attr)
                  for attr in ATTRIBUTES}
    return {"counts": counts, "attributes": attributes}


async def _call_llm(llm, messages: list[dict]) -> str:
    raw = ""
    async for ev in llm.stream_chat(messages, None,
                                    temperature=AI_TEMPERATURE,
                                    max_tokens=AI_MAX_TOKENS,
                                    allow_empty=True):
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "delta":
            raw += str(ev.get("text") or "")
        elif ev.get("type") == "stream_reset":
            raw = ""
    return raw


async def run_claim(state, draft, round_no: int = 0, llm=None, bus=None,
                    save: bool = True, builder=None) -> dict:
    """跑一轮 EntityClaim（只产报告）；返回报告 dict，永不抛异常。

    ``draft`` 是 **KP 终稿**（唯一事实来源）；本函数没有玩家输入参数。
    ``save=True`` 时只落 ``state.typed_data.entity_claim``（唯一写入面）；
    ``save=False`` 供测试/离线复核。两条路径都不写条目、不建实体、不改状态。
    ``builder``（pre_persist 钩子提案）非 None 时，报告 rounds/last 的读写
    只经 builder；None 走旧直接路径。
    """
    r = int(round_no or 0)
    draft_text = str(draft or "")[:MAX_DRAFT_CHARS]
    report: dict = {
        "round": r, "draft_len": len(draft_text),
        "claims": [], "report_claims": [], "dropped": [], "counts": {},
        "attributes": {},
        "flags": {}, "rates": {}, "conflicts": [],
        "coref": {}, "index_count": 0, "index_total": 0,
        "index_truncated": False, "index_error": "",
        "entries_total": 0, "entries_truncated": False,
        "error": "", "parse_error": "", "llm_calls": 0,
    }

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        if not draft_text.strip():
            report["skipped"] = "empty_text"
            report.update(_summarize([], {"parsed": 0}))
            report["rates"] = {"span_locate": 1.0, "occurrence_exact": 1.0,
                               "quote_verbatim": 1.0,
                               "quote_verbatim_kept": 1.0}
            return report

        index_pack = build_entity_index(state)
        index = list(index_pack.get("index") or [])
        by_id = {e["id"]: e for e in index if e.get("id")}
        known_ids = set(by_id)
        coref = read_coref(state, r)
        known_ids.update(coref.get("entity_ids") or [])
        report["index_count"] = len(index)
        report["index_total"] = int(index_pack.get("total") or 0)
        report["index_truncated"] = bool(index_pack.get("truncated"))
        report["index_error"] = str(index_pack.get("error") or "")
        report["coref"] = {
            "used": bool(coref.get("used")),
            "round": int(coref.get("round") or 0),
            "mentions": int(coref.get("mentions") or 0),
            "entity_ids": list(coref.get("entity_ids") or []),
        }
        entry_pack = build_active_entries(state, index)
        by_entity = entry_pack.get("by_entity") or {}
        report["entries_total"] = int(entry_pack.get("total") or 0)
        report["entries_truncated"] = bool(entry_pack.get("truncated"))

        call_llm = _llm_handle(llm)
        if call_llm is None:
            report["error"] = "no_llm"
            report.update(_summarize([], {"parsed": 0}))
            report["rates"] = {"span_locate": 1.0, "occurrence_exact": 1.0,
                               "quote_verbatim": 1.0,
                               "quote_verbatim_kept": 1.0}
            trace("warn", f"round={r} 无 llm 实例，本轮跳过")
            return report
        if hasattr(call_llm, "fork"):
            call_llm = call_llm.fork()

        messages = build_messages(draft_text, index, coref, by_entity)
        t0 = time.monotonic()
        report["llm_calls"] = 1
        try:
            raw = await asyncio.wait_for(_call_llm(call_llm, messages),
                                         timeout=AI_TIMEOUT)
        except asyncio.TimeoutError:
            report["error"] = "timeout"
            raw = ""
            trace("warn", f"round={r} claim 超时（{AI_TIMEOUT}s）")
        except Exception as e:      # noqa: BLE001 - 失败不阻断本轮
            report["error"] = f"llm_exception:{type(e).__name__}: {e}"
            raw = ""
            trace("warn", f"round={r} claim 异常（{type(e).__name__}: {e}）")
        report["latency_ms"] = int((time.monotonic() - t0) * 1000)

        parsed, parse_error, non_dict = parse_claims(raw)
        report["parse_error"] = parse_error
        if parse_error and not report["error"]:
            report["error"] = parse_error
        counts = {
            "parsed": len(parsed), "non_dict": non_dict,
            "dropped_attribute": 0, "dropped_value": 0,
            "dropped_text": 0, "dropped_quote": 0, "dropped_span": 0,
            "text_located": 0, "occurrence_exact": 0, "occurrence_relocated": 0,
            "quotes_total": 0, "quotes_verbatim": 0,
            "duplicates": 0, "truncated": 0,
        }
        dropped: list[dict] = []
        located: list[dict] = []

        for item in parsed:
            if item.get("attribute") not in ATTRIBUTES:
                counts["dropped_attribute"] += 1
                dropped.append(_drop_record(item, "attribute_invalid"))
                continue
            if not item.get("value_text"):
                counts["dropped_value"] += 1
                dropped.append(_drop_record(item, "value_empty"))
                continue
            if len(item.get("value_text") or "") > MAX_VALUE_CHARS:
                counts["dropped_value"] += 1
                dropped.append(_drop_record(item, "value_too_long"))
                continue
            text = item.get("text") or ""
            if not text:
                counts["dropped_text"] += 1
                dropped.append(_drop_record(item, "text_empty"))
                continue
            if len(text) > MAX_TEXT_CHARS:
                counts["dropped_text"] += 1
                dropped.append(_drop_record(item, "text_too_long"))
                continue
            quote = item.get("quote") or ""
            if not quote:
                counts["dropped_quote"] += 1
                dropped.append(_drop_record(item, "quote_empty"))
                continue
            if len(quote) > MAX_QUOTE_CHARS:
                counts["dropped_quote"] += 1
                dropped.append(_drop_record(item, "quote_too_long"))
                continue
            counts["quotes_total"] += 1
            if quote not in draft_text:
                counts["dropped_quote"] += 1
                dropped.append(_drop_record(item, "quote_not_verbatim"))
                continue
            counts["quotes_verbatim"] += 1
            loc = locate_occurrence(text, item.get("occurrence") or 1,
                                    draft_text)
            if loc is None:
                counts["dropped_span"] += 1
                dropped.append(_drop_record(item, "text_not_found"))
                continue
            counts["text_located"] += 1
            if loc.get("span_status") == "occurrence":
                counts["occurrence_exact"] += 1
            else:
                counts["occurrence_relocated"] += 1
            quote_pack = locate_quote(quote, loc.get("span"), draft_text)
            if quote_pack is None:      # 前面已判在原文，双保险
                counts["dropped_quote"] += 1
                dropped.append(_drop_record(item, "quote_not_verbatim"))
                continue
            row = _claim_row(item, loc, quote_pack)
            # AI 标 asserted 但证据里是传闻/猜测 →
            # 程序降级到报告层（只客观字面兜底，不改 text/quote/value）。
            if row.get("modality") == MODALITY_ASSERTED:
                hedge = detect_hedge_modality(row.get("text"),
                                              row.get("quote"))
                if hedge:
                    row["modality"] = hedge
                    row["modality_source"] = "hedge"
            row["layer"] = (LAYER_FACT
                            if row.get("modality") == MODALITY_ASSERTED
                            else LAYER_REPORT)
            row["value_grounded"] = (_value_in(row["value_text"], text)
                                     or _value_in(row["value_text"], quote))
            row["entity_text_grounded"] = bool(
                row["entity_text"] and _value_in(row["entity_text"], draft_text))
            if row["cause_text"]:
                row["cause_grounded"] = row["cause_text"] in draft_text
            located.append(row)

        # 实体落点先解析（去重/同轮冲突按解析后的实体归组），再分类。
        # subject_id 必须是 PC/NPC/item；
        # 值按属性解析到 place/item（relation 对象任意已登记实体）。
        for row in located:
            res = resolve_entity(index, row.get("subject_id_raw"),
                                 row.get("entity_text"), known_ids)
            subject_id = res.get("entity_id") or ""
            subject_type = entity_type_of(by_id, subject_id)
            subject_status = res.get("status") or ""
            if subject_id and subject_type and subject_type not in SUBJECT_TYPES:
                subject_status = "subject_type_invalid"
                subject_id = ""
            row["subject_id"] = subject_id
            row["subject_status"] = subject_status
            row["subject_type"] = subject_type
            row["entity_id"] = subject_id
            row["entity_status"] = subject_status
            row["entity_matches"] = list(res.get("matches") or [])
            if subject_id and subject_id in by_id:
                row["entity_name"] = _text(
                    by_id[subject_id].get("name"), MAX_ENTITY_TEXT_CHARS)
                row["entity_type"] = subject_type
            else:
                row["entity_name"] = ""
                row["entity_type"] = subject_type
            vres = resolve_value_entity(by_id, row.get("value_entity_id_raw"),
                                        row.get("value_text"),
                                        row.get("attribute") or "")
            row["value_entity_id"] = vres.get("value_entity_id") or ""
            row["value_entity_status"] = vres.get("value_entity_status") or ""
            row["value_entity_type"] = vres.get("value_entity_type") or ""
            row["value_entity_names"] = list(
                vres.get("value_entity_names") or [])
            row["value_entity_matches"] = list(
                vres.get("value_entity_matches") or [])
            row["value_entity_name"] = (row["value_entity_names"][0]
                                        if row["value_entity_names"] else "")

        # 同一 (实体, 属性, 值) 只留第一条；再按上限截断
        prior_values: dict[tuple, list[str]] = {}
        seen: set[tuple] = set()
        kept: list[dict] = []
        for row in located:
            ent_key = (row.get("entity_id")
                       or _text(row.get("entity_text"), MAX_ENTITY_TEXT_CHARS))
            # 去重键优先用值实体编号（ID 语言）；没有编号才退回值文本。
            # 事实层与报告层分开去重（同一句既是
            # 事实又有传闻保留时，不能互相吃掉）。
            layer = row.get("layer") or LAYER_FACT
            if row.get("value_entity_id"):
                vkey = "id:" + row["value_entity_id"]
            else:
                vkey = "text:" + _cmp(row.get("value_text") or "")
            key = (layer, ent_key, row.get("attribute") or "", vkey)
            if key in seen:
                counts["duplicates"] += 1
                continue
            seen.add(key)
            row["intra_round_conflict"] = False
            if layer == LAYER_FACT:
                gkey = (ent_key, row.get("attribute") or "")
                prev = prior_values.setdefault(gkey, [])
                # 同轮不同值只在单值属性上报冲突（location；subject=item 的
                # possession）；relation/status 多值，不制造同轮假冲突。
                single_valued = (
                    row.get("attribute") == ATTR_LOCATION
                    or (row.get("attribute") == ATTR_POSSESSION
                        and row.get("subject_type") == "item"))
                row["intra_round_conflict"] = (single_valued
                                               and any(v != vkey for v in prev))
                prev.append(vkey)
            kept.append(row)
        if len(kept) > MAX_CLAIMS:
            counts["truncated"] = len(kept) - MAX_CLAIMS
            kept = kept[:MAX_CLAIMS]

        # 分类（只报告，不修）；非 asserted 由 classify_claim 分流到报告层。
        for row in kept:
            classify_claim(row, by_entity)

        # 事实层/报告层分流。
        # · report["claims"] 只放 asserted——既有下游（claim_to_entry /
        #   adjudication / claim gate / location_authority / fact_commit change）
        #   只读这个列表，所以传闻/不确定/否定/假设不物化、不裁决、不覆盖事实；
        # · report["report_claims"] 只放其余模态（报告/传闻层，审计可见）；
        # · claim_id 只给 asserted（保持既有物化编号口径），报告层用 report_id。
        asserted_kept = [r for r in kept
                         if (r.get("layer") or LAYER_FACT) == LAYER_FACT]
        report_kept = [r for r in kept
                       if (r.get("layer") or LAYER_FACT) == LAYER_REPORT]
        for _idx, _row in enumerate(asserted_kept, start=1):
            _row["claim_id"] = claim_id_for(r, _idx)
        for _idx, _row in enumerate(report_kept, start=1):
            _row["report_id"] = f"rpt_r{int(r or 0)}_{_idx:02d}"

        summary = _summarize(kept, counts)
        counts = summary["counts"]
        parsed_n = counts["parsed"]
        located_n = counts["text_located"]
        exact_n = counts["occurrence_exact"]
        quotes_n = counts["quotes_total"]
        kept_n = len(kept)
        kept_verbatim_n = sum(1 for row in kept
                              if row.get("quote")
                              and row.get("quote") in draft_text)
        report["claims"] = asserted_kept
        report["report_claims"] = report_kept
        report["dropped"] = dropped[:MAX_DROPPED_RECORDS]
        report["counts"] = counts
        report["attributes"] = summary["attributes"]
        report["flags"] = {
            "value_ungrounded": counts["value_ungrounded"],
            "entity_text_ungrounded": counts["entity_text_ungrounded"],
            "cause_ungrounded": counts["cause_ungrounded"],
            "quote_not_covering_text": counts["quote_not_covering_text"],
            "invalid_entity_id": counts["invalid_entity_id"],
            "entity_ambiguous": counts["entity_ambiguous"],
            "value_entity_resolved": counts["value_entity_resolved"],
            "value_entity_unresolved": counts["value_entity_unresolved"],
            "value_entity_type_invalid":
                counts["value_entity_type_invalid"],
            "subject_type_invalid": counts["subject_type_invalid"],
            "value_is_description": counts["value_is_description"],
            "reported": counts["modality_reported"],
            "uncertain": counts["modality_uncertain"],
            "negated": counts["modality_negated"],
            "hypothetical": counts["modality_hypothetical"],
            "modality_downgraded": counts["modality_downgraded"],
        }
        report["rates"] = {
            "span_locate": round(located_n / parsed_n, 4) if parsed_n else 1.0,
            "occurrence_exact": round(exact_n / located_n, 4)
            if located_n else 1.0,
            "quote_verbatim": round(counts["quotes_verbatim"] / quotes_n, 4)
            if quotes_n else 1.0,
            "quote_verbatim_kept": (round(kept_verbatim_n / kept_n, 4)
                                    if kept_n else 1.0),
        }
        report["conflicts"] = [
            {"subject_id": row.get("subject_id"),
             "entity_id": row.get("entity_id"),
             "entity_text": row.get("entity_text"),
             "attribute": row.get("attribute"),
             "value_text": row.get("value_text"),
             "value": row.get("value"),
             "value_entity_id": row.get("value_entity_id"),
             "text": row.get("text"),
             "quote": row.get("quote"),
             "cause_text": row.get("cause_text"),
             "modality": row.get("modality") or MODALITY_ASSERTED,
             "intra_round_conflict": bool(row.get("intra_round_conflict")),
             "old_entries": list(row.get("old_entries") or []),
             "confidence": row.get("confidence")}
            for row in asserted_kept if row.get("class") == CLS_CONFLICT]

        trace("extract", json.dumps({
            "round": r, "parsed": parsed_n, "kept": counts["kept"],
            "span_located": located_n,
            "dropped_span": counts["dropped_span"],
            "dropped_quote": counts["dropped_quote"],
            "supported": counts["supported"], "new": counts["new"],
            "conflict": counts["conflict"],
            "unsupported": counts["unsupported"],
            "asserted": counts["asserted_kept"],
            "report": counts["report_kept"],
            "reported": counts["modality_reported"],
            "uncertain": counts["modality_uncertain"],
            "value_entity_resolved": counts["value_entity_resolved"],
            "value_entity_unresolved": counts["value_entity_unresolved"],
            "span_locate": report["rates"]["span_locate"],
            "quote_verbatim": report["rates"]["quote_verbatim"],
            "error": report["error"],
        }, ensure_ascii=False))

    except Exception as e:      # noqa: BLE001 - 旁路绝不阻断本轮
        report["error"] = f"{type(e).__name__}: {e}"
        trace("warn", f"round={r} claim 异常（{type(e).__name__}: {e}），本轮跳过")
    finally:
        if save:
            try:
                _save_report(state, report, builder=builder)
            except Exception as e:      # noqa: BLE001 - 报告落盘失败不影响本轮
                report["report_error"] = f"{type(e).__name__}: {e}"
                trace("warn", f"round={r} claim 报告落盘失败"
                              f"（{type(e).__name__}: {e}）")
    return report


# ============================================================
# 接线：pre_persist 阶段钩子（order=2.1：实体扫描 2.0 之后、LocationAuthority
# 2.15 之前）
# ============================================================
def _begin_pre_persist_builder(ctx):
    """pre_persist 钩子在提案作用域内按需创建 hook builder；否则 None。

    开关 0 / 无提案作用域 / ctx 无 gateway 访问口 / 创建失败 → None（钩子走
    旧直接路径，开关法）。builder 的 tool/intent/writer 由 gateway 按钩子口径
    生成（``hook__entity_claim__pre_persist``），与同轮工具提案共用同一作用域。
    """
    gateway = getattr(ctx, "gateway", None)
    begin = getattr(gateway, "begin_hook_proposal", None)
    if not callable(begin):
        return None
    try:
        return begin(module=MODULE_NAME, hook="pre_persist")
    except Exception:      # noqa: BLE001 - 建不了 → 旧路径
        return None


async def entity_claim_hook(ctx):
    """阶段钩子：KP 终稿后抽实体 claim（开关 ENTITY_CLAIM_ENABLED）。

    触发门：开关开 ∧ 非 OOC 轮 ∧ 正文非空且非 // 场外回应 ∧ round_no>0。
    关态一次判断直接返回——零 LLM、零状态写入、零 trace（开关法）。
    提案作用域内按需创建 hook builder 并绑定执行：报告 rounds/last 只经
    builder；有 ops 才追加 system_record 并收口登记。开关 0 / 无作用域 /
    无 gateway 访问口走旧直接路径。任何失败只 trace 一条 warn，不向上抛、
    不改叙事（有序度）。只读 ``ctx.round_text``（KP 终稿）；**不读
    ctx.player_input**。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False):
        return
    draft = str(getattr(ctx, "round_text", "") or "")
    if not draft.strip() or draft.lstrip().startswith("//"):
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)
    if round_no <= 0:
        return

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    rep = {}
    builder = _begin_pre_persist_builder(ctx)
    try:
        if builder is None:
            rep = await run_claim(state, draft, round_no,
                                  llm=getattr(ctx, "llm", None),
                                  bus=getattr(ctx, "bus", None))
        else:
            with tool_proposal.bind_builder(builder):
                rep = await run_claim(state, draft, round_no,
                                      llm=getattr(ctx, "llm", None),
                                      bus=getattr(ctx, "bus", None),
                                      builder=builder)
            if builder.ops:
                # 有 ops：程序侧 system_record 证据 + 登记进同一作用域
                builder.add_system_record()
                ctx.gateway.finish_hook_proposal(builder)
    except Exception as e:      # noqa: BLE001 - 旁路绝不阻断本轮
        trace("warn", f"round={round_no} entity_claim 异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")
    finally:
        try:
            ctx.llm_calls = int(getattr(ctx, "llm_calls", 0) or 0) \
                + int((rep or {}).get("llm_calls") or 0)
        except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
            pass
