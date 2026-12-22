# -*- coding: utf-8 -*-
"""COC 骰子物理化 · 本轮结束版

定位
----
把“检定”做成世界内动作：KP 不自己掷骰，而是**把骰子交给玩家**。
第一段交棒在两种协议下同义：
  · 标记协议（缺省）——KP 在正文写完后另起一行
    用 OOC 通道写 `//骰子给你`（全/半角斜线、前后空白均可）；引擎流式扫描命中
    即截断（标记及之后不写 history/不进 display/不推客户端），本轮结束，再发
    **第二段独立请求**只问 JSON 参数（skill/difficulty/count/reason，
    temperature=0、max_tokens=120）。裸标记 `骰子给你` 保留兼容识别
    （trace 记形态=LEGACY），便于回退与漏网截断。
  · 工具协议（旧，COC_DICE_MARKER=0 回退）——KP 调 `coc__offer_dice`。
  · 回检协议（COC_DICE_RECHECK=1）——第一轮主 KP
    写**完整草稿**（不要求标记、不中途截断、也不要求停笔），引擎把整段草稿收在
    缓冲里一个字都不外发；第二轮同模型 temperature=0 只做语义判断
    （ending / result_start_quote / cut_quote / skill / difficulty / count /
    resume_hint）。裁断顺序：result_start_quote 可定位 → 切在**结果段
    第一句的句首**（丢弃结果段及之后）；否则 ending=dice 且 cut_quote 可定位 →
    切在**交棒句句首**（丢弃交棒句及之后）——即“切在结果段之前”，而不是交棒句
    之后；否则不切、原样输出。判断文本不进 history/display；resume_hint 只进
    pending 元数据，禁止写结果走向（提示词约束）。
两种协议之后完全同构：pending 落档 → SSE `check_request`；玩家点骰子 → 前端
`POST /api/check/resolve` → 本模块掷 d100、落 resolved、把骰点结果作为一条
`user` 消息注入 → 引擎自动开下一轮，KP 接着叙事。

第二段参数协议
--------------
system 只给协议：`输出 JSON：{"skill": "...", "difficulty": "常规|困难|极难",
"count": 1-3, "reason": "一句世界内的话"}；不写叙事。`
同模型 temperature=0、max_tokens=120。本模块只提供测量口径
（`inspect_params`）与按测量数据裁定的兜底（`parse_params`），不预设。

与“暂停/await 版”的分野
------------------------
不做 Future、不 await、不阻塞：`coc__offer_dice` 只登记 pending 就返回，本轮由
`Engine.process_round` 在工具跳后收尾（`check_request` + 存档 + `round_end`）。
这样 SSE 流正常结束，客户端不必挂着长连接；客户端体验上“暂停”和“本轮结束”等价。

开关（config.COC_DICE_PAUSE）
-----------------------------
1（缺省）= 交棒：登记 pending，本轮结束，等玩家掷。
0        = 回退：工具退化为**直接掷**（返回与 `coc__check` 同形的
           roll/skill_value/success_level/success/hint），无 pending、无
           check_request、本轮照常续写——即旧行为。回退有效性的单测见
           `scripts/test_dice_roundend.py` D5 组。

落档
----
pending / resolved 存进 `StateStore` 的扩展类型 `dice_check`（`register_type`，
唯一写入路径；随 state snapshot 进存档 → 刷新/重启后 pending 仍在档）。不改
`saves/*.json` 的骨架，不新增文件。

引擎侧协议（`engine/game_loop.py` 只按 duck-type 消费，不 import 本模块；
engine/ 零 coc 实例 import）：
    register(gateway, state_store, rules) -> None
    enabled() -> bool
    offer_result(tool_name, result) -> dict | None      # 工具结果是否“已交棒”
    check_request(record) -> dict                       # SSE check_request 事件
    pending(state_store) -> dict | None
    drop_pending(state_store) -> dict | None            # 玩家放弃 / 新轮开始时作废
    resolved(state_store) -> dict | None
    resolve(state_store, rules, request_id="") -> dict  # 掷骰 + 落 resolved
    injected_text(record) -> str                        # 注入下一轮的 user 消息
    summary_text(record) -> str                         # 玩家可见的一行结果
    replay_payload(record) -> dict                      # 幂等重放（不再开新轮）
"""
from __future__ import annotations

import json
import re
import time
import uuid

from config import TUNABLE  # noqa: E402

# ============================================================
# 常量
# ============================================================
STATE_TYPE = "dice_check"          # StateStore 扩展类型（唯一写入路径）
PENDING_KEY = "pending"
RESOLVED_KEY = "resolved"
HANDOFF_ROUND_KEY = "handoff_round"  # 本回合是否交棒（供 check_trigger 计“有检定”）
TOOL_NAME = "coc__offer_dice"

# 交棒标记：正文写完后另起一行 OOC 通道，
# 固定写 `//骰子给你`（全角 `／／` 同义，前后空白容忍）。流式扫描命中即截断。
MARKER = "//骰子给你"
MARKER_CORE = "骰子给你"
MARKER_LEGACY = MARKER_CORE          # 正文裸标记：保留兼容识别（trace 标 LEGACY）
MARKER_ALL = (MARKER, MARKER_LEGACY)
# 流式 holdback 基础窗口：0 = 普通叙事不扣字；仅当尾部真的是标记前缀
# （`骰`/`骰子`/`骰子给`、`/`/`//`/`／／`、双斜线+空白）时由
# marker_hold_len() 扣住，避免改变既有段级推送时序（test_engine SEG/OT 组）。
MARKER_HOLD = 0
_MARKER_CORE_RE = re.compile(re.escape(MARKER_CORE))
_MARKER_OOC_TAIL_RE = re.compile(r"(?:／／|//)\s*$")

# 第二段参数协议：system 只给协议；temperature=0；max_tokens=120。
PARAM_SYSTEM = ('输出 JSON：{"skill": "...", "difficulty": "常规|困难|极难", '
                '"count": 1-3, "reason": "一句世界内的话"}；不写叙事。')

# ------------------------------------------------------------
# 草稿 + 语义回检裁断（切在结果段之前）
# ------------------------------------------------------------
# 第一轮：主 KP 写**完整草稿**（不要求标记、不中途截断、不要求停笔）——引擎先把整段
# 草稿收在缓冲里，一个字都不上屏（否则裁断要丢的内容已经泄漏到客户端了）。
# 第二轮：同模型 temperature=0，只做语义判断，输出
#   {"ending", "result_start_quote", "cut_quote", "skill", "difficulty", "count",
#    "resume_hint"}。
# 裁断（按顺序，前一条命中就不再往下走）：
#   ① result_start_quote 非空且可定位 → 切在该句**句首**，丢弃结果段及之后；
#   ② 否则 ending=dice 且 cut_quote 非空且可定位 → 切在交棒句**句首**，丢弃交棒句及之后；
#   ③ 否则 ending=normal → 不切，原样输出。
# 切点在句首（保留完整句），不留半句；判断文本不进 history/display。
RECHECK_TEMPERATURE = 0.0
RECHECK_MAX_TOKENS = 400
RECHECK_FIELDS = ("ending", "result_start_quote", "cut_quote", "skill",
                  "difficulty", "count", "resume_hint")
RECHECK_TRIES = 2          # 判断请求失败/JSON 不合法 → 重发一次（与参数协议同纪律）
ENDING_ENUM = ("dice", "normal")
# 回检员的判据：判三件事——
#   ① ending：这一轮是否以“把骰子交给玩家”结束（有明确交棒话=dice，否则 normal）；
#   ② result_start_quote：这一下（本次行动）的结果段第一句；没有结果段 → 空；
#   ③ cut_quote：ending=dice 时那句交棒话；normal → 空。
# 两条摘录必须逐字摘自草稿；resume_hint 只许写“从哪接”，**不许写结果走向**。
RECHECK_SYSTEM = (
    "你是跑团记录的回检员。只做判断，不写叙事、不改写草稿。判三件事：\n"
    "① ending——这一轮草稿是不是以「把骰子交给玩家」结束。\n"
    "  dice：草稿里有一句明确的交棒话，把这一下的成败交给玩家的骰子"
    "（如「该你掷了」「这一下不是我定的」「成败看你的运气」「交给你了」）；\n"
    "  normal：草稿里没有这样的交棒话（模型自己把结果写完、或只是让玩家做选择/"
    "澄清，都算 normal）。\n"
    "  注意：草稿可能先写了结果、后补一句交棒话——那样的 ending 仍然是 dice。\n"
    "② result_start_quote——这一下（本次行动）的结果段第一句的原文摘录。\n"
    "  结果段 = 把这一下写成既成事实的叙述（成/败/得到/没得到/门开了/他信了/"
    "你摸到了）；纯过程、环境、NPC 反应、悬念铺垫都不算结果段。没有结果段 → \"\"。\n"
    "③ cut_quote——ending=dice 时那句交棒话的原文摘录；ending=normal → \"\"。\n"
    "两条摘录都必须逐字摘自草稿原文：不改写、不补字、不缩写、不解释、不加引号。\n"
    "resume_hint：只写「骰点之后从哪个动作/哪句话往下接」"
    "（如「从门后那串脚步声往下接」）；禁止写结果走向——不写成功/失败/得到/"
    "没得到/被抓住/门开了/他信了，也不写「接下来他会…」这类预期。\n"
    "输出 JSON：{\"ending\": \"dice|normal\", \"result_start_quote\": \"…\", "
    "\"cut_quote\": \"…\", \"skill\": \"技能名\", \"difficulty\": \"常规|困难|极难\", "
    "\"count\": 1-3, \"resume_hint\": \"从哪接（不写结果走向）\"}；不写叙事。"
)
RECHECK_USER_HEAD = "【玩家刚才的行动】"
RECHECK_USER_DRAFT = "【KP 草稿全文】"
RECHECK_USER_TAIL = "回检这份草稿，只输出 JSON。"
RECHECK_RETRY_NUDGE = "\n只输出 JSON，不要任何其他文字、不要解释。"
# 句末标点（与段级切分器同源语义：+ 分号不当作句末；英文标点兼容）
_SENTENCE_ENDINGS = ("。", "？", "！", "…", "?", "!")
_QUOTE_HIDDEN = "“”‘’\"'「」『』"    # 归一匹配时忽略的引号（不参与“原文摘录”定位）
_CLOSERS = "”’」』）)》】〕"          # 句末标点后紧跟的收尾符号一并保留
_BRACKET_PAIRS = {"（": "）", "(": ")", "「": "」", "《": "》",
                  "『": "』", "“": "”", "‘": "’", "\"": "\"", "'": "'"}
