# -*- coding: utf-8 -*-
"""gen__note_location 地点变体归一


覆盖：
  1. 观星台内 → 观星台（去方位后缀「内」）；
  2. 舞会大厅（坡脚）→ 舞会厅（去括号 + 别名）；
  3. 树林入口（I-95休息站外）→ 树林（去括号 + 去结构后缀「入口」）；
  4. Court of the Yellow King 大殿 → Court of the Yellow King（去结构后缀「大殿」）；
  5. I-95休息站外·树林入口 → 树林（分隔符后取目标段 + 去后缀）；
  6. 正常精确名 → 原逻辑写入；
  7. 多候选（精确/变体）→ 不猜，拒 ``place_ambiguous``、零写入；
  8. 未登记（含带后缀变体）→ 仍拒 ``place_not_registered``、零写入、不造地点；
  9. alias 条目（entity_entry kind=alias）同样可命中变体。

运行：``python -X utf8 -B tests/test_note_location_variants.py``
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


def _place_ids(state) -> list[str]:
    return [e.get("id") for e in state.list_entities(only_world=False)
            if e.get("type") == "place"]


def main() -> int:
    print("note_location 地点变体归一：")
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
                "place", {"core": {"name": "观星台",
                                   "aliases": ["天文台", "Observatory"]}},
                source="test")
            state.create_entity(
                "place", {"core": {"name": "舞会厅",
                                   "aliases": ["舞会大厅"]}},
                source="test")
            state.create_entity(
                "place", {"core": {"name": "树林"}}, source="test")
            state.create_entity(
                "place", {"core": {"name": "I-95休息站外",
                                   "aliases": ["休息站外"]}},
                source="test")
            state.create_entity(
                "place", {"core": {"name": "Court of the Yellow King",
                                   "aliases": ["黄王宫"]}},
                source="test")
            state.create_entity(
                "place", {"core": {"name": "无星湖岸",
                                   "aliases": ["湖滩", "湖岸"]}},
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
            # alias 条目（非 core.aliases）也属于已登记别名面。
            clock_tower_id = state.create_entity(
                "place", {"core": {"name": "旧钟楼"}}, source="test")
            try:
                state.register_type("entity_entry", 1, "测试用实体条目")
            except Exception:      # noqa: BLE001 - 已由装配注册
                pass
            state.set_data(
                "entity_entry", clock_tower_id,
                {"entries": [{"entry_id": f"{clock_tower_id}_e1",
                              "kind": "alias", "content": "钟楼"}]},
                source="test")
            before_places = _place_ids(state)

            variants = [
                ("观星台内", "去方位后缀「内」"),
                ("舞会大厅（坡脚）", "去括号 + 别名"),
                ("树林入口（I-95休息站外）", "去括号 + 去结构后缀「入口」"),
                ("Court of the Yellow King 大殿", "去结构后缀「大殿」"),
                ("I-95休息站外·树林入口", "分隔符后取目标段 + 去后缀"),
                ("无星湖岸", "正常精确名"),
                ("钟楼内", "alias 条目 + 去后缀"),
            ]
            for index, (place, label) in enumerate(variants, 1):
                print(f"\n[{index}] {label}：{place!r} → 写入 clock")
                engine.state.set_data(
                    "clock", "now",
                    {"day": 1, "slot": "上午", "place": "旧地点"},
                    source="test")
                res = _run(engine, place)
                check(f"{place}：updated=True",
                      res.get("updated") is True, brief(res))
                check(f"{place}：res.place=原文（≤16 字符截断，写入面不变）",
                      res.get("place") == place[:16], brief(res))
                check(f"{place}：clock.now.place 已写",
                      _clock_place(engine) == place[:16]
                      and _clock_place(engine) != "旧地点",
                      f"clock={_clock_place(engine)!r}")

            # 多候选不猜：精确别名重复 / 变体去括号后重复 → 都拒。
            print("\n[8] 多候选不猜：精确重复 / 变体重复 → place_ambiguous、零写入")
            for place in ("共用广场", "共用广场（坡脚）"):
                engine.state.set_data(
                    "clock", "now",
                    {"day": 1, "slot": "上午", "place": "旧地点"},
                    source="test")
                res = _run(engine, place)
                check(f"{place}：updated=False",
                      res.get("updated") is False, brief(res))
                check(f"{place}：status=rejected / reason=place_ambiguous",
                      res.get("status") == "rejected"
                      and res.get("reason") == "place_ambiguous", brief(res))
                check(f"{place}：clock 未写（保留旧地点）",
                      _clock_place(engine) == "旧地点",
                      f"clock={_clock_place(engine)!r}")

            # 未登记仍拒绝：错误原文与旧逻辑相同、不写 clock、不造地点。
            print("\n[9] 未登记（含带后缀变体）→ 仍拒 place_not_registered")
            for place in ("灰港灯塔", "灰港灯塔附近"):
                engine.state.set_data(
                    "clock", "now",
                    {"day": 1, "slot": "上午", "place": "旧地点"},
                    source="test")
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
