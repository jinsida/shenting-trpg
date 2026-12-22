# -*- coding: utf-8 -*-
"""地点到达录入 v1：entity_claim（PC + location + 到达证据）→ clock.now.place

本模块只管「PC 到达」这一类 claim 产生的地点行；其他位移与纯提及一律不写。

定位
----
地点行 ``clock.now.place`` 只由「KP 终稿里被抽成 claim 的、PC 的**到达**」产生：

    entity_claim 报告
    ∧ subject = PC
    ∧ attribute = location
    ∧ 到达证据（二选一）
        · movement_type ∈ {arrive, enter, return}（claim 里带了才认）；
        · 否则 quote 含到达动词（走进 / 走到 / 到达 / 回到 / 来到 / 进入 /
          站到 / 跨进 / 推门进 / 踏进 / 返回）
    ∧ quote 无否定 / 未完成（没到 / 没进去 / 半路 / 被拦 / 退回 …）
    → 目的地
        · value 解析为**已登记** place → 直接写；
        · 未登记且名字是**地点性名词**（非代词 / 部位 / 抽象 / 动作短语，
          长度 ≤ TUNABLE.fact_sheet.place_max_chars）→ 建 type=place
          （source=authority，quote=claim.quote）后写；每轮最多 1 个新建；
          建不出来 → 本轮不写。
    → 写 clock.now.place；scene.active 派生同步（见下）。

exit / depart / transit **不写**：movement_type 明确是 exit/depart/transit
时整条不算到达；没有 movement_type 时，quote 只含离开/出门/路上/经过等而
没有到达动词 → 也不满足到达证据 → 不写。纯提及/提问同理（无到达证据）。

「不写」是第一优先级：没有到达证据、有否定、目的地不是地点性名词、place 建
失败、旧报告、无 clock、写失败 → 一律静默跳过。宁可地点停旧，不误写。

到达动词与闸门
----------------
· 动词表只收**到达动词**（走进 / 走到 / 到达 / 回到 / 来到 / 进入 / 站到 / 跨进 /
  推门进 / 踏进 / 返回）；`离开` 不算到达——否则「离开七号仓库」会把地点写成
  被离开的地方。`movement_type` 是 AI 对位移的分类，比字面动词更明确：
  arrive / enter / return 认，exit / depart / transit 明确排除，其它值按
  「没带」处理、回落动词。有到达动词但句子是否定/未完成（没到 / 没进去 /
  半路 / 被拦 / 退回 …）→ 同样不写；目的地未登记时，只有名字通过地点性名词
  判定才建 place（带 quote/source，每轮最多 1 个，建失败不写）。trace 事件为
  `location_arrival` / `location_place_created`；报告带 created / arrival /
  dest_reason 等只读观测面。

取值顺序（本模块只要一条）
-------------------------
1. 读 ``entity_claim.last``；报告轮号必须等于本轮（旧报告不追认，
   ``stale_claim_report``）；
2. 从前往后扫 claim，**最后一条**同时满足「PC ∧ location ∧ 到达证据 ∧ 无
   否定」的 claim 为终态（同轮多次位移取最后一次；最后一次不合格时**不回落**
   到更早的 claim——那不一定是终态）；
3. 目的地：已登记 place → 名称；未登记 → 地点性名词判定 → 建 place；
   解析不到 / 名字不合格 / 建失败 → 不写；
4. 目标名 = place ``core.name``（截 TUNABLE.fact_sheet.place_max_chars，缺省
   16，与 gen__note_location 同帽）；与当前 ``clock.now.place`` 相同 → 不写
   （幂等；scene.active 也不动）；不同 → 写地点行，再同步 scene.active。

写入面
-------------------
· 只写 ``clock.now.place``（不写条目、不写事件、不写物品、不写坐标）；
· ``scene.active`` **派生**：地点行写成功后经 ``entity_scan.set_scene_active``
  同步（单写面不变；失败只 trace，不阻断）；
· 新建 place 是本模块唯一新增的实体写入：``type=place``、
  ``source=authority``、``data.origin`` 存 quote/round/claim_id，供审计复算；
· 不调 LLM（claim 已由 ``coc.entity_claim`` 在 pre_persist 2.1 抽好）、不解析
  叙事、不做指代消解、不判「这个位移是不是成功」——成功与否由 AI 在 claim 侧
  表达（失败位移不产 location claim，或 claim 值仍是旧地点），程序只做字面
  条件判断（宪法 · 分工原则 / AI 判断权保留）。

与其他来源的关系（``LOCATION_AUTHORITY_ENABLED=1``）
--------------------------------------------------
· ``location_sync``：整体停用（move_event / 输入地名 / scene.active 三条旧
  来源）——否则地点仍有第二个程序写入口；
· ``gen__note_location``：引擎装配时不再注册进 KP 工具菜单；运行中已注册的
  handler 首行 no-op（engine/game_loop._setup_core_tools）；
· ``scene.active``：由本模块派生（地点行是唯一真源，场景指针只是下游）；
  ``entity_scan`` 在 AUTHORITY=1 时不再因 place 提及写它（只记 scene_hold）。

接线（pre_persist 2.15）
-----------------------
``coc/default_services.build_stage_hooks()`` 装配
``("pre_persist", location_authority_hook, 2.15)``，紧跟 EntityClaim 2.1 之后、
地点行同步 / 事实写回 2.2 之前。开关 ``config.LOCATION_AUTHORITY_ENABLED``
缺省 **0**；关态钩子首行返回：零读取、零写入、零 trace（开关法：可禁用验证）。

宪法依据
--------------------------------------------------
· 分工原则 / 程序=物理支柱：程序只校验「这条 claim 是否符合到达形状」——
  subject 是 PC、属性是 location、quote 有到达证据且无否定、目的地是已登记
  place 或像地点名；不判「该不该发生 / 叙事合不合理 / 成功还是失败」。
· AI 判断权保留：程序不预判、不接管、不兜底——没有合格 claim 就不写；新建
  place 的名字**逐字取自 claim.value**（AI 的判断），程序不缩写、不改写、不
  从输入猜、不读 scene.active / note_location；名字不合格（代词/部位/抽象）
  就放弃，不替 AI 造地名。
· 第一设计原则：只预设状态（clock.now.place / place 实体），不预设剧情。
· 有序度：坏报告 / 坏名字 / 建失败 / 写失败 → 静默跳过并记 reason，不抛、
  不阻断本轮；每轮最多 1 个新建，避免碎片泛滥。
· 剃刀原理：不新增状态类型、不新增工具、不改提示词、不建索引；claim 读面
  复用 entity_claim，place 解析复用 entity_model.resolve_mention，写入复用
  clock 既有字段与既有截断帽，新建实体走既有 state.create_entity。
· 开关法：``LOCATION_AUTHORITY_ENABLED`` 缺省 0；关态与加本模块之前逐项相同。

含 scene.active 派生
--------------------------------------------------------
· 单一真源 / 派生只读：scene.active 是地点行的派生态（下游），不是第二来源；
  只在地点行**确实变化**后同步，纯提及 / 失败位移 / 同地点（幂等）都不写。
· 单写面不变：仍走 ``entity_scan.set_scene_active``（校验 type=place、落库），
  本模块不直接写 ``scene``；失败只 trace，不阻断本轮（宪法 · 有序度）。

"""
from __future__ import annotations

