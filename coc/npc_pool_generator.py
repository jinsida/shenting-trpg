# -*- coding: utf-8 -*-
"""NPC 内层生成器 v0
=====================================================

定位
----
与「当前上下文」**隔离**的预生成器：只读**世界基调**，一次生成 5 张
`npc_pool` 内层卡（3 flat / 1 ordinary / 1 complex），供后续绑定使用。

隔离的含义
------------------------
输入**只允许**来自 `world_foundation.module_config` 的五个世界基调字段：

    era            年代
    region         地域
    tone           基调（轻松/常规/诡异）
    atmosphere_word 氛围词
    world_setting  世界设定（阶层与禁忌写在这里；本模块**不另造字段**）

显式**不读**：场景 / 实体（名字、简介、关系、坐标）/ 剧情构想（world_prefs
的 plot）/ 会话历史 / 大纲 / 线索。生成调用发给 LLM 的消息里，因此不含任何
「当前世界」的具体名字与事件——这是本模块「与上下文隔离」的验收面。

校验为什么又读实体/场景
------------------------------------
生成**之后**有一道客观闸门：卡片正文不得出现
  · 当前实体名（pc / npc / item / place 的 core.name 与非空别名）；
  · 当前场景名（全部 place 名 + `scene.active` 的 name）；
  · role 词（固定的职业/身份/头衔词表，见 `ROLE_WORDS`）。
读实体/场景**只用于建禁止表**，不进入 prompt（读与写分开：输入隔离，输出校验）。
另外校验 schema、5 张与 3/1/1 分布、长度/条数、secret 枚举；任一不过整批拒绝，
**池里一个字都不写**（不写部分卡）。

异步补池
------------------------------------------
`replenish_one(state)` 是**单张补池**入口；`replenish_to_target(state)` 是**后台
任务体**：`entity_scan` 每次成功绑定池卡后只 `schedule_replenish(state)`（同一事件
循环 `asyncio.create_task`，**不 await**），任务体用**同一隔离输入面**（只读世界
基调五字段）逐张新生成内层卡，过**同一客观校验**（schema / 外层字段 / 长度条数 /
secret 枚举 / 禁止当前实体名·场景名·role 词）后，经**同一写入路径**
`npc_pool.save_card` 入池；`card_id` 取池里现有最大 `inner_NN` 的下一个，不与
已绑卡撞号。任务循环到池中 unused 回到 **5**（`TARGET_UNUSED`）后自行结束；绑卡时池可短暂 4、池空绑卡不阻塞。

口径：

- **只给世界基调**：单张 prompt 只含 `render_tone_block(tone)`，不读场景/实体/
  剧情/历史（隔离输入面不变；禁止表仍只在**生成后**读，不进 prompt）。
- **单张校验 = 逐项校验面，去掉「5 张 / 3-1-1 分布」这两条开池约束**：
  单张补池不是一次开池，张数与分布是开池目标而不是单卡合法性（见 `validate_one_card`
  复用 `_validate_card_common`，`validate_cards` 仍保留开池校验，两处一张卡走同一
  段代码）。深度由 AI 自己判断（`flat|ordinary|complex` 三枚举之一），程序不按池内
  配比挑选、不重排——分工原则 / AI 判断权保留。
- **失败只报告、只 trace，永不抛**：LLM 异常 / 超时 / 坏 JSON / 校验不过 / 存池
  失败 → `{"ok": False, "stored": 0, "error": ...}`；绑定与实体登记已经完成，不回滚、
  不阻塞轮次（有序度：容忍失误，池少一张就少一张，不设硬阈值、不做全覆盖防御）。
  后台任务遇失败**即结束**（不在后台空转重试）；下一次绑卡再触发补池。
- **同池最多 1 个任务**：去重在接线层 `entity_scan.schedule_replenish`（进程内
  `state → task` 表）；本模块只提供任务体，不认识任务表、不注册钩子。
- **同事件循环、不跨循环**：`asyncio.create_task` 在 `entity_scan` 钩子所在循环
  里起任务。httpx keep-alive 连接绑在创建它的循环上，换线程/换循环会
  `RuntimeError: Event loop is closed`——故不做跨循环桥接。
- **不新增开关**：与开池共用 `config.NPC_POOL_GENERATOR_ENABLED`（缺省 0）。关态
  `replenish_one` / `replenish_to_target` 首行返回 `skipped="switch_off"`——零 LLM
  调用、零写入、零 trace；接线层连 import 都不做。
- **触发点为什么不在 `npc_pool.bind_pool_card` 里**：`coc/npc_pool` 是纯存储面
  （存/绑/读/渲染，零 LLM、零模块依赖）；若让它在绑定里反向调生成器，会把 LLM
  拉进 NPPOOL 的直测路径、形成 `npc_pool ↔ npc_pool_generator` 的模块环。故触发
  放在**接线层** `entity_scan`：`apply_mentions` 落账（绑定成功）之后只调度，语义
  仍是「`bind_pool_card` 成功后触发补池」，且绑定与补池各守各的层
  （分工原则 / 剃刀）。

宪法依据
--------------------------------------------------
· 分工原则（程序管客观是否，AI 管叙事应该）：程序只给世界基调、定 schema 与
  客观禁止表；「这个人内层具体写什么」是 AI 的判断。生成物好不好、像不像人，
  程序不评分、不改写、不补全。
· 第一设计原则（只预设状态，不预设剧情）：生成的是**状态**（过去/恐惧/习惯/
  说话方式/表面与底下的矛盾），不是剧情节点、不是与主角的关系、不是使命。
· AI 判断权保留：程序不因为「卡片与当前剧情不贴合」而重写或挑选——不贴合是
  设计意图（人物先成立，剧情再容纳它）。
· 盲 AI 原则：生成面与运行面隔离。本模块不注入 KP 提示、不注册工具；产出的
  卡只落 `npc_pool`，KP 仍只经 `npc_pool.play_brief` 看到四行短笺。
· 有序度（容忍失误、不做全覆盖防御）：LLM 超时/异常/坏 JSON/分布不对/命中
  禁止表 → 记报告返回，**开局不阻塞**；池空就空着，后续按需补。
· 剃刀原理：只做「读基调 → 一次生成 → 校验 → 存池」；不做按需补生成、不做
  绑定、不做匹配、不接 KP 提示、不做 UI。
  补池只**增**两个同口径入口（`replenish_one` 单张、`replenish_to_target`
  后台任务体），复用同一输入面 / 同一校验代码 / 同一写入路径；不新增开关、
  不改绑定语义、不把生成器拉进 `npc_pool`（触发在接线层）。
· 开关法：`config.NPC_POOL_GENERATOR_ENABLED` 缺省 0。关态工厂不注册本模块，
  模块方法即便被手工直调也先看开关直接返回——零 LLM 调用、零写入、零 trace，
  与加本功能之前逐项相同。补池入口（`replenish_one` / `replenish_to_target`）
  同样首行看开关。

落点与失败口径
--------------
· 卡只经 `coc/npc_pool.save_card` 写入（唯一写入路径；本模块不直接 `set_data`）。
· 生成失败（任何原因）→ 返回报告 dict，**永不抛异常**；`on_new_session` 里再包
  一层 try/except 兜底，模块总线不会因本模块把会话标记不可用。补池同理：
  `replenish_one` 内部 `build_one` 不抛，模块级入口再包一层兜底；
  `replenish_to_target` 每张重读池、失败即停，外层再兜一层。
· 开池一次会话只生成一次：`on_new_session` 是新会话唯一入口；池已有卡 → 跳过，
  不重复生成（手工重入同款）。
· **池正文不写 StateStore**：卡经
  `coc/npc_pool.save_card` 写**每会话独立文件**（`coc/npc_pool_store`）；
  `on_new_session` 第一行先 `begin_pending` 把 state 从旧会话池解绑、清空内存池，
  生成结果先落内存池，等 `new_game` 拿到会话标识后由 engine 回调归户写文件。
  生成器开关关 / 新会话没开池 → 无文件、无目录、零写入。
· 补池**不是**会话钩子：由 `entity_scan` 在池卡绑定成功后调度后台任务
  （`schedule_replenish`，不 await），不参与 `on_new_session`、不重复开池、
  不改池里已有的卡。**落档不再 flush 补池**；
  补出来的卡在任务完成时即写池文件，下一轮 restore 不会丢。

数据形状（与 `coc/npc_pool` 的卡 schema 完全一致）
--------------------------------------------------
::

    {"card_id": "inner_01",
     "depth": "flat|ordinary|complex",
     "inner": {"history": str, "fears": [str], "habits": [str],
               "voice": str, "contradiction": str},
     "secret": null | {"content": str, "visibility": never|hook|conditional|always,
                       "hints": [str], "stages": [str], "reveal_state": str},
     "status": "unused",
     "bound_entity_id": ""}

卡里**没有** name / role / appearance / persona / goals / relations——由 KP 给，
或在别处生成；本模块拒绝 LLM 输出里带这些字段的卡（不是静默丢弃：整批拒绝）。
"""
from __future__ import annotations

