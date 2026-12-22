# -*- coding: utf-8 -*-
"""场景树本体 + 事件帧写入 gate

本模块只管本体层（身份/类型/父级/别名）与 gate 应用；不抽帧、不调 LLM、不改 prompt。

定位
----
Place 的身份/类型/父级/别名归``place_tree``（本体层），事件帧只**引用**
place（``target.place_id`` 优先，无 id 按名解析），解析不到 → ``unknown`` /
不写；gate **只应用**（不抽帧、不调 LLM、不改叙事 prompt）。

本模块不新建第二套地点写入路径：

    建 Place 实体   → ``scene_graph.create_place_entity``（实体内核，唯一）
    写本体节点      → ``place_tree._merge_row`` / ``upsert_place``（唯一）
    写 clock/Transfer → ``scene_graph.apply_arrival_write``（既有单源）

``scene_graph.ensure_place`` 在开关打开时改为走 ``place_tree.create_node``
（同样落回 ``create_place_entity``），所以一关就逐项回到原行为。

一、Place schema
----------------------------
```json
{"id": "place_1", "name": "七号仓库", "type": "region|site|room|threshold|micro",
 "parent_id": "", "aliases": ["仓库"], "evidence": "", "created_round": 1,
 "resident": true}
```

· ``type`` 缺省 ``room``（PC 尺度空间）；``region/site/room`` = 可驻留，
  ``threshold/micro`` = **可建节点但不驻留**（``resident=False``）；
· ``parent_id`` 只能挂已登记 place；``micro/threshold`` **不允许无父**；
· ``aliases`` 归一：去修饰（海边/七号/观潮…）+ 门后缀（门口/门前/门边/门
  → 同一个“门”粒度）；归一只用于**解析**，不改节点 canonical 名；
· 同 ID 合并（alias 并集 / 父级补空 / evidence 保留首个 / type 冲突留旧并记
  ``type_conflicts``）；同名/同别名解析到已有节点，不建同义节点；
· ``evidence`` 首条非空保留，逐字来自 KP 引文；不拼接。

二、事件帧
------------------------
帧字段（六字段 + 可选 ``target.place_id``）：

```json
{"pc_moved": "yes|no|unknown", "actor": "pc|other|unknown",
 "result": "success|fail|unknown",
 "target": {"place_id": "", "name": "", "type": "place|item|micro|threshold|unknown"},
 "evidence": "", "confidence": 0.0}
```

解析顺序：``place_id``（存在 → 直接用；不存在 → unknown/no_write）→ 精确名
/已登记别名 → 同地别名归一（复用 ``scene_graph.same_place_alias`` 的字面表）
→ 字面后缀（``_exact_granular`` / ``_suffix_place``）→ 解析不到
（``resolved=False, reason=unknown_target/unknown_place_id``）→ 不写。

三、gate 只五条件
-------------------------------------------------
```text
pc_moved == "yes"
∧ actor == "pc"
∧ result == "success"
∧ target.type ∈ {place, threshold}
∧ target.name != current          # 同地 no-op
→ write（经 scene_graph.apply_arrival_write）
```

附加的**本体硬约束**（不是第六条判据，是 target.type 条件的落地）：
解析到的节点 type 为 ``micro`` 时不算可写落点（micro 不驻留）；threshold 可写
（门口/门槛是边界，PC 可到达并驻留 clock）。``item/unknown`` 不写。

四、写入面 / 报告
----------------
· ``place_tree.places`` —— 本体节点（id → row；只由 ``_merge_row`` 写）；
· ``place_tree.last``   —— 最近一帧 gate 报告（可复算）；
· 实际地点写入仍落 ``scene_graph`` 的 clock/Transfer/placement/graph（单源）；
· 每轮 ≤1 次地点写入（``apply_frames`` 只应用第一帧通过的帧）。

五、开关（默认关）
----------------
``config.PLACE_TREE_ENABLED`` 缺省 **0**：

· 0 = ``apply_frame`` / ``gate`` 首行返回 ``disabled``；``ensure_place`` 不写
  本体行；零读取、零写入、零 trace（开关法：可禁用验证）；
· 1 = 本体层生效：``ensure_place`` 记录 type/parent/aliases/evidence；帧 gate
  按五条件应用。

只读判读口：``resolve_place`` / ``check_gate`` 的 ``require_enabled=False``
跳过开关首行，**只判不写**——供写前在同一状态上取 ``would_write``，
不新建第二套五条件、不建第二套字面表。
缺省 ``True`` = 行为逐字不变。

六、verifier 写入臂接线
---------------------------------------------------------
开关组合：``B=1 ∧ WRITE=1 ∧ PLACE_TREE_ENABLED=1`` 时：

· ``verifier would_write`` 通过后，写入不再由 verifier 直接调
  ``scene_graph.apply_arrival_write``，而是先 ``place_tree.apply_write``：
  ``target.place_id`` 优先 → 无 id 按名/别名解析 → 解析到的已登记节点直接用
  canonical 名/ id → **未登记但名字合法** → ``create_node`` 建 1 个节点
  （父由 ``scene_graph._infer_parent`` 推）→ 再走同一条 ``apply_arrival_write``；
  名字不合法 / 坏 ``place_id`` / micro 不驻留 / 同地 → ``written=False``
  （unknown / no_write），**不建第二套写路径、不写第二条**。
· ``scene_graph.evaluate_round`` 在 ``WRITE=1`` 下本就只产候选
  （``decision=verifier_pending``）；本接线不新增第二写面，tree 与 verifier
  只有一次 ``apply_arrival_write``（每轮 ≤1 写、≤1 新建 Place）。
· 关态（``PLACE_TREE_ENABLED=0``）：``apply_write`` 首行 disabled，verifier
  逐项回到原路径（零读取/零写入）。
· 逻辑锚：apply_write 的 ``resolved/resolved_by/created_place/node_type``
  随写结果返回并落 ``place_tree.last``，可复算「解析到哪、建没建、写没写」。

七、门槛字段 120
-------------------------------------------------------
· ``apply_write`` 增 ``from_scene`` / ``to_scene`` / ``passage`` /
  ``crossed_scene_boundary`` 透传（落 Transfer），
  增 ``target_id`` 下行：解析/建点后的 ``to_id`` 交给
  ``scene_graph.apply_arrival_write``，原语**不再按名二次解析**（同一轮二次
  建点的入口就在这里被掐掉）。
· ``threshold=True``（gate 判为「人停在门口」）时新节点类型直接落 ``threshold``，
  不再靠名字后缀猜；threshold 节点不建边（既有纪律）。
· ``create_node`` 建点前先查**已登记精确同名**节点，命中即复用
  （``resolved_by="reuse_name"``），不重复建点；只认 canonical 精确名，别名/后缀
  归一仍只在 ``resolve_place`` 里做（「别名不回落父」）。
依据：分工原则（程序只做字面解析/复用，不判该不该到）、AI 判断权保留（是否
过界由帧字段表达）、剃刀（不新增节点类型/开关/写路径）、有序度（复用失败回退
原路径）、逻辑锚（resolved_by/node_type/Transfer 帧字段可复算）。

设计依据
-------------------------------------------------
· 分工原则：程序只做字面解析/结构校验/五条件应用；不判叙事“该不该到”、
  不抽帧、不改 prompt（抽帧是 AI 的职责，gate 只应用）。
· AI 判断权保留：帧由外部判断（AI）给出，gate 不预判、不补帧、不兜底；
  解析不到就 unknown/no_write，不拿字面猜近义。
· 剃刀原理：复用 scene_graph 的 Place 实体、字面表、写入原语；不新增实体
  类型、不新增每轮 hook、不复制第二套 clock/Transfer 写入。
· 有序度：坏帧/坏档/坏 id/建不出 → 返回 reason，不抛、不阻断本轮。
· 开关法：缺省 0 时行为与加本文件前逐项相同；测试显式开。
· 逻辑锚：每个判定落 ``place_tree.last``（resolved_by / checks / reason /
  write），审计可复算。
"""
from __future__ import annotations

import config

MODULE_NAME = "place_tree"
STATE_TYPE = "place_tree"
PLACES_KEY = "places"
LAST_KEY = "last"

# Place 类型。region/site/room = 可驻留；threshold/micro = 可建
# 节点但不作为 PC 驻留 place（resident=False）。
PLACE_TYPES = ("region", "site", "room", "threshold", "micro")
RESIDENT_TYPES = ("region", "site", "room")
NON_RESIDENT_TYPES = ("threshold", "micro")
# gate 第四条的 frame 落点类型。
FRAME_TARGET_TYPES = ("place", "threshold")

MAX_ALIASES = 8
MAX_EVIDENCE_CHARS = 240
MAX_TRACE_CHARS = 180

TRACE_FRAME = "place_tree_frame"
TRACE_WRITE = "place_tree_write"
TRACE_REJECT = "place_tree_gate_reject"
TRACE_UNKNOWN = "place_tree_unknown"
TRACE_WARN = "place_tree_warn"

# frame.type → 节点 type（"place" 是帧的粗粒度说法，本体落 room）。
_FRAME_TO_NODE_TYPE = {
    "place": "room",
    "threshold": "threshold",
    "micro": "micro",
    "region": "region",
    "site": "site",
    "room": "room",
}


# ============================================================
# 开关 / 小工具
# ============================================================
def enabled() -> bool:
    """开关：PLACE_TREE_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "PLACE_TREE_ENABLED", False))


def _sg():
    """惰性取 scene_graph（避免 import 环；字面表/写入原语单源）。"""
    from coc import scene_graph as _scene_graph
    return _scene_graph


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _round_of(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _clip(text, limit: int = MAX_TRACE_CHARS) -> str:
    s = _text(text).replace("\n", " ")
    return s if len(s) <= limit else s[:limit] + "…"


def ensure_types(state) -> None:
    """注册本模块自有 typed_data 类型（幂等；不进核心冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="场景树本体：Place 节点（id/name/type/parent/aliases/evidence）")


# ============================================================
# 字面归一：修饰前缀 / 门后缀 / 名字比较
# ============================================================
def _norm_name(name) -> str:
    """名字比较用：去空白与首尾标点（不改字）。"""
    s = _text(name)
    return s.strip(" \t\r\n，。；！？,;!?\"'“”‘’「」『』（）()[]【】《》<>")


def alias_key(name) -> tuple[str, str]:
    """``name`` → ``(同地核, 门标记)``；门标记 "" / "门"。

    与 ``scene_graph._place_alias_parts`` 同一口径（去修饰 + 门后缀同粒度），
    这里只做本模块自己的解析索引；不复制语义。
    """
    s = _norm_name(name)
    if not s:
        return "", ""
    door = ""
    try:
        suffixes = tuple(_sg().ALIAS_DOOR_SUFFIXES)
    except Exception:      # noqa: BLE001 - 字面表取不到按无门后缀
        suffixes = ("门口", "门前", "门边", "门")
    for sfx in suffixes:        # 长后缀在前（门口/门前/门边）
        if s.endswith(sfx) and len(s) > len(sfx):
            door = "门"
            s = s[:-len(sfx)]
            break
    try:
        prefixes = tuple(_sg().ALIAS_MODIFIER_PREFIXES)
    except Exception:      # noqa: BLE001
        prefixes = ("海边", "七号", "观潮")
    changed = True
    while changed and len(s) > 1:
        changed = False
        for pre in prefixes:
            if s.startswith(pre) and len(s) > len(pre) + 1:
                s = s[len(pre):]
                changed = True
    return s, door


def _alias_core_match(a, b) -> bool:
    """同地核相等或互为后缀（塔 ↔ 灯塔）；只做字面。"""
    if not a or not b:
        return False
    return a == b or b.endswith(a) or a.endswith(b)


def _norm_type(value, default: str = "") -> str:
    """frame/node type → 五类型；未知/空 → ``default``（不猜）。"""
    t = _text(value).lower()
    if not t:
        return default
    if t in _FRAME_TO_NODE_TYPE:
        return _FRAME_TO_NODE_TYPE[t]
    return default


# ============================================================
# 地点准入（统一判定源：P2b 三入口共用）
# ============================================================
def normalize_place_type(value) -> str:
    """place_type 归一：只收字符串，去两端空白 + 小写；缺省/非字符串 → ""。

    与 frame 粗类型不同，**不把 ``place``/未知值猜成 room**；准入侧只认
    region/site/room/threshold/micro 五类原值。
    """
    if not isinstance(value, str):
        return ""
    return value.strip().lower()


def place_admission(place_type) -> dict:
    """统一地点准入：入参 place_type → ``{allowed, reason, place_type}``。

    仅 ``region/site/room`` 允许新建 resident place；缺类型/unknown/
    micro/threshold 一律不允许。只判客观类型，不猜、不补类型。
    """
    pt = normalize_place_type(place_type)
    if not pt:
        return {"allowed": False, "reason": "place_type_missing",
                "place_type": ""}
    if pt in RESIDENT_TYPES:
        return {"allowed": True, "reason": "", "place_type": pt}
    if pt in NON_RESIDENT_TYPES:
        return {"allowed": False, "reason": f"place_type_{pt}",
                "place_type": pt}
    return {"allowed": False, "reason": "place_type_unknown",
            "place_type": pt}


def place_admission_enabled() -> bool:
    """``PLACE_ADMISSION_ENABLED``（运行时读，缺省 1；显式 0 回退旧路径）。"""
    return bool(getattr(config, "PLACE_ADMISSION_ENABLED", True))


def _resident(type_name) -> bool:
    return _text(type_name) in RESIDENT_TYPES


def _node_type(row) -> str:
    t = _text((row or {}).get("type"))
    return t if t in PLACE_TYPES else "room"


