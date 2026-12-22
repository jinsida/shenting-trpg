# -*- coding: utf-8 -*-
"""M1.3 测试用事件写入面：``apply_event``（2026-12-13）
=====================================================

把「原语事件」变成 StateStore 写入的**唯一入口（测试路径）**：

    event_schema.validate_event(event)
      → event_apply.apply_event(state, event, round_no, rules=None)
      → StateStore

本批支持七类事件：

================  ====================================  ==========================
type              输入                                  写入
================  ====================================  ==========================
``change_hp``     ``delta``（int；0 = no-op）；可选   PC ``core.hp``，clamp 0..hp_max；
                  ``injury_key`` / ``evidence``        传 ``rules`` → ``rules.set_hp(pc, new)``；
                  （负 delta 的受伤举证）              ``delta < 0`` 且带 key/evidence →
                                                       同一事务写 ``injury_claims``
``change_san``    ``delta``（非零 int；clamp 后同值    PC ``core.san``，clamp 0..san_max；
                  → 不写）；可选 ``cause``            **只经** ``rules.set_san(pc, new)``；
                                                       ``rules=None`` → 拒（``no_rules``），
                                                       **无**直写旁路
``change_mp``     ``delta``（非零 int；clamp 后同值    PC ``core.mp``，clamp 0..mp_max；
                  → 不写）；可选 ``cause``            ``mp_max`` 缺省 → ``pow//5``
                                                       （与创卡派生同口径），再兜底当前
                                                       ``mp``；**只经** ``rules.set_mp``；
                                                       ``rules=None`` → 拒（``no_rules``），
                                                       **无**直写旁路
``item_appeared`` ``item_name``（非空 str）+ 可选       ``item_entities.ensure_item_entity``
                  ``brief`` / ``place``                建 item 实体；``set_placement(
                                                       scene_id=落点场景)`` 补空坐标；
                                                       **不进 possessions**；无场景 →
                                                       拒（``no_current_scene``），零写入
``acquire_item``  ``item_name``（非空 str，≤40 字，     ``inventory.ensure_owned(brief="玩家获得")``
                  **且必须是已登记 item 实体**）        （复用同名实体 + 入栏）
                                                        + ``set_placement(owner_kind="holder",
                                                          owner_id=pc 实体 id)`` 转随身
                                                          （scene_id 空，持有≠在场）
``drop_item``     ``item_name``（非空 str，≤40 字，     ``inventory.remove``（物品栏唯一删口）
                  **必须已登记且 PC 已持有**）           + ``set_placement(owner_kind="void",
                                                          owner_id="", scene_id="",
                                                          parent_id="")`` 清归属/坐标
                                                          （实体保留；未登记/未持有 → 拒，零写）
``check_request`` ``skill`` / 可选 ``difficulty``       不写状态（交 check 链）
================  ====================================  ==========================

返回形态（固定四键）：``{"ok", "applied", "reason", "event_id"}``。

不变量
------
· **幂等**：只有**显式** ``event_id`` 才查重——同一显式 id 重复 apply 直接返回
  ``applied=False``，不二次写；**无显式 id 每次应用**（每次生成唯一 uuid4），
  同轮同 delta 的两次事件不会被吞掉。幂等标记仍存 StateStore 扩展类型
  ``event_apply``（随快照持久化，可按 event_id 回溯 type/round/source）；
  无 id 事件同样记本次生成的唯一 id 供审计，但不据此判重。
· **事务**：每次真正写入都包在顶层 ``StateStore.transaction()`` 里；任一步
  抛异常 → 全部回滚（实体、物品栏、幂等标记、审计一并退），返回 ``ok=False``。
· **同事务入队**（2026-12-13，``enqueue=True``）：handler 与幂等标记写完后，
  **同一** ``transaction()`` 内调 ``event_outbox.enqueue_in_tx(
  kind="event_applied", payload=event, event_id=event_id)``——状态与 outbox
  同成、同回滚；入队抛错 → 状态整笔回滚、``ok=False``；同一显式 ``event_id``
  不重复入队（outbox 按 id 去重，零写入）。默认 ``enqueue=False``：不写
  outbox，行为与旧版逐字相同；无状态事务的路径不入队（``check_request`` /
  显式 id 重复 / ``delta=0`` 捷径）。
· **受伤举证同事务**（2026-12-13，约定
  且事件带 ``injury_key`` / ``evidence`` 时，在**同一个顶层事务**里（HP 写完之后、
  幂等标记/outbox 之前）把 ``injury_key → {round, evidence, cause, severity}``
  写进 ``injury_claims``（表名/版本/键规则复用 ``coc.trunk_tools``）；claim 写失败
  → 整笔回滚（HP、幂等标记、outbox 一并退），返回 ``ok=False``。键缺省时按
  ``trunk_tools.derive_injury_key(evidence, cause)`` 计算；``delta >= 0``（治疗/
  恢复）不写 claim，事件里的 key/evidence 被忽略。**判定重复**仍由工具层
  ``trunk_tools.change_hp`` 负责（apply 只落账，不做第二套判重）。
· **同值不写**：``change_hp`` 的 ``new == cur``（含 delta=0 / clamp 到边界）不
  update；delta=0 在 validate 前按 no-op 返回 ``ok=True, applied=False``，零写入。
· **HP 归属**：``change_hp`` 传入 ``rules`` 时只经 ``rules.set_hp(pc, new)`` 写
  （与 ``trunk__change_hp`` / ``strict_commit`` 同一个 HP 写者）；``rules=None``
  保留直写 ``core.hp``，**仅测试路径**（代码内标 test-only）。传了 ``rules`` 却
  没有 ``set_hp`` → ``AttributeError``，事务回滚 ``ok=False``，不静默退回直写
  （否则等于绕过 owner）。
· **SAN 归属**：``change_san`` **只经** ``rules.set_san(pc, new)`` 写（与规则引擎
  同一个 SAN 写者）；``rules=None`` → ``ok=False reason=no_rules``，**零写入**。
  SAN 不保留直写旁路——没有 test-only 直写口（否则等于绕过 owner）。clamp 上限
  由本层给 ``0..san_max``：``rules.set_san`` 自身只兜底 ``>=0``、不收 ``san_max``。
  ``change_mp`` **只经** ``rules.set_mp(pc, new)`` 写（MP 唯一写者，与 SAN 同口径）；
  ``rules=None`` → ``ok=False reason=no_rules``，**零写入**，**无**直写旁路。
  clamp 上限由本层给 ``0..mp_max``：``mp_max`` 缺省 → ``pow//5``（``rule.attributes``
  的 ``POW``，与 ``rules_engine.roll_stats``/``character_setup`` 的创卡派生同口径，
  下限 1），``POW`` 也缺 → 兜底当前 ``mp``；同值（含 clamp 到边界）不写。
  MP 不落 ``injury_claims``（不是伤情），不伪造证据字段。
· **名称帽**：``acquire_item`` 名称 >40 字 → ``ok=False reason=name_too_long``，
  零写入（与 ``trunk__add_possession`` 的 40 字帽同口径，取「拒」不截断）。
· **物品入世必须绑场景**（2026-12-13）：``item_appeared`` 先解析落点场景——
  ``event.place`` 优先（place 实体 id 或精确名，必须解析成功），否则场景指针
  （``entity_scan.get_active_scene``），再退 ``clock.now.place``；解析不到 →
  ``ok=False reason=no_current_scene``（``place`` 给了但无效 →
  ``invalid_place``），**零写入、不建实体**（不造"坐标为空"的物品）；有场景 →
  建实体 + ``set_placement(scene_id)`` 同一事务。
· **物品分工**（2026-12-13）：``item_appeared`` = 把物品放进世界（建实体 +
  归落点场景，**不入栏**）；``acquire_item`` = 玩家获得**已登记**物品，未登记 →
  ``ok=False reason=item_not_registered``、零写入（不去顺手造实体）；
 ``drop_item``= 玩家丢失/移除**已登记且已持有**的物品，
  未登记/未持有 → 拒绝零写入；成功经 ``inventory.remove`` 删栏 +
  ``placement`` 转 ``void``（实体仍在、不造物）。
· **获得即转随身**（2026-12-13 清坐标 / 唯一所属，
  ``ensure_owned`` 成功后对同一实体调
  ``set_placement(owner_kind="holder", owner_id=pc 实体 id)``——归属只写一处
  （item 唯一所属），``owner_kind=holder`` 时 scene_id 不作归属、场景坐标被清空
  （持有是「随身」，不是「在场」，两投影不并存）。转归属与入栏在**同一事务**：
  写失败 → 整笔回滚（物品栏/幂等标记/outbox 一并退，``ok=False``）。
  已是 holder+本 PC 且坐标已空 → 不写（重复 acquire 幂等）；坐标/归属只经
  ``entity_model.set_placement``（placement 唯一写者）。依据：分工原则（程序维护
  归属与坐标一致，不替 AI 叙事）、有序度（不保留「已持有却仍在场景」的自相矛盾
  状态）、剃刀（不加 owner 表/开关，owner 落在既有 placement 上）。
· **可拒绝**：PC 缺失 / hp 或 san 或 mp 非整数 / schema 不通过 / 名称超帽 /
  物品未登记 / ``drop_item`` 未持有 / ``change_san`` 或 ``change_mp`` 未传
  ``rules``（``no_rules``）/ ``item_appeared`` 无当前场景或无效 ``place`` →
  ``ok=False`` 且零写入（``item_appeared`` 是世界事件，不要求 PC）。
· **不产叙事**：只改状态，不生成文本、不写 bus trace。
· **不判成败**：``check_request`` 只回答「收到」；不掷骰、不写结果。

边界
----
· 不接 engine / game_loop / 工具网关；不删工具旁路；不注册新工具；
· 只调 ``event_outbox.enqueue_in_tx`` 入队（复用本函数的外层事务，不自开事务）；
  不接 worker、不投递、不起线程；
· ``rules`` 只按鸭子类型用 ``set_hp(pc, new)`` / ``set_san(pc, new)`` /
  ``set_mp(pc, new)``，不 import ``coc.rules_engine``；
· 不做 ``register_entity``（本批范围外）；不建物品实体之外的任何实体；
· 坐标只经 ``entity_model.set_placement``（placement 唯一写者）补空 / 清空，
  不自己拼 coord、不搬已有坐标；落点场景只读（``event.place`` → 场景指针 →
  ``clock.now.place`` 兜底），不写场景指针；
· 只依赖 ``engine.event_schema``、``coc.inventory``、``coc.item_entities``、
  ``coc.entity_model``、``coc.entity_scan``（后三者只读/写已登记 owner）、
  ``coc.event_outbox``（只调 ``enqueue_in_tx``，不投递）与 StateStore 公开方法。

宪法依据
--------
· 分工原则：程序管客观是否（事件形状、PC 在不在、hp 数值、物品实体在不在），
  AI 管叙事应该（造了什么、怎么获得）；程序不碰剧情，apply 不产叙事、不判成败。
· 程序=物理支柱：一次事件的多个写必须原子（事务），不允许半写。
· AI 判断权保留：apply 只执行事件，不预判、不接管、不兜底（未登记物品不去补建）。
· 剃刀原理：四 handler 单表驱动，无缓存、无后台、无 IO。
· 开关法：默认 ``enqueue=False`` 时完全不写 outbox，引擎行为逐字不变；
  生产路径不 import 本模块时引擎行为逐字不变；删除本文件即退场。
· 有序度：坏输入返回 ``ok=False`` 不抛给调用方；失败原样回滚；``item_appeared``
  无当前场景 / 无效 ``place`` → 拒绝且零写入（不建"坐标为空"的实体、不猜别处）。
· 唯一写点 / 分工原则：HP 只有 ``rules.set_hp`` 一个写者；apply 注入 rules 后
  接入该写者，不新增第二条生产直写（``rules=None`` 仅测试路径）；SAN 只有
  ``rules.set_san`` 一个写者，``rules=None`` 直接拒（无直写旁路）；MP 只有
  ``rules.set_mp`` 一个写者，``rules=None`` 直接拒（无直写旁路）；物品实体建
  走 ``item_entities``、入栏走 ``inventory``、坐标走 ``entity_model.set_placement``。
· 盲 AI 原则：不注入提示词、不向 AI 输出系统词。
"""
from __future__ import annotations

