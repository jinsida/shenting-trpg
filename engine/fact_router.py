# -*- coding: utf-8 -*-
"""A5.4 事实预取：按 L1 query 意图预取只读事实（2026-12-12）
=========================================================

背景
----
A4.2 的 ``intent_api`` 已能从玩家输入判出「这一句是不是在问东西」（64/64），
A2 的 ``query_api`` 已能从 StateStore 读出人物 / 物品 / 地点 / 线索 / 自身摘要
（35/35）。缺的是中间那一段：**程序先知道此刻该给 KP 哪些资料**，而不是等
KP 自己想起来调工具。

本模块把两段接起来：一条玩家输入 → 意图 → （仅 query）查只读面 → 一条
``【相关记录】`` 短块，交给 game_loop 注入 state 层。它只做「查 + 拼」，
不写状态、不产叙事、不调模型、不做判断。

接口
----
``route_facts(player_input, state) -> dict``

返回::

    {"text": "【相关记录】\\n· 老周（人物）：码头看守",
     "facts": [{"kind": "person", "ref": "老周", "name": "老周", ...}]}

- 非 ``query`` 意图（action / ooc / meta / clarify）、空输入、查无结果、
  kind 无对应只读面 → ``{"text": "", "facts": []}``（空串，不注空标题）；
- ``facts`` 只含已登记事实的投影，可 JSON 序列化；
- ``text`` 可直接 ``assembler.inject("state", text, priority=4)``。

kind → 只读面（只用 ``query_api.QueryAPI`` 现有三个方法）
---------------------------------------------------------
| kind | 调用 | 说明 |
|---|---|---|
| person / item / place | ``QueryAPI.entity(kind, ref)`` | 按 ID 或精确名称；歧义不挑 |
| clue | ``QueryAPI.clues(ref)`` | ref 作 keyword；空 keyword = 全部 |
| self | ``QueryAPI.self_state()`` | PC 摘要 |
| event / unknown | 不查 | QueryAPI 没有事件只读面；不猜、不拼 |

开关
----
``FACT_ROUTER``（env，缺省 ``1``）——本模块自带开关，统一走
``engine.settings._env_flag``（极性与其他开关一致：显式 0/false/no = 关）。
``enabled()`` 供 game_loop 在调用前判断；开关关闭时 game_loop 连 import 都
不发生，扫生产路径行为逐字不变。

宪法依据
--------
· 分工原则：程序只判「这句是不是在问」+ 把**已登记**的客观事实读出来；
  「这个人物重不重要、要不要顺着问下去」仍交给 AI，程序不预判。
· AI 判断权保留：预取的是事实不是结论；无结果就不注，不替 AI 编一个答案。
· 盲 AI 原则：只输出世界内名字与事实短句（人物 / 物品 / 地点 / 线索），
  不出现 intent / query / 模块 / 开关 / 权重等机制词。
· 剃刀原理：不建索引、不缓存、不加状态字段；直接复用 A4.2 + A2，单函数出口。
· 开关法：FACT_ROUTER=0（显式回退）→ game_loop 不 import、不调用、不注入；
  删除本文件并撤掉 game_loop 一处调用即完全退场。
· 有序度：坏档 / 缺读口 / 空引用按「没有」处理（返回空串，不抛异常），
  不把查询面的小毛病放大成整轮失败。
· 第一设计原则：只预取已登记状态，不预设玩家会问什么、也不预设答案。

边界
----
· 不写 StateStore、不 append_event、不写审计、不产叙事、不调模型；
· 不 import ``coc`` / ``main`` / ``engine.state_store``（state 由调用方传入，
  本模块只用 QueryAPI 的只读面）；
· 不做 action 预取（约定 §本次不做）；不接 KP 工具、不改提示词。
"""
from __future__ import annotations

from engine.intent_api import parse_intent
from engine.query_api import QueryAPI
from engine.settings import _env_flag

# 开关：缺省 1 = 开（统一出口 engine.settings._env_flag，极性与其他开关一致；
FACT_ROUTER = _env_flag("FACT_ROUTER", "1")

