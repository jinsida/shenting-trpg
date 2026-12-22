"""
编剧 AI（主线大纲线 + 背景卡线）
========================================================================
定位（铁律逐字）：编剧 AI 与 KP 隔离（类比 AI 对话新窗口）——编剧不知道
KP 的运行期上下文（当前场景/玩家输入/检定历史），只基于候选池采样产出抽象
剧情 schema（九字段），供 KP 作剧情前瞻。
两边只经 schema 一纸交接，互相不可见对方提示词。

程序服务族第四支（reviewer / fact_checker / retcon 同款纪律）：
- Engine 组装根持有（game_loop.Engine.__init__：self.screenwriter = Screenwriter(self.llm)）；
- LLM 调用走 self.llm.stream_chat(...) 聚合全文——HTTP 出口唯一，重试/超时/
  LLMError 封装/mock 同构全部继承 llm_client 既有实现，零旁路；
- mock_enabled() 分支本地固定 schema（测试零 LLM 调用）；测试词仅 mock 分支
  消费，生产 prompt 零测试词（reviewer/fact_checker 纪律同款）；
- 失败永不抛出：解析失败/LLM 异常/校验不过 → 一律返回 None 降级
  （无大纲照常开局——降级优先，不阻塞）；
- 温度：不传 → llm_client 全局 LLM_TEMPERATURE（1.1 生成档）——编剧是创意
  生成任务非判别任务（与核查器 0.0 判别档相反而同理）；主模型；max_tokens
  用全局帽（schema 内 maxLength 字段帽 + jsonschema 机校双保险）。

非法 schema 重试口径（复用重试计数模式，不新开循环）：
  校验失败 → 重试 1 次（user 消息附违反说明）→ 两次失败 → 降级返回 None。

背景卡线：produce_background 独立入口（BACKGROUND_SCHEMA 独立 schema，大纲线
SCRIPT_SCHEMA 不动）——读全部原始源（【模组档案】×【玩家偏好】分节 + 其他源
参考），判玩家vs模组矛盾、以玩家为准整合，输出 5 字段背景卡（时代/地域/初始
地点/基调/世界设定）。与大纲线的两点分叉：①温度显式传 0.2 判别档（大纲用全局生成档）；
②重试耗尽不降级 → 抛 BackgroundIntegrationError（开局失败；不保留旧注入，
代码不设计回退形态）。同步门面 produce_background_sync 供 new_game 直调
（mock 直取零循环；真机临时循环 + finally aclose，清连接池，零跨循环残尸）。

六源素材（固定清单，不替换）：
  gravity_source / core_goal / module_config / world_prefs / time_start /
  玩家角色卡（pc core：name/age/gender/bg）——全部 StateStore 公开接口只读
  （通信墙同款先例：gravity_reader/world_foundation_slice.query）。
运行期素材（线索板/印记/NPC后台/实体清单）不纳入采样——开局时点天然为空。

60/40 配比：目标比例非硬门槛——程序候选帽 60%×n，候选不足
  时 AI 创意槽位补足（槽位 = n − 程序候选数，恒 ≥ 40%×n）；分节呈现落
  render_compiler_prompt（"程序候选"+"自由创作区"两节）。

随机流独立（硬约束）：sample_candidates 自建 random.Random 实例，
  禁止消费引擎主随机序列（检定/概率模块共用全局 random，采样消耗会扰动
  游戏内概率行为）。

接入边界：不是可插拔模块（不进 MODULE_CLASSES）；模块编译器开关
  MODULE_COMPILER_ENABLED 保持关（预留，零消费）。
本文件不 import game_loop / main（单向依赖：game_loop → 本文件，无环）。
"""
from __future__ import annotations

import asyncio
import json
import random

import jsonschema  # noqa: E402  （既有依赖：module_config_parser 同款）
from engine.errors import BackgroundIntegrationError  # noqa: E402  （重试耗尽 → 开局失败信号，errors 统一错误族）
from engine.llm_client import mock_enabled  # noqa: E402  （fact_checker 同款顶部导入；llm_client 不依赖本文件，无环）

