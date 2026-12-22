# -*- coding: utf-8 -*-
"""地点创建路径归一测试。

  1. config.PLACE_TREE_ENABLED 默认 0→1，显式 0 回退；
  2. entity_scan 新建 place 的三条分支（apply_mentions pending 转正、
     apply_mentions 直接新实体、reconcile_pending_entities）统一调用
     scene_graph.ensure_place（带 place_type/current/round/kp 文本），
     不再直接 state.create_entity("place")；
  3. 保留 resident 闸门与 PLACE_ADMISSION_ENABLED=0 回退旧路径；
  4. PLACE_TREE_ENABLED=1 时 scene_graph.ensure_place 走 place_tree；
     显式 0 时回落旧建点内核且不写 place_tree。

运行：``python -X utf8 -B tests/test_place_path_unify.py``

边界（不做）：不改 C1/fact chain/召回/前缀/事实/旧档；不做 backfill；
不跑 100；不打包；只用内存 StateStore，不写存档/日志/__pycache__。
"""
from __future__ import annotations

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

from coc import entity_scan  # noqa: E402
from coc import scene_graph  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def _new_state(round_no: int = 1) -> StateStore:
    state = StateStore()
    state.set_round(round_no)
    state.register_type("extraction", 1, "测试用 extraction")
    return state


def _mention(text: str, place_type: str, **extra) -> dict:
    row = {"text": text, "kind": "place", "importance": "minor",
           "place_type": place_type}
    row.update(extra)
    return row


def _pending(temp_id: str, name: str, place_type: str) -> dict:
    return {"id": temp_id, "round": 1, "kind": "pending_entity",
            "name": name, "etype": "place", "brief": "",
            "status": "pending", "refs": 0, "place_type": place_type}


def _entities_named(state: StateStore, name: str) -> list[dict]:
    out = []
    for ent in state.list_entities(only_world=False):
        core = ((ent.get("data") or {}).get("core") or {})
        if core.get("name") == name:
            out.append(ent)
    return out


def _place_tree_nodes(state: StateStore) -> dict:
    try:
        nodes = state.get_data("place_tree", "places", {}) or {}
    except Exception:      # noqa: BLE001 - 未注册/关态按空
        return {}
    return dict(nodes) if isinstance(nodes, dict) else {}


class _EnsureSpy:
    """记录 scene_graph.ensure_place 调用并委托原实现。"""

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


