# -*- coding: utf-8 -*-
"""指代 resolver v0
=====================================================

定位
----
给 entity_intake 报告里的指代（references）补一个「先行词」字段，并做
**可验收的解析**。本模块只处理「指代 → 先行词」这一条链：

  1. 程序建候选先行词（三条来源，全部只读 state）：
     · history  —— 最近 N 轮 HIS 原文里出现过的已登记实体名/别名；
     · scene    —— 当前场景指针指向的实体 + 当前草稿里提及的已登记实体；
     · sentence —— 指代所在句内已出现的名词短语（简单规则：的-描写、
                   数量词+名词），加上本轮 entity_intake 已抽出的候选提及。
     每条候选带：candidate_id / entity_id / 名字 / 类型 / 最近轮次 / 来源。
  2. AI 逐条指认：`{index, antecedent_id, confidence, evidence, method}`，
     `antecedent_id` 可空；多个都说得通时用逗号并列，**不猜**。
  3. 程序判定（只做阈值/合法性校验，不替 AI 选先行词）：
     · 唯一合法候选 ∧ confidence ≥ 0.7 → `resolved`；
     · 多候选 / 低置信 / AI 指到候选集外的 id → `ambiguous`；
     · 无候选 / AI 没给 antecedent_id → `unresolved`。
  4. 覆盖率：每条 reference 必有 `resolved|ambiguous|unresolved` 之一。

不写库
------
全文件零 `create_entity` / `update_entity` / `set_data` / `add_entry` 调用；
只读 `state.list_entities` / `entity_scan.known_entities` /
`entity_model.list_scene_entities`。结果由调用方（entity_intake）放进它
自己的报告；本模块自身不落 state。

接线
--------------
`entity_intake.run_intake` 在候选归属完成后按开关
`config.REFERENCE_RESOLVER_ENABLED`（缺省 0）调用本模块，把
`references[]` 附到该轮报告；关态一次判断直接返回：零 LLM、零新增字段、
零 trace（开关法）。不接落册、不改 KP 提示、不做 embedding。

宪法依据
--------------------------------------------------
· 分工原则：程序管客观是否——候选/阈值/合法性是程序事实；「这个代词指谁」
  是语义判断，整条交给 AI，程序只在 AI 输出的候选 id 上做校验。
· AI 判断权保留：程序不预判、不接管、不兜底选先行词；AI 没给/给空/给候选集
  外的 id → `ambiguous` 或 `unresolved`，程序不替它挑一个。
· 盲 AI 原则：提示词只讲职责 / 看到的材料 / 输出规范；不提系统、程序、模块、
  下游处理、entity_intake；AI 只输出叙事判断与候选 id，不接收内部实体字段。
· 有序度：LLM 超时 / JSON 坏 / 单条残缺 / 候选构建失败 → 只降级为
  ambiguous/unresolved 并留报告，不抛、不断轮；重发上限 1 次，不重试循环。
· 剃刀原理：只建「建候选 → AI 指认 → 程序判定 → 报告」一条链；不落册、
  不改 KP 提示、不做 embedding/RAG、不新增工具、不新增 ctx 槽位。
· 开关法：`REFERENCE_RESOLVER_ENABLED` 缺省 0；关态与加本模块之前逐项相同。

"""
from __future__ import annotations

import asyncio
import json
import re

import config  # noqa: E402  （开关 REFERENCE_RESOLVER_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （场景实体只读口）
from coc import entity_scan as _entity_scan  # noqa: E402  （已知名单 / 场景指针 / 称呼归一 单源）
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先，多实例同进程不串台）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "reference_resolver"

# ---- 程序判定 ----
CONFIDENCE_THRESHOLD = 0.7          # 唯一候选且 ≥ 此值 → resolved
ST_RESOLVED = "resolved"
ST_AMBIGUOUS = "ambiguous"
ST_UNRESOLVED = "unresolved"
STATUSES = (ST_RESOLVED, ST_AMBIGUOUS, ST_UNRESOLVED)
METHODS = ("history", "scene", "description")
METHOD_ALIASES = {
    "history": "history", "历史": "history", "前文": "history", "对话": "history",
    "scene": "scene", "场景": "scene", "现场": "scene",
    "description": "description", "描写": "description", "句内": "description",
    "本段": "description", "文本": "description",
}
SOURCE_HISTORY = "history"
SOURCE_SCENE = "scene"
SOURCE_SENTENCE = "sentence"

# ---- 候选上限（防 prompt / 报告无限膨胀）----
MAX_HISTORY_ROUNDS = 6              # 近 N 轮 HIS（默认 6）
MAX_REFERENCES = 12                 # 单轮送解析的指代上限（超出截断并记 truncated）
MAX_CANDIDATES_PER_REF = 24         # 单条指代的候选上限
MAX_NAME_CHARS = 40
MAX_EVIDENCE_CHARS = 200
MAX_REASON_CHARS = 200
MAX_SENTENCE_CHARS = 240            # 送 AI 的单句窗口上限（只截断，不改写）
MAX_HISTORY_MESSAGE_CHARS = 1200
MAX_HISTORY_TOTAL_CHARS = 6000