# ======================================================
# schema（jsonschema draft-07）
# ======================================================
SCRIPT_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "编剧AI输出 schema v1",
    "type": "object",
    "required": ["module_name", "type"],
    "additionalProperties": False,
    "properties": {
        "module_name": {"type": "string", "minLength": 1, "maxLength": 40},
        "type": {"enum": ["outline", "time", "goal", "hybrid"]},
        "core_goal": {"type": "string", "minLength": 1, "maxLength": 200},
        "time_span": {
            "type": "object", "minProperties": 1, "additionalProperties": False,
            "properties": {
                "days": {"type": "integer", "minimum": 1},
                "sessions": {"type": "integer", "minimum": 1}
            }
        },
        "mainline": {
            "type": "object", "required": ["steps"], "additionalProperties": False,
            "properties": {
                "steps": {"type": "array", "minItems": 1,
                          "items": {"type": "string", "minLength": 2, "maxLength": 60}}
            }
        },
        "entities":        {"$ref": "#/definitions/named_brief_list"},
        "clues":           {"$ref": "#/definitions/named_brief_list"},
        "pressure_events": {"$ref": "#/definitions/named_brief_list"},
        "notes": {"type": "string", "maxLength": 500}
    },
    "definitions": {
        "named_brief_list": {
            "type": "array", "maxItems": 20,
            "items": {
                "type": "object", "required": ["name"], "additionalProperties": False,
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 20},
                    "brief": {"type": "string", "maxLength": 60}
                }
            }
        }
    },
    "allOf": [
        {"if": {"properties": {"type": {"const": "outline"}}, "required": ["type"]},
         "then": {"required": ["mainline"]}},
        {"if": {"properties": {"type": {"const": "time"}}, "required": ["type"]},
         "then": {"required": ["time_span"]}},
        {"if": {"properties": {"type": {"const": "goal"}}, "required": ["type"]},
         "then": {"required": ["core_goal"]}},
        {"if": {"properties": {"type": {"const": "hybrid"}}, "required": ["type"]},
         "then": {"anyOf": [{"required": ["mainline"]}, {"required": ["core_goal"]}]}}
    ]
}

VALID_TYPES = ("outline", "time", "goal", "hybrid")   # 四值闭集（对齐 gravity_type）

# ======================================================
# 背景卡 schema（独立 schema：大纲线 SCRIPT_SCHEMA 不动；5 字段不含模组名；
# initial_place 必填非空=开场 PC 所在的具体地点（≠地域 region）；tone 主次结构）
# ======================================================
BACKGROUND_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "编剧AI背景卡 schema v1（5字段，initial_place 必填非空；其余键 required 值可空=两源均无时留空）",
    "type": "object",
    "required": ["era", "region", "initial_place", "tone", "world_setting"],
    "additionalProperties": False,
    "properties": {
        "era":   {"type": "string", "maxLength": 60},    # 时代：玩家显式值优先；两源均无=空串
        "region": {"type": "string", "maxLength": 60},   # 地域：编剧从时代+模组背景推断，玩家不填；推断不出=空串
        "initial_place": {"type": "string", "minLength": 1, "maxLength": 60},  # 初始地点：开场 PC 所在的具体地点（不是地域）；必填非空
        "tone": {                                             # 主次结构
            "type": "object", "required": ["primary"],
            "additionalProperties": False,
            "properties": {
                "primary":   {"type": "string", "minLength": 1, "maxLength": 20},  # 主基调=玩家偏好（未填则模组基调）
                "secondary": {"type": "string", "maxLength": 20},                  # 次基调=模组风味补充；可空/缺省
            },
        },
        "world_setting": {"type": "string", "maxLength": 150},  # 世界设定：模组独有域直通；模组无此域=空串
    },
}

# 背景判别档温度（0.0–0.3 区间；低温+结构化。大纲创意档与本值分离 =
# 独立入口的收益之一）
BACKGROUND_TEMPERATURE = 0.2