import config  # noqa: E402  （开关 LOCATION_AUTHORITY_ENABLED 运行时读——测试可 patch）
from coc import entity_model as _entity_model  # noqa: E402  （place 解析单源：resolve_mention）
from coc import place_tree as _place_tree  # noqa: E402  （统一地点准入判定源）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402

MODULE_NAME = "location_authority"
CLOCK_TYPE = "clock"
CLOCK_NOW_KEY = "now"
PLACE_KEY = "place"

CLAIM_TYPE = "entity_claim"          # claim 报告落点（coc.entity_claim 唯一写入面）
CLAIM_LAST_KEY = "last"
ATTR_LOCATION = "location"
PC_TYPE = "pc"
PLACE_TYPE = "place"

TRACE_ARRIVAL = "location_arrival"
TRACE_PLACE_CREATED = "location_place_created"
TRACE_WARN = "warn"
MAX_TRACE_CHARS = 160
DEFAULT_PLACE_MAX_CHARS = 16
SOURCE_CLAIM = "entity_claim"
SOURCE_AUTHORITY = "authority"

# ---- 到达证据（只认字面，不做语义判断）--------------------
# movement_type：claim 里带了才认（schema 不改，现有 extractor 不产出该键，
# 所以真机侧主要靠 quote 动词；测试/后续接入可直接喂）。
ARRIVAL_MOVEMENT_TYPES = ("arrive", "enter", "return")
# exit/depart/transit 明确 = 不是到达；即使 quote 里出现到达动词也不认
# （movement_type 是 AI 对这条位移的分类，比字面动词更明确）。
NON_ARRIVAL_MOVEMENT_TYPES = ("exit", "depart", "transit", "leave")
# 到达动词（含返回：movement_type 的 return 类在 quote 侧的字面对应；
# 「返回某地」= 回到某地，属到达而不是离开）。
ARRIVAL_VERBS = ("走进", "走到", "到达", "回到", "来到",
                 "进入", "站到", "跨进", "推门进", "踏进", "返回")
