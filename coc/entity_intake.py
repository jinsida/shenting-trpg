# -*- coding: utf-8 -*-
"""候选实体全量归属
================================================================

定位
----
补「先归属、后入册」的一段：**每轮草稿定稿后（`pre_persist`，
order=1.4：回检 AI 1.5 之前）**，对【用户本轮话】+【KP 草稿】做一次
「候选提及 → 程序匹配 → 未匹配分类 → 每个候选都有归属」的全量盘点：

  1. AI 抽候选（宁多不扣）：人 / 地点 / 物件 / 组织 / 代词 / 拿不准的称呼，
     每条 `{text, span, source, type_hint}`（span 由程序按原文定位给出）；
  2. 程序匹配（客观是否，不猜）：
     · 精确名 / 别名命中**唯一**已登记实体 → `bound`；
     · 同名/同别名命中**多个**实体，或最长子串命中多个实体 → `ambiguous`；
     · 无命中 → 进第 3 步（不在这里猜）。
  3. 未匹配交 AI 分类：`new_entity`（像新的人/地/物/组织）/
     `non_entity`（声音、情绪、动作、抽象）/ `ambiguous`（拿不准），每条给理由；
  4. 归属：每个候选必得 `bound|new_entity|non_entity|ambiguous` 之一；
     `new_entity` **只产 `pending_entity` 提案**，本模块不注册实体、不写条目；
     落册仍由既有 `entity_scan` / 结构化提取走，避免双写；
  5. 覆盖率：`coverage = 有归属候选 / 总候选`，连同报告落
     `state.typed_data.entity_intake`（本模块自有报告类型，只读审计面）。

为什么不直接注册
----------------
「`new_entity` 只产 `pending_entity` 提案，不直接注册；由既有
entity_scan/结构化提取落册，避免双写。」本模块因此**只读**实体表、只调
`entity_model.resolve_mention`，全文件没有任何 `create_entity` /
`add_entry` / `update_entity` 调用——「不直接写库」是结构性的，不靠开关。

接线（只落在 `pre_persist` 1.4）
--------------------------------
· 经 `coc/default_services.build_stage_hooks()` 装配
  `("pre_persist", entity_intake_hook, 1.4)`；开关
  `config.ENTITY_INTAKE_ENABLED` 缺省 0，钩子首行读取，关态一次判断直接
  返回：零 LLM 调用、零状态写入、零 trace（开关法：可禁用验证）。
· 1.4 在回检 AI（1.5）之前：回检第一遍若需要「本轮草稿已解析到哪些实体」，
  可直接复用本模块报告的 `bound_entity_ids`（只产出该字段，
  **不改回检路径**，避免顺手改出第二处语义）。
· 报告里的 `pending_entities` 是提案，不是登记；落册方读取提案后自行走
  注册路径（单写入口不变）。
· `engine/game_loop.py` 零 coc import：钩子是阶段钩子，只消费
  `ctx.state / ctx.player_input / ctx.round_text / ctx.round_no / ctx.llm /
  ctx.bus / ctx.llm_calls`，核心不认识本模块。

指代先行词
----------
本模块报告追加一个 `references[]` 字段：从候选行里挑出第三人称代词 /
指示式 / 的-描写式指称，交 `coc.reference_resolver` 逐条指认先行词；结果
（`status/antecedent_id/confidence/evidence/method`）只进本模块报告。
开关 `config.REFERENCE_RESOLVER_ENABLED` 缺省 0：关态零 LLM、零新增字段、
零 trace；开态只在报告面追加字段，**不注册实体、不写条目、不落册**。

pending 提案稳定集合
--------------------
本模块报告的 `pending_entities` 是**当轮提案**；开关
`config.ENTITY_INTAKE_PENDING_ENABLED` 打开时，报告生成后调用
`coc.pending_entity.ingest` 把提案并入独立状态类型 `entity_intake_pending`
（归一/同类型合并/同名异类型分开/语义变体只标 `variant_of`/生命周期）。
该存储只写自己的 typed_data，**不写 entity_entry、不建实体、不注册**；
开关缺省 0，关态零状态写入、零 trace、报告不追加 `pending_store` 字段。

pending 语义变体
----------------
开关 `config.ENTITY_INTAKE_PENDING_VARIANT_ENABLED` 打开时，在
`pending_entity.ingest` 之后调用 `coc.pending_variant.merge_variants`：
同类型 / 最近 N 轮 / 字面重叠或同场景的候选对交 AI 判 same|variant|
distinct|unknown；same/variant ∧ confidence ≥ 0.8 ∧ canonical 可定位 →
把被并行并进 canonical（只改 pending 行，保留 `merged_from`）。报告追加
`pending_variant` 字段；**不写 entity_entry、不建实体、不注册**。
开关缺省 0，关态零 LLM、零状态写入、零 trace、报告不追加该字段。

描写式指称
----------
`TYPE_HINTS` 加 `description`；抽取提示词枚举增加该类并给正反例（那个男人/
那条船/那本账本/戴面具的人 → description；老周/码头/银怀表/同顺栈 →
person/place/object/org）；归一保留 description（不再落 unknown）。

描写式指称整段抽取
--------------------
指称形态是「修饰语 + 的 + 名词」或「那/这 + 量词 + 修饰语 + 的 + 名词」时，
`text` 照原文抄**整段**、`type_hint` 记 `description`；正例覆盖三个不同形态
（站在门口的那个男人 / 封着口的旧信 / 靠在墙边的人）与「那+量词」例
（那盏没熄的灯）。

程序侧 `_locate` 按原文子串定位（抄整段则 span 覆盖整段），`TYPE_HINTS`
白名单、阈值、归属、落册一律不动；抽不抽得全是 AI 判断，引擎只做
事后校验（AI 判断权保留）。软调律（提示词 70-90%）不保证 100%，漏抽由后续
轮次补（有序度）。

设计依据
--------
· 分工原则：程序管客观是否——「这个称呼在已登记名字/别名里命中了谁、命中
  几个」是字面事实；「它像不像一个新实体」交给 AI 分类。程序不生成叙事、
  不改写称呼、不替 AI 决定 new_entity/non_entity。
· AI 判断权保留：程序只做匹配与枚举；AI 分类缺失/失败/非法时，程序不猜
  「大概是新实体」，一律落 `ambiguous` 并写明「程序兜底：分类不可用」——
  不接管判断，只保证「每个候选都有归属」这条硬约束。
· 盲 AI 原则：抽取与分类两个提示词只讲职责 / 判定口径 / 输出规范与它看到
  的信息；不提系统、程序、模块、下游处理；输出只含叙事字段（称呼 / 类别 /
  理由），不接收 entity_id 等内部字段。
· 有序度：LLM 超时 / JSON 坏 / 单条残缺 / 报告落盘失败 → 只 trace、不抛、
  不阻断本轮；抽取重发上限 1 次、分类重发上限 1 次，不重试循环。
· 剃刀原理：只建「抽候选 → 匹配 → 分类 → 归属 → 报告」一条链；不注册实体、
  不写条目、不改 KP 提示、不改 entity_scan 注册路径、不新增工具、不加 ctx
  槽位（报告即输出面）。
· 开关法：`ENTITY_INTAKE_ENABLED` 缺省 0；关态钩子不调 LLM、不写状态、
  不 trace，等价于未接入。
"""
from __future__ import annotations

