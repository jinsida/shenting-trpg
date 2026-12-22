# -*- coding: utf-8 -*-
"""询问证据包与引用门（只读、纯函数为主）
=====================================================

定位
----
玩家在**询问轮**问旧事/已登记事实时（问句信号来自 `recall_contract.is_question`），
程序只读地从 `entity_entry` + 叙事历史（`narrative_log` / 本轮传入的
`history` / `display`）里取原文，编成固定编号的证据包 `E1..En`，渲染成
`【询问证据】` 块给 KP；KP 回答后，再解析回答里的 `[E#]`，只保留至少含一个
有效编号的句子，剔除无引用/坏引用句，并把引用编号从屏幕上剥掉。

流程（只读、无 LLM）
--------------------
1. `is_query`：复用 `recall_contract.is_question` 等只读判定；空文本 /
   `__START__` / OOC（`//` 开头）一律不是询问轮；给出 state 时还要求
   RAG 追到候选实体，或提到「之前/上次」。
2. `rag_entities`：显式名/别名（只读字面匹配）+ 字面字符 n-gram 追
   entity card / entity_entry / 历史，最多 3 个候选实体。
3. `build_evidence`：从叙事历史 + `entity_entry` 取证据，每条固定编号
   `E1..En`，含 `quote` / `round` / `source`；**优先历史源事实**（叙事历史先
   于条目内容）；无证据返回 `[]`。
4. `render_evidence`：`【询问证据】` 块，带 `E#`、轮次、原文。
5. `gate_answer`：解析 `[E#]`，只保留至少含一个有效 `E#` 的句子；剔除无效/
   无证据句；证据块/校验信息/引用标记不上屏；无证据时返回固定无记录兜底，
   不伪造记录也不放行无引用编造。
6. 受控回退辅助（`build_fallback_messages` / `parse_fallback_json` /
   `validate_fallback_parsed` / `evaluate_fallback_answer`）：仅当引用门后
   正文为空且本轮有证据时，构造只含“问题 + 证据 E# 原文”的消息，解析
   `{"answer":[{"text":"...","evidence_id":"E1"}]}`，校验 evidence_id 存在
   且 text 是原文连续片段（归一空白后）；无证据返回空消息/拒绝，调用与否
   由 `engine/game_loop.py` 决定（同一 LLM 单次受控调用）。
7. 指代询问路由（`recent_messages` / `is_reference` / `resolve_reference` /
   `route_query` / `render_clarify`）：只读扫最近三轮对话（history/display
   最近 6 条消息）与当前场景实体；显式实体优先；指代/定指（那声音/那块石板/
   那圆/那些人/道谢后等）只在最近三轮或当前场景里找强指代。唯一强指代 →
   走该实体证据；超出三轮、无候选、多候选 → `clarify`（只澄清，不查旧事、
   不回答事实）。`gate_answer(..., clarify=True)` 跳过证据引用门但保留澄清句；
   KP 未给出澄清句时由程序兜底反问 `CLARIFY_ANSWER`。
8. 受控回退最小内容：拒绝纯标点/空白、`/*`、`//`、`查询：`类元信息片段；
   仍需是证据原文连续片段。

边界（必须诚实）
----------------
· 引用门只做**编号存在性校验**：句子挂了本轮证据包里存在的 `E#` 就保留，
  **不证明该 E# 在语义上支持这句话**（不做语义等价/蕴含判定）。
· 受控回退只做**抽取式校验**：text 必须是 evidence 原文的连续片段，
  **不证明该片段语义上回答了问题**（不做语义支持/蕴含判定）。
· 不做语义检索、不做分词/embedding；指代解析只认最近三轮 + 当前场景的字面
  证据，超出窗口一律转澄清；字面 n-gram 命中可能有误触/漏触。
· 只读状态、不写任何状态、本模块不发起 LLM 调用、不生成叙事、不改写入路径。

宪法依据
--------
· 分工原则（程序管客观是否，AI 管叙事应该）：问句信号、字面 n-gram 命中、
  取哪几条原文、引用编号是否存在，都是程序的客观规则；记录怎么组织成回答
  仍是 AI 的判断。
· AI 判断权保留：程序只把已有原文摆到问题旁边并在事后校验引用编号；不替 AI
  选答案、不补写/改写记录内容、不做语义判断。
· 盲 AI 原则：KP 侧只见「询问证据」事实文本与输出规范，不见程序在检索/
  校验/剔除；渲染块不把内部表名/来源标签漏给 KP。
· 有序度：空文本/坏档/读失败 → 空结果，不抛、不阻断本轮；证据条数与单条
  原文长度有上限，防一条证据吃穿上下文预算。
· 剃刀原理：只建「询问判定 → 字面追实体 → 取已有原文 → 渲染 → 引用校验」
  一条链；不调 LLM、不做语义判定、不改存储/事件链/槽位/提示词。
· 开关法：`config.QUERY_EVIDENCE_ENABLED` 缺省 1；显式 0 时由调用方
  `engine/game_loop.py` 一次判断后跳过注入与引用门，零读取/零注入/零行为。
"""
from __future__ import annotations

import json
import re

from engine.json_extract import (  # noqa: E402  （JSON 提取单源；coc→engine 正向依赖）
    extract_json_object as _extract_json_object,
)
from coc import narrative_log as _narrative_log  # noqa: E402  （旧事原文只读面）
from coc import recall_contract as _recall  # noqa: E402  （复用问句/字面判定）

MODULE_NAME = "query_evidence"

# ---- 上限（有序度：证据不能吃穿上下文预算）----
MAX_ENTITIES = 3             # 最多 3 个候选实体
MAX_EVIDENCE = 6             # 证据包最多 6 条（E1..E6）
MAX_QUOTE_CHARS = 240        # 单条证据原文上限（只截断，不改写）
HISTORY_LEAD_CHARS = 40      # 历史片段：命中词前保留的上下文字符数
MAX_ENTRIES_PER_ENTITY = 2   # 每个实体最多取 2 条条目证据（历史证据优先占位）

# ---- 固定文本（KP 可见；只给信息与输出规范，不提系统/校验）----
EVIDENCE_HEADER = (
    "【询问证据】这是在回答问题，不是复述场景。只输出答案句，不写动作、"
    "场景或对白；每个答案句末尾必须挂 [E#] 编号（如：……[E1]。）；"
    "没有证据的句子不要写；没有记录就说没有记录，不要编。"
)
NO_EVIDENCE_BLOCK = (
    "【询问证据】这是在回答问题，不是复述场景。本次没有可引用的记录："
    "只回答“不记得/没听你说过/想不起来”，不写动作、场景或对白；"
    "不要写没有证据的句子，不要编造具体事实，不要输出 [E#]。"
)
# 无证据轮的统一兜底（不是叙事创作，也不是记录内容；只表示“无记录可答”）。
NO_EVIDENCE_ANSWER = "此事无记录，我不记得了。"

# 指代询问澄清（只澄清、不查旧事、不回答事实）。
CLARIFY_HEADER = "【询问澄清】"
CLARIFY_BLOCK = (
    "【询问澄清】这是在回答问题，不是复述场景。本轮问题的指代不明确："
    "不查旧事，不回答事实；先用一句反问确认玩家指的是哪个/哪一段"
    "（如：你指的是哪个/哪一段？），等玩家说明后再答。"
    "不要写动作、场景或对白，不要输出 [E#]。"
)
# 程序兜底反问（KP 未给出澄清句时用；不是事实回答）。
CLARIFY_ANSWER = "你指的是哪个/哪一段？"
CLARIFY_QUESTION = CLARIFY_ANSWER
# 最近三轮 = 最近 6 条消息（一问一答算一轮）。
MAX_RECENT_ROUNDS = 3
MAX_RECENT_MESSAGES = MAX_RECENT_ROUNDS * 2

# 受控回退（仅当 gate 后正文为空且本轮有证据时，由 game_loop 追加一次调用）。
# 消息只含“问题 + 证据 E# 原文”与输出规范：不含旧场景/history/系统机制词。
FALLBACK_SYSTEM_PROMPT = (
    "请只根据下面给出的原文回答玩家的问题。\n"
    "答案必须是某条原文中的连续片段：逐字照抄（可忽略空白差异），"
    "不得改写、拼接、概括或编造。\n"
    "只输出一个 JSON 对象，不要解释或代码围栏，格式：\n"
    '{"answer":[{"text":"原文中的连续片段","evidence_id":"E1"}]}\n'
    '可含多条；没有能回答问题的原文时输出 {"answer":[]}。\n'
    'evidence_id 必须是原文行首方括号里的编号（如 E1）。'
)

# 引用标记 [E1]；只认 ASCII 方括号形式（与渲染/输出规范一致）
_MARKER_RE = re.compile(r"\[E(\d+)\]")
# 逐句切分：句末标点（含中文省略号）之后切；无句末标点的整行算一句
_SENTENCE_RE = re.compile(r"[^。！？!?；;…\n]*[。！？!?；;…]+|[^。！？!?；;…\n]+")
# KP 复述注入块时可能带出的证据行（[E1] 第3轮：…）——不上屏
_ECHO_EVIDENCE_RE = re.compile(r"^\s*\[E\d+\]\s*第")
_SPACE_RE = re.compile(r"\s+")