# ======================================================
# 编剧 system prompt（模块常量）
# 语感纪律：不带 kp_general 语感示例——编剧产结构骨架不产叙事文本，
# 语感隔离是设计特性（互相不可见对方提示词）。
# ======================================================
_SCREENWRITER_SYSTEM = """你是独立出题人（编剧）。你与守秘人（KP）完全隔离：KP 的运行期上下文——当前场景、玩家刚说的话、检定历史——你一概不知，也不得臆测。
你只依据候选材料，产出一段抽象剧情骨架（JSON），供 KP 作剧情前瞻。

分工铁律：
- 只产结构与抽象目标，不产运行期演法——怎么演、何时揭、给不给骰，全部归 KP；
- 主线节点必须描述抽象剧情目标，不得绑定具体地点、物品、人名的呈现细节（具体场景由 KP 在运行期结合玩家行动落地）：
  ✅ 正例：「发现一处遗迹」「小镇居民在集体隐瞒某件事」
  ❌ 反例：「在图书馆发现一本日记」（绑定了地点+道具）
- 你的产出属于 GM 侧数据，玩家不可见。

【输出格式】
你的唯一合法输出是一段 JSON（UTF-8，无任何前后缀说明文字），不合法即整单拒绝。"""

# 背景整合 system prompt（判定指令=同域才判 / 以玩家为准 / 无矛盾直用 /
# 有矛盾玩家定域、模组同域丢弃 / 模组独有域冲突改写或剔除矛盾要素；
# 地域推断与 tone 主次判据在节内）
_BACKGROUND_SYSTEM = """你是独立背景整合人（编剧侧）。你与守秘人（KP）完全隔离：KP 的运行期上下文你一概不知，也不得臆测。
你的唯一任务：比对【模组档案】与【玩家偏好】，整合出一份本局背景卡（JSON）——它将成为 KP 每轮看到的唯一背景版本，一次定稿，不再更改。

整合规则（逐条执行）：
1. 同域才判矛盾：时代×时代、基调×基调才构成覆盖关系；不同域（模组地域 × 玩家时代）不是矛盾，直接合并；
2. 无矛盾＝直接沿用原文，不转写、不润色、不改一个字；
3. 有矛盾＝以【玩家偏好】为最终事实：玩家值定域，模组同域值丢弃；
4. 模组独有域（地域/世界设定）：与玩家值不冲突则保留；与玩家时代冲突时，改写措辞或剔除与玩家时代矛盾的要素（例：玩家时代=现代 → 模组「1920年代经典时代」的表述与年代绑定要素剔除，超自然等无关要素保留）；
5. 地域：玩家不填地域。你从时代与模组背景推断一处合理地域（region 是较大范围的地理区域，不是 PC 所在的具体地点）；推断不出就输出空字符串 ""；
6. 基调主次结构：primary＝玩家偏好基调（玩家未填写则用模组基调）；secondary＝模组基调的风味补充（与主基调一致、或玩家已完全定调时，输出空字符串 ""）；
7. 初始地点（initial_place）：本局开场时 PC 所在的具体地点（如「图书馆二楼」「调查员事务所」），与地域 region 不同——region 是较大范围的地理区域。结合时代、地域、模组背景与调查员背景给出一个具体、合理的初始地点；不得超过 60 字，不得为空字符串（必填非空）。

你的产出属于 GM 侧数据，玩家不可见。只产背景整合结果，不产剧情、不产叙事文本。

【输出格式】
你的唯一合法输出是一段 JSON（UTF-8，无任何前后缀说明文字），不合法即整单拒绝。"""

# 每类型的必填提示行（render 层按 type 渲染）
_TYPE_REQUIRED_LINE = {
    "outline": "outline（大纲-主线）——mainline.steps 必填",
    "time": "time（时间导向）——time_span 必填",
    "goal": "goal（目标导向）——core_goal 必填",
    "hybrid": "hybrid（混合）——mainline 与 core_goal 至少其一必填",
}


