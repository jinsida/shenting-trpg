# -*- coding: utf-8 -*-
"""实体 1 跳上下文（旧话原文保真 / 叙事人设 / 池卡人设 /
状态-人设分层）
=================================================================================


实体名匹配
------------------------
· 精确名 → 精确别名（整句）→ 最长子串（≥2 字）→ 符号表唯一显示名
  （``entity_symbols.resolve_ids``：translate_in → 占位符 → ID，追加、去重、
  最多 3）；符号表异常不影响旧路径；
· 单字名/别名只允许整句精确命中；单字子串启发式已废弃并删除，
  不再按引号/姓/动作前导上下文推断指代；
· 裸单字子串不命中，避免「树林 / 林子 / 林间」误伤（符号表只做唯一字面
  映射，长名优先，同名/跨类同名不猜）；
· 只读，不写状态。
宪法依据（实体匹配）：分工原则（程序只判字面是否命中，不猜指代）；
剃刀原理（不建别名表、不改提示词）；有序度（坏输入仍返回空，不抛异常）。

状态/人设分层
---------------------------
· ``assemble_entity_state``：只输出当前硬状态；位置用**世界坐标**
  （实体 data.placement.scene_id → 地点名），不用 ``npc_location.status``
  （那是 PC 认知/位置账本）当世界事实；无世界坐标时把 ``npc_location`` 的
  旧句原样保留但标注「（PC已知）」（标注 PC 认知，不冒充 KP 世界事实）；
  无卡也输出；
· ``assemble_entity_persona``：池卡内核（play_brief）+ KP 外壳 + 1 跳旧事/
  旧话；无卡不生成；
· 两块都只目标、都不含 secret.content；
· ``assemble_entity_context`` 保留为旧测试/旧调用兼容（仅绑定池卡目标 →
  人设 + 状态组合，无卡 → ""）；
· 优先级由 game_loop 注入层决定：硬状态 priority=1、人设 priority=6。

定位
----
玩家输入 → 匹配已登记实体（名字/别名，唯一、最多 3 个）→ 只读装配每个种子
实体的**直接** 1 跳上下文。 用户裁定：路径2废止，只用路径1
（池卡内核 + KP 外壳），路径1完全包含2：

  · 目标实体必须经 ``npc_pool.find_bound_card`` 找到绑定的池卡；
  · 有卡：``npc_pool.play_brief``（【NPC】/【底色】/【台词】/【边界】）作内核，
    叠加 KP 外壳（实体 name / role / appearance）、当前直接条目
    （entity_entry）、NPC 位置记录（npc_location）、直接关联内容
    （extraction.contents）、直接提及该实体的旧话（narrative_log 限 3 条）；
  · 无卡：不生成人设、不注入（原路径2的无卡条目聚合已删除）；
  · ``play_brief`` 本身不输出 ``secret.content``，本模块不另读卡正文；
  · 只目标实体；1 跳，不展开 2 跳。
渲染成一段**叙事人设**（不输出数据标签/字段名/条目类型）；由 game_loop 在
正常轮 fact_checker 后、P1 前注入 KP hidden/context（state 层）；独立只读
装配，不依赖 KP 调读通道。

本模块只做 **1 跳**：不展开条目/内容/旧话里引用的其他实体（2 跳不取），
不把其他 NPC 的核心/条目/位置/内容混进来。

宪法依据
--------
· 分工原则：命不命中、取哪几条是程序的客观字面规则；「这指谁、怎么用」
  仍归 AI。渲染只把已登记的客观记录连成自然语言，不新增事实、不判断
  相关性语义；冲突以当前状态为准。
· AI 判断权保留：只把已登记的客观记录原样摆出；无命中返回空，不猜。
· 盲 AI 原则：输出是给 KP 看的叙事人设，不含数据标签/字段名/检索字样。
· 有序度：空文本/坏档/无命中 → 空结果，不抛异常；实体/条目/内容/旧话
  都有上限，防一条记录吃穿 state 预算。
· 剃刀原理：只改「取直接 1 跳 → 文本」末端的渲染；不建索引、不建缓存、
  不调 LLM、不写状态、不改提示词/工具面。
· 开关法：开关在 game_loop（ENTITY_CONTEXT，缺省 1）；本模块纯只读，
  不调用即零影响。
"""
from __future__ import annotations

