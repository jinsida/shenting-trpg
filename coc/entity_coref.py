# -*- coding: utf-8 -*-
"""Entity/Coref 单阶段实体抽取与指代
=================================================================

定位
----
把「实体抽取 + 代词/多称呼指向同一实体」收成**一次 LLM 调用**，作为 Stage 1
的旁路读数：输入【用户本轮话】+【KP 终稿】+ 当前实体索引（name/alias/type/id），
一次调用产出 ``mentions[]``；每条带 text/span/type/entity_id/alias_of/
confidence/evidence/antecedent_text/unresolved/ambiguous。**本模块只产报告，
不注册实体、不写条目、不改坐标、不改正文、不接落册。**

程序校验
----------------------
1. ``span`` 必须能在原文定位，否则丢弃；定位不到时程序再按 ``text`` 在原文里
   找一次（只改位置，不改称呼），最终仍定位不到 → 丢弃并记 ``dropped_span``。
2. ``entity_id`` 必须在当前实体索引里存在，否则**降级为 unresolved**（清空
   ``entity_id``，原值留 ``entity_id_raw`` 供审计）。
3. 代词/描写式指称（type=pronoun/description）必须给 ``antecedent_text`` 或
   ``entity_id``；两者都没有 → 程序落 ``unresolved``（不猜）。
4. 多候选 → 尊重 AI 的 ``ambiguous:true``，不绑定、不猜；候选可由 ``alias_of``
   /``antecedent_text`` 解析出多 id 时也落 ``ambiguous``。
5. 同一实体的多个称呼：AI 给同一个 ``entity_id``，或后一个称呼通过
   ``alias_of``（已有实体的规范名）解析回同一个 id，报告按实体汇总
   ``entity_texts`` / ``multi_text_entities`` 供验收。

不写库
------
全文件零 ``create_entity`` / ``add_entry`` / ``update_entity`` / ``set_placement``
调用；唯一写入面是自有报告类型 ``state.typed_data.entity_coref``（last/rounds）。
``run_coref(save=False)`` 供测试/离线复核——连报告也不写。两阶段提案：提案
作用域内按需创建 hook builder（``gateway.begin_hook_proposal(module="entity_coref",
hook="pre_persist")``），``bind_builder`` 执行，报告 rounds/last 读写只经 builder，
有 ops 才追加 ``system_record`` 并 ``finish_hook_proposal`` 收口；无 builder /
开关 0 走旧直接路径（``TOOL_TWO_PHASE_ENABLED`` 缺省 0）。

接线（pre_persist 1.3）
-----------------------
经 ``coc/default_services.build_stage_hooks()`` 装配
``("pre_persist", entity_coref_hook, 1.3)``，排在候选归属 1.4、回检 AI 1.5
之前。开关 ``config.ENTITY_COREF_ENABLED`` 缺省 **0**；关态钩子首行返回：
零 LLM、零状态写入、零 trace（开关法：可禁用验证）。

一次 LLM
--------
一次 LLM 调用：本模块**只发一次** ``stream_chat``，JSON 不通过
不重发（与 entity_intake/entity_scan 的「重发 1 次」不同）；失败只落报告、
不阻断本轮、不重试循环（有序度）。

宪法依据
--------
· 分工原则：程序管客观是否——span 是否落在原文、entity_id 是否存在、名字/别名
  是否字面命中，都是程序事实；「这个称呼指谁、是不是同一实体、有没有先行词」
  整条交给 AI，程序只做合法性校验与报告汇总。
· AI 判断权保留：程序不预判、不接管、不兜底选先行词；AI 没给/给空/给集外 id
  → unresolved/ambiguous，程序不替它挑一个；alias_of/antecedent_text 能字面
  解析到已登记实体时只做客观映射，不生成新的指认。
· 盲 AI 原则：提示词只讲职责 / 看到的材料 / 输出规范；不提系统、程序、模块、
  下游处理；AI 只输出叙事标注与实体编号，不接收内部状态字段。
· 有序度：LLM 超时 / JSON 坏 / 单条残缺 / 索引读取失败 → 只记报告，不抛、
  不断轮；单轮最多一次调用，不重试循环。
· 剃刀原理：只建「一次抽取+指代 → 程序校验 → 报告」一条链；不改 KP 提示、
  不改 entity_scan/entity_intake 落册路径、不新增工具、不加 ctx 槽位。
· 开关法：``ENTITY_COREF_ENABLED`` 缺省 0；关态与不启用本钩子时逐项相同。

"""
from __future__ import annotations

import asyncio
import json
import re
import time

import config  # noqa: E402  （开关 ENTITY_COREF_ENABLED 运行时读——测试可 patch）
from coc import entity_scan as _entity_scan  # noqa: E402  （已知名单单源，只读）
from engine import tool_proposal  # noqa: E402  （pre_persist 钩子提案 builder 绑定）
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先，多实例不串台）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402

