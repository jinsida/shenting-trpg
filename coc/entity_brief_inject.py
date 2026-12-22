# -*- coding: utf-8 -*-
"""EntityBrief 叙事角色卡注入
================================================================

定位
----
把 ``state.typed_data.entity_brief`` **最近一轮**已经算好的 briefs（程序拼装或
LLM 增量维护，两者同形）翻成**给 KP 看的叙事角色卡**，每轮在 ``state`` 层注入
最多 3 张：

    【实体卡（叙事用）】
    老周：码头上的老渔夫，说话慢。现在在码头灯下。关系：认识玛莎。

本模块**只读不写**：`writes` 为空集，除 ``ctx.ai.inject_context`` 外不碰任何
状态；不改 brief 生成、不改提示词、不改事实清单、不碰事件链/条目/坐标/正文。

数据口径
--------
· 源：``state.typed_data.entity_brief.last``（最近一轮报告）；坏档/缺失时回退
  ``rounds[-1]``（同口径兜底，只读）。
· **投影时序**：
  · 报告级：``report.round == current_round - FRESH_LAG``（FRESH_LAG=1）
    才是新鲜报告；旧报告/未来报告/缺轮报告 → **整轮不注入**，trace
    ``stale_projection``；
  · brief 级：只拒绝 ``built_round`` **缺失**（缺键/坏值/≤0）或
    **晚于本轮**（``> current_round``）的 brief；旧 ``built_round``
    （缓存命中保留的旧概述）**允许**复用——新鲜度以报告轮次为准。
· 只取 ``type in (pc, npc)``；按报告内顺序取前 ``MAX_CARDS``（=3）张。
· 每张卡只用四个叙事字段：``name`` / ``summary`` / ``current`` / ``relations``；
  ``entity_id`` / ``source_entries`` / ``quote`` 一律不读。
· 字段呈 JSON 形态、带 ``entry_id``/``quote`` 字段名、或名字为空 → 该字段丢弃；
  卡拼不出名字 → 整张不出。
· 无报告 / 无 pc、npc / 字段全被丢弃 → **不注入**（零注入、零 trace）；
  有报告但轮次不匹配 → 不注入 + trace ``stale_projection``。

宪法依据
--------
· 盲 AI 原则：KP 只见叙事文本（名字、性格、现在在哪、关系），看不到 entity_id、
  条目编号、quote 或程序字段；卡里没有「系统会怎样」的描述。
· 分工原则：程序管客观是否——取哪一轮、哪一轮算新鲜、取哪些类型、取几张、按
  什么拼，全是客观规则；AI 管叙事应该——卡里的话都是 brief 里已有的叙事文本，
  本模块不改写、不补写、不推断、不判断「哪句更重要」。
· AI 判断权保留：不预判哪张卡该用、不替 AI 编性格，只把已有 brief 摆出来。
· 有序度：坏档/空报告/字段缺失 → 少一张或零注入，不抛、不断轮；过期不注入；
  上限 3 张、单字段截断（只截断不改写），不做全覆盖防御。
· 剃刀原理：只加「读 last → 过期门 → 筛 pc/npc → 拼行 → 注入」一条链；不新增
  缓存、不新增工具、不新增 LLM 调用、不改任何既有模块行为；与 fact_sheet 并存、
  不替代。
· 开关法：``ENTITY_BRIEF_INJECT`` 缺省 0——关态工厂不装配本模块，
  ``on_player_input`` 首行再判一次：零读取、零注入、零 trace，与加本模块之前
  逐项相同。开态每轮最多 3 张，``priority=3``。

"""
from __future__ import annotations

import re

import config  # noqa: E402  （开关 ENTITY_BRIEF_INJECT 运行时读——测试可 patch）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402  （模块基类）