def _clean_aliases(values, canonical: str = "") -> list[str]:
    out: list[str] = []
    can = _norm_name(canonical)
    for value in (values or []):
        s = _norm_name(value)
        if not s or s == can or s in out:
            continue
        out.append(s)
        if len(out) >= MAX_ALIASES:
            break
    return out


# ============================================================
# 只读索引：实体（权威存在性）+ place_tree 本体行（元数据）
# ============================================================
def _load_stored(state) -> dict:
    try:
        raw = state.get_data(STATE_TYPE, PLACES_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        raw = None
    if not isinstance(raw, dict):
        return {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}


def _entity_nodes(state) -> dict:
    """type=place 实体 → 节点最小行（type 缺省 room，parent 取实体坐标）。"""
    out: dict = {}
    try:
        rows = _sg()._place_entities(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        rows = []
    for row in rows:
        pid = _text((row or {}).get("id"))
        name = _text((row or {}).get("name"))
        if not pid or not name:
            continue
        try:
            parent_id, scene_id = _sg()._placement_parent(state, pid)
        except Exception:      # noqa: BLE001
            parent_id, scene_id = "", ""
        out[pid] = {
            "id": pid, "name": name, "type": "room",
            "parent_id": _text(parent_id), "scene_id": _text(scene_id),
            "aliases": [], "evidence": "", "created_round": 0,
            "resident": True, "source": "entity",
        }
    return out


def load_nodes(state) -> dict:
    """只读节点索引：实体 + 本体行合并（行只补充元数据，不造实体）。"""
    nodes = _entity_nodes(state)
    for pid, row in _load_stored(state).items():
        base = nodes.get(pid)
        if not base:
            # 本体行没有实体 = 孤儿（实体是存在性权威）；不参与解析/写入。
            continue
        merged = dict(base)
        merged.update({k: v for k, v in row.items() if v is not None})
        merged["name"] = base["name"]            # canonical 名以实体为准
        merged["type"] = _node_type(row)
        merged["parent_id"] = (_text(base.get("parent_id"))
                               or _text(row.get("parent_id")))
        merged["aliases"] = list(row.get("aliases") or [])
        merged["evidence"] = _text(row.get("evidence"))
        merged["created_round"] = _round_of(row.get("created_round"))
        merged["resident"] = _resident(merged["type"])
        merged["source"] = _text(row.get("source")) or "entity"
        nodes[pid] = merged
    return nodes


def _row_out(row) -> dict:
    row = row if isinstance(row, dict) else {}
    return {
        "place_id": _text(row.get("id")),
        "id": _text(row.get("id")),
        "name": _text(row.get("name")),
        "type": _node_type(row),
        "parent_id": _text(row.get("parent_id")),
        "aliases": list(row.get("aliases") or []),
        "evidence": _text(row.get("evidence")),
        "created_round": _round_of(row.get("created_round")),
        "resident": bool(row.get("resident", _resident(_node_type(row)))),
        "source": _text(row.get("source")) or MODULE_NAME,
    }


def node_for(state, place_id) -> dict:
    """按 id 取节点（只读）；不存在 → ``{}``。"""
    return dict(load_nodes(state).get(_text(place_id)) or {})


# ============================================================
# 单写入口：本体行合并 / 节点创建
# ============================================================
def _merge_row(state, *, place_id, name="", type="", parent_id="",
               aliases=None, evidence="", round_no=0,
               source=MODULE_NAME) -> dict:
    """本体行唯一写入口：同 ID 合并，不建实体、不写 clock。

    · name 以实体 canonical 名为准（请求名/别名不改节点名）；
    · type 只在**首次记录**时写入；已记录行冲突 → 保留旧 type 并记
      ``type_conflicts``（不来回翻）；
    · parent_id 只补空（实体坐标优先）；
    · aliases 并集（去 canonical 名/去重/截断）；evidence 保留首个非空。
    """
    if not enabled():
        return {}
    pid = _text(place_id)
    if not pid:
        return {}
    nodes = _entity_nodes(state)
    ent_node = nodes.get(pid)
    if not ent_node:
        return {}
    try:
        ensure_types(state)
    except Exception:      # noqa: BLE001 - 注册失败按不可写
        return {}
    stored = _load_stored(state)
    row = dict(stored.get(pid) or {})
    first = not bool(row)
    if first:
        row = {
            "id": pid, "name": ent_node["name"], "type": "",
            "parent_id": "", "aliases": [], "evidence": "",
            "created_round": _round_of(round_no),
            "source": _text(source) or MODULE_NAME,
        }
    # name：实体是权威（不因别名/请求改写 canonical）
    row["name"] = ent_node["name"] or _text(name) or _text(row.get("name"))
    # type：首次记录可写；之后冲突只记，不翻
    want_type = _norm_type(type)
    if want_type:
        cur_type = _text(row.get("type"))
        if not cur_type:
            row["type"] = want_type
        elif cur_type != want_type:
            conflicts = list(row.get("type_conflicts") or [])
            if want_type not in conflicts:
                conflicts.append(want_type)
            row["type_conflicts"] = conflicts[-4:]
    row.setdefault("type", "")
    # parent：实体坐标优先；只补空
    ent_parent = _text(ent_node.get("parent_id"))
    want_parent = _text(parent_id)
    cur_parent = _text(row.get("parent_id"))
    if ent_parent:
        row["parent_id"] = ent_parent
    elif not cur_parent and want_parent:
        row["parent_id"] = want_parent
    elif cur_parent and want_parent and cur_parent != want_parent:
        conflicts = list(row.get("parent_conflicts") or [])
        if want_parent not in conflicts:
            conflicts.append(want_parent)
        row["parent_conflicts"] = conflicts[-4:]
    # aliases：并集
    merged_aliases = _clean_aliases(
        list(row.get("aliases") or []) + list(aliases or []),
        canonical=row["name"])
    row["aliases"] = merged_aliases
    # evidence：首条非空保留
    ev = _clip(evidence, MAX_EVIDENCE_CHARS)
    if ev and not _text(row.get("evidence")):
        row["evidence"] = ev
    # 元数据
    row["resident"] = _resident(_node_type(row))
    row["created_round"] = _round_of(row.get("created_round")) \
        or _round_of(round_no)
    row["updated_round"] = _round_of(round_no)
    if first and not _text(row.get("source")):
        row["source"] = _text(source) or MODULE_NAME
    stored[pid] = row
    try:
        state.set_data(STATE_TYPE, PLACES_KEY, stored, source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 本体行落不下不影响既有地点写入
        return {}
    return _row_out(row)


def upsert_place(state, *, place_id="", name="", type="", parent_id="",
                 aliases=None, evidence="", round_no=0,
                 source=MODULE_NAME) -> dict:
    """单写入口（已存在实体）：按 id 合并本体行；不存在/关态 → ``{}``。"""
    return _merge_row(
        state, place_id=place_id, name=name, type=type, parent_id=parent_id,
        aliases=aliases, evidence=evidence, round_no=round_no, source=source)


def note_place(state, *, place_id="", name="", type="", parent_id="",
               aliases=None, evidence="", round_no=0,
               source=MODULE_NAME, **_ignored) -> dict:
    """``upsert_place`` 的语义别名（scene_graph 建/复用 Place 后调用）。"""
    return upsert_place(
        state, place_id=place_id, name=name, type=type, parent_id=parent_id,
        aliases=aliases, evidence=evidence, round_no=round_no, source=source)


def _parent_from_name(state, name, nodes=None) -> str:
    """threshold/micro 名 → 已有父 place id（只做字面去尾）。

    ``海边灯塔门口`` → ``海边灯塔``；``栈桥底`` → ``栈桥``；去尾后不到两字
    或解析不到 → ""。不猜语义、不建父节点。
    """
    s = _norm_name(name)
    if not s:
        return ""
    nodes = nodes if isinstance(nodes, dict) else load_nodes(state)
    try:
        tails = (tuple(_sg().APPROACH_SUFFIXES)
                 + tuple(_sg().MICROPLACE_SUFFIXES) + ("底下", "底边", "那头"))
    except Exception:      # noqa: BLE001
        tails = ("门口", "门边", "门前", "底", "根", "边", "角", "头")
    candidates: list[str] = []
    for sfx in tails:
        if s.endswith(sfx) and len(s) > len(sfx) + 1:
            candidates.append(s[:-len(sfx)])
    seen: set[str] = set()
    for cand in candidates:
        cand = _norm_name(cand)
        if not cand or cand in seen:
            continue
        seen.add(cand)
        for row in nodes.values():
            if _text((row or {}).get("name")) == cand:
                return _text(row.get("id"))
        key = alias_key(cand)
        for row in nodes.values():
            if alias_key((row or {}).get("name")) == key:
                return _text(row.get("id"))
    return ""


def _resolve_container_parent(state, container) -> str:
    """第 6 字段 container → 已登记父节点 id；解析不到 → ""（只用可解析的）。

    ``container`` 只在
    ``PLACE_PARENT_CONTAINMENT_ONLY=1`` 时参与挂父；必须精确/别名/后缀能解析
    到**已登记**节点，解析不到就当没有（退回字面证据），不建父、不猜。
    """
    s = _norm_name(container)
    if not s:
        return ""
    try:
        hit = (_sg()._exact_granular(state, s) or _sg()._exact_place(state, s)
               or _sg()._suffix_place(state, s))
        return _text((hit or {}).get("id"))
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""


def _reparent_to_container(state, graph, place_id, container_id) -> str:
    """把**本轮新建**且父不是 container 的节点挂到 container 下；返回新父 id。

    · 只动本轮新建（entity.created_round == 当前 round）——旧档树本轮不修；
    · container 必须是已登记 place，且不能是自己/自己的后代（防环）；
    · 写入仍走 ``entity_model.set_placement``（坐标身份单写面），图行同步镜像；
    · 任何异常/条件不满足 → 返回 ""（不挂父，保持原样）。
    """
    pid = _text(place_id)
    cid = _text(container_id)
    if not pid or not cid or pid == cid:
        return ""
    nodes = load_nodes(state)
    # 父必须是 place；非 place 父重挂最近的 place 祖先，找不到 → 不挂（顶级）。
    # 开关 0 → 原样、零读取。
    if parent_type_guard_enabled():
        _guard = guard_parent(state, cid, nodes=nodes)
        cid = _text(_guard.get("parent_id"))
        if not cid or cid == pid:
            return ""
    if pid not in nodes or cid not in nodes:
        return ""
    if _text((nodes.get(pid) or {}).get("parent_id")) == cid:
        return ""
    # 防环：container 及祖先链里出现 pid → 不挂。
    cur = cid
    seen: set[str] = set()
    for _ in range(64):
        if cur == pid:
            return ""
        if not cur or cur in seen:
            break
        seen.add(cur)
        cur = _text((nodes.get(cur) or {}).get("parent_id"))
    try:
        from coc import entity_model as _em
        _em.set_placement(state, pid, parent_id=cid, scene_id=cid)
    except Exception:      # noqa: BLE001 - 坐标落不下 → 不挂（有序度）
        return ""
    if isinstance(graph, dict):
        places = graph.setdefault("places", {})
        row = places.get(pid)
        if isinstance(row, dict):
            row["parent_id"] = cid
    return cid


def _validate_name(name, type_name) -> str:
    """Place 名校验（复用 scene_graph 字面表）；micro/threshold 允许微地点词。"""
    s = _text(name)
    if not s:
        return "empty"
    try:
        reason = _sg()._place_name_reject(s, allow_approach=True)
    except Exception:      # noqa: BLE001 - 字面表异常按可建
        reason = ""
    if reason and reason == "microplace" and _norm_type(type_name) in \
            NON_RESIDENT_TYPES:
        # 微地点词在 micro/threshold 类型下是**合法节点名**；其余长度/动作
        # 闸已由 _place_name_reject 在前面判过。
        return ""
    return _text(reason)


# ============================================================
# 附属位置落档（开关缺省 0）
# ------------------------------------------------------------
# 附属位置 = 用户判据「不能停留 + 无独立边界」。字面范围按固定词表 +
# 既有名字校验已判为**位置短语**的两类（locative/part 后缀）。开关键
# ``PLACE_SUBPLACE_BUILD`` 缺省 0：关态本段一次都不判（零新读取）。
# ============================================================
SUBPLACE_SUFFIXES = ("门口", "门前", "门外", "墙根", "墙边", "檐下", "台阶",
                     "梯口", "塔顶", "塔底", "窗口", "后门", "前门")
# 位置后缀（「X门口 / X门前 / X墙根」之外，「下一层转弯的平台上」
# 「海边灯塔外」同属位置短语；与 _la 的
# PLACE_LOCATIVE_SUFFIXES 同集，只用于判「附属」不入别名）。
SUBPLACE_LOCATIVE_SUFFIXES = ("上", "下", "外", "前", "后", "里", "内",
                              "中", "边", "旁", "面")
# 既有名字校验判为位置/部位短语的理由（不建独立场景，但可作附属节点）。
SUBPLACE_REJECT_REASONS = ("microplace", "part_suffix", "locative_suffix")

TRACE_SUBPLACE_FALLBACK = "subplace_parent_fallback"
TRACE_SUBPLACE_MISMATCH = "subplace_parent_mismatch"


def subplace_build_enabled() -> bool:
    """开关：``PLACE_SUBPLACE_BUILD`` 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "PLACE_SUBPLACE_BUILD", False))


def subplace_suffix(name) -> str:
    """名字命中的附属位置后缀/词（长词优先）；不命中 → ""。"""
    s = _norm_name(name)
    if not s:
        return ""
    for sfx in SUBPLACE_SUFFIXES:
        if s.endswith(sfx):
            return sfx
    for sfx in SUBPLACE_LOCATIVE_SUFFIXES:
        # 位置后缀只认「基名 ≥2 字」的用法（地上/身上这类不算地点短语）。
        if len(s) > len(sfx) + 1 and s.endswith(sfx):
            return sfx
    return ""


def _subplace_position_reason(name) -> str:
    """既有名字校验是否把它判成位置短语（只读；异常按不判）。"""
    try:
        reason = _validate_name(name, "room")
    except Exception:      # noqa: BLE001 - 字面表异常按不判
        return ""
    return reason if reason in SUBPLACE_REJECT_REASONS else ""


def subplace_base(name) -> str:
    """附属名去掉位置后缀后的基名（``堂屋门口`` → ``堂屋``）；不足 2 字 → ""。"""
    s = _norm_name(name)
    sfx = subplace_suffix(s)
    if not sfx:
        return ""
    base = s[:-len(sfx)]
    return base if len(base) >= 2 else ""


def _subplace_literal_parent(state, base) -> str:
    """基名 → 已登记节点 id（精确名/别名/后缀，同 _infer_parent 字面口径）。"""
    s = _norm_name(base)
    if not s:
        return ""
    try:
        hit = _sg()._exact_place(state, s) or _sg()._suffix_place(state, s)
        return _text((hit or {}).get("id"))
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""


def _find_node_by_name(nodes, name) -> dict:
    """canonical 精确同名节点（去重口径同 create_node）；没有 → {}。"""
    s = _norm_name(name)
    if not s:
        return {}
    for row in (nodes or {}).values():
        if _norm_name((row or {}).get("name")) != s:
            continue
        if _text(row.get("id")):
            return dict(row)
    return {}


def subplace_plan(state, name, *, container="", current_id="",
                  pid_container="") -> dict:
    """判「附属位置」并给挂父方案（只读）。

    返回 ``{judged, suffix, reason, parent_id, parent_source, literal_base}``：
    · ``parent_source`` = ``container``（AI 答的外层，已登记）→ ``literal``
      （基名已登记）→ ``fallback``（当前节点；调用方 trace
      ``subplace_parent_fallback``）；
    · 开关 0 → ``judged=False``、零读取。
    """
    out = {"judged": False, "suffix": "", "reason": "",
           "parent_source": "", "parent_id": "", "literal_base": "",
           "scene_ancestor": "", "skipped": []}
    if not subplace_build_enabled():
        return out
    s = _norm_name(name)
    if not s or s.lower() == "unknown":
        return out
    sfx = subplace_suffix(s)
    reason = "" if sfx else _subplace_position_reason(s)
    if not sfx and not reason and not _text(container):
        return out
    out.update({"judged": True, "suffix": sfx, "reason": reason})
    pid = _text(pid_container)
    if not pid:
        try:
            pid = _resolve_container_parent(state, container)
        except Exception:      # noqa: BLE001 - 解析失败按无 container
            pid = ""
    if pid:
        out.update({"parent_id": pid, "parent_source": "container"})
        return out
    base = subplace_base(s)
    out["literal_base"] = base
    if base:
        pid = _subplace_literal_parent(state, base)
        if pid:
            out.update({"parent_id": pid, "parent_source": "literal"})
            return out
    out.update({"parent_id": _text(current_id), "parent_source": "fallback"})
    # 兜底父不由当前节点（临时落点如「仓库栈桥」），改取当前节点沿父链最近的
    # 场景级祖先（跳过微地点/不可驻留节点）；全链都是微地点 →
    # 顶级（parent_id=""，调用方留 trace）。
    if parent_scene_ancestor_enabled():
        _anc = scene_ancestor_plan(load_nodes(state), current_id)
        out["scene_ancestor"] = _text(_anc.get("parent_id"))
        out["skipped"] = list(_anc.get("skipped") or [])
        out["parent_id"] = out["scene_ancestor"]
        out["parent_source"] = "fallback_scene"
    return out


# ============================================================
# 地点分割 · 按路径作用域（开关缺省 0）
# ------------------------------------------------------------
# 地点身份 = **(父节点, 名字)**，不是裸名字。开关
# ``PLACE_PATH_SCOPED`` 缺省 0：关态本段一次都不判（零新读取/零新写入）。
# ============================================================
# 只由裸名定不了身份的名字（泛称/附属位置词）：**不跨场景复用**，必须按
# (父节点, 名字) 定位；其余名字仍按「同名唯一则复用」。
PATH_SCOPE_GENERIC_NAMES = ("门口", "门前", "门外", "后门", "前门", "塔顶",
                            "塔底", "小屋", "窗口", "台阶", "墙根", "墙边",
                            "檐下", "梯口")

TRACE_PATH_SCOPE = "place_path_scope"


def path_scoped_enabled() -> bool:
    """开关：``PLACE_PATH_SCOPED`` 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "PLACE_PATH_SCOPED", False))


# ============================================================
# 新地点默认挂当前节点（开关缺省 0）
# ------------------------------------------------------------
# 新建节点挂父顺序 = container → 字面基名 → 当前节点 → 顶级
# （仅全不可用）。开关 ``PLACE_PARENT_BY_CURRENT`` 缺省 0：关态本段一次
# 都不判（零新读取/零新写入）。
# ============================================================
TRACE_PARENT_BY_CURRENT = "parent_by_current"
TRACE_PARENT_BY_CURRENT_MISS = "parent_by_current_miss"
MAX_PARENT_BY_CURRENT_DEPTH = 4


def parent_by_current_enabled() -> bool:
    """开关：``PLACE_PARENT_BY_CURRENT`` 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "PLACE_PARENT_BY_CURRENT", False))


def node_depth(nodes, place_id) -> int:
    """节点深度（根=1；不在/坏链 → 0；防环；只读）。"""
    pid = _text(place_id)
    nodes = nodes if isinstance(nodes, dict) else {}
    if not pid or pid not in nodes:
        return 0
    depth = 0
    seen: set = set()
    cur = pid
    for _ in range(64):
        if not cur or cur in seen:
            break
        seen.add(cur)
        depth += 1
        cur = _text((nodes.get(cur) or {}).get("parent_id"))
    return depth


def parent_by_current_plan(state, current_id) -> dict:
    """挂当前节点方案（只读）：当前节点在且新节点深度 ≤4 → 可用。

    兜底父不由「当前节点」，改取当前节点沿父链**最近的场景级祖先**（跳过微地点/
    不可驻留节点）；全链都是微地点 → ``miss=no_scene_ancestor``，调用方按顶级
    处理并留 trace。
    ``parent_id`` = 实际要挂的父（关态逐字等于 current_id）。
    """
    out = {"enabled": parent_by_current_enabled(),
           "current_id": _text(current_id), "parent_id": _text(current_id),
           "used": False, "miss": "", "depth": 0, "scene_ancestor": "",
           "skipped": []}
    if not out["enabled"]:
        return out
    nodes = load_nodes(state)
    cid = out["current_id"]
    if not cid or cid not in nodes:
        out["miss"] = "no_current"
        return out
    parent = cid
    if parent_scene_ancestor_enabled():
        _anc = scene_ancestor_plan(nodes, cid)
        out["scene_ancestor"] = _text(_anc.get("parent_id"))
        out["skipped"] = list(_anc.get("skipped") or [])
        if not out["scene_ancestor"]:
            out["parent_id"] = ""
            out["miss"] = "no_scene_ancestor"
            return out
        parent = out["scene_ancestor"]
    out["parent_id"] = parent
    depth = node_depth(nodes, parent)
    out["depth"] = depth
    if depth + 1 > MAX_PARENT_BY_CURRENT_DEPTH:
        out["miss"] = "depth_exceeded"
        return out
    out["used"] = True
    return out


def reparent_created_places_to_current(state, graph, round_no,
                                       *, current_id="", trace=None) -> dict:
    """**entity_scan 当轮新建、父空的地点节点** → 挂当前节点（PBC 扩面）。

    · 只动**本轮新建**（实体 ``created_round`` == round_no）且 ``parent`` 为空的
      地点实体；旧轮节点/已有父的节点一律不动（显式 container/字面父优先）；
    · 当前节点取 ``graph.placement``（与地点真值同源；空则退回 ``current_id``）；
    · 非地点实体不进 ``_place_entities``（物品/NPC 自动不受影响）；
    · 深度 ≤4（新节点深度 = 当前节点深度 + 1）；超限/当前不可用 → 保持顶级，
      记 ``left`` + ``parent_by_current_miss``（不抛不阻断本写）；
    · 复用 ``_reparent_to_container``（``entity_model.set_placement`` 坐标单写面
      + 图行镜像），不新增第二套建点/写面。

    返回 ``{enabled, current_id, reparented: [...], left: [...], miss}``；
    开关关（PBC=0 或 PLACE_TREE=0）→ 首行返回，零读取/零写入。
    """
    out = {"enabled": False, "current_id": "", "reparented": [], "left": [],
           "miss": ""}
    if not (enabled() and parent_by_current_enabled()):
        return out
    out["enabled"] = True
    r = _round_of(round_no)
    if r <= 0 or state is None:
        return out
    cid = _text((graph or {}).get("placement")) or _text(current_id)
    out["current_id"] = cid
    nodes = load_nodes(state)
    try:
        rows = _sg()._place_entities(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        rows = []
    candidates: list = []
    for row in rows or []:
        pid = _text((row or {}).get("id"))
        if not pid or pid == cid:
            continue
        try:
            ent = state.get_entity(pid) or {}
        except Exception:      # noqa: BLE001 - 只读防呆
            ent = {}
        if _round_of(ent.get("created_round")) != r:
            continue
        node = nodes.get(pid) or {}
        if _text(node.get("parent_id")):
            continue                # 显式判过父（container/字面）→ 不动
        candidates.append({"id": pid,
                           "name": _text(node.get("name"))
                           or _text((row or {}).get("name"))})
    if not candidates:
        return out
    plan = parent_by_current_plan(state, cid)
    _target_parent = _text(plan.get("parent_id")) or cid
    if not plan.get("used"):
        out["miss"] = _text(plan.get("miss")) or "no_current"
        for cand in candidates:
            out["left"].append({**cand, "reason": out["miss"]})
            if callable(trace):
                trace(TRACE_PARENT_BY_CURRENT_MISS,
                      f"round={r} entity_scan 本轮新建地点「{cand['name']}」"
                      f"父空 → 挂当前节点不可用（{out['miss']}；"
                      f"当前深度={int(plan.get('depth') or 0)}）→ 保持顶级")
                if out["miss"] == "no_scene_ancestor":
                    trace(TRACE_SCENE_ANCESTOR_MISS,
                          f"round={r} entity_scan 本轮新建地点「{cand['name']}」"
                          f"全链都是微地点（跳过="
                          f"{'、'.join(plan.get('skipped') or []) or '无'}）"
                          f"→ 顶级")
        return out
    for cand in candidates:
        new_parent = _reparent_to_container(state, graph, cand["id"],
                                            _target_parent)
        if not new_parent:
            out["left"].append({**cand, "reason": "reparent_failed"})
            continue
        out["reparented"].append({**cand, "parent": new_parent,
                                  "parent_by_current": True,
                                  "source": "entity_scan"})
        if callable(trace):
            trace(TRACE_PARENT_BY_CURRENT,
                  f"round={r} entity_scan 本轮新建地点「{cand['name']}」"
                  f"父空 → 挂当前节点（parent={new_parent}；"
                  f"source=entity_scan）")
            if _target_parent != cid:
                trace(TRACE_SCENE_ANCESTOR,
                      f"round={r} entity_scan 本轮新建地点「{cand['name']}」"
                      f"兜底父改取最近场景级祖先（current={cid} → "
                      f"parent={new_parent}；跳过="
                      f"{'、'.join(plan.get('skipped') or []) or '无'}）")
    return out


# ============================================================
# 地点层收口三条（三个开关缺省 0）
# ------------------------------------------------------------
# 兜底父 = 最近的场景级祖先（PLACE_PARENT_SCENE_ANCESTOR）
#   例：值班房 被挂成 七号仓库/仓库栈桥/值班房——栈桥是临时落点，不是场景。
# 别名归一（PLACE_ALIAS_MERGE）
#   例：铁皮房（描述）与 值班房（登记名）是同处两名，建了两个节点。
# 父只能是 place（PLACE_PARENT_TYPE_GUARD）
#   例：门房→item_6 / 缝→item_12 / 桌上→item_58。
# 三处都只在开关开时判定；关态一次都不读（开关法）。
# ============================================================
# 兜底父要跳过的微地点类名字（词表 + 结构判据）。
SCENE_ANCESTOR_MICRO_WORDS = ("门口", "门前", "栈桥", "转角", "平台", "墙边",
                              "台阶", "檐下", "梯口", "塔顶", "塔底")
TRACE_SCENE_ANCESTOR = "parent_scene_ancestor"
TRACE_SCENE_ANCESTOR_MISS = "parent_scene_ancestor_miss"

# 同父包含只认同族后缀（否则 仓库 ⊂ 仓库群 会被误并）与既有修饰前缀。
ALIAS_MERGE_CONTAIN_SUFFIXES = ("门口", "门前", "门边", "门", "里", "内", "中",
                                "处", "侧", "旁")
ALIAS_MERGE_DESC_WORDS = ("铁皮房", "小屋", "屋子")
TRACE_ALIAS_MERGE = "place_alias_merge"
TRACE_ALIAS_CANDIDATE = "place_alias_candidate"

# 父边类型校验的 trace 名。
TRACE_PARENT_NOT_PLACE = "parent_not_place"


def parent_scene_ancestor_enabled() -> bool:
    """开关：``PLACE_PARENT_SCENE_ANCESTOR`` 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "PLACE_PARENT_SCENE_ANCESTOR", False))


