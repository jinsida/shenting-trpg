# -*- coding: utf-8 -*-
"""PC 物品栏唯一读写面：`core.possessions` 只存 entity_id。

目标 schema：

    "core": {"possessions": ["item_1", "item_2"]}

· 只存 ID；
· 显示 / 提示词 / 事实清单经 `inventory.names(state, pc)` 从实体表投影；
· 旧字符串 → 实体 + ID 的转换只发生在离线迁移脚本，运行期**不留双写分支**。

职责边界
--------
· 本模块是 PC `core.possessions` 的**唯一写入口**：`add` / `remove` / `replace`
  之外不许任何模块直接 `update_entity({"core": {"possessions": ...}})`。
· 只读面 `ids` / `names` / `owns` 不写 state；投影语义复用
  `engine.entity_names`（ID → `core.name`，缺失回退原 ID）。
· 物品实体本身的查/建仍归 `coc.item_entities`；本模块的 `ensure_owned` 只是
  「确保实体 → 入栏」两步的组合，便于四条写路径共用同一顺序。
· 非 PC 实体的 `core.possessions`（NPC 随身物）不在本模块范围：不改
  非 PC，NPC 侧仍是名字字符串。
· 计数面 `adjust_count`：item `core.count`
  （int；缺省 None = 不启用计数）的**唯一写入口**。只有「属 PC / 已启用计数 /
  整数增量 / 结余不为负」全满足才写；任一不满足 → 抛 ValueError、一字不改。
  `gen__use_ammo` 的工具层只做 AI 输入校验（quote 逐字/正整数）后调本函数。

宪法依据
-------------------------------------------------
· 分工原则：程序管客观是否（这条 ID 在不在栏里），AI 管叙事应该（物品叫
  什么、如何获得）；名字来自实体表，不由本模块生成。
· 程序=物理支柱：「一物一实体、栏里只存实体引用」是客观世界法则，写入面强制。
· 有序度：空值/坏档读成空列表或回退原值，不抛新异常、不做全覆盖防御。
· 剃刀原理：只加 ids/names/owns/add/remove 五个最小面 + 一个一次性 replace
  （新局/迁移唯一的批量写），不建缓存、不建索引、不做别名归并；
  计数面只加 `adjust_count` 一个写面，不建通用数值系统、不碰 HP/SAN。
· 唯一写入路径：add/remove/replace/adjust_count 一律走
  `state.update_entity`，不就地改字典、不绕审计。
· 开关法：本模块无独立开关——物品栏只存 ID 是 schema 事实，开关不退化客观存在；
  计数写面随模块（`StructuredExtraction`）开关一起退场（工具由模块注册）。
"""
from __future__ import annotations

from coc import item_entities as _item_entities
from engine.entity_names import display_names as _display_names
from engine.entity_names import display_names_from_entities as _display_names_from_entities


def _core(pc) -> dict:
    """PC 实体（或 dict）→ `data.core`；坏形态按空 dict（只读防呆）。"""
    if not isinstance(pc, dict):
        return {}
    data = pc.get("data")
    if isinstance(data, dict) and isinstance(data.get("core"), dict):
        return data["core"]
    return {}


def ids(pc) -> list[str]:
    """物品栏 entity_id 列表（去空白/去空值；不改原列表）。只读。"""
    raw = _core(pc).get("possessions")
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(x).strip() for x in raw if str(x if x is not None else "").strip()]


def names(state, pc) -> list[str]:
    """物品栏显示名：ID → 实体 `core.name`，缺失回退 ID。只读。"""
    return _display_names(state, ids(pc))


def owns(pc, entity_id) -> bool:
    """PC 是否持有该 entity_id（精确比较）。只读。"""
    eid = str(entity_id if entity_id is not None else "").strip()
    return bool(eid) and eid in ids(pc)


def adjust_count(state, pc, item_id, delta, *, source: str = "inventory") -> int:
    """item `core.count` 的唯一写入口：成功返回调整后的余额，失败一字不改。

    · `delta` 为整数（负=消耗、正=补充；0 不写）——`gen__use_ammo` 传 `-rounds`，
      未来补弹/装填可传正数，只有这一条算术路径，不做通用数值系统；
    · 物品必须已在 PC 物品栏（`owns`，按 entity_id 精确比较），且实体 type=item；
    · `core.count` 必须是 int（bool 不算；缺省/None = 未启用计数，保持原样）；
    · 结余 < 0 → ValueError（不超额扣减）；
    · 任何校验失败都在 `update_entity` 之前抛出 → 状态不变（工具层据此回 error）。
    """
    eid = str(item_id if item_id is not None else "").strip()
    if not eid:
        raise ValueError("物品计数调整需要 item_id")
    if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0:
        raise ValueError("调整量必须是整数（负数=消耗，正数=补充）")
    if not owns(_fresh(state, pc), eid):
        raise ValueError("物品不在 PC 物品栏")
    ent = state.get_entity(eid)
    if not isinstance(ent, dict) or ent.get("type") != "item":
        raise ValueError("item_id 不是已登记的物品实体")
    core = ((ent.get("data") or {}).get("core") or {})
    cur = core.get("count")
    if isinstance(cur, bool) or not isinstance(cur, int):
        raise ValueError("物品未启用计数（core.count 未设置）")
    new = cur + delta
    if new < 0:
        raise ValueError(f"数量不足（当前 {cur}）")
    state.update_entity(eid, {"core": {"count": new}}, source=source)
    return new