import re

# ---- 上限 ----
MAX_ENTITIES = 3                 # 玩家输入最多解析 3 个唯一实体
MAX_ENTRIES_PER_ENTITY = 5       # 每个实体最多 5 条直接条目
MAX_TOTAL_ENTRIES = 8            # 条目总数上限
MAX_CONTENTS_PER_ENTITY = 5      # 每个实体最多 5 条直接内容
MAX_TOTAL_CONTENTS = 8           # 内容总数上限
MAX_NARRATIVE = 3                # 直接提及旧话上限（约定：限 3 条）
MAX_ENTRY_CHARS = 400            # 单条条目/内容文本上限（原 200，旧话原文保真）
MAX_BRIEF_CHARS = 200            # 实体简述上限（原 120，旧话原文保真）
MAX_NARRATIVE_CHARS = 1000       # 旧话正文单条上限（原 180，旧话原文保真；仍留上限）

MENTION_MIN_SUBSTRING_CHARS = 2  # 子串命中下限：1 字名不参与子串

# 称呼两端常带的引号/括号/句读（与 entity_model.resolve_mention 同口径）
_TRIM_CHARS = ("「」『』“”\"'‘’《》〈〉()（）[]【】{}"
               ",，.。;；:：!！?？、…—-–")
_SPACE_RE = re.compile(r"\s+")


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _normalize_mention(text) -> str:
    """提及归一：去全部空白 + 剥两端引号/括号/句读（不做近义归并）。"""
    s = _text(text)
    if not s:
        return ""
    s = _SPACE_RE.sub("", s)
    return s.strip(_TRIM_CHARS).strip()


def _clip(text, limit: int) -> str:
    s = _text(text)
    if limit > 0 and len(s) > limit:
        return s[:limit - 1] + "…"
    return s


def _core_of(ent) -> dict:
    return _as_dict(_as_dict(_as_dict(ent).get("data")).get("core"))


def _entity_aliases(state, entity_id: str, core: dict | None = None) -> list[str]:
    """读实体别名：core.aliases + entity_entry 中 kind=alias 的条目。

    只读 state.get_data（不调用 entity_model.list_entries，避免其 ensure_types
    为只读调用登记扩展类型而改动状态快照）。去重保序、不含空。
    """
    out: list[str] = []
    core = core if isinstance(core, dict) else {}
    raw = core.get("aliases")
    if isinstance(raw, (list, tuple)):
        out.extend(_text(a) for a in raw)
    try:
        data = _as_dict(state.get_data("entity_entry", entity_id, {}) or {})
    except Exception:      # noqa: BLE001 - 只读防呆
        data = {}
    rows = data.get("entries")
    if isinstance(rows, (list, tuple)):
        for row in rows:
            if not isinstance(row, dict):
                continue
            if _text(row.get("kind")) == "alias":
                out.append(_text(row.get("content")))
    return [a for a in dict.fromkeys(out) if a]


def _entity_map(state) -> dict:
    """{entity_id: entity}（只读；坏档 → {}）。"""
    try:
        rows = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    out: dict = {}
    for ent in rows:
        if isinstance(ent, dict):
            eid = _text(ent.get("id"))
            if eid:
                out[eid] = ent
    return out


