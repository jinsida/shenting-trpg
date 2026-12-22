# -*- coding: utf-8 -*-
"""物品身份一期：称呼 → 物品实体（canonical name）

范围
----
目标：同一物品的首次描述、后续定指/通名，都解析到同一实体；两条写路径
（`gen__acquire_item` / `trunk__add_possession`）写前先过本解析口。
一期只做 canonical name；物品栏只存
entity_id，本模块的 PC 物品栏读面一律经 `coc.inventory.names` 投影成名字。
旧 possession 行的处理见 `entity_model`。

显著集合
--------------------------
= **裁剪前 HIS 里出现过的物品实体**
  + PC 物品栏
  + 当前场景物品
  + 在场 NPC 物品
  + 当前事实块。

轮数**只用于“最近提及”排序，不是可见性上限**——不读“最近 5 轮”。

“裁剪前 HIS”取数面（按优先级）
------------------------------
1. 调用方显式传入的 `history`（list[dict]/list[tuple]/str，便于引擎侧以后接线）；
2. `state.typed_data.narrative_log`（`coc.narrative_log.list_records`，append-only，
   每轮助手正文，保留到当前轮之前——这是本引擎现成的“裁剪前 HIS 等价面”）；
3. `state` 事件日志（append-only，全轮次；实体登记/物品获取等事件带轮次）。

三面都拿不到 → 返回 `None` 并在 `history_status()` 里报缺口
（`available=False` / `source="none"` / `gap` 文案）。**绝不退回最近 5 轮。**

解析顺序
----------------------
1. 精确名（物品实体 canonical name；PC 卡面物品名）；
2. 精确别名（`core.aliases` + `entity_entry` kind=alias 条目；kind=detail
 条目同作称呼候选，归父 item）；
3. 显著集合内的中心词匹配：取物品名/别名的最后 2–3 字（“钥匙”“小刀”“账页”），
   输入名含该中心词 → 候选；多候选按最近提及排序，**唯一最近才命中**；
   同轮/同句多候选 → `ambiguous`；
4. 无命中 → `None`。

约束
----
· 通名（钥匙/刀/信）**不做全局子串**：中心词匹配只在显著集合内做；
· 多个候选不合并；
· 只读，不写 state：本文件不调 `create_entity` / `update_entity` / `set_data` /
  `add_entry`；别名/条目用 `state.get_data` 只读面，避免 `entity_model.list_aliases`
  在类型未注册时顺带 `ensure_types` 的注册写入。

宪法依据
--------------------------------------------------
· 分工原则：程序管客观是否——“哪个已登记名字/别名/中心词命中了哪个物品实体、
  哪轮提过”是字面事实；这个词在剧情里指哪件物品仍是 AI 的判断，程序只在
  AI 给出的称呼上做确定性匹配，无命中/多候选一律不猜。
· AI 判断权保留：同轮/同句多候选 → ambiguous，不替 AI 选；无显著候选 → None。
· 盲 AI 原则：本模块不注册工具、不注入上下文、不向 AI 输出系统词。
· 有序度：空文本/坏档/读失败 → None 或 gap，不抛异常、不阻断本轮。
· 剃刀原理：只加一个只读解析口 + 两条写路径各数行；不建索引表、不改提示词、
  不改 entity_scan / scene.active / registry，不新建实体。
· 开关法：`ITEM_IDENTITY_ENABLED=0` 时两条写路径逐字回到改动前（本地 env 开关，
  不改 config）。
"""
from __future__ import annotations

import os
import re
from typing import Any

from coc import entity_model  # noqa: E402  （坐标只读面：get_placement）
from coc import entity_scan  # noqa: E402  （当前场景指针只读面）
from coc import narrative_log  # noqa: E402  （裁剪前 HIS 等价面：只读日志）
from coc import inventory as _inventory  # noqa: E402  （栏里是 ID，读面取名字）

MODULE_NAME = "item_identity"
ENV_FLAG = "ITEM_IDENTITY_ENABLED"