# ---- 指代识别（字面信号；不做分词/语义判断）----
# 定指：那/这 + 可选量词 + 1–4 字指称。边界含常见谓语/助词，防止把
# 「那块石板是什么颜色」吃成「石板是什」。
_REF_BOUNDARY = (
    r"(?=[的是在有被像里中上下外面边后前时当那这会能要我把给用让从往向到"
    r"还也就都听看怎什哪谁多说问喊道走来去站坐拿打开关转拧摸找拿放推"
    r"，。！？!?；;、\s]|$)"
)
_REF_MEASURE = (
    r"(?:一)?[个块只位些群条张件枚颗段截座栋间盏道阵片根把面本页句次回场]?"
)
_DEMONSTRATIVE_RE = re.compile(
    r"[那这]" + _REF_MEASURE + r"(?P<head>[\u4e00-\u9fa5]{1,4}?)" + _REF_BOUNDARY
)
_PRONOUN_RE = re.compile(r"(?<!其)(他们|她们|它们|他|她|它|牠|祂)")
# 事件性指代：道谢后 / 打开手电后 / 之后 / 后来 / 刚才…
_EVENT_REF_RE = re.compile(
    r"(?:[\u4e00-\u9fa5]{1,8}(?<!最)(?<!然)后|之后|以后|刚才|刚刚|方才|先前"
    r"|上面说的|刚才说的|之前说的|那之后|后来)"
    r"(?=[，。！？!?；;、\s你我他她它那这往在是去到来又就便才再还"
    r"说问做走看听拿打开关摸坐站找想能会要有没不吗呢的了]|$)"
)
# 不是实体指代的「那X」：时间里/这样/那么等。
_NON_ENTITY_HEADS = frozenset({
    "么", "样", "里", "边", "时", "会儿", "阵子", "种", "回", "次", "些",
    "之后", "以后", "以前", "之前", "一下",
})
# 事件指代里排除的非事件词尾。
_NON_EVENT_TAILS = frozenset({
    "最后", "然后", "背后", "身后", "门后", "屋后", "窗后", "午后", "雨后",
    "饭后", "前后", "今后", "日后", "皇后", "王后",
})
# 指称类别 → 候选实体口径（只做字面/类型约束，不做语义理解）。
_SOUND_HEADS = frozenset({
    "声音", "声", "响声", "响动", "话音", "嗓音", "钟声", "脚步", "脚步声",
    "喘气声", "低语", "话", "喊声", "笑声", "哭声", "说话声",
})
# 信息类指称（传闻/流言）——“那传闻”优先解析 information_state 的 info_id；
# 不加这些词头时会被当成 unknown 指称，无法进入信息状态解析。
_RUMOR_HEADS = frozenset({
    "传闻", "传言", "流言", "说法", "消息",
})
_PERSON_HEADS = frozenset({
    "人", "人们", "男人", "女人", "老人", "妇人", "少年", "少女", "孩子",
    "先生", "姑娘", "汉子", "家伙", "身影", "对方",
})
_PLACE_HEADS = frozenset({
    "地方", "位置", "地点", "路", "小径", "拐角", "山壁", "缝口", "码头",
    "房间", "屋", "林线", "坡底", "门", "门口", "出口", "入口",
})
_OBJECT_HEADS = frozenset({
    "石板", "圆", "圆环", "板", "缝", "手电", "灯", "地图", "外套", "手套",
    "物件", "东西", "眼睛", "纹样", "石头", "石面", "钟", "物", "玩意儿",
    "玩艺",
})
_GENERIC_OBJECT_HEADS = frozenset({"东西", "物件", "物", "玩意儿", "玩艺"})
_KNOWN_HEADS = tuple(sorted(
    _SOUND_HEADS | _RUMOR_HEADS | _PERSON_HEADS | _PLACE_HEADS | _OBJECT_HEADS,
    key=len, reverse=True))
_ACTION_CUES = (
    "打开", "打开过", "开", "关", "拿", "拿起", "放下", "放", "走", "去",
    "来", "说", "问", "喊", "回答", "看", "听", "摸", "拧", "按", "推",
    "转", "找", "坐", "站", "道谢", "谢",
)
_FALLBACK_SUBSTANTIVE_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9０-９]")
_FALLBACK_META_START_RE = re.compile(
    r"^(?:/\*|\*/|//|(?:查询|query)\s*[:：]|[#;]{1,2}\s*(?:查询|query)\s*[:：])",
    re.IGNORECASE,
)
_FALLBACK_META_QUERY_RE = re.compile(
    r"(?:^|\s)//\s*(?:查询|query)\s*[:：]", re.IGNORECASE)
_FALLBACK_BLOCK_COMMENT_RE = re.compile(r"/\*|\*/")


# ============================================================
# 基础只读小工具
# ============================================================
def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _norm_ws(value) -> str:
    """把空白压成单空格（只用于展示/比较，不改写非空白内容）。"""
    return _SPACE_RE.sub(" ", str(value or "")).strip()


def _entity_core(state, entity_id: str) -> dict:
    """实体 core（只读原始 state；不调用会 ensure_types 的写面读函数）。"""
    try:
        ent = state.get_entity(entity_id) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return _as_dict(_as_dict(_as_dict(ent).get("data")).get("core"))


def _entity_name(state, entity_id: str) -> str:
    """实体规范名（core.name）；读不到 → ""（不猜）。"""
    return _text(_entity_core(state, entity_id).get("name"))


