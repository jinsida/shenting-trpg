# -*- coding: utf-8 -*-
"""地点行程序同步 v0：move_event / 输入地名 / scene.active → clock.now.place
================================================================================

本模块只补「KP 没写的地点行」：move_event / 输入地名 / scene.active 三条程序已知来源。

``LOCATION_AUTHORITY_ENABLED=1`` 时本模块**整体停用**（``enabled()`` 首行
返回 False，含 move_event / 输入地名 / scene.active 三条来源）——地点只由
``coc.location_authority`` 从当前轮 entity_claim 写；该开关为 0 时其余行为不变。

定位
----
事实块地点行原先只由 KP 主动调 ``gen__note_location`` 才有；漏调 = 地点行缺失
或停在旧地点。本模块把「程序已经知道的客观位置」补进 ``clock.now.place``：

取值顺序：

1. ``pre_persist`` 阶段钩子（order **2.2**，实体扫描 2.0 / 位移守卫 2.1 之后）：
   取首个 ``type=pc`` 实体 → 本轮最后一条 ``move_event``（**含 echo**，事件单源在
   ``coc.movement``）→ ``to.scene`` 指向的场景实体 ``core.name``；
2. **没有 move_event** → 若玩家输入含「强移动动词 + 已登记 place 名」
   （``find_place_in_input``，字面邻近判据 + 排除 的/提问/非移动引入）：
   取最长匹配（同长取先登记、名字先于别名）→ 该名（截 ``TUNABLE.fact_sheet.
   place_max_chars``，缺省 16）；**只是提到地名（提问 / 物品提及）不写**
   （提问 / 物品提及 / 非移动引入都不算）；
3. 否则（无移动意图 / 输入里没有已登记 place 名）→ 读 ``scene.active``：
   **本轮刚切换**（记录 ``round`` = 本轮）→ 该场景实体 ``core.name``；
   指针停在旧轮 = 无新数据、静默跳过；
4. 若 ``clock.now.place`` **不包含**取到的名字 → 写入；若已包含（KP 已经写了更
   精确的地点，如「七号仓库门口」）→ **不覆盖**；
5. 无本轮事件且输入无地名且 scene.active 未本轮切换 / 无 pc / 时钟不可用 /
   场景实体读不到 → 静默跳过。

只做一件事，不写叙事、不调 LLM、不改 KP 提示词、不碰事件链/实体/坐标；
``scene.active`` 只读，不写。**不改 entity_scan**（输入地名兜底只读实体 name/
aliases，不登记、不切场景、不改坐标）。

宪法依据
--------------------------------------------------
· 分工原则 / 程序=物理支柱：程序只登记**客观位置事实**（谁在哪一轮到了哪个场景
  实体 / 玩家这一轮说了要去哪个已登记地点），不判「这次移动该不该发生 / 叙事
  合不合理」；不解析叙事、不猜地点短语。echo（程序侧按 ``scene.active`` 重落位）
  与 ``scene.active`` 本身都是程序侧记账的客观事实：前者是「玩家坐标已到该场景」，
  后者是「当前场景指针指向该处」。输入地名是第三类客观信号：**玩家自己写了**
一个已登记 place 名 + **邻近强移动动词**（再排除 的/提问/非移动引入——
  程序只认字面邻近关系，不判「这个地名是不是本轮目的地」，
  那仍是 AI 的语义判断）。
· AI 判断权保留：KP 经 ``gen__note_location`` 写的更精确地点是 AI 的判断，本模块
  用「包含该名」做最小校验后**保留**，不拿程序粗粒度值覆盖 AI 的细粒度值；
  输入地名只做「已登记名/别名 + 强移动动词邻近 + 最长字面匹配」，不做指代消解、
  不判「这个地名是不是本轮目的地」——那是 AI 的语义判断，程序不接管。
· 有序度：读不到 pc / 无本轮事件且输入无地名且无场景指针 / 坏档 clock / 场景
  实体缺失 / 写入失败 → 静默放过（不抛、不补造、不制造新故障）；宁可地点行
  停旧，不误写。
· 剃刀原理：不新增状态类型、不新增工具、不改提示词；移动事件读写单源在
  ``coc.movement``，场景指针读面复用 ``coc.entity_scan.get_active_scene``，
  地点名/别名读面复用 ``coc.entity_model.list_aliases``（不复制状态键字面、
  不另立场景模型、不另造别名表），地点读写走 ``clock`` 既有字段（与
  ``gen__note_location`` 同一字段、同一截断帽）。
· 开关法：``config.LOCATION_SYNC_ENABLED`` 缺省 0；关态 = `coc.assembly.
  build_coc_engine` 不注册本模块 + 阶段钩子首行返回：零读取、零写入、零 trace。

接缝（engine/ 零 coc import）
---------------------------------
本模块是 COC 侧实现，只在开关打开时由 `coc.assembly.build_coc_engine` 注册进
模块总线（`_ds.build_location_sync()`）；另经 `coc.default_services.build_stage_hooks()`
注册 pre_persist 阶段钩子（``location_sync_hook``，order 2.2，与事实写回 2.2
同序、按注册序排在其前）。钩子按名从 ``ctx.bus`` 取**已注册的同一模块实例**；
模块未注册（开关关）或模块被禁用 → 钩子零动作。

    entity_scan 2.0（落坐标 + 记 move_event + 维护 scene.active）
    → placement_guard 2.1（查账）
    → 本模块 2.2（本轮 move_event 优先；无则输入地名；再无可用的本轮 scene.active
      → 更新 clock.now.place）

依赖
----
``move_event`` 由 ``ENTITY_SCAN_ENABLED=1`` 的扫描路径记账；``scene.active`` 也由
同一条扫描路径维护。entity_scan 关 = 没有新事件 / 场景指针不前进 = 本模块通常静默
（不另造移动、不另造场景）。这是数据前置，不是本模块的开关。

输入地名兜底的**判据与已知边界**
---------------------------------------------
· 只认 ``type=place`` 实体的 ``core.name`` / ``coc.entity_model.list_aliases``；
  输入里没登记过的新地名 → 不猜、不写。
· 判据 = **强移动动词邻近 + 字面命中 + 排除**（``STRONG_MOVE_VERBS`` /
  ``MOVE_VERB_WINDOW`` / ``FOLLOW_EXCLUDE`` / ``PRECEDE_EXCLUDE``）：
  ① 名字前 **0–6 字**内必须出现强移动动词（不要求紧邻，「走进东街的观潮茶馆」
     的「进」在窗内即算）；
  ② 名字后紧跟「的」→ 不认（物品所属，如「七号仓库的钥匙」）；
  ③ 名字后紧跟提问词面（是哪天/在哪/叫什么/吗…）→ 不认（如「最后一次来七号
     仓库是哪天」）；
  ④ 名字前同 0–6 字窗内出现「问/打听/关于/提到/说过」→ 不认（非移动引入）。
· 这是**字面口径**：程序不判「这个地名是不是本轮目的地」。已知**过窄**面：
  「七号仓库的门口」这类「地点+的」也会被 ② 排掉；「赶到/跑到/冲进/返回」不在
  强动词表内 → 不猜（字面表不扩）。
· 1 字名只在**整段输入精确等于**该名时才命中（与 ``coc.entity_model.
  MENTION_MIN_SUBSTRING_CHARS`` 同口径），防「门 / 灯 / 街」这类单字名误配。
· 多命中取最长；同长取**先登记**、同一实体内名字先于别名（与
  ``entity_model.resolve_mention`` 同口径）。
· 写入的是**命中的那个已登记名**（输入里出现的名字，可能是别名），不是实体
  ``core.name``——「写入（截 16 字）」指的是「该名」；别名命中时
  「已含」判据也用同一个名字，故不会把「码头」覆盖成「雾港码头」这类更精确值
  以外的粗化（含该名即保留）。

已知边界（move_event / scene.active 两条来源）
---------------------------------------------
· 「更精确」的判据 = ``clock.now.place`` **包含**取到的名字；字面
  不包含（如 KP 写「仓库门口」而实体名「七号仓库」）会按粗粒度名覆盖——
  这是字面口径，不在此处加语义判断。
· 只读本轮（``round_no`` 相同）move_event；上一轮事件不补写（避免跨轮追认）。
· ``scene.active`` 只在**本轮切换**（``active.round == round_no``）时当兜底数据；
  指针停在旧轮 = 无新数据、静默。若用旧指针，会把 KP 本轮刚
  写的更精确地点（如「海边灯塔下」）覆盖成旧场景名——这是加轮次门的原因。
· echo（程序侧 ``scene.active`` 重落位）也算「玩家坐标已到该场景」：真机通常
  在玩家被提及时才产生 echo，故只靠 echo 时地点行可能滞后一轮。有输入地名
  兜底时，**玩家输入里写了已登记 place 名 + 邻近强移动动词**的轮可在 move_event
  之外当轮更新（优先于 scene.active，但仍让 move_event 优先）。
· 输入地名兜底在 ``player_input`` 缺失（如旧调用方只传 state/round）时等价于
  没有输入 → 退回 scene.active，其余行为逐字相同。
"""
from __future__ import annotations

