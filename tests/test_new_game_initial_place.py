# -*- coding: utf-8 -*-
"""seed→place/scene 初始化测试。

覆盖：
  1. 最小 seed 新局：background_canon.region → 1 个 place（region 名）、
     clock.now.place=region（保留 day/slot/year_note/season）、scene.active 指向该 place；PC 保留；
  2. background_canon.region 空 → 回退 world_foundation.module_config.region；
  3. 两级 region 都空 → 零 place / 旧行为（PC/初始物品/时钟保留，无 place/scene）；
  4. 已有 place 或 clock.now.place 已非空 → 不重复创建、不覆盖；
  5. source 标明 new_game 初始化（实体/clock 审计）。

运行：``python -X utf8 -B tests/test_new_game_initial_place.py``
只读既有模块行为，不依赖伴侣实现、不写目标树（observability 关、saves 落临时目录）。
"""
from __future__ import annotations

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
from engine.state_store import StateStore  # noqa: E402
from coc import coc_mock, content_sampling  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.character_setup import CharacterSetup  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


class _StubScreenwriter:
    """只提供 new_game 用到的同步背景桥；让 background_canon.region 可控。"""

    def __init__(self, region: str) -> None:
        self._region = region

    def produce_background_sync(self, state) -> dict:
        return {"era": "（test）1920年代", "region": self._region,
                "tone": {"primary": "常规", "secondary": "诡异"},
                "world_setting": "（test）背景卡"}


def _build_engine(tmp: str, *, background_region: str | None = None,
                  module_region: str | None = None):
    """起与旧 new_game 测试同形的整机；可选覆盖背景卡/模组地域。"""
    engine = build_coc_engine(
        llm=LLMClient(mock_backend=coc_mock.mock_stream,
                      error_hints=config.ERROR_HINTS,
                      sample_hooks=(content_sampling.log_content_sample,)),
        saves_dir=tmp,
    )
    for cls in MODULE_CLASSES:
        mod = cls()
        mod.default_enabled = True
        engine.register_module(mod)
    mcp = engine.get_module("module_config_parser")
    mcp.load_config()
    if module_region is not None:
        mcp.config["region"] = module_region
    if background_region is not None:
        engine.screenwriter = _StubScreenwriter(background_region)
    stats = engine.rules.roll_stats()
    sid = engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50},
    })
    return engine, sid


def _places(engine) -> list[dict]:
    return [e for e in engine.state.list_entities() if e.get("type") == "place"]


def _pc(engine) -> dict | None:
    return next((e for e in engine.state.list_entities()
                 if e.get("type") == "pc"), None)


def _audit_has(state, **want) -> bool:
    for row in state.audit_tail(200):
        if all(row.get(k) == v for k, v in want.items()):
            return True
    return False


def case_minimal_seed(tmp: str) -> None:
    engine, sid = _build_engine(tmp)
    state = engine.state
    card = state.get_data("world_foundation", "background_canon", {}) or {}
    region = str(card.get("region") or "").strip()
    places = _places(engine)
    now = state.get_data("clock", "now", {}) or {}
    active = entity_scan.get_active_scene(state)
    pc = _pc(engine)

    check("最小 seed 新局：session 已建", bool(sid), f"sid={sid!r}")
    check("最小 seed 新局：background_canon.region 非空（夹具有效）",
          bool(region), str(card)[:120])
    check("最小 seed 新局：恰好 1 个 place（region 名）",
          len(places) == 1
          and ((places[0].get("data") or {}).get("core") or {}).get("name") == region,
          str([(p.get("id"), (p.get("data") or {}).get("core")) for p in places])[:240])
    check("最小 seed 新局：clock.now.place = region",
          now.get("place") == region, str(now))
    check("最小 seed 新局：clock.now 保留 day/slot/year_note/season",
          now.get("day") == 1 and bool(now.get("slot"))
          and "year_note" in now and "season" in now,
          str(now))
    check("最小 seed 新局：scene.active 指向该 place（round=0）",
          bool(places)
          and active.get("entity_id") == places[0].get("id")
          and active.get("name") == region and active.get("round") == 0,
          f"active={active} place_id={places[0].get('id') if places else None}")
    check("最小 seed 新局：PC 保留（1 个 pc，名字不变）",
          pc is not None and pc.get("id", "").startswith("pc_")
          and ((pc.get("data") or {}).get("core") or {}).get("name") == "林远",
          str(pc)[:160])
    check("最小 seed 新局：place 创建 source=new_game（审计）",
          _audit_has(state, op="create_entity", type="place", source="new_game"),
          str(state.audit_tail(60))[:240])
    check("最小 seed 新局：clock.now 写入 source=new_game（审计）",
          _audit_has(state, op="set_data", type="clock", key="now",
                     source="new_game"),
          str(state.audit_tail(60))[:240])


