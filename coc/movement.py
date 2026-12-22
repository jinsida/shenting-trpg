# -*- coding: utf-8 -*-
"""移动事件（程序侧位置变化记账）
==========================================

定位
----
把「玩家/实体的位置变化」从**词表判断**升级为**事件记账**：谁移动、从哪到哪、
为什么（cause）/用什么（means）/谁带的（carrier）/路径（path）/证据（evidence）
由程序写进独立状态类型 ``movement``，只追加、不改旧事件。

本模块是**写入面 + 只读面**，不是总线模块：

    · 写入方：``coc.entity_scan``（pre_persist）发现玩家 scene/parent/coord
      变化时调用 ``record_move``——这是生产里唯一会改玩家坐标的路径；
      未来的程序侧搬运（其它模块）也走同一入口记账。
    · 读取方：``coc.placement_guard``（on_round_end）只问「本轮有没有该玩家的
      move_event」，不问输入里有没有移动词——**守卫看事件，不看词表**。

宪法依据
--------------------------------------------------
· 分工原则：程序管客观是否——「位置变没变」「谁在哪一轮记的账」是可判事实；
  「这次移动该不该发生 / 叙事合不合理」仍归 AI，本模块不判剧情、不写叙事。
· AI 判断权保留：事件只是**事后记账**，不预判、不拦截、不接管移动；写入不
  改坐标本身（坐标仍只走 entity_model.set_placement），不改 scene.active。
· 有序度：读不到玩家 / 坏档 / 没变化 → 静默不记（不抛、不补造）；cause 推不出
  → ``unknown``，宁可记不准也不硬猜。
· 剃刀原理：不新增坐标系、不新增工具、不改提示词、不碰事件链；cause/means 的
  信号词表由本模块**单源**给出（``entity_scan`` 的移动意图词表也在此，原模块
  只 re-export，避免两份词表）。
· 开关法：本模块不注册工具、不注入上下文、不读 config；只在
  ``ENTITY_SCAN_ENABLED=1`` 的扫描路径里被调用，关态零写入（不开开关就连
  record_move 都不被调用）。``placement_guard`` 关态不注册即零读取。

数据落点
--------
``state.typed_data.movement``（扩展类型，首次写入时 register_type）::

    {"events": [move_event, ...],   # 追加序，滚动保留最近 KEEP_EVENTS 条
     "seq":    int}                 # 事件序号（move_id 尾段，只增）

    move_event = {
      "move_id": "mv0007-0003", "round": 7, "who": "pc_1",
      "from": {"scene": "place_2", "parent": "", "coord": "place_2/甲板"},
      "to":   {"scene": "place_3", "parent": "", "coord": "place_3"},
      "cause": "passive", "means": "carry",
      "carrier": "", "path": [], "evidence": "我被人抬着，人已经在茶馆",
      "echo": False, "recorded_at": 1764...}

cause 取值：``active | passive | forced | supernatural | scene | unknown``
（``unknown`` = 输入里没有可识别信号）。
means 取值：``walk | carry | push | drag | teleport | door``；判不出 → ``""``。

echo（程序侧重落位）
----------------------------------
``echo=True`` = **程序侧重落位**，不是一次真实移动：``entity_scan`` 在
pre_persist 里按 ``scene.active`` 把玩家重新落位（例如叙事提到 PC 本人，
``_apply_placement`` 把它的 scene 对齐到当前场景），这条「回迁」不是谁把玩家
搬走了，**不能冒充驱动事件**。口径：

· ``echo=True`` 时 ``cause`` 固定 ``scene_resync``、``means=""``、
  ``evidence=""``（即使调用方传了玩家原文也不落——防冒充）；
· ``explains_transition`` **忽略 echo 事件**：echo 不能给守卫当位移凭据；
· ``echo`` 字段对旧档缺省为 ``False``（``bool(ev.get("echo"))``），事件只追加。

已知边界
--------
· 只记**位置变化**：from/to 的 scene/parent/coord 全同 → 不落账（返回 {}）；
· 事件是滚动保留（KEEP_EVENTS 条），更早的滚出——不修改任何已有事件字段；
· cause/means 是**字面包含 + 邻字形态**推断（不是语义分类）：强制/被动动词须带
  「把/被/让/人…」前缀或「着/到/进…」后缀，避免「书架」这类词误命中；推错只影响
  报告口径，不影响守卫判定（守卫只看「有没有本轮事件」，不看 cause）；
· carrier/path 一律留空（不从叙事硬猜谁背的、走了哪条路，
  留给 AI 后续提议）；evidence 存玩家输入原文（截断），不存 AI 叙事。
"""
from __future__ import annotations

