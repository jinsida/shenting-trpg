# -*- coding: utf-8 -*-
"""PC 移动收口 · scene_graph 持久化验收。

  1. LOCATION_SCENE_GRAPH_ENABLED 缺省 True（不设环境变量）；显式 0 可回退；
  2. B=1 缺省时 scene_graph 模块装配、scene_graph typed_data 类型注册；
  3. 后台 PC 移动（Intent 流水线 + 既有 apply_arrival_write）真落库：
     clock.now.place / Transfer（transfers 行，含 PC 与随身物品）/
     graph.placement / place 实体，同轮只有 1 条 Transfer（不双写）；
     LOCATION_VERIFIER_WRITE 缺省 1 后写面来源为 location_verifier（单写者）；
  4. 成功写轮不再出现 transfer_persist_failed（trace 无该告警）；
  5. 显式 B=0 回退：scene_graph 模块/类型不注册，gen__note_location 保留注册。

运行：``python -X utf8 -B tests/test_pc_move_scene_graph_slice.py``
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("LOC_INTENT_PIPELINE", None)
os.environ.pop("LOCATION_SCENE_GRAPH_ENABLED", None)
os.environ["ENGINE_MOCK"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc import scene_graph as _sg  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

NARRATIVE = "你沿着街巷快步走向灯塔，海风迎面吹来。"
TRAJ_JSON = json.dumps({
    "trajectory": {
        "from": "码头",
        "to": "灯塔",
        "arrived": True,
        "place_type": "room",
        "container": None,
        "quote": "你沿着街巷快步走向灯塔",
    }
}, ensure_ascii=False)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def _script():
    """Mock 剧本：轨迹抽取返回固定 JSON；KP 主调用返回固定叙事。"""
    async def backend(client, messages):
        blob = "\n".join(str(m.get("content") or "") for m in messages)
        if "叙事事实抽取器" in blob:
            async for ev in client.emit(TRAJ_JSON):
                yield ev
            return
        if "守秘人" in blob:
            async for ev in client.emit(NARRATIVE):
                yield ev
            return
        async for ev in coc_mock.mock_stream(client, messages):
            yield ev
    return backend


def _build_engine(tmp: str):
    engine = build_coc_engine(
        llm=LLMClient(mock_backend=_script(), error_hints=config.ERROR_HINTS),
        saves_dir=tmp,
    )
    for cls in MODULE_CLASSES:
        mod = cls()
        mod.default_enabled = True
        engine.register_module(mod)
    engine.get_module("module_config_parser").load_config()
    return engine


def _new_game(engine) -> str:
    stats = engine.rules.roll_stats()
    return engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "聆听": 50},
    })


def _tool_names(tools: list[dict]) -> list[str]:
    return [str(((t or {}).get("function") or {}).get("name") or "")
            for t in tools]


async def _run_round(engine, sid: str, player_input: str) -> list[dict]:
    events = []
    async for ev in engine.process_round(sid, player_input):
        events.append(ev)
    return events


def _place_entity(engine, place_id: str) -> dict:
    for ent in engine.state.list_entities(only_world=False) or []:
        if isinstance(ent, dict) and ent.get("id") == place_id:
            return ent
    return {}


def _config_with_env(value: str) -> bool:
    """子进程显式设 env 后 import config，验证开关极性（缺省/显式 0 回退）。"""
    env = dict(os.environ)
    env["LOCATION_SCENE_GRAPH_ENABLED"] = value
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); "
            "import config; "
            "print(json.dumps(bool(config.LOCATION_SCENE_GRAPH_ENABLED)))")
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code, str(ROOT)],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=120,
    )
    try:
        return bool(json.loads(proc.stdout.decode("utf-8", "replace").strip()))
    except Exception:      # noqa: BLE001
        return bool(proc.returncode == 0)


def main() -> int:
    print("PC 移动收口 · scene_graph 持久化：")

    # 1. 开关缺省与极性
    check("config.LOCATION_SCENE_GRAPH_ENABLED 缺省 True",
          config.LOCATION_SCENE_GRAPH_ENABLED is True,
          f"got={config.LOCATION_SCENE_GRAPH_ENABLED!r}")
    check("scene_graph.enabled() 缺省 True",
          _sg.enabled() is True, "scene_graph.enabled()=False")
    check("显式 env LOCATION_SCENE_GRAPH_ENABLED=0 可回退（子进程 import）",
          _config_with_env("0") is False,
          "env=0 仍为 True")
    check("显式 env LOCATION_SCENE_GRAPH_ENABLED=1 开启（子进程 import）",
          _config_with_env("1") is True,
          "env=1 仍为 False")

    with tempfile.TemporaryDirectory(prefix="pc-move-sg-") as tmp:
        engine = _build_engine(tmp)

        # 2. B=1 装配：模块 + 类型注册
        check("B=1 缺省：scene_graph 模块已装配（总线 29 模块 = 26 + scene_graph + recall_contract + location_authority）",
              engine.get_module("scene_graph") is not None
              and len(engine.bus.all_modules()) == 29,
              f"has_sg={engine.get_module('scene_graph') is not None} "
              f"modules={len(engine.bus.all_modules())}")
        check("B=1 缺省：scene_graph 状态类型已注册（Transfer 落库前置）",
              "scene_graph" in engine.state.list_types(),
              str(sorted(engine.state.list_types().keys())))

        menu = _tool_names(engine.kp_tools())
        gw = _tool_names(engine.gateway.openai_tools())
        check("KP 菜单 1 件（Phase7 后只留 query_state；不含 gen__note_location）",
              len(menu) == 1 and "gen__note_location" not in menu,
              f"menu={len(menu)} has_note={'gen__note_location' in menu}")
        check("网关 25 件（B=1 缺省不注册 gen__note_location）",
              len(gw) == 25 and "gen__note_location" not in gw,
              f"gw={len(gw)} has_note={'gen__note_location' in gw}")

        # 3/4. 一轮真实 process_round：Transfer 真落库、无 transfer_persist_failed
        sid = _new_game(engine)
        events = asyncio.run(_run_round(engine, sid, "我走向灯塔。"))
        kinds = [e.get("type") for e in events]
        check("后台轮完成（process_round 产出 done）",
              "done" in kinds, f"kinds={kinds[:15]}")

        clock = dict(engine.state.get_data("clock", "now", {}) or {})
        check("PC 地点（clock.now.place）更新为灯塔",
              str(clock.get("place") or "") == "灯塔",
              f"place={clock.get('place')!r}")

        transfers = engine.state.get_data("scene_graph", "transfers", []) or []
        rows = [r for r in transfers
                if isinstance(r, dict) and int(r.get("round") or 0) == 1]
        check("Transfer 真落库（scene_graph.transfers 有 round=1 行）",
              len(rows) == 1,
              f"round1_rows={len(rows)} all={len(transfers)}")
        row = rows[0] if rows else {}
        check("Transfer 行含 PC / 去向 / 随身物品 / 来源（非空壳）",
              str(row.get("to") or "") == "灯塔"
              and bool(str(row.get("pc_id") or ""))
              and bool(str(row.get("actor") or ""))
              and isinstance(row.get("possessions"), list)
              and bool(row.get("possessions"))
              and str(row.get("source") or "") == "location_verifier",
              json.dumps(row, ensure_ascii=False)[:260])

        graph = engine.state.get_data("scene_graph", "graph", {}) or {}
        placement_id = str(graph.get("placement") or "")
        place_ent = _place_entity(engine, placement_id)
        check("图状态落库：placement 指向已登记 place（灯塔）",
              bool(placement_id)
              and str(place_ent.get("type") or "") == "place"
              and str(((place_ent.get("data") or {}).get("core") or {})
                      .get("name") or "") == "灯塔",
              f"placement={placement_id} ent={str(place_ent)[:160]}")

        trace = []
        for ev in events:
            if ev.get("type") == "round_end":
                trace.extend(ev.get("trace") or [])
        warn_details = [str(t.get("detail") or "") for t in trace
                        if isinstance(t, dict)]
        check("成功写轮无 transfer_persist_failed（trace 无该告警）",
              not any("transfer_persist_failed" in d for d in warn_details),
              "; ".join(d for d in warn_details
                        if "transfer_persist_failed" in d)[:240])
        check("Transfer 持久化 trace 留痕（location_verifier 唯一写面）",
              any(isinstance(t, dict)
                  and str(t.get("module") or "") == "location_verifier"
                  and str(t.get("event") or "") == "location_verifier_write"
                  for t in trace),
              json.dumps([t for t in trace if isinstance(t, dict)
                          and str(t.get("module") or "") == "location_verifier"],
                         ensure_ascii=False)[:300])

    # 5. 显式 B=0 回退：模块/类型不注册，note_location 保留注册
    #    AUTHORITY 缺省 1 时 note_location 也按单写面移除（与 B 无关）；为保留
    #    B=0 回退语义，本块内同时显式关 authority（开关法，测试后还原）。
    saved = bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", True))
    saved_auth = bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", True))
    try:
        config.LOCATION_SCENE_GRAPH_ENABLED = False
        config.LOCATION_AUTHORITY_ENABLED = False
        with tempfile.TemporaryDirectory(prefix="pc-move-sg-off-") as tmp:
            engine = _build_engine(tmp)
            check("B=0 回退：scene_graph 模块不装配（总线 27 模块 = 26 + recall_contract）",
                  engine.get_module("scene_graph") is None
                  and len(engine.bus.all_modules()) == 27,
                  f"has_sg={engine.get_module('scene_graph') is not None} "
                  f"modules={len(engine.bus.all_modules())}")
            check("B=0 回退：scene_graph 类型不注册",
                  "scene_graph" not in engine.state.list_types(),
                  str(sorted(engine.state.list_types().keys())))
            check("B=0 回退：gen__note_location 保留注册（网关 26 件）",
                  len(engine.gateway.openai_tools()) == 26
                  and engine.gateway.has_tool("gen__note_location"),
                  f"gw={len(engine.gateway.openai_tools())} "
                  f"has_note={engine.gateway.has_tool('gen__note_location')}")
    finally:
        config.LOCATION_SCENE_GRAPH_ENABLED = saved
        config.LOCATION_AUTHORITY_ENABLED = saved_auth

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
