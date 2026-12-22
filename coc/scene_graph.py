# -*- coding: utf-8 -*-
"""场景图：Place / Portal / Transfer

定位
----
A（``coc.location_authority``）的证据面是 claim 报告；B 的证据面是玩家输入
（请求）+ KP 叙事（判定）。

    玩家输入 = 请求目的地
    → 当前 place（clock.now.place / 本模块 graph.placement）
    → KP 叙事否决（锁 / 被拦 / 半路 / 断 / 退回 …）
    → KP 叙事到达证据（目的地名，或玩家侧到达动作）
    → 有通行构件证据且同场景/父子：建单边 Portal（from→to 只存一条）
    → 否则 fallback：只记 Transfer 事件，不建边
    → 写 clock.now.place（成功后才推进 graph.placement）

硬约束
------
- 程序不凭图自动转移：只有「请求 ∧ 无否决 ∧ KP 到达证据」才动；图上已有边、
  本轮无请求/被否决 → 一律不动。
- 请求≠到达：KP 没有到达证据 → 不写。到达证据只认字面：目的地名/别名/门名
  出现在 KP，或 KP 里有玩家侧位移动词（NPC 位移不算）。
- fallback 不建边：``via=ad_hoc`` 的 Transfer 只落自有报告与 trace，不写
  portals。
- 单边存：portal key = ``from_id->to_id``，不建反向；重复请求同向幂等。
- 每轮 ≤1 Transfer：一次 ``evaluate_round`` 只处理最后一次请求。

到达证据边界
------------
- 别名归一：``仓库``→``七号仓库``、``仓库门口``→``七号仓库门口``，只在
  已有 place 上归一（优先复用，不新建同义节点），报告记 ``alias_resolved``。
- veto 范围：``断了/塌了`` 只在路径句里否决（路/桥/绳/梯/墙/门/道…）；
  KP 同时有到达证据（下来/到楼下/落在…）时到达优先，不因「木梯往下断了」
  否定已到一楼。
- 位置词：除目的地名/位移动词外，允许 ``上去/下来/上楼/下楼/楼上/楼下/
  隔层/屋内/门外``；这些位置词必须绑定 PC（同句你/我/PC 名），不凭景名。
- 翻越：攀爬/翻越请求必须有 ``落到/站稳/翻过去/到了``；``翻上/爬上/墙头``
  不算，同句出现失败信号（另找法子 / 墙头还在头顶 / 滑下来…）不算；失败
  不建边、不写 place。

运动污染过滤
------------
``evaluate_round`` 在解析请求之后、判到达之前，先调 ``coc.motion_filter``：
- 引号剥离：``「」/“”/""`` 内文本不进运动证据；原文仍保留在报告/事件引文里，
  KP 面不改；
- 主语绑定：第三人称（他/她/他们/NPC 名）与无 PC 主语延续的句子不进；
  身体/视角（手/脚/眼/视线/抬头/低头…）不是整个人 → 不进；
- 回忆/假设（想起/记得/如果/仿佛/像/梦/回忆…）→ 不进；
- 义务/未然/否定：必须/应该/要/将/会/得 + 位移，或位移被没/未/不/别/无
  紧邻否定 → 不进；
- 把字句/被动：把/将/被 近旁有 PC 且分句有位移词 → PC 是宾语，
  ``object_pc_dropped``；调用方只在 PC 主语分句有落点（落到/站稳/到了…）时
  记 Transfer，且不建边（``object_pc=True``）；
- 纯场景（无 PC 主语的“是/有/一片/墙上/光落在…）→ 不当到达；只作
  ``implicit_candidates``。仅当同轮另有 PC 位移动词时，才把场景句并入
  ``arrival_text`` 作隐含到达候选。

只用过滤后的 ``arrival_text`` 判到达；路径否决用 ``quote_stripped``（台词不
否决 PC，场景里的“断了/塌了”仍可见）。过滤计数与样例落
``scene_graph.last.filter``，并按 ``quoted_dropped / third_person_dropped /
body_view_dropped / modality_dropped / object_pc_dropped`` 五类 trace。
不改变请求解析：玩家输入仍走既有 ``parse_request``，过滤器不生成/不改写请求。

地点纠错
--------
每轮（pre_persist 2.16，写完 clock 之后）比较 ``clock.now.place`` 与 KP 叙事
里同句有 PC 的地点名（已登记 place 全名 + 少量可辨识单字核心，如
「海边灯塔→塔」；纯字面，不做语义）：
- 地点提及只认前边界：occurrence 前一字必须是句首/标点/空白/地点介词或
  功能词（在到进入出从向往朝沿于是的了着靠离过）；更长词内部子串
  （「黑缝里」中的「缝里」）不算；
- 无兼容提及且连续 ``LOC_SUSPECT_STREAK``（=2）轮 → 写
  ``scene_graph.loc.suspect=True`` + trace ``scene_graph_location_suspect``；
  不自动改 clock.place，只在事实块「地点：」行改注 ``LOC_PENDING_TEXT``
  （"地点待确认"），停注错误地点行；
- KP 与 clock 连续 ``LOC_CLEAR_STREAK``（=2）轮一致 → 清 suspect（不动地点）；
- ``// 地点不对，我们在X``（OOC 轮也生效）→ 写 clock.now.place + 图 placement，
  记 ``user_correction`` 进 ``scene_graph.loc.corrections``（截尾 20 条），清
  suspect；不新建 place（已有则复用，没有只记名字，交给后续到达判定建）。

微地点归属
----------
``MICROPLACE_WORDS``（棚左角/滩涂/堤岸/墙头/门帘/公房/公事房/护墙/墙角/
梯脚/窗边/柜台前/墙根/门框）是同一 Place 内的方位/部位，不是新 Place：
- 请求目的地命中微地点 → 到达证据仍按微地点原文判（KP 字面），但写入目标
  改成 current / 最近父地点（去词后基名走既有 exact/suffix/别名解析）；
- 报告 ``microplace=true`` + ``microplace_word`` + ``microplace_target``；
- 不建微地点 Place、不建边（``via=ad_hoc``、fallback=True）；
- 有 PC 真位移且父地点与 current 不同 → 才写父地点；父=current → same_place
  不写（净零）；无 current/父 → ``microplace_no_parent`` 不写。
词表只做字面后缀匹配，不猜语义；「公事房」是同一微地点在实际文案里的写法，
一并收。

请求目的地归一 / Place 名校验
-----------------------------
``parse_request`` 的 ``raw_dest`` 先过 ``normalize_destination``：在
要/买/找/问/说/拿/喝/吃/看/叫 处截断，只留动作词之前的地点短语
（``柜台前要一壶茶`` → ``柜台前``；``去仓库拿钥匙`` → ``仓库``）；截断后为空
→ ``raw_dest``/``dest`` 均为空，调用方按 ``unresolved`` 不写。
``_place_name_reject`` 的字面闸：长度 > 12、含动作词、以动作字
（要/买/拿/喝/吃/看/说）结尾 → 不建 Place；微位置词同样不进 Place。
已登记 place 仍走 ``_exact_granular`` 先复用，不受此闸影响。
``MICROPLACE_WORDS`` 含 ``门边``：柜台前/门边/墙根/窗边/梯脚等归
current/最近父地点，不建 Place、不建边（既有微地点分支）。
设计理由：只做字面切分/长度/词表，不判断「这句是不是真地名」；切不出就不写，
不替玩家补目的地；复用同一份词表与写入原语；切空/超长/未知 → 跳过，不抛；
``raw_dest``/``dest``/``microplace_*`` 逐字落报告可复算。

地点 micro 边界 / 同地别名
--------------------------
- micro 边界：落点是「父地点 + 底/根/边/角/头」→ 同一 Place 内的方位/部位，
  归父、不建 Place、不建边。词表含 ``桥底/桥底下/桥底边/栈桥底/栈桥底下/
  栈桥底边/后墙根/街尾/护墙那头``；通用规则只在去掉后缀后的基名是已登记
  place 时成立（``栈桥底`` → 栈桥；``后墙根`` → 后墙），所以 ``码头``（基名
  「码」不足两字）与 ``栈桥尽头``（``MICROPLACE_KEEP``，是 place）不会被误拆。
  ``_place_name_reject(state=...)`` 同步拒建微地点名。
- 同地别名归一：``same_place_alias`` 去掉修饰（海边/七号/观潮）与门后缀
  （门口/门前/门边/门）后，与 current 同核 → ``decision=same_place_alias``
  no-op（不建同义节点、不写 clock）；与其它已登记 place 同核 → 复用该名。
  门粒度必须相同（``七号仓库`` ≠ ``仓库门口``），避免把「进门」吞成
  「已在门口」。报告落 ``alias_resolved{raw, canonical, same_as_current}``。

写入规则
--------
- ``棚门口/棚门`` 进 ``MICROPLACE_WORDS``：它们是门房的门口（同一门房内的
  微位置），不是「七号仓库门口」；命中后归 current、不写、不建边。
- ``门房`` 进 ``SUBPLACE_HINTS``，并新增 ``_parent_from_kp``：按 KP 字面
  「七号仓库的门房」把新 Place 的 parent 落成七号仓库（不是 current 码头）。
  只做「X的<name>」与「X门房/X棚门口」两种字面形态，解析不出回退到既有解析路径。
- 建 Place 仍只走 ``ensure_place``（每轮 ≤1）；本模块在 verifier 写入臂下仍
  只产候选，不复制写入路径。
子地点算移动：verifier 的 ``subplace_change`` 覆盖楼层/地窖/后院/后墙/门口/
门房/棚门口；门房是七号仓库的子节点。

地点召回
--------
只加字面到达召回，不改叙事 prompt、不接 place_tree：
- 隐含到达：KP 写「仓库里/里头/屋里/巷子…」等内部标记，且同段有 PC
  身体/在场动作（蹲/伸手/踩/扶/撞/开手电/开口/脚下…）才写；只推门、光柱
  照进去、别人在里头、假设/否定/引语都不算。门明确锁着 → 不进 Place。
- 推门=threshold：请求是 X门口/门边/门前 且 KP 有 PC 到门口证据 → 写 X门口
  （threshold）；门没开也只停在门口，不写门内、不建边。
- 同父子地点：请求字面 = 已登记父地点 + 尽头/口/里… → 保留子地点字面
  （栈桥尽头），父级按字面前缀落（栈桥），与父不同不 no-op、不建重复。
- 自由位移：无请求但 KP 有 PC 位移句（进门/穿过/直起身走…）→ verifier
  候选触发（``location_verifier._KP_PC_MOVE_RE``），目标由候选/叙事取。
实现落点：``arrival_evidence`` 末尾的 ``threshold_evidence`` /
``implicit_evidence`` 兜底（只在既有字面证据全无时）；verifier gate 用
``rule_arrival_arm`` 在语义检定说无位移时补召回，写入仍只走
``apply_arrival_write`` 单源。

状态/报告面
-----------
- ``scene_graph.loc`` —— 纠错状态（suspect / streak / 最近冲突 / corrections）；
- ``scene_graph.last.location`` —— 本轮比较报告（clock_place / kp_place /
  conflict / streak / suspect / cleared / corrections），可复算。

骰子交棒承接
------------
``COC_DICE_PAUSE=1`` 时一次玩家行动可能跨两个引擎轮：第一轮 ``player_input``
是原动作，第二轮变成「（骰点结果…）请继续」。第二轮若重新
``parse_request("请继续")`` → no_request，同一行动的到达会被写丢。本模块只在
续跑标记上复用上一轮已解析的 ``last.request``（不重解析、不改
``parse_request``）：普通无请求输入不承接；承接轮报告记
``request_source=handoff_prev`` 并 trace ``scene_graph_handoff_request``。
这是状态承接，不是新的请求解析规则。

verifier 写入臂
---------------
``config.LOCATION_VERIFIER_WRITE=1`` 且本模块关闭时（缺省）行为逐项不变；
两者同开时本模块是候选臂，2.17 ``coc.location_verifier`` 是唯一写面：
- 2.16 仍做请求解析 / 否决 / 到达证据 / 微地点归属 / 净零判断，但走到「要写」
  时不写：不建 Place、不写 Transfer、不建 Portal、不写 ``graph.placement``、
  不写 ``clock.now.place``；只把 ``decision=verifier_pending`` +
  ``candidate{target, from, arrival_kind/detail, via_noun, object_pc,
  microplace...}`` 落 ``last``（trace ``scene_graph_verifier_candidate``）。
- 写入原语 ``apply_arrival_write`` 仍是唯一一份建 Place/建边/写 clock 的
  实现：规则臂（臂关）与 verifier 写入臂（臂开）走同一函数，调用方只决定
  「写不写」与「写到哪」。
- 拒绝写时保留旧 place：verifier 通过 ``mark_location_suspect`` 只标
  ``loc.suspect``（不自动纠错、不自动回退）；正常轮的地点一致性检查照旧。
- ``scene.active``：本模块仍不写；写入臂由 verifier 写后经
  ``entity_scan.set_scene_active`` 派生。

写入面
------
- ``scene_graph.graph`` —— 本模块自有图状态：placement / places 行 / portals；
- ``scene_graph.last`` —— 本轮判定报告（只读观测面，可复核）；
- ``scene_graph.transfers`` —— Transfer 事件（PC + 随身物品；最近 100 条）；
- ``clock.now.place`` —— 地点行（读写走既有 clock 字段与既有截断帽）；
- ``type=place`` 实体 —— 请求目的地未登记时按「Place = 现有 type=place」建
  同类型实体（source=scene_graph、origin 存 KP 引文/轮号），不新增实体类型、
  不改 place 字段语义。
不写 ``scene.active``：只写 ``clock.now.place``；场景指针仍按既有模块规则由
entity_scan 维护（B 不新增第二写面）。

开关 / 接线
-----------
``config.LOCATION_SCENE_GRAPH_ENABLED`` 缺省 0。
- 0 = 工厂不注册本模块 + pre_persist 2.16 钩子首行返回：零读取、零写入、
  零 trace（开关法：可禁用验证）；
- 1 = 工厂注册 SceneGraph；``location_authority.enabled()`` 返回 False、
  ``location_sync.enabled()`` 返回 False、``gen__note_location`` 从 KP 菜单
  移除——地点行只有本模块一个写入口（与 AUTHORITY=1 同一单写面纪律）。
  A/B 两开关同时为 1 时场景图接管（本臂优先）。
接线位置：``coc/default_services.build_stage_hooks()`` 装配
``("pre_persist", scene_graph_hook, 2.16)``——LocationAuthority 2.15 之后、
地点行同步/事实写回 2.2 之前（同轮实体扫描 2.0 已登记 place；本钩子只读
player_input/round_text 与本模块图状态，不读 claim、不调 LLM）。

设计约束
--------
- 分工原则 / 程序=物理支柱：程序只做字面校验——请求是否有位移动词与目的地、
  KP 是否出现路径否决词、KP 是否出现目的地名/玩家侧位移动词、通行构件是否
  在 KP 本轮句子里；不判断「该不该发生 / 叙事合不合理 / 这个地名是不是本轮
  真目的地」（那是 AI 的判断）。
- AI 判断权保留：目的地字面取自玩家请求，到达/否决由 KP 叙事决定；程序不替
  KP 补到达、不把请求写成事实、不在无证据时兜底。
- 第一设计原则：只预设状态（place / portal / transfer / clock.place），不预设
  剧情；不改提示词。
- 有序度：坏档 / 无 clock / 建 place 失败 / 写失败 → 静默跳过并记 reason，
  不抛、不阻断本轮；fallback 只留事件，不制造半条边。
- 剃刀原理：不新增状态类型（复用 type=place + 本模块自有 typed_data）、
  不新增工具、不改提示词；请求解析/地名判定复用 ``location_authority`` 的
  既有字面表与 ``entity_model.resolve_mention``。
- 开关法：``LOCATION_SCENE_GRAPH_ENABLED`` 缺省 0；关态与未接本模块时逐项相同。
- 逻辑锚：所有判定可复算（报告保留 request / veto / arrival / marker / via /
  fallback / 前后地点），不靠叙述自洽。
- 微地点归 current/父 = 程序只做字面归属，不建微地点节点、不建边；父=current
  时净零不写（不把同一位置内走动写成位移）。
- 地点纠错：冲突只标（location_suspect）不自动改——改地点是玩家/AI 的判断，
  程序不替用户拍板（AI 判断权保留）；用户 // 纠正 是显式判断，才写 clock 并
  记 user_correction；无 clock / 无 KP / 坏档 → 跳过，不抛；复用本模块
  typed_data、不新增类型/开关/工具。

门槛字段
--------
- ``apply_arrival_write`` 增 ``target_id``：调用方已解析到的节点 id 原样复用，
  同一轮树建点后写入原语不再按名二次解析/建点，避免重复建点。
- ``create_place_entity``（唯一建实体内核）先查已登记精确同名，命中即复用；
  ``ensure_place`` 另查图行同名。两条都是「同名 Place 0」的在建点内核上的
  不变式，不是新的第二写面。
- Transfer 增记帧字段 ``from_scene`` / ``to_scene`` / ``passage`` /
  ``crossed_scene_boundary``（只有调用方给了才记），供复核「场景是否换了」。

三横切契约
----------
- 请求必留痕：``no_request`` 不再静默 return——有 PC 位移证据
  （``motion_filter.pc_movement``，既有判定面）→ 落 ``request_trace=no_request``
  + ``candidate``（target 空，目的地交给 verifier，程序不猜）+
  trace ``scene_graph_request_candidate``；无位移 → trace
  ``scene_graph_no_event`` + ``no_event=true``。``decision`` 仍是
  ``no_request``（既有消费面不破）。
- 写面单源/同轮幂等：``apply_arrival_write`` 入口只读判同轮已写
  （``graph.last_write`` + Transfer 账本双判），二次调用返回
  ``written=False / reason=round_idempotent / idempotent=True``，不建点/不建边/
  不写 clock/不追加 Transfer。写入仍只有这一份实现（B 规则臂 / place_tree /
  verifier 共用）。
- 失败必留痕：``_append_transfer`` / ``save_graph`` / ``_save_loc`` 返回 bool；
  失败位落报告 ``transfer_saved`` / ``graph_saved`` / ``last_saved`` /
  ``loc_saved``，并 trace ``transfer_persist_failed`` /
  ``graph_persist_failed`` / ``last_report_persist_failed`` /
  ``loc_state_persist_failed``。
"""
from __future__ import annotations

import re
import unicodedata

import config  # noqa: E402  （开关运行时读——测试可 patch）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402
from coc import entity_model as _entity_model  # noqa: E402  （place 解析/坐标单源）
from coc import location_authority as _la  # noqa: E402  （字面判定表单源，不复制语义）
from coc import motion_filter as _motion_filter  # noqa: E402  （四类污染过滤，纯函数）

MODULE_NAME = "scene_graph"
STATE_TYPE = "scene_graph"
GRAPH_KEY = "graph"
LAST_KEY = "last"
TRANSFERS_KEY = "transfers"
CLOCK_TYPE = "clock"
CLOCK_NOW_KEY = "now"
PLACE_KEY = "place"
PLACE_TYPE = "place"
PC_TYPE = "pc"
NPC_TYPE = "npc"
SOURCE = "scene_graph"
MAX_TRANSFERS = 100
MAX_TRACE_CHARS = 180
PORTAL_STATE_OPEN = "open"
PORTAL_DIRECTION = "one-way"

TRACE_TRANSFER = "scene_graph_transfer"
TRACE_PORTAL_CREATED = "scene_graph_portal_created"
TRACE_VETO = "scene_graph_veto"
TRACE_NO_ARRIVAL = "scene_graph_no_arrival"
# 无请求轮的两种留痕事件（不再静默 return）。
TRACE_REQUEST_CANDIDATE = "scene_graph_request_candidate"
TRACE_NO_EVENT = "scene_graph_no_event"
TRACE_UNRESOLVED = "scene_graph_request_unresolved"
TRACE_SAME = "scene_graph_same_place"
TRACE_MICROPLACE = "scene_graph_microplace"
TRACE_ALIAS = "scene_graph_same_place_alias"
TRACE_EDGE_SUPPRESSED = "scene_graph_edge_suppressed"
TRACE_HANDOFF = "scene_graph_handoff_request"
TRACE_CANDIDATE = "scene_graph_verifier_candidate"
TRACE_WARN = "warn"
# 地点纠错
LOC_KEY = "loc"
LOC_SUSPECT_STREAK = 2
LOC_CLEAR_STREAK = 2
MAX_CORRECTIONS = 20
LOC_PENDING_TEXT = "地点待确认"
TRACE_LOCATION_SUSPECT = "scene_graph_location_suspect"
TRACE_LOCATION_CLEARED = "scene_graph_location_cleared"
TRACE_USER_CORRECTION = "scene_graph_user_correction"
# ---- 地点坐标停注三开关，**缺省关** ----
# 设计依据：开关法（三条各自独立开关，
# 关 = 现状）；分工原则（只动「旗的清除条件 / 取词形状 / 父子比较」，
# 兑现时机、same_place 守卫、apply_arrival_write 一律不碰）；剃刀（不新建结构：
# 开关读 coord_trace.switch_on、父子判定复用 place 图与别名表）。
# 三条各自独立，缺省 0；关态与未接本段时逐字节等价。
ENV_LOC_SUSPECT_CLEAR_ON_SILENT = "LOC_SUSPECT_CLEAR_ON_SILENT"
ENV_LOC_KP_PLACE_NAME_ONLY = "LOC_KP_PLACE_NAME_ONLY"
ENV_LOC_SUSPECT_HIERARCHY_AWARE = "LOC_SUSPECT_HIERARCHY_AWARE"
TRACE_KP_PLACE_REJECTED = "scene_graph_kp_place_reject"
TRACE_HIERARCHY_MATCH = "scene_graph_hierarchy_match"
# kp_place 形状判据：景物件词 + 地点结构词表。
# 说明：实体扫描会把景物短语也登记成 place（如「内圈的墙」、
# 「巷子」），故「非已登记 place 名」一条在本路径上必然空转；
# 这里改用「含景物件词且不含地点结构词」——对 内圈的墙/巷子 等效且可证。
_KP_SCENERY_CHARS = ("墙", "窗", "门", "梯", "地", "顶", "口", "边", "角")
_KP_PLACE_HEADS = ("仓", "库", "馆", "塔", "房", "屋", "厅", "堂", "宅", "院",
                   "楼", "阁", "廊", "街", "巷", "间", "店", "铺", "桥", "岸",
                   "港", "码", "头", "渡", "道", "路", "台", "处", "口", "门",
                   "室", "庄", "园", "群", "阶", "根")