def alias_merge_enabled() -> bool:
    """开关：``PLACE_ALIAS_MERGE`` 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "PLACE_ALIAS_MERGE", False))


def parent_type_guard_enabled() -> bool:
    """开关：``PLACE_PARENT_TYPE_GUARD`` 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "PLACE_PARENT_TYPE_GUARD", False))


def _micro_place_node(row) -> bool:
    """微地点节点（兜底父要跳过的类）：threshold/micro 类型、名字命中微地点词、
    或显式标了 ``is_micro``。只做类型/字面，不猜语义。"""
    row = row if isinstance(row, dict) else {}
    if row.get("is_micro"):
        return True
    if _node_type(row) in NON_RESIDENT_TYPES:
        return True
    name = _norm_name(row.get("name"))
    for word in SCENE_ANCESTOR_MICRO_WORDS:
        if name == word or name.endswith(word):
            return True
    return False


def scene_ancestor_plan(nodes, current_id) -> dict:
    """当前节点沿父链**最近的场景级节点**（含自身）；没有 → 顶级。

    只读。返回 ``{current_id, parent_id, skipped, path}``：``parent_id`` 为 "" 表示
    全链都是微地点（调用方按顶级处理并留 trace）。
    """
    out = {"current_id": _text(current_id), "parent_id": "", "skipped": [],
           "path": ""}
    cur = out["current_id"]
    seen: set = set()
    for _ in range(64):
        if not cur or cur in seen:
            break
        seen.add(cur)
        row = (nodes or {}).get(cur) or {}
        if not row:
            break
        if not _micro_place_node(row):
            out["parent_id"] = cur
            out["path"] = node_path(nodes, cur)
            return out
        out["skipped"].append(_text(row.get("name")) or cur)
        cur = _text(row.get("parent_id"))
    return out


