# -*- coding: utf-8 -*-
"""P1 结构邻域：从「当前场景 + PC」出发的局部结构短块（state 层用）
====================================================================
背景
----
KP 每轮只看到事实清单四项（时间/地点/身边/随身）；实体表里的结构（谁在
当前场景、场景里有什么、什么挂在谁身上、PC 随身带什么）分散在实体坐标里，
对 KP 不可见。本模块把这些**程序已知的客观结构**投影成一条短块，交给
game_loop 作为 state 层一条注入；它只补「局部结构」，不替代事实清单、
不产叙事、不做判断。

输出
----
``build_neighborhood(state) -> str``，形如::

    【场景】海鸥旅社
    【在场】托马斯·格林、木桌、旧怀表
    【随身】铜钥匙、灯室记录簿
    【结构关系】林远 在 海鸥旅社；海鸥旅社 含 托马斯·格林、木桌、旧怀表；托马斯·格林 含 旧怀表；林远 持 铜钥匙、灯室记录簿

规则（约定 §一）
-----------------
· 种子：当前场景 + PC。当前场景统一返回 ``(scene_id, scene_name)``，三级只读回退
  （2026-12-12 约定 §一）：
  ① ``scene_graph.graph.placement``（图存在时优先，不改既有行为）；
  ② 无图 → ``clock.now.place``（time_flow 地点行，与 fact_sheet 同源；能对上
     place 实体/地点行的 id 或名字就换成 id 且名字取该地点名，对不上就把地名
     同时当 id 与名字（不猜别处））；
  ③ 再无 → PC 实体 ``placement.scene_id``（既有坐标）；
  ④ 全无 → ("", "")（不注空标题）；
· 在场匹配（2026-12-12 约定 §一.3）：实体坐标 ``placement.scene_id`` 与
  当前场景 **id 相等**、**等于当前地名**、或落在**当前场景家族**（当前节点 +
  沿既有 ``parent_id`` 上溯的祖先，最多 3 节点；家族内外名都算）即为在场——
  同一地点在不同登记方式（id / 名字 / 子场景与父地点）下口径一致；
  ``placement.owner_kind == "holder"`` 的实体**不算在场**（持有是「随身」，由
  【随身】段承载），既不进【在场】也不进【结构关系】的挂靠边——哪怕旧档还留着
  scene_id；只读 placement.owner_kind，不写回、不迁移、不判持有人身份；
  【在场】只由世界坐标/当前场景决定（placement.scene_id 命中当前场景或家族）。
  不读 ``npc_location.status`` 做在场过滤——那是 PC 位置账本/认知（unknown /
  nearby 是玩家视角），不是世界在场事实；KP 邻域按世界视角投影，只读不写回、
  不迁移、不补造记录；
· 结构关系：``at``（实体坐标 scene_id 命中当前场景或场景家族）、``contains``
  （场景/父实体含实体，读既有 placement.parent_id）、``owns``（PC core.possessions）；
· 只读 StateStore 公开读口（list_entities / get_data），不扫正文、不调模型、
  不写状态、不 append_event、不建实体；
· 排序只用既有 ``entity.data.placement.importance``（major > minor > ambient），
  不引入 depth / salience 新字段；
· 整块 ≤800 字；无场景 / 无实体 / 坏档 → 空串（不注空标题、不抛异常）；
· 不 import ``coc`` / ``main``（engine 层不得反向依赖 coc；名字投影复用
  ``engine.entity_names``，与事实清单同口径）。

宪法依据
--------
· 分工原则：程序管客观是否——本模块只把已登记的坐标/物品栏读出来，
  「谁重要、下一步去哪」仍交给 AI，程序不预判；
· AI 判断权保留：邻域是事实投影，不是结论；不替 AI 决定叙事走向；
· 盲 AI 原则：只输出世界内的名字与结构关系，不出现模块/开关/权重等机制词；
· 剃刀原理：只加一个只读投影函数，不建图数据库、不建关系表、不缓存；
· 读既有真值（2026-12-12 回退）：ref 缺 scene_graph 时，地点行
  ``clock.now.place`` 已由 time_flow 登记、fact_sheet 同源可读；回退只读它，
  不新增写面、不改默认值——读已有地点，不造第二套地点状态；
· 在场匹配只读既有两条边：实体 ``placement.scene_id``（已有坐标）与
  ``placement.parent_id``／``scene_graph.places``／``place_tree.places``（已有
  地点行）。不解析叙事、不推断新的父子关系、不改写场景口径（分工原则：程序只判
  「谁登记在这」，叙事里谁真在场仍归 AI；判据不扩到语义相似/别名）。
· 开关法：纯只读函数，删除本文件并撤掉 game_loop 一处调用即完全退场
  （NEIGHBORHOOD 缺省 0 = 零行为）；
· 有序度：坏档/缺字段按「没有」处理；超预算先让结构关系、再让名单尾部，
  以「…」标明截断——不把截断说成「无」。
"""
from __future__ import annotations

