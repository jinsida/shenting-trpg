# -*- coding: utf-8 -*-
"""EntityBrief 实体叙事概述
=====================================================

定位
----
KP 侧不再看条目；每个实体由**程序侧**用 active 条目 + 当前坐标 + PC 持有物 +
最近事件卡组装一段叙事概述（brief）。条目只在程序侧参与组装，brief 的叙事字段
里不出现条目 ID、原文 quote 或 JSON 字段。

本模块**只产报告**：不接 KP 注入、不改 fact_sheet / entity_context /
event_chain / entity_scan，不写 entity / entity_entry / placement。唯一写入面是
自有扩展类型 ``state.typed_data.entity_brief``（cache + last/rounds 报告）。

宪法依据
--------
· 分工原则（程序管客观是否，AI 管叙事应该）：条目内容本身就是叙事短句；
  本模块只做「取哪些 active 条目、按什么顺序拼、current/last_seen 由客观坐标/
  事件卡读出」这些客观规则，不生成新剧情、不补写、不推断。
  LLM 分支：**改写叙事归 AI**（summary/current/relations/last_seen
  由 AI 增量重写），程序只做客观面——dirty 判定（source_entries 是否变化）、
  该调几次（≤3/轮、每实体 1 次）、输出合法性校验、版本留存、失败回退。
· AI 判断权保留：程序不判断哪条事实更重要、不合并同义、不替 AI 写概述；
  summary 只用条目原文短句，按 kind 固定序取前 3 句；没有条目就只写身份/位置。
  LLM 分支同样不预判哪句该保留：校验不过 → **回退旧 brief**，不替 AI 修补/重写，
  也不替 AI 挑哪句先留。
· 盲 AI 原则：本模块不接注入，KP 看不到任何内部字段；brief 只留叙事文本。
  LLM 提示词只讲职责（档案整理员）/ 看到的材料 / 输出规范，不提系统、模块、
  下游处理或注入面。
· 有序度（容忍失误、不做全覆盖防御）：实体不存在 / 坏档 / 事件卡读失败 →
  返回空 brief 或省略该段，不抛、不断轮；单轮最多 3 个 brief。
  LLM 超时/异常/坏 JSON/校验不过 → 只记回退原因，不阻断本轮；不重试循环。
· 剃刀原理：只建「取数 → 组装 → 缓存 → 报告」一条链；不新增工具、不改注入、
  不做 UI、不改任何既有模块的行为。LLM 分支也只多「dirty 集合 + 一次调用 +
  校验 + 版本」四步，不新增钩子、不改注入面。
· 开关法：``ENTITY_BRIEF_ENABLED`` 缺省 0；关态钩子首行返回——零读取、零写入、
  零 trace，与加本钩子之前逐项相同。``ENTITY_BRIEF_LLM`` 缺省 0：0 态零 LLM、
  零版本写入，逐项回到程序拼装（两开关独立可禁用）。

数据口径
--------
· active 条目：``entity_model.list_entries(state, entity_id, active_only=True)``，
  再防御性过滤 ``valid_to <= 0`` 且 ``superseded_by`` 为空；**superseded 不进**。
· 当前坐标：``entity_model.get_placement``（scene/parent 只取实体名，不落 ID）。
· PC 持有物：仅 ``type == "pc"`` 时把 active ``kind="possession"`` 条目并入
  summary（仅实体是 PC 时并入）。
· 最近事件卡：``event_chain.list_rounds/get_card`` 只读最近 10 轮；who/target 的
  ``who_entity_id`` / ``target_entity_id`` 或规范名/别名命中 → last_seen。

缓存
----
· cache key = entity_id；落 ``state.typed_data.entity_brief[entity_id]``。
· **source_entries 变了才重建** narrative（summary/relations）；source_entries 与
  built_round 随 brief 落缓存。
· current / last_seen 依赖坐标与事件卡，命中时按当前只读数据重算（不改变
  「条目变化才重建概述」的判据，也避免把过期位置当现值报给 KP）。

LLM 增量维护
----------------------------------------------------
· 开关 ``ENTITY_BRIEF_LLM`` 缺省 **0**：0 = 上面这套程序拼装（保底），逐项不变；
  1 = 只对 **dirty 实体** 调一次 LLM 增量改写 summary/current/relations/
  last_seen（``run_shadow_llm``；钩子内分支，仍只写自有扩展类型、不接注入）。
· dirty 判据：active 条目的 ``source_entries`` 与缓存不一致，或缓存里还没有该
  实体；本轮新增条目 = 新出现编号，退役条目 = 缓存里有、本轮已失效的编号。
  每实体每轮最多 1 次（``entity_brief.llm_attempts`` 记本轮已尝试）；
  全局 dirty ≤3/轮，超出按「最近变化轮次」降序排，其余顺延到后续轮。
· 输出校验（程序侧，硬门）：JSON 对象；summary 非空；叙事字段（summary/
  current/relations/last_seen/change_note）**不含条目编号、quote/JSON 字段名、
  不以 JSON 开头**；``source_entries`` 必填且必须是当前 active 条目编号的子集
  （有 active 条目时不能为空）。
· 版本留存：每次成功改写把**旧 brief** 追加进
  ``state.typed_data.entity_brief_versions[entity_id]``（每实体最近 20 条）。
· LLM 超时 / 异常 / 坏 JSON / 校验不过 → **回退旧 brief**：不写缓存、不写空、
  不追加版本；该实体下轮仍是 dirty，可重试（有序度：一次失败不断轮）。

"""
from __future__ import annotations

import asyncio
import json
import re
import time

import config  # noqa: E402  （开关 ENTITY_BRIEF_ENABLED / ENTITY_BRIEF_LLM 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （条目/坐标/实体只读面）
from coc import event_chain as _event_chain  # noqa: E402  （最近事件卡只读面）
from coc.entity_scan import known_entities as _known_entities  # noqa: E402
from coc.entity_scan import normalize_mention as _normalize_mention  # noqa: E402
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先，多实例不串台）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402

MODULE_NAME = "entity_brief"
STATE_TYPE = "entity_brief"          # cache + 报告落点（扩展类型，register_type 幂等）
VERSIONS_TYPE = "entity_brief_versions"  # 旧版本留存
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
ATTEMPTS_KEY = "llm_attempts"        # 每实体本轮是否已调过 LLM（每轮最多 1 次）
KEEP_ROUNDS = 20                     # 报告保留轮数（与 entity_coref/entity_intake 同口径）
KEEP_VERSIONS = 20                   # 每实体旧 brief 版本保留条数

MAX_BRIEFS = 3                       # 单轮/单次上下文最多 brief 数（最多 3 个）
MAX_SUMMARY_SENTENCES = 3            # summary 1–3 句
MAX_RELATIONS = 5                    # relations 上限（防报告膨胀）
MAX_EVENT_ROUNDS = 10                # 最近事件卡回看轮数
MAX_SUMMARY_CHARS = 240              # 叙事文本上限（只截断，不改写）
MAX_FIELD_CHARS = 120                # 单条目文本上限