# ======================================================
# 两函数（模块级纯函数——不挂 Screenwriter 类下，
# 不依赖 LLM、不依赖 Engine 实例）
# ======================================================
def sample_candidates(state, n: int = 150) -> dict:
    """从引擎状态六源采样剧情候选池（缺源跳过）。

    随机流独立：内部自建 random.Random 实例打乱条目序，绝不消费全局 random
    （硬约束——检定/概率共用主序列，采样消耗会扰动游戏内概率）。
    返回 {"program": [条目…], "creative_slots": int, "target_total": n}：
    - program 条目 = {"kind": 源名, "text": 单行摘录}；
    - 程序候选帽 = 60%×n（超帽独立随机抽取）；槽位 = n − len(program)，
      恒 ≥ 40%×n（60/40 目标比例，非硬门槛——候选不足时槽位补足）。
    """
    rng = random.Random()                      # 独立实例：随机流隔离（硬约束）
    raw: list[dict] = []

    # 源1 gravity_source（构造类型=出题语境）
    gs = state.get_data("world_foundation", "gravity_source", None) or {}
    if gs.get("type"):
        raw.append({"kind": "构造", "text": f"构造类型：{gs['type']}"})
    # 源2 core_goal（剧情构想）
    cg = state.get_data("world_foundation", "core_goal", None) or {}
    if str(cg.get("desc") or "").strip():
        raw.append({"kind": "剧情构想", "text": str(cg["desc"])[:80]})
    # 源3 module_config（世界档案：name/tone/era/region/world_setting）
    mc = state.get_data("world_foundation", "module_config", {}) or {}
    if mc:
        _bits = "，".join(str(mc.get(k) or "") for k in ("name", "tone", "era", "region") if mc.get(k))
        if _bits:
            raw.append({"kind": "模组", "text": _bits})
        if str(mc.get("world_setting") or "").strip():
            raw.append({"kind": "世界设定", "text": str(mc["world_setting"])[:80]})
# 源4 world_prefs（玩家偏好：era/tone/length/extra/plot 五键。只采实际键集；
# 地域不在偏好里（玩家不填地域、背景卡地域由编剧推断）；plot 已在 core_goal
# 不重复采）
    wp = state.get_data("world_foundation", "world_prefs", None) or {}
    if wp:
        _bits = "，".join(f"{k}={wp[k]}" for k in ("era", "tone", "length", "extra") if wp.get(k))
        if _bits:
            raw.append({"kind": "玩家偏好", "text": _bits})
    # 源5 time_start（时间起点）
    ts = state.get_data("world_foundation", "time_start", None) or {}
    if str(ts.get("slot") or "").strip():
        raw.append({"kind": "开局时段", "text": str(ts["slot"])})
    # 源6 玩家角色卡（pc core：name/age/gender/bg——给谁编）
    for ent in state.list_entities():
        if ent.get("type") != "pc":
            continue
        core = ent.get("data", {}).get("core", {}) or {}
        if str(core.get("name") or "").strip():
            raw.append({"kind": "调查员",
                        "text": f"{core.get('name')}，{core.get('age', '?')}岁，"
                                f"{core.get('gender', '?')}。{str(core.get('bg') or '')[:60]}"})

    rng.shuffle(raw)                           # 独立随机流打乱（源间不固序）
    prog_cap = max(0, int(n * 0.6))            # 程序候选帽 60%（目标比例）
    program = raw[:prog_cap]
    return {"program": program, "creative_slots": max(0, int(n) - len(program)),
            "target_total": int(n)}


