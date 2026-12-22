# -*- coding: utf-8 -*-
"""mention grounding v0

定位
----
玩家输入 → mention_log → 当前场景 → 候选集合。

· 对 mention_log 每一条目做两道过滤：
  1. 条目的 ``normalized`` 出现在玩家输入中（casefold 匹配，span 落回原输入坐标）；
  2. 条目的 ``scene`` 等于当前场景（``entity_scan.get_active_scene``；无场景为 ""）。
· 候选 = 已登记实体中名字/别名键与 ``normalized`` 精确相等的实体 id：
  · 名字硬于别名（有名字命中就不再走别名，与 entity_intake.match_mention 同口径）；
  · 当前场景非空时，只保留「无场景坐标」或「坐标 scene_id = 当前场景」的实体
    （与 entity_whitelist 的场景过滤同口径：未定位的旧档不隐藏，别的场景不混入）。
· 状态：候选 1 → resolved；>1 → ambiguous；0 → resolvable_missing（该 mention 可补：
  类别可映射实体类型、有名、有场景、有 quote）；0 且不可补 → unresolved。
· 每行返回 ``mention_id``（mention_log 条目在列表中的下标；与
  mention_backfill.materialize_mention 的 int 定位同口径）——供主链按 id 补正。

宪法依据
--------
· 分工原则（程序管客观是否，AI 管叙事应该）：本模块只做字符串/场景/登记表的
  客观匹配，返回候选集合，不判断「玩家说的就是哪个对象」。
· AI 判断权保留：不给唯一候选时也不替 AI 挑（ambiguous / unresolved 照实返回）；
  不预判、不接管、不兜底。resolvable_missing 只标「缺实体且具备补正前提」，
  补不补由调用方开关决定，本模块仍不写状态。
· 剃刀原理：复用 mention_log / normalize_mention / known_entities / 当前场景
  四个既有只读面，类别可映射判定直接复用 mention_backfill.KIND_TO_ETYPE，
  不建索引表、不新增状态类型、不加开关。
· 有序度：空输入 / 坏档 / 读失败 → 返回 [] 或跳过该条，不抛异常、不阻断。
· 开关法：纯只读函数，不注册工具、不注入上下文、不挂钩子；不调用即零影响。
· 本模块**不建实体、不写状态**（不 materialize；是否接主链由 engine 侧开关控）。
"""
from __future__ import annotations

from coc import entity_model, entity_scan, mention_backfill  # noqa: E402  （只读：坐标 / mention_log / 名册 / 类别映射）

STATUS_RESOLVED = "resolved"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_RESOLVABLE_MISSING = "resolvable_missing"
STATUS_UNRESOLVED = "unresolved"

__all__ = [
    "ground_mentions",
    "STATUS_RESOLVED",
    "STATUS_AMBIGUOUS",
    "STATUS_RESOLVABLE_MISSING",
    "STATUS_UNRESOLVED",
]


def _current_scene(state) -> str:
    """当前场景实体 id；无记录/坏档 → ""（只读，不抛）。"""
    try:
        active = entity_scan.get_active_scene(state) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    if not isinstance(active, dict):
        return ""
    return str(active.get("entity_id") or "").strip()


def _fold_with_index(text: str) -> tuple[str, list[int]]:
    """逐字符 casefold，并记下每个折叠后字符对应的原字符下标。"""
    parts: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        folded = ch.casefold()
        parts.append(folded)
        index.extend([i] * len(folded))
    return "".join(parts), index


def _find_span(text: str, needle: str) -> list[int] | None:
    """needle（已 casefold）在 text 中首次出现的原输入 ``[start, end)``；没有 → None。

    用逐字符折叠下标映射，保证 span 切的是原始 player_input，不是折叠文本。
    """
    if not text or not needle:
        return None
    folded, index = _fold_with_index(text)
    at = folded.find(needle)
    if at < 0:
        return None
    end = at + len(needle) - 1
    # needle 非空且命中 → index 对应位置必存在
    return [index[at], index[end] + 1]


def _in_current_scene(state, entity_id: str, scene: str) -> bool:
    """当前场景过滤：无场景 / 无坐标 / scene_id 相同 → True（照保留）；别场 → False。"""
    if not scene:
        return True
    try:
        placement = entity_model.get_placement(state, entity_id) or {}
    except Exception:      # noqa: BLE001 - 读失败按未定位处理（不隐藏）
        return True
    sid = str(placement.get("scene_id") or "")
    return not sid or sid == scene