import uuid

from coc import entity_model
from coc import entity_scan
from coc import event_outbox
from coc import inventory
from coc import item_entities
from engine.event_schema import validate_event

# 应用标记的扩展类型（StateStore.register_type，快照内持久化）。
# 显式 id → 兼作幂等键；无 id → 仅记本次唯一 id 供审计。
APPLIED_TYPE = "event_apply"
APPLIED_VERSION = 1

# enqueue=True 时写入 outbox 的事件类型（payload 原样存 event 本身）。
OUTBOX_KIND = "event_applied"

# 本批支持的事件类型（register_entity 等明确不在本批）。
SUPPORTED_EVENT_TYPES: tuple[str, ...] = (
    "change_hp",
    "change_san",
    "change_mp",
    "acquire_item",
    "drop_item",
    "check_request",
    "item_appeared",
)
_SUPPORTED = frozenset(SUPPORTED_EVENT_TYPES)

# 物品名单次长度帽：与 ``trunk__add_possession`` 的
# ``TUNABLE["trunk"]["possession_name_max_chars"]``（默认 40）同口径；
# apply 是测试写面，不引 config，显式记默认值，超帽必拒（不截断）。
ITEM_NAME_MAX_CHARS = 40


# ============================================================
# 小工具
# ============================================================
def _explicit_event_id(event) -> str:
    """事件里的显式 id（非空值转 str）；缺省/空白 → ``""``。"""
    if not isinstance(event, dict):
        return ""
    value = event.get("event_id")
    if value is None:
        return ""
    return str(value).strip()