def render_compiler_prompt(candidates: dict, type: str) -> str:  # noqa: A002  （形参名沿用 type）
    """把候选池渲染为编剧 AI 的 user 段 prompt（type ∈ 四值闭集）。

    分节呈现（60/40 落 render 层）：【程序候选】逐条列 +
    【自由创作区】槽位一句话说明。非法 type raise ValueError（纯函数快速
    失败；produce_outline 入口已先行校验）。"""
    if type not in VALID_TYPES:
        raise ValueError(f"非法出题类型 '{type}'（合法：{list(VALID_TYPES)}）")
    program = list((candidates or {}).get("program") or [])
    slots = int((candidates or {}).get("creative_slots") or 0)

    lines: list[str] = [f"【出题类型】{_TYPE_REQUIRED_LINE[type]}", ""]

    lines.append("【程序候选】（引擎状态采样，仅供取材，不得照抄）")
    if program:
        for item in program:
            lines.append(f"- [{item.get('kind', '?')}] {item.get('text', '')}")
    else:
        lines.append("（暂无程序候选——全部由自由创作区承担）")
    lines.append("")

    lines.append(f"【自由创作区】以下约 {slots} 个槽位由你自由创作："
                 "可与程序候选交叉延伸，也可另起炉灶；只写抽象剧情目标。")
    lines.append("")

    lines.append("【JSON 字段要求】")
    lines.append("- module_name：模组名（≤40 字）")
    lines.append(f'- type："{type}"（与出题类型一致）')
    lines.append("- core_goal：核心目标一句话（≤200 字）")
    lines.append('- time_span：{"days": 正整数} 或 {"sessions": 正整数}（可计算，不收自由文本）')
    lines.append('- mainline：{"steps": ["抽象节点", …]}（每节点 2-60 字，正反例见上方铁律）')
    lines.append('- entities / clues / pressure_events：[{"name": "≤20字", "brief": "≤60字"}]（各≤20项）')
    lines.append("- notes：给 KP 的补充说明（≤500 字）")
    lines.append("只输出这段 JSON 本身，不要任何解释、前缀或代码块标记。")
    return "\n".join(lines)


# ======================================================
# 背景卡渲染——render_background_prompt 保持模块级纯函数（不依赖 LLM、不消费
# 随机流，编剧侧自查工具）；render_background_injection 挂为下方
# Screenwriter 实例方法（唯一消费方 game_loop 走服务实例）。
# ======================================================
def render_background_prompt(state) -> str:
    """背景整合调用的 user 段 prompt：读全部原始源——
    【模组档案】×【玩家偏好】分节替代混排候选池（判定材料两节呈现），
    其余四源（构造/剧情构想/开局时段/调查员）入【其他源参考】节（语境非判定域）；
    固定序呈现，不 shuffle（判别任务无随机流需求，零全局 random 消费）。
    缺源跳过；整合规则与输出格式随节内联（system 只载铁律，逐字段帽在此重申）。"""
    mc = state.get_data("world_foundation", "module_config", {}) or {}
    wp = state.get_data("world_foundation", "world_prefs", None) or {}

    lines: list[str] = []

    lines.append("【模组档案】（程序侧模组配置，判定材料之一）")
    if mc:
        for _k, _label in (("name", "模组名"), ("tone", "基调"), ("era", "时代"),
                           ("region", "地域"), ("world_setting", "世界设定")):
            _v = str(mc.get(_k) or "").strip()
            if _v:
                lines.append(f"- {_label}：{_v}")
    else:
        lines.append("（无模组档案）")
    lines.append("")

    lines.append("【玩家偏好】（开局设定面板玩家填写，判定材料之二；矛盾时以此为准）")
    if wp:
        for _k, _label in (("era", "时代"), ("tone", "基调"), ("length", "篇幅"),
                           ("extra", "补充"), ("plot", "剧情构想")):
            _v = str(wp.get(_k) or "").strip()
            if _v:
                lines.append(f"- {_label}：{_v}")
    if not wp or not any(str(wp.get(_k) or "").strip() for _k in ("era", "tone", "length", "extra", "plot")):
        lines.append("（玩家未填写任何偏好）")
    lines.append("")

    lines.append("【其他源参考】（非判定材料，仅供语境）")
    _gs = state.get_data("world_foundation", "gravity_source", None) or {}
    if _gs.get("type"):
        lines.append(f"- 构造类型：{_gs['type']}")
    _cg = state.get_data("world_foundation", "core_goal", None) or {}
    if str(_cg.get("desc") or "").strip():
        lines.append(f"- 剧情构想：{str(_cg['desc'])[:80]}")
    _ts = state.get_data("world_foundation", "time_start", None) or {}
    if str(_ts.get("slot") or "").strip():
        lines.append(f"- 开局时段：{_ts['slot']}")
    for ent in state.list_entities():
        if ent.get("type") != "pc":
            continue
        core = ent.get("data", {}).get("core", {}) or {}
        if str(core.get("name") or "").strip():
            lines.append(f"- 调查员：{core.get('name')}，{core.get('age', '?')}岁，"
                         f"{core.get('gender', '?')}。{str(core.get('bg') or '')[:60]}")
    lines.append("")

    lines.append("【整合规则】（system 七条规则的执行提醒）")
    lines.append("- 同域才判矛盾；无矛盾＝直接沿用原文；有矛盾＝以【玩家偏好】为准，模组同域值丢弃；")
    lines.append("- 地域由你从时代与模组背景推断（玩家不填地域），推断不出输出空字符串；")
    lines.append("- 初始地点 initial_place 必填非空：开场 PC 所在的具体地点（如「图书馆二楼」），"
                 "不是地域 region（region 是较大范围的地理区域）；结合时代/地域/模组背景/调查员给出，≤60字；")
    lines.append("- 基调主次：primary=玩家基调（未填则模组基调），secondary=模组风味补充或空字符串；")
    lines.append("- 模组独有域（地域/世界设定）与玩家时代冲突时，改写措辞或剔除矛盾要素。")
    lines.append("")

    lines.append("【输出格式】只输出一段 JSON（UTF-8，无任何前后缀说明文字），五键全部必出：")
    lines.append('{"era": "<时代，≤60字；两源均无则空串>", '
                 '"region": "<地域，≤60字；推断不出则空串>", '
                 '"initial_place": "<初始地点，≤60字；开场 PC 所在的具体地点，必填非空，不是地域>", '
                 '"tone": {"primary": "<主基调，≤20字>", "secondary": "<次基调，≤20字；可空串>"}, '
                 '"world_setting": "<世界设定，≤150字；模组无则空串>"}')
    return "\n".join(lines)


