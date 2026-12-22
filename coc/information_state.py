# -*- coding: utf-8 -*-
"""信息状态与因果母体（纯状态 API + 规则捕获）
=================================================


定位
----
把「玩家听到的一声 / 听到的一条传闻 / 观察到的一次状态变化」落成
``state.typed_data`` 里一条独立的 ``information_state`` 记录。记录同时保存：

* **玩家侧可见**：``observation``（玩家实际看到/听到的原文）；
* **后台侧因果**：``source`` / ``cause_template`` / ``cause_bindings``；
* **知识边界**：``player_knows_source`` 决定玩家能否看到后台来源。

落点
----
扩展类型 ``information_state``（``register_type`` 幂等，不进
``config.CORE_STATE_TYPES`` 冻结表），两个键：:

    {"infos": {
        "info_1": {
            "info_id": "info_1",
            "kind": "sound|rumor|state_change",
            "observation": "玩家可见原文",
            "player_claim": "玩家声称/认为的是什么（可空）",
            "source": "后台来源实体/文本，未知时固定 'unknown'",
            "cause_template": "sound_cause_v1|rumor_v1|state_change_v1",
            "cause_bindings": {"必需角色槽": "值或 'unknown'"},
            "truth_status": "provisional|confirmed|refuted",
            "player_knows_source": false,
            "evidence_quote": "原文证据片段",
            "round": 0,
            "status": "active|resolved|archived|retracted",
        }
    }, "next_seq": 1}

三套母体
--------
``sound_cause_v1``  : kind=sound       必需角色槽 emitter / mechanism / location
``rumor_v1``        : kind=rumor       必需角色槽 origin / claim / channel
``state_change_v1`` : kind=state_change 必需角色槽 subject / before / after / cause

未知角色必须显式写 ``"unknown"``，不得编造具体因果。非 provisional 的
``confirmed`` 要求所有必需角色槽有非 unknown 的具体值；``source=unknown``
只能配 ``truth_status=provisional``，且玩家不可能已知来源。

宪法依据
--------
* **分工原则**：程序只做字段结构、母体角色槽、来源是否未知、玩家知识边界
  这些客观校验；这条信息在剧情上「意味着什么 / 怎么回答」仍由 AI 判断。
* **AI 判断权保留**：``admit_info`` 不判断信息真假、不替 KP 补写因果；捕获
  只记录叙事里明确出现的声音/传闻，不做语义推断。
* **盲 AI 原则**：``player_view`` 是玩家侧唯一出口；未揭示来源时只给它
  ``observation``，不暴露后台 ``source`` / ``cause_template`` / ``cause_bindings``。
* **有序度**：坏档 / 未注册类型读空；校验失败不写状态；单轮捕获有上限。
* **剃刀原理**：只建一张信息表、三套母体与三个公开口（admit/capture/player_view）；
  不建剧情推演、不调 LLM、不写别的状态类型。
* **开关法**：模块不注册模块总线、不自己决定启用；由调用方按
  ``config.INFO_STATE_ENABLED`` 一次判断，关态零调用、零写入。
* **逻辑锚**：所有字段、模板角色槽、玩家视图可被快照复算；失败返回明确
  ``reason``，不抛、不猜。
"""
from __future__ import annotations

import re

MODULE_NAME = "information_state"
STATE_TYPE = "information_state"      # 扩展类型（register_type 幂等）
KEY_INFOS = "infos"
KEY_NEXT_SEQ = "next_seq"
UNKNOWN = "unknown"

FIELDS = (
    "info_id",
    "kind",
    "observation",
    "player_claim",
    "source",
    "cause_template",
    "cause_bindings",
    "truth_status",
    "player_knows_source",
    "evidence_quote",
    "round",
    "status",
)

TEMPLATE_SOUND = "sound_cause_v1"
TEMPLATE_RUMOR = "rumor_v1"
TEMPLATE_STATE_CHANGE = "state_change_v1"

TEMPLATES = {
    TEMPLATE_SOUND: {
        "kind": "sound",
        "required_roles": ("emitter", "mechanism", "location"),
        "description": "声音/响动的来源、发声机制、位置",
    },
    TEMPLATE_RUMOR: {
        "kind": "rumor",
        "required_roles": ("origin", "claim", "channel"),
        "description": "传闻的源头、内容、传播渠道",
    },
    TEMPLATE_STATE_CHANGE: {
        "kind": "state_change",
        "required_roles": ("subject", "before", "after", "cause"),
        "description": "状态变化的主体、变化前、变化后、原因",
    },
}

