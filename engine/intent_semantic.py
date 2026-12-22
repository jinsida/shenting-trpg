# -*- coding: utf-8 -*-
"""用户输入 → ``pc.interaction`` 提案
====================================================================

玩家输入交给统一内核（``engine.extract_route``），只抽一类事件：

    PC 与实体的互动（获取/放置/使用/移动/修改/破坏/查看/攻击/交谈…）

提案字段（``EventProposal(type="pc.interaction")``）::

    payload:
      actor       固定 "pc"
      target      实体/引用（名称可以未登记）
      operation   acquire | drop | place | use | move | modify | destroy
                  | examine | attack | talk | other
      instrument  可选（工具/器械）
      destination 可选（移动/放置目的地）
      completion  attempted | outcome_claimed
      modality    asserted | hypothetical | negated | uncertain | thought
    quote / provenance / confidence / source

权威合同：``source=user_input`` → ``authority=proposal``。提案只是提案：
本模块只读，不写 state、不登记任何物品/实体、不写 inventory、不写存档；
是否落地、目标是否已登记且在当前场景、operation 有没有 writer，全部由
调用方与既有写面（如 ``coc.take_intent.handle_take`` / location 流水线）校验。

兼容
----
旧 v2 形状（intent/action/modality/confidence）仍可被解析成同一
``pc.interaction`` 提案（旧调用/旧测试只读兼容，不是第二套生产路径）；
``extract_intent`` 返回的 dict 保留旧键（intent/action/modality/confidence）
并附带新键（type/payload/quote/provenance/source），供旧调用方过渡。

宪法依据
--------
· 分工原则：程序管客观是否（形式/登记/场景/写入口），LLM 只把自然语言里的
  互动提案抽成结构化字段；本模块不碰 state、不碰数值、不产叙事。
· AI 判断权保留：输出是提案不是事实；本模块不预判目标是否存在、不兜底、
  不替 KP 选择，用不用由调用方与既有写面决定。
· 盲 AI 原则：不注册工具、不注入 KP 上下文、不向 KP 暴露系统词；独立后台
  抽取调用，与主对话隔离。
· 有序度：坏输入/异常/坏 JSON 一律返回空，不追加重试、不做全覆盖防御。
· 剃刀原理：单 schema、单 prompt、单次调用；不建缓存、不建索引、不新增状态。
· 开关法：调用点由 ``INTENT_SEMANTIC`` 控制（缺省 1）；删除本文件即退场。

边界
----
· 不读 StateStore、不 import coc；只依赖标准库与 ``engine`` 包内模块；
· 不判断目标是否已登记/在当前场景（那是 take_intent / 路由 writer 的职责）；
· 不把“揣进/塞进/放进”写进任何动词表；acquire 只由 LLM 提案的
  ``operation == "acquire"`` + ``modality == "asserted"`` 表达。
"""
from __future__ import annotations

import json
import math

from engine import extract_route as _er
from engine.json_extract import extract_json_object

__all__ = [
    "PC_INTERACTION_EVENT_TYPE",
    "INTERACTION_OPERATIONS",
    "COMPLETIONS",
    "INTERACTION_MODALITIES",
    "PROMPT_PC_INTERACTION",
    "build_interaction_messages",
    "normalize_interaction",
    "parse_pc_interaction",
    "extract_interaction",
    "INTENT_ROUTES",
    "route",
    "prefix",
    "INTENTS",
    "ACTION_KINDS",
    "MODALITIES",
    "build_messages",
    "normalize_proposal",
    "parse_proposal",
    "extract_intent",
]

# 旧兼容（parse_proposal / extract_intent 过渡用）
INTENTS = ("action", "claim", "other")
ACTION_KINDS = ("acquire", "observe", "drop", "move", "use", "other")
MODALITIES = ("asserted", "hypothetical", "negated", "thought")

# ============================================================
# pc.interaction schema
# ============================================================
PC_INTERACTION_EVENT_TYPE = "pc.interaction"
INTERACTION_OPERATIONS = (
    "acquire", "drop", "place", "use", "move", "modify", "destroy",
    "examine", "attack", "talk", "other",
)
COMPLETIONS = ("attempted", "outcome_claimed")
INTERACTION_MODALITIES = (
    "asserted", "hypothetical", "negated", "uncertain", "thought",
)

