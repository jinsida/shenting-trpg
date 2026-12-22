# -*- coding: utf-8 -*-
"""资源变动统一入口 ``resource_change``
=========================================================


历史
----
本模块原只有 ``change_hp``（HP 唯一入口 上一刀把 trunk/strict
收到这里）。本刀把它**升格**为资源通用入口，而不是给 HP 再开一个并列原语：

    resource_change(state, resource, delta, cause="", source="hp_change",
                    evidence=None, event_id=None, round_no=0, rules=None,
                    enqueue=False, injury_key=None, severity=None) -> dict

    · ``resource`` 是**注册表键**（``RESOURCE_HANDLERS``），不是 if 分支：
      查注册表 → 命中处理器 → 交处理器；未命中 → ``unsupported_resource``。
    · 已注册三个资源：``"hp"`` → ``_hp``（``change_hp`` 事件）、
      ``"san"`` → ``_san``（``change_san`` 事件）、``"mp"`` → ``_mp``
。
    · ``change_hp(state, delta, ...)`` 保留为**兼容别名**（同参数、同返回、
      行为逐字不变），内部即 ``resource_change(state, "hp", delta, ...)``。

为什么是升格而不是并存
----------------------
同一资源（HP）若同时存在 ``change_hp`` 与 ``resource_change("hp")`` 两条
独立写路径，就是「同资源两原语」——事件形状/校验/幂等会出现两套真值。
本刀只留**一个实现、一个分派口**：``change_hp`` 不含任何独立逻辑，只转发。

HP 处理器 ``_hp``（原 ``change_hp`` 的实现，逐字搬入）
-----------------------------------------------------
    → 事件 {"type": "change_hp", "delta": delta, ...}
    → event_apply.apply_event(state, event, round_no, rules, enqueue)
    → 原样返回 apply 的结果（四键 {"ok", "applied", "reason", "event_id"}）

SAN 处理器 ``_san``
----------------------------------------
    → 事件 {"type": "change_san", "delta": delta, ...}
    → event_apply.apply_event(...) → 只经 rules.set_san(pc, new) 落 SAN，
      clamp 0..san_max；``rules=None`` → apply 返回 ``no_rules``（零写入）。
    · SAN **没有** test-only 直写旁路，也不给 ``change_hp`` 那套受伤举证：
      ``evidence`` / ``injury_key`` / ``severity`` 为统一处理器签名而接收，
      **不写进 change_san 事件**（SAN 不落 ``injury_claims``，不伪造字段）。
    · ``source`` 缺省沿用 facade 的 ``"hp_change"``；SAN 处理器把它改写为
      ``"san_change"``（不冒用 HP 入口身份），显式传入的其它 source 原样保留。
    · 事件只带非空字段：``cause`` / ``source`` / ``event_id``（缺省不带，
      与旧事件形状一致；schema 对 change_san 只强制 ``delta``）。

MP 处理器 ``_mp``
--------------------------------------
    → 事件 {"type": "change_mp", "delta": delta, ...}
    → event_apply.apply_event(...) → 只经 rules.set_mp(pc, new) 落 MP，
      clamp 0..mp_max（``mp_max`` 缺省 → ``POW//5``，再兜底当前 ``mp``）；
      ``rules=None`` → apply 返回 ``no_rules``（零写入）。
    · 与 SAN 同一姿态：没有 test-only 直写旁路，也不给受伤举证字段——
      ``evidence`` / ``injury_key`` / ``severity`` 为统一处理器签名而接收、
      **不写进 change_mp 事件**（MP 不落 ``injury_claims``，不伪造字段）。
    · ``source`` 沿用 facade 共享缺省 ``"hp_change"`` 时改写为 ``"mp_change"``
      （不冒用 HP 入口身份）；显式传入的其它 source 原样保留。

事件字段（只有非空才写，缺省 = 不带，与旧事件形状一致）：

============  ====================================================
字段          来源 / 语义
============  ====================================================
delta         必填；非零 int（0 = 同值写入，apply 按 no-op 接受）
event_id      显式幂等键；缺省 → apply 每次生成唯一 uuid4
cause         受伤来源（叙事分类；apply 只落 claim，不判语义）
evidence      本轮草稿里的受伤证据原句（apply 只在 delta<0 落 claim）；
              结算/机械伤害（source=settlement/mechanical）无草稿原句 →
              允许缺省/None（见「不变量 · 无举证来源」）
injury_key    受伤判重键；缺省由工具层/apply 按 evidence+cause 派生
severity      受伤档位（none/minor/...；由上调方映射 delta 后透传）
source        调用者标识（缺省 ``"hp_change"``）：写进事件供 outbox /
              审计消费方区分入口；apply 不消费
============  ====================================================

返回
----
四键：事件组装后由 apply 原样给出——``{"ok", "applied", "reason",
"event_id"}``。约定允许四/五键；本实现取四键直传，不另加结果字段
（facade 不替 apply 判成败）。

**未支持资源**：不查表外、不猜默认、不写状态——直接返回四键
``{"ok": False, "applied": False, "reason": "unsupported_resource",
"event_id": ""}``（零写入；不进 apply、不造事件、不落幂等标记）。

不变量
------
· **唯一写点**：本模块不写 StateStore；HP 仍在 apply 事务内只经
  ``rules.set_hp``（传 rules 时），SAN 只经 ``rules.set_san``（且必须有
  rules）；状态/幂等标记/claim/outbox 的原子性全部由 apply 保证，facade
  不做第二套事务、不做半写兜底。
· **字段保留**：trunk 开关 1 原有的 event_id / injury_key / evidence /
  cause / severity 逐字段透传（``injury_key`` / ``severity`` 是约定九参
  之后追加的可选关键字，仅用于保留旧事件字段；缺省不带 = 旧事件形状）。
· **无举证来源**：``source="settlement"``（严格提交骰点结算）与
  ``source="mechanical"``（规则/机械伤害）由程序按骰点/规则定损，不来自
  草稿正文 → ``evidence=None`` 合法，apply 不落 ``injury_claims``（不是举证
  事件）。facade **不新增** evidence 闸门：trunk 的举证/判重仍只在
  ``trunk_tools.change_hp``（本模块不放宽、不复制、不改变其要求）。
· **失败原文**：apply 的 ok/applied/reason/event_id 不改造、不翻译；
  apply 内部异常自行回滚并返回 ``ok=False``，facade 不吞、不改写。
  未支持资源也不伪造「已应用」——ok/applied 双 False + reason 原文。
· **不 import main / game_loop / strict_commit**：facade 只依赖
  ``coc.event_apply``；不接生产装配，不注册工具。
· **开关法**：只在被显式调用时生效；trunk 关态（缺省 0）不 import 本模块，
  引擎行为逐字不变；删除本文件即退场。
· **注册表只读**：``RESOURCE_HANDLERS`` 是模块级常量表；注册 ``hp`` / ``san`` /
  ``mp``，不提供运行时注册口（无必要不增实体）。

边界
----
· 不判 delta/evidence/severity 语义（形状交 event_schema，举证/判重交
  trunk_tools，落账交 apply）；
· 不读 KP 正文、不产叙事、不写 prompts/logs/saves；
· strict_commit 的 HP 结算已迁到本 facade（``source``/``cause``=settlement、
  ``evidence=None``）；trunk 默认开关（缺省 1）不动、不打包；
· 本刀只补 MP 原语（change_mp / rules.set_mp / resource_change("mp")），不做
  条件系统，不注册 MP 工具，不切默认，不跑 30。

宪法依据
--------
· 分工原则：程序管客观是否（事件形状、HP/SAN 数值、clamp、资源是否受支持），
  facade 不判剧情/伤情真假（evidence 只透传）。
· AI 判断权保留：是否受伤、伤多重、叫什么伤、掉多少 SAN 由 KP 报；facade/apply
  不预判、不接管、不兜底。
· 程序=物理支柱：一次写仍是一个事务（apply 保证），多入口共用一个事件
  形状与一个写者（HP → ``rules.set_hp``；SAN → ``rules.set_san``）。
· 剃刀原理：不新增表/开关/后台；注册表只放已实现资源，未支持资源直接拒
  （「没有具体问题就不加」——未知资源等有需求再加表项）。
· 开关法：被调用才生效；trunk 关态零装配（不 import 本模块）。
· 有序度：坏输入交 apply/schema 判；未知资源按「不支持」拒，facade 不抛、
  不猜默认值、不做全量别名兼容（hp/san/mp 同义写法不在本刀）。
"""
from __future__ import annotations

