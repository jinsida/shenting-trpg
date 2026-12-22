"""
后端数据模型：实体条目（entity_entry）、实体卡（entity_card）、槽位绑定（slot_binding）
与伤痕/残留（entity_residue）
====================================================================================

设计依据
--------
· 分工原则：程序管客观是否——本模块只做 schema、引用校验与读写落库；
  "一条事实写什么内容 / 一张卡怎么呈现"由 AI 在调用侧决定，本模块不生成、
  不预判、不兜底叙事。时效（哪一轮失效）与来源类型（witness/hearsay/read/
  assertion）都是**已发生的客观记录**，由调用方给出或从时钟读出，程序不判真假。
· 剃刀原理：只建后台稳定存在的模型与接口；不做 UI、不做卡生成工具、不接 S1。
  只加三个字段 + 取代/过滤两个口，不做自动更新判定。
  伤痕只加一个独立类型 + 显式写入/读取两个口：**不自动推断、不从失效条目
  自动生成**。
· AI 判断权保留：伤痕写什么内容、归 physical/psychological/social/world 哪类、
  从哪条旧条目来，全部由调用方显式给出；程序只校验枚举与引用，不改写内容。
· 开关法：类型注册幂等（ensure_types 可反复调用）；本模块不注册 AI 工具、
  不注入上下文——不写叙事、不改现有工具面。新字段缺省值 = 无时效/无来源，
  旧档读回与加字段之前逐项相同；新增 entity_residue 表缺省为空，旧档不受影响。

模型
----
entity_entry（扩展状态类型，key = entity_id）::

    {"entries": [
        {entry_id, kind(identity/relation/possession/location/event/alias/detail),
         content, quote, source, round, valid_from, valid_to, superseded_by,
         story_time: {day, slot}, source_type, status,
         evidence_quote?, cause?    # 可选扩展字段，仅显式给出时在（见下）
        }
    ]}

  · 事实只归条目；追加式（append-only），旧条目不原地覆盖。
  · valid_from = 本条事实开始成立的轮次（add_entry 的 round 参数，缺省 0）。
  · valid_to = 本条事实**失效**的轮次（0 = 未失效）；只由 supersede_entry /
    fold_entry_into 写（后者不新建条目，只把表里已有的一条折进另一条）；
    **type=item 实体的 possession** 在
    add_entry / supersede_entry 写入新条时，旧 possession 条目也由这里退役
    （valid_to=当前轮、superseded_by=新 entry_id；开关键下）。
  · superseded_by = 被哪条 entry_id 取代（"" = 未被取代）。
  · story_time = 写入时的游戏内时间 {day, slot}，add_entry 从 time_flow 的
    clock.now 只读取出（时钟未初始化 → {}）；调用方可显式覆盖（story_time={}
    表示明确「无时间」）。
  · source_type = 知情来源 witness/hearsay/read/assertion，缺省 ""（未标注）；
    只是记录，不参与真假判断（分工原则）。
  · evidence_quote / cause = **可选**扩展字段：
    只有调用方显式给出才写（现唯一写入面 = coc/fact_change 的变更新条目）；
    其余路径不传 → 条目仍是原十字段，旧档读回逐项相同。
  · status = 修复标记（旧档/正常条目缺省不写）："" / 缺省 = 正常；
    "unsupported" = 无据条目被程序隔离。
    只作审计标记：active 判定仍按 valid_to / superseded_by（修复同时把
    valid_to 置为检出轮，故不进回忆 active 面）。
  · 失效条目**不删除**：list_entries(active_only=False) 与快照视图仍可审计。

entity_residue（扩展状态类型，key = entity_id）::

    {"residues": [
        {residue_id, entity_id, from_entry, content,
         kind(physical/psychological/social/world), valid_from, valid_to}
    ]}

  · 伤痕是**当前仍有效的事实**（例：左腿旧伤，阴雨天会疼），不是旧事实复读；
    旧条目继续留在 entity_entry 里当历史，伤痕单独一条、不塞进 entry。
  · 只由 add_residue 显式写入：程序不推断、不从 supersede_entry 自动生成；
    from_entry 为来源旧条目 id（可为 ""，表示调用方不标来源）。
  · valid_to = 0 表示仍 active；>0 表示伤痕本身失效（保留可审计，不删除）。
  · 读取口径 list_residues(active_only=True) 只取 active；缺省 True。

entity_card（扩展状态类型，key = card_id）::

    {card_id, card_type(role/item/place), scope(archetype/unique),
     role, tone, speech, sensory, constraints, entity_ids[]}

  · 卡只存呈现约束（怎么描写 / 有哪些不许越界的表现），不存事实；
    事实（发生了什么）一律走 entity_entry。
  · 多对多：一个实体可绑多张卡，一张原型卡（scope=archetype）可绑多实体；
    scope=unique 的卡只允许绑一个实体（bind_card 二次绑不同实体 → ValueError）。
  · 绑定关系就落在卡自身的 entity_ids 上；get_cards 按实体反查卡。

entity placement（实体 data.placement）::

    {importance(major/minor/ambient), scene_id(place 实体 id 或 ""),
     parent_id(父实体 id 或 ""), coord("scene/parent/slot"),
     identity_key(f"{coord}#{entity_id}"),
     owner_kind(scene/holder/container/void；旧档/旧调用可缺省),
     owner_id(拥有者实体 id；owner_kind void 时可为 "")}

  · 坐标是**客观定位**，不承载剧情；谁挂谁、谁重要由 AI 标注后经 set_placement 落库。
  · ambient 必须有 parent_id；scene_id 必须是 place 实体；解析先按 coord 再全局。
 · **唯一所属**：owner_kind/owner_id 是「这件东西归谁」的唯一真值；
    owner_kind=holder 时持有者是归属、scene_id 不作归属（set_placement 强制清空场景
    坐标）——一件东西同一时刻只有一个归属，不保留「已持有却仍是场景物品」两套。
    旧调用不传 owner_* → 落库形态与语义逐字不变（见 set_placement）。
  · identity_key 是「同一 coord 下到底是哪一个实体」的精确身份：
    coord 只表语义位置（scene/parent/slot），同槽可以挂多个实体；旧档缺该键时
    读面按 coord#entity_id **动态补**（不写回），下一次 set_placement 才落库。
 ·  父子同址：父实体为 item 时，子 item 的 scene 对齐父件
    （显式跨址也收口）；父 item 换场景时经 set_placement 级联直接子 item（多级/
    环安全）。只对新写入/移动生效，不迁移既有跨址旧数据；不处理 place 父子；
    父受持（scene 空）时子只跟随空场景，不复制 holder 所有权（不发明所有权）。

slot_binding（扩展状态类型，key = slot_id）::

    {slot_id, slot, entity_id, round, evidence, status: bound|conflict}

  · slot = AI 从叙事里提议的**身份槽位**（如「银怀表保管人」「灯塔看守」「茶馆掌柜」），
    与 placement.coord 末段的**位置 slot**（「桌上」「门口」）是两回事：前者是身份，
    后者是坐标；本表只记身份槽位。
  · 一个实体可占多槽；一个槽同一时刻只绑一个实体。
  · 首次绑定由程序裁决：key=slot_id(status=bound)；同槽换实体 → 另写一条
    status=conflict 的冲突记录（key=slot_id#entity_id），**原绑定记录一字不改**。
  · slot_id 由槽位文本确定性派生（slot_id_for），程序不猜近义归并。

为什么 get_cards 用 state.snapshot()
------------------------------------
StateStore 只提供按 (type, key) 读的 get_data，没有「枚举某类型全部 key」的
公开接口；而 entity_card 的 key 是 card_id，没有额外索引。为避免越权读
StateStore 私有字段、也不为本功能改动主干接口，这里经公开只读 API
state.snapshot() 取 typed_data 的 entity_card 表——卡读取不在每轮热路径
（供后台/未来 UI），成本可接受。卡片数据本身仍只经 set_data 唯一写入路径落库。
"""
from __future__ import annotations

import os
import re
from typing import Any

from engine.state_access import writer_scope

ENTRY_TYPE = "entity_entry"
CARD_TYPE = "entity_card"
SLOT_TYPE = "slot_binding"
RESIDUE_TYPE = "entity_residue"

# 条目类型白名单
# alias（别名条目）：回检扫描匹配到「已知实体的另一种叫法」时程序写一条
# kind=alias 的事实条目（content=该叫法），别名据此成为可读回、可复用的客观
# 记录（下一轮 known_entities 直接命中）。只加枚举值，不改 add_entry /
# list_entries 语义；一致性检测同一来源（consistency_check 直接 import 本元组），
# 不新增状态类型、不新增写入面。
# 称呼），不是独立实体、不是别名；只加枚举值，不改 add_entry / list_entries
# 语义（分工原则：程序只记账，不判它是不是部件；AI 判断权保留：由调用方
# 显式写入；剃刀：复用既有条目表，不新建实体/状态类型；开关法：无新开关，
# 旧 kind 路径逐字不变）。
ENTRY_KINDS = ("identity", "relation", "possession", "location", "event", "alias",
               "detail")
# 知情来源：缺省 ""=未标注。
# 枚举只约束「写进来的标签是否合法」，不判断这条事实真假（分工原则）。
SOURCE_TYPES = ("witness", "hearsay", "read", "assertion")
# time_flow 的时钟类型 / key（跨模块经 state 只读；不 import 模块，避免反向依赖）。
CLOCK_TYPE = "clock"
CLOCK_NOW_KEY = "now"
# 卡类型 / 作用域白名单
CARD_TYPES = ("role", "item", "place")
CARD_SCOPES = ("archetype", "unique")
# 槽位绑定状态：bound=当前占用；conflict=换实体尝试
SLOT_STATUSES = ("bound", "conflict")
# 伤痕类型：只约束调用方写进来的标签，不推断。
RESIDUE_KINDS = ("physical", "psychological", "social", "world")
# 物品旧 possession 退役开关：env 名与 config 同名属性两处都认（测试可只 patch config / 只设 env）。
POSSESSION_RETIRE_ENV = "POSSESSION_RETIRE_ENABLED"

# Claim Gate：
# · 只覆盖 objective kind：possession / location / relation / status；
#   identity / alias / event 不进门禁；
# · 缺省 0/0/0 = 旧行为：零读取、零写入、零 trace（开关法）；
# · SHADOW=1 只报告 would_block（不改变写入）；ENFORCE=1 拒绝并记录 blocked；
#   ENFORCE 优先于 SHADOW；
# · claim 来源固定为当前轮 `state.typed_data.entity_claim.last`
#   （coc/entity_claim.py 的唯一报告面）；
# · 无 claim 报告 / 旧轮报告 / 报告出错且无 claim → 不拦（避免 gate 误杀整轮）。
# env 名与 config 同名属性两处都认（测试可只 patch config / 只设 env）。
CLAIM_GATE_ENV = "CLAIM_GATE_ENABLED"
CLAIM_GATE_SHADOW_ENV = "CLAIM_GATE_SHADOW"
CLAIM_GATE_ENFORCE_ENV = "CLAIM_GATE_ENFORCE"
CLAIM_GATE_TYPE = "claim_gate"
CLAIM_GATE_LAST_KEY = "last"
CLAIM_GATE_WOULD_BLOCK_KEY = "would_block"
CLAIM_GATE_BLOCKED_KEY = "blocked"
# status 目前不在 ENTRY_KINDS（entity_claim 的 status 对照 identity 条目，
# 属 identity 面；本组明确不碰 identity）——常量保留设计口径，add_entry
# 无 status 写入路径，故实际只可能命中 possession/location/relation。
CLAIM_GATE_KINDS = ("possession", "location", "relation", "status")
CLAIM_GATE_REASON_NO_CLAIM = "no_supporting_claim"
CLAIM_GATE_REASON_NO_REPORT = "no_claim_report"
CLAIM_GATE_KEEP_RECORDS = 200
CLAIM_GATE_MAX_CONTENT = 200

# 卡允许的字段：卡只存呈现约束，schema 外的字段（例如事实字段）不落库。
_CARD_FIELDS = ("card_id", "card_type", "scope", "role", "tone", "speech",
                "sensory", "constraints", "entity_ids")


# ============================================================
# 类型注册
# ============================================================
def ensure_types(state) -> None:
    """注册 entity_entry / entity_card / slot_binding / entity_residue 四个扩展类型（幂等）。

    StateStore.register_type 同版本重复注册直接返回、不报错；本函数自身也无
    其它副作用，装配期与每次读写入口都可安全调用。四个类型都不进
    CORE_STATE_TYPES 冻结表（A.1.2-5：新增走扩展）。

    共享 schema 初始化归 engine 根 writer：`writer_scope(None)` 让这四次
    register_type 在 STATE_OWNER_ENFORCE=1 下按 engine 判定（schema 归属
    engine 根，不归当前调用模块）；不改变注册内容、类型或调用方。
    """
    with writer_scope(None):
        state.register_type(
            ENTRY_TYPE, version=1,
            description="实体条目：事实归 entries（append-only，key=entity_id）")
        state.register_type(
            CARD_TYPE, version=1,
            description="实体卡：呈现约束（key=card_id，entity_ids 多对多绑定）")
        state.register_type(
            SLOT_TYPE, version=1,
            description="槽位绑定：身份槽首次绑定/换实体冲突（key=slot_id，status=bound|conflict）")
        state.register_type(
            RESIDUE_TYPE, version=1,
            description="伤痕/残留：显式写入的当前有效旧伤（key=entity_id，valid_to=0 为 active）")