import config  # noqa: E402  （开关 LOCATION_SYNC_ENABLED 运行时读——测试可 patch）
from coc import entity_model  # noqa: E402  （实体名/别名读面单源：list_aliases）
from coc import entity_scan as _entity_scan  # noqa: E402  （scene.active 只读面单源：当前场景指针）
from coc import movement  # noqa: E402  （移动事件单源：只读本轮事件，含 echo；移动意图词表）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402

MODULE_NAME = "location_sync"
CLOCK_TYPE = "clock"
CLOCK_NOW_KEY = "now"
PLACE_KEY = "place"
TRACE_EVENT = "sync"
MAX_TRACE_CHARS = 160
DEFAULT_PLACE_MAX_CHARS = 16
PLACE_ENTITY_TYPE = "place"

# 取值来源（报告/trace 口径；顺序同取值顺序）
SOURCE_MOVE = "move_event"
SOURCE_INPUT = "input_place"
SOURCE_ACTIVE = "scene_active"

# ---- 输入地名兜底：只认「强移动动词 + 目的地」 ----
# 强移动动词表（字面包含，不做语义分类；「来/到/走」这类单字不在表内，只有
# 成词形态算）。
STRONG_MOVE_VERBS = ("走到", "走进", "进入", "回到", "回道", "前往", "来到",
                     "抵达", "赶往", "离开", "去", "进", "出", "回")