# 约定 §一 硬上限（字符数按 Python len 计）
MAX_TOTAL_CHARS = 800

# 既有 placement.importance 三档（值域来自 coc/entity_model，engine 层只读值不 import）；
# 缺省/非法 → minor（与 PLACEMENT_DEFAULT_IMPORTANCE 同口径，不引入新字段）。
_IMPORTANCE_RANK = {"major": 0, "minor": 1, "ambient": 2}
_DEFAULT_IMPORTANCE = "minor"

_HEAD_SCENE = "【场景】"
_HEAD_PRESENT = "【在场】"
_HEAD_OWNED = "【随身】"
_HEAD_RELATION = "【结构关系】"

_EMPTY = "无"
_CUT = "…"

# 当前场景家族 = 当前节点 + 沿 parent_id 上溯的祖先，最多 3 个节点（current + 2 层）。
# 与事实清单的场景投影（engine/narrative/fact_sheet._scene_family）同口径：
# 细粒度子场景（门前/廊下）与父地点共用一个「在场」判定，避免块与清单各说一套。
_SCENE_FAMILY_MAX = 3


# ============================================================
# 防御式只读取值（坏档按「没有」处理，不抛异常）
# ============================================================
def _text(value) -> str:
    """任意值 → 去首尾空白的字符串（None → ""）。"""
    return str(value if value is not None else "").strip()


def _as_dict(value) -> dict:
    """dict 原样返回，其余类型当空字典（坏档容错）。"""
    return value if isinstance(value, dict) else {}


def _entities(state) -> list[dict]:
    """当前世界实体表（只读；仅 world 实体，场外互动实体不进邻域）。"""
    try:
        lister = getattr(state, "list_entities", None)
        rows = lister() if callable(lister) else []
        return [row for row in (rows or []) if isinstance(row, dict)]
    except Exception:      # noqa: BLE001 - 只读防呆：读不到/坏表按空
        return []


def _data(state, type_name: str, key: str, default):
    """state.get_data 的防御式读（未注册类型/坏档 → default）。"""
    try:
        return state.get_data(type_name, key, default)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按缺省
        return default


def _entity_id(entity: dict) -> str:
    return _text(entity.get("id"))


def _entity_type(entity: dict) -> str:
    return _text(entity.get("type"))


def _core(entity: dict) -> dict:
    return _as_dict(_as_dict(entity.get("data")).get("core"))


def _name_of(entity: dict) -> str:
    """实体显示名 core.name（缺失 → ""；不编造名字）。"""
    return _text(_core(entity).get("name"))


def _placement(entity: dict) -> dict:
    """既有坐标实体 data.placement（缺失 → 空字典；不写回、不补键）。"""
    return _as_dict(_as_dict(entity.get("data")).get("placement"))


def _importance(entity: dict) -> str:
    """既有 placement.importance（缺失/非法 → minor，与实体模型缺省同口径）。"""
    imp = _text(_placement(entity).get("importance"))
    return imp if imp in _IMPORTANCE_RANK else _DEFAULT_IMPORTANCE


def _rank(entity: dict) -> int:
    return _IMPORTANCE_RANK[_importance(entity)]


