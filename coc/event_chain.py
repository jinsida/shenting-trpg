# -*- coding: utf-8 -*-
"""事件链压缩 v0
=================================================

定位
----
把「旧回合」压成事件卡（谁 / 做了什么 / 为什么 / 之后），补足关键词记忆缺的
前后逻辑。整条链分两段，互不干扰：

1. **提取（回检）**：每轮叙事定稿后（S1 之后、strict commit 之前）由
   `event_chain_hook` 调一次回检 AI，从 `ctx.round_text` 里摘 1–3 张事件卡，
   **程序只存，不判真假**；结果写 `state.typed_data.event_chain`（key=round_no）。
2. **注入（历史窗口外）**：`EventChain.on_player_input` 每轮把 `round_no - round > 8`
   的旧事件卡（最多 5 条，priority=3）注入 state 层；窗口内的近期回合不重复注入。

宪法依据
--------------------------------------------------
· 分工原则（程序管客观是否，AI 管叙事应该）：AI 只回答「这轮里发生了哪些事、
  谁对谁、因为什么、之后怎样」——这是叙事理解；「存哪个 key、存几条、注入
  哪几条」是程序的客观规则。本模块不生成叙事、不改写正文、不评价事件真假。
· AI 判断权保留（引擎不预判、不接管、不兜底）：程序只按固定窗口/上限取卡，
  不替 AI 合并、不补写 because/after、不判断哪条「更重要」。
· 盲 AI 原则：KP 侧只见注入的【事件链】一行行事实，不见「系统在扫描你」；
  回检提示词只讲职责与输出规范，不讲系统内部。
· 有序度（容忍失误、不做全覆盖防御）：LLM 失败 / JSON 不通 / 空列表 →
  报告记 error/skipped 后原样放行，不阻断本轮、不猜内容；单轮超 3 条截断。
· 剃刀原理：只建「提取 → 存卡 → 窗口外注入」一条链；不做分支级事件链、
  不做 UI、不加工具、不改生成提示词/S1。
· 开关法：`config.EVENT_CHAIN_ENABLED` 缺省 0。关态 = 钩子一次判断后直接返回，
  EventChain 模块也不装配——零 LLM 调用、零状态写入、零 trace、模块数不变，
  与加本模块之前逐项相同。

归一
---------------------------------
只做「称呼查表」和「原文子串核对」，不做语义推断：

· who：叙事里的「你 / 玩家 / 我」→ `pc.core.name`；与已知实体（pc/npc/unknown）
  的名字或已登记别名**精确匹配** → 该实体规范名（core.name）；原文只给纯代词
  （他/她/它/他们…）→ **保留原文**并标 `who_status="unresolved"`（不猜指代）。
  只读 state 里已有的名字与别名，不新增实体、不写关系。
· because：**可以是概括**，不要求出现字面连接词，也不要求是原文子串；
  但必须有 `because_evidence`——它必须是本轮送判正文的逐字子串（不补写、不推断）。
  无证据 → because 清空；证据不是原文 → 两者都清空；证据在原文但语义是否成立，
  程序不判，保留交审计。
· 归一状态落在事件卡的扩展键上（不进 12 字段协议）：
  `who_status = "pc" | "canonical" | "unresolved"`（仅命中/不明时写，其余不写）。

接缝（engine/ 零 coc import）
---------------------------------
· 提取钩子经 `coc/default_services.build_stage_hooks()` 注册为 `pre_persist`
  阶段钩子（order=2.5，排在敏感词 1.0、实体扫描 2.0 之后看终稿）。
· 注入模块只在开关开时由 `coc/assembly.build_coc_engine` 注册进 ModuleBus，
  走既有 `on_player_input` 派发（`engine/game_loop.py` 一字未改）。
· 钩子异常由 `Engine._run_stage_hooks` 统一 trace(hook_error) 后跳过，与本模块
  内部 try/except 构成两层「失败不阻断」。

因果线叙事化
--------------------------------------------
只改**注入渲染**，不改取数/窗口/存储/提取：同一批窗口外旧事件卡（>8 轮、≤5 条），
`EVENT_CHAIN_NARRATIVE=1` 时由「每卡一行」改成一段 2–5 句叙事（`render_narrative`）：

· 按**轮次/存储顺序**（= 故事时序）展平后原序输出，不重排、不挑重点；
· 承接词只用「那晚 / 后来 / 再后来」（首句「那晚」，第二句「后来」，第三句起
  「再后来」；每条事件一句，句数=事件数）；「在这之前」**不启用**——窗口只取
  最近 5 条旧事件、链上一律升序，没有倒叙可承接，硬插会替 AI 编顺序；
· 有 `because`（且按既有口径有 `because_evidence`）才写「因为{because}」；
  无 because 不写原因、只写「之后{after}」；不渲染证据原文；
· 只用 who / action / target / because / after / place 六个字段；
  time / before / who_knows / quote / scene_id 一律不入叙事（防补细节）；
· 不补外貌/心理/天气，不加「事件R / 【事件链】/ 记录 / 条目」这类机制词；
  字段原文一个字不改（去空白/截断是存储侧已有的卫生口径）。
· 门：`EVENT_CHAIN_NARRATIVE` 缺省 0 = 逐字回到原事件行；只有 1 才换渲染。
  单独置 1、`EVENT_CHAIN_ENABLED=0` 时不装配模块 → 零注入（开关法）。

cause / supersede 字段
------------------------------------------------------------------
每张事件卡只加三个扩展键（**不进 12 字段提取协议、不进注入渲染、不改 KP**）：

    id          "ev_r{轮次}_{卡内序号}"   # 存卡时生成，只作 cause_ids 引用锚
    cause_ids   ["ev_..."]               # 直接前驱事件：同轮同 who 或同 target 的
                                         # 上一张 + 本卡 because 非空 → 只取最近 1 张
    supersedes  []                       # 被本卡纠正的事件（只落字段，留接口）

· 旧卡缺 `cause_ids` / `supersedes` → 读回 `[]`（`get_card` 只读归一，不补写、
  不改存储原档）；新卡保存时始终写两字段。
· `cause_ids` 只做**最小填充**：同轮（同一张 round 卡内）更早的卡里同 who 或同
  target 者、且本卡 `because` 非空 → 取**最近 1 张**的 id；找不到 → `[]`。
  不跨轮、不猜指代、不判因果是否成立（because 是否成立由既有的证据核对与审计管）。
· `supersedes` 只落字段，不做 retcon 自动填充。
· 宪法依据：分工原则（同 who / 同 target 是程序可判的客观关系，因果语义仍归 AI 与
  审计）、AI 判断权保留（程序只连最近一张，不替 AI 挑哪条「更重要」）、剃刀原理
  （只落两字段 + 一条最小规则，不加检索/状态机/retcon）、开关法（不新增开关，注入与
  KP 面零变化——`EVENT_CHAIN_ENABLED` 关态仍逐字回到加字段之前）。

数据落点
--------
`state.typed_data.event_chain`（扩展类型，首次写入/注册时登记）：

    "1" -> {"round": 1, "events": [{who, action, target, place, time,
                                     because, because_evidence, before, after,
                                     who_knows, quote, scene_id,
                                     cause_ids, supersedes,
                                     id?（保存时生成）,
                                     who_status?, who_entity_id?,
                                     target_entity_id?}, ...]}
    "2" -> {...}
    "rounds" -> [1, 2, ...]      # 仅程序自用索引（记录哪些轮有卡），不是事件卡

`who_status`（可选扩展键）：`pc` = 由「你/玩家/我」换成 PC 名；
`canonical` = 已知名/别名换成规范名；`unresolved` = 纯代词指代不明、保留原文。
不写 = 原文称呼原样保留（无命中、也非不明代词）。

`who_entity_id` / `target_entity_id`（可选扩展键）：
由 `entity_model.resolve_mention` 只读解析 who / target 到已登记实体；
无命中写 `""`（unresolved），**不新建实体、不改注入渲染、不改 12 字段协议**。

事件卡 key 严格是轮次号。注入时经索引取候选轮，
按窗口过滤、按时间序取最近 5 条——不读快照、不遍历实体，避免热路径拷贝。
"""
from __future__ import annotations

