# -*- coding: utf-8 -*-
"""scene_graph 图行不变量测试。

  1. ``scene_graph.ensure_place`` 的 ``place_tree.create_node`` 成功分支
     返回前补 ``_record_place_row``，新 place 同时进入
     entity / place_tree / scene_graph.graph.places；
  2. 三视图一致（id/name）、父子与 round 对齐；
  3. 显式 ``PLACE_TREE_ENABLED=0`` 旧路径行为不变（不写 place_tree）。

运行：``python -X utf8 -B tests/test_scene_graph_place_row.py``

边界（不做）：不改 place_tree/P0/P1/verifier/召回/前缀/事实/旧档；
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
    state.register_type("scene_graph", 1, "测试用 scene_graph")
    state.register_type("place_tree", 1, "测试用 place_tree")
    return state


def _place_entities_named(state: StateStore, name: str) -> list[dict]:
    out = []
    for ent in state.list_entities(only_world=False):
        core = ((ent.get("data") or {}).get("core") or {})
        if ent.get("type") == "place" and core.get("name") == name:
            out.append(ent)
    return out


def _place_tree_nodes(state: StateStore) -> dict:
    try:
        nodes = state.get_data("place_tree", "places", {}) or {}
    except Exception:      # noqa: BLE001 - 未注册/关态按空
        return {}
    return dict(nodes) if isinstance(nodes, dict) else {}


def _graph_places(graph: dict) -> dict:
    return dict((graph or {}).get("places") or {})


def _entity_name(ent: dict) -> str:
    return str(((ent.get("data") or {}).get("core") or {}).get("name") or "")


def _entity_origin_round(ent: dict) -> int:
    try:
        return int((((ent.get("data") or {}).get("origin") or {})
                    .get("round")) or 0)
    except (TypeError, ValueError):
        return 0


def _assert_three_views(state: StateStore, graph: dict, pid: str,
                        name: str, parent_id: str, round_no: int,
                        *, place_type: str = "",
                        expect_origin_round: bool = True) -> None:
    """同一 id 在 entity / place_tree / graph.places 三处一致。"""
    ent = state.get_entity(pid) or {}
    pt_row = _place_tree_nodes(state).get(pid) or {}
    gp_row = _graph_places(graph).get(pid) or {}
    check(f"{name}：entity 存在且 type=place",
          isinstance(ent, dict) and ent.get("type") == "place"
          and _entity_name(ent) == name,
          f"ent={ent!r}")
    check(f"{name}：三视图 id 同时存在（entity/place_tree/graph.places）",
          bool(ent) and bool(pt_row) and bool(gp_row),
          f"ent={bool(ent)} pt={bool(pt_row)} graph={bool(gp_row)}")
    check(f"{name}：三视图 name 一致",
          _entity_name(ent) == name
          and str(pt_row.get("name") or "") == name
          and str(gp_row.get("name") or "") == name,
          f"entity={_entity_name(ent)!r} pt={pt_row.get('name')!r} "
          f"graph={gp_row.get('name')!r}")
    check(f"{name}：place_tree type 与准入一致",
          not place_type
          or str(pt_row.get("type") or "") == place_type,
          f"pt.type={pt_row.get('type')!r} want={place_type!r}")
    check(f"{name}：父子在 place_tree / graph.places 对齐",
          str(pt_row.get("parent_id") or "") == parent_id
          and str(gp_row.get("parent_id") or "") == parent_id,
          f"pt={pt_row.get('parent_id')!r} "
          f"graph={gp_row.get('parent_id')!r} want={parent_id!r}")
    check(f"{name}：round 在 place_tree / graph.places 对齐",
          int(pt_row.get("created_round") or 0) == round_no
          and int(gp_row.get("created_round") or 0) == round_no,
          f"pt={pt_row.get('created_round')!r} "
          f"graph={gp_row.get('created_round')!r} want={round_no}")
    if ent and expect_origin_round:
        check(f"{name}：entity 的 origin.round 对齐",
              _entity_origin_round(ent) == round_no,
              f"origin.round={_entity_origin_round(ent)!r} want={round_no}")


def test_new_place_three_views() -> None:
    print("\n[1] 新 place：entity / place_tree / graph.places 三视图一致")
    old_tree = getattr(config, "PLACE_TREE_ENABLED", None)
    config.PLACE_TREE_ENABLED = True
    try:
        state = _new_state(round_no=5)
        graph = scene_graph.load_graph(state)
        parent = scene_graph.ensure_place(
            state, graph, "雾港", 4, "你来到雾港。", place_type="region")
        parent_id = str(parent.get("id") or "")
        check("父地点新建成功并返回 id",
              bool(parent_id) and len(_place_entities_named(state, "雾港")) == 1,
              f"parent={parent!r}")
        if not parent_id:
            return
        _assert_three_views(state, graph, parent_id, "雾港", "", 4,
                            place_type="region")

        child = scene_graph.ensure_place(
            state, graph, "旧灯塔", 5, "雾港的旧灯塔。", place_type="site")
        child_id = str(child.get("id") or "")
        check("子地点新建成功且父级按字面所有格推得",
              bool(child_id) and child_id != parent_id
              and str(child.get("parent_id") or "") == parent_id
              and len(_place_entities_named(state, "旧灯塔")) == 1,
              f"child={child!r} parent_id={parent_id!r}")
        if not child_id:
            return
        _assert_three_views(state, graph, child_id, "旧灯塔", parent_id, 5,
                            place_type="site")
        pp, _ps = scene_graph._placement_parent(state, child_id)
        check("子地点：实体坐标父级与三视图父级对齐",
              pp == parent_id,
              f"placement.parent_id={pp!r} want={parent_id!r}")

        saved = scene_graph.save_graph(state, graph)
        reloaded = scene_graph.load_graph(state)
        check("save_graph 后 graph.places 两行持久化",
              bool(saved)
              and set(_graph_places(reloaded)) == {parent_id, child_id},
              f"saved={saved} places={_graph_places(reloaded)!r}")
    finally:
        config.PLACE_TREE_ENABLED = old_tree


def test_reuse_branch_records_graph_row() -> None:
    print("\n[2] place_tree.create_node 复用分支成功返回也补 graph 行")
    old_tree = getattr(config, "PLACE_TREE_ENABLED", None)
    config.PLACE_TREE_ENABLED = True
    try:
        state = _new_state(round_no=6)
        # 同名 npc 先入实体表会遮蔽 find_entity_by_name，使 ensure_place 的
        # 早期精确名分支不命中；随后 place_tree.create_node 仍按精确同名
        # 复用已登记的 place 节点（成功返回但不走 create_place_entity 内核）。
        state.create_entity("npc", {"core": {"name": "旧码头"}},
                            source="test", round_no=1)
        pid = str(state.create_entity(
            "place", {"core": {"name": "旧码头"}},
            source="test", round_no=2) or "")
        graph = scene_graph.load_graph(state)
        check("准备：place 实体已存在且 graph.places 尚无行",
              bool(pid) and _graph_places(graph) == {},
              f"pid={pid!r} places={_graph_places(graph)!r}")

        res = scene_graph.ensure_place(
            state, graph, "旧码头", 6, "你来到旧码头。", place_type="site")
        check("复用分支返回既有 place id（不重复建点）",
              str(res.get("id") or "") == pid
              and len(_place_entities_named(state, "旧码头")) == 1,
              f"res={res!r} pid={pid!r}")
        _assert_three_views(state, graph, pid, "旧码头", "", 6,
                            place_type="site", expect_origin_round=False)
        ent = state.get_entity(pid) or {}
        check("复用分支不改写既有实体状态（created_round 仍为 2）",
              int(ent.get("created_round") or 0) == 2,
              f"ent={ent!r}")
        saved = scene_graph.save_graph(state, graph)
        reloaded = scene_graph.load_graph(state)
        check("复用分支的 graph 行可持久化",
              bool(saved) and pid in _graph_places(reloaded),
              f"saved={saved} places={_graph_places(reloaded)!r}")
    finally:
        config.PLACE_TREE_ENABLED = old_tree


def test_place_tree_off_old_path() -> None:
    print("\n[3] 显式 PLACE_TREE_ENABLED=0 旧路径行为不变")
    old_tree = getattr(config, "PLACE_TREE_ENABLED", None)
    config.PLACE_TREE_ENABLED = False
    try:
        state = _new_state(round_no=7)
        graph = scene_graph.load_graph(state)
        res = scene_graph.ensure_place(
            state, graph, "书房", 7, "你走进书房。", place_type="room")
        pid = str(res.get("id") or "")
        check("显式 0：实体照常创建、返回 id",
              bool(pid) and len(_place_entities_named(state, "书房")) == 1
              and str(res.get("parent_id") or "") == "",
              f"res={res!r}")
        check("显式 0：不写 place_tree 本体节点",
              _place_tree_nodes(state) == {},
              repr(_place_tree_nodes(state)))
        gp = _graph_places(graph).get(pid) or {}
        check("显式 0：旧建点内核仍登记 graph.places 行",
              bool(gp) and str(gp.get("name") or "") == "书房"
              and int(gp.get("created_round") or 0) == 7
              and str(gp.get("parent_id") or "") == "",
              f"graph_row={gp!r}")
        saved = scene_graph.save_graph(state, graph)
        check("显式 0：旧路径 graph 行可持久化",
              bool(saved) and pid in _graph_places(
                  scene_graph.load_graph(state)),
              f"saved={saved}")
    finally:
        config.PLACE_TREE_ENABLED = old_tree


def main() -> int:
    print("scene_graph 图行不变量：")
    test_new_place_three_views()
    test_reuse_branch_records_graph_row()
    test_place_tree_off_old_path()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\nscene_graph 图行不变量 · {passed}/{total} 通过")
    if passed != total:
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  FAIL: {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