import asyncio
import json
import re

import config  # noqa: E402  （开关 ENTITY_INTAKE_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （提及解析唯一口 resolve_mention，只读）
from coc import pending_entity as _pending_entity  # noqa: E402  （提案去重/生命周期；开关缺省 0）
from coc import pending_variant as _pending_variant  # noqa: E402  （pending 语义变体合并；开关缺省 0）
from coc import reference_resolver as _reference_resolver  # noqa: E402  （指代先行词解析；开关缺省 0）
from coc.entity_scan import known_entities as _known_entities  # noqa: E402  （已登记名字/别名单源，只读）
from coc.entity_scan import normalize_mention as _normalize_mention  # noqa: E402  （称呼归一单源）
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先，多实例同进程不串台）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "entity_intake"
STATE_TYPE = "entity_intake"        # 报告落点（扩展类型，register_type 幂等）
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
KEEP_ROUNDS = 20                    # 报告保留轮数（够回看 + 防无限膨胀）

# ---- 候选类别 ----
# description 覆盖描写式指称（
# 那个男人 / 那条船 / 那本账本 / 戴面具的人）；枚举外仍归 unknown。
TYPE_HINTS = ("person", "place", "object", "org", "description", "pronoun",
              "unknown")
SOURCE_INPUT, SOURCE_DRAFT = "input", "draft"
SOURCES = (SOURCE_INPUT, SOURCE_DRAFT)

# ---- 归属枚举（每个候选必有其一）----
ATTR_BOUND = "bound"
ATTR_NEW_ENTITY = "new_entity"
ATTR_NON_ENTITY = "non_entity"
ATTR_AMBIGUOUS = "ambiguous"
ATTRIBUTIONS = (ATTR_BOUND, ATTR_NEW_ENTITY, ATTR_NON_ENTITY, ATTR_AMBIGUOUS)
# AI 只对其三分类（bound 由程序匹配给出，不交 AI）
CLASSIFICATIONS = (ATTR_NEW_ENTITY, ATTR_NON_ENTITY, ATTR_AMBIGUOUS)
# 分类没给理由时的程序注记（不空着，也不替 AI 编理由）
MISSING_REASON = "（分类未给理由）"
# 分类不可用时的兜底理由（程序不猜 new_entity/non_entity）
FALLBACK_REASON = "程序兜底：未匹配且分类不可用"

# 归属提案（只产 pending_entity，不注册）
PROPOSAL_KIND = "pending_entity"
PROPOSAL_STATUS = "pending"
# 仅作提案的**类型提示**（不是登记决定；落册方按自己的口径取用/覆盖）
TYPE_HINT_TO_ETYPE = {
    "person": "npc",
    "place": "place",
    "object": "item",
    "org": "unknown",
    # description（描写式指称）不是实体类型 → 不映射 etype（提案里留空，
    # 由落册方按自己的口径取用/覆盖；见 pending_entity.normalize_type）。
}

# ---- 输入/候选上限（宁多，但防 prompt 与报告无限膨胀）----
MAX_INPUT_CHARS = 4000              # 送抽取的用户话上限（只截断，不改写）
MAX_DRAFT_CHARS = 6000              # 送抽取的草稿上限（与回检/写回同口径）
MAX_CANDIDATES = 60                 # 单轮候选上限（超出截断并在报告记 truncated）
MAX_CANDIDATE_CHARS = 40            # 单条称呼原文上限（只截断，不改写）
MAX_FIELD_CHARS = 200
MAX_REASON_CHARS = 200
MAX_NAME_CHARS = 20                 # 提案名上限（与 entity_scan 新建实体名同口径）
MAX_AMBIGUOUS_CANDIDATES = 8        # ambiguous 归属里最多带几个候选实体
MENTION_MIN_SUBSTRING_CHARS = 2     # 子串命中下限（与 entity_model.resolve_mention 同口径）
CLASSIFY_ITEM_MAX_CHARS = 80        # 送分类单条称呼上限

# ---- LLM 调用参数（抽取一次、分类一次；JSON 坏各重发 1 次）----
EXTRACT_TEMPERATURE = 0.0
EXTRACT_MAX_TOKENS = 1600
EXTRACT_TIMEOUT = 25.0
EXTRACT_ATTEMPTS = 2
CLASSIFY_TEMPERATURE = 0.0
CLASSIFY_MAX_TOKENS = 1400
CLASSIFY_TIMEOUT = 25.0
CLASSIFY_ATTEMPTS = 2
RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"

# 称呼两端常带的引号/括号/句读（只在匹配 key 上剥；报告里保留原文）
_SPACE_RE = re.compile(r"\s+")


# ============================================================
# 小工具 / 开关 / llm 句柄
# ============================================================
def _text(value, limit: int = MAX_FIELD_CHARS) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _key(text) -> str:
    """匹配用 key：归一（剥两端引号/句读）+ 去全部空白。

    只做「同一个称呼的书写差异」归一，不做近义归并（近义/别名指认是 AI 的
    职责，程序不猜）。span 与匹配都以**原文**为记录面，key 只用于比较。
    """
    return _SPACE_RE.sub("", _normalize_mention(text))


