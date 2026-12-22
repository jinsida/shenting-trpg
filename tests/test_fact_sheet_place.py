# -*- coding: utf-8 -*-
"""地点真值收口测试（2026-12-12）
================================
覆盖约定 §一.3：
  1. ``clock.now.place=灯塔``、``last_path=防波堤`` → 事实块出现「地点：灯塔」，
     且不出现「当前地点：防波堤」（轨迹另起「最后轨迹：防波堤」）；
  2. 无 ``now.place``、有 ``last_path``（裁断态）→ 只出现「最后轨迹」；
  3. 两者都无 → 无地点行（块为空串）；
  4. 不写状态：StateStore 快照逐项相等。

另加护栏（本次改动的不变量，不越界）：
  5. ``last_path`` 与 ``now.place`` 同值 → 不重复注「最后轨迹」；
  6. 裁断门保留：LOC=1 但未裁断 → 无「最后轨迹」行（状态机不动）；
  7. 开关法：LOC=0 → 不读轨迹、只注「地点：<now.place>」；
  8. ``place_inject`` 文案：``injection_line`` / ``trajectory_path`` 均为
     「最后轨迹」口径，且两个读口只读（快照逐项相等）。

运行：``python -B tests/test_fact_sheet_place.py``
只依赖 engine.state_store（造状态）+ engine.narrative.fact_sheet / place_inject；
不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 开关在 config import 时读 env：必须在 import config 之前固定。
os.environ["LOC_INTENT_PIPELINE"] = "1"

import config  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.narrative import fact_sheet as fs  # noqa: E402
from engine.narrative import place_inject as pi  # noqa: E402
from engine.narrative.fact_sheet import build_fact_sheet  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
LABEL = "最后轨迹："


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def make_state(place=None, path=None, cut: bool = True) -> StateStore:
    """小世界：只登记 clock + npc_location；轨迹走 place_inject 真实写口。"""
    state = StateStore()
    state.register_type("clock")
    state.register_type("npc_location")
    state.set_data("clock", "now", ({"place": place} if place else {}))
    if path:
        # 真实状态机：先记轨迹，再按「本轮是否裁断」推进 flag。
        pi.note_trajectory(state, 3, path)
        pi.note_assemble(state, 4, cut=cut)
    return state


def place_lines(text: str) -> list[str]:
    return [ln for ln in str(text or "").splitlines() if ln.startswith("地点：")]


# ============================================================
# 1. now.place 优先，last_path 不冒充当前地点
# ============================================================
def test_place_priority() -> None:
    state = make_state(place="灯塔", path="防波堤")
    text = build_fact_sheet(state)

    check("now.place=灯塔 → 出现「地点：灯塔」", "地点：灯塔" in text, text)
    check("不出现「当前地点」（文案已收口）", "当前地点" not in text, text)
    check("不出现「当前地点：防波堤」", "当前地点：防波堤" not in text, text)
    check("轨迹另起一行「最后轨迹：防波堤」",
          LABEL + "防波堤" in text, text)
    check("地点行只承载 now.place（防波堤不在「地点：」行里）",
          place_lines(text) == ["地点：灯塔"], str(place_lines(text)))
    check("「最后轨迹」只出现一次", text.count(LABEL) == 1, text)


# ============================================================
# 2. 无 now.place，有 last_path → 只「最后轨迹」
# ============================================================
def test_trajectory_only() -> None:
    state = make_state(place=None, path="防波堤")
    text = build_fact_sheet(state)

    check("无 now.place → 无「地点：」行", "地点：" not in text, text)
    check("有 last_path（裁断态）→ 出现「最后轨迹：防波堤」",
          LABEL + "防波堤" in text, text)


# ============================================================
# 3. 两者都无 → 无地点行（块空串）
# ============================================================
def test_neither() -> None:
    state = make_state()
    text = build_fact_sheet(state)

    check("两者都无 → 块为空串（无地点行）", text == "", repr(text[:80]))
    check("两者都无 → 文本不含「地点」/「最后轨迹」",
          "地点" not in text and LABEL not in text, text)


# ============================================================
# 4. 不写状态
# ============================================================
def test_readonly() -> None:
    state = make_state(place="灯塔", path="防波堤")
    snap_before = state.snapshot()
    audit_before = len(snap_before["audit"])
    round_before = state.get_round()

    first = build_fact_sheet(state)
    second = build_fact_sheet(state)
    snap_after = state.snapshot()

    check("无写：两次调用输出一致", first == second, first)
    check("无写：StateStore 快照逐项相等",
          snap_after == snap_before)
    check("无写：审计条数不增、轮次不变",
          len(snap_after["audit"]) == audit_before
          and state.get_round() == round_before)


# ============================================================
# 5. 同值不重复（轨迹 == 当前地点）
# ============================================================
def test_same_value_deduped() -> None:
    state = make_state(place="灯塔", path="灯塔")
    text = build_fact_sheet(state)

    check("last_path == now.place → 不注「最后轨迹」",
          LABEL not in text, text)
    check("同值仍注「地点：灯塔」", "地点：灯塔" in text, text)


# ============================================================
# 6. 裁断门保留（状态机不改）
# ============================================================
def test_cut_gate_kept() -> None:
    state = make_state(place="灯塔", path="防波堤", cut=False)
    text = build_fact_sheet(state)

    check("未裁断 → 不注「最后轨迹」（裁断门仍在）",
          LABEL not in text, text)
    check("未裁断 → 当前地点行照常", "地点：灯塔" in text, text)


# ============================================================
# 7. 开关法：LOC=0 → 不读轨迹
# ============================================================
def test_switch_off() -> None:
    old = bool(getattr(config, "LOC_INTENT_PIPELINE", False))
    try:
        config.LOC_INTENT_PIPELINE = False
        state = make_state(place="灯塔", path="防波堤")
        text = build_fact_sheet(state)
    finally:
        config.LOC_INTENT_PIPELINE = old

    check("LOC=0 → 不注轨迹行（开关法：关态零轨迹）",
          LABEL not in text, text)
    check("LOC=0 → 地点行仍按 now.place", "地点：灯塔" in text, text)


# ============================================================
# 8. place_inject 文案与只读
# ============================================================
def test_injection_line_label() -> None:
    state = make_state(place="灯塔", path="防波堤")
    snap_before = state.snapshot()

    line = pi.injection_line(state)
    path = pi.trajectory_path(state)
    snap_after = state.snapshot()

    check("injection_line 文案 = 「最后轨迹：」",
          line == LABEL + "防波堤", line)
    check("injection_line 不含「当前地点」", "当前地点" not in line, line)
    check("trajectory_path 返回裸路径", path == "防波堤", path)
    check("两个读口只读（快照逐项相等）",
          snap_after == snap_before)


# ============================================================
# 9. 场景回退：无 scene_graph → clock.now.place（与 P1 同源）
# ============================================================
def add_entity(state, etype, name, *, scene="", parent="", scene_only=False):
    data = {"core": {"name": name},
            "placement": {"scene_id": scene, "parent_id": parent}}
    return state.create_entity(etype, data, scene_only=scene_only)


def with_clock_place(state, place, day=1, slot="夜晚"):
    state.register_type("clock")
    state.set_data("clock", "now", {"day": day, "slot": slot, "place": place})


def build_with_scene_scoped(state):
    """临时打开 SCENE_SCOPED_ENTITIES（只在测试内 patch，不改默认值）。"""
    old = bool(getattr(config, "SCENE_SCOPED_ENTITIES", False))
    try:
        config.SCENE_SCOPED_ENTITIES = True
        return build_fact_sheet(state)
    finally:
        config.SCENE_SCOPED_ENTITIES = old


def test_scene_fallback_present() -> None:
    state = StateStore()
    with_clock_place(state, "六号房")
    place = add_entity(state, "place", "六号房")
    npc = add_entity(state, "npc", "老板娘", scene=place)
    state.register_type("npc_location")
    state.set_data("npc_location", "locations", {npc: {"status": "present"}})

    check("回退：_current_scene_id = place 实体 id",
          fs._current_scene_id(state) == place,
          fs._current_scene_id(state))
    check("回退：_current_scene_name = 六号房",
          fs._current_scene_name(state) == "六号房",
          fs._current_scene_name(state))
    groups = fs.present_groups_projected(state)
    check("无 scene_graph + clock.now.place + place 实体 + NPC present → present 非空",
          groups["present"] == ["老板娘"], str(groups))
    text = build_with_scene_scoped(state)
    check("开关 1：事实块出现在场行（在场/身边）且含老板娘",
          ("在场：" in text or "身边：" in text) and "老板娘" in text, text)


# ============================================================
# 10. 地名对不上 place 实体 → 保留地名（地名同时当 id 与名字）
# ============================================================
def test_scene_fallback_name_only() -> None:
    state = StateStore()
    with_clock_place(state, "车站")
    add_entity(state, "npc", "船工", scene="车站")

    check("对不上 place 实体 → 当前场景 id 保留地名",
          fs._current_scene_id(state) == "车站", fs._current_scene_id(state))
    check("对不上 place 实体 → 当前场景名保留地名",
          fs._current_scene_name(state) == "车站", fs._current_scene_name(state))
    groups = fs.present_groups_projected(state)
    check("坐标登记为地名 → present 非空（不猜别处）",
          groups["present"] == ["船工"], str(groups))


# ============================================================
# 11. 无图时 place_tree 撑起当前地名与父链
# ============================================================
def test_scene_family_place_tree() -> None:
    state = StateStore()
    with_clock_place(state, "二号房")
    state.register_type("place_tree")
    state.set_data("place_tree", "places", {
        "room_2": {"id": "room_2", "name": "二号房", "parent_id": "inn_1"},
        "inn_1": {"id": "inn_1", "name": "海员之家", "parent_id": ""},
    })
    add_entity(state, "npc", "前台", scene="inn_1")

    check("place_tree：当前场景 id = 行 id",
          fs._current_scene_id(state) == "room_2", fs._current_scene_id(state))
    check("place_tree：当前场景名 = 行 name",
          fs._current_scene_name(state) == "二号房", fs._current_scene_name(state))
    groups = fs.present_groups_projected(state)
    check("place_tree：父地点坐标算在场家族（present 非空）",
          groups["present"] == ["前台"], str(groups))


# ============================================================
# 12. 有 scene_graph 优先（clock 不回退）
# ============================================================
def test_scene_graph_priority() -> None:
    state = StateStore()
    with_clock_place(state, "六号房")
    room1 = add_entity(state, "place", "六号房")
    room2 = add_entity(state, "place", "二号房")
    state.register_type("scene_graph")
    state.set_data("scene_graph", "graph", {
        "placement": room2, "placement_name": "二号房"})
    add_entity(state, "npc", "老板娘", scene=room1)

    check("有图：当前场景 id 用图",
          fs._current_scene_id(state) == room2, fs._current_scene_id(state))
    check("有图：当前场景名用图",
          fs._current_scene_name(state) == "二号房", fs._current_scene_name(state))
    groups = fs.present_groups_projected(state)
    check("有图：clock 不回退（异场景 NPC 不在 present）",
          groups["present"] == [] and groups["unknown"] == ["老板娘"], str(groups))


# ============================================================
# 13. 无 clock → 当前场景空 → present 空
# ============================================================
def test_no_clock_empty() -> None:
    state = StateStore()
    place = add_entity(state, "place", "六号房")
    add_entity(state, "npc", "老板娘", scene=place)
    check("未注册 clock → 当前场景 id 空",
          fs._current_scene_id(state) == "" and fs._current_scene_name(state) == "",
          (fs._current_scene_id(state), fs._current_scene_name(state)))
    groups = fs.present_groups_projected(state)
    check("未注册 clock → present 空",
          groups["present"] == [], str(groups))

    empty_clock = StateStore()
    with_clock_place(empty_clock, "")
    empty_clock.set_data("clock", "now", {})
    add_entity(empty_clock, "place", "六号房")
    check("clock.now 无 place → 当前场景空",
          fs._current_scene_id(empty_clock) == "", fs._current_scene_id(empty_clock))
    check("clock.now 无 place → present 空",
          fs.present_groups_projected(empty_clock)["present"] == [],
          str(fs.present_groups_projected(empty_clock)))


# ============================================================
# 14. 回退不写状态
# ============================================================
def test_fallback_readonly() -> None:
    state = StateStore()
    with_clock_place(state, "六号房")
    place = add_entity(state, "place", "六号房")
    npc = add_entity(state, "npc", "老板娘", scene=place)
    state.register_type("npc_location")
    state.set_data("npc_location", "locations", {npc: {"status": "present"}})

    snap_before = state.snapshot()
    round_before = state.get_round()
    audit_before = len(snap_before["audit"])

    fs._current_scene_id(state)
    fs._current_scene_name(state)
    fs.present_groups_projected(state)
    build_with_scene_scoped(state)

    snap_after = state.snapshot()
    check("回退无写：快照逐项相等", snap_after == snap_before)
    check("回退无写：审计条数不增、轮次不变",
          len(snap_after["audit"]) == audit_before
          and state.get_round() == round_before)


# ============================================================
# 15. 开关法：SCENE_SCOPED_ENTITIES=0 旧行为不变
# ============================================================
def test_legacy_switch_zero_unchanged() -> None:
    state = StateStore()
    with_clock_place(state, "六号房")
    place = add_entity(state, "place", "六号房")
    add_entity(state, "npc", "老板娘", scene=place)
    add_entity(state, "npc", "无坐标的人", scene="")
    add_entity(state, "npc", "场景专属", scene=place, scene_only=True)

    old = bool(getattr(config, "SCENE_SCOPED_ENTITIES", False))
    try:
        config.SCENE_SCOPED_ENTITIES = False
        legacy = fs.present_groups(state)
        config.SCENE_SCOPED_ENTITIES = True
        scoped = fs.present_groups(state)
    finally:
        config.SCENE_SCOPED_ENTITIES = old

    check("开关 0：非 scene_only NPC 全进 present（旧行为）",
          set(legacy["present"]) == {"老板娘", "无坐标的人"}, str(legacy))
    check("开关 0：scene_only 不进 present（旧行为）",
          "场景专属" not in legacy["present"], str(legacy))
    check("开关 1：无坐标 NPC 不进 present（投影生效）",
          "无坐标的人" not in scoped["present"], str(scoped))
    check("开关 1：当前场景 NPC 进 present", "老板娘" in scoped["present"], str(scoped))


def main() -> int:
    print("地点真值收口测试：")
    test_place_priority()
    test_trajectory_only()
    test_neither()
    test_readonly()
    test_same_value_deduped()
    test_cut_gate_kept()
    test_switch_off()
    test_injection_line_label()
    # 2026-12-13 场景回退（无 scene_graph → clock.now.place，与 P1 同源）
    test_scene_fallback_present()
    test_scene_fallback_name_only()
    test_scene_family_place_tree()
    test_scene_graph_priority()
    test_no_clock_empty()
    test_fallback_readonly()
    test_legacy_switch_zero_unchanged()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
