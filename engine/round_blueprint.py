# -*- coding: utf-8 -*-
"""RoundBlueprint 最小切片：程序从 state 生成只读紧凑蓝图。

依据：审计 / M2 合同（docs/ARCHITECTURE.md 第七节）：
  · 蓝图是程序对象：由引擎按 state 快照确定性装配，不调 LLM、不写 state；
  · 生成前后 ``state_hash`` 必须不变（本模块在生成前后各算一次并硬校验）；
  · 状态四模式 ``holding / placement / entity / condition`` 与蓝图同源，
    ``gen__query_state`` 的这四类返回必须是蓝图字段子集；
  · provenance 由程序填写；本次不做 AI 补注（``ai_augmented=False``），未来
    若启用补注必须带模型/轮次 provenance 且不得回写状态。

边界：
  · 只读 StateStore 公开读口（list_entities / get_entity / get_data / snapshot）；
  · 不 import coc（engine 层反向依赖红线），不注册工具、不注入上下文、不写文件；
  · 异常按「缺省/空」处理（有序度），不把坏档放大成整轮失败。
"""
from __future__ import annotations

import copy
import hashlib
import json

from engine.entity_names import entity_name
from engine.narrative.fact_sheet import present_groups

# 四状态模式 + 五只读册子通道（与 coc/trunk_tools.py 的 gen__query_state 同源）。
STATE_QUERY_MODES = ("holding", "placement", "entity", "condition")
READ_CONTEXT_CHANNELS = (
    "pc_profile", "foundation", "content", "npc_location", "history",
)
QUERY_STATE_MODES = STATE_QUERY_MODES + READ_CONTEXT_CHANNELS

# 蓝图层对象顶层字段（紧凑蓝图）。
BLUEPRINT_FIELDS = ("scene", "time", "pc", "target", "query", "provenance", "budget")

# 状态四模式返回字段必须落在下列集合内（= 蓝图字段子集）。
PC_FIELDS = (
    "found", "id", "name", "hp", "hp_max", "san", "san_max", "status",
    "conditions", "possessions", "reason",
)
TARGET_FIELDS = (
    "found", "id", "type", "name", "brief", "placement", "status",
    "reason", "candidates",
)

_KIND_TYPES = {
    "person": ("pc", "npc"),
    "pc": ("pc",),
    "npc": ("npc",),
    "item": ("item",),
    "place": ("place",),
}


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_text(value) -> str:
    return "" if value is None else str(value)


def _core(entity) -> dict:
    if not isinstance(entity, dict):
        return {}
    return _as_dict(_as_dict(entity.get("data")).get("core"))


def _entities(state) -> list[dict]:
    try:
        rows = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆：坏档按空表
        try:
            rows = state.list_entities() or []
        except Exception:  # noqa: BLE001
            rows = []
    return [e for e in rows if isinstance(e, dict)]


def _first_pc(state):
    for ent in _entities(state):
        if _as_text(ent.get("type")) == "pc":
            return ent
    return None


def _safe_get_data(state, type_name: str, key: str, default):
    try:
        value = state.get_data(type_name, key, default)
    except Exception:      # noqa: BLE001 - 只读防呆
        return default
    return default if value is None else value