# ============================================================
# 输出形态（世界内口吻：不出现机制词）
# ============================================================
_HEADER = "【相关记录】"
_KIND_LABELS = {
    "person": "人物",
    "item": "物品",
    "place": "地点",
    "clue": "线索",
    "self": "自身",
}
_MAX_FACTS = 3          # 一条 block 最多几条记录
_MAX_FACT_CHARS = 110   # 单条记录（含前缀）上限
_MAX_TOTAL_CHARS = 360  # 整块上限（state 层预算 2000，本块 priority=4 先裁）


def enabled() -> bool:
    """开关读数（game_loop 在调用前判一次；关闭 = 不 import、不调用）。"""
    return bool(FACT_ROUTER)


# ============================================================
# 防御式取值（只读投影，不改写任何存储值）
# ============================================================
def _text(value) -> str:
    """任意值 → 去首尾空白的字符串（None → ""）。"""
    return str(value if value is not None else "").strip()


def _as_dict(value) -> dict:
    """dict 原样返回，其余类型当空字典（坏档容错）。"""
    return value if isinstance(value, dict) else {}


def _as_list(value) -> list:
    """list/tuple 原样成 list，其余类型当空列表（坏档容错）。"""
    return list(value) if isinstance(value, (list, tuple)) else []


def _num(value) -> str:
    """数值字段展示：None / 坏值 → "?"（不编造数值）。"""
    if value is None:
        return "?"
    try:
        return str(value)
    except Exception:      # noqa: BLE001 - 坏档容错：展示不出按未知
        return "?"


# ============================================================
# 三类只读面 → facts
# ============================================================
def _facts_from_entity(kind: str, ref: str, result) -> list[dict]:
    """QueryAPI.entity → 一条实体事实（found=False / 无名字 → 空列表）。"""
    row = _as_dict(result)
    if not row.get("found"):
        return []
    name = _text(row.get("name"))
    if not name:                 # 无名字不猜（不给它编称谓）
        return []
    return [{
        "kind": kind,
        "ref": ref,
        "source": "entity",
        "name": name,
        "entity_type": _text(row.get("type")),
        "brief": _text(row.get("brief")),
        "status": _text(row.get("status")),
    }]


def _facts_from_self(result) -> list[dict]:
    """QueryAPI.self_state → 一条自身摘要（无 PC / 无法唯一定位 → 空列表）。"""
    row = _as_dict(result)
    if not row.get("found"):
        return []
    name = _text(row.get("name"))
    if not name:
        return []
    possessions: list[str] = []
    for raw in _as_list(row.get("possessions")):
        label = _text(_as_dict(raw).get("name")) if isinstance(raw, dict) \
            else _text(raw)
        if label and label not in possessions:
            possessions.append(label)
    return [{
        "kind": "self",
        "ref": "我",
        "source": "self",
        "name": name,
        "hp": row.get("hp"),
        "hp_max": row.get("hp_max"),
        "san": row.get("san"),
        "san_max": row.get("san_max"),
        "status": _text(row.get("status")),
        "possessions": possessions,
    }]


def _facts_from_clues(result) -> list[dict]:
    """QueryAPI.clues → 线索板 / 实体条目事实（found=False → 空列表）。"""
    row = _as_dict(result)
    if not row.get("found"):
        return []
    out: list[dict] = []
    for raw in _as_list(row.get("items")):
        item = _as_dict(raw)
        if not item:
            continue
        source = _text(item.get("source"))
        if source == "clue":
            name = _text(item.get("name"))
            content = _text(item.get("content"))
        else:                    # entity_entry：实体名 + 引文优先，退回内容
            name = _text(item.get("entity_name"))
            content = _text(item.get("quote")) or _text(item.get("content"))
        if not name and not content:
            continue             # 空条目不是可用摘要
        out.append({
            "kind": "clue",
            "ref": _text(row.get("keyword")),
            "source": source,
            "name": name,
            "content": content,
        })
    return out


