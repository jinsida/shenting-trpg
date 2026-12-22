# -*- coding: utf-8 -*-
"""场景物品来源约束回归测试。

验证 ``entity_scan.apply_mentions`` 新建 item 前的 player_input 来源检查：

- 玩家输入含新 item 名、KP 回显 → 不建实体、不计 created、report 记原因；
- 名称规范化与既有 item 名匹配同口径（name_key：strip+casefold，子串）；
- 玩家输入不含新 item 名、KP 独立引入 → 正常创建；
- 已知 item/alias、detail、非 item 路径不变（玩家提及不误杀）；
- player_input 为空 → 旧行为。

全部走真实 ``apply_mentions`` + 最小 ``StateStore``，不 mock 分支。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from engine.state_store import StateStore  # noqa: E402
from coc import entity_scan as es  # noqa: E402


def _names(state):
    out = []
    for ent in state.list_entities(only_world=False):
        core = ((ent.get("data") or {}).get("core") or {})
        name = core.get("name")
        if name:
            out.append(str(name))
    return out


def _apply(state, text, *, kind="item", player_input="", narrative_text="",
           known=None, importance="minor", **extra):
    mention = {"text": text, "kind": kind, "importance": importance}
    mention.update(extra)
    return es.apply_mentions(
        state, [mention], list(known or []), round_no=1,
        player_input=player_input, narrative_text=narrative_text)


def test_player_named_item_not_created_on_kp_echo():
    state = StateStore()
    report = _apply(
        state, "钥匙", player_input="我拎着钥匙",
        narrative_text="你手里握着一把钥匙。")
    assert "钥匙" not in _names(state), "玩家先命名的 item 不应因 KP 回显被新建"
    assert report["created"] == [], "不应有 created 列表项"
    assert report["counts"]["created"] == 0, "不应计 created"
    assert report["counts"]["ambient_skipped"] == 1
    row = report["mentions"][0]
    assert row["action"] == "ambient_skipped"
    assert row["boundary"] == "item_from_player_input"
    assert row["entity_id"] == "" and row["matched_id"] == ""


def test_name_normalization_same_as_item_name_matching():
    # 大小写 + 句末标点：name_key = strip + casefold
    state = StateStore()
    report = _apply(
        state, "Key", player_input="I picked up key.",
        narrative_text="You hold a Key.")
    assert "Key" not in _names(state)
    assert report["counts"]["created"] == 0
    assert report["mentions"][0]["action"] == "ambient_skipped"
    assert report["mentions"][0]["boundary"] == "item_from_player_input"

    # 引号/括号由 normalize_mention 剥除：称呼「钥匙」与输入中的钥匙同口径
    state2 = StateStore()
    report2 = _apply(
        state2, "「钥匙」", player_input="我拎着【钥匙】。",
        narrative_text="你手里有一把钥匙。")
    assert "钥匙" not in _names(state2)
    assert report2["counts"]["created"] == 0
    assert report2["mentions"][0]["action"] == "ambient_skipped"
    assert report2["mentions"][0]["boundary"] == "item_from_player_input"


def test_kp_independent_new_item_created():
    state = StateStore()
    report = _apply(
        state, "手电", player_input="我环顾四周",
        narrative_text="桌上放着一支手电。")
    assert "手电" in _names(state), "KP 独立引入的新 item 应正常创建"
    assert report["counts"]["created"] == 1
    assert report["counts"]["ambient_skipped"] == 0
    assert report["mentions"][0]["action"] == "created"


def test_alias_of_player_named_target_not_created():
    # 未登记的 alias_of 目标名出现在玩家输入 → 同属玩家先命名，不新建。
    state = StateStore()
    report = _apply(
        state, "铜钥匙", player_input="我拎着钥匙",
        narrative_text="你手里有一把铜钥匙。", alias_of="钥匙")
    assert "铜钥匙" not in _names(state)
    assert report["counts"]["created"] == 0
    row = report["mentions"][0]
    assert row["action"] == "ambient_skipped"
    assert row["boundary"] == "item_from_player_input"


def test_known_item_and_alias_untouched_when_player_mentions():
    state = StateStore()
    eid = state.create_entity(
        "item", {"core": {"name": "钥匙"}}, source="seed", round_no=0)
    known = [{"id": eid, "name": "钥匙", "aliases": ["旧钥匙"]}]

    # 已知 item 名被玩家提到：命中既有实体，不建新、不误删。
    report = _apply(
        state, "钥匙", known=known, player_input="我拿出钥匙",
        narrative_text="你掏出钥匙。")
    assert state.get_entity(eid) is not None
    assert _names(state).count("钥匙") == 1
    assert report["counts"]["created"] == 0
    assert report["mentions"][0]["matched_id"] == eid
    assert report["mentions"][0]["matched_by"] == "name"
    assert report["mentions"][0]["action"] != "ambient_skipped"

    # 已知 alias 被玩家提到：走 alias 命中路径，不变。
    report2 = _apply(
        state, "旧钥匙", known=known, player_input="我看看旧钥匙",
        narrative_text="你看了看旧钥匙。")
    assert state.get_entity(eid) is not None
    assert _names(state) == ["钥匙"]
    assert report2["counts"]["created"] == 0
    assert report2["mentions"][0]["matched_id"] == eid
    assert report2["mentions"][0]["matched_by"] == "alias"
    assert report2["mentions"][0]["action"] != "ambient_skipped"


def test_existing_item_does_not_block_other_new_items():
    # 玩家输入含既有物品名，但 KP 引入的是另一个新物品 → 仍应创建。
    state = StateStore()
    eid = state.create_entity(
        "item", {"core": {"name": "钥匙"}}, source="seed", round_no=0)
    report = _apply(
        state, "手电", known=[{"id": eid, "name": "钥匙", "aliases": []}],
        player_input="我拿着钥匙", narrative_text="桌上放着一支手电。")
    assert "手电" in _names(state)
    assert report["counts"]["created"] == 1
    assert report["mentions"][0]["action"] == "created"


def test_player_input_empty_keeps_old_behavior():
    state = StateStore()
    report = _apply(
        state, "钥匙", player_input="",
        narrative_text="你手里有一把钥匙。")
    assert "钥匙" in _names(state)
    assert report["counts"]["created"] == 1
    assert report["counts"]["ambient_skipped"] == 0
    assert report["mentions"][0]["action"] == "created"


def test_non_item_entity_path_unchanged():
    state = StateStore()
    report = _apply(
        state, "老周", kind="person", player_input="老周在哪",
        narrative_text="老周站在门口。")
    assert "老周" in _names(state), "非 item 实体路径不受来源约束影响"
    assert report["counts"]["created"] == 1
    assert report["mentions"][0]["action"] == "created"


def test_item_detail_path_unchanged():
    state = StateStore()
    pid = state.create_entity(
        "item", {"core": {"name": "背包"}}, source="seed", round_no=0)
    report = _apply(
        state, "内袋", importance="ambient", parent_text="背包", slot="内袋",
        known=[{"id": pid, "name": "背包", "aliases": []}],
        player_input="我翻开内袋", narrative_text="背包的内袋里有一张纸。")
    assert "内袋" not in _names(state)
    assert report["counts"]["created"] == 0
    assert report["counts"]["detail_added"] == 1
    assert report["mentions"][0]["action"] == "detail_added"


def main():
    tests = [
        test_player_named_item_not_created_on_kp_echo,
        test_name_normalization_same_as_item_name_matching,
        test_kp_independent_new_item_created,
        test_alias_of_player_named_target_not_created,
        test_known_item_and_alias_untouched_when_player_mentions,
        test_existing_item_does_not_block_other_new_items,
        test_player_input_empty_keeps_old_behavior,
        test_non_item_entity_path_unchanged,
        test_item_detail_path_unchanged,
    ]
    failed = []
    for fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - 测试汇总
            failed.append((fn.__name__, f"{type(exc).__name__}: {exc}"))
            print(f"FAIL {fn.__name__}: {type(exc).__name__}: {exc}")
        else:
            print(f"PASS {fn.__name__}")
    if failed:
        print(f"FAILED {len(failed)}/{len(tests)}")
        return 1
    print(f"PASSED {len(tests)}/{len(tests)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