_KP_GENERIC_TAILS = ("子",)
_LOC_TREE_MAX_DEPTH = 4


def _loc_switch(name) -> bool:
    """读三个地点停注开关（运行时读 env；缺省/空/0 → False = 现状）。"""
    try:
        from coord_trace import switch_on as _switch_on
        return bool(_switch_on(name))
    except Exception:      # noqa: BLE001 - 开关面异常按关（开关法：默认关）
        return False


# ---- 树按包含重建 ----
# 开关缺省 0 = 现状（_infer_parent 末段「SUBPLACE_HINTS → current 父/current」
# 兜底照旧；entity_scan 的 parent_text 原样落库）。开 = 新地点挂父只按包含，
# 答不出「进入它是否必须先进入外层」→ 不挂父（顶级）。
ENV_PLACE_PARENT_CONTAINMENT_ONLY = "PLACE_PARENT_CONTAINMENT_ONLY"
# 通道/边界构件名：不能在其中停留/活动 → 按用户判据是「附属」，父（owner）
# 由 AI 的 parent_text 给，不参与「可驻留地点必须自证包含」的判定。
_CONTAINMENT_PASSAGE_WORDS = ("门槛", "台阶", "石阶", "楼梯", "木梯", "梯子",
                              "梯口", "门框", "门板", "通道", "入口", "出口",
                              "大门", "后门", "正门", "侧门", "暗门", "铁门",
                              "塔门", "巷口", "夹道", "缺口")
_CONTAINMENT_PASSAGE_TAILS = ("台阶", "石阶", "楼梯", "木梯", "铁梯", "梯子",
                              "梯口", "门槛", "门框", "门板", "巷口",
                              "后门", "侧门", "大门", "正门", "暗门",
                              "铁门", "塔门", "门", "墙", "窗")


def placetree_containment_only() -> bool:
    """开关（运行时读 env；缺省 0 = 现状）。"""
    return _loc_switch(ENV_PLACE_PARENT_CONTAINMENT_ONLY)


def _containment_non_resident(name) -> bool:
    """名字是否是通道/边界构件（不能在其中停留 → 附属，不要求自证包含）。"""
    s = _text(name)
    if not s:
        return False
    if s in APPROACH_SUFFIXES or s in MICROPLACE_WORDS:
        return True
    if s in _CONTAINMENT_PASSAGE_WORDS:
        return True
    return any(s.endswith(x) for x in _CONTAINMENT_PASSAGE_TAILS)


def containment_parent_ok(state, child_name, parent_id) -> bool:
    """程序可证的「包含」父子：只做字面，不猜语义；判不出 → False。

    可证来源（三种，均为「进入子必须先进入父」的字面证据）：
    1. 已登记父名做前缀 + 子地点尾巴：``栈桥尽头`` → 栈桥、``仓库后墙`` → 仓库；
    2. 门口类基名：``门房门口`` → 门房（门是外层的边界，归属于外层）；
    3. 父名 + 子地点词：``七号仓库一楼`` → 七号仓库。
    KP 字面所有格（``七号仓库的门房``）由 ``_parent_from_kp`` 在 ``_infer_parent``
    里先判，同样算可证包含。
    """
    pid = _text(parent_id)
    s = _text(child_name)
    if not pid:
        return True
    if not s:
        return False
    pname = _place_name(state, pid)
    if not pname or pname == s:
        return False
    # 1) 已登记父名做前缀 + 子地点尾巴
    sub = _subplace_of_registered(state, s)
    if _text(sub.get("id")) == pid:
        return True
    # 2) 门口类：门房门口 → 门房
    for sfx in APPROACH_SUFFIXES:
        if s.endswith(sfx) and len(s) > len(sfx) and s[:-len(sfx)] == pname:
            return True
    # 3) 父名 + 子地点词（七号仓库一楼 / 沈家旧宅后院）
    if s.startswith(pname):
        rest = s[len(pname):]
        if rest and (rest in SUBLOCALE_TAILS or rest in SUBPLACE_HINTS):
            return True
    return False
# 已登记 place 名之外的「可辨识单字核心」：只收不易与通用名词混淆的字。
# 样例：海边灯塔 → KP 常写「塔门/塔根/塔上/上塔」，靠这个字才能比出地点冲突。
_LOC_CORE_CHARS = "塔"
_LOC_PC_MARKS = ("你们", "你", "我们", "我")
# 地点提及前边界：surface 前一字符须是句首/标点/空白/地点介词或功能词。
# 否则视为更长词内部子串（「黑缝里」「门缝里」中的「缝里」不算地点提及）。
# 闭合集合、纯字面；不做语义、不猜词性，也不因词长放行。
_LOC_BOUNDARY_PREV_CHARS = frozenset("在到进入出从向往朝沿于是的了着靠离过")

# 骰子交棒/续跑轮：引擎把同一行动的续写作为一个新引擎轮，player_input 变成
# “（骰点结果…）请继续。”。若该轮不承接上一轮已解析的请求，就会把同一行动
# 的到达写丢。只在**续跑标记**上复用上一轮 request；
# parse_request 本身不改。
_HANDOFF_INPUT_RE = re.compile(
    r"骰点结果|请继续|骰子给你|^继续|^请继续|^\s*//")

# 请求里的位移动词（玩家输入 = 请求；不把动词当事实，只当「往哪走」）。
# 长词优先不敏感：这里只找**最后一次**位移，取其后短句作目的地。
MOVE_PATTERNS = (
    # 省略主语的整段位移（钻进/拐进/挪进/
    # 迈进门）也要解析出请求目的地——否则「钻进七号仓库门房」这类请求整轮
    # 不触发候选。
    ("enter", r"(?:走进|走入|进入|跨进|踏进|迈进门|跨进门|踏进门|推门进|"
              r"钻进|钻入|拐进|挪进|贴进|进了|进去|进来)"),
    ("arrive", r"(?:走到|来到|到达|抵达|赶到|站到)"),
    ("up", r"(?:上到|上了|爬上|登上|踩上|翻上)"),
    ("down", r"(?:下到|下了|下回|爬下)"),
    ("return", r"(?:回到|返回|走回|绕回|退回到|退回|折回)"),
    ("cross", r"(?:翻过|翻进|越过|落进|跳进|落到)"),
    ("bypass", r"(?:绕到|绕过|穿过|拐过)"),
    ("presence", r"(?:站在|出现在|停在)"),
    ("exit", r"(?:走出|出了|离开|退出|爬出)"),
)
APPROACH_SUFFIXES = ("门口", "门边", "门前")
# 地点召回：只加"字面到达
# 证据"，不放宽既有请求/否决/证据门；不改叙事 prompt、不接 place_tree。
# · 隐含到达：KP 写"里头/里面/屋里/仓库里/巷子里"等内部标记，且同段有 PC
#   身体/在场动作（蹲/伸手/踩/扶/撞/开手电/开口/脚下…）→ 可判到达；
# · 推门：PC 到门口（推/伸手/摸/撞/站/退到…）→ threshold（门口），
#   门没开只停在 threshold，不写门内；
# · 同父子地点：请求字面是"已登记父地点 + 尽头/口/里…" → 保留子地点字面，
#   父级由字面前缀推断（栈桥尽头→栈桥），与父/子不同不 no-op。
INTERIOR_MARKERS = ("里头", "里面", "屋里", "屋内", "店内", "店里", "铺里",
                    "塔里", "塔内", "棚里", "仓库里", "仓里", "巷子里",
                    "院里头", "门内", "门里", "里屋", "堂屋里", "船舱里",
                    # KP 写「库内/库里」
                    # 指七号仓库内部，入同一份内部表。
                    "库内", "库里")
DOOR_OPEN_MARKERS = ("推开", "推了推", "滑开", "打开", "开着", "没锁",
                     "没拴", "虚掩", "半掩", "掀开", "一掀", "卸下",
                     "开了一小半", "开一条缝", "开一道缝", "开一寸",
                     "自己开", "推门")
DOOR_CLOSED_MARKERS = ("没开", "打不开", "推不开", "锁着", "锁上", "锁住",
                       "纹丝不动", "关着", "紧闭", "闩着", "推不动",
                       "进不去", "没进去", "没有进去", "没能进")
# PC 在门口的动作：只认字面动作/身体部位，不认"看见/望见"这类纯视角。
DOOR_ACTION_MARKERS = ("推", "伸手", "摸", "碰", "拍", "敲", "拉", "按",
                       "撞", "贴", "靠", "站", "停", "走到", "退到", "回到",
                       "脚下", "扶", "抵")
# 隐含到达的 PC 身体/在场动作（非纯视角）。视角词单独出现不当地到达。
IMPLICIT_BODY_MARKERS = ("推开", "推了推", "推门", "伸手", "摸", "碰",
                         "踩", "踏", "蹲", "站", "坐", "扶", "撞", "靠",
                         "贴", "迈", "跨", "走进", "钻", "开手电", "抬着手电",
                         "举着手电", "开口", "说话", "问", "喊", "抬头",
                         "低头", "转身", "探身", "落下", "落地", "踩上",
                         "踏上", "脚下", "指尖", "手伸", "人在", "人已在",
                         "收脚", "落脚",
                         # 省略主语的 PC 身体/
                         # 随身物证据（"你的脚在木板上一动"、"手电的光柱"）。
                         "脚", "手电", "自己")
IMPLICIT_VIEW_ONLY = ("看", "望", "瞧", "盯", "打量", "观察", "目光",
                      "视线", "视野", "看见", "望见", "瞧见")
# 内部动作：证明 PC 已过门槛/在内部，而不是只在门口推门。
IMPLICIT_INSIDE_ACTIONS = ("开手电", "抬着手电", "举着手电", "蹲", "坐",
                           "扶", "踩", "踏", "伸手", "摸", "碰", "指尖",
                           "开口", "问", "喊", "跨", "迈", "钻", "踩上",
                           "踏上", "落脚", "落下",
                           # PC 随身物/身体（手电、脚）当内部证据。
                           "手电", "脚")
# 一般 PC 身体动作（目标没有门口歧义时）：站/停也算「在里面」。
IMPLICIT_BODY_ACTIONS = IMPLICIT_INSIDE_ACTIONS + ("站", "停", "脚下",
                                                   "手伸", "抬头", "低头",
                                                   "转身", "探身",
                                                   # 贴身/靠墙
                                                   # 的真实位移（如「贴着走」）。
                                                   "贴", "靠")
IMPLICIT_SENSORY_MARKERS = ("潮味", "热气", "气味", "味道", "暖", "凉",
                            "湿", "冷", "风声", "水声", "响声", "安静",
                            "静得", "暗", "黑")
# 子地点尾巴：请求字面 = 已登记父地点 + 这些尾巴 → 子地点（不是父别名）。
SUBLOCALE_TAILS = ("尽头", "中段", "东段", "西段", "南段", "北段", "尾",
                   "口", "门口", "门边", "门前", "里", "内", "中",
                   "底", "根", "边", "角", "头")
# 请求目的地归一
# 玩家输入常把「地点 + 动作 + 宾语」写成一个尾句（「柜台前要一壶茶」）。程序
# 只保留**动作词之前的地点短语**：动作及其宾语不进目的地；截断后为空 → 不写
# （切不出地点）。只做字面切分，不猜语义。
DEST_ACTION_WORDS = ("要", "买", "找", "问", "说", "拿", "喝", "吃", "看", "叫")
# Place 名校验：长度 > 12 / 含动作词 / 以动作词结尾 → 不是地名。
MAX_PLACE_NAME_CHARS = 12
PLACE_END_ACTION_WORDS = ("要", "买", "拿", "喝", "吃", "看", "说")
# 子地点提示（只做字面后缀，不猜语义）：用于把「仓库一楼」归到「一楼」、
# 把「仓库后墙」归到「后墙」；顺序长的在前，避免「楼」先于「一楼」。
# 补「货垛」——「雾港码头 vs 货垛」
# 是同一父级下的具体子地点（多次写到货垛旁），不能默认写父级码头。
SUBPLACE_HINTS = ("地下室", "一楼", "二楼", "三楼", "阁楼", "地窖", "后院",
                  "后墙", "前院", "栈桥", "巷子", "后巷", "天台", "屋顶",
                  "走廊", "大厅", "厨房", "卧室", "书房", "院子", "庭院",
                  "门房", "门口", "门边", "门前", "侧门", "后门", "暗门",
                  "货垛")
# 微地点：同一 Place 内的方位/部位，
# **不是新 Place**。destination 归 current/最近父地点，报告 microplace=true，
# 不建边；只有 KP 有 PC 真位移且父地点与 current 不同时才写父地点。
# 「公事房」是同一微地点在实际文案中的写法，一并收
# （字面后缀匹配，不猜语义、不扩到所有「房/墙/边」）。
# 补 桥底/栈桥底/后墙根/街尾/护墙那头
# （含「底下/底边」两种写法）；「栈桥尽头」是 place，**不进**词表。
MICROPLACE_WORDS = ("棚左角", "棚门口", "棚门", "滩涂", "堤岸", "堤根",
                    "墙头", "门帘", "公房", "公事房", "护墙", "护墙那头",
                    "墙角", "梯脚", "窗边", "柜台前", "墙根", "墙根下",
                    "后墙根", "门框", "门边", "桥底", "桥底下", "桥底边",
                    "栈桥底下", "栈桥底边", "栈桥底", "街尾")
# 落点是「父地点 + 底/根/边/角/头」→ micro，
# 不建 Place、归父。只在**基名是已登记 place** 时成立（字面，不猜语义）：
# 「码头」的「头」不是父+头，「栈桥尽头」的「尽头」是完整地名。
MICROPLACE_SUFFIXES = ("底下", "底边", "那头", "底", "根", "边", "角", "头")
MICROPLACE_KEEP = ("尽头",)
# 同地别名归一：去掉 海边/七号/观潮 等
# 修饰与 门口/门/门前（门边同族）后同核 → 视为同一地点。门类必须同粒度：
# 「七号仓库」与「仓库门口」不是同地（一个是父 place，一个是其门口），不归一。
ALIAS_MODIFIER_PREFIXES = ("海边", "七号", "观潮")
ALIAS_DOOR_SUFFIXES = ("门口", "门前", "门边", "门")
# 通行构件：只收「可穿越的开口/构筑」；取 KP 句内命中，长词优先。
PORTAL_NOUNS = ("木楼梯", "地窖口", "铁门", "塔门", "后门", "侧门", "大门",
                "暗门", "窄窗", "后墙", "楼梯", "木梯", "后巷", "栈桥",
                "石阶", "通道", "入口", "出口", "门", "窗", "墙", "巷", "梯")
# 路径否决：只认「过不去」的硬事实；**不收裸「挡住」**——
# 「四面的墙把雾挡住了」是视线/雾，不是路径否决。
PATH_VETO_MARKERS = ("没到", "没到达", "未到", "未到达", "没有到达",
                     "没能过去", "没能走", "没能到", "未能到达",
                     "封住", "封了", "堵住去路", "堵住路",
                     "挡住去路", "挡住路",
                     "被挡在", "挡在门前", "此路不通", "不许进",
                     "不放行", "被拦", "拦住", "拦在", "拦下",
                     "半路", "断了", "塌了", "退回", "退回去", "折返")
# 门口类目的地的「门没开」否决：到达的是门口，门没开不算没到。
DOOR_VETO_MARKERS = ("没进去", "没有进去", "没进", "未进", "进不去",
                     "没能进", "没能进去", "打不开", "推不开",
                     "纹丝不动", "锁着", "锁上", "锁住")
VETO_MARKERS = DOOR_VETO_MARKERS + PATH_VETO_MARKERS
# 「断了/塌了」只否**路径**：同句没有路/桥/绳/梯/墙/
# 门/道等通行构件时，不当作路径否决（如「鞋带断了」）。
PATH_MARKER_SCOPE = ("断了", "塌了")
ROUTE_NOUNS = ("路", "桥", "绳", "梯", "墙", "门", "道", "阶", "巷",
               "途", "索", "梁", "窟", "口")
# 到达证据的位置类词：必须绑定 PC（同句你/我/PC 名）或目的地，
# 不能只凭景名（「楼上是块隔层」不算到达）。
ARRIVAL_LOCATIVE_MARKERS = ("到楼下", "上去", "下来", "落在", "上楼",
                            "下楼", "楼上", "楼下", "隔层", "屋内",
                            "门外")
# 「停下来 / 放下来 / 看上去」等复合动词里的 下来/上去 不是位移，排除。
LOCATIVE_VERB_PREFIXES = set(
    "停坐放留记写念说读抄按压搁扔吞咽活过撑顶接传递流降倒退拉扯拔摘取拿收看望瞧盯盖凑贴靠站躺")
# 攀爬/翻越的到达证据：落到/站稳/翻过去/到了；「翻上/爬上/墙头」
# 不算。命中后还要排除同句失败信号（「翻过去要另找法子」「墙头还在头顶」）。
CLIMB_ARRIVAL_MARKERS = ("翻过去", "翻过", "落到", "落地", "落进",
                         "站稳", "到了")
CLIMB_FAIL_MARKERS = ("另找法子", "另想办法", "要另找", "还得", "得换",
                      "翻不过", "翻不上", "爬不上", "上不去", "没翻",
                      "没能", "没到", "没站稳", "站不稳", "滑下来",
                      "跌回", "落回", "退回", "墙头还在", "还在头顶",
                      "头顶", "半路")
CLIMB_VERB_CHARS = "翻爬越跨跳"
# 「走出X」的门口到达：KP 写到「外面/门外/带上门」且 PC 在叙事里，即已到门外。
EXIT_ARRIVAL_MARKERS = ("门外", "外面", "外头", "出去", "出来")
EXIT_DOOR_ACTIONS = ("带上门", "把门带上", "门合上", "门合住", "门关上")


# ============================================================
# 开关 / 小工具
# ============================================================
def enabled() -> bool:
    """开关：LOCATION_SCENE_GRAPH_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False))


def verifier_write_mode() -> bool:
    """地点写入臂：``LOCATION_VERIFIER_WRITE=1`` ∧ 本模块开着 → 只产候选。

    写入臂打开时，本模块的 2.16 钩子**不写** clock / 不建 Place / 不写
    Transfer / 不建 Portal / 不写 graph.placement，只把候选（target + 到达
    证据 + 通行构件）落 ``last``；真正的写入由 2.17 ``coc.location_verifier``
    在 ``would_write`` 时执行。
    前置是 ``enabled()``：B 关时 A/location_sync/note_location 仍按原开关各自
    生效，本臂不接管（避免出现「两个写入口都开」或「没人写」的歧义）。
    """
    if not enabled():
        return False
    return bool(getattr(config, "LOCATION_VERIFIER_WRITE", False))


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _round_of(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _clip(text, limit: int = MAX_TRACE_CHARS) -> str:
    s = _text(text).replace("\n", " ")
    return s if len(s) <= limit else s[:limit] + "…"


def _place_cap() -> int:
    return _la.place_max_chars()


def ensure_types(state) -> None:
    """注册本模块自有 typed_data 类型（幂等；不进核心冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="场景图：placement / places 行 / 单边 portal（scene_graph 自有）")


# ============================================================
# 只读小工具：place / pc / npc / 坐标
# ============================================================
def _list_entities(state, only_world: bool = False) -> list[dict]:
    try:
        rows = state.list_entities(only_world=only_world) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    return [r for r in rows if isinstance(r, dict)]


def _entity_name(ent) -> str:
    data = (ent or {}).get("data") or {}
    return _text((data.get("core") or {}).get("name"))


def _place_entities(state) -> list[dict]:
    out = []
    for ent in _list_entities(state):
        if _text(ent.get("type")) != PLACE_TYPE:
            continue
        name = _entity_name(ent)
        if name:
            out.append({"id": _text(ent.get("id")), "name": name})
    return out


def _pc_entity(state) -> dict:
    for ent in _list_entities(state):
        if _text(ent.get("type")) == PC_TYPE:
            return ent
    return {}


def _npc_names(state) -> tuple[str, ...]:
    names = []
    for ent in _list_entities(state):
        if _text(ent.get("type")) != NPC_TYPE:
            continue
        name = _entity_name(ent)
        if name:
            names.append(name)
    return tuple(sorted(set(names), key=len, reverse=True))


def _possessions(state, pc: dict) -> list[str]:
    """PC 随身物品显示名（Transfer：PC+随身物品）。"""
    if not pc:
        return []
    try:
        from coc import inventory as _inventory
        return list(_inventory.names(state, pc) or [])
    except Exception:      # noqa: BLE001 - 读不到按空列表（不猜、不阻断）
        return []


def _exact_place(state, name) -> dict:
    """按**精确名/别名**取 place；不做子串（子串走 _suffix_place / 整句兜底）。

    必须严格：否则 `_exact_place("七号仓库门口")` 会被 resolve_mention 的
    「七号仓库」子串命中，把「门口」粒度吞掉。
    """
    s = _text(name)
    if not s:
        return {}
    try:
        ent = state.find_entity_by_name(s)
    except Exception:      # noqa: BLE001 - 只读防呆
        ent = None
    if isinstance(ent, dict) and _text(ent.get("type")) == PLACE_TYPE:
        return {"id": _text(ent.get("id")), "name": _entity_name(ent)}
    try:
        hit = _entity_model.resolve_mention(state, s)
    except Exception:      # noqa: BLE001
        hit = None
    if not isinstance(hit, dict):
        return {}
    if _text(hit.get("matched")) != s:
        return {}
    try:
        ent = state.get_entity(_text(hit.get("entity_id")))
    except Exception:      # noqa: BLE001
        ent = None
    if not isinstance(ent, dict) or _text(ent.get("type")) != PLACE_TYPE:
        return {}
    return {"id": _text(ent.get("id")), "name": _entity_name(ent)}


def _exact_granular(state, name) -> dict:
    """精确名/别名，但**拒绝更宽的别名吞掉粒度**。

    entity_scan 可能把「一楼/二楼/后墙」这类子地点登记成父 place 的别名
    （如 alias「一楼」→ 七号仓库）；对子地点/门口目的地，别名只在实体
    canonical 名**以请求名结尾**（同粒度或更具体）时才复用，否则保留字面名，
    避免「仓库一楼 → 七号仓库」的粒度回退。
    """
    s = _text(name)
    if not s:
        return {}
    hit = _exact_place(state, s)
    if not hit:
        return {}
    pname = _text(hit.get("name"))
    if pname == s or pname.endswith(s):
        return hit
    return {}