MODULE_NAME = "entity_brief_inject"
SOURCE_TYPE = "entity_brief"       # 只读源（brief 生成方的扩展类型；本模块不写）
SOURCE_KEY = "last"                # 最近一轮报告
SOURCE_ROUNDS_KEY = "rounds"       # 坏档兜底：报告历史（取最后一条）
HEADER = "【实体卡（叙事用）】"
INJECT_PRIORITY = 3                # state 层 priority=3
MAX_CARDS = 3                      # 最多 3 张
# 投影时序：报告级看 report.round（只收上一轮
# 报告）；brief 级只挡缺失/未来 built_round（旧 built_round 允许缓存复用）。
# 常量集中在此，不在多处硬编码（built_round / current_round 的口径只有这一处）。
FRESH_LAG = 1                      # 报告新鲜判据：report.round == current_round - 1
STALE_EVENT = "stale_projection"   # 报告轮次不匹配 / brief 被拒 → 本 trace 事件
CARD_TYPES = ("pc", "npc")         # 只取 pc/npc
MAX_NAME_CHARS = 40                # 单字段上限（只截断，不改写）
MAX_SUMMARY_CHARS = 100
MAX_CURRENT_CHARS = 60
MAX_RELATION_CHARS = 40
MAX_RELATIONS = 3                  # 卡里最多带几条关系（源 brief 最多 5 条）

_JSONISH_RE = re.compile(r"^\s*[\{\[]")
_WS_RE = re.compile(r"\s+")


