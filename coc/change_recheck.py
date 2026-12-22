# -*- coding: utf-8 -*-
"""变更声明接回检
================================================================

定位
----
`coc/fact_change.py` 的「通用变更声明」只有**工具通道**：KP 得主动调
`gen__declare_change` 申报变更；工具不在 KP 提示的分级清单里，KP 可能零主动调用。
本模块补**回检通道**：每轮草稿定稿后（`pre_persist`，order=1.45），调一次独立的
checker AI 读草稿 + 现有记录，输出「原文引用 + cause + old/new」的变更声明；
程序逐条走 `fact_change.apply_change` 校验并执行（关旧开新 + fact_change 台账）。
KP 不需要知道有这件事。**先于记忆回检**：本钩子排在回检 AI 1.5 之前，
先产 `ctx.change_proposals`，记忆回检 1.5 读它放行已确认的变更。

输入
------------------
· 本轮 draft（`ctx.round_text`，回检 AI 1.5 改写前的定稿）；
· 当前 active 条目（subject/kind/content；属性类 kind，排除登记层名称条目）；
· 当前故事时间（time_flow 的 `clock.now`，只读）。

checker 输出：

    {"changes":[
      {"subject":"...","predicate":"identity|relation|possession|location|status",
       "old_value":"...","new_value":"...",
       "evidence_quote":"...","cause":"...","time":"第N天 时段"}
    ]}

无变化 → `{"changes":[]}`。程序逐条 `fact_change.apply_change`：
quote 必须在 draft；cause 非空；old 必须在 active 条目里；time 缺省用当前故事
时间；其余校验（subject 已登记 / 时间不倒退）沿用 fact_change 五道客观校验。
**任一条失败只 trace，不阻断本轮、不改叙事**。

防重复
--------------------
应用成功的变更在 `ctx.change_applied` 记 `(entity_id, old_value, new_value)`；
`fact_writeback` 2.2 对同一主体同 new_value 不再重复写 assertion（见
coc/fact_writeback.py 的 applied_changes 入口）。本模块只追加这条协调信息，
不读 fact_writeback 任何状态。

事实单写入口
---------------------------------------------------
`config.FACT_COMMIT_ENABLED=1` 时本模块**只产 `ctx.change_proposals`，不写**
（每条带 `type=change`）；由 `fact_writeback` 2.2 末尾调用
`fact_commit.commit()` 统一校验/关旧开新/合并。关态（缺省 0）仍走上面的旧路径：
逐条 `fact_change.apply_change` + `ctx.change_applied`——行为逐项不变。
`ctx.change_proposals` 是 HookContext 的通用槽位（核心只提供槽位，不解释内容）。

宪法依据
--------------------------------------------------
· 分工原则：AI 判「这句话是不是一次变更、old/new/cause/时间是什么、引哪句
  原文」；程序判「主体在不在登记表 / old 在不在 active 条目 / 引文在不在草稿 /
  cause 空不空 / 时间顺不顺」。程序不生成叙事、不改写 content、不判断 cause
  是否合理、不判断这次变化该不该发生（与 fact_change 同口径）。
· AI 判断权保留：checker 没给出变化（changes 空）→ 零写入；单条校验不过 →
  不写、不推测旧值、不自动改成「最接近的那条」；程序不替 AI 决定变没变。
· 盲 AI 原则：checker prompt 只讲职责（读叙事、对照现有记录、找出说清原因且
  与记录不一致的地方）/ 能力（字段与判定口径）/ 输出规范；不提系统/程序/工具/
  回检等机制词；输出只含叙事字段（不接收 entity_id/entry_id 等内部字段）。
· 有序度：LLM 超时 / JSON 坏 / 单条拒绝 / 写入异常 → 只 trace，不抛异常、不
  阻断本轮；最多重发 1 次（JSON 坏），不重试循环。
· 剃刀原理：只建「读草稿 → checker 出 changes → 逐条 apply_change」一条链；
  不改 KP 提示、不改事件链/槽位/实体卡、不新增工具、不新增状态类型（台账复用
  fact_change 的 `fact_change` 扩展类型）。
· 开关法：`config.CHANGE_RECHECK_ENABLED` 缺省 0。关态 = 工厂不注册
  pre_persist 钩子：零 LLM 调用、零状态写入、零 trace——与不启用本功能时逐项
  相同（可禁用验证）。

接线（engine/ 零 coc import）
---------------------------------
经 `coc/default_services.build_change_recheck()` 返回本文件的
`change_recheck_hook`，`coc/assembly.build_coc_engine()` 在开关开时把它注册为
`pre_persist` 阶段钩子（order=1.45：回检 AI 1.5 之前——先取变更
提案，记忆回检读 `ctx.change_proposals` 放行已确认变更；实体扫描 2.0 之前——
本轮写入的变更条目随本轮存档一起持久化）。
`ctx.change_applied` 是 HookContext 的通用槽位（核心只提供槽位，不解释内容）。
"""
from __future__ import annotations

