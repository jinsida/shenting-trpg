# -*- coding: utf-8 -*-
"""意图驱动地点流水线

一句话
======
玩家输入 → 意图（只触发，不写状态）→ 有移动意图才从**整段 KP 叙事**
抽一条轨迹 ``{from,to,arrived,container,quote}`` → quote 逐字校验 →
有 ``to`` 且 ``arrived=true`` 才交给写面（P3）。

不做
====
树重建 / 别名归一 / 实体合并 / claim / NPC。本模块不写 clock、
不建 place、不写 Transfer——写面仍是 ``coc.location_verifier.apply_write``
（开关开时由本流水线调用，网关不变）。

开关
====
``LOC_INTENT_PIPELINE``（config 开关，缺省 0）：
  · 0 → ``enabled()`` False，本模块所有入口由调用方短路（零行为）；
  · 1 → ``location_verifier.run_verifier`` 走新流水（见该文件 `_run_pipeline`）。

整段叙事开关
================================
``LOC_INTENT_FULL_NARRATIVE`` 缺省 ``1``（P2 用整段叙事）；显式置 0 时
P2 用截断形态（对照用，不是产品开关）。
"""
from __future__ import annotations

import json
import os
import re

from engine.json_extract import extract_json_object
from engine.narrative import place_inject as _place_inject
from engine import extract_route as _er  # noqa: E402  （统一提取-路由内核）
from engine import intent_semantic as _isem  # noqa: E402  （pc.interaction schema）

MODULE_NAME = "intent_pipeline"
ENV_SWITCH = "LOC_INTENT_PIPELINE"
ENV_FULL_NARRATIVE = "LOC_INTENT_FULL_NARRATIVE"
MAX_REQUEST_CHARS = 240
MAX_KNOWN_PLACES = 40

# ============================================================
# 开关
# ============================================================
def enabled() -> bool:
    """总开关 ``LOC_INTENT_PIPELINE``（缺省 0）。"""
    try:
        import config as _c
        if bool(getattr(_c, "LOC_INTENT_PIPELINE", False)):
            return True
    except Exception:      # noqa: BLE001 - 开关面异常按 env
        pass
    try:
        from coord_trace import switch_on as _on
        return bool(_on(ENV_SWITCH))
    except Exception:      # noqa: BLE001
        raw = str(os.getenv(ENV_SWITCH, "") or "").strip().lower()
        return raw in ("1", "true", "yes")


def full_narrative_default() -> bool:
    """P2：整段叙事（缺省 true）。env 显式置 0 时用截断形态。"""
    raw = str(os.getenv(ENV_FULL_NARRATIVE, "1") or "1").strip().lower()
    return raw not in ("0", "false", "no")


# ============================================================
# 开关回退：离线/mock 或 INTENT_SEMANTIC=0 时保留旧字面触发
# ============================================================
# 默认（真实 LLM + INTENT_SEMANTIC=1）走统一内核 pc.interaction：用户输入
# 提取一次、location P1 只读消费同一份提案。离线回归/mock 剧本不是语义模型，
# 不能靠它产 pc.interaction 提案，开关回退到旧字面触发（仍只做触发先验，
# 不写事实）；真实路径与之互斥（不会双跑）。
def legacy_mode_enabled() -> bool:
    """仅 mock/离线或显式 INTENT_SEMANTIC=0 → 旧字面触发回退。"""
    try:
        raw = os.environ.get("INTENT_SEMANTIC", "1")
        if str(raw if raw is not None else "1").strip() != "1":
            return True
    except Exception:      # noqa: BLE001 - 开关面异常按回退
        return True
    try:
        from engine.llm_client import mock_enabled
        return bool(mock_enabled())
    except Exception:      # noqa: BLE001 - 判定失败按回退
        return True


# ============================================================
# pc.interaction 路由（统一内核 Router handler；只写既有写面）
# ============================================================
def _validate_pc_interaction(proposal, **_kwargs):
    """pc.interaction 统一门控：用户输入提案 + 只允许 asserted/attempted。"""
    if not isinstance(proposal, _er.EventProposal):
        return False, "not_proposal"
    source = proposal.source
    if not isinstance(source, _er.Source) or source.source_kind != "user_input":
        return False, "source_not_user_input"
    payload = proposal.payload if isinstance(proposal.payload, dict) else {}
    actor = _text(payload.get("actor")).lower() or "pc"
    if actor != "pc":
        return False, "actor_not_pc"
    operation = _text(payload.get("operation")).lower()
    if operation not in _isem.INTERACTION_OPERATIONS:
        return False, "unknown_operation"
    modality = _text(payload.get("modality")
                     or proposal.modality).lower()
    if modality != "asserted":
        return False, "modality_not_asserted"
    completion = _text(payload.get("completion")).lower() or "attempted"
    if completion != "attempted":
        return False, "outcome_claimed_no_result"
    if operation == "acquire" and not _text(payload.get("target")):
        return False, "target_missing"
    return True, ""


