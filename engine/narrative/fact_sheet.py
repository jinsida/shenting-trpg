"""
事实清单红线层：程序登记事实合成块（2026-12-13 加「场景物品」 加「状态」；
 展示语义分组：当前场景/场景包含/玩家持有/玩家状态）
==================================================
展示分组：只给 LLM 加分组标题，不改状态写面、不改机器可解析标签：
  【当前场景】包住 地点：/最后轨迹：；【场景包含】包住 身边：|在场： 与 场景物品：
  （有当前场景但无场景物品 → 「场景物品：无」）；【玩家持有】包住 物品：|随身：
  （PC 存在即显，空用既有「无」）；【玩家状态】仅 conditions 存在时包住 状态：。
  依据：分工原则（程序只投影已登记事实，场景语义仍归 AI）；AI 判断权保留（分组不替
  AI 判场景）；剃刀（只改展示、不新增字段/写面）；开关法（既有行标签仍随
  FACT_SHEET_LEGACY_HEADER，行为可禁用回退）。

设计要点：
  A. OOC 轮也要看到物品事实 → 本块每轮尾插（含 OOC），全部事实全场景可见
  B. static 预算会条件性裁剪 → 本块由 game_loop 在 assemble 之后尾插进 messages，
     位于五层 _trim_layer 裁剪管道之外——物理不可裁（有预算的层都会裁）
  C. AI 需要明确的出包纪律 → 头行两行制（【此刻】+ 独立陈述句「随身所列即全部可用
     物品。」），尾插位=AI 生成前最后一条消息，注意力最高点

头行口吻：头行只留场景词【此刻】（不出现「清单 / 本表 / 表」机制词）；
  第二行仍是物品约束（「随身所列即全部可用物品。」），不新增系统词——
  约束力靠「即全部」，不靠命令口径；行标签为 时间/地点/身边/随身。

五项数据源（缺失跳行；全缺 → 空串 → 本轮不尾插）：
  时间 = clock.now（ai_time_line 同源同句，与状态栏/OOC 同 helper）
  地点 = clock.now.place（AI 经 gen__note_location 显式写入；程序不解析叙事）
        若 scene_graph.loc.suspect=True（地点连续 2 轮与 KP 冲突，程序不自动改），
        本行改注「地点待确认」——停注错误地点行；读数走 state.get_data
        （engine 层不 import coc，与 npc_location 同款）。
  最后轨迹 = intent_pipeline.last_path（LOC_INTENT_PIPELINE=1 且已裁断才读）：
         last_path 是**轨迹**，不是当前地点（2026-12-12 地点真值收口）；
         与 now.place 不同才另起一行「最后轨迹：…」，同值不重复。
         来源读口在 engine.narrative.place_inject（状态机仍在那边）。
  身边 = npc_location.locations + npc 实体（仅 present 组；他处/下落不明仍由
         game_loop._inject_npc_location 的 state 层位置行独有承载）
  随身 = pc entity core.possessions（只存 entity_id，这里经 engine.entity_names
         投影成名字；空列表显示「随身：无」——空是事实，AI 需据此拒绝一切凭空
         掏取；跳行会让 AI 无从区分「没登记」与「没字段」）
  状态 = pc entity core.conditions 的 name 列表（布尔条件标记，保序去重；
         无 conditions / 无 PC → 跳行；行位置固定在随身行后；只读投影，
         不写状态、不接规则/持续时间——条件语义仍归 AI）。
  场景物品 = 当前场景内、PC 尚未持有的 item 实体（只认 entity.data.placement.
          scene_id 命中当前场景 id/名——与 item_identity 的「当前场景物品」同口径，
          不沿父链扩展：父场景的物品不在眼前；「未持有」= id 不在 pc.core.
          possessions **且 placement.owner_kind != "holder"**——有持有者的只留
 随身行，两行互斥；item 唯一所属后 holder 一律不算场景
          物品，哪怕旧档还留着 scene_id）。无场景/场景内无物品→跳行。
          只读投影，不写状态、不改随身行；事实核查器据此允行「拿场景物品」。

第一设计原则：本模块只登记 AI 主动报告（工具写入）+ 程序自有数据，不猜测、
不解析叙事。单向依赖 game_loop → fact_sheet（本文件不 import game_loop，无环）。
"""
from __future__ import annotations

