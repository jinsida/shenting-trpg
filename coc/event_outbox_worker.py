# -*- coding: utf-8 -*-
"""outbox 单轮 drain worker（2026-12-13）
========================================

定位
----
``coc.event_outbox`` 只负责「事件排没排队」，本模块负责**搬一轮**：

    每条：claim → handler(record) → 成功 ack / 异常或 False fail（超限 dead）

代码里不写 ``sleep``、不建线程 / 定时器、不接 ``coc.event_apply`` /
``engine.game_loop`` / 工具网关，也不解释事件内容。谁调它、多久调一次、
handler 里做什么，全部由调用方决定（单轮 drain，进程内同步返回）。

接口
----
``drain_once(state, handler, limit=10) -> dict``

· 从 ``event_outbox.claim`` 取最多 ``limit`` 条到期 pending（claim 自己会标
  ``in_flight``）；逐条把**记录副本**交给 ``handler(record)``；
· ``handler`` 返回 ``False`` → ``fail``（可重试，``retry_after=0``，下一轮可再取）；
  返回其他值（含 ``None``）→ ``ack``（delivered）；
· ``handler`` 抛 ``Exception`` → ``fail``，异常类型与原文写进 outbox 的
  ``error``（截断规则沿用 ``event_outbox.ERROR_LIMIT``），**不静默丢弃**；
· 第 ``event_outbox.MAX_ATTEMPTS`` 次 fail 后由 outbox 自动转 ``dead``；
· 返回::

      {"claimed": int, "acked": int, "failed": int, "dead": int}

  口径是**互斥分桶**，恒有 ``claimed == acked + failed + dead``：

  - ``failed`` = 本轮失败但仍是 pending（可重试）；
  - ``dead``   = 本轮失败且已到 MAX_ATTEMPTS，outbox 已把状态置 dead；
  - ``acked``  = 本轮成功确认。

· ``limit <= 0`` / 空队列 → 四个计数全 0，零写入；
· ``handler`` 不可调用 → ``TypeError``，在 claim 之前抛出，零写入。

不变量
------
· **全走事务**：worker 自己不做任何直接写入；claim / ack / fail 的每一次
  ``set_data`` 都在 ``StateStore.transaction()`` 内（event_outbox 既有语义）。
  handler 在 claim 与 ack/fail 之间执行，处于事务之外——handler 若要写状态，
  由它自己（或上层）按 StateStore 约束开事务，worker 不替它兜底、不预判。
· **不吞异常**：只捕获 handler 的 ``Exception`` 并记账；handler 抛
  ``BaseException``（如 KeyboardInterrupt / SystemExit）或 claim / ack / fail
  自身抛错时一律原样上抛，不改写成「成功」。被中断那一轮已 claim 的记录保持
  ``in_flight``，由调用方决定后续（本模块不做恢复线程 / 扫描）。
· **不预判**：不解释 kind/payload、不判事件该不该应用、不补默认值；
  handler 的返回值只有「显式 False = 失败」这一条语义。
· **不写其他状态**：只经 event_outbox 写 ``outbox`` 扩展类型；不建实体、
  不写标签 / 事件日志 / clock / 地基，不改轮次。
· **不重试自己**：一次调用只 claim 一轮；不做退避计算、不做定时器、不做
  后台线程，重试节奏由调用方决定。

边界
----
· handler 必须是同步可调用对象；本模块不 await、不调度协程；
· 不 import ``main`` / KP；不依赖 ``coc.event_apply`` / engine 业务模块；
· 单进程单线程语义：不提供并发去重、不做租约 / 超时回收。

宪法依据
--------
· 分工原则：worker 只管「取了没、投没投、失败几次」这些客观是否；事件内容
  与叙事应该由注入的 handler / 上层决定，worker 不解释、不改写。
· 程序=物理支柱 / 唯一写点：所有队列状态只经 ``event_outbox`` 的公开函数写，
  而它们全部走 ``StateStore.transaction()``；worker 没有第二条写路径。
· AI 判断权保留：worker 不预判事件该不该发、handler 该做什么；只按 handler
  的显式 False / 异常做程序层记账，其余一律视为已确认。
· 有序度：失败不吞（类型 + 原文入 outbox），超限转 dead 保留记录；空队列
  直接返回，不空转、不主动清理 in_flight。
· 剃刀原理：薄包装，复用 outbox 的 MAX_ATTEMPTS / ERROR_LIMIT / 状态机；
  不新增表、缓存、线程、重试框架。
· 开关法：不被生产路径 import 时引擎行为逐字不变；删除本文件即退场。
"""
from __future__ import annotations

from . import event_outbox as outbox

RETURN_FALSE_ERROR = "handler returned False"
ACK_FAILED_ERROR = "ack 失败：记录不存在或已是终态"


def _counts() -> dict:
    return {"claimed": 0, "acked": 0, "failed": 0, "dead": 0}


def _limit(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _error_text(exc: BaseException) -> str:
    """异常类型 + 原文（只拼装，不截断；截断由 event_outbox.fail 负责）。"""
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _fail(state, outbox_id: str, error: str, result: dict) -> None:
    """记一次失败，并按失败后的真实状态归入 failed / dead。

    ``event_outbox.fail`` 自己会做 attempts+1 / 超限转 dead / error 截断；
    这里只读回状态，确认这一条是否已经终结。fail 抛错则原样上抛。
    """
    outbox.fail(state, outbox_id, error)
    current = state.get_data(outbox.STATE_TYPE, outbox_id, None)
    status = current.get("status") if isinstance(current, dict) else ""
    if status == outbox.STATUS_DEAD:
        result["dead"] += 1
    else:
        result["failed"] += 1


def drain_once(state, handler, limit=10) -> dict:
    """搬一轮：claim → handler → ack/fail；返回分桶计数（见模块 docstring）。"""
    if not callable(handler):
        raise TypeError("handler 必须可调用")

    result = _counts()
    limit = _limit(limit)
    if limit <= 0:
        return result

    records = outbox.claim(state, limit=limit)
    result["claimed"] = len(records)

    for record in records:
        outbox_id = str(record.get("outbox_id") or "")
        try:
            outcome = handler(record)
        except Exception as exc:            # 只接普通异常；BaseException 原样上抛
            _fail(state, outbox_id, _error_text(exc), result)
            continue

        if outcome is False:                # 显式 False 才是「失败可重试」
            _fail(state, outbox_id, RETURN_FALSE_ERROR, result)
            continue

        if outbox.ack(state, outbox_id):
            result["acked"] += 1
        else:
            # 记录在 handler 执行期间消失 / 被置 dead：仍按失败记账，
            # 但不复活已终结记录（fail 对 dead / 不存在返回 False）。
            _fail(state, outbox_id, ACK_FAILED_ERROR, result)

    return result
