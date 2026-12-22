# -*- coding: utf-8 -*-
"""事实写回
============================================

定位
----
补「生成 → 记录」闭环的缺口：KP 这一轮**明确说定**的事实，程序在轮末抽出来
写成 `entity_entry` 条目；下一轮 `recall_contract` / `known_entities` 直接可读。

只做三件事：

1. 抽取（LLM，只认显式断言）：每轮叙事定稿后（`pre_persist`，order=2.2，
   排在实体扫描 2.0 之后——本轮新登记的实体也能当主体；事件链 2.5 之前），
   调一次独立判定调用，要求 AI 按【已登记名单】摘事实：
     · 主体必须是名单上的名字（照抄，不新建实体）；
     · 谓词/内容必须原文有据（`quote` 逐字摘自本轮叙事）；
     · 不抽猜测 / 否定 / 假设 / 传闻；
     · 每轮最多 6 条（FACT_ATOMIC_ENABLED 缺省 1；显式 0 回退旧上限 3 与
       旧 EXTRACT_SYSTEM）——原子提示词要求一条只写一个原子命题、复合事实
       拆成多条（提示词是软调律，不是硬约束）。
2. 程序侧校验（分工原则：程序管客观是否）：
     · 抽取 facts 之后、`build_assert_proposals` / 旧直写之前，按
       `config.FACT_QUOTE_EXPAND_ENABLED`（缺省 1；显式 0 回退）把每条 quote
       扩展为「本轮原文中包含该 quote 的完整段落」（段落按换行切分；只加
       原文，不改写、不跨段落；空 quote / 定位不到 / 段落不长于 quote →
       保持原 quote）。只动 quote，不动 content / 检索 / 前缀 / 模型 / 判官
       （依据：分工原则 + AI 判断权保留 + 开关法）；
     · 主体走 `entity_model.resolve_mention` 解析到已登记实体/别名，未命中 → 不写；
     · `quote` 归一空白后必须**逐字出现在本轮叙事里**（原文有据，客观可判）；
     · 猜测/否定/假设/传闻标记走字面词表剔除（不判语义，只判字面）；
     · `kind=location` 的 content / quote 必须含**已登记 place 名**或当前场景
       名（`registered_place_names`，2026-12-13）；否则不写（reason=
       `location_without_place`，不猜、不补地点）；
     · 条目 kind 必须在 `entity_model.ENTRY_KINDS` 内（alias 不是叙事事实，不收）。
3. 写入唯一路径 `entity_model.add_entry(..., round, story_time, source_type="assertion")`：
     · story_time 缺省（None）→ 由 `add_entry` 从 time_flow 的 `clock.now` 只读
       取写入当时的故事时间；本模块不推断「这条事实该在什么时间」；
     · 同实体同 kind 的 **active 条目已有不同内容** → **不覆盖**（不 supersede、
       不改旧条目一字），另写 `candidate_conflict` finding（落在本模块报告里，
       交回检/审计）；新条目照常追加（append-only，两条并存等审计裁决）；
       比较面 = 属性类 kind（identity/relation/possession/location）：
       `event`（发生的事）不是属性值、登记层名称条目不是事实值，均不比较
       （见下方常量注；收窄依据是条目语义，不是内容推断）；
     · 同实体同 kind 已有**同内容** active 条目 → 去重，不重复写、不报冲突；
     · 无实体命中 → 不写。

防重复
----------------------------------------------
`pre_persist` 同相位的变更声明 checker（order 1.6，coc/change_recheck.py）会把
本轮执行成功的变更记在 `ctx.change_applied`（`(entity_id, old_value, new_value)`）。
本模块 2.2 读到后，对**同一主体 + 同一 new_value**（空白归一）的事实不再重复写
assertion（dropped reason=`change_applied`，计入 counts.duplicate）；其余校验/
追加/冲突候选行为一字不动（不传该参数时与旧形态逐项相同）。

事实单写入口
---------------------------------------------------
`config.FACT_COMMIT_ENABLED=1` 时本模块**只产 `ctx.assert_proposals`，不写**；
2.2 末尾调 `fact_commit.commit(state, assert_proposals, change_proposals,
round_no, draft, now)` 统一校验/合并/写入。`ctx.fact_commit_report` 落提交报告；
`fact_writeback.last_report` 由提交结果映射成旧报告形状（`writes[]` 只含提交成功
的 assert 条目，供 2.3 关系判定读；drop/reject 合并进 `dropped[]`）。开态要求
`FACT_WRITEBACK_ENABLED=1`（提交调用点在本钩子末尾）；关态（缺省 0）仍走上面的
`apply_facts` 旧路径——行为逐项不变。

宪法依据
--------------------------------------------------
· 分工原则：AI 判「这句话是不是明确断言、事实是什么、引哪句原文」，程序判
  「主体在不在已登记表 / 引文在不在原文 / 有没有触发词 / location 有没有
  已登记地点名 / 是不是同 kind 不同值」。
  程序不生成叙事、不改写 content、不判断这条事实真假（只记 `source_type=assertion`）。
· AI 判断权保留：抽取不到、解析不到、校验不过 → 该条直接不写，不推测、不补造；
  冲突只**记候选**，不自动改旧条目、不替 AI 决定哪个值对（不自动
  supersede）。
· 盲 AI 原则：判定调用的提示词只讲职责（记录员）/ 输出规范 / 判定口径；只给
  规范名与别名（不给内部 entity_id，也不提「系统会写状态/下一轮会读」）；
  本模块不向 KP 注入「记录员在记你」之类的描述。
· 有序度：LLM 超时 / JSON 坏 / 枚举外 / 单条写失败 → 只影响该条，不阻断本轮
  （最多重发 1 次）；坏档/无实体 → 该分支空过，不抛异常。
· 剃刀原理：只建「抽取 → 校验 → 追加一条 entry → 记报告」一条链；不改事件链 /
  槽位 / 实体卡 / 生成提示词 / 工具面；不自动 supersede、不做属性/谓词归并。
· 开关法：`config.FACT_WRITEBACK_ENABLED` 缺省 0。关态 = 钩子一次判断直接返回：
  零 LLM 调用、零状态写入、零 trace，与不启用本钩子时逐项相同。

接缝（engine/ 零 coc import）
--------------------------------
本模块是 COC 侧实现，经 `coc/default_services.build_stage_hooks()` 注册为
`pre_persist` 相位的阶段钩子（order=2.2）：

    …round_guards → on_round_end → pre_persist:
    敏感词 1.0 → 实体扫描 2.0 → **事实写回 2.2·本模块** → 事件链 2.5 →
    history/展示落档 → strict commit

相位位置（on_round_end / pre_persist）：在实体登记之后（本轮新实体可用），
在落档之前（写进去的条目随本轮存档一起持久化，下一轮可读）。钩子异常由
`Engine._run_stage_hooks` 统一 trace 后跳过（与实体扫描同款降级）。

数据落点
--------
`state.typed_data.fact_writeback`（扩展类型，本模块首次写入时 register_type）：

    {"last":   {round, text_len, facts_n, writes[], conflicts[], dropped[],
                counts{}, error, latency_ms, attempts},
     "rounds": [近 KEEP_ROUNDS 轮同形报告，追加序]}

`writes[]` 行：`{entry_id, entity_id, kind, content, quote, source_type,
story_time}`（= 本次落库条目副本的关键字段）；`conflicts[]` 行即
**candidate_conflict finding**：
`{kind:"candidate_conflict", entity_id, entry_kind, old_entry_id, old_content,
new_entry_id, new_content, quote, round}`；`dropped[]` 行：`{reason, row}`。

宪法（状态存储唯一写入）：实体条目仍只经 `entity_model.add_entry` 唯一
写入路径；本模块只直接写自己的报告类型（与 `entity_scan` 报告同法）。
"""
from __future__ import annotations

