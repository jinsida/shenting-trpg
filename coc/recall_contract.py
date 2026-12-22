# -*- coding: utf-8 -*-
"""回忆契约
=====================================================

定位
----
玩家**提问旧事**时（真问句 + 命中已登记实体/别名/坐标，或提到「之前/上次」），
程序先把状态库里已有的记录取出来，贴近本轮问题注入前缀层（默认 static 前缀层，
QA_PREFIX_ENABLED=0 时回退 state 层），
并要求 AI：**用记录里的名字/事实回答；没有记录就用角色口吻说不记得**。

只有「取记录 → 注入」这一段，没有生成后校验，也没有写状态：

1. 触发（`on_player_input`，每轮、问题前）——必须先有**问句信号**：
   · `？` / `?`；或剥离成对引号后，**句首**命中 谁/哪/什么/记得/之前/上次/
     为什么/怎么/是不是，或**句末**命中 谁/哪/记得/之前/上次/为什么/怎么/
     是不是/吗/呢（「什么」只认句首；「吗/呢」只认句末）；
   · 且（`resolve_mention` 命中已登记实体/别名，或坐标末段命中，或提到之前/上次）；
   · 陈述句里的「什么」不触发（如「见我来了也没多说什么」不应被注入记录）。
2. 取数（只读既有状态，不新建、不改写）：
   · `entity_model.resolve_mention` 逐个剥离命中 → 最多 3 个实体；
   · 每个实体取 `identity / relation / role / location` 条目（最近 4 条，
     **只取仍有效的条目**：valid_to>0 / superseded_by 非空不进回忆）；
   · `event_chain` 里 who/target 命中这些实体的**最近 3 张相关事件卡**；
   · 事实行合计最多 12 行（固定表头不计入行数）。
   · 每条事实带 IC 轻锚——有 story_time 写
     「第N天 时段」，有 source_type 写知情来源（你亲眼看见/你听说/你读到/
     有人声称）；只有一样只写一样，两样都没有不写括号。时间/来源都是写入时
     落库的**客观字段**，本模块不推断、不改写。
   · 伤痕/残留：有效条目行之后，再取命中实体的 active 伤痕
     （`list_residues(active_only=True)`，valid_to>0 不注入），全局最多 2 条，
     渲染为 `- 老周：左腿旧伤，阴雨天会疼（旧伤）`；无伤痕不写。
     伤痕是当前有效事实，不是旧事实复读；旧条目是否失效不影响伤痕注入。
3. 注入：QA_PREFIX_ENABLED=1（缺省）→ static 前缀层 priority=0（system 首段，
   排在 static 既有 priority=1 段之前）；QA_PREFIX_ENABLED=0（显式回退）→
   原 state 层 priority=1（排在实体白名单 priority=0 之后、其他状态行之前）。
   位置都在本轮玩家输入之前（玩家输入恒为最后一条 user）。
4. 无记录：注入固定一行 IC 口吻——「此事无记录。用角色口吻说
   “不记得/没听你说过/想不起来”，不要编，不要解释机制。」不要求字面「没记录」
   （模型宁可不答也不肯出戏说「没记录」）。

宪法依据
--------------------------------------------------
· 分工原则（程序管客观是否，AI 管叙事应该）：问句与否、命中/未命中、取哪几条、
  注入到哪层是程序的客观规则（只加**字面**问句信号，不判断「这句是不是真
  在问旧事」）；「这句话指谁、该怎么答」仍是 AI 的判断，程序不生成叙事、
  不评价记录真假。
· AI 判断权保留：只把状态库里**已有**的客观记录摆到问题旁边，不替 AI 选答案、
  不做指代消解、不合并/改写字面；取不到就明说取不到。
· 盲 AI 原则：KP 侧只见「回忆约束 + 记录行」的事实文本，不见系统在扫描/检索。
· 有序度：空文本/坏档/无实体/无记录 → 该分支直接空过，不抛异常、不阻断本轮；
  单行/总行数有上限，防一条记录吃穿 state 预算。
· 剃刀原理：只建「触发 → 取已有记录 → 注入」一条链；只加一层**字面**问句
  信号（不问句法、不调 LLM、不加句法分析器）；不做生成后
  校验、不改存储、不改事件链/槽位、不加工具、不改生成提示词。
· 开关法：`config.RECALL_CONTRACT_ENABLED` 缺省 0。关态 = on_player_input 一次
  判断后直接返回，模块也不装配——零只读遍历、零注入、零 trace、模块数不变，
  与关闭态逐项相同。

增补：条目时效与来源
--------------------------------
· 分工原则：哪一轮失效、来源是哪类，都是写入时已落库的**客观记录**；本模块
  只做「只读有效条目 + 把枚举原样译成 IC 轻锚」，不判断事实真假、不自动更新。
· 剃刀原理：只加一个取数参数（`list_entries(active_only=True)`）与一个渲染
  函数（`render_entry_anchor`）；不改事件链/槽位/工具面/生成提示词。
· 开关法：`RECALL_CONTRACT_ENABLED` 关态新代码零调用；开态下旧档缺新字段时
  锚为空 → 渲染行与关闭态逐字相同。

增补：伤痕/残留
---------------------------
· 分工原则：伤痕（如「左腿旧伤，阴雨天会疼」）是**当前仍有效的事实**，由调用方
  经 `entity_model.add_residue` 显式写入；本模块只读、只追加渲染，不推断、不
  从失效条目自动生成、不改写内容。
· AI 判断权保留：伤痕是否与本轮问题相关、要不要谈，仍由 AI 判断；程序只把
  已登记的 active 伤痕摆到记录行后面，并标「（旧伤）」以示与当前事实分层。
· 有序度：最多 2 条、只取 active、单行上限 MAX_LINE_CHARS（520）字、总行数仍受 MAX_LINES 约束；
  无伤痕不写，旧档无该类型表 → 该分支直接空过。
· 剃刀原理：只加一个取数函数（`residue_lines`）与一个渲染函数
  （`render_residue_line`），顺序固定为「有效条目 → 伤痕 → 事件卡」；不改
  存储、不改事件链/槽位、不加工具、不改生成提示词。
· 开关法：`RECALL_CONTRACT_ENABLED` 关态零调用；开态无伤痕时注入文本与关闭态
  逐字相同。

增补：上下文优先召回
--------------------------------
· 分工原则：最近 N 轮正文里有没有问题片段、有没有已登记实体名，都是**字面
  匹配**的客观事实；「这段正文算不算回答了这个问题」仍由 AI 判断，程序不判
  语义、不摘要、不改写。
· AI 判断权保留：判定只决定「注入 / 不注入」，不替 AI 选答案；跳过注入时模型
  照常按上下文生成。
· 盲 AI 原则：跳过是**不注入**，KP 侧看不到「系统判定上下文已覆盖」的任何字样。
· 有序度：窗口内无日志 / 无片段 / 无实体 → 判定 False，直接走原逻辑；坏档不抛。
· 剃刀原理：只加一个前置判定（复用 `question_fragments` 与 narrative_log 只读
  面），不改取数/排序/行数预算，不写库、不调 LLM、不改提示词。
· 开关法：`config.RECALL_CONTEXT_FIRST` 缺省 0；显式 0
  或默认关态时 `build_injection_text` 与关闭态逐字相同（判定不执行、不读
  叙事日志窗口）。
· 实体名本身不计入片段证据——问题实体的
  规范名/别名即使出现在最近正文，也只算「实体门槛」，不算「覆盖证据」；覆盖证据
  只认非实体片段，且 ≥1 个 ≥3 字片段，或 ≥2 个**互不重叠**的片段（同一短语切出
  的相邻片段只算一块，防「最后一页」的「后一/一页」这类切块凑成两票）。

增补：QA 回忆前缀注入
--------------------------------
· 分工原则：问答是否命中、回忆块注入哪一层是程序的客观规则；取哪些记录、
  怎么答仍由 AI 判断。block/触发/检索/判官一律不改。
· 开关法：`config.QA_PREFIX_ENABLED` 缺省 1 → 注入 `static`（priority=0）；
  显式 0 → 原 `state`（priority=INJECT_PRIORITY）。trace 的 inject 行标注 layer。
· 有序度：static 仍走 `_trim_layer` 硬预算裁剪（12000 覆盖基础提示 6864 +
  含 quote 的回忆块）。

增补：回忆条目渲染 quote
--------------------------------
· 分工原则：quote 是写入时落库的**客观原文**；本模块只原样追加渲染，不改写、
  不推断，取哪些条目/怎么排序/怎么答仍按原规则与 AI 判断。
· AI 判断权保留：只把已有原文摆到记录行，不替 AI 选答案。
· 盲 AI 原则：KP 侧只见「（原文：…）」的记录文本，不见系统开关/裁剪。
· 有序度：quote 与 content 同样过单行 clip（MAX_LINE_CHARS 520）；行数上限/
  static 预算（12000）仍走既有硬上限，不静默删 quote 字段。
· 剃刀原理：只加一个渲染开关与一次字符串追加；不改选条/触发/模型/判官/事实。
· 开关法：`config.RECALL_QUOTE_ENABLED` 缺省 1；显式 0 只渲染 content，渲染
  与关闭态（加本功能前）逐字相同。

增补：条目槽位检索（字面信号）
--------------------------------
· 分工原则：问题与条目是否共享某种字面槽位（数量/原话/形状/颜色/位置/宽度/
  大小/时间/结果/质感）是客观词面事实；是否采信、怎么答仍由 AI 判断。
· 剃刀原理：只加两个纯函数（question_slot_signals / entry_slot_signals）与
  排序键 slot_match 一档；不调 LLM、不做分词/语义/embedding、不改触发/上限/
  渲染/quote/事件卡/prompt/state。
· 有序度：字面规则取保守词面表；取不到信号 → 空集，slot_match=0，退回旧排序；
  坏档/空文本不抛。
· 开关法：`config.RECALL_SLOT_ENABLED` 缺省 1；显式 0 时完全走旧排序路径，
  输出与关闭态逐字相同。
· 边界：槽位只是字面信号（可能误触/漏触），不宣称语义理解，也不是硬命中；
  slot_match 只影响排序，不改变候选准入、行数上限、实体上限与渲染。

接缝（engine/ 零 coc import）
--------------------------------
· 模块由 `coc/default_services.build_recall_contract()` 构建，`coc/assembly.
  build_coc_engine` 在开关开时注册进模块总线，走既有 `on_player_input` 派发
  （`engine/game_loop.py` 一字未改）；OOC 轮由引擎既有规则整轮跳过模块钩子。
· 只读 `entity / entity_entry / entity_residue / event_chain` 四类既有状态；
  `writes=set()`，state_owner 审计无新写入面。

数据口径
--------------------------
· 「role 条目」：本引擎的 `entity_model.ENTRY_KINDS` 是
  (identity, relation, possession, location, event, alias)——**没有 role 这个条目
  类型**（role 只存在于 `entity_card.card_type`，是呈现约束而非事实）。故
  `RECALL_KINDS` = 四类 ∩ 实际条目类型 = identity / relation / location，
  不把实体卡（语气/口吻约束）当事实注入。
· 「坐标命中」：玩家输入是自由文本，`resolve_coord` 需要孤立引用（coord/slot），
  不适用于整句；本模块对「位置指代」用坐标末段（`placement.coord` 的 slot）在
  问题文本里做子串命中，≥2 字才参与（防「门口」这类 1 字误配）。
· 事件卡：有 `who_entity_id/target_entity_id` 先按
  id 命中，缺键的旧卡按 who/target 文本里的规范名/别名子串命中——只做字面匹配，
  不做语义指代。取「最近 3 张相关卡」，卡内事件再按 5 行总预算截断。
· 问句信号：先剥离成对引号，再判「`？`/`?` 或句首/句末疑问词」。只做
  字面位置判定，不做分词/依存/语义；歧义句按「不像问句」处理（误触发代价 =
  多注入一次记录，误漏代价 = 不注入，故取保守侧）。
  - 「什么」只认句首：中文陈述句常用「没说什么/没什么/不说什么」收尾，句末「什么」
    若算信号，「见我来了也没多说什么」就会触发——故句末「什么」
    必须带 `？`/`?` 才算问句；「为什么」是独立词条，句末「…为什么」仍算。
  - 「吗/呢」只认句末：现代汉语里这两个是句末语气词，句首「吗啡」不是问句信号。
  - 句末疑问词后允许跟句末助词「了/的/啊/呀/吧/么/嘛/呗/哦」（「老周去哪了」
    「银怀表给谁了」是问句）；代价是「不管是谁的」这类陈述会被当问句（已知
    误触面，代价仍是多注入一次记录），取「不漏真问句」侧。
  - 陈述起手「哪怕/什么也/什么都」（表面以「哪/什么」开头，实为非疑问连词/短语）
    不算句首信号；句末若另有「吗/呢」仍按句末判（如「哪怕下雨也去吗」）。
  - 成对引号（`「」『』“”‘’" "`）内的话整体剥掉再判，不处理嵌套/不成对引号
    （简单剥离）；剥掉后若判为陈述句 → 不触发。
"""
from __future__ import annotations

