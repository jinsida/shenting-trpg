# -*- coding: utf-8 -*-
"""回忆契约·槽位检索测试。

覆盖：
  1. RECALL_SLOT_ENABLED 缺省 1；显式 env=0 关闭；
  2. question_slot_signals / entry_slot_signals 两个纯函数覆盖十个槽位
     （quantity / reported_speech / shape / color / location / width / size /
      timing / result / texture），content+quote 同口径；
  3. 每个槽位：同实体下靶条目（有槽位信号）排在非靶条目之前；
  4. 显式 RECALL_SLOT_ENABLED=0：排序回退旧版（同分最近优先）；
  5. 实体命中优先级高于槽位匹配；
  6. 上限 / 渲染 / 触发不变（limit 截断、行格式、build_injection_text 表头）。

边界：槽位只做字面信号，不调 LLM、不做语义理解或硬命中；本测试只用合成条目
与 benchmark v0.2 的真实问句/答案例子做函数级核对，不装配引擎、不联网。

运行：``python -B tests/test_recall_slot.py``
只依赖 config / engine.state_store / coc.entity_model / coc.recall_contract。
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

SLOTS = ("quantity", "reported_speech", "shape", "color", "location",
         "width", "size", "timing", "result", "texture")

# 每个槽位：问题（只触发该槽位的字面词）、靶条目 content、非靶条目 content。
# 两条 content 共用同一前缀「旧事记录」，保证 n-gram 重叠同分；非靶只比靶新。
SLOT_CASES = {
    "quantity": ("沈伯，几拨？", "旧事记录，三拨人", "旧事记录，有人来过"),
    "reported_speech": ("沈伯，怎么说？", "旧事记录，他说会回来",
                        "旧事记录，他会回来"),
    "shape": ("沈伯，形状？", "旧事记录，四四方方", "旧事记录，旧得很"),
    "color": ("沈伯，颜色？", "旧事记录，青黑色", "旧事记录，旧得很"),
    "location": ("沈伯，在哪里？", "旧事记录，放在抽屉里", "旧事记录，旧得很"),
    "width": ("沈伯，多宽？", "旧事记录，宽了一线", "旧事记录，旧得很"),
    "size": ("沈伯，多大？", "旧事记录，很大", "旧事记录，旧得很"),
    "timing": ("沈伯，什么时候？", "旧事记录，三天后", "旧事记录，旧得很"),
    "result": ("沈伯，结果？", "旧事记录，纹丝不动", "旧事记录，旧得很"),
    "texture": ("沈伯，质感？", "旧事记录，表面光滑", "旧事记录，旧得很"),
}

# benchmark v0.2（query-level）真实问句/答案例子：每个槽位至少一条。
BENCHMARK_CASES = {
    "quantity": ("沈伯说他在你之前劝过几拨人？", "沈伯说他已经劝过三拨人。"),
    "reported_speech": ("那些人在当时是怎么说的？", "他们都说看一眼就回来。"),
    "shape": ("那块石板被切成什么形状？", "石板四四方方。"),
    "color": ("那块石板是什么颜色？", "石板是青黑色的。"),
    "location": ("你把地图收在了哪里？", "玩家把地图折好塞进外套内袋。"),
    "width": ("那石缝有多宽？", "宽度只够一个人侧身挤进去。"),
    "size": ("那东西有多粗？", "那东西只比手指粗不了多少。"),
    "timing": ("你走了大约多少步后听见那声音？", "玩家走了大约一百步。"),
    "result": ("你用力拧后结果如何？", "石面纹丝不动，没有虚位。"),
    "texture": ("那声音的质感怎么样？", "声音很深、很沉。"),
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _seed_slot(slot: str):
    """单槽位场景：同一实体两条 active 条目，靶旧（day=1）、非靶新（day=10）。"""
    _q, target, decoy = SLOT_CASES[slot]
    state = StateStore()
    eid = state.create_entity("npc", {"core": {"name": "沈伯"}})
    entity_model.add_entry(
        state, eid, "identity", target, quote="", source="test",
        round=1, source_type="witness",
        story_time={"day": 1, "slot": "上午"})
    entity_model.add_entry(
        state, eid, "identity", decoy, quote="", source="test",
        round=10, source_type="witness",
        story_time={"day": 10, "slot": "下午"})
    return state, eid, target, decoy


def _order(line: str, first: str, second: str) -> bool:
    return first in line and second in line and line.index(first) < line.index(second)


def _with_slot(enabled: bool, fn):
    saved = config.RECALL_SLOT_ENABLED
    try:
        config.RECALL_SLOT_ENABLED = enabled
        return fn()
    finally:
        config.RECALL_SLOT_ENABLED = saved


def main() -> int:
    # ---- 0. 开关：缺省 1 / 显式 env=0 回退 ----
    original_env = os.environ.pop("RECALL_SLOT_ENABLED", None)
    try:
        importlib.reload(config)
        check("RECALL_SLOT_ENABLED 缺省为 1（未设 env）",
              bool(config.RECALL_SLOT_ENABLED) is True,
              f"value={config.RECALL_SLOT_ENABLED!r}")
        os.environ["RECALL_SLOT_ENABLED"] = "0"
        importlib.reload(config)
        check("显式 env RECALL_SLOT_ENABLED=0 → 关闭",
              bool(config.RECALL_SLOT_ENABLED) is False,
              f"value={config.RECALL_SLOT_ENABLED!r}")
    finally:
        if original_env is None:
            os.environ.pop("RECALL_SLOT_ENABLED", None)
        else:
            os.environ["RECALL_SLOT_ENABLED"] = original_env
        importlib.reload(config)

    check("槽位名集合齐全（十个）",
          tuple(recall_contract.SLOT_NAMES) == SLOTS,
          f"got={recall_contract.SLOT_NAMES!r}")

    # ---- 1. 纯函数：空输入 / 字面信号 ----
    check("空问题/空条目 → 空集合",
          recall_contract.question_slot_signals("") == set()
          and recall_contract.entry_slot_signals("") == set()
          and recall_contract.entry_slot_signals(None, None) == set())
    for slot in SLOTS:
        q, target, decoy = SLOT_CASES[slot]
        qs = recall_contract.question_slot_signals(q)
        ts = recall_contract.entry_slot_signals(target)
        ds = recall_contract.entry_slot_signals(decoy)
        check(f"问题信号：{slot}",
              slot in qs, f"signals={sorted(qs)!r} q={q!r}")
        check(f"条目信号：{slot}",
              slot in ts and slot not in ds,
              f"target={sorted(ts)!r} decoy={sorted(ds)!r}")
        # dict 形态（content+quote）与字符串形态同口径
        check(f"条目 dict 形态：{slot}",
              recall_contract.entry_slot_signals(
                  {"content": target, "quote": ""}) == ts,
              f"target={target!r}")

    # quote 也算条目信号（content 无信号、quote 有信号）
    quote_sig = recall_contract.entry_slot_signals(
        {"content": "旧事记录，一般", "quote": "他说会回来"})
    check("entry_slot_signals 合并 content+quote（quote 命中 speech）",
          "reported_speech" in quote_sig, f"signals={sorted(quote_sig)!r}")

    # benchmark v0.2 真实问句/答案例子（函数级核对）
    for slot, (q, entry) in BENCHMARK_CASES.items():
        qs = recall_contract.question_slot_signals(q)
        es = recall_contract.entry_slot_signals(entry)
        check(f"benchmark 例子：{slot}",
              slot in qs and slot in es,
              f"q={sorted(qs)!r} entry={sorted(es)!r}")

    # ---- 2. 十个槽位：开态靶条目排在非靶条目前 ----
    for slot in SLOTS:
        q, _target, _decoy = SLOT_CASES[slot]
        state, eid, target, decoy = _seed_slot(slot)
        lines = _with_slot(True, lambda q=q, s=state, e=eid:
                           recall_contract.ranked_entry_lines(
                               s, [e], q, limit=2))
        check(f"开态排序：{slot} 靶条目优先",
              len(lines) == 1 and _order(lines[0], target, decoy),
              f"lines={lines!r} q={q!r}")

    # ---- 3. 显式 0：同分按 day/round 降序（旧版最近优先）----
    for slot in ("quantity", "texture"):
        q, _target, _decoy = SLOT_CASES[slot]
        state, eid, target, decoy = _seed_slot(slot)
        lines = _with_slot(False, lambda q=q, s=state, e=eid:
                           recall_contract.ranked_entry_lines(
                               s, [e], q, limit=2))
        check(f"显式 0 回退旧排序：{slot} 非靶（较新）在前",
              len(lines) == 1 and _order(lines[0], decoy, target),
              f"lines={lines!r} q={q!r}")

    # ---- 4. 实体命中优先级高于槽位 ----
    pri_state = StateStore()
    eid_hit = pri_state.create_entity("npc", {"core": {"name": "老周"}})
    eid_other = pri_state.create_entity("npc", {"core": {"name": "老陈"}})
    entity_model.add_entry(
        pri_state, eid_hit, "identity", "旧事记录，普通一条",
        source="test", round=1, source_type="witness",
        story_time={"day": 1, "slot": "上午"})
    entity_model.add_entry(
        pri_state, eid_other, "identity", "箱子宽得很",
        source="test", round=10, source_type="witness",
        story_time={"day": 10, "slot": "下午"})
    pri_lines = _with_slot(True, lambda: recall_contract.ranked_entry_lines(
        pri_state, [eid_hit], "老周的箱子有多宽？", limit=2))
    check("实体命中优先级高于槽位（命中实体行在前）",
          len(pri_lines) == 2
          and pri_lines[0].startswith("- 老周：")
          and pri_lines[1].startswith("- 老陈："),
          f"lines={pri_lines!r}")

    # ---- 5. 上限 / 渲染 / 触发不变 ----
    both_state = StateStore()
    eid_a = both_state.create_entity("npc", {"core": {"name": "甲伯"}})
    eid_b = both_state.create_entity("npc", {"core": {"name": "乙伯"}})
    entity_model.add_entry(
        both_state, eid_a, "identity", "石板是青黑色的", quote="原文一句",
        source="test", round=1, source_type="witness",
        story_time={"day": 1, "slot": "上午"})
    entity_model.add_entry(
        both_state, eid_b, "identity", "石头是灰色的",
        source="test", round=2, source_type="witness",
        story_time={"day": 2, "slot": "上午"})
    saved_quote = config.RECALL_QUOTE_ENABLED
    try:
        config.RECALL_QUOTE_ENABLED = True
        one = _with_slot(True, lambda: recall_contract.ranked_entry_lines(
            both_state, [eid_a, eid_b], "甲伯和乙伯是什么颜色？", limit=1))
        two = _with_slot(True, lambda: recall_contract.ranked_entry_lines(
            both_state, [eid_a, eid_b], "甲伯和乙伯是什么颜色？", limit=2))
        off_block = _with_slot(False, lambda: recall_contract.build_injection_text(
            both_state, "甲伯和乙伯是什么颜色？", 1))
        on_block = _with_slot(True, lambda: recall_contract.build_injection_text(
            both_state, "甲伯和乙伯是什么颜色？", 1))
    finally:
        config.RECALL_QUOTE_ENABLED = saved_quote
    check("limit 上限不变（limit=1 只出一行）", len(one) == 1, f"lines={one!r}")
    check("limit=2 出两行且行格式为「- 名称：内容」",
          len(two) == 2 and all(line.startswith("- ") and "：" in line
                                for line in two),
          f"lines={two!r}")
    check("quote 渲染不变（行内仍带「（原文：…）」）",
          len(two) >= 1 and any("（原文：原文一句）" in line for line in two),
          f"lines={two!r}")
    check("触发/表头不变（开/关 block 均以 HEADER_RECORDS 开头且行数相同）",
          isinstance(off_block, str) and isinstance(on_block, str)
          and off_block.startswith(recall_contract.HEADER_RECORDS)
          and on_block.startswith(recall_contract.HEADER_RECORDS)
          and len(off_block.splitlines()) == len(on_block.splitlines()),
          f"off={off_block!r} on={on_block!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
