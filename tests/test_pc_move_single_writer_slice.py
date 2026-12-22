# -*- coding: utf-8 -*-
"""PC 移动单写者收口 · 地点唯一写入面验收。

  1. LOCATION_VERIFIER_WRITE 缺省 True（不设环境变量）；显式 0 可回退；
  2. 默认开态：scene_graph.verifier_write_mode() 为 True，2.16 规则臂只产候选、
     不落库（clock/Place/Transfer/graph.placement 一字不动）；
  3. 默认开态 verifier 2.17 是唯一地点写面：一轮真实 process_round 中
     clock/Transfer/Place 只由 location_verifier 写，Transfer 同轮恰 1 条，
     无重复、无按预期语义之外的 round_idempotent；
  4. 规则臂「手电」不再成为地点：即使规则候选 target=手电 且 KP 含「手电」，
     最终地点来自 verifier 轨迹（灯塔），手电只保留物品身份；
  5. 菜单/网关计数不变：KP 菜单 14 件、网关 25 件、不含 gen__note_location。

运行：``python -X utf8 -B tests/test_pc_move_single_writer_slice.py``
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
os.environ.pop("LOCATION_VERIFIER_WRITE", None)
os.environ["ENGINE_MOCK"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc import scene_graph as _sg  # noqa: E402
from coc import location_verifier as _lv  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

# 复现 332 后 50 轮里的规则臂误写场景：玩家输入触发规则请求（exit 尾句
# 「来」被解析不出 → 兜底命中物品「手电」），KP 叙事含「手电」构成到达证据。
FLASHLIGHT_INPUT = (
    "我掀开皮角，指尖扣住那团拱起的东西两侧，慢慢往泥外托。"
    "它比那截白东西粗短，带着一层湿滑的韧，我用两只手护着它从皮底下"
    "退出来，举到手电正下方，让它自己亮出来。"
)
FLASHLIGHT_KP = (
    "你从皮底下把那团东西托起来。举着手电，光落在它身上。"
    "手电往前绞了一下，光偏进灌木底下。"
)
# verifier 意图流水线（P2）的轨迹：规则候选指向「手电」，语义轨迹写「灯塔」。
NARRATIVE = "你举着手电，沿着街巷快步走向灯塔，海风迎面吹来。"
QUOTE = "你举着手电，沿着街巷快步走向灯塔"
TRAJ_JSON = json.dumps({
    "trajectory": {
        "from": "小径拐角",
        "to": "灯塔",
        "arrived": True,
        "place_type": "room",
        "container": None,
        "quote": QUOTE,
    }
}, ensure_ascii=False)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def _script():
    """Mock 剧本：轨迹抽取返回灯塔轨迹；KP 主调用返回含「手电」的叙事。"""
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


def _seed_flashlight_state(engine, sid: str = "") -> str:
    """起始地点「小径拐角」+ 已登记物品「手电」（复现误写前置）。

    ``process_round`` 轮首会从会话档 restore 状态；有 sid 时同步落盘，
    否则只在当前 state 上生效（离线直接调 ``evaluate_round`` 的口径）。
    """
    state = engine.state
    state.create_entity("item", {"core": {"name": "手电"}}, source="test")
    place_id = state.create_entity("place", {"core": {"name": "小径拐角"}},
                                   source="test")
    now = dict(state.get_data("clock", "now", {}) or {})
    now["place"] = "小径拐角"
    state.set_data("clock", "now", now, source="test")
    if "scene_graph" not in state.list_types():
        state.register_type("scene_graph")
    graph = dict(state.get_data("scene_graph", "graph", {}) or {})
    graph["placement"] = place_id
    state.set_data("scene_graph", "graph", graph, source="test")
    if sid:
        engine._save_session(sid, history=[], round_no=0)
    return place_id


def _tool_names(tools: list[dict]) -> list[str]:
    return [str(((t or {}).get("function") or {}).get("name") or "")
            for t in tools]


def _place_names(engine) -> list[str]:
    names = []
    for ent in engine.state.list_entities(only_world=False) or []:
        if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
            names.append(str(((ent.get("data") or {}).get("core") or {})
                             .get("name") or ""))
    return names


def _env_value(value: str | None) -> bool:
    """子进程 import config：验证缺省 / 显式 env 极性。"""
    env = dict(os.environ)
    env.pop("LOCATION_VERIFIER_WRITE", None)
    if value is not None:
        env["LOCATION_VERIFIER_WRITE"] = value
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); "
            "import config; "
            "print(json.dumps(bool(config.LOCATION_VERIFIER_WRITE)))")
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code, str(ROOT)],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=120,
    )
    try:
        return bool(json.loads(proc.stdout.decode("utf-8", "replace").strip()))
    except Exception:      # noqa: BLE001
        return bool(proc.returncode == 0)


async def _run_round(engine, sid: str, player_input: str) -> list[dict]:
    events = []
    async for ev in engine.process_round(sid, player_input):
        events.append(ev)
    return events


def main() -> int:
    print("PC 移动单写者收口 · 地点唯一写入面：")

    # 1. 开关缺省与极性
    check("config.LOCATION_VERIFIER_WRITE 缺省 True",
          config.LOCATION_VERIFIER_WRITE is True,
          f"got={config.LOCATION_VERIFIER_WRITE!r}")
    check("scene_graph.verifier_write_mode() 缺省 True（B=1 ∧ WRITE=1）",
          _sg.verifier_write_mode() is True,
          "verifier_write_mode()=False")
    check("location_verifier.enabled()/write_enabled() 缺省 True",
          _lv.enabled() is True and _lv.write_enabled() is True,
          f"enabled={_lv.enabled()} write={_lv.write_enabled()}")
    check("无 env 子进程 import：LOCATION_VERIFIER_WRITE 缺省 True",
          _env_value(None) is True, "缺省仍为 False")
    check("显式 env LOCATION_VERIFIER_WRITE=0 可回退（子进程 import）",
          _env_value("0") is False, "env=0 仍为 True")
    check("显式 env LOCATION_VERIFIER_WRITE=1 开启（子进程 import）",
          _env_value("1") is True, "env=1 仍为 False")

    # 2. 规则臂 2.16 隔离：只产候选，不落库
    with tempfile.TemporaryDirectory(prefix="pc-move-sw-rule-") as tmp:
        engine = _build_engine(tmp)
        _new_game(engine)
        place_id = _seed_flashlight_state(engine)
        state = engine.state
        before_clock = dict(state.get_data("clock", "now", {}) or {})
        before_graph = dict(state.get_data("scene_graph", "graph", {}) or {})
        before_places = sorted(_place_names(engine))
        before_transfers = list(state.get_data("scene_graph", "transfers", [])
                                or [])
        report = _sg.evaluate_round(
            state, 17, player_input=FLASHLIGHT_INPUT, kp_text=FLASHLIGHT_KP)
        cand = report.get("candidate") if isinstance(
            report.get("candidate"), dict) else {}
        check("2.16 规则臂：decision=verifier_pending（只产候选）",
              str(report.get("decision") or "") == "verifier_pending"
              and str(report.get("reason") or "") == "verifier_write_arm",
              f"decision={report.get('decision')!r} "
              f"reason={report.get('reason')!r}")
        check("2.16 规则臂候选 target=手电（复现误写输入）",
              str(cand.get("target") or "") == "手电"
              and str(cand.get("from") or "") == "小径拐角",
              json.dumps(cand, ensure_ascii=False)[:260])
        check("2.16 规则臂 updated=False",
              bool(report.get("updated")) is False,
              f"updated={report.get('updated')!r}")
        check("2.16 不写 clock.now.place（仍为小径拐角）",
              dict(state.get_data("clock", "now", {}) or {}) == before_clock
              and str((state.get_data("clock", "now", {}) or {})
                      .get("place") or "") == "小径拐角",
              str(state.get_data("clock", "now", {}) or {}))
        check("2.16 不建 Place（place 实体仍只有小径拐角）",
              sorted(_place_names(engine)) == before_places
              and "手电" not in _place_names(engine),
              f"places={_place_names(engine)}")
        check("2.16 不写 Transfer（transfers 为空）",
              list(state.get_data("scene_graph", "transfers", []) or [])
              == before_transfers,
              str(state.get_data("scene_graph", "transfers", []) or []))
        check("2.16 不改 graph.placement",
              str((state.get_data("scene_graph", "graph", {}) or {})
                  .get("placement") or "") == place_id
              and str((state.get_data("scene_graph", "graph", {}) or {})
                      .get("placement") or "")
              == str(before_graph.get("placement") or ""),
              str(state.get_data("scene_graph", "graph", {}) or {})[:260])

        # 3. 显式 WRITE=0 开关极性（运行时 patch，恢复后不留污）
        saved = bool(getattr(config, "LOCATION_VERIFIER_WRITE", True))
        try:
            config.LOCATION_VERIFIER_WRITE = False
            check("显式 WRITE=0：verifier_write_mode()=False",
                  _sg.verifier_write_mode() is False,
                  "verifier_write_mode() 仍为 True")
        finally:
            config.LOCATION_VERIFIER_WRITE = saved

    # 4. 完整一轮：verifier 唯一写 + Transfer 不重复 + 手电不成为地点
    with tempfile.TemporaryDirectory(prefix="pc-move-sw-round-") as tmp:
        engine = _build_engine(tmp)
        menu = _tool_names(engine.kp_tools())
        gw = _tool_names(engine.gateway.openai_tools())
        check("KP 菜单 1 件（Phase7 后只留 query_state；不含 gen__note_location）",
              len(menu) == 1 and "gen__note_location" not in menu,
              f"menu={len(menu)} has_note={'gen__note_location' in menu}")
        check("网关 25 件（B=1 缺省不注册 gen__note_location）",
              len(gw) == 25 and "gen__note_location" not in gw,
              f"gw={len(gw)} has_note={'gen__note_location' in gw}")

        sid = _new_game(engine)
        _seed_flashlight_state(engine, sid)
        events = asyncio.run(_run_round(engine, sid, FLASHLIGHT_INPUT))
        kinds = [e.get("type") for e in events]
        check("后台轮完成（process_round 产出 done）",
              "done" in kinds, f"kinds={kinds[:15]}")
        state = engine.state

        sg_last = state.get_data("scene_graph", "last", {}) or {}
        sg_cand = sg_last.get("candidate") if isinstance(
            sg_last.get("candidate"), dict) else {}
        check("2.16 规则臂本轮只产候选（verifier_pending / target=手电）",
              str(sg_last.get("decision") or "") == "verifier_pending"
              and str(sg_cand.get("target") or "") == "手电"
              and bool(sg_last.get("updated")) is False,
              json.dumps({"decision": sg_last.get("decision"),
                          "target": sg_cand.get("target"),
                          "updated": sg_last.get("updated")},
                         ensure_ascii=False))

        clock = dict(state.get_data("clock", "now", {}) or {})
        check("verifier 唯一写：PC 地点更新为灯塔（不是手电）",
              str(clock.get("place") or "") == "灯塔",
              f"place={clock.get('place')!r}")

        lv_last = state.get_data("location_verifier", "last", {}) or {}
        lv_write = (lv_last.get("write") if isinstance(
            lv_last.get("write"), dict) else {}) or {}
        check("verifier 写入报告：applied=True / source=location_verifier",
              bool(lv_last.get("write_arm")) is True
              and bool(lv_last.get("pipeline")) is True
              and bool(lv_write.get("applied")) is True
              and str(lv_write.get("source") or "") == "location_verifier"
              and str(lv_write.get("reason") or "") == "updated",
              json.dumps(lv_write, ensure_ascii=False)[:300])
        check("verifier 写入非幂等拒绝（write.idempotent=False）",
              bool(lv_write.get("idempotent")) is False
              and "round_idempotent" not in json.dumps(
                  lv_last, ensure_ascii=False),
              json.dumps(lv_write, ensure_ascii=False)[:260])

        transfers = state.get_data("scene_graph", "transfers", []) or []
        rows = [r for r in transfers
                if isinstance(r, dict) and int(r.get("round") or 0) == 1]
        check("Transfer 不重复：round=1 恰 1 条",
              len(rows) == 1 and len(transfers) == 1,
              f"round1_rows={len(rows)} all={len(transfers)}")
        row = rows[0] if rows else {}
        check("Transfer 来自 location_verifier 单写面（不是 scene_graph）",
              str(row.get("source") or "") == "location_verifier"
              and str(row.get("to") or "") == "灯塔"
              and str(row.get("from") or "") == "小径拐角"
              and str(row.get("from_id") or "") != "",
              json.dumps(row, ensure_ascii=False)[:320])

        place_names = _place_names(engine)
        check("规则臂「手电」不会成为地点（place 实体无手电、有灯塔）",
              "手电" not in place_names and "灯塔" in place_names,
              f"places={place_names}")
        flashlight_items = [
            ent for ent in (state.list_entities(only_world=False) or [])
            if isinstance(ent, dict) and str(ent.get("type") or "") == "item"
            and str(((ent.get("data") or {}).get("core") or {})
                    .get("name") or "") == "手电"
        ]
        check("「手电」仍保留物品身份（未变成 place）",
              len(flashlight_items) == 1,
              f"items={len(flashlight_items)}")

        trace = []
        for ev in events:
            if ev.get("type") == "round_end":
                trace.extend(ev.get("trace") or [])
        trace_details = [str(t.get("detail") or "") for t in trace
                         if isinstance(t, dict)]
        check("trace 无非预期 round_idempotent",
              not any("round_idempotent" in d for d in trace_details),
              "; ".join(d for d in trace_details
                        if "round_idempotent" in d)[:240])
        check("trace 无 transfer_persist_failed",
              not any("transfer_persist_failed" in d for d in trace_details),
              "; ".join(d for d in trace_details
                        if "transfer_persist_failed" in d)[:240])
        sg_events = [str(t.get("event") or "") for t in trace
                     if isinstance(t, dict)
                     and str(t.get("module") or "") == "scene_graph"]
        check("规则臂只留候选 trace（无 scene_graph_transfer）",
              "scene_graph_verifier_candidate" in sg_events
              and "scene_graph_transfer" not in sg_events,
              f"scene_graph_events={sg_events[:12]}")
        check("verifier 写入 trace 留痕（location_verifier_write）",
              any(isinstance(t, dict)
                  and str(t.get("module") or "") == "location_verifier"
                  and str(t.get("event") or "") == "location_verifier_write"
                  for t in trace),
              json.dumps([t for t in trace if isinstance(t, dict)
                          and str(t.get("module") or "") == "location_verifier"],
                         ensure_ascii=False)[:300])

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