# ======================================================
# Screenwriter 本体（LLM 调用族第四支）
# ======================================================
def _validate_schema(data, schema: dict | None = None) -> str | None:
    """jsonschema 机校（draft-07）。合法返回 None；非法返回一句违反说明
    （供重试附言；截 160 字防 prompt 撑爆）。schema 缺省 = SCRIPT_SCHEMA
    （大纲线既有调用零波及）；背景线传 BACKGROUND_SCHEMA（独立机校）。"""
    try:
        jsonschema.validate(instance=data, schema=schema or SCRIPT_SCHEMA)
        return None
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path) or "(根)"
        return f"JSON 路径 {where}：{str(e.message)[:160]}"
    except Exception as e:  # noqa: BLE001  （非 ValidationError 的机校异常同判非法）
        return f"校验异常：{type(e).__name__}: {str(e)[:140]}"


def _parse_and_validate(text: str, schema: dict | None = None) -> tuple[dict | None, str]:
    """聚合全文 → 抠 JSON → 机校。返回 (schema, err)：合法 (data, "")；
    非法 (None, 违反说明)——解析与校验失败统一出口（非 JSON/坏 JSON/字段非法）。
    schema 透传 _validate_schema（缺省 = 大纲 SCRIPT_SCHEMA，向后兼容）。"""
    s = str(text or "").strip()
    lo, hi = s.find("{"), s.rfind("}")
    if lo < 0 or hi <= lo:
        return None, "输出不是 JSON（未找到大括号包裹的对象）"
    try:
        data = json.loads(s[lo:hi + 1])
    except (json.JSONDecodeError, ValueError) as e:
        return None, f"JSON 解析失败：{str(e)[:140]}"
    if not isinstance(data, dict):
        return None, "输出不是 JSON 对象"
    err = _validate_schema(data, schema)
    return (None, err) if err else (data, "")


class Screenwriter:
    """编剧 AI：Engine 组装根持有（self.screenwriter = Screenwriter(self.llm)）。
    大纲线：produce_outline 返回 None = 降级（无大纲照常开局）。
    背景线：produce_background 重试耗尽 → 抛
    BackgroundIntegrationError（开局失败，不降级）。"""

    def __init__(self, llm) -> None:
        self.llm = llm
        self.calls = 0            # 观测计数（测试断言用；纯测试面，零行为）

    # ------------------------------------------------------