import asyncio
import json
import time

import config  # noqa: E402  （开关 EVENT_CHAIN_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （别名读面：core.aliases + alias 条目单源）
from coc.entity_scan import normalize_mention as _normalize_mention  # noqa: E402  （称呼书写归一单源，只剥引号/句读，不做近义归并）
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先，多实例不串台）
from engine.json_extract import extract_json_object as _extract_json_object  # noqa: E402  （JSON 提取单源）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402  （模块基类）

MODULE_NAME = "event_chain"
STATE_TYPE = "event_chain"          # 事件卡落点（扩展类型；不进 CORE_STATE_TYPES）
INDEX_KEY = "rounds"                # 内部索引：有卡的轮次（程序自用，不注入）
WINDOW = 8                          # 历史窗口：round_no - event.round > 8 才算窗口外
MAX_INJECT = 5                      # 单轮最多注入事件条数
INJECT_PRIORITY = 3                 # 注入优先级（state 层；数值小者更硬）
MAX_EVENTS = 3                      # 每轮最多存 3 条（提取协议：每轮 1–3 条）

# ---- 叙事渲染 ----
NARRATIVE_FIRST = "那晚"            # 首句承接：故事起点
NARRATIVE_SECOND = "后来"           # 第二句承接
NARRATIVE_MORE = "再后来"           # 第三句起承接
NARRATIVE_MAX_SENTENCES = 5         # 上限（单轮注入 ≤5 条，句数=事件数）
# 叙事骨架禁词（机制词；只测模板骨架——字段原文照旧不改写）
NARRATIVE_BANNED = ("【事件链】", "事件R", "记录", "条目", "原文：", "because", "after")

MAX_TEXT_CHARS = 6000               # 送判正文上限（超长只判前段，报告标 truncated）
MAX_FIELD_CHARS = 80                # 单字段存储上限（防卡片膨胀；只截断，不改写）
MAX_QUOTE_CHARS = 160               # quote 字段上限

SCAN_TEMPERATURE = 0.0
SCAN_MAX_TOKENS = 900
SCAN_TIMEOUT = 12.0                 # 单次超时（秒）——超时即记 error 放行
SCAN_ATTEMPTS = 2                   # JSON 不通过重发 1 次；超时/异常不重发
SCAN_RETRY_NUDGE = "\n只输出 JSON，不要任何其他文字、不要解释。"

# 事件卡字段（顺序即报告/存储顺序）
FIELDS = ("who", "action", "target", "place", "time",
          "because", "because_evidence", "before", "after", "who_knows",
          "quote", "scene_id")

# ---- cause / supersede 引用字段 ----
# 三键都是存卡扩展键，不进 FIELDS（提取协议）、不进注入渲染。
CARD_KEYS = ("cause_ids", "supersedes")   # 保存始终写；旧卡读回缺省 []
ID_FIELD = "id"                           # 引用锚：ev_r{轮次}_{卡内序号}
ID_PREFIX = "ev"

