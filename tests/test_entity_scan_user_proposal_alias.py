# -*- coding: utf-8 -*-
"""回检 AI 用户提案 pair → 实体 alias


覆盖：
  1. 用户提案 + KP 具体化 → 实体 + alias（user_quote 是玩家输入子串、
     alias 非空且≠实体名、走 _write_alias、quote=user_quote）；
     scan_messages 带【用户本轮话】，judge/scan/scan_and_apply 透传
     player_input，parse_mentions 解析 user_alias/user_quote；
  2. user_quote 非玩家输入子串 → 不写（实体登记语义不变）；
  3. 无 user_alias（quote 在输入里也不写）；
  4. 无 pair（旧 mention 无两字段 / 只有 user_alias 缺 user_quote）→ 不写；
  5. alias 等于实体名 → 不写；
  6. 已登记实体的 mention + pair → 写 alias（复用匹配路径，不新建实体）。

运行：``python -X utf8 -B tests/test_entity_scan_user_proposal_alias.py``
只用内存 StateStore；不联网、不写日志/存档/__pycache__、不碰端口。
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

# 观测埋点默认写 <tree>/logs/observability；测试只允许临时/内存产物。
try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定（只多落日志）
    pass

from engine.state_store import StateStore  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeLLM:
    """只实现 entity_scan 判定调用用到的 stream_chat；记录收到的 messages。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[list[dict]] = []

    async def stream_chat(self, messages, tools=None, **_kwargs):
        self.calls.append(messages)
        yield {"type": "delta",
               "text": json.dumps(self.payload, ensure_ascii=False)}


def _new_state() -> StateStore:
    state = StateStore()
    state.register_type("clock", 1, "测试用 clock")
    return state


def _mention(text: str, *, user_alias: str = "", user_quote: str = "",
             include_user: bool = True) -> dict:
    item = {"text": text, "kind": "person", "alias_of": "",
            "importance": "minor", "parent_text": "", "slot": "",
            "identity_slot": "", "slot_evidence": ""}
    if include_user:
        item["user_alias"] = user_alias
        item["user_quote"] = user_quote
    return item


def _row(report: dict, text: str) -> dict:
    for row in report.get("mentions") or []:
        if row.get("text") == text:
            return row
    return {}


def _alias_entries(state, entity_id: str) -> list[dict]:
    return [e for e in entity_model.list_entries(state, entity_id)
            if e.get("kind") == "alias"]


def _alias_contents(state, entity_id: str) -> list[str]:
    return [str(e.get("content") or "") for e in _alias_entries(state, entity_id)]


async def _scan(state, payload: dict, *, text: str, player_input: str,
                round_no: int = 1) -> tuple[dict, _FakeLLM]:
    llm = _FakeLLM(payload)
    scanner = entity_scan.EntityMentionScanner(llm=llm)
    report = await scanner.scan_and_apply(
        state, text, round_no, player_input=player_input, bus=None)
    return report, llm


def _run(coro):
    return asyncio.run(coro)


