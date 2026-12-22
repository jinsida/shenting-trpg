# -*- coding: utf-8 -*-
"""在场来源统一测试。


覆盖
----
1. 世界/PC 分层更新：P1 neighborhood【在场】只由世界 placement/
   场景决定——npc_location.status=unknown/nearby 不再排除在场；
   NPC 世界坐标在别处时不进【在场】；
2. place / item 的既有呈现不受影响；
3. 叙事提及命中 unknown NPC：不调用 placement 改回 present，坐标与状态保持；
4. 叙事提及命中 nearby NPC：同样不被覆盖；
5. 新 NPC 缺省落位逻辑不变（照旧落到当前场景）。

运行：``python -X utf8 -B tests/test_presence_source_of_truth.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只读客观位置账本，不替 AI 决定叙事里的在场；
· AI 判断权保留：提及只做事后记账，不接管既有位置状态；
· 有序度：无记录/坏档沿用原行为，不因读失败阻断登记；
· 剃刀：只加只读判断，不新增写面、不改提示词；
· 开关法：neighborhood / entity_scan 关态零行为（本测试直测函数本身）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from engine.neighborhood import build_neighborhood  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

HEAD_PRESENT = "【在场】"
HEAD_SCENE = "【场景】"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def _section(text: str, head: str) -> str:
    for line in text.splitlines():
        if line.startswith(head):
            return line[len(head):].strip()
    return ""


def _fixture():
    """当前场景「海鸥旅社」+ PC + 三个 NPC + 一张木桌。"""
    state = StateStore()
    state.register_type("npc_location", version=1, description="NPC 位置")
    state.register_type("scene_graph", version=1, description="场景图")
    place = state.create_entity(
        "place", {"core": {"name": "海鸥旅社"}}, source="test")
    pc = state.create_entity(
        "pc", {"core": {"name": "林远"}}, source="test")
    zhou = state.create_entity(
        "npc", {"core": {"name": "老周"}}, source="test")
    chen = state.create_entity(
        "npc", {"core": {"name": "老陈"}}, source="test")
    li = state.create_entity(
        "npc", {"core": {"name": "小李"}}, source="test")
    table = state.create_entity(
        "item", {"core": {"name": "木桌"}}, source="test")
    for eid in (zhou, chen, li, table):
        entity_model.set_placement(
            state, eid, importance="minor", scene_id=place,
            parent_id="", slot="")
    state.set_data("scene_graph", "graph", {
        "placement": place,
        "places": {place: {"name": "海鸥旅社"}},
    }, source="test")
    state.set_data("npc_location", "locations", {
        zhou: {"npc_id": zhou, "status": "unknown",
               "last_known_place": "门口", "last_updated_round": 2},
        chen: {"npc_id": chen, "status": "nearby",
               "last_known_place": "码头", "last_updated_round": 2},
        li: {"npc_id": li, "status": "present",
             "last_known_place": "海鸥旅社", "last_updated_round": 2},
    }, source="test")
    return state, {"place": place, "pc": pc, "zhou": zhou,
                   "chen": chen, "li": li, "table": table}


def test_neighborhood_presence() -> None:
    print("-- neighborhood：世界 placement/场景决定【在场】 --")
    state, ids = _fixture()
    # 世界坐标在别处：即使 pc_status=present 也不进当前场景【在场】
    other = state.create_entity(
        "place", {"core": {"name": "码头"}}, source="test")
    passerby = state.create_entity(
        "npc", {"core": {"name": "路人"}}, source="test")
    entity_model.set_placement(
        state, passerby, importance="minor", scene_id=other,
        parent_id="", slot="")
    text = build_neighborhood(state)
    present = _section(text, HEAD_PRESENT)
    check("unknown NPC 仍在 P1 present（世界坐标在本场景；不用 status 排除）",
          "老周" in present, f"present={present!r}")
    check("nearby NPC 仍在 P1 present（世界坐标在本场景；不用 status 排除）",
          "老陈" in present, f"present={present!r}")
    check("present NPC 仍在 P1 present",
          "小李" in present, f"present={present!r}")
    check("item 仍进 P1 present（保持 item 逻辑）",
          "木桌" in present, f"present={present!r}")
    check("世界坐标在别处的 NPC 不进 present（P1 由 placement 决定）",
          "路人" not in present, f"present={present!r}")
    check("场景行保持（保持 place 逻辑）",
          _section(text, HEAD_SCENE) == "海鸥旅社", text)


def test_mention_does_not_override() -> None:
    print("-- entity_scan：提及不覆盖 unknown/nearby --")
    state, ids = _fixture()
    # 另设一个场景作为 active，让旧行为会把提及实体的坐标改到 active。
    other = state.create_entity(
        "place", {"core": {"name": "码头"}}, source="test")
    entity_scan.set_scene_active(state, other, 1)
    known = [
        {"id": ids["zhou"], "name": "老周", "aliases": []},
        {"id": ids["chen"], "name": "老陈", "aliases": []},
    ]
    rep = entity_scan.apply_mentions(
        state,
        [{"text": "老周", "kind": "person"},
         {"text": "老陈", "kind": "person"}],
        known, round_no=3)

    zhou_p = entity_model.get_placement(state, ids["zhou"])
    chen_p = entity_model.get_placement(state, ids["chen"])
    check("unknown 提及：placement.scene_id 未被改到 active",
          zhou_p.get("scene_id") == ids["place"],
          f"scene_id={zhou_p.get('scene_id')!r}")
    check("unknown 提及：npc_location.status 保持 unknown",
          ((state.get_data("npc_location", "locations", {}) or {})
           .get(ids["zhou"], {}) or {}).get("status") == "unknown", "")
    check("nearby 提及：placement.scene_id 未被改到 active",
          chen_p.get("scene_id") == ids["place"],
          f"scene_id={chen_p.get('scene_id')!r}")
    check("nearby 提及：npc_location.status 保持 nearby",
          ((state.get_data("npc_location", "locations", {}) or {})
           .get(ids["chen"], {}) or {}).get("status") == "nearby", "")
    check("两条提及仍被记账（action=none）",
          all(m.get("action") == "none" for m in rep.get("mentions") or []),
          str([m.get("action") for m in rep.get("mentions") or []]))


def test_new_npc_default_unchanged() -> None:
    print("-- entity_scan：新 NPC 缺省逻辑不变 --")
    state, ids = _fixture()
    entity_scan.set_scene_active(state, ids["place"], 1)
    rep = entity_scan.apply_mentions(
        state, [{"text": "新来的船工", "kind": "person"}], [], round_no=3)
    created = rep.get("created") or []
    new_id = str((created[0] or {}).get("entity_id") or "") if created else ""
    placement = entity_model.get_placement(state, new_id) if new_id else {}
    check("新 NPC 正常创建（action=created）",
          bool(new_id) and (rep.get("counts") or {}).get("created") == 1,
          str(created))
    check("新 NPC 缺省落位到当前场景（未被新规则误拦）",
          placement.get("scene_id") == ids["place"],
          str(placement))


def main() -> int:
    print("在场来源统一：")
    test_neighborhood_presence()
    test_mention_does_not_override()
    test_new_npc_default_unchanged()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