def _round_no(round_no) -> int:
    """轮次归一为 int；坏值按 0（有序度：不因取整失败抛给调用方）。"""
    try:
        return int(round_no)
    except (TypeError, ValueError):
        return 0


def _result(ok: bool, applied: bool, reason: str, event_id: str) -> dict:
    return {
        "ok": bool(ok),
        "applied": bool(applied),
        "reason": str(reason or ""),
        "event_id": str(event_id or ""),
    }


def _source(event_id: str) -> str:
    """审计 source：带上 event_id，便于从 StateStore.audit 反查是哪条事件。"""
    return f"event_apply:{event_id}"


def event_id_for(event, round_no=0) -> str:
    """幂等键：优先 ``event["event_id"]``；无显式 id → 每次生成唯一 uuid4。

    · 显式 id（非空值，转 str）原样返回——生产者对「同一件事」复用同一 id，
      重放即按重复处理；
    · 无显式 id → ``uuid.uuid4().hex``：同一 event 同一 round 两次调用得到
      **不同** id，因此不会被按 payload 误判为重复（旧口径的漏洞）；
    · ``round_no`` 仅为兼容旧调用方保留，不再参与 id 计算。无 id 事件仍用
      本次生成的唯一 id 落审计标记，但 apply 不拿它查重。
    """
    explicit = _explicit_event_id(event)
    if explicit:
        return explicit
    return uuid.uuid4().hex