import time

MODULE_NAME = "movement"
STATE_TYPE = "movement"              # 扩展类型（register_type 幂等）
KEY_EVENTS = "events"
KEY_SEQ = "seq"
KEEP_EVENTS = 500                    # 事件滚动保留条数（够回看 + 防无限膨胀）
MAX_EVIDENCE_CHARS = 240             # evidence 截断（玩家输入原文）

# 移动事件 cause/means 枚举
CAUSES = ("active", "passive", "forced", "supernatural", "scene")
CAUSE_UNKNOWN = "unknown"            # 无信号；不在 CAUSES 里但落库
CAUSE_SCENE_RESYNC = "scene_resync"  # echo 专用（程序侧重落位）；不在 CAUSES 里但落库
MEANS = ("walk", "carry", "push", "drag", "teleport", "door")
MEANS_NONE = ""

# ---- 信号词表（本模块单源；字面包含，不做语义分类）----
# 主动移动（原 entity_scan.MOVE_INTENT_WORDS 原样迁入，16 词，顺序/内容一字不改）
MOVE_INTENT_WORDS = ("走", "去", "进", "出", "到", "回", "离开", "上", "下",
                     "穿过", "推门", "跨", "赶", "前往", "抵达", "返回")
# 超自然位移（传送/梦/法术）
SUPERNATURAL_WORDS = ("传送", "瞬移", "闪现", "法术", "咒语", "施法",
                      "梦境", "梦里", "隔空")
# 场景穿越（门/楼梯/里间 → scene/door）；多字词组优先，避免「推」单独误判
SCENE_WORDS = ("推门", "开门", "进门", "出门", "门后", "门口", "门厅",
               "楼梯", "里间", "走廊", "上楼", "下楼")
# 强制搬运（押/拽/扔/推/拖/塞/绑/架/掳 → forced）
FORCED_WORDS = ("押", "拽", "扔", "推", "拖", "塞", "绑", "架", "掳")
# 被动搬运（被抬/背/扶/抱/载 → passive）
PASSIVE_WORDS = ("抬", "背", "扶", "抱", "载")

# 词 → means（同组内按本表顺序取第一个命中）
FORCED_MEANS = (("推", "push"), ("押", "drag"), ("拽", "drag"),
                ("拖", "drag"), ("架", "drag"), ("扛", "carry"),
                ("掳", "carry"), ("塞", "push"), ("绑", "carry"),
                ("扔", MEANS_NONE))
PASSIVE_MEANS = (("抬", "carry"), ("背", "carry"), ("抱", "carry"),
                 ("载", "carry"), ("扶", "walk"))


# ============================================================
# 小工具（纯函数 / 只读）
# ============================================================
def _text(value) -> str:
    return str(value if value is not None else "").strip()


def normalize_place(placement) -> dict:
    """坐标 → ``{scene, parent, coord}``（兼容 entity_model 的 scene_id/parent_id）。

    缺项/坏档一律空串，不抛；只归一字段名，不做坐标推导/重拼。
    """
    p = placement if isinstance(placement, dict) else {}
    return {"scene": _text(p.get("scene", p.get("scene_id"))),
            "parent": _text(p.get("parent", p.get("parent_id"))),
            "coord": _text(p.get("coord"))}


def _same_place(a: dict, b: dict) -> bool:
    return (a.get("scene") == b.get("scene")
            and a.get("parent") == b.get("parent")
            and a.get("coord") == b.get("coord"))


def player_entity(state) -> dict:
    """读首个 ``type=pc`` 实体；无/坏档 → {}（不猜、不补造）。"""
    try:
        for ent in state.list_entities() or []:
            if isinstance(ent, dict) and str(ent.get("type") or "") == "pc":
                return ent
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按没有
        return {}
    return {}


def _first_hit(text: str, table) -> str:
    """按词表顺序返回第一个命中词；无 → ""（纯函数）。"""
    for word in table:
        if word and word in text:
            return word
    return ""