def _route_pc_interaction(proposal, *, state=None, round_no: int = 0,
                          rules=None, trace=None, **_kwargs) -> dict:
    """pc.interaction handler。

    · acquire → 既有 take_intent.handle_take（唯一物品写面）；
    · move → 不在此写；由 location P1 消费同一提案触发既有轨迹流水线；
    · 其它 operation → 无 writer：只返回 no_writer 结果，不写 state。
    """
    payload = (proposal.payload
               if isinstance(getattr(proposal, "payload", None), dict)
               else {})
    operation = _text(payload.get("operation")).lower()
    target = _text(payload.get("target"))
    if operation == "acquire":
        if state is None:
            return {"ok": False, "handled": True, "applied": False,
                    "written": False, "reason": "no_state",
                    "operation": operation, "target": target}
        try:
            from coc.take_intent import TAKE_VERBS, handle_take
        except Exception as exc:      # noqa: BLE001 - 写面不可用按拒绝
            return {"ok": False, "handled": True, "applied": False,
                    "written": False,
                    "reason": f"writer_import_failed:{type(exc).__name__}",
                    "operation": operation, "target": target}
        verb = _text(payload.get("verb"))
        take_verb = verb if verb in frozenset(TAKE_VERBS) else "拿起"
        intent = {"intent": "action",
                  "action": {"verb": take_verb, "target": target}}
        try:
            result = handle_take(state, intent, round_no=round_no,
                                 rules=rules, text="")
        except Exception as exc:      # noqa: BLE001 - 写面异常按拒绝
            return {"ok": False, "handled": True, "applied": False,
                    "written": False,
                    "reason": f"writer_exception:{type(exc).__name__}",
                    "operation": operation, "target": target}
        out = dict(result) if isinstance(result, dict) else {
            "ok": False, "handled": True, "applied": False,
            "reason": "writer_no_result"}
        out["operation"] = operation
        out["target"] = target
        return out
    if operation == "move":
        return {"ok": True, "handled": True, "applied": False,
                "written": False, "reason": "deferred_to_location_pipeline",
                "operation": operation, "target": target,
                "destination": (_text(payload.get("destination"))
                                or target)}
    return {"ok": True, "handled": True, "applied": False, "written": False,
            "reason": "no_writer", "operation": operation,
            "target": target}


def _ensure_pc_interaction_route() -> None:
    """把 pc.interaction handler/validator 注册进统一内核（幂等）。"""
    try:
        _er.register_handler(
            _isem.PC_INTERACTION_EVENT_TYPE, _route_pc_interaction,
            validator=_validate_pc_interaction,
            requires_fact_authority=False)
    except Exception:      # noqa: BLE001 - 注册失败不阻断 import
        pass


_ensure_pc_interaction_route()


# ============================================================
# 小工具
# ============================================================
def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _norm_ws(text) -> str:
    return re.sub(r"\s+", "", _text(text))


_CLAUSE = r"[^，。！？；\n]"