from clock_text import ai_time_line  # noqa: E402  （时间格式化单点出口）
from config import TUNABLE  # noqa: E402
import config as _config  # noqa: E402  （头行开关运行时读：缺省 1=旧头）
import coord_trace as _coord_trace  # noqa: E402  （事实清单留痕的单写口；根模块，零 engine/coc import）
from engine.entity_names import display_names as _display_names  # noqa: E402  （物品栏 ID→名字唯一投影；engine 层，零 coc import）

# 头行：第 1 行只留场景词【此刻】；第 2 行独立陈述句承载物品约束
# （「随身所列即全部可用物品。」不用「清单/本表/以…为准」类系统口径，
# 「即全部」保住「只能用所列物品」的约束力）。
# FACT_SHEET_LEGACY_HEADER=1 时逐字回旧头/旧行名（回退用；见 config.py 开关注）。
FACT_SHEET_HEADER = "【此刻】\n随身所列即全部可用物品。"
FACT_SHEET_HEADER_LEGACY = "【事实清单·以本表为准】\n本表所列物品即全部可用物品。"
# 事实块头前缀（含旧头）：game_loop 的诊断与来源标注共用一处判定。
FACT_SHEET_HEAD_PREFIXES = ("【此刻", "【事实清单·以本表为准】")
# 地点待确认标记：与 coc.scene_graph.
# LOC_PENDING_TEXT 同字面；engine 层不 import coc，故此处只存同一常量值。
LOC_PENDING_TEXT = "地点待确认"


def _location_pending(state) -> bool:
    """scene_graph 是否标了地点冲突（只读 typed_data；未注册类型 → 默认 False）。"""
    try:
        loc = state.get_data("scene_graph", "loc", None)
    except Exception:      # noqa: BLE001 - 只读防呆，主流程不受影响
        return False
    return bool(isinstance(loc, dict) and loc.get("suspect"))


def fact_sheet_header() -> str:
    """当前开关下的头两行（运行时读 config：缺省 1=旧头；显式 0=新头）。"""
    return (FACT_SHEET_HEADER_LEGACY
            if getattr(_config, "FACT_SHEET_LEGACY_HEADER", False)
            else FACT_SHEET_HEADER)


def is_fact_sheet_head(text) -> bool:
    """文本是否事实块头（新旧两头都认；诊断面用，零行为）。"""
    return str(text or "").startswith(FACT_SHEET_HEAD_PREFIXES)


def _current_scene_id(state) -> str:
    """当前场景 id：scene_graph 优先；无图回退 clock.now.place（见 _current_scene）。

    只读 typed_data（engine 层不 import coc，与 npc_location 同款读数）；任何读取
    异常按「无当前场景」处理——宁缺勿错，不影响旧路径。"""
    return _current_scene(state)[0]


def _entity_scene_id(e) -> str:
    """实体场景 = entity.data.placement.scene_id（既有坐标字段；无坐标 → ""）。

    只读 entity_scan 写下的既有 placement，
    不新增字段、不迁移。"""
    data = e.get("data") if isinstance(e, dict) else None
    if not isinstance(data, dict):
        return ""
    placement = data.get("placement")
    if not isinstance(placement, dict):
        return ""
    return str(placement.get("scene_id") or "").strip()


def _entity_owner_kind(e) -> str:
    """实体归属种类 = entity.data.placement.owner_kind（无归属 → ""）。

 item 唯一所属：holder=有人随身，不再算场景物品/在场。
    只读既有 placement，不写回、不迁移；旧档没有该键 → ""（行为同加归属之前）。
    """
    data = e.get("data") if isinstance(e, dict) else None
    if not isinstance(data, dict):
        return ""
    placement = data.get("placement")
    if not isinstance(placement, dict):
        return ""
    return str(placement.get("owner_kind") or "").strip()


def _current_scene_name(state) -> str:
    """当前场景名：scene_graph 优先；无图回退 clock.now.place（见 _current_scene）。

    只用于在 location 条目文本里找当前地名
    （字符串包含判定，不解析叙事、不判场景——判场景仍是 AI 的活）。"""
    return _current_scene(state)[1]