import asyncio
import json
import re
import time

import config  # noqa: E402  （开关 NPC_POOL_GENERATOR_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （别名读面：core.aliases + alias 条目）
from coc import npc_pool as _npc_pool  # noqa: E402  （卡 schema / 唯一写入路径 save_card）
from coc import npc_pool_store as _pool_store  # noqa: E402  （新局开池前把 state 从旧会话池解绑，生成先落内存池，等会话标识生成后由 engine 回调归户写文件）
from engine import llm_scope as _llm_scope  # noqa: E402  （请求作用域优先，多实例不串台）
from engine.json_extract import extract_json_object as _extract_json_object  # noqa: E402  （JSON 提取单源）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402  （模块基类）

MODULE_NAME = "npc_pool_generator"
TONE_FOUNDATION_KEY = "module_config"   # world_foundation 下的世界基调载体

# ---- 输入：只认这五个世界基调字段 ----
TONE_KEYS = ("era", "region", "tone", "atmosphere_word", "world_setting")
TONE_LABELS = {"era": "年代", "region": "地域", "tone": "基调",
               "atmosphere_word": "氛围", "world_setting": "世界设定"}

# ---- 输出：5 张，分布 3 flat / 1 ordinary / 1 complex ----
CARD_COUNT = 5
DEPTH_PLAN = ("flat", "flat", "flat", "ordinary", "complex")
CARD_ID_PREFIX = "inner_"
# 补池目标：池中 unused 回到开池张数（任务完成补回 5）。
# 单源常量：接线层不复制这个数字，后台任务体读这里。
TARGET_UNUSED = CARD_COUNT

# ---- 长度 / 条数（只校验客观上限，不判内容好坏）----
MAX_HISTORY_CHARS = 200
MAX_VOICE_CHARS = 100
MAX_CONTRADICTION_CHARS = 120
MAX_FEARS = 4
MAX_HABITS = 4
MAX_ITEM_CHARS = 30
MAX_SECRET_CONTENT_CHARS = 150
MAX_SECRET_HINTS = 3
MAX_SECRET_STAGES = 3
MAX_SECRET_ITEM_CHARS = 40

# ---- role 词：职业 / 身份 / 头衔 ----
# 只做**字面包含**校验，不做语义分类、不推断。词表刻意保持「明确职业/身份名词」，
# 避免把普通词（如「先生」「东边」）误封；后续要扩只改这一处。
ROLE_WORDS = (
    "掌柜", "老板", "东家", "伙计", "学徒", "账房",
    "医生", "大夫", "护士", "教师", "老师", "警察", "巡警", "侦探",
    "律师", "法官", "神父", "牧师", "修士", "修女", "记者", "编辑",
    "船长", "船夫", "水手", "船主", "码头工", "搬运工", "工头",
    "矿工", "农夫", "渔夫", "屠夫", "铁匠", "裁缝", "木匠", "石匠",
    "厨子", "侍者", "跑堂", "马夫", "车夫", "门房", "管家",
    "仆人", "佣人", "丫鬟", "狱卒", "士兵", "军官", "议员", "官员",
    "乞丐", "妓女", "赌徒", "商人", "行长", "经理",
)
# 卡里**不允许出现的 schema 外字段**（出现 = 整批拒绝，不是静默丢弃）：
# 这些字段会把「角色/名字/外貌」带进内层，违背「内层卡只存内层」。
FORBIDDEN_CARD_KEYS = ("name", "role", "role_slot", "appearance", "persona",
                       "archetype", "goals", "relations", "stats")

# ---- LLM 调用参数 ----
GEN_TIMEOUT = 90.0
GEN_MAX_TOKENS = 2200
GEN_TEMPERATURE = 0.8
GEN_ATTEMPTS = 2                        # 解析/校验失败重试 1 次（附违反说明）

# 当前 llm 取值（与 coc/event_chain、coc/entity_scan 同款：请求作用域优先，
# bind_llm 全局兜底）。new_game 不在 process_round 内 → 走 bind_llm 全局。
_LLM = None


def bind_llm(llm) -> None:
    """装配期绑定同一 llm 实例（零旁路；直调/旧测试兜底）。"""
    global _LLM
    _LLM = llm


def _llm_now():
    """当前该用的 llm：请求作用域（llm_scope）优先，无作用域回退 bind_llm。"""
    _scoped = _llm_scope.get_current()
    return _scoped if _scoped is not None else _LLM