# ---- LLM 增量维护（实体/轮次/长度上限；一轮每实体一次，不重试循环）----
LLM_MAX_DIRTY = 3                    # 全局 dirty ≤3/轮
LLM_TEMPERATURE = 0.0
LLM_MAX_TOKENS = 900
LLM_TIMEOUT = 30.0
MAX_PROMPT_ENTRIES = 16              # 提示词里带几条 active 条目（防无限膨胀）
MAX_PROMPT_RETIRED = 8               # 提示词里带几条退役条目
MAX_PROMPT_EVENTS = 6                # 提示词里带几张最近事件卡
MAX_PROMPT_ENTRY_CHARS = 140         # 单条目在提示词里的上限（只截断）
MAX_CHANGE_NOTE_CHARS = 160          # change_note 上限
ATTEMPT_KEEP_ROUNDS = 3              # llm_attempts 留最近几轮（防状态无限增长）

TYPE_LABELS = {
    "pc": "调查员", "npc": "人物", "item": "物品",
    "place": "地点", "org": "组织", "unknown": "存在",
}
SUMMARY_KIND_ORDER = ("identity", "relation", "possession", "location", "event")
_TERMINATORS = "。！？!?…"
_JSONISH_RE = re.compile(r"^\s*[\{\[]")
_WS_RE = re.compile(r"\s+")