def _suffix_place(state, phrase) -> dict:
    """短语是某 place 名的后缀（码头 → 雾港码头 / 灯塔 → 海边灯塔）。

    只做字面后缀，不猜语义；多命中取最长名（更具体）。
    """
    s = _text(phrase)
    if not s:
        return {}
    best = None
    for row in _place_entities(state):
        name = row["name"]
        if name == s or name.endswith(s):
            if best is None or len(name) > len(best["name"]):
                best = row
    return dict(best) if best else {}


def _alias_place(state, name) -> str:
    """通俗称呼 → **已有**更具体的 place 名（只复用，不建同义节点）。

    只覆盖「短名是长名的后缀」这一种字面归一（仓库 → 七号仓库、
    仓库门口 → 七号仓库门口）；不猜近义、不做语义归并。短名没有精确 place
    时返回 ""——交给既有 ``_suffix_place`` / ``resolve_mention`` 处理。
    """
    s = _text(name)
    if len(s) < 2:
        return ""
    if not _exact_place(state, s):
        return ""
    best = ""
    for row in _place_entities(state):
        pname = row["name"]
        if pname != s and pname.endswith(s) and len(pname) > len(s):
            if not best or len(pname) > len(best):
                best = pname
    return best


def _place_name(state, pid) -> str:
    eid = _text(pid)
    if not eid:
        return ""
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001
        ent = None
    return _entity_name(ent) if isinstance(ent, dict) else ""


def place_parent_name(state, name) -> str:
    """已登记 place 的父级名（实体坐标/图行同一份）；解析不到 → ""（只读）。"""
    try:
        cid = _text((_exact_granular(state, name) or {}).get("id"))
        if not cid:
            return ""
        graph = load_graph(state)
        return _place_name(state, _parents(state, graph, cid)[0])
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""


def _placement_parent(state, pid) -> tuple[str, str]:
    """place 实体坐标里的 ``(parent_id, scene_id)``；坏档 → ``("", "")``。"""
    eid = _text(pid)
    if not eid:
        return "", ""
    try:
        p = _entity_model.get_placement(state, eid) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return "", ""
    return _text(p.get("parent_id")), _text(p.get("scene_id"))


def _parents(state, graph, pid) -> tuple[str, str]:
    """place → ``(parent_id, scene_id)``；**实体坐标优先**，图行只作补充。

    实体坐标是 entity_scan / set_placement 写的既有唯一来源；图行是本模块
    自有的「首次使用时的父子推断」。先坐标后图行，避免推断把已有坐标
    （如栈桥挂雾港码头）覆盖成错误父级。
    """
    p, s = _placement_parent(state, pid)
    if p or s:
        return p, s
    row = (graph.get("places") or {}).get(_text(pid)) or {}
    return _text(row.get("parent_id")), _text(row.get("scene_id"))


def _related(state, graph, from_id, to_id) -> bool:
    """同场景 / 父子关系才建边；跨场景走 fallback。"""
    if not from_id or not to_id or from_id == to_id:
        return False
    fp, fs = _parents(state, graph, from_id)
    tp, ts = _parents(state, graph, to_id)
    if to_id == fp or from_id == tp:
        return True
    if fp and fp == tp and fp not in (from_id, to_id):
        return True
    if fs and fs == ts and fs not in (from_id, to_id):
        return True
    return False


# ============================================================
# 请求解析（玩家输入 = 请求，不是事实）
# ============================================================
def _clean_phrase(raw) -> str:
    """请求尾句 → 候选地名短语（字面清洗，不改字、不缩写）。"""
    s = _text(raw).strip(" \t\r\n\"'“”‘’「」『』《》()（）[]【】")
    s = re.split(r"[，。；！？,;!?]", s)[0]
    s = re.sub(r"^(?:了|到|进|回|在|往|向|从|去|沿着|顺着|朝着)", "", s)
    if "的" in s:
        s = s.split("的")[-1]
    s = s.strip("的 ")
    s = re.sub(r"(?:方向|一带|附近|旁边|边上|原路|半路)$", "", s)
    # 微位置词（门边/窗边/墙根/梯脚/柜台前…）是**地点短语本身**，不能被
    # 通用方位尾巴（「边」）吃掉——「仓库门边」不能洗成「仓库门」。
    if not _microplace_hit(s):
        s = re.sub(r"(?:上面|下面|里头|里面|外面|边)$", "", s)
    return s.strip("，。；！？")


def _strip_dest_action(phrase) -> str:
    """地点短语 → 去掉动作/宾语，只留动作词之前的地点字面。

    「柜台前要一壶茶」→「柜台前」；「仓库拿钥匙」→「仓库」。只在动作词
    **不在句首**时截断（句首动作前面没有地点可留，交给 Place 名校验拒绝）；
    截断后再去残留方向尾巴（「仓库去拿钥匙」→「仓库」）。
    """
    s = _text(phrase)
    if not s:
        return ""
    cut = -1
    for word in DEST_ACTION_WORDS:
        i = s.find(word)
        if i > 0 and (cut < 0 or i < cut):
            cut = i
    if cut > 0:
        s = s[:cut]
        s = re.sub(r"(?:去|到|来|走|回|往|向|进|出)+$", "", s)
        s = s.strip(" 的了在里内中")
    return s


def normalize_destination(raw) -> str:
    """请求尾句 → 归一后的地点短语。

    只做字面：去包裹符号/前置方向词 → 在动作词处截断动作+宾语 → 去残留方向
    尾巴。切不出地点 → ""（调用方按「不写」处理，不拿整句当 Place 名）。
    """
    return _strip_dest_action(_clean_phrase(raw))


def _place_name_reject(name, allow_approach: bool = True,
                       state=None) -> str:
    """B 的 Place 名判定：动作地名/超长/微位置不进 Place，其余沿用 la 字面表。

    · 长度 > ``MAX_PLACE_NAME_CHARS``（12）→ 不是地名；
    · 含动作词（要/买/找/问/说/拿/喝/吃/看/叫）→ 动作/宾语短语，不是地名；
    · 以动作字（要/买/拿/喝/吃/看/说）结尾 → 同上；
    · 命中微位置词（柜台前/门边/墙根/窗边/梯脚…）→ 同一 Place 内的方位/
      部位，不是新 Place（正常路径更早由微地点分支归 current/父）。
    通过后再落 ``location_authority`` 的既有字面表（单一判定源，不复制语义）。
    ``state`` 给出时，另按「父地点 + 底/根/边/角/头」判微地点（只在基名
    已登记 place 时成立）→ 不建 Place。
    """
    s = _text(name)
    if not s:
        return "empty"
    if len(s) > MAX_PLACE_NAME_CHARS:
        return "too_long"
    if any(word in s for word in DEST_ACTION_WORDS):
        return "action_phrase"
    if any(s.endswith(word) for word in PLACE_END_ACTION_WORDS):
        return "action_suffix"
    if _microplace_hit(s, state):
        return "microplace"
    if allow_approach and any(s.endswith(sfx) for sfx in APPROACH_SUFFIXES) \
            and len(s) > 2:
        return ""
    if s in SUBPLACE_HINTS:
        return ""
    return _la.place_name_reject_reason(s)


def _find_place_in_text(state, text) -> str:
    """整句里找**最长**已登记 place 名/别名（「柜台前」兜底）。"""
    s = _text(text)
    if not s:
        return ""
    best = None
    for row in _place_entities(state):
        name = row["name"]
        if name and name in s:
            if best is None or len(name) > len(best):
                best = name
    if best:
        return best
    try:
        hit = _entity_model.resolve_mention(state, s)
    except Exception:      # noqa: BLE001
        hit = None
    if isinstance(hit, dict):
        return _text(hit.get("matched"))
    return ""


def _microplace_hit(name, state=None) -> str:
    """名字是否微地点 → 命中的词；不是 → ""（只做字面，不猜语义）。

    · 词表命中（棚门口/墙根/桥底/街尾/护墙那头…）→ 词本身；
    · 通用规则「父地点 + 底/根/边/角/头」→ 返回从原词剥掉的后缀（如「底」
      「底边」），由 ``_microplace_parent`` 去词后归父。只在基名是**已登记
      place** 时成立，所以「码头/尽头」这类词本身不会被误拆（栈桥尽头按
      地名保留 Place）。
    """
    s = _text(name)
    if not s:
        return ""
    if state is not None and not any(s.endswith(k) for k in MICROPLACE_KEEP):
        for sfx in MICROPLACE_SUFFIXES:     # 长后缀在前（底下/底边/那头）
            if not s.endswith(sfx) or len(s) <= len(sfx):
                continue
            cut = s[:-len(sfx)]
            if len(cut) < 2:
                continue
            try:
                hit = _exact_place(state, cut) or _suffix_place(state, cut)
            except Exception:      # noqa: BLE001 - 只读防呆
                hit = {}
            if hit:
                return s[len(cut):]
    for word in MICROPLACE_WORDS:
        if s == word or s.endswith(word):
            return word
    return ""


def _place_alias_parts(name) -> tuple[str, str]:
    """名字 → ``(同地核, 门标记)``；门标记 "" / "门"。

    去掉修饰（海边/七号/观潮…）与门后缀（门口/门前/门边/门）；门标记保留
    粒度——「七号仓库」与「仓库门口」不同地。
    """
    s = _text(name)
    if not s:
        return "", ""
    door = ""
    for sfx in ALIAS_DOOR_SUFFIXES:        # 长后缀在前（门口/门前/门边）
        if s.endswith(sfx) and len(s) > len(sfx):
            door = "门"
            s = s[:-len(sfx)]
            break
    changed = True
    while changed and len(s) > 1:
        changed = False
        for pre in ALIAS_MODIFIER_PREFIXES:
            if s.startswith(pre) and len(s) > len(pre) + 1:
                s = s[len(pre):]
                changed = True
    return s, door


def _alias_core_match(a, b) -> bool:
    """同地核相等或互为后缀（塔 ↔ 灯塔）；只做字面。"""
    if not a or not b:
        return False
    return a == b or b.endswith(a) or a.endswith(b)


def same_place_alias(state, name, current: str = "") -> dict:
    """同地别名归一：只读、不建实体。

    返回 ``{raw, canonical, key, same_as_current}``；不是同地别名 → ``{}``。
    顺序：
    1. 归一后与 current 同核（修饰/门后缀去掉后相等或互为后缀）→ canonical
       取 current，``same_as_current=True``（调用方 no-op）；
    2. 否则找**已登记 place**里同核、同门粒度、最长者（海边灯塔门口 / 观潮
       茶馆门口 / 七号仓库门口）→ canonical 复用它，不建同义节点。
    只做字面（不猜近义）；门粒度不同（仓库 vs 仓库门口）不归一。
    """
    raw = _text(name)
    key, door = _place_alias_parts(raw)
    if not raw or not key:
        return {}
    cur = _text(current)
    # 字面已经等于 current → 走既有 same_current 守卫（不是「别名归一」）；
    # 已是已登记 place 的精确名 → 无需归一（避免 canonical 回落到短别名）。
    if cur and raw == cur:
        return {}
    try:
        if _exact_place(state, raw):
            return {}
    except Exception:          # noqa: BLE001 - 只读防呆
        pass
    if cur:
        cur_key, cur_door = _place_alias_parts(cur)
        if cur_key and cur_door == door and _alias_core_match(key, cur_key):
            return {"raw": raw, "canonical": cur, "key": key,
                    "same_as_current": True}
    best: dict = {}
    try:
        rows = _place_entities(state)
    except Exception:          # noqa: BLE001 - 只读防呆
        rows = []
    for row in rows:
        pname = _text(row.get("name"))
        if not pname or pname == raw:
            continue
        pkey, pdoor = _place_alias_parts(pname)
        if not pkey or pdoor != door or not _alias_core_match(key, pkey):
            continue
        score = (pkey == key, len(pname))
        if not best or score > best["_score"]:
            best = {"raw": raw, "canonical": pname, "key": key,
                    "same_as_current": False, "_score": score}
    best.pop("_score", None)
    return best


def _strip_quoted(kp_text) -> str:
    """只剥引号对白（保留第三人称/身体句）：召回证据要看 PC 身体动作。

    复用 ``coc.motion_filter.strip_quotes`` 的同一份字面剥法，不复制语义；
    异常时回退原文（有序度）。
    """
    s = _text(kp_text)
    try:
        return _text(_motion_filter.strip_quotes(s)[0])
    except Exception:      # noqa: BLE001 - 剥引号失败按原文
        return s


def _subplace_of_registered(state, phrase) -> dict:
    """请求字面 = 已登记父地点 + 子地点尾巴 → 父地点行；否则 ``{}``。

    ``栈桥尽头`` 是 ``栈桥`` 的子地点，不能被 entity_scan 的别名吞成父
    ``雾港码头``（否则 same_place no-op）。只做字面前缀 + 尾巴表；已登记的
    同名 place 由调用方先复用，不建重复。
    """
    s = _text(phrase)
    if len(s) < 3:
        return {}
    best: dict = {}
    try:
        rows = _place_entities(state)
    except Exception:      # noqa: BLE001 - 只读防呆
        rows = []
    for row in rows:
        pname = _text(row.get("name"))
        if len(pname) < 2 or s == pname or not s.startswith(pname):
            continue
        rest = s[len(pname):]
        if not rest:
            continue
        if not (rest in SUBLOCALE_TAILS or rest in SUBPLACE_HINTS):
            continue
        if not best or len(pname) > len(_text(best.get("name"))):
            best = dict(row)
    return best


def _subplace_parent_name(state, name) -> str:
    """子地点字面 → 已登记父地点名；不是子地点 → ""（只读）。"""
    return _text((_subplace_of_registered(state, name) or {}).get("name"))


def _strict_subplace_of(current_name, dest_name) -> bool:
    """dest 是否 current 的**更具体子地点**（字面：current 是 dest 前缀 + 尾巴）。

    「子地点与父不同 → 不 no-op」：``栈桥尽头`` vs ``栈桥`` 是移动，不是同地；
    ``七号仓库门口`` vs ``七号仓库`` 也按不同粒度处理。
    """
    cur = _text(current_name)
    dest = _text(dest_name)
    if not cur or not dest or dest == cur or not dest.startswith(cur):
        return False
    rest = dest[len(cur):]
    return bool(rest) and (rest in SUBLOCALE_TAILS or rest in SUBPLACE_HINTS)


def _strict_parent_of(current_name, dest_name) -> bool:
    """dest 是否 current 的父地点（current 是 dest 前缀 + 尾巴）。"""
    return _strict_subplace_of(dest_name, current_name)


def _microplace_sources(req, target) -> list[str]:
    """微地点判定/父地点推断要看的字面来源：原始尾句 → 清洗尾句 → 解析目的地。"""
    out: list[str] = []
    for value in ((req or {}).get("raw"), (req or {}).get("raw_dest"), target):
        s = _text(value)
        if s and s not in out:
            out.append(s)
    return out


def _microplace_parent(state, sources, word, current_id: str,
                       current_name: str) -> dict:
    """微地点 → 最近的已登记父地点；没有父 → current；都没有 → {}。

    只做字面：先去掉微地点词，再对剩下的基名走既有 exact/suffix/别名解析；
    「七号仓库的墙角」→ 七号仓库，「棚左角」→ current。**不建节点**。
    """
    word = _text(word)
    for src in sources:
        s = _text(src)
        if not word or not s.endswith(word) or len(s) <= len(word):
            continue
        base = s[:-len(word)].strip(" 的了在里内中")
        if not base:
            continue
        hit = (_exact_granular(state, base) or _suffix_place(state, base)
               or _exact_place(state, base)
               or _exact_granular(state, _alias_place(state, base) or base))
        if hit and not _microplace_hit(hit.get("name")):
            return dict(hit)
    if current_id:
        return {"id": _text(current_id),
                "name": _text(current_name) or _place_name(state, current_id)}
    return {}


def resolve_target(state, raw, full_text: str = "") -> str:
    """请求尾句 → 规范目标名（已登记 place 名，或待建的字面名）。

    顺序：精确名/别名 → 「X 门口/门边/门前」→ 「X 子地点」→ 短语是 place 名
    后缀（码头→雾港码头）→ 合法新地名 → 整句最长已登记 place（兜底）。
    """
    phrase = _clean_phrase(raw)
    if not phrase:
        return _find_place_in_text(state, full_text)
    # 别名归一：已有更具体 place 时优先复用（仓库→七号仓库），不建同义节点。
    alias = _alias_place(state, phrase)
    if alias:
        phrase = alias
    # 先归「父名 + 门口/子地点」：即使「仓库一楼 / 仓库后墙」已被 entity_scan
    # 登记成独立 place，也按输入语义归到更具体的子地点（同场景，防碎片）。
    # 「七号仓库门口」：base 是已登记 place → 保留门口粒度
    for sfx in APPROACH_SUFFIXES:
        if phrase.endswith(sfx) and len(phrase) > len(sfx):
            base = _alias_place(state, phrase[:-len(sfx)]) or phrase[:-len(sfx)]
            b = _exact_place(state, base) or _suffix_place(state, base)
            if b:
                cand = b["name"] + sfx
                exact = _exact_granular(state, cand) or _exact_granular(
                    state, _alias_place(state, cand) or cand)
                return exact["name"] if exact else cand
    # 「仓库一楼」→「一楼」；「仓库后墙」→「后墙」
    for hint in sorted(SUBPLACE_HINTS, key=len, reverse=True):
        if phrase.endswith(hint) and len(phrase) > len(hint):
            base = _alias_place(state, phrase[:-len(hint)]) or phrase[:-len(hint)]
            b = _exact_place(state, base) or _suffix_place(state, base)
            if b:
                exact = _exact_granular(state, hint) or _exact_granular(
                    state, _alias_place(state, hint) or hint)
                return exact["name"] if exact else hint
    # 请求字面 = 已登记父地点 + 子地点尾巴
    # （栈桥尽头/栈桥口…）→ 保留**子地点字面**，父级由 _infer_parent 按字面
    # 前缀落；不能被 entity_scan 的父别名吞成父地点（否则 same_place no-op）。
    sub = _subplace_of_registered(state, phrase)
    if sub and not _place_name_reject(phrase, state=state):
        return phrase
    hit = _exact_place(state, phrase)
    if hit:
        return hit["name"]
    sfx_hit = _suffix_place(state, phrase)
    if sfx_hit:
        return sfx_hit["name"]
    if not _place_name_reject(phrase, state=state):
        return phrase
    return _find_place_in_text(state, full_text)


def parse_request(state, player_input) -> dict:
    """玩家输入 → 最后一次位移请求 ``{kind, verb, raw, raw_dest, dest}``。

    ``raw_dest`` 是**归一后的地点短语**：动作/宾语（要/买/找/问/说/拿/喝/吃/
    看/叫）及其后内容不进目的地；切不出地点 → ``raw_dest=""`` 且 ``dest=""``，
    调用方不写。
    """
    text = _text(player_input)
    best = None
    for kind, pat in MOVE_PATTERNS:
        for m in re.finditer(pat, text):
            tail = text[m.end():]
            clause = re.split(r"[，。；！？,;!?]", tail)[0][:24]
            if not clause.strip():
                continue
            if best is None or m.start() > best["start"]:
                best = {"kind": kind, "verb": m.group(0), "raw": clause,
                        "start": m.start()}
    if best is None:
        return {}
    raw = best["raw"]
    raw_dest = normalize_destination(raw)
    dest = resolve_target(state, raw_dest, text) if raw_dest else ""
    best.pop("start")
    best["raw_dest"] = raw_dest
    best["dest"] = dest
    return best


# ============================================================
# KP 叙事证据（否决 / 到达 / 通行构件）
# ============================================================
def _sentence_at(text: str, start: int) -> str:
    """``start`` 所在的句子（按 。！？换行 切；不改字）。"""
    left = max(text.rfind(ch, 0, start) for ch in "。！？\n") + 1
    end = len(text)
    for ch in "。！？\n":
        i = text.find(ch, start)
        if 0 <= i < end:
            end = i
    return text[left:end]


def _third_person_clause(kp_text: str, start: int) -> bool:
    """否决词是否挂在第三人物（他/她/它）身上：NPC 没进 ≠ PC 没进。

    只看当前分句主语；分句里出现 你/我 则按玩家侧处理（不跳过）。
    """
    left = max(kp_text.rfind(ch, 0, start) for ch in "。！？\n，,；;、") + 1
    prefix = kp_text[left:start].strip()
    if "你" in prefix or "我" in prefix:
        return False
    return any(p in prefix for p in ("他", "她", "它"))


_SCENE_BREAK_TAIL_RE = re.compile(
    r"(?:光|灯光|手电光|亮|影|影子|声|声音|响|雾|烟|气|味|味道|气味|灰|火)"
    r"[^。！？\n]{0,14}$")


def _break_is_scene_not_route(sentence: str, marker: str) -> bool:
    """「断了/塌了」的主语是不是光/声/影/雾等非路径物。

    只排除**紧邻**在“断了”前 14 字内以光/声/影/雾等收尾的分句；木梯/路/桥
    等路径句仍走后文的 ROUTE_NOUNS 判定（到达优先会覆盖 veto）。
    """
    prefix = sentence.split(marker, 1)[0]
    return bool(_SCENE_BREAK_TAIL_RE.search(prefix))


def kp_veto(kp_text, target_name) -> str:
    """KP 路径否决 → 命中词；无 → ""。

    目的地是「门口/门边」这类到达位时，**只豁免门/锁类否决**（门没开 ≠ 没到
    门口）；「半路 / 断了 / 退回 / 封住」等路径否决照样生效。
    """
    name = _text(target_name)
    approach = any(name.endswith(sfx) for sfx in APPROACH_SUFFIXES)
    s = _text(kp_text)
    for marker in VETO_MARKERS:
        if marker not in s:
            continue
        if approach and marker in DOOR_VETO_MARKERS:
            continue
        hit = False
        for m in re.finditer(re.escape(marker), s):
            # NPC 的「他站在门槛外没进」不是 PC 的路径否决。
            if _third_person_clause(s, m.start()):
                continue
            # 「退回一层 / 退回门口」是玩家侧回撤到某个层级/门位，不是
            # “退回原地”的失败（如「你从陡阶上退回一层」）；失败轮通常另
            # 有「半路/没能/退回原地」等否决，仍会命中。
            if marker in ("退回", "退回去", "折返") and re.search(
                    re.escape(marker) + r"(?:一|二|三|四|五|地|楼|层|阁|屋|"
                    r"房|厅|舱|门口|门边|门前)", s[m.start():m.start() + 8]):
                continue
            if marker in PATH_MARKER_SCOPE:
                # 断/塌 只在**路径句**里否决：同句要有通行构件；光和声音
                # 的“断了”不是路径（如「灰白的光…铺到仓中间就断了」）。
                sent = _sentence_at(s, m.start())
                if not any(noun in sent for noun in ROUTE_NOUNS):
                    continue
                if _break_is_scene_not_route(sent, marker):
                    continue
            hit = True
            break
        if not hit:
            continue
        return marker
    return ""