# ============================================================
# 输入面：只读世界基调（不读场景/实体/剧情）
# ============================================================
def world_tone(state) -> dict:
    """读世界基调五字段（缺省空串；坏档按无基调处理，不抛）。

    **只读** `world_foundation.module_config`。不读 world_prefs / 实体 / 场景 /
    历史——这是「与上下文隔离」的唯一输入面。
    """
    try:
        mc = state.get_data("world_foundation", TONE_FOUNDATION_KEY, {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无基调
        mc = {}
    if not isinstance(mc, dict):
        mc = {}
    return {key: str(mc.get(key) or "").strip() for key in TONE_KEYS}


def tone_is_empty(tone: dict) -> bool:
    """五字段全空 = 没有世界基调（不生成，不拿空 prompt 去猜）。"""
    return not any(str((tone or {}).get(key) or "").strip() for key in TONE_KEYS)


def render_tone_block(tone: dict) -> str:
    """世界基调 → prompt 里的一段（只列非空字段，固定顺序）。"""
    lines = ["【世界基调】"]
    for key in TONE_KEYS:
        value = str((tone or {}).get(key) or "").strip()
        if value:
            lines.append(f"- {TONE_LABELS[key]}：{value}")
    return "\n".join(lines)


# ============================================================
# 生成 prompt（程序持有；不含任何当前实体/场景/剧情）
# ============================================================
SYSTEM_PROMPT = """你是人物内层设计者。只根据给定的世界基调，设计 5 个从未出场的人物的「内层」。

你只知道：年代、地域、基调、氛围、世界设定。你不知道任何具体人物、地点、事件，也不要去猜。
每张卡只写五类内层材料：过去经历、最怕、平时习惯、说话方式、表面与底下的矛盾。
不写：姓名、外貌、职业/身份/头衔、住址、组织、任何具体地点、任何剧情事件。
内层要能脱离具体故事独立成立：换一个故事，这个人仍然成立。
同一个人物的五段必须互相兼容，不自我矛盾（「矛盾」指表面与底下的张力，不是前后打架）。
5 张卡的深度分布固定：3 张 flat（薄）、1 张 ordinary（普通）、1 张 complex（复杂）。
flat 可以没有过去、没有底细；complex 要有更长的过去与更复杂的矛盾。
只输出一段 JSON，不要任何解释、前缀或代码块标记。"""

USER_TEMPLATE = """{tone_block}

【输出格式】只输出一段 JSON：
{{"cards":[
  {{"depth":"flat","inner":{{"history":"","fears":[],"habits":[""],"voice":"","contradiction":""}},"secret":null}},
  {{"depth":"flat","inner":{{...}},"secret":null}},
  {{"depth":"flat","inner":{{...}},"secret":null}},
  {{"depth":"ordinary","inner":{{...}},"secret":null}},
  {{"depth":"complex","inner":{{...}},"secret":{{"content":"","visibility":"never|hook|conditional|always","hints":[],"stages":[],"reveal_state":""}}}}
]}}

【硬约束】
- cards 恰好 5 张，深度恰好 3 flat / 1 ordinary / 1 complex。
- inner 五段固定键：history（字符串，可空）、fears（字符串数组）、habits（字符串数组）、voice（字符串，不能空）、contradiction（字符串，可空）。
- 每张卡 voice 必须非空，且 history / fears / habits / contradiction 至少有一段非空。
- secret 可为 null；给了就写 content / visibility / hints / stages / reveal_state，visibility 四选一。
- 长度：history ≤ {h} 字；voice ≤ {v} 字；contradiction ≤ {c} 字；fears / habits 各 ≤ {mf}/{mh} 条、每条 ≤ {mi} 字；secret.content ≤ {sc} 字；hints / stages 各 ≤ {sh}/{ss} 条、每条 ≤ {si} 字。
- 只写内层，不写名字、外貌、职业/身份/头衔、地点、剧情。"""


def render_messages(tone: dict) -> list[dict]:
    """世界基调 → 一次生成请求的 messages（system + user）。纯函数，不读 state。"""
    user = USER_TEMPLATE.format(
        tone_block=render_tone_block(tone),
        h=MAX_HISTORY_CHARS, v=MAX_VOICE_CHARS, c=MAX_CONTRADICTION_CHARS,
        mf=MAX_FEARS, mh=MAX_HABITS, mi=MAX_ITEM_CHARS,
        sc=MAX_SECRET_CONTENT_CHARS, sh=MAX_SECRET_HINTS,
        ss=MAX_SECRET_STAGES, si=MAX_SECRET_ITEM_CHARS)
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


# ------------------------------------------------------------
# 补池 prompt：只生成 1 张
# ------------------------------------------------------------
# 与开池 prompt 的差别**只有张数与分布**：输入面仍是「只给世界基调」，输出仍是
# inner 五段 + secret；深度不预设（AI 判断），程序只校验三枚举。禁止词 / 长度 /
# 条数口径完全一致（复用 `MAX_*` 常量与 `_validate_card_common`）。
SYSTEM_PROMPT_ONE = """你是人物内层设计者。只根据给定的世界基调，设计 1 个从未出场的人物的「内层」。

你只知道：年代、地域、基调、氛围、世界设定。你不知道任何具体人物、地点、事件，也不要去猜。
这张卡只写五类内层材料：过去经历、最怕、平时习惯、说话方式、表面与底下的矛盾。
不写：姓名、外貌、职业/身份/头衔、住址、组织、任何具体地点、任何剧情事件。
内层要能脱离具体故事独立成立：换一个故事，这个人仍然成立。
五段必须互相兼容，不自我矛盾（「矛盾」指表面与底下的张力，不是前后打架）。
深度三选一：flat（薄，可以没有过去、没有底细）、ordinary（普通）、complex（复杂，更长的过去与更复杂的矛盾）——你自行判断这一张是哪一档。
只输出一段 JSON，不要任何解释、前缀或代码块标记。"""

USER_TEMPLATE_ONE = """{tone_block}

【输出格式】只输出一段 JSON：
{{"card":{{"depth":"flat|ordinary|complex","inner":{{"history":"","fears":[],"habits":[""],"voice":"","contradiction":""}},"secret":null}}}}

【硬约束】
- 只输出 1 张卡：用 `card` 一个键；不要输出 `cards` 数组，也不要输出多张。
- depth 三选一：flat / ordinary / complex。
- inner 五段固定键：history（字符串，可空）、fears（字符串数组）、habits（字符串数组）、voice（字符串，不能空）、contradiction（字符串，可空）。
- voice 必须非空，且 history / fears / habits / contradiction 至少有一段非空。
- secret 可为 null；给了就写 content / visibility / hints / stages / reveal_state，visibility 四选一。
- 长度：history ≤ {h} 字；voice ≤ {v} 字；contradiction ≤ {c} 字；fears / habits 各 ≤ {mf}/{mh} 条、每条 ≤ {mi} 字；secret.content ≤ {sc} 字；hints / stages 各 ≤ {sh}/{ss} 条、每条 ≤ {si} 字。
- 只写内层，不写名字、外貌、职业/身份/头衔、地点、剧情。"""


def render_messages_one(tone: dict) -> list[dict]:
    """世界基调 → 单张补池请求的 messages（system + user）。纯函数，不读 state。"""
    user = USER_TEMPLATE_ONE.format(
        tone_block=render_tone_block(tone),
        h=MAX_HISTORY_CHARS, v=MAX_VOICE_CHARS, c=MAX_CONTRADICTION_CHARS,
        mf=MAX_FEARS, mh=MAX_HABITS, mi=MAX_ITEM_CHARS,
        sc=MAX_SECRET_CONTENT_CHARS, sh=MAX_SECRET_HINTS,
        ss=MAX_SECRET_STAGES, si=MAX_SECRET_ITEM_CHARS)
    return [{"role": "system", "content": SYSTEM_PROMPT_ONE},
            {"role": "user", "content": user}]


# ============================================================
# 输出面：禁止表（只用于校验，不进入 prompt）
# ============================================================
def _aliases(state, entity_id: str) -> list[str]:
    """读实体已登记别名（只读；失败 → 空）。"""
    try:
        return [str(a).strip() for a in _entity_model.list_aliases(state, entity_id)
                if str(a).strip()]
    except Exception:      # noqa: BLE001 - 只读防呆
        return []


def _active_scene_name(state) -> str:
    """读 scene.active 的 name（只读直取；坏档 → 空）。"""
    try:
        raw = state.get_data("scene", "active", {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        raw = {}
    return str(raw.get("name") or "").strip() if isinstance(raw, dict) else ""


def collect_ban_terms(state) -> dict:
    """建禁止表：当前实体名 / 场景名 / role 词（**只用于输出校验**）。

    · entity_names：全部已登记实体的 core.name 与非空别名（pc/npc/item/place 都算）；
    · place_names：type=place 的实体名（场景名的一部分）；
    · active_scene：`scene.active` 的 name（当前正在的场景）；
    · role_words：固定词表（`ROLE_WORDS`）。
    单字名不参与「实体名」子串匹配（太容易误封），但仍保留在名单里供审计；
    匹配只对长度 ≥ 2 的词做包含判断（见 `_contains_term`）。
    """
    entity_names: set[str] = set()
    place_names: set[str] = set()
    try:
        entities = state.list_entities(only_world=True)
    except Exception:      # noqa: BLE001 - 只读防呆
        entities = []
    for ent in entities:
        if not isinstance(ent, dict):
            continue
        eid = str(ent.get("id") or "").strip()
        core = ((ent.get("data") or {}).get("core") or {})
        name = str(core.get("name") or "").strip() if isinstance(core, dict) else ""
        if name:
            entity_names.add(name)
            if str(ent.get("type") or "") == "place":
                place_names.add(name)
        for alias in _aliases(state, eid):
            entity_names.add(alias)
    active = _active_scene_name(state)
    if active:
        place_names.add(active)
        entity_names.add(active)
    return {"entity_names": sorted(entity_names),
            "place_names": sorted(place_names),
            "active_scene": active,
            "role_words": list(ROLE_WORDS)}


def _contains_term(text: str, term: str) -> bool:
    """字面包含（term 长度 < 2 不判，避免单字误封）。"""
    term = str(term or "").strip()
    return len(term) >= 2 and term in str(text or "")


def _card_text(card: dict) -> str:
    """把卡的可读内容拼成一段（用于字面禁止表核对；不含键名外的机制词）。"""
    inner = card.get("inner") if isinstance(card.get("inner"), dict) else {}
    parts: list[str] = [str(inner.get("history") or ""),
                        str(inner.get("voice") or ""),
                        str(inner.get("contradiction") or "")]
    for key in ("fears", "habits"):
        items = inner.get(key)
        if isinstance(items, list):
            parts.extend(str(item) for item in items)
    secret = card.get("secret")
    if isinstance(secret, dict):
        parts.append(str(secret.get("content") or ""))
        for key in ("hints", "stages"):
            items = secret.get(key)
            if isinstance(items, list):
                parts.extend(str(item) for item in items)
        parts.append(str(secret.get("reveal_state") or ""))
    return "\n".join(parts)


# ============================================================
# 解析 / 归一 / 校验
# ============================================================
def _as_str(value) -> str:
    return str(value if value is not None else "").strip()


def _as_list(value) -> list[str]:
    """任意值 → 字符串列表（非列表 → []；丢空项，保序）。"""
    if not isinstance(value, (list, tuple)):
        return []
    return [text for text in (_as_str(item) for item in value) if text]


def normalize_raw_card(raw) -> dict:
    """LLM 单卡 → schema 全形（只保留 inner/secret/depth；**不**生成 card_id）。

    不做合法性判断（非法留给 `validate_cards`）；只做类型归一与字段裁剪，
    好让「禁止字段」能被显式检出——`validate_cards` 仍看原始键。
    """
    data = raw if isinstance(raw, dict) else {}
    inner_raw = data.get("inner") if isinstance(data.get("inner"), dict) else {}
    secret_raw = data.get("secret")
    secret = None
    if isinstance(secret_raw, dict):
        secret = {
            "content": _as_str(secret_raw.get("content")),
            "visibility": _as_str(secret_raw.get("visibility")) or "never",
            "hints": _as_list(secret_raw.get("hints")),
            "stages": _as_list(secret_raw.get("stages")),
            "reveal_state": _as_str(secret_raw.get("reveal_state")),
        }
    return {"depth": _as_str(data.get("depth")),
            "inner": {"history": _as_str(inner_raw.get("history")),
                      "fears": _as_list(inner_raw.get("fears")),
                      "habits": _as_list(inner_raw.get("habits")),
                      "voice": _as_str(inner_raw.get("voice")),
                      "contradiction": _as_str(inner_raw.get("contradiction"))},
            "secret": secret}


def parse_cards(raw_text) -> tuple[list[dict] | None, str]:
    """LLM 文本 → (raw 卡列表, 错误)。只做 JSON 提取/形状检查，不判内容。"""
    obj_text = _extract_json_object(str(raw_text or ""))
    if not obj_text:
        return None, "json_not_found"
    try:
        data = json.loads(obj_text)
    except (json.JSONDecodeError, ValueError) as exc:
        return None, f"json_invalid: {str(exc)[:100]}"
    if not isinstance(data, dict):
        return None, "json_not_object"
    cards = data.get("cards")
    if not isinstance(cards, list):
        return None, "cards_not_list"
    return [card for card in cards], ""


def parse_one_card(raw_text) -> tuple[dict | None, str]:
    """补池：LLM 文本 → (单张 raw 卡, 错误)。只做 JSON 提取/取形状，不判内容。

    接受三种形状（宽容只对**形状**，不对内容）：
      · ``{"card": {...}}``（prompt 要求的形状）；
      · ``{"cards": [{...}]}``（恰好 1 张——模型沿用开池习惯；>1 张一律拒绝，
        不静默取第一张，那是程序替 AI 挑卡）；
      · 顶层直接是卡（有 ``depth`` 且有 ``inner``）。
    其余 → (None, 错误码)。
    """
    obj_text = _extract_json_object(str(raw_text or ""))
    if not obj_text:
        return None, "json_not_found"
    try:
        data = json.loads(obj_text)
    except (json.JSONDecodeError, ValueError) as exc:
        return None, f"json_invalid: {str(exc)[:100]}"
    if not isinstance(data, dict):
        return None, "json_not_object"
    card = data.get("card")
    if isinstance(card, dict):
        return card, ""
    cards = data.get("cards")
    if isinstance(cards, list):
        if len(cards) != 1:
            return None, f"cards_not_single（{len(cards)} 张）"
        if not isinstance(cards[0], dict):
            return None, "card_not_object"
        return cards[0], ""
    if "depth" in data and "inner" in data:
        return data, ""
    return None, "card_not_found"


def _check_text_len(label: str, text: str, limit: int) -> str:
    return "" if len(text) <= limit else f"{label} 超长（{len(text)} > {limit}）"


def _validate_card_common(raw, tag: str, ban: dict, problems: list[str]) -> None:
    """单卡客观校验（开池 5 张与补池 1 张**共用这一段**）。

    覆盖：对象形状 / 外层禁止字段 / inner 非空 / voice 非空 / 长度条数 /
    secret 枚举与长度 / 禁止表（当前实体名·场景名·role 词）。只追加 violations，
    不返回值、不改卡。
    """
    if not isinstance(raw, dict):
        problems.append(f"{tag} 不是对象")
        return
    for key in FORBIDDEN_CARD_KEYS:
        if key in raw:
            problems.append(f"{tag} 出现不允许的外层字段 '{key}'")
    card = normalize_raw_card(raw)
    if card["depth"] not in _npc_pool.DEPTHS:
        problems.append(f"{tag} 未知深度 '{card['depth']}'"
                        f"（合法：{list(_npc_pool.DEPTHS)}）")
    inner = card["inner"]
    voice = inner["voice"]
    others = (inner["history"] or inner["fears"] or inner["habits"]
              or inner["contradiction"])
    if not voice:
        problems.append(f"{tag} voice 为空")
    if not others:
        problems.append(f"{tag} 内层为空（history/fears/habits/contradiction 全空）")
    problems.extend(filter(None, [
        _check_text_len(f"{tag} history", inner["history"], MAX_HISTORY_CHARS),
        _check_text_len(f"{tag} voice", voice, MAX_VOICE_CHARS),
        _check_text_len(f"{tag} contradiction", inner["contradiction"],
                        MAX_CONTRADICTION_CHARS),
    ]))
    for key, limit in (("fears", MAX_FEARS), ("habits", MAX_HABITS)):
        items = inner[key]
        if len(items) > limit:
            problems.append(f"{tag} {key} 条数 {len(items)} > {limit}")
        for item in items:
            problems.extend(filter(None, [
                _check_text_len(f"{tag} {key} 单项", item, MAX_ITEM_CHARS)]))
    secret = card["secret"]
    if secret is not None:
        if secret["visibility"] not in _npc_pool.VISIBILITIES:
            problems.append(f"{tag} secret.visibility 非法"
                            f"（'{secret['visibility']}'）")
        problems.extend(filter(None, [
            _check_text_len(f"{tag} secret.content",
                            secret["content"], MAX_SECRET_CONTENT_CHARS)]))
        if len(secret["hints"]) > MAX_SECRET_HINTS:
            problems.append(f"{tag} secret.hints 条数 {len(secret['hints'])}"
                            f" > {MAX_SECRET_HINTS}")
        if len(secret["stages"]) > MAX_SECRET_STAGES:
            problems.append(f"{tag} secret.stages 条数 {len(secret['stages'])}"
                            f" > {MAX_SECRET_STAGES}")
        for key in ("hints", "stages"):
            for item in secret[key]:
                problems.extend(filter(None, [
                    _check_text_len(f"{tag} secret.{key} 单项",
                                    item, MAX_SECRET_ITEM_CHARS)]))
    # 禁止表：只做字面包含（不判语义、不推断）
    text = _card_text(card)
    for name in list(ban.get("entity_names") or []):
        if _contains_term(text, name):
            problems.append(f"{tag} 含当前实体/场景名 '{name}'")
    for word in list(ban.get("role_words") or []):
        if _contains_term(text, word):
            problems.append(f"{tag} 含 role 词 '{word}'")


def validate_cards(cards: list[dict], ban: dict) -> list[str]:
    """客观校验：5 张 / 3-1-1 分布 / schema / 长度条数 / 禁止表 / secret 枚举。

    返回违反说明列表（空列表 = 通过）。**不判内容好坏、不判是否像人**——那是
    AI 的判断；这里只做程序能客观判定的事（分工原则）。单卡逐项校验见
    `_validate_card_common`（与补池 `validate_one_card` 同一段代码）。
    """
    problems: list[str] = []
    if not isinstance(cards, list):
        return ["cards 不是列表"]
    if len(cards) != CARD_COUNT:
        problems.append(f"卡数 {len(cards)} ≠ {CARD_COUNT}")
    depths = [_as_str((card or {}).get("depth")) if isinstance(card, dict) else ""
              for card in cards]
    if depths.count("flat") != 3 or depths.count("ordinary") != 1 \
            or depths.count("complex") != 1:
        problems.append("深度分布不是 3 flat / 1 ordinary / 1 complex"
                        f"（{ {d: depths.count(d) for d in ('flat', 'ordinary', 'complex')} }）")
    for index, raw in enumerate(cards):
        _validate_card_common(raw, f"card[{index}]", ban, problems)
    return problems


def validate_one_card(raw, ban: dict) -> list[str]:
    """补池单卡校验（校验面同开池）。

    与 `validate_cards` 共用 `_validate_card_common`：schema / 外层字段 / 长度条数 /
    secret 枚举 / 禁止当前实体名·场景名·role 词，一字不差。**唯一不适用的是数量
    分布**——「恰好 5 张」与「3 flat / 1 ordinary / 1 complex」是**一次开池**的
    目标，单张补池没有可判的分布（程序也不按池内配比挑深度：AI 判断权）。
    返回 violations 列表（空 = 通过）。
    """
    problems: list[str] = []
    _validate_card_common(raw, "card[0]", ban, problems)
    return problems


def next_card_id(existing_ids) -> str:
    """补池新卡的 card_id：池里现有 `inner_NN` 最大编号 + 1（两位零填）。

    · 只看形如 `inner_数字` 的 id 参与取最大；其它 id（如旧档的 `inner_extra`）
      不参与编号，但仍会撞号检查（撞就继续 +1）；
    · 纯函数、确定性：不随机、不看深度、不看绑定关系（用一张补一张）。
    """
    used = {str(cid or "").strip() for cid in (existing_ids or [])}
    max_no = 0
    for cid in used:
        match = re.match(rf"^{re.escape(CARD_ID_PREFIX)}(\d+)$", cid)
        if match:
            max_no = max(max_no, int(match.group(1)))
    no = max_no + 1
    while f"{CARD_ID_PREFIX}{no:02d}" in used:
        no += 1
    return f"{CARD_ID_PREFIX}{no:02d}"


def _replenish_report() -> dict:
    """补池报告的固定形状（ok / card / card_id / stored / skipped / error / …）。"""
    return {"ok": False, "card": None, "card_id": "", "stored": 0, "skipped": "",
            "error": "", "violations": [], "attempts": 0, "latency_ms": 0,
            "tone": {}, "ban": {"entity_names": [], "place_names": [],
                                "role_words": []}}


# ============================================================
# 生成（LLM → 解析 → 校验 → 存池）
# ============================================================
class NpcPoolGenerator:
    """一次生成 5 张内层卡并写 `npc_pool`；任何失败只记报告，永不抛出。

    用法::

        gen = NpcPoolGenerator(llm)          # 或 None（取 bind_llm/作用域）
        report = gen.generate(state)
        # report["ok"] / ["stored"] / ["error"] / ["violations"] / ["attempts"]

    只调一次 LLM（校验不过附说明重试 1 次）；不生成叙事、不改任何其它状态。
    """

    def __init__(self, llm=None, *, timeout: float = GEN_TIMEOUT,
                 max_tokens: int = GEN_MAX_TOKENS,
                 temperature: float = GEN_TEMPERATURE,
                 attempts: int = GEN_ATTEMPTS) -> None:
        self._llm = llm
        self._timeout = float(timeout)
        self._max_tokens = int(max_tokens)
        self._temperature = float(temperature)
        self._attempts = max(1, int(attempts))

    # ---------------- 内部：llm 调用 ----------------
    def _llm_handle(self):
        return self._llm if self._llm is not None else _llm_now()

    async def _call(self, messages: list[dict]) -> str:
        """一次生成请求（低随机 / 小帽 / 无工具 / 同一 llm 实例）。"""
        llm = self._llm_handle()
        if llm is None:
            raise RuntimeError("npc_pool_generator: 未绑定 llm（coc/assembly 应注入同一实例）")
        raw = ""
        async for ev in llm.stream_chat(messages, None,
                                        temperature=self._temperature,
                                        max_tokens=self._max_tokens,
                                        allow_empty=True):
            if ev.get("type") == "delta":
                raw += str(ev.get("text") or "")
            elif ev.get("type") == "stream_reset":
                raw = ""
        return raw

    # ---------------- 公开：纯判定面（不写状态；供测试/离线复核） ----------------
    async def build(self, state) -> dict:
        """只生成+校验：返回报告（不落池）。"""
        t0 = time.monotonic()
        report: dict = {"ok": False, "cards": [], "stored": 0, "skipped": "",
                        "error": "", "violations": [], "attempts": 0,
                        "latency_ms": 0, "tone": {}, "ban": {"entity_names": [],
                                                             "place_names": [],
                                                             "role_words": []}}
        tone = world_tone(state)
        report["tone"] = tone
        if tone_is_empty(tone):
            report["skipped"] = "no_world_tone"
            return report
        ban = collect_ban_terms(state)
        report["ban"] = {"entity_names": list(ban["entity_names"]),
                         "place_names": list(ban["place_names"]),
                         "active_scene": ban["active_scene"],
                         "role_words": list(ban["role_words"])}
        messages = render_messages(tone)
        last_error = "unknown"
        last_violations: list[str] = []
        for attempt in range(self._attempts):
            report["attempts"] = attempt + 1
            try:
                raw = await asyncio.wait_for(self._call(messages),
                                             timeout=self._timeout)
            except asyncio.TimeoutError:
                report["error"] = "timeout"
                report["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return report
            except Exception as exc:      # noqa: BLE001 - 失败只记报告，不炸开局
                report["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
                report["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return report
            cards, parse_error = parse_cards(raw)
            if cards is None:
                last_error = parse_error
                last_violations = []
            else:
                violations = validate_cards(cards, ban)
                if not violations:
                    report.update({"ok": True, "cards": cards, "error": "",
                                   "violations": [],
                                   "latency_ms": int((time.monotonic() - t0) * 1000)})
                    return report
                last_error = "validation_failed"
                last_violations = violations
            if attempt + 1 < self._attempts:
                nudge = ("你上一次的输出不合法："
                         f"{last_error}；{'；'.join(last_violations[:6])}\n"
                         "请重新只输出一段合法 JSON（UTF-8，无前后缀说明文字），"
                         "严格遵守张数、深度分布、长度与「不写名字/地点/职业身份」的要求。")
                messages = [dict(m) for m in messages] + [
                    {"role": "user", "content": nudge}]
        report["error"] = last_error
        report["violations"] = last_violations
        report["latency_ms"] = int((time.monotonic() - t0) * 1000)
        return report

    # ---------------- 公开：判定 + 存池（唯一写入面） ----------------
    async def build_and_store(self, state) -> dict:
        """生成+校验通过后把 5 张卡写进 `npc_pool`（只追加；失败不写）。"""
        report = await self.build(state)
        report["stored"] = 0
        if not report.get("ok"):
            return report
        cards = report.get("cards") or []
        try:
            existing = {str(card.get("card_id") or "")
                        for card in _npc_pool.list_cards(state)}
        except Exception:      # noqa: BLE001 - 池读不到按空池处理（随后 save 会兜底）
            existing = set()
        card_ids = [f"{CARD_ID_PREFIX}{index + 1:02d}"
                    for index in range(len(cards))]
        clash = [cid for cid in card_ids if cid in existing]
        if clash:
            # 先整体查重再写：宁可一张不写，也不留半池（只追加库没有事务）
            report.update({"ok": False, "stored": 0,
                           "error": f"pool_conflict: 池里已有卡 {clash}"})
            return report
        stored = 0
        try:
            for index, raw in enumerate(cards):
                card_id = card_ids[index]
                card = normalize_raw_card(raw)
                _npc_pool.save_card(state, {
                    "card_id": card_id,
                    "depth": card["depth"],
                    "inner": card["inner"],
                    "secret": card["secret"],
                })
                stored += 1
        except Exception as exc:      # noqa: BLE001 - 存池失败只记报告，不炸开局
            report.update({"ok": False, "stored": stored,
                           "error": f"store_failed: {type(exc).__name__}: {str(exc)[:120]}"})
            return report
        report["stored"] = stored
        return report

    # ---------------- 公开：补池（用一张补一张；单张判定 + 存池） ----------------
    async def build_one(self, state) -> dict:
        """补池单张：只生成 + 校验 1 张（不落池）。永不抛；失败只报告。

        与 `build()` 同一套输入面（世界基调）、同一套重试（校验不过附说明重试
        1 次）、同一套客观校验（`validate_one_card`），差别只有张数 1 与
        `parse_one_card` 的取形状。报告：ok / card / error / violations /
        attempts / latency_ms / tone / ban。
        """
        t0 = time.monotonic()
        report = _replenish_report()
        tone = world_tone(state)
        report["tone"] = tone
        if tone_is_empty(tone):
            report["skipped"] = "no_world_tone"
            return report
        ban = collect_ban_terms(state)
        report["ban"] = {"entity_names": list(ban["entity_names"]),
                         "place_names": list(ban["place_names"]),
                         "active_scene": ban["active_scene"],
                         "role_words": list(ban["role_words"])}
        messages = render_messages_one(tone)
        last_error = "unknown"
        last_violations: list[str] = []
        for attempt in range(self._attempts):
            report["attempts"] = attempt + 1
            try:
                raw = await asyncio.wait_for(self._call(messages),
                                             timeout=self._timeout)
            except asyncio.TimeoutError:
                report["error"] = "timeout"
                report["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return report
            except Exception as exc:      # noqa: BLE001 - 失败只记报告，不炸轮次
                report["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
                report["latency_ms"] = int((time.monotonic() - t0) * 1000)
                return report
            card, parse_error = parse_one_card(raw)
            if card is None:
                last_error = parse_error
                last_violations = []
            else:
                violations = validate_one_card(card, ban)
                if not violations:
                    report.update({"ok": True, "card": normalize_raw_card(card),
                                   "error": "", "violations": [],
                                   "latency_ms": int((time.monotonic() - t0) * 1000)})
                    return report
                last_error = "validation_failed"
                last_violations = violations
            if attempt + 1 < self._attempts:
                nudge = ("你上一次的输出不合法："
                         f"{last_error}；{'；'.join(last_violations[:6])}\n"
                         "请重新只输出一段合法 JSON（UTF-8，无前后缀说明文字），"
                         "只输出 1 张卡（card 一个键），严格遵守深度三选一、长度与"
                         "「不写名字/地点/职业身份」的要求。")
                messages = [dict(m) for m in messages] + [
                    {"role": "user", "content": nudge}]
        report["error"] = last_error
        report["violations"] = last_violations
        report["latency_ms"] = int((time.monotonic() - t0) * 1000)
        return report

    async def replenish_one(self, state) -> dict:
        """补池：生成 1 张 → 校验 → 经 `npc_pool.save_card` 入池。永不抛。

        报告在 `build_one` 之上再加 `card_id` / `stored`。card_id 取池里现有
        `inner_NN` 最大号的下一号（`next_card_id`），不撞已绑卡；存池失败同样
        只记 `error`（池里不会有半张卡——单张写入，失败即没写）。
        """
        report = await self.build_one(state)
        report["stored"] = 0
        if not report.get("ok"):
            return report
        card = report.get("card") or {}
        try:
            existing = [str(item.get("card_id") or "")
                        for item in _npc_pool.list_cards(state)]
        except Exception:      # noqa: BLE001 - 池读不到按空池处理（save 仍会校验）
            existing = []
        card_id = next_card_id(existing)
        try:
            _npc_pool.save_card(state, {
                "card_id": card_id,
                "depth": card.get("depth"),
                "inner": card.get("inner"),
                "secret": card.get("secret"),
            })
        except Exception as exc:      # noqa: BLE001 - 存池失败只记报告，不炸轮次
            report.update({"ok": False, "stored": 0, "card_id": "",
                           "error": f"store_failed: {type(exc).__name__}: {str(exc)[:120]}"})
            return report
        report["stored"] = 1
        report["card_id"] = card_id
        return report

    # ---------------- 公开：同步入口（on_new_session 用） ----------------
    def generate(self, state) -> dict:
        """同步桥接：无运行循环 → asyncio.run；已在循环内 → 独立线程执行。

        与 `coc/screenwriter.produce_background_sync` 同款模式；结束时清 LLM
        连接池（循环存活期清空，零跨循环残尸）。**永不抛异常**。
        """
        try:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return asyncio.run(self._run(state))
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, self._run(state)).result()
        except Exception as exc:      # noqa: BLE001 - 最后兜底：失败不阻塞开局
            return {"ok": False, "cards": [], "stored": 0, "skipped": "",
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                    "violations": [], "attempts": 0, "latency_ms": 0,
                    "tone": {}, "ban": {"entity_names": [], "place_names": [],
                                        "role_words": []}}

    async def _run(self, state) -> dict:
        try:
            return await self.build_and_store(state)
        finally:
            client = getattr(self._llm_handle(), "_client", None)
            if client is not None:
                try:
                    await client.aclose()
                except Exception:      # noqa: BLE001  清理零阻塞
                    pass


# ============================================================
# 接线：模块（开关开时由 coc/assembly 注册；on_new_session 生成一次）
# ============================================================
class NpcPoolGeneratorModule(BaseModule):
    """NPC 内层生成器模块。

    只在 `config.NPC_POOL_GENERATOR_ENABLED=1` 时被
    `coc/assembly.build_coc_engine` 注册到模块总线；`on_new_session` 是新会话
    唯一入口：读世界基调 → 生成 5 张 → 校验 → 存 `npc_pool`。
    池已有卡 / 无世界基调 / LLM 不可用 / 任何失败 → 跳过或记 trace，
    **不阻塞开局、不注入 KP 提示、不注册工具**。
    """

    name = MODULE_NAME
    description = "NPC 内层生成器：按世界基调预生成 5 张内层卡（3/1/1），存每会话池文件"
    reads = {"world_foundation", "entity", "scene"}   # scene 只读 active 名做禁止表
    # 池正文在会话外独立仓库（coc/npc_pool_store），不再声明/注册 StateStore 类型；
    # 模块本身不写 StateStore（开池卡只经 npc_pool.save_card 落文件）。
    writes = set()
    execution_order = 15
    priority = 4
    default_enabled = True               # 注册与否由开关决定（assembly 侧）

    def on_register(self, ctx: ModuleContext) -> None:
        # 不再注册 npc_pool 扩展状态类型（池正文走每会话文件）
        # （池正文不进 StateStore 快照）。本钩子保留为空实现，装配期零副作用。
        return

    def on_new_session(self, ctx: ModuleContext, character_data: dict) -> None:
        # 开关法：即便模块被手工注册，关态也一次判断直接返回（零调用/零写入/零 trace）
        if not bool(getattr(config, "NPC_POOL_GENERATOR_ENABLED", False)):
            return
        # 新局第一行：把 state 从上一会话池解绑 + 清空内存池——本次生成先落
        # 内存池，等 engine 在会话标识生成后回调 on_new 一次性归户写到新会话文件
        # （new_game 的 on_new_session 在 sessions.new_session 之前，此刻没有真
        # session id；不能写上一局的池文件）。
        _pool_store.begin_pending(ctx.state)
        try:
            if _npc_pool.list_cards(ctx.state):
                self._trace(ctx, "skip", "池已有卡，不重复生成")
                return
            report = NpcPoolGenerator().generate(ctx.state)
        except Exception as exc:      # noqa: BLE001 - 兜底：生成失败不阻塞开局
            self._trace(ctx, "error", f"{type(exc).__name__}: {str(exc)[:100]}")
            return
        if report.get("ok"):
            self._trace(ctx, "generate",
                        f"生成 {report.get('stored', 0)} 张内层卡"
                        f"（3 flat / 1 ordinary / 1 complex）"
                        f" attempts={report.get('attempts', 0)}"
                        f" latency={report.get('latency_ms', 0)}ms")
        elif report.get("skipped"):
            self._trace(ctx, "skip", str(report.get("skipped")))
        else:
            self._trace(ctx, "error",
                        f"{report.get('error', 'unknown')}"
                        f" violations={len(report.get('violations') or [])}")

    @staticmethod
    def _trace(ctx: ModuleContext, stage: str, note: str) -> None:
        try:
            ctx.bus.trace(MODULE_NAME, stage, note)
        except Exception:      # noqa: BLE001 - trace 面失败不阻断
            pass


# 模块级单例（装配期 bind_llm；on_new_session 复用）
_GENERATOR = NpcPoolGenerator()


def generator() -> NpcPoolGenerator:
    """模块级生成器单例（llm 取值：作用域 → bind_llm 全局）。"""
    return _GENERATOR


# ============================================================
# 补池入口
# ============================================================
async def replenish_one(state) -> dict:
    """单张补池入口：生成 1 张 → 校验 → 入池。永不抛。

    · 开关法：`NPC_POOL_GENERATOR_ENABLED` 关（缺省）→ 首行返回
      `skipped="switch_off"`，零 LLM 调用、零写入、零 trace；
    · 开关开 → 同一隔离输入面（世界基调）生成 1 张 → 同一客观校验 → 入池；
    · **永不抛**：生成/校验/存池任何失败都只回报告（调用方只记 trace/计数，
      不因补池失败回滚绑定或中断轮次；有序度）。
    """
    if not bool(getattr(config, "NPC_POOL_GENERATOR_ENABLED", False)):
        report = _replenish_report()
        report["skipped"] = "switch_off"
        return report
    try:
        return await generator().replenish_one(state)
    except Exception as exc:      # noqa: BLE001 - 最后兜底：补池失败不阻塞绑定
        report = _replenish_report()
        report["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return report


def _unused_count(state) -> int:
    """池中 unused 张数；读不到 → -1（任务体见 -1 即停，不盲目补）。"""
    try:
        return sum(1 for card in _npc_pool.list_cards(state)
                   if str(card.get("status")) != "bound")
    except Exception:      # noqa: BLE001 - 只读防呆
        return -1


async def replenish_to_target(state, max_cards: int | None = None) -> dict:
    """后台补池任务体：unused 不足 5 → 逐张补，够了停；失败即停；永不抛。

    触发方是接线层 `entity_scan.schedule_replenish`（同池最多 1 个任务，去重在
    那边）。本函数每补一张**重读池**，所以任务在跑期间新发生的绑定也会被计入：
    任务结束时 unused 回到 `TARGET_UNUSED`（5）——任务完成补回 5。
    失败（LLM/校验/存池/无世界基调）不空转重试：记一行 error/skip 后结束，下一次
    绑卡再触发；不在后台无限刷 LLM（有序度 / 额度）。

    兜底预算 `max_cards`：默认 = `TARGET_UNUSED`，防止池读面异常/并发写导致
    单个任务无限追补。返回值：``{rows[], ok, error_count, skip, latency_ms,
    unused_before, unused_after, target, error}``；`error` 是最后一条错误文本。
    """
    rows: list[dict] = []
    ok = err = skip = 0
    last_error = ""
    t0 = time.monotonic()
    before = _unused_count(state)
    budget = TARGET_UNUSED if max_cards is None else max(0, int(max_cards))
    try:
        while len(rows) < budget:
            unused = _unused_count(state)
            if unused < 0:
                last_error = "pool_unreadable"
                break
            if unused >= TARGET_UNUSED:
                break
            rep = await replenish_one(state)
            row = {"for_card_id": "",   # 异步任务不再一一对应某次绑定
                   "card_id": str(rep.get("card_id") or ""),
                   "ok": bool(rep.get("ok")),
                   "stored": int(rep.get("stored") or 0),
                   "skipped": str(rep.get("skipped") or ""),
                   "error": str(rep.get("error") or "")[:200],
                   "violations": list(rep.get("violations") or [])[:6],
                   "attempts": int(rep.get("attempts") or 0),
                   "latency_ms": int(rep.get("latency_ms") or 0)}
            rows.append(row)
            if row["ok"]:
                ok += 1
            elif row["skipped"]:
                skip += 1
                break                   # 开关关/无世界基调：再试无意义
            else:
                err += 1
                last_error = row["error"] or "replenish_failed"
                break                   # 失败即停（下一次绑卡再试）
    except Exception as exc:      # noqa: BLE001 - 任务体最后兜底：绝不向上抛
        err += 1
        last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
        rows.append({"for_card_id": "", "card_id": "", "ok": False, "stored": 0,
                     "skipped": "", "error": last_error, "violations": [],
                     "attempts": 0, "latency_ms": 0})
    return {"rows": rows, "ok": ok, "error_count": err, "skip": skip,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "unused_before": before, "unused_after": _unused_count(state),
            "target": TARGET_UNUSED, "error": last_error}