def _raw_entries(state, entity_id: str) -> list[dict]:
    """读 entity_entry 原始行（只读、不注册类型、不写状态；坏档跳过）。"""
    try:
        data = state.get_data("entity_entry", str(entity_id or ""), {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    rows = data.get("entries") if isinstance(data, dict) else []
    if not isinstance(rows, (list, tuple)):
        return []
    out: list[dict] = []
    for row in rows:
        try:
            if isinstance(row, dict):
                out.append(dict(row))
        except Exception:      # noqa: BLE001 - 单行坏不废整表
            continue
    return out


def _entry_active(row: dict) -> bool:
    """条目仍有效：valid_to <= 0 且未被取代（与 entity_model 同口径）。"""
    if _text((row or {}).get("superseded_by")):
        return False
    try:
        valid_to = int((row or {}).get("valid_to") or 0)
    except (TypeError, ValueError):
        valid_to = 0
    return valid_to <= 0


def _active_entries(state, entity_id: str) -> list[dict]:
    return [row for row in _raw_entries(state, entity_id)
            if _entry_active(row)]


def _entity_aliases(state, entity_id: str) -> list[str]:
    """别名（core.aliases + kind=alias 条目；只读、去重保序）。"""
    out: list[str] = []
    raw = _entity_core(state, entity_id).get("aliases")
    if isinstance(raw, (list, tuple)):
        for alias in raw:
            val = _text(alias)
            if val and val not in out:
                out.append(val)
    for row in _raw_entries(state, entity_id):
        if _text(row.get("kind")) != "alias":
            continue
        val = _text(row.get("content"))
        if val and val not in out:
            out.append(val)
    return out


def _entity_literals(state, entity_id: str) -> list[str]:
    """规范名 + 别名（去重保序）；读不到 → []。"""
    out: list[str] = []
    name = _entity_name(state, entity_id)
    if name:
        out.append(name)
    for alias in _entity_aliases(state, entity_id):
        if alias and alias not in out:
            out.append(alias)
    return out


def _entity_type(state, entity_id: str) -> str:
    """实体类型（只读；坏档 → ""）。"""
    try:
        return _text(_as_dict(state.get_entity(entity_id)).get("type"))
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""


def _placement_of(entity: dict) -> dict:
    return _as_dict(_as_dict(_as_dict(entity).get("data")).get("placement"))


def _match_norm(value) -> str:
    """只用于字面指称比对：去空白，不改写原文。"""
    return _SPACE_RE.sub("", str(value or ""))


# ============================================================
# 最近三轮对话 / 当前场景（只读）
# ============================================================
def _recent_from_history(history) -> list[dict]:
    out: list[dict] = []
    for msg in history or []:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") not in ("user", "assistant"):
            continue
        if msg.get("type"):            # 契约/系统注入类型不是对话正文
            continue
        content = _norm_ws(msg.get("content"))
        if not content:
            continue
        out.append({"role": str(msg.get("role")), "content": content,
                    "round": msg.get("round")})
    return out


def _recent_from_display(display) -> list[dict]:
    out: list[dict] = []
    rows = list(display or [])[-MAX_RECENT_ROUNDS:]
    for row in rows:
        if not isinstance(row, dict):
            continue
        inp = _norm_ws(row.get("input"))
        kp = _norm_ws(row.get("kp"))
        if inp:
            out.append({"role": "user", "content": inp,
                        "round": row.get("round")})
        if kp:
            out.append({"role": "assistant", "content": kp,
                        "round": row.get("round")})
    return out


def recent_messages(history=None, display=None, *,
                    player_input: str = "") -> list[dict]:
    """最近三轮对话 → 最近 6 条消息（history 优先，缺则用 display 补）。

    · 只取 user/assistant 且非空的真实对话；契约/系统 type 条目不算；
    · 末条若是本轮玩家输入，先剔掉（它不是「上一轮」）；
    · 只读、不改写原文；坏输入 → []。
    """
    hist = _recent_from_history(history)
    disp = _recent_from_display(display)
    cur = _norm_ws(player_input)
    if hist and hist[-1].get("role") == "user":
        last = hist[-1].get("content") or ""
        if cur and (last == cur or last.endswith(cur) or cur in last):
            hist = hist[:-1]
    if hist:
        rows = list(hist)
        if len(rows) < MAX_RECENT_MESSAGES and disp:
            seen = {_match_norm(m.get("content")) for m in rows}
            extra = [m for m in disp
                     if _match_norm(m.get("content")) not in seen]
            rows = extra + rows
    else:
        rows = list(disp)
    return rows[-MAX_RECENT_MESSAGES:]


# ============================================================
# 信息状态（information_state）只读指代候选
# ============================================================
def _info_state_enabled() -> bool:
    """INFO_STATE_ENABLED（缺省 1；显式 0 回退旧实体指代路径）。"""
    try:
        import config as _config
        return bool(getattr(_config, "INFO_STATE_ENABLED", False))
    except Exception:      # noqa: BLE001 - 只读防呆
        return False


def _active_info_records(state) -> list[dict]:
    """只读全部 active 信息状态记录；未注册/坏档 → []（不写、不注册）。"""
    try:
        from coc import information_state as _info_state
        rows = _info_state.list_infos(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if _text(row.get("status")) not in ("", "active"):
            continue
        out.append(dict(row))
    return out


def _is_info_reference_expr(expr) -> bool:
    return isinstance(expr, dict) and _text(expr.get("kind")) in ("sound", "rumor")


def _info_public_row(info: dict) -> dict:
    """信息记录 → 无后台 source/cause 的候选行（只给玩家可观察面）。"""
    rec = info if isinstance(info, dict) else {}
    try:
        from coc import information_state as _info_state
        view = _info_state.player_view(rec)
    except Exception:      # noqa: BLE001 - 只读防呆
        view = {"observation": _text(rec.get("observation"))}
    return {
        "info_id": _text(rec.get("info_id")),
        "kind": _text(rec.get("kind")),
        "observation": _text((view or {}).get("observation")),
        "round": rec.get("round"),
    }


def _info_reference_candidates(infos, recent, expr, question="") -> list[dict]:
    """声音/传闻指代 → information_state 候选（只读、纯字面，不落到 NPC）。

    候选池 = 同 kind 的 active 信息记录；再用问题里的 info_id 字面或
    最近三轮消息里命中的 observation/evidence_quote 做一次收窄；只收
    玩家可见 observation，不读后台 source/cause 参与匹配。
    """
    if not _is_info_reference_expr(expr):
        return []
    kind = _text(expr.get("kind"))
    pool = [row for row in infos or []
            if _text(row.get("kind")) == kind]
    if not pool:
        return []
    q = _match_norm(question)
    if q:
        id_hits = [row for row in pool
                   if _text(row.get("info_id"))
                   and _match_norm(row.get("info_id")) in q]
        if len(id_hits) == 1:
            return id_hits
    recent_bodies = [_match_norm(msg.get("content"))
                     for msg in (recent or []) if isinstance(msg, dict)]
    recent_bodies = [body for body in recent_bodies if body]

    def _hit(row) -> bool:
        terms = []
        for key in ("observation", "evidence_quote"):
            val = _text(row.get(key))
            if val:
                terms.append(_match_norm(val))
        for body in recent_bodies:
            for term in terms:
                if term and term in body:
                    return True
        return False

    hit_rows = [row for row in pool if _hit(row)]
    if hit_rows:
        return hit_rows
    return pool


def _build_info_evidence(state, reference) -> list[dict]:
    """info_id 已解析 → 只给玩家可见 observation 的证据包（不读历史/后台因果）。"""
    if not isinstance(reference, dict):
        return []
    iid = _text(reference.get("info_id"))
    if not iid:
        return []
    try:
        from coc import information_state as _info_state
        rec = _info_state.get_info(state, iid)
        view = _info_state.player_view(rec) if rec else {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    if not isinstance(rec, dict) or not rec:
        return []
    observation = _text((view or {}).get("observation"))
    if not observation:
        return []
    return [{
        "quote": observation[:MAX_QUOTE_CHARS],
        "round": int(rec.get("round") or 0)
        if str(rec.get("round") or "").lstrip("-").isdigit() else 0,
        "source": "information_state",
        "info_id": iid,
        "kind": _text(rec.get("kind")),
    }]


def _all_entity_rows(state) -> list[dict]:
    """全部已登记实体（只读）→ {id,type,name,literals,placement} 保登记序。"""
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        entities = []
    out: list[dict] = []
    for order, ent in enumerate(entities or []):
        if not isinstance(ent, dict):
            continue
        eid = _text(ent.get("id"))
        if not eid:
            continue
        name = _entity_name(state, eid)
        if not name:
            continue
        etype = _text(ent.get("type"))
        if etype == "pc":
            continue
        lits = _entity_literals(state, eid)
        if name not in lits:
            lits.insert(0, name)
        out.append({
            "id": eid,
            "type": etype,
            "name": name,
            "literals": [lit for lit in lits if lit],
            "placement": _placement_of(ent),
            "order": order,
        })
    return out


def _current_scene(state, rows: list[dict]) -> tuple[str, str]:
    """当前场景 (id, name)：scene_graph 优先，回退 clock，再回退 PC 坐标。"""
    graph = {}
    try:
        graph = _as_dict(state.get_data("scene_graph", "graph", {}))
    except Exception:      # noqa: BLE001 - 只读防呆
        graph = {}
    sid = _text(graph.get("placement"))
    sname = _text(graph.get("placement_name"))
    places = _as_dict(graph.get("places"))
    if sid and not sname:
        sname = _text(_as_dict(places.get(sid)).get("name"))
    if sid:
        if not sname:
            for row in rows:
                if row["id"] == sid or row["name"] == sid:
                    sname = row["name"]
                    break
        return sid, sname
    try:
        now = _as_dict(state.get_data("clock", "now", {}))
    except Exception:      # noqa: BLE001 - 只读防呆
        now = {}
    place = _text(now.get("place"))
    if place:
        for row in rows:
            if row["id"] == place or row["name"] == place:
                return row["id"], row["name"]
        return place, place
    for row in rows:
        if row["type"] == "pc":
            continue
    # PC 实体不在 rows（_all_entity_rows 排除 pc），单独读既有 PC 坐标。
    try:
        for ent in state.list_entities(only_world=False) or []:
            if not isinstance(ent, dict) or ent.get("type") != "pc":
                continue
            p = _placement_of(ent)
            psid = _text(p.get("scene_id"))
            if psid:
                for row in rows:
                    if row["id"] == psid:
                        return psid, row["name"]
                return psid, ""
    except Exception:      # noqa: BLE001 - 只读防呆
        pass
    return "", ""


def _scene_family(state, scene_id: str, scene_name: str,
                  rows: list[dict]) -> tuple[set[str], set[str]]:
    """当前场景家族（当前节点 + 最多两层父节点）→ (ids, names)。"""
    ids: set[str] = set()
    names: set[str] = set()
    if scene_id:
        ids.add(scene_id)
    if scene_name:
        names.add(scene_name)
    by_id = {row["id"]: row for row in rows}
    graph = {}
    try:
        graph = _as_dict(state.get_data("scene_graph", "graph", {}))
    except Exception:      # noqa: BLE001 - 只读防呆
        graph = {}
    places = _as_dict(graph.get("places"))
    current = scene_id
    for _ in range(3):
        if not current:
            break
        parent = ""
        row = by_id.get(current)
        if row:
            parent = _text(row["placement"].get("parent_id"))
        if not parent:
            parent = _text(_as_dict(places.get(current)).get("parent_id"))
        if not parent or parent in ids:
            break
        ids.add(parent)
        prow = by_id.get(parent)
        if prow:
            names.add(prow["name"])
        else:
            pname = _text(_as_dict(places.get(parent)).get("name"))
            if pname:
                names.add(pname)
        current = parent
    return ids, names


def _scene_member_ids(state, rows: list[dict]) -> set[str]:
    """当前场景实体 id 集（只读；持有物不算在场；沿场景家族最多两层）。"""
    scene_id, scene_name = _current_scene(state, rows)
    if not scene_id and not scene_name:
        return set()
    ids, names = _scene_family(state, scene_id, scene_name, rows)
    out: set[str] = set()
    for row in rows:
        if row["id"] in ids or row["name"] in names:
            out.add(row["id"])
            continue
        p = row["placement"]
        if _text(p.get("owner_kind")) == "holder":
            continue
        scene = _text(p.get("scene_id"))
        if scene and (scene in ids or scene in names):
            out.add(row["id"])
    return out


def current_scene_entities(state) -> list[str]:
    """当前场景实体 id（只读；无场景/坏档 → []）。"""
    rows = _all_entity_rows(state)
    scene_ids = _scene_member_ids(state, rows)
    return [row["id"] for row in rows if row["id"] in scene_ids]


def _recent_hit(row: dict, recent: list[dict]) -> list[int]:
    """实体名/别名出现在最近消息里的下标（长度 ≥2 才认，防单字误触）。"""
    hits: list[int] = []
    for idx, msg in enumerate(recent or []):
        body = _match_norm(msg.get("content"))
        if not body:
            continue
        for lit in row.get("literals") or []:
            norm = _match_norm(lit)
            if len(norm) >= 2 and norm in body:
                hits.append(idx)
                break
    return hits


# ============================================================
# 指代表达式（纯字面）
# ============================================================
def _normalize_head(head: str) -> str:
    """把「石板嵌」这类被谓语多吞的字头收回到已知指称词（最长匹配）。"""
    value = _text(head)
    if not value:
        return ""
    for known in _KNOWN_HEADS:
        if value.startswith(known) or known in value:
            return known
    return value


def _reference_kind(head: str) -> str:
    if head in _SOUND_HEADS:
        return "sound"
    if head in _RUMOR_HEADS:
        return "rumor"
    if head in _PERSON_HEADS:
        return "person"
    if head in _PLACE_HEADS:
        return "place"
    if head in _OBJECT_HEADS:
        return "object"
    return "unknown"


def _event_reference_kind(expr_text: str) -> str:
    return "event"


def _reference_expressions(text) -> list[dict]:
    """问题 → 指代表达列表（纯字面；按出现顺序；含事件性指代）。"""
    q = _text(text)
    if not q:
        return []
    out: list[dict] = []
    taken: list[tuple[int, int]] = []

    def overlaps(span) -> bool:
        return any(span[0] < b and a < span[1] for a, b in taken)

    # 事件性指代先占位：道谢后 / 打开手电后 / 之后 / 刚才…
    for m in _EVENT_REF_RE.finditer(q):
        raw = m.group(0)
        if raw in _NON_EVENT_TAILS:
            continue
        span = m.span()
        if overlaps(span):
            continue
        taken.append(span)
        out.append({"text": raw, "span": span, "kind": "event",
                    "head": raw, "source": "event"})

    for m in _PRONOUN_RE.finditer(q):
        span = m.span()
        if overlaps(span):
            continue
        taken.append(span)
        out.append({"text": m.group(0), "span": span, "kind": "person",
                    "head": m.group(0), "source": "pronoun"})

    for m in _DEMONSTRATIVE_RE.finditer(q):
        head = _normalize_head(m.group("head"))
        if not head or head in _NON_ENTITY_HEADS:
            continue
        span = m.span()
        if overlaps(span):
            continue
        taken.append(span)
        out.append({"text": m.group(0), "span": span,
                    "kind": _reference_kind(head), "head": head,
                    "source": "demonstrative"})

    out.sort(key=lambda item: item["span"][0])
    return out


def is_reference(text) -> bool:
    """问题里是否有指代/定指表达式（纯字面；不读状态）。"""
    return bool(_reference_expressions(text))


def has_reference(text) -> bool:
    return is_reference(text)


def _explicit_query_entities(state, question) -> list[str]:
    """显式实体（排除「那声音/那块石板/他」这类指代表达式内部的名词）。

    事件性指代（打开手电后）里的实体仍算显式（「手电」本身就是明说的实体）；
    指代/定指表达式整体遮掉，避免把别名「石板」误当显式实体而绕过三轮窗口。
    """
    q = str(question or "")
    spans = [expr["span"] for expr in _reference_expressions(q)
             if expr.get("kind") != "event"]
    if not spans:
        return _explicit_entities(state, q)
    chars = list(q)
    for start, end in spans:
        for idx in range(max(0, start), min(len(chars), end)):
            chars[idx] = " "
    return _explicit_entities(state, "".join(chars))


# ============================================================
# 事件性指代 / 普通指代的候选实体解析（只读）
# ============================================================
def _head_matches_row(row: dict, head: str, kind: str) -> bool:
    norm_head = _match_norm(head)
    if not norm_head:
        return False
    if kind == "object" and head in _GENERIC_OBJECT_HEADS:
        return True
    if kind == "person" and head in ("人", "人们"):
        return True
    for lit in row.get("literals") or []:
        norm_lit = _match_norm(lit)
        if not norm_lit:
            continue
        if norm_head in norm_lit or norm_lit in norm_head:
            return True
    return False


def _eligible_kind(row: dict, kind: str) -> bool:
    etype = row.get("type") or ""
    if kind == "person":
        return etype == "npc"
    if kind == "sound":
        return True
    if kind == "place":
        return etype == "place"
    if kind == "object":
        return etype in ("item", "place", "unknown", "org")
    return True


def _event_base_terms(expr_text: str) -> list[str]:
    text = _text(expr_text)
    if "道谢" in text:
        return ["道谢", "谢", "点头"]
    if "打开" in text:
        return ["打开", "开"]
    if "说完" in text or "说过" in text:
        return ["说", "道", "问", "喊", "回答"]
    if "问完" in text:
        return ["问", "说"]
    if "走完" in text:
        return ["走", "去", "来"]
    if "听完" in text:
        return ["听"]
    if "拧" in text:
        return ["拧"]
    if "之后" in text or "以后" in text or "后来" in text or "刚才" in text \
            or "刚刚" in text or "方才" in text or "先前" in text:
        return []
    core = re.sub(r"(?:之后|以后|后)$", "", text).strip()
    if len(core) >= 2:
        return [core[-2:]]
    return []


def _event_reference_candidates(rows, recent, question, expr) -> list[dict]:
    """事件性指代 → 最近三轮里触发事件附近的实体（唯一才可解析）。"""
    full = _text(expr.get("text"))
    base = _event_base_terms(full)
    q = _text(question)
    # 动作线索只取「后」之后问句里的动作；触发词本身（道谢/打开）不算。
    actions = [cue for cue in _ACTION_CUES if cue in q and cue not in full]
    if not base and not actions:
        return []
    trigger_msgs: list[str] = []
    for msg in recent or []:
        body = _match_norm(msg.get("content"))
        if not body:
            continue
        if any(term and _match_norm(term) in body for term in base):
            trigger_msgs.append(body)
    if not trigger_msgs and maybe_generic(base):
        # 通用「之后/刚才」没有触发词时，用问题里的动作词找最近消息。
        for msg in recent or []:
            body = _match_norm(msg.get("content"))
            if any(cue in body for cue in actions):
                trigger_msgs.append(body)
    if not trigger_msgs:
        return []
    action_near_required = bool(actions)
    out: list[dict] = []
    for row in rows:
        norm_lits = [(_match_norm(lit), lit) for lit in row.get("literals") or []]
        if not norm_lits:
            continue
        matched = False
        near = False
        for body in trigger_msgs:
            for norm_lit, _lit in norm_lits:
                if len(norm_lit) < 2 or norm_lit not in body:
                    continue
                matched = True
                if not actions:
                    near = True
                    break
                # 动作线索和实体必须在同一分句（逗号/句号切分），避免「冲沈伯
                # 道谢，然后打开手电」把沈伯也当成「打开」旁边的东西。
                clauses = re.split(r"[，。！？!?；;,\n]+", body)
                for clause in clauses:
                    if not any(cue in clause for cue in actions):
                        continue
                    if norm_lit in clause:
                        near = True
                        break
                if near:
                    break
            if matched and (near or not actions):
                break
        if matched and (near or not action_near_required):
            out.append(row)
    if not out and action_near_required:
        # 动作词不在原文里（问题用近义说法）时，退回「触发词消息内出现的实体」。
        for row in rows:
            for body in trigger_msgs:
                if any(len(_match_norm(lit)) >= 2
                       and _match_norm(lit) in body
                       for lit in row.get("literals") or []):
                    out.append(row)
                    break
    return out


def maybe_generic(base: list[str]) -> bool:
    """事件表达式是否没有具体触发词（之后/后来/刚才等）。"""
    return not base


def _reference_candidates(rows, recent, scene_ids, expr) -> list[dict]:
    kind = expr.get("kind") or "unknown"
    head = expr.get("head") or ""
    if kind == "event":
        return _event_reference_candidates(rows, recent, "", expr)
    out: list[dict] = []
    for row in rows:
        present = (row["id"] in scene_ids) or bool(_recent_hit(row, recent))
        if not present:
            continue
        if not _eligible_kind(row, kind):
            continue
        if kind == "person":
            out.append(row)
            continue
        if kind == "sound":
            # 信息状态开启时：声音/传闻走 information_state 的 info_id，禁止
            # sound→NPC 兜底（resolve_reference 不调用本分支）。
            if _info_state_enabled():
                continue
            # 开关 0 回退：旧行为——声音先落到在场/近三轮里唯一说话的人
            # （NPC）；非 NPC 只有名称本身含指称词（如「钟」）时才作为候选。
            if row.get("type") == "npc" or _head_matches_row(row, head, kind):
                out.append(row)
            continue
        if _head_matches_row(row, head, kind):
            out.append(row)
    return out


def _matching_but_outside(rows, scene_ids, recent, expr) -> list[dict]:
    """有候选实体但不在最近三轮/当前场景 → 用于区分「超出窗口」与「无候选」。"""
    if expr.get("kind") == "event":
        return []
    out: list[dict] = []
    head = expr.get("head") or ""
    kind = expr.get("kind") or "unknown"
    for row in rows:
        if row["id"] in scene_ids or _recent_hit(row, recent):
            continue
        if not _eligible_kind(row, kind):
            continue
        if kind in ("person", "sound"):
            out.append(row)
        elif _head_matches_row(row, head, kind):
            out.append(row)
    return out


def resolve_reference(state, question, round_no: int = 0, *,
                      history=None, display=None) -> dict:
    """只读解析问题里的指代 → 唯一强指代实体 / 无候选 / 多候选 / 超出三轮。

    候选池只来自最近三轮对话（history/display 最近 6 条消息）+ 当前场景实体；
    超出窗口的实体不参与解析。不读旧档事实、不写状态、不调 LLM。
    """
    q = _text(question)
    expr_list = _reference_expressions(q)
    base = {
        "is_reference": bool(expr_list),
        "status": "none",
        "reason": "no_reference",
        "resolved": False,
        "ambiguous": False,
        "reference_text": "",
        "reference_kind": "",
        "expressions": expr_list,
        "candidates": [],
        "entity_ids": [],
        "entity_id": "",
        "info_id": "",
        "info_ids": [],
        "info_candidates": [],
        "info_resolved": False,
    }
    if not expr_list:
        return base
    base["reference_text"] = expr_list[0].get("text", "")
    base["reference_kind"] = expr_list[0].get("kind", "")
    if state is None:
        base.update({"status": "no_candidate", "reason": "no_state"})
        return base
    rows = _all_entity_rows(state)
    recent = recent_messages(history=history, display=display,
                             player_input=q)
    scene_ids = _scene_member_ids(state, rows)
    info_enabled = _info_state_enabled()
    infos = _active_info_records(state) if info_enabled else []

    per_expr: list[tuple[dict, list[dict], str]] = []
    for expr in expr_list:
        if info_enabled and _is_info_reference_expr(expr):
            cards = _info_reference_candidates(infos, recent, expr, q)
            per_expr.append((expr, cards, "info"))
        elif expr.get("kind") == "event":
            cards = _event_reference_candidates(rows, recent, q, expr)
            per_expr.append((expr, cards, "entity"))
        else:
            cards = _reference_candidates(rows, recent, scene_ids, expr)
            per_expr.append((expr, cards, "entity"))

    all_candidates: list[dict] = []
    info_candidates: list[dict] = []
    seen_ids: set[str] = set()
    seen_info_ids: set[str] = set()
    status = "resolved"
    reason = ""
    chosen_ids: list[str] = []
    chosen_info_ids: list[str] = []
    for expr, cards, tag in per_expr:
        if tag == "info":
            for row in cards:
                iid = _text(row.get("info_id"))
                if iid and iid not in seen_info_ids:
                    seen_info_ids.add(iid)
                    info_candidates.append(_info_public_row(row))
            if not cards:
                status = "no_candidate"
                reason = "no_info"
                break
            if len(cards) > 1:
                status = "ambiguous"
                reason = "multi_info"
                break
            iid = _text(cards[0].get("info_id"))
            if not iid:
                status = "no_candidate"
                reason = "no_info"
                break
            if chosen_info_ids and iid != chosen_info_ids[0]:
                status = "ambiguous"
                reason = "multi_info"
                break
            if iid not in chosen_info_ids:
                chosen_info_ids.append(iid)
            continue
        for row in cards:
            if row["id"] not in seen_ids:
                seen_ids.add(row["id"])
                all_candidates.append(row)
        if not cards:
            status = "no_candidate"
            outside = _matching_but_outside(rows, scene_ids, recent, expr)
            reason = "out_of_window" if outside else "no_candidate"
            break
        if len(cards) > 1:
            status = "ambiguous"
            reason = "multi_candidate"
            break
        eid = cards[0]["id"]
        if chosen_ids and eid != chosen_ids[0]:
            status = "ambiguous"
            reason = "multi_candidate"
            break
        if eid not in chosen_ids:
            chosen_ids.append(eid)

    info_resolved = False
    if status == "resolved":
        total_kinds = (1 if chosen_ids else 0) + (1 if chosen_info_ids else 0)
        if total_kinds != 1:
            status = "ambiguous"
            reason = "multi_candidate"
        elif chosen_info_ids:
            if len(chosen_info_ids) != 1:
                status = "ambiguous"
                reason = "multi_info"
            else:
                info_resolved = True
                reason = "resolved_info"
        else:
            if len(chosen_ids) != 1:
                status = "ambiguous"
                reason = "multi_candidate"
            else:
                reason = "resolved"
    base.update({
        "status": status,
        "reason": reason or status,
        "resolved": status == "resolved",
        "ambiguous": status == "ambiguous",
        "candidates": all_candidates,
        "info_candidates": info_candidates,
        "info_id": chosen_info_ids[0] if info_resolved else "",
        "info_ids": chosen_info_ids if info_resolved else [],
        "info_resolved": info_resolved,
        "entity_ids": chosen_ids if (status == "resolved" and not info_resolved) else [],
        "entity_id": chosen_ids[0] if (status == "resolved" and not info_resolved) else "",
    })
    return base


def route_query(state, question, round_no: int = 0, *,
                history=None, display=None, entity_ids=None) -> dict:
    """询问路由：显式实体 / 指代唯一强指代 → 证据；无/多候选/超窗 → clarify。

    返回 ``{"query", "route", "reason", "clarify", "items", "entity_ids",
    "reference", ...}``；``route`` ∈ ``evidence|no_evidence|clarify``。
    只读、不调 LLM、不写状态。
    """
    q = _text(question)
    info = {
        "query": False, "route": "", "reason": "", "clarify": False,
        "items": [], "entity_ids": [], "explicit": [], "reference": None,
        "reference_text": "", "reference_kind": "", "candidates": [],
        "info_id": "", "info_ids": [],
    }
    if not q:
        return info
    if not is_query(q, state, round_no, history=history, display=display):
        return info
    info["query"] = True
    explicit = _explicit_query_entities(state, q)
    info["explicit"] = explicit
    reference = resolve_reference(state, q, round_no,
                                  history=history, display=display)
    has_info_ref = bool(
        _info_state_enabled() and isinstance(reference, dict)
        and any(_is_info_reference_expr(expr)
                for expr in reference.get("expressions") or []))
    if has_info_ref:
        info["reference"] = reference
        info["reference_text"] = reference.get("reference_text", "")
        info["reference_kind"] = reference.get("reference_kind", "")
        info["candidates"] = [
            {"id": c.get("info_id"), "name": c.get("observation"),
             "type": "information"}
            for c in reference.get("info_candidates") or []]
        if reference.get("resolved") and reference.get("info_id"):
            info.update({"route": "evidence",
                         "reason": reference.get("reason") or "resolved_info",
                         "entity_ids": [],
                         "info_id": reference.get("info_id", ""),
                         "info_ids": list(reference.get("info_ids") or [])})
        else:
            info.update({"route": "clarify",
                         "reason": reference.get("reason") or "no_info",
                         "clarify": True, "entity_ids": [],
                         "info_id": "", "info_ids": []})
            return info
    elif explicit:
        eids = explicit
        info.update({"route": "evidence", "reason": "explicit",
                     "entity_ids": eids})
    elif reference.get("is_reference"):
        info["reference"] = reference
        info["reference_text"] = reference.get("reference_text", "")
        info["reference_kind"] = reference.get("reference_kind", "")
        info["candidates"] = [
            {"id": c.get("id"), "name": c.get("name"), "type": c.get("type")}
            for c in reference.get("candidates") or []]
        if reference.get("resolved"):
            eids = list(reference.get("entity_ids") or [])
            info.update({"route": "evidence", "reason": "resolved",
                         "entity_ids": eids})
        else:
            info.update({"route": "clarify",
                         "reason": reference.get("reason") or "clarify",
                         "clarify": True, "entity_ids": []})
            return info
    else:
        eids = list(entity_ids) if entity_ids is not None else rag_entities(
            state, q, round_no=round_no, history=history, display=display)
        info.update({"route": "evidence" if eids else "no_evidence",
                     "reason": "rag" if eids else "no_entity",
                     "entity_ids": list(eids)})

    items = build_evidence(
        state, q, round_no, entity_ids=info["entity_ids"],
        history=history, display=display,
        reference=info.get("reference"))
    info["items"] = list(items or [])
    if not info["items"]:
        info["route"] = "no_evidence"
        info["reason"] = "no_items" if info["reason"] in (
            "explicit", "resolved", "resolved_info") else info["reason"]
    return info


def render_clarify() -> str:
    """澄清块（只让 KP 先反问确认指代，不查旧事、不回答事实）。"""
    return CLARIFY_BLOCK


def build_clarify_block() -> str:
    return CLARIFY_BLOCK


def _fallback_reject_reason(text: str) -> str:
    """受控回退最小内容校验：纯标点/空白、/*、//、查询：类元信息 → 拒绝。"""
    t = _text(text)
    if not t:
        return "empty_text"
    if not _FALLBACK_SUBSTANTIVE_RE.search(t):
        return "trivial_text"
    if _FALLBACK_META_START_RE.match(t):
        return "metadata"
    if _FALLBACK_BLOCK_COMMENT_RE.search(t) or "//" in t:
        return "metadata"
    if _FALLBACK_META_QUERY_RE.search(t):
        return "metadata"
    if "查询：" in t or "查询:" in t:
        return "metadata"
    return ""


def _is_substantive_text(text) -> bool:
    return not _fallback_reject_reason(str(text or ""))


def _looks_like_clarification(text) -> bool:
    """只认「先问玩家指的是哪个/哪一段」这类澄清句（不判事实答案）。"""
    t = _text(text)
    if not t:
        return False
    if "你指的是" in t:
        return True
    if "哪一段" in t and ("指" in t or "说" in t or t.endswith(("？", "?"))):
        return True
    return False


def _is_clarify_response(text) -> bool:
    """clarify 路由的 KP 输出是否是反问/澄清（含任意问号或明确指认词）。"""
    t = _text(text)
    if not t:
        return False
    if "？" in t or "?" in t:
        return True
    return any(word in t for word in (
        "你指的是", "你指的", "你问的是", "指的是哪", "哪一段", "哪一个",
        "哪一块", "哪一处", "你是说",
    ))


def _card_map(state) -> dict[str, list[dict]]:
    """一次快照读出 entity_card → {entity_id: [card, ...]}（只读、不注册类型）。"""
    try:
        typed = state.snapshot().get("typed_data", {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    cards = typed.get("entity_card", {}) or {}
    out: dict[str, list[dict]] = {}
    for card in cards.values() if isinstance(cards, dict) else []:
        if not isinstance(card, dict):
            continue
        for eid in card.get("entity_ids") or []:
            key = _text(eid)
            if key:
                out.setdefault(key, []).append(card)
    return out


def _card_text(card_map, entity_id: str) -> str:
    """实体卡可见字段拼成的字面文本（只用于 RAG 候选匹配，不作证据）。"""
    cards = (card_map or {}).get(entity_id) if isinstance(card_map, dict) else []
    parts: list[str] = []
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        for key in ("role", "tone", "speech", "sensory"):
            val = _text(card.get(key))
            if val:
                parts.append(val)
        constraints = card.get("constraints")
        if isinstance(constraints, (list, tuple)):
            for item in constraints:
                val = _text(item)
                if val:
                    parts.append(val)
        elif _text(constraints):
            parts.append(_text(constraints))
    return " ".join(parts)


def _explicit_entities(state, text) -> list[str]:
    """问题里的显式规范名/别名（只读字面匹配；不做指代/语义）。

    空白归一后比对已登记名/别名：整段精确命中，或 ≥2 字子串命中；
    按命中字面长度降序、同长按登记序，最多 MAX_ENTITIES 个。
    """
    norm = _SPACE_RE.sub("", str(text or ""))
    if not norm:
        return []
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        entities = []
    hits: list[tuple[int, int, int, str]] = []
    for order, ent in enumerate(entities or []):
        eid = _text(_as_dict(ent).get("id"))
        if not eid:
            continue
        best = 0
        for lit in _entity_literals(state, eid):
            if not lit:
                continue
            if lit == norm:
                best = max(best, len(lit))
            elif len(lit) >= 2 and lit in norm:
                best = max(best, len(lit))
        if best > 0:
            hits.append((best, -order, 0, eid))
    hits.sort(reverse=True)
    out: list[str] = []
    for _len, _neg_order, _kind, eid in hits:
        if eid not in out:
            out.append(eid)
        if len(out) >= MAX_ENTITIES:
            break
    return out


# ============================================================
# 历史源（narrative_log + 传入的 history / display）
# ============================================================
def _history_records(state, history=None, display=None,
                     include_user: bool = False) -> list[dict]:
    """只读收集叙事历史 → [{round, body}]（去重、保序、坏档跳过）。

    来源顺序：narrative_log（若有）→ display（带轮次）→ history。
    history 条目若没有 round 字段，轮次记 0（渲染为「轮次未知」），不伪造。
    `include_user=True` 时额外收玩家输入（仅事件性指代证据用；正常询问路径
    仍只收 KP 叙事原文，避免改变既有证据来源）。
    """
    out: list[dict] = []
    seen_bodies: set[str] = set()

    def add(round_no, body) -> None:
        text = _norm_ws(body)
        if not text or text in seen_bodies:
            return
        try:
            rnd = int(round_no or 0)
        except (TypeError, ValueError):
            rnd = 0
        seen_bodies.add(text)
        out.append({"round": rnd, "body": text})

    try:
        records = _narrative_log.list_records(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        records = []
    for rec in records or []:
        if isinstance(rec, dict):
            add(rec.get("round"), rec.get("body"))
    for row in display or []:
        if isinstance(row, dict):
            if include_user:
                add(row.get("round"), row.get("input"))
            add(row.get("round"), row.get("kp"))
    for msg in history or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role not in ("assistant", "user"):
            continue
        if role == "user" and not include_user:
            continue
        if msg.get("type"):            # 契约/系统注入类型不是叙事正文
            continue
        add(msg.get("round"), msg.get("content"))
    return out


def _question_frags(question) -> set[str]:
    """问题 2–6 字字面片段（复用 recall_contract，去停用字/词）。"""
    try:
        return set(_recall.question_fragments(question or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        return set()


def _ngram(question, text) -> int:
    try:
        return int(_recall.ngram_overlap(question or "", text or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        return 0


# ============================================================
# 询问判定
# ============================================================
def is_query(text, state=None, round_no: int = 0, *,
             history=None, display=None) -> bool:
    """是否询问轮（只读、复用 recall_contract 的字面问句判定；不调 LLM）。

    · 空文本 / `__START__` / OOC（`//` 前缀）→ False；
    · 问句信号：`recall_contract.is_question`（引号剥离 + 字面问句信号）；
    · 不给 state：只回问句信号（纯文本判定，供单测/纯函数调用）；
    · 给 state：还须（RAG 追到至少一个候选实体）或（提到之前/上次），
      与 `recall_contract.build_injection_text` 的触发口径同向，
      避免把「现在几点」这类普通问句误当询问轮。
    """
    t = _text(text)
    if not t or t == "__START__" or t.startswith("//"):
        return False
    if not _recall.is_question(t):
        return False
    if state is None:
        return True
    if _recall.mentions_past(t):
        return True
    # 指代类问题即使 RAG 追不到实体，也先识别为询问路由（后面由 clarify
    # 承接，不能当成「无记录」直接不记得）。
    if is_reference(t):
        return True
    return bool(rag_entities(state, t, round_no=round_no,
                             history=history, display=display))


# ============================================================
# 实体 RAG（显式名/别名 + 字面 n-gram）
# ============================================================
def _entity_corpus(state, entity_id: str, history_records=None,
                   card_map=None) -> str:
    """实体的可匹配字面文本：名/别名 + 卡片 + active 条目 + 相关历史正文。"""
    lits = _entity_literals(state, entity_id)
    parts: list[str] = list(lits)
    if card_map is None:
        card_map = _card_map(state)
    card = _card_text(card_map, entity_id)
    if card:
        parts.append(card)
    entries = _active_entries(state, entity_id)
    for row in entries or []:
        if not isinstance(row, dict):
            continue
        content = _text(row.get("content"))
        quote = _text(row.get("quote"))
        if content:
            parts.append(content)
        if quote:
            parts.append(quote)
    for rec in history_records or []:
        body = _text(rec.get("body"))
        if body and any(lit and lit in body for lit in lits):
            parts.append(body)
    return " ".join(p for p in parts if p)


def rag_entities(state, question, round_no: int = 0, *,
                 history=None, display=None) -> list[str]:
    """问题 → 最多 MAX_ENTITIES 个候选实体 id（只读、不猜、不调 LLM）。

    ① 显式名/别名：只读字面匹配已登记名/别名（不调 `recall_contract.
       collect_entities`——其内部 entity_model 读口会 ensure_types，不是
       严格零写入）；
    ② 字面字符 n-gram：对每个实体拼（规范名/别名 + entity_card +
       entity_entry active 条目 + 提到该实体的历史正文）与问题做 n-gram
       重叠，重叠 > 0 进候选，按重叠数降序补足到 3 个。

    返回 entity_id 列表（去重保序）；坏档/空问题 → []。
    """
    q = _text(question)
    if not q:
        return []
    out: list[str] = []
    for eid in _explicit_entities(state, q):
        eid = _text(eid)
        if eid and eid not in out:
            out.append(eid)
    if len(out) >= MAX_ENTITIES:
        return out[:MAX_ENTITIES]

    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        entities = []
    hist = _history_records(state, history=history, display=display)
    card_map = _card_map(state)
    scored: list[tuple[int, int, str]] = []
    for order, ent in enumerate(entities or []):
        eid = _text(_as_dict(ent).get("id"))
        if not eid or eid in out:
            continue
        if not _entity_name(state, eid):
            continue
        corpus = _entity_corpus(state, eid, hist, card_map)
        score = _ngram(q, corpus)
        if score <= 0:
            continue
        # 名字/别名的命中额外加权（同分时更贴近问题指称）
        score += _ngram(q, " ".join(_entity_literals(state, eid)))
        scored.append((score, order, eid))
    scored.sort(key=lambda x: (-x[0], x[1]))
    for _score, _order, eid in scored:
        if eid not in out:
            out.append(eid)
        if len(out) >= MAX_ENTITIES:
            break
    return out[:MAX_ENTITIES]


# ============================================================
# 历史片段（原文摘取；不改写）
# ============================================================
def _reference_evidence_terms(reference) -> list[str]:
    """指代解析结果 → 历史证据匹配的补充字面词（只做字符串匹配）。"""
    if not isinstance(reference, dict):
        return []
    out: list[str] = []

    def add(value) -> None:
        term = _text(value)
        if term and len(term) <= 12 and term not in out:
            out.append(term)

    for expr in reference.get("expressions") or []:
        if not isinstance(expr, dict):
            continue
        add(expr.get("head"))
        add(expr.get("text"))
        kind = expr.get("kind")
        if kind in ("sound", "person"):
            for word in ("声音", "声", "响", "说", "道", "问", "喊", "回答",
                         "开口", "话音"):
                add(word)
        elif kind == "event":
            for word in _event_base_terms(expr.get("text") or ""):
                add(word)
        elif kind == "object":
            add(expr.get("head"))
        elif kind == "place":
            add(expr.get("head"))
    kind = reference.get("reference_kind")
    if kind in ("sound", "person"):
        for word in ("声音", "声", "响", "说", "道", "问", "喊", "回答",
                     "开口", "话音"):
            add(word)
    return out


def _history_snippet(body: str, question, literals: list[str],
                     extra_terms=None) -> str:
    """历史正文 → ≤MAX_QUOTE_CHARS 的原文片段（以命中词/名为锚，只切范围）。"""
    text = _norm_ws(body)
    if len(text) <= MAX_QUOTE_CHARS:
        return text
    anchors: list[str] = []
    anchors.extend(sorted(_question_frags(question), key=len, reverse=True))
    anchors.extend(sorted((lit for lit in literals if lit), key=len, reverse=True))
    anchors.extend(sorted((t for t in (extra_terms or []) if t),
                          key=len, reverse=True))
    pos = -1
    for anchor in anchors:
        if anchor:
            pos = text.find(anchor)
            if pos >= 0:
                break
    if pos < 0:
        return text[:MAX_QUOTE_CHARS]
    start = max(0, pos - HISTORY_LEAD_CHARS)
    return text[start:start + MAX_QUOTE_CHARS].strip()


def _history_candidates(records, question, literals,
                        reference=None) -> list[tuple]:
    """相关历史候选 → (score, round, body, quote)，按相关度排序。"""
    frags = _question_frags(question)
    ref_terms = _reference_evidence_terms(reference)
    extra_frags = [t for t in ref_terms if t and t not in frags]
    early = any(w in _text(question)
                for w in getattr(_recall, "EARLY_QUESTION_WORDS", ()))
    out: list[tuple] = []
    for rec in records or []:
        body = _text(rec.get("body"))
        if not body:
            continue
        rnd = int(rec.get("round") or 0)
        matched = [f for f in frags if f in body]
        matched_extra = [f for f in extra_frags if f in body]
        lit_hits = [lit for lit in literals if lit and lit in body]
        lit_in_q = [lit for lit in lit_hits if lit in _text(question)]
        if not matched and not lit_in_q and not (
                reference is not None and (matched_extra or lit_hits)):
            continue
        score = sum(len(f) ** 2 for f in matched)
        score += sum(len(f) ** 2 for f in matched_extra)
        score += _ngram(question, body)
        score += len(lit_in_q) * 5
        if reference is not None and lit_hits:
            # 指代已解析到实体：该实体的原文命中是客观强线索（不再要求实体名
            # 出现在问题里）；只给温和加权，避免压过问题槽位词。
            score += len(lit_hits) * 4
        quote = _history_snippet(body, question, literals, extra_frags)
        if not quote:
            continue
        out.append((score, rnd, body, quote))
    # 有「之前/当时/原话/最早…」时同分按轮次升序（选早）；否则按最近
    out.sort(key=lambda x: (x[0], -x[1] if early else x[1]), reverse=True)
    return out


# ============================================================
# 证据包
# ============================================================
def _entry_candidates(state, entity_ids, question) -> list[tuple]:
    """候选实体的 active 条目 → (score, round, quote, row, entity_id)。"""
    frags = _question_frags(question)
    q = _text(question)
    out: list[tuple] = []
    for eid in entity_ids or []:
        if not eid:
            continue
        name = _entity_name(state, eid)
        if not name:
            continue
        literals = _entity_literals(state, eid)
        explicit = any(lit and lit in q for lit in literals)
        entries = _active_entries(state, eid)
        per_entity: list[tuple] = []
        for row in entries or []:
            if not isinstance(row, dict):
                continue
            content = _text(row.get("content"))
            quote = _text(row.get("quote"))
            if not content and not quote:
                continue
            evidence_quote = quote or content
            hay = name + " " + content + " " + quote
            matched = [f for f in frags if f in hay]
            score = sum(len(f) ** 2 for f in matched)
            score += _ngram(question, hay)
            if explicit:
                score += 2
            if score <= 0:
                continue
            try:
                rnd = int(row.get("round") or 0)
            except (TypeError, ValueError):
                rnd = 0
            per_entity.append((score, rnd, evidence_quote, row, eid))
        per_entity.sort(key=lambda x: (x[0], x[1]), reverse=True)
        out.extend(per_entity[:MAX_ENTRIES_PER_ENTITY])
    out.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return out


def build_evidence(state, question, round_no: int = 0, *,
                   entity_ids=None, history=None, display=None,
                   reference=None) -> list[dict]:
    """取证据包（只读）：叙事历史优先，其次 entity_entry；固定编号 E1..En。

    每条证据 dict：
      - `id`     : "E1".."En"（固定编号，不随校验重排）
      - `quote`  : 原文（历史片段或条目 quote；条目无 quote 时退回 content；
                   只截断不改写）
      - `round`  : 轮次（int；历史条目取 narrative_log/display 的轮次，
                   取不到记 0，不伪造）
      - `source` : "history"（narrative_log/display/history）或
                   "entity_entry"
      - 其余附注字段（`entity_id` / `kind` / `source_type` / `body`）仅供
        调用方/测试观察，不参与渲染必含三字段。

    「优先历史源事实」：先取相关历史原文（最多 MAX_EVIDENCE 条），剩余名额
    才给 entity_entry；同一 quote 去重。无证据 → `[]`（空包）。
    """
    q = _text(question)
    if not q:
        return []
    # 只在调用方没给 reference 时解析一次；显式实体仍优先于指代。
    if reference is None and is_reference(q):
        reference = resolve_reference(state, q, round_no,
                                      history=history, display=display)
    # 声音/传闻已解析到 information_state：证据只给玩家可见 observation，
    # 不读叙事历史/实体条目，避免把后台 source/cause 从旧文里漏出来。
    if isinstance(reference, dict) and reference.get("info_id"):
        return _build_info_evidence(state, reference)
    # 信息状态开启但声音/传闻没有强 info：不退回实体/历史证据。
    if (_info_state_enabled() and isinstance(reference, dict)
            and reference.get("is_reference")
            and any(_is_info_reference_expr(expr)
                    for expr in reference.get("expressions") or [])):
        return []
    explicit = _explicit_query_entities(state, q)
    if entity_ids is None:
        if explicit:
            entity_ids = explicit
        elif isinstance(reference, dict) and reference.get("is_reference"):
            if reference.get("resolved"):
                entity_ids = list(reference.get("entity_ids") or [])
            else:
                # 指代无强候选/多候选/超出三轮：不拿弱 n-gram 硬凑证据。
                return []
        else:
            entity_ids = rag_entities(state, q, round_no=round_no,
                                      history=history, display=display)
    entity_ids = [eid for eid in (entity_ids or []) if eid]
    if explicit and reference and reference.get("is_reference"):
        # 显式实体优先：不把指代增益套到显式路径上。
        reference = None
    if not (isinstance(reference, dict) and reference.get("resolved")):
        reference = None
    literals: list[str] = []
    for eid in entity_ids:
        for lit in _entity_literals(state, eid):
            if lit and lit not in literals:
                literals.append(lit)

    include_user = bool(
        isinstance(reference, dict)
        and any(isinstance(expr, dict) and expr.get("kind") == "event"
                for expr in reference.get("expressions") or []))
    records = _history_records(state, history=history, display=display,
                               include_user=include_user)
    selected: list[dict] = []
    seen_quotes: set[str] = set()

    # ① 历史源事实优先
    for _score, rnd, _body, quote in _history_candidates(
            records, q, literals, reference=reference):
        key = _norm_ws(quote)
        if not key or key in seen_quotes:
            continue
        seen_quotes.add(key)
        selected.append({
            "quote": quote,
            "round": rnd,
            "source": "history",
        })
        if len(selected) >= MAX_EVIDENCE:
            break

    # ② 剩余名额给 entity_entry（按相关度；历史已占满则不取）
    if len(selected) < MAX_EVIDENCE:
        for _score, rnd, quote, row, eid in _entry_candidates(
                state, entity_ids, q):
            key = _norm_ws(quote)
            if not key or key in seen_quotes:
                continue
            seen_quotes.add(key)
            selected.append({
                "quote": quote,
                "round": rnd,
                "source": "entity_entry",
                "entity_id": eid,
                "kind": _text(row.get("kind")),
                "source_type": _text(row.get("source_type")),
            })
            if len(selected) >= MAX_EVIDENCE:
                break

    # 固定编号 E1..En（在最终顺序上一次性编号）
    for idx, item in enumerate(selected, 1):
        item["id"] = f"E{idx}"
    return selected


# ============================================================
# 证据块渲染
# ============================================================
def _items_of(evidence) -> list:
    """接受证据列表或 {items: [...]} 包装；其他 → []。"""
    if isinstance(evidence, dict):
        raw = evidence.get("items")
        return list(raw) if isinstance(raw, (list, tuple)) else []
    if isinstance(evidence, (list, tuple)):
        return list(evidence)
    return []


# ============================================================
# 受控回退（纯函数 + 受控调用消息）
# ============================================================
def _fallback_label(item, idx: int) -> str:
    return _text(item.get("id") or item.get("label")) if isinstance(item, dict) \
        else ""


def _fallback_evidence_map(evidence) -> dict[str, str]:
    """证据包 → {E#: 归一空白后的原文}（只读、保序）。"""
    out: dict[str, str] = {}
    for idx, item in enumerate(_items_of(evidence)):
        if not isinstance(item, dict):
            continue
        label = _fallback_label(item, idx) or f"E{idx + 1}"
        quote = _norm_ws(item.get("quote"))
        if label and quote:
            out[label] = quote
    return out


def build_fallback_messages(question, evidence) -> list[dict]:
    """构造受控回退消息：只含“问题 + 证据 E# 原文”与输出规范。

    · 不含旧场景/history/系统机制词；证据包为空 / 问题为空 → []（不调用）；
    · 消息：system=只抽取原文片段的输出规范；user=问题 + 每条 E# 原文；
    · 不写状态、不调 LLM（纯函数）。
    """
    q = _text(question)
    rows = _items_of(evidence)
    lines: list[str] = []
    for idx, item in enumerate(rows):
        if not isinstance(item, dict):
            continue
        label = _fallback_label(item, idx) or f"E{idx + 1}"
        quote = _norm_ws(item.get("quote"))
        if label and quote:
            lines.append(f"[{label}] {quote}")
    if not q or not lines:
        return []
    return [
        {"role": "system", "content": FALLBACK_SYSTEM_PROMPT},
        {"role": "user", "content": f"问题：{q}\n\n原文：\n" + "\n".join(lines)},
    ]


def parse_fallback_json(raw):
    """解析受控回退 JSON `{"answer":[{"text":"...","evidence_id":"E1"}]}`。

    返回 ``list[dict]``（每项仅保留 text/evidence_id 两个字符串字段）；
    坏 JSON / 非对象 / 缺 answer / answer 非列表 / 项结构不对 → ``None``。
    合法空答案 ``{"answer":[]}`` 返回 ``[]``。
    """
    blob = _extract_json_object(str(raw or ""))
    if not blob:
        return None
    try:
        obj = json.loads(blob)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    answer = obj.get("answer")
    if not isinstance(answer, list):
        return None
    out: list[dict] = []
    for item in answer:
        if not isinstance(item, dict):
            return None
        text = item.get("text")
        evidence_id = item.get("evidence_id")
        if not isinstance(text, str) or not isinstance(evidence_id, str):
            return None
        out.append({"text": text, "evidence_id": evidence_id.strip()})
    return out


def validate_fallback_parsed(parsed, evidence) -> dict:
    """校验解析后的回答项；返回 ``{"ok","text","reason"}``。

    每一项都必须：evidence_id 存在于本轮证据包；text 非空、含实质字词、
    不是 `/*`/`//`/`查询：`类元信息，且（归一空白后）是对应 quote 的连续
    片段。任何一项不合格 → 整份拒绝（ok=False/ text=""）。
    只做“是否原文片段 + 最小内容”的客观校验，不判断语义支持。
    """
    by_id = _fallback_evidence_map(evidence)
    if not isinstance(parsed, list) or not parsed:
        return {"ok": False, "text": "", "reason": "empty_answer"}
    if not by_id:
        return {"ok": False, "text": "", "reason": "no_evidence"}
    texts: list[str] = []
    for row in parsed:
        if not isinstance(row, dict):
            return {"ok": False, "text": "", "reason": "bad_item"}
        eid = _text(row.get("evidence_id"))
        quote = by_id.get(eid)
        if not quote:
            return {"ok": False, "text": "", "reason": "bad_evidence_id"}
        text = _norm_ws(row.get("text"))
        reject = _fallback_reject_reason(text)
        if reject:
            return {"ok": False, "text": "", "reason": reject}
        if text not in quote:
            return {"ok": False, "text": "", "reason": "not_extractive"}
        if text not in texts:
            texts.append(text)
    return {"ok": True, "text": "".join(texts).strip(), "reason": "ok"}


def evaluate_fallback_answer(raw, evidence) -> dict:
    """受控回退回答的解析+校验入口；返回 ``{"ok","text","reason"}``。

    无证据 → no_evidence；坏 JSON → bad_json；坏编号/非原文片段 → 拒绝；
    通过 → text 为可上屏的抽取文本（不含证据编号/校验信息）。
    """
    if not _fallback_evidence_map(evidence):
        return {"ok": False, "text": "", "reason": "no_evidence"}
    parsed = parse_fallback_json(raw)
    if parsed is None:
        return {"ok": False, "text": "", "reason": "bad_json"}
    return validate_fallback_parsed(parsed, evidence)


def _round_text(round_no) -> str:
    try:
        rnd = int(round_no or 0)
    except (TypeError, ValueError):
        rnd = 0
    return f"第{rnd}轮" if rnd > 0 else "轮次未知"


def render_evidence(items) -> str:
    """证据包 → `【询问证据】` 块（带 E#、轮次、原文）；空包 → ""。"""
    rows = _items_of(items)
    if not rows:
        return ""
    lines = [EVIDENCE_HEADER]
    for idx, item in enumerate(rows):
        if not isinstance(item, dict):
            continue
        label = _text(item.get("id") or item.get("label"))
        if not label:
            label = f"E{idx + 1}"
        quote = _norm_ws(item.get("quote"))
        if not label or not quote:
            continue
        lines.append(f"[{label}] {_round_text(item.get('round'))}：{quote}")
    if len(lines) <= 1:
        return ""
    return "\n".join(lines)


# ============================================================
# 引用门
# ============================================================
def _valid_labels(items) -> set[str]:
    valid: set[str] = set()
    for idx, item in enumerate(_items_of(items)):
        label = ""
        if isinstance(item, dict):
            label = _text(item.get("id") or item.get("label"))
        elif isinstance(item, str):
            label = item.strip()
        if not label:
            label = f"E{idx + 1}"
        if re.fullmatch(r"E\d+", label):
            valid.add(label)
    return valid


def _strip_echoed_evidence_block(text) -> str:
    """去掉 KP 复述出来的证据块/证据行（证据块与校验信息不上屏）。"""
    out: list[str] = []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if "【询问证据】" in stripped:
            continue
        if _ECHO_EVIDENCE_RE.match(stripped):
            continue
        out.append(line)
    return "\n".join(out)


def gate_answer(answer, evidence, *, clarify=False) -> str:
    """解析 `[E#]`，只保留至少含一个有效 E# 的句子（标记从输出剥掉）。

    规则：
    · `clarify=True`：跳过证据引用门，**不删澄清句**；剥掉复述的证据块/引用
      标记后保留整段反问，空白/纯标点 → 程序兜底 `CLARIFY_ANSWER`；
    · 有效 E# 集合 = 本轮证据包里的编号；
    · 逐句判定：句子含至少一个有效 `[E#]` → 保留该句并剥掉所有引用标记；
      无引用 / 只有坏引用 → 整句剔除；
    · 证据块（`【询问证据】` 行、`[E#] 第N轮：` 行）不上屏；
    · 证据包为空 → 返回固定无记录兜底 `NO_EVIDENCE_ANSWER`，不伪造证据、
      不放行无引用编造；
    · 证据包非空但没有任何句子通过 → 返回 ""（不补写、不伪造回答）。

    诚实边界：本函数只校验「句子挂的编号是否在本轮证据包中」，不判断该编号
    的原文是否语义支持该句。
    """
    if clarify:
        text = _strip_echoed_evidence_block(answer)
        text = _MARKER_RE.sub("", text).strip()
        if not _is_substantive_text(text) or not _is_clarify_response(text):
            return CLARIFY_ANSWER
        return text
    items = _items_of(evidence)
    if not items:
        # 无证据包时仍优先保留明确的澄清反问（gate 不删澄清句）；其余无记录
        # 走固定兜底，不伪造证据。
        _clarify_text = _MARKER_RE.sub(
            "", _strip_echoed_evidence_block(answer)).strip()
        if _looks_like_clarification(_clarify_text):
            return _clarify_text
        return NO_EVIDENCE_ANSWER
    valid = _valid_labels(items)
    text = _strip_echoed_evidence_block(answer)

    kept_lines: list[str] = []
    for line in text.splitlines():
        sentences = _SENTENCE_RE.findall(line)
        if not sentences:
            continue
        kept: list[str] = []
        for sentence in sentences:
            markers = _MARKER_RE.findall(sentence)
            if not any(f"E{num}" in valid for num in markers):
                continue
            clean = _MARKER_RE.sub("", sentence)
            clean = re.sub(r"[ \t]{2,}", " ", clean).strip()
            if clean:
                kept.append(clean)
        if kept:
            kept_lines.append("".join(kept))
    return "\n".join(kept_lines).strip()
