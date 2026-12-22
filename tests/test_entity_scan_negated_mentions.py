# -*- coding: utf-8 -*-
"""entity_scan 否定/假设指代跳过测试。

  1. H40 原话「桌面上那不是一把菜刀」：negated=true → 不创建菜刀；
  2. 非否定菜刀 → 正常创建；
  3. negated 缺省 → 按 false 兼容；
  4. 否定行不写别名 / 不写位置 / 不确认既有实体；
  5. 报告 negated_skipped 行/计数；SCAN_SYSTEM 与 JSON 示例含 negated。

运行：``python -X utf8 -B tests/test_entity_scan_negated_mentions.py``
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _mention(text, *, kind="item", alias_of="", importance="minor",
             parent_text="", slot="", identity_slot="", slot_evidence="",
             user_alias="", user_quote="", negated=None):
    row = {"text": text, "kind": kind, "alias_of": alias_of,
           "importance": importance, "parent_text": parent_text,
           "slot": slot, "identity_slot": identity_slot,
           "slot_evidence": slot_evidence,
           "user_alias": user_alias, "user_quote": user_quote}
    if negated is not None:
        row["negated"] = negated
    return row


def _entity_count(state) -> int:
    return len(state.list_entities(only_world=False))


def _entities_named(state, name) -> list[dict]:
    out = []
    for ent in state.list_entities(only_world=False):
        core = ((ent or {}).get("data") or {}).get("core") or {}
        if str(core.get("name") or "") == name:
            out.append(ent)
    return out


def _alias_entries(state, eid) -> list[str]:
    return [str((r or {}).get("content") or "")
            for r in entity_model.list_entries(state, eid)
            if str((r or {}).get("kind") or "") == "alias"]


def _row(report, text) -> dict:
    for row in report.get("mentions") or []:
        if row.get("text") == text:
            return row
    return {}


class _FakeLLM:
    """只回固定 JSON 的判定桩（同步流式接口与生产 llm 同形）。"""

    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False)

    async def stream_chat(self, messages, tools, **kwargs):
        yield {"type": "delta", "text": self._raw}


def main() -> int:
    print("entity_scan 否定/假设指代跳过：")

    # ---- 0. 提示词 / 解析层 ----
    check("SCAN_SYSTEM 含 negated 字段说明与 JSON 示例",
          "negated" in entity_scan.SCAN_SYSTEM
          and "否定" in entity_scan.SCAN_SYSTEM
          and '"negated":false' in entity_scan.SCAN_SYSTEM,
          "SCAN_SYSTEM 缺 negated 说明/示例")
    parsed, err = entity_scan.parse_mentions(json.dumps(
        {"mentions": [{"text": "菜刀", "kind": "item", "negated": True}]},
        ensure_ascii=False))
    check("parse_mentions 解析 negated=true",
          not err and len(parsed) == 1 and parsed[0].get("negated") is True,
          f"err={err!r} parsed={parsed!r}")
    parsed_default, err2 = entity_scan.parse_mentions(json.dumps(
        {"mentions": [{"text": "菜刀", "kind": "item"}]},
        ensure_ascii=False))
    check("parse_mentions negated 缺省 → false",
          not err2 and len(parsed_default) == 1
          and parsed_default[0].get("negated") is False,
          f"err={err2!r} parsed={parsed_default!r}")

    # ---- 1. H40 原话：全链路扫描（假 LLM 回 negated=true）----
    h40 = "桌面上那不是一把菜刀"
    payload = {"mentions": [{
        "text": "菜刀", "kind": "item", "alias_of": "",
        "importance": "minor", "parent_text": "", "slot": "桌上",
        "identity_slot": "", "slot_evidence": "",
        "user_alias": "刀", "user_quote": "那把刀", "negated": True}]}
    state = StateStore()
    scanner = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload))
    rep = asyncio.run(scanner.scan_and_apply(
        state, h40, round_no=1, known=[], player_input="那把刀在桌上"))
    row = _row(rep, "菜刀")
    check("H40「那不是一把菜刀」negated=true → 不创建菜刀",
          rep["counts"]["negated_skipped"] == 1
          and rep["counts"]["created"] == 0
          and _entity_count(state) == 0
          and not _entities_named(state, "菜刀")
          and row.get("action") == "negated_skipped"
          and row.get("negated") is True,
          f"counts={rep['counts']} row={row!r} "
          f"entities={state.list_entities(only_world=False)!r}")
    check("H40 否定行记入报告 negated_skipped 列表",
          [r.get("text") for r in (rep.get("negated_skipped") or [])]
          == ["菜刀"],
          f"negated_skipped={rep.get('negated_skipped')!r}")
    check("H40 否定行不写别名（含用户提案 pair）",
          rep.get("aliases") == []
          and row.get("user_alias_written") is not True,
          f"aliases={rep.get('aliases')!r} row={row!r}")
    check("H40 否定行不进 mention log",
          entity_scan.get_mention_log(state) == [],
          f"log={entity_scan.get_mention_log(state)!r}")

    # ---- 2. 非否定菜刀 → 正常创建 ----
    state = StateStore()
    rep = entity_scan.apply_mentions(
        state, [_mention("菜刀", negated=False)],
        [], round_no=2, narrative_text="桌上有一把菜刀")
    row = _row(rep, "菜刀")
    ents = _entities_named(state, "菜刀")
    check("非否定菜刀 → 正常创建",
          rep["counts"]["created"] == 1
          and rep["counts"]["negated_skipped"] == 0
          and row.get("action") == "created"
          and len(ents) == 1,
          f"counts={rep['counts']} row={row!r} entities={ents!r}")

    # ---- 3. 缺省 negated 兼容（LLM 未给该字段）----
    state = StateStore()
    rep = entity_scan.apply_mentions(
        state, [_mention("菜刀")],
        [], round_no=3, narrative_text="桌上有一把菜刀")
    row = _row(rep, "菜刀")
    check("negated 缺省 → 按 false 兼容，正常创建",
          rep["counts"]["created"] == 1
          and rep["counts"]["negated_skipped"] == 0
          and row.get("action") == "created"
          and len(_entities_named(state, "菜刀")) == 1,
          f"counts={rep['counts']} row={row!r}")

    # ---- 4. 否定行不写别名 / 不写位置 / 不确认既有实体 ----
    state = StateStore()
    state.create_entity("place", {"core": {"name": "厨房"}},
                        source="seed", round_no=0)
    lantern_id = state.create_entity("item", {"core": {"name": "Lantern"}},
                                     source="seed", round_no=0)
    known = entity_scan.known_entities(state)
    before_place = entity_model.get_placement(state, lantern_id)
    before_entries = list(entity_model.list_entries(state, lantern_id))
    before_scene = entity_scan.get_active_scene(state)
    rep = entity_scan.apply_mentions(state, [
        _mention("菜刀", alias_of="Lantern", importance="major",
                 parent_text="厨房", slot="桌上", negated=True),
        _mention("Lantern", importance="major", parent_text="厨房",
                 slot="墙上", negated=True),
        _mention("厨房", kind="place", importance="major", negated=True),
    ], known, round_no=4,
        narrative_text="桌面上那不是一把菜刀，厨房里没有蜡烛。")
    check("否定行全部 negated_skipped（不建/不确认）",
          rep["counts"]["negated_skipped"] == 3
          and rep["counts"]["created"] == 0
          and rep["counts"]["name"] == 0
          and rep["counts"]["alias"] == 0
          and rep["counts"]["llm_alias"] == 0
          and _entity_count(state) == 2
          and not _entities_named(state, "菜刀")
          and all(r.get("action") == "negated_skipped"
                  for r in rep.get("mentions") or []),
          f"counts={rep['counts']} entities="
          f"{[(((e or {}).get('data') or {}).get('core') or {}).get('name') for e in state.list_entities(only_world=False)]!r}")
    check("否定行不写别名（alias_of 目标不变）",
          _alias_entries(state, lantern_id) == []
          and list(entity_model.list_entries(state, lantern_id))
          == before_entries,
          f"aliases={_alias_entries(state, lantern_id)!r}")
    check("否定行不写位置（既有实体坐标不变）",
          entity_model.get_placement(state, lantern_id) == before_place
          and entity_scan.get_active_scene(state) == before_scene,
          f"before={before_place!r} after="
          f"{entity_model.get_placement(state, lantern_id)!r} "
          f"scene={entity_scan.get_active_scene(state)!r}")
    check("否定行不进 mention log（不留给 backfill）",
          entity_scan.get_mention_log(state) == [],
          f"log={entity_scan.get_mention_log(state)!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