# ---- who 归一 ----
PC_WHO = frozenset({"你", "玩家", "我"})       # 叙事称呼 → 玩家角色规范名
# 纯代词：原文只给这些时无法确定是谁——保留原文 + 标 unresolved，不猜。
UNRESOLVED_WHO = frozenset({
    "他", "她", "它", "他们", "她们", "它们", "他/她",
    "有人", "某人", "那人", "这人", "这个人", "那个人", "对方", "众人", "大家",
})
KNOWN_ACTOR_TYPES = ("pc", "npc", "unknown")   # 可作 who 的实体类型（place/item 不作 who）
# because 的「空值」写法（AI 用词当空；比对原文前先归零，不当作原因存）。
EMPTY_BECAUSE = frozenset({"无", "没有", "空", "none", "null", "n/a", "na", "-", "—"})

SCAN_SYSTEM = (
    "你是跑团叙事文本的事件卡标注器。只做事后提取：不写叙事、不改写文本、"
    "不补造情节、不判断真假。\n"
    "从【本轮叙事】里摘出 1-3 条真正发生的事件，每条是一张事件卡：\n"
    "  who —— 谁（事件的主动方）；叙事里的「你 / 玩家 / 我」指【玩家角色】，"
    "who 一律写【玩家角色】的名字；有【已知名单】时用名单上的规范名"
    "（别名也写成名单上的名字）；只有原文用「他 / 她 / 它 / 他们」这类"
    "代词时才照抄代词，不要猜是谁；\n"
    "  action —— 做了什么（动词短语，必须填）；\n"
    "  target —— 对谁 / 对什么（可空）；\n"
    "  place —— 在哪里（可空）；\n"
    "  time —— 何时（文本里的时间线索，可空）；\n"
    "  because —— 为什么（动机/原因）：可以概括。看这个动作的目的（他为什么做）、"
    "或这个结果的来由（为什么会这样），用一句自己的话写清；不必出现"
    "「因为 / 所以」这类连接词。动作本身带目的、或前后文显出后果，都算；"
    "只有实在看不出目的/来由时才留空（不编原因、不推断）；\n"
    "  because_evidence —— 支撑 because 的原文证据：从【本轮叙事】里逐字照抄"
    "一小段最能看出这个目的/来由的原话（8~30 字即可，必须与原文一字不差、"
    "不加字、不改写）；有 because 就必须有这一句；没有证据，because 也必须留空；\n"
    "  before —— 此前状态/前情（可空）；\n"
    "  after —— 之后的结果/后果（文本已显出或直接蕴含，可空）；\n"
    "  who_knows —— 谁知道这件事（可空）；\n"
    "  quote —— 支撑这件事的原文关键句（照抄原文，可空）；\n"
    "  scene_id —— 这件事发生的场景名（可空）。\n"
    "只摘叙事里已经发生的事；计划、猜测、假设不算。没有事件就输出空列表。\n"
    '输出 JSON：{"events":[{"who":"","action":"","target":"","place":"",'
    '"time":"","because":"","because_evidence":"","before":"","after":"",'
    '"who_knows":"","quote":"","scene_id":""}]}；不写别的、不要解释。'
)


# ============================================================
# 当前 llm 取值（与 coc/entity_scan 同款：请求作用域优先，bind_llm 全局兜底）
# ============================================================
_LLM = None


def bind_llm(llm) -> None:
    """装配时绑定主 llm 实例（coc/assembly 注入同一实例，零旁路）。"""
    global _LLM
    _LLM = llm


def _llm_now():
    """当前该用的 llm：请求作用域（llm_scope）优先，无作用域回退 bind_llm。"""
    _scoped = _llm_scope.get_current()
    return _scoped if _scoped is not None else _LLM


# ============================================================
# 提示词 / 解析（纯函数，便于直测）
# ============================================================
def _text(value, limit: int = MAX_FIELD_CHARS) -> str:
    """字段归一：去两端空白 + 截断（只做存储卫生，不改写、不补全内容）。"""
    return str(value or "").strip()[:limit]


# ============================================================
# who / because 归一（只查表与子串核对，不推断）
# ============================================================
def _pc_name(state) -> str:
    """读玩家角色规范名（首个 pc 实体的 core.name）；无 → ""（不猜）。"""
    try:
        for ent in state.list_entities() or []:
            if not isinstance(ent, dict) or str(ent.get("type") or "") != "pc":
                continue
            core = ((ent.get("data") or {}).get("core") or {})
            name = _normalize_mention(core.get("name"))
            if name:
                return name
    except Exception:      # noqa: BLE001 - 只读防呆：读不到就当没有 PC 名
        return ""
    return ""


def _known_actors(state) -> list[dict]:
    """读已知可作 who 的实体（pc/npc/unknown）：`[{name, aliases}]`。

    别名取 `entity_model.list_aliases`（core.aliases + kind=alias 条目，单源）；
    只读，不新建实体、不做近义归并（称呼是不是同一人由 AI 在扫描侧指认）。
    """
    out: list[dict] = []
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        return out
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        if str(ent.get("type") or "") not in KNOWN_ACTOR_TYPES:
            continue
        core = ((ent.get("data") or {}).get("core") or {})
        name = _normalize_mention(core.get("name"))
        if not name:
            continue
        aliases: list[str] = []
        try:
            raw = _entity_model.list_aliases(state, str(ent.get("id") or ""))
            aliases = [_normalize_mention(a) for a in raw]
        except Exception:      # noqa: BLE001 - 别名读失败不影响名字匹配
            aliases = []
        aliases = [a for a in dict.fromkeys(aliases) if a and a != name]
        out.append({"name": name, "aliases": aliases})
    return out


def _name_index(known: list[dict] | None) -> dict[str, str]:
    """已知名单 → {称呼: 规范名}（名字 + 别名；同名先到先得，与 state 精确名同口径）。"""
    idx: dict[str, str] = {}
    for e in known or []:
        if not isinstance(e, dict):
            continue
        name = _normalize_mention(e.get("name"))
        if not name:
            continue
        idx.setdefault(name, name)
        for a in (e.get("aliases") or []):
            key = _normalize_mention(a)
            if key:
                idx.setdefault(key, name)
    return idx


