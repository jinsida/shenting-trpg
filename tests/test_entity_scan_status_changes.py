# -*- coding: utf-8 -*-
"""entity_scan 回检状态接入测试。

  1. SCAN_SYSTEM 含 status_changes 字段说明与 JSON 示例；
  2. parse 解析 status_changes（缺省空）；
  3. 右鞋已脱 equipment / 中毒 condition → 写 coc.status；
  4. quote 非叙事原文不写；非法 kind 不写；
  5. 不建实体、不写物品栏、不改 placement；
  6. 报告记录 status_changes 应用/拒绝。

运行：``python -X utf8 -B tests/test_entity_scan_status_changes.py``

边界（不做）：不改 conditions/conditions 规则；不做 tick/装备效果；
不改 fact/adjudication；不跑 50；不打包；不碰 8000。
"""
from __future__ import annotations

import asyncio
import copy
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import status  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


class _FakeLLM:
    """只回固定 JSON 的判定桩（同步流式接口与生产 llm 同形）。"""

    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False)

    async def stream_chat(self, messages, tools, **kwargs):
        yield {"type": "delta", "text": self._raw}


def _seeded_state() -> tuple[StateStore, str, str]:
    """带 PC + 右鞋物品实体的状态库。"""
    store = StateStore()
    store.set_round(3)
    pc_id = store.create_entity(
        "pc",
        {"core": {"name": "林远", "hp": 10, "hp_max": 12, "mp": 6, "san": 55}},
        source="test", round_no=0)
    item_id = store.create_entity(
        "item", {"core": {"name": "右鞋"}}, source="test", round_no=0)
    return store, pc_id, item_id


def _status_change(code, kind, quote, *, value=True, item_id=""):
    return {"code": code, "kind": kind, "value": value,
            "item_id": item_id, "quote": quote}


def _scan(payload: dict, narrative: str, state: StateStore):
    scanner = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload))
    return asyncio.run(scanner.scan_and_apply(
        state, narrative, round_no=1, known=[], player_input=""))