# 新 schema prompt。保留「语义意图抽取器」这一自述用于既有后台抽取调用识别
# （UI/剧本后端按关键词分流后台调用）；抽取对象已统一为 pc.interaction。
PROMPT_PC_INTERACTION = """你是玩家输入的语义意图抽取器。只做抽取，不生成叙事，不回答玩家，不虚构物品。
只抽 PC 与实体的互动（获取/放置/使用/移动/修改/破坏/查看/攻击/交谈等），输出一个 JSON 对象，不要解释或代码围栏。

没有 PC 与实体的互动时输出：{"proposal": null}
有互动时输出：
{"type": "pc.interaction",
 "payload": {"actor": "pc",
             "target": "物品、人物、地点或对象（可以未登记）",
             "operation": "acquire|drop|place|use|move|modify|destroy|examine|attack|talk|other",
             "instrument": "可选工具/器械，没有填空串",
             "destination": "可选目的地，没有填空串",
             "completion": "attempted|outcome_claimed",
             "modality": "asserted|hypothetical|negated|uncertain|thought"},
 "quote": "玩家原文中的逐字片段",
 "confidence": 0.0到1.0的数字}

判定规则：
1. 只判 modality：
   - 如果/假如/要是/假设/设想/会不会/能不能 → hypothetical；
   - 没/没有/不/未/别/并非 等否定 → negated；
   - 心想/以为/想着/记得/回忆（只发生在心里或回想）→ thought；
   - 也许/可能/大概/不确定 → uncertain；
   - 其余陈述、声明 → asserted。
2. 再判 completion：
   - 玩家打算/试图/正在做，或只陈述动作本身 → attempted；
   - 玩家声称已经完成/已经拿到/已经到达/已经破坏/已经修改 → outcome_claimed。
3. operation：
   - acquire：取得、收进自己身上/口袋/内袋/背包（拿、拿起、拿走、抓住、捡起、收起、揣进、塞进、放进等）；
   - drop：放下、丢掉、扔下；
   - place：把物品放到某处/交给某处（不放自己身上）；
   - use：使用物品/工具；
   - move：移动位置、走、进入、离开、前往；
   - modify：修改、修理、改变某物；
   - destroy：破坏、砸碎、烧毁、撕毁；
   - examine：看、查看、检查、观察、听、闻；
   - attack：攻击、打、开枪、挥拳；
   - talk：说、问、喊、交谈；
   - 其余 → other。
4. 只有 operation=acquire 才是取得；查看（包括拿光照/拿起手电照）、移动、丢弃、修改、破坏都不是 acquire。
5. acquire/drop/place/use/examine/attack 的 target 是被操作的实体，不是容器；内袋、口袋、背包、兜、手不是 target。
6. 代词（它/这个/那个）尽量按上下文解析为具体名称；不能确定就保留原文，不要编造不存在的物品。
7. quote 必须逐字摘自玩家输入，不得改写、不得拼接；只输出 JSON。"""

_USER_PROMPT = "只输出玩家输入的 JSON 交互提案。"

# ============================================================
# ============================================================
# 宪法依据：
#   · 分工原则——前缀只声明「玩家本轮意图」，不写事实、不写状态；是否到达/
#     是否拿到由 AI 叙事判断。
#   · AI 判断权保留——前缀明示「这是意图不是已到达/已完成」，引擎不预判结果。
#   · 盲 AI 原则——不暴露系统词、不注册工具。
#   · 开关法——本模块不读环境变量；是否调用由 game_loop 随 INTENT_SEMANTIC 决定。
#   · 有序度/剃刀——纯函数、无状态、异常输入归 normal/空串；不新增状态与调用。
INTENT_ROUTES = ("normal", "acquire", "move")


def route(operation) -> str:
    """operation → normal | acquire | move（纯函数，不改输入）。

    acquire → acquire；move → move；其余（含空/未知）→ normal。
    """
    op = _clean(operation).lower()
    if op == "acquire":
        return "acquire"
    if op == "move":
        return "move"
    return "normal"