# ============================================================
# 开关
# ============================================================
def enabled() -> bool:
    """开关：ENTITY_BRIEF_INJECT 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "ENTITY_BRIEF_INJECT", False))


# ============================================================
# 小工具：字段卫生（不读不打印 ID / quote / JSON）
# ============================================================
def _narrative(value, limit: int = MAX_SUMMARY_CHARS) -> str:
    """叙事字段 → 可进卡的文本；空串 / JSON 形态 / 带 entry_id・quote 字段名 → ""。"""
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    if _JSONISH_RE.match(text):
        return ""
    if "entry_id" in text or '"quote"' in text or "'quote'" in text:
        return ""
    return _WS_RE.sub(" ", text)[:limit]


def _relations(value) -> list[str]:
    """relations 列表 → 去重保序的叙事短句（最多 MAX_RELATIONS 条）。"""
    out: list[str] = []
    if not isinstance(value, (list, tuple)):
        return out
    for item in value:
        text = _narrative(item, MAX_RELATION_CHARS)
        if text and text not in out:
            out.append(text)
        if len(out) >= MAX_RELATIONS:
            break
    return out


# ============================================================
# 只读取数
# ============================================================
def _report(state) -> dict:
    """最近一轮 entity_brief 报告（只读；无记录/坏档 → {}）。"""
    try:
        raw = state.get_data(SOURCE_TYPE, SOURCE_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        raw = None
    if isinstance(raw, dict):
        return raw
    try:
        rounds = state.get_data(SOURCE_TYPE, SOURCE_ROUNDS_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    if isinstance(rounds, (list, tuple)) and rounds:
        last = rounds[-1]
        if isinstance(last, dict):
            return last
    return {}


def recent_briefs(state) -> list[dict]:
    """最近一轮报告里的 briefs（只读；坏档 → []）。"""
    briefs = _report(state).get("briefs")
    if not isinstance(briefs, (list, tuple)):
        return []
    return [dict(b) for b in briefs if isinstance(b, dict)]


def source_round(state) -> int:
    """最近一轮报告的轮次号（只读；读不到 → 0，只用于 trace）。"""
    try:
        return int(_report(state).get("round") or 0)
    except (TypeError, ValueError):
        return 0


# ============================================================
# 投影时序（报告级看轮次，brief 级只看缺失/未来）
# ============================================================
def built_round_of(brief) -> int:
    """brief 的 built_round（坏值/缺失 → 0；只用于判定与 trace）。"""
    if not isinstance(brief, dict):
        return 0
    try:
        return int(brief.get("built_round") or 0)
    except (TypeError, ValueError):
        return 0


def report_fresh(state, current_round: int) -> bool:
    """报告级新鲜度：``report.round == current_round - FRESH_LAG``。

    当前轮 <=0 / 无报告 / 报告轮次<=0（缺轮） / 旧报告 / 未来报告 → False
    （整轮不注入）。
    """
    try:
        current = int(current_round or 0)
    except (TypeError, ValueError):
        return False
    if current <= 0:
        return False
    report_round = source_round(state)
    return report_round > 0 and report_round == current - FRESH_LAG


def projectable_briefs(state) -> list[dict]:
    """最近一轮报告里 type ∈ (pc, npc) 的 briefs（两道门由调用方判定）。"""
    return [brief for brief in recent_briefs(state)
            if str(brief.get("type") or "").strip() in CARD_TYPES]


def brief_allowed(brief, current_round: int) -> bool:
    """brief 级门槛：只拒绝 ``built_round`` 缺失（缺键/坏值/≤0）或晚于本轮。

    旧 ``built_round`` **不拒绝**——缓存命中的旧概述允许复用。
    """
    try:
        current = int(current_round or 0)
    except (TypeError, ValueError):
        return False
    if current <= 0:
        return False
    if not isinstance(brief, dict) or "built_round" not in brief:
        return False
    raw = brief.get("built_round")
    if raw is None or isinstance(raw, bool):
        return False
    try:
        built = int(raw)
    except (TypeError, ValueError):
        return False
    if built <= 0:              # 坏值按「缺失」处理
        return False
    return built <= current     # 只挡未来；旧值放行


def usable_briefs(state, current_round: int) -> list[dict]:
    """过两道门的 pc/npc briefs（只读；报告不新鲜 → []）。"""
    if not report_fresh(state, current_round):
        return []
    return [brief for brief in projectable_briefs(state)
            if brief_allowed(brief, current_round)]


# ============================================================
# 卡片拼装
# ============================================================
def card_line(brief: dict) -> str:
    """一个 brief → 一行实体卡；拼不出名字 → ""。

    形如：``老周：码头上的老渔夫。 现在在码头灯下。关系：认识玛莎。``
    · 只用 name / summary / current / relations 四个叙事字段；
    · summary 与 current 之间一个空格，关系尾随「关系：A、B。」。
    """
    if not isinstance(brief, dict):
        return ""
    name = _narrative(brief.get("name"), MAX_NAME_CHARS)
    if not name:
        return ""
    summary = _narrative(brief.get("summary"), MAX_SUMMARY_CHARS)
    current = _narrative(brief.get("current"), MAX_CURRENT_CHARS)
    body = summary
    if current:
        body = f"{body} {current}".strip()
    line = f"{name}：{body}".rstrip()
    rels = _relations(brief.get("relations"))
    if rels:
        line = f"{line}关系：{'、'.join(rels)}。"
    return line


def build_cards(state, current_round: int = 0) -> list[str]:
    """最近一轮报告 → pc/npc 实体卡行（最多 MAX_CARDS 张；无 → []）。

    `current_round` = 本轮轮次。报告级：``report.round == current_round -
    FRESH_LAG`` 才投影；brief 级：``built_round`` 缺失或晚于本轮 → 该张不入选
    （旧 ``built_round`` 允许缓存复用）。
    """
    cards: list[str] = []
    for brief in usable_briefs(state, current_round):
        if str(brief.get("type") or "").strip() not in CARD_TYPES:
            continue
        line = card_line(brief)
        if not line:
            continue
        if line in cards:          # 同一张卡不重复（坏档/重复 brief 的兜底）
            continue
        cards.append(line)
        if len(cards) >= MAX_CARDS:
            break
    return cards


def injection_block(cards) -> str:
    """卡片行 → 注入块（标题 + 每行一张卡）；无卡 → ""。"""
    rows = [str(c).strip() for c in (cards or []) if str(c).strip()]
    if not rows:
        return ""
    return HEADER + "\n" + "\n".join(rows)


def build_injection_text(state, current_round: int = 0) -> str:
    """实体卡注入块（含标题；无卡/全过期 → ""——调用方零注入）。"""
    return injection_block(build_cards(state, current_round))


# ============================================================
# 模块（开关开时由 coc/assembly 注册；on_player_input 注入）
# ============================================================
class EntityBriefInject(BaseModule):
    """EntityBrief 叙事角色卡注入模块。

    只在 `config.ENTITY_BRIEF_INJECT=1` 时由 `coc/assembly.build_coc_engine`
    注册进模块总线；每轮 `on_player_input` 把 `entity_brief.last` 里 pc/npc 的
    briefs 转成最多 3 张叙事卡注入 state 层（priority=3）。只读、不写 state。

    投影时序：``report.round == ctx.round_no
    - 1`` 才注入；旧/未来/缺轮报告 → 0 注入并按 ``stale_projection`` trace；
    brief 级只拒绝 ``built_round`` 缺失或 ``> 本轮``（旧 ``built_round`` 允许
    缓存复用）。
    """

    name = MODULE_NAME
    description = ("EntityBrief 叙事角色卡：上一轮报告 briefs → ≤3 张实体卡注入 "
                   "state 层（报告轮次门 + built_round 缺失/未来门）")
    reads = {SOURCE_TYPE}
    writes: set = set()          # 不写 state
    execution_order = 82         # 事件链 80 / 叙事日志 79 之后（注入面互不覆盖）
    priority = 3
    default_enabled = True       # 注册与否由开关决定（assembly 侧）

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        if not enabled():
            return                    # 关态零读取/零注入/零 trace（即便手工注册）
        state = getattr(ctx, "state", None)
        if state is None:
            return
        try:
            current = int(getattr(ctx, "round_no", 0) or 0)
        except (TypeError, ValueError):
            current = 0
        if not _report(state):
            return                    # 无报告 → 零注入零 trace（无可投影项）
        report_round = source_round(state)
        candidates = projectable_briefs(state)
        # 报告级门：只投影「上一轮」报告；旧/未来/缺轮报告整轮不注入。
        if not report_fresh(state, current):
            _trace(ctx, STALE_EVENT,
                   f"round={current} 报告不新鲜（report.round={report_round}，"
                   f"期望={current - FRESH_LAG}）→ 0 注入；"
                   f"候选 briefs={len(candidates)}")
            return
        # brief 级门：只拒绝 built_round 缺失/晚于本轮；旧 built_round 允许复用。
        stale = [b for b in candidates if not brief_allowed(b, current)]
        if stale:
            _trace(ctx, STALE_EVENT,
                   f"round={current} 拒绝 {len(stale)} 张"
                   f"（built_round 缺失或>{current}；"
                   f"built_round={[built_round_of(b) for b in stale]}，"
                   f"源报告 round={report_round}）")
        cards = build_cards(state, current)
        if not cards:
            return                    # 无 pc・npc / 全被拒 / 字段全丢 → 不注入
        block = injection_block(cards)
        ctx.ai.inject_context("state", block, priority=INJECT_PRIORITY)
        try:
            ctx.bus.trace(MODULE_NAME, "inject",
                          f"round={current} 实体卡 "
                          f"{len(cards)} 张 / {len(block)} 字"
                          f"（源报告 round={report_round}，"
                          f"拒绝 {len(stale)} 张，"
                          f"上限 {MAX_CARDS}，priority={INJECT_PRIORITY}）")
        except Exception:      # noqa: BLE001 - trace 面失败不影响注入
            pass


def _trace(ctx, event: str, detail: str) -> None:
    """trace 面失败不影响注入（与模块总线同口径）。"""
    try:
        ctx.bus.trace(MODULE_NAME, event, detail)
    except Exception:      # noqa: BLE001 - 观测面失败不影响注入
        pass
