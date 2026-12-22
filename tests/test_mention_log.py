# -*- coding: utf-8 -*-
"""mention log 测试。

  1. 扫描 mentions → typed_data mention_log 写入（字段齐全）；
  2. 低权重未建实体（ambient_skipped）也留 log；
  3. 同 normalized + scene 去重；换场景可再记；
  4. 上限 200 条滚动，超限淘汰最旧；
  5. 不改已有实体/资源（报告决策照旧）；
  6. 不 import main。

运行：``python -X utf8 -B tests/test_mention_log.py``
"""
from __future__ import annotations

import ast
import asyncio
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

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
             parent_text="", slot="", identity_slot="", slot_evidence=""):
    return {"text": text, "kind": kind, "alias_of": alias_of,
            "importance": importance, "parent_text": parent_text,
            "slot": slot, "identity_slot": identity_slot,
            "slot_evidence": slot_evidence}


def _place(state, name: str, round_no: int = 0) -> str:
    eid = state.create_entity("place", {"core": {"name": name}},
                              source="seed", round_no=round_no)
    entity_scan.set_scene_active(state, eid, round_no)
    return eid


def _row(report, text) -> dict:
    for row in report.get("mentions") or []:
        if row.get("text") == text:
            return row
    return {}


class _FakeLLM:
    """只吐一份固定 JSON 的假 LLM（本地，无网络）。"""

    def __init__(self, payload: str) -> None:
        self.payload = payload

    async def stream_chat(self, messages, tools=None, **kwargs):
        yield {"type": "delta", "text": self.payload}


