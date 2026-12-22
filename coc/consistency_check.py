"""
可插拔模块：世界自洽性检测
==========================================
- 自洽性 = 状态不矛盾，而非叙事合理：程序只检测状态矛盾，不评判叙事
- 检测面：数值冲突（HP/SAN 越界）、实体冲突（世界实体重名）、
  标签冲突（矛盾对共存）、引用冲突（工具报错统计）、时间冲突（时钟倒流）
- 检测面补两型：实体条目 entity_entry
  （悬挂实体 / kind 非法 / entry_id 重复 / superseded_by 悬空 / valid_from 超前）
  与实体卡 entity_card（card_type·scope 非法 / entity_ids 悬空 / unique 卡多绑）。
  宪法分工原则：只判状态矛盾，不判「一条事实该不该写 / 一张卡该怎么演」；
  发现项并入原 findings 走原提示灯，只提示不阻断、不回滚、不改写入。
- 缓解方式：单一事实来源 + 运行时校验 + 叙事校验兜底（对 AI 透明注入，对玩家隐藏——魔术原则）
- 接受合理留白：无冲突时不注入任何内容（十三：不修车，只加提示灯）
- 去重：状态型冲突只报「新增/解除」——上轮全集存
  world_foundation/consistency_open，本轮 findings 与上轮求差；只对 new 注入提示灯，
  consistency_report 只带 new（findings=new）+ new/resolved/open 计数。检测面 / 阈值 /
  提示灯出口不变；open 全集仍在 consistency_open。
- 同轮多次 on_round_end：同一引擎轮可能多次进
  本钩子（分段/兜底重入）。同轮续写 report 时 new/resolved 累加、findings 合并去重、
  open 取本轮全集；同轮无新增/解除且 open 未变不重写。不同轮仍按原逻辑整轮覆盖。
- 无据条目：本轮新增 source_type=assertion 的条目，
  quote 空白归一后必须是本轮 AI 原文的连续子串；找不到 → finding「无据条目：…」。
  identity/alias 条目豁免（登记层名称/别名不是叙事事实值）。
  检测窗口 = 条目 round == 当前轮（与 add_entry 的 round 口径同源）。
  判定点前移：本轮 assertion 条目主要由
  fact_writeback 在 pre_persist 2.2 写，而 on_round_end 在它之前——窗口里永远没有
  条目（分母恒 0）。故**主判点**搬到 pre_persist 钩子（order 2.25，紧跟写回
  2.2、关系判定 2.3 之前），判完标记 ``_assertion_checked_round``；on_round_end
  保留同一判据作兜底（直调/钩子未注册的旧用法），本轮已判过 → 跳过子检查
  （防双报），只把已报 finding 原样计入账本（不误当「已解除」）。
- 修复（默认关）：`UNSUPPORTED_ENTRY_REPAIR_ENABLED=1`
  时，检出条目写 `valid_to=当前轮`、`status="unsupported"`（不删除，审计可读；
  active 面按 valid_to 自然排除）。0（缺省）= 只报不改，与加本开关之前逐项相同。
  检测判据 / finding 文本 / 提示灯出口一句不改。
"""
from __future__ import annotations

import re

import config  # noqa: E402  （修复开关 UNSUPPORTED_ENTRY_REPAIR_ENABLED 运行时读——测试可 patch）
from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）
# 条目/卡的**类型名与枚举取单一来源**（不在此复制常量表，
# 剃刀：两处枚举漂移比漏检更难查）。
from coc.entity_model import (CARD_SCOPES, CARD_TYPES, CARD_TYPE, ENTRY_KINDS,
                              ENTRY_TYPE, SLOT_STATUSES, SLOT_TYPE,
                              mark_entry_unsupported)  # noqa: E402  （无据条目修复：只标失效，不删除）

# 无据条目检查的常量。
# identity/alias 是「登记层名称/别名」，不是叙事断言：entity_scan 写它们时 quote 本
# 就允许为空（只记「该名称出现过」），纳入引文校验必然误报 → 按条目 kind 豁免。
# 判据表单一来源：kind 枚举取 coc.entity_model.ENTRY_KINDS（此处只标豁免子集）。
ASSERTION_SOURCE_TYPE = "assertion"
ASSERTION_EXEMPT_KINDS = ("identity", "alias")
# 裁决回流条目（source=adjudication）
# 在 **pre_inject 0.5** 写入——它的引文来自「收集轮」的原文，不是本轮 ai_text；
# 「本轮新增 = round==当前轮 ∧ quote 在本轮原文」的前提对它不成立。若不豁免，
# 同一轮 pre_persist 2.25 的无据条目检查会把刚写入的新条目当「无据」标失效
# （keep_both 新条目 new_active=false）。

ASSERTION_EXEMPT_SOURCES = ("adjudication",)
# finding 文本前缀：本轮已判过时用它从 open 账本里认出无据条目行（只记账不重报）。
ASSERTION_FINDING_PREFIX = "无据条目："
_WS_RE = re.compile(r"\s+")