# 搬运/强制动词的「形态」约束：命中必须带前缀（把/被/让/叫/由/给/将/人）或
# 后缀（着/起/住/到/了/进/出/走/上/下/去/回/在）。只做字形判断，不做语义分类。
# 目的：挡住「书架」「拖把」「推窗」这类词里的单字误命中。
_FORCE_PREFIX = "把被让叫由给将人"
_FORCE_SUFFIX = "着起住到了进出走上下去回在"


def _verb_hit(text: str, words) -> str:
    """按词表顺序找**带搬运形态**的动词；无 → ""（纯函数，字面+邻字判断）。"""
    for word in words:
        idx = text.find(word)
        while idx >= 0:
            prev = text[idx - 1] if idx > 0 else ""
            nxt = text[idx + len(word)] if idx + len(word) < len(text) else ""
            if prev in _FORCE_PREFIX or (nxt and nxt in _FORCE_SUFFIX):
                return word
            idx = text.find(word, idx + 1)
    return ""


def _means_for(word: str, table) -> str:
    for w, means in table:
        if w == word:
            return means
    return MEANS_NONE


def infer_move(player_input: str) -> tuple[str, str]:
    """从玩家输入推断 ``(cause, means)``；无信号 → ``(unknown, "")``（纯函数）。

    优先级：超自然 → 强制 → 被动 → 场景（门/楼梯/里间）→ 主动。
    强制/被动先于场景：搬运句里常带「楼梯口/门口」这类目的地词（如「把我抬到
    楼梯口」），先判搬运才不会被场景词抢走；强制/被动动词必须带搬运形态
    （见 ``_verb_hit``），避免「书架/拖把」这类词里的单字误命中。主动词表最宽
    （含「到/去/上/下」等常用字），放最后，避免把「被人抬到茶馆」记成主动；
    推不出来不硬猜（有序度）。只做字面包含 + 邻字判断，不做语义分类、
    不推断目的地/搬运者。
    """
    s = str(player_input or "")
    if _first_hit(s, SUPERNATURAL_WORDS):
        return "supernatural", "teleport"
    forced = _verb_hit(s, FORCED_WORDS)
    if forced:
        return "forced", _means_for(forced, FORCED_MEANS)
    passive = _verb_hit(s, PASSIVE_WORDS)
    if passive:
        return "passive", _means_for(passive, PASSIVE_MEANS)
    if _first_hit(s, SCENE_WORDS):
        return "scene", "door"
    if _first_hit(s, MOVE_INTENT_WORDS):
        return "active", "walk"
    return CAUSE_UNKNOWN, MEANS_NONE


def has_move_intent(text: str) -> bool:
    """玩家输入是否含移动意图（原文子串命中 MOVE_INTENT_WORDS 任一）。

    本函数只给 ``entity_scan`` 的场景显式切换门用，守卫不读它（守卫只看 move_event）。
    """
    return bool(_first_hit(str(text or ""), MOVE_INTENT_WORDS))