def _round_of(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


# ============================================================
# P1 · 意图抽取（玩家输入；只触发，不写事实）
# ============================================================
# 强制/被动搬运（P1 第二类）：必须带「把/将/被/让/叫/由/跟」等形态，避免
# 「拖把/书架」这类词内部单字误命中（与 coc.movement._verb_hit 同款思路）。
_FORCED_RE = re.compile(
    r"(?:把|将|被|被[他她它人]|让人|叫人|由人|给他|给他|由[他她它]|任[他她它])"
    r"[^。！？\n]{0,16}?(?:拖|抬|拽|架|拎|推|拉|抱|扛|塞|押|绑|带走|拖走|抬走|拽走)"
    r"|跟着|跟随|随[他她它们][^。！？\n]{0,8}(?:走|去|进|出)"
    r"|(?:被|遭)[^。！？\n]{0,6}?(?:拖|抬|拽|架|拎|推|拉|抱|扛|塞|押|绑)"
    r"(?:进|出|到|上|下|走|去|开|回)")

# 主动移动（P1 第一类）。**「往 X 走」必须算**。
_MOVE_RE = re.compile(
    r"(?:往|朝|向)\s*" + _CLAUSE + r"{1,24}?\s*(?:走|去|赶|跑|行|望|摸|靠)"
    r"|(?:走进|走到|走回|走往|走向|来到|到达|抵达|返回|回到|退回|退到|进入|进到|"
    r"钻进|爬进|冲进|跑进|跨进|踏进|上楼|下楼|出门|进门|离开|前往|赶往|赶去|"
    r"走下去|爬上去|翻进去|翻过|穿过|绕过|出了|进了|"
    r"上到|下到|爬到|爬上|爬下|拐进|拐到|绕到|绕进|绕回|迈入|踏入|退出|"
    r"推门进|推门入|推门走|推门到)")

# 否定/中止：所在分句出现 → 该分句的移动词不算意图（「没有再往里走」「没进去」）。
_NEG_RE = re.compile(r"没有|没再|没能|没|不再|不用|不必|不打算|未|没敢|别|停在|站住|停住")
_CLAUSE_SPLIT_RE = re.compile(r"[，。！？；\n]")

_SPEAK_RE = re.compile(r"(?:说|问|喊|叫|答|道|回话|开口|嘀咕|骂)")
_TARGET_AFTER_RE = re.compile(
    r"(?:走进|走到|走回|走往|走向|来到|到达|抵达|返回|回到|退回|退到|进入|进到|"
    r"钻进|爬进|冲进|跑进|跨进|踏进|前往|赶往|赶去|离开|出了|进了|"
    r"绕到|绕进|拐到|拐进|上到|下到|爬到|爬上|推门进|"
    r"拖进|抬进|拽进|架进|推进|拉进|抱进|扛进|带进|带到|拖到|抬到|拽到|架到|推到)"
    r"\s*([^，。！？；\n]{1,20})")
_TARGET_DIR_RE = re.compile(
    r"(?:往|朝|向)\s*([^，。！？；\n]{1,20}?)\s*(?:走|去|赶|跑|行|望|摸|靠)")
_TARGET_BEI_RE = re.compile(
    r"(?:把|将)\s*[^，。！？；\n]{0,8}?(?:拖|抬|拽|架|拎|推|拉|抱|扛|塞|押|绑)"
    r"(?:进|到|上|下|回|去)\s*([^，。！？；\n]{1,20})")


def _first_clause_hit(pattern, text: str):
    """逐分句匹配；含否定/中止词的分句跳过（「没有再往里走」不算移动意图）。"""
    for clause in _CLAUSE_SPLIT_RE.split(_text(text)):
        if not clause.strip():
            continue
        if _NEG_RE.search(clause):
            continue
        m = pattern.search(clause)
        if m:
            return m, clause
    return None, ""


def extract_intent(player_input, round_no: int = 0) -> dict:
    """从玩家输入抽意图：``move`` / ``forced`` / ``speak`` / ``act`` / ``none``。

    只做字面匹配（不语义分类）；target 是给轨迹抽取的**先验**，不是事实。
    否定/中止分句（没有/没再/不再/停在…）不算移动意图——否则「我站在仓库
    门口，没有再往里走」会被「往里走」误判成 move。
    """
    s = _text(player_input)
    out = {"kind": "none", "target": "", "quote": "", "round": _round_of(round_no)}
    if not s:
        return out
    forced, f_clause = _first_clause_hit(_FORCED_RE, s)
    if forced:
        m = (_TARGET_BEI_RE.search(f_clause) or _TARGET_AFTER_RE.search(f_clause)
             or _TARGET_DIR_RE.search(f_clause))
        out.update({"kind": "forced", "quote": forced.group(0),
                    "target": _text(m.group(1)) if m else ""})
        return out
    move, m_clause = _first_clause_hit(_MOVE_RE, s)
    if move:
        m = (_TARGET_DIR_RE.search(m_clause) or _TARGET_AFTER_RE.search(m_clause))
        out.update({"kind": "move", "quote": move.group(0),
                    "target": _text(m.group(1)) if m else ""})
        return out
    sp = _SPEAK_RE.search(s)
    if sp:
        out.update({"kind": "speak", "quote": sp.group(0)})
        return out
    out.update({"kind": "act", "quote": s[:40]})
    return out


def narrative_forced_hit(kp_text) -> str:
    """叙事里的强制位移句（被动句主语省略也算；用于触发轨迹抽取）。"""
    s = _text(kp_text)
    if not s:
        return ""
    m, _clause = _first_clause_hit(_FORCED_RE, s)
    return m.group(0) if m else ""


def should_extract(intent: dict, kp_text: str = "") -> bool:
    """有移动意图（主动/被动）或叙事出现强制位移 → 触发轨迹抽取。"""
    kind = _text((intent or {}).get("kind")).lower()
    if kind in ("move", "forced"):
        return True
    return bool(narrative_forced_hit(kp_text))


# ============================================================
# P2 · 轨迹抽取（一次 LLM 调用；整段叙事；本轮最多一条）
# ============================================================
SYSTEM_PROMPT = """你是叙事事实抽取器。只从【KP 叙事】抽取**玩家本人**的空间移动轨迹，输出一个 JSON。

规则：
1. 只判玩家（"你"，或省略主语但动作属于玩家）是否发生空间位移；NPC 自己的位移不算。
2. 主语省略也算移动：「走了约莫两刻钟」「被拖进巷子」仍是玩家移动。
3. 被动/强制位移也算：被拖/被抬/被带走/被拽/跟着走。
4. 一段叙事最多一条轨迹；取**最终落点**（不是路过点）。
5. from：移动起点，可参考当前地点；叙事没写可填 null。
6. to：移动终点（地点/子地点/通道口，按叙事原文）；没有明确终点填 null。
7. arrived：玩家是否真的到达 to（true/false）。走到门口/门前/台阶下也算到达（此时 to 写门口/门前/台阶这类子地点，不要写 false）；若叙事随后写门开/推门/走进去，to 就写那个地点本身；被拦在半路、没走到、只看见远处 → false。
8. container：to 若在某个已登记地点的内部（进去要先经过它），填那个外层地名；否则 null。
9. quote：必须从叙事里**逐字复制**一句支撑这条轨迹的原文（不得改写、不得拼接、不得加省略号）。
10. 没有任何玩家位移 → {"trajectory": null}。
11. 只输出 JSON，不要解释。

输出 schema：
{"trajectory": {"from": string|null, "to": string|null, "arrived": true|false, "container": string|null, "quote": string} | null}"""

TRAJ_KEYS = ("from", "to", "arrived", "container", "quote")


def _format_known_places(known_places) -> str:
    parts: list[str] = []
    for item in list(known_places or [])[:MAX_KNOWN_PLACES]:
        if isinstance(item, dict):
            name = _text(item.get("name"))
            parent = _text(item.get("parent"))
            subs = [_text(x) for x in (item.get("subplaces") or []) if _text(x)]
        else:
            name, parent, subs = _text(item), "", []
        if not name:
            continue
        bits = []
        if parent:
            bits.append("父：" + parent)
        if subs:
            bits.append("子：" + "、".join(subs))
        parts.append(name + (f"（{'；'.join(bits)}）" if bits else ""))
    return "、".join(parts) or "（无）"


def build_messages(current_place, known_places, player_input, narrative) -> list[dict]:
    """轨迹抽取提示词：整段叙事 + 已知地点层级 + 玩家请求（先验，不是证据）。"""
    user = (f"当前地点（仅参考，可作 from 的先验，不能否定移动）："
            f"{_text(current_place) or '（未知）'}\n"
            f"已知地点（父/子）：{_format_known_places(known_places)}\n"
            f"玩家请求（只是意图，不是证据）：{_text(player_input)[:MAX_REQUEST_CHARS]}\n"
            f"KP 叙事（完整原文；引号内为对白）：\n{_text(narrative)}")
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


def quote_in_text(quote, kp_text) -> bool:
    """quote 是否逐字命中该轮叙事（只容忍空白差异）。"""
    q = _text(quote)
    if not q:
        return False
    if q in _text(kp_text):
        return True
    return bool(_norm_ws(q)) and _norm_ws(q) in _norm_ws(kp_text)


def parse_output(raw_text, kp_text) -> dict:
    """解析轨迹 JSON：``{json_ok, ok, traj, error, quote_ok}``。

    · quote 必须逐字命中叙事；命中不了 → 整条轨迹作废；
    · ``to`` 为空或 ``arrived=false`` → 轨迹保留，但 ``writable=False``（P3）。
    """
    out = {"json_ok": False, "ok": False, "traj": None, "error": "",
           "quote_ok": False, "writable": False}
    blob = extract_json_object(raw_text or "")
    if blob is None:
        out["error"] = "no_json_object"
        return out
    try:
        obj = json.loads(blob)
    except Exception as e:      # noqa: BLE001
        out["error"] = f"json_error:{type(e).__name__}"
        return out
    if not isinstance(obj, dict) or "trajectory" not in obj:
        out["error"] = "missing:trajectory"
        return out
    out["json_ok"] = True
    traj = obj.get("trajectory")
    if traj is None:
        out["ok"] = True
        return out
    if not isinstance(traj, dict):
        out["error"] = "type:trajectory"
        return out
    missing = [k for k in TRAJ_KEYS if k not in traj]
    if missing:
        out["error"] = "missing:" + ",".join(missing)
        return out
    for key in ("from", "to", "container"):
        val = traj.get(key)
        if val is not None and not isinstance(val, str):
            out["error"] = f"type:{key}"
            return out
    if not isinstance(traj.get("arrived"), bool):
        out["error"] = "type:arrived"
        return out
    if not isinstance(traj.get("quote"), str):
        out["error"] = "type:quote"
        return out
    clean = {"from": _text(traj.get("from")) or None,
             "to": _text(traj.get("to")) or None,
             "arrived": bool(traj.get("arrived")),
             "container": _text(traj.get("container")) or None,
             "quote": _text(traj.get("quote"))}
    if not quote_in_text(clean["quote"], kp_text):
        out["error"] = "quote_not_verbatim"
        return out
    out["quote_ok"] = True
    out["traj"] = clean
    out["ok"] = True
    out["writable"] = bool(clean["to"]) and bool(clean["arrived"])
    return out


def trajectory_writable(traj) -> bool:
    """P3：有 to 且 arrived=true 才允许写；其余一个字都不写。"""
    if not isinstance(traj, dict):
        return False
    return bool(_text(traj.get("to"))) and bool(traj.get("arrived"))


# ============================================================
# 树路径（注入值：节点 + 父链）
# ============================================================
def place_path(state, name: str = "") -> str:
    """当前地点的树路径（``海边灯塔 / 塔身 / 灯室``）；无树 → 名字本身。

    ``PLACE_PATH_SCOPED=1`` 时当前节点取 ``graph.placement``（id），路径由父链拼——
    同名多义（门口）不再显示/解析成第一个同名节点的路径；关态逐字现状。
    """
    target = _text(name)
    try:
        from coc import place_tree as _pt
    except Exception:      # noqa: BLE001 - 本体层不可用按单名
        return target
    nodes: dict = {}
    try:
        nodes = _pt.load_nodes(state) or {}
    except Exception:      # noqa: BLE001
        nodes = {}
    if not nodes:
        return target
    if not target:
        try:
            now = state.get_data("clock", "now", None) or {}
            target = _text((now or {}).get("place"))
        except Exception:      # noqa: BLE001
            target = ""
    try:
        scoped = bool(_pt.path_scoped_enabled())
    except Exception:      # noqa: BLE001 - 开关面异常按关态
        scoped = False
    if scoped:
        pid = ""
        try:
            graph = _pt._sg().load_graph(state) or {}
            pid = _text(graph.get("placement"))
        except Exception:      # noqa: BLE001 - 图坏档按无 id
            pid = ""
        row = dict(nodes.get(pid) or {}) if pid else {}
        if not row and target:
            try:
                row, _how = _pt._lookup_by_name(nodes, target)
            except Exception:      # noqa: BLE001
                row = {}
        if row:
            path = _pt.node_path(nodes, row.get("id"))
            if path:
                return path
        return target
    if not target:
        return ""
    row = {}
    try:
        row, _how = _pt._lookup_by_name(nodes, target)
    except Exception:      # noqa: BLE001
        row = {}
    if not row:
        row = next((r for r in nodes.values()
                    if _text(r.get("name")) == target), {})
    if not row:
        return target
    chain: list[str] = []
    seen: set[str] = set()
    cur = dict(row)
    while cur and _text(cur.get("id")) and _text(cur.get("id")) not in seen:
        seen.add(_text(cur.get("id")))
        nm = _text(cur.get("name"))
        if nm:
            chain.append(nm)
        pid = _text(cur.get("parent_id"))
        cur = dict(nodes.get(pid) or {}) if pid else {}
    if not chain:
        return target
    return " / ".join(reversed(chain))


def place_id_for(state, name: str) -> str:
    """名字 → 树节点 id（未登记 → 空）。"""
    s = _text(name)
    if not s:
        return ""
    try:
        from coc import place_tree as _pt
        nodes = _pt.load_nodes(state) or {}
        row, _how = _pt._lookup_by_name(nodes, s)
        return _text((row or {}).get("id"))
    except Exception:      # noqa: BLE001
        return ""


def note_written(state, round_no: int, path: str) -> dict:
    """写入成功后交给注入状态机（新轨迹原文已进上下文）。"""
    return _place_inject.note_trajectory(state, round_no, path)
