# -*- coding: utf-8 -*-
"""A5.1 事实索引：把已登记实体压成一条只读短块（state 层用）
=========================================================
背景
----
KP 每轮只看到「事实清单」四项（时间/地点/身边/随身）；实体表里几十个已登记
人物、地点、物品、线索对 KP 不可见，叙事只能靠记忆。本模块把这四类里
**与当前相关**的名字投影成短块，交给 game_loop 作为 state 层一条注入；
它只补「名字索引」，不替代事实清单、不产叙事、不做判断。

输出
----
``build_fact_index(state) -> str``，形如::

    【已知人物】托马斯·格林（在场·海鸥旅社）；老渔夫（他处·码头）
    【已知地点】海鸥旅社；灯塔；警察局
    【随身物品】灯室记录簿；铜钥匙；潮汐表
    【未解线索】船尾鱼形记号；十点十分停摆

规则（约定 §一）
------------------
· 只读 StateStore 公开读口（list_entities / get_data / get_entity），不写、
  不 append_event、不改审计；
· 人物 ≤8、地点 ≤4、物品 ≤6、线索 ≤4；整块 ≤450 字；
· 人物按「在场 > 他处 > 下落不明」再按「最近交流/最近更新」排序；
  地点当前所在优先；线索按登记轮次从近到远；
· 无内容返回空串（不注空标题）；不猜、不编——只投影已登记的 name。
· 不 import ``coc`` / ``main``，只用标准库（本文件除 ``__future__`` 外零 import）。

宪法依据
--------
· 分工原则：程序只把已登记的客观状态读出来；「这个人物重不重要、线索该不该
  追」仍交给 AI，程序不预判。
· AI 判断权保留：索引是事实清单，不是结论；不替 AI 决定叙事走向。
· 盲 AI 原则：只输出世界内名字与在场状态，不出现池/模块/权重/工具等机制词。
· 剃刀原理：只加一个只读投影函数，不建索引、不缓存、不新增状态字段。
· 开关法：纯函数，删除本文件并撤掉 game_loop 一处调用即完全退场。
· 有序度：坏档/缺字段按「没有」处理（跳过该条，不抛异常、不放大成本轮失败）；
  超预算时从低优先级（线索→物品→地点→人物）逐条让位，不截既有注入内容。
"""
from __future__ import annotations

# 约定 §一 硬上限（字符数按 Python len 计）
MAX_PEOPLE = 8
MAX_PLACES = 4
MAX_ITEMS = 6
MAX_CLUES = 4
MAX_TOTAL_CHARS = 450

# 状态 → 世界内说法（不出现 present/nearby/unknown 这类机制词）
_STATUS_LABELS = {"present": "在场", "nearby": "他处", "unknown": "下落不明"}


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
    """当前世界实体表（只读；仅 world 实体，场外互动实体不进索引）。"""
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


def _name_of(entity: dict) -> str:
    """实体显示名 core.name（缺失 → ""；不编造名字）。"""
    return _text(_as_dict(_as_dict(entity.get("data")).get("core")).get("name"))


