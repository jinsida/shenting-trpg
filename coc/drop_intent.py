# -*- coding: utf-8 -*-
"""drop_item 意图处理器：``handle_drop``
=====================================================

把 L1 已解析出的 ``intent`` 落成一次物品归属转移：

    intent（intent=action，verb∈放下词表）
      → 目标解析：只在 **PC 已持有** 的 item 里找
          a. ``intent.target`` 精确 = 已持有 item 名/别名 → 用它；
          b. 否则在 ``text`` 中找已持有 item 名/别名的最长命中：
             唯一 → 用它；多个实体同为最长 → ``ambiguous_target``；
             无命中 → ``not_owned``；
      → 无当前场景（指针/clock 都解析不到已登记 place） → ``no_current_scene``；
      → 同一事务：
          ``inventory.remove(state, pc, item_id)``（拦里删掉）
          + ``entity_model.set_placement(item_id, owner_kind="scene",
                                        owner_id=<scene>, scene_id=<scene>)``
      → ``ok=True, applied=True, reason=""``。

返回形态（固定五键）::

    {"ok": bool,        # 动作是否成功（未处理也算 True：不是失败）
     "handled": bool,   # 是否属于本处理器范围（放下动词 + action 意图）
     "applied": bool,   # 是否发生状态写入（remove + placement 同事务成功）
     "reason": str,     # 未处理/失败原因；成功为 ""
     "event_id": str}   # 本处理器不产事件链 → 恒为 ""（保留五键同形）

口径
----
· **只处理形式**：``intent["intent"] == "action"`` 且
  ``intent["action"]["verb"]`` 属于 :data:`DROP_VERBS`；其余意图 / 非放下动词
  → ``handled=False``，**不写状态**（交给下游/下一个处理器）。
· **目标只在已持有里找**：候选集 = PC ``core.possessions`` 里的 item 实体
  （``inventory.ids`` → 实体表过滤 ``type=item``）。世界里的场景物品、
  未登记名字、NPC/place 一概不参与匹配；靶子不在栏里 → ``not_owned``
  （不顺手入栏、不替 AI 猜「它说的是不是那件」）。
· **精确 target 优先，完整输入补全**：先按 ``intent.target`` 精确对已持有
  item 的 ``core.name``，再对别名（名称优先，均取登记序）；精确没命中才在
  ``text``（完整玩家输入）里做字面**最长命中**。不做分词/词性/近义归并。
· **歧义一律拒**：同一精确名/别名命中多件已持有 item，或多个实体在 text 里
  同为最长命中 → ``ok=False reason=ambiguous_target``、零写入（不替 AI 选）。
· **无场景拒**：当前场景先读场景指针 ``entity_scan.get_active_scene``，无指针
  退回 ``clock.now.place``；只有解析成**已登记 place 实体**才算有场景
  （``set_placement`` 的 scene_id 只收已登记 place）。解析不到 →
  ``ok=False reason=no_current_scene``、零写入（不把物品丢进不存在的场景）。
· **同事务双写**：``inventory.remove`` 与 ``entity_model.set_placement`` 包在
  同一个 ``state.transaction()`` 里——任一步失败整笔回滚（物品栏/审计/幂等
  全部退回），返回 ``ok=False reason="drop_error: <异常类型>: <原文>"``；
  异常不抛给调用方（有序度）。
· **写入只走既有唯一写口**：删除走 ``inventory.remove``（物品栏唯一删口）；
  归属/坐标走 ``entity_model.set_placement``（placement 唯一写者），本模块
  不就地改字典、不新增状态类型、不注册工具。
· **成功即 ``owner_kind="scene"``**：归属从 holder 转回 scene，``owner_id`` 与
  ``scene_id`` 都写当前场景 id（唯一所属：一件东西同一时刻只有一个归属，
  场景物品不再保留「随身」两套）。
· **不产事件链**：drop 是归属转移，本切片没有对应原语事件；``event_id`` 恒为
  ``""``，不伪造 id 供追溯（审计已由两条既有写口的 ``source`` 覆盖）。
· **不读 KP 正文**：``text`` 只在已持有 item 的已知称呼里做字面匹配。

边界
----
· 不接 ``engine/game_loop``、不注册工具、不改提示词、不切换默认；
· 不做 give / container / 无主（void）转移；不改 take；
· 不造物、不建场景、不设 scene.active、不搬其它物品；
· 不产叙事、不写 bus trace、不读写存档/日志。

宪法依据
--------
· 分工原则：程序管客观是否（意图形式、这件东西在不在 PC 栏里、当前场景在
  不在、text 里出现的是哪件已持有 item 的称呼）；「丢在哪、怎么丢、叙事结果」
  归 AI；程序不碰剧情、不碰叙事文本。
· AI 判断权保留：只执行已解析的意图；未持有 / 无场景 / 多解 → 拒绝，不替 AI
  选、不预判、不兜底。
· 程序=物理支柱：归属转移必须是原子的（remove 与 placement 同一事务，不允许
  「栏里没了、场景里也没有」的半写）；坐标只经唯一写者 ``set_placement``。
· 开关法：生产路径不 import 本模块时引擎行为逐字不变；删除本文件即退场。
· 剃刀原理：单入口 + 一张放下词表 + 只读场景判定 + 一次字面最长命中；
  无缓存、无后台、无 IO、不建索引、不新增状态类型。
· 有序度：坏输入 / 无场景 / 读失败 / 事务失败一律按拒绝返回（ok=False），
  不抛给调用方；歧义同样拒绝；失败整笔回滚不留半态。
· 唯一所属（item 归属收口）：成功即 ``owner_kind="scene"`` 且
  ``owner_id=scene_id=当前场景``，与 acquire 的 holder 语义对称。
· 盲 AI 原则：不注册工具、不注入上下文、不向 AI 输出系统词。
"""
from __future__ import annotations