import asyncio
import json
import re

import config  # noqa: E402  （开关 FACT_WRITEBACK_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （条目唯一写入路径）
from coc import fact_commit as _fact_commit  # noqa: E402  （开态单写入口；关态旧路径直写）
from coc.entity_scan import (  # noqa: E402  （已登记名单/当前场景单源）
    get_active_scene as _get_active_scene,
    known_entities as _known_entities,
)
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "fact_writeback"
STATE_TYPE = "fact_writeback"          # 报告落点（扩展类型，register_type 幂等）
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
KEEP_ROUNDS = 20                       # 报告保留轮数（够回看 + 防无限膨胀）

# ---- 抽取口径 ----
# 原子模式（FACT_ATOMIC_ENABLED 缺省 1）每轮最多 6 条；显式 0 回退旧上限 3。
# 运行时由 `max_facts()` 按开关取值（测试可 patch config.FACT_ATOMIC_ENABLED）。
MAX_FACTS_ATOMIC = 6                   # 原子模式上限（缺省）
MAX_FACTS_LEGACY = 3                   # 旧模式上限（FACT_ATOMIC_ENABLED=0）
MAX_FACTS = MAX_FACTS_ATOMIC           # 当前默认上限（原子模式）
SOURCE_TYPE = "assertion"              # 知情来源固定 = 有人声称（AI 叙事断言）
# alias 是「称呼的另一种叫法」（由实体扫描写），不是叙事事实，本模块不收。
FACT_KINDS = tuple(k for k in _entity_model.ENTRY_KINDS if k != "alias")
# 同实体同 kind 的 active 条目「不同值」——比较面按条目语义收窄：
# · identity / relation / possession / location 是实体的**属性值**（同一属性可能有
#   两个候选值 → 才是「不同值」候选）；
# · event 是**发生的事**（时间线上的各次事件），两条不同事件不是同一属性的两个值，
#   按字面互比只会把「历史事件互不相同」全报成候选（候选里绝大多数是 event 互比，
#   零信息）。故 event 只追加、不参与冲突比较（边界：要回到字面全 kind 比较，
#   把本常量改回 FACT_KINDS 即可）。
CONFLICT_KINDS = tuple(k for k in FACT_KINDS if k != "event")
CONFLICT_KIND = "candidate_conflict"   # 冲突候选 finding 的类型标签
# FACT_WRITEBACK_OBJECTIVE=0 时停用
# objective 抽取（possession / location / relation），这三类改由 claim 物化
# （coc/claim_to_entry → fact_commit → add_entry）。identity / event 保留；
# status 是 claim 属性、不落 entry（本引擎 ENTRY_KINDS 无 status）。
OBJECTIVE_KINDS = ("possession", "location", "relation")
MAX_CONTENT_CHARS = 200                # 单条事实内容上限（超了不写，不截断改写）
MAX_TEXT_CHARS = 6000                  # 送判正文上限（超长只判前段）
# 登记层写的「名称条目」不是事实值：entity_scan 新建实体时写 kind=identity、
# content=名字、quote 空的一条登记记录；拿它跟 identity 事实比「不同值」必然
# 报假候选（如「马罗」vs「马罗是矮胖男人…」）。只认这个确定形态，
# 不做内容推断。
NAME_RECORD_SOURCE = "entity_scan"

EXTRACT_TEMPERATURE = 0.0
# 原子模式单轮最多 6 条 × 四个字段 + JSON 外壳：1200 token 留足余量
# （旧模式同样走该上限；旧提示词/旧 MAX_FACTS=3 由开关回退控制）。
EXTRACT_MAX_TOKENS = 1200
EXTRACT_TIMEOUT = 20.0                 # 单次抽取超时（秒）——超时即放弃本轮
EXTRACT_ATTEMPTS = 2                   # JSON 不通过重发 1 次；超时/异常不重发
EXTRACT_RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"

# ---- 非断言字面标记（不抽取猜测/否定/假设/传闻）----
# 只做**字面**词表判定（分工原则：程序管客观是否）；命中即该条不写（宁少不错）。
# 只收短语，不用「不/没/未」单字（避免把「不由得/未来」这类正常词误杀）；
# 已知误杀面：正文里带这些短语的正当断言也不写——代价是多漏一条，不误写。
GUESS_MARKERS = ("好像", "似乎", "也许", "或许", "大概", "可能", "说不定",
                 "八成", "怕是", "估计", "像是", "仿佛", "隐约")
NEGATION_MARKERS = ("不是", "并非", "没有", "从没", "从未", "不曾", "并没",
                    "并未", "不再", "不属于", "谈不上", "见不到", "找不到",
                    # 2026-12-13 补「不在」族：R29「神父不在这儿」原表漏拦。
                    # 「不在」已覆盖后三条，仍显式列出（审计/单测可逐条对齐）。
                    "不在", "不在这儿", "不在这里", "不在场")
HYPOTHESIS_MARKERS = ("如果", "假如", "若是", "要是", "万一", "假设", "除非")
HEARSAY_MARKERS = ("听说", "据说", "传闻", "传说", "据称", "据传", "据闻",
                   "有人说", "声称", "号称")