def _int_of(value, default: int = -1) -> int:
    """坏值 → default（轮次字段防御读）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ============================================================
# 四类投影
# ============================================================
def _people(state, entities: list[dict]) -> list[str]:
    """人物：在场/他处/下落不明 + 地点；上限 MAX_PEOPLE。

    排序：在场 > 他处 > 下落不明；同组内最近交流/最近更新优先（稳定按实体表序）。
    无 core.name 的实体跳过（宁缺不编）；同一「名字（状态·地点）」只留一条。
    """
    locs = _as_dict(_data(state, "npc_location", "locations", {}))
    now = _as_dict(_data(state, "clock", "now", {}))
    current_place = _text(now.get("place"))
    rows: list[tuple[int, int, int, int, str]] = []
    seen: set[str] = set()
    for idx, entity in enumerate(entities):
        if _text(entity.get("type")) != "npc":
            continue
        name = _name_of(entity)
        if not name:                     # 无名字不猜（不给它编称谓）
            continue
        rec = _as_dict(locs.get(_text(entity.get("id"))))
        label = _STATUS_LABELS.get(_text(rec.get("status")), "在场")
        if label == "在场":
            place = current_place or _text(rec.get("last_known_place"))
        else:
            place = _text(rec.get("last_known_place"))
        entry = name + "（" + label + ("·" + place if place else "") + "）"
        if entry in seen:
            continue
        seen.add(entry)
        rank = 0 if label == "在场" else (1 if label == "他处" else 2)
        rows.append((rank, -_int_of(rec.get("last_interact_round")),
                     -_int_of(rec.get("last_updated_round")), idx, entry))
    rows.sort(key=lambda row: row[:4])
    return [row[4] for row in rows[:MAX_PEOPLE]]


def _places(state, entities: list[dict]) -> list[str]:
    """地点：当前所在优先，其余按登记（实体表）倒序；上限 MAX_PLACES。"""
    now = _as_dict(_data(state, "clock", "now", {}))
    out: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        if name and name not in seen:
            seen.add(name)
            out.append(name)

    _add(_text(now.get("place")))
    place_entities = [entity for entity in entities
                      if _text(entity.get("type")) == "place" and _name_of(entity)]
    for entity in reversed(place_entities):      # 最近登记的先出（实体表=登记序）
        _add(_name_of(entity))
    return out[:MAX_PLACES]


def _item_name(entity_map: dict[str, dict], value) -> str:
    """物品 entity_id → 显示名；实体缺失 → 回退原值（与 entity_names 同口径）。"""
    raw = _text(value)
    if not raw:
        return ""
    return _name_of(entity_map.get(raw)) or raw


def _items(entities: list[dict]) -> list[str]:
    """随身物品：PC core.possessions 的显示名；上限 MAX_ITEMS。

    只读 PC 的已登记物品栏；无 PC / 空栏 → 空列表（不注空标题）。
    """
    entity_map = {_text(entity.get("id")): entity for entity in entities}
    pc = next((entity for entity in entities
               if _text(entity.get("type")) == "pc"), None)
    if pc is None:
        return []
    core = _as_dict(_as_dict(pc.get("data")).get("core"))
    raw_items = core.get("possessions")
    if not isinstance(raw_items, (list, tuple)):
        return []
    out: list[str] = []
    for value in raw_items:
        name = _item_name(entity_map, value)
        if name and name not in out:
            out.append(name)
    return out[:MAX_ITEMS]


def _clues(state) -> list[str]:
    """未解线索：已登记 clue.board 的 name；上限 MAX_CLUES。

    线索板没有「已解/未解」字段——登记即视为未结（程序不替 AI 判断是否查清）。
    排序：登记轮次从近到远；同轮内后登记的优先。
    """
    board = _as_dict(_data(state, "clue", "board", {}))
    rows: list[tuple[int, int, str]] = []
    for idx, (_, record) in enumerate(board.items()):
        if not isinstance(record, dict):
            continue
        name = _text(record.get("name"))
        if not name:
            continue
        rows.append((_int_of(record.get("round"), 0), idx, name))
    rows.sort(key=lambda row: (-row[0], -row[1]))
    return [row[2] for row in rows[:MAX_CLUES]]


# ============================================================
# 渲染 + 总长裁剪
# ============================================================
_SECTION_HEADS = ("【已知人物】", "【已知地点】", "【随身物品】", "【未解线索】")


def _render(sections: list[list[str]]) -> str:
    """按固定段序渲染；只有非空段才出标题（不注空标题）。"""
    lines = [head + "；".join(names)
             for head, names in zip(_SECTION_HEADS, sections) if names]
    return "\n".join(lines)


def _fit(sections: list[list[str]]) -> str:
    """总长 ≤ MAX_TOTAL_CHARS：超出时从线索→物品→地点→人物逐条让位。

    只删本索引自己的条目，不碰 game_loop 既有注入（状态层裁剪由 assembler 负责）。
    删到四段全空 → 返回空串（宁缺，不注空标题、不猜）。
    """
    while True:
        text = _render(sections)
        if len(text) <= MAX_TOTAL_CHARS:
            return text
        for names in reversed(sections):     # 线索→物品→地点→人物
            if names:
                names.pop()
                break
        else:                                # 四段全空：无内容
            return ""


def build_fact_index(state) -> str:
    """把已登记人物/地点/物品/线索压成只读短块；无内容返回空串。

    只读：不写 StateStore、不改审计、不 append_event；任何读取异常按「没有」
    处理（本函数不抛异常）。返回文本可直接 ``assembler.inject("state", ...)``。
    """
    entities = _entities(state)
    sections = [
        _people(state, entities),
        _places(state, entities),
        _items(entities),
        _clues(state),
    ]
    return _fit(sections)