def _latest_location_entry(state, eid):
    """实体最新一条有效 location 条目（kind=="location" 且 valid_to==0，按 round 取最新）。

    读 entity_scan/写入面既有的 entity_entry 条目，
    只读不写；无此类条目 → None（调用方据此回退 placement）。"""
    data = state.get_data("entity_entry", eid, {}) or {}
    rows = [r for r in (data.get("entries") or [])
            if r.get("kind") == "location" and int(r.get("valid_to") or 0) == 0]
    if not rows:
        return None
    return max(rows, key=lambda r: int(r.get("round") or 0))


# ============================================================
# 场景家族（父链回落）
# ============================================================
# 家族 = 当前节点 + 沿 parent_id 上溯的非根祖先；停在根之前，最多 3 个节点
# （current + 2 层）。根/无名节点不加入。
_SCENE_FAMILY_MAX = 3


def _scene_place_rows(state) -> dict:
    """当前场景树的 places 行：scene_graph.graph.places 优先，缺则 place_tree.places。

    两处行同构（既有字段 id/name/parent_id/scene_id）；只读 typed_data（engine 层
    不 import coc），未注册/异常/空 → {}（宁缺勿错，不影响旧路径）。"""
    for type_name, key in (("scene_graph", "graph"), ("place_tree", "places")):
        try:
            raw = state.get_data(type_name, key, {}) or {}
        except Exception:      # noqa: BLE001 - 只读防呆，主流程不受影响
            continue
        if type_name == "scene_graph":
            raw = raw.get("places") if isinstance(raw, dict) else None
        if isinstance(raw, dict) and raw:
            return raw
    return {}


def _place_index(state) -> tuple[dict, dict]:
    """地点索引 → (id→name, id→parent_id)：地点行优先，place 实体只补空缺。

    数据源与 P1（``engine/neighborhood.py:_place_index``）同口径：place 实体
    ``core.name`` / ``placement.parent_id`` + 地点行（``_scene_place_rows``）。
    这里行优先（有图优先不变），实体只补行里没有的 id/字段——无图时
    ``place_tree`` 与 place 实体都能撑起当前地名与父链。只读，不新增字段。"""
    place_names: dict = {}
    place_parents: dict = {}
    for pid, row in _scene_place_rows(state).items():
        pid = str(pid or "").strip()
        if not pid or not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if name:
            place_names[pid] = name
        place_parents[pid] = str(row.get("parent_id") or "").strip()
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆，主流程不受影响
        entities = []
    for e in entities or []:
        if not isinstance(e, dict) or e.get("type") != "place":
            continue
        eid = str(e.get("id") or "").strip()
        if not eid:
            continue
        data = e.get("data") if isinstance(e.get("data"), dict) else {}
        core = data.get("core") if isinstance(data.get("core"), dict) else {}
        name = str(core.get("name") or "").strip()
        if name and not place_names.get(eid):
            place_names[eid] = name
        if eid not in place_parents:
            placement = (data.get("placement")
                         if isinstance(data.get("placement"), dict) else {})
            place_parents[eid] = str(placement.get("parent_id") or "").strip()
    return place_names, place_parents


def _place_seed(place_names: dict, value: str) -> str:
    """地名/id → place id（只认精确 id / 精确名字；对不上原样返回）。"""
    if not value:
        return ""
    if value in place_names:
        return value
    for pid, name in place_names.items():
        if name == value:
            return pid
    return value