MODULE_NAME = "entity_coref"
STATE_TYPE = "entity_coref"         # 报告落点（扩展类型，register_type 幂等）
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
KEEP_ROUNDS = 20                    # 报告保留轮数（与 entity_intake/entity_scan 同口径）

# ---- 原文来源（span 坐标系：两个来源各自独立）----
SOURCE_INPUT = "input"
SOURCE_DRAFT = "draft"
SOURCES = (SOURCE_INPUT, SOURCE_DRAFT)

# ---- type 枚举 ----
TYPE_PERSON, TYPE_NPC = "person", "npc"
TYPE_PLACE, TYPE_ITEM, TYPE_ORG = "place", "item", "org"
TYPE_PRONOUN, TYPE_DESCRIPTION = "pronoun", "description"
TYPE_UNKNOWN = "unknown"
TYPES = (TYPE_PERSON, TYPE_NPC, TYPE_PLACE, TYPE_ITEM, TYPE_ORG,
         TYPE_PRONOUN, TYPE_DESCRIPTION, TYPE_UNKNOWN)
REFERENCE_TYPES = (TYPE_PRONOUN, TYPE_DESCRIPTION)
TYPE_ALIASES = {
    "person": TYPE_PERSON, "人物": TYPE_PERSON, "人": TYPE_PERSON,
    "character": TYPE_PERSON, "角色": TYPE_PERSON,
    "npc": TYPE_NPC,
    "place": TYPE_PLACE, "location": TYPE_PLACE, "地点": TYPE_PLACE,
    "场景": TYPE_PLACE,
    "item": TYPE_ITEM, "object": TYPE_ITEM, "物品": TYPE_ITEM,
    "道具": TYPE_ITEM,
    "org": TYPE_ORG, "organization": TYPE_ORG, "organisation": TYPE_ORG,
    "组织": TYPE_ORG, "团体": TYPE_ORG, "机构": TYPE_ORG,
    "pronoun": TYPE_PRONOUN, "代词": TYPE_PRONOUN, "指代": TYPE_PRONOUN,
    "description": TYPE_DESCRIPTION, "描述": TYPE_DESCRIPTION,
    "描写": TYPE_DESCRIPTION, "指称": TYPE_DESCRIPTION,
    "unknown": TYPE_UNKNOWN, "": TYPE_UNKNOWN, "其他": TYPE_UNKNOWN,
}

# ---- 状态（报告面；与两个 AI 布尔旗标分开记）----
ST_BOUND = "bound"
ST_NEW = "new_entity"
ST_UNRESOLVED = "unresolved"
ST_AMBIGUOUS = "ambiguous"
STATUSES = (ST_BOUND, ST_NEW, ST_UNRESOLVED, ST_AMBIGUOUS)

# ---- 上限（防 prompt / 报告无限膨胀）----
MAX_INPUT_CHARS = 4000
MAX_DRAFT_CHARS = 6000
MAX_INDEX_ENTITIES = 120
MAX_MENTIONS = 40
MAX_MENTION_CHARS = 120
MAX_FIELD_CHARS = 60
MAX_EVIDENCE_CHARS = 200
MAX_ID_CHARS = 80

# ---- LLM 调用参数（一轮一次；JSON 不通过不重发）----
AI_TEMPERATURE = 0.0
AI_MAX_TOKENS = 1800
AI_TIMEOUT = 30.0

# 称呼两端常带的引号/括号/句读（只用于定位时剥两端，不改写原报告 text）
_TRIM_CHARS = (" \t\r\n\u3000「」『』“”\"'‘’《》〈〉()（）[]【】{}"
               ",，.。;；:：!！?？、…—-–")
_WS_RE = re.compile(r"\s+")