def _pc(state) -> dict | None:
    """当前玩家角色实体（取第一个 type=pc；只读副本）。"""
    for ent in state.list_entities():
        if isinstance(ent, dict) and ent.get("type") == "pc":
            return ent
    return None


def _is_zero_delta_change_hp(event) -> bool:
    """``change_hp`` delta=0：工具按同值写入接受，apply 对齐成 no-op。

    A4.3 schema 仍要求 delta 非零（本次不改 schema）：把 delta 换成 1 交给
    同一 ``validate_event`` 校验，其余字段 / 禁用字段照常判；只有「除零外
    完全合法」的 change_hp 才走 no-op 捷径（零写入，也不落幂等标记）。
    """
    if not isinstance(event, dict) or event.get("type") != "change_hp":
        return False
    delta = event.get("delta")
    if isinstance(delta, bool) or not isinstance(delta, int) or delta != 0:
        return False
    probe = dict(event)
    probe["delta"] = 1
    return bool(validate_event(probe)["ok"])


def _registered(state) -> None:
    """注册幂等标记类型（重复注册同版本是幂等的）。"""
    state.register_type(APPLIED_TYPE, APPLIED_VERSION, "M1.3 apply_event 幂等标记")


def _already_applied(state, event_id: str) -> bool:
    return state.get_data(APPLIED_TYPE, event_id, None) is not None


def _mark_applied(state, event_id: str, event_type: str, round_no: int,
                  source: str) -> None:
    """在事务内记应用标记：event_id(键) + type/round/source(值)。

    显式 id 事件据此判重；无 id 事件也落一条（唯一 id）供审计回溯。
    """
    _registered(state)
    state.set_data(
        APPLIED_TYPE, event_id,
        {"type": event_type, "round": round_no, "source": source},
        source=source,
    )


def _record_injury_claim(state, event: dict, round_no: int,
                         source: str) -> None:
    """``change_hp`` 负 delta 的受伤举证：同事务写 ``injury_claims``。

    · 只在 ``event["type"] == "change_hp"`` 且 ``delta < 0`` 时落账；
    · ``injury_key`` 缺省 → ``trunk_tools.derive_injury_key(evidence, cause)``
      （与工具层同一条键规则）；key/evidence 都没有 → 不写（不是举证事件）；
    · 表名/版本/写入函数复用 ``coc.trunk_tools``（同一张 ``injury_claims``，
      不另建表、不另设键）；写入落在调用方事务内，抛错即整笔回滚；
    · 只写不判：同 key/同 evidence 的拒绝仍由 ``trunk_tools.change_hp`` 在
      进事务前完成（apply 是执行面，不做第二套判重）。
    """
    if not isinstance(event, dict) or event.get("type") != "change_hp":
        return
    delta = event.get("delta")
    if isinstance(delta, bool) or not isinstance(delta, int) or delta >= 0:
        return
    key = str(event.get("injury_key") or "").strip()
    evidence = str(event.get("evidence") or "").strip()
    if not key and not evidence:
        return
    # 惰性 import：复用 trunk 的表结构/键规则；同时避免模块级循环依赖
    # （trunk_tools 只在 HP 开关 1 时才惰性 import 本模块）。
    from coc import trunk_tools
    if not key:
        key = trunk_tools.derive_injury_key(evidence, event.get("cause") or "")
    claim = {
        "round": _round_no(round_no),
        "evidence": evidence,
        "cause": str(event.get("cause") or ""),
        "severity": str(event.get("severity") or ""),
    }
    trunk_tools._record_injury_claim(state, key, claim, source=source)


# ============================================================
# 各事件 handler（只在事务内调用）
# ============================================================
def _change_hp(state, pc: dict, event: dict, source: str, rules=None) -> bool:
    """PC ``core.hp`` + delta，clamp 0..hp_max；返回是否发生状态变化。

    写入归属：``rules`` 非 None → 只调 ``rules.set_hp(pc, new)``（HP 唯一写者，
    与 ``trunk__change_hp`` / ``strict_commit`` 同口径）；``rules=None`` →
    直写 ``core.hp``，**test-only**（生产路径应注入 rules）。
    """
    core = ((pc.get("data") or {}).get("core") or {})
    cur = core.get("hp")
    if isinstance(cur, bool) or not isinstance(cur, int):
        raise ValueError("PC core.hp 不是整数")
    hp_max = core.get("hp_max", cur)
    if isinstance(hp_max, bool) or not isinstance(hp_max, int):
        hp_max = cur
    if hp_max < 0:
        hp_max = 0
    delta = event["delta"]
    new = max(0, min(hp_max, cur + int(delta)))
    if new == cur:
        return False                    # 同值（含 delta=0 / clamp 到边界）不写
    if rules is not None:
        rules.set_hp(pc, new)           # HP 唯一写者：clamp 后只经 owner 落状态
    else:
        # test-only：无 rules 注入时直写 core.hp（测试/旧调用方，不接生产装配）。
        state.update_entity(pc["id"], {"core": {"hp": new}}, source=source)
    return True


