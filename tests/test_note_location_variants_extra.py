# -*- coding: utf-8 -*-
"""gen__note_location 地点变体补充


覆盖：
  1. 无星湖岸的湖滩 → 无星湖岸（剥离「的」后半段）；
  2. 无星湖岸·上坡沙地 → 无星湖岸（分隔符取所有段）；
  3. 黄王宫门前 → Court of the Yellow King（后缀「门前」+ 已登记别名）；
  4. 无星湖岸下方 → 无星湖岸（后缀「下方」）；
  5. 多候选不猜：精确重复 / 去括号变体 / 后缀变体 / 分隔符回退段命中
     多实体 → 拒 ``place_ambiguous``、零写入；
  6. 未登记（含带后缀、带「的」变体）→ 拒 ``place_not_registered``、
     失败原文不变、零写入、不自动造地点。

运行：``python -X utf8 -B tests/test_note_location_variants_extra.py``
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


def _reset_clock(engine) -> None:
    engine.state.set_data("clock", "now",
                          {"day": 1, "slot": "上午", "place": "旧地点"},
                          source="test")


def _run(engine, place: str):
    return asyncio.run(engine.gateway.execute(
        "gen__note_location", {"place": place}))


def _place_ids(state) -> list[str]:
    return [e.get("id") for e in state.list_entities(only_world=False)
            if e.get("type") == "place"]


def main() -> int:
    print("note_location 地点变体补充：")
    saved_a = bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))
    saved_b = bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False))
    config.LOCATION_AUTHORITY_ENABLED = False
    config.LOCATION_SCENE_GRAPH_ENABLED = False
    try:
        with tempfile.TemporaryDirectory(prefix="note-location-extra-") as tmp:
            engine = _build_engine(tmp)
            state = engine.state
            check("gen__note_location 已在网关注册",
                  engine.gateway.has_tool("gen__note_location"))
            _ensure_clock(engine, "旧地点")
            state.create_entity(
                "place", {"core": {"name": "无星湖岸",
                                   "aliases": ["湖滩", "湖岸"]}},
                source="test")
            state.create_entity(
                "place", {"core": {"name": "Court of the Yellow King",
                                   "aliases": ["黄王宫", "宫殿门"]}},
                source="test")
            # 多候选：两个 place 共享同一别名（同一输入同时命中两者）。
            state.create_entity(
                "place", {"core": {"name": "灰港东广场",
                                   "aliases": ["共用广场"]}},
                source="test")
            state.create_entity(
                "place", {"core": {"name": "灰港西广场",
                                   "aliases": ["共用广场"]}},
                source="test")
            before_places = _place_ids(state)

            # 1-4：新增变体归一命中，写 clock 的原文/截断面不变。
            variants = [
                ("无星湖岸的湖滩", "剥离「的」后半段 → 无星湖岸"),
                ("无星湖岸·上坡沙地", "分隔符取所有段 → 无星湖岸"),
                ("黄王宫门前", "后缀「门前」+ 已登记别名 → 黄王宫"),
                ("无星湖岸下方", "后缀「下方」→ 无星湖岸"),
            ]
            for index, (place, label) in enumerate(variants, 1):
                print(f"\n[{index}] {label}：{place!r} → 写入 clock")
                _reset_clock(engine)
                res = _run(engine, place)
                check(f"{place}：updated=True",
                      res.get("updated") is True, brief(res))
                check(f"{place}：res.place=原文（≤16 字符截断，写入面不变）",
                      res.get("place") == place[:16], brief(res))
                check(f"{place}：clock.now.place 已写",
                      _clock_place(engine) == place[:16]
                      and _clock_place(engine) != "旧地点",
                      f"clock={_clock_place(engine)!r}")

            # 多候选不猜：精确别名重复 / 去括号 / 后缀 / 分隔符回退段命中
            # 多个已登记地点 → 都拒。
            print("\n[5] 多候选不猜：精确/变体/回退段 → place_ambiguous、零写入")
            ambiguous_error = ("地点「{place}」匹配到多个已登记 place 实体，"
                               "无法唯一确定，未写入地点。")
            for place in ("共用广场", "共用广场（坡脚）", "共用广场门前",
                          "无星湖岸·共用广场·上坡沙地"):
                _reset_clock(engine)
                res = _run(engine, place)
                check(f"{place}：updated=False",
                      res.get("updated") is False, brief(res))
                check(f"{place}：status=rejected / reason=place_ambiguous",
                      res.get("status") == "rejected"
                      and res.get("reason") == "place_ambiguous", brief(res))
                check(f"{place}：失败原文不变",
                      res.get("error") == ambiguous_error.format(place=place),
                      brief(res))
                check(f"{place}：clock 未写（保留旧地点）",
                      _clock_place(engine) == "旧地点",
                      f"clock={_clock_place(engine)!r}")

            # 未登记仍拒绝：错误原文与旧逻辑相同、不写 clock、不造地点。
            print("\n[6] 未登记（含门前/下方/的变体）→ 仍拒 place_not_registered")
            for place in ("灰港灯塔", "灰港灯塔门前", "灰港灯塔下方",
                          "灰港灯塔的废墟"):
                _reset_clock(engine)
                res = _run(engine, place)
                check(f"{place}：updated=False",
                      res.get("updated") is False, brief(res))
                check(f"{place}：status=rejected / reason=place_not_registered",
                      res.get("status") == "rejected"
                      and res.get("reason") == "place_not_registered", brief(res))
                check(f"{place}：失败原文不变",
                      res.get("error")
                      == f"地点「{place}」未登记为 place 实体，未写入地点。",
                      brief(res))
                check(f"{place}：clock 未写（保留旧地点）",
                      _clock_place(engine) == "旧地点",
                      f"clock={_clock_place(engine)!r}")

            check("全程不新建/不删除 place 实体",
                  _place_ids(state) == before_places,
                  f"before={before_places} after={_place_ids(state)}")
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