# ============================================================
# 开关 / LLM 句柄（与 entity_intake / reference_resolver 同款）
# ============================================================
def enabled() -> bool:
    """开关：ENTITY_COREF_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "ENTITY_COREF_ENABLED", False))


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
def _text(value, limit: int = MAX_FIELD_CHARS) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _norm_name(text) -> str:
    """名字/别名显示归一（单源 = entity_scan.normalize_mention）。"""
    try:
        s = _entity_scan.normalize_mention(str(text or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        s = str(text or "").strip()
    return _WS_RE.sub("", s)


def _cmp_key(text) -> str:
    """比较 key：归一 + 去全部标点/空白（不改写原文，只用于字面比对）。"""
    s = _norm_name(text)
    return "".join(ch for ch in s if ch not in _TRIM_CHARS).casefold()


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on",
                                          "是", "真", "对")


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


def _parse_span(value):
    """LLM span → [start,end)；非法/缺省 → None（交给程序按 text 重定位）。"""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    if isinstance(value[0], bool) or isinstance(value[1], bool):
        return None
    try:
        start, end = int(value[0]), int(value[1])
    except (TypeError, ValueError):
        return None
    if start < 0 or end <= start:
        return None
    return [start, end]


def _normalize_type(value) -> str:
    raw = str(value or "").strip().lower()
    return TYPE_ALIASES.get(raw, TYPE_UNKNOWN)


def parse_mentions(raw: str) -> tuple[list[dict], str, int]:
    """解析 LLM 原文 → (mentions, error, dropped_text)。

    只做格式解析与字段归一；不做 span/entity_id 校验（见 ``validate_mention``）。
    单条非 dict / text 为空 / text 超长 → 丢弃该条（不猜、不补造）。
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
    items = data.get("mentions")
    if not isinstance(items, list):
        return [], "mentions_not_list", 0
    out: list[dict] = []
    dropped = 0
    for item in items:
        if not isinstance(item, dict):
            dropped += 1
            continue
        text = _text(item.get("text"), MAX_MENTION_CHARS + 1)
        if not text or len(text) > MAX_MENTION_CHARS:
            dropped += 1
            continue
        out.append({
            "text": text,
            "span_raw": _parse_span(item.get("span")),
            "type": _normalize_type(item.get("type")),
            "entity_id_raw": _text(item.get("entity_id"), MAX_ID_CHARS),
            "alias_of": _text(item.get("alias_of"), MAX_FIELD_CHARS),
            "confidence": _clamp_confidence(item.get("confidence")),
            "evidence": _text(item.get("evidence"), MAX_EVIDENCE_CHARS),
            "antecedent_text": _text(item.get("antecedent_text"),
                                     MAX_FIELD_CHARS),
            "unresolved": _as_bool(item.get("unresolved")),
            "ambiguous": _as_bool(item.get("ambiguous")),
        })
    return out, "", dropped


# ============================================================
# 实体索引（只读：name/alias/type/id）
# ============================================================
def build_entity_index(state) -> dict:
    """读当前实体索引 → ``{index, total, truncated, error}``。

    index 元素 ``{id, name, type, aliases}``；只读 state，不建索引表、不写。
    坏档/读失败 → 空索引 + error（有序度：不为读失败制造新故障）。
    """
    if state is None:
        return {"index": [], "total": 0, "truncated": False,
                "error": "state_none"}
    error = ""
    try:
        known = _entity_scan.known_entities(state)
    except Exception as e:      # noqa: BLE001 - 只读防呆
        return {"index": [], "total": 0, "truncated": False,
                "error": f"known_entities:{type(e).__name__}: {e}"}
    types: dict[str, str] = {}
    try:
        for ent in state.list_entities(only_world=False) or []:
            if not isinstance(ent, dict):
                continue
            eid = _text(ent.get("id"), MAX_ID_CHARS)
            if eid:
                types[eid] = _text(ent.get("type"), 40) or TYPE_UNKNOWN
    except Exception as e:      # noqa: BLE001 - 类型读失败不影响名字/别名
        error = f"list_entities:{type(e).__name__}: {e}"

    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for ent in known or []:
        if not isinstance(ent, dict):
            continue
        eid = _text(ent.get("id"), MAX_ID_CHARS)
        name = _norm_name(ent.get("name"))
        if not eid or not name:
            continue
        sig = (eid, name)
        if sig in seen:
            continue
        seen.add(sig)
        aliases: list[str] = []
        for alias in ent.get("aliases") or []:
            a = _norm_name(alias)
            if a and a != name and a not in aliases:
                aliases.append(a)
        out.append({"id": eid, "name": name,
                    "type": types.get(eid, TYPE_UNKNOWN),
                    "aliases": aliases})
    total = len(out)
    truncated = total > MAX_INDEX_ENTITIES
    return {"index": out[:MAX_INDEX_ENTITIES], "total": total,
            "truncated": truncated, "error": error}


def resolve_exact(index: list[dict], text) -> dict:
    """把称呼/先行词按**字面**解析到已登记实体：唯一 → entity_id；多个 → matches。

    只做归一后的精确名/别名命中，不做子串、不做近义、不猜。
    """
    key = _cmp_key(text)
    if not key:
        return {"entity_id": "", "matches": []}
    ids: list[str] = []
    for ent in index or []:
        if not isinstance(ent, dict):
            continue
        keys = [_cmp_key(ent.get("name"))]
        keys.extend(_cmp_key(a) for a in (ent.get("aliases") or []))
        if key not in keys:
            continue
        eid = _text(ent.get("id"), MAX_ID_CHARS)
        if eid and eid not in ids:
            ids.append(eid)
    return {"entity_id": ids[0] if len(ids) == 1 else "", "matches": ids}


def resolve_ref(index: list[dict], ref) -> dict:
    """alias_of 解析：先认 entity_id 原值，再按规范名/别名精确命中。"""
    raw = _text(ref, MAX_ID_CHARS)
    if not raw:
        return {"entity_id": "", "matches": []}
    for ent in index or []:
        if isinstance(ent, dict) and _text(ent.get("id"), MAX_ID_CHARS) == raw:
            return {"entity_id": raw, "matches": [raw]}
    return resolve_exact(index, raw)