def case_region_empty_fallback(tmp: str) -> None:
    engine, _sid = _build_engine(tmp, background_region="")
    state = engine.state
    mc = state.get_data("world_foundation", "module_config", {}) or {}
    region = str(mc.get("region") or "").strip()
    card = state.get_data("world_foundation", "background_canon", {}) or {}
    places = _places(engine)
    now = state.get_data("clock", "now", {}) or {}
    active = entity_scan.get_active_scene(state)

    check("region 回退：background_canon.region 为空（夹具有效）",
          not str(card.get("region") or "").strip(), str(card)[:120])
    check("region 回退：module_config.region 非空（夹具有效）",
          bool(region), str(mc)[:120])
    check("region 回退：place 名取 module_config.region",
          len(places) == 1
          and ((places[0].get("data") or {}).get("core") or {}).get("name") == region,
          str([(p.get("id"), (p.get("data") or {}).get("core")) for p in places])[:240])
    check("region 回退：clock.now.place = module_config.region",
          now.get("place") == region, str(now))
    check("region 回退：scene.active 指向该 place",
          bool(places) and active.get("entity_id") == places[0].get("id"),
          f"active={active}")


def case_region_both_empty(tmp: str) -> None:
    engine, _sid = _build_engine(tmp, background_region="", module_region="")
    state = engine.state
    places = _places(engine)
    now = state.get_data("clock", "now", {}) or {}
    active = entity_scan.get_active_scene(state)
    pc = _pc(engine)
    items = [e for e in state.list_entities() if e.get("type") == "item"]

    check("region 两级都空：零 place（旧行为）", len(places) == 0,
          str([(p.get("id"), p.get("data")) for p in places])[:200])
    check("region 两级都空：clock.now 无 place",
          not str(now.get("place") or "").strip(), str(now))
    check("region 两级都空：scene.active 空",
          active.get("entity_id") == "" and active.get("name") == "",
          str(active))
    check("region 两级都空：PC 与初始物品照旧",
          pc is not None and len(items) >= 2,
          f"pc={bool(pc)} items={len(items)}")


def case_existing_no_overwrite(tmp: str) -> None:
    engine, _sid = _build_engine(tmp)
    state = engine.state
    setup = engine._character_setup
    before_places = _places(engine)
    before_place = before_places[0] if before_places else {}
    before_now = state.get_data("clock", "now", {}) or {}
    before_region = str(before_now.get("place") or "")
    before_active = entity_scan.get_active_scene(state)

    # ① 已有 place + clock.place：再调一次 → 不新建、不覆盖
    setup.seed_initial_scene(state, {"region": "另一个地点"})
    places = _places(engine)
    now = state.get_data("clock", "now", {}) or {}
    active = entity_scan.get_active_scene(state)
    check("已有 place/clock.place：不重复创建 place",
          len(places) == 1 and places[0].get("id") == before_place.get("id"),
          str([p.get("id") for p in places]))
    check("已有 place/clock.place：不覆盖 clock.now.place",
          now.get("place") == before_region, str(now))
    check("已有 place/clock.place：不覆盖 scene.active",
          active == before_active, f"before={before_active} after={active}")

    # ② 已有 place、clock.place 为空：仍不新建/不写 place（不覆盖既有布局）
    now2 = dict(now)
    now2.pop("place", None)
    state.set_data("clock", "now", now2, source="test")
    setup.seed_initial_scene(state, {"region": "第三个地点"})
    places2 = _places(engine)
    now3 = state.get_data("clock", "now", {}) or {}
    active2 = entity_scan.get_active_scene(state)
    check("已有 place（clock.place 空）：不重复创建 place",
          len(places2) == 1, str([p.get("id") for p in places2]))
    check("已有 place（clock.place 空）：clock.now.place 仍空",
          not str(now3.get("place") or "").strip(), str(now3))
    check("已有 place（clock.place 空）：scene.active 不变",
          active2 == before_active, f"before={before_active} after={active2}")

    # ③ 无 place 但 clock.place 已非空：不新建、不覆盖（独立 StateStore）
    st = StateStore()
    st.register_type("clock", version=1)
    st.set_data("clock", "now",
                {"day": 1, "slot": "上午", "year_note": None,
                 "season": None, "place": "既有地点"}, source="test")
    res = CharacterSetup().seed_initial_scene(st, {"region": "新地点"})
    check("clock.place 已非空（无 place）：返回空、不新建 place",
          res == "" and not any(e.get("type") == "place"
                                for e in st.list_entities()),
          f"res={res!r} entities={st.list_entities()}")
    check("clock.place 已非空（无 place）：不覆盖已有地名",
          (st.get_data("clock", "now", {}) or {}).get("place") == "既有地点",
          str(st.get_data("clock", "now", {})))
    check("clock.place 已非空（无 place）：scene.active 仍空",
          entity_scan.get_active_scene(st).get("entity_id") == "",
          str(entity_scan.get_active_scene(st)))


def main() -> int:
    print("seed→place/scene 初始化测试：")
    with tempfile.TemporaryDirectory(prefix="seed-place-",
                                     ignore_cleanup_errors=True) as tmp:
        case_minimal_seed(tmp)
    with tempfile.TemporaryDirectory(prefix="seed-place-fallback-",
                                     ignore_cleanup_errors=True) as tmp:
        case_region_empty_fallback(tmp)
    with tempfile.TemporaryDirectory(prefix="seed-place-empty-",
                                     ignore_cleanup_errors=True) as tmp:
        case_region_both_empty(tmp)
    with tempfile.TemporaryDirectory(prefix="seed-place-existing-",
                                     ignore_cleanup_errors=True) as tmp:
        case_existing_no_overwrite(tmp)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