def _brief(row) -> dict:
    return {"id": _text((row or {}).get("id")),
            "name": _text((row or {}).get("name")),
            "parent_id": _text((row or {}).get("parent_id"))}


def _plan_merge(out, row, rule) -> dict:
    out.update({"merged": True, "rule": rule,
                "target_id": _text((row or {}).get("id")),
                "target_name": _text((row or {}).get("name")),
                "candidates": [_brief(row)]})
    return out


def _alias_family_suffix(longer, shorter) -> str:
    """同族后缀包含：``longer`` = ``shorter`` + 同族后缀 → 后缀；不成立 → ""。"""
    a, b = _norm_name(longer), _norm_name(shorter)
    if not a or not b or a == b or len(a) <= len(b) or not a.startswith(b):
        return ""
    sfx = a[len(b):]
    return sfx if sfx in ALIAS_MERGE_CONTAIN_SUFFIXES else ""


def _modifier_prefixed(longer, shorter) -> bool:
    """既有修饰前缀（海边/七号/观潮）：``longer`` = 前缀 + ``shorter``。"""
    a, b = _norm_name(longer), _norm_name(shorter)
    if not a or not b or len(a) <= len(b) or not a.endswith(b):
        return False
    pre = a[:len(a) - len(b)]
    try:
        prefixes = tuple(_sg().ALIAS_MODIFIER_PREFIXES)
    except Exception:      # noqa: BLE001 - 字面表取不到按缺省
        prefixes = ("海边", "七号", "观潮")
    return pre in prefixes


def _desc_suffix_kind(name) -> str:
    """描述词后缀（…的铁皮房 / …的小屋 / …的屋子）→ 同族末字（房/屋）；否则 ""。"""
    s = _norm_name(name)
    if "的" not in s:
        return ""
    tail = s.rsplit("的", 1)[-1]
    for word in ALIAS_MERGE_DESC_WORDS:
        if tail == word or tail.endswith(word):
            return word[-1:]
    return ""


def alias_merge_plan(state, name, *, parent_id="", nodes=None) -> dict:
    """同址同名族归一方案（只读，保守三类）。

    1. 同父 + 名字包含（同族后缀 / 既有修饰前缀）→ 合并到**较短**的那个；
    2. 同父 + 描述词后缀（…的铁皮房 / …的小屋 / …的屋子）→ 归到该父下
       **唯一**同类节点（同末字）；多于一个 → 只记候选；
    3. 别名显式命中（既有 alias 表）→ 归一。

    返回 ``{enabled, judged, merged, rule, target_id, target_name, candidates,
    reason}``；开关 0 → ``enabled=False``、零读取。
    """
    out = {"enabled": False, "judged": False, "merged": False, "rule": "",
           "target_id": "", "target_name": "", "candidates": [],
           "reason": ""}
    if not alias_merge_enabled():
        return out
    out["enabled"] = True
    s = _norm_name(name)
    if not s:
        return out
    nodes = nodes if isinstance(nodes, dict) else load_nodes(state)
    pid = _text(parent_id)
    inner = [dict(row) for row in nodes.values()
             if _text((row or {}).get("id"))
             and _text((row or {}).get("parent_id")) == pid]
    out["judged"] = True
    # ① 同父包含（同族后缀 / 修饰前缀）→ 合并到较短
    cands = []
    for row in inner:
        rname = _norm_name(row.get("name"))
        if not rname or rname == s:
            continue
        if (_alias_family_suffix(s, rname) or _alias_family_suffix(rname, s)
                or _modifier_prefixed(s, rname)
                or _modifier_prefixed(rname, s)):
            cands.append(row)
    if len(cands) == 1:
        return _plan_merge(out, cands[0], "contain")
    if len(cands) > 1:
        out["candidates"] = [_brief(r) for r in cands]
        out["reason"] = "ambiguous_contain"
        return out
    # ② 描述词后缀 → 同父唯一同类（同末字）
    kind = _desc_suffix_kind(s)
    if kind:
        same = [row for row in inner
                if _norm_name((row or {}).get("name")).endswith(kind)
                and _norm_name((row or {}).get("name")) != s]
        if len(same) == 1:
            return _plan_merge(out, same[0], "desc")
        if len(same) > 1:
            out["candidates"] = [_brief(r) for r in same]
            out["reason"] = "ambiguous_desc"
            return out
    # ③ 既有别名表显式命中（只认同父，同址才算）
    try:
        hit = _sg().same_place_alias(state, s, "")
    except Exception:      # noqa: BLE001 - 只读防呆
        hit = {}
    canonical = _norm_name((hit or {}).get("canonical"))
    if canonical:
        for row in nodes.values():
            if _norm_name((row or {}).get("name")) != canonical:
                continue
            if _text((row or {}).get("parent_id")) != pid:
                continue
            return _plan_merge(out, dict(row), "alias_table")
    out["reason"] = "no_candidate"
    return out


def guard_parent(state, parent_id, *, nodes=None) -> dict:
    """父边类型校验（只读）：place 的父必须是 place。

    非 place 父（item/npc/未知 id）→ 沿实体坐标父链 / 场景找**最近的 place
    祖先**；找不到 → ""（顶级）。返回 ``{enabled, original, parent_id, reason}``；
    开关 0 → 原样返回、零读取。
    """
    out = {"enabled": False, "original": _text(parent_id),
           "parent_id": _text(parent_id), "reason": ""}
    if not parent_type_guard_enabled():
        return out
    out["enabled"] = True
    pid = _text(parent_id)
    if not pid:
        return out
    nodes = nodes if isinstance(nodes, dict) else load_nodes(state)
    if pid in nodes:
        return out
    cur = pid
    seen: set = set()
    found = ""
    for _ in range(64):
        if not cur or cur in seen:
            break
        seen.add(cur)
        if cur in nodes:
            found = cur
            break
        try:
            p, sc = _sg()._placement_parent(state, cur)
        except Exception:      # noqa: BLE001 - 只读防呆
            p, sc = "", ""
        cur = _text(p) or _text(sc)
    out["parent_id"] = found
    out["reason"] = "parent_reattached" if found else "parent_not_place"
    return out


def _alias_merge_candidate_pairs(nodes) -> list:
    """同父同址同名族候选对（只读；存量扫描与别名归一指标共用同一套字面判据）。"""
    pairs: list = []
    by_parent: dict = {}
    for pid, row in (nodes or {}).items():
        if not _text((row or {}).get("id")):
            continue
        by_parent.setdefault(_text((row or {}).get("parent_id")), []).append(
            dict(row))
    for parent, rows in by_parent.items():
        rows.sort(key=lambda r: _text((r or {}).get("name")))
        for i, a in enumerate(rows):
            for b in rows[i + 1:]:
                na, nb = _norm_name(a.get("name")), _norm_name(b.get("name"))
                if not na or not nb or na == nb:
                    continue
                rule = ""
                if (_alias_family_suffix(na, nb) or _alias_family_suffix(nb, na)
                        or _modifier_prefixed(na, nb)
                        or _modifier_prefixed(nb, na)):
                    rule = "contain"
                else:
                    ka, kb = _desc_suffix_kind(na), _desc_suffix_kind(nb)
                    if (ka and nb.endswith(ka)) or (kb and na.endswith(kb)):
                        rule = "desc"
                if rule:
                    pairs.append({"parent_id": parent, "a": na, "b": nb,
                                  "rule": rule})
    pairs.sort(key=lambda p: (p["parent_id"], p["a"], p["b"]))
    return pairs


def scan_dirty_parents(state, *, nodes=None) -> dict:
    """存量扫描（只读，**只报不改**）：place 的父不是 place 的条目。"""
    nodes = nodes if isinstance(nodes, dict) else load_nodes(state)
    items = []
    for pid, row in (nodes or {}).items():
        p = _text((row or {}).get("parent_id"))
        if p and p not in nodes:
            items.append({"id": pid, "name": _text(row.get("name")),
                          "parent_id": p, "path": node_path(nodes, pid)})
    items.sort(key=lambda x: (x["id"], x["name"]))
    return {"count": len(items), "items": items}


def scan_alias_candidates(state, *, nodes=None) -> dict:
    """存量扫描（只读）：同父同址同名族候选对（未被归一的对）。"""
    nodes = nodes if isinstance(nodes, dict) else load_nodes(state)
    pairs = _alias_merge_candidate_pairs(nodes)
    return {"count": len(pairs), "pairs": pairs}


def _ancestor_ids(nodes, place_id) -> list:
    """父链 id（不含自身；防环；只读）。"""
    out: list = []
    seen: set = set()
    cur = _text(place_id)
    for _ in range(64):
        if not cur or cur in seen:
            break
        seen.add(cur)
        row = (nodes or {}).get(cur) or {}
        cur = _text(row.get("parent_id"))
        if not cur:
            break
        out.append(cur)
    return out


def node_path(nodes, place_id) -> str:
    """节点 id → 树路径（``海边灯塔 / 门口``）；节点不在 → ``""``。"""
    pid = _text(place_id)
    nodes = nodes if isinstance(nodes, dict) else {}
    if not pid or pid not in nodes:
        return ""
    chain: list = []
    seen: set = set()
    cur = pid
    for _ in range(64):
        if not cur or cur in seen:
            break
        seen.add(cur)
        row = nodes.get(cur) or {}
        nm = _text(row.get("name"))
        if nm:
            chain.append(nm)
        cur = _text(row.get("parent_id"))
    return " / ".join(reversed(chain))


def _generic_name(name) -> bool:
    """裸名本身定不了身份：泛称表命中，或「去位置后缀后不足 2 字」（门口）。"""
    s = _norm_name(name)
    if not s:
        return False
    if s in PATH_SCOPE_GENERIC_NAMES:
        return True
    sfx = subplace_suffix(s)
    return bool(sfx) and len(s) - len(sfx) < 2


def path_scope_parent(state, *, container="", current_id="", pid_container="") \
        -> tuple:
    """本轮作用域父：container（可解析）→ 当前节点；返回 ``(id, source)``。"""
    pid = _text(pid_container)
    if not pid and _text(container):
        try:
            pid = _resolve_container_parent(state, container)
        except Exception:      # noqa: BLE001 - 只读防呆
            pid = ""
    if pid:
        return pid, "container"
    cid = _text(current_id)
    if cid:
        return cid, "current"
    return "", ""


def _in_scope(nodes, row, scope_parent, current_id="") -> bool:
    """同一父作用域：父 == scope_parent / 父 == 当前节点 / 父链含当前节点 /
    自己是当前节点路径上的祖先（退回外层）。只做结构比较，不猜语义。"""
    nodes = nodes if isinstance(nodes, dict) else {}
    rid = _text((row or {}).get("id"))
    pid = _text((row or {}).get("parent_id"))
    sp = _text(scope_parent)
    cur = _text(current_id)
    if sp and pid == sp:
        return True
    if cur and pid == cur:
        return True
    if cur and cur in _ancestor_ids(nodes, rid):
        return True
    if cur and rid and rid in _ancestor_ids(nodes, cur):
        return True
    return False


def _lookup_scoped(state, nodes, name, *, scope_parent="", current_id="") \
        -> tuple:
    """作用域内别名解析：只认**同一父作用域**的别名/同核/后缀。

    跨作用域的近名不认：请求名比已登记名**更长**（``塔顶小屋`` → 裸
    ``小屋``）一律不命中；请求名**更短**且全树唯一
    后缀（``码头`` → ``雾港码头``）仍复用，避免短称呼掉成新节点。
    """
    s = _norm_name(name)
    if not s:
        return {}, ""
    nodes = nodes if isinstance(nodes, dict) else {}
    inner = [row for row in nodes.values()
             if _in_scope(nodes, row, scope_parent, current_id)]
    # 1) 已登记别名精确（同一作用域）
    for row in inner:
        for alias in (row.get("aliases") or []):
            if _norm_name(alias) == s:
                return dict(row), "scoped_alias"
    # 2) 同地核 + 同门粒度（同一作用域）
    key = alias_key(s)
    if key[0]:
        for row in inner:
            if alias_key(row.get("name")) == key:
                return dict(row), "scoped_alias_key"
            for alias in (row.get("aliases") or []):
                if alias_key(alias) == key:
                    return dict(row), "scoped_alias_key"
    # 3) 全树唯一后缀：候选名以请求名结尾（请求更短）才认。
    ext: list = []
    for row in nodes.values():
        rname = _norm_name((row or {}).get("name"))
        if not rname or rname == s:
            continue
        if rname.endswith(s) and len(rname) > len(s):
            ext.append(row)
    if len(ext) == 1:
        return dict(ext[0]), "suffix_unique"
    return {}, ""