def main() -> int:
    print("回检 AI 用户提案 pair → alias：")

    # ------------------------------------------------------------
    # 1) 用户提案 + KP 具体化 → 实体 + alias
    # ------------------------------------------------------------
    print("\n[1] 用户提案「老周」+ KP 叙事「周掌柜」→ 实体 + alias")
    payload = {"mentions": [
        _mention("周掌柜", user_alias="老周", user_quote="老周")]}
    state = _new_state()
    narrative = "周掌柜擦着杯子，抬头看向门口。"
    player_input = "我向老周打听码头的事。"
    report, llm = _run(_scan(state, payload, text=narrative,
                             player_input=player_input, round_no=2))
    row = _row(report, "周掌柜")
    eid = str(row.get("entity_id") or "")

    check("解析：scan_messages 带【用户本轮话】+ 原文",
          bool(llm.calls)
          and "【用户本轮话】\n" + player_input
          in str((llm.calls[0][-1] or {}).get("content") or ""),
          f"messages={llm.calls[0] if llm.calls else None!r}")
    check("提示词 SCAN_SYSTEM 含 user_alias/user_quote 字段",
          "user_alias" in entity_scan.SCAN_SYSTEM
          and "user_quote" in entity_scan.SCAN_SYSTEM)
    parsed, err = entity_scan.parse_mentions(
        json.dumps(payload, ensure_ascii=False))
    check("parse_mentions 解析两字段",
          err == "" and len(parsed) == 1
          and parsed[0].get("user_alias") == "老周"
          and parsed[0].get("user_quote") == "老周",
          f"parsed={parsed!r} err={err!r}")
    check("KP 具体化 → 新建实体（action=created，entity_id 有效）",
          row.get("action") == "created" and bool(eid)
          and state.find_entity_by_name("周掌柜") is not None
          and len(report.get("created") or []) == 1,
          f"row={row!r} created={report.get('created')!r}")
    entries = _alias_entries(state, eid)
    entry = entries[0] if entries else {}
    check("alias 写入：老周 一条、quote=user_quote=老周、source=entity_scan、round=2",
          len(entries) == 1 and _alias_contents(state, eid) == ["老周"]
          and entry.get("quote") == "老周"
          and entry.get("source") == "entity_scan"
          and entry.get("round") == 2,
          f"entries={entries!r}")
    check("报告：mention 行标记写入 / aliases 记一行 / counts.llm_alias=1",
          row.get("user_alias_written") is True
          and report.get("aliases") == [
              {"entity_id": eid, "alias": "老周", "user_quote": "老周"}]
          and report.get("counts", {}).get("llm_alias") == 1,
          f"row={row!r} aliases={report.get('aliases')!r} "
          f"counts={report.get('counts')!r}")

    # ------------------------------------------------------------
    # 2) user_quote 非玩家输入子串 → 不写
    # ------------------------------------------------------------
    print("\n[2] user_quote「周老板」不是玩家输入子串 → 不写 alias")
    state = _new_state()
    report, _llm = _run(_scan(
        state,
        {"mentions": [_mention("周掌柜", user_alias="老周",
                               user_quote="周老板")]},
        text=narrative, player_input=player_input, round_no=3))
    row = _row(report, "周掌柜")
    eid = str(row.get("entity_id") or "")
    check("实体仍登记（既有 mention/created 语义不变）",
          row.get("action") == "created" and bool(eid)
          and state.find_entity_by_name("周掌柜") is not None,
          f"row={row!r}")
    check("quote 非子串 → 零 alias、报告 aliases 空、记拒绝原因",
          _alias_entries(state, eid) == []
          and report.get("aliases") == []
          and row.get("user_alias_reject_reason") == "quote_not_in_player_input",
          f"aliases={_alias_entries(state, eid)!r} row={row!r}")

    # ------------------------------------------------------------
    # 3) 无 user_alias → 不写
    # ------------------------------------------------------------
    print("\n[3] 无 user_alias（quote 在输入里）→ 不写 alias")
    state = _new_state()
    report, _llm = _run(_scan(
        state,
        {"mentions": [_mention("周掌柜", user_alias="",
                               user_quote="老周")]},
        text=narrative, player_input=player_input, round_no=4))
    row = _row(report, "周掌柜")
    eid = str(row.get("entity_id") or "")
    check("无 user_alias → 实体登记、零 alias、零 aliases 报告",
          row.get("action") == "created"
          and _alias_entries(state, eid) == []
          and report.get("aliases") == [],
          f"row={row!r} aliases={_alias_entries(state, eid)!r}")

    # ------------------------------------------------------------
    # 4) 无 pair → 不写
    # ------------------------------------------------------------
    print("\n[4] 无 pair：旧 mention 无两字段 / 只有 user_alias 缺 user_quote → 不写")
    state = _new_state()
    report, _llm = _run(_scan(
        state,
        {"mentions": [_mention("周掌柜", include_user=False)]},
        text=narrative, player_input=player_input, round_no=5))
    row = _row(report, "周掌柜")
    eid = str(row.get("entity_id") or "")
    check("无 pair（字段都没有）→ 实体登记、零 alias",
          row.get("action") == "created"
          and _alias_entries(state, eid) == []
          and report.get("aliases") == [],
          f"row={row!r} aliases={_alias_entries(state, eid)!r}")

    state = _new_state()
    report, _llm = _run(_scan(
        state,
        {"mentions": [_mention("周掌柜", user_alias="老周", user_quote="")]},
        text=narrative, player_input=player_input, round_no=6))
    row = _row(report, "周掌柜")
    eid = str(row.get("entity_id") or "")
    check("无 pair（缺 user_quote）→ 实体登记、零 alias",
          row.get("action") == "created"
          and _alias_entries(state, eid) == []
          and report.get("aliases") == [],
          f"row={row!r} aliases={_alias_entries(state, eid)!r}")

    # ------------------------------------------------------------
    # 5) alias 等于实体名 → 不写
    # ------------------------------------------------------------
    print("\n[5] user_alias 等于实体名「老周」→ 不写 alias")
    state = _new_state()
    report, _llm = _run(_scan(
        state,
        {"mentions": [_mention("老周", user_alias="老周",
                               user_quote="老周")]},
        text="老周推门进来。", player_input="我向老周打听码头的事。",
        round_no=7))
    row = _row(report, "老周")
    eid = str(row.get("entity_id") or "")
    check("alias == 实体名 → 零 alias、记拒绝原因 same_as_entity_name",
          row.get("action") == "created"
          and _alias_entries(state, eid) == []
          and report.get("aliases") == []
          and row.get("user_alias_reject_reason") == "same_as_entity_name",
          f"row={row!r} aliases={_alias_entries(state, eid)!r}")

    # ------------------------------------------------------------
    # 6) 已登记实体的 mention + pair → 写 alias
    # ------------------------------------------------------------
    print("\n[6] 已登记实体「周掌柜」被提及 + pair → 写 alias、不新建")
    state = _new_state()
    existing = state.create_entity(
        "npc", {"core": {"name": "周掌柜"}}, source="test")
    report, _llm = _run(_scan(
        state,
        {"mentions": [_mention("周掌柜", user_alias="老周",
                               user_quote="老周")]},
        text=narrative, player_input=player_input, round_no=8))
    row = _row(report, "周掌柜")
    check("走既有匹配路径（action=none / entity_id=既有 id / 不新建）",
          row.get("action") == "none"
          and row.get("entity_id") == existing
          and len(state.list_entities()) == 1,
          f"row={row!r} entities={state.list_entities()!r}")
    check("已登记实体写入 alias=老周（quote=老周）",
          _alias_contents(state, existing) == ["老周"]
          and _alias_entries(state, existing)[0].get("quote") == "老周",
          f"aliases={_alias_entries(state, existing)!r}")

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n合计：{passed}/{len(RESULTS)} 通过，失败 {failed}")
    if failed:
        print("失败项：")
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  - {name} | {detail}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