import asyncio
import json

import config  # noqa: E402  （开关 CHANGE_RECHECK_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （条目/时钟只读面）
from coc import fact_change as _fact_change  # noqa: E402  （校验/关旧开新/台账唯一执行面）
from coc import fact_commit as _fact_commit  # noqa: E402  （开态唯一写入口；关态旧路径直写）
from coc import fact_writeback as _fact_writeback  # noqa: E402  （登记层名称条目判据单源）
from coc.entity_scan import known_entities as _known_entities  # noqa: E402  （已登记名单单源）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "change_recheck"

# ---- 谓词枚举（checker 输出口径；程序不据此校验——predicate 只作
# 同内容多条目时的机械收窄，见 fact_change.validate_change）----
PREDICATES = ("identity", "relation", "possession", "location", "status")
# 可比对/可变更的条目类型（与 fact_change 同一语义划分：event/alias 不是属性值）
ENTRY_KINDS = tuple(_fact_change.CHANGEABLE_KINDS)

# ---- checker 调用参数（判一次；JSON 坏重发 1 次）----
CHECK_TEMPERATURE = 0.0
CHECK_MAX_TOKENS = 900
CHECK_ATTEMPTS = 2
CHECK_TIMEOUT = 20.0
MAX_DRAFT_CHARS = 6000          # 送判草稿上限（只截断，不改写；与回检/写回同口径）
MAX_CHANGES = 5                 # 每轮最多执行几条变更（prompt 要 3 条，程序兜 5）
MAX_FIELD_CHARS = 200           # 与 fact_change.MAX_CONTENT_CHARS / MAX_CAUSE_CHARS 同口径

# ---- 现有记录面上限（只读；防 prompt 膨胀）----
MAX_SUBJECTS = 12
MAX_ENTRIES_PER_SUBJECT = 6
MAX_ENTRIES = 40

# ---- checker 输出白名单（输出只含叙事字段：内部字段一律不接）----
CHANGE_FIELDS = ("subject", "predicate", "old_value", "new_value",
                 "evidence_quote", "cause", "time")

CHECK_RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏、不要多余文字。"

# ============================================================
# checker 提示词（内部判官：只读叙事、只出声明，不写叙事）
# ============================================================
# 盲 AI 纪律：不提「系统/程序/工具/回检」；只讲职责/口径/输出规范。
CHECK_SYSTEM = (
    "你是这个故事的记录员。你不写故事，只做一件事：读【本轮叙事】，对照"
    "【现有记录】，找出「记录已经和叙事对不上、而且叙事说清了是怎么变的」"
    "的地方，把这次变化记下来。\n"
    "\n"
    "只记「已经说定的变化」：\n"
    "- 身份或职业换了；关系变了（结仇、和好、断绝、认亲、散伙）；\n"
    "- 位置搬了；持有的东西易手、丢了、当了、送人了；\n"
    "- 状态变了（伤、病、通缉、失势、得势等）。\n"
    "- 叙事必须给出了变化的原因或经过（一句话能说清）；\n"
    "- old_value 必须照抄【现有记录】里那一条原话（一字不差）；\n"
    "- evidence_quote 必须逐字摘自【本轮叙事】（不改写、不拼接）。\n"
    "\n"
    "不记：\n"
    "- 猜测、否定、假设、传闻（好像 / 也许 / 如果 / 听说）；\n"
    "- 只是补充了新细节、没有推翻旧记录；\n"
    "- 没有说清原因的变化；\n"
    "- 记录里没有、无法对照的新事实；\n"
    "- 同一条记录没有变化的复述。\n"
    "\n"
    "每条变化给七个字段：\n"
    "- subject：这条记录说的是谁 / 什么（照抄【现有记录】里的名字或称呼）；\n"
    "- predicate：identity / relation / possession / location / status 里选一个；\n"
    "- old_value：变化前那条记录的原话（照抄，一字不差）；\n"
    "- new_value：变化后的事实，一句短句；\n"
    "- evidence_quote：支持这次变化的那句原话（逐字摘自【本轮叙事】）；\n"
    "- cause：变化的原因 / 经过，一句话；说不清就留空；\n"
    "- time：变化发生的时间，写成「第N天 时段」；叙事没写清就留空。\n"
    "\n"
    "最多 3 条，宁少不错；没有变化就不写。\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"changes":[{"subject":"...","predicate":"...","old_value":"...",'
    '"new_value":"...","evidence_quote":"...","cause":"...","time":"..."}]}'
)



