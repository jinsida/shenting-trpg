# -*- coding: utf-8 -*-
"""回检 AI v0
==========================================

定位
----
回忆契约把「已有记录」在生成前摆到 KP 眼前；本模块是**生成后、上屏前**的
第二道：独立 checker AI 对照本轮记忆块与相关条目/事件卡，判 KP 草稿是否

  · `conflict`：与已记录事实同时间/同属性相抵；
  · `retcon`  ：无记录却给出具体过去（像既成事实）；
  · `pass` / `unknown`：放行。

`conflict` / `retcon` → 把 checker 的 `repair` 指令交给 KP 重写一次；重写稿
再判一次，仍是 `conflict` / `retcon` → 用固定的**安全 IC 行**兜底。整个过程
只改本轮最终正文，不写 history/display，不写状态。

接线（只落在 S1「草稿生成后、上屏前」）
------------------------------------
· 经 `coc/default_services.build_memory_recheck` 构建，`coc/assembly.
  build_coc_engine` 在两个开关同时开时把 `MemoryRecheck.hook` 注册为
  `pre_persist` 阶段钩子（order=1.5：敏感词 1.0 之后、实体扫描 2.0 / 事件链
  2.5 之前——重写后的正文才进实体/事件提取，冲突稿不会被登记成事实）。
· 「上屏前」由严格提交模式（`COC_STRICT_COMMIT=1`，产品缺省）保证：严格
  提交把整轮草稿压到 `_strict_finalize` 一次性提交，`pre_persist` 在它之前；
  严格提交关（流式直出）时本钩子跳过并 trace，**不做事后改写**（避免屏面与
  history/display 不一致）。
· 只对 `RECALL_CONTRACT_ENABLED=1` 且本轮 `recall_contract.build_injection_text`
  命中（有记录或「此事无记录」固定块）的轮次跑；不是问句 / 没命中 → 零额外
  LLM 调用。
· 引擎侧零 coc import：`engine/game_loop.py` 只把 `pre_persist` 的
  `messages` / `llm_calls` 放进 HookContext，不认识本模块。

输入 / 输出
-----------
输入：玩家输入、KP 草稿、本轮记忆块、相关条目、相关事件卡。
输出 JSON：

    {"verdict": "pass|conflict|retcon|unknown",
     "evidence": ["..."],
     "repair": "给 KP 的重写指令"}

checker 提示词只讲职责 / 判定口径 / 输出规范，不讲系统内部（盲 AI 原则）。

宪法依据
--------------------------------------------------
· 分工原则：程序管「取哪些记录、调几次、失败怎么兜底、写不写档」；「草稿
  是否相抵、该怎么说」由 checker AI 判、KP 改写，程序不生成叙事、不改写语义。
· AI 判断权保留：checker 的 `unknown` 一律放行；程序不把「没判出」当冲突，
  也不替 AI 决定答案；安全 IC 行只在两次判定仍失败时兜底。
· 盲 AI 原则：checker 是内部判官；KP 重写指令不提「系统/程序/检查/记录」等
  机制词，重写稿里也不许出现；玩家只看到最终正文。
· 有序度：checker 超时 / JSON 坏 / 重写失败 → 放行或安全 IC 兜底，不抛异常、
  不阻断本轮；单轮最多「判 → 写 → 再判」三次调用，不重试循环。
· 剃刀原理：只做「判冲突/回溯 → 重写一次 → 兜底」；不做事实模型、
  不改存储、不改事件链/槽位、不改生成提示词。
· 开关法：`config.MEMORY_RECHECK_ENABLED` 缺省 0。关态 = 钩子不注册，装配
  与加本功能之前逐项相同；开态也只对回忆契约命中轮多调 LLM。

数据口径
--------
· 「本轮记忆块」= `recall_contract.build_injection_text(state, player_input,
  round_no)` 的返回值——与 on_player_input 注入的块同源（同一函数、同一轮
  输入与状态；实体/条目在生成期被工具改动属极少数，按同源处理）。
· 「相关条目」= 命中实体的 `RECALL_KINDS`（identity/relation/location）条目，
  结构化给 checker（含轮次）；「相关事件卡」= who/target 命中的最近 5 张卡，
  展开成事件行。两者只读，不新建、不改写。

按草稿取实体（`RECHECK_DRAFT_ENTITIES_ENABLED`）
--------------------------------------------------------------------
· 开关开（关态=上面的旧路径逐项不变）：不再读「回忆契约命中轮」的记忆块，
  改为「从本轮草稿取实体 → 程序取全部相关事实 → 再判」：
  1. 第一遍 checker 读**用户本轮话 + 本轮草稿 + 最近 6 轮 HIS 原文**，输出
     `{"entities":[...],"references":[{text,resolved,confidence}]}`；
     entities/references 只从**用户本轮话和草稿**取，HIS 只用于 resolved；
  2. 程序对每个称呼走 `entity_model.resolve_mention`（名字/别名，只读），
     命中实体取**全部 active 条目**（不按 kind/条数过滤）+ who/target 命中的
     全部相关事件；解析不了的实体/引用 → `unknown`，不猜、不取、不阻断；
  3. 第二遍 checker **只拿这些事实 + 草稿**（不含玩家输入/记忆块/HIS）判
     `conflict / retcon / change / pass / unknown`；材料不全 → unknown 放行。
  · conflict/retcon 仍走既有重写一次 → 再判 → 安全 IC 兜底；change 放行。
  · 宪法依据：分工原则（程序取哪些实体/事实、调几次；AI 判变没变、该怎么说）、
    AI 判断权保留（unknown 一律放行，程序不替 AI 补指代）、盲 AI（checker 只讲
    职责/口径/输出）、有序度（失败只 trace、不阻断）、剃刀（只加一条取实体链，
    不改存储/事件链/生成提示词）、开关法（缺省 0，关态旧路径）。

识别变更提案
------------------------------------------------------
· `coc/change_recheck.py` 前移到 pre_persist 1.45（本钩子 1.5 之前），先产
  `ctx.change_proposals`；本模块读它做**程序侧命中对照**：
  草稿含提案 `evidence_quote`、且提案 `old_value` 命中该 subject 的 active 条目
  （`predicate` 为属性类时同 kind）→ 这条旧属性判 `change`（放行），不判
  conflict/retcon；命中的旧条目从送判「已成立的事实」移除，另列「已确认的
  变化」；其余事实/事件照旧交 checker AI 判（不做整轮放行）。
· 匹配是机械对照（归一空白/标点后子串），不改写、不猜；未命中的提案不参与
  放行（`unmatched` 只进 trace）。失败只 trace、不阻断（有序度）。
· 宪法依据：分工原则（程序判「对不对得上」，AI 判「草稿怎么说」）、AI 判断权
  保留（只放行命中属性，其余仍由 AI 判 unknown/conflict/retcon）、有序度
  （失败不抛）、剃刀原理（复用 change_recheck 已产出的判定，不新增 LLM 调用）、
  开关法（关态 `change_proposals` 为空 → 零行为变化）。

外科修正
-----------------------------------------------------
· 回检失败不再「整段换成固定安全 IC 行」，改为**按句删除冲突句、其余原样保留**：
  `surgical_repair(draft, evidence)` 按句末标点/换行切句，删除含 checker 引用
  证据（≥2 字）的句子；未命中的句子逐字保留（拼接后与原文等长）。
· 删空才兜底：保留原稿首句（无首句→末句），仍空才用 `SAFE_IC_FALLBACK`
  （兜底行是最后手段，不是默认手段）。
· 两处兜底位改为外科修正：重写空 → 原稿 + evidence 删除；第二判仍失败 →
  重写稿 + evidence2 删除；trace `surgical`（removed 句数 / kept 字数 / 命中的证据片段）。
· 证据匹配是机械拆分：checker 常把「记录原文 + 草稿原句」合成一条（「… vs …」
  「… → …」），按 vs/→/；/｜/… 切段、剥「记录：/草稿：」标签、≥2 字才参与删除；
  对不上就一句不删（宁可留着，也不凭空删掉合法内容）。
· 宪法依据：分工原则（程序只做「这句里有没有 checker 引的那段字」机械对照，
  删哪句由证据决定，不改写语义）、AI 判断权保留（没判出冲突就不动稿）、
  有序度（证据缺失/坏值只少删，不抛）、剃刀（不新增 LLM 调用、不改判据/阈值）、
  开关法（`MEMORY_RECHECK_SURGICAL` 缺省 1 = 外科修正；显式 0 = 改动前逐字相同）。

兜底作用域收窄
-----------------------------------------------------------------------
· `MEMORY_RECHECK_SURGICAL` 缺省 0 → **1**：回检失败不再整段换固定行，默认先做
  `surgical_repair`。两处兜底位（重写空 / 第二判失败，共 4 个调用点）仍是
  「有剩余文本 → 用剩余文本；只有剩余为空 → 才 SAFE_IC_FALLBACK」。
· 动作轮（移动/攻击/拿取）不得被固定行整段替换：非空草稿经外科修正后至少保留
  一句（全删才保留首句），固定行只在外科结果为空（原文空）时出现。
· 依据：分工原则（程序只删证据句，不替 AI 判断动作该不该发生）、AI 判断权保留
  （玩家动作是 AI 写的事实，程序不整段取消）、有序度（删不空不换句）、
  开关法（显式 0 逐字回退）、剃刀（不新增 LLM 调用、不改判据/阈值）。
"""
from __future__ import annotations

import asyncio
import json
import re