def path_scope_plan(state, name, *, container="", current_id="",
                    pid_container="") -> dict:
    """(父节点, 名字) 作用域判定（只读）。

    返回 ``{enabled, scope_parent, scope_source, name_count, in_scope_id,
    decision(reuse/create), resolved_by, path, generic}``：
    · ``reuse`` = 作用域内命中（父相同/父链含当前节点），或同名唯一且非泛称；
    · ``create`` = 泛称跨作用域、同名多义、或全无候选 → 由调用方在
      container（或当前节点）下建点；
    · 开关 0 → ``enabled=False``、零读取。
    """
    out = {"enabled": False, "scope_parent": "", "scope_source": "",
           "name_count": 0, "in_scope_id": "", "decision": "",
           "resolved_by": "", "path": "", "generic": False}
    if not path_scoped_enabled():
        return out
    out["enabled"] = True
    s = _norm_name(name)
    out["generic"] = _generic_name(s)
    nodes = load_nodes(state)
    sp, src = path_scope_parent(state, container=container,
                                current_id=current_id,
                                pid_container=pid_container)
    out["scope_parent"], out["scope_source"] = sp, src
    if not s or s.lower() == "unknown":
        out["decision"] = "create"
        return out
    cands = [dict(row) for row in nodes.values()
             if _norm_name((row or {}).get("name")) == s
             and _text((row or {}).get("id"))]
    out["name_count"] = len(cands)
    if cands:
        for row in cands:
            if _in_scope(nodes, row, sp, current_id):
                out.update({"in_scope_id": _text(row.get("id")),
                            "decision": "reuse", "resolved_by": "path_name",
                            "path": node_path(nodes, row.get("id"))})
                return out
        if len(cands) == 1 and not out["generic"]:
            row = cands[0]
            out.update({"in_scope_id": _text(row.get("id")),
                        "decision": "reuse", "resolved_by": "name",
                        "path": node_path(nodes, row.get("id"))})
            return out
        # 泛称跨作用域 / 同名多义 → 不跨场景复用，新建同名子节点。
        out["decision"] = "create"
        return out
    row, by = _lookup_scoped(state, nodes, s, scope_parent=sp,
                             current_id=current_id)
    if row:
        out.update({"in_scope_id": _text(row.get("id")),
                    "decision": "reuse", "resolved_by": by,
                    "path": node_path(nodes, row.get("id"))})
        return out
    out["decision"] = "create"
    return out


def create_node(state, name, *, type="", parent_id="", aliases=None,
                evidence="", round_no=0, source=MODULE_NAME,
                kp_text="", request_text="", graph=None,
                create_kernel=None, current_id="", subplace=False,
                trace=None) -> dict:
    """建 Place 节点（开关开时 entity+本体行的唯一入口）。

    实体仍由 ``scene_graph.create_place_entity`` 内核创建（不复制第二套建法）。
    ``micro/threshold`` 必须挂父：``parent_id`` 缺失时只按名字面去尾找**已
    登记**父节点；仍没有 → 不建（``{}``）。类型/名字不合法 → ``{}``。
    ``current_id`` 只在缺失父级时供 ``scene_graph._infer_parent`` 推断
    （与 ``ensure_place`` 同一份父级规则；已显式给父的不受影响）；推断后
    仍无父的 ``room`` 若 ``current_id`` 指向有效已登记节点则强制挂当前
    （``site/region`` 可顶级；``threshold/micro`` 仍必须挂父）。
    ``subplace=True``：调用方已按「不能停留 + 无独立边界」判为
    附属位置，名字校验跳过（位置短语/带「的」的描述式地名不按独立场景命名）；
    只在 ``PLACE_SUBPLACE_BUILD=1`` 时生效，缺省调用逐字不变。
    """
    if not enabled():
        return {}
    if state is None:
        return {}
    s = _norm_name(name)
    if not s:
        return {}
    node_type = _norm_type(type, default="room")
    if node_type not in PLACE_TYPES:
        return {}
    reason = _validate_name(s, node_type)
    if reason and not (subplace and subplace_build_enabled()):
        return {}
    nodes = load_nodes(state)
    # 建点前先查**已登记精确同名**节点，命中即
    # 复用（不重复建点）。只认 canonical 精确名——别名/后缀归一会把「仓库门口」
    # 吞成父「仓库」（别名不回落父），粒度不能在这里被降级。
    for _row in nodes.values():
        if _norm_name((_row or {}).get("name")) != s:
            continue
        _hit = dict(_row)
        if not _text(_hit.get("id")):
            continue
        # 开关开时，同名但**不同父**的
        # 已登记节点不跨作用域复用（否则「门口」永远落到第一个门口）；只在
        # 同一父作用域（父相同/父链含当前节点）才复用。关态逐字同旧行为。
        if path_scoped_enabled():
            _want = _text(parent_id)
            if _want and not _in_scope(nodes, _hit, _want, current_id):
                continue
        _merge_row(state, place_id=_hit.get("id"), name=_hit.get("name"),
                   type=node_type, parent_id=_text(_hit.get("parent_id")),
                   aliases=aliases, evidence=evidence or kp_text,
                   round_no=round_no, source=source)
        _hit["resolved_by"] = "reuse_name"
        return _hit
    # 同址同名族 → 归一到已登记节点，
    # 不再建第二个节点。canonical 名不改（新名记为别名）；开关 0 → 首行返回、
    # 零读取。判不唯一 → 只记候选（trace），照旧新建。
    _alias = alias_merge_plan(state, s, parent_id=_text(parent_id), nodes=nodes)
    if _alias.get("merged"):
        _mid = _text(_alias.get("target_id"))
        _mtarget = dict(nodes.get(_mid) or {})
        if _mid and _mtarget:
            _mrow = _merge_row(
                state, place_id=_mid, name=_text(_mtarget.get("name")),
                type="", parent_id=_text(_mtarget.get("parent_id")),
                aliases=[s], evidence=evidence or kp_text,
                round_no=round_no, source=source)
            _hit = dict(_mrow or _mtarget)
            _hit.setdefault("id", _mid)
            _hit.setdefault("name", _text(_mtarget.get("name")))
            _hit.setdefault("parent_id", _text(_mtarget.get("parent_id")))
            _hit["resolved_by"] = "alias_merge_" + _text(_alias.get("rule"))
            _hit["alias_merge"] = dict(_alias)
            if callable(trace):
                trace(TRACE_ALIAS_MERGE,
                      f"round={_round_of(round_no)}「{s}」同址同名族归一到"
                      f"「{_text(_alias.get('target_name'))}」"
                      f"（rule={_text(_alias.get('rule'))}；"
                      f"parent={_text(parent_id) or '顶级'}）")
            return _hit
    if _alias.get("candidates") and callable(trace):
        trace(TRACE_ALIAS_CANDIDATE,
              f"round={_round_of(round_no)}「{s}」有 "
              f"{len(_alias.get('candidates') or [])} 个近名节点但判不唯一 → "
              f"只记候选、不合并（reason={_text(_alias.get('reason'))}；"
              f"parent={_text(parent_id) or '顶级'}）")
    if graph is None:
        try:
            graph = _sg().load_graph(state)
        except Exception:      # noqa: BLE001 - 图坏档按无图（仍可建无父 room）
            graph = {}
    pid_parent = _text(parent_id)
    # place 的父只能是 place——
    # 父被解析成非 place（item/npc/未知 id）→ 重挂最近的 place 祖先，找不到 →
    # 顶级；开关 0 → guard_parent 首行原样返回、零读取。
    if pid_parent:
        _guard = guard_parent(state, pid_parent, nodes=nodes)
        if _text(_guard.get("parent_id")) != pid_parent:
            if callable(trace):
                trace(TRACE_PARENT_NOT_PLACE,
                      f"round={_round_of(round_no)}「{s}」父 {pid_parent} 不是 "
                      f"place → 重挂 {_text(_guard.get('parent_id')) or '顶级'}"
                      f"（{_text(_guard.get('reason'))}）")
            pid_parent = _text(_guard.get("parent_id"))
    if pid_parent and pid_parent not in nodes:
        pid_parent = ""
    # 未显式给父 → 沿用 ensure_place 的父级
    # 推断（KP 所有格 / 字面前缀 / 门口类 / current 子地点）；只补空。
    if not pid_parent:
        try:
            pid_parent = _text(_sg()._infer_parent(
                state, graph, s, _text(current_id), kp_text))
        except Exception:      # noqa: BLE001 - 推断失败按无父
            pid_parent = ""
        if pid_parent and pid_parent not in nodes:
            pid_parent = ""
    # room 硬规则（anchor/local 第一切片）：父级推断后仍无父，且 current_id
    # 指向有效已登记节点 → 强制挂当前，防新 room 顶级飞升。site/region 可作
    # 新 anchor 不受限；threshold/micro 继续走下方「必须挂父」分支；已存在
    # 节点在同名复用/别名归一处已返回，不迁移。依据：分工原则（程序只判
    # 结构与已登记有效性）、逻辑锚（parent 结果可复算）、有序度（当前无效
    # 时保持原顶级行为，不抛）。
    if node_type == "room" and not pid_parent:
        _cid = _text(current_id)
        if _cid and _cid in nodes:
            pid_parent = _cid
    if node_type in NON_RESIDENT_TYPES and not pid_parent:
        pid_parent = _parent_from_name(state, s, nodes)
    if node_type in NON_RESIDENT_TYPES and not pid_parent:
        return {}
    kernel = create_kernel
    if kernel is None:
        try:
            kernel = _sg().create_place_entity
        except Exception:      # noqa: BLE001 - 取不到内核按不可建
            return {}
    try:
        hit = kernel(state, graph, s, _round_of(round_no), kp_text,
                     request_text, pid_parent, source,
                     allow_same_name=path_scoped_enabled())
    except TypeError:
        # 自定义 kernel（旧签名，无 allow_same_name）→ 逐字原调用。
        try:
            hit = kernel(state, graph, s, _round_of(round_no), kp_text,
                         request_text, pid_parent, source)
        except Exception:      # noqa: BLE001 - 建失败不抛（有序度）
            hit = {}
    except Exception:      # noqa: BLE001 - 建失败不抛（有序度）
        hit = {}
    if not isinstance(hit, dict) or not _text(hit.get("id")):
        return {}
    row = _merge_row(
        state, place_id=hit.get("id"), name=hit.get("name") or s,
        type=node_type,
        parent_id=_text(hit.get("parent_id")) or pid_parent,
        aliases=aliases, evidence=evidence or kp_text,
        round_no=round_no, source=source)
    if not row:
        return {}
    out = dict(row)
    out.update({"id": _text(hit.get("id")),
                "name": _text(hit.get("name")) or s,
                "parent_id": _text(hit.get("parent_id")) or pid_parent})
    # 同址同名族（合并/候选）判过时把方案带出报告面（只读）。
    if _alias.get("enabled") and _alias.get("judged"):
        out["alias_merge"] = dict(_alias)
    return out


# ============================================================
# 事件帧：解析 / gate / 应用
# ============================================================
def _lookup_by_name(nodes, name, *, scope_parent="", current_id="") -> tuple[dict, str]:
    """名字 → ``(row, resolved_by)``；只做字面（精确/别名/同地归一/后缀）。

    ``scope_parent`` / ``current_id`` 只在 ``PLACE_PATH_SCOPED=1`` 时生效：
    转到 ``_lookup_scoped``（别名/后缀只认同一父作用域）；缺省空 → 逐字现状。
    """
    s = _norm_name(name)
    if not s:
        return {}, ""
    if path_scoped_enabled() and (_text(scope_parent) or _text(current_id)):
        return _lookup_scoped(state_ref[0], nodes, s,
                              scope_parent=_text(scope_parent),
                              current_id=_text(current_id))
    # 1) canonical 精确
    for row in nodes.values():
        if _norm_name(row.get("name")) == s:
            return dict(row), "name"
    # 2) 已登记别名精确
    for row in nodes.values():
        for alias in (row.get("aliases") or []):
            if _norm_name(alias) == s:
                return dict(row), "alias"
    # 3) 同地别名归一（scene_graph 字面表：修饰/门粒度/同核后缀）
    try:
        hit = _sg().same_place_alias(state_ref[0], s, "")
    except Exception:      # noqa: BLE001 - 归一失败按未解析
        hit = {}
    canonical = _text((hit or {}).get("canonical"))
    if canonical:
        for row in nodes.values():
            if _norm_name(row.get("name")) == _norm_name(canonical):
                return dict(row), "alias"
    # 4) 本模块 alias_key（同核 + 同门粒度）
    key = alias_key(s)
    if key[0]:
        for row in nodes.values():
            if alias_key(row.get("name")) == key:
                return dict(row), "alias_key"
            for alias in (row.get("aliases") or []):
                if alias_key(alias) == key:
                    return dict(row), "alias_key"
    # 5) 既有字面后缀（码头 → 雾港码头）
    try:
        gran = _sg()._exact_granular(state_ref[0], s) or \
            _sg()._suffix_place(state_ref[0], s)
    except Exception:      # noqa: BLE001
        gran = {}
    gid = _text((gran or {}).get("id"))
    if gid and gid in nodes:
        return dict(nodes[gid]), "suffix"
    return {}, ""