import math
import re

import config  # noqa: E402  （开关 RECALL_CONTRACT_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （实体/条目/别名唯一模型；只读）
from coc import event_chain as _event_chain  # noqa: E402  （事件卡只读面：list_rounds/get_card）
from coc import narrative_log as _narrative_log  # noqa: E402  （旧事原文只读面；v3）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402  （模块基类）

MODULE_NAME = "recall_contract"

# ---- 问句信号（字面信号，不做分词/句法/语义判断）----
QMARK_CHARS = ("？", "?")
# 句首可作问句的疑问词（「吗/呢」是句末语气词，只判句末，见头注「数据口径」）
QUESTION_START = ("谁", "哪", "什么", "记得", "之前", "上次",
                  "为什么", "怎么", "是不是")
# 句末可作问句的疑问词/语气词（不含「什么」——陈述句常以「没多说什么」收尾）
QUESTION_END = ("谁", "哪", "记得", "之前", "上次", "为什么", "怎么",
                "是不是", "吗", "呢")
# 句末疑问词后可跟的句末助词/语气词（「老周去哪了」「这是谁的」仍是问句；
# 只剥句末这几个字，不改句中字面）
TAIL_PARTICLES = ("了", "的", "啊", "呀", "吧", "么", "嘛", "呗", "哦")
# 表面像疑问词、实为非疑问起手的陈述短语（只影响句首判定）
NON_QUESTION_START = ("哪怕", "什么也", "什么都")
# 成对引号（引号内的话不算问句信号；简单配对，不处理嵌套/不成对）
QUOTE_PAIRS = (("「", "」"), ("『", "』"), ("“", "”"), ("‘", "’"),
               ('"', '"'), ("'", "'"))
PAST_WORDS = ("之前", "上次")
# 早期问句线索词：只决定同分条目的时间排序方向（升序优先），不参与触发判定
EARLY_QUESTION_WORDS = ("之前", "当时", "原话", "第一次", "最早", "最初",
                        "起初", "原先", "原来", "当初")

# ---- 取数上限 ----
MAX_ENTITIES = 3              # 一个问题最多追 3 个已登记实体（其余不猜）
MAX_LINES = 12                # 事实行总上限（固定表头不计；默认 12 行）
MAX_ENTRIES_PER_ENTITY = 4    # 每个实体最多 4 条 active 条目（同一行合并）
MAX_EVENTS = 3                # 事件卡最多 3 张（每张只取最相关的一条事件行）
MAX_LINE_CHARS = 520 # 单行上限
MAX_RESIDUES = 2              # 伤痕行总上限（避免压过当前事实）
MIN_COORD_CHARS = 2           # 坐标末段子串命中下限（防 1 字通用位置误配）
RESIDUE_TAG = "（旧伤）"       # 伤痕行尾标记
NGRAM_N = 2                   # 问题词面排序：字符 n-gram（中文取 2）
FALLBACK_LINES = 3            # 无实体命中：问题关键词检索 top 3

# ---- 槽位检索（字面信号；不调 LLM、不做分词/语义/embedding）----
# 十个槽位名与 v0.2 query-level 口径对齐：quantity / reported_speech / shape /
# color / location / width / size / timing / result / texture。
SLOT_NAMES = ("quantity", "reported_speech", "shape", "color", "location",
              "width", "size", "timing", "result", "texture")