from coc import entity_model
from coc import entity_scan
from coc import inventory

# 放下动词表（约定 §一.1 逐字）：只收这些 verb，其余不处理。
DROP_VERBS: tuple[str, ...] = ("放下", "放在", "丢下", "丢掉", "扔下", "留在")
_DROP_VERB_SET = frozenset(DROP_VERBS)

REASON_NOT_OWNED = "not_owned"
REASON_NO_CURRENT_SCENE = "no_current_scene"
REASON_AMBIGUOUS_TARGET = "ambiguous_target"
REASON_DROP_ERROR = "drop_error"


# ============================================================
# 小工具（只读）
# ============================================================
def _text(value) -> str:
    """非字符串/None 归一为空串，其余去首尾空白。"""
    return str(value if value is not None else "").strip()


def _pc(state) -> dict | None:
    """当前玩家角色实体（取第一个 type=pc；只读）。"""
    try:
        for ent in state.list_entities():
            if isinstance(ent, dict) and ent.get("type") == "pc":
                return ent
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无 PC
        pass
    return None


def _current_scene(state) -> tuple[str, str]:
    """当前场景 ``(place 实体 id, 名字)``；解析不到已登记 place → ``("", "")``。

    · 场景指针 = ``entity_scan.get_active_scene`` 的 ``entity_id``（只读）；
    · 无指针退回 ``clock.now.place``（id 或精确名都认，取到的必须是 place）；
    · 与 take 的差：**只认已登记 place 实体**——drop 要写
      ``placement.scene_id``，而 ``set_placement`` 只收已登记 place；地名兜底
      但未登记成实体 → 按「无当前场景」拒绝，不写半截坐标。
    · 任何读异常按无场景（有序度：不抛给调用方）。
    """
    try:
        pointer = entity_scan.get_active_scene(state) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        pointer = {}
    if isinstance(pointer, dict):
        pid = _text(pointer.get("entity_id"))
        if pid:
            try:
                ent = state.get_entity(pid)
            except Exception:      # noqa: BLE001 - 只读防呆
                ent = None
            if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
                core = ((ent.get("data") or {}).get("core") or {})
                return pid, _text(core.get("name")) or _text(pointer.get("name"))
            return "", ""

    try:
        now = state.get_data("clock", "now", {}) or {}
        place = _text(now.get("place")) if isinstance(now, dict) else ""
        if not place:
            return "", ""
        ent = state.get_entity(place) or state.find_entity_by_name(place)
        if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
            core = ((ent.get("data") or {}).get("core") or {})
            return _text(ent.get("id")), _text(core.get("name")) or place
        return "", ""
    except Exception:      # noqa: BLE001 - 只读防呆
        return "", ""