def _norm_ws(value) -> str:
    """空白归一（去两端空白 + 抹平空白），只用于「引文是否原文有据」的客观比对。

    与 fact_writeback.quote_is_grounded 同口径，但本模块不 import 写回件：
    检测面不反向依赖写回编排（分工原则 / 剃刀）。不改字、不做近义匹配。
    """
    return _WS_RE.sub("", str(value if value is not None else "").strip())


def _int_or_zero(value) -> int:
    """坏档降级：非整数计数一律当 0（有序度：记账不因坏档抛异常）。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _unsupported_repair_enabled() -> bool:
    """无据条目修复开关（UNSUPPORTED_ENTRY_REPAIR_ENABLED，缺省 0；运行时读）。"""
    return bool(getattr(config, "UNSUPPORTED_ENTRY_REPAIR_ENABLED", False))


def _entry_rows(table) -> list[dict]:
    """取一张条目表里的条目项（坏档降级：表非 dict / entries 非 list → 当空）。

    有序度：检测面只读不改——坏行原样留在状态库交提示灯，本函数不抛异常。
    检测器自身崩掉的代价比漏检更大（不制造新故障）。
    """
    if not isinstance(table, dict):
        return []
    rows = table.get("entries")
    if not isinstance(rows, (list, tuple)):
        return []
    return [e for e in rows if isinstance(e, dict)]


class ConsistencyCheck(BaseModule):
    name = "consistency_check"
    description = "世界自洽性检测：数值/实体/标签/引用/时间冲突的程序检测与提示灯"
    # entity_entry / entity_card：检测面只读两张表；
    # 无据条目修复：开关 UNSUPPORTED_ENTRY_REPAIR_ENABLED=1 时，
    # 检出条目经 entity_model.mark_entry_unsupported 标失效（valid_to/status），
    # 故 writes 补声明 entity_entry（「声明即许可」；缺省 0 时零写入）。
    # slot_binding：只读槽位表报冲突，写入面在
    # entity_model.bind_slot（entity_scan 调用），本模块零写入。
    # 审计59 收口：reads 补 world_foundation（实际读取自身 consistency_last_day/open/report）。
    reads = {"entity", "tag", "clock", "entity_entry", "entity_card", "slot_binding"} | {"world_foundation"}
    # 实际写世界地基两笔——
    # consistency_last_day（时间游标）与 consistency_report（提示灯报告），
    # 均在 on_round_end 经 write_foundation → set_data("world_foundation", ...) 落地。
    # 只写 world_foundation 报告也必须声明（未声明即每轮 1 笔跨 owner）；
    # 声明后归本模块合法写入（owner 仍 engine）。
    writes = {"world_foundation", "entity_entry"}
    execution_order = 76
    priority = 2
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        # 本轮无据条目已在 pre_persist 判过的标记（轮号；0 = 本轮还没判）。
        # 只存实例内存：on_round_end 同轮重入/兜底重跑据此跳过子检查（防双报）。
        self._assertion_checked_round = 0

    @staticmethod
    def _hook_proposal(ctx):
        """当前 on_round_end 钩子绑定的提案 builder（无作用域 / 开关 0 → None）。

        旧假 AI 无 current_proposal_builder 访问口 → None（走旧直接路径）。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    def _base_findings(self, ctx, tool_calls) -> list[str]:
        """数值 / 实体 / 标签 / 引用冲突（不依赖 world_foundation 的检测面）。"""
        findings = []
        # ---- 数值冲突 ----
        for ent in ctx.state.list_entities():
            core = ent["data"].get("core", {})
            if ent["type"] != "pc":
                continue
            name = core.get("name", ent["id"])
            hp, hp_max = core.get("hp", 0), core.get("hp_max", 0)
            san, san_max = core.get("san", 0), core.get("san_max", 99)
            if hp_max and hp > hp_max:
                findings.append(f"数值冲突：{name} HP {hp} 超过上限 {hp_max}")
            if hp < 0:
                findings.append(f"数值冲突：{name} HP 为负")
            if san > san_max:
                findings.append(f"数值冲突：{name} SAN {san} 超过上限 {san_max}")
            if san < 0:
                findings.append(f"数值冲突：{name} SAN 为负")
        # ---- 实体冲突：世界实体重名 ----
        names: dict[str, str] = {}
        for ent in ctx.state.list_entities(only_world=True):
            n = ent["data"].get("core", {}).get("name", "")
            if n and n in names and names[n] != ent["id"]:
                findings.append(f"实体冲突：重名「{n}」（{names[n]} 与 {ent['id']}）")
            names.setdefault(n, ent["id"])
        # ---- 标签冲突：矛盾对共存（复用人格剪影对表——config 共享层）----
        pairs = TUNABLE["persona_silhouette"]["conflict_pairs"]
        for ent in ctx.state.list_entities(only_world=True):
            tags = {t["tag"] for t in ctx.state.get_tags(ent["id"])}
            for a, b in pairs:
                if a in tags and b in tags:
                    findings.append(f"标签冲突：{ent['data']['core'].get('name', ent['id'])}"
                                    f" 同时带有「{a}」「{b}」")
                    break
        # ---- 引用冲突：本轮工具报错统计 ----
        ref_errs = [tc for tc in tool_calls
                    if isinstance(tc.get("result"), dict)
                    and "引用冲突" in str((tc.get("result") or {}).get("error", ""))]
        if ref_errs:
            findings.append(f"引用冲突：本轮 {len(ref_errs)} 次工具调用引用了未注册对象")
        return findings

    def _round_end_via_builder(self, builder, ctx: ModuleContext,
                               ai_text: str, tool_calls: list[dict]) -> None:
        """钩子提案态：consistency_last_day / consistency_report /
        consistency_open 读写只经 builder（不碰已提交 StateStore）。

        检测面 / 提示灯 / 同轮报告语义与旧路径同源；证据由 game_loop 在钩子
        收口时统一追加 system_record。
        """
        findings = self._base_findings(ctx, tool_calls)
        # ---- 时间冲突：时钟倒流（游标存地基，不写他人类型——通信墙）----
        clock = ctx.state.get_data("clock", "now", {}) or {}
        last_day = int(builder.get_data("world_foundation",
                                        "consistency_last_day", 0) or 0)
        if clock:
            day = int(clock.get("day", 0) or 0)
            if day < last_day:
                findings.append(f"时间冲突：第 {last_day} 天倒流回第 {day} 天")
            builder.write_foundation("consistency_last_day", day)
        # ---- 实体条目 / 实体卡（只提示不阻断）----
        typed = (ctx.state.snapshot().get("typed_data") or {})
        findings.extend(self._entry_findings(ctx, typed))
        findings.extend(self._card_findings(ctx, typed))
        findings.extend(self._slot_findings(ctx, typed))
        # ---- 无据条目（只报不改）----
        if self._assertion_already_checked(ctx):
            findings.extend(self._carried_assertion_findings(ctx, builder))
        else:
            findings.extend(self._assertion_findings(ctx, typed, ai_text))
        self._round_end_output(
            ctx, findings,
            builder.get_data,
            lambda key, value: builder.write_foundation(key, value))

    def _round_end_output(self, ctx, findings, get_data, write_foundation) -> None:
        """输出：提示灯 / 同轮报告 / open 账本（两路共用同一语义）。

        get_data / write_foundation 由调用方注入：无 builder 旧路径直接
        ctx.state；钩子提案态只经 builder（读己写 + 提案写入）。
        """
        # ---- 输出：提示灯（对 AI 透明，对玩家隐藏；无冲突不打扰）----
        # 状态型冲突只报「新增/解除」，不每轮重播。
        # 上轮全集读自 world_foundation/consistency_open（坏档当空，不抛异常）；
        # new = 本轮有、上轮无；resolved = 上轮有、本轮无；只对 new 注入提示灯；
        # open 写回本轮全集；report 增 new/resolved/open 计数。
        # 宪法依据：有序度（容忍失误、不重复打扰）/ AI 判断权保留（只提示不接管）/
        # 剃刀（不新增状态类型、不改检测面/阈值）/ 分工原则（只判状态矛盾，不判叙事）。
        prev_open = get_data("world_foundation", "consistency_open", [])
        prev_list = ([str(f) for f in prev_open if str(f or "").strip()]
                     if isinstance(prev_open, (list, tuple)) else [])
        prev_set = set(prev_list)
        cur_set = set(findings)
        new_findings = [f for f in findings if f not in prev_set]
        resolved = list(dict.fromkeys(f for f in prev_list if f not in cur_set))
        if new_findings:
            ctx.ai.inject_hidden_instruction(
                "【自洽性提示灯】检测到以下状态矛盾，请在后续叙事中自然弥合"
                "（不要向玩家报告本提示）："
                + "；".join(new_findings[:3]), priority=2)
        # 「报告」= 本轮增量：findings 只放 new（与提示灯同集），持续冲突不再占位；
        # 每轮都落一版（report.round == 当轮），稳态轮 findings=[]、new=0、open=N，
        # 这样长跑脚本即使不判 report.round，也不会把同一条冲突重复计数。
        # 解除轮 findings=[]、resolved=N；无冲突且无解除的轮不写（保持「无冲突不打扰」）。
        # 同轮多次进本钩子时，后一次 new=0 不得
        # 覆盖前一次新增——同轮续写累加 new/resolved、findings 合并去重、open 取本轮
        # 全集长度；同轮无新增/解除且 open 未变则整笔不重写。不同轮按原逻辑整轮覆盖。
        prev_report = get_data("world_foundation", "consistency_report", None)
        report = None
        if (isinstance(prev_report, dict)
                and _int_or_zero(prev_report.get("round")) == _int_or_zero(ctx.round_no)):
            prev_findings = prev_report.get("findings")
            prev_new_list = ([str(f) for f in prev_findings if str(f or "").strip()]
                             if isinstance(prev_findings, (list, tuple)) else [])
            open_now = len(findings)
            if (not new_findings and not resolved
                    and open_now == _int_or_zero(prev_report.get("open"))):
                report = None          # 同轮无新增/解除、open 未变：账本没变，不重写
            else:
                report = {
                    "round": ctx.round_no,
                    "findings": list(dict.fromkeys(prev_new_list + new_findings)),
                    "new": _int_or_zero(prev_report.get("new")) + len(new_findings),
                    "resolved": (_int_or_zero(prev_report.get("resolved"))
                                 + len(resolved)),
                    "open": open_now,
                }
        elif findings or resolved:
            report = {"round": ctx.round_no, "findings": new_findings,
                      "new": len(new_findings), "resolved": len(resolved),
                      "open": len(findings)}
        if report is not None:
            write_foundation("consistency_report", report)
        # open 账本 = 本轮 findings 全集；只在集合变化（含解除清空）时写，避免同值重写。
        if findings != prev_list:
            write_foundation("consistency_open", findings)
        if findings:
            ctx.bus.trace(self.name, "conflict", "；".join(findings)[:120])

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        _hook = self._hook_proposal(ctx)
        if _hook is not None:
            # 钩子提案态：三个 consistency_* foundation 写入只经 builder；
            # 无 builder 旧直接路径见下（开关法：关态/无作用域逐字等价）。
            self._round_end_via_builder(_hook, ctx, ai_text, tool_calls)
            return
        findings = self._base_findings(ctx, tool_calls)
        # ---- 时间冲突：时钟倒流（游标存地基，不写他人类型——通信墙）----
        clock = ctx.state.get_data("clock", "now", {}) or {}
        last_day = int(ctx.state.get_data("world_foundation", "consistency_last_day", 0) or 0)
        if clock:
            day = int(clock.get("day", 0) or 0)
            if day < last_day:
                findings.append(f"时间冲突：第 {last_day} 天倒流回第 {day} 天")
            ctx.state.write_foundation("consistency_last_day", day, source=self.name)
        # ---- 实体条目 / 实体卡（只提示不阻断）----
        # 表枚举同 entity_model.get_cards 先例：StateStore 无「枚举某类型全部 key」公开口，
        # 经公开只读 snapshot() 取 typed_data（每轮一次浅拷贝，不碰私有字段）。
        typed = (ctx.state.snapshot().get("typed_data") or {})
        findings.extend(self._entry_findings(ctx, typed))
        findings.extend(self._card_findings(ctx, typed))
        findings.extend(self._slot_findings(ctx, typed))
        # ---- 无据条目（只报不改）----
        # 主判点在 pre_persist 2.25（写回同段）；
        # 本钩子只在「本轮还没判过」时兜底；判过的轮把已报的无据条目 finding 原样计入
        # 账本（不让它被误当「已解除」），但不重判、不重复注入。
        if self._assertion_already_checked(ctx):
            findings.extend(self._carried_assertion_findings(ctx))
        else:
            findings.extend(self._assertion_findings(ctx, typed, ai_text))
        self._round_end_output(
            ctx, findings,
            ctx.state.get_data,
            lambda key, value: ctx.state.write_foundation(
                key, value, source=self.name))

    # ======================================================
    # 实体条目 / 实体卡检测
    # ======================================================
    # 宪法依据：
    # · 分工原则（程序管客观是否）——只判「实体在不在 / 枚举合不合法 / 引用通不通 /
    #   时间顺不顺」；一条事实该写什么、一张卡该怎么演，本模块不判；
    # · 有序度（容忍失误、不做全覆盖防御）——发现即提示，不修车：不回滚、不删行、
    #   不改写入；坏档字段类型不合预期一律「当没有」，绝不因检测而抛异常；
    # · AI 判断权保留 —— 发现项只并进原 findings、走 on_round_end 原提示灯口，
    #   由 AI 在叙事里弥合，引擎不接管；
    # · 剃刀 —— 枚举取 coc.entity_model 单一来源，不新增状态类型 / 写入面 / 工具面。
    def _entry_findings(self, ctx: ModuleContext, typed: dict) -> list[str]:
        """entity_entry 检测：实体存在 / kind 合法 / entry_id 唯一 /
        superseded_by 指向的条目存在 / valid_from 不超过当前轮。

        条目表的 key = entity_id（entity_model 口径），故「实体存在」= 表 key 仍在
        实体注册表里——悬空条目表本身就是状态矛盾。返回发现项文本（只提示，不阻断）。
        """
        tables = (typed or {}).get(ENTRY_TYPE) or {}
        if not isinstance(tables, dict) or not tables:
            return []
        round_no = int(ctx.round_no or ctx.state.get_round() or 0)
        found: list[str] = []
        seen: dict[str, str] = {}          # entry_id → 首次落表实体（全局唯一判定）
        # 第一遍：实体存在 / kind / entry_id 唯一 / valid_from（不依赖 superseded_by）
        for entity_id, table in tables.items():
            entity_id = str(entity_id)
            if ctx.state.get_entity(entity_id) is None:
                found.append(f"条目冲突：条目挂在未注册实体「{entity_id}」")
            for e in _entry_rows(table):
                eid = str(e.get("entry_id") or "") or "?"
                kind = str(e.get("kind") or "")
                if kind not in ENTRY_KINDS:
                    found.append(f"条目冲突：{entity_id} 的条目「{eid}」kind「{kind}」非法"
                                 f"（合法：{'/'.join(ENTRY_KINDS)}）")
                if eid != "?":
                    first = seen.get(eid)
                    if first is None:
                        seen[eid] = entity_id
                    elif first == entity_id:
                        found.append(f"条目冲突：{entity_id} 的 entry_id「{eid}」重复")
                    else:
                        found.append(f"条目冲突：entry_id「{eid}」重复"
                                     f"（{first} 与 {entity_id}）")
                try:
                    valid_from = int(e.get("valid_from") or 0)
                except (TypeError, ValueError):
                    found.append(f"条目冲突：{entity_id} 的条目「{eid}」valid_from 不是整数")
                    continue
                if valid_from > round_no:
                    found.append(f"时间冲突：{entity_id} 的条目「{eid}」生效轮 {valid_from} "
                                 f"晚于当前第 {round_no} 轮")
        # 第二遍：superseded_by 指向的条目存在（先收全 entry_id：正向/链式引用都不误判）
        for entity_id, table in tables.items():
            for e in _entry_rows(table):
                sup = str(e.get("superseded_by") or "")
                if sup and sup not in seen:
                    found.append(f"条目冲突：{entity_id} 的条目「{e.get('entry_id') or '?'}」"
                                 f"被「{sup}」取代，但该条目不存在")
        return found

    def _card_findings(self, ctx: ModuleContext, typed: dict) -> list[str]:
        """entity_card 检测：card_type / scope 合法 / entity_ids 全部存在 /
        unique 卡至多一个实体。

        卡的 key = card_id，绑定关系落在卡自身 entity_ids（entity_model 口径），
        故「实体存在」直接查实体注册表；坏档（entity_ids 非列表）只提示不崩。
        """
        cards = (typed or {}).get(CARD_TYPE) or {}
        if not isinstance(cards, dict) or not cards:
            return []
        found: list[str] = []
        for card_id, card in cards.items():
            if not isinstance(card, dict):
                continue
            cid = str(card.get("card_id") or card_id)
            card_type = str(card.get("card_type") or "")
            scope = str(card.get("scope") or "")
            if card_type not in CARD_TYPES:
                found.append(f"卡冲突：卡「{cid}」类型「{card_type}」非法"
                             f"（合法：{'/'.join(CARD_TYPES)}）")
            if scope not in CARD_SCOPES:
                found.append(f"卡冲突：卡「{cid}」作用域「{scope}」非法"
                             f"（合法：{'/'.join(CARD_SCOPES)}）")
            raw_ids = card.get("entity_ids")
            if not isinstance(raw_ids, (list, tuple)):
                found.append(f"卡冲突：卡「{cid}」的 entity_ids 不是列表")
                raw_ids = []
            bound = [str(x).strip() for x in raw_ids if str(x or "").strip()]
            for eid in bound:
                if ctx.state.get_entity(eid) is None:
                    found.append(f"卡冲突：卡「{cid}」引用的实体「{eid}」未注册")
            unique_ids = sorted(set(bound))
            if scope == "unique" and len(unique_ids) > 1:
                found.append(f"卡冲突：唯一卡「{cid}」绑了 {len(unique_ids)} 个实体"
                             f"（{'、'.join(unique_ids)}）")
        return found

    def _slot_findings(self, ctx: ModuleContext, typed: dict) -> list[str]:
        """slot_binding 检测：冲突状态 / 同槽多实体（坏档直写）/ 引用实体未注册。

        槽位表 key=slot_id（entity_model 口径）：正常运行时一个槽只有一条
        status=bound 的占用记录，换实体尝试另存 status=conflict（key 带 entity_id）。
        故：
          · 每条 status=conflict 都是已裁决的「同槽换实体」冲突 → 提示灯；
          · 同一个槽出现 >1 个 bound 实体（绕过 bind_slot 直写/坏档）→ 同槽多实体；
          · 绑定指向未注册实体 → 引用冲突。
        宪法依据：分工原则只判状态矛盾；有序度只提示不修车（不回写/不删记录）；
        坏行类型不合预期一律当没有，检测器自身不抛异常。
        """
        table = (typed or {}).get(SLOT_TYPE) or {}
        if not isinstance(table, dict) or not table:
            return []
        found: list[str] = []
        bound_by_slot: dict[str, list[str]] = {}
        for key, rec in table.items():
            if not isinstance(rec, dict):
                continue
            sid = str(rec.get("slot_id") or key)
            slot_text = str(rec.get("slot") or "")
            label = slot_text or sid
            eid = str(rec.get("entity_id") or "")
            status = str(rec.get("status") or "")
            if status not in SLOT_STATUSES:
                found.append(f"槽位冲突：槽位「{label}」状态「{status}」非法"
                             f"（合法：{'/'.join(SLOT_STATUSES)}）")
            if eid and ctx.state.get_entity(eid) is None:
                found.append(f"槽位冲突：槽位「{label}」引用的实体「{eid}」未注册")
            if status == "bound":
                bound_by_slot.setdefault(label, []).append(eid)
            elif status == "conflict":
                primary = table.get(sid)
                bound_eid = (str(primary.get("entity_id") or "")
                             if isinstance(primary, dict) else "")
                try:
                    rnd = int(rec.get("round") or 0)
                except (TypeError, ValueError):
                    rnd = 0
                found.append(f"槽位冲突：槽位「{label}」已绑「{bound_eid or '?'}」，"
                             f"第 {rnd} 轮「{eid}」试图占槽（原绑定未改）")
        for label, eids in bound_by_slot.items():
            uniq = sorted({e for e in eids if e})
            if len(uniq) > 1:
                found.append(f"槽位冲突：槽位「{label}」同时绑定 {len(uniq)} 个实体"
                             f"（{'、'.join(uniq)}）")
        return found

    # ======================================================
    # 无据条目前移判定点
    # ======================================================
    # 宪法依据：
    # · 分工原则：只判「本轮 assertion 条目的 quote 在不在本轮原文里」这个客观
    #   是否；一条事实该不该写、写得对不对仍归 AI/写回侧。
    # · AI 判断权保留：前移只换**判定时机**（写到即判），不新增判据、不接管、
    #   不预判；检出只报（修复开关缺省 0）。
    # · 有序度：坏档/取不到一律安静跳过；判定异常由钩子兜住，不阻断本轮。
    # · 剃刀：复用同一 `_assertion_findings` 判据与同一提示灯出口，不新增状态
    #   类型、不新增开关；「已判轮」只存实例内存。
    def _assertion_already_checked(self, ctx) -> bool:
        """本轮无据条目是否已在 pre_persist 判过（标记 ``_assertion_checked_round``）。"""
        round_no = _int_or_zero(getattr(ctx, "round_no", 0))
        return (round_no > 0
                and _int_or_zero(self._assertion_checked_round) == round_no)

    def _carried_assertion_findings(self, ctx, builder=None) -> list[str]:
        """本轮已判过时，把账本里已报的无据条目 finding 原样计入本轮（只记账不重报）。

        builder 非空（on_round_end 钩子提案态）时经 builder 读己写读 consistency_open；
        无 builder 旧路径仍直接读 ctx.state。
        """
        try:
            if builder is not None:
                prev = builder.get_data("world_foundation", "consistency_open", [])
            else:
                prev = ctx.state.get_data("world_foundation", "consistency_open", [])
        except Exception:      # noqa: BLE001 - 只读防呆
            return []
        if not isinstance(prev, (list, tuple)):
            return []
        return [str(f) for f in prev
                if str(f or "").strip().startswith(ASSERTION_FINDING_PREFIX)]

    def check_pre_persist(self, ctx) -> list[str]:
        """pre_persist 主判点（order 2.25，fact_writeback 2.2 之后）：无据条目。

        同一判据、同一处置（只报 / 修复开关开才标失效），只换判定时机：
        判「本轮新增的 assertion 条目」（写回 2.2 刚写进来的也在窗口里），
        判完标记 ``_assertion_checked_round``；on_round_end 同轮重入据此跳过
        （防双报）。

        返回本次 finding 列表（空 = 本轮无无据条目 → 零写入、零注入）。
        异常不外抛（钩子外层兜住）；OOC / 空正文 / // 场外回应 → 不判。
        """
        state = getattr(ctx, "state", None)
        if state is None:
            return []
        if getattr(ctx, "is_ooc", False):
            return []
        text = str(getattr(ctx, "round_text", "") or "")
        if not text.strip() or text.strip().startswith("//"):
            return []
        round_no = _int_or_zero(getattr(ctx, "round_no", 0))
        try:
            typed = (state.snapshot().get("typed_data") or {})
        except Exception:      # noqa: BLE001 - 只读防呆
            typed = {}
        findings = self._assertion_findings(ctx, typed, text)
        # 标记「本轮已判」：on_round_end 同轮重入 / 兜底重跑跳过子检查（防双报）。
        self._assertion_checked_round = round_no
        if findings:
            self._emit_extra(ctx, findings)
        return findings

    def _emit_extra(self, ctx, extra: list[str]) -> None:
        """本轮后段（pre_persist）新增 finding 的追加记账 + 原提示灯出口。

        与 on_round_end 的「同轮 merge」口径同源：new 只含账本里没有的 → 只对它
        注入提示灯；report 同轮续写累加 new、findings 合并；open = 上轮全集 ∪
        本次新增（不把本轮早段的其他 finding 当「已解除」）。无 new → 零写入。
        """
        try:
            prev_open = ctx.state.get_data("world_foundation", "consistency_open", [])
        except Exception:      # noqa: BLE001 - 只读防呆
            prev_open = []
        prev_list = ([str(f) for f in prev_open if str(f or "").strip()]
                     if isinstance(prev_open, (list, tuple)) else [])
        prev_set = set(prev_list)
        new_findings = [f for f in dict.fromkeys(extra) if f not in prev_set]
        if not new_findings:
            return
        self._inject(ctx,
                     "【自洽性提示灯】检测到以下状态矛盾，请在后续叙事中自然弥合"
                     "（不要向玩家报告本提示）："
                     + "；".join(new_findings[:3]))
        open_now = prev_list + new_findings
        try:
            prev_report = ctx.state.get_data("world_foundation",
                                             "consistency_report", None)
        except Exception:      # noqa: BLE001 - 只读防呆
            prev_report = None
        if (isinstance(prev_report, dict)
                and _int_or_zero(prev_report.get("round"))
                == _int_or_zero(ctx.round_no)):
            prev_findings = prev_report.get("findings")
            prev_new_list = ([str(f) for f in prev_findings if str(f or "").strip()]
                             if isinstance(prev_findings, (list, tuple)) else [])
            report = {
                "round": ctx.round_no,
                "findings": list(dict.fromkeys(prev_new_list + new_findings)),
                "new": _int_or_zero(prev_report.get("new")) + len(new_findings),
                "resolved": _int_or_zero(prev_report.get("resolved")),
                "open": len(open_now),
            }
        else:
            report = {"round": ctx.round_no, "findings": new_findings,
                      "new": len(new_findings), "resolved": 0, "open": len(open_now)}
        ctx.state.write_foundation("consistency_report", report, source=self.name)
        ctx.state.write_foundation("consistency_open", open_now, source=self.name)
        ctx.bus.trace(self.name, "conflict", "；".join(new_findings)[:120])

    def _inject(self, ctx, content: str) -> None:
        """提示灯唯一出口：优先 ctx.ai（模块上下文），否则模块注册期上下文。

        pre_persist 的 HookContext 不带 ai（只读约定），故回落到注册时缓存的
        模块上下文（Engine.register_module 写入的 ``_last_ctx``，同一总线/同一
        原语实例）；两处都走 AIPrimitives 原语，不绕过 AI-程序通信墙。
        注不进去也不阻断检测（有序度：不制造新故障）。
        """
        ai = getattr(ctx, "ai", None)
        if ai is None:
            ai = getattr(getattr(self, "_last_ctx", None), "ai", None)
        if ai is None:
            return
        try:
            ai.inject_hidden_instruction(content, priority=2)
        except Exception:      # noqa: BLE001 - 注入失败不影响检测/记账
            return

    def _assertion_findings(self, ctx: ModuleContext, typed: dict,
                            ai_text: str) -> list[str]:
        """无据条目检测：本轮新增的
        ``source_type=assertion`` 条目，``quote`` 空白归一后必须是本轮 AI 原文的
        连续子串；找不到 → ``无据条目：…``。

        判据（分工原则：程序只判客观是否）：
          · 「本轮新增」= 条目 ``round`` == 当前轮（与 ``entity_model.add_entry``
            的 round 口径同源，不另记账、不新增状态类型）；
          · 引文有据 = ``_norm_ws(quote)`` 非空且是本轮 ``ai_text`` 归一后的子串
            （空引文 = 无原文依据，同样算无据）；
          · identity / alias 豁免（登记层名称/别名不是叙事断言，见常量注）；
          · 检出后处置：开关
            ``UNSUPPORTED_ENTRY_REPAIR_ENABLED=1`` 时，检出条目经
            ``entity_model.mark_entry_unsupported`` 标失效（valid_to=本轮、
            status=unsupported；不删除、不改事实字段）；缺省 0 = 只报不改。
        检测窗口边界：主判点已前移到 pre_persist
        2.25（fact_writeback 2.2 之后）——本轮写回的 assertion 条目在窗口里；
        on_round_end 的兜底窗口只覆盖「它之前写的」条目，正常自然轮为空（不误报）。
        """
        tables = (typed or {}).get(ENTRY_TYPE) or {}
        if not isinstance(tables, dict) or not tables:
            return []
        round_no = int(ctx.round_no or ctx.state.get_round() or 0)
        text_norm = _norm_ws(ai_text)
        found: list[str] = []
        repair_rows: list[tuple[str, str]] = []
        for entity_id, table in tables.items():
            for e in _entry_rows(table):
                if (str(e.get("source_type") or "").strip()
                        != ASSERTION_SOURCE_TYPE):
                    continue
                kind = str(e.get("kind") or "")
                if kind in ASSERTION_EXEMPT_KINDS:
                    continue
                if str(e.get("source") or "").strip() in ASSERTION_EXEMPT_SOURCES:
                    continue
                try:
                    added = int(e.get("round") or 0)
                except (TypeError, ValueError):
                    added = 0
                if added != round_no:
                    continue
                quote = _norm_ws(e.get("quote"))
                if quote and quote in text_norm:
                    continue
                eid = str(e.get("entry_id") or "") or "?"
                content = str(e.get("content") or "")[:40]
                reason = "引文为空" if not quote else "引文不在本轮原文"
                found.append(f"{ASSERTION_FINDING_PREFIX}{entity_id} 的条目「{eid}」"
                             f"{reason}（kind={kind}，content={content}）")
                repair_rows.append((str(entity_id), eid))
        if repair_rows and _unsupported_repair_enabled():
            self._repair_unsupported_entries(ctx, repair_rows, round_no)
        return found

    def _repair_unsupported_entries(self, ctx: ModuleContext,
                                    rows: list[tuple[str, str]],
                                    round_no: int) -> None:
        """无据条目修复（开关开）：把检出条目 ``valid_to=round_no``、``status=unsupported``。

        只动**检测后的处置**，不改检测判据 / finding 文本 / 提示灯出口：
          · 不删除条目、不改 content/quote/kind 等事实字段（审计仍可读全量）；
          · active 面由 entity_model 既有 valid_to 口径自然排除（不进回忆）；
          · 修复失败只留 trace、不阻断本轮检测（有序度：不制造新故障）。
        """
        if round_no <= 0:
            ctx.bus.trace(self.name, "unsupported_entry_repair_skip",
                          "当前轮 <= 0，valid_to 不能标失效")
            return
        repaired: list[str] = []
        for entity_id, entry_id in rows:
            try:
                mark_entry_unsupported(ctx.state, entity_id, entry_id,
                                       round_no, source=self.name)
            except Exception as e:      # noqa: BLE001 - 修复失败不阻断检测
                ctx.bus.trace(self.name, "unsupported_entry_repair_error",
                              f"{entity_id}/{entry_id}: "
                              f"{type(e).__name__}: {e}"[:120])
                continue
            repaired.append(f"{entity_id}/{entry_id}")
        if repaired:
            ctx.bus.trace(self.name, "unsupported_entry_repair",
                          "已标 unsupported（valid_to=当前轮）："
                          + "；".join(repaired)[:100])