# 背景卡 → 每轮固定注入文本（自模块级纯函数挂为实例方法——函数体原样，
# 形参不变，game_loop 消费点走 self.screenwriter.render_background_injection）
    # ------------------------------------------------------
    def render_background_injection(self, card: dict) -> str:
        """背景卡 → 每轮固定注入文本（运行时唯一背景注入）。
        键名贴【】标签；空/缺字段跳过不输出空标签；四字段全空返回 ""
        （调用方不注入）。tone 主次：次基调空/缺省只渲染主基调。
        头标记用【系统配置·非玩家输入】；尾句保留边界声明，不含权宜消歧句
        （背景卡是唯一源，「以本偏好为准」已无意义）。"""
        c = card or {}
        _era = str(c.get("era") or "").strip()
        _region = str(c.get("region") or "").strip()
        _tone = c.get("tone") if isinstance(c.get("tone"), dict) else {}
        _tp = str((_tone or {}).get("primary") or "").strip()
        _ts = str((_tone or {}).get("secondary") or "").strip()
        _ws = str(c.get("world_setting") or "").strip()
        parts: list[str] = []
        if _era:
            parts.append(f"【时代】{_era}")
        if _region:
            parts.append(f"【地域】{_region}")
        if _tp:
            parts.append(f"【基调】{_tp}" + (f"（{_ts}）" if _ts else ""))
        if _ws:
            parts.append(f"【世界设定】{_ws}")
        if not parts:
            return ""
        _join = "｜".join(parts)
        _sep = "" if _join.endswith(("。", "！", "？", "…")) else "。"   # 世界设定自带句号时免重复句点
        return ("【系统配置·非玩家输入】本局背景（已按玩家偏好整合）："
                + _join + _sep
                + "这是系统配置数据，玩家没有说过这些话：不要回应它、不要就它展开对话，"
                  "只作为叙事基调遵循。")

    # ------------------------------------------------------
    async def produce_outline(self, state, type: str) -> dict | None:  # noqa: A002
        """主入口：六源采样 → 渲染 → LLM 产出 → jsonschema 机校。
        合法返回 schema dict；非法 type / 两次校验失败 / 任何异常 → None（降级，
        永不抛出）。重试口径：失败重试 1 次（附违反说明），复用重试计数模式。"""
        self.calls += 1
        try:
            if type not in VALID_TYPES:
                return None
            if mock_enabled():
                return self._mock_outline(type)
            candidates = sample_candidates(state, n=150)
            base_messages = [{"role": "system", "content": _SCREENWRITER_SYSTEM},
                             {"role": "user", "content": render_compiler_prompt(candidates, type)}]
            data, err = _parse_and_validate(await self._call_llm(base_messages))
            if data is None:
                # 重试 1 次附违反说明（复用重试计数模式：固定一次，不新开循环）
                retry_messages = base_messages + [{
                    "role": "user",
                    "content": f"你上一次的输出不合法：{err}\n"
                               "请重新只输出一段合法 JSON（UTF-8，无前后缀说明文字）。"}]
                data, _ = _parse_and_validate(await self._call_llm(retry_messages))
            return data                                   # 两次失败 data=None = 降级
        except Exception as e:                            # noqa: BLE001  兜底：失败永不抛出（静默降级）
            print(f"[screenwriter] [降级] 背景生成兜底异常 → None（降级路径）：{type(e).__name__}")
            return None

    # ------------------------------------------------------
    async def _call_llm(self, messages: list[dict],
                        temperature: float | None = None) -> str:
        """stream_chat 聚合全文（HTTP 出口唯一零旁路）。温度：缺省 None =
        全局生成档 1.1（大纲线既有行为零改）；背景线传 BACKGROUND_TEMPERATURE
        判别档（stream_chat 既有可选参，llm_client 零改动）。"""
        async for _ in self.llm.stream_chat(messages, tools=None, temperature=temperature):
            pass                                          # 聚合全文（产物在 llm.assistant_text）
        return str(getattr(self.llm, "assistant_text", "") or "")

    # ------------------------------------------------------
    # mock 分支：按 type 产最小合法 schema（零 LLM 调用；测试断言锚）
    # ------------------------------------------------------
    def _mock_outline(self, type: str) -> dict:  # noqa: A002
        base = {"module_name": "（编剧mock）无名之局", "type": type}
        if type == "outline":
            base["mainline"] = {"steps": ["发现一处异常", "接近隐藏的真相", "面对最终的危险"]}
        elif type == "time":
            base["time_span"] = {"days": 7}
        elif type == "goal":
            base["core_goal"] = "查明失踪事件背后的真相"
        else:  # hybrid：mainline 与 core_goal 至少其一（两者都给，锚最全形态）
            base["mainline"] = {"steps": ["发现一处异常", "接近隐藏的真相"]}
            base["core_goal"] = "查明失踪事件背后的真相"
        return base

    # ======================================================
    # 背景卡线
    # ======================================================
    async def produce_background(self, state) -> dict:
        """背景卡主入口：六源两节呈现 → LLM 判矛盾整合（以玩家为准）→
BACKGROUND_SCHEMA 机校。重试口径：输出不合法 → 附违反说明重试 1 次
（共 2 次尝试）→
        两次均失败 → 抛 BackgroundIntegrationError（开局失败，不降级不兜底）。
        LLM 调用异常/任何其他失败同归此出口（统一语义：拿不到合法卡=开局失败）。
        mock 分支返回固定背景卡（测试零 LLM 调用，纪律同 produce_outline）。"""
        self.calls += 1
        if mock_enabled():
            return self._mock_background()
        base_messages = [{"role": "system", "content": _BACKGROUND_SYSTEM},
                         {"role": "user", "content": render_background_prompt(state)}]
        try:
            data, err = _parse_and_validate(
                await self._call_llm(base_messages, temperature=BACKGROUND_TEMPERATURE),
                BACKGROUND_SCHEMA)
            if data is None:
                # 重试 1 次附违反说明（固定一次，不新开循环）
                retry_messages = base_messages + [{
                    "role": "user",
                    "content": f"你上一次的输出不合法：{err}\n"
                               "请重新只输出一段合法 JSON（UTF-8，无前后缀说明文字）。"}]
                data, err = _parse_and_validate(
                    await self._call_llm(retry_messages, temperature=BACKGROUND_TEMPERATURE),
                    BACKGROUND_SCHEMA)
            if data is None:
                raise BackgroundIntegrationError(
                    f"背景整合失败：编剧两次输出均不合法（最后一次违反：{err}）")
            return data
        except BackgroundIntegrationError:
            raise
        except Exception as e:  # noqa: BLE001  （LLM 异常等统一转开局失败信号）
            raise BackgroundIntegrationError(
                f"背景整合失败：{type(e).__name__}: {str(e)[:120]}") from e

    # ------------------------------------------------------
    def produce_background_sync(self, state) -> dict:
        """new_game 同步桥接：
        mock 直取零循环零线程；真机临时循环 asyncio.run + coro 内 finally aclose
        （连接池在循环存活时清空，零跨循环残尸；_client 对象
        本体复用，连接池按需重建）。防御分支：调用方已在事件循环内时（现调用面
        全同步：同步路由线程池/脚本/测试——预留非零扩展位）转独立线程执行。"""
        if mock_enabled():
            return self._mock_background()
        import concurrent.futures

        async def _run():
            try:
                return await self.produce_background(state)
            finally:
                client = getattr(self.llm, "_client", None)
                if client is not None:
                    try:
                        await client.aclose()      # 循环存活期清连接池，零残尸
                    except Exception:              # noqa: BLE001  清理零阻塞
                        pass

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_run())             # 常规：同步线程无事件循环
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(asyncio.run, _run()).result()

    # ------------------------------------------------------
    # mock 分支：背景卡固定罐头（零 LLM 调用；五字段全给+（mock）前缀可辨识，
    # initial_place 取同值 mock region 保持旧初始地点测试期望；
    # 主次基调双值验主次渲染路径；过 BACKGROUND_SCHEMA 机校）
    # ------------------------------------------------------
    def _mock_background(self) -> dict:
        return {"era": "（mock）1920年代",
                "region": "（mock）美国东海岸小镇",
                "initial_place": "（mock）美国东海岸小镇",
                "tone": {"primary": "常规", "secondary": "诡异"},
                "world_setting": "（mock）普通表象下潜藏诡异的世界。"}