# ============================================================
# 提示词 / span 定位 / 校验
# ============================================================
SYSTEM_PROMPT = (
    "你是记录整理员。只做标注与指认：不写叙事、不改写原文、不决定剧情、"
    "不创造实体编号。\n"
    "材料里有两段原文（玩家发言、叙事正文）和一份已登记实体表。"
    "请找出两段原文里需要记下的提及：人物、地点、物品、组织，以及代词/"
    "描述式指称。对每一条，判断它指向实体表里的哪一个；指向表外的新事物时"
    "不要编造编号。\n"
    "输出一个 JSON 对象：{\"mentions\":[...]}，每条包含：\n"
    "  text —— 原文里出现的称呼本身，照原文逐字摘出，不改写、不补全、不合并；\n"
    "  span —— [start,end) 字符下标（从 0 起、end 不含）；以它所在的那段原文"
    "为准；两段都有这个称呼时用【叙事正文】的下标；\n"
    "  type —— person（人）/ npc（非玩家角色）/ place（地点）/ item（物品）/ "
    "org（组织）/ pronoun（代词）/ description（描写式指称）/ unknown；\n"
    "  entity_id —— 这个称呼指向的已登记实体编号（照抄实体表；没有就空字符串）；\n"
    "  alias_of —— 如果这个称呼是实体表里某个已有实体的另一种叫法，"
    "填那个实体的规范名；否则空字符串；新实体两项都空；\n"
    "  confidence —— 0 到 1 的数字；\n"
    "  evidence —— 支撑这条判断的原文片段（照抄）；\n"
    "  antecedent_text —— 代词/描述式指称指向的原文称呼或已登记名；没有就空；\n"
    "  unresolved —— 找不到先行词/无法确定指向时 true，否则 false；\n"
    "  ambiguous —— 多个已登记实体都说得通时 true，否则 false。\n"
    "规则：\n"
    "1. 同一实体的多个称呼要指向同一个 entity_id（例如「铜钥匙」和「那把铜钥匙」"
    "都填 item_1，或后者 alias_of 填「铜钥匙」）。\n"
    "2. 代词/描述式指称（他/她/它/他们/那个男人/那条船/那封信…）必须给 "
    "antecedent_text 或 entity_id；两者都没有时 unresolved 为 true。\n"
    "3. 找不到先行词 → unresolved:true；多个实体都说得通 → ambiguous:true，"
    "此时 entity_id 留空，不要猜。\n"
    "4. 实体表里没有的新人名/新地名/新物品：entity_id 与 alias_of 都留空，"
    "unresolved 与 ambiguous 都为 false。\n"
    "5. 最多 40 条；没有就输出 {\"mentions\":[]}。\n"
    "只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"
)


def _render_index(index: list[dict]) -> str:
    lines: list[str] = []
    for ent in index or []:
        parts = [f"编号：{ent.get('id', '')}",
                 f"类型：{ent.get('type', TYPE_UNKNOWN)}",
                 f"名字：{ent.get('name', '')}"]
        aliases = list(ent.get("aliases") or [])
        if aliases:
            parts.append("别名：" + "、".join(aliases))
        lines.append("- " + "｜".join(parts))
    return "\n".join(lines) if lines else "（空）"


def build_messages(player_input, draft, index: list[dict]) -> list[dict]:
    """构造一次调用的消息（system + user）；纯函数，无副作用。"""
    user = (f"【玩家发言】\n{str(player_input or '') or '（空）'}\n\n"
            f"【叙事正文】\n{str(draft or '') or '（空）'}\n\n"
            f"【已登记实体表】\n{_render_index(index)}")
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


def _locate_text(text: str, blob: str):
    """在原文里定位 text（先逐字、再剥两端、再去空白）；找不到 → None。"""
    if not text or not blob:
        return None
    idx = blob.find(text)
    if idx >= 0:
        return [idx, idx + len(text)]
    stripped = text.strip(_TRIM_CHARS).strip()
    if stripped and stripped != text:
        idx = blob.find(stripped)
        if idx >= 0:
            return [idx, idx + len(stripped)]
    compact = _WS_RE.sub("", text)
    if compact and compact != text:
        idx = blob.find(compact)
        if idx >= 0:
            return [idx, idx + len(compact)]
    return None


def _slice_matches(blob: str, span, text: str) -> bool:
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return False
    start, end = int(span[0]), int(span[1])
    if start < 0 or end <= start or end > len(blob or ""):
        return False
    return (blob or "")[start:end] == text


