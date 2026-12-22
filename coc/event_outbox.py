# -*- coding: utf-8 -*-
"""事件 outbox 队列骨架（2026-12-13）
====================================

定位
----
「状态同步提交，事件/审计异步」里的**事件缓冲队列**：把待投递事件先写进
StateStore 扩展类型 ``outbox``，由（尚未实现的）worker 后续 claim/ack/fail。
本模块**只是队列**——不接 apply / engine / 工具网关，不生成叙事、不调 LLM。

存储
----
``state.typed_data.outbox``（扩展类型，首次入队时 register_type）::

    key = outbox_id（"obx_<uuid4hex>"）
    value = {
        "outbox_id": str,
        "event_id": str,          # 显式传入或 uuid4hex（生成后固定）
        "kind": str,              # 事件类型（本模块不解释）
        "payload": Any,           # 原样存（StateStore 深拷贝隔离）
        "status": "pending" | "in_flight" | "delivered" | "dead",
        "attempts": int,          # fail 次数（claim/ack 不计数）
        "error": str,             # 最近一次失败原因（截断 ERROR_LIMIT）
        "created_at": float,
        "updated_at": float,
        "next_attempt_at": float, # 0 = 立即可取；fail(retry_after=N) 后退避到 now+N
        "delivered_at": float,    # 未投递 = 0.0
    }

接口（全部是模块级函数，state 由调用方注入；不持有全局单例）
------------------------------------------------------------
· ``enqueue(state, kind, payload, event_id=None) -> outbox_id``
  - 显式 ``event_id`` 已存在 → 返回已有 ``outbox_id``，**零写入**（去重）；
  - ``event_id=None`` → 每次生成唯一 uuid4hex（同一 kind/payload 重复入队是
    两条独立事件，不按内容判重）；
  - 只写 ``outbox`` 一个扩展类型；**自己开事务**（原子）。
· ``enqueue_in_tx(state, kind, payload, event_id=None) -> outbox_id``
  - 与 ``enqueue`` **同语义**（显式 id 去重、kind 空 → ValueError、payload 原样存），
    但**不自己开事务**：注册类型 + 写一条记录，供**已在事务内**的调用方复用外层
    事务（如 ``coc.event_apply`` 的状态与入队同事务）；
  - 调用方必须自己持有 ``StateStore.transaction()``；本函数抛错时不自动回滚，
    原子性由外层事务提供。
· ``claim(state, limit=10) -> list[dict]``
  - 取 ``status=pending`` 且 ``next_attempt_at <= now`` 的记录，按 created_at
    （同秒按 outbox_id）升序，最多 limit 条；
  - 命中的记录标 ``in_flight`` 并返回其副本；已在 in_flight/delivered/dead
    的不会被重复取；
  - 无到期记录 → 返回 ``[]``，零写入。
· ``ack(state, outbox_id) -> bool``
  - 标 ``delivered``；已 delivered → True（幂等，零写入）；不存在 / dead → False。
· ``fail(state, outbox_id, error, retry_after=0) -> bool``
  - ``attempts += 1``、记 error；``attempts >= MAX_ATTEMPTS`` → ``dead``，
    否则回 ``pending`` 并按 ``retry_after`` 秒退避（0 = 立即可重取）；
  - delivered / dead / 不存在 → False（不复活）。
· ``pending_count(state) -> int``
  - 数 ``status=pending`` 的条数（**含退避中的 pending**；是否到期由 claim 判）。

不变量
------
· **enqueue 包事务 / enqueue_in_tx 不开事务**：``enqueue`` 自己开
  ``state.transaction()`` 并在事务内复核去重；``enqueue_in_tx`` 只供已在事务内
  的调用方（复用外层事务）——StateStore 不支持嵌套，二次开事务会抛
  ``StateStoreError``。
· **所有写走** ``state.transaction()``：enqueue/claim/ack/fail 的每一次
  ``set_data`` 都在事务内；任何一步抛异常 → 整批回滚（如 claim 标了第 1 条、
  第 2 条抛错 → 第 1 条也退回 pending）。``enqueue_in_tx`` 的写入归属调用方
  的外层事务，入队失败随外层一起回滚。
· **不写其他状态**：只写 ``outbox`` 扩展类型；不建实体、不写标签 / 事件日志 /
  clock / world_foundation，不改轮次。事务提交本身会追加
  ``transaction_commit`` 审计（StateStore 既有语义，不是本模块另写状态）。
· **不预判**：kind/payload 原样存取，不解释事件类型、不校验业务字段、不判
  成败、不补默认 payload。
· **读只读**：``_records`` 经公开 ``state.snapshot()`` 取 typed_data 副本，
  不碰 StateStore 私有字段。

边界
----
· 不接 ``coc.event_apply`` / ``engine.game_loop`` / 工具网关；不写 worker、
  不起线程 / 定时器、不做网络或文件 IO；
· 不 import ``main`` / KP；只依赖标准库与注入的 StateStore 公开方法；
· 不支持嵌套事务（StateStore 既有约束）：调用方若已在事务内，请复用外层事务。

宪法依据
--------
· 分工原则：程序只管「事件排没排队、取没取走、投没投递、失败几次」这些客观
  是否；事件内容与叙事应该由 AI/上层决定，队列不解释、不改写。
· 程序=物理支柱 / 唯一写点：队列状态只经 StateStore 的 ``set_data`` 写入，
  且整批原子（事务），不留半写；``enqueue_in_tx`` 复用调用方外层事务
  （不嵌套、不另开），状态与队列同成同回滚。
· AI 判断权保留：队列不预判事件该不该发、不替 worker 决定重试策略之外的
  内容；只按调用方给的 kind/payload 存。
· 有序度：失败不吞——原文存 error、超限转 dead 保留记录；无到期记录返回空，
  不空转、不主动清理。
· 剃刀原理：单表、无索引缓存、无后台、无新工具；去重只在显式 event_id 上做
  （没有具体问题不按内容哈希判重）。
· 开关法：本模块不被生产路径 import 时引擎行为逐字不变；删除本文件即退场。
"""
from __future__ import annotations

