# -*- coding: utf-8 -*-
"""条件派生同步（derived conditions）—— HP/SAN 决定性条件的最小派生面。


语义
----
``sync_derived_conditions(state) -> {"added": [...], "removed": [...]}``

· PC ``core.hp`` 为空（``<= 0``）→ 加 ``downed``；``hp > 0`` → 移除 ``downed``；
· PC ``core.san`` 为空（``<= 0``）→ 加 ``insane``；``san > 0`` → 移除 ``insane``；
· 读写一律经 ``coc.conditions``（``add_condition`` / ``remove_condition``），
  本模块不直接写 StateStore，不碰 ``hp`` / ``mp`` / ``san`` 与其它 core 字段；
· 返回**本次真正写入的名字**（保序：按 ``DERIVED_RULES`` 顺序，先 hp 后 san）：
  第二遍调用 → ``{"added": [], "removed": []}`` 且零写入（幂等）。

为什么是「派生」而不是「条件引擎」
----------------------------------
条件本身只有布尔存在（``coc/conditions.py`` 上一刀）。HP 归零 / SAN 归零是
**程序可判的客观是否**，不该每回合靠叙事侧记住——于是把它固化成一条可重放的
纯函数。它不判条件语义，只把资源状态翻译成已有布尔标记。

宪法依据
--------
· **分工原则**：程序管客观是否（HP/SAN 数值 → 条件在不在），AI 管叙事应该
  （倒下的样子、疯的演法）；本模块只做前者，不产一句叙事。
· **AI 判断权保留**：是否受伤、掉多少 SAN 由 KP 报、由 ``coc/hp_change.py`` /
  ``event_apply`` 落账；本模块只在账后同步标记，不预判、不接管、不兜底。
· **程序=物理支柱**：条件表仍只有一个写入面（``coc.conditions``），派生只是
  该写入面的一个调用者，不新开第二条写路径。
· **剃刀原理**：两条规则、一个函数、无表结构、无注册表、无开关、无后台；
  不做持续时间 / 叠加 / 互斥 / 优先级（「没有具体问题就不加」）。
· **开关法**：纯函数，不注册模块、不接 ``game_loop`` / 提示词 / 规则引擎；
  没人调用就完全退场，删除本文件即回到上一刀前的行为。
· **有序度**：缺字段 / 非数值的 hp/san 按「读不到」处理——不派生也不移除，
  不抛新异常；负数按「为空」处理（规范写者 ``rules.set_hp`` / ``set_san``
  已 clamp ``>= 0``，负数只可能来自坏档，按空处理不给死亡角色留下无标记态）。

不变量
------
1. **幂等**：同状态重复调用，第二次不写状态、不增审计；
2. **只碰 conditions**：``core`` 里除 ``conditions`` 外逐键不变（hp/mp/san 等）；
3. **单向同步**：资源 > 0 时移除派生标记；资源读不到时不猜（既不添也不删）；
4. **无 PC → 空结果**：不抛异常、零写入（与 ``coc.conditions`` 同口径）；
5. **不 import main / game_loop / KP / companion**：不联网、不写盘、不碰端口。

本模块不做（约定边界）
------------------------
· 不做持续时间 / 叠加 / 层数 / 过期；
· 不接 ``game_loop`` / 提示词 / 规则引擎（本刀只交函数，接线另开任务）；
· 不跑 30、不打包、不碰 8000。
"""
from __future__ import annotations

from coc import conditions

# 派生条件名（测试与调用方都从这里取，避免字面量两套真值）。
DOWNED = "downed"
INSANE = "insane"

# 规则表（只读）：core 字段 → 该字段「为空」时应存在的派生条件。
# 顺序即返回/写入顺序（先 hp 后 san）；表外字段一律不派生。
DERIVED_RULES: tuple[tuple[str, str], ...] = (
    ("hp", DOWNED),
    ("san", INSANE),
)

# 写入口标识：进 ``conditions`` 记录 source 与 StateStore 审计，便于追溯是谁派的。
SOURCE = "condition_rules"


def _number(value):
    """``core.hp`` / ``core.san`` → 数值；缺字段 / 非数值 / bool → ``None``。

    只认规范写者留下的 int/float（``rules.set_hp`` / ``set_san`` 都写数值）；
    不解析字符串、不做别名兼容——不给坏档造第二套数值语义。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def sync_derived_conditions(state) -> dict:
    """按 PC 的 hp / san 同步派生条件；返回 ``{"added": [...], "removed": [...]}``。

    · 只处理当前 PC（``conditions`` 的同一口径：首个 ``type == "pc"``）；
    · ``hp <= 0`` → ``downed``；``hp > 0`` → 移除 ``downed``；``san`` 同理 → ``insane``；
    · 返回本次**真正**新增/移除的条件名（列表、保序）；无变化 → 空列表，零写入；
    · 不碰资源字段，不抛新异常（无 PC / 坏形态按跳过处理）。
    """
    added: list[str] = []
    removed: list[str] = []

    # 读面沿用 conditions 的唯一解析口径（谁是 PC、core 在哪），不复制第二套。
    pc = conditions._pc(state)
    if pc is None:
        return {"added": added, "removed": removed}

    core = conditions._core(pc)
    round_no = state.get_round()

    for resource, condition in DERIVED_RULES:
        value = _number(core.get(resource))
        if value is None:
            continue                      # 读不到 → 不派生也不移除（不猜）
        if value <= 0:
            # add_condition 自带同名幂等：已存在 → False（不写、不追加）。
            if conditions.add_condition(state, condition, source=SOURCE,
                                        round_no=round_no):
                added.append(condition)
        else:
            # remove_condition 在不存在时返回 False（不写）。
            if conditions.remove_condition(state, condition):
                removed.append(condition)

    return {"added": added, "removed": removed}