def normalize_who(who, pc_name: str = "",
                  name_index: dict[str, str] | None = None) -> tuple[str, str]:
    """单值归一 → `(who, status)`；status ∈ {"", "pc", "canonical", "unresolved"}。

    · 「你 / 玩家 / 我」→ PC 规范名（无 PC 名 → 保留原文 + unresolved）；
    · 与已知名/别名精确匹配 → 规范名；
    · 纯代词 → 保留原文 + unresolved（不猜指向）；
    · 其余原样保留（不猜、不补）。
    """
    raw = str(who or "").strip()
    if not raw:
        return raw, ""
    key = _normalize_mention(raw)
    if key in PC_WHO:
        if pc_name:
            return pc_name, "pc"
        return raw, "unresolved"
    canon = (name_index or {}).get(key)
    if canon:
        return canon, "canonical"
    if key in UNRESOLVED_WHO:
        return raw, "unresolved"
    return raw, ""


def normalize_events(state, events: list[dict], *,
                     pc_name: str | None = None,
                     known: list[dict] | None = None) -> list[dict]:
    """对一批事件卡做 who 归一 + who/target 实体解析（原地改副本；只查表，不推断）。

    额外键 `who_status` 只在命中（pc/canonical）或指代不明（unresolved）时写，
    不属于 12 字段协议、不参与注入渲染；`pc_name`/`known` 可由调用方预先读好，
    省一次 state 读。

    每张卡再落 `who_entity_id` / `target_entity_id`
    （`entity_model.resolve_mention` 只读解析；无命中写 ""），供后台对账读取；
    不新建实体、不改 who 文本、不改注入格式。
    """
    pc = _pc_name(state) if pc_name is None else str(pc_name or "")
    idx = _name_index(_known_actors(state) if known is None else known)
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        old = str(ev.get("who") or "")
        new, status = normalize_who(old, pc, idx)
        if new != old:
            ev["who"] = new
        if status:
            ev["who_status"] = status
        else:
            ev.pop("who_status", None)
        # who/target → 已登记实体 id（可为空）；只读解析，不新建实体
        who_hit = _entity_model.resolve_mention(state, new)
        ev["who_entity_id"] = str((who_hit or {}).get("entity_id") or "")
        target_hit = _entity_model.resolve_mention(
            state, str(ev.get("target") or ""))
        ev["target_entity_id"] = str((target_hit or {}).get("entity_id") or "")
    return events


def filter_because_evidence(events: list[dict], text: str) -> dict:
    """按本轮原文核对 because / because_evidence（原地）；返回计数。

    口径：
    · because 可以是概括，不要求字面连接词，也不要求是原文子串；
    · because_evidence 必须是本轮送判正文的**逐字子串**——它是因果的唯一证据；
    · 无证据 → because 置空（不推断、不补写）；
    · 证据不是原文子串 → 连同 because 一起清空（拒绝）；
    · 证据在原文但语义是否成立，程序不判，保留交审计。

    返回 `{"because_dropped": n, "evidence_rejected": m}`：
    `because_dropped` = 有 because 但无有效证据而清空；
    `evidence_rejected` = 给了证据但不是原文逐字子串而拒绝。
    """
    src = str(text or "")
    dropped = 0
    rejected = 0
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        because = str(ev.get("because") or "").strip()
        evidence = str(ev.get("because_evidence") or "").strip()
        if because.lower() in EMPTY_BECAUSE:
            because = ""
        if evidence.lower() in EMPTY_BECAUSE:
            evidence = ""
        if evidence and evidence not in src:
            rejected += 1
            because = ""
            evidence = ""
        elif not evidence:
            if because:
                dropped += 1
            because = ""
            evidence = ""
        elif not because:
            evidence = ""          # 没写原因，证据无所依附（不补 because）
        ev["because"] = because
        ev["because_evidence"] = evidence
    return {"because_dropped": dropped, "evidence_rejected": rejected}


def _known_lines(known: list[dict] | None) -> str:
    """已知名单渲染：`- 名字` / `- 名字（别名：a、b）`（不给 id——程序侧对账）。"""
    lines: list[str] = []
    seen: set[str] = set()
    for e in known or []:
        if not isinstance(e, dict):
            continue
        name = _normalize_mention(e.get("name"))
        if not name or name in seen:
            continue
        seen.add(name)
        aliases = [_normalize_mention(a) for a in (e.get("aliases") or [])]
        aliases = [a for a in dict.fromkeys(aliases) if a and a != name]
        line = f"- {name}"
        if aliases:
            line += "（别名：" + "、".join(aliases) + "）"
        lines.append(line)
    return "\n".join(lines)


def scan_messages(text: str, round_no: int = 0, *,
                  known: list[dict] | None = None,
                  pc_name: str = "") -> list[dict]:
    """构造判定消息（system + user）；纯函数，无副作用。

    `pc_name` / `known` 存在时把「【玩家角色】」与「【已知名单】」写进 user 面，
    让 who 有规范名可抄（盲 AI：只给世界内事实，不讲系统内部）。
    """
    head = ""
    if pc_name:
        head += f"【玩家角色】{pc_name}\n\n"
    lines = _known_lines(known)
    if lines:
        head += f"【已知名单】\n{lines}\n\n"
    user = (f"【本轮回合】R{int(round_no or 0)}\n\n"
            f"{head}【本轮叙事】\n{str(text or '')}")
    return [{"role": "system", "content": SCAN_SYSTEM},
            {"role": "user", "content": user}]