import time
import uuid

STATE_TYPE = "outbox"          # 扩展类型落点（不进 CORE_STATE_TYPES 冻结表）
SOURCE = "event_outbox"        # set_data 审计 source
MAX_ATTEMPTS = 3               # fail 次数达到该值 → dead
ERROR_LIMIT = 500              # error 原文字符上限（只截断，不改写）
OUTBOX_ID_PREFIX = "obx_"

STATUS_PENDING = "pending"
STATUS_IN_FLIGHT = "in_flight"
STATUS_DELIVERED = "delivered"
STATUS_DEAD = "dead"


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _records(state) -> dict[str, dict]:
    """读 outbox 全表（公开 snapshot 的副本；坏档 → 空表，不抛）。"""
    typed = _as_dict(state.snapshot().get("typed_data"))
    table = _as_dict(typed.get(STATE_TYPE))
    return {str(k): v for k, v in table.items() if isinstance(v, dict)}


def _ensure_type(state) -> None:
    """注册 outbox 类型（幂等；扩展类型，不进冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="事件 outbox 队列：pending/in_flight/delivered/dead（异步投递缓冲）")


def _find_by_event_id(records: dict[str, dict], event_id: str) -> dict | None:
    for record in records.values():
        if _text(record.get("event_id")) == event_id:
            return record
    return None


def enqueue_in_tx(state, kind, payload, event_id=None) -> str:
    """在**调用方已有的事务内**入队一条事件（本函数不开事务）。

    供已在 ``state.transaction()`` 内的调用方复用外层事务（如同一事务里既写
    状态又入队）。语义与 ``enqueue`` 一致：显式 ``event_id`` 已存在 → 返回已有
    ``outbox_id``（零写入）；``kind`` 为空 → ValueError；payload 原样存。

    **原子性由调用方提供**：本函数抛错时不自动回滚，已写内容随外层事务的
    回滚边界一起退；事务外调用 = 直接写（无原子性，调用方自负）。
    """
    kind = _text(kind)
    if not kind:
        raise ValueError("kind 不能为空")
    eid = _text(event_id) or uuid.uuid4().hex

    # 事务内复核：同一显式 event_id 只留一条（并发时后到者复用先到者）。
    existing = _find_by_event_id(_records(state), eid)
    if existing is not None:
        return _text(existing.get("outbox_id"))

    now = time.time()
    outbox_id = OUTBOX_ID_PREFIX + uuid.uuid4().hex
    record = {
        "outbox_id": outbox_id,
        "event_id": eid,
        "kind": kind,
        "payload": payload,
        "status": STATUS_PENDING,
        "attempts": 0,
        "error": "",
        "created_at": now,
        "updated_at": now,
        "next_attempt_at": 0.0,
        "delivered_at": 0.0,
    }
    _ensure_type(state)
    state.set_data(STATE_TYPE, outbox_id, record, source=SOURCE)
    return outbox_id


def enqueue(state, kind, payload, event_id=None) -> str:
    """入队一条事件，返回 outbox_id；显式 event_id 重复 → 返回已有 id（零写入）。

    kind 为空 → ValueError（调用方错误，不静默丢弃）；payload 原样存。
    自己开事务（事务内核为 ``enqueue_in_tx``）；显式 id 重复时连事务都不开，
    保证「零写入」逐字成立。
    """
    kind = _text(kind)
    if not kind:
        raise ValueError("kind 不能为空")
    eid = _text(event_id) or uuid.uuid4().hex

    existing = _find_by_event_id(_records(state), eid)
    if existing is not None:
        return _text(existing.get("outbox_id"))

    with state.transaction():
        return enqueue_in_tx(state, kind, payload, event_id=eid)


def claim(state, limit=10) -> list[dict]:
    """取到期 pending 并标 in_flight，返回记录副本列表；无到期 → []（零写入）。"""
    limit = _int(limit, 0)
    if limit <= 0:
        return []
    now = time.time()
    due = []
    for record in _records(state).values():
        if _text(record.get("status")) != STATUS_PENDING:
            continue
        if _float(record.get("next_attempt_at"), 0.0) > now:
            continue
        due.append(record)
    due.sort(key=lambda r: (_float(r.get("created_at"), 0.0),
                            _text(r.get("outbox_id"))))
    due = due[:limit]
    if not due:
        return []

    claimed: list[dict] = []
    with state.transaction():
        for record in due:
            oid = _text(record.get("outbox_id"))
            current = _as_dict(state.get_data(STATE_TYPE, oid, None))
            if _text(current.get("status")) != STATUS_PENDING:
                continue                      # 事务内复核：只认仍 pending 的
            current["status"] = STATUS_IN_FLIGHT
            current["updated_at"] = time.time()
            state.set_data(STATE_TYPE, oid, current, source=SOURCE)
            claimed.append(dict(current))
    return claimed


def ack(state, outbox_id) -> bool:
    """确认投递：pending/in_flight → delivered；已 delivered 幂等 True；
    不存在 / dead → False。"""
    oid = _text(outbox_id)
    if not oid:
        return False
    current = _as_dict(state.get_data(STATE_TYPE, oid, None))
    if not current:
        return False
    if _text(current.get("status")) == STATUS_DELIVERED:
        return True
    if _text(current.get("status")) == STATUS_DEAD:
        return False

    with state.transaction():
        current = _as_dict(state.get_data(STATE_TYPE, oid, None))
        if not current:
            return False
        status = _text(current.get("status"))
        if status == STATUS_DELIVERED:
            return True
        if status == STATUS_DEAD:
            return False
        now = time.time()
        current["status"] = STATUS_DELIVERED
        current["delivered_at"] = now
        current["updated_at"] = now
        current["error"] = ""
        current["next_attempt_at"] = 0.0
        state.set_data(STATE_TYPE, oid, current, source=SOURCE)
    return True


def fail(state, outbox_id, error, retry_after=0) -> bool:
    """记一次失败：attempts+1；未超限 → pending（可退避），超限 → dead。

    delivered / dead / 不存在 → False（不复活已终结记录）。
    """
    oid = _text(outbox_id)
    if not oid:
        return False
    current = _as_dict(state.get_data(STATE_TYPE, oid, None))
    if not current:
        return False
    if _text(current.get("status")) in (STATUS_DELIVERED, STATUS_DEAD):
        return False
    delay = max(0.0, _float(retry_after, 0.0))

    with state.transaction():
        current = _as_dict(state.get_data(STATE_TYPE, oid, None))
        if not current:
            return False
        if _text(current.get("status")) in (STATUS_DELIVERED, STATUS_DEAD):
            return False
        attempts = _int(current.get("attempts"), 0) + 1
        now = time.time()
        dead = attempts >= MAX_ATTEMPTS
        current["attempts"] = attempts
        current["error"] = _text(error)[:ERROR_LIMIT]
        current["status"] = STATUS_DEAD if dead else STATUS_PENDING
        current["updated_at"] = now
        current["next_attempt_at"] = 0.0 if dead else now + delay
        state.set_data(STATE_TYPE, oid, current, source=SOURCE)
    return True


def pending_count(state) -> int:
    """当前 pending 条数（含退避中未到期的 pending；只读）。"""
    return sum(1 for record in _records(state).values()
               if _text(record.get("status")) == STATUS_PENDING)