class _EnsureReject:
    """把 scene_graph.ensure_place 替换为「不建点、直接返回 {}」。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self._orig = scene_graph.ensure_place

    def __enter__(self) -> "_EnsureReject":
        def _reject(state, graph, name, round_no, kp_text, *args, **kwargs):
            self.calls.append({
                "name": name, "round_no": round_no, "kp_text": kp_text,
                "kwargs": dict(kwargs),
            })
            return {}

        scene_graph.ensure_place = _reject
        return self

    def __exit__(self, *_exc) -> None:
        scene_graph.ensure_place = self._orig


def test_switch_default() -> None:
    print("\n[1] 开关默认与显式回退口径")
    check("PLACE_TREE_ENABLED 默认 0→1（bool True）",
          getattr(config, "PLACE_TREE_ENABLED", None) is True,
          repr(getattr(config, "PLACE_TREE_ENABLED", None)))
    check("PLACE_ADMISSION_ENABLED 默认仍为 True（不改其他默认）",
          getattr(config, "PLACE_ADMISSION_ENABLED", None) is True,
          repr(getattr(config, "PLACE_ADMISSION_ENABLED", None)))


def test_direct_new_place_via_ensure() -> None:
    print("\n[2] apply_mentions 直接新实体 → scene_graph.ensure_place / place_tree")
    state = _new_state(round_no=7)
    with _EnsureSpy() as spy:
        rep = entity_scan.apply_mentions(
            state, [_mention("雾港", "region")], [], round_no=7,
            narrative_text="你来到雾港。")
    row = (rep.get("mentions") or [{}])[0]
    calls = spy.calls
    kw = calls[0].get("kwargs") if calls else {}
    check("调用 scene_graph.ensure_place 一次",
          len(calls) == 1 and calls[0].get("name") == "雾港",
          repr(calls))
    check("带 place_type/current/round/kp 文本/source=entity_scan",
          calls[:1] and kw.get("place_type") == "region"
          and "current_id" in kw
          and calls[0].get("round_no") == 7
          and calls[0].get("kp_text") == "你来到雾港。"
          and kw.get("source") == entity_scan.MODULE_NAME,
          f"call={calls!r}")
    check("实体照常创建、row action=created",
          len(_entities_named(state, "雾港")) == 1
          and row.get("action") == "created"
          and rep.get("counts", {}).get("created") == 1,
          f"row={row!r}")
    nodes = _place_tree_nodes(state)
    node = next(iter(nodes.values()), {})
    check("PLACE_TREE_ENABLED=1：ensure 走 place_tree 写节点",
          len(nodes) == 1 and node.get("name") == "雾港"
          and node.get("type") == "region",
          f"nodes={nodes!r}")


def test_apply_pending_candidate_via_ensure() -> None:
    print("\n[3] apply_mentions pending place 转正 → scene_graph.ensure_place")
    state = _new_state(round_no=8)
    state.set_data("extraction", "temp", [
        _pending("temp_1", "旧灯塔", "site")], source="test")
    mention = _mention("旧灯塔", "site", candidate_id="temp_1")
    with _EnsureSpy() as spy:
        rep = entity_scan.apply_mentions(
            state, [mention], [], round_no=8,
            narrative_text="远处是旧灯塔。")
    row = (rep.get("mentions") or [{}])[0]
    calls = spy.calls
    kw = calls[0].get("kwargs") if calls else {}
    check("pending 转正调用 ensure_place（带 place_type/round/kp/source）",
          len(calls) == 1 and calls[0].get("name") == "旧灯塔"
          and kw.get("place_type") == "site"
          and calls[0].get("round_no") == 8
          and calls[0].get("kp_text") == "远处是旧灯塔。"
          and kw.get("source") == entity_scan.MODULE_NAME,
          f"calls={calls!r}")
    temp = (state.get_data("extraction", "temp", []) or [{}])[0]
    check("实体创建、pending 标 resolved、row 转正",
          len(_entities_named(state, "旧灯塔")) == 1
          and temp.get("status") == "resolved"
          and row.get("action") == "candidate_place_promoted"
          and rep.get("counts", {}).get("candidate_place_promoted") == 1,
          f"row={row!r} temp={temp!r}")


def test_reconcile_via_ensure() -> None:
    print("\n[4] reconcile_pending_entities → scene_graph.ensure_place")
    state = _new_state(round_no=9)
    state.set_data("extraction", "temp", [
        _pending("temp_1", "崖下土路", "room")], source="test")
    with _EnsureSpy() as spy:
        rep = entity_scan.reconcile_pending_entities(
            state, 9, narrative_text="他们沿着崖下土路走。")
    calls = spy.calls
    kw = calls[0].get("kwargs") if calls else {}
    check("reconcile 调用 ensure_place（带 place_type/round/kp/source）",
          len(calls) == 1 and calls[0].get("name") == "崖下土路"
          and kw.get("place_type") == "room"
          and calls[0].get("round_no") == 9
          and calls[0].get("kp_text") == "他们沿着崖下土路走。"
          and kw.get("source") == entity_scan.MODULE_NAME,
          f"calls={calls!r}")
    temp = (state.get_data("extraction", "temp", []) or [{}])[0]
    check("实体创建并 resolved",
          len(_entities_named(state, "崖下土路")) == 1
          and temp.get("status") == "resolved"
          and len(rep.get("created") or []) == 1,
          f"rep={rep!r} temp={temp!r}")


def test_entity_scan_no_direct_place_bypass() -> None:
    print("\n[5] ensure_place 拒绝时 entity_scan 不绕过直接建 place")
    # 5.1 直接新实体分支
    state1 = _new_state(round_no=10)
    with _EnsureReject() as rej:
        rep1 = entity_scan.apply_mentions(
            state1, [_mention("雾港", "region")], [], round_no=10,
            narrative_text="你来到雾港。")
    row1 = (rep1.get("mentions") or [{}])[0]
    check("直接新实体：无 ensure 结果 → 不建 place、不留 created",
          len(rej.calls) == 1
          and _entities_named(state1, "雾港") == []
          and row1.get("action") == "place_ensure_rejected"
          and rep1.get("counts", {}).get("created") == 0,
          f"row={row1!r}")

    # 5.2 apply_mentions pending 转正分支
    state2 = _new_state(round_no=11)
    state2.set_data("extraction", "temp", [
        _pending("temp_1", "旧灯塔", "site")], source="test")
    mention = _mention("旧灯塔", "site", candidate_id="temp_1")
    with _EnsureReject() as rej2:
        rep2 = entity_scan.apply_mentions(
            state2, [mention], [], round_no=11,
            narrative_text="远处是旧灯塔。")
    row2 = (rep2.get("mentions") or [{}])[0]
    temp2 = (state2.get_data("extraction", "temp", []) or [{}])[0]
    check("pending 转正：无 ensure 结果 → 不建 place、保持 pending",
          len(rej2.calls) == 1
          and _entities_named(state2, "旧灯塔") == []
          and temp2.get("status") == "pending"
          and row2.get("action") == "place_ensure_rejected",
          f"row={row2!r} temp={temp2!r}")

    # 5.3 reconcile 分支
    state3 = _new_state(round_no=12)
    state3.set_data("extraction", "temp", [
        _pending("temp_1", "崖下土路", "room")], source="test")
    with _EnsureReject() as rej3:
        rep3 = entity_scan.reconcile_pending_entities(
            state3, 12, narrative_text="他们沿着崖下土路走。")
    temp3 = (state3.get_data("extraction", "temp", []) or [{}])[0]
    check("reconcile：无 ensure 结果 → 不建 place、保持 pending",
          len(rej3.calls) == 1
          and _entities_named(state3, "崖下土路") == []
          and temp3.get("status") == "pending"
          and not (rep3.get("created") or []),
          f"rep={rep3!r} temp={temp3!r}")


def test_place_tree_off_fallback() -> None:
    print("\n[6] 显式 PLACE_TREE_ENABLED=0 回退旧建点内核")
    old = config.PLACE_TREE_ENABLED
    config.PLACE_TREE_ENABLED = False
    try:
        state = _new_state(round_no=13)
        with _EnsureSpy() as spy:
            rep = entity_scan.apply_mentions(
                state, [_mention("书房", "room")], [], round_no=13,
                narrative_text="你走进书房。")
        row = (rep.get("mentions") or [{}])[0]
        check("显式 0：仍经 ensure_place，实体照常创建",
              len(spy.calls) == 1
              and len(_entities_named(state, "书房")) == 1
              and row.get("action") == "created"
              and rep.get("counts", {}).get("created") == 1,
              f"calls={spy.calls!r} row={row!r}")
        check("显式 0：不写 place_tree 本体节点",
              _place_tree_nodes(state) == {},
              repr(_place_tree_nodes(state)))
    finally:
        config.PLACE_TREE_ENABLED = old


def test_resident_gate_preserved() -> None:
    print("\n[7] resident 闸门保留：region/site/room 可建，micro/threshold 不建")
    for ptype, name in (("region", "雾港"), ("site", "旧灯塔"),
                        ("room", "书房")):
        state = _new_state(round_no=14)
        rep = entity_scan.apply_mentions(
            state, [_mention(name, ptype)], [], round_no=14,
            narrative_text=f"你来到{name}。")
        row = (rep.get("mentions") or [{}])[0]
        check(f"resident {ptype} → 建 place",
              len(_entities_named(state, name)) == 1
              and row.get("action") == "created"
              and rep.get("counts", {}).get("created") == 1,
              f"row={row!r}")
    for ptype, name, reason in (("micro", "墙根缝隙", "place_type_micro"),
                                ("threshold", "门边台阶",
                                 "place_type_threshold")):
        state = _new_state(round_no=14)
        with _EnsureSpy() as spy:
            rep = entity_scan.apply_mentions(
                state, [_mention(name, ptype)], [], round_no=14,
                narrative_text=f"前方是{name}。")
        row = (rep.get("mentions") or [{}])[0]
        check(f"非 resident {ptype} → 准入拒绝、不调 ensure_place",
              _entities_named(state, name) == []
              and spy.calls == []
              and row.get("action") == "place_admission_skipped"
              and row.get("place_admission_reason") == reason
              and rep.get("counts", {}).get("place_admission_skipped") == 1,
              f"row={row!r} calls={spy.calls!r}")


def test_admission_off_old_path() -> None:
    print("\n[8] 显式 PLACE_ADMISSION_ENABLED=0 回退旧直接创建路径")
    old_adm = config.PLACE_ADMISSION_ENABLED
    old_tree = config.PLACE_TREE_ENABLED
    config.PLACE_ADMISSION_ENABLED = False
    config.PLACE_TREE_ENABLED = True
    try:
        state = _new_state(round_no=15)
        with _EnsureSpy() as spy:
            rep = entity_scan.apply_mentions(
                state, [_mention("墙根缝隙", "micro")], [], round_no=15,
                narrative_text="墙根缝隙里积着灰。")
        row = (rep.get("mentions") or [{}])[0]
        check("显式 0：micro 仍按旧路径直接建 place、不调 ensure_place",
              len(_entities_named(state, "墙根缝隙")) == 1
              and spy.calls == []
              and row.get("action") == "created"
              and rep.get("counts", {}).get("created") == 1
              and "place_admission_skipped" not in rep,
              f"row={row!r} calls={spy.calls!r}")
    finally:
        config.PLACE_ADMISSION_ENABLED = old_adm
        config.PLACE_TREE_ENABLED = old_tree


def main() -> int:
    print("地点创建路径归一：")
    test_switch_default()
    test_direct_new_place_via_ensure()
    test_apply_pending_candidate_via_ensure()
    test_reconcile_via_ensure()
    test_entity_scan_no_direct_place_bypass()
    test_place_tree_off_fallback()
    test_resident_gate_preserved()
    test_admission_off_old_path()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n地点路径归一 · {passed}/{total} 通过")
    if passed != total:
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  FAIL: {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
