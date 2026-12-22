# -*- coding: utf-8 -*-
"""drop_item 意图处理器测试
=========================================

固定 ``coc/drop_intent.handle_drop`` 的形式判定、目标匹配与写入口径：

  1. 放下已持有 → 物品栏 -1、placement 转回当前场景（scene owner，同事务）；
  2. 未持有（世界里有 / 栏里没有）→ 拒 ``not_owned``，零写入；
  3. 无当前场景（无指针 / 地名未登记 place）→ 拒 ``no_current_scene``，零写入；
  4. 歧义（同名两件 / text 同长多解）→ 拒 ``ambiguous_target``，零写入；
  5. 事务原子性：placement 写失败 → 物品栏退回，不留半态；
  6. 旧行为不退化：非 drop 动词 / 非 action / 坏 intent → ``handled=False``、
     零写入、五键同形；场景里的其它物品不被顺手搬走；
  7. 不 import main / game_loop / kp_reconcile（处理器不属于生产接线）。

运行：``python -X utf8 -B tests/test_drop_intent.py``
只依赖 ``engine.state_store``（造状态）+ ``coc.drop_intent``；
不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402
from coc import drop_intent  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc.drop_intent import DROP_VERBS, handle_drop  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def intent_of(verb: str, target: str = "", kind: str = "action") -> dict:
    """造一条与 engine.intent_api.parse_intent 同形的意图（不调解析器）。"""
    return {
        "intent": kind,
        "action": {"verb": verb, "target": target},
        "query": {"kind": "unknown", "ref": ""},
        "source_span": [0, 0],
        "confidence": 0.9,
    }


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


def add_item(state: StateStore, name: str, *, scene: str = "",
             aliases: list[str] | None = None) -> str:
    core: dict = {"name": name}
    if aliases:
        core["aliases"] = list(aliases)
    data: dict = {"core": core}
    if scene:
        data["placement"] = {"scene_id": scene}
    return state.create_entity("item", data)


def add_pc(state: StateStore, possessions: list[str]) -> str:
    return state.create_entity(
        "pc", {"core": {"name": "林久", "possessions": list(possessions)}})


def held_state(*, place_name: str = "旧宅门厅",
               items: list[tuple[str, list[str] | None]] | None = None):
    """造「已登记 place + 若干已持有 item + PC」的最小状态。"""
    state = StateStore()
    add_clock(state, place_name)
    pid = add_place(state, place_name)
    specs = items if items is not None else [("手电筒", None)]
    item_ids = []
    for name, aliases in specs:
        item_ids.append(add_item(state, name, aliases=aliases))
    pc_id = add_pc(state, list(item_ids))
    return state, {"place": pid, "items": item_ids, "pc": pc_id}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {}).get("possessions") or [])


def placement_of(state: StateStore, item_id: str) -> dict:
    return entity_model.get_placement(state, item_id)


KEYS = {"ok", "handled", "applied", "reason", "event_id"}


def five_keys(res: dict) -> bool:
    return isinstance(res, dict) and set(res) == KEYS


# ============================================================
# 1. 放下已持有 → 栏里删、归属回场景
# ============================================================
def test_drop_success() -> None:
    state, ids = held_state()
    item_id, place_id = ids["items"][0], ids["place"]
    res = handle_drop(state, intent_of("放下", "手电筒"), round_no=5)

    check("放下：五键同形", five_keys(res), str(res))
    check("放下：ok=True / handled=True / applied=True",
          res["ok"] is True and res["handled"] is True
          and res["applied"] is True, str(res))
    check("放下：reason 为空串", res["reason"] == "", str(res))
    check("放下：event_id 为空串（本切片无 drop 事件链）",
          res["event_id"] == "", str(res))
    check("放下：物品栏 -1（entity_id 不再在栏）",
          possessions_of(state, ids["pc"]) == [], str(possessions_of(state, ids["pc"])))
    pl = placement_of(state, item_id)
    check("放下：scene_id 回当前场景", pl.get("scene_id") == place_id, str(pl))
    check("放下：owner_kind=scene / owner_id=场景 id",
          pl.get("owner_kind") == "scene" and pl.get("owner_id") == place_id, str(pl))
    check("放下：coord 落到场景（parent/槽为空）", pl.get("coord") == place_id, str(pl))
    ent = state.get_entity(item_id) or {}
    check("放下：item 实体仍在（不改名/不删实体）",
          ent.get("type") == "item"
          and ((ent.get("data") or {}).get("core") or {}).get("name") == "手电筒",
          str(ent))
    sources = [str(row.get("source") or "") for row in state.audit_tail(40)]
    check("放下：栏删经 inventory（source=drop_intent）",
          "drop_intent" in sources, str(state.audit_tail(8)))
    check("放下：坐标经 entity_model（source=entity_model）",
          "entity_model" in sources, str(state.audit_tail(8)))

    before = state.snapshot()
    again = handle_drop(state, intent_of("放下", "手电筒"), round_no=6)
    check("再放下同一件：not_owned / applied=False",
          again["ok"] is False and again["handled"] is True
          and again["applied"] is False
          and again["reason"] == "not_owned", str(again))
    check("再放下同一件：零写入", state.snapshot() == before)


def test_drop_text_and_alias() -> None:
    # 完整输入补全：target 只截到「手电」，靠 text 最长命中补全。
    state, ids = held_state()
    res = handle_drop(state, intent_of("放下", "手电"),
                      round_no=1, text="我把手电筒放下了")
    check("text 补全：target 截短也能落到已持有的手电筒",
          res["ok"] is True and res["applied"] is True
          and possessions_of(state, ids["pc"]) == [], str(res))

    # 「放在」与别名：target=电筒，item 名=手电筒、别名=电筒。
    state2, ids2 = held_state(items=[("手电筒", ["电筒"])])
    res2 = handle_drop(state2, intent_of("放在", "电筒"), round_no=2)
    check("别名：target=电筒 → 放下手电筒",
          res2["ok"] is True and res2["applied"] is True
          and possessions_of(state2, ids2["pc"]) == [], str(res2))
    pl = placement_of(state2, ids2["items"][0])
    check("别名：归属回场景", pl.get("owner_kind") == "scene"
          and pl.get("scene_id") == ids2["place"], str(pl))

    # 最长命中优先：同时持有「手电筒」与「旧手电筒」，text 只出现旧手电筒。
    state3, ids3 = held_state(items=[("手电筒", None), ("旧手电筒", None)])
    res3 = handle_drop(state3, intent_of("丢下", ""),
                       round_no=3, text="我把旧手电筒丢在桌上")
    check("最长命中：只放下「旧手电筒」，短名不被误伤",
          res3["ok"] is True
          and possessions_of(state3, ids3["pc"]) == [ids3["items"][0]],
          str((res3, possessions_of(state3, ids3["pc"]))))
    check("最长命中：旧手电筒归属回场景",
          placement_of(state3, ids3["items"][1]).get("scene_id") == ids3["place"])


# ============================================================
# 2. 未持有 → 拒 not_owned
# ============================================================
def test_not_owned_rejected() -> None:
    # 世界里有、栏里没有（场景物品不是「已持有」）。
    state = StateStore()
    add_clock(state, "旧宅门厅")
    pid = add_place(state, "旧宅门厅")
    item_id = add_item(state, "手电筒", scene=pid)
    pc_id = add_pc(state, [])
    before = state.snapshot()
    res = handle_drop(state, intent_of("放下", "手电筒"), round_no=1)
    check("未持有（场景物品）：ok=False / handled=True / applied=False",
          res["ok"] is False and res["handled"] is True
          and res["applied"] is False, str(res))
    check("未持有（场景物品）：reason=not_owned",
          res["reason"] == "not_owned", str(res))
    check("未持有（场景物品）：零写入（快照逐项相等）", state.snapshot() == before)
    check("未持有（场景物品）：场景坐标不动",
          placement_of(state, item_id).get("scene_id") == pid)

    # 已持有一件，但 target/text 指向另一件未持有的东西。
    state2, ids2 = held_state()
    before2 = state2.snapshot()
    res2 = handle_drop(state2, intent_of("丢下", "雨伞"), round_no=2)
    check("未持有（target 未登记）：not_owned / 零写入",
          res2["ok"] is False and res2["reason"] == "not_owned"
          and state2.snapshot() == before2, str(res2))
    check("未持有（target 未登记）：栏不变",
          possessions_of(state2, ids2["pc"]) == [ids2["items"][0]])

    # 空 target + 空 text：没有可落的目标 → not_owned。
    before3 = state2.snapshot()
    res3 = handle_drop(state2, intent_of("留在", "  "), round_no=3)
    check("空 target/text：not_owned / 零写入",
          res3["ok"] is False and res3["reason"] == "not_owned"
          and state2.snapshot() == before3, str(res3))

    # 无 PC：没有「已持有」可言 → not_owned，不抛。
    state4 = StateStore()
    add_clock(state4, "旧宅门厅")
    add_place(state4, "旧宅门厅")
    add_item(state4, "手电筒")
    before4 = state4.snapshot()
    res4 = handle_drop(state4, intent_of("放下", "手电筒"), round_no=4)
    check("无 PC：not_owned / 零写入",
          res4["ok"] is False and res4["reason"] == "not_owned"
          and state4.snapshot() == before4, str(res4))


# ============================================================
# 3. 无当前场景 → 拒 no_current_scene
# ============================================================
def test_no_scene_rejected() -> None:
    # 无场景指针、无 clock.now.place。
    state = StateStore()
    item_id = add_item(state, "手电筒")
    pc_id = add_pc(state, [item_id])
    before = state.snapshot()
    res = handle_drop(state, intent_of("放下", "手电筒"), round_no=1)
    check("无场景（无指针无 clock）：no_current_scene / 零写入",
          res["ok"] is False and res["handled"] is True
          and res["reason"] == "no_current_scene"
          and state.snapshot() == before, str(res))
    check("无场景：物品仍在栏里", possessions_of(state, pc_id) == [item_id])
    check("无场景：不写归属/坐标", "owner_kind" not in placement_of(state, item_id),
          str(placement_of(state, item_id)))

    # clock.place 有地名，但没登记成 place 实体 → 仍按无场景拒（drop 要写 scene_id）。
    state2 = StateStore()
    add_clock(state2, "车站")
    item_id2 = add_item(state2, "船票")
    pc_id2 = add_pc(state2, [item_id2])
    before2 = state2.snapshot()
    res2 = handle_drop(state2, intent_of("丢下", "船票"), round_no=2)
    check("无场景（地名未登记 place）：no_current_scene / 零写入",
          res2["ok"] is False and res2["reason"] == "no_current_scene"
          and state2.snapshot() == before2, str(res2))

    # 场景指针存在（无 clock.place）→ 有场景，可放下。
    state3 = StateStore()
    pid3 = add_place(state3, "旧宅书房")
    entity_scan.set_scene_active(state3, pid3, 3)
    item_id3 = add_item(state3, "钢笔")
    pc_id3 = add_pc(state3, [item_id3])
    res3 = handle_drop(state3, intent_of("放在", "钢笔"), round_no=3)
    check("场景指针：有场景即可放下",
          res3["ok"] is True and res3["applied"] is True
          and placement_of(state3, item_id3).get("scene_id") == pid3
          and possessions_of(state3, pc_id3) == [], str(res3))


# ============================================================
# 4. 歧义 → 拒 ambiguous_target
# ============================================================
def test_ambiguous_rejected() -> None:
    # text 里两个已持有 item 同为最长（「银币」「硬币」各 2 字）。
    state, ids = held_state(items=[("银币", None), ("硬币", None)])
    before = state.snapshot()
    res = handle_drop(state, intent_of("放下", ""),
                      round_no=1, text="我把银币和硬币都放下")
    check("歧义（text 同长多解）：ambiguous_target / zero write",
          res["ok"] is False and res["handled"] is True
          and res["reason"] == "ambiguous_target"
          and state.snapshot() == before, str(res))
    check("歧义：两件都还在栏里",
          possessions_of(state, ids["pc"]) == ids["items"],
          str(possessions_of(state, ids["pc"])))

    # 两件同名（栏里合法重复）→ 精确 target 也拒，不替 AI 选。
    state2, ids2 = held_state(items=[("手电筒", None), ("手电筒", None)])
    before2 = state2.snapshot()
    res2 = handle_drop(state2, intent_of("丢下", "手电筒"), round_no=2)
    check("歧义（精确同名两件）：ambiguous_target / zero write",
          res2["ok"] is False and res2["reason"] == "ambiguous_target"
          and state2.snapshot() == before2, str(res2))
    check("歧义（精确同名）：两件都在栏里",
          possessions_of(state2, ids2["pc"]) == ids2["items"])

    # 名称优先于别名：一件名=电筒、一件名=手电筒且别名=电筒 → 精确名唯一。
    state3, ids3 = held_state(items=[("手电筒", ["电筒"]), ("电筒", None)])
    res3 = handle_drop(state3, intent_of("放下", "电筒"), round_no=3)
    check("精确名优先：target=电筒 落到名为「电筒」的那件（非歧义）",
          res3["ok"] is True
          and possessions_of(state3, ids3["pc"]) == [ids3["items"][0]],
          str((res3, possessions_of(state3, ids3["pc"]))))


# ============================================================
# 5. 事务原子性：placement 写失败 → 栏删回滚
# ============================================================
def test_transaction_rollback() -> None:
    state, ids = held_state()
    item_id = ids["items"][0]
    before_possessions = possessions_of(state, ids["pc"])
    before_placement = placement_of(state, item_id)

    original = drop_intent.entity_model.set_placement

    def boom(*args, **kwargs):
        raise ValueError("boom_placement")

    drop_intent.entity_model.set_placement = boom
    try:
        res = handle_drop(state, intent_of("放下", "手电筒"), round_no=7)
    finally:
        drop_intent.entity_model.set_placement = original

    check("事务回滚：ok=False / applied=False",
          res["ok"] is False and res["handled"] is True
          and res["applied"] is False, str(res))
    check("事务回滚：reason 带 drop_error 前缀且保留异常原文",
          res["reason"].startswith("drop_error: ValueError: ")
          and "boom_placement" in res["reason"], res["reason"])
    check("事务回滚：物品栏恢复（remove 被退）",
          possessions_of(state, ids["pc"]) == before_possessions,
          str(possessions_of(state, ids["pc"])))
    check("事务回滚：坐标不变", placement_of(state, item_id) == before_placement,
          str(placement_of(state, item_id)))
    check("事务回滚：不留下 drop_intent 审计",
          all(str(row.get("source") or "") != "drop_intent"
              for row in state.audit_tail(40)))


# ============================================================
# 6. 旧行为不退化 / 五键同形 / 不碰生产接线
# ============================================================
def test_legacy_behavior() -> None:
    state, ids = held_state(items=[("手电筒", None)])
    # 另放一件场景物品：drop 只动目标，不顺手搬别的。
    other_id = add_item(state, "旧怀表", scene=ids["place"])
    before = state.snapshot()

    for verb in ("拿起", "拿走", "查看", "", "留在原地"):
        res = handle_drop(state, intent_of(verb, "手电筒"), round_no=1)
        check(f"非 drop 动词「{verb}」：handled=False / 零写入",
              res["handled"] is False and res["applied"] is False
              and five_keys(res) and state.snapshot() == before, str(res))

    for kind in ("query", "ooc", "meta", "clarify"):
        res = handle_drop(state, intent_of("放下", "手电筒", kind=kind), round_no=1)
        check(f"非 action 意图「{kind}」：handled=False / 零写入",
              res["handled"] is False and five_keys(res)
              and state.snapshot() == before, str(res))

    for bad in (None, {}, "放下", {"intent": "action", "action": None}):
        res = handle_drop(state, bad, round_no=1)
        check(f"坏 intent {bad!r}：handled=False / 零写入",
              res["handled"] is False and five_keys(res)
              and state.snapshot() == before, str(res))

    # 场景物品不被顺手改：坐标与实体 data 原样。
    check("旧行为：场景里的其它物品未被搬动",
          placement_of(state, other_id).get("scene_id") == ids["place"]
          and "owner_kind" not in placement_of(state, other_id),
          str(placement_of(state, other_id)))
    check("旧行为：栏里那件仍在", possessions_of(state, ids["pc"]) == ids["items"])
    check("旧行为：所有返回都是五键",
          all(len(r) == 5 and set(r) == KEYS for r in
              [handle_drop(state, intent_of("放下", "手电筒"), round_no=1)]))

    expected = {"放下", "放在", "丢下", "丢掉", "扔下", "留在"}
    check("放下词表 = 约定 6 个动词（逐字）", set(DROP_VERBS) == expected,
          str(DROP_VERBS))
    check("不 import main", "main" not in sys.modules,
          str([m for m in sys.modules if m == "main"]))
    check("不 import engine.game_loop", "engine.game_loop" not in sys.modules)
    check("不 import coc.kp_reconcile", "coc.kp_reconcile" not in sys.modules)


def main() -> int:
    print("drop_item 意图处理器测试：")
    test_drop_success()
    test_drop_text_and_alias()
    test_not_owned_rejected()
    test_no_scene_rejected()
    test_ambiguous_rejected()
    test_transaction_rollback()
    test_legacy_behavior()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