# ============================================================
# 开关 / LLM 句柄
# ============================================================
def enabled() -> bool:
    """开关：ENTITY_BRIEF_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "ENTITY_BRIEF_ENABLED", False))


def llm_enabled() -> bool:
    """开关：ENTITY_BRIEF_LLM 缺省 0（运行时读，测试可 patch）。

    只有 ENTITY_BRIEF_ENABLED 也开时才有意义（钩子先判 enabled）。
    """
    return bool(getattr(config, "ENTITY_BRIEF_LLM", False))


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
# 小工具
# ============================================================
def _text(value, limit: int = MAX_FIELD_CHARS) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _norm_name(text) -> str:
    """名字/别名归一（单源 = entity_scan.normalize_mention）。"""
    try:
        s = _normalize_mention(str(text or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        s = str(text or "").strip()
    return _WS_RE.sub("", s)


def _cmp_key(text) -> str:
    """字面比较 key：归一 + 去空白/标点（不改写原文，只用于去重）。"""
    return "".join(ch for ch in _norm_name(text)
                   if ch not in "「」『』“”\"'‘’《》〈〉()（）[]【】{}"
                   ",，.。;；:：!！?？、…—-– ").casefold()


def _ensure_period(text: str) -> str:
    text = _text(text, MAX_SUMMARY_CHARS)
    if not text:
        return ""
    if text[-1] not in _TERMINATORS:
        text += "。"
    return text


def _clip_sentences(text: str, max_sentences: int = MAX_SUMMARY_SENTENCES,
                    limit: int = MAX_SUMMARY_CHARS) -> str:
    """按句读截到最多 max_sentences 句（只截断，不改写内容）。"""
    s = _text(text, MAX_SUMMARY_CHARS)
    if not s:
        return ""
    out: list[str] = []
    count = 0
    for ch in s:
        out.append(ch)
        if ch in _TERMINATORS:
            count += 1
            if count >= max(1, int(max_sentences)):
                break
    clipped = "".join(out).strip()
    if not clipped:
        return ""
    if clipped[-1] not in _TERMINATORS:
        clipped += "。"
    return clipped[:limit]


def _strip_ids(text: str, ids) -> str:
    """从叙事文本里抹掉条目/实体 ID（防止把程序侧标识带进 KP 面）。"""
    s = str(text or "")
    ordered = sorted({str(x or "").strip() for x in (ids or ())
                      if str(x or "").strip()},
                     key=len, reverse=True)
    for ident in ordered:
        s = s.replace(ident, "")
    return s


def _narrative(text, *, ids=(), limit: int = MAX_FIELD_CHARS) -> str:
    """条目文本 → 可进 brief 的叙事文本。

    只接受普通短句：空串、JSON 形态、带 ``entry_id``/``quote`` 字段名的原始
    结构化文本一律丢弃（不出现条目 ID、quote、JSON 字段）。
    """
    s = str(text or "").strip()
    if not s:
        return ""
    if _JSONISH_RE.match(s):
        return ""
    if "entry_id" in s or '"quote"' in s or "'quote'" in s:
        return ""
    s = _WS_RE.sub(" ", s)
    s = _strip_ids(s, ids)
    return s.strip()[:limit]


# ============================================================
# 只读取数
# ============================================================
def _entity_index(state) -> dict[str, dict]:
    """读当前实体索引 → ``{entity_id: {id, name, type, aliases}}``（只读）。"""
    out: dict[str, dict] = {}
    if state is None:
        return out
    try:
        known = _known_entities(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        known = []
    types: dict[str, str] = {}
    try:
        for ent in state.list_entities(only_world=False) or []:
            if isinstance(ent, dict) and ent.get("id"):
                types[str(ent["id"])] = _text(ent.get("type"), 40) or "unknown"
    except Exception:      # noqa: BLE001 - 类型读失败不影响名字/别名
        pass
    for ent in known or []:
        if not isinstance(ent, dict):
            continue
        eid = _text(ent.get("id"), 80)
        if not eid:
            continue
        name = _norm_name(ent.get("name"))
        aliases = [a for a in (_norm_name(x) for x in (ent.get("aliases") or []))
                   if a and a != name]
        out[eid] = {"id": eid, "name": name,
                    "type": types.get(eid, "unknown"),
                    "aliases": list(dict.fromkeys(aliases))}
    return out


def _active_entries(state, entity_id: str) -> list[dict]:
    """读 active 条目（superseded / valid_to>0 双保险排除）；坏档 → []。"""
    try:
        rows = _entity_model.list_entries(state, entity_id, active_only=True)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            valid_to = int(row.get("valid_to") or 0)
        except (TypeError, ValueError):
            valid_to = 0
        if valid_to > 0 or str(row.get("superseded_by") or "").strip():
            continue
        out.append(dict(row))
    return out


def _recent_events(state, round_no: int) -> list[tuple[int, dict]]:
    """最近事件卡 ``[(round, event), …]``（时间序，最多 MAX_EVENT_ROUNDS 轮；只读）。"""
    if state is None:
        return []
    try:
        rounds = _event_chain.list_rounds(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    cur = int(round_no or 0)
    if cur <= 0:
        cur = max(rounds) if rounds else 0
    eligible = [r for r in rounds if 0 < r <= cur][-MAX_EVENT_ROUNDS:]
    out: list[tuple[int, dict]] = []
    for r in eligible:
        try:
            card = _event_chain.get_card(state, r)
        except Exception:      # noqa: BLE001 - 只读防呆
            continue
        if not isinstance(card, dict):
            continue
        for ev in card.get("events") or []:
            if isinstance(ev, dict):
                out.append((r, ev))
    return out


def _event_hits(ev: dict, entity_id: str, names: set[str]) -> bool:
    """事件卡 who/target 是否命中该实体（先 id 字段，再规范名/别名精确匹配）。"""
    for key in ("who_entity_id", "target_entity_id"):
        if str(ev.get(key) or "").strip() == entity_id:
            return True
    for key in ("who", "target"):
        val = _norm_name(ev.get(key))
        if val and val in names:
            return True
    return False


def _event_text(round_no: int, ev: dict) -> str:
    """事件卡 → last_seen 一句（只用 who/action/target，不渲染 quote/证据）。"""
    who = _text(ev.get("who"), 60)
    action = _text(ev.get("action"), 80)
    target = _text(ev.get("target"), 60)
    body = f"{who}{action}{target}".strip() or action or who
    if not body:
        return ""
    return _ensure_period(f"R{round_no} {body}")


def _last_seen(events, entity_id: str, names: set[str]) -> str:
    """最近一张命中实体的事件卡 → last_seen；无命中 → ""。"""
    last = ""
    for r, ev in events or []:
        if _event_hits(ev, entity_id, names):
            last = _event_text(r, ev)
    return last


def _current(placement: dict, index: dict[str, dict], *,
             name: str, etype: str) -> str:
    """坐标 → current 一句；只用实体名与 slot，不出现 entity_id。"""
    placement = placement if isinstance(placement, dict) else {}

    def _nm(eid: str) -> str:
        info = index.get(str(eid or ""))
        return _text((info or {}).get("name"), 60)

    scene = _text(placement.get("scene_id"), 80)
    parent = _text(placement.get("parent_id"), 80)
    coord = _text(placement.get("coord"), 120)
    scene_name = _nm(scene)
    parent_name = _nm(parent)
    slot = ""
    parts = [p for p in coord.split("/") if p]
    if parts:
        tail = parts[-1]
        if tail not in (scene, parent) and not _looks_like_id(tail):
            slot = _text(tail, 40)

    if scene_name and parent_name:
        if slot:
            return _ensure_period(f"现在在{scene_name}，{parent_name}旁（{slot}）")
        return _ensure_period(f"现在在{scene_name}，{parent_name}旁")
    if scene_name and slot:
        return _ensure_period(f"现在在{scene_name}{slot}")
    if scene_name:
        return _ensure_period(f"现在在{scene_name}")
    if parent_name and slot:
        return _ensure_period(f"现在在{parent_name}旁（{slot}）")
    if parent_name:
        return _ensure_period(f"现在在{parent_name}旁")
    if etype == "place" and name:
        return _ensure_period(f"现在在{name}")
    return "现在位置不明。"


def _looks_like_id(text: str) -> bool:
    """坐标尾段是否像 entity_id（如 npc_3 / place_1）；是则不写进叙事。"""
    return bool(re.fullmatch(r"[a-z]+_\d+", str(text or "").strip()))


# ============================================================
# 组装
# ============================================================
def _summary(active: list[dict], *, name: str, etype: str, ids) -> str:
    """按固定 kind 序取 active 条目短句拼 summary（1–3 句）；无条目 → 身份。"""
    chunks: list[str] = []
    seen: set[str] = set()
    for kind in SUMMARY_KIND_ORDER:
        for row in active:
            if str(row.get("kind") or "") != kind:
                continue
            content = _narrative(row.get("content"), ids=ids)
            if not content:
                continue
            # 登记层写的「名称条目」不是叙事句：与实体名同值 → 跳过。
            if kind == "identity" and _cmp_key(content) == _cmp_key(name):
                continue
            # PC possessions 才并入；其它实体的 possession 不扩写。
            if kind == "possession" and etype != "pc":
                continue
            key = _cmp_key(content)
            if not key or key in seen:
                continue
            seen.add(key)
            chunks.append(content)
            if len(chunks) >= MAX_SUMMARY_SENTENCES:
                break
        if len(chunks) >= MAX_SUMMARY_SENTENCES:
            break
    if not chunks:
        label = TYPE_LABELS.get(etype, "存在")
        return _ensure_period(f"{name}，{label}")
    joined = "".join(c if c[-1] in _TERMINATORS else f"{c}。"
                     for c in chunks)
    return _clip_sentences(joined, MAX_SUMMARY_SENTENCES)


def _relations(active: list[dict], *, name: str, ids) -> list[str]:
    """active relation 条目 → relations（去重、限 5；不出现条目 ID）。"""
    out: list[str] = []
    seen: set[str] = set()
    for row in active:
        if str(row.get("kind") or "") != "relation":
            continue
        content = _narrative(row.get("content"), ids=ids)
        content = content.rstrip("。；;，, ")
        key = _cmp_key(content)
        if not content or not key or key in seen:
            continue
        if key == _cmp_key(name):
            continue
        seen.add(key)
        out.append(content)
        if len(out) >= MAX_RELATIONS:
            break
    return out


def _compose(state, entity_id: str, round_no: int, *,
             index: dict[str, dict] | None = None,
             events: list[tuple[int, dict]] | None = None) -> dict:
    """读数 + 组装一个 brief（不读写 cache；cache 由调用方处理）。"""
    info = (index or _entity_index(state)).get(entity_id, {})
    name = _text(info.get("name"), 80)
    etype = _text(info.get("type"), 40) or "unknown"
    if not name:
        try:
            ent = state.get_entity(entity_id) or {}
        except Exception:      # noqa: BLE001 - 只读防呆
            ent = {}
        name = _text((((ent.get("data") or {}).get("core") or {}).get("name")), 80)
        etype = _text(ent.get("type"), 40) or etype

    active = _active_entries(state, entity_id)
    source_entries = [str(row.get("entry_id") or "") for row in active
                      if str(row.get("entry_id") or "").strip()]
    source_entries = list(dict.fromkeys(source_entries))

    try:
        placement = _entity_model.get_placement(state, entity_id)
    except Exception:      # noqa: BLE001 - 只读防呆
        placement = {}
    if events is None:
        events = _recent_events(state, round_no)

    ids = list(source_entries) + [entity_id] + list((index or {}).keys())
    names = {_norm_name(name)} if name else set()
    names.update(_norm_name(a) for a in (info.get("aliases") or []))
    names.discard("")

    current = _current(placement, index or {}, name=name, etype=etype)
    last_seen = _last_seen(events, entity_id, names)
    return {
        "entity_id": entity_id,
        "name": name,
        "type": etype,
        "summary": _summary(active, name=name, etype=etype, ids=ids),
        "current": current,
        "relations": _relations(active, name=name, ids=ids),
        "last_seen": last_seen,
        "source_entries": source_entries,
        "built_round": int(round_no or 0),
    }


# ============================================================
# cache（只落自有扩展类型）
# ============================================================
def _ensure_type(state) -> None:
    state.register_type(
        STATE_TYPE, version=1,
        description="EntityBrief 影子：实体叙事概述 cache + 报告（last/rounds；只读审计）")


def _cache_get(state, entity_id: str) -> dict | None:
    try:
        raw = state.get_data(STATE_TYPE, entity_id, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    return raw if isinstance(raw, dict) else None


def _cache_put(state, brief: dict) -> None:
    _ensure_type(state)
    state.set_data(STATE_TYPE, str(brief.get("entity_id") or ""), brief,
                   source=MODULE_NAME)


# ============================================================
# 版本留存（旧 brief；每实体最近 KEEP_VERSIONS 条）
# ============================================================
def _ensure_versions_type(state) -> None:
    state.register_type(
        VERSIONS_TYPE, version=1,
        description="EntityBrief 旧版本留存（每实体最近 20 条；只读审计）")


def versions_for(state, entity_id) -> list[dict]:
    """读某实体的旧版本链（旧→新；坏档/无记录 → []；只读）。"""
    eid = str(entity_id or "").strip()
    if state is None or not eid:
        return []
    try:
        raw = state.get_data(VERSIONS_TYPE, eid, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    if not isinstance(raw, list):
        return []
    return [dict(row) for row in raw if isinstance(row, dict)]


def _version_row(brief: dict, round_no: int) -> dict:
    """旧 brief → 一条版本记录（只留叙事字段与来源，不带缓存内部键）。"""
    return {
        "archived_round": int(round_no or 0),
        "built_round": int(brief.get("built_round") or 0),
        "summary": str(brief.get("summary") or ""),
        "current": str(brief.get("current") or ""),
        "relations": [str(x) for x in (brief.get("relations") or [])
                      if str(x).strip()],
        "last_seen": str(brief.get("last_seen") or ""),
        "source_entries": [str(x) for x in (brief.get("source_entries") or [])
                           if str(x).strip()],
        "change_note": str(brief.get("change_note") or ""),
    }


def _version_append(state, entity_id: str, old_brief: dict,
                    round_no: int) -> list[dict]:
    """把旧 brief 追加进版本链（保留最近 KEEP_VERSIONS 条），返回追加后的链。"""
    _ensure_versions_type(state)
    eid = str(entity_id or "").strip()
    rows = versions_for(state, eid)
    rows.append(_version_row(old_brief, round_no))
    rows = rows[-KEEP_VERSIONS:]
    state.set_data(VERSIONS_TYPE, eid, rows, source=MODULE_NAME)
    return rows


# ============================================================
# 每实体每轮最多 1 次：llm_attempts（round 标记）
# ============================================================
def _attempts(state) -> dict:
    try:
        raw = state.get_data(STATE_TYPE, ATTEMPTS_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return {str(k): v for k, v in (raw or {}).items()} \
        if isinstance(raw, dict) else {}


def _mark_attempt(state, entity_id: str, round_no: int) -> None:
    """记「本实体本轮已尝试过 LLM」（成功/失败都记，保证每轮最多 1 次）。"""
    _ensure_type(state)
    r = int(round_no or 0)
    rows = {k: v for k, v in _attempts(state).items()
            if isinstance(v, int) and v >= r - ATTEMPT_KEEP_ROUNDS}
    rows[str(entity_id or "")] = r
    state.set_data(STATE_TYPE, ATTEMPTS_KEY, rows, source=MODULE_NAME)


def _cached_summary_source(cached: dict) -> tuple:
    """缓存命中判据：只有 source_entries 与身份字段相同才复用叙事。"""
    return (tuple(str(x) for x in cached.get("source_entries") or []),
            str(cached.get("name") or ""), str(cached.get("type") or ""))


def _build_brief_ex(state, entity_id: str, *, round_no: int,
                    use_cache: bool = True,
                    index: dict[str, dict] | None = None,
                    events: list[tuple[int, dict]] | None = None) -> tuple[dict, bool]:
    """组装 brief → ``(brief, cache_hit)``；不存在实体 → ``({}, False)``。"""
    eid = str(entity_id or "").strip()
    if state is None or not eid:
        return {}, False
    try:
        exists = state.get_entity(eid) is not None
    except Exception:      # noqa: BLE001 - 只读防呆
        exists = False
    if not exists:
        return {}, False

    index = index if index is not None else _entity_index(state)
    if events is None:
        events = _recent_events(state, round_no)
    fresh = _compose(state, eid, round_no, index=index, events=events)

    if not use_cache:
        return fresh, False

    cached = _cache_get(state, eid)
    hit = False
    if cached is not None:
        same_source = _cached_summary_source(cached) == _cached_summary_source(fresh)
        cached_summary = cached.get("summary")
        if same_source and isinstance(cached_summary, str) and cached_summary:
            # 概述只由 active 条目决定：source_entries 没变 → 复用；
            # current/last_seen 依赖坐标/事件卡，按本次只读结果重算。
            fresh["summary"] = cached_summary
            rel = cached.get("relations")
            if isinstance(rel, list):
                fresh["relations"] = [str(x) for x in rel if str(x).strip()]
            try:
                fresh["built_round"] = int(cached.get("built_round")
                                           or fresh.get("built_round") or 0)
            except (TypeError, ValueError):
                pass
            hit = True

    if not hit:
        _cache_put(state, fresh)
    return fresh, hit


def build_brief(state, entity_id, *, round_no, use_cache: bool = True) -> dict:
    """生成单个实体的叙事概述。

    · 数据：active entries + placement + PC possessions（若 PC）+ 最近事件卡；
    · 输出：entity_id/name/type/summary/current/relations/last_seen/
      source_entries/built_round；
    · narrative 字段不出现条目 ID / quote / JSON 字段；
    · superseded 不进；无条目 → 只写身份/当前位置；
    · 只读实体/条目/坐标，不写 state；唯一写入面是自有 cache。
    """
    brief, _hit = _build_brief_ex(state, entity_id, round_no=int(round_no or 0),
                                  use_cache=use_cache)
    return brief


# ============================================================
# 1 跳：种子 + 最近事件卡关联实体 → 最多 3 个 brief
# ============================================================
def _resolve_seed(state, seed, index: dict[str, dict]) -> str:
    """把 seed（entity_id 或名字/别名）解析到已登记实体；解析不到 → ""。"""
    if isinstance(seed, dict):
        seed = seed.get("entity_id") or seed.get("id") or seed.get("name") or ""
    raw = str(seed or "").strip()
    if not raw:
        return ""
    if raw in index:
        return raw
    key = _cmp_key(raw)
    for eid, info in index.items():
        if key and (key == _cmp_key(info.get("name"))
                    or key in {_cmp_key(a) for a in (info.get("aliases") or [])}):
            return eid
    return ""


def _context_ids(state, seeds, *, round_no: int, index: dict[str, dict],
                 events, max_entities: int) -> list[str]:
    """种子实体 → 最近事件卡 who/target 命中实体，去重截断到 max_entities。"""
    ids: list[str] = []
    if isinstance(seeds, (str, dict)):
        seeds = [seeds]
    for seed in seeds or []:
        eid = _resolve_seed(state, seed, index)
        if eid and eid not in ids:
            ids.append(eid)
        if len(ids) >= max_entities:
            return ids[:max_entities]
    # 最近事件卡关联实体（新→旧；只收已登记实体）。
    for _r, ev in reversed(events or []):
        for key in ("who_entity_id", "target_entity_id"):
            eid = str(ev.get(key) or "").strip()
            if eid and eid in index and eid not in ids:
                ids.append(eid)
                if len(ids) >= max_entities:
                    return ids[:max_entities]
    return ids[:max_entities]


def _brief_for_context_ex(state, seeds, *, max_entities: int = MAX_BRIEFS,
                          round_no: int | None = None) -> list[tuple[dict, bool]]:
    """``brief_for_context`` 的内部版：返回 ``[(brief, cache_hit), …]``。"""
    if state is None:
        return []
    try:
        limit = int(max_entities)
    except (TypeError, ValueError):
        limit = MAX_BRIEFS
    limit = max(0, min(limit, MAX_BRIEFS))
    if limit <= 0:
        return []
    try:
        cur = int(round_no if round_no is not None else state.get_round())
    except Exception:      # noqa: BLE001 - 只读防呆
        cur = 0
    index = _entity_index(state)
    events = _recent_events(state, cur)
    ids = _context_ids(state, seeds, round_no=cur, index=index,
                       events=events, max_entities=limit)
    out: list[tuple[dict, bool]] = []
    for eid in ids:
        brief, hit = _build_brief_ex(state, eid, round_no=cur,
                                     index=index, events=events)
        if brief:
            out.append((brief, hit))
    return out


def brief_for_context(state, seeds, max_entities: int = 3,
                      *, round_no: int | None = None) -> list[dict]:
    """种子实体 + 最近事件卡关联实体的 brief（最多 3 个；只返回 brief，不返回条目）。"""
    return [brief for brief, _hit in _brief_for_context_ex(
        state, seeds, max_entities=max_entities, round_no=round_no)]


# ============================================================
# 编排 / 报告
# ============================================================
def _seed_ids(state, round_text: str, round_no: int, index: dict[str, dict],
              events, limit: int = MAX_BRIEFS) -> list[str]:
    """本轮要出 brief 的种子实体（≤3）。

    优先：同轮 entity_coref 报告的 bound_entity_ids → 正文里出现的
    规范名/别名 → 最近事件卡 who/target 实体 → 有 active 条目的实体（兜底）。
    只读，不注册、不改任何实体。
    """
    ids: list[str] = []

    def _add(eid) -> None:
        eid = str(eid or "").strip()
        if eid and eid in index and eid not in ids and len(ids) < limit:
            ids.append(eid)

    # ① 同轮 coref 报告（若有）
    try:
        coref = state.get_data("entity_coref", "last", None)
    except Exception:      # noqa: BLE001 - 只读防呆
        coref = None
    if isinstance(coref, dict):
        try:
            same_round = int(coref.get("round") or 0) == int(round_no or 0)
        except (TypeError, ValueError):
            same_round = False
        if same_round:
            for eid in coref.get("bound_entity_ids") or []:
                _add(eid)
            for row in coref.get("mentions") or []:
                if isinstance(row, dict) and str(row.get("status") or "") == "bound":
                    _add(row.get("entity_id"))

    # ② 正文里出现的规范名/别名（字面包含）
    if len(ids) < limit and round_text:
        text = _norm_name(round_text)
        for eid, info in index.items():
            names = [_norm_name(info.get("name"))]
            names.extend(_norm_name(a) for a in (info.get("aliases") or []))
            if any(n and len(n) >= 2 and n in text for n in names):
                _add(eid)
            if len(ids) >= limit:
                break

    # ③ 最近事件卡 who/target
    if len(ids) < limit:
        for _r, ev in reversed(events or []):
            for key in ("who_entity_id", "target_entity_id"):
                _add(ev.get(key))
                if len(ids) >= limit:
                    break
            if len(ids) >= limit:
                break

    # ④ 兜底：有 active 条目的实体（仍最多 3；只为报告有读数）
    if len(ids) < limit:
        for eid in index:
            if len(ids) >= limit:
                break
            if _active_entries(state, eid):
                _add(eid)
    return ids


def _save_report(state, report: dict) -> None:
    _ensure_type(state)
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


def _narrative_fields(brief: dict) -> str:
    """brief 的叙事字段拼成一段（测试/审计用；不含 source_entries 等元数据）。"""
    parts = [str(brief.get("summary") or ""),
             str(brief.get("current") or ""),
             str(brief.get("last_seen") or "")]
    parts.extend(str(x) for x in (brief.get("relations") or []))
    return "".join(parts)


def run_shadow(state, round_no: int, *, seeds=None, round_text: str = "",
               max_entities: int = MAX_BRIEFS, save: bool = True) -> dict:
    """跑一轮 EntityBrief：取种子 → 最多 3 个 brief → 落自有报告。

    只读实体/条目/坐标/事件卡；写入面只有 ``state.typed_data.entity_brief``
    （cache + last/rounds）。任何单实体失败只记 errors，不抛、不断轮。
    """
    r = int(round_no or 0)
    report: dict = {"round": r, "seeds": [], "briefs": [],
                    "counts": {"entities": 0, "built": 0, "cached": 0,
                               "errors": 0},
                    "errors": []}
    if state is None or r <= 0:
        report["error"] = "no_state_or_round"
        return report
    try:
        index = _entity_index(state)
        events = _recent_events(state, r)
        if seeds is None:
            ids = _seed_ids(state, round_text, r, index, events,
                            limit=max(0, min(int(max_entities or 0), MAX_BRIEFS)))
        else:
            ids = _context_ids(state, seeds, round_no=r, index=index,
                               events=events,
                               max_entities=max(0, min(int(max_entities or 0),
                                                       MAX_BRIEFS)))
        report["seeds"] = list(ids)
        briefs: list[dict] = []
        built = cached = 0
        for eid in ids:
            try:
                brief, hit = _build_brief_ex(state, eid, round_no=r,
                                             index=index, events=events)
            except Exception as exc:      # noqa: BLE001 - 单实体失败不阻断
                report["errors"].append(
                    {"entity_id": eid, "error": f"{type(exc).__name__}: {exc}"})
                continue
            if not brief:
                report["errors"].append({"entity_id": eid, "error": "missing"})
                continue
            briefs.append(brief)
            if hit:
                cached += 1
            else:
                built += 1
        report["briefs"] = briefs
        report["counts"] = {"entities": len(briefs), "built": built,
                            "cached": cached, "errors": len(report["errors"])}
        # 自检：narrative 字段不得出现条目 ID / quote / JSON 字段。
        leaked: list[dict] = []
        for brief in briefs:
            text = _narrative_fields(brief)
            entry_ids = [str(x) for x in brief.get("source_entries") or []]
            if any(x and x in text for x in entry_ids):
                leaked.append({"entity_id": brief.get("entity_id"),
                               "kind": "entry_id"})
            if "entry_id" in text or '"quote"' in text or "'quote'" in text:
                leaked.append({"entity_id": brief.get("entity_id"),
                               "kind": "json_field"})
            if _JSONISH_RE.match(text):
                leaked.append({"entity_id": brief.get("entity_id"),
                               "kind": "json"})
        report["narrative_leaks"] = leaked
    except Exception as exc:      # noqa: BLE001 - 旁路绝不阻断本轮
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if save:
            try:
                _save_report(state, report)
            except Exception as exc:      # noqa: BLE001 - 报告落盘失败不影响本轮
                report["report_error"] = f"{type(exc).__name__}: {exc}"
    return report


# ============================================================
# LLM 增量维护
# ============================================================
def _source_ids(active: list[dict]) -> list[str]:
    """active 条目 → source_entries（去重保序；空编号不记）。"""
    return list(dict.fromkeys(
        str(row.get("entry_id") or "") for row in active or []
        if str(row.get("entry_id") or "").strip()))


def _entries_by_id(state, entity_id: str) -> dict[str, dict]:
    """该实体全部条目 ``{entry_id: row}``（含已失效；只读，坏档 → {}）。"""
    try:
        rows = _entity_model.list_entries(state, entity_id, active_only=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    out: dict[str, dict] = {}
    for row in rows or []:
        if isinstance(row, dict) and str(row.get("entry_id") or "").strip():
            out[str(row["entry_id"])] = dict(row)
    return out


def _entry_round(row: dict) -> int:
    for key in ("valid_from", "round"):
        try:
            val = int((row or {}).get(key) or 0)
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            return val
    return 0


def _latest_change_round(active: list[dict], new_ids) -> int:
    """本轮新增条目里最晚的成立轮次（「按最近变化排序」的口径）。"""
    wanted = {str(x) for x in (new_ids or [])}
    rounds = [_entry_round(row) for row in active or []
              if str(row.get("entry_id") or "") in wanted]
    return max(rounds) if rounds else 0


def collect_dirty(state, *, round_no: int = 0, index=None) -> list[dict]:
    """本轮 dirty 实体（按「最近变化轮次」降序，其次 entity_id）。

    dirty = active 条目的 source_entries 与缓存不一致，或缓存里还没有该实体；
    全局最多 ``LLM_MAX_DIRTY`` 个（调用方截断）；每实体每轮最多 1 次
    （``llm_attempts`` 里已记本轮的跳过）。只读，不写任何东西。
    """
    if state is None:
        return []
    r = int(round_no or 0)
    idx = index if index is not None else _entity_index(state)
    attempts = _attempts(state)
    out: list[dict] = []
    for eid in idx:
        if attempts.get(eid) == r:
            continue
        cached = _cache_get(state, eid)
        active = _active_entries(state, eid)
        source = _source_ids(active)
        old_source = [str(x) for x in (cached.get("source_entries") or [])] \
            if isinstance(cached, dict) else []
        if isinstance(cached, dict) and source == old_source:
            continue
        if not source and not old_source:
            continue      # 没条目也没历史档案：不维护（无事实可写）
        new_ids = [x for x in source if x not in old_source]
        retired_ids = [x for x in old_source if x not in source]
        out.append({
            "entity_id": eid,
            "active": active,
            "source_entries": source,
            "new_ids": new_ids,
            "retired_ids": retired_ids,
            "changed_round": _latest_change_round(active, new_ids),
            "cached": cached if isinstance(cached, dict) else None,
        })
    out.sort(key=lambda d: (-int(d.get("changed_round") or 0),
                            str(d.get("entity_id"))))
    return out


def _retired_rows(state, entity_id: str, retired_ids) -> list[dict]:
    """退役条目（缓存里有、本轮已失效）→ 行；读不到 → 空内容占位不写。"""
    wanted = [str(x) for x in (retired_ids or []) if str(x or "").strip()]
    if not wanted:
        return []
    by_id = _entries_by_id(state, entity_id)
    out: list[dict] = []
    for eid in wanted:
        row = by_id.get(eid)
        if isinstance(row, dict):
            out.append(dict(row))
    return out


SYSTEM_PROMPT_BRIEF = (
    "你是档案整理员。你在维护一份「某个对象」的当前档案：只做改写与删减，"
    "不写新剧情、不推断材料里没有的事实、不替它编造经历。\n"
    "材料包括：一份旧档案、当前仍有效的事实条目（每条带编号）、本轮新增事实、"
    "本轮作废的事实、当前位置、最近发生的事。\n"
    "要求：\n"
    "1. 只改受影响的部分；本轮事实没碰到的内容（长期身份、稳定关系、性格"
    "特征）尽量原样保留，不要丢。\n"
    "2. 本轮作废的事实必须从档案里删掉，之后不能再出现。\n"
    "3. 本轮新增事实写进档案；位置/归属变化写进 current。\n"
    "4. 档案是给人读的叙述文字：不要出现条目编号，不要出现 quote、entry_id "
    "这类字段名，不要贴 JSON 或原文长段。\n"
    "输出一个 JSON 对象：{\"summary\":\"…\",\"current\":\"…\","
    "\"relations\":[\"…\"],\"last_seen\":\"…\",\"change_note\":\"…\","
    "\"source_entries\":[\"…\"]}\n"
    "summary 1–3 句；current 一句；relations 最多 5 条短句；last_seen 一句"
    "（没变化就保留旧值）；change_note 一句话说明这次改了什么；"
    "source_entries 只写在字段里，填你这次核对/用到的条目编号（照抄材料里的"
    "编号，至少 1 个）。\n"
    "只输出一个 JSON 对象，不要解释、不要代码围栏。"
)


def _render_entry_lines(rows, *, with_ids: bool = True,
                        limit: int = MAX_PROMPT_ENTRIES,
                        ids=None) -> str:
    """条目行 → 提示词文本（只截断，不改写；可选是否带编号）。"""
    wanted = {str(x) for x in ids} if ids is not None else None
    lines: list[str] = []
    for row in rows or []:
        if len(lines) >= limit:
            break
        eid = str(row.get("entry_id") or "")
        if wanted is not None and eid not in wanted:
            continue
        content = _narrative(row.get("content"), limit=MAX_PROMPT_ENTRY_CHARS)
        if not content:
            continue
        kind = str(row.get("kind") or "")
        if with_ids:
            lines.append(f"- [{eid}]（{kind}）{content}")
        else:
            lines.append(f"- （{kind}）{content}")
    return "\n".join(lines) if lines else "（无）"


def _render_events(events, entity_id: str, names: set[str]) -> str:
    """最近事件卡 → 提示词文本（先取命中该实体的，没有就取最近几条）。"""
    hits = [_event_text(r, ev) for r, ev in (events or [])
            if _event_hits(ev, entity_id, names)]
    if not hits:
        hits = [_event_text(r, ev) for r, ev in (events or [])]
    hits = [x for x in hits if x]
    return "\n".join(f"- {x}" for x in hits[-MAX_PROMPT_EVENTS:]) or "（无）"


def build_update_messages(*, name: str, etype: str, old_brief,
                          active: list[dict], new_ids, retired_rows,
                          current: str, events, entity_id: str,
                          aliases=()) -> list[dict]:
    """构造一次增量维护调用（system + user）；纯函数，无副作用。"""
    old = old_brief if isinstance(old_brief, dict) else {}
    rels = [str(x) for x in (old.get("relations") or []) if str(x).strip()]
    names = {_norm_name(name)} if name else set()
    names.update(_norm_name(a) for a in (aliases or []))
    names.discard("")
    user = (
        f"【对象】{name or '（未命名）'}（{TYPE_LABELS.get(etype, '存在')}）\n\n"
        f"【旧档案】\n"
        f"summary：{str(old.get('summary') or '') or '（还没有档案）'}\n"
        f"current：{str(old.get('current') or '') or '（空）'}\n"
        f"relations：{'；'.join(rels) or '（空）'}\n"
        f"last_seen：{str(old.get('last_seen') or '') or '（空）'}\n\n"
        f"【当前有效条目】\n{_render_entry_lines(active)}\n\n"
    )
    if new_ids:
        new_lines = _render_entry_lines(active, ids=new_ids)
        user += f"【本轮新增条目】\n{new_lines}\n\n"
    if retired_rows:
        retired_lines = _render_entry_lines(retired_rows, with_ids=False,
                                            limit=MAX_PROMPT_RETIRED)
        user += f"【本轮作废条目（必须从档案里删掉）】\n{retired_lines}\n\n"
    user += (f"【当前位置】\n{str(current or '') or '（未知）'}\n\n"
             f"【最近事件】\n{_render_events(events, entity_id, names)}")
    return [{"role": "system", "content": SYSTEM_PROMPT_BRIEF},
            {"role": "user", "content": user}]


def parse_brief_update(raw: str) -> tuple[dict, str]:
    """LLM 原文 → (update, error)；只做 JSON 解析，不做字段校验。"""
    obj = _extract_json(raw or "")
    if not obj:
        return {}, "json_not_found"
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as exc:
        return {}, f"json_decode:{exc}"
    if not isinstance(data, dict):
        return {}, "not_object"
    return data, ""


def _leak_kind(text: str, ids) -> str:
    """叙事文本里不该出现的东西：条目编号 / quote·entry_id 字段名 / JSON 开头。"""
    s = str(text or "")
    if not s.strip():
        return ""
    for ident in ids or ():
        if str(ident or "").strip() and str(ident) in s:
            return "entry_id"
    if "entry_id" in s or '"quote"' in s or "'quote'" in s:
        return "json_field"
    if _JSONISH_RE.match(s):
        return "json"
    return ""


def validate_brief_update(data, *, active_ids=(), retired_ids=(),
                          fallback=None) -> tuple[dict, list[str]]:
    """程序校验一次 LLM 输出。

    返回 ``(update, reasons)``：reasons 非空 = 整条更新不采用（回退旧 brief）。
    只做客观校验：JSON 对象、summary 非空、叙事字段无编号/quote/JSON、
    source_entries 必填且属于当前 active 编号；不改写语义、不猜意图。
    """
    reasons: list[str] = []
    notes: list[str] = []
    if not isinstance(data, dict):
        return {}, ["not_object"]
    active_ids = [str(x) for x in (active_ids or []) if str(x or "").strip()]
    retired_ids = [str(x) for x in (retired_ids or []) if str(x or "").strip()]
    base = fallback if isinstance(fallback, dict) else {}
    leaks = list(dict.fromkeys(active_ids + retired_ids))

    summary = _text(data.get("summary"), MAX_SUMMARY_CHARS)
    if not summary:
        reasons.append("summary_empty")
    else:
        kind = _leak_kind(summary, leaks)
        if kind:
            reasons.append(f"summary_{kind}")
        summary = _clip_sentences(summary, MAX_SUMMARY_SENTENCES)

    current = _text(data.get("current"), MAX_FIELD_CHARS)
    if current:
        kind = _leak_kind(current, leaks)
        if kind:
            reasons.append(f"current_{kind}")
    else:
        current = _text(base.get("current"), MAX_FIELD_CHARS)

    last_seen = _text(data.get("last_seen"), MAX_FIELD_CHARS)
    if last_seen:
        kind = _leak_kind(last_seen, leaks)
        if kind:
            reasons.append(f"last_seen_{kind}")
    else:
        last_seen = _text(base.get("last_seen"), MAX_FIELD_CHARS)

    relations: list[str] = []
    raw_rel = data.get("relations")
    if raw_rel is None:
        raw_rel = []
    if not isinstance(raw_rel, list):
        reasons.append("relations_not_list")
        raw_rel = []
    seen: set[str] = set()
    for item in raw_rel:
        rel = _text(item, MAX_FIELD_CHARS).rstrip("。；;，, ")
        if not rel:
            continue
        kind = _leak_kind(rel, leaks)
        if kind:
            reasons.append(f"relations_{kind}")
            continue
        key = _cmp_key(rel)
        if not key or key in seen:
            continue
        seen.add(key)
        relations.append(rel)
        if len(relations) >= MAX_RELATIONS:
            break

    raw_src = data.get("source_entries")
    kept_src: list[str] = []
    if not isinstance(raw_src, list):
        reasons.append("source_entries_missing")
    else:
        unknown: list[str] = []
        active_set = set(active_ids)
        for item in raw_src:
            val = _text(item, MAX_FIELD_CHARS)
            if not val:
                continue
            if val in active_set:
                if val not in kept_src:
                    kept_src.append(val)
            else:
                unknown.append(val)
        if unknown:
            notes.append("source_entries_unknown:" + ",".join(unknown[:5]))
        if active_ids and not kept_src:
            reasons.append("source_entries_empty")

    change_note = _text(data.get("change_note"), MAX_CHANGE_NOTE_CHARS)
    if change_note:
        change_note = _strip_ids(change_note, leaks)
        change_note = _text(change_note, MAX_CHANGE_NOTE_CHARS)

    if reasons:
        return {}, list(dict.fromkeys(reasons))
    return {
        "summary": summary,
        "current": current,
        "relations": relations,
        "last_seen": last_seen,
        "change_note": change_note,
        "source_entries": kept_src,
        "notes": notes,
    }, []


async def _call_llm(llm, messages: list[dict]) -> str:
    """单次 stream_chat → 文本（与 entity_coref 同款：不重发、不重试循环）。"""
    raw = ""
    async for ev in llm.stream_chat(messages, None,
                                    temperature=LLM_TEMPERATURE,
                                    max_tokens=LLM_MAX_TOKENS,
                                    allow_empty=True):
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "delta":
            raw += str(ev.get("text") or "")
        elif ev.get("type") == "stream_reset":
            raw = ""
    return raw


async def update_brief_llm(state, entity_id, *, round_no: int,
                           llm=None, index=None, events=None,
                           dirty=None) -> dict:
    """对一个 dirty 实体做一次 LLM 增量维护（每实体每轮最多 1 次）。

    返回 ``{entity_id, status(updated|fallback), reason, brief, old_brief,
    versions, llm_calls, latency_ms, notes}``；永不抛异常。
    status=fallback 时不写缓存、不追加版本（回退旧 brief，不写空）。
    """
    eid = str(entity_id or "").strip()
    r = int(round_no or 0)
    rep: dict = {"entity_id": eid, "status": "fallback", "reason": "",
                 "brief": {}, "old_brief": {}, "versions": 0,
                 "llm_calls": 0, "latency_ms": 0, "notes": []}
    if state is None or not eid:
        rep["reason"] = "no_state"
        return rep
    try:
        info = dirty if isinstance(dirty, dict) else {}
        if index is None:
            index = _entity_index(state)
        if events is None:
            events = _recent_events(state, r)
        active = info.get("active")
        if active is None:
            active = _active_entries(state, eid)
        active = [dict(row) for row in (active or []) if isinstance(row, dict)]
        source = _source_ids(active)
        new_ids = [str(x) for x in (info.get("new_ids") or [])]
        retired_ids = [str(x) for x in (info.get("retired_ids") or [])]
        cached = _cache_get(state, eid)
        old = dict(cached) if isinstance(cached, dict) else {}
        rep["old_brief"] = old
        fresh = _compose(state, eid, r, index=index, events=events)
        if not fresh:
            rep["reason"] = "missing"
            return rep
        retired_rows = _retired_rows(state, eid, retired_ids)
        messages = build_update_messages(
            name=_text(fresh.get("name"), 80),
            etype=_text(fresh.get("type"), 40) or "unknown",
            old_brief=old, active=active, new_ids=new_ids,
            retired_rows=retired_rows,
            current=str(fresh.get("current") or ""),
            events=events, entity_id=eid,
            aliases=(index.get(eid, {}) or {}).get("aliases") or ())

        call_llm = _llm_handle(llm)
        if call_llm is None:
            rep["reason"] = "no_llm"
            return rep
        if hasattr(call_llm, "fork"):
            call_llm = call_llm.fork()
        rep["llm_calls"] = 1
        t0 = time.monotonic()
        try:
            raw = await asyncio.wait_for(_call_llm(call_llm, messages),
                                         timeout=LLM_TIMEOUT)
        except asyncio.TimeoutError:
            rep["reason"] = "timeout"
            return rep
        except Exception as exc:      # noqa: BLE001 - 失败回退旧 brief，不阻断
            rep["reason"] = f"llm_exception:{type(exc).__name__}: {exc}"
            return rep
        finally:
            rep["latency_ms"] = int((time.monotonic() - t0) * 1000)

        data, perr = parse_brief_update(raw)
        if perr:
            rep["reason"] = perr
            return rep
        update, reasons = validate_brief_update(
            data, active_ids=source, retired_ids=retired_ids,
            fallback={"current": str(fresh.get("current") or ""),
                      "last_seen": str(fresh.get("last_seen") or "")})
        if reasons:
            rep["reason"] = "invalid:" + ",".join(reasons)
            return rep
        rep["notes"] = list(update.pop("notes", []) or [])
        new = dict(fresh)
        new.update({
            "summary": update["summary"],
            "current": update["current"],
            "relations": update["relations"],
            "last_seen": update["last_seen"],
            "change_note": update.get("change_note", ""),
            "source_entries": list(source),
            "llm_source_entries": list(update.get("source_entries") or []),
            "llm": True,
            "llm_round": r,
            "built_round": r,
        })
        if old:
            rows = _version_append(state, eid, old, r)
            rep["versions"] = len(rows)
        _cache_put(state, new)
        rep["status"] = "updated"
        rep["brief"] = new
    except Exception as exc:      # noqa: BLE001 - 单实体失败只记原因
        rep["status"] = "fallback"
        rep["reason"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            _mark_attempt(state, eid, r)
        except Exception:      # noqa: BLE001 - 记录失败不影响本轮
            pass
    return rep


async def run_shadow_llm(state, round_no, *, round_text: str = "",
                         max_entities: int = LLM_MAX_DIRTY, llm=None,
                         bus=None, save: bool = True) -> dict:
    """跑一轮 EntityBrief 的 LLM 模式（ENTITY_BRIEF_LLM=1）。

    · 只挑 dirty 实体（≤3/轮，按最近变化排序），每个最多 1 次 LLM；
    · 成功 → 旧 brief 入版本链（保留 20）+ 覆盖缓存；
    · 失败/校验不过 → 回退旧 brief（不写缓存、不写空、不追加版本）；
    · 只写 ``state.typed_data.entity_brief`` / ``entity_brief_versions``；
      不接注入、不改正文、不写 entity/entity_entry/placement。
    """
    r = int(round_no or 0)
    report: dict = {
        "round": r, "mode": "llm", "seeds": [], "selected": [],
        "dirty": [], "deferred": 0, "briefs": [],
        "counts": {"entities": 0, "updated": 0, "fallback": 0,
                   "errors": 0, "dirty": 0, "deferred": 0, "llm": 0},
        "errors": [], "fallbacks": [], "versions": {},
        "narrative_leaks": [], "llm_calls": 0,
    }
    if state is None or r <= 0:
        report["error"] = "no_state_or_round"
        return report

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        index = _entity_index(state)
        events = _recent_events(state, r)
        try:
            limit = int(max_entities)
        except (TypeError, ValueError):
            limit = LLM_MAX_DIRTY
        limit = max(0, min(limit, LLM_MAX_DIRTY))
        dirty = collect_dirty(state, round_no=r, index=index)
        report["dirty"] = [d["entity_id"] for d in dirty]
        used = dirty[:limit] if limit else []
        report["selected"] = [d["entity_id"] for d in used]
        report["seeds"] = list(report["selected"])
        report["deferred"] = max(0, len(dirty) - len(used))
        briefs: list[dict] = []
        updated = fallback = 0
        for info in used:
            eid = info["entity_id"]
            try:
                res = await update_brief_llm(
                    state, eid, round_no=r, llm=llm, index=index,
                    events=events, dirty=info)
            except Exception as exc:      # noqa: BLE001 - 单实体失败不阻断
                res = {"entity_id": eid, "status": "fallback", "brief": {},
                       "old_brief": info.get("cached") or {},
                       "reason": f"{type(exc).__name__}: {exc}",
                       "versions": 0, "llm_calls": 0, "latency_ms": 0,
                       "notes": []}
            report["llm_calls"] += int(res.get("llm_calls") or 0)
            if res.get("status") == "updated" and res.get("brief"):
                updated += 1
                briefs.append(res["brief"])
                report["versions"][eid] = int(res.get("versions") or 0)
            else:
                fallback += 1
                item = {"entity_id": eid, "error": str(res.get("reason") or ""),
                        "notes": list(res.get("notes") or [])}
                report["fallbacks"].append(item)
                report["errors"].append(item)
                trace("warn", f"round={r} brief 回退 entity={eid}"
                              f"（{res.get('reason')}），保留旧 brief")
                old_brief = res.get("old_brief") or info.get("cached") or {}
                if old_brief:
                    briefs.append(dict(old_brief))
        report["briefs"] = briefs
        report["counts"] = {
            "entities": len(briefs), "updated": updated, "fallback": fallback,
            "errors": len(report["errors"]), "dirty": len(dirty),
            "deferred": report["deferred"], "llm": report["llm_calls"],
        }
        # 自检：叙事字段不得出现条目编号 / quote / JSON 字段。
        leaked: list[dict] = []
        for brief in briefs:
            text = _narrative_fields(brief)
            entry_ids = [str(x) for x in brief.get("source_entries") or []]
            if any(x and x in text for x in entry_ids):
                leaked.append({"entity_id": brief.get("entity_id"),
                               "kind": "entry_id"})
            if ("entry_id" in text or '"quote"' in text or "'quote'" in text):
                leaked.append({"entity_id": brief.get("entity_id"),
                               "kind": "json_field"})
            if _JSONISH_RE.match(text):
                leaked.append({"entity_id": brief.get("entity_id"),
                               "kind": "json"})
        report["narrative_leaks"] = leaked
        trace("brief", f"round={r} mode=llm dirty={len(dirty)} "
                       f"selected={len(used)} updated={updated} "
                       f"fallback={fallback} deferred={report['deferred']}")
    except Exception as exc:      # noqa: BLE001 - 旁路绝不阻断本轮
        report["error"] = f"{type(exc).__name__}: {exc}"
        trace("warn", f"round={r} entity_brief(llm) 异常"
                      f"（{type(exc).__name__}: {exc}），本轮跳过")
    finally:
        if save:
            try:
                _save_report(state, report)
            except Exception as exc:      # noqa: BLE001 - 报告落盘失败不影响本轮
                report["report_error"] = f"{type(exc).__name__}: {exc}"
    return report


# ============================================================
# 接线：pre_persist 2.6（event_chain 2.5 之后）
# ============================================================
async def entity_brief_hook(ctx):
    """阶段钩子：草稿定稿后生成实体叙事概述（开关 ENTITY_BRIEF_ENABLED）。

    关态首行返回：零读取、零写入、零 trace（开关法）。
    开态只写自有 cache/report；不接注入、不改正文、不改任何实体/条目。
    ``ENTITY_BRIEF_LLM=1`` 时改走 ``run_shadow_llm``：只对 dirty 实体（≤3/轮）
    做一次 LLM 增量维护，失败回退旧 brief（不写空）；仍不接注入。
    """
    if not enabled():
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)
    if round_no <= 0:
        return
    round_text = str(getattr(ctx, "round_text", "") or "")

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    rep: dict = {}
    try:
        if llm_enabled():
            rep = await run_shadow_llm(
                state, round_no, round_text=round_text,
                llm=getattr(ctx, "llm", None), bus=getattr(ctx, "bus", None))
        else:
            rep = run_shadow(state, round_no, round_text=round_text)
            trace("brief", f"round={round_no} entities="
                           f"{(rep.get('counts') or {}).get('entities', 0)} "
                           f"built={(rep.get('counts') or {}).get('built', 0)} "
                           f"cached={(rep.get('counts') or {}).get('cached', 0)} "
                           f"leaks={len(rep.get('narrative_leaks') or [])}")
    except Exception as exc:      # noqa: BLE001 - 旁路绝不阻断本轮
        trace("warn", f"round={round_no} entity_brief 异常"
                      f"（{type(exc).__name__}: {exc}），本轮跳过")
    finally:
        try:
            ctx.llm_calls = int(getattr(ctx, "llm_calls", 0) or 0) \
                + int((rep or {}).get("llm_calls") or 0)
        except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
            pass