# ============================================================
# 实体解析（名字/别名，唯一、最多 3 个）
# ============================================================
def _mention_candidates(state) -> list[tuple[str, str, str, int]]:
    """[(归一称呼, entity_id, "name"|"alias", 登记序)]（只读）。"""
    try:
        entities = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[tuple[str, str, str, int]] = []
    for order, ent in enumerate(entities):
        if not isinstance(ent, dict):
            continue
        eid = _text(ent.get("id"))
        if not eid:
            continue
        core = _core_of(ent)
        seen: set[str] = set()
        name = _normalize_mention(core.get("name"))
        if name:
            out.append((name, eid, "name", order))
            seen.add(name)
        for alias in _entity_aliases(state, eid, core):
            text = _normalize_mention(alias)
            if text and text not in seen:
                out.append((text, eid, "alias", order))
                seen.add(text)
    return out


def _resolve_one(candidates: list[tuple[str, str, str, int]],
                 norm: str) -> dict | None:
    """与 entity_model.resolve_mention 同口径：精确名 → 精确别名 → 最长子串。

    单字名/别名只允许整句精确命中，不参与子串；多字子串逻辑不变。
    返回含 ``start``（归一文本坐标，供下一轮精确剥离）。
    """
    if not norm or not candidates:
        return None
    for cand, eid, kind, _order in candidates:
        if kind == "name" and cand == norm:
            return {"entity_id": eid, "matched": cand, "matched_by": "name",
                    "start": 0}
    for cand, eid, kind, _order in candidates:
        if kind == "alias" and cand == norm:
            return {"entity_id": eid, "matched": cand, "matched_by": "alias",
                    "start": 0}
    best = None
    for cand, eid, kind, order in candidates:
        if len(cand) < MENTION_MIN_SUBSTRING_CHARS:
            continue
        start = norm.find(cand)
        if start < 0:
            continue
        # 最长优先 → 先登记优先 → 名字优先于别名
        key = (len(cand), -order, -1 if kind == "name" else 0)
        if best is None or key > best[0]:
            best = (key, cand, eid, kind, start)
    if best is None:
        return None
    _key, cand, eid, kind, start = best
    return {"entity_id": eid, "matched": cand, "matched_by": kind,
            "start": start}