def _dest_tokens(name) -> tuple[str, ...]:
    """目的地 → KP 里可认的字面证据（全名 / 门口基名 / 基名末二字）。

    **不收裸「门/门口」**：否则「海边灯塔门口」的 KP 会被「七号仓库门口」
    误认成到达（假到达）。
    """
    s = _text(name)
    if not s:
        return ()
    out = [s]
    approach = False
    for sfx in APPROACH_SUFFIXES:
        if s.endswith(sfx) and len(s) > len(sfx):
            base = s[:-len(sfx)]
            out.append(base)
            if len(base) > 2:
                out.append(base[-2:])
            approach = True
            break
    if not approach and len(s) > 2:
        out.append(s[-2:])
    # 「七号仓库」→ KP 常用「仓里/仓内/仓底」指同一处；
    # KP 也写「库里/库内/库门」，同一份字面证据收齐。
    if s.endswith("仓库"):
        out.extend(("仓里", "仓内", "仓中", "仓底",
                    "库里", "库内", "库中", "库门"))
    seen = []
    for tok in out:
        if tok and tok not in seen:
            seen.append(tok)
    return tuple(seen)


def _player_side_movement(kp_text: str, start: int, npc_names,
                          pc_name: str = "") -> bool:
    """位移词是否**玩家侧**动作。

    同一句内：前文出现 NPC 名 → False（NPC 动作）；前文出现 你/我/PC 名 →
    True；位移词处于小句开头（前文空）→ True；其余（如「雾里提灯的光落在
    你脸上」「动了一下」）→ False。玛莎「走进」因此不算到达证据。
    """
    seg_start = max(kp_text.rfind(ch, 0, start) for ch in "。！？\n") + 1
    prefix = kp_text[seg_start:start].strip()
    if any(name and name in prefix for name in npc_names):
        return False
    if not prefix:
        return True
    if "你" in prefix or "我" in prefix:
        return True
    if pc_name and pc_name in prefix:
        return True
    return False


def _player_side_explicit(kp_text: str, start: int, npc_names,
                          pc_name: str = "") -> bool:
    """位置类到达词是否绑定 PC：同句前文必须出现 你/我/PC 名。

    与 ``_player_side_movement`` 的差别：**不把「小句开头」当玩家侧**，
    且只认**当前分句**的主语——「你在门边站定，……光落在你脸上」里的
    「落在」不属于你（不能只凭景名）。
    """
    seg_start = max(kp_text.rfind(ch, 0, start)
                    for ch in "。！？\n，,；;、") + 1
    prefix = kp_text[seg_start:start].strip()
    if any(name and name in prefix for name in npc_names):
        return False
    if "你" in prefix or "我" in prefix:
        return True
    return bool(pc_name and pc_name in prefix)


WHOLE_MOVE_KINDS = {"enter", "arrive", "up", "down", "return",
                    "cross", "bypass", "exit"}


def _is_handoff_input(player_input) -> bool:
    """当前输入是否是骰子交棒/续跑标记（不是玩家新动作）。"""
    return bool(_HANDOFF_INPUT_RE.search(_text(player_input)))


def _is_whole_move_request(request) -> bool:
    """请求是否是「整个人位移」类（not presence）——隐含到达的上下文之一。"""
    if not isinstance(request, dict):
        return False
    return (_text(request.get("kind")) in WHOLE_MOVE_KINDS
            and bool(_text(request.get("dest"))))


def _scene_target_at_start(text, target_name) -> bool:
    """纯场景句里目的地名是否处在**分句主语/开头**（“七号仓库立在…”“二楼很矮”）。

    用于无 PC 句的隐含到达：目的地是场景句的主语/开头，说明叙事就在该地；
    “远处是观潮茶馆”这类宾语提及不算（避免把远景当到达）。
    """
    tokens = _dest_tokens(target_name)
    if not tokens:
        return False
    for sent in _sentences(text):
        for clause in re.split(r"[，,；;、]+", sent):
            s = _text(clause).strip()
            if not s:
                continue
            for tok in tokens:
                if tok and s.startswith(tok):
                    return True
    return False


def _is_climb_request(request) -> bool:
    """请求是否攀爬/翻越：cross，或动词含 翻/爬/越/跨/跳。"""
    if not isinstance(request, dict):
        return False
    if _text(request.get("kind")) == "cross":
        return True
    return any(ch in _text(request.get("verb")) for ch in CLIMB_VERB_CHARS)


def _climb_arrival(kp_text: str, npc_names, pc_name: str = "") -> tuple[str, str]:
    """攀爬/翻越到达证据：落到/站稳/翻过去/到了，且同句无失败信号。"""
    s = _text(kp_text)
    for marker in CLIMB_ARRIVAL_MARKERS:
        for m in re.finditer(re.escape(marker), s):
            if not _player_side_movement(s, m.start(), npc_names, pc_name):
                continue
            sent = _sentence_at(s, m.start())
            if any(fail in sent for fail in CLIMB_FAIL_MARKERS):
                continue
            return ("movement", marker)
    return ("", "")


def _exit_arrival(kp_text: str, request) -> tuple[str, str]:
    """「走出X」请求的门口到达证据：KP 写门外/外面/带上门（PC 在叙事里）。"""
    if not isinstance(request, dict) or _text(request.get("kind")) != "exit":
        return ("", "")
    s = _text(kp_text)
    if "你" not in s:
        return ("", "")
    for marker in EXIT_ARRIVAL_MARKERS:
        if marker in s:
            return ("movement", marker)
    for action in EXIT_DOOR_ACTIONS:
        if action in s:
            return ("movement", action)
    return ("", "")


def _clause_has_pc(clause, pc_name: str = "") -> bool:
    s = _text(clause)
    if not s:
        return False
    if pc_name and pc_name in s:
        return True
    return ("你" in s) or ("我" in s)


def _clause_third_only(clause, npc_names, pc_name: str = "") -> bool:
    """分句主语是否只有第三人称/NPC（没有 PC 字面）。"""
    s = _text(clause)
    if _clause_has_pc(s, pc_name):
        return False
    if any(name and name in s for name in (npc_names or ())):
        return True
    return bool(re.match(r"\s*(?:他们|她们|它们|他|她|它)", s))


def _clause_modality_or_negation(clause) -> bool:
    s = _text(clause)
    if not s:
        return True
    if re.search(r"如果|假如|要是|若是|倘若|万一|假设|想起|记得|仿佛|好像|"
                 r"似乎|也许|大概|可能|说不准|记不真|打算|准备去|想去", s):
        return True
    # 只认"没进/没到/进不去/锁着"这类硬失败；不把"没锁/没拴"（门是开的）当否定。
    return bool(re.search(r"没进去|没有进去|没进|进不去|没能进|没到|未到|"
                          r"不在|还没|没开|锁着|锁上|推不开|打不开|"
                          r"纹丝不动", s))


# 省略主语的 PC 位移/身体/门动作字面表。
# 只用于**逐字证据**（哪一段写了 PC 在动），不替代语义检定：第三人称/假设/
# 否定/别人位置一律不算（复用既有 _clause_* 守卫）。
_SUBJECTLESS_ACTIONS = (
    "推开", "推了推", "推门", "推", "敲", "拍", "拉", "按", "撞", "贴", "靠",
    "站到", "站", "停", "退到", "退回", "退", "走到", "回到", "穿过", "走过",
    "越过", "绕过", "走进", "走出", "来到", "进了", "出了", "进门", "出门",
    "迈", "跨", "踏", "钻", "拐进", "拐过", "拐", "挪进", "挪", "直起身",
    "起身", "弯腰", "蹲", "坐", "扶", "摸", "碰", "伸手", "踩上", "踏上",
    "一踩", "踩", "落脚", "落下",
)
_PC_BODY_MARKS = ("脚", "手", "肩", "背", "膝", "掌", "指", "自己")
# 到达类身体动作（用于单句证据的 3 档）；「探身/抬头/开口」只是在场观察，
# 不表示换位置（如「比你刚探身时低了一指」不能当到达）。
_ARRIVAL_BODY_ACTIONS = ("蹲", "坐", "跨", "迈", "钻", "踩", "踏", "站", "停",
                         "靠", "扶", "摸", "碰", "伸手", "推开", "敲", "贴",
                         "落脚", "落下", "踩上", "踏上", "走进", "走出",
                         "走到", "来到", "退到", "进门", "出门")
_DOOR_NOUNS = ("正门", "门板", "门闩", "门框", "门", "铁门", "木门", "窗",
               "石阶", "台阶", "阶")


def _subjectless_pc_action(clause, sentence="", npc_names=(), pc_name="") -> bool:
    """分句是否是**省略主语的 PC 动作**（门/身体/内部标记，第三人不算）。

    「一踩一滑」「敲上去闷闷地响了两声」「正门推开」这类 KP 不写「你」，但
    动作主体只能是主角；同一句有他/她/阿海则不算。只做字面。
    句中省略主语只在**同句有 PC 线索**（你/我/自己或身体部位）时成立，否则
    「贴着院墙低下去 / 绕过那堆烂木箱」这类景物句会被误当 PC；「脚能踩上去」
    是能力描述，不算动作。
    """
    c = _text(clause)
    sent = _text(sentence) or c
    if not c or _clause_third_only(c, npc_names, pc_name):
        return False
    if _clause_modality_or_negation(c):
        return False
    # 能力/假设描述（脚能踩上去 / 手够得到）不是已发生的 PC 动作。
    if re.match(r"^(?:脚|手|肩|背|膝|掌|指)(?:能|可以|够|得)", c):
        return False
    has_pc_context = bool(
        _clause_has_pc(sent, pc_name) or ("自己" in sent)
        or any(m in sent for m in ("脚", "手", "肩", "背", "膝", "掌", "指")))
    # 「手背扫过去」「苔贴在脚边」：身体部位在句首 + 紧跟动作（不是「脚步把…」
    # 这类身体名词作主语的景物句）。
    if any(c.startswith(w) for w in _PC_BODY_MARKS) and re.match(
            r"^(?:脚|手|肩|背|膝|掌|指)(?:底|下|上|尖|背|指)?"
            r"(?:踩|踏|扫|扶|摸|伸|按|推|贴|靠|抬|缩|一|往前|往后)", c):
        return True
    # 「正门推开」：门/阶作主语 + 推/敲/拍/拉/撞 → PC 的手（被动门句）。
    if any(c.startswith(w) for w in _DOOR_NOUNS) and any(
            w in c for w in ("推开", "推", "敲", "拍", "拉", "按", "撞", "合上",
                             "带上")):
        return True
    # 「敲上去闷闷地响了两声」：门动作在句首、同句有门/窗作对象 → PC 的手
    # （如敲灯塔门；第三人称/假设已在上面排除）。
    if c.startswith(("敲", "拍", "推", "拉", "扣", "按")) and any(
            d in sent for d in _DOOR_NOUNS):
        return True
    if any(c.startswith(w) for w in _SUBJECTLESS_ACTIONS):
        return has_pc_context or c == sent.strip()
    # 「一踩一滑」「忽然一滑」：身体感受跟在句首虚词后。
    if re.match(r"^(?:一|忽|又|便|就|再)(?:踩|踏|滑|绊|撞|碰|摸)", c):
        return has_pc_context
    return False


def _sentence_pc_evidence(sent, npc_names=(), pc_name="") -> tuple[int, str]:
    """单句的 PC 到达证据强度：4=显式 PC 位移，3=PC 身体动作，2=省略主语
    动作（同句有 PC 线索），1=只有 PC 在场，0=无。"""
    s = _text(sent)
    if not s:
        return 0, ""
    for kind, pat in MOVE_PATTERNS:
        if kind == "presence":
            continue
        for m in re.finditer(pat, s):
            if _player_side_explicit(s, m.start(), npc_names, pc_name):
                return 4, _clip(s, 40)
    for clause in re.split(r"[，,；;、]+", s):
        c = _text(clause)
        if not c or _clause_third_only(c, npc_names, pc_name):
            continue
        if _clause_modality_or_negation(c):
            continue
        # 「在货垛旁站了一会儿」是停留/在场，不是到达（LV-5 hold 口径）。
        if re.search(r"(?:站|坐|停)[^，。；]{0,6}(?:一会儿|片刻|许久|一直|"
                     r"好一会|好一阵)", c):
            continue
        if _clause_has_pc(c, pc_name) and (
                any(m in c for m in _ARRIVAL_BODY_ACTIONS)
                or any(w in c for w in ("推开", "敲", "踩", "踏", "跨", "迈",
                                        "钻", "扶", "摸", "走到", "站到"))):
            return 3, _clip(c, 40)
        if _subjectless_pc_action(c, s, npc_names, pc_name):
            return 2, _clip(c, 40)
    if re.search(r"[你我]", s):
        return 1, ""
    return 0, ""


def _evidence_tokens(name) -> tuple[str, ...]:
    """证据匹配用字面：全名 → 门口基名 → 仓库类内部写法。"""
    return _dest_tokens(name)


def request_related_target(request_target, name, player_input="") -> bool:
    """候选名是否与**请求字面目标**同族（同目标/更具体/父级容器子地点）。

    只用于粒度覆盖/证据补写的权限边界；「从货垛这侧绕到暗门另一侧」里的
    货垛是途经点，不是目的地（防误写）。
    """
    req_t = _text(request_target)
    n = _text(name)
    req = _text(player_input)
    if not req_t or not n:
        return False
    if n == req_t or req_t.endswith(n) or n.endswith(req_t):
        return True
    if n in SUBPLACE_HINTS and any(
            req_t.endswith(w) for w in ("码头", "仓库", "货栈", "茶馆",
                                        "旧宅", "灯塔", "宅", "馆", "塔")):
        return bool(n in req)
    return False


def evidence_nearest_target(state, kp_text, candidates, current_name="",
                            request_target="", player_input="") -> dict:
    """按 KP 逐字证据选**最近粒度**目的地（只读，不建、不写）。

    父级 vs 子地点（货垛 vs 雾港码头 / 门房 vs 七号仓库）按证据选，不默认
    父级；同分时子地点/更具体者优先。返回 ``{name,score,kind,detail,token}``；
    证据 <2 → ``{}``。
    """
    raw = _strip_quoted(kp_text)
    if not raw:
        return {}
    sents = _sentences(raw)
    req = _text(player_input)
    try:
        npc_names = _npc_names(state) if state is not None else ()
        pc_name = _entity_name(_pc_entity(state)) if state is not None else ""
    except Exception:      # noqa: BLE001 - 只读失败按无 NPC/PC 名
        npc_names, pc_name = (), ""
    best: dict = {}
    seen: list[str] = []
    for cand in (candidates or []):
        name = _text(cand)
        if not name or name in seen:
            continue
        seen.append(name)
        if name == _text(current_name):
            continue
        try:
            if _microplace_hit(name, state):
                continue
        except Exception:      # noqa: BLE001 - 判定失败按非微地点
            pass
        tokens = [t for t in _evidence_tokens(name) if t]
        score, detail, token = 0, "", ""
        for i, sent in enumerate(sents):
            hit_tok = next((t for t in tokens if t and t in sent), "")
            if not hit_tok:
                continue
            sc, det = _sentence_pc_evidence(sent, npc_names, pc_name)
            # 「货垛这边/那头」这种句首地点 + 方位词 → 至少 2（PC 所在处）。
            if sc < 2 and sent.strip().startswith(hit_tok) and any(
                    x in sent for x in ("这边", "那边", "这里", "那里",
                                        "跟前")):
                sc, det = 2, _clip(sent, 40)
            if sc < 2:
                # 跨句只在**显式 PC 位移**（4）时补 2；身体/在场不跨句，
                # 否则「你伏着…」会被借给上一句的景物地点。
                for j in (i - 1, i + 1):
                    if 0 <= j < len(sents):
                        sc2, det2 = _sentence_pc_evidence(
                            sents[j], npc_names, pc_name)
                        if sc2 >= 4:
                            sc, det = 2, det2
                            break
            if sc > score:
                score, detail, token = sc, det, hit_tok
        # 「目标 + 里/内/中」内部标记 + 全段 PC 身体证据 → 2（首达内部）。
        if score < 2:
            for tok in tokens:
                if tok and re.search(re.escape(tok) + r"(?:里|内|中)", raw):
                    for sent in sents:
                        sc2, det2 = _sentence_pc_evidence(
                            sent, npc_names, pc_name)
                        if sc2 >= 3:
                            score, detail, token = 2, det2, tok
                            break
                if score >= 2:
                    break
        # 请求字面只作**粒度**线索（由调用方 request_related_target 判），不当
        # 到达证据：「走到七号仓库门口」+ KP 只写仓库外观时不能写。
        # 唯一例外：请求把具体子地点写成落点（「在货垛旁站住」），且
        # KP 也写到该子地点、正文没有「看不见/得看」类未完成线索 → 2。
        if score < 2 and name in SUBPLACE_HINTS and req and re.search(
                r"(?:在|到|走到|走进|进|回|回到|停在|站在|靠近)"
                r"[^，。；！？]{0,3}" + re.escape(name), req) \
                and any(t and t in raw for t in tokens) \
                and not re.search(r"看不见|看不到|看不清|得看|另找|上不去|"
                                  r"翻不过|进不去|还没|没能", raw):
            score, detail, token = 2, name, tokens[0] if tokens else name
        if score < 2:
            continue
        row = {"name": name, "score": score, "detail": detail,
               "token": token, "kind": ("movement" if score >= 3 else "implicit")}
        key = (score,
               1 if name in SUBPLACE_HINTS else 0,
               _dest_specificity(name), len(name))
        if not best or key > best["_key"]:
            row["_key"] = key
            best = row
    best.pop("_key", None)
    return best


def _pc_directional_move(sent, npc_names=(), pc_name="") -> bool:
    """句内是否有显式 PC **方向位移**（「你贴着后墙走」），不含「推开/打开」。"""
    s = _text(sent)
    for kind, pat in MOVE_PATTERNS:
        if kind == "presence":
            continue
        for m in re.finditer(pat, s):
            if _player_side_explicit(s, m.start(), npc_names, pc_name):
                return True
    return bool(re.search(
        r"(?:贴着|顺着|沿着|朝着|往|向|朝)[^，。；]{0,10}"
        r"(?:走|行|挪|去|拐|绕|退|进|出)", s))


def _dest_specificity(name) -> int:
    """地名粒度（字面）：房间/门 4 > 构件 3 > 建筑 2 > 区域 1 > 其他 0。"""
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


def destination_in_evidence(kp_text, target, arrival_detail="",
                            evidence="") -> bool:
    """目的地是否被本轮 KP 的**到达证据**字面支撑（假边守卫，只读）。

    目的地只在别处被提及、到达句里没有它 → 不建边（页面/clock 仍按写入面
    的目的地走），由调用方记 edge_suppressed。
    """
    name = _text(target)
    tokens = [t for t in _dest_tokens(name) if t]
    if not tokens:
        return False
    text = _text(kp_text)
    for anchor in (_text(arrival_detail), _text(evidence)):
        if anchor and any(tok in anchor for tok in tokens):
            return True
        for m in re.finditer(re.escape(anchor), text) if anchor else ():
            sent = _sentence_at(text, m.start())
            if any(tok in sent for tok in tokens):
                return True
    for sent in _sentences(text):
        if any(tok in sent for tok in tokens):
            sc, _det = _sentence_pc_evidence(sent)
            if sc >= 2:
                return True
    return False


def _door_state(kp_text) -> str:
    """门状态：``closed`` / ``open`` / ``""``（只做字面，不猜）。"""
    s = _text(kp_text)
    if not s:
        return ""
    if any(m in s for m in DOOR_CLOSED_MARKERS):
        return "closed"
    if any(m in s for m in DOOR_OPEN_MARKERS):
        return "open"
    return ""


def _has_door_token(text, target_name="") -> bool:
    s = _text(text)
    name = _text(target_name)
    tokens = ("门口", "门边", "门前", "门板", "门框", "门槛", "塔门", "铁门",
              "木门", "布帘", "帘子", "门")
    return any(tok and (tok in s or tok in name) for tok in tokens)


def threshold_evidence(kp_text, target_name, npc_names=(),
                       pc_name: str = "") -> tuple[str, str]:
    """门口目标（X门口/门边/门前）的 threshold 到达证据。

    PC 已到门口（推/伸手/摸/撞/站/退到/脚下…）→ threshold；门没开也只停在
    门口，**不写门内**。只认字面：PC 主语或句首身体部位（脚下/手/肩/背…），
    第三人称/引号/假设不算。
    """
    name = _text(target_name)
    if not any(name.endswith(sfx) for sfx in APPROACH_SUFFIXES):
        return ("", "")
    raw = _strip_quoted(kp_text)
    if not raw or not _has_door_token(raw, name):
        return ("", "")
    omitted_hits: list[str] = []
    for sent in _sentences(raw):
        for clause in re.split(r"[，,；;、]+", sent):
            c = _text(clause)
            if not c or _clause_third_only(c, npc_names, pc_name):
                continue
            if _clause_modality_or_negation(c):
                continue
            has_pc = _clause_has_pc(c, pc_name)
            # 门/铁皮上的漆「被手按下去」——身体部位可在被动句里。
            body_implied = bool(
                re.match(r"^(?:脚下|脚|手|肩|背|膝|身子|身体|人)", c)
                or re.search(r"(?:手|脚|掌|指|肩|背|膝)", c))
            # KP 常省略主语（「敲上去…」
            # 「正门推开」），门/身体动作的主体仍是 PC → threshold。
            omitted = _subjectless_pc_action(c, sent, npc_names, pc_name)
            if not (has_pc or body_implied or omitted):
                continue
            if not any(m in c for m in DOOR_ACTION_MARKERS):
                continue
            if (any(m in c for m in IMPLICIT_VIEW_ONLY)
                    and not any(m in c for m in ("推", "伸手", "摸", "碰",
                                                 "撞", "扶", "贴", "靠",
                                                 "站", "脚下"))):
                continue
            # 显式 PC 句优先于省略主语句（「你伸手一推」
            # 比前一句「推的时候只吱了一声」更像到达证据）。
            if has_pc or body_implied:
                return ("threshold", _clip(c, 40))
            omitted_hits.append(_clip(c, 40))
    if omitted_hits:
        return ("threshold", omitted_hits[0])
    return ("", "")