# 句界扫描只看“真括号”（圆括号/书名号/方头括号…）：括号内的句末标点不算句界；
# 引号内的句末标点**算**句界（引号里的一句也是完整句），切点若留下未闭合引号
# 再由 `cut_before_sentence` 的配平兜底回退。
_SENTENCE_PAREN_PAIRS = {"（": "）", "(": ")", "《": "》", "【": "】", "〔": "〕"}
PARAM_TEMPERATURE = 0.0
PARAM_MAX_TOKENS = 120
PARAM_FIELDS = ("skill", "difficulty", "count", "reason")
DIFFICULTY_ENUM = ("常规", "困难", "极难")

# COC 难度系数：困难=技能值/2，极难=技能值/5（常规=全额）
DIFFICULTY_FACTORS = {"常规": 1, "困难": 2, "极难": 5}
REASON_MAX_CHARS = 120
COUNT_MAX = 3

# 世界内描述（KP 看到的是“把骰子递给玩家”，不是“调用工具”）
OFFER_DESCRIPTION = (
    "把骰子交给玩家（检定）。凡玩家行动成败存疑、需要掷骰时，必须调用本工具："
    "调用后本轮到此结束，引擎把这颗骰子交到玩家手里；玩家掷出后，骰点结果会作为"
    "一条新消息回到你这里，你再接着往下写。成功率、数值判定全由引擎算，你不判定成败。"
    "只口头说「你试试/得靠你的眼力/该你掷了」而不调用本工具，等于这一轮没有掷骰。"
)

OFFER_PARAMETERS = {
    "type": "object",
    "required": ["skill"],
    "properties": {
        "skill": {"type": "string",
                  "description": "技能名或属性名（如 侦查/聆听/说服/潜行/图书馆使用；"
                                 "属性如 幸运/力量/敏捷，引擎自动读角色卡属性值）"},
        "difficulty": {"type": "string", "enum": ["常规", "困难", "极难"],
                       "description": "难度：常规=技能值，困难=一半，极难=五分之一"},
        "count": {"type": "integer", "minimum": 1, "maximum": COUNT_MAX,
                  "description": f"这次掷几次（1-{COUNT_MAX}，缺省 1）"},
        "reason": {"type": "string",
                   "description": "一句世界内的话，比如「这墙有点高，你试试」"},
    },
}


# ============================================================
# 开关（运行时读 config，测试可 patch）
# ============================================================
def enabled() -> bool:
    """COC_DICE_PAUSE=1（缺省）= 交棒；0 = 工具退化为直接掷（兼容态）。"""
    import config
    return bool(getattr(config, "COC_DICE_PAUSE", True))


def marker_enabled() -> bool:
    """标记协议开关。

    1（缺省）= 标记协议：prompt 写 OOC 行 `//骰子给你`，引擎流式扫描截断 →
    第二段参数协议；
    0        = 关闭标记扫描：标记当普通叙事上屏、不发参数请求；`coc__offer_dice`
               工具协议照旧可用（配合还原 kp_general 提示词即完全回退）。本开关只关
               “标记”这一层，不关骰子/resolve/注入。
    必须同时 `enabled()`（COC_DICE_PAUSE=0 时整条交棒链回退为直接掷）。
    回检模式（`recheck_enabled()`）下恒为 False：交棒由第二轮语义判定，
    不再要求也不扫描标记（标记若被模型写出，会作为普通叙事留在草稿里，
    由裁断连带其后的内容一起丢弃）。
    """
    import config
    if bool(getattr(config, "COC_DICE_RECHECK", False)):
        return False
    return enabled() and bool(getattr(config, "COC_DICE_MARKER", True))


def recheck_enabled() -> bool:
    """草稿 + 语义回检裁断开关。

    1 = 回检模式：第一轮写完整草稿（缓冲不外发）→ 第二轮同模型 temperature=0
        语义回检 handoff → 裁断 → 才上屏；骰点/resolve/下一轮沿用现有实现。
    0（缺省）= 原样（标记协议 / 工具协议按各自的开关走）。
    必须同时 `enabled()`：COC_DICE_PAUSE=0 时整条交棒链回退为直接掷。
    """
    import config
    return enabled() and bool(getattr(config, "COC_DICE_RECHECK", False))


def marker_hold_len(text: str) -> int:
    """流式扫描要扣住的尾部字符数（普通叙事返回 0，不改变既有段级时序）。

    只扣“可能正在拼标记”的尾巴：
      · 尾部 1~3 字是四字核心的前缀（`骰` / `骰子` / `骰子给`）；
      · 尾部是单斜线 `/` 或 `／`（下一 chunk 可能补成双斜线）；
      · 最后一个双斜线之后（去空白）是四字核心的前缀或空（`//`、`// 骰子`）。
    这样 `//` 不会被先放行、把 OOC 识别降级成裸标记；干净叙事零扣字。
    """
    if not text:
        return 0
    # 先判双斜线：`abc//` 必须扣 2 字（只扣最后 1 个斜线会把 `//` 拆开，
    # 下一 chunk 只剩 `/骰子给你`，find_marker 会降级成 LEGACY）。
    idx = max(text.rfind("//"), text.rfind("／／"))
    if idx >= 0:
        tail = text[idx + 2:].lstrip(" \t\r\n\u3000")
        if MARKER_CORE.startswith(tail):
            return len(text) - idx
    if text.endswith(("/", "／")):
        return 1
    for _k in range(len(MARKER_CORE) - 1, 0, -1):
        if text.endswith(MARKER_CORE[:_k]):
            return _k
    return 0


def find_marker(text: str) -> dict | None:
    """找最早的 OOC 交棒标记（纯函数，流式/定稿共用）。

    返回 `{"start", "end", "ooc", "form"}`；`start` = 标记起点（OOC 含斜线，
    裸标记从四字起），`end` = 四字末尾。识别口径：
      · OOC：`//骰子给你` / `／／骰子给你`，斜线与四字之间允许空白（`\\s*`），
        行首/行中都可（提示词要求另起一行）；
      · LEGACY：裸 `骰子给你`（旧版正文标记）仍识别，`ooc=False`，便于兼容
        与漏网截断；LEGACY 单独计数，不混入 OOC 出现率。
    返回的是**最早一个四字核心**：若它前面紧邻（可隔空白）全/半角双斜线 → OOC。
    """
    if not text:
        return None
    for m in _MARKER_CORE_RE.finditer(text):
        pre = text[:m.start()]
        tail = _MARKER_OOC_TAIL_RE.search(pre)
        if tail is not None:
            return {"start": tail.start(), "end": m.end(), "ooc": True,
                    "form": text[tail.start():m.end()]}
        return {"start": m.start(), "end": m.end(), "ooc": False,
                "form": MARKER_CORE}
    return None


# ============================================================
# 小工具
# ============================================================
def _pc(state_store):
    pcs = [e for e in state_store.list_entities() if e["type"] == "pc"]
    return pcs[0] if pcs else None


def _pc_name(pc) -> str:
    return str(((pc or {}).get("data", {}).get("core", {}) or {}).get("name", "") or "")


def _norm_difficulty(raw) -> str:
    d = str(raw or "").strip()
    return d if d in DIFFICULTY_FACTORS else "常规"


def _norm_count(raw) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 1
    return max(1, min(COUNT_MAX, n))


def _clean_reason(raw) -> str:
    """世界内的一句话：去换行/压缩空白、钳帽（防超长 reason 塞满 UI 与注入面）。"""
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    return s[:REASON_MAX_CHARS]


def _new_request_id() -> str:
    return uuid.uuid4().hex[:12]