# 否定 / 未完成（含同谓词变形）：quote 命中任一 → 不算到达。
# 「锁着 / 封了 / 堵住」是「被拦」的同实现失败（到不了），一并挡掉——
# 只加失败事实词，不加「试图 / 想」这类意图词（「走进仓库，试图找线索」是
# 合法到达句，加意图词会误杀）。
NEGATION_MARKERS = ("没到", "没到达", "未到", "未到达", "没有到达",
                    "没进去", "没进", "未进", "进不去", "没能进",
                    "没有进去", "没能", "未能",
                    "半路", "被拦", "拦住", "拦下", "被挡",
                    "锁着", "封了", "封住", "堵住", "挡住", "不许进",
                    "退回", "退回去", "退出来", "折返")
# 只用于**报告分类**（不影响是否写）：quote 无到达证据时，区分「exit/transit
# 这类不是到达的位移」与「纯提及/提问」。两者结果都是不写。
EXIT_TRANSIT_VERBS = ("离开", "走出", "出门", "出发", "动身", "上路",
                      "赶往", "前往", "路过", "经过", "穿过", "途中", "路上")

# ---- 目的地：未登记时的「地点性名词」判定 ------------------
PLACE_PRONOUNS = ("这里", "那里", "哪儿", "哪里", "这儿", "那儿", "这边",
                  "那边", "此处", "该处", "某处", "何处", "何地", "原地",
                  "远处", "近处", "暗处", "明处", "四处", "别处", "对面",
                  "附近", "周围", "四周", "中间", "之间", "外面", "里面",
                  "上面", "下面", "前面", "后面", "左边", "右边", "里头",
                  "外头", "这", "那")
PLACE_PART_WORDS = ("门口", "门边", "门前", "门后", "门内", "门外", "门里",
                    "屋里", "屋外", "屋内", "房内", "房里", "房外",
                    "店内", "店里", "店外", "院内", "院里", "院外",
                    "身上", "手上", "脚下", "脚边", "脚底", "身后", "身前",
                    "面前", "身边", "旁边", "头顶", "头上", "心里", "心中",
                    "脑海", "耳边", "眼前", "眼下", "地上", "地下",
                    "桌面", "桌上", "床上", "床边", "窗边", "窗台",
                    "角落", "边上", "半路", "路上", "途中", "路口")
PLACE_ABSTRACT_WORDS = ("记忆", "回忆", "过去", "未来", "梦境", "梦里",
                        "梦中", "空气", "气氛", "恐惧", "黑暗", "寂静",
                        "沉默", "情绪", "念头", "感觉", "声音", "风里",
                        "雨中", "夜里", "白天", "此刻", "现在", "那时",
                        "这时")
# 复合词的部位后缀：**名字以它结尾** → 是「某处的部位」而不是新地名
# （如「七号仓库门口」「灯塔下面」）。整名精确等于上面的词也算部位。
PLACE_PART_SUFFIXES = ("门口", "门边", "门前", "门后", "屋里", "屋外",
                       "房里", "房外", "店内", "店外", "身旁", "身边",
                       "旁边", "身上", "手上", "脚下", "身后", "身前",
                       "面前", "头上", "心里", "地上", "地下", "桌上",
                       "床上", "床边", "窗边", "角落", "里面", "外面",
                       "上面", "下面", "前面", "后面", "左边", "右边",
                       "边上", "附近", "周围", "四周", "之处", "的地方",
                       "这边", "那边", "里头", "外头")
# 单字方位后缀（len ≥ 3 才判：保住「码头 / 海港 / 城区」这类短名）。
PLACE_LOCATIVE_SUFFIXES = ("边", "旁", "面", "后", "前", "上", "下",
                           "里", "内", "外", "中")
# 名字里出现这些字 = 描述/动作短语，不是地名。
PLACE_BAD_CHARS = "，。！？；：、,.!?;:\"'“”‘’（）()【】[]{}《》<>「」『』… \t\r\n"
PLACE_BAD_CHARS_IN = ("的", "了", "着")
# 名字以这些开头 = 介词短语（「在码头」「从仓库」），不是地名。
PLACE_BAD_PREFIXES = ("在", "从", "往", "向", "朝", "到", "于", "沿着", "顺着")
# 名字里含这些 = 动作/位移短语（「走进仓库」「离开码头」），不是地名。
PLACE_VERB_WORDS = ARRIVAL_VERBS + EXIT_TRANSIT_VERBS


