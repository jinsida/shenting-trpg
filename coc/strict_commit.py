# -*- coding: utf-8 -*-
"""COC 严格提交模式

定位
----
把「叙事上屏」从生成流里摘出来：生成阶段模型输出全部进本轮缓冲（一个字都不
推客户端，只推 status「正在整理…」），**定稿前由程序对账**，通过才一次性提交
（一条 delta 全文 + round_end）；有冲突就先暂存 draft、把骰子交给玩家，玩家掷完
由程序结算属性（必要时按结果修补正文）再提交。历史/存档对正文只写一次。

对账契约
--------
1. 工具参数：本轮 `tool_log` 里的 `trunk__change_hp / trunk__add_possession /
   gen__acquire_item` 已由 KP 对账轮按参数落库；本模块只校验上限/越界/重复/
   幂等，不再从正文抠数字、不再用正文推断数额。
2. 正文声称：`HP_WORDS / SEM_PATTERNS / SAN_WORDS / item_claim_hits` 只用于
   `unreconciled` 观测标记（正文声称了变化但本轮没有对应工具参数）——
   不扣不加、不弹骰、不暂存、不参与结算。
3. 属性门禁：HP / SAN / 物品变动若**不是**由本轮白名单工具落库，且没有
   `round_checks` 里类型匹配的检定 → 仍按原 `*_state_no_check` 冲突链处置
   （弹骰/暂存）。工具参数已覆盖的 HP/物品变动不再弹骰。直接拿取
   （`take_intent` 成功，见 `direct_takes`）命中的新物品按「已落库」处理：
   不生成 item-claim check、不生成 `C_ITEM_RULE`，记 `covered_by=direct_take`；
   未命中的新物品仍按旧规则要求 check（按 round 隔离，跨轮不误免）。
4. 格式/人称/越界：**复用现有守卫**——5.5 检定纪律 / 5.6 格式白名单 / 5.65 圆谎
   在 `round_guards` 相位已经跑过（本模块只做定稿后的复核记录：残留格式违规 /
   第二人称在位 / HP·SAN·物品在界内），不新造拦截规则。
5. 叙事依据：对账轮写调用必须带 `reason`，且 `reason`
   规范化后是本轮草稿的子串；缺 reason / 匹配不上由
   `kp_reconcile.sanitize_calls(draft_text=...)` **丢弃**（trace
   `state_without_narrative`），不进 tool_log、状态不变。只做子串存在性校验，
   不判断 reason 的语义。

冲突处理（仅剩状态类冲突）
--------------------------
- 有未结算的检定（本轮已有 pending）→ 复用该 pending；
- 无 pending（状态变了、没有检定）→ 由本模块按冲突类型弹一颗骰
  （HP→闪避 / SAN→理智 / 物品→侦查）；
- 两种都：draft 落进 state 扩展类型 `strict_commit`（随存档落盘 → 断线/刷新
  可恢复），本轮不提交正文，只发 `check_request`。

结算（玩家掷骰后程序结算属性）
------------------------------
骰点结果注入轮由引擎调 `settle()`（不调 LLM 写新叙事）：
- `*_state_no_check` = 事后补检定：状态已按原路径落地，成功/失败都保留状态
  （`settle_keep`，不二次分叉）；
- 旧版暂存的 `*_text_no_state` draft 仍走既有结算链（失败按正文落地 / 成功
  最小改写 / 修补不可用回退）；新对账不再产生这类 draft。
- HP / SAN 结算经统一写入口 `coc.hp_change.resource_change(resource="hp"/"san")`
  （`source`/`cause`=`settlement`、
  -amount，写仍只经 `rules.set_hp` / `rules.set_san`（apply 同一事务），返回
  `{hp|san, event_saved}`；写面失败只留 trace + delta=0（**不回退旧直写**，
  否则等于给 HP/SAN owner 开旁路）。物品结算仍按原路径。

与引擎的接缝（duck-type，engine/ 零 coc import）
------------------------------------------------
Engine 经 `EngineAssembly.strict_commit` 持本 provider（None = 无此模式），只调：
    register(state)                                        # 装配一次（注册扩展类型）
    enabled() -> bool                                       # 开关（config.COC_STRICT_COMMIT）
    begin(state, round_no) -> dict|None                     # 轮初快照（HP/SAN/物品）
    drop_stale(state, pending=, trace=) -> dict|None        # 新轮开始：作废旧 draft
    reconcile(state, text, round_no=, tool_log=, checks=, pending=, trace=) -> dict
    request_check(state, rules, recon, pending=, trace=) -> dict|None   # 复用/新弹 pending
    stash(state, round_no=, player_input=, text=, recon=, request_id=, tool_log=) -> dict
    draft(state) / drop_draft(state, reason=, trace=)        # draft 读写
    await settle(state, rules, resolved, draft, trace=) -> dict  # 结算 + 修补，返回最终正文
    note_commit / note_record / snapshot                     # 观测面（纯写/纯读）

开关
----
`config.COC_STRICT_COMMIT`：1 = 严格提交；0（缺省）= 完全回退现有流式。
关态下本模块所有函数一次判断后返回，零行为。
KP 对账轮（`engine/game_loop._kp_reconcile_draft`）**无开关**：严格提交每轮都跑，
对账失败只 trace，按无工具处理。

补强要点（对账提前 / 物品声称 / 语义声称）
------------------------------------------
1. **对账提前**：`reconcile` 由引擎在 5.5/5.6/5.65 轮末守卫**之前**调用，输入
   是原始草稿；守卫只修最终文本。`stash.raw_text` / `records.guard_rewrite`
   留下「对账看的是哪份、上屏的是哪份」。
2. **物品声称**：`item_claim_hits` 只用于 `unreconciled` 标记；无工具参数时
   不扣不加、不弹骰、不暂存。
3. **语义声称**：`semantic_hits` 只用于 `unreconciled` 标记（`semantic=true`
   + `semantic_evidence`）；不再生成 `hp_text_no_state` 冲突。
4. **直接拿取免检**：只认本轮 `direct_takes` 记录（`round` 精确 + `item_id`
   精确；记录缺 `item_id` 时才按 `target` 精确名兜底）。不做子串 / 别名 /
   跨轮匹配——未命中的新物品照旧走 `C_ITEM_RULE`。
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from engine import llm_scope as _llm_scope  # noqa: E402  当前请求作用域优先于 bind_llm 全局（多实例不串台）
from coc import kp_reconcile as _kp_reconcile  # noqa: E402  KP 草稿后对账轮：提示/白名单/台账纯函数；engine 只经本模块 duck-type 桥调用
from coc import inventory  # noqa: E402  物品栏：快照/对账/结算读 ID，名字面走投影

# ============================================================
# 常量
# ============================================================
STATE_TYPE = "strict_commit"
BASE_KEY = "baseline"          # 轮初快照（HP/SAN/物品）
DRAFT_KEY = "draft"            # 冲突暂存（随存档落盘 → 断线可恢复）
RECORD_KEY = "records"         # 对账/提交/结算/放弃 记录（观测 + 统计）
KEEP_RECORDS = 60

STATUS_TEXT = "正在整理…"       # 生成期占位（引擎 messages_text 键 status_strict_committing）

# 正文「声称」词表：**只用于 unreconciled 观测标记**，不参与
# 数额推断、冲突生成、弹骰、暂存或结算。程序不根据这些词扣/加任何状态。
HP_WORDS = ("受伤", "中枪", "划伤", "擦伤", "割伤", "淤青", "流血", "出血", "挂彩",
            "伤口", "掉血", "扣血", "重伤", "骨折", "昏迷", "晕倒", "昏过去",
            "眼前一黑", "踉跄")
SAN_WORDS = ("SAN-", "SAN -", "SAN值下降", "SAN 下降", "理智-", "理智损失",
             "失去理智", "理智崩溃", "掉SAN", "掉 SAN", "疯狂发作", "陷入疯狂")
# 物品获得词（拿到/收进/装进/捡起/塞进）
# KP 叙事位移动词「送进/放进/放入/揣进/收好/收起/装入/塞入」。
# 只扩展「文本声称」识别面；不扣不加、不参与结算（见模块 docstring 契约 2）。
ITEM_CLAIM_WORDS = ("拿到", "收进", "装进", "捡起", "塞进",
                    "送进", "放进", "放入", "揣进", "收好", "收起",
                    "装入", "塞入")
# 否定/假设前缀（命中词前 12 字内出现即不算冲突）
NEG_WORDS = ("没有", "没", "未", "不曾", "毫发无伤", "差点", "险些", "几乎",
             "幸免", "避开", "闪过", "躲开", "如果", "要是", "假如", "万一", "差点儿")

# 语义伤害（「无词表词」）：不靠 HP_WORDS 字面，
# 靠「身体部位 + 破裂/失能」「视觉/呼吸/平衡崩掉」这类可观察的生理图式。
# 全部按句匹配 + 同一套否定/假设前缀过滤；只取整句证据，不解析数额（缺省 1）。
SEM_PATTERNS = (
    ("body_rupture", re.compile(
        r"(?:肋|肋骨|胸口|胸腔|腹腔|腹部|小腹|肺|后腰|腰部|后背|脊背|肩膀|肩头|"
        r"肩胛|脖颈|后颈|喉咙|喉头|太阳穴|后脑|额头|头顶|颅骨|脑袋|膝盖|膝头|"
        r"小腿|大腿|整条腿|脚踝|脚背|脚掌|脚腕|手腕|指节|手指|半边身子|五脏六腑)"
        r"[^。！？!?…；;\n]{0,10}(?:像|好像|如同|仿佛|好似|似乎)?"
        r"[^。！？!?…；;\n]{0,6}(?:裂开|裂了|撕开|撕开|断了|断裂|碎了|碎玻璃|"
        r"炸开|烧红|烧起来|烧穿|扎进|刀割|绞紧|错了位|移了位)")),
    ("pain_disable", re.compile(
        r"(?:疼|痛)[^。！？!?…；;\n]{0,8}(?:说不出|站不|直不起|弯下腰|跪|蹲下|"
        r"发抖|抽|冒冷汗|眼前)")),
    ("vision_blackout", re.compile(
        r"(?:眼前|视野|视线)[^。！？!?…；;\n]{0,6}(?:一黑|发黑|发白|发花|炸开|"
        r"模糊|旋转|天旋地转)")),
    ("breath", re.compile(
        r"(?:喘不上|喘不过|吸不上|呼吸一滞|呼吸不上|透不过气|胸口发闷)")),
    ("collapse_fall", re.compile(
        r"(?:膝盖|小腿|腿|脚步|身子|身体|半边身子)"
        r"[^。！？!?…；;\n]{0,12}(?:一软|发软)"
        r"[^。！？!?…；;\n]{0,16}(?:栽|倒|跪|扶|站不稳|站不住)|"
        r"(?:栽倒|栽了下去|往旁边栽|跪倒|跪了下去|瘫倒)"
        r"[^。！？!?…；;\n]{0,10}(?:一软|发软)")),
    ("numbness", re.compile(
        r"(?:半边身子|手臂|整条手臂|手脚|四肢|手指|指节)"
        r"[^。！？!?…；;\n]{0,8}(?:发麻|麻了|麻木|不听使唤|使不上力|使不上劲)")),
    ("fall", re.compile(
        r"(?:站不稳|站不住|跪倒|跪了下去|栽倒|瘫倒|栽了下去|扶住(?:了)?墙|跪在地上)")),
    ("blood", re.compile(
        r"(?:血)[^。！？!?…；;\n]{0,4}(?:顺着|从|涌|渗|淌|流下|漫出|滴|糊住)")),
    ("blood_smell", re.compile(r"(?:铁锈味|血腥味|腥甜)")),
    ("bone", re.compile(
        r"(?:骨头|肋骨|肩胛骨|关节|五脏六腑)[^。！？!?…；;\n]{0,8}"
        r"(?:闷响|响|错位|移了位|断|碎)")),
    ("spasm", re.compile(r"(?:抽搐|痉挛|脱力|麻木|火辣辣|灼痛)")),
    ("nausea", re.compile(r"(?:恶心想吐|想吐|干呕|呕出来|呕了出来|呕吐)")),
    ("ear", re.compile(r"(?:耳朵嗡嗡|耳鸣|嗡鸣)")),
)

# 冲突类型
C_HP_TEXT = "hp_text_no_state"        # 正文写受伤（含语义伤害），HP 没变
C_SAN_TEXT = "san_text_no_state"      # 正文写理智损失，SAN 没变
C_ITEM_TEXT = "item_text_no_state"    # 正文写拿到东西，物品栏没变
C_HP_RULE = "hp_state_no_check"       # HP 变了，本轮没有战斗/物理/医疗类检定
C_SAN_RULE = "san_state_no_check"     # SAN 变了，本轮没有理智检定
C_ITEM_RULE = "item_state_no_check"   # 物品入栏，本轮没有获取类检定
TEXT_TYPES = (C_HP_TEXT, C_SAN_TEXT, C_ITEM_TEXT)
RULE_TYPES = (C_HP_RULE, C_SAN_RULE, C_ITEM_RULE)

CHECK_SKILL = {"hp": "闪避", "san": "理智", "item": "侦查"}
CHECK_REASON = {
    "hp": "正文写了受伤/掉血，但这一下还没有掷骰——先掷一颗闪避，按结果决定伤害是否落地。",
    "san": "正文写了理智损失，但还没有掷骰——先掷一颗理智，按结果决定 SAN 是否扣除。",
    "item": "正文写了拿到东西，但还没有掷骰——先掷一颗侦查，按结果决定是否入栏。",
}
CHECK_RESUME_HINT = ("这一颗骰决定刚才那一下的成败；按骰点结果把正文与状态对齐"
                     "（失败 = 按正文落地，成功 = 正文改成没有真的受伤/损失）。")
CHECK_SOURCE = "strict_commit"

# 修补（按骰点结果最小改写；同 llm 实例、零旁路）
REPAIR_TEMPERATURE = 0.2
REPAIR_MAX_TOKENS = 1200
REPAIR_TIMEOUT = 40.0
REPAIR_SYSTEM = (
    "你是 COC 跑团 KP 的定稿修补工。只做最小改写：保留原文的全部情节、信息、"
    "对话、第二人称与段落结构；不新增情节、不解释、不输出任何系统词、括号说明或标记。"
)
REPAIR_USER = (
    "【骰点结果】{skill} 骰出 {roll}/{target}，{level}（{outcome}）。\n"
    "【要修的问题】正文写了{what}，但这次检定{why}。\n"
    "【正文】\n{text}\n\n"
    "请只把与结果不符的{what}描写改成「{fix}」的结果——不要写检定数值、不要写"
    "系统词、不要解释，只输出改写后的正文。"
)

# 物品栏总量帽（与 trunk 工具同源缺省，只用于「越界」记录）
_POSS_CAP = 30
# 正文长度异常阈值（修补产物长度合理性）
_REPAIR_MIN_RATIO = 0.5
_REPAIR_MAX_RATIO = 2.0


# ============================================================
# 开关 / LLM 绑定
# ============================================================
def enabled() -> bool:
    """COC_STRICT_COMMIT=1 生效；0（缺省）= 完全回退现有流式。"""
    import config
    return bool(getattr(config, "COC_STRICT_COMMIT", False))


# ---- 对账轮薄桥（engine/ 零 coc import：Engine 只经 strict_commit provider 调用）----
def kp_reconcile_messages(state, draft, *, tool_log=None, round_no=None) -> list[dict]:
    return _kp_reconcile.build_messages(state, draft, tool_log=tool_log, round_no=round_no)


def kp_reconcile_tools(gateway) -> list[dict]:
    return _kp_reconcile.tools_for(gateway)


def kp_reconcile_sanitize(tool_calls, tool_log=None, draft_text=None,
                          trace=None, dropped=None) -> list[dict]:
    """调用校验 + 同参去重 + 叙事依据（reason 须为草稿原句的规范化子串）。

    叙事依据：draft_text 由 engine 传本轮草稿；缺 reason / reason 不在
    草稿的写调用在这里被丢弃（trace `state_without_narrative`），状态不变。
    只做子串存在性校验，不做语义判断。
    """
    return _kp_reconcile.sanitize_calls(tool_calls, tool_log=tool_log,
                                        draft_text=draft_text, trace=trace,
                                        dropped=dropped)


def kp_reconcile_collect(tool_log, dropped=None) -> dict:
    """供观测/专项读取：本轮已成功的白名单工具台账 + 因无叙事依据被丢弃的调用（只读）。"""
    return _kp_reconcile.collect_changes(tool_log, dropped=dropped)


_LLM = None
_REPAIRER = None      # 测试注入：async callable(messages) -> str


def bind_llm(llm) -> None:
    """装配绑定：修补请求与主 KP 走**同一 llm 实例**（mock 态零真实调用）。"""
    global _LLM
    _LLM = llm


def set_repairer(fn) -> None:
    """单测/探针注入修补替身（None 恢复 LLM）。"""
    global _REPAIRER
    _REPAIRER = fn


def _llm_now():
    """调 LLM 时取实例：优先当前请求作用域（多实例不串台），否则全局绑定。

    生产路径由 `engine/game_loop.process_round` 入口写 scope=self.llm；
    直调/旧测试没有 scope 时回退 `bind_llm` 的 `_LLM`（行为不变）。
    """
    _scoped = _llm_scope.get_current()
    return _scoped if _scoped is not None else _LLM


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
    print(f"[strict_commit] 状态{op}异常({type(exc).__name__}) key={key}: {exc}")


def _get(state, key, default):
    try:
        return state.get_data(STATE_TYPE, key, default)
    except Exception as exc:      # 留痕后仍返回 default（语义不变）
        _note_state_error("get", key, exc)
        return default


def _set(state, key, value):
    try:
        state.set_data(STATE_TYPE, key, value, source="strict_commit")
    except Exception as exc:      # 留痕后仍静默返回（语义不变）
        _note_state_error("set", key, exc)


def register(state, rules=None) -> None:
    """装配一次：注册扩展类型（随 state snapshot 进存档；不改 saves 骨架形状）。"""
    try:
        state.register_type(STATE_TYPE, version=1,
                            description="严格提交：baseline/draft/records（COC_STRICT_COMMIT）")
    except Exception:
        pass   # 重复注册/版本冲突不阻断装配（与 dice_offer/attr_gate 同纪律）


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


def _pc(state):
    try:
        for e in state.list_entities():
            if e.get("type") == "pc":
                return e
    except Exception:
        pass
    return None


def _core(pc) -> dict:
    try:
        return pc["data"]["core"]
    except Exception:
        return {}


# ============================================================
# 正文声称检测（纯函数；只用于 unreconciled 标记，不参与计算）
# ============================================================
_SENT_SPLIT = re.compile(r"(?<=[。！？!?…；;\n])")


def sentences(text: str) -> list[str]:
    return [s for s in _SENT_SPLIT.split(str(text or "")) if s and s.strip()]


def _loose_word_re(word: str):
    """词内可插入「了/着/过（一）」的宽松式：受伤↔受了伤、流血↔流了血、昏过去↔昏了过去。

    中文叙事常把体标记塞进词里（「你受了伤」「他中了一枪」）；只做字面 find 会漏。
    宽松式仍限制在词的字与字之间，不跨句、不跨长距离。
    """
    _c = _LOOSE_CACHE.get(word)
    if _c is not None:
        return _c
    _gap = r"(?:了(?:一)?|着|过)?"
    _parts = []
    for ch in word:
        _parts.append(re.escape(ch))
        _parts.append(_gap)
    _pat = re.compile("".join(_parts[:-1]))
    _LOOSE_CACHE[word] = _pat
    return _pat


_LOOSE_CACHE: dict[str, re.Pattern] = {}


def detect_hits(text: str, words) -> list[dict]:
    """伤害/损失词命中（带句与否定过滤；同一句同一词只记一次）。"""
    out = []
    for s in sentences(text):
        for w in words:
            start = 0
            _hit = False
            while True:
                i = s.find(w, start)
                if i < 0:
                    break
                prefix = s[max(0, i - 12):i]
                if not any(n in prefix for n in NEG_WORDS):
                    out.append({"word": w, "sentence": s.strip()[:120]})
                    _hit = True
                    break
                start = i + len(w)
            if _hit:
                continue
            # 词内体标记（受了伤/流了血/昏了过去/中了一枪）
            for m in _loose_word_re(w).finditer(s):
                prefix = s[max(0, m.start() - 12):m.start()]
                if not any(n in prefix for n in NEG_WORDS):
                    out.append({"word": w, "sentence": s.strip()[:120],
                                "match": m.group(0)[:24]})
                    break
    return out


def semantic_hits(text: str) -> list[dict]:
    """语义伤害命中（不靠 HP 词表，靠生理图式）。

    与 detect_hits 同纪律：按句匹配、同一套否定/假设前缀过滤、同句同模式只记一次。
    返回 [{"word": 模式名, "sentence": 句, "match": 命中原串}]。
    """
    out = []
    for s in sentences(text):
        for name, pat in SEM_PATTERNS:
            for m in pat.finditer(s):
                prefix = s[max(0, m.start() - 12):m.start()]
                if any(n in prefix for n in NEG_WORDS):
                    continue
                out.append({"word": name, "semantic": True,
                            "sentence": s.strip()[:120],
                            "match": m.group(0)[:48]})
                break
    return out


# 物品声称：句内「把/将 + X + 收进/装进/塞进」或「拿到/捡起 + X」。
# 判据刻意保守（误报会让玩家白掷一颗骰）：第三人称主语、否定/意图、已持有物品
# （把已有之物收进容器 = 收纳，不是获得）、放进嘴里/体内 一律不算。
_ITEM_SENT_SPLIT = re.compile(r"[。！？!?…；;\n]")
_ITEM_TAIL_SPLIT = re.compile(r"[。！？!?…；;，,、\n]")
_ITEM_LEAD = re.compile(r"^(?:了|过|起|到|住|紧|在|把|将|着|的|\s)+")
_ITEM_DEMON = re.compile(r"^(?:那|这|每|某|几|一|两|半|满|整|第[一二三四五六七八九十0-9]+)+")
_ITEM_MEASURE = re.compile(
    r"^(?:把|张|枚|个|块|根|支|串|包|盒|片|本|件|条|颗|粒|罐|瓶|卷|页|份|只|副|"
    r"顶|柄|杆|管|袋|摞|叠|沓|层|道|扇|面|台|部|辆|艘|架|座|间|套|双|对|群|堆|"
    r"些|点|截|段|缕|丝|抹|片)")
_ITEM_BAD_PUT = ("嘴里", "口中", "喉咙", "胃里", "肚子", "腹中", "鼻孔", "耳朵",
                 "眼里", "怀里", "自己", "体内", "身体")
_ITEM_STOW = ("抽屉", "柜", "箱", "鞘", "枪套", "衣袋", "口袋", "背包", "工具袋",
              "腰包", "信封")
_ITEM_INTENT = ("想要", "正要", "准备", "试图", "打算", "没能", "无法", "来不及",
                "差一点", "忍不住")
_ITEM_DISCARD = ("扔掉", "扔回", "丢回", "放回", "扔到", "丢到", "又扔", "又丢")
# 抽象/部位名词：不是可持有物品，**只过滤物品名，不改正文**。
# 「布面/布」「细缝/缝口/缝里/缝隙/裂缝」是材料/部位；「墙面/地面/空气/声音/
# 光/气味」是场景属性。命中整名才过滤（「布口袋」这类实体名不受影响）。
ITEM_ABSTRACT_WORDS = ("布面", "布", "细缝", "缝口", "缝里", "缝隙", "裂缝",
                       "墙面", "地面", "空气", "声音", "光", "影子", "气味")
# 括号注（「黄铜小圆片（船锚铭牌）」）：取主名，注文不进入物品名。
_ITEM_PAREN = re.compile(r"[（(【\[][^）)】\]]{0,32}[）)】\]]")


def _item_name(phrase: str) -> str:
    """从「一把黄铜钥匙 / 地上的半张车票 / 对折的纸」里取出物品名。

    规范化：先取「的」后主名（对折的纸 → 纸），再去括号注
    （黄铜小圆片（船锚铭牌） → 黄铜小圆片），最后去量词/指示词。
    规范化后命中抽象/部位名词 → 返回空串（「布」「细缝」不是物品）。
    """
    p = str(phrase or "").strip()
    if not p:
        return ""
    p = _ITEM_PAREN.sub("", p).strip(" 　")
    if "的" in p[:10]:
        p = p.rsplit("的", 1)[-1]
    p = _ITEM_LEAD.sub("", p)
    p = _ITEM_DEMON.sub("", p)
    p = _ITEM_MEASURE.sub("", p)
    p = _ITEM_LEAD.sub("", p)
    p = p.strip(" 　")
    if p in ITEM_ABSTRACT_WORDS:
        return ""
    return p[:16]


def item_claim_hits(text: str, possessions=None) -> list[dict]:
    """正文声称获得物品（ITEM_CLAIM_WORDS：拿到/收进/装进/捡起/塞进/送进/…）的命中。

    只做「文本声称」识别；是否真的没入栏由 reconcile 用物品栏快照比对。
    物品名先经 `_item_name` 规范化（去「的」前形容词/括号注/量词），抽象/部位
    名词返回空串即不命中。返回 [{"word": 动词, "sentence": 句, "object": 物品名}]。
    """
    _poss = [str(x) for x in (possessions or [])]
    out = []
    for s in sentences(text):
        _s = s.strip()
        if not _s or _s.startswith("//"):
            continue
        # 需要玩家主语（第二人称「你」或第一人称「我」）——第三人称动作不算玩家获得
        if "你" not in _s and "我" not in _s:
            continue
        for verb in ITEM_CLAIM_WORDS:
            start = 0
            while True:
                i = _s.find(verb, start)
                if i < 0:
                    break
                start = i + len(verb)
                pre = _s[max(0, i - 18):i]
                tail_all = _s[i + len(verb):]
                if any(n in pre for n in NEG_WORDS + _ITEM_INTENT):
                    continue
                # 第三人称直接作主语（「他拿到…」）：不是玩家获得
                if re.search(r"(?:他|她|它|他们|她们)\s*$", pre):
                    continue
                # 捡起又扔掉/放回：不是入栏（拿一下就放下的动作不形成物品状态）
                if any(w in tail_all[:24] for w in _ITEM_DISCARD):
                    continue
                # 「把/将 X 收进/装进/塞进 Y」：X 才是被拿的东西；Y 是容器
                obj, is_put = "", False
                m_put = re.search(r"(?:把|将)([^把将]{1,24})$", pre)
                if m_put:
                    # 「你看着他把钥匙收进抽屉」：把字前的施动者是他/她 → 不是玩家
                    _subj = pre[:m_put.start()]
                    if re.search(r"(?:他|她|它|他们|她们)\s*$", _subj):
                        continue
                    obj = _item_name(m_put.group(1))
                    is_put = True
                    if any(b in obj for b in ("自己", "身上", "手里")):
                        continue
                    # 已持有之物收进容器 = 收纳，不是获得
                    if _poss and any((obj and (obj in x or x in obj)) for x in _poss):
                        continue
                    # 放进嘴里/体内：不是入栏
                    _tail = _ITEM_TAIL_SPLIT.split(tail_all, 1)[0]
                    if any(_tail.startswith(b) for b in _ITEM_BAD_PUT):
                        continue
                else:
                    tail = _ITEM_TAIL_SPLIT.split(tail_all, 1)[0]
                    obj = _item_name(tail)
                    if not obj:
                        continue
                    if verb in ("收进", "装进", "塞进", "送进", "放进", "放入",
                                "揣进", "装入", "塞入"):
                        if any(obj.startswith(b) for b in _ITEM_BAD_PUT):
                            continue
                        # 「收进抽屉/枪套/口袋」这类无「把」的收纳句：动词后直接是容器
                        if any(obj.startswith(c) for c in _ITEM_STOW):
                            continue
                if not obj or len(obj) > 20 or obj in (
                        "它", "这个", "那个", "这些", "那些",
                        "你", "我", "他", "她", "你们", "我们", "他们", "她们",
                        "大家", "自己"):
                    continue
                out.append({"word": verb, "sentence": _s[:120], "object": obj})
                break
    return out


# ============================================================
# 轮初快照 / 对账
# ============================================================
def begin(state, round_no, trace=None) -> dict | None:
    """轮初快照（HP/SAN/物品）。严格模式唯一调用点 = process_round 步 1.1。"""
    if not enabled():
        return None
    pc = _pc(state)
    if pc is None:
        return None
    c = _core(pc)
    snap = {"round": _round_no(state, round_no),
            "hp": int(c.get("hp", 0) or 0), "hp_max": int(c.get("hp_max", 0) or 0),
            "san": int(c.get("san", 0) or 0), "san_max": int(c.get("san_max", 0) or 0),
            # 物品栏 entity_id：快照存 ID（对账比较同一引用，不比较名字）
            "possessions": inventory.ids(pc),
            "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    _set(state, BASE_KEY, snap)
    return snap


def _checks_this_round(state, round_no) -> list:
    """本轮检定登记（单源 = coc/attr_gate.round_checks；未装配 = 空表）。"""
    try:
        from coc import attr_gate
        return list(attr_gate.checks_this_round(state, round_no) or [])
    except Exception:
        return []


def _cats(checks) -> set:
    out = set()
    for c in checks or []:
        if isinstance(c, dict):
            out |= set(c.get("cats") or ())
    return out


def _entity_name(state, entity_id) -> str:
    """实体显示名（core.name）；读不到回退空串（只读防呆）。"""
    try:
        ent = state.get_entity(str(entity_id)) or {}
    except Exception:
        return ""
    core = ((ent.get("data") or {}).get("core") or {})
    return str(core.get("name") or "").strip()


def _direct_takes_this_round(state, round_no) -> list:
    """本轮 direct_take 记录（源 = coc.take_intent 唯一写口；缺模块/读失败 → 空表）。

    只做只读桥接；strict_commit 不另建写口、不注册类型。
    """
    try:
        from coc import take_intent as _take_intent
        return list(_take_intent.direct_takes(state, round_no) or [])
    except Exception:
        return []


def _direct_take_covered(state, round_no, items_added) -> dict:
    """``items_added`` 中命中本轮 direct_take 的 entity_id → 记录（未命中不建键）。

    命中口径（刻意严格，防误免）：
      · 记录带 ``item_id`` → 只认与 entity_id 精确相等；
      · 记录缺 ``item_id`` → 才按 ``target`` 与该实体 ``core.name`` 精确相等兜底；
      · 记录已按 round 过滤（跨轮记录不参与本轮）；不做子串 / 别名匹配。
    """
    if not items_added:
        return {}
    recs = _direct_takes_this_round(state, round_no)
    if not recs:
        return {}
    by_id: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    for rec in recs:
        if not isinstance(rec, dict):
            continue
        iid = str(rec.get("item_id") or "").strip()
        target = str(rec.get("target") or "").strip()
        if iid:
            by_id[iid] = rec
        elif target:
            by_name.setdefault(target, rec)
    covered: dict[str, dict] = {}
    for iid in items_added:
        key = str(iid)
        rec = by_id.get(key)
        if rec is None:
            name = _entity_name(state, key)
            rec = by_name.get(name) if name else None
        if rec is not None:
            covered[key] = rec
    return covered


def _format_hits(text: str) -> list:
    """复用现有格式守卫（5.6 同源函数）做定稿后复核；不新造规则。"""
    try:
        from engine.tool_gateway import detect_format_violation
        return list(detect_format_violation(text or "") or [])
    except Exception:
        return []


def person_check(text: str) -> dict:
    """人称在位复核（COC 正文第二人称「你」）；只记录，不拦截。"""
    body = str(text or "").strip()
    if not body:
        return {"ok": True, "has_you": False, "note": "empty"}
    if body.startswith("//"):
        return {"ok": True, "has_you": False, "note": "ooc"}
    has_you = "你" in body
    return {"ok": has_you, "has_you": has_you,
            "note": "" if has_you else "正文没有第二人称「你」"}


def out_of_bounds(state) -> list[str]:
    """越界复核：HP/SAN 在 [0,max]、物品数不超帽。只记录，不拦截。"""
    out = []
    pc = _pc(state)
    if pc is None:
        return out
    c = _core(pc)
    hp, hp_max = int(c.get("hp", 0) or 0), int(c.get("hp_max", 0) or 0)
    san, san_max = int(c.get("san", 0) or 0), int(c.get("san_max", 0) or 0)
    if hp < 0:
        out.append(f"HP<0（{hp}）")
    if hp_max and hp > hp_max:
        out.append(f"HP>上限（{hp}>{hp_max}）")
    if san < 0:
        out.append(f"SAN<0（{san}）")
    if san_max and san > san_max:
        out.append(f"SAN>上限（{san}>{san_max}）")
    if len(inventory.ids(pc)) > _POSS_CAP:
        out.append(f"物品>{_POSS_CAP} 件")
    return out


def reconcile(state, round_text: str, *, round_no=None, tool_log=None,
              checks=None, pending=None, dropped=None, trace=None) -> dict:
    """定稿前对账。返回 commit=是否可直接提交。

    契约（唯一路径，无 COC_KP_RECONCILE 开关）：
      · 工具参数 = 已落库事实：本轮 tool_log 里的 change_hp/add_possession/
        acquire_item 由 KP 对账轮按参数执行；`_tool_hp/_tool_items` 覆盖的变动
        不再因「没检定」弹骰，也不按正文数额二次扣减。
      · 叙事依据：对账轮里缺 reason / reason 不在草稿的写调用已由
        `kp_reconcile.sanitize_calls(draft_text=...)` 丢弃（不进 tool_log）；
        `dropped` 传入后并入 `tool_changes.dropped`，让「状态没变」可追溯。
      · 正文声称 = 只标 `unreconciled`：HP/SAN/物品词命中但本轮无对应工具参数
        → 不扣不加、不弹骰、不暂存、不生成 text 冲突。
      · 冲突只剩状态类：HP/SAN/物品变了但本轮 round_checks 没有类型匹配检定
        （`*_state_no_check`）。工具参数已覆盖的 HP/物品变动不算冲突；
        `take_intent` 本轮成功拿取的物品（`direct_takes`）记 covered_by=direct_take，
        也不算冲突；未命中的新物品仍算。
      · 格式/人称/越界不在冲突集里（格式由现有守卫重写，人称/越界只记录）。
      · 对账轮失败/超时由引擎 trace 后按「无工具」处理；本函数不猜数字。
    """
    if not enabled():
        return {"enabled": False, "commit": True, "conflicts": []}
    r = _round_no(state, round_no)
    base = _get(state, BASE_KEY, None)
    pc = _pc(state)
    c = _core(pc) if pc is not None else {}
    hp_now = int(c.get("hp", 0) or 0)
    san_now = int(c.get("san", 0) or 0)
    if not isinstance(base, dict):
        # 无快照（异常调用/旧轮）：以当前态为基线（不产生状态类冲突）
        base = {"hp": hp_now, "san": san_now,
                "possessions": inventory.ids(pc) if pc is not None else []}
        if trace is not None:
            trace("strict_commit", "baseline_missing", f"无轮初快照，按当前态作基线（round={r}）")
    d_hp = hp_now - int(base.get("hp", hp_now) or 0)
    d_san = san_now - int(base.get("san", san_now) or 0)
    _now_poss = inventory.ids(pc) if pc is not None else []
    _base_poss = [str(x) for x in (base.get("possessions") or [])]
    items_added = [x for x in _now_poss if x not in _base_poss]
    # 直接拿取免检：take_intent 本轮成功落地的物品 → 视为已落库（covered_by=direct_take），
    # 不再进入 item 状态类冲突；未命中的新增物品照旧要求 check（不误免）。
    _dt_covered = _direct_take_covered(state, r, items_added)
    items_uncovered = [x for x in items_added if str(x) not in _dt_covered]
    # 正文声称检测用「名字面」：AI 叙事里是物品名，不是 entity_id。
    _now_names = inventory.names(state, pc) if pc is not None else []

    _checks = list(checks) if checks is not None else _checks_this_round(state, r)
    cats = _cats(_checks)

    text = str(round_text or "")
    # 正文声称检测：只产出 unreconciled 证据；不参与数额/冲突/结算。
    hp_hits = detect_hits(text, HP_WORDS)
    sem_hits = semantic_hits(text)
    san_hits = detect_hits(text, SAN_WORDS)
    item_hits = item_claim_hits(text, _now_names)
    item_claims = [{"object": h["object"], "verb": h["word"],
                    "sentence": h["sentence"]} for h in item_hits]

    # 工具台账 = 已落库事实（含 KP 对账轮追加的白名单工具）。唯一路径，无开关。
    # dropped = 对账轮无叙事依据被丢弃的调用明细（有叙事才有状态；这里只留痕）。
    _tool_changes = _kp_reconcile.collect_changes(tool_log, dropped=dropped)
    _tool_hp = bool((_tool_changes or {}).get("hp_calls"))
    _tool_items = bool((_tool_changes or {}).get("item_calls"))

    conflicts: list[dict] = []
    unreconciled: list[dict] = []
    # ---- 正文声称 → 只标 unreconciled（不扣不加、不弹骰、不暂存）----
    if (hp_hits or sem_hits) and not _tool_hp and d_hp >= 0:
        _row = {"type": C_HP_TEXT, "unreconciled": True,
                "reason": "text_claim_no_hp_tool", "d_hp": d_hp,
                "evidence": [h["word"] for h in hp_hits[:3]],
                "sentences": [h["sentence"] for h in (hp_hits or sem_hits)[:2]]}
        if sem_hits:
            _row["semantic"] = True
            _row["semantic_evidence"] = [h["match"] for h in sem_hits[:3]]
            _row["semantic_kinds"] = [h["word"] for h in sem_hits[:3]]
        unreconciled.append(_row)
    if san_hits and d_san >= 0:
        unreconciled.append({"type": C_SAN_TEXT, "unreconciled": True,
                             "reason": "text_claim_no_san_tool", "d_san": d_san,
                             "evidence": [h["word"] for h in san_hits[:3]],
                             "sentences": [h["sentence"] for h in san_hits[:2]]})
    if item_hits and not _tool_items and not items_added:
        unreconciled.append({"type": C_ITEM_TEXT, "unreconciled": True,
                             "reason": "text_claim_no_item_tool",
                             "items": [h["object"] for h in item_hits[:5]],
                             "evidence": [h["word"] for h in item_hits[:3]],
                             "sentences": [h["sentence"] for h in item_hits[:2]]})
    # 属性门禁类别（与 coc.attr_gate 同源：category 常量就在那边）
    _HP_OK = {"combat", "physical", "heal"}
    _SAN_OK = {"san"}
    _ITEM_OK = {"search", "steal", "combat", "luck"}
    try:
        from coc import attr_gate as _ag
        _HP_OK, _SAN_OK, _ITEM_OK = set(_ag.HP_ALLOWED), set(_ag.SAN_ALLOWED), set(_ag.ITEM_ALLOWED)
    except Exception:
        pass
    # ---- 状态类冲突：变动不是由工具参数覆盖的，且本轮没有类型匹配检定 ----
    if d_hp < 0 and not (cats & _HP_OK) and not _tool_hp:
        conflicts.append({"type": C_HP_RULE, "d_hp": d_hp, "cats": sorted(cats)})
    if d_san < 0 and not (cats & _SAN_OK):
        conflicts.append({"type": C_SAN_RULE, "d_san": d_san, "cats": sorted(cats)})
    if items_uncovered and not (cats & _ITEM_OK) and not _tool_items:
        conflicts.append({"type": C_ITEM_RULE, "items": items_uncovered[:5]})

    kind = ""
    for _ct, _k in ((C_HP_TEXT, "hp"), (C_HP_RULE, "hp"),
                    (C_SAN_TEXT, "san"), (C_SAN_RULE, "san"),
                    (C_ITEM_TEXT, "item"), (C_ITEM_RULE, "item")):
        if any(x.get("type") == _ct for x in conflicts):
            kind = _k
            break

    fmt_hits = _format_hits(text)
    _pend = pending if isinstance(pending, dict) and pending.get("request_id") else None
    if _pend is None:
        try:
            from coc import dice_offer
            _pend = dice_offer.pending(state)
        except Exception:
            _pend = None

    # 数额只来自工具台账（已落库）；无工具 = 0，不扣不加。没有正文数字推断。
    _hp_net = int((_tool_changes or {}).get("hp_net") or 0)
    _heal_amount = _hp_net if _hp_net > 0 else 0

    recon = {
        "enabled": True, "round": r,
        "commit": not conflicts,
        "conflicts": conflicts,
        "conflict_types": [x.get("type") for x in conflicts],
        "state_text_conflict": any(x.get("type") in TEXT_TYPES for x in conflicts),
        "attr_uncovered": any(x.get("type") in RULE_TYPES for x in conflicts),
        "need_check": kind,
        "kind": kind,
        "hp_change": d_hp, "san_change": d_san,
        "items_added": items_added, "item_claims": item_claims,
        "items_uncovered": items_uncovered,
        "direct_takes": [
            {"item_id": iid,
             "target": str((rec or {}).get("target") or ""),
             "event_id": str((rec or {}).get("event_id") or ""),
             "covered_by": "direct_take"}
            for iid, rec in _dt_covered.items()
        ],
        "hp_hits": [h["word"] for h in hp_hits[:5]],
        "semantic_hits": [h["match"] for h in sem_hits[:5]],
        "semantic_kinds": [h["word"] for h in sem_hits[:5]],
        "checks": _checks, "check_cats": sorted(cats),
        "pending_request_id": (_pend or {}).get("request_id", ""),
        "format_residual": fmt_hits[:5], "format_ok": not fmt_hits,
        "person": person_check(text),
        "out_of_bounds": out_of_bounds(state),
        "text_len": len(text),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        # 对账轮是唯一路径，这些字段恒定存在。
        "kp_reconcile": True,
        "unreconciled": unreconciled,
        "unreconciled_types": [x.get("type") for x in unreconciled],
        "amount_source": "kp_tool",
        "heal_amount": _heal_amount,
        "hp_tool_delta": _hp_net,
        "tool_changes": {
            "hp_calls": int((_tool_changes or {}).get("hp_calls") or 0),
            "hp_net": _hp_net,
            "item_calls": int((_tool_changes or {}).get("item_calls") or 0),
            "items": list((_tool_changes or {}).get("items") or []),
            "time_calls": int((_tool_changes or {}).get("time_calls") or 0),
            # 叙事依据：被丢弃（state_without_narrative）的调用与原因。
            "dropped": list((_tool_changes or {}).get("dropped") or []),
            "dropped_count": int((_tool_changes or {}).get("dropped_count") or 0),
            "dropped_reasons": list((_tool_changes or {}).get("dropped_reasons") or []),
        },
    }
    if trace is not None:
        trace("strict_commit", "reconcile",
              f"round={r} 冲突={len(conflicts)} 类型={recon['conflict_types']} "
              f"HP{d_hp:+d}/SAN{d_san:+d}/物品+{len(items_added)} "
              f"直接拿取免检={len(_dt_covered)} "
              f"工具HP{_hp_net:+d}({int((_tool_changes or {}).get('hp_calls') or 0)}) "
              f"工具物品+{len((_tool_changes or {}).get('items') or [])} "
              f"叙事依据缺={int((_tool_changes or {}).get('dropped_count') or 0)} "
              f"未对账={len(unreconciled)} 语义={len(sem_hits)} "
              f"物品声称={len(item_hits)} 格式残留={len(fmt_hits)} 正文{len(text)}字")
    return recon


# ============================================================
# 冲突 → 弹骰
# ============================================================
def request_check(state, rules, recon, *, pending=None, trace=None) -> dict | None:
    """冲突时确保有一颗「等玩家掷」的骰子：复用本轮的 pending，没有就按类型弹。"""
    if not enabled():
        return None
    _pend = pending if isinstance(pending, dict) and pending.get("request_id") else None
    if _pend is not None and _pend.get("status") == "awaiting_player_roll":
        return _pend
    try:
        from coc import dice_offer
        _pend = dice_offer.pending(state)
    except Exception:
        _pend = None
    if _pend is not None:
        return _pend        # 本轮已有等掷的骰子：复用（不重复弹）
    kind = str((recon or {}).get("kind") or "hp")
    skill = CHECK_SKILL.get(kind, "闪避")
    reason = CHECK_REASON.get(kind, CHECK_REASON["hp"])
    try:
        from coc import dice_offer
        rec = dice_offer.open_pending(
            state, rules, skill=skill, difficulty="常规", count=1,
            reason=reason, source=CHECK_SOURCE, resume_hint=CHECK_RESUME_HINT)
    except Exception as e:      # 弹骰失败不扣留正文（调用方按「无法对账」提交并留痕）
        if trace is not None:
            trace("strict_commit", "check_failed",
                  f"冲突弹骰失败：{type(e).__name__}: {e}（round={(recon or {}).get('round')}）")
        return None
    if not isinstance(rec, dict) or rec.get("status") != "awaiting_player_roll":
        if trace is not None:
            trace("strict_commit", "check_failed", f"冲突弹骰落档失败：{rec}")
        return None
    if trace is not None:
        trace("strict_commit", "check_request",
              f"冲突 → 弹骰 {skill}/常规×1（kind={kind} rid={rec.get('request_id')}）")
    return rec


# ============================================================
# draft（暂存 / 读取 / 作废）
# ============================================================
def _slim_tool_log(tool_log) -> list:
    out = []
    for t in (tool_log or [])[-12:]:
        if not isinstance(t, dict):
            continue
        rec = {"name": t.get("name"), "args": t.get("args")}
        res = t.get("result")
        if isinstance(res, (dict, list)):
            try:
                rec["result"] = json.loads(json.dumps(res, ensure_ascii=False))
            except Exception:
                rec["result"] = str(res)[:500]
        else:
            rec["result"] = str(res)[:500]
        out.append(rec)
    return out


def stash(state, *, round_no, player_input, text, recon, request_id,
          tool_log=None, raw_text=None, guard_delta=None, trace=None) -> dict:
    """暂存 draft（随 state 快照落档 → 断线/刷新可恢复；文本不进 history/display）。

    `text` = **守卫改写后的最终正文**（真正要上屏的那份）。
    `raw_text` = 对账所依据的**原始草稿**（对账提前到守卫之前）。
    两者都留档：draft.raw_text 让「对账看的是哪份文本」可审计。
    """
    _raw = str(raw_text if raw_text is not None else text or "")
    rec = {
        "round": _round_no(state, round_no),
        "player_input": str(player_input or ""),
        "text": str(text or ""),
        "raw_text": _raw[:6000],
        "raw_text_len": len(_raw),
        "final_text_len": len(str(text or "")),
        "guard_delta": int(guard_delta if guard_delta is not None
                           else len(str(text or "")) - len(_raw)),
        "kind": str((recon or {}).get("kind") or ""),
        "request_id": str(request_id or ""),
        "conflicts": (recon or {}).get("conflicts") or [],
        "conflict_types": (recon or {}).get("conflict_types") or [],
        "items": [str(x.get("object") or "") for x in ((recon or {}).get("item_claims") or [])],
        # 不从正文推断数额；新 draft 不带 damage_amount/san_amount。
        # 旧版 draft（升级前落档）仍可能带这两个键，settle 的旧路径按缺省 1 兼容。
        "tool_log": _slim_tool_log(tool_log),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _set(state, DRAFT_KEY, rec)
    note_record(state, {"event": "stash", "round": rec["round"],
                        "conflict_types": rec["conflict_types"],
                        "request_id": rec["request_id"],
                        "raw_text_len": rec["raw_text_len"],
                        "final_text_len": rec["final_text_len"],
                        "guard_delta": rec["guard_delta"],
                        "text_len": len(rec["text"]),
                        "at": rec["created_at"]})
    if trace is not None:
        trace("strict_commit", "stash",
              f"draft 暂存 round={rec['round']} 冲突={rec['conflict_types']} "
              f"rid={rec['request_id']} 正文{len(rec['text'])}字"
              f"（原始草稿{rec['raw_text_len']}字 / 守卫改写{rec['guard_delta']:+d}）未提交")
    return rec


def draft(state) -> dict | None:
    rec = _get(state, DRAFT_KEY, None)
    return dict(rec) if isinstance(rec, dict) and rec.get("text") is not None else None


def take_draft(state) -> dict | None:
    rec = draft(state)
    _set(state, DRAFT_KEY, None)
    return rec


def drop_draft(state, *, reason="", trace=None) -> dict | None:
    rec = draft(state)
    _set(state, DRAFT_KEY, None)
    if rec is not None:
        note_record(state, {"event": "drop_draft", "round": rec.get("round"),
                            "reason": str(reason or "")[:80],
                            "request_id": rec.get("request_id"),
                            "text_len": len(rec.get("text") or ""),
                            "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        if trace is not None:
            trace("strict_commit", "drop_draft",
                  f"draft 作废（{reason or '未说明'}）round={rec.get('round')} "
                  f"rid={rec.get('request_id')} {len(rec.get('text') or '')}字")
    return rec


def drop_stale(state, *, pending=None, trace=None) -> dict | None:
    """新轮开始：旧 draft 已无对应 pending（玩家放弃掷骰/直接说下一句）→ 作废。"""
    rec = draft(state)
    if rec is None:
        return None
    _pend = pending if isinstance(pending, dict) else None
    if _pend is not None and str(_pend.get("request_id")) == str(rec.get("request_id")):
        return None       # pending 还在 = 等玩家掷（不该走到新轮，防御）
    return drop_draft(state, reason="stale_new_round", trace=trace)


# ============================================================
# 结算（骰点结果注入轮；不调主 LLM 写新叙事）
# ============================================================
def _apply_hp(state, rules, amount: int, trace=None, source="strict_commit",
              round_no=None) -> dict:
    """骰点结算扣 HP：改调统一写入口 ``coc.hp_change.resource_change``。


    · ``delta = -max(0, amount)``、``source="settlement"``、
      ``cause="settlement"``、``evidence=None``：结算伤害由骰点/规则定损，
      不来自草稿正文，天然没有「本轮证据原句」；facade/apply 对此来源不要求
      举证、不落 ``injury_claims``（不是举证事件）；
    · 写仍只经同一个 HP owner：``rules`` 非 None → apply 只调
      ``rules.set_hp(pc, new)``；``rules=None`` → apply 直写（test-only）。
      HP 写入 / 幂等标记由 apply 在**一个事务**内完成；本函数不另开事务、
      不做半写兜底；
    · 返回 ``{"hp": 实际变动(int，<=0), "event_saved": bool}``；失败位保留
      ``error`` 原文（apply 的 ``ok=False`` 原文 / 异常 ``Type: msg``）；
    · **失败降级**：写面失败只留 trace 并返回 ``hp=0``，不炸整轮、**不回退
      旧直写**（回退直写等于给 HP owner 开旁路）；世界事件账写失败 →
      ``event_saved=False`` + trace（两套事实面不一致必须可查）。
    """
    pc = _pc(state)
    if pc is None:
        return {"hp": 0}
    c = _core(pc)
    cur = int(c.get("hp", 0) or 0)
    new = max(0, cur - max(0, int(amount)))
    if new == cur:
        return {"hp": 0}
    delta = new - cur
    try:
        # 惰性 import：开关法同姿势——本模块 import 不依赖 hp_change，
        # 删掉 hp_change 只是调用点降级到 settle_error，不影响其余路径。
        from coc import hp_change
        applied = hp_change.resource_change(
            state, "hp", delta, cause="settlement", source="settlement",
            evidence=None, round_no=round_no, rules=rules)
    except Exception as e:      # 状态写入失败不炸整轮（留痕，正文照旧提交）
        if trace is not None:
            trace("strict_commit", "settle_error",
                  f"HP 写入失败（{source}）：{type(e).__name__}: {e}")
        return {"hp": 0, "error": f"{type(e).__name__}: {e}"}
    if not applied.get("ok"):
        # apply 已自行回滚（零写入）；失败原文不改造、不翻译。
        reason = str(applied.get("reason") or "")
        if trace is not None:
            trace("strict_commit", "settle_error",
                  f"HP 事件未应用（{source}）：{reason}")
        return {"hp": 0, "error": f"HP 事件未应用：{reason}",
                "event_id": str(applied.get("event_id") or "")}
    # 回读真实 HP：apply 按 0..hp_max clamp，返回的 hp 必须是**实际变动**
    # （不拿本地推算冒充写面结果；回读失败按本地推算，不炸整轮）。
    try:
        after = int(_core(state.get_entity(pc["id"]) or pc).get("hp", new) or 0)
    except Exception:      # noqa: BLE001 - 只读回读失败不炸整轮
        after = new
    if after == cur:
        # apply 报 ok 但状态未变（clamp 到同值）：不补世界事件、不假报变动。
        return {"hp": 0}
    event_saved = True
    try:
        state.append_event(actor=str(c.get("name") or "玩家"), target="自身",
                           action="HP变动", detail=f"{cur}→{after}（严格提交·骰点结算）")
    except Exception as e:
        # HP 已结算而事件账缺行 → 失败位
        # 进返回 dict + trace（不再 pass；两套事实面不一致必须可查）。
        event_saved = False
        if trace is not None:
            trace("strict_commit", "event_persist_failed",
                  f"HP 事件账写入失败：{type(e).__name__}: {e}")
    if trace is not None:
        trace("strict_commit", "settle_hp", f"骰点结算 HP {cur}→{after}（-{cur - after}）")
    return {"hp": after - cur, "event_saved": bool(event_saved)}


def _apply_san(state, rules, amount: int, trace=None, source="strict_commit",
               round_no=None) -> dict:
    """骰点结算扣 SAN：改调统一写入口 ``coc.hp_change.resource_change("san")``。


    · ``delta = -max(0, amount)``、``source="settlement"``、
      ``cause="settlement"``、``evidence=None``：结算损失由骰点/规则定损，
      不来自草稿正文，没有「本轮证据原句」（SAN 事件本就不写 evidence）；
    · 写仍只经同一个 SAN owner：apply 在一个事务内只调
      ``rules.set_san(pc, new)``；``rules=None`` → apply 直接 ``no_rules``
      拒绝（零写入，**无直写旁路**）；本函数不另开事务、不做半写兜底；
    · 返回 ``{"san": 实际变动(int，<=0), "event_saved": bool}``；失败位保留
      ``error`` 原文（apply 的 ``ok=False`` 原文 / 异常 ``Type: msg``）；
    · **失败降级**：写面失败只留 trace 并返回 ``san=0``，不炸整轮、**不回退
      旧直写**（回退直写等于给 SAN owner 开旁路）；世界事件账写失败 →
      ``event_saved=False`` + trace（两套事实面不一致必须可查）。
    """
    pc = _pc(state)
    if pc is None:
        return {"san": 0}
    c = _core(pc)
    cur = int(c.get("san", 0) or 0)
    new = max(0, cur - max(0, int(amount)))
    if new == cur:
        return {"san": 0}
    delta = new - cur
    try:
        # 惰性 import：开关法同姿势——本模块 import 不依赖 hp_change，
        # 删掉 hp_change 只是调用点降级到 settle_error，不影响其余路径。
        from coc import hp_change
        applied = hp_change.resource_change(
            state, "san", delta, cause="settlement", source="settlement",
            evidence=None, round_no=round_no, rules=rules)
    except Exception as e:      # 状态写入失败不炸整轮（留痕，正文照旧提交）
        if trace is not None:
            trace("strict_commit", "settle_error",
                  f"SAN 写入失败（{source}）：{type(e).__name__}: {e}")
        return {"san": 0, "error": f"{type(e).__name__}: {e}"}
    if not applied.get("ok"):
        # apply 已自行回滚（零写入）；失败原文不改造、不翻译。
        reason = str(applied.get("reason") or "")
        if trace is not None:
            trace("strict_commit", "settle_error",
                  f"SAN 事件未应用（{source}）：{reason}")
        return {"san": 0, "error": f"SAN 事件未应用：{reason}",
                "event_id": str(applied.get("event_id") or "")}
    # 回读真实 SAN：apply 按 0..san_max clamp，返回的 san 必须是**实际变动**
    # （不拿本地推算冒充写面结果；回读失败按本地推算，不炸整轮）。
    try:
        after = int(_core(state.get_entity(pc["id"]) or pc).get("san", new) or 0)
    except Exception:      # noqa: BLE001 - 只读回读失败不炸整轮
        after = new
    if after == cur:
        # apply 报 ok 但状态未变（clamp 到同值）：不补世界事件、不假报变动。
        return {"san": 0}
    event_saved = True
    try:
        state.append_event(actor=str(c.get("name") or "玩家"), target="自身",
                           action="理智损失", detail=f"SAN {cur}→{after}（严格提交·骰点结算）")
    except Exception as e:
        # SAN 已结算而事件账缺行 → 失败位
        # 进返回 dict + trace（不再 pass；两套事实面不一致必须可查）。
        event_saved = False
        if trace is not None:
            trace("strict_commit", "event_persist_failed",
                  f"SAN 事件账写入失败：{type(e).__name__}: {e}")
    if trace is not None:
        trace("strict_commit", "settle_san", f"骰点结算 SAN {cur}→{after}（-{cur - after}）")
    return {"san": after - cur, "event_saved": bool(event_saved)}


def _apply_item(state, item: str, trace=None) -> dict:
    pc = _pc(state)
    if pc is None or not item:
        return {"item": ""}
    # 物品栏 entity_id：结算入口拿到的是正文里的物品名；先按显示名判
    # 幂等，再「确保 item 实体 → 写实体 ID」（写入只经 inventory）。
    if item in inventory.names(state, pc):
        return {"item": item, "added": False}
    try:
        # 入栏 + 转 holder 同事务：ensure_owned 或归属写入任一失败 → 整笔回滚，
        # 不落半写（物品栏有 ID 却仍挂场景归属）。
        with state.transaction():
            _eid, _created, added = inventory.ensure_owned(
                state, pc, item, brief="骰点结算", source="strict_commit")
            # 入栏后归属=holder（PC 随身），场景坐标由唯一写者按唯一所属清空。
            # 复用已登记的归属写者（trunk_tools 内部只经
            # entity_model.set_placement），与 trunk/acquire 同口径。
            from coc import trunk_tools as _trunk_tools
            _trunk_tools._claim_item_owner(state, str(pc.get("id") or ""), _eid)
    except Exception as e:
        if trace is not None:
            trace("strict_commit", "settle_error", f"物品写入失败：{type(e).__name__}: {e}")
        return {"item": item, "added": False}
    if not added:
        return {"item": item, "added": False}
    if trace is not None:
        trace("strict_commit", "settle_item", f"骰点结算物品入栏：{item}")
    return {"item": item, "added": True}


def repair_messages(text: str, resolved: dict, kind: str) -> list[dict]:
    if kind == "item":
        what = "拿到物品"
        why = "失败了——角色没有真的拿到它"
        fix = "空手/没有拿到"
    elif kind == "san":
        what = "理智损失"
        why = "成功了——角色没有损失理智"
        fix = "勉强稳住心神/没有真的损失理智"
    else:
        what = "受伤/掉血"
        why = "成功了——角色没有受到这类伤害"
        fix = "避开了/没有真的受伤"
    user = REPAIR_USER.format(
        skill=str(resolved.get("skill") or ""), roll=resolved.get("roll"),
        target=resolved.get("target"), level=str(resolved.get("level") or ""),
        outcome="成功" if resolved.get("success") else "失败",
        what=what, why=why, fix=fix, text=str(text or ""))
    return [{"role": "system", "content": REPAIR_SYSTEM},
            {"role": "user", "content": user}]


async def _call_repair(messages: list[dict]) -> str:
    """修补请求：实例取 `_llm_now()`（scope 优先，无 scope 回退 bind_llm 全局）。"""
    _llm = _llm_now()
    if _llm is None:
        raise RuntimeError("strict_commit: 未绑定 llm（coc/assembly 应注入同一实例）")
    raw = ""
    async for ev in _llm.stream_chat(messages, None,
                                     temperature=REPAIR_TEMPERATURE,
                                     max_tokens=REPAIR_MAX_TOKENS,
                                     allow_empty=True):
        if ev.get("type") == "delta":
            raw += ev.get("text") or ""
        elif ev.get("type") == "stream_reset":
            raw = ""
    return raw


async def _repair_draft(text: str, resolved: dict, kind: str, trace=None) -> str | None:
    """一次最小改写（按骰点结果）；不可用 → None（调用方回退为「状态跟正文」）。"""
    msgs = repair_messages(text, resolved, kind)
    call = _REPAIRER or _call_repair
    try:
        raw = await asyncio.wait_for(call(msgs), timeout=REPAIR_TIMEOUT)
    except Exception as e:
        if trace is not None:
            trace("strict_commit", "repair_failed", f"修补请求失败：{type(e).__name__}: {e}")
        return None
    out = str(raw or "").strip()
    if out.startswith("```"):
        out = re.sub(r"^```[a-zA-Z]*\s*", "", out)
        out = re.sub(r"\s*```\s*$", "", out).strip()
    if not out:
        if trace is not None:
            trace("strict_commit", "repair_failed", "修补产物为空")
        return None
    _lo = max(20, int(len(text or "") * _REPAIR_MIN_RATIO))
    _hi = max(_lo + 1, int(len(text or "") * _REPAIR_MAX_RATIO))
    if not (_lo <= len(out) <= _hi):
        if trace is not None:
            trace("strict_commit", "repair_failed",
                  f"修补产物长度离谱（{len(out)} 字，原 {len(text or '')} 字）")
        return None
    return out


async def settle(state, rules, resolved: dict, draft_rec: dict, *, trace=None) -> dict:
    """结算：按骰点结果落状态，必要时修补正文；返回最终正文。

    返回 {"text", "kind", "success", "applied", "patch", "resolved"}。
    """
    rec = dict(draft_rec or {})
    kind = str(rec.get("kind") or "")
    success = bool((resolved or {}).get("success"))
    text = str(rec.get("text") or "")
    _types = set(str(x) for x in (rec.get("conflict_types") or []))
    # 「正文声称受伤/损失」才算需要按结果对齐文本；纯「状态变了没检定」
    # （*_state_no_check）是**事后补检定**：状态已按正文落地，成功/失败都保留
    # （回滚会让正文重新与状态分叉——严格提交优先消灭的正是这种分叉）。
    # 旧版 draft 兼容：旧的 `*_text_no_state` draft 可能带当时由正文推断出的
    # damage_amount/san_amount；这里只读旧档字段（缺省 1），不再有任何正文推断
    # 函数参与。新对账不会生成这类 draft。
    _text_claim = bool(_types & set(TEXT_TYPES))
    applied: dict = {}
    patch: dict | None = None
    if not _text_claim:
        note_record(state, {"event": "settle_keep", "round": rec.get("round"),
                            "kind": kind, "success": success,
                            "conflict_types": list(_types),
                            "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        if trace is not None:
            trace("strict_commit", "settle_keep",
                  f"事后补检定：状态保留（kind={kind} success={success} "
                  f"冲突={sorted(_types)} round={rec.get('round')}）")
        return {"kind": kind, "success": success, "text": text, "applied": applied,
                "patch": {"mode": "keep_state_retro_check"},
                "resolved": {k: (resolved or {}).get(k) for k in
                             ("request_id", "skill", "difficulty", "count", "target",
                              "base_skill", "roll", "level", "success", "summary")},
                "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    if kind == "hp":
        if success:
            fixed = await _repair_draft(text, resolved or {}, "hp", trace=trace)
            if fixed is not None:
                patch = {"mode": "llm", "before_len": len(text), "after_len": len(fixed)}
                text = fixed
            else:
                applied.update(_apply_hp(state, rules, int(rec.get("damage_amount") or 1),
                                         trace=trace, source="strict_commit_fallback",
                                         round_no=rec.get("round")))
                patch = {"mode": "fallback_state_follows_text",
                         "hp": applied.get("hp", 0)}
        else:
            applied.update(_apply_hp(state, rules, int(rec.get("damage_amount") or 1),
                                     trace=trace, round_no=rec.get("round")))
    elif kind == "san":
        if success:
            fixed = await _repair_draft(text, resolved or {}, "san", trace=trace)
            if fixed is not None:
                patch = {"mode": "llm", "before_len": len(text), "after_len": len(fixed)}
                text = fixed
            else:
                applied.update(_apply_san(state, rules, int(rec.get("san_amount") or 1),
                                          trace=trace, source="strict_commit_fallback",
                                          round_no=rec.get("round")))
                patch = {"mode": "fallback_state_follows_text",
                         "san": applied.get("san", 0)}
        else:
            applied.update(_apply_san(state, rules, int(rec.get("san_amount") or 1),
                                      trace=trace, round_no=rec.get("round")))
    elif kind == "item":
        _items = [str(x) for x in (rec.get("items") or [])]
        if success and _items:
            # 多件物品全部入栏（不再只 [_items[0]]）
            _added_any = False
            for _it in _items:
                _r = _apply_item(state, _it, trace=trace)
                applied.update(_r)
                _added_any = _added_any or bool(_r.get("added"))
            applied["added"] = _added_any
            if len(_items) > 1:
                applied["items"] = _items
        elif not success:
            fixed = await _repair_draft(text, resolved or {}, "item", trace=trace)
            if fixed is not None:
                patch = {"mode": "llm", "before_len": len(text), "after_len": len(fixed)}
                text = fixed
            else:
                _added_any = False
                for _it in (_items or [""]):
                    _r = _apply_item(state, _it, trace=trace)
                    applied.update(_r)
                    _added_any = _added_any or bool(_r.get("added"))
                if _items:
                    applied["added"] = _added_any
                if len(_items) > 1:
                    applied["items"] = _items
                patch = {"mode": "fallback_state_follows_text"}
    # 主 kind 只结算首选一种冲突（正文修补也按首选 kind），
    # 同轮其余冲突不能丢；这里按「状态跟正文」回退语义把其余类型全量落地：
    #   · *_text_no_state：正文声称但状态没变 → 按正文数额补扣（HP/SAN）；
    #   · *_state_no_check：生成期状态已落地（事后补检定，见 settle_keep）→ 不二次扣减，
    #     只记 kept，避免同一次损失扣两遍；
    #   · ITEM：行内 items 全部入栏（不复用主分支，避免把修补掉的物品再加回来）。
    _secondary: list[dict] = []
    for _row in (rec.get("conflicts") or []):
        if not isinstance(_row, dict):
            continue
        _t = str(_row.get("type") or "")
        if _t in (C_HP_TEXT, C_HP_RULE):
            if kind == "hp":
                continue                      # 主分支已结算
            _d = int(_row.get("d_hp") or 0)
            if _t == C_HP_RULE:
                _secondary.append({"type": _t, "hp": 0, "kept": _d})
                continue
            _amt = abs(_d) or int(rec.get("damage_amount") or 1)
            _r = _apply_hp(state, rules, _amt, trace=trace,
                           source="strict_commit_secondary",
                           round_no=rec.get("round"))
            _secondary.append({"type": _t, "hp": int(_r.get("hp", 0) or 0)})
        elif _t in (C_SAN_TEXT, C_SAN_RULE):
            if kind == "san":
                continue
            _d = int(_row.get("d_san") or 0)
            if _t == C_SAN_RULE:
                _secondary.append({"type": _t, "san": 0, "kept": _d})
                continue
            _amt = abs(_d) or int(rec.get("san_amount") or 1)
            _r = _apply_san(state, rules, _amt, trace=trace,
                            source="strict_commit_secondary",
                            round_no=rec.get("round"))
            _secondary.append({"type": _t, "san": int(_r.get("san", 0) or 0)})
        elif _t in (C_ITEM_TEXT, C_ITEM_RULE):
            if kind == "item":
                continue                      # 主分支已按全部 items 入栏
            _its = [str(x) for x in (_row.get("items") or rec.get("items") or [])]
            _added = []
            for _it in _its:
                _r = _apply_item(state, _it, trace=trace)
                if _r.get("added"):
                    _added.append(_it)
            _secondary.append({"type": _t, "items": _its, "added": _added})
    if _secondary:
        applied["secondary"] = _secondary
        if trace is not None:
            _ty = ",".join(str(x.get("type") or "") for x in _secondary)
            trace("strict_commit", "settle_multi",
                  f"其余冲突全量结算 round={rec.get('round')} 主kind={kind} "
                  f"数量={len(_secondary)} 类型=[{_ty}]")
    res = {
        "kind": kind, "success": success, "text": text, "applied": applied,
        "patch": patch,
        "resolved": {k: (resolved or {}).get(k) for k in
                     ("request_id", "skill", "difficulty", "count", "target",
                      "base_skill", "roll", "level", "success", "summary")},
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    note_record(state, {"event": "settle", "round": rec.get("round"),
                        "kind": kind, "success": success,
                        "applied": applied, "patch": patch,
                        "text_len": len(text), "at": res["at"]})
    if trace is not None:
        trace("strict_commit", "settle",
              f"骰点结算 round={rec.get('round')} kind={kind} success={success} "
              f"applied={applied} patch={((patch or {}).get('mode') or 'none')} "
              f"正文{len(text)}字")
    return res


# ============================================================
# 观测面（记录 / 快照；纯写/纯读）
# ============================================================
def note_record(state, rec: dict) -> None:
    log = list(_get(state, RECORD_KEY, []) or [])
    log.append(dict(rec))
    _set(state, RECORD_KEY, log[-KEEP_RECORDS:])


def note_commit(state, recon: dict, text: str, *, forced: bool = False,
                raw_text=None, trace=None) -> None:
    _raw = str(raw_text if raw_text is not None else text or "")
    _rec = {"event": "commit", "round": (recon or {}).get("round"),
            "conflict_types": (recon or {}).get("conflict_types") or [],
            "forced": bool(forced), "text_len": len(text or ""),
            "raw_text_len": len(_raw),
            "guard_delta": len(str(text or "")) - len(_raw),
            "format_ok": (recon or {}).get("format_ok"),
            "person_ok": ((recon or {}).get("person") or {}).get("ok"),
            "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    # reconcile 恒定带 unreconciled/amount_source（唯一路径）。
    if isinstance(recon, dict) and "unreconciled" in recon:
        _rec["unreconciled"] = list(recon.get("unreconciled") or [])
        _rec["unreconciled_types"] = list(recon.get("unreconciled_types") or [])
        _rec["amount_source"] = recon.get("amount_source")
    note_record(state, _rec)
    if trace is not None and forced:
        trace("strict_commit", "commit_forced",
              f"无法对账仍提交（forced）round={(recon or {}).get('round')} "
              f"正文{len(text or '')}字")


def note_guard_delta(state, round_no, raw_text: str, final_text: str,
                     recon: dict | None = None, trace=None) -> None:
    """守卫改写留痕：对账看原始草稿，上屏/存档看守卫最终文本。"""
    _r, _f = str(raw_text or ""), str(final_text or "")
    if _r == _f:
        return
    note_record(state, {"event": "guard_rewrite", "round": _round_no(state, round_no),
                        "raw_text_len": len(_r), "final_text_len": len(_f),
                        "delta": len(_f) - len(_r),
                        "conflict_types": ((recon or {}).get("conflict_types") or []),
                        "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    if trace is not None:
        trace("strict_commit", "guard_rewrite",
              f"守卫改写 round={_round_no(state, round_no)} "
              f"{len(_r)}→{len(_f)} 字（对账=原始草稿，上屏=最终文本）")


def snapshot(state, round_no=None) -> dict:
    """观测（统计/单测用；纯读）。"""
    r = _round_no(state, round_no)
    _recs = [x for x in (_get(state, RECORD_KEY, []) or [])
             if int((x or {}).get("round", -1) or -1) == r]
    _d = draft(state)
    return {
        "round": r, "enabled": enabled(),
        "baseline": _get(state, BASE_KEY, None),
        "draft": ({"round": _d.get("round"), "kind": _d.get("kind"),
                   "request_id": _d.get("request_id"),
                   "text_len": len(_d.get("text") or ""),
                   "raw_text_len": _d.get("raw_text_len"),
                   "guard_delta": _d.get("guard_delta"),
                   "items": _d.get("items") or [],
                   "conflict_types": _d.get("conflict_types") or []}
                  if _d else None),
        "records": _recs,
    }