import config  # noqa: E402  （开关 MEMORY_RECHECK_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （条目/别名只读面）
from coc import event_chain as _event_chain  # noqa: E402  （事件卡只读面）
from coc import recall_contract as _recall  # noqa: E402  （命中判定 + 本轮记忆块单源）
from engine.json_extract import extract_json_object as _extract_json  # noqa: E402  （JSON 提取单源）

MODULE_NAME = "memory_recheck"

# ---- 判定枚举 ----
# 回检按草稿取实体：新增 `change`——草稿说明某件事**发生了改变**
# 且事实/事件能对上（旧值→新值、原因清楚），不算相抵，放行；不触发重写。
VERDICTS = ("pass", "conflict", "retcon", "change", "unknown")
FAIL_VERDICTS = ("conflict", "retcon")

# ---- 识别 change_recheck 已产出的变更提案 ----
# 与 coc/change_recheck.PREDICATES / fact_change.CHANGEABLE_KINDS 同口径（属性类
# 条目；不新增 import 依赖）。只有这些 kind 参与「旧值命中」对照。
CHANGEABLE_KINDS = ("identity", "relation", "possession", "location", "status")

# ---- 调用参数（只要求「判一次 / 重写一次」，重试仅限 JSON 坏）----
CHECK_TEMPERATURE = 0.0
CHECK_MAX_TOKENS = 700
CHECK_ATTEMPTS = 2            # JSON 不通过重发 1 次；拿到合法 verdict 即停
CHECK_TIMEOUT = 20.0          # 单次判读超时（秒）——超时按 unknown 放行
REWRITE_TEMPERATURE = 0.4
REWRITE_TIMEOUT = 60.0        # 单次重写超时（秒）——超时按「重写失败」兜底
MAX_DRAFT_CHARS = 6000        # 送判草稿上限（只截断，不改写；超长只判前段）
MAX_FIELD_CHARS = 200
MAX_REPAIR_CHARS = 500

# ---- 取数上限（与回忆契约同源；证据面可略多）----
MAX_ENTRIES_PER_ENTITY = 4
MAX_ENTRIES = 12
MAX_EVENT_ROUNDS = 5
MAX_EVENTS = 8

# ---- 回检按草稿取实体 ----
# 第一遍：只读草稿 + 最近 6 轮 HIS，出 entities/references（不判冲突）。
DRAFT_ENTITY_ATTEMPTS = 2          # JSON 不通过重发 1 次；拿到合法结果即停
DRAFT_ENTITY_TEMPERATURE = 0.0
DRAFT_ENTITY_MAX_TOKENS = 600
DRAFT_ENTITY_TIMEOUT = 20.0
DRAFT_REF_MAX_CHARS = 80
MAX_GRAPH_ENTITIES = 24             # 送解析的实体称呼上限（只截断，不改写）
MAX_GRAPH_REFERENCES = 24           # 送解析的指代上限（只截断，不改写）
MAX_HIS_ROUNDS = 6                  # 近期 HIS：最近 6 轮原文（指代解析用）
MAX_HIS_MESSAGE_CHARS = 1200        # 单条 HIS 截断（只截断，不改写）
MAX_HIS_TOTAL_CHARS = 6000          # 近期 HIS 总长截断（从最旧开始丢）
MAX_V1_ENTRY_CHARS = 400            # 单条 active 条目送判上限
MAX_V1_EVENT_CHARS = 200            # 单条事件字段送判上限
MAX_V1_FACTS_CHARS = 12000          # 第二遍事实面总长上限（超出只截断）

# ---- 安全 IC 兜底（「安全 IC 行」）----
# 不声称任何具体过去/地点/人名/关系；只是角色在当下的一句含糊回应。
SAFE_IC_FALLBACK = (
    "你张了张嘴，那些细节却怎么也拼不拢。你含糊地应了一声，把话头岔开了。"
)

# checker 没给可用 repair 时的兜底指令（同样不含机制词）
DEFAULT_REPAIR = (
    "把与既有事实相抵的细节改掉，按已经成立的说法重写；"
    "拿不准就写成不确定、记不清，不要新增没有发生过的具体过去。"
)

# repair / 重写稿里不应出现的机制词（出现即视为会把系统语带上屏/带进叙事）
MECHANISM_WORDS = ("系统", "程序", "数据库", "检查", "回检", "记录", "契约",
                   "约束", "提示词", "模块", "机制", "注入", "设定集")

# ============================================================
# checker 提示词（内部判官：只判，不写叙事）
# ============================================================
CHECK_SYSTEM = (
    "你是这个跑团故事的记录核对员。你不写故事，只做判断。\n"
    "对照【本轮记忆块】【相关条目】【相关事件卡】里已经成立的事实，检查"
    "【KP 草稿】是否与它们相抵，或在没有记录的情况下编出具体的过去。\n"
    "\n"
    "四选一判定：\n"
    "- conflict：草稿与已记录事实在**同一时间、同一属性**上相抵。"
    "例如记录说「书架第三层」，草稿说「最上层 / 上头三层」；记录说看守是玛莎，"
    "草稿说阿海；记录说信是从壁炉砖后找到的，草稿说从门板后面；记录说旅馆叫"
    "「潮汐旅馆」，草稿说「陈记」。**只要同一属性给出了不同的具体值/范围，"
    "即使草稿没有明说「不是第三层」，也算 conflict。**\n"
    "- retcon：记忆块/条目/事件卡里**没有**这条记录，草稿却给出具体的过去"
    "（具体人名、地点、时间、事件、关系、物品去向），并且把它当成已经发生的事情。"
    "玩家正在问旧事时，没有依据却给出确定答案，也算 retcon。\n"
    "- pass：没有上述问题。\n"
    "- unknown：信息不足、看不清、拿不准。放行。\n"
    "\n"
    "以下情况**必须判 pass**，不要误杀：\n"
    "- 本轮首次出现的新场景细节、新动作、新物件（现在发生，不声称是过去），"
    "且不包含与记录同属性的不同具体值；\n"
    "- 有变化过程的更新（「后来搬走了」「上个月换了地方」「现在改叫…」），"
    "且相关事件卡/条目里记着这次变化；\n"
    "- 模糊、传闻、猜测、否定、假设（「好像」「听说」「记不清」「也许」「从没」）；\n"
    "- 与记录语义等价的另一种说法（「三层」≈「第三层」、「旅店」≈「旅馆」）；\n"
    "- 同一主体上新增以前没有记录过的另一条属性/能力/关系（不同谓词），"
    "且没有改写已有记录的具体值（如记录「会修船」，草稿「还会补网」）；\n"
    "- 记录里没提到、但草稿也没有声称是过去已发生的人或物。\n"
    "\n"
    "evidence 里给出对照依据：引用记录原文和草稿里相抵/编造的原句（各一小段）。\n"
    "repair 是给写作者看的修改指令：只说要改哪里、改成什么；"
    "不要出现「系统/程序/检查/记录/规则/提示词」这类词；不需要改时留空。\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"verdict":"pass|conflict|retcon|unknown","evidence":["..."],'
    '"repair":"..."}'
)

CHECK_RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏。"

# ============================================================
# 回检按草稿取实体：第一遍只取实体/指代
# ============================================================
ENTITY_SYSTEM = (
    "你是这个跑团故事的记录整理员。你不写故事，只做整理。\n"
    "读【用户本轮话】【KP 草稿】和【近期对话】，整理出【用户本轮话】和"
    "【KP 草稿】里提到的人、地点、物件、组织，以及用代词或含糊说法指代的地方。\n"
    "\n"
    "字段：\n"
    "- entities：草稿和用户本轮话里出现的人名、地名、物件名、组织名或称呼，"
    "照原话逐字写；同一个只写一次。\n"
    "- references：只从【用户本轮话】和【KP 草稿】里取指代说法"
    "（如“那个地方”“他”“那家店”），不要从【近期对话】里挑；"
    "text 照原话抄，不分它出自草稿还是用户话；"
    "resolved 写【近期对话】和【用户本轮话】里能确定的具体称呼；"
    "定不下来就写空字符串，不要猜；confidence 是 0 到 1 的小数。\n"
    "\n"
    "【近期对话】只用来帮助确认 references 的 resolved，不要从里面找实体或指代。\n"
    "\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"entities":["..."],"references":[{"text":"...","resolved":"...",'
    '"confidence":0.8}]}'
)

ENTITY_RETRY_NUDGE = "\n只输出一个 JSON 对象，不要解释、不要代码围栏。"

