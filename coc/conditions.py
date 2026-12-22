"""布尔条件（conditions）—— PC `core.conditions` 的唯一读写面。


语义
----
· 条件只做**布尔标记**：存在即成立；不建模持续时间、叠加、层数、优先级。
· 唯一名：同名重复 ``add`` 幂等（不追加、不改写第一条记录）。
· 存放：PC 实体 ``data.core.conditions``，``list[dict]``；每条记录四键
  ``name`` / ``source`` / ``added_at`` / ``round``。
· 与 ``coc.status`` 共表：带 ``kind="equipment"`` 的记录不是条件，本模块
  读 / 查 / 判重 / 删都只处理 condition（无 ``kind`` 的旧四键记录即 condition）。
· 写入一律经 ``StateStore.update_entity``（唯一写入路径），
  只写 ``core.conditions``，不碰 hp / mp / san 及其它 core 字段。

宪法依据
--------
· **分工原则**：程序管客观是否（条件在不在），AI 管叙事应该（怎么来、怎么演），
  本模块不判断条件语义。
· **程序=物理支柱**：条件是否存在是客观事实，写入面强制；读面只读。
· **有序度**：坏形态（``core.conditions`` 非 list / 记录非 dict）按空/跳过读，
  不抛新异常；无 PC 时读返回空、写返回 ``False``。
· **剃刀原理**：只加 add / remove / has / list 四个最小面；不建条件引擎，
  不做持续时间、叠加、互斥与规则/提示词接线。
· **开关法**：纯函数模块，不注册模块、不接 game_loop、不注入提示词；
  不调用即完全退场。

本模块不做（约定边界）
------------------------
· 不做持续时间 / 叠加 / 层数 / 过期；
· 不接规则引擎 / 提示词 / game_loop；
· 不做条件之间的互斥或推导。
"""
from __future__ import annotations

import copy
import time

CONDITIONS_KEY = "conditions"
EQUIPMENT_KIND = "equipment"


def _is_condition(rec) -> bool:
    """设备记录（``kind="equipment"``）不属于条件；其余（含旧四键无 kind）是条件。"""
    return not (isinstance(rec, dict) and rec.get("kind") == EQUIPMENT_KIND)


def _pc(state):
    """当前 PC 实体（首个 type=pc）；无 PC / 读失败 → None。只读。"""
    try:
        entities = state.list_entities()
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无 PC 处理
        return None
    for ent in entities or ():
        if isinstance(ent, dict) and ent.get("type") == "pc":
            return ent
    return None


def _core(pc) -> dict:
    """PC 实体（或 dict）→ ``data.core``；坏形态按空 dict（只读防呆）。"""
    if not isinstance(pc, dict):
        return {}
    data = pc.get("data")
    core = data.get("core") if isinstance(data, dict) else None
    return core if isinstance(core, dict) else {}


def _records(pc) -> list[dict]:
    """``core.conditions`` → 记录副本；非 list / 非 dict 项一律跳过。"""
    raw = _core(pc).get(CONDITIONS_KEY)
    if not isinstance(raw, (list, tuple)):
        return []
    return [copy.deepcopy(item) for item in raw if isinstance(item, dict)]


def _key(name) -> str:
    """条件名规整：去首尾空白；None → 空串。"""
    return str(name if name is not None else "").strip()


def _has_name(records: list[dict], key: str) -> bool:
    return any(_key(rec.get("name")) == key for rec in records)


def _write(state, pc, records: list[dict], source: str) -> None:
    """唯一落库面：整表写回 ``core.conditions``（经 update_entity）。"""
    state.update_entity(pc["id"], {"core": {CONDITIONS_KEY: list(records)}},
                        source=source or "conditions")


def list_conditions(state) -> list[dict]:
    """列出 PC 当前全部条件（记录副本，保序）；无 PC → 空列表。只读。

    只读 condition：``kind="equipment"`` 的记录被过滤；旧四键记录原样返回。
    """
    pc = _pc(state)
    if pc is None:
        return []
    return [rec for rec in _records(pc) if _is_condition(rec)]


def has_condition(state, name) -> bool:
    """PC 是否带有该条件（按规整后的名字精确匹配）。只读。"""
    key = _key(name)
    if not key:
        return False
    return _has_name(list_conditions(state), key)


def add_condition(state, name, source: str = "", round_no: int = 0) -> bool:
    """给 PC 添加一个布尔条件；返回是否真的写入。

    · 空名 / 无 PC → ``False``（不写）；
    · 同名已存在 → ``False``（幂等，不追加、不改写既有记录）；
    · 成功 → 追加一条 ``{name, source, added_at, round}`` 并返回 ``True``。
    """
    key = _key(name)
    if not key:
        return False
    pc = _pc(state)
    if pc is None:
        return False
    records = _records(pc)
    if _has_name([rec for rec in records if _is_condition(rec)], key):
        return False
    records.append({
        "name": key,
        "source": str(source if source is not None else ""),
        "added_at": time.time(),
        "round": round_no,
    })
    _write(state, pc, records, source)
    return True


def remove_condition(state, name) -> bool:
    """移除 PC 上该名字的布尔条件；返回是否真的删掉了记录。

    · 空名 / 无 PC / 不存在 → ``False``（不写）；
    · 存在 → 删除全部同名记录，返回 ``True``。
    """
    key = _key(name)
    if not key:
        return False
    pc = _pc(state)
    if pc is None:
        return False
    records = _records(pc)
    kept = [
        rec for rec in records
        if not (_is_condition(rec) and _key(rec.get("name")) == key)
    ]
    if len(kept) == len(records):
        return False
    _write(state, pc, kept, source="conditions")
    return True