# 问题侧字面触发词（只认词面，不判句法/语义）。
_SLOT_QUESTION_PATTERNS = {
    "quantity": re.compile(
        r"多少|几(?!乎)(?:个|拨|条|块|步|根|件|次|张|段|截|点|寸|分|秒|天|年|"
        r"岁|层|排|位|只|支|把|面|篇|章|句|声|下|遍|趟|号|周|小时|分钟)|"
        r"几十|几百|几千|几万"),
    "reported_speech": re.compile(
        r"原话|怎么说|说了什么|说的什么|说什么|怎么回答|回答了什么|回答|"
        r"喊了什么|喊的什么|哪几个字|哪几句话|哪句话|哪句|问什么|问了什么|"
        r"告诉我|重复了?哪|重复什么|口述|说的是|谁说的|怎么喊|怎么念|怎么讲"),
    "shape": re.compile(
        r"形状|外形|轮廓|什么形状|什么样子|长什么样|什么样|方不方|圆不圆|样子"),
    "color": re.compile(
        r"颜色|色泽|色调|什么色|哪种色|发白|发黑|发青|发红|发黄|多黑|多白"),
    "location": re.compile(
        r"哪里|哪儿|在哪|什么地方|什么位置|什么地点|哪个位置|哪一处|哪一带|"
        r"哪道墙根|从哪|往哪|去向|位置|何处|哪边|方向|哪个方向|哪头|从哪里|"
        r"到哪里|在何处"),
    "width": re.compile(
        r"多宽|宽度|宽多少|宽了?多少|有多宽|宽窄|宽不宽|几尺宽|几寸宽|多窄"),
    "size": re.compile(
        r"多大|大小|多粗|多细|多长|多高|多厚|多沉|多重|尺寸|体积|规模|"
        r"粗不粗|大不大|长不长|高不高|厚不厚|多深|多浅"),
    "timing": re.compile(
        r"什么时候|何时|几时|多久|多长时间|多少时间|几点|哪天|哪一天|哪年|"
        r"哪月|几号|几个时辰|多少步|多少天|多少年|多久以后|后来|当时|之前|"
        r"上次|起初|最初|最早|原先|原来|当初|最后|次日|翌日|当晚|那晚|那夜"),
    "result": re.compile(
        r"结果|如何|怎么样|怎么了|发生什么|发生了什么|怎么回事|反应|最后|后来|"
        r"是否|有没有|成没成|成功了吗|失败了吗|变成什么|变成|什么变化|有变化|"
        r"如何了"),
    "texture": re.compile(
        r"质感|质地|触感|手感|纹理|摸起来|摸着|捏起来|软硬|粗糙|光滑|"
        r"什么感觉|感觉怎么样|摸上去"),
}

# 条目侧（content+quote）字面信号：与问题侧同一槽位名，只做子串/正则命中。
_SLOT_ENTRY_PATTERNS = {
    "quantity": re.compile(
        r"(?:[0-9０-９]+|[一二两三四五六七八九十百千万亿半零]+)"
        r"(?:个|只|条|块|步|根|件|次|张|段|截|点|寸|分|秒|天|年|岁|层|排|位|"
        r"支|把|面|篇|章|句|声|下|遍|趟|拨|人|片|颗|枚|粒|滴|双|对|份|群|批|"
        r"堆|袋|杯|碗|瓶|盒|套|本|页|行|列|级|道|重|尺|米|厘米|毫米|丈|斤|"
        r"公斤|克|吨|升|毫升|周|小时|分钟|刻|更|夜|宿|些)"),
    "reported_speech": re.compile(
        r"[“”\"「」『』]|说|回答|答复|答|喊|叫|重复|念|告诉|嘱咐|提醒|"
        r"低语|嘀咕|嘟囔|嚷|吼|称|声称|据说|问|口述|说道|答道|喊道|叫道"),
    "shape": re.compile(
        r"方形|圆形|方正|方方正正|四四方方|四角|方块|方砖|长方|正方|圆环|"
        r"圆圈|圆盘|椭圆|三角|弧形|弧线|拱形|长条|条形|条状|扁平|菱形|梯形|"
        r"六角|八角|轮廓|直边|弯曲|齐整|规则|不规则|棱角|尖角|圆弧|直线|"
        r"曲线|块状|片状|柱状|球状|方整|圆润|方的|圆的"),
    "color": re.compile(
        r"颜色|色泽|色调|[红橙黄绿青蓝紫黑白灰褐棕银金]色|"
        r"(?:发|很|好|太|更|泛|透|偏)[红橙黄绿青蓝紫黑白灰褐棕]|"
        r"[红橙黄绿青蓝紫黑白灰褐棕]的|漆黑|雪白|鲜红|暗红|灰白|通红|苍白|"
        r"乌黑|银白|金黄|碧绿|绯红|橘黄|青黑|黑乎乎|白花花"),
    "location": re.compile(
        r"(?:在|于|从|往|向|到|进|出|嵌|放|挂|贴|藏|塞|收|装|躺|立|堆|停|落|"
        r"伸|探|钻|埋|沉|浮|流|滴|倒|掉|位于)[^。；，！？\n]{0,8}"
        r"(?:里|上|下|中|内|外|旁|边|角|处|底|顶|前|后|间|面|侧|方|方向|位置|"
        r"地方|附近|对面|间隙|角落|中央|口|头|端|根|壁|层|排|行|列|袋)|"
        r"里面|上面|下面|左边|右边|前边|后边|旁边|中间|底下|顶上|角落|附近|"
        r"对面|间隙|内袋|口袋|衣袋|外套|抽屉|柜子|箱子|盒子|房间|屋里|门外|"
        r"门口|窗边|墙根|山壁|石壁|地面|头顶|脚下|脚底|位置|地方|方向|东边|"
        r"西边|南边|北边|入口|出口|码头|岸边|水底|泥里|石阶|门后|身后|面前|"
        r"眼前|身上|手中|手里|怀里|桌上|桌面|墙上|门边|四周|两旁|两侧|一边|"
        r"地下|地上|空中|远处|近处|前方|后方|左侧|右侧|东侧|西侧|南侧|北侧|"
        r"中央|正中|石面|内里"),
    "width": re.compile(
        r"宽|窄|宽窄|宽度|侧身|容得下|容不下|只能容|只能过|只能侧身|"
        r"一线|一寸"),
    "size": re.compile(
        r"粗|细|大小|尺寸|体积|规模|巨大|很大|很小|高大|矮小|庞大|微小|"
        r"粗大|粗壮|细长|细弱|短小|很高|很矮|很厚|很薄|很长|很短|很重|很轻|"
        r"沉重|重得|轻得|大得|小得|高得|矮得|厚得|薄得|长得|短得|只比|"
        r"粗不了|粗细|高度|宽度|长度|厚度|重量|"
        r"[0-9０-９零一二两三四五六七八九十百千万半]+"
        r"(?:寸|尺|米|厘米|毫米|丈|公里|公斤|斤|克|吨|升|毫升)"),
    "timing": re.compile(
        r"(?:[0-9０-９零一二两三四五六七八九十百千万半]+(?:个)?"
        r"(?:天|年|月|日|号|时|小时|分钟|分|秒|刻|周|星期|个月|步|更|夜|宿)"
        r"(?:后|前|之后|以前|以后|左右|上下|时)?)|"
        r"(?:第[0-9零一二两三四五六七八九十百]+(?:天|轮|次|步|日|年|月))|"
        r"清晨|早晨|早上|上午|中午|下午|傍晚|晚上|夜间|夜里|深夜|午夜|黎明|"
        r"黄昏|白天|现在|刚才|当时|以前|之前|之后|以后|后来|随后|接着|然后|"
        r"立刻|马上|片刻|一会儿|半晌|许久|很久|短暂|瞬间|终于|最初|起初|"
        r"最早|最后|先前|事先|首先|先是|届时|那天|那晚|那夜|次日|翌日|当晚|"
        r"下一秒|一瞬间"),
    "result": re.compile(
        r"结果|最终|最后|变成|变为|成了|停在|停住|卡住|卡进|卡在|定住|松动|"
        r"稳住|纹丝不动|不动|没动|动了|没有|没能|未能|未|成功|失败|反应|"
        r"发生|结束|完成|露出|出现|消失|碎裂|断裂|裂开|断开|塌|掉下|倒下|"
        r"熄灭|亮起|打开|关上|恢复|改变|不变|没变|毫无|照旧|依旧|如常|"
        r"落定|停摆|静止"),
    "texture": re.compile(
        r"光滑|粗糙|硬|软|凉|热|温|湿|干|涩|滑|黏|粘|绒|毛|冰|暖|冷|硬挺|"
        r"松软|坚硬|柔软|冰凉|温暖|细腻|平整|凹凸|刺|钝|锋利|沉|轻|深|浅|"
        r"质感|质地|触感|手感|纹理|细滑|滑腻|干涩|湿润|毛糙|坑洼|光溜|"
        r"硬邦邦|软绵绵|凉丝丝|冷冰冰|热乎乎"),
}

# ---- 历史检索 ----
MAX_TOTAL_LINES = 14          # 条目/事件/伤痕 + 旧事原文块，合计 ≤14 行（含表头）
HISTORY_MAX_FRAGS = 3         # top 3 片段
HISTORY_MAX_CHARS = 180       # 每段 ≤180 字
HISTORY_LEAD_CHARS = 60       # 片段截取：命中词前留 60 字上下文（防切掉紧邻的人名/物名）
HISTORY_WINDOW = 8            # 最近 8 轮已在模型上下文，不重复取（旧事 = 窗口外）
HISTORY_DECAY_ROUNDS = 60     # 时间衰减：1/(1+age/60)
HISTORY_MIN_FRAG = 2          # 关键词片段：2–6 字
HISTORY_MAX_FRAG = 6
HISTORY_CHAR_WEIGHT = 0.6     # 单字 n-gram（n=1）弱信号权重（只补「腿/楼/信」这类字）
HISTORY_DECAY_WEIGHT = 0.3
HISTORY_HEADER = "【旧事原文】以下是问题相关的旧轮叙事（原文摘录，不是记录）："