def _current_scene(state) -> tuple[str, str]:
    """当前场景 (id, name)：scene_graph 优先；无图回退 clock.now.place。

    两级只读（与 P1 ``engine/neighborhood.py:_current_scene`` 的 ①② 同源）：
      ① ``scene_graph.graph.placement`` / ``placement_name``（有图优先，旧行为不变）；
      ② 无图 → ``clock.now.place``（time_flow 地点行，与 fact_sheet「地点」行同源）：
         地名能对上 place 实体/地点行的 id 或精确名字 → 用 id + 该地点名；
         对不上 → 地名同时当 id 与名字（只出场景；不猜别处）。
    无 clock / 无 place → ("", "")。不解析叙事、不判场景（判场景仍是 AI 的活）。"""
    try:
        graph = state.get_data("scene_graph", "graph", {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆，主流程不受影响
        graph = {}
    if isinstance(graph, dict):
        pid = str(graph.get("placement") or "").strip()
        if pid:
            return pid, str(graph.get("placement_name") or "").strip()
    try:
        now = state.get_data("clock", "now", {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆，主流程不受影响
        now = {}
    place = str(now.get("place") or "").strip() if isinstance(now, dict) else ""
    if not place:
        return "", ""
    place_names, place_parents = _place_index(state)
    seed = _place_seed(place_names, place)
    if seed in place_names or seed in place_parents:
        return seed, place_names.get(seed) or place
    return place, place


def _scene_family(state, current_pid, current_name):
    """当前场景家族：current + 非根祖先，最多 3 节点；返回 (ids, names)。

    · places 行取 scene_graph.graph.places（缺则 place_tree.places），
      place 实体补行里没有的 id/名字/父链（无图时 place_tree/当前地名也够用）；
    · 从 current 开始沿 parent_id 上溯，**停在根之前**：父节点 name 为空 → 不加入；
      parent_id 为空/成环 → 停；
    · 最多 current + 2 层祖先（不跨到整宅）；
    · 只读投影：不新增字段、不迁移、不改写路径。"""
    pid = str(current_pid or "").strip()
    if not pid:
        return [], []
    place_names, place_parents = _place_index(state)
    ids: list[str] = []
    names: list[str] = []
    cur = pid
    while cur and len(ids) < _SCENE_FAMILY_MAX:
        name = str(place_names.get(cur) or "").strip()
        if not ids:
            # current 必在家族里；缺行时用调用方给的地名兜底（不猜父链）
            name = name or str(current_name or "").strip()
        elif not name:
            break              # 根之前停下：根/无名节点不算场景家族
        ids.append(cur)
        if name and name not in names:
            names.append(name)
        parent = str(place_parents.get(cur) or "").strip()
        if not parent or parent in ids:
            break
        cur = parent
    return ids, names


def _entity_in_current_scene(state, e, family_ids, family_names):
    """实体是否在当前场景家族内（最新 location 条目优先，无则回退 placement）。

    · 有 location 条目：place_id ∈ family_ids，或任一非空 family name 出现在
      content+quote 文本里 → 在场；都不匹配 → 不在场（最新 location 为准，
      不回退 placement——旧坐标会撒谎）；
    · 无 location 条目：回退 entity.data.placement.scene_id ∈ family_ids
      （与 P1 同口径：坐标登记成 id 或地名都算，同一地点不同登记方式不改变在场）。
    只读投影，不写状态、不新增字段。"""
    last = _latest_location_entry(state, e["id"])
    if last is not None:
        pid = str(last.get("place_id") or "").strip()
        if pid and pid in family_ids:
            return True
        txt = str(last.get("content") or "") + " " + str(last.get("quote") or "")
        for name in family_names:
            if name and name in txt:
                return True
        return False          # 有 location 条目时，以最新 location 为准，不回退 placement
    scene_id = _entity_scene_id(e)
    return bool(scene_id and (scene_id in family_ids or scene_id in family_names))


def present_groups_projected(state) -> dict:
    """场景投影（**不读开关**）——投影实现的唯一入口。

    精确匹配（place_id==current 或含当前地名）在当前地点是细粒度子场景
    （门边/廊柱/院里…）时会全落空；场景投影把「当前场景」扩展为**场景家族**
    （current + 沿 parent_id 上溯的非根祖先，最多 3 节点，见 _scene_family）。

    判定顺序：
      current=scene_graph.graph.placement，当前地名=scene_graph.graph.placement_name；
      无图/placement 空 → 回退 clock.now.place（与 P1 同源，见 _current_scene）；
      在场判定走 _entity_in_current_scene（实体最新一条有效 location 条目优先，
      无 location 才回退 data.placement.scene_id ∈ family_ids/names）；status
      nearby/unknown 不进 present（仍按旧 status 分组）；present 只收判为在场且
      status=present/缺省的 npc（scene_only 不特殊排除）；判不在场 → unknown；
      current 空 → 家族空 → present 空。
    只读投影：不写状态、不新增字段、不解析叙事、不判场景。
    """
    groups: dict = {"present": [], "nearby": [], "unknown": []}
    locs = state.get_data("npc_location", "locations", {}) or {}
    current, current_name = _current_scene(state)
    family_ids, family_names = _scene_family(state, current, current_name)
    for e in state.list_entities(only_world=False):
        if e["type"] != "npc":
            continue
        rec = locs.get(e["id"]) or {}
        if rec.get("status") in ("nearby", "unknown"):
            groups[rec["status"]].append(
                str(e["data"].get("core", {}).get("name") or e["id"]))
            continue
        if _entity_in_current_scene(state, e, family_ids, family_names):
            groups["present"].append(
                str(e["data"].get("core", {}).get("name") or e["id"]))
        else:
            groups["unknown"].append(
                str(e["data"].get("core", {}).get("name") or e["id"]))
    return groups


def present_groups(state) -> dict:
    """NPC 三组分组（present/nearby/unknown）——从 game_loop._inject_npc_location
    抽取为单一事实源（fact_sheet 在场行与 state 层位置行反向复用，分组逻辑一处维护）。
    分组成员资格与顺序与原实现逐字等价：非 scene_only 的 npc 实体按 list_entities 序，
    无记录默认 present（默认一直在/旧档兼容）；pending 实体不在实体表，天然排除。

    场景作用域实体投影（开关 SCENE_SCOPED_ENTITIES，缺省 0）：
      · 0 = 上面这段逐字旧行为（开关法：缺省位零变化，旧档不变）；
      · 1 = 读时投影，直接委托 present_groups_projected（当前场景家族 =
        current + 沿 parent_id 上溯的非根祖先（最多 3 节点）；最新 location 条目
        优先、无 location 才回退 placement；status nearby/unknown 不进 present；
        current 空 → present 空）。投影实现只读，不改变本开关行为。
    """
    groups: dict = {"present": [], "nearby": [], "unknown": []}
    locs = state.get_data("npc_location", "locations", {}) or {}
    if not getattr(_config, "SCENE_SCOPED_ENTITIES", False):
        for e in state.list_entities():
            if e["type"] != "npc" or e["scene_only"]:
                continue
            rec = locs.get(e["id"]) or {}
            status = rec.get("status") if rec.get("status") in groups else "present"
            groups[status].append(str(e["data"].get("core", {}).get("name") or e["id"]))
        return groups
    # 开关 1：present 受投影；nearby/unknown 仍按旧 status 分组（只有 present 受影响）。
    # 投影抽成 present_groups_projected（共用同一实现，
    # 开关 1 的实跑行为与旧路径一致）。
    return present_groups_projected(state)


def scene_item_names(state) -> list[str]:
    """当前场景内、PC 尚未持有的 item 实体显示名（按实体表序；只读）。

    判定：
      · 当前场景 = _current_scene（scene_graph 优先，无图回退 clock.now.place）；
      · 物品坐标只认 entity.data.placement.scene_id，命中当前场景 id 或名——
        与 item_identity「当前场景物品」同口径；**不沿父链扩展**（父场景的物品
        不在眼前，家族回退只用于「在场」NPC 行）；
      · 「未持有」= entity_id 不在 pc.data.core.possessions，**且**
        placement.owner_kind != "holder"（已持有/有持有者的只留随身行，两行互斥；
 item 唯一所属 后 holder 一律不算场景物品，旧档留着 scene_id 也
        不算）；
      · 无当前场景 / 场景内无 item → []（调用方跳行）。
    只读投影：不写状态、不新增字段、不解析叙事（判「在不在场」仍是 AI 的活）。
    """
    current_id, current_name = _current_scene(state)
    if not current_id and not current_name:
        return []
    try:
        entities = state.list_entities(only_world=False)
    except Exception:      # noqa: BLE001 - 只读防呆：坏档按没有处理
        return []
    pc = next((e for e in entities
               if isinstance(e, dict) and e.get("type") == "pc"), None)
    held: set[str] = set()
    if pc:
        core = (pc.get("data") or {}).get("core") or {}
        held = {str(x) for x in (core.get("possessions") or []) if str(x).strip()}
    ids: list[str] = []
    for e in entities:
        if not isinstance(e, dict) or e.get("type") != "item":
            continue
        eid = str(e.get("id") or "")
        if not eid or eid in held:
            continue
        if _entity_owner_kind(e) == "holder":
            continue                   # 唯一所属：持有者拥有，不是场景物品
        scene_id = _entity_scene_id(e)
        if scene_id and scene_id in (current_id, current_name):
            ids.append(eid)
    if not ids:
        return []
    return _display_names(state, ids)


def _condition_names(pc) -> list[str]:
    """PC ``core.conditions`` → 条件名列表（保序、去重；只读投影）。

    · 记录形态与 ``coc/conditions.py`` 四键记录一致（只读 ``name``，
      不判断 source/added_at/round，不做条件语义）；
    · 名字两端空白规整；空名 / 非 dict 记录跳过（有序度：坏形态按没有处理）；
    · 重复名只保留首次出现（保序去重；旧档/外部写入可能有重复）；
    · 无 PC / 无 ``conditions`` / 形态不对 → ``[]``（调用方跳行）。
    不写状态、不新增字段、不解析叙事；engine 层不 import coc。
    """
    if not isinstance(pc, dict):
        return []
    data = pc.get("data")
    core = data.get("core") if isinstance(data, dict) else None
    if not isinstance(core, dict):
        return []
    raw = core.get("conditions")
    if not isinstance(raw, (list, tuple)):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for rec in raw:
        if not isinstance(rec, dict):
            continue
        name = str(rec.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def build_fact_sheet(state) -> str:
    """合成事实块（多行字符串）；各行全缺返回空串（调用方不尾插）。

    头两行与行标签随 FACT_SHEET_LEGACY_HEADER：1=旧头/在场/物品（缺省），
    0=新头/身边/随身（可显式开）。展示按【当前场景】【场景包含】【玩家持有】
    【玩家状态】分组（顺序固定；空组不显）。既有各行数据源与机器标签不变；
    「场景物品」行与本开关无关：有当前场景但无物品 → 「场景物品：无」，
    无当前场景且无身边/物品 → 不出场景包含组。
    """
    legacy = bool(getattr(_config, "FACT_SHEET_LEGACY_HEADER", False))
    now = state.get_data("clock", "now", None) or {}
    lines: list[str] = []
    # 时间行：守卫与原 OOC 场景行同款（day/slot 任一在场才注——ai_time_line 对空 dict
    # 会产出「第?天」占位串，不能放行）。clock 整体缺（time_flow 禁用）→ 跳行。
    if now.get("day") or now.get("slot"):
        lines.append("时间：" + ai_time_line(now))
    # 【当前场景】组：地点行 + 最后轨迹行（语义分组标题只给 LLM 看，机器标签逐字不变）。
    # 地点行：当前地点只认 clock.now.place（AI 经 gen__note_location 显式锚定，
    # 写入时已钳帽）；None/空 → 跳行（旧档兼容）。
    # 地点冲突标 suspect 时改注「地点待确认」（停注错误地点行）。
    # 2026-12-12 地点真值收口：LOC_INTENT_PIPELINE=1 时**不再**用
    # place_inject.injection_line() 冒充「当前地点」——last_path 是轨迹不是地点。
    # 轨迹另起一行「最后轨迹：<路径>」，且只在裁断注入态、与 now.place 不同才注；
    # 裁断门/状态机仍在 engine.narrative.place_inject（未裁断/开关关 → 无轨迹行）。
    # 依据：分工原则（当前地点归 AI 经工具锚定，程序只登记；轨迹是程序可判事实）、
    # AI 判断权保留（轨迹不覆盖当前地点）、开关法（LOC=0 零行为）。
    scene_group: list[str] = []
    place = str(now.get("place") or "").strip()
    if place:
        scene_group.append(
            "地点：" + (LOC_PENDING_TEXT if _location_pending(state) else place))
    trajectory = ""
    trajectory_label = ""
    if getattr(_config, "LOC_INTENT_PIPELINE", False):
        try:
            from engine.narrative import place_inject as _place_inject
            trajectory = _place_inject.trajectory_path(state)
            trajectory_label = _place_inject.TRAJECTORY_LABEL
        except Exception:      # noqa: BLE001 - 注入面异常按无轨迹（默认不注）
            trajectory = ""
    if trajectory and trajectory != place:
        scene_group.append(trajectory_label + trajectory)
    if scene_group:
        lines.append("【当前场景】")
        lines.extend(scene_group)
    # 【场景包含】组：身边/在场行 + 场景物品行。
    # 身边行：仅 present 组（他处/下落不明是 state 层位置行独有信息，不重复承载）；
    # 名单字符帽沿用位置行帽语义（超帽截名单加 …）。行标签
    # 物品→随身、在场→身边（去「清单」口吻；语义不变）。
    # 场景物品行：当前场景内、PC 尚未持有（且 owner_kind != holder）的 item 实体
    # （可直接拿取的事实）。有当前场景但无场景物品 → 输出「场景物品：无」（空是
    # 事实，让 LLM 明确当前场景里没有可拿取物品）；无当前场景且无身边/物品 → 不出组。
    # 随身行数据源不变（仍只读 possessions，两行互斥）。
    has_current_scene = any(_current_scene(state))
    contain_group: list[str] = []
    present = present_groups(state)["present"]
    if present:
        names = "、".join(present)
        cap = int(TUNABLE.get("fact_sheet", {}).get("present_max_chars", 120))
        if len(names) > cap:
            names = names[: cap - 1] + "…"
        contain_group.append(("在场：" if legacy else "身边：") + names)
    scene_items = scene_item_names(state)
    if scene_items:
        contain_group.append("场景物品：" + "、".join(scene_items))
    elif has_current_scene:
        contain_group.append("场景物品：无")
    if contain_group:
        lines.append("【场景包含】")
        lines.extend(contain_group)
    # 【玩家持有】组：PC 存在即显示（空列表 → 既有「随身：无」/旧头「物品：无」）。
    # 物品栏 entity_id：core.possessions 只存 ID，这里投影成名字
    # （engine.entity_names 与 coc/inventory.names 同一实现；缺失回退原 ID）。
    # 【玩家状态】组：仅 conditions 存在时显示；条件名保序去重、只读投影。
    # 无 conditions / 无 PC → 不出状态组；不接规则、不做持续时间——条件是否成立
    # 是事实，怎么演仍是 AI 的活。
    pc = next((e for e in state.list_entities() if e["type"] == "pc"), None)
    if pc:
        items = _display_names(
            state, pc["data"].get("core", {}).get("possessions", []) or [])
        label = "物品" if legacy else "随身"
        lines.append("【玩家持有】")
        lines.append(label + "：" + ("、".join(items) if items else "无"))
        condition_names = _condition_names(pc)
        if condition_names:
            lines.append("【玩家状态】")
            lines.append("状态：" + "、".join(condition_names))
    if not lines:
        return ""
    return fact_sheet_header() + "\n" + "\n".join(lines)


# ============================================================
# 事实清单留痕
# ============================================================
def trace_inject(session_id, round_no, messages, fact_text="",
                 *, is_ooc: bool = False, is_start: bool = False) -> bool:
    """把**本轮实际注入的清单全文**落一条 trace（只写不读；开关缺省关）。

    · 记录对象是 `messages` 里真正在的那条事实块（扫 messages 而非直读 `fact_text`，
      与既有诊断②同款判据：append 意外失效也能在 trace 里当场看空）；
    · 字段：{round, is_ooc, is_start, injected, pos, n_messages, chars,
      labels（行标签原文，按出现序）, text（清单全文）}；
    · 开关 `FACT_SHEET_TRACE` 缺省关 → `coord_trace.write` 首行返回 False：
      零目录、零文件、零字节（关态零行为）；
    · 本函数只写不读返回值，任何异常只由 `coord_trace.write` 降级为 warn；
      调用方仍包一层 try/except（双保险），失败不影响本轮。
    """
    try:
        fact_text = str(fact_text or "")
        msgs = list(messages or [])
        hits = [i for i, m in enumerate(msgs)
                if isinstance(m, dict)
                and isinstance(m.get("content"), str)
                and is_fact_sheet_head(m["content"])]
        text = msgs[hits[-1]]["content"] if hits else ""
        labels = [ln.split("：", 1)[0] for ln in text.splitlines() if "：" in ln]
        payload = {"round": int(round_no or 0),
                   "is_ooc": bool(is_ooc), "is_start": bool(is_start),
                   "injected": bool(hits),
                   "pos": (hits[-1] + 1) if hits else 0,
                   "n_messages": len(msgs),
                   "chars": len(text),
                   "labels": labels,
                   "text": text}
        return _coord_trace.write(_coord_trace.KIND_FACT_SHEET, payload,
                                  switch=_coord_trace.ENV_FACT_SHEET,
                                  session_id=str(session_id or ""))
    except Exception:      # noqa: BLE001 - 留痕面绝不阻断主流程
        return False