def locate_span(text: str, span, input_text: str, draft_text: str) -> dict | None:
    """span 校验/重定位。

    ① AI 给的 span 能在某一来源里逐字切出 text → 采用（status="ai"）；
    ② 否则按 text 在原文里找一次 → 采用（status="relocated"）；
    ③ 都找不到 → None（调用方丢弃并记 dropped_span）。
    两个来源都命中时优先【叙事正文】（KP 终稿）。
    """
    for source, blob in ((SOURCE_DRAFT, draft_text),
                         (SOURCE_INPUT, input_text)):
        if _slice_matches(blob, span, text):
            return {"span": [int(span[0]), int(span[1])],
                    "source": source, "span_status": "ai",
                    "span_text": text}
    for source, blob in ((SOURCE_DRAFT, draft_text),
                         (SOURCE_INPUT, input_text)):
        found = _locate_text(text, blob)
        if found is not None:
            return {"span": found, "source": source,
                    "span_status": "relocated",
                    "span_text": blob[found[0]:found[1]]}
    return None


def _evidence_grounded(evidence: str, input_text: str, draft_text: str) -> bool:
    if not evidence:
        return False
    for blob in (draft_text, input_text):
        if blob and evidence in blob:
            return True
    compact = _WS_RE.sub("", evidence)
    for blob in (draft_text, input_text):
        if compact and compact in _WS_RE.sub("", blob or ""):
            return True
    return False


def validate_mention(row: dict, index: list[dict],
                     by_id: dict[str, dict]) -> dict:
    """程序校验一条 mention（span 校验在调用方已完成）。

    只做客观是否：entity_id 是否存在、alias_of/antecedent_text 能否字面解析、
    代词/描写式指称有没有指认、多候选是否 ambiguous；**不替 AI 选先行词**。
    """
    notes: list[str] = []
    raw_id = _text(row.get("entity_id_raw"), MAX_ID_CHARS)
    row["entity_id_raw"] = raw_id
    unresolved = bool(row.get("unresolved"))
    ambiguous = bool(row.get("ambiguous"))
    eid = ""
    invalid_id = False

    # ① entity_id 必须存在；不存在 → 降级 unresolved（不拿 alias_of 抢救）
    if raw_id:
        if raw_id in by_id:
            eid = raw_id
        else:
            invalid_id = True
            row["invalid_entity_id"] = raw_id
            unresolved = True
            notes.append("entity_id_not_found")

    # ② alias_of 字面解析（AI 已指认「这是某已有实体的另一种叫法」）
    alias_id = ""
    alias_matches: list[str] = []
    alias = _text(row.get("alias_of"), MAX_FIELD_CHARS)
    if alias and not invalid_id:
        hit = resolve_ref(index, alias)
        alias_matches = list(hit.get("matches") or [])
        alias_id = _text(hit.get("entity_id"), MAX_ID_CHARS)
        row["alias_of_entity_id"] = alias_id
        row["alias_of_status"] = ("resolved" if alias_id else
                                  "ambiguous" if len(alias_matches) > 1 else
                                  "unresolved")
    elif alias:
        row["alias_of_status"] = "skipped_invalid_entity_id"

    # ③ antecedent_text 字面解析（只认已登记名/别名的精确命中）
    ant = _text(row.get("antecedent_text"), MAX_FIELD_CHARS)
    ant_id = ""
    ant_matches: list[str] = []
    if ant and not invalid_id:
        hit = resolve_exact(index, ant)
        ant_matches = list(hit.get("matches") or [])
        ant_id = _text(hit.get("entity_id"), MAX_ID_CHARS)
        row["antecedent_entity_id"] = ant_id
        row["antecedent_status"] = ("resolved" if ant_id else
                                    "ambiguous" if len(ant_matches) > 1 else
                                    "unresolved")
    elif ant:
        row["antecedent_status"] = "skipped_invalid_entity_id"

    # ④ 多候选 / 两处指认互相冲突 → ambiguous，不绑定
    if not invalid_id:
        if len(set(alias_matches)) > 1:
            ambiguous = True
            notes.append("alias_of_multiple_candidates")
        if len(set(ant_matches)) > 1:
            ambiguous = True
            notes.append("antecedent_multiple_candidates")
        if not ambiguous:
            if not eid and alias_id:
                eid = alias_id
                row["bound_by"] = "alias_of"
            if not eid and ant_id:
                eid = ant_id
                row["bound_by"] = "antecedent"
            if eid and alias_id and alias_id != eid:
                ambiguous = True
                notes.append("alias_entity_conflict")
            if eid and ant_id and ant_id != eid:
                ambiguous = True
                notes.append("antecedent_entity_conflict")

    # ⑤ 代词/描写式指称：必须给 antecedent_text 或 entity_id；
    #    alias_of 不算（它是「另一种叫法」的字段，不是先行词）。只给 alias_of
    #    的代词/描写式 → unresolved，且不采用 alias_of 的绑定。
    is_reference = row.get("type") in REFERENCE_TYPES
    if is_reference and not raw_id and not ant and not ambiguous:
        if eid and row.get("bound_by") == "alias_of":
            eid = ""
            row["bound_by"] = ""
            notes.append("alias_of_not_antecedent")
        unresolved = True
        notes.append("missing_antecedent")
    if is_reference and not eid and ant and not ant_id and not ambiguous:
        unresolved = True
        notes.append("antecedent_not_registered")

    # ⑥ alias_of 指向了「已有实体的另一种叫法」，但字面解析不到 → unresolved
    if alias and not eid and not alias_id and not ambiguous:
        unresolved = True
        notes.append("alias_of_unresolved")

    # ⑦ 状态判定（ambiguous 最高；entity_id 已存在 → bound）
    bound_by = row.get("bound_by", "")
    if invalid_id:
        status = ST_UNRESOLVED
        eid = ""
        unresolved = True
    elif ambiguous:
        status = ST_AMBIGUOUS
        eid = ""                         # 不猜：清空绑定，原值留 entity_id_raw
        unresolved = True if unresolved else False
    elif eid:
        status = ST_BOUND
        if unresolved:
            row["flag_conflict"] = "unresolved_but_entity_id_exists"
            notes.append("unresolved_flag_ignored_entity_id_exists")
    elif unresolved:
        status = ST_UNRESOLVED
    else:
        status = ST_NEW

    row["entity_id"] = eid
    row["status"] = status
    row["bound_by"] = bound_by if status == ST_BOUND else ""
    row["unresolved"] = bool(unresolved)
    row["ambiguous"] = bool(ambiguous)
    row["notes"] = notes
    row["reason"] = notes[0] if notes else ""
    if status == ST_BOUND and eid in by_id:
        row["entity_name"] = _text(by_id[eid].get("name"), MAX_FIELD_CHARS)
        row["entity_type"] = _text(by_id[eid].get("type"), 40) or TYPE_UNKNOWN
    else:
        row["entity_name"] = ""
        row["entity_type"] = ""
    return row