from coc import event_apply

# apply 的固定四键（facade 原样返回；这里只用于文档/测试对照）。
RESULT_KEYS: tuple[str, ...] = ("ok", "applied", "reason", "event_id")

# 未支持资源的固定返回（零写入；不伪造 applied/event_id）。
UNSUPPORTED_REASON = "unsupported_resource"


def _text(value) -> str:
    """非空值转 str 并去首尾空白；None/空 → ``""``（= 不写该字段）。"""
    if value is None:
        return ""
    return str(value).strip()


def _unsupported() -> dict:
    """未支持资源：四键齐、ok/applied 双 False、reason 原文、零写入。"""
    return {"ok": False, "applied": False,
            "reason": UNSUPPORTED_REASON, "event_id": ""}


def _hp(state, delta, *, cause="", source="hp_change", evidence=None,
        event_id=None, round_no=0, rules=None, enqueue=False,
        injury_key=None, severity=None) -> dict:
    """HP 处理器（注册表 ``RESOURCE_HANDLERS["hp"]``）：组装 change_hp 事件。

    参数/语义与升格前的 ``change_hp`` 逐字一致（见模块 docstring 字段表）。
    """
    event = {"type": "change_hp", "delta": delta}

    cause = _text(cause)
    if cause:
        event["cause"] = cause

    source = _text(source)
    if source:
        event["source"] = source

    evidence = _text(evidence)
    if evidence:
        event["evidence"] = evidence

    injury_key = _text(injury_key)
    if injury_key:
        event["injury_key"] = injury_key

    severity = _text(severity)
    if severity:
        event["severity"] = severity

    event_id = _text(event_id)
    if event_id:
        event["event_id"] = event_id

    return event_apply.apply_event(
        state, event, round_no=round_no, rules=rules, enqueue=enqueue)