# ============================================================
# 开关 / 小工具
# ============================================================
def enabled() -> bool:
    """开关：LOCATION_AUTHORITY_ENABLED 缺省 0（运行时读，测试可 patch）。

    ``LOCATION_SCENE_GRAPH_ENABLED=1`` 时本模块让位给场景图——
    本函数返回 False，2.15 钩子零动作，地点行只由 2.16 ``coc.scene_graph`` 写
    （与停用 location_sync / note_location 同一单写面纪律）；该开关为 0 时
    本模块行为不变。
    """
    if bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False)):
        return False
    return bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _round_of(value) -> int:
    """坏档降级：非整数轮号一律当 0（不抛）。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def place_max_chars() -> int:
    """地点截断帽（与 gen__note_location / location_sync 同源 TUNABLE）。"""
    try:
        cap = int(config.TUNABLE.get("fact_sheet", {})
                  .get("place_max_chars", DEFAULT_PLACE_MAX_CHARS))
    except (TypeError, ValueError, AttributeError):
        cap = DEFAULT_PLACE_MAX_CHARS
    return cap if cap > 0 else DEFAULT_PLACE_MAX_CHARS


def _clip(text, limit=MAX_TRACE_CHARS) -> str:
    s = _text(text)
    return s if len(s) <= limit else s[:limit] + "…"


# ============================================================
# 纯只读：PC 集合 / place 解析 / 到达证据 / claim 选取
# ============================================================
def pc_entity_ids(state) -> set[str]:
    """``type=pc`` 实体 id 集合；无 / 坏档 → 空集（不猜、不补造）。"""
    out: set[str] = set()
    try:
        entities = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return out
    for ent in entities:
        if not isinstance(ent, dict):
            continue
        if _text(ent.get("type")) == PC_TYPE:
            eid = _text(ent.get("id"))
            if eid:
                out.add(eid)
    return out


def resolve_mention_entity(state, value) -> dict | None:
    """``value`` → 已登记实体 ``{entity_id, type, name, matched, matched_by}``。

    只做客观映射：``resolve_mention``（精确名 → 别名 → 最长子串）命中后读实体；
    不生成新实体、不猜、不做语义归并（宪法 · 分工原则）。未命中 / 坏档 → None。
    """
    text = _text(value)
    if not text:
        return None
    try:
        hit = _entity_model.resolve_mention(state, text)
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    if not isinstance(hit, dict):
        return None
    eid = _text(hit.get("entity_id"))
    if not eid:
        return None
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    if not isinstance(ent, dict):
        return None
    core = ((ent.get("data") or {}).get("core") or {})
    return {"entity_id": eid, "type": _text(ent.get("type")),
            "name": _text(core.get("name")),
            "matched": _text(hit.get("matched")),
            "matched_by": _text(hit.get("matched_by"))}


def resolve_place(state, value) -> dict | None:
    """``value`` → 已登记 ``type=place`` 实体；不是 place / 无命中 → None。

    返回 ``{entity_id, name, matched, matched_by}``，``name`` 是规范名。
    """
    ent = resolve_mention_entity(state, value)
    if ent is None or ent["type"] != PLACE_TYPE or not ent["name"]:
        return None
    return {"entity_id": ent["entity_id"], "name": ent["name"],
            "matched": ent["matched"], "matched_by": ent["matched_by"]}


def movement_verb(text) -> str:
    """文本里第一个命中的**到达**动词；无 → ""（纯字面，不做语义判断）。"""
    s = str(text if text is not None else "")
    if not s:
        return ""
    for verb in ARRIVAL_VERBS:
        if verb in s:
            return verb
    return ""


def negation_marker(text) -> str:
    """文本里第一个命中的否定/未完成标记；无 → ""（纯字面）。"""
    s = str(text if text is not None else "")
    if not s:
        return ""
    for marker in NEGATION_MARKERS:
        if marker in s:
            return marker
    return ""


def exit_transit_verb(text) -> str:
    """文本里第一个命中的 exit/transit 动词；无 → ""（只用于报告分类）。"""
    s = str(text if text is not None else "")
    if not s:
        return ""
    for verb in EXIT_TRANSIT_VERBS:
        if verb in s:
            return verb
    return ""


def arrival_evidence(claim) -> tuple[str, str]:
    """"到达证据"→ ``(kind, detail)``；不是到达 → ``("", "")`` / ``("exit", mt)``。

    · kind="movement_type"：claim.movement_type ∈ arrive/enter/return（detail=值）；
    · kind="verb"：quote 含到达动词（detail=命中词）；
    · kind="exit"：claim.movement_type ∈ exit/depart/transit（明确非到达；
      即使 quote 有到达动词也不认——movement_type 是 AI 的分类，优先于字面）；
    · kind=""：两样都没有（纯提及/提问、只有离开/出门/路上等）→ 不写。
    """
    mt = _text((claim or {}).get("movement_type")).lower()
    if mt in ARRIVAL_MOVEMENT_TYPES:
        return ("movement_type", mt)
    if mt in NON_ARRIVAL_MOVEMENT_TYPES:
        return ("exit", mt)
    verb = movement_verb(_text((claim or {}).get("quote")))
    if verb:
        return ("verb", verb)
    return ("", "")


def select_claim(state, claims, pc_ids) -> tuple[dict, dict]:
    """从 claims 里选**最后一条**合格到达 claim → ``(hit, stats)``；无 → ``({}, stats)``。

    合格条件：subject ∈ PC ∧ attribute=location ∧ 到达证据 ∧
    quote 无否定/未完成。多命中取最后一条（同轮终态）；不合格逐类计数，报告面
    可复算（不改变选取）。目的地**不在这里判**：最后一条到达 claim 就是终态，
    它若解析不到地点，也不回落到更早的 claim。
    """
    stats = {"claims_total": 0, "location_claims": 0, "pc_location_claims": 0,
             "rejected_not_pc": 0, "rejected_no_verb": 0,
             "rejected_non_arrival": 0, "rejected_negation": 0}
    hit: dict = {}
    rows = claims if isinstance(claims, list) else []
    stats["claims_total"] = len(rows)
    for claim in rows:
        if not isinstance(claim, dict):
            continue
        if _text(claim.get("attribute")) != ATTR_LOCATION:
            continue
        stats["location_claims"] += 1
        eid = _text(claim.get("entity_id")) or _text(claim.get("subject_id"))
        if eid not in pc_ids:
            # 只认 subject = PC；不给空 id / 别名 / entity_text 兜底（claim 侧
            # 已做过实体落点，程序不抢救）。
            stats["rejected_not_pc"] += 1
            continue
        stats["pc_location_claims"] += 1
        quote = _text(claim.get("quote"))
        kind, detail = arrival_evidence(claim)
        if kind == "exit":
            # movement_type 明确是 exit/depart/transit → 不是到达。
            stats["rejected_non_arrival"] += 1
            continue
        if not kind:
            if exit_transit_verb(quote):
                # 只有离开/出门/路上/经过……这是位移的「离开/经过」侧，不是到达。
                stats["rejected_non_arrival"] += 1
            else:
                # 纯提及 / 提问 / 状态描述：无到达证据。
                stats["rejected_no_verb"] += 1
            continue
        marker = negation_marker(quote)
        if marker:
            # 有到达动词但句子里是否定/未完成（没到 / 半路 / 被拦 / 退回…）。
            stats["rejected_negation"] += 1
            continue
        hit = {"claim": claim, "claim_entity_id": eid,
               "claim_value": _text(claim.get("value")),
               "claim_quote": quote, "evidence": kind,
               "evidence_detail": detail}
    return hit, stats


# ============================================================
# 目的地：已登记 place / 新地名判定 / 建 place
# ============================================================
def _normalize_place_name(value) -> str:
    """claim.value → 候选地名：去两端空白与包裹引号（不改字、不缩写）。"""
    s = _text(value)
    return s.strip(" \t\r\n\"'“”‘’「」『』《》()（）[]【】")


def place_name_reject_reason(name) -> str:
    """未登记地名是否可建 place；可 → ""，不可 → 客观原因（不写）。

    名字必须是**地点性名词**（非代词 / 部位 / 抽象）。
    只做字面判定：长度、标点、代词/部位/抽象词表、部位后缀、介词前缀、
    动作/位移短语。不判断「这个名字像不像真地名」（语义判断留给 AI）。
    """
    s = _normalize_place_name(name)
    if not s:
        return "empty"
    cap = place_max_chars()
    if len(s) < 2:
        return "too_short"
    if len(s) > cap:
        return "too_long"
    if any(ch in PLACE_BAD_CHARS for ch in s):
        return "punct"
    if any(ch in s for ch in PLACE_BAD_CHARS_IN):
        return "description"
    if s in PLACE_PRONOUNS:
        return "pronoun"
    if s in PLACE_PART_WORDS:
        return "part"
    if s in PLACE_ABSTRACT_WORDS:
        return "abstract"
    if any(s.endswith(suffix) for suffix in PLACE_PART_SUFFIXES):
        return "part_suffix"
    if len(s) >= 3 and s.endswith(PLACE_LOCATIVE_SUFFIXES):
        return "locative_suffix"
    if s.startswith(PLACE_BAD_PREFIXES):
        return "preposition"
    if any(word in s for word in PLACE_VERB_WORDS):
        return "verb_phrase"
    return ""


def destination_of(state, claim) -> dict:
    """claim → 目的地判定（只读；不建实体）。

    返回 ``{"kind": "place"|"create"|"reject", ...}``：
      · place  —— 已登记 place（``entity_id`` / ``name``）；
      · create —— 未登记但名字可建（``name``）；
      · reject —— 不写（``reason``：not_place / empty_value / 名字判定原因…）。
    值解析到**非 place** 的已登记实体 → reject（claim 侧指错实体，程序不建
    同名 place、不抢救）。
    """
    name = _normalize_place_name(claim.get("value"))
    if not name:
        return {"kind": "reject", "reason": "empty_value"}
    ent = resolve_mention_entity(state, name)
    if ent is not None:
        if ent["type"] != PLACE_TYPE:
            return {"kind": "reject", "reason": "not_place",
                    "entity_id": ent["entity_id"], "entity_type": ent["type"]}
        if not ent["name"]:
            return {"kind": "reject", "reason": "place_no_name",
                    "entity_id": ent["entity_id"]}
        return {"kind": "place", "entity_id": ent["entity_id"],
                "name": ent["name"], "matched": ent["matched"],
                "matched_by": ent["matched_by"]}
    reason = place_name_reject_reason(name)
    if reason:
        return {"kind": "reject", "reason": reason, "candidate": name}
    return {"kind": "create", "name": name, "candidate": name}


def create_place(state, name, claim, round_no: int = 0) -> dict:
    """建 ``type=place`` 实体 → ``{entity_id, name, quote, round}``。

    · 名字逐字取自 claim.value（调用方已判过地点性名词）；不改写、不缩写；
    · ``source=authority``；``data.origin`` 存 quote / round / claim_id —— 审计
      可逐条复算「这个地点从哪句 claim 来」；
    · ``PLACE_ADMISSION_ENABLED=1`` 时读取 claim 的可选 ``place_type`` 并过
      统一准入：仅 region/site/room 可新建；缺类型/unknown/micro/threshold
      不创建（抛 ``ValueError:place_admission_denied:<reason>``，零写入）；
      显式 0 回退旧直建路径；
    · 只走 ``state.create_entity``（唯一实体写入面），失败**原样抛**给调用方
      （调用方按「失败不写」处理）；建后校验失败回滚刚建实体，不留半写。
    """
    quote = _text(claim.get("quote"))
    if _place_tree.place_admission_enabled():
        decision = _place_tree.place_admission(claim.get("place_type"))
        if not decision.get("allowed"):
            reason = str(decision.get("reason") or "place_type_unknown")
            raise ValueError(f"place_admission_denied:{reason}")
    data = {"core": {"name": _text(name)},
            "origin": {"kind": "claim_arrival", "source": SOURCE_AUTHORITY,
                       "quote": quote, "round": _round_of(round_no),
                       "claim_id": _text(claim.get("claim_id")),
                       "value": _text(claim.get("value"))}}
    try:
        eid = state.create_entity(PLACE_TYPE, data,
                                  source=SOURCE_AUTHORITY, round_no=round_no)
    except TypeError:
        # 兼容只接受 (etype, data) 的旧状态口；其余异常照抛（失败不写）。
        eid = state.create_entity(PLACE_TYPE, data, source=SOURCE_AUTHORITY)
    eid = _text(eid)
    if not eid:
        raise ValueError("create_entity 返回空 id")
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001 - 读面坏档按建失败处理（不写）
        ent = None
    if not isinstance(ent, dict) or _text(ent.get("type")) != PLACE_TYPE:
        # 报告/异常路径不留半写实体（能删则回滚刚建实体）。
        try:
            deleter = getattr(state, "delete_entity", None)
            if callable(deleter):
                deleter(eid)
        except Exception:      # noqa: BLE001 - 回滚失败不掩盖建失败
            pass
        raise ValueError(f"新建实体 '{eid}' 不可用")
    return {"entity_id": eid, "name": _text(name), "quote": quote,
            "round": _round_of(round_no)}


# ============================================================
# 一轮：读当前轮 claim → 校验 → 写 clock.now.place
# ============================================================
def apply_authority(state, round_no: int = 0, bus=None) -> dict:
    """当前轮 entity_claim → 合格到达 claim → 按需写 ``clock.now.place``；永不抛。

    返回客观报告（``updated`` / ``reason`` / ``place`` / ``previous`` /
    ``created`` / ``arrival`` + 选取统计），供测试与审计复算。写失败只记
    reason，不抛、不阻断本轮（有序度）。
    """
    r = _round_of(round_no)
    report: dict = {
        "updated": False, "source": SOURCE_CLAIM, "round": r, "reason": "",
        "claims_total": 0, "location_claims": 0, "pc_location_claims": 0,
        "rejected_not_pc": 0, "rejected_no_verb": 0,
        "rejected_non_arrival": 0, "rejected_negation": 0,
        "place": "", "previous": "", "scene": {}, "created": {},
        "arrival": {}, "dest_reason": "",
    }
    if state is None or r <= 0:
        report["reason"] = "bad_round"
        return report
    try:
        raw = state.get_data(CLAIM_TYPE, CLAIM_LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        raw = None
    if not isinstance(raw, dict) or not raw:
        report["reason"] = "no_claim_report"
        return report
    report["report_round"] = _round_of(raw.get("round"))
    if report["report_round"] != r:
        # 只读**当前轮**报告；上一轮 claim 不追认（避免跨轮重复落地点）。
        report["reason"] = "stale_claim_report"
        return report

    def trace(event, detail=""):
        if bus is None:
            return
        try:
            bus.trace(MODULE_NAME, event, _clip(detail))
        except Exception:      # noqa: BLE001 - trace 面失败不影响写入
            pass

    claims = raw.get("claims")
    hit, stats = select_claim(state, claims, pc_entity_ids(state))
    report.update(stats)
    if not hit:
        report["reason"] = "no_valid_claim"
        return report
    report.update({
        "claim_entity_id": hit["claim_entity_id"],
        "claim_value": hit["claim_value"],
        "claim_quote": hit["claim_quote"],
        "arrival": {"evidence": hit["evidence"],
                    "detail": hit["evidence_detail"]},
    })

    # 目的地：已登记 place → 直接用；未登记 → 地名判定 → 建 place（每轮 ≤1）。
    dest = destination_of(state, hit["claim"])
    if dest.get("kind") == "reject":
        report["reason"] = "no_valid_destination"
        report["dest_reason"] = _text(dest.get("reason"))
        return report
    created: dict = {}
    if dest.get("kind") == "create":
        try:
            created = create_place(state, dest["name"], hit["claim"], r)
        except Exception as e:      # noqa: BLE001 - 建失败不写
            msg = str(e or "")
            if msg.startswith("place_admission_denied:"):
                reason = msg.split(":", 1)[1] or "place_type_unknown"
                report["reason"] = "place_admission_skipped"
                report["dest_reason"] = reason
                report["place_admission_reason"] = reason
                report["place_admission_skipped"] = {
                    "name": _text(dest.get("name")),
                    "place_type": _place_tree.normalize_place_type(
                        hit["claim"].get("place_type")),
                    "reason": reason,
                }
                return report
            report["reason"] = f"place_create_failed:{type(e).__name__}"
            return report
        report["created"] = created
        trace(TRACE_PLACE_CREATED,
              f"round={r} 新建 place「{created['name']}」"
              f"（source={SOURCE_AUTHORITY} / quote={_clip(hit['claim_quote'], 60)}）")
        dest = {"kind": "place", "entity_id": created["entity_id"],
                "name": created["name"]}
    report["place_entity_id"] = _text(dest.get("entity_id"))
    report["place_name"] = _text(dest.get("name"))
    if dest.get("kind") == "place" and "matched_by" in dest:
        report["place_matched"] = _text(dest.get("matched"))
        report["place_matched_by"] = _text(dest.get("matched_by"))

    try:
        now = state.get_data(CLOCK_TYPE, CLOCK_NOW_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        now = None
    if not isinstance(now, dict) or not now:
        report["reason"] = "no_clock"
        return report
    previous = _text(now.get(PLACE_KEY))
    cap = place_max_chars()
    target = report["place_name"][:cap]
    report["previous"] = previous
    report["place"] = target
    if target == previous:
        # 同一地点（如失败位移 claim 值仍是旧地点）→ 不写，幂等。
        report["reason"] = "same_place"
        return report
    now = dict(now)
    now[PLACE_KEY] = target
    try:
        state.set_data(CLOCK_TYPE, CLOCK_NOW_KEY, now, source=MODULE_NAME)
    except Exception as e:      # noqa: BLE001 - 写失败只报告，不阻断本轮
        report["reason"] = f"write_failed:{type(e).__name__}"
        return report
    report["updated"] = True
    report["reason"] = "updated"
    trace(TRACE_ARRIVAL,
          f"round={r} 地点行 ← 「{target}」"
          f"（{hit['evidence']}:{hit['evidence_detail']} / "
          f"claim={hit['claim_entity_id']} / "
          f"{'新建' if created else '已登记'}）")
    # 地点行确实变了才同步场景指针（派生态）。
    report["scene"] = sync_scene_active(state, report["place_entity_id"], r, bus)
    return report


def sync_scene_active(state, place_entity_id, round_no: int = 0,
                      bus=None) -> dict:
    """地点行写成功后把 ``scene.active`` 同步为该 place（派生；不抛、不阻断）。

    单写面复用 ``coc.entity_scan.set_scene_active``（校验 type=place + 唯一落库口），
    本模块不直接写 ``scene`` 类型。只在 ``apply_authority`` 的地点行**确实变化**
    后调用；纯提及 / 失败位移 / 同地点（幂等）都走不到这里，场景指针保持原值。

    返回 ``{"synced": bool, ...}``：成功带 entity_id/name/round；开关关 /
    参数不可用 / 单写面异常 → ``synced=False`` 且只 trace 一条 warn，不外抛
    （宪法 · 有序度：地点行已写成功，场景指针停旧也不炸本轮）。
    """
    r = _round_of(round_no)
    eid = _text(place_entity_id)
    if not enabled():
        return {"synced": False, "reason": "disabled"}
    if not eid or r <= 0:
        return {"synced": False, "reason": "bad_args"}
    try:
        from coc import entity_scan as _entity_scan      # 场景指针单写面（惰性 import）
        rec = _entity_scan.set_scene_active(state, eid, r)
    except Exception as e:      # noqa: BLE001 - 同步失败只 trace，不阻断本轮
        if bus is not None:
            try:
                bus.trace(MODULE_NAME, TRACE_WARN,
                          f"round={r} scene.active 同步失败（{type(e).__name__}: "
                          f"{e}），地点行已写、场景指针保持原值"
                          [:MAX_TRACE_CHARS])
            except Exception:      # noqa: BLE001 - trace 面失败也不抛
                pass
        return {"synced": False, "reason": f"scene_failed:{type(e).__name__}"}
    rec = rec if isinstance(rec, dict) else {}
    return {"synced": True, "entity_id": _text(rec.get("entity_id")),
            "name": _text(rec.get("name")), "round": r}


# ============================================================
# 模块（只在开关打开时注册；无自身状态）
# ============================================================
class LocationAuthority(BaseModule):
    name = MODULE_NAME
    description = ("地点到达录入：当前轮 entity_claim 里 PC 的 location claim（到达"
                   "动词 / movement_type=arrive|enter|return、无否定，值解析为 "
                   "place 或名字是地点性名词→建 place）→ clock.now.place，并把 "
                   "scene.active 派生同步为该 place（不调 LLM、无到达证据不写、"
                   "exit/transit/提及不写、每轮最多建 1 个 place）")
    reads = {"entity", CLAIM_TYPE, CLOCK_TYPE}
    writes = {CLOCK_TYPE, "entity"}
    execution_order = 73          # 轮末无动作；实际执行点是 pre_persist 钩子 2.15
    priority = 2
    default_enabled = True

    def check_pre_persist(self, ctx: ModuleContext) -> bool:
        """pre_persist 2.15：读当前轮 entity_claim → 按需更新地点行；返回是否写入。"""
        if not enabled():
            return False
        if getattr(ctx, "is_ooc", False):
            return False
        state = getattr(ctx, "state", None)
        if state is None:
            return False
        round_no = _round_of(getattr(ctx, "round_no", 0))
        if round_no <= 0:
            return False
        rep = apply_authority(state, round_no, getattr(ctx, "bus", None))
        return bool(rep.get("updated"))


# ============================================================
# 接线：pre_persist 阶段钩子（order 2.15；开关关 = 首行返回）
# ============================================================
def authority_for(ctx):
    """取 ctx 总线里**已注册且启用**的 LocationAuthority 实例；取不到 → None。"""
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
    if not isinstance(mod, LocationAuthority):
        return None
    checker = getattr(bus, "is_enabled", None)
    if callable(checker):
        try:
            if not checker(MODULE_NAME):
                return None
        except Exception:      # noqa: BLE001 - 开关读失败按未启用
            return None
    return mod


async def location_authority_hook(ctx):
    """阶段钩子（pre_persist, order 2.15）：entity_claim → clock.now.place。

    触发门：开关开 ∧ 非 OOC 轮 ∧ 总线里已注册本模块。任何异常只 trace 一条
    warn，不向上抛（不阻断本轮）。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False):
        return
    mod = authority_for(ctx)
    if mod is None:
        return
    try:
        mod.check_pre_persist(ctx)
    except Exception as e:      # noqa: BLE001 - 地点到达旁路绝不阻断本轮
        try:
            ctx.bus.trace(MODULE_NAME, TRACE_WARN,
                          f"地点到达录入异常（{type(e).__name__}: {e}），本轮跳过"
                          [:MAX_TRACE_CHARS])
        except Exception:       # noqa: BLE001 - trace 不可用也不抛
            pass