def prefix(operation, target="", modality="asserted") -> str:
    """意图前缀纯函数：normal/空 target/非 asserted → ""。

    只表达意图，不把到达/获取写成既成事实；不写状态、不改输入。
    兼容传 proposal dict（含 payload 或旧 v2 action）。
    """
    if isinstance(operation, dict):
        proposal = operation
        payload = (proposal.get("payload")
                   if isinstance(proposal.get("payload"), dict) else {})
        action = (proposal.get("action")
                  if isinstance(proposal.get("action"), dict) else {})
        op = (payload.get("operation") or action.get("kind")
              or proposal.get("operation") or "")
        tgt = payload.get("target")
        if tgt is None:
            tgt = action.get("target", proposal.get("target", ""))
        mod = (payload.get("modality") or proposal.get("modality")
               or "asserted")
    else:
        op, tgt, mod = operation, target, modality
    intent_route = route(op)
    if intent_route not in ("acquire", "move"):
        return ""
    if _clean(mod).lower() != "asserted":
        return ""
    tgt = _clean(tgt)
    if not tgt:
        return ""
    if intent_route == "move":
        return (f"玩家本轮意图移动至 {tgt}；"
                "这是意图不是已到达；请根据叙事判断是否到达")
    return f"玩家本轮意图获取 {tgt}；这是意图不是已完成"


def _clean(value) -> str:
    return str(value if value is not None else "").strip()


def _confidence(value) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num) or num < 0.0 or num > 1.0:
        return 0.0
    return num


def build_interaction_messages(context: dict) -> list[dict]:
    """schema 消息组装（统一内核 SchemaSpec 签名）。

    玩家输入放在 system 消息里（不是最后一条 user 消息）：后台抽取调用不与
    主 KP 的“最后一条 user 文本”混淆；玩家原文只出现一次、不被改写。
    """
    ctx = context if isinstance(context, dict) else {}
    player = _clean(ctx.get("player_input") or ctx.get("text"))
    parts = [PROMPT_PC_INTERACTION]
    extra = _clean(ctx.get("context"))
    if extra:
        parts.append(f"【上下文】\n{extra}")
    parts.append(f"【玩家输入】\n{player}")
    return [
        {"role": "system", "content": "\n\n".join(parts)},
        {"role": "user", "content": _USER_PROMPT},
    ]


def build_messages(player_input: str, context: str = "") -> list[dict]:
    """旧签名兼容：玩家输入 + 上下文字符串 → pc.interaction 消息。"""
    return build_interaction_messages(
        {"player_input": player_input, "context": context})


# ============================================================
# 旧 v2 形状兼容解析（parse_proposal / 旧 LLM 输出适配）
# ============================================================
def normalize_proposal(raw) -> dict:
    """校验并归一化旧 v2 提案 dict；形状不对/缺必填字段 → 空 dict。

    · intent ∈ INTENTS，modality ∈ MODALITIES（两者缺一不可）；
    · action 统一成 ``{kind, verb, target}`` 三键字符串（缺失按空串）；
    · confidence 非法/越界按 0.0（不因 confidence 拒绝，也不据此设阈值）。
    """
    if not isinstance(raw, dict):
        return {}
    intent = _clean(raw.get("intent")).lower()
    modality = _clean(raw.get("modality")).lower()
    if intent not in INTENTS or modality not in MODALITIES:
        return {}
    action_raw = raw.get("action")
    if isinstance(action_raw, dict):
        action = {
            "kind": _clean(action_raw.get("kind")).lower(),
            "verb": _clean(action_raw.get("verb")),
            "target": _clean(action_raw.get("target")),
        }
    else:
        action = {"kind": "", "verb": "", "target": ""}
    return {
        "intent": intent,
        "action": action,
        "modality": modality,
        "confidence": _confidence(raw.get("confidence")),
    }


def parse_proposal(text) -> dict:
    """兼容旧 v2 解析入口；坏 JSON / 非对象 / 缺字段 → 空 dict。"""
    raw_json = extract_json_object(str(text or ""))
    if not raw_json:
        return {}
    try:
        obj = json.loads(raw_json)
    except (ValueError, TypeError):
        return {}
    return normalize_proposal(obj)