# ============================================================
# 报告落盘（本模块自有扩展类型；不碰 entity/entity_entry）
# ============================================================
def _ensure_type(state) -> None:
    state.register_type(
        STATE_TYPE, version=1,
        description="Entity/Coref 单阶段影子报告（last/rounds；只读审计）")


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
# 一轮：一次 LLM → 解析 → spot 校验 → 报告
# ============================================================
def _summarize(rows: list[dict], counts: dict) -> dict:
    """按 kept 行汇总状态/旗标/实体聚合；counts 里的定位计数由调用方维护。"""
    counts = dict(counts)
    counts.update({
        "kept": len(rows),
        "bound": sum(1 for r in rows if r.get("status") == ST_BOUND),
        "new_entity": sum(1 for r in rows if r.get("status") == ST_NEW),
        "unresolved": sum(1 for r in rows if r.get("status") == ST_UNRESOLVED),
        "ambiguous": sum(1 for r in rows if r.get("status") == ST_AMBIGUOUS),
        "flag_unresolved": sum(1 for r in rows if r.get("unresolved")),
        "flag_ambiguous": sum(1 for r in rows if r.get("ambiguous")),
        "invalid_entity_id": sum(1 for r in rows if r.get("invalid_entity_id")),
        "alias_mentions": sum(1 for r in rows if r.get("alias_of")),
        "alias_bound": sum(1 for r in rows if r.get("bound_by") == "alias_of"),
        "antecedent_mentions": sum(1 for r in rows
                                   if r.get("antecedent_text")),
        "antecedent_bound": sum(1 for r in rows
                                if r.get("bound_by") == "antecedent"),
        "reference_mentions": sum(1 for r in rows
                                  if r.get("type") in REFERENCE_TYPES),
        "reference_bound": sum(1 for r in rows
                               if r.get("type") in REFERENCE_TYPES
                               and r.get("status") == ST_BOUND),
        "evidence_ungrounded": sum(1 for r in rows
                                   if r.get("evidence")
                                   and not r.get("evidence_grounded")),
    })
    entity_texts: dict[str, list[str]] = {}
    entity_names: dict[str, str] = {}
    for row in rows:
        eid = row.get("entity_id") or ""
        if row.get("status") != ST_BOUND or not eid:
            continue
        texts = entity_texts.setdefault(eid, [])
        if row.get("text") not in texts:
            texts.append(row.get("text"))
        entity_names.setdefault(eid, row.get("entity_name") or "")
    multi = [{"entity_id": eid, "entity_name": entity_names.get(eid, ""),
              "texts": texts}
             for eid, texts in entity_texts.items() if len(texts) > 1]
    counts["distinct_bound_entities"] = len(entity_texts)
    counts["multi_text_entities"] = len(multi)
    return {"counts": counts, "entity_texts": entity_texts,
            "multi_text_entities": multi,
            "bound_entity_ids": list(entity_texts.keys())}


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