def enabled() -> bool:
    """开关：ENTITY_INTAKE_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "ENTITY_INTAKE_ENABLED", False))


def bind_llm(llm) -> None:
    """装配时绑定主 llm 实例（coc/assembly 注入同一实例，零旁路）。"""
    global _LLM
    _LLM = llm


_LLM = None


def _llm_now():
    """当前该用的 llm：请求作用域（llm_scope）优先，无作用域回退 bind_llm。"""
    _scoped = _llm_scope.get_current()
    return _scoped if _scoped is not None else _LLM


def _llm_handle(llm):
    """钩子直传的 llm 优先（与主 KP 同实例）；无则走当前作用域/绑定的兜底。"""
    return llm if llm is not None else _llm_now()


# ============================================================
# 提示词（内部整理员/分类员：只读叙事、只出标注，不写叙事）
# ============================================================
# 盲 AI 纪律：只讲职责 / 看到的材料 / 输出规范；不提系统、程序、模块、下游。
EXTRACT_SYSTEM = (
    "你是这个跑团故事的提及标注员。你不写故事，只做标注。\n"
    "读【用户本轮话】和【KP 草稿】，把里面所有可能是实体的提及都标出来："
    "人、地点、物件、组织，也包括代词（他/她/它/他们）和"
    "描写式指称（那个男人 / 那条船 / 戴面具的人）。\n"
    "\n"
    "宁可多标，不要漏：拿不准是不是实体也标上，后面的判断再筛；"
    "同一个人/物在同一段里用不同叫法，各标一条。\n"
    "每条给三项：\n"
    "- text：原文里出现的那个称呼，照原话逐字摘；不改写、不补全、不合并、"
    "不解释；一条只摘一个称呼；\n"
    "- type_hint：从下面几类里选一个（前四类是有名字/具体称谓的，"
    "后三类是没给名字的）：\n"
    "  · person（人）：老周；\n"
    "  · place（地点）：码头；\n"
    "  · object（物件）：银怀表；\n"
    "  · org（组织、团体、机构）：同顺栈；\n"
    "  · description（描写式指称：用特征或指示词指某个具体对象，"
    "但没给出名字）：那个男人、那条船、那本账本、戴面具的人；\n"
    "  · pronoun（代词，含指示代词）：他 / 她 / 它 / 那个地方；\n"
    "  · unknown（拿不准）。\n"
    "  对照：老周→person、码头→place、银怀表→object、同顺栈→org；"
    "那个男人→description（不是 person）、那条船→description（不是 place）、"
    "那本账本→description（不是 object）、戴面具的人→description（不是 person）。\n"
    "带修饰的指称要抄整段，别只摘中心名词：形态是「修饰语 + 的 + 名词」或"
    "「那/这 + 量词 + 修饰语 + 的 + 名词」时，text 照原文抄整段，"
    "type_hint 记 description。\n"
    "  例：站在门口的那个男人（不是「男人」）、封着口的旧信（不是「信」）、"
    "靠在墙边的人（不是「人」）、那盏没熄的灯（不是「那盏灯」）。\n"
    "- source：这条来自 input（【用户本轮话】）还是 draft（【KP 草稿】）。\n"
    "\n"
    "不要判断它是新人物还是旧人物，不要给理由，不要输出别的字段。\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"candidates":[{"text":"...","type_hint":"person|place|object|org|'
    'description|pronoun|unknown","source":"input|draft"}]}'
)

CLASSIFY_SYSTEM = (
    "你是这个跑团故事的称呼整理员。你不写故事，只做归类。\n"
    "下面的称呼，是在【用户本轮话】和【KP 草稿】里出现、但没在既有名单里"
    "找到对应项的那些。逐个判断它属于哪一类：\n"
    "- new_entity：像一个**新出现的**具体的人、地点、物件或组织"
    "（有名字或唯一辨识特征，以后值得记住）；\n"
    "- non_entity：不是实体——声音、气味、情绪、感觉、动作、抽象概念、"
    "泛称（如「声响」「寒意」「脚步声」「往事」）；\n"
    "- ambiguous：拿不准。\n"
    "\n"
    "每条给 reason：一句话说清判断依据（点出原文里的一处线索），"
    "不要用「系统」「程序」「数据库」「名单」这类词。\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"classifications":[{"text":"...","verdict":"new_entity|non_entity|'
    'ambiguous","reason":"..."}]}'
)


def build_extract_messages(player_input, draft) -> list[dict]:
    """用户本轮话 + KP 草稿 → 抽取 messages（纯函数，测试直调）。"""
    user = "\n".join([
        "【用户本轮话】",
        _text(player_input, MAX_INPUT_CHARS) or "（无）",
        "",
        "【KP 草稿】",
        _text(draft, MAX_DRAFT_CHARS) or "（无）",
        "",
        "请按协议只输出 JSON。",
    ])
    return [{"role": "system", "content": EXTRACT_SYSTEM},
            {"role": "user", "content": user}]


def _render_unmatched(unmatched: list[dict]) -> str:
    lines: list[str] = []
    for i, row in enumerate(unmatched or [], start=1):
        text = _text((row or {}).get("text"), CLASSIFY_ITEM_MAX_CHARS)
        hint = _text((row or {}).get("type_hint"), 40) or "unknown"
        lines.append(f"{i}. {text}（{hint}）")
    return "\n".join(lines) if lines else "（无）"


def build_classify_messages(player_input, draft,
                            unmatched: list[dict]) -> list[dict]:
    """用户本轮话 + 草稿 + 未匹配称呼 → 分类 messages（纯函数）。"""
    user = "\n".join([
        "【用户本轮话】",
        _text(player_input, MAX_INPUT_CHARS) or "（无）",
        "",
        "【KP 草稿】",
        _text(draft, MAX_DRAFT_CHARS) or "（无）",
        "",
        "【待归类称呼】",
        _render_unmatched(unmatched),
        "",
        "每个称呼给一条，不新增、不遗漏；请按协议只输出 JSON。",
    ])
    return [{"role": "system", "content": CLASSIFY_SYSTEM},
            {"role": "user", "content": user}]


# ============================================================
# 解析（纯函数）
# ============================================================
def parse_candidates(raw) -> tuple[list[dict], str, int]:
    """LLM 自由文本 → (candidates, error, dropped)。

    · 用 `engine.json_extract.extract_json_object` 抠第一个平衡 JSON；
    · 只收 `candidates` 列表里的对象；每项只取 text/type_hint/source；
    · text 空 → 丢（无法归属）；同一 (source, text) 重复 → 丢；
    · 单轮最多 MAX_CANDIDATES 条，超出也计入 dropped（报告会标 truncated）；
    · 永远不抛出。错误码：no_json / json_decode:* / not_object /
      candidates_not_list。
    """
    obj = _extract_json(str(raw or ""))
    if not obj:
        return [], "no_json", 0
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return [], f"json_decode:{type(e).__name__}", 0
    if not isinstance(data, dict):
        return [], "not_object", 0
    raw_items = data.get("candidates")
    if not isinstance(raw_items, (list, tuple)):
        return [], "candidates_not_list", 0
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    dropped = 0
    for item in raw_items:
        if not isinstance(item, dict):
            dropped += 1
            continue
        text = _text(item.get("text"), MAX_CANDIDATE_CHARS)
        if not text:
            dropped += 1
            continue
        source = _text(item.get("source"), 20).lower()
        if source not in SOURCES:
            source = ""                # 不猜来源：定位阶段按原文找，找不到留空
        key = (source, text)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        hint = _text(item.get("type_hint"), 40).lower()
        if hint not in TYPE_HINTS:
            hint = "unknown"           # 枚举外归这里（不丢候选，只是不细分）
        out.append({"text": text, "type_hint": hint, "source": source})
        if len(out) >= MAX_CANDIDATES:
            break
    # dropped = AI 给了但没进候选表的条数（非对象/空称呼/重复/超上限截断）
    dropped = len(raw_items) - len(out)
    return out, "", dropped


def parse_classifications(raw) -> tuple[dict, str, int]:
    """LLM 自由文本 → ({key: {verdict, reason, text}}, error, dropped)。

    · 只收 `classifications` 列表里的对象；verdict 必须在三分类内，否则丢；
    · key = `_key(text)`（与候选匹配同一归一）；同 key 先到先得；
    · reason 可空（应用阶段写固定注记，不替 AI 编理由）；
    · 永远不抛出。错误码同 parse_candidates（后缀 classifications_*）。
    """
    obj = _extract_json(str(raw or ""))
    if not obj:
        return {}, "no_json", 0
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return {}, f"json_decode:{type(e).__name__}", 0
    if not isinstance(data, dict):
        return {}, "not_object", 0
    raw_items = data.get("classifications")
    if not isinstance(raw_items, (list, tuple)):
        return {}, "classifications_not_list", 0
    out: dict[str, dict] = {}
    dropped = 0
    for item in raw_items:
        if not isinstance(item, dict):
            dropped += 1
            continue
        text = _text(item.get("text"), MAX_CANDIDATE_CHARS)
        key = _key(text)
        if not key:
            dropped += 1
            continue
        verdict = _text(item.get("verdict"), 40).lower()
        if verdict not in CLASSIFICATIONS:
            dropped += 1               # 枚举外不猜（应用阶段落兜底 ambiguous）
            continue
        if key in out:
            dropped += 1
            continue
        out[key] = {"text": text, "verdict": verdict,
                    "reason": _text(item.get("reason"), MAX_REASON_CHARS)}
    return out, "", dropped


def _align_item_key(text) -> str:
    """分类项 key 的宽容对齐：去掉 AI 常顺带抄回的编号与尾部类别括号。

    只做**字符串对齐**（「1. 账房先生（person）」→「账房先生」），不改判定、
    不做近义归并；真正的语义判断仍来自 AI 的 verdict。
    """
    s = str(text or "").strip()
    s = re.sub(r"^\s*\d+\s*[.、:：)）\-]\s*", "", s)
    s = re.sub(r"\s*[（(][^（）()]{0,24}[）)]\s*$", "", s)
    return _key(s)


def align_classifications(rows: list[dict], classified: dict) -> dict:
    """把 AI 分类项对齐到未匹配候选的 key（纯字符串对齐，不猜判定）。

    ① 精确 `_key` 命中 → 直接用；
    ② 精确对不上的，用 `_align_item_key`（剥编号/尾部类别括号）再对一次；
    ③ 仍对不上时，若某条 AI 文本的 key **唯一包含**该候选 key（≥2 字），按它
       对齐——AI 偶尔会把称呼写进一句短话里；多个候选/多项能对应 → 不猜。
    返回 `{candidate_key: {text, verdict, reason}}`；未匹配项保持缺省
    （应用阶段落 ambiguous + 程序兜底理由，不替 AI 编分类）。
    """
    out: dict = {}
    used: set[str] = set()
    pending: list[str] = []
    for row in rows or []:
        if row.get("attribution") in ATTRIBUTIONS:
            continue
        key = _key(row.get("text"))
        if key and key not in pending:
            pending.append(key)
    # ① 精确
    for key in list(pending):
        if key in (classified or {}):
            out[key] = classified[key]
            used.add(key)
    # ② 去编号/尾部类别括号的精确
    for key in list(pending):
        if key in out:
            continue
        for item_key, item in (classified or {}).items():
            if item_key in used:
                continue
            if _align_item_key(item.get("text")) == key:
                out[key] = item
                used.add(item_key)
                break
    # ③ 唯一包含（只对仍缺的候选；不唯一就不猜）
    for key in list(pending):
        if key in out or len(key) < MENTION_MIN_SUBSTRING_CHARS:
            continue
        hits = [ik for ik in (classified or {})
                if ik not in used and len(ik) >= MENTION_MIN_SUBSTRING_CHARS
                and key in ik]
        if len(hits) == 1:
            out[key] = classified[hits[0]]
            used.add(hits[0])
    return out


# ============================================================
# 程序匹配（只读：已登记名字/别名；不新建、不写）
# ============================================================
def registry_entries(state) -> list[dict]:
    """读已登记名字/别名 → `[{key, display, entity_id, kind, order}]`。

    · 单源 = `entity_scan.known_entities`（core.name + core.aliases +
      entity_entry kind=alias，已去重、已把名字从别名里剔掉）；
    · 只读；读不到/坏档 → []（有序度：不为读失败制造新故障）。
    """
    try:
        known = _known_entities(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for order, ent in enumerate(known or []):
        if not isinstance(ent, dict):
            continue
        eid = _text(ent.get("id"), 80)
        if not eid:
            continue
        name_key = _key(ent.get("name"))
        display = _text(_normalize_mention(ent.get("name")), MAX_NAME_CHARS)
        if name_key:
            sig = ("name", name_key, eid)
            if sig not in seen:
                seen.add(sig)
                out.append({"key": name_key, "display": display,
                            "entity_id": eid, "kind": "name", "order": order})
        for alias in ent.get("aliases") or []:
            alias_key = _key(alias)
            if not alias_key or alias_key == name_key:
                continue
            sig = ("alias", alias_key, eid)
            if sig in seen:
                continue
            seen.add(sig)
            out.append({"key": alias_key,
                        "display": _text(_normalize_mention(alias),
                                         MAX_NAME_CHARS),
                        "entity_id": eid, "kind": "alias", "order": order})
    return out


def _ambiguous_result(rows: list[dict], matched: str) -> dict:
    """多候选 → ambiguous 归属（带候选实体名单，按出现序去重取前 8）。"""
    names: dict[str, str] = {}
    for row in rows:
        names.setdefault(row["entity_id"], row["display"])
    picked = [{"entity_id": eid, "name": name}
              for eid, name in list(names.items())[:MAX_AMBIGUOUS_CANDIDATES]]
    shown = "、".join(f"{p['name']}({p['entity_id']})" for p in picked)
    return {"status": ATTR_AMBIGUOUS, "matched": matched,
            "candidates": picked,
            "reason": f"程序匹配到多个候选：{shown}"[:MAX_REASON_CHARS]}


def match_mention(state, text, registry: list[dict] | None = None) -> dict:
    """把一个候选称呼匹配到已登记实体：唯一 → bound；多候选 → ambiguous；无 → unmatched。

    判据（按优先级）：
      ① 精确名命中：唯一实体 → bound；多个实体同名 → ambiguous；
      ② 精确别名命中：唯一实体 → bound；多个实体同别名 → ambiguous
         （名字硬于别名：已有实体把该词当名字时，不再按别名歧义处理，
         与 entity_scan._build_index 同口径）；
      ③ 最长子串命中（≥2 字）：唯一实体 → 交 `entity_model.resolve_mention`
         复核后 bound；多个实体并列最长 → ambiguous；
      ④ 无命中 → unmatched（不猜，交 AI 分类）。

    返回 `{status, matched?, matched_by?, entity_id?, candidates?, reason?}`。
    只读：不写 state、不建实体；空称呼 → unmatched。
    """
    k = _key(text)
    if not k:
        return {"status": "unmatched", "reason": "空称呼"}
    reg = registry if registry is not None else registry_entries(state)
    if not reg:
        return {"status": "unmatched", "reason": "无已登记实体"}

    names = [e for e in reg if e["kind"] == "name" and e["key"] == k]
    name_ids = {e["entity_id"] for e in names}
    if len(name_ids) == 1:
        e = names[0]
        return {"status": ATTR_BOUND, "entity_id": e["entity_id"],
                "matched": e["display"], "matched_by": "name"}
    if len(name_ids) > 1:
        return _ambiguous_result(names, names[0]["display"])

    aliases = [e for e in reg if e["kind"] == "alias" and e["key"] == k]
    alias_ids = {e["entity_id"] for e in aliases}
    if len(alias_ids) == 1:
        e = aliases[0]
        return {"status": ATTR_BOUND, "entity_id": e["entity_id"],
                "matched": e["display"], "matched_by": "alias"}
    if len(alias_ids) > 1:
        return _ambiguous_result(aliases, aliases[0]["display"])

    # ③ 最长子串：先按 key 找全部命中，取最长；并列最长且不同实体 → ambiguous
    best_len = 0
    best: list[dict] = []
    for e in reg:
        if len(e["key"]) < MENTION_MIN_SUBSTRING_CHARS:
            continue
        if e["key"] not in k:
            continue
        if len(e["key"]) > best_len:
            best_len = len(e["key"])
            best = [e]
        elif len(e["key"]) == best_len:
            best.append(e)
    if not best:
        return {"status": "unmatched", "reason": "无匹配"}
    best_ids = {e["entity_id"] for e in best}
    if len(best_ids) > 1:
        return _ambiguous_result(best, best[0]["display"])

    # 唯一实体：以 resolve_mention 的结果为准（程序匹配的统一口）
    hit = None
    try:
        hit = _entity_model.resolve_mention(state, str(text or ""))
    except Exception:      # noqa: BLE001 - 只读防呆：解析失败按程序匹配结果落
        hit = None
    if isinstance(hit, dict) and hit.get("entity_id"):
        return {"status": ATTR_BOUND, "entity_id": _text(hit.get("entity_id"), 80),
                "matched": _text(hit.get("matched"), MAX_NAME_CHARS)
                or best[0]["display"],
                "matched_by": _text(hit.get("matched_by"), 20) or best[0]["kind"]}
    e = best[0]
    return {"status": ATTR_BOUND, "entity_id": e["entity_id"],
            "matched": e["display"], "matched_by": e["kind"]}


# ============================================================
# 候选定位 + 归属（程序侧，纯逻辑）
# ============================================================
def _locate(text: str, blob: str):
    """原文定位 → [start, end)；找不到 → None（不猜位置）。"""
    if not text or not blob:
        return None
    idx = blob.find(text)
    if idx < 0:
        stripped = _normalize_mention(text)
        if stripped and stripped != text:
            idx = blob.find(stripped)
            if idx >= 0:
                return [idx, idx + len(stripped)]
        return None
    return [idx, idx + len(text)]


def prepare_candidates(state, candidates, player_input="", draft="",
                       registry: list[dict] | None = None) -> list[dict]:
    """候选 → 带 span/source/程序匹配结果的归属行（仍可能留空待 AI 分类）。

    · span：按声明的 source 在对应原文里定位；声明 source 找不到时，按
      input→draft 顺序找一次并纠正 source（纯客观位置修正）；都找不到 →
      span=None（多抓不扣：仍保留该候选继续归属）；
    · 程序匹配：见 `match_mention`；bound/ambiguous 在这里定；unmatched 留
      `attribution=""`，等 `apply_classifications`。
    """
    reg = registry if registry is not None else registry_entries(state)
    rows: list[dict] = []
    for cand in candidates or []:
        text = _text((cand or {}).get("text"), MAX_CANDIDATE_CHARS)
        if not text:
            continue
        source = _text((cand or {}).get("source"), 20)
        if source not in SOURCES:
            source = ""
        span = None
        blob = player_input if source == SOURCE_INPUT else draft if source == SOURCE_DRAFT else ""
        if blob:
            span = _locate(text, blob)
        if span is None:
            # 声明来源对不上：按 input → draft 找一次（只改来源标注，不删候选）
            for candidate_source, candidate_blob in ((SOURCE_INPUT, player_input),
                                                     (SOURCE_DRAFT, draft)):
                found = _locate(text, candidate_blob)
                if found is not None:
                    source, span = candidate_source, found
                    break
        row = {"text": text,
               "type_hint": _text((cand or {}).get("type_hint"), 40) or "unknown",
               "source": source,
               "span": span,
               "attribution": "",
               "entity_id": "",
               "matched": "",
               "matched_by": "",
               "candidates": [],
               "reason": ""}
        hit = match_mention(state, text, reg)
        if hit.get("status") == ATTR_BOUND:
            row.update(attribution=ATTR_BOUND,
                       entity_id=_text(hit.get("entity_id"), 80),
                       matched=_text(hit.get("matched"), MAX_NAME_CHARS),
                       matched_by=_text(hit.get("matched_by"), 20))
        elif hit.get("status") == ATTR_AMBIGUOUS:
            row.update(attribution=ATTR_AMBIGUOUS,
                       matched=_text(hit.get("matched"), MAX_NAME_CHARS),
                       candidates=list(hit.get("candidates") or []),
                       reason=_text(hit.get("reason"), MAX_REASON_CHARS))
        rows.append(row)
    return rows


def apply_classifications(rows: list[dict], classified: dict,
                          error: str = "") -> list[dict]:
    """把 AI 分类结果写进未匹配行；缺项/非法 → ambiguous + 程序兜底理由。

    硬约束：返回时**每一行**都有
    `attribution ∈ ATTRIBUTIONS`。程序不猜 new_entity/non_entity：
    只有 AI 明确给出三分类之一才采用；其余一律 ambiguous。
    """
    for row in rows or []:
        if row.get("attribution") in ATTRIBUTIONS:
            continue
        item = (classified or {}).get(_key(row.get("text")))
        verdict = _text((item or {}).get("verdict"), 40)
        if verdict in CLASSIFICATIONS:
            row["attribution"] = verdict
            row["reason"] = (_text((item or {}).get("reason"), MAX_REASON_CHARS)
                             or MISSING_REASON)
        else:
            row["attribution"] = ATTR_AMBIGUOUS
            row["reason"] = (f"{FALLBACK_REASON}"
                             f"（{error}）" if error else FALLBACK_REASON)[
                                 :MAX_REASON_CHARS]
            row["fallback"] = True
    return rows


def build_pending_entities(rows: list[dict], round_no: int) -> list[dict]:
    """new_entity 行 → `pending_entity` 提案（只产提案，不注册、不写条目）。

    形状对齐结构化提取的 pending_entity（id/round/kind/name/etype/status/refs），
    另带 type_hint/source/span/reason 供落册方取舍。`etype_hint` 只是
    提示（person→npc / place→place / object→item / org→unknown），落册方按
    自己的口径取用或覆盖，本模块不替它决定。
    """
    out: list[dict] = []
    r = int(round_no or 0)
    for i, row in enumerate(rows or [], start=1):
        if row.get("attribution") != ATTR_NEW_ENTITY:
            continue
        hint = _text(row.get("type_hint"), 40) or "unknown"
        name = _text(row.get("text"), MAX_NAME_CHARS)
        if not name:
            continue
        out.append({
            "id": f"intake_{r}_{i:02d}",
            "round": r,
            "kind": PROPOSAL_KIND,
            "name": name,
            "etype_hint": TYPE_HINT_TO_ETYPE.get(hint, ""),
            "type_hint": hint,
            "source": _text(row.get("source"), 20),
            "span": list(row.get("span") or []) or None,
            "reason": _text(row.get("reason"), MAX_REASON_CHARS),
            "status": PROPOSAL_STATUS,
            "refs": 0,
        })
    return out


def summarize(rows: list[dict], dropped: int = 0,
              truncated: bool = False) -> dict:
    """归属行 → counts + coverage。

    coverage = 有归属候选 / 总候选；空轮（0/0）按满覆盖 1.0 记（空真），
    不把「无候选」误报成漏归属。`unattributed` 是防御计数：正常恒 0。
    """
    counts = {"candidates": len(rows or []), "bound": 0, "new_entity": 0,
              "non_entity": 0, "ambiguous": 0, "unmatched": 0,
              "attributed": 0, "unattributed": 0, "fallback": 0,
              "dropped": int(dropped or 0)}
    for row in rows or []:
        attr = row.get("attribution")
        if attr in ATTRIBUTIONS:
            counts[attr] = counts.get(attr, 0) + 1
            counts["attributed"] += 1
        else:
            counts["unattributed"] += 1
        if attr in (ATTR_NEW_ENTITY, ATTR_NON_ENTITY, ATTR_AMBIGUOUS):
            counts["unmatched"] += 1
        if row.get("fallback"):
            counts["fallback"] += 1
    total = counts["candidates"]
    coverage = (counts["attributed"] / total) if total else 1.0
    return {"counts": counts, "coverage": round(coverage, 6),
            "coverage_basis": "有归属候选/总候选（空轮 0/0 记 1.0）",
            "truncated": bool(truncated)}


# ============================================================
# LLM 调用（聚合一次非流式消费；失败不抛）
# ============================================================
async def _stream_text(llm, messages, *, temperature, max_tokens,
                       timeout) -> tuple[str, str]:
    """聚合一次 LLM 文本 → ``(raw, err)``；永不抛。

    故障（异常/超时）→
    ``err="llm_failure:<类型>"``，与「空响应/JSON 不合规」分开。
    """
    raw = ""

    async def _run():
        nonlocal raw
        async for ev in llm.stream_chat(
                messages, None, temperature=temperature,
                max_tokens=max_tokens, allow_empty=True):
            if ev.get("type") == "delta":
                raw += str(ev.get("text") or "")
            elif ev.get("type") == "stream_reset":
                raw = ""

    try:
        await asyncio.wait_for(_run(), timeout=timeout)
    except asyncio.TimeoutError:
        return "", "llm_failure:TimeoutError"
    except Exception as e:      # noqa: BLE001 - 判读失败按「本轮不归属」处理
        return "", f"llm_failure:{type(e).__name__}"
    return raw, ""


async def extract_candidates(llm, player_input, draft,
                             trace=None) -> tuple[list[dict], str, int, int]:
    """调一次抽取（JSON 坏最多重发 1 次）→ (candidates, error, calls, dropped)。

    永不抛异常：超时/异常/空响应 → ([], error, calls, 0)。
    """
    msgs = build_extract_messages(player_input, draft)
    err = "no_attempt"
    calls = 0
    dropped = 0
    for attempt in range(EXTRACT_ATTEMPTS):
        calls += 1
        raw, lerr = await _stream_text(llm, msgs, temperature=EXTRACT_TEMPERATURE,
                                       max_tokens=EXTRACT_MAX_TOKENS,
                                       timeout=EXTRACT_TIMEOUT)
        if lerr:
            err = lerr
            if trace is not None:
                trace("llm_failure", f"候选抽取 {lerr}")
            break
        if not raw.strip():
            err = "empty_response"
            break                      # 超时/异常/空响应不重发
        candidates, err, dropped = parse_candidates(raw)
        if not err:
            return candidates, "", calls, dropped
        if trace is not None:
            trace("extract_retry",
                  f"候选抽取不可用（{err}），attempt={attempt + 1}")
        if attempt + 1 < EXTRACT_ATTEMPTS:
            msgs = [dict(m) for m in msgs]
            msgs[-1]["content"] = str(msgs[-1]["content"]) + RETRY_NUDGE
    return [], err, calls, dropped


async def classify_unmatched(llm, player_input, draft, unmatched: list[dict],
                             trace=None) -> tuple[dict, str, int]:
    """调一次分类（JSON 坏最多重发 1 次）→ (classified, error, calls)。

    classified = `{key: {text, verdict, reason}}`；永不抛异常。
    """
    if not unmatched:
        return {}, "", 0
    msgs = build_classify_messages(player_input, draft, unmatched)
    err = "no_attempt"
    calls = 0
    for attempt in range(CLASSIFY_ATTEMPTS):
        calls += 1
        raw, lerr = await _stream_text(llm, msgs, temperature=CLASSIFY_TEMPERATURE,
                                       max_tokens=CLASSIFY_MAX_TOKENS,
                                       timeout=CLASSIFY_TIMEOUT)
        if lerr:
            err = lerr
            if trace is not None:
                trace("llm_failure", f"未匹配分类 {lerr}")
            break
        if not raw.strip():
            err = "empty_response"
            break
        classified, err, _dropped = parse_classifications(raw)
        if not err:
            return classified, "", calls
        if trace is not None:
            trace("classify_retry",
                  f"未匹配分类不可用（{err}），attempt={attempt + 1}")
        if attempt + 1 < CLASSIFY_ATTEMPTS:
            msgs = [dict(m) for m in msgs]
            msgs[-1]["content"] = str(msgs[-1]["content"]) + RETRY_NUDGE
    return {}, err, calls


# ============================================================
# 报告落盘（本模块自有扩展类型；不碰 entity/entity_entry）
# ============================================================
def _ensure_type(state) -> None:
    """注册报告类型（幂等；扩展类型，不进冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="候选实体全量归属报告（last/rounds；只读审计，不参与叙事）")


