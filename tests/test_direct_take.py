# -*- coding: utf-8 -*-
"""直接拿取免检定测试（2026-12-13）
==================================


覆盖
----
1. **direct take 免 check**：``take_intent.handle_take`` 成功 → 写本轮
   ``direct_takes`` 记录；``strict_commit.reconcile`` 把该物品视为已落库
   （``covered_by=direct_take``），不生成 item-claim check / ``C_ITEM_RULE``；
2. **未知物品仍 check**：本轮新增但无 direct_take 记录的物品 →
   ``C_ITEM_RULE`` 仍在、``need_check=item``；
3. **失败不写**：拿取失败（``item_not_in_scene``）/ 已持有 no-op → 不写
   ``direct_takes``；失败也不产生免检；
4. **同轮 / 跨轮不误免**：同轮 direct take 只免自己的物品，同轮/近似名/跨轮
   的新增物品仍要求 check。

运行：``python -X utf8 -B tests/test_direct_take.py``
（``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
只依赖 ``engine.state_store``（造状态）+ ``coc.take_intent`` + ``coc.strict_commit``；
不装配引擎、不联网、不写存档/日志。

宪法依据
--------
· 分工原则：程序只做客观是否（这个 entity_id 是否由本轮 take 意图落库），
  拿什么、怎么拿仍归 AI；测试只验冲突/免检的机械结果，不验叙事。
· AI 判断权保留：未命中 direct_take 的新增物品不被程序顺手放过——照旧要求
  检定；程序不预判、不兜底。
· 完成 = 物理闭环：以 possessions/entity_id 与 ``direct_takes`` 记录为证伪面，
  不信任「意图解析成功」单端。
· 开关法：只验严格提交对账面；不新增生产开关、不切默认。
· 剃刀原理：纯测试；不新建管道、不跑 30、不碰 8000。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config                                        # noqa: E402
from engine.state_store import StateStore            # noqa: E402
from coc import inventory                            # noqa: E402
from coc import strict_commit                        # noqa: E402
from coc import take_intent                          # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
C_ITEM_RULE = strict_commit.C_ITEM_RULE
C_ITEM_TEXT = strict_commit.C_ITEM_TEXT


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


class StrictOn:
    """临时把 ``config.COC_STRICT_COMMIT`` 置 1；退出恢复原值。"""

    def __enter__(self):
        self.old = getattr(config, "COC_STRICT_COMMIT", False)
        config.COC_STRICT_COMMIT = True
        return self

    def __exit__(self, *_exc):
        config.COC_STRICT_COMMIT = self.old
        return False


def intent_of(verb: str, target: str = "") -> dict:
    """与 engine.intent_api.parse_intent 同形的 action 意图（不调解析器）。"""
    return {"intent": "action",
            "action": {"verb": verb, "target": target},
            "query": {"kind": "unknown", "ref": ""},
            "source_span": [0, 0], "confidence": 0.9}


# ------------------------------------------------------------
# 造状态（只走 StateStore / inventory 既有写口；不装配引擎）
# ------------------------------------------------------------
def add_clock(state: StateStore, place: str) -> None:
    state.register_type("clock")
    state.set_data("clock", "now", {"day": 1, "slot": "夜晚", "place": place})


def add_place(state: StateStore, name: str) -> str:
    return state.create_entity("place", {"core": {"name": name}})


def add_item(state: StateStore, name: str, *, scene: str = "") -> str:
    data = {"core": {"name": name},
            "placement": {"scene_id": scene} if scene else {}}
    return state.create_entity("item", data)


def add_pc(state: StateStore, possessions: list[str] | None = None) -> str:
    return state.create_entity(
        "pc", {"core": {"name": "林久", "possessions": list(possessions or [])}})


def scene_state(*, place_name: str = "旧宅门厅", item_name: str = "手电筒",
                item_scene: str | None = None):
    """造「当前场景 + 一件 item + PC」的最小状态，返回 (state, ids)。"""
    state = StateStore()
    add_clock(state, place_name)
    pid = add_place(state, place_name)
    item_id = add_item(state, item_name,
                       scene=pid if item_scene is None else item_scene)
    pc_id = add_pc(state)
    return state, {"place": pid, "item": item_id, "pc": pc_id}


def grant(state: StateStore, pc_id: str, item_id: str) -> bool:
    """把 item 加进 PC 物品栏（经 inventory 唯一写口；模拟非 take 路径入栏）。"""
    return inventory.add(state, state.get_entity(pc_id), item_id, source="test_fixture")


def begin_round(state: StateStore, round_no: int) -> None:
    """登记 strict_commit 类型 + 轮初快照（items_added 的比较基准）。"""
    strict_commit.register(state)
    strict_commit.begin(state, round_no)


# ============================================================
# 1. direct take 免 check
# ============================================================
def test_direct_take_exempts_check() -> None:
    print("-- direct take 免 check --")
    state, ids = scene_state()
    with StrictOn():
        begin_round(state, 5)
        res = take_intent.handle_take(state, intent_of("拿起", "手电筒"), round_no=5)
        recs = take_intent.direct_takes(state, 5)
        recon = strict_commit.reconcile(
            state, "你拿到了手电筒，顺手收进兜里。", round_no=5, checks=[])

    check("take 成功：ok/applied=True",
          res["ok"] is True and res["applied"] is True, str(res))
    check("direct_takes：本轮 1 条记录", len(recs) == 1, str(recs))
    rec = recs[0] if recs else {}
    check("记录形状 = {round,target,item_id,event_id}",
          set(rec) == {"round", "target", "item_id", "event_id"}, str(rec))
    check("记录 round/target/item_id 正确",
          rec.get("round") == 5 and rec.get("target") == "手电筒"
          and rec.get("item_id") == ids["item"], str(rec))
    check("记录 event_id 非空（可回溯）", bool(rec.get("event_id")), str(rec))

    check("reconcile：无 C_ITEM_RULE", C_ITEM_RULE not in recon["conflict_types"],
          str(recon["conflict_types"]))
    check("reconcile：commit=True（不挂起正文）", recon["commit"] is True, str(recon["commit"]))
    check("reconcile：need_check 不为 item", recon["need_check"] != "item",
          str(recon["need_check"]))
    check("reconcile：直接拿取物品 = covered_by direct_take",
          [(r.get("item_id"), r.get("covered_by")) for r in recon["direct_takes"]]
          == [(ids["item"], "direct_take")], str(recon["direct_takes"]))
    check("reconcile：items_uncovered 为空（全部被覆盖）",
          recon["items_uncovered"] == [], str(recon["items_uncovered"]))
    check("reconcile：物品声称不落 unreconciled 的 item 类",
          C_ITEM_TEXT not in (recon.get("unreconciled_types") or []),
          str(recon.get("unreconciled_types")))


# ============================================================
# 2. 未知物品：仍要求 check
# ============================================================
def test_unknown_item_still_checks() -> None:
    print("-- 未知物品仍 check --")
    state, ids = scene_state()
    with StrictOn():
        begin_round(state, 5)
        other = add_item(state, "陌生钥匙", scene=ids["place"])
        grant(state, ids["pc"], other)
        recon = strict_commit.reconcile(
            state, "你拿到了陌生钥匙。", round_no=5, checks=[])

    check("未知物品：仍出 C_ITEM_RULE", C_ITEM_RULE in recon["conflict_types"],
          str(recon["conflict_types"]))
    check("未知物品：commit=False（正文挂起）", recon["commit"] is False, str(recon["commit"]))
    check("未知物品：need_check=item（弹侦查）", recon["need_check"] == "item",
          str(recon["need_check"]))
    check("未知物品：items_uncovered 只含该物品",
          recon["items_uncovered"] == [other], str(recon["items_uncovered"]))
    check("未知物品：无 direct_take 记录", recon["direct_takes"] == [],
          str(recon["direct_takes"]))


# ============================================================
# 3. 失败 / 不处理：不写记录，也不产生免检
# ============================================================
def test_failure_writes_nothing() -> None:
    print("-- 失败不写 --")
    state, ids = scene_state(item_scene="place_other")   # 物品不在当前场景
    with StrictOn():
        begin_round(state, 5)
        res = take_intent.handle_take(state, intent_of("拿起", "手电筒"), round_no=5)
        recs = take_intent.direct_takes(state, 5)
        raw = state.get_data("direct_takes", "records", None)
        # 失败后同轮若有新增物品，仍必须 check（失败不产生免检）
        other = add_item(state, "陌生钥匙", scene=ids["place"])
        grant(state, ids["pc"], other)
        recon = strict_commit.reconcile(state, "你拿到了陌生钥匙。", round_no=5, checks=[])

    check("失败：ok=False / applied=False / item_not_in_scene",
          res["ok"] is False and res["applied"] is False
          and res["reason"] == "item_not_in_scene", str(res))
    check("失败：direct_takes 本轮空表", recs == [], str(recs))
    check("失败：typed_data 无 records（类型未白注册）", raw in (None, []), repr(raw))
    check("失败：同轮新增物品仍出 C_ITEM_RULE",
          C_ITEM_RULE in recon["conflict_types"], str(recon["conflict_types"]))
    check("失败：reconcile 无 direct_take 记录", recon["direct_takes"] == [],
          str(recon["direct_takes"]))

    # 已持有 no-op：不重复记、不误免
    state2, ids2 = scene_state()
    with StrictOn():
        begin_round(state2, 5)
        first = take_intent.handle_take(state2, intent_of("拿起", "手电筒"), round_no=5)
        n1 = len(take_intent.direct_takes(state2, 5))
        again = take_intent.handle_take(state2, intent_of("拿起", "手电筒"), round_no=5)
        n2 = len(take_intent.direct_takes(state2, 5))
    check("no-op：第一次 applied=True / 第二次 already_owned",
          first["applied"] is True and again["applied"] is False
          and again["reason"] == "already_owned", str(again))
    check("no-op：direct_takes 不重复写（1→1）", n1 == 1 and n2 == 1, f"{n1}->{n2}")


# ============================================================
# 4. 同轮 / 跨轮不误免
# ============================================================
def test_no_false_exemption() -> None:
    print("-- 同轮/跨轮不误免 --")
    state, ids = scene_state()
    with StrictOn():
        begin_round(state, 5)
        take_intent.handle_take(state, intent_of("拿起", "手电筒"), round_no=5)
        other = add_item(state, "陌生钥匙", scene=ids["place"])
        grant(state, ids["pc"], other)
        similar = add_item(state, "手电筒电池", scene=ids["place"])  # 近似名，不精确相等
        grant(state, ids["pc"], similar)
        recon5 = strict_commit.reconcile(
            state, "你拿到了陌生钥匙和手电筒电池。", round_no=5, checks=[])

        check("同轮：direct take 只免自己的物品",
              [r.get("item_id") for r in recon5["direct_takes"]] == [ids["item"]],
              str(recon5["direct_takes"]))
        check("同轮：未命中物品仍要求 check（C_ITEM_RULE）",
              C_ITEM_RULE in recon5["conflict_types"], str(recon5["conflict_types"]))
        check("同轮：items_uncovered = 两件非 take 物品（近似名不误免）",
              set(recon5["items_uncovered"]) == {other, similar},
              str(recon5["items_uncovered"]))
        check("同轮：items_added 含三件（覆盖项保留在证据里）",
              set(recon5["items_added"]) == {ids["item"], other, similar},
              str(recon5["items_added"]))

        # 跨轮：上一轮的 direct take 记录不参与下一轮（round 精确隔离）
        begin_round(state, 6)                  # 新基线含上一轮全部物品
        nxt = add_item(state, "另一把钥匙", scene=ids["place"])
        grant(state, ids["pc"], nxt)
        dup_same_name = add_item(state, "手电筒", scene=ids["place"])  # 同名新实体
        grant(state, ids["pc"], dup_same_name)
        recon6 = strict_commit.reconcile(
            state, "你拿到了另一把钥匙和手电筒。", round_no=6, checks=[])

    check("跨轮：本轮读不到上一轮 direct_take（空表）",
          recon6["direct_takes"] == [], str(recon6["direct_takes"]))
    check("跨轮：上一轮 take 物品名不误免本轮新增同名实体",
          set(recon6["items_uncovered"]) == {nxt, dup_same_name},
          str(recon6["items_uncovered"]))
    check("跨轮：仍出 C_ITEM_RULE / need_check=item",
          C_ITEM_RULE in recon6["conflict_types"] and recon6["need_check"] == "item",
          f"{recon6['conflict_types']} kind={recon6['need_check']}")


def main() -> int:
    print("直接拿取免检定：")
    test_direct_take_exempts_check()
    test_unknown_item_still_checks()
    test_failure_writes_nothing()
    test_no_false_exemption()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