# ============================================================
# 种子：当前场景 + PC
# ============================================================
def _current_scene(state, entities: list[dict],
                   place_names: dict) -> tuple[str, str]:
    """当前场景（三级只读回退）→ (scene_id, scene_name)。

    统一约定：同一条地点在两种情况下的取值口径固定为
      ① ``scene_graph.graph.placement``（place 实体 id）+ 地名；缺名回退
        ``places`` 行 name，仍缺由调用方回退 place 实体 core.name；
      ② 无图 → ``clock.now.place``（time_flow 地点行；值通常为地名）：
        能对上 place 实体/地点行的 **id 或精确名字** → 用实体 id、名字取该
        地点名（``at``/``contains`` 才能命中 id 坐标）；对不上 → 地名同时当
        id 与名字（只出场景行，不编造在场）；
      ③ 再无 → PC 实体 ``placement.scene_id``，名字取该 place 实体 core.name；
      ④ 全无 → ("", "")。
    """
    graph = _as_dict(_data(state, "scene_graph", "graph", {}))
    scene_id = _text(graph.get("placement"))
    scene_name = _text(graph.get("placement_name"))
    if scene_id and not scene_name:
        places = _as_dict(graph.get("places"))
        scene_name = _text(_as_dict(places.get(scene_id)).get("name"))
    if scene_id:
        return scene_id, scene_name

    # 回退①：time_flow 的地点行（只读；ref 下 fact_sheet 同源）
    place = _text(_as_dict(_data(state, "clock", "now", {})).get("place"))
    if place:
        seed = _place_seed(place_names, place)
        if seed in place_names:          # 地名或 id 对上已登记地点 → 用 id + 该地名
            return seed, place_names.get(seed) or place
        return place, place              # 对不上：地名同时当 id 与名字（不猜别处）

    # 回退②：PC 实体既有坐标（placement.scene_id）
    pc = _pc_entity(entities)
    pc_scene = _text(_placement(pc).get("scene_id")) if isinstance(pc, dict) else ""
    if pc_scene:
        return pc_scene, place_names.get(pc_scene) or ""

    return "", ""


def _place_index(state, entities: list[dict]) -> tuple[dict, dict]:
    """既有地点行索引 → (id→name, id→parent_id)；只读，不造行不写回。

    数据源（与事实清单 ``_scene_place_rows`` 同口径）：
      · 实体优先：``type == place`` 的实体 core.name / placement.parent_id；
      · 行补空：``scene_graph.graph.places`` 优先，缺则 ``place_tree.places``
        （行只补 name 与 parent_id 的空位，不改实体已登记的坐标）。
    """
    names: dict[str, str] = {}
    parents: dict[str, str] = {}
    for entity in entities:
        if _entity_type(entity) != "place":
            continue
        eid = _entity_id(entity)
        if not eid:
            continue
        name = _name_of(entity)
        if name:
            names[eid] = name
        parents[eid] = _text(_placement(entity).get("parent_id"))
    for type_name, key in (("scene_graph", "graph"), ("place_tree", "places")):
        raw = _as_dict(_data(state, type_name, key, {}))
        rows = _as_dict(raw.get("places")) if type_name == "scene_graph" else raw
        for place_id, row in rows.items():
            if not isinstance(row, dict):
                continue
            pid = _text(place_id)
            if not pid:
                continue
            row_name = _text(row.get("name"))
            if row_name and not names.get(pid):
                names[pid] = row_name
            if not _text(parents.get(pid)):
                parents[pid] = _text(row.get("parent_id"))
    return names, parents


def _place_seed(place_names: dict, value: str) -> str:
    """地名/id → place id（只读精确匹配 id / 精确名字；对不上原样返回）。"""
    if not value:
        return ""
    if value in place_names:
        return value
    for pid, name in place_names.items():
        if name == value:
            return pid
    return value


def _scene_family(scene_id: str, scene_name: str, place_names: dict,
                  place_parents: dict) -> tuple[list[str], list[str]]:
    """当前场景家族 → (ids, names)：当前节点 + 沿既有 parent_id 上溯的祖先。

    · 起点 = 已登记的地点 id（未登记的地名种子只贡献名字，不猜父链）；
    · 祖先只有**有名字**才进家族（无名根/断链处停），最多 3 个节点；
    · 当前地名恒在 names 里（即使 id 未登记）——这就是「scene_id == 当前地名」
      的匹配依据。
    """
    ids: list[str] = []
    names: list[str] = []
    if scene_name:
        names.append(scene_name)
    cur = scene_id if (scene_id and (scene_id in place_names
                                     or scene_id in place_parents)) else ""
    while cur and len(ids) < _SCENE_FAMILY_MAX and cur not in ids:
        name = place_names.get(cur) or (scene_name if not ids else "")
        if ids and not name:
            break                      # 祖先无名：停在根/断链之前（不放大到整宅）
        ids.append(cur)
        if name and name not in names:
            names.append(name)
        parent = _text(place_parents.get(cur))
        if not parent or parent in ids:
            break
        cur = parent
    return ids, names


def _pc_entity(entities: list[dict]) -> dict | None:
    return next((e for e in entities if _entity_type(e) == "pc"), None)


def _possessions(pc: dict | None) -> list:
    """PC core.possessions 原值（只读；无 PC/非列表 → []）。"""
    if not isinstance(pc, dict):
        return []
    items = _core(pc).get("possessions")
    return list(items) if isinstance(items, (list, tuple)) else []