def _save_report(state, report: dict) -> None:
    """落报告：last 覆盖 + rounds 追加（保留最近 KEEP_ROUNDS 轮）。"""
    _ensure_type(state)
    rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    rounds = [r for r in rounds if isinstance(r, dict)]
    rounds.append(report)
    state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                   rounds[-KEEP_ROUNDS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, source=MODULE_NAME)


def last_report(state) -> dict:
    """读最近一轮报告（供回检/审计/脚本只读）；无记录/坏档 → {}。"""
    try:
        raw = state.get_data(STATE_TYPE, REPORT_LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return raw if isinstance(raw, dict) else {}


def last_bound_entity_ids(state) -> list[str]:
    """最近一轮 `bound_entity_ids`（回检第一遍可复用的只读口）。"""
    rep = last_report(state)
    ids = rep.get("bound_entity_ids")
    return [str(i) for i in ids] if isinstance(ids, list) else []


# ============================================================
# 一轮完整流程（抽 → 匹配 → 分类 → 归属 → 报告）
# ============================================================
async def run_intake(state, player_input, draft, round_no: int = 0,
                     llm=None, bus=None, save: bool = True,
                     messages=None) -> dict:
    """跑一轮候选实体全量归属；返回报告 dict，永不抛异常。

    `save=True` 时把报告落 `state.typed_data.entity_intake`（本模块唯一写入面，
    只写自己的报告类型）；`save=False` 供测试/复核——两条路径都不注册实体、
    不写条目。

    `messages` 只供指代 resolver 取「近 6 轮 HIS 原文」（档内 role/content
    列表；缺省 None = 无历史）；不参与实体抽取/分类。

    报告结构（摘要）::

        {round, input_len, draft_len, candidates[], counts{}, coverage,
         bound_entity_ids[], pending_entities[], extract_error,
         classify_error, llm_calls, skipped?, report_error?,
         references[]?, reference_counts?, reference_coverage?,
         reference_error?, reference_llm_calls?, reference_truncated?}

    `references` 只在 `REFERENCE_RESOLVER_ENABLED=1` 时追加。
    `candidates[]` 每行：{text, type_hint, source, span, attribution,
    entity_id, matched, matched_by, candidates[], reason, fallback?}
    """
    r = int(round_no or 0)
    input_text = "" if str(player_input or "").strip() in ("", "__START__") \
        else str(player_input or "")
    input_text = input_text[:MAX_INPUT_CHARS]
    draft_text = str(draft or "")[:MAX_DRAFT_CHARS]
    report: dict = {"round": r, "input_len": len(input_text),
                    "draft_len": len(draft_text), "candidates": [],
                    "counts": {}, "coverage": 1.0, "bound_entity_ids": [],
                    "pending_entities": [], "extract_error": "",
                    "classify_error": "", "llm_calls": 0}

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    if not input_text.strip() and not draft_text.strip():
        report["skipped"] = "empty_text"
        return report

    call_llm = _llm_handle(llm)
    if call_llm is None:
        report["extract_error"] = "no_llm"
        report.update(summarize([], dropped=0))
        trace("warn", f"round={r} 无 llm 实例，本轮跳过")
        return report
    if hasattr(call_llm, "fork"):
        # 独立 fork：抽取/分类不覆盖主生成实例的 assistant_text/tool_calls
        call_llm = call_llm.fork()

    # ① AI 抽候选（宁多）
    candidates, extract_error, extract_calls, dropped = \
        await extract_candidates(call_llm, input_text, draft_text, trace=trace)
    report["extract_error"] = extract_error
    report["llm_calls"] = extract_calls
    trace("extract", json.dumps({
        "round": r, "candidates_n": len(candidates),
        "dropped": dropped, "error": extract_error,
        "input_len": len(input_text), "draft_len": len(draft_text),
        "calls": extract_calls,
    }, ensure_ascii=False))

    # ② 程序匹配（bound / ambiguous / 待分类）
    registry = registry_entries(state)
    rows = prepare_candidates(state, candidates, input_text, draft_text,
                              registry)
    # 截断只影响「送进归属的候选条数」，不丢已抽出的候选概念；
    # MAX_CANDIDATES 在 parse 已截断，这里 truncated 标记同一口径。
    before = len(rows)
    rows = rows[:MAX_CANDIDATES]
    truncated = len(candidates) >= MAX_CANDIDATES or before > len(rows)

    # ③ 未匹配 AI 分类
    unmatched = [row for row in rows
                 if row.get("attribution") not in ATTRIBUTIONS]
    classified, classify_error, classify_calls = \
        await classify_unmatched(call_llm, input_text, draft_text, unmatched,
                                 trace=trace)
    # 对齐（纯字符串）：AI 偶尔把编号/类别括号抄进 text；对齐后再落到候选行，
    # 对不上的候选仍走 ambiguous 程序兜底（不猜判定）。
    aligned = align_classifications(rows, classified)
    report["classify_error"] = classify_error
    report["llm_calls"] = int(report["llm_calls"]) + int(classify_calls)
    trace("classify", json.dumps({
        "round": r, "unmatched_n": len(unmatched),
        "classified_n": len(classified), "aligned_n": len(aligned),
        "error": classify_error, "calls": classify_calls,
    }, ensure_ascii=False))

    # ④ 归属（每个候选必有之一；缺项落 ambiguous + 程序兜底理由）
    apply_classifications(rows, aligned, classify_error)
    report["candidates"] = rows
    report["bound_entity_ids"] = list(dict.fromkeys(
        row["entity_id"] for row in rows
        if row.get("attribution") == ATTR_BOUND and row.get("entity_id")))
    report["pending_entities"] = build_pending_entities(rows, r)
    report.update(summarize(rows, dropped=dropped, truncated=truncated))
    report["round"] = r

    # ④b pending 提案稳定集合：
    #    开关 ENTITY_INTAKE_PENDING_ENABLED 缺省 0；关态零写入、零 trace、
    #    报告不追加 pending_store 字段。只并入提案，不写 entity_entry、不建实体。
    if _pending_entity.enabled():
        try:
            pend_rep = _pending_entity.ingest(
                state, report["pending_entities"], r, save=save)
        except Exception as e:      # noqa: BLE001 - 去重面失败不阻断本轮
            pend_rep = {"error": f"{type(e).__name__}: {e}"}
            trace("warn", f"round={r} pending 去重异常"
                          f"（{type(e).__name__}: {e}）")
        report["pending_store"] = pend_rep
        trace("pending", json.dumps({
            "round": r,
            "raw_total": pend_rep.get("raw_total", 0),
            "deduped_total": pend_rep.get("deduped_total", 0),
            "added": pend_rep.get("added", 0),
            "merged": pend_rep.get("merged", 0),
            "ambiguous_type": pend_rep.get("ambiguous_type", 0),
            "variant_candidates": pend_rep.get("variant_candidates", 0),
            "transitions": pend_rep.get("transitions") or {},
            "status_counts": pend_rep.get("status_counts") or {},
            "error": pend_rep.get("error", ""),
        }, ensure_ascii=False))

    # ④c pending 语义变体合并：
    #    开关 ENTITY_INTAKE_PENDING_VARIANT_ENABLED 缺省 0；需 pending store 已在
    #    （关态或 pending 关态：零 LLM、零写入、零 trace、报告无该字段）。
    #    只改 pending 行：same/variant ∧ ≥0.8 ∧ canonical 可定位才合并，
    #    distinct/unknown/低置信不并；不写 entity_entry、不建实体、不注册。
    if _pending_entity.enabled() and _pending_variant.enabled():
        try:
            pv_rep = await _pending_variant.merge_variants(
                state, r, llm=call_llm, save=save)
        except Exception as e:      # noqa: BLE001 - 变体合并失败不阻断本轮
            pv_rep = {"error": f"{type(e).__name__}: {e}"}
            trace("warn", f"round={r} pending 变体合并异常"
                          f"（{type(e).__name__}: {e}）")
        report["pending_variant"] = pv_rep
        report["llm_calls"] = int(report.get("llm_calls") or 0) \
            + int(pv_rep.get("llm_calls") or 0)
        trace("pending_variant", json.dumps({
            "round": r,
            "candidate_total": pv_rep.get("candidate_total", 0),
            "pairs": len(pv_rep.get("pairs") or []),
            "merged": pv_rep.get("counts", {}).get("merged", 0),
            "same": pv_rep.get("counts", {}).get("same", 0),
            "variant": pv_rep.get("counts", {}).get("variant", 0),
            "distinct": pv_rep.get("counts", {}).get("distinct", 0),
            "unknown": pv_rep.get("counts", {}).get("unknown", 0),
            "skipped": len(pv_rep.get("skipped") or []),
            "rows_before": pv_rep.get("rows_before", 0),
            "rows_after": pv_rep.get("rows_after", 0),
            "llm_calls": pv_rep.get("llm_calls", 0),
            "parse_error": pv_rep.get("parse_error", ""),
            "error": pv_rep.get("error", ""),
        }, ensure_ascii=False))

    trace("intake", json.dumps({
        "round": r,
        "candidates_n": report["counts"]["candidates"],
        "bound": report["counts"]["bound"],
        "new_entity": report["counts"]["new_entity"],
        "non_entity": report["counts"]["non_entity"],
        "ambiguous": report["counts"]["ambiguous"],
        "unmatched": report["counts"]["unmatched"],
        "fallback": report["counts"]["fallback"],
        "coverage": report["coverage"],
        "bound_entity_ids": report["bound_entity_ids"],
        "pending_n": len(report["pending_entities"]),
        "extract_error": extract_error,
        "classify_error": classify_error,
        "calls": report["llm_calls"],
    }, ensure_ascii=False))

    # ⑤ 指代先行词：开关缺省 0，关态零 LLM、零新增字段、零 trace。
    #   只读 state；结果只进本模块报告，不注册实体、不写条目、不落册。
    if _reference_resolver.enabled():
        ref_pack = {"references": [], "total": 0, "truncated": False}
        try:
            ref_pack = _reference_resolver.extract_references(rows)
        except Exception as e:      # noqa: BLE001 - 指代识别失败不阻断归属
            report["reference_error"] = f"extract:{type(e).__name__}: {e}"
        refs = list(ref_pack.get("references") or [])
        ref_rep: dict = {}
        try:
            ref_rep = await _reference_resolver.resolve_references(
                state, refs, draft=draft_text, player_input=input_text,
                messages=messages, round_no=r, llm=call_llm,
                context_rows=rows)
        except Exception as e:      # noqa: BLE001 - 旁路绝不阻断本轮
            report["reference_error"] = f"{type(e).__name__}: {e}"
            ref_rep = {
                "references": [dict(ref, status=_reference_resolver.ST_AMBIGUOUS,
                                    reason="程序兜底：指代解析异常",
                                    fallback=True, antecedent_id="",
                                    antecedent_text="", candidate_id="",
                                    confidence=0.0, evidence="", method="",
                                    candidates=[],
                                    invalid_antecedent_ids=[])
                               for ref in refs],
                "counts": {"references": len(refs),
                           "resolved": 0,
                           "ambiguous": len(refs),
                           "unresolved": 0},
                "coverage": 1.0 if refs else 1.0,
                "llm_calls": 0,
                "parse_error": "",
                "truncated": False,
            }
        report["references"] = ref_rep.get("references") or []
        report["reference_counts"] = ref_rep.get("counts") or {}
        report["reference_coverage"] = ref_rep.get("coverage", 1.0)
        report["reference_llm_calls"] = int(ref_rep.get("llm_calls") or 0)
        report["reference_truncated"] = bool(
            ref_pack.get("truncated") or ref_rep.get("truncated"))
        if not report.get("reference_error"):
            report["reference_error"] = str(ref_rep.get("parse_error") or "")
        report["llm_calls"] = int(report.get("llm_calls") or 0) \
            + int(report["reference_llm_calls"])
        trace("resolve", json.dumps({
            "round": r,
            "references_n": len(report["references"]),
            "counts": report["reference_counts"],
            "coverage": report["reference_coverage"],
            "error": report.get("reference_error", ""),
            "calls": report["reference_llm_calls"],
        }, ensure_ascii=False))

    if save:
        try:
            _save_report(state, report)
        except Exception as e:      # noqa: BLE001 - 报告落盘失败不影响本轮
            report["report_error"] = f"{type(e).__name__}: {e}"
            trace("warn", f"round={r} 报告落盘失败"
                          f"（{type(e).__name__}: {e}）")
    return report


# ============================================================
# 接线：pre_persist 阶段钩子（order=1.4：回检 AI 1.5 之前）
# ============================================================
async def entity_intake_hook(ctx):
    """阶段钩子：草稿定稿后盘点本轮全部候选提及（开关 ENTITY_INTAKE_ENABLED）。

    触发门：开关开 ∧ 非 OOC 轮 ∧ 正文非空且非 // 场外回应 ∧ round_no>0。
    关态一次判断直接返回——零 LLM 调用、零状态写入、零 trace（开关法）。
    任何失败只 trace 一条 warn，不向上抛、不改叙事（有序度）。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False):
        return
    draft = str(getattr(ctx, "round_text", "") or "")
    if not draft.strip() or draft.lstrip().startswith("//"):
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)
    if round_no <= 0:
        return
    player_input = str(getattr(ctx, "player_input", "") or "")

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        rep = await run_intake(state, player_input, draft, round_no,
                              llm=getattr(ctx, "llm", None),
                              bus=getattr(ctx, "bus", None),
                              messages=getattr(ctx, "messages", None))
    except Exception as e:      # noqa: BLE001 - 旁路绝不阻断本轮
        trace("warn", f"round={round_no} 候选归属异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")
        return
    finally:
        try:
            # 观测口径：本轮调用数并入引擎计数（与回检/写回同口径）
            if "rep" in locals():
                ctx.llm_calls = int(getattr(ctx, "llm_calls", 0) or 0) \
                    + int((rep or {}).get("llm_calls") or 0)
        except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
            pass
