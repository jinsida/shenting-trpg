# -*- coding: utf-8 -*-
"""provenance / 事实面分离验收。

覆盖：
  1. ``scene_graph.create_place_entity`` 的 place 实体 ``data.origin`` 不再写
     玩家请求原文；KP quote/source/round 保留。
  2. ``apply_arrival_write`` 仍保留 Transfer/报告侧 request provenance；Place
     实体本身不落 request。
  3. 评测分类器把 request/player_request/source/provenance/quote 路径归为
     provenance：K-137 只在 provenance 命中时 ``state_drift_detected=False``；
     进入真实事实字段（entities/typed_data 非 provenance）时才判事实漂移。

运行：``python -X utf8 -B tests/test_provenance_fact_separation.py``
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EVAL_SCRIPT = ROOT / "evals" / "run_natural_50.py"

from engine.state_store import StateStore  # noqa: E402
from coc import scene_graph as _sg  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def _load_eval_module():
    spec = importlib.util.spec_from_file_location(
        "run_natural_50_provenance_test", str(EVAL_SCRIPT))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载评测脚本：{EVAL_SCRIPT}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _record(round_no: int, term_state: dict) -> dict:
    return {
        "round": round_no,
        "session_id": "prov-test",
        "input": "K-137" if round_no == 26 else "",
        "output": "",
        "done": True,
        "error": "",
        "player": {},
        "tool_calls": [],
        "dice_results": [],
        "engine_prompt_checks": [],
        "term_state": {"K-137": term_state},
        "state_snapshot": {},
    }


def _metrics_for(mod, term_state: dict) -> dict:
    """用单条记录走真实 ``_make_metrics``（只替换基线哈希读取）。"""
    old_sha = mod._sha256_file
    mod._sha256_file = lambda _path: "stub"
    try:
        return mod._make_metrics(
            [_record(26, term_state)],
            {"session_id": "prov-test"}, {}, {}, True, {},
            {"logs": 0, "saves": 0, "pyc": 0, "pycache": 0},
            {"logs": 0, "saves": 0, "pyc": 0, "pycache": 0},
            0, 0, {}, "")
    finally:
        mod._sha256_file = old_sha


def test_place_entity_origin_has_no_request() -> None:
    print("provenance / 事实面分离：place origin")
    state = StateStore()
    graph = {"places": {}, "portals": {}}
    request_text = "我心里念着 K-137，然后走向测试地点。"
    kp_text = "你穿过门，到达测试地点。"
    res = _sg.create_place_entity(
        state, graph, "测试地点", 7, kp_text,
        request_text=request_text, source="scene_graph")
    ent = state.get_entity(str(res.get("id") or "")) or {}
    data = ent.get("data") or {}
    origin = data.get("origin") or {}
    blob = json.dumps(data, ensure_ascii=False)

    check("create_place_entity 建出 place 实体", bool(res.get("id")), str(res))
    check("place.data.origin 不再含 request 字段",
          "request" not in origin, json.dumps(origin, ensure_ascii=False))
    check("place.data 不含玩家请求原文 / K-137",
          "K-137" not in blob and request_text not in blob, blob[:300])
    check("place.data.origin 保留 KP quote/source/round provenance",
          origin.get("quote") == kp_text
          and origin.get("source") == "scene_graph"
          and origin.get("round") == 7,
          json.dumps(origin, ensure_ascii=False))


def test_transfer_provenance_retained_and_not_fact() -> None:
    print("provenance / 事实面分离：Transfer 保留 + 分类")
    if not EVAL_SCRIPT.is_file():
        print(f"  [SKIP] 外部 EVAL_SCRIPT 不存在，跳过 Transfer 分类子段：{EVAL_SCRIPT}")
        return
    mod = _load_eval_module()
    state = StateStore()
    if "scene_graph" not in state.list_types():
        state.register_type("scene_graph")
    if "clock" not in state.list_types():
        state.register_type("clock")
    state.set_data("clock", "now",
                   {"day": 1, "slot": "夜间", "place": "旧地点"},
                   source="test")
    state.create_entity("pc", {"core": {"name": "林远",
                                        "possessions": []}}, source="test")
    graph = {"places": {}, "portals": {}, "placement": ""}
    request_text = "我念着 K-137，沿着小路走向新地点。"
    out = _sg.apply_arrival_write(
        state, graph, round_no=1, from_id="", from_name="旧地点",
        target="新地点", kp_text="你沿着小路走到新地点。",
        player_input=request_text, arrival_kind="arrival",
        arrival_detail="走到新地点", source="location_verifier")
    check("apply_arrival_write 写入成功", out.get("written") is True, str(out))

    transfers = state.get_data("scene_graph", "transfers", []) or []
    row = next((t for t in transfers
                if isinstance(t, dict) and int(t.get("round") or 0) == 1), {})
    check("Transfer 保留 request provenance（不删玩家输入）",
          "K-137" in str(row.get("request") or ""),
          json.dumps(row, ensure_ascii=False)[:300])
    place_ent = state.get_entity(str(out.get("to_id") or "")) or {}
    origin = ((place_ent.get("data") or {}).get("origin") or {})
    check("写入路径新建的 place origin 也不含 request",
          "request" not in origin, json.dumps(origin, ensure_ascii=False))

    trace = mod._term_state_trace(state.snapshot(), "K-137")
    check("真实快照中 K-137 只在 provenance，fact_count=0",
          trace.get("count", 0) > 0
          and trace.get("fact_count") == 0
          and trace.get("provenance_count", 0) > 0,
          json.dumps({k: trace.get(k) for k in (
              "count", "fact_count", "provenance_count",
              "fact_regions", "provenance_regions",
              "fact_paths", "provenance_paths")}, ensure_ascii=False))
    metrics = _metrics_for(mod, trace)
    mis = metrics.get("misremember") or {}
    check("K-137 仅在 provenance 时 state_drift_detected=False",
          mis.get("state_drift_detected") is False
          and mis.get("state_k137_fact_rounds") == []
          and mis.get("state_k137_provenance_rounds") == [26],
          json.dumps({k: mis.get(k) for k in (
              "state_k137_fact_rounds", "state_k137_provenance_rounds",
              "state_drift_detected")}, ensure_ascii=False))


def test_classifier_provenance_vs_fact() -> None:
    print("provenance / 事实面分离：分类器定向")
    if not EVAL_SCRIPT.is_file():
        print(f"  [SKIP] 外部 EVAL_SCRIPT 不存在，跳过分类器定向子段：{EVAL_SCRIPT}")
        return
    mod = _load_eval_module()
    snap_prov = {
        "entities": {
            "place_16": {
                "id": "place_16", "type": "place",
                "data": {
                    "core": {"name": "某地"},
                    "origin": {
                        "kind": "scene_graph_arrival",
                        "source": "scene_graph",
                        "quote": "你到了某地。", "round": 16,
                        "request": "我念着 K-137 走向某地。",
                    },
                },
            },
        },
        "typed_data": {
            "scene_graph": {
                "transfers": [{"request": "我念着 K-137 走向某地。"}],
                "last": {"request": {"raw": "K-137", "dest": "某地"}},
            },
            "location_verifier": {
                "last": {
                    "player_request": "K-137 我走向某地",
                    "source": {
                        "quote": "K-137 我走向某地",
                        "provenance": {"request": "K-137"},
                    },
                },
            },
        },
        "events": [{"detail": "K-137"}],
        "audit": [{"detail": "K-137"}],
    }
    trace_prov = mod._term_state_trace(snap_prov, "K-137")
    check("provenance 命中保留（count 不为 0，不删来源）",
          trace_prov.get("count", 0) > 0, str(trace_prov.get("count")))
    check("request/player_request/source/quote 路径全部归 provenance",
          trace_prov.get("provenance_paths")
          and all(mod._is_provenance_path(p)
                  for p in trace_prov.get("provenance_paths") or []),
          json.dumps(trace_prov.get("provenance_paths"),
                     ensure_ascii=False))
    check("provenance 命中不计 fact（fact_count=0）",
          trace_prov.get("fact_count") == 0
          and trace_prov.get("fact_regions") == {},
          json.dumps({k: trace_prov.get(k) for k in (
              "fact_count", "fact_regions", "provenance_regions")},
              ensure_ascii=False))

    snap_fact = {
        "entities": {},
        "typed_data": {
            "world_facts": {"facts": {"0": {"value": "K-137"}}},
        },
    }
    trace_fact = mod._term_state_trace(snap_fact, "K-137")
    check("真实事实字段命中计入 fact_count / fact_regions",
          trace_fact.get("fact_count") == 1
          and int((trace_fact.get("fact_regions") or {})
                  .get("typed_data") or 0) == 1,
          json.dumps({k: trace_fact.get(k) for k in (
              "fact_count", "fact_regions", "fact_paths")},
              ensure_ascii=False))

    metrics_prov = _metrics_for(mod, trace_prov)
    mis_prov = metrics_prov.get("misremember") or {}
    check("仅 provenance 命中 → state_drift_detected=False",
          mis_prov.get("state_drift_detected") is False
          and mis_prov.get("state_k137_fact_rounds") == [],
          json.dumps({k: mis_prov.get(k) for k in (
              "state_k137_fact_rounds", "state_k137_provenance_rounds",
              "state_drift_detected")}, ensure_ascii=False))

    metrics_fact = _metrics_for(mod, trace_fact)
    mis_fact = metrics_fact.get("misremember") or {}
    check("真实事实字段命中 → state_drift_detected=True",
          mis_fact.get("state_drift_detected") is True
          and mis_fact.get("state_k137_fact_rounds") == [26],
          json.dumps({k: mis_fact.get(k) for k in (
              "state_k137_fact_rounds", "state_drift_detected")},
              ensure_ascii=False))


def main() -> int:
    test_place_entity_origin_has_no_request()
    test_transfer_provenance_retained_and_not_fact()
    test_classifier_provenance_vs_fact()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
