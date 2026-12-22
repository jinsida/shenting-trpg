# -*- coding: utf-8 -*-
"""gen__note_location 地点登记校验


覆盖：
  1. 目标 place 是已登记 place 实体（精确名）→ 原逻辑写入 clock.now.place；
  2. 目标 place 是已登记 place 实体（归一：去全部空白 / 剥两端引号）→ 放行；
  3. 未登记地名 → 拒 ``place_not_registered``、不写 clock、不新建实体；
  4. 同名但不是 place（npc）→ 拒 ``place_not_registered``、不写 clock；
  5. 空 place / 纯空白 → 维持原逻辑（updated=False，不写）；
  6. A/B 开关打开时仍为原 no-op（updated=False，不写）。

运行：``python -X utf8 -B tests/test_note_location_authority.py``
只用临时 saves 目录；不联网、不写日志/存档、不碰端口。
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许临时目录产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定（只多落日志）
    pass

from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def brief(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)[:400]
    except (TypeError, ValueError):
        return str(value)[:400]


def _build_engine(tmp: str):
    return build_coc_engine(
        llm=LLMClient(mock_backend=coc_mock.mock_stream,
                      error_hints=config.ERROR_HINTS),
        saves_dir=tmp,
    )


def _ensure_clock(engine, place: str = "旧地点") -> None:
    try:
        engine.state.register_type("clock", 1, "测试用 clock")
    except Exception:      # noqa: BLE001 - 已由装配注册
        pass
    engine.state.set_data("clock", "now",
                          {"day": 1, "slot": "上午", "place": place},
                          source="test")


def _clock_place(engine) -> str:
    return str((engine.state.get_data("clock", "now", {}) or {})
               .get("place", "") or "")


def _run(engine, place: str):
    return asyncio.run(engine.gateway.execute(
        "gen__note_location", {"place": place}))


def main() -> int:
    print("note_location 地点登记校验：")
    saved_a = bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))
    saved_b = bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False))
    config.LOCATION_AUTHORITY_ENABLED = False
    config.LOCATION_SCENE_GRAPH_ENABLED = False
    try:
        with tempfile.TemporaryDirectory(prefix="note-location-") as tmp:
            engine = _build_engine(tmp)
            state = engine.state
            check("gen__note_location 已在网关注册",
                  engine.gateway.has_tool("gen__note_location"))
            _ensure_clock(engine, "旧地点")
            state.create_entity(
                "place", {"core": {"name": "灰港主街", "brief": "测试地点"}},
                source="test")
            state.create_entity(
                "place", {"core": {"name": "灰港码头", "brief": "测试地点"}},
                source="test")
            # 同名但不是 place 的实体：校验必须认 Type=place。
            state.create_entity(
                "npc", {"core": {"name": "灰港教堂", "brief": "测试 NPC"}},
                source="test")

            # 1. 已登记（精确名）→ 原逻辑写
            print("\n[1] 已登记 place（精确名）→ 写 clock")
            engine.state.set_data("clock", "now",
                                  {"day": 1, "slot": "上午",
                                   "place": "旧地点"}, source="test")
            res = _run(engine, "灰港主街")
            check("已登记：updated=True",
                  res.get("updated") is True, brief(res))
            check("已登记：res.place=灰港主街",
                  res.get("place") == "灰港主街", brief(res))
            check("已登记：clock.now.place 已写为灰港主街",
                  _clock_place(engine) == "灰港主街",
                  f"clock={_clock_place(engine)!r}")

            # 2. 已登记（归一：空白 / 引号）→ 放行
            print("\n[2] 已登记 place（归一：去空白/剥两端引号）→ 放行")
            engine.state.set_data("clock", "now",
                                  {"day": 1, "slot": "上午",
                                   "place": "旧地点"}, source="test")
            res = _run(engine, "灰港 主街")
            check("归一（去空白）：updated=True",
                  res.get("updated") is True, brief(res))
            check("归一（去空白）：clock 已写",
                  _clock_place(engine) != "旧地点",
                  f"clock={_clock_place(engine)!r}")

            engine.state.set_data("clock", "now",
                                  {"day": 1, "slot": "上午",
                                   "place": "旧地点"}, source="test")
            res = _run(engine, "「灰港码头」")
            check("归一（剥两端引号）：updated=True",
                  res.get("updated") is True, brief(res))
            check("归一（剥两端引号）：clock 已写",
                  _clock_place(engine) != "旧地点",
                  f"clock={_clock_place(engine)!r}")

            # 3. 未登记 → 拒绝 place_not_registered、零写入
            print("\n[3] 未登记地名 → 拒 place_not_registered、不写 clock")
            engine.state.set_data("clock", "now",
                                  {"day": 1, "slot": "上午",
                                   "place": "旧地点"}, source="test")
            before_places = [e.get("id") for e in state.list_entities(
                only_world=False) if e.get("type") == "place"]
            res = _run(engine, "灰港灯塔")
            check("未登记：updated=False",
                  res.get("updated") is False, brief(res))
            check("未登记：status=rejected / reason=place_not_registered",
                  res.get("status") == "rejected"
                  and res.get("reason") == "place_not_registered", brief(res))
            check("未登记：clock 未写（保留旧地点）",
                  _clock_place(engine) == "旧地点",
                  f"clock={_clock_place(engine)!r}")
            after_places = [e.get("id") for e in state.list_entities(
                only_world=False) if e.get("type") == "place"]
            check("未登记：不新建 place 实体",
                  before_places == after_places,
                  f"before={before_places} after={after_places}")

            # 4. 同名但非 place → 拒绝
            print("\n[4] 同名 npc（非 place）→ 拒 place_not_registered")
            engine.state.set_data("clock", "now",
                                  {"day": 1, "slot": "上午",
                                   "place": "旧地点"}, source="test")
            res = _run(engine, "灰港教堂")
            check("同名 npc：拒 place_not_registered",
                  res.get("reason") == "place_not_registered"
                  and res.get("updated") is False, brief(res))
            check("同名 npc：clock 未写",
                  _clock_place(engine) == "旧地点",
                  f"clock={_clock_place(engine)!r}")

            # 5. 空 place / 纯空白 → 原逻辑
            print("\n[5] 空 place → 原逻辑（不写）")
            engine.state.set_data("clock", "now",
                                  {"day": 1, "slot": "上午",
                                   "place": "旧地点"}, source="test")
            res = _run(engine, "")
            check("空 place：updated=False + 原 note",
                  res.get("updated") is False
                  and "place 为空" in str(res.get("note") or ""), brief(res))
            res2 = _run(engine, "   ")
            check("纯空白：updated=False + 原 note",
                  res2.get("updated") is False
                  and "place 为空" in str(res2.get("note") or ""), brief(res2))
            check("空 place：clock 未写",
                  _clock_place(engine) == "旧地点",
                  f"clock={_clock_place(engine)!r}")

            # 6. A/B 开关打开时维持原 no-op
            print("\n[6] A/B 开关打开 → 原 no-op")
            config.LOCATION_AUTHORITY_ENABLED = True
            try:
                engine.state.set_data("clock", "now",
                                      {"day": 1, "slot": "上午",
                                       "place": "旧地点"}, source="test")
                res = _run(engine, "灰港主街")
                check("A=1：updated=False（no-op）",
                      res.get("updated") is False
                      and "reason" not in res, brief(res))
                check("A=1：clock 未写",
                      _clock_place(engine) == "旧地点",
                      f"clock={_clock_place(engine)!r}")
            finally:
                config.LOCATION_AUTHORITY_ENABLED = False
    finally:
        config.LOCATION_AUTHORITY_ENABLED = saved_a
        config.LOCATION_SCENE_GRAPH_ENABLED = saved_b

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n合计：{passed}/{len(RESULTS)} 通过，失败 {failed}")
    if failed:
        print("失败项：")
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  - {name} | {detail}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