# 关键词片段停用字/词（只做字面过滤，不做分词/语义判断；去停用词）
HISTORY_STOP_CHARS = set("我你他她它的了吗呢是在有和就都也还这那个把给对里上下中"
                         "什么哪谁怎么为说问叫做过起来时得着想")
HISTORY_STOP_WORDS = ("名字", "地方", "东西", "事情", "样子", "时候", "一直", "后来",
                      "原来", "现在", "当时", "一下", "自己", "我们", "他们", "一个",
                      "这个", "那个", "什么", "哪里", "哪儿", "哪个", "怎么", "为什么",
                      "是不是", "记得", "之前", "上次", "知道", "告诉", "最早", "最后")
# 楼层问句的词面扩展：问「几楼/哪一楼」时，答案词面是「一楼/二楼/三楼/四楼」。
# 注意不含「哪一层/几层」——那是书架/抽屉的层，不是楼层（「书架哪一层」）。
HISTORY_FLOOR_TRIGGERS = ("几楼", "哪一楼", "第几楼")
HISTORY_FLOOR_WORDS = ("一楼", "二楼", "三楼", "四楼")

# ---- 上下文优先 ----
CONTEXT_WINDOW = 8            # 最近 8 轮 narrative_log 正文（已在模型上下文）
CONTEXT_MIN_FRAGS = 2         # 或 ≥2 个互不重叠的非实体片段
CONTEXT_LONG_FRAG = 3         # 至少 1 个 ≥3 字的非实体片段

# ---- 注入位置（state 层 priority 1）----
INJECT_PRIORITY = 1           # 数值小者更硬；whitelist=0，事件链=3

# 五类 ∩ 实际条目类型（role 不是条目类型，见头注「数据口径」）
RECALL_KINDS = tuple(k for k in ("identity", "relation", "possession",
                                 "location", "event")
                     if k in _entity_model.ENTRY_KINDS)
ENTRY_KIND_ORDER = {k: i for i, k in enumerate(RECALL_KINDS)}

# ---- 轻锚 ----
# source_type → IC 口吻的知情来源。只翻译程序枚举，不判断事实真假；
# 未知/空值不渲染（不把内部标签原样漏给 AI）。
SOURCE_TYPE_TEXT = {
    "witness": "你亲眼看见",
    "hearsay": "你听说",
    "read": "你读到",
    "assertion": "有人声称",
}

# ---- 固定文本 ----
HEADER_RECORDS = ("【回忆约束】回答旧事必须使用以下记录；不得改名/换人；"
                  "没有记录就说没记录。")
HEADER_NONE = ("【回忆约束】此事无记录。用角色口吻说“不记得/没听你说过/想不起来”，"
               "不要编，不要解释机制。")

_SPACE_RE = re.compile(r"\s+")
_NORM_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def _ngram_text(text) -> str:
    """问题/条目做字符 n-gram 前归一：去空白与标点，只留字词与数字。"""
    return _NORM_RE.sub("", str(text or ""))


def _ngrams(text) -> set[str]:
    s = _ngram_text(text)
    return {s[i:i + NGRAM_N] for i in range(max(0, len(s) - NGRAM_N + 1))}


def ngram_overlap(question, text) -> int:
    """问题与候选文本共有的字符 n-gram 数（排序第二档）。"""
    return len(_ngrams(question) & _ngrams(text))


# ============================================================
# 触发判定（纯函数，不读状态；测试可直调）
# ============================================================
def strip_quoted(text) -> str:
    """剥离成对引号及其内容（「引号内的话不算问句信号」）。

    只做最简配对（见 QUOTE_PAIRS），不处理嵌套/不成对引号；其余字面原样保留
    （不归一空白、不改顺序、不删标点）。
    """
    s = str(text or "")
    for left, right in QUOTE_PAIRS:
        if left == right:                                  # 直引号：左右同字
            pat = re.escape(left) + "[^" + re.escape(left) + "]*" + re.escape(left)
        else:
            pat = re.escape(left) + "[^" + re.escape(right) + "]*" + re.escape(right)
        s = re.sub(pat, "", s)
    return s


def _ends_with_qword(t: str) -> bool:
    """句末疑问词判定：先剥句末助词/语气词（TAIL_PARTICLES），再比对 QUESTION_END。

    「老周去哪了」「银怀表给谁了」「这是谁的」→ 剥「了/的」后落在疑问词上 → 问句。
    只剥句末连续几个助词，不动句中字面；「什么」不在 QUESTION_END（见头注）。
    """
    if any(t.endswith(w) for w in QUESTION_END):
        return True
    core = t.rstrip("".join(TAIL_PARTICLES))
    return bool(core) and any(core.endswith(w) for w in QUESTION_END)


def is_question(text) -> bool:
    """有问句信号。先剥离成对引号，再按字面判：

    ① 含 `？`/`?`；
    ② 句首命中 QUESTION_START（「哪怕/什么也/什么都」这类陈述起手除外）；
    ③ 句末命中 QUESTION_END，允许其后跟句末助词「了/的/啊/呀/吧/么/嘛/呗/哦」。
    不做分词/句法/语义判断；空文本 → False。
    """
    t = _text(strip_quoted(text))
    if not t:
        return False
    if any(q in t for q in QMARK_CHARS):
        return True
    head_hit = next((w for w in QUESTION_START if t.startswith(w)), "")
    if head_hit and not any(t.startswith(x) for x in NON_QUESTION_START):
        return True
    return _ends_with_qword(t)


def mentions_past(text) -> bool:
    """提到「之前/上次」（触发分支二）。"""
    t = str(text or "")
    return any(w in t for w in PAST_WORDS)


# ============================================================
# 实体定位（只读）
# ============================================================
def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def question_slot_signals(question) -> set[str]:
    """问题 → 命中的字面槽位名集合（纯函数，不调 LLM、不做分词/语义判断）。

    只按 `_SLOT_QUESTION_PATTERNS` 做词面子串/正则命中；空文本 → 空集。
    返回集合只表示「字面像在问这个槽位」，不代表语义理解或硬命中。
    """
    text = _text(question)
    if not text:
        return set()
    return {slot for slot, pattern in _SLOT_QUESTION_PATTERNS.items()
            if pattern.search(text)}


def entry_slot_signals(content, quote="") -> set[str]:
    """条目 content+quote → 命中的字面槽位名集合（纯函数，同问题口径）。

    支持 ``entry_slot_signals("content", "quote")`` 与
    ``entry_slot_signals({"content": ..., "quote": ...})`` 两种直接调用；
    只拼已有文本做词面匹配，不改写、不读 state、不调 LLM。
    """
    if isinstance(content, dict):
        row = content
        body = _text(row.get("content"))
        quote_text = _text(row.get("quote"))
        extra = _text(quote)
        if extra:
            quote_text = quote_text + " " + extra
    else:
        body = _text(content)
        quote_text = _text(quote)
    text = body + " " + quote_text
    if not text.strip():
        return set()
    return {slot for slot, pattern in _SLOT_ENTRY_PATTERNS.items()
            if pattern.search(text)}


def _entity_name(state, entity_id: str) -> str:
    """实体规范名（core.name）；读不到 → ""（不猜）。"""
    try:
        ent = state.get_entity(entity_id) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    core = _as_dict(_as_dict(ent.get("data")).get("core"))
    return _text(core.get("name"))


def _aliases(state, entity_id: str) -> list[str]:
    try:
        return [a for a in _entity_model.list_aliases(state, entity_id) if a]
    except Exception:      # noqa: BLE001 - 只读防呆
        return []


def _coord_slot(state, entity_id: str) -> str:
    """实体坐标末段（scene/parent/slot 的 slot）；无坐标 → ""。"""
    try:
        placement = _entity_model.get_placement(state, entity_id)
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    coord = _text(_as_dict(placement).get("coord"))
    return coord.rsplit("/", 1)[-1] if coord else ""