# ============================================================
# 接线：pre_persist 阶段钩子（fact_writeback 2.2 之后、关系判定 2.3 之前）
# ============================================================
def checker_for(ctx):
    """取 ctx 总线里**已注册且启用**的 ConsistencyCheck 实例；取不到 → None。

    钩子与模块共用同一实例（``_assertion_checked_round`` 标记挂在实例上）：
    模块未注册 / 被禁用 → 钩子零动作（开关法：禁用即回到加本钩子之前）。
    """
    bus = getattr(ctx, "bus", None)
    if bus is None:
        return None
    getter = getattr(bus, "get_module", None)
    if not callable(getter):
        return None
    try:
        mod = getter(ConsistencyCheck.name)
    except Exception:      # noqa: BLE001 - 取不到按未注册
        return None
    if not isinstance(mod, ConsistencyCheck):
        return None
    checker = getattr(bus, "is_enabled", None)
    if callable(checker):
        try:
            if not checker(ConsistencyCheck.name):
                return None
        except Exception:      # noqa: BLE001 - 开关读失败按未启用
            return None
    return mod


async def consistency_check_hook(ctx):
    """阶段钩子（pre_persist, order 2.25）：写回同段检查本轮 assertion 条目引文。

    触发门：总线里已注册本模块（未注册 = 一致性检测不在场，钩子零动作）。
    主判点在此处（fact_writeback 2.2 刚写完条目）；on_round_end 只兜底。
    任何异常只 trace 一条 warn，不向上抛（不阻断本轮）。
    """
    if getattr(ctx, "state", None) is None:
        return
    mod = checker_for(ctx)
    if mod is None:
        return
    try:
        mod.check_pre_persist(ctx)
    except Exception as e:      # noqa: BLE001 - 前移判定旁路绝不阻断本轮
        try:
            ctx.bus.trace(mod.name, "warn",
                          f"F4 前移检查异常（{type(e).__name__}: {e}），本轮跳过"[:120])
        except Exception:       # noqa: BLE001 - trace 不可用也不抛
            pass