def parse_events(raw: str) -> tuple[list[dict], str]:
    """解析 LLM 原文 → (events, error)。

    events 元素为 12 字段 dict（值均已归一/截断）；任何不合法（无 JSON /
    非对象 / events 非列表）→ ([], error)。单条非 dict、action 为空、
    或同轮 (who, action, target) 重复 → 丢弃该条（不猜、不补）；
    超过 MAX_EVENTS 条只取前 MAX_EVENTS 条。
    """
    obj = _extract_json_object(raw)
    if not obj:
        return [], "json_not_found"
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return [], f"json_decode:{e}"
    if not isinstance(data, dict):
        return [], "not_object"
    items = data.get("events")
    if not isinstance(items, list):
        return [], "events_not_list"
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        ev = {f: _text(it.get(f), MAX_QUOTE_CHARS if f == "quote"
                       else MAX_FIELD_CHARS) for f in FIELDS}
        if not ev["action"]:
            continue                       # 卡片最小完整性：至少说清发生了什么
        key = (ev["who"], ev["action"], ev["target"])
        if key in seen:
            continue                       # 同轮同事件只留一条
        seen.add(key)
        out.append(ev)
        if len(out) >= MAX_EVENTS:
            break
    return out, ""


# ============================================================
# 程序侧存储（唯一写入面；只存不判）
# ============================================================
def _ensure_type(state) -> None:
    """注册事件卡类型（幂等；扩展类型，不进冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="事件链：每轮事件卡（key=round_no；only 存不判真假）")


def _id_list(value) -> list[str]:
    """引用列表归一：只收非空字符串、去重保序；非列表（旧卡缺字段）→ []。"""
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for x in value:
        s = str(x or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def event_id(round_no: int, seq: int) -> str:
    """事件卡稳定 id：`ev_r{轮次}_{卡内序号}`（seq 从 0 起，显示序号从 1 起）。"""
    return f"{ID_PREFIX}_r{int(round_no or 0)}_{int(seq) + 1}"


def _same_actor_or_target(prev: dict, cur: dict) -> bool:
    """同轮上一张卡与本卡是否「同 who 或同 target」（去空白后精确匹配；空值不算）。"""
    for field in ("who", "target"):
        a = _text(prev.get(field))
        b = _text(cur.get(field))
        if a and a == b:
            return True
    return False


def fill_card_links(events: list[dict], round_no: int = 0) -> list[dict]:
    """最小填充 `cause_ids` / `supersedes`（原地改传入副本）。

    · 每张卡缺 `id` 才补：`ev_r{轮次}_{序号}`，作为 `cause_ids` 的引用锚；
    · `cause_ids`：仅当本卡 `because` 非空，且同轮更早的卡里有同 who 或同 target
      者 → 取**最近 1 张**的 id；找不到 → []；调用方已给非空值则原样保留（留接口）；
    · `supersedes`：只落字段——缺省 []，调用方给了就保留，不做 retcon 填充。
    """
    prev: list[dict] = []
    for seq, ev in enumerate(events or []):
        if not isinstance(ev, dict):
            continue
        if not str(ev.get(ID_FIELD) or "").strip():
            ev[ID_FIELD] = event_id(round_no, seq)
        ev["supersedes"] = _id_list(ev.get("supersedes"))
        cause = _id_list(ev.get("cause_ids"))
        if not cause and str(ev.get("because") or "").strip():
            for prior in reversed(prev):
                prior_id = str(prior.get(ID_FIELD) or "").strip()
                if prior_id and _same_actor_or_target(prior, ev):
                    cause = [prior_id]
                    break
        ev["cause_ids"] = cause
        prev.append(ev)
    return events


def normalize_card(raw) -> dict | None:
    """读面归一：旧卡缺 `cause_ids` / `supersedes` → `[]`；返回副本（不改存储原档）。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("events"), list):
        return None
    card = dict(raw)
    events: list = []
    for ev in raw.get("events") or []:
        if not isinstance(ev, dict):
            events.append(ev)          # 坏档元素原样保留（旧口径不吞、不改）
            continue
        row = dict(ev)
        for key in CARD_KEYS:
            row[key] = _id_list(row.get(key))
        events.append(row)
    card["events"] = events
    return card


def save_card(state, round_no: int, events: list[dict]) -> dict:
    """把一轮事件卡写入 `event_chain`（key=轮次号）并维护索引。

    只做「存」：不校验事件真假、不合并、不补 because/after；单轮超过 MAX_EVENTS 截断。
    保存时始终写 `cause_ids` / `supersedes`（旧卡缺省 []），并做最小填充
    （`fill_card_links`）；`id` 只在缺时生成，不改写既有值。
    """
    _ensure_type(state)
    r = int(round_no or 0)
    card = {"round": r,
            "events": [dict(e) for e in events or [] if isinstance(e, dict)][:MAX_EVENTS]}
    fill_card_links(card["events"], r)
    state.set_data(STATE_TYPE, str(r), card, source=MODULE_NAME)
    rounds = list_rounds(state)
    if r not in rounds:
        rounds.append(r)
        state.set_data(STATE_TYPE, INDEX_KEY, sorted(rounds), source=MODULE_NAME)
    return card


def get_card(state, round_no: int) -> dict | None:
    """读一轮事件卡；无记录/坏档 → None（不抛）。

    读面归一——旧卡缺 `cause_ids` / `supersedes` → 读回 `[]`；
    返回副本，不补写存储原档（写入面仍只有 `save_card`）。
    """
    try:
        raw = state.get_data(STATE_TYPE, str(int(round_no or 0)), None)
    except (TypeError, ValueError):
        return None
    return normalize_card(raw)