def collect_entities(state, text) -> list[str]:
    """自由文本 → 最多 MAX_ENTITIES 个已登记实体 id（只读，不猜）。

    ① 循环用 `resolve_mention` 取最长命中，剥掉命中字面后再解析下一个
       （「老周说叔父去哪了」→ 老周 + 叔父，两个都查，不漏第二个）；
    ② 再补「坐标末段」命中（位置指代；≥2 字，防「门口」这类通用位置）；
    ③ 去重保序，超上限截断；坏档/空文本 → []。
    """
    raw = str(text or "")
    norm = _SPACE_RE.sub("", raw)
    out: list[str] = []
    remaining = norm
    while remaining and len(out) < MAX_ENTITIES:
        hit = _entity_model.resolve_mention(state, remaining)
        if not hit:
            break
        eid = _text(hit.get("entity_id"))
        if eid and eid not in out:
            out.append(eid)
        matched = _text(hit.get("matched"))
        if matched and matched in remaining:
            remaining = remaining.replace(matched, "", 1)
        else:
            break       # 归一后与原文不一致（如内部空白）→ 只信首个，不猜更多
    if len(out) < MAX_ENTITIES and norm:
        try:
            entities = state.list_entities(only_world=False)
        except Exception:      # noqa: BLE001 - 只读防呆
            entities = []
        for ent in entities or []:
            eid = _text(_as_dict(ent).get("id"))
            if not eid or eid in out:
                continue
            slot = _coord_slot(state, eid)
            if len(slot) >= MIN_COORD_CHARS and slot in norm:
                out.append(eid)
                if len(out) >= MAX_ENTITIES:
                    break
    return out


# ============================================================
# 取数：
#   条目（identity/relation/role/location）+ 事件卡（who/target 命中）
# ============================================================
def _clip(text, limit: int = MAX_LINE_CHARS) -> str:
    s = _text(text)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _story_time_text(story_time) -> str:
    """``{day, slot}`` → 「第3天 上午」；缺段只写有的那段，全缺 → ""。"""
    st = _as_dict(story_time)
    day_text = ""
    try:
        day = int(st.get("day"))
    except (TypeError, ValueError):
        day = None
    if day is not None and day >= 1:
        day_text = f"第{day}天"
    slot = _text(st.get("slot"))
    if day_text and slot:
        return f"{day_text} {slot}"
    return day_text or slot


def render_entry_anchor(row: dict) -> str:
    """条目 → IC 轻锚：``（第3天 上午，你亲眼看见）``。

    · 有 story_time → 写时间；有合法 source_type → 写来源；
    · 只有一样写一样；两样都没有 / 都认不出 → ""（不写空括号）；
    · 只读行内字段，不读 state、不推断。
    """
    parts: list[str] = []
    time_text = _story_time_text((row or {}).get("story_time"))
    if time_text:
        parts.append(time_text)
    source_text = SOURCE_TYPE_TEXT.get(_text((row or {}).get("source_type")), "")
    if source_text:
        parts.append(source_text)
    return f"（{'，'.join(parts)}）" if parts else ""


def render_entry_quote(row: dict) -> str:
    """条目 quote → 追加片段：``（原文：…）``（只拼已有字段，不改写内容）。

    · quote 非空且**不包含于** content 才追加（quote 已被 content 包含时不重复）；
    · quote 与 content 同样走 `_clip`（单行上限 MAX_LINE_CHARS 520）；
    · `config.RECALL_QUOTE_ENABLED` 关（显式 0）→ ""，只渲染 content（开关法）。
    """
    if not bool(getattr(config, "RECALL_QUOTE_ENABLED", False)):
        return ""
    row = _as_dict(row)
    quote = _text(row.get("quote"))
    content = _text(row.get("content"))
    if not quote or quote in content:
        return ""
    return f"（原文：{_clip(quote)}）"


def _entry_recency(row) -> tuple[int, int]:
    """条目排序第三档「最近 story_time」：先 day，再写入轮次（旧档无时间的退化）。"""
    stime = _as_dict((row or {}).get("story_time"))
    try:
        day = int(stime.get("day") or 0)
    except (TypeError, ValueError):
        day = 0
    try:
        rnd = int((row or {}).get("round") or 0)
    except (TypeError, ValueError):
        rnd = 0
    return day, rnd


def _entry_candidates(state) -> list[tuple[int, int, int, int, str, dict]]:
    """全部实体的全部 active 条目（「取全部 active 条目」）。

    返回 `(entity_hit, ngram, day, round, entity_id, row)` 的未排序候选；
    entity_hit 由调用方在排序时按命中实体集合置 1（此处占位 0）。
    """
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out = []
    for ent in entities or []:
        eid = _text(_as_dict(ent).get("id"))
        if not eid:
            continue
        name = _entity_name(state, eid)
        if not name:
            continue
        try:
            rows = _entity_model.list_entries(state, eid, active_only=True)
        except Exception:      # noqa: BLE001 - 只读防呆
            continue
        for row in rows:
            kind = _text(row.get("kind"))
            content = _text(row.get("content"))
            if kind not in RECALL_KINDS or not content:
                continue
            day, rnd = _entry_recency(row)
            text = name + content + _text(row.get("quote"))
            out.append((0, ngram_overlap("", text), day, rnd, eid, row))
    return out


def ranked_entry_lines(state, entity_ids: list[str], question: str = "",
                       limit: int = MAX_LINES) -> list[str]:
    """全部 active 条目 → 按「实体命中 > 槽位匹配 > 问题 n-gram > story_time」取 topN 行。

    · 候选池是**全部实体**的 active 条目（不只命中实体），因此没被问题直接
      指名的条目（如「书架第三层」）也能按问题词面被取到；
    · 每个实体最多 MAX_ENTRIES_PER_ENTITY 条，同一实体的多条合一行；
    · 排序是字典序（实体命中 → 槽位匹配数 → n-gram 重叠数 → story_time.day →
      写入轮次），不是加权和——各档优先级即字面顺序；槽位匹配只在
      `config.RECALL_SLOT_ENABLED` 开时插入（缺省 1；显式 0 逐字走旧排序）；
    · 普通问句同分按 day/round **降序**（最近优先）；问句含早期线索词
      （EARLY_QUESTION_WORDS）时同分按 day/round **升序**（早期优先）；
    · 渲染：选中条目 `content + 轻锚` 后，若 quote 非空且不在 content 中，
      追加 `（原文：<quote>）`（`RECALL_QUOTE_ENABLED=1` 缺省；显式 0 只读
      content）；quote 与 content 同样 `_clip`。选条/触发/排序不改。
    """
    if limit <= 0:
        return []
    hit = set(entity_ids or [])
    slot_enabled = bool(getattr(config, "RECALL_SLOT_ENABLED", False))
    q_slots = question_slot_signals(question) if slot_enabled else set()
    scored = []
    for s in _entry_candidates(state):
        eid, row = s[4], s[5]
        ng = ngram_overlap(question,
                           _entity_name(state, eid) + _text(row.get("content"))
                           + _text(row.get("quote")))
        if slot_enabled:
            # 槽位命中数只作排序一档：排在实体命中之后、n-gram/时间之前。
            slot_match = len(q_slots & entry_slot_signals(row))
            scored.append((1 if eid in hit else 0, slot_match, ng,
                           s[2], s[3], eid, row))
        else:
            scored.append((1 if eid in hit else 0, ng, s[2], s[3], eid, row))
    early = any(w in _text(question) for w in EARLY_QUESTION_WORDS)
    if slot_enabled:
        if early:
            scored.sort(key=lambda x: (x[0], x[1], x[2], -x[3], -x[4]),
                        reverse=True)
        else:
            scored.sort(key=lambda x: x[:5], reverse=True)
    elif early:
        # 同实体命中、同 n-gram 时，早期问句按 day/round 升序优先
        scored.sort(key=lambda x: (x[0], x[1], -x[2], -x[3]), reverse=True)
    else:
        # 普通问句保持现状：实体命中 > n-gram > day/round 降序
        scored.sort(key=lambda x: x[:4], reverse=True)   # 稳定排序：同分保持实体/追加序
    picked: list[str] = []
    rows_by_eid: dict[str, list[dict]] = {}
    for s in scored:
        if slot_enabled:
            entity_hit, ng, eid, row = s[0], s[2], s[5], s[6]
        else:
            entity_hit, ng, eid, row = s[0], s[1], s[4], s[5]
        # 相关性闸门：非命中实体且问题 n-gram 零重叠的条目不是本轮记录，
        # 不拿「最近条目」硬填 topN（否则任何问句都会取出无关事实）。
        # 槽位只改排序，不放宽准入（不变更触发/候选范围）。
        if not entity_hit and not ng:
            continue
        rows = rows_by_eid.get(eid)
        if rows is not None:
            if len(rows) < MAX_ENTRIES_PER_ENTITY:
                rows.append(row)
            continue
        if len(picked) >= limit:
            continue
        rows_by_eid[eid] = [row]
        picked.append(eid)
    lines: list[str] = []
    for eid in picked:
        name = _entity_name(state, eid)
        if not name:
            continue
        content = "；".join(_clip(r.get("content")) + render_entry_anchor(r)
                           + render_entry_quote(r)
                           for r in rows_by_eid[eid])
        lines.append(_clip(f"- {name}：{content}"))
    return lines[:limit]


def entity_record_lines(state, entity_id: str) -> list[str]:
    """单个实体的条目行（兼容旧调用）：`- {记录名}：{事实1}；{事实2}`。

    只取 RECALL_KINDS 内的**有效**条目（list_entries active_only=True）；
    空 content / 无规范名 / 坏档 → []。v2 起与全量排序共用同一渲染。
    """
    return ranked_entry_lines(state, [entity_id], limit=1)