# ============================================================
# pc.interaction 归一 / 解析
# ============================================================
def _legacy_payload(obj: dict) -> dict:
    """旧 v2 intent/action 形状 → pc.interaction payload（兼容适配）。"""
    intent = _clean(obj.get("intent")).lower()
    action = obj.get("action") if isinstance(obj.get("action"), dict) else {}
    kind = _clean(action.get("kind")).lower()
    op_map = {
        "acquire": "acquire", "drop": "drop", "move": "move",
        "use": "use", "observe": "examine", "other": "other",
    }
    operation = op_map.get(kind, "other")
    if intent in ("claim", "other"):
        operation = "other"
    modality = _clean(obj.get("modality")).lower() or "asserted"
    return {
        "actor": "pc",
        "target": _clean(action.get("target")),
        "operation": operation,
        "instrument": "",
        "destination": "",
        "completion": "attempted",
        "modality": modality,
        # 旧形状的 verb/intent 仅作兼容信息，不参与路由判定。
        "verb": _clean(action.get("verb")),
        "intent": intent,
    }


def normalize_interaction(raw) -> dict:
    """把原始 JSON 对象归一成 pc.interaction 提案 dict；不合法 → 空 dict。

    接受三种输入：
    · 新 schema（``payload`` 嵌套或扁平字段）；
    · ``{"proposal": {...}}`` 包装（proposal=null → 空 dict）；
    · 旧 v2 形状（intent/action）→ 同一 pc.interaction 形状（兼容）。
    """
    if not isinstance(raw, dict):
        return {}
    if "proposal" in raw and raw.get("proposal") is None:
        return {}
    obj = raw.get("proposal") if isinstance(raw.get("proposal"), dict) else raw
    if (not isinstance(obj.get("payload"), dict)
            and "operation" not in obj
            and ("action" in obj or "intent" in obj)):
        payload = _legacy_payload(obj)
    else:
        raw_payload = (obj.get("payload")
                       if isinstance(obj.get("payload"), dict) else obj)
        actor = _clean(raw_payload.get("actor")).lower() or "pc"
        if actor != "pc":
            return {}
        operation = _clean(raw_payload.get("operation")).lower() or "other"
        completion = _clean(raw_payload.get("completion")).lower() \
            or "attempted"
        if completion not in COMPLETIONS:
            return {}
        modality = _clean(raw_payload.get("modality")
                          or obj.get("modality")).lower() or "asserted"
        if modality not in INTERACTION_MODALITIES:
            return {}
        payload = {
            "actor": "pc",
            "target": _clean(raw_payload.get("target")),
            "operation": operation,
            "instrument": _clean(raw_payload.get("instrument")),
            "destination": _clean(raw_payload.get("destination")),
            "completion": completion,
            "modality": modality,
        }
    if payload.get("modality") not in INTERACTION_MODALITIES:
        return {}
    return {
        "type": PC_INTERACTION_EVENT_TYPE,
        "payload": payload,
        "quote": _clean(obj.get("quote") or raw.get("quote")),
        "confidence": _confidence(obj.get("confidence",
                                         raw.get("confidence"))),
    }


def parse_pc_interaction(raw, source, context=None):
    """统一内核 schema parser：LLM 文本 → EventProposal(pc.interaction)。"""
    blob = extract_json_object(str(raw or ""))
    if not blob:
        return _er.SchemaParseResult(
            json_ok=False, ok=False, error="no_json_object")
    try:
        obj = json.loads(blob)
    except (ValueError, TypeError):
        return _er.SchemaParseResult(
            json_ok=False, ok=False, error="json_error")
    if not isinstance(obj, dict):
        return _er.SchemaParseResult(
            json_ok=True, ok=False, error="proposal_not_object")
    if "proposal" in obj and obj.get("proposal") is None:
        return _er.SchemaParseResult(
            json_ok=True, ok=True, quote_ok=True, proposals=[])
    if isinstance(obj.get("proposal"), dict):
        obj = obj["proposal"]
    normalized = normalize_interaction(obj)
    if not normalized:
        return _er.SchemaParseResult(
            json_ok=True, ok=False, error="invalid_interaction")
    payload = dict(normalized["payload"])
    modality = _clean(payload.get("modality")).lower() or "asserted"
    source_quote = source.quote if isinstance(source, _er.Source) else ""
    quote = normalized.get("quote") or _clean(source_quote)
    if not _clean(source_quote) or not _er.quote_verbatim(quote, source_quote):
        return _er.SchemaParseResult(
            json_ok=True, ok=False, quote_ok=False,
            error="quote_not_verbatim" if quote else "quote_missing")
    proposal = _er.EventProposal(
        type=PC_INTERACTION_EVENT_TYPE,
        payload=payload,
        quote=quote,
        modality=modality,
        confidence=normalized.get("confidence", 0.0),
        source=source,
    )
    return _er.SchemaParseResult(
        json_ok=True, ok=True, quote_ok=True, proposals=[proposal],
        meta={"operation": _clean(payload.get("operation")),
              "completion": _clean(payload.get("completion")),
              "modality": modality})


