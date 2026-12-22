# -*- coding: utf-8 -*-
"""物品实体最小写入面：确保「物品栏里的名字」有同名 type=item 实体。

目标：新局初始 possessions 每件建 item 实体；`trunk__add_possession` 未命中
`resolve_item_mention` 时先建实体再入栏，创建失败 → 拒绝，不写裸字符串。
**物品栏存 entity_id 由 inventory 统一读写（本模块只负责实体本身）。**

职责边界
--------
· 只做「同名 item 实体是否存在 / 不存在则新建」这一步确定性事实落库；
  name/brief 由调用方给出（新局来自角色卡，写路径来自输入名/canonical name）。
  本模块不解析称呼、不猜别名、不生成叙事。
· 不写 possessions、不碰 PC；入栏仍由调用方走唯一写入面 `coc.inventory`
  （add / ensure_owned）。
· 新建失败向上抛异常（不吞）：调用方各自选择 fail 姿势——
  新局只 trace 不阻断；写路径拒绝入栏。
· 只按 `core.name` 精确比较（去首尾空白，不比内部空白）：名字由调用方定，
  实体化不承担「不同称呼归一」职责（那是 item_identity 的事）。

宪法依据
--------------------------------------------------
· 程序=物理支柱：「物品在世界上有实体」是客观世界法则，程序强制落地；
  程序只落已给出的 name/brief，不替 AI 判断这件物品是什么/该叫什么。
· 分工原则：程序管客观是否（同名实体在不在），AI 管叙事应该（怎么称呼、
  怎么获得、物品内容）。
· 盲 AI 原则：本模块不注册工具、不注入上下文、不向 AI 输出系统词。
· 剃刀原理：只加两个最小函数（查同名 / 确保存在），不建索引、不做别名
  归并、不做旧档批量迁移；两个调用方各自数行接入。
· 有序度：查同名为精确匹配、读坏档按「没有」处理并交给调用方的 fail 姿势，
  不抛新异常类型、不追求全覆盖。
"""
from __future__ import annotations


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def find_item_entity(state, name):
    """按 `core.name` 精确查同名 item 实体（含 scene_only）；无则 None（只读）。

    读失败按「没有」处理（有序度：坏档不阻断；是否继续新建由调用方决定）。
    """
    wanted = _text(name)
    if not wanted:
        return None
    try:
        entities = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按没有
        return None
    for ent in entities:
        if not isinstance(ent, dict) or ent.get("type") != "item":
            continue
        core = ((ent.get("data") or {}).get("core") or {})
        if _text(core.get("name")) == wanted:
            return ent
    return None


def ensure_item_entity(state, name, brief="", source="item_entities"):
    """确保同名 item 实体存在；返回 `(entity_id, created)`。

    · 已存在 → 原样返回旧实体 id（created=False）：不重复创建、不改旧 brief；
    · 不存在 → `state.create_entity("item", ...)` 新建（created=True）；
    · 创建失败 → 异常原样抛给调用方（调用方拒绝 / 只 trace）。
    """
    name = _text(name)
    if not name:
        raise ValueError("物品实体名不能为空")
    found = find_item_entity(state, name)
    if found is not None:
        return str(found.get("id") or ""), False
    eid = state.create_entity(
        "item", {"core": {"name": name, "brief": _text(brief)}},
        source=source)
    return eid, True