def render_residue_line(name: str, content) -> str:
    """一条伤痕 → 注入行：``- 老周：左腿旧伤，阴雨天会疼（旧伤）``。

    只做「规范名 + content + 固定尾标」拼接与单行截断；不读 state、不推断、
    不改写 content，也不把内部 kind/from_entry 漏给 AI（盲 AI 原则）。
    """
    return _clip(f"- {_text(name)}：{_text(content)}{RESIDUE_TAG}")


def residue_lines(state, entity_ids: list[str], limit: int = MAX_RESIDUES) -> list[str]:
    """实体 active 伤痕 → 注入行（最多 limit 条，「最多 2 条」）。

    只读 `entity_residue`（list_residues active_only=True：valid_to>0 不注入）；
    按实体命中顺序、伤痕追加序取，取满 limit 即停。空 content / 无规范名 /
    坏档 → 跳过（不写空行）。与条目是否还有效无关——旧条目失效后伤痕仍可注入。
    """
    if limit <= 0:
        return []
    out: list[str] = []
    for eid in entity_ids:
        name = _entity_name(state, eid)
        if not name:
            continue
        try:
            rows = _entity_model.list_residues(state, eid, active_only=True)
        except Exception:      # noqa: BLE001 - 只读防呆
            continue
        for row in rows:
            content = _text(row.get("content"))
            if not content:
                continue
            out.append(render_residue_line(name, content))
            if len(out) >= limit:
                return out
    return out


def _event_text(ev: dict) -> str:
    """事件卡一条事件的全文（问题 n-gram 排序用；只拼已有字段，不推断）。"""
    return "".join(_text((ev or {}).get(k)) for k in
                   ("who", "target", "action", "place", "before", "after",
                    "because", "quote"))


def _coord_parts(state, entity_id: str) -> set[str]:
    """实体坐标链（place_16/place_2 → {place_16, place_2}），用于地点归属。"""
    try:
        placement = _entity_model.get_placement(state, entity_id)
    except Exception:      # noqa: BLE001 - 只读防呆
        return set()
    coord = _text(_as_dict(placement).get("coord"))
    return {p for p in coord.split("/") if p}


def _place_name_map(state) -> dict[str, str]:
    """place 显示名/别名 → entity_id（事件卡 place 字段只有显示名）。"""
    out: dict[str, str] = {}
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        entities = []
    for ent in entities or []:
        eid = _text(_as_dict(ent).get("id"))
        name = _entity_name(state, eid)
        if not eid or not name:
            continue
        out.setdefault(name, eid)
        for alias in _aliases(state, eid):
            if alias:
                out.setdefault(alias, eid)
    return out


def _event_related(ev: dict, metas: dict, hit_coords: set[str],
                   place_map: dict[str, str],
                   place_coords: dict[str, set[str]]) -> bool:
    """事件是否命中已登记实体：id 键 → 全字段名字子串 → 事件地点归属命中地点。

    只做字面匹配与坐标前缀归属，不判断语义相关性（程序管客观是否）。
    """
    who_id = _text(ev.get("who_entity_id"))
    target_id = _text(ev.get("target_entity_id"))
    if who_id in metas or target_id in metas:
        return True
    text = _event_text(ev)
    for name, aliases in metas.values():
        for cand in [name, *aliases]:
            if cand and cand in text:
                return True
    place = _text(ev.get("place"))
    if place and hit_coords:
        peid = place_map.get(place)
        if peid and (place_coords.get(peid, set()) & hit_coords):
            return True
    return False



def _render_event_line(round_no: int, ev: dict) -> str:
    """事件卡事件 → 一行注入（`- 事件R{r}：who 对 target action；之后…`）。

    v2 追加 `地点/之后/原话`（只拼已落库字段，不改写）；单行 ≤MAX_LINE_CHARS（520）字。
    原话放在 after 之后，尽量保留问题词面最可能命中的原文。
    """
    who = _text(ev.get("who"))
    target = _text(ev.get("target"))
    action = _text(ev.get("action"))
    if who and target and target not in action:
        core = f"{who} 对 {target} {action}"
    elif who:
        core = f"{who} {action}"
    else:
        core = f"{target} {action}" if target else action
    extras: list[str] = []
    place = _text(ev.get("place"))
    after = _text(ev.get("after"))
    quote = _text(ev.get("quote"))
    because = _text(ev.get("because"))
    if after:
        extras.append(f"之后{after}")
    if quote:
        extras.append(f"原话{quote}")
    if place:
        extras.append(f"地点{place}")
    if because:
        extras.append(f"因{because}")
    if extras:
        core += "；" + "；".join(extras)
    return _clip(f"- 事件R{int(round_no or 0)}：{core}")