def _ensure_schema_registered() -> None:
    """把 pc.interaction schema 注册进统一内核（幂等）。"""
    try:
        if _er.resolve_schema(PC_INTERACTION_EVENT_TYPE) is None:
            _er.register_schema(
                PC_INTERACTION_EVENT_TYPE,
                build_messages=build_interaction_messages,
                parse=parse_pc_interaction,
                requires_fact_authority=False)
    except Exception:      # noqa: BLE001 - 注册失败不阻断 import
        pass


_ensure_schema_registered()


# ============================================================
# 提取入口
# ============================================================
async def extract_interaction(llm, player_input, context: str = "", *,
                              temperature: float = 0.0,
                              timeout: float | None = None,
                              max_tokens: int | None = None,
                              round_no: int = 0, session: str = ""):
    """只读抽取：Source(user_input) → unified Extraction → EventProposal。

    · 返回 ``extract_route.ExtractionResult``；失败/坏 JSON/异常不抛；
    · 只读：不写 StateStore、不登记、不落盘；
    · 提取结果写入请求作用域（``extract_route.set_user_interactions``），
      供同轮 location P1 读取同一份提案；不写业务状态。
    """
    text = _clean(player_input)
    if llm is None or not text:
        return _er.ExtractionResult()
    source = _er.Source.user_input(
        position="player_input",
        round=round_no,
        session=session,
        quote=text,
        provenance={
            "module": "intent_semantic",
            "schema": PC_INTERACTION_EVENT_TYPE,
            "pipeline": "user_input",
            "round": int(round_no or 0),
        },
    )
    result = await _er.extract_events(
        llm, source, PC_INTERACTION_EVENT_TYPE,
        context={"player_input": text, "context": _clean(context)},
        timeout=timeout, temperature=temperature, max_tokens=max_tokens)
    try:
        _er.set_user_interactions(
            result.proposals, round_no=round_no, player_input=text)
    except Exception:      # noqa: BLE001 - 作用域写失败不影响抽取返回
        pass
    return result


async def extract_intent(llm, player_input, context: str = "",
                         *, temperature: float = 0.0, round_no: int = 0,
                         session: str = "") -> dict:
    """兼容入口：返回同时含旧 v2 键与 pc.interaction 键的提案 dict。

    任何失败/空输出/坏 JSON 一律返回 ``{}``（不抛）；消息/LLM 调用走统一
    内核 ``pc.interaction`` schema（不再有 acquire 专用 prompt/解析路径）。
    """
    text = _clean(player_input)
    if llm is None or not text:
        return {}
    try:
        result = await extract_interaction(
            llm, text, context, temperature=temperature,
            round_no=round_no, session=session)
    except Exception:      # noqa: BLE001 - 只读旁路失败一律返回空
        return {}
    if not result.proposals:
        return {}
    prop = result.proposals[0]
    payload = dict(prop.payload or {})
    operation = _clean(payload.get("operation")).lower()
    old_kind = "observe" if operation == "examine" else (operation or "other")
    old_intent = _clean(payload.get("intent")).lower()
    if old_intent not in INTENTS:
        if operation in INTERACTION_OPERATIONS and operation != "other":
            old_intent = "action"
        else:
            old_intent = "other"
    out = {
        "type": prop.type,
        "payload": payload,
        "quote": prop.quote,
        "confidence": prop.confidence,
        "provenance": prop.provenance,
        "source": (prop.source.to_dict()
                   if isinstance(prop.source, _er.Source) else None),
        "intent": old_intent,
        "action": {
            "kind": old_kind,
            "verb": _clean(payload.get("verb")),
            "target": _clean(payload.get("target")),
        },
        "modality": prop.modality,
    }
    return out