def _imported_top_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def main() -> int:
    print("mention log：")

    # ---- 0. 常量 ----
    check("常量：上限 200 / 类型 mention_log / status open",
          entity_scan.MAX_MENTION_LOG == 200
          and entity_scan.MENTION_LOG_TYPE == "mention_log"
          and entity_scan.MENTION_LOG_STATUS_OPEN == "open",
          f"{entity_scan.MAX_MENTION_LOG}/{entity_scan.MENTION_LOG_TYPE}/"
          f"{entity_scan.MENTION_LOG_STATUS_OPEN}")

    # ---- 1. 扫描写 log（字段齐全）----
    state = StateStore()
    place_id = _place(state, "老码头", 0)
    text = "桌上放着一只旧怀表，旁边有灰尘。"
    rep = entity_scan.apply_mentions(
        state, [_mention("旧怀表", kind="item", importance="minor",
                         parent_text="老码头")],
        entity_scan.known_entities(state), round_no=7, narrative_text=text)
    log = entity_scan.get_mention_log(state)
    entry = log[0] if log else {}
    start = text.find("旧怀表")
    check("扫描 mentions 写入 mention_log（一条）",
          len(log) == 1 and _row(rep, "旧怀表").get("action") == "created",
          f"log={log!r} row={_row(rep, '旧怀表')!r}")
    check("字段齐全且正确：round/name/normalized/quote/span/scene/kind/status",
          entry.get("round") == 7
          and entry.get("name") == "旧怀表"
          and entry.get("normalized") == entity_scan.name_key("旧怀表")
          and entry.get("quote") and entry.get("quote") in text
          and entry.get("span") == [start, start + len("旧怀表")]
          and entry.get("scene") == place_id
          and entry.get("kind") == "item"
          and entry.get("status") == "open",
          f"entry={entry!r} scene={place_id!r} start={start}")

    # ---- 2. 真实扫描入口（scan_and_apply）也写 log；低权重未建实体也留 ----
    state = StateStore()
    place_id = _place(state, "老码头", 0)
    payload = json.dumps({"mentions": [{
        "text": "灰尘", "kind": "item", "alias_of": "",
        "importance": "ambient", "parent_text": "", "slot": "",
        "identity_slot": "", "slot_evidence": ""}]}, ensure_ascii=False)
    scanner = entity_scan.EntityMentionScanner(_FakeLLM(payload))
    scan_text = "角落里堆着灰尘。"
    rep = asyncio.run(scanner.scan_and_apply(
        state, scan_text, round_no=4, known=[]))
    log = entity_scan.get_mention_log(state)
    entry = log[0] if log else {}
    check("scan_and_apply 扫描写 log（真实入口）",
          len(log) == 1 and entry.get("round") == 4
          and entry.get("name") == "灰尘" and entry.get("scene") == place_id
          and entry.get("quote") in scan_text
          and entry.get("span") == [scan_text.find("灰尘"),
                                    scan_text.find("灰尘") + len("灰尘")],
          f"log={log!r} rep_error={rep.get('error')!r}")
    check("低权重未建实体也留 log（ambient_skipped / created=0）",
          _row(rep, "灰尘").get("action") == "ambient_skipped"
          and rep["counts"]["created"] == 0
          and rep["counts"]["ambient_skipped"] == 1
          and len(state.list_entities(only_world=False)) == 1
          and entry.get("status") == "open",
          f"row={_row(rep, '灰尘')!r} counts={rep.get('counts')!r} "
          f"entities={len(state.list_entities(only_world=False))}")

    # ---- 3. 去重：同 normalized + scene；本轮重复 / 跨轮重复都只留首条 ----
    state = StateStore()
    p1 = _place(state, "码头", 1)
    rep1 = entity_scan.apply_mentions(
        state, [_mention("Lantern", importance="ambient"),
                _mention("lantern", importance="ambient")],
        [], round_no=1, narrative_text="Lantern lantern")
    rep2 = entity_scan.apply_mentions(
        state, [_mention("LANTERN", importance="ambient")],
        [], round_no=2, narrative_text="LANTERN")
    log = entity_scan.get_mention_log(state)
    check("同 normalized + scene 去重（同轮变体/跨轮都只留 1 条）",
          len(log) == 1 and log[0].get("round") == 1
          and log[0].get("name") == "Lantern"
          and log[0].get("normalized") == "lantern"
          and log[0].get("scene") == p1
          and rep1["counts"]["created"] == 0
          and rep2["counts"]["created"] == 0,
          f"log={log!r} created1={rep1['counts']['created']} "
          f"created2={rep2['counts']['created']}")
    p2 = _place(state, "地窖", 3)
    entity_scan.apply_mentions(
        state, [_mention("lantern", importance="ambient")],
        [], round_no=3, narrative_text="lantern")
    log = entity_scan.get_mention_log(state)
    check("同 normalized 换 scene 可再记（去重键含 scene）",
          len(log) == 2
          and [e.get("scene") for e in log] == [p1, p2]
          and [e.get("round") for e in log] == [1, 3],
          f"log={log!r} p1={p1} p2={p2}")

    # ---- 4. 上限 200 条滚动，淘汰最旧 ----
    state = StateStore()
    total = entity_scan.MAX_MENTION_LOG + 5
    for i in range(total):
        name = f"物{i:03d}"
        entity_scan.apply_mentions(
            state, [_mention(name, importance="ambient")], [],
            round_no=i + 1, narrative_text=f"看见{name}。")
    log = entity_scan.get_mention_log(state)
    check("上限 200 滚动：超限淘汰最旧、保留最新 200",
          len(log) == entity_scan.MAX_MENTION_LOG
          and log[0].get("name") == f"物{total - 200:03d}"
          and log[0].get("round") == total - 200 + 1
          and log[-1].get("name") == f"物{total - 1:03d}"
          and log[-1].get("round") == total
          and all(e.get("status") == "open" for e in log),
          f"len={len(log)} first={log[0] if log else None!r} "
          f"last={log[-1] if log else None!r}")
    check("上限滚动不建实体（ambient_skipped 不改登记决策）",
          len(state.list_entities(only_world=False)) == 0,
          f"entities={len(state.list_entities(only_world=False))}")

    # ---- 5. 不改已有实体/资源 ----
    state = StateStore()
    _place(state, "书房", 0)
    state.register_type("clock", version=1, description="测试用时钟数据")
    state.set_data("clock", "now", {"place": "书房"}, source="seed")
    existing = state.create_entity(
        "item", {"core": {"name": "旧怀表"}}, source="seed", round_no=0)
    before = state.snapshot()
    rep = entity_scan.apply_mentions(
        state, [_mention("旧怀表", kind="item", importance="ambient")],
        entity_scan.known_entities(state), round_no=10,
        narrative_text="旧怀表在桌上。")
    after = state.snapshot()
    before_td = {k: v for k, v in before["typed_data"].items()
                 if k != "mention_log"}
    after_td = {k: v for k, v in after["typed_data"].items()
                if k != "mention_log"}
    # 读 known_entities 会惰性注册空表（entity_card/entity_entry 等，值为 {}）；
    # 已有数据必须逐键不变，新增键只能是不承载数据的空表。
    existing_same = all(after_td.get(k) == v for k, v in before_td.items())
    new_nonempty = {k: v for k, v in after_td.items() if k not in before_td and v}
    check("不改已有实体（entities/events/tags 一致）",
          before["entities"] == after["entities"]
          and before["events"] == after["events"]
          and before["tags"] == after["tags"],
          f"ents_equal={before['entities'] == after['entities']} "
          f"row={_row(rep, '旧怀表')!r}")
    check("不改已有资源/其它 typed_data（clock 等一致）",
          existing_same and not new_nonempty
          and before["foundation_layers"] == after["foundation_layers"],
          f"existing_same={existing_same} new_nonempty={new_nonempty!r}")
    check("扫描/登记决策照旧（命中既有实体、零新建）",
          _row(rep, "旧怀表").get("matched_id") == existing
          and _row(rep, "旧怀表").get("action") == "none"
          and rep["counts"]["created"] == 0
          and rep["counts"]["name"] == 1
          and len(entity_scan.get_mention_log(state)) == 1,
          f"row={_row(rep, '旧怀表')!r} counts={rep.get('counts')!r}")

    # ---- 6. 取不到原文片段时不编造（quote="" / span=[]）----
    state = StateStore()
    entity_scan.apply_mentions(
        state, [_mention("不存在的称呼", importance="ambient")], [],
        round_no=11, narrative_text="这里没有那个词。")
    log = entity_scan.get_mention_log(state)
    check("quote/span 取不到时置空、不编造",
          len(log) == 1 and log[0].get("quote") == ""
          and log[0].get("span") == [] and log[0].get("status") == "open",
          f"log={log!r}")

    # ---- 7. 不 import main ----
    check("不 import main（运行期 sys.modules）",
          "main" not in sys.modules,
          f"main_loaded={'main' in sys.modules}")
    test_imports = _imported_top_modules(Path(__file__).resolve())
    scan_imports = _imported_top_modules(
        Path(entity_scan.__file__).resolve())
    check("不 import main（源码 AST：test 自身 / entity_scan）",
          "main" not in test_imports and "main" not in scan_imports,
          f"test={sorted(test_imports)} scan={sorted(scan_imports)}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