# ---- location 地点名判据（2026-12-13）----
# `kind=location` 的条目必须落到一个**已登记的地点**上：content 或 quote 里要
# 出现已登记 place 名（type=place 实体的名字/别名）或当前场景名；否则不写
# （reason=location_without_place）。只做「名字在不在已登记表 / 正文里」的客观
# 比对，不猜、不补地点、不判这条位置对不对（分工原则：程序管客观是否）。
LOCATION_KIND = "location"
PLACE_TYPE = "place"
LOCATION_WITHOUT_PLACE = "location_without_place"

# 抽取提示词（内部记录员：只摘事实，不写叙事；只讲职责/口径/输出规范）
EXTRACT_SYSTEM = (
    "你是这个跑团故事的记录员。你不写故事，只把已经说定的事实登记下来。\n"
    "从【本轮叙事】里找出**明确说定**的事实，每条给四个字段：\n"
    "  entity —— 这件事是谁 / 什么（照抄【已登记名单】里的名字；名单里没有就不写这条）；\n"
    "  kind —— 事实属于哪一类：identity（身份/特征）/ relation（关系）/ "
    "possession（持有）/ location（位置）/ event（发生的事）；\n"
    "  content —— 这条事实本身，一句短句，只写叙事里说定的，不补充、不推测；\n"
    "  quote —— 叙事里支撑这条事实的原句（照原文逐字摘，不改写、不拼接）。\n"
    "只登记**明确的断言**（叙事直接说定「是 / 有 / 在 / 做了」）：\n"
    "- 猜测（好像 / 也许 / 大概 / 说不定）、否定（不是 / 没有 / 从未）、"
    "假设（如果 / 假如 / 万一）、传闻（听说 / 据说 / 传说）都不登记；\n"
    "- 氛围、情绪、比喻、疑问不登记；\n"
    "- 名单上没有的主体不登记。\n"
    "最多 3 条，宁少不错。\n"
    '只输出 JSON：{"facts":[{"entity":"...","kind":"...","content":"...",'
    '"quote":"..."}]}；不写别的、不要解释。'
)

# 原子抽取提示词（FACT_ATOMIC_ENABLED 缺省 1 时默认使用；旧 EXTRACT_SYSTEM 原样保留）。
# 只改「抽取提示」这一软调律：程序侧校验/写面/quote 扩展/检索/内容适配一字不动。
# 边界：提示词不构成硬约束，原子性仍由 LLM 输出 + 后续基准验证。
EXTRACT_SYSTEM_ATOMIC = (
    "你是这个跑团故事的记录员。你不写故事，只把已经说定的事实登记下来。\n"
    "从【本轮叙事】里找出**明确说定**的事实，每条给四个字段：\n"
    "  entity —— 这件事是谁 / 什么（照抄【已登记名单】里的名字；名单里没有就不写这条）；\n"
    "  kind —— 事实属于哪一类：identity（身份/特征）/ relation（关系）/ "
    "possession（持有）/ location（位置）/ event（发生的事）；\n"
    "  content —— 这条事实本身，只写一个原子命题，一句短句；只写叙事里说定的，"
    "不补充、不推测；\n"
    "  quote —— 叙事里支撑这条事实的原句（照原文逐字摘，不改写、不拼接）。\n"
    "原子拆分规则（一条事实只写一个原子命题）：\n"
    "- 一条事实只写一个原子命题，不要把多件事压成一条；\n"
    "- 复合事实必须拆成多条：数量与原话、颜色与形状、位置与状态等，"
    "各部分分别写成独立的条目；\n"
    "- 每条事实各自独立给出 content / quote，只承载这一条命题，不混入其它条目；\n"
    "- quote 必须逐字摘自本轮叙事，不改写、不拼接；\n"
    "- 不编造：原文没说定的内容不写，找不到逐字原句就不写；\n"
    "只登记**明确的断言**（叙事直接说定「是 / 有 / 在 / 做了」）：\n"
    "- 猜测（好像 / 也许 / 大概 / 说不定）、否定（不是 / 没有 / 从未）、"
    "假设（如果 / 假如 / 万一）、传闻（听说 / 据说 / 传说）都不登记；\n"
    "- 氛围、情绪、比喻、疑问不登记；\n"
    "- 名单上没有的主体不登记。\n"
    "最多 6 条，宁少不错。\n"
    '只输出 JSON：{"facts":[{"entity":"...","kind":"...","content":"...",'
    '"quote":"..."}]}；不写别的、不要解释。'
)

_SPACE_RE = re.compile(r"\s+")


# ============================================================
# 小工具
# ============================================================
def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _norm(value) -> str:
    """归一空白（只用于「引文是否原文有据 / 内容是否同一个值」的客观比对）。"""
    return _SPACE_RE.sub("", _text(value))


def enabled() -> bool:
    """开关：FACT_WRITEBACK_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "FACT_WRITEBACK_ENABLED", False))


def objective_extraction_enabled() -> bool:
    """objective 抽取开关：FACT_WRITEBACK_OBJECTIVE 缺省 1（旧行为）。

    =0 时写回只保留 identity / event；
    possession / location / relation 由 claim 物化。
    """
    return bool(getattr(config, "FACT_WRITEBACK_OBJECTIVE", True))


def atomic_extraction_enabled() -> bool:
    """原子抽取开关：FACT_ATOMIC_ENABLED 缺省 1（运行时读，测试可 patch）。

    =1（缺省）→ 原子提示词 EXTRACT_SYSTEM_ATOMIC + 每轮上限 6；
    =0（显式回退）→ 旧 EXTRACT_SYSTEM + 旧上限 3（开关法：可禁用验证）。
    只影响抽取提示与上限，不改校验/写面/quote 扩展/检索/内容适配。
    """
    return bool(getattr(config, "FACT_ATOMIC_ENABLED", True))


def max_facts() -> int:
    """每轮写回上限：原子模式 6；旧模式（显式 0）3（运行时读）。"""
    return MAX_FACTS_ATOMIC if atomic_extraction_enabled() else MAX_FACTS_LEGACY


def filter_objective_facts(facts) -> tuple[list[dict], list[dict]]:
    """按 FACT_WRITEBACK_OBJECTIVE 过滤抽取行 → (保留, 被过滤行)。

    只在开关 =0 时动作：objective kind 的行原样放进 dropped（reason=
    ``objective_disabled``，不改行内容，审计可读）；其余行保持原序。
    开关 =1（缺省）→ 原列表逐项返回（旧行为逐字不变）。
    """
    rows = [row for row in (facts or ()) if isinstance(row, dict)]
    if objective_extraction_enabled():
        return rows, []
    kept: list[dict] = []
    dropped: list[dict] = []
    for row in rows:
        if _text(row.get("kind")) in OBJECTIVE_KINDS:
            dropped.append({"reason": "objective_disabled", "row": dict(row)})
        else:
            kept.append(row)
    return kept, dropped


# ============================================================
# 类型注册 / 报告
# ============================================================
def _ensure_type(state) -> None:
    """注册 fact_writeback 报告类型（幂等；不进 CORE_STATE_TYPES 冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="事实写回报告：每轮抽取/写回/冲突候选（key=last|rounds）")