# ============================================================
# 写入（唯一入口：record_move）
# ============================================================
def _ensure_type(state) -> None:
    """注册移动事件类型（幂等；扩展类型，不进 CORE_STATE_TYPES 冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="移动事件（from/to/cause/means/carrier/path/evidence；只追加）")


def _read_events(state) -> list[dict]:
    try:
        raw = state.get_data(STATE_TYPE, KEY_EVENTS, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    return [dict(x) for x in raw if isinstance(x, dict)]


def record_move(state, *, who: str, round_no: int = 0,
                from_place=None, to_place=None,
                cause: str = CAUSE_UNKNOWN, means: str = MEANS_NONE,
                carrier: str = "", path=None, evidence: str = "",
                echo: bool = False) -> dict:
    """追加一条 move_event；位置没变 → 不落账（返回 {}）。

    · who 为空 / from 与 to 的 scene+parent+coord 全同 → 返回 {}（不抛、不记空事件）；
    · cause 不在 CAUSES → ``unknown``；means 不在 MEANS → ``""``（枚举外归一，
      不替调用方猜）；
    · ``echo=True``（程序侧重落位）：cause 固定 ``scene_resync``、means ``""``、
      evidence **一律留空**（防冒充驱动事件；调用方传了也不落）；``echo=False``
      时照旧记 cause/means/evidence；
    · 事件只追加：旧事件字段一字不改；超过 KEEP_EVENTS 的**最早**事件滚出；
    · 返回落库后的事件副本（调用方可用于报告/trace）。
    """
    eid = _text(who)
    src = normalize_place(from_place)
    dst = normalize_place(to_place)
    if not eid or _same_place(src, dst):
        return {}
    try:
        r = int(round_no or 0)
    except (TypeError, ValueError):
        r = 0
    echo_flag = bool(echo)
    if echo_flag:
        c = CAUSE_SCENE_RESYNC
        m = MEANS_NONE
    else:
        c = _text(cause).lower()
        if c not in CAUSES:
            c = CAUSE_UNKNOWN
        m = _text(means).lower()
        if m not in MEANS:
            m = MEANS_NONE
    _ensure_type(state)
    events = _read_events(state)
    try:
        seq = int(state.get_data(STATE_TYPE, KEY_SEQ, 0) or 0)
    except (TypeError, ValueError):
        seq = 0
    seq += 1
    event = {
        "move_id": f"mv{r:04d}-{seq:04d}",
        "round": r,
        "who": eid,
        "from": src,
        "to": dst,
        "cause": c,
        "means": m,
        "carrier": _text(carrier),
        "path": [normalize_place(x) for x in (path or []) if isinstance(x, dict)],
        "evidence": "" if echo_flag else _text(evidence)[:MAX_EVIDENCE_CHARS],
        "echo": echo_flag,
        "recorded_at": time.time(),
    }
    events.append(event)
    state.set_data(STATE_TYPE, KEY_EVENTS, events[-KEEP_EVENTS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, KEY_SEQ, seq, source=MODULE_NAME)
    return dict(event)


# ============================================================
# 只读面（list_moves / last_move / event_for_round / explains_transition）
# ============================================================
def list_moves(state, *, who: str = "", round_no: int | None = None,
               cause: str = "", limit: int = 0) -> list[dict]:
    """列出已落库的 move_event（追加序；旧→新）。

    过滤：who（实体 id，空=全部）、round_no（精确轮）、cause（精确值）。
    limit>0 → 只返回**最新** limit 条（尾部）。空/坏档 → []（不抛）。
    """
    out: list[dict] = []
    for ev in _read_events(state):
        if who and _text(ev.get("who")) != _text(who):
            continue
        if round_no is not None:
            try:
                if int(ev.get("round") or 0) != int(round_no):
                    continue
            except (TypeError, ValueError):
                continue
        if cause and _text(ev.get("cause")) != _text(cause):
            continue
        out.append(ev)
    if limit and limit > 0:
        return out[-int(limit):]
    return out


def last_move(state, *, who: str = "") -> dict:
    """最近一条 move_event；无 → {}（只读防呆）。"""
    rows = list_moves(state, who=who, limit=1)
    return rows[-1] if rows else {}


def is_echo(event) -> bool:
    """该事件是否 echo（程序侧重落位）；旧档无字段 → False（纯函数）。"""
    return bool(isinstance(event, dict) and event.get("echo"))


def event_for_round(state, who: str, round_no: int) -> dict:
    """该实体在该轮的**最后一条** move_event（含 echo，审计面用）；无 → {}。

    守卫判据不要直接用它——用 ``explains_transition``（忽略 echo）。
    """
    rows = list_moves(state, who=who, round_no=round_no, limit=1)
    return rows[-1] if rows else {}


def explains_transition(state, who: str, before, after, round_no: int) -> dict:
    """本轮是否有可解释这次位移的**真** move_event（守卫的唯一判据）。

    口径（本轮有 move_event → 放行）：该玩家本轮存在非 echo 事件
    即视为已解释——事件是程序侧「这次移动是我记的账」的凭据，guard 不再看输入
    词表。**echo 事件不算凭据**：程序侧按
    ``scene.active`` 重落位产生的回迁事件不能替真实移动作证；只有 echo 事件时
    返回 {}（照报未解释位移）。

    before/after 只用于兼容调用方签名，不参与判定（精确 from/to 匹配留给后续
    版本；宁可漏报不误报）。无事件 → {}。
    """
    rows = [ev for ev in list_moves(state, who=who, round_no=round_no)
            if not is_echo(ev)]
    return rows[-1] if rows else {}
