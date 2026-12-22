# -*- coding: utf-8 -*-
"""verifier 地点类型遮蔽修复测试+ 共享。

1. ``place_tree.apply_write``：细类型优先（``place_type`` 先于
   ``frame_type``）；``microplace=True`` 时节点类型落 micro 走
   ``target_micro_not_resident`` 不写；threshold 非 resident；普通 room 兼容；
2. ``location_verifier.apply_write``：把 gate 的 microplace/threshold 语义
   转成明确 ``place_type`` 传给 ``place_tree.apply_write``（不猜无类型 gate）；
3. 不跑 100、不打包；只用内存 StateStore，不写存档/日志/__pycache__。

4. 三套提示词/流水线轨迹提示含 ``place_type``；parse_output 可选 place_type
   校验枚举（缺省→unknown、非法→parse_error）；
5. gate 记录 place_type（缺省→unknown）；
6. ``apply_write`` 传 ``require_place_type=True``；``place_tree.apply_write``
   require=True 新建前空/unknown/not_place 不写，micro 不写、threshold 非
   resident、region/site/room 可写，已有节点复用不受影响；
7. 完整 verifier 路径 unknown/micro/room。

运行：``python -X utf8 -B tests/test_verifier_place_type.py``

边界（不做）：不改 P0/mention_backfill、共享分类/P2、fact_link、召回、前缀、
事实、旧档。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许内存产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from coc import location_verifier as lv  # noqa: E402
from coc import place_tree  # noqa: E402
from coc import scene_graph  # noqa: E402
from engine import extract_route as er  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def _new_state(place_name: str, round_no: int = 1):
    state = StateStore()
    state.set_round(round_no)
    for type_name in ("scene_graph", "clock", "place_tree",
                      "location_verifier"):
        try:
            if type_name not in state.list_types():
                state.register_type(type_name)
        except Exception:      # noqa: BLE001
            pass
    state.set_data("clock", "now",
                   {"day": 1, "slot": "夜间", "place": place_name},
                   source="test")
    state.create_entity(
        "pc", {"core": {"name": "林远", "possessions": []}}, source="test")
    graph = {"places": {}, "portals": {}, "placement": ""}
    place = scene_graph.create_place_entity(
        state, graph, place_name, 0, "已有地点。", source="test")
    pid = str((place or {}).get("id") or "")
    graph["placement"] = pid
    graph["placement_name"] = place_name
    scene_graph.save_graph(state, graph)
    return state, graph, pid


def _entities_named(state: StateStore, name: str) -> list[dict]:
    out = []
    for ent in state.list_entities(only_world=False):
        core = ((ent.get("data") or {}).get("core") or {})
        if core.get("name") == name:
            out.append(ent)
    return out


def _place_tree_rows(state: StateStore) -> dict:
    try:
        rows = state.get_data("place_tree", "places", {}) or {}
    except Exception:      # noqa: BLE001 - 未注册/关态按空
        return {}
    return dict(rows) if isinstance(rows, dict) else {}


def _row_named(state: StateStore, name: str) -> dict:
    for row in _place_tree_rows(state).values():
        if isinstance(row, dict) and row.get("name") == name:
            return dict(row)
    return {}


def _report_for(dest: str, *, microplace: bool = False) -> dict:
    gate = {
        "would_write": True,
        "destination": dest,
        "from_scene": "七号仓库",
        "to_scene": dest,
        "passage": {"type": "none", "owner_scene": None},
        "crossed_scene_boundary": True,
        "microplace": bool(microplace),
        "microplace_word": "墙角" if microplace else "",
        "microplace_target": "墙角" if microplace else "",
        "microplace_anchor": dest if microplace else "",
    }
    return {
        "gate": gate,
        "pred": {"evidence": f"你走到{dest}。"},
        "current_place": "七号仓库",
    }


def test_direct_fine_type_priority() -> None:
    print("\n[1] 直接 apply_write：细类型优先，micro 不落 room")
    # 1.1 place_type=micro + frame_type=place（不靠 microplace 标志）
    state, graph, pid = _new_state("七号仓库", round_no=1)
    out = place_tree.apply_write(
        state, graph, round_no=1,
        target={"name": "书房", "type": "place"},
        from_id=pid, from_name="七号仓库",
        kp_text="你走到书房。", place_type="micro")
    check("place_type=micro + frame_type=place → 不写（target_micro_not_resident）",
          out.get("written") is False
          and out.get("reason") == "target_micro_not_resident"
          and out.get("node_type") == "micro",
          repr(out))
    check("place_type=micro + frame_type=place → 不落 room 实体/本体行",
          _entities_named(state, "书房") == []
          and _row_named(state, "书房") == {},
          f"rows={_place_tree_rows(state)!r}")
    # 1.2 microplace=True（不带 place_type）同样落 micro 不写
    state2, graph2, pid2 = _new_state("七号仓库", round_no=2)
    out2 = place_tree.apply_write(
        state2, graph2, round_no=2,
        target={"name": "书房", "type": "place"},
        from_id=pid2, from_name="七号仓库",
        kp_text="你走到书房。", microplace=True)
    check("microplace=True → 节点类型 micro、不写",
          out2.get("written") is False
          and out2.get("reason") == "target_micro_not_resident"
          and out2.get("node_type") == "micro",
          repr(out2))
    check("microplace=True → 不落 room 实体/本体行",
          _entities_named(state2, "书房") == []
          and _row_named(state2, "书房") == {},
          f"rows={_place_tree_rows(state2)!r}")


def test_verifier_microplace_not_room() -> None:
    print("\n[2] 完整 verifier 路径：microplace=True 不落 room")
    state, graph, pid = _new_state("七号仓库", round_no=3)
    report = _report_for("书房", microplace=True)
    calls: list[dict] = []
    orig = place_tree.apply_write

    def _wrapped(*args, **kwargs):
        calls.append(dict(kwargs))
        return orig(*args, **kwargs)

    place_tree.apply_write = _wrapped
    try:
        out = lv.apply_write(state, 3, report, kp_text="你走到书房。")
    finally:
        place_tree.apply_write = orig
    kw = calls[0] if calls else {}
    check("verifier 调 place_tree.apply_write 且 place_type=micro / require=True",
          len(calls) == 1 and kw.get("place_type") == "micro"
          and kw.get("microplace") is True
          and kw.get("require_place_type") is True,
          repr(calls))
    check("完整 verifier 路径 microplace=True → 不写（target_micro_not_resident）",
          out.get("written") is False
          and out.get("reason") == "target_micro_not_resident"
          and (out.get("tree") or {}).get("node_type") == "micro",
          repr(out))
    check("完整 verifier 路径 microplace=True → 不落 room 实体/本体行",
          _entities_named(state, "书房") == []
          and _row_named(state, "书房") == {},
          f"rows={_place_tree_rows(state)!r}")


def test_threshold_not_room() -> None:
    print("\n[3] threshold 不落 room（非 resident）")
    state, graph, pid = _new_state("七号仓库", round_no=4)
    out = place_tree.apply_write(
        state, graph, round_no=4,
        target={"name": "侧门", "type": "place"},
        from_id=pid, from_name="七号仓库",
        kp_text="你走到七号仓库的侧门。", place_type="threshold")
    row = _row_named(state, "侧门")
    check("place_type=threshold + frame_type=place → 节点类型 threshold",
          out.get("node_type") == "threshold"
          and row.get("type") == "threshold"
          and row.get("resident") is False,
          f"out={out!r} row={row!r}")
    check("threshold 落点不是 room",
          row.get("type") != "room",
          repr(row))


def test_room_compatible() -> None:
    print("\n[4] 普通 room 兼容")
    state, graph, pid = _new_state("七号仓库", round_no=5)
    out = place_tree.apply_write(
        state, graph, round_no=5,
        target={"name": "书房", "type": "place"},
        from_id=pid, from_name="七号仓库", kp_text="你走到书房。")
    row = _row_named(state, "书房")
    check("无显式 place_type + frame_type=place → 照旧落 room 并写入",
          out.get("written") is True
          and out.get("node_type") == "room"
          and row.get("type") == "room"
          and row.get("resident") is True,
          f"out={out!r} row={row!r}")


def _old_pred_obj(dest: str = "书房", **extra) -> dict:
    obj = {
        "is_pc_movement": True,
        "from_scene": "七号仓库",
        "to_scene": dest,
        "passage": {"type": "none", "owner_scene": None},
        "crossed_scene_boundary": True,
        "movement_type": "enter",
        "destination": dest,
        "result": "success",
        "evidence": "你走进书房",
        "confidence": 0.8,
    }
    obj.update(extra)
    return obj


def test_prompt_and_parse_place_type() -> None:
    print("\n[6] 三套提示词 + parse_output place_type 枚举")
    enum_text = "region|site|room|threshold|micro|not_place|unknown"
    for label, prompt in (
            ("SYSTEM_PROMPT", lv.SYSTEM_PROMPT),
            ("SYSTEM_PROMPT_DERIVED", lv.SYSTEM_PROMPT_DERIVED),
            ("SYSTEM_PROMPT_DERIVED6", lv.SYSTEM_PROMPT_DERIVED6)):
        check(f"{label} 含 place_type 枚举与 resident 说明",
              all(x in prompt for x in
                  ("place_type", enum_text, "能站人", "能到达", "resident")),
              prompt[:200])
    for pt in lv.PLACE_TYPE_ENUM:
        parsed = lv.parse_output(json.dumps(
            _old_pred_obj(place_type=pt), ensure_ascii=False))
        check(f"parse_output place_type={pt} 合法",
              parsed.get("schema_ok") is True
              and (parsed.get("obj") or {}).get("place_type") == pt,
              repr(parsed)[:260])
    missing = lv.parse_output(json.dumps(
        _old_pred_obj(), ensure_ascii=False))
    check("缺省 place_type → unknown（不猜 room）",
          missing.get("schema_ok") is True
          and (missing.get("obj") or {}).get("place_type") == "unknown",
          repr(missing)[:260])
    blank = lv.parse_output(json.dumps(
        _old_pred_obj(place_type=" "), ensure_ascii=False))
    null = lv.parse_output(json.dumps(
        _old_pred_obj(place_type=None), ensure_ascii=False))
    check("空/null place_type → unknown",
          blank.get("schema_ok") is True
          and (blank.get("obj") or {}).get("place_type") == "unknown"
          and null.get("schema_ok") is True
          and (null.get("obj") or {}).get("place_type") == "unknown",
          f"blank={blank!r} null={null!r}")
    bad = lv.parse_output(json.dumps(
        _old_pred_obj(place_type="hall"), ensure_ascii=False))
    check("非法 place_type → parse_error（enum:place_type），不伪造",
          bad.get("schema_ok") is False
          and bad.get("parse_error") == "enum:place_type"
          and bad.get("obj") is None,
          repr(bad))
    badtype = lv.parse_output(json.dumps(
        _old_pred_obj(place_type=123), ensure_ascii=False))
    check("非字符串 place_type → parse_error（type:place_type）",
          badtype.get("schema_ok") is False
          and badtype.get("parse_error") == "type:place_type",
          repr(badtype))
    old = {k: os.environ.pop(k, None) for k in
           ("LOC_DERIVE_BOUNDARY", "LOC_CONTAINER_FIELD")}
    os.environ["LOC_DERIVE_BOUNDARY"] = "1"
    try:
        derived = {"is_pc_movement": True, "destination": "书房",
                   "result": "success", "evidence": "你走进书房",
                   "confidence": 0.8, "place_type": "room"}
        d_room = lv.parse_output(json.dumps(derived, ensure_ascii=False))
        derived.pop("place_type")
        d_missing = lv.parse_output(json.dumps(derived, ensure_ascii=False))
        check("派生 5 字段 + place_type 解析 / 缺省 unknown",
              d_room.get("schema_ok") is True
              and (d_room.get("obj") or {}).get("place_type") == "room"
              and d_missing.get("schema_ok") is True
              and (d_missing.get("obj") or {}).get("place_type") == "unknown",
              f"room={d_room!r} missing={d_missing!r}")
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_place_tree_require_place_type_fail_closed() -> None:
    print("\n[7] place_tree require_place_type fail-closed / 类型可写")
    for idx, (label, pt) in enumerate((("空", None), ("unknown", "unknown"),
                                       ("not_place", "not_place"))):
        state, graph, pid = _new_state("七号仓库", round_no=10 + idx)
        kwargs = {} if pt is None else {"place_type": pt}
        out = place_tree.apply_write(
            state, graph, round_no=10 + idx,
            target={"name": "书房", "type": "place"},
            from_id=pid, from_name="七号仓库", kp_text="你走进书房。",
            require_place_type=True, **kwargs)
        expect = "place_type_not_place" if pt == "not_place" \
            else "place_type_required"
        check(f"require=True place_type={label} → 新建前不写",
              out.get("written") is False and out.get("reason") == expect
              and _entities_named(state, "书房") == []
              and _row_named(state, "书房") == {},
              repr(out))
    state, graph, pid = _new_state("七号仓库", round_no=13)
    out = place_tree.apply_write(
        state, graph, round_no=13, target={"name": "书房", "type": "place"},
        from_id=pid, from_name="七号仓库", kp_text="你走进书房。",
        place_type="micro", require_place_type=True)
    check("require=True place_type=micro → 不写（micro 不驻留）",
          out.get("written") is False
          and out.get("reason") == "target_micro_not_resident"
          and _entities_named(state, "书房") == []
          and _row_named(state, "书房") == {},
          repr(out))
    for idx, pt in enumerate(("region", "site", "room")):
        state, graph, pid = _new_state("七号仓库", round_no=20 + idx)
        out = place_tree.apply_write(
            state, graph, round_no=20 + idx,
            target={"name": "书房", "type": "place"},
            from_id=pid, from_name="七号仓库", kp_text="你走进书房。",
            place_type=pt, require_place_type=True)
        row = _row_named(state, "书房")
        check(f"require=True place_type={pt} → 可写 resident",
              out.get("written") is True and out.get("node_type") == pt
              and row.get("type") == pt and row.get("resident") is True,
              f"out={out!r} row={row!r}")
    state, graph, pid = _new_state("七号仓库", round_no=30)
    out = place_tree.apply_write(
        state, graph, round_no=30, target={"name": "侧门", "type": "place"},
        from_id=pid, from_name="七号仓库",
        kp_text="你走到七号仓库的侧门。", place_type="threshold",
        require_place_type=True)
    row = _row_named(state, "侧门")
    check("require=True place_type=threshold → 可写且非 resident",
          out.get("written") is True and out.get("node_type") == "threshold"
          and row.get("type") == "threshold"
          and row.get("resident") is False,
          f"out={out!r} row={row!r}")
    # 已有节点复用不受 require_place_type 影响（即使新请求 place_type=unknown）。
    state, graph, pid = _new_state("七号仓库", round_no=40)
    scene_graph.create_place_entity(state, graph, "书房", 0, "已有地点。",
                                    source="test")
    scene_graph.save_graph(state, graph)
    out = place_tree.apply_write(
        state, graph, round_no=40, target={"name": "书房", "type": "place"},
        from_id=pid, from_name="七号仓库", kp_text="你走进书房。",
        place_type="unknown", require_place_type=True)
    check("已有节点复用不被 require_place_type 误伤",
          out.get("written") is True and out.get("resolved") is True
          and out.get("reason") == "updated",
          repr(out))
    # 默认 require_place_type=False：旧直接调用行为逐项保持（未知回落 room）。
    state, graph, pid = _new_state("七号仓库", round_no=50)
    out = place_tree.apply_write(
        state, graph, round_no=50, target={"name": "书房", "type": "place"},
        from_id=pid, from_name="七号仓库", kp_text="你走进书房。",
        place_type="unknown")
    row = _row_named(state, "书房")
    check("默认 require_place_type=False 保持旧行为（未知→frame_type→room）",
          out.get("written") is True and out.get("node_type") == "room"
          and row.get("type") == "room" and row.get("resident") is True,
          f"out={out!r} row={row!r}")


class _FakeLLM:
    def __init__(self, text: str):
        self.text = text

    async def stream_chat(self, messages, tools=None, **kwargs):
        yield {"type": "delta", "text": self.text}
        yield {"type": "finish_stop"}


def _run_verifier_old(round_no: int, place_type) -> tuple:
    state, _graph, _pid = _new_state("七号仓库", round_no=round_no)
    pred = _old_pred_obj(dest="书房")
    if place_type is not None:
        pred["place_type"] = place_type
    raw = json.dumps(pred, ensure_ascii=False)
    rule = {"round": round_no, "request": {"dest": "书房"}}
    rep = asyncio.run(lv.run_verifier(
        state, round_no, player_input="我走进书房。",
        kp_text="你走进书房。", llm=_FakeLLM(raw), rule=rule,
        current_place="七号仓库", known_places=[], write=True, save=False))
    return state, rep


def test_full_verifier_place_type_path() -> None:
    print("\n[8] 完整 verifier 路径：unknown/micro/room")
    keys = ("LOC_INTENT_PIPELINE", "LOC_DERIVE_BOUNDARY",
            "LOC_CONTAINER_FIELD", "LOC_GATE_BY_DEST")
    saved_env = {k: os.environ.pop(k, None) for k in keys}
    old_pipe = getattr(config, "LOC_INTENT_PIPELINE", None)
    config.LOC_INTENT_PIPELINE = False
    try:
        state, rep = _run_verifier_old(60, None)
        gate = rep.get("gate") or {}
        write = rep.get("write") or {}
        check("unknown：gate 记录 place_type=unknown",
              gate.get("place_type") == "unknown", repr(gate)[:300])
        check("unknown：不落 room（fail-closed）",
              gate.get("would_write") is True
              and write.get("written") is False
              and write.get("reason") == "place_type_required"
              and _entities_named(state, "书房") == []
              and _row_named(state, "书房") == {},
              f"gate={gate.get('place_type')!r} write={write!r}")
        state, rep = _run_verifier_old(61, "micro")
        gate = rep.get("gate") or {}
        write = rep.get("write") or {}
        check("micro：gate 记录 place_type=micro 且不落 room",
              gate.get("place_type") == "micro"
              and write.get("written") is False
              and write.get("reason") == "target_micro_not_resident"
              and _entities_named(state, "书房") == []
              and _row_named(state, "书房") == {},
              f"gate={gate.get('place_type')!r} write={write!r}")
        state, rep = _run_verifier_old(62, "room")
        gate = rep.get("gate") or {}
        write = rep.get("write") or {}
        row = _row_named(state, "书房")
        clock_place = (state.get_data("clock", "now", {}) or {}).get("place")
        check("room：gate 记录 place_type=room 且写入 room/resident",
              gate.get("place_type") == "room"
              and write.get("written") is True
              and write.get("reason") == "updated"
              and row.get("type") == "room"
              and row.get("resident") is True
              and len(_entities_named(state, "书房")) == 1
              and clock_place == "书房",
              f"gate={gate.get('place_type')!r} write={write!r} row={row!r} clock={clock_place!r}")
    finally:
        if old_pipe is not None:
            config.LOC_INTENT_PIPELINE = old_pipe
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _schema_line(prompt: str) -> str:
    """取系统提示里「输出 schema：」后的第一条（实际 JSON 输出 schema）。"""
    marker = "输出 schema："
    idx = prompt.find(marker)
    if idx < 0:
        return ""
    rest = prompt[idx + len(marker):].lstrip("\n ")
    return rest.splitlines()[0].strip() if rest else ""


def test_location_schema_messages_place_type() -> None:
    print("\n[9] intent_pipeline 实际输出 schema 含 place_type")
    from coc import intent_pipeline as ip
    enum_text = "region|site|room|threshold|micro|not_place|unknown"
    token = '"place_type": "' + enum_text + '"'
    base_prompt = ip.SYSTEM_PROMPT
    base_schema = _schema_line(base_prompt)
    check("intent_pipeline 本体系统提示未被改动（schema 仍无 place_type）",
          "place_type" not in base_schema, base_schema)
    msgs = lv._location_schema_messages({
        "current_place": "七号仓库",
        "known_places": [{"name": "七号仓库", "parent": "", "subplaces": []}],
        "player_input": "我走进书房。",
        "narrative": "你走进书房。",
    })
    sys_content = ""
    if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
        sys_content = str(msgs[0].get("content") or "")
    schema = _schema_line(sys_content)
    check("_location_schema_messages 系统提示是 system 角色且有实际输出 schema",
          bool(sys_content) and schema.startswith('{"trajectory": {')
          and schema.endswith('} | null}'),
          schema)
    check("JSON schema 的 trajectory 对象内含 place_type 枚举（非只追加 hint）",
          token in schema
          and "} | null}" in schema
          and schema.index(token) < schema.index("} | null}"),
          schema)
    check("保留 PLACE_TYPE_FIELD_HINT 字段说明",
          lv.PLACE_TYPE_FIELD_HINT in sys_content,
          lv.PLACE_TYPE_FIELD_HINT)
    check("_location_schema_messages 不改 intent_pipeline.SYSTEM_PROMPT",
          ip.SYSTEM_PROMPT == base_prompt, "prompt mutated")


def _traj_raw(place_type=..., *, extra=None) -> str:
    traj = {
        "from": "七号仓库",
        "to": "书房",
        "arrived": True,
        "container": None,
        "quote": "你走进书房。",
    }
    if place_type is not ...:
        traj["place_type"] = place_type
    if isinstance(extra, dict):
        traj.update(extra)
    return json.dumps({"trajectory": traj}, ensure_ascii=False)


def test_location_schema_parse_place_type() -> None:
    print("\n[10] location schema parse：缺省→unknown / 非法→错误 / 合法保留")
    ctx = {"kp_text": "你走进书房。"}
    missing = lv._location_schema_parse(_traj_raw(), None, ctx)
    missing_traj = ((missing.meta or {}).get("trajectory") or {})
    missing_payload = (missing.proposals[0].payload
                       if missing.proposals else {})
    check("parse 缺省 place_type → unknown（不猜 room）",
          missing.ok is True and not missing.error
          and missing_traj.get("place_type") == "unknown"
          and missing_payload.get("place_type") == "unknown",
          f"ok={missing.ok} err={missing.error!r} traj={missing_traj!r}")
    null_rep = lv._location_schema_parse(_traj_raw(None), None, ctx)
    blank_rep = lv._location_schema_parse(_traj_raw(" "), None, ctx)
    check("parse null/空 place_type → unknown",
          null_rep.ok is True
          and ((null_rep.meta or {}).get("trajectory") or {}).get(
              "place_type") == "unknown"
          and blank_rep.ok is True
          and ((blank_rep.meta or {}).get("trajectory") or {}).get(
              "place_type") == "unknown",
          f"null={null_rep.error!r}/{null_rep.meta!r} "
          f"blank={blank_rep.error!r}/{blank_rep.meta!r}")
    bad = lv._location_schema_parse(_traj_raw("hall"), None, ctx)
    check("parse 非法 place_type → 错误（enum:place_type），不产提案",
          bad.ok is False and bad.error == "enum:place_type"
          and bad.proposals == [],
          f"ok={bad.ok} err={bad.error!r} proposals={len(bad.proposals)}")
    bad_type = lv._location_schema_parse(_traj_raw(123), None, ctx)
    check("parse 非字符串 place_type → 错误（type:place_type）",
          bad_type.ok is False and bad_type.error == "type:place_type"
          and bad_type.proposals == [],
          f"ok={bad_type.ok} err={bad_type.error!r} "
          f"proposals={len(bad_type.proposals)}")
    all_ok = True
    detail = []
    for pt in lv.PLACE_TYPE_ENUM:
        rep = lv._location_schema_parse(_traj_raw(pt), None, ctx)
        traj = ((rep.meta or {}).get("trajectory") or {})
        payload = rep.proposals[0].payload if rep.proposals else {}
        if not (rep.ok is True and not rep.error
                and traj.get("place_type") == pt
                and payload.get("place_type") == pt):
            all_ok = False
            detail.append(f"{pt}: ok={rep.ok} err={rep.error!r} "
                          f"traj={traj.get('place_type')!r} "
                          f"payload={payload.get('place_type')!r}")
    check("parse 合法 place_type 枚举全部保留",
          all_ok, "; ".join(detail))


def test_pipeline_unknown_fail_closed() -> None:
    print("\n[11] intent_pipeline 完整路径：缺省 place_type → unknown fail-closed")
    keys = ("LOC_INTENT_PIPELINE", "LOC_DERIVE_BOUNDARY",
            "LOC_CONTAINER_FIELD", "LOC_GATE_BY_DEST",
            "LOC_INTENT_FULL_NARRATIVE")
    saved_env = {k: os.environ.pop(k, None) for k in keys}
    old_pipe = getattr(config, "LOC_INTENT_PIPELINE", None)
    config.LOC_INTENT_PIPELINE = True
    raw = _traj_raw()
    rule = {"round": 70, "request": {"dest": "书房"}}
    try:
        state, _graph, _pid = _new_state("七号仓库", round_no=70)
        er.set_user_interactions([{
            "type": "pc.interaction",
            "payload": {"operation": "move", "modality": "asserted",
                        "completion": "attempted", "destination": "书房",
                        "target": "书房"},
            "quote": "我走进书房。",
            "modality": "asserted",
        }], round_no=70, player_input="我走进书房。")
        rep = asyncio.run(lv.run_verifier(
            state, 70, player_input="我走进书房。",
            kp_text="你走进书房。", llm=_FakeLLM(raw), rule=rule,
            current_place="七号仓库", known_places=[], write=True,
            save=False))
        gate = rep.get("gate") or {}
        write = rep.get("write") or {}
        traj = rep.get("trajectory") or {}
        check("intent_pipeline 缺省 place_type → trajectory/gate 记 unknown",
              traj.get("place_type") == "unknown"
              and gate.get("place_type") == "unknown",
              f"traj={traj!r} gate={gate.get('place_type')!r}")
        check("intent_pipeline unknown：would_write 但 fail-closed 不落 room",
              gate.get("would_write") is True
              and write.get("written") is False
              and write.get("reason") == "place_type_required"
              and _entities_named(state, "书房") == []
              and _row_named(state, "书房") == {},
              f"write={write!r} entities={_entities_named(state, '书房')!r}")
    finally:
        er.clear_user_interactions()
        if old_pipe is not None:
            config.LOC_INTENT_PIPELINE = old_pipe
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_explicit_switch_fallback() -> None:
    print("\n[5] 显式 PLACE_TREE_ENABLED=0 回退行为不变")
    old = getattr(config, "PLACE_TREE_ENABLED", None)
    config.PLACE_TREE_ENABLED = False
    try:
        state, graph, pid = _new_state("七号仓库", round_no=6)
        out = place_tree.apply_write(
            state, graph, round_no=6,
            target={"name": "书房", "type": "place"},
            from_id=pid, from_name="七号仓库", kp_text="你走到书房。")
        check("place_tree.apply_write 显式关 → disabled、不写",
              out.get("reason") == "disabled"
              and out.get("written") is False
              and _entities_named(state, "书房") == [],
              repr(out))
        state2, _graph2, _pid2 = _new_state("七号仓库", round_no=7)
        out2 = lv.apply_write(
            state2, 7, _report_for("书房", microplace=False),
            kp_text="你走到书房。")
        check("verifier 显式关 → 回退 scene_graph 原写入路径",
              out2.get("written") is True
              and len(_entities_named(state2, "书房")) == 1
              and _place_tree_rows(state2) == {},
              f"out={out2!r} rows={_place_tree_rows(state2)!r}")
    finally:
        if old is not None:
            config.PLACE_TREE_ENABLED = old


def main() -> int:
    old_tree = getattr(config, "PLACE_TREE_ENABLED", None)
    config.PLACE_TREE_ENABLED = True
    try:
        print("verifier 地点类型遮蔽修复：")
        test_direct_fine_type_priority()
        test_verifier_microplace_not_room()
        test_threshold_not_room()
        test_room_compatible()
        test_explicit_switch_fallback()
        test_prompt_and_parse_place_type()
        test_place_tree_require_place_type_fail_closed()
        test_full_verifier_place_type_path()
        test_location_schema_messages_place_type()
        test_location_schema_parse_place_type()
        test_pipeline_unknown_fail_closed()
    finally:
        if old_tree is not None:
            config.PLACE_TREE_ENABLED = old_tree
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\nverifier 地点类型遮蔽 · {passed}/{total} 通过")
    if passed != total:
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  FAIL: {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
