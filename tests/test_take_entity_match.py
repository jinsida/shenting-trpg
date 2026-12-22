# -*- coding: utf-8 -*-
"""take 目标实体匹配测试（2026-12-13）
=====================================

固定 ``coc.take_intent.handle_take(..., text=完整输入)`` 的目标解析口径：

  1. ``intent.target`` 精确命中 item 名/别名 → 用它（旧行为不退化）；
  2. 否则在 ``text`` 中找**当前场景** item 名/别名的最长命中 → 唯一则用；
  3. 多个实体同为最长 → ``ambiguous_target``（不猜、零写入）；
  4. 无命中 / 不在当前场景 → ``item_not_in_scene``（零写入）；
  5. 精确 target 优先于 text 命中（target=黄铜、text=黄铜打火机 → 拿黄铜）；
  6. 别名命中时 ``acquire_item`` 落实体 canonical name（事件链只收登记名）；
  7. text 缺省（None）时与旧版逐字同行为；只认当前场景，不向别处找。

运行：``python -X utf8 -B tests/test_take_entity_match.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
只依赖 ``engine.state_store`` + ``coc.take_intent``；不装配引擎、不联网、
不写存档/日志。

宪法依据
--------
· 分工原则：程序只做「text 里出现的是哪个已登记称呼→哪个实体」的字面事实；
  「拿的是什么」仍归 AI（target 由 L1 解析，程序只补全被截短的实体名）。
· AI 判断权保留：多个实体同为最长 → 拒绝（ambiguous_target），不替 AI 选。
· 剃刀原理：纯测试；不新增生产模块/配置、不跑 30、不碰 8000。
· 有序度：歧义/无命中/异场景一律零写入，测试锁定「不半写」。
· 完成 = 物理闭环：以 possessions / direct_takes / apply 幂等标记为证伪面。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402
from coc.take_intent import direct_takes, handle_take  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def intent_of(verb: str, target: str = "") -> dict:
    """造一条与 engine.intent_api.parse_intent 同形的意图（不调解析器）。"""
    return {
        "intent": "action",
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
    state.set_data("clock", "now", {"day": 1, "slot": "夜晚", "place": place})


def add_item(state: StateStore, name: str, *, scene: str = "",
             aliases=()) -> str:
    core = {"name": name}
    if aliases:
        core["aliases"] = list(aliases)
    data = {"core": core,
            "placement": {"scene_id": scene} if scene else {}}
    return state.create_entity("item", data)


def add_pc(state: StateStore, possessions=()) -> str:
    return state.create_entity(
        "pc", {"core": {"name": "林久", "possessions": list(possessions)}})


def make_state(items, place_name: str = "旧宅门厅"):
    """造「当前场景 + 若干 item + PC」；``items=[{name, aliases?, scene?}]``。

    ``scene`` 缺省 = 当前 place 实体 id；显式给串（如 ``"别处"``）= 不在当前场景。
    """
    state = StateStore()
    add_clock(state, place_name)
    pid = state.create_entity("place", {"core": {"name": place_name}})
    pc_id = add_pc(state, [])
    ids: dict[str, str] = {}
    for spec in items:
        name = spec["name"]
        ids[name] = add_item(
            state, name,
            scene=spec.get("scene", pid),
            aliases=spec.get("aliases") or (),
        )
    return state, {"place": pid, "pc": pc_id, "items": ids}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {}).get("possessions") or [])


# ============================================================
# 1. 黄铜 + text=黄铜打火机 → 命中黄铜打火机
# ============================================================
def test_target_truncated_text_hit() -> None:
    state, ids = make_state([{"name": "黄铜打火机"}])
    res = handle_take(state, intent_of("拿起", "黄铜"), round_no=3,
                      text="我拿起黄铜打火机")

    check("黄铜打火机：ok=True / handled=True / applied=True",
          res["ok"] is True and res["handled"] is True
          and res["applied"] is True, str(res))
    check("黄铜打火机：reason 为空串", res["reason"] == "", str(res))
    check("黄铜打火机：入栏的是黄铜打火机（entity_id）",
          possessions_of(state, ids["pc"]) == [ids["items"]["黄铜打火机"]],
          str(possessions_of(state, ids["pc"])))
    recs = direct_takes(state, 3)
    check("黄铜打火机：direct_take 记录 target=canonical",
          len(recs) == 1 and recs[0].get("target") == "黄铜打火机"
          and recs[0].get("item_id") == ids["items"]["黄铜打火机"], str(recs))
    marker = state.get_data("event_apply", res["event_id"], None) or {}
    check("黄铜打火机：apply 幂等标记落账（round=3）",
          marker.get("type") == "acquire_item" and marker.get("round") == 3,
          str(marker))


# ============================================================
# 2. 最长命中：短名（打火机）不遮蔽长名（黄铜打火机）
# ============================================================
def test_longest_match_wins() -> None:
    state, ids = make_state([{"name": "打火机"}, {"name": "黄铜打火机"}])
    res = handle_take(state, intent_of("拿起", "黄铜"), round_no=4,
                      text="我拿起黄铜打火机")

    check("最长命中：ok/applied=True", res["ok"] is True
          and res["applied"] is True, str(res))
    check("最长命中：拿的是黄铜打火机（不是打火机）",
          possessions_of(state, ids["pc"]) == [ids["items"]["黄铜打火机"]],
          str(possessions_of(state, ids["pc"])))
    check("最长命中：打火机未被拿", ids["items"]["打火机"]
          not in possessions_of(state, ids["pc"]))


# ============================================================
# 3. 两个相似实体同长 → ambiguous_target（零写入）
# ============================================================
def test_ambiguous_target() -> None:
    state, ids = make_state([{"name": "黄铜打火机"}, {"name": "白银打火机"}])
    before = state.snapshot()
    res = handle_take(state, intent_of("拿起", "打火机"), round_no=5,
                      text="我拿起黄铜打火机和白银打火机")

    check("歧义：ok=False / handled=True / applied=False",
          res["ok"] is False and res["handled"] is True
          and res["applied"] is False, str(res))
    check("歧义：reason=ambiguous_target", res["reason"] == "ambiguous_target",
          str(res))
    check("歧义：零写入（快照逐项相等）", state.snapshot() == before)
    check("歧义：未入栏 / 无 direct_take 记录",
          possessions_of(state, ids["pc"]) == []
          and direct_takes(state, 5) == [],
          f"{possessions_of(state, ids['pc'])} {direct_takes(state, 5)}")


# ============================================================
# 4. text 无命中 → item_not_in_scene（零写入）
# ============================================================
def test_no_hit() -> None:
    state, ids = make_state([{"name": "手电筒"}])
    before = state.snapshot()
    res = handle_take(state, intent_of("拿起", "黄铜"), round_no=6,
                      text="我拿起黄铜打火机")

    check("无命中：ok=False / reason=item_not_in_scene",
          res["ok"] is False and res["reason"] == "item_not_in_scene", str(res))
    check("无命中：零写入", state.snapshot() == before)
    check("无命中：未入栏", possessions_of(state, ids["pc"]) == [])


# ============================================================
# 5. 精确 target 优先于 text 最长命中
# ============================================================
def test_exact_target_priority() -> None:
    state, ids = make_state([{"name": "黄铜"}, {"name": "黄铜打火机"}])
    res = handle_take(state, intent_of("拿起", "黄铜"), round_no=7,
                      text="我拿起黄铜打火机")

    check("精确优先：ok/applied=True", res["ok"] is True
          and res["applied"] is True, str(res))
    check("精确优先：拿的是黄铜（target 精确命中），不是黄铜打火机",
          possessions_of(state, ids["pc"]) == [ids["items"]["黄铜"]],
          str(possessions_of(state, ids["pc"])))
    check("精确优先：黄铜打火机未被拿",
          ids["items"]["黄铜打火机"] not in possessions_of(state, ids["pc"]))
    recs = direct_takes(state, 7)
    check("精确优先：direct_take target=黄铜",
          len(recs) == 1 and recs[0].get("target") == "黄铜", str(recs))


# ============================================================
# 6. 别名：精确 target 别名 / text 中别名 → 都落到 canonical 实体
# ============================================================
def test_alias_match() -> None:
    state, ids = make_state(
        [{"name": "黄铜打火机", "aliases": ["火机", "铜质火机"]}])
    exact = handle_take(state, intent_of("拿起", "火机"), round_no=8)
    check("别名（精确 target）：ok/applied=True", exact["ok"] is True
          and exact["applied"] is True, str(exact))
    check("别名（精确 target）：入栏 canonical 实体",
          possessions_of(state, ids["pc"]) == [ids["items"]["黄铜打火机"]],
          str(possessions_of(state, ids["pc"])))

    state2, ids2 = make_state(
        [{"name": "黄铜打火机", "aliases": ["火机", "铜质火机"]}])
    text_hit = handle_take(state2, intent_of("拿起", "铜质"), round_no=9,
                           text="我拿起铜质火机")
    check("别名（text 最长命中）：ok/applied=True", text_hit["ok"] is True
          and text_hit["applied"] is True, str(text_hit))
    check("别名（text 最长命中）：入栏 canonical 实体",
          possessions_of(state2, ids2["pc"]) == [ids2["items"]["黄铜打火机"]],
          str(possessions_of(state2, ids2["pc"])))
    recs = direct_takes(state2, 9)
    check("别名（text 最长命中）：direct_take target=canonical",
          len(recs) == 1 and recs[0].get("target") == "黄铜打火机", str(recs))


# ============================================================
# 7. 只认当前场景：异场景 text 命中不算；精确 target 异场景也不换目标
# ============================================================
def test_only_current_scene() -> None:
    state, ids = make_state([{"name": "黄铜打火机", "scene": "别处"}])
    before = state.snapshot()
    res = handle_take(state, intent_of("拿起", "黄铜"), round_no=10,
                      text="我拿起黄铜打火机")
    check("异场景（text 命中）：item_not_in_scene / 零写入",
          res["ok"] is False and res["reason"] == "item_not_in_scene"
          and state.snapshot() == before, str(res))

    # 精确 target 在别处命中、当前场景另有短名 → 拒绝，不换目标去拿短名。
    state2, ids2 = make_state([
        {"name": "黄铜打火机", "scene": "别处"},
        {"name": "黄铜"},
    ])
    before2 = state2.snapshot()
    res2 = handle_take(state2, intent_of("拿起", "黄铜打火机"), round_no=11,
                       text="我拿起黄铜打火机")
    check("异场景（精确 target）：拒绝且不换目标（黄铜未被拿）",
          res2["ok"] is False and res2["reason"] == "item_not_in_scene"
          and state2.snapshot() == before2
          and possessions_of(state2, ids2["pc"]) == [], str(res2))


# ============================================================
# 8. 旧行为不退化（text=None / 已持有 / 空 target）
# ============================================================
def test_old_behavior_intact() -> None:
    state, ids = make_state([{"name": "手电筒"}])
    res = handle_take(state, intent_of("拿起", "手电筒"), round_no=12)
    check("旧行为：target 精确名 + text=None → applied",
          res["ok"] is True and res["applied"] is True
          and possessions_of(state, ids["pc"]) == [ids["items"]["手电筒"]],
          str(res))

    again = handle_take(state, intent_of("拿起", "手电筒"), round_no=12)
    check("旧行为：已持有 → already_owned no-op",
          again["ok"] is True and again["applied"] is False
          and again["reason"] == "already_owned", str(again))

    empty = handle_take(state, intent_of("拿起", "  "), round_no=12)
    check("旧行为：空 target + text=None → item_not_in_scene",
          empty["ok"] is False and empty["reason"] == "item_not_in_scene",
          str(empty))

    wrong, _ = make_state([{"name": "船票", "scene": "车站"}])
    before = wrong.snapshot()
    rejected = handle_take(wrong, intent_of("收起", "船票"), round_no=12)
    check("旧行为：异场景 target + text=None → item_not_in_scene / 零写入",
          rejected["ok"] is False
          and rejected["reason"] == "item_not_in_scene"
          and wrong.snapshot() == before, str(rejected))


def main() -> int:
    print("take 目标实体匹配测试：")
    test_target_truncated_text_hit()
    test_longest_match_wins()
    test_ambiguous_target()
    test_no_hit()
    test_exact_target_priority()
    test_alias_match()
    test_only_current_scene()
    test_old_behavior_intact()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