# ============================================================
# 小工具
# ============================================================
def _text(value, limit: int = MAX_FIELD_CHARS) -> str:
    return str(value if value is not None else "").strip()[:limit]


def enabled() -> bool:
    """开关：CHANGE_RECHECK_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "CHANGE_RECHECK_ENABLED", False))


def format_time(t) -> str:
    """``{day, slot}`` → 「第N天 时段」；缺 day → ""（不臆造）。"""
    if not isinstance(t, dict):
        return ""
    try:
        day = int(t.get("day") or 0)
    except (TypeError, ValueError):
        day = 0
    if day < 1:
        return ""
    slot = str(t.get("slot") or "").strip()
    return f"第{day}天 {slot}".rstrip()


def current_story_time(state) -> dict:
    """当前故事时间（time_flow 的 clock.now，只读）→ ``{day, slot}``；坏档 → {}。"""
    try:
        return _entity_model.story_time_from_state(state)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到时钟按「无时间」
        return {}


# ============================================================
# 现有记录面（只读）：可比对的 active 条目
# ============================================================
def collect_entries(state) -> list[dict]:
    """当前可对照的 active 条目 → `[{entity_id, entity, kind, content, round}]`。

    只读 `entity_scan.known_entities` + `entity_model.list_entries(active_only)`：
      · kind 限于属性类（identity/relation/possession/location，与 fact_change 同源）；
      · 排除登记层名称条目（entity_scan 写的 content=名字、quote 空记录——它不是
        事实值，拿它当旧值只会让 checker 把「改名」误报成变更）；
      · 每主体最近 MAX_ENTRIES_PER_SUBJECT 条、总量 MAX_ENTRIES、主体 MAX_SUBJECTS。
    空/坏档 → []（不抛）。
    """
    try:
        known = _known_entities(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    for ent in known or []:
        eid = _text((ent or {}).get("id"), 80)
        name = _text((ent or {}).get("name"), 80)
        if not eid or not name:
            continue
        try:
            rows = _entity_model.list_entries(state, eid, active_only=True)
        except Exception:      # noqa: BLE001 - 只读防呆
            rows = []
        picked: list[dict] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            kind = _text(row.get("kind"), 40)
            content = _text(row.get("content"))
            if kind not in ENTRY_KINDS or not content:
                continue
            if _fact_writeback.is_name_record(row):
                continue
            picked.append({
                "entity_id": eid,
                "entity": name,
                "kind": kind,
                "content": content,
                "round": int(row.get("round") or 0),
            })
        out.extend(picked[-MAX_ENTRIES_PER_SUBJECT:])
        if len(out) >= MAX_ENTRIES:
            break
    return out[:MAX_ENTRIES]


def _render_entries(entries: list[dict]) -> str:
    """现有记录渲染（按主体分组；只给名字 / 类别 / 原话 / 轮次，不给内部 id）。"""
    if not entries:
        return "（无）"
    order: list[str] = []
    grouped: dict[str, list[dict]] = {}
    for e in entries:
        name = _text(e.get("entity"), 80)
        if name not in grouped:
            grouped[name] = []
            order.append(name)
        grouped[name].append(e)
    lines: list[str] = []
    for name in order:
        lines.append(f"- {name}")
        for e in grouped[name]:
            # 轮次放前缀、原话放行尾：避免 checker 把「（R1）」当成 old_value
            # 的一部分照抄（如 old_value="和小林是旧识（R1）" → 必拒）。
            r = f"[R{e['round']}] " if e.get("round") else ""
            lines.append(f"  - {r}{e['kind']}：{e['content']}")
    return "\n".join(lines)


# ============================================================
# 提示词组装（纯函数，测试直调）
# ============================================================
def build_check_messages(draft, entries, now=None) -> list[dict]:
    """本轮草稿 + 现有记录 + 当前故事时间 → checker messages（system + user）。

    只送判，不做改写/截断以外的加工（草稿超 MAX_DRAFT_CHARS 截断）。
    """
    t = format_time(now or {})
    user = "\n".join([
        "【本轮叙事】",
        _text(draft, MAX_DRAFT_CHARS) or "（空）",
        "",
        "【现有记录】",
        _render_entries(entries or []),
        "",
        "【当前故事时间】",
        t or "（不详）",
        "",
        "请按协议只输出 JSON。",
    ])
    return [{"role": "system", "content": CHECK_SYSTEM},
            {"role": "user", "content": user}]


# ============================================================
# JSON 解析（纯函数）
# ============================================================
def parse_changes(raw) -> tuple[list[dict], str]:
    """checker 自由文本 → (changes, error)。

    · 用 `engine.json_extract.extract_json_object` 抠第一个平衡 JSON；
    · 只收 `changes` 列表里的对象；每项只取 CHANGE_FIELDS（内部字段一律不接）；
    · `time` 保留 dict 形态（fact_change.parse_time 两种都吃），其余字符串化；
    · 最多 MAX_CHANGES 条；永远不抛出。
    错误码：no_json / json_decode:* / not_object / changes_not_list。
    """
    obj = _extract_json(str(raw or ""))
    if not obj:
        return [], "no_json"
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        return [], f"json_decode:{type(e).__name__}"
    if not isinstance(data, dict):
        return [], "not_object"
    raw_changes = data.get("changes")
    if not isinstance(raw_changes, (list, tuple)):
        return [], "changes_not_list"
    out: list[dict] = []
    for item in raw_changes:
        if not isinstance(item, dict):
            continue
        row = {}
        for key in CHANGE_FIELDS:
            if key == "time":
                val = item.get("time")
                row["time"] = dict(val) if isinstance(val, dict) else _text(val)
            else:
                row[key] = _text(item.get(key))
        row["predicate"] = _text(row.get("predicate"), 40).lower()
        if not any(_text(row.get(k)) for k in
                   ("subject", "old_value", "new_value", "evidence_quote", "cause")):
            continue                     # 全空行不产生拒绝噪声
        out.append(row)
        if len(out) >= MAX_CHANGES:
            break
    return out, ""


# ============================================================
# 执行：逐条 fact_change.apply_change（拒绝不写）
# ============================================================
def apply_changes(state, changes, *, round_no, draft, now=None) -> dict:
    """逐条校验 + 关旧开新 + 记台账 → `{applied, rejected}`。

    applied 行：`{entity_id, old_value, new_value, change}`（change 为台账行）；
    rejected 行：`{reason, error, subject, row}`。
    time 缺省（空串/None）→ 用当前故事时间；给了但解析不了 →
    fact_change 拒绝（time_invalid），不替 AI 猜。单条失败只进 rejected，不影响
    后续条目，也不抛出。
    """
    applied: list[dict] = []
    rejected: list[dict] = []
    now_d = dict(now or {}) if isinstance(now, dict) else {}
    for row in changes or []:
        if not isinstance(row, dict):
            continue
        t = row.get("time")
        if not t:
            t = dict(now_d)
        try:
            res = _fact_change.apply_change(
                state,
                subject=row.get("subject"),
                predicate=row.get("predicate"),
                old_value=row.get("old_value"),
                new_value=row.get("new_value"),
                evidence_quote=row.get("evidence_quote"),
                cause=row.get("cause"),
                time=t,
                round_text=draft,
                round_no=round_no)
        except Exception as e:      # noqa: BLE001 - 单条失败不阻断（拒绝不写）
            rejected.append({"reason": "apply_error",
                             "error": f"{type(e).__name__}: {e}",
                             "subject": _text(row.get("subject")), "row": row})
            continue
        if res.get("ok"):
            change = dict(res.get("change") or {})
            applied.append({
                "entity_id": _text(change.get("subject_id"), 80),
                "old_value": _text(change.get("old_value")),
                "new_value": _text(change.get("new_value")),
                "change": change,
            })
        else:
            rejected.append({"reason": _text(res.get("reason"), 60),
                             "error": _text(res.get("error"), 300),
                             "subject": _text(row.get("subject")),
                             "row": row})
    return {"applied": applied, "rejected": rejected}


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
    except Exception as e:      # noqa: BLE001 - 判读失败按「本轮不写」处理
        return "", f"llm_failure:{type(e).__name__}"
    return raw, ""


async def check_changes(llm, draft, entries, now=None, trace=None) -> tuple[list[dict], str, int]:
    """调一次 checker（JSON 坏最多重发 1 次）→ (changes, error, calls)。

    永不抛异常：超时/异常/空响应 → ([], error, calls)；error 非空时调用方不写。
    """
    msgs = build_check_messages(draft, entries, now)
    err = "no_attempt"
    calls = 0
    for attempt in range(CHECK_ATTEMPTS):
        calls += 1
        raw, lerr = await _stream_text(llm, msgs, temperature=CHECK_TEMPERATURE,
                                       max_tokens=CHECK_MAX_TOKENS,
                                       timeout=CHECK_TIMEOUT)
        if lerr:
            err = lerr             # 故障 ≠ 不合规（不重发，保留类型）
            if trace is not None:
                trace("llm_failure", f"round 变更声明 {lerr}")
            break
        if not raw.strip():
            err = "empty_response"
            break                      # 超时/异常/空响应不重发
        changes, err = parse_changes(raw)
        if not err:
            return changes, "", calls
        if trace is not None:
            trace("check_retry",
                  f"变更声明不可用（{err}），attempt={attempt + 1}")
        if attempt + 1 < CHECK_ATTEMPTS:
            msgs = [dict(m) for m in msgs]
            msgs[-1]["content"] = str(msgs[-1]["content"]) + CHECK_RETRY_NUDGE
    return [], err, calls


# ============================================================
# 接线：pre_persist 阶段钩子（order=1.45：回检 AI 1.5 之前——先产变更提案，
# 记忆回检 1.5 读 `ctx.change_proposals` 放行已确认变更；实体扫描 2.0 之前）
# ============================================================
async def change_recheck_hook(ctx):
    """阶段钩子：草稿定稿后读草稿出变更声明并逐条执行（开关 CHANGE_RECHECK_ENABLED）。

    触发门：开关开 ∧ 非 OOC/非开场轮 ∧ 正文非空且非 // 场外回应 ∧ 有可对照的
    active 条目。关态一次判断直接返回——零 LLM 调用、零状态写入、零 trace。
    任何失败只 trace，不向上抛、不改叙事。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False) or getattr(ctx, "is_start", False):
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

    def trace(event, detail=""):
        try:
            ctx.bus.trace(MODULE_NAME, event, detail)
        except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
            pass

    try:
        entries = collect_entries(state)
    except Exception as e:      # noqa: BLE001 - 记录面读失败按「无可对照记录」不写
        trace("warn", f"round={round_no} 现有记录读取失败"
                      f"（{type(e).__name__}: {e}），本轮跳过")
        return
    if not entries:
        return                  # 没有可对照的现有记录 → 不可能有「旧值 → 新值」

    llm = getattr(ctx, "llm", None)
    if llm is None:
        trace("skip_no_llm", f"round={round_no} 无 llm 实例")
        return
    # 独立 fork：判读不覆盖主生成实例的 assistant_text/tool_calls
    # （LLMClient.fork；测试替身无 fork 时直用原实例）
    call_llm = llm.fork() if hasattr(llm, "fork") else llm

    calls = 0
    try:
        now = current_story_time(state)
        changes, err, calls = await check_changes(call_llm, draft, entries, now,
                                                  trace=trace)
        trace("check", json.dumps({
            "round": round_no,
            "changes_n": len(changes),
            "error": err,
            "draft_len": len(draft),
            "now": now,
        }, ensure_ascii=False))
        if err:
            trace("warn", f"round={round_no} 变更声明不可用（{err}），本轮不写")
            return

        # 开态只产提案，不写任何条目；
        # 由 fact_writeback 2.2 末尾的 fact_commit.commit() 统一合并/写入。
        # 关态保持旧路径：逐条 fact_change.apply_change（下方，逐字不变）。
        if _fact_commit.enabled():
            proposals = [dict(row, type="change") for row in changes]
            ctx.change_proposals = proposals
            trace("proposals", json.dumps({
                "round": round_no,
                "changes_n": len(proposals),
            }, ensure_ascii=False))
            return

        result = apply_changes(state, changes, round_no=round_no,
                               draft=draft, now=now)
        cur = getattr(ctx, "change_applied", None)
        applied = list(cur) if isinstance(cur, (list, tuple)) else []
        for item in result["applied"]:
            key = (item["entity_id"], item["old_value"], item["new_value"])
            applied.append(key)
            c = item.get("change") or {}
            trace("change",
                  f"round={round_no} {c.get('subject')} · {c.get('kind')}："
                  f"{c.get('old_value')} → {c.get('new_value')}")
        for rej in result["rejected"]:
            trace("reject",
                  f"round={round_no} reason={rej.get('reason')} "
                  f"subject={rej.get('subject')} "
                  f"old={_text((rej.get('row') or {}).get('old_value'), 60)} "
                  f"new={_text((rej.get('row') or {}).get('new_value'), 60)}")
        ctx.change_applied = applied
    except Exception as e:      # noqa: BLE001 - 变更声明旁路绝不阻断本轮
        trace("warn", f"round={round_no} 变更声明异常"
                      f"（{type(e).__name__}: {e}），本轮跳过")
    finally:
        # 观测口径：本轮 checker 调用数并入引擎计数（与回检/写回同口径）
        try:
            ctx.llm_calls = int(getattr(ctx, "llm_calls", 0) or 0) + int(calls)
        except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
            pass
