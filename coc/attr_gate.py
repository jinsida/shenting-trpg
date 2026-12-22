# -*- coding: utf-8 -*-
"""属性变动前置检定门禁

定位
----
程序级门禁：HP / SAN / 物品三类状态的**写入工具**在真正落状态之前，先查
「本轮检定登记表」；没有类型匹配的检定结果就拒绝，并按既有骰子协议
（`coc/dice_offer.py`：pending → check_request → 玩家掷 → 注入下一轮）
把骰子交给玩家。关系类工具不拦，只注入一句中性提醒。

门禁清单
---------------------
| 工具 | 门禁 |
|---|---|
| `trunk__change_hp` | 硬门禁：本轮有战斗 / 物理 / 医疗类检定结果才放行 |
| `coc__san_check` | 硬门禁：理智类检定结果，或由本工具自身掷（工具本体即检定） |
| `trunk__add_possession` | 硬门禁：本轮有获取 / 搜查 / 战斗 / 幸运类检定结果；无则走分类器 |
| `gen__acquire_item` | 两级分类：无检定时先问 AI（严格 JSON），ordinary 放行 / requires_check 拒绝并弹骰 |
| `gen__bond_event` / `gen__update_npc_state` | 不拦：只注入中性提醒「关系变化是否需检定，由你判断」 |

物品分类器
--------------------------
无匹配检定时，调一次独立 LLM 请求（temperature=0、max_tokens=120、同一
llm 实例，零旁路），只输出：
    {"class": "ordinary|requires_check", "reason": "一句世界内的话"}
- ordinary（场景里随手可得）→ 放行，trace 记 `item_ordinary`；
- requires_check（抢夺 / 盗窃 / 专门搜索 / 低概率）→ 拒绝 + 弹骰；
- 分类失败 / 超时 / JSON 不合法 / class 不在枚举 → **按 requires_check
  保守处理**（宁可多掷一颗骰，也不放过一次无检定的物品入账）。

与引擎的接缝（duck-type，engine/ 零 coc import）
---------------------------------------------------
Engine 经 `EngineAssembly.attr_gate` 持本 provider（None = 无门禁），工具循环
里只调四个协议函数：
    register(state, rules)                                   # 装配一次（注册扩展类型）
    await pre_execute(state, tool, args, round_no=, player_input=, trace=)
        -> dict | None      # dict = 拒绝结果（直接当作工具结果回填，不执行 handler）
    record_result(state, tool, args, result, round_no=) -> str | None
                                       # 登记本轮检定 / 关系提醒文本
    handoff_result(result) -> dict | None    # 拒绝结果是否构成「骰子已交棒」
    note_resume(state, record)               # 骰点结果注入下一轮前登记为下一轮的检定

开关
----
`config.COC_ATTR_GATE`：1 = 门禁生效；0 = 回退旧行为（缺省 0，见 config 注释
「为什么缺省关」）。关态下本模块所有协议函数一次判断后直接返回，零行为。
`config.COC_ATTR_GATE_SHADOW`：1 = 观察模式（
只在门禁开启时生效）——命中「本该拦」时不拦、不落 pending、不弹骰，只把这次
本该发生的拦截记进 `state.typed_data.attr_gate.shadow_blocked`
（{round, tool, reason, kind, item, at}）并 trace `attr_gate/shadow_block`；
0（缺省）= 逐字回退：零状态写入、零额外 trace，判定/放行结果与不启用时完全一致。
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from engine import llm_scope as _llm_scope  # noqa: E402  当前请求作用域优先于 bind_llm 全局（多实例不串台）
from engine.json_extract import extract_json_object as _extract_json_object_shared  # noqa: E402  JSON 提取器单源（coc→engine 正向依赖；史官 JSON 同源消费）
from coc import inventory  # noqa: E402  （已拥有判定取显示名）

# ============================================================
# 常量
# ============================================================
STATE_TYPE = "attr_gate"
CHECKS_KEY = "round_checks"          # 本轮检定登记表（skill/success/level/source/round/cats）
ITEM_CLASS_KEY = "item_class"        # 物品分类结果留档
BLOCKED_KEY = "blocked"              # 拒绝留档（工具/原因/轮次）
RELATION_KEY = "relation_reminders"  # 关系提醒留档
SHADOW_BLOCKED_KEY = "shadow_blocked"  # 观察模式：本该拦但放行的记录

# 观察记录类型（统计「拦了会拦掉什么」用）
SHADOW_KIND_HP = "hp_change"
SHADOW_KIND_ITEM = "item_acquire"
SHADOW_KIND_POSSESSION = "item_possession"

KEEP_CHECKS = 40                     # 登记表上限（够覆盖本轮 + 上一轮；防无限膨胀）
KEEP_LOG = 60

# 门禁目标工具
TOOL_HP = "trunk__change_hp"
TOOL_SAN = "coc__san_check"
TOOL_ADD_POSSESSION = "trunk__add_possession"
TOOL_ACQUIRE = "gen__acquire_item"
ITEM_TOOLS = (TOOL_ADD_POSSESSION, TOOL_ACQUIRE)
RELATION_TOOLS = ("gen__bond_event", "gen__update_npc_state")
CHECK_TOOLS = ("coc__check", "coc__san_check")

# 检定工具 → 本轮「有检定」口径（与 check_trigger / 5.5 守卫一致）
BLOCK_REASON = "先掷骰再变动"
RELATION_REMINDER = ("【关系提醒】刚刚发生了关系类变化（{what}）。程序没有拦截它，"
                     "也没有替你掷骰——关系变化是否需检定，由你判断。")
BLOCK_NOTE = ("这件变动没有落状态：先掷骰，再按骰点结果重新调用本工具入账。"
              "本轮到此结束，等玩家掷骰。")

# 分类器协议（独立请求；严格 JSON）
CLASSIFY_TEMPERATURE = 0.0
CLASSIFY_MAX_TOKENS = 120
CLASSIFY_TIMEOUT = 8.0            # 单次超时（秒）——超时即保守拒绝
CLASSIFY_ATTEMPTS = 2             # JSON 不合法时重发一次；超时/异常不重发
CLASSIFY_RETRY_NUDGE = "\n只输出 JSON，不要任何其他文字、不要解释。"
CLASS_ORDINARY = "ordinary"
CLASS_REQUIRES = "requires_check"
CLASS_ENUM = (CLASS_ORDINARY, CLASS_REQUIRES)
CLASSIFY_SYSTEM = (
    "你是跑团 KP 的物品获取分类器。只做分类判断，不写叙事、不改写玩家的行动。"
    "判断玩家这一轮想拿到的那件东西，在当下场景里属于哪一类：\n"
    "  ordinary——场景里随手可得：就在手边/桌上/地上、公开可见、属于玩家随身物品、"
    "NPC 主动递来、随手一拿就有、价钱付得起正常买到；\n"
    "  requires_check——需要争夺或抢夺、偷窃扒窃、专门翻找搜索、撬锁、"
    "与人抢同一件东西、概率很低或要冒险才能拿到。\n"
    "拿不准时按 requires_check 判（宁可多掷一颗骰）。\n"
    '输出 JSON：{"class": "ordinary|requires_check", "reason": "一句世界内的话"}；不写其他内容。'
)
CLASSIFY_USER_HEAD = "【玩家这一轮的行动】"
CLASSIFY_USER_ITEM = "【要获得的东西】"
CLASSIFY_USER_SOURCE = "【获取方式】"


# ============================================================
# 开关
# ============================================================
def enabled() -> bool:
    """COC_ATTR_GATE=1 生效；0（缺省）= 完全回退旧行为。"""
    import config
    return bool(getattr(config, "COC_ATTR_GATE", False))


def shadow_enabled() -> bool:
    """COC_ATTR_GATE_SHADOW=1 观察模式；0（缺省）= 逐字回退。

    只在门禁开启（enabled()）时才有意义：pre_execute 入口先判 enabled()，
    门禁关时观察模式不产生任何记录/trace。
    """
    import config
    return bool(getattr(config, "COC_ATTR_GATE_SHADOW", False))


def _shadow_kind(tool) -> str:
    """观察记录的类型字段（= 统计里的「类型」）。"""
    if tool == TOOL_HP:
        return SHADOW_KIND_HP
    if tool == TOOL_ADD_POSSESSION:
        return SHADOW_KIND_POSSESSION
    if tool == TOOL_ACQUIRE:
        return SHADOW_KIND_ITEM
    return str(tool or "other")


def ledger_on() -> bool:
    """检定登记表开关：门禁开 **或** 严格提交开。

    严格提交要在定稿前核对「本轮 HP/SAN/物品变动
    是否都有类型匹配的检定」，读的就是本模块唯一写入的 `round_checks`。门禁关、
    严格提交开时，本表仍登记（只登记、不拦工具——pre_execute 仍走 enabled()），
    这样对账有据可查；两个开关都关（缺省）= 与不启用时逐字节等价。
    """
    import config
    return bool(getattr(config, "COC_ATTR_GATE", False)
                or getattr(config, "COC_STRICT_COMMIT", False))


# ============================================================
# LLM 绑定（COC 装配工厂把同一 llm 实例绑进来——零旁路纪律）
# ============================================================
_LLM = None
_CLASSIFIER = None      # 测试注入：async callable(messages, timeout) -> str


def bind_llm(llm) -> None:
    """工厂侧绑定：分类器与主 KP 走**同一 llm 实例**（mock 态也零真实调用）。"""
    global _LLM
    _LLM = llm


def set_classifier(fn) -> None:
    """单测/探针注入分类器替身（不落生产路径；None 恢复 LLM 分类器）。"""
    global _CLASSIFIER
    _CLASSIFIER = fn


def _llm_now():
    """调 LLM 时取实例：优先当前请求作用域（多实例不串台），否则全局绑定。

    生产路径由 `engine/game_loop.process_round` 入口写 scope=self.llm；
    直调/旧测试没有 scope 时回退 `bind_llm` 的 `_LLM`（行为不变）。
    """
    _scoped = _llm_scope.get_current()
    return _scoped if _scoped is not None else _LLM


def get_llm():
    """当前生效的 LLM：scope 优先，无 scope 回退 bind_llm 全局。"""
    return _llm_now()


# ============================================================
# 技能 → 类别（类型匹配用）
# ============================================================
CAT_COMBAT = "combat"
CAT_PHYSICAL = "physical"
CAT_HEAL = "heal"
CAT_SEARCH = "search"
CAT_STEAL = "steal"
CAT_LUCK = "luck"
CAT_SAN = "san"
CAT_SOCIAL = "social"
CAT_OTHER = "other"

_CAT_WORDS = (
    (CAT_COMBAT, ("斗殴", "格斗", "射击", "投掷", "武器", "枪", "刀", "剑", "棍", "斧",
                  "弓", "拳", "踢", "擒", "摔", "缴械", "战斗", "攻击", "搏斗", "互殴",
                  "射击(手枪)", "步枪", "冲锋枪")),
    (CAT_PHYSICAL, ("闪避", "躲避", "跳跃", "攀爬", "游泳", "运动", "力量", "敏捷", "体质",
                    "驾驶", "骑术", "平衡", "奔跑", "挣扎", "逃脱", "攀", "跳")),
    (CAT_HEAL, ("急救", "医学", "治疗", "救护", "包扎")),
    (CAT_SEARCH, ("侦查", "侦察", "搜查", "搜索", "搜寻", "翻找", "检查", "观察", "察觉",
                  "聆听", "图书馆", "追踪", "调查", "阅读", "辨认", "鉴定", "估价", "目击")),
    (CAT_STEAL, ("潜行", "妙手", "盗窃", "偷窃", "扒", "开锁", "锁匠", "巧手", "诈骗",
                 "唬骗", "伪装")),
    (CAT_LUCK, ("幸运",)),
    (CAT_SAN, ("理智", "SAN")),
    (CAT_SOCIAL, ("说服", "话术", "魅惑", "恐吓", "威胁", "心理学", "精神分析", "交涉",
                  "议价", "礼貌")),
)

# 门禁需要的类别集合（战斗→HP、理智→SAN、搜查/战斗→物品）
HP_ALLOWED = frozenset({CAT_COMBAT, CAT_PHYSICAL, CAT_HEAL})
ITEM_ALLOWED = frozenset({CAT_SEARCH, CAT_STEAL, CAT_COMBAT, CAT_LUCK})
SAN_ALLOWED = frozenset({CAT_SAN})


def check_cats(skill: str, source: str = "") -> set:
    """技能名 → 类别集（子串匹配；未命中 = other）。source=coc__san_check 恒 san。"""
    if source == "coc__san_check":
        return {CAT_SAN}
    s = str(skill or "")
    if not s:
        return {CAT_OTHER}
    out = set()
    for cat, words in _CAT_WORDS:
        if any(w in s for w in words):
            out.add(cat)
    return out or {CAT_OTHER}


# ============================================================
# 状态读写
# ============================================================
# 状态读写异常不再 `except Exception: pass` —— 记模块级
# 计数 + 打一行带类型的告警，**返回值语义完全不变**（get 仍返回 default，
# set 仍返回 None，异常不抛出）。本模块的 trace 是逐调用参数，_get/_set 没有
# trace 入参（改签名会波及全部调用点），故走 print；LAST_STATE_ERROR 保留
# 最近一条，供观测面/专项读取（等价于本模块的轻量 trace）。
STATE_ERROR_COUNTS = {"get": 0, "set": 0}
LAST_STATE_ERROR = None


def _note_state_error(op: str, key, exc: BaseException) -> None:
    global LAST_STATE_ERROR
    STATE_ERROR_COUNTS[op] = STATE_ERROR_COUNTS.get(op, 0) + 1
    LAST_STATE_ERROR = {"op": op, "key": key,
                        "type": type(exc).__name__, "error": str(exc)}
    print(f"[attr_gate] 状态{op}异常({type(exc).__name__}) key={key}: {exc}")


def _get(state, key, default):
    try:
        return state.get_data(STATE_TYPE, key, default)
    except Exception as exc:      # R-D5：留痕后仍返回 default（语义不变）
        _note_state_error("get", key, exc)
        return default


def _set(state, key, value):
    try:
        state.set_data(STATE_TYPE, key, value, source="attr_gate")
    except Exception as exc:      # R-D5：留痕后仍静默返回（语义不变）
        _note_state_error("set", key, exc)


def register(state, rules=None) -> None:
    """装配一次：注册扩展类型（随 state snapshot 进存档；不改 saves 骨架形状）。"""
    try:
        state.register_type(STATE_TYPE, version=1,
                            description="属性变动前置检定门禁：round_checks/item_class/blocked/关系提醒")
    except Exception:
        pass   # 重复注册/版本冲突不阻断装配（与 dice_offer.register 同纪律）


def _round_no(state, round_no=None) -> int:
    if round_no is not None:
        try:
            return int(round_no)
        except Exception:
            pass
    try:
        return int(state.get_round())
    except Exception:
        return 0


def note_check(state, skill, success, level, source, round_no=None) -> dict:
    """登记一条本轮检定（round_checks 唯一写入路径）。"""
    r = _round_no(state, round_no)
    rec = {"skill": str(skill or ""), "success": bool(success),
           "level": str(level or ""), "source": str(source or ""),
           "round": r, "cats": sorted(check_cats(skill, source))}
    checks = list(_get(state, CHECKS_KEY, []) or [])
    checks.append(rec)
    _set(state, CHECKS_KEY, checks[-KEEP_CHECKS:])
    return rec


def checks_this_round(state, round_no=None) -> list:
    """本轮已登记的检定结果（含 note_resume 提前登记到本轮的骰点检定）。"""
    r = _round_no(state, round_no)
    return [c for c in (_get(state, CHECKS_KEY, []) or [])
            if int(c.get("round", -1)) == r]


def has_cats(state, cats, round_no=None) -> bool:
    want = set(cats or ())
    for c in checks_this_round(state, round_no):
        if want & set(c.get("cats") or ()):
            return True
    return False


def note_resume(state, record) -> dict | None:
    """骰点结果注入下一轮时调用：把这次检定登记进**下一轮**。

    交棒轮本身没有检定结果（骰子还没掷）；玩家掷完后，骰点结果作为一条
    user 消息开下一轮——这一轮的 HP/物品变动依据就是它，所以登记到
    `state.get_round() + 1`（下一轮开始时 state 的轮次正好 +1）。
    """
    if not ledger_on() or not isinstance(record, dict):
        return None
    skill = str(record.get("skill") or "").strip()
    if not skill:
        return None
    level = str(record.get("level") or "")
    success = record.get("success")
    if success is None:
        success = not level.startswith("失败")
    return note_check(state, skill, success, level, "dice_offer",
                      round_no=_round_no(state) + 1)


# ============================================================
# 物品分类器
# ============================================================
def classify_messages(item: str, source: str, player_input: str) -> list[dict]:
    _src = str(source or "pickup")
    _usr = (f"{CLASSIFY_USER_HEAD}{str(player_input or '').strip()}\n"
            f"{CLASSIFY_USER_ITEM}{str(item or '').strip()}\n"
            f"{CLASSIFY_USER_SOURCE}{_src}\n\n"
            f"只输出 JSON。")
    return [{"role": "system", "content": CLASSIFY_SYSTEM},
            {"role": "user", "content": _usr}]


def _extract_json_object(text: str) -> str | None:
    """从自由文本里抠出第一个平衡的 JSON 对象（剥代码围栏；不做改写/猜测）。

    实现抽到 `engine/json_extract.py` 公共 helper
    （史官 JSON 解析同源消费）；此处保留函数名/签名作为既有调用点入口，行为逐字
    不变——只委托，不改门禁规则。
    """
    return _extract_json_object_shared(text)


def parse_class(raw: str) -> dict:
    """分类输出解析（生产口径）：{ok, class, reason, error}；不猜、不兜底。"""
    out = {"ok": False, "class": "", "reason": "", "error": ""}
    obj, _rest = _extract_json_object(raw), None
    if obj is None:
        out["error"] = "no_braces"
        return out
    try:
        data = json.loads(obj)
    except json.JSONDecodeError as e:
        out["error"] = f"json_decode:{e.msg}@{e.pos}"
        return out
    if not isinstance(data, dict):
        out["error"] = "not_object"
        return out
    cls = str(data.get("class") or data.get("category") or "").strip().lower()
    if cls not in CLASS_ENUM:
        out["error"] = f"class:{cls!r}"
        return out
    out["ok"] = True
    out["class"] = cls
    out["reason"] = re.sub(r"\s+", " ", str(data.get("reason") or "")).strip()[:120]
    return out


async def _call_llm_classifier(messages: list[dict]) -> str:
    """默认分类器：同一 llm 实例的独立请求（temperature=0 / 小帽 / 无工具）。

    实例取 `_llm_now()`：当前请求 scope 优先，无 scope 回退 bind_llm 全局。
    """
    _llm = _llm_now()
    if _llm is None:
        raise RuntimeError("attr_gate: 未绑定 llm（coc/assembly 应注入同一实例）")
    raw = ""
    async for ev in _llm.stream_chat(messages, None,
                                     temperature=CLASSIFY_TEMPERATURE,
                                     max_tokens=CLASSIFY_MAX_TOKENS,
                                     allow_empty=True):
        if ev.get("type") == "delta":
            raw += ev.get("text") or ""
        elif ev.get("type") == "stream_reset":
            raw = ""
    return raw


async def classify_item(state, item, source, player_input,
                        round_no=None) -> dict:
    """调分类器并落档（item_class + trace）。

    返回 {class, reason, fallback, error, latency_ms, attempts, raw}
    - 任何失败（未绑定/异常/超时/JSON 不通/枚举外）→ class=requires_check（保守）。
    """
    r = _round_no(state, round_no)
    t0 = time.monotonic()
    msgs = classify_messages(item, source, player_input)
    verdict = {"class": CLASS_REQUIRES, "reason": "", "fallback": True,
               "error": "", "latency_ms": 0, "attempts": 0, "raw": ""}
    call = _CLASSIFIER or (lambda _m, _t: _call_llm_classifier(_m))
    try:
        for attempt in range(CLASSIFY_ATTEMPTS):
            verdict["attempts"] = attempt + 1
            try:
                raw = await asyncio.wait_for(call(msgs, CLASSIFY_TIMEOUT), timeout=CLASSIFY_TIMEOUT)
            except asyncio.TimeoutError:
                verdict["error"] = "timeout"
                break
            except Exception as e:      # 分类器异常不炸工具轮——保守拒绝
                verdict["error"] = f"{type(e).__name__}: {e}"
                break
            verdict["raw"] = str(raw or "")[:300]
            parsed = parse_class(raw)
            if parsed["ok"]:
                verdict.update({"class": parsed["class"], "reason": parsed["reason"],
                                "fallback": False, "error": ""})
                break
            verdict["error"] = parsed["error"]
            if attempt + 1 < CLASSIFY_ATTEMPTS:
                msgs = [dict(m) for m in msgs]
                msgs[-1]["content"] = str(msgs[-1]["content"]) + CLASSIFY_RETRY_NUDGE
    finally:
        verdict["latency_ms"] = int((time.monotonic() - t0) * 1000)
    rec = {"round": r, "item": str(item or ""), "source": str(source or ""),
           "class": verdict["class"], "reason": verdict["reason"],
           "fallback": verdict["fallback"], "error": verdict["error"],
           "latency_ms": verdict["latency_ms"], "attempts": verdict["attempts"]}
    log = list(_get(state, ITEM_CLASS_KEY, []) or [])
    log.append(rec)
    _set(state, ITEM_CLASS_KEY, log[-KEEP_LOG:])
    return verdict


# ============================================================
# 拒绝（弹骰）
# ============================================================
def _guess_skill(tool: str) -> str:
    """拒绝时弹哪颗骰（程序缺省；下一轮 AI 可自行改判）。"""
    if tool == TOOL_HP:
        return "闪避"
    return "侦查"


def _shadow_record(state, tool, why, round_no, args, trace=None) -> dict:
    """观察模式：本该拦 → 只记录（state.shadow_blocked + trace），不拦、不弹骰。

    记录字段固定为 {round, tool, reason, kind, item, at}：
      · reason = 本来要写进 blocked 的拒绝原因；
      · kind   = 本该拦的类型（hp_change / item_acquire / item_possession）；
      · item   = 物品名（HP 变动为空串）；
      · at     = ISO 时间（本地时区）。
    """
    r = _round_no(state, round_no)
    a = args if isinstance(args, dict) else {}
    item = str(a.get("name") or a.get("item_name") or "").strip()
    rec = {"round": r, "tool": str(tool or ""), "reason": str(why or ""),
           "kind": _shadow_kind(tool), "item": item,
           "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    log = list(_get(state, SHADOW_BLOCKED_KEY, []) or [])
    log.append(rec)
    _set(state, SHADOW_BLOCKED_KEY, log[-KEEP_LOG:])
    if trace is not None:
        try:
            trace("attr_gate", "shadow_block",
                  f"{tool} 本该被拒（round={r}，类型：{rec['kind']}，原因：{rec['reason']}"
                  + (f"，物品：{item}" if item else "") + "）；影子模式放行，仅记录")
        except Exception:
            pass
    return rec


def _block(state, rules, tool, round_no, block_reason, trace=None) -> dict:
    """拒绝 + 落 pending（复用既有交棒协议）→ 返回工具结果 dict。"""
    r = _round_no(state, round_no)
    skill = _guess_skill(tool)
    effect = "HP 变动" if tool == TOOL_HP else "物品入账"
    resume_hint = (f"这一颗骰决定刚才那一下的成败；按骰点结果重新调用 {tool} "
                   f"把{effect}入账。")
    from coc import dice_offer   # 同包直连（COC→COC；协议本体不改）
    rec = None
    pend = dice_offer.pending(state)
    if pend is not None and int(pend.get("round") or -1) == r:
        rec = dict(pend)         # 本轮已交过一颗骰：复用，不重复弹
    else:
        try:
            rec = dice_offer.open_pending(
                state, rules, skill=skill, difficulty="常规", count=1,
                reason=BLOCK_REASON, source="attr_gate", resume_hint=resume_hint)
        except Exception as e:
            rec = {"error": f"{type(e).__name__}: {e}"}
    if not isinstance(rec, dict) or rec.get("status") != "awaiting_player_roll":
        # 落档失败（无 PC/无 dice 机制）：仍然拒绝（门禁不因弹骰失败而放行）
        result = {"blocked": True, "reason": BLOCK_REASON, "need": "check",
                  "gate": "attr_gate", "block_reason": block_reason,
                  "status": "blocked_no_dice",
                  "note": "没有可用的骰子协议，本次变动未落状态。"}
    else:
        result = {**rec, "blocked": True, "need": "check", "gate": "attr_gate",
                  "reason": BLOCK_REASON, "block_reason": block_reason,
                  "note": BLOCK_NOTE}
    log = list(_get(state, BLOCKED_KEY, []) or [])
    log.append({"round": r, "tool": tool, "reason": block_reason,
                "skill": result.get("skill", "")})
    _set(state, BLOCKED_KEY, log[-KEEP_LOG:])
    if trace is not None:
        try:
            trace("attr_gate", "attr_gate_blocked",
                  f"{tool} 被拒（round={r}，原因：{block_reason}，"
                  f"需要检定；骰：{result.get('skill','')}）")
        except Exception:
            pass
    return result


# ============================================================
# 引擎协议：pre_execute / record_result / handoff_result / note_resume
# ============================================================
def _owned(state, name: str) -> bool:
    try:
        for e in state.list_entities():
            if e.get("type") == "pc":
                # 物品栏 entity_id：栏里存 ID，显示名由实体表投影。
                return str(name) in inventory.names(state, e)
    except Exception:
        pass
    return False


async def pre_execute(state, tool, args, *, round_no=None, player_input="",
                      trace=None, rules=None) -> dict | None:
    """门禁主入口（工具执行前）。返回 dict=拒绝结果（不执行 handler）；None=放行。"""
    if not enabled():
        return None
    if not isinstance(args, dict):
        args = {}
    r = _round_no(state, round_no)
    if tool == TOOL_HP:
        delta = args.get("delta")
        try:
            delta_i = int(delta)
        except (TypeError, ValueError):
            return None                      # 参数不合法交给网关 schema 校验
        if delta_i == 0:
            return None                      # 不变动 = 无需检定
        if has_cats(state, HP_ALLOWED, r):
            return None
        why = "HP 变动前没有战斗/物理/医疗类检定结果"
        if shadow_enabled():
            _shadow_record(state, tool, why, r, args, trace=trace)
            return None
        return _block(state, rules, tool, r, why, trace=trace)
    if tool == TOOL_SAN:
        # 理智检定工具本身即检定（工具内掷骰 + 扣减同一次完成）
        if trace is not None:
            try:
                trace("attr_gate", "san_self_roll",
                      f"coc__san_check 自身掷骰（round={r}）")
            except Exception:
                pass
        return None
    if tool in ITEM_TOOLS:
        name = str(args.get("name") or args.get("item_name") or "").strip()
        if not name:
            return None                      # 空名交给 handler 拒绝
        if _owned(state, name):
            return None                      # 已拥有 = 不新增（幂等分支）
        if has_cats(state, ITEM_ALLOWED, r):
            return None
        source = str(args.get("source") or "pickup")
        verdict = await classify_item(state, name, source, player_input, round_no=r)
        if trace is not None:
            try:
                trace("attr_gate", "item_class",
                      f"「{name}」→ {verdict['class']}（{verdict['reason'] or verdict['error']}"
                      f"；fallback={verdict['fallback']}；{verdict['latency_ms']}ms）")
                if verdict["class"] == CLASS_ORDINARY:
                    trace("attr_gate", "item_ordinary",
                          f"「{name}」ordinary → 放行（{verdict['reason'][:40]}）")
            except Exception:
                pass
        if verdict["class"] == CLASS_ORDINARY:
            return None
        why = ("物品分类为 requires_check"
               if not verdict["fallback"] else
               f"物品分类失败（{verdict['error'] or 'unknown'}），按保守处理")
        if shadow_enabled():
            _shadow_record(state, tool, why, r, args, trace=trace)
            return None
        return _block(state, rules, tool, r, why, trace=trace)
    return None


def record_result(state, tool, args, result, *, round_no=None, trace=None) -> str | None:
    """工具结果回填后的登记（检定表 / 关系提醒）。返回注入 AI 的提醒文本|None。"""
    if not ledger_on() or not isinstance(result, dict):
        return None
    r = _round_no(state, round_no)
    if tool in CHECK_TOOLS and not result.get("error"):
        if tool == "coc__san_check":
            level = str(result.get("success_level") or "")
            _rec = note_check(state, "理智", not level.startswith("失败"), level, tool, r)
        else:
            skill = str(result.get("skill") or "")
            _rec = note_check(state, skill, result.get("success"),
                              result.get("success_level"), tool, r) if skill else None
        if trace is not None and _rec is not None:
            try:
                trace("attr_gate", "round_check",
                      f"{tool} 登记检定（round={r}，skill={_rec['skill']}，"
                      f"cats={','.join(_rec['cats'])}）")
            except Exception:
                pass
        return None
    if tool in RELATION_TOOLS and not result.get("error"):
        if not enabled():
            # 严格提交只借本表做检定登记；门禁关时关系提醒不注入（零行为）
            return None
        what = str(args.get("event_type") or args.get("relation_note") or tool)
        log = list(_get(state, RELATION_KEY, []) or [])
        log.append({"round": r, "tool": tool, "what": what[:60]})
        _set(state, RELATION_KEY, log[-KEEP_LOG:])
        if trace is not None:
            try:
                trace("attr_gate", "relation_reminder",
                      f"{tool} 关系变化不拦，注入中性提醒（round={r}）")
            except Exception:
                pass
        return RELATION_REMINDER.format(what=what[:40])
    return None


def handoff_result(result) -> dict | None:
    """拒绝结果是否构成「骰子已交棒」（engine 据此结束本轮并发 check_request）。"""
    if not isinstance(result, dict):
        return None
    if result.get("gate") != "attr_gate" or not result.get("blocked"):
        return None
    if result.get("status") != "awaiting_player_roll":
        return None
    return result


# ============================================================
# 观测面（探针/分析用；纯读）
# ============================================================
def snapshot(state, round_no=None) -> dict:
    r = _round_no(state, round_no)
    return {
        "round": r,
        "enabled": enabled(),
        "round_checks": checks_this_round(state, r),
        "item_class": [x for x in (_get(state, ITEM_CLASS_KEY, []) or [])
                       if int(x.get("round", -1)) == r],
        "blocked": [x for x in (_get(state, BLOCKED_KEY, []) or [])
                    if int(x.get("round", -1)) == r],
        "relation_reminders": [x for x in (_get(state, RELATION_KEY, []) or [])
                               if int(x.get("round", -1)) == r],
    }
