# -*- coding: utf-8 -*-
"""地点语义检定器

定位
----
``coc.scene_graph``（B）是规则臂；本模块是语义检定臂。规则出现移动候选时，
把「当前地点（只作参考，可能已错）/ 已知地点（带父级与子地点）/ 候选目的地 /
玩家请求 / 完整 KP 原文」交给一次短 JSON LLM，取回
``is_pc_movement / from_scene / to_scene / passage / crossed_scene_boundary /
movement_type / destination / result / evidence / confidence``，按门控算
``would_write``。SHADOW 模式只报告；WRITE=1 时由同一个 ``would_write`` 决定
是否写地点（见「写入面」）。

语义检定不替程序判：current 只参考，不用来否定移动；候选从已知地点、父级、
子地点、请求与叙事里点名的地点性名词生成，LLM 优先从中选，候选外的新地名可
照填，但必须叙事写到主角到达。

全文注入
--------
``select_narrative`` 返回整段 KP 原文（标点、引号、段落顺序原样），不切句、
不剥引号；超过 ``MAX_KP_CHARS`` 时按段落保留首尾，中间以 ``TRUNC_MARK``
标记。prompt 约定：引号内对白不算到达证据，假设/失败/半路被拦要读完整段，
evidence 逐字。

微地点 / 同 current
-------------------
``MICROPLACE_WORDS`` 与 ``scene_graph`` 同一份词表。请求目标、目的地或请求侧
方向短语命中微地点时，gate 记 ``microplace=true`` / ``microplace_word``，
destination 归 current 或父地点，``would_write=false``（不建新 place、不建边）；
只有父地点 ≠ current 时才写父地点。请求侧兜底只在没有解析出非微目的地时启用，
避免叙事顺带提到「墙角」误杀真到达。

同 current 守卫：destination 的地名核落在 current 里，且正文（去掉引号对白）
没有进入/离开方向线索 → 净零、不写。方向线索包括「往里走/爬出来/绕过/走到/
进去/进来/出去/出来」；裸「绕过/走到」不算离开方向（同一 Place 内绕行）。
``return`` 与 ``exit`` 落回 current 同样不写。

目的地归一 / 别名
-----------------
``destination_gate`` 先过 ``scene_graph.normalize_destination``：在
要/买/找/问/说/拿/喝/吃/看/叫 处截断动作+宾语，只留地点短语；动作短语仍由
``_place_name_reject`` 的 ``action_phrase`` 拒绝（不建 Place）。归一后识别
微地点（LLM 若写「柜台前要一壶茶」→ 命中柜台前 → 归 current/父、不写）。
写入仍只走 ``scene_graph.apply_arrival_write`` 单写实现。

``same_place_alias`` 在建设名前做同地别名归一：归一后与 current 同核 →
``destination_reason=same_as_current_alias``，gate 记 ``same_place_alias=true``
且 ``would_write=false``（no-op，不标 suspect）；与其它 place 同核 →
``alias_place``（复用已登记名，不建同义节点）。门粒度必须相同（七号仓库 ≠
仓库门口）。

子地点与规则到达臂
------------------
``parent_change``（换父级）与 ``subplace_change``（同父级内换子地点：楼层/
地窖/后院/后墙/门口/门外/栈桥尽头/账房…）任一为真即算地点变化；两者都假时
即使 ``is_pc_movement=true`` 也不写。子地点成功到达与父级换地点同等对待
（``would_write=true``）。

规则到达臂只在语义检定说「没有位移」时用 KP 字面证据补召回：
- ``implicit``：KP 有「仓库里/里头/屋里」等内部标记 + PC 身体/在场动作
  （蹲/伸手/踩/扶/开手电/开口…）；只推门、光柱、别人在里头、假设不算，
  门锁着不算。
- ``threshold``：请求是 X门口/门边/门前 且 KP 有 PC 到门口证据；threshold
  写入不建边，门没开不进 Place。
- 子地点：请求字面 = 已登记父地点 + 尽头/口… → 保留子地点字面，父级按字面
  前缀落，与父不同不 no-op、不建重复。
- 自由位移：无请求但 KP 有 PC 位移句（进门/穿过/直起身走…）→ 触发候选；
  目的地仍由一次 LLM 从候选/叙事取。
规则臂只补有逐字 PC 证据的到达，不判叙事该不该；写入仍走单源原语。

场景边界帧
----------
``from_scene`` / ``to_scene`` / ``passage{type,owner_scene}`` /
``crossed_scene_boundary`` 为必填；场景名允许 null，``passage.type ∈
door|stair|gap|path|none``。旧 schema（无此四字段）按 ``movement_type`` 与
current/destination 派生，旧行为尽量不变（开关法）。gate：
- ``from_scene != to_scene ∧ crossed=true`` → 换场景/写；
- ``from_scene == to_scene`` → 同场景 no-op（不标 suspect）；
- ``crossed=false`` → 门开未过界，不换场景（不写 threshold 节点）。
门/台阶/巷口/栈桥只是 ``passage.type``，不是场景名；``owner_scene`` 决定通道
属于哪个场景，跨过它进入 ``to_scene`` 才算换场景。``to_scene`` 是通道词且有
owner 时归 owner；destination 不属于 to_scene 时以 to_scene 为准。

同一 engine round 内 verifier 只允许一次写：写入成功后把轮号落自有
typed_data（``write_round``），第二次调用在 ``apply_write`` 首部只读返回
（``round_idempotent``），防双写/假边。

输出
----
```json
{"is_pc_movement":true,"from_scene":"一楼","to_scene":"二楼",
 "passage":{"type":"stair","owner_scene":"七号仓库"},
 "crossed_scene_boundary":true,"movement_type":"arrive",
 "destination":"二楼","result":"success",
 "evidence":"你踩着木楼梯上到二楼","confidence":0.8}
```
``movement_type ∈ {none, arrive, enter, return, exit, transit}``；
``destination`` 允许 null：无目的地时 ``movement_type=exit``、不写、记
``suspect``。

门控
----
``would_write`` 只在同时满足以下各项时为真（SHADOW 模式只报告；WRITE=1 时
真 = 执行唯一地点写入）：
1. ``crossed_scene_boundary == true``（门开未过界不写）；
2. ``from_scene != to_scene``（同场景 no-op；子地点算不同场景）；
   通道词按 ``passage.owner_scene`` 归场景；
3. ``evidence`` 逐字出现在 KP 原文（空白归一后子串，≤40 字）；
4. ``result != "fail"``（硬失败/被拦/半路不写；另有硬失败词否决）；
5. ``destination`` 可解析/可建；人物名/纯方位词/描述短语 → 不可；
   destination 必须属于 to_scene（否则以 to_scene 为准）；
6. ``destination`` 在到达证据或本轮 KP 原文里逐字（防发明地名）；
7. 微地点归父后父 ≠ from_scene 才写（父 = from → no-op）；
   同地别名归一后 == current → ``same_place_alias`` 独立否决（no-op）；
8. 旧帧/派生帧另走 ``same_current_no_leave`` 净零守卫（帧完整时以帧为准）。
不满足时报告逐项 ``gate``（含 ``from_scene`` / ``to_scene`` / ``passage`` /
``crossed_scene_boundary`` / ``same_scene_noop`` / ``no_destination`` /
``suspect``），供逐轮统计误写/漏写/假边/污染/重复/坏地名。

报告面（SHADOW）
----------------
- ``state.typed_data.location_verifier.last`` —— 本轮报告；
- ``state.typed_data.location_verifier.rounds`` —— 最近 120 轮报告（截尾）；
- trace ``location_verifier_shadow``（仅触发轮）与 ``warn``（异常）。
SHADOW 模式不写 clock / scene_graph / entity / entity_entry / fact_* /
scene.active；不建 place、不改提示词、不改正文、不接注入。

写入面（LOCATION_VERIFIER_WRITE=1）
-----------------------------------
写入臂在同一个 ``would_write`` 为真时执行（全部复用
``coc.scene_graph.apply_arrival_write`` 单源原语，不复制第二套写地点代码）：
- ``clock.now.place``；
- destination 未登记 → 建 ``type=place``（≤1/轮，带 KP quote，
  source=location_verifier）；
- ``Transfer``（from/to/via/evidence，另记 verifier_evidence / rule_target）；
- ``Portal`` 只在「候选通行构件逐字出现在本轮 KP ∧ 同场景/父子」时建单向
  （key ``from_id->to_id``；无证据走 fallback：只记 Transfer、不建边）；
- ``graph.placement``；写成功后派生 ``scene.active``（复用
  ``entity_scan.set_scene_active`` 单写面）。
``would_write`` 为假 → 保留旧 place：不自动纠错、不自动回退、不建 place、
不写 Transfer/边；规则候选指向别的 Place（非同族/非微地点）时只请
``scene_graph.mark_location_suspect`` 标 ``loc.suspect``（clock 一字不动）。
本臂要求 ``LOCATION_SCENE_GRAPH_ENABLED=1``（B=1 时 A/location_sync/
note_location 已让位，地点仍单写入口）；B=0 时本臂不接管、行为回到只报告。

开关 / 接线
-----------
``config.LOCATION_VERIFIER_SHADOW`` 缺省 0（只报告）；写入臂开关
``config.LOCATION_VERIFIER_WRITE`` 缺省 0（scene_graph 原行为逐项不变）：
- 两者都 0 = ``location_verifier_hook`` 首行返回：零读取、零 LLM、零写入、
  零 trace；
- SHADOW=1 = pre_persist ``order=2.17``（scene_graph 2.16 之后、location_sync/
  fact_writeback 2.2 之前）只报告；
- WRITE=1（∧ B=1）= 同一位置，``would_write`` 时写地点（见上）。
每轮最多一次 ``stream_chat``（``temperature=0.0``、``max_tokens=96``、
``allow_empty=True``）；超时/异常只 trace warn，不阻断本轮。

设计约束
--------
- 分工原则：程序只做字面候选/门控（层级、候选、evidence 逐字、destination
  是否可建），不判断「这个叙事该不该算到达」——那是一次 LLM 语义检定。
- AI 判断权保留：只报告 ``would_write`` 时，不改 clock/不建 place、不替 KP
  补到达；真正写入仍归 B。
- 开关法：开关缺省 0；关态与未接本模块时逐项相同。
- 剃刀原理：不新增实体类型/工具/提示词文件；只新增自有 typed_data 报告字段；
  不复制 scene_graph 的写入路径。
- 有序度：任何异常不抛，只记 error/warn；坏档/无 llm/超时 → 本轮跳过。
- 逻辑锚：报告保留 raw_text / usage / 逐项 gate / 候选 / 规则对照，可复算。
- 成本：usage 只在 ``LLM_COUNT_USAGE=1`` 时可得（缺省 0 → 0）。
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import sys
import time

import config  # noqa: E402  （开关运行时读——测试可 patch）
import coord_trace as _coord_trace  # noqa: E402  （坐标留痕单写口；根模块，零 engine/coc import）
from engine.json_extract import extract_json_object  # noqa: E402
from engine import extract_route as _er  # noqa: E402  （统一提取-路由内核 v0）
from engine import intent_semantic as _intent_semantic  # noqa: E402  （pc.interaction schema）
from engine import tool_proposal as _tp  # noqa: E402  （RoundChangeSet 唯一提交内核）
from coc import location_authority as _la  # noqa: E402  （地名判定表单源）
from coc import motion_filter as _mf  # noqa: E402  （KP 切句/位移词，纯函数）
from coc import scene_graph as _sg  # noqa: E402  （规则臂报告单源，只读）

MODULE_NAME = "location_verifier"
STATE_TYPE = "location_verifier"
LAST_KEY = "last"
ROUNDS_KEY = "rounds"
MAX_ROUNDS = 120

AI_TEMPERATURE = 0.0
# 帧字段 from_scene/to_scene/passage/
# crossed_scene_boundary（passage 是嵌套对象），比 at/crossed 两个布尔更长；
# 128 对长 JSON 偏紧（实测 max 185 字），放到 192 只给输出留余量，
# 不改语义（不改叙事 prompt）。
AI_MAX_TOKENS = 192
AI_TIMEOUT = 30.0
MAX_KNOWN_PLACES = 20
MAX_CANDIDATES = 12
MAX_REQUEST_CHARS = 160
# 整段 KP 原文上限；超出按段落保留首尾（不切句、不改写）。实测 KP
# KP 均 174 字 / 最长 455 字，1600 只为长段落兜底。
MAX_KP_CHARS = 1600
TRUNC_MARK = "…（中略）…"
MAX_EVIDENCE_CHARS = 40

# 与既有 120/60 轮报告同口径（CNY / 1M tokens）。
PRICE_IN_MISS = 2.0
PRICE_IN_HIT = 0.2
PRICE_OUT = 8.0

MT_ENUM = {"none", "arrive", "enter", "return", "exit", "transit"}
RESULT_ENUM = {"success", "fail", "unknown"}
ARRIVAL_TYPES = {"arrive", "enter", "return"}
# 目的地地点类型（verifier → place_tree 共享）。只有 region/site/room 可驻留；
# threshold/micro/not_place 不是 resident，unknown = 未给类型（不猜 room）。
PLACE_TYPE_ENUM = ("region", "site", "room", "threshold", "micro",
                   "not_place", "unknown")
PLACE_TYPE_FIELD_HINT = (
    "place_type：destination 的类型；destination 非空时请填："
    "region|site|room|threshold|micro|not_place|unknown；"
    "能站人/能到达不等于 resident（只有 region/site/room 可驻留，"
    "threshold/micro/not_place 不是 resident）")
# 帧字段——场景边界 + 通道归属。
# 门/台阶/巷口/栈桥只是 passage.type，不是 Place 类型。
BOUNDARY_FIELDS = ("from_scene", "to_scene", "passage",
                   "crossed_scene_boundary")
PASSAGE_TYPES = ("door", "stair", "gap", "path", "none")
# 通道词 → 只是 passage，不是场景名；to_scene 是通道词时归 owner_scene
# （owner_scene 决定它属于哪个场景）。只收**纯构件**（门/台阶/楼梯）：
# 「栈桥/巷口/走廊」本身可以是已登记场景（栈桥尽头是 place），不在这里归父。
PASSAGE_SCENE_WORDS = ("门", "大门", "后门", "正门", "侧门", "暗门", "门板",
                       "门槛", "台阶", "石阶", "楼梯", "木梯", "梯子", "梯口")
# 通道构件的字面后缀（「窄楼梯」「木楼梯」「石阶」…）不是场景名：门/台阶/
# 巷口/栈桥只是 passage.type，跨过它进入 to_scene 才算换场景；把通道本身写成
# Place 是污染（如「窄楼梯」），gate 直接不写。
PASSAGE_NAME_SUFFIXES = ("楼梯", "台阶", "石阶", "梯子", "门板", "门槛",
                         "门框", "通道")
# 同一 engine round 内 verifier 只允许一次写（幂等）：写入成功后把轮号
# 落到自有 typed_data，第二次调用在 apply_write 首部只读返回。
WRITE_ROUND_KEY = "write_round"
REQUIRED_KEYS = ("is_pc_movement", "from_scene", "to_scene", "passage",
                 "crossed_scene_boundary", "movement_type", "destination",
                 "result", "evidence", "confidence")
UNCERTAIN_DECISIONS = {"kp_veto", "no_kp_arrival", "unresolved", "same_place"}
APPROACH_SUFFIXES = ("门口", "门边", "门前")
# 纯位置/部位词：可作「某地的门口/屋里」，单独出现不当地名（不是 current 的
# 反证问题，而是 destination 自身不可解析；无目的地允许 null）。
# 加「墙角/柜台前/窗边/货架旁…」这类同一地点内的微位置
# （如地窖里「走到墙角」不是子地点变化）。
GENERIC_DEST_WORDS = {
    "门口", "门边", "门前", "门后", "门内", "门外", "门里",
    "屋里", "屋外", "屋内", "屋里头", "里面", "里头", "外面", "外头",
    "这里", "那里", "这儿", "那儿", "这边", "那边", "此处", "原地",
    "半路", "路上", "途中", "干地", "湿地", "泥地", "空地",
    "墙角", "柜台前", "窗边", "桌边", "货架旁", "梯脚", "跟前", "眼前",
    "身后", "脚边", "手边", "案头",
}
TRACE_SHADOW = "location_verifier_shadow"
TRACE_WRITE = "location_verifier_write"
TRACE_WARN = "warn"

# 同 current 字面守卫：destination 的地名核落在 current 里，
# 且正文（去掉引号对白）没有「走出/走进/离开/退出…」这类离开/位移线索 → 不写。
# 「走进/走出」算线索，用于 current 过时、叙事先离开再回到同名处的放行。
# 离开线索补「往里走/爬出来/绕过/走到/进去/进来/
# 出去/出来」；但**方向线索**与「同一地点内绕行」要分开：
# · `_LEAVE_DIRECTION_RE` = 明确进入/离开方向（往里走/爬出来/进入/出去…）；
# · `_APPROACH_PLACE_RE` = 绕过/走到 + 门口/尽头/楼层等落点（同一 Place 内
#   从里走到门口也算真位移）；
# · 裸「绕过/走到」不算离开方向（否则「绕过压塌的那一片」会被放行）。
_LEAVE_CUE_RE = re.compile(
    r"走出|走进|走入|进入|进了|进去|进来|离开|退出|离去|出门|出了|"
    r"出去|出来|回过身|回身|走开|到别处|往里走|爬出来|绕过|走到")
_LEAVE_DIRECTION_RE = re.compile(
    r"走出|走进|走入|进入|进了|进去|进来|离开|退出|离去|出门|出了|"
    r"出去|出来|回过身|回身|走开|到别处|往里走|爬出来")
_APPROACH_PLACE_RE = re.compile(
    r"(?:绕过|走到)[^。！？\n]{0,10}(?:门口|门边|门前|门后|门内|门外|门里|"
    r"屋里|屋外|屋内|里面|里头|外面|外头|尽头|梯口|楼|层|地窖|后院|"
    r"后墙|巷|栈桥|堂屋|账房|门房)")
_QUOTED_SPAN_RE = re.compile(r"[“「『][^”」』]*[”」』]", re.S)
# 微地点：与 scene_graph 同一份词表；
# 微地点不是 Place，destination 归 current/父，门控不写（不建新 place）。
MICROPLACE_WORDS = tuple(getattr(_sg, "MICROPLACE_WORDS", ()))

SYSTEM_PROMPT = """你是地点检定器。读下面这段 KP 叙事（整段原文），判断主角（你）在叙事结束时的位置。
玩家请求只是意图，不是事实；以叙事为准。只输出一个 JSON 对象，不要解释。

字段（除 place_type 外全部必填）：
is_pc_movement：主角本轮是否发生了位置变化（true/false）
from_scene：本轮开始时主角所在场景；不确定时填 current 的值
to_scene：本轮结束时主角所在场景；没换就与 from_scene 相同
passage：{"type":"door|stair|gap|path|none","owner_scene":"场景名或null"}
crossed_scene_boundary：主角本人是否越过了场景边界（true/false）
movement_type："none|arrive|enter|return|exit|transit"
destination：主角到达的具体地名；没有到达填 null
""" + PLACE_TYPE_FIELD_HINT + """
result："success|fail|unknown"
evidence：逐字摘自叙事的原句，≤20 字
confidence：0.0-1.0"""

# LOC_DERIVE_BOUNDARY=1 时
# LLM 只输出 5 字段（下面这份最小提示词），from_scene/to_scene/passage/
# crossed_scene_boundary（+ movement_type）由程序按树补；缺省 0 = 旧 10 字段。
ENV_DERIVE_BOUNDARY = "LOC_DERIVE_BOUNDARY"
DERIVED_KEYS = ("is_pc_movement", "destination", "result", "evidence",
                "confidence")
# 最小提示词：**只有字段定义**，不出现任何「门口算不算/微地点算不算」规则句
# （规则搬进程序：跨没跨 = 树上的结构事实）。
SYSTEM_PROMPT_DERIVED = """你是地点检定器。读下面这段 KP 叙事（整段原文），判断主角（你）在叙事结束时的位置。
玩家请求只是意图，不是事实；以叙事为准。只输出一个 JSON 对象，不要解释。