async def run_coref(state, player_input, draft, round_no: int = 0,
                    llm=None, bus=None, save: bool = True,
                    builder=None) -> dict:
    """跑一轮 Entity/Coref；返回报告 dict，永不抛异常。

    ``save=True`` 时只落 ``state.typed_data.entity_coref``（本模块唯一写入面）；
    ``save=False`` 供测试/离线复核。两条路径都不注册实体、不写条目、不改坐标。
    ``builder``（pre_persist 钩子提案）非 None 时，报告 rounds/last 的读写
    只经 builder；None 走旧直接路径。
    """
    r = int(round_no or 0)
    input_text = "" if str(player_input or "").strip() in ("", "__START__") \
        else str(player_input or "")[:MAX_INPUT_CHARS]
    draft_text = str(draft or "")[:MAX_DRAFT_CHARS]
    report: dict = {
        "round": r, "input_len": len(input_text), "draft_len": len(draft_text),
        "mentions": [], "counts": {}, "flags": {}, "rates": {},
        "alias": {}, "antecedent": {}, "entity_texts": {},
        "multi_text_entities": [], "bound_entity_ids": [],
        "index_count": 0, "index_total": 0, "index_truncated": False,
        "index_error": "", "error": "", "parse_error": "",
        "llm_calls": 0,
    }

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        if not input_text.strip() and not draft_text.strip():
            report["skipped"] = "empty_text"
            report["counts"] = {"parsed": 0, "kept": 0}
            report["rates"] = {"span_locate": 1.0, "ai_span": 1.0,
                               "ai_span_located": 1.0}
            return report

        index_pack = build_entity_index(state)
        index = list(index_pack.get("index") or [])
        by_id = {e["id"]: e for e in index if e.get("id")}
        report["index_count"] = len(index)
        report["index_total"] = int(index_pack.get("total") or 0)
        report["index_truncated"] = bool(index_pack.get("truncated"))
        report["index_error"] = str(index_pack.get("error") or "")

        call_llm = _llm_handle(llm)
        if call_llm is None:
            report["error"] = "no_llm"
            report.update(_summarize([], {"parsed": 0, "span_located": 0,
                                          "dropped_span": 0, "dropped_text": 0,
                                          "duplicates": 0, "truncated": 0,
                                          "ai_span": 0, "relocated": 0}))
            report["rates"] = {"span_locate": 1.0, "ai_span": 1.0,
                               "ai_span_located": 1.0}
            trace("warn", f"round={r} 无 llm 实例，本轮跳过")
            return report
        if hasattr(call_llm, "fork"):
            call_llm = call_llm.fork()

        messages = build_messages(input_text, draft_text, index)
        t0 = time.monotonic()
        report["llm_calls"] = 1
        try:
            raw = await asyncio.wait_for(_call_llm(call_llm, messages),
                                         timeout=AI_TIMEOUT)
        except asyncio.TimeoutError:
            report["error"] = "timeout"
            raw = ""
            trace("warn", f"round={r} coref 超时（{AI_TIMEOUT}s）")
        except Exception as e:      # noqa: BLE001 - 失败不阻断本轮
            report["error"] = f"llm_exception:{type(e).__name__}: {e}"
            raw = ""
            trace("warn", f"round={r} coref 异常（{type(e).__name__}: {e}）")
        report["latency_ms"] = int((time.monotonic() - t0) * 1000)

        parsed, parse_error, dropped_text = parse_mentions(raw)
        report["parse_error"] = parse_error
        if parse_error and not report["error"]:
            report["error"] = parse_error
        counts = {"parsed": len(parsed), "span_located": 0,
                  "dropped_span": 0, "dropped_text": dropped_text,
                  "duplicates": 0, "truncated": 0,
                  "ai_span": 0, "relocated": 0}
        located_rows: list[dict] = []
        for item in parsed:
            loc = locate_span(item.get("text"), item.get("span_raw"),
                              input_text, draft_text)
            if loc is None:
                counts["dropped_span"] += 1
                continue
            counts["span_located"] += 1
            if loc.get("span_status") == "ai":
                counts["ai_span"] += 1
            else:
                counts["relocated"] += 1
            row = dict(item)
            row.pop("span_raw", None)
            row.update({
                "span": loc["span"], "source": loc["source"],
                "span_status": loc["span_status"],
                "span_text": loc.get("span_text", ""),
                "bound_by": "",
                "evidence_grounded": _evidence_grounded(
                    item.get("evidence"), input_text, draft_text),
                "notes": [], "reason": "",
            })
            located_rows.append(validate_mention(row, index, by_id))

        # 同一 (source,span,text) 只留第一条；状态计数按 kept 行算
        seen: set[tuple] = set()
        kept: list[dict] = []
        for row in located_rows:
            key = (row.get("source"), tuple(row.get("span") or ()),
                   row.get("text"))
            if key in seen:
                counts["duplicates"] += 1
                continue
            seen.add(key)
            kept.append(row)
        if len(kept) > MAX_MENTIONS:
            counts["truncated"] = len(kept) - MAX_MENTIONS
            kept = kept[:MAX_MENTIONS]

        summary = _summarize(kept, counts)
        counts = summary["counts"]
        parsed_n = counts["parsed"]
        located_n = counts["span_located"]
        report["mentions"] = kept
        report["counts"] = counts
        report["flags"] = {"unresolved": counts["flag_unresolved"],
                           "ambiguous": counts["flag_ambiguous"]}
        report["rates"] = {
            "span_locate": round(located_n / parsed_n, 4) if parsed_n else 1.0,
            "ai_span": round(counts["ai_span"] / parsed_n, 4) if parsed_n else 1.0,
            "ai_span_located": (round(counts["ai_span"] / located_n, 4)
                                if located_n else 1.0),
        }
        report["alias"] = {
            "mentions": counts["alias_mentions"],
            "resolved": sum(1 for row in kept
                            if row.get("alias_of_entity_id")),
            "bound": counts["alias_bound"],
            "multi_text_entities": summary["multi_text_entities"],
        }
        report["antecedent"] = {
            "mentions": counts["antecedent_mentions"],
            "resolved": sum(1 for row in kept
                            if row.get("antecedent_entity_id")),
            "bound": counts["antecedent_bound"],
            "reference_mentions": counts["reference_mentions"],
            "reference_bound": counts["reference_bound"],
        }
        report["entity_texts"] = summary["entity_texts"]
        report["multi_text_entities"] = summary["multi_text_entities"]
        report["bound_entity_ids"] = summary["bound_entity_ids"]

        trace("extract", json.dumps({
            "round": r, "parsed": parsed_n, "span_located": located_n,
            "dropped_span": counts["dropped_span"], "kept": counts["kept"],
            "bound": counts["bound"], "new_entity": counts["new_entity"],
            "unresolved": counts["unresolved"],
            "ambiguous": counts["ambiguous"],
            "span_locate": report["rates"]["span_locate"],
            "ai_span": report["rates"]["ai_span"],
            "error": report["error"],
        }, ensure_ascii=False))

    except Exception as e:      # noqa: BLE001 - 旁路绝不阻断本轮
        report["error"] = f"{type(e).__name__}: {e}"
        trace("warn", f"round={r} coref 异常（{type(e).__name__}: {e}），本轮跳过")
    finally:
        if save:
            try:
                _save_report(state, report, builder=builder)
            except Exception as e:      # noqa: BLE001 - 报告落盘失败不影响本轮
                report["report_error"] = f"{type(e).__name__}: {e}"
                trace("warn", f"round={r} coref 报告落盘失败"
                              f"（{type(e).__name__}: {e}）")
    return report