def _result(ok: bool, handled: bool, applied: bool, reason: str,
            event_id: str = "") -> dict:
    return {
        "ok": bool(ok),
        "handled": bool(handled),
        "applied": bool(applied),
        "reason": str(reason or ""),
        "event_id": str(event_id or ""),
    }


# ============================================================
# 候选集与目标匹配（只在 PC 已持有的 item 里找）
# ============================================================
def _held_items(state, pc) -> list[dict]:
    """PC ``core.possessions`` 里的 item 实体（保栏内顺序，只读）。

    只认 ``type=item`` 的已登记实体；栏里的坏 id / 非 item 引用跳过
    （不写 state、不去修复栏）。取实体用 ``state.get_entity``（深拷贝）。
    """
    try:
        item_ids = inventory.ids(pc)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    for eid in item_ids:
        try:
            ent = state.get_entity(eid)
        except Exception:      # noqa: BLE001 - 只读防呆
            ent = None
        if isinstance(ent, dict) and str(ent.get("type") or "") == "item":
            out.append(ent)
    return out


def _item_names(state, ent: dict) -> list[str]:
    """item 的已知称呼：``core.name`` + ``core.aliases`` + entity_entry alias 条目。

    只读别名面（刻意不经 ``entity_model.list_aliases``：后者会 ``ensure_types``
    写注册表，破坏本模块「失败零写入」的口径）；读法与 ``coc.take_intent`` 的
    ``_item_names`` 同源（同样的实体形状、同样的只读面）。去空、去重、保登记序；
    不做近义归并（称呼归一仍是 AI 的职责）。
    """
    out: list[str] = []
    try:
        core = ((ent.get("data") or {}).get("core") or {})
    except Exception:      # noqa: BLE001 - 只读防呆
        core = {}
    name = _text(core.get("name"))
    if name:
        out.append(name)
    try:
        raw = core.get("aliases")
        if isinstance(raw, (list, tuple)):
            out.extend(_text(a) for a in raw)
        eid = _text(ent.get("id"))
        if eid:
            data = state.get_data("entity_entry", eid, {}) or {}
            for row in data.get("entries") or []:
                if isinstance(row, dict) and row.get("kind") == "alias":
                    out.append(_text(row.get("content")))
    except Exception:      # noqa: BLE001 - 只读防呆
        pass
    return [n for n in dict.fromkeys(out) if n]


def _exact_items(state, held: list[dict], target: str) -> list[dict]:
    """``intent.target`` 精确匹配已持有 item 名/别名；返回命中实体列表。

    · 精确名优先于精确别名（与 take 的匹配顺序同口径）；
    · 返回**全部**命中实体，由调用方判决：1 件 → 用它；多件 → 歧义拒绝。
    """
    if not target:
        return []
    names: list[tuple[dict, list[str]]] = [
        (ent, _item_names(state, ent)) for ent in held]
    by_name = [ent for ent, ns in names
               if _text(((ent.get("data") or {}).get("core") or {})
                        .get("name")) == target]
    if by_name:
        return by_name
    return [ent for ent, ns in names if target in ns]


def _match_text(state, text: str, held: list[dict]) -> tuple[dict | None, str]:
    """在 ``text`` 里找已持有 item 名/别名的最长字面命中。

    · 唯一实体最长 → ``(item, "")``；
    · 多个实体同为最长 → ``(None, ambiguous_target)``（不替 AI 选）；
    · 无命中 / 空 text → ``(None, not_owned)``。
    """
    if not text:
        return None, REASON_NOT_OWNED
    hits: list[tuple[int, str, dict]] = []
    for ent in held:
        eid = _text(ent.get("id"))
        for name in _item_names(state, ent):
            if name and name in text:
                hits.append((len(name), eid, ent))
    if not hits:
        return None, REASON_NOT_OWNED
    longest = max(length for length, _eid, _ent in hits)
    best = [(eid, ent) for length, eid, ent in hits if length == longest]
    if len({eid for eid, _ent in best}) > 1:
        return None, REASON_AMBIGUOUS_TARGET
    return best[0][1], ""