# ---- LLM 调用参数（一轮一次；JSON 坏重发 1 次）----
AI_TEMPERATURE = 0.0
AI_MAX_TOKENS = 1200
AI_TIMEOUT = 25.0
AI_ATTEMPTS = 2
RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"

# ---- 指代识别（程序侧，仅用于从 entity_intake 候选里挑 references）----
# references 由 entity_intake 的候选面给出（text/type_hint/source）。
# 只收第三人称代词与指示/描写式指称；第一/第二人称、疑问代词不进来。
PRONOUN_TEXTS = frozenset({
    "他", "她", "它", "他们", "她们", "它们", "牠", "祂",
    "这儿", "那儿", "这里", "那里",
})
FIRST_SECOND_TEXTS = frozenset({
    "我", "你", "您", "我们", "你们", "咱们", "咱",
})
# 描写式指称的「头名词」：只认这些结尾，避免把「褪色的招牌」以外的
# 普通“的”字结构全收进来（有序度：宁可少收，由 AI 判）。
DESC_HEADS = ("男人", "女人", "老人", "妇人", "少年", "少女", "孩子",
              "先生", "姑娘", "汉子", "家伙", "身影")

# ---- 句内名词短语（简单规则；只做兜底，主来源是本轮候选提及）----
_MEASURE = "个位条家盏座栋间只名张封件把块枚颗株匹头"
_HEAD = ("男人|女人|老人|妇人|少年|少女|孩子|先生|姑娘|汉子|家伙|身影|"
         "船|店|馆|庙|楼|塔|摊|灯笼|地图|账本|令牌|银元|信|伞|灯|门|窗|"
         "墙|桥|码头|渡口|院子|井台|影子|钉子|招牌|石头|手帕|匣子|"
         "玉佩|钥匙|麻袋|舱门|江面")
_DESC_RE = re.compile(rf"[\u4e00-\u9fa5]{{1,4}}的(?:{_HEAD})")
_NUM_RE = re.compile(
    rf"[一二三四五六七八九十几两半][{_MEASURE}][\u4e00-\u9fa5]{{0,3}}?"
    rf"(?:{_HEAD})")
# 句读：分句/截断用（只用于切句和去两端，不改写原文）
_SENT_END_RE = re.compile(r"[。！？!?；;\n]")
_TRIM_CHARS = " \t\r\n，。！？、；：“”‘’（）《》〈〉【】…—·,.!?;:\"'()[]{}<>"