def _interior_anchor(raw, target_name) -> str:
    """目标是否落在内部/地面空间（里/内/中、目标+的+木板、巷子空间）。"""
    name = _text(target_name)
    tokens = _dest_tokens(name)
    s = _text(raw)
    if not s:
        return ""
    for tok in tokens:
        if tok and re.search(re.escape(tok) + r"(?:里|内|中|里头|里面)", s):
            return tok
    for sent in _sentences(s):
        if any(tok and tok in sent for tok in tokens):
            for marker in INTERIOR_MARKERS:
                if marker in sent:
                    return marker
    for tok in tokens:
        if tok and re.search(re.escape(tok)
                             + r"的(?:木板|地面|地板|甲板|石阶|台阶|土|泥|沙|地|门板|门框|门槛)",
                             s):
            return "ground"
    if ("巷" in name or "街" in name) and re.search(
            r"(?:巷子|巷口|街上|街面)[^。！？\n]{0,12}(?:不宽|很窄|窄|深|静|"
            r"暗|空|直|湿|潮|宽|长)", s):
        return "alley"
    for sent in _sentences(s):
        text_s = _text(sent)
        for tok in tokens:
            if tok and text_s.startswith(tok) and re.search(
                    r"不宽|很窄|窄|深|静|暗|空|低矮|直|湿|潮|暖|亮|黑|矮|小",
                    text_s):
                return "space"
    return ""


def _implicit_body_clauses(raw, target_name, npc_names, pc_name=""):
    """隐含到达的 PC 证据分句：``(strong, weak)``。

    strong = PC 主语 + 身体/在场动作；weak = 无 PC 主语的句首进门/门开动作，
    只在「请求就是进入」且 KP 有内部气味/温度等感知时作为最后兜底。
    """
    strong: list[str] = []
    weak: list[str] = []
    for sent in _sentences(_text(raw)):
        # 条件/假设整句不算（与 motion_filter 同口径：不能只留后半句当到达）。
        if re.match(r"\s*(?:如果|假如|要是|若是|倘若|万一|假设|设想)", sent):
            continue
        for clause in re.split(r"[，,；;、]+", sent):
            c = _text(clause)
            if not c or _clause_modality_or_negation(c):
                continue
            # 「光柱照进去/往里照」是看，不是人进去。
            if re.search(r"照进去|扫进去|照向里|往里照|往里打|光柱照|光照进", c):
                continue
            if _clause_third_only(c, npc_names, pc_name):
                continue
            body = any(m in c for m in IMPLICIT_BODY_MARKERS)
            if any(m in c for m in IMPLICIT_VIEW_ONLY) and not body:
                continue
            # 省略主语的 PC 证据——「自己脚下」
            # 「手电的光柱」这类自指/随身物，等同 PC 在场。
            pc_implied = _clause_has_pc(c, pc_name) or ("自己" in c) \
                or ("手电" in c)
            if pc_implied and body:
                strong.append(c)
                continue
            if re.match(r"^(?:进门|出门|穿过|走过|越过|绕过|走进|走出|走到|"
                        r"来到|回到|进了|出了|迈|跨|踏|钻进|拐进|直起身|起身|"
                        r"脚下|手|脚)", c):
                if body or any(m in c for m in ("进门", "穿过", "走进", "走出",
                                                 "走到", "迈进", "跨进", "踏进",
                                                 "钻进", "进了", "出了")):
                    weak.append(c)
                    continue
            if re.match(r"^(?:门|木门|铁门|塔门|布帘|帘子|门板)", c) \
                    and any(m in c for m in ("推开", "滑开", "掀开", "一掀",
                                             "打开")):
                weak.append(c)
    return strong, weak


def _request_is_enter(state, player_input) -> bool:
    """请求是否是进入类（enter / 动词含进·入·钻·迈·跨·踏·闯）。"""
    try:
        req = parse_request(state, player_input) if _text(player_input) else {}
    except Exception:      # noqa: BLE001 - 解析失败按非进入
        req = {}
    if _text(req.get("kind")) == "enter":
        return True
    verb = _text(req.get("verb"))
    return any(ch in verb for ch in ("进", "入", "钻", "迈", "跨", "踏", "闯"))


def implicit_evidence(state, kp_text, target_name, npc_names=(),
                      pc_name: str = "",
                      player_input: str = "",
                      current_name: str = "") -> tuple[str, str]:
    """隐含到达：KP 内部标记 + PC 身体/在场证据 → ``("implicit", 证据)``。

    走进/跨进/站在里面、屋里/棚里/仓库里、门口站着，且**有 PC 证据**才算；
    只推门（无内部动作）、光柱照进去（主语光）、别人在里面（第三人称）、
    假设/否定/引语都不算。门明确锁着/推不开 → 不进 Place。
    """
    name = _text(target_name)
    if not name or any(name.endswith(sfx) for sfx in APPROACH_SUFFIXES):
        return ("", "")
    if _microplace_hit(name, state):
        return ("", "")
    raw = _strip_quoted(kp_text)
    if not raw:
        return ("", "")
    door_closed = _door_state(raw) == "closed"
    if state is not None:
        exact = _exact_place(state, name)
        sub = _subplace_of_registered(state, name)
        if not exact and not sub:
            return ("", "")
    tokens = _dest_tokens(name)
    has_token = any(tok and tok in raw for tok in tokens)
    # 请求是 current 的更具体子地点（栈桥→栈桥尽头）时，KP 不必
    # 重复写全名；PC 身体/在场证据即可（父=current，子地点不同 → 要写）。
    # 反向：current 是目标的门口（七号仓库门口→七号仓库）时，KP 写「里头」
    # + PC 手电/身体动作也算进入（隐含到达）。
    is_child_target = bool(current_name
                           and _strict_subplace_of(current_name, name))
    is_parent_target = bool(current_name
                            and _strict_subplace_of(name, current_name))
    near_current = is_child_target or is_parent_target
    if not has_token and not near_current:
        return ("", "")
    interior = _interior_anchor(raw, name)
    if not interior:
        # 房间子地点（一楼）继承父地点
        # （七号仓库）的内部标记——KP 写「库内很静」即在同一建筑内部。
        try:
            pid = _text((_exact_granular(state, name) or {}).get("id")) \
                if state is not None else ""
            if pid:
                graph = load_graph(state)
                pname = _place_name(state, _parents(state, graph, pid)[0])
                if pname and pname != name:
                    interior = _interior_anchor(raw, pname)
        except Exception:      # noqa: BLE001 - 只读失败按无内部标记
            interior = ""
    if not interior and name in SUBPLACE_HINTS:
        # 房间/门房类子地点：KP 有任一内部标记（库内/屋里/里面）即在同一建筑
        # 内部（一楼 + 「库内很静」）。
        for marker in INTERIOR_MARKERS:
            if marker in raw:
                interior = marker
                break
    if not interior:
        if not near_current:
            return ("", "")
        if is_parent_target and not any(m in raw for m in INTERIOR_MARKERS):
            return ("", "")
    strong, weak = _implicit_body_clauses(raw, name, npc_names, pc_name)
    # 「只推门」不算：目标附近有门口字面且没有「目标+里/内/中」时，strong
    # 必须含过门槛后的内部动作（开手电/蹲/扶/踩/摸/开口…），站/停/脚下不够。
    door_near = (any(x in raw for x in ("门口", "门边", "门前"))
                 and not any(re.search(re.escape(tok) + r"(?:里|内|中)", raw)
                             for tok in tokens if tok))
    acts = IMPLICIT_INSIDE_ACTIONS if door_near else IMPLICIT_BODY_ACTIONS
    body_strong = [c for c in strong if any(m in c for m in acts)]
    # 门锁着只否**进不去**；KP 已写 PC 在内部（强证据）时，
    # 「身后铁门锁着」是门在身后，不否到达。
    if door_closed and not body_strong:
        return ("", "")
    priority = ("开手电", "蹲", "扶", "踩", "踏", "伸手", "摸",
                "碰", "指尖", "踩上", "踏上", "开口", "问", "喊",
                "跨", "迈", "钻", "脚下")
    for c in body_strong:
        if any(m in c for m in priority):
            return ("implicit", _clip(c, 40))
    if body_strong:
        return ("implicit", _clip(body_strong[0], 40))
    if (weak and not door_closed and _request_is_enter(state, player_input)
            and any(m in raw for m in IMPLICIT_SENSORY_MARKERS)):
        return ("implicit", _clip(weak[0], 40))
    return ("", "")


def _expand_generic_target(state, name, current_name="") -> str:
    """裸位置词（门口/门边/门前）→ current 父级 + 门口（只读，不建）。

    请求写「走到门口的石阶上」时，target 只有「门口」，不是 Place；按 current
    的父级补成「七号仓库门口」，已登记则复用，未登记则不猜（返回 ""）。
    """
    s = _text(name)
    cur = _text(current_name)
    if not s or not cur or s not in APPROACH_SUFFIXES:
        return ""
    try:
        graph = load_graph(state)
        cid = _text((_exact_granular(state, cur) or {}).get("id"))
        pname = _place_name(state, _parents(state, graph, cid)[0]) if cid else ""
    except Exception:      # noqa: BLE001 - 只读失败按无父级
        pname = ""
    for base in (pname, cur):
        if not base:
            continue
        cand = base + s
        try:
            hit = _exact_place(state, cand) or _suffix_place(state, cand)
        except Exception:      # noqa: BLE001 - 只读防呆
            hit = {}
        if hit and _text(hit.get("name")):
            return _text(hit.get("name"))
    return ""


def _exit_threshold_evidence(state, kp_text, target_name, current_name,
                             player_input="") -> str:
    """current 是目标基名的子地点 + KP 写门外/正门 → 到门口（省略主语）。

    「从堂屋穿过正门，站到旧宅门口」的 KP 全是门/门外描写（没有「你」）——
    current=堂屋 的父级是沈家旧宅，KP 明写「正门…门外就是巷子」且请求写
    穿过/门口 → threshold（到门口）。
    """
    name = _text(target_name)
    cur = _text(current_name)
    suffix = next((sfx for sfx in APPROACH_SUFFIXES if name.endswith(sfx)), "")
    if not name or not cur or not suffix:
        return ""
    base = name[:-len(suffix)]
    if not base:
        return ""
    raw = _strip_quoted(kp_text)
    if not raw:
        return ""
    if not any(m in raw for m in ("门外", "外头", "外面", "出门", "正门")):
        return ""
    if not any(m in _text(player_input) for m in
               ("穿过", "走出", "出门", "门口", "站到", "走到", base)):
        return ""
    if kp_veto(raw, name):
        return ""
    try:
        graph = load_graph(state)
        cid = _text((_exact_granular(state, cur) or {}).get("id"))
        pname = _place_name(state, _parents(state, graph, cid)[0]) if cid else ""
    except Exception:      # noqa: BLE001 - 只读防呆
        pname = ""
    if pname != base:
        return ""
    for sent in _sentences(raw):
        if any(m in sent for m in ("门外", "外头", "外面", "正门", "出门")):
            return _clip(sent, 40)
    return ""


def rule_arrival_arm(state, kp_text, target_name, current_name="",
                     player_input="") -> dict:
    """确定性规则到达臂：threshold / implicit / 子地点。

    只给 verifier gate 一条**字面到达**兜底，当语义检定说"没有位移"但 KP 明写
    PC 到门口/在里面时补召回。不满足证据（无 PC 身体/在场句、门锁死、否决词、
    微地点）→ ``{}``，不写。另补裸位置词展开（门口→父级+门口）与「从子里到
    门口」的省略主语到达。
    """
    name = _text(target_name)
    expanded = _expand_generic_target(state, name, current_name)
    if expanded:
        name = expanded
    if not name or _microplace_hit(name, state):
        return {}
    if current_name and _text(current_name) == name:
        return {}
    raw = _strip_quoted(kp_text)
    if not raw:
        return {}
    veto = kp_veto(raw, name)
    if veto and veto not in DOOR_VETO_MARKERS:
        return {}
    try:
        npc_names = _npc_names(state) if state is not None else ()
        pc_name = _entity_name(_pc_entity(state)) if state is not None else ""
    except Exception:      # noqa: BLE001 - 只读失败按无 NPC/PC 名
        npc_names, pc_name = (), ""
    suffix = next((sfx for sfx in APPROACH_SUFFIXES if name.endswith(sfx)), "")
    if suffix:
        if veto:
            return {}
        kind, detail = threshold_evidence(kp_text, name, npc_names, pc_name)
        if detail:
            return {"ok": True, "kind": "threshold", "target": name,
                    "detail": detail, "reason": "threshold_pc_at_door"}
        detail = _exit_threshold_evidence(state, kp_text, name, current_name,
                                          player_input)
        if detail:
            return {"ok": True, "kind": "threshold", "target": name,
                    "detail": detail, "reason": "threshold_exit_child"}
        base = name[:-len(suffix)]
        if base:
            kind, detail = implicit_evidence(
                state, kp_text, base, npc_names, pc_name, player_input,
                current_name)
            if detail:
                return {"ok": True, "kind": "implicit", "target": base,
                        "detail": detail,
                        "reason": "implicit_inside_approach"}
        return {}
    # 显式 PC 位移句 + 目标名同句（「你贴着后墙走」）→ 到达。
    # 只认方向位移（走/挪/拐/绕/退/进/出/沿/顺/往/向），不拿「推开/站在」当到达。
    for sent in _sentences(raw):
        if not any(tok and tok in sent for tok in _dest_tokens(name)):
            continue
        if _clause_third_only(sent, npc_names, pc_name):
            continue
        if not _pc_directional_move(sent, npc_names, pc_name):
            continue
        sc, det = _sentence_pc_evidence(sent, npc_names, pc_name)
        if sc >= 3:
            return {"ok": True, "kind": "movement", "target": name,
                    "detail": det or _clip(sent, 40),
                    "reason": "pc_movement_named"}
    kind, detail = implicit_evidence(
        state, kp_text, name, npc_names, pc_name, player_input,
        current_name)
    if detail:
        # 门锁类否决（锁着/推不开）不否「已在里面」——如「身后铁门锁着」。
        # 路径否决（半路/没到）早在上面拦掉。
        return {"ok": True, "kind": "implicit", "target": name,
                "detail": detail, "reason": "implicit_pc_inside"}
    return {}


def arrival_evidence(kp_text, target_name, npc_names=(),
                     pc_name: str = "", request=None, state=None,
                     raw_text: str = "", player_input: str = "",
                     current_name: str = "") -> tuple[str, str]:
    """KP 到达证据 → ``(kind, detail)``：``("dest", 词)`` / ``("movement", 词)``。

    请求只是请求。KP 必须出现目的地名（字面）或**玩家侧**位移动词；NPC 的
    「走进/站在」、景物/光的「落在」、数量短语里的「动了一下」都不算。
    位置词（上去/下来/楼上/楼下/隔层…）必须绑定 PC，不凭景名。
    攀爬/翻越只认 落到/站稳/翻过去/到了，且排除同句失败信号；翻上不算。
    两者都没有 → ``("", "")`` → 不写。
    字面证据都没有时，才走 threshold / implicit 兜底（门口目标优先 threshold；
    内部目标按隐含到达），仍不放松既有证据门。
    """
    s = _text(kp_text)
    if not s:
        return ("", "")
    if _is_climb_request(request):
        return _climb_arrival(s, npc_names, pc_name)
    for tok in _dest_tokens(target_name):
        if tok in s:
            return ("dest", tok)
    for _kind, pat in MOVE_PATTERNS:
        if _kind == "presence":
            # 「你站在门板前」只是当前站位，不是到达目的地；presence 必须
            # 另有目的地名（上面 dest token 已覆盖）才算。
            continue
        for m in re.finditer(pat, s):
            # 非攀爬的位移动词也须绑定 PC（你/我/PC 名）；不把句首
            # 「走出去二十来步」这种无主语句当到达。
            if not _player_side_explicit(s, m.start(), npc_names, pc_name):
                continue
            return ("movement", m.group(0))
    for marker in ARRIVAL_LOCATIVE_MARKERS:
        for m in re.finditer(re.escape(marker), s):
            prev = s[m.start() - 1] if m.start() > 0 else ""
            if prev in LOCATIVE_VERB_PREFIXES:
                continue      # 停下来 / 放下来 / 看上去：复合动词，不是位移
            if _player_side_explicit(s, m.start(), npc_names, pc_name):
                return ("movement", marker)
    exit_kind = _exit_arrival(s, request)
    if exit_kind[0]:
        return exit_kind
    # 仅在上面的字面证据全无时兜底。
    raw = _text(raw_text) or s
    name = _text(target_name)
    if any(name.endswith(sfx) for sfx in APPROACH_SUFFIXES):
        th = threshold_evidence(raw, name, npc_names, pc_name)
        if th[0]:
            return th
    imp = implicit_evidence(state, raw, name, npc_names, pc_name,
                            player_input, current_name)
    if imp[0]:
        return imp
    return ("", "")


def _arrival_overrides_veto(kp_text, arrival, veto) -> bool:
    """到达证据优先于路径否决：到达词与非否决句同在才成立。"""
    kind, detail = arrival
    if not detail or not veto:
        return False
    strong = (detail in ARRIVAL_LOCATIVE_MARKERS
              or detail in CLIMB_ARRIVAL_MARKERS
              or (kind == "dest" and len(detail) >= 2 and detail != "门"))
    if not strong:
        return False
    s = _text(kp_text)
    for m in re.finditer(re.escape(detail), s):
        prev = s[m.start() - 1] if m.start() > 0 else ""
        if detail in ARRIVAL_LOCATIVE_MARKERS and prev in LOCATIVE_VERB_PREFIXES:
            continue
        if veto not in _sentence_at(s, m.start()):
            return True
    return False


def _sentences(kp_text) -> list[str]:
    return [x for x in re.split(r"[。！？\n]+", _text(kp_text)) if x.strip()]


def _has_movement(sentence: str) -> bool:
    return any(re.search(pat, sentence) for _kind, pat in MOVE_PATTERNS)


def passage_marker(kp_text, target_name) -> str:
    """KP 本轮句内的通行构件 → 词；无 → ""（无证据边不建）。"""
    name = _text(target_name)
    tokens = _dest_tokens(name)
    sents = _sentences(kp_text)
    # 第一优先：同时有「目的地/位移」的句子；第二：任意有构件的句子。
    for sent in sents:
        if not (any(tok in sent for tok in tokens) or _has_movement(sent)):
            continue
        rest = sent.replace(name, "") if name else sent
        for noun in PORTAL_NOUNS:
            if noun in rest:
                return noun
    for sent in sents:
        rest = sent.replace(name, "") if name else sent
        for noun in PORTAL_NOUNS:
            if noun in rest:
                return noun
    return ""


# ============================================================
# Place：解析 / 建实体 / 图行
# ============================================================
def _resolve_parent_base(state, base) -> str:
    """父级基名 → place id；解析不出 → ""（只读，不建）。"""
    s = _text(base).strip(" 的了在里内中")
    if not s:
        return ""
    try:
        hit = (_exact_place(state, s) or _suffix_place(state, s)
               or _exact_granular(state, _alias_place(state, s) or s))
    except Exception:      # noqa: BLE001 - 只读防呆
        hit = {}
    return _text((hit or {}).get("id"))


# 子地点/房间名后缀：`七号仓库门房` → 父 `七号仓库`；`门房` 本身不拆。
_PARENT_ROOM_SUFFIXES = ("门房", "棚门口", "棚门")


def _parent_from_kp(state, name, kp_text) -> str:
    """从 KP 原文的**字面所有格**推父：``七号仓库的门房`` → 七号仓库。

    只做「X的<name>」与「X门房/X棚门口」两种字面形态；解析不出 → ""。
    门房未登记时靠这句把 parent 落成七号仓库，而不是 current 码头。
    """
    s = _text(name)
    text = _text(kp_text)
    if not s or not text:
        return ""
    try:
        pat = re.compile(r"([^，。；！？、“”「」『』\s]{2,12})的" + re.escape(s))
        for m in pat.finditer(text):
            pid = _resolve_parent_base(state, m.group(1))
            if pid:
                return pid
    except re.error:       # noqa: BLE001 - 坏 pattern 按无父
        pass
    for sfx in _PARENT_ROOM_SUFFIXES:
        if s.endswith(sfx) and len(s) > len(sfx):
            pid = _resolve_parent_base(state, s[:-len(sfx)])
            if pid:
                return pid
    return ""


def _infer_parent(state, graph, name, current_id, kp_text="") -> str:
    """给新/未记录 place 推父：KP 所有格 → 字面前缀子地点 → 门口类 → 子地点。"""
    s = _text(name)
    kp_pid = _parent_from_kp(state, s, kp_text)
    if kp_pid:
        return kp_pid
    # 栈桥尽头 → 栈桥（字面前缀 + 子地点尾巴）。
    sub = _subplace_of_registered(state, s)
    if sub and _text(sub.get("id")):
        return _text(sub.get("id"))
    for sfx in APPROACH_SUFFIXES:
        if s.endswith(sfx) and len(s) > len(sfx):
            base = s[:-len(sfx)]
            b = _exact_place(state, base) or _suffix_place(state, base)
            if b:
                return b["id"]
    if s in SUBPLACE_HINTS and current_id and not placetree_containment_only():
        # 开 PLACE_PARENT_CONTAINMENT_ONLY 时**删掉**这条
        # 「默认挂当前节点/当前父」兜底——它答不出「进入它是否必须先进入外层」
        # （栈桥/窄巷子挂到门房就是这么来的）。关态逐项照旧。
        cp, cs = _parents(state, graph, current_id)
        return cp or cs or current_id
    return ""


def _place_tree_module():
    """惰性取 ``coc.place_tree``（本体层；取不到/关态 → 调用方按关处理）。"""
    try:
        from coc import place_tree as _pt
        return _pt
    except Exception:      # noqa: BLE001 - 本体层不可用不影响既有地点写入
        return None


