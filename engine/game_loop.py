"""
回合编排器：把六大主干与可插拔模块串成一条流水线
==================================================
每轮流程：
  1 恢复会话（会话管理器：不丢状态）
  2 主干注入：静态层（提示词分层）/ 状态层（角色卡摘要）
  3 模块 on_player_input（时序调度：按 execution_order；故障降级；开关法生效）
  4 约束仲裁 → 上下文组装（五层）
  5 LLM 流式生成 ⇄ 工具调用网关（schema 校验 → 执行 → 回填），上限 MAX_TOOL_LOOP
  6 模块 on_round_end（时间推进兜底 / 实体写地基 / 频率兜底）
  7 轨迹汇总 + 会话保存

顺序敏感点：守卫链 5.5→5.6→5.65 按序执行；装配时事实清单必须留在 messages
末位（AI 生成前最后一条消息）。两处顺序都是行为语义的一部分，调整会改变行为。
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import os
import re
import time
from typing import AsyncGenerator

from clock_text import ui_time_line  # noqa: E402  （时间格式化单点出口；AI 面时间行归 fact_sheet）
from config import COC_RULES_PATH, MAX_TOOL_LOOP  # noqa: E402
import config  # noqa: E402  # 轮末敏感词检测开关（运行时读，测试可 patch）
from engine.context_assembler import ContextAssembler  # noqa: E402
from engine.consent_store import maybe_write_review_copy, server_anonymous_stats  # noqa: E402  （授权门与受控拷贝旁路）
from engine import llm_scope  # noqa: E402  （每请求 LLM 上下文作用域——多实例同进程不串台）
from engine import round_scope  # noqa: E402  （工具执行期的「本轮原文」请求作用域——工具 handler 校验引文原文有据）
from engine import tool_proposal  # noqa: E402  （工具两阶段 P1 开关/作用域；TOOL_TWO_PHASE_ENABLED 缺省 0）
from engine.errors import EngineError  # noqa: E402
from engine.entity_names import display_names as _display_names  # noqa: E402  （物品栏 ID→名字投影）
from engine.engine_assembly import EngineAssembly  # noqa: E402  （收拢容器；game_loop 不再消费——留 import 供既有探针兼容/类型引用）
from engine.provider_registry import registry_enabled as _provider_registry_enabled  # noqa: E402  （COC_PROVIDER_REGISTRY 开关单点）
from engine.round_stage import Stage, StageRegistry, stage_registry_enabled as _stage_registry_enabled  # noqa: E402  （相位钩子调度骨架）
# engine/ 不顶层 import coc./companion. 实例模块（分层纪律）；满配装配在 coc/assembly.py。
from engine.llm_client import LLMClient, mock_enabled, set_sample_context  # noqa: E402  # set_sample_context：content 采样定位（纯日志管道）
from engine.narrative.fact_sheet import is_fact_sheet_head  # noqa: E402  （事实块头判定；只读诊断面）
from engine.round_blueprint import build_round_blueprint, render_blueprint  # noqa: E402  （第 6 层蓝图：程序对象，只读 state）
from engine.narrative import fact_sheet as _fact_sheet_mod  # noqa: E402  （trace_inject 单点；只写不读）
from engine.fact_index import build_fact_index  # noqa: E402  （A5.1 只读事实索引：人物/地点/物品/线索短块）
from engine.module_bus import ModuleBus  # noqa: E402
from engine.observability import record_round  # noqa: E402  （轮末旁路落盘，失败不阻塞）
from engine.output_internal_strip import strip_internal as _strip_internal  # noqa: E402  （KP 输出侧剥离内部字符；开关 config.OUTPUT_INTERNAL_STRIP 缺省 0）
from engine.session_manager import SessionManager  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.round_transaction import RoundStateTransaction  # noqa: E402
from engine import state_access  # noqa: E402  （current_writer 旁挂 + 轮末取审计）
from engine.tool_gateway import ToolGateway, detect_format_violation, scan_sensitive_words  # noqa: E402  （detect_check_violation 随 5.5 下放 coc/guards.py；mask_hard_hits 随步 7 下放——核心侧仅消费 scan/format）
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402


# ======================================================
# Phase8：检定交棒协议迁控制层常驻核心约束
# ======================================================
# 依据：
#   · 分工原则：static 只留身份/文风/世界物理/叙事边界/OOC/判断尺度，
#     操作协议（标记/停笔/失败信息纪律/不得自判成败）归控制层常驻约束；
#   · 盲 AI 原则：控制层是隐藏指令，不把系统内部写进身份/文风 static；
#   · 开关法：两种交棒形态各一份，按 dice_offer 现有开关读取；无交棒机制
#     （provider=None 或两路都关）时不注入，旧工具协议回退路径零改动；
#   · 有序度：解析 provider 失败静默降级为不注入，不阻断本轮。
# 不变量：不修改 dice_offer 标记解析/玩家掷骰/程序结算/check_trigger 触发判断。
CHECK_HANDOFF_MARKER_PROTOCOL = (
    "【检定交棒协议】\n"
    "- 你无权决定任何检定的成功或失败。成败存疑、有失败后果的行动"
    "（攻击、说服、潜行、关键调查、查看、搜查等）一律把骰子交给玩家；"
    "理智检定同样交棒，幕后与玩家不在场的判定由程序处理。\n"
    "- 交棒方式：正文只写行动过程、环境与已知后果；写完后另起一行 OOC 写："
    "//骰子给你 <技能> <难度>。技能、属性或派生值用规则册或角色卡的中文名"
    "（如 侦查、聆听、说服、潜行、力量、敏捷、意志、幸运、理智/HP/MP）；"
    "难度写常规/困难/极难，拿不准写常规。\n"
    "- 交棒标记独占最后一行：不加引号、句号、解释；写完标记后本轮立即停笔"
    "（标记之后的内容一个字都不会留下）。只说不写标记，这一轮就是坏的；"
    "写在正文中间、括号里、重复两次都不算交棒。\n"
    "- 玩家掷出后，你会收到一条以「（骰点结果：……」开头的消息，"
    "从该结果往下写，不重复交棒前已写过的内容。\n"
    "- 必然成或必然不成、无关紧要的行动无需检定，直接叙事，"
    "不写\"成功/失败\"判词；不得用叙事替代掷骰"
    "（不写\"你没找到\"\"门推不开\"\"他没被你说动\"）。\n"
    "- 拿不准时先判断是否有失败后果；有则检。玩家主动要求掷骰"
    "（\"掷个骰看看\"\"来个检定\"）必须接住（照常检定、明确拒绝、明确跳过、"
    "反问澄清都算），不得完全无视；玩家只是询问或反问（\"需要掷吗？\"）"
    "按临场判断。\n"
    "- 失败的信息纪律：只描写行动过程、环境静态细节与角色主观感受，"
    "不给任何内容层面的信息或事件；NPC 不松口就是真的没透露，"
    "不得借表情、动作或只言片语暗示真相——失败≠换一种方式给线索。"
    "解读类检定（心理学等）失败时加严：只写可直接观察的行为，"
    "不给心理判断或动机解读（不写\"你感觉到他在隐瞒\"）。"
)

CHECK_HANDOFF_RECHECK_PROTOCOL = (
    "【检定交棒协议】\n"
    "- 你无权决定任何检定的成功或失败。凡涉及成败存疑的行动，需要检定时，"
    "把成败交给玩家：在正文里写一句明确的话，把这一下的成败/下一步交到他手里"
    "（如\"这里得你掷一下。\"\"成败看你的运气。\"\"这一下不是我定的。\"）。"
    "这句交棒话之前，只写过程、环境、NPC 的反应，不许写出这一下的结果。\n"
    "- 交棒话写完即可继续往下写：程序会在交棒那一句之前立刻截断，"
    "这一句和之后写的一个字都不会显示。不需要停笔，不需要写任何标记，"
    "也不需要解释。\n"
    "- 玩家掷出后，你会收到一条以「（骰点结果：……」开头的消息，"
    "从那个结果往下写，不重复交棒之前已经写过的内容。\n"
    "- 本局需要判定的检定一律交给玩家，理智检定也交棒；幕后、玩家不在场的"
    "判定由程序处理，不在叙事里掷。必然成/必然不成、无关紧要的行动无需检定，"
    "直接叙事，不写\"成功/失败\"判词；不得用叙事替代掷骰。\n"
    "- 拿不准时先判断是否有失败后果；有则交棒。玩家明确要求掷骰"
    "（\"掷个骰看看\"\"来个检定\"）必须接住（照常检定、明确拒绝、明确跳过、"
    "反问澄清都算），不得完全无视；玩家只是询问或反问（\"需要掷吗？\"）"
    "按临场判断。\n"
    "- 失败的信息纪律：只描写行动过程、环境静态细节与角色主观感受，"
    "不给任何内容层面的信息或事件；NPC 不松口就是真的没透露，"
    "不得借表情、动作或只言片语暗示真相——失败≠换一种方式给线索。"
    "解读类检定（心理学等）失败时加严：只写可直接观察的行为，"
    "不给心理判断或动机解读（不写\"你感觉到他在隐瞒\"）。\n"
    "- 等级叙事：大成功=超预期的漂亮达成，可给额外发现或收益；"
    "极难成功=艰难处境中依然达成，过程值得特写；困难成功=达成但费力，"
    "可带轻微代价或悬念；常规成功=干净利落地达成；失败=此路不通，"
    "守失败信息纪律；失败大=最坏走向，可伴随实际损失（受伤、物品损坏、"
    "惊动他人），损失须在世界状态内成立，信息纪律同样适用。"
    "难度对照：请求困难/极难检定而骰出较低档成功时，"
    "按\"勉强达成但付出代价\"处理，仍算达成，不按彻底失败叙事。"
)


def check_handoff_protocol(provider) -> str:
    """按 dice_offer provider 当前开关返回交棒协议文本；无交棒机制返回空串。

    只读 provider 现有开关函数，不调用、不修改任何解析/结算/触发逻辑。
    异常静默返回空串（有序度：协议注入面不得阻断本轮）。
    """
    if provider is None:
        return ""
    try:
        recheck = getattr(provider, "recheck_enabled", None)
        if callable(recheck) and recheck():
            return CHECK_HANDOFF_RECHECK_PROTOCOL
        marker = getattr(provider, "marker_enabled", None)
        if callable(marker) and marker():
            return CHECK_HANDOFF_MARKER_PROTOCOL
    except Exception:      # noqa: BLE001 - 开关读取异常不得阻断回合
        return ""
    return ""


# A4.4 observe-only 事件运行时接线：工具调用完成后 → 原语事件 → 事件日志。
# 依据：
#   · 开关法——event_bridge 缺失/调用异常时本 helper 静默返回，引擎行为逐字不变；
#   · 分工原则——只记录「发生过一次操作」，不判工具成败、不产叙事；
#   · AI 判断权保留——不 apply、不写 StateStore、不改文本/状态；
#   · 有序度——事件运行时故障不得阻塞回合，异常在 helper 与 bridge 内双层吞。
def _observe_event_runtime(bus, name, args, result) -> None:
    """工具调用 → 原语事件日志（observe-only；异常静默）。"""
    try:
        from engine.event_bridge import observe_tool_call
        observe_tool_call(bus, name, args, result)
    except Exception:
        pass  # 观测是旁路：任何失败都不得影响游戏轮


def stage_pipeline_enabled() -> bool:
    """COC_STAGE_PIPELINE=1（管线入口）→ process_round 走 _process_round_pipeline；
    0（缺省；config 属性缺失按 0）→ 直接走 S1 载体 _process_round_s1。

    运行期读 config（测试可直接 patch config.COC_STAGE_PIPELINE）；
    与 stage_registry_enabled 同款极性：显式 1 才切管线。
    """
    return bool(getattr(config, "COC_STAGE_PIPELINE", False))


# ======================================================
# ======================================================
# 开关法：OUTBOX_DRAIN=1 才在回合收尾 drain 一轮；缺省 0 → 不 import
# `coc.event_outbox_worker`、零行为（生产默认不变，不切 HP 默认、不起线程）。
# 分工原则：handler 是 no-op——事件只作审计，drain 不写业务状态；队列搬运
# 归 worker，本处只决定「什么时候搬一轮」。
# 有序度：drain 失败只 trace 一条 warn，**不向回合主流程抛**（回合照常收尾）。
OUTBOX_DRAIN_ENV = "OUTBOX_DRAIN"
OUTBOX_DRAIN_LIMIT = 50


def outbox_drain_enabled() -> bool:
    """OUTBOX_DRAIN=1 → 回合末 drain；缺省/其他值 → 0（关态零装配）。"""
    return os.environ.get(OUTBOX_DRAIN_ENV, "0").strip() == "1"


def _outbox_audit_handler(record) -> None:
    """默认 handler：no-op（事件只是审计，不写状态）。"""
    return None


def _drain_round_outbox(state, trace=None, limit: int = OUTBOX_DRAIN_LIMIT) -> dict:
    """回合末 drain 一轮 outbox；任何异常只 trace，不阻断回合。

    OUTBOX_DRAIN != 1 → 直接返回 {}（不 import worker、零写入）。
    返回 worker 的分桶计数（drain 自身抛异常时返回 {}）；``trace`` 可选，
    签名与 ModuleBus.trace 一致（source, kind, content）。
    """
    if not outbox_drain_enabled():
        return {}
    try:
        from coc import event_outbox_worker
        result = event_outbox_worker.drain_once(
            state, _outbox_audit_handler, limit=limit)
    except Exception as exc:            # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"回合末 outbox drain 失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return {}
    if result.get("claimed") and callable(trace):
        try:
            trace("engine", "outbox_drain", f"回合末 outbox drain：{result}")
        except Exception:
            pass
    return result


# ======================================================
# ======================================================
# 开关法：TAKE_INTENT=1 才在正常轮做「L1 意图 → 拿取 → 状态」这一段；
# 拿取）；显式 TAKE_INTENT=0 → 关，不 import intent_api/take_intent、不解析、
# 不写状态、零 trace（关态行为与旧缺省逐字相同）。
# 分工原则：程序只落「已解析的形式意图」（intent=action + verb∈拿取词表 +
# target 在当前场景），叙事（拿的是什么、怎么拿、结果）仍归 AI；不读 KP 正文。
# AI 判断权保留：意图未解析成 action/take、或 target 不可拿 → 不处理、不兜底。
# 有序度：解析/落地任何异常只 trace 一条，不向回合主流程抛。
TAKE_INTENT_ENV = "TAKE_INTENT"


def take_intent_enabled() -> bool:
    """缺省 1 → 开；显式 0/其他非 1 值 → 关（关态零解析、零写入）。"""
    return os.environ.get(TAKE_INTENT_ENV, "1").strip() == "1"


def _maybe_apply_take_intent(state, llm_input, round_no, rules=None,
                             trace=None) -> dict:
    """TAKE_INTENT 开（缺省 1；显式 0 关）时：L1 解析 → take 意图 → ``handle_take`` 落状态。

    口径（约定 §一.1）：

    · ``engine.intent_api.parse_intent(llm_input)``（纯函数，只判形式）；
    · 仅 ``intent == "action"`` 且 ``verb ∈ coc.take_intent.TAKE_VERBS`` 才调
      ``coc.take_intent.handle_take``——其余意图零写入、零 trace（交给 AI/下游）；
    · 把完整输入 ``text=llm_input`` 一并传入：L1 把「黄铜打火机」截成「黄铜」时，
      handle_take 用当前场景 item 名/别名在完整输入里做最长命中补全；
    · 写状态成功 → trace ``take_intent``；未应用/失败 → trace 原因（原文照传）；
    · 解析或落地异常 → trace 类型 + 原文，**不向上抛**（回合照常收尾）；
    · 关态返回 ``{}``，不 import 任何 coc/意图模块。
    """
    if not take_intent_enabled():
        return {}
    try:
        from engine.intent_api import parse_intent
        intent = parse_intent(llm_input)
        if not isinstance(intent, dict) or intent.get("intent") != "action":
            return {}
        action = intent.get("action")
        verb = str((action or {}).get("verb") or "").strip()
        from coc.take_intent import TAKE_VERBS, handle_take
        if verb not in frozenset(TAKE_VERBS):
            return {}
        target = str((action or {}).get("target") or "").strip()
        result = handle_take(state, intent, round_no=round_no, rules=rules,
                             text=llm_input)
    except Exception as exc:            # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"take 意图落地失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return {}
    if callable(trace):
        try:
            if result.get("applied"):
                trace("engine", "take_intent",
                      f"round={round_no} verb={verb} target={target} "
                      f"event_id={result.get('event_id') or ''}")
            else:
                trace("engine", "take_intent",
                      f"round={round_no} verb={verb} target={target} "
                      f"skip reason={result.get('reason') or 'not_applied'}")
        except Exception:
            pass
    return result


# ======================================================
# ======================================================
# 开关法：DROP_INTENT=1 才在正常轮做「L1 意图 → 放下 → 状态」这一段；缺省 1
# intent_api/drop_intent、不解析、不写状态、零 trace（关态行为与接线前逐字相同）。
# 分工原则：程序只落「已解析的形式意图」（intent=action + verb∈放下词表 +
# target 在 PC 物品栏）的归属转移；放的是什么、丢在哪、叙事结果仍归 AI。
# AI 判断权保留：意图未解析成 action/drop、或 target 未持有 → 不处理、不兜底。
# 互斥（约定 §一.1）：与 take 同一位置解析，同一轮只落一个——拿取侧已
# handled 的输入直接跳过 drop（词表本不重叠，这里再加一道显式闸）；drop 动词
# 也不进 take 词表。
# 有序度：解析/落地任何异常只 trace 一条，不向回合主流程抛。
DROP_INTENT_ENV = "DROP_INTENT"


def drop_intent_enabled() -> bool:
    """缺省 1 → 开；显式 0/其他非 1 值 → 关（关态零解析、零写入）。"""
    return os.environ.get(DROP_INTENT_ENV, "1").strip() == "1"


def _maybe_apply_drop_intent(state, llm_input, round_no, trace=None,
                             take_result=None) -> dict:
    """DROP_INTENT 开（缺省 1；显式 0 关）时：L1 解析 → drop 意图 → ``handle_drop`` 落状态。

    口径（约定 §一.1）：

    · ``engine.intent_api.parse_intent(llm_input)``（纯函数，只判形式）；
    · 仅 ``intent == "action"`` 且 ``verb ∈ coc.drop_intent.DROP_VERBS`` 才调
      ``coc.drop_intent.handle_drop``——其余意图零写入、零 trace（交给 AI/下游）；
    · ``take_result`` 已 ``handled``（同一输入已由拿取侧接手）→ 跳过 drop，
      trace ``reason=take_handled``（take/drop 互斥的显式闸）；
    · 把完整输入 ``text=llm_input`` 一并传入：L1 把「手电筒」截短时，
      handle_drop 用已持有 item 名/别名在完整输入里做最长命中补全；
    · 写状态成功 → trace ``drop_intent``；未应用/失败 → trace 原因（原文照传）；
    · 解析或落地异常 → trace 类型 + 原文，**不向上抛**（回合照常收尾）；
    · 关态返回 ``{}``，不 import 任何 coc/意图模块。
    """
    if not drop_intent_enabled():
        return {}
    try:
        from engine.intent_api import parse_intent
        intent = parse_intent(llm_input)
        if not isinstance(intent, dict) or intent.get("intent") != "action":
            return {}
        action = intent.get("action")
        verb = str((action or {}).get("verb") or "").strip()
        from coc.drop_intent import DROP_VERBS, handle_drop
        if verb not in frozenset(DROP_VERBS):
            return {}
        # take/drop 互斥：确实是一条放下意图，但本轮拿取侧已接手 → 只留一行
        # 跳过 trace，不再写状态（词表不重叠时此闸不触发；触发即可观测）。
        if isinstance(take_result, dict) and take_result.get("handled"):
            if callable(trace):
                try:
                    trace("engine", "drop_intent",
                          f"round={round_no} verb={verb} "
                          f"skip reason=take_handled")
                except Exception:
                    pass
            return {}
        target = str((action or {}).get("target") or "").strip()
        result = handle_drop(state, intent, round_no=round_no, text=llm_input)
    except Exception as exc:            # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"drop 意图落地失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return {}
    if callable(trace):
        try:
            if result.get("applied"):
                trace("engine", "drop_intent",
                      f"round={round_no} verb={verb} target={target} applied")
            else:
                trace("engine", "drop_intent",
                      f"round={round_no} verb={verb} target={target} "
                      f"skip reason={result.get('reason') or 'not_applied'}")
        except Exception:
            pass
    return result


# ======================================================
# ======================================================
# 宪法依据：
#   · 分工原则——LLM 只把自然语言抽成结构化「提案」；程序校验目标是否已登记、
#     是否在当前场景并走既有 take_intent/event_apply/inventory 唯一写面。
#   · AI 判断权保留——提案不是事实；未登记/不在场景/非 acquire/非 asserted 一律
#     不落地，引擎不替 AI 造物、不预判目标存在。
#   · 开关法——INTENT_SEMANTIC 缺省 1；显式 0 关（零调用/零 trace/零写入）。
#   · 有序度——抽取/校验/落地异常只 trace，不阻断本轮。
#   · 剃刀原理——不新增写口、不新增状态、不恢复 KP acquire/register 菜单；
#     只对「正则 intent_router 无 attempt」的轮次补一层后台提案。
#   · 事实权威修正——玩家输入绝不登记新物品；只能拿「KP 已描述/已登记且在
#     当前场景」的物品（由既有 take_intent.handle_take 校验）。
INTENT_SEMANTIC_ENV = "INTENT_SEMANTIC"


def intent_semantic_enabled() -> bool:
    """缺省 1 → 开；显式 0/其他非 1 值 → 关（关态零调用/零 trace）。"""
    return os.environ.get(INTENT_SEMANTIC_ENV, "1").strip() == "1"


def _pc_interaction_legacy_mode() -> bool:
    """开关回退：mock/离线或 INTENT_SEMANTIC=0 → 旧字面路径（默认不双跑）。

    真实 LLM + INTENT_SEMANTIC=1（默认）走统一 pc.interaction 提取/路由；
    离线回归/mock 剧本不能产语义提案，回退到既有 take/drop/字面触发。
    """
    return (not intent_semantic_enabled()) or mock_enabled()


def _semantic_intent_context(state) -> str:
    """只读：当前场景已登记物品名（给 LLM 解析代词用；不写状态、不登记）。

    复用既有 fact_sheet.scene_item_names 只读投影；任何读异常 → 空串。
    """
    try:
        names = _fact_sheet_mod.scene_item_names(state) or []
    except Exception:                  # noqa: BLE001 - 只读上下文不阻断本轮
        return ""
    names = [str(n).strip() for n in names if str(n or "").strip()]
    if not names:
        return ""
    return "当前场景已登记且在场的物品：" + "、".join(names)


def _semantic_acquire_target(proposal) -> str:
    """纯函数：仅 acquire + asserted + attempted + target 非空才返回 target。

    支持统一 ``pc.interaction`` payload（operation/completion/modality）与旧
    v2 形状（intent/action）；其余（modify/destroy/move/假设/否定/回想/
    outcome_claimed/空 target）一律返回空串 —— 不 acquire、不写状态。
    """
    if not isinstance(proposal, dict):
        return ""
    payload = proposal.get("payload")
    if isinstance(payload, dict) and payload:
        operation = str(payload.get("operation") or "").strip().lower()
        modality = str(payload.get("modality")
                       or proposal.get("modality") or "").strip().lower()
        completion = str(payload.get("completion")
                         or "attempted").strip().lower()
        if (operation != "acquire" or modality != "asserted"
                or completion != "attempted"):
            return ""
        return str(payload.get("target") or "").strip()
    if str(proposal.get("intent") or "").strip().lower() != "action":
        return ""
    if str(proposal.get("modality") or "").strip().lower() != "asserted":
        return ""
    action = proposal.get("action")
    if not isinstance(action, dict):
        return ""
    if str(action.get("kind") or "").strip().lower() != "acquire":
        return ""
    return str(action.get("target") or "").strip()


def _semantic_intent_trigger(route_result) -> bool:
    """是否进入 LLM 语义提案：正常轮 + 正则路由无 attempt + 非 mock 模式。

    · INTENT_ROUTER 显式 0 / INTENT_SEMANTIC 显式 0 → 不进入（旧路径不变）；
    · mock 模式（无真实模型/离线回归）不发起后台 LLM 调用：mock 剧本不是
      语义模型，不据此写状态；真实 LLM 模式下按「无 attempt」补提案；
    · 正则路由已含 attempt 的轮次仍走既有 take/drop，不重复提案。
    """
    if not intent_semantic_enabled() or not intent_router_enabled():
        return False
    if mock_enabled():
        return False
    return not _intent_route_allows_take_drop(route_result)


async def _maybe_apply_semantic_intent(state, llm, player_input, round_no,
                                       rules=None, trace=None) -> dict:
    """pc.interaction 提案 → 仅 acquire/asserted/attempted/target 非空走 take_intent。

    · 只读抽取（engine.intent_semantic.extract_intent，统一内核 pc.interaction），
      不写 state、不登记；提取结果同时进请求作用域供 location P1 消费；
    · 目标必须已由 KP 描述/登记且在当前场景：交既有
      ``coc.take_intent.handle_take`` 校验；``text=""`` 让目标严格按 LLM
      提案的 target 精确匹配已登记 item 名/别名，不用玩家全文兜底换目标；
    · move/modify/destroy/drop/其余 operation 不在此写状态（无 writer 只留
      提案/拒绝/trace；move 由 location P1 读同一提案触发既有流水线）；
    · 禁止把玩家输入登记成物品、禁止新增写面（inventory 仍唯一）；
    · 失败/异常只 trace，不向回合主流程抛。
    """
    if not intent_semantic_enabled():
        return {}
    try:
        from engine.intent_semantic import extract_intent, route as _semantic_route
        context = _semantic_intent_context(state)
        proposal = await extract_intent(
            llm, player_input, context=context, round_no=round_no)
    except Exception as exc:            # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "intent_semantic",
                      f"round={round_no} failed {type(exc).__name__}: {exc}")
            except Exception:
                pass
        return {}
    if not isinstance(proposal, dict) or not proposal:
        if callable(trace):
            try:
                trace("engine", "intent_semantic",
                      f"round={round_no} skip reason=empty")
            except Exception:
                pass
        return {}
    payload = (proposal.get("payload")
               if isinstance(proposal.get("payload"), dict) else {})
    action = (proposal.get("action")
              if isinstance(proposal.get("action"), dict) else {})
    operation = str(payload.get("operation")
                    or action.get("kind") or "").strip().lower()
    if operation == "observe":
        operation = "examine"
    modality = str(payload.get("modality")
                   or proposal.get("modality") or "").strip().lower()
    completion = str(payload.get("completion")
                     or "attempted").strip().lower()
    target_raw = str(payload.get("target")
                     if payload.get("target") is not None
                     else action.get("target") or "").strip()
    verb = str(action.get("verb") or payload.get("verb") or "").strip()
    target = _semantic_acquire_target(proposal)
    intent_route = _semantic_route(operation)
    # 不写状态、不调 take（move 仍由 location P1 读同一提案走既有流水线）。
    # 保留既有 skip/claim 契约：outcome_claimed 不在此返回（仍走 claim 闸门）；
    # 仍 trace deferred_to_location_pipeline 供既有观测面消费。
    if (intent_route == "move" and modality == "asserted"
            and completion == "attempted" and target_raw):
        if callable(trace):
            try:
                trace("engine", "intent_semantic",
                      f"round={round_no} skip reason=deferred_to_location_pipeline "
                      f"operation={operation or 'other'} "
                      f"target={target_raw} modality={modality} "
                      f"completion={completion}")
            except Exception:
                pass
        return {"route": "move", "operation": "move",
                "target": target_raw, "modality": modality}
    if (not target or modality != "asserted"
            or completion != "attempted"):
        if callable(trace):
            try:
                if modality != "asserted":
                    reason = f"modality={modality or 'missing'}"
                elif completion != "attempted":
                    reason = "outcome_claimed"
                elif operation == "acquire":
                    reason = "target_missing"
                elif operation == "move":
                    reason = "deferred_to_location_pipeline"
                else:
                    reason = "no_writer"
                trace("engine", "intent_semantic",
                      f"round={round_no} skip reason={reason} "
                      f"operation={operation or 'other'} "
                      f"target={target_raw} modality={modality} "
                      f"completion={completion}")
            except Exception:
                pass
        # outcome_claimed 不是写路径：只把声明描述交回调用方做事实判定
        # （没有 handle_take、没有状态写入、没有新实体）。attempted / 其他
        # 情况保持原返回 {} 契约。
        if (operation == "acquire" and modality == "asserted"
                and completion == "outcome_claimed" and target_raw):
            return {"claim": True, "operation": operation,
                    "modality": modality, "completion": completion,
                    "target": target_raw}
        return {}
    try:
        from coc.take_intent import TAKE_VERBS, handle_take
        # 适配：LLM 的语义动词（揣进/塞进/放进…）不进 TAKE_VERBS；
        # 已属既有拿取词表则原样，否则用既有词「拿起」构造 take 形式意图。
        take_verb = verb if verb in frozenset(TAKE_VERBS) else "拿起"
        take_intent = {"intent": "action",
                       "action": {"verb": take_verb, "target": target}}
        # text=""：只认提案 target 本身（精确名/别名），不拿玩家全文换目标。
        result = handle_take(state, take_intent, round_no=round_no,
                             rules=rules, text="")
    except Exception as exc:            # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "intent_semantic",
                      f"round={round_no} failed {type(exc).__name__}: {exc}")
            except Exception:
                pass
        return {}
    if callable(trace):
        try:
            conf = proposal.get("confidence")
            if result.get("applied"):
                trace("engine", "intent_semantic",
                      f"round={round_no} acquire target={target} verb={verb} "
                      f"confidence={conf} event_id={result.get('event_id') or ''}")
            else:
                trace("engine", "intent_semantic",
                      f"round={round_no} acquire target={target} verb={verb} "
                      f"confidence={conf} skip reason="
                      f"{result.get('reason') or 'not_applied'}")
        except Exception:
            pass
    # 保留 take 结果，仅补 route 元数据（不改变既有写面/键值）。
    if isinstance(result, dict):
        result = {**result, "route": "acquire"}
    return result


# ======================================================
# ======================================================
# 宪法依据：
#   · 分工原则——程序只判客观是否（声明 target 是否在 PC possessions）；
#     是否叙事、怎么说仍归 AI；程序不写 state、不建物品。
#   · AI 判断权保留——声明是提案不是事实：有据不触发冲突（零写），无据才
#     交既有 fact_cover 输入覆盖 + 事实行，不新增第二写面。
#   · 开关法——随 INTENT_SEMANTIC（缺省 1）；关态/非正常轮不进入，逐字零变化。
#   · 有序度——判定/读取异常只 trace 一条，不向回合主流程抛。
#   · 剃刀原理——复用既有 verdict 五键与 coc/guards.py::_fact_cover_hook，
#     不改 take_intent / guards / fact_sheet / 前缀 / 菜单。
def _claim_target_owned(state, target: str) -> bool:
    """只读：claim target 是否由 PC 持有（不写 state、不建实体）。

    target 先按已登记 item 名/别名定位实体，再查该 entity_id 是否在 PC
    ``core.possessions``；也接受直接给出的 entity_id。读失败向上抛（由闸门
    trace 后按未判定处理，宁可不触发冲突）。
    """
    from coc import inventory
    from coc.take_intent import _exact_item, _pc
    target = str(target or "").strip()
    if not target:
        return False
    pc = _pc(state)
    if not isinstance(pc, dict):
        return False
    if target in set(inventory.ids(pc)):
        return True
    if target in set(inventory.names(state, pc)):
        return True
    item = _exact_item(state, target)
    if not isinstance(item, dict):
        return False
    return bool(inventory.owns(pc, item.get("id")))


def _claim_focused_input(target: str, player_input: str, llm_input: str,
                         pc_name: str) -> str:
    """给 fact_cover 的聚焦输入：动作+对象，且不等于原文/角色名前缀版。"""
    t = str(target or "").strip()
    orig = str(player_input or "").strip()
    prefixed = str(llm_input or "").strip()
    pc = str(pc_name or "").strip()
    candidates = (
        f"拎着{t}。",
        f"拿着{t}。",
        f"把{t}拎在手里。",
        f"声称已经拿到{t}。",
    )
    for candidate in candidates:
        c = candidate.strip()
        if not c or c == orig or c == prefixed:
            continue
        if pc and (c == pc or c.startswith(pc)):
            continue
        return c
    return ""


def _maybe_apply_claim_gate(state, semantic_result, player_input, llm_input,
                            pc_name, verdict, round_no,
                            trace=None) -> tuple[bool, dict | None]:
    """outcome_claimed 声明闸门：返回 ``(是否新增冲突, verdict)``。

    · 只认 acquire + asserted + outcome_claimed + target 非空（helper 返回的
      claim 描述）；其余返回 (False, 原 verdict)，零变化；
    · target 在 PC possessions → 声明成立，不冲突、零写；
    · target 不在 possessions 但在当前场景 → 不新增 claim conflict；转既有
      ``coc.take_intent.handle_take`` 单通道尝试获取（intent action+verb 拿起、
      target、text=""）。获取成功（state 确实入栏）不冲突；获取失败只 trace、
      不伪造，并回退到下方 hard conflict；
    · target 不在 possessions 也不在当前场景 → 声明不成立：返回 conflict
      verdict（focused_input 供既有 ``_fact_cover_hook`` 改写本轮输入并附事实行）；
    · 任何读取异常只 trace，不抛给玩家，不新增冲突。
    """
    if not isinstance(semantic_result, dict):
        return False, verdict
    if semantic_result.get("claim") is not True:
        return False, verdict
    operation = str(semantic_result.get("operation") or "").strip().lower()
    modality = str(semantic_result.get("modality") or "").strip().lower()
    completion = str(semantic_result.get("completion") or "").strip().lower()
    target = str(semantic_result.get("target") or "").strip()
    if (operation != "acquire" or modality != "asserted"
            or completion != "outcome_claimed" or not target):
        return False, verdict
    try:
        owned = _claim_target_owned(state, target)
    except Exception as exc:            # noqa: BLE001 - 判定异常只 trace，不炸回合
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"claim 判定失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return False, verdict
    if owned:
        if callable(trace):
            try:
                trace("engine", "claim_outcome",
                      f"round={round_no} target={target} held=true")
            except Exception:
                pass
        return False, verdict
    try:
        from coc.take_intent import _current_scene, _exact_item, _item_in_scene
        item = _exact_item(state, target)
        item_id = str((item or {}).get("id") or "").strip()
        scene_id, scene_name = _current_scene(state)
        in_scene = bool(item_id and _item_in_scene(
            state, item_id, scene_id, scene_name))
    except Exception as exc:            # noqa: BLE001 - 判定异常只 trace，不炸回合
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"claim 场景判定失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return False, verdict
    if in_scene:
        take_result = None
        try:
            from coc.take_intent import handle_take
            take_result = handle_take(
                state,
                {"intent": "action",
                 "action": {"verb": "拿起", "target": target}},
                round_no=round_no, text="")
        except Exception as exc:          # noqa: BLE001 - 失败只 trace，不伪造
            detail = f"failed {type(exc).__name__}: {exc}"
        else:
            if not isinstance(take_result, dict):
                detail = "skip reason=invalid_result"
            elif take_result.get("applied"):
                detail = (f"applied event_id="
                          f"{take_result.get('event_id') or ''}")
            else:
                detail = (f"skip reason="
                          f"{take_result.get('reason') or 'not_applied'}")
        if callable(trace):
            try:
                trace("engine", "claim_redirect_take",
                      f"round={round_no} target={target} {detail}")
            except Exception:
                pass
        acquired = False
        if isinstance(take_result, dict):
            try:
                acquired = bool(take_result.get("applied")) and \
                    _claim_target_owned(state, target)
                if (not acquired and take_result.get("ok")
                        and str(take_result.get("reason") or "")
                        == "already_owned"):
                    acquired = _claim_target_owned(state, target)
            except Exception:            # noqa: BLE001 - 不能确认就不算成功
                acquired = False
        if acquired:
            return False, verdict
    focused = _claim_focused_input(target, player_input, llm_input, pc_name)
    if callable(trace):
        try:
            trace("engine", "claim_conflict",
                  f"round={round_no} target={target} held=false")
        except Exception:
            pass
    return True, {
        "conflict": True,
        "reason": f"outcome_claimed 与事实不符：{target}",
        "focused_input": focused,
        "actions": [],
        "is_meta": False,
    }


# ======================================================
# ======================================================
# 后调用只读预筛；显式 0 → 关态 helper 一次判断后返回 {}，不 import
# coc.intent_router、零调用、零 trace（关态行为与旧缺省逐字相同）。
# 分工原则：路由只做字面原语预筛（程序客观层），不判语义、不接抽取器/写路径。
# AI 判断权保留：只输出候选标签供下游参考，不预判、不接管、不兜底。
# 有序度：路由异常只 trace intent_router 一条，不向回合主流程抛。
INTENT_ROUTER_ENV = "INTENT_ROUTER"


def intent_router_enabled() -> bool:
    """缺省 1 → 开；显式 0/其他非 1 值 → 关（关态零调用/零 import/零 trace）。"""
    return os.environ.get(INTENT_ROUTER_ENV, "1").strip() == "1"


def _maybe_route_intent(player_input, round_no, trace=None) -> dict:
    """INTENT_ROUTER 开启时：只读路由 player_input，仅 trace ``intent_router``。

    · 不接抽取器、不写状态、不改任何轮内变量；返回值调用方可忽略；
    · 关态返回 {}，不 import 任何 coc 模块、零调用、零 trace；
    · 异常只 trace ``intent_router``（类型 + 原文），不向上抛。
    """
    if not intent_router_enabled():
        return {}
    try:
        from coc.intent_router import route_intent
        result = route_intent(player_input)
    except Exception as exc:            # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "intent_router",
                      f"round={round_no} failed "
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return {}
    if callable(trace):
        try:
            modes = result.get("modes") if isinstance(result, dict) else []
            items = result.get("items") if isinstance(result, dict) else []
            trace("engine", "intent_router",
                  f"round={round_no} modes={','.join(modes or [])} "
                  f"items={len(items or [])}")
        except Exception:
            pass
    return result


def _intent_route_allows_take_drop(route_result) -> bool:
    """路由结果是否含 ``attempt``（纯函数，不写状态、不调抽取器）。

    照常；仅 communicate/observe/meta/narrative/unknown → 不调 take/drop。
    为兼容只给 ``items`` 的结果，modes 不含 attempt 时再看 items 的 mode。
    """
    if not isinstance(route_result, dict):
        return False
    modes = route_result.get("modes")
    if isinstance(modes, (list, tuple)) and "attempt" in modes:
        return True
    items = route_result.get("items")
    if isinstance(items, (list, tuple)):
        return any(isinstance(it, dict) and it.get("mode") == "attempt"
                   for it in items)
    return False


def _intent_route_take_drop_gate(route_result, round_no, trace=None) -> bool:
    """INTENT_ROUTER 开时的 take/drop 闸：含 attempt → True；否则 trace skipped → False。

    开关法：INTENT_ROUTER 关（显式 0）→ 恒 True，旧路径逐字不变（不 import、
    不读路由、不额外 trace）。有序度：trace 异常吞掉，不阻断回合。
    """
    if not intent_router_enabled():
        return True
    if _intent_route_allows_take_drop(route_result):
        return True
    modes = []
    if isinstance(route_result, dict):
        raw_modes = route_result.get("modes")
        if isinstance(raw_modes, (list, tuple)):
            modes = [str(m) for m in raw_modes]
    if callable(trace):
        try:
            trace("engine", "intent_router_gate",
                  f"round={round_no} skipped modes={','.join(modes)} "
                  f"reason=no_attempt")
        except Exception:
            pass
    return False


# ======================================================
# ======================================================
# 开关法：INTENT_ROUTER 关（显式 0）→ 门恒放行，不 import、不调路由、零额外 trace，
# 旧路径（dice_offer / 回检 / 标记扫描）逐字不变。
# 分工原则：程序只消费 route_intent 的 mode 字面标签（客观层），不判叙事语义、
# 不碰 dice_offer 内部、不写状态；「这句话是不是要检定」仍归 AI / dice_offer。
# AI 判断权保留：只对字面预筛为 meta/narrative/unknown 的轮跳过交棒，不预判、
# 不接管、不兜底抽取。
# 有序度：门控 / trace 异常吞掉，不阻断回合；路由异常（空结果）照常交棒。
# 剃刀原理：复用 3.91 已算出的 _route_result，不新增第二次路由调用。
_INTENT_DICE_SKIP_MODES = frozenset(("meta", "narrative", "unknown"))


def _intent_route_modes(route_result) -> list[str]:
    """取路由结果里的 mode 列表（modes 优先；缺失/空时回退 items[*].mode）。"""
    if not isinstance(route_result, dict):
        return []
    raw_modes = route_result.get("modes")
    modes: list[str] = []
    if isinstance(raw_modes, (list, tuple)):
        modes = [str(m) for m in raw_modes if str(m or "")]
    if modes:
        return modes
    items = route_result.get("items")
    if isinstance(items, (list, tuple)):
        for it in items:
            if isinstance(it, dict) and str(it.get("mode") or ""):
                modes.append(str(it.get("mode")))
    return modes


def _intent_route_skips_dice_handoff(route_result) -> bool:
    """路由是否**仅 meta/narrative/unknown**（纯函数；空/非 dict/混合 → False）。"""
    modes = _intent_route_modes(route_result)
    return bool(modes) and set(modes) <= _INTENT_DICE_SKIP_MODES


def _intent_route_dice_gate(route_result, round_no, trace=None) -> bool:
    """INTENT_ROUTER 开时的 dice 交棒闸：仅 meta/narrative/unknown → trace skipped
    并返回 False（跳过交棒）；其他模式返回 True。

    开关法：INTENT_ROUTER 关（显式 0）→ 恒 True，不读路由、不额外 trace。
    有序度：trace 异常吞掉，不阻断回合。
    """
    if not intent_router_enabled():
        return True
    if not _intent_route_skips_dice_handoff(route_result):
        return True
    modes = _intent_route_modes(route_result)
    if callable(trace):
        try:
            trace("engine", "intent_router_gate",
                  f"round={round_no} skipped modes={','.join(modes)} "
                  f"reason=only_meta_narrative_unknown")
        except Exception:
            pass
    return False


# ======================================================
# ======================================================
# → resolvable_missing → 补实体」；显式 0 或非 1 值 → 关，不 import
# coc.mention_grounding/mention_backfill，不读 mention_log、不写状态、零 trace
# （关态行为与接线前逐字相同）。
# 分工原则：程序只做字符串/场景/登记表的客观匹配，并把缺实体但具备前提的 mention
# 按既有写口落成实体（source=backfill）；叙事与「这指代是谁」的判断仍归 AI。
# AI 判断权保留：ambiguous / unresolved 不猜不补；materialize 失败原因原样 trace。
# 有序度：grounding/materialize 任何异常只 trace 一条，不向回合主流程抛。
MENTION_BACKFILL_ENV = "MENTION_BACKFILL"


def mention_backfill_enabled() -> bool:
    """缺省 1 → 开；显式 0 或其他非 1 值/空值 → 关（只认 1）。"""
    return os.environ.get(MENTION_BACKFILL_ENV, "1").strip() == "1"


def _maybe_apply_mention_backfill(state, player_input, round_no,
                                  trace=None) -> list[dict]:
    """MENTION_BACKFILL 开启（缺省 1；显式 0 关）时：grounding(player_input)
    → resolvable_missing → materialize。

    口径（约定 §一.3）：
    · 只补 ``status == "resolvable_missing"`` 的行（无实体且具备补正前提）；
      resolved / ambiguous / unresolved 一律不补；
    · 传入 grounding 返回的 ``mention_id``（mention_log 条目下标）；
      materialize 本身幂等（已 resolved / 已有实体不重复建）；
    · 成功/失败都 trace（失败带 reason 原文），异常只 trace warn 不向上抛；
    · 关态返回 ``[]``，不 import 任何 coc 模块、不读状态、零 trace。
    """
    if not mention_backfill_enabled():
        return []
    try:
        from coc.mention_grounding import (STATUS_RESOLVABLE_MISSING,
                                           ground_mentions)
        from coc.mention_backfill import materialize_mention
        grounded = ground_mentions(state, player_input)
    except Exception as exc:            # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"mention grounding 失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return []
    results: list[dict] = []
    for row in (grounded or []):
        if not isinstance(row, dict):
            continue
        if row.get("status") != STATUS_RESOLVABLE_MISSING:
            continue
        mid = row.get("mention_id")
        try:
            result = materialize_mention(state, mid)
        except Exception as exc:        # noqa: BLE001 - 旁路失败不得炸主流程
            result = {"ok": False, "entity_id": "",
                      "reason": f"exception: {type(exc).__name__}: {exc}"}
            if callable(trace):
                try:
                    trace("engine", "warn",
                          f"mention 补正失败（已忽略）："
                          f"{type(exc).__name__}: {exc}")
                except Exception:
                    pass
            results.append(result)
            continue
        results.append(result)
        if callable(trace):
            try:
                if result.get("ok"):
                    trace("engine", "mention_backfill",
                          f"round={round_no} mention_id={mid} "
                          f"entity_id={result.get('entity_id') or ''} "
                          f"reason={result.get('reason') or ''}")
                else:
                    trace("engine", "mention_backfill",
                          f"round={round_no} mention_id={mid} "
                          f"failed reason={result.get('reason') or ''}")
            except Exception:
                pass
    return results


# ======================================================
# ======================================================
# 开关法：ENTITY_CONTEXT 缺省 1（约定）→ 正常轮解析玩家输入实体、装配 1 跳
# 上下文、注入 KP（state 层，玩家不可见的 system 快照）；显式 0 或非 1 值 → 关，
# 不 import coc.entity_context，不解析、不装配、不注入、零 trace（关态行为与
# 接线前逐字相同）。
# 分工原则：名字/别名的字面命中与「取哪些已登记记录」是程序客观规则；这些事实
# 怎么用于叙事仍归 AI。程序不参透剧情、不生成内容。
# AI 判断权保留：只摆出已登记的客观记录，不替 AI 判断相关性、不做指代消解。
# 盲 AI 原则：注入的是给 KP 的事实文本，不向 KP 暴露检索/装配过程。
# 有序度：解析/装配/注入任何异常只 trace 一条 warn，不向回合主流程抛。
# 不改提示词；不依赖 KP 调读通道（独立只读装配）。
ENTITY_CONTEXT_ENV = "ENTITY_CONTEXT"


def entity_context_enabled() -> bool:
    """缺省 1 → 开；显式 0 或其他非 1 值/空值 → 关（只认 1）。"""
    return os.environ.get(ENTITY_CONTEXT_ENV, "1").strip() == "1"


def _maybe_inject_entity_context(state, player_input, round_no,
                                 assembler=None, trace=None) -> str:
    """ENTITY_CONTEXT 开启（缺省 1；显式 0 关）时：解析玩家输入实体 → 分块
    装配 → 注入 KP（state 层：硬状态 priority=1；人设 priority=6）。

    · 只在正常轮调用（调用方按 IC/非 start/非 injected 闸门）；
    · 状态块（name/位置/status/最后已知）priority=1：无卡也注入（硬事实）；
    · 人设块（池卡内核 + KP 外壳 + 1 跳旧事/旧话）priority=6：仅绑定池卡的
      目标；无卡不生成、不注人设；
    · 只在目标实体范围内装配；两块的 secret.content 都不进；
    · 无命中实体 / 两块都为空 → 不注入、零 trace，返回 ""；
    · 异常 → 只 trace warn（类型 + 原文），不向上抛，回合照常；
    · 关态返回 ""，不 import 任何 coc 模块、零读取/零注入/零 trace；
    · 不依赖 KP 调读通道，不写状态。
    """
    if not entity_context_enabled():
        return ""
    try:
        from coc.entity_context import (assemble_entity_persona,
                                        assemble_entity_state,
                                        resolve_player_entities)
        ids = resolve_player_entities(state, player_input)
        if not ids:
            return ""
        state_text = assemble_entity_state(state, ids)
        text = assemble_entity_persona(state, ids)
    except Exception as exc:            # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"entity_context 失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return ""
    state_text = state_text if isinstance(state_text, str) else ""
    text = text if isinstance(text, str) else ""
    has_state = bool(state_text.strip())
    has_persona = bool(text.strip())
    if not has_state and not has_persona:
        return ""
    if assembler is not None:
        if has_state:
            try:
                assembler.inject("state", state_text, priority=1,
                                 source="trunk")
            except Exception as exc:    # noqa: BLE001 - 注入失败不得炸主流程
                if callable(trace):
                    try:
                        trace("engine", "warn",
                              f"entity_context 状态注入失败（已忽略）："
                              f"{type(exc).__name__}: {exc}")
                    except Exception:
                        pass
                return ""
        if has_persona:
            try:
                assembler.inject("state", text, priority=6, source="trunk")
            except Exception as exc:    # noqa: BLE001 - 注入失败不得炸主流程
                if callable(trace):
                    try:
                        trace("engine", "warn",
                              f"entity_context 人设注入失败（已忽略）："
                              f"{type(exc).__name__}: {exc}")
                    except Exception:
                        pass
                return ""
    combined = "\n\n".join(
        part for part in (state_text.strip(), text.strip()) if part)
    if callable(trace):
        try:
            trace("engine", "entity_context",
                  f"round={round_no} entities={','.join(ids)} "
                  f"chars={len(combined)} state_chars={len(state_text.strip())} "
                  f"persona_chars={len(text.strip())}")
        except Exception:
            pass
    return combined


# ======================================================
# ======================================================
# 开关法：config.QUERY_EVIDENCE_ENABLED 缺省 1；显式 0 → 两个 helper 一次判断
# 后直接返回（不 import coc.query_evidence、零读取/零注入/零行为），正常叙事
# 轮完全不受影响。
# 分工原则：RAG 字面命中、取哪些原文、引用编号存在与否都是程序客观规则；
# 把这些原文组织成回答仍是 AI 的判断（程序不生成叙事、不改写原文）。
# AI 判断权保留：仅在询问轮把已有原文摆到问题旁、生成后按 E# 存在性做事后
# 校验；不替 AI 选答案，不做语义支持判定。
# 盲 AI 原则：KP 可见的只是【询问证据】事实文本与输出规范，不见程序在检索/
# 校验；证据块与引用标记不上屏。
# 有序度：构建/注入/校验异常只 trace warn、不阻断本轮；条数与原文长度有上限。
# 剃刀原理：只加注入 helper + 事后校验 helper；不写状态、不调 LLM、不改
# history/display 写面语义、不改既有 recall_contract 注入。
def query_evidence_enabled() -> bool:
    """QUERY_EVIDENCE_ENABLED（缺省 1；显式 0 回退）运行时读。"""
    return bool(getattr(config, "QUERY_EVIDENCE_ENABLED", False))


def _maybe_inject_query_evidence(state, player_input, round_no, *,
                                 history=None, display=None,
                                 assembler=None, trace=None) -> dict:
    """仅询问轮：prompt 组装前做指代路由并注入；返回 {'query','items',...}。

    · 关态 / 非询问轮：返回 {'query': False, 'items': []}（不 import、零行为）；
    · 显式实体 / 唯一强指代 / 普通 RAG：注入【询问证据】（空包用无证据块）；
    · 指代超出三轮、无候选、多候选：注入【询问澄清】，只让 KP 先反问；
      不查旧事、不回答事实，items 为空，后续跳过证据引用门；
    · 命中询问轮：证据/澄清块注入 static 层 priority=1（不覆盖 recall_contract
      的 static priority=0）；
    · 异常：只 trace warn 并返回 query=False（正常叙事不受影响）。
    """
    info = {"query": False, "items": [], "route": "", "clarify": False,
            "reason": ""}
    if not query_evidence_enabled():
        return info
    try:
        from coc import query_evidence as _qe
        if not _qe.is_query(player_input, state, round_no,
                            history=history, display=display):
            return info
        route = _qe.route_query(
            state, player_input, round_no,
            history=history, display=display)
        if route.get("clarify"):
            block = _qe.render_clarify()
            if assembler is not None:
                assembler.inject("static", block, priority=1,
                                 source="query_evidence")
            info.update({"query": True, "items": [],
                         "route": "clarify", "clarify": True,
                         "reason": str(route.get("reason") or "clarify"),
                         "reference": route.get("reference")})
            if callable(trace):
                try:
                    trace("query_evidence", "clarify",
                          f"round={round_no} reason={info['reason']} "
                          f"candidates={len(route.get('candidates') or [])} "
                          f"chars={len(block)}")
                except Exception:      # noqa: BLE001 - trace 面失败不影响注入
                    pass
            return info
        items = list(route.get("items") or [])
        block = _qe.render_evidence(items)
        if not block:
            block = _qe.NO_EVIDENCE_BLOCK
        if assembler is not None:
            assembler.inject("static", block, priority=1,
                             source="query_evidence")
        info.update({
            "query": True,
            "items": items,
            "route": str(route.get("route") or
                         ("evidence" if items else "no_evidence")),
            "clarify": False,
            "reason": str(route.get("reason") or ""),
        })
        if callable(trace):
            try:
                trace("query_evidence", "inject",
                      f"round={round_no} items={len(info['items'])} "
                      f"chars={len(block)} route={info['route']}"
                      + ("" if info["items"] else " no_evidence"))
            except Exception:      # noqa: BLE001 - trace 面失败不影响注入
                pass
        return info
    except Exception as exc:      # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"query_evidence 注入失败（已忽略，正常叙事不受影响）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:      # noqa: BLE001 - trace 面失败不影响主流程
                pass
        return {"query": False, "items": [], "route": "", "clarify": False,
                "reason": ""}


def _apply_query_gate(round_text, items, *, round_no=0, trace=None,
                      clarify=False) -> str:
    """询问轮生成后、写入/上屏前：按本轮证据包编号校验并过滤最终正文。

    · clarify=True：跳过证据引用门（不要求 [E#]），但不删除澄清句；空/纯标点
      → 程序兜底反问；
    · 正常证据/无证据：只改本轮最终 `round_text`；无证据时返回固定无记录兜底；
      证据包/引用标记/校验信息不进最终正文；
    · 异常只 trace warn 并保留原文（不阻断本轮）。
    """
    if not query_evidence_enabled():
        return round_text
    try:
        from coc import query_evidence as _qe
        gated = _qe.gate_answer(round_text, items or [],
                                clarify=bool(clarify))
    except Exception as exc:      # noqa: BLE001 - 事后校验失败不阻断本轮
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"query_evidence 引用门失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:      # noqa: BLE001 - trace 面失败不影响主流程
                pass
        return round_text
    if clarify and callable(trace):
        try:
            trace("query_evidence", "clarify",
                  f"round={round_no} gate=skipped "
                  f"preserve={bool(str(gated or '').strip())} "
                  f"fallback={gated == _qe.CLARIFY_ANSWER}")
        except Exception:      # noqa: BLE001 - trace 面失败不影响结果
            pass
    if not clarify and gated != str(round_text or "") and callable(trace):
        try:
            trace("query_evidence", "gate",
                  f"round={round_no} {len(str(round_text or ''))}→{len(gated)} 字"
                  + ("" if _items_has_evidence(items) else " no_evidence"))
        except Exception:      # noqa: BLE001 - trace 面失败不影响结果
            pass
    return gated


def _items_has_evidence(items) -> bool:
    if isinstance(items, dict):
        items = items.get("items")
    return bool(items)


# ======================================================
# ======================================================
# 开关法：config.INFO_STATE_ENABLED 控制；显式 0 → 不 import、不调用、零写入。
# 分工原则：捕获只按字面词表认明确的声音/传闻，记录为 provisional、来源未知；
# 不判断真假、不补写因果、不生成叙事。
# AI 判断权保留：捕获不替 KP 决定信息含义或回答；只把原文观察写入独立表。
# 盲 AI 原则：玩家视图只给 observation；后台 source/cause 不从此路径上屏。
# 有序度：异常只 trace warn，不阻断本轮；无匹配时零写入。
# 剃刀原理：纯规则捕获、零 LLM、只写 information_state 一张表。
def info_state_enabled() -> bool:
    """INFO_STATE_ENABLED（缺省 1；显式 0 回退）运行时读。"""
    return bool(getattr(config, "INFO_STATE_ENABLED", False))


def _capture_information_state(state, round_text, *, round_no=0,
                               player_input="", trace=None) -> dict:
    """生成后规则捕获明确的声音/传闻 → provisional information_state。

    · 关态 / 空文本 / 无匹配：零写入、零 trace（正常叙事路径不变）；
    · 只写 information_state，不新增 LLM 调用、不写其它状态类型；
    · 异常只 trace warn 并返回空结果，不阻断本轮。
    """
    if not info_state_enabled():
        return {"ok": False, "count": 0, "captured": [], "reason": "disabled"}
    if not str(round_text or "").strip():
        return {"ok": True, "count": 0, "captured": [], "reason": "empty"}
    try:
        from coc import information_state as _info_state
        result = _info_state.capture_from_narrative(
            state, round_text, round_no=round_no,
            player_input=player_input)
    except Exception as exc:      # noqa: BLE001 - 旁路失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"information_state 捕获失败（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:      # noqa: BLE001 - trace 面失败不影响主流程
                pass
        return {"ok": False, "count": 0, "captured": [], "reason": "exception"}
    if result.get("count") and callable(trace):
        try:
            trace("information_state", "capture",
                  f"round={round_no} count={result.get('count')} "
                  f"ids={','.join(result.get('info_ids') or [])}")
        except Exception:      # noqa: BLE001 - trace 面失败不影响主流程
            pass
    return result


# ======================================================
# ======================================================
# 宪法依据：
#   · 分工原则——正常 KP 有效 [E#] 路径不变；仅当 gate 后正文为空且本轮有
#     证据时，才用同一 LLM 做一次“只从证据原文抽取连续片段”的受控回答；
#     程序校验 evidence_id 存在且 text 是原文片段（不判语义支持）。
#   · 盲 AI 原则——受控消息只含问题与证据 E# 原文，不含旧场景/history/系统机制词。
#   · 有序度——失败/异常/坏 JSON/坏编号/非原文片段只 trace；兜底无记录
#     （NO_EVIDENCE_ANSWER），不向回合主流程抛、不写状态。
#   · 开关法——随 QUERY_EVIDENCE_ENABLED；关态不 import、不调用。
#   · 剃刀原理——单次调用、单 JSON schema、纯校验；不新增写口/状态。
QUERY_FALLBACK_MAX_TOKENS = 600


async def _maybe_query_fallback(llm, question, items, *, round_no=0,
                                trace=None) -> dict:
    """gate 后正文为空且本轮有证据时：追加一次受控抽取式 LLM 调用。

    返回 ``{"text", "called", "accepted", "reason"}``：
    · 无证据 / 开关关 / 无可用消息：不调用（called=False）；
    · 调用同一 LLM（只含问题 + 证据 E# 原文）→ 解析/校验；
    · 通过 → text=抽取文本（不含证据编号/校验信息）；
    · 坏 JSON/坏编号/非原文片段/异常 → text=NO_EVIDENCE_ANSWER；
    · 失败只 trace，不写状态、不改写其他轮内变量。
    """
    if not query_evidence_enabled():
        return {"text": "", "called": False, "accepted": False,
                "reason": "disabled"}
    try:
        from coc import query_evidence as _qe
    except Exception as exc:            # noqa: BLE001 - import 失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"query_evidence 受控回退不可用（已忽略）："
                      f"{type(exc).__name__}: {exc}")
            except Exception:
                pass
        return {"text": "", "called": False, "accepted": False,
                "reason": "import_failed"}
    no_record = _qe.NO_EVIDENCE_ANSWER
    if not _items_has_evidence(items):
        return {"text": no_record, "called": False, "accepted": False,
                "reason": "no_evidence"}
    messages = _qe.build_fallback_messages(question, items)
    if not messages or llm is None or not hasattr(llm, "stream_chat"):
        if callable(trace):
            try:
                trace("query_evidence", "fallback",
                      f"round={round_no} skip reason=no_messages")
            except Exception:
                pass
        return {"text": no_record, "called": False, "accepted": False,
                "reason": "no_messages"}
    called = False
    try:
        raw = ""
        called = True
        async for ev in llm.stream_chat(
                messages, None, temperature=0.0,
                max_tokens=QUERY_FALLBACK_MAX_TOKENS, allow_empty=True):
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "delta":
                raw += str(ev.get("text") or "")
            elif ev.get("type") == "stream_reset":
                raw = ""
        result = _qe.evaluate_fallback_answer(raw, items)
    except Exception as exc:            # noqa: BLE001 - 受控回退失败不得炸主流程
        if callable(trace):
            try:
                trace("engine", "warn",
                      f"query_evidence 受控回退失败（已忽略）："
                      f"{type(exc).__name__}: {exc}（round={round_no}）")
            except Exception:
                pass
        return {"text": no_record, "called": called, "accepted": False,
                "reason": "exception"}
    if result.get("ok"):
        text = str(result.get("text") or "")
        if callable(trace):
            try:
                trace("query_evidence", "fallback",
                      f"round={round_no} accepted chars={len(text)}")
            except Exception:
                pass
        return {"text": text, "called": called, "accepted": True,
                "reason": "ok"}
    if callable(trace):
        try:
            trace("query_evidence", "fallback",
                  f"round={round_no} reject reason={result.get('reason') or 'rejected'}")
        except Exception:
            pass
    return {"text": no_record, "called": called, "accepted": False,
            "reason": str(result.get("reason") or "rejected")}


# KP 提示词选择：生成侧固定读 prompts/kp_general.txt。
_KP_PROMPT_DEFAULT = "kp_general.txt"


def kp_prompt_name() -> str:
    """KP 提示词文件名：固定 prompts/kp_general.txt。"""
    return _KP_PROMPT_DEFAULT


# 第一批三件：coc__check / coc__san_check / trunk__add_possession。
# 第二批四件（查询工具）：gen__query_foundation / gen__query_content /
# gen__query_pc_profile / gen__query_npc_location。
# 第三批一件：gen__log_imprint（player_imprint 自动捕获保留，程序实现保留）。
# 第四批一件：gen__register_entity（后台 entity_scan 默认登记后，KP 不再手工
# 登记实体；程序内部直调、注册表、gateway.execute 保留）。
# KP 常规回调；内部 handler/注册表/获取写面保留，获取由 take_intent /
# kp_reconcile / event_apply 等既有触发面汇入 inventory 唯一写面）；
# gen__read_context 退出 KP 菜单（保留内部 handler/注册表，KP 唯一只读入口
# 收敛为 gen__query_state）。
# 后台地点意图流水线按叙事/移动意图更新地点，KP 只叙事；内部 handler /
# gateway.execute 直调与写面保留）。
# 后台从 KP 叙事抽取 world.time fact_proposal，经 ProposalScope/commit_round
# 提交阶段写；内部 handler / gateway.execute 直调保留（旧闸门/测试可直调）。
# trunk__change_hp / gen__update_npc_state / gen__npc_depart /
# gen__register_clue / gen__register_content 退出 KP 菜单与静态提示；
# 内部 handler / gateway.execute 直调与状态写路径一概保留。
# 只作用于菜单（kp_tools）；注册表、gateway.execute 直调与状态写路径一概保留
# （分工原则 / 开关法：程序侧对账/回检/门禁仍可直调；旧检定的程序实现不删）。
_KP_RETIRED_HIDDEN_TOOLS = (
    "coc__check",
    "coc__san_check",
    "trunk__add_possession",
    "gen__query_foundation",
    "gen__query_content",
    "gen__query_pc_profile",
    "gen__query_npc_location",
    "gen__log_imprint",
    "gen__register_entity",
    "gen__acquire_item",
    "gen__read_context",
    "gen__note_location",
    "gen__advance_time",
    "trunk__change_hp",
    "gen__update_npc_state",
    "gen__npc_depart",
    "gen__register_clue",
    "gen__register_content",
    # 输入控制提案处理（非世界事实），其余六件从 KP 输出 fact_proposal 抽取。
    'gen__note_time_context',
    'gen__set_slice_mode',
    'gen__reveal_undercurrent',
    'gen__use_ammo',
    'gen__note_temp',
    'gen__stage_major_event',
    'gen__bond_event',
)

# KP 工具循环/对账轮运行时拦截（不只是菜单隐藏）：时间/HP/NPC/线索/内容由
# 后台从 KP 输出抽取；KP 即使按旧习惯点名调用也不执行、不写状态。
_KP_RUNTIME_BLOCKED_TOOLS = (
    "gen__advance_time",
    "trunk__change_hp",
    "gen__update_npc_state",
    "gen__npc_depart",
    "gen__register_clue",
    "gen__register_content",
    # Phase7：剩余七件工具退出运行时调用面（内部 handler / gateway 直调保留）。
    'gen__note_time_context',
    'gen__set_slice_mode',
    'gen__reveal_undercurrent',
    'gen__use_ammo',
    'gen__note_temp',
    'gen__stage_major_event',
    'gen__bond_event',
)


# 元指令模板（检定重写警示/格式白名单警示/段级整轮重写指令）——注入 AI 的
# 行为本体；措辞调整会改变 AI 行为，改动前须确认因果。
# 检定纪律重写警示（元指令模板，工具名用真实工具名）。
# 性质：元指令（告诉 AI 流程规则），不是叙事指令；每次重写请求时追加到 messages 末尾。
# 文案为直接指令式（日志口吻→直接指令；70→51 字）。注入条件/位置/循环机制零改。
_CHECK_REWRITE_WARN = ("本轮未调用 coc__check 就叙述了检定结果。"
                       "请重来：先调 coc__check，再据骰值叙事。")

# 格式白名单重写警示（步 5.6）。性质同 _CHECK_REWRITE_WARN：
# 元指令（告诉 AI 输出通道规则），每次格式重写请求时追加到 messages 末尾。
# 文案为直接指令式（33→29 字）。
_FORMAT_REWRITE_WARN = "输出含格式标记。请只输出纯叙事，或 // 开头的 OOC。"

# 段级整轮重写指令（拦段处置改整轮重写，复用记录一致原则）：
# 命中段被拦 → 不推 → 把本轮 round_text 全文交重写 LLM（主对话流 messages.append，
# system 含 kp_general【语感示例】= 语感样本兜底；同款Ⅰ替换：round_text = v2）
# → 通过推 v2 → 耗尽丢弃+兜底。主体复用 _FORMAT_REWRITE_WARN（与 5.5/5.6 messages
# append user 警示同款先例，assembler 本体零涉——熔断第 4 项不触及的前提）。
# 措辞纪律：不含 FORMAT_GUARD_SYMBOLS / H 级 / W 级词（防重写警示自身回流触发段级递归）。
_SEG_REWRITE_ROUND = ("\n（重写指令：你本轮已输出的叙事全文如下——「{full}」。"
                      "其中出现了违规内容：「{bad}」。"
                      "请把本轮叙事完整重写为干净版本：保留全部情节与信息，问题部分改为"
                      "自然的叙事，全篇衔接通顺，第二人称，只输出叙事正文。）")
# 元指令模板接线：下方键控文案 dict 的值一律引用上方常量（非复制文本），
# 改文本只动常量处。

# ======================================================
# 主消息文本构造策略 · 缺省 dict
# 性质：键控文本缺省 = COC 原文；
# Engine(messages_text={...}) 按同键覆盖。消费点（各守卫/注入位）读 self.messages_text。
# 单源纪律：dict 值一律引用下方常量（非复制文本），文本改动只动常量处。
# ======================================================
_FACT_COVER_CONFIRM = "【KP 的直觉】以问句结尾，把下一步交给玩家。"
_FACT_COVER_FALLBACK_ASK = ("【KP 的直觉】玩家试图进行：{player_input}。"
                             "他是否坚持这个想法？")
_FACT_COVER_FACT_OWNED = "事实：{name}持有的是{possessions}。"
_FACT_COVER_FACT_EMPTY = "事实：{name}没有持有任何物品。"
_STATUS_ROUND_PREPARING = "第 {round_no} 轮 · KP 准备中…"
_STATUS_REWRITE_THINKING = "KP 重新整理思绪…"
_STATUS_RETCON_POLISHING = "KP 重新润色…"
# 严格提交模式：生成阶段客户端唯一可见的占位
# （整段正文定稿+对账通过后才一次性下发；见 process_round 步 7 前的对账段）。
_STATUS_STRICT_COMMITTING = "正在整理…"

# KP 草稿后对账轮：草稿结束后 +1 次小调用。
# 只取 tool_calls、不产出叙事/SSE；temperature=0、max_tokens≈256；超时回退现状。
_KP_RECONCILE_MAX_TOKENS = 256
_KP_RECONCILE_TEMPERATURE = 0.0
_KP_RECONCILE_TIMEOUT = 20.0

_DEFAULT_MESSAGES_TEXT = {
    "check_rewrite_warn": _CHECK_REWRITE_WARN,
    "format_rewrite_warn": _FORMAT_REWRITE_WARN,
    "seg_rewrite_round": _SEG_REWRITE_ROUND,
    "fact_cover_confirm": _FACT_COVER_CONFIRM,
    "fact_cover_fallback_ask": _FACT_COVER_FALLBACK_ASK,
    "fact_cover_fact_owned": _FACT_COVER_FACT_OWNED,
    "fact_cover_fact_empty": _FACT_COVER_FACT_EMPTY,
    "status_round_preparing": _STATUS_ROUND_PREPARING,
    "status_rewrite_thinking": _STATUS_REWRITE_THINKING,
    "status_retcon_polishing": _STATUS_RETCON_POLISHING,
    "status_strict_committing": _STATUS_STRICT_COMMITTING,
}

# 键完整性自检基准集（Engine.__init__ 消费——缺键构造期炸；
# 覆盖只做同键不改键集，防未来改坏 _DEFAULT_MESSAGES_TEXT 的单源缺省）。
_REQUIRED_MESSAGE_KEYS = frozenset(_DEFAULT_MESSAGES_TEXT)

# 段级切分器括号配对表：候选切点落在未闭合括号内时，
# 推迟到闭合符号之后的首个句末标点——拦截的必要条件（泄漏句号在括号内，硬切会把
# "独立成行圆括号"结构规则劈成两段残片双双失效）。引号为同字符开闭（开关式配对）。
# 属切分器新逻辑。
_SEG_BRACKET_PAIRS = {"（": "）", "(": ")", "「": "」", "《": "》",
                      "『": "』", "“": "”", "‘": "’", "\"": "\"", "'": "'"}


# 工具前奏特征判据：
# 现状"本跳有工具调用 → 跳尾残留全部丢弃"条件过宽——约 5%
# 误伤。改为
# "残留文本本身含工具调用特征才丢，纯叙事保留"：
#   a) 工具名词面：本轮开放工具名在残留文本中出现
#   b) 双下划线 token：模块__函数 形态
#   c) 前奏句式短语：保守小集合（宁窄勿宽——漏放的前奏由轮末 / 双保险
#      兜底；"调用"单词不入集防叙事误伤，反馈再扩）
# 措辞纪律同 _FORMAT_REWRITE_WARN 家族：不含 H/W 级词。
_SEG_PRELUDE_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*__[A-Za-z_][A-Za-z0-9_]*")
_SEG_PRELUDE_PHRASES = ("调用工具", "工具调用", "调用函数", "函数调用",
                        "tool_call", "function_call")


def _seg_hop_is_prelude(text: str, tool_names=()) -> bool:
    """工具前奏特征判型：含 a/b/c 任一特征 → 丢弃；纯叙事 → 保留缓冲。"""
    if _SEG_PRELUDE_TOKEN_RE.search(text):
        return True
    for _n in tool_names:
        if _n and _n in text:
            return True
    _low = text.lower()
    return any(_p in _low for _p in _SEG_PRELUDE_PHRASES)


# ======================================================
# 双版草稿去重
# AI 同轮自重写物理检测：事故形态 = AI 感知生成出错后不丢弃旧内容直接输出重写版，
# 「草稿+定稿」双版同屏。检测取物理特征（新内容复述已推送内容），不信任措辞标记
# （伪指令/标记拦截不属本批范围）；处置 = 整轮丢弃旧草稿，只保留最终定稿推送。
# 宁窄勿宽（工具前奏判型同款纪律）：单句 ≥20 字复述才单独触发，12-19 字需 ≥2 句
# 复述；<12 字句不参与（「门没有开。」式戏剧性重复零误伤）。trace 留痕供。
# ======================================================
_DUP_SIM_THRESHOLD = 0.82     # 近似复述判定阈值（difflib 归一化比率）
_DUP_MIN_CHARS = 12           # 参与比对的句子最小归一化长度
_DUP_STRONG_CHARS = 20        # 单句复述即触发的强长度阈值
_DUP_MAX_PROBE = 3            # 新内容最多取前 N 句参与检测

# ── 短句盲区修复─────────────────────────────
# 缺口实证：_DUP_MIN_CHARS=12 会把「我抬起头。」(4) 「看了你一眼。」(5)
# 全部过滤掉 → 短句复读在两侧检测里都不可见 → 原样上屏 + 原样入档，
# 用户看到「后半段输出两次」（形如「A。Ｂ。Ｂ。」且 B 由短句组成）。
#
# 而 12 字门槛是**刻意**的（见上方注释「门没有开。」式戏剧性重复零误伤），
# 不能直接调低。故补充路径用「**累计长度**」而不是「单句长度」来守门槛：
#   ① 开头**连续** ≥2 句（归一化 ≥4 字）逐句命中 old
#   ② 命中句**累计**归一化长度 ≥ _DUP_MIN_CHARS(12)
# ⇒ 「门没有开。门没有开。」= 5+5=10 < 12 → 仍不触发（零误伤保住）
# ⇒ 「我抬起头。看了你一眼。没说话。」= 4+5+3=12 → 触发（盲区补上）
_DUP_MIN_CHARS_SHORT = 4   # 短句参与比对的最小归一化长度
_DUP_SHORT_MIN_COUNT = 2   # 至少连续命中几句
_DUP_SHORT_MIN_TOTAL = 12  # 命中句累计归一化长度下限（与 _DUP_MIN_CHARS 对齐）


def _short_echo_cut(new_text: str, old_text: str) -> int:
    """短句连续复读 → 回声截断点（0 = 非回声）。

    只在原「长句面」判无复读时作兜底，不改长句语义。
    返回连续复述段末句在 new_text 里的字符偏移。
    """
    from difflib import SequenceMatcher

    def _nz(x):
        return re.sub(r"\s+", "", x or "")

    # 切 new（保留字符偏移）
    sents, cur = [], []
    for i, ch in enumerate(new_text or ""):
        cur.append(ch)
        if ch in config.SEGMENT_SENTENCE_ENDINGS:
            raw = "".join(cur)
            z = _nz(raw)
            if len(z) >= _DUP_MIN_CHARS_SHORT:
                sents.append((i - len(raw) + 1, i + 1, z))
            cur = []
    if len(sents) < _DUP_SHORT_MIN_COUNT:
        return 0

    old_norms = [_nz(x) for x in _split_dup_sentences(old_text)]
    old_norms = [x for x in old_norms if len(x) >= _DUP_MIN_CHARS_SHORT]
    if not old_norms:
        return 0

    matched, total, last_end = 0, 0, 0
    for _st, _en, z in sents:
        hit = False
        for oz in old_norms:
            if z == oz or SequenceMatcher(None, z, oz).ratio() >= _DUP_SIM_THRESHOLD:
                hit = True
                break
        if not hit:
            break                       # 连续段结束——其后属新内容
        matched += 1
        total += len(z)
        last_end = _en
    if matched >= _DUP_SHORT_MIN_COUNT and total >= _DUP_SHORT_MIN_TOTAL:
        return last_end
    return 0



def _split_dup_sentences(text: str) -> list:
    """按句末标点切句（与段级切分器同词表；只做比对单元，不承担推送切分）。"""
    _sents, _cur = [], []
    for _ch in text or "":
        _cur.append(_ch)
        if _ch in config.SEGMENT_SENTENCE_ENDINGS:
            _s = "".join(_cur).strip()
            if _s:
                _sents.append(_s)
            _cur = []
    _tail = "".join(_cur).strip()
    if _tail:
        _sents.append(_tail)
    return _sents


def _detect_self_rewrite(new_text: str, old_text: str) -> bool:
    """AI 同轮自重写判定：new 前几句与 old 中任一句近似复述（归一化后 SequenceMatcher
    比率 ≥ 阈值或完全相同）。触发 = 存在 ≥_DUP_STRONG_CHARS 的复述句，或复述句数 ≥2。
    纯函数零副作用；调用方（段级检查点）负责 trace 与处置。"""
    from difflib import SequenceMatcher  # 局部导入：仅命中检测路径时加载

    def _norm(s: str) -> str:
        return re.sub(r"\s+", "", s or "")

    # 碎片句（<12 字·省略号/句末标点切出的碎段）
    # 不消耗 probe 配额—— 四例复读漏网根因（复算实证：「……」碎片吃光
    # 3 句配额，高相似长句排在视野外）。先滤后切，配额只给有效句。
    _new_sents = [_norm(s) for s in _split_dup_sentences(new_text)]
    _new_sents = [s for s in _new_sents if len(s) >= _DUP_MIN_CHARS][:_DUP_MAX_PROBE]
    _old_sents = [_norm(s) for s in _split_dup_sentences(old_text)]
    _old_sents = [s for s in _old_sents if len(s) >= _DUP_MIN_CHARS]
    if not _new_sents or not _old_sents:
        # 短句盲区兜底：长句面全被过滤时，试短句连续复读
        if getattr(config, "SEGMENT_ECHO_SHORT", True):
            if _short_echo_cut(new_text, old_text) > 0:
                return True
        return False
    _matched, _strong = 0, False
    for _ns in _new_sents:
        if len(_ns) < _DUP_MIN_CHARS:
            continue
        for _os in _old_sents:
            if _ns == _os or SequenceMatcher(None, _ns, _os).ratio() >= _DUP_SIM_THRESHOLD:
                _matched += 1
                if len(_os) >= _DUP_STRONG_CHARS:
                    _strong = True
                break
    if _strong or _matched >= 2:
        return True
    # 短句盲区兜底（长句面有句但没命中时）
    if getattr(config, "SEGMENT_ECHO_SHORT", True):
        return _short_echo_cut(new_text, old_text) > 0
    return False


# ── 终端重复断言─────────────────────────────────
# 段级重写在长段下仍会漏网——旧草稿的尾巴没被截干净，
# 于是同一段叙述两现、同一场景四连复写。
#
# hop_echo_truncate 追的是「锚点对齐」，属细活且依赖现场；这里不追锚点，
# 在**输出定稿前**加一道兜底断言。两种形态：
#   ① 上一轮文本的尾巴（≥24 字）原样出现在本轮 → 从该尾巴之后重新开始
#   ② 本轮内部某 ≥30 字窗口出现两次 → 从第二次出现处截断
# 两者都保守：只在长段重合时动手，修辞性短句重复（"我不知道。我不知道。"）不动。
DUP_TAIL_MIN = 20
DUP_INNER_MIN = 20
DUP_KEEP_MIN = 8       # 截完还剩多少字才认；否则不动，交给上层兜底


# ── 输出文本归一─────────────
# 畸形内心：模型偶尔漏写 [内心] 前缀，直接把内心话接在台词后面——
#   「…"第三章改到哪儿了？"：他没解释太多，也好…」
#   下游 strip_inner_lines 只认「[内心]：」行，这个形态匹配不到，
#   于是内心话以「：…」的怪样子留在正文里（40 天记录里 1/80 轮）。
#   这里补回标记，让过滤链能正确识别。
_ORPHAN_INNER_RE = re.compile(r'([”"」』])\s*：\s*(?![“"「『])')

# 引号不统一：同一份记录里 19 轮用 ASCII "，61 轮用中文 “”，
#   用户看起来像排版坏了。这里把 ASCII 双引号按出现顺序成对转中文引号。
_ASCII_QUOTE_RE = re.compile('"')


def _repair_inner_markers(text: str) -> str:
    """漏写 [内心] 前缀的畸形形态 → 补回标准行首标记。"""
    if not text or ("：" not in text and ":" not in text):
        return text
    return _ORPHAN_INNER_RE.sub(lambda m: m.group(1) + "\n[内心]：", text)


def _marker_strip_tail(text: str, marker) -> tuple[str, int]:
    """定稿前标记零泄漏兜底：从标记最早出现处整段截断，并按句界收尾。

    `marker` 可以是单个字符串，也可以是候选标记列表（OOC `//骰子给你` 与
    旧版裸 `骰子给你`）；取最早出现位置，避免先剥裸标记把 `//` 留在正文。
    返回 (清理后文本, 丢弃字数)。只在标记协议开着时由 process_round 调用——
    正常路径下标记在流式扫描阶段已被拦住，这里是**第二道**（重写/润色/去重
    等钩子若把标记重新写回 round_text，绝不允许它进 history/display）。
    句界切点沿段级缓冲同一规则（未闭合括号内的句末标点不算切点，避免切在
    引语中间）；找不到句界 = 整段截掉（宁短勿留半句）。
    """
    if not text:
        return text, 0
    _markers = ([marker] if isinstance(marker, str) else list(marker or []))
    _idxs = [text.find(m) for m in _markers if m]
    _idxs = [i for i in _idxs if i >= 0]
    if not _idxs:
        return text, 0
    idx = min(_idxs)
    head = text[:idx]
    depth: list = []
    cut = None
    for i, ch in enumerate(head):
        if ch in _SEG_BRACKET_PAIRS:
            depth.append(_SEG_BRACKET_PAIRS[ch])
        elif depth and ch == depth[-1]:
            depth.pop()
        elif not depth and ch in config.SEGMENT_SENTENCE_ENDINGS:
            cut = i + 1
    kept = head[:cut] if cut else ""
    kept = kept.rstrip()
    return kept, len(text) - len(kept)


def _seg_chunks(text: str, size: int = 48) -> list[str]:
    """把定稿文本切成上屏块。

    回检协议下第一轮草稿整段被缓冲（不上屏），定稿后才一次性进段级管道；
    这里按“≥size 字且遇句末标点”切块，只为了保持打字机观感——切块不改变内容，
    守卫/闸门/记录一致性全走既有 `_seg_check_push` 同一路径。
    """
    out: list[str] = []
    cur = ""
    for ch in str(text or ""):
        cur += ch
        if len(cur) >= size and ch in config.SEGMENT_SENTENCE_ENDINGS:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def _normalize_quotes(text: str) -> str:
    """ASCII 双引号 → 中文引号（开/闭交替）。

    ★ 修正：首版对「奇数个引号」整段不动（怕把开引号变闭引号），
      结果 15 天跑完仍有 2 轮带 ASCII 引号——因为模型经常漏写收尾引号。
      改为：照常交替转换，若最后留下一个未闭合的开引号，把那一处改成闭引号
      （中文行文里落单的多半就是漏了收尾）。这样任何情况都能归一。
    """
    if not text or '"' not in text:
        return text
    out, opening = [], True
    for ch in text:
        if ch == '"':
            out.append("“" if opening else "”")
            opening = not opening
        else:
            out.append(ch)
    # 奇数个引号时，交替转换自然会让最后一个落成开引号 —— 这正好对应
    # 原文本身缺收尾，保持「中文引号但未闭合」比留着 ASCII 引号更统一。
    return "".join(out)


def _final_dup_guard(new_text: str, prev_text: str) -> tuple:
    """定稿前重复兜底。返回 (清理后文本, 说明)。说明为空 = 未动。"""
    t = (new_text or "").strip()
    if not t:
        return new_text, ""

    # ① 上一轮尾巴泄漏（重写没把旧草稿截干净）
    if prev_text:
        tail = (prev_text or "").strip()[-DUP_TAIL_MIN:]
        if len(tail) >= DUP_TAIL_MIN:
            idx = t.find(tail)
            if idx >= 0:
                rest = t[idx + len(tail):].lstrip("，。！？、 \n")
                if len(rest) >= DUP_KEEP_MIN:
                    return rest, "prev-tail"
                # 截完没啥剩的 → 不动，宁可留着也可让上层兜底
                return new_text, ""

    # ② 轮内长段自我复写（同一段描述连写多遍）
    seen = {}
    n = len(t)
    for i in range(n - DUP_INNER_MIN + 1):
        w = t[i:i + DUP_INNER_MIN]
        if w in seen:
            head = t[:i].rstrip("，。！？、 \n")
            if len(head) >= DUP_KEEP_MIN:
                return head, "inner-repeat"
            return new_text, ""
        seen[w] = i
    return new_text, ""


def _detect_echo_truncate(new_text: str, old_text: str) -> int:
    """· 回声截断点：new_text 开头连续复述 old 的前缀长度（0=非回声）。

    回声形态：续写跳把已推内容整段重发。
    判据（连续段·非全文比对）：new 开头有效句逐句 ≈ old 任一句，连续匹配
    ≥2 句即回声（单句重合=草稿重写形态——首句近似后分叉，走草稿重写现行处置）；
    截断点 = 连续复述段末句界——其后新内容续推，复读前缀
    不上面（保旧截新·旧稿已完整在屏不可收回）。
    与草稿重写形态（草稿重写语义：丢旧保新）由调用方先行 _detect_self_rewrite
    命中后经本函数分流——本函数返回 0 时走现行 draft 处置。
    """
    from difflib import SequenceMatcher  # 局部导入：仅命中检测路径时加载

    def _norm(s: str) -> str:
        return re.sub(r"\s+", "", s or "")

    sents = []          # (start, end, norm)——保留原文偏移（截断点用）
    cur = []
    for _i, _ch in enumerate(new_text or ""):
        cur.append(_ch)
        if _ch in config.SEGMENT_SENTENCE_ENDINGS:
            _s = "".join(cur)
            _n = _norm(_s)
            if len(_n) >= _DUP_MIN_CHARS:
                sents.append((_i - len(_s) + 1, _i + 1, _n))
            cur = []
    _old_norms = [_norm(s) for s in _split_dup_sentences(old_text)]
    _old_norms = [s for s in _old_norms if len(s) >= _DUP_MIN_CHARS]
    if not sents or not _old_norms:
        # 早退处也要走短句兜底：否则 echo_cut 恒 0 → 调用方掉进草稿重写路径
        # （清屏保新定稿），而新定稿仍含重复 → 重复照样上屏。
        if getattr(config, "SEGMENT_ECHO_SHORT", True):
            return _short_echo_cut(new_text, old_text)
        return 0
    _matched, _strong, _last_end = 0, False, 0
    for _st, _en, _ns in sents:
        _hit = False
        for _os in _old_norms:
            if _ns == _os or SequenceMatcher(None, _ns, _os).ratio() >= _DUP_SIM_THRESHOLD:
                _hit = True
                if len(_os) >= _DUP_STRONG_CHARS:
                    _strong = True
                break
        if _hit:
            _matched += 1
            _last_end = _en
        else:
            break          # 连续复述段结束——其后属新内容
    if _matched >= 2:          # 连续 ≥2 句复述（单强句=草稿重写·非回声）
        return _last_end
    # 短句盲区兜底：长句面判 0 时，试短句连续复读（≥2 句且累计 ≥12 字）
    if getattr(config, "SEGMENT_ECHO_SHORT", True):
        return _short_echo_cut(new_text, old_text)
    return 0


def _contract_normalize(text: str) -> str:
    r"""认知契约检测归一化：去空白/标点（含全角），保留文字数字。
    Unicode 语义下 \W 不吞 CJK（表意文字属 \w）；下划线显式并入删除集。
    归属：认知契约归核心（本函数与 _contract_declared 同族）——
    跨实例共用机制（其他实例同走 __START__ 契约相一），
    核心内整理零搬移。"""
    return re.sub(r"[\W_]+", "", text or "", flags=re.UNICODE)


def _contract_declared(raw_text: str) -> bool:
    """相一宣告判定：归一化后包含信号（容忍
    前后缀短变体，如"好的，演出开始"）且总长不超帽——长叙事文本恰好含「演出开始」
    （如剧情台词）恒被长度帽拒之门外。纯函数零副作用；trace/兜底由调用方处置。"""
    _norm = _contract_normalize(raw_text)
    return bool(_norm) and config.CONTRACT_SIGNAL in _norm \
        and len(_norm) <= config.CONTRACT_MAX_NORM_LEN


def _is_ooc_input(text: str) -> bool:
    """玩家输入侧 OOC：strip 后以 // 开头，**单独 "//" 不算**（旧 is_ooc 逐字同义）。"""
    s = (text or "").strip()
    return bool(s) and s.startswith("//") and s != "//"


def _is_ooc_reply(text: str) -> bool:
    """AI 回复侧 OOC：strip 后以 // 开头即算，**单独 "//" 也算**（旧 strip/lstrip 四处逐字同义）。"""
    return (text or "").strip().startswith("//")


# 已结算续写轮的输入前缀：引擎注入的系统事实（`dice_offer.injected_text`）——
# `（骰点结果：…）请继续。`。容忍前导空白、全/半角括号、关键词与冒号前后空格。
_RESOLVED_CONTINUATION_RE = re.compile(r"^\s*[（(]\s*骰点结果\s*[:：]")


def _is_resolved_continuation(text: str) -> bool:
    """已结算续写轮：输入以「（骰点结果：…）」开头（引擎注入的系统事实）。

    用途：`_rc_finalize` 在回检前识别这一轮——结果已由程序结算，AI 只做续写，
    回检不得再把续写当结果段二次裁断（草稿原样保留，不调回检）。

    设计依据：
      · 分工原则——程序只判输入格式前缀，不判叙事内容（客观是否 vs 叙事应该）；
      · AI 判断权保留——已结算结果之后的续写归 AI，引擎不接管、不二次裁断；
      · 开关法——只在回检开启的 `_rc_finalize` 内生效；回检关 → 零行为；
      · 剃刀原理——单一纯函数，不新增状态/开关/抓取层，只认既有注入协议。
    """
    return bool(_RESOLVED_CONTINUATION_RE.match(str(text or "")))


# injected 骰点结果续写轮 marker-only（只输出交棒标记、无叙事）重试一次：
# 附在注入 user 消息末尾，让 KP 直接叙述骰点结果。仅注入文案，不改主协议。
_RESUME_MARKER_RETRY_NUDGE = (
    "\n请直接叙述骰点结果，接着往下写；不要只写交棒标记。")


def _dice_resume_retry_messages(messages: list) -> list:
    """marker-only 续写重试一次：复制 messages，最后一条 user 消息末尾加提示。

    不改 messages 原列表、不新增消息（事实清单仍保持末位）；
    无 user 消息时原样返回复制列表。纯函数，便于确定性测试。
    """
    out = [dict(m) for m in (messages or [])]
    for m in reversed(out):
        if m.get("role") == "user":
            m["content"] = str(m.get("content") or "") + _RESUME_MARKER_RETRY_NUDGE
            break
    return out


# 主轮 marker-only / 空叙事重试一次：附在最后一条 user 消息末尾，让 KP
# 直接叙述本轮叙事（不误用 injected 的“骰点结果”文案）。仅注入文案，不改主协议。
_MAIN_ROUND_RETRY_NUDGE = (
    "\n请直接叙述本轮叙事，接着往下写；不要只写交棒标记。")


def _main_round_retry_messages(messages: list) -> list:
    """主轮 marker-only/空叙事重试一次：复制 messages，最后一条 user 消息末尾加提示。

    不改 messages 原列表、不新增消息（事实清单仍保持末位）；
    无 user 消息时原样返回复制列表。纯函数，便于确定性测试。
    """
    out = [dict(m) for m in (messages or [])]
    for m in reversed(out):
        if m.get("role") == "user":
            m["content"] = str(m.get("content") or "") + _MAIN_ROUND_RETRY_NUDGE
            break
    return out


def _strip_bare_ooc_separators(text: str) -> tuple:
    """移除“单独一行 `//`”（trim 后恰为 `//`）——它不是合法 OOC，是裸分隔符。

    · 只删整行 trim 后 == "//" 的行；有内容的 `//...` 行逐字保留（仍走 OOC 通道）；
    · 行内 `//`（不在行首）不动——那是叙事层问题，不在本函数范围；
    · 纯函数、零副作用：返回 (清洗后文本, 删除行数)，由调用方决定 trace/落点。

    设计依据：
    · 程序=物理支柱：输出格式是程序可强制的硬规则（同“定稿前标记零泄漏兜底”）；
    · 分工原则：只判格式（整行是否只有 `//`），不判叙事内容；
    · 剃刀原理：单点纯函数，不新增状态/开关/抓取层；
    · 有序度：删不掉的尾部空行/空正文不制造新故障（空正文本就不进 history）。
    """
    s = "" if text is None else str(text)
    if "//" not in s:
        return s, 0
    lines = s.split("\n")
    kept = [line for line in lines if line.strip() != "//"]
    removed = len(lines) - len(kept)
    if not removed:
        return s, 0
    return "\n".join(kept), removed


# ======================================================
# ======================================================
# 分工原则：程序只判「本轮 KP 输出是否为空/仅空白」这一客观事实，不判叙事内容、
# 不改写、不重试、不兜底；AI 判断权保留。
# 有序度：空输出只留标记与 trace，不向上抛错、不阻塞回合收尾。
# 剃刀原理：单一纯函数 + 两处 round_end 出口接线，不新增开关/配置/模块。
def _round_output_status(round_text) -> dict:
    """轮末 KP 输出空/空白判定（纯函数，零副作用）。

    返回 {"status", "empty_output", "soft_failure"}：
      · 空/仅空白（含 None）→ empty_output=True, soft_failure=True,
        status="soft_failure"；
      · 非空 → empty_output=False, soft_failure=False, status="ok"。
    只判「空不空」这一客观是否；非空判定不触碰文本内容与后续路径。
    """
    _empty = not str(round_text or "").strip()
    return {
        "status": "soft_failure" if _empty else "ok",
        "empty_output": bool(_empty),
        "soft_failure": bool(_empty),
    }


# ======================================================
# ======================================================
# 分工原则：程序只判「最终叙事是否非空、status 是否 ok」这一客观是否，
# 不判叙事内容、不代 AI 写补位文本。
# AI 判断权保留：空/错误/软失败轮不生成任何安全占位文本顶替 KP 叙事。
# 有序度：失败轮不把错误/空输出写进玩家 history，避免污染下一轮上下文。
# 剃刀原理：单一纯函数判据，两处轮末 history 出口共用；不新增开关/配置/模块。
def _round_writes_history(round_text, status: dict | None = None) -> bool:
    """轮末写玩家 history 的唯一判据：最终叙事非空且 status=ok。

    · status 缺省时按 ``_round_output_status(round_text)`` 推导；
    · empty_output / soft_failure / error 一律不写；
    · 只判空与状态，不检测内容、不改写、不生成安全占位。
    """
    _st = status if isinstance(status, dict) else _round_output_status(round_text)
    return (_st.get("status") == "ok"
            and bool(str(round_text or "").strip()))


class HookContext:
    """阶段钩子上下文。

    每相位每轮构造一次。权限约定（文档约束，非强制）：
      可写：llm_input（pre_generate 工作面）、round_text（round_guards/pre_persist
            工作面）、fact_covered（pre_generate 回写，核心 4.86 消费）、
            rewrite_count / llm_calls（累加回写，观测口径）、tool_log（round_guards
            重写产生新工具记录时整体替换）、action_gate（pre_generate 判官
            结果回写，A1 动作门 round_guards 消费）。
      约定 append-only：messages（重写警示语同构；round_guards 相位为 assemble 后的
            实列表，追加即生效）。
      只读：state / rules / gateway / llm / bus / services（四服务实例 dict）/
            session_id / saves_dir（当前会话 id
            与本实例档池根——阶段钩子定位会话级自有文件用；
            由 Engine 构造点传值，不写 state）/ fact_sheet_builder / player_input /
            round_no / is_ooc / is_start / fact_conflict / verdict / pc_name /
            messages_text（键控文案 dict，接线：hooks/guards 文案消费方经
            ctx 取值，核心单源缺省）。
      相位协调槽（通用、核心不解释内容）：change_applied——pre_persist 相位里
            前置钩子写、后续钩子读的本轮「已执行变更」记号（
            变更声明接回检：变更声明 checker 记 (entity_id, old, new)，
            fact_writeback 读它防重复写）；每轮 pre_persist 新列表，缺省 []。
            change_proposals / assert_proposals——
            前置钩子产提案、fact_writeback 末尾读两条提案调 fact_commit.commit；
            fact_commit_report 落提交报告。三者都是通用槽位，核心不解释内容；
            每轮 pre_persist 新值（[] / [] / {}）。
            relation_proposals / fact_compare_report / relation_commit_report——
            2.3 关系判定只产提案（不写），
            2.35 fact_commit 读提案折进/记候选。三个槽位同样通用，核心不解释
            内容；每轮 pre_persist 新值（[] / {} / {}）。
            claim_assert_proposals / claim_to_entry_report——
            2.12 claim 物化只产 assert 提案（带 claim_id），
            2.2 事实写回钩子与写回提案合并后一次 fact_commit.commit 写；report
            是 claim_to_entry 的过滤/拒绝读数。槽位通用，核心不解释内容；每轮
            pre_persist 新值（[] / {}）。
    不适用的字段在该相位为 None（如 pre_generate 的 messages 尚未 assemble）。
    """

    __slots__ = ("state", "rules", "gateway", "llm", "bus", "services",
                 "session_id", "saves_dir", "proposal_scope",
                 "entity_scan_scope", "entity_scan_report",
                 "location_precommitted_round",
                 "fact_sheet_builder", "player_input", "round_no",
                 "is_ooc", "is_start", "messages", "llm_input", "round_text",
                 "rewrite_count", "llm_calls", "tool_log",
                 "fact_conflict", "fact_covered", "verdict", "pc_name",
                 "messages_text", "action_gate", "change_applied",
                 "change_proposals", "assert_proposals", "fact_commit_report",
                 "claim_assert_proposals", "claim_to_entry_report",
                 "relation_proposals", "fact_compare_report",
                 "relation_commit_report")

    def __init__(self, **kw):
        for _k in self.__slots__:
            setattr(self, _k, kw.get(_k))


# 守卫执行序（5.5→5.6→5.65）——
#   _format_guard_hook 的 order=1.0 是为保三守卫原执行序（5.6 须扫 5.5 重写后的
#   新文本，5.65 润色最终文本）；序变 = 守卫链语义变。配套挂点：本文件
#   round_guards 相位调度处（改要连带核 coc/guards.py 5.5/5.65 注册）。
async def _format_guard_hook(ctx: HookContext):
    """核心 5.6 输出格式白名单守卫——round_guards 相位核心自注册（order=1.0）。

    函数体自 process_round 步 5.6 原样闭包形参化；order=1.0 是为保
    5.5(0.0) → 5.6(1.0) → 5.65(2.0) 原执行序——5.6 须扫 5.5 重写后的新文本。
    开关/豁免语义不变：CHECK_DISCIPLINE_ENABLED=0 急停、// 场外回应豁免、
    上限耗尽放行+trace（只留痕不惩罚）。
    """
    if (not config.CHECK_DISCIPLINE_ENABLED
            or not ctx.round_text.strip()
            or ctx.round_text.strip().startswith("//")):
        return
    _fmt = detect_format_violation(ctx.round_text)
    _fw = 0
    _flimit = config.TUNABLE["format_discipline"]["rewrite_limit"]
    while _fmt and _fw < _flimit:
        _fw += 1
        # 接线：文案经 ctx.messages_text（键控单源；Engine 构造点统一注入）
        yield {"type": "status", "text": ctx.messages_text["status_rewrite_thinking"]}
        ctx.messages.append({"role": "user",
                             "content": ctx.messages_text["format_rewrite_warn"]})
        _fv2_text = ""
        _fgen = ctx.llm.stream_chat(ctx.messages, [])   # 零工具开放
        ctx.llm_calls += 1
        async for ev in _fgen:
            if ev["type"] == "delta":
                _fv2_text += ev["text"]      # 同款：不 yield delta（当轮已见 v1）
            elif ev["type"] == "stream_reset":
                _fv2_text = ""               # 重试残片作废（残词拼接防线）
            elif ev["type"] == "finish_truncated":
                _tc = _seg_find_cut(_fv2_text)   # 截断句界裁齐
                _fv2_text = _fv2_text[:_tc] if _tc else ""
        if _fv2_text.strip():                # 空响应防御（理论不可达：stream_chat
            ctx.round_text = _fv2_text       # 空响应先抛 LLMError 走异常通道）
        _fmt = detect_format_violation(ctx.round_text)
    if _fmt:
        ctx.bus.trace("engine", "warn",
                      f"格式标记 {_fw} 次重写后仍违规，已放行（round={ctx.round_no} "
                      f"玩家输入={ctx.player_input[:50]} AI输出片段={ctx.round_text[:80]}）")
    ctx.rewrite_count += _fw
# [守卫链一体声明] 整条守卫链 5.5→5.6→5.65 为按序执行的行为本体——不只 5.6，三条一体：
#     5.5 检定纪律守卫 = coc/guards.py _check_discipline_hook（order=0.0 · 第一环）
#     5.6 格式白名单守卫 = 本文件 _format_guard_hook（order=1.0 · 第二环）
#     5.65 圆谎润色 = coc/guards.py _retcon_polish_hook（order=2.0 · 第三环）
#   任何一环 order 值变更 = 执行序变更 = 守卫链语义变更，改动前须确认因果。


# ======================================================
# provider 取值 helper
# ======================================================
# 三个「机制 provider」注入口（dice_offer / attr_gate / strict_commit）的取值
# 从直读 `_asm.<name>` 改为经本 helper，由开关 config.COC_PROVIDER_REGISTRY
# 决定来源（缺省 1 = registry 路径；=0 回退旧字段路径，行为逐字不变）。取值只在 Engine.__init__
# 发生一次——开关是「装配期开关」，运行期改 config 不影响已建 Engine。
def _provider(_asm, name: str):
    """取一个 Engine 注入口 provider。

    · `COC_PROVIDER_REGISTRY=0`（回退）→ 旧字段 `_asm.<name>`（逐字等价改动前，
      含「字段缺失即 AttributeError 早爆」的原语义——不加 getattr 默认值兜底）；
    · `=1`（缺省）→ `_asm.providers.get(name)`（registry 即唯一取值来源：未登记的
      name 取到 None = 无此机制，**不**回退旧字段——保证「registry 为真源」
      的判据不被静默绕过）；
    · registry 字段本身缺省（None：其他实例/探针自建 EngineAssembly 未填）→
      回退旧字段（兼容：开关 1 下不会让未填 registry 的旧装配静默丢机制）。

    同一实例保证在装配侧（coc/assembly 用 overrides 生效后的最终字段值登记，
    见 engine/provider_registry.py 头注）；本函数只取值，不构造/不包装/不拷贝。
    """
    if not _provider_registry_enabled() or getattr(_asm, "providers", None) is None:
        return getattr(_asm, name)
    return _asm.providers.get(name)


# Phase5b：已迁移 location 事件的抽取钩子——前移到 2.0 后 / 2.1 前执行一次，
# 原位置按钩子身份跳过（不重复提取/提交）。engine 零 coc import，按函数名识别。
_PRE_COMMIT_LOCATION_HOOK_NAMES = frozenset({
    "scene_graph_hook", "location_verifier_hook"})
_PRE_COMMIT_BOUNDARY_ORDER = 2.1


class Engine:
    """引擎组装根：持有全部主干组件与模块总线。"""

    def __init__(self, llm=None, messages_text=None,
                 session_migrations=None, assembly=None,
                 saves_dir=None) -> None:
        # ======================================================
        # 装配上移步骤 3 · 拆链终形态
        # ======================================================
        # Engine() 终语义 = A（无参报错，强制显式装配）+ None 字段直存式。
        # 9 处 COC 缺省链
        # 已上移 coc/assembly.py（build_default_assembly 满配 + build_coc_engine
        # 工厂——单源）；本文件三行 COC import 随拆归零 = 全严口径恢复
        # （engine/ 零 coc./companion. 实例 import）。满配等价双证（结构十二
        # 属性 + 同 mock 剧本行为轨迹逐字）见 scripts/b1_equiv_check.py。
        # 承诺「assembly=None ≡ 裸构造 ≡ 逐字段 COC 缺省（行为逐字不变）」
        # 自本批退役：裸 EngineAssembly() 直存 = 裸核心（缺项消费期暴露——
        # new_game 硬依赖 build_card 等处 AttributeError 早爆；裸核心可构造）。
        # duck-type 消费不变：assembly 只需具备 13 字段（其他实例/第三方自建同形
        # 对象），不做 isinstance 检查；字段缺失构造期 AttributeError 早爆。
        if assembly is None:
            raise EngineError(
                "Engine() 需显式装配（assembly=None）。COC 缺省链已拆除——"
                "Engine 不再知道 COC（engine/ 零实例 import）。"
                "修法二选一：\n"
                "  1. COC 工厂（缺省/部分覆盖）：from coc.assembly import "
                "build_coc_engine; engine = build_coc_engine(llm=...)\n"
                "  2. 自建 assembly（满控/裸核心）：from engine.engine_assembly "
                "import EngineAssembly; engine = Engine(assembly=EngineAssembly("
                "...))\n"
                "裸核心：EngineAssembly() 裸构造 = 全字段 None 直存（零解析；"
                "缺项消费期暴露，如 new_game 硬依赖 character_setup.build_card）")
        _asm = assembly
        # ---- 以下 9 链全部直存（_asm.X → self.X 零解析）----
        # fact_sheet_builder：直存（原 COC 缺省 build_fact_sheet 上移工厂；
        # 其他实例版经工厂 overrides 或显式 assembly 传入）
        self._fact_sheet_builder = _asm.fact_sheet_builder
        self.state = StateStore()
        # rules：直存（原 COC 缺省 RulesEngine() 上移工厂；duck-type 消费不变）
        self.rules = _asm.rules
        self.gateway = ToolGateway()
        # 两阶段提交段 apply_event 的 rules 通道：rules 装配后注入网关
        # （begin_proposal_scope 随 ProposalScope 携带；裸核心 rules=None 同值透传）。
        self.gateway.set_rules(self.rules)
        # Phase4：world.time 抽取/提交报告（只内存观测面，不写 StateStore）
        self._last_time_schema_report = None
        self._last_time_commit_report = None
        # Phase6：HP/NPC/线索/内容后台抽取报告（只内存观测面）
        self._last_phase6_reports = []
        # Phase5b：每轮唯一轮级 ProposalScope（entity/location/time 共用）——
        # 在 2.0 后 / 2.1 前一次性 commit。旧 _entity_scan_scope/_location_scope
        # 字段仅保留为外部测试的兼容注入口（解析时按同一 scope 读取），不再各自提交。
        self._round_scope = None
        self._last_round_commit_report = None
        self._entity_scan_commit_attempted = False
        self._last_entity_scan_report = None
        self._last_entity_scan_commit_report = None
        # 兼容字段（不再由引擎创建独立 scope；仅外部测试可直接注入同一 scope）。
        self._location_scope = None
        self._last_location_commit_report = None
        self._entity_scan_scope = None
        self.bus = ModuleBus()
        self.assembler = ContextAssembler()
        # session_migrations：直存 + None 归一 ()——「无迁移=空链」语义统一；
        # COC 链由工厂默认提供 build_session_migrations——旧档兼容保命行为
        # 在工厂侧，严禁静默改 ()。链按序执行、逐项幂等（TF-9/9b 锁定）。
        # saves_dir：直参——None → 全局缺省；显式传值 = 一实例一档池（saves 通道物理分离）。
        self._session_migrations = session_migrations if session_migrations is not None else ()
        self._saves_dir = saves_dir
        self.sessions = SessionManager(saves_dir=self._saves_dir,
                                       migrations=self._session_migrations)
        # llm：None → LLMClient()（核心件缺省，非 COC 知识——保留；工厂同款。
        # 接口同步：剧本/文案/采样经 LLMClient 构造注入）
        self.llm = llm or LLMClient()
        # services：dict 直存（缺键 = None——部分 dict 的补全责任在调用方/
        # 工厂 overrides 通道；四服务满配由工厂 build_all(engine.llm) 提供，
        # 同 llm 实例零旁路纪律在工厂侧。编剧 AI 仅持有不调用）
        _services = _asm.services or {}
        self.reviewer = _services.get("reviewer")
        self.fact_checker = _services.get("fact_checker")
        self.retcon = _services.get("retcon")
        self.screenwriter = _services.get("screenwriter")
        # messages_text：主消息文本键控覆盖（核心机制原样保留——基准 dict 在
        # 本模块非 COC import； 保险丝不变：覆盖只做同键不改键集）
        self.messages_text = {**_DEFAULT_MESSAGES_TEXT, **(messages_text or {})}
        _missing = _REQUIRED_MESSAGE_KEYS - self.messages_text.keys()
        if _missing:
            raise ValueError(f"messages_text 缺键: {sorted(_missing)}")
        # test_channel：直存 + falsy 归一 None（无通道语义；原 COC 双态
        # TEST_MOCK_CHECK 开→MockChannel / 关→None 在工厂侧）。暂存
        # （session_id → 命令 dict）随迁通道实例内部。
        self._test_channel = _asm.test_channel or None
        # guard_lexicon：直存（原 COC 缺省 26 名上移工厂；() = 裸核心空表
        # Fail-Safe 退化方向正确：H 级机制词表主体仍在；元组 = 整表覆盖）
        self._guard_lexicon = _asm.guard_lexicon
        # rules.setup_tools：条件化（裸核心 rules=None 跳过——「裸核心可构造」
        # 承诺；满配路径与拆前行为一致）。coc__ 命名空间（规则专属工具）
        if self.rules is not None:
            self.rules.setup_tools(self.gateway, self.state)
        # trunk_tools：直存（falsy → 整体跳过——非 COC 实例不注册；满配 =
        # register_trunk_tools，签名 (gateway, state, rules)）
        self._trunk_tools = _asm.trunk_tools
        if self._trunk_tools:
            self._trunk_tools(self.gateway, self.state, self.rules)   # COC 侧三工具
        # dice_offer：骰子交棒机制。
        # 三态同 trunk_tools 族：None = 无此机制（裸核心/其他实例自建装配）；
        # 值 = provider 对象（COC = coc.dice_offer 模块）——本文件零 coc import
        # 只按 duck-type 调协议函数（协议全文见 coc/dice_offer.py 头注）。
        # register 绑 gateway/state/rules：注册 coc__offer_dice 工具 +
        # dice_check 扩展状态类型（pending/resolved 随 state snapshot 进存档）。
        # 取值经 _provider：开关 COC_PROVIDER_REGISTRY=1（缺省）走 assembly.providers
        # 注册表、=0 回退旧字段（同一实例，装配侧保证；见 helper 头注）。
        self._dice_offer = _provider(_asm, "dice_offer")
        if self._dice_offer is not None:
            self._dice_offer.register(self.gateway, self.state, self.rules)
        # attr_gate：属性变动前置检定门禁。
        # 与 dice_offer 同族：None = 无门禁（裸核心/其他实例自建装配）；值 = provider
        # 对象（COC = coc.attr_gate 模块）——本文件零 coc import，只按
        # duck-type 调 register / pre_execute / record_result / handoff_result /
        # note_resume（协议全文见 coc/attr_gate.py 头注）。开关 config.COC_ATTR_GATE
        # 在 provider 内读：关态（缺省 0）下四个协议函数一次判断后返回，零行为。
        # 取值经 _provider（COC_PROVIDER_REGISTRY 开关；同 dice_offer）。
        self._attr_gate = _provider(_asm, "attr_gate")
        if self._attr_gate is not None:
            self._attr_gate.register(self.state, self.rules)
        # strict_commit：严格提交模式。与 dice_offer/
        # attr_gate 同族：None = 无此模式；值 = provider 对象（COC = coc.strict_commit
        # 模块）——本文件零 coc import，只按 duck-type 调 enabled/begin/
        # reconcile/request_check/stash/draft/drop_draft/drop_stale/settle/
        # note_commit/note_record（协议全文见 coc/strict_commit.py 头注）。
        # register 绑 state：注册扩展类型 strict_commit（baseline/draft/records 随
        # state snapshot 进存档 → 断线/刷新后 draft 可恢复）。开关
        # config.COC_STRICT_COMMIT 在 provider 内读：关态（缺省 0）下单次判断返回。
        # 取值经 _provider（COC_PROVIDER_REGISTRY 开关；同 dice_offer）。
        self._strict_commit = _provider(_asm, "strict_commit")
        if self._strict_commit is not None:
            self._strict_commit.register(self.state)
        # KP 草稿后对账轮：最近一次对账调用统计
        # （只读观测面；开关 0 不写、不读，行为逐字不变）。
        self._kp_reconcile_last: dict = {}
        self._setup_core_tools()   # gen__ 两通用工具
        # stage_hooks：唯一 dict 通道（原 None→三相直附分支已拆——COC 四钩子
        # 3.95/5.5/5.65/pre_persist 由工厂 _stage_hooks_dict dict 化注入；
        # 注册项 = {"hook": callable, "order": float}，相位执行按 (order,
        # 注册序) 排序；核心 5.6 格式守卫由核心自注册 round_guards order=1.0
        # 在前——保 5.5→5.6→5.65 原序）
        self._stage_hooks = {p: [] for p in ("pre_inject", "pre_generate",
                                             "round_guards", "pre_persist")}
        # stage_registry：第一步——把
        # _stage_hooks 的条目包装成显式 Stage 注册表。_stage_hooks 一字不删
        # （开关 0 走它；外部装配口与 b1_* 探针的既有断言不变），registry 与它
        # 同步：核心 5.6 守卫与工厂注入项都经 add_stage_hook 双写。
        # 开关 config.COC_STAGE_REGISTRY（缺省 1）只在 _run_stage_hooks 读：
        # 0（回退）→ 旧列表；1（缺省）→ registry.for_phase()。两态同一批 hook 对象、同一
        # (order, 注册序) 排序键——见 engine/round_stage.py 头注。
        self._stage_registry = StageRegistry()
        self.add_stage_hook("round_guards", _format_guard_hook, 1.0)
        for _ph, _items in (_asm.stage_hooks or {}).items():
            for _it in _items:
                if isinstance(_it, tuple):
                    self.add_stage_hook(_ph, _it[0], _it[1])
                else:
                    self.add_stage_hook(_ph, _it)
        # character_setup：直存（原 COC 缺省 CharacterSetup 上移工厂；与
        # trunk_tools 不同，假值无「跳过」语义——new_game 硬依赖 build_card，
        # 裸核心消费期 AttributeError 早爆）
        self._character_setup = _asm.character_setup
        # 会话级外部仓库适配器：
        # 装配容器注入，engine 只按 duck-type 回调。
        # 缺省 None（显式 EngineAssembly / 其他实例自建装配 = 无外部仓库语义）。
        self._session_store = getattr(_asm, "session_store", None)

    # ======================================================
    # 模块装配
    # ======================================================
    def register_module(self, module) -> None:
        self.bus.register(module)
        # 引导期上下文：模块在 on_register 里注册工具/类型（进程级，一次即可）
        ctx = ModuleContext(self.state, AIPrimitives(self.bus, self.gateway, self.assembler, module.name),
                            self.bus, session_id="boot", round_no=0,
                            saves_dir=self.sessions.saves_dir)
        module._last_ctx = ctx
        self.bus.run_hook(module.name, "on_register", ctx)
        self.bus.trace("bus", "health", str(self.bus.get_health_report().get(module.name)))

    def module_ctx(self, module_name: str, session_id: str, round_no: int) -> ModuleContext:
        return ModuleContext(self.state, AIPrimitives(self.bus, self.gateway, self.assembler, module_name),
                             self.bus, session_id=session_id, round_no=round_no,
                             saves_dir=self.sessions.saves_dir)

    def _run_round_end_hooks(self, session_id: str, round_no: int,
                             round_text: str, tool_log: list[dict]) -> None:
        """模块 on_round_end 执行器（S4/S5 钩子提案通道最小切口）。

        每个钩子执行期间绑定 hook ProposalBuilder（gateway.begin_hook_proposal；
        开关 0 / 无作用域 → None，旧路径逐字不变）。钩子结束后仅当 builder
        有 ops 时才加程序侧 system_record 并登记为提案（进入同一作用域，
        随既有 commit_round 提交）；无 ops 不产生提案、不改状态。
        仅覆盖 on_round_end；不改 pre_persist / on_player_input。
        """
        for m in self.bus.enabled_modules():
            _hook_builder = self.gateway.begin_hook_proposal(
                module=m.name, hook="on_round_end")
            # Phase4/5b：time_flow.on_round_end 也走同一轮级 scope（默认开关
            # 仍 0；只为 time_flow 绑定 builder，不改其他模块/其他flag）。
            if (_hook_builder is None and m.name == "time_flow"):
                _min_scope = getattr(self, "_round_scope", None)
                if _min_scope is None:
                    _resolve = getattr(self, "_project_scope_for_hooks", None)
                    if callable(_resolve):
                        try:
                            _min_scope = _resolve(
                                session_id=session_id, round_no=round_no)
                        except Exception:      # noqa: BLE001 - 建不了走旧路径
                            _min_scope = None
                if (_min_scope is not None
                        and getattr(_min_scope, "status", "") == "open"):
                    _hook_builder = tool_proposal.ProposalBuilder(
                        _min_scope,
                        tool=f"hook__{m.name}__on_round_end",
                        intent_id=(f"hook:{m.name}:on_round_end:"
                                   f"r{int(_min_scope.round_no)}:1"),
                        args={"module": m.name, "hook": "on_round_end"},
                        writer=m.name, call_seq=0,
                        draft_text=str(round_text or ""))
            if _hook_builder is None:
                self.bus.run_hook(m.name, "on_round_end",
                                  self.module_ctx(m.name, session_id, round_no),
                                  round_text, tool_log)
                continue
            with tool_proposal.bind_builder(_hook_builder):
                self.bus.run_hook(m.name, "on_round_end",
                                  self.module_ctx(m.name, session_id, round_no),
                                  round_text, tool_log)
            if _hook_builder.ops:
                # 钩子后有 ops：程序侧 system_record 证据 + 登记进同一作用域
                _hook_builder.add_system_record()
                self.gateway.finish_hook_proposal(_hook_builder)

    async def _run_player_input_hooks(self, session_id: str, round_no: int,
                                      player_input: str) -> None:
        """模块 on_player_input 执行器（异步钩子提案通道最小切口）。

        每个钩子执行期间绑定 hook ProposalBuilder；开关 0 / 无作用域 → None，
        旧路径逐字不变。钩子结束后仅当 builder 有 ops 时才加程序侧
        system_record 并登记为提案（进入同一作用域，随既有 commit_round 提交）；
        无 ops 不产生提案、不改状态。仅覆盖 on_player_input。
        """
        # 与 on_round_end 共用同一 gateway/builder 协议；这里取一次方法引用。
        _begin_hook = self.gateway.begin_hook_proposal
        _bind_builder = tool_proposal.bind_builder
        for m in self.bus.enabled_modules():
            _hook_builder = _begin_hook(module=m.name, hook="on_player_input")
            if _hook_builder is None:
                await self.bus.run_hook_async(
                    m.name, "on_player_input",
                    self.module_ctx(m.name, session_id, round_no), player_input)
                continue
            with _bind_builder(_hook_builder):
                await self.bus.run_hook_async(
                    m.name, "on_player_input",
                    self.module_ctx(m.name, session_id, round_no), player_input)
            if _hook_builder.ops:
                # 钩子后有 ops：程序侧 system_record 证据 + 登记进同一作用域
                _hook_builder.add_system_record()
                self.gateway.finish_hook_proposal(_hook_builder)

    # ======================================================
    # KP 工具面
    # ======================================================
    def kp_hidden_tools(self) -> tuple:
        """KP 生成轮剔除的写工具：KP_READONLY=1 时为
        `config.KP_READONLY_HIDDEN_TOOLS`（四件登记/入册工具），缺省 0 时为空。

        单一来源：菜单（kp_tools）与工具循环拦截（process_round 步 5）共用，
        避免两处判断漂移。
        """
        if config.kp_write_tools_off():
            return tuple(getattr(config, "KP_READONLY_HIDDEN_TOOLS", ()))
        return ()

    def kp_dice_hidden_tools(self) -> tuple:
        """暂停模式下 KP 生成轮剔除的直检工具。

        `COC_DICE_PAUSE=1`（产品缺省）= `config.COC_DICE_PAUSE_HIDDEN_TOOLS`
        （coc__check / coc__san_check）：KP 菜单不再出现直检入口，检定只走交棒
        （OOC 标记 / coc__offer_dice）。只作用于菜单（kp_tools）；注册表与网关直调
        一概不动——程序侧对账/回检/门禁仍可 `gateway.execute` 直调（分工原则）。
        `COC_DICE_PAUSE=0` → 空元组，旧行为逐字不变（开关法）。
        """
        if bool(getattr(config, "COC_DICE_PAUSE", True)):
            return tuple(getattr(config, "COC_DICE_PAUSE_HIDDEN_TOOLS", ()))
        return ()

    def kp_tools(self) -> list[dict]:
        """本轮交给 KP 生成使用的工具清单（openai tools 形态）。

        KP_READONLY=1 时剔除 `config.KP_READONLY_HIDDEN_TOOLS`
        （四件登记/入册工具）；COC_DICE_PAUSE=1 时再剔除两件直检工具
        （`kp_dice_hidden_tools`）；`_KP_RETIRED_HIDDEN_TOOLS`（工具退役第一批：
        coc__check / coc__san_check / trunk__add_possession；第二批四件查询工具：
        gen__query_foundation / gen__query_content / gen__query_pc_profile /
        gen__query_npc_location；第三批：gen__log_imprint；第四批：
 gen__register_entity——后台登记默认后 KP 不再手工登记实体；：
        gen__acquire_item / gen__read_context——KP 只读入口收敛为 gen__query_state）
        始终剔除。
        其余工具面与注册表一概不动；注册表/网关直调保留程序实现与状态路径。
        单一来源：生成路径（process_round）与本开关的自检脚本共用本方法。
        """
        tools = self.gateway.openai_tools()
        hidden = tuple(dict.fromkeys(
            tuple(self.kp_hidden_tools()) + tuple(self.kp_dice_hidden_tools())
            + _KP_RETIRED_HIDDEN_TOOLS))
        if not hidden:
            return tools
        return [t for t in tools
                if str(((t or {}).get("function") or {}).get("name") or "") not in hidden]

    def get_module(self, name: str):
        """按名取模块实例（等价于总线查询）。"""
        return self.bus.get_module(name)

    # ======================================================
    # 阶段钩子（决议(a) /）：注册 + 相位执行器
    # ======================================================
    def add_stage_hook(self, phase: str, hook, order: float = 0.0) -> None:
        """外部装配口：注册阶段钩子。hook 协议见 _run_stage_hooks / HookContext。

        第一步起双写：`_stage_hooks`（开关 0 的执行源）与 `_stage_registry`
        （开关 1 的执行源）。两源同一批 hook 对象、同一 order——开关只换取值
        来源，不换内容；相位校验与异常文本保持原样（未知相位仍列出
        `_stage_hooks` 的相位，与引入本开关之前逐字相同）。
        """
        if phase not in self._stage_hooks:
            raise EngineError(f"未知阶段钩子相位：{phase}（可用：{list(self._stage_hooks)}）")
        _order = float(order)
        # Stage 先构造（校验 id/phase/order），成功后才落两源，避免半写。
        # id = 相位内注册序号（与 __init__ 包装既有条目时的编号规则一致）。
        _stage = Stage(id=f"{phase}:{len(self._stage_hooks[phase])}",
                       phase=phase, order=_order, fn=hook)
        self._stage_hooks[phase].append({"hook": hook, "order": _order})
        self._stage_registry.add(_stage)

    async def _run_stage_hooks(self, phase: str, ctx, *, post_hook=None):
        """按 (order, 注册序) 执行相位内钩子。

        协议：async generator hook(ctx) 逐事件 yield（SSE dict，原样透传前端）；
        普通 async def hook(ctx) 纯副作用 await。单 hook 异常 → trace(hook_error)
        留痕后跳过（降级哲学=宁可漏不可误，与事实核查/retcon/leak_check 同款），
        相位内其余钩子与主流程照常。

        执行源由开关 config.COC_STAGE_REGISTRY 决定（缺省 1）：
          0（回退）→ 旧 `_stage_hooks` 列表（与引入本开关之前逐字等价）；
          1（缺省）→ `StageRegistry.for_phase()`。
        两态排序键同为 (order, 注册序)、hook 对象同一批，故顺序/事件/trace 一致。

        post_hook（可选）：每个钩子执行完成后调用（可 await）；为旧 pre_persist
        逐钩子回调保留的通用扩展口（Phase5b 起 pre_persist 的单提交边界改由
        ``_pre_persist_with_entity_commit`` 显式控制），异常只留痕不阻断。
        """
        if _stage_registry_enabled():
            _hooks = [st.fn for st in self._stage_registry.for_phase(phase)]
        else:
            _hooks = [_ent["hook"] for _seq, _ent in
                      sorted(enumerate(self._stage_hooks.get(phase, [])),
                             key=lambda _x: (_x[1]["order"], _x[0]))]
        for _hook in _hooks:
            try:
                if inspect.isasyncgenfunction(_hook):
                    async for _ev in _hook(ctx):
                        yield _ev
                else:
                    await _hook(ctx)
            except Exception as _e:
                self.bus.trace("engine", "hook_error",
                               f"{phase} 钩子 {getattr(_hook, '__name__', _hook)} 异常："
                               f"{type(_e).__name__}: {_e}（跳过，主流程继续）")
            if post_hook is not None:
                try:
                    _ph_res = post_hook(_hook, ctx)
                    if inspect.isawaitable(_ph_res):
                        await _ph_res
                except Exception as _e:
                    self.bus.trace(
                        "engine", "hook_error",
                        f"{phase} 提交后处理 {getattr(_hook, '__name__', _hook)} 异常："
                        f"{type(_e).__name__}: {_e}（跳过，主流程继续）")

    # ======================================================
    # 主干通用工具 · 留核心两件（拍板 3：gen__note_time_context / gen__note_location
    # 为通用需求，其他实例实例也可能用）；COC 专属三件已下放 coc/trunk_tools.py（
    # 经 trunk_tools 参数注入注册）
    # ======================================================
    def _setup_core_tools(self) -> None:
        def note_time_context(args: dict) -> dict:
            """AI 按需锚定时间上下文（clock 是 time_flow 扩展类型，经 state 通用 API
            读写，主干注册零耦合；程序不硬锁——显式再调即覆盖，「只答一次」靠守则管）。

 两阶段迁移：有 builder 时读写
            clock.now 只走 builder；无 builder（开关 0 / 未声明）走下方逐字旧路径。"""
            builder = tool_proposal.current_builder()
            if builder is not None:
                now = builder.get_data("clock", "now", None)
            else:
                now = self.state.get_data("clock", "now", None)
            if not now:
                return {"error": "时钟不可用（time_flow 禁用或未初始化），无法锚定时间上下文。"}
            _tmax = int(config.TUNABLE.get("time_flow", {}).get("note_context_max_chars", 12))
            year = str(args.get("year") or "").strip()
            season = str(args.get("season") or "").strip()
            changed = []
            if year:   # 钳帽 12 字符
                now["year_note"] = year[:_tmax]
                changed.append("year_note")
            if season:
                now["season"] = season[:_tmax]
                changed.append("season")
            if not changed:
                return {"updated": False,
                        "note": "year 与 season 均为空，未写入（两参可独立可同时传入）。"}
            if builder is not None:
                builder.set_data("clock", "now", now)
                # 工具 schema 不改（盲 AI）：正文已出现时追加叙事引文；另始终附加
                # 程序侧 system_record（本次调用 intent/tool）证据，真实时序下不
                # 因草稿为空而 evidence_missing。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
            else:
                self.state.set_data("clock", "now", now, source="trunk")   # 轮末 _save_session 自然落盘
            return {"updated": True, "changed": changed,
                    "now": {"day": now.get("day"), "slot": now.get("slot"),
                            "year_note": now.get("year_note"), "season": now.get("season")}}

        self.gateway.register_tool(
            "gen__note_time_context",
            "按需锚定时间上下文（写一次即可；忘记调用不影响游戏运行，仅状态栏少显示一项）："
            "①开局第 1-2 轮描写环境时，把当前季节写入 season（如「深秋」，一次）；"
            "②玩家问「现在几几年」你作答后，把所答年份写入 year（如「2018年」，一次）；"
            "③季节应随剧情变化时（约 30 天后）再次调用更新 season。两参可独立可同时传入。",
            {"type": "object",
             "properties": {
                 "year": {"type": "string",
                          "description": "游戏内当前年份（作答玩家后写入，如 2018年/民国十七年）"},
                 "season": {"type": "string",
                            "description": "游戏内当前季节（开场描写环境时写入，如 深秋）"}},
             "required": []},
            note_time_context, source="trunk")
        # schema/注册位置/owner；TOOL_TWO_PHASE_ENABLED 缺省 0，关态走逐字旧路径。
        self.gateway.set_tool_write_mode("gen__note_time_context", "proposal")
        # 本工具由核心注册（注册位置不动），但写入的是
        # time_flow 的 clock → 声明工具归属 time_flow，让 owner 审计把 handler 内的
        # set_data 归到该模块（此前按 engine 计会记 1 笔跨 owner 写）。
        self.gateway.set_tool_owner("gen__note_time_context", "time_flow")

        def _place_name_norm(value) -> str:
            """实体名归一：去全部空白 + 剥两端引号/括号/句读（只消书写差异）。"""
            _s = re.sub(r"\s+", "", str(value or ""))
            return _s.strip("「」『』“”\"'‘’《》〈〉()（）[]【】{}"
                            ",，.。;；:：!！?？、…—-–").strip()

        # · 分工原则（程序管客观是否）：只对已登记 place 的 name/alias 做字面
        #   变体匹配（去括号 / 分隔符取所有段 / 剥离「的」后半段 / 去方位·结构后缀），
        #   不造地点、不做近义归并、不解析叙事；
        # · AI 判断权保留 + 有序度：多候选不猜（拒 place_ambiguous），未登记仍
        #   拒 place_not_registered；读失败按未登记拒绝，不抛给调用方；
        # · 剃刀：复用 state 已登记实体，不新增表/开关，不改写入面。
        # 后缀加「门前/下方」等；依据同为分工原则（字面客观匹配）与 AI 判断权保留
        # （多候选/未登记仍拒绝，不自动造地点）。
        _PLACE_BRACKET_RE = re.compile(
            r"[（(【\[{「『][^）)\]】}」』]*[）)\]】}」』]")
        _PLACE_SEP_RE = re.compile(r"[·•・｜|/／→]")
        _PLACE_SUFFIXES = ("附近", "入口", "出口", "门口", "门前", "门后",
                           "旁边", "前面", "后面", "上面", "下面", "侧面",
                           "对面", "上方", "下方", "大殿", "大厅",
                           "内部", "外部", "里面", "外面",
                           "内", "里", "中", "外")

        def _place_variant_keys(value) -> list[str]:
            """单段文字的字面变体键（只消书写/方位结构差异，不猜地点）：
            去括号 / 剥离「的」后半段 / 去方位·结构后缀。"""
            _keys: list[str] = []

            def _add(_text) -> None:
                _key = _place_name_norm(_text)
                if _key and _key not in _keys:
                    _keys.append(_key)

            _raw = str(value or "")
            _add(_raw)
            _nobracket = _PLACE_BRACKET_RE.sub("", _raw)
            if _nobracket != _raw:
                _add(_nobracket)
            for _ in range(2):           # 剥离「的」后半段（如「…的湖滩」→「…」）
                _grew = False
                for _key in list(_keys):
                    if "的" in _key:
                        _new = _key.split("的", 1)[0]
                        if _new and _new not in _keys:
                            _keys.append(_new)
                            _grew = True
                if not _grew:
                    break
            for _ in range(2):           # 叠用后缀（如「…入口外」）最多剥两层
                _grew = False
                for _key in list(_keys):
                    for _suf in _PLACE_SUFFIXES:
                        if _key.endswith(_suf) and len(_key) > len(_suf):
                            _new = _key[:-len(_suf)]
                            if _new not in _keys:
                                _keys.append(_new)
                                _grew = True
                            break
                if not _grew:
                    break
            return _keys

        def _place_variant_key_tiers(value) -> list[list[str]]:
            """分层字面变体键（分隔符取所有段，不猜地点）：
            ① 整串变体；② 分隔符目标段（最后段）变体；③ 分隔符其余段变体。
            目标段优先=沿用旧「分隔符后取目标段」语义（已有六类不变）；
            目标段无命中再回退其余段。各层内多候选由调用方按 place_ambiguous 拒绝。
            """
            _raw = str(value or "")
            _full = _place_variant_keys(_raw)
            _bases: list[str] = []
            for _text in (_raw, _PLACE_BRACKET_RE.sub("", _raw)):
                _n = _place_name_norm(_text)
                if _n and _n not in _bases:
                    _bases.append(_n)
            _targets: list[str] = []
            _others: list[str] = []
            for _base in _bases:
                _parts = [p for p in _PLACE_SEP_RE.split(_base) if p]
                if len(_parts) > 1:      # 分隔符取所有段（不只目标段）
                    if _parts[-1] not in _targets:
                        _targets.append(_parts[-1])
                    for _part in _parts[:-1]:
                        if _part not in _others:
                            _others.append(_part)
            _tiers: list[list[str]] = [_full] if _full else []
            for _group in (_targets, _others):
                _keys: list[str] = []
                for _text in _group:
                    for _key in _place_variant_keys(_text):
                        if _key not in _keys:
                            _keys.append(_key)
                if _keys:
                    _tiers.append(_keys)
            return _tiers

        def _place_registered_keys(ent: dict, _builder=None) -> list[str]:
            """place 实体的已知称呼：core.name + core.aliases + alias 条目。

 两阶段迁移：有 builder 时别名读取
            只走 builder.get_data；无 builder 走 self.state 旧读路径。"""
            _core = ((ent.get("data") or {}).get("core") or {})
            _raw_names: list = [_core.get("name")]
            _aliases = _core.get("aliases")
            if isinstance(_aliases, (list, tuple)):
                _raw_names.extend(_aliases)
            try:
                _eid = str(ent.get("id") or "")
                if _builder is not None:
                    _rows = _builder.get_data("entity_entry", _eid, {}) or {}
                else:
                    _rows = self.state.get_data("entity_entry", _eid, {}) or {}
                if isinstance(_rows, dict):
                    for _row in _rows.get("entries") or []:
                        if (isinstance(_row, dict)
                                and _row.get("kind") == "alias"):
                            _raw_names.append(_row.get("content"))
            except Exception:      # noqa: BLE001 - 别名读失败按无别名
                pass
            _out: list[str] = []
            for _name in _raw_names:
                _key = _place_name_norm(_name)
                if _key and _key not in _out:
                    _out.append(_key)
            return _out

        def note_location(args: dict) -> dict:
            """AI 锚定当前地点（写 clock.now.place；与 note_time_context 完全同构：
            get→写 place→set_data；时钟不可用复用同款 error 兜底）。
            第一设计原则：程序不解析叙事，地点事实只认 AI 主动报告；忘调不致命，
            仅事实清单缺地点行（与 season/year_note 同降解等级）。

 地点登记校验：
            · 依据分工原则（程序管客观是否）：目标 place 必须是已登记 place 实体
              （按实体名/别名归一），未登记不写 clock；
 · 地点变体归一：只认已登记
              place 的 name/alias；允许去括号、分隔符取所有段、剥离「的」后半段、
              去方位/结构后缀字面变体；多候选不猜，写 clock 仅唯一命中；
            · AI 判断权保留：写入前校验，不预判、不接管叙事；
            · 有序度：读实体失败按未登记拒绝，不抛给调用方；
            · 剃刀：复用 state 已登记实体，不新增表/开关。

 两阶段迁移：有 builder 时
            clock.now 读取、place 实体/别名读取与 clock.now.place 写入只走 builder；
            无 builder（开关 0 / 未声明）走下方逐字旧路径。authority no-op 保留。"""
            # AUTHORITY=1 时本工具失效——地点只由
            # pre_persist 2.1 的 entity_claim → 2.15 LocationAuthority 写；装配时
            # 通常已不注册（见下方），
            # 此处防运行中开关变化后仍被调用（no-op，不改 clock、不写 place）。
            if (bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))
                    or bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED",
                                    False))):
                # A=1 或 B=1：地点行只由对应 pre_persist 钩子写（单写面）。
                return {"updated": False}
            builder = tool_proposal.current_builder()
            if builder is not None:
                now = builder.get_data("clock", "now", None)
            else:
                now = self.state.get_data("clock", "now", None)
            if not now:
                return {"error": "时钟不可用（time_flow 禁用或未初始化），无法锚定地点。"}
            _pmax = int(config.TUNABLE.get("fact_sheet", {}).get("place_max_chars", 16))
            place = str(args.get("place") or "").strip()
            if not place:
                return {"updated": False, "note": "place 为空，未写入。"}
            _target = _place_name_norm(place)
            try:
                if builder is not None:
                    _entities = builder.list_entities(only_world=False)
                else:
                    _entities = self.state.list_entities(only_world=False)
            except Exception:      # noqa: BLE001 - 只读防呆；读失败按未登记拒绝
                _entities = []
            _places: list[tuple[str, set[str]]] = []
            for _ent in _entities or []:
                if not isinstance(_ent, dict) or _ent.get("type") != "place":
                    continue
                _keys = set(_place_registered_keys(_ent, builder))
                if _keys:
                    _places.append((str(_ent.get("id") or ""), _keys))
            # ① 精确/既有归一（去空白、剥两端）唯一命中优先；多候选不猜。
            _hits = {_pid for _pid, _keys in _places if _target in _keys}
            # ② 无精确命中时才走分层字面变体（整串 → 目标段 → 其余段）；
            #    每层内仍多候选不猜，命中即止。
            if not _hits:
                for _tier in _place_variant_key_tiers(place):
                    _vkeys = set(_tier)
                    _hits = {_pid for _pid, _keys in _places
                             if _keys & _vkeys}
                    if _hits:
                        break
            if not _hits:
                return {"updated": False, "allowed": False,
                        "status": "rejected", "reason": "place_not_registered",
                        "error": f"地点「{place}」未登记为 place 实体，未写入地点。"}
            if len(_hits) > 1:
                return {"updated": False, "allowed": False,
                        "status": "rejected", "reason": "place_ambiguous",
                        "error": f"地点「{place}」匹配到多个已登记 place 实体，"
                                 "无法唯一确定，未写入地点。"}
            now["place"] = place[:_pmax]
            if builder is not None:
                builder.set_data("clock", "now", now)
                # 工具 schema 不改（盲 AI）：正文已出现时追加叙事引文；另始终附加
                # 程序侧 system_record（本次调用 intent/tool）证据。
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
            else:
                self.state.set_data("clock", "now", now, source="trunk")   # 轮末 _save_session 自然落盘
            return {"updated": True, "place": now["place"]}

        # AUTHORITY=1 时从 KP 菜单移除
        # gen__note_location（地点只由 pre_persist 2.1 claim → 2.15 authority 写；
        # handler 首行另加 no-op 防运行中开关变化）。AUTHORITY=0 时注册逐字不变。
        if not (bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))
                or bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED",
                                False))):
            self.gateway.register_tool(
                "gen__note_location",
                "锚定玩家当前所在地点（写入事实清单「地点」行，写一次即可）："
                "①开场描写环境确定玩家位置时调用一次（如「城南旧货铺门口」）；"
                "②玩家移动到明显的新地点（进城/入店/抵达另一建筑）时更新。"
                "忘记调用不影响游戏运行，仅事实清单缺地点行。",
                {"type": "object",
                 "properties": {
                     "place": {"type": "string",
                               "description": "当前地点短语（超长自动截断），如 城南旧货铺门口"}},
                 "required": []},
                note_location, source="trunk")
            # 同 gen__note_time_context——核心注册、
            # time_flow 域写入（clock.now.place），归属标 time_flow。
            self.gateway.set_tool_owner("gen__note_location", "time_flow")
            # schema/注册位置/owner；TOOL_TWO_PHASE_ENABLED 缺省 0，关态走逐字旧路径。
            self.gateway.set_tool_write_mode("gen__note_location", "proposal")

    # ======================================================
    # 新游戏局（沙盒自由模式）
    # ======================================================
    def new_game(self, character: dict, mode: str = "",
                 user_id: str | None = None) -> str:
        """新建会话。可选 mode（classic|immersive，非法值归一 classic，缺省 classic），
        写入世界地基 display_mode 随 state 快照跨轮存活；_save_session 统一落 meta.mode。
        缺口③安全半：可选 user_id → new_session 落 owner 登记（存档
        payload["owner"]·None=单用户缺省同形）。"""
        # 事务边界只包 StateStore 状态创建/写面，到 background_canon 为止：
        # sessions.new_session / 存档文件在其后才落，回滚只回内存状态，
        # 不会出现“文件层已有会话、内存状态已回滚”的不一致。
        with self.state.transaction():
            self.state.reset()
            self.bus.trace("engine", "new_game", f"新局：{character.get('name')}")
            # 角色卡：时机=实体创建前（留核心），
            # 内容=COC 公式 + rule 包形状 + 建卡钳帽（coc/character_setup.py）
            _card = self._character_setup.build_card(character)
            pc_id = self.state.create_entity("pc", _card, source="new_game")
            self.state.write_foundation("pc_id", pc_id, source="new_game")
            # 初始物品名字只存在于玩家输入/建卡数据，
            # 实体化后物品栏写 ID（卡片 core 不再写名字列表）。
            # 实现放在注入的 character_setup 侧（COC = seed_items），engine 零 coc
            # import；失败只 trace、不阻断新局。
            self._seed_initial_items(_card, character)
            # 显示模式入地基
            self.state.write_foundation("display_mode",
                                        mode if mode in ("classic", "immersive") else "classic",
                                        source="new_game")
            # 修复②：选择世界面板偏好入地基。
            # 存快照随档持久（restore 恢复）→ process_round 每轮重注入 static，存档恢复后一致。
            # ①：消除「来源」概念——plotMode（AI随机/自行编写/混合）已废，
            # 后端不记录来源不区分；文本框内容（plot）= 玩家最终想要的文本，原样落库。
            _wp_raw = character.get("world_prefs") or {}
            wp = {k: v for k, v in _wp_raw.items() if k != "plotMode"}
            if wp:
                # 沙盒贴标签：world_prefs=玩家偏好=跨模组=global
                self.state.write_foundation("world_prefs", wp, source="new_game", layer="global")
            # 引力种子：时机=world_prefs 落库后、模块 on_new_session 前
            # （留核心）；内容=引力类型初始化 + 剧情构想落库（coc/character_setup.py）
            self._character_setup.seed_world(character, self.state)

            # 模块 on_new_session（启用中的模块；开关法：禁用模块不参与）
            # 本钩子在 sessions.new_session 之前执行（下方），
            # 此刻真 session id 尚不存在 → 先置「无会话上下文」，钩子里的
            # inject_hidden_instruction（本局基调/氛围词/混沌种子）记未绑定，创建后立刻归户。
            self.bus.begin_round(None)
            for m in self.bus.enabled_modules():
                self.bus.run_hook(m.name, "on_new_session", self.module_ctx(m.name, "new", 0), character)

            # 编剧背景卡生成——调用点=模块
            # on_new_session 钩子后（六源齐备：world_prefs 落库 / module_config+time_start
            # 钩子内 / 引力与目标种子 seed_world / 角色卡 build_card）。编剧读全部原始源判
            # 「玩家 vs 模组」矛盾（以玩家为准）输出 4 字段背景卡，落库 background_canon
            # （沙盒贴标签：整合体含玩家偏好成分=global；一次定不再变，读档不重跑）。
            # 重试 1 次附违反说明，耗尽 → BackgroundIntegrationError 冒泡=开局失败
            # （不降级不兜底，无存档残留——本调用点在 sessions.new_session 前）。
            _bg_card = self.screenwriter.produce_background_sync(self.state)
            self.state.write_foundation("background_canon", _bg_card,
                                        source="screenwriter", layer="global")
            # 初始地点/场景种子：background_canon.region → 初始 place + clock.now.place
            # + scene.active（经既有 set_scene_active 单写面）。COC 侧实现（duck-type：
            # 装配未提供该方法 / 第三方自建装配 → 跳过）；时机在背景卡落库后、事务内。
            _seed_scene = getattr(self._character_setup, "seed_initial_scene", None)
            if _seed_scene is not None:
                _seed_scene(self.state, _bg_card)

        session_id = self.sessions.new_session(character, user_id=user_id)
        # 会话标识生成后立刻回调外部仓库
        # （池文件按本会话归户：新局预生成的池从这里一次性落文件；无池则只绑定）。
        self._notify_session_store("on_new", session_id)
        # 把 on_new_session 期间「未绑定」的约束归户到
        # 本局（首轮照旧消费；不归户会丢，归错则串到别的局）。
        self.bus.adopt_unbound(session_id)
        self._save_session(session_id, history=[], round_no=0)
        return session_id

    def _seed_initial_items(self, card: dict, character: dict | None = None) -> None:
        """新局初始 possessions → item 实体 + 物品栏 ID。

        duck-type：character_setup 提供 `seed_items(state, card, character)` 才调用
        ——COC 实现有（coc/character_setup）；其他实例/第三方自建装配没有 = 跳过，零影响。
        `character` 是玩家输入的原始建卡数据（初始物品名字在这里，卡片 core 只存 ID）。
        失败只 trace、不阻断新局——实体化是物理事实补建，不抢新局成败。
        设计原则：程序=物理支柱（客观落库）；盲 AI（不注入、不注册工具）；剃刀（只此
        一个调用点）；有序度（失败容忍，不追求全覆盖）。
        """
        seed = getattr(self._character_setup, "seed_items", None)
        if seed is None:
            return
        try:
            created = seed(self.state, card, character or {})
            if isinstance(created, (list, tuple)) and created:
                self.bus.trace("engine", "seed_items",
                               f"初始物品实体化：{len(created)} 件")
        except Exception as exc:      # noqa: BLE001 - 失败只 trace，不阻断新局
            self.bus.trace("engine", "seed_items",
                           f"初始物品实体化失败：{type(exc).__name__}: {str(exc)[:120]}")

    # ---- PC 只读查询（去重：8 处只读 next(...) 收敛；写入路径不经过）----
    def _pc_entity(self, sess_or_state=None):
        """只读：PC 实体（type=="pc"），无则 None。sess_or_state 缺省 = self.state。"""
        _st = self.state if sess_or_state is None else sess_or_state
        return next((e for e in _st.list_entities() if e["type"] == "pc"), None)

    def _pc_core(self) -> dict:
        """只读：PC core 档（等价旧 `(pc or {}).get("data", {}).get("core", {})`）。"""
        return (self._pc_entity() or {}).get("data", {}).get("core", {})

    def _pc_display_core(self, pc) -> dict:
        """只读：PC core 的显示副本（`possessions` 由 ID 投影成名字）。

        物品栏 entity_id 迁移：状态层只存 ID；UI / round_end 只读面
        在这里投影（`engine.entity_names` 与 `coc/inventory.names` 同一实现）。
        不修改原 core（list_entities 返回的 data 与 state 同对象，必须复制）。
        """
        core = dict(((pc or {}).get("data") or {}).get("core") or {})
        if "possessions" in core:
            core["possessions"] = _display_names(
                self.state, core.get("possessions") or [])
        return core

    # ======================================================
    # 会话读取
    # ======================================================
    def _load_session(self, session_id: str) -> dict:
        sess = self.sessions.load(session_id)
        self.state.restore(sess["state"])
        # restore 只还原 StateStore；
        # 池正文在会话外独立仓库（按本 session 归户 + 旧档 state.npc_pool 迁移）。
        # 失败只 trace，不阻断读档（池文件坏 ≠ 存档坏）。
        self._notify_session_store("on_load", session_id)
        self.bus.import_switches(sess.get("switches", {}))
        return sess

    def _notify_session_store(self, event: str, session_id: str) -> None:
        """回调装配注入的会话外部仓库（duck-type：on_load/on_new）。

        engine 零 coc import，只知道「有一个
        外部仓库适配器在本生命周期点要看一眼」；池文件路径/旧档迁移全在实例侧
        （coc/npc_pool_store）。事件失败只 trace，不改变读档/开局结果。
        """
        store = getattr(self, "_session_store", None)
        if store is None:
            return
        fn = getattr(store, event, None)
        if fn is None:
            return
        try:
            fn(session_id, self.state, self.sessions.saves_dir)
        except Exception as exc:      # noqa: BLE001 - 外部仓库失败不阻断主流程
            try:
                self.bus.trace("session_store", "warn",
                               f"{event} {session_id}："
                               f"{type(exc).__name__}: {str(exc)[:120]}")
            except Exception:         # noqa: BLE001 - trace 面失败也不抛
                pass

    def _save_session(self, session_id: str, history: list, round_no: int,
                      display: list | None = None) -> None:
        clock = self.state.get_data("clock", "now", {}) or {}
        self.sessions.save(
            session_id,
            state_snapshot=self.state.snapshot(),
            history=history,
            display=display or [],
            switches=self.bus.export_switches(),
            meta={
                "round": round_no,
                "pc_name": self._pc_core().get("name", "?"),
                "time_desc": ui_time_line(clock),   # 与 state_summary 同 helper 同轮数据（p74 L157 锁死相等）
                # 显示模式随存档
                "mode": self.state.get_data("world_foundation", "display_mode", "classic"),
            })

    def state_summary(self, round_no: int) -> dict:
        _pc = self._pc_entity() or {}
        clock = self.state.get_data("clock", "now", {}) or {}
        # ---- 步6（等价轨项8 数据面）：向后兼容超集字段，原六字段零改动 ----
        # npcs：关系栏数据面（骨架清单第三节）。relation 结构占位——关系值沉淀
        # 逻辑挂 D-c/batch-Obs 的 contact_log（本次只留字段，语义后做）。
        npcs = []
        for e in self.state.list_entities():
            if e["type"] != "npc":
                continue
            core = e["data"].get("core", {})
            npcs.append({
                "name": core.get("name", "?"),
                "brief": core.get("brief", ""),
                "tags": [t.get("tag", "") for t in self.state.get_tags(e["id"])],
                "relation": "",
            })
        return {
            "round": round_no,
            # 物品栏 entity_id：存档只存 ID，UI 只读面在这里投影成名字
            # （五面同源：round_end / session/new / 前端 inv-panel 都读 pc.possessions）。
            "pc": self._pc_display_core(_pc),
            "skills": _pc.get("data", {}).get("rule", {}).get("skills", {}),
            "time": ui_time_line(clock),   # 三组合 UI 格式（前端零改动透传）
            "entity_count": len(self.state.list_entities(only_world=True)),
            "module_health": self.bus.get_health_report(),
            # 超集新增：attributes（角色卡上半属性九宫格数据源）
            "attributes": _pc.get("data", {}).get("rule", {}).get("attributes", {}),
            "npcs": npcs,
        }

    # ======================================================
    # 骰子交棒 · 恢复
    #   · check_pending —— 读档取 pending（刷新后前端可恢复模态；只读）
    #   · check_resolve_roll —— POST /api/check/resolve 的引擎半：校验 pending →
    #                            服务端掷骰 → pending 转 resolved → 落档；
    #                            同一 request_id 已 resolved → 幂等重放（不开新轮）
    #   · dice_resume_round —— 把骰点结果作为一条 user 消息注入，自动开下一轮
    # 协议全在注入的 provider（COC = coc/dice_offer.py）；本文件零 coc import。
    # ======================================================
    def check_pending(self, session_id: str) -> dict | None:
        """读档取“正等你掷的那颗骰子”（无则 None）。"""
        if self._dice_offer is None:
            return None
        self._load_session(session_id)
        return self._dice_offer.pending(self.state)

    def check_resolve_target(self, session_id: str, request_id: str = "") -> str | None:
        """resolve 归属校验。

        请求的 session 必须存在（不存在由 `_load_session` 抛 SessionError，main.py
        转 400）；request_id 必须命中该会话当前 pending 或最近一次 resolved 的
        request_id。命中返回 "pending"/"resolved"，不命中返回 None（main.py 转 409）。
        本方法只读档 + 读 dice_check 两个键：不掷骰、不写档、不触 LLM/结算。
        """
        if self._dice_offer is None:
            return None
        self._load_session(session_id)      # 不存在 → SessionError（main.py 400）
        _rid = str(request_id or "")
        if not _rid:
            return None
        _pend = self._dice_offer.pending(self.state)
        if _pend is not None and _rid == str(_pend.get("request_id") or ""):
            return "pending"
        _done = self._dice_offer.resolved(self.state)
        if _done is not None and _rid == str(_done.get("request_id") or ""):
            return "resolved"
        return None

    def check_resolve_roll(self, session_id: str, request_id: str = "") -> dict:
        """校验并执行一次掷骰（同步、无 LLM）。返回 {"replayed": bool, "record": dict}。

        校验失败抛 provider 的 `DiceCheckError`（main.py 转 HTTP 409/404）；
        幂等语义：同一 request_id 已经 resolved → 原样回放该记录，**不开新轮**
        （防前端双击/重连导致重复掷骰与重复叙事）。
        """
        if self._dice_offer is None:
            raise EngineError("骰子交棒机制未装配（assembly.dice_offer=None）")
        _err = getattr(self._dice_offer, "DiceCheckError", EngineError)
        sess = self._load_session(session_id)
        _pend = self._dice_offer.pending(self.state)
        if _pend is None:
            _done = self._dice_offer.resolved(self.state)
            if _done is not None and str(request_id or "") == str(_done.get("request_id") or ""):
                return {"replayed": True, "record": _done}
            raise _err("no_pending", "现在没有等你掷的骰子。")
        _rec = self._dice_offer.resolve(self.state, self.rules, str(request_id or ""))
        # 读档回放面：把骰点结果补进上一轮的 dice 工具卡（display.tools）
        # ——交棒轮存档时 result 还是 awaiting_player_roll，这里补成实际点数。
        # 只补最后一条 display（交棒轮必是最后一条）；结构异常则跳过（只读防御）。
        _disp = sess.get("display") or []
        if _disp and isinstance(_disp[-1], dict) and isinstance(_disp[-1].get("tools"), list):
            _disp[-1]["tools"].append({
                "name": "coc__offer_dice",
                "args": {k: _rec.get(k) for k in ("skill", "difficulty", "count", "reason")},
                "result": _rec,
            })
        self._save_session(session_id, history=sess.get("history") or [],
                           round_no=int((sess.get("meta") or {}).get("round", 0)),
                           display=_disp)
        return {"replayed": False, "record": _rec}

    async def dice_resume_round(self, session_id: str, record: dict) -> AsyncGenerator[dict, None]:
        """骰点结果注入 → 自动开下一轮（SSE 主体；前置 check_resolved 由调用方发）。

        属性门禁：骰点检定的登记不在这里做——process_round 步 1 会
        重新 `_load_session` 覆盖内存 state，此处写入会被读档冲掉；登记点放在
        读档之后（process_round 的 injected 分支，见步 1.05 注记）。
        """
        if self._dice_offer is None:
            raise EngineError("骰子交棒机制未装配（assembly.dice_offer=None）")
        _text = self._dice_offer.injected_text(record)
        print(f"[dice_offer] session={session_id} rid={record.get('request_id')} "
              f"注入下一轮：{_text[:80]!r}", flush=True)
        async for _ev in self.process_round(session_id, _text, injected=True):
            yield _ev

    async def _marker_params_round(self, session_id: str, round_no: int,
                                   player_input: str, narration: str):
        """标记交棒后的第二段独立请求。

        · system 只给协议（coc.dice_offer.PARAM_SYSTEM 逐字），temperature=0、
          max_tokens=120，同模型，不带工具、不复用第一段对话；
        · **兜底口径**：生产用带技能表的 user 面；任一项校验不过 → 重发 1 次
          （同协议 + 技能表 + 只输出 JSON 硬提醒）；两次都不过 → **放弃本次交棒**
          （不伪造参数、不掷骰，本轮纯叙事），trace 留痕。
        返回 (pending 记录 | None, LLM 调用次数)。
        """
        if self._dice_offer is None:
            return None, 0
        table = self._dice_offer.skill_table(self.rules, self._pc_entity())
        msgs = self._dice_offer.param_messages(player_input, narration, skills=table)
        calls = 0
        attempts: list[dict] = []
        for attempt in range(2):
            raw = ""
            calls += 1
            try:
                async for ev in self.llm.stream_chat(
                        msgs, None,
                        temperature=self._dice_offer.PARAM_TEMPERATURE,
                        max_tokens=self._dice_offer.PARAM_MAX_TOKENS,
                        allow_empty=True):
                    if ev["type"] == "delta":
                        raw += ev["text"]
                    elif ev["type"] == "stream_reset":
                        raw = ""
            except Exception as e:      # noqa: BLE001 - 参数协议失败不炸整轮
                self.bus.trace("engine", "dice_params_error",
                               f"第二段参数请求失败（{type(e).__name__}: {e}），"
                               f"attempt={attempt + 1}")
                raw = ""
            parsed = self._dice_offer.parse_params(raw, table)
            _info = parsed.get("info") or {}
            attempts.append({
                "attempt": attempt + 1, "ok": bool(parsed.get("ok")),
                "reason": parsed.get("reason", ""), "raw": str(raw)[:200],
                "json_strict": _info.get("json_strict"),
                "missing": _info.get("missing"), "skill_valid": _info.get("skill_valid"),
                "difficulty_ok": _info.get("difficulty_ok"),
                "count_ok": _info.get("count_ok"),
                "narrative_leak": _info.get("narrative_leak"),
            })
            if parsed.get("ok"):
                p = parsed["params"]
                rec = self._dice_offer.open_pending(
                    self.state, self.rules, p["skill"], p["difficulty"],
                    p["count"], p["reason"], source="marker")
                self.bus.trace("engine", "dice_params",
                               f"参数协议通过（attempt={attempt + 1}）："
                               f"{p['skill']}/{p['difficulty']}×{p['count']} "
                               f"rid={rec.get('request_id')} raw={str(raw)[:100]!r}")
                if rec.get("status") != "awaiting_player_roll":
                    self.bus.trace("engine", "warn",
                                   f"参数通过但落档失败：{rec}（round={round_no}）")
                    return None, calls
                return rec, calls
            msgs = self._dice_offer.retry_messages(msgs)
        self.bus.trace("engine", "warn",
                       f"参数协议两次都没过 → 本轮按纯叙事收尾（不伪造参数、不掷骰）"
                       f"（round={round_no} attempts={attempts}）")
        return None, calls

    async def _recheck_round(self, session_id: str, round_no: int,
                             player_input: str, draft: str):
        """第二轮语义回检。

        · 同模型、temperature=0、不带工具、**不复用第一段 messages**（独立请求：
          只给玩家行动 + 草稿全文 + 合法技能表）；
        · 只做判断，输出 JSON（ending / result_start_quote / cut_quote / skill /
          difficulty / count / resume_hint）；判据与解析单源在 `coc.dice_offer`
          （本文件零 coc import）；
        · 判断结果不可用（JSON 不合法 / ending 解析不出 / dice 但没有可用切点）
          → 重发一次；两次都不可用 → 返回最后一次判定（调用方按“未裁断”处理，
          并与旧标记兜底共用同一上屏安全网）。
        返回 (verdict | None, LLM 调用次数, 回检耗时秒)。
        """
        if self._dice_offer is None:
            return None, 0, 0.0
        table = self._dice_offer.skill_table(self.rules, self._pc_entity())
        msgs = self._dice_offer.recheck_messages(player_input, draft, skills=table)
        tries = max(1, int(getattr(self._dice_offer, "RECHECK_TRIES", 2)))
        calls = 0
        t0 = time.monotonic()
        verdict = None
        best = None      # 最近一次“可用”的判定（重发产物坏掉时不丢前一次的结论）
        for attempt in range(tries):
            raw = ""
            calls += 1
            try:
                async for ev in self.llm.stream_chat(
                        msgs, None,
                        temperature=self._dice_offer.RECHECK_TEMPERATURE,
                        max_tokens=self._dice_offer.RECHECK_MAX_TOKENS,
                        allow_empty=True):
                    if ev["type"] == "delta":
                        raw += ev["text"]
                    elif ev["type"] == "stream_reset":
                        raw = ""
            except Exception as e:      # noqa: BLE001 - 回检失败不炸整轮
                self.bus.trace("engine", "dice_recheck_error",
                               f"回检请求失败（{type(e).__name__}: {e}），"
                               f"attempt={attempt + 1}（round={round_no}）")
                raw = ""
            verdict = self._dice_offer.parse_recheck(raw, draft, table)
            if verdict.get("ok"):
                best = verdict
            # “可用”定义（v2）：已经拿到可执行切点（结果段/交棒句）→ 不必重发；
            # 或者判定为 normal（不切）→ 没有可重发的东西；
            # 只有 JSON 坏 / ending 认不出 / dice 但切点没定位到 → 重发一次。
            if verdict.get("effective") or (
                    verdict.get("ok") and not verdict.get("dice")):
                return verdict, calls, time.monotonic() - t0
            if attempt + 1 < tries:
                msgs = self._dice_offer.recheck_retry_messages(msgs)
        return (best or verdict), calls, time.monotonic() - t0

    # ======================================================
    # KP 草稿后对账轮
    # ------------------------------------------------------
    # 严格提交的每一轮草稿写完后都 +1 次小调用：只取 tool_calls（不产出叙事/
    # SSE），白名单 4 个现有写工具、最多 3 条、no-op 合法；结果经 gateway 执行并
    # 追加 tool_log，随后 strict_commit.reconcile 按工具参数对账（程序不猜数字）。
    # 无开关、无双路径：对账轮就是严格提交的唯一对账入口。
    # 引擎侧零 coc import：提示/白名单/调用校验经 strict_commit provider 薄桥。
    # ======================================================
    async def _kp_reconcile_draft(self, draft, tool_log, *, round_no=None) -> list[dict]:
        """对账轮：返回已执行的白名单工具调用；异常/超时返回 []（按无工具处理）。

        每一轮严格提交都执行，不读任何开关；失败只 trace，不猜、不回退到正文推断。
        传入的本轮 tool_log 同时用于两处：对账提示的回看材料 + sanitize 同参去重。
        """
        self._kp_reconcile_last = {}
        _sc = self._strict_commit
        if _sc is None or not hasattr(_sc, "kp_reconcile_messages"):
            return []
        _text = str(draft or "")
        if not _text.strip():
            return []
        _t0 = time.monotonic()
        try:
            _msgs = _sc.kp_reconcile_messages(
                self.state, _text, tool_log=tool_log, round_no=round_no)
            _tools = _sc.kp_reconcile_tools(self.gateway)
            # Phase4：时间工具退出 KP 主循环后也不再进入对账轮白名单（时间由
            # 后台 world.time 抽取提交，不经工具/对账直写）。
            _tools = [
                t for t in (_tools or [])
                if str(((t or {}).get("function") or {}).get("name") or "")
                not in _KP_RUNTIME_BLOCKED_TOOLS
            ]
            if not _msgs or not _tools:
                return []
            self._kp_reconcile_last = {"called": True, "llm_called": True,
                                       "raw_tool_calls": 0, "tool_calls": 0,
                                       "dropped": [], "dropped_count": 0,
                                       "elapsed_ms": 0.0, "failed": False}

            async def _collect_calls():
                # 只消费流事件，不转发/不拼叙事；产物只取 collected_tool_calls。
                async for _ev in self.llm.stream_chat(
                        _msgs, _tools,
                        max_tokens=_KP_RECONCILE_MAX_TOKENS,
                        temperature=_KP_RECONCILE_TEMPERATURE,
                        allow_empty=True):
                    pass
                return list(getattr(self.llm, "collected_tool_calls", []) or [])

            _raw_calls = await asyncio.wait_for(
                _collect_calls(), timeout=_KP_RECONCILE_TIMEOUT)
            _raw_n = len(_raw_calls)
            # 调用校验三件事：
            # ① 叙事依据：写工具必须带 reason，且 reason 是**本轮草稿**的规范化子串
            #    （去空白/标点；不做语义判断）。缺 reason / 匹配不上 → 丢弃，trace
            #    `state_without_narrative`，状态不变（用户不变量：没叙事有状态不允许）。
            # ② 同参去重：本轮主轮已执行过的同效果调用不再重复执行（防 HP/时间双扣；
            #    去重键只认状态效果参数，reason/cause 不参与）。
            # ③ 白名单/参数校验（既有）。
            _dropped: list[dict] = []
            _calls = _sc.kp_reconcile_sanitize(
                _raw_calls, tool_log=tool_log, draft_text=_text,
                trace=self.bus.trace, dropped=_dropped)
            _calls = [
                c for c in (_calls or [])
                if str(c.get("name") or "") not in _KP_RUNTIME_BLOCKED_TOOLS
            ]
            self._kp_reconcile_last["raw_tool_calls"] = _raw_n
            self._kp_reconcile_last["dropped"] = list(_dropped)
            self._kp_reconcile_last["dropped_count"] = len(_dropped)
        except Exception as e:      # 异常/超时：trace 后回退现状（不回退到猜数字）
            _ms = round((time.monotonic() - _t0) * 1000, 1)
            self._kp_reconcile_last.update({"failed": True, "elapsed_ms": _ms})
            self.bus.trace("kp_reconcile", "kp_reconcile_failed",
                           f"round={round_no} 对账调用失败/超时："
                           f"{type(e).__name__}: {e}"
                           f"（回退现状；draft={len(_text)}字 延迟={_ms}ms）")
            return []

        _applied: list[dict] = []
        for _tc in _calls:
            _name = str(_tc.get("name") or "")
            _args = self._safe_json(_tc.get("arguments"))
            if not _name:
                continue
            try:
                with state_access.writer_scope(self.gateway.writer_of(_name)):
                    _res = await self.gateway.execute(_name, _tc.get("arguments"))
            except Exception as e:  # 防御：gateway.execute 正常不抛
                self.bus.trace("kp_reconcile", "kp_reconcile_failed",
                               f"round={round_no} 对账工具执行异常：{_name} "
                               f"{type(e).__name__}: {e}")
                continue
            tool_log.append({"name": _name, "args": _args, "result": _res})
            _applied.append({"name": _name, "args": _args, "result": _res})
        _ms = round((time.monotonic() - _t0) * 1000, 1)
        self._kp_reconcile_last.update({"tool_calls": len(_applied),
                                        "elapsed_ms": _ms, "failed": False})
        _names = ",".join(str(x.get("name") or "") for x in _applied)
        self.bus.trace("kp_reconcile", "kp_reconcile",
                       f"round={round_no} 工具调用={len(_applied)}"
                       f"{' [' + _names + ']' if _names else '（no-op）'}"
                       f" 原始={int(self._kp_reconcile_last.get('raw_tool_calls') or 0)}"
                       f" 叙事依据缺={len(_dropped)}"
                       f" 延迟={_ms}ms 草稿={len(_text)}字")
        return _applied

    # ======================================================
    # Phase5b：每轮唯一 ProposalScope（entity/location/time 共用）
    # ------------------------------------------------------
    # 生命周期：轮内按需创建一次（time 抽取最早触发；否则 pre_persist 前建）；
    # 在 pre_persist 2.0 之后 / 2.1 之前一次性 commit；2.1+ 钩子读已提交 state；
    # location 候选/轨迹在提交点前抽取，原位置的 2.16/2.17 钩子按身份跳过，
    # 不重复提取/提交。旧 _entity_scan_scope/_location_scope 只作外部测试兼容注入口。
    # ======================================================
    def _resolve_round_scope(self, *, session_id: str = "", round_no: int = 0,
                             create: bool = True):
        """取本轮唯一 scope（必要时创建）。

        取值序：`_round_scope` → 兼容旧测试直注的 `_entity_scan_scope` /
        `_location_scope` → 开态 two-phase 的网关工具 scope → 新建。
        同一 round_no 的已提交 scope 仍返回原对象（幂等；不再新建/再提交）。
        """
        r = int(round_no or 0)
        scope = getattr(self, "_round_scope", None)
        if scope is not None and int(getattr(scope, "round_no", 0) or 0) != r:
            scope = None
        if scope is None:
            for _name in ("_entity_scan_scope", "_location_scope"):
                _cand = getattr(self, _name, None)
                if (_cand is not None
                        and int(getattr(_cand, "round_no", 0) or 0) == r):
                    scope = _cand
                    break
        if scope is None and tool_proposal.two_phase_enabled():
            gateway = getattr(self, "gateway", None)
            _getter = getattr(gateway, "current_proposal_scope", None)
            if callable(_getter):
                try:
                    _gs = _getter()
                except Exception:      # noqa: BLE001 - 取不到按无 scope
                    _gs = None
                if (_gs is not None
                        and int(getattr(_gs, "round_no", 0) or 0) == r):
                    scope = _gs
        if scope is None and create:
            scope = tool_proposal.ProposalScope(
                session_id=str(session_id or ""),
                round_no=r, state=getattr(self, "state", None),
                rules=getattr(self, "rules", None))
        if scope is not None:
            self._round_scope = scope
        return scope

    def _project_scope_for_hooks(self, *, session_id: str, round_no: int):
        """给 pre_persist/提交阶段的本轮唯一 scope（entity/location/time 共用）。"""
        return self._resolve_round_scope(
            session_id=session_id, round_no=round_no, create=True)

    async def _extract_time_proposal(self, *, session_id: str, round_no: int,
                                     round_text: str):
        """KP 输出后抽取 world.time（只登记提案，提交前零写）。

        异常/缺模块/禁用一律不阻断本轮（有序度）。scope 复用本轮
        ProposalScope / 最小 location scope（同一 commit_round 提交）。
        """
        mod = self.get_module("time_flow")
        if mod is None or not callable(getattr(mod, "extract_time_event", None)):
            return None
        try:
            if not self.bus.is_enabled("time_flow"):
                return None
        except Exception:      # noqa: BLE001 - 开关读取异常按禁用
            return None
        # 先建/复用本轮最小 scope：即使本轮 KP 输出为空/抽取失败，随后
        # on_round_end 的 brief_streak/强制推进也走提案通道，不在提交前直写。
        scope = self._project_scope_for_hooks(
            session_id=session_id, round_no=round_no)
        if not str(round_text or "").strip():
            return None
        try:
            report = await mod.extract_time_event(
                state=self.state, round_no=round_no, kp_text=round_text,
                llm=self.llm, bus=self.bus, scope=scope,
                session_id=session_id)
        except Exception as e:      # noqa: BLE001 - 后台抽取异常不阻断本轮
            self.bus.trace("engine", "time_schema_error",
                           f"round={round_no} world.time 抽取异常"
                           f"（{type(e).__name__}: {e}），本轮跳过")
            return None
        self._last_time_schema_report = report
        return report

    async def _extract_phase6_main_proposals(self, *, session_id: str,
                                             round_no: int,
                                             round_text: str):
        """KP 输出后抽取 HP/NPC/线索/内容（只登记提案，提交前零写）。

        统一复用本轮唯一 ProposalScope；四个域各自经 engine.extract_route
        的 Source=kp_output / authority=fact_proposal 抽取，再由各域 Router
        登记；业务写面只在 commit_round 提交阶段调用。异常/禁用不阻断本轮。
        """
        reports = []
        text = str(round_text or "")
        if not text.strip():
            self._last_phase6_reports = reports
            return reports
        scope = self._project_scope_for_hooks(
            session_id=session_id, round_no=round_no)
        # (域, 取函数方式)：HP 无模块实例；其余通过模块实例/功能开关。
        targets = []
        try:
            from coc import trunk_tools as _trunk_tools
            targets.append(("hp", getattr(_trunk_tools, "extract_hp_event", None)))
        except Exception as e:      # noqa: BLE001 - 缺域不阻断其余域
            self.bus.trace("engine", "phase6_extract_import_error",
                           f"round={round_no} hp: {type(e).__name__}: {e}")
        for mod_name, func_name in (
                ("npc_behavior", "extract_npc_event"),
                ("clue_chain", "extract_clue_event"),
                ("structured_extraction", "extract_content_event")):
            try:
                mod = self.get_module(mod_name)
                if mod is None or not self.bus.is_enabled(mod_name):
                    continue
                targets.append((mod_name, getattr(mod, func_name, None)))
            except Exception as e:      # noqa: BLE001
                self.bus.trace("engine", "phase6_extract_import_error",
                               f"round={round_no} {mod_name}: "
                               f"{type(e).__name__}: {e}")
        for domain, fn in targets:
            if not callable(fn):
                continue
            try:
                rep = await fn(
                    state=self.state, round_no=round_no, kp_text=text,
                    llm=self.llm, bus=self.bus, scope=scope,
                    session_id=session_id)
            except Exception as e:      # noqa: BLE001 - 后台抽取不阻断本轮
                self.bus.trace("engine", "phase6_schema_error",
                               f"round={round_no} {domain} 抽取异常"
                               f"（{type(e).__name__}: {e}），本轮跳过")
                continue
            if isinstance(rep, dict):
                rep = dict(rep)
                rep.setdefault("domain", domain)
                reports.append(rep)
        self._last_phase6_reports = reports
        return reports

    async def _extract_phase7_main_proposals(self, *, session_id: str,
                                             round_no: int,
                                             round_text: str,
                                             player_input: str = ""):
        """KP 输出后抽取 Phase7 六域 + 玩家控制提案（提交前零写）。

        六个事实域经 engine.extract_route 的 Source=kp_output / authority=
        fact_proposal 抽取，由各域 Router 登记进本轮唯一 ProposalScope；
        set_slice_mode 是玩家明示控制（Source=user_input / authority=proposal），
        零 LLM 从玩家输入取字面模式词，不产世界事实。异常/禁用不阻断本轮。
        """
        reports = []
        text = str(round_text or "")
        if not text.strip():
            self._last_phase7_reports = reports
            return reports
        scope = self._project_scope_for_hooks(
            session_id=session_id, round_no=round_no)
        targets = (
            ("time_flow", "coc.time_flow", "extract_time_context_event"),
            ("structured_extraction", "coc.structured_extraction",
             "extract_note_temp_event"),
            ("structured_extraction", "coc.structured_extraction",
             "extract_ammo_event"),
            ("undercurrent", "coc.undercurrent", "extract_undercurrent_event"),
            ("major_event", "coc.major_event", "extract_major_event"),
            ("social_rapport", "coc.social_rapport", "extract_bond_event"),
        )
        for mod_name, import_name, func_name in targets:
            try:
                if not self.bus.is_enabled(mod_name):
                    continue
            except Exception:      # noqa: BLE001 - 开关读取异常按禁用
                continue
            try:
                mod = importlib.import_module(import_name)
                fn = getattr(mod, func_name, None)
            except Exception as e:      # noqa: BLE001 - 缺域不阻断其余域
                self.bus.trace("engine", "phase7_extract_import_error",
                               f"round={round_no} {mod_name}: "
                               f"{type(e).__name__}: {e}")
                continue
            if not callable(fn):
                continue
            try:
                rep = await fn(
                    state=self.state, round_no=round_no, kp_text=text,
                    llm=self.llm, bus=self.bus, scope=scope,
                    session_id=session_id)
            except Exception as e:      # noqa: BLE001 - 后台抽取不阻断本轮
                self.bus.trace("engine", "phase7_schema_error",
                               f"round={round_no} {mod_name}/{func_name} 抽取异常"
                               f"（{type(e).__name__}: {e}），本轮跳过")
                continue
            if isinstance(rep, dict):
                rep = dict(rep)
                rep.setdefault("domain", mod_name)
                reports.append(rep)
        # 玩家明示的切片模式切换（控制提案，不是世界事实；零 LLM）。
        if str(player_input or "").strip():
            try:
                if self.bus.is_enabled("world_foundation_slice"):
                    mod = importlib.import_module(
                        "coc.world_foundation_slice")
                    fn = getattr(mod, "extract_slice_mode_event", None)
                    if callable(fn):
                        rep = fn(
                            state=self.state, round_no=round_no,
                            player_input=player_input, llm=self.llm,
                            bus=self.bus, scope=scope,
                            session_id=session_id)
                        if isinstance(rep, dict):
                            rep = dict(rep)
                            rep.setdefault("domain", "world_foundation_slice")
                            reports.append(rep)
            except Exception as e:      # noqa: BLE001 - 后台抽取不阻断本轮
                self.bus.trace("engine", "phase7_schema_error",
                               f"round={round_no} world_foundation_slice 抽取异常"
                               f"（{type(e).__name__}: {e}），本轮跳过")
        self._last_phase7_reports = reports
        return reports

    # ======================================================
    # Phase5b：pre_persist 单提交边界（2.0 后 / 2.1 前一次 commit）
    # ======================================================
    def _ordered_stage_hooks(self, phase: str):
        """按 (order, 注册序) 返回 [(order, hook)]（与 _run_stage_hooks 同源）。"""
        if _stage_registry_enabled():
            try:
                return [(float(st.order), st.fn)
                        for st in self._stage_registry.for_phase(phase)]
            except Exception:      # noqa: BLE001 - 回退旧列表
                pass
        raw = getattr(self, "_stage_hooks", {}).get(phase, []) or []
        items = sorted(enumerate(raw),
                       key=lambda x: (x[1].get("order", 0.0), x[0]))
        return [(float(ent.get("order", 0.0)), ent.get("hook"))
                for _seq, ent in items]

    async def _pre_persist_with_entity_commit(self, ctx, session_id: str,
                                              round_no: int):
        """pre_persist：2.0 后 / 2.1 前把本轮唯一 scope 提交一次。

        · 2.0（entity_scan）及之前钩子照常执行，只产提案；
        · 到达 2.1 边界前，先按原顺序前移执行 location 抽取钩子
          （scene_graph 候选 / location_verifier 轨迹），只登记提案；
        · 统一 commit 一次（entity/location/time 同一 scope）；
        · 2.1+ 钩子读已提交 state；前移过的 location 钩子按身份跳过。
        """
        r = int(round_no or 0)
        entries = list(self._ordered_stage_hooks("pre_persist"))
        pre_run = [(o, h) for (o, h) in entries
                   if str(getattr(h, "__name__", "") or "")
                   in _PRE_COMMIT_LOCATION_HOOK_NAMES]
        skip_ids = {id(h) for _o, h in pre_run}
        committed = False

        async def _run_one(_hook):
            try:
                if inspect.isasyncgenfunction(_hook):
                    async for _ev in _hook(ctx):
                        yield _ev
                else:
                    await _hook(ctx)
            except Exception as _e:
                self.bus.trace(
                    "engine", "hook_error",
                    f"pre_persist 钩子 {getattr(_hook, '__name__', _hook)} 异常："
                    f"{type(_e).__name__}: {_e}（跳过，主流程继续）")

        async def _pre_run_and_commit():
            for _o, _h in pre_run:
                async for _ev in _run_one(_h):
                    yield _ev
            try:
                ctx.location_precommitted_round = r
            except Exception:      # noqa: BLE001 - 旧 ctx 无该槽位不阻断
                pass
            await self._commit_round_scope_once(
                ctx, session_id=session_id, round_no=r)

        for _order, _hook in entries:
            if not committed and _order >= _PRE_COMMIT_BOUNDARY_ORDER:
                async for _ev in _pre_run_and_commit():
                    yield _ev
                committed = True
            if id(_hook) in skip_ids:
                continue
            async for _ev in _run_one(_hook):
                yield _ev
        if not committed:
            async for _ev in _pre_run_and_commit():
                yield _ev

    @staticmethod
    def _entity_scan_commit_result(report):
        """从 RoundCommitReport 取 apply_entity_scan 的 applied report 与摘要。"""
        info = {
            "committed": len(getattr(report, "committed", ()) or ()),
            "rejected": len(getattr(report, "rejected", ()) or ()),
            "rolled_back": bool(getattr(report, "rolled_back", False)),
            "error": str(getattr(report, "error", "") or ""),
        }
        for receipt in (getattr(report, "committed", ()) or ()):
            for row in (getattr(receipt, "writes", ()) or ()):
                if str((row or {}).get("op") or "") != "apply_entity_scan":
                    continue
                result = (row or {}).get("result")
                if isinstance(result, dict):
                    return result, info
        return None, info

    async def _commit_round_scope_once(self, ctx, *, session_id: str,
                                       round_no: int):
        """一次性提交本轮唯一 scope（entity/location/time 同一账本）。

        只有 scope 仍 open 且存在提案才 commit；已提交/已回滚 scope 直接返回
        （幂等，不再产生第二次写入）。提交失败按 commit_round 语义整批回滚；
        成功后回填 entity/location/time 三份观测报告。返回 RoundCommitReport。
        """
        r = int(round_no or 0)
        scope = self._resolve_round_scope(
            session_id=session_id, round_no=r, create=False)
        if scope is None or str(getattr(scope, "status", "") or "") != "open":
            return None
        if not (getattr(scope, "proposals", None) or []):
            # 无提案（如实体扫描失败/跳过）：不提交，但把失败报告在提交点后
            # 落盘（与旧 entity 提交后落报告同义；提案期零写入）。
            pending = getattr(scope, "_entity_scan_pending_report", None)
            if isinstance(pending, dict):
                await self._finalize_entity_scan_commit(
                    ctx, scope, None, session_id=session_id, round_no=r)
            return None
        # 旧序语义：entity（2.0 产出）先落；其余提案保持原登记序（time → location）。
        if isinstance(getattr(scope, "proposals", None), list):
            _ent = [p for p in scope.proposals
                    if str(getattr(p, "event_type", "") or "") == "world.entity"]
            if _ent and len(_ent) < len(scope.proposals):
                _ent_ids = {id(p) for p in _ent}
                scope.proposals = _ent + [p for p in scope.proposals
                                          if id(p) not in _ent_ids]
        _text = str(getattr(ctx, "round_text", "") or "")
        _gw = getattr(self, "gateway", None)
        _tp_on = tool_proposal.two_phase_enabled()
        _getter = getattr(_gw, "current_proposal_scope", None)
        _gw_same = bool(callable(_getter) and _getter() is scope)
        try:
            if _tp_on and _gw is not None and _gw_same:
                report = _gw.commit_proposals(
                    state=self.state, final_text=_text, decision=True)
            else:
                report = tool_proposal.commit_round(
                    scope, _text, state=self.state)
        except Exception as exc:      # noqa: BLE001 - 提交异常不阻断本轮
            self.bus.trace(
                "engine", "round_scope_commit_error",
                f"round={r} 本轮作用域提交异常"
                f"（{type(exc).__name__}: {exc}），本轮跳过")
            try:
                tool_proposal.rollback_scope(scope, restore=False)
            except Exception:      # noqa: BLE001
                pass
            try:
                scope._entity_scan_pending_report = None
            except Exception:      # noqa: BLE001
                pass
            return None
        self._last_round_commit_report = report
        self._last_location_commit_report = report
        self._last_entity_scan_commit_report = report
        if report is not None and bool(getattr(report, "rolled_back", False)):
            self.bus.trace(
                "engine", "round_scope_commit_rolled_back",
                f"round={r} 本轮作用域提交失败已回滚 "
                f"error={getattr(report, 'error', '') or '-'}")
            try:
                tool_proposal.rollback_scope(scope, restore=False)
            except Exception:      # noqa: BLE001
                pass
            try:
                scope._entity_scan_pending_report = None
            except Exception:      # noqa: BLE001
                pass
            return report
        if _tp_on:
            self.bus.trace(
                "engine", "tool_two_phase_commit",
                f"round={r} committed={len(getattr(report, 'committed', ()) or ())} "
                f"rejected={len(getattr(report, 'rejected', ()) or ())} "
                f"rolled_back={bool(getattr(report, 'rolled_back', False))} "
                f"error={getattr(report, 'error', '') or '-'}")
        self.bus.trace(
            "engine", "round_scope_commit",
            f"round={r} committed={len(getattr(report, 'committed', ()) or ())} "
            f"rejected={len(getattr(report, 'rejected', ()) or ())} "
            f"rolled_back={bool(getattr(report, 'rolled_back', False))} "
            f"error={getattr(report, 'error', '') or '-'}")
        await self._finalize_entity_scan_commit(
            ctx, scope, report, session_id=session_id, round_no=r)
        self._finalize_location_commit_report(report, r)
        self._finalize_time_commit_report(report, r)
        return report

    async def _finalize_entity_scan_commit(self, ctx, scope, report, *,
                                           session_id: str,
                                           round_no: int) -> None:
        """提交后回填 entity_scan 报告（延迟效果重放 / 失败报告落盘）。

        只写观测面，不改本轮已提交的实体/别名/槽位/日志/状态。
        """
        r = int(round_no or 0)
        pending = getattr(scope, "_entity_scan_pending_report", None)
        if report is None:
            applied, info = None, {
                "committed": 0, "rejected": 0,
                "rolled_back": False, "error": ""}
        else:
            applied, info = self._entity_scan_commit_result(report)
        has_entity_prop = any(
            str(getattr(p, "event_type", "") or "") == "world.entity"
            for p in (getattr(scope, "proposals", ()) or ()))
        if applied is None and has_entity_prop and isinstance(pending, dict):
            applied = pending
        if applied is not None:
            replay = None
            gateway = getattr(ctx, "gateway", None)
            if gateway is not None and hasattr(gateway, "replay_deferred"):
                try:
                    if hasattr(gateway, "bind_round"):
                        gateway.bind_round(round_no=r)
                    replay = await gateway.replay_deferred(
                        session_id=session_id, round_no=r)
                except Exception as exc:      # noqa: BLE001
                    replay = {
                        "attempted": 0, "succeeded": 0, "failed": 0,
                        "expired": 0, "results": [], "expired_results": [],
                        "error": f"{type(exc).__name__}: {exc}"}
            try:
                from coc import entity_scan as _entity_scan_mod
                final = _entity_scan_mod.finalize_commit(
                    self.state, r, applied, replay=replay,
                    bus=self.bus, emit_scan_trace=True,
                    commit_info=info)
                self._last_entity_scan_report = final
                try:
                    ctx.entity_scan_report = final
                except Exception:      # noqa: BLE001
                    pass
            except Exception as exc:      # noqa: BLE001
                self.bus.trace(
                    "engine", "warn",
                    f"round={r} entity_scan 报告回填失败"
                    f"（{type(exc).__name__}: {exc}）")
        elif isinstance(pending, dict):
            try:
                from coc import entity_scan as _entity_scan_mod
                final = _entity_scan_mod.finalize_commit(
                    self.state, r, None, pending_report=pending,
                    emit_scan_trace=False)
                self._last_entity_scan_report = final
                try:
                    ctx.entity_scan_report = final
                except Exception:      # noqa: BLE001
                    pass
            except Exception as exc:      # noqa: BLE001
                self.bus.trace(
                    "engine", "warn",
                    f"round={r} entity_scan 失败报告落盘异常"
                    f"（{type(exc).__name__}: {exc}）")
        try:
            scope._entity_scan_pending_report = None
        except Exception:      # noqa: BLE001
            pass

    def _finalize_time_commit_report(self, report, round_no: int) -> None:
        """提交后回填 world.time writer 结果 / trace（只写观测面，不写状态）。"""
        if report is None:
            return
        try:
            mod = self.get_module("time_flow")
        except Exception:      # noqa: BLE001
            mod = None
        schema_report = getattr(self, "_last_time_schema_report", None)
        if isinstance(schema_report, dict):
            schema_report["commit"] = {
                "committed": len(getattr(report, "committed", ()) or ()),
                "rejected": len(getattr(report, "rejected", ()) or ()),
                "rolled_back": bool(getattr(report, "rolled_back", False)),
                "error": str(getattr(report, "error", "") or ""),
            }
        for receipt in (getattr(report, "committed", ()) or ()):
            for row in (getattr(receipt, "writes", ()) or ()):
                if str((row or {}).get("op") or "") != "apply_time_action":
                    continue
                result = row.get("result") or {}
                trace_calls = row.get("trace") or []
                final = None
                if mod is not None and callable(
                        getattr(mod, "finalize_commit", None)):
                    try:
                        final = mod.finalize_commit(
                            int(round_no or 0), result,
                            trace_calls=trace_calls, bus=self.bus)
                    except Exception:      # noqa: BLE001 - 观测面零阻断
                        final = None
                if not isinstance(final, dict):
                    final = {"round": int(round_no or 0),
                             "write": dict(result)}
                self._last_time_commit_report = final

    def _finalize_location_commit_report(self, report, round_no: int) -> None:
        """提交后把 location writer 结果回填 verifier 报告 / 注入 / trace。

        只读回执 + 写 location_verifier 自有报告/注入状态，不写地点业务状态。
        """
        if report is None:
            return
        try:
            from coc import location_verifier as _lv
        except Exception:      # noqa: BLE001 - 业务模块不可用不影响主流程
            return
        for receipt in (getattr(report, "committed", ()) or ()):
            for row in (getattr(receipt, "writes", ()) or ()):
                if str((row or {}).get("op") or "") \
                        != "apply_location_trajectory":
                    continue
                try:
                    _lv.finalize_committed_write(
                        self.state, int(round_no or 0),
                        row.get("result") or {},
                        trace_calls=row.get("trace") or [],
                        bus=self.bus, save=True)
                except Exception:      # noqa: BLE001 - 观测面零阻断
                    pass

    def _scope_refs(self):
        """取本轮唯一 scope 及其旧兼容注入口（不创建新 scope）。"""
        scope = getattr(self, "_round_scope", None)
        if scope is None:
            for _name in ("_entity_scan_scope", "_location_scope"):
                _cand = getattr(self, _name, None)
                if _cand is not None:
                    scope = _cand
                    break
        return scope

    def _finish_location_scope(self) -> None:
        """存档成功后确认本轮唯一 scope 退场（未提交的按丢弃清理）。"""
        scope = self._scope_refs()
        if scope is not None:
            if getattr(scope, "status", "") == "open":
                tool_proposal.rollback_scope(scope, restore=False)
            self._round_scope = None
        for _name in ("_location_scope", "_entity_scan_scope"):
            if getattr(self, _name, None) is not None:
                setattr(self, _name, None)
        self._entity_scan_commit_attempted = False

    def _rollback_location_scope(self) -> None:
        """失败/取消兜底：恢复本轮唯一 scope 提交前快照并清空引用。"""
        scope = self._scope_refs()
        if scope is not None:
            try:
                tool_proposal.rollback_scope(scope, restore=True)
            except Exception:      # noqa: BLE001 - 兜底面不抛出
                pass
            self._round_scope = None
        for _name in ("_location_scope", "_entity_scan_scope"):
            if getattr(self, _name, None) is not None:
                setattr(self, _name, None)
        self._entity_scan_commit_attempted = False

    async def _run_commit_stage(self, *, session_id, player_input, round_no,
                                is_ooc, is_start, fact_conflict, pc_name,
                                messages, llm_calls, tool_log, round_text, out):
        """S4/S5 共用提交阶段：候选/事实写入 → deferred 结算 → outbox。

        普通轮与 strict draft 骰点续轮必须走同一入口，避免冲突轮漏写或另开
        一条写链。调用方只在允许 commit 时调用；hook 的内部策略保持不变。
        """
        _scope_fn = getattr(self, "_project_scope_for_hooks", None)
        _proposal_scope = (_scope_fn(session_id=session_id, round_no=round_no)
                           if callable(_scope_fn) else None)
        # Phase5b：本轮唯一 scope（entity/location/time 共用同一 ProposalScope）；
        # 不再在此另建 entity_scan 专用 scope/提交点。
        try:
            if _proposal_scope is not None:
                self._round_scope = _proposal_scope
            self._entity_scan_commit_attempted = False
            self._last_entity_scan_report = None
        except Exception:      # noqa: BLE001 - scope 构造异常不阻断提交阶段
            pass
        _ctx = HookContext(
            state=self.state, rules=self.rules, gateway=self.gateway,
            llm=self.llm, bus=self.bus,
            services={"reviewer": self.reviewer, "fact_checker": self.fact_checker,
                      "retcon": self.retcon, "screenwriter": self.screenwriter},
            fact_sheet_builder=self._fact_sheet_builder,
            session_id=session_id, saves_dir=self.sessions.saves_dir,
            player_input=player_input, round_no=round_no,
            is_ooc=is_ooc, is_start=is_start,
            round_text=round_text, messages=messages, llm_calls=llm_calls,
            proposal_scope=_proposal_scope,
            entity_scan_scope=None,
            entity_scan_report=None,
            change_applied=[], change_proposals=[], assert_proposals=[],
            fact_commit_report={}, claim_assert_proposals=[],
            claim_to_entry_report={}, relation_proposals=[],
            fact_compare_report={}, relation_commit_report={},
            messages_text=self.messages_text)
        _pre_persist_runner = getattr(
            self, "_pre_persist_with_entity_commit", None)
        if callable(_pre_persist_runner):
            async for _ev in _pre_persist_runner(
                    _ctx, session_id, round_no):
                yield _ev
        else:
            async for _ev in self._run_stage_hooks("pre_persist", _ctx):
                yield _ev
        out["round_text"] = _ctx.round_text
        out["llm_calls"] = (_ctx.llm_calls
                            if _ctx.llm_calls is not None else llm_calls)
        out["pc_name"] = pc_name

        # S5 不再依赖 entity_scan 是否成功/是否有文本；扫描内兼容调用已执行时，
        # 这里 attempted=0，不会重复重放。空候选正文不得补写状态，直接过期。
        if str(out.get("round_text") or "").strip():
            _replay = await self.gateway.replay_deferred(
                session_id=session_id, round_no=round_no)
        else:
            _closed = self.gateway.close_round(
                session_id=session_id, round_no=round_no)
            _replay = {"attempted": 0, "succeeded": 0, "failed": 0,
                       "expired": int(_closed.get("expired") or 0),
                       "results": [],
                       "expired_results": _closed.get("results") or [],
                       "error": ""}
        out["deferred_replay"] = _replay
        if (_replay.get("attempted") or _replay.get("expired")
                or _replay.get("error")):
            self.bus.trace(
                "engine", "stage_s5_deferred",
                f"round={round_no} attempted={_replay.get('attempted')} "
                f"succeeded={_replay.get('succeeded')} failed={_replay.get('failed')} "
                f"expired={_replay.get('expired')} error={_replay.get('error') or '-'}")
        # 工具重放也可能经事件写面入队；与旧顺序一样在轮末统一 drain。
        _drain_round_outbox(self.state, self.bus.trace)

    # ======================================================
    # 严格提交模式
    # ------------------------------------------------------
    # 协议全在 provider（COC = coc/strict_commit.py）；本文件只做三件编排：
    #   ① 生成期把 delta 压进 round_text 缓冲（工具循环内 `continue`，零 SSE）；
    #   ② 定稿后（所有改写/守卫都跑完）调 reconcile 对账 → 提交一次 / 暂存 + 弹骰；
    #   ③ 骰点结果注入轮（injected）读 draft 结算并提交——不调主 LLM 写新叙事。
    # 引擎侧零 coc import：只按 duck-type 调 provider。
    # ======================================================
    async def _strict_finalize(self, *, round_no, player_input, tool_log, out,
                               recon=None, raw_text=None):
        """严格提交定稿：按**提前对账结果**提交 / 暂存 + 弹骰。

        recon / raw_text 由轮末守卫之前的调用点传入：对账对象是原始草稿，
        本函数只拿守卫后的最终文本去提交或暂存。未传入时（防御/单测直调）
        退化为「对当前文本现算一次」，行为与旧版一致。

        out（可变 dict，进出协议）：
          in : {"round_text": 守卫后最终正文, "dice_rec": 本轮交棒记录|None,
                "tool_events": 生成期缓冲的工具卡事件}
          out: 提交 → round_text 不变（随后写 history/display/save）；
               冲突 → round_text 置空（正文不进 history/display，改存 draft），
                      dice_rec 置为该轮 pending（随后由既有收尾链发 check_request）。
        事件：工具卡先出；提交再发一条 delta（全文）；冲突不发正文。
        """
        _sc = self._strict_commit
        _text = str(out.get("round_text") or "")
        # 严格提交模式下正文是
        # 一次性 `delta commit` 上屏的（主路径的 replace 兜不住这一条），所以在
        # provider 入口先剥一次内部字符——回写 out，主路径不再重复剥（幂等）。
        # 开关 0（缺省）→ 不进本块，逐字节不变。
        if bool(getattr(config, "OUTPUT_INTERNAL_STRIP", False)):
            _os_text, _os_rep = _strip_internal(_text)
            if _os_rep.get("removed"):
                self.bus.trace("engine", "output_internal_strip",
                               f"round={round_no} 严格提交前剥离内部字符 "
                               f"{_os_rep['chars_before']}→"
                               f"{_os_rep['chars_after']} 字 "
                               f"{_os_rep['counts']}")
                _text = _os_text
                out["round_text"] = _text
        _raw = str(raw_text if raw_text is not None else _text)
        _rec = out.get("dice_rec")
        # 工具卡先出（生成期已缓冲）：提交轮 = 卡片 → 正文；冲突轮 = 卡片 → 收尾
        # （check_request 在 round_end 之后）。卡片不含正文，不影响「定稿后见正文」。
        for _te in (out.get("tool_events") or []):
            if isinstance(_te, dict):
                yield _te
        # 场外回应（// 开头）不推进剧情、不落状态 → 不做状态对账（守卫链口径一致）
        _ooc_reply = _is_ooc_reply(_raw)
        if isinstance(recon, dict):
            _recon = recon
        else:
            _checks = (self._attr_gate.checks_this_round(self.state, round_no)
                       if self._attr_gate is not None else None)
            _recon = _sc.reconcile(self.state, _raw, round_no=round_no,
                                   tool_log=tool_log, checks=_checks,
                                   pending=_rec, trace=self.bus.trace)
        if _ooc_reply:
            _recon = {**_recon, "commit": True, "ooc_reply": True,
                      "conflicts": [], "conflict_types": [], "kind": "",
                      "need_check": ""}
        # 守卫改写留痕（对账=原始草稿，上屏=最终文本；两者不同才记）
        _sc.note_guard_delta(self.state, round_no, _raw, _text,
                             _recon, trace=self.bus.trace)
        if _recon.get("commit"):
            _sc.note_commit(self.state, _recon, _text, raw_text=_raw,
                            trace=self.bus.trace)
            _final = _text.strip()
            if _final:
                # commit=True：SSE 出口据此走「整段提交」通道（不做 30 字通道保留，
                # 见 main._filter_sse_event）——客户端收到的是一条完整正文。
                yield {"type": "delta", "text": _final, "commit": True}
            return
        _new_rec = _sc.request_check(self.state, self.rules, _recon,
                                     pending=_rec, trace=self.bus.trace)
        if _new_rec is None or _new_rec.get("status") != "awaiting_player_roll":
            # 弹骰失败（无 PC/无骰机制/落档失败）：不扣留正文——提交并留痕（forced）。
            # 严格模式只承诺「能对账就对账」；无法弹骰时阻塞整轮代价更大。
            self.bus.trace("strict_commit", "warn",
                           f"冲突但无法弹骰，按提交处理（round={round_no} "
                           f"冲突={_recon.get('conflict_types')}）")
            _sc.note_commit(self.state, _recon, _text, forced=True, raw_text=_raw,
                            trace=self.bus.trace)
            _final = _text.strip()
            if _final:
                yield {"type": "delta", "text": _final, "commit": True}
            return
        # 守卫把最终文本整段改空（极端）：暂存原始草稿，避免「冲突在、正文丢」。
        _stash_text = _text if _text.strip() else _raw
        _sc.stash(self.state, round_no=round_no, player_input=player_input,
                  text=_stash_text, recon=_recon,
                  request_id=_new_rec.get("request_id", ""),
                  tool_log=tool_log, raw_text=_raw,
                  guard_delta=len(_text) - len(_raw), trace=self.bus.trace)
        out["round_text"] = ""
        out["dice_rec"] = _new_rec

    async def _strict_resume_round(self, session_id, sess, draft_rec, resolved):
        """骰点结果注入轮：程序结算 + 提交 draft（不调主 LLM 写新叙事）。

        · 轮次沿用 draft 的轮次（不 +1：这是同一轮的正文，只是等骰后才提交）；
        · history 只追加 assistant 正文（玩家输入在冲突轮已写）；display 更新冲突轮
          那条 kp 为空白的记录（骰子工具卡由 check_resolve_roll 已补上结果）；
        · 提交顺序：save → delta（全文）→ round_end → done（与普通轮事件序一致）。
        """
        _sc = self._strict_commit
        _round = int((draft_rec or {}).get("round") or 0) \
            or int((sess.get("meta") or {}).get("round", 0))
        self.state.set_round(_round)
        self.bus.round_no = _round
        self.gateway.begin_round(session_id=session_id, round_no=_round)
        yield {"type": "status",
               "text": self.messages_text["status_strict_committing"]}
        _settled = await _sc.settle(self.state, self.rules, resolved or {},
                                    draft_rec or {}, trace=self.bus.trace)
        _text = str(_settled.get("text") or "").strip()
        # 骰点结果注入轮提交的是暂存草稿，
        # 同样在落 history/display 前移除单独一行 `//`（与普通定稿同口径）。
        _text, _bare_sep_n = _strip_bare_ooc_separators(_text)
        _text = _text.strip()
        if _bare_sep_n:
            self.bus.trace("engine", "ooc_bare_separator_stripped",
                           f"round={_round} removed_lines={_bare_sep_n} "
                           f"（暂存草稿：单独 // 非合法 OOC，已从正文/history 移除）")
        # 骰点注入轮提交的草稿
        # 与普通定稿同口径——落 history/display 前剥离内部字符（开关缺省 0）。
        if bool(getattr(config, "OUTPUT_INTERNAL_STRIP", False)):
            _text, _strip_rep = _strip_internal(_text)
            if _strip_rep.get("removed"):
                self.bus.trace("engine", "output_internal_strip",
                               f"round={_round} 草稿提交前剥离内部字符 "
                               f"{_strip_rep['chars_before']}→"
                               f"{_strip_rep['chars_after']} 字 "
                               f"{_strip_rep['counts']}")
        _sc.drop_draft(self.state, reason="resumed", trace=self.bus.trace)
        history = list(sess.get("history") or [])
        display_log = list(sess.get("display") or [])
        # 冲突轮已延后 S4/S5；草稿骰点结算完成后，在同一提交点补做候选/事实
        # 写入和 deferred 结算，再进入 history/display/save。
        _resume_messages = self.assembler.assemble(
            history, str((draft_rec or {}).get("player_input") or ""))
        _resume_io = {"round_text": _text, "llm_calls": 0,
                      "pc_name": "", "deferred_replay": None}
        async for _ev in self._run_commit_stage(
                session_id=session_id,
                player_input=str((draft_rec or {}).get("player_input") or ""),
                round_no=_round, is_ooc=False, is_start=False,
                fact_conflict=False, pc_name="", messages=_resume_messages,
                llm_calls=0, tool_log=(draft_rec or {}).get("tool_log") or [],
                round_text=_text, out=_resume_io):
            yield _ev
        _text = str(_resume_io.get("round_text") or "").strip()
        # Phase5b：续轮的 entity/location/time 已在上方 _run_commit_stage 的
        # 2.0 后 / 2.1 前单提交点一次性提交，这里不再另开提交。
        # 轮末空输出判定（分工：程序只判空不判内容；有序度：只标记不炸）
        _out_status = _round_output_status(_text)
        # 错误内容不入 history：仅最终叙事非空且 status=ok 才写；不生成安全占位。
        if _round_writes_history(_text, _out_status):
            history.append({"role": "assistant", "content": _text})
        _filled = False
        if (display_log and isinstance(display_log[-1], dict)
                and int(display_log[-1].get("round") or -1) == _round):
            display_log[-1] = {**display_log[-1], "kp": _text}
            _filled = True
        if not _filled:
            display_log.append({"round": _round,
                                "input": str((draft_rec or {}).get("player_input") or ""),
                                "kp": _text,
                                "tools": (draft_rec or {}).get("tool_log") or []})
        if _out_status["empty_output"]:
            self.bus.trace("engine", "empty_output",
                           f"round={_round} KP 输出为空/仅空白 "
                           f"empty_output=True soft_failure=True "
                           f"status=soft_failure")
        _intent_close = self.gateway.close_round(
            session_id=session_id, round_no=_round)
        if _intent_close.get("expired"):
            self.bus.trace("engine", "tool_intent_expired",
                           f"round={_round} 轮末清理 deferred={_intent_close.get('expired')}")
        trace = self.bus.take_trace()
        self._save_session(session_id, history=history, round_no=_round, display=display_log)
        self._finish_location_scope()
        try:
            maybe_write_review_copy(session_id, history, display_log)
        except Exception:
            pass
        if _text:
            yield {"type": "delta", "text": _text, "commit": True}
        yield {"type": "round_end", "state": self.state_summary(_round),
               "trace": trace[-40:], "layers": self.assembler.debug_snapshot(),
               "status": _out_status["status"],
               "empty_output": _out_status["empty_output"],
               "soft_failure": _out_status["soft_failure"]}
        yield {"type": "done", "round": _round}

    # ======================================================
    # NPC 位置/性格底色注入：整段外移
    # coc/character_setup.py（inject_presence）；调用点见 process_round
    # 步 2（OOC/IC 两分支同口径）。唯一读路径在主干——state 层与白名单
    # 同段，OOC 轮可见由主干注入位保障；写入路径全部在 structured_extraction._loc_write。
    # ======================================================

    # ======================================================
    # kp_general 节切分
    # ======================================================
    @staticmethod
    def _split_kp_sections(kp_text: str):
        """切分为 (前言, {节头: 节全文})。节头行=行首【…】；节全文含节头行本身（逐字保真）。"""
        pre_lines, sections, cur_head, cur = [], {}, None, []
        for line in kp_text.splitlines():
            _m = re.match(r"^\s*【([^】]+)】", line)
            if _m:
                if cur_head is not None:
                    sections[cur_head] = "\n".join(cur).strip()
                cur_head, cur = _m.group(1), [line]
            elif cur_head is None:
                pre_lines.append(line)
            else:
                cur.append(line)
        if cur_head is not None:
            sections[cur_head] = "\n".join(cur).strip()
        return "\n".join(pre_lines).strip(), sections

    # ======================================================
    # 轮前阶段
    # ======================================================
    async def _prepare_round_stages(self, session_id, sess, injected, player_input):
        """轮前阶段三段（严格提交续轮 / 属性门禁续轮 / 过期骰子）。

        返回 (events: list[dict], handled: bool)：
          · events 由 process_round 逐条 yield（`_strict_resume_round` 的 async
            generator 事件收进 list，量小）；
          · handled=True ⇔ 骰点结果已程序结算并一次性提交。
        判断条件、trace 文案、执行顺序、返回语义均保持不变。
        """
        _events: list[dict] = []
        # ---- 1.03 严格提交：骰点后回提（draft 已暂存 → 程序结算 + 一次性提交）----
        # 冲突轮把正文存进 draft（state 扩展
        # 类型 strict_commit，随存档落盘），玩家掷骰后 resolve 把结果写进 state，
        # 再由 dice_resume_round 以 injected=True 回到这里——此时**不生成新叙事**，
        # 只按骰点结算属性、必要时修补 draft，然后一次性提交（delta 全文 +
        # round_end）。draft 与 resolved 的 request_id 必须对齐（防串轮/防丢）。
        if (injected and self._strict_commit is not None
                and self._strict_commit.enabled()):
            _sc_draft = self._strict_commit.draft(self.state)
            _sc_resolved = (self._dice_offer.resolved(self.state)
                            if self._dice_offer is not None else None)
            if _sc_draft is not None and (
                    _sc_resolved is not None
                    and str(_sc_draft.get("request_id") or "")
                    == str(_sc_resolved.get("request_id") or "")):
                async for _sc_ev in self._strict_resume_round(
                        session_id, sess, _sc_draft, _sc_resolved):
                    _events.append(_sc_ev)
                return _events, True
            if _sc_draft is not None:
                # 结果对不上（旧 draft / 已换 pending）→ 作废，按普通骰点轮走
                self._strict_commit.drop_draft(self.state, reason="resolve_mismatch",
                                               trace=self.bus.trace)
        # ---- 1.04 属性门禁：骰点检定登记进「本轮」----
        # injected 轮（玩家刚掷完、骰点结果
        # 作为 user 消息注入）要先把这次骰点登记成**本轮**的检定结果——否则
        # 骰点轮里的 change_hp / acquire_item 会被门禁当“无检定”再拒一次。
        # 位置必须在 _load_session 之后：resolve 写进存档的 resolved 记录此刻
        # 才在内存 state 里（在 dice_resume_round 里登记会被读档覆盖）。
        # state.get_round() 此刻仍是交棒轮 → note_resume 内部 +1 = 本轮。
        # provider 为 None / 开关关 → 一次判断返回 None（零行为）。
        if injected and self._attr_gate is not None:
            try:
                _ag_rec = (self._dice_offer.resolved(self.state)
                           if self._dice_offer is not None else None)
                if _ag_rec:
                    _agr = self._attr_gate.note_resume(self.state, _ag_rec)
                    if _agr:
                        self.bus.trace("attr_gate", "resume_check",
                                       f"骰点检定登记（round={_agr.get('round')}，"
                                       f"skill={_agr.get('skill')}，"
                                       f"cats={','.join(_agr.get('cats') or [])}）")
            except Exception as _age:
                self.bus.trace("engine", "attr_gate_error",
                               f"骰点登记异常：{type(_age).__name__}: {_age}")
        # ---- 1.05 骰子交棒：新轮开始 ⇒ 上一颗没掷的骰子作废----
        # 玩家没点骰子、直接又说了一句 → 那一轮交出的骰子已过期（
        # “超时：不自动掷；玩家放弃则…”，本实现取“新轮即放弃”的最简语义）。
        # 只清 pending，不自动掷、不补叙事；留痕在 trace（round_end.trace 可查）。
        # injected=True（骰点结果轮）跳过：该轮的 pending 已由 resolve 转 resolved。
        if self._dice_offer is not None and not injected:
            _stale_dice = self._dice_offer.drop_pending(self.state)
            if _stale_dice:
                self.bus.trace("engine", "dice_pending_dropped",
                               f"上一轮交出的骰子未掷即进入新轮："
                               f"{_stale_dice.get('skill')}/{_stale_dice.get('difficulty')} "
                               f"rid={_stale_dice.get('request_id')}（pending 作废）")
        return _events, False

    # ======================================================
    # 唯一入口
    # ======================================================
    async def process_round(self, session_id: str, player_input: str,
                            mode: str = "", injected: bool = False) -> AsyncGenerator[dict, None]:
        """唯一入口：COC_STAGE_PIPELINE=0（缺省）→ 缺省路径；=1 → 管线入口（当前等价于缺省路径）。"""
        # 轮始钉住本 session——本轮模块入池的约束只被
        # 同一 session 的下一轮消费（原先引擎级单池 → 10 局交叉跑 82% 注入落到别的局）。
        # 放在入口（而非 S1/管线各自开头）：两条路径共用，且 process_round 是唯一公开入口。
        self.bus.begin_round(session_id)
        if stage_pipeline_enabled():
            _src = self._process_round_pipeline
        else:
            _src = self._process_round_s1
        async for _ev in _src(session_id, player_input, mode=mode, injected=injected):
            yield _ev

    async def _process_round_pipeline(self, session_id: str, player_input: str,
                                      mode: str = "", injected: bool = False) -> AsyncGenerator[dict, None]:
        """管线入口：直接委托缺省路径，行为零变化；trace 留痕。"""
        self.bus.trace("engine", "stage_pipeline_not_implemented",
                       "COC_STAGE_PIPELINE=1 但管线未实现，本轮委托 _process_round_s1")
        async for _ev in self._process_round_s1(
                session_id, player_input, mode=mode, injected=injected):
            yield _ev

    def _build_round_messages(self, is_ooc: bool, round_no: int,
                              player_input: str = "") -> list:
        """OOC 轮注入集分离 / IC 轮全量注入。

        注入顺序/字符串/条件零改动。返回本轮注入到上下文层的条目快照
        （static/state，含 layer/content/priority/source）；当前轮内调用方只做
        active-path 计数。

：P1 结构邻域（原 2e）移出本方法——改在
        ``_inject_facts_and_contract`` 3.94（take 之后、assemble 之前）注入。
        故本快照**不含 P1 条目**，计数少一条（仅观测面，注入内容本身不变）。

        A5.4：``player_input`` 只用于**上下文构建前**的一次只读事实预取
        （``engine.fact_router.route_facts``），由 ``FACT_ROUTER`` 开关控制。
        缺省 ``""``（旧调用形态）→ 预取无输入、不注入，与本改动前逐项一致。
        """
        # ---- 2.0 A5.4 事实预取（上下文构建前；开关 FACT_ROUTER 缺省 0）----
        # 依据：约定 §一.2（有 text 时 state 层一条 priority=4）+ 宪法开关法
        # （缺省 0 = 零行为：开关关闭时不读取、不注入，注入面逐项不变；
        #   模块缺席按「未接入」静默，删除 fact_router.py 即完全退场）。
        # 归属分工：程序只按 L1 query 意图把**已登记**事实读出来；要不要用、
        # 怎么叙事仍归 AI。只读：route_facts 不碰 StateStore 写口。
        # 异常吞掉（有序度）：预取面坏不阻断本轮，只打一行诊断。
        _fact_route_text = ""
        if not is_ooc:
            try:
                from engine import fact_router as _fact_router
            except ImportError:
                _fact_router = None          # 开关模块未接入：零行为
            if _fact_router is not None:
                try:
                    if _fact_router.enabled():
                        _fact_route_text = (_fact_router.route_facts(
                            player_input, self.state) or {}).get("text") or ""
                except Exception as _fr_e:   # noqa: BLE001 - 预取面不阻断本轮
                    print(f"[fact_router] warn 预取异常（本轮不注入）: "
                          f"{type(_fr_e).__name__}: {_fr_e}", flush=True)
        if is_ooc:
            # ---- 2a. OOC 轮注入集分离：只注 KP 身份头部+OOC 守则+场景行。
            # 归属：OOC 注入集归核心；kp_general 节名经
            # TUNABLE.ooc_injection 外置。
            # 三个副作用治理：注意力稀释/诱导过度配合/叠加 C 问题（长上下文→保守）。
            # 与三不红线同向：模块逻辑仍零运行（下方双守卫不动），这里只是主干给得更少。
            # 与位置段保留 OOC 可见的规则一致。
            _ooc_cfg = config.TUNABLE.get("ooc_injection", {})
            _kp_pre, _kp_secs = self._split_kp_sections(
                self.assembler.load_prompt(kp_prompt_name()))
            if _kp_pre:
                self.assembler.inject("static", _kp_pre, priority=0, source="trunk")
            for _h in _ooc_cfg.get("identity_sections", ["身份与表达"]):
                if _h in _kp_secs:
                    self.assembler.inject("static", _kp_secs[_h], priority=0, source="trunk")
            # OOC 轮玩家身份核心单行——修 traits/era 断点。
            # traits（state 层）/era（world_prefs static 行）均只在 IC 分支注入，OOC 轮全盲
            # → AI 编性格/回退模组默认年代。五字段独立兜底（pc 缺/traits 空/era 空各跳段）；
            # priority=0 + 注入序在身份节后 = 稳定排序下紧跟【身份与表达】节。
            _pc_ooc = self._pc_entity()
            if _pc_ooc:
                _oc = _pc_ooc["data"].get("core", {})
                _pi = []
                if str(_oc.get("name", "")).strip():
                    _pi.append(str(_oc["name"]).strip())
                if str(_oc.get("age", "")).strip():
                    _pi.append(f"{_oc['age']}岁")
                if str(_oc.get("gender", "")).strip():
                    _pi.append(str(_oc["gender"]).strip())
                _pi_tail = []
                if _oc.get("traits"):
                    _pi_tail.append("性格 " + "、".join(_oc["traits"]))
                # era 改读背景卡：
                # 运行时背景唯一源=background_canon，原读 world_prefs.era
                # 退役——旧档无卡时本段缺席=背景盲，属已知代价。
                _pe = str((self.state.get_data("world_foundation", "background_canon", None) or {}).get("era", "") or "").strip()
                if _pe:
                    _pi_tail.append(f"时代背景 {_pe}")
                if _pi:
                    _line = "【玩家身份】" + "，".join(_pi)
                    if _pi_tail:
                        _line += "；" + "；".join(_pi_tail)
                    self.assembler.inject("static", _line, priority=0, source="trunk")
            for _h in _ooc_cfg.get("sections", ["场外发言", "被追问系统相关问题的标准应对"]):
                if _h in _kp_secs:
                    self.assembler.inject("static", _kp_secs[_h], priority=1, source="trunk")
            # OOC【当前场景】行移除——原为 OOC 轮唯一
            # 时间源，事实清单尾插覆盖 OOC 轮后同源同值（ai_time_line 同函数），
            # 保留即同轮双份时间注入。时间/地点/在场/物品四项在 OOC 轮改由轮末事实清单统一承载。
            # OOC 问「他在吗」时 state 层位置行保留：他处/下落不明独有；
            # 外移——内容在 character_setup.inject_presence，时机本位不动
            self._character_setup.inject_presence(self.state, self.assembler,
                                                  round_no, is_ooc=True)
        else:
            # ---- 2b. IC 轮全量注入----
            self.assembler.inject("static", self.assembler.load_prompt(kp_prompt_name()), priority=0, source="trunk")
            # Phase8：检定交棒协议＝控制层常驻核心约束（仅 IC 轮；OOC 分支不注入）。
            # 协议本体按 dice_offer 开关在 marker/recheck 两形态间选择；只注入文本，
            # 不碰解析/玩家掷骰/程序结算/check_trigger 触发逻辑。
            _handoff_proto = check_handoff_protocol(self._dice_offer)
            if _handoff_proto:
                self.assembler.inject("control", _handoff_proto,
                                      priority=0, source="trunk")
            # 运行时背景唯一注入段
            # = 编剧背景卡（background_canon，new_game 时一次定不再变）渲染的固定
            # 文本——原 world_prefs 每轮注入段（②引入，L707-730，含体验
            # 权宜消歧尾「以本偏好为准」——L726 自登记「两源一致后
            # 可删」，本批即两源一致成立时点）与模组三行（module_config_parser
            # on_player_input，裁甲批移入）同批退役，两者改经编剧源 3/源 4 消化进
            # 背景卡。嵌入位沿用原偏好行位（kp_general 之后、世界引力段
            # 之前——「角色卡之前」的裁尾牺牲序口径延续）。插在角色卡之前：极端超限
            # 时 _trim_layer 依序裁尾部，优先牺牲角色卡物品行而非背景段。
            # 旧档无卡/卡全空 → 渲染返回 "" → 本段缺席（不降级不设计回退形态，
            # 旧档背景盲代价登记改动说明）。
            _bg_text = self.screenwriter.render_background_injection(
                self.state.get_data("world_foundation", "background_canon", None) or {})
            if _bg_text:
                self.assembler.inject("static", _bg_text, priority=1, source="trunk")
            # ①：世界引力每轮重注入（动态读链合成方向，避免陈旧）。
            # 外移：读链+回写+注入内容在 character_setup.inject_gravity，
            # 时机本位不动；方向感出口纪律同前——direction 为空 = 本轮无引力段。
            self._character_setup.inject_gravity(self.state, self.assembler)
            pc = self._pc_entity()
            if pc:
                c = pc["data"]["core"]
                # 修复：bg 不再拼入 static（自由文本几百字会撑爆 static 预算，
                # 整条角色卡被 _trim_layer 截断，HP/SAN/物品行全丢）。bg 完整保留在 pc entity core
                # （存档零改动），AI 经 PC 背景查询工具按需查询。
                # 物品行移除（原第三行「物品：…」）——事实清单物品行不可裁且必在，
                # 严格优于本可裁位（掏枪 B 病因：本行注入序最末，remain<110 时整段丢弃）；
                # 移除后卡缩 ~20-40 字符，static 溢出风险实质下降。UI 物品栏读实体层零波及。
                self.assembler.inject(
                    "static",
                    f"【玩家角色卡】{c.get('name')}，{c.get('age')}岁，{c.get('gender')}。\n"
                    f"HP {c.get('hp')}/{c.get('hp_max')}｜SAN {c.get('san')}/{c.get('san_max')}｜状态 {c.get('status')}",
                    priority=1, source="trunk")
                skills = pc["data"].get("rule", {}).get("skills", {})
                top = "、".join(f"{k}{v}" for k, v in skills.items())
                self.assembler.inject("state", f"【技能】{top}", priority=1, source="trunk")
                # （追加 B 补口）：性格标签入状态层——bg 缩窄掉性格后这是新档性格的唯一
                # 常驻通道（旧档无 traits → 空列表 → 不注该行，零感知）；不进 static（最坏仅余 28 字符）
                _traits = pc["data"].get("core", {}).get("traits") or []
                if _traits:
                    self.assembler.inject("state", f"【性格】{'、'.join(_traits)}",
                                          priority=1, source="trunk")
            # NPC 位置字段在场行（白名单保持全量承载存在性，
            # 在场行独立承载在场性；主干注入=OOC 轮可见，模块零运行不碰三不红线）。
            # 外移：内容在 character_setup.inject_presence，时机本位不动
            self._character_setup.inject_presence(self.state, self.assembler,
                                                  round_no, is_ooc=False)

        # ---- 2c. A5.1 事实索引（state 层一条，排在既有状态注入之后）----
        # 只读投影：把实体表里的人物/地点/物品/线索压成短块，补「事实清单只看得见
        # 四项」的盲区；不替代事实清单、不改 static/提示词/历史轮数。
        # priority=3 > 既有 state 注入（技能/性格/在场=1、线索板=2）：_trim_layer
        # 稳定排序后落在状态层末位（「现有事实清单之后」）；state 超预算时先裁本块，
        # 既有注入内容一字不动。空串不注（无内容不注空标题）。
        # 异常吞掉：索引面坏不阻断本轮（有序度）。
        try:
            _fact_index = build_fact_index(self.state)
            if _fact_index:
                self.assembler.inject("state", _fact_index, priority=3, source="trunk")
        except Exception as _fi_e:      # noqa: BLE001 - 索引面不阻断本轮
            print(f"[fact_index] warn 索引异常（本轮不注入）: "
                  f"{type(_fi_e).__name__}: {_fi_e}", flush=True)

        # ---- 2d. A5.4 事实预取注入（state 层一条，priority=4）----
        # 只读投影，位置在 A5.1 事实索引（priority=3）之后；空串不注（无内容
        # 不注空标题）。state 超预算时 _trim_layer 按 priority 先裁本块——既有
        # 状态注入（技能/性格/在场=1、线索板=2、索引=3）一字不动。
        # 不改 static / 提示词 / 历史轮数 / 工具 / 状态写入。
        if _fact_route_text:
            self.assembler.inject("state", _fact_route_text,
                                  priority=4, source="trunk")

        # 原构建点在本步（早于 fact_checker/take，出过「同轮 P1 文本滞后」：
        # 玩家本轮拿起的物品仍被 P1 列在场景）。现下移至
        # ``_inject_facts_and_contract`` 3.94（fact_checker/actions → take 之后、
        # 4.8 上下文组装之前）——同轮 P1 读到 take 落地后的结构。
        # 本方法返回的条目快照因此不再含 P1 条目（调用方只做 active-path 计数）。

        return [dict(_e) for _layer in ("static", "state")
                for _e in self.assembler._layers.get(_layer, [])]


    # ======================================================
    # S3 切片②：3.9–4.6 前缀/事实/契约（自 _process_round_s1 整段外移，逐字搬移）
    # ======================================================
    async def _inject_facts_and_contract(
            self, session_id: str, player_input: str, history: list, *,
            is_ooc: bool, is_start: bool, injected: bool, round_no: int,
            llm_calls: int, out: dict) -> AsyncGenerator[dict, None]:
        """前缀/事实/契约整段。

        pre_generate 阶段钩子事件经本生成器原位 yield（不缓存、不改时序）。
        轮内结果经 out 回写调用方：messages / contract_src / pc_name / fact_conflict /
        llm_calls（契约相一每次尝试 +1，调用方回写同名字符串）。trace stage_s3_active
        由调用方在消费完毕后写一次（每轮一次，只进 round_end.trace，不新增 SSE 事件）。
        """
        _llm_calls = llm_calls    # 轮内 LLM 调用计数入口（搬移块内 _llm_calls += 1 照旧）
        # ---- 3.9 前缀输入构造 + 事实核查----
        # 原位置：4.8 前缀构造 + 4.85 核查（均在 assemble 后）。上移原因（
        # absurdity 抑制）：absurdity 在步 3 裁定入池、步 4 仲裁进控制层——若核查留在
        # 4.85（assemble 后），判冲突时 absurdity 指令已进 messages，两条指令打架无法
        # 挽回。上移到步 3 之后/仲裁之前 → 判冲突先于仲裁 → 步 4 可按"冲突优先"过滤
        # absurdity 指令（见步 4 过滤段）。state 时机等价：步 3 模块写入已发生，
        # 步 4-4.8 间无 state 写入源，build_fact_sheet 结果与原时机一致。
        _pc_name = None
        _llm_input = player_input
        # injected 轮（骰点结果注入）不加 `角色名：` 前缀：那不是玩家角色的动作声明，
        # 加了会让 AI 以为玩家在说话（输入前缀的语义边界）。
        if not is_ooc and not is_start and not injected:
            _pc_name = str(self._pc_core().get("name", "") or "").strip()
            if _pc_name:
                _llm_input = f"{_pc_name}：{player_input}"
        # 事实核查：仅 IC 轮（OOC 场外发言不推进剧情；__START__
        # 无玩家输入）；核查对象 = _llm_input（带前缀版——核查器终稿提示词明示输入
        # 形如“角色名：内容”，PC 名缺失时即原文）；事实清单 = build_fact_sheet 同源同
        # 函数。温度 0 + 独立模型 + 输出小帽（stream_chat
        # 可选参）。输出三态：conflict=True（输入覆盖接管+absurdity 抑制）/
        # False（放行，主流）/ 类内降级 False（解析失败/LLM 异常/拿不准 → 宁可漏不可误）。
        # 轮内局部变量不落 state（熔断对象2零触及）；每 IC 轮 +1 次 LLM 调用。
        _fact_conflict = False
        _verdict = None   # 默认值前置——pre_generate 钩子 ctx 直接引用
        # injected：不审——它不是玩家动作声明，
        # 判"凭空造物/冲突"没有对象；同时省掉一轮核查 LLM 调用。
        if not is_ooc and not is_start and not injected:
            _verdict = await self.fact_checker.check(
                self._fact_sheet_builder(self.state), _llm_input)
            _fact_conflict = bool(_verdict.get("conflict"))
            # ---- 3.92 actions 渲染注入----
            # 五键消费：is_meta=true 元层短路 → 忽略 actions 不注入（
            # is_meta=true → actions 空，不注入 KP）；conflict 轮 → 案A 解析器已归
            # actions=[] 自然不触发；仅放行轮且 len(actions)>2 注入（≤2 不注入，
            # 程序只做"数长度"一步，兼防 LLM 违规输出短数组）。
            # 形态=原输入保留不替换+括注附注（角色名第三人称，序号程序渲染非 LLM
            # 输出）——附加非替换，随原输入同走既有 user 消息通道（4.8 实参换值
            # 同款：history/display/模块钩子全不动，不新增注入层）。
            # 角色名=输入前缀同源 _pc_name（缺失兜底「玩家」，render 内处理）；
            # trace 留痕可观测（fact_cover 先例同款）。
            if _verdict.get("is_meta"):
                self.bus.trace("engine", "fact_meta_shortcut",
                               "元层发言短路：不做冲突判定，不注入拆解")
            elif not _fact_conflict:
                _acts = list(_verdict.get("actions") or [])
                if len(_acts) > 2:
                    _note = self.fact_checker.render_actions_annotation(_acts, _pc_name)
                    if _note:
                        _llm_input = f"{_llm_input}\n{_note}"
                        self.bus.trace("engine", "fact_actions_note",
                                       f"拆解附注 {len(_acts)} 件：{'；'.join(_acts[:3])}")

        # ---- 3.91 意图原语路由 v0（INTENT_ROUTER，缺省 1；显式 0 关；只读预筛）----
        # 位置：正常轮 fact_checker 之后、take/drop 之前——只读预筛 + 只 trace
        # ``intent_router``；返回值交 3.93 门控复用（不改状态）。
        # 是否调 take/drop（含 attempt 才走；其余 skipped）。
        # 开关法：显式 0 → helper 一次判断后返回 {}（不 import、零调用、零 trace）。
        _route_result = {}
        if not is_ooc and not is_start and not injected:
            _route_result = _maybe_route_intent(player_input, round_no, trace=self.bus.trace)

        # ---- 3.93 take/drop 意图落地（TAKE_INTENT / DROP_INTENT，各缺省 1；显式 0 关）----
        # 位置：正常轮 fact_checker 之后、4.8 上下文组装之前——状态先落，KP 侧
        # fact_sheet 后续轮自然反映；不改 KP 输入结构、不改本函数其余变量。
        # 顺序与互斥（约定 §一.1）：先 take、后 drop，同一输入只落一个——
        # drop 收到 take 已 handled 的结果即跳过（词表本不重叠，这是显式闸）。
        # 开关法：关态 helper 一次判断后返回 {}（零解析/零写入/零 trace）。
        # 有序度：解析/落地异常只 trace，不阻断本轮（helper 内兜）。
        # take/drop；仅 communicate/observe/meta/narrative/unknown → 跳过并
        # trace intent_router_gate skipped。INTENT_ROUTER=0（显式）→ 门恒放行，旧路径不变。
        if not is_ooc and not is_start and not injected:
            if _pc_interaction_legacy_mode():
                if _intent_route_take_drop_gate(
                        _route_result, round_no, trace=self.bus.trace):
                    _take_result = _maybe_apply_take_intent(
                        self.state, _llm_input, round_no,
                        rules=self.rules, trace=self.bus.trace)
                    _maybe_apply_drop_intent(
                        self.state, _llm_input, round_no,
                        trace=self.bus.trace, take_result=_take_result)

        # ---- 3.92 LLM 语义意图提案（INTENT_SEMANTIC，缺省 1；显式 0 关）----
        # 位置：正常轮、正则 intent_router 无 attempt（3.93 take/drop 已跳过）时，
        # 把玩家输入交后台 LLM 抽成意图提案；LLM 只提案不写 state、不登记。
        # 仅 action+acquire+asserted+target 非空 → 交既有 take_intent 校验/执行
        # （目标必须已登记且在当前场景；未登记/不在场景 → 拒绝、零状态写入）。
        # 事实权威：玩家输入只做意图提案，绝不登记新物品；失败/异常只 trace。
        _semantic_result = {}
        _semantic_done = False
        if not is_ooc and not is_start and not injected:
            if _semantic_intent_trigger(_route_result):
                _semantic_result = await _maybe_apply_semantic_intent(
                    self.state, self.llm, player_input, round_no,
                    rules=self.rules, trace=self.bus.trace)
                _semantic_done = True
            if not _semantic_done and not _pc_interaction_legacy_mode():
                _semantic_result = await _maybe_apply_semantic_intent(self.state, self.llm, player_input, round_no, rules=self.rules, trace=self.bus.trace)

        # ---- 3.925 outcome_claimed 声明闸门 ----
        # 捕获 3.92 返回：仅 acquire+asserted+outcome_claimed+target 交给
        # claim 判定（有据零写；无据设置既有 fact conflict/verdict，交 3.95
        # coc/guards.py::_fact_cover_hook 输入覆盖 + 事实行）。不写状态、
        # 不新建物品；OOC/start/injected 不进入，异常只 trace 不抛玩家。
        if not is_ooc and not is_start and not injected:
            try:
                _claim_conflict, _claim_verdict = _maybe_apply_claim_gate(
                    self.state, _semantic_result, player_input, _llm_input,
                    _pc_name, _verdict, round_no, trace=self.bus.trace)
            except Exception as _cg_e:      # noqa: BLE001 - 闸门异常不阻断本轮
                if callable(self.bus.trace):
                    try:
                        self.bus.trace(
                            "engine", "warn",
                            f"claim 闸门失败（已忽略）："
                            f"{type(_cg_e).__name__}: {_cg_e}")
                    except Exception:
                        pass
                _claim_conflict, _claim_verdict = False, _verdict
            if _claim_conflict:
                _fact_conflict = True
                _verdict = _claim_verdict

        # ---- 3.935 mention 补正（MENTION_BACKFILL，缺省 1；显式 0 关）----
        # 位置：正常轮 fact_checker / take / drop 之后、P1 结构邻域之前——
        # 补出的实体会被同轮 P1 读到；不改 KP 输入结构、不改本函数其余变量。
        # 开关法：显式 0 时 helper 一次判断后返回 []（不 import、零读取/零写入/零 trace）。
        # 有序度：grounding/补正异常只 trace，不阻断本轮（helper 内兜）。
        if not is_ooc and not is_start and not injected:
            _maybe_apply_mention_backfill(
                self.state, player_input, round_no,
                trace=self.bus.trace)

        # ---- 3.938 实体 1 跳上下文（ENTITY_CONTEXT，缺省 1；显式 0 关）----
        # 位置：正常轮 fact_checker / take / drop / mention 之后、P1 结构邻域之前——
        # 本轮的玩家输入命中已登记实体时，把该实体（最多 3 个）的直接 1 跳上下文
        # 分块注入 KP（state 层：硬状态 priority=1、人设 priority=6：人设在预算
        # 裁剪时先裁，硬状态保留；无卡不注人设、状态仍注）。无命中不注；不依赖
        # 读通道；不改提示词/状态。
        # 开关法：显式 0 时 helper 一次判断后返回 ""（不 import、零读取/零注入/零 trace）。
        # 有序度：解析/装配/注入异常只 trace warn，不阻断本轮（helper 内兜）。
        if not is_ooc and not is_start and not injected:
            _maybe_inject_entity_context(
                self.state, player_input, round_no,
                assembler=self.assembler, trace=self.bus.trace)

        # ---- 3.94 P1 结构邻域（state 层一条，priority=5）----
        # 本轮拿取的物品落进状态（转 holder、清场景坐标），P1 再读结构，同轮
        # P1 就不会把已入栏物品仍列在【在场】（修「P1 文本滞后于 take」）。
        # 原在步 2 ``_build_round_messages`` 构建（早于 fact_checker/take）。
        # 开关 NEIGHBORHOOD=1（缺省 0）：缺省时不 import、不建块、不注入——
        # 注入面逐项不变（开关法：缺省位零变化，旧档/旧调用形态零感知）。
        # 只读投影：engine.neighborhood 读既有 entity.data.placement /
        # scene_graph / PC possessions；不扫正文、不调模型、不写状态、不建实体。
        # 归属分工：程序只把「当前场景 + PC」的客观结构读出来；要不要用、
        # 怎么叙事仍归 AI（AI 判断权保留）。
        # priority=5 低于既有 state 注入（技能/性格/在场=1、线索板=2、索引=3、
        # 预取=4）：state 超预算时 _trim_layer 稳定排序先裁本块，既有注入一字不动。
        # 异常吞掉（有序度）：邻域面坏不阻断本轮，只打一行诊断。
        if str(os.environ.get("NEIGHBORHOOD", "0")).strip() == "1":
            try:
                from engine.neighborhood import build_neighborhood
                _neighborhood = build_neighborhood(self.state)
                if _neighborhood:
                    self.assembler.inject("state", _neighborhood,
                                          priority=5, source="trunk")
            except Exception as _nb_e:      # noqa: BLE001 - 邻域面不阻断本轮
                print(f"[neighborhood] warn 邻域异常（本轮不注入）: "
                      f"{type(_nb_e).__name__}: {_nb_e}", flush=True)

        # ---- 3.95 输入覆盖（形态升级）----
        # 原硬编码块下放为 pre_generate 阶段钩子（coc/guards.py
        # _fact_cover_hook，COC 缺省装配）；此处只建 ctx + 遍历调用 + 回写。
        # 原 3.95 的三锁/防呆/双层分离设计注释随函数体迁至 coc/guards.py docstring。
        # 回写两字段：llm_input（4.8 实参换值同款消费链）与 fact_covered（4.86 注入门）。
        _ctx = HookContext(
            state=self.state, rules=self.rules, gateway=self.gateway,
            llm=self.llm, bus=self.bus,
            services={"reviewer": self.reviewer, "fact_checker": self.fact_checker,
                      "retcon": self.retcon, "screenwriter": self.screenwriter},
            fact_sheet_builder=self._fact_sheet_builder,
            session_id=session_id, saves_dir=self.sessions.saves_dir,
            player_input=player_input, round_no=round_no,
            is_ooc=is_ooc, is_start=is_start,
            llm_input=_llm_input, fact_conflict=_fact_conflict,
            fact_covered=False, verdict=_verdict, pc_name=_pc_name,
            messages_text=self.messages_text)
        async for _ev in self._run_stage_hooks("pre_generate", _ctx):
            yield _ev
        _llm_input = _ctx.llm_input
        _fact_covered = _ctx.fact_covered

        # 位置：pre_generate 之后、assemble 之前——fact_cover 若改写输入，前缀仍
        # 追加在最终输入上（不被覆盖）；只改当前轮 _llm_input，不写 history/
        # display/状态、不改 LLM 调用次数。开关随 INTENT_SEMANTIC（关态
        # _semantic_result 为空 → 零变化）；normal/无 route 不追加；异常只吞。
        _intent_route = ""
        _intent_prefix = ""
        if isinstance(_semantic_result, dict):
            _intent_route = str(_semantic_result.get("route") or "").strip().lower()
            if _intent_route in ("acquire", "move"):
                try:
                    from engine.intent_semantic import prefix as _intent_prefix_fn
                    _prefix_op = str(_semantic_result.get("operation")
                                     or _intent_route).strip().lower()
                    _intent_prefix = _intent_prefix_fn(
                        _prefix_op,
                        target=_semantic_result.get("target"),
                        modality=_semantic_result.get("modality"))
                except Exception:      # noqa: BLE001 - 纯函数异常不阻断本轮
                    _intent_prefix = ""
        if _intent_prefix:
            _llm_input = f"{_llm_input}\n{_intent_prefix}"
            if callable(self.bus.trace):
                try:
                    self.bus.trace(
                        "engine", "intent_route_prefix",
                        f"round={round_no} route={_intent_route} "
                        f"operation={_semantic_result.get('operation') or _intent_route} "
                        f"target={_semantic_result.get('target') or ''} "
                        f"prefix={_intent_prefix}")
                except Exception:
                    pass

        # ---- 4. 约束仲裁 → 控制层（模块总线内建能力③）→ 组装上下文 ----
        # OOC 轮控制层跳过——池不排空，IC 约束顺延至下一 IC 轮（IC 轮零改动）。
        # 背景：inject_hidden_instruction 走总线约束池，轮末（步 6）入池、下轮步 4 才入控制层；
        # 若 OOC 轮照常排空，游戏内隐藏指令会漏进场外回应（与注入集分离目标相反）。
        if not is_ooc:
            # AI 可见文本去 «模块名» 前缀（盲AI原则——AI 不应
            # 感知"模块"概念）。溯源保留双通道：source 仍随层条目元数据存续
            # （assembler.inject source=），且每条入控制层时写总线 trace
            # （module=来源模块，轮末经 round_end.trace[-40:] 进 trace 轨迹面板，
            # 开发者可查）。本改动=预留项落地。
            for c in self.bus.arbitrate_constraints(session_id):
                if _fact_conflict and c["source"] == "absurdity_check":
                    # 冲突优先——事实核查判冲突轮，抑制 absurdity
                    # 放行/婉拒指令进控制层（否则与输入覆盖确认问句打架，AI 不知听哪个）。
                    # 模块裁定与 wildcard 状态照常（内部零改动：词表/概率/指令/事件），
                    # 仅指令不达本轮 AI；trace 留痕可观测。反例核查：无（用户判）。
                    self.bus.trace("engine", "absurdity_suppressed",
                                   f"件二判冲突 → 抑制离谱裁定指令（p{c['priority']}）：{c['content'][:40]}")
                    continue
                self.assembler.inject("control", c["content"],
                                      priority=c["priority"], source=c["source"])
                self.bus.trace(c["source"], "constraint",
                               f"控制层 p{c['priority']}：{c['content'][:48]}")
        # ---- 4.7 RoundBlueprint（第 6 层，程序对象；只读 state）----
        # 位置：take/drop、P1 与约束仲裁之后，assemble 之前——同轮状态先落，
        # 蓝图读到的就是本轮 KP 生成前的状态；不调 LLM、不写 state（生成前后
        # state_hash 由 build_round_blueprint 硬校验）。OOC 轮遵循注入集分离，
        # 不注入蓝图（IC/开局/骰点续轮正常注入）。异常只打印、不阻断本轮（有序度）。
        if not is_ooc:
            try:
                _blueprint = build_round_blueprint(
                    self.state, round_no=round_no,
                    player_input=player_input,
                    budget_limit=config.CONTEXT_BUDGET.get("blueprint"))
                _blueprint_text = render_blueprint(_blueprint)
                if _blueprint_text:
                    self.assembler.inject(
                        "blueprint", _blueprint_text, priority=0,
                        source="round_blueprint")
            except Exception as _bp_e:      # noqa: BLE001 - 蓝图面不阻断本轮
                print(f"[round_blueprint] warn 生成/注入失败（本轮不注入）: "
                      f"{type(_bp_e).__name__}: {_bp_e}", flush=True)
        # ---- 4.8 玩家输入前缀----
        # 目标：让 AI 明确本轮 user 消息是"玩家角色的动作声明"，不是"世界里出现了物品"。
        # 四边界：① OOC 不加（复用 L467 is_ooc 判定）② history 存原始输入（下方 L907
        # history.append 仍用 player_input 原值 → 前缀只在本轮 user 消息出现一次，
        # 永不进存档、永不随 history 回放累积）③ 全角冒号无标记符号
        # ④ 前端零可见（display_log 仍用原值）。PC 名缺失/为空 → 原文通过（兜底，
        # 与 OOC 轮【玩家身份】行独立兜底同款防御）；__START__ 本就不进 messages，一并跳过。
        # 熔断：assemble 零改动，
        # history/display/模块钩子（on_player_input 收原文）全不动。
        # 前缀构造已上移至步 3.9。
        # 轮号经 assembler 实例属性传入
        # （不改 assemble 签名——实参契约不变）。
        if bool(getattr(config, "LOC_INTENT_PIPELINE", False)):
            try:
                self.assembler.pending_round = round_no
            except Exception:      # noqa: BLE001 - 观测面不阻断
                pass
        messages = self.assembler.assemble(history, _llm_input)
        # 裁断事件 → 注入状态机。
        # 开关缺省 0 → 一次判断直接跳过（零读取/零写入）；开关 1 时 assembler
        # 已在真裁了最旧消息处置 last_context_cut，这里交给引擎层状态机。
        # engine 内部 import（零 coc），异常不阻断本轮。
        if bool(getattr(config, "LOC_INTENT_PIPELINE", False)):
            try:
                from engine.narrative import place_inject as _place_inject
                _place_inject.note_assemble(
                    self.state, round_no,
                    bool(getattr(self.assembler, "last_context_cut", False)))
            except Exception as _pi_e:      # noqa: BLE001 - 注入面不阻断本轮
                print(f"[intent_pipeline] warn 注入状态机异常（主流程不受影响）: "
                      f"{type(_pi_e).__name__}: {_pi_e}", flush=True)
        # [装配顺序] 输入覆盖注入 →
        #   4.5 事实清单末位——注意力最高位原则：事实清单必须保持 messages
        #   末位（AI 生成前最后一条消息）；任何尾插都只能在清单之前，序变 =
        #   注意力位变。事实清单/重写警示/收尾引导 尾插口同构使用。
        # ---- 4.86 输入覆盖与收尾引导 ----
        # 主路径（覆盖成功，_fact_covered）：收尾引导——原【KP 的直觉】确认问句引用
        # 玩家原文（"玩家试图进行：{原文}"），覆盖后若保留=原文经此通道泄漏回 KP
        # 视野（覆盖后自泄）→ 替换为收尾引导
        # （正向终稿逐字照用；不含原文、不含覆盖动作引述——KP 已从 user
        # 消息看到动作本身；给方向不硬编码句子，程序零检测 AI 输出）。
        # 兜底路径（覆盖不可用）：回退完整形态（原文+确认
        # 问句）——软拦最后防线，宁可漏不可误。
        # 共同：仅 conflict 轮（唯一触发门=事实核查判定，非放行轮零成本）；尾插位于
        # 4.5 事实清单之前 → 清单保持末位（注意力最高位原则不破坏）。
        # 魔术分界线（【KP 的直觉】头=KP 在看他，非系统
        # 在拦他）；玩家坚持后走对话自然链路（程序零判定）；（user 消息
        # 冒充玩家）已排除（魔术原则）；不进 history（步 7 只固化 user/assistant）、
        # 零状态、assemble 本体零改动。
        if _fact_conflict:
            if _fact_covered:
                messages.append({"role": "system",
                                 "content": self.messages_text["fact_cover_confirm"]})
            else:
                messages.append({"role": "system",
                                 "content": self.messages_text[
                                     "fact_cover_fallback_ask"].format(
                                     player_input=player_input)})
        # ---- 4.5 事实清单红线层尾插----
        # 位置：assemble 之后、工具循环之前 → messages 末位（AI 生成前最后一条消息，
        # 注意力最高位）；五层 _trim_layer 裁剪管道之外 → 物理不可裁（B 病因收口）。
        # 每轮尾插含 OOC 与 __START__（A 病因收口：OOC 轮首次获得物品/在场事实）。
        # 四行全缺 → 空串 → 不尾插（time_flow 禁用 + 无 PC 极端态）。
        # DeepSeek 对「历史后第三条 system」的接受度需真机验证（400 则改用 control 层 p0 注入）。
        _fact = self._fact_sheet_builder(self.state)
        if _fact:
            messages.append({"role": "system", "content": _fact})
        # 事实清单留痕（只写留痕，不改任何判定）：
        # 尾插处把**本轮实际注入的清单全文**（含行标签原文）落一条 trace；
        # 开关 FACT_SHEET_TRACE 缺省关 → coord_trace 首行返回 False（零写入）；
        # 写失败只 warn（coord_trace 内部吞异常），本处再包一层，绝不阻断本轮。
        try:
            _fact_sheet_mod.trace_inject(
                session_id, round_no, messages, _fact,
                is_ooc=bool(is_ooc), is_start=bool(is_start))
        except Exception as _ct_e:      # noqa: BLE001 - 留痕面零行为
            print(f"[coord_trace] warn 清单留痕异常（主流程不受影响）: "
                  f"{type(_ct_e).__name__}: {_ct_e}", flush=True)
        # [装配顺序结束] 诊断②/4.6 及后续为观察与契约面，
        #   不得在清单之后追加任何 system 尾插
        # ---- 临时诊断②----
        # 目的：A/B 判定——事实清单是否真进了本轮 messages（A=没注入，代码路径）
        # vs 注入了但 AI 无视（B=prompt 层）。head/tail 各 100 字符，换行转 ⏎ 单行可读；
        # pos=第几条/共几条（顺带验证「AI 生成前最后一条消息」设计声明）。
        # 扫 messages 而非直读 _fact：append 意外失效也能被日志当场揭穿。
        try:
            _fs_hits = [i for i, _m in enumerate(messages)
                        if isinstance(_m.get("content"), str)
                        and is_fact_sheet_head(_m["content"])]
            _fs_txt = messages[_fs_hits[-1]]["content"] if _fs_hits else ""
            _fs_head = _fs_txt[:100].replace(chr(10), "⏎")
            _fs_tail = _fs_txt[-100:].replace(chr(10), "⏎")
            print(f"[fact_sheet] session={session_id} round={round_no} ooc={is_ooc}\n"
                  f"  injected={bool(_fs_hits)} "
                  f"pos={(_fs_hits[-1] + 1) if _fs_hits else 0}/{len(messages)}\n"
                  f"  length={len(_fs_txt)}\n"
                  f"  head={_fs_head}\n"
                  f"  tail={_fs_tail}", flush=True)
        except Exception as _fs_e:   # 诊断行绝不阻塞主流程
            print(f"[fact_sheet] 诊断行异常（主流程不受影响）: {type(_fs_e).__name__}: {_fs_e}",
                  flush=True)
        # ---- 临时诊断----
        # 用户要求：state 层字符数 / 是否含 possessions / possessions 实际值。
        # 勘查已证：possessions 唯一注入面 = static 层角色卡行（本文件 L515-520 一带），
        # state 层【无】物品栏。故 static 层同款三要素一并打印（双侧对照，
        # 防 traits/era 断点同源教训——注入面遗漏导致误诊）。每轮一行，复现时看控制台。
        try:
            _actual_poss = _display_names(
                self.state, self._pc_core().get("possessions") or [])
            _static_txt = messages[0]["content"] if messages and messages[0].get("role") == "system" else ""
            _snap_txt = messages[1]["content"] if len(messages) > 1 and messages[1].get("role") == "system" else ""
            # 状态层段 = snapshot 中【状态层…】头到【场景层】之间（scene/tool/control 不混入）
            _state_seg = ""
            if "【状态层" in _snap_txt:
                _state_seg = _snap_txt.split("【状态层", 1)[1].split("【场景层】", 1)[0]
            _m_items = re.search(r"物品：[^\n]*", _static_txt)
            # items_line 恒 None（卡行移除的预期结果）——扩展打印事实清单
            # 在场性（尾插位在 messages 末尾，poss_diag 的观察位由 static 转向 messages）
            _fact_txt = messages[-1].get("content", "") if messages else ""
            _is_fact = is_fact_sheet_head(_fact_txt)
            print(f"[poss_diag] session={session_id} round={round_no} ooc={is_ooc} | "
                  # budget 值动态读 config——扩帽时打印值自动跟上。
                  f"static_len={len(_static_txt)} static_budget={config.CONTEXT_BUDGET['static']} "
                  f"items_line={_m_items.group(0) if _m_items else None} | "
                  f"state_len={len(_state_seg)} "
                  f"state_has_possessions={'物品：' in _state_seg or 'possessions' in _state_seg} | "
                  f"actual_possessions={_actual_poss!r} | "
                  f"fact_sheet={_is_fact} fact_len={len(_fact_txt) if _is_fact else 0}", flush=True)
        except Exception as _diag_e:   # 诊断行绝不阻塞主流程
            print(f"[poss_diag] 诊断行异常（主流程不受影响）: {type(_diag_e).__name__}: {_diag_e}",
                  flush=True)

        # ---- 4.6 认知契约相一----
        # 归属：认知契约归核心（跨实例共用机制——其他实例同走
        # __START__ 契约相一）；核心内整理零搬移，六常量留 engine/settings.py。
        # 开局轮拆两相。相一 = 手搭 mini messages（KP 身份核心 =
        # kp_general 首段 _kp_pre，不含模组数据、不走 assemble）+ 触发语
        # → stream_chat：delta 全程引擎内消化物理不到前端
        # （比「挡板覆盖」更强）；检出宣告 = 契约成立。兜底：未检出 →
        # 重试 1 次 → 仍失败 → 程序注入信号（用户放行：合成 assistant 消息，
        # 盲 AI 原则最小例外）——开局永不阻塞。 挡板在前端（全屏柔光遮罩，
        # 首个叙事 delta 无缝替换）；本段零 SSE 输出。API 级失败（LLMError 穿透
        # 重试上限）不在此兜底——API 死则相二必死，注入无意义，照常走既有错误
        # 路径（与现状开局失败语义一致）。
        _contract_src = "none"   # none / ai / injected（步 7 history type 标记消费）
        if is_start:
            _kp_pre_c, _ = self._split_kp_sections(
                self.assembler.load_prompt(kp_prompt_name()))
            _mini = []
            if _kp_pre_c:
                _mini.append({"role": "system", "content": _kp_pre_c})
            _mini.append({"role": "user", "content": config.CONTRACT_TRIGGER})
            for _c_att in range(config.CONTRACT_RETRIES + 1):
                _c_acc: list[str] = []
                _c_trunc = False
                _llm_calls += 1
                async for _c_ev in self.llm.stream_chat(
                        _mini, temperature=config.CONTRACT_TEMP,
                        max_tokens=config.CONTRACT_MAX_TOKENS):
                    if _c_ev["type"] == "delta":
                        _c_acc.append(_c_ev["text"])
                    elif _c_ev["type"] == "stream_reset":
                        _c_acc.clear()   # 同款纪律：重试残词整段作废禁拼接
                    elif _c_ev["type"] == "finish_truncated":
                        _c_trunc = True  # 截断态本次尝试不可信（保守判失败）
                if not _c_trunc and _contract_declared("".join(_c_acc)):
                    _contract_src = "ai"
                    break
                if _c_att < config.CONTRACT_RETRIES:
                    self.bus.trace("engine", "contract_retry",
                                   f"相一未检出宣告（norm={_contract_normalize(''.join(_c_acc))[:20]!r}）"
                                   f"→ 重试 {_c_att + 1}/{config.CONTRACT_RETRIES}")
            if _contract_src == "ai":
                self.bus.trace("engine", "contract_ai",
                               "相一 AI 宣告成立（自我锚定：AI 看到自己宣告过开演）")
            else:
                _contract_src = "injected"
                self.bus.trace("engine", "contract_injected",
                               "相一未宣告 → 程序注入信号（兜底，开局永不阻塞）")
            print(f"[contract] round={round_no} source={_contract_src}", flush=True)
            # 本轮 messages 面：交换追加在 messages 末位（事实清单之后）
            # ——AI 生成前最后看到的是自己的宣告 = 锚定最高注意力位。
            messages.append({"role": "user", "content": config.CONTRACT_TRIGGER})
            messages.append({"role": "assistant", "content": config.CONTRACT_SIGNAL})
        out.update(messages=messages, contract_src=_contract_src,
                   pc_name=_pc_name, fact_conflict=_fact_conflict,
                   llm_calls=_llm_calls, route_result=_route_result)

    # ======================================================
    # 主工具循环首个模型调用（工具义务 → tool_choice）
    # ======================================================
    def _main_stream(self, messages, tools, *, first_hop: bool):
        """取本轮工具义务并构造首个模型调用的流。

        · first_hop=True 且网关有义务 → 一次性取用工具名，传
          `tool_choice={"type": "function", "function": {"name": name}}`；
        · 无义务 / 非首个调用 → 逐字旧调用 `stream_chat(messages, tools)`
          （不传 tool_choice，请求体零变化）；
        · 不碰状态、不兜底、不改写工具结果；接口不支持强制时由 LLMClient
          既有错误路径抛 `LLMError`（不静默丢弃强制、不吞错），game_loop 的
          EngineError 分支回滚本轮生成期写入。
        """
        _required = self.gateway.take_required_tool() if first_hop else None
        if _required:
            return self.llm.stream_chat(
                messages, tools,
                tool_choice={"type": "function",
                             "function": {"name": _required}})
        return self.llm.stream_chat(messages, tools)

    # ======================================================
    # 主回合流程（SSE 事件流）+ S1 载体（COC_STAGE_PIPELINE=0 的逐字回退口）
    # ======================================================
    async def _process_round_s1(self, session_id: str, player_input: str,
                                mode: str = "", injected: bool = False) -> AsyncGenerator[dict, None]:
        """injected：本轮不是玩家说的话，而是引擎注入的一行
        系统事实（当前唯一来源＝`（骰点结果：…）请继续。`）。语义差异只有三处：
          ① 不做 `角色名：` 前缀、不做事实核查（输入不是玩家动作声明，
             不该被当成"凭空造物/冲突"审查，也省一轮 LLM 调用）；
          ② 存档 history 记 type=dice_result（回放层不显示成玩家发言）；
          ③ display.input 记空串（读档回放不出现一条"玩家说过这句话"的气泡）。
        其余注入/守卫/存档链与本轮普通轮完全同构（骰点结果作为 user 消息到 AI 眼前）。

        骰子交棒（COC_DICE_PAUSE=1）：本轮若调用 `coc__offer_dice`，工具跳后
        **本轮直接收尾**（不续写、不 await、不留 Future），存档后 SSE 发
        `check_request`；玩家掷骰经 POST /api/check/resolve 触发
        `check_resolve_roll` + `dice_resume_round`（结果注入下一轮）。"""
        llm_scope.set_current(self.llm)
        _round_txn = None
        _tp_on = tool_proposal.two_phase_enabled()
        try:
            is_start = (player_input == "__START__")
            _t0 = time.monotonic()          # 块四：每轮耗时埋点（anonymous_stats 授权门控）
            _llm_calls = 0                  # 块四：本轮 LLM 调用计数（主循环+重写+格式重写三处）
            if state_access.audit_enabled():
                state_access.take_owner_audit()
            # OOC 落地：// 开头（且非单独 "//"）= 场外发言。
            # strip 容忍 API 直调前导空白；"//" 单独成行按普通输入走。
            _ooc_in = player_input.strip()
            is_ooc = (not is_start) and _is_ooc_input(_ooc_in)
            # ---- 1. 恢复会话 ----
            sess = self._load_session(session_id)
            _events, _handled = await self._prepare_round_stages(
                session_id, sess, injected, player_input)
            for _e in _events:
                yield _e
            if _handled:
                return
            # 前端当前模式回传（合法且变化时写地基；幂等，变更由下一轮存盘落 meta.mode）
            if mode in ("classic", "immersive") and \
                    self.state.get_data("world_foundation", "display_mode", "classic") != mode:
                self.state.write_foundation("display_mode", mode, source="mode_switch")
            if self._test_channel is not None:
                _evs = self._test_channel.intercept(
                    session_id, _ooc_in, int(sess["meta"].get("round", 0)),
                    self.state, self.rules, self.state_summary)
                if _evs is not None:
                    for _e in _evs:
                        yield _e
                    return
            # 本轮在副本上累积 history；只在轮末成功收尾时随 _save_session 落盘，
            # 中途异常/错误不污染已存 history（错误内容不入 history）。
            history: list = list(sess.get("history") or [])
            display_log: list = sess.get("display", [])  # 每轮展示记录（供读档回放）
            round_no = int(sess["meta"].get("round", 0)) + 1
            self.state.set_round(round_no)
            self.bus.round_no = round_no
            _intent_open = self.gateway.begin_round(
                session_id=session_id, round_no=round_no)
            if _intent_open.get("expired"):
                self.bus.trace("engine", "tool_intent_expired",
                               f"round={round_no} 换轮清理旧 deferred="
                               f"{_intent_open.get('expired')}")
            # 工具两阶段 P1：轮初创建提案作用域（开关关态不创建、零行为）
            if _tp_on:
                self.gateway.begin_proposal_scope(
                    session_id=session_id, round_no=round_no, state=self.state)
            # Phase5b：本轮唯一 scope 按轮清空（有提案时轮内按需创建；
            # two-phase 开态复用 gateway 的同一 scope）。
            self._round_scope = None
            self._last_round_commit_report = None
            self._location_scope = None
            self._last_location_commit_report = None
            self._last_time_schema_report = None
            self._last_time_commit_report = None
            self._last_phase6_reports = []
            self._last_phase7_reports = []
            # 旧 entity_scan 专用 scope 字段仅保留兼容复位（不再创建/独立提交）。
            self._entity_scan_scope = None
            self._entity_scan_commit_attempted = False
            self._last_entity_scan_report = None
            self._last_entity_scan_commit_report = None
            _sc_on = bool(
                self._strict_commit is not None
                and self._strict_commit.enabled()
                and self._dice_offer is not None
                and not is_ooc)
            if _sc_on:
                self._strict_commit.begin(self.state, round_no)
                self._strict_commit.drop_stale(self.state, pending=None,
                                               trace=self.bus.trace)
            # content 采样日志定位
            set_sample_context(session_id, round_no)
            self.bus.trace("engine", "round_start", f"round={round_no} input={player_input[:50]}")
            # bugfix-Mock静默接管：轮始黑窗口打印玩家输入原文 + mock 状态
            #（排障锚点：若再出现“AI 无视玩家输入”，先看此行确认输入是否进入链路）
            print(f"[round_start] session={session_id} round={round_no} mock={mock_enabled()} "
                  f"ooc={is_ooc} player_input={player_input[:100]!r}")
            _n_rounds = sum(1 for _m in history if _m.get("role") == "assistant")
            _tail = " ".join(
                (_m.get("role", "?") + ("/" + _m["type"] if _m.get("type") else ""))
                for _m in history[-10:]) or "（空）"
            print(f"[history] session={session_id} round={round_no} 轮数={_n_rounds} "
                  f"最近5轮 {_tail}", flush=True)
            yield {"type": "status",
                   "text": self.messages_text["status_round_preparing"].format(round_no=round_no)}

            # ---- 2. 上下文重置 + 主干注入 ----
            self.assembler.reset_round()
            self.bus.pending_structured_requests = []
            _round_messages = self._build_round_messages(
                is_ooc, round_no, player_input=player_input)
            self.bus.trace("engine", "stage_s2_active",
                           f"round={round_no} ooc={is_ooc} entries={len(_round_messages)}")

            # ---- 2.5 pre_inject 阶段钩子（/：步 2 注入集完成后遍历调用；
            # 实例可挂额外注入/改写；核心注入集本体硬编码不动）----
            _ctx = HookContext(
                state=self.state, rules=self.rules, gateway=self.gateway,
                llm=self.llm, bus=self.bus,
                services={"reviewer": self.reviewer, "fact_checker": self.fact_checker,
                          "retcon": self.retcon, "screenwriter": self.screenwriter},
                fact_sheet_builder=self._fact_sheet_builder,
                session_id=session_id, saves_dir=self.sessions.saves_dir,
                player_input=player_input, round_no=round_no,
                is_ooc=is_ooc, is_start=is_start,
                messages_text=self.messages_text)
            async for _ev in self._run_stage_hooks("pre_inject", _ctx):
                yield _ev

            if not is_ooc:
                await self._run_player_input_hooks(
                    session_id, round_no, player_input)

            # ---- 2.6 询问证据包（仅询问轮；prompt 组装前，不覆盖既有回忆注入）----
            # 位置：模块 on_player_input（含 recall_contract）之后、
            # _inject_facts_and_contract（内部 assembler.assemble）之前。
            # 证据块注入 static priority=1；recall_contract 仍按其原层/原优先级
            # 注入，二者并存（不覆盖/不替换）。关态/非询问轮返回 query=False，
            # 不 import、不注入、不产生任何行为。
            _qe_info = {"query": False, "items": []}
            if not is_ooc and not is_start and not injected:
                _qe_info = _maybe_inject_query_evidence(
                    self.state, player_input, round_no,
                    history=history,
                    display=sess.get("display") or [],
                    assembler=self.assembler,
                    trace=self.bus.trace)

            _s3_out: dict = {}
            async for _ev in self._inject_facts_and_contract(
                    session_id, player_input, history,
                    is_ooc=is_ooc, is_start=is_start, injected=injected,
                    round_no=round_no, llm_calls=_llm_calls, out=_s3_out):
                yield _ev
            messages = _s3_out["messages"]
            _contract_src = _s3_out["contract_src"]
            _pc_name = _s3_out["pc_name"]
            _fact_conflict = _s3_out["fact_conflict"]
            _llm_calls = _s3_out["llm_calls"]
            # 路由接 dice 交棒门控：消费 3.91 已算出的本轮路由结果（开关 0 时为空
            # 字典，门恒放行；不第二次调路由）——回检/标记交棒两处门共用。
            _route_result = _s3_out.get("route_result") or {}
            self.bus.trace("engine", "stage_s3_active",
                           f"round={round_no} ooc={is_ooc} start={is_start} "
                           f"conflict={_fact_conflict} contract={_contract_src} "
                           f"messages={len(messages)}")
            tools = self.kp_tools()
            # KP_READONLY=1 时写工具对 KP 不可见（菜单剔除；工具
            # 循环再拦一次，防模型按旧习惯点名调用——注册表不动，程序侧对账轮
            # kp_reconcile 仍按白名单直调 gateway）。开关缺省 0 → 零行为。
            _kp_ro_hidden = self.kp_hidden_tools()
            if _kp_ro_hidden:
                self.bus.trace("engine", "kp_readonly_tools",
                               f"round={round_no} KP 写工具退场：菜单 "
                               f"{len(self.gateway.openai_tools())}→{len(tools)}"
                               f"（隐藏 {'、'.join(_kp_ro_hidden)}）")
            # COC_DICE_PAUSE=1 时两件直检工具
            # 对 KP 不可见（菜单剔除；交棒是唯一检定入口）。注册表不动，程序侧
            # 对账/回检/门禁仍按 gateway.execute 直调。=0 → 零行为。
            _kp_pause_hidden = self.kp_dice_hidden_tools()
            if _kp_pause_hidden:
                self.bus.trace("engine", "coc_dice_pause_tools",
                               f"round={round_no} 暂停模式直检工具退场：KP 菜单 "
                               f"{len(tools)} 件（隐藏 {'、'.join(_kp_pause_hidden)}）")
            # 严格提交：生成阶段客户端唯一可见的占位（整段正文不外发；定稿+对账后
            # 在步 7 前一次性提交）。OOC 轮不生效（_sc_on=False）。
            if _sc_on:
                yield {"type": "status",
                       "text": self.messages_text["status_strict_committing"]}

            round_text = ""
            tool_log: list[dict] = []
            # --- 段级缓冲状态（轮级，跨工具跳持续）---
            _seg_on = bool(config.SEGMENT_GUARD_ENABLED and config.CHECK_DISCIPLINE_ENABLED)
            _seg_stats = {"rw": 0, "llm": 0}          # 段级重写次数 / LLM 调用（轮末并入观测计数）
            _seg_buf: list = []                       # 未推缓冲 [(chunk, 到达时刻)]
            _seg_chars = 0
            _seg_pushed: list = []                    # 已推屏文本（重写 v2 推送记录）
            _seg_decided = False                      # 轮首 // 前缀判定完成？
            _seg_ooc = False                          # AI // 回应整轮豁免
            _seg_pre = ""                             # // 前缀预判缓冲（前 2 个非空白字符）
            _mk_on = bool(
                self._dice_offer is not None and not is_ooc
                and getattr(self._dice_offer, "marker_enabled", lambda: False)())
            _mk_marker = getattr(self._dice_offer, "MARKER", "") if _mk_on else ""
            _mk_hold_chars = max(0, int(getattr(self._dice_offer, "MARKER_HOLD", 0))) if _mk_on else 0
            _mk_hold = ""
            _marker_hit = False
            _marker_ooc = False        # 命中形态：True=OOC（//），False=LEGACY 裸标记
            _marker_pre_len = 0        # 命中时已放行的叙事字数（观测）
            _marker_raw_len = 0        # 命中时模型原始输出字数（截断丢弃量 = raw - pre）
            _marker_trim = 0           # 句界裁齐丢掉的半句字数（观测）
            _resume_marker_retry_done = False  # injected 续写轮 marker-only 已重试一次
            _resume_marker_only_failed = False  # 重试后仍无叙事 → 失败，不触发新交棒
            _main_marker_retry_done = False    # 主轮 marker-only/空叙事已重试一次
            _main_marker_only_failed = False   # 主轮重试后仍无叙事 → 失败，不触发交棒
            # 交棒改造：标记带参 + 四步程序兜底（开关 DICE_MARKER_PARAMS）。
            # _mk_prog_on 只管“交棒参数是否由程序定”（标记/回检两路共用）；
            # _mk_param_on 还要标记扫描本身在跑，才需要采集标记行尾部参数。
            _mk_prog_on = bool(
                self._dice_offer is not None
                and getattr(self._dice_offer, "marker_params_enabled", lambda: False)())
            _mk_param_on = bool(_mk_on and _mk_prog_on)
            _marker_tail = ""          # 标记行内四字核心之后的原文（① 带参解析用）
            _rc_on = bool(
                self._dice_offer is not None and not is_ooc and not _sc_on
                and getattr(self._dice_offer, "recheck_enabled", lambda: False)())
            _rc_ending = ""            # 回检判定 ending（dice|normal，原值）
            _rc_dice = False           # ending=dice（本轮该弹骰子）
            _rc_effective = False      # 实际裁断（结果段/交棒句句首定位到）
            _rc_cut_mode = ""          # "result" | "handoff" | ""
            _rc_verdict = None         # 回检判定（parse_recheck 返回值）
            _rc_calls = 0              # 回检 LLM 调用数（并入 _llm_calls）
            _rc_draft = ""             # 第一轮原始草稿（观测；不外发/不入档）
            _rc_keep = 0
            _rc_drop = 0
            _rc_why = ""
            _rc_truncated = False      # 第一轮流被截断（尾部残词不可信）
            _rc_done = False           # 是否已定稿上屏（防工具循环耗尽漏定稿）
            _rc_draft_ms = 0.0         # 草稿生成耗时（最后一次 delta 到达 - 本轮起算）
            _rc_recheck_ms = 0.0
            _rc_cut_ms = 0.0

            def _seg_text() -> str:
                return "".join(t for t, _ in _seg_buf)

            def _seg_find_cut(text: str):
                """切点 = 最后一个"未闭合括号外"句末标点之后（句末标点在未闭合
                括号内不算切点——拦截必要条件）。返回切点后沿索引，无可用切点
                返回 None。检测视野不受切分边界缩小（切点只决定推送时机，
                每次检查对象 = 缓冲全量）。"""
                _depth: list = []
                _cut = None
                for _i, _ch in enumerate(text):
                    if _ch in _SEG_BRACKET_PAIRS:
                        _depth.append(_SEG_BRACKET_PAIRS[_ch])
                    elif _depth and _ch == _depth[-1]:
                        _depth.pop()
                    elif not _depth and _ch in config.SEGMENT_SENTENCE_ENDINGS:
                        _cut = _i + 1
                return _cut

            def _seg_ready() -> bool:
                """阈值触发判定（累积 ≥80 字 且 遇句末标点）。"""
                return (_seg_chars >= config.SEGMENT_THRESHOLD_CHARS
                        and _seg_find_cut(_seg_text()) is not None)

            def _seg_hits(text: str) -> bool:
                """段级命中判定：格式违规（全量行扫）∨ H 级词。
                W 级不对齐拦截——轮末敏感词的 W 级仅 trace 不重写，段级同口径：
                "隐藏指令"类语义短语在追问语境高发，
                段级拦 W 会造成追问体验劣化。"""
                if detect_format_violation(text):
                    return True
                # 段级 H 级词表经 Engine guard_lexicon 注入（构造期
                # 快照——核心侧零 config 实例读；缺省链拼机制词表+26 名=COC 全词表）
                return any(h["category"] == "hard"
                           for h in scan_sensitive_words(
                               text, hard_modules=self._guard_lexicon))

            async def _seg_release():
                """闸门放行：按原 chunk 边界连发，chunk 间按原到达间隔 sleep
                （钳帽 SEGMENT_GATE_MAX_GAP）——打字机感基本不变，LLM 流领先推送约一个段。
                放行即出队（单向前移窗口，不重发已推内容）。"""
                nonlocal _seg_buf, _seg_chars, _hop_pushed_len
                _prev = _seg_buf[0][1] if _seg_buf else 0.0
                for _t, _ts in _seg_buf:
                    _gap = _ts - _prev
                    _prev = _ts
                    if _gap > 0.02:
                        await asyncio.sleep(min(_gap, config.SEGMENT_GATE_MAX_GAP))
                    _seg_pushed.append(_t)
                    _hop_pushed_len += len(_t)   # 本跳已推面计数
                    yield {"type": "delta", "text": _t}
                _seg_buf, _seg_chars = [], 0

            async def _seg_check_push():
                """缓冲全量过守卫（detect_format_violation + scan_sensitive_words
                经 _seg_hits 以 H 级口径对齐轮末）→ 通过 = 放行；命中 = 【整轮重写循环】
                （复用记录一致原则 + 5.6 重写结构——同 status
                事件型 / 警示语主体 / rewrite_limit 上限 / 零工具开放 / messages.append
                先例，不新开分支）；耗尽 = 丢弃 + 兜底句。
                新增：守卫前置双版草稿去重检查——
                缓冲首句与已推送内容近似复述 = AI 同轮自重写 → 整轮丢弃旧草稿（replace
                scope=round 清屏 + round_text 重置为新内容），只保留最终定稿推送。
                整轮重写语义：命中缓冲先隔离为 _bad（永不
                推送——玩家从未见过）；重写输入 = 本轮 round_text 全文（含已推干净前缀 P
                与命中段 v1）+ 命中片段定位，主对话流重调（语感样本兜底）；产物过守卫 →
                通过 = 推 v2（闸门节奏）+ round_text = v2 整体替换（Ⅰ替换原味）——
                history/display 与屏面从此以 v2 为准（记录一致：分叉消除，下轮 KP 基于
                干净整轮续写不错位）；耗尽/空响应 = round_text 剔命中段（截断回 _anchor）
                + 兜底——history 不留违规原文（屏面所见即所存）。
                屏面形态登记：已推前缀 P 在重写通过时先 replace
                scope=round 清屏，再把 v2 按闸门节奏整段重推 → 屏面 = v2 = round_text
                （玩家看到"重述整轮"：status "KP 重新整理思绪…" 软化；低频 + 真人 KP
                "重新捋一下"同构，跑批观察项）。此前不清屏 → 屏面 = P + v2 双写
                原流后续 delta 照常入缓冲走同一管道（递归守卫，
                rewrite_limit 保证总量），流尾统一检测。
                轮末 5.5/5.6 的语义（v2 不 yield）原样保留不动。"""
                nonlocal _seg_buf, _seg_chars, round_text, _hop_pushed_len
                _text = _seg_text()
                if not _text.strip():
                    _seg_buf, _seg_chars = [], 0
                    return
                if round_text.endswith(_text):
                    _dup_old = round_text[:len(round_text) - len(_text)]
                    if _dup_old.strip() and _detect_self_rewrite(_text, _dup_old):
                        if getattr(config, "SEGMENT_ECHO_GUARD", True):
                            _cut = _detect_echo_truncate(_text, _dup_old)
                            if _cut > 0:
                                _seg_stats["rw"] += 1
                                _tail = _text[_cut:]
                                self.bus.trace("engine", "hop_echo_truncate",
                                               f"回声截断：复读前缀 {_cut} 字不上屏"
                                               f"（余量 {len(_tail)} 字回缓冲续走·"
                                               f"round={round_no}）")
                                round_text = (round_text[:len(round_text)
                                                          - len(_text)] + _tail)
                                _seg_buf = ([(_tail, time.monotonic())]
                                            if _tail else [])
                                _seg_chars = len(_tail)
                                return          # 余量随后续 delta 累积续检
                        _seg_stats["rw"] += 1
                        self.bus.trace("engine", "dup_draft_drop",
                                       f"AI 同轮自重写：整轮丢弃旧草稿 {len(_dup_old)} 字，"
                                       f"只保留新定稿（round={round_no} "
                                       f"旧草稿尾={_dup_old[-60:]}）")
                        yield {"type": "status",
                               "text": self.messages_text["status_rewrite_thinking"]}
                        yield {"type": "replace", "text": "", "scope": "round"}
                        _seg_pushed.clear()      # 纯记账（无逻辑消费方），随屏面语义清零
                        _hop_pushed_len = 0      # 本跳已推面随整轮清零（新定稿重新计数）
                        round_text = _text       # 新定稿成为本轮记录起点（后续 delta 续接）
                if not _seg_hits(_text):
                    async for _de in _seg_release():
                        yield _de
                    return
                # 命中 → 整轮重写循环（上限复用 TUNABLE format_discipline.rewrite_limit）
                _limit = config.TUNABLE["format_discipline"]["rewrite_limit"]
                _bad = _text
                _anchor = len(round_text) - len(_bad) if round_text.endswith(_bad) else None
                if _anchor is None:
                    self.bus.trace("engine", "warn",
                                   f"段级守卫：记录锚失准（缓冲与 round_text 不同步），"
                                   f"记录面不修正（round={round_no}）")
                _seg_buf, _seg_chars = [], 0      # 命中缓冲隔离：只留作 _bad 引用，永不推屏
                _rw_llm = self.llm.fork() if hasattr(self.llm, "fork") else self.llm
                for _rw in range(1, _limit + 1):
                    _seg_stats["rw"] += 1
                    yield {"type": "status",
                           "text": self.messages_text["status_rewrite_thinking"]}
                    messages.append({"role": "user",
                                     "content": self.messages_text["format_rewrite_warn"]
                                     + self.messages_text["seg_rewrite_round"].format(
                                         full=round_text.strip(), bad=_bad)})
                    _sub = _rw_llm.stream_chat(messages, [])   # 同款：零工具开放
                    _seg_stats["llm"] += 1
                    async for _ev2 in _sub:
                        # 重试重置/截断收尾在重写子流同构生效
                        if _ev2["type"] == "stream_reset":
                            _seg_buf, _seg_chars = [], 0   # 重试：已积累 v2 残片作废（残词拼接防线）
                            continue
                        if _ev2["type"] == "finish_truncated":
                            _tc = _seg_find_cut(_seg_text())   # 截断：句界裁齐（无句界=全残词清空）
                            if _tc is not None:
                                _kept = _seg_text()[:_tc]
                                _seg_buf, _seg_chars = [(_kept, time.monotonic())], len(_kept)
                            else:
                                _seg_buf, _seg_chars = [], 0
                            continue
                        if _ev2["type"] != "delta":
                            continue      # 重写流零工具；finish 事件忽略（5.6 L996 先例）
                        # 产物不流式入 round_text（与续写分野）：通过后整体替换
                        _seg_buf.append((_ev2["text"], time.monotonic()))
                        _seg_chars += len(_ev2["text"])
                    _text = _seg_text()
                    if not _text.strip():
                        # 空响应防御（5.6 先例）：记录面同步修正（剔命中段，与屏面停在 P 一致）
                        if _anchor is not None:
                            round_text = round_text[:_anchor]
                        return
                    if not _seg_hits(_text):
                        if _hop_pushed_len > 0 or _seg_pushed:
                            yield {"type": "replace", "text": "", "scope": "round"}
                            _hop_pushed_len = 0    # 屏面已清：已推面计数随 v2 重新起算
                            _seg_pushed.clear()    # 纯记账：已推记录随 v2 重新记录
                        async for _de in _seg_release():
                            yield _de
                        round_text = _text
                        return
                    if _rw < _limit:
                        _bad = _text                 # 仍命中 → 额度内以最新产物为问题片段重写
                        _seg_buf, _seg_chars = [], 0
                _fin = "格式标记" if detect_format_violation(_text) else "敏感词"
                self.bus.trace("engine", "warn",
                               f"段级守卫：{_fin} {_limit} 次整轮重写后仍命中，已丢弃并兜底"
                               f"（round={round_no} 玩家输入={player_input[:50]} "
                               f"命中片段={_text[:80]}）")
                _seg_buf, _seg_chars = [], 0
                _seg_pushed.append(config.SEGMENT_FALLBACK_TEXT)
                yield {"type": "delta", "text": config.SEGMENT_FALLBACK_TEXT}
                if _anchor is not None:
                    round_text = round_text[:_anchor] + config.SEGMENT_FALLBACK_TEXT

            _mk_finder = getattr(self._dice_offer, "find_marker", None) if _mk_on else None
            _mk_hold_fn = getattr(self._dice_offer, "marker_hold_len", None) if _mk_on else None

            def _mk_feed(txt: str) -> str:
                """一段 delta 过标记扫描：返回可放行文本；命中时只返回标记前文本。"""
                nonlocal _mk_hold, _marker_hit, _marker_ooc
                nonlocal _marker_pre_len, _marker_raw_len, _marker_tail
                if not _mk_marker:
                    return txt
                if _marker_hit:
                    return ""
                _buf = _mk_hold + txt
                _hit = _mk_finder(_buf) if _mk_finder is not None else None
                if _hit is None and _mk_finder is None:
                    _idx = _buf.find(_mk_marker)
                    if _idx >= 0:
                        _hit = {"start": _idx, "end": _idx + len(_mk_marker),
                                "ooc": True, "form": _mk_marker}
                if _hit is not None:
                    _marker_hit = True
                    _marker_ooc = bool(_hit.get("ooc"))
                    _marker_pre_len = int(_hit.get("start") or 0)
                    _marker_raw_len = len(getattr(self.llm, "assistant_text", "") or "")
                    # 标记行尾部（带参）当场留下：params 常与标记同 chunk 到达
                    _marker_tail = _buf[int(_hit.get("end") or 0):]
                    _mk_hold = ""
                    return _buf[:_marker_pre_len]
                _keep = _mk_hold_chars
                if _mk_hold_fn is not None:
                    # 动态窗口：普通叙事 3 字；尾部是 `//`/`／／`/单斜线或
                    # 四字核心前缀时从斜线起多扣，保证 OOC 形态不被降级。
                    _keep = max(_keep, int(_mk_hold_fn(_buf)))
                if len(_buf) > _keep:
                    _mk_hold = _buf[-_keep:] if _keep else ""
                    return _buf[:-_keep] if _keep else _buf
                _mk_hold = _buf
                return ""

            async def _mk_filter(src):
                """包在 LLM 流外面：delta 先过标记扫描；finish_* 前放行 holdback 尾巴；
                流被我们提前放弃时负责关闭底层流（llm_client 的 finally 依赖消费方 break）。

                交棒改造（开关 DICE_MARKER_PARAMS=1）：标记命中后**不立刻
                断流**，而是在同一条流上继续吃剩余 delta，只为补齐标记行参数
                （`//骰子给你 <技能> <难度>`）——不上屏、不写 history/display、
                不碰 round_text；遇换行或 64 字即停。关态（缺省）走原来“命中即 return”，
                流式时序与现状逐字一致。
                """
                nonlocal _mk_hold, _marker_hit, _marker_ooc, _marker_pre_len, _marker_raw_len
                nonlocal _marker_tail
                _mk_drain = False     # 本次标记命中后是否在同流补参数
                try:
                    async for _ev in src:
                        _t = _ev.get("type")
                        if _mk_drain:
                            if _t != "delta":
                                return
                            _marker_tail += str(_ev.get("text") or "")
                            if "\n" in _marker_tail or len(_marker_tail) > 64:
                                return
                            continue
                        if _t == "delta":
                            _safe = _mk_feed(_ev["text"])
                            if _safe:
                                yield {"type": "delta", "text": _safe}
                            if _marker_hit:
                                if _mk_param_on:
                                    _mk_drain = True
                                    continue
                                return
                        elif _t in ("finish_stop", "finish_tool_calls", "finish_truncated"):
                            # 流尾放行 holdback 前再过一次扫描：标记恰好完整落在
                            # 尾巴里时也要截断（否则 finish 事件前的最后一段会漏）。
                            _tail, _mk_hold = _mk_hold, ""
                            if _tail:
                                _hit_tail = (_mk_finder(_tail)
                                             if _mk_finder is not None else None)
                                if _hit_tail is not None:
                                    _marker_hit = True
                                    _marker_ooc = bool(_hit_tail.get("ooc"))
                                    _marker_pre_len = int(_hit_tail.get("start") or 0)
                                    _marker_raw_len = len(
                                        getattr(self.llm, "assistant_text", "") or "")
                                    _marker_tail = _tail[int(_hit_tail.get("end") or 0):]
                                    _safe_tail = _tail[:_marker_pre_len]
                                    if _safe_tail:
                                        yield {"type": "delta", "text": _safe_tail}
                                    return
                                yield {"type": "delta", "text": _tail}
                            yield _ev
                        else:
                            if _t == "stream_reset":
                                _mk_hold = ""
                            yield _ev
                    # 流自然结束（测试替身/少数后端不 yield finish_*）也要放行
                    # holdback，否则尾巴会被 holdback 永久扣住。
                    _tail_end, _mk_hold = _mk_hold, ""
                    if _tail_end:
                        _hit_end = (_mk_finder(_tail_end)
                                    if _mk_finder is not None else None)
                        if _hit_end is not None:
                            _marker_hit = True
                            _marker_ooc = bool(_hit_end.get("ooc"))
                            _marker_pre_len = int(_hit_end.get("start") or 0)
                            _marker_raw_len = len(
                                getattr(self.llm, "assistant_text", "") or "")
                            _marker_tail = _tail_end[int(_hit_end.get("end") or 0):]
                            _safe_end = _tail_end[:_marker_pre_len]
                            if _safe_end:
                                yield {"type": "delta", "text": _safe_end}
                            return
                        yield {"type": "delta", "text": _tail_end}
                finally:
                    _aclose = getattr(src, "aclose", None)
                    if _aclose is not None:
                        try:
                            await _aclose()
                        except Exception:
                            pass

            async def _rc_finalize():
                """回检定稿：裁断 → 唯一上屏点 → 交棒落档依据（v2：切在结果段之前）。

                不变量：
                  · result_start_quote 可定位 → 切在结果段第一句的**句首**（结果段及
                    之后全部丢弃，含模型自己写的结果），**从不 yield**；
                  · 否则 ending=dice 且 cut_quote 可定位 → 切在交棒句**句首**；
                  · 否则 ending=normal → 不切，草稿原样上屏；
                  · 判断文本（回检 JSON）不进 round_text / history / display / SSE；
                  · 上屏仍走段级守卫 + 闸门（`_seg_check_push`），守卫/记录一致性零改。
                """
                nonlocal round_text, _rc_ending, _rc_dice, _rc_effective
                nonlocal _rc_cut_mode, _rc_verdict
                nonlocal _rc_draft, _rc_keep, _rc_drop, _rc_why, _rc_calls
                nonlocal _rc_recheck_ms, _rc_cut_ms
                nonlocal _seg_buf, _seg_chars, _seg_decided, _seg_ooc, _rc_done
                _rc_draft = round_text
                _t_cut0 = time.monotonic()
                _keep = _rc_draft
                _why = "no_cut"
                _v = None
                if _is_ooc_reply(_rc_draft):
                    # 场外回应（// 开头）：不推进剧情、不触发检定 → 不判交棒，原样上屏
                    _seg_ooc, _seg_decided = True, True
                    _why = "ooc_reply"
                elif _is_resolved_continuation(player_input):
                    # 已结算续写轮（输入＝引擎注入的「（骰点结果：…）」）：结果已由
                    # 程序结算，本轮只是从结果往下写 → 回检不得把续写当结果段二次
                    # 裁断；草稿原样保留，不调回检（依据：分工原则 / AI 判断权保留）。
                    _why = "resolved_continuation"
                else:
                    # A1.5 · 接口 AI 只观测（草稿确定后、回检前）：只把事件数量/类型/
                    # span 记进 bus.trace，不切文本、不改 verdict、不写状态、不进
                    # history/SSE；异常一律吞掉（依据：分工原则——只标记不裁断；
                    # 开关法——生产路径不依赖本模块时行为逐字不变；剃刀——不建状态、
                    # 不产叙事；有序度——观测失败不影响本轮）。
                    try:
                        from engine import interface_ai as _iface_obs
                        _obs_pending = None
                        try:
                            if self._dice_offer is not None:
                                _obs_pending = self._dice_offer.pending(self.state)
                        except Exception:
                            _obs_pending = None
                        _obs_events = _iface_obs.inspect(
                            _rc_draft, pending_check=_obs_pending)
                        self.bus.trace("interface_ai", "interface_ai_observe",
                                       json.dumps({
                                           "n": len(_obs_events),
                                           "types": [e.type for e in _obs_events],
                                           "spans": [e.source_span for e in _obs_events],
                                           "draft_len": len(_rc_draft),
                                           "pending": bool(_obs_pending),
                                       }, ensure_ascii=False))
                    except Exception:
                        pass
                    # 路由接 dice 交棒门控（INTENT_ROUTER）：INTENT_ROUTER=1 且本轮
                    # 路由仅 meta/narrative/unknown → 不调回检（跳过交棒）并 trace
                    # skipped；其他模式照常；开关 0 不调路由、门恒放行（旧路径不变）。
                    if _intent_route_dice_gate(
                            _route_result, round_no, trace=self.bus.trace):
                        _v, _rc_calls, _rc_recheck_ms = await self._recheck_round(
                            session_id, round_no, player_input, _rc_draft)
                        _rc_verdict = _v
                        if _v is not None:
                            _rc_ending = str(_v.get("ending") or "")
                            _rc_dice = bool(_v.get("dice"))
                            if _v.get("effective"):
                                _c = int((_v.get("cut") or {}).get("cut") or 0)
                                _keep = _rc_draft[:_c]
                                _rc_effective = True
                                _rc_cut_mode = str(_v.get("mode") or "")
                                _why = ("result_cut" if _rc_cut_mode == "result"
                                        else "handoff_cut")
                                if _v.get("contradiction"):
                                    _why += "+ending_normal_contradiction"
                            else:
                                _why = "recheck_uncut:" + str(_v.get("reason") or "")
                    else:
                        _why = "intent_router_skip"
                # 安全网（与标记协议共用）：草稿里若还留着旧标记（模型自写 / 回检不可用），
                # 一律截在标记前并按句界收尾——标记永不上屏，回检失效也不漏交棒残句。
                if not _rc_effective and _keep:
                    _strip_m = ((getattr(self._dice_offer, "MARKER_ALL", None)
                                 or getattr(self._dice_offer, "MARKER", ""))
                                if self._dice_offer is not None else "")
                    _st, _sd = _marker_strip_tail(_keep, _strip_m)
                    if _sd:
                        _keep = _st
                        _why += "+marker_fallback"
                if _rc_truncated and _keep == _rc_draft:
                    # 流被截断且没有交棒切点：按句界收尾（不留半句；无句界=整段丢）
                    _tc = _seg_find_cut(_keep)
                    _keep = _keep[:_tc] if _tc else ""
                    _why += "+truncated_trim"
                round_text = _keep
                _rc_keep, _rc_drop = len(_keep), max(0, len(_rc_draft) - len(_keep))
                _rc_cut_ms = max(0.0, time.monotonic() - _t_cut0 - _rc_recheck_ms)
                _cinfo = (_v.get("cut") or {}) if _v else {}
                _rinfo = (_v.get("result_cut") or {}) if _v else {}
                _hinfo = (_v.get("handoff_cut") or {}) if _v else {}
                self.bus.trace("engine", "dice_recheck", json.dumps({
                    "ending": _rc_ending, "dice": _rc_dice,
                    "effective": _rc_effective, "mode": _rc_cut_mode,
                    "why": _why,
                    "result_quote_found": bool(_rinfo.get("found")),
                    "cut_quote_found": bool(_hinfo.get("found")),
                    "quote_found": bool(_cinfo.get("found")),
                    "match": _cinfo.get("match", ""),
                    "no_end": bool(_cinfo.get("no_end")),
                    "backed_off": bool(_cinfo.get("backed_off")),
                    "backoff_reason": str(_cinfo.get("backoff_reason") or ""),
                    "quote_len": ((int(_cinfo.get("quote_end", 0))
                                   - int(_cinfo.get("quote_start", 0)))
                                  if _cinfo.get("found") else 0),
                    "draft_len": len(_rc_draft), "keep_len": _rc_keep,
                    "drop_len": _rc_drop,
                    "draft_ms": round(_rc_draft_ms, 1),
                    "recheck_ms": round(_rc_recheck_ms * 1000, 1),
                    "cut_ms": round(_rc_cut_ms * 1000, 1),
                    "calls": _rc_calls, "json_ok": bool(_v and _v.get("ok")),
                    "params_ok": bool(_v and _v.get("params")),
                    "contradiction": bool(_v and _v.get("contradiction")),
                    "reason": str((_v or {}).get("reason") or ""),
                }, ensure_ascii=False))
                if _rc_dice and _rc_effective and self._dice_offer is not None:
                    self._dice_offer.note_handoff(self.state, round_no)
                _rc_done = True      # 定稿已发生（工具循环耗尽兜底据此跳过）
                if _keep and ((not _seg_on) or _seg_ooc):
                    # 段级守卫关闭 / OOC 回应豁免：与既有口径同——定稿文本直通上屏
                    for _ck in _seg_chunks(_keep):
                        yield {"type": "delta", "text": _ck}
                    return
                # 唯一上屏点：定稿文本一次性进段级缓冲（守卫/闸门/记录一致性零改）
                _seg_buf, _seg_chars = [], 0
                _base_ts = time.monotonic()
                for _i, _ck in enumerate(_seg_chunks(_keep) if _keep else []):
                    _seg_buf.append((_ck, _base_ts + _i * 0.03))
                    _seg_chars += len(_ck)
                _seg_decided = True
                if _seg_buf:
                    async for _de in _seg_check_push():
                        yield _de

            # 骰子交棒记录：本轮若有工具把骰子交给玩家 → 非 None，
            # 工具跳后本轮即收尾；None = 普通轮（零行为变化）。
            _dice_offer_rec = None
            # 严格提交：工具卡缓冲（生成期不推；定稿时随提交/收尾发）。
            # 关态（_sc_on=False）此表恒空，工具卡走原直推路径（逐字节等价）。
            _sc_tool_buf: list = []
            _rc_t_first = 0.0       # 草稿首字节起算（回检协议的延迟测量锚）
            # 轮级状态事务：生成期（工具循环 + strict 对账工具写入）的 state
            # 写入原子边界。快照在此刻取（strict begin/旧 draft 清理/前置钩子
            # 都已结束，属于非生成期状态，回滚不能误伤）；成功保存会话后提交，
            # strict 冲突/暂存或失败异常回滚生成期写入。
            _round_txn = RoundStateTransaction(self.state)
            for _loop in range(MAX_TOOL_LOOP):
                if _rc_on and not _rc_t_first:
                    _rc_t_first = time.monotonic()
                stream_gen = self._main_stream(messages, tools,
                                               first_hop=(_loop == 0))
                _llm_calls += 1
                tool_calls: list[dict] = []
                _attempt_len = 0
                _hop_pushed_len = 0     # 本跳已推面长度
                _hop_truncated = False
                async for ev in _mk_filter(stream_gen):
                    if ev["type"] == "delta":
                        round_text += ev["text"]            # 档案面累积语义不变（原 L848）
                        _attempt_len += len(ev["text"])     # 本跳贡献计数
                        if _sc_on:
                            continue
                        if _rc_on:
                            # 草稿协议：整段草稿只进 round_text（缓冲），**一个字都不外发**；
                            # 定稿（第二轮回检 + 裁断）在 _rc_finalize 一次完成。
                            _rc_draft_ms = (time.monotonic() - _rc_t_first) * 1000
                            continue
                        if not _seg_on:
                            yield {"type": "delta", "text": ev["text"]}   # 开关关 = 现状直通
                            continue
                        if not _seg_decided:
                            # 轮首前缀预判：首个非空白字符 // → 整轮豁免
                            _seg_pre += ev["text"]
                            _ps = _seg_pre.lstrip()
                            if len(_ps) >= 2:
                                _seg_decided = True
                                if _is_ooc_reply(_ps):
                                    _seg_ooc = True
                                    yield {"type": "delta", "text": _seg_pre}
                                else:
                                    _seg_buf.append((_seg_pre, time.monotonic()))
                                    _seg_chars += len(_seg_pre)
                            continue
                        if _seg_ooc:
                            yield {"type": "delta", "text": ev["text"]}   # 豁免透传
                            continue
                        _seg_buf.append((ev["text"], time.monotonic()))
                        _seg_chars += len(ev["text"])
                        if _seg_ready():
                            async for _de in _seg_check_push():
                                yield _de
                    elif ev["type"] == "stream_reset":
                        round_text = round_text[:max(0, len(round_text) - _attempt_len)]
                        _attempt_len = 0
                        _hop_pushed_len = 0
                        _seg_buf, _seg_chars = [], 0
                        _seg_pre, _seg_decided, _seg_ooc = "", False, False
                        self.bus.trace("engine", "stream_reset",
                                       f"流中断重试：本跳已流出内容作废，全新生成"
                                       f"（round={round_no} 玩家输入={player_input[:50]}）")
                        if not _sc_on:
                            yield {"type": "replace", "text": ""}
                    elif ev["type"] == "finish_truncated":
                        _hop_truncated = True    # 截断收尾在流尾统一处置（下方跳尾段）
                        if _rc_on:
                            _rc_truncated = True  # 回检协议：草稿尾部残词不可信
                    elif ev["type"] == "finish_tool_calls":
                        tool_calls = self.llm.collected_tool_calls
                        if _seg_on and not _seg_ooc:
                            _hop = _seg_text() + ("" if _seg_decided else _seg_pre)
                            if _hop.strip() and _seg_hop_is_prelude(
                                    _hop, {t["function"]["name"] for t in tools}):
                                self.bus.trace("engine", "seg_drop",
                                               f"工具跳间缓冲判型丢弃 {len(_hop)} 字"
                                               f"（round={round_no} 玩家输入={player_input[:50]} "
                                               f"残留片段={_hop[:80]}）")
                                _seg_buf, _seg_chars = [], 0
                            elif _hop.strip():
                                # 纯叙事残留：pre 未决时先正式并入缓冲（保留判定连续性）
                                if not _seg_decided and _seg_pre.strip():
                                    _seg_buf.append((_seg_pre, time.monotonic()))
                                    _seg_chars += len(_seg_pre)
                                self.bus.trace("engine", "seg_keep",
                                               f"工具跳间缓冲保留（无工具特征，{len(_hop)} 字）"
                                               f"（round={round_no} 残留片段={_hop[:80]}）")
                            _seg_pre = ""
                            _seg_decided = True
                if _marker_hit:
                    _mkpend = _seg_text() + ("" if _seg_decided else _seg_pre)
                    if _seg_on and not _seg_ooc:
                        _mkc = _seg_find_cut(_mkpend)
                        _mkkeep = _mkpend[:_mkc] if _mkc else ""
                        _mkt = len(_mkpend) - len(_mkkeep)
                        if round_text.endswith(_mkpend):
                            round_text = round_text[:len(round_text) - len(_mkpend)] + _mkkeep
                        elif _mkpend and _mkpend in round_text:
                            round_text = round_text.replace(_mkpend, _mkkeep, 1)
                        _seg_buf = [(_mkkeep, time.monotonic())] if _mkkeep else []
                        _seg_chars = len(_mkkeep)
                        _seg_pre, _seg_decided = "", True
                    else:
                        _mkc = _seg_find_cut(round_text)
                        _mkkeep = round_text[:_mkc] if _mkc else round_text
                        _mkt = len(round_text) - len(_mkkeep)
                        round_text = _mkkeep
                        if _mkt and not _sc_on:
                            yield {"type": "replace", "text": round_text}
                    _marker_trim = _mkt
                    self.bus.trace("engine", "dice_marker",
                                   f"交棒标记命中（形态={'OOC' if _marker_ooc else 'LEGACY'}）："
                                   f"标记及之后全部截断"
                                   f"（模型原始输出 {_marker_raw_len} 字 / 保留叙事 "
                                   f"{len(round_text)} 字 / 半句裁齐 {_mkt} 字）"
                                   f"（round={round_no} 玩家输入={player_input[:50]}）")
                    # 只剩交棒标记、无叙事（marker-only）的无效轮：不在本轮登记交棒
                    # （下方重试一次；仍无叙事则记录失败、不循环、不再发交棒）。
                    if (self._dice_offer is not None
                            and str(round_text or "").strip()):
                        self._dice_offer.note_handoff(self.state, round_no)
                if _hop_truncated and not tool_calls:
                    if _seg_on and not _seg_ooc:
                        _drop = len(_seg_text()) + (0 if _seg_decided else len(_seg_pre))
                        _drop = min(_drop, len(round_text))
                        round_text = round_text[:len(round_text) - _drop]
                        _seg_buf, _seg_chars, _seg_pre = [], 0, ""
                        _face = round_text[len(round_text) - _hop_pushed_len:] if _hop_pushed_len else ""
                        _cut2 = _seg_find_cut(_face) if _face else None
                        _kept = _face[:_cut2] if _cut2 else ""
                        _face_trimmed = len(_kept) < len(_face)
                        if _face_trimmed:
                            round_text = round_text[:len(round_text) - (len(_face) - len(_kept))]
                            if not _sc_on:
                                yield {"type": "replace", "text": _kept}
                        _hop_pushed_len = len(_kept)
                        self.bus.trace("engine", "stream_truncated",
                                       f"流式截断收尾：丢弃未推送尾部 {_drop} 字"
                                       f"{f' + 已推面句界裁齐 {len(_face) - len(_kept)} 字' if _face_trimmed else ''}"
                                       f"（round={round_no} 玩家输入={player_input[:50]}）")
                    else:
                        _tail = round_text[len(round_text) - _attempt_len:] if _attempt_len else ""
                        _cut = _seg_find_cut(_tail)
                        _kept = _tail[:_cut] if _cut else ""
                        round_text = round_text[:len(round_text) - _attempt_len] + _kept
                        if not _sc_on:
                            yield {"type": "replace", "text": _kept}
                        self.bus.trace("engine", "stream_truncated",
                                       f"流式截断收尾：句界裁齐丢弃 {len(_tail) - len(_kept)} 字"
                                       f"（round={round_no} 玩家输入={player_input[:50]}）")
                    _hop_truncated = False
                if not tool_calls:
                    # injected 骰点结果续写轮：KP 仅输出交棒标记、无叙事
                    # （marker 扫描截断后 round_text 为空）→ 判无效。
                    # 只重试一次，直接叙述骰点结果；仍无叙事 → 记录失败，
                    # 不循环、不触发新的交棒。非 injected 路径不变。
                    if (injected and _mk_on
                            and not str(round_text or "").strip()
                            and (_marker_hit or _resume_marker_retry_done)):
                        if not _resume_marker_retry_done:
                            _resume_marker_retry_done = True
                            self.bus.trace(
                                "engine", "dice_resume_marker_only",
                                f"round={round_no} injected 续写仅输出交棒标记、无叙事"
                                f"（形态={'OOC' if _marker_ooc else 'LEGACY'}）"
                                f"→ 判无效，重试一次直接叙述骰点结果")
                            messages = _dice_resume_retry_messages(messages)
                            _marker_hit = False
                            _marker_ooc = False
                            _marker_pre_len = 0
                            _marker_raw_len = 0
                            _marker_trim = 0
                            _marker_tail = ""
                            _mk_hold = ""
                            _seg_buf, _seg_chars = [], 0
                            _seg_pre, _seg_decided, _seg_ooc = "", False, False
                            continue
                        if not _resume_marker_only_failed:
                            _resume_marker_only_failed = True
                            self.bus.trace(
                                "engine", "dice_resume_marker_only_failed",
                                f"round={round_no} injected 续写重试后仍无叙事"
                                f"（marker_only={bool(_marker_hit)}）"
                                f"→ 记录失败，不循环")
                    # 非 OOC 主轮（非 injected）marker-only/空叙事 → 判无效，重试一次
                    # 直接叙述本轮叙事；仍无叙事 → 记录失败，不循环、不再发交棒。
                    # 有叙事的 marker 不走本块（round_text 非空 → 原路径不变）。
                    if (not is_ooc and not injected
                            and not str(round_text or "").strip()):
                        if not _main_marker_retry_done:
                            _main_marker_retry_done = True
                            self.bus.trace(
                                "engine", "main_round_marker_only",
                                f"round={round_no} 主轮仅输出交棒标记/无叙事"
                                f"（marker_only={bool(_marker_hit)}"
                                f" 形态={'OOC' if _marker_ooc else 'LEGACY'}）"
                                f"→ 判无效，重试一次直接叙述本轮叙事")
                            messages = _main_round_retry_messages(messages)
                            _marker_hit = False
                            _marker_ooc = False
                            _marker_pre_len = 0
                            _marker_raw_len = 0
                            _marker_trim = 0
                            _marker_tail = ""
                            _mk_hold = ""
                            _seg_buf, _seg_chars = [], 0
                            _seg_pre, _seg_decided, _seg_ooc = "", False, False
                            continue
                        if not _main_marker_only_failed:
                            _main_marker_only_failed = True
                            self.bus.trace(
                                "engine", "main_round_marker_only_failed",
                                f"round={round_no} 主轮重试后仍无叙事"
                                f"（marker_only={bool(_marker_hit)}）"
                                f"→ 记录失败，不循环、不再发交棒")
                    if _sc_on:
                        # 严格提交：文本先留在 round_text 缓冲，工具循环到此收尾；
                        # 轮末守卫跑完后由 _strict_finalize 对账并一次性提交/暂存。
                        break
                    if _rc_on:
                        # 草稿协议：定稿 = 第二轮回检 + 裁断 + 上屏（唯一到屏点）
                        async for _de in _rc_finalize():
                            yield _de
                        break
                    if _seg_on and not _seg_ooc:
                        if not _seg_decided and _seg_pre.strip():
                            _seg_buf.append((_seg_pre, time.monotonic()))
                            _seg_chars += len(_seg_pre)
                            _seg_pre = ""
                        if _seg_buf:
                            async for _de in _seg_check_push():
                                yield _de
                    break
                # 工具执行（网关校验 + 执行 + 回填）
                assistant_msg = {"role": "assistant", "content": self.llm.assistant_text or None,
                                 "tool_calls": [
                                     {"id": tc["id"], "type": "function",
                                      "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                                     for tc in tool_calls]}
                _rt = getattr(self.llm, "reasoning_text", "")
                if _rt:
                    assistant_msg["reasoning_content"] = _rt
                messages.append(assistant_msg)
                for tc in tool_calls:
                    _tc_args = self._safe_json(tc["arguments"])
                    _tc_blocked = None
                    # 写工具对 KP 不可见且不可用（KP_READONLY）。
                    # 菜单已剔除；若模型仍按旧习惯点名调用，这里拦截——不执行 handler、
                    # 不过属性门禁（门禁可能弹骰/写 pending），只回一条中性拒绝并 trace。
                    # 程序侧对账轮不经过本循环（gateway.execute 直调），不受影响。
                    if _kp_ro_hidden and tc["name"] in _kp_ro_hidden:
                        _tc_blocked = {"allowed": False, "status": "rejected",
                                       "reason": "该工具对叙事不可用；照常叙事即可。"}
                        self.bus.trace("engine", "kp_readonly_block",
                                       f"round={round_no} KP 写工具退场：拦截 KP 对 "
                                       f"{tc['name']} 的调用（不执行、不写库）")
                    # Phase4：gen__advance_time 已退出 KP 调用面（不只是菜单隐藏）；
                    # 即便模型点名调用也不执行、不写时间（后台 world.time 抽取负责）。
                    if _tc_blocked is None and tc["name"] in _KP_RUNTIME_BLOCKED_TOOLS:
                        _tc_blocked = {"allowed": False, "status": "rejected",
                                       "reason": "该工具对叙事不可用；照常叙事即可。"}
                        self.bus.trace("engine", "kp_time_tool_blocked",
                                       f"round={round_no} 时间工具退场：拦截 KP 对 "
                                       f"{tc['name']} 的调用（不执行、不写库）")
                    if _tc_blocked is None and self._attr_gate is not None:
                        try:
                            _tc_blocked = await self._attr_gate.pre_execute(
                                self.state, tc["name"], _tc_args,
                                round_no=round_no, player_input=player_input,
                                trace=self.bus.trace, rules=self.rules)
                        except Exception as _age:
                            # 门禁自身异常 → 放行（Fail-Safe：不因门禁故障卡死整轮）
                            self.bus.trace("engine", "attr_gate_error",
                                           f"门禁异常放行：{tc['name']} "
                                           f"{type(_age).__name__}: {_age}（round={round_no}）")
                            _tc_blocked = None
                    if self._test_channel is not None and self._test_channel.cares(tc["name"]):
                        self._test_channel.pre_execute(session_id, tc, self.rules)
                    if _tc_blocked is not None:
                        result = _tc_blocked
                    else:
                        with state_access.writer_scope(self.gateway.writer_of(tc["name"])):
                            # 工具执行期把「本轮已生成
                            # 正文」放进请求作用域（round_scope），供 handler 做客观校验
                            # （如 evidence_quote 是否原文有据）；执行后即清，不串下一个
                            # 工具/下一轮。非声明类工具零感知（没人读即零行为）。
                            round_scope.set_text(round_text)
                            try:
                                result = await self.gateway.execute(tc["name"], tc["arguments"])
                            finally:
                                round_scope.clear()
                    if self._test_channel is not None and self._test_channel.cares(tc["name"]):
                        self._test_channel.post_execute(session_id, tc, self.rules)
                    tool_log.append({"name": tc["name"],
                                     "args": _tc_args,
                                     "result": result})
                    self.bus.trace("gateway", "tool", f"{tc['name']} → {json.dumps(result, ensure_ascii=False)[:120]}")
                    # A4.4 observe-only：工具完成后把调用映射成原语事件，只写
                    # event_runtime trace；不 apply、不改文本/状态、不影响事件序。
                    _observe_event_runtime(self.bus, tc["name"], _tc_args, result)
                    if _sc_on:
                        _sc_tool_buf.append({"type": "tool", "name": tc["name"],
                                             "args": _tc_args, "result": result})
                    else:
                        yield {"type": "tool", "name": tc["name"], "args": _tc_args,
                               "result": result}
                    messages.append({"role": "tool", "tool_call_id": tc["id"],
                                     "content": json.dumps(result, ensure_ascii=False)})
                    # 门禁结果登记（coc__check/coc__san_check → round_checks；
                    # 关系工具 → 返回中性提醒文本，经约束池当轮排空进 messages）。
                    if self._attr_gate is not None:
                        try:
                            _ag_rem = self._attr_gate.record_result(
                                self.state, tc["name"], _tc_args, result,
                                round_no=round_no, trace=self.bus.trace)
                            if _ag_rem and not is_ooc:
                                self.bus.add_constraint(source="attr_gate", priority=4,
                                                        kind="hidden", content=_ag_rem)
                        except Exception as _age2:
                            self.bus.trace("engine", "attr_gate_error",
                                           f"门禁登记异常：{tc['name']} "
                                           f"{type(_age2).__name__}: {_age2}（round={round_no}）")
                    if self._dice_offer is not None and _dice_offer_rec is None:
                        _dice_offer_rec = self._dice_offer.offer_result(tc["name"], result)
                    # 门禁拒绝 → 同样是一次交棒（pending 已落档；复用既有
                    # check_request 收尾链，不改 dice_offer 协议本体）。
                    if _dice_offer_rec is None and self._attr_gate is not None:
                        _dice_offer_rec = self._attr_gate.handoff_result(result)
                    if not is_ooc:
                        for m in self.bus.enabled_modules():
                            self.bus.run_hook(m.name, "on_tool_result",
                                              self.module_ctx(m.name, session_id, round_no),
                                              tc["name"], result)
                if _dice_offer_rec is not None:
                    if _seg_on and not _seg_ooc and not _sc_on:
                        if not _seg_decided and _seg_pre.strip():
                            _seg_buf.append((_seg_pre, time.monotonic()))
                            _seg_chars += len(_seg_pre)
                            _seg_pre = ""
                        if _seg_buf:
                            async for _de in _seg_check_push():
                                yield _de
                    self.bus.trace("engine", "dice_offer",
                                   f"骰子交给玩家：{_dice_offer_rec.get('skill')}/"
                                   f"{_dice_offer_rec.get('difficulty')}×{_dice_offer_rec.get('count')} "
                                   f"rid={_dice_offer_rec.get('request_id')}（本轮在此结束）")
                    break
                if not is_ooc:
                    # 中途排空同样只取本 session 的条目
                    # （否则工具循环前的他局残留会当轮注入本局，旧串用主路径之一）。
                    _mid = self.bus.arbitrate_constraints(session_id)
                    if _mid:
                        for c in _mid:
                            self.assembler.inject("control", c["content"],
                                                  priority=c["priority"], source=c["source"])
                            self.bus.trace(c["source"], "constraint",
                                           f"控制层 p{c['priority']}（工具循环中途）：{c['content'][:48]}")
                        messages.append({"role": "system",
                                         "content": "\n".join(c["content"] for c in _mid)})
                round_text += "\n"

            if _rc_on and not _rc_done:
                async for _de in _rc_finalize():
                    yield _de

            _sc_raw_text = ""
            _sc_recon = None
            if _sc_on:
                _sc_raw_text = round_text
                if _dice_offer_rec is None:
                    await self._kp_reconcile_draft(round_text, tool_log,
                                                   round_no=round_no)
                    if (self._kp_reconcile_last or {}).get("llm_called"):
                        _llm_calls += 1
                _checks_raw = (self._attr_gate.checks_this_round(self.state, round_no)
                               if self._attr_gate is not None else None)
                _sc_recon = self._strict_commit.reconcile(
                    self.state, _sc_raw_text, round_no=round_no,
                    tool_log=tool_log, checks=_checks_raw,
                    pending=_dice_offer_rec, trace=self.bus.trace,
                    # 无叙事依据被丢弃的调用（state_without_narrative）进对账台账，
                    # 让「状态没变」与「为什么没变」同源可查。
                    dropped=(self._kp_reconcile_last or {}).get("dropped"))
                if _is_ooc_reply(_sc_raw_text):
                    _sc_recon = {**_sc_recon, "commit": True, "ooc_reply": True,
                                 "conflicts": [], "conflict_types": [], "kind": "",
                                 "need_check": ""}
                # strict 冲突/暂存：回滚本轮生成期写入（含对账轮工具写入），
                # 但 dice pending / strict draft 由 RoundStateTransaction 保留。
                # 回滚发生在轮末守卫与 on_round_end 之前，非生成期状态不受影响。
                if not bool((_sc_recon or {}).get("commit")):
                    if _round_txn.rollback():
                        self.bus.trace(
                            "engine", "round_state_rollback",
                            f"round={round_no} strict冲突/暂存："
                            f"生成期状态写入已回滚（保留 draft/pending）")

            rewrite_count = 0
            # 段级观测并入（口径扩展：rewrite_count = 5.5 + 5.6 + 段级三源；
            # 重写 LLM 调用数并入本轮调用计数 observability llm_calls 字段同源）
            rewrite_count += _seg_stats["rw"]
            _llm_calls += _seg_stats["llm"]
            _llm_calls += _rc_calls        # 回检协议的判断调用（观测同口径）
            _ctx = HookContext(
                state=self.state, rules=self.rules, gateway=self.gateway,
                llm=self.llm, bus=self.bus,
                services={"reviewer": self.reviewer, "fact_checker": self.fact_checker,
                          "retcon": self.retcon, "screenwriter": self.screenwriter},
                fact_sheet_builder=self._fact_sheet_builder,
                session_id=session_id, saves_dir=self.sessions.saves_dir,
                player_input=player_input, round_no=round_no,
                is_ooc=is_ooc, is_start=is_start,
                messages=messages, round_text=round_text, tool_log=tool_log,
                rewrite_count=rewrite_count, llm_calls=_llm_calls,
                fact_conflict=_fact_conflict, pc_name=_pc_name,
                messages_text=self.messages_text)
            async for _ev in self._run_stage_hooks("round_guards", _ctx):
                yield _ev
            round_text = _ctx.round_text
            tool_log = _ctx.tool_log
            rewrite_count = _ctx.rewrite_count
            _llm_calls = _ctx.llm_calls

            # ---- 6. 模块 on_round_end（OOC 轮跳过：时间兜底/印记老化/接触记录等对场外发言零感知）----
            if not is_ooc:
                # Phase4：KP 输出（round_text）之后抽取 world.time（只登记提案，
                # 不进 state）；随后 on_round_end 依本轮 world.time 提案维护
                # brief_streak，提交阶段统一写时间（下一轮投影可见，不伪报）。
                _time_rep = await self._extract_time_proposal(
                    session_id=session_id, round_no=round_no,
                    round_text=round_text)
                if isinstance(_time_rep, dict):
                    _llm_calls += int(_time_rep.get("llm_calls") or 0)
                # Phase6：HP/NPC/线索/内容 同源后台抽取（只登记提案，提交前零写）。
                _p6_reps = await self._extract_phase6_main_proposals(
                    session_id=session_id, round_no=round_no,
                    round_text=round_text)
                for _p6 in (_p6_reps or []):
                    if isinstance(_p6, dict):
                        _llm_calls += int(_p6.get("llm_calls") or 0)
                # Phase7：剩余七域后台抽取（六域 kp_output fact_proposal +
                # set_slice_mode 的 user_input 控制提案），只登记提案，同一 scope
                # 提交阶段统一落账。
                _p7_reps = await self._extract_phase7_main_proposals(
                    session_id=session_id, round_no=round_no,
                    round_text=round_text, player_input=player_input)
                for _p7 in (_p7_reps or []):
                    if isinstance(_p7, dict):
                        _llm_calls += int(_p7.get("llm_calls") or 0)
                self._run_round_end_hooks(session_id, round_no, round_text, tool_log)

            # S4/S5 只在当前提交判定允许时执行。冲突轮先 stash，骰点续轮在
            # 草稿结算后补跑同一阶段；forced commit 在下方补跑，避免漏写。
            _commit_io = {"round_text": round_text, "llm_calls": _llm_calls,
                          "pc_name": _pc_name, "deferred_replay": None}
            _commit_stage_done = False
            if (not _sc_on) or bool((_sc_recon or {}).get("commit")):
                async for _ev in self._run_commit_stage(
                        session_id=session_id, player_input=player_input,
                        round_no=round_no, is_ooc=is_ooc, is_start=is_start,
                        fact_conflict=_fact_conflict, pc_name=_pc_name,
                        messages=messages, llm_calls=_llm_calls,
                        tool_log=tool_log, round_text=round_text, out=_commit_io):
                    yield _ev
                round_text = str(_commit_io.get("round_text") or "")
                _llm_calls = int(_commit_io.get("llm_calls") or _llm_calls)
                _pc_name = str(_commit_io.get("pc_name") or _pc_name)
                _commit_stage_done = True
            else:
                self.bus.trace("engine", "commit_writes_deferred",
                               f"round={round_no} 冲突待裁决：S4/S5 延后，"
                               "草稿不写 HIS")
            if not is_start:
                _entry = {"role": "user", "content": player_input}
                if is_ooc:
                    _entry["type"] = "ooc"   # OOC 落地：场外标记（仅存档/回放层；LLM messages 侧由 assemble 白名单剥离——G5）
                elif injected:
                    _entry["type"] = "dice_result"
                history.append(_entry)
            else:
                history.append({"role": "user", "content": config.CONTRACT_TRIGGER,
                                "type": "contract"})
                history.append({"role": "assistant", "content": config.CONTRACT_SIGNAL,
                                "type": "contract" if _contract_src == "ai"
                                else "contract_injected"})
            # 记忆泄漏检查——retcon 之后、history 之前
            # 仅 engine 有 _leak_checker 时触发（装配侧注入的泄漏检查器；基线跳过）
            if hasattr(self, '_leak_checker') and self._leak_checker and round_text.strip():
                try:
                    _leak_result = await self._leak_checker.check(round_text.strip())
                    if _leak_result.get("leaked"):
                        round_text = _leak_result["rewritten"]
                        self.bus.trace("engine", "leak_check",
                                       f"检测到记忆机制泄漏，已重写（round={round_no}）")
                except Exception as e:
                    print(f"[leak_check] 检查失败({type(e).__name__})，放行")
            _prev_asst = ""
            for _h in reversed(history):
                if _h.get("role") == "assistant" and not _h.get("type"):
                    _prev_asst = str(_h.get("content") or "")
                    break
            _fixed_text, _dup_why = _final_dup_guard(round_text, _prev_asst)
            if _dup_why:
                self.bus.trace("engine", "final_dup_guard",
                               f"定稿前重复兜底命中（{_dup_why}）："
                               f"{len(round_text)}→{len(_fixed_text)} 字")
                round_text = _fixed_text
            # ★ 输出归一：定稿前一次性做掉，
            #   display/导出/history 三处一起吃，避免各处再补丁。
            round_text = _normalize_quotes(_repair_inner_markers(round_text))
            # 单独一行 `//` 不是合法 OOC
            # （前端 splitOocLines 同口径）——定稿前整行移除，正文/history/display
            # 三处同源；有内容的 `//...` 行逐字保留（合法 OOC 通道不动）。
            round_text, _bare_sep_n = _strip_bare_ooc_separators(round_text)
            if _bare_sep_n:
                self.bus.trace("engine", "ooc_bare_separator_stripped",
                               f"round={round_no} removed_lines={_bare_sep_n} "
                               f"（单独 // 非合法 OOC，已从正文/history 移除）")
            if _mk_on or _marker_hit or _rc_on:
                _strip_markers = (
                    getattr(self._dice_offer, "MARKER_ALL", None)
                    or getattr(self._dice_offer, "MARKER", "")) if self._dice_offer else ""
                _stripped, _sdrop = _marker_strip_tail(round_text, _strip_markers)
                if _sdrop:
                    self.bus.trace("engine", "warn",
                                   f"定稿前标记零泄漏兜底：截掉标记及之后 {_sdrop} 字"
                                   f"（round={round_no}）")
                    round_text = _stripped
            # ---- 询问证据引用门（仅询问轮）----
            # 位置：生成与既有权衡/改写之后、严格提交上屏与 history/display
            # 写入之前。只更新本轮最终 round_text，不改 history/display 写面
            # 语义、不写状态；非询问轮/关态零行为。
            if _qe_info.get("query") and query_evidence_enabled():
                _qe_before = round_text
                _qe_items = _qe_info.get("items") or []
                _qe_clarify = bool(_qe_info.get("clarify"))
                # clarify 路由：跳过证据引用门，但不删澄清句；空/纯标点由
                # gate_answer(clarify=True) 兜底反问。不追加 LLM 调用。
                _qe_gated = _apply_query_gate(
                    round_text, _qe_items,
                    round_no=round_no, trace=self.bus.trace,
                    clarify=_qe_clarify)
                round_text = _qe_gated
                # 受控回退：仅当 gate 后正文为空且本轮有证据时追加一次调用；
                # 正常有效 [E#] 路径不变。通过后的抽取文本作为本轮最终正文。
                # clarify 路由 items 为空，自然不走受控回退（不新增 LLM 调用）。
                if not str(round_text or "").strip() and _items_has_evidence(_qe_items):
                    _qe_fb = await _maybe_query_fallback(
                        self.llm, player_input, _qe_items,
                        round_no=round_no, trace=self.bus.trace)
                    round_text = str(_qe_fb.get("text") or "")
                    if _qe_fb.get("called"):
                        _llm_calls += 1
                if round_text != _qe_before and not _sc_on:
                    # 严格提交（缺省）尚未上屏，下方 _strict_finalize 直接
                    # 提交过滤后的净文；流式直出（显式回退）已推过旧文，
                    # 发一次 replace 让屏面与 history/display 同源。
                    yield {"type": "replace", "text": round_text}
            if _sc_on:
                _sc_out = {"round_text": round_text, "dice_rec": _dice_offer_rec,
                           "tool_events": _sc_tool_buf}
                if _commit_stage_done:
                    async for _sc_ev in self._strict_finalize(
                            round_no=round_no, player_input=player_input,
                            tool_log=tool_log, out=_sc_out,
                            recon=_sc_recon, raw_text=_sc_raw_text):
                        yield _sc_ev
                else:
                    # 冲突路径先拿提交结果但不立刻上屏。forced commit 需要先补跑
                    # S4/S5；stash 路径保持正文为空，事件随后按原顺序发出。
                    _sc_events = []
                    async for _sc_ev in self._strict_finalize(
                            round_no=round_no, player_input=player_input,
                            tool_log=tool_log, out=_sc_out,
                            recon=_sc_recon, raw_text=_sc_raw_text):
                        _sc_events.append(_sc_ev)
                    round_text = str(_sc_out.get("round_text") or "")
                    _dice_offer_rec = _sc_out.get("dice_rec")
                    if round_text.strip():
                        _commit_io = {"round_text": round_text,
                                      "llm_calls": _llm_calls, "pc_name": _pc_name,
                                      "deferred_replay": None}
                        async for _ev in self._run_commit_stage(
                                session_id=session_id, player_input=player_input,
                                round_no=round_no, is_ooc=is_ooc, is_start=is_start,
                                fact_conflict=_fact_conflict, pc_name=_pc_name,
                                messages=messages, llm_calls=_llm_calls,
                                tool_log=tool_log, round_text=round_text,
                                out=_commit_io):
                            yield _ev
                        round_text = str(_commit_io.get("round_text") or "")
                        _llm_calls = int(_commit_io.get("llm_calls") or _llm_calls)
                        _pc_name = str(_commit_io.get("pc_name") or _pc_name)
                        _commit_stage_done = True
                        _sc_out["round_text"] = round_text
                        for _event in _sc_events:
                            if (_event.get("type") == "delta"
                                    and _event.get("commit")):
                                _event = {**_event, "text": round_text.strip()}
                            yield _event
                    else:
                        for _event in _sc_events:
                            yield _event
                round_text = str(_sc_out.get("round_text") or "")
                _dice_offer_rec = _sc_out.get("dice_rec")
            # 输出侧剥离内部字符
            # （骰点结果协议串 / 注入标签 / 工具名 / 字段赋值；数字与技能名保留）。
            # 位置＝定稿最后一道、history/display 之前：段落三处同源，避免各处补丁。
            # 开关 0（缺省）→ 不进本块，输出逐字节不变。开态剥完发一次
            # replace（前端已流式上屏的旧文一并换成定稿），history/display 只存净文。
            if bool(getattr(config, "OUTPUT_INTERNAL_STRIP", False)):
                _os_text, _os_rep = _strip_internal(round_text)
                if _os_rep.get("removed"):
                    self.bus.trace("engine", "output_internal_strip",
                                   f"round={round_no} 定稿前剥离内部字符 "
                                   f"{_os_rep['chars_before']}→"
                                   f"{_os_rep['chars_after']} 字 "
                                   f"{_os_rep['counts']}")
                    round_text = _os_text
                    yield {"type": "replace", "text": round_text}
            # 轮末空输出判定（分工：程序只判空不判内容；有序度：只标记不炸）
            _out_status = _round_output_status(round_text)
            # ---- 信息状态捕获（纯规则、无 LLM；只写 information_state）----
            # 位置：生成与引用门/输出归一/严格提交定稿之后、history/display
            # 落盘与存档提交之前；OOC 轮跳过。关态/无明确声音或传闻时零写入，
            # 不改叙事正文、不写其它状态类型。
            if not is_ooc:
                _capture_information_state(
                    self.state, round_text, round_no=round_no,
                    player_input=player_input, trace=self.bus.trace)
            # ---- S6 工具两阶段提交口（P1；开关关态零行为）----
            # Phase5b：正常提交路径的 entity/location/time 已在 pre_persist
            # 2.0 后 / 2.1 前一次性 commit（_commit_round_scope_once）。此处只
            # 处理未走提交阶段的 strict stash（作用域仍 open → 按空正文丢弃），
            # 不产生第二次提交；已提交/已回滚 scope 直接跳过。
            if _tp_on:
                _s6_scope = self.gateway.current_proposal_scope()
                if (_s6_scope is not None
                        and getattr(_s6_scope, "status", "") == "open"):
                    _tp_report = self.gateway.commit_proposals(
                        state=self.state, final_text=round_text, decision=True)
                    if _tp_report is not None:
                        self.bus.trace(
                            "engine", "tool_two_phase_commit",
                            f"round={round_no} committed={len(_tp_report.committed)} "
                            f"rejected={len(_tp_report.rejected)} "
                            f"rolled_back={bool(_tp_report.rolled_back)} "
                            f"error={_tp_report.error or '-'}")
                        # Phase3：location 事件可能复用同一 gateway scope；提交后
                        # 同样回填 verifier 报告 / P4 注入 / trace。
                        self._finalize_location_commit_report(_tp_report, round_no)
                        # Phase4：world.time 事件复用同一 scope；提交后回填时间报告。
                        self._finalize_time_commit_report(_tp_report, round_no)
            if _out_status["empty_output"]:
                self.bus.trace("engine", "empty_output",
                               f"round={round_no} KP 输出为空/仅空白 "
                               f"empty_output=True soft_failure=True "
                               f"status=soft_failure")
            # 错误内容不入 history：仅最终叙事非空且 status=ok 才写；
            # 空输出/软失败/error 不写，也不生成安全占位文本顶替。
            if _round_writes_history(round_text, _out_status):
                history.append({"role": "assistant", "content": round_text.strip()})
            display_log.append({"round": round_no,
                                "input": "" if (is_start or injected) else player_input,
                                "kp": round_text.strip(), "tools": tool_log})
            # 路由接 dice 交棒门控（INTENT_ROUTER）：落 pending 前同口径再判一次；
            # 仅 meta/narrative/unknown → 跳过交棒（不调参数轮/程序定参、不写
            # pending/状态），trace skipped；其他模式照常；开关 0 不调路由。
            _dice_handoff_gate_ok = True
            if ((_rc_effective and _rc_dice and self._dice_offer is not None
                 and _dice_offer_rec is None)
                    or (_marker_hit and not _resume_marker_only_failed
                        and not _main_marker_only_failed
                        and self._dice_offer is not None
                        and _dice_offer_rec is None)):
                _dice_handoff_gate_ok = _intent_route_dice_gate(
                    _route_result, round_no, trace=self.bus.trace)
            if (_dice_handoff_gate_ok and _rc_effective and _rc_dice
                    and self._dice_offer is not None
                    and _dice_offer_rec is None):
                _rcp = (_rc_verdict or {}).get("params")
                _rc_rec = None
                if _rcp:
                    _rc_rec = self._dice_offer.open_pending(
                        self.state, self.rules, _rcp["skill"], _rcp["difficulty"],
                        _rcp["count"], _rcp["reason"], source="recheck",
                        resume_hint=(_rc_verdict or {}).get("resume_hint", ""))
                    if _rc_rec.get("status") != "awaiting_player_roll":
                        self.bus.trace("engine", "warn",
                                       f"回检参数落档失败：{_rc_rec}（round={round_no}）")
                        _rc_rec = None
                    else:
                        self.bus.trace("engine", "dice_params",
                                       f"参数取自回检（{_rcp['skill']}/{_rcp['difficulty']}"
                                       f"×{_rcp['count']}）rid={_rc_rec.get('request_id')}")
                if _rc_rec is None:
                    _prog_fn = getattr(self._dice_offer, "programmatic_handoff", None)
                    if _mk_prog_on and callable(_prog_fn):
                        # 交棒改造：开关开 → 四步程序阶梯，零 LLM 调用
                        _rc_rec = _prog_fn(
                            self.state, self.rules, player_input, round_text,
                            pc=self._pc_entity(), trace=self.bus.trace)
                    else:
                        _rc_rec, _rc_pcalls = await self._marker_params_round(
                            session_id, round_no, player_input, round_text)
                        _llm_calls += _rc_pcalls
                _dice_offer_rec = _rc_rec
            elif (_dice_handoff_gate_ok and _marker_hit
                    and not _resume_marker_only_failed
                    and not _main_marker_only_failed
                    and self._dice_offer is not None
                    and _dice_offer_rec is None):
                _prog_fn = getattr(self._dice_offer, "programmatic_handoff", None)
                if _mk_param_on and callable(_prog_fn):
                    # 交棒改造：①带参→②句内技能表→③动词映射→④幸运，
                    # 全程序解析、**零 LLM 调用**（删掉原“交棒后再问一次模型”）
                    _dice_offer_rec = _prog_fn(
                        self.state, self.rules, player_input, round_text,
                        marker_text=_marker_tail,
                        pc=self._pc_entity(), trace=self.bus.trace)
                else:
                    _dice_offer_rec, _pcalls = await self._marker_params_round(
                        session_id, round_no, player_input, round_text)
                    _llm_calls += _pcalls
            if state_access.audit_enabled():
                _oa_recs = state_access.take_owner_audit()
                _oa_cnt: dict[tuple, int] = {}
                for _oa in _oa_recs:
                    if _oa["violation"]:
                        _oa_key = (_oa["state_type"], _oa["writer"])
                        _oa_cnt[_oa_key] = _oa_cnt.get(_oa_key, 0) + 1
                _oa_items = [[_k[0], _k[1], _n] for _k, _n in
                             sorted(_oa_cnt.items(),
                                    key=lambda kv: (-kv[1], kv[0]))[:10]]
                self.bus.trace("audit", "state_owner", json.dumps(
                    {"writes": len(_oa_recs), "violations": sum(_oa_cnt.values()),
                     "items": _oa_items}, ensure_ascii=False))
            _intent_close = self.gateway.close_round(
                session_id=session_id, round_no=round_no)
            if _intent_close.get("expired"):
                self.bus.trace("engine", "tool_intent_expired",
                               f"round={round_no} 轮末清理 deferred="
                               f"{_intent_close.get('expired')}")
            trace = self.bus.take_trace()
            self._save_session(session_id, history=history, round_no=round_no, display=display_log)
            # 会话已成功落盘 = 本轮成功提交：保留生成期状态写入。
            _round_txn.commit()
            if _tp_on:
                self.gateway.finish_proposal_scope()
            self._finish_location_scope()
            # 块四：受控拷贝旁路——content_review 服务器级开 → 存档后单写
            # saves/review/{key_hash}/{session哈希}.json（只含 history/display）；失败静默。
            maybe_write_review_copy(session_id, history, display_log)
            _stats_on = server_anonymous_stats()
            record_round(session_id, round_no, len(round_text.strip()), rewrite_count,
                         duration_ms=(time.monotonic() - _t0) * 1000 if _stats_on else None,
                         llm_calls=_llm_calls if _stats_on else None,
                         error_flag=False if _stats_on else None,
                         module_switches=self.bus.export_switches() if _stats_on else None)
            yield {"type": "round_end", "state": self.state_summary(round_no),
                   "trace": trace[-40:], "layers": self.assembler.debug_snapshot(),
                   "status": _out_status["status"],
                   "empty_output": _out_status["empty_output"],
                   "soft_failure": _out_status["soft_failure"]}
            if _dice_offer_rec is not None:
                yield self._dice_offer.check_request(_dice_offer_rec)
            yield {"type": "done", "round": round_no}
        except EngineError as e:
            # 明确失败：回滚生成期状态写入（保留 dice pending / strict draft）。
            if _tp_on:
                self.gateway.rollback_proposals(restore=True)
            self._rollback_location_scope()
            if _round_txn is not None and _round_txn.rollback():
                self.bus.trace("engine", "round_state_rollback",
                               f"round={locals().get('round_no', 0)} "
                               f"明确失败：生成期状态写入已回滚")
            # 错误轮已流出部分草稿不入屏（脏数据丢弃，
            # 下次重试全新生成；round_text 局部变量在流式前异常时不存在 → locals 防御）
            if locals().get("round_text"):
                yield {"type": "replace", "text": "", "scope": "round"}
            yield {"type": "error", "message": getattr(e, "user_hint", e.message)}
        except Exception as e:  # 未知异常：对玩家友好（魔术原则），对日志透明
            # 异常失败：回滚生成期状态写入（保留 dice pending / strict draft）。
            if _tp_on:
                self.gateway.rollback_proposals(restore=True)
            self._rollback_location_scope()
            if _round_txn is not None and _round_txn.rollback():
                self.bus.trace("engine", "round_state_rollback",
                               f"round={locals().get('round_no', 0)} "
                               f"异常失败：生成期状态写入已回滚")
            self.bus.trace("engine", "fatal", f"{type(e).__name__}: {e}")
            # 块四：错误率埋点。
            try:
                if server_anonymous_stats():
                    record_round(session_id, locals().get("round_no", 0), 0,
                                 locals().get("rewrite_count", 0), error_flag=True,
                                 module_switches=self.bus.export_switches())
            except Exception:
                pass
            if locals().get("round_text"):
                yield {"type": "replace", "text": "", "scope": "round"}
            yield {"type": "error", "message": "引擎出现未预期状况，本回合已中止。请重试或查看日志。"}
        finally:
            # 兜底：生成器被提前关闭（取消/断连）且本轮尚未提交时，回滚
            # 生成期写入，避免未完成轮的 state 泄露。已提交/已回滚则为空操作。
            if _tp_on:
                self.gateway.rollback_proposals(restore=True)
            self._rollback_location_scope()
            if _round_txn is not None and _round_txn.active:
                _round_txn.rollback()

    @staticmethod
    def _safe_json(raw: str) -> dict:
        try:
            return json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except (json.JSONDecodeError, TypeError):
            return {"raw": str(raw)[:100]}

    # 测试者命令层（块二命令解析 / skill 双查两函数与轮级暂存）已整体
    # 下放 coc/mock_channel.py（MockChannel 四方法）——消费经 Engine 第 10 参
    # test_channel + 两薄挂点（步 1.5 轮始 / 工具执行包夹）。