# ============================================================
# 条目（entity_entry）
# ============================================================
def _next_entry_id(entity_id: str, entries: list[dict]) -> str:
    """按已有条目生成不重复的 entry_id（扫描而非仅数长度，容忍外部删条）。"""
    n = len(entries) + 1
    seen = {str(e.get("entry_id") or "") for e in entries}
    while f"{entity_id}_e{n}" in seen:
        n += 1
    return f"{entity_id}_e{n}"


def normalize_story_time(raw: Any) -> dict:
    """故事时间归一成 ``{day, slot}``（缺/坏字段丢弃，绝不臆造）。

    · day 必须能转成正整数（游戏内第 1 天起），否则不写 day；
    · slot 去两端空白，空串不写；
    · 两段都给不出 → ``{}``（= 无故事时间）。
    只做类型容错（有序度：坏档不当故障放大）；不推断「现在几点」。
    """
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    try:
        day = int(raw.get("day"))
    except (TypeError, ValueError):
        day = None
    if day is not None and day >= 1:
        out["day"] = day
    slot = str(raw.get("slot") if raw.get("slot") is not None else "").strip()
    if slot:
        out["slot"] = slot
    return out


def story_time_from_state(state) -> dict:
    """从 time_flow 的 ``clock.now`` 只读取当前故事时间 → ``{day, slot}``。

    时钟未注册 / 未初始化 / 坏档 → ``{}``（缺省空，不抛异常）。
    跨模块只经 state 数据口读（不 import time_flow，避免 coc 内反向依赖）。
    """
    try:
        now = state.get_data(CLOCK_TYPE, CLOCK_NOW_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到时钟按「无时间」
        return {}
    return normalize_story_time(now)


def _entry_is_active(row: dict) -> bool:
    """条目是否仍然有效：``valid_to <= 0`` 且未被取代（旧档缺字段 → 有效）。"""
    if str((row or {}).get("superseded_by") or "").strip():
        return False
    try:
        valid_to = int((row or {}).get("valid_to") or 0)
    except (TypeError, ValueError):
        valid_to = 0                 # 坏档容错：认不出失效轮次 → 按未失效（旧档同义）
    return valid_to <= 0


# ============================================================
# Claim Gate
# ============================================================
# 设计依据
# · 分工原则：程序管客观是否——「这条写入有没有 claim 支撑」只做字符面匹配
#   （subject_id 相同 / attribute 对应 kind / value_entity_id 非空且类型匹配 /
#   canonical name 或 value_text 落在 entry.content），不判语义、不补 claim、
#   不改写内容。
# · AI 判断权保留：claim 由 AI 从 KP 终稿给出（entity_claim），门只校验覆盖；
#   无 claim 时是「无据」这一客观事实，不是程序替 AI 判断该不该写。
# · 有序度：坏档/旧轮报告/报告出错且无 claim → 不拦（不把上游故障放大成整轮
#   写入失败）；单条记录失败不影响主写入（shadow 报告失败只吞、不抛）。
# · 剃刀原理：只加一个「读已有 claim 报告 + 字符面匹配」的门，不新建 claim、
#   不改 entity_claim、不改写入 schema、不动 identity/alias/event。
# · 开关法：0/0/0（缺省）逐字回旧行为；SHADOW 只报告；ENFORCE 才拒绝。
def _claim_gate_flag(env_name: str, config_name: str,
                     default: bool = False) -> bool:
    """读一个 Claim Gate 开关：env 优先，config 兜底，非法值按缺省。

    非法值不按「安全极性开启」处理：ENFORCE 是写入门，坏值若被当成 True 会
    直接把整轮 objective 写入拒掉（有序度：坏档不当故障放大），故回 default。
    """
    raw = os.environ.get(env_name)
    if raw is not None:
        v = str(raw).strip().lower()
        if v in ("0", "false", "no"):
            return False
        if v in ("1", "true", "yes"):
            return True
        print(f"[entity_model] 留痕：{env_name}={raw!r} 非法，"
              f"按缺省 {default} 处理")
        return default
    try:
        import config as _config       # 局部 import：不给模块加载期加依赖
        value = getattr(_config, config_name, None)
    except Exception:      # noqa: BLE001 - 只读防呆：取不到 config 按缺省
        value = None
    return default if value is None else bool(value)


def _claim_single_source_active() -> bool:
    """Claim 单源是否生效（`coc/claim_to_entry.enabled()` 的只读镜像）。

    Claim 单源（claim 物化 objective）开启后，objective 写入由 claim 唯一供给，
    gate 不再承担写拦截职责（只保留分析）。惰性 import：不在模块加载期给
    entity_model 加反向依赖；
    取不到（模块缺失/导入失败）→ False（保持旧行为，开关法）。
    """
    try:
        from coc import claim_to_entry as _cte
        return bool(_cte.enabled())
    except Exception:      # noqa: BLE001 - 只读防呆：取不到按未开启
        return False


def claim_gate_mode() -> str:
    """当前 Claim Gate 模式：``off`` / ``shadow`` / ``enforce``。

    · ``CLAIM_GATE_ENABLED=0``（缺省）→ off（旧行为，零读取/零写入/零 trace）；
    · 开且 ``CLAIM_GATE_ENFORCE=1`` → enforce（优先于 shadow）；
    · 开且 ``CLAIM_GATE_SHADOW=1`` → shadow（只报告 would_block）；
    · 开但两个模式都 0 → off（不产生隐式行为）；
    · Claim 单源生效（`claim_to_entry.enabled()`）→ **enforce 被忽略**，只按
      shadow/off 分析（单源开启时 gate 只分析、不拦截）。
    """
    if not _claim_gate_flag(CLAIM_GATE_ENV, "CLAIM_GATE_ENABLED", False):
        return "off"
    single = _claim_single_source_active()
    if (not single
            and _claim_gate_flag(CLAIM_GATE_ENFORCE_ENV,
                                 "CLAIM_GATE_ENFORCE", False)):
        return "enforce"
    if _claim_gate_flag(CLAIM_GATE_SHADOW_ENV, "CLAIM_GATE_SHADOW", False):
        return "shadow"
    return "off"


def _read_claim_report(state) -> dict:
    """读当前 claim 报告（``entity_claim.last``）；缺失/坏档 → ``{}``。"""
    try:
        rep = state.get_data("entity_claim", "last", None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return rep if isinstance(rep, dict) else {}


def _claim_cmp(value: Any) -> str:
    """claim 字符面比较 key：去空白 + casefold（不删标点，不判语义）。"""
    return re.sub(r"\s+", "", str(value if value is not None else "")).casefold()


def _claim_entity_ref(state, entity_id: str) -> dict:
    """按编号取实体规范名/别名/类型（gate 的 canonical name 对照面；只读）。

    实体不存在/坏档 → ``{}``（不做抢救、不创建）。
    """
    eid = str(entity_id or "").strip()
    if not eid or state is None:
        return {}
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    if not isinstance(ent, dict):
        return {}
    core = (ent.get("data") or {}).get("core") or {}
    name = str(core.get("name") or "").strip()
    aliases = [str(a).strip() for a in (core.get("aliases") or [])
               if str(a).strip()]
    return {"entity_id": eid, "type": str(ent.get("type") or "").strip(),
            "name": name, "aliases": aliases}


def _claim_supports(claim: dict, entity_id: str, kind: str,
                    content: str, state=None) -> tuple[bool, str]:
    """一条 claim 是否支撑本次写入（逐条字面判定）。

      subject_id 相同 ∧ attribute 对应 kind ∧ value_entity_id 非空且实体类型与
      kind 匹配（location→place / possession→item；relation 任意已登记实体）
      ∧ 条目内容含该值实体的规范名/别名（或 value_text，或落在 quote 里）。
    **无 value_entity_id → 不匹配**（不再用 cause_text / 裸 value 冒充支撑）。
    返回 ``(是否支撑, 命中条件)``；命中条件用于报告面留痕。
    """
    if str(claim.get("subject_id") or "").strip() != entity_id:
        return False, ""
    if str(claim.get("attribute") or "").strip().lower() != kind:
        return False, ""
    value_eid = str(claim.get("value_entity_id") or "").strip()
    if not value_eid:
        return False, ""
    ref = _claim_entity_ref(state, value_eid)
    if not ref or not ref.get("name"):
        return False, ""
    required = {"location": "place", "possession": "item"}.get(kind)
    if required and ref.get("type") != required:
        return False, ""
    c = _claim_cmp(content)
    if not c:
        return False, ""
    for name in [ref["name"]] + list(ref.get("aliases") or []):
        n = _claim_cmp(name)
        if n and (n == c or (len(n) >= 2 and n in c)
                  or (len(c) >= 2 and c in n)):
            return True, "value_entity_name"
    value_text = str(claim.get("value_text") or "").strip()
    if value_text:
        v = _claim_cmp(value_text)
        if v and (v == c or (len(v) >= 2 and v in c)):
            return True, "value_text"
    if c in _claim_cmp(claim.get("quote")):
        return True, "quote_covers_content"
    return False, ""


def evaluate_claim_gate(state, entity_id: str, kind: str, content: str,
                        round_no: Any = 0) -> dict:
    """判定一次 objective 写入是否被 Claim Gate 覆盖/允许（纯只读 + 判决）。

    返回 ``{mode, applicable, allowed, reason, claim, claim_report_round}``：
      · kind 不在 CLAIM_GATE_KINDS / 模式 off → applicable=False、allowed=True；
      · 无 claim 报告 / 旧轮报告 / 报告出错且无 claim → applicable=False
        （不拦，避免上游故障误杀整轮）；
      · 有报告但无匹配 claim → applicable=True、allowed=False；
      · 有匹配 claim → applicable=True、allowed=True，``claim`` 带命中摘要。
    """
    kind = str(kind or "")
    decision: dict[str, Any] = {
        "mode": claim_gate_mode(), "applicable": False, "allowed": True,
        "reason": "kind_not_gated", "claim": None, "claim_classes": {},
        "claim_report_round": 0,
    }
    if kind not in CLAIM_GATE_KINDS:
        return decision
    if decision["mode"] == "off":
        decision["reason"] = "gate_off"
        return decision
    report = _read_claim_report(state)
    if not report:
        decision["reason"] = CLAIM_GATE_REASON_NO_REPORT
        return decision
    try:
        rep_round = int(report.get("round") or 0)
    except (TypeError, ValueError):
        rep_round = 0
    decision["claim_report_round"] = rep_round
    try:
        entry_round = int(round_no or 0)
    except (TypeError, ValueError):
        entry_round = 0
    if entry_round > 0 and rep_round > 0 and entry_round != rep_round:
        decision["reason"] = "stale_claim_report"
        return decision
    raw_claims = report.get("claims")
    if not isinstance(raw_claims, list):
        # 报告坏档（没有 claims 列表）不是「没有 claim」，是上游没给出可读报告
        # → 与无报告同处理（有序度：坏档不放大成整轮写入失败）。
        decision["reason"] = "claim_report_invalid"
        decision["applicable"] = False
        return decision
    claims = [c for c in raw_claims if isinstance(c, dict)]
    if raw_claims and not claims:
        # claims 列表里全是坏项（不是「本轮没有 claim」）→ 按坏报告不拦。
        decision["reason"] = "claim_report_invalid"
        decision["applicable"] = False
        return decision
    if not claims and str(report.get("error") or "").strip():
        # 抽取失败（timeout/坏 JSON/无 llm）落的是空报告：不是「没有 claim」，
        # 而是上游没跑成 → 不拦（无 claim 报告不拦截）。
        decision["reason"] = "claim_report_error"
        return decision
    decision["applicable"] = True
    eid = str(entity_id or "").strip()
    for claim in claims:
        ok, why = _claim_supports(claim, eid, kind, content, state)
        if ok:
            decision.update({
                "allowed": True, "reason": why,
                "claim": {
                    "subject_id": str(claim.get("subject_id") or ""),
                    "entity_id": str(claim.get("entity_id") or ""),
                    "attribute": str(claim.get("attribute") or ""),
                    "value_text": str(claim.get("value_text")
                                      or claim.get("value") or ""),
                    "value": str(claim.get("value") or ""),
                    "value_entity_id": str(claim.get("value_entity_id") or ""),
                    "quote": str(claim.get("quote") or ""),
                    "cause_text": str(claim.get("cause_text") or ""),
                    "class": str(claim.get("class") or ""),
                    "confidence": claim.get("confidence"),
                }})
            return decision
    # 无可用 claim 时，把同 subject_id + attribute 的 claim 分类计数带进判决/
    # 留痕，便于区分「完全没有 claim」与「有 claim 但无 value_entity_id
    # （unsupported）」。
    near = [c for c in claims
            if str(c.get("subject_id") or "").strip() == eid
            and str(c.get("attribute") or "").strip().lower() == kind]
    claim_classes: dict[str, int] = {}
    for c in near:
        cls = str(c.get("class") or "")
        claim_classes[cls] = claim_classes.get(cls, 0) + 1
    decision.update({"allowed": False,
                     "reason": CLAIM_GATE_REASON_NO_CLAIM,
                     "claim_classes": claim_classes})
    return decision


def _record_claim_gate(state, record: dict) -> None:
    """把一次 would_block / blocked 记进自有扩展类型 ``claim_gate``。

    唯一写入面是 ``state.typed_data.claim_gate``（last + 两个列表，列表封顶
    CLAIM_GATE_KEEP_RECORDS）；不写条目、不改实体。记录失败只吞（shadow 报告
    面不能反过来把写入搞失败）。
    """
    try:
        state.register_type(
            CLAIM_GATE_TYPE, version=1,
            description="Claim Gate 记录（would_block/blocked；只读审计）")
        key = (CLAIM_GATE_WOULD_BLOCK_KEY
               if record.get("mode") == "shadow"
               else CLAIM_GATE_BLOCKED_KEY)
        rows = list(state.get_data(CLAIM_GATE_TYPE, key, []) or [])
        rows = [r for r in rows if isinstance(r, dict)]
        rows.append(record)
        state.set_data(CLAIM_GATE_TYPE, key,
                       rows[-CLAIM_GATE_KEEP_RECORDS:], source="claim_gate")
        state.set_data(CLAIM_GATE_TYPE, CLAIM_GATE_LAST_KEY, record,
                       source="claim_gate")
    except Exception as e:      # noqa: BLE001 - 报告面失败不影响主写入
        print(f"[entity_model] 留痕：claim_gate 记录失败"
              f"（{type(e).__name__}: {e}）")


def _claim_gate_trace(trace, event: str, detail: str) -> None:
    """可选 trace 回调（签名同 ModuleBus.trace：module, event, detail）。"""
    if trace is None:
        return
    try:
        trace("claim_gate", event, detail)
    except Exception:      # noqa: BLE001 - trace 面失败不影响判定
        pass


# ============================================================
# 物品旧 possession 条目退役
# ============================================================
# 设计依据
# · 分工原则：程序管客观是否——「新 possession 写到了 item 实体」是已发生的
#   客观写入；旧条失效是 append-only 表的时序事实，不是剧情判断。写什么内容
#   仍由调用方决定，本组不改 content/quote/kind。
# · AI 判断权保留：只在**写入后**把同实体旧 possession 标记失效；不预判该不该
#   换、不替 AI 选择保留哪条、不合并内容。
# · 有序度：坏档/取不到实体类型 → 不退役（宁少改，不炸写入）；单实体单 kind，
#   波及面锁在「同一 item 实体的 possession」。
# · 剃刀原理：只加一个开关 + 一个复用既有 valid_to/superseded_by 字段的退役面；
#   不新增状态类型、不新增字段、不新建索引、不改 PC/NPC/place 其它条目录。
# · 开关法：POSSESSION_RETIRE_ENABLED=0 → add_entry / supersede_entry 逐字回到
#   改动前（旧条保持 active），可禁用验证。
def possession_retire_enabled() -> bool:
    """开关：``POSSESSION_RETIRE_ENABLED=0`` → False；缺省/1 → True。

    先读本地 env（运行时可切，与 item_identity 同姿势）；env 未设时读
    ``config.POSSESSION_RETIRE_ENABLED``（若存在，测试可 patch）；两者都没有
    → 缺省开。
    """
    raw = os.environ.get(POSSESSION_RETIRE_ENV)
    if raw is not None:
        # 与 engine.settings._env_flag 同极性：0/false/no 关；1/true/yes 开；
        # 非法值按安全极性（开启）留痕——退役只动时效字段，不影响内容。
        v = str(raw).strip().lower()
        if v in ("0", "false", "no"):
            return False
        if v in ("1", "true", "yes"):
            return True
        print(f"[entity_model] 留痕：{POSSESSION_RETIRE_ENV}={raw!r} 非法，"
              f"按安全极性（开启）处理")
        return True
    try:
        import config as _config       # 局部 import：不给模块加载期加依赖
        value = getattr(_config, POSSESSION_RETIRE_ENV, None)
    except Exception:      # noqa: BLE001 - 只读防呆：取不到 config 按缺省开
        value = None
    return True if value is None else bool(value)


def possession_retire_applies(state, entity_id: str, kind: str,
                              round_no: Any) -> bool:
    """本次写入是否会让旧 possession 退役（写回报告面用来避开假冲突候选）。

    判据全是客观字段：开关开 ∧ kind=possession ∧ round>0 ∧ 实体已注册且
    ``type="item"``。PC / NPC / place 一律 False（不碰其它条目录）。
    """
    if not possession_retire_enabled() or str(kind or "") != "possession":
        return False
    try:
        round_int = int(round_no or 0)
    except (TypeError, ValueError):
        return False
    if round_int <= 0:
        return False                 # valid_to=0 在 schema 里表示未失效 → 无法退役
    try:
        ent = state.get_entity(str(entity_id or ""))
    except Exception:      # noqa: BLE001 - 只读防呆
        return False
    return str((ent or {}).get("type") or "") == "item"


def _retire_other_possessions(state, entity_id: str, entries: list[dict],
                              new_entry_id: str, kind: str,
                              round_no: int) -> list[dict]:
    """把同 item 实体的其它 active possession 条目就地退役，返回被退役副本。

    规则：
      · 旧条 ``valid_to = 当前轮``、``superseded_by = 新 entry_id``；
      · 不删除、不改 content/quote（只写这两个时效字段）；
      · 新条保持 active（按 entry_id 排除）。
    只在 ``possession_retire_applies`` 为真时动手；否则 entries 一字不改。
    坏档/非 dict 行跳过（有序度：不因一条坏档中断整次写入）。
    """
    if not possession_retire_applies(state, entity_id, kind, round_no):
        return []
    new_id = str(new_entry_id or "")
    retired: list[dict] = []
    for row in entries:
        if not isinstance(row, dict):
            continue
        if str(row.get("entry_id") or "") == new_id:
            continue
        if str(row.get("kind") or "") != "possession":
            continue
        if not _entry_is_active(row):
            continue
        row["valid_to"] = int(round_no)
        row["superseded_by"] = new_id
        retired.append(dict(row))
    return retired


def _validate_entry_enum(kind: str, source_type: str) -> tuple[str, str]:
    """校验条目类型 / 知情来源枚举（只校验标签合法，不判内容）。"""
    kind = str(kind or "")
    if kind not in ENTRY_KINDS:
        raise ValueError(f"未知条目类型 '{kind}'（合法：{list(ENTRY_KINDS)}）")
    st = str(source_type or "").strip()
    if st and st not in SOURCE_TYPES:
        raise ValueError(f"未知来源类型 '{st}'（合法：{list(SOURCE_TYPES)} 或空）")
    return kind, st


def _make_entry(entity_id: str, entries: list[dict], *, kind: str, content: str,
                quote: str, source: str, round_no: int, source_type: str,
                story_time: Any, evidence_quote: Any = None,
                cause: Any = None, claim_id: Any = None,
                conflict_id: Any = None, place_id: Any = None) -> dict:
    """按条目 schema 造一条新条目（十字段；可选扩展字段只在显式给出时追加）。

    `evidence_quote` / `cause` 是**可选**扩展字段——只有调用方显式给出（非 None）
    才写进条目；其余调用方（entity_scan / fact_writeback /
    structured_extraction 等）不传 → 条目仍是原十字段，旧档与既有断言逐字不变。

    `claim_id` 同款可选扩展字段——只有 claim 物化路径（`fact_commit` 透传
    `claim_to_entry` 提案）显式给出才写；其余调用方不传 → 条目字段集不变
    （旧档/既有断言逐字不变）。

    `conflict_id` 同款可选扩展字段——裁决写入无 claim_id 时用它溯源
    （adjudication 显式给出才写；其余调用方不传 → 条目字段集不变）。
    """
    row = {
        "entry_id": _next_entry_id(entity_id, entries),
        "kind": kind,
        "content": str(content or ""),
        "quote": str(quote or ""),
        "source": str(source or ""),
        "round": round_no,
        "valid_from": round_no,
        "valid_to": 0,
        "superseded_by": "",
        "story_time": normalize_story_time(story_time),
        "source_type": source_type,
    }
    if evidence_quote is not None:
        row["evidence_quote"] = str(evidence_quote or "")
    if cause is not None:
        row["cause"] = str(cause or "")
    if claim_id is not None:
        row["claim_id"] = str(claim_id or "")
    if conflict_id is not None:
        row["conflict_id"] = str(conflict_id or "")
    if place_id is not None:
        row["place_id"] = str(place_id or "")
    return row


def add_entry(state, entity_id: str, kind: str, content: str,
              quote: str = "", source: str = "", round: int = 0,
              source_type: str = "", story_time: Any = None,
              evidence_quote: Any = None, cause: Any = None,
              claim_id: Any = None, conflict_id: Any = None,
              place_id: Any = None, trace=None) -> dict:
    """给实体追加一条事实条目，返回落库后的条目副本。

    校验（引用冲突 / 枚举）不通过时抛 ValueError，不落库：
      · entity_id 必须已注册（世界自洽性：条目不允许挂空实体）；
      · kind 必须在 ENTRY_KINDS 内；source_type 为空或在 SOURCE_TYPES 内。
    内容不做语义判断（分工原则：程序不碰剧情），只做字符串化与截断保护不设。

    Claim Gate（只覆盖 possession/location/
    relation/status 四个 objective kind，identity/alias/event 不进门禁）：
      · 开 ``CLAIM_GATE_SHADOW=1``：无 claim 支撑时**照常写入**，只把
        ``{round, entity_id, kind, content, reason, ...}`` 追加进
        ``state.typed_data.claim_gate.would_block`` 并（若传了 ``trace``）
        trace ``claim_gate/claim_gate_would_block``；
      · 开 ``CLAIM_GATE_ENFORCE=1``：无 claim 支撑时先记
        ``claim_gate.blocked`` 与 trace ``claim_gate/claim_gate_blocked``，
        再抛 ValueError（不落库），错误文本以 ``claim_gate_blocked:`` 开头；
      · 缺省（``CLAIM_GATE_ENABLED=0``）与模式都没开：零读取、零写入、
        零 trace，行为与加本门之前逐字相同；
      · 无 claim 报告 / 旧轮报告 / 报告出错且无 claim → 不拦（避免误杀整轮）。
     匹配式见 ``evaluate_claim_gate``：subject_id 相同 ∧ attribute 对应 kind ∧
     value_entity_id 非空且类型匹配（location→place / possession→item）∧
     （值实体 canonical name/别名或 value_text 落在 entry.content，或 quote 含
     content）；无 value_entity_id → 不匹配。

    故事时间：
      · ``story_time is None``（缺省）→ 从 time_flow 的 ``clock.now`` 只读取
        {day, slot}；时钟未初始化 → {}；
      · ``story_time`` 给 dict → 归一后落库（``{}`` = 明确无时间，不读时钟）；
      · 只记录写入当时的客观时间，不判断这条事实「该在什么时间」。

    可选扩展字段：``evidence_quote`` /
    ``cause`` 缺省 None = 不写这两个键（既有调用方/旧档逐字不变）；显式给出
    才追加（仅 declare_change 写入面用）。

    Claim 单源：``claim_id`` 同款可选扩展字段，
    缺省 None = 不写；claim 物化路径经 ``fact_commit`` 透传才落
    ``entry.claim_id``（claim 物化路径写入时带 claim_id）。

    裁决写面三校验：``conflict_id`` 同款可选扩展字段，
    缺省 None = 不写；裁决写入无 claim_id 时由 ``adjudication`` 透传，落
    ``entry.conflict_id``（对账：objective entry 带 claim_id 或可回溯 conflict_id）。

    物品旧 possession 退役：``kind="possession"`` 写到
    ``type="item"`` 实体且 ``round > 0``、开关开（缺省开）时，本次落库同一次
    ``set_data`` 内把该实体其它 active possession 条目标成
    ``valid_to=round`` / ``superseded_by=新 entry_id``（不删除、不改 content/
    quote）。其它实体（PC/NPC/place）与其它 kind 一字不动；开关关 → 逐字回旧行为。

    实体证据链：``place_id`` 可选扩展字段，缺省
    None = 不写该键（既有调用方/旧档逐字不变）；``entity_scan`` 建 identity
    条目时显式给出「建实体那一刻的当前节点 id」才落 ``entry.place_id``。
    """
    ensure_types(state)
    entity_id = str(entity_id or "").strip()
    if not entity_id:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(entity_id) is None:
        raise ValueError(f"引用冲突：实体 '{entity_id}' 未注册")
    kind, source_type = _validate_entry_enum(kind, source_type)

    round_no = int(round or 0)
    decision = evaluate_claim_gate(state, entity_id, kind, content, round_no)
    if decision.get("applicable") and not decision.get("allowed"):
        record = {
            "round": round_no,
            "entity_id": entity_id,
            "kind": kind,
            "content": str(content or "")[:CLAIM_GATE_MAX_CONTENT],
            "mode": decision.get("mode") or "",
            "event": ("claim_gate_would_block"
                      if decision.get("mode") == "shadow"
                      else "claim_gate_blocked"),
            "reason": decision.get("reason") or "",
            "claim_classes": dict(decision.get("claim_classes") or {}),
            "claim_report_round": int(
                decision.get("claim_report_round") or 0),
            "source": str(source or ""),
        }
        _record_claim_gate(state, record)
        _claim_gate_trace(
            trace, record["event"],
            f"round={round_no} entity={entity_id} kind={kind} "
            f"content={record['content'][:60]} reason={record['reason']}")
        if decision.get("mode") == "enforce":
            raise ValueError(
                f"claim_gate_blocked: 无 claim 支撑 "
                f"(entity={entity_id}, kind={kind}, "
                f"reason={decision.get('reason')})")

    data = state.get_data(ENTRY_TYPE, entity_id, {}) or {}
    entries = [dict(e) for e in (data.get("entries") or [])]
    story = story_time_from_state(state) if story_time is None else story_time
    entry = _make_entry(entity_id, entries, kind=kind, content=content,
                        quote=quote, source=source, round_no=round_no,
                        source_type=source_type, story_time=story,
                        evidence_quote=evidence_quote, cause=cause,
                        claim_id=claim_id, conflict_id=conflict_id,
                        place_id=place_id)
    entries.append(entry)
    _retire_other_possessions(state, entity_id, entries, entry["entry_id"],
                              kind, round_no)
    state.set_data(ENTRY_TYPE, entity_id, {"entries": entries}, source=source or "entity_model")
    return dict(entry)


def fill_entry_evidence(state, entity_id: str, *, quote: str = "",
                        place_id: Any = None, source: str = "",
                        kind: str = "identity") -> list[dict]:
    """只补空值：给实体**已有**条目补 quote / place_id。

    实体证据链的「已有实体补证据」唯一写入面（仍是 entity_entry 的
    entity_model 单写口，不新增状态类型/entry kind）：

      · 只动 ``kind`` 匹配、**仍有效**（``valid_to==0`` 且 ``superseded_by`` 空）、
        ``source`` 匹配（空串 = 不按来源过滤）的条目；
      · ``quote`` 只在条目 quote 为空串时写；``place_id`` 只在键缺失/空串时写
        （``place_id=None`` = 不动该字段）——**绝不覆盖任何非空值**；
      · 没有可补的 → 不 set_data、不追加条目（零写入）；实体未注册 →
        ValueError（与 add_entry 同口径）；其它读失败按「没有可补的」返回 []。

    返回真正改动的条目副本列表（无改动 = []）。
    """
    ensure_types(state)
    eid = str(entity_id or "").strip()
    if not eid:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(eid) is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")
    want_quote = str(quote or "")
    want_place = None if place_id is None else str(place_id or "")
    if not want_quote and not want_place:
        return []
    try:
        data = state.get_data(ENTRY_TYPE, eid, {}) or {}
        entries = [dict(e) for e in (data.get("entries") or [])]
    except Exception:      # noqa: BLE001 - 读不到按无可补（补证据不阻断本轮）
        return []
    changed: list[dict] = []
    for row in entries:
        if str(row.get("kind") or "") != str(kind):
            continue
        if not _entry_is_active(row):
            continue
        if source and str(row.get("source") or "") != str(source):
            continue
        touched = False
        if want_quote and not str(row.get("quote") or ""):
            row["quote"] = want_quote
            touched = True
        if want_place and not str(row.get("place_id") or ""):
            row["place_id"] = want_place
            touched = True
        if touched:
            changed.append(dict(row))
    if not changed:
        return []
    state.set_data(ENTRY_TYPE, eid, {"entries": entries},
                   source=str(source or "") or "entity_model")
    return changed


def mark_entry_unsupported(state, entity_id: str, entry_id: str, round_no: int,
                           source: str = "entity_model") -> dict | None:
    """把一条条目标为 unsupported（``valid_to=round_no``、``status="unsupported"``），
    返回落库后的条目副本。

    `consistency_check` 检出「无据条目」且开关打开（默认关）时调用本函数——
    只改**检测后的处置**，不改检测判据。
      · 不删除条目、不改 content/quote/kind 等事实字段，只写 valid_to 与 status；
      · ``valid_to > 0`` 使 `list_entries(active_only=True)` / 回忆契约不取
        （不进 active），全量读面仍带出（审计可读）；
      · 幂等：已是同一 valid_to + status → 不重复写；已失效但标记不同 → 补 status。
    校验（不通过抛 ValueError、不落库）：实体已注册、条目存在、round_no > 0
    （schema 里 valid_to=0 表示未失效，用 0 标会让条目仍然 active）。
    """
    ensure_types(state)
    eid = str(entity_id or "").strip()
    if not eid:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(eid) is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")
    wanted = str(entry_id or "").strip()
    if not wanted:
        raise ValueError("entry_id 不能为空")
    round_no = int(round_no or 0)
    if round_no <= 0:
        raise ValueError("标记轮次必须 > 0（valid_to=0 在 schema 里表示未失效）")

    data = state.get_data(ENTRY_TYPE, eid, {}) or {}
    entries = [dict(e) for e in (data.get("entries") or [])]
    idx = next((i for i, e in enumerate(entries)
                if str(e.get("entry_id") or "") == wanted), None)
    if idx is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 没有条目 '{wanted}'")
    row = entries[idx]
    if row.get("valid_to") == round_no and row.get("status") == "unsupported":
        return dict(row)                 # 幂等：同轮重复检出不再写
    row["valid_to"] = round_no
    row["status"] = "unsupported"
    entries[idx] = row
    state.set_data(ENTRY_TYPE, eid, {"entries": entries},
                   source=str(source or "entity_model"))
    return dict(row)


def supersede_entry(state, entity_id: str, old_entry_id: str, new_entry: dict,
                    round: int | None = None) -> dict:
    """用一条新条目取代旧条目（旧条目**保留、只标记失效**），返回两副本与 id。

    规则：
      · 旧条目 ``valid_to = round``、``superseded_by = 新 entry_id``（不删除）；
      · 新条目 ``valid_from = round``（entry_id/valid_to 由程序分配）；
      · 新旧两笔在同一次 set_data 落库（不会出现「旧的失效了、新的没写进」）。
    物品旧条目退役：若新条写到 ``type="item"`` 实体且
    ``kind="possession"``、开关开，则同一次落库内把该实体**其余** active
    possession 条目也退役（同上字段；不删除、不改 content/quote）。

    ``round``：取代发生的轮次；None → 读 ``state.get_round()``。必须 > 0
    （schema 里 0 表示未失效，用 0 取代会让旧条目仍然有效 → 直接拒）。
    ``new_entry`` 只取 kind/content/quote/source/source_type/story_time，外加
    可选扩展字段 evidence_quote/cause（只有 new_entry 里带了这两个键才写进
    新条目，其余调用方零波及）；
    ``claim_id`` / ``conflict_id`` 同款可选扩展字段（显式给出才落，供 claim /
    conflict 对账回溯）；
    story_time 缺省（None）同样从时钟读，``{}`` 表示明确无时间。

    校验（不通过抛 ValueError、不落库、不改任何条目）：
      · 实体已注册、old_entry_id 存在且**仍有效**（不静默覆盖已失效条目）；
      · new_entry 的 kind / source_type 合法。

    返回 ``{entity_id, old_entry_id, new_entry_id, superseded, new_entry}``
    （superseded / new_entry 为落库后的副本，供审计与测试）。
    """
    ensure_types(state)
    eid = str(entity_id or "").strip()
    if not eid:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(eid) is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")
    old_id = str(old_entry_id or "").strip()
    if not old_id:
        raise ValueError("old_entry_id 不能为空")
    if not isinstance(new_entry, dict):
        raise ValueError("new_entry 必须是 dict")
    kind, source_type = _validate_entry_enum(new_entry.get("kind"),
                                             new_entry.get("source_type"))

    if round is None:
        try:
            round_no = int(state.get_round() or 0)
        except Exception:      # noqa: BLE001 - 只读防呆：取不到轮次按 0 处理
            round_no = 0
    else:
        round_no = int(round or 0)
    if round_no <= 0:
        raise ValueError("取代轮次必须 > 0（valid_to=0 在 schema 里表示未失效）")

    data = state.get_data(ENTRY_TYPE, eid, {}) or {}
    entries = [dict(e) for e in (data.get("entries") or [])]
    idx = next((i for i, e in enumerate(entries)
                if str(e.get("entry_id") or "") == old_id), None)
    if idx is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 没有条目 '{old_id}'")
    old = entries[idx]
    if not _entry_is_active(old):
        raise ValueError(
            f"不覆盖：条目 '{old_id}' 已失效（valid_to={old.get('valid_to')}，"
            f"superseded_by='{old.get('superseded_by')}'）")

    story = new_entry.get("story_time")
    story = story_time_from_state(state) if story is None else story
    new = _make_entry(eid, entries, kind=kind,
                      content=new_entry.get("content", ""),
                      quote=new_entry.get("quote", ""),
                      source=new_entry.get("source", ""),
                      round_no=round_no, source_type=source_type,
                      story_time=story,
                      evidence_quote=new_entry.get("evidence_quote"),
                      cause=new_entry.get("cause"),
                      claim_id=new_entry.get("claim_id"),
                      conflict_id=new_entry.get("conflict_id"))
    old["valid_to"] = round_no
    old["superseded_by"] = new["entry_id"]
    entries[idx] = old
    entries.append(new)
    _retire_other_possessions(state, eid, entries, new["entry_id"], kind,
                              round_no)
    state.set_data(ENTRY_TYPE, eid, {"entries": entries},
                   source=str(new.get("source") or "entity_model"))
    return {"entity_id": eid, "old_entry_id": old_id,
            "new_entry_id": new["entry_id"],
            "superseded": dict(old), "new_entry": dict(new)}


def fold_entry_into(state, entity_id: str, *, entry_id: str, into_entry_id: str,
                    round: int = 0, source: str = "") -> dict:
    """把一条已存在条目折进另一条既有条目（被折的失效、被折进的保持有效）。

    事实关系判定的**程序执行**面：
      · relation=same   → 新条目折进旧条目（active 集不增 = 「不加新条目」）；
      · relation=update → 旧条目折进新条目（旧失效、新仍是活事实）。

    与 `supersede_entry` 的差别只有一处：本函数**不新建条目**——被取代者与
    取代者都是已经落在表里的两条，故一次 `set_data` 内只改被折条目的
    `valid_to` / `superseded_by`，不产生第三条。

    校验（不通过抛 ValueError、不落库、不改任何条目）：
      · 实体已注册；两条 entry_id 都存在且互不相同；被折条目仍 active；
      · 折进目标仍 active（不把活条目折进已失效条目）；
      · `round` 必须 > 0（schema 里 `valid_to=0` 表示未失效，用 0 折会让它仍然有效）。
    `source` 只用于 StateStore 写入归属（owner 审计），不落进条目字段。

    返回 `{entity_id, folded_entry_id, kept_entry_id, folded, kept}`（落库后的副本）。
    """
    ensure_types(state)
    eid = str(entity_id or "").strip()
    if not eid:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(eid) is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")
    fold_id = str(entry_id or "").strip()
    into_id = str(into_entry_id or "").strip()
    if not fold_id or not into_id:
        raise ValueError("entry_id / into_entry_id 不能为空")
    if fold_id == into_id:
        raise ValueError("不能把条目折进自己")
    round_no = int(round or 0)
    if round_no <= 0:
        raise ValueError("折进轮次必须 > 0（valid_to=0 在 schema 里表示未失效）")

    data = state.get_data(ENTRY_TYPE, eid, {}) or {}
    entries = [dict(e) for e in (data.get("entries") or [])]
    i = next((n for n, e in enumerate(entries)
              if str(e.get("entry_id") or "") == fold_id), None)
    j = next((n for n, e in enumerate(entries)
              if str(e.get("entry_id") or "") == into_id), None)
    if i is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 没有条目 '{fold_id}'")
    if j is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 没有条目 '{into_id}'")
    if not _entry_is_active(entries[i]):
        raise ValueError(
            f"不覆盖：条目 '{fold_id}' 已失效（valid_to={entries[i].get('valid_to')}，"
            f"superseded_by='{entries[i].get('superseded_by')}'）")
    if not _entry_is_active(entries[j]):
        raise ValueError(f"折进目标 '{into_id}' 已失效，不能作为取代者")

    entries[i]["valid_to"] = round_no
    entries[i]["superseded_by"] = into_id
    state.set_data(ENTRY_TYPE, eid, {"entries": entries},
                   source=str(source or "entity_model"))
    return {"entity_id": eid, "folded_entry_id": fold_id,
            "kept_entry_id": into_id,
            "folded": dict(entries[i]), "kept": dict(entries[j])}


# ---- 读面失败位（只读诊断）-----------------------------------------
# 读函数返回结构不变（消费面零改动）；失败计数进调用方给的 failures dict，
# 同时留一份「最近一次」模块位供诊断/验收读取（读面失败不再无声）。
_LAST_READ_FAILURES: dict = {}


def _note_read_failure(failures, key: str, n: int = 1) -> None:
    try:
        if isinstance(failures, dict):
            failures[key] = int(failures.get(key) or 0) + int(n)
        _LAST_READ_FAILURES[key] = int(_LAST_READ_FAILURES.get(key) or 0) + int(n)
    except Exception:      # noqa: BLE001 - 观测面失败不影响读
        pass


def last_read_failures() -> dict:
    """最近累计的读面失败计数（诊断/验收用；不参与任何判定）。"""
    return dict(_LAST_READ_FAILURES)


def list_entries(state, entity_id: str, active_only: bool = False,
                 failures: dict | None = None) -> list[dict]:
    """读实体条目（追加序）；未注册实体 / 无条目 → []，不抛异常。

    ``active_only=True``：只返回**仍然有效**的条目（``valid_to <= 0`` 且
    ``superseded_by`` 为空）；缺省 False = 全量（含失效条目，供审计/回看）。
    失效条目不删除，故全量与快照视图永远能看到旧事实。
    返回副本：调用方改返回值不会污染状态库（唯一写入路径仍是 add_entry /
    supersede_entry）。

    逐行 try——单行坏档不再废掉整表别名；
    失败计数写 ``failures["entry_row_failed"]``（并留在模块位）。
    """
    ensure_types(state)
    try:
        data = state.get_data(ENTRY_TYPE, str(entity_id or ""), {}) or {}
    except Exception:      # noqa: BLE001 - 坏档按无条目（失败位留痕）
        _note_read_failure(failures, "entry_rows_bad")
        return []
    raw_rows = data.get("entries") if isinstance(data, dict) else []
    if not isinstance(raw_rows, (list, tuple)):
        _note_read_failure(failures, "entry_rows_bad")
        return []
    rows: list[dict] = []
    bad = 0
    for e in raw_rows:
        try:
            rows.append(dict(e))
        except Exception:      # noqa: BLE001 - 单行坏不废整表
            bad += 1
    if bad:
        _note_read_failure(failures, "entry_row_failed", bad)
    if active_only:
        rows = [e for e in rows if _entry_is_active(e)]
    return rows


# ============================================================
# 伤痕/残留（entity_residue）
# ============================================================
def _next_residue_id(entity_id: str, residues: list[dict]) -> str:
    """按已有伤痕生成不重复的 residue_id（扫描而非仅数长度）。"""
    n = len(residues) + 1
    seen = {str(r.get("residue_id") or "") for r in residues}
    while f"{entity_id}_r{n}" in seen:
        n += 1
    return f"{entity_id}_r{n}"


def _residue_is_active(row: dict) -> bool:
    """伤痕是否仍有效：``valid_to <= 0``（旧档缺字段 → active）。"""
    try:
        valid_to = int((row or {}).get("valid_to") or 0)
    except (TypeError, ValueError):
        valid_to = 0                 # 坏档容错：认不出失效轮次 → 按仍有效
    return valid_to <= 0


def _validate_residue_kind(kind: str) -> str:
    """校验伤痕类型枚举（只校验标签合法，不判内容）。"""
    kind = str(kind or "")
    if kind not in RESIDUE_KINDS:
        raise ValueError(f"未知伤痕类型 '{kind}'（合法：{list(RESIDUE_KINDS)}）")
    return kind


def _residue_round(value: Any) -> int:
    """轮次字段转 int（显式写入面；坏值直接拒，不猜）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"轮次字段必须是整数：{value!r}") from None


def add_residue(state, entity_id: str, content: str, kind: str,
                from_entry: str = "", valid_from: int = 0,
                valid_to: int = 0, source: str = "entity_model") -> dict:
    """给实体显式追加一条伤痕/残留，返回落库后的伤痕副本。

    规则：
      · 独立状态类型 entity_residue，**不塞进 entity_entry**；旧条目继续
        historical，伤痕自己 active（valid_to=0）；
      · 只由本函数显式写入，程序**不自动推断、不从失效条目自动生成**；
      · content 是伤痕本身（如「左腿旧伤，阴雨天会疼」），kind 取
        physical/psychological/social/world；from_entry 为来源旧条目 id
        （="" 表示调用方不标来源）。

    校验（不通过抛 ValueError、不落库）：
      · entity_id 必须已注册；
      · kind 必须在 RESIDUE_KINDS 内；
      · from_entry 非空时必须能在该实体（含已失效）条目里找到——不引用
        不存在的旧条目（引用自洽，不静默容错）。

    返回字段（七字段）：residue_id / entity_id / from_entry /
    content / kind / valid_from / valid_to。
    """
    ensure_types(state)
    eid = str(entity_id or "").strip()
    if not eid:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(eid) is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")
    kind = _validate_residue_kind(kind)

    source_entry = str(from_entry or "").strip()
    if source_entry:
        entry_data = state.get_data(ENTRY_TYPE, eid, {}) or {}
        known_ids = {str(e.get("entry_id") or "")
                     for e in (entry_data.get("entries") or [])}
        if source_entry not in known_ids:
            raise ValueError(
                f"引用冲突：实体 '{eid}' 没有来源条目 '{source_entry}'")

    data = state.get_data(RESIDUE_TYPE, eid, {}) or {}
    residues = [dict(r) for r in (data.get("residues") or [])]
    residue = {
        "residue_id": _next_residue_id(eid, residues),
        "entity_id": eid,
        "from_entry": source_entry,
        "content": str(content or ""),
        "kind": kind,
        "valid_from": _residue_round(valid_from),
        "valid_to": _residue_round(valid_to),
    }
    residues.append(residue)
    state.set_data(RESIDUE_TYPE, eid, {"residues": residues},
                   source=source or "entity_model")
    return dict(residue)


def list_residues(state, entity_id: str, active_only: bool = True) -> list[dict]:
    """读实体伤痕（追加序）；未注册实体 / 无伤痕 / 坏档 → []，不抛异常。

    ``active_only=True``（缺省）：只返回仍有效的伤痕
    （``valid_to <= 0``）；``False`` = 全量（含已失效伤痕，供审计/回看）。
    失效伤痕不删除；返回副本，调用方改返回值不会污染状态库。
    """
    ensure_types(state)
    data = state.get_data(RESIDUE_TYPE, str(entity_id or ""), {}) or {}
    rows = [dict(r) for r in (data.get("residues") or [])]
    if active_only:
        rows = [r for r in rows if _residue_is_active(r)]
    return rows


# ============================================================
# 卡（entity_card）
# ============================================================
def _normalize_card(card_id: str, raw: dict, existing: dict | None = None) -> dict:
    """合并 + 归一化一张卡（只保留 task schema 内字段），非法值抛 ValueError。"""
    merged: dict[str, Any] = dict(existing or {})
    merged.update({k: v for k, v in (raw or {}).items() if k in _CARD_FIELDS})
    # card_id 以 key 为准；raw 里给了同一值不冲突，给了别的值也不改 key。
    merged["card_id"] = card_id

    card_type = merged.get("card_type") or "role"
    if card_type not in CARD_TYPES:
        raise ValueError(f"未知卡类型 '{card_type}'（合法：{list(CARD_TYPES)}）")
    scope = merged.get("scope") or "archetype"
    if scope not in CARD_SCOPES:
        raise ValueError(f"未知卡作用域 '{scope}'（合法：{list(CARD_SCOPES)}）")

    raw_ids = merged.get("entity_ids") or []
    if not isinstance(raw_ids, (list, tuple)):
        raise ValueError("entity_ids 必须是列表")
    entity_ids: list[str] = []
    for x in raw_ids:
        x = str(x or "").strip()
        if x and x not in entity_ids:
            entity_ids.append(x)
    if scope == "unique" and len(entity_ids) > 1:
        raise ValueError(
            f"唯一卡 '{card_id}' 只能绑一个实体（当前 entity_ids={entity_ids}）")

    out = {
        "card_id": card_id,
        "card_type": card_type,
        "scope": scope,
        "role": merged.get("role", ""),
        "tone": merged.get("tone", ""),
        "speech": merged.get("speech", ""),
        "sensory": merged.get("sensory", ""),
        "constraints": merged.get("constraints", []),
        "entity_ids": entity_ids,
    }
    if isinstance(out["constraints"], list):
        out["constraints"] = list(out["constraints"])
    return out


def _copy_card(card: dict) -> dict:
    """返回卡副本（entity_ids / constraints 列表深一层拷贝，防外部就地改）。"""
    out = dict(card)
    if isinstance(out.get("entity_ids"), list):
        out["entity_ids"] = list(out["entity_ids"])
    if isinstance(out.get("constraints"), list):
        out["constraints"] = list(out["constraints"])
    return out


def upsert_card(state, card: dict) -> dict:
    """新增/更新一张卡，返回落库后的卡副本。

    · 更新语义 = 合并：未提供的字段保留原值；schema 外字段不落库（卡只存呈现
      约束，事实字段不会被顺手写进卡）。
    · 引用校验：entity_ids 里的实体必须已注册（世界自洽性）。
    · 唯一卡校验：scope=unique 时 entity_ids 至多一个（含本次合并后的结果）。
    """
    ensure_types(state)
    if not isinstance(card, dict):
        raise ValueError("card 必须是 dict")
    card_id = str(card.get("card_id") or "").strip()
    if not card_id:
        raise ValueError("card_id 不能为空")

    existing = state.get_data(CARD_TYPE, card_id, {}) or {}
    normalized = _normalize_card(card_id, card, existing)
    for eid in normalized["entity_ids"]:
        if state.get_entity(eid) is None:
            raise ValueError(f"引用冲突：卡 '{card_id}' 绑定的实体 '{eid}' 未注册")

    state.set_data(CARD_TYPE, card_id, normalized, source="entity_model")
    return _copy_card(normalized)


def bind_card(state, entity_id: str, card_id: str) -> dict:
    """把实体绑到卡上（多对多；重复绑定幂等），返回落库后的卡副本。

    唯一卡（scope=unique）已绑过别的实体 → ValueError，不改变原绑定。
    """
    ensure_types(state)
    entity_id = str(entity_id or "").strip()
    card_id = str(card_id or "").strip()
    if not entity_id:
        raise ValueError("entity_id 不能为空")
    if not card_id:
        raise ValueError("card_id 不能为空")
    if state.get_entity(entity_id) is None:
        raise ValueError(f"引用冲突：实体 '{entity_id}' 未注册")

    card = state.get_data(CARD_TYPE, card_id, {}) or {}
    if not card:
        raise ValueError(f"引用冲突：卡 '{card_id}' 未登记")
    normalized = _normalize_card(card_id, card, card)   # 归一化并校验唯一卡上限
    entity_ids = list(normalized.get("entity_ids") or [])
    if entity_id in entity_ids:
        return _copy_card(normalized)                   # 幂等：已绑定不重复写
    if normalized["scope"] == "unique" and entity_ids:
        raise ValueError(
            f"唯一卡 '{card_id}' 已绑定实体 '{entity_ids[0]}'，不能再绑 '{entity_id}'")
    entity_ids.append(entity_id)
    normalized["entity_ids"] = entity_ids
    state.set_data(CARD_TYPE, card_id, normalized, source="entity_model")
    return _copy_card(normalized)


def get_cards(state, entity_id: str) -> list[dict]:
    """按实体反查其绑定的全部卡（按 card_id 排序）；实体未注册 / 无卡 → []。"""
    ensure_types(state)
    eid = str(entity_id or "").strip()
    if not eid:
        return []
    typed = state.snapshot().get("typed_data", {}) or {}
    cards = typed.get(CARD_TYPE, {}) or {}
    out = [dict(c) for c in cards.values()
           if eid in (c.get("entity_ids") or [])]
    out.sort(key=lambda c: str(c.get("card_id") or ""))
    return out


# ============================================================
# 场景坐标（placement）
# ============================================================
# 设计依据
# · 分工原则：程序管客观是否——本组只做坐标 schema、引用校验与读写；
#   "谁重要 / 谁挂在谁身上 / 在哪个位置"由 AI 在扫描/调用侧判断，程序不生成剧情。
# · AI 判断权保留：importance/parent/slot 都是 AI 给出的标注，程序只校验引用
#   （父实体存在、场景是 place）并落库；不认识/没给就保持原值，不替 AI 补判断。
# · 剃刀原理：本组只建 4 个字段 + set/list/resolve 三个查询面；不做数值坐标、
#   不做多场景地图、不改 UI/生成。
# · 开关法：placement 挂在实体 data 上，不注册新状态类型；不注入、不注册工具；
#   不写叙事。旧档没有 placement → 读回缺省，行为回到加本组之前。
# 坐标身份键（identity_key）守同一套设计依据：
# · 分工原则：coord 是客观位置、identity_key 是客观身份，两者都由程序拼；
#   「该挂哪个实体」由 AI 在扫描/调用侧决定，程序只做精确命中，不猜剧情。
# · AI 判断权保留：同 coord 多实体时 resolve_coord 返回候选列表，**不预选首个**，
#   不替 AI 决定指代；候选交给调用方（query 全列 / AI 后续指明）。
# · 剃刀原理：只加一个派生字段 + 一个解析口；不建坐标索引表、不改槽位/事件链/UI。
# · 开关法：旧档缺 identity_key 一律读面动态派生（coord#entity_id），无需迁移；
#   关回旧逻辑 = 删本组派生，行为回到「coord 唯一才认」。
# · 有序度：坏档/缺键/coord 为空 → 身份键为空，不抛异常、不补造身份。
IMPORTANCE_LEVELS = ("major", "minor", "ambient")
PLACEMENT_DEFAULT_IMPORTANCE = "minor"
# void=无主。本切片只用 holder；其余值先入枚举供后续 drop/give/container 复用，
# 不建第二套字段（剃刀：坐标表不另建 owner 表）。
OWNER_KINDS = ("scene", "holder", "container", "void")
MAX_SLOT_CHARS = 60


def _as_str(value: Any) -> str:
    """坐标字段一律字符串：None/数字/外部脏值都安全转文本并去两端空白。"""
    return str(value if value is not None else "").strip()


def normalize_placement(raw: Any, entity_id: str = "") -> dict:
    """把外部读到的 placement 归一成
    ``{importance, scene_id, parent_id, coord, identity_key}``；
    存了归属（owner_kind/owner_id 非空）时**再加**这两个键。

    只做类型/枚举容错（坏档当缺省），不推断剧情；importance 非法 → minor。
    owner_kind/owner_id 只在存档本来就有（非空）时补进返回物——旧档没有这两个键，
    读面返回的键集合与加归属之前逐字相同（旧消费者/旧断言不受影响）。
    owner_kind 非法值原样保留（不猜、不降级成别的归属；判不合法是写面的事）。
    identity_key：
      · 传了 entity_id → 按当前 coord 现算 ``coord#entity_id``（旧档无该键时
        「动态补」，coord 变化也不会留下旧键）；
      · 没传 entity_id（不知道实体归属的泛读）→ 保留存档原值。
    """
    data = _as_dict(raw)
    importance = _as_str(data.get("importance"))
    if importance not in IMPORTANCE_LEVELS:
        importance = PLACEMENT_DEFAULT_IMPORTANCE
    coord = _as_str(data.get("coord"))
    eid = _as_str(entity_id)
    identity_key = (compose_identity_key(coord, eid) if eid
                    else _as_str(data.get("identity_key")))
    out = {
        "importance": importance,
        "scene_id": _as_str(data.get("scene_id")),
        "parent_id": _as_str(data.get("parent_id")),
        "coord": coord,
        "identity_key": identity_key,
    }
    owner_kind = _as_str(data.get("owner_kind"))
    owner_id = _as_str(data.get("owner_id"))
    if owner_kind or owner_id:
        out["owner_kind"] = owner_kind
        out["owner_id"] = owner_id
    return out


def compose_identity_key(coord: Any, entity_id: Any) -> str:
    """``coord#entity_id`` → 坐标身份键；任一段为空则返回 ""（无坐标即无坐标身份）。

    coord 表语义位置（同槽可多实体），identity_key 表
    「这是哪一个实体」。只拼字符串，不校验引用、不做近义/别名归并。
    """
    c = _as_str(coord)
    e = _as_str(entity_id)
    return f"{c}#{e}" if c and e else ""


def split_identity_key(ref: Any) -> tuple[str, str]:
    """拆 ``coord#entity_id`` → ``(coord, entity_id)``；不是身份键 → ``("", "")``。

    entity_id 由引擎按「前缀_序号」生成、不含 ``#``；coord 的 slot 段是 AI 给的
    自由文本，理论上可能含 ``#``，故**按最后一个 # 切分**以保住 coord 完整性。
    空坐标段 / 空实体段一律不认（不猜半截键）。
    """
    text = _as_str(ref)
    if "#" not in text:
        return "", ""
    coord, eid = text.rsplit("#", 1)
    coord, eid = _as_str(coord), _as_str(eid)
    if not coord or not eid:
        return "", ""
    return coord, eid


def compose_coord(scene_id: str = "", parent_id: str = "", slot: str = "") -> str:
    """按坐标口径拼 ``scene/parent/slot``；尾部空段省略（无位置含义）。

    只拼字符串，不校验引用（校验在 set_placement）。例：
    ``("place_1", "npc_3", "桌上") -> "place_1/npc_3/桌上"``；
    ``("place_1", "", "") -> "place_1"``。
    """
    parts = [_as_str(scene_id), _as_str(parent_id), _as_str(slot)]
    while len(parts) > 1 and not parts[-1]:
        parts.pop()
    if len(parts) == 3 and not parts[1]:
        parts = [parts[0], parts[2]]      # 无父有 slot：place/slot（不写双斜杠空段）
    return "/".join(parts)


def _slot_from_stored(coord: str, scene_id: str, parent_id: str) -> str:
    """从已存 coord 里取回 slot（仅当 scene/parent 前缀一致时）；否则空。"""
    parts = _as_str(coord).split("/")
    if len(parts) == 3 and parts[0] == scene_id and parts[1] == parent_id:
        return parts[2][:MAX_SLOT_CHARS]
    if len(parts) == 2 and not parent_id and parts[0] == scene_id:
        return parts[1][:MAX_SLOT_CHARS]
    return ""


def get_placement(state, entity_id: str) -> dict:
    """读实体坐标（缺省归一）；实体不存在 / 坏档 → 缺省坐标，不抛异常。

    identity_key 在这里按 coord#entity_id 现算，
    旧档没有该键时读面自动补上（不写回，唯一写入路径仍是 set_placement）。
    """
    eid = _as_str(entity_id)
    if not eid:
        return normalize_placement(None)
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按缺省
        ent = None
    if not isinstance(ent, dict):
        return normalize_placement(None)
    return normalize_placement(_as_dict(ent.get("data")).get("placement"), eid)


def set_placement(state, entity_id: str, *, importance: str | None = None,
                  scene_id: str | None = None, parent_id: str | None = None,
                  slot: str | None = None, owner_kind: str | None = None,
                  owner_id: str | None = None) -> dict:
    """写实体坐标（合并语义：None=保持原值，""=清空），返回落库后的坐标副本。

    校验（不通过抛 ValueError、不落库）：
      · entity_id 必须已注册；
      · importance 必须 major/minor/ambient；
      · scene_id 非空时必须是已注册的 place 实体；
      · parent_id 非空时必须是已注册实体；
      · ambient 必须有 parent_id；
      · owner_kind 给了就必须是 scene/holder/container/void；
        且非 void 时必须给非空 owner_id。
    scene_id 为空但给了 parent_id 时，从父实体继承场景（父自身是 place → 父 id，
    否则取父的 scene_id）——这是「ambient 挂父」落到坐标上的唯一推导，不猜剧情。
    落库坐标含 ``identity_key = coord#entity_id``；
    旧档坐标未变但缺该键时，本次写入顺手补齐（读面本身也会动态派生）。

      · ``owner_kind`` / ``owner_id`` 都可选，合并语义同其余字段（None=保持原值，
        ""=清空）；**旧调用不传 → 落库 dict 不多出任何键，行为逐字不变**；
      · ``owner_kind="holder"`` 时 scene_id 不作归属：本次写入强制把场景坐标清空
        （不继承、不落库），父/槽仍按合并语义——持有是「随身」，不是「在场」；
      · 只判归属形状（枚举 + 非空 owner_id），不查 owner_id 是否已注册（归属对象
        是否存在由调用方在同一事务里保证；本切片只接 PC 持有）。
    依据：分工原则（归属/坐标一致由程序在唯一写点维护，不替 AI 叙事）、
    有序度（不保留「已持有却仍在场景」的两套归属）、剃刀（不加 owner 表/开关，
    owner 就落在既有 placement 上）、开关法（不传 owner_* = 旧行为）。

  父子同址：
      · 父实体为 item 且子实体为 item 时，子 item 的 scene 对齐父件当前场景
        （调用方显式给的跨址 scene 也收口；父件本身不因此被改动）；
      · 父 item 换场景时，直接子 item 经本写面级联同步，子件再触发其下级
        （多级）；旧坏档父子环由祖先链检查截断，不无限递归；
      · 子件是 holder 归属时保持空场景（唯一所属不被级联破坏）；
        父件受持（scene 为空）时子件跟随为空场景，不复制 holder 所有权；
      · 只处理父/子均为 item 的情形，不处理 place 父子；既有跨址旧数据不自动
        迁移，只有本写面被调用（新写入/移动）时才生效；
      · parent/owner/slot/importance/coord/identity_key 沿用合并语义：
        对齐/级联只改 scene 段，slot 从原坐标框取回，owner 原样保留。
    依据：分工原则（父子同址由唯一写面维护，程序不改写剧情/归属）、有序度
    （坏档环不放大、旧数据不自动清理）、剃刀（只改既有 set_placement，不新建
    平行写面/开关）、开关法（非 item 父子/旧调用逐字不变）、逻辑锚（ 两例）。
    """
    eid = _as_str(entity_id)
    if not eid:
        raise ValueError("entity_id 不能为空")
    ent = state.get_entity(eid)
    if ent is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")

    cur = get_placement(state, eid)
    imp = cur["importance"] if importance is None else _as_str(importance)
    if imp not in IMPORTANCE_LEVELS:
        raise ValueError(f"未知重要度 '{imp}'（合法：{list(IMPORTANCE_LEVELS)}）")
    # 归属（合并语义）：不给 = 保持原值；显式给 = 覆盖（""=清空）。
    ok = _as_str(cur.get("owner_kind")) if owner_kind is None else _as_str(owner_kind)
    if owner_kind is not None and ok not in OWNER_KINDS:
        raise ValueError(f"未知 owner_kind '{ok}'（合法：{list(OWNER_KINDS)}）")
    oid = _as_str(cur.get("owner_id")) if owner_id is None else _as_str(owner_id)
    if ok and ok != "void" and not oid:
        raise ValueError(f"owner_kind='{ok}' 必须给 owner_id（归属对象不能为空）")
    holder_owned = (ok == "holder")
    scene = cur["scene_id"] if scene_id is None else _as_str(scene_id)
    if holder_owned:
        scene = ""                       # 唯一所属：持有者拥有，场景不再算归属
    elif scene_id is not None and scene:
        # 显式给的场景即使会被父 item 对齐覆盖，也先按旧口径校验引用（不静默吞非法值）
        sent = state.get_entity(scene)
        if sent is None:
            raise ValueError(f"引用冲突：场景 '{scene}' 未注册")
        if str(sent.get("type") or "") != "place":
            raise ValueError(f"引用冲突：场景 '{scene}' 不是 place 实体")
    parent = cur["parent_id"] if parent_id is None else _as_str(parent_id)
    # slot 从已存 coord 自己的 scene/parent 框取回：合并语义下 slot=None 是
    # 「保持原值」，换场景/父件对齐/级联时不得顺手丢槽位。
    old_slot = _slot_from_stored(cur["coord"], _as_str(cur.get("scene_id")),
                                 _as_str(cur.get("parent_id")))
    new_slot = (old_slot if slot is None else _as_str(slot))[:MAX_SLOT_CHARS]

    if parent:
        pent = state.get_entity(parent)
        if pent is None:
            raise ValueError(f"引用冲突：父实体 '{parent}' 未注册")
        parent_type = str(pent.get("type") or "")
        if (parent_type == "item"
                and str(ent.get("type") or "") == "item"
                and not holder_owned):
            # ：父件为 item → 子 item 场景对齐父件（显式跨址也收口）；
            # 不改父件、不处理 place 父子。
            scene = _as_str(get_placement(state, parent).get("scene_id"))
        elif not scene and not holder_owned:    # 持有：不从父再继承场景（唯一所属）
            ppl = get_placement(state, parent)
            scene = ppl["scene_id"] or (
                parent if parent_type == "place" else "")
    if scene:
        sent = state.get_entity(scene)
        if sent is None:
            raise ValueError(f"引用冲突：场景 '{scene}' 未注册")
        if str(sent.get("type") or "") != "place":
            raise ValueError(f"引用冲突：场景 '{scene}' 不是 place 实体")
    if imp == "ambient" and not parent:
        raise ValueError("ambient 必须有 parent_id（ambient 只挂父）")

    coord = compose_coord(scene, parent, new_slot)
    placement = {
        "importance": imp,
        "scene_id": scene,
        "parent_id": parent,
        "coord": coord,
        "identity_key": compose_identity_key(coord, eid),
    }
    if ok or oid:                       # 无归属 → 落库形态与旧版逐字相同
        placement["owner_kind"] = ok
        placement["owner_id"] = oid
    stored = _as_dict(ent.get("data")).get("placement")
    stored_key = _as_str(_as_dict(stored).get("identity_key"))
    if (isinstance(stored, dict)
            and normalize_placement(stored, eid) == placement
            and stored_key == placement["identity_key"]):
        return dict(placement)               # 幂等：坐标没变不重复写（少审计噪音）
    state.update_entity(eid, {"placement": placement}, source="entity_model")
    # ：父 item 换场景 → 直接子 item 级联同步（子件自己的写入再递归下级）
    if (str(ent.get("type") or "") == "item"
            and _as_str(scene) != _as_str(cur.get("scene_id"))):
        _cascade_item_child_scenes(state, eid, scene)
    return dict(placement)


def _parent_chain_contains(state, entity_id: str, target_id: str) -> bool:
    """沿 ``placement.parent_id`` 向上走，判断 ``target_id`` 是否在链上（含自身）。

    只读；遇旧坏档环用 visited 截断，不抛异常（环安全）。
    """
    target = _as_str(target_id)
    cur = _as_str(entity_id)
    if not target or not cur:
        return False
    seen: set[str] = set()
    while cur and cur not in seen:
        if cur == target:
            return True
        seen.add(cur)
        try:
            cur = _as_str(get_placement(state, cur).get("parent_id"))
        except Exception:      # noqa: BLE001 - 读不出父 → 链到此为止
            return False
    return False


def _cascade_item_child_scenes(state, parent_id: str,
                               scene_id: str) -> list[str]:
    """父 item 换场景后，把直接子 item 的 scene 同步到父场景。

    只经 ``set_placement`` 写面落库（不直接 update_entity）；只处理
    ``type=item`` 的子件，不处理 place 父子；子件自己的 scene 变化会再由
    ``set_placement`` 递归触发下级（多级）。旧坏档若形成父子环，本函数跳过
    「同时是父件祖先」的子件，避免无限递归。单子件失败只留痕、不阻断父件与
    其它子件（有序度：坏档不放大）。返回实际同步了 scene 的子件 id 列表。
    """
    pid = _as_str(parent_id)
    if not pid:
        return []
    target = _as_str(scene_id)
    touched: list[str] = []
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 枚举失败不阻断父写入
        return touched
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        cid = _as_str(ent.get("id"))
        if not cid or cid == pid:
            continue
        if _as_str(ent.get("type")) != "item":
            continue
        cpl = get_placement(state, cid)
        if _as_str(cpl.get("parent_id")) != pid:
            continue
        if _parent_chain_contains(state, pid, cid):
            continue                        # 环：子件是父件祖先 → 不递归
        before = _as_str(cpl.get("scene_id"))
        try:
            after = set_placement(state, cid, scene_id=target)
        except Exception as e:              # noqa: BLE001 - 单子件失败不阻断
            print(f"[entity_model] 留痕：父子同址级联失败 child={cid} "
                  f"parent={pid}（{type(e).__name__}: {e}）")
            continue
        if _as_str(after.get("scene_id")) != before:
            touched.append(cid)
    return touched


def restore_placement(state, entity_id: str, placement: Any,
                      source: str = "entity_model") -> dict:
    """按轮初快照恢复实体坐标（``scene_id / parent_id / coord``），返回恢复后副本。

    `placement_guard` 检出「场景瞬移」且开关打开（默认关）时调用——只恢复
    **客观坐标**，不改生成文本、不改 scene.active、不碰事件链/实体其它 data。
      · 三个坐标字段原样恢复（coord 不重拼、不归一掉段）；
      · importance 保持当前值（快照只记三字段，检测不判重要度）；
      · owner_kind/owner_id 不在快照 → 原样保留（恢复坐标不转移归属）；
      · 幂等：当前坐标与快照相同 → 不重复写（少审计噪音）。
    校验（不通过抛 ValueError、不落库）：实体已注册；快照 scene 非空时必须是
    已注册 place 实体；parent 非空时必须已注册（与 set_placement 同口径）。
    """
    eid = _as_str(entity_id)
    if not eid:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(eid) is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")
    raw = placement if isinstance(placement, dict) else {}
    scene = _as_str(raw.get("scene_id"))
    parent = _as_str(raw.get("parent_id"))
    coord = _as_str(raw.get("coord"))
    if scene:
        sent = state.get_entity(scene)
        if sent is None:
            raise ValueError(f"引用冲突：场景 '{scene}' 未注册")
        if str(sent.get("type") or "") != "place":
            raise ValueError(f"引用冲突：场景 '{scene}' 不是 place 实体")
    if parent:
        pent = state.get_entity(parent)
        if pent is None:
            raise ValueError(f"引用冲突：父实体 '{parent}' 未注册")

    cur = get_placement(state, eid)
    placement_out = {
        "importance": cur["importance"],
        "scene_id": scene,
        "parent_id": parent,
        "coord": coord,
        "identity_key": compose_identity_key(coord, eid),
    }
    # 归属不在快照里：恢复坐标不得顺手抹掉 owner（否则「已持有」会退回「场景物品」）。
    # 只搬运既有 owner 字段，不新增判断（唯一所属的写面仍是 set_placement）。
    owner_kind = _as_str(cur.get("owner_kind"))
    owner_id = _as_str(cur.get("owner_id"))
    if owner_kind or owner_id:
        placement_out["owner_kind"] = owner_kind
        placement_out["owner_id"] = owner_id
    if (cur["scene_id"] == scene and cur["parent_id"] == parent
            and cur["coord"] == coord):
        return dict(placement_out)       # 幂等：坐标已是轮初值
    state.update_entity(eid, {"placement": placement_out}, source=source)
    return dict(placement_out)


def list_scene_entities(state, scene_id: str) -> list[dict]:
    """列出坐标 scene_id 指向该场景的实体视图（含 major/minor/ambient）。

    元素 ``{entity_id, type, name, importance, scene_id, parent_id, coord,
    identity_key}``（identity_key 供调用方精确区同一 coord 下的实体；旧档动态补）；
    按 coord/entity_id 排序。空 scene_id / 无匹配 → []，不抛异常。
    """
    sid = _as_str(scene_id)
    if not sid:
        return []
    out: list[dict] = []
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        return out
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        eid = _as_str(ent.get("id"))
        if not eid:
            continue
        p = get_placement(state, eid)
        if p["scene_id"] != sid:
            continue
        core = _as_dict(_as_dict(ent.get("data")).get("core"))
        out.append({
            "entity_id": eid,
            "type": _as_str(ent.get("type")),
            "name": _as_str(core.get("name")),
            "importance": p["importance"],
            "scene_id": p["scene_id"],
            "parent_id": p["parent_id"],
            "coord": p["coord"],
            "identity_key": p["identity_key"],
        })
    out.sort(key=lambda r: (r["coord"], r["entity_id"]))
    return out


def list_aliases(state, entity_id: str,
                 failures: dict | None = None) -> list[str]:
    """读实体别名（core.aliases + entity_entry kind=alias 条目；去重，不含空）。

    供解析/检索按别名命中（全局别名面）。
    只读，不推断近义/同义；一个称呼是不是别名由 AI 在扫描侧指认。

    条目读改逐行（见 ``list_entries``）；
    本函数失败计数写 ``failures["alias_read_failed"]``（并留模块位），返回
    结构不变（仍是 ``list[str]``）。
    """
    out: list[str] = []
    failed = 0
    try:
        ent = state.get_entity(entity_id)
    except Exception:      # noqa: BLE001
        ent = None
        failed += 1
    core = _as_dict(_as_dict((ent or {}).get("data")).get("core"))
    raw = core.get("aliases")
    if isinstance(raw, (list, tuple)):
        out.extend(_as_str(a) for a in raw)
    sub: dict = {}
    try:
        for row in list_entries(state, entity_id, failures=sub):
            if row.get("kind") == "alias":
                out.append(_as_str(row.get("content")))
    except Exception:      # noqa: BLE001 - 条目读失败不影响名字解析
        failed += 1
    failed += int(sub.get("entry_row_failed") or 0)
    failed += int(sub.get("entry_rows_bad") or 0)
    if failed:
        _note_read_failure(failures, "alias_read_failed", failed)
    return [a for a in dict.fromkeys(out) if a]


# ============================================================
# 提及解析（写入覆盖）
# ============================================================
# 设计依据
# · 分工原则：程序管客观是否——本组只把叙事短语映射到**已登记实体名/别名**，
#   命中/未命中都是字面事实；短语在剧情里指谁仍是 AI 的判断，程序不接管。
# · AI 判断权保留：只做归一、精确名/别名、最长子串，不做近义归并、不做指代消解、
#   不替 AI 判断「这个词是不是指那个实体」；无命中返回 None（unresolved），不猜。
# · 剃刀原理：只新增一个只读解析口；不建索引表、不写状态、不新建实体、
#   不改槽位/场景/事件链结构。
# · 开关法：纯只读函数，不注册工具、不注入上下文、不挂钩子；不调用即零影响。
# · 有序度：空文本/坏档/无命中 → None，不抛异常；同长多命中由登记序裁决。
MENTION_MIN_SUBSTRING_CHARS = 2      # 子串命中下限：1 字名不参与子串（防「门/灯」误配）

# 称呼两端常带的引号/括号/句读（只剥两端；内部空白由 _MENTION_SPACE_RE 去掉）
_MENTION_TRIM_CHARS = ("「」『』“”\"'‘’《》〈〉()（）[]【】{}"
                       ",，.。;；:：!！?？、…—-–")
_MENTION_SPACE_RE = re.compile(r"\s+")


def _normalize_mention_text(text: Any) -> str:
    """提及归一：去全部空白（含全角空格）+ 剥两端引号/括号/句读。

    只做「同一个称呼的书写差异」归一，不做近义归并（近义/别名指认是 AI 的职责）。
    span 与匹配位置都以**归一后文本**为坐标系（去空白会改变下标，故调用方按
    ``span`` 切 ``_normalize_mention_text`` 的结果，而不是切原始字符串）。
    """
    s = _as_str(text)
    if not s:
        return ""
    s = _MENTION_SPACE_RE.sub("", s)
    return s.strip(_MENTION_TRIM_CHARS).strip()


def _mention_candidates(state) -> list[tuple[str, str, str, int]]:
    """读已登记实体名/别名 → ``[(归一称呼, entity_id, "name"|"alias", 登记序)]``。

    · 只读 state（list_entities 保登记序 + list_aliases 单源）；
    · 同一实体同名/同别名去重；名字先于别名（与 entity_scan._build_index 同口径）；
    · 读不到/坏档 → []（有序度：只读防呆，不为读失败制造新故障）。
    """
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[tuple[str, str, str, int]] = []
    for order, ent in enumerate(entities or []):
        if not isinstance(ent, dict):
            continue
        eid = _as_str(ent.get("id"))
        if not eid:
            continue
        core = _as_dict(_as_dict(ent.get("data")).get("core"))
        name = _normalize_mention_text(core.get("name"))
        seen: set[str] = set()
        if name:
            out.append((name, eid, "name", order))
            seen.add(name)
        try:
            aliases = list_aliases(state, eid)
        except Exception:      # noqa: BLE001 - 别名读失败不影响名字匹配
            aliases = []
        for alias in aliases:
            text = _normalize_mention_text(alias)
            if text and text not in seen:
                out.append((text, eid, "alias", order))
                seen.add(text)
    return out


def resolve_mention(state, text: str) -> dict | None:
    """把自由短语解析到已登记实体。

    规则：
      1. 归一空白/标点（``_normalize_mention_text``）；
      2. 精确名命中 → 该实体；名字未命中再试别名（名字硬于别名，同 _build_index）；
      3. 否则在已登记名/别名里找**最长子串**命中（≥ ``MENTION_MIN_SUBSTRING_CHARS`` 字）；
      4. 多命中取最长；同长取先登记（同一实体内名字先于别名）；
      5. 无命中 → None（unresolved；调用方落空串，不猜、不新建实体）。

    返回 ``{entity_id, span, matched, matched_by}``：
      · span      —— ``[start, end)``，坐标系是归一后文本；
      · matched   —— 实际命中的登记称呼（精确命中即整段文本）；
      · matched_by —— ``"name"`` / ``"alias"``。

    只读：不写 state、不建实体；state 坏档/空文本 → None。1 字名只在**精确**命中
    时返回，不参与子串匹配（防「门 / 灯 / 纸」这类短名误配长短语）。
    """
    norm = _normalize_mention_text(text)
    if not norm:
        return None
    candidates = _mention_candidates(state)
    if not candidates:
        return None

    def _hit(eid: str, matched: str, kind: str, start: int) -> dict:
        return {"entity_id": eid, "span": [start, start + len(matched)],
                "matched": matched, "matched_by": kind}

    # ② 精确名（先）→ 精确别名
    for cand, eid, kind, _order in candidates:
        if kind == "name" and cand == norm:
            return _hit(eid, cand, kind, 0)
    for cand, eid, kind, _order in candidates:
        if kind == "alias" and cand == norm:
            return _hit(eid, cand, kind, 0)

    # ③④ 最长子串（≥2 字）；多命中取最长，同长取先登记
    best: tuple[tuple[int, int, int], str, str, str, int] | None = None
    for cand, eid, kind, order in candidates:
        if len(cand) < MENTION_MIN_SUBSTRING_CHARS:
            continue
        start = norm.find(cand)
        if start < 0:
            continue
        key = (len(cand), -order, 0 if kind == "name" else 1)
        if best is None or key > best[0]:
            best = (key, cand, eid, kind, start)
    if best is None:
        return None
    _key, cand, eid, kind, start = best
    return _hit(eid, cand, kind, start)


def resolve_coord(state, ref: str) -> dict | list[dict] | None:
    """把外部引用解析成实体（先身份键，再坐标候选）。

    解析顺序：
      ⓪ **identity_key 精确**：ref 形如 ``coord#entity_id`` → 该实体；不猜。
      ① coord 精确 / 坐标片段（ref 是 coord 的后缀，如 ``npc_3/桌上``）：
         唯一命中 → 实体；**同一 coord 命中多个实体 → 返回候选列表**（按
         entity_id 排序，不返回桶内首个——不替 AI 决定指代）。
      ② 唯一 slot 匹配（ref 不含 `/`，且恰有一个实体的 coord 末段等于它）；
      ③ 全局精确名；
      ④ 全局别名（core.aliases + entity_entry kind=alias）。

    返回值：
      · 实体字典（dict，``state.get_entity`` 副本）——唯一命中；
      · 候选列表（list[dict]）——只给 coord 而多实体同 coord / 同后缀；
      · None——空引用 / 无匹配（不猜）。

    旧档没有 placement.identity_key 时由 get_placement 按 coord#entity_id 动态补，
    因此旧档实体同样能按身份键精确命中。
    """
    text = _as_str(ref)
    if not text:
        return None
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    ids = [_as_str(e.get("id")) for e in entities or [] if isinstance(e, dict)]
    coords: list[tuple[str, str]] = []
    for eid in ids:
        if not eid:
            continue
        placement = get_placement(state, eid)
        coord = placement["coord"]
        if coord:
            coords.append((coord, eid))

    def _one(eid: str) -> dict | None:
        ent = state.get_entity(eid)
        return ent if isinstance(ent, dict) else None

    def _many(hit_ids: list[str]) -> dict | list[dict] | None:
        """唯一命中 → 实体；多命中 → 候选列表（排序去重）；无命中 → None。"""
        hit_ids = sorted(set(hit_ids))
        if len(hit_ids) == 1:
            return _one(hit_ids[0])
        out = [e for e in (_one(eid) for eid in hit_ids) if e is not None]
        return out or None

    # ⓪ identity_key 精确（coord#entity_id；旧档由 get_placement 动态补）
    coord_part, eid_part = split_identity_key(text)
    if coord_part and eid_part:
        for coord, eid in coords:
            if eid == eid_part and coord == coord_part:
                return _one(eid)
    # ① coord 精确 / 后缀片段（多命中 → 候选，不取首个）
    exact = [eid for coord, eid in coords if coord == text]
    if exact:
        return _many(exact)
    if "/" in text:
        suffix = [eid for coord, eid in coords if coord.endswith("/" + text)]
        if suffix:
            return _many(suffix)
    # ② 唯一 slot（无歧义才认，避免「门口」这种通用位置误命中）
    if "/" not in text:
        hits = [eid for coord, eid in coords
                if coord.rsplit("/", 1)[-1] == text]
        if len(set(hits)) == 1:
            return _one(hits[0])
    # ③ 全局精确名（先到先得，与 state.find_entity_by_name 同口径）
    for eid in ids:
        ent = _one(eid)
        name = _as_str(_as_dict(_as_dict((ent or {}).get("data")).get("core")).get("name"))
        if name and name == text:
            return ent
    # ④ 全局别名
    for eid in ids:
        if text in list_aliases(state, eid):
            return _one(eid)
    return None


# ============================================================
# 槽位绑定（slot_binding）
# ============================================================
# 设计依据
# · 分工原则：AI 只提议槽位文本（叙事判断），程序只做"首次绑定 / 同槽换实体报冲突"
#   这一客观裁决——不猜近义、不自动重绑、不判该由谁占槽。
# · AI 判断权保留：冲突只记账不接管；原绑定保持原样，谁是真占槽者仍由 AI 在叙事里处理。
# · 剃刀原理：只建一张表 + bind/get/list_conflicts 三个读写面；不做 UI、不做自动重绑、
#   不做槽位别名归并。
# · 开关法：本组不注册工具、不注入上下文；唯一调用方是 entity_scan（ENTITY_SCAN_ENABLED
#   关态零调用、零写入），关掉即回到加本组之前。
# · 有序度：坏档/外部直写不抛异常——读面一律降级为"没有"，冲突由 consistency_check
#   提示灯报出，不在读路径修车。
def normalize_slot(slot: Any) -> str:
    """槽位文本归一：去两端空白 + 截断（与 placement.slot 同帽）。不做近义归并。"""
    return _as_str(slot)[:MAX_SLOT_CHARS]


def slot_id_for(slot: Any) -> str:
    """槽位文本 → 稳定 slot_id（``slot_<文本>``；空文本 → ""）。

    确定性派生：同一槽位文本在任意轮/任意进程得到同一 key（存档可续）。
    中文直接进 key——存档 JSON 用 ensure_ascii=False，可读可查。
    """
    text = normalize_slot(slot)
    return f"slot_{text}" if text else ""


def _slot_conflict_key(slot_id: str, entity_id: str) -> str:
    """冲突记录 key：``<slot_id>#<entity_id>``（同槽同实体只留一条，不刷屏）。"""
    return f"{slot_id}#{entity_id}"


def _slot_record(slot_id: str, slot: str, entity_id: str, round_no: int,
                 evidence: str, status: str) -> dict:
    """按槽位 schema 造一条槽位记录（六字段，不多不少）。"""
    return {
        "slot_id": slot_id,
        "slot": slot,
        "entity_id": entity_id,
        "round": int(round_no or 0),
        "evidence": str(evidence or ""),
        "status": status,
    }


def bind_slot(state, entity_id: str, slot: str, round_no: int = 0,
              evidence: str = "", source: str = "entity_model") -> dict:
    """程序裁决一次槽位提议，返回 ``{action, slot_id, record, bound_entity_id?}``。

    action：
      · ``none``     —— 无槽位文本（无 slot 不绑；空文本不落库）；
      · ``bound``    —— 该槽首次绑定到 entity_id（status=bound）；
      · ``same``     —— 该槽已绑同一实体（幂等：原记录的 round/evidence 不动）；
      · ``conflict`` —— 该槽已绑**别的**实体：另写 status=conflict 的冲突记录，
                        **原绑定记录一字不改**。
    校验不通过抛 ValueError（不落库）：entity_id 必填且必须已注册。
    """
    ensure_types(state)
    eid = _as_str(entity_id)
    if not eid:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(eid) is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")
    text = normalize_slot(slot)
    if not text:
        return {"action": "none", "slot_id": "", "record": None}
    sid = slot_id_for(text)
    r = int(round_no or 0)
    ev = str(evidence or "")

    cur = state.get_data(SLOT_TYPE, sid, None)
    if not isinstance(cur, dict) or not cur:
        rec = _slot_record(sid, text, eid, r, ev, "bound")
        state.set_data(SLOT_TYPE, sid, rec, source=source)
        return {"action": "bound", "slot_id": sid, "record": dict(rec)}

    bound_eid = _as_str(cur.get("entity_id"))
    if bound_eid == eid:
        return {"action": "same", "slot_id": sid, "record": dict(cur)}
    if not bound_eid:      # 坏档容错：绑定记录在但实体字段空 → 视为未绑，补绑
        rec = _slot_record(sid, text, eid, r, ev, "bound")
        state.set_data(SLOT_TYPE, sid, rec, source=source)
        return {"action": "bound", "slot_id": sid, "record": dict(rec)}

    ckey = _slot_conflict_key(sid, eid)
    prev = state.get_data(SLOT_TYPE, ckey, None)
    rec = _slot_record(sid, text, eid, r, ev, "conflict")
    if not (isinstance(prev, dict) and prev == rec):
        state.set_data(SLOT_TYPE, ckey, rec, source=source)
    return {"action": "conflict", "slot_id": sid, "record": dict(rec),
            "bound_entity_id": bound_eid}


def get_slot_binding(state, slot_ref: str) -> dict | None:
    """读槽位绑定记录；slot_ref 可给 slot_id（``slot_X``）或槽位文本（``X``）。

    只返回**记录本身**（含 status=conflict 的冲突记录）；槽位不存在 / 坏档 → None。
    返回副本：调用方改返回值不会污染状态库（唯一写入路径仍是 bind_slot）。
    """
    ensure_types(state)
    ref = _as_str(slot_ref)
    if not ref:
        return None
    rec = state.get_data(SLOT_TYPE, ref, None)
    if isinstance(rec, dict) and rec:
        return dict(rec)
    sid = slot_id_for(ref)
    if sid and sid != ref:
        rec = state.get_data(SLOT_TYPE, sid, None)
        if isinstance(rec, dict) and rec:
            return dict(rec)
    return None


def list_slot_conflicts(state) -> list[dict]:
    """列出全部冲突记录（status=conflict；按 slot_id、entity_id 排序）。

    StateStore 无「枚举某类型全部 key」公开口，经公开只读 snapshot() 取表
    （与 get_cards 同款先例）；空表/坏档 → []，不抛异常。
    """
    ensure_types(state)
    try:
        typed = state.snapshot().get("typed_data", {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆：读不到当没有
        return []
    table = typed.get(SLOT_TYPE) or {}
    if not isinstance(table, dict):
        return []
    out = [dict(v) for v in table.values()
           if isinstance(v, dict) and v.get("status") == "conflict"]
    out.sort(key=lambda r: (str(r.get("slot_id") or ""), str(r.get("entity_id") or "")))
    return out


# ============================================================
# 只读视图
# ============================================================
# 设计依据
# · 分工原则：本组函数只把存档里已有的客观状态原样读出——不生成、不推断、
#   不兜底叙事；"这个实体是什么"仍由 AI 在调用侧决定。
# · 剃刀原理 / 开关法：纯函数，不碰 StateStore、不注册工具、不注入上下文；
#   不恢复引擎、不落档（本组无写入面，不影响实体唯一写入路径）。
# · 有序度：快照缺键/字段类型不合预期一律当"没有"，返回 None/[]，不抛异常
#   （旧档没有 entity_entry/entity_card 表时自然为空，不制造新故障）。
def _as_dict(value: Any) -> dict:
    """防御式取 dict：快照来自 JSON，字段类型不受本模块控制。"""
    return value if isinstance(value, dict) else {}


def _identity_view(entity: dict) -> dict:
    """实体登记身份（只取 core 的客观字段；不把 personality_seed 等内部分支外泄）。"""
    core = _as_dict(_as_dict(entity.get("data")).get("core"))
    return {
        "name": str(core.get("name") or ""),
        "brief": str(core.get("brief") or ""),
        "scene_only": bool(entity.get("scene_only", False)),
        "created_round": int(entity.get("created_round") or 0),
    }


def _entries_from_snapshot(snapshot: dict, entity_id: str) -> list[dict]:
    """取快照里该实体的**全部**条目副本（追加序，含已失效条目）；缺表/缺实体 → []。

    审计面：失效条目（valid_to>0 / superseded_by 非空）不删除、不隐藏，
    只读视图照样带出（是否只读有效由调用方决定，回忆契约走 active_only=True）。
    """
    entry_table = _as_dict(_as_dict(snapshot.get("typed_data")).get(ENTRY_TYPE))
    raw = _as_dict(entry_table.get(entity_id)).get("entries")
    if not isinstance(raw, (list, tuple)):
        return []
    return [dict(e) for e in raw if isinstance(e, dict)]


def _cards_from_snapshot(snapshot: dict, entity_id: str) -> list[dict]:
    """取快照里绑定了该实体的卡副本（按 card_id 排序，与 get_cards 同口径）。"""
    card_table = _as_dict(_as_dict(snapshot.get("typed_data")).get(CARD_TYPE))
    out = [dict(c) for c in card_table.values() if isinstance(c, dict)
           and entity_id in (c.get("entity_ids") or [])]
    out.sort(key=lambda c: str(c.get("card_id") or ""))
    return out


def _slots_from_snapshot(snapshot: dict, entity_id: str) -> list[dict]:
    """取快照里 entity_id 作为**占用方**的槽位记录（含 bound 与 conflict 尝试）。

    冲突记录里的 entity_id 是"试图占槽的实体"，故按 entity_id 反查天然把
    该实体的占槽尝试一并带出（status 区分是否被程序接受）；按 slot_id 排序。
    """
    slot_table = _as_dict(_as_dict(snapshot.get("typed_data")).get(SLOT_TYPE))
    out = [dict(rec) for rec in slot_table.values()
           if isinstance(rec, dict) and str(rec.get("entity_id") or "") == entity_id]
    out.sort(key=lambda r: str(r.get("slot_id") or ""))
    return out


def bundle_from_snapshot(snapshot: dict | None, entity_id: str) -> dict | None:
    """从存档快照组装某实体的只读视图；实体不存在 → None（不抛异常）。

    入参
    ----
    snapshot  : 存档 payload["state"]（= StateStore.snapshot() 的 JSON 落档形态），
                只读，不被修改；
    entity_id : 实体 ID（实体注册表的 key）。

    返回 ``{entity_id, type, identity, placement, entries, cards, slots}``：
      · type      = 注册实体类型（npc/item/place/...，快照原值）；
      · identity  = 登记身份 ``{name, brief, scene_only, created_round}``；
      · placement = 场景坐标 ``{importance, scene_id, parent_id, coord, identity_key}``
                    （旧档无 placement → 缺省坐标；identity_key 按
                    coord#entity_id 动态补，旧档无该键也能给出）；
      · entries   = entity_entry 表里该实体的**全部**条目（追加序，含 kind=identity；
                    含已失效条目——valid_to/superseded_by 原样带出，供审计）；
      · cards     = entity_card 表里 entity_ids 含该实体的卡（按 card_id 排序）；
      · slots     = slot_binding 表里该实体占用的槽位（
                    含 status=bound 的已绑定槽与 status=conflict 的尝试记录，
                    按 slot_id 排序；旧档无该表 → []）。

    空 entity_id / 快照非 dict / entities 表缺该 key / 该 key 值非 dict → None。
    条目、卡与槽位均为副本：调用方改返回值不会污染快照。
    """
    eid = str(entity_id or "").strip()
    snap = _as_dict(snapshot)
    entities = _as_dict(snap.get("entities"))
    if not eid:
        return None
    entity = entities.get(eid)
    if not isinstance(entity, dict):
        return None
    return {
        "entity_id": eid,
        "type": str(entity.get("type") or ""),
        "identity": _identity_view(entity),
        "placement": normalize_placement(
            _as_dict(entity.get("data")).get("placement"), eid),
        "entries": _entries_from_snapshot(snap, eid),
        "cards": _cards_from_snapshot(snap, eid),
        "slots": _slots_from_snapshot(snap, eid),
    }