MOVE_VERB_WINDOW = 6          # 强移动动词必须落在名字前 0–6 字内
# 名字**后**紧跟的排除面（①②）：物品所属「的」+ 提问词面
FOLLOW_EXCLUDE = ("的", "是哪", "在哪", "叫什么", "是什么", "什么", "吗", "呢",
                  "谁", "怎么", "为什么", "多久", "几天", "哪儿", "哪里",
                  "？", "?")
# 名字**前**（同 0–6 字窗）的非移动引入（③）
PRECEDE_EXCLUDE = ("问", "打听", "关于", "提到", "说过")


# ============================================================
# 开关 / 小工具
# ============================================================
def authority_enabled() -> bool:
    """地点唯一真源开关（运行时读；测试可 patch）。"""
    return bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))


def scene_graph_enabled() -> bool:
    """场景图开关（LOCATION_SCENE_GRAPH_ENABLED；运行时读）。"""
    return bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False))


def enabled() -> bool:
    """开关：LOCATION_SYNC_ENABLED 缺省 0（运行时读，测试可 patch）。

``LOCATION_AUTHORITY_ENABLED=1`` 时本模块**整体停用**（含 move_event——
否则 2.2 的 move_event 会覆盖 2.15 的 claim 结果，地点不再唯一）。
本模块自己的开关保留：AUTHORITY=0 时行为不变。

    ``LOCATION_SCENE_GRAPH_ENABLED=1`` 时同样**整体停用**——地点行只由 2.16
    ``coc.scene_graph`` 写；否则 2.2 的 move_event / 输入地名会覆盖 2.16 的判定
    （单写面纪律与 AUTHORITY=1 时同一口径）。
    """
    if authority_enabled() or scene_graph_enabled():
        return False
    return bool(getattr(config, "LOCATION_SYNC_ENABLED", False))


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _round_of(value) -> int:
    """坏档降级：非整数轮号一律当 0（不抛）。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def place_max_chars() -> int:
    """地点截断帽（与 gen__note_location 同源：TUNABLE.fact_sheet.place_max_chars）。"""
    try:
        cap = int(config.TUNABLE.get("fact_sheet", {})
                  .get("place_max_chars", DEFAULT_PLACE_MAX_CHARS))
    except (TypeError, ValueError, AttributeError):
        cap = DEFAULT_PLACE_MAX_CHARS
    return cap if cap > 0 else DEFAULT_PLACE_MAX_CHARS


def scene_name(state, scene_id: str) -> str:
    """场景实体 ``core.name``；实体不存在 / 坏档 / 无名字 → ""（不抛）。"""
    sid = _text(scene_id)
    if not sid:
        return ""
    try:
        ent = state.get_entity(sid)
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    core = ((ent or {}).get("data") or {}).get("core") or {}
    return _text(core.get("name"))


def last_move_of_round(state, who: str, round_no: int) -> dict:
    """该实体在该轮的**最后一条** move_event（**含 echo**）；无 → {}（不抛）。

    真机路径通常只产生 echo（程序侧
    ``scene.active`` 重落位），地点行要更新就必须认它；「不覆盖精确地点」由
    ``decide_place`` 独立判，不靠过滤 echo 实现。
    """
    eid = _text(who)
    if not eid:
        return {}
    try:
        rows = movement.list_moves(state, who=eid, round_no=round_no)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return rows[-1] if rows else {}


def place_candidates(state) -> list[dict]:
    """已登记 ``type=place`` 实体的名字/别名 → ``[{entity_id, name, candidates, order}]``。

    · 只读 state（``list_entities`` 保登记序）+ ``entity_model.list_aliases``（别名
      单源，含 core.aliases 与 kind=alias 条目）；
    · 无名字 / 坏档 / 读失败 → 跳过该条（有序度：不猜、不补造）；
    · ``candidates`` = 名字 + 去重后的别名（名字在前，同长平局时名字优先）。
    """
    out: list[dict] = []
    try:
        entities = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return out
    for ent in entities:
        if not isinstance(ent, dict):
            continue
        if _text(ent.get("type")) != PLACE_ENTITY_TYPE:
            continue
        eid = _text(ent.get("id"))
        if not eid:
            continue
        core = ((ent.get("data") or {}).get("core") or {})
        name = _text(core.get("name"))
        if not name:
            continue
        cands = [name]
        try:
            aliases = entity_model.list_aliases(state, eid)
        except Exception:      # noqa: BLE001 - 别名读失败不影响名字匹配
            aliases = []
        for raw in aliases or []:
            alias = _text(raw)
            if alias and alias not in cands:
                cands.append(alias)
        out.append({"entity_id": eid, "name": name,
                    "candidates": cands, "order": len(out)})
    return out


def move_verb_near(s, start) -> str:
    """名字前 0–6 字内**最靠近名字**的强移动动词；无 → ""（纯函数，不抛）。

    只认「强移动动词 + 目的地」，
    不再拿「输入任何位置有移动字眼」当命中。字面包含，不判「动词的主语是不是
    玩家 / 这个地名是不是目的地」——那是 AI 的语义判断（宪法 · 分工原则）。
    """
    text = str(s if s is not None else "")
    pos = int(start)
    lo = max(0, pos - MOVE_VERB_WINDOW)
    seg = text[lo:pos]
    if not seg:
        return ""
    best = ""
    best_end = -1
    for verb in STRONG_MOVE_VERBS:
        idx = seg.rfind(verb)
        if idx < 0:
            continue
        end = idx + len(verb)
        if end > best_end:
            best, best_end = verb, end
    return best


def exclusion_near(s, start, end) -> str:
    """排除判据 → 命中的排除原因串；未排除 → ""（纯函数，不抛）。

    · ``follow:<词>``：名字后紧跟「的」（物品所属）或提问词面；
    · ``precede:<词>``：名字前同 0–6 字窗内出现非移动引入（问/打听/关于/提到/说过）。
    """
    text = str(s if s is not None else "")
    pos = int(start)
    stop = int(end)
    rest = text[stop:]
    for cue in FOLLOW_EXCLUDE:
        if rest.startswith(cue):
            return "follow:" + cue
    lo = max(0, pos - MOVE_VERB_WINDOW)
    seg = text[lo:pos]
    for cue in PRECEDE_EXCLUDE:
        if cue in seg:
            return "precede:" + cue
    return ""


def find_place_in_input(state, text) -> dict:
    """玩家输入里「**强移动动词 + 已登记 place 名**」的**最长**命中；无 → {}（纯只读）。

    规则：
      1. 只在 ``type=place`` 实体名字/别名里找，**新地名不猜**；
      2. 名字前 **0–6 字**内必须出现强移动动词（``STRONG_MOVE_VERBS``）——只认
         「移动动词 + 目的地」，不再拿「输入里任何位置有移动字眼」当命中；
      3. 排除：
         · 名字后紧跟「的」（物品所属，如「七号仓库的钥匙」）；
         · 名字后紧跟提问词面（「是哪/在哪/叫什么/是什么/什么/吗/…」）；
         · 名字前同 0–6 字窗内出现「问/打听/关于/提到/说过」（非移动引入）；
      4. 字面子串命中，多命中取最长；同长取先登记、同一实体内名字先于别名
         （与 ``entity_model.resolve_mention`` 同口径）；
      5. 1 字名只允许**整段输入精确等于**该名（同 ``MENTION_MIN_SUBSTRING_CHARS``
         口径），防「门 / 灯 / 街」这类单字名误配。

    返回 ``{entity_id, name, matched, span, move_verb}``：``matched`` 是命中的那个
    已登记名（可能是别名），``span`` 是 ``[start, end)`` 原文字面下标（不加归一），
    ``move_verb`` 是命中的邻近强移动动词（报告/复核用）。
    """
    s = str(text if text is not None else "")
    if not s:
        return {}
    best = None
    min_chars = int(getattr(entity_model, "MENTION_MIN_SUBSTRING_CHARS", 2))
    for row in place_candidates(state):
        for cand in row["candidates"]:
            if len(cand) < min_chars and s.strip() != cand:
                continue
            pos = s.find(cand)
            while pos >= 0:
                end = pos + len(cand)
                verb = move_verb_near(s, pos)
                if verb and not exclusion_near(s, pos, end):
                    key = (len(cand), -row["order"],
                           0 if cand == row["name"] else 1)
                    if best is None or key > best[0]:
                        best = (key, row, cand, pos, verb)
                    break
                pos = s.find(cand, pos + 1)
    if best is None:
        return {}
    _key, row, cand, start, verb = best
    return {"entity_id": row["entity_id"], "name": row["name"],
            "matched": cand, "span": [start, start + len(cand)],
            "move_verb": verb}


def decide_place(current, scene: str, cap: int) -> str | None:
    """纯函数：该不该写地点 → 新值 / None。

    · 场景名为空 → None（无事实可写）；
    · 当前地点已包含场景名 → None（KP 的更精确地点，不覆盖）；
    · 其余 → ``场景名[:cap]``（与 gen__note_location 同帽）。
    """
    name = _text(scene)
    if not name:
        return None
    if name in _text(current):
        return None
    limit = int(cap) if int(cap) > 0 else DEFAULT_PLACE_MAX_CHARS
    return name[:limit]


def active_scene(state) -> dict:
    """当前场景指针 ``{entity_id, name, round}``；无记录 / 坏档 → 空值（不抛）。

    只读面复用 ``entity_scan.get_active_scene``（状态键/记录格式单源），不写 scene。
    """
    empty = {"entity_id": "", "name": "", "round": 0}
    try:
        rec = _entity_scan.get_active_scene(state) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return dict(empty)
    if not isinstance(rec, dict):
        return dict(empty)
    return {"entity_id": _text(rec.get("entity_id")),
            "name": _text(rec.get("name")),
            "round": _round_of(rec.get("round"))}


def active_scene_id(state) -> str:
    """当前场景指针 ``scene.active.entity_id``；无记录 / 坏档 → ""（不抛）。"""
    return active_scene(state)["entity_id"]


def sync_from_move(state, round_no: int, player_input="") -> dict:
    """move_event → 输入地名 → ``scene.active`` → 按需写 ``clock.now.place``。