# ``_lookup_by_name`` 需要 state 才能调 scene_graph 字面表；参数化太深，
# 用一次性上下文（单线程同步调用，finally 清理）。
state_ref: list = [None]


def resolve_place(state, target, current_id="", current_name="",
                  require_enabled: bool = True, container="",
                  pid_container="") -> dict:
    """事件帧 target → 已登记 Place；解析不到 → resolved=False（不写）。

    ``target`` 可为 dict（``place_id``/``name``/``type``）或字符串。
    · 有 ``place_id``：只认该 id；不存在 → ``unknown_place_id``（不回退名字，
      避免 id 写错时误写另一个同义节点）；
    · 无 id：精确名 → 别名 → 同地别名归一 → 后缀 → ``unknown_target``；
    · ``require_enabled=False`` = **只读判读**：跳过开关首行，
      其余逐字同；本函数只读，不写任何状态。
    · ``container`` / ``pid_container``：
      只在 ``PLACE_PATH_SCOPED=1`` 时参与作用域判定——先按
      ``(container, name)`` 精确找；找不到再按名字找，**同名唯一**才复用；
      泛称同名多义 → ``path_scope_new``（由 apply_write 在作用域父下建点）。
    """
    out = {
        "resolved": False, "reason": "", "place_id": "", "name": "",
        "type": "", "parent_id": "", "resident": False,
        "frame_type": "", "resolved_by": "", "same_as_current": False,
        "path": "", "path_scope": {},
    }
    if require_enabled and not enabled():
        out["reason"] = "disabled"
        return out
    if isinstance(target, dict):
        pid = _text(target.get("place_id") or target.get("id"))
        name = _text(target.get("name"))
        frame_type = _text(target.get("type"))
    else:
        pid = ""
        name = _text(target)
        frame_type = ""
    out["frame_type"] = frame_type
    nodes = load_nodes(state)
    row: dict = {}
    if pid:
        row = dict(nodes.get(pid) or {})
        if not row:
            out["reason"] = "unknown_place_id"
            return out
        out["resolved_by"] = "place_id"
    else:
        if not name or name.lower() == "unknown":
            out["reason"] = "unknown_target"
            return out
        if path_scoped_enabled():
            plan = path_scope_plan(state, name, container=container,
                                   current_id=current_id,
                                   pid_container=pid_container)
            out["path_scope"] = dict(plan)
            if plan.get("decision") == "reuse" and plan.get("in_scope_id"):
                row = dict(nodes.get(plan["in_scope_id"]) or {})
                out["resolved_by"] = _text(plan.get("resolved_by")) or "path_name"
            else:
                # 泛称跨作用域 / 同名多义 / 无候选 → 交给 apply_write 建点；
                # 建不出时仍是 unknown_target（不抛、不猜）。
                out["reason"] = ("path_scope_new"
                                 if plan.get("name_count") else "unknown_target")
                return out
            if not row:
                out["reason"] = "unknown_target"
                return out
        else:
            state_ref[0] = state
            try:
                row, by = _lookup_by_name(nodes, name)
            finally:
                state_ref[0] = None
            if not row:
                out["reason"] = "unknown_target"
                return out
            out["resolved_by"] = by or "name"
    out.update({
        "resolved": True, "reason": "resolved",
        "place_id": _text(row.get("id")), "name": _text(row.get("name")),
        "type": _node_type(row), "parent_id": _text(row.get("parent_id")),
        "resident": _resident(_node_type(row)),
        "path": node_path(nodes, row.get("id")),
    })
    # 同地（同 id 或同名字面/同别名核 + 同门粒度）；开关开时改按**路径**比：
    # 同名不同父不算同地（否则「门口」永远 no-op，跨场景分割失效）。
    cur_id = _text(current_id)
    cur_name = _text(current_name)
    if path_scoped_enabled():
        tgt_path = _text(out.get("path")) or _norm_name(out["name"])
        cur_path = ""
        if cur_id:
            cur_path = node_path(nodes, cur_id) \
                or _text((nodes.get(cur_id) or {}).get("name"))
        if not cur_path:
            cur_path = _norm_name(cur_name)
        out["same_as_current"] = bool(tgt_path and cur_path
                                      and tgt_path == cur_path)
    elif cur_id and out["place_id"] == cur_id:
        out["same_as_current"] = True
    elif cur_name:
        if _norm_name(cur_name) == _norm_name(out["name"]):
            out["same_as_current"] = True
        else:
            cur_key = alias_key(cur_name)
            tgt_key = alias_key(out["name"])
            if (cur_key[0] and cur_key[0] == tgt_key[0]
                    and cur_key[1] == tgt_key[1]):
                out["same_as_current"] = True
            if not out["same_as_current"]:
                # current 用别名/短称呼（如 clock=塔门口）时，按同一套字面
                # 解析回节点再比 id——同地 no-op 不靠 current 恰好是 canonical。
                state_ref[0] = state
                try:
                    cur_row, _cur_by = _lookup_by_name(nodes, cur_name)
                finally:
                    state_ref[0] = None
                if cur_row and _text(cur_row.get("id")) == out["place_id"]:
                    out["same_as_current"] = True
    return out


def check_gate(state, frame, *, current_id="", current_name="",
               require_enabled: bool = True) -> dict:
    """五条件 gate（只读）：返回 ``would_write`` + 逐条 ``checks`` + reason。

    ``require_enabled=False`` = **只读判读**：不要求
    ``PLACE_TREE_ENABLED=1``，但**只判不写**（不调 apply_frame/apply_write）。
    """
    out = {
        "would_write": False, "reason": "", "checks": {},
        "resolved": {}, "frame": {}, "current": {},
    }
    if require_enabled and not enabled():
        out["reason"] = "disabled"
        return out
    frame = frame if isinstance(frame, dict) else {}
    target = frame.get("target")
    resolved = resolve_place(state, target, current_id=current_id,
                             current_name=current_name,
                             require_enabled=require_enabled)
    out["resolved"] = dict(resolved)
    out["frame"] = {
        "pc_moved": _text(frame.get("pc_moved")),
        "actor": _text(frame.get("actor")),
        "result": _text(frame.get("result")),
        "target_name": _text((target or {}).get("name"))
        if isinstance(target, dict) else _text(target),
        "target_type": _text(resolved.get("frame_type")),
        "evidence": _clip(frame.get("evidence")),
    }
    out["current"] = {"id": _text(current_id), "name": _text(current_name)}
    frame_type = _text(resolved.get("frame_type"))
    node_type = _text(resolved.get("type"))
    if not frame_type and resolved.get("resolved"):
        # 只给 place_id 时用节点类型补（place 类 → "place"）。
        frame_type = "threshold" if node_type == "threshold" else "place"
    type_ok = (frame_type in FRAME_TARGET_TYPES
               and node_type in RESIDENT_TYPES + ("threshold",))
    checks = {
        "pc_moved": _text(frame.get("pc_moved")) == "yes",
        "actor_pc": _text(frame.get("actor")) == "pc",
        "result_success": _text(frame.get("result")) == "success",
        "target_type": bool(type_ok),
        "not_same_place": bool(resolved.get("resolved"))
        and not resolved.get("same_as_current"),
    }
    out["checks"] = checks
    if not checks["pc_moved"]:
        out["reason"] = "pc_moved_not_yes"
    elif not checks["actor_pc"]:
        out["reason"] = "actor_not_pc"
    elif not checks["result_success"]:
        out["reason"] = "result_not_success"
    elif not resolved.get("resolved"):
        out["reason"] = _text(resolved.get("reason")) or "unknown_target"
    elif not checks["target_type"]:
        out["reason"] = ("target_micro_not_resident"
                         if node_type == "micro"
                         else "target_type_not_writable")
    elif not checks["not_same_place"]:
        out["reason"] = "same_place"
    out["would_write"] = all(checks.values())
    if out["would_write"]:
        out["reason"] = "would_write"
    return out


def _save_last(state, report: dict) -> None:
    try:
        ensure_types(state)
        state.set_data(STATE_TYPE, LAST_KEY, dict(report), source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 报告落不下不影响写入
        pass


def apply_frame(state, round_no: int = 0, frame=None, *, kp_text="",
                player_input="", current_id="", current_name="",
                bus=None, save: bool = True) -> dict:
    """应用一帧：gate 五条件通过 → 经 ``scene_graph.apply_arrival_write`` 写。

    只应用，不抽帧、不建新 Place（target 必须已解析到已登记节点）；关态
    首行返回 disabled（零读取/零写入/零 trace）。
    """
    out = {
        "applied": False, "written": False, "reason": "",
        "round": _round_of(round_no), "target": "", "to": "", "to_id": "",
        "from": "", "from_id": "", "gate": {}, "write": {},
        "resolved_by": "", "current_name": "", "graph_saved": True,
    }
    if not enabled():
        out["reason"] = "disabled"
        return out
    r = _round_of(round_no)
    if state is None or r <= 0:
        out["reason"] = "bad_round"
        return out
    if not isinstance(frame, dict):
        out["reason"] = "bad_frame"
        return out

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, _clip(detail))
        except Exception:      # noqa: BLE001 - trace 面不影响判定
            pass

    try:
        graph = _sg().load_graph(state)
        cur_id = _text(current_id)
        cur_name = _text(current_name)
        if not cur_id and not cur_name:
            cur_id, cur_name = _sg().current_place(state, graph)
        gate = check_gate(state, frame, current_id=cur_id,
                          current_name=cur_name)
        out["gate"] = gate
        out["from"], out["from_id"] = cur_name, cur_id
        out["current_name"] = cur_name
        out["target"] = _text((gate.get("resolved") or {}).get("name"))
        out["resolved_by"] = _text((gate.get("resolved") or {}).get("resolved_by"))
        if not gate.get("would_write"):
            out["reason"] = gate.get("reason") or "no_write"
            ev = (TRACE_UNKNOWN if out["reason"].startswith("unknown")
                  or out["reason"] == "target_micro_not_resident"
                  else TRACE_REJECT)
            trace(ev, f"round={r} 帧不写（{out['reason']}）"
                      f" target=「{out['target'] or _clip(frame.get('target'))}」")
            if save:
                _save_last(state, {
                    "round": r, "applied": False, "reason": out["reason"],
                    "gate": gate, "frame": gate.get("frame") or {},
                })
            return out
        target_name = _text((gate.get("resolved") or {}).get("name"))
        evidence = _text(frame.get("evidence"))
        trace(TRACE_FRAME,
              f"round={r} gate 通过：{cur_name} → {target_name}"
              f"（{_text(frame.get('pc_moved'))}/{_text(frame.get('actor'))}/"
              f"{_text(frame.get('result'))}；"
              f"type={gate.get('resolved', {}).get('type')}）")
        write = _sg().apply_arrival_write(
            state, graph, round_no=r, from_id=cur_id, from_name=cur_name,
            target=target_name, kp_text=kp_text, player_input=player_input,
            arrival_kind="event_frame", arrival_detail=evidence,
            source=MODULE_NAME, trace=trace)
        out["graph_saved"] = bool(_sg().save_graph(state, graph))
        out["write"] = dict(write)
        out["to"] = _text(write.get("to"))
        out["to_id"] = _text(write.get("to_id"))
        out["written"] = bool(write.get("written"))
        out["applied"] = bool(write.get("written"))
        out["reason"] = _text(write.get("reason")) or (
            "updated" if write.get("written") else "write_skipped")
        if write.get("written"):
            trace(TRACE_WRITE,
                  f"round={r} 写地点：「{cur_name}」→「{out['to']}」"
                  f"（to_id={out['to_id']}；resolved_by={out['resolved_by']}）")
        if save:
            _save_last(state, {
                "round": r, "applied": out["applied"],
                "reason": out["reason"], "gate": gate,
                "frame": gate.get("frame") or {},
                "write": out["write"],
                "from": cur_name, "from_id": cur_id,
                "to": out["to"], "to_id": out["to_id"],
            })
        return out
    except Exception as e:      # noqa: BLE001 - 帧旁路不阻断本轮（有序度）
        out["reason"] = f"exception:{type(e).__name__}"
        trace(TRACE_WARN, f"round={r} place_tree 帧应用异常"
                          f"（{type(e).__name__}: {e}），本轮跳过")
        return out


def _target_parts(target) -> tuple[str, str, str]:
    """target（dict/str）→ ``(place_id, name, frame_type)``；只字面取。"""
    if isinstance(target, dict):
        return (_text(target.get("place_id") or target.get("id")),
                _text(target.get("name")), _text(target.get("type")))
    return "", _text(target), ""