# 角色槽别名：调用方用近义槽名时归一到模板的规范槽名（不消灭语义）。
_ROLE_ALIASES = {
    TEMPLATE_SOUND: {
        "source": "emitter", "source_agent": "emitter", "agent": "emitter",
        "sender": "emitter", "object": "emitter", "producer": "emitter",
        "cause": "mechanism", "how": "mechanism", "process": "mechanism",
        "reason": "mechanism",
        "place": "location", "site": "location", "where": "location",
        "position": "location",
    },
    TEMPLATE_RUMOR: {
        "source": "origin", "source_agent": "origin", "agent": "origin",
        "from": "origin",
        "content": "claim", "what": "claim", "text": "claim",
        "rumor": "claim",
        "via": "channel", "medium": "channel", "route": "channel",
        "method": "channel",
    },
    TEMPLATE_STATE_CHANGE: {
        "entity": "subject", "target": "subject", "object": "subject",
        "who": "subject",
        "old": "before", "old_value": "before", "from": "before",
        "previous": "before",
        "new": "after", "new_value": "after", "to": "after",
        "result": "after",
        "reason": "cause", "why": "cause",
    },
}

TRUTH_STATUSES = ("provisional", "confirmed", "refuted")
STATUSES = ("active", "resolved", "archived", "retracted")

# 规则捕获：仅识别明确的声音/传闻词，不做语义推断；普通比喻/气味不在词表。
MAX_CAPTURE_PER_ROUND = 3
MAX_OBSERVATION_CHARS = 240

_SOUND_CUES = (
    "声音", "声响", "响声", "响动", "脚步声", "钟声", "低语", "话音",
    "嗓音", "说话声", "笑声", "哭声", "喊声", "叫声", "回声", "喘息声",
    "水声", "风声", "雨声",
)
_RUMOR_CUES = (
    "传闻", "传言", "流言", "据说", "据传", "听说是", "听说",
)
_NEGATION_PREFIXES = (
    "没有", "没", "无", "毫无", "听不见", "听不到", "没有听到", "不曾",
    "并未", "并非", "不是",
)
_SENTENCE_RE = re.compile(r"[^。！？!?\n]+[。！？!?]?")


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _ensure_type(state) -> None:
    """注册信息状态类型（幂等；扩展类型，不进 CORE_STATE_TYPES 冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="信息状态（玩家观察 / 后台因果母体 / 来源是否揭示）")


def register_type(state) -> None:
    """公开的类型注册口（StateStore.register_type 本身幂等）。"""
    _ensure_type(state)


def _read_infos(state) -> dict:
    """只读全部记录副本；未注册 / 坏档 / 非 dict → {}（不抛、不写）。"""
    try:
        raw = state.get_data(STATE_TYPE, KEY_INFOS, {})
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        rec = dict(value)
        rec.setdefault("info_id", str(key))
        out[str(key)] = rec
    return out


def _read_next_seq(state, infos: dict) -> int:
    try:
        seq = int(state.get_data(STATE_TYPE, KEY_NEXT_SEQ, 0) or 0)
    except Exception:      # noqa: BLE001 - 只读防呆
        seq = 0
    if seq > 0:
        return seq
    seq = 1
    for info_id in infos:
        tail = _text(info_id).rsplit("_", 1)[-1]
        if tail.isdigit():
            seq = max(seq, int(tail) + 1)
    return seq


def _normalize_bindings(template: str, raw) -> tuple[dict, str]:
    """角色槽别名归一；非 dict → ({}, reason)。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        return {}, "invalid_bindings"
    aliases = _ROLE_ALIASES.get(template, {})
    out: dict = {}
    for key, value in raw.items():
        name = _text(key)
        if not name:
            continue
        canonical = aliases.get(name, name)
        # 规范槽已存在时以规范槽为准；否则别名归一。
        if canonical in out and name != canonical:
            continue
        out[canonical] = value
    return out, ""