def _candidate_index(state, scene: str) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """已登记实体 → (按名索引, 按别名索引)，键 = name_key；只读、去重、保登记序。"""
    by_name: dict[str, list[str]] = {}
    by_alias: dict[str, list[str]] = {}
    try:
        known = entity_scan.known_entities(state) or []
    except Exception:      # noqa: BLE001 - 只读防呆：读不到名册就无候选
        return by_name, by_alias
    for ent in known:
        if not isinstance(ent, dict):
            continue
        eid = str(ent.get("id") or "").strip()
        if not eid:
            continue
        if not _in_current_scene(state, eid, scene):
            continue
        name_key = entity_scan.name_key(ent.get("name"))
        if name_key and eid not in by_name.setdefault(name_key, []):
            by_name[name_key].append(eid)
        for alias in ent.get("aliases") or []:
            alias_key = entity_scan.name_key(alias)
            if alias_key and eid not in by_alias.setdefault(alias_key, []):
                by_alias[alias_key].append(eid)
    return by_name, by_alias


def _entry_resolvable(entry: dict) -> bool:
    """该 mention 条目是否具备补正前提（类别可映射、有名、有场景、有 quote）。

    只做客观字段检查，不读/不写状态；判定口径与 mention_backfill.materialize_mention
    的准入前置一致（类别映射复用 mention_backfill.KIND_TO_ETYPE），最终能否落地
    仍由 materialize 按场景/实体冲突等事实裁决。
    """
    kind = str(entry.get("kind") or "").strip().lower()
    if kind not in mention_backfill.KIND_TO_ETYPE:
        return False
    name = (str(entry.get("name") or "").strip()
            or str(entry.get("normalized") or "").strip())
    if not name:
        return False
    if not str(entry.get("scene") or "").strip():
        return False
    if not str(entry.get("quote") or "").strip():
        return False
    return True


def _status_for(count: int, entry: dict | None = None) -> str:
    if count == 1:
        return STATUS_RESOLVED
    if count > 1:
        return STATUS_AMBIGUOUS
    if isinstance(entry, dict) and _entry_resolvable(entry):
        return STATUS_RESOLVABLE_MISSING
    return STATUS_UNRESOLVED


def ground_mentions(state, player_input) -> list[dict]:
    """玩家输入 → mention_log → 当前场景 → 候选（只读 grounding v0）。

    参数
    ----
    state        : 只读访问的 StateStore（本函数不写状态、不建实体）。
    player_input : 玩家原文；空/非字符串按空处理。

    返回
    ----
    ``list[dict]``，每个命中 mention_log 条目一项，字段固定：
      · ``mention_id`` —— mention_log 条目下标（与 materialize_mention 的 int
                        定位同口径；供主链按 id 补正）；
      · ``span``       —— 该 mention 的 normalized 在玩家输入中首次出现的
                         ``[start, end)``（原输入坐标；casefold 匹配仍落回原下标）；
      · ``name``       —— mention_log 条目的原称呼；
      · ``normalized`` —— mention_log 条目的规范化键；
      · ``candidates`` —— 候选实体 id 列表（名字优先于别名；注册序；场景过滤）；
      · ``status``     —— resolved(1) / ambiguous(>1) /
                         resolvable_missing(0 且可补) / unresolved(0 且不可补)。

    只返回命中「normalized 在输入中 + scene = 当前场景」的条目；
    不过滤/不改 mention_log 的 status（只读）。
    """
    text = str(player_input or "")
    if not text.strip():
        return []
    try:
        log = entity_scan.get_mention_log(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        log = []
    if not log:
        return []

    scene = _current_scene(state)
    by_name, by_alias = _candidate_index(state, scene)
    out: list[dict] = []
    for mention_id, entry in enumerate(log):
        if not isinstance(entry, dict):
            continue
        normalized = str(entry.get("normalized") or "").strip()
        if not normalized:
            continue
        if str(entry.get("scene") or "") != scene:
            continue
        span = _find_span(text, normalized.casefold())
        if span is None:
            continue
        key = normalized.casefold()
        # 名字硬于别名：有同名实体就不再按别名扩候选（同 entity_intake 口径）
        candidates = list(by_name.get(key) or by_alias.get(key) or [])
        out.append({
            "mention_id": mention_id,
            "span": span,
            "name": str(entry.get("name") or ""),
            "normalized": normalized,
            "candidates": candidates,
            "status": _status_for(len(candidates), entry),
        })
    return out