def apply_write(state, graph=None, *, round_no: int = 0, target=None,
                from_id="", from_name="", kp_text="", player_input="",
                via_noun="", marker_text="", arrival_kind="",
                arrival_detail="", object_pc: bool = False,
                microplace: bool = False, microplace_word="",
                microplace_target="", threshold: bool = False,
                from_scene="", to_scene="", passage=None,
                crossed_scene_boundary=None,
                container="", alias_resolved=None, verifier_evidence="",
                rule_target="", place_type="", require_place_type: bool = False,
                source=MODULE_NAME, trace=None) -> dict:
    """verifier ``would_write`` 后的地点应用（开关开时唯一入口）。

    · ``target.place_id`` 优先（坏 id → unknown_place_id，不回退名字）；
    · 无 id → 按名/别名/同地归一/后缀解析到已登记节点 → 用 canonical 名/ id；
    · 解析不到但名字合法 → ``create_node`` 建 1 个节点（父由
      ``_infer_parent`` 推）→ 再应用；建不出（坏名/无父 micro/threshold）→
      ``unknown_target`` 不写；
    · micro 节点不驻留 → 不写；threshold 可写但不建边；同地 → no-op；
    · 全程只调一次 ``scene_graph.apply_arrival_write``（不双写、每轮 ≤1）。
    本函数只做解析/建点/应用，不判叙事（语义仍由 verifier gate 决定）。

    · 解析/建点后把 ``to_id`` 作为 ``target_id`` 传给写入原语——原语不再按名
      二次解析（同一轮二次建点的入口就在这里被掐掉）；
    · 节点类型取**细类型优先**：``place_type``（micro/threshold/room…）先于
      粗粒度 ``frame_type``（``frame_type="place"`` 只落 room，不能遮蔽
      micro/threshold）；``microplace=True`` 时类型落 micro 并走
      ``target_micro_not_resident`` 不写（micro 不驻留）；
    · ``require_place_type=True``（verifier 写入臂）：新建前要求细类型
      明确为 region/site/room/threshold；空/``unknown``/``not_place`` →
      不写（``place_type_required`` / ``place_type_not_place``），不再默认
      resident room；micro 仍走 ``target_micro_not_resident``；已有节点
      复用不受此闸影响。默认 ``False`` 保持原调用逐项不变；
    · ``threshold=True`` 时新节点类型直接落 ``threshold``（「target.type=
      threshold 写 threshold」），不再靠名字后缀猜；threshold 非 resident；
    · 帧字段 ``from_scene`` / ``to_scene`` / ``passage`` /
      ``crossed_scene_boundary`` 透传给 Transfer（场景边界/通道归属）。

    · ``PLACE_PARENT_CONTAINMENT_ONLY=1`` 时新节点挂父顺序 =
      container（能解析到已登记节点）→ 现有字面证据（子名含父名 / X门口 /
      通道 owner）→ 顶级；**禁止默认挂当前节点**；
    · 本轮由 entity_scan 先建、父为空的节点（AI parent_text 被包含闸砍掉的
      情况）也按 container 挂回；旧轮节点不动。
    """
    out = {
        "written": False, "reason": "", "to": "", "to_id": "",
        "from": _text(from_name), "from_id": _text(from_id),
        "via": "", "portal_created": "", "fallback": False,
        "created_place": False, "clock_before": "", "clock_after": "",
        "resolved": False, "resolved_by": "", "node_type": "",
        "parent_id": "", "parent_reparented": "", "parent_container": "",
        "target": "",
        "write": {}, "graph_saved": True,
        "idempotent": False,
        "subplace": {}, "subplace_parent_fallback": False,
        "path": "", "path_scope": {},
        # 地点层收口三条（只读投影，不改写判）：
        # alias_merge = 别名归一方案（merged/rule/target）；parent_not_place =
        # 父边类型校验结果；scene_ancestor = 兜底父实际取到的场景级祖先。
        "alias_merge": {}, "parent_not_place": {}, "scene_ancestor": {},
        "parent_by_current": False, "parent_by_current_miss": "",
        "parent_by_current_depth": 0,
        # 本轮 entity_scan 新建、父空 → 挂当前节点的节点（扩面；只读投影，
        # 不改写判）。
        "parent_by_current_created": [],
        "parent_by_current_created_left": [],
    }
    if not enabled():
        out["reason"] = "disabled"
        return out
    r = _round_of(round_no)
    if state is None or r <= 0:
        out["reason"] = "bad_round"
        return out
    pid, name, frame_type = _target_parts(target)
    name = _norm_name(name)
    out["target"] = name
    try:
        if graph is None:
            graph = _sg().load_graph(state)
    except Exception as e:      # noqa: BLE001 - 图坏档不写
        out["reason"] = f"no_graph:{type(e).__name__}"
        return out
    try:
        # 幂等：直调本函数（不经模块钩子）时也保证 graph/transfers 可落。
        _sg().ensure_types(state)
    except Exception:      # noqa: BLE001 - 注册失败不改变解析/写判
        pass
    # 同 round 已写 → 只报告，**不再解析/建点**
    # （否则二次调用会在建点内核里留下一个未被 clock 引用的孤儿节点）。
    _prev_write = _sg()._same_round_write(state, graph, r)
    if _prev_write:
        out.update({
            "reason": "round_idempotent", "idempotent": True,
            "resolved": bool(_text(_prev_write.get("to_id"))),
            "to": _text(_prev_write.get("to")),
            "to_id": _text(_prev_write.get("to_id")),
            "resolved_by": "idempotent",
            "write": {"reason": "round_idempotent", "idempotent": True},
        })
        return out
    from_id = _text(from_id)
    from_name = _text(from_name)
    path_scoped = path_scoped_enabled()
    # 开关开时「我是谁」按 ``graph.placement``（id）取，不按 clock 裸名——
    # 同名多义（门口）时后者解析不到唯一节点，
    # 作用域与写入都会落到错的场景。
    if path_scoped:
        _gpid = _text((graph or {}).get("placement"))
        _gnodes = load_nodes(state)
        if _gpid and _gpid in _gnodes:
            from_id = _gpid
            from_name = _text(_gnodes[_gpid].get("name")) or from_name
            out["from"], out["from_id"] = from_name, from_id
    # container 只在 PLACE_PARENT_CONTAINMENT_ONLY=1 时参与挂父；解析不到 =
    # 没有（退回字面证据），不建父、不猜。按路径作用域同样需要解析 container
    # 定作用域父（只做解析，不改变「挂父只按包含」那条判据）。
    pid_container = ""
    if _text(container) and (path_scoped
                             or _sg().placetree_containment_only()):
        pid_container = _resolve_container_parent(state, container)
    out["parent_container"] = pid_container
    # PBC 扩面——先扫「本轮 entity_scan 新建、父空」的地点节点挂当前节点，
    # 不只写目标。关态（PBC=0 / PLACE_TREE=0）函数首行返回
    # （零读取/零写入）。
    try:
        _pbc_created = reparent_created_places_to_current(
            state, graph, r, current_id=from_id, trace=trace)
    except Exception:      # noqa: BLE001 - 扩面失败不影响本写（有序度）
        _pbc_created = {}
    out["parent_by_current_created"] = list(
        _pbc_created.get("reparented") or [])
    out["parent_by_current_created_left"] = list(
        _pbc_created.get("left") or [])
    resolved = resolve_place(
        state, {"place_id": pid, "name": name, "type": frame_type},
        current_id=from_id, current_name=from_name,
        container=container, pid_container=pid_container)
    out["resolved_by"] = _text(resolved.get("resolved_by"))
    out["path_scope"] = dict(resolved.get("path_scope") or {})
    created = False
    if resolved.get("resolved"):
        node_type = _node_type(resolved)
        # 显性 microplace / place_type=micro 优先于解析到的节点类型：
        # micro 不驻留 → 不写（不把父地点/既有 room 当 micro 写）。
        if microplace or _norm_type(place_type) == "micro":
            out["reason"] = "target_micro_not_resident"
            out["node_type"] = "micro"
            return out
        if node_type == "micro":
            out["reason"] = "target_micro_not_resident"
            out["node_type"] = node_type
            return out
        if resolved.get("same_as_current"):
            out["reason"] = "same_place"
            out["node_type"] = node_type
            return out
        to_name = _text(resolved.get("name"))
        to_id = _text(resolved.get("place_id"))
        # 本轮由 entity_scan 先建、父被包含闸砍成顶级（或父非 container）的
        # 节点 → 按 AI 答的 container 挂回。只动**本轮新建**（旧轮树本轮不修）。
        if pid_container and to_id and to_id != pid_container:
            _created = 0
            try:
                _created = int((state.get_entity(to_id) or {}).get(
                    "created_round") or 0)
            except Exception:      # noqa: BLE001 - 只读防呆
                _created = 0
            if _created == r:
                _new_parent = _reparent_to_container(
                    state, graph, to_id, pid_container)
                if _new_parent:
                    out["parent_reparented"] = _new_parent
                    if callable(trace):
                        trace(TRACE_WRITE,
                              f"round={r} 节点「{to_name}」按 container 挂父"
                              f"（parent={_new_parent}）")
        # container / 字面父都没有时，本轮新建（含 entity_scan 本轮先建）且父仍为空
        # 的节点 → 挂当前节点；深度 >4 或当前节点不可用 → 保持顶级并留痕。
        # 旧轮节点不动。
        if (parent_by_current_enabled() and to_id
                and not _text(out.get("parent_reparented"))
                and not _text(resolved.get("parent_id"))
                and to_id != from_id):
            _created = 0
            try:
                _created = int((state.get_entity(to_id) or {}).get(
                    "created_round") or 0)
            except Exception:      # noqa: BLE001 - 只读防呆
                _created = 0
            if _created == r:
                _pbc = parent_by_current_plan(state, from_id)
                out["parent_by_current_depth"] = int(_pbc.get("depth") or 0)
                if parent_scene_ancestor_enabled():
                    out["scene_ancestor"] = dict(_pbc)
                if _pbc.get("used"):
                    _new_parent = _reparent_to_container(
                        state, graph, to_id,
                        _text(_pbc.get("parent_id")) or from_id)
                    if _new_parent:
                        out["parent_reparented"] = _new_parent
                        out["parent_by_current"] = True
                        if callable(trace):
                            trace(TRACE_PARENT_BY_CURRENT,
                                  f"round={r} 本轮新建节点「{to_name}」"
                                  f"无 container/字面父 → 挂当前节点"
                                  f"（parent={_new_parent}）")
                            if _text(_pbc.get("scene_ancestor")) \
                                    and _text(_pbc.get("scene_ancestor")) != from_id:
                                trace(TRACE_SCENE_ANCESTOR,
                                      f"round={r} 本轮新建节点「{to_name}」"
                                      f"兜底父改取最近场景级祖先"
                                      f"（current={from_id} → "
                                      f"parent={_new_parent}；跳过="
                                      f"{'、'.join(_pbc.get('skipped') or []) or '无'}）")
                elif _text(_pbc.get("miss")):
                    out["parent_by_current_miss"] = _text(_pbc.get("miss"))
                    if callable(trace):
                        trace(TRACE_PARENT_BY_CURRENT_MISS,
                              f"round={r} 本轮新建节点「{to_name}」挂当前节点"
                              f"不可用（{_pbc.get('miss')}；当前深度="
                              f"{_pbc.get('depth')}）→ 保持顶级")
                        if _text(_pbc.get("miss")) == "no_scene_ancestor":
                            trace(TRACE_SCENE_ANCESTOR_MISS,
                                  f"round={r} 本轮新建节点「{to_name}」全链都是"
                                  f"微地点（跳过="
                                  f"{'、'.join(_pbc.get('skipped') or []) or '无'}）"
                                  f"→ 顶级")
    else:
        # 有 id 只认 id（坏 place_id → unknown/no_write）。
        if pid:
            out["reason"] = _text(resolved.get("reason")) or "unknown_place_id"
            return out
        if not name or name.lower() == "unknown":
            out["reason"] = "unknown_target"
            return out
        # 细类型优先：显式 ``place_type`` 先于粗粒度 ``frame_type``
        # （``frame_type="place"`` 只是帧的粗说法，不能遮蔽 micro/threshold；
        #  空/未知 place_type 才回落到 frame_type，缺省仍 room）。
        node_type = _norm_type(place_type) or _norm_type(
            frame_type, default="room")
        # gate 判为 microplace（微地点非驻留）→ 节点类型直接落 micro，
        # 走 target_micro_not_resident 不写；不再被 frame_type=place 遮蔽。
        if microplace:
            node_type = "micro"
        # gate 判为 threshold（人停在门口/门没进去）→ 节点类型直接
        # 落 threshold，不再靠名字后缀猜（「后门」这类门本身名也可以当 threshold）。
        if threshold and node_type not in NON_RESIDENT_TYPES:
            node_type = "threshold"
        if node_type == "micro":
            out["reason"] = "target_micro_not_resident"
            out["node_type"] = node_type
            return out
        # verifier 共享类型闸（只挡**新建前**；既有节点已在上面 resolved 分支
        # 复用，不受影响）：空/unknown/not_place 不再默认为 resident room。
        if require_place_type:
            raw_pt = _text(place_type).lower()
            if raw_pt not in RESIDENT_TYPES + ("threshold",):
                if raw_pt == "not_place":
                    out["reason"] = "place_type_not_place"
                elif raw_pt in ("", "unknown"):
                    out["reason"] = "place_type_required"
                else:
                    out["reason"] = "place_type_invalid"
                out["node_type"] = raw_pt or "unknown"
                return out
        # 门口/门边/门前是边界：节点落 threshold（不驻留、不建边）。
        try:
            doors = tuple(_sg().APPROACH_SUFFIXES)
        except Exception:      # noqa: BLE001 - 字面表取不到按原类型
            doors = ("门口", "门边", "门前")
        if any(name.endswith(sfx) for sfx in doors):
            node_type = "threshold"
        # 开关开时，附属位置按 container → 字面基名 → 当前节点 落档；关态
        # subplace_plan 首行返回 judged=False（零读取），
        # 逐项回到下面的原父解析。
        subplace = subplace_plan(state, name, container=container,
                                 current_id=from_id,
                                 pid_container=pid_container)
        if subplace.get("judged"):
            out["subplace"] = dict(subplace)
            pid_parent = _text(subplace.get("parent_id"))
            _sub_src = _text(subplace.get("parent_source"))
            out["subplace_parent_fallback"] = _sub_src in ("fallback",
                                                           "fallback_scene")
            if _sub_src == "fallback_scene":
                out["scene_ancestor"] = dict(subplace)
            if out["subplace_parent_fallback"] and callable(trace):
                if _sub_src == "fallback_scene":
                    trace(TRACE_SCENE_ANCESTOR,
                          f"round={r} 附属位置「{name}」字面/container 都判不出"
                          f"父 → 兜底父改取最近场景级祖先（{pid_parent or '顶级'}；"
                          f"跳过="
                          f"{'、'.join(subplace.get('skipped') or []) or '无'}）")
                    if not pid_parent:
                        trace(TRACE_SCENE_ANCESTOR_MISS,
                              f"round={r} 附属位置「{name}」全链都是微地点 → 顶级")
                else:
                    trace(TRACE_SUBPLACE_FALLBACK,
                          f"round={r} 附属位置「{name}」字面/container 都判不出"
                          f"父，挂当前节点（{pid_parent or '无'}）")
            # 附属位置「不能停留 + 无独立边界」→ 字面/位置判出的
            # 附属节点落 threshold（可写但不驻留、不建边）；只由 container
            # 判出的完整场景（如「塔底的圆厅」）保留原类型。
            if subplace.get("suffix") or subplace.get("reason"):
                if node_type not in NON_RESIDENT_TYPES:
                    node_type = "threshold"
        else:
            # 挂父顺序：container（已登记）→ 字面证据 → 顶级。
            # container 优先；解析不到时退回原有字面推断，不默认挂当前。
            pid_parent = pid_container
            if not pid_parent:
                try:
                    pid_parent = _text(_sg()._infer_parent(
                        state, graph, name, from_id, kp_text))
                except Exception:      # noqa: BLE001 - 推断失败按无父
                    pid_parent = ""
            # 步骤 1（PLACE_PARENT_CONTAINMENT_ONLY，缺省关）：字面推不出
            # 父时，**通道归属**（door/stair 的 owner_scene）是第二个可证包含来源：
            # 门口/台阶挂在它所属的场景下。两者都答不出 → 顶级（pid_parent=""）。
            if not pid_parent and isinstance(passage, dict):
                try:
                    if _sg().placetree_containment_only():
                        _owner = _text(passage.get("owner_scene"))
                        if _owner:
                            _hit = (_sg()._exact_granular(state, _owner)
                                    or _sg()._exact_place(state, _owner))
                            _oid = _text((_hit or {}).get("id"))
                            if _oid:
                                pid_parent = _oid
                except Exception:      # noqa: BLE001 - 归属取不到按无父
                    pass
        # 开关开时，判为「新建同名子节点」
        # （泛称跨作用域 / 同名多义）→ 父必须落在作用域父（container → 当前
        # 节点）；全无候选的新名字仍走原父解析（不改普通建点的父级推断）。
        if path_scoped:
            _ps = out.get("path_scope") or {}
            _sp_parent = _text(_ps.get("scope_parent"))
            _cnt = 0
            try:
                _cnt = int(_ps.get("name_count") or 0)
            except (TypeError, ValueError):
                _cnt = 0
            if _sp_parent and _text(_ps.get("decision")) == "create" \
                    and (_cnt > 1 or bool(_ps.get("generic"))):
                pid_parent = _sp_parent
        # container → 字面基名 → 当前节点
        # → 顶级（仅全不可用）。只在 ①② 都判不出父时用当前节点；深度 >4 /
        # 当前节点不可用 → 顶级并留痕。关态零读取（plan 首行返回）。
        if not pid_parent:
            _pbc = parent_by_current_plan(state, from_id)
            out["parent_by_current_depth"] = int(_pbc.get("depth") or 0)
            if parent_scene_ancestor_enabled():
                out["scene_ancestor"] = dict(_pbc)
            if _pbc.get("used"):
                pid_parent = _text(_pbc.get("parent_id")) \
                    or _text(_pbc.get("current_id"))
                out["parent_by_current"] = True
                if callable(trace):
                    trace(TRACE_PARENT_BY_CURRENT,
                          f"round={r} 新地点「{name}」无 container/字面父 → "
                          f"挂当前节点（parent={pid_parent}）")
                    if _text(_pbc.get("scene_ancestor")) \
                            and _text(_pbc.get("scene_ancestor")) != from_id:
                        trace(TRACE_SCENE_ANCESTOR,
                              f"round={r}「{name}」兜底父改取最近场景级祖先"
                              f"（current={from_id} → parent={pid_parent}；"
                              f"跳过="
                              f"{'、'.join(_pbc.get('skipped') or []) or '无'}）")
            elif _text(_pbc.get("miss")):
                out["parent_by_current_miss"] = _text(_pbc.get("miss"))
                if callable(trace):
                    trace(TRACE_PARENT_BY_CURRENT_MISS,
                          f"round={r} 新地点「{name}」挂当前节点不可用"
                          f"（{_pbc.get('miss')}；当前深度={_pbc.get('depth')}）"
                          f" → 顶级")
                    if _text(_pbc.get("miss")) == "no_scene_ancestor":
                        trace(TRACE_SCENE_ANCESTOR_MISS,
                              f"round={r} 新地点「{name}」全链都是微地点"
                              f"（跳过="
                              f"{'、'.join(_pbc.get('skipped') or []) or '无'}）"
                              f"→ 顶级")
        # 附属位置：已存在 canonical 同名节点 → 复用（沿用「同名 Place 0」；
        # 父不同只留 trace，不新建第二个同名节点），不重复建点。
        node: dict = {}
        if subplace.get("judged"):
            _existing = _find_node_by_name(load_nodes(state), name)
            # 开关开时**不同父**的同名节点不跨作用域复用（否则「门口」永远落到第一个
            # 门口）；记 trace 后走新建同名子节点。父不同时不做同名复用，
            # 只在作用域内找。
            if _existing and path_scoped:
                _all_nodes = load_nodes(state)
                if not _in_scope(_all_nodes, _existing,
                                 _text(pid_parent), from_id):
                    out["path_scope"]["reuse_blocked_id"] = _text(
                        _existing.get("id"))
                    out["path_scope"]["reuse_blocked_parent"] = _text(
                        _existing.get("parent_id"))
                    if callable(trace):
                        trace(TRACE_PATH_SCOPE,
                              f"round={r}「{name}」已有同名节点"
                              f"（父={_text(_existing.get('parent_id')) or '无'}）"
                              f"不在本作用域 → 不复用，新建同名子节点")
                    _existing = {}
            if _existing:
                if _node_type(_existing) == "micro":
                    out["reason"] = "target_micro_not_resident"
                    out["node_type"] = "micro"
                    return out
                node = dict(_existing)
                node["resolved_by"] = "reuse_subplace"
                out["subplace"]["reused"] = True
                _ex_parent = _text(node.get("parent_id"))
                if _ex_parent != _text(pid_parent):
                    out["subplace"]["parent_mismatch"] = True
                    out["subplace"]["existing_parent"] = _ex_parent
                    if callable(trace):
                        trace(TRACE_SUBPLACE_MISMATCH,
                              f"round={r} 附属位置「{name}」已有同名节点"
                              f"（父={_ex_parent or '无'}），按同名复用；"
                              f"本次算出的父={_text(pid_parent) or '无'}")
        if not node:
            node = create_node(
                state, name, type=node_type, parent_id=pid_parent,
                evidence=kp_text, round_no=r, source=source, kp_text=kp_text,
                request_text=player_input, graph=graph, current_id=from_id,
                subplace=bool(subplace.get("judged")), trace=trace)
        if not isinstance(node, dict) or not _text(node.get("id")):
            out["reason"] = "unknown_target"
            out["node_type"] = node_type
            return out
        created = True
        to_name = _text(node.get("name")) or name
        to_id = _text(node.get("id"))
        node_type = _node_type(node)
        # 归一到既有节点时把方案带进报告（只读投影）。
        if isinstance(node.get("alias_merge"), dict):
            out["alias_merge"] = dict(node.get("alias_merge") or {})
        resolved = {"resolved": True, "reason": "resolved",
                    "place_id": to_id, "name": to_name, "type": node_type,
                    "parent_id": _text(node.get("parent_id")),
                    "resolved_by": (_text(node.get("resolved_by"))
                                    or "created"),
                    "same_as_current": False}
        _resolved_by = _text(node.get("resolved_by"))
        # 别名归一不是新建（目标节点已存在，只补别名）。
        created = (_resolved_by not in ("reuse_name", "reuse_subplace")
                   and not _resolved_by.startswith("alias_merge_"))
    # 报告里一律给树路径
    # （`海边灯塔 / 门口`），不只有裸名；关态同样补（只读投影，不改行为）。
    out["path"] = node_path(load_nodes(state), to_id)
    out.update({
        "resolved": True,
        "resolved_by": _text(resolved.get("resolved_by"))
        or out["resolved_by"],
        "node_type": node_type,
        "parent_id": (_text(out.get("parent_reparented"))
                      or _text(resolved.get("parent_id"))),
        "to": to_name, "to_id": to_id,
        "target": to_name or out["target"],
    })
    threshold = bool(threshold or node_type == "threshold")
    try:
        write = _sg().apply_arrival_write(
            state, graph, round_no=r, from_id=from_id, from_name=from_name,
            target=to_name, target_id=to_id, kp_text=kp_text,
            marker_text=_text(marker_text),
            via_noun=_text(via_noun), player_input=player_input,
            arrival_kind=_text(arrival_kind),
            arrival_detail=_text(arrival_detail), object_pc=bool(object_pc),
            microplace=bool(microplace),
            microplace_word=_text(microplace_word),
            microplace_target=_text(microplace_target),
            threshold=threshold,
            from_scene=from_scene, to_scene=to_scene,
            passage=passage, crossed_scene_boundary=crossed_scene_boundary,
            alias_resolved=dict(alias_resolved or {}),
            verifier_evidence=_text(verifier_evidence),
            rule_target=_text(rule_target),
            source=_text(source) or MODULE_NAME, trace=trace)
    except Exception as e:      # noqa: BLE001 - 写入原语异常不阻断本轮
        out["reason"] = f"write_exception:{type(e).__name__}"
        return out
    try:
        out["graph_saved"] = bool(_sg().save_graph(state, graph))
    except Exception:      # noqa: BLE001 - 图落不下不改变写判
        out["graph_saved"] = False
    if not isinstance(write, dict):
        out["reason"] = "bad_write_result"
        return out
    out["write"] = dict(write)
    for key in ("written", "reason", "to", "to_id", "via", "portal_created",
                "fallback", "clock_before", "clock_after"):
        if key in write:
            out[key] = write[key]
    # 本函数建的点在 apply_arrival_write 里已是「已登记」，created_place
    # 由本函数补记（真正新建发生在本次调用内）。
    out["created_place"] = bool(created or write.get("created_place"))
    if created and callable(trace):
        trace(TRACE_WRITE,
              f"round={r} 新建 Place「{to_name}」（id={to_id}；"
              f"type={node_type}；parent={out['parent_id'] or '无'}；"
              f"source={_text(source) or MODULE_NAME}）")
    _save_last(state, {
        "round": r, "kind": "verifier_write",
        "resolved": bool(out["resolved"]),
        "resolved_by": out["resolved_by"],
        "created_place": bool(created),
        "node_type": node_type, "parent_id": out["parent_id"],
        "from": from_name, "from_id": from_id,
        "to": out["to"], "to_id": out["to_id"],
        "written": bool(out["written"]), "reason": out["reason"],
        "subplace": dict(out.get("subplace") or {}),
        "path": out.get("path") or "",
        "path_scope": dict(out.get("path_scope") or {}),
        "write": out["write"],
    })
    return out