def _san(state, delta, *, cause="", source="san_change", evidence=None,
         event_id=None, round_no=0, rules=None, enqueue=False,
         injury_key=None, severity=None) -> dict:
    """SAN 处理器（注册表 ``RESOURCE_HANDLERS["san"]``）：组装 change_san 事件。

    · 事件只带 ``delta`` + 非空 ``cause`` / ``source`` / ``event_id``；
    · ``evidence`` / ``injury_key`` / ``severity`` 接收但**不写事件**（SAN
      不落 ``injury_claims``；统一处理器签名，不伪造字段）；
    · ``rules=None`` 不在这里拦——交 apply 判 ``no_rules``（唯一判定点，
      facade 不复制规则）；
    · ``source`` 沿用 facade 共享缺省 ``"hp_change"`` 时改写为
      ``"san_change"``（不冒用 HP 入口身份）；显式传入的其它 source 保留。
    """
    event = {"type": "change_san", "delta": delta}

    cause = _text(cause)
    if cause:
        event["cause"] = cause

    source = _text(source)
    if source == "hp_change":           # facade 共享缺省 = HP 身份，不冒用
        source = "san_change"
    if source:
        event["source"] = source

    event_id = _text(event_id)
    if event_id:
        event["event_id"] = event_id

    return event_apply.apply_event(
        state, event, round_no=round_no, rules=rules, enqueue=enqueue)


def _mp(state, delta, *, cause="", source="mp_change", evidence=None,
        event_id=None, round_no=0, rules=None, enqueue=False,
        injury_key=None, severity=None) -> dict:
    """MP 处理器（注册表 ``RESOURCE_HANDLERS["mp"]``）：组装 change_mp 事件。

    · 事件只带 ``delta`` + 非空 ``cause`` / ``source`` / ``event_id``；
    · ``evidence`` / ``injury_key`` / ``severity`` 接收但**不写事件**（MP
      不是伤情，不落 ``injury_claims``；统一处理器签名，不伪造字段）；
    · ``rules=None`` 不在这里拦——交 apply 判 ``no_rules``（唯一判定点，
      facade 不复制规则）；
    · ``source`` 沿用 facade 共享缺省 ``"hp_change"`` 时改写为
      ``"mp_change"``（不冒用 HP 入口身份）；显式传入的其它 source 保留。
    """
    event = {"type": "change_mp", "delta": delta}

    cause = _text(cause)
    if cause:
        event["cause"] = cause

    source = _text(source)
    if source == "hp_change":           # facade 共享缺省 = HP 身份，不冒用
        source = "mp_change"
    if source:
        event["source"] = source

    event_id = _text(event_id)
    if event_id:
        event["event_id"] = event_id

    return event_apply.apply_event(
        state, event, round_no=round_no, rules=rules, enqueue=enqueue)


# 资源注册表：资源名 → 处理器（hp / san / mp）。
RESOURCE_HANDLERS = {"hp": _hp, "san": _san, "mp": _mp}


def resource_change(state, resource, delta, cause="", source="hp_change",
                    evidence=None, event_id=None, round_no=0, rules=None,
                    enqueue=False, injury_key=None, severity=None) -> dict:
    """资源变动**唯一入口**：查注册表分派，不做 ``if resource ==`` 语义分支。

    · ``resource``：注册表键（``"hp"`` / ``"san"`` / ``"mp"``）；未命中 →
      ``unsupported_resource`` 且**零写入**（不进 apply、不造事件、不落标记）；
    · 其余参数原样交处理器（``_hp`` → change_hp；``_san`` → change_san；
      ``_mp`` → change_mp）；
    · 返回：命中的处理器返回 apply 的四键；未命中返回四键（ok/applied 双
      False、event_id=""、reason="unsupported_resource"）。

    处理器签名固定为 ``handler(state, delta, **kwargs)``；新增资源只在
    ``RESOURCE_HANDLERS`` 加一项 + 写一个处理器，不改本函数（关闭「同资源
    两原语」的旁路）。
    """
    handler = RESOURCE_HANDLERS.get(_text(resource))
    if handler is None:
        return _unsupported()
    return handler(state, delta, cause=cause, source=source, evidence=evidence,
                   event_id=event_id, round_no=round_no, rules=rules,
                   enqueue=enqueue, injury_key=injury_key, severity=severity)


def change_hp(state, delta, cause="", source="hp_change", evidence=None,
              event_id=None, round_no=0, rules=None, enqueue=False,
              injury_key=None, severity=None) -> dict:
    """``change_hp`` 兼容别名：转发到 ``resource``="hp"。

    参数表、返回四键、事件形状、举证/幂等语义与升格前逐字一致；本函数**不含
    任何独立逻辑**（唯一写点仍是 ``_hp`` → apply → ``rules.set_hp``）。
    """
    return resource_change(
        state, "hp", delta, cause=cause, source=source, evidence=evidence,
        event_id=event_id, round_no=round_no, rules=rules, enqueue=enqueue,
        injury_key=injury_key, severity=severity)