def _pc_id(pc) -> str:
    return str((pc or {}).get("id") or "").strip() if isinstance(pc, dict) else ""


def _fresh(state, pc) -> dict:
    """优先用 state 里的当前 PC（防调用方手里的 pc 快照过期）；读不到用入参。"""
    pid = _pc_id(pc)
    if pid:
        try:
            ent = state.get_entity(pid)
            if isinstance(ent, dict):
                return ent
        except Exception:      # noqa: BLE001 - 只读防呆：读不到用入参
            pass
    return pc


def _write(state, pc, values, source: str = "inventory") -> None:
    """唯一落库面：整列表写回 `core.possessions`（经 state.update_entity）。"""
    pid = _pc_id(pc)
    if not pid:
        raise ValueError("物品栏写入需要 PC 实体 id")
    state.update_entity(pid, {"core": {"possessions": list(values)}},
                        source=source)


def add(state, pc, entity_id, *, source: str = "inventory") -> bool:
    """把 entity_id 加入物品栏；已持有 → 幂等返回 False（不写 state）。"""
    eid = str(entity_id if entity_id is not None else "").strip()
    if not eid:
        return False
    cur = ids(_fresh(state, pc))
    if eid in cur:
        return False
    cur.append(eid)
    _write(state, pc, cur, source=source)
    return True


def remove(state, pc, entity_id, *, source: str = "inventory") -> bool:
    """从物品栏移除 entity_id；未持有 → 返回 False（不写 state）。

    设计签名是 `remove(pc, entity_id)`；这里额外要求 state，是为了让
    删除同样经 `state.update_entity` 走唯一写入路径，
    不靠就地改字典。调用方传当前 PC 实体即可。
    """
    eid = str(entity_id if entity_id is not None else "").strip()
    if not eid:
        return False
    cur = ids(_fresh(state, pc))
    if eid not in cur:
        return False
    _write(state, pc, [x for x in cur if x != eid], source=source)
    return True


def replace(state, pc, entity_ids, *, source: str = "inventory") -> list[str]:
    """一次性整表替换（新局初始化 / 离线迁移唯一批量写）。

    运行期增删**只走 add/remove**，不要用本函数做「读-改-写」绕过幂等语义。
    返回实际写入的 ID 列表（保序去重、去空值）。
    """
    values: list[str] = []
    for value in (entity_ids or []):
        eid = str(value if value is not None else "").strip()
        if eid and eid not in values:
            values.append(eid)
    _write(state, pc, values, source=source)
    return values


def ensure_owned(state, pc, name, brief: str = "", source: str = "inventory"):
    """确保同名 item 实体存在并加入物品栏；返回 `(entity_id, created, added)`。

    · 已有同名实体 → 复用（created=False），不重复建；
    · 已持有该实体 → added=False（幂等，不写 state）；
    · 建实体失败 → 异常原样抛给调用方（调用方按各自 fail 姿势拒绝 / 只 trace）。
    `source` 同时用于实体创建审计与物品栏写入审计（保调用方 provenance）。
    """
    eid, created = _item_entities.ensure_item_entity(
        state, name, brief=brief, source=source)
    added = add(state, pc, eid, source=source)
    return eid, created, added


# ============================================================
# 存档快照只读投影（main.py 存档详情；不 restore 引擎）
# ============================================================
def names_from_snapshot(snapshot, values) -> list[str]:
    """快照 `{entities: {id: entity}}` + ID 列表 → 显示名列表。只读。"""
    ents = {}
    if isinstance(snapshot, dict) and isinstance(snapshot.get("entities"), dict):
        ents = snapshot["entities"]
    return _display_names_from_entities(ents, values)


def core_with_names(snapshot, core) -> dict:
    """PC `core` 的显示副本：`possessions` 换成显示名，其它字段原样。只读。"""
    out = dict(core) if isinstance(core, dict) else {}
    out["possessions"] = names_from_snapshot(snapshot, out.get("possessions") or [])
    return out