def target_value(base_skill: int, difficulty: str) -> int:
    """difficulty 折算后的目标值（COC：困难=技能值/2，极难=技能值/5）。"""
    factor = DIFFICULTY_FACTORS[_norm_difficulty(difficulty)]
    return max(1, int(base_skill) // factor)


# ============================================================
# 第一段 · 标记交棒（引擎侧只做扫描/截断，本模块只登记）
# ============================================================
def note_handoff(state_store, round_no: int) -> None:
    """记录“本回合以交棒结束”（check_trigger 用来把交棒轮计入“有检定”）。

    引擎在流式扫描命中标记后、轮末钩子前调用；只写一个回合号，幂等。
    """
    try:
        state_store.set_data(STATE_TYPE, HANDOFF_ROUND_KEY, int(round_no),
                             source="dice_marker")
    except Exception:
        pass   # 观测面失败不阻塞本轮


def handoff_round(state_store) -> int:
    """最近一次交棒的回合号（无则 0）。"""
    try:
        return int(state_store.get_data(STATE_TYPE, HANDOFF_ROUND_KEY, 0) or 0)
    except Exception:
        return 0


# ============================================================
# 第二段 · 语义回检 + 裁断（草稿协议；纯函数面，单测不依赖引擎）
# ============================================================


def _norm_quote_map(text: str) -> tuple[str, list[int]]:
    """引号定位的归一化：去空白/去引号字符，返回 (归一文本, 归一位置→原文位置)。

    只用于“摘录没逐字对上”时的二次定位（模型可能把半角引号写成全角、或多一个空格）；
    归一化只删字符、不改字符，故回读到原文位置后仍是**原文**切片，不是改写。
    """
    out: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(str(text or "")):
        if ch.isspace() or ch == "\u3000" or ch in _QUOTE_HIDDEN:
            continue
        out.append(ch)
        idx.append(i)
    return "".join(out), idx


def _sentence_ends(text: str) -> list[int]:
    """句末标点之后的位置（括号内的不算；引号内的算——与上屏后的阅读口径一致）。"""
    ends: list[int] = []
    stack: list[str] = []
    for i, ch in enumerate(text):
        if ch in _SENTENCE_PAREN_PAIRS:
            stack.append(_SENTENCE_PAREN_PAIRS[ch])
        elif stack and ch == stack[-1]:
            stack.pop()
        elif not stack and ch in _SENTENCE_ENDINGS:
            ends.append(i + 1)
    return ends


def _sentence_start_before(text: str, pos: int) -> int:
    """`pos` 所在句的句首：前一个未闭合括号外句末标点之后，跳过收尾引号与空白。

    `pos` 之前没有句末标点 → 返回 0（该句从文首开始）。收尾引号/括号属于前一句，
    因此跳过它们（保留在切点之前，不把 `”` 留在屏幕外）。
    """
    if not text:
        return 0
    p = max(0, min(int(pos), len(text)))
    prev = [e for e in _sentence_ends(text) if e <= p]
    start = max(prev) if prev else 0
    while start < len(text) and (text[start] in _CLOSERS
                                 or text[start].isspace()
                                 or text[start] == "\u3000"):
        start += 1
    return start


def _tail_clean(text: str) -> bool:
    """上屏正文末字是否句末标点/收尾引号（“不留半句”判据）。"""
    t = str(text or "").rstrip()
    return (not t) or t[-1] in _SENTENCE_ENDINGS or t[-1] in _CLOSERS


def _unclosed_openers(text: str) -> list[int]:
    """未闭合的开引号/括号位置（配平扫描；按出现顺序返回最外层未闭合者）。"""
    stack: list[tuple[str, int]] = []
    for i, ch in enumerate(str(text or "")):
        if ch in _BRACKET_PAIRS:
            stack.append((_BRACKET_PAIRS[ch], i))
        elif stack and ch == stack[-1][0]:
            stack.pop()
    return [i for _c, i in stack]


def cut_before_sentence(draft: str, quote: str) -> dict:
    """裁断核心（纯函数）：在 `quote` 所在句的**句首**截断。

    返回 {"found","match","quote_start","quote_end","sentence_start","cut",
          "kept_len","dropped_len","backed_off","backoff_reason"}。

    口径：
      1. `quote` 先在草稿里逐字定位；找不到 → 去空白/引号归一化后二次定位
         （回读到原文位置，仍是原文切片）；再找不到 → found=False（不裁）。
      2. 切点 = quote 起点所在句的句首（前一个未闭合括号外句末标点之后，跳过
         收尾引号与空白）。这是“切在结果段/交棒句之前”的主路径。
      3. 不留半句：若切后正文末字不是句末标点/收尾引号（例如上一段以冒号收尾），
         退到上一个句末标点；若切后正文有未闭合的开引号（切在对话中间），退到
         该开引号所在句之前。退无可退（切点=0）→ 调用方按“不裁”处理。
      4. 丢弃面 = 切点之后全部；本函数从不返回被丢弃文本。
    """
    out = {"found": False, "match": "", "quote_start": -1, "quote_end": -1,
           "sentence_start": -1, "cut": 0, "kept_len": 0, "dropped_len": 0,
           "backed_off": False, "backoff_reason": ""}
    d = str(draft or "")
    q = str(quote or "").strip()
    if not d or not q:
        return out
    start = d.find(q)
    end = start + len(q) if start >= 0 else -1
    if start >= 0:
        out["match"] = "exact"
    else:
        nd, imap = _norm_quote_map(d)
        nq, _nqmap = _norm_quote_map(q)
        ni = nd.find(nq) if nq else -1
        if ni >= 0:
            start = imap[ni]
            end = imap[ni + len(nq) - 1] + 1
            out["match"] = "normalized"
    if start < 0:
        return out
    out["found"] = True
    out["quote_start"] = start
    out["quote_end"] = end
    cut = _sentence_start_before(d, start)
    out["sentence_start"] = cut
    reasons: list[str] = []
    for _ in range(4):
        if not cut:
            break
        kept = d[:cut]
        dirty_tail = not _tail_clean(kept)
        openers = _unclosed_openers(kept)
        if not dirty_tail and not openers:
            break
        limit = (openers[0] - 1) if openers else (cut - 1)
        prev = [e for e in _sentence_ends(d) if e <= limit]
        nxt = max(prev) if prev else 0
        if nxt >= cut:
            break
        reasons.append("open_quote" if openers else "no_end_fragment")
        cut = nxt
    cut = len(d[:cut].rstrip())
    out["cut"] = cut
    out["kept_len"] = cut
    out["dropped_len"] = max(0, len(d) - cut)
    out["backed_off"] = bool(reasons)
    out["backoff_reason"] = "|".join(reasons)
    return out


def _to_ending(raw) -> str | None:
    """ending 宽松解析（只认明确写法；认不出/字段缺失返回 None=不可用）。"""
    if isinstance(raw, bool):
        return "dice" if raw else "normal"
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if s in ("dice", "掷骰", "骰子", "掷", "骰", "要掷", "交棒", "handoff"):
        return "dice"
    if s in ("normal", "正常", "叙事", "不掷", "普通", "none", "null", "no_dice"):
        return "normal"
    if "骰" in s or "dice" in s:
        return "dice"
    if "normal" in s or "正常" in s:
        return "normal"
    return None


def recheck_messages(player_input: str, draft: str,
                     skills: list[str] | None = None) -> list[dict]:
    """回检请求的 messages：system 只给判据 + JSON 形状；user = 玩家行动 + 草稿全文。

    独立请求（不复用第一段 messages）：带历史会把“上一轮是否交棒”混进来。
    """
    _usr = (f"{RECHECK_USER_HEAD}{str(player_input or '').strip()}\n"
            f"{RECHECK_USER_DRAFT}\n{str(draft or '').strip()}\n\n"
            f"{RECHECK_USER_TAIL}")
    if skills:
        _usr += "\n可用技能（只能从这里选）：" + "、".join(skills)
    return [{"role": "system", "content": RECHECK_SYSTEM},
            {"role": "user", "content": _usr}]


def recheck_retry_messages(messages: list[dict]) -> list[dict]:
    """回检重发一次（同判据，只在 user 末尾加一句硬提醒）。"""
    out = [dict(m) for m in messages]
    if out and out[-1].get("role") == "user":
        out[-1]["content"] = str(out[-1]["content"]) + RECHECK_RETRY_NUDGE
    return out


RESUME_HINT_RESULT_WORDS = (
    "成功", "失败", "大成功", "大失败", "做到", "得到", "拿到", "摸到", "找到",
    "没找到", "没得到", "抓住", "惊醒", "门开", "打开", "他信", "信了", "受伤",
    "倒下", "逃脱", "逃掉", "通过", "被发现", "血流", "断了", "被推开",
)


def resume_hint_flags(hint: str) -> list[str]:
    """resume_hint 里的“结果走向”词（测量用；真值以人工标注为准）。"""
    h = str(hint or "")
    return [w for w in RESUME_HINT_RESULT_WORDS if w in h]


def inspect_recheck(raw: str, draft: str | None = None,
                    skill_table_: list[str] | None = None) -> dict:
    """回检测量口径（只测量、不兜底）：采样/真机与生产校验共用同一函数。

    字段：ending（dice|normal）/ result_start_quote / cut_quote /
    skill / difficulty / count / resume_hint；两条摘录各自测“能否在草稿里定位”
    并给出句首裁断明细（result_cut / handoff_cut）。
    """
    info: dict = {
        "raw": str(raw or ""), "raw_len": len(str(raw or "")),
        "json_ok": False, "json_strict": False, "json_error": "", "extracted": "",
        "extra_text": "", "narrative_leak": False,
        "missing": [], "extra_keys": [], "values": {},
        "ending_value": None, "ending": None, "ending_parse_ok": False,
        "result_quote": "", "result_quote_len": 0,
        "cut_quote": "", "quote_len": 0,
        "result_cut": None, "handoff_cut": None,
        "skill_valid": None, "skill_value": "", "difficulty_value": "",
        "difficulty_ok": False, "count_value": None, "count_ok": False,
        "resume_hint": "", "resume_hint_len": 0, "resume_hint_flag": [],
    }
    try:
        _v0 = json.loads(info["raw"].strip())
        info["json_strict"] = isinstance(_v0, dict)
    except (json.JSONDecodeError, ValueError):
        info["json_strict"] = False
    obj_s, rest = _extract_json_object(info["raw"])
    info["extra_text"] = rest[:200]
    info["narrative_leak"] = bool(rest.strip())
    data: dict = {}
    if obj_s is not None:
        info["extracted"] = obj_s
        try:
            _v = json.loads(obj_s)
            if isinstance(_v, dict):
                data = _v
                info["json_ok"] = True
            else:
                info["json_error"] = f"not_object:{type(_v).__name__}"
        except json.JSONDecodeError as e:
            info["json_error"] = f"json_decode:{e.msg}@{e.pos}"
    else:
        info["json_error"] = "no_braces"
    info["missing"] = [k for k in RECHECK_FIELDS if k not in data]
    info["extra_keys"] = [k for k in data if k not in RECHECK_FIELDS]
    info["values"] = {k: data.get(k) for k in RECHECK_FIELDS}
    info["ending_value"] = data.get("ending")
    info["ending"] = _to_ending(data.get("ending"))
    info["ending_parse_ok"] = info["ending"] is not None
    info["result_quote"] = str(data.get("result_start_quote") or "").strip()
    info["result_quote_len"] = len(info["result_quote"])
    info["cut_quote"] = str(data.get("cut_quote") or "").strip()
    info["quote_len"] = len(info["cut_quote"])
    skill = str(data.get("skill") or "").strip()
    info["skill_valid"] = (skill in skill_table_) if skill_table_ else None
    info["skill_value"] = skill
    diff = str(data.get("difficulty") or "").strip()
    info["difficulty_value"] = diff
    info["difficulty_ok"] = diff in DIFFICULTY_ENUM
    cnt = data.get("count", None)
    try:
        if isinstance(cnt, bool):
            raise ValueError
        cnt_i = int(cnt) if isinstance(cnt, int) else int(str(cnt).strip())
        info["count_value"] = cnt_i
        info["count_ok"] = 1 <= cnt_i <= COUNT_MAX
    except (TypeError, ValueError):
        info["count_value"] = None
        info["count_ok"] = False
    info["resume_hint"] = re.sub(r"\s+", " ", str(data.get("resume_hint") or "")).strip()
    info["resume_hint_len"] = len(info["resume_hint"])
    info["resume_hint_flag"] = resume_hint_flags(info["resume_hint"])
    if draft is not None:
        _d = str(draft or "")
        if info["result_quote"]:
            info["result_cut"] = cut_before_sentence(_d, info["result_quote"])
        if info["cut_quote"]:
            info["handoff_cut"] = cut_before_sentence(_d, info["cut_quote"])
    return info


def parse_recheck(raw: str, draft: str, skill_table_: list[str] | None = None) -> dict:
    """回检校验（生产口径）→ 裁断决策（切在结果段之前）。

    返回 {"ok", "ending", "ending_ok", "dice", "normal", "effective", "mode",
          "cut", "result_cut", "handoff_cut", "result_quote_found",
          "cut_quote_found", "contradiction", "params", "resume_hint",
          "reason", "info"}：
      ok          JSON 合法且 ending 可解析（判断文本本身可用）；
      dice        回检判定 ending=dice；
      effective   实际是否裁断（顺序：结果段优先，其次 dice+交棒句）；
      mode        "result" | "handoff" | ""（切在哪一段之前）；
      cut         选中的裁断明细（含 kept_len/dropped_len；不含被丢弃文本）；
      params      可直接落档的四字段（skill 合法/难度枚举/count 1–3），否则 None
                  → 调用方回落到既有第二段参数协议（不伪造参数）；
      contradiction  ending=normal 但结果段可定位（矛盾组合；按规则 1 照切、不弹骰）。
    """
    info = inspect_recheck(raw, draft, skill_table_)
    verdict = {"ok": False, "ending": "", "ending_ok": False,
               "dice": False, "normal": False,
               "effective": False, "mode": "", "cut": None,
               "result_cut": info.get("result_cut"),
               "handoff_cut": info.get("handoff_cut"),
               "result_quote_found": False, "cut_quote_found": False,
               "contradiction": False,
               "params": None, "resume_hint": info["resume_hint"],
               "reason": "", "info": info}
    if not info["json_ok"]:
        verdict["reason"] = f"json:{info['json_error']}"
        return verdict
    verdict["ok"] = bool(info["ending_parse_ok"])
    verdict["ending_ok"] = bool(info["ending_parse_ok"])
    verdict["ending"] = info["ending"] or ""
    verdict["dice"] = info["ending"] == "dice"
    verdict["normal"] = info["ending"] == "normal"
    rc = info.get("result_cut") or {}
    hc = info.get("handoff_cut") or {}
    verdict["result_quote_found"] = bool(rc.get("found"))
    verdict["cut_quote_found"] = bool(hc.get("found"))
    reasons: list[str] = []
    if not verdict["ending_ok"]:
        reasons.append(f"ending:{info['ending_value']!r}")
    # ---- 规则 1：结果段可定位 → 切在该句之前 ----
    if info["result_quote"]:
        if rc.get("found") and int(rc.get("cut") or 0) > 0:
            verdict.update(effective=True, mode="result", cut=rc,
                           reason="result_cut")
            verdict["contradiction"] = bool(verdict["normal"])
            if verdict["contradiction"]:
                verdict["reason"] = "result_cut_ending_normal_contradiction"
            elif not verdict["ending_ok"]:
                verdict["reason"] = "result_cut+ending_unparseable"
            _fill_params(verdict, info, dice=verdict["dice"])
            return verdict
        reasons.append("result_quote_not_found" if not rc.get("found")
                       else "result_cut_empty")
        # 结果段定位失败 → 继续走规则 2（不因摘录坏掉就丢掉交棒切点）
    # ---- 规则 2：ending=dice 且交棒句可定位 → 切在该句之前 ----
    if verdict["dice"]:
        if not info["cut_quote"]:
            reasons.append("cut_quote_empty")
        elif not hc.get("found"):
            reasons.append("cut_quote_not_found")
        elif int(hc.get("cut") or 0) <= 0:
            reasons.append("handoff_cut_empty")
        else:
            verdict.update(effective=True, mode="handoff", cut=hc, reason="handoff_cut")
            _fill_params(verdict, info, dice=True)
            return verdict
        verdict["reason"] = "+".join(reasons)
        return verdict
    # ---- 规则 3：normal → 不切 ----
    verdict["reason"] = "+".join(reasons) if reasons else "normal"
    return verdict


def _fill_params(verdict: dict, info: dict, dice: bool) -> None:
    """把回检 JSON 的 skill/difficulty/count 填进 verdict["params"]（校验不过 = None）。"""
    if not dice:
        return
    params_ok = (info["skill_valid"] is not False and bool(info.get("skill_value"))
                 and info["difficulty_ok"] and info["count_ok"])
    if not params_ok:
        if verdict.get("reason") in ("result_cut", "handoff_cut"):
            verdict["reason"] += "_params_incomplete"
        return
    verdict["params"] = {
        "skill": str(info["skill_value"]).strip(),
        "difficulty": info["difficulty_value"],
        "count": int(info["count_value"]),
        "reason": _clean_reason(info["cut_quote"]) or f"把骰子交给你（{info['skill_value']}）",
    }


# ============================================================
# 第二段 · 参数协议（独立请求；按测量数据定兜底）
# ============================================================
def skill_table(rules, pc) -> list[str]:
    """合法检定项表 = 角色卡技能 ∪ COC defaults ∪ 属性中文名 ∪ 派生值（去重保序）。

    采样/校验共用同一张表（测量口径与生产口径同源）；表为空时返回 []，
    调用方须按“无表 = 不校验技能合法性”处理（裸核心）。

    派生值与属性同权（理智和 HP 一样是派生值，语义只是后果不同）。检定项 =
    技能（22）∪ 属性（9）∪ 派生值（理智/HP/MP）= **34 项**；
    派生值三项只在开关 `DICE_MARKER_PARAMS=1` 时入表（=0 时表与未接入时逐字相同，
    关态不改任何解析结果）。依据：宪法「分工原则：程序管客观是否」「开关法」。
    """
    names: list[str] = []
    try:
        skills = ((pc or {}).get("data", {}).get("rule", {}) or {}).get("skills", {}) or {}
        names.extend(str(k) for k in skills)
    except Exception:
        pass
    try:
        cfg = getattr(rules, "cfg", {}) or {}
        names.extend(str(k) for k in ((cfg.get("skills") or {}).get("defaults") or {}))
        for _k, _spec in (cfg.get("attributes") or {}).items():
            if isinstance(_spec, dict) and _spec.get("name"):
                names.append(str(_spec["name"]))
    except Exception:
        pass
    if marker_params_enabled():
        names.extend(DERIVED_NAMES)
    seen: set[str] = set()
    out: list[str] = []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def param_messages(player_input: str, narration: str,
                  skills: list[str] | None = None) -> list[dict]:
    """第二段独立请求的 messages：system 只给协议，
    user 只给“要参数化的这一轮”（玩家行动 + 交棒前叙事），不放对话历史。

    设计口径（采样与生产共用同一份）：
      · 独立请求 = 不复用第一段的 messages（避免把工具表/历史带进 JSON 任务）；
      · 只给本轮：上一轮叙事和 skill 选择无关，给多了会稀释；
      · skills 非空时附上合法技能表（两臂对照后定）。
    """
    _nar = str(narration or "").strip()
    _usr = (f"【玩家刚才的行动】{str(player_input or '').strip()}\n"
            f"【你刚才写下的叙事】\n{_nar}\n\n"
            f"把这次交棒要检定的参数填好，只输出 JSON。")
    if skills:
        _usr += "\n可用技能（只能从这里选）：" + "、".join(skills)
    return [{"role": "system", "content": PARAM_SYSTEM},
            {"role": "user", "content": _usr}]


def _extract_json_object(text: str) -> tuple[str | None, str]:
    """从自由文本里抠出第一个平衡的 JSON 对象。返回 (json串|None, JSON 外的残余文本)。

    只做括号配平（字符串内的括号不计数），不做任何改写——抠不出来 = 解析失败，
    绝不猜。残余文本 = 去掉代码围栏后、JSON 对象以外的内容（用于判“夹带叙事”）。
    """
    s = str(text or "")
    # 去 Markdown 代码围栏（```json / ```），保留围栏内文本
    s = re.sub(r"^\s*```[a-zA-Z]*\s*", "", s)
    s = re.sub(r"\s*```\s*$", "", s)
    start = s.find("{")
    if start < 0:
        return None, s.strip()
    depth, in_str, esc = 0, False, False
    end = -1
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end < 0:
        return None, s.strip()
    obj = s[start:end]
    rest = (s[:start] + s[end:]).strip()
    return obj, rest


def inspect_params(raw: str, skill_table_: list[str] | None = None) -> dict:
    """参数协议测量口径（只测量、不兜底）——采样与生产校验共用。

    返回各判据独立布尔 + 原始值，供报告逐项统计：
      json_ok          严格 json.loads 首个平衡对象是否成功
      fields_present   四字段齐全（键在）
      skill_valid      技能是否在合法技能表（表为空 → None=不校验）
      skill_lenient    放宽匹配（表内某名是 skill 子串或反之）
      difficulty_ok    是否在枚举内；difficulty_normalized 为宽松归一值
      count_ok         count 是否 1–3 整数
      narrative_leak   JSON 对象之外是否还有非空文本（夹带叙事）
      extra_text       JSON 之外的原文（截断留档）
      extra_keys       JSON 里四字段以外的键
      reason_len       reason 字符数（“一句世界内的话”是否被写成长段）
    """
    info: dict = {
        "raw": str(raw or ""),
        "raw_len": len(str(raw or "")),
        "json_ok": False, "json_strict": False, "json_error": "",
        "extracted": "",
        "fields_present": [], "missing": [],
        "skill_valid": None, "skill_lenient": None,
        "difficulty_ok": False, "difficulty_value": "", "difficulty_normalized": "常规",
        "count_ok": False, "count_value": None,
        "narrative_leak": False, "extra_text": "",
        "extra_keys": [], "reason_len": 0,
        "values": {},
    }
    # 严格口径①：原文（strip 后）直接 json.loads —— 不剥围栏、不抠子串
    try:
        _v0 = json.loads(info["raw"].strip())
        info["json_strict"] = isinstance(_v0, dict)
    except (json.JSONDecodeError, ValueError):
        info["json_strict"] = False
    obj_s, rest = _extract_json_object(info["raw"])
    info["extra_text"] = rest[:200]
    info["narrative_leak"] = bool(rest.strip())
    data: dict = {}
    if obj_s is not None:
        info["extracted"] = obj_s
        try:
            _v = json.loads(obj_s)
            if isinstance(_v, dict):
                data = _v
                info["json_ok"] = True
            else:
                info["json_error"] = f"not_object:{type(_v).__name__}"
        except json.JSONDecodeError as e:
            info["json_error"] = f"json_decode:{e.msg}@{e.pos}"
    else:
        info["json_error"] = "no_braces"
    info["extra_keys"] = [k for k in data if k not in PARAM_FIELDS]
    info["missing"] = [k for k in PARAM_FIELDS if k not in data]
    info["fields_present"] = [k for k in PARAM_FIELDS if k in data]
    info["values"] = {k: data.get(k) for k in PARAM_FIELDS}
    # --- 逐字段校验（严格口径）---
    skill = str(data.get("skill") or "").strip()
    if skill_table_:
        info["skill_valid"] = skill in skill_table_
        info["skill_lenient"] = bool(skill) and any(
            (n in skill or skill in n) for n in skill_table_)
    else:
        info["skill_valid"] = None
        info["skill_lenient"] = None
    diff = str(data.get("difficulty") or "").strip()
    info["difficulty_value"] = diff
    info["difficulty_ok"] = diff in DIFFICULTY_ENUM
    info["difficulty_normalized"] = next((d for d in DIFFICULTY_ENUM if d in diff), "常规")
    cnt = data.get("count", None)
    try:
        if isinstance(cnt, bool):
            raise ValueError
        cnt_i = int(str(cnt).strip()) if not isinstance(cnt, int) else int(cnt)
        info["count_value"] = cnt_i
        info["count_ok"] = 1 <= cnt_i <= COUNT_MAX
    except (TypeError, ValueError):
        info["count_value"] = None
        info["count_ok"] = False
    info["reason_len"] = len(str(data.get("reason") or ""))
    return info


# 兜底策略（**由测量数据定**，不是预设）：
#   · JSON 层几乎不需要“修”：json_strict、四字段齐、difficulty、count 均满分，
#     夹带叙事 0；
#   · 唯一不稳定项：skill 严格合法（不带技能表时偏低，带技能表后满分）。
# 因此：不做“猜参数/填默认值”的自动修复（会把错技能洗成合法值，等于伪造）；
# 只做“剥围栏/抠首个平衡对象”的**无损提取**，校验不过就重发一次（重发仍带技能表），
# 两次都不过则放弃本次交棒（本轮纯叙事，trace 留痕）——宁可这一轮没骰子，
# 也不拿一个程序猜的技能去掷。
PARAM_RETRY_NUDGE = "\n只输出 JSON，不要任何其他文字、不要解释。"
PARAM_MAX_ATTEMPTS = 2


def parse_params(raw: str, skill_table_: list[str] | None = None) -> dict:
    """参数协议校验（生产口径）。返回 {ok, params, reason, info}。

    ok=True 的 params 四字段**全部通过严格校验**（技能在合法表内、难度在枚举、
    count 1–3、JSON 可解析）；任何一项不过返回 ok=False + reason（不做自动修复）。
    """
    info = inspect_params(raw, skill_table_)
    verdict = {"ok": False, "params": None, "reason": "", "info": info}
    if not info["json_ok"]:
        verdict["reason"] = f"json:{info['json_error']}"
        return verdict
    if info["missing"]:
        verdict["reason"] = "missing:" + ",".join(info["missing"])
        return verdict
    if info["skill_valid"] is False:
        verdict["reason"] = f"skill_not_in_table:{info['values'].get('skill')}"
        return verdict
    if not str(info["values"].get("skill") or "").strip():
        verdict["reason"] = "empty:skill"
        return verdict
    if not info["difficulty_ok"]:
        verdict["reason"] = f"difficulty:{info['difficulty_value']!r}"
        return verdict
    if not info["count_ok"]:
        verdict["reason"] = f"count:{info['values'].get('count')!r}"
        return verdict
    verdict["ok"] = True
    verdict["params"] = {
        "skill": str(info["values"]["skill"]).strip(),
        "difficulty": info["difficulty_value"],
        "count": int(info["count_value"]),
        "reason": str(info["values"].get("reason") or "").strip() or f"把骰子交给你（{info['values']['skill']}）",
    }
    return verdict


def retry_messages(messages: list[dict]) -> list[dict]:
    """重发一次用的 messages（同协议、同技能表，只在 user 末尾加一句硬提醒）。"""
    out = [dict(m) for m in messages]
    if out and out[-1].get("role") == "user":
        out[-1]["content"] = str(out[-1]["content"]) + PARAM_RETRY_NUDGE
    return out


# ============================================================
# 交棒落档（两种协议共用：工具协议 / 标记+参数协议）
# ============================================================
def open_pending(state_store, rules, skill: str, difficulty="常规", count=1,
                 reason="", *, source: str = "offer",
                 resume_hint: str = "") -> dict:
    """登记一颗“等玩家掷”的骰子（唯一写入路径）→ 返回与工具结果同形的记录。

    调用方语义：返回 dict 的 status=awaiting_player_roll 即“本轮交棒结束”。
    三种协议（`coc__offer_dice` 工具 / 标记+第二段参数 / 草稿+回检裁断）都经此处
    落档，保证 pending 形状、target 折算、request_id 生成完全同源。
    `resume_hint`（回检协议）：骰点后从哪接；存进 pending，`injected_text` 消费。
    """
    pc = _pc(state_store)
    if pc is None:
        return {"error": "未找到玩家角色实体，无法检定。"}
    skill = str(skill or "").strip()
    if not skill:
        return {"error": "缺少 skill（技能名）。"}
    difficulty = _norm_difficulty(difficulty)
    count = _norm_count(count)
    reason = _clean_reason(reason)
    resume_hint = _clean_reason(resume_hint)
    base = base_value(rules, pc, skill)
    if base is None:
        # 派生值缺当前值（core 无该键/非数字）：结构性错误，不伪造数值。
        return {"error": f"角色卡缺少「{skill}」当前值（core.{derived_field(skill)}），"
                         f"无法检定。"}
    target = target_value(base, difficulty)
    pending = {
        "request_id": _new_request_id(),
        "skill": skill,
        "difficulty": difficulty,
        "count": count,
        "reason": reason,
        "base_skill": base,
        "target": target,
        "round": int(state_store.get_round()),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "resume_hint": resume_hint,
    }
    state_store.set_data(STATE_TYPE, PENDING_KEY, pending, source="dice_offer")
    return {
        "status": "awaiting_player_roll",
        "request_id": pending["request_id"],
        "skill": skill,
        "difficulty": difficulty,
        "count": count,
        "reason": reason,
        "target": target,
        "base_skill": base,
        # 给 AI 的元指令：本轮到此为止（引擎随后就结束本轮，这条只是兜底）
        "note": "骰子已经交给玩家了。本轮到此结束，不要继续写叙事，等玩家掷骰。",
    }


# ============================================================
# 五、四步兜底阶梯 · 标记带参
# ------------------------------------------------------------
# 权威性：「KP 说骰点，那必须程序接上」——参数缺失也要掷。
# 开关 config.DICE_MARKER_PARAMS（缺省 0 = 现状：裸标记 → 第二段 LLM 请求反推参数）。
# 开关开（=1）时，交棒参数**全由程序解析**（零 LLM），阶梯：
#   ① 带参合法：`//骰子给你 <技能> <难度>`（技能取自 rules/coc.json 封闭表；
#      难度常规/困难/极难、缺省常规；全/半角斜线、空白容忍）→ 用；
#   ② 无参 → 标记所在句 + 前一句，技能表最长子串匹配；
#   ③ 仍无 → 本轮行动动词映射（TRIGGER_WORDS 定义顺序 + 交棒补充动词）；
#   ④ 仍无 → 幸运（LUK）检定，trace handoff_forced="luck"。
# ④ 必须掷：权威性优先于准确性（KP 说骰点就必须有骰子）；
# **本阶梯没有“不掷”的出口**——唯一失败面是无 PC/空技能这类结构性错误。
# 依据：宪法「程序=物理支柱」「分工原则：程序管客观是否」「开关法」「有序度」。
# ============================================================
HANDOFF_LUCK_SKILL = "幸运"        # rules/coc.json → attributes.LUK.name
HANDOFF_STEPS = ("param", "sentence", "verb", "luck")
HANDOFF_STEP_LABELS = {"param": "①带参", "sentence": "②句内技能表",
                       "verb": "③动词映射", "luck": "④幸运强制"}
HANDOFF_FORCED_LUCK = "luck"
HANDOFF_SKILL_MIN_LEN = 2          # ② 最短子串（单字技能名不参与，防误命中）
HANDOFF_SENTENCE_WINDOW = 2        # ② 标记所在句 + 前一句
HANDOFF_REASON_LUCK = "这一下没有更具体的线索，凭你的运气"

# 属性英文缩写 → 中文名（① 带参的同义归一，大小写不敏感）。
# 单源：rules/coc.json 的 attributes（STR/CON/SIZ/DEX/APP/INT/POW/EDU/LUK）。
# 只做属性缩写，不做大表同义词归一。
ATTRIBUTE_ABBR = {
    "STR": "力量", "CON": "体质", "SIZ": "体型", "DEX": "敏捷",
    "APP": "外貌", "INT": "智力", "POW": "意志", "EDU": "教育",
    "LUK": "幸运",
}

# ------------------------------------------------------------
# 派生值检定项
# 理智和 HP 一样是派生值，语义只是后果不同。
# 检定项 = 技能（22）∪ 属性（9）∪ 派生值（理智/HP/MP）= 34 项；
# 骰法统一 d100 vs **当前值**；后果分派：
#   · 理智 → 失败按 coc.san_check.default_loss_fail（1d6）扣 core.san、
#     成功按 default_loss_success（0）；扣减只走统一写入口
#     `coc.hp_change.resource_change("san")`（SAN 唯一写者仍是 rules.set_san，
#     apply 同一事务，不新开写口）；
#   · HP/MP → 只把「可检」接上，不改既有结算路径。
# 开关：`DICE_MARKER_PARAMS=0`（缺省）时本段全部不生效（表/解析/扣值都走另一条路），
# 只翻开关即可整体关断。依据：宪法「分工原则：程序管客观是否」「开关法」「剃刀
# （不新增写口）」。
# ------------------------------------------------------------
DERIVED_NAMES = ("理智", "HP", "MP")          # 规范名（也是表内条目）
DERIVED_FIELDS = {"理智": "san", "HP": "hp", "MP": "mp"}   # 规范名 → core 键
# 别名 → 规范名（大小写不敏感：比对时取 .upper()）
_DERIVED_ALIAS = {"理智": "理智", "SAN": "理智",
                  "HP": "HP", "生命": "HP",
                  "MP": "MP", "魔法": "MP"}
DERIVED_MISSING_PREFIX = "derived_missing:"   # trace/param_reason：派生值缺当前值


def derived_field(raw) -> str | None:
    """检定项 → core 键（san/hp/mp）；非派生值 / 开关关 → None。"""
    if not marker_params_enabled():
        return None
    name = _DERIVED_ALIAS.get(str(raw or "").strip().upper(), "")
    return DERIVED_FIELDS.get(name) if name else None


def derived_name(raw) -> str | None:
    """检定项 → 派生值规范名（理智/HP/MP）；非派生值 / 开关关 → None。"""
    if not marker_params_enabled():
        return None
    return _DERIVED_ALIAS.get(str(raw or "").strip().upper(), "") or None


def derived_current(pc, skill) -> int | None:
    """派生值当前值（读 pc.data.core.san/hp/mp）；缺键/非数字 → None（→ ④ 兜底）。

    与 `rules.get_skill_value` 的边界：属性通道读 rule.attributes（创卡掷出的属性），
    派生值不在那张表里（core 是主干字段），故单独取；不改规则引擎。
    """
    field = derived_field(skill)
    if not field:
        return None
    core = ((pc or {}).get("data", {}).get("core", {}) or {})
    val = core.get(field)
    if val is None:
        return None
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return None


def _luck_attr(pc) -> int | None:
    """幸运属性实值（读 `rule.attributes.LUK`；**不受开关影响**的裸读口）。

    唯一真值 = 创卡掷出的 LUK（rules/coc.json 的 `(2d6+6)*5`）。
    只读、不写；缺键/非数字 → None（调用方按「缺值 → 旧通道兜底」处理）。
    """
    attrs = ((((pc or {}).get("data") or {}).get("rule") or {})
             .get("attributes") or {})
    val = attrs.get("LUK")
    if val is None:
        return None
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return None


def luck_current(pc) -> int | None:
    """④ 兜底取「幸运」的当前实值 = `rule.attributes.LUK`；开关关 → None。

    取实值：幸运会消耗，每次跑团中都在变化，故真值只能是可变的
    `attributes.LUK`；`rule.skills.幸运` 是静态兼容项（固定 50），**不再参与取值**
    （字段保留、不删数据，回退成本为零）。

    开关 `DICE_MARKER_PARAMS`（缺省 0）门控：关 → 返回 None，`base_value` 原样走
    兼容通道（= 固定 50 生效），行为与未接入时逐字相同。
    依据：宪法「分工原则（程序管客观数值）」「开关法」「剃刀（唯一真值，不再造第二张表）」。
    """
    if not marker_params_enabled():
        return None
    return _luck_attr(pc)


def base_value(rules, pc, skill) -> int | None:
    """检定基准值 = 派生值取 core 当前值 / 幸运取 attributes.LUK；其余走规则引擎既有通道。

    派生值缺当前值 → None（调用方按「缺值 → ④ 兜底 / 结构性错误」处理）。
    幸运（④ 兜底项）：开关开且角色卡有 LUK → 取实值；开关关或旧卡无 LUK →
    原样落回 `rules.get_skill_value`（兼容通道，`skills.幸运` 固定值照旧生效）。
    """
    if derived_field(skill):
        return derived_current(pc, skill)
    if str(skill or "").strip() == HANDOFF_LUCK_SKILL:
        luck = luck_current(pc)
        if luck is not None:
            return luck
    return int(rules.get_skill_value(pc, skill))


def spend_luck(state_store, n, *, trace=None) -> dict:
    """幸运消耗**唯一写口**（COC 允许扣幸运改结果）；只给入口，不接叙事触发。

    写面：读 `rule.attributes.LUK` → 写回同一张卡（`state_store.update_entity`，
    patch 形状 `{"rule": {...}}` 必须带**完整 rule**——`update_entity` 只做一层
    合并，只传 `{"attributes": {...}}` 会把 skills 等兄弟键整段顶掉）。
    观测：trace 记 before/spent/after；`update_entity(source="spend_luck")` 自带审计行。

    返回 `{"ok": True, "luck_before", "spent", "luck_after"}`；
    拒绝（不写）：无 PC / n 非正整数 / 余额不足 → `{"ok": False, "error": ...}`
    （余额不足时附 `luck_before/luck_after/spent=0`，不扣成负数）。
    依据：宪法「分工原则（数值归程序）」「剃刀（一个写口，不新开第二张幸运表）」
    「AI 判断权保留（引擎只记账，不预判该不该花）」。
    """
    pc = _pc(state_store)
    if pc is None:
        return {"ok": False, "error": "no_pc"}
    before = _luck_attr(pc)
    if before is None:
        return {"ok": False, "error": "no_luk_attribute"}
    try:
        cost = int(n)
    except (TypeError, ValueError):
        return {"ok": False, "error": f"bad_n:{n!r}",
                "luck_before": before, "luck_after": before, "spent": 0}
    if cost <= 0:
        return {"ok": False, "error": f"bad_n:{cost}",
                "luck_before": before, "luck_after": before, "spent": 0}
    if cost > before:
        return {"ok": False, "error": "insufficient_luck",
                "luck_before": before, "luck_after": before, "spent": 0}

    after = before - cost
    rule = dict(((pc.get("data") or {}).get("rule") or {}))
    attrs = dict(rule.get("attributes") or {})
    attrs["LUK"] = after
    rule["attributes"] = attrs
    state_store.update_entity(pc["id"], {"rule": rule}, source="spend_luck")
    readback = _luck_attr(state_store.get_entity(pc["id"]))
    if trace:
        try:
            trace("engine", "spend_luck",
                  f"luck_before={before} spent={cost} luck_after={after} "
                  f"readback={readback} pc={_pc_name(pc)}")
        except Exception:
            pass
    return {"ok": True, "luck_before": before, "spent": cost,
            "luck_after": after, "readback": readback}


# ③ 动词映射：TRIGGER_WORDS（精确词表，定义顺序优先）→ 交棒补充动词。
# 只服务交棒兜底，**不改** check_trigger 的词表语义（不动意图流水线）。
HANDOFF_EXTRA_VERBS = {
    "翻找": ("侦查",), "搜查": ("侦查",), "查看": ("侦查",), "检查": ("侦查",),
    "找": ("侦查",), "摸": ("侦查",), "翻": ("侦查",), "搜": ("侦查",),
    "盯": ("侦查",), "听见": ("聆听",), "听": ("聆听",),
    "记得": ("灵感",),
    "撒谎": ("心理学",), "骗": ("心理学",), "看穿": ("心理学",),
    "悄悄": ("潜行",), "溜": ("潜行",), "躲": ("潜行",),
    "劝": ("说服",), "哄": ("说服",), "谈判": ("说服",),
    "威胁": ("威吓",), "吓": ("恐吓",),
    "爬": ("攀爬",), "跳": ("跳跃",), "游泳": ("游泳",),
    "闪": ("闪避",), "避": ("闪避",),
    "包扎": ("急救",), "急救": ("急救",), "止血": ("急救",),
    "治疗": ("医学",), "打": ("斗殴",), "揍": ("斗殴",), "拳": ("斗殴",),
}


def _handoff_verb_map() -> dict:
    """TRIGGER_WORDS + 交棒补充动词（定义顺序 = ③ 的优先级）。

    延迟拼装：trigger_words 是纯词表（无引擎依赖），但本模块在 import 期只取
    config；把 import 收进函数面，便于异常环境下降级为“只有补充动词”。
    """
    out: dict = {}
    try:
        from coc.trigger_words import TRIGGER_WORDS
        for k, v in TRIGGER_WORDS.items():
            out[str(k)] = tuple(v)
    except Exception:
        pass
    out.update(HANDOFF_EXTRA_VERBS)
    return out


def marker_params_enabled() -> bool:
    """DICE_MARKER_PARAMS=1 = 标记带参 + 四步程序兜底（零 LLM）；0（缺省）= 现状。"""
    import config
    return bool(getattr(config, "DICE_MARKER_PARAMS", False))


def _marker_line_tail(text: str) -> str:
    """标记行内、四字核心之后的原文（到换行为止；裸标记 → ""）。"""
    hit = find_marker(text)
    if not hit:
        return ""
    tail = str(text or "")[int(hit["end"]):]
    for sep in ("\n", "\r"):
        idx = tail.find(sep)
        if idx >= 0:
            tail = tail[:idx]
    return tail


def parse_marker_params(text: str, table: list[str] | None = None) -> dict:
    """① 带参解析：`//骰子给你 <技能> <难度>`（全/半角斜线、空白容忍）。

    返回 {"ok", "skill", "difficulty", "tokens", "reason"}。ok=False = 没有可用
    参数（裸标记 / 技能不在封闭表 / 空行）→ 交给 ②③④ 程序兜底；
    **不做模糊猜技能**（猜出来的技能等于伪造，宁可走 ②③④）。
    """
    return _parse_params_tail(_marker_line_tail(text), table)


def _normalize_skill_name(raw: str, table: list[str] | None = None) -> str:
    """属性英文缩写 / 派生值别名 → 规范中文名（大小写不敏感）；其余原样返回。

    归一顺序：派生值（理智/SAN/san、HP/生命、MP/魔法）
    → 属性缩写（rules/coc.json 的 9 项）→ 原样。技能名不做模糊匹配。
    表为空（裸核心）时也归一，保证输出口径始终是规范名。
    """
    tok = str(raw or "").strip()
    if not tok:
        return ""
    dz = derived_name(tok)
    if dz:
        return dz
    zh = ATTRIBUTE_ABBR.get(tok.upper(), "")
    if zh and (not table or zh in table):
        return zh
    return tok


def _trim_param_token(tok: str) -> str:
    """① 参数 token 的边角清理：去句末标点；仅当整词被成对括号包住时去壳。

    不能无条件 strip 括号：技能名本身带括号（射击(手枪)/驾驶(汽车)/
    奥术知识(克苏鲁神话)），旧写法会把右括号削掉 → 表内技能被判非法。
    """
    s = str(tok or "").strip().strip("。.！!？?…")
    for _l, _r in (("（", "）"), ("(", ")"), ("【", "】"), ("[", "]")):
        if len(s) >= 2 and s.startswith(_l) and s.endswith(_r):
            s = s[1:-1].strip()
            break
    return s


def _parse_params_tail(tail: str, table: list[str] | None = None) -> dict:
    """参数尾巴 → 参数（① 的解析核心；标记行原文/仅尾巴两种入参共用）。"""
    out = {"ok": False, "skill": "", "difficulty": "常规", "tokens": [], "reason": ""}
    if not str(tail or "").strip():
        out["reason"] = "no_params"
        return out
    toks = [t for t in re.split(r"[\s/／、,，;；]+", str(tail)) if t]
    out["tokens"] = toks
    difficulty, skill = "常规", ""
    for tok in toks:
        tok = _trim_param_token(tok)
        if not tok:
            continue
        if tok in DIFFICULTY_ENUM:
            difficulty = tok
            continue
        if not skill:
            skill = tok
    if not skill:
        out["reason"] = "no_skill"
        return out
    skill = _normalize_skill_name(skill, table)
    out["skill"] = skill
    if table and skill not in table:
        out["reason"] = f"skill_not_in_table:{skill}"
        return out
    out.update(ok=True, skill=skill, difficulty=difficulty)
    return out


def _last_sentences(text: str, n: int = HANDOFF_SENTENCE_WINDOW) -> str:
    """取末尾 n 句（按句末标点切；无句末标点 → 全文）。用于 ② 的匹配窗。"""
    s = str(text or "")
    ends = _sentence_ends(s)
    if not ends:
        return s
    start = ends[-(n + 1)] if len(ends) > n else 0
    return s[int(start):].strip()


def match_skill_in_text(text: str, table: list[str] | None = None) -> str:
    """② 技能表最长子串匹配（≥HANDOFF_SKILL_MIN_LEN 字；等长取表内靠前者）。"""
    t = str(text or "")
    best = ""
    for name in (table or []):
        n = str(name or "").strip()
        if len(n) < HANDOFF_SKILL_MIN_LEN or n not in t:
            continue
        if len(n) > len(best):
            best = n
    return best


def match_verb_skill(text: str, table: list[str] | None = None) -> str:
    """③ 行动动词 → 技能（TRIGGER_WORDS 定义顺序优先；技能须在封闭表内）。"""
    t = str(text or "")
    for verb, skills in _handoff_verb_map().items():
        if verb and verb in t:
            for s in skills:
                if not table or s in table:
                    return s
    return ""


def handoff_params(rules, pc, player_input: str, narration: str, *,
                   marker_text: str = "") -> dict:
    """四步阶梯（纯解析，零 LLM）：返回 step/skill/difficulty/forced/table。

    `marker_text` 传标记行的原始文本（引擎侧从标记尾部采集）；
    未传时退回 narration（纯函数单测可直接把整段文本当参数面）。
    """
    table = skill_table(rules, pc)
    if marker_text:
        # 引擎侧采集到的是标记行尾部（四字核心之后），直接用尾巴解析；
        # 单测也可直接传整行 `//骰子给你 侦查 困难`（含标记 → 先取尾巴）。
        p = (_parse_params_tail(marker_text, table) if find_marker(marker_text) is None
             else parse_marker_params(marker_text, table))
    else:
        p = parse_marker_params(narration, table)
    if p["ok"]:
        # 派生值（理智/HP/MP）缺当前值 → 不猜、不取兜底 5，直接走 ④ 并留 trace。
        if derived_field(p["skill"]) and derived_current(pc, p["skill"]) is None:
            return {"step": "luck", "skill": HANDOFF_LUCK_SKILL,
                    "difficulty": "常规", "forced": HANDOFF_FORCED_LUCK,
                    "table": table,
                    "param_reason": f"{DERIVED_MISSING_PREFIX}{p['skill']}"}
        return {"step": "param", "skill": p["skill"],
                "difficulty": p["difficulty"], "forced": "", "table": table,
                "param_reason": ""}
    s = match_skill_in_text(_last_sentences(narration), table)
    if s:
        return {"step": "sentence", "skill": s, "difficulty": "常规",
                "forced": "", "table": table, "param_reason": p["reason"]}
    s = match_verb_skill(player_input, table)
    if s:
        return {"step": "verb", "skill": s, "difficulty": "常规",
                "forced": "", "table": table, "param_reason": p["reason"]}
    # ④ 必须掷：完全无线索 → 幸运（LUK）检定；没有“不掷”的出口
    return {"step": "luck", "skill": HANDOFF_LUCK_SKILL, "difficulty": "常规",
            "forced": HANDOFF_FORCED_LUCK, "table": table,
            "param_reason": p["reason"]}


def programmatic_handoff(state_store, rules, player_input: str, narration: str, *,
                         marker_text: str = "", pc=None, trace=None) -> dict:
    """标记交棒 → 纯程序定参 → 落档（开关 DICE_MARKER_PARAMS=1 时由引擎调用）。

    返回 open_pending() 同形记录（status=awaiting_player_roll），并附
    handoff_step（①..④）与 handoff_forced（④ 时 = "luck"）。
    `trace` = 引擎 bus.trace（观测面；失败不阻塞本轮）。
    """
    if pc is None:
        pc = _pc(state_store)
    d = handoff_params(rules, pc, player_input, narration, marker_text=marker_text)
    step, skill = d["step"], d["skill"]
    difficulty = d.get("difficulty") or "常规"
    label = HANDOFF_STEP_LABELS.get(step, step)
    reason = HANDOFF_REASON_LUCK if step == "luck" else f"把骰子交给你（{skill}）"
    rec = open_pending(state_store, rules, skill, difficulty, 1, reason,
                       source="marker")
    if isinstance(rec, dict) and rec.get("status") == "awaiting_player_roll":
        rec["handoff_step"] = step
        rec["handoff_forced"] = d.get("forced") or ""
        rec["handoff_param_reason"] = d.get("param_reason") or ""
    if trace:
        try:
            _pn = (f" param_reason={d['param_reason']}"
                   if d.get("param_reason") else "")
            trace("engine", "dice_handoff_step",
                  f"交棒参数程序解析：step={step}/{label} skill={skill} "
                  f"difficulty={difficulty}{_pn} rid={rec.get('request_id', '')}")
            if d.get("forced"):
                trace("engine", "dice_handoff_forced",
                      f'handoff_forced="{d["forced"]}" skill={skill} '
                      f'difficulty={difficulty} rid={rec.get("request_id", "")}'
                      f"（完全无线索 → 强制幸运检定，不设不掷出口）")
        except Exception:
            pass
    return rec


# ============================================================
# 注册（由 Engine.__init__ 经 assembly 注入调用）
# ============================================================
def register(gateway, state_store, rules) -> None:
    """注册 dice_check 状态类型 +（非标记协议时）coc__offer_dice 工具。

    标记协议（缺省）：**不注册工具**——交棒是 OOC 通道的一行标记，不是工具调用；
    工具留在表里会与提示词抢交棒权（旧描述写“必须调用本工具”，模型会二选一）。
    COC_DICE_MARKER=0 回退时工具照旧注册（tool 协议 + COC_DICE_PAUSE 两态齐）。
    DICE_MARKER_PARAMS=1：交棒参数改由程序四步阶梯解析，
    同样**不注册** `coc__offer_dice`（工具代码保留，回退可用）——交棒入口只剩标记，
    不留给模型“选工具”的分叉。
    """
    try:
        state_store.register_type(STATE_TYPE, version=1,
                                  description="骰子交棒：pending/resolved（COC_DICE_PAUSE）")
    except Exception:
        # 重复注册 / 版本冲突在 register_type 侧已有语义；这里不阻断装配
        pass
    if marker_enabled() or recheck_enabled() or marker_params_enabled():
        return   # 标记协议 / 回检协议 / 标记带参：不向模型暴露交棒工具
    if gateway.has_tool(TOOL_NAME):
        return

    def coc_offer_dice(args: dict) -> dict:
        """把骰子交给玩家（暂停态）或直接掷（回退态）。"""
        pc = _pc(state_store)
        if pc is None:
            return {"error": "未找到玩家角色实体，无法检定。"}
        skill = str(args.get("skill") or "").strip()
        if not skill:
            return {"error": "缺少 skill（技能名）。"}
        if not enabled():
            # ---- 回退态：直接掷（与 coc__check 同形返回，无 pending）----
            base = int(rules.get_skill_value(pc, skill))
            res = rules.judge(base)
            state_store.append_event(
                actor=_pc_name(pc), target="规则引擎", action=f"{skill}检定",
                detail=f"{res['roll']}/{base} {res['success_level']}")
            return {
                "skill": skill, "skill_value": base, "roll": res["roll"],
                "success_level": res["success_level"], "success": res["success"],
                "hint": _hint(res["success"], skill),
                "dice_mode": "direct",
            }
        # ---- 交棒态：登记 pending，立刻返回（本轮由引擎收尾）----
        return open_pending(state_store, rules, skill,
                            args.get("difficulty"), args.get("count", 1),
                            args.get("reason"), source="tool")

    gateway.register_tool(
        name=TOOL_NAME, source="rule", handler=coc_offer_dice,
        description=OFFER_DESCRIPTION, parameters=OFFER_PARAMETERS)


def _hint(success: bool, skill: str) -> str:
    """回退态的工具提示（与 coc__check 同口径；失败信息纪律单源在 rules_engine，
    此处只做同文案呈现，不改叙事约束）。"""
    if success:
        return "请严格依据该结果叙事；发现应克制、留余地。"
    hint = ("请严格依据该结果叙事。【失败信息纪律】本次检定失败：只允许描写行动过程、"
            "环境静态细节与角色主观感受，不得给出任何内容层面的信息或事件——"
            "NPC 不松口就是真的没有透露，不得借表情、动作或只言片语暗示真相，"
            "也不得出现新的发现或线索。失败的表现是此路不通，而非换一种方式给出答案。")
    if skill in TUNABLE["check_trigger"]["interpretive_skills"]:
        hint += (f"【解读类加严】本次为解读类检定（{skill}）失败：你只能描写可直接观察的行为"
                 f"（对方做了什么、说了什么），不得给出任何心理判断或动机解读"
                 f"——不得写'你感觉到他在隐瞒/他心里另有打算'这类结论；"
                 f"解读失败就是解读失败，判断权留给玩家。")
    return hint


# ============================================================
# 引擎侧协议
# ============================================================
def offer_result(tool_name: str, result: dict) -> dict | None:
    """工具结果是否构成“本次交棒”（引擎据此断轮）。"""
    if tool_name != TOOL_NAME or not isinstance(result, dict):
        return None
    if result.get("status") != "awaiting_player_roll":
        return None
    return result


def pending(state_store) -> dict | None:
    rec = state_store.get_data(STATE_TYPE, PENDING_KEY, None)
    return dict(rec) if isinstance(rec, dict) and rec.get("request_id") else None


def resolved(state_store) -> dict | None:
    rec = state_store.get_data(STATE_TYPE, RESOLVED_KEY, None)
    return dict(rec) if isinstance(rec, dict) and rec.get("request_id") else None


def drop_pending(state_store) -> dict | None:
    """作废 pending（玩家放弃掷骰 / 新轮开始时兜底清理）；幂等。"""
    rec = pending(state_store)
    if rec is None:
        return None
    state_store.set_data(STATE_TYPE, PENDING_KEY, None, source="dice_offer")
    return rec


def check_request(record: dict) -> dict:
    """SSE check_request 事件（前端据它弹中央骰子模态）。"""
    return {
        "type": "check_request",
        "request_id": record["request_id"],
        "skill": record["skill"],
        "difficulty": record["difficulty"],
        "count": record["count"],
        "reason": record.get("reason", ""),
        "target": record.get("target"),
        "base_skill": record.get("base_skill"),
        "round": record.get("round", 0),
    }


def _apply_consequence(state_store, rules, pc, record: dict, *, trace=None) -> None:
    """后果分派：同一骰法 + 不同后果，只对派生值-理智生效。

    口径与 `coc.san_check` 单源（`rules_engine.coc_san_check` 同表同表达式）：
      · 成功 → `san_check.default_loss_success`（缺省 "0"）→ 不扣；
      · 失败 → `san_check.default_loss_fail`（缺省 "1d6"）→ 扣。
    写面：扣减只调统一写入口 `coc.hp_change.resource_change("san")`
    （`delta=-loss`、`source="dice_offer"`、`cause="san_check"`；SAN 唯一写者
    仍是 `rules.set_san`，apply 同一事务），**不新开写口**。
    失败口径按现有：写面不 ok → 直接抛错（`resolve` 照旧失败，不假装已扣）；
    异常原文随 `reason` 给出。`loss=0` 不落写（同值本就不是变动，schema 也拒
    `change_san delta=0`），观测四键照记。
    HP/MP 不在本函数处理（不改既有结算路径，只把「可检」接上）。
    观测面：记录四键 san_before/san_loss/san_loss_expr/san_after；传了 trace 才写事件。
    """
    skill = str(record.get("skill") or "")
    if derived_field(skill) != "san":
        return
    cur = derived_current(pc, skill)
    if cur is None:
        return
    try:
        san_cfg = ((getattr(rules, "cfg", {}) or {}).get("san_check") or {})
        key = "default_loss_success" if record.get("success") else "default_loss_fail"
        expr = str(san_cfg.get(key) or "0").strip()
        loss = int(rules.roll_dice_expr(expr)) if expr not in ("0", "") else 0
    except Exception:      # 表达式坏掉：不伪造扣减，按 0 记并留痕
        expr, loss = "0", 0
    loss = max(0, loss)
    new_san = max(0, cur - loss)
    # set_san 走 rules._state（规则引擎装配时绑定）；未绑（纯函数单测/裸核心）时
    # 把本次 state_store 绑上——apply 事务内写的仍是同一个 set_san，不开第二个写口。
    if getattr(rules, "_state", None) is None:
        try:
            rules._state = state_store
        except Exception:
            return
    if loss:
        from coc import hp_change
        applied = hp_change.resource_change(
            state_store, "san", -loss, cause="san_check", source="dice_offer",
            round_no=record.get("round", 0), rules=rules)
        if not applied.get("ok"):
            reason = str(applied.get("reason") or "")
            if trace:
                try:
                    trace("dice_offer", "san_apply_failed",
                          f'理智检定 SAN 写入失败：{reason} '
                          f'rid={record.get("request_id", "")}')
                except Exception:
                    pass
            raise RuntimeError(f"SAN 结算失败：{reason}")
        # 回读真实 SAN（apply 按 0..san_max clamp）：记录只写写面结果。
        try:
            after_core = (((state_store.get_entity(pc["id"]) or {}).get("data")
                           or {}).get("core") or {})
            new_san = int(after_core.get("san", new_san))
        except Exception:   # noqa: BLE001 - 只读回读失败按本地推算，不炸结算
            pass
    record.update({"san_before": cur, "san_loss": loss, "san_loss_expr": expr,
                   "san_after": new_san})
    if trace:
        try:
            trace("dice_offer", "san_consequence",
                  f'理智检定后果：san_before={cur} loss={loss} '
                  f'san_after={new_san} expr="{expr}" '
                  f'success={bool(record.get("success"))} '
                  f'rid={record.get("request_id", "")}')
        except Exception:
            pass


def resolve(state_store, rules, request_id: str = "", *, trace=None) -> dict:
    """校验 pending → 服务端掷骰 → pending 转 resolved → 落档（返回 resolved 记录）。

    失败抛 `DiceCheckError`（main.py 转 409/404）：无 pending / request_id 不匹配 /
    request_id 已 resolved（后者由调用方先用 `resolved()` 做幂等重放判定）。

    掷完先走**后果分派**（`_apply_consequence`，只对理智生效），
    再落档；记录多 `san_before/san_loss/san_loss_expr/san_after` 四键（观测面）。
    `trace` 可选（引擎侧 bus.trace 现未接；传了才写 trace 事件）。
    """
    rec = pending(state_store)
    if rec is None:
        raise DiceCheckError("no_pending", "现在没有等你掷的骰子。")
    if request_id and str(request_id) != rec["request_id"]:
        raise DiceCheckError("mismatch",
                             "这次掷骰和当前等着的骰子对不上（可能已经掷过了）。")
    pc = _pc(state_store)
    if pc is None:
        raise DiceCheckError("no_pc", "未找到玩家角色实体。")
    _base_rec = rec.get("base_skill")
    if _base_rec in (None, ""):
        _base_rec = base_value(rules, pc, rec["skill"])
    base = int(_base_rec if _base_rec is not None else 0)
    target = int(rec.get("target") or target_value(base, rec["difficulty"]))
    rolls = []
    for _ in range(_norm_count(rec.get("count", 1))):
        res = rules.judge(target, base_skill=base)
        rolls.append({"roll": res["roll"], "level": res["success_level"],
                      "success": bool(res["success"])})
    first = rolls[0]
    overall_ok = all(r["success"] for r in rolls)
    record = {
        **rec,
        "base_skill": base,
        "target": target,
        "rolls": rolls,
        "roll": first["roll"],
        "level": first["level"],
        "success": overall_ok,
        "resolved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": "",
    }
    _apply_consequence(state_store, rules, pc, record, trace=trace)
    record["summary"] = summary_text(record)
    # pending → resolved（同一扩展类型两键；resolved 只留最近一次，供幂等重放）
    state_store.set_data(STATE_TYPE, PENDING_KEY, None, source="dice_offer")
    state_store.set_data(STATE_TYPE, RESOLVED_KEY, record, source="dice_offer")
    state_store.append_event(
        actor=_pc_name(pc), target="规则引擎", action=f"{rec['skill']}检定",
        detail=f"{first['roll']}/{target} {first['level']}（骰子交给玩家：玩家掷）")
    return record


def summary_text(record: dict) -> str:
    """玩家可见的一行结果：`侦查 62/75 常规成功`（多次掷骰按次序列）。"""
    skill = record.get("skill", "")
    target = record.get("target", 0)
    diff = record.get("difficulty", "常规")
    parts = []
    for r in record.get("rolls") or []:
        line = f"{skill} {r['roll']}/{target}"
        if diff != "常规":
            line += f"（{diff}）"
        line += f" {r['level']}"
        parts.append(line)
    return "；".join(parts) if parts else f"{skill} ?/{target}"


def injected_text(record: dict) -> str:
    """注入下一轮的 user 消息（回检协议追加 resume_hint）。

    派生值-理智：追一句 SAN 前/后（客观后果由程序算，叙事由 KP 给；与
    `coc__san_check` 返回同口径）。HP/MP 不追。
    """
    text = f"（骰点结果：{summary_text(record)}）请继续。"
    if "san_after" in record:
        text += (f"\n（理智：{record.get('san_before')} → {record.get('san_after')}，"
                 f"扣 {record.get('san_loss')}）")
    hint = str((record or {}).get("resume_hint") or "").strip()
    if hint:
        text += f"\n（从这句往下接：{hint}）"
    return text


def replay_payload(record: dict) -> dict:
    """同一 request_id 重复 resolve 时的幂等返回（不再开新轮）。"""
    return {
        "type": "check_resolved",
        "request_id": record.get("request_id"),
        "skill": record.get("skill"),
        "difficulty": record.get("difficulty"),
        "count": record.get("count"),
        "reason": record.get("reason", ""),
        "target": record.get("target"),
        "base_skill": record.get("base_skill"),
        "rolls": record.get("rolls") or [],
        "roll": record.get("roll"),
        "level": record.get("level"),
        "success": record.get("success"),
        "summary": record.get("summary") or summary_text(record),
        "replayed": True,
    }


def result_event(record: dict) -> dict:
    """SSE check_resolved 事件（前端显示数字/成败 + 把 dice 卡补成结果）。"""
    payload = replay_payload(record)
    payload["replayed"] = False
    return payload


class DiceCheckError(Exception):
    """resolve 校验失败（main.py 映射 409/404）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ============================================================
# 自测用：不依赖引擎的纯函数面
# ============================================================
def _self_test() -> None:   # pragma: no cover - 手工点检入口
    import random as _r
    _r.seed(7)
    print("enabled:", enabled())
    for d in DIFFICULTY_FACTORS:
        print(f"  技能 75 / {d} → 目标 {target_value(75, d)}")
