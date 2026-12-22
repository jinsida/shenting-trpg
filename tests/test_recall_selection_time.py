# -*- coding: utf-8 -*-
"""回忆检索时间排序测试。

覆盖：
  1. 上限常量 MAX_ENTRIES_PER_ENTITY=4 / MAX_LINES=12 / MAX_TOTAL_LINES=14 /
     MAX_LINE_CHARS=520；
  2. 早期问句线索词齐全（之前/当时/原话/第一次/最早/最初/起初/原先/原来/当初）；
  3. 同实体命中、同 n-gram 时：早期问句按 day/round 升序（选早）；
  4. 普通问句保持现状：同分按 day/round 降序（选近）；
  5. mentions_past 触发条件不变（只认之前/上次）；
  6. f2 场景函数测试：目标「劝过三拨人」在早期问句下进入 recall block，
     quote 追加「（原文：…）」且含「他们都说看一眼就回来」；
  7. 显式 RECALL_QUOTE_ENABLED=0 回退只读 content（不出现 quote）；
  8. quote 已被 content 包含时不重复；quote 同样过 _clip。

运行：``python -B tests/test_recall_selection_time.py``
只依赖 config / engine.state_store / coc.entity_model / coc.recall_contract；
不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import recall_contract  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

EARLY_WORDS = ("之前", "当时", "原话", "第一次", "最早", "最初",
               "起初", "原先", "原来", "当初")
TARGET = "劝过三拨人"
DECOY = "劝过一拨人"
QUOTE_F2 = "劝过三拨了。他们都说看一眼就回来。"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _seed_pair():
    """同一实体、同 n-gram 重叠的早/后两条 active 条目。"""
    state = StateStore()
    eid = state.create_entity("npc", {"core": {"name": "沈伯"}})
    entity_model.add_entry(
        state, eid, "identity", TARGET, quote="", source="test", round=2,
        source_type="witness", story_time={"day": 2, "slot": "上午"})
    entity_model.add_entry(
        state, eid, "identity", DECOY, quote="", source="test", round=7,
        source_type="witness", story_time={"day": 7, "slot": "下午"})
    return state, eid


def _seed_f2():
    """f2 场景：目标早（day=1），后轮同主题条目多（6 条 active）。"""
    state = StateStore()
    eid = state.create_entity("npc", {"core": {"name": "沈伯"}})
    entity_model.add_entry(
        state, eid, "identity", TARGET, quote=QUOTE_F2, source="test",
        round=1, source_type="witness", story_time={"day": 1, "slot": "上午"})
    for i, day in enumerate((5, 6, 7, 8, 9), start=5):
        entity_model.add_entry(
            state, eid, "identity", f"劝过{i}拨人", quote="", source="test",
            round=day, source_type="witness",
            story_time={"day": day, "slot": "下午"})
    return state, eid


def _order(line: str, first: str, second: str) -> bool:
    return first in line and second in line and line.index(first) < line.index(second)


def main() -> int:
    # ---- 0. 开关：RECALL_QUOTE_ENABLED 缺省 1 / 显式 env=0 回退 ----
    original_env = os.environ.pop("RECALL_QUOTE_ENABLED", None)
    try:
        importlib.reload(config)
        check("RECALL_QUOTE_ENABLED 缺省为 1（未设 env）",
              bool(config.RECALL_QUOTE_ENABLED) is True,
              f"value={config.RECALL_QUOTE_ENABLED!r}")
        os.environ["RECALL_QUOTE_ENABLED"] = "0"
        importlib.reload(config)
        check("显式 env RECALL_QUOTE_ENABLED=0 → 关闭",
              bool(config.RECALL_QUOTE_ENABLED) is False,
              f"value={config.RECALL_QUOTE_ENABLED!r}")
    finally:
        if original_env is None:
            os.environ.pop("RECALL_QUOTE_ENABLED", None)
        else:
            os.environ["RECALL_QUOTE_ENABLED"] = original_env
        importlib.reload(config)

    # ---- 1. 上限常量 ----
    check("上限常量：每实体 4 / 事实行 12 / 总行 14",
          (recall_contract.MAX_ENTRIES_PER_ENTITY,
           recall_contract.MAX_LINES,
           recall_contract.MAX_TOTAL_LINES) == (4, 12, 14),
          f"values={(recall_contract.MAX_ENTRIES_PER_ENTITY, recall_contract.MAX_LINES, recall_contract.MAX_TOTAL_LINES)!r}")
    check("单行上限 MAX_LINE_CHARS == 520",
          recall_contract.MAX_LINE_CHARS == 520,
          f"value={recall_contract.MAX_LINE_CHARS!r}")

    # ---- 2. 早期问句线索词齐全 ----
    missing = [w for w in EARLY_WORDS
               if w not in recall_contract.EARLY_QUESTION_WORDS]
    check("早期问句线索词齐全（10 个）",
          not missing and len(recall_contract.EARLY_QUESTION_WORDS) == 10,
          f"missing={missing!r} got={recall_contract.EARLY_QUESTION_WORDS!r}")

    # ---- 3. 早期问句：同分按 day/round 升序选早 ----
    state, eid = _seed_pair()
    q_early = "沈伯之前劝过谁？"
    q_normal = "沈伯劝过谁？"
    # 先确认两候选与问题的 n-gram 重叠数相同（同分前提成立）
    ng_target = recall_contract.ngram_overlap(q_early, "沈伯" + TARGET)
    ng_decoy = recall_contract.ngram_overlap(q_early, "沈伯" + DECOY)
    check("同分前提：早期问句下两条 n-gram 重叠数相同",
          ng_target == ng_decoy,
          f"target={ng_target} decoy={ng_decoy}")

    early_lines = recall_contract.ranked_entry_lines(state, [eid], q_early, limit=2)
    check("早期问句：早条目排在晚条目前（day/round 升序）",
          len(early_lines) == 1 and _order(early_lines[0], TARGET, DECOY),
          f"lines={early_lines!r}")
    for word in EARLY_WORDS:
        lines = recall_contract.ranked_entry_lines(
            state, [eid], f"沈伯{word}劝过谁？", limit=2)
        check(f"早期线索词「{word}」→ 选早",
              len(lines) == 1 and _order(lines[0], TARGET, DECOY),
              f"lines={lines!r}")

    # ---- 4. 普通问句：保持现状（day/round 降序选近）----
    normal_lines = recall_contract.ranked_entry_lines(
        state, [eid], q_normal, limit=2)
    check("普通问句：晚条目排在早条目前（保持降序现状）",
          len(normal_lines) == 1 and _order(normal_lines[0], DECOY, TARGET),
          f"lines={normal_lines!r}")

    # ---- 5. 触发条件不变：mentions_past 仍只认之前/上次 ----
    check("mentions_past 不改：之前=True，当时/原来/原话=False",
          recall_contract.mentions_past("之前") is True
          and recall_contract.mentions_past("上次") is True
          and recall_contract.mentions_past("当时") is False
          and recall_contract.mentions_past("原来") is False
          and recall_contract.mentions_past("原话") is False)

    # ---- 6. f2 场景函数测试：目标进入 recall block，quote 追加 ----
    f2_state, _ = _seed_f2()
    saved = (config.RECALL_HISTORY_ENABLED, config.RECALL_CONTEXT_FIRST,
             config.RECALL_QUOTE_ENABLED)
    try:
        config.RECALL_HISTORY_ENABLED = False
        config.RECALL_CONTEXT_FIRST = False
        config.RECALL_QUOTE_ENABLED = True
        block = recall_contract.build_injection_text(f2_state, q_early, 1)
        config.RECALL_QUOTE_ENABLED = False
        fallback_block = recall_contract.build_injection_text(
            f2_state, q_early, 1)
        config.RECALL_QUOTE_ENABLED = True
        normal_block = recall_contract.build_injection_text(
            f2_state, q_normal, 1)
    finally:
        (config.RECALL_HISTORY_ENABLED,
         config.RECALL_CONTEXT_FIRST,
         config.RECALL_QUOTE_ENABLED) = saved
    check("f2：早期问句 block 含目标「沈伯 + 劝过三拨人」",
          isinstance(block, str) and "沈伯" in block and TARGET in block
          and block.startswith(recall_contract.HEADER_RECORDS),
          f"block={block!r}")
    check("f2：block 出现 quote 全句「他们都说看一眼就回来」",
          isinstance(block, str)
          and "他们都说看一眼就回来" in block
          and f"（原文：{QUOTE_F2}）" in block,
          f"block={block!r}")
    check("显式 0：回退只读 content（无 quote / 无原文标记）",
          isinstance(fallback_block, str) and TARGET in fallback_block
          and "他们都说看一眼就回来" not in fallback_block
          and "（原文：" not in fallback_block,
          f"fallback_block={fallback_block!r}")
    check("f2：普通问句仍按现状（目标被后轮同分条目挤出）",
          isinstance(normal_block, str) and TARGET not in normal_block,
          f"normal_block={normal_block!r}")

    # ---- 7. quote 已在 content 中不重复；quote 同样 clip ----
    dup_state = StateStore()
    dup_eid = dup_state.create_entity("npc", {"core": {"name": "沈伯"}})
    entity_model.add_entry(
        dup_state, dup_eid, "identity",
        "劝过三拨人。他们都说看一眼就回来。",
        quote="他们都说看一眼就回来。", source="test", round=1,
        source_type="witness", story_time={"day": 1, "slot": "上午"})
    try:
        config.RECALL_QUOTE_ENABLED = True
        dup_lines = recall_contract.ranked_entry_lines(
            dup_state, [dup_eid], q_early, limit=2)
    finally:
        config.RECALL_QUOTE_ENABLED = saved[2]
    check("quote 已被 content 包含时不重复追加「（原文：…）」",
          len(dup_lines) == 1 and "（原文：" not in dup_lines[0],
          f"lines={dup_lines!r}")
    long_quote = "长" * 600
    try:
        config.RECALL_QUOTE_ENABLED = True
        clipped = recall_contract.render_entry_quote(
            {"content": "事实", "quote": long_quote})
    finally:
        config.RECALL_QUOTE_ENABLED = saved[2]
    check("quote 同样过 _clip（超 MAX_LINE_CHARS 截断带 …）",
          clipped.startswith("（原文：") and clipped.endswith("…）")
          and len(clipped) == len("（原文：") + recall_contract.MAX_LINE_CHARS + 1,
          f"len={len(clipped)} tail={clipped[-8:]!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