# ============================================================
# 公开入口
# ============================================================
def handle_drop(state, intent, round_no: int = 0, text=None) -> dict:
    """处理一条 drop_item 意图（见模块 docstring 的口径与返回形态）。

    只处理 ``intent=action`` 且 verb 属于 :data:`DROP_VERBS`；其余返回
    ``handled=False``（不写状态）。drop 意图下：

    · 目标解析：只在 ``inventory.ids(pc)`` 指向的已持有 item 里找；先
      ``intent.target`` 精确（名优先、别名次之），未命中时在 ``text``（完整
      玩家输入）里做已持有 item 的**最长命中**；
    · 空 target + 空 text / 未命中 / 未持有 → ``not_owned``，零写入；
    · 同一称呼命中多件已持有 item，或多个实体同为最长命中 →
      ``ambiguous_target``，零写入（不猜）；
    · 无当前场景（指针与 clock 都解析不到已登记 place） →
      ``no_current_scene``，零写入（先判目标、后判场景：未持有优先报
      ``not_owned``）；
    · 成功：同一 ``state.transaction()`` 内 ``inventory.remove``（栏里删）
      + ``entity_model.set_placement(owner_kind="scene", owner_id=scene,
      scene_id=scene)``（归属转回场景）；写失败整笔回滚，返回
      ``ok=False reason="drop_error: <异常类型>: <原文>"``。

    ``round_no`` 只为与 take/事件写面同签名，本模块不写轮次；``text`` 是可选
    完整输入（接生产时由调用方传 ``_llm_input``）。``event_id`` 恒为 ``""``
    （本切片无 drop 原语事件，不伪造 id）。
    """
    if not isinstance(intent, dict) or intent.get("intent") != "action":
        return _result(True, False, False, "")

    action = intent.get("action")
    if not isinstance(action, dict):
        return _result(True, False, False, "")

    verb = _text(action.get("verb"))
    if verb not in _DROP_VERB_SET:
        return _result(True, False, False, "")

    target = _text(action.get("target"))
    text = _text(text)
    pc = _pc(state)
    if pc is None:
        return _result(False, True, False, REASON_NOT_OWNED)
    held = _held_items(state, pc)
    if not target and not text:
        return _result(False, True, False, REASON_NOT_OWNED)

    item = None
    if target:
        exact = _exact_items(state, held, target)
        if len(exact) > 1:
            return _result(False, True, False, REASON_AMBIGUOUS_TARGET)
        if exact:
            item = exact[0]
    if item is None:
        item, reason = _match_text(state, text, held)
        if item is None:
            return _result(False, True, False, reason)

    item_id = _text(item.get("id"))
    if not item_id:
        return _result(False, True, False, REASON_NOT_OWNED)

    scene_id, _scene_name = _current_scene(state)
    if not scene_id:
        return _result(False, True, False, REASON_NO_CURRENT_SCENE)

    if not inventory.owns(pc, item_id):
        return _result(False, True, False, REASON_NOT_OWNED)

    # 归属转移与栏内删除必须同成同回滚：任一步抛错 → 事务整笔恢复。
    try:
        with state.transaction():
            removed = inventory.remove(state, pc, item_id, source="drop_intent")
            if not removed:
                raise ValueError("item_not_in_inventory")
            entity_model.set_placement(
                state, item_id,
                owner_kind="scene", owner_id=scene_id, scene_id=scene_id)
    except Exception as exc:            # noqa: BLE001 - 事务已回滚，返回失败即可
        return _result(False, True, False,
                       f"{REASON_DROP_ERROR}: {type(exc).__name__}: {exc}")

    return _result(True, True, True, "")