def _is_unknown(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        text = value.strip().lower()
        return text in ("", UNKNOWN, "未知", "none", "null")
    return False


def _next_info_id(state, infos: dict, requested="") -> tuple[str, int]:
    seq = _read_next_seq(state, infos)
    requested = _text(requested)
    if requested:
        if requested in infos:
            return "", seq
        tail = requested.rsplit("_", 1)[-1]
        if tail.isdigit():
            seq = max(seq, int(tail) + 1)
        return requested, seq
    while True:
        candidate = f"info_{seq}"
        seq += 1
        if candidate not in infos:
            return candidate, seq


def admit_info(state, *, info_id="", kind="", observation="", player_claim="",
               source=UNKNOWN, cause_template="", cause_bindings=None,
               truth_status="", player_knows_source=False, evidence_quote="",
               round=0, round_no=None, status="active", **extra) -> dict:
    """写入一条信息状态；成功返回 ``{ok, record, info_id}``。

    校验（失败一律不写状态、不注册类型）：
      · ``cause_template`` 必须是三母体之一，``kind`` 与模板一致（可省略由模板推出）；
      · ``observation`` 非空；
      · 模板的必需角色槽必须出现在 ``cause_bindings`` 里（别名先归一）；
      · ``source`` 为 unknown/空 → 只能 ``truth_status=provisional``，
        且 ``player_knows_source`` 不得为 True；
      · ``truth_status=confirmed`` → 所有必需角色槽必须有非 unknown 的具体值；
      · ``status`` 在 STATUSES 内。
    """
    template = _text(cause_template)
    spec = TEMPLATES.get(template)
    if not spec:
        return {"ok": False, "reason": "invalid_template"}
    kind_text = _text(kind) or spec["kind"]
    if kind_text != spec["kind"]:
        return {"ok": False, "reason": "kind_template_mismatch"}
    obs = _text(observation)
    if not obs:
        return {"ok": False, "reason": "missing_observation"}

    bindings, bind_reason = _normalize_bindings(template, cause_bindings)
    if bind_reason:
        return {"ok": False, "reason": bind_reason}
    required = spec["required_roles"]
    for role in required:
        if role not in bindings:
            return {"ok": False, "reason": f"missing_required_role:{role}"}

    status_text = _text(status) or "active"
    if status_text not in STATUSES:
        return {"ok": False, "reason": "invalid_status"}

    truth = _text(truth_status) or "provisional"
    if truth not in TRUTH_STATUSES:
        return {"ok": False, "reason": "invalid_truth_status"}

    raw_source = _text(source)
    source_unknown = _is_unknown(raw_source)
    source_text = UNKNOWN if source_unknown else raw_source
    knows = bool(player_knows_source)
    if source_unknown:
        if truth != "provisional":
            return {"ok": False, "reason": "unknown_source_requires_provisional"}
        if knows:
            return {"ok": False, "reason": "unknown_source_cannot_be_known"}
    if truth == "confirmed":
        for role in required:
            if _is_unknown(bindings.get(role)):
                return {"ok": False,
                        "reason": f"unbound_required_role:{role}"}

    rnd = _int(round)
    if round_no is not None:
        rnd = _int(round_no)

    infos = _read_infos(state)
    new_id, next_seq = _next_info_id(state, infos, info_id)
    if not new_id:
        return {"ok": False, "reason": "duplicate_info_id"}

    record = {
        "info_id": new_id,
        "kind": kind_text,
        "observation": obs,
        "player_claim": _text(player_claim),
        "source": source_text,
        "cause_template": template,
        "cause_bindings": dict(bindings),
        "truth_status": truth,
        "player_knows_source": knows and not source_unknown,
        "evidence_quote": _text(evidence_quote),
        "round": rnd,
        "status": status_text,
    }
    infos[new_id] = record
    _ensure_type(state)
    state.set_data(STATE_TYPE, KEY_INFOS, infos, source=MODULE_NAME)
    state.set_data(STATE_TYPE, KEY_NEXT_SEQ, next_seq, source=MODULE_NAME)
    return {"ok": True, "record": dict(record), "info_id": new_id}


def get_info(state, info_id) -> dict:
    """只读按 info_id 取记录副本；没有 / 坏档 → {}。"""
    iid = _text(info_id)
    if not iid:
        return {}
    rec = _read_infos(state).get(iid)
    return dict(rec) if isinstance(rec, dict) else {}


def list_infos(state) -> list[dict]:
    """只读全部信息状态记录（插入序）；坏档跳过。"""
    return [dict(rec) for rec in _read_infos(state).values()]


def snapshot(state) -> dict:
    """只读 ``{info_id: record}`` 副本。"""
    return _read_infos(state)


def player_view(record_or_state, info_id=None) -> dict:
    """玩家侧视图：未揭示来源时只给 observation；永不吐 cause。

    · 传 record dict：直接按该记录生成视图；
    · 传 state + info_id：只读取出记录再生成视图；
    · ``player_knows_source=False`` 或 source=unknown → ``{"observation": ...}``；
    · 只有 ``player_knows_source=True`` 且 source 具体时附带 ``source``；
      ``cause_template`` / ``cause_bindings`` 永不出现在玩家视图。
    """
    if isinstance(record_or_state, dict) and (
            "observation" in record_or_state or "cause_template" in record_or_state):
        rec = record_or_state
    else:
        rec = get_info(record_or_state, info_id)
    if not isinstance(rec, dict) or not rec:
        return {}
    obs = _text(rec.get("observation"))
    view = {"observation": obs}
    src = _text(rec.get("source"))
    revealed = bool(rec.get("player_knows_source")) and src and not _is_unknown(src)
    if revealed:
        view["source"] = src
    return view


def _sentence_negated(sentence: str, cue: str) -> bool:
    """句内 cue 前有否定词（同一分句、≤8 字）→ 该句不算「明确出现」。"""
    for prefix in _NEGATION_PREFIXES:
        pattern = (re.escape(prefix) + r"[^，,。；;！？!?\n]{0,8}"
                   + re.escape(cue))
        if re.search(pattern, sentence):
            return True
    return False


def _cue_hit(sentence: str, cues: tuple[str, ...]) -> bool:
    return any(cue in sentence and not _sentence_negated(sentence, cue)
               for cue in cues)


def _unknown_bindings(template: str) -> dict:
    return {role: UNKNOWN for role in TEMPLATES[template]["required_roles"]}


def capture_from_narrative(state, text, *, round_no=0, player_input="") -> dict:
    """规则捕获叙事里明确的声音/传闻 → provisional 信息（不调 LLM）。

    · 仅识别明确声音词/传闻词；普通比喻、气味、无声音词句子不入库；
    · 否定句（没有声音 / 听不见…）不入库；
    · 每条捕获固定 ``source=unknown``、``truth_status=provisional``、
      ``player_knows_source=False``，所有必需角色槽显式 ``unknown``——
      不把叙事里的比喻/猜测写成具体因果；
    · 同一 (kind, observation) 已存在 active 记录 → 跳过；
    · 无捕获 → 不注册类型、不写任何状态；
    · 本轮最多捕获 ``MAX_CAPTURE_PER_ROUND`` 条。
    """
    body = str(text if text is not None else "")
    if not body.strip():
        return {"ok": True, "captured": [], "info_ids": [], "count": 0}

    existing = _read_infos(state)
    seen = {
        (_text(rec.get("kind")), _text(rec.get("observation")))
        for rec in existing.values()
        if _text(rec.get("status")) in ("", "active")
    }
    captured: list[dict] = []
    info_ids: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("//"):     # OOC 行不是世界内信息
            continue
        for match in _SENTENCE_RE.finditer(line):
            sentence = match.group(0).strip()
            if not sentence:
                continue
            if _cue_hit(sentence, _RUMOR_CUES):
                kind = "rumor"
                template = TEMPLATE_RUMOR
            elif _cue_hit(sentence, _SOUND_CUES):
                kind = "sound"
                template = TEMPLATE_SOUND
            else:
                continue
            observation = sentence[:MAX_OBSERVATION_CHARS].strip()
            if not observation:
                continue
            key = (kind, observation)
            if key in seen:
                continue
            seen.add(key)
            res = admit_info(
                state,
                kind=kind,
                observation=observation,
                source=UNKNOWN,
                cause_template=template,
                cause_bindings=_unknown_bindings(template),
                truth_status="provisional",
                player_knows_source=False,
                evidence_quote=observation,
                round=_int(round_no),
                status="active",
            )
            if res.get("ok"):
                captured.append(dict(res.get("record") or {}))
                info_ids.append(_text(res.get("info_id")))
            if len(captured) >= MAX_CAPTURE_PER_ROUND:
                break
        if len(captured) >= MAX_CAPTURE_PER_ROUND:
            break
    return {"ok": True, "captured": captured, "info_ids": info_ids,
            "count": len(captured)}
