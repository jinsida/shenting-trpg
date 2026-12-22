# -*- coding: utf-8 -*-
"""事实守卫认场景物品测试（2026-12-13）
=========================================

根因：事实清单只注「物品」行（随身 possessions），不注当前场景里的 item 实体；
玩家拿场景物品被事实核查器判冲突 → 输入被改写为「试图…」。
本测试固定「场景物品」行的行为与判定边界：

  1. 有当前场景 + 场景内未持有 item → 注「场景物品：X、Y」；
  2. 已持有（在 possessions）的不进场景物品行（只留随身行，两行互斥）；
  3. 异场景 / 无坐标 item 不进；
  4. 无场景 → 不注该行；有当前场景但场景内无物品 → 注「场景物品：无」（块不因此变空）；
  5. 当前场景只有地名（无 place 实体）时按地名匹配坐标（与 item_identity 同口径）；
  6. 只认当前场景本身，不沿父链扩展；
  7. fact_checker 提示词：输入说明含场景物品；规则 2 = 两行都没有才冲突；
     规则 3 明确「拿取场景物品不算冲突」；规则 4 范围含场景物品行；
  8. 旧行为不退化：mock 判定 / 五键解析四支不变；随身行数据源不变；
  9. 只读：build_fact_sheet 不改状态（快照逐项相等）。

运行：``python -B tests/test_fact_scene_items.py``
只依赖 engine.state_store（造状态）+ engine.narrative.fact_sheet + coc.fact_checker；
不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402
from engine.narrative.fact_sheet import (  # noqa: E402
    build_fact_sheet, scene_item_names)
from coc.fact_checker import FactChecker, _CHECK_SYSTEM  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SCENE_LABEL = "场景物品："
ITEM_LABELS = ("物品：", "随身：")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


# ------------------------------------------------------------
# 造状态（只走 StateStore 既有写口；不装配引擎）
# ------------------------------------------------------------
def add_clock(state: StateStore, place: str) -> None:
    state.register_type("clock")
    now = {"day": 1, "slot": "夜晚"}
    if place:
        now["place"] = place
    state.set_data("clock", "now", now)


def add_place(state: StateStore, name: str) -> str:
    return state.create_entity("place", {"core": {"name": name}})


def add_item(state: StateStore, name: str, *, scene: str = "") -> str:
    data = {"core": {"name": name},
            "placement": {"scene_id": scene} if scene else {}}
    return state.create_entity("item", data)


def add_pc(state: StateStore, possessions: list[str]) -> str:
    return state.create_entity(
        "pc", {"core": {"name": "林久", "possessions": list(possessions)}})


def lines_of(text: str) -> list[str]:
    return [ln for ln in str(text or "").splitlines()]


def scene_lines(text: str) -> list[str]:
    return [ln for ln in lines_of(text) if ln.startswith(SCENE_LABEL)]


def item_lines(text: str) -> list[str]:
    return [ln for ln in lines_of(text) if ln.startswith(ITEM_LABELS)]


# ============================================================
# 1. 场景物品行：只列当前场景内未持有的 item
# ============================================================
def test_scene_items_line() -> None:
    state = StateStore()
    add_clock(state, "旧宅门厅")
    pid = add_place(state, "旧宅门厅")
    flashlight = add_item(state, "手电筒", scene=pid)
    knife = add_item(state, "餐刀", scene=pid)          # 已持有 → 只留随身
    clock_elsewhere = add_item(state, "别处的钟", scene="place_other")
    shadow = add_item(state, "无坐标的影", scene="")
    add_pc(state, [knife])

    text = build_fact_sheet(state)
    scene = scene_lines(text)
    items = item_lines(text)

    check("有当前场景 + 未持有 item → 注「场景物品：手电筒」",
          scene == [SCENE_LABEL + "手电筒"], str(scene))
    check("只有一个场景物品行（不重复注）", len(scene) == 1, text)
    check("未持有 item 不出现在随身行",
          all(flashlight not in ln for ln in items), str(items))
    check("已持有 item（餐刀）不进场景物品行",
          "餐刀" not in scene[0], scene[0])
    check("已持有 item 仍留在随身行",
          any("餐刀" in ln for ln in items), str(items))
    check("异场景 item（别处的钟）不进场景物品行",
          "别处的钟" not in scene[0], scene[0])
    check("无坐标 item（无坐标的影）不进场景物品行",
          "无坐标的影" not in scene[0], scene[0])
    check("地点行照常（旧宅门厅）", "地点：旧宅门厅" in text, text)


# ============================================================
# 2. 无场景 → 不注场景物品行
# ============================================================
def test_no_scene_no_line() -> None:
    state = StateStore()
    add_clock(state, "")
    pid = add_place(state, "旧宅门厅")
    add_item(state, "手电筒", scene=pid)
    add_pc(state, [])

    text = build_fact_sheet(state)
    check("无当前场景 → 不注「场景物品」行", not scene_lines(text), text)
    check("无当前场景 → scene_item_names 为空", scene_item_names(state) == [],
          str(scene_item_names(state)))
    check("无当前场景 → 随身行照常（无）", item_lines(text) == ["物品：无"], text)


# ============================================================
# 3. 有场景但无物品 → 注「场景物品：无」（块不因此为空）
# ============================================================
def test_scene_without_items() -> None:
    state = StateStore()
    add_clock(state, "灯塔")
    add_place(state, "灯塔")
    add_pc(state, [])

    text = build_fact_sheet(state)
    check("有场景无物品 → 注「场景物品：无」",
          scene_lines(text) == [SCENE_LABEL + "无"], text)
    check("有场景无物品 → 地点行照常", "地点：灯塔" in text, text)
    check("块不因新增行而空", bool(text.strip()), repr(text))


# ============================================================
# 4. 当前场景只有地名（无 place 实体）→ 按地名匹配坐标
# ============================================================
def test_scene_name_fallback() -> None:
    state = StateStore()
    add_clock(state, "车站")
    add_item(state, "船票", scene="车站")      # 无 place 实体：坐标存地名
    add_pc(state, [])

    check("无 place 实体：坐标=地名也算当前场景",
          scene_item_names(state) == ["船票"], str(scene_item_names(state)))
    text = build_fact_sheet(state)
    check("无 place 实体：注「场景物品：船票」",
          scene_lines(text) == [SCENE_LABEL + "船票"], text)


# ============================================================
# 5. 只认当前场景本身（不沿父链扩展）
# ============================================================
def test_exact_scene_only() -> None:
    state = StateStore()
    add_clock(state, "二号房")
    room = add_place(state, "二号房")
    inn = add_place(state, "海员之家")
    state.register_type("scene_graph")
    state.set_data("scene_graph", "graph",
                   {"placement": room, "placement_name": "二号房"})
    add_item(state, "房里的灯", scene=room)
    add_item(state, "楼下的钟", scene=inn)     # 父场景物品不在眼前
    add_pc(state, [])

    check("当前场景 item 在列", scene_item_names(state) == ["房里的灯"],
          str(scene_item_names(state)))
    text = build_fact_sheet(state)
    check("父场景 item 不进场景物品行",
          scene_lines(text) == [SCENE_LABEL + "房里的灯"], text)


# ============================================================
# 6. fact_checker prompt：输入说明 / 规则 2 / 规则 3 / 规则 4
# ============================================================
def test_check_prompt_rules() -> None:
    p = _CHECK_SYSTEM
    check("输入说明含「场景物品」",
          "场景物品" in p.split("【第一步", 1)[0], "")
    check("输入说明：当前场景里可拿取的物品",
          "当前场景里可拿取的物品" in p, "")
    check("规则 2：既不在物品行也不在场景物品行 → 冲突",
          "既不在事实清单的「物品」行，也不在「场景物品」行 → 冲突" in p, "")
    check("规则 3：拿取场景物品不算冲突",
          "拿取「场景物品」行里的物品" in p and "不算冲突" in p, "")
    check("规则 4：核查范围含物品行与场景物品行",
          "本核查只针对「物品」行与「场景物品」行" in p, "")
    check("focused_input 规则同步两行口径",
          "与「物品」/「场景物品」行都不符" in p, "")
    check("生产 prompt 无测试词",
          "凭空掏出" not in p, "")


# ============================================================
# 7. 旧行为不退化：mock 判定 / 五键解析四支
# ============================================================
def test_old_checker_behavior() -> None:
    fc = FactChecker(llm=None)

    plain = fc._mock_check("我拿起手电筒。")
    check("mock：普通输入仍放行",
          plain.get("conflict") is False and plain.get("actions") == [], str(plain))
    hit = fc._mock_check("我凭空掏出手枪。")
    check("mock：测试词仍判冲突且 focused 固定",
          hit.get("conflict") is True and hit.get("focused_input") == "掏出手枪。",
          str(hit))

    empty = FactChecker._parse_verdict("")
    check("解析：空输出=无冲突放行",
          empty.get("conflict") is False and empty.get("actions") == [], str(empty))

    meta = FactChecker._parse_verdict('{"is_meta": true, "conflict": true}')
    check("解析：元层短路优先于 conflict",
          meta.get("is_meta") is True and meta.get("conflict") is False, str(meta))

    conflict = FactChecker._parse_verdict(
        '{"conflict": true, "reason": "x", "focused_input": "掏出手枪。"}')
    check("解析：conflict=true 三键且 actions 空",
          conflict.get("conflict") is True
          and conflict.get("focused_input") == "掏出手枪。"
          and conflict.get("actions") == [], str(conflict))

    acts = FactChecker._parse_verdict('{"actions": ["拿起手电筒", " ", "看门"]}')
    check("解析：actions 拆解逐项 strip 滤空保序",
          acts.get("actions") == ["拿起手电筒", "看门"], str(acts))

    bad = FactChecker._parse_verdict("这不是 JSON")
    check("解析：非法输出放行",
          bad.get("conflict") is False and bad.get("actions") == [], str(bad))


# ============================================================
# 8. 随身行数据源不变（只读 possessions；场景物品不串行）
# ============================================================
def test_possessions_line_unchanged() -> None:
    state = StateStore()
    add_clock(state, "六号房")
    pid = add_place(state, "六号房")
    held = add_item(state, "旧怀表", scene=pid)
    unheld = add_item(state, "铜钥匙", scene=pid)
    add_pc(state, [held])

    text = build_fact_sheet(state)
    items = item_lines(text)
    check("随身行只含 possessions 项", items == ["物品：旧怀表"], str(items))
    check("未持有的场景物品不串进随身行",
          all(unheld not in ln for ln in items), str(items))
    check("场景物品行与随身行互斥",
          scene_lines(text) == [SCENE_LABEL + "铜钥匙"], text)


# ============================================================
# 9. 只读：build_fact_sheet 不改状态
# ============================================================
def test_readonly() -> None:
    state = StateStore()
    add_clock(state, "旧宅门厅")
    pid = add_place(state, "旧宅门厅")
    add_item(state, "手电筒", scene=pid)
    add_item(state, "餐刀", scene=pid)
    add_pc(state, [])

    snap_before = state.snapshot()
    round_before = state.get_round()
    audit_before = len(snap_before["audit"])

    first = build_fact_sheet(state)
    second = build_fact_sheet(state)
    snap_after = state.snapshot()

    check("无写：两次调用输出一致", first == second, first)
    check("无写：StateStore 快照逐项相等", snap_after == snap_before)
    check("无写：审计条数不增、轮次不变",
          len(snap_after["audit"]) == audit_before
          and state.get_round() == round_before)


def main() -> int:
    print("事实守卫认场景物品测试：")
    test_scene_items_line()
    test_no_scene_no_line()
    test_scene_without_items()
    test_scene_name_fallback()
    test_exact_scene_only()
    test_check_prompt_rules()
    test_old_checker_behavior()
    test_possessions_line_unchanged()
    test_readonly()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