def state_hash(state) -> str:
    """整份 state 快照的确定性哈希（只读；不写 audit、不改 state）。"""
    snap = state.snapshot()
    payload = json.dumps(snap, ensure_ascii=False, sort_keys=True,
                         default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ============================================================
# 只读投影（query_state 四状态模式与蓝图共用同源实现）
# ============================================================
def _pc_conditions(core: dict) -> list[str]:
    """PC ``core.conditions`` → 条件名列表（保序去重；设备记录不算条件）。

    口径与 ``coc.conditions.list_conditions`` 一致：``kind == "equipment"``
    的记录不是条件；engine 层不 import coc，故就地做同一只读过滤。
    """
    raw = core.get("conditions")
    if not isinstance(raw, (list, tuple)):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for rec in raw:
        if not isinstance(rec, dict):
            continue
        if rec.get("kind") == "equipment":
            continue
        name = _as_text(rec.get("name")).strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _pc_possessions(state, core: dict) -> list[str]:
    """PC ``core.possessions``（只存 entity_id）→ 显示名列表（只读投影）。"""
    raw = core.get("possessions")
    if not isinstance(raw, (list, tuple)):
        return []
    names: list[str] = []
    for value in raw:
        eid = _as_text(value).strip()
        if not eid:
            continue
        names.append(entity_name(state, eid) or eid)
    return names


def project_pc(state) -> dict:
    """PC 只读摘要（蓝图 pc 字段；状态四模式返回字段为其子集）。"""
    pc = _first_pc(state)
    if pc is None:
        return {
            "found": False, "id": "", "name": "", "hp": None, "hp_max": None,
            "san": None, "san_max": None, "status": "",
            "conditions": [], "possessions": [], "reason": "no_pc",
        }
    core = _core(pc)
    return {
        "found": True,
        "id": _as_text(pc.get("id")),
        "name": _as_text(core.get("name")),
        "hp": copy.deepcopy(core.get("hp")),
        "hp_max": copy.deepcopy(core.get("hp_max")),
        "san": copy.deepcopy(core.get("san")),
        "san_max": copy.deepcopy(core.get("san_max")),
        "status": _as_text(core.get("status")),
        "conditions": _pc_conditions(core),
        "possessions": _pc_possessions(state, core),
        "reason": "",
    }


def project_holding(state) -> dict:
    """holding 模式：PC 随身持有（返回键 ⊆ PC_FIELDS）。"""
    pc = project_pc(state)
    return {
        "found": pc["found"], "id": pc["id"], "name": pc["name"],
        "possessions": list(pc["possessions"]), "reason": pc["reason"],
    }


def project_condition(state) -> dict:
    """condition 模式：PC 条件名（返回键 ⊆ PC_FIELDS）。"""
    pc = project_pc(state)
    return {
        "found": pc["found"], "id": pc["id"], "name": pc["name"],
        "conditions": list(pc["conditions"]), "reason": pc["reason"],
    }


def _target_not_found(reason: str, candidates=None) -> dict:
    return {
        "found": False, "id": "", "type": "", "name": "", "brief": "",
        "placement": {}, "status": "", "reason": reason,
        "candidates": list(candidates or []),
    }


def _target_from_entity(entity: dict) -> dict:
    data = _as_dict(entity.get("data"))
    core = _core(entity)
    placement = data.get("placement")
    if not isinstance(placement, dict):
        placement = {}
    return {
        "found": True,
        "id": _as_text(entity.get("id")),
        "type": _as_text(entity.get("type")),
        "name": _as_text(core.get("name")),
        "brief": _as_text(core.get("brief")),
        "placement": copy.deepcopy(placement),
        "status": _as_text(core.get("status")),
        "reason": "",
        "candidates": [],
    }


def _resolve_entity(state, ref: str = "", kind: str = ""):
    """按 ID 或精确名称定位实体；未知/歧义不猜。返回 (entity, reason, candidate_ids)。"""
    wanted = _as_text(ref).strip()
    if not wanted:
        return None, "empty_ref", []
    kind_key = _as_text(kind).strip().lower()
    if kind_key and kind_key not in _KIND_TYPES:
        return None, "unknown_kind", []
    allowed = _KIND_TYPES.get(kind_key)
    entities = [e for e in _entities(state)
                if allowed is None or _as_text(e.get("type")) in allowed]
    # ① 精确 ID（全局唯一）
    for ent in entities:
        if _as_text(ent.get("id")) == wanted:
            return ent, "", []
    # ② 精确名称（多个同名 → 歧义）
    hits = [ent for ent in entities
            if _as_text(_core(ent).get("name")).strip() == wanted]
    if not hits:
        return None, "not_found", []
    if len(hits) > 1:
        return None, "ambiguous", [_as_text(ent.get("id")) for ent in hits]
    return hits[0], "", []


def project_entity(state, ref: str = "", kind: str = "") -> dict:
    """entity 模式：实体只读摘要（返回键 ⊆ TARGET_FIELDS）。"""
    ent, reason, candidates = _resolve_entity(state, ref, kind)
    if ent is None:
        return _target_not_found(reason, candidates)
    return _target_from_entity(ent)


def project_placement(state, ref: str = "", kind: str = "") -> dict:
    """placement 模式：实体位置/归属（返回键 ⊆ TARGET_FIELDS）。"""
    full = project_entity(state, ref, kind)
    return {k: full[k] for k in
            ("found", "id", "type", "name", "placement", "reason", "candidates")}


def _current_scene(state) -> tuple[str, str]:
    """当前场景 (id, name)：scene_graph 优先，回退 clock.now.place（与事实清单同源）。"""
    graph = _as_dict(_safe_get_data(state, "scene_graph", "graph", {}))
    pid = _as_text(graph.get("placement")).strip()
    if pid:
        return pid, _as_text(graph.get("placement_name")).strip()
    now = _as_dict(_safe_get_data(state, "clock", "now", {}))
    place = _as_text(now.get("place")).strip()
    if not place:
        return "", ""
    for ent in _entities(state):
        if _as_text(ent.get("type")) != "place":
            continue
        core = _core(ent)
        if (_as_text(ent.get("id")) == place
                or _as_text(core.get("name")).strip() == place):
            return _as_text(ent.get("id")), _as_text(core.get("name")).strip() or place
    return place, place


def project_scene(state) -> dict:
    """当前场景只读投影：id/name/present（在场 NPC 名，与事实清单同源）。"""
    scene_id, scene_name = _current_scene(state)
    try:
        present = list((present_groups(state) or {}).get("present") or [])
    except Exception:      # noqa: BLE001 - 只读防呆
        present = []
    return {
        "id": scene_id,
        "name": scene_name,
        "present": [str(name) for name in present if str(name).strip()],
    }


def project_time(state) -> dict:
    """当前时间只读投影：day/slot（clock.now 子集）。"""
    now = _as_dict(_safe_get_data(state, "clock", "now", {}))
    return {"day": copy.deepcopy(now.get("day")),
            "slot": _as_text(now.get("slot"))}


def project_target(state, target: str = "", player_input: str = "") -> dict:
    """单一目标解析：显式 target 优先；否则从输入里取唯一最长已登记实体名。

    不猜、不语义消解：无命中 → no_target；最长名并列/同名多个 → ambiguous（不选）。
    """
    if _as_text(target).strip():
        return project_entity(state, target)
    text = _as_text(player_input)
    if not text:
        return _target_not_found("no_target")
    hits: list[tuple[int, str, dict]] = []
    for ent in _entities(state):
        if _as_text(ent.get("type")) == "pc":
            continue
        name = _as_text(_core(ent).get("name")).strip()
        if name and name in text:
            hits.append((len(name), name, ent))
    if not hits:
        return _target_not_found("no_target")
    max_len = max(length for length, _name, _ent in hits)
    top = [(name, ent) for length, name, ent in hits if length == max_len]
    if len(top) != 1:
        return _target_not_found(
            "ambiguous", [_as_text(ent.get("id")) for _name, ent in top])
    return _target_from_entity(top[0][1])


# ============================================================
# 蓝图对象 / 渲染
# ============================================================
def render_blueprint(blueprint: dict) -> str:
    """把蓝图对象渲染成注入蓝图层（第 6 层）的紧凑事实文本（不写 state）。"""
    bp = _as_dict(blueprint)
    scene = _as_dict(bp.get("scene"))
    time = _as_dict(bp.get("time"))
    pc = _as_dict(bp.get("pc"))
    target = _as_dict(bp.get("target"))
    lines: list[str] = []

    scene_name = _as_text(scene.get("name")) or _as_text(scene.get("id"))
    if scene_name:
        line = f"场景：{scene_name}"
        present = [str(x) for x in (scene.get("present") or []) if str(x).strip()]
        if present:
            line += "；在场：" + "、".join(present)
        lines.append(line)

    if time.get("day") or time.get("slot"):
        try:
            from clock_text import ai_time_line
            tline = ai_time_line(time)
        except Exception:      # noqa: BLE001 - 只读防呆
            tline = f"第{time.get('day')}天 {time.get('slot')}"
        lines.append("时间：" + tline)

    if pc.get("found"):
        p = f"PC：{_as_text(pc.get('name')) or _as_text(pc.get('id'))}"
        p += (f"｜HP {pc.get('hp')}/{pc.get('hp_max')}"
              f"｜SAN {pc.get('san')}/{pc.get('san_max')}"
              f"｜状态 {_as_text(pc.get('status')) or '—'}")
        possessions = [str(x) for x in (pc.get("possessions") or []) if str(x).strip()]
        if possessions:
            p += "｜随身：" + "、".join(possessions)
        conditions = [str(x) for x in (pc.get("conditions") or []) if str(x).strip()]
        if conditions:
            p += "｜条件：" + "、".join(conditions)
        lines.append(p)

    if target.get("found"):
        t = f"目标：{_as_text(target.get('name')) or _as_text(target.get('id'))}"
        ttype = _as_text(target.get("type"))
        if ttype:
            t += f"（{ttype}）"
        brief = _as_text(target.get("brief")).strip()
        if brief:
            t += f"｜{brief}"
        lines.append(t)

    query = _as_dict(bp.get("query"))
    modes = [str(m) for m in (query.get("modes") or []) if str(m).strip()]
    if modes:
        lines.append("查询：gen__query_state(只读；mode=" + "/".join(modes) + ")")
    return "\n".join(lines)


def build_round_blueprint(state, *, round_no=None, target: str = "",
                          player_input: str = "", budget_limit=None) -> dict:
    """生成一份 RoundBlueprint（程序对象；只读 state）。

    · 生成前后各算一次 ``state_hash``；不一致直接抛错（运行时强制点）；
    · query 句柄列出 ``gen__query_state`` 全部模式（四状态 + 五册子通道）；
    · provenance 固定 ``source=program / ai_augmented=False``。
    """
    before = state_hash(state)
    scene = project_scene(state)
    time = project_time(state)
    pc = project_pc(state)
    tgt = project_target(state, target=target, player_input=player_input)
    round_value = round_no
    if round_value is None:
        try:
            round_value = int(state.get_round())
        except Exception:      # noqa: BLE001 - 只读防呆
            round_value = 0
    if budget_limit is None:
        try:
            import config as _config
            budget_limit = int(_config.CONTEXT_BUDGET.get("blueprint", 800))
        except Exception:      # noqa: BLE001 - 只读防呆
            budget_limit = 800
    blueprint = {
        "scene": scene,
        "time": time,
        "pc": pc,
        "target": tgt,
        "query": {
            "entry": "gen__query_state",
            "modes": list(QUERY_STATE_MODES),
            "channels": list(READ_CONTEXT_CHANNELS),
        },
        "provenance": {
            "source": "program",
            "generator": "engine.round_blueprint",
            "round": int(round_value or 0),
            "state_hash": before,
            "ai_augmented": False,
        },
        "budget": {"limit": int(budget_limit), "chars": 0},
    }
    blueprint["budget"]["chars"] = len(render_blueprint(blueprint))
    after = state_hash(state)
    if after != before:
        raise RuntimeError("RoundBlueprint 生成前后 state_hash 发生变化（禁止写 state）")
    return blueprint