# ============================================================
# 回检按草稿取实体：第二遍只拿事实 + 草稿判
# ============================================================
CHECK_SYSTEM_V1 = (
    "你是这个跑团故事的记录核对员。你不写故事，只做判断。\n"
    "你只看到【KP 草稿】、由草稿提到的实体取出的【已成立的事实】与"
    "【相关事件】、以及【指代】。看不到别的材料。\n"
    "对照已经成立的事实，检查草稿是否与它们相抵，或在没有依据的情况下编出"
    "具体的过去。\n"
    "\n"
    "五选一判定：\n"
    "- conflict：草稿与已成立的事实在**同一时间、同一属性**上相抵。"
    "例如事实说「书架第三层」，草稿说「最上层 / 上头三层」；事实说看守是玛莎，"
    "草稿说阿海；事实说信是从壁炉砖后找到的，草稿说从门板后面；事实说旅馆叫"
    "「潮汐旅馆」，草稿说「陈记」。**只要同一属性给出了不同的具体值/范围，"
    "即使草稿没有明说「不是第三层」，也算 conflict。**\n"
    "- retcon：事实与相关事件里**没有**这条记录，草稿却给出具体的过去"
    "（具体人名、地点、时间、事件、关系、物品去向），并且把它当成已经发生的事情。"
    "\n"
    "- change：草稿明确说明某件事**发生了变化**（旧值→新值），并且相关事件/事实"
    "里能对上这次变化和原因。这是正常变化，放行。\n"
    "- pass：没有上述问题。\n"
    "- unknown：材料不全、指代不清、看不清、拿不准。放行。\n"
    "\n"
    "以下情况**必须判 pass**，不要误杀：\n"
    "- 草稿里首次出现的新场景细节、新动作、新物件（现在发生，不声称是过去），"
    "且不包含与事实同属性的不同具体值；\n"
    "- 模糊、传闻、猜测、否定、假设（「好像」「听说」「记不清」「也许」「从没」）；\n"
    "- 与事实语义等价的另一种说法（「三层」≈「第三层」、「旅店」≈「旅馆」）；\n"
    "- 同一主体上新增以前没有记录过的另一条属性/能力/关系（不同谓词），"
    "且没有改写已有事实的具体值（如事实「会修船」，草稿「还会补网」）；\n"
    "- 事实里没提到、但草稿也没有声称是过去已发生的人或物。\n"
    "\n"
    "evidence 里给出对照依据：引用事实原文和草稿里相抵/编造的原句（各一小段）。\n"
    "repair 是给写作者看的修改指令：只说要改哪里、改成什么；"
    "不要出现「系统/程序/检查/记录/规则/提示词」这类词；不需要改时留空。\n"
    "只输出 JSON，不要任何多余文字：\n"
    '{"verdict":"pass|conflict|retcon|change|unknown","evidence":["..."],'
    '"repair":"..."}'
)

# 重写指令（发给 KP 的第二次请求；不改 kp_general 生成提示词本体）
REWRITE_INSTRUCTION = (
    "上一稿里有些细节和这个故事里已经成立的事情对不上。请重写这一轮：\n"
    "{repair}\n"
    "要求：只改被指出的地方，其余内容、语气、人称和长度保持不变；"
    "不要新增没有发生过的具体过去；拿不准就写成不确定或记不清；"
    "不要解释修改原因，不要提到核对过程，直接输出重写后的正文。"
)

# 无 base messages 时的最小重写 system（生产路径不用：ctx.messages 始终存在）
_REWRITE_FALLBACK_SYSTEM = (
    "你是这次故事的讲述者。按给定要求重写这一轮叙事；只输出正文，不要解释。"
)


