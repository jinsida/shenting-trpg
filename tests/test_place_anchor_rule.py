# -*- coding: utf-8 -*-
"""anchor/local 硬规则第一切片验收。

  1. ``place_tree.create_node``：父级推断后仍无父的 room，若 ``current_id``
     指向有效已登记节点 → 强制 ``parent_id=current_id``；
  2. ``site/region`` 无父 + current → 允许顶级；``threshold/micro`` 继续
     不作为驻留 place，无父不建；
  3. 已存在根节点不迁移（同名复用只返回原节点，不改父）；
  4. ``scene_graph.ensure_place`` 调 ``place_tree.create_node`` 时传
     ``current_id``；``PLACE_TREE_ENABLED=0`` 旧路径不变；无 current 时
     room 保持旧顶级行为。

运行：``python -X utf8 -B tests/test_place_anchor_rule.py``

边界（不做）：不改 P2b/临时藏身/P0/P1/verifier/召回/前缀/事实/旧档；
不跑 100；不打包；只用内存 StateStore，不写存档/日志/__pycache__。
"""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from engine.state_store import StateStore  # noqa: E402
from coc import place_tree  # noqa: E402
from coc import scene_graph  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

_FLAGS = {
    "PLACE_TREE_ENABLED": True,
    "PLACE_ADMISSION_ENABLED": True,
    "PLACE_SUBPLACE_BUILD": False,
    "PLACE_PATH_SCOPED": False,
    "PLACE_PARENT_BY_CURRENT": False,
    "PLACE_PARENT_SCENE_ANCESTOR": False,
    "PLACE_ALIAS_MERGE": False,
    "PLACE_PARENT_TYPE_GUARD": False,
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def _new_state(round_no: int = 1) -> StateStore:
    state = StateStore()
    state.set_round(round_no)
    return state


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


@contextmanager
def _flags(**overrides):
    old = {key: getattr(config, key, None) for key in _FLAGS}
    values = dict(_FLAGS)
    values.update(overrides)
    try:
        for key, value in values.items():
            setattr(config, key, value)
        yield
    finally:
        for key, value in old.items():
            setattr(config, key, value)


def test_room_without_parent_anchors_current() -> None:
    print("\n[1] room 无父 + current 有效 → 强制挂当前")
    with _flags():
        state = _new_state(round_no=1)
        anchor = place_tree.create_node(state, "七号仓库", type="site",
                                        round_no=1)
        check("锚点 site 建立（顶级）",
              bool(anchor.get("id")) and not anchor.get("parent_id"),
              repr(anchor))
        room = place_tree.create_node(state, "书房", type="room",
                                      current_id=anchor["id"], round_no=2)
        check("room 无父 + current → parent=current",
              bool(room.get("id"))
              and room.get("parent_id") == anchor["id"],
              repr(room))
        node = place_tree.node_for(state, room.get("id"))
        check("本体层落盘 parent_id=current",
              node.get("parent_id") == anchor["id"], repr(node))
        ensured = scene_graph.ensure_place(
            state, {}, "值班房", 3, "你走进值班房。",
            current_id=anchor["id"], place_type="room")
        check("ensure_place 调 create_node 传 current_id（room 挂当前）",
              bool(ensured.get("id"))
              and ensured.get("parent_id") == anchor["id"],
              repr(ensured))


def test_site_region_can_be_top_level() -> None:
    print("\n[2] site/region 无父 + current → 允许顶级")
    with _flags():
        state = _new_state(round_no=1)
        anchor = place_tree.create_node(state, "七号仓库", type="site",
                                        round_no=1)
        site = place_tree.create_node(state, "雾港", type="site",
                                      current_id=anchor["id"], round_no=2)
        region = place_tree.create_node(state, "旧港区", type="region",
                                        current_id=anchor["id"], round_no=3)
        check("site 无父 + current → 顶级",
              bool(site.get("id")) and site.get("parent_id") == "",
              repr(site))
        check("region 无父 + current → 顶级",
              bool(region.get("id")) and region.get("parent_id") == "",
              repr(region))
        check("两者均已登记为本体节点",
              place_tree.node_for(state, site.get("id")).get("type") == "site"
              and place_tree.node_for(
                  state, region.get("id")).get("type") == "region",
              f"site={site!r} region={region!r}")


def test_existing_root_not_migrated() -> None:
    print("\n[3] 已有根节点不迁移")
    with _flags():
        state = _new_state(round_no=1)
        root = place_tree.create_node(state, "储藏室", type="room",
                                      round_no=1)
        check("无 current 的 room 仍按旧行为可作顶级",
              bool(root.get("id")) and root.get("parent_id") == "",
              repr(root))
        anchor = place_tree.create_node(state, "七号仓库", type="site",
                                        round_no=2)
        again = place_tree.create_node(state, "储藏室", type="room",
                                       current_id=anchor["id"], round_no=3)
        node = place_tree.node_for(state, root.get("id"))
        check("同名复用返回原节点、resolved_by=reuse_name",
              again.get("id") == root.get("id")
              and again.get("resolved_by") == "reuse_name",
              repr(again))
        check("已存在根节点 parent 仍为空（不迁移）",
              again.get("parent_id") == ""
              and node.get("parent_id") == "",
              f"again={again!r} node={node!r}")
        check("同名实体仍只有 1 个",
              len(_entities_named(state, "储藏室")) == 1,
              repr(_entities_named(state, "储藏室")))


def test_old_path_unchanged() -> None:
    print("\n[4] 旧路径不变（PLACE_TREE_ENABLED=0 / 无 current）")
    with _flags(PLACE_TREE_ENABLED=False):
        state = _new_state(round_no=1)
        graph: dict = {}
        anchor = scene_graph.ensure_place(
            state, graph, "七号仓库", 1, "", place_type="site")
        room = scene_graph.ensure_place(
            state, graph, "储藏室", 2, "你走进储藏室。",
            current_id=anchor.get("id", ""), place_type="room")
        check("树关时 room 无父 + current 仍走旧路径（不强制挂当前）",
              bool(room.get("id")) and room.get("parent_id") == "",
              repr(room))
        check("树关时不写 place_tree 本体行",
              _place_tree_nodes(state) == {},
              repr(_place_tree_nodes(state)))
    with _flags():
        state = _new_state(round_no=1)
        room = place_tree.create_node(state, "老房间", type="room",
                                      round_no=1)
        check("树开但 current 缺失 → room 保持旧顶级行为",
              bool(room.get("id")) and room.get("parent_id") == "",
              repr(room))


def test_non_resident_unchanged() -> None:
    print("\n[5] threshold/micro 仍不驻留、无父不建")
    with _flags():
        state = _new_state(round_no=1)
        anchor = place_tree.create_node(state, "七号仓库", type="site",
                                        round_no=1)
        micro = place_tree.create_node(state, "墙根缝隙", type="micro",
                                       current_id=anchor["id"], round_no=2)
        threshold = place_tree.create_node(state, "门边台阶", type="threshold",
                                           current_id=anchor["id"], round_no=3)
        check("无父 micro/threshold 不被 room 规则挂当前（仍不建）",
              micro == {} and threshold == {},
              f"micro={micro!r} threshold={threshold!r}")
        check("本体层无新增非驻留节点",
              len(place_tree.load_nodes(state)) == 1,
              repr(place_tree.load_nodes(state)))


def main() -> int:
    print("anchor/local 硬规则第一切片：")
    test_room_without_parent_anchors_current()
    test_site_region_can_be_top_level()
    test_existing_root_not_migrated()
    test_old_path_unchanged()
    test_non_resident_unchanged()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n地点锚定硬规则 · {passed}/{total} 通过")
    if passed != total:
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  FAIL: {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