def resolve_player_entities(state, player_input) -> list[str]:
    """玩家输入 → 已登记实体 id 列表（按名字/别名匹配，唯一、最多 3 个）。

    · 循环取最长命中并剥掉命中字面，再解析下一个；同一实体只留一次；
    · 精确名 / 精确别名 / 多字子串命中；单字不参与子串；
    · 旧解析后追加符号表唯一显示名解析（``entity_symbols.resolve_ids``：
      translate_in → 占位符 → ID），去重、最多 3；符号表异常不影响旧路径；
    · 无命中 / 空输入 / 坏档 → []（不猜、不建实体）。
    · 只读：不写 state。
    """
    raw = _text(player_input)
    if not raw:
        return []
    norm = _SPACE_RE.sub("", raw)
    if not norm:
        return []
    try:
        candidates = _mention_candidates(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[str] = []
    remaining = norm
    guard = 0
    while remaining and len(out) < MAX_ENTITIES and guard < 32:
        guard += 1
        hit = _resolve_one(candidates, remaining)
        if not hit:
            break
        eid = _text(hit.get("entity_id"))
        if eid and eid not in out:
            out.append(eid)
        matched = _text(hit.get("matched"))
        if not matched or matched not in remaining:
            break
        start = hit.get("start")
        if (isinstance(start, int) and 0 <= start
                and remaining[start:start + len(matched)] == matched):
            # 按命中位置剥离（避免误删文本里更早出现的同名文本）。
            remaining = remaining[:start] + remaining[start + len(matched):]
        else:
            remaining = remaining.replace(matched, "", 1)

    # 符号表：现有精确/别名/多字解析后，追加唯一显示名 → 占位符 → ID。
    # 只处理旧路径未消耗的剩余文本，去重、最多 3；异常不影响旧路径结果。
    if remaining and len(out) < MAX_ENTITIES:
        try:
            from coc import entity_symbols as _symbols
            extra_ids = _symbols.resolve_ids(remaining, state)
        except Exception:      # noqa: BLE001 - 符号表异常不影响旧路径
            extra_ids = []
        if isinstance(extra_ids, (list, tuple)):
            for raw_id in extra_ids:
                eid = _text(raw_id)
                if eid and eid not in out:
                    out.append(eid)
                if len(out) >= MAX_ENTITIES:
                    break
    return out[:MAX_ENTITIES]


# ============================================================
# 1 跳上下文装配
# ============================================================
def _entry_is_active(row: dict) -> bool:
    """条目是否仍有效：未取代且 valid_to<=0（旧档缺字段 → 有效）。"""
    if _text(row.get("superseded_by")):
        return False
    try:
        valid_to = int(row.get("valid_to") or 0)
    except (TypeError, ValueError):
        valid_to = 0
    return valid_to <= 0


def _direct_entries(state, entity_id: str) -> list[dict]:
    """读该实体直接条目（active，去重，最近优先，上限内）。只读。"""
    try:
        data = _as_dict(state.get_data("entity_entry", entity_id, {}) or {})
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    rows = data.get("entries")
    if not isinstance(rows, (list, tuple)):
        return []
    active = [dict(r) for r in rows
              if isinstance(r, dict) and _entry_is_active(r)]
    active.sort(key=lambda r: _round_of(r), reverse=True)
    out: list[dict] = []
    seen: set = set()
    for row in active:
        content = _text(row.get("content"))
        if not content:
            continue
        key = (_text(row.get("entry_id")) or "", _text(row.get("kind")), content)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= MAX_ENTRIES_PER_ENTITY:
            break
    return out


def _round_of(row: dict) -> int:
    for field in ("round", "discovered_round", "last_updated_round"):
        try:
            n = int(row.get(field) or 0)
        except (TypeError, ValueError):
            n = 0
        if n:
            return n
    return 0


def _npc_location(state, entity_id: str) -> dict:
    """该实体的 NPC 位置记录（无 → {}）。只读。"""
    try:
        locs = _as_dict(state.get_data("npc_location", "locations", {}) or {})
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    rec = locs.get(entity_id)
    if isinstance(rec, dict):
        return rec
    for row in locs.values():
        if isinstance(row, dict) and _text(row.get("npc_id")) == entity_id:
            return row
    return {}


def _direct_contents(state, entity_id: str, names: list[str]) -> list[dict]:
    """该实体直接关联的内容档案（entity_id 或 entity_name 命中）。只读。"""
    try:
        contents = _as_dict(state.get_data("extraction", "contents", {}) or {})
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    norm_names = {_normalize_mention(n) for n in names
                  if _normalize_mention(n)}
    hits: list[dict] = []
    for key, row in contents.items():
        if not isinstance(row, dict):
            continue
        cid = _text(row.get("entity_id"))
        cname = _text(row.get("entity_name"))
        direct = (cid == entity_id) or (
            not cid and _normalize_mention(cname) in norm_names)
        if not direct:
            continue
        content_data = _text(row.get("content_data"))
        if not content_data:
            continue
        row = dict(row)
        row.setdefault("content_id", _text(key))
        hits.append(row)
    hits.sort(key=lambda r: _round_of(r), reverse=True)
    out: list[dict] = []
    seen: set = set()
    for row in hits:
        key = (_text(row.get("content_id")),
               _text(row.get("content_type")),
               _text(row.get("content_data")))
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= MAX_CONTENTS_PER_ENTITY:
            break
    return out


def _matching_narrative(state, names: list[str]) -> list[dict]:
    """直接提及该实体的旧话（narrative_log 全量中匹配；坏档 → []）。只读。"""
    try:
        from coc import narrative_log as _nl
        records = _nl.list_records(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    raw_names = [n for n in names if n]
    norm_names = {_normalize_mention(n) for n in raw_names
                  if _normalize_mention(n)}
    short_names = [n for n in raw_names if len(n) >= 2]
    out: list[dict] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        body = _text(rec.get("body"))
        ents = rec.get("entities")
        mentioned = False
        if isinstance(ents, (list, tuple)):
            for e in ents:
                if _normalize_mention(e) in norm_names:
                    mentioned = True
                    break
        if not mentioned:
            for name in short_names:
                if name in body:
                    mentioned = True
                    break
        if mentioned and body:
            out.append(rec)
    return out


_STATUS_PHRASES = {
    "present": "在场",
    "nearby": "就在附近",
    "unknown": "下落不明",
}


def _sentence(text) -> str:
    """把一条已登记内容原样收成一句（只补句末标点，不改写内容）。"""
    s = _text(text)
    if not s:
        return ""
    if s[-1] in "。！？!?…；;":
        return s
    return s + "。"


def _opening(name: str, role: str, appearance: str, aliases: list[str]) -> str:
    """人设开头的 KP 外壳：名字 + 身份 + 外貌 + 别名（只拼接已登记值）。"""
    parts = [name]
    for value in (role, appearance):
        if value and value != parts[-1]:
            parts.append(value)
    if aliases:
        parts.append("也叫" + "、".join(aliases))
    return "，".join(parts) + "。"


def _pool_brief(state, entity_id: str) -> str:
    """目标实体绑定的池卡 → play_brief 内核文本；无卡/坏档 → ""。

    必须经 ``npc_pool.find_bound_card`` 确认有卡；无卡不生成任何内容
    （路径2无卡条目聚合已废止）。只取 play_brief（不含 secret.content）。
    只读、容错：读失败按无卡处理，不写状态、不抛异常。
    """
    try:
        from coc import npc_pool as _pool
        card = _pool.find_bound_card(state, entity_id)
        if not card:
            return ""
        return _text(_pool.play_brief(state, entity_id))
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""


def _place_names(state, emap: dict) -> dict[str, str]:
    """地点 id→名索引（只读；place 实体 core.name + 地点行补空）。

    与 engine.neighborhood._place_index 同口径：place 实体优先，缺名由
    scene_graph.graph.places / place_tree.places 行补；坏档/缺字段按空。
    只读，不写回、不新增字段。
    """
    names: dict[str, str] = {}
    for eid, ent in emap.items():
        if _text(ent.get("type")) != "place":
            continue
        name = _text(_core_of(ent).get("name"))
        if eid and name:
            names[eid] = name
    for type_name, key in (("scene_graph", "graph"), ("place_tree", "places")):
        try:
            raw = _as_dict(state.get_data(type_name, key, {}) or {})
        except Exception:      # noqa: BLE001 - 只读防呆
            continue
        rows = _as_dict(raw.get("places")) if type_name == "scene_graph" else raw
        for pid, row in rows.items():
            pid = _text(pid)
            if not pid or not isinstance(row, dict) or names.get(pid):
                continue
            name = _text(row.get("name"))
            if name:
                names[pid] = name
    return names


def _world_place(ent: dict, place_names: dict[str, str]) -> str:
    """实体世界位置：placement.scene_id → 地点名（只读既有坐标，不猜）。

    坐标可以是 place id（查索引换名）或已经是地名（原样返回）；无坐标 → ""。
    """
    placement = _as_dict(_as_dict(_as_dict(ent).get("data")).get("placement"))
    scene_id = _text(placement.get("scene_id"))
    if not scene_id:
        return ""
    return place_names.get(scene_id) or scene_id


def _location_sentence(name: str, loc: dict) -> str:
    """PC 认知位置句（仅无世界坐标时回退；由调用方标注「PC已知」）。"""
    status = _text(loc.get("status"))
    place = _text(loc.get("last_known_place"))
    if not status and not place:
        return ""
    phrase = _STATUS_PHRASES.get(status, status) if status else ""
    if not phrase:
        phrase = _STATUS_PHRASES["unknown"]
    if place:
        if phrase == _STATUS_PHRASES["unknown"] and place in ("去向不明", "下落不明"):
            return f"{name}现在{phrase}，{place}。"
        return f"{name}现在{phrase}，最后已知地点是{place}。"
    return f"{name}现在{phrase}。"


def _dedupe_ids(entity_ids) -> list[str]:
    """目标实体 id：去空、去重保序、最多 MAX_ENTITIES 个。"""
    ids: list[str] = []
    for raw in entity_ids or []:
        eid = _text(raw)
        if eid and eid not in ids:
            ids.append(eid)
        if len(ids) >= MAX_ENTITIES:
            break
    return ids


def _lookup_entity(state, emap: dict, eid: str):
    """读取目标实体（emap 优先，缺失回退 get_entity；坏档 → None）。只读。"""
    ent = emap.get(eid)
    if ent is None:
        try:
            ent = state.get_entity(eid)
        except Exception:      # noqa: BLE001 - 只读防呆
            ent = None
    return ent if isinstance(ent, dict) else None


def assemble_entity_state(state, entity_ids) -> str:
    """装配目标实体的当前硬状态 → 自然语言（无内容 → ""）。只读、不写状态。


    只输出当前硬状态：name / 世界位置（实体 ``data.placement.scene_id`` →
    地点名）；不用 ``npc_location`` 的 status=unknown/nearby 当世界事实。
    · 有世界坐标：`{name}在{地点名}。`（KP 世界视角，忽略 PC 位置账本状态）；
    · 无世界坐标：沿用 ``npc_location`` 旧句但标注「（PC已知）」，表明这是
      PC 认知而非世界事实；两者都无 → 只写 name；
    · 无绑定池卡也输出状态（硬事实不依赖人设卡）；
    · 不输出人设 / 池卡内核 / 条目 / 内容 / 旧话；不含 secret.content；
    · 只目标实体；无目标 / 坏 id → 空文本；
    · 坏档 / 缺字段容错，不抛异常。
    """
    ids = _dedupe_ids(entity_ids)
    if not ids:
        return ""
    emap = _entity_map(state)
    place_names = _place_names(state, emap)
    lines: list[str] = []
    for eid in ids:
        ent = _lookup_entity(state, emap, eid)
        if ent is None:
            continue
        core = _core_of(ent)
        display = _text(core.get("name")) or eid
        place = _world_place(ent, place_names)
        if place:
            sentence = f"{display}在{place}。"
        else:
            loc = _npc_location(state, eid)
            sentence = _location_sentence(display, loc) if loc else ""
            if sentence:
                sentence = (sentence[:-1] + "（PC已知）。"
                            if sentence.endswith("。")
                            else sentence + "（PC已知）")
            else:
                sentence = f"{display}。"
        lines.append(sentence)
    return "\n".join(lines)


def assemble_entity_persona(state, entity_ids) -> str:
    """装配目标实体的池卡人设 → 叙事文本（无内容 → ""）。只读、不写状态。


    对每个（去重后的）种子实体只取直接 1 跳：
      · 必须先经 ``npc_pool.find_bound_card`` 确认有绑定池卡；无卡 → 跳过
        （不生成人设、不注入；原路径2无卡条目聚合已删除）；
      · 内核：``npc_pool.play_brief``（【NPC】/【底色】/【台词】/【边界】）；
      · KP 外壳：core.name / core.role（无则兼容 core.brief）/ core.appearance
        / aliases；
      · 实体直接条目：entity_entry（active，去重，总数上限 8）；
      · 直接内容：extraction.contents 中 entity_id（或 entity_name）命中者；
      · 直接旧话：narrative_log 中直接提及该实体者（去重后总体限 3 条）。
    位置/当前状态不在此函数（由 ``assemble_entity_state`` 单独输出）。
    渲染为自然语言：不输出 [event]/[identity]/[location] 等标签、条目
    kind、字段名、轮次或数据块符号；只写目标实体；所有事实均来自已登记
    记录 / 绑定池卡的 play_brief，不新增事实；secret.content 不进人设；
    条目已按 active/最近优先过滤。不展开 2 跳。
    """
    ids = _dedupe_ids(entity_ids)
    if not ids:
        return ""

    emap = _entity_map(state)
    blocks: list[str] = []
    entry_total = 0
    content_total = 0
    narrative_rows: list[tuple[int, str, str]] = []   # (round, entity_name, body)
    narrative_seen: set = set()

    for eid in ids:
        ent = _lookup_entity(state, emap, eid)
        if ent is None:
            continue
        # 路径1：无绑定池卡 → 不生成人设、不注入（不再聚合无卡条目）。
        inner_brief = _pool_brief(state, eid)
        if not inner_brief:
            continue
        core = _core_of(ent)
        name = _text(core.get("name"))
        display = name or eid
        role = _clip(_text(core.get("role")) or _text(core.get("brief")),
                     MAX_BRIEF_CHARS)
        appearance = _clip(core.get("appearance"), MAX_BRIEF_CHARS)
        aliases = _entity_aliases(state, eid, core)
        names = [name] + aliases if name else list(aliases)

        # 实体直接条目（全局上限 8；最近优先取数，叙事按轮次由旧到新）
        entry_texts: list[str] = []
        rows = _direct_entries(state, eid)
        for row in rows:
            if entry_total >= MAX_TOTAL_ENTRIES:
                break
            content = _clip(row.get("content"), MAX_ENTRY_CHARS)
            if not content:
                continue
            # 条目内容只是重述实体名（identity 登记）→ 开头已写入同一事实，
            # 不重复播报，也不计占用条目上限（不新增、不丢其它条目）。
            if _normalize_mention(content) == _normalize_mention(display):
                continue
            entry_texts.append(_sentence(content))
            entry_total += 1

        # 直接关联内容（全局上限 8；最近优先取数，叙事按轮次由旧到新）
        content_texts: list[str] = []
        contents = _direct_contents(state, eid, names)
        for row in contents:
            if content_total >= MAX_TOTAL_CONTENTS:
                break
            cdata = _clip(row.get("content_data"), MAX_ENTRY_CHARS)
            if not cdata:
                continue
            content_texts.append(_sentence(cdata))
            content_total += 1

        # 直接旧话（narrative_log；全局限 3 条）
        for rec in _matching_narrative(state, names):
            try:
                rnd = int(rec.get("round") or 0)
            except (TypeError, ValueError):
                rnd = 0
            key = rnd if rnd else id(rec)
            if key in narrative_seen:
                continue
            body = _clip(rec.get("body"), MAX_NARRATIVE_CHARS)
            if not body:
                continue
            narrative_seen.add(key)
            narrative_rows.append((rnd, display, body))

        texts = list(reversed(entry_texts)) + list(reversed(content_texts))
        lines = [_opening(display, role, appearance, aliases), inner_brief]
        if texts:
            lines.append("".join(texts))
        blocks.append("\n".join(lines))

    # 旧话：按轮次升序取最近 3 条（跨实体合并去重后上限 3）；作为独立叙事段
    narrative_rows.sort(key=lambda x: x[0])
    narrative_rows = narrative_rows[-MAX_NARRATIVE:]
    for _rnd, _who, body in narrative_rows:
        if body:
            blocks.append(body)

    if not blocks:
        return ""
    return "\n\n".join(blocks)


def assemble_entity_context(state, entity_ids) -> str:
    """兼容旧测试/旧调用：人设 + 当前状态组合（仅绑定池卡的目标，无卡 → ""）。

 新调用方应分别使用
    ``assemble_entity_state``（硬状态）与 ``assemble_entity_persona``（人设）。
    本函数保留原「无卡不生成」语义：只对有绑定池卡的目标输出组合文本
    （人设段落 + 当前状态句），供既有测试与旧调用逐项兼容。
    """
    ids = _dedupe_ids(entity_ids)
    if not ids:
        return ""
    carded = [eid for eid in ids if _pool_brief(state, eid)]
    if not carded:
        return ""
    parts = [
        assemble_entity_persona(state, carded),
        assemble_entity_state(state, carded),
    ]
    return "\n\n".join(p for p in parts if p)