取值顺序：
      1) 本轮最后一条 move_event（含 echo）→ ``to.scene`` 场景实体 ``core.name``；
      2) 没有 move_event → 且玩家输入含移动意图（``movement.has_move_intent``，
         调用侧双保险；强动词 ⊆ 意图词表，故收窄后它不再单独拦到东西）→ 输入里
         「**强移动动词邻近（名字前 0–6 字）+ 已登记 place 名**」的最长命中
         （``find_place_in_input``；名后的/提问、名前的问/打听/关于等一律不认）；
      3) 否则 → 且 ``scene.active`` **本轮刚切换**（记录 round=本轮）→ 场景实体
         ``core.name``；指针停在旧轮 = 无新数据（避免拿旧
         指针覆盖 KP 本轮刚写的更精确地点）；
      4) ``clock.now.place`` 已含该名 → 不覆盖；否则写入（截 16 字）。
    返回客观报告（不抛；``source`` 标明本次取值来源：``move_event`` /
    ``input_place`` / ``scene_active``）。``player_input`` 缺失 = 无输入地名兜底，
    其余行为逐字相同。
    """
    player = movement.player_entity(state)
    pid = _text((player or {}).get("id"))
    if not pid:
        return {"updated": False, "reason": "no_pc"}
    ev = last_move_of_round(state, pid, round_no)
    matched = ""
    input_place = {}
    if ev:
        source = SOURCE_MOVE
        to = ev.get("to") or {}
        scene_id = _text(to.get("scene"))
        move_id = _text(ev.get("move_id"))
        name = scene_name(state, scene_id)
    else:
        input_place = (find_place_in_input(state, player_input)
                       if movement.has_move_intent(player_input) else {})
        if input_place:
            # 第 2 步：输入里「强移动动词 + 已登记 place 名」的最长命中 → 该名
            source = SOURCE_INPUT
            scene_id = _text(input_place.get("entity_id"))
            move_id = ""
            matched = _text(input_place.get("matched"))
            name = matched
        else:
            # 第 3 步：本轮刚切换的 scene.active（旧指针不当数据）
            source = SOURCE_ACTIVE
            rec = active_scene(state)
            scene_id = rec["entity_id"]
            move_id = ""
            if scene_id and rec["round"] != _round_of(round_no):
                return {"updated": False, "reason": "stale_active_scene",
                        "scene_id": scene_id, "active_round": rec["round"],
                        "source": source}
            name = scene_name(state, scene_id)
    if not ev and not scene_id:
        return {"updated": False, "reason": "no_move_event", "source": source}
    if not name:
        return {"updated": False, "reason": "no_scene_name",
                "scene_id": scene_id, "source": source}
    try:
        now = state.get_data(CLOCK_TYPE, CLOCK_NOW_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        now = None
    if not isinstance(now, dict) or not now:
        return {"updated": False, "reason": "no_clock", "scene": name,
                "source": source}
    target = decide_place(now.get(PLACE_KEY), name, place_max_chars())
    if target is None:
        return {"updated": False, "reason": "already_contains",
                "scene": name, "place": _text(now.get(PLACE_KEY)),
                "matched": matched, "source": source}
    now = dict(now)
    now[PLACE_KEY] = target
    state.set_data(CLOCK_TYPE, CLOCK_NOW_KEY, now, source=MODULE_NAME)
    return {"updated": True, "scene": name, "place": target,
            "matched": matched, "move_id": move_id, "source": source,
            "round": _round_of(round_no)}


# ============================================================
# 模块（只在开关打开时注册；无自身状态）
# ============================================================
class LocationSync(BaseModule):
    name = MODULE_NAME
    description = ("地点行同步：本轮 move_event（含 echo）优先，无则输入里的「强移动"
                   "动词邻近 + 已登记 place 名」（最长；名后的/提问、名前的问/打听"
                   "不认），再无则本轮切换的 scene.active → 补进 clock.now.place"
                   "（不覆盖更精确地点）")
    reads = {"entity", movement.STATE_TYPE, CLOCK_TYPE, _entity_scan.SCENE_TYPE}
    writes = {CLOCK_TYPE}
    execution_order = 72          # 轮末无动作；实际执行点是 pre_persist 钩子 2.2
    priority = 2
    default_enabled = True

    def check_pre_persist(self, ctx: ModuleContext) -> bool:
        """pre_persist 2.2：move_event → 输入地名 → scene.active → 按需更新地点行。

        返回是否写入。
        """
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
        report = sync_from_move(state, round_no,
                                getattr(ctx, "player_input", "") or "")
        if report.get("updated"):
            try:
                ref = report.get("move_id")
                if not ref:
                    ref = {SOURCE_ACTIVE: "scene.active",
                           SOURCE_INPUT: "输入地名"}.get(report.get("source"),
                                                         report.get("scene"))
                ctx.bus.trace(
                    self.name, TRACE_EVENT,
                    f"round={round_no} 地点行 ← 「{report.get('place')}」"
                    f"（{ref}）"
                    [:MAX_TRACE_CHARS])
            except Exception:      # noqa: BLE001 - trace 面失败不影响写入
                pass
            return True
        return False


# ============================================================
# 接线：pre_persist 阶段钩子（order 2.2；开关关 = 首行返回）
# ============================================================
def sync_for(ctx):
    """取 ctx 总线里**已注册且启用**的 LocationSync 实例；取不到 → None。"""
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
    if not isinstance(mod, LocationSync):
        return None
    checker = getattr(bus, "is_enabled", None)
    if callable(checker):
        try:
            if not checker(MODULE_NAME):
                return None
        except Exception:      # noqa: BLE001 - 开关读失败按未启用
            return None
    return mod


async def location_sync_hook(ctx):
    """阶段钩子（pre_persist, order 2.2）：move_event / scene.active → clock.now.place。

    触发门：开关开 ∧ 非 OOC 轮 ∧ 总线里已注册本模块。任何异常只 trace 一条
    warn，不向上抛（不阻断本轮）。
    """
    if not enabled():
        return
    if getattr(ctx, "is_ooc", False):
        return
    mod = sync_for(ctx)
    if mod is None:
        return
    try:
        mod.check_pre_persist(ctx)
    except Exception as e:      # noqa: BLE001 - 地点行同步旁路绝不阻断本轮
        try:
            ctx.bus.trace(MODULE_NAME, "warn",
                          f"地点行同步异常（{type(e).__name__}: {e}），本轮跳过"
                          [:MAX_TRACE_CHARS])
        except Exception:       # noqa: BLE001 - trace 不可用也不抛
            pass