# ============================================================
# 接线：pre_persist 阶段钩子（order=1.3：候选归属 1.4 / 回检 1.5 之前）
# ============================================================
def _begin_pre_persist_builder(ctx):
    """pre_persist 钩子在提案作用域内按需创建 hook builder；否则 None。

    开关 0 / 无提案作用域 / ctx 无 gateway 访问口 / 创建失败 → None（钩子走
    旧直接路径，开关法）。builder 的 tool/intent/writer 由 gateway 按钩子口径
    生成（``hook__entity_coref__pre_persist``），与同轮工具提案共用同一作用域。
    """
    gateway = getattr(ctx, "gateway", None)
    begin = getattr(gateway, "begin_hook_proposal", None)
    if not callable(begin):
        return None
    try:
        return begin(module=MODULE_NAME, hook="pre_persist")
    except Exception:      # noqa: BLE001 - 建不了 → 旧路径
        return None


async def entity_coref_hook(ctx):
    """阶段钩子：草稿定稿后做一次实体抽取 + 指代（开关 ENTITY_COREF_ENABLED）。

    触发门：开关开 ∧ 非 OOC 轮 ∧ 正文非空且非 // 场外回应 ∧ round_no>0。
    关态一次判断直接返回——零 LLM、零状态写入、零 trace（开关法）。
    提案作用域内按需创建 hook builder 并绑定执行：报告 rounds/last 只经
    builder；有 ops 才追加 system_record 并收口登记。开关 0 / 无作用域 /
    无 gateway 访问口走旧直接路径。任何失败只 trace 一条 warn，不向上抛、
    不改叙事（有序度）。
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
    player_input = str(getattr(ctx, "player_input", "") or "")

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    rep = {}
    builder = _begin_pre_persist_builder(ctx)
    try:
        if builder is None:
            rep = await run_coref(state, player_input, draft, round_no,
                                  llm=getattr(ctx, "llm", None),
                                  bus=getattr(ctx, "bus", None))
        else:
            with tool_proposal.bind_builder(builder):
                rep = await run_coref(state, player_input, draft, round_no,
                                      llm=getattr(ctx, "llm", None),
                                      bus=getattr(ctx, "bus", None),
                                      builder=builder)
            if builder.ops:
                # 有 ops：程序侧 system_record 证据 + 登记进同一作用域
                builder.add_system_record()
                ctx.gateway.finish_hook_proposal(builder)
    except Exception as e:      # noqa: BLE001 - 旁路绝不阻断本轮
        trace("warn", f"round={round_no} entity_coref 异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")
    finally:
        try:
            ctx.llm_calls = int(getattr(ctx, "llm_calls", 0) or 0) \
                + int((rep or {}).get("llm_calls") or 0)
        except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
            pass