# ============================================================
# 三组结构：在场 / 随身 / 挂靠
# ============================================================
def _in_current_scene(entity: dict, scene_id: str, family_ids: list[str],
                      family_names: list[str]) -> bool:
    """at：实体既有坐标 scene_id 是否落在当前场景（只读 placement，不扫正文）。

    三条命中任一即在场：坐标 == 当前场景 id / 坐标 == 当前地名 / 坐标属于
    当前场景家族（家族 id 或家族地名）。坐标是地名还是 id 都能对上——同一
    地点登记形态不同（``place_3`` / ``码头`` / 子场景的父地点）不改变在场口径。
    """
    placed = _text(_placement(entity).get("scene_id"))
    if not placed:
        return False
    if scene_id and placed == scene_id:
        return True
    return placed in family_ids or placed in family_names


def _ordered_present(entities: list[dict], scene_id: str, family_ids: list[str],
                     family_names: list[str], pc_id: str,
                     owned_ids: set[str]) -> list[str]:
    """场景内实体名字：排除 PC / 场景本身 / 地点实体 / PC 随身（随身单独成段）。

    排序只用 placement.importance（major > minor > ambient），同级保持实体表序；
    无名实体跳过（不编名字）。同名去重。
    """
    rows: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for order, entity in enumerate(entities):
        eid = _entity_id(entity)
        etype = _entity_type(entity)
        if not eid or eid == pc_id or etype in ("pc", "place"):
            continue
        if eid in owned_ids:
            continue                      # 随身已由 owns 承载，不重复成「在场」
        if not _in_current_scene(entity, scene_id, family_ids, family_names):
            continue
        name = _name_of(entity)
        if not name or name in seen:      # 无名不猜；同名只留一条
            continue
        seen.add(name)
        rows.append((_rank(entity), order, name))
    rows.sort(key=lambda row: (row[0], row[1]))
    return [row[2] for row in rows]


def _ordered_owned(entities: list[dict], pc: dict | None,
                   entity_map: dict[str, dict]) -> tuple[list[str], set[str]]:
    """PC 随身物品名字（顺序按 possession 登记序，再按 importance 稳定排序）。

    返回 (名字列表, possession 原始 id 集合)；缺失实体回退原值（与
    engine.entity_names / fact_index 同口径）。空栏 → ([], set())。
    """
    raw_items = _possessions(pc)
    owned_ids = {_text(v) for v in raw_items if _text(v)}
    rows: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for order, value in enumerate(raw_items):
        raw = _text(value)
        if not raw:
            continue
        entity = entity_map.get(raw)
        name = _name_of(entity) if isinstance(entity, dict) else ""
        name = name or raw
        if name in seen:
            continue
        seen.add(name)
        rank = _IMPORTANCE_RANK[_importance(entity)] if isinstance(entity, dict) else _IMPORTANCE_RANK[_DEFAULT_IMPORTANCE]
        rows.append((rank, order, name))
    rows.sort(key=lambda row: (row[0], row[1]))
    return [row[2] for row in rows], owned_ids


def _attached(present_entities: list[dict], scene_ids: set[str], pc_id: str,
              entity_map: dict[str, dict]) -> list[tuple[str, list[str]]]:
    """contains（父实体含子实体）：读既有 placement.parent_id 的挂靠边。

    只收**当前场景内**的子实体；父为场景/场景家族/PC 的边已由「场景含」「PC 持」
    承载，这里跳过，避免同一事实说两遍。父名缺失 / 父==子时跳过（宁缺不猜）。
    返回按首次出现序的 [(父名, [子名…])]。
    """
    groups: list[tuple[str, list[str]]] = []
    index: dict[str, int] = {}
    seen_child: set[str] = set()
    for entity in present_entities:
        parent_id = _text(_placement(entity).get("parent_id"))
        if not parent_id or parent_id in scene_ids or parent_id == pc_id:
            continue
        child = _name_of(entity)
        if not child or child in seen_child:
            continue
        parent = entity_map.get(parent_id)
        parent_name = _name_of(parent) if isinstance(parent, dict) else ""
        if not parent_name or parent_name == child:
            continue
        seen_child.add(child)
        if parent_name not in index:
            index[parent_name] = len(groups)
            groups.append((parent_name, []))
        groups[index[parent_name]][1].append(child)
    return groups


# ============================================================
# 渲染 + 总长裁剪
# ============================================================
def _shed_attached(groups: list[tuple[str, list[str]]]) -> bool:
    """裁剪①：从末组开始让掉一条挂靠子名（组空则删组）；有变化返回 True。"""
    while groups:
        _parent, children = groups[-1]
        if children:
            children.pop()
            if not children:
                groups.pop()
            return True
        groups.pop()
    return False