# ============================================================
# 小工具 / 开关 / llm 句柄
# ============================================================
def _text(value, limit: int = MAX_NAME_CHARS) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _norm(text) -> str:
    """称呼归一（单源 = entity_scan.normalize_mention），再去全部空白。"""
    try:
        s = _entity_scan.normalize_mention(str(text or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        s = str(text or "").strip()
    return re.sub(r"\s+", "", s)


def _nkey(text) -> str:
    """比较用 key：归一 + 去全部标点（不改写原文，只用于比对）。"""
    return "".join(ch for ch in _norm(text) if ch not in _TRIM_CHARS)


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


def enabled() -> bool:
    """开关：REFERENCE_RESOLVER_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "REFERENCE_RESOLVER_ENABLED", False))


def _llm_now():
    """当前该用的 llm：请求作用域（llm_scope）优先，无作用域回退 bind_llm。"""
    _scoped = _llm_scope.get_current()
    return _scoped if _scoped is not None else _LLM


_LLM = None


def bind_llm(llm) -> None:
    """装配时绑定主 llm 实例（与 entity_intake 同款；测试可直传）。"""
    global _LLM
    _LLM = llm


def _llm_handle(llm):
    """调用方直传的 llm 优先；无则走当前作用域/绑定的兜底。"""
    return llm if llm is not None else _llm_now()


# ============================================================
# 指代识别（entity_intake 候选 → references）
# ============================================================
def is_reference(text, type_hint: str = "") -> bool:
    """这个称呼是否算一条 reference。

    只认：第三人称/指示代词（他/她/它/他们/她们/它们/那儿/那里…）、
    `type_hint=pronoun`、以「那/这」开头的指示式指称、以及以人-头名词
    结尾的「的-描写」式指称。第一/第二人称与疑问代词不进来。
    """
    t = _norm(text)
    if not t:
        return False
    if t in FIRST_SECOND_TEXTS:
        return False
    if t in PRONOUN_TEXTS:
        return True
    if _text(type_hint, 40).lower() == "pronoun":
        return True
    if t[0] in "那这" and len(t) >= 2:
        return True
    if "的" in t:
        head = t.rsplit("的", 1)[-1]
        if any(head.endswith(h) for h in DESC_HEADS):
            return True
    return False


def extract_references(rows, limit: int = MAX_REFERENCES) -> dict:
    """entity_intake 归属行 → references（text/type_hint/source/span）。

    去重键 `(source, 归一 text)`；超过上限只截断，返回 `truncated/total`。
    只读纯函数，不写 state。
    """
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    total = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        text = _text(row.get("text"), MAX_NAME_CHARS)
        hint = _text(row.get("type_hint"), 40) or "unknown"
        if not is_reference(text, hint):
            continue
        source = _text(row.get("source"), 20)
        key = (source, _nkey(text))
        if not key[1] or key in seen:
            continue
        seen.add(key)
        total += 1
        if len(out) >= max(1, int(limit or MAX_REFERENCES)):
            continue
        span = row.get("span")
        if not (isinstance(span, (list, tuple)) and len(span) == 2):
            span = None
        else:
            try:
                span = [int(span[0]), int(span[1])]
            except (TypeError, ValueError):
                span = None
        out.append({"text": text, "type_hint": hint, "source": source,
                    "span": span})
    return {"references": out, "total": total,
            "truncated": total > len(out)}


# ============================================================
# 近期 HIS（程序侧；只读 messages 原文）
# ============================================================
def recent_rounds(messages, player_input: str = "",
                  rounds: int = MAX_HISTORY_ROUNDS) -> list[dict]:
    """最近 `rounds` 轮 HIS 原文，按「从近到远」返回 `[{distance,text}]`。

    · 只取 role=user/assistant 且非空的条目；
    · 末条若是本轮玩家输入（等于/以它结尾/包含它）→ 剔掉（它不是 HIS）；
    · 从末尾往前按「user 开启一轮」分组；distance=1 是最近一轮；
    · 单条截断 MAX_HISTORY_MESSAGE_CHARS，整轮总长超限从最旧丢。
    只读、不改写原文。
    """
    rows: list[dict] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = str(m.get("content") or "").strip()
        if not content:
            continue
        rows.append({"role": role, "content": content})
    cur = str(player_input or "").strip()
    if rows and rows[-1]["role"] == "user":
        last = rows[-1]["content"]
        if not cur or last == cur or last.endswith(cur) or cur in last:
            rows = rows[:-1]
    try:
        take = max(1, int(rounds)) * 2
    except (TypeError, ValueError):
        take = MAX_HISTORY_ROUNDS * 2
    picked = rows[-take:]
    groups: list[list[dict]] = []
    cur_group: list[dict] = []
    for row in reversed(picked):
        cur_group.append(row)
        if row["role"] == "user":
            groups.append(list(reversed(cur_group)))
            cur_group = []
    if cur_group:
        groups.append(list(reversed(cur_group)))
    out: list[dict] = []
    total = 0
    for i, group in enumerate(groups[:max(1, int(rounds))], start=1):
        parts = []
        for row in group:
            content = _text(row["content"], MAX_HISTORY_MESSAGE_CHARS)
            if content:
                parts.append(content)
        text = "\n".join(parts)
        if not text:
            continue
        if total + len(text) > MAX_HISTORY_TOTAL_CHARS:
            break
        out.append({"distance": i, "text": text})
        total += len(text)
    return out


# ============================================================
# 候选先行词（程序侧；只读 state / messages / 草稿）
# ============================================================
_ETYPE_TO_HINT = {
    "npc": "person", "pc": "person", "place": "place",
    "item": "object", "org": "org", "unknown": "unknown",
}


def _entity_rows(state) -> list[dict]:
    """已登记实体 → `{entity_id,name,aliases,etype,type_hint}`（只读）。"""
    try:
        known = _entity_scan.known_entities(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    for ent in known or []:
        if not isinstance(ent, dict):
            continue
        eid = _text(ent.get("id"), 80)
        name = _norm(ent.get("name"))
        if not eid or not name:
            continue
        etype = ""
        try:
            full = state.get_entity(eid) or {}
            etype = str(full.get("type") or "")
        except Exception:      # noqa: BLE001 - 只读防呆
            etype = ""
        aliases = []
        for alias in ent.get("aliases") or []:
            a = _norm(alias)
            if a and a != name and a not in aliases:
                aliases.append(a)
        out.append({"entity_id": eid, "name": name, "aliases": aliases,
                    "etype": etype,
                    "type_hint": _ETYPE_TO_HINT.get(etype, "unknown")})
    return out


def _cand(entity: dict, source: str, last_round: int, *,
          matched_alias: str = "", basis: str = "") -> dict:
    return {
        "id": entity["entity_id"],
        "entity_id": entity["entity_id"],
        "name": entity["name"],
        "type": entity.get("etype") or "",
        "type_hint": entity.get("type_hint") or "unknown",
        "source": source,
        "last_round": int(last_round or 0),
        "matched_alias": matched_alias,
        "basis": basis or source,
        "kind": "entity",
    }


def _history_candidates(entities: list[dict], messages, player_input: str,
                        round_no: int) -> list[dict]:
    """近 N 轮 HIS 里出现过的已登记实体名/别名 → history 候选。"""
    rounds = recent_rounds(messages, player_input)
    out: dict[str, dict] = {}
    for rnd in rounds:
        text = str(rnd.get("text") or "")
        if not text:
            continue
        for ent in entities:
            hit_alias = ""
            if ent["name"] in text:
                hit_alias = ""
            else:
                for alias in ent.get("aliases") or []:
                    if alias and alias in text:
                        hit_alias = alias
                        break
                if not hit_alias:
                    continue
            if ent["entity_id"] in out:
                continue
            last_round = max(0, int(round_no or 0) - int(rnd["distance"]))
            out[ent["entity_id"]] = _cand(
                ent, SOURCE_HISTORY, last_round,
                matched_alias=hit_alias, basis="history_hit")
    return list(out.values())


def _scene_candidates(state, entities: list[dict], draft: str,
                      round_no: int) -> list[dict]:
    """当前场景实体 + 当前草稿提及的已登记实体 → scene 候选。"""
    picked: dict[str, dict] = {}
    active = {}
    try:
        active = _entity_scan.get_active_scene(state) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        active = {}
    active_id = _text(active.get("entity_id"), 80)
    scene_ids: list[str] = []
    if active_id:
        scene_ids.append(active_id)
        try:
            for row in _entity_model.list_scene_entities(state, active_id) or []:
                eid = _text((row or {}).get("entity_id"), 80)
                if eid and eid not in scene_ids:
                    scene_ids.append(eid)
        except Exception:      # noqa: BLE001 - 只读防呆
            pass
    by_id = {e["entity_id"]: e for e in entities}
    for eid in scene_ids:
        ent = by_id.get(eid)
        if ent:
            picked[eid] = _cand(ent, SOURCE_SCENE, round_no,
                                basis="scene_member")
    # 当前草稿里提及的已登记实体：即使没有 scene 坐标，也是本轮文本里的候选。
    for ent in entities:
        if ent["entity_id"] in picked:
            continue
        hit_alias = ""
        if ent["name"] in draft:
            hit_alias = ""
        else:
            for alias in ent.get("aliases") or []:
                if alias and alias in draft:
                    hit_alias = alias
                    break
            if not hit_alias:
                continue
        picked[ent["entity_id"]] = _cand(
            ent, SOURCE_SCENE, round_no,
            matched_alias=hit_alias, basis="draft_mention")
    return list(picked.values())


def _sentences(blob: str) -> list[tuple[int, int]]:
    """按句读切句 → [(start,end)]（只切位置，不改写）。"""
    out: list[tuple[int, int]] = []
    start = 0
    for m in _SENT_END_RE.finditer(blob or ""):
        end = m.end()
        if str(blob[start:end]).strip():
            out.append((start, end))
        start = end
    if start < len(blob) and str(blob[start:]).strip():
        out.append((start, len(blob)))
    return out


def _sentence_window(blob: str, span, fallback_text: str = "") -> tuple[str, int, int]:
    """取指代所在句（找不到 span 时用整段）→ (窗口文本, 句 start, 句 end)。

    只做窗口截断（MAX_SENTENCE_CHARS），不改写。
    """
    if not blob:
        return "", 0, 0
    spans = _sentences(blob)
    chosen = None
    s = e = None
    if isinstance(span, (list, tuple)) and len(span) == 2:
        try:
            s, e = int(span[0]), int(span[1])
        except (TypeError, ValueError):
            s = e = None
    if s is not None and 0 <= s <= len(blob):
        for start, end in spans:
            if start <= s < end:
                chosen = (start, end)
                break
    if chosen is None and fallback_text:
        idx = blob.find(fallback_text)
        if idx >= 0:
            for start, end in spans:
                if start <= idx < end:
                    chosen = (start, end)
                    break
    if chosen is None:
        chosen = (0, len(blob))
    start, end = chosen
    text = blob[start:end]
    if len(text) <= MAX_SENTENCE_CHARS:
        return text, start, end
    # 超长：保留指代前 80 字 + 后 160 字
    center = s - start if s is not None else len(text) // 2
    center = max(0, min(center, len(text)))
    a = max(0, center - 80)
    b = min(len(text), center + 160)
    prefix = "…" if a > 0 else ""
    suffix = "…" if b < len(text) else ""
    return f"{prefix}{text[a:b]}{suffix}", start, end


def _rule_mentions(sentence: str, ref_text: str) -> list[str]:
    """句内名词短语（简单规则）：的-描写 + 数量词+名词。

    只收 2 字以上、且不是指代本身（或它的子串）的短语；不去猜它是不是
    实体，全部作为候选交给 AI。返回按出现序去重的文本列表。
    """
    ref = _norm(ref_text)
    out: list[str] = []
    for regex in (_DESC_RE, _NUM_RE):
        for m in regex.findall(sentence or ""):
            cand = str(m or "").strip()
            if len(cand) < 2 or cand in out:
                continue
            if ref and (ref in cand or cand in ref):
                continue
            out.append(cand)
            if len(out) >= 6:
                return out
    return out


def _row_in_sentence(row: dict, sentence: str) -> bool:
    text = _text(row.get("text"), MAX_NAME_CHARS)
    if not text:
        return False
    return text in sentence


def _span_of(value):
    """span 归一 → [int,int] 或 None（坏档不猜）。"""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return [int(value[0]), int(value[1])]
        except (TypeError, ValueError):
            return None
    return None


def _overlaps(a, b) -> bool:
    """两个 span 是否重叠（任一为 None → False，不猜）。"""
    sa, sb = _span_of(a), _span_of(b)
    if not sa or not sb:
        return False
    return sa[0] < sb[1] and sb[0] < sa[1]


def _row_hits_reference(row: dict, ref: dict) -> bool:
    """候选提及是否是/包住指代本身（不能当自己的先行词）。"""
    text = _text(row.get("text"), MAX_NAME_CHARS)
    ref_text = _text(ref.get("text"), MAX_NAME_CHARS)
    if not text or not ref_text:
        return False
    a, b = _norm(text), _norm(ref_text)
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    return _overlaps(row.get("span"), ref.get("span"))


def build_candidates(state, references, *, draft="", player_input="",
                     messages=None, round_no: int = 0,
                     context_rows=None) -> dict:
    """每条 reference → 候选先行词列表（带 id/名字/类型/最近轮次/来源）。

    来源优先级：history（近 N 轮）→ scene（当前场景/草稿提及）→
    sentence（本轮候选提及 + 句内简单规则）。同一个已登记实体只留一条
    （history 优先），句内提及与已登记名同名时留已登记那条。
    返回 `{1-based index: [candidate, ...]}`。
    """
    refs = list(references or [])
    entities = _entity_rows(state)
    history = _history_candidates(entities, messages, player_input, round_no)
    scene = _scene_candidates(state, entities, draft, round_no)
    ent_names = {_norm(e["name"]) for e in entities}
    ent_ids = {e["entity_id"] for e in entities}
    refs_norm = {_norm(r.get("text")) for r in refs if isinstance(r, dict)}

    out: dict[int, list[dict]] = {}
    mention_seq = 0
    for idx, ref in enumerate(refs, start=1):
        if not isinstance(ref, dict):
            out[idx] = []
            continue
        source = _text(ref.get("source"), 20)
        span = ref.get("span")
        ref_text = _text(ref.get("text"), MAX_NAME_CHARS)
        if source == "input":
            blob = str(player_input or "")
        elif source == "draft":
            blob = str(draft or "")
        else:
            blob = str(draft or "") or str(player_input or "")
        sentence, _s_start, _s_end = _sentence_window(blob, span, ref_text)
        cands: list[dict] = []
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        # ① history（已登记实体，近 N 轮命中）
        for cand in history:
            if cand["id"] in seen_ids:
                continue
            if cand["name"] == ref_text:
                continue
            cands.append(dict(cand))
            seen_ids.add(cand["id"])
            seen_names.add(_norm(cand["name"]))
        # ② scene（场景成员 / 草稿提及）
        for cand in scene:
            if cand["id"] in seen_ids:
                continue
            if cand["name"] == ref_text:
                continue
            cands.append(dict(cand))
            seen_ids.add(cand["id"])
            seen_names.add(_norm(cand["name"]))
        # ③ sentence：本轮 entity_intake 已抽出的候选提及
        for row in context_rows or []:
            if not isinstance(row, dict):
                continue
            text = _text(row.get("text"), MAX_NAME_CHARS)
            k = _norm(text)
            if not k or not _row_in_sentence(row, sentence):
                continue
            # 代词本身不当候选（第一/第二人称、其它纯代词都不指具体先行词）
            if k in PRONOUN_TEXTS or k in FIRST_SECOND_TEXTS:
                continue
            # 另一处指代式说法也不当候选（它自己还要找先行词）
            if is_reference(text, _text(row.get("type_hint"), 40)):
                continue
            if k in seen_names or k in ent_names or k in refs_norm:
                continue
            # 指代本身不当自己的先行词
            if _row_hits_reference(row, ref):
                continue
            mention_seq += 1
            cid = f"mention_{mention_seq}"
            hint = _text(row.get("type_hint"), 40) or "unknown"
            cands.append({
                "id": cid, "entity_id": "", "name": text,
                "type": "", "type_hint": hint,
                "source": SOURCE_SENTENCE,
                "last_round": int(round_no or 0),
                "matched_alias": "", "basis": "round_mention",
                "kind": "mention",
            })
            seen_names.add(k)
        # ④ sentence：句内简单规则
        for text in _rule_mentions(sentence, ref_text):
            k = _norm(text)
            if k in seen_names or k in ent_names or k in refs_norm:
                continue
            mention_seq += 1
            cid = f"mention_{mention_seq}"
            cands.append({
                "id": cid, "entity_id": "", "name": text,
                "type": "", "type_hint": "unknown",
                "source": SOURCE_SENTENCE,
                "last_round": int(round_no or 0),
                "matched_alias": "", "basis": "sentence_rule",
                "kind": "mention",
            })
            seen_names.add(k)
        out[idx] = cands[:MAX_CANDIDATES_PER_REF]
    return out


# ============================================================
# AI 提示词 / 解析（纯函数，便于直测）
# ============================================================
AI_SYSTEM = (
    "你是这个跑团故事的指代整理员。你不写故事，只做指认。\n"
    "下面每一条是故事里的一处指代说法，以及故事里可能被它指到的候选"
    "先行词。逐条判断：这处指代说的是哪一个候选？\n"
    "\n"
    "规则：\n"
    "- 只看给出的句子和候选，用句子里的线索判断；不要引入没给出的世界知识。\n"
    "- 候选里没有合适的，就不要硬指，antecedent_id 写空字符串。\n"
    "- 两个以上候选都说得通、你分不出来，就把它们的 id 用英文逗号并列写；\n"
    "- 每条给：index（指代清单里的编号）、antecedent_id、confidence"
    "（0 到 1 的小数）、evidence（一句话，点出原文里的一处线索）、"
    "method（history=前文对话里提到的 / scene=当前场景里的 / "
    "description=本段文字里直接描写的）。\n"
    "- evidence 不要用「系统」「程序」「数据库」「名单」这类词。\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"references":[{"index":1,"antecedent_id":"c1","confidence":0.8,'
    '"evidence":"上一句说他站在码头","method":"history"}]}'
)


def _render_candidate(cand: dict) -> str:
    bits = [_text(cand.get("type_hint"), 20) or "unknown"]
    if cand.get("matched_alias"):
        bits.append(f"文中叫「{cand['matched_alias']}」")
    bits.append(f"最近第{int(cand.get('last_round') or 0)}轮")
    bits.append(f"来源：{cand.get('source') or ''}")
    return f"- {cand.get('id')} {cand.get('name')}（{'；'.join(bits)}）"


def build_ai_messages(references, candidates_by_ref) -> list[dict]:
    """references + 每条候选 → 指认 messages（纯函数，测试直调）。"""
    lines = ["【指代清单】"]
    for idx, ref in enumerate(references or [], start=1):
        text = _text((ref or {}).get("text"), MAX_NAME_CHARS)
        hint = _text((ref or {}).get("type_hint"), 40) or "unknown"
        source = _text((ref or {}).get("source"), 20) or "draft"
        lines.append(f"{idx}. 指代：「{text}」（类型：{hint}；来源：{source}）")
        cands = (candidates_by_ref or {}).get(idx) or []
        if not cands:
            lines.append("   候选：（无）")
            continue
        lines.append("   候选：")
        for cand in cands:
            lines.append("   " + _render_candidate(cand))
    lines.append("")
    lines.append("请逐条按协议只输出 JSON。")
    return [{"role": "system", "content": AI_SYSTEM},
            {"role": "user", "content": "\n".join(lines)}]


def _split_ids(value) -> list[str]:
    """AI 的 antecedent_id → id 列表（容忍逗号/顿号/竖线/分号并列）。"""
    raw = value
    if isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = re.split(r"[,，、|;；\s]+", str(raw or ""))
    out: list[str] = []
    for part in parts:
        s = str(part or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def _norm_method(value) -> str:
    s = _text(value, 40).lower()
    if s in METHODS:
        return s
    return METHOD_ALIASES.get(s, "")


def parse_results(raw, references, candidates_by_ref) -> tuple[dict, str]:
    """AI 自由文本 → ({index: {antecedent_ids, confidence, evidence, method}}, error)。

    · 用 `engine.json_extract.extract_json_object` 抠第一个平衡 JSON；
    · 按 index 对齐（1-based）；无 index/越界时按 text 唯一对齐；
    · 单条缺失/非法只丢该条，不影响其它条；永远不抛出。
    """
    obj = _extract_json(str(raw or ""))
    if not obj:
        return {}, "no_json"
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return {}, f"json_decode:{type(e).__name__}"
    if not isinstance(data, dict):
        return {}, "not_object"
    items = data.get("references")
    if not isinstance(items, (list, tuple)):
        return {}, "references_not_list"
    refs = list(references or [])
    by_key: dict[str, int] = {}
    for i, ref in enumerate(refs, start=1):
        k = _nkey((ref or {}).get("text"))
        if k and k not in by_key:
            by_key[k] = i
    out: dict[int, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        idx = None
        try:
            n = int(item.get("index"))
            if 1 <= n <= len(refs):
                idx = n
        except (TypeError, ValueError):
            idx = None
        if idx is None:
            k = _nkey(item.get("text"))
            idx = by_key.get(k)
        if idx is None or idx in out:
            continue
        out[idx] = {
            "antecedent_ids": _split_ids(item.get("antecedent_id")),
            "confidence": _clamp_confidence(item.get("confidence")),
            "evidence": _text(item.get("evidence"), MAX_EVIDENCE_CHARS),
            "method": _norm_method(item.get("method")),
        }
    return out, ""


# ============================================================
# 程序判定（只做阈值/合法性校验，不替 AI 选先行词）
# ============================================================
def judge_one(ref: dict, cands: list[dict], item: dict | None,
              error: str = "") -> dict:
    """单条 reference + AI 结果 → 带 status 的报告行。

    判定：
      · 无候选 → unresolved（不调 AI 也不猜）；
      · AI 未给/给空 antecedent_id → unresolved；
      · 合法候选 ≥2 → ambiguous（多候选）；
      · 合法候选 1 且 confidence ≥ 0.7 → resolved；
      · 合法候选 1 但低置信 → ambiguous；
      · antecedent_id 全不在候选集 → ambiguous（不替 AI 改指）。
    """
    ref = ref or {}
    cand_list = list(cands or [])
    by_id = {c["id"]: c for c in cand_list}
    row = {
        "text": _text(ref.get("text"), MAX_NAME_CHARS),
        "type_hint": _text(ref.get("type_hint"), 40) or "unknown",
        "source": _text(ref.get("source"), 20),
        "span": ref.get("span") if isinstance(ref.get("span"), list) else None,
        "status": ST_UNRESOLVED,
        "antecedent_id": "",
        "antecedent_text": "",
        "candidate_id": "",
        "confidence": 0.0,
        "evidence": "",
        "method": "",
        "candidates": [c["id"] for c in cand_list],
        "invalid_antecedent_ids": [],
        "fallback": False,
        "reason": "",
    }
    if not cand_list:
        row["reason"] = "无候选先行词"
        return row
    if item is None:
        row["status"] = ST_AMBIGUOUS
        row["fallback"] = True
        row["reason"] = (f"程序兜底：指认不可用（{error}）" if error
                         else "程序兜底：AI 未返回该条指认")
        return row
    ids = list(item.get("antecedent_ids") or [])
    conf = _clamp_confidence(item.get("confidence"))
    row["confidence"] = conf
    row["evidence"] = _text(item.get("evidence"), MAX_EVIDENCE_CHARS)
    row["method"] = _text(item.get("method"), 20)
    valid = [i for i in ids if i in by_id]
    invalid = [i for i in ids if i not in by_id]
    row["invalid_antecedent_ids"] = invalid
    if not ids:
        row["status"] = ST_UNRESOLVED
        row["reason"] = "AI 未给出先行词"
        return row
    if len(valid) >= 2:
        row["status"] = ST_AMBIGUOUS
        row["reason"] = f"多候选：{'、'.join(valid)}"
        return row
    if not valid:
        row["status"] = ST_AMBIGUOUS
        row["reason"] = f"AI 指到候选集外的 id：{'、'.join(invalid)}"
        return row
    cand = by_id[valid[0]]
    row["candidate_id"] = cand["id"]
    row["antecedent_id"] = _text(cand.get("entity_id"), 80)
    row["antecedent_text"] = _text(cand.get("name"), MAX_NAME_CHARS)
    if conf >= CONFIDENCE_THRESHOLD:
        row["status"] = ST_RESOLVED
        row["reason"] = ""
    else:
        row["status"] = ST_AMBIGUOUS
        row["reason"] = (f"低置信：{conf} < {CONFIDENCE_THRESHOLD}"
                         f"（候选 {cand['id']}）")
    return row


def _fallback_rows(references, candidates_by_ref, error: str) -> list[dict]:
    """AI 不可用/未返回时的整批兜底：有候选 ambiguous、无候选 unresolved。"""
    out = []
    for idx, ref in enumerate(references or [], start=1):
        out.append(judge_one(ref, (candidates_by_ref or {}).get(idx) or [],
                             None, error))
    return out


# ============================================================
# LLM 调用（聚合一次非流式消费；失败不抛）
# ============================================================
async def _stream_text(llm, messages, *, temperature, max_tokens,
                       timeout) -> tuple[str, str]:
    """聚合一次 LLM 文本 → ``(raw, err)``；异常/超时不抛。

    故障返回 ``llm_failure:<类型>``，与「空响应/JSON 不合规」分开
    （报告 error 可归因）。
    """
    raw = ""

    async def _run():
        nonlocal raw
        async for ev in llm.stream_chat(
                messages, None, temperature=temperature,
                max_tokens=max_tokens, allow_empty=True):
            if ev.get("type") == "delta":
                raw += str(ev.get("text") or "")
            elif ev.get("type") == "stream_reset":
                raw = ""

    try:
        await asyncio.wait_for(_run(), timeout=timeout)
    except asyncio.TimeoutError:
        return "", "llm_failure:TimeoutError"
    except Exception as e:      # noqa: BLE001 - 判读失败按「本轮不指认」处理
        return "", f"llm_failure:{type(e).__name__}"
    return raw, ""


async def _ai_results(llm, messages) -> tuple[dict, str, int]:
    """调一次指认（JSON 坏最多重发 1 次）→ (results, error, calls)。永不抛。"""
    err = "no_attempt"
    calls = 0
    msgs = messages
    for attempt in range(AI_ATTEMPTS):
        calls += 1
        raw, lerr = await _stream_text(llm, msgs, temperature=AI_TEMPERATURE,
                                       max_tokens=AI_MAX_TOKENS,
                                       timeout=AI_TIMEOUT)
        if lerr:
            err = lerr                 # 故障 ≠ 不合规
            break
        if not raw.strip():
            err = "empty_response"
            break
        # parse 需要 references/candidates，这里先只判 JSON 结构，具体对齐在
        # resolve_references 里做（保持 parse_results 纯函数可直测）。
        obj = _extract_json(str(raw or ""))
        if obj:
            try:
                data = json.loads(obj)
            except (json.JSONDecodeError, TypeError):
                data = None
            if isinstance(data, dict) and isinstance(
                    data.get("references"), (list, tuple)):
                return {"raw": raw}, "", calls
            err = "references_not_list"
        else:
            err = "no_json"
        if attempt + 1 < AI_ATTEMPTS:
            msgs = [dict(m) for m in msgs]
            msgs[-1]["content"] = str(msgs[-1]["content"]) + RETRY_NUDGE
    return {}, err, calls


# ============================================================
# 一轮完整流程（建候选 → AI 指认 → 程序判定 → 报告）
# ============================================================
async def resolve_references(state, references, *, draft="", player_input="",
                             messages=None, round_no: int = 0, llm=None,
                             context_rows=None) -> dict:
    """跑一轮指代解析；返回报告 dict，永不抛异常。

    报告结构::

        {round, references[], counts{references,resolved,ambiguous,unresolved,
         resolved_with_entity_id}, coverage, coverage_basis, llm_calls,
         parse_error, truncated, candidate_counts{}}

    每条 reference 必有 `status ∈ {resolved,ambiguous,unresolved}`；`resolved`
    行带 antecedent_id（已登记实体 id；句内未登记提及为空）与
    antecedent_text / candidate_id / confidence / evidence / method。

    只读 state：不注册实体、不写条目、不写 typed_data。
    """
    round_i = int(round_no or 0)
    refs = [r for r in (references or []) if isinstance(r, dict)]
    report: dict = {
        "round": round_i,
        "references": [],
        "counts": {"references": len(refs), "resolved": 0, "ambiguous": 0,
                   "unresolved": 0, "resolved_with_entity_id": 0},
        "coverage": 1.0,
        "coverage_basis": "有状态的 reference / 总 reference（空真记 1.0）",
        "llm_calls": 0,
        "parse_error": "",
        "truncated": False,
        "candidate_counts": {},
    }
    if not refs:
        return report
    if len(refs) > MAX_REFERENCES:
        report["truncated"] = True
        refs = refs[:MAX_REFERENCES]
        report["counts"]["references"] = len(refs)

    # ① 程序建候选（任何失败都降级为空候选，不抛）
    try:
        cands_by_ref = build_candidates(
            state, refs, draft=str(draft or ""),
            player_input=str(player_input or ""), messages=messages,
            round_no=round_i, context_rows=context_rows)
    except Exception as e:      # noqa: BLE001 - 有序度：候选失败不阻断
        report["parse_error"] = f"build_candidates:{type(e).__name__}: {e}"
        cands_by_ref = {i: [] for i in range(1, len(refs) + 1)}
    report["candidate_counts"] = {
        str(i): len(cands_by_ref.get(i) or []) for i in range(1, len(refs) + 1)}

    # ② 无候选的 reference 不调 AI，直接 unresolved
    need = [i for i in range(1, len(refs) + 1)
            if cands_by_ref.get(i)]
    rows: dict[int, dict] = {}
    for i, ref in enumerate(refs, start=1):
        if not cands_by_ref.get(i):
            rows[i] = judge_one(ref, [], None)

    # ③ AI 逐条指认（一次批量调用；失败/缺项只降级）
    if need:
        call_llm = _llm_handle(llm)
        if call_llm is None:
            for i in need:
                rows[i] = judge_one(refs[i - 1], cands_by_ref.get(i), None,
                                    "no_llm")
        else:
            try:
                if hasattr(call_llm, "fork"):
                    call_llm = call_llm.fork()
                ai_refs = [refs[i - 1] for i in need]
                ai_cands = {k: cands_by_ref.get(i) for k, i in
                            enumerate(need, start=1)}
                msgs = build_ai_messages(ai_refs, ai_cands)
                pack, err, calls = await _ai_results(call_llm, msgs)
                report["llm_calls"] = int(calls)
                report["parse_error"] = err
                parsed: dict = {}
                if pack.get("raw"):
                    parsed, perr = parse_results(pack["raw"], ai_refs, ai_cands)
                    if perr:
                        report["parse_error"] = perr
                for k, i in enumerate(need, start=1):
                    rows[i] = judge_one(
                        refs[i - 1], cands_by_ref.get(i),
                        parsed.get(k), report["parse_error"])
            except Exception as e:      # noqa: BLE001 - 旁路绝不抛
                report["parse_error"] = f"{type(e).__name__}: {e}"
                for i in need:
                    if i not in rows:
                        rows[i] = judge_one(
                            refs[i - 1], cands_by_ref.get(i), None,
                            report["parse_error"])

    # ④ 报告（按原顺序；每条必有状态）
    out_rows: list[dict] = []
    for i in range(1, len(refs) + 1):
        row = rows.get(i) or judge_one(refs[i - 1],
                                       cands_by_ref.get(i) or [], None,
                                       "missing_result")
        out_rows.append(row)
    report["references"] = out_rows
    for row in out_rows:
        status = row.get("status")
        if status not in STATUSES:
            status = ST_AMBIGUOUS
            row["status"] = status
            row["fallback"] = True
            row["reason"] = row.get("reason") or "程序兜底：状态非法"
        report["counts"][status] = report["counts"].get(status, 0) + 1
        if status == ST_RESOLVED and row.get("antecedent_id"):
            report["counts"]["resolved_with_entity_id"] += 1
    total = len(out_rows)
    report["coverage"] = round(
        sum(1 for r in out_rows if r.get("status") in STATUSES) / total, 6) \
        if total else 1.0
    return report