def event_record_lines(state, entity_ids: list[str], limit: int,
                       question: str = "") -> list[str]:
    """相关事件卡 → 最多 MAX_EVENTS 张、每张取最相关一条事件行（≤limit）。

    排序：实体命中优先 → 与问题字符 n-gram 重叠 → 最近轮次；
    命中判定含 who/target/action/quote/place 与地点坐标归属；
    取「最近 3 张相关卡」不变，但每张只出一行，
    避免一张多事件卡挤掉条目预算。
    """
    metas = {eid: (_entity_name(state, eid), _aliases(state, eid))
             for eid in entity_ids if eid}
    metas = {k: v for k, v in metas.items() if v[0]}
    if not metas or limit <= 0:
        return []
    hit_coords: set[str] = set()
    for eid in metas:
        hit_coords |= _coord_parts(state, eid)
    place_map = _place_name_map(state)
    place_coords = {peid: _coord_parts(state, peid)
                    for peid in set(place_map.values())}
    try:
        rounds = _event_chain.list_rounds(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    scored: list[tuple[int, int, int, int, dict]] = []
    for r in rounds:
        card = _event_chain.get_card(state, r)
        if not card:
            continue
        for ev in (card.get("events") or []):
            if not isinstance(ev, dict):
                continue
            related = 1 if _event_related(ev, metas, hit_coords, place_map,
                                          place_coords) else 0
            if not related:
                continue
            scored.append((related, ngram_overlap(question, _event_text(ev)),
                           int(r or 0), int(r or 0), ev))
    # 同一张卡只留最相关的一条事件，再按卡排序取前 MAX_EVENTS 张
    best_by_round: dict[int, tuple] = {}
    for s in scored:
        r = s[2]
        if r not in best_by_round or s[:2] > best_by_round[r][:2]:
            best_by_round[r] = s
    ordered = sorted(best_by_round.values(), key=lambda x: x[:3], reverse=True)
    picked = sorted(ordered[:MAX_EVENTS], key=lambda x: x[2])
    return [_render_event_line(r, ev) for _, _, r, _, ev in picked][:limit]


def keyword_fallback_lines(state, text, limit: int = FALLBACK_LINES) -> list[str]:
    """无实体命中：用问题关键词在全部 active 条目/事件卡中检索 topN。

    只认字符 n-gram 重叠 >0 的候选，按「重叠数 → 最近」排序；空/无命中 → []。
    不做语义检索、不猜测，取不到就返回空（上层落到「无记录」固定行）。
    """
    q = _text(text)
    if not q or limit <= 0:
        return []
    scored: list[tuple[int, int, int, str]] = []
    # 条目：每实体取最相关一条，避免同一实体刷屏
    seen_entities: set[str] = set()
    for s in sorted(_entry_candidates(state), key=lambda x: (x[2], x[3]),
                    reverse=True):
        eid, row = s[4], s[5]
        nm = _entity_name(state, eid)
        if not nm or eid in seen_entities:
            continue
        ov = ngram_overlap(q, nm + _text(row.get("content")))
        if ov <= 0:
            continue
        seen_entities.add(eid)
        line = _clip(f"- {nm}：{_clip(row.get('content'))}")
        scored.append((ov, s[2] * 100 + s[3], 0, line))
    # 事件卡：每张卡取最相关一条
    try:
        rounds = _event_chain.list_rounds(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        rounds = []
    for r in rounds:
        card = _event_chain.get_card(state, r)
        if not card:
            continue
        best = None
        for ev in (card.get("events") or []):
            if not isinstance(ev, dict):
                continue
            ov = ngram_overlap(q, _event_text(ev))
            if ov <= 0:
                continue
            if best is None or ov > best[0]:
                best = (ov, ev)
        if best:
            scored.append((best[0], int(r or 0), 1,
                           _render_event_line(int(r or 0), best[1])))
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    out: list[str] = []
    for _, _, _, line in scored:
        if line in out:
            continue
        out.append(line)
        if len(out) >= limit:
            break
    return out


# ============================================================
# 历史检索：问题关键词片段 + 字符 n-gram + 时间衰减
# ============================================================
def question_fragments(question) -> set[str]:
    """问题里 2–6 字、去停用字/停用词的连续片段。

    楼层问句追加「一楼/二楼/三楼/四楼」词面（问「几楼」时答案是楼层词）；
    其余一律只做字面切分，不做分词/语义/embedding。
    """
    s = _ngram_text(question)
    out: set[str] = set()
    for size in range(HISTORY_MIN_FRAG, HISTORY_MAX_FRAG + 1):
        for i in range(max(0, len(s) - size + 1)):
            frag = s[i:i + size]
            if any(ch in HISTORY_STOP_CHARS for ch in frag):
                continue
            if any(word in frag for word in HISTORY_STOP_WORDS):
                continue
            out.add(frag)
    if any(word in s for word in HISTORY_FLOOR_TRIGGERS):
        out.update(HISTORY_FLOOR_WORDS)
    return out


def question_chars(question) -> set[str]:
    """问题的单字内容字（n=1 字符 n-gram；只作弱信号）。"""
    return {ch for ch in _ngram_text(question) if ch not in HISTORY_STOP_CHARS}


def _idf(df: int, total: int) -> float:
    """平滑 IDF：1 + log((N+1)/(1+df))（只用于同一问题内的候选排序）。"""
    return 1.0 + math.log((total + 1.0) / (1.0 + max(0, int(df))))


def _max_matched(frags: set[str], text: str) -> list[str]:
    """候选文本里命中的极大片段（短片段被长片段包含时不重复计分）。"""
    matched = sorted((f for f in frags if f in text), key=len, reverse=True)
    kept: list[str] = []
    for frag in matched:
        if not any(frag in k for k in kept):
            kept.append(frag)
    return kept


def _history_snippet(body: str, kept: list[str], qchars: set[str],
                     fdf: dict[str, int], cdf: dict[str, int],
                     total: int) -> str:
    """命中轮 → ≤180 字片段：以「最稀有」的命中词/字为锚，前留 60 字上下文。

    只切原文，不改写、不补句；正文不足 180 字时整段返回。
    """
    features: list[tuple[float, int, str]] = []
    for frag in kept:
        features.append((_idf(fdf.get(frag, 0), total), len(frag), frag))
    for ch in (qchars & set(body)):
        features.append((_idf(cdf.get(ch, 0), total), 1, ch))
    if not features:
        return body[:HISTORY_MAX_CHARS].strip()
    features.sort(key=lambda x: (x[0], x[1]), reverse=True)
    anchor = features[0][2]
    pos = body.find(anchor)
    start = max(0, pos - HISTORY_LEAD_CHARS) if pos >= 0 else 0
    return body[start:start + HISTORY_MAX_CHARS].strip()


def history_fragment_lines(state, question, round_no: int,
                           limit: int = HISTORY_MAX_FRAGS) -> list[str]:
    """从 narrative_log 取问题相关的旧事原文片段（≤limit 条、每条 ≤180 字）。

    · 只取 `round_no - record.round > HISTORY_WINDOW` 的窗口外旧叙事（最近 8 轮
      已在模型上下文里，不重复注入）；
    · 问题先切 2–6 字片段；没有片段 → []（无命中不写）；
    · 排序 = 片段 IDF + 字符 n-gram 重叠 + 单字 IDF 弱信号 + 时间衰减；
    · 无任何片段命中的轮不进候选（不拿「最近旧事」硬填）。
    只读 narrative_log，不写状态、不调 LLM。
    """
    if limit <= 0 or not bool(getattr(config, "RECALL_HISTORY_ENABLED", False)):
        return []
    try:
        cur = int(round_no or 0)
    except (TypeError, ValueError):
        cur = 0
    if cur <= 0:
        return []
    frags = question_fragments(question)
    if not frags:
        return []
    chars = question_chars(question)
    try:
        records = _narrative_log.list_records(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    floor_mode = any(word in _ngram_text(question)
                     for word in HISTORY_FLOOR_TRIGGERS)
    candidates = []
    for rec in records:
        try:
            r = int(rec.get("round") or 0)
        except (TypeError, ValueError):
            continue
        body = _text(rec.get("body"))
        if r <= 0 or not body or cur - r <= HISTORY_WINDOW:
            continue
        candidates.append((r, body, _ngram_text(body)))
    if not candidates:
        return []
    if floor_mode:
        # 楼层问句：只留正文里出现楼层词的旧叙事（问「几楼」，答句必含「二楼」类词）。
        floor_hits = [c for c in candidates
                      if any(word in c[2] for word in HISTORY_FLOOR_WORDS)]
        if floor_hits:
            candidates = floor_hits
    total = len(candidates)
    fdf = {f: sum(1 for _, _, t in candidates if f in t) for f in frags}
    cdf = {ch: sum(1 for _, _, t in candidates if ch in t) for ch in chars}
    qn = _ngrams(question)
    scored = []
    for r, body, t in candidates:
        kept = _max_matched(frags, t)
        if not kept:                    # 无片段命中 → 不取（无命中不写）
            continue
        frag_score = sum(len(f) ** 2 * _idf(fdf.get(f, 0), total) for f in kept)
        ng = len(qn & _ngrams(t))
        char_score = sum(_idf(cdf.get(ch, 0), total) for ch in (chars & set(t)))
        decay = 1.0 / (1.0 + max(0, cur - r) / float(HISTORY_DECAY_ROUNDS))
        score = (frag_score + ng + HISTORY_CHAR_WEIGHT * char_score
                 + HISTORY_DECAY_WEIGHT * decay)
        scored.append((score, len(kept), r, body, kept))
    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    lines: list[str] = []
    seen: set[str] = set()
    for _score, _n, r, body, kept in scored:
        snippet = _history_snippet(body, kept, chars, fdf, cdf, total)
        if not snippet or snippet in seen:
            continue
        prefix = f"- 第{r}轮："
        # 片段行总长 ≤180（含「第N轮：」标签）；只截断，不改写。
        snippet = snippet[:max(1, HISTORY_MAX_CHARS - len(prefix))].strip()
        if not snippet or snippet in seen:
            continue
        seen.add(snippet)
        lines.append(prefix + snippet)
        if len(lines) >= limit:
            break
    return lines


def collect_record_lines(state, entity_ids: list[str], limit: int = MAX_LINES,
                         question: str = "") -> list[str]:
    """取数总装：active 条目 topN → 伤痕 → 事件卡；总行数 ≤ limit。

    先取事件卡（≤3 行）再过条目，保证事件预算不被条目挤掉；条目行按
    「实体命中 > 问题 n-gram > 最近 story_time」排；伤痕最多 2 条且仍占同一
    总行数预算。顺序固定为「条目 → 伤痕 → 事件卡」。
    """
    if limit <= 0:
        return []
    event_lines = event_record_lines(state, entity_ids, MAX_EVENTS, question)
    entry_budget = max(0, limit - len(event_lines))
    entry_lines = ranked_entry_lines(state, entity_ids, question, entry_budget)
    residue_budget = max(0, limit - len(event_lines) - len(entry_lines))
    residues = residue_lines(state, entity_ids,
                             min(MAX_RESIDUES, residue_budget))
    return (entry_lines + residues + event_lines)[:limit]


# ============================================================
# 上下文优先：最近窗口已有答案 → 不注入 HIS/旧事原文
# ============================================================
def recent_context_bodies(state, round_no, window: int = CONTEXT_WINDOW) -> list[str]:
    """最近 `window` 轮 narrative_log 正文（模型上下文里已有；只读，不抛）。

    边界与历史检索的「已见」口径同一条：`0 <= cur - r <= window`（这些轮不取
    旧事原文，因为已在模型上下文）。坏档 / 空正文 / 非正轮次直接跳过。
    """
    try:
        cur = int(round_no or 0)
    except (TypeError, ValueError):
        return []
    if cur <= 0:
        return []
    try:
        records = _narrative_log.list_records(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    bodies: list[str] = []
    for rec in records:
        try:
            r = int(rec.get("round") or 0)
        except (TypeError, ValueError):
            continue
        body = _text(rec.get("body"))
        if r <= 0 or not body or not (0 <= cur - r <= window):
            continue
        bodies.append(body)
    return bodies


def _entity_literals(state, entity_id: str) -> list[str]:
    """已登记实体的字面（规范名 + 别名，去重保序）；读不到 → []（不猜）。"""
    name = _entity_name(state, entity_id)
    out = [name] if name else []
    for alias in _aliases(state, entity_id):
        if alias and alias not in out:
            out.append(alias)
    return out


def _disjoint_frag_count(frags, text) -> int:
    """片段在问题文本里能落成几个互不重叠的命中（同一短语切块只算一块）。

    片段本来就是从问题里切出来的；这里按长度优先贪心占位，后到的片段只有找到
    不重叠的出现位置才计一票。用途：v2「2 个非实体片段」要求两票证据来自问题里
    两个不同位置，而不是「最后一页」的「后一」「一页」这类重叠切块凑数。
    """
    s = _ngram_text(text)
    spans: list[tuple[int, int]] = []
    for frag in sorted(set(frags), key=len, reverse=True):
        if not frag:
            continue
        pos = s.find(frag)
        while pos >= 0:
            end = pos + len(frag)
            if all(end <= a or pos >= b for a, b in spans):
                spans.append((pos, end))
                break
            pos = s.find(frag, pos + 1)
    return len(spans)


def context_covered(state, text, entity_ids: list[str] | None = None,
                    round_no: int = 0) -> bool:
    """最近窗口已覆盖本轮问题 → True（纯只读，不写库、不调 LLM）。

    判定链（任何一步取不到 → False，走原逻辑，不跳过）：
    · 片段：`question_fragments`（2–6 字、去停用字/词；不另做分词/语义）；
    · 最近 `CONTEXT_WINDOW` 轮正文（`recent_context_bodies`，与历史检索同一边界）；
    · 实体门槛：问题里命中的已登记实体（`collect_entities`），其规范名/别名仍须
      在最近正文出现（v2 保留；实体名本身**不算**覆盖证据）；
    · 覆盖证据只取**非实体**片段（不是任一实体规范名/别名的子串）：
      至少 1 个 ≥`CONTEXT_LONG_FRAG` 字，或 ≥`CONTEXT_MIN_FRAGS` 个互不重叠片段。
    只做字面匹配：不判断最近正文是否真的回答了问题（那是 AI 的判断）。
    """
    t = _text(text)
    if not t:
        return False
    frags = question_fragments(t)
    if not frags:
        return False
    bodies = recent_context_bodies(state, round_no)
    if not bodies:
        return False
    joined = " ".join(bodies)
    ids = entity_ids if entity_ids is not None else collect_entities(state, t)
    literals: list[str] = []
    for eid in ids or []:
        for lit in _entity_literals(state, eid):
            if lit and lit not in literals:
                literals.append(lit)
    # 实体门槛：问题实体仍须在最近正文出现（v2 不放松这一条）。
    if not any(lit in joined for lit in literals):
        return False
    # 覆盖证据：实体名/别名本身不计（其子串片段全排除）；只认非实体片段。
    evidence = [f for f in frags
                if f in joined and not any(f in lit for lit in literals)]
    if not evidence:
        return False
    if any(len(f) >= CONTEXT_LONG_FRAG for f in evidence):
        return True
    return _disjoint_frag_count(evidence, t) >= CONTEXT_MIN_FRAGS


def context_first_skip(state, text, round_no: int = 0) -> bool:
    """本轮是否因「上下文已覆盖」而跳过注入（trace 用；只读，不抛）。

    与 `build_injection_text` 的前置判定同源：先过「问句 + 触发」闸门，再判
    `context_covered`。开关由调用方读（`build_injection_text` 内已读一次）。
    """
    t = _text(text)
    if not t or t == "__START__" or t.startswith("//") or not is_question(t):
        return False
    entity_ids = collect_entities(state, t)
    if not entity_ids and not mentions_past(t):
        return False
    return context_covered(state, t, entity_ids, round_no)


# ============================================================
# 注入文本组装（纯读；测试直调入口）
# ============================================================
def build_injection_text(state, text, round_no: int = 0) -> str | None:
    """一轮玩家输入 → 注入文本；不该注入时返回 None（不抛）。

    触发：问句信号（？/? 或句首/句末疑问词，引号已剥离）且
    （实体/别名/坐标命中 或 提到之前/上次）；
    有记录 → 表头 + 事实行；触发但无记录 → IC 无记录固定行。
    v2：有实体 → 全 active 条目 + 事件卡按问题词面排序 topN；无实体但提到
    之前/上次 → 问题关键词在条目/事件卡中检索 top3。
    v3：问题有 2–6 字片段时，从 narrative_log 取窗口外旧叙事 top3（每行 ≤180 字），
    与条目/事件合计 ≤14 行；无片段/无命中不写【旧事原文】块。
    上下文优先：`RECALL_CONTEXT_FIRST=1` 时先判「最近窗口已覆盖」
    （非实体片段 ≥1 个 ≥3 字或 ≥2 个互不重叠 + 问题实体也在最近 8 轮正文里）
    → 直接返回 None，不注入。缺省 0（关态逐字回旧逻辑）。
    `__START__` / 空 / OOC（// 前缀）/ 非问句 → None。
    """
    t = _text(text)
    if not t or t == "__START__" or t.startswith("//"):
        return None
    if not is_question(t):
        return None
    entity_ids = collect_entities(state, t)
    if not entity_ids and not mentions_past(t):
        return None
    # 上下文优先：KP 视野内已有事实 → 不注入 HIS/旧事原文；
    # 关态（缺省 0 / 显式 0）时跳过本判定，与关闭态逐字相同（开关法）。
    if bool(getattr(config, "RECALL_CONTEXT_FIRST", False)) and \
            context_covered(state, t, entity_ids, round_no):
        return None
    # v3：先取「旧事原文」片段（≤3 行），条目/事件卡吃剩下的总行预算，
    # 保证合计 ≤MAX_TOTAL_LINES（含固定表头）。
    history_lines = history_fragment_lines(state, t, round_no, HISTORY_MAX_FRAGS)
    history_overhead = (1 + len(history_lines)) if history_lines else 0
    record_limit = min(MAX_LINES,
                       max(0, MAX_TOTAL_LINES - 1 - history_overhead))
    if entity_ids:
        lines = collect_record_lines(state, entity_ids, limit=record_limit,
                                     question=t)
    elif mentions_past(t):
        lines = keyword_fallback_lines(
            state, t, min(FALLBACK_LINES, record_limit))
    else:
        lines = []
    if not lines and not history_lines:
        return HEADER_NONE
    out = [HEADER_RECORDS, *lines]
    if history_lines:
        out.append(HISTORY_HEADER)
        out.extend(history_lines)
    return "\n".join(out)


# ============================================================
# 模块接线（开关开时由 coc/assembly 注册；on_player_input 注入）
# ============================================================
class RecallContract(BaseModule):
    """回忆契约模块。

    只在 `config.RECALL_CONTRACT_ENABLED=1` 时被 `coc/assembly.build_coc_engine`
    注册到模块总线；每轮**问句**命中时把已有记录注入 static 前缀层 priority=0
    （`config.QA_PREFIX_ENABLED=0` 时回退 state 层 priority=1）。
    上下文优先：`RECALL_CONTEXT_FIRST=1` 且最近 8 轮正文的非实体
    片段已覆盖时（见 `context_covered`）不注入，只留一条 skip trace；缺省 0。
    只读：不写状态、不调 LLM、不改生成提示词。
    """

    name = MODULE_NAME
    description = ("回忆契约：提问旧事时程序取记录与旧事原文片段、贴近问题注入"
                   "（要求用记录名，无记录用角色口吻说不记得）")
    reads = {"entity", "entity_entry", "entity_residue", "event_chain",
             "narrative_log"}
    writes = set()
    execution_order = 30
    priority = INJECT_PRIORITY
    default_enabled = True               # 注册与否由开关决定（assembly 侧）

    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        if not bool(getattr(config, "RECALL_CONTRACT_ENABLED", False)):
            return                      # 关态零调用（即便模块被手工注册）
        block = build_injection_text(ctx.state, text, ctx.round_no)
        if not block:
            # 上下文优先跳过不是「没触发」：留一条 skip trace（不注入），
            # 便于统计注入下降；与 inject 分开，不污染注入计数。
            if bool(getattr(config, "RECALL_CONTEXT_FIRST", False)) and \
                    context_first_skip(ctx.state, text, ctx.round_no):
                try:
                    ctx.bus.trace(MODULE_NAME, "skip",
                                  f"round={ctx.round_no} 上下文已覆盖，跳过注入")
                except Exception:      # noqa: BLE001 - trace 面失败不影响本轮
                    pass
            return
        # QA 回忆前缀注入：默认上移 static 前缀层（priority=0）；显式 0 回退 state。
        if bool(getattr(config, "QA_PREFIX_ENABLED", False)):
            layer, priority = "static", 0
        else:
            layer, priority = "state", INJECT_PRIORITY
        ctx.ai.inject_context(layer, block, priority=priority)
        try:
            n = len(block.splitlines()) - 1 if block != HEADER_NONE else 0
            ctx.bus.trace(MODULE_NAME, "inject",
                          f"round={ctx.round_no} 注入回忆约束"
                          f"（记录行 {max(0, n)}，priority={priority}，layer={layer}）")
        except Exception:      # noqa: BLE001 - trace 面失败不影响注入
            pass