HEAD_TAIL_MIN = 2                 # 中心词最短 2 字
HEAD_TAIL_MAX = 3                 # 中心词最长 3 字
MIN_HISTORY_NAME_CHARS = 2        # 历史字面扫描下限（1 字名只走精确匹配）
MAX_HISTORY_EVENTS = 10 ** 9        # 事件日志全量读（不设轮数上限；仅防极端坏档）
MAX_NPC_ITEM_CHARS = 10           # NPC possession 条目当物品名的长度帽
MAX_AMBIGUOUS_CANDIDATES = 8     # ambiguous 返回的候选展示上限

# 两端常带引号/括号/句读（只剥两端，不改写内部）
_TRIM_CHARS = (" \t\r\n「」『』“”\"'‘’《》〈〉()（）[]【】{}"
               ",，.。;；:：!！?？、…—-–")
_SPACE_RE = re.compile(r"\s+", re.UNICODE)
# NPC possession 条目常带量词前缀（“一把铜钥匙”）；只在长度帽内做确定性剥离
_MEASURE_PREFIX_RE = re.compile(
    r"^[一二三四五六七八九十几两半][把个条家盏座栋间只名张封件块枚颗株匹头支根串副]")
# 明显是叙述句而非物品名的 possession 条目（“他有一把钥匙”）——不猜，跳过
_NPC_ITEM_STOP_CHARS = ("有", "拿", "持", "藏", "放", "递", "给", "握", "带", "留")


# ============================================================
# 开关 / 小工具
# ============================================================
def enabled() -> bool:
    """开关：`ITEM_IDENTITY_ENABLED=0` → False（其余/缺省 → True）。

    本地 env 开关（与 engine/tool_gateway 的 TOOL_SPEC_ENABLED 同姿势），
    不改 `config.py`；关态两条写路径逐字回到关闭前行为。
    """
    return os.environ.get(ENV_FLAG, "1").strip() != "0"


def _text(value, limit: int = 0) -> str:
    s = str(value if value is not None else "").strip()
    return s[:limit] if limit and limit > 0 else s


def _norm(text) -> str:
    """称呼/正文归一：去全部空白 + 剥两端引号/括号/句读。

    只做“同一个称呼的书写差异”归一，不做近义归并（近义/别名指认是 AI 的职责）。
    """
    s = _SPACE_RE.sub("", str(text if text is not None else ""))
    return s.strip(_TRIM_CHARS).strip()


def _dedup(values) -> list[str]:
    return [v for v in dict.fromkeys(_text(x) for x in (values or [])) if v]