def main() -> int:
    print("entity_scan 回检状态接入：")

    # ---- 0. 提示词 / 解析层 ----
    sys_prompt = entity_scan.SCAN_SYSTEM
    check("SCAN_SYSTEM 含 status_changes 字段说明与 JSON 示例",
          "status_changes" in sys_prompt
          and "code" in sys_prompt
          and "kind" in sys_prompt
          and "condition|equipment" in sys_prompt
          and "item_id" in sys_prompt
          and "quote" in sys_prompt
          and '"status_changes":[' in sys_prompt,
          "SCAN_SYSTEM 缺 status_changes 说明/示例")

    raw = json.dumps({"mentions": [], "status_changes": [
        _status_change("中毒", "condition", "他中了毒")]}, ensure_ascii=False)
    changes = entity_scan.parse_status_changes(raw)
    check("parse_status_changes 解析字段",
          len(changes) == 1
          and changes[0].get("code") == "中毒"
          and changes[0].get("kind") == "condition"
          and changes[0].get("value") is True
          and changes[0].get("item_id") == ""
          and changes[0].get("quote") == "他中了毒",
          f"changes={changes!r}")
    mentions, changes2, err = entity_scan.parse_scan(raw)
    check("parse_scan 解析 status_changes",
          not err and mentions == [] and len(changes2) == 1,
          f"err={err!r} mentions={mentions!r} changes={changes2!r}")

    mentions_d, changes_d, err_d = entity_scan.parse_scan(json.dumps(
        {"mentions": []}, ensure_ascii=False))
    check("status_changes 缺省 → 空列表",
          not err_d and mentions_d == [] and changes_d == [],
          f"err={err_d!r} changes={changes_d!r}")
    check("status_changes 非列表 → 空列表",
          entity_scan.parse_status_changes(json.dumps(
              {"mentions": [], "status_changes": "x"}, ensure_ascii=False))
          == [])

    # ---- 1. 右鞋已脱 equipment（全链路扫描）----
    state, pc_id, item_id = _seeded_state()
    narrative = "林远脱下右鞋，赤脚踩在地板上。"
    payload = {"mentions": [], "status_changes": [
        _status_change("右鞋已脱", "equipment", "脱下右鞋",
                       value=True, item_id=item_id)]}
    before_entities = len(state.list_entities(only_world=False))
    before_item = copy.deepcopy(state.get_entity(item_id))
    before_placement = copy.deepcopy(entity_model.get_placement(state, item_id))
    before_scene = copy.deepcopy(entity_scan.get_active_scene(state))
    rep = _scan(payload, narrative, state)
    eq = status.list_status(state, kind="equipment")
    row = (rep.get("status_changes") or [{}])[0]
    check("右鞋已脱 equipment → 写入并报告 applied",
          rep["counts"]["status_change_applied"] == 1
          and rep["counts"]["status_change_rejected"] == 0
          and row.get("action") == "applied"
          and len(rep.get("status_changes_applied") or []) == 1
          and len(eq) == 1
          and eq[0].get("name") == "右鞋已脱"
          and eq[0].get("kind") == "equipment"
          and eq[0].get("item_id") == item_id
          and eq[0].get("value") is True
          and status.has_status(state, "右鞋已脱", kind="equipment") is True,
          f"counts={rep.get('counts')} row={row!r} eq={eq!r}")
    check("equipment 写入不建实体",
          len(state.list_entities(only_world=False)) == before_entities,
          f"{before_entities} -> {len(state.list_entities(only_world=False))}")
    check("equipment 写入不改物品实体",
          state.get_entity(item_id) == before_item,
          f"before={before_item!r} after={state.get_entity(item_id)!r}")
    check("equipment 写入不改 placement",
          entity_model.get_placement(state, item_id) == before_placement
          and entity_scan.get_active_scene(state) == before_scene,
          f"placement={entity_model.get_placement(state, item_id)!r} "
          f"scene={entity_scan.get_active_scene(state)!r}")

    # ---- 2. 中毒 condition ----
    state2, _pc2, _item2 = _seeded_state()
    narrative2 = "林远中了毒，脸色发青。"
    payload2 = {"mentions": [], "status_changes": [
        _status_change("中毒", "condition", "中了毒")]}
    rep2 = _scan(payload2, narrative2, state2)
    cond = status.list_status(state2, kind="condition")
    check("中毒 condition → 写入并报告 applied",
          rep2["counts"]["status_change_applied"] == 1
          and rep2["counts"]["status_change_rejected"] == 0
          and len(cond) == 1
          and cond[0].get("name") == "中毒"
          and cond[0].get("kind") == "condition"
          and status.has_status(state2, "中毒", kind="condition") is True,
          f"counts={rep2.get('counts')} cond={cond!r}")

    # ---- 3. quote 非叙事原文 → 不写 ----
    state3, _pc3, _item3 = _seeded_state()
    narrative3 = "林远脱下右鞋。"
    payload3 = {"mentions": [], "status_changes": [
        _status_change("右鞋已脱", "equipment", "他脱掉了左鞋")]}
    rep3 = _scan(payload3, narrative3, state3)
    row3 = (rep3.get("status_changes") or [{}])[0]
    check("quote 非原文 → 不写 status",
          status.has_status(state3, "右鞋已脱") is False
          and status.list_status(state3) == []
          and rep3["counts"]["status_change_applied"] == 0
          and rep3["counts"]["status_change_rejected"] == 1
          and row3.get("action") == "rejected"
          and row3.get("reason") == "quote_not_verbatim"
          and len(rep3.get("status_changes_rejected") or []) == 1,
          f"counts={rep3.get('counts')} row={row3!r}")

    # ---- 4. 非法 kind → 不写 ----
    state4, _pc4, _item4 = _seeded_state()
    narrative4 = "林远中了毒。"
    payload4 = {"mentions": [], "status_changes": [
        _status_change("中毒", "poison", "中了毒")]}
    rep4 = _scan(payload4, narrative4, state4)
    row4 = (rep4.get("status_changes") or [{}])[0]
    check("非法 kind → 不写 status",
          status.has_status(state4, "中毒") is False
          and status.list_status(state4) == []
          and rep4["counts"]["status_change_applied"] == 0
          and rep4["counts"]["status_change_rejected"] == 1
          and row4.get("action") == "rejected"
          and row4.get("reason") == "invalid_kind",
          f"counts={rep4.get('counts')} row={row4!r}")

    # ---- 5. 缺省字段 / 直接 apply 路径 ----
    state5, _pc5, _item5 = _seeded_state()
    rep5 = _scan({"mentions": []}, "林远站在原地。", state5)
    check("无 status_changes 字段 → 零写入零计数",
          rep5["counts"]["status_change_applied"] == 0
          and rep5["counts"]["status_change_rejected"] == 0
          and status.list_status(state5) == [],
          f"counts={rep5.get('counts')}")

    state6, _pc6, _item6 = _seeded_state()
    direct = entity_scan.apply_mentions(
        state6, [], [], round_no=6, narrative_text="林远中了毒。",
        status_changes=[_status_change("中毒", "condition", "中了毒")])
    check("apply_mentions 直接收 status_changes 也校验并写入",
          direct["counts"]["status_change_applied"] == 1
          and status.has_status(state6, "中毒", kind="condition") is True,
          f"counts={direct.get('counts')} statuses={status.list_status(state6)!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
