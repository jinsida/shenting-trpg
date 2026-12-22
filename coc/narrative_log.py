# -*- coding: utf-8 -*-
"""叙事日志 v0
=====================================================

定位
----
只追加地保存**每轮助手正文**，供回忆契约做「旧事原文」检索；不写条目、不判真假、
不参与生成。

存储
----
`state.typed_data.narrative_log`（扩展类型，首次写入/注册时登记）：
· key = 轮次号（字符串）→ `{round, body, entities, chars}`；
· key = "rounds" → 已写轮次的升序索引（list[int]）。
body 为助手正文去掉首尾空白、把换行压成单空格后截断 800 字；entities 为本轮正文
里出现的**已登记实体规范名**（程序只做字面扫描，不做指代/语义判断）。
append-only：同一轮已写过 → 保留首条、不覆盖（on_round_end 同轮重入不产生第二份）。

接缝
----
· 模块由 `coc/default_services.build_narrative_log()` 构建，`coc/assembly.
  build_coc_engine` 在 `NARRATIVE_LOG_ENABLED=1` 时注册进模块总线，走既有
  `on_round_end` 派发（`engine/game_loop.py` 一字未改）；OOC 轮由引擎既有规则
  整轮跳过模块钩子。
· 只写 `narrative_log` 一个扩展类型；不读其它状态（实体名扫描只读实体表）。

宪法依据
--------------------------------------------------
· 分工原则：存哪段正文、正文里出现哪些**已登记名字**，都是客观记录；不做
  摘要、不判相关性、不生成叙事。
· 盲 AI 原则：日志只落状态库，不注入、不给 AI 看「系统在记什么」；注入面
  由回忆契约按问题只读取片段。
· 有序度：空文本不写；正文/实体名都有上限；坏档/空档读回空，不抛异常、
  不阻断本轮。
· 剃刀原理：只加「on_round_end 追加一轮」一条链，不改事件链/实体扫描/生成
  提示词，不新增工具、不调 LLM。
· 开关法：`config.NARRATIVE_LOG_ENABLED` 缺省 0。关态模块不装配 = 零写入、
  零 trace、模块数不变。
"""
from __future__ import annotations

import re

import config  # noqa: E402  （开关 NARRATIVE_LOG_ENABLED 运行时读——测试可 patch）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402  （模块基类）

MODULE_NAME = "narrative_log"
STATE_TYPE = "narrative_log"
INDEX_KEY = "rounds"
BODY_LIMIT = 800               # assistant 正文截断 800 字
MAX_ENTITIES = 40              # 单轮实体名上限（防一段话把全表名字都扫进来）
MIN_ENTITY_NAME_CHARS = 2      # 单字名（「门」「信」）太泛，不作本轮实体名

