# -*- coding: utf-8 -*-
"""fact_sheet 语义分组测试


只改展示分组：保留机器可解析标签逐字不变（地点：/场景物品：/物品：/随身：），
让 LLM 明确区分【当前场景】/【场景包含】/【玩家持有】/【玩家状态】：

  1. 分组顺序：当前场景 → 场景包含 → 玩家持有 → 玩家状态；
  2. 有当前场景但无场景物品 → 输出「场景物品：无」；
  3. 【玩家持有】只要 PC 存在就显示（空用既有「物品：无」/「随身：无」）；
  4. 【玩家状态】仅在 conditions 存在时出现；
  5. 旧标签（地点：/场景物品：/物品：/随身：）仍在，新旧头都保留逐字；
  6. 无当前场景且无身边/物品 → 不出场景组（全空世界 → 空串）；
  7. fact_sheet 只读：build_fact_sheet 前后状态快照逐项相等、审计不增、轮次不变；
  8. 依赖不变：item_identity 仍能从分组后的块里读出随身行。

运行：``python -X utf8 -B tests/test_fact_sheet_groups.py``
只依赖 engine.state_store（造状态）+ engine.narrative.fact_sheet + item_identity 只读解析；
不装配引擎、不联网、不写存档/日志、不写状态。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.narrative.fact_sheet import build_fact_sheet  # noqa: E402
from coc.item_identity import _fact_sheet_item_names  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
HEADER = "【此刻】\n随身所列即全部可用物品。"
HEADER_LEGACY = "【事实清单·以本表为准】\n本表所列物品即全部可用物品。"
GROUP_SCENE = "【当前场景】"
GROUP_CONTAINS = "【场景包含】"
GROUP_OWNED = "【玩家持有】"
GROUP_STATUS = "【玩家状态】"
GROUPS = (GROUP_SCENE, GROUP_CONTAINS, GROUP_OWNED, GROUP_STATUS)


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


# ------------------------------------------------------------
# 造状态（只走 StateStore 既有写口；不装配引擎）
# ------------------------------------------------------------
def make_state(*, place="六号房", with_scene_item=True, with_npc=True,
               with_pc=True, possessions=("旧怀表",), conditions=None):
    """小世界：clock + place + 身边 NPC + 场景物品 + PC（可带 conditions）。"""
    state = StateStore()
    state.register_type("clock")
    now: dict = {}
    if place:
        now = {"day": 1, "slot": "夜晚", "place": place}
    state.set_data("clock", "now", now)
    place_id = ""
    if place:
        place_id = state.create_entity("place", {"core": {"name": place}})
    state.register_type("npc_location")
    state.set_data("npc_location", "locations", {})
    if with_npc:
        state.create_entity(
            "npc", {"core": {"name": "老板娘"},
                    "placement": {"scene_id": place_id}})
    if with_scene_item and place:
        state.create_entity(
            "item", {"core": {"name": "铜钥匙"},
                     "placement": {"scene_id": place_id}})
    pc_id = None
    if with_pc:
        core = {"name": "林远", "possessions": list(possessions)}
        if conditions is not None:
            core["conditions"] = conditions
        pc_id = state.create_entity("pc", {"core": core})
    return state, pc_id


def build(state: StateStore, *, legacy: bool) -> str:
    """按指定头/行标签开关构建事实块（用完恢复原 config 值）。"""
    old = bool(getattr(config, "FACT_SHEET_LEGACY_HEADER", False))
    try:
        config.FACT_SHEET_LEGACY_HEADER = legacy
        return build_fact_sheet(state)
    finally:
        config.FACT_SHEET_LEGACY_HEADER = old


def body_lines(text: str) -> list[str]:
    """事实块正文行（去掉头两行；头行由 fact_sheet_header 固定）。"""
    return str(text or "").splitlines()[2:]


# ============================================================
# 1. 分组顺序 + 组内包住既有行
# ============================================================
def test_group_order() -> None:
    state, _pc = make_state(conditions=[{"name": "流血"}])
    text = build(state, legacy=True)
    lines = body_lines(text)

    check("四个分组标题齐全（旧头）",
          all(g in lines for g in GROUPS), str(lines))
    idx = {g: lines.index(g) for g in GROUPS if g in lines}
    check("分组顺序：当前场景→场景包含→玩家持有→玩家状态",
          all(g in idx for g in GROUPS)
          and [idx[g] for g in GROUPS] == sorted(idx[g] for g in GROUPS),
          str(lines))
    check("头两行不变（旧头）", text.startswith(HEADER_LEGACY + "\n"),
          repr(text[:40]))
    check("【当前场景】包住 地点：",
          GROUP_SCENE in lines and "地点：六号房" in lines
          and lines.index(GROUP_SCENE) < lines.index("地点：六号房")
          < lines.index(GROUP_CONTAINS), str(lines))
    check("【场景包含】包住 在场：与场景物品：",
          "在场：老板娘" in lines and "场景物品：铜钥匙" in lines
          and lines.index(GROUP_CONTAINS) < lines.index("在场：老板娘")
          < lines.index("场景物品：铜钥匙") < lines.index(GROUP_OWNED),
          str(lines))
    check("【玩家持有】包住 物品：",
          "物品：旧怀表" in lines
          and lines.index(GROUP_OWNED) < lines.index("物品：旧怀表")
          < lines.index(GROUP_STATUS), str(lines))
    check("【玩家状态】包住 状态：",
          "状态：流血" in lines
          and lines.index(GROUP_STATUS) < lines.index("状态：流血"), str(lines))

    new_text = build(state, legacy=False)
    new_lines = body_lines(new_text)
    check("头两行不变（新头）", new_text.startswith(HEADER + "\n"),
          repr(new_text[:40]))
    check("新头分组顺序一致 + 标签换为 身边：/随身：",
          all(g in new_lines for g in GROUPS)
          and new_lines.index(GROUP_SCENE) < new_lines.index(GROUP_CONTAINS)
          < new_lines.index(GROUP_OWNED) < new_lines.index(GROUP_STATUS)
          and "身边：老板娘" in new_lines
          and "随身：旧怀表" in new_lines, str(new_lines))


# ============================================================
# 2. 有当前场景但无场景物品 → 「场景物品：无」
# ============================================================
def test_empty_scene_items_none() -> None:
    state, _pc = make_state(with_scene_item=False, with_npc=False)
    lines = body_lines(build(state, legacy=True))

    check("有当前场景但无场景物品 → 输出「场景物品：无」",
          "场景物品：无" in lines, str(lines))
    check("「场景物品：无」位于【场景包含】组内",
          GROUP_CONTAINS in lines
          and lines.index(GROUP_CONTAINS) < lines.index("场景物品：无"),
          str(lines))
    check("无场景物品不编造物品名", "场景物品：铜钥匙" not in lines, str(lines))


# ============================================================
# 3. 【玩家持有】只要 PC 存在就显示
# ============================================================
def test_player_owned_always() -> None:
    state, _pc = make_state(place="", with_scene_item=False, with_npc=False,
                            possessions=())
    old_lines = body_lines(build(state, legacy=True))
    check("PC 存在（空持有）→ 必有【玩家持有】（旧头）",
          GROUP_OWNED in old_lines, str(old_lines))
    check("空持有用既有「物品：无」", "物品：无" in old_lines, str(old_lines))

    new_lines = body_lines(build(state, legacy=False))
    check("PC 存在（空持有）→ 必有【玩家持有】（新头）",
          GROUP_OWNED in new_lines, str(new_lines))
    check("空持有用既有「随身：无」", "随身：无" in new_lines, str(new_lines))

    no_pc, _ = make_state(place="", with_scene_item=False, with_npc=False,
                          with_pc=False)
    no_pc_lines = body_lines(build(no_pc, legacy=True))
    check("无 PC → 不出【玩家持有】", GROUP_OWNED not in no_pc_lines,
          str(no_pc_lines))


# ============================================================
# 4. 【玩家状态】仅在 conditions 存在时出现
# ============================================================
def test_status_only_with_conditions() -> None:
    with_cond, _pc = make_state(conditions=[
        {"name": "流血"},
        {"name": "中毒"},
    ])
    lines = body_lines(build(with_cond, legacy=True))
    check("有 conditions → 出【玩家状态】与 状态：",
          GROUP_STATUS in lines and "状态：流血、中毒" in lines, str(lines))
    check("状态行是事实块最后一行", lines[-1] == "状态：流血、中毒",
          str(lines[-1:]))

    for label, cond in (("无 conditions 键", None), ("conditions=[]", [])):
        state, _pc = make_state(conditions=cond)
        body = body_lines(build(state, legacy=True))
        check(f"{label} → 不出【玩家状态】", GROUP_STATUS not in body, str(body))
        check(f"{label} → 不出 状态：行",
              not any(ln.startswith("状态：") for ln in body), str(body))

    no_pc, _ = make_state(with_pc=False)
    no_pc_body = body_lines(build(no_pc, legacy=True))
    check("无 PC → 不出【玩家状态】", GROUP_STATUS not in no_pc_body,
          str(no_pc_body))


# ============================================================
# 5. 旧标签仍在（新旧头都逐字）
# ============================================================
def test_old_labels_preserved() -> None:
    state, _pc = make_state()
    for legacy in (True, False):
        lines = body_lines(build(state, legacy=legacy))
        tag = "旧头" if legacy else "新头"
        check(f"{tag}：地点：/场景物品：逐字保留",
              "地点：六号房" in lines and "场景物品：铜钥匙" in lines,
              str(lines))
        label = "物品：" if legacy else "随身："
        check(f"{tag}：{label} 行逐字保留", (label + "旧怀表") in lines,
              str(lines))

    check("item_identity 仍能从分组后事实块读出随身物品",
          _fact_sheet_item_names(state) == ["旧怀表"],
          str(_fact_sheet_item_names(state)))


# ============================================================
# 6. 无场景无组
# ============================================================
def test_no_scene_no_group() -> None:
    state, _pc = make_state(place="", with_scene_item=False, with_npc=False)
    lines = body_lines(build(state, legacy=True))
    check("无当前场景且无身边/物品 → 不出【当前场景】",
          GROUP_SCENE not in lines, str(lines))
    check("无当前场景且无身边/物品 → 不出【场景包含】",
          GROUP_CONTAINS not in lines, str(lines))
    check("无当前场景 → 无 地点：/场景物品： 行",
          not any(ln.startswith(("地点：", "场景物品：")) for ln in lines),
          str(lines))
    check("无场景时【玩家持有】仍在", GROUP_OWNED in lines, str(lines))

    empty = StateStore()
    empty.register_type("clock")
    empty.set_data("clock", "now", {})
    check("全空世界（无 PC/场景/时间）→ 空串（不注空组）",
          build_fact_sheet(empty) == "", repr(build_fact_sheet(empty)))


# ============================================================
# 7. 只读：build_fact_sheet 不改状态
# ============================================================
def test_readonly() -> None:
    cond = {"name": "流血", "source": "injury", "added_at": 1.0, "round": 6}
    state, pc_id = make_state(conditions=[cond])
    snap_before = state.snapshot()
    round_before = state.get_round()
    audit_before = len(snap_before["audit"])

    first = build(state, legacy=True)
    second = build(state, legacy=True)
    third = build(state, legacy=False)
    snap_after = state.snapshot()

    check("只读：两次旧头调用输出一致", first == second, first)
    check("只读：新旧头都只读（StateStore 快照逐项相等）",
          snap_after == snap_before, "state mutated")
    check("只读：审计条数不增、轮次不变",
          len(snap_after["audit"]) == audit_before
          and state.get_round() == round_before)
    check("只读：conditions 原记录保留",
          state.get_entity(pc_id)["data"]["core"]["conditions"] == [cond],
          str(state.get_entity(pc_id)["data"]["core"]["conditions"]))
    check("只读：新旧头都含分组标题",
          GROUP_SCENE in first and GROUP_SCENE in third, first + " || " + third)


def main() -> int:
    print("fact_sheet 语义分组测试：")
    test_group_order()
    test_empty_scene_items_none()
    test_player_owned_always()
    test_status_only_with_conditions()
    test_old_labels_preserved()
    test_no_scene_no_group()
    test_readonly()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
