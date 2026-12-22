# -*- coding: utf-8 -*-
"""take_item 意图处理器测试（2026-12-13）
=========================================

固定 ``coc/take_intent.handle_take`` 的形式判定与写入口径：

  1. 当前场景物品 → ``acquire_item`` 入栏（apply_event 落账、event_id 可回溯）；
  2. 不存在的 target → 拒（``item_not_in_scene``，零写入）；
  3. 异场景 / 无坐标 → 拒（``item_not_in_scene``，零写入）；
  4. 已持有 → no-op（``already_owned``，零写入、不重复入栏）；
  5. 非 take 动词 / 非 action 意图 → 不处理（``handled=False``，零写入）；
  6. 不 import main / game_loop / kp_reconcile（处理器不属于生产接线）。

运行：``python -B tests/test_take_intent.py``
只依赖 ``engine.state_store``（造状态）+ ``coc.take_intent``；
不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402
from coc.take_intent import TAKE_VERBS, handle_take  # noqa: E402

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


def add_item(state: StateStore, name: str, *, scene: str = "") -> str:
    data = {"core": {"name": name},
            "placement": {"scene_id": scene} if scene else {}}
    return state.create_entity("item", data)


def add_pc(state: StateStore, possessions: list[str]) -> str:
    return state.create_entity(
        "pc", {"core": {"name": "林久", "possessions": list(possessions)}})


def scene_state(*, place_name: str = "旧宅门厅", item_name: str = "手电筒",
                item_scene: str | None = None, possessions: list[str] | None = None):
    """造「当前场景 + 一件 item + PC」的最小状态，返回 (state, ids)。"""
    state = StateStore()
    add_clock(state, place_name)
    pid = add_place(state, place_name)
    item_id = add_item(state, item_name,
                       scene=pid if item_scene is None else item_scene)
    pc_id = add_pc(state, list(possessions or []))
    return state, {"place": pid, "item": item_id, "pc": pc_id}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {}).get("possessions") or [])


# ============================================================
# 1. 当前场景物品 → 入栏
# ============================================================
def test_scene_item_acquired() -> None:
    state, ids = scene_state()
    res = handle_take(state, intent_of("拿起", "手电筒"), round_no=7)

    check("场景物品：ok=True / handled=True / applied=True",
          res["ok"] is True and res["handled"] is True
          and res["applied"] is True, str(res))
    check("场景物品：reason 为空串", res["reason"] == "", str(res))
    check("场景物品：event_id 非空（可回溯）", bool(res["event_id"]), str(res))
    check("场景物品：PC 物品栏 +1（entity_id）",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids["pc"])))
    ent = state.get_entity(ids["item"]) or {}
    check("场景物品：item 实体仍在（不改成字符串）",
          ent.get("type") == "item"
          and (ent.get("data") or {}).get("core", {}).get("name") == "手电筒",
          str(ent))
    marker = state.get_data("event_apply", res["event_id"], None) or {}
    check("场景物品：apply 幂等标记 round / source 落账",
          marker.get("type") == "acquire_item" and marker.get("round") == 7
          and str(marker.get("source") or "").startswith("event_apply:"),
          str(marker))
    check("场景物品：写入 source 经 event_apply（审计可回溯）",
          any(str(row.get("source") or "").startswith("event_apply:")
              for row in state.audit_tail(30)),
          str(state.audit_tail(5)))

    # 再拿一次 → 已持有 no-op（不入栏两次）
    again = handle_take(state, intent_of("拿起", "手电筒"), round_no=8)
    check("再次拿同一件：no-op（already_owned / applied=False）",
          again["ok"] is True and again["handled"] is True
          and again["applied"] is False
          and again["reason"] == "already_owned", str(again))
    check("再次拿同一件：物品栏不重复",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids["pc"])))


# ============================================================
# 2. 不存在的 target → 拒
# ============================================================
def test_missing_target_rejected() -> None:
    state, _ = scene_state()
    before = state.snapshot()
    res = handle_take(state, intent_of("拿起", "不存在的枪"), round_no=1)

    check("不存在：ok=False / handled=True / applied=False",
          res["ok"] is False and res["handled"] is True
          and res["applied"] is False, str(res))
    check("不存在：reason=item_not_in_scene",
          res["reason"] == "item_not_in_scene", str(res))
    check("不存在：零写入（快照逐项相等）", state.snapshot() == before)

    # 同名但类型是 npc 的实体也不能拿
    npc_state = StateStore()
    add_clock(npc_state, "旧宅门厅")
    add_place(npc_state, "旧宅门厅")
    npc_state.create_entity("npc", {"core": {"name": "守夜人"}})
    add_pc(npc_state, [])
    before2 = npc_state.snapshot()
    res2 = handle_take(npc_state, intent_of("拿走", "守夜人"), round_no=2)
    check("同名非 item（npc）：拒 item_not_in_scene",
          res2["ok"] is False and res2["reason"] == "item_not_in_scene", str(res2))
    check("同名非 item：零写入", npc_state.snapshot() == before2)


# ============================================================
# 3. 异场景 / 无坐标 → 拒
# ============================================================
def test_wrong_scene_rejected() -> None:
    state, ids = scene_state(item_scene="place_other")
    before = state.snapshot()
    res = handle_take(state, intent_of("捡起", "手电筒"), round_no=1)

    check("异场景：ok=False / reason=item_not_in_scene",
          res["ok"] is False and res["reason"] == "item_not_in_scene", str(res))
    check("异场景：applied=False", res["applied"] is False, str(res))
    check("异场景：零写入（快照逐项相等）", state.snapshot() == before)
    check("异场景：未入栏", possessions_of(state, ids["pc"]) == [])

    state2, _ = scene_state(item_scene="")
    before2 = state2.snapshot()
    res2 = handle_take(state2, intent_of("掏出", "手电筒"), round_no=1)
    check("无坐标 item：拒 item_not_in_scene",
          res2["ok"] is False and res2["reason"] == "item_not_in_scene", str(res2))
    check("无坐标 item：零写入", state2.snapshot() == before2)


def test_no_scene_rejected() -> None:
    state = StateStore()
    add_clock(state, "")                    # 无 clock.now.place
    add_item(state, "手电筒", scene="")
    add_pc(state, [])
    before = state.snapshot()
    res = handle_take(state, intent_of("拿起", "手电筒"), round_no=1)
    check("无当前场景：拒 item_not_in_scene",
          res["ok"] is False and res["reason"] == "item_not_in_scene", str(res))
    check("无当前场景：零写入", state.snapshot() == before)


# ============================================================
# 4. 已持有 → no-op
# ============================================================
def test_already_owned_noop() -> None:
    state, ids = scene_state(item_scene=None, possessions=[])
    # 已持有：栏里已有该 item；坐标仍留在当前场景（acquire 不搬坐标）
    state.update_entity(ids["pc"], {"core": {"possessions": [ids["item"]]}},
                        source="test_fixture")
    before = state.snapshot()
    res = handle_take(state, intent_of("拿走", "手电筒"), round_no=1)

    check("已持有：ok=True / handled=True / applied=False",
          res["ok"] is True and res["handled"] is True
          and res["applied"] is False, str(res))
    check("已持有：reason=already_owned", res["reason"] == "already_owned", str(res))
    check("已持有：零写入（快照逐项相等）", state.snapshot() == before)
    check("已持有：物品栏仍只一件",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids["pc"])))

    # 已持有优先于场景判定：坐标在别处也仍是 no-op（不搬坐标、不重复入栏）
    state2, ids2 = scene_state(item_scene="place_other", possessions=[])
    state2.update_entity(ids2["pc"], {"core": {"possessions": [ids2["item"]]}},
                         source="test_fixture")
    before2 = state2.snapshot()
    res2 = handle_take(state2, intent_of("捡起", "手电筒"), round_no=2)
    check("已持有（异场景）：仍 no-op（already_owned）",
          res2["ok"] is True and res2["applied"] is False
          and res2["reason"] == "already_owned", str(res2))
    check("已持有（异场景）：零写入", state2.snapshot() == before2)


# ============================================================
# 5. 非 take 动词 / 非 action → 不处理
# ============================================================
def test_not_take_not_handled() -> None:
    state, ids = scene_state()
    before = state.snapshot()

    for verb in ("查看", "打开", "走", "拿起手"):
        res = handle_take(state, intent_of(verb, "手电筒"), round_no=1)
        check(f"非 take 动词「{verb}」：handled=False / 零写入",
              res["handled"] is False and res["applied"] is False
              and state.snapshot() == before, str(res))

    for kind in ("query", "ooc", "meta", "clarify"):
        res = handle_take(state, intent_of("拿起", "手电筒", kind=kind), round_no=1)
        check(f"非 action 意图「{kind}」：handled=False / 零写入",
              res["handled"] is False and res["applied"] is False
              and state.snapshot() == before, str(res))

    for bad in (None, {}, "拿起手电筒", {"intent": "action", "action": None}):
        res = handle_take(state, bad, round_no=1)
        check(f"坏 intent {bad!r}：handled=False / 零写入",
              res["handled"] is False and state.snapshot() == before, str(res))

    empty_target = handle_take(state, intent_of("拿起", "  "), round_no=1)
    check("take 动词 + 空 target：handled=True / item_not_in_scene",
          empty_target["handled"] is True
          and empty_target["reason"] == "item_not_in_scene"
          and state.snapshot() == before, str(empty_target))
    check("未处理路径不写栏", possessions_of(state, ids["pc"]) == [])


def test_scene_name_fallback() -> None:
    """当前场景只有地名（无 place 实体）→ 坐标=地名也算当前场景。"""
    state = StateStore()
    add_clock(state, "车站")
    item_id = add_item(state, "船票", scene="车站")
    pc_id = add_pc(state, [])
    res = handle_take(state, intent_of("收起", "船票"), round_no=4)
    check("地名兜底：ok/applied=True", res["ok"] is True
          and res["applied"] is True, str(res))
    check("地名兜底：入栏", possessions_of(state, pc_id) == [item_id],
          str(possessions_of(state, pc_id)))


# ============================================================
# 6. 词表 / 不 import 生产接线
# ============================================================
def test_scope_and_imports() -> None:
    expected = {"拿", "拿起", "拿走", "拿住", "拾起", "捡起",
                "收起", "收下", "取出", "掏出", "抓走", "带走"}
    check("拿取词表 = 约定 12 个动词（逐字）",
          set(TAKE_VERBS) == expected, str(TAKE_VERBS))
    check("不 import main", "main" not in sys.modules,
          str([m for m in sys.modules if m == "main"]))
    check("不 import engine.game_loop", "engine.game_loop" not in sys.modules)
    check("不 import coc.kp_reconcile", "coc.kp_reconcile" not in sys.modules)


def main() -> int:
    print("take_item 意图处理器测试：")
    test_scene_item_acquired()
    test_missing_target_rejected()
    test_wrong_scene_rejected()
    test_no_scene_rejected()
    test_already_owned_noop()
    test_scene_name_fallback()
    test_not_take_not_handled()
    test_scope_and_imports()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