def _save_report(state, report: dict) -> None:
    """落报告：rounds 追加（保留最近 KEEP_ROUNDS 轮）+ last 覆盖。"""
    _ensure_type(state)
    rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    rounds = [r for r in rounds if isinstance(r, dict)]
    rounds.append(report)
    state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                   rounds[-KEEP_ROUNDS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, source=MODULE_NAME)


def last_report(state) -> dict:
    """读最近一轮事实写回报告；无/坏档 → {}（不抛，只读防呆）。"""
    try:
        rep = state.get_data(STATE_TYPE, REPORT_LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return dict(rep) if isinstance(rep, dict) else {}


def list_candidate_conflicts(state) -> list[dict]:
    """列出已落库的**全部** candidate_conflict finding（追加序）。

    只读本模块报告（`rounds` 里超过 KEEP_ROUNDS 的更早轮自然滚出）；空/坏档 → []。
    这是「冲突候选可见」的公开读面，供回检/审计取用；本模块不据此改任何条目。
    """
    try:
        rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    for rep in rounds if isinstance(rounds, (list, tuple)) else []:
        if not isinstance(rep, dict):
            continue
        for row in rep.get("conflicts") or []:
            if isinstance(row, dict):
                out.append(dict(row))
    return out


# ============================================================
# 非断言字面剔除（纯函数，测试可直调）
# ============================================================
def non_assertion_reason(text) -> str:
    """命中猜测/否定/假设/传闻字面标记 → 返回标记类别（"" = 未命中）。

    只做字面子串判定，不判语义、不做否定范围分析（分工原则）；命中即该条不写。
    """
    t = _text(text)
    if not t:
        return ""
    for reason, markers in (("guess", GUESS_MARKERS),
                            ("negation", NEGATION_MARKERS),
                            ("hypothesis", HYPOTHESIS_MARKERS),
                            ("hearsay", HEARSAY_MARKERS)):
        if any(m in t for m in markers):
            return reason
    return ""


def quote_is_grounded(quote, text) -> bool:
    """引文是否原文有据：空白归一后，quote 必须是本轮叙事的**连续子串**。

    只抹平空白（换行/全角空格）造成的书写差异，不改字、不做近义匹配。
    空引文 → False（没有原文依据就不写）。
    """
    q = _norm(quote)
    return bool(q) and q in _norm(text)


def quote_expand_enabled() -> bool:
    """开关：FACT_QUOTE_EXPAND_ENABLED 缺省 1（运行时读，测试可 patch）。

    显式 0 → 回退为原逐字 quote（开关法：可禁用验证）。
    """
    return bool(getattr(config, "FACT_QUOTE_EXPAND_ENABLED", True))


def expand_quote_paragraph(quote, text) -> str:
    """把 quote 扩展为 text 中包含它的**完整段落**（按换行切分）。

    只做客观的「原样取段」，不改写、不拼接、不跨段落（分工原则）：
      · quote 空 → 原样返回（空引文仍交给 check_fact 的 no_quote）；
      · quote 含换行（自身跨段落）→ 原样返回，不扩展；
      · 逐段定位 quote：先找逐字子串，再找空白归一后的子串（与
        `quote_is_grounded` 同口径，只抹平空白差异）；取首个命中段；
      · 命中段归一后长于 quote → 返回该段原文（去首尾空白）；否则原 quote。
    定位不到 / 段落不长于 quote → 保持原 quote（不猜、不补、不造）。
    """
    q = _text(quote)
    if not q:
        return q
    if "\n" in q or "\r" in q:
        return q                   # 自身跨段落 → 不扩展（不跨段落）
    paragraphs = str(text or "").splitlines()
    hit = ""
    for para in paragraphs:
        if q in para:
            hit = para
            break
    if not hit:
        nq = _norm(q)
        for para in paragraphs:
            if nq and nq in _norm(para):
                hit = para
                break
    if not hit:
        return q
    para_text = hit.strip()
    if len(_norm(para_text)) > len(_norm(q)):
        return para_text
    return q


def expand_fact_quotes(facts, text) -> list[dict]:
    """对每行 fact 的 quote 做段落扩展（开关 FACT_QUOTE_EXPAND_ENABLED）。

    开关=0（显式回退）→ 原行原样返回（quote 逐字不变）。
    开关=1（缺省）→ 只替换 quote 字段，其余字段原样（不复制/不改写 content）；
    返回新列表/新 dict，不改调用方传入的 facts 原对象。
    """
    rows = [row for row in (facts or ()) if isinstance(row, dict)]
    if not quote_expand_enabled():
        return rows
    out: list[dict] = []
    for row in rows:
        new_row = dict(row)
        new_row["quote"] = expand_quote_paragraph(row.get("quote"), text)
        out.append(new_row)
    return out


def applied_change_matches(applied_changes, entity_id, content) -> bool:
    """该条事实是否已被本轮变更声明写入（同主体 + 同 new_value）。

    `ctx.change_applied` 里是
    `(entity_id, old_value, new_value)` 元组；空白归一后 new_value 相等即视为
    同一条事实。只做客观比对（不改字、不判语义），命中的该条不再重复写
    assertion——**其余行为不变**（其它条目照旧校验/追加/报冲突候选）。
    """
    eid = _text(entity_id)
    new_c = _norm(content)
    if not eid or not new_c:
        return False
    for row in applied_changes or ():
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            continue
        if _text(row[0]) != eid:
            continue
        if _norm(row[2]) == new_c:
            return True
    return False


def is_name_record(row) -> bool:
    """该条目是不是**登记层的名称条目**（不是叙事事实值）。

    判据是确定形态（不判语义）：``kind=identity`` ∧ ``source=entity_scan`` ∧
    ``quote`` 为空——即实体扫描新建实体时写的「该名称在本轮出现并登记」记录
    （content = 名字本身）。这类记录不参与「同 kind 不同值」比较，否则每条
    identity 事实都会跟名字报一条假候选。
    """
    row = row if isinstance(row, dict) else {}
    return (_text(row.get("kind")) == "identity"
            and _text(row.get("source")) == NAME_RECORD_SOURCE
            and not _text(row.get("quote")))


# ============================================================
# 地点名判据（kind=location 必须有已登记地点；只做客观比对）
# ============================================================
def registered_place_names(state) -> set[str]:
    """已登记地点名集合：place 实体名 / 别名 + 当前场景名（空白归一）。

    只读（实体表 + 别名条目 + scene 指针），不写 state、不建地点；任何一块
    读失败只丢那一块（有序度：不为读失败造故障）。没有已登记地点 → 空集，
    调用方据此拒绝 location 条目（不猜、不补地点）。
    """
    names: set[str] = set()
    try:
        entities = state.list_entities(only_world=True)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无地点
        entities = []
    for ent in entities or ():
        if not isinstance(ent, dict):
            continue
        if _text(ent.get("type")) != PLACE_TYPE:
            continue
        core = ((ent.get("data") or {}).get("core") or {})
        if isinstance(core, dict):
            name = _norm(core.get("name"))
            if name:
                names.add(name)
            for alias in (core.get("aliases") or ()):
                a = _norm(alias)
                if a:
                    names.add(a)
        try:
            rows = _entity_model.list_entries(state, _text(ent.get("id")))
        except Exception:      # noqa: BLE001 - 别名条目读失败不影响名字
            rows = []
        for row in rows:
            if _text(row.get("kind")) == "alias":
                a = _norm(row.get("content"))
                if a:
                    names.add(a)
    try:
        scene = _get_active_scene(state) or {}
        scene_name = _norm(scene.get("name"))
        if scene_name:
            names.add(scene_name)
    except Exception:      # noqa: BLE001 - 场景指针读失败按无场景名
        pass
    return names


def location_without_place(row, places) -> bool:
    """该行是不是「location 但没有任何已登记地点名」（True = 该条不写）。

    判据只看字符面（分工原则：程序管客观是否）：kind 必须是 location；
    content 或 quote 空白归一后含**任一**已登记地点名（或当前场景名）→ 有地点；
    否则 → 无地点（places 为空同样无地点可依）。空 content 不在这里报——
    交给 `check_fact` 的 empty_content（原因更准）。
    """
    if _text(row.get("kind")) != LOCATION_KIND:
        return False                   # 非 location 条目不适用本判据
    surface = _norm(row.get("content"))
    if not surface:
        return False                   # 空内容由 check_fact 的 empty_content 报
    quote = _norm(row.get("quote"))
    return not any(p in surface or p in quote for p in (places or ()))


def filter_location_facts(facts, places) -> tuple[list[dict], list[dict]]:
    """提案前按「location 必须有已登记地点名」过滤 → (保留, 被过滤行)。

    用在 2.2 钩子（两写路径同一判据）：开态 `fact_commit` 调 `check_fact`
    时没有 state，地点判据在**提案前**一次滤掉；关态 `apply_facts` 自己也用
    同一个 `location_without_place` 判（钩子已滤过 → 不会重复计）。
    被过滤行原样留在报告 dropped[]（reason=`location_without_place`），
    不猜、不补地点。
    """
    kept: list[dict] = []
    dropped: list[dict] = []
    for row in facts or ():
        if not isinstance(row, dict):
            continue
        if location_without_place(row, places):
            dropped.append({"reason": LOCATION_WITHOUT_PLACE,
                            "row": dict(row)})
        else:
            kept.append(row)
    return kept, dropped


# ============================================================
# 提示词组装 / 解析（纯函数）
# ============================================================
def _known_lines(known: list[dict]) -> str:
    """已登记名单渲染：`- 名字（别名：a、b）`（不给内部 id——盲 AI 原则）。"""
    lines: list[str] = []
    for e in known or []:
        if not isinstance(e, dict):
            continue
        name = _text(e.get("name"))
        if not name:
            continue
        aliases = [a for a in (_text(x) for x in (e.get("aliases") or [])) if a]
        line = f"- {name}"
        if aliases:
            line += "（别名：" + "、".join(dict.fromkeys(aliases)) + "）"
        lines.append(line)
    return "\n".join(lines) if lines else "（空）"


def build_extract_messages(text: str, known: list[dict]) -> list[dict]:
    """抽取请求消息（system + user）；纯函数，无副作用。

    system 提示词按 FACT_ATOMIC_ENABLED 运行时切换：缺省原子提示词；
    显式 0 回退旧 EXTRACT_SYSTEM（旧 prompt 原样不变）。
    """
    system = (EXTRACT_SYSTEM_ATOMIC if atomic_extraction_enabled()
              else EXTRACT_SYSTEM)
    user = (f"【已登记名单】\n{_known_lines(known)}\n\n"
            f"【本轮叙事】\n{str(text or '')[:MAX_TEXT_CHARS]}")
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


def parse_facts(raw) -> tuple[list[dict], str]:
    """解析 LLM 原文 → (facts, error)。

    facts 元素 `{entity, kind, content, quote}`（原样保留，不做合法性判断——
    合法性由 `check_fact` 按客观规则判，不替 AI 改内容）。
    任何结构性不合法（无 JSON / 非对象 / facts 非列表）→ ([], error)；
    单条非 dict → 丢弃（不猜测、不补造）。
    """
    obj = _extract_json(str(raw or ""))
    if not obj:
        return [], "json_not_found"
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return [], f"json_decode:{e}"
    if not isinstance(data, dict):
        return [], "not_object"
    raw_facts = data.get("facts")
    if not isinstance(raw_facts, (list, tuple)):
        return [], "facts_not_list"
    out: list[dict] = []
    for item in raw_facts:
        if not isinstance(item, dict):
            continue
        out.append({"entity": _text(item.get("entity")),
                    "kind": _text(item.get("kind")).lower(),
                    "content": _text(item.get("content")),
                    "quote": _text(item.get("quote"))})
    return out, ""


# ============================================================
# 程序侧校验（纯函数：只判客观是否，不改内容）
# ============================================================
def check_fact(row: dict, text, places=None) -> tuple[bool, str]:
    """一条抽取行 → (可写?, 不写原因)。

    校验顺序（不通过即停）：
      no_entity → empty_content → content_too_long → bad_kind → no_quote →
      quote_not_in_text → guess/negation/hypothesis/hearsay_marker →
      location_without_place（仅当 `places` 非 None）。
    只读 row 与正文（`places` 由调用方从 state 只读取来），不改写任何字段。
    `places=None` = 不判地点：`fact_commit` 只用两参调本函数，提交路径的
    location 行由 2.2 钩子 `filter_location_facts` 在提案前先滤掉（两写路径
    同一判据同一 reason）。
    """
    row = row if isinstance(row, dict) else {}
    if not _text(row.get("entity")):
        return False, "no_entity"
    content = _text(row.get("content"))
    if not content:
        return False, "empty_content"
    if len(content) > MAX_CONTENT_CHARS:
        return False, "content_too_long"
    if _text(row.get("kind")) not in FACT_KINDS:
        return False, "bad_kind"
    quote = _text(row.get("quote"))
    if not quote:
        return False, "no_quote"
    if not quote_is_grounded(quote, text):
        return False, "quote_not_in_text"
    reason = non_assertion_reason(content) or non_assertion_reason(quote)
    if reason:
        return False, f"{reason}_marker"
    if places is not None and location_without_place(row, places):
        return False, LOCATION_WITHOUT_PLACE
    return True, ""


# ============================================================
# 写回编排（同步：唯一写入路径 entity_model.add_entry）
# ============================================================
def apply_facts(state, facts: list[dict], round_no: int, text,
                applied_changes=None, trace=None) -> dict:
    """校验 + 去重 + 冲突候选 + 追加写回，返回本轮报告（不落 state）。

    逐条处理（每条失败只影响该条）：
      ① `check_fact` 客观校验不过 → dropped（不写；含 kind=location 无
        已登记地点名 → reason=`location_without_place`，不猜、不补地点）；
      ② 主体 `resolve_mention` 解析不到已登记实体/别名 → dropped（不写）；
      ③ 该主体 + 该 new_value 已被本轮变更声明执行过（`applied_changes`）→
         dropped(reason=change_applied)，
         不再重复写 assertion；其余条目照旧；
      ④ 同实体同 kind active 条目已有**同内容** → dropped(reason=duplicate)；
      ⑤ 已写满 max_facts()（原子模式 6 / 旧模式 3）→ dropped(reason=over_limit)；
      ⑥ 追加 `add_entry(..., source_type="assertion")`；
      ⑦ kind 在 CONFLICT_KINDS 内（event 除外，见常量注）且写入前同实体同 kind
         已有 active 条目（排除登记层名称条目）且内容不同 → 每条旧条目写一条
         `candidate_conflict` finding（**旧条目一字不动**，新条目照常追加）。
         例外（物品旧条目退役）：同 item 新 possession 写入时旧
         possession 已由 add_entry 退役 → 不再报候选（不制造假双 active）。
    """
    r = int(round_no or 0)
    places = registered_place_names(state)   # 地点判据一次读，逐条比对
    report: dict = {
        "round": r, "text_len": len(str(text or "")),
        "facts_n": len(facts or []), "writes": [], "conflicts": [],
        "dropped": [],
        "counts": {"written": 0, "conflict": 0, "duplicate": 0,
                   "unresolved_entity": 0, "invalid": 0, "over_limit": 0,
                   "error": 0},
        "error": "",
    }
    for row in facts or []:
        if not isinstance(row, dict):
            continue
        ok, reason = check_fact(row, text, places)
        if not ok:
            report["dropped"].append({"reason": reason, "row": dict(row)})
            report["counts"]["invalid"] += 1
            continue
        entity = _text(row.get("entity"))
        kind = _text(row.get("kind"))
        content = _text(row.get("content"))
        quote = _text(row.get("quote"))
        try:
            hit = _entity_model.resolve_mention(state, entity)
        except Exception:      # noqa: BLE001 - 解析失败按未命中（不写）
            hit = None
        eid = _text((hit or {}).get("entity_id"))
        if not eid:
            report["dropped"].append({"reason": "unresolved_entity",
                                      "row": dict(row)})
            report["counts"]["unresolved_entity"] += 1
            continue
        if applied_change_matches(applied_changes, eid, content):
            report["dropped"].append({"reason": "change_applied", "row": dict(row)})
            report["counts"]["duplicate"] += 1
            continue
        try:
            active = [e for e in _entity_model.list_entries(state, eid,
                                                            active_only=True)
                      if _text(e.get("kind")) == kind]
        except Exception:      # noqa: BLE001 - 只读失败按没有旧条目（仍可写）
            active = []
        if any(_norm(e.get("content")) == _norm(content) for e in active):
            report["dropped"].append({"reason": "duplicate", "row": dict(row)})
            report["counts"]["duplicate"] += 1
            continue
        if len(report["writes"]) >= max_facts():
            report["dropped"].append({"reason": "over_limit", "row": dict(row)})
            report["counts"]["over_limit"] += 1
            continue
        try:
            entry = _entity_model.add_entry(
                state, eid, kind, content, quote=quote,
                source=MODULE_NAME, round=r, source_type=SOURCE_TYPE,
                trace=trace)
        except Exception as e:      # noqa: BLE001 - 单条失败只影响该条
            report["dropped"].append(
                {"reason": f"write_error:{type(e).__name__}: {e}",
                 "row": dict(row)})
            report["counts"]["error"] += 1
            continue
        report["writes"].append({
            "entry_id": _text(entry.get("entry_id")),
            "entity_id": eid, "kind": kind, "content": content,
            "quote": quote, "source_type": SOURCE_TYPE,
            "story_time": dict(entry.get("story_time") or {}),
        })
        report["counts"]["written"] += 1
        # 冲突候选（写入前同实体同 kind 的 active 条目，内容不同即候选；
        # **不覆盖**：旧条目 valid_to/superseded_by/content 一字不改）：
        # · event 是发生的事、不是属性值 → 不比较（见 CONFLICT_KINDS）；
        # · 登记层名称条目（content=名字、quote 空）不是事实值 → 不比较。
        # · 物品旧 possession 退役：同 item 新 possession 写入时，
        #   旧 possession 已被 add_entry 在同一次落库内退役（valid_to/
        #   superseded_by）→ 不再 active，故不报 candidate_conflict（否则报告
        #   面「两条都 active」与条目面自相矛盾）。PC/NPC/place 与开关关 → 原样。
        if kind not in CONFLICT_KINDS:
            continue
        if _entity_model.possession_retire_applies(state, eid, kind, r):
            continue
        for old in active:
            if is_name_record(old):
                continue
            old_content = _text(old.get("content"))
            if _norm(old_content) == _norm(content):
                continue
            report["conflicts"].append({
                "kind": CONFLICT_KIND,
                "entity_id": eid,
                "entry_kind": kind,
                "old_entry_id": _text(old.get("entry_id")),
                "old_content": old_content,
                "new_entry_id": _text(entry.get("entry_id")),
                "new_content": content,
                "quote": quote,
                "round": r,
            })
            report["counts"]["conflict"] += 1
    return report


# ============================================================
# 事实单写入口
# ============================================================
def build_assert_proposals(facts) -> list[dict]:
    """抽取行 → `ctx.assert_proposals`（只加显式类型，不改任何字段）。"""
    return [dict(row, type="assert") for row in (facts or ())
            if isinstance(row, dict)]


def report_from_commit(rep, round_no: int, text, facts_n: int = 0) -> dict:
    """`fact_commit.commit` 报告 → 本模块旧报告形状（供既有读面/关系判定）。

    开态不直接写条目，但仍落 `fact_writeback.last_report`：`writes[]` 只列
    **提交成功的 assert 条目**（与旧路径同字段），`dropped[]` 合并提交器的
    dropped（重叠/重复/超限）与 rejected（校验不过）里的 assert 行，`counts`
    按旧键名映射。change 行不进 `writes[]`（它们不是写回抽出来的断言；关系
    判定只看写回新条目，旧路径同样不含变更条目）。
    """
    r = int(round_no or 0)
    wb = rep if isinstance(rep, dict) else {}
    applied = [a for a in (wb.get("applied") or []) if isinstance(a, dict)]
    dropped_rows = [d for d in (wb.get("dropped") or []) if isinstance(d, dict)]
    rejected_rows = [r_ for r_ in (wb.get("rejected") or []) if isinstance(r_, dict)]

    writes = [{
        "entry_id": _text(a.get("entry_id")),
        "entity_id": _text(a.get("entity_id")),
        "kind": _text(a.get("kind")),
        "content": _text(a.get("content")),
        "quote": _text(a.get("quote")),
        "source_type": _text(a.get("source_type")) or SOURCE_TYPE,
        "claim_id": _text(a.get("claim_id")),
        "story_time": dict(a.get("story_time") or {}),
    } for a in applied if _text(a.get("type")) == "assert"]

    dropped: list[dict] = []
    for d in dropped_rows:
        dropped.append({"reason": _text(d.get("reason"))[:60],
                        "row": dict(d.get("row") or {})})
    for d in rejected_rows:
        if _text(d.get("type")) == "assert":
            dropped.append({"reason": _text(d.get("reason"))[:80],
                            "row": dict(d.get("row") or {})})

    reasons = [d["reason"] for d in dropped]

    def _has(prefix):
        return sum(1 for x in reasons if x.startswith(prefix))

    counts = {
        "written": len(writes),
        "claim_written": sum(1 for w in writes if w.get("claim_id")),
        "conflict": 0,
        "duplicate": _has("duplicate") + _has("change_overlap"),
        "unresolved_entity": _has("unresolved_entity"),
        "invalid": sum(1 for x in reasons
                       if not x.startswith(("over_limit", "duplicate",
                                            "change_overlap",
                                            "unresolved_entity",
                                            "write_error", "apply_error"))),
        "over_limit": _has("over_limit"),
        "error": _has("write_error") + _has("apply_error"),
    }
    return {
        "round": r, "text_len": len(str(text or "")),
        "facts_n": int(facts_n or 0), "writes": writes, "conflicts": [],
        "dropped": dropped, "counts": counts, "error": "",
        "commit": dict(wb.get("counts") or {}),
    }


# ============================================================
# LLM 抽取（独立判定调用；失败不抛）
# ============================================================
async def _stream_text(llm, messages, *, temperature, max_tokens,
                       timeout) -> tuple[str, str]:
    """聚合一次非流式消费的 LLM 文本 → ``(raw, err)``；异常/超时不抛。

    故障返回 ``llm_failure:<类型>``，与
    「空响应/JSON 不合规」分开（写回报告 error 可归因）。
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
    except Exception as e:      # noqa: BLE001 - 抽取失败按「本轮不写」处理
        return "", f"llm_failure:{type(e).__name__}"
    return raw, ""


async def extract_facts(llm, text: str, known: list[dict]) -> tuple[list[dict], str, dict]:
    """调一次抽取判定（JSON 坏最多重发 1 次）→ (facts, error, meta)。

    永不抛异常：超时/异常 → ([], error, meta)；error 非空时调用方不写任何条目。
    """
    meta = {"attempts": 0}
    if llm is None:
        return [], "no_llm", meta
    body = str(text or "")[:MAX_TEXT_CHARS]
    msgs = build_extract_messages(body, known)
    err = "no_attempt"
    for attempt in range(EXTRACT_ATTEMPTS):
        meta["attempts"] = attempt + 1
        raw, lerr = await _stream_text(llm, msgs, temperature=EXTRACT_TEMPERATURE,
                                       max_tokens=EXTRACT_MAX_TOKENS,
                                       timeout=EXTRACT_TIMEOUT)
        if lerr:
            err = lerr                 # 故障 ≠ 不合规（报告 error 可归因）
            break
        if not raw.strip():
            err = "empty_response"
            break                  # 超时/异常/空响应不重发
        facts, err = parse_facts(raw)
        if not err:
            return facts, "", meta
        if attempt + 1 < EXTRACT_ATTEMPTS:
            msgs = [dict(m) for m in msgs]
            msgs[-1]["content"] = str(msgs[-1]["content"]) + EXTRACT_RETRY_NUDGE
    return [], err, meta


# ============================================================
# 接线：pre_persist 阶段钩子（实体登记之后、事件链/落档之前）
# ============================================================
async def fact_writeback_hook(ctx):
    """阶段钩子：每轮叙事定稿后抽显式事实写回条目（开关 FACT_WRITEBACK_ENABLED）。

    触发门：开关开 ∧ 非 OOC 轮 ∧ 正文非空且非 // 场外回应 ∧ 有已登记实体。
    关态一次判断直接返回——零 LLM 调用、零状态写入、零 trace（开关法：
    关掉即逐字回到不启用本钩子时）。任何异常只 trace 一条 warn，不向上抛。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False):
        return
    text = str(getattr(ctx, "round_text", "") or "")
    if not text.strip() or text.strip().startswith("//"):
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    def _gate_trace(module, event, detail=""):
        """Claim Gate 用的 bus.trace 三参适配（module, event, detail）。"""
        try:
            ctx.bus.trace(module, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        known = _known_entities(state)
    except Exception as e:      # noqa: BLE001 - 名单读失败按「无实体」不写
        trace("warn", f"round={round_no} 已登记名单读取失败"
                      f"（{type(e).__name__}: {e}），本轮跳过")
        return
    if not known:
        return                  # 无已登记实体 → 不写

    llm = getattr(ctx, "llm", None)
    if llm is None:
        trace("skip_no_llm", f"round={round_no} 无 llm 实例")
        return
    # 独立 fork：抽取不覆盖主生成实例的 assistant_text/tool_calls
    # （LLMClient.fork；测试替身无 fork 时直用原实例）
    call_llm = llm.fork() if hasattr(llm, "fork") else llm

    calls = 0
    try:
        facts, err, meta = await extract_facts(call_llm, text, known)
        calls = int(meta.get("attempts") or 0)
        # FACT_WRITEBACK_OBJECTIVE=0 时
        # 停用 objective 抽取（possession/location/relation），保留 identity/event。
        # 在提交/写回之前过滤；被过滤行进报告 dropped[]（reason=objective_disabled）。
        facts, objective_dropped = filter_objective_facts(facts)
        if objective_dropped:
            trace("objective_off",
                  f"round={round_no} FACT_WRITEBACK_OBJECTIVE=0："
                  f"过滤 objective 抽取 {len(objective_dropped)} 条"
                  f"（由 claim 物化）")
        # 地点判据（2026-12-13）：kind=location 必须有已登记 place 名或当前
        # 场景名；提案前一次滤掉（两写路径同一判据——开态提交器没有 state）。
        places = registered_place_names(state)
        facts, location_dropped = filter_location_facts(facts, places)
        if location_dropped:
            trace("location_dropped",
                  f"round={round_no} 无已登记地点名：跳过 "
                  f"{len(location_dropped)} 条 location 条目")
        # 抽取 facts 后、build_assert_proposals / 旧直写之前，逐条把 quote 扩到
        # 包含它的原段落（只加原文、不改写、不跨段落）。放在 location 过滤之后，
        # 保持既有 location 判据只看原 quote/content（不因扩展扩大接受面）。
        facts = expand_fact_quotes(facts, text)
        if err and not _fact_commit.enabled():
            report = {"round": round_no, "text_len": len(text),
                      "facts_n": 0, "writes": [], "conflicts": [],
                      "dropped": [], "error": err,
                      "counts": {"written": 0, "conflict": 0, "duplicate": 0,
                                 "unresolved_entity": 0, "invalid": 0,
                                 "over_limit": 0, "error": 0}}
            trace("warn", f"round={round_no} 抽取不可用（{err}），本轮不写")
        elif _fact_commit.enabled():
            # 开态只产 assert 提案，不写；
            # 2.2 末尾调 fact_commit.commit 统一合并（change 提案来自 1.6）。
            # 抽取失败（err）时 assert 提案为空，但仍调 commit——1.6 的 change
            # 提案不能因为写回抽取坏了就丢。
            if err:
                trace("warn", f"round={round_no} 抽取不可用（{err}），"
                              f"写回 assert 提案为空；仍提交 claim/change 提案")
                wb_proposals = []
            else:
                wb_proposals = build_assert_proposals(facts)
            # claim 物化提案（2.12 产）与
            # 写回 identity/event 提案在**同一次** fact_commit.commit 里写；
            # claim 提案在前（objective 单源优先级），MAX_ASSERTS 额度按
            # 写回上限另加 claim 条数（写回额度不被 claim 抢占）。
            claim_proposals = [p for p in (
                getattr(ctx, "claim_assert_proposals", None) or [])
                if isinstance(p, dict)]
            proposals = claim_proposals + wb_proposals
            ctx.assert_proposals = proposals
            rep = _fact_commit.commit(
                state,
                assert_proposals=proposals,
                change_proposals=getattr(ctx, "change_proposals", None) or [],
                round_no=round_no, draft=text,
                now=_entity_model.story_time_from_state(state),
                max_asserts=max_facts() + len(claim_proposals),
                trace=_gate_trace)
            ctx.fact_commit_report = rep
            report = report_from_commit(rep, round_no, text,
                                        facts_n=(0 if err else len(facts)))
            if err:
                report["error"] = err
            if objective_dropped:
                report["dropped"].extend(objective_dropped)
                report["counts"]["objective_filtered"] = len(objective_dropped)
            if location_dropped:
                report["dropped"].extend(location_dropped)
                report["counts"][LOCATION_WITHOUT_PLACE] = len(location_dropped)
                report["counts"]["invalid"] += len(location_dropped)
            trace("commit",
                  f"round={round_no} 提案 change "
                  f"{rep['proposal_counts']['change']} / assert "
                  f"{rep['proposal_counts']['assert']} → 应用 "
                  f"{rep['counts']['applied']} 条（change "
                  f"{rep['counts']['applied_change']} / assert "
                  f"{rep['counts']['applied_assert']}），丢弃 "
                  f"{rep['counts']['dropped']} 条，拒绝 "
                  f"{rep['counts']['rejected']} 条")
            for d in (rep.get("dropped") or [])[:3]:
                trace("commit_drop",
                      f"round={round_no} reason={d.get('reason')} "
                      f"kind={d.get('kind')} "
                      f"content={_text(d.get('content'))[:40]}")
            for d in (rep.get("rejected") or [])[:3]:
                trace("commit_reject",
                      f"round={round_no} type={d.get('type')} "
                      f"reason={d.get('reason')} "
                      f"subject={_text(d.get('subject'))[:40]}")
        else:
            report = apply_facts(state, facts, round_no, text,
                                 applied_changes=getattr(ctx, "change_applied", None),
                                 trace=_gate_trace)
            if objective_dropped:
                report["dropped"].extend(objective_dropped)
                report["counts"]["objective_filtered"] = len(objective_dropped)
            if location_dropped:
                report["dropped"].extend(location_dropped)
                report["counts"][LOCATION_WITHOUT_PLACE] = len(location_dropped)
                report["counts"]["invalid"] += len(location_dropped)
            trace("writeback",
                  f"round={round_no} 候选 {len(facts)} 条 → 写回 "
                  f"{report['counts']['written']} 条，冲突候选 "
                  f"{report['counts']['conflict']} 条，丢弃 "
                  f"{len(report['dropped'])} 条")
            for c in report["conflicts"][:3]:
                trace("candidate_conflict",
                      f"round={round_no} {c['entity_id']} · {c['entry_kind']}："
                      f"旧「{c['old_content'][:40]}」/ 新「{c['new_content'][:40]}」")
    except Exception as e:      # noqa: BLE001 - 写回旁路绝不阻断本轮
        trace("warn", f"round={round_no} 写回异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")
        return
    finally:
        try:
            cur = int(getattr(ctx, "llm_calls", 0) or 0)
            ctx.llm_calls = cur + calls
        except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
            pass
    try:
        _save_report(state, report)
    except Exception as e:      # noqa: BLE001 - 报告落盘失败不影响已写条目
        trace("warn", f"round={round_no} 报告落盘失败（{type(e).__name__}: {e}）")