def _as_round(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if n > 0 else 0


# ============================================================
# 只读状态面（不触发 ensure_types / 不写 state）
# ============================================================
def _alias_values(state, entity_id: str, ent: dict | None = None) -> list[str]:
    """只读称呼候选：core.aliases + entity_entry kind=alias/detail 条目。

 detail是父 item 实体下的称呼候选——不改
    实体结构、不新建实体，只把它们的 content 读进候选名池，让
    ``resolve_item_mention("断口")`` 精确落到所属整件 item。原有 name/alias
    顺序与 ambiguous 语义不变（detail 与 alias 同属非规范名候选池，不抢
    canonical name 的精确名优先级；多候选仍走 ambiguous 不猜）。
    分工原则：条目 kind/content 是既有客观记录，命中与否是字面是否，程序
    只读不判语义；AI 判断权保留：多候选不替 AI 选；剃刀：复用既有候选池，
    不新增字段/索引/写口；开关法：无新开关，无 detail 条目时行为逐字不变。

    刻意不用 `entity_model.list_aliases`（它经 `list_entries` 会 `ensure_types`，
    在类型未注册的裸 StateStore 上是一次注册写入）。这里只经 `get_data` 读。
    """
    out: list[str] = []
    try:
        if ent is None:
            ent = state.get_entity(entity_id)
        core = ((ent or {}).get("data") or {}).get("core") or {}
        raw = core.get("aliases")
        if isinstance(raw, (list, tuple)):
            out.extend(_text(a) for a in raw)
        data = state.get_data("entity_entry", entity_id, {}) or {}
        for row in data.get("entries") or []:
            if isinstance(row, dict) and row.get("kind") in ("alias", "detail"):
                out.append(_text(row.get("content")))
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    return _dedup(out)


def _pc(state) -> dict | None:
    try:
        for ent in state.list_entities(only_world=False) or []:
            if isinstance(ent, dict) and ent.get("type") == "pc":
                return ent
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    return None


def _item_entities(state) -> list[dict]:
    """全部物品实体（含 scene_only）：`[{entity_id, canonical_name, aliases, created_round}]`。"""
    out: list[dict] = []
    try:
        entities = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return out
    for ent in entities:
        if not isinstance(ent, dict) or ent.get("type") != "item":
            continue
        eid = _text(ent.get("id"))
        if not eid:
            continue
        core = ((ent.get("data") or {}).get("core") or {})
        name = _text(core.get("name"))
        out.append({
            "entity_id": eid,
            "canonical_name": name,
            "aliases": _alias_values(state, eid, ent),
            "created_round": _as_round(ent.get("created_round")),
        })
    return out


def _exact_ids(items: list[dict], wanted: str, *, kind: str) -> set[str]:
    """在物品实体里按精确名/精确别名找 entity_id 集合。"""
    norm = _norm(wanted)
    if not norm:
        return set()
    hit: set[str] = set()
    for it in items or []:
        if kind == "name" and _norm(it.get("canonical_name")) == norm:
            hit.add(it["entity_id"])
        elif kind == "alias" and norm in {_norm(a) for a in it.get("aliases") or []}:
            hit.add(it["entity_id"])
    return hit


def _current_scene_id(state) -> str:
    """当前场景指针；无指针时用事实块地点名做只读兜底。"""
    try:
        sid = _text(entity_scan.get_active_scene(state).get("entity_id"))
    except Exception:      # noqa: BLE001 - 只读防呆
        sid = ""
    if sid:
        return sid
    try:
        place = _text((state.get_data("clock", "now", {}) or {}).get("place"))
        if place:
            for ent in state.list_entities(only_world=False) or []:
                if isinstance(ent, dict) and ent.get("type") == "place":
                    if _text(((ent.get("data") or {}).get("core") or {}).get("name")) == place:
                        return _text(ent.get("id"))
    except Exception:      # noqa: BLE001 - 只读防呆
        pass
    return ""


def _present_npcs(state, scene_id: str = "") -> list[dict]:
    """在场 NPC：npc_location 缺省 present + 当前场景坐标内的 NPC（只读）。"""
    out: list[dict] = []
    try:
        locs = state.get_data("npc_location", "locations", {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        locs = {}
    try:
        entities = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return out
    for ent in entities:
        if not isinstance(ent, dict) or ent.get("type") != "npc" or ent.get("scene_only"):
            continue
        eid = _text(ent.get("id"))
        if not eid:
            continue
        rec = locs.get(eid) or {}
        status = rec.get("status") if rec.get("status") in ("present", "nearby", "unknown") else "present"
        placed = ""
        try:
            placed = _text(entity_model.get_placement(state, eid).get("scene_id"))
        except Exception:      # noqa: BLE001 - 只读防呆
            placed = ""
        if status == "present" or (scene_id and placed == scene_id):
            out.append(ent)
    return out


def _npc_item_names(state, npc_id: str, ent: dict | None = None) -> list[str]:
    """NPC 物品名：`core.possessions` + 短 possession 条目（只读，不猜长句）。"""
    out: list[str] = []
    try:
        if ent is None:
            ent = state.get_entity(npc_id)
        core = ((ent or {}).get("data") or {}).get("core") or {}
        raw = core.get("possessions")
        if isinstance(raw, (list, tuple)):
            out.extend(_text(x) for x in raw)
        data = state.get_data("entity_entry", npc_id, {}) or {}
        for row in data.get("entries") or []:
            if not isinstance(row, dict) or row.get("kind") != "possession":
                continue
            content = _text(row.get("content"))
            if not content or len(content) > MAX_NPC_ITEM_CHARS:
                continue
            if any(ch in content for ch in _NPC_ITEM_STOP_CHARS):
                continue
            content = _MEASURE_PREFIX_RE.sub("", content)
            if content:
                out.append(content)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    return _dedup(out)


def _fact_sheet_item_names(state) -> list[str]:
    """当前事实块的随身/物品行（只读；事实块是 PC 物品栏的注入面）。"""
    try:
        from engine.narrative.fact_sheet import build_fact_sheet  # 局部 import：避免循环
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    try:
        text = build_fact_sheet(state) or ""
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    for line in str(text).splitlines():
        for prefix in ("物品：", "随身："):
            if line.startswith(prefix):
                raw = _text(line[len(prefix):])
                if not raw or raw == "无":
                    return []
                return _dedup(x for x in raw.split("、"))
    return []


# ============================================================
# 裁剪前 HIS（不设 5 轮上限）
# ============================================================
def _records_from_history(history, round_no) -> list[tuple[int, str]]:
    """把显式传入的 history 归一成 `[(round, text)]`（无轮次时按顺序赋正轮次）。"""
    if history is None:
        return []
    rows: list[tuple[int, str]] = []
    if isinstance(history, str):
        history = [history]
    try:
        seq = list(history)
    except TypeError:
        return []
    base = max(1, int(round_no or 0) - len(seq) + 1)
    for i, row in enumerate(seq):
        rnd, text = 0, ""
        if isinstance(row, dict):
            role = str(row.get("role") or "").strip()
            if role and role not in ("user", "assistant"):
                continue          # HIS 只取对话层；system/注入层不是裁剪前 HIS
            rnd = _as_round(row.get("round"))
            text = _text(row.get("content") if row.get("content") is not None
                         else (row.get("text") if row.get("text") is not None
                               else row.get("body")))
        elif isinstance(row, (tuple, list)) and len(row) >= 2:
            rnd, text = _as_round(row[0]), _text(row[1])
        else:
            text = _text(row)
        if not text:
            continue
        rows.append((rnd or (base + i), text))
    return rows


def _history_records(state, history=None, round_no=None) -> tuple[list[tuple[int, str]], str, str]:
    """取“裁剪前 HIS”文本：显式 history → narrative_log → 事件日志（全轮次）。

    返回 `(records, source, gap)`；三面都空 → `([], "none", gap文案)`。
    **不退回最近 5 轮**：narrative_log 与事件日志本身都是 append-only 全量面。
    """
    records = _records_from_history(history, round_no)
    source = "history" if records else ""

    if not records:
        try:
            raw_records = narrative_log.list_records(state) or []
        except Exception:      # noqa: BLE001 - 只读防呆
            raw_records = []
        records = []
        for rec in raw_records:
            if not isinstance(rec, dict):
                continue
            rnd = _as_round(rec.get("round"))
            body = _text(rec.get("body"))
            if rnd > 0 and body:
                records.append((rnd, body))
        if records:
            source = "narrative_log"

    if not records:
        try:
            events = state.get_events(limit=MAX_HISTORY_EVENTS) or []
        except Exception:      # noqa: BLE001 - 只读防呆
            events = []
        by_round: dict[int, list[str]] = {}
        for ev in events:
            if not isinstance(ev, dict):
                continue
            rnd = _as_round(ev.get("round"))
            if rnd <= 0:
                continue
            text = " ".join(_text(ev.get(k)) for k in
                            ("actor", "target", "action", "detail") if _text(ev.get(k)))
            if text:
                by_round.setdefault(rnd, []).append(text)
        records = [(rnd, " ".join(parts)) for rnd, parts in sorted(by_round.items())]
        if records:
            source = "event_log"

    # 只保留本轮及以前（历史里出现未来轮次属坏档；不拿未来当依据）
    if round_no is not None:
        try:
            cutoff = int(round_no)
        except (TypeError, ValueError):
            cutoff = 0
        if cutoff > 0:
            records = [(r, t) for r, t in records if 0 < r <= cutoff]
            if not records and source in ("history", "narrative_log"):
                source = "none"

    if not records:
        gap = ("裁剪前 HIS 不可用（无显式 history / narrative_log / 事件日志）；"
               "按口径不退回最近 5 轮。")
        return [], "none", gap
    return records, source, ""


def history_status(state, *, history=None, round_no=None) -> dict:
    """只读报告：当前可用哪个 HIS 等价面。写路径在未命中时据此报缺口。"""
    records, source, gap = _history_records(state, history=history, round_no=round_no)
    return {
        "available": source != "none",
        "source": source,
        "gap": gap,
        "records": len(records),
    }


# ============================================================
# 显著集合 / 候选
# ============================================================
def _headwords(name) -> list[str]:
    """物品名/别名的中心词：最后 2–3 字（1 字名不取，避免通名过宽）。"""
    norm = _norm(name)
    if len(norm) < HEAD_TAIL_MIN:
        return []
    out: list[str] = []
    for size in (HEAD_TAIL_MAX, HEAD_TAIL_MIN):
        if len(norm) >= size:
            tail = norm[-size:]
            if tail not in out:
                out.append(tail)
    return out


def _owner_keys_for_name(items: list[dict], name: str, default_owner: str) -> list[str]:
    """一个来源称呼映射到物品实体 owner（精确名/别名唯一）否则默认 owner。"""
    ids = _exact_ids(items, name, kind="name") or _exact_ids(items, name, kind="alias")
    return [f"item:{eid}" for eid in sorted(ids)] or [default_owner]


def _collect_owner_names(items: list[dict], pc_id: str, pc_items: list[str],
                         fact_items: list[str], npc_items: list[tuple[str, list[str]]]) -> dict:
    """收集显著集合里全部 owner → 名字（用于按轮次扫描与“长名遮蔽短名”）。"""
    owners: dict[str, list[str]] = {}

    def _add(owner: str, name: str) -> None:
        name = _text(name)
        if not name:
            return
        bucket = owners.setdefault(owner, [])
        if name not in bucket:
            bucket.append(name)

    for it in items:
        owner = f"item:{it['entity_id']}"
        _add(owner, it["canonical_name"])
        for alias in it["aliases"]:
            _add(owner, alias)
    for name in pc_items:
        for owner in _owner_keys_for_name(items, name, f"card:{pc_id}:{name}"):
            _add(owner, name)
    for name in fact_items:
        for owner in _owner_keys_for_name(items, name, f"card:{pc_id}:{name}"):
            _add(owner, name)
    for npc_id, names in npc_items:
        for name in names:
            for owner in _owner_keys_for_name(items, name, f"npc:{npc_id}:{name}"):
                _add(owner, name)
    return owners


def _longer_name_index(owners: dict) -> dict[str, list[tuple[str, str]]]:
    """短名 → `[(其他 owner, 更长名字)]`：用于判断一次短名命中是否只是长名的一部分。"""
    pairs: list[tuple[str, str]] = []
    for owner, names in owners.items():
        for name in names:
            norm = _norm(name)
            if len(norm) >= MIN_HISTORY_NAME_CHARS:
                pairs.append((owner, norm))
    longer: dict[str, list[tuple[str, str]]] = {}
    for owner, name in pairs:
        for other_owner, other_name in pairs:
            if other_owner == owner or len(other_name) <= len(name):
                continue
            if name in other_name:
                bucket = longer.setdefault(name, [])
                item = (other_owner, other_name)
                if item not in bucket:
                    bucket.append(item)
    return longer


def _shadowed_by_longer(body: str, pos: int, name: str, owner: str,
                        longer: dict[str, list[tuple[str, str]]]) -> bool:
    """这次短名命中是否落在另一个 owner 的更长名字里（如「钥匙」之于「黄铜钥匙」）。"""
    end = pos + len(name)
    for other_owner, other_name in longer.get(name, []):
        if other_owner == owner:
            continue
        start = body.find(other_name)
        while start >= 0:
            if start <= pos and end <= start + len(other_name):
                return True
            start = body.find(other_name, start + 1)
    return False


def _last_by_owner(norm_records: list[tuple[int, str]], owners: dict) -> dict[str, int]:
    """每个 owner 在全量 HIS 里最后出现的轮次（短名被长名遮蔽时不计数）。

    遮蔽只用于排序：同一句/同一轮里两把钥匙都出现 → 同轮，仍按 ambiguous 处理；
    只有「一把钥匙的全名被提到、另一把只有通名」时，才由全名提到的一方拿到更近轮次。
    """
    last: dict[str, int] = {owner: 0 for owner in owners}
    pairs: list[tuple[str, str]] = []
    for owner, names in owners.items():
        for name in names:
            norm = _norm(name)
            if len(norm) >= MIN_HISTORY_NAME_CHARS:
                pair = (owner, norm)
                if pair not in pairs:
                    pairs.append(pair)
    if not pairs:
        return last
    longer = _longer_name_index(owners)
    for rnd, body in norm_records:
        if rnd <= 0 or not body:
            continue
        for owner, name in pairs:
            pos = body.find(name)
            while pos >= 0:
                if not _shadowed_by_longer(body, pos, name, owner, longer):
                    if rnd > last.get(owner, 0):
                        last[owner] = rnd
                    break
                pos = body.find(name, pos + 1)
    return last


def _add_candidate(cands: dict, entity_id: str, canonical: str, aliases=(),
                   *, source: str = "", last_round: int = 0, owned: bool = False,
                   is_entity: bool = True) -> None:
    """合并候选（同一 entity_id 不重复；多个候选不合并——按 entity_id 去重）。"""
    eid = _text(entity_id)
    if not eid:
        return
    cand = cands.get(eid)
    if cand is None:
        cand = {
            "entity_id": eid,
            "canonical_name": _text(canonical),
            "aliases": [],
            "names": [],
            "sources": set(),
            "last_round": 0,
            "owned": False,
            "is_entity": bool(is_entity),
        }
        cands[eid] = cand
    canonical = _text(canonical)
    if canonical and not cand["canonical_name"]:
        cand["canonical_name"] = canonical
    for name in [canonical, *(_text(a) for a in (aliases or []))]:
        if not name:
            continue
        if name not in cand["names"]:
            cand["names"].append(name)
        if name != cand["canonical_name"] and name not in cand["aliases"]:
            cand["aliases"].append(name)
    if source:
        cand["sources"].add(source)
    if last_round and int(last_round) > cand["last_round"]:
        cand["last_round"] = int(last_round)
    cand["owned"] = bool(cand["owned"] or owned)


def _build_candidates(state, round_no=None, history=None):
    """组装显著集合 + 全量精确池。返回 `(cands, records, source, gap, items)`。"""
    items = _item_entities(state)
    records, source, gap = _history_records(state, history=history, round_no=round_no)
    norm_records = [(r, _norm(t)) for r, t in records]

    pc = _pc(state)
    pc_id = _text((pc or {}).get("id"))
    pc_items = []
    if pc:
        # 物品栏：`core.possessions` 存 entity_id，显著集合/名字
        # 比较一律用投影名（缺失回退 ID）。NPC 侧仍是名字，`_npc_item_names` 不动。
        pc_items = _inventory.names(state, pc)
    fact_items = _fact_sheet_item_names(state) if pc else []

    scene_id = _current_scene_id(state)
    present_npcs = _present_npcs(state, scene_id)
    npc_items: list[tuple[str, list[str]]] = []
    for npc in present_npcs:
        npc_id = _text(npc.get("id"))
        npc_items.append((npc_id, _npc_item_names(state, npc_id, npc)))

    # 先收集“谁有哪些名字”，一次扫描全量 HIS 得到每个 owner 的最近提及轮次。
    owners = _collect_owner_names(items, pc_id, pc_items, fact_items, npc_items)
    last_by_owner = _last_by_owner(norm_records, owners)

    cands: dict = {}
    # ① 全部物品实体先入精确池（无来源 = 不参与中心词显著匹配）
    for it in items:
        _add_candidate(cands, it["entity_id"], it["canonical_name"], it["aliases"],
                       source="", last_round=0, owned=False, is_entity=True)
        last = int(last_by_owner.get(f"item:{it['entity_id']}") or 0)
        if last > 0:
            _add_candidate(cands, it["entity_id"], it["canonical_name"], it["aliases"],
                           source="his", last_round=last, owned=False)

    def _named(name: str, source: str, *, owned: bool, owner_id: str = "",
               virtual_prefix: str = "virtual") -> None:
        norm = _norm(name)
        if not norm:
            return
        ids = _exact_ids(items, name, kind="name") or _exact_ids(items, name, kind="alias")
        if ids:
            for eid in ids:
                it = next((x for x in items if x["entity_id"] == eid), None)
                if it is None:
                    continue
                last = int(last_by_owner.get(f"item:{eid}") or 0)
                _add_candidate(cands, eid, it["canonical_name"], it["aliases"],
                               source=source, last_round=last, owned=owned)
                _add_candidate(cands, eid, it["canonical_name"], [name],
                               source=source, last_round=last, owned=owned)
            return
        # 没有物品实体：卡面 / NPC 物品名本身作为只读候选（entity_id 确定性派生）
        virtual_id = f"{virtual_prefix}:{owner_id or 'pc'}:{name}"
        _add_candidate(cands, virtual_id, name, [], source=source,
                       last_round=int(last_by_owner.get(virtual_id) or 0),
                       owned=owned, is_entity=False)

    # ② PC 物品栏（角色卡已有物品：无实体 → card: 虚拟候选）
    for name in pc_items:
        _named(name, "pc_possessions", owned=True, owner_id=pc_id, virtual_prefix="card")

    # ③ 当前事实块（随身/物品行；与 PC 栏同源，但作为独立显著来源）
    for name in fact_items:
        _named(name, "fact_sheet", owned=True, owner_id=pc_id, virtual_prefix="card")

    # ④ 当前场景物品（placement.scene_id == 当前场景）
    if scene_id:
        for it in items:
            try:
                placed = _text(entity_model.get_placement(state, it["entity_id"]).get("scene_id"))
            except Exception:      # noqa: BLE001 - 只读防呆
                placed = ""
            if placed == scene_id:
                _add_candidate(cands, it["entity_id"], it["canonical_name"], it["aliases"],
                               source="scene",
                               last_round=int(last_by_owner.get(f"item:{it['entity_id']}") or 0),
                               owned=False)

    # ⑤ 在场 NPC 物品（没有物品实体 → 虚拟候选；同样进显著集合）
    for npc_id, names in npc_items:
        for name in names:
            _named(name, "npc_item", owned=False, owner_id=npc_id, virtual_prefix="npc")

    return cands, records, source, gap, items


# ============================================================
# 解析
# ============================================================
def _hit(cand: dict, matched_by: str) -> dict:
    return {
        "entity_id": cand["entity_id"],
        "canonical_name": cand["canonical_name"],
        "matched_by": matched_by,
        "ambiguous": False,
    }


def _ambiguous(matched_by: str, hits: list[dict]) -> dict:
    return {
        "entity_id": "",
        "canonical_name": "",
        "matched_by": matched_by,
        "ambiguous": True,
        "candidates": [
            {"entity_id": c["entity_id"], "canonical_name": c["canonical_name"],
             "last_round": c["last_round"]}
            for c in hits[:MAX_AMBIGUOUS_CANDIDATES]
        ],
    }


def _head_hits(cands: dict, norm_input: str) -> list[dict]:
    """显著集合内中心词命中：输入名含候选名/别名的最后 2–3 字。"""
    hits: list[dict] = []
    for cand in cands.values():
        if not cand["sources"] or not cand["canonical_name"]:
            continue
        matched = False
        for name in cand["names"]:
            for tail in _headwords(name):
                if tail in norm_input:
                    matched = True
                    break
            if matched:
                break
        if matched:
            hits.append(cand)
    return hits


def _pick_recent(hits: list[dict]) -> tuple[dict | None, bool]:
    """多候选按最近提及排序：唯一最近才命中；否则 ambiguous。"""
    if len(hits) == 1:
        return hits[0], False
    top_round = max(int(c.get("last_round") or 0) for c in hits)
    top = [c for c in hits if int(c.get("last_round") or 0) == top_round]
    if len(top) == 1:
        return top[0], False
    return None, True


def resolve_item_mention(state, name, *, round_no=None, history=None):
    """称呼 → 物品实体。

    返回 `{"entity_id", "canonical_name", "matched_by", "ambiguous"}`；
    无命中 → `None`。`matched_by ∈ exact|alias|salient_head`。
    `ambiguous=True` 时 `entity_id=""`、`candidates` 附候选（不猜、不合并）。
    只读：不写 state、不新建实体。
    """
    norm = _norm(name)
    if not norm:
        return None
    try:
        cands, _records, _source, _gap, _items = _build_candidates(
            state, round_no=round_no, history=history)
    except Exception:      # noqa: BLE001 - 只读防呆：坏档 → 不猜
        return None
    if not cands:
        return None

    # 1) 精确名（物品实体 canonical name / 卡面物品名）
    exact_name = [c for c in cands.values() if _norm(c["canonical_name"]) == norm]
    if exact_name:
        if len(exact_name) > 1:
            return _ambiguous("exact", exact_name)
        return _hit(exact_name[0], "exact")

    # 2) 精确别名
    exact_alias = [c for c in cands.values()
                   if norm in {_norm(a) for a in c["aliases"]}]
    if exact_alias:
        if len(exact_alias) > 1:
            return _ambiguous("alias", exact_alias)
        return _hit(exact_alias[0], "alias")

    # 3) 显著集合内的中心词匹配
    heads = _head_hits(cands, norm)
    if heads:
        picked, ambiguous = _pick_recent(heads)
        return _ambiguous("salient_head", heads) if ambiguous else _hit(picked, "salient_head")

    # 4) 无命中 → None（不猜、不新建）
    return None


# ============================================================
# 写路径辅助（只读）
# ============================================================
def pc_owns(state, identity: dict) -> bool:
    """PC 是否已经持有该解析结果（用于写路径的 already_owned / 幂等判定）。

    判定面：canonical name 在物品栏；或物品栏里的某个称呼是该实体的名字/别名
    （角色卡已有“铜钥匙”、实体 canonical 是“七号仓库钥匙”时仍算已持有）。
    只读；identity 为空/ambiguous → False。
    """
    if not isinstance(identity, dict) or identity.get("ambiguous"):
        return False
    canonical = _text(identity.get("canonical_name"))
    pc = _pc(state)
    if not pc:
        return False
    eid = _text(identity.get("entity_id"))
    # 先按 entity_id 精确判持有（新档主路径）。
    if eid and not eid.startswith(("card:", "npc:", "virtual:")) \
            and _inventory.owns(pc, eid):
        return True
    # 旧档/兼容：按显示名比较（`inventory.names` 把 ID 投影成实体名，缺失回退 ID）。
    poss = [_norm(x) for x in _inventory.names(state, pc)]
    poss = [x for x in poss if x]
    if not poss:
        return False
    if canonical and _norm(canonical) in poss:
        return True
    if not eid or eid.startswith(("card:", "npc:", "virtual:")):
        return False
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001 - 只读防呆
        ent = None
    names = {_norm(((ent or {}).get("data") or {}).get("core", {}).get("name"))}
    names |= {_norm(a) for a in _alias_values(state, eid, ent)}
    names = {n for n in names if n}
    if names & set(poss):
        return True
    # 物品栏里某个称呼精确命中同一实体（例如栏里存的是别名）
    items = _item_entities(state)
    for p in poss:
        ids = _exact_ids(items, p, kind="name") or _exact_ids(items, p, kind="alias")
        if ids == {eid}:
            return True
    return False