def _shed_tail(names: list[str]) -> bool:
    """裁剪②：让掉名单尾部一条；首次让位改成「…」标记截断（不谎报「无」）。"""
    if not names:
        return False
    if names[-1] == _CUT:
        if len(names) == 1:
            return False
        names.pop(-2)
        return True
    names[-1] = _CUT
    return True


def _render(scene_name: str, present: list[str], owned: list[str],
            pc_name: str, has_pc: bool,
            attached: list[tuple[str, list[str]]]) -> str:
    """按固定段序渲染四行；空段用「无」仅当该段数据源为空（截断用「…」）。"""
    lines = [_HEAD_SCENE + scene_name,
             _HEAD_PRESENT + ("、".join(present) if present else _EMPTY)]
    if has_pc:
        lines.append(_HEAD_OWNED + ("、".join(owned) if owned else _EMPTY))
    relations: list[str] = []
    if has_pc:
        relations.append(f"{pc_name} 在 {scene_name}")
    if present:
        relations.append(scene_name + " 含 " + "、".join(present))
    for parent, children in attached:
        if children:
            relations.append(parent + " 含 " + "、".join(children))
    if has_pc and owned:
        relations.append(f"{pc_name} 持 " + "、".join(owned))
    if relations:
        lines.append(_HEAD_RELATION + "；".join(relations))
    return "\n".join(lines)


def _fit(scene_name: str, present: list[str], owned: list[str],
         pc_name: str, has_pc: bool,
         attached: list[tuple[str, list[str]]]) -> str:
    """总长 ≤ MAX_TOTAL_CHARS：先让挂靠边，再让随身/在场名单尾部，最后硬截。

    让位只删本模块自己的条目，不碰 game_loop 既有注入；名单截断用「…」，
    不把截断写成「无」（宁可少说，不谎报没有）。
    """
    while True:
        text = _render(scene_name, present, owned, pc_name, has_pc, attached)
        if len(text) <= MAX_TOTAL_CHARS:
            return text
        if _shed_attached(attached):
            continue
        if _shed_tail(owned):
            continue
        if _shed_tail(present):
            continue
        # 场景名本身超帽（病态长名）：硬截到上限，保留开头 + 截断标记。
        return text[: MAX_TOTAL_CHARS - 1] + _CUT


def build_neighborhood(state) -> str:
    """把「当前场景 + PC」局部结构压成只读短块；无场景/无实体返回空串。

    只读：不写 StateStore、不改审计、不 append_event、不建实体；任何读取异常
    按「没有」处理（本函数不抛异常）。返回文本可直接
    ``assembler.inject("state", ...)``（调用方负责开关与 priority）。
    """
    try:
        entities = _entities(state)
        if not entities:
            return ""
        place_names, place_parents = _place_index(state, entities)
        scene_id, scene_name = _current_scene(state, entities, place_names)
        if not scene_id:
            return ""
        entity_map = {_entity_id(e): e for e in entities if _entity_id(e)}
        if not scene_name:
            scene_entity = entity_map.get(scene_id)
            scene_name = (_name_of(scene_entity)
                          if isinstance(scene_entity, dict) else "")
        if not scene_name:
            return ""                      # 场景不可命名 = 无可用场景（宁缺勿错）
        family_ids, family_names = _scene_family(
            scene_id, scene_name, place_names, place_parents)
        scene_ids = set(family_ids) | ({scene_id} if scene_id else set())
        pc = _pc_entity(entities)
        pc_id = _entity_id(pc) if isinstance(pc, dict) else ""
        pc_name = (_name_of(pc) if isinstance(pc, dict) else "") or "玩家"
        owned, owned_ids = _ordered_owned(entities, pc, entity_map)
        present_entities = [
            e for e in entities
            if _entity_id(e) and _entity_id(e) != pc_id
            and _entity_type(e) not in ("pc", "place")
            and _entity_id(e) not in owned_ids
            and _text(_placement(e).get("owner_kind")) != "holder"
            and _in_current_scene(e, scene_id, family_ids, family_names)
        ]
        present = _ordered_present(present_entities, scene_id, family_ids,
                                   family_names, pc_id, owned_ids)
        attached = _attached(present_entities, scene_ids, pc_id, entity_map)
        if not isinstance(pc, dict) and not present and not attached:
            return ""                      # 无 PC 且场景空 = 没有可展开的结构
        return _fit(scene_name, present, owned, pc_name,
                    isinstance(pc, dict), attached)
    except Exception:      # noqa: BLE001 - 只读投影：任何异常按「没有」处理
        return ""