def _lookup(state, kind: str, ref: str) -> list[dict]:
    """按 kind 走对应只读面；event / unknown 不查（无只读面，不猜）。"""
    api = QueryAPI(state)
    if kind == "self":
        return _facts_from_self(api.self_state())
    if kind == "clue":
        return _facts_from_clues(api.clues(ref))
    if kind in ("person", "item", "place"):
        return _facts_from_entity(kind, ref, api.entity(kind, ref))
    return []


# ============================================================
# 渲染（单条截断 + 整块裁剪）
# ============================================================
def _line(fact: dict) -> str:
    """一条 fact → 一行世界内事实；空事实返回 ""。"""
    kind = _text(fact.get("kind"))
    label = _KIND_LABELS.get(kind, "")
    name = _text(fact.get("name"))
    if kind == "self":
        parts = [f"HP {_num(fact.get('hp'))}/{_num(fact.get('hp_max'))}",
                 f"SAN {_num(fact.get('san'))}/{_num(fact.get('san_max'))}"]
        status = _text(fact.get("status"))
        if status:
            parts.append(f"状态 {status}")
        possessions = [p for p in _as_list(fact.get("possessions")) if _text(p)]
        if possessions:
            parts.append("随身 " + "、".join(_text(p) for p in possessions))
        if not name:
            return ""
        return f"· {name}（自身）：" + "｜".join(parts)
    if kind == "clue":
        source = _text(fact.get("source"))
        body = _text(fact.get("content"))
        if not name and not body:
            return ""
        head = f"· {name}（{label}）" if name else f"· （{label}）"
        return head + (f"：{body}" if body else "")
    if not name:
        return ""
    line = f"· {name}（{label}）" if label else f"· {name}"
    brief = _text(fact.get("brief"))
    if brief:
        line += f"：{brief}"
    status = _text(fact.get("status"))
    if status:
        line += f"；状态 {status}"
    return line


def _render(facts: list[dict]) -> tuple[str, list[dict]]:
    """facts → (text, 实际用到的 facts)；去重、截断、整块裁剪后返回。

    去重按渲染行做（同一条事实只出现一次）；单条超 _MAX_FACT_CHARS 截断；
    整块超 _MAX_TOTAL_CHARS 从末条让位（只删本块自己的记录）。全空 → ("", [])。
    """
    lines: list[str] = []
    kept: list[dict] = []
    seen: set[str] = set()
    for fact in facts:
        if len(kept) >= _MAX_FACTS:
            break
        line = _line(fact)
        if not line or line in seen:
            continue
        if len(line) > _MAX_FACT_CHARS:
            line = line[: _MAX_FACT_CHARS - 1] + "…"
        seen.add(line)
        lines.append(line)
        kept.append(fact)
    while lines:
        text = _HEADER + "\n" + "\n".join(lines)
        if len(text) <= _MAX_TOTAL_CHARS:
            return text, kept
        lines.pop()              # 从末条让位：只删本块自己的记录
        kept.pop()
    return "", []


# ============================================================
# 公开入口
# ============================================================
def route_facts(player_input, state) -> dict:
    """按玩家输入的 L1 意图预取只读事实；无结果返回空串。

    纯读：不写 StateStore、不 append_event、不产叙事、不调模型；
    非 query 意图 / 空输入 / 查无结果 → ``{"text": "", "facts": []}``；
    查询面异常按「没有」处理（本函数不抛异常）。
    """
    empty = {"text": "", "facts": []}
    if state is None:
        return empty

    intent = _as_dict(parse_intent(player_input))
    if _text(intent.get("intent")) != "query":
        return empty

    query = _as_dict(intent.get("query"))
    kind = _text(query.get("kind")).lower()
    ref = _text(query.get("ref"))

    try:
        facts = _lookup(state, kind, ref)
    except Exception:      # noqa: BLE001 - 只读防呆：查询面坏按「没有」
        facts = []

    text, kept = _render(facts)
    if not text:
        return empty
    return {"text": text, "facts": kept}