def list_rounds(state) -> list[int]:
    """读有卡的轮次（升序、去重、只收正整数）；坏档/空 → []（不抛）。"""
    try:
        raw = state.get_data(STATE_TYPE, INDEX_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到就当没有
        return []
    out: set[int] = set()
    if isinstance(raw, (list, tuple)):
        for x in raw:
            try:
                n = int(x)
            except (TypeError, ValueError):
                continue
            if n > 0:
                out.add(n)
    return sorted(out)


def pick_window_events(state, round_no: int, *,
                       window: int = WINDOW,
                       limit: int = MAX_INJECT) -> list[tuple[int, dict]]:
    """取「窗口外旧事件」`[(round, ev), …]`（最多 limit 条，时间序）。

    规则：只取 `round_no - event.round > window` 的历史窗口外
    事件；按轮次升序展平后取**最近 limit 条**（离当前最近的旧事件最可能仍相关），
    卡内事件保持存储序。窗口内（含当前轮）不取。事件行/叙事两种渲染共用本函数
    （只换渲染，不改取数口径）。
    """
    cur = int(round_no or 0)
    eligible = [r for r in list_rounds(state) if r < cur and cur - r > window]
    flat: list[tuple[int, dict]] = []
    for r in eligible:
        card = get_card(state, r)
        if not card:
            continue
        for ev in card.get("events") or []:
            if isinstance(ev, dict):
                flat.append((r, ev))
    return flat[-max(0, int(limit)):] if limit else []


def build_injection_lines(state, round_no: int, *,
                          window: int = WINDOW, limit: int = MAX_INJECT) -> list[str]:
    """组装「窗口外旧事件」注入行（最多 limit 条，时间序）。

    每行一个事件卡、行首统一 `【事件链】R{round}`；窗口内（含当前轮）不注入。
    这是 `EVENT_CHAIN_NARRATIVE=0`（缺省）的原事件行渲染。
    """
    picked = pick_window_events(state, round_no, window=window, limit=limit)
    return [_render_event(r, ev) for r, ev in picked]


def _render_event(round_no: int, ev: dict) -> str:
    """单张事件卡 → 一行注入文本。

    形如 `【事件链】R12 谁 对 谁 做了什么；因为…（原文：…）；之后…`；
    because 与 because_evidence 成对才渲染（无证据不成立，旧卡/直存卡不补证据）；
    after 为空时省略。place/time 等其余字段只存不注入（控 token）。
    """
    who = _text(ev.get("who"))
    action = _text(ev.get("action"))
    target = _text(ev.get("target"))
    if who and target:
        core = f"{who} 对 {target} {action}"
    elif who:
        core = f"{who} {action}"
    else:
        core = f"{target} {action}" if target else action
    line = f"【事件链】R{int(round_no or 0)} {core}".rstrip()
    because = _text(ev.get("because"))
    evidence = _text(ev.get("because_evidence"))
    after = _text(ev.get("after"))
    if because and evidence:
        line += f"；因为{because}（原文：{evidence}）"
    if after:
        line += f"；之后{after}"
    return line


# ============================================================
# 叙事渲染（只读渲染，无状态、无 LLM）
# ============================================================
def _narrative_clause(ev: dict) -> str:
    """单张事件卡 → 一个叙事分句（只用 who/action/target/because/after/place）。

    形如 `{who}在{place}对{target}{action}，因为{because}，之后{after}`：
    · place 与 action/who 重复时不叠加，target 已在 action 里时不重复；
    · because 与 because_evidence 成对才写「因为」（与事件行同口径：无证据不成立）；
    · after 为空时省略；time/before/who_knows/quote/scene_id 一律不读。
    空卡（无 who/action）→ ""（调用方跳过，不补字）。
    """
    who = _text(ev.get("who"))
    action = _text(ev.get("action"))
    target = _text(ev.get("target"))
    place = _text(ev.get("place"))
    if not who and not action:
        return ""
    if who:
        prefix = who
        if place and place not in action and place not in who \
                and not action.startswith("在"):
            prefix += f"在{place}"      # action 自带「在…」不再叠地点，防「在更楼在半夜」
        if target and target not in action and target != who:
            prefix += f"对{target}"          # 有 who 才用「对」，无 who 不编主语
        core = f"{prefix}{action}"
    else:
        head = ""
        if place and place not in action and not action.startswith("在"):
            head += f"在{place}"
        if target and target not in action and target not in place:
            head += target                   # who 空 → target 顶主语（不加「对」）
        core = f"{head}{action}"
    because = _text(ev.get("because"))
    evidence = _text(ev.get("because_evidence"))
    after = _text(ev.get("after"))
    if because and evidence:
        core += f"，因为{because}"
    if after and after not in core:
        core += f"，之后{after}"
    return core


def render_narrative(picked: list[tuple[int, dict]]) -> str:
    """窗口外旧事件 → 一段 2–5 句因果叙事。

    输入是 `pick_window_events` 的时间序 `[(round, ev), …]`；输出一段连续中文：

        那晚，{ev1}。后来，{ev2}。再后来，{ev3}。

    · 顺序 = 输入序（轮次/存储序），不重排、不选重点；
    · 承接只用「那晚 / 后来 / 再后来」；「在这之前」不启用（链上升序，见头注）；
    · 每条事件一句（句数 = 事件数，≤5 条 → 天然落在 2–5 句内）；
    · 1 条 → 1 句（**不补句**——补第二句就得编事实，违反「不补细节」）；
    · 空列表 / 全空卡 → ""（调用方不改注入）。
    """
    clauses = [_narrative_clause(ev) for _r, ev in (picked or []) if isinstance(ev, dict)]
    clauses = [c for c in clauses if c][:NARRATIVE_MAX_SENTENCES]
    if not clauses:
        return ""
    out: list[str] = []
    for i, c in enumerate(clauses):
        if i == 0:
            conn = NARRATIVE_FIRST
        elif i == 1:
            conn = NARRATIVE_SECOND
        else:
            conn = NARRATIVE_MORE
        out.append(f"{conn}，{c}。")
    return "".join(out)


def build_injection_text(state, round_no: int, *,
                         window: int = WINDOW, limit: int = MAX_INJECT) -> str:
    """组装「窗口外旧事件」叙事注入段（`EVENT_CHAIN_NARRATIVE=1` 用）。

    取数与事件行完全同源（`pick_window_events`：>8 轮、≤5 条、时间序），
    只把渲染换成 `render_narrative`；无卡/全空卡 → ""（零注入）。
    """
    picked = pick_window_events(state, round_no, window=window, limit=limit)
    return render_narrative(picked)


# ============================================================
# 提取器
# ============================================================
class EventChainScanner:
    """事件链提取器。

    只做两件事：① 调一次回检 LLM 拿事件卡 JSON；② 解析后存进状态。
    **不判真假、不改正文、不生成叙事。**

    用法::

        scanner = EventChainScanner(llm)          # 或 None（取 bind_llm/作用域）
        report = await scanner.scan_and_store(state, text, round_no)
        # report["events"] / ["stored"] / ["error"]

    `scan_and_store` 永不抛异常：超时/异常/JSON 不通 → 报告带 error 返回
    （失败不阻断）。

    `scan()` 只判定不落库（供测试/离线复核）；`scan_and_store()` 是钩子入口。
    """

    def __init__(self, llm=None, *, timeout: float = SCAN_TIMEOUT,
                 max_tokens: int = SCAN_MAX_TOKENS,
                 attempts: int = SCAN_ATTEMPTS) -> None:
        self._llm = llm
        self._timeout = float(timeout)
        self._max_tokens = int(max_tokens)
        self._attempts = max(1, int(attempts))

    # ---------------- 内部：一次判定请求 ----------------
    def _llm_handle(self):
        if self._llm is not None:
            return self._llm
        return _llm_now()

    async def _call(self, messages: list[dict]) -> str:
        """一次独立判定请求（temperature=0 / 小帽 / 无工具 / 同一 llm 实例）。"""
        llm = self._llm_handle()
        if llm is None:
            raise RuntimeError("event_chain: 未绑定 llm（coc/assembly 应注入同一实例）")
        raw = ""
        async for ev in llm.stream_chat(messages, None,
                                        temperature=SCAN_TEMPERATURE,
                                        max_tokens=self._max_tokens,
                                        allow_empty=True):
            if ev.get("type") == "delta":
                raw += str(ev.get("text") or "")
            elif ev.get("type") == "stream_reset":
                raw = ""
        return raw

    async def judge(self, text: str, round_no: int = 0, *,
                    known: list[dict] | None = None,
                    pc_name: str = "") -> tuple[list[dict], str, dict]:
        """只调 LLM 并解析：返回 (events, error, meta{latency_ms, attempts})。"""
        t0 = time.monotonic()
        meta = {"latency_ms": 0, "attempts": 0}
        body = str(text or "")[:MAX_TEXT_CHARS]
        msgs = scan_messages(body, round_no, known=known, pc_name=pc_name)
        err = "json_not_found"
        for attempt in range(self._attempts):
            meta["attempts"] = attempt + 1
            try:
                raw = await asyncio.wait_for(self._call(msgs), timeout=self._timeout)
            except asyncio.TimeoutError:
                meta["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return [], "timeout", meta
            except Exception as e:      # noqa: BLE001 - 失败只记错误，不炸本轮
                meta["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return [], f"{type(e).__name__}: {e}", meta
            events, err = parse_events(raw)
            if not err:
                meta["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return events, "", meta
            if attempt + 1 < self._attempts:
                msgs = [dict(m) for m in msgs]
                msgs[-1]["content"] = str(msgs[-1]["content"]) + SCAN_RETRY_NUDGE
        meta["latency_ms"] = int((time.monotonic() - t0) * 1000)
        return [], err, meta

    # ---------------- 公开：判定 / 判定+落库 ----------------
    async def scan(self, text: str, round_no: int = 0, *,
                   known: list[dict] | None = None,
                   pc_name: str = "") -> dict:
        """只判定：LLM → 解析 → because 证据核对 → 报告（不落库、不写状态）。

        because 可为概括；其证据 `because_evidence` 必须逐字出现在送判正文里，
        否则清空并在报告 `because_dropped` / `evidence_rejected` 计数；
        who 归一需要 state，只在 `scan_and_store` 做（本方法不猜）。
        """
        r = int(round_no or 0)
        body = str(text or "")
        report: dict = {"round": r, "text_len": len(body), "events": [],
                        "stored": False, "error": "", "skipped": "",
                        "latency_ms": 0, "attempts": 0, "because_dropped": 0,
                        "evidence_rejected": 0}
        if not body.strip():
            report["skipped"] = "empty_text"
            return report
        if len(body) > MAX_TEXT_CHARS:
            report["truncated"] = True
        events, err, meta = await self.judge(body, r, known=known, pc_name=pc_name)
        report["latency_ms"] = meta.get("latency_ms", 0)
        report["attempts"] = meta.get("attempts", 0)
        if err:
            report["error"] = err
            return report
        because_info = filter_because_evidence(events, body[:MAX_TEXT_CHARS])
        report["because_dropped"] = because_info["because_dropped"]
        report["evidence_rejected"] = because_info["evidence_rejected"]
        report["events"] = events
        return report

    async def scan_and_store(self, state, text: str, round_no: int = 0) -> dict:
        """一轮完整提取：判定 → who 归一 → 程序存卡（只存不判）→ 返回报告。

        空正文/坏 JSON → 不写状态；0 条事件（LLM 明确说本轮无事件）→ 不写卡
        （没有可注入内容，不制造空卡噪声）。
        who 归一（你/玩家/我→PC 名、已知名/别名→规范名、纯代词标 unresolved）
        只在本入口做——它是唯一落库路径，保证存进状态的 who 已是规范名。
        """
        pc_name = _pc_name(state)
        known = _known_actors(state)
        report = await self.scan(text, round_no, known=known, pc_name=pc_name)
        if report.get("error") or report.get("skipped"):
            return report
        events = report.get("events") or []
        if not events:
            return report
        normalize_events(state, events, pc_name=pc_name, known=known)
        try:
            save_card(state, round_no, events)
            report["stored"] = True
        except Exception as e:      # noqa: BLE001 - 落卡失败只记报告，不阻断本轮
            report["store_error"] = f"{type(e).__name__}: {e}"
        return report


# 模块级单例（装配期 bind_llm；钩子复用，避免每轮重建）
_SCANNER = EventChainScanner()


def scanner() -> EventChainScanner:
    """模块级提取器单例（llm 取值：作用域 → bind_llm 全局）。"""
    return _SCANNER


# ============================================================
# 接线一：pre_persist 阶段钩子（S1 之后、commit 之前；失败不阻断）
# ============================================================
async def event_chain_hook(ctx):
    """阶段钩子：每轮叙事定稿后提取一次事件卡（开关 EVENT_CHAIN_ENABLED）。

    触发门：开关开 ∧ 非 OOC 轮 ∧ 正文非空且非 // 回应 ∧ 轮次 > 0。关态一次
    判断直接返回——零 LLM 调用、零状态写入、零 trace（开关法：关掉即逐字
    回到加本钩子之前）。钩子内部整体 try/except：任何异常只 trace 一条 warn，
    不向上抛（第二层「失败不阻断」；第一层是 scan_and_store 自带的不抛）。
    """
    if not bool(getattr(config, "EVENT_CHAIN_ENABLED", False)):
        return
    if getattr(ctx, "is_ooc", False):
        return
    text = str(getattr(ctx, "round_text", "") or "")
    if not text.strip() or text.strip().startswith("//"):
        return
    round_no = int(getattr(ctx, "round_no", 0) or 0)
    if round_no <= 0:
        return
    try:
        rep = await scanner().scan_and_store(ctx.state, text, round_no)
    except Exception as e:      # noqa: BLE001 - 回检旁路绝不阻断本轮
        try:
            ctx.bus.trace(MODULE_NAME, "warn",
                          f"提取异常（{type(e).__name__}: {e}），本轮跳过")
        except Exception:       # noqa: BLE001 - trace 不可用也不抛
            pass
        return
    try:
        if rep.get("error"):
            ctx.bus.trace(MODULE_NAME, "warn",
                          f"提取失败（{rep['error']}）round={round_no}，本轮跳过")
            return
        if rep.get("skipped"):
            return
        ctx.bus.trace(MODULE_NAME, "scan",
                      f"round={round_no} 事件 {len(rep.get('events') or [])} 条"
                      f"（stored={bool(rep.get('stored'))}，"
                      f"{rep.get('latency_ms', 0)}ms）")
    except Exception:      # noqa: BLE001 - trace 面失败同样不阻断
        pass


# ============================================================
# 接线二：EventChain 模块（开关开时由 coc/assembly 注册；on_player_input 注入）
# ============================================================
class EventChain(BaseModule):
    """事件链注入模块。

    只在 `config.EVENT_CHAIN_ENABLED=1` 时被 `coc/assembly.build_coc_engine`
    注册到模块总线；每轮 `on_player_input` 把历史窗口外的旧事件卡注入 state 层
    （最多 5 条，priority=3）。窗口内回合不重复注入——近期上下文由既有
    history/关键词记忆承担，本模块只补「旧回合的前后逻辑」。

    渲染两种（只换渲染、取数同源）：
    `EVENT_CHAIN_NARRATIVE=0`（缺省）→ 每卡一行事件行（原行为，逐字不变）；
    `=1` → 一段 2–5 句因果叙事（`build_injection_text`）。
    """

    name = MODULE_NAME
    description = "事件链压缩：回检提取事件卡 + 每轮注入历史窗口外旧事件"
    reads = {STATE_TYPE}
    writes = {STATE_TYPE}
    execution_order = 80
    priority = 3
    default_enabled = True               # 注册与否由开关决定（assembly 侧）

    def on_register(self, ctx: ModuleContext) -> None:
        # 状态类型进程级注册（开关开时装配；钩子侧 _ensure_type 幂等兜底）
        _ensure_type(ctx.state)

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        if not bool(getattr(config, "EVENT_CHAIN_ENABLED", False)):
            return                        # 关态零调用（即便模块被手工注册）
        if bool(getattr(config, "EVENT_CHAIN_NARRATIVE", False)):
            block = build_injection_text(ctx.state, ctx.round_no)
            if not block:
                return
            ctx.ai.inject_context("state", block, priority=INJECT_PRIORITY)
            try:
                ctx.bus.trace(MODULE_NAME, "inject",
                              f"round={ctx.round_no} 注入窗口外旧事件叙事"
                              f"（{block.count('。')} 句 / {len(block)} 字；"
                              f"窗口>{WINDOW}，上限 {MAX_INJECT}，渲染=叙事）")
            except Exception:      # noqa: BLE001 - trace 面失败不影响注入
                pass
            return
        lines = build_injection_lines(ctx.state, ctx.round_no)
        if not lines:
            return
        ctx.ai.inject_context("state", "\n".join(lines), priority=INJECT_PRIORITY)
        try:
            ctx.bus.trace(MODULE_NAME, "inject",
                          f"round={ctx.round_no} 注入窗口外旧事件 {len(lines)} 条"
                          f"（窗口>{WINDOW}，上限 {MAX_INJECT}，渲染=事件行）")
        except Exception:      # noqa: BLE001 - trace 面失败不影响注入
            pass