def _mp_max(core: dict, attrs: dict, cur: int) -> int:
    """MP 上限：``core.mp_max`` 优先；缺省按 ``POW//5`` 派生；再兜底当前 ``mp``。

    · 与创卡派生同口径（``rules_engine.roll_stats`` / ``character_setup``：
      ``mp = max(1, POW // 5)``）——属性读数取 ``data.rule.attributes["POW"]``；
    · ``mp_max`` / ``POW`` 不是整数（含 bool）→ 视为缺省，往下兜底；
    · 兜底链断开（POW 也没登记）→ 以当前 ``mp`` 为上限（与 ``_change_hp`` 的
      ``hp_max``、``_change_san`` 的 ``san_max`` 兜底同口径）；
    · 上限为负 → 按 0（不把负上限交给 clamp）。
    """
    mp_max = core.get("mp_max")
    if isinstance(mp_max, bool) or not isinstance(mp_max, int):
        mp_max = None
    if mp_max is None:
        pow_ = (attrs or {}).get("POW")
        if isinstance(pow_, bool) or not isinstance(pow_, int):
            mp_max = None
        else:
            mp_max = max(1, pow_ // 5)      # 创卡派生同口径（下限 1）
    if mp_max is None:
        mp_max = cur                        # 兜底：以当前 mp 为上限
    if mp_max < 0:
        mp_max = 0
    return mp_max


def _change_san(state, pc: dict, event: dict, source: str, rules) -> bool:
    """PC ``core.san`` + delta，clamp 0..san_max；返回是否发生状态变化。

    写入归属：**只调** ``rules.set_san(pc, new)``（SAN 唯一写者）。``rules=None``
    已在 ``apply_event`` 进事务前拒绝（``no_rules``，零写入），本函数假定
    ``rules`` 非 None；没有 ``set_san`` → ``AttributeError``，外层事务回滚。

    clamp 上限由本层给：``rules.set_san`` 只兜底 ``>=0``、不收 ``san_max``；
    ``san_max`` 缺省 / 非整数 → 以当前 ``san`` 为上限（与 ``_change_hp`` 的
    ``hp_max`` 兜底同口径），负上限按 0。同值（含 clamp 到边界）不写。
    """
    core = ((pc.get("data") or {}).get("core") or {})
    cur = core.get("san")
    if isinstance(cur, bool) or not isinstance(cur, int):
        raise ValueError("PC core.san 不是整数")
    san_max = core.get("san_max", cur)
    if isinstance(san_max, bool) or not isinstance(san_max, int):
        san_max = cur
    if san_max < 0:
        san_max = 0
    delta = event["delta"]
    new = max(0, min(san_max, cur + int(delta)))
    if new == cur:
        return False                    # 同值（含 clamp 到边界）不写
    rules.set_san(pc, new)              # SAN 唯一写者：clamp 后只经 owner 落状态
    return True


def _change_mp(state, pc: dict, event: dict, source: str, rules) -> bool:
    """PC ``core.mp`` + delta，clamp 0..mp_max；返回是否发生状态变化。

    写入归属：**只调** ``rules.set_mp(pc, new)``（MP 唯一写者）。``rules=None``
    已在 ``apply_event`` 进事务前拒绝（``no_rules``，零写入），本函数假定
    ``rules`` 非 None；没有 ``set_mp`` → ``AttributeError``，外层事务回滚
    （不静默退回直写，否则等于绕过 owner）。

    clamp 上限由本层给：``rules.set_mp`` 只兜底 ``>=0``、不收 ``mp_max``；
    ``mp_max`` 缺省 → ``POW//5``（创卡派生同口径），再兜底当前 ``mp``
    （见 ``_mp_max``）。同值（含 clamp 到边界）不写、不调 ``set_mp``。
    """
    core = ((pc.get("data") or {}).get("core") or {})
    cur = core.get("mp")
    if isinstance(cur, bool) or not isinstance(cur, int):
        raise ValueError("PC core.mp 不是整数")
    attrs = (((pc.get("data") or {}).get("rule") or {}).get("attributes") or {})
    delta = event["delta"]
    new = max(0, min(_mp_max(core, attrs, cur), cur + int(delta)))
    if new == cur:
        return False                    # 同值（含 clamp 到边界）不写
    rules.set_mp(pc, new)               # MP 唯一写者：clamp 后只经 owner 落状态
    return True


def _current_scene_id(state) -> str:
    """当前场景的 place 实体 id（只读）；无记录 / 对不上 → ``""``（不猜别处）。

    口径对齐 ``coc.item_identity._current_scene_id``：先读场景指针
    （``entity_scan.get_active_scene``），再退回 ``clock.now.place``
    （按 id / 精确名解析，且必须是已登记的 place 实体）。两路都坏 → ``""``。
    """
    try:
        pointer = entity_scan.get_active_scene(state) or {}
        scene_id = str(pointer.get("entity_id") or "").strip()
    except Exception:               # noqa: BLE001 - 只读防呆：读不到按无当前场景
        scene_id = ""
    if scene_id:
        return scene_id

    try:
        now = state.get_data("clock", "now", {}) or {}
        place = str(now.get("place") or "").strip() if isinstance(now, dict) else ""
        if not place:
            return ""
        ent = state.get_entity(place) or state.find_entity_by_name(place)
        if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
            return str(ent.get("id") or "")
    except Exception:               # noqa: BLE001 - 只读防呆
        pass
    return ""


def _resolve_place(state, value) -> str:
    """把 ``event.place``（place 实体 id 或精确名）解析为 place id；解析不到 → ``""``。

    · 只认**已登记**且 ``type=place`` 的实体：id 精确命中优先，其次按
      ``core.name`` 精确匹配（与 ``_current_scene_id`` 的 clock 兜底同口径）；
    · 不猜别名、不做前缀 / 模糊匹配——解析不到交给调用方拒绝（有序度：
      不冒充"在某处"，不把非 place 实体当场景）。
    """
    wanted = str(value or "").strip()
    if not wanted:
        return ""
    try:
        ent = state.get_entity(wanted)
        if not (isinstance(ent, dict) and str(ent.get("type") or "") == "place"):
            ent = state.find_entity_by_name(wanted)
        if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
            return str(ent.get("id") or "")
    except Exception:               # noqa: BLE001 - 只读防呆：读不到按无效 place
        pass
    return ""


def _item_appeared(state, event: dict, source: str, scene_id: str) -> bool:
    """``item_appeared``：建 item 实体 + 归落点场景；**不进 possessions**。

    · ``scene_id`` 由调用方先解析并保证非空（``event.place`` 优先，否则当前
      场景；无场景 / 无效 place 在进事务前就拒绝，零写入）；
    · 同名 item 已登记 → 复用（``item_entities`` 语义），不重复建；
    · 坐标只经 ``entity_model.set_placement(scene_id=落点场景)`` 补**空**坐标，
      已有坐标不覆盖（不搬动已放在别处的物品）；
    · 返回「本次是否发生写入」：建了实体 或 补了坐标。
    """
    eid, created = item_entities.ensure_item_entity(
        state, event["item_name"], brief=event.get("brief") or "", source=source)

    placed = False
    current = entity_model.get_placement(state, eid) or {}
    if not str(current.get("scene_id") or "").strip():
        entity_model.set_placement(state, eid, scene_id=scene_id)
        placed = True
    return bool(created or placed)


def _claim_item_owner(state, pc_id: str, entity_id: str) -> bool:
    """把已获得 item 的归属转成 ``holder``（PC 随身）；返回是否真变。

    · 只经 ``entity_model.set_placement(owner_kind="holder", owner_id=pc_id)``
      （placement 唯一写者；合并语义：场景坐标由 set_placement 按唯一所属清空）；
    · 已是「本 PC 持有 + 场景坐标空」→ 不写、返回 ``False``（重复 acquire 幂等）；
    · 不存在的实体 / 读取失败按「无坐标」处理（``False``，不抛）；
    · 写失败**不吞**：异常原样抛给调用方，由外层事务整笔回滚。
    """
    try:
        current = entity_model.get_placement(state, entity_id) or {}
    except Exception:               # noqa: BLE001 - 只读防呆：读不到按无归属
        current = {}
    entity_model.set_placement(state, entity_id,
                               owner_kind="holder", owner_id=pc_id)
    return (str(current.get("owner_kind") or "") != "holder"
            or str(current.get("owner_id") or "") != str(pc_id or "")
            or bool(str(current.get("scene_id") or "").strip()))


def _acquire_item(state, pc: dict, event: dict, source: str) -> bool:
    """只收**已登记** item（调用前已查）：复用 ``ensure_owned`` 入栏 + 转 holder 归属。

    入栏与转归属在调用方同一事务内：写归属抛错 → 整笔回滚，返回是否新增/变更。
    """
    eid, created, added = inventory.ensure_owned(
        state, pc, event["item_name"], brief="玩家获得", source=source)
    pc_id = str((pc or {}).get("id") or "") if isinstance(pc, dict) else ""
    claimed = _claim_item_owner(state, pc_id, eid)
    return bool(created or added or claimed)


def _drop_item(state, pc: dict, event: dict, source: str) -> bool:
    """物品丢失/移除：从 PC 物品栏删掉**已持有**的已登记 item，实体保留。

    · 调用前已校验：item 已登记且 PC 已持有（未登记/未持有在进事务前拒绝，
      零写入）；本函数内再次核对并抛错兜底，外层事务整笔回滚；
    · 删除只经 ``inventory.remove``（物品栏唯一删口）；归属/坐标只经
      ``entity_model.set_placement``（placement 唯一写者）转为 ``void`` 并清空
      场景/父坐标——丢失不是「还持有」也不是「放进当前场景」，保持唯一所属；
      两写在同一事务内，任一步失败全部回滚；
    · 不造实体、不改名、不删实体（「实体仍在」）。
    """
    ent = item_entities.find_item_entity(state, event["item_name"])
    eid = str((ent or {}).get("id") or "")
    if not eid:
        raise ValueError("item_not_registered")
    if not inventory.owns(pc, eid):
        raise ValueError("not_owned")
    removed = inventory.remove(state, pc, eid, source=source)
    if not removed:
        raise ValueError("not_owned")
    entity_model.set_placement(
        state, eid, importance="minor", scene_id="", parent_id="",
        owner_kind="void", owner_id="")
    return True


# ============================================================
# 公开入口
# ============================================================
def apply_event(state, event, round_no: int = 0, rules=None,
                enqueue: bool = False) -> dict:
    """把一条原语事件写入状态。

    · schema 不通过 / 非本批类型 / PC 缺失 / 数值坏形态 → ``ok=False``，零写入；
    · ``acquire_item`` 名称 >40 字 → ``ok=False reason=name_too_long``，零写入；
    · ``acquire_item`` 的物品未登记 → ``ok=False reason=item_not_registered``，零写入
      （先来 ``item_appeared`` 把物品放进世界，才允许获得）；
    · ``acquire_item`` 成功后把该 item 的归属转成 ``holder``（
      ``set_placement(owner_kind="holder", owner_id=pc id)``，同一事务）——持有后
      不再列场景物品（场景坐标按唯一所属清空）；写归属失败整笔回滚、``ok=False``；
    · ``acquire_item`` 与 ``drop_item`` 都只收已登记 item（未登记 →
      ``ok=False reason=item_not_registered``、零写入、不顺手造实体）；
    · ``drop_item`` 只收 PC **已持有** 的 item（未持有 → ``ok=False
      reason=not_owned``、零写入）；成功时同一事务内 ``inventory.remove`` 删栏
      + ``entity_model.set_placement(owner_kind="void", owner_id="",
      scene_id="", parent_id="")`` 清归属/坐标，实体保留（丢失不是仍持有、
      也不冒充放在当前场景）；写失败整笔回滚、``ok=False``；
    · ``item_appeared`` → 先解析落点场景（``event.place`` 优先，否则当前场景）；
      无场景 → ``ok=False reason=no_current_scene``、``place`` 无效 →
      ``ok=False reason=invalid_place``，均零写入；有场景 → 建实体 + 补空坐标
      （同一事务），**不入栏**；不要求 PC；
    · ``change_hp`` delta=0 → ``ok=True, applied=False``（工具同值写入的 no-op 对齐）；
    · ``change_hp`` delta<0 且带 ``injury_key`` / ``evidence`` → HP 落账的同一事务里
      写 ``injury_claims``（claim 写失败整笔回滚，``ok=False``）；delta>=0 不写 claim；
    · ``change_san`` 只经 ``rules.set_san(pc, new)`` 写（clamp 0..san_max）；
      ``rules=None`` → ``ok=False reason=no_rules``、零写入（SAN 无直写旁路）；
      clamp 后同值 → ``applied=False``（``no_state_change``，不调 set_san）；
    · ``change_mp`` 只经 ``rules.set_mp(pc, new)`` 写（clamp 0..mp_max；
      ``mp_max`` 缺省 → ``POW//5``，再兜底当前 ``mp``）；``rules=None`` →
      ``ok=False reason=no_rules``、零写入（MP 无直写旁路）；clamp 后同值 →
      ``applied=False``（``no_state_change``，不调 set_mp）；
    · **显式** ``event_id`` 已应用 → ``ok=True, applied=False``（跳过，不再写）；
      无显式 id → 每次都应用（各自生成唯一 id，仍记标记供审计）；
    · 新事件 → 顶层事务内执行 handler + 记应用标记；异常全回滚，``ok=False``；
    · ``check_request`` → ``ok=True, applied=False``，状态不动。

    ``rules``（可选，默认 None）：资源写者。非 None 时 ``change_hp`` 只调
    ``rules.set_hp(pc, new)``；``change_san`` 只调 ``rules.set_san(pc, new)``，
    ``change_mp`` 只调 ``rules.set_mp(pc, new)``，且 ``change_san`` / ``change_mp``
    缺 ``rules`` 直接拒绝。``change_hp`` 的 ``rules=None`` 保留直写
    （test-only，旧调用方兼容）。

    ``enqueue``（可选，默认 False）：True 时在同一状态事务内
    ``event_outbox.enqueue_in_tx(kind="event_applied", payload=event,
    event_id=event_id)``——状态与 outbox 同成同回滚；入队抛错 → 状态回滚、
    ``ok=False``；同一显式 ``event_id`` 不重复入队。无状态事务的路径
    （``check_request`` / 显式 id 重复 / ``delta=0`` 捷径）不入队。
    默认 False：不写 outbox，行为与旧版逐字相同。

    返回 ``{"ok", "applied", "reason", "event_id"}``；不产叙事、不判成败。
    """
    if not isinstance(event, dict):
        return _result(False, False, "event_not_object", "")

    explicit_id = _explicit_event_id(event)
    event_id = event_id_for(event, round_no)

    # delta=0 的 change_hp：工具接受为同值写入；apply 对齐为 no-op（零写入）。
    # PC 缺失仍按工具口径拒绝（change_hp 是 PC 事件）。
    if _is_zero_delta_change_hp(event):
        if _pc(state) is None:
            return _result(False, False, "no_pc", event_id)
        return _result(True, False, "no_state_change", event_id)

    verdict = validate_event(event)
    if not verdict["ok"]:
        return _result(False, False,
                       "invalid_event: " + "; ".join(verdict["errors"]),
                       event_id)

    event_type = event["type"]
    if event_type not in _SUPPORTED:
        return _result(False, False,
                       f"unsupported_event_type: {event_type}", event_id)

    # 物品名长度帽：与 trunk__add_possession 的 40 字帽同口径；超帽零写入。
    if (event_type in ("acquire_item", "drop_item")
            and len(event["item_name"].strip()) > ITEM_NAME_MAX_CHARS):
        return _result(False, False, "name_too_long", event_id)

    # 获得/丢失都只收已登记物品：未登记 → 拒绝且零写入（不顺手建实体，AI 判断权保留）。
    if (event_type in ("acquire_item", "drop_item")
            and item_entities.find_item_entity(state, event["item_name"]) is None):
        return _result(False, False, "item_not_registered", event_id)

    round_no = _round_no(round_no)
    # 只有显式 id 才查重：无 id 事件每次都是一件新事（同轮同 delta 不吞）。
    if explicit_id and _already_applied(state, event_id):
        return _result(True, False, "duplicate_event_id", event_id)

    if event_type == "check_request":
        return _result(True, False, "check_request", event_id)

    # item_appeared 是世界事件（KP 叙事造物），不要求 PC；其余写事件都需要 PC。
    pc = _pc(state)
    if event_type != "item_appeared" and pc is None:
        return _result(False, False, "no_pc", event_id)

    # 丢失只收 PC 已持有的已登记 item：未持有 → 拒绝且零写入（不替 AI 选、不造物）。
    if event_type == "drop_item":
        held_ent = item_entities.find_item_entity(state, event["item_name"])
        held_id = str((held_ent or {}).get("id") or "")
        if not held_id or not inventory.owns(pc, held_id):
            return _result(False, False, "not_owned", event_id)

    # SAN / MP 只有 rules.set_san / rules.set_mp 一个写者：无 rules 直接拒
    # （零写入，无直写旁路）。
    if event_type in ("change_san", "change_mp") and rules is None:
        return _result(False, False, "no_rules", event_id)

    # 物品入世必须绑场景：event.place 优先（必须解析成 place 实体），否则用
    # 当前场景（场景指针 → clock.now.place）。解析不到 → 拒绝、零写入，
    # 不建"坐标为空"的物品（不冒充"在某处"）。
    scene_id = ""
    if event_type == "item_appeared":
        place = str(event.get("place") or "").strip()
        if place:
            scene_id = _resolve_place(state, place)
            if not scene_id:
                return _result(False, False, f"invalid_place: {place}", event_id)
        else:
            scene_id = _current_scene_id(state)
            if not scene_id:
                return _result(False, False, "no_current_scene", event_id)

    source = _source(event_id)
    try:
        with state.transaction():
            if event_type == "change_hp":
                changed = _change_hp(state, pc, event, source, rules)
                # 受伤举证：与 HP/幂等标记/outbox 同一事务（失败整笔回滚）。
                _record_injury_claim(state, event, round_no, source)
            elif event_type == "change_san":
                changed = _change_san(state, pc, event, source, rules)
            elif event_type == "change_mp":
                changed = _change_mp(state, pc, event, source, rules)
            elif event_type == "item_appeared":
                changed = _item_appeared(state, event, source, scene_id)
            elif event_type == "drop_item":
                changed = _drop_item(state, pc, event, source)
            else:                       # acquire_item（_SUPPORTED 内唯一剩余）
                changed = _acquire_item(state, pc, event, source)
            _mark_applied(state, event_id, event_type, round_no, source)
            # 同事务入队：复用本事务，不自开（StateStore 不支持嵌套）。
            # 入队抛错 → with 块异常 → 整笔回滚 → ok=False（含状态与幂等标记）。
            if enqueue:
                event_outbox.enqueue_in_tx(
                    state, OUTBOX_KIND, event, event_id=event_id)
    except Exception as exc:            # noqa: BLE001 - 事务已回滚，返回失败即可
        return _result(False, False,
                       f"apply_error: {type(exc).__name__}: {exc}", event_id)

    return _result(True, changed, "" if changed else "no_state_change", event_id)
