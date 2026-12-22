# -*- coding: utf-8 -*-
"""P1 结构邻域测试（2026-12-12）
=================================
覆盖约定 §一.3：
  1. 场景 / 在场 / 随身三段与结构关系（at / contains / owns）都能投影；
  2. 排序只用既有 placement.importance（major > minor > ambient），同级保持实体表序；
  3. 空：无场景 / 无实体 / 坏档 → 空串（不抛异常、不注空标题）；
  4. 只读：调用前后 StateStore 快照（含审计）逐项相等，不建实体、不写状态；
  5. 整块 ≤800 字（病态长名压测）；
  6. 不 import ``coc`` / ``main``；源码零 coc/main 依赖；
  7. 场景回退（2026-12-12 约定 §一.2）：无 scene_graph、有 ``clock.now.place``
     → 仍出【场景】；再退 PC ``placement.scene_id``；两者都无 → 空串；全只读。
  8. 在场匹配（2026-12-12 约定 §一.3）：地名为种子 + 实体 scene_id 为 id、
     scene_id 为地名字符串、place 家族/父地点、无 scene_graph（place_tree 行给
     父链）→ 在场非空；兄弟/第 3 层祖先不越界；只读；段序与预算不变。

运行：``python -B tests/test_neighborhood.py``
只依赖 engine.state_store（造状态）+ engine.neighborhood；不装配引擎、不联网、
不写存档/日志。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_MODULES_BEFORE_IMPORT = set(sys.modules)
from engine.state_store import StateStore  # noqa: E402
from engine import neighborhood as _nb_mod  # noqa: E402
from engine.neighborhood import MAX_TOTAL_CHARS, build_neighborhood  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "engine" / "neighborhood.py"

HEAD_SCENE = "【场景】"
HEAD_PRESENT = "【在场】"
HEAD_OWNED = "【随身】"
HEAD_RELATION = "【结构关系】"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def section(text: str, head: str) -> str:
    """取某段正文（不带段头）；段不存在 → ""。"""
    for line in str(text or "").splitlines():
        if line.startswith(head):
            return line[len(head):]
    return ""


def names(text: str, head: str) -> list[str]:
    body = section(text, head)
    return [x for x in body.split("、") if x]


def add(state: StateStore, etype: str, name: str, *, scene: str = "",
        parent: str = "", importance: str = "minor",
        possessions: list | None = None, placed: bool = False) -> str:
    """造一条实体（既有 data.placement 字段；不 import coc）。"""
    core: dict = {"name": name}
    if possessions is not None:
        core["possessions"] = list(possessions)
    data: dict = {"core": core}
    if scene or parent or placed:
        data["placement"] = {"importance": importance, "scene_id": scene,
                             "parent_id": parent,
                             "coord": "/".join(x for x in (scene, parent) if x)}
    return state.create_entity(etype, data)


def set_scene(state: StateStore, scene_id: str, scene_name: str) -> None:
    state.register_type("scene_graph")
    state.set_data("scene_graph", "graph", {
        "placement": scene_id,
        "placement_name": scene_name,
        "places": {scene_id: {"id": scene_id, "name": scene_name,
                              "parent_id": ""}},
    })


def make_state() -> tuple[StateStore, dict]:
    """小世界：1 场景 / 1 PC / 1 NPC / 4 物品（随身 2、场景 2、他处 1）。"""
    state = StateStore()
    scene = add(state, "place", "海鸥旅社")
    set_scene(state, scene, "海鸥旅社")
    book = add(state, "item", "灯室记录簿", importance="major", placed=True)
    key = add(state, "item", "铜钥匙", importance="minor", placed=True)
    pc = add(state, "pc", "林远", possessions=[key, book])
    thomas = add(state, "npc", "托马斯·格林", scene=scene, importance="major")
    table = add(state, "item", "木桌", scene=scene, importance="minor")
    watch = add(state, "item", "旧怀表", scene=scene, parent=thomas,
                importance="major")
    elsewhere = add(state, "place", "灯塔")
    ticket = add(state, "item", "船票", scene=elsewhere, importance="major")
    unnamed = state.create_entity("item", {"core": {"name": ""},
                                           "placement": {"importance": "ambient",
                                                         "scene_id": scene}})
    return state, {"scene": scene, "pc": pc, "book": book, "key": key,
                   "thomas": thomas, "table": table, "watch": watch,
                   "elsewhere": elsewhere, "ticket": ticket,
                   "unnamed": unnamed}


# ============================================================
# 1. 场景 / 在场 / 随身 / 结构关系
# ============================================================
def test_sections() -> None:
    state, ids = make_state()
    text = build_neighborhood(state)
    check("有场景：块非空", bool(text), repr(text[:80]))
    check("【场景】= 当前场景名", section(text, HEAD_SCENE) == "海鸥旅社",
          section(text, HEAD_SCENE))
    check("【在场】按 importance 排序（major 先、同级实体表序）",
          names(text, HEAD_PRESENT) == ["托马斯·格林", "旧怀表", "木桌"],
          str(names(text, HEAD_PRESENT)))
    check("【在场】排除 PC / 他处实体 / 无名实体 / 随身物品",
          "林远" not in names(text, HEAD_PRESENT)
          and "船票" not in names(text, HEAD_PRESENT)
          and "铜钥匙" not in names(text, HEAD_PRESENT)
          and "" not in names(text, HEAD_PRESENT),
          str(names(text, HEAD_PRESENT)))
    check("【随身】= PC possessions 名字（按 importance 排序）",
          names(text, HEAD_OWNED) == ["灯室记录簿", "铜钥匙"],
          str(names(text, HEAD_OWNED)))
    rel = section(text, HEAD_RELATION)
    check("结构关系·at：PC 在 当前场景", "林远 在 海鸥旅社" in rel, rel)
    check("结构关系·contains：场景含在场实体",
          "海鸥旅社 含 托马斯·格林、旧怀表、木桌" in rel, rel)
    check("结构关系·contains：父实体含挂靠物",
          "托马斯·格林 含 旧怀表" in rel, rel)
    check("结构关系·owns：PC 持随身物品",
          "林远 持 灯室记录簿、铜钥匙" in rel, rel)
    check("他处实体不进本场景块", "船票" not in text and "灯塔" not in text,
          text.replace("\n", "⏎"))
    check("四段固定顺序且各一行",
          [ln.split("】")[0] + "】" for ln in text.splitlines()]
          == [HEAD_SCENE, HEAD_PRESENT, HEAD_OWNED, HEAD_RELATION],
          text.replace("\n", "⏎"))
    check("整块 ≤800 字", len(text) <= MAX_TOTAL_CHARS, f"len={len(text)}")


def test_scene_name_fallback() -> None:
    """placement_name 缺失时回退 places 行 name；再缺回退 place 实体 core.name。"""
    state = StateStore()
    scene = add(state, "place", "码头")
    add(state, "pc", "林远")
    state.register_type("scene_graph")
    state.set_data("scene_graph", "graph", {
        "placement": scene, "placement_name": "",
        "places": {scene: {"id": scene, "name": "码头", "parent_id": ""}},
    })
    check("地名回退 places 行",
          section(build_neighborhood(state), HEAD_SCENE) == "码头",
          build_neighborhood(state))
    state.set_data("scene_graph", "graph", {"placement": scene,
                                            "placement_name": "",
                                            "places": {}})
    check("地名回退 place 实体 core.name",
          section(build_neighborhood(state), HEAD_SCENE) == "码头",
          build_neighborhood(state))


# ============================================================
# 2. 场景回退（约定 §一.2）
# ============================================================
def test_scene_fallback() -> None:
    """无 scene_graph → clock.now.place → PC placement.scene_id → 空串。"""
    # ① 有 clock.now.place，且地名对得上 place 实体 → 用实体 id，at/contains 仍可投影
    state = StateStore()
    dock = add(state, "place", "码头")
    add(state, "pc", "林远")
    add(state, "npc", "船工", scene=dock, importance="major")
    state.register_type("clock")
    state.set_data("clock", "now", {"day": 1, "slot": "夜晚", "place": "码头"})
    text = build_neighborhood(state)
    check("无 scene_graph、有 clock.now.place → 块非空", bool(text), repr(text[:60]))
    check("回退 clock：地名对得上 place 实体 → 【场景】出名字",
          section(text, HEAD_SCENE) == "码头", section(text, HEAD_SCENE))
    check("回退 clock：对得上实体时 at / contains 仍可投影",
          "林远 在 码头" in section(text, HEAD_RELATION)
          and "码头 含 船工" in section(text, HEAD_RELATION),
          section(text, HEAD_RELATION))

    # ② 地名对不上已登记 place → 仍出【场景】，但不编造在场
    loose = StateStore()
    add(loose, "pc", "林远")
    add(loose, "npc", "船工", scene="place_未登记", importance="major")
    loose.register_type("clock")
    loose.set_data("clock", "now", {"place": "车站"})
    loose_text = build_neighborhood(loose)
    check("回退 clock：地名对不上已登记 place → 仍出【场景】",
          section(loose_text, HEAD_SCENE) == "车站",
          loose_text.replace("\n", "⏎"))
    check("回退 clock：地名对不上 → 不编造在场（【在场】无）",
          section(loose_text, HEAD_PRESENT) == "无",
          loose_text.replace("\n", "⏎"))

    # ③ scene_graph 仍在时优先用图，clock 不回退
    pri = StateStore()
    hotel = add(pri, "place", "海鸥旅社")
    set_scene(pri, hotel, "海鸥旅社")
    add(pri, "pc", "林远")
    pri.register_type("clock")
    pri.set_data("clock", "now", {"place": "车站"})
    check("有 scene_graph → 优先用图（clock 不回退）",
          section(build_neighborhood(pri), HEAD_SCENE) == "海鸥旅社",
          section(build_neighborhood(pri), HEAD_SCENE))

    # ④ 无 scene_graph、无 clock → 回退 PC placement.scene_id
    coord = StateStore()
    coord_dock = add(coord, "place", "码头")
    add(coord, "pc", "林远", scene=coord_dock)
    check("无 scene_graph、无 clock → 回退 PC placement.scene_id",
          section(build_neighborhood(coord), HEAD_SCENE) == "码头",
          build_neighborhood(coord).replace("\n", "⏎"))

    # ⑤ 两者都无 → 空串
    blank = StateStore()
    add(blank, "place", "码头")
    add(blank, "pc", "林远")
    check("无 scene_graph、无 clock.now.place、无 PC 坐标 → 空串",
          build_neighborhood(blank) == "", build_neighborhood(blank))

    # ⑥ 回退路径不写状态
    snap = state.snapshot()
    build_neighborhood(state)
    check("回退 clock：不写状态（快照逐项相等）",
          state.snapshot() == snap, "snapshot changed")


# ============================================================
# 3. 空 / 坏档
# ============================================================
def test_empty() -> None:
    check("空 StateStore → 空串", build_neighborhood(StateStore()) == "",
          build_neighborhood(StateStore()))

    no_scene = StateStore()
    dock = add(no_scene, "place", "码头")
    add(no_scene, "pc", "林远")
    add(no_scene, "npc", "船工", scene=dock, importance="major")
    check("有实体但无 scene_graph → 空串", build_neighborhood(no_scene) == "",
          build_neighborhood(no_scene))

    scene_only = StateStore()
    scene = add(scene_only, "place", "码头")
    set_scene(scene_only, scene, "码头")
    check("有场景但无 PC 且场景空 → 空串",
          build_neighborhood(scene_only) == "",
          build_neighborhood(scene_only))

    check("无读口替身 → 空串（不抛异常）",
          build_neighborhood(object()) == "", build_neighborhood(object()))


class _BrokenState:
    def list_entities(self, *args, **kwargs):
        raise RuntimeError("坏档：实体表读失败")

    def get_data(self, *args, **kwargs):
        raise RuntimeError("坏档：typed_data 读失败")


class _WeirdState:
    def list_entities(self, *args, **kwargs):
        return [None, 42, "x", {"id": "npc_1", "type": "npc", "data": None},
                {"id": "place_1", "type": "place", "data": {"core": {}}}]

    def get_data(self, *args, **kwargs):
        return "不是字典"          # 坏类型应被 _as_dict 吞掉


class _NonIterableState:
    def list_entities(self, *args, **kwargs):
        return 42                 # 坏表类型：不可迭代 → 按空表处理

    def get_data(self, *args, **kwargs):
        return {}


def test_broken_state() -> None:
    check("读口全抛异常 → 空串（不抛出）",
          build_neighborhood(_BrokenState()) == "",
          build_neighborhood(_BrokenState()))
    check("坏实体行/坏字段 → 空串（不抛、不编）",
          build_neighborhood(_WeirdState()) == "",
          build_neighborhood(_WeirdState()))
    check("实体表返回不可迭代值 → 空串（不抛出）",
          build_neighborhood(_NonIterableState()) == "",
          build_neighborhood(_NonIterableState()))


# ============================================================
# 4. 只读
# ============================================================
def test_readonly() -> None:
    state, _ids = make_state()
    snap_before = state.snapshot()
    audit_before = len(snap_before["audit"])
    round_before = state.get_round()
    entities_before = len(state.list_entities(only_world=False))
    events_before = len(state.get_events(limit=1000))

    first = build_neighborhood(state)
    second = build_neighborhood(state)
    snap_after = state.snapshot()

    check("无写：两次调用输出一致", first == second, "output changed")
    check("无写：StateStore 快照逐项相等（实体/标签/事件/typed_data/审计/轮次）",
          snap_after == snap_before, "snapshot changed")
    check("无写：审计条数不增、轮次不变",
          len(snap_after["audit"]) == audit_before
          and state.get_round() == round_before,
          f"audit={len(snap_after['audit'])} round={state.get_round()}")
    check("无建：实体数与事件数不变",
          len(state.list_entities(only_world=False)) == entities_before
          and len(state.get_events(limit=1000)) == events_before,
          "entities/events changed")


# ============================================================
# 5. 上限（病态长名压测）
# ============================================================
def test_budget() -> None:
    state = StateStore()
    scene = add(state, "place", "很长的场景名" * 10)     # 60 字
    set_scene(state, scene, "很长的场景名" * 10)
    long_name = "很长的名字" * 10                        # 50 字
    pc_items = [add(state, "item", f"{long_name}随身{i}") for i in range(8)]
    add(state, "pc", "测试员", possessions=pc_items)
    for i in range(20):
        add(state, "npc", f"{long_name}人物{i}", scene=scene,
            importance=("major" if i % 3 == 0 else "minor"))
    text = build_neighborhood(state)
    check("超长名字/多实体：块非空且 ≤800 字",
          bool(text) and len(text) <= MAX_TOTAL_CHARS, f"len={len(text)}")
    check("超长名字：四段标题仍在（截断不吞段）",
          all(head in text for head in
              (HEAD_SCENE, HEAD_PRESENT, HEAD_OWNED, HEAD_RELATION)),
          text[:80])


# ============================================================
# 6. import 边界
# ============================================================
def test_import_boundary() -> None:
    new_modules = set(sys.modules) - _MODULES_BEFORE_IMPORT
    forbidden = sorted(
        name for name in new_modules
        if name in {"main", "coc"} or name.startswith("coc."))
    check("未 import coc / main", not forbidden, f"new_forbidden={forbidden}")

    tree = ast.parse(ENGINE_FILE.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    roots = {name.split(".")[0] for name in imported}
    check("源码零 coc/main 依赖（本模块仅 __future__）",
          roots <= {"__future__"} and not (roots & {"coc", "main"}),
          f"imports={sorted(imported)}")
    check("neighborhood 可被独立导入（无引擎装配副作用）",
          callable(_nb_mod.build_neighborhood))


# ============================================================
# 7. 在场匹配（2026-12-12 约定 §一.3）
# ============================================================
def test_presence_matching() -> None:
    """地名 / id / 场景家族三种登记形态都算在场；不越界、不写状态。"""
    # ① clock.now.place 为地名、实体 placement.scene_id 为 place id → 在场非空
    by_id = StateStore()
    dock = add(by_id, "place", "码头")
    add(by_id, "pc", "林远")
    add(by_id, "npc", "船工", scene=dock, importance="major")
    by_id.register_type("clock")
    by_id.set_data("clock", "now", {"day": 1, "slot": "夜晚", "place": "码头"})
    text = build_neighborhood(by_id)
    check("地名种子 + id 坐标 → 【在场】非空",
          names(text, HEAD_PRESENT) == ["船工"],
          text.replace("\n", "⏎"))
    check("地名种子 + id 坐标 → 结构关系仍投影 at/contains",
          "林远 在 码头" in section(text, HEAD_RELATION)
          and "码头 含 船工" in section(text, HEAD_RELATION),
          section(text, HEAD_RELATION))

    # ② 实体 placement.scene_id 存的是地名（字符串）→ 在场非空
    by_name = StateStore()
    add(by_name, "place", "码头")
    add(by_name, "pc", "林远")
    add(by_name, "npc", "船工", scene="码头", importance="major")
    by_name.register_type("clock")
    by_name.set_data("clock", "now", {"place": "码头"})
    text = build_neighborhood(by_name)
    check("scene_id 为地名字符串 → 【在场】非空",
          names(text, HEAD_PRESENT) == ["船工"],
          text.replace("\n", "⏎"))

    # ③ clock.now.place 直接是 place id → 【场景】出地名（不露 id），在场非空
    by_seed_id = StateStore()
    dock2 = add(by_seed_id, "place", "码头")
    add(by_seed_id, "pc", "林远")
    add(by_seed_id, "npc", "船工", scene=dock2, importance="major")
    by_seed_id.register_type("clock")
    by_seed_id.set_data("clock", "now", {"place": dock2})
    text = build_neighborhood(by_seed_id)
    check("clock.now.place 为 id → 【场景】出地名（不露实体 id）",
          section(text, HEAD_SCENE) == "码头",
          text.replace("\n", "⏎"))
    check("clock.now.place 为 id → 【在场】非空",
          names(text, HEAD_PRESENT) == ["船工"],
          text.replace("\n", "⏎"))

    # ④ 场景家族（父地点）：当前是子场景，实体登记在父地点也算在场
    family = StateStore()
    port = add(family, "place", "灰港码头")
    west = add(family, "place", "码头西端", parent=port)     # 父子边=既有 placement.parent_id
    pier = add(family, "place", "防波堤")
    add(family, "pc", "林远")
    add(family, "npc", "渔夫", scene=port, importance="major")
    add(family, "npc", "值夜人", scene=west, importance="minor")
    add(family, "item", "缆绳", scene=port, importance="minor")
    add(family, "npc", "闲人", scene=pier, importance="major")
    family.register_type("clock")
    family.set_data("clock", "now", {"place": "码头西端"})
    text = build_neighborhood(family)
    check("场景家族·父地点实体算在场（子场景当前）",
          names(text, HEAD_PRESENT) == ["渔夫", "值夜人", "缆绳"],
          text.replace("\n", "⏎"))
    check("场景家族不越界：兄弟地点实体不在场",
          "闲人" not in names(text, HEAD_PRESENT),
          text.replace("\n", "⏎"))
    check("场景家族：结构关系用当前地名承载（不重复写父地点含）",
          "码头西端 含 渔夫" in section(text, HEAD_RELATION)
          and "灰港码头 含 渔夫" not in section(text, HEAD_RELATION),
          section(text, HEAD_RELATION))

    # ⑤ 无 scene_graph（ref 形态）：place_tree 行给父链 → 父地点实体也算在场
    ref_like = StateStore()
    town = add(ref_like, "place", "灰港镇")
    room = add(ref_like, "place", "灯塔底层门前")            # 实体自身 parent 为空
    add(ref_like, "pc", "林远")
    add(ref_like, "npc", "看守", scene=town, importance="major")
    ref_like.register_type("place_tree")
    ref_like.set_data("place_tree", "places", {
        room: {"id": room, "name": "灯塔底层门前", "parent_id": town}})
    ref_like.register_type("clock")
    ref_like.set_data("clock", "now", {"place": "灯塔底层门前"})
    text = build_neighborhood(ref_like)
    check("无 scene_graph、place_tree 有父链 → 父地点实体算在场",
          names(text, HEAD_PRESENT) == ["看守"],
          text.replace("\n", "⏎"))

    # ⑥ 家族最多 3 节点（当前 + 2 层祖先）：更上层地点不再命中
    deep = StateStore()
    lv1 = add(deep, "place", "灰港镇")
    lv2 = add(deep, "place", "灯塔街", parent=lv1)
    lv3 = add(deep, "place", "灯塔院", parent=lv2)
    lv4 = add(deep, "place", "灯塔院门前", parent=lv3)
    add(deep, "pc", "林远")
    add(deep, "npc", "门房", scene=lv4, importance="minor")
    add(deep, "npc", "街坊", scene=lv2, importance="minor")
    add(deep, "npc", "镇民", scene=lv1, importance="major")
    deep.register_type("clock")
    deep.set_data("clock", "now", {"place": "灯塔院门前"})
    text = build_neighborhood(deep)
    check("家族上溯 2 层内算在场（门前/院/街）",
          "门房" in names(text, HEAD_PRESENT)
          and "街坊" in names(text, HEAD_PRESENT),
          text.replace("\n", "⏎"))
    check("家族不超过 3 节点：第 3 层祖先不命中",
          "镇民" not in names(text, HEAD_PRESENT),
          text.replace("\n", "⏎"))

    # ⑦ 只读：新匹配路径仍不写状态、不建实体
    snap = family.snapshot()
    build_neighborhood(family)
    check("在场匹配：不写状态（快照逐项相等）", family.snapshot() == snap,
          "snapshot changed")

    # ⑧ 段序 / 段头不变（格式不因新匹配改动）
    check("新匹配路径：四段固定顺序且各一行",
          [ln.split("】")[0] + "】" for ln in text.splitlines()]
          == [HEAD_SCENE, HEAD_PRESENT, HEAD_OWNED, HEAD_RELATION],
          text.replace("\n", "⏎"))
    check("新匹配路径：整块 ≤800 字", len(text) <= MAX_TOTAL_CHARS, f"len={len(text)}")


def main() -> int:
    print("P1 结构邻域测试：")
    test_sections()
    test_scene_name_fallback()
    test_scene_fallback()
    test_presence_matching()
    test_empty()
    test_broken_state()
    test_readonly()
    test_budget()
    test_import_boundary()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
