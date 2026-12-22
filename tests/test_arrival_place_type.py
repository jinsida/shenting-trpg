# -*- coding: utf-8 -*-
"""到达路径 place_type 传递测试。

1. ``scene_graph.apply_arrival_write`` 仅内层 ``ensure_place`` 调用增加
   ``place_type``：threshold → "threshold"；microplace → "micro"；否则空默认
   （place_tree 节点缺省仍落 room，不改 place_tree 本体默认）；
2. 新增本测试：threshold / micro / 普通到达的参数传递与落点类型；
3. 不改 place_tree 本体默认 / entity_scan 准入 / C1 / fact chain / 召回 /
   前缀 / 旧档；不跑 100；不打包。

运行：``python -X utf8 -B tests/test_arrival_place_type.py``

边界（不做）：只验证写入原语内层调用参数，不写存档/日志/__pycache__。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

# 观测埋点默认落 <tree>/logs/observability；测试只允许内存产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from coc import scene_graph  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def _new_state(place_name: str, round_no: int = 1):
    state = StateStore()
    state.set_round(round_no)
    for type_name in ("scene_graph", "clock", "place_tree"):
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
    return state, graph, pid


def _place_tree_rows(state: StateStore) -> dict:
    try:
        rows = state.get_data("place_tree", "places", {}) or {}
    except Exception:      # noqa: BLE001
        return {}
    return dict(rows) if isinstance(rows, dict) else {}


class _EnsureSpy:
    """记录 ``scene_graph.ensure_place`` 调用并委托原实现。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self._orig = scene_graph.ensure_place

    def __enter__(self) -> "_EnsureSpy":
        orig = self._orig

        def _wrapped(state, graph, name, round_no, kp_text, *args, **kwargs):
            self.calls.append({
                "name": name, "round_no": round_no, "kp_text": kp_text,
                "args": args, "kwargs": dict(kwargs),
            })
            return orig(state, graph, name, round_no, kp_text, *args,
                        **kwargs)

        scene_graph.ensure_place = _wrapped
        return self

    def __exit__(self, *_exc) -> None:
        scene_graph.ensure_place = self._orig


def _call_arrival(state, graph, pid, place_name, **overrides) -> dict:
    kwargs = {
        "round_no": 1, "from_id": pid, "from_name": place_name,
        "target": "新地点", "kp_text": "你走到新地点。",
        "player_input": "", "arrival_kind": "arrival",
        "arrival_detail": "走到新地点", "source": "test",
    }
    kwargs.update(overrides)
    return scene_graph.apply_arrival_write(state, graph, **kwargs)


def test_threshold() -> None:
    print("\n[1] threshold 到达 → ensure_place place_type=threshold")
    state, graph, pid = _new_state("七号仓库")
    with _EnsureSpy() as spy:
        out = _call_arrival(
            state, graph, pid, "七号仓库",
            target="七号仓库门口", kp_text="你走到七号仓库门口，门没开。",
            arrival_kind="threshold", arrival_detail="走到七号仓库门口",
            threshold=True)
    kw = (spy.calls[0]["kwargs"] if spy.calls else {})
    rows = _place_tree_rows(state)
    row = rows.get(str(out.get("to_id") or ""), {})
    check("apply_arrival_write 调用 ensure_place 一次",
          len(spy.calls) == 1, repr(spy.calls))
    check("threshold=True → ensure_place place_type=\"threshold\"",
          kw.get("place_type") == "threshold", repr(kw))
    check("threshold 落点写入成功",
          out.get("written") is True
          and out.get("to") == "七号仓库门口"
          and out.get("created_place") is True,
          repr(out))
    check("place_tree 节点类型=threshold、resident=False",
          row.get("type") == "threshold"
          and row.get("resident") is False,
          repr(row))
    check("clock 更新到门口",
          (state.get_data("clock", "now", {}) or {}).get("place")
          == "七号仓库门口",
          repr(state.get_data("clock", "now", {})))


def test_micro() -> None:
    print("\n[2] microplace 到达 → ensure_place place_type=micro")
    state, graph, pid = _new_state("栈桥")
    with _EnsureSpy() as spy:
        out = _call_arrival(
            state, graph, pid, "栈桥",
            target="斜坡", kp_text="栈桥的斜坡。",
            arrival_kind="arrival", arrival_detail="走到斜坡",
            microplace=True, microplace_word="斜坡",
            microplace_target="斜坡")
    kw = (spy.calls[0]["kwargs"] if spy.calls else {})
    rows = _place_tree_rows(state)
    row = rows.get(str(out.get("to_id") or ""), {})
    check("apply_arrival_write 调用 ensure_place 一次",
          len(spy.calls) == 1, repr(spy.calls))
    check("microplace=True → ensure_place place_type=\"micro\"",
          kw.get("place_type") == "micro", repr(kw))
    check("micro 落点写入成功",
          out.get("written") is True
          and out.get("to") == "斜坡"
          and out.get("created_place") is True,
          repr(out))
    check("place_tree 节点类型=micro、resident=False",
          row.get("type") == "micro"
          and row.get("resident") is False,
          repr(row))


def test_room() -> None:
    print("\n[3] 普通到达 → ensure_place 空默认（节点仍落 room）")
    state, graph, pid = _new_state("雾港码头")
    with _EnsureSpy() as spy:
        out = _call_arrival(
            state, graph, pid, "雾港码头",
            target="书房", kp_text="你走进书房。",
            arrival_kind="arrival", arrival_detail="走进书房")
    kw = (spy.calls[0]["kwargs"] if spy.calls else {})
    rows = _place_tree_rows(state)
    row = rows.get(str(out.get("to_id") or ""), {})
    check("apply_arrival_write 调用 ensure_place 一次",
          len(spy.calls) == 1, repr(spy.calls))
    check("普通到达 → ensure_place place_type 空默认",
          kw.get("place_type") == "", repr(kw))
    check("普通落点写入成功",
          out.get("written") is True
          and out.get("to") == "书房"
          and out.get("created_place") is True,
          repr(out))
    check("place_tree 节点类型=room、resident=True（默认未改）",
          row.get("type") == "room"
          and row.get("resident") is True,
          repr(row))


def main() -> int:
    old_tree = getattr(config, "PLACE_TREE_ENABLED", None)
    config.PLACE_TREE_ENABLED = True
    try:
        print("到达路径 place_type 传递：")
        test_threshold()
        test_micro()
        test_room()
    finally:
        if old_tree is not None:
            config.PLACE_TREE_ENABLED = old_tree
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n到达路径 place_type · {passed}/{total} 通过")
    if passed != total:
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  FAIL: {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
