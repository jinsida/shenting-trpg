# -*- coding: utf-8 -*-
"""entity_scan preferred_name 整件归一测试。

  1. SCAN_SYSTEM 含 preferred_name 字段说明与 JSON 示例；
  2. parse 解析 preferred_name（缺省 false）；
  3. alias_of 命中现存 item 且 preferred_name=true → 不新建、canonical 改名、
     旧名写 alias、旧条目保留、报告 preferred_name_applied；
  4. 旧名作为别名下一轮仍解析到同一实体；
  5. 非 preferred / 目标非 item / 无 alias_of 走原路径不变。

运行：``python -X utf8 -B tests/test_entity_scan_preferred_name.py``

边界（不做）：不改 fact/adjudication；不跑 50；不打包；不碰 8000。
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

import config  # noqa: E402

# 观测埋点默认写 <tree>/logs/observability；测试只允许内存产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeLLM:
    """只回固定 JSON 的判定桩（与生产 llm 同步流式同形）。"""

    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False)

    async def stream_chat(self, messages, tools=None, **_kwargs):
        yield {"type": "delta", "text": self._raw}


def _mention(text, *, kind="item", alias_of="", importance="minor",
             preferred_name=None):
    row = {"text": text, "kind": kind, "alias_of": alias_of,
           "importance": importance}
    if preferred_name is not None:
        row["preferred_name"] = preferred_name
    return row


def _seed_item(state: StateStore, name: str) -> str:
    eid = state.create_entity(
        "item", {"core": {"name": name}}, source="test", round_no=0)
    entity_model.add_entry(
        state, eid, "identity", name, quote="",
        source=entity_scan.MODULE_NAME, round=0)
    return eid


def main() -> int:
    print("entity_scan preferred_name：")

    # ---- 0. 提示词 / 解析层 ----
    prompt = entity_scan.SCAN_SYSTEM
    check("SCAN_SYSTEM 含 preferred_name 说明与 JSON 示例",
          "preferred_name" in prompt
          and '"preferred_name":false' in prompt
          and "更清晰" in prompt,
          "SCAN_SYSTEM 缺 preferred_name 说明/示例")

    raw = json.dumps({"mentions": [
        {"text": "那截骨头", "kind": "item", "alias_of": "干枯的东西",
         "preferred_name": True},
        {"text": "石头", "kind": "item"},
    ]}, ensure_ascii=False)
    parsed, err = entity_scan.parse_mentions(raw)
    check("parse_mentions 解析 preferred_name=true",
          not err and len(parsed) == 2
          and parsed[0].get("preferred_name") is True,
          f"err={err!r} parsed={parsed!r}")
    check("parse preferred_name 缺省 → false",
          parsed[1].get("preferred_name") is False,
          repr(parsed[1]))
    mentions2, _changes, err2 = entity_scan.parse_scan(raw)
    check("parse_scan 同样解析 preferred_name",
          not err2 and mentions2[0].get("preferred_name") is True
          and mentions2[1].get("preferred_name") is False,
          f"err={err2!r} mentions={mentions2!r}")

    # ---- 1. 全链路：preferred 改名、旧名 alias、不新建 ----
    state = StateStore()
    state.set_round(2)
    target = _seed_item(state, "干枯的东西")
    before_ids = sorted(e["id"] for e in state.list_entities(only_world=False))
    payload = {"mentions": [_mention(
        "那截骨头", kind="item", alias_of="干枯的东西",
        preferred_name=True)]}
    scanner = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload))
    rep = asyncio.run(scanner.scan_and_apply(
        state, "那截骨头静静躺在泥里。", round_no=2,
        player_input="", bus=None))
    ent = state.get_entity(target) or {}
    core = ((ent.get("data") or {}).get("core") or {})
    after_ids = sorted(e["id"] for e in state.list_entities(only_world=False))
    row = (rep.get("mentions") or [{}])[0]
    entries = entity_model.list_entries(state, target)
    alias_rows = [r for r in entries
                  if r.get("kind") == "alias"
                  and r.get("content") == "干枯的东西"]
    identity_old = [r for r in entries
                    if r.get("kind") == "identity"
                    and r.get("content") == "干枯的东西"]
    applied = rep.get("preferred_name_applied") or []
    check("canonical 替换为 mention text",
          core.get("name") == "那截骨头", f"core={core!r}")
    check("不新建实体（实体集合不变）",
          before_ids == after_ids, f"{before_ids} -> {after_ids}")
    check("旧名写为 alias 条目且旧 identity 条目保留",
          len(alias_rows) == 1 and len(identity_old) >= 1,
          f"alias={alias_rows!r} identity={identity_old!r}")
    check("报告 preferred_name_applied（行 + 列表 + counts）",
          row.get("action") == "preferred_name_applied"
          and row.get("matched_by") == "preferred_name"
          and row.get("matched_id") == target
          and len(applied) == 1
          and applied[0].get("entity_id") == target
          and applied[0].get("old_name") == "干枯的东西"
          and applied[0].get("new_name") == "那截骨头"
          and applied[0].get("alias_written") is True
          and rep["counts"].get("preferred_name_applied") == 1,
          f"row={row!r} applied={applied!r} counts={rep.get('counts')!r}")
    known = entity_scan.known_entities(state)
    krow = next((k for k in known if k.get("id") == target), {})
    check("known_entities：新名 + 旧名 alias",
          krow.get("name") == "那截骨头"
          and "干枯的东西" in (krow.get("aliases") or []),
          repr(krow))

    # ---- 2. 旧名作为别名下一轮仍归一到同一实体 ----
    rep2 = entity_scan.apply_mentions(
        state, [_mention("干枯的东西", alias_of="")], [], round_no=3,
        narrative_text="干枯的东西还在原处。")
    row2 = (rep2.get("mentions") or [{}])[0]
    check("旧名下一轮按别名命中同一实体、不新建",
          row2.get("entity_id") == target
          and row2.get("matched_by") == "alias"
          and len(state.list_entities(only_world=False)) == len(after_ids),
          f"row={row2!r}")
    check("旧名命中不改回 canonical",
          ((state.get_entity(target) or {}).get("data") or {}).get(
              "core", {}).get("name") == "那截骨头",
          repr(state.get_entity(target)))

    # ---- 3. 非 preferred alias 原路径不变 ----
    state2 = StateStore()
    target2 = _seed_item(state2, "干枯的东西")
    rep3 = entity_scan.apply_mentions(
        state2, [_mention("那截骨头", alias_of="干枯的东西")], [],
        round_no=4, narrative_text="那截骨头躺在泥里。")
    row3 = (rep3.get("mentions") or [{}])[0]
    core2 = (((state2.get_entity(target2) or {}).get("data") or {})
             .get("core") or {})
    check("非 preferred：原 alias 路径（不改 canonical、不记 applied）",
          row3.get("action") == "alias_added"
          and core2.get("name") == "干枯的东西"
          and not (rep3.get("preferred_name_applied") or [])
          and rep3["counts"].get("preferred_name_applied") == 0,
          f"row={row3!r} core={core2!r} applied={rep3.get('preferred_name_applied')!r}")

    # ---- 4. preferred=true 但目标非 item → 原 alias 路径 ----
    state3 = StateStore()
    npc_id = state3.create_entity(
        "npc", {"core": {"name": "老周"}}, source="test", round_no=0)
    rep4 = entity_scan.apply_mentions(
        state3, [_mention("周叔", kind="person", alias_of="老周",
                          preferred_name=True)], [], round_no=5,
        narrative_text="周叔来了。")
    row4 = (rep4.get("mentions") or [{}])[0]
    core3 = (((state3.get_entity(npc_id) or {}).get("data") or {})
             .get("core") or {})
    check("目标非 item：preferred 不生效，原 alias 路径",
          core3.get("name") == "老周"
          and row4.get("action") == "alias_added"
          and not (rep4.get("preferred_name_applied") or []),
          f"row={row4!r} core={core3!r}")

    # ---- 5. preferred=true 但无 alias_of → 原新建路径 ----
    state4 = StateStore()
    rep5 = entity_scan.apply_mentions(
        state4, [_mention("新东西", alias_of="", preferred_name=True)], [],
        round_no=6, narrative_text="桌上有个新东西。")
    row5 = (rep5.get("mentions") or [{}])[0]
    check("无 alias_of：preferred 不生效，按原路径新建",
          row5.get("action") == "created"
          and rep5["counts"].get("created") == 1
          and not (rep5.get("preferred_name_applied") or []),
          f"row={row5!r} counts={rep5.get('counts')!r}")

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\npreferred_name · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