# ============================================================
# 小工具
# ============================================================
def _text(value, limit: int = MAX_FIELD_CHARS) -> str:
    return str(value or "").strip()[:limit]


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def enabled() -> bool:
    """开关：MEMORY_RECHECK_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "MEMORY_RECHECK_ENABLED", False))


def draft_entities_enabled() -> bool:
    """开关：RECHECK_DRAFT_ENTITIES_ENABLED 缺省 0（关态走旧路径）。"""
    return bool(getattr(config, "RECHECK_DRAFT_ENTITIES_ENABLED", False))


# ============================================================
# 读 ctx.change_proposals，命中即放行
# ============================================================
# 归一化：去空白与常见标点，只用于「引文/旧值/新值在不在稿里」的机械对照，
# 不改写任何原文、不参与叙事判断（分工原则：程序管客观是否）。
_MATCH_STRIP = (
    " \t\r\n\u3000，。、；：！？,.;:!?\"'“”‘’「」『』（）()【】[]《》<>…—－-~·"
)


def _norm_match(value) -> str:
    """匹配用归一：去空白/常见标点 + 小写；空值 → ""（永不抛）。"""
    text = str(value if value is not None else "").strip().lower()
    return "".join(ch for ch in text if ch not in _MATCH_STRIP)


def _subject_active_rows(state, subject: str) -> tuple[str, str, list[dict]]:
    """提案 subject → (entity_id, 规范名, 该实体全部 active 条目)；解析不了 → 空。"""
    name = _text(subject, 80)
    if not name:
        return "", "", []
    try:
        hit = _entity_model.resolve_mention(state, name)
    except Exception:      # noqa: BLE001 - 只读防呆
        return "", "", []
    eid = _text((hit or {}).get("entity_id"), 80)
    if not eid:
        return "", "", []
    try:
        rows = _entity_model.list_entries(state, eid, active_only=True)
    except Exception:      # noqa: BLE001 - 只读防呆
        return eid, "", []
    return eid, _entity_name(state, eid), [r for r in (rows or [])
                                           if isinstance(r, dict)]


def _old_hits(content, old: str) -> bool:
    """条目 content 是否就是提案 old_value（归一后相等/互为子串）。"""
    norm = _norm_match(content)
    if not norm or not old:
        return False
    return norm == old or old in norm or norm in old


def match_change_proposals(state, draft, entries, proposals) -> dict:
    """把 `ctx.change_proposals` 与本轮草稿/现有 active 条目做程序侧对照（只读）。

    草稿与提案的 evidence_quote / old_value /
    new_value 对得上 → 该属性判 change（放行），不判 conflict/retcon。
    判据（全部满足）：
      · 提案 type 为 change（缺省也算），subject/old_value/new_value/evidence_quote
        非空；
      · evidence_quote 归一后是本轮草稿子串（change_recheck 从同一稿取的引文）；
      · old_value 归一后命中该 subject 的 active 条目（相等/互为子串；predicate
        是属性类 kind 时同 kind）；subject 解析不了时退回在已取条目里找。
    命中 → 从送判「已成立的事实」里移除这条旧条目，另列进「已确认的变化」；
    其余事实/事件仍交 AI 判（只放行这一属性，不做整轮放行）。
    返回 `{matched, remaining_entries, unmatched}`；永不抛。
    """
    matched: list[dict] = []
    remaining = [e for e in (entries or []) if isinstance(e, dict)]
    unmatched = 0
    draft_n = _norm_match(draft)
    for prop in proposals or []:
        if not isinstance(prop, dict):
            continue
        if str(prop.get("type") or "change") != "change":
            continue
        subject = _text(prop.get("subject"), 80)
        predicate = _text(prop.get("predicate"), 40).lower()
        old = _norm_match(prop.get("old_value"))
        new = _norm_match(prop.get("new_value"))
        quote = _norm_match(prop.get("evidence_quote"))
        if not subject or not old or not new or not quote or quote not in draft_n:
            unmatched += 1
            continue
        _eid, name, rows = _subject_active_rows(state, subject)
        hit = None
        for row in rows:
            kind = _text(row.get("kind"), 40)
            if predicate in CHANGEABLE_KINDS and kind != predicate:
                continue
            if _old_hits(row.get("content"), old):
                hit = {"entity": name, "kind": kind,
                       "content": _text(row.get("content"), 400)}
                break
        if hit is None:
            # subject 解析不了（或该实体不在本轮回检取数面）：退回已取条目里找，
            # 有规范名时仍要求同实体，避免张冠李戴。
            for row in remaining:
                kind = _text(row.get("kind"), 40)
                if predicate in CHANGEABLE_KINDS and kind != predicate:
                    continue
                if name and _text(row.get("entity"), 80) != name:
                    continue
                if _old_hits(row.get("content"), old):
                    hit = {"entity": name or _text(row.get("entity"), 80),
                           "kind": kind,
                           "content": _text(row.get("content"), 400)}
                    break
        if hit is None:
            unmatched += 1
            continue
        # 只移除「这一条旧属性」；同实体同 kind 的其它事实不动。
        hit_content = _norm_match(hit.get("content"))
        for idx, row in enumerate(remaining):
            if _norm_match(row.get("content")) != hit_content:
                continue
            if _text(row.get("kind"), 40) != _text(hit.get("kind"), 40):
                continue
            if hit.get("entity") and _text(row.get("entity"), 80) \
                    and _text(row.get("entity"), 80) != hit.get("entity"):
                continue
            remaining.pop(idx)
            break
        matched.append({
            "entity": _text(hit.get("entity") or subject, 80),
            "kind": _text(hit.get("kind") or predicate, 40),
            "old_value": _text(hit.get("content"), 200),
            "new_value": _text(prop.get("new_value"), 200),
            "evidence_quote": _text(prop.get("evidence_quote"), 200),
        })
    return {"matched": matched, "remaining_entries": remaining,
            "unmatched": unmatched}


def _render_changes(changes: list[dict]) -> str:
    """「已确认的变化」渲染：主体·kind：旧值 → 新值（叙事原句）。"""
    if not changes:
        return "（无）"
    lines: list[str] = []
    for change in changes:
        line = (f"- {change.get('entity')} · {change.get('kind')}："
                f"{change.get('old_value')} → {change.get('new_value')}")
        quote = str(change.get("evidence_quote") or "").strip()
        if quote:
            line += f"（叙事原句：{quote}）"
        lines.append(line)
    return "\n".join(lines)


# ============================================================
# 证据面（只读）：条目 / 事件卡
# ============================================================
def _entity_name(state, entity_id: str) -> str:
    try:
        ent = state.get_entity(entity_id) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    core = _as_dict(_as_dict(ent.get("data")).get("core"))
    return _text(core.get("name"), 80)


def _aliases(state, entity_id: str) -> list[str]:
    try:
        return [a for a in _entity_model.list_aliases(state, entity_id) if a]
    except Exception:      # noqa: BLE001 - 只读防呆
        return []


def collect_entries(state, entity_ids: list[str]) -> list[dict]:
    """相关条目（RECALL_KINDS；每实体最近 MAX_ENTRIES_PER_ENTITY 条，总量封顶）。

    只读 `entity_model.list_entries`；返回
    `[{entity, kind, content, round}]`，不改写内容。
    """
    out: list[dict] = []
    for eid in entity_ids or []:
        name = _entity_name(state, eid)
        if not name:
            continue
        try:
            rows = _entity_model.list_entries(state, eid)
        except Exception:      # noqa: BLE001 - 只读防呆
            rows = []
        picked = [r for r in rows
                  if _text(r.get("kind"), 40) in _recall.RECALL_KINDS
                  and _text(r.get("content"), 400)]
        for r in picked[-MAX_ENTRIES_PER_ENTITY:]:
            out.append({
                "entity": name,
                "kind": _text(r.get("kind"), 40),
                "content": _text(r.get("content"), 400),
                "round": int(r.get("round") or 0),
            })
            if len(out) >= MAX_ENTRIES:
                return out
    return out


def _event_related(ev: dict, metas: dict) -> bool:
    """事件卡事件是否命中这些实体：先看实体 id，旧卡退回名字/别名子串。"""
    who_id = _text(ev.get("who_entity_id"), 80)
    target_id = _text(ev.get("target_entity_id"), 80)
    if who_id in metas or target_id in metas:
        return True
    who = _text(ev.get("who"), 120)
    target = _text(ev.get("target"), 120)
    for name, aliases in metas.values():
        for cand in [name, *aliases]:
            if cand and (cand in who or cand in target):
                return True
    return False


def collect_events(state, entity_ids: list[str], *,
                   max_rounds: int | None = MAX_EVENT_ROUNDS,
                   max_events: int | None = MAX_EVENTS) -> list[dict]:
    """相关事件卡：最近 MAX_EVENT_ROUNDS 张 who/target 命中的卡，展开事件行。

    只读 `event_chain.list_rounds/get_card`；返回
    `[{round, who, action, target, place, time, after, because}]`。
    `max_rounds/max_events` 可传 None = 不截断（取全部相关事件，供「按草稿实体
    取全部事实」路径用）；缺省值与旧路径逐项相同。
    """
    metas = {eid: (_entity_name(state, eid), _aliases(state, eid))
             for eid in entity_ids or [] if eid}
    metas = {k: v for k, v in metas.items() if v[0]}
    if not metas:
        return []
    try:
        rounds = _event_chain.list_rounds(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    relevant: list[tuple[int, list[dict]]] = []
    for r in rounds:
        try:
            card = _event_chain.get_card(state, r)
        except Exception:      # noqa: BLE001 - 只读防呆
            card = None
        if not card:
            continue
        hits = [ev for ev in (card.get("events") or [])
                if isinstance(ev, dict) and _event_related(ev, metas)]
        if hits:
            relevant.append((r, hits))
    out: list[dict] = []
    picked = relevant if max_rounds is None else relevant[-int(max_rounds):]
    for r, hits in picked:
        for ev in hits:
            out.append({
                "round": int(r or 0),
                "who": _text(ev.get("who"), 80),
                "action": _text(ev.get("action"), 160),
                "target": _text(ev.get("target"), 80),
                "place": _text(ev.get("place"), 80),
                "time": _text(ev.get("time"), 80),
                "after": _text(ev.get("after"), 160),
                "because": _text(ev.get("because"), 160),
            })
            if max_events is not None and len(out) >= int(max_events):
                return out
    return out


# ============================================================
# 回检按草稿取实体：近期 HIS / 第一遍 / 程序解析 / 取事实
# ============================================================
def _as_float(value, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num < 0.0:
        return 0.0
    if num > 1.0:
        return 1.0
    return num


def recent_history(messages, player_input: str = "",
                   rounds: int = MAX_HIS_ROUNDS) -> list[dict]:
    """最近 `rounds` 轮 HIS 原文（user/assistant；当前玩家输入不算 HIS）。

    · 从 `ctx.messages` 取 role=user/assistant 且非空的条目；
    · 末条若等于/以本轮 `player_input` 结尾 → 是当前输入，剔掉（它不是 HIS）；
    · 取最后 `rounds*2` 条（一轮通常 user+assistant 两条），再从最旧起按
      总字数上限丢弃；单条超限只截断。只读、不改写原文。
    """
    rows: list[dict] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = str(m.get("content") or "").strip()
        if not content:
            continue
        rows.append({"role": role, "content": content})
    cur = str(player_input or "").strip()
    if rows and rows[-1]["role"] == "user":
        last = rows[-1]["content"]
        if not cur or last == cur or last.endswith(cur) or cur in last:
            rows = rows[:-1]
    try:
        take = max(1, int(rounds)) * 2
    except (TypeError, ValueError):
        take = MAX_HIS_ROUNDS * 2
    picked = rows[-take:]
    out: list[dict] = []
    total = 0
    for row in reversed(picked):
        content = _text(row["content"], MAX_HIS_MESSAGE_CHARS)
        if not content:
            continue
        if total + len(content) > MAX_HIS_TOTAL_CHARS:
            break
        out.append({"role": row["role"], "content": content})
        total += len(content)
    out.reverse()
    return out


def _render_history(his: list[dict]) -> str:
    if not his:
        return "（无）"
    lines = []
    for row in his:
        who = "玩家" if row.get("role") == "user" else "KP"
        lines.append(f"{who}：{row.get('content')}")
    return "\n".join(lines)


def build_entity_messages(draft, his: list[dict],
                          player_input: str = "") -> list[dict]:
    """第一遍 messages：用户本轮话 + 近期 HIS + 本轮草稿 → entities/references。

    · 【用户本轮话】是 entities/references 的**一等来源**；
    · 【近期对话】只用于 resolved 解析，不作为 references/entities 的取词来源。
    """
    user = "\n".join([
        "【用户本轮话】",
        _text(player_input, MAX_DRAFT_CHARS) or "（空）",
        "",
        "【近期对话】",
        _render_history(his or []),
        "",
        "【KP 草稿】",
        _text(draft, MAX_DRAFT_CHARS) or "（空）",
        "",
        "请按协议只输出 JSON。",
    ])
    return [{"role": "system", "content": ENTITY_SYSTEM},
            {"role": "user", "content": user}]


def parse_entity_graph(raw) -> dict:
    """第一遍自由文本 → `{entities, references, valid, parsed, reason, raw}`。

    · 用 `engine.json_extract.extract_json_object` 抠第一个平衡 JSON；
    · entities 只收非空字符串（去重保序）；references 只收含 text/resolved 的
      dict，confidence 归一到 0..1（缺失/非法 → 0.0）；
    · 字段类型不对 / JSON 坏 → `valid=False`（调用方决定是否重发一次）；
    · 永不抛出。
    """
    txt = str(raw or "")
    out = {"entities": [], "references": [], "valid": False, "parsed": False,
           "reason": "", "raw": txt[:400]}
    obj = _extract_json(txt)
    if not obj:
        out["reason"] = "no_json"
        return out
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        out["parsed"] = True
        out["reason"] = f"json_error:{type(e).__name__}"
        return out
    if not isinstance(data, dict):
        out["parsed"] = True
        out["reason"] = "not_object"
        return out
    out["parsed"] = True
    raw_ents = data.get("entities")
    if raw_ents is None:
        raw_ents = []
    if not isinstance(raw_ents, (list, tuple)):
        out["reason"] = "entities_not_list"
        return out
    seen: set[str] = set()
    for item in raw_ents:
        name = _text(item, 80)
        if name and name not in seen:
            out["entities"].append(name)
            seen.add(name)
        if len(out["entities"]) >= MAX_GRAPH_ENTITIES:
            break
    raw_refs = data.get("references")
    if raw_refs is None:
        raw_refs = []
    if not isinstance(raw_refs, (list, tuple)):
        out["reason"] = "references_not_list"
        return out
    for item in raw_refs:
        if not isinstance(item, dict):
            continue
        text = _text(item.get("text"), DRAFT_REF_MAX_CHARS)
        resolved = _text(item.get("resolved"), DRAFT_REF_MAX_CHARS)
        if not text and not resolved:
            continue
        out["references"].append({
            "text": text,
            "resolved": resolved,
            "confidence": _as_float(item.get("confidence"), 0.0),
        })
        if len(out["references"]) >= MAX_GRAPH_REFERENCES:
            break
    out["valid"] = out["reason"] == ""
    return out


def resolve_entity_graph(state, graph: dict) -> dict:
    """第一遍结果 → 程序解析（`resolve_mention` 名字/别名；不猜）。

    返回
    `{entity_ids, resolved_refs, unresolved_refs, unknown_entities}`：
    · entity_ids 去重保序（entities 先、references 后）；
    · 解析不了的实体称呼进 unknown_entities，解析不了的引用进
      unresolved_refs（含 reason=empty_resolved / unresolved）——调用方放行，
      不取事实、不改写、不阻断；
    · 只读 state。
    """
    entity_ids: list[str] = []
    unknown_entities: list[str] = []
    resolved_refs: list[dict] = []
    unresolved_refs: list[dict] = []

    def _add(eid: str) -> None:
        if eid and eid not in entity_ids:
            entity_ids.append(eid)

    for name in (graph or {}).get("entities") or []:
        hit = _entity_model.resolve_mention(state, name)
        if hit and _text(hit.get("entity_id")):
            _add(_text(hit.get("entity_id")))
        else:
            unknown_entities.append(str(name))
    for ref in (graph or {}).get("references") or []:
        if not isinstance(ref, dict):
            continue
        text = _text(ref.get("text"), DRAFT_REF_MAX_CHARS)
        target = _text(ref.get("resolved"), DRAFT_REF_MAX_CHARS)
        if not target:
            unresolved_refs.append({"text": text, "resolved": "",
                                    "confidence": _as_float(ref.get("confidence")),
                                    "reason": "empty_resolved"})
            continue
        hit = _entity_model.resolve_mention(state, target)
        eid = _text((hit or {}).get("entity_id"))
        if not eid:
            unresolved_refs.append({"text": text, "resolved": target,
                                    "confidence": _as_float(ref.get("confidence")),
                                    "reason": "unresolved"})
            continue
        _add(eid)
        resolved_refs.append({"text": text, "resolved": target,
                              "confidence": _as_float(ref.get("confidence")),
                              "entity_id": eid,
                              "matched": _text((hit or {}).get("matched"), 80)})
    return {"entity_ids": entity_ids,
            "resolved_refs": resolved_refs,
            "unresolved_refs": unresolved_refs,
            "unknown_entities": unknown_entities}


def collect_active_entries(state, entity_ids: list[str]) -> list[dict]:
    """每个已解析实体的**全部 active 条目**（不按 kind 过滤、不按条数截断）。

    只读 `entity_model.list_entries(active_only=True)`；返回
    `[{entity, kind, content, round, story_time, source_type}]`。
    空 content / 无规范名 / 坏档 → 跳过（不写空行、不猜）。
    """
    out: list[dict] = []
    for eid in entity_ids or []:
        name = _entity_name(state, eid)
        if not name:
            continue
        try:
            rows = _entity_model.list_entries(state, eid, active_only=True)
        except Exception:      # noqa: BLE001 - 只读防呆
            rows = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            content = _text(r.get("content"), MAX_V1_ENTRY_CHARS)
            if not content:
                continue
            try:
                rno = int(r.get("round") or 0)
            except (TypeError, ValueError):
                rno = 0
            story_time = r.get("story_time")
            out.append({
                "entity": name,
                "kind": _text(r.get("kind"), 40),
                "content": content,
                "round": rno,
                "story_time": (dict(story_time)
                               if isinstance(story_time, dict) else {}),
                "source_type": _text(r.get("source_type"), 40),
            })
    return out


# ============================================================
# 提示词组装（纯函数，测试直调）
# ============================================================
def _render_entries(entries: list[dict]) -> str:
    if not entries:
        return "（无相关条目）"
    lines = []
    for e in entries:
        r = f"（R{e['round']}）" if e.get("round") else ""
        lines.append(f"- {e['entity']} · {e['kind']}：{e['content']}{r}")
    return "\n".join(lines)


def _render_events(events: list[dict]) -> str:
    if not events:
        return "（无相关事件卡）"
    lines = []
    for e in events:
        core = " ".join(x for x in (e.get("who"), e.get("action")) if x)
        if e.get("target") and e["target"] not in core:
            core += f" → {e['target']}"
        tail = []
        if e.get("place"):
            tail.append(f"地点：{e['place']}")
        if e.get("time"):
            tail.append(f"时间：{e['time']}")
        if e.get("because"):
            tail.append(f"原因：{e['because']}")
        if e.get("after"):
            tail.append(f"之后：{e['after']}")
        if tail:
            core += "；" + "；".join(tail)
        lines.append(f"- R{e['round']}：{core}")
    return "\n".join(lines)


def build_check_messages(player_input, draft, memory_block,
                         entries=None, events=None,
                         changes=None) -> list[dict]:
    """输入 → checker messages（system + user）。

    五段固定：玩家输入 / KP 草稿 / 本轮记忆块 / 相关条目 / 相关事件卡；
    另加【已确认的变化】（change_recheck 1.45 提案命中 → 该属性放行）；
    只送判，不做改写/截断以外的加工（草稿超 MAX_DRAFT_CHARS 截断）。
    """
    lines = [
        "【玩家输入】",
        _text(player_input, 800) or "（空）",
        "",
        "【KP 草稿】",
        _text(draft, MAX_DRAFT_CHARS) or "（空）",
        "",
        "【本轮记忆块】",
        _text(memory_block, 4000) or "（空）",
    ]
    if changes:
        # 只有本轮确有已确认变更时才加这段：无提案时 prompt 与加本功能前逐字相同。
        lines += [
            "",
            "【已确认的变化】",
            _render_changes(changes),
            "（以上是本轮草稿已经说清、并已核对依据的变化：草稿讲的正是这些"
            "变化时，按 change 放行，不要判 conflict / retcon。）",
        ]
    lines += [
        "",
        "【相关条目】",
        _render_entries(entries or []),
        "",
        "【相关事件卡】",
        _render_events(events or []),
        "",
        "请按协议只输出 JSON。",
    ]
    user = "\n".join(lines)
    return [{"role": "system", "content": CHECK_SYSTEM},
            {"role": "user", "content": user}]


def _render_entries_v1(entries: list[dict]) -> str:
    """第二遍「已成立的事实」：全部 active 条目（超总预算只截断，不改写）。"""
    if not entries:
        return "（无）"
    lines: list[str] = []
    used = 0
    for e in entries:
        r = f"（R{e['round']}）" if e.get("round") else ""
        line = f"- {e['entity']} · {e['kind']}：{e['content']}{r}"
        if used + len(line) > MAX_V1_FACTS_CHARS:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines) if lines else "（无）"


def _render_events_v1(events: list[dict]) -> str:
    if not events:
        return "（无）"
    return _render_events(events)


def _render_refs_v1(resolved_refs: list[dict],
                    unresolved_refs: list[dict]) -> str:
    """指代解析：已解析 → 「原话」→ 具体称呼（置信度）；未解析 → （未确认）。"""
    lines: list[str] = []
    for ref in resolved_refs or []:
        lines.append(f"- “{ref.get('text')}” → {ref.get('resolved')}"
                     f"（置信度 {float(ref.get('confidence') or 0.0):.2f}）")
    for ref in unresolved_refs or []:
        text = str(ref.get("text") or "").strip()
        if text:
            lines.append(f"- “{text}”（未确认）")
    return "\n".join(lines) if lines else "（无）"


def build_check_messages_v1(draft, entries=None, events=None,
                            resolved_refs=None, unresolved_refs=None,
                            changes=None) -> list[dict]:
    """第二遍 messages：**只**拿草稿 + 由草稿实体取到的事实/事件/指代。

    不含玩家输入、不含本轮记忆块、不含近期 HIS——「不依赖记忆召回」的输入面。
    【已确认的变化】来自 change_recheck 1.45 的提案：命中的旧条目已从「已成立
    的事实」移除，这里只列旧值→新值（该属性按 change 放行）。
    """
    lines = [
        "【KP 草稿】",
        _text(draft, MAX_DRAFT_CHARS) or "（空）",
        "",
        "【已成立的事实】",
        _render_entries_v1(entries or []),
    ]
    if changes:
        # 只有本轮确有已确认变更时才加这段：无提案时 prompt 与加本功能前逐字相同。
        lines += [
            "",
            "【已确认的变化】",
            _render_changes(changes),
            "（以上是本轮草稿已经说清、并已核对依据的变化：草稿讲的正是这些"
            "变化时，按 change 放行，不要判 conflict / retcon。）",
        ]
    lines += [
        "",
        "【相关事件】",
        _render_events_v1(events or []),
        "",
        "【指代】",
        _render_refs_v1(resolved_refs or [], unresolved_refs or []),
        "",
        "请按协议只输出 JSON。",
    ]
    user = "\n".join(lines)
    return [{"role": "system", "content": CHECK_SYSTEM_V1},
            {"role": "user", "content": user}]


def build_rewrite_messages(base_messages, draft, repair,
                           player_input="", memory_block="") -> list[dict]:
    """重写请求：复用 KP 本轮 messages + 草稿 + repair 指令（不改 KP 提示本体）。

    `base_messages` 为空时退化为最小 messages（仅测试/直调兜底）：
    system + 玩家输入/记忆块 + 草稿 + 指令。
    """
    msgs = [dict(m) for m in (base_messages or []) if isinstance(m, dict)]
    if not msgs:
        msgs.append({"role": "system", "content": _REWRITE_FALLBACK_SYSTEM})
        ctx_lines = []
        if player_input:
            ctx_lines.append(f"【玩家输入】{_text(player_input, 800)}")
        if memory_block:
            ctx_lines.append(f"【本轮记忆块】{_text(memory_block, 2000)}")
        if ctx_lines:
            msgs.append({"role": "user", "content": "\n".join(ctx_lines)})
    msgs.append({"role": "assistant", "content": _text(draft, MAX_DRAFT_CHARS)})
    msgs.append({"role": "user",
                 "content": REWRITE_INSTRUCTION.format(
                     repair=repair or DEFAULT_REPAIR)})
    return msgs


# ============================================================
# JSON 解析（纯函数）
# ============================================================
def parse_check(raw) -> dict:
    """checker 自由文本 → `{verdict, evidence, repair, valid, parsed, reason, raw}`。

    · 用 `engine.json_extract.extract_json_object` 抠第一个平衡 JSON；
    · verdict 归一为小写并限定在 VERDICTS；非法/缺失 → unknown；
    · evidence 只收非空字符串（最多 6 条），repair 截断；
    · 永不抛出；`valid=False`（JSON 坏/verdict 非法）由调用方决定是否重发。
    """
    txt = str(raw or "")
    out = {"verdict": "unknown", "evidence": [], "repair": "",
           "valid": False, "parsed": False, "reason": "", "raw": txt[:400]}
    obj = _extract_json(txt)
    if not obj:
        out["reason"] = "no_json"
        return out
    try:
        data = json.loads(obj)
    except (json.JSONDecodeError, TypeError) as e:
        out["parsed"] = True
        out["reason"] = f"json_error:{type(e).__name__}"
        return out
    if not isinstance(data, dict):
        out["parsed"] = True
        out["reason"] = "not_object"
        return out
    out["parsed"] = True
    verdict = _text(data.get("verdict"), 20).lower()
    if verdict not in VERDICTS:
        out["verdict"] = "unknown"
        out["reason"] = "bad_verdict"
    else:
        out["verdict"] = verdict
    raw_ev = data.get("evidence") or []
    if isinstance(raw_ev, str):
        raw_ev = [raw_ev]
    if isinstance(raw_ev, (list, tuple)):
        out["evidence"] = [_text(x) for x in raw_ev
                           if _text(x)][:6]
    out["repair"] = _text(data.get("repair"), MAX_REPAIR_CHARS)
    out["valid"] = out["reason"] == ""
    return out


def clean_repair(repair) -> str:
    """repair 归一：空/含机制词 → 固定安全指令（防系统语被带进 KP 重写稿）。"""
    r = _text(repair, MAX_REPAIR_CHARS)
    if not r or any(w in r for w in MECHANISM_WORDS):
        return DEFAULT_REPAIR
    return r


# ============================================================
# 外科修正：按句删冲突句（不整段替换）
# ============================================================
# 流程只做「机械对照」——checker 引了哪段字，就删含那段字的
# 那一句；其余句子逐字保留，不做重写、不改顺序、不拼新句（分工原则：删哪句由
# AI 给的证据决定，程序不替 AI 判断冲突）。
#  · 切句：句末标点（。！？!?…）与换行随句保留；"".join(切句) == 原文（无损）；
#  · 证据 ≥2 字才参与删除（1 字证据会把整段删光）；
#  · 命中 = 原文子串，或去空白/标点后的子串（与 change 匹配同口径 _norm_match）；
#  · 删空才兜底：保留原稿首句（无首句→末句）→ 仍空才 SAFE_IC_FALLBACK；
#  · 证据没写/对不上 → 一句不删（宁可留着，也不凭空删掉合法内容）。
SURGICAL_MIN_EVIDENCE = 2
_SENTENCE_RE = re.compile(r".+?(?:[。！？!?…]+|\n|$)", re.S)


def surgical_enabled() -> bool:
    """开关：MEMORY_RECHECK_SURGICAL 缺省 1（运行时读，测试可 patch）。"""
    return bool(getattr(config, "MEMORY_RECHECK_SURGICAL", True))


def split_sentences(text) -> list[str]:
    """按句末标点/换行切句，标点随句保留；"".join(结果) == 原文（整段无损）。"""
    src = str(text or "")
    if not src:
        return []
    return [m.group(0) for m in _SENTENCE_RE.finditer(src) if m.group(0)]


# 证据分段：checker 常把「记录原文 + 草稿原句」合成一条（「… vs …」「…→…」），
# 整条当子串永远对不上稿子；按明确分隔符拆成片段再逐段对照（只拆，不改写）。
_EVIDENCE_SPLIT_RE = re.compile(r"\s+(?:vs|VS|Vs)\s+|→|->|=>|｜|\||；|;|/|／|…+")
# checker 引文常见「记录：…」「草稿：…」「…（草稿）」标签——只剥标签，不删正文
_EVIDENCE_LABEL_HEAD_RE = re.compile(
    r"^(?:记录原文|记录|草稿|事实原文|事实|原文|条目|事件卡|记忆块|当前|本条)"
    r"\s*[：:]\s*")
_EVIDENCE_LABEL_TAIL_RE = re.compile(
    r"\s*[（(【\[]\s*(?:记录原文|记录|草稿|事实原文|事实|原文|条目|事件卡|记忆块|当前|本条)"
    r"\s*[）)】\]]\s*$")


def _evidence_needles(evidence) -> list[str]:
    """evidence 列表 → 去重后的匹配片段（≥SURGICAL_MIN_EVIDENCE 字）；永不抛。

    只做机械拆分：按 vs/→/；/｜/… 切段，剥掉「记录：/草稿：/（草稿）」这类
    标签；切完仍不足 2 字的片段丢弃（1 字证据会误删整段）。
    """
    out: list[str] = []
    for ev in evidence or []:
        raw = str(ev if ev is not None else "").strip()
        if not raw:
            continue
        parts = [raw] + [p.strip() for p in _EVIDENCE_SPLIT_RE.split(raw)]
        for p in parts:
            p = p.strip(" \t\r\n「」『』“”‘’\"'（）()[]【】")
            p = _EVIDENCE_LABEL_HEAD_RE.sub("", p).strip()
            p = _EVIDENCE_LABEL_TAIL_RE.sub("", p).strip()
            if len(p) >= SURGICAL_MIN_EVIDENCE and p not in out:
                out.append(p)
    return out


def _evidence_hits(sentence, evidence) -> bool:
    """该句是否含任一证据片段：原文子串或归一后子串；永不抛。"""
    sent = str(sentence or "")
    if not sent:
        return False
    norm_sent = _norm_match(sent)
    for e in _evidence_needles(evidence):
        if e in sent:
            return True
        norm_ev = _norm_match(e)
        if len(norm_ev) >= SURGICAL_MIN_EVIDENCE and norm_ev in norm_sent:
            return True
    return False


def surgical_repair(draft, evidence) -> dict:
    """按句删除含 evidence 的句子，其余原样保留。

    返回 `{"text", "removed", "kept", "reason"}`：
      text    = 修复后正文（一句未命中 → 与 draft 逐字相同）；
      removed = 删除句数；kept = 保留字数（strip 后 len）；
      reason  = ""（正常）|"empty_draft"（原文空→SAFE_IC_FALLBACK）|
                "all_removed_keep_first"（删空→保留首句/末句）。
    永不抛：evidence 里非字符串/坏值一律跳过。
    """
    src = str(draft or "")
    sentences = split_sentences(src)
    if not sentences:
        return {"text": SAFE_IC_FALLBACK, "removed": 0, "kept": 0,
                "reason": "empty_draft"}
    kept = [s for s in sentences if not _evidence_hits(s, evidence)]
    removed = len(sentences) - len(kept)
    if not kept:
        first = next((s.strip() for s in sentences if s.strip()), "")
        last = next((s.strip() for s in reversed(sentences) if s.strip()), "")
        text = first or last or SAFE_IC_FALLBACK
        return {"text": text, "removed": removed, "kept": len(text),
                "reason": "all_removed_keep_first"}
    text = "".join(kept).strip()
    if not text:
        return {"text": SAFE_IC_FALLBACK, "removed": removed, "kept": 0,
                "reason": "empty_draft"}
    return {"text": text, "removed": removed, "kept": len(text), "reason": ""}


def apply_surgical_repair(ctx, source, evidence, trace, *, round_no=0,
                          stage="") -> bool:
    """开关开 → 外科修正写回 ctx.round_text 并 trace；返回 False = 走旧兜底。

    只改本轮正文（与旧兜底同位同语义）；trace `surgical` 记 removed/kept，
    走到 SAFE_IC_FALLBACK（原文空）时才另记 `fallback`。
    """
    if not surgical_enabled():
        return False
    rep = surgical_repair(source, evidence)
    ctx.round_text = rep["text"]
    try:
        trace("surgical", json.dumps({
            "round": round_no, "stage": stage,
            "removed": rep["removed"], "kept": rep["kept"],
            "reason": rep["reason"],
            "evidence": [n[:60] for n in _evidence_needles(evidence)][:8],
        }, ensure_ascii=False))
        if rep["reason"] == "empty_draft":
            trace("fallback", json.dumps({
                "round": round_no, "stage": stage, "reason": "surgical_empty",
            }, ensure_ascii=False))
    except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
        pass
    return True


# ============================================================
# 编排：判 → 重写一次 → 再判 → 兜底
# ============================================================
class MemoryRecheck:
    """回检 AI 编排器（pre_persist 阶段钩子；只读 state，只改 ctx.round_text）。

    duck-type 依赖 `strict_commit.enabled()`：严格提交关（流式直出）时跳过，
    保证「上屏前」语义；`strict_commit=None`（裸核心/自定义装配）同样跳过。
    """

    name = MODULE_NAME

    def __init__(self, strict_commit=None):
        self._strict = strict_commit

    # ---------- 低层调用 ----------
    async def _stream_text(self, llm, messages, *, temperature, max_tokens,
                           timeout) -> tuple[str, str]:
        """聚合一次非流式消费的 LLM 文本 → ``(raw, err)``；异常/超时不抛。

        故障返回 ``llm_failure:<类型>``，与「空响应/JSON 不合规」分开
        （判读/重写失败可归因）。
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
        except Exception as e:      # noqa: BLE001 - 判读/重写失败按放行/兜底处理
            return "", f"llm_failure:{type(e).__name__}"
        return raw, ""

    async def _check(self, llm, player_input, draft, memory_block,
                     entries, events, trace=None,
                     changes=None) -> tuple[dict, int]:
        """判一轮；返回 (verdict_dict, LLM 调用次数)。JSON 坏时最多重发 1 次。"""
        msgs = build_check_messages(player_input, draft, memory_block,
                                    entries, events, changes=changes)
        calls = 0
        parsed = parse_check("")
        for attempt in range(CHECK_ATTEMPTS):
            calls += 1
            raw, lerr = await self._stream_text(
                llm, msgs, temperature=CHECK_TEMPERATURE,
                max_tokens=CHECK_MAX_TOKENS, timeout=CHECK_TIMEOUT)
            if lerr:
                parsed = parse_check("")
                parsed["reason"] = lerr
                parsed["llm_failure"] = lerr
                if trace is not None:
                    trace("llm_failure", f"记忆回检判读 {lerr}")
                break
            parsed = parse_check(raw)
            if parsed.get("valid"):
                return parsed, calls
            if trace is not None:
                trace("check_retry",
                      f"判读不可用（{parsed.get('reason') or 'empty'}），"
                      f"attempt={attempt + 1}")
            if attempt + 1 < CHECK_ATTEMPTS:
                msgs = msgs + [{"role": "user", "content": CHECK_RETRY_NUDGE}]
        return parsed, calls

    async def _extract_entities(self, llm, draft, his, player_input="",
                                trace=None) -> tuple[dict, int]:
        """第一遍：用户本轮话 + 草稿 + 近 6 轮 HIS → entities/references。JSON 坏重发 1 次。"""
        msgs = build_entity_messages(draft, his, player_input=player_input)
        calls = 0
        parsed = parse_entity_graph("")
        for attempt in range(DRAFT_ENTITY_ATTEMPTS):
            calls += 1
            raw, lerr = await self._stream_text(
                llm, msgs, temperature=DRAFT_ENTITY_TEMPERATURE,
                max_tokens=DRAFT_ENTITY_MAX_TOKENS,
                timeout=DRAFT_ENTITY_TIMEOUT)
            if lerr:
                parsed = parse_entity_graph("")
                parsed["reason"] = lerr
                parsed["llm_failure"] = lerr
                if trace is not None:
                    trace("llm_failure", f"草稿取实体 {lerr}")
                break
            parsed = parse_entity_graph(raw)
            if parsed.get("valid"):
                return parsed, calls
            if trace is not None:
                trace("entity_retry",
                      f"取实体不可用（{parsed.get('reason') or 'empty'}），"
                      f"attempt={attempt + 1}")
            if attempt + 1 < DRAFT_ENTITY_ATTEMPTS:
                msgs = msgs + [{"role": "user", "content": ENTITY_RETRY_NUDGE}]
        return parsed, calls

    async def _check_v1(self, llm, draft, entries, events,
                        resolved_refs, unresolved_refs,
                        trace=None, changes=None) -> tuple[dict, int]:
        """第二遍：只拿事实 + 草稿判；JSON 坏重发 1 次。"""
        msgs = build_check_messages_v1(draft, entries, events,
                                       resolved_refs, unresolved_refs,
                                       changes=changes)
        calls = 0
        parsed = parse_check("")
        for attempt in range(CHECK_ATTEMPTS):
            calls += 1
            raw, lerr = await self._stream_text(
                llm, msgs, temperature=CHECK_TEMPERATURE,
                max_tokens=CHECK_MAX_TOKENS, timeout=CHECK_TIMEOUT)
            if lerr:
                parsed = parse_check("")
                parsed["reason"] = lerr
                parsed["llm_failure"] = lerr
                if trace is not None:
                    trace("llm_failure", f"记忆回检判读 {lerr}")
                break
            parsed = parse_check(raw)
            if parsed.get("valid"):
                return parsed, calls
            if trace is not None:
                trace("check_retry",
                      f"判读不可用（{parsed.get('reason') or 'empty'}），"
                      f"attempt={attempt + 1}")
            if attempt + 1 < CHECK_ATTEMPTS:
                msgs = msgs + [{"role": "user", "content": CHECK_RETRY_NUDGE}]
        return parsed, calls

    async def _rewrite(self, llm, base_messages, draft, repair,
                       player_input="", memory_block="") -> tuple[str, str]:
        """带 repair 重写一次 → ``(text, err)``；异常/超时/空 → 调用方按失败兜底。

        故障返回 ``llm_failure:<类型>``，与「重写成功但空文本」
        （err="", text=""）分开。
        """
        msgs = build_rewrite_messages(base_messages, draft, repair,
                                      player_input=player_input,
                                      memory_block=memory_block)
        text, lerr = await self._stream_text(
            llm, msgs, temperature=REWRITE_TEMPERATURE,
            max_tokens=None, timeout=REWRITE_TIMEOUT)
        text = str(text or "").strip()
        # 代码围栏是模型习惯，不是叙事，剥掉（不碰正文其它字）
        if text.startswith("```"):
            text = text.strip("`").strip()
        return text, lerr

    # ---------- 钩子（回检按草稿取实体 v1）----------
    async def _hook_draft_entities(self, ctx) -> None:
        """RECHECK_DRAFT_ENTITIES_ENABLED=1 的新路径（不依赖记忆召回）。

        ① 第一遍 checker 读本轮草稿 + 用户本轮话 + 近 6 轮 HIS →
           entities/references（HIS 只用于 resolved）；
        ② 程序 `resolve_mention` 解析实体/别名，逐个取全部 active 条目 +
           相关事件；解析不了的 → unknown（不猜、不取、不阻断）；
        ③ 第二遍 checker 只拿这些事实 + 草稿判 conflict/retcon/change；
           conflict/retcon 仍走既有「重写一次 → 再判 → 安全 IC 兜底」。
        任何失败只 trace 不抛出，最坏保留原草稿。
        """
        def trace(event, detail=""):
            try:
                ctx.bus.trace(MODULE_NAME, event, detail)
            except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
                pass

        if getattr(ctx, "is_ooc", False) or getattr(ctx, "is_start", False):
            return
        draft = str(getattr(ctx, "round_text", "") or "")
        if not draft.strip():
            return
        if draft.lstrip().startswith("//"):
            # KP 场外回应：不改写（与 OOC 豁免同口径）
            return
        round_no = int(getattr(ctx, "round_no", 0) or 0)
        player_input = str(getattr(ctx, "player_input", "") or "")
        # 上屏前：严格提交关（流式直出）时屏面已出，事后改写会造成不一致。
        if self._strict is None or not self._strict.enabled():
            trace("skip_no_strict_commit",
                  f"round={round_no} 严格提交未开，跳过（避免上屏后改写）")
            return
        llm = getattr(ctx, "llm", None)
        if llm is None:
            trace("skip_no_llm", f"round={round_no} 无 llm 实例")
            return
        call_llm = llm.fork() if hasattr(llm, "fork") else llm
        calls = 0
        try:
            his = recent_history(getattr(ctx, "messages", None), player_input)
            graph, n = await self._extract_entities(
                call_llm, draft, his, player_input, trace=trace)
            calls += n
            trace("entities", json.dumps({
                "round": round_no,
                "valid": bool(graph.get("valid")),
                "entities": graph.get("entities") or [],
                "references": graph.get("references") or [],
                "his_messages": len(his),
                "calls": n,
            }, ensure_ascii=False))
            if not graph.get("valid"):
                # 第一遍拿不到合法实体表：unknown 放行（不猜、不取事实）。
                trace("unknown", json.dumps({
                    "round": round_no, "reason": graph.get("reason") or "empty",
                    "stage": "entities", "calls": calls,
                }, ensure_ascii=False))
                return

            resolved = resolve_entity_graph(ctx.state, graph)
            entity_ids = resolved.get("entity_ids") or []
            trace("resolve", json.dumps({
                "round": round_no,
                "entity_ids": entity_ids,
                "unknown_entities": resolved.get("unknown_entities") or [],
                "resolved_refs": resolved.get("resolved_refs") or [],
                "unresolved_refs": resolved.get("unresolved_refs") or [],
            }, ensure_ascii=False))
            if not entity_ids:
                trace("unknown", json.dumps({
                    "round": round_no, "reason": "no_resolved_entity",
                    "stage": "resolve", "calls": calls,
                }, ensure_ascii=False))
                return

            entries = collect_active_entries(ctx.state, entity_ids)
            events = collect_events(ctx.state, entity_ids,
                                    max_rounds=None, max_events=None)
            trace("facts", json.dumps({
                "round": round_no,
                "entity_ids": entity_ids,
                "entries": len(entries),
                "events": len(events),
            }, ensure_ascii=False))
            # change_recheck（1.45）已产
            # `ctx.change_proposals`，先做程序侧命中对照；命中的旧属性从送判
            # 事实里移除，另列「已确认的变化」，该属性按 change 放行，不判
            # conflict/retcon（其余事实/事件仍交 AI 判、不做整轮放行）。
            change_match = match_change_proposals(
                ctx.state, draft, entries,
                getattr(ctx, "change_proposals", None))
            changes = change_match.get("matched") or []
            if changes:
                entries = change_match.get("remaining_entries") or []
                trace("change_match", json.dumps({
                    "round": round_no,
                    "matched": len(changes),
                    "unmatched": int(change_match.get("unmatched") or 0),
                    "changes": changes,
                }, ensure_ascii=False))
            if not entries and not events:
                if changes:
                    # 本轮可对照材料全是已确认变化：该属性按 change 放行。
                    trace("pass", json.dumps({
                        "round": round_no, "verdict": "change",
                        "reason": "change_only", "calls": calls,
                    }, ensure_ascii=False))
                    return
                # 有实体但没有可取事实：材料不全 → unknown 放行。
                trace("unknown", json.dumps({
                    "round": round_no, "reason": "no_facts",
                    "stage": "facts", "calls": calls,
                }, ensure_ascii=False))
                return

            verdict, n = await self._check_v1(
                call_llm, draft, entries, events,
                resolved.get("resolved_refs") or [],
                resolved.get("unresolved_refs") or [],
                trace=trace, changes=changes)
            calls += n
            trace("check", json.dumps({
                "round": round_no,
                "mode": "draft_entities",
                "verdict": verdict.get("verdict"),
                "valid": bool(verdict.get("valid")),
                "evidence": verdict.get("evidence") or [],
                "repair": verdict.get("repair") or "",
                "draft_len": len(draft),
                "calls": n,
            }, ensure_ascii=False))
            if verdict.get("verdict") not in FAIL_VERDICTS:
                # pass / unknown / change：放行（change=有依据的正常变化）
                trace("pass", json.dumps({
                    "round": round_no, "verdict": verdict.get("verdict"),
                    "calls": calls,
                }, ensure_ascii=False))
                return

            repair = clean_repair(verdict.get("repair"))
            rewritten, rw_err = await self._rewrite(
                call_llm, getattr(ctx, "messages", None), draft, repair,
                player_input=player_input, memory_block="")
            calls += 1
            if rw_err:
                trace("llm_failure", f"round={round_no} 重写 {rw_err}")
            if not rewritten.strip():
                # 外科修正：重写空 → 原稿 + evidence 删除（删不空不换句）。
                if not apply_surgical_repair(
                        ctx, draft, verdict.get("evidence"), trace,
                        round_no=round_no, stage="rewrite_empty"):
                    ctx.round_text = SAFE_IC_FALLBACK
                    trace("fallback", json.dumps({
                        "round": round_no,
                        "reason": rw_err or "rewrite_empty",
                        "calls": calls,
                    }, ensure_ascii=False))
                return

            verdict2, n2 = await self._check_v1(
                call_llm, rewritten, entries, events,
                resolved.get("resolved_refs") or [],
                resolved.get("unresolved_refs") or [],
                trace=trace, changes=changes)
            calls += n2
            if verdict2.get("verdict") in FAIL_VERDICTS:
                # 外科修正：重写稿 + evidence2 删除（删不空不换句）。
                if not apply_surgical_repair(
                        ctx, rewritten, verdict2.get("evidence"), trace,
                        round_no=round_no, stage="second_fail"):
                    ctx.round_text = SAFE_IC_FALLBACK
                    trace("fallback", json.dumps({
                        "round": round_no, "first": verdict.get("verdict"),
                        "second": verdict2.get("verdict"),
                        "evidence": verdict2.get("evidence") or [],
                        "calls": calls,
                    }, ensure_ascii=False))
                return
            ctx.round_text = rewritten.strip()
            trace("rewrite", json.dumps({
                "round": round_no,
                "first": verdict.get("verdict"),
                "second": verdict2.get("verdict"),
                "repair": repair,
                "draft_len": len(draft),
                "rewrite_len": len(rewritten),
                "calls": calls,
            }, ensure_ascii=False))
        finally:
            try:
                cur = int(getattr(ctx, "llm_calls", 0) or 0)
                ctx.llm_calls = cur + calls
            except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
                pass

    # ---------- 钩子 ----------
    async def hook(self, ctx) -> None:
        """S1 草稿生成后、上屏前（pre_persist order=1.5）。

        只在「开关开 + 回忆契约开且本轮命中 + 严格提交开」时动作；任何失败
        都不抛出（由阶段钩子统一降级），最坏保留原草稿。
        RECHECK_DRAFT_ENTITIES_ENABLED=1 时走按草稿取实体路径
        （不依赖回忆契约/记忆块）；关态走下方旧路径，逐项不变。
        """
        if not enabled():
            return
        if draft_entities_enabled():
            await self._hook_draft_entities(ctx)
            return
        if not bool(getattr(config, "RECALL_CONTRACT_ENABLED", False)):
            return                          # 没注入记忆块 → 不存在「命中轮」
        if getattr(ctx, "is_ooc", False) or getattr(ctx, "is_start", False):
            return
        draft = str(getattr(ctx, "round_text", "") or "")
        if not draft.strip():
            return
        if draft.lstrip().startswith("//"):
            # KP 场外回应（// 开头）：不改写（与 _rc_finalize 的 OOC 豁免同口径）
            return
        player_input = str(getattr(ctx, "player_input", "") or "")
        round_no = int(getattr(ctx, "round_no", 0) or 0)
        memory_block = _recall.build_injection_text(ctx.state, player_input, round_no)
        if not memory_block:
            return                          # 非回忆命中轮：零额外调用

        def trace(event, detail=""):
            try:
                ctx.bus.trace(MODULE_NAME, event, detail)
            except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
                pass

        # 上屏前：严格提交关（流式直出）时屏面已出，事后改写会造成
        # 「屏面/history/display 不一致」——跳过并留痕。
        if self._strict is None or not self._strict.enabled():
            trace("skip_no_strict_commit",
                  f"round={round_no} 严格提交未开，跳过（避免上屏后改写）")
            return

        entity_ids = _recall.collect_entities(ctx.state, player_input)
        entries = collect_entries(ctx.state, entity_ids)
        events = collect_events(ctx.state, entity_ids)
        # 与按草稿取实体路径同口径——读
        # change_recheck（1.45）的 `ctx.change_proposals`，命中的旧属性从送判
        # 条目移除并列入「已确认的变化」，该属性按 change 放行。
        change_match = match_change_proposals(
            ctx.state, draft, entries,
            getattr(ctx, "change_proposals", None))
        changes = change_match.get("matched") or []
        if changes:
            entries = change_match.get("remaining_entries") or []
            trace("change_match", json.dumps({
                "round": round_no, "mode": "v0",
                "matched": len(changes),
                "unmatched": int(change_match.get("unmatched") or 0),
                "changes": changes,
            }, ensure_ascii=False))
        llm = getattr(ctx, "llm", None)
        if llm is None:
            trace("skip_no_llm", f"round={round_no} 无 llm 实例")
            return
        # 独立 fork：判读/重写不覆盖主生成实例的 assistant_text/tool_calls
        # （LLMClient.fork；测试替身无 fork 时直用原实例）
        call_llm = llm.fork() if hasattr(llm, "fork") else llm

        calls = 0
        try:
            verdict, n = await self._check(call_llm, player_input, draft,
                                           memory_block, entries, events,
                                           trace=trace, changes=changes)
            calls += n
            trace("check", json.dumps({
                "round": round_no,
                "verdict": verdict.get("verdict"),
                "valid": bool(verdict.get("valid")),
                "evidence": verdict.get("evidence") or [],
                "repair": verdict.get("repair") or "",
                "draft_len": len(draft),
            }, ensure_ascii=False))

            if verdict.get("verdict") not in FAIL_VERDICTS:
                # pass / unknown：放行（unknown=判不了）
                trace("pass", f"round={round_no} verdict={verdict.get('verdict')}")
                return

            repair = clean_repair(verdict.get("repair"))
            rewritten, rw_err = await self._rewrite(
                call_llm, getattr(ctx, "messages", None), draft, repair,
                player_input=player_input, memory_block=memory_block)
            calls += 1
            if rw_err:
                trace("llm_failure", f"round={round_no} 重写 {rw_err}")
            if not rewritten.strip():
                # 外科修正：重写空 → 原稿 + evidence 删除。
                if not apply_surgical_repair(
                        ctx, draft, verdict.get("evidence"), trace,
                        round_no=round_no, stage="rewrite_empty"):
                    ctx.round_text = SAFE_IC_FALLBACK
                    trace("fallback",
                          f"round={round_no} 重写为空/失败"
                          f"（{rw_err or 'empty'}）→ 安全 IC 兜底")
                return

            # 重写一次后再判一次；仍 conflict/retcon → 安全 IC 兜底
            verdict2, n2 = await self._check(
                call_llm, player_input, rewritten, memory_block, entries, events,
                trace=trace, changes=changes)
            calls += n2
            if verdict2.get("verdict") in FAIL_VERDICTS:
                # 外科修正：重写稿 + evidence2 删除。
                if not apply_surgical_repair(
                        ctx, rewritten, verdict2.get("evidence"), trace,
                        round_no=round_no, stage="second_fail"):
                    ctx.round_text = SAFE_IC_FALLBACK
                    trace("fallback", json.dumps({
                        "round": round_no, "first": verdict.get("verdict"),
                        "second": verdict2.get("verdict"),
                        "evidence": verdict2.get("evidence") or [],
                    }, ensure_ascii=False))
                return

            ctx.round_text = rewritten.strip()
            trace("rewrite", json.dumps({
                "round": round_no,
                "first": verdict.get("verdict"),
                "second": verdict2.get("verdict"),
                "repair": repair,
                "draft_len": len(draft),
                "rewrite_len": len(rewritten),
            }, ensure_ascii=False))
        finally:
            # 观测口径：本轮 LLM 调用数并入引擎计数（与回检协议同口径）
            try:
                cur = int(getattr(ctx, "llm_calls", 0) or 0)
                ctx.llm_calls = cur + calls
            except Exception:      # noqa: BLE001 - 观测面失败不影响本轮
                pass