def create_place_entity(state, graph, name, round_no: int, kp_text: str,
                        request_text: str = "", parent_id: str = "",
                        source: str = SOURCE,
                        origin_kind: str = "scene_graph_arrival",
                        allow_same_name: bool = False) -> dict:
    """建 ``type=place`` 实体（**唯一建实体内核**）：实体/坐标/图行；失败 → ``{}``。

    开关关时 ``ensure_place`` 直接调本函数（行为逐项不变）；开关开时
    ``place_tree.create_node`` 也回调本函数（不复制第二套建法）。
    建实体内核**先查已登记精确同名**（``find_entity_by_name`` 同口径）；命中即
    复用该实体 id，不再建第二个。这是「同名 Place 0」的最后一道不变式：
    同一轮两次建点（tree 建点后写入原语再按名解析不到）会在唯一建点内核上
    被掐掉，任何调用路径都不会留下重复节点。
    ``allow_same_name=True``（只在 ``PLACE_PATH_SCOPED=1`` 时由
    ``place_tree.create_node`` 传入）= 地点身份是 **(父节点, 名字)**，同名但
    不同父是**两个节点**；同名复用由调用方的作用域判定负责。缺省 False →
    逐字现状（同名 Place 0）。
    """
    s = _text(name)
    if not s:
        return {}
    # 同名复用（只认 canonical 精确名，不做别名/后缀，避免粒度回退）。
    try:
        same = state.find_entity_by_name(s) if not allow_same_name else None
    except Exception:      # noqa: BLE001 - 只读防呆
        same = None
    if isinstance(same, dict) and _text(same.get("type")) == PLACE_TYPE:
        eid = _text(same.get("id"))
        if eid:
            pp, _ps = _placement_parent(state, eid)
            _record_place_row(state, graph, eid, round_no,
                              _text(parent_id) or pp)
            return {"id": eid, "name": _entity_name(same) or s,
                    "parent_id": pp or _text(parent_id), "reused": True}
    quote = _clip(kp_text, 160)
    # 玩家请求原文不是世界事实：不写进实体 data（只在 report/Transfer 留 provenance）。
    data = {
        "core": {"name": s},
        "origin": {"kind": _text(origin_kind) or "scene_graph_arrival",
                   "source": _text(source) or SOURCE,
                   "quote": quote, "round": _round_of(round_no)},
    }
    try:
        eid = state.create_entity(PLACE_TYPE, data,
                                  source=_text(source) or SOURCE,
                                  round_no=round_no)
    except TypeError:
        try:
            eid = state.create_entity(PLACE_TYPE, data,
                                      source=_text(source) or SOURCE)
        except Exception:      # noqa: BLE001 - 建失败 → 走 fallback（不写半条边）
            return {}
    except Exception:          # noqa: BLE001
        return {}
    eid = _text(eid)
    if not eid:
        return {}
    try:
        ent = state.get_entity(eid)
    except Exception:          # noqa: BLE001
        ent = None
    if not isinstance(ent, dict) or _text(ent.get("type")) != PLACE_TYPE:
        return {}
    parent = _text(parent_id)
    if parent:
        try:
            _entity_model.set_placement(
                state, eid, importance="minor", scene_id=parent,
                parent_id=parent)
        except Exception:      # noqa: BLE001 - 坐标落不下不影响地点行/图行
            pass
    _record_place_row(state, graph, eid, round_no, parent)
    return {"id": eid, "name": s, "parent_id": parent}


def ensure_place(state, graph, name, round_no: int, kp_text: str,
                 request_text: str = "", current_id: str = "",
                 source: str = SOURCE, place_type: str = "",
                 place_aliases=None, place_evidence: str = "") -> dict:
    """目标名 → place 实体 ``{id, name, parent_id}``；建不出 → ``{}``。

    已登记（精确名/别名/后缀命中）直接复用；未登记且名字通过 B 的地点名判定
    才建 ``type=place``（source 缺省 scene_graph，origin 存 KP 引文/轮号；
    玩家请求原文只留在 report/Transfer provenance，不写实体 data）。
    ``source`` 只给写入背书用（写入臂传 ``location_verifier``，实体 origin 记
    谁建的），判定与建法不变。
    ``PLACE_TREE_ENABLED=1`` 时：
    · 复用/新建后把 ``place_type/parent/aliases/evidence`` 记进本体行
      （唯一写在 ``place_tree.note_place``）；
    · 新建走 ``place_tree.create_node``（仍回调本文件 ``create_place_entity``，
      不复制第二套建实体代码）；
    · ``micro/threshold`` 由本体层要求必须挂父，建不出 → ``{}``。
    关态：一次判断都不走（逐项回到本函数原行为）。
    """
    s = _text(name)
    if not s:
        return {}
    hit = _exact_granular(state, s)
    if hit:
        pp, ps = _placement_parent(state, hit["id"])
        parent_id = (pp or ps
                     or _infer_parent(state, graph, s, current_id, kp_text))
        _record_place_row(state, graph, hit["id"], round_no, parent_id)
        pt = _place_tree_module()
        if pt is not None and pt.enabled():
            try:
                pt.note_place(
                    state, place_id=hit["id"], name=hit.get("name") or s,
                    type=place_type, parent_id=parent_id,
                    aliases=place_aliases,
                    evidence=place_evidence or kp_text,
                    round_no=round_no, source=source, graph=graph)
            except Exception:      # noqa: BLE001 - 本体行失败不影响既有写入
                pass
        return dict(hit)
    reject = _place_name_reject(s, state=state)
    if reject:
        return {}
    # 图行里已有同名 place 且实体还在 → 复用，
    # 不建第二个（实体是存在性权威；图行只是这条复用路径的第二个索引）。
    try:
        for _pid, _row in (graph.get("places") or {}).items():
            if _text((_row or {}).get("name")) != s:
                continue
            _ent = state.get_entity(_pid)
            if isinstance(_ent, dict) and _text(_ent.get("type")) == PLACE_TYPE:
                _pp, _ps = _placement_parent(state, _pid)
                _record_place_row(state, graph, _pid, round_no, _pp)
                return {"id": _text(_pid),
                        "name": _entity_name(_ent) or s,
                        "parent_id": _pp}
    except Exception:      # noqa: BLE001 - 只有读防呆，失败按原路径建点
        pass
    parent_id = _infer_parent(state, graph, s, current_id, kp_text)
    pt = _place_tree_module()
    if pt is not None and pt.enabled():
        try:
            node = pt.create_node(
                state, s, type=place_type, parent_id=parent_id,
                aliases=place_aliases,
                evidence=place_evidence or kp_text,
                round_no=round_no, source=source, kp_text=kp_text,
                request_text=request_text, graph=graph,
                current_id=current_id,
                create_kernel=create_place_entity)
        except Exception:      # noqa: BLE001 - 本体层异常按建不出
            node = {}
        if isinstance(node, dict) and _text(node.get("id")):
            _nid = _text(node.get("id"))
            _nparent = _text(node.get("parent_id")) or parent_id
            _record_place_row(state, graph, _nid, round_no, _nparent)
            return {"id": _nid,
                    "name": _text(node.get("name")) or s,
                    "parent_id": _nparent}
        return {}
    return create_place_entity(state, graph, s, round_no, kp_text,
                               request_text, parent_id, source)


def _record_place_row(state, graph, pid, round_no: int, parent_id: str = "") -> None:
    eid = _text(pid)
    if not eid:
        return
    places = graph.setdefault("places", {})
    row = places.get(eid)
    if not isinstance(row, dict):
        p, sc = _placement_parent(state, eid)
        row = {"id": eid, "name": _place_name(state, eid),
               "parent_id": p or _text(parent_id),
               "scene_id": sc,
               "created_round": _round_of(round_no)}
        places[eid] = row
    elif parent_id and not row.get("parent_id"):
        row["parent_id"] = _text(parent_id)
    if not row.get("name"):
        row["name"] = _place_name(state, eid)