_SPACE_RE = re.compile(r"\s+", re.UNICODE)


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _ensure_type(state) -> None:
    """注册叙事日志类型（幂等；扩展类型，不进冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="叙事日志：每轮助手正文（key=round；只追加，供旧事原文检索）")


def collect_entity_names(state, text) -> list[str]:
    """正文里出现的已登记实体规范名（字面命中，按首次出现顺序）。

    只读实体表（`list_entities`）的 `core.name`；单字名跳过；最多 MAX_ENTITIES。
    不做别名/指代/语义判断——名字本身就是写入时已落库的客观字段。
    """
    body = str(text or "")
    if not body:
        return []
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    found: list[tuple[int, str]] = []
    seen: set[str] = set()
    for ent in entities or []:
        core = _as_dict(_as_dict(_as_dict(ent).get("data")).get("core"))
        name = _text(core.get("name"))
        if not name or len(name) < MIN_ENTITY_NAME_CHARS or name in seen:
            continue
        pos = body.find(name)
        if pos < 0:
            continue
        seen.add(name)
        found.append((pos, name))
    found.sort(key=lambda x: x[0])
    return [name for _, name in found[:MAX_ENTITIES]]


def _normalize_body(text) -> str:
    """正文落库形态：去首尾空白、换行压成单空格、截断 BODY_LIMIT。"""
    body = _SPACE_RE.sub(" ", str(text or "")).strip()
    return body[:BODY_LIMIT]


def append_round(state, round_no: int, text, entity_names=None) -> dict | None:
    """追加一轮叙事（只存；同轮已存在 → 返回首条，不覆盖）。

    · 空正文 / 坏轮次 → None，不写；
    · entity_names=None 时按正文扫已登记实体名；显式传列表则原样使用（去重保序）；
    · 维护 "rounds" 索引（升序、去重）。
    """
    try:
        r = int(round_no or 0)
    except (TypeError, ValueError):
        return None
    body = _normalize_body(text)
    if r <= 0 or not body:
        return None
    _ensure_type(state)
    existing = state.get_data(STATE_TYPE, str(r), None)
    if isinstance(existing, dict) and _text(existing.get("body")):
        return existing                       # append-only：首条为准
    if entity_names is None:
        names = collect_entity_names(state, body)
    else:
        names = []
        for n in entity_names or []:
            n = _text(n)
            if n and n not in names:
                names.append(n)
        names = names[:MAX_ENTITIES]
    record = {"round": r, "body": body, "entities": names, "chars": len(body)}
    state.set_data(STATE_TYPE, str(r), record, source=MODULE_NAME)
    rounds = list_rounds(state)
    if r not in rounds:
        rounds.append(r)
        state.set_data(STATE_TYPE, INDEX_KEY, sorted(rounds), source=MODULE_NAME)
    return record


def get_record(state, round_no: int) -> dict | None:
    """读一轮日志；坏档/无记录 → None（不抛）。"""
    try:
        raw = state.get_data(STATE_TYPE, str(int(round_no or 0)), None)
    except (TypeError, ValueError):
        return None
    if isinstance(raw, dict) and _text(raw.get("body")):
        return raw
    return None


def list_rounds(state) -> list[int]:
    """读有日志的轮次（升序、去重、只收正整数）；坏档/空 → []（不抛）。"""
    try:
        raw = state.get_data(STATE_TYPE, INDEX_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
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


def list_records(state) -> list[dict]:
    """读全部日志记录（轮次升序）；坏档跳过（不抛）。"""
    out: list[dict] = []
    for r in list_rounds(state):
        rec = get_record(state, r)
        if rec:
            out.append(rec)
    return out


class NarrativeLog(BaseModule):
    """叙事日志模块。

    只在 `config.NARRATIVE_LOG_ENABLED=1` 时注册；`on_round_end` 把本轮助手正文
    （截断 800 字）与正文里的已登记实体名追加进 `narrative_log`。只写不注入。
    """

    name = MODULE_NAME
    description = "叙事日志：每轮 on_round_end 追加助手正文与实体名（只读检索，不写条目）"
    reads: set = set()
    writes = {STATE_TYPE}
    execution_order = 79          # 轮末最后写：正文已定稿（contact_log 78 之后）
    priority = 5
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        _ensure_type(ctx.state)

    def on_round_end(self, ctx: ModuleContext, ai_text: str,
                     tool_calls: list[dict]) -> None:
        if not bool(getattr(config, "NARRATIVE_LOG_ENABLED", False)):
            return                      # 关态零写入（即便模块被手工注册）
        round_no = ctx.round_no
        try:
            round_no = int(ctx.state.get_round() or round_no or 0)
        except Exception:      # noqa: BLE001 - 状态库轮次优先，坏档回退 ctx
            pass
        rec = append_round(ctx.state, round_no, ai_text)
        if not rec:
            return
        try:
            ctx.bus.trace(MODULE_NAME, "append",
                          f"round={rec['round']} 正文 {rec['chars']} 字，"
                          f"实体 {len(rec['entities'])} 个")
        except Exception:      # noqa: BLE001 - trace 面失败不影响写入
            pass