def apply_frames(state, round_no: int = 0, frames=None, *, kp_text="",
                 player_input="", current_id="", current_name="",
                 bus=None, save: bool = True) -> dict:
    """应用一轮的帧列表：**只应用第一帧通过 gate 的帧**（每轮 ≤1 写）。

    返回 ``{applied, written, reason, frame, frames, skipped}``；未通过/后续
    帧只记 ``skipped``（reason 逐帧可复算），不重复写。
    """
    out = {"applied": False, "written": False, "reason": "",
           "frame": {}, "frames": 0, "skipped": []}
    if not enabled():
        out["reason"] = "disabled"
        return out
    rows = list(frames or [])
    out["frames"] = len(rows)
    if not rows:
        out["reason"] = "no_frames"
        return out
    cur_id, cur_name = _text(current_id), _text(current_name)
    for idx, frame in enumerate(rows):
        rep = apply_frame(state, round_no, frame, kp_text=kp_text,
                          player_input=player_input, current_id=cur_id,
                          current_name=cur_name, bus=bus, save=False)
        if rep.get("written"):
            out.update({"applied": True, "written": True,
                        "reason": rep.get("reason"),
                        "frame": frame, "write": rep})
            for rest in rows[idx + 1:]:
                out["skipped"].append({"gate": "not_applied",
                                       "reason": "one_write_per_round"})
            if save:
                _save_last(state, {
                    "round": _round_of(round_no), "applied": True,
                    "reason": out.get("reason"),
                    "gate": rep.get("gate") or {},
                    "frame": rep.get("gate", {}).get("frame") or {},
                    "write": rep.get("write") or {},
                    "frames": len(rows),
                    "skipped": out["skipped"],
                })
            return out
        out["skipped"].append({"gate": rep.get("gate") or {},
                               "reason": rep.get("reason")})
    out["reason"] = "no_frame_passed"
    if save:
        _save_last(state, {
            "round": _round_of(round_no), "applied": False,
            "reason": out["reason"], "frames": len(rows),
            "skipped": out["skipped"],
        })
    return out
