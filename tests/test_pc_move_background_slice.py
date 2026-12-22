# -*- coding: utf-8 -*-
"""架构收口第一切片 · PC移动后台流水线验收

  1. LOC_INTENT_PIPELINE 缺省 True（不设环境变量）；
  2. KP 菜单不含 gen__note_location（菜单 14 件）；PC 移动收口（B 缺省 1）后
     B=1 时 game_loop 不注册该工具（网关 25 件），显式 B=0 回退保留注册；
  3. 提示词不再要求 KP 调 gen__note_location，改为后台按叙事/移动意图更新
     地点；其他工具说明保留；
  4. 后台 move intent + KP 叙事触发 PC 地点更新（真实 process_round 路径）；
  5. 无新写面：仍走既有 location_verifier.apply_write 写面（clock /
     scene_graph / 既有 typed_data），网关工具面不变；
  6. 异常不阻断：轨迹抽取 LLM 异常 → 地点不变、本轮仍 done。

运行：``python -X utf8 -B tests/test_pc_move_background_slice.py``
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("LOC_INTENT_PIPELINE", None)
os.environ["ENGINE_MOCK"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402
from coc import intent_pipeline as _ip  # noqa: E402
from coc import location_verifier as _lv  # noqa: E402

PHASE = "地点由后台按叙事/移动意图更新"
NARRATIVE = "你沿着街巷快步走向灯塔，海风迎面吹来。"
TRAJ_JSON = json.dumps({
    "trajectory": {
        "from": "码头",
        "to": "灯塔",
        "arrived": True,
        "place_type": "site",
        "container": None,
        "quote": "你沿着街巷快步走向灯塔",
    }
}, ensure_ascii=False)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def _tool_names(tools: list[dict]) -> list[str]:
    return [str(((t or {}).get("function") or {}).get("name") or "")
            for t in tools]


def _script(traj_raises: bool = False):
    """Mock 剧本：轨迹抽取调用返回固定 JSON；KP 主调用返回固定叙事。"""
    async def backend(client, messages):
        blob = "\n".join(str(m.get("content") or "") for m in messages)
        if "叙事事实抽取器" in blob:
            if traj_raises:
                raise RuntimeError("trajectory boom")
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


def _build_engine(tmp: str, traj_raises: bool = False):
    engine = build_coc_engine(
        llm=LLMClient(mock_backend=_script(traj_raises),
                      error_hints=config.ERROR_HINTS),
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


def _clock_now(engine) -> dict:
    return dict(engine.state.get_data("clock", "now", {}) or {})


def _clock_place(engine) -> str:
    return str((engine.state.get_data("clock", "now", {}) or {})
               .get("place", "") or "")


async def _run_round(engine, sid: str, player_input: str) -> list[dict]:
    events = []
    async for ev in engine.process_round(sid, player_input):
        events.append(ev)
    return events


def main() -> int:
    print("架构收口第一切片 · PC移动后台流水线：")

    # 1. 缺省开关
    check("config.LOC_INTENT_PIPELINE 缺省 True",
          config.LOC_INTENT_PIPELINE is True,
          f"got={config.LOC_INTENT_PIPELINE!r}")
    check("config.LOCATION_SCENE_GRAPH_ENABLED 缺省 True（PC 移动收口）",
          config.LOCATION_SCENE_GRAPH_ENABLED is True,
          f"got={config.LOCATION_SCENE_GRAPH_ENABLED!r}")
    check("intent_pipeline.enabled() 缺省 True",
          _ip.enabled() is True, "enabled()=False")
    check("location_verifier.enabled()/write_enabled() 缺省 True",
          _lv.enabled() is True and _lv.write_enabled() is True,
          f"enabled={_lv.enabled()} write={_lv.write_enabled()}")

    # 3. 提示词（Phase8 static 清理：不再承载工具/后台操作说明）
    prompt = (ROOT / "prompts" / "kp_general.txt").read_text(encoding="utf-8")
    recheck = (ROOT / "prompts" / "kp_general_recheck.txt").read_text(
        encoding="utf-8")
    check("kp_general 不含 gen__note_location",
          "gen__note_location" not in prompt, "still present")
    check("kp_general_recheck 不含 note_location",
          "note_location" not in recheck, "still present")
    check("两份提示词不再承载地点工具/后台操作说明",
          PHASE not in prompt and PHASE not in recheck
          and "gen__query_state" not in prompt
          and "gen__query_state" not in recheck,
          f"general={PHASE in prompt} recheck={PHASE in recheck}")
    check("static 保留身份/文风/叙事边界（工具面由菜单/schema 承载）",
          all(s in prompt for s in
              ("我是一位经验丰富的守秘人（KP）", "【世界物理】", "【表达】"))
          and all(s in recheck for s in
                  ("我是一位经验丰富的守秘人（KP）", "【世界物理】", "【身份与表达】")))

    with tempfile.TemporaryDirectory(prefix="pc-move-bg-") as tmp:
        engine = _build_engine(tmp)
        menu = _tool_names(engine.kp_tools())
        gw = _tool_names(engine.gateway.openai_tools())
        check("KP 菜单不含 gen__note_location",
              "gen__note_location" not in menu, f"menu={menu}")
        check("KP 菜单 1 件 / 网关 25 件（Phase7 后；B=1 缺省不注册 note_location）",
              len(menu) == 1 and len(gw) == 25,
              f"menu={len(menu)} gw={len(gw)}")
        check("B=1 缺省：网关不注册 gen__note_location（单写面让位）",
              not engine.gateway.has_tool("gen__note_location"),
              "gateway still has gen__note_location under B=1")

        sid = _new_game(engine)
        events = asyncio.run(_run_round(engine, sid, "我走向灯塔。"))
        kinds = [e.get("type") for e in events]
        check("后台轮完成（process_round 产出 done）",
              "done" in kinds, f"kinds={kinds[:15]}")
        check("move intent + KP 叙事 → clock.now.place 更新为灯塔",
              _clock_place(engine) == "灯塔",
              f"place={_clock_place(engine)!r}")
        check("Intent 流水线状态机记下新轨迹（既有 typed_data）",
              (engine.state.get_data("intent_pipeline", "current", {}) or {})
              .get("last_path") == "灯塔",
              str(engine.state.get_data("intent_pipeline", "current", {}) or {}))
        check("既有写面幂等标记落 location_verifier（非新写面）",
              int(engine.state.get_data("location_verifier", "write_round", 0)
                  or 0) >= 1,
              str(engine.state.get_data("location_verifier",
                                       "write_round", 0)))

    # 6. 异常不阻断
    with tempfile.TemporaryDirectory(prefix="pc-move-bg-err-") as tmp:
        engine = _build_engine(tmp, traj_raises=True)
        sid = _new_game(engine)
        before_now = _clock_now(engine)
        events = asyncio.run(_run_round(engine, sid, "我走向灯塔。"))
        kinds = [e.get("type") for e in events]
        check("轨迹抽取异常不阻断本轮（仍产出 done）",
              "done" in kinds, f"kinds={kinds[:15]}")
        check("轨迹抽取异常时未写地点（clock 未推进，无写轮标记）",
              _clock_now(engine) == before_now
              and _clock_place(engine) != "灯塔"
              and not engine.state.get_data("location_verifier",
                                            "write_round", 0),
              f"now={_clock_now(engine)!r} place={_clock_place(engine)!r} "
              f"write_round={engine.state.get_data('location_verifier', 'write_round', 0)!r}")

    # 5. 无新写面（静态：intent_pipeline 不直接写 state）
    ip_src = (ROOT / "coc" / "intent_pipeline.py").read_text(encoding="utf-8")
    check("无新写面：intent_pipeline 不直接写 state（写面仍走既有 apply_write）",
          all(tok not in ip_src for tok in
              ("set_data(", "write_foundation(", "create_entity(",
               "clear_data(")),
          "intent_pipeline directly writes state")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