字段（除 place_type 外全部必填）：
is_pc_movement：主角本轮是否发生了位置变化（true/false）
destination：主角到达的具体地名；没有到达填 null
""" + PLACE_TYPE_FIELD_HINT + """
result："success|fail|unknown"
evidence：逐字摘自叙事的原句，≤20 字
confidence：0.0-1.0"""

# LOC_CONTAINER_FIELD=1 时
# 在 5 字段最小提示词上**只加一行字段定义**（不加任何规则句），schema 变
# 6 字段（is_pc_movement/destination/container/result/evidence/confidence）。
# 6 字段版由 5 字段版插入一行得到——只有一份提示词正文，改一处只改一处。
ENV_CONTAINER_FIELD = "LOC_CONTAINER_FIELD"
# gate 的「写不写」看 destination 的
# 树路径（不再看 crossed_scene_boundary）；缺省 0 = 现状。
ENV_GATE_BY_DEST = "LOC_GATE_BY_DEST"
CONTAINER_KEY = "container"
CONTAINER_LINE = ("container：目的地若在某个已登记地点的内部（进去要先经过那个地点），"
                  "填那个外层地名；否则 null")
SYSTEM_PROMPT_DERIVED6 = SYSTEM_PROMPT_DERIVED.replace(
    "result：", CONTAINER_LINE + "\nresult：")
DERIVED_KEYS6 = ("is_pc_movement", "destination", CONTAINER_KEY,
                 "result", "evidence", "confidence")



def _switch_on(name) -> bool:
    """运行时读 env 开关（缺省/空/0 → False；与 coord_trace 同一出口）。"""
    try:
        from coord_trace import switch_on as _on
        return bool(_on(name))
    except Exception:      # noqa: BLE001 - 开关面异常按关（开关法：默认关）
        return False


ENV_INTENT_PIPELINE = "LOC_INTENT_PIPELINE"


def _intent_pipeline_on() -> bool:
    """总开关 ``LOC_INTENT_PIPELINE``（意图流水线）。"""
    try:
        from coc import intent_pipeline as _ip
        return bool(_ip.enabled())
    except Exception:      # noqa: BLE001 - 开关面异常按关
        return _switch_on(ENV_INTENT_PIPELINE)


def boundary_derive_enabled() -> bool:
    """``LOC_DERIVE_BOUNDARY=1``（缺省 0 = 现状）。"""
    return _switch_on(ENV_DERIVE_BOUNDARY)


def container_field_enabled() -> bool:
    """``LOC_CONTAINER_FIELD=1``（缺省 0 = 5 字段现状）。

    只在 ``LOC_DERIVE_BOUNDARY=1`` 的派生模式下有意义（联动校验在
    ``check_switch_prompt_consistency``）。
    """
    return _switch_on(ENV_CONTAINER_FIELD)


def gate_by_dest_enabled() -> bool:
    """``LOC_GATE_BY_DEST=1``（缺省 0）。

    开 → gate 的写判不再看 ``crossed_scene_boundary``，改看 ``pred.destination``
    解析到树上节点后与当前节点的**路径**：同路径不写、不同（父子/兄弟）写、
    解析不出退回原逻辑。关 → 上述判断都不走，行为不变。
    """
    return _switch_on(ENV_GATE_BY_DEST)


def active_prompt() -> str:
    """当前生效的检定提示词：关 → 旧 10 字段；派生开 → 5 字段；
    派生 + container 开 → 6 字段（只多一行 container 定义）。"""
    if not boundary_derive_enabled():
        return SYSTEM_PROMPT
    if container_field_enabled():
        return SYSTEM_PROMPT_DERIVED6
    return SYSTEM_PROMPT_DERIVED


def check_switch_prompt_consistency(prompt=None, derive=None,
                                    container=None) -> tuple:
    """开关 × 提示词字段集**联动校验**；返回 ``(ok, reason)``。

    ``LOC_DERIVE_BOUNDARY=1`` 只允许配最小提示词，``=0`` 只允许配旧 10 字段。
    第 6 字段再加一层：``LOC_CONTAINER_FIELD=1`` 只允许配 6 字段最小版，且必须
    ``derive=1``。错配（「新提示词 + 旧解析」/「旧提示词 + 新解析」）→
    ``ok=False``，调用方拒绝启动并 warn。
    """
    derive = boundary_derive_enabled() if derive is None else bool(derive)
    container = container_field_enabled() if container is None else bool(container)
    text = prompt if isinstance(prompt, str) else active_prompt()
    if not text:
        return False, "empty_prompt"
    has_old = all(k in text for k in BOUNDARY_FIELDS)
    has_min = all(k in text for k in DERIVED_KEYS) and not has_old
    has_container = CONTAINER_KEY in text
    if container and not derive:
        return False, ("LOC_CONTAINER_FIELD=1 但 LOC_DERIVE_BOUNDARY=0"
                       "——container 只在 5 字段派生模式下有意义")
    if derive:
        if has_old:
            return False, ("LOC_DERIVE_BOUNDARY=1 但生效提示词仍是旧 10 字段"
                           "（含 from_scene/to_scene/passage/"
                           "crossed_scene_boundary）——新解析会缺字段")
        if not has_min:
            return False, "LOC_DERIVE_BOUNDARY=1 但生效提示词不是 5/6 字段最小版"
        if container and not has_container:
            return False, ("LOC_CONTAINER_FIELD=1 但生效提示词没有 container 字段"
                           "——解析会报 missing:container")
        if not container and has_container:
            return False, ("LOC_CONTAINER_FIELD=0 但生效提示词是 6 字段最小版"
                           "——解析不要求 container，字段会被静默丢弃")
        return True, ""
    if has_min or has_container:
        return False, ("LOC_DERIVE_BOUNDARY=0 但生效提示词是最小版"
                       "——旧解析会报 missing:")
    return True, ""


def startup_check() -> None:
    """进程启动自检：开关 × 提示词错配 → warn + 抛 RuntimeError（拒绝启动）。"""
    ok, why = check_switch_prompt_consistency()
    if ok:
        return
    msg = f"[location_verifier] warn 开关/提示词错配，拒绝启动：{why}"
    try:
        print(msg, file=sys.stderr, flush=True)
    except Exception:      # noqa: BLE001 - stderr 不可用也要抛
        pass
    raise RuntimeError(msg)

# 多目的地/假设/被动：只做请求侧字面特征（不判语义），只用于触发理由。
_HYPOTHETICAL_RE = re.compile(
    r"如果|假如|要是|若是|倘若|万一|假设|设想|能不能|可不可以|是否|"
    r"会不会|想不想|打算|准备去|想去")
_PASSIVE_PUT_RE = re.compile(
    r"(?:把|将)[^。！？\n]{0,16}(?:你|我)|(?:你|我)[^。！？\n]{0,8}被")
# 规则漏识别的 PC 位移字面候选（只触发检定，不写；如「你回过身，下石阶」
# 「你跨过门槛」——规则 MOVE_PATTERNS 没有这些动词，但叙事明写 PC 在动）。
# 补「无请求但 KP 有 PC 位移句」——
# 「你循着…往仓区里走」「你往…深处走」「你拐进…」这类自由行动句，
# B 2.16 的请求解析为空，但仍要触发语义检定（候选从原文/known/子地点取）。
_KP_PC_MOVE_RE = re.compile(
    r"(?:你|我)[^。！？\n]{0,16}(?:回过身|跨过|跨进|下石阶|上石阶|"
    r"走进|走出|走到|来到|回到|上了|下了|进了|出了|站到|钻进|拐进|挪进|贴进|"
    r"推开[^。！？\n]{0,6}门|进了[^。！？\n]{0,6}门)"
    r"|"
    r"(?:你|我)[^。！？\n]{0,30}(?:循着|顺着|沿着|朝着)[^。！？\n]{0,24}"
    r"(?:走|行|去|赶|摸|拐|绕)"
    r"|"
    r"(?:你|我)[^。！？\n]{0,24}(?:往|向|朝)[^。！？\n]{0,12}"
    r"(?:里|深处|那头|这边|那边|方向)?(?:走|行|去|赶)"
    r"|"
    r"(?:你|我)[^。！？\n]{0,16}(?:钻进|爬进|拐进|拐过|绕过|挪进|贴进)"
    r"[^。！？\n]{0,10}"
    r"|"
    # 无请求的自由位移也触发候选。主语
    # 可省略（如「进门一步」「穿过栈桥口…」「直起身往东街方向走」），
    # 但只认**整个人位移**的句首动作，不收"探头/探身/看了一眼"这类身体/视角。
    # 补 站到/挪进/贴进/敲门/推门/带上门
    # （如「正门推开」「敲上去」「站到旧宅门口」的省略主语句）。
    r"(?:^|[。！？\n，,；;])[ \t]*(?:穿过|走过|越过|绕过|走进|走出|走到|"
    r"来到|回到|进了|出了|进门|出门|迈进门|迈步|跨进|踏进|钻进|拐进|"
    r"拐过|直起身|站起身|起身|站到|挪进|贴进|敲|推门|带上门|正门)"
    r"[^。！？\n]{0,30}"
)


def enabled() -> bool:
    """开关：SHADOW 或 WRITE 任一为真即运行（运行时读，测试可 patch）。

    ``LOCATION_VERIFIER_WRITE=1`` 时 verifier 是唯一写入面，必须运行（即使
    ``LOCATION_VERIFIER_SHADOW=0``）；否则 SHADOW 单独控制只报告模式。两者都
    0 → 钩子首行返回（零读取/零 LLM/零写）。``LOC_INTENT_PIPELINE=1`` 时
    verifier 是新流水的地点写/判入口，也必须运行（否则钩子不跑 = 地点永不更新）。
    """
    if _intent_pipeline_on():
        return True
    return bool(getattr(config, "LOCATION_VERIFIER_SHADOW", False)
                or getattr(config, "LOCATION_VERIFIER_WRITE", False))


def write_enabled() -> bool:
    """写入臂：``LOCATION_VERIFIER_WRITE=1`` ∧ 场景图 B 开着（候选来自 B 2.16）。

    前置 B 是单写面纪律：B=1 时 A（location_authority）/ location_sync /
    note_location 已让位，verifier 接管后地点仍只有一个写入口；B=0 时本臂
    不接管（避免与 A/同步臂双写，也避免「WRITE=1 却没人产候选」的歧义）。
    ``LOC_INTENT_PIPELINE=1`` 时写面由新流水自带（轨迹是唯一依据），不要求
    B/WRITE 前置（场景图 2.16 若开，已因 ``WRITE=1`` 只产候选、不写）。
    """
    if _intent_pipeline_on():
        return True
    if not bool(getattr(config, "LOCATION_VERIFIER_WRITE", False)):
        return False
    try:
        if not _sg.enabled():
            return False
    except Exception:      # noqa: BLE001 - 取不到 B 开关按未开
        return False
    return True


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _place_type_of(value) -> str:
    """place_type 归一：枚举内小写原样，缺省/非法 → ``unknown``（不猜 room）。"""
    t = _text(value).lower()
    return t if t in PLACE_TYPE_ENUM else "unknown"


def _clip(text, limit: int = MAX_REQUEST_CHARS) -> str:
    s = re.sub(r"\s+", " ", _text(text))
    return s if len(s) <= limit else s[:limit] + "…"


def _round_of(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _norm_ws(text) -> str:
    return re.sub(r"\s+", "", _text(text))


def _microplace_hit(name, state=None) -> str:
    """名字是否微地点 → 命中的词；不是 → ""（与 scene_graph 同一份词表/规则）。

    ``state`` 给出时把「父地点 + 底/根/边/角/头」交给 scene_graph 的同一份
    字面判定（基名须是已登记 place）。
    """
    try:
        return _sg._microplace_hit(name, state)
    except TypeError:          # 旧签名兼容（测试替身/旧模块）
        return _sg._microplace_hit(name)


def _request_microplace(text) -> str:
    """请求侧微地点信号：方向词（往/向/朝/到/去/进/上/下/贴着/靠）紧邻微地点。

    只在**没有解析出非微目的地**时作兜底（如「往护墙那头挪」没有 MOVE_PATTERNS
    动词）。不扫 KP、不扫裸提及，避免「墙角堆着箱子」误杀真到达。
    """
    s = _text(text)
    if not s or not MICROPLACE_WORDS:
        return ""
    words = "|".join(re.escape(w) for w in MICROPLACE_WORDS)
    m = re.search(r"(?:往|向|朝|到|去|进|上|下|贴着|靠)"
                  r"[^，。；！？\n]{0,4}?(" + words + r")", s)
    return _text(m.group(1)) if m else ""


def _microplace_from_evidence(evidence, state=None) -> str:
    """evidence 里的到达短语落在微地点 → 命中词（只读字面，不扫整段 KP）。

    pred destination 被写成「七号仓库门口」，但逐字证据是「你走到棚门口」；
    这里把「走到/来到/站在…棚门口」认成微地点，gate 归 current 且不写。
    另认「走到栈桥底/后墙根」这类「父地点 + 底/根/边/角/头」（返回**整个
    短语**，供 anchor 去后缀归父）。
    """
    ev = _text(evidence)
    if not ev:
        return ""
    for word in MICROPLACE_WORDS:
        if word in ev and re.search(
                r"(?:走到|来到|停在|站在|退到|挪到|靠近|钻进|进了|跨进)"
                + re.escape(word), ev):
            return word
    if state is not None:
        m = re.search(r"(?:走到|来到|停在|站在|退到|挪到|靠近|钻进|进了|跨进)"
                      r"([^，。；！？\s]{2,8})", ev)
        if m and _microplace_hit(m.group(1), state):
            return _text(m.group(1))
    return ""


def _microplace_anchor(state, dest, current_place: str = "") -> str:
    """微地点 → 归属名：基名已登记则归父，否则归 current。只读、不建实体。"""
    raw = _text(dest)
    word = _microplace_hit(raw, state)
    if word and len(raw) > len(word):
        base = raw[:-len(word)].strip(" 的了在里内中")
        if base:
            try:
                hit = (_sg._exact_granular(state, base)
                       or _sg._exact_place(state, base)
                       or _sg._suffix_place(state, base))
            except Exception:      # noqa: BLE001 - 只读防呆
                hit = {}
            if isinstance(hit, dict) and _text(hit.get("name")):
                return _text(hit.get("name"))
    return _text(current_place)


# ============================================================
# 报告落点（只写自有 typed_data）
# ============================================================
def _ensure_type(state) -> None:
    try:
        state.register_type(
            STATE_TYPE, version=1,
            description="地点语义检定器影子报告（last/rounds；只读审计）")
    except Exception:      # noqa: BLE001 - 幂等注册失败不阻断
        pass


def _save_report(state, report: dict) -> None:
    _ensure_type(state)
    try:
        rounds = list(state.get_data(STATE_TYPE, ROUNDS_KEY, []) or [])
        rounds.append(report)
        state.set_data(STATE_TYPE, ROUNDS_KEY, rounds[-MAX_ROUNDS:],
                       source=MODULE_NAME)
        state.set_data(STATE_TYPE, LAST_KEY, report, source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 报告落盘失败不影响本轮
        pass


# ============================================================
# 只读上下文
# ============================================================
def _read_current_place(state, graph=None) -> str:
    try:
        now = state.get_data("clock", "now", None)
        if isinstance(now, dict) and _text(now.get("place")):
            return _text(now.get("place"))
    except Exception:      # noqa: BLE001 - 只读防呆
        pass
    try:
        _graph = graph if isinstance(graph, dict) else _sg.load_graph(state)
        _pid, name = _sg.current_place(state, _graph)
        return _text(name)
    except Exception:      # noqa: BLE001
        return ""


def _known_entry(name, parent="", subplaces=None) -> dict:
    return {"name": _text(name), "parent": _text(parent),
            "subplaces": [_text(x) for x in (subplaces or []) if _text(x)]}


def _normalize_known_places(raw, state=None) -> list[dict]:
    """输入归一：``list[str]`` / ``list[dict]`` / ``{name: info}`` → 层级条目。

    条目字段：``name`` / ``parent``（或 parent_name/parent_place）/ ``subplaces``
    （或 children）。旧调用只传名字列表也能跑（parent=""）。人物名不当地点。
    """
    items: list = []
    if isinstance(raw, dict):
        for key, val in raw.items():
            if isinstance(val, dict):
                item = dict(val)
                item.setdefault("name", key)
                items.append(item)
            else:
                items.append({"name": key, "parent": val})
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    entries: list[dict] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            name, parent, subs = item, "", []
        elif isinstance(item, dict):
            name = (item.get("name") or item.get("place") or "")
            parent = (item.get("parent") or item.get("parent_name")
                      or item.get("parent_place") or "")
            subs = (item.get("subplaces") or item.get("children")
                    or item.get("subplace") or [])
            if isinstance(subs, str):
                subs = [subs]
        else:
            continue
        name = _text(name)
        if not name or name in seen:
            continue
        if state is not None:
            try:
                if _is_person_name(state, name):
                    continue
            except Exception:      # noqa: BLE001 - 判定失败按地名保留
                pass
        seen.add(name)
        entries.append(_known_entry(name, parent, subs))
        if len(entries) >= MAX_KNOWN_PLACES:
            break
    by_name = {e["name"]: e for e in entries}
    # 显式 subplaces 反推 child.parent（缺父时）。
    for e in entries:
        for child in e["subplaces"]:
            c = by_name.get(child)
            if c is not None and not c["parent"]:
                c["parent"] = e["name"]
    # 补 subplaces（父子互指）。
    for e in entries:
        if e["parent"]:
            p = by_name.get(e["parent"])
            if p is not None and e["name"] not in p["subplaces"]:
                p["subplaces"].append(e["name"])
    return entries


def _read_known_places(state, current_place: str = "", kp_text: str = "",
                       player_input: str = "") -> list[dict]:
    """当前 type=place 实体 + 坐标/图行父级 → ``[{name,parent,subplaces}]``。

    **不按实体顺序截前 20 个**：place 实体可能已滚到 40+，门房/更房会被截在
    20 名之外，导致「已知地点里明明有更具体的子地点，候选却看不到」。改为：
    · 全量读 place 实体（带 ``created_round``）；
    · 按与 current / KP / 请求的相关度排序（current 精确 → KP 中点名的具体
      子地点 → 本轮新登记的具体地点 → 其他），再截 ``MAX_KNOWN_PLACES``；
    · 被选中的子地点的父级若未入选，补进来（父子互指可读）。
    只读，不建实体；异常回退旧 ``_sg._place_entities``。
    """
    rows: list[dict] = []
    try:
        for ent in state.list_entities(only_world=False):
            if not isinstance(ent, dict):
                continue
            if _text(ent.get("type")) != "place":
                continue
            name = _text(((ent.get("data") or {}).get("core") or {}).get("name"))
            if name:
                cr = _round_of(ent.get("created_round"))
                if not cr:
                    # list_entities 只回 id/type/data/scene_only；轮号在 get_entity。
                    try:
                        full = state.get_entity(_text(ent.get("id"))) or {}
                        cr = _round_of((full or {}).get("created_round"))
                    except Exception:      # noqa: BLE001 - 取不到按 0
                        cr = 0
                rows.append({"id": _text(ent.get("id")), "name": name,
                             "created_round": cr})
    except Exception:      # noqa: BLE001 - 只读防呆
        rows = []
    if not rows:
        try:
            rows = [dict(r) for r in (_sg._place_entities(state) or [])]
        except Exception:      # noqa: BLE001
            rows = []
    try:
        graph = _sg.load_graph(state)
    except Exception:      # noqa: BLE001
        graph = {}
    names = [_text((r or {}).get("name")) for r in rows]
    names = [x for x in names if x]
    by_id = {_text((r or {}).get("id")): _text((r or {}).get("name"))
             for r in rows}
    entries: list[dict] = []
    for row in rows:
        name = _text((row or {}).get("name"))
        if not name or name in {e["name"] for e in entries}:
            continue
        try:
            if _is_person_name(state, name):
                continue
        except Exception:      # noqa: BLE001 - 判定失败按地名保留
            pass
        parent = ""
        pid = _text((row or {}).get("id"))
        try:
            p, _scene = _sg._parents(state, graph, pid)
            parent = by_id.get(_text(p), "")
        except Exception:      # noqa: BLE001 - 坐标坏档按无父
            parent = ""
        if not parent or parent == name:
            # 门口类基名（七号仓库门口 → 七号仓库）只在基名已登记时挂父。
            parent = ""
            for sfx in APPROACH_SUFFIXES:
                if name.endswith(sfx) and len(name) > len(sfx):
                    base = name[:-len(sfx)]
                    if base in names:
                        parent = base
                        break
        entry = _known_entry(name, parent)
        entry["created_round"] = _round_of((row or {}).get("created_round"))
        entries.append(entry)
    for e in entries:
        if e["parent"]:
            p = next((x for x in entries if x["name"] == e["parent"]), None)
            if p is not None and e["name"] not in p["subplaces"]:
                p["subplaces"].append(e["name"])
    if not entries:
        return []
    by_name = {e["name"]: e for e in entries}
    cur = _text(current_place)
    kp = _text(kp_text)
    req = _text(player_input)
    for e in entries:
        name = e["name"]
        score = 0
        if cur and name == cur:
            score += 1000
        elif cur and (name in cur or cur in name):
            score += 120
        spec = _dest_specificity(name)
        if kp and name in kp:
            score += 400 if spec >= 3 else 40
            score += min(len(name), 20)
        if req and name in req:
            score += 260 if spec >= 3 else 30
            score += min(len(name), 20)
        if cur:
            cur_e = by_name.get(cur) or {}
            if name == _text(cur_e.get("parent")):
                score += 180
            if cur in (e.get("subplaces") or []):
                score += 160
        score += min(_round_of(e.get("created_round")), 80) * 2
        score += spec * 20
        e["_score"] = score
    entries.sort(key=lambda e: (-int(e.get("_score") or 0),
                                -_dest_specificity(e["name"]),
                                -len(e["name"])))
    selected = entries[:MAX_KNOWN_PLACES]
    selected_names = {e["name"] for e in selected}
    # 被选中子地点的父级补进（父子互指；总量最多 +4，防 prompt 膨胀）。
    for e in list(selected):
        pname = _text(e.get("parent"))
        if pname and pname not in selected_names:
            p = by_name.get(pname)
            if p is not None:
                selected.append(p)
                selected_names.add(pname)
                if len(selected) >= MAX_KNOWN_PLACES + 4:
                    break
    for e in selected:
        e.pop("_score", None)
    return selected



def _read_rule(state, round_no: int) -> dict:
    """本轮 scene_graph.last（round 必须等于本轮；否则视为不可用）。"""
    try:
        last = state.get_data("scene_graph", "last", None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    if not isinstance(last, dict):
        return {}
    if _round_of(last.get("round")) != round_no:
        return {}
    return last


# ============================================================
# 候选
# ============================================================
def _multi_destination(text) -> bool:
    """请求里出现 ≥2 个不同的位移动词 → 多目的地字面候选。"""
    seen: set[str] = set()
    for _kind, pat in _sg.MOVE_PATTERNS:
        for m in re.finditer(pat, _text(text)):
            seen.add(m.group(0))
            if len(seen) >= 2:
                return True
    return False


def candidate_reasons(rule: dict, state=None, player_input: str = "",
                      kp_text: str = "") -> list[str]:
    """返回触发理由列表；空列表 = 安静轮（不调 LLM）。

    只看**规则报告 + 请求字面**，不判叙事语义；异常一律返回 []（有序度）。
    """
    reasons: list[str] = []
    try:
        rule = rule if isinstance(rule, dict) else {}
        req = rule.get("request") if isinstance(rule.get("request"), dict) else {}
        filt = rule.get("filter") if isinstance(rule.get("filter"), dict) else {}
        counts = (filt.get("counts") if isinstance(filt.get("counts"), dict)
                  else {})
        dest = _text(req.get("dest"))
        if not dest and state is not None:
            # B 未开/无本轮报告：只读解析请求（不写、不建实体）。
            try:
                parsed = _sg.parse_request(state, player_input)
                req = parsed if isinstance(parsed, dict) else {}
                dest = _text(req.get("dest"))
            except Exception:      # noqa: BLE001 - 解析失败按无候选
                dest = ""
        if dest:
            reasons.append("rule_request_dest")
        if bool(filt.get("pc_movement")):
            reasons.append("rule_pc_movement")
        if bool(filt.get("object_pc")) or int(counts.get("object_pc_dropped") or 0):
            reasons.append("put_passive")
        if _text(rule.get("decision")) in UNCERTAIN_DECISIONS:
            reasons.append("rule_uncertain")
        if int(counts.get("modality_dropped") or 0) or _HYPOTHETICAL_RE.search(
                _text(player_input)):
            reasons.append("hypothetical")
        if _multi_destination(player_input):
            reasons.append("multi_destination")
        if _PASSIVE_PUT_RE.search(_text(player_input)):
            reasons.append("put_passive")
        if _PASSIVE_PUT_RE.search(_text(kp_text)):
            reasons.append("put_passive_kp")
        if _KP_PC_MOVE_RE.search(_text(kp_text)):
            reasons.append("kp_pc_move")
        # 去重保序
        out: list[str] = []
        for x in reasons:
            if x not in out:
                out.append(x)
    except Exception:      # noqa: BLE001 - 候选判定失败按安静轮
        return []
    return out


def _candidate_from_rule(rule: dict, state=None, player_input: str = "",
                        kp_text: str = "") -> list[str]:
    """候选 = 移动候选（dest/pc_movement/object_pc）或请求侧语义特征。"""
    reasons = candidate_reasons(rule, state, player_input, kp_text)
    base = {"rule_request_dest", "rule_pc_movement", "put_passive",
            "put_passive_kp", "kp_pc_move"}
    if any(x in base for x in reasons):
        return reasons
    # 规则不确定 + 假设/多目的地/被动：允许单独触发。
    semantic = {"rule_uncertain", "hypothetical", "multi_destination"}
    if any(x in semantic for x in reasons) and _mf._STRONG_MOVE_RE.search(
            _text(player_input)):
        return reasons
    return []


# ============================================================
# 候选目的地（从已知地点+子地点给候选，不让模型自由编）
# ============================================================
def _bad_dest_name(name) -> bool:
    """字面否决：空 / 纯方位词 / 描述短语 / place 名判定不过。"""
    s = _text(name)
    if not s or s in GENERIC_DEST_WORDS:
        return True
    # 「账房立在干地」这类把动词/介词混进来的短语不是地名（候选侧剔除；
    # 门控仍以 B/location_authority 的字面表为准）。
    if "在" in s:
        return True
    try:
        return bool(_sg._place_name_reject(s))
    except Exception:      # noqa: BLE001 - 判定失败按不可用
        return True


def _dest_specificity(name) -> int:
    """地名粒度：点名房间/门 4 / 具体构件 3 / 建筑 2 / 区域底座 1 / 其他 0。

    只做字面后缀，用于候选**排序**（具体子地点优先），不用于门控否决。
    「门房」「棚门口」「更房」都排在同轮描述词（矮屋/小屋）前。
    """
    s = _text(name)
    if not s:
        return 0
    for word in ("门房", "棚门口", "棚门", "更房", "账房", "货垛"):
        if s.endswith(word):
            return 4
    for word in ("门口", "门边", "门前", "小屋", "矮屋", "堂屋", "里间",
                 "地窖", "二楼", "一楼", "三楼", "后院", "前院", "后墙",
                 "栈桥", "后巷", "巷子", "小院", "院子", "侧门", "后门",
                 "暗门", "房", "屋"):
        if s.endswith(word):
            return 3
    for word in ("仓库", "货栈", "茶馆", "旧宅", "灯塔", "宅", "馆", "塔",
                 "堂", "仓", "院"):
        if s.endswith(word):
            return 2
    for word in ("码头", "区", "街", "港", "巷", "道", "口"):
        if s.endswith(word):
            return 1
    return 0


# KP 原文里的地点性短语（只做字面尾巴；去掉「X的」前缀，避免把描述当名）。
_PLACE_TAIL_RE = re.compile(
    r"[\u4e00-\u9fa5]{0,6}(?:门房|棚门口|棚门|门口|更房|账房|小屋|矮屋|堂屋|"
    r"里间|地窖|阁楼|后院|前院|后墙|栈桥|走廊|仓库|货栈|码头|仓区|小院|"
    r"院子|灯塔|茶馆|旧宅|巷子|后巷|东街|西街|街口|巷口|货垛)")


def _trim_narrative_name(name) -> str:
    """叙事抽取的名称去掉前面的量词/介词/所有格，只留地点尾巴。

    「那点铃响往仓区」→ 仓区；「院角一间矮屋」→ 矮屋；「挂铜铃的小屋」→ 小屋。
    """
    s = _text(name)
    for sep in ("的", "往", "向", "朝", "到", "进", "入", "在", "从",
                "一间", "两间", "三间", "这座", "那座", "这点", "那点",
                "座", "个", "条", "片"):
        if sep in s:
            s = s.split(sep)[-1]
    return s.strip(" 的了在里内中，。；！？、“”「」『』")


_NARRATIVE_JUNK_CHARS = ("你", "我", "他", "她", "的", "了", "着", "是",
                         "就", "与", "和", "跟", "把", "被", "在", "从",
                         "往", "向", "朝", "到", "这", "那")


def _narrative_place_candidates(kp_text, known_places=None) -> list[str]:
    """从 KP 原文取地点性候选：已登记名逐字命中 + 字面地点尾巴。

    候选从原文/known/子地点取；只做字面抽取，不判该不该到达。具体子地点
    （门房/棚门口/更房/小屋）排在粗地名（仓区/码头）前。
    """
    text = _text(kp_text)
    out: list[str] = []
    if not text:
        return out

    def add(name):
        s = _trim_narrative_name(name)
        if len(s) < 2 or len(s) > 12 or s in GENERIC_DEST_WORDS:
            return
        if any(ch in s for ch in _NARRATIVE_JUNK_CHARS):
            return
        if s not in out:
            out.append(s)

    for entry in (known_places or []):
        name = _text((entry or {}).get("name")) if isinstance(entry, dict) \
            else _text(entry)
        if name and name in text and name not in out:
            out.append(name)
    for m in _PLACE_TAIL_RE.finditer(text):
        add(m.group(0))
    out.sort(key=lambda x: (-_dest_specificity(x), -len(x)))
    return out


def _registered_place_name(state, name) -> bool:
    """名字是否已登记为 place（候选侧允许已登记的描述性别名通过）。"""
    s = _text(name)
    if not s:
        return False
    try:
        return bool(_sg._exact_granular(state, s) or _sg._exact_place(state, s))
    except Exception:      # noqa: BLE001 - 判定失败按未登记
        return False


_PERSON_ONLY_RE = re.compile(r"他|她|那人|的人|人影|对方|来人")


def _person_only_mention(state, kp_text, name) -> bool:
    """地名只在**别人所在**的句子里出现（无 PC 主语）→ True（候选降权）。

    「押车的人正站在货栈侧门口」不是主角到达；不能因为该地点在本轮 KP 出现
    一次，就把「货栈侧门口」排到候选最前。只做字面：含他/她/那人/的人/人影
    且同句无你/我 → 视为别人位置。
    """
    text = _without_quoted(kp_text)
    nm = _text(name)
    if not text or not nm:
        return False
    sents = [s for s in re.split(r"[。！？\n]+", text) if nm in s]
    if not sents:
        return False
    for sent in sents:
        if re.search(r"[你我]", sent):
            return False
        if _PERSON_ONLY_RE.search(sent):
            return True
    return False


def _build_candidate_destinations(state, known_places, current_place="",
                                  request_target="", player_input: str = "",
                                  kp_text: str = "") -> list[str]:
    """候选目的地：叙事具体地点 → 本轮新登记地点 → 请求 → current → 其余。

    候选只从**原文/已知地点+子地点**（+本轮请求目标）给，不让模型自由编；
    候选外的新地名仍可按叙事证据照填（prompt 规则）。截断 ``MAX_CANDIDATES``；
    人物名/纯方位词/坏名剔除。候选**按粒度排序**，有明确门房/棚门口/更房名
    时排在最前，避免模型顺手拿请求里的上位地名（码头）或已登记的
    「七号仓库门口」。
    """
    out: list[str] = []

    def add(name, allow_registered: bool = False):
        s = _text(name).strip(" \t\r\n，。；！？,;!?\"'“”‘’「」『』")
        if "的" in s:
            s = s.split("的")[-1]
        s = s.strip(" 的了在里内中")
        if not s or s in out:
            return
        if _bad_dest_name(s) and not (allow_registered
                                      and _registered_place_name(state, s)):
            return
        try:
            if state is not None and _is_person_name(state, s):
                return
        except Exception:      # noqa: BLE001 - 判定失败按可用候选
            pass
        out.append(s)

    known_list: list[dict] = []
    for entry in (known_places or []):
        if isinstance(entry, dict):
            known_list.append(entry)
        else:
            known_list.append({"name": _text(entry), "parent": "",
                               "subplaces": [], "created_round": 0})
    kp = _text(kp_text)
    # 具体登记名：粒度 4（门房/更房）→ 3（棚门口/小屋…），同粒度优先
    # 「KP 里点到名」的，再按本轮新登记（created_round）与名字长度。
    spec_known = [e for e in known_list
                  if _text(e.get("name"))
                  and _dest_specificity(e.get("name")) >= 3
                  and not _person_only_mention(state, kp,
                                               e.get("name"))]
    spec_known.sort(key=lambda e: (
        -_dest_specificity(e.get("name")),
        0 if _text(e.get("name")) in kp else 1,
        -_round_of(e.get("created_round")),
        -len(_text(e.get("name")))))
    for e in spec_known[:8]:
        add(e.get("name"), allow_registered=True)
    add(request_target)
    add(current_place)
    for sfx in APPROACH_SUFFIXES:
        cur = _text(current_place)
        if cur.endswith(sfx) and len(cur) > len(sfx):
            add(cur[:-len(sfx)])
            break
    for name in _narrative_place_candidates(kp, known_list):
        if not _person_only_mention(state, kp, name):
            add(name)
    for entry in known_list:
        name = entry.get("name")
        if _person_only_mention(state, kp, name):
            continue
        add(name, allow_registered=True)
        add(entry.get("parent"))
        for child in entry.get("subplaces") or []:
            add(child, allow_registered=True)
    # 门口类地点的基名（七号仓库门口 → 七号仓库）也进候选。
    for entry in known_list:
        name = _text(entry.get("name"))
        for sfx in APPROACH_SUFFIXES:
            if name.endswith(sfx) and len(name) > len(sfx):
                add(name[:-len(sfx)])
                break
    return out[:MAX_CANDIDATES]



# ============================================================
# 整段 KP 原文（不切句、不剥引号）
# ============================================================
def _truncate_kp(text: str, limit: int) -> str:
    """超长按段落保留首尾；不切句、不改写正文，中间只插 ``TRUNC_MARK``。

    段界只认空行（单换行视为同段内换行）；首段先占一半预算、末段补齐，
    余量再向中间交替扩。整段放不下时退化为字符窗（仍保首尾）。
    输出长度不超过 ``limit``，段落顺序与原文一致。
    """
    if len(text) <= limit:
        return text
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paras) <= 1:
        paras = [p.strip() for p in text.splitlines() if p.strip()]
    if len(paras) <= 1:
        budget = max(0, limit - len(TRUNC_MARK))
        head = budget // 2
        tail = budget - head
        return text[:head] + TRUNC_MARK + (text[-tail:] if tail else "")
    budget = max(0, limit - len(TRUNC_MARK))
    head: list[str] = []
    tail: list[str] = []
    used = 0
    i, j = 0, len(paras) - 1
    half = budget // 2
    while i <= j and used + len(paras[i]) + 1 <= half:
        head.append(paras[i])
        used += len(paras[i]) + 1
        i += 1
    while i <= j and used + len(paras[j]) + 1 <= budget:
        tail.insert(0, paras[j])
        used += len(paras[j]) + 1
        j -= 1
    turn = 0
    while i <= j:
        if turn % 2 == 0:
            if used + len(paras[i]) + 1 > budget:
                break
            head.append(paras[i])
            used += len(paras[i]) + 1
            i += 1
        else:
            if used + len(paras[j]) + 1 > budget:
                break
            tail.insert(0, paras[j])
            used += len(paras[j]) + 1
            j -= 1
        turn += 1
    if not head and not tail:
        budget = max(0, limit - len(TRUNC_MARK))
        head_txt = text[:budget // 2]
        tail_txt = text[-(budget - budget // 2):]
        return head_txt + TRUNC_MARK + (tail_txt or "")
    if not head:
        return TRUNC_MARK + "\n" + "\n".join(tail)
    if not tail:
        return "\n".join(head) + "\n" + TRUNC_MARK
    return "\n".join(head) + "\n" + TRUNC_MARK + "\n" + "\n".join(tail)


def select_narrative(kp_text) -> str:
    """返回**整段 KP 原文**：不切句、不剥引号、不改写；超长才按段落截断。

    1–3 句打分挑选会漏掉失败句、把选中句落在对白内，都是切句造成的盲区；
    改用整段原文。截断失败回退原文（有序度）。
    """
    try:
        text = _text(kp_text)
        if not text:
            return ""
        return _truncate_kp(text, MAX_KP_CHARS)
    except Exception:      # noqa: BLE001 - 截断异常回退原文
        return _text(kp_text)


# ============================================================
# LLM 调用 / 解析
# ============================================================
def _format_known_places(known_places) -> str:
    """已知地点 → ``名（父：X；子：Y、Z）``（兼容旧 list[str]）。"""
    parts: list[str] = []
    for entry in (known_places or []):
        if isinstance(entry, dict):
            name = _text(entry.get("name"))
            parent = _text(entry.get("parent"))
            subs = [_text(x) for x in (entry.get("subplaces") or []) if _text(x)]
        else:
            name, parent, subs = _text(entry), "", []
        if not name:
            continue
        bits: list[str] = []
        if parent:
            bits.append(f"父：{parent}")
        if subs:
            bits.append("子：" + "、".join(subs))
        parts.append(name + (f"（{'；'.join(bits)}）" if bits else ""))
    return "、".join(parts) or "（无）"


def build_messages(current_place: str, known_places, player_request: str,
                   narrative, candidate_destinations=None) -> list[dict]:
    known = _format_known_places(known_places)
    cand = "、".join([_text(x) for x in (candidate_destinations or [])
                      if _text(x)]) or "（无；候选外新地名须叙事写到到达）"
    if isinstance(narrative, (list, tuple)):
        # 兼容旧调用：列表只按原文顺序拼接，不再打分/筛选。
        narrative = "\n".join([_text(x) for x in narrative if _text(x)])
    user = (f"当前地点（可能已过时，仅参考，不能用来否定移动）："
            f"{_text(current_place) or '（未知）'}\n"
            f"已知地点（父/子）：{known}\n"
            f"候选目的地：{cand}\n"
            f"玩家请求（只是意图，不是证据）：{_clip(player_request)}\n"
            f"叙事（完整 KP 原文，引号内为对白）：\n{_text(narrative)}")
    return [{"role": "system", "content": active_prompt()},
            {"role": "user", "content": user}]


def parse_output(text: str) -> dict:
    """返回 ``{json_ok, schema_ok, obj, parse_error}``（与探针同口径）。

    帧字段为 ``from_scene / to_scene / passage{type,owner_scene} /
    crossed_scene_boundary``；``from_scene`` / ``to_scene`` 允许 null
    （无位移/无到达），``passage.type`` 必须是枚举，``owner_scene`` 允许 null。
    ``parent_change`` / ``subplace_change`` 是**可选**兼容字段（旧 schema
    仍能解析，由 gate 按场景对派生，不要求 LLM 输出）。
    ``LOC_DERIVE_BOUNDARY=1`` 时只要求 5 字段（``DERIVED_KEYS``），
    boundary/movement_type 由程序补，不校验也不要求（缺省 0 = 旧 10 字段，
    逐项不变）。
    """
    out = {"json_ok": False, "schema_ok": False, "obj": None, "parse_error": ""}
    blob = extract_json_object(text or "")
    if blob is None:
        out["parse_error"] = "no_json_object"
        return out
    try:
        obj = json.loads(blob)
    except Exception as e:      # noqa: BLE001
        out["parse_error"] = f"json_error:{type(e).__name__}"
        return out
    out["json_ok"] = True
    if not isinstance(obj, dict):
        out["parse_error"] = "not_object"
        return out
    derive = boundary_derive_enabled()
    container_mode = bool(derive and container_field_enabled())
    if derive:
        required = DERIVED_KEYS6 if container_mode else DERIVED_KEYS
    else:
        required = REQUIRED_KEYS
    missing = [k for k in required if k not in obj]
    if missing:
        out["parse_error"] = "missing:" + ",".join(missing)
        return out
    # 可选 place_type：缺省/空/null → unknown；给了必须是枚举字符串；
    # 非法 → parse_error（不伪造、不猜 room）。
    if "place_type" not in obj or obj.get("place_type") is None:
        obj["place_type"] = "unknown"
    else:
        raw_pt = obj.get("place_type")
        if not isinstance(raw_pt, str):
            out["parse_error"] = "type:place_type"
            return out
        pt_norm = raw_pt.strip().lower()
        if not pt_norm:
            obj["place_type"] = "unknown"
        elif pt_norm not in PLACE_TYPE_ENUM:
            out["parse_error"] = "enum:place_type"
            return out
        else:
            obj["place_type"] = pt_norm
    if not isinstance(obj.get("is_pc_movement"), bool):
        out["parse_error"] = "type:is_pc_movement"
        return out
    if derive:
        # 5/6 字段模式：只校验 LLM 自己给的字段（boundary/movement_type 由程序
        # 按树补，不要求；LLM 多给了也不采信）。
        if str(obj.get("result", "")).lower() not in RESULT_ENUM:
            out["parse_error"] = "enum:result"
            return out
        dest = obj.get("destination")
        if dest is not None and not isinstance(dest, str):
            out["parse_error"] = "type:destination"
            return out
        if container_mode:
            # 第 6 字段：允许 null（不在任何已登记地点内部）或字符串。
            cval = obj.get(CONTAINER_KEY)
            if cval is not None and not isinstance(cval, str):
                out["parse_error"] = "type:container"
                return out
        if not isinstance(obj.get("evidence"), str):
            out["parse_error"] = "type:evidence"
            return out
        conf = obj.get("confidence")
        if not isinstance(conf, (int, float)) or isinstance(conf, bool):
            out["parse_error"] = "type:confidence"
            return out
        out["obj"] = obj
        out["schema_ok"] = True
        return out
    # 场景名允许 null（无位移/无到达），但给了就必须是字符串。
    for key in ("from_scene", "to_scene"):
        val = obj.get(key)
        if val is not None and not isinstance(val, str):
            out["parse_error"] = f"type:{key}"
            return out
    passage = obj.get("passage")
    # 容错：LLM 偶尔把 passage 写成裸字符串（"door"）→ 归一成对象；仍查枚举。
    if isinstance(passage, str):
        passage = {"type": passage, "owner_scene": None}
        obj["passage"] = passage
    if not isinstance(passage, dict):
        out["parse_error"] = "type:passage"
        return out
    pt = str(passage.get("type") or "").lower()
    if pt not in PASSAGE_TYPES:
        out["parse_error"] = "enum:passage.type"
        return out
    owner = passage.get("owner_scene")
    if owner is not None and not isinstance(owner, str):
        out["parse_error"] = "type:passage.owner_scene"
        return out
    if not isinstance(obj.get("crossed_scene_boundary"), bool):
        out["parse_error"] = "type:crossed_scene_boundary"
        return out
    # 兼容旧 schema：给了 parent_change / subplace_change 就必须是布尔。
    for key in ("parent_change", "subplace_change"):
        if key in obj and not isinstance(obj.get(key), bool):
            out["parse_error"] = f"type:{key}"
            return out
    if str(obj.get("movement_type", "")).lower() not in MT_ENUM:
        out["parse_error"] = "enum:movement_type"
        return out
    if str(obj.get("result", "")).lower() not in RESULT_ENUM:
        out["parse_error"] = "enum:result"
        return out
    dest = obj.get("destination")
    if dest is not None and not isinstance(dest, str):
        out["parse_error"] = "type:destination"
        return out
    if not isinstance(obj.get("evidence"), str):
        out["parse_error"] = "type:evidence"
        return out
    conf = obj.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool):
        out["parse_error"] = "type:confidence"
        return out
    out["obj"] = obj
    out["schema_ok"] = True
    return out


# ============================================================
# 按树补 boundary 字段
# ============================================================
_TREE_CHAIN_MAX = 12
_PASSAGE_STAIR_RE = re.compile(r"楼梯|石阶|台阶|木梯|铁梯|梯子|梯口")
_PASSAGE_GAP_RE = re.compile(r"巷口|夹道|缺口|岔口|缝隙")
_PASSAGE_PATH_RE = re.compile(r"栈桥|小路|走廊|过道|通道")
_PASSAGE_DOOR_RE = re.compile(r"大门|后门|正门|侧门|暗门|门槛|门框|推门|进门|"
                              r"出门|跨过门槛|门")


def _tree_chain(state, name) -> tuple:
    """名字 → ``(节点 id, 从本节点到根的 id 链)``；未登记 → ``("", [])``。"""
    s = _text(name)
    if not s:
        return "", []
    pid = ""
    try:
        hit = (_sg._exact_granular(state, s) or _sg._exact_place(state, s)
               or _sg._suffix_place(state, s))
        pid = _text((hit or {}).get("id"))
    except Exception:      # noqa: BLE001 - 只读防呆
        pid = ""
    if not pid:
        return "", []
    chain = [pid]
    cur = pid
    for _ in range(_TREE_CHAIN_MAX):
        try:
            pname = _text(_sg._place_name(state, cur))
            pname = _text(_sg.place_parent_name(state, pname)) if pname else ""
        except Exception:      # noqa: BLE001 - 只读防呆
            pname = ""
        if not pname:
            break
        try:
            hit = _sg._exact_granular(state, pname) or _sg._exact_place(state, pname)
            nid = _text((hit or {}).get("id"))
        except Exception:      # noqa: BLE001
            nid = ""
        if not nid or nid in chain:
            break
        chain.append(nid)
        cur = nid
    return pid, chain


def tree_relation(state, from_name, dest_name) -> str:
    """dest 相对 from：``same / ancestor / descendant / other / unknown``。

    ancestor = dest 是 from 的祖先；descendant = dest 是 from 的后代；
    unknown = 至少一端未登记（判不出树路径）。
    """
    a_id, a_chain = _tree_chain(state, from_name)
    b_id, b_chain = _tree_chain(state, dest_name)
    if not a_id or not b_id:
        return "unknown"
    if a_id == b_id:
        return "same"
    if b_id in a_chain:
        return "ancestor"
    if a_id in b_chain:
        return "descendant"
    return "other"


def _container_path_relation(state, container, from_name, dest_name) -> tuple:
    """container 参与路径拼接后的 dest-vs-from 结构关系；返回 ``(used, rel)``。

    ``used=False`` = container 为空/解析不到/目的地**已登记** → 调用方走原树
    比较。已登记节点的路径由树唯一确定，container 不改写它（否则「七号仓库
    在雾港码头里面」这类答法会把「码头→仓库」误判成同场景不写）；
    ``used=True``（目的地未登记）时目的地路径按 ``container/destination`` 拼：
    · 当前节点 = container 或 container 的祖先 → ``descendant``（同枝）；
    · 否则与 container 同层/无关 → ``other``（跨场景）；
    rel 语义同 ``tree_relation``（same/ancestor/descendant/other/unknown）。
    """
    cname = _text(container)
    if not cname:
        return False, ""
    cid, _cchain = _tree_chain(state, cname)
    if not cid:
        return False, ""
    did, _dchain = _tree_chain(state, dest_name)
    if did:
        # 目的地已登记：树上路径唯一，container 不参与（只在「新节点挂父」用）。
        return False, ""
    fid, fchain = _tree_chain(state, from_name)
    if not fid:
        return True, "unknown"
    # destination 路径 = container/destination：from = container 或其祖先 →
    # 目的地是 from 的后代（同枝）；否则异枝。
    if fid == cid or cid in fchain:
        return True, "descendant"
    return True, "other"


def infer_passage(narrative, dest, to_scene) -> dict:
    """通道推断：``{type, owner_scene}``；没有通道 → ``none``（通道属 to_scene）。"""
    text = _text(narrative) + " " + _text(dest)
    if _PASSAGE_STAIR_RE.search(text):
        t = "stair"
    elif _PASSAGE_GAP_RE.search(text):
        t = "gap"
    elif _PASSAGE_PATH_RE.search(text):
        t = "path"
    elif _PASSAGE_DOOR_RE.search(text):
        t = "door"
    else:
        t = "none"
    owner = _text(to_scene) if t != "none" else ""
    return {"type": t, "owner_scene": owner or None}


def derive_boundary_fields(state, pred, current_place, narrative="",
                           request_target="") -> dict:
    """把 5 字段 pred 补成 gate 可用的完整帧（纯函数式：返回新 dict）。

    · ``from_scene`` = 当前 clock 地点；
    · ``to_scene`` = destination；destination 在树上与 from 同枝（自身/祖先/
      后代）或同等 → ``from_scene``（同树 = 不换场景）；
    · ``crossed_scene_boundary`` = destination 不是 from 的自身/祖先/后代
      （且 PC 本轮有位移）；无位移/无目的地 → false；
    · ``container``（第 6 字段，LOC_CONTAINER_FIELD=1 时）：参与目的地路径
      拼接（``container/destination``）后再与当前节点路径比较；
    · ``passage`` = 通道字面（door/stair/gap/path），没有 → none；
    · ``movement_type`` = 程序按上面三项补（LLM 不再输出该字段）。
    """
    out = dict(pred) if isinstance(pred, dict) else {}
    from_s = _text(current_place)
    dest = out.get("destination")
    dest_s = _text(dest) if isinstance(dest, str) else ""
    container = _text(out.get(CONTAINER_KEY)) if container_field_enabled() else ""
    is_mv = out.get("is_pc_movement") is True
    same_branch = False
    relation = "no_movement"
    used_container = False
    if not from_s or not dest_s or not is_mv:
        to_s = from_s or dest_s
        crossed = False
    else:
        try:
            if _same_scene(state, from_s, dest_s):
                same_branch = True
        except Exception:      # noqa: BLE001 - 只读防呆
            same_branch = False
        if not same_branch:
            # 字面同枝：destination 是 from 的「父名+子地点头尾」（七号仓库门口 /
            # 仓库后墙 / 一楼），或反过来——附属地点不是独立场景，归同一枝。
            try:
                if _sg._strict_subplace_of(from_s, dest_s):
                    same_branch, relation = True, "descendant"
                elif _sg._strict_subplace_of(dest_s, from_s):
                    same_branch, relation = True, "ancestor"
            except Exception:      # noqa: BLE001 - 只读防呆
                pass
        if not same_branch:
            # 第 6 字段：container 先参与路径拼接；解析不到 / 判出 unknown →
            # 回落到原树比较（不因 container 字段本身把判定改坏）。
            used = False
            if container:
                try:
                    used, crel = _container_path_relation(
                        state, container, from_s, dest_s)
                except Exception:      # noqa: BLE001 - 只读防呆
                    used, crel = False, ""
                if used and crel and crel != "unknown":
                    relation = crel
                    same_branch = crel in ("same", "ancestor", "descendant")
                    used_container = True
                else:
                    used = False
            if not used:
                try:
                    relation = tree_relation(state, from_s, dest_s)
                except Exception:      # noqa: BLE001 - 只读防呆
                    relation = "unknown"
                same_branch = relation in ("same", "ancestor", "descendant")
        to_s = from_s if same_branch else dest_s
        crossed = not same_branch
    if not is_mv:
        mt = "none"
    elif str(out.get("result", "")).lower() == "fail":
        mt = "transit"
    elif crossed:
        mt = "arrive"
    else:
        mt = "none"
    passage = infer_passage(narrative, dest_s, to_s)
    out["from_scene"] = from_s or None
    out["to_scene"] = to_s or None
    out["crossed_scene_boundary"] = bool(crossed)
    if container:
        out[CONTAINER_KEY] = container
    out["passage"] = passage
    out["movement_type"] = mt
    out["boundary_derived"] = True
    out["tree_relation"] = relation
    out["container_used"] = bool(used_container)
    out["derive_target"] = _text(request_target)
    return out


async def _call_llm(llm, messages: list[dict]) -> str:
    raw = ""
    async for ev in llm.stream_chat(messages, None,
                                    temperature=AI_TEMPERATURE,
                                    max_tokens=AI_MAX_TOKENS,
                                    allow_empty=True):
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "delta":
            raw += str(ev.get("text") or "")
        elif ev.get("type") == "stream_reset":
            raw = ""
    return raw


def _usage_snapshot() -> dict:
    try:
        from engine import llm_client as _lc
        return dict(_lc.usage())
    except Exception:      # noqa: BLE001 - 计量不可得按空
        return {}


def _usage_delta(before: dict, after: dict) -> dict:
    keys = ("calls", "in", "out", "total", "cache_hit")
    return {k: int(after.get(k, 0) or 0) - int(before.get(k, 0) or 0)
            for k in keys}


def cost_cny(usage: dict) -> float:
    if not isinstance(usage, dict):
        return 0.0
    hit = int(usage.get("cache_hit", 0) or 0)
    total_in = int(usage.get("in", 0) or 0)
    out = int(usage.get("out", 0) or 0)
    miss = max(0, total_in - hit)
    return round(miss * PRICE_IN_MISS / 1e6 + hit * PRICE_IN_HIT / 1e6
                 + out * PRICE_OUT / 1e6, 8)


# ============================================================
# 门控
# ============================================================
def _is_person_name(state, name: str) -> bool:
    name = _text(name)
    if not name:
        return False
    try:
        hit = _la.resolve_mention_entity(state, name)
    except Exception:      # noqa: BLE001
        hit = None
    if isinstance(hit, dict) and _text(hit.get("type")) in ("pc", "npc"):
        return True
    try:
        pc_name = _sg._entity_name(_sg._pc_entity(state))
    except Exception:      # noqa: BLE001
        pc_name = ""
    if pc_name and name == pc_name:
        return True
    try:
        return name in set(_sg._npc_names(state))
    except Exception:      # noqa: BLE001
        return False


# 位置短语尾巴：只在目的地是「某处旁边/附近/里面」时，才回落到已登记地点。
_LOCATIVE_TAIL_RE = re.compile(
    r"(?:旁|边上|边|附近|一带|周围|四周|处|里|内|外|脚下|门口|门边|门前|"
    r"侧面|根下|尽头|门房|堂屋|后院|后墙)$")


def _known_place_fallback(state, text: str) -> str:
    """文本里含已登记 place 全名/末二字 → 返回该 place 名（只读）。"""
    s = _text(text)
    if not s:
        return ""
    best = ""
    try:
        rows = _sg._place_entities(state)
    except Exception:      # noqa: BLE001
        rows = []
    for row in rows:
        name = _text((row or {}).get("name"))
        if not name:
            continue
        if (name in s or (len(name) >= 2 and name[-2:] in s)) \
                and len(name) > len(best):
            best = name
    return best


def destination_gate(state, dest, current_place: str = "") -> tuple[str, bool, str]:
    """destination 是否可解析/可建；返回 ``(canonical, ok, reason)``。只读。

    ``dest is None`` → ``no_destination``（允许、不写、记 suspect）；纯方位词
    （门口/屋里/出门）不当地名；current 相同不再是硬否决（current 只参考）；
    仅「位置短语回落到 current」这一种弱解析仍拒绝。
    """
    if dest is None:
        return "", False, "no_destination"
    raw = _text(dest)
    if not raw or raw.lower() in ("null", "none", "无", "未知"):
        return "", False, "no_destination"
    raw = re.sub(r"^(?:在|到|去|回到|进入|走进)", "", raw)
    raw = raw.strip(" \t\r\n，。；！？,;!?\"'“”‘’「」『』")
    if not raw:
        return "", False, "no_destination"
    # 目的地与请求侧同一份归一——去掉
    # 动作/宾语，只留地点短语（「柜台前要一壶茶」→「柜台前」）；切不出 →
    # 原样交给下面的字面判定（动作短语会被 action_phrase 拒绝，不建 Place）。
    try:
        _norm_dest = _sg.normalize_destination(raw)
    except Exception:      # noqa: BLE001 - 归一出错按原字面判
        _norm_dest = ""
    if _norm_dest:
        raw = _norm_dest
    if raw in GENERIC_DEST_WORDS:
        # 「门口/屋里/干地」单独出现不当地名；先看是否**恰好**是已登记
        # place 名（如某些世界真把「门口」登记成节点），再拒绝。
        try:
            exact = _sg._exact_place(state, raw)
        except Exception:      # noqa: BLE001
            exact = {}
        if not exact:
            return raw, False, "generic_dest"
    if _is_person_name(state, raw):
        return raw, False, "person_name"
    # 请求字面 = 已登记父地点 + 子地点尾巴
    # （栈桥尽头/栈桥口…）时，**保留子地点字面**，不被 entity_scan 的父别名
    # 吞成父地点（父地点与子不同 → 不能 same_place no-op）。
    try:
        _sub_hit = _sg._subplace_of_registered(state, raw)
    except Exception:      # noqa: BLE001 - 只读防呆
        _sub_hit = {}
    if _sub_hit:
        try:
            _sub_rej = _sg._place_name_reject(raw, allow_approach=True,
                                             state=state)
        except Exception:      # noqa: BLE001
            _sub_rej = ""
        if not _sub_rej:
            return raw, True, "subplace_registered"
    # 已登记名**先精确命中**（含「挂铜铃的小屋」这类带「的」的登记名）；
    # 否则 resolve_target 的 _clean_phrase 会切掉「的」→「小屋」，再按后缀
    # 最长的「塔下面那间小屋」回退，写错目的地。
    try:
        exact_hit = _sg._exact_place(state, raw)
    except Exception:      # noqa: BLE001 - 只读防呆
        exact_hit = {}
    exact_name = _text((exact_hit or {}).get("name"))
    if exact_name:
        return exact_name, True, "known_place"
    try:
        canonical = _sg.resolve_target(state, raw, raw)
    except Exception:      # noqa: BLE001 - 解析失败按原字面判
        canonical = raw
    canonical = _text(canonical) or raw
    # 「别名不回落父」：resolve_target 若把
    # 「父名 + 子地点尾巴/门后缀」（仓库门口/旧宅后门）归一成父名，保留子地点
    # 字面（粒度不降级）；只有字面本身也过不了地名判定时才接受回落。
    if canonical and canonical != raw:
        try:
            keep_child = bool(_sg._strict_subplace_of(canonical, raw)) and not bool(
                _sg._place_name_reject(raw, allow_approach=True, state=state))
        except Exception:      # noqa: BLE001 - 只读防呆
            keep_child = False
        if keep_child:
            return raw, True, "subplace_literal"

    # 同地别名归一（只做字面）。
    # 修饰（海边/七号/观潮）与门后缀（门口/门/门前）去掉后与 current 同核
    # → same_as_current_alias（调用方 no-op）；与其它 place 同核 → alias_place
    # （复用已登记名，不建同义节点）。门粒度不同（七号仓库 vs 仓库门口）不归一。
    try:
        alias = _sg.same_place_alias(state, raw, current_place)
    except Exception:          # noqa: BLE001 - 归一失败按原字面判
        alias = {}
    if alias:
        if bool(alias.get("same_as_current")):
            return _text(current_place), True, "same_as_current_alias"
        alias_name = _text(alias.get("canonical"))
        if alias_name:
            # 别名落到**父级**而字面是更具体的子地点 → 不回落父。
            try:
                keep_child = bool(_sg._strict_subplace_of(alias_name, raw)) \
                    and not bool(_sg._place_name_reject(
                        raw, allow_approach=True, state=state))
            except Exception:      # noqa: BLE001 - 只读防呆
                keep_child = False
            if not keep_child:
                return alias_name, True, "alias_place"
    if _is_person_name(state, canonical):
        return canonical, False, "person_name"
    try:
        reason = _sg._place_name_reject(canonical, allow_approach=True,
                                        state=state)
    except Exception:      # noqa: BLE001
        reason = _la.place_name_reject_reason(canonical)
    if reason:
        # 位置短语（码头货垛旁/仓库的门房）→ 回落到文本里出现的已登记 place；
        # 专名（码头西口）不回落，按可建地名处理。
        if _LOCATIVE_TAIL_RE.search(raw) or _LOCATIVE_TAIL_RE.search(canonical):
            fallback = _known_place_fallback(state, raw) \
                or _known_place_fallback(state, canonical)
            if fallback:
                # 弱解析落到 current（可能已错的旧值）→ 不算可验证目的地。
                if _text(current_place) and fallback == _text(current_place):
                    return fallback, False, "same_place_fallback"
                # 回落目标是字面的父级（仓库门口→仓库）→ 不回落。
                try:
                    keep_child = bool(_sg._strict_subplace_of(fallback, raw)) \
                        and not bool(_sg._place_name_reject(
                            raw, allow_approach=True, state=state))
                except Exception:      # noqa: BLE001 - 只读防呆
                    keep_child = False
                if keep_child:
                    return raw, True, "subplace_literal"
                return fallback, True, "known_place_fallback"
        return canonical, False, f"reject:{reason}"
    try:
        hit = _la.resolve_mention_entity(state, canonical)
    except Exception:      # noqa: BLE001
        hit = None
    if isinstance(hit, dict) and _text(hit.get("type")) == "place":
        return canonical, True, "known_place"
    # current 只参考：目的地与 current 相同不再自动判「未动」。
    if _text(current_place) and canonical == _text(current_place):
        return canonical, True, "same_as_current"
    return canonical, True, "buildable"


def _without_quoted(text: str) -> str:
    """去掉引号内对白（“…”/「…」/『…』），只留叙述。"""
    return _QUOTED_SPAN_RE.sub("", _text(text))


def _has_leave_direction(kp_text: str) -> bool:
    """正文（去引号）是否有**方向性**进入/离开线索；裸「绕过/走到」不算。"""
    s = _without_quoted(kp_text)
    return bool(_LEAVE_DIRECTION_RE.search(s) or _APPROACH_PLACE_RE.search(s))


def _same_current_no_leave(dest, current_place, kp_text,
                           movement_type: str = "") -> bool:
    """同 current 且正文无离开线索 → True（字面守卫，不判叙事语义）。

    · ``arrive``/``enter``：destination 地名核落在 current 里，且正文没有
      进入/离开**方向**线索 → 同一处、无净移动；有「往里走/爬出来/绕过货架
      走到门口」等线索 → 放行（如门口→仓库、地窖→门口）。
    · ``return``：同一守卫同样生效（return 净零不写）；只认方向线索，不认裸
      「走到半途」（半路折返，净位置未变）。
    · ``exit``：destination 与 current 字面相同 = 离开处当到达处（净零），
      不写（如茶馆门口→东街 的 exit 落点）。
    ``return`` 的 current 可能过时，正文有「走出/离开…再回来」时仍放行
    （如栈桥→门口）。
    """
    mt = _text(movement_type).lower()
    cur = _norm_ws(current_place)
    if not cur:
        return False
    if mt == "exit":
        return _norm_ws(dest) == cur
    if mt not in ("arrive", "enter", "return"):
        return False
    core = re.sub(r"(?:门口|门边|门前)$", "", _text(dest))
    core = _norm_ws(core)
    if not core or core not in cur:
        return False
    # 子地点与父不同 → 不是净零（栈桥尽头
    # vs 栈桥 / 七号仓库门口 vs 七号仓库），不能按 same_current 吞掉。
    try:
        if (_sg._strict_subplace_of(current_place, dest)
                or _sg._strict_subplace_of(dest, current_place)):
            return False
    except Exception:      # noqa: BLE001 - 判定失败按原守卫
        pass
    return not _has_leave_direction(kp_text)


def _verbatim(evidence: str, kp_text: str, narrative) -> bool:
    """evidence 逐字校验（空白归一后子串）；优先整段原文，兼容旧的句子列表。"""
    ev = _norm_ws(evidence)
    if not ev or len(ev) > MAX_EVIDENCE_CHARS:
        return False
    if ev in _norm_ws(kp_text):
        return True
    if isinstance(narrative, str):
        return ev in _norm_ws(narrative)
    return any(ev in _norm_ws(s) for s in (narrative or []))


def _door_like(name) -> bool:
    """目的地是否是门口/门边/门前（字面）。"""
    s = _text(name)
    return bool(s) and any(s.endswith(sfx) for sfx in APPROACH_SUFFIXES)


def _passage_norm(raw) -> dict:
    """passage 归一：``{type, owner_scene}``；缺失/坏 type 按 none（有序度）。"""
    if not isinstance(raw, dict):
        return {"type": "none", "owner_scene": ""}
    t = _text(raw.get("type")).lower() or "none"
    if t not in PASSAGE_TYPES:
        t = "none"
    return {"type": t, "owner_scene": _text(raw.get("owner_scene"))}


def _passage_scene_name(name, passage) -> str:
    """通道词不是场景名：to_scene 是通道词且有 owner_scene → 归 owner_scene。"""
    s = _text(name)
    if not s:
        return ""
    owner = _text((passage or {}).get("owner_scene"))
    if s in PASSAGE_SCENE_WORDS and owner:
        return owner
    return s


def _boundary_fields(pred: dict, current_place, dest) -> tuple:
    """帧字段 ``(from_scene, to_scene, passage, crossed, source)``。

    帧给了就用帧（LLM 的语义判断）；没给（旧 schema / 单测直接构造 pred）→
    按 ``movement_type`` 与 current/destination 派生，行为尽量不变（开关法：
    缺省不改旧判）。
    · 旧派生 crossed：movement_type ∈ {arrive, enter, return, exit} → true。
    · 旧派生 from：current；to：destination（没有到达 → 同 from，即 no-op）。
    """
    pred = pred if isinstance(pred, dict) else {}
    from_raw = pred.get("from_scene")
    to_raw = pred.get("to_scene")
    crossed_raw = pred.get("crossed_scene_boundary")
    passage = _passage_norm(pred.get("passage"))
    mt = str(pred.get("movement_type") or "").lower()
    crossed_d = bool(mt in ARRIVAL_TYPES or mt == "exit")
    crossed = crossed_raw if isinstance(crossed_raw, bool) else crossed_d
    from_s = _text(from_raw) or _text(current_place)
    to_s = _text(to_raw)
    if not to_s:
        to_s = _text(dest) if crossed else from_s
    if isinstance(from_raw, str) and _text(from_raw) \
            and isinstance(to_raw, str) and _text(to_raw) \
            and isinstance(crossed_raw, bool):
        source = "frame"
    elif isinstance(crossed_raw, bool) or _text(from_raw) or _text(to_raw):
        source = "frame_partial"
    else:
        source = "derived"
    return from_s, to_s, passage, bool(crossed), source


def _same_scene(state, a, b) -> bool:
    """两场景名是否同一场景（字面相等 / 同地别名同核同粒度）。"""
    na, nb = _norm_ws(a), _norm_ws(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    try:
        info = _sg.same_place_alias(state, _text(b), _text(a))
        return bool(info.get("same_as_current"))
    except Exception:      # noqa: BLE001 - 只读防呆
        return False


def _passage_like(name) -> bool:
    """名字是否是通道构件本身（窄楼梯/木楼梯/石阶/门板…）——不是场景。"""
    s = _text(name)
    if not s:
        return False
    if s in PASSAGE_SCENE_WORDS:
        return True
    return any(s.endswith(x) for x in PASSAGE_NAME_SUFFIXES)


def _safe_parent_name(state, name) -> str:
    """只读父场景名；异常按无父（有序度）。"""
    try:
        return _text(_sg.place_parent_name(state, name))
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""


def _safe_registered_place(state, name) -> bool:
    """只读：名字是否是**已登记** Place（精确名/精确粒度）；异常按否。"""
    s = _text(name)
    if not s:
        return False
    try:
        return bool(_sg._exact_granular(state, s) or _sg._exact_place(state, s))
    except Exception:      # noqa: BLE001 - 只读防呆
        return False


def _more_specific_scene(state, dest, scene) -> str:
    """目的地与 to_scene 取更具体的一个；不同族 → **归 to_scene**（owner_scene）。

    owner_scene 决定目的地属于哪个场景：目的地不是 to_scene 本身或其子地点
    （例如 LLM 把通道/别处写进 destination）→ 用 to_scene，不写通道节点。
    """
    a, b = _text(dest), _text(scene)
    if not a:
        return b
    if not b:
        return a
    if a == b:
        return a
    pa = pb = ""
    try:
        pa = _text(_sg.place_parent_name(state, a))
        pb = _text(_sg.place_parent_name(state, b))
    except Exception:      # noqa: BLE001 - 只读防呆
        pass
    if pa == b:
        return a            # a 是 b 的子地点 → 取更具体的 a
    if pb == a:
        return b            # b 是 a 的子地点 → 取更具体的 b
    if a.startswith(b) and len(a) > len(b):
        return a
    if b.startswith(a) and len(b) > len(a):
        return b
    # 子地点提示（货垛/门房/二楼/地窖…）优先于上位 to_scene；门口类不下沉。
    if a in getattr(_sg, "SUBPLACE_HINTS", ()) \
            and not _door_like(a) and not _passage_like(a):
        return a
    # 具体落点优先——destination 若是**已登记 Place**（货垛/门房/二楼），
    # 不被更粗的 to_scene（雾港码头/七号仓库）回落；通道构件除外（不是场景）。
    try:
        a_reg = bool(_sg._exact_granular(state, a) or _sg._exact_place(state, a))
    except Exception:      # noqa: BLE001 - 只读防呆
        a_reg = False
    if a_reg and not _passage_like(a):
        return a
    return b


def _dest_evidence_ok(kp_text, dest, evidence) -> bool:
    """目的地是否在本轮**到达证据**里逐字。

    复用 ``scene_graph.destination_in_evidence`` 同一份字面判定（evidence 句 →
    该句所在整句 → 含目的地且 PC 证据 ≥2 的句子）；判定异常按不否决（有序度）。
    """
    name = _text(dest)
    if not name:
        return False
    try:
        return bool(_sg.destination_in_evidence(
            kp_text, name, "", _text(evidence)))
    except Exception:      # noqa: BLE001 - 判定失败按不否决
        return True


_DEST_LITERAL_ALIASES = {"一楼": ("楼下", "一层"), "二楼": ("楼上", "二层"),
                         "三楼": ("楼上", "三层")}


def _dest_in_kp(kp_text, dest) -> bool:
    """目的地（或其去门后缀的基名）是否在本轮 KP 原文里逐字出现。

    threshold 落点（人停在门口）的补强口径：门口名常在**上一句**（「后门在堂屋
    北墙的边角上…你没有立刻出去」），到达证据句只有身体动作。这里只做字面，
    仍不许写 KP 里没出现过的地名。楼层另有「楼下/楼上」同一场景的字面写法
    （dest=一楼、KP 写「回到楼下」），按同一份字面别名认，不发明新名。
    """
    name = _text(dest)
    if not name:
        return False
    text = _norm_ws(_without_quoted(kp_text))
    if not text:
        return False
    if _norm_ws(name) in text:
        return True
    core = re.sub(r"(?:门口|门边|门前)$", "", name)
    if core and core != name and _norm_ws(core) in text:
        return True
    for alt in _DEST_LITERAL_ALIASES.get(name, ()):
        if _norm_ws(alt) in text:
            return True
    return False


def _dest_path_gate(state, pred: dict, current_place) -> dict:
    """``LOC_GATE_BY_DEST=1`` 的树路径判定（只读；开关关时**不被调用**）。

    把 ``pred.destination`` 解析到树上节点（复用 ``destination_gate`` 的解析器 /
    别名表 / 微地点词表），再与当前节点比路径：
    · 同一个节点（含同地别名归一）→ ``relation=same``（不写，保留 no-op 语义）；
    · 父子/兄弟/异枝 → ``ancestor`` / ``descendant`` / ``other``（都写）；
    · 解析不出（人物名/纯方位/通道构件/坏名）→ ``resolved=False``，调用方退回
      原 gate，并留 ``reason`` 供 trace ``gate_by_dest_unresolved``；
    · 目的地合法但未登记（可建新节点）→ ``relation=other`` + ``new_node=True``
      （新节点路径必不同于当前节点）。
    返回 ``{resolved, relation, raw, dest, dest_id, current, current_id,
    new_node, reason}``；全部字段可复算，不含写面动作。
    """
    pred = pred if isinstance(pred, dict) else {}
    out = {"resolved": False, "relation": "unknown", "raw": "",
           "dest": "", "dest_id": "", "current": _text(current_place),
           "current_id": "", "new_node": False, "reason": ""}
    raw = pred.get("destination")
    dest = _text(raw)
    out["raw"] = dest
    if not dest or dest.lower() in ("null", "none", "无", "未知"):
        out["reason"] = "no_destination"
        return out
    try:
        canonical, ok, why = destination_gate(state, raw, current_place)
    except Exception:      # noqa: BLE001 - 只读防呆
        canonical, ok, why = "", False, "resolve_error"
    out["dest"] = _text(canonical)
    out["reason"] = _text(why)
    if not ok:
        return out
    if why == "same_as_current_alias":
        out["resolved"] = True
        out["relation"] = "same"
        return out
    # 通道构件本身（窄楼梯/木楼梯/石阶/门板…）不是场景 → 解析不出（原 gate
    # 同样不写，退回后结果等价）。
    if _passage_like(canonical):
        out["reason"] = "passage_not_scene"
        return out
    cur_id, _cur_chain = _tree_chain(state, current_place)
    out["current_id"] = cur_id
    if not cur_id:
        # 当前节点不在树上 → 无法比路径，退回原判（不在 destination 侧造假）。
        out["reason"] = "current_unresolved"
        return out
    dest_id, _dest_chain = _tree_chain(state, canonical)
    if dest_id:
        out["resolved"] = True
        out["dest_id"] = dest_id
        try:
            out["relation"] = tree_relation(state, current_place, canonical)
        except Exception:      # noqa: BLE001 - 只读防呆
            out["relation"] = "unknown"
        return out
    # 名字已登记/别名命中但树里取不到 id（后缀解析不一致）→ 也退回原判。
    if why in ("known_place", "subplace_registered", "subplace_literal",
               "known_place_fallback", "alias_place"):
        out["reason"] = "dest_id_missing"
        return out
    # 合法但未登记：写入会建 1 个新节点，路径必不同于当前节点。
    out["resolved"] = True
    out["relation"] = "other"
    out["new_node"] = True
    return out


def evaluate_gate(state, pred: dict, kp_text: str, narrative,
                  current_place: str = "",
                  known_places=None,
                  player_input: str = "",
                  request_target: str = "") -> dict:
    """按门控算 would_write；纯读。子地点算移动，destination 允许 null。

    微地点（``request_target``/``destination``/请求方向短语）→ destination 归
    current/父、``microplace=true``、**不写**（不建新 place）；同 current 守卫
    对 return 也生效（净零不写），exit 落回 current 不写。
    """
    pred = pred if isinstance(pred, dict) else {}
    mt = str(pred.get("movement_type", "")).lower()
    result = str(pred.get("result", "")).lower()
    evidence = _text(pred.get("evidence"))
    ev_ok = bool(evidence) and _verbatim(evidence, kp_text, narrative)
    dest_raw = pred.get("destination")
    no_dest = (dest_raw is None or not _text(dest_raw)
               or _text(dest_raw).lower() in ("null", "none", "无", "未知"))
    canonical, dest_ok, dest_reason = destination_gate(
        state, dest_raw, current_place)
    # verifier 侧也用同一份归一认微位置
    # （LLM 若把目的地写成「柜台前要一壶茶」，归一后仍能命中柜台前 → 归
    # current/父、不写，而不是把整句当可建 Place）。
    try:
        _dest_norm = _sg.normalize_destination(dest_raw) \
            if _text(dest_raw) else ""
    except Exception:      # noqa: BLE001 - 归一出错只用原字面
        _dest_norm = _text(dest_raw)
    # 微地点：请求目标/目的地/请求方向短语/逐字证据任一命中；只在没有非微
    # 目的地时才用请求侧兜底（「往护墙那头挪」没有 MOVE_PATTERNS 动词）。
    req_target = _text(request_target)
    micro_src = req_target if _microplace_hit(req_target, state) else (
        _dest_norm if _microplace_hit(_dest_norm, state) else _text(dest_raw))
    micro_word = (_microplace_hit(req_target, state)
                  or _microplace_hit(_dest_norm, state)
                  or _microplace_hit(dest_raw, state))
    if not micro_word and not req_target:
        micro_word = _request_microplace(player_input)
        if micro_word:
            micro_src = micro_word
    if not micro_word:
        # 证据逐字是「走到棚门口」，即使 pred destination 写成
        # 「七号仓库门口」，也按微地点归 current、不写。
        ev_word = _microplace_from_evidence(evidence, state)
        if ev_word:
            micro_word = ev_word
            micro_src = ev_word
    micro_anchor = (_microplace_anchor(state, micro_src, current_place)
                    if micro_word else "")
    # 微地点归父后，父 **≠ current** 才写
    # 父地点（与 scene_graph 规则臂同一口径）；父 = current → no-op（不写）。
    micro_write = bool(micro_word and _text(micro_anchor)
                       and _text(micro_anchor) != _text(current_place))
    alias_same = bool(dest_reason == "same_as_current_alias")
    type_ok = mt in ARRIVAL_TYPES or (mt == "exit" and bool(dest_ok))
    # 场景边界帧。
    #   from_scene != to_scene ∧ crossed=true → 换场景（写）；
    #   from_scene == to_scene → 同场景 no-op；crossed=false → 门开未过界，不写。
    # 门/台阶/巷口/栈桥只是 passage.type；to_scene 是通道词时归 owner_scene。
    from_s, to_s, passage, crossed_b, bsrc = _boundary_fields(
        pred, current_place, canonical or _text(dest_raw))
    to_s = _passage_scene_name(to_s, passage) or to_s
    # destination 缺失/不可解析时，to_scene 本身就是写入目标；但 to_scene
    # 同样要过字面判定（人物名/纯方位词/动作整句 → 不写），否则以空场景处理。
    if not dest_ok:
        if to_s:
            try:
                sc, sok, sreason = destination_gate(state, to_s, current_place)
            except Exception:      # noqa: BLE001 - 只读防呆
                sc, sok, sreason = "", False, ""
            if sok:
                canonical, dest_ok = sc, True
                dest_reason = ("scene:" + _text(sreason)).strip(":")
            else:
                to_s = ""
    frame_full = bool(bsrc == "frame")
    # 帧给了 crossed 布尔（即使 from/to 有空）→ 以帧为准，规则臂/证据臂
    # 不得把 crossed=false 翻成写（crossed=false → 不换场景）。
    frame_has_crossed = isinstance(
        pred.get("crossed_scene_boundary"), bool)
    is_mv = bool(pred.get("is_pc_movement") is True or crossed_b)
    if micro_word:
        # 微地点归父/current 后才谈场景（微地点本身不是场景）。
        to_s = micro_anchor or to_s
        crossed_b = bool(crossed_b and micro_write)
    same_scene = bool(_same_scene(state, from_s, to_s))
    subplace_change = bool(
        from_s and to_s and from_s != to_s and (
            _safe_parent_name(state, to_s) == from_s
            or _safe_parent_name(state, from_s) == to_s))
    parent_change = bool(from_s and to_s and from_s != to_s
                         and not subplace_change)
    change_ok = bool(to_s and not same_scene)
    # 同 current 净零守卫只用于**旧帧/派生帧**（帧完整时场景对由 LLM 判，
    # 程序不再用字面离开线索推翻它——AI 判断权保留）。
    same_no_leave = bool(dest_ok and not frame_full and not frame_has_crossed
                         and not same_scene
                         and _same_current_no_leave(
                             canonical, current_place, kp_text, mt))
    # 语义检定说"没有位移"时，
    # 规则臂用 KP 字面 PC 证据补隐含到达 / 子地点召回。这是**规则到达**，
    # 不是放宽语义 gate：仍要求 PC 字面证据、无路径否决、目的地可解析且非
    # current；微地点/同地别名不接管。threshold 臂（只到门口）
    # 不再写——门没跨过就不是换场景。
    rule_arm: dict = {}
    if req_target and not micro_word and not alias_same:
        try:
            rule_arm = _sg.rule_arrival_arm(
                state, kp_text, req_target, _text(current_place),
                player_input=player_input)
        except Exception:      # noqa: BLE001 - 规则臂异常按无召回
            rule_arm = {}
    arm_ok = bool(rule_arm.get("ok")
                  and _text(rule_arm.get("kind")) != "threshold"
                  and _text(rule_arm.get("target"))
                  and _text(rule_arm.get("target")) != _text(current_place))
    gate = {
        "is_pc_movement": is_mv,
        "parent_change": parent_change,
        "subplace_change": subplace_change,
        "change_ok": change_ok,
        "movement_type_ok": type_ok,
        "result_ok": result == "success",
        "evidence_ok": ev_ok,
        "destination_ok": bool(dest_ok),
        "destination": canonical,
        "destination_reason": dest_reason,
        "no_destination": bool(no_dest),
        "same_current_no_leave": same_no_leave,
        "same_place_alias": alias_same,
        "leave_cue": bool(_LEAVE_CUE_RE.search(_without_quoted(kp_text))),
        "leave_direction": _has_leave_direction(kp_text),
        "microplace": bool(micro_word),
        "microplace_word": _text(micro_word),
        "microplace_anchor": micro_anchor,
        "microplace_target": _text(micro_src) if micro_word else "",
        "microplace_write": micro_write,
        # 场景边界帧全部落报告，供逐轮复算。
        "from_scene": from_s,
        "to_scene": to_s,
        "passage": passage,
        "crossed_scene_boundary": bool(crossed_b),
        "scene_boundary_source": bsrc,
        "from_scene_matches_current": bool(
            _text(current_place) and _same_scene(
                state, from_s, _text(current_place))),
        "same_scene_noop": same_scene,
        "crossed_false_no_write": bool(not crossed_b),
        "target_type": "place",
        # 地点类型：LLM 给了枚举就记录，缺省/非法 → unknown（不猜 room）。
        "place_type": _place_type_of(pred.get("place_type")),
    }
    if micro_word:
        # destination 归 current/父；微地点本身不写（0 新 place / 0 假边）。
        gate["destination"] = micro_anchor or canonical
        gate["destination_ok"] = bool(gate["destination"])
        gate["destination_reason"] = "microplace"
        gate["movement_type_ok"] = (mt in ARRIVAL_TYPES
                                    or (mt == "exit" and bool(gate["destination_ok"])))
    # 写条件：from_scene != to_scene ∧ crossed=true，且目的地可解析、
    # 证据逐字、结果非硬失败；同场景/未过界一律不写。
    normal_write = bool(
        is_mv and crossed_b and change_ok and not same_scene
        and gate["destination_ok"] and gate["evidence_ok"]
        and result != "fail"
        and not same_no_leave and not alias_same
        and not (micro_word and not micro_write))
    # 省略主语 / 自由位移 / 首次到达 →
    # 规则候选；父级 vs 子地点按 KP 逐字证据选**最近粒度**（货垛 vs 雾港码头、
    # 门房 vs 七号仓库），别名归一不回落父。
    evidence_pick: dict = {}
    if not micro_word and not alias_same:
        cand_pool: list[str] = [req_target, _text(dest_raw), canonical,
                                _text(current_place)]
        for entry in (known_places or []):
            if isinstance(entry, dict):
                cand_pool.append(_text(entry.get("name")))
                cand_pool.extend([_text(x)
                                  for x in (entry.get("subplaces") or [])])
                cand_pool.append(_text(entry.get("parent")))
            else:
                cand_pool.append(_text(entry))
        for word in getattr(_sg, "SUBPLACE_HINTS", ()):
            if word and word in kp_text:
                cand_pool.append(word)
        cand_pool = [x for x in cand_pool if x and not _bad_dest_name(x)]
        try:
            evidence_pick = _sg.evidence_nearest_target(
                state, kp_text, cand_pool,
                current_name=_text(current_place), request_target=req_target,
                player_input=player_input)
        except Exception:      # noqa: BLE001 - 证据层异常按无候选
            evidence_pick = {}
    pick_name = _text(evidence_pick.get("name"))
    pick_score = int(evidence_pick.get("score") or 0)
    # 权限边界：证据点只在两种情况下覆盖语义目的地——
    # ① 它是**当前目的地的子地点**（货垛 vs 雾港码头 / 后墙 vs 七号仓库）；
    # ② 语义目的地无字面到达证据、而证据点就是**请求字面目标**。
    # 其余（兄弟地点/场景提及）一律不覆盖，避免把正确的「二楼」改成「七号仓库」。
    pick_is_req = bool(pick_name and _sg.request_related_target(
        req_target, pick_name, player_input))
    pick_is_child = False
    pick_is_parent = False
    if pick_name:
        try:
            parent_name = _sg.place_parent_name(state, pick_name)
        except Exception:      # noqa: BLE001 - 只读防呆
            parent_name = ""
        dest_now = _text(gate.get("destination"))
        if parent_name and parent_name == dest_now:
            # 真子地点也要**强证据**（score≥3 = PC 显式位移/身体
            # 动作）；score 2（省略主语推断）不足以覆盖语义目的地（「二楼」
            # 只是扶手上有手印，人没上去）。
            pick_is_child = bool(pick_score >= 3)
        elif pick_name in getattr(_sg, "SUBPLACE_HINTS", ()) and any(
                dest_now.endswith(w)
                for w in ("码头", "仓库", "货栈", "茶馆", "旧宅", "灯塔",
                          "宅", "馆", "塔", "院")):
            # 字面启发：已登记的 pick 有父且父 ≠ 目的地 → 是兄弟/别处，不是子地点
            # （栈桥 vs 观潮茶馆）；证据同样要求 score≥3。
            pick_is_child = bool(pick_score >= 3
                                 and not (parent_name and parent_name != dest_now))
        else:
            # 「子地点优先」：证据点若是当前目的地
            # 的更具体子地点字面（后墙 vs 七号仓库 / 一楼 vs 七号仓库）→ 取子地点。
            try:
                if _sg._strict_subplace_of(dest_now, pick_name) \
                        and pick_score >= 3:
                    pick_is_child = True
                # 「别名不回落父」：证据点是目的地的**父级** → 不覆盖更具体
                # 的语义目的地（七号仓库 vs 门房）。
                if _sg._strict_parent_of(dest_now, pick_name):
                    pick_is_parent = True
            except Exception:      # noqa: BLE001 - 只读防呆
                pass
    if pick_name and pick_name != _text(gate.get("destination")):
        try:
            dest_has_evidence = _sg.destination_in_evidence(
                kp_text, gate.get("destination"), "",
                _text(pred.get("evidence")))
        except Exception:      # noqa: BLE001 - 判定失败按有证据（不覆盖）
            dest_has_evidence = True
        if (pick_is_child or (not dest_has_evidence and pick_is_req)) \
                and not pick_is_parent:
            gate["destination"] = pick_name
            gate["destination_ok"] = True
            gate["destination_reason"] = "evidence_nearest"
            gate["evidence_target"] = pick_name
            gate["evidence_detail"] = _text(evidence_pick.get("detail"))
            gate["evidence_score"] = pick_score
    # 证据臂：语义检定说没动/没目的地，但 KP 到达证据 ≥2 且证据点就是请求
    # 字面目标（或其更具体落点）→ 按证据补写；微地点/同地别名不接管。
    # 帧完整（LLM 给了场景对）时不覆盖帧判断
    # （AI 判断权保留：程序只做事后校验）。
    fail_pred = str(result) == "fail"
    evidence_arm = bool(
        pick_name and pick_score >= 2
        and _text(pick_name) != _text(current_place)
        and not micro_word and not alias_same
        and not frame_full and not frame_has_crossed
        and str(result) != "fail"
        and str(mt) != "transit"
        and ev_ok
        and (pick_is_req if req_target else pick_score >= 4))
    # 规则臂只在两种情况下接管：语义 gate 不写；或语义写到的目的地与请求
    # 字面目标不同族（如请求后巷、LLM 目的地还是上一处堂屋）——此时请求的
    # 字面 + KP 逐字证据更可信。同族/更具体（栈桥 vs 栈桥尽头）不覆盖。
    # threshold 臂（只到门口）不参与写（arm_ok 已排除）；帧完整时不覆盖。
    frame_override_ok = bool(not frame_full and not frame_has_crossed)
    arm_used = bool(arm_ok and not fail_pred and frame_override_ok and (
        not normal_write
        or (req_target
            and _text(rule_arm.get("target")) == req_target
            and (not _same_place(gate.get("destination"),
                                 rule_arm.get("target"))
                 # 同父子地点：语义把目的地写回 current（栈桥），但请求是
                 # 更具体的子地点（栈桥尽头）→ 用规则臂。
                 or _same_place(gate.get("destination"),
                                _text(current_place))))
        # 裸位置词（门口）按 current 父级展开成「X门口」时，请求字面只是后缀
        # → 也算同一请求的更具体落点。
        or (req_target
            and _text(rule_arm.get("target")).endswith(req_target)
            and _same_place(gate.get("destination"),
                            _text(current_place)))))
    if arm_used:
        gate["destination"] = _text(rule_arm.get("target"))
        gate["destination_ok"] = bool(gate["destination"])
        gate["destination_reason"] = _text(rule_arm.get("reason")) or "rule_arm"
        gate["rule_arm_kind"] = _text(rule_arm.get("kind"))
        gate["rule_arm_detail"] = _text(rule_arm.get("detail"))
        gate["rule_arm_target"] = _text(rule_arm.get("target"))
    gate["evidence_arm"] = bool(evidence_arm and not arm_used
                                and not normal_write)
    if gate["evidence_arm"]:
        gate["destination"] = pick_name
        gate["destination_ok"] = True
        gate["destination_reason"] = "evidence_arrival"
        gate["evidence_target"] = pick_name
        gate["evidence_detail"] = _text(evidence_pick.get("detail"))
        gate["evidence_score"] = pick_score
    gate["rule_arm"] = rule_arm
    gate["rule_arm_ok"] = arm_ok
    gate["rule_arm_kind"] = _text(rule_arm.get("kind")) or _text(
        gate.get("rule_arm_kind"))
    gate["rule_arm_used"] = arm_used
    # 两臂是**程序侧到达证据** → 视为「跨过边界进入该场景」；
    # 若算下来与 from_scene 同场景 → 仍按 no-op（不写）。
    if arm_used or gate["evidence_arm"]:
        to_s = _text(gate.get("destination"))
        from_s = _text(from_s) or _text(current_place)
        same_scene = _same_scene(state, from_s, to_s)
        crossed_b = bool(to_s and not same_scene)
        gate["scene_boundary_source"] = ("rule_arm" if arm_used
                                         else "evidence_arm")
        if same_scene:
            arm_used = False
            gate["evidence_arm"] = False
    gate["rule_arm_used"] = arm_used
    # 通道归属：目的地必须落在 to_scene（或其更具体子地点）里；否则以
    # to_scene 为准（owner_scene 决定归属），不把通道/别处当场景写。
    before_dest = _text(gate.get("destination"))
    dest_reason_now = _text(gate.get("destination_reason"))
    # 证据层选出的更具体子地点（evidence_nearest/evidence_arrival）优先于帧的
    # 上位场景（门房 vs 七号仓库），不被 owner_scene 回落；其余按 to_scene 归属。
    if dest_reason_now.startswith(("evidence_nearest", "evidence_arrival")):
        dest_final = before_dest
    else:
        dest_final = _more_specific_scene(state, before_dest, to_s)
    if dest_final and dest_final != before_dest:
        gate["destination"] = dest_final
        gate["destination_ok"] = True
        base_reason = _text(gate.get("destination_reason")) or "scene_owner"
        gate["destination_reason"] = base_reason + "+scene_owner"
    # 若目的地落回 from_scene、而 to_scene 是另一场景 → 以帧的 to_scene 为准
    # （destination 只是落点，不能把「换场景」写成原地）。
    if dest_final and _same_scene(state, dest_final, from_s) \
            and not _same_scene(state, to_s, from_s):
        dest_final = to_s
    if dest_final and dest_final != _text(gate.get("destination")):
        gate["destination"] = dest_final
        gate["destination_ok"] = bool(dest_final)
    # 通道构件本身（窄楼梯/木楼梯/石阶/门板…）不是场景 → 不写
    # （passage 只作 Transfer 元数据；把通道写成 Place 是污染）。
    if dest_final and _passage_like(dest_final):
        gate["destination_ok"] = False
        gate["destination_reason"] = (_text(gate.get("destination_reason"))
                                      + "+passage_not_scene")
        normal_write = False
        arm_used = False
        gate["evidence_arm"] = False
    # 落点是门口（X门口/门边/门前）且 KP 没写跨进去 → 只是到门口，
    # 不算换场景（门开未过界不写）；楼梯/台阶落点不算门口。
    if crossed_b and dest_final and _door_like(dest_final) \
            and str((passage or {}).get("type") or "none") in ("door", "none") \
            and not _kp_has_entry(kp_text):
        crossed_b = False
        gate["crossed_false_no_write"] = True
        gate["destination_reason"] = (_text(gate.get("destination_reason"))
                                      + "+door_not_crossed")
    # 若最终目的地就是 from_scene → 同场景 no-op（防止环回写）。
    if _same_scene(state, from_s, _text(gate.get("destination"))):
        same_scene = True
        arm_used = False
        gate["evidence_arm"] = False
    if same_scene or not crossed_b:
        normal_write = False
    gate["from_scene"] = _text(from_s)
    gate["to_scene"] = _text(to_s) or _text(gate.get("destination"))
    gate["crossed_scene_boundary"] = bool(crossed_b)
    gate["scene_boundary_source"] = gate.get("scene_boundary_source") or bsrc
    gate["same_scene_noop"] = bool(same_scene)
    gate["crossed_false_no_write"] = bool(not crossed_b)
    # 开关开 → 写判改看 ``pred.destination``
    # 的树路径（crossed_scene_boundary 只作记录）。缺省 0 = 上面原判逐项不变：
    # 这里一段都不执行，gate 字段不新增。
    if gate_by_dest_enabled():
        _by_dest = _dest_path_gate(state, pred, current_place)
        gate["gate_by_dest"] = _by_dest
        gate["same_scene_noop_derived"] = bool(same_scene)
        if _by_dest.get("resolved"):
            _rel = _text(_by_dest.get("relation"))
            normal_write = bool(
                is_mv and _rel != "same"
                and gate["destination_ok"] and gate["evidence_ok"]
                and result != "fail"
                and not same_no_leave and not alias_same
                and not (micro_word and not micro_write))
            # 同地 no-op 用**路径相等**（不是派生帧的字符串相等）。
            same_scene = bool(_rel == "same")
            if normal_write:
                # 写出的是**解析到的那个节点**：派生帧会把「目的地是祖先/后代」
                # 折成 to_scene=from，原 destination 因此被回落成当前节点（
                # 转角处→海边灯塔），写面按 same_place 拒写。这里把
                # 写入目标改回 destination 解析结果（堂屋 / 塔底的圆厅 /
                # 海边灯塔），to_scene 同步作记录。
                gate["destination"] = _text(_by_dest.get("dest"))
                gate["destination_ok"] = bool(gate["destination"])
                gate["destination_reason"] = (
                    "gate_by_dest:" + (_text(_by_dest.get("reason"))
                                       or "path_differs"))
                gate["to_scene"] = gate["destination"]
                gate["scene_boundary_source"] = "gate_by_dest"
            _by_dest["write"] = bool(normal_write)
        else:
            # destination 解析不出（未登记且无法建/通道/坏名）→ 本轮回
            # 原逻辑（上面已按 crossed/same 归零）；trace 由 run_verifier 落。
            gate["gate_by_dest_unresolved"] = True
        gate["same_scene_noop"] = bool(same_scene)
        gate["crossed_false_no_write"] = bool(not crossed_b and not normal_write)
    # destination 必须在到达证据里逐字；place 落点也接受「KP 原文逐字」
    # 兜底（到达证据常是短动作句、地名在相邻句），只否定**KP 里根本没有**的地名。
    dest_final = _text(gate.get("destination"))
    dest_ev = _dest_evidence_ok(kp_text, dest_final, evidence)
    gate["destination_in_evidence"] = bool(dest_ev)
    gate["destination_in_kp"] = bool(_dest_in_kp(kp_text, dest_final))
    # 已登记场景名（帧给的 to_scene / owner_scene 归一结果）允许不在本轮 KP
    # 字面里——它是既有节点，不是「发明地名」；只对帧场景放行，pred destination
    # 仍要求证据/KP 逐字（防 LLM 把别处地名塞进 destination）。
    scene_registered = bool(
        dest_final and _safe_registered_place(state, dest_final)
        and (_text(gate.get("to_scene")) == dest_final
             or "scene" in _text(gate.get("destination_reason"))))
    dest_supported = bool(dest_ev or gate["destination_in_kp"]
                          or scene_registered
                          # 开关开：目的地解析到**已登记节点** = 既有节点，不是
                          # 「发明地名」（与 scene_registered 同一条理由）；新节点
                          # 仍要求证据/KP 逐字（防建错点）。
                          or bool((gate.get("gate_by_dest") or {}).get("dest_id")))
    # 门口停/未过界**不写 threshold**（crossed=false 不换场景）。
    gate["threshold_write"] = False
    gate["would_write_normal"] = bool(normal_write)
    gate["would_write"] = bool(normal_write or arm_used
                               or gate["evidence_arm"])
    if gate["would_write"] and not dest_supported and not arm_used \
            and not gate["evidence_arm"]:
        gate["would_write"] = False
        gate["destination_reason"] = (_text(gate.get("destination_reason"))
                                      + "+not_in_evidence")
    if gate["would_write"]:
        # 硬失败词否决写（KP 明写没到/没翻/被拦/只能挂着）。
        cue = _failure_arrival_veto(
            kp_text, _text(gate.get("destination")),
            _text(pred.get("evidence")))
        if cue:
            gate["failure_veto"] = cue
            gate["would_write"] = False
            gate["evidence_arm"] = False
    # 无目的地 + 成功 + 证据逐字：可能是「到了但没命名」→ 不写，记 suspect。
    # 同场景/未过界是明确 no-op，不标 suspect。
    gate["suspect"] = bool(is_mv and no_dest and ev_ok
                           and result == "success"
                           and not same_scene and crossed_b)
    return gate


# ============================================================
# 规则对照
# ============================================================
def _rule_summary(rule: dict) -> dict:
    rule = rule if isinstance(rule, dict) else {}
    filt = rule.get("filter") if isinstance(rule.get("filter"), dict) else {}
    req = rule.get("request") if isinstance(rule.get("request"), dict) else {}
    cand = rule.get("candidate") if isinstance(rule.get("candidate"), dict) else {}
    decision = _text(rule.get("decision"))
    # 写入臂下 B 只产候选（decision=
    # verifier_pending + candidate）。对照口径把候选当「规则想写」，这样
    # 规则候选 vs verifier would_write 的一致/分歧仍可复算。
    return {
        "available": bool(rule),
        "decision": decision,
        "to": _text(rule.get("to")),
        "updated": bool(rule.get("updated")),
        "request_dest": _text(req.get("dest")),
        "pc_movement": bool(filt.get("pc_movement")),
        "object_pc": bool(filt.get("object_pc")),
        "candidate": bool(cand),
        "candidate_target": _text(cand.get("target")),
        "candidate_arrival": _text(cand.get("arrival_kind")),
        "candidate_via": _text(cand.get("via_noun")),
        "write": decision == "transfer" or bool(cand),
        "write_source": ("transfer" if decision == "transfer"
                         else "candidate" if cand else ""),
        "moved": bool(rule) and (bool(filt.get("pc_movement"))
                                 or decision == "transfer" or bool(cand)),
    }


def _same_place(a, b) -> bool:
    a, b = _text(a), _text(b)
    if not a or not b:
        return False
    return a == b or a in b or b in a


# 失败/被拦/未完成的**客观否决**（只做字面）。
# 语义检定在「假设/被拦」轮仍可能判 success（实际运行中
# 的 KP 明写「才谈得上走进/直打滑/只能挂着/没能翻过去」却写了 clock）。
# 程序管客观是否：到达证据句里有这些硬失败词 → 不写；门口类目的除外（到门口
# 就算到达，如「挡在门口」仍计）。
_FAILURE_ARRIVAL_CUES = ("没能", "没吃住", "卡在", "只能挂着", "还挂在",
                         "挂在墙", "直打滑", "滑了一下", "滑下来", "跌回",
                         "落回", "半路", "被拦", "拦住", "挡在门口",
                         "才谈得上", "没站稳", "没翻", "没上去", "上不去")
# 半路/未到的**全段**否决：证据句只是「你朝X走出
# 了一段」、没有明确到达动词，而全段写「被拦/没让/还是那么远」→ 没到 X。
# 只在证据里没有明确到达动词时生效，避免「先到 X、后文在 Y 被拦」误杀。
_WHOLE_KP_NOT_ARRIVED_CUES = ("半路", "被拦", "拦住", "没让", "还是那么远",
                              "没能过去", "没到")
_ENTRY_MARKERS = ("走进", "走入", "跨过", "跨进", "进了", "进去", "进入",
                  "人已在里面", "人已进去", "进门", "踏入", "进到")
_CLEAR_ARRIVAL_MARKERS = ("到了", "走到", "走进", "进入", "进了", "上到",
                          "下到", "回到", "落进", "翻过", "跨过", "穿过",
                          "踩上", "踏上", "抵达")


def _kp_has_entry(kp_text) -> bool:
    """KP 是否明写人**跨进/进入**（用于门口落点：只到门口不算换场景）。"""
    text = _norm_ws(_without_quoted(kp_text))
    return bool(text) and any(m in text for m in _ENTRY_MARKERS)


def _kp_sentence_at(text, start: int) -> str:
    left = max(text.rfind(ch, 0, start) for ch in "。！？\n") + 1
    ends = [i for i in (text.find(ch, start) for ch in "。！？\n") if i >= 0]
    right = min(ends) if ends else len(text)
    return text[left:right]


def _failure_arrival_veto(kp_text, target, evidence) -> str:
    """到达证据句里的硬失败词 → 命中词；门口类目的 → ""（不否决）。"""
    name = _text(target)
    if not name or any(name.endswith(sfx) for sfx in APPROACH_SUFFIXES):
        return ""
    text = _without_quoted(kp_text)
    anchor = _text(evidence)
    scope = ""
    if anchor:
        m = re.search(re.escape(anchor), text)
        if m:
            scope = _kp_sentence_at(text, m.start())
    if not scope:
        scope = text
    for cue in _FAILURE_ARRIVAL_CUES:
        if cue in scope:
            return cue
    # 全段「半路/被拦/没让/还是那么远」：证据没有明确到达动词时否决。
    if not any(v in anchor for v in _CLEAR_ARRIVAL_MARKERS):
        for cue in _WHOLE_KP_NOT_ARRIVED_CUES:
            if cue in text:
                return cue
    return ""


def _compare(rule_sum: dict, gate: dict, pred: dict) -> dict:
    pred = pred if isinstance(pred, dict) else {}
    ver_arrival = bool(gate.get("would_write"))
    ver_moved = pred.get("is_pc_movement") is True
    agree: dict = {"arrival": None, "destination": None, "moved": None}
    divergence: list[str] = []
    if rule_sum.get("available"):
        rule_arrival = bool(rule_sum.get("write"))
        agree["arrival"] = rule_arrival == ver_arrival
        agree["moved"] = bool(rule_sum.get("moved")) == ver_moved
        if rule_arrival and not ver_arrival:
            divergence.append("rule_write_verifier_no_write")
        elif ver_arrival and not rule_arrival:
            divergence.append("rule_no_write_verifier_write")
        if rule_arrival and ver_arrival:
            ok = _same_place(rule_sum.get("to"), gate.get("destination"))
            agree["destination"] = ok
            if not ok:
                divergence.append("destination_mismatch")
        # moved 只在到达判定一致时单列（到达分歧已由上一组信号覆盖）。
        if rule_arrival == ver_arrival \
                and bool(rule_sum.get("moved")) != ver_moved:
            divergence.append("moved_mismatch")
    return {"agree": agree, "divergence": divergence}


# ============================================================
# 写入面：would_write 才写
# ============================================================
def _trace_from(bus):
    """总线 → trace 回调；无 bus → None（写入原语按无 trace 处理）。"""
    if bus is None:
        return None

    def trace(event, detail=""):
        try:
            bus.trace(MODULE_NAME, event, _clip(detail, 240))
        except Exception:      # noqa: BLE001 - trace 面不影响判定
            pass
    return trace


def _clock_place(state) -> str:
    try:
        now = state.get_data("clock", "now", None)
        return _text((now or {}).get("place")) if isinstance(now, dict) else ""
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""


def _round_write_marker(state) -> int:
    """本 verifier 上次成功写入的 engine round（幂等键）。"""
    try:
        return _round_of(state.get_data(STATE_TYPE, WRITE_ROUND_KEY, 0))
    except Exception:      # noqa: BLE001 - 坏档按无标记（不误封写）
        return 0


def _mark_round_write(state, round_no: int) -> None:
    """写入成功后记轮号；第二次调用在 apply_write 首部只读返回。"""
    _ensure_type(state)
    try:
        state.set_data(STATE_TYPE, WRITE_ROUND_KEY, _round_of(round_no),
                       source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 标记失败不撤写
        pass


def _transfer_same_round(state, round_no: int) -> bool:
    """兜底幂等：同一 round 已有 Transfer（状态标记丢失时也不双写）。"""
    try:
        rows = state.get_data("scene_graph", "transfers", []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return False
    for row in rows:
        if isinstance(row, dict) and _round_of(row.get("round")) == round_no:
            return True
    return False


# ============================================================
# 失败留痕（坐标留痕）
# ============================================================
# 四类原因位：同地守卫 / 被覆盖 / 无写面 / 待兑现未到。
# 纯分类：只读报告里**已经算出来**的字段，不参与任何判定、不改任何字段、
# 不进 gate/write/报告（既有逻辑一行未动）。分类口径见 `_fail_category`。
FAIL_SAME_PLACE = "同地守卫"
FAIL_COVERED = "被覆盖"
FAIL_NO_FACE = "无写面"
FAIL_PENDING = "待兑现未到"


def _fail_category(report: dict) -> str:
    """按报告现有字段给「为什么没写」归一个原因位（纯读；不判叙事）。

    · 无写面：``gate.would_write=false`` 且写入层 reason 为空/``not_would_write``
      （门就没开，本轮没有写面）；
    · 被覆盖：门要写，但同 round 已有一次写入（``write.idempotent`` /
      ``round_idempotent``）——同一位置本轮已被前一次写入占用；
    · 同地守卫：写面在、没被覆盖，但被同地守卫挡下（``same_place`` /
      ``target_micro_not_resident`` / ``gate.same_place_alias``）；
    · 待兑现未到：其余（would_write=true 却没落成：无目的地/坏图/坏 round/
      unknown_target/写异常…）——决定要写但没兑现。
    """
    rep = report if isinstance(report, dict) else {}
    gate = rep.get("gate") if isinstance(rep.get("gate"), dict) else {}
    write = rep.get("write") if isinstance(rep.get("write"), dict) else {}
    reason = _text(write.get("reason"))
    if not gate.get("would_write") and reason in ("", "not_would_write"):
        return FAIL_NO_FACE
    if bool(write.get("idempotent")) or reason == "round_idempotent":
        return FAIL_COVERED
    if gate.get("same_place_alias") or reason in ("same_place",
                                                  "target_micro_not_resident"):
        return FAIL_SAME_PLACE
    return FAIL_PENDING


def trace_write_fail(round_no: int, report: dict) -> bool:
    """``updated=false`` 时落一条「为什么没写」（只写不读；开关缺省关）。

    字段全部取自报告已有值（零新增判定、零状态改动）：
    ``{round, category, reason, gate_reason, would_write, applied, written,
    idempotent, from, target, to, rule_target, tree_reason, graph_saved, error}``。
    开关 ``LOC_FAIL_TRACE`` 缺省关 → ``coord_trace.write`` 首行返回 False
    （零写入）；写失败只 warn（coord_trace 内部吞异常），本函数再包一层，
    绝不抛出。
    """
    try:
        rep = report if isinstance(report, dict) else {}
        gate = rep.get("gate") if isinstance(rep.get("gate"), dict) else {}
        write = rep.get("write") if isinstance(rep.get("write"), dict) else {}
        tree = write.get("tree") if isinstance(write.get("tree"), dict) else {}
        payload = {"round": int(round_no or 0),
                   "category": _fail_category(rep),
                   "reason": _text(write.get("reason")),
                   "gate_reason": _text(gate.get("reason")),
                   "would_write": bool(gate.get("would_write")),
                   "applied": bool(write.get("applied")),
                   "written": bool(write.get("written")),
                   "idempotent": bool(write.get("idempotent")),
                   "from": _text(write.get("clock_before"))
                           or _text(rep.get("current_place")),
                   "target": _text(write.get("target")),
                   "to": _text(write.get("to")),
                   "rule_target": _text(write.get("rule_target")),
                   "tree_reason": _text(tree.get("reason")),
                   "graph_saved": bool(write.get("graph_saved", True)),
                   "error": _text(rep.get("error"))}
        return _coord_trace.write(_coord_trace.KIND_LOC_FAIL, payload,
                                  switch=_coord_trace.ENV_LOC_FAIL)
    except Exception:      # noqa: BLE001 - 留痕面绝不阻断本轮
        return False


def trace_pending(round_no: int, rule: dict, report: dict | None = None) -> bool:
    """``decision=verifier_pending`` 分叉点落一条「待兑现未到」。

    pending 轮在进 ``apply_write`` 之前就分流（未触发/无叙事/无 llm…），若只在
    ``apply_write`` 留痕会漏掉这些轮。这里在 ``run_verifier`` 读到规则
    ``decision`` 后**立刻**落一条（任何 skip 之前），字段只取规则报告里已有的值：
    ``{round, decision, reason, gate_reason, category, from, target, to,
    updated, written}``；取不到写空串。
    只写不读、不改任何判断分支/返回值；开关 ``LOC_FAIL_TRACE`` 缺省关 →
    ``coord_trace.write`` 首行返回 False（零写入）；写失败只 warn
    （coord_trace 内部吞异常），本函数再包一层，绝不抛出。
    """
    try:
        rule = rule if isinstance(rule, dict) else {}
        rep = report if isinstance(report, dict) else {}
        cand = rule.get("candidate") if isinstance(
            rule.get("candidate"), dict) else {}
        payload = {"round": int(round_no or 0),
                   "decision": _text(rule.get("decision")),
                   "category": FAIL_PENDING,
                   "reason": _text(rule.get("reason")),
                   "gate_reason": "",
                   "from": (_text(cand.get("from"))
                            or _text(cand.get("from_name"))
                            or _text(rep.get("current_place"))),
                   "target": _text(cand.get("target")) or _text(rule.get("to")),
                   "to": _text(rule.get("to")),
                   "updated": bool(rule.get("updated")),
                   # 分叉点 B 只产候选、未写；兑现尚未发生（written=false 是
                   # 此刻事实，本轮后续真写由 TRACE_WRITE 另记一行）。
                   "written": False}
        return _coord_trace.write(_coord_trace.KIND_LOC_FAIL, payload,
                                  switch=_coord_trace.ENV_LOC_FAIL)
    except Exception:      # noqa: BLE001 - 留痕面绝不阻断本轮
        return False


def apply_write(state, round_no: int, report: dict, *, player_input: str = "",
                kp_text: str = "", rule: dict | None = None,
                bus=None) -> dict:
    """``would_write=true`` 时执行**唯一**地点写入；返回可复算结果 dict。

    写入点全部复用 ``coc.scene_graph.apply_arrival_write``（地点写入原语单源）：
    · ``clock.now.place``；
    · 未登记目的地 → 建 ``type=place``（**≤1/轮**，带 KP quote，source=
      location_verifier）；
    · ``Transfer``（from/to/via/evidence）；
    · ``Portal`` 只在有通行构件证据 ∧ 同场景/父子时建，**单向**；
    · ``graph.placement``；写成功后派生 ``scene.active``（复用
      ``entity_scan.set_scene_active`` 单写面）。

    **不自动纠错、不自动回退**：不猜旧 place 对不对、不改回、不补第二条。
    异常一律落 reason，不抛（有序度）。
    """
    report = report if isinstance(report, dict) else {}
    rule = rule if isinstance(rule, dict) else {}
    gate = report.get("gate") if isinstance(report.get("gate"), dict) else {}
    out = {"applied": False, "written": False, "reason": "",
           "to": "", "to_id": "", "via": "", "portal_created": "",
           "created_place": False, "clock_before": "", "clock_after": "",
           "scene": {}, "rule_target": "", "target": "", "place_id": "",
           "resolved_by": "", "tree": {}, "source": MODULE_NAME,
           "edge_suppressed": "", "idempotent": False, "graph_saved": True}
    r = _round_of(round_no)
    if r <= 0:
        out["reason"] = "bad_round"
        return out
    if not gate.get("would_write"):
        out["reason"] = "not_would_write"
        return out
    # 同一 engine round 内 verifier 只允许
    # 一次写；第二次调用只读（防双写/假边）。状态标记 + Transfer 兜底双判。
    if _round_write_marker(state) == r or _transfer_same_round(state, r):
        out["reason"] = "round_idempotent"
        out["idempotent"] = True
        return out
    dest = _text(gate.get("destination"))
    out["target"] = dest
    if not dest:
        out["reason"] = "no_destination"
        return out
    # 开关开 → 目的地解析/建点/应用全部
    # 交 ``place_tree.apply_write``（它只调一次 apply_arrival_write，不双写）；
    # 关态 → 一次判断都不走，逐项回到原 verifier 写入路径。
    # 惰性 import：模块缺失/坏档也按关态处理（开关法：默认关零行为）。
    try:
        from coc import place_tree as _pt
        tree_on = bool(_pt.enabled())
    except Exception:      # noqa: BLE001 - 本体层不可用 → 原路径
        _pt = None
        tree_on = False
    pred_hint = report.get("pred") if isinstance(report.get("pred"), dict) else {}
    place_id_hint = (_text(pred_hint.get("place_id"))
                     or _text(gate.get("place_id"))
                     or _text((rule.get("candidate") or {}).get("place_id")
                              if isinstance(rule.get("candidate"), dict) else ""))
    out["place_id"] = place_id_hint
    try:
        graph = _sg.load_graph(state)
    except Exception as e:      # noqa: BLE001 - 图坏档不写
        out["reason"] = f"no_graph:{type(e).__name__}"
        return out
    from_name = _clock_place(state) or _text(report.get("current_place"))
    from_id = ""
    if from_name:
        try:
            from_id = _text((_sg._exact_granular(state, from_name) or {}).get("id"))
        except Exception:      # noqa: BLE001 - 解析失败按无 from 边
            from_id = ""
    cand = rule.get("candidate") if isinstance(rule.get("candidate"), dict) else {}
    rule_target = _text(cand.get("target"))
    out["rule_target"] = rule_target
    via_noun = _text(cand.get("via_noun"))
    # 证据面：候选 via_noun 只有逐字出现在本轮 KP 时才采用（防过期/外来标记 →
    # 假边 0）；不采用时走 fallback（只记 Transfer、不建边）。
    if via_noun and _norm_ws(via_noun) not in _norm_ws(kp_text):
        via_noun = ""
    pred = report.get("pred") if isinstance(report.get("pred"), dict) else {}
    # 规则到达臂（threshold/implicit）接管时，
    # 证据用臂的逐字 PC 句；threshold 不建边（门没开不进 Place）。
    arm_used = bool(gate.get("rule_arm_used"))
    arm_kind = _text(gate.get("rule_arm_kind"))
    arm_detail = _text(gate.get("rule_arm_detail"))
    # gate 只在「越过场景边界」时写；
    # 门/台阶只是 passage 元数据（不建 threshold 节点、不建边）。
    threshold = False
    from_scene = _text(gate.get("from_scene"))
    to_scene = _text(gate.get("to_scene"))
    passage = gate.get("passage") if isinstance(gate.get("passage"), dict) else {}
    crossed_boundary = gate.get("crossed_scene_boundary")
    crossed_boundary = (crossed_boundary
                        if isinstance(crossed_boundary, bool) else None)
    # 证据面（Transfer.evidence）：规则臂有到达证据就用它；自由位移轮（B 无
    # 请求 → 无候选）用 verifier 的逐字 evidence 兜底，保证 Transfer 必带证据。
    # verifier 写到与规则候选不同的目标（规则候选=码头、verifier 写
    # 门房）时，规则臂的 arrival_detail 已不对应写入目标 → 改用 verifier 的逐字
    # evidence（它才是本轮到达句）。
    arrival_detail = (_text(arm_detail) if arm_used else "") \
        or _text(cand.get("arrival_detail")) or _text(pred.get("evidence"))
    if rule_target and dest != rule_target and _text(pred.get("evidence")) \
            and not arm_used:
        arrival_detail = _text(pred.get("evidence"))
    arrival_kind = ((arm_kind if arm_used else "")
                    or _text(cand.get("arrival_kind"))
                    or _text(pred.get("movement_type")))
    # 证据臂接管时，到达证据/类型用证据层的
    # 逐字句（不是语义检定的 false/none）；threshold 不进，避免"到门口"假边。
    if gate.get("evidence_arm"):
        arrival_detail = _text(gate.get("evidence_detail")) or arrival_detail
        arrival_kind = arrival_kind or "implicit"
        threshold = False
    try:
        if tree_on:
            # verifier would_write →
            # place_tree.resolve/apply。apply_write 内部只调一次
            # ``scene_graph.apply_arrival_write``（不双写）；解析不到/坏 id/
            # micro/同地 → written=False（unknown/no_write），本函数不补写。
            # place_type 共享：gate 记录的类型（缺省 unknown）传给 place_tree，
            # 并带 require_place_type=True（空/unknown/not_place 新建 fail-closed）。
            # gate 的 microplace/threshold 语义仍覆盖、保持既有映射。
            gate_pt = _place_type_of(gate.get("place_type"))
            pred_pt = (_place_type_of(pred.get("place_type"))
                       if isinstance(pred, dict) else "unknown")
            explicit_place_type = gate_pt
            if explicit_place_type == "unknown" and pred_pt != "unknown":
                explicit_place_type = pred_pt
            if bool(gate.get("microplace")):
                explicit_place_type = "micro"
            elif threshold:
                explicit_place_type = "threshold"
            write = _pt.apply_write(
                state, graph, round_no=r,
                target={"place_id": place_id_hint, "name": dest,
                        "type": ("threshold" if threshold else "place")},
                from_id=from_id, from_name=from_name, kp_text=kp_text,
                player_input=player_input, via_noun=via_noun,
                arrival_kind=arrival_kind, arrival_detail=arrival_detail,
                object_pc=bool(cand.get("object_pc")) and not arm_used,
                microplace=bool(gate.get("microplace")),
                microplace_word=_text(gate.get("microplace_word")),
                microplace_target=_text(gate.get("microplace_target")),
                threshold=threshold, place_type=explicit_place_type,
                require_place_type=True,
                from_scene=from_scene, to_scene=to_scene,
                passage=passage, crossed_scene_boundary=crossed_boundary,
                container=(_text(pred.get(CONTAINER_KEY))
                           if (container_field_enabled()
                               or _intent_pipeline_on()) else ""),
                alias_resolved=rule.get("alias_resolved") or {},
                verifier_evidence=_text(pred.get("evidence")) or arm_detail,
                rule_target=rule_target, source=MODULE_NAME,
                trace=_trace_from(bus))
            out["tree"] = {
                "resolved": bool(write.get("resolved")),
                "resolved_by": _text(write.get("resolved_by")),
                "created_place": bool(write.get("created_place")),
                "node_type": _text(write.get("node_type")),
                "reason": _text(write.get("reason")),
                "to": _text(write.get("to")),
                "to_id": _text(write.get("to_id")),
                "edge_suppressed": _text(write.get("edge_suppressed")),
                # 「展示」：只读投影，便于
                # 逐轮核 (父节点, 名字) 与树路径；不改写判。
                "parent_id": _text(write.get("parent_id")),
                "path": _text(write.get("path")),
                "path_scope": dict(write.get("path_scope") or {}),
                # 走「当前节点」时的
                # 可审字段（开关 0 恒为 False/空，零行为）。
                "parent_by_current": bool(write.get("parent_by_current")),
                "parent_by_current_miss": _text(
                    write.get("parent_by_current_miss")),
            }
            out["resolved_by"] = _text(write.get("resolved_by"))
        else:
            write = _sg.apply_arrival_write(
                state, graph, round_no=r, from_id=from_id, from_name=from_name,
                target=dest, kp_text=kp_text, via_noun=via_noun,
                player_input=player_input,
                arrival_kind=arrival_kind,
                arrival_detail=arrival_detail,
                object_pc=bool(cand.get("object_pc")) and not arm_used,
                microplace=bool(gate.get("microplace")),
                microplace_word=_text(gate.get("microplace_word")),
                microplace_target=_text(gate.get("microplace_target")),
                threshold=threshold,
                from_scene=from_scene, to_scene=to_scene,
                passage=passage, crossed_scene_boundary=crossed_boundary,
                alias_resolved=rule.get("alias_resolved") or {},
                verifier_evidence=_text(pred.get("evidence")) or arm_detail,
                rule_target=rule_target, source=MODULE_NAME,
                trace=_trace_from(bus))
    except Exception as e:      # noqa: BLE001 - 写入原语异常不阻断本轮
        out["reason"] = f"write_exception:{type(e).__name__}"
        return out
    for key in ("written", "reason", "to", "to_id", "via", "portal_created",
                "created_place", "clock_before", "clock_after",
                "edge_suppressed"):
        if key in write:
            out[key] = write[key]
    if tree_on:
        out["place_id"] = _text(write.get("to_id")) or out["place_id"]
    # 图状态落库（placement / 新 place 行 / 单边 portal）；scene_graph.last 不动。
    # tree 分支已在 apply_write 内落库（同一次图，不重复写第二套）。
    if not tree_on:
        # 图状态落不下 → 失败位进报告（不静默）。
        out["graph_saved"] = bool(_sg.save_graph(state, graph))
    else:
        out["graph_saved"] = bool(write.get("graph_saved", True))
    if not write.get("written"):
        return out
    out["applied"] = True
    out["reason"] = "updated"
    # 记本 round 已写 → 同 round 第二次调用只读（幂等）。
    _mark_round_write(state, r)
    # scene.active 派生（派生态；单写面复用 entity_scan.set_scene_active）。
    try:
        from coc import entity_scan as _entity_scan      # 惰性 import（单写面）
        rec = _entity_scan.set_scene_active(state, _text(write.get("to_id")), r)
        out["scene"] = dict(rec) if isinstance(rec, dict) else {"ok": bool(rec)}
    except Exception as e:      # noqa: BLE001 - 场景指针停旧也不炸本轮
        out["scene"] = {"synced": False,
                        "reason": f"scene_failed:{type(e).__name__}"}
    return out


def _maybe_mark_conflict(state, round_no: int, report: dict, rule: dict,
                         bus=None) -> dict:
    """would_write=false 但规则候选指向别处 → 只标 suspect（不改 clock）。

    verifier 拒写时旧 place 原样保留；只有「规则候选是另一个 Place」才请
    scene_graph 标记 ``loc.suspect``（父/子/门口同族不算冲突，微地点候选也不算）。
    这是**标记**，不是纠错：clock 一字不动。
    """
    gate = report.get("gate") if isinstance(report.get("gate"), dict) else {}
    if gate.get("would_write"):
        return {}
    # 同地别名归一到 current 是 **no-op**，
    # 不是「规则候选指向别处」的冲突——不标 suspect。
    if gate.get("same_place_alias"):
        return {}
    # 同场景 / 门开未过界（crossed=false）是
    # 明确的 no-op，规则候选只是请求意图，不标 suspect。
    if gate.get("same_scene_noop") or gate.get("crossed_false_no_write"):
        return {}
    rule = rule if isinstance(rule, dict) else {}
    cand = rule.get("candidate") if isinstance(rule.get("candidate"), dict) else {}
    target = _text(cand.get("target"))
    current = _text(report.get("current_place")) or _clock_place(state)
    if not target or not current or _same_place(target, current):
        return {}
    if bool(cand.get("microplace")):
        return {}
    try:
        graph = _sg.load_graph(state)
        cid = _text((_sg._exact_granular(state, current) or {}).get("id"))
        tid = _text((_sg._exact_granular(state, target) or {}).get("id"))
        if cid and tid and _sg._loc_same_family(state, graph, cid, tid):
            return {}
    except Exception:      # noqa: BLE001 - 判定失败按需标记
        pass
    return _sg.mark_location_suspect(
        state, round_no, current, target,
        sentence=_text((report.get("narrative") or "")[:80]),
        reason="verifier_declined_candidate", trace=_trace_from(bus))


# ============================================================
# 意图流水线 P1–P4：开关 1 走新流水，开关 0 走原路径
# ------------------------------------------------------------
# 开关 ``LOC_INTENT_PIPELINE=1`` 时 ``run_verifier`` 早退到本函数：
#   ① 意图（玩家输入，只触发）→ ② 整段叙事抽一条轨迹（quote 逐字校验）→
#   ③ 无 to / arrived=false → 零写入零 Transfer（不再用候选补写）→
#   ④ 写入成功后把树路径交给注入状态机（裁断后注入）。
# 旧路径（crossed_scene_boundary / kp_place / suspect / 候选触发）在开关 0
# 时逐字不变；开关 1 时一行都不执行。
# ============================================================
def _pipeline_pred(traj: dict, parsed: dict) -> dict:
    """轨迹 → 既有写面认识的 pred 形状（不扩写面）。"""
    return {
        "is_pc_movement": True,
        "from_scene": None, "to_scene": None,
        "passage": {"type": "none", "owner_scene": None},
        "crossed_scene_boundary": True,
        "movement_type": "enter",
        "destination": _text(traj.get("to")) or None,
        "place_type": _place_type_of(traj.get("place_type")),
        "container": _text(traj.get("container")) or None,
        "result": "success" if traj.get("arrived") else "fail",
        "evidence": _text(traj.get("quote")),
        "confidence": 0.5,
        "trajectory": dict(traj),
        "quote_ok": bool(parsed.get("quote_ok")),
    }


def _pipeline_gate(traj, current_place: str) -> dict:
    """P3 门：有 to 且 arrived=true 才 would_write；否则一个字都不写。"""
    from coc import intent_pipeline as _ip
    to = _text((traj or {}).get("to"))
    writable = bool(_ip.trajectory_writable(traj))
    if writable:
        reason = "trajectory"
    elif not isinstance(traj, dict):
        reason = "no_trajectory"
    elif not _text(traj.get("to")):
        reason = "no_destination"
    elif not traj.get("arrived"):
        reason = "arrived_false"
    else:
        reason = "no_trajectory"
    return {
        "would_write": writable, "reason": reason,
        "destination": to, "from_scene": _text(current_place),
        "to_scene": to or _text(current_place),
        "passage": {"type": "none", "owner_scene": None},
        "crossed_scene_boundary": bool(to and to != _text(current_place)),
        "same_scene_noop": False, "movement_type": "enter",
        "place_type": _place_type_of(
            traj.get("place_type") if isinstance(traj, dict) else ""),
        "trajectory": dict(traj) if isinstance(traj, dict) else None,
    }


LOCATION_EVENT_TYPE = "location.trajectory"


# ============================================================
# P3 事件提案 / 提交后落报告（复用 engine.tool_proposal 内核）
# ============================================================
# 分工原则：这里只把「would_write 的事件」登记为 ToolProposal；真正的
# 地点写入仍由唯一 writer ``apply_write`` 完成，且只在 ``commit_round``
# 提交阶段被调用一次。开关法 / 剃刀：复用现有 ProposalScope/commit_round，
# 不新建 location 专用事务层。
def _same_round_location_written(state, round_no: int) -> bool:
    """同轮已写（verifier 标记或 Transfer 兜底）→ True；只读。"""
    r = _round_of(round_no)
    if state is None or r <= 0:
        return False
    try:
        return bool(_round_write_marker(state) == r
                    or _transfer_same_round(state, r))
    except Exception:      # noqa: BLE001 - 只读防呆
        return False


def _location_event_proposal_exists(scope, round_no: int) -> bool:
    """本轮 scope 里是否已有未决的 location.trajectory 事实提案。"""
    if scope is None:
        return False
    r = _round_of(round_no)
    try:
        return any(
            str(getattr(p, "event_type", "") or "") == LOCATION_EVENT_TYPE
            and int(getattr(p, "round_no", 0) or 0) == r
            and str(getattr(p, "status", "") or "") in _tp.OPEN_PROPOSAL_STATUSES
            for p in (getattr(scope, "proposals", ()) or ()))
    except Exception:      # noqa: BLE001 - 坏对象按无提案
        return False


def _record_move_trigger(scope, move_prop, round_no: int,
                         player_input: str = ""):
    """把 pc.interaction move 以 user_input/proposal 写入同一 scope。

    ops 为空：它只触发地点流水线，绝不写事实；若同轮没有 kp_output
    fact_proposal，调用方把它置 pending（proposal_only）。
    """
    if scope is None or not isinstance(move_prop, dict):
        return None
    r = _round_of(round_no)
    for p in (getattr(scope, "proposals", ()) or ()):
        if (str(getattr(p, "event_type", "") or "")
                == _intent_semantic.PC_INTERACTION_EVENT_TYPE
                and str(getattr(p, "source_kind", "") or "")
                == _tp.SOURCE_USER_INPUT
                and int(getattr(p, "round_no", 0) or 0) == r):
            return p
    payload = _interaction_payload(move_prop)
    args = {"payload": copy.deepcopy(payload),
            "quote": _text(move_prop.get("quote"))}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0,
        tool=_intent_semantic.PC_INTERACTION_EVENT_TYPE, args=args)
    prop = _tp.ToolProposal(
        tool=_intent_semantic.PC_INTERACTION_EVENT_TYPE,
        args=args, session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r,
        # location_verifier 是阶段钩子不是 BaseModule；保持旧写面归属
        # engine（与迁移前无 writer_scope 时的 owner 一致）。
        writer="engine", ops=[], evidence=[],
        idempotency_key=key,
        source_kind=_tp.SOURCE_USER_INPUT,
        merge_key=(r, "location", "pc"),
        event_type=_intent_semantic.PC_INTERACTION_EVENT_TYPE)
    scope.add_proposal(prop)
    return prop


def _build_location_fact_proposal(scope, proposal, report: dict, *,
                                  round_no: int, player_input: str,
                                  kp_text: str, rule: dict | None = None):
    """kp_output 轨迹 → fact_proposal（ops 只在提交口调用 apply_write）。"""
    r = _round_of(round_no)
    payload = (dict(proposal.payload)
               if isinstance(getattr(proposal, "payload", None), dict)
               else {})
    quote = _text(getattr(proposal, "quote", ""))
    source = getattr(proposal, "source", None)
    source_kind = _text(getattr(source, "source_kind", ""))
    authority = _text(getattr(source, "authority", ""))
    args = {"trajectory": payload, "quote": quote}
    key = _tp.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=LOCATION_EVENT_TYPE, args=args)
    builder = _tp.ProposalBuilder(
        scope, tool=LOCATION_EVENT_TYPE,
        intent_id=f"location:{r}", args=args,
        writer="engine", call_seq=0, draft_text=_text(kp_text),
        idempotency_key_value=key,
        source_kind=source_kind, authority=authority,
        merge_key=(r, "location", "pc"),
        event_type=LOCATION_EVENT_TYPE)
    builder.add_evidence(quote)
    builder.apply_location_trajectory(
        report, rule=rule, player_input=player_input, kp_text=kp_text)
    return builder.build()


def _settle_trigger_proposal(scope, report: dict):
    """无 kp_output fact_proposal 时，把 user_input move 提案置 pending。"""
    if scope is None or not isinstance(report, dict):
        return None
    pid = _text(report.get("trigger_proposal_id"))
    if not pid:
        return None
    write = report.get("write") if isinstance(report.get("write"), dict) else {}
    if write.get("proposed"):
        return None
    for p in (getattr(scope, "proposals", ()) or ()):
        if (str(getattr(p, "proposal_id", "") or "") == pid
                and str(getattr(p, "status", "") or "")
                in _tp.OPEN_PROPOSAL_STATUSES):
            scope.mark_pending(p, "proposal_only")
            return p
    return None


def _find_committed_location_write(commit_report, proposal_id: str = ""):
    """从本轮回执取 location writer 结果与 trace；无 → (None, [])。"""
    for receipt in (getattr(commit_report, "committed", ()) or ()):
        if proposal_id and str(getattr(receipt, "proposal_id", "")) != proposal_id:
            continue
        for row in (getattr(receipt, "writes", ()) or ()):
            if str((row or {}).get("op") or "") == "apply_location_trajectory":
                return (row.get("result") or {},
                        list(row.get("trace") or []))
    return None, []


def _replay_traces(bus, calls) -> None:
    if bus is None:
        return
    for item in (calls or ()):
        try:
            if isinstance(item, (list, tuple)) and len(item) >= 3:
                bus.trace(str(item[0]), str(item[1]), str(item[2]))
        except Exception:      # noqa: BLE001 - trace 面零阻断
            pass


def _emit_committed_trace(bus, round_no: int, write: dict,
                          report: dict | None = None, path: str = "") -> None:
    if bus is None:
        return
    rep = report if isinstance(report, dict) else {}
    try:
        bus.trace(MODULE_NAME, TRACE_WRITE, json.dumps({
            "round": _round_of(round_no), "source": "intent_pipeline",
            "from": _text(write.get("clock_before")),
            "to": _text(write.get("to")),
            "to_id": _text(write.get("to_id")),
            "via": _text(write.get("via")),
            "portal_created": _text(write.get("portal_created")),
            "created_place": bool(write.get("created_place")),
            "scene": write.get("scene"),
            "rule_target": _text(write.get("rule_target")),
            "path": _text(path), "trajectory": rep.get("trajectory"),
        }, ensure_ascii=False))
    except Exception:      # noqa: BLE001 - trace 面零阻断
        pass


def _store_report_update(state, report: dict) -> None:
    """提交后更新 last 与同轮 rounds 尾项（不重复追加同轮报告）。"""
    _ensure_type(state)
    try:
        rounds = list(state.get_data(STATE_TYPE, ROUNDS_KEY, []) or [])
        r = _round_of((report or {}).get("round"))
        if rounds and isinstance(rounds[-1], dict) \
                and _round_of(rounds[-1].get("round")) == r:
            rounds[-1] = report
        else:
            rounds.append(report)
        state.set_data(STATE_TYPE, ROUNDS_KEY, rounds[-MAX_ROUNDS:],
                       source=MODULE_NAME)
        state.set_data(STATE_TYPE, LAST_KEY, report, source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 报告面零阻断
        pass


def finalize_committed_write(state, round_no: int, result: dict, *,
                             trace_calls=None, report: dict | None = None,
                             bus=None, save: bool = True) -> dict:
    """提交成功后把 writer 结果回填到 verifier 报告 + P4 注入 + trace。

    由 game_loop 的提交后收口调用（延迟提交）或本地直调提交路径调用；
    不写任何地点业务状态，只写 verifier 自有报告 / 注入状态机。
    """
    r = _round_of(round_no)
    res = dict(result) if isinstance(result, dict) else {}
    _replay_traces(bus, trace_calls)
    if report is None:
        try:
            loaded = state.get_data(STATE_TYPE, LAST_KEY, None)
        except Exception:      # noqa: BLE001 - 只读防呆
            loaded = None
        report = copy.deepcopy(loaded) if isinstance(loaded, dict) else None
    if not isinstance(report, dict) or _round_of(report.get("round")) != r:
        report = {"round": r, "pipeline": True}
    report["write"] = copy.deepcopy(res)
    if res.get("applied"):
        ip = None
        try:
            from coc import intent_pipeline as _ip
            ip = _ip
        except Exception:      # noqa: BLE001 - 注入面不可用不影响写面
            ip = None
        path = _text(res.get("to"))
        if ip is not None:
            try:
                path = ip.place_path(state)
            except Exception:      # noqa: BLE001
                pass
            try:
                ip.note_written(state, r, path)
            except Exception:      # noqa: BLE001 - 注入面零阻断
                pass
        report["injection"] = {"path": path, "trajectory": True}
        _emit_committed_trace(bus, r, res, report=report, path=path)
    if save:
        _store_report_update(state, report)
    return report


# ============================================================
# pc.interaction（玩家输入提案）→ P1 移动触发
# ============================================================
def _interaction_payload(proposal) -> dict:
    if not isinstance(proposal, dict):
        return {}
    payload = proposal.get("payload")
    return payload if isinstance(payload, dict) else {}


def _interaction_is_move(proposal) -> bool:
    """只有 asserted+attempted 的 move 提案触发地点流水线；其操作不写事实。"""
    if not isinstance(proposal, dict):
        return False
    payload = _interaction_payload(proposal)
    if _text(payload.get("operation")).lower() != "move":
        return False
    modality = _text(payload.get("modality")
                     or proposal.get("modality")).lower()
    if modality != "asserted":
        return False
    completion = _text(payload.get("completion")).lower() or "attempted"
    return completion == "attempted"


def _interaction_intent_dict(proposal, proposals, round_no: int) -> dict:
    """把 pc.interaction 提案投影成既有报告 ``intent`` 形状 + 新字段。"""
    if not isinstance(proposal, dict):
        return {"kind": "none", "target": "", "quote": "",
                "round": _round_of(round_no), "proposals": list(proposals or [])}
    payload = _interaction_payload(proposal)
    target = _text(payload.get("target"))
    destination = _text(payload.get("destination"))
    return {
        "kind": "move" if _interaction_is_move(proposal) else "none",
        "target": destination or target,
        "quote": _text(proposal.get("quote")),
        "round": _round_of(round_no),
        "type": _text(proposal.get("type")),
        "payload": dict(payload),
        "modality": _text(proposal.get("modality")
                          or payload.get("modality")),
        "completion": _text(payload.get("completion")) or "attempted",
        "confidence": proposal.get("confidence"),
        "provenance": (proposal.get("provenance")
                       if isinstance(proposal.get("provenance"), dict)
                       else {}),
        "proposals": list(proposals or []),
    }


# 系统提示里 intent_pipeline 的实际输出 schema（trajectory 对象）。
# 匹配 ``{"trajectory": {<字段>} | null}``，把 place_type 插进对象本体——
# 不是只在末尾追加 hint（P1b 实测：模型按 schema 输出，schema 无字段就不给）。
_TRAJECTORY_SCHEMA_RE = re.compile(
    r'(\{\s*"trajectory"\s*:\s*\{)([^{}]*?)(\}\s*\|\s*null)')


def _inject_place_type_into_schema(content: str) -> str:
    """把 ``place_type`` 放进系统提示的实际输出 schema（不改 intent_pipeline）。

    schema 已含 place_type 时原样返回（幂等）；枚举与 ``PLACE_TYPE_ENUM`` 同源。
    """
    text = _text(content)

    def _repl(m):
        inner = m.group(2).rstrip()
        if "place_type" in inner:
            return m.group(0)
        sep = "" if inner.endswith(",") else ", "
        return (m.group(1) + inner + sep + '"place_type": "'
                + "|".join(PLACE_TYPE_ENUM) + '"' + m.group(3))

    return _TRAJECTORY_SCHEMA_RE.sub(_repl, text, count=1)


def _location_schema_messages(context: dict) -> list[dict]:
    """location 轨迹 schema 的消息组装（业务域只留 schema；LLM 由内核调）。

    轨迹抽取共享 ``place_type``：把字段写进 intent_pipeline 系统提示里的
    **实际输出 schema**（trajectory 对象内），并保留 ``PLACE_TYPE_FIELD_HINT``
    字段说明；不改 intent_pipeline 本体。缺字段/未知仍按 unknown，不猜 room。
    """
    from coc import intent_pipeline as _ip
    ctx = context if isinstance(context, dict) else {}
    msgs = _ip.build_messages(
        ctx.get("current_place", ""),
        ctx.get("known_places") or [],
        ctx.get("player_input", ""),
        ctx.get("narrative", ""))
    out: list = []
    for msg in (msgs or []):
        out.append(dict(msg) if isinstance(msg, dict) else msg)
    if out and isinstance(out[0], dict) and out[0].get("role") == "system":
        content = _text(out[0].get("content"))
        content = _inject_place_type_into_schema(content)
        if PLACE_TYPE_FIELD_HINT not in content:
            content = content + "\n" + PLACE_TYPE_FIELD_HINT
        out[0]["content"] = content
    return out


def _location_schema_parse(raw: str, source, context: dict):
    """location 轨迹 schema 的解析/逐字校验（仍用 intent_pipeline 解析器）。

    可选 ``place_type`` 从原文轨迹对象保留/校验（缺省/空 → unknown；
    非法 → 解析失败，不伪造、不猜 room）。
    """
    from coc import intent_pipeline as _ip
    ctx = context if isinstance(context, dict) else {}
    kp_text = _text(ctx.get("kp_text"))
    if not kp_text and isinstance(source, _er.Source):
        kp_text = source.quote
    parsed = _ip.parse_output(raw, kp_text)
    traj = parsed.get("traj")
    pt_error = ""
    if isinstance(traj, dict):
        raw_traj = None
        try:
            _blob = extract_json_object(raw or "")
            _obj = json.loads(_blob) if _blob else None
            if isinstance(_obj, dict):
                raw_traj = _obj.get("trajectory")
        except Exception:      # noqa: BLE001 - 原文坏档按无 place_type
            raw_traj = None
        if isinstance(raw_traj, dict):
            val = raw_traj.get("place_type")
            if val is None or (isinstance(val, str) and not val.strip()):
                place_type = "unknown"
            elif not isinstance(val, str):
                pt_error, place_type = "type:place_type", ""
            else:
                place_type = val.strip().lower()
                if place_type not in PLACE_TYPE_ENUM:
                    pt_error, place_type = "enum:place_type", ""
        else:
            place_type = "unknown"
        if not pt_error:
            traj = dict(traj)
            traj["place_type"] = place_type or "unknown"
    proposals: list = []
    meta = {"trajectory": dict(traj) if isinstance(traj, dict) else None,
            "writable": bool(parsed.get("writable"))}
    if isinstance(traj, dict) and not pt_error:
        proposals.append(_er.EventProposal(
            type=LOCATION_EVENT_TYPE,
            payload=dict(traj),
            quote=_text(traj.get("quote")),
            modality="asserted",
            confidence=0.5,
            source=source,
        ))
    return _er.SchemaParseResult(
        json_ok=bool(parsed.get("json_ok")),
        ok=bool(parsed.get("ok")) and not bool(pt_error),
        quote_ok=bool(parsed.get("quote_ok")),
        error=pt_error or _text(parsed.get("error")),
        proposals=proposals,
        meta=meta,
    )


def _route_location_trajectory(proposal, *, state=None, round_no: int = 0,
                               report: dict | None = None,
                               player_input: str = "", kp_text: str = "",
                               bus=None, write_arm: bool = False,
                               scope=None, **_kwargs) -> dict:
    """Router 的 location.trajectory handler：只产事件提案，不直接写。

    gate（quote / would_write / 同轮幂等）保持不变；would_write 为真时把
    location 事件登记进本轮 ProposalScope，真正 ``apply_write`` 由
    ``commit_round`` 在提交阶段调用一次。
    """
    report = report if isinstance(report, dict) else {}
    gate = report.get("gate") if isinstance(report.get("gate"), dict) else {}
    if not gate:
        payload = (proposal.payload
                   if isinstance(getattr(proposal, "payload", None), dict)
                   else {})
        gate = _pipeline_gate(payload, report.get("current_place", ""))
        report["gate"] = gate
    if not write_arm:
        return {"applied": False, "written": False, "reason": "write_arm_off"}
    if not gate.get("would_write"):
        return {"applied": False, "written": False,
                "reason": gate.get("reason") or "not_would_write"}
    if scope is None:
        return {"applied": False, "written": False, "reason": "no_scope"}
    r = _round_of(round_no)
    if _same_round_location_written(state, r):
        return {"applied": False, "written": False,
                "reason": "round_idempotent", "idempotent": True,
                "proposed": False}
    if _location_event_proposal_exists(scope, r):
        return {"applied": False, "written": False,
                "reason": "already_proposed", "proposed": False}
    if not isinstance(proposal, _er.EventProposal):
        return {"applied": False, "written": False, "reason": "not_proposal"}
    rule = report.get("rule") if isinstance(report.get("rule"), dict) else {}
    fact = _build_location_fact_proposal(
        scope, proposal, report, round_no=r, player_input=player_input,
        kp_text=kp_text, rule=rule)
    scope.add_proposal(fact)
    return {"applied": False, "written": False, "reason": "proposed",
            "proposed": True, "proposal_id": fact.proposal_id,
            "source": MODULE_NAME,
            "to": _text(gate.get("destination")),
            "from": _text(gate.get("from_scene")),
            "trajectory": copy.deepcopy(getattr(proposal, "payload", None))}


def _ensure_extract_route_registered() -> None:
    """把 location schema 与 handler 注册进统一内核（幂等）。"""
    if _er.resolve_schema(LOCATION_EVENT_TYPE) is None:
        _er.register_schema(
            LOCATION_EVENT_TYPE,
            build_messages=_location_schema_messages,
            parse=_location_schema_parse,
            requires_fact_authority=True)
    _er.register_handler(
        LOCATION_EVENT_TYPE, _route_location_trajectory,
        requires_fact_authority=True)


_ensure_extract_route_registered()


async def _run_pipeline(state, r: int, report: dict, *, player_input: str = "",
                        kp_text: str = "", llm=None, bus=None,
                        write: bool | None = None, scope=None) -> dict:
    """新流水一轮（P1–P4）；轨迹抽取走统一内核，永不抛。"""
    from coc import intent_pipeline as _ip

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, _clip(detail, 240))
        except Exception:      # noqa: BLE001 - trace 面不影响判定
            pass

    report["write_arm"] = bool(write_enabled() if write is None else bool(write))
    report["pipeline"] = True
    if state is None or r <= 0:
        report["error"] = "no_state_or_round"
        return report
    kp_text = _text(kp_text)
    if not kp_text:
        report["skipped"] = "empty_kp"
        return report
    # ---- P1 玩家输入提案（统一 pc.interaction schema；只触发，不写事实）----
    try:
        report["current_place"] = _read_current_place(state)
    except Exception:      # noqa: BLE001
        report["current_place"] = ""
    proposals = None
    move_prop = None
    try:
        proposals = _er.get_user_interactions(
            round_no=r, player_input=player_input)
    except Exception:      # noqa: BLE001 - 作用域不可用按未提取
        proposals = None
    if proposals is not None:
        # 同轮已由 game_loop 的 pc.interaction 提取过：直接消费，不再调 LLM。
        report["interaction_mode"] = "pc.interaction.context"
        report["interaction_proposals"] = list(proposals)
        report["interaction_extraction"] = {
            "kernel": "engine.extract_route",
            "event_type": _intent_semantic.PC_INTERACTION_EVENT_TYPE,
            "source": "round_context",
            "source_kind": "user_input",
            "authority": "proposal",
            "proposals": len(proposals),
            "llm_calls": 0,
        }
        move_prop = next((p for p in proposals if _interaction_is_move(p)),
                         None)
        intent = _interaction_intent_dict(
            move_prop or (proposals[0] if proposals else None), proposals, r)
        report["intent"] = intent
        reasons = [intent.get("kind") or "none"]
        if move_prop is None and _ip.narrative_forced_hit(kp_text):
            reasons.append("narrative_forced")
        report["trigger_reasons"] = reasons
        triggered = bool(move_prop) or bool(_ip.narrative_forced_hit(kp_text))
    elif _ip.legacy_mode_enabled():
        # 开关回退：离线/mock 或 INTENT_SEMANTIC=0 的旧字面触发（不双跑）。
        report["interaction_mode"] = "legacy_fallback"
        intent = _ip.extract_intent(player_input, r)
        report["intent"] = intent
        report["trigger_reasons"] = [intent.get("kind") or "none"]
        triggered = bool(_ip.should_extract(intent, kp_text))
    else:
        # 真实模式直调（无同轮作用域）：用同一 pc.interaction schema 提取。
        if llm is None:
            report["skipped"] = "no_llm"
            report["error"] = "no_llm"
            trace(TRACE_WARN, f"round={r} 意图流水线无 llm，本轮跳过")
            return report
        session = _text(getattr(state, "session_id", ""))
        interaction_source = _er.Source.user_input(
            position="player_input", round=r, session=session,
            quote=_text(player_input),
            provenance={
                "module": MODULE_NAME,
                "schema": _intent_semantic.PC_INTERACTION_EVENT_TYPE,
                "pipeline": "intent_pipeline",
                "round": r,
            },
        )
        result_u = await _intent_semantic.extract_interaction(
            llm, player_input, context="", temperature=AI_TEMPERATURE,
            timeout=AI_TIMEOUT, max_tokens=AI_MAX_TOKENS,
            round_no=r, session=session)
        report["interaction_mode"] = "pc.interaction.extract"
        report["interaction_source"] = interaction_source.to_dict()
        report["llm_calls"] = int(report.get("llm_calls") or 0) \
            + int(result_u.llm_calls or 0)
        proposals = [p.to_dict() for p in result_u.proposals
                     if isinstance(p, _er.EventProposal)]
        report["interaction_proposals"] = proposals
        report["interaction_extraction"] = {
            "kernel": "engine.extract_route",
            "event_type": _intent_semantic.PC_INTERACTION_EVENT_TYPE,
            "source_kind": "user_input",
            "authority": "proposal",
            "proposals": len(proposals),
            "llm_calls": int(result_u.llm_calls or 0),
            "error": _text(result_u.error),
            "parse_error": _text(result_u.parse_error),
        }
        move_prop = next((p for p in proposals if _interaction_is_move(p)),
                         None)
        intent = _interaction_intent_dict(
            move_prop or (proposals[0] if proposals else None), proposals, r)
        report["intent"] = intent
        report["trigger_reasons"] = [intent.get("kind") or "none"]
        if move_prop is None and _ip.narrative_forced_hit(kp_text):
            report["trigger_reasons"].append("narrative_forced")
        triggered = bool(move_prop) or bool(_ip.narrative_forced_hit(kp_text))
        if report["interaction_extraction"]["error"]:
            trace(TRACE_WARN, f"round={r} 玩家输入 pc.interaction 抽取异常"
                              f"（{report['interaction_extraction']['error']}）")
        elif report["interaction_extraction"]["parse_error"]:
            trace(TRACE_WARN, f"round={r} 玩家输入 pc.interaction 解析不通过"
                              f"（{report['interaction_extraction']['parse_error']}）")
    report["triggered"] = triggered
    report["candidate"] = triggered
    # P1 的 user_input move 只作为 proposal 进入同一 RoundChangeSet（无 ops）；
    # 只有 P3 的 kp_output fact_proposal 才携带 location 写 op。
    if scope is not None and move_prop is not None \
            and _interaction_is_move(move_prop):
        trigger_prop = _record_move_trigger(
            scope, move_prop, r, player_input=player_input)
        if trigger_prop is not None:
            report["trigger_proposal_id"] = trigger_prop.proposal_id
    if not triggered:
        report["skipped"] = "no_move_intent"
        report["gate"] = {"would_write": False, "reason": "no_move_intent"}
        return report
    # ---- P2 轨迹抽取（整段叙事；统一内核 Source→Extraction）--------
    narrative = kp_text if _ip.full_narrative_default() else select_narrative(kp_text)
    report["narrative"] = narrative
    report["narrative_chars"] = len(narrative)
    report["narrative_truncated"] = narrative != kp_text
    try:
        known = _read_known_places(state, report["current_place"],
                                   kp_text, player_input)
    except Exception:      # noqa: BLE001
        known = []
    report["known_places"] = known
    report["known_place_names"] = [e.get("name") for e in known]
    report["player_request"] = _clip(player_input)
    if llm is None:
        report["skipped"] = "no_llm"
        report["error"] = "no_llm"
        trace(TRACE_WARN, f"round={r} 意图流水线无 llm，本轮跳过")
        return report

    # 来源合同：只有 KP 输出才是事实提案的 authority（用户输入只作 P1
    # 触发先验，不进入事实提案；quote 是整段 KP 原文，供逐字校验）。
    source = _er.Source.kp_output(
        position="kp_narrative",
        round=r,
        session=_text(getattr(state, "session_id", "")),
        quote=kp_text,
        provenance={
            "module": MODULE_NAME,
            "schema": LOCATION_EVENT_TYPE,
            "pipeline": "intent_pipeline",
            "current_place": report["current_place"],
            "player_request": report["player_request"],
        },
    )
    report["source"] = source.to_dict()
    context = {
        "current_place": report["current_place"],
        "known_places": known,
        "player_input": player_input,
        "narrative": narrative,
        "kp_text": kp_text,
    }
    report["llm_calls"] = int(report.get("llm_calls") or 0) + 1
    usage_before = _usage_snapshot()
    t0 = time.monotonic()
    result = await _er.extract_events(
        llm, source, LOCATION_EVENT_TYPE, context=context,
        timeout=AI_TIMEOUT, temperature=AI_TEMPERATURE,
        max_tokens=AI_MAX_TOKENS)
    report["latency_ms"] = int((time.monotonic() - t0) * 1000)
    usage_after = _usage_snapshot()
    report["usage"] = _usage_delta(usage_before, usage_after)
    report["cost_cny"] = cost_cny(report["usage"])
    report["raw_text"] = result.raw
    report["json_ok"] = bool(result.json_ok)
    report["schema_ok"] = bool(result.ok)
    report["parse_error"] = _text(result.parse_error)
    report["quote_ok"] = bool(result.quote_ok)
    report["extraction"] = {
        "kernel": "engine.extract_route",
        "event_type": LOCATION_EVENT_TYPE,
        "source_kind": source.source_kind,
        "authority": source.authority,
        "proposals": len(result.proposals),
        "llm_calls": int(result.llm_calls or 0),
    }
    if result.error:
        report["error"] = _text(result.error)
        if result.error == "timeout":
            trace(TRACE_WARN, f"round={r} 轨迹抽取超时（{AI_TIMEOUT}s）")
        else:
            trace(TRACE_WARN, f"round={r} 轨迹抽取异常"
                              f"（{_text(result.error)}）")
    proposal = next((p for p in result.proposals
                     if isinstance(p, _er.EventProposal)), None)
    traj = (dict(proposal.payload)
            if proposal is not None and isinstance(proposal.payload, dict)
            else None)
    parsed = {"quote_ok": bool(result.quote_ok), "ok": bool(result.ok)}
    report["trajectory"] = dict(traj) if isinstance(traj, dict) else None
    if proposal is not None:
        report["event_proposal"] = proposal.to_dict()
    if traj is not None:
        report["pred"] = _pipeline_pred(traj, parsed)
    report["gate"] = _pipeline_gate(traj, report["current_place"])
    gate = report["gate"]
    if report["parse_error"]:
        trace(TRACE_WARN, f"round={r} 轨迹 JSON/校验不通过"
                          f"（{report['parse_error']}），不写")
    # ---- P3 路由 + 写面：无提案不路由；有提案经统一 Router 分派 --------
    if proposal is None:
        if not report["write_arm"]:
            report["write"] = {"applied": False, "written": False,
                               "reason": "write_arm_off"}
            return report
        report["write"] = {"applied": False, "written": False,
                           "reason": gate.get("reason") or "not_would_write"}
        trace(TRACE_SHADOW, f"round={r} 无轨迹/未到达 → 零写入"
                            f"（{report['write']['reason']}）")
        return report
    routed = _er.dispatch(
        proposal, state=state, round_no=r, report=report,
        player_input=player_input, kp_text=kp_text, bus=bus,
        write_arm=report["write_arm"], scope=scope)
    report["route"] = {
        "ok": bool(routed.ok),
        "event_type": _text(routed.event_type),
        "reason": _text(routed.reason),
    }
    if not routed.ok:
        report["write"] = {"applied": False, "written": False,
                           "reason": _text(routed.reason) or "route_denied"}
        trace(TRACE_WARN, f"round={r} 事件路由拒绝"
                          f"（{report['write']['reason']}）")
        return report
    report["write"] = (routed.result if isinstance(routed.result, dict)
                       else {"applied": False, "written": False,
                             "reason": "handler_no_result"})
    if not report["write_arm"]:
        return report
    if report["write"].get("proposed"):
        # proposal 已进本轮 scope；apply_write / P4 注入 / write trace 等
        # commit_round 提交成功后由 finalize_committed_write 统一收口。
        return report
    if report["write"].get("applied"):
        # 兼容外部 handler 直接返回 applied 的旧形态；正常 P3 不走这里。
        return report
    if not gate.get("would_write"):
        trace(TRACE_SHADOW, f"round={r} 无轨迹/未到达 → 零写入"
                            f"（{_text(report['write'].get('reason'))}）")
    else:
        trace(TRACE_WRITE, f"round={r} 轨迹 would_write 但写面拒写："
                           f"{_text(report['write'].get('reason'))}")
    return report


# ============================================================
# 跑一轮检定
# ============================================================
async def run_verifier(state, round_no: int, *, player_input: str = "",
                       kp_text: str = "", llm=None, bus=None,
                       rule=None, current_place: str = "",
                       known_places=None, candidate_destinations=None,
                       save: bool = True, write: bool | None = None,
                       scope=None) -> dict:
    """跑一轮地点语义检定；返回报告 dict，永不抛异常。

    ``rule=None`` → 读本轮 ``scene_graph.last``；显式传 dict（含 ``{}``）→
    用传入规则（回放可传 raw 里的 sg_last，不重算规则）。
    ``known_places`` 兼容旧 ``list[str]``，也接受带 ``parent/subplaces`` 的
    ``list[dict]``；``candidate_destinations`` 显式给出时不再自建（测试/复核）。
    ``save=True`` 落 ``state.typed_data.location_verifier``；``save=False`` 供
    离线复核。
    ``write``：``None`` → 按开关（``LOCATION_VERIFIER_WRITE ∧
    LOCATION_SCENE_GRAPH_ENABLED``）；``True`` → 本轮在 ``would_write`` 时生成
    event proposal，由本轮 ``scope`` 的 ``commit_round`` 在提交阶段调用唯一
    writer；``False`` → 纯只报告（不写 clock/图/实体/条目）。写入门控与只报告
    门控是**同一个** ``would_write``。
    ``scope``：本轮已有 ProposalScope（通常由 game_loop/hook 传入）；缺省且
    ``write`` 生效时创建最小 location 专用 scope 并在本轮结束时 commit，
    仍走同一个 ``commit_round``。
    """
    r = _round_of(round_no)
    local_scope = None
    report: dict = {
        "round": r, "triggered": False, "candidate": False,
        "trigger_reasons": [], "skipped": "",
        "current_place": "", "current_trust": "reference_only",
        "known_places": [], "known_place_names": [],
        "candidate_destinations": [], "player_request": "",
        "target": "", "narrative": "", "narrative_chars": 0,
        "narrative_truncated": False,
        "model": _text(getattr(config, "LLM_MODEL", "")),
        "temperature": AI_TEMPERATURE, "max_tokens": AI_MAX_TOKENS,
        "llm_calls": 0, "latency_ms": 0, "usage": {}, "cost_cny": 0.0,
        "raw_text": "", "json_ok": False, "schema_ok": False,
        "parse_error": "", "pred": None, "gate": {}, "rule": {},
        "compare": {"agree": {}, "divergence": []}, "error": "",
        "write_arm": False, "write": None, "conflict": {},
    }

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, _clip(detail, 240))
        except Exception:      # noqa: BLE001 - trace 面不影响判定
            pass

    try:
        if state is None or r <= 0:
            report["error"] = "no_state_or_round"
            return report
        kp_text = _text(kp_text)
        if not kp_text:
            report["skipped"] = "empty_kp"
            return report

        # 开关 1 → 新流水（旧路径保留，可旁路；
        # 开关 0 时本分支一次判断都不进，旧路径逐字现状）。
        if _intent_pipeline_on():
            do_write = write_enabled() if write is None else bool(write)
            run_scope = scope
            if run_scope is None and do_write:
                # 无本轮 scope（直调/离线验收入口）→ 最小 location 专用
                # ProposalScope；仍走同一 commit_round，不新建事务层。
                local_scope = _tp.ProposalScope(
                    session_id=_text(getattr(state, "session_id", "")),
                    round_no=r, state=state, rules=None)
                run_scope = local_scope
            rep = await _run_pipeline(
                state, r, report, player_input=player_input, kp_text=kp_text,
                llm=llm, bus=bus, write=write, scope=run_scope)
            # 无 kp_output fact_proposal：user_input move 提案进入 pending
            # （只触发不写；不在提交口调用 writer）。
            _settle_trigger_proposal(run_scope, rep)
            if local_scope is not None \
                    and (rep.get("write") or {}).get("proposed"):
                # 直调路径没有外层 game_loop 的 S6；在本轮收口处走同一个
                # commit_round 提交（apply_write 仍只由 commit 调一次）。
                try:
                    commit_rep = _tp.commit_round(
                        local_scope, kp_text, state=state)
                except Exception as exc:      # noqa: BLE001
                    rep["write"] = {
                        "applied": False, "written": False,
                        "reason": f"commit_exception:{type(exc).__name__}: {exc}"}
                else:
                    pid = _text((rep.get("write") or {}).get("proposal_id"))
                    result, traces = _find_committed_location_write(
                        commit_rep, pid)
                    if result is None:
                        reason = ""
                        for entry in (getattr(commit_rep, "rejected", ()) or ()):
                            if not pid or _text(entry.get("proposal_id")) == pid:
                                reason = _text(entry.get("reason"))
                                break
                        if not reason:
                            for entry in (getattr(commit_rep, "pending", ()) or ()):
                                if not pid or _text(entry.get("proposal_id")) == pid:
                                    reason = _text(entry.get("reason"))
                                    break
                        reason = (reason or _text(getattr(commit_rep, "error", ""))
                                  or "commit_not_applied")
                        rep["write"] = {"applied": False, "written": False,
                                        "reason": reason}
                    else:
                        finalize_committed_write(
                            state, r, result, trace_calls=traces,
                            report=rep, bus=bus, save=False)
            return rep

        # ---- 规则 / 上下文（只读）-------------------------------------
        rule_available = False
        if rule is None:
            rule_obj = _read_rule(state, r)
            rule_available = bool(rule_obj)
        else:
            rule_obj = rule if isinstance(rule, dict) else {}
            rule_available = bool(rule_obj) and (
                "round" not in rule_obj or _round_of(rule_obj.get("round")) == r)
            if not rule_available:
                rule_obj = {}
        report["rule"] = _rule_summary(rule_obj)
        report["rule"]["available"] = bool(rule_available)
        # decision 被定为 verifier_pending
        # 的分叉点补一条留痕。放在规则刚读出、**任何 skip/分流之前**——pending 轮
        # 即使本轮 verifier 不触发/无叙事/无 llm 也要留痕。只加记录，不动条件与
        # 返回值；开关 LOC_FAIL_TRACE 缺省关 = 零写入；异常只 warn。
        if _text(rule_obj.get("decision")) == "verifier_pending":
            try:
                trace_pending(r, rule_obj, report)
            except Exception as _ct_e:      # noqa: BLE001 - 留痕面零行为
                print(f"[coord_trace] warn T3 pending 留痕异常"
                      f"（主流程不受影响）: {type(_ct_e).__name__}: "
                      f"{_ct_e}", flush=True)

        if current_place:
            report["current_place"] = _text(current_place)
        else:
            report["current_place"] = _read_current_place(state)
        if known_places is None:
            entries = _read_known_places(state, report["current_place"],
                                         kp_text, player_input)
        else:
            entries = _normalize_known_places(known_places, state)
        report["known_places"] = entries
        report["known_place_names"] = [e["name"] for e in entries]
        report["player_request"] = _clip(player_input)

        reasons = _candidate_from_rule(
            rule_obj if rule_available else {}, state, player_input, kp_text)
        report["trigger_reasons"] = reasons
        report["candidate"] = bool(reasons)
        if not reasons:
            report["skipped"] = "not_candidate"
            return report

        report["triggered"] = True
        # 「两开关联动」：开关 × 生效提示词错配 →
        # 拒绝本臂启动并 warn（不进 LLM、不写、不落判定）。缺省 0 时零行为。
        if boundary_derive_enabled():
            ok, why = check_switch_prompt_consistency()
            if not ok:
                report["error"] = "switch_prompt_mismatch"
                report["skipped"] = "switch_prompt_mismatch"
                try:
                    print(f"[location_verifier] warn round={r} 开关/提示词"
                          f"错配，拒绝启动：{why}", file=sys.stderr, flush=True)
                except Exception:      # noqa: BLE001
                    pass
                trace(TRACE_WARN, f"round={r} 开关/提示词错配，拒绝启动：{why}")
                return report
        req = rule_obj.get("request") if isinstance(rule_obj.get("request"),
                                                    dict) else {}
        target = _text(req.get("dest"))
        if not target:
            try:
                parsed = _sg.parse_request(state, player_input)
                target = _text((parsed or {}).get("dest"))
            except Exception:      # noqa: BLE001
                target = ""
        report["target"] = target
        if candidate_destinations is None:
            report["candidate_destinations"] = _build_candidate_destinations(
                state, report["known_places"], report["current_place"],
                target, player_input, kp_text)
        else:
            cands: list[str] = []
            for item in candidate_destinations:
                s = _text(item)
                if s and s not in cands:
                    cands.append(s)
            report["candidate_destinations"] = cands[:MAX_CANDIDATES]
        narrative = select_narrative(kp_text)
        report["narrative"] = narrative
        report["narrative_chars"] = len(narrative)
        report["narrative_truncated"] = narrative != kp_text
        if not narrative:
            report["skipped"] = "no_narrative"
            return report

        if llm is None:
            report["skipped"] = "no_llm"
            report["error"] = "no_llm"
            trace(TRACE_WARN, f"round={r} 无 llm 实例，本轮跳过")
            return report

        # ---- 一次短 JSON 调用 -----------------------------------------
        call_llm = llm
        if hasattr(call_llm, "fork"):
            call_llm = call_llm.fork()
        messages = build_messages(report["current_place"],
                                  report["known_places"],
                                  player_input, narrative,
                                  report["candidate_destinations"])
        report["llm_calls"] = 1
        usage_before = _usage_snapshot()
        t0 = time.monotonic()
        raw = ""
        try:
            raw = await asyncio.wait_for(_call_llm(call_llm, messages),
                                         timeout=AI_TIMEOUT)
        except asyncio.TimeoutError:
            report["error"] = "timeout"
            trace(TRACE_WARN, f"round={r} 地点语义检定超时（{AI_TIMEOUT}s）")
        except Exception as e:      # noqa: BLE001 - 检定异常不阻断本轮
            report["error"] = f"llm_exception:{type(e).__name__}: {e}"
            trace(TRACE_WARN, f"round={r} 地点语义检定异常"
                              f"（{type(e).__name__}: {e}）")
        report["latency_ms"] = int((time.monotonic() - t0) * 1000)
        usage_after = _usage_snapshot()
        report["usage"] = _usage_delta(usage_before, usage_after)
        report["cost_cny"] = cost_cny(report["usage"])
        report["raw_text"] = raw

        parsed = parse_output(raw)
        report["json_ok"] = bool(parsed["json_ok"])
        report["schema_ok"] = bool(parsed["schema_ok"])
        report["parse_error"] = _text(parsed["parse_error"])
        pred = parsed["obj"] if parsed["json_ok"] else None
        # 开关开 → 按树补 boundary 四字段（+movement_type），
        # 再把完整帧交给既有 gate（gate 判定分支未改）。补失败 → 落错误、不写。
        if pred is not None and boundary_derive_enabled():
            try:
                pred = derive_boundary_fields(
                    state, pred, report["current_place"],
                    narrative=narrative, request_target=target)
                report["boundary_derived"] = True
                report["derive"] = {
                    "from_scene": pred.get("from_scene"),
                    "to_scene": pred.get("to_scene"),
                    "crossed_scene_boundary": pred.get(
                        "crossed_scene_boundary"),
                    "passage": pred.get("passage"),
                    "tree_relation": pred.get("tree_relation"),
                    "container": pred.get(CONTAINER_KEY),
                    "container_used": bool(pred.get("container_used")),
                }
            except Exception as _dv_e:      # noqa: BLE001 - 补字段失败不写
                pred = None
                report["error"] = (f"derive_failed:"
                                   f"{type(_dv_e).__name__}: {_dv_e}")
                trace(TRACE_WARN, f"round={r} boundary 程序补字段失败"
                                  f"（{type(_dv_e).__name__}: {_dv_e}），不写")
        report["pred"] = pred
        if pred is not None:
            gate = evaluate_gate(state, pred, kp_text, narrative,
                                 report["current_place"],
                                 report["known_places"],
                                 player_input=player_input,
                                 request_target=target)
            report["gate"] = gate
            report["compare"] = _compare(report["rule"], gate, pred)
            # destination 解析不出 →
            # 本轮退回原逻辑，单独留一条 trace（开关关时该字段不存在，零行为）。
            if gate.get("gate_by_dest_unresolved"):
                _bd = gate.get("gate_by_dest") or {}
                trace("gate_by_dest_unresolved",
                      f"round={r} destination=「{_text(pred.get('destination'))}」"
                      f"解析不出（{_text(_bd.get('reason')) or 'unresolved'}）"
                      f"→ 退回原 gate")
            trace(TRACE_SHADOW, json.dumps({
                "round": r,
                "current": report["current_place"],
                "candidates": report["candidate_destinations"],
                "target": target,
                "reasons": reasons,
                "pred": {k: pred.get(k) for k in
                         ("is_pc_movement", "from_scene", "to_scene",
                          "passage", "crossed_scene_boundary",
                          "movement_type", "destination", "place_type",
                          "container", "result", "evidence", "confidence")},
                "would_write": bool(gate.get("would_write")),
                "from_scene": gate.get("from_scene", ""),
                "to_scene": gate.get("to_scene", ""),
                "passage": gate.get("passage") or {},
                "crossed_scene_boundary": bool(
                    gate.get("crossed_scene_boundary")),
                "same_scene_noop": bool(gate.get("same_scene_noop")),
                "gate_by_dest": gate.get("gate_by_dest") or {},
                "target_type": gate.get("target_type", ""),
                "place_type": gate.get("place_type", ""),
                "destination_in_evidence": bool(
                    gate.get("destination_in_evidence")),
                "change_ok": bool(gate.get("change_ok")),
                "suspect": bool(gate.get("suspect")),
                "microplace": bool(gate.get("microplace")),
                "microplace_word": gate.get("microplace_word", ""),
                "same_place_alias": bool(gate.get("same_place_alias")),
                "rule": {k: report["rule"].get(k) for k in
                         ("decision", "to", "write")},
                "divergence": report["compare"].get("divergence") or [],
            }, ensure_ascii=False))
        else:
            report["gate"] = {"would_write": False,
                              "reason": report["parse_error"] or "no_pred"}
            trace(TRACE_WARN, f"round={r} 地点语义检定 JSON 不通过"
                              f"（{report['parse_error']}）")

        # ---- 写入面 -------------
        # 同一个 would_write：真 → 唯一写入（clock/Place/Transfer/Portal/scene）；
        # 假 → 保留旧 place（不自动纠错/回退），规则候选指向别处只标 suspect。
        do_write = write_enabled() if write is None else bool(write)
        report["write_arm"] = bool(do_write)
        if do_write:
            got = report.get("gate") if isinstance(report.get("gate"), dict) else {}
            if got.get("would_write"):
                report["write"] = apply_write(
                    state, r, report, player_input=player_input,
                    kp_text=kp_text, rule=rule_obj, bus=bus)
                if report["write"].get("applied"):
                    trace(TRACE_WRITE, json.dumps({
                        "round": r,
                        "from": report["write"].get("clock_before"),
                        "to": report["write"].get("to"),
                        "to_id": report["write"].get("to_id"),
                        "via": report["write"].get("via"),
                        "portal_created": report["write"].get("portal_created"),
                        "created_place": report["write"].get("created_place"),
                        "scene": report["write"].get("scene"),
                        "rule_target": report["write"].get("rule_target"),
                    }, ensure_ascii=False))
                else:
                    # 失败留痕（只写留痕，不改判定）：
                    # updated=false → 落「为什么没写」（同地守卫/被覆盖/无写面/
                    # 待兑现未到）；开关 LOC_FAIL_TRACE 缺省关 = 零写入。
                    try:
                        trace_write_fail(r, report)
                    except Exception as _ct_e:      # noqa: BLE001 - 留痕面零行为
                        print(f"[coord_trace] warn T3 兑现失败留痕异常"
                              f"（主流程不受影响）: {type(_ct_e).__name__}: "
                              f"{_ct_e}", flush=True)
            else:
                report["write"] = {"applied": False, "written": False,
                                   "reason": "not_would_write"}
                # 失败留痕（同上，无写面一支）
                try:
                    trace_write_fail(r, report)
                except Exception as _ct_e:      # noqa: BLE001 - 留痕面零行为
                    print(f"[coord_trace] warn T3 兑现失败留痕异常"
                          f"（主流程不受影响）: {type(_ct_e).__name__}: "
                          f"{_ct_e}", flush=True)
                conflict = _maybe_mark_conflict(state, r, report, rule_obj, bus)
                if conflict:
                    report["conflict"] = conflict
    except Exception as e:      # noqa: BLE001 - 检定异常不阻断本轮
        report["error"] = f"{type(e).__name__}: {e}"
        trace(TRACE_WARN, f"round={r} location_verifier 异常"
                          f"（{type(e).__name__}: {e}），本轮跳过")
    finally:
        if save:
            _save_report(state, report)
    return report


# ============================================================
# 接线：pre_persist 2.17（scene_graph 2.16 之后）
# ============================================================
async def location_verifier_hook(ctx):
    """阶段钩子：移动候选轮做一次地点语义检定（开关缺省 0）。

    触发门：开关开（SHADOW ∨ WRITE）∧ 非 OOC 轮 ∧ round_no>0 ∧ KP 非空 ∧
    候选非空。关态首行返回：零读取、零 LLM、零写入、零 trace（开关法）。
    开态每轮最多 1 次 stream_chat；``would_write`` 时把事件登记进本轮
    ProposalScope，由 game_loop 的提交口调唯一 writer。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False):
        return
    state = getattr(ctx, "state", None)
    if state is None:
        return
    round_no = _round_of(getattr(ctx, "round_no", 0))
    if round_no <= 0:
        return
    # Phase5b：本轮 location 候选/轨迹已在提交点前（2.0 后 / 2.1 前）抽取并
    # 随唯一 scope 提交；原位置的 2.17 钩子只读结果/按标记跳过，不重复调 LLM、
    # 不重复登记提案（标记由 game_loop 前移时写入同一 ctx）。
    if int(getattr(ctx, "location_precommitted_round", 0) or 0) == round_no:
        return
    kp_text = _text(getattr(ctx, "round_text", ""))
    if not kp_text or kp_text.lstrip().startswith("//"):
        return
    player_input = _text(getattr(ctx, "player_input", ""))
    # 优先复用本轮已有 scope（game_loop 在 TOOL_TWO_PHASE_ENABLED=1 时传
    # gateway 的工具 scope；默认关态传最小 location scope）。兼容直接调用
    # hook 的旧测试/入口：无 ctx.proposal_scope 时退回 gateway 只读访问口。
    scope = getattr(ctx, "proposal_scope", None)
    if scope is None:
        gateway = getattr(ctx, "gateway", None)
        getter = getattr(gateway, "current_proposal_scope", None)
        if callable(getter):
            try:
                scope = getter()
            except Exception:      # noqa: BLE001 - 取不到按无 scope
                scope = None
    rep: dict = {}
    try:
        rep = await run_verifier(
            state, round_no, player_input=player_input, kp_text=kp_text,
            llm=getattr(ctx, "llm", None), bus=getattr(ctx, "bus", None),
            scope=scope)
    except Exception as e:      # noqa: BLE001 - 旁路绝不阻断本轮
        try:
            ctx.bus.trace(MODULE_NAME, TRACE_WARN,
                          f"round={round_no} location_verifier 异常"
                          f"（{type(e).__name__}: {e}），本轮跳过")
        except Exception:       # noqa: BLE001
            pass
    finally:
        try:
            ctx.llm_calls = int(getattr(ctx, "llm_calls", 0) or 0) \
                + int((rep or {}).get("llm_calls") or 0)
        except Exception:       # noqa: BLE001 - 观测面失败不影响本轮
            pass


# 开关 × 提示词联动启动自检（单独开必须拒绝启动并
# warn」）：生效提示词的字段集与 LOC_DERIVE_BOUNDARY 错配 → 打印 warn 并抛
# RuntimeError，进程导入即失败（不带着错配运行）。正常缺省/正常开启都通过；
# 只有「改了提示词常量却没同步开关/解析」这类错配会被拦下。
startup_check()