# ============================================================
# 图状态 / 当前 place
# ============================================================
def load_graph(state) -> dict:
    try:
        raw = state.get_data(STATE_TYPE, GRAPH_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        raw = None
    graph = dict(raw) if isinstance(raw, dict) else {}
    graph.setdefault("places", {})
    graph.setdefault("portals", {})
    graph.setdefault("placement", "")
    graph.setdefault("placement_name", "")
    return graph


def current_place(state, graph) -> tuple[str, str]:
    """当前 place → ``(entity_id, name)``；只读图/clock，不自动转移。"""
    pid = _text(graph.get("placement"))
    if pid:
        name = _place_name(state, pid)
        if name:
            return pid, name
    name = _text(graph.get("placement_name"))
    if not name:
        try:
            now = state.get_data(CLOCK_TYPE, CLOCK_NOW_KEY, None)
        except Exception:      # noqa: BLE001
            now = None
        name = _text((now or {}).get(PLACE_KEY)) if isinstance(now, dict) else ""
    if not name:
        return "", ""
    hit = _exact_granular(state, name)
    return (_text(hit.get("id")), name)


def _clip_cap(text) -> str:
    cap = _place_cap()
    return _text(text)[:cap]


def _clock_now(state) -> dict | None:
    try:
        now = state.get_data(CLOCK_TYPE, CLOCK_NOW_KEY, None)
    except Exception:      # noqa: BLE001
        return None
    return dict(now) if isinstance(now, dict) and now else None


def _write_clock_place(state, name) -> tuple[bool, str, str]:
    """写 clock.now.place → ``(updated, previous, reason)``；坏档/失败不抛。"""
    now = _clock_now(state)
    if now is None:
        return False, "", "no_clock"
    previous = _text(now.get(PLACE_KEY))
    target = _clip_cap(name)
    if not target or target == previous:
        return False, previous, "same_place" if target else "empty_place"
    now[PLACE_KEY] = target
    try:
        state.set_data(CLOCK_TYPE, CLOCK_NOW_KEY, now, source=MODULE_NAME)
    except Exception as e:      # noqa: BLE001 - 写失败只报告，不阻断本轮
        return False, previous, f"write_failed:{type(e).__name__}"
    return True, previous, "updated"


def _same_round_write(state, graph, round_no: int) -> dict:
    """同一 round 已写过 → 返回上一条写入记录（无 → {}）。

    ``apply_arrival_write`` 入口只读判定，状态标记（``graph.last_write``）
    + Transfer 账本双判（标记丢失时仍不双写，与 verifier 同口径）。
    """
    r = _round_of(round_no)
    if r <= 0:
        return {}
    last = graph.get("last_write") if isinstance(graph, dict) else None
    if isinstance(last, dict) and _round_of(last.get("round")) == r:
        return last
    try:
        rows = state.get_data(STATE_TYPE, TRANSFERS_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        rows = []
    for row in rows:
        if isinstance(row, dict) and _round_of(row.get("round")) == r:
            return row
    return {}


def _append_transfer(state, row: dict) -> bool:
    """追加一条 Transfer；返回是否落库（失败不抛，失败位由调用方落报告）。"""
    try:
        cur = state.get_data(STATE_TYPE, TRANSFERS_KEY, None)
    except Exception:      # noqa: BLE001
        cur = None
    rows = list(cur) if isinstance(cur, list) else []
    rows.append(dict(row))
    rows = rows[-MAX_TRANSFERS:]
    try:
        state.set_data(STATE_TYPE, TRANSFERS_KEY, rows, source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 事件落不下不影响地点行
        return False
    return True


def save_graph(state, graph) -> bool:
    """落 ``scene_graph.graph``（图状态单写面）；返回是否落库，坏档不抛。"""
    try:
        state.set_data(STATE_TYPE, GRAPH_KEY, graph, source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 图状态落不下也不抛
        return False
    return True


def _save_state(state, graph, report, trace=None) -> None:
    """落图 + 本轮报告；失败位写进 report（graph_saved / last_saved）。"""
    graph_saved = save_graph(state, graph)
    report["graph_saved"] = bool(graph_saved)
    if not graph_saved and callable(trace):
        trace(TRACE_WARN,
              f"round={_round_of(report.get('round'))} graph_persist_failed"
              f"（地点图状态未落库）")
    try:
        state.set_data(STATE_TYPE, LAST_KEY, dict(report), source=MODULE_NAME)
        report["last_saved"] = True
    except Exception:      # noqa: BLE001
        report["last_saved"] = False
        if callable(trace):
            trace(TRACE_WARN,
                  f"round={_round_of(report.get('round'))} "
                  f"last_report_persist_failed")


# ============================================================
# 地点纠错：clock.place vs KP 地点名
# ============================================================
def _load_loc(state) -> dict:
    try:
        raw = state.get_data(STATE_TYPE, LOC_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        raw = None
    loc = dict(raw) if isinstance(raw, dict) else {}
    loc.setdefault("suspect", False)
    loc.setdefault("conflict_streak", 0)
    loc.setdefault("clear_streak", 0)
    return loc


def _save_loc(state, loc: dict, trace=None) -> bool:
    """落地点纠错状态；返回是否落库（失败不抛，失败位由调用方落报告）。"""
    try:
        state.set_data(STATE_TYPE, LOC_KEY, dict(loc), source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 纠错状态落不下不阻断本轮
        if callable(trace):
            trace(TRACE_WARN,
                  f"round={_round_of(loc.get('last_conflict_round'))} "
                  f"loc_state_persist_failed（地点纠错状态未落库）")
        return False
    return True


def mark_location_suspect(state, round_no: int, clock_place, kp_place,
                          sentence: str = "", reason: str = "",
                          trace=None) -> dict:
    """冲突只标、不改 clock：verifier 写入臂拒写而规则候选指向别处时调用。

    verifier 是唯一写入面，但**不自动纠错、不自动回退**——冲突只落
    ``scene_graph.loc.suspect``（事实块「地点：」行据此改注 ``地点待确认``），
    ``clock.now.place`` 一字不动。``loc`` 键的 owner 仍是本模块，verifier 只
    通过本函数请求标记（不直接写 scene_graph 状态）。
    返回 ``{suspect, streak, clock_place, kp_place, reason}``；永不抛。
    """
    rep = {"suspect": False, "streak": 0,
           "clock_place": _text(clock_place), "kp_place": _text(kp_place),
           "reason": _text(reason)}
    try:
        loc = _load_loc(state)
        streak = int(loc.get("conflict_streak") or 0) + 1
        loc["conflict_streak"] = streak
        loc["clear_streak"] = 0
        loc["clock_place"] = _text(clock_place)
        loc["kp_place"] = _text(kp_place)
        loc["kp_sentence"] = _clip(sentence, 80)
        loc["last_conflict_round"] = _round_of(round_no)
        loc["conflict_reason"] = _text(reason)
        if not loc.get("suspect"):
            loc["suspect"] = True
            loc["suspect_since"] = _round_of(round_no)
            loc["suspect_count"] = int(loc.get("suspect_count") or 0) + 1
            rep["suspect"] = True
            if callable(trace):
                trace(TRACE_LOCATION_SUSPECT,
                      f"round={_round_of(round_no)} 冲突只标不改：clock"
                      f"「{loc['clock_place']}」 vs 候选「{loc['kp_place']}」"
                      f"→ {LOC_PENDING_TEXT}")
        rep["loc_saved"] = _save_loc(state, loc, trace)
        rep["streak"] = streak
    except Exception as e:      # noqa: BLE001 - 标记失败不阻断本轮
        rep["reason"] = f"mark_failed:{type(e).__name__}"
    return rep


def _loc_place_forms(state) -> list[tuple[str, str, str]]:
    """place → 可匹配字面 ``(surface, id, name)``，长的优先。

    只做字面：全名（≥2 字）+ 少量可辨识单字核心（海边灯塔→塔）。
    不猜近义、不扩词表、不调 LLM。

    ``placement.importance == "ambient"`` 的 place 是附着细节（如壁根/墙缝），
    不是可驻留场景，不进入地点主张候选；major/minor/未标缺省 resident 保留。
    依据：分工原则（坐标标注有唯一来源，程序只按标注筛候选，不替 AI 猜剧情）、
    剃刀（只跳过 ambient，不建词表/开关）、有序度（坏档/缺省按 minor，
    不误删 resident）、开关法（不改任何已有开关默认）。
    """
    forms: list[tuple[str, str, str]] = []
    for row in _place_entities(state):
        name, pid = row["name"], row["id"]
        try:
            placement = _entity_model.get_placement(state, pid) or {}
        except Exception:      # noqa: BLE001 - 只读防呆：读不到按非 ambient
            placement = {}
        if _text(placement.get("importance")) == "ambient":
            continue
        if len(name) >= 2:
            forms.append((name, pid, name))
        if len(name) > 2 and name[-1] in _LOC_CORE_CHARS:
            forms.append((name[-1], pid, name))
    forms.sort(key=lambda x: len(x[0]), reverse=True)
    return forms


def _sentence_has_player(sentence: str, pc_name: str = "") -> bool:
    return (any(t in sentence for t in _LOC_PC_MARKS)
            or bool(pc_name and pc_name in sentence))


def _loc_boundary_ok(sentence: str, start: int) -> bool:
    """surface 起点 ``start`` 的前边界是否合法（句首/标点/空白/介词功能词）。

    只检查**紧邻前一字符**：更长词内部子串（如「黑缝里」里的「缝里」，
    前一字符是「黑」）返回 False。空格按空白放行；Unicode P* 标点放行。
    """
    if start <= 0:
        return True
    ch = sentence[start - 1]
    if ch.isspace() or ch in _LOC_BOUNDARY_PREV_CHARS:
        return True
    return unicodedata.category(ch).startswith("P")


def _loc_surface_hit(sentence: str, surface: str) -> bool:
    """句内是否存在**至少一处**前边界合法的 surface 字面（全扫描，不只看首处）。"""
    if not surface:
        return False
    pos = sentence.find(surface)
    while pos != -1:
        if _loc_boundary_ok(sentence, pos):
            return True
        pos = sentence.find(surface, pos + 1)
    return False


def _kp_location_mentions(state, kp_text, pc_name: str = "") -> list[dict]:
    """KP 叙事里的地点提及（只认字面 place 名/核心字，且同句有 PC）。

    字面命中还须通过前边界：句首/标点/空白/地点介词或功能词后的 occurrence
    才算地点提及；更长词内部子串（黑缝里/门缝里中的「缝里」）不算。
    """
    text = _text(kp_text)
    forms = _loc_place_forms(state)
    out: list[dict] = []
    if not text or not forms:
        return out
    for sent in _sentences(text):
        if not _sentence_has_player(sent, pc_name):
            continue
        seen: set[str] = set()
        for surface, pid, name in forms:
            if pid in seen or not _loc_surface_hit(sent, surface):
                continue
            seen.add(pid)
            out.append({"surface": surface, "place_id": pid, "name": name,
                        "sentence": _clip(sent, 80)})
    return out


def _loc_same_family(state, graph, a_id: str, b_id: str) -> bool:
    if not a_id or not b_id:
        return False
    if a_id == b_id:
        return True
    ap, asc = _parents(state, graph, a_id)
    bp, bsc = _parents(state, graph, b_id)
    a_set = {x for x in (ap, asc, a_id) if x}
    b_set = {x for x in (bp, bsc, b_id) if x}
    return bool(a_set & b_set)


def _kp_place_shape_ok(state, name, surface="") -> bool:
    """kp_place 取词后的**形状判定**（``LOC_KP_PLACE_NAME_ONLY``，缺省关）。

    返回 False = 明显不是地名 → 调用方按「无 kp_place」处理（交给静默清旗
    逻辑），不置位、不累加冲突 streak。
    判据（「至少覆盖」三条 + 一条修正）：
      1. 单字泛称 → 拒；
      2. 泛称尾（子）→ 拒（实测「巷子」）；
      3. 含景物件词（墙/窗/门/梯/地/顶/口/边/角）**且**不含地点结构词 → 拒
         （实测「内圈的墙」）；修正：实体扫描会把景物短语一并登记成 place，
         「且非已登记 place 名」在此路径上空转，故改为「且不含地点结构词」——
         对 内圈的墙/巷子 等效，且可单测证。
      4. 已登记 place 名 / 别名优先：命中即用**登记名**作被判定字符串，不靠
         形状猜；但**不因此放行**——登记的景物短语仍走 2/3 两条（否则本开关
         等于空转，实测两条 case 都是已登记 place）。
    只读：只查实体表，不写状态、不建节点、不动 clock。
    """
    cand = _text(name) or _text(surface)
    if not cand:
        return False
    hit = ""
    try:
        hit = _text((_exact_place(state, cand) or {}).get("name"))
    except Exception:      # noqa: BLE001 - 只读防呆
        hit = ""
    if hit:
        cand = hit
    if len(cand) < 2:
        return False
    if any(cand.endswith(t) for t in _KP_GENERIC_TAILS):
        return False
    if any(ch in cand for ch in _KP_SCENERY_CHARS) and not any(
            h in cand for h in _KP_PLACE_HEADS):
        return False
    return True


def _loc_place_id(state, name) -> str:
    """名字 → place id：精确名/别名 → 后缀 → 登记名扫描（只读，失败 ""）。"""
    s = _text(name)
    if not s:
        return ""
    pid = _text((_exact_granular(state, s) or {}).get("id"))
    if pid:
        return pid
    try:
        pid = _text((_suffix_place(state, s) or {}).get("id"))
    except Exception:      # noqa: BLE001 - 只读防呆
        pid = ""
    if pid:
        return pid
    for row in _place_entities(state):
        if _text(row.get("name")) == s:
            return _text(row.get("id"))
    return ""


def _loc_ancestry(state, graph, pid) -> set:
    """place 的祖先闭包：{自身} ∪ 每层 (parent_id, scene_id)，向上 ≤4 层。"""
    out: set = set()
    cur = _text(pid)
    for _ in range(_LOC_TREE_MAX_DEPTH):
        if not cur:
            break
        out.add(cur)
        parent, scene = _parents(state, graph, cur)
        if parent:
            out.add(parent)
        if scene:
            out.add(scene)
        cur = _text(parent)
    return out


def _loc_same_tree(state, graph, clock_name, mention) -> bool:
    """clock 与 KP 提及是否在同一 place 树路径上（``LOC_SUSPECT_HIERARCHY_AWARE``）。

    复用现有 place 图（``graph.places``）与实体坐标（``_parents`` 实体优先），
    不新建结构：两侧各取祖先闭包，有交集即同族（父/子/同父/同场景/别名同族）。
    返回 True 时调用方记「一致」，**不累加冲突 streak**。只读。
    """
    cn = _text(clock_name)
    if not cn:
        return True
    cid = _loc_place_id(state, cn)
    tid = _text(mention.get("place_id")) or _loc_place_id(
        state, _text(mention.get("name")))
    if not cid or not tid:
        return False
    if cid == tid:
        return True
    return bool(_loc_ancestry(state, graph, cid)
                & _loc_ancestry(state, graph, tid))


def _loc_clear_by_silence(loc: dict, round_no: int, rep: dict, trace) -> None:
    """静默轮记一次「无冲突证据」，连续 ``LOC_CLEAR_STREAK`` 轮即清 suspect。

    ``LOC_SUSPECT_CLEAR_ON_SILENT``（缺省关）。只改**清除条件**：置位条件
    （2 轮真冲突）不动，clock.now.place 不动，不建节点。旗未挂时只记计数、
    不改状态（关态等价性由此保证）。
    """
    rep["silent_evidence"] = int(rep.get("silent_evidence") or 0) + 1
    if not loc.get("suspect"):
        return
    clear = int(loc.get("clear_streak") or 0) + 1
    loc["clear_streak"] = clear
    if clear >= LOC_CLEAR_STREAK:
        loc["suspect"] = False
        loc["clear_streak"] = 0
        loc["suspect_cleared_round"] = round_no
        loc["suspect_cleared_by"] = "silent"
        rep["suspect"] = False
        rep["cleared"] = True
        rep["cleared_by"] = "silent"
        if callable(trace):
            trace(TRACE_LOCATION_CLEARED,
                  f"round={round_no} 连续{clear}轮无地点冲突证据（本轮无 kp_place）"
                  f"→ 解除地点待确认（E1 LOC_SUSPECT_CLEAR_ON_SILENT）")


def _loc_compatible(state, graph, clock_name, mention: dict) -> bool:
    """clock.place 与 KP 提及是否同一地点（字面包含 / 同 place / 同场景族）。"""
    cn = _text(clock_name)
    if not cn:
        return True
    for surface in (mention.get("surface"), mention.get("name")):
        s = _text(surface)
        if s and (s in cn or cn in s):
            return True
    cid = _text((_exact_granular(state, cn) or {}).get("id"))
    return _loc_same_family(state, graph, cid, _text(mention.get("place_id")))


def _check_location_consistency(state, graph, round_no: int, kp_text,
                                pc_name: str, trace) -> dict:
    """每轮比较 clock.place 与 KP 地点名；连续 ≥2 轮冲突 → location_suspect。

    **不自动改** clock.place：只标状态，停注由事实块读取；用户
    ``// 地点不对，我们在X`` 走 ``_apply_user_correction`` 纠正。
    KP 与 clock 连续 ``LOC_CLEAR_STREAK`` 轮一致时解除待确认（不动地点）。
    """
    clock_place = _text((_clock_now(state) or {}).get(PLACE_KEY))
    loc = _load_loc(state)
    rep = {
        "clock_place": clock_place, "kp_place": "", "kp_sentence": "",
        "conflict": False, "streak": int(loc.get("conflict_streak") or 0),
        "suspect": bool(loc.get("suspect")), "cleared": False,
        "corrections": int(loc.get("correction_count") or 0),
    }
    if not clock_place or not _text(kp_text):
        loc["conflict_streak"] = 0
        # 静默清旗（LOC_SUSPECT_CLEAR_ON_SILENT，缺省关）：本轮无地点可比
        # （无 clock 或无 KP 文本）→ 记一次「无冲突证据」，不推进冲突链。
        if _loc_switch(ENV_LOC_SUSPECT_CLEAR_ON_SILENT):
            rep["silent_reason"] = "no_clock_or_kp"
            _loc_clear_by_silence(loc, round_no, rep, trace)
        rep["loc_saved"] = _save_loc(state, loc, trace)
        return rep
    mentions = _kp_location_mentions(state, kp_text, pc_name)
    # kp_place 形状（LOC_KP_PLACE_NAME_ONLY，缺省关）：取词后加形状判定；
    # 被拒的按「无 kp_place」处理（置位条件不动，交给下面的静默清旗逻辑）。
    if _loc_switch(ENV_LOC_KP_PLACE_NAME_ONLY) and mentions:
        _kept = [m for m in mentions if _kp_place_shape_ok(
            state, _text(m.get("name")), _text(m.get("surface")))]
        _dropped = [m for m in mentions if m not in _kept]
        if _dropped:
            rep["kp_place_rejected"] = [_text(m.get("name")) for m in _dropped]
            for _m in _dropped:
                if callable(trace):
                    trace(TRACE_KP_PLACE_REJECTED,
                          f"round={round_no} kp_place 形状判定拒绝"
                          f"「{_text(_m.get('name'))}」"
                          f"（原文「{_text(_m.get('sentence'))}」）→ 按无 kp_place")
        mentions = _kept
    if not mentions:
        # 本轮 KP 没给地点名：不算冲突，也不能算一致（连续冲突链断开）。
        loc["conflict_streak"] = 0
        # 静默清旗（缺省关）：无 kp_place 视为**无冲突证据**而非「没比较」——
        # 连续 LOC_CLEAR_STREAK 轮无冲突证据即清 suspect（只改清除条件）。
        if _loc_switch(ENV_LOC_SUSPECT_CLEAR_ON_SILENT):
            rep["silent_reason"] = "no_kp_place"
            _loc_clear_by_silence(loc, round_no, rep, trace)
        rep["loc_saved"] = _save_loc(state, loc, trace)
        rep["streak"] = 0
        return rep
    compatible = [m for m in mentions
                  if _loc_compatible(state, graph, clock_place, m)]
    # 层级感知（LOC_SUSPECT_HIERARCHY_AWARE，缺省关）：字面/同族没判成一致时，
    # 再看两者是否在同一 place 树路径上（父/子/同父/同场景）；是则记一致。
    if _loc_switch(ENV_LOC_SUSPECT_HIERARCHY_AWARE) and not compatible:
        _hier = [m for m in mentions
                 if _loc_same_tree(state, graph, clock_place, m)]
        if _hier:
            compatible = _hier
            rep["hierarchy_matched"] = [_text(m.get("name")) for m in _hier]
            if callable(trace):
                trace(TRACE_HIERARCHY_MATCH,
                      f"round={round_no} clock「{clock_place}」与 KP"
                      f"「{_text(_hier[0].get('name'))}」同 place 树路径"
                      f"→ 记一致（E3 LOC_SUSPECT_HIERARCHY_AWARE）")
    if compatible:
        loc["conflict_streak"] = 0
        rep["streak"] = 0
        rep["kp_place"] = _text(compatible[0].get("name"))
        if loc.get("suspect"):
            clear = int(loc.get("clear_streak") or 0) + 1
            loc["clear_streak"] = clear
            if clear >= LOC_CLEAR_STREAK:
                loc["suspect"] = False
                loc["clear_streak"] = 0
                loc["suspect_cleared_round"] = round_no
                rep["suspect"] = False
                rep["cleared"] = True
                trace(TRACE_LOCATION_CLEARED,
                      f"round={round_no} KP 与 clock「{clock_place}」连续"
                      f"{clear} 轮一致，解除地点待确认")
        rep["loc_saved"] = _save_loc(state, loc, trace)
        return rep
    streak = int(loc.get("conflict_streak") or 0) + 1
    kp = max(mentions, key=lambda m: len(_text(m.get("name"))))
    loc["conflict_streak"] = streak
    loc["clear_streak"] = 0
    loc["clock_place"] = clock_place
    loc["kp_place"] = _text(kp.get("name"))
    loc["kp_sentence"] = _text(kp.get("sentence"))
    loc["last_conflict_round"] = round_no
    rep.update({"conflict": True, "streak": streak,
                "kp_place": loc["kp_place"], "kp_sentence": loc["kp_sentence"]})
    if streak >= LOC_SUSPECT_STREAK and not loc.get("suspect"):
        loc["suspect"] = True
        loc["suspect_since"] = round_no
        loc["suspect_count"] = int(loc.get("suspect_count") or 0) + 1
        rep["suspect"] = True
        trace(TRACE_LOCATION_SUSPECT,
              f"round={round_no} 连续 {streak} 轮地点冲突：clock「{clock_place}」"
              f" vs KP「{loc['kp_place']}」→ {LOC_PENDING_TEXT}（不自动改）")
    rep["loc_saved"] = _save_loc(state, loc, trace)
    return rep


_CORRECTION_CUE_RE = re.compile(
    r"(?:地点|位置|地方).{0,6}(?:不对|错了|有误|写错|弄错|不是)|"
    r"(?:纠正|更正|改一下|改成).{0,6}(?:地点|位置|地方)")
# 纠正句里的地点短语：取**最后一个**「在/到/是/往」后的短语（“不是A，是B”→B）。
_CORRECTION_PLACE_RE = re.compile(
    r"(?:回到|到了|在|到|是|往|去)\s*([^\s，,。；;！？!?、]{1,20})")


def parse_location_correction(player_input) -> dict:
    """``// 地点不对，我们在X`` → ``{place, quote}``；不是纠正 → ``{}``。

    只认 // 场外输入 + 显式纠正提示词（地点/位置/地方 + 不对/错了…），
    不把普通 OOC 聊天当纠正；不猜地点语义（字面取最后一个地点短语）。
    """
    s = _text(player_input)
    if not s.startswith("//"):
        return {}
    body = s[2:].strip()
    if not body or not _CORRECTION_CUE_RE.search(body):
        return {}
    name = ""
    for m in _CORRECTION_PLACE_RE.finditer(body):
        cand = _text(m.group(1)).strip("的 ")
        cand = re.sub(r"(?:那边|这里|这儿|那里|吧|啊|了)$", "", cand)
        if cand:
            name = cand
    if not name:
        return {}
    return {"place": name, "quote": _clip(s, 120)}


def _apply_user_correction(state, graph, round_no: int, player_input) -> dict:
    """用户 // 纠正 → 写 clock.now.place + 记 user_correction；清 suspect。"""
    corr = parse_location_correction(player_input)
    if not corr:
        return {}
    name = _clip_cap(corr["place"])
    if not name:
        return {}
    hit = _exact_granular(state, name) or _suffix_place(state, name)
    previous = _text((_clock_now(state) or {}).get(PLACE_KEY))
    updated, _prev, reason = _write_clock_place(state, name)
    pid = _text(hit.get("id"))
    graph["placement"] = pid
    graph["placement_name"] = _text(hit.get("name")) or name
    loc = _load_loc(state)
    corrections = list(loc.get("corrections") or [])
    corrections.append({
        "round": round_no, "from": previous, "to": name,
        "input": corr["quote"], "source": "user_correction",
        "place_id": pid, "clock_updated": bool(updated),
    })
    loc["corrections"] = corrections[-MAX_CORRECTIONS:]
    loc["correction_count"] = int(loc.get("correction_count") or 0) + 1
    loc["suspect"] = False
    loc["conflict_streak"] = 0
    loc["clear_streak"] = 0
    loc["last_correction_round"] = round_no
    loc_saved = _save_loc(state, loc)
    return {"applied": True, "from": previous, "to": name, "place_id": pid,
            "clock_updated": bool(updated), "reason": reason,
            "quote": corr["quote"], "loc_saved": bool(loc_saved)}


# ============================================================
# 地点写入原语（单源：B 规则臂与 verifier 写入臂共用）
# ============================================================
def apply_arrival_write(state, graph, *, round_no: int, from_id: str,
                        from_name: str, target: str, kp_text: str,
                        target_id: str = "",
                        marker_text: str = "", via_noun: str = "",
                        player_input: str = "", arrival_kind: str = "",
                        arrival_detail: str = "", object_pc: bool = False,
                        microplace: bool = False, microplace_word: str = "",
                        microplace_target: str = "",
                        threshold: bool = False,
                        from_scene: str = "", to_scene: str = "",
                        passage: dict | None = None,
                        crossed_scene_boundary=None,
                        alias_resolved: dict | None = None,
                        verifier_evidence: str = "", rule_target: str = "",
                        source: str = SOURCE, trace=None) -> dict:
    """执行一次地点写入：Place → 单边 Portal → Transfer → clock → placement。

    ``evaluate_round``（B 规则臂）与 ``coc.location_verifier``（WRITE=1 时的
    唯一写入面）共用**同一份**写入实现，不复制第二套建 Place / 建边 / 写 clock
    的代码。调用方只决定「写不写」与「写到哪」；本函数只执行，并返回可复算的
    结果 dict。
    · 未登记目的地 → ``ensure_place`` 建 ``type=place``（**每调用 ≤1 个**，带 KP
      quote；source 记调用方）；
    · ``target_id`` 给出且实体是 place → **直接用该 id**，不再按名解析/建点
      （调用方已解析到的节点原样复用，避免同一轮二次建点）；
    · Portal：只在有通行构件证据（``via_noun`` 或 ``marker_text`` 命中
      ``PORTAL_NOUNS``）∧ from/to 同场景或父子时建，key ``from_id->to_id``
      **只存单向**；把字句/被动（``object_pc``）与微地点不建边；
    · Transfer：from/to/via/evidence（另记 source / verifier_evidence /
      rule_target / from_scene / to_scene / passage / crossed_scene_boundary，
      供写入面复核）；
    · clock：``clock.now.place`` 写入成功后才推进 ``graph.placement``；
    · 永不抛：坏档 / 建不出 / 写失败 → ``written=False`` + reason。
    """
    out = {
        "written": False, "reason": "", "to": "", "to_id": "",
        "from": _text(from_name), "from_id": _text(from_id),
        "via": "", "portal_created": "", "fallback": False,
        "created_place": False, "clock_before": "", "clock_after": "",
        "arrival": _text(arrival_kind), "evidence": _text(arrival_detail),
        "edge_evidence": "", "source": _text(source), "edge_suppressed": "",
        # 失败位（written=True 时有意义）。
        "idempotent": False, "transfer_saved": False,
    }
    name = _text(target)
    place: dict = {}
    # 调用方已解析到具体节点 → 只认该 id（不再按名建点）。
    pid_hint = _text(target_id)
    if pid_hint:
        try:
            ent = state.get_entity(pid_hint)
        except Exception:      # noqa: BLE001 - 只读防呆
            ent = None
        if not isinstance(ent, dict) or _text(ent.get("type")) != PLACE_TYPE:
            out["reason"] = "unknown_place_id"
            return out
        name = _entity_name(ent) or name
        place = {"id": pid_hint, "name": name,
                 "parent_id": _placement_parent(state, pid_hint)[0]}
    if not name:
        out["reason"] = "empty_target"
        return out
    if _clock_now(state) is None:
        out["reason"] = "no_clock"
        return out
    # 「同轮幂等、二次调用只报告不写」：
    # 同一 round 已有写入（graph.last_write 或 Transfer 账本任一条）→ 只报告，
    # 不建点、不建边、不写 clock、不追加 Transfer。scene_graph/place_tree/
    # verifier 三个调用面共用本原语，因此幂等在**写面单源**上兜住。
    _prev_write = _same_round_write(state, graph, round_no)
    if _prev_write:
        out.update({
            "reason": "round_idempotent", "idempotent": True,
            "to": _text(_prev_write.get("to")),
            "to_id": _text(_prev_write.get("to_id")),
            "via": _text(_prev_write.get("via")),
            "clock_before": _text(_prev_write.get("clock_before")),
            "clock_after": _text(_prev_write.get("clock_after")),
            "transfer_saved": True,
        })
        if callable(trace):
            trace(TRACE_WARN,
                  f"round={_round_of(round_no)} 同轮已写"
                  f"「{out['to'] or name}」→ 二次调用只报告不写（round_idempotent）")
        return out
    # 建 place 前先判「已登记」：只用于报告 created_place（≤1/轮 的复算口径）。
    existed = bool(pid_hint) or bool(
        _exact_granular(state, name) or _exact_place(state, name)
        or _suffix_place(state, name))
    if not place:
        place = ensure_place(
            state, graph, name, round_no, kp_text,
            request_text=player_input,
            current_id=_text(from_id), source=source,
            place_type=("threshold" if threshold else
                        "micro" if microplace else ""))
    to_id = _text(place.get("id"))
    to_name = _text(place.get("name")) or name
    out["to"], out["to_id"] = to_name, to_id
    if not to_id:
        out["reason"] = "place_rejected"
        return out
    out["created_place"] = bool(not existed)

    marker = _text(via_noun)
    if not marker and _text(marker_text):
        marker = passage_marker(marker_text, to_name)
    via = "ad_hoc"
    portal_created = ""
    # 把字句/被动轮只记 Transfer，不建边（PC 是被搬的，路线不可信）。
    # 微地点只归父地点，**不建边**（微地点不是节点）。
    # threshold（只到门口、门没开）同样**不建边**——没进门
    # 就不该留下"穿过去"的通行构件。
    edge_ok = bool(marker and _text(from_id) and to_id and not object_pc
                   and not microplace and not threshold
                   and _related(state, graph, _text(from_id), to_id))
    if edge_ok:
        # 目的地必须在本轮**到达证据**里逐字
        # 可见；只在别处被提及/根本没提 → 不建边（只写 clock/Transfer），
        # 记 ``edge_suppressed``（假边就是目的地不符）。
        supported = destination_in_evidence(
            kp_text or marker_text, to_name, arrival_detail,
            verifier_evidence)
        if not supported:
            edge_ok = False
            out["edge_suppressed"] = "dest_not_in_evidence"
            if callable(trace):
                trace(TRACE_EDGE_SUPPRESSED,
                      f"round={_round_of(round_no)} 目的地「{to_name}」不在到达"
                      f"证据（{_clip(arrival_detail or verifier_evidence, 40)}）"
                      f"→ 不建边，只写 clock")
    if edge_ok:
        portals = graph.setdefault("portals", {})
        key = f"{_text(from_id)}->{to_id}"
        portal = portals.get(key)
        if not isinstance(portal, dict):
            pid = f"portal_{len(portals) + 1}"
            portal = {"id": pid, "from": _text(from_name),
                      "from_id": _text(from_id), "to": to_name,
                      "to_id": to_id, "state": PORTAL_STATE_OPEN,
                      "direction": PORTAL_DIRECTION, "via_noun": marker,
                      "evidence": _clip(kp_text, 160),
                      "round": _round_of(round_no)}
            portals[key] = portal
            portal_created = pid
        via = _text(portal.get("id"))
        out["edge_evidence"] = _text(portal.get("evidence"))
        if portal_created and callable(trace):
            trace(TRACE_PORTAL_CREATED,
                  f"round={_round_of(round_no)} 单边 Portal {portal_created}："
                  f"「{_text(from_name)}」→「{to_name}」（via={marker}）")

    pc = _pc_entity(state)
    transfer = {
        "round": _round_of(round_no),
        "actor": _entity_name(pc) or _text(pc.get("id")),
        "pc_id": _text(pc.get("id")),
        "possessions": _possessions(state, pc),
        "from": _text(from_name), "from_id": _text(from_id),
        "to": to_name, "to_id": to_id,
        "via": via, "fallback": via == "ad_hoc",
        "edge_created": bool(portal_created),
        "arrival": _text(arrival_kind), "evidence": _text(arrival_detail),
        "alias_resolved": dict(alias_resolved or {}),
        "object_pc": bool(object_pc), "microplace": bool(microplace),
        "threshold": bool(threshold),
        "microplace_word": _text(microplace_word),
        "microplace_target": _text(microplace_target),
        "request": _clip(player_input, 120),
        "source": _text(source),
    }
    if _text(verifier_evidence):
        transfer["verifier_evidence"] = _text(verifier_evidence)
    if _text(rule_target):
        transfer["rule_target"] = _text(rule_target)
    # 场景边界/通道归属落库，只在调用方给了
    # 帧字段时才记（旧调用不写这些键，逐项不变）。
    if _text(from_scene):
        transfer["from_scene"] = _text(from_scene)
    if _text(to_scene):
        transfer["to_scene"] = _text(to_scene)
    if isinstance(passage, dict):
        transfer["passage"] = {
            "type": _text(passage.get("type")) or "none",
            "owner_scene": _text(passage.get("owner_scene")),
        }
    if isinstance(crossed_scene_boundary, bool):
        transfer["crossed_scene_boundary"] = crossed_scene_boundary
    if out["edge_suppressed"]:
        # 边被抑制也留可复算标记（Transfer 仍记，clock 仍写）。
        transfer["edge_suppressed"] = out["edge_suppressed"]
    updated, previous, reason = _write_clock_place(state, to_name)
    out["clock_before"] = previous
    if not updated:
        out["reason"] = reason
        return out
    out.update({"written": True, "reason": "updated",
                "clock_after": _clip_cap(to_name), "via": via,
                "portal_created": portal_created,
                "fallback": via == "ad_hoc"})
    graph["placement"] = to_id
    graph["placement_name"] = to_name
    # 同轮幂等标记（只读判定在入口；写成功后才落，失败不误封写）。
    graph["last_write"] = {
        "round": _round_of(round_no), "from": _text(from_name),
        "from_id": _text(from_id), "to": to_name, "to_id": to_id,
        "via": via, "clock_before": previous,
        "clock_after": _clip_cap(to_name), "source": _text(source),
    }
    _record_place_row(state, graph, to_id, round_no,
                      _infer_parent(state, graph, to_name, _text(from_id),
                                    kp_text))
    transfer_saved = _append_transfer(state, transfer)
    out["transfer_saved"] = bool(transfer_saved)
    if not transfer_saved:
        # 账本没落成就不宣称 Transfer 成功。
        if callable(trace):
            trace(TRACE_WARN,
                  f"round={_round_of(round_no)} transfer_persist_failed"
                  f"（clock/placement 已写「{to_name}」，Transfer 账本缺行）")
    elif callable(trace):
        trace(TRACE_TRANSFER,
              f"round={_round_of(round_no)} Transfer"
              f"「{_text(from_name)}」→「{to_name}」"
              f"（{'fallback/无证据边' if out['fallback'] else 'via=' + via}；"
              f"到达证据={_text(arrival_kind)}:{_text(arrival_detail)}）")
    return out


# ============================================================
# 一轮：请求 → 否决 → 到达证据 → 单边边/fallback → 写 clock.place
# ============================================================
def evaluate_round(state, round_no: int = 0, player_input: str = "",
                   kp_text: str = "", bus=None, is_ooc: bool = False) -> dict:
    """判定一轮；返回客观报告。永不抛（有序度）。

    关键不变量：**只有**「请求 ∧ 无 KP 否决 ∧ 有 KP 到达证据」才推进
    placement / 写 clock.now.place；图上已有边、本轮无请求/被否决 → 不动。
    每轮另做 clock.place vs KP 地点名的一致性检查（只标
    ``location_suspect``，不自动改）；``// 地点不对，我们在X`` 走用户纠正。
    """
    r = _round_of(round_no)
    report: dict = {
        "round": r, "from": "", "from_id": "", "request": {},
        "decision": "", "reason": "", "to": "", "to_id": "",
        "via": "", "portal_created": "", "fallback": False,
        "arrival": {}, "veto": "", "veto_overridden": "",
        "alias_resolved": {}, "updated": False, "request_source": "",
        "clock_before": "", "clock_after": "", "kp_chars": len(_text(kp_text)),
        "filter": {}, "filtered_chars": 0,
        "object_pc": False, "location": {},
        "microplace": False, "microplace_word": "", "microplace_target": "",
        # 留痕/失败位默认值（失败时置 False）。
        "request_trace": "", "no_event": False, "candidate": {},
        "graph_saved": True, "last_saved": True, "transfer_saved": True,
        # PBC 扩面投影。
        "parent_by_current_created": [],
        "parent_by_current_created_left": [],
    }
    if not enabled():
        report["decision"] = "disabled"
        report["reason"] = "disabled"
        return report
    if state is None or r <= 0:
        report["reason"] = "bad_round"
        return report
    ensure_types(state)
    graph = load_graph(state)
    try:
        prev_last = state.get_data(STATE_TYPE, LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        prev_last = None
    from_id, from_name = current_place(state, graph)
    report["from_id"], report["from"] = from_id, from_name
    pc_name = _entity_name(_pc_entity(state))

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, _clip(detail))
        except Exception:      # noqa: BLE001 - trace 面不影响判定
            pass

    # entity_scan（2.0）当轮
    # 新建、父空的地点节点 → 挂当前节点（PBC 扩面）。2.16 每轮都跑，覆盖
    # 无写轮；关态（PBC=0 / PLACE_TREE=0）place_tree 函数首行返回（零读取）。
    try:
        _pt_pbc = _place_tree_module()
        _pbc_created = (_pt_pbc.reparent_created_places_to_current(
            state, graph, r, current_id=from_id, trace=trace)
            if _pt_pbc is not None else {})
        report["parent_by_current_created"] = list(
            _pbc_created.get("reparented") or [])
        report["parent_by_current_created_left"] = list(
            _pbc_created.get("left") or [])
    except Exception:      # noqa: BLE001 - 扩面失败不影响本轮地点判定
        report["parent_by_current_created"] = []
        report["parent_by_current_created_left"] = []

    def finish(skip_location: bool = False) -> dict:
        if not skip_location and not is_ooc:
            try:
                report["location"] = _check_location_consistency(
                    state, graph, r, kp_text, pc_name, trace)
            except Exception as e:      # noqa: BLE001 - 纠错面不阻断本轮
                report["location"] = {
                    "error": f"{type(e).__name__}: {_clip(e, 120)}"}
        _save_state(state, graph, report, trace)
        return report

    # ---- 地点纠错 ----------------------------------
    # // 用户纠正：即使 OOC 轮也写 clock（这是用户明确的决定，不是程序猜）。
    _corr = parse_location_correction(player_input)
    if _corr:
        applied = _apply_user_correction(state, graph, r, player_input)
        report["request"] = {"correction": applied.get("to", "")}
        report["to"] = _text(applied.get("to"))
        report["to_id"] = _text(applied.get("place_id"))
        report["clock_before"] = _text(applied.get("from"))
        report["clock_after"] = _text(applied.get("to"))
        report["updated"] = bool(applied.get("clock_updated"))
        report["decision"] = "user_correction"
        report["reason"] = _text(applied.get("reason")) or "user_correction"
        report["location"] = {"correction": applied}
        trace(TRACE_USER_CORRECTION,
              f"round={r} 用户纠正：clock「{report['clock_before']}」→"
              f"「{report['clock_after']}」")
        return finish(skip_location=True)
    if is_ooc:
        # 普通 // 场外轮不读地点、不写地点（原行为）。
        report["decision"] = "ooc_skipped"
        report["reason"] = "ooc"
        return finish(skip_location=True)

    # ---- 运动污染过滤 --------------------------
    # 先过滤 KP，再判到达；请求解析保持原样（不生成/不改写请求）。
    npc_names = _npc_names(state)
    kp_arrival_text = kp_text
    kp_veto_text = kp_text
    mf: dict = {}
    try:
        mf = _motion_filter.filter_narrative(
            kp_text, pc_name=pc_name, npc_names=npc_names)
        fc = dict(mf.get("counts") or {})
        report["filter"] = {
            "counts": fc,
            "pc_movement": bool(mf.get("pc_movement")),
            "kept": int(fc.get("kept") or 0),
            "scene_candidates": len(mf.get("implicit_candidates") or []),
            "quote_spans": int(mf.get("quote_spans") or 0),
            "original_chars": int(mf.get("original_chars") or 0),
            "filtered_chars": int(mf.get("filtered_chars") or 0),
            "examples": {
                k: list((mf.get("examples") or {}).get(k) or [])[:3]
                for k in _motion_filter.TRACE_CATEGORIES
            },
        }
        report["filtered_chars"] = int(mf.get("filtered_chars") or 0)
        _obj = mf.get("object_pc") if isinstance(mf, dict) else {}
        report["filter"]["object_pc"] = bool((_obj or {}).get("hit"))
        report["object_pc"] = bool((_obj or {}).get("hit"))
        report["filter"]["object_pc_landing"] = _text((_obj or {}).get("landing"))
        kp_arrival_text = _text(mf.get("arrival_text"))
        kp_veto_text = _text(mf.get("quote_stripped")) or kp_text
        for cat in _motion_filter.TRACE_CATEGORIES:
            n = int(fc.get(cat) or 0)
            if n:
                ex = (mf.get("examples") or {}).get(cat) or []
                trace(cat, f"round={r} count={n} 例={' | '.join(ex[:2])}")
    except Exception as e:      # noqa: BLE001 - 过滤失败回退原文，不阻断本轮
        report["filter"] = {"error": f"{type(e).__name__}: {_clip(e, 120)}"}
        trace(TRACE_WARN, f"round={r} motion_filter 异常，回退原文："
                          f"{type(e).__name__}")
        kp_arrival_text = kp_text
        kp_veto_text = kp_text

    req = parse_request(state, player_input)
    report["request"] = req
    if not req and _is_handoff_input(player_input) and isinstance(prev_last, dict):
        # 骰子交棒轮承接上一轮已解析的请求（同一行动的续写），避免同一到达
        # 因 player_input 变成“请继续”而丢失；parse_request 本身不变。
        _prev_req = prev_last.get("request") or {}
        if isinstance(_prev_req, dict) and _text(_prev_req.get("dest")):
            req = dict(_prev_req)
            report["request"] = req
            report["request_source"] = "handoff_prev"
            trace(TRACE_HANDOFF,
                  f"round={r} 交棒轮承接上一请求「{_text(req.get('dest'))}」")
    if not req:
        # 「请求必留痕」：无请求不再静默 return。
        # · 有 PC 位移证据（motion_filter.pc_movement，既有判定面）→ 只产候选，
        #   不猜目的地、不写（目的地判断仍归 verifier/AI）；
        # · 无位移 → no_event 留痕（本轮为何无动作可复算）。
        # decision 仍是 no_request（既有消费面/测试口径不变），另记 request_trace。
        _filt = mf.get("filtered") if isinstance(mf, dict) else ""
        _pc_moved = bool(mf.get("pc_movement")) if isinstance(mf, dict) else False
        report["request_trace"] = "no_request"
        if _pc_moved:
            report.update({
                "decision": "no_request",
                "reason": "no_request_pc_movement",
                "candidate": {
                    "from": from_name, "from_id": from_id,
                    "target": "",          # 程序不猜地名；由 verifier 判
                    "arrival_kind": "free_move",
                    "arrival_detail": _clip(_filt, 120),
                    "object_pc": bool(report.get("object_pc")),
                    "request": _clip(player_input, 120),
                    "request_trace": "no_request",
                    "would_write": False,
                    "deferred_to": "location_verifier",
                },
                "no_event": False,
            })
            trace(TRACE_REQUEST_CANDIDATE,
                  f"round={r} 无请求但有 PC 位移证据，只产候选（不写）："
                  f"「{_clip(_filt, 80)}」")
        else:
            report.update({"decision": "no_request", "reason": "no_event",
                           "no_event": True})
            trace(TRACE_NO_EVENT,
                  f"round={r} 无请求且无 PC 位移证据（no_event）")
        return finish()
    # 微地点：先按原始尾句/清洗尾句认出微地点；即使
    # resolve_target 把「窗边/柜台前」拒成无目的地，也按微地点归 current/父，
    # 不落 unresolved、不建新 Place。
    _micro_sources = _microplace_sources(req, "")
    _micro_word = ""
    for _src in _micro_sources:
        _micro_word = _microplace_hit(_src, state)
        if _micro_word:
            break
    if not req.get("dest") and not _micro_word:
        report.update({"decision": "unresolved",
                       "reason": "request_no_place"})
        trace(TRACE_UNRESOLVED,
              f"round={r} 请求无地名：{_clip(player_input, 80)}")
        return finish()

    target = _text(req.get("dest")) or _text(req.get("raw_dest"))
    _micro_target = target
    if _micro_word:
        _micro_sources = _microplace_sources(req, target)
        _micro_target = next(
            (s for s in _micro_sources if _microplace_hit(s, state) == _micro_word),
            target)
        report["microplace"] = True
        report["microplace_word"] = _micro_word
        report["microplace_target"] = _micro_target
    # 「走出仓库」：走出去的是父场景 → 目的地记成父场景的门口（到达位）。
    # 请求写「走出仓库」而从 place 是子地点（一楼）时，父链可能坏档；
    # 只要目标是已登记 place 且动词是「走出/出了/离开/退出」，同样记到门口。
    approach = any(target.endswith(sfx) for sfx in APPROACH_SUFFIXES)
    if req.get("kind") == "exit" and from_id and not approach:
        parent_id, _scene = _parents(state, graph, from_id)
        near = target in (from_name, _place_name(state, parent_id))
        leave = _text(req.get("verb")) in ("走出", "出了", "离开", "退出")
        if near or (leave and target != from_name
                    and _exact_place(state, target)):
            target = target + "门口"

    # 记录别名归一（只记事实：raw 称呼 → 已有 place 名）。
    raw_dest = _text(req.get("raw_dest"))
    if raw_dest and raw_dest != target:
        alias = _alias_place(state, raw_dest)
        if not alias:
            for sfx in APPROACH_SUFFIXES:
                if target.endswith(sfx) and target[:-len(sfx)].endswith(raw_dest):
                    alias = target[:-len(sfx)]
                    break
        if not alias and target.endswith(raw_dest):
            alias = target
        if alias and target in (alias, alias + "门口"):
            report["alias_resolved"] = {"raw": raw_dest, "canonical": alias,
                                        "target": target}

    # 同地别名归一：修饰（海边/七号/
    # 观潮）与门后缀（门口/门/门前）去掉后与 current 同核 → no-op；否则复用
    # 已登记 place（不建同义节点）。门粒度不同（仓库 vs 仓库门口）不归一。
    # 用 **target**（可能已被「走出X」补成门口）而非 raw_dest 比对，避免把
    # 「走出仓库」误判成「已在仓库」。
    _alias_hit = same_place_alias(state, target, from_name)
    if _alias_hit:
        if _alias_hit.get("same_as_current"):
            # 只有「别名变体 ≠ current 字面」才是 no-op；target 已等于
            # current 时交给下面的 same_place 分支（保留既有 decision 语义）。
            if target != from_name:
                report["alias_resolved"] = {
                    "raw": raw_dest or target,
                    "canonical": _alias_hit["canonical"],
                    "same_as_current": True,
                }
                report.update({"decision": "same_place_alias",
                               "reason": "same_place_alias", "to": from_name})
                trace(TRACE_ALIAS,
                      f"round={r} 同地别名「{raw_dest or target}」→ current"
                      f"「{from_name}」，不写")
                return finish()
        elif _alias_hit["canonical"] != target:
            target = _alias_hit["canonical"]
            report["to"] = target
            report["alias_resolved"] = {
                "raw": raw_dest or target,
                "canonical": target,
                "same_as_current": False,
            }

    # 隐含到达（纯场景只作 implicit 候选，需上下文）：
    # 请求本身是整个人位移类，且过滤后仍有 PC 动作句时，才把纯场景句并入
    # 到达证据面（目的地名可能只出现在场景句里，如「二楼很矮」「灯塔门口」）。
    # presence（停在/站在）不算位移请求，不会借隐含到达复活。
    _mf_filtered = _text(mf.get("filtered") if isinstance(mf, dict) else "")
    _mf_scene = _text(mf.get("scene_text") if isinstance(mf, dict) else "")
    if (not (mf.get("pc_movement") if isinstance(mf, dict) else False)
            and _is_whole_move_request(req) and _mf_scene
            and (_mf_filtered or _scene_target_at_start(_mf_scene, target))):
        kp_arrival_text = (_mf_filtered + "\n" + _mf_scene).strip()
        report["filter"]["implicit_context"] = (
            "request_whole_move+pc_sentence" if _mf_filtered
            else "request_whole_move+scene_target_start")

    # 到达证据先算：位置词要绑定 PC；翻越要落到/站稳。
    # 只用过滤后的叙述判到达；否决用只剥引号的全文（台词不否决 PC，
    # 场景里的“断了/塌了”仍可见）。
    kind, detail = arrival_evidence(kp_arrival_text, target, npc_names,
                                    pc_name, request=req, state=state,
                                    raw_text=kp_text,
                                    player_input=player_input,
                                    current_name=from_name)
    # 把字句/被动里 PC 被搬到某处，只有 PC 主语分句里有落点（落到/站稳/
    # 到了…）才算到达；否则「被截下来/推进去」不是 PC 自己走到 → 不写。
    _obj_landing = _text(((mf.get("object_pc") or {}) if isinstance(mf, dict)
                          else {}).get("landing"))
    if not kind and _obj_landing:
        kind, detail = "landing", _obj_landing
        report["arrival_source"] = "object_pc_landing"
    veto = kp_veto(kp_veto_text, target)
    if veto and _arrival_overrides_veto(kp_veto_text, (kind, detail), veto):
        # 到达证据优先——「木梯往下断了」不否定已到一楼。
        report["veto_overridden"] = veto
        veto = ""
    if veto:
        report.update({"decision": "kp_veto", "reason": veto, "to": target,
                       "veto": veto})
        trace(TRACE_VETO,
              f"round={r} 「{from_name}」→「{target}」被 KP 否决（{veto}）")
        return finish()

    if not kind:
        # 请求写了目的地，但 KP 没把 PC 带到那里 → 不写。
        report.update({"decision": "no_kp_arrival",
                       "reason": "kp_no_arrival_evidence", "to": target})
        trace(TRACE_NO_ARRIVAL,
              f"round={r} 请求「{target}」无 KP 到达证据，不写地点")
        return finish()
    report["arrival"] = {"kind": kind, "detail": detail}

    # 微地点归 current/父：到达证据按微地点原文找到后，
    # 写入目标改成 current 或最近父地点；**不建微地点 Place、不建边**。
    # 父地点与 current 相同 → 下面的 same_place 分支不写（净零）。
    if _micro_word:
        _mp = _microplace_parent(state, _micro_sources, _micro_word,
                                 from_id, from_name)
        _mp_name = _text(_mp.get("name"))
        if not _mp_name:
            report.update({"decision": "microplace_no_parent",
                           "reason": "microplace_no_parent",
                           "to": _micro_target})
            trace(TRACE_MICROPLACE,
                  f"round={r} 微地点「{_micro_target}」无 current/父，不写")
            return finish()
        target = _mp_name
        report["to"] = target
        report["to_id"] = _text(_mp.get("id"))
        trace(TRACE_MICROPLACE,
              f"round={r} 微地点「{_micro_target}」→「{target}」"
              f"（microplace={_micro_word}；不建 Place/边）")

    if target == from_name:
        report.update({"decision": "same_place", "to": target})
        trace(TRACE_SAME, f"round={r} 已在「{target}」，不重复写")
        return finish()

    if _clock_now(state) is None:
        # 无 clock → 不建 place、不写图（「不写」优先于建实体）。
        report.update({"decision": "write_skipped", "reason": "no_clock",
                       "to": target})
        return finish()

    if verifier_write_mode():
        # 写入臂开 → 本模块只产候选。
        # 不建 Place / 不写 Transfer / 不建 Portal / 不写 clock / 不写 placement；
        # 真正写入由 2.17 location_verifier 在 would_write 时执行（同一份
        # apply_arrival_write 原语，单写实现）。
        marker = passage_marker(kp_arrival_text, target)
        report.update({
            "decision": "verifier_pending",
            "reason": "verifier_write_arm",
            "to": target, "to_id": "",
            "arrival": {"kind": kind, "detail": detail},
            "candidate": {
                "target": target, "from": from_name, "from_id": from_id,
                "arrival_kind": kind, "arrival_detail": detail,
                "via_noun": marker,
                "object_pc": bool(report.get("object_pc")),
                "microplace": bool(report.get("microplace")),
                "microplace_word": _text(report.get("microplace_word")),
                "microplace_target": _text(report.get("microplace_target")),
                "request": _clip(player_input, 120),
            },
            "updated": False,
        })
        trace(TRACE_CANDIDATE,
              f"round={r} 只产候选（不写）「{from_name}」→「{target}」"
              f"（到达证据={kind}:{detail}；via={marker or '无'}）")
        return finish()

    marker = passage_marker(kp_arrival_text, target)
    write = apply_arrival_write(
        state, graph, round_no=r, from_id=from_id, from_name=from_name,
        target=target, kp_text=kp_text, marker_text=kp_arrival_text,
        player_input=player_input, arrival_kind=kind, arrival_detail=detail,
        object_pc=bool(report.get("object_pc")),
        microplace=bool(report.get("microplace")),
        microplace_word=_text(report.get("microplace_word")),
        microplace_target=_text(report.get("microplace_target")),
        alias_resolved=report.get("alias_resolved") or {},
        source=SOURCE, trace=trace)
    report["to"], report["to_id"] = write["to"], write["to_id"]
    report["clock_before"] = write["clock_before"]
    report["clock_after"] = write["clock_after"]
    if not write["written"]:
        report.update({"decision": "write_skipped", "reason": write["reason"]})
        return finish()
    report["updated"] = True
    report["via"] = write["via"]
    report["portal_created"] = write["portal_created"]
    report["fallback"] = write["fallback"]
    # Transfer 落库失败位进本轮报告（两套复核面
    # 差异可查；trace 已由写入原语发 transfer_persist_failed）。
    report["transfer_saved"] = bool(write.get("transfer_saved", True))
    report["decision"] = "transfer"
    report["reason"] = "updated"
    return finish()


# ============================================================
# 模块（只在开关打开时注册；钩子按名取同一实例）
# ============================================================
class SceneGraph(BaseModule):
    name = MODULE_NAME
    description = ("场景图 B：玩家请求 + KP 叙事否决/到达证据 → 单边 Portal 或 "
                   "fallback Transfer → clock.now.place；程序不凭图自动转移、"
                   "请求≠到达、fallback 不建边、每轮 ≤1 Transfer")
    reads = {"entity", "clock", STATE_TYPE}
    writes = {"entity", "clock", STATE_TYPE}
    execution_order = 74          # 轮末无动作；实际执行点是 pre_persist 钩子 2.16
    priority = 2
    default_enabled = True

    def on_register(self, ctx: ModuleContext) -> None:
        try:
            ensure_types(ctx.state)
        except Exception:      # noqa: BLE001 - 注册失败不阻断装配
            pass

    def check_pre_persist(self, ctx) -> bool:
        """pre_persist 2.16：请求 + KP 叙事 → 按需写地点行；返回是否写入。

        OOC 轮默认不碰地点；唯一例外是 ``// 地点不对，我们在X`` 用户纠正。
        """
        if not enabled():
            return False
        player_input = _text(getattr(ctx, "player_input", ""))
        is_ooc = bool(getattr(ctx, "is_ooc", False))
        if is_ooc and not parse_location_correction(player_input):
            return False
        state = getattr(ctx, "state", None)
        if state is None:
            return False
        round_no = _round_of(getattr(ctx, "round_no", 0))
        if round_no <= 0:
            return False
        rep = evaluate_round(
            state, round_no,
            player_input=player_input,
            kp_text=_text(getattr(ctx, "round_text", "")),
            bus=getattr(ctx, "bus", None), is_ooc=is_ooc)
        if rep.get("decision") == "user_correction":
            return bool((rep.get("location") or {})
                        .get("correction", {}).get("applied"))
        return bool(rep.get("updated"))


# ============================================================
# 接线：pre_persist 阶段钩子（order 2.16；开关关 = 首行返回）
# ============================================================
def scene_graph_for(ctx):
    """取 ctx 总线里**已注册且启用**的 SceneGraph 实例；取不到 → None。"""
    bus = getattr(ctx, "bus", None)
    if bus is None:
        return None
    getter = getattr(bus, "get_module", None)
    if not callable(getter):
        return None
    try:
        mod = getter(MODULE_NAME)
    except Exception:      # noqa: BLE001 - 取不到按未注册
        return None
    if not isinstance(mod, SceneGraph):
        return None
    checker = getattr(bus, "is_enabled", None)
    if callable(checker):
        try:
            if not checker(MODULE_NAME):
                return None
        except Exception:      # noqa: BLE001
            return None
    return mod


async def scene_graph_hook(ctx):
    """阶段钩子（pre_persist, order 2.16）：请求 + KP 叙事 → clock.now.place。

    触发门：开关开 ∧（非 OOC 轮 ∨ // 地点纠正）∧ 总线里已注册本模块 ∧
    A 未占用写面。任何异常只 trace 一条 warn，不向上抛（不阻断本轮）。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False) and not parse_location_correction(
            getattr(ctx, "player_input", "")):
        return
    if _la.enabled():
        # A 仍是写面（B 关时才可能）：不双写。
        return
    mod = scene_graph_for(ctx)
    if mod is None:
        return
    try:
        mod.check_pre_persist(ctx)
    except Exception as e:      # noqa: BLE001 - 地点旁路绝不阻断本轮
        try:
            ctx.bus.trace(MODULE_NAME, TRACE_WARN,
                          f"场景图 B 异常（{type(e).__name__}: {e}），本轮跳过"
                          [:MAX_TRACE_CHARS])
        except Exception:       # noqa: BLE001
            pass
