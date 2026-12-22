# -*- coding: utf-8 -*-
"""实体指代解析层 · 候选目录 / 校验 / confirmed 与 pending 非 place

  1. candidate_catalog = confirmed（known 实体 id/name/aliases/type）+
     pending（extraction.temp 的 temp_id/name/etype/source/status）；
  2. 【候选名单】注入 scan_messages；pending 明确「待确认、不是事实」；
  3. SCAN_SYSTEM/parse 增 candidate_id（可选，兼容 alias_of）；
  4. confirmed candidate → alias/preferred 原路径不回归；
  5. pending 非 place → 只记关联，不创建、不转正；
  6. 无效 id / 无证据 → 保持 pending、记 rejected。

运行：``python -X utf8 -B tests/test_reference_resolution_candidates.py``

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
from coc import reference_resolution  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeLLM:
    """只回固定 JSON 的判定桩（记录收到的 messages）。"""

    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False)
        self.calls: list[list[dict]] = []

    async def stream_chat(self, messages, tools=None, **_kwargs):
        self.calls.append(messages)
        yield {"type": "delta", "text": self._raw}


def _new_state(round_no: int = 1) -> StateStore:
    state = StateStore()
    state.set_round(round_no)
    state.register_type("extraction", 1, "测试用 extraction")
    return state


def _pending(temp_id: str, name: str, etype: str, **extra) -> dict:
    row = {"id": temp_id, "round": 1, "kind": "pending_entity",
           "name": name, "etype": etype, "brief": "",
           "status": "pending", "refs": 0}
    row.update(extra)
    return row


def _entities_named(state: StateStore, name: str) -> list[dict]:
    out = []
    for e in state.list_entities(only_world=False):
        core = ((e.get("data") or {}).get("core") or {})
        if core.get("name") == name:
            out.append(e)
    return out


def _alias_entries(state: StateStore, eid: str) -> list[dict]:
    return [r for r in entity_model.list_entries(state, eid)
            if r.get("kind") == "alias"]


def _run(coro):
    return asyncio.run(coro)


def main() -> int:
    print("实体指代解析层 · 候选目录/校验：")

    # ---- 0. 候选目录 + 渲染 + 提示词/解析 ----
    state0 = _new_state(round_no=1)
    npc_id = state0.create_entity(
        "npc", {"core": {"name": "老周"}}, source="test", round_no=1)
    entity_model.add_entry(
        state0, npc_id, "alias", "周掌柜", quote="",
        source=entity_scan.MODULE_NAME, round=1)
    state0.set_data("extraction", "temp", [
        _pending("temp_1", "坡脊南端缺口", "place"),
        _pending("temp_2", "阿七", "npc", source="unit-source"),
        _pending("temp_3", "已确认的人", "npc", status="resolved"),
    ], source="test")

    cat = reference_resolution.candidate_catalog(state0)
    c_rows = cat.get("confirmed") or []
    p_rows = cat.get("pending") or []
    c_row = next((c for c in c_rows if c.get("id") == npc_id), {})
    check("candidate_catalog confirmed 含 id/name/aliases/type",
          c_row.get("name") == "老周"
          and "周掌柜" in (c_row.get("aliases") or [])
          and c_row.get("type") == "npc",
          repr(c_row))
    p1 = next((p for p in p_rows if p.get("temp_id") == "temp_1"), {})
    p2 = next((p for p in p_rows if p.get("temp_id") == "temp_2"), {})
    check("candidate_catalog pending 含 temp_id/name/etype/source/status",
          p1.get("name") == "坡脊南端缺口"
          and p1.get("etype") == "place"
          and p1.get("source") == "extraction.temp"
          and p1.get("status") == "pending",
          repr(p1))
    check("pending source 保留既有字段（缺省 extraction.temp）",
          p2.get("source") == "unit-source", repr(p2))
    check("非 pending 状态不进 pending 候选",
          all(p.get("temp_id") != "temp_3" for p in p_rows),
          repr(p_rows))

    rendered = reference_resolution.render_candidates(cat)
    check("渲染候选名单：confirmed 给 id、pending 给 temp_id 且标待确认不是事实",
          "【候选名单】" in rendered
          and f"id={npc_id}" in rendered
          and "temp_id=temp_1" in rendered
          and "坡脊南端缺口" in rendered
          and "待确认" in rendered and "不是事实" in rendered,
          rendered)

    msgs = entity_scan.scan_messages(
        "他们停在坡脊南端的缺口边。", entity_scan.known_entities(state0),
        candidates=cat)
    user_content = str(msgs[-1].get("content") or "")
    check("scan_messages 注入【候选名单】含 confirmed id 与 pending temp_id",
          "【候选名单】" in user_content
          and f"id={npc_id}" in user_content
          and "temp_id=temp_1" in user_content
          and "待确认、不是事实" in user_content,
          user_content)
    check("SCAN_SYSTEM 含 candidate_id 说明与 JSON 示例",
          "candidate_id" in entity_scan.SCAN_SYSTEM
          and '"candidate_id":""' in entity_scan.SCAN_SYSTEM,
          "SCAN_SYSTEM 缺 candidate_id")

    raw = json.dumps({"mentions": [
        {"text": "缺口边", "kind": "place", "candidate_id": "temp_1"},
        {"text": "老周", "kind": "person", "alias_of": "老周"},
        {"text": "新面孔", "kind": "person"},
    ]}, ensure_ascii=False)
    parsed, err = entity_scan.parse_mentions(raw)
    check("parse 解析 candidate_id、保留 alias_of、缺省为空",
          not err and len(parsed) == 3
          and parsed[0].get("candidate_id") == "temp_1"
          and parsed[1].get("alias_of") == "老周"
          and parsed[2].get("candidate_id") == "",
          f"err={err!r} parsed={parsed!r}")

    # ---- 1. confirmed candidate：alias 原路径 ----
    state1 = _new_state(round_no=2)
    target = state1.create_entity(
        "npc", {"core": {"name": "老周"}}, source="test", round_no=0)
    before = sorted(e["id"] for e in state1.list_entities(only_world=False))
    payload1 = {"mentions": [{
        "text": "周掌柜", "kind": "person", "candidate_id": target,
        "importance": "minor"}]}
    scanner1 = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload1))
    rep1 = _run(scanner1.scan_and_apply(
        state1, "周掌柜擦着杯子。", round_no=2, player_input="", bus=None))
    row1 = (rep1.get("mentions") or [{}])[0]
    after = sorted(e["id"] for e in state1.list_entities(only_world=False))
    check("confirmed candidate → 原 alias 路径（不新建、action=alias_added）",
          row1.get("action") == "alias_added"
          and row1.get("matched_id") == target
          and row1.get("entity_id") == target
          and before == after
          and "周掌柜" in [r.get("content") for r in _alias_entries(state1, target)],
          f"row={row1!r} before={before} after={after}")
    links1 = rep1.get("candidate_links") or []
    check("报告 candidate_links 记 confirmed 关联",
          len(links1) == 1
          and links1[0].get("candidate_id") == target
          and links1[0].get("role") == "confirmed"
          and links1[0].get("entity_id") == target
          and links1[0].get("mention") == "周掌柜"
          and rep1.get("counts", {}).get("candidate_links") == 1,
          f"links={links1!r} counts={rep1.get('counts')!r}")

    # ---- 2. confirmed candidate：preferred_name 原路径 ----
    state2 = _new_state(round_no=3)
    item_id = state2.create_entity(
        "item", {"core": {"name": "干枯的东西"}}, source="test", round_no=0)
    entity_model.add_entry(
        state2, item_id, "identity", "干枯的东西", quote="",
        source=entity_scan.MODULE_NAME, round=0)
    payload2 = {"mentions": [{
        "text": "那截骨头", "kind": "item", "candidate_id": item_id,
        "preferred_name": True, "importance": "minor"}]}
    scanner2 = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload2))
    rep2 = _run(scanner2.scan_and_apply(
        state2, "那截骨头静静躺在泥里。", round_no=3, player_input="", bus=None))
    row2 = (rep2.get("mentions") or [{}])[0]
    core2 = (((state2.get_entity(item_id) or {}).get("data") or {})
             .get("core") or {})
    check("confirmed candidate → 原 preferred_name 路径（改名+旧名 alias）",
          row2.get("action") == "preferred_name_applied"
          and row2.get("matched_by") == "preferred_name"
          and core2.get("name") == "那截骨头"
          and len(_entities_named(state2, "那截骨头")) == 1
          and "干枯的东西" in [
              r.get("content") for r in _alias_entries(state2, item_id)],
          f"row={row2!r} core={core2!r}")

    # ---- 3. pending 非 place：只记关联，不创建、不转正 ----
    state3 = _new_state(round_no=4)
    state3.set_data("extraction", "temp", [
        _pending("temp_1", "阿七", "npc")], source="test")
    payload3 = {"mentions": [{
        "text": "阿七", "kind": "person", "candidate_id": "temp_1",
        "importance": "minor"}]}
    llm3 = _FakeLLM(payload3)
    scanner3 = entity_scan.EntityMentionScanner(llm=llm3)
    rep3 = _run(scanner3.scan_and_apply(
        state3, "阿七站在门口，没有说话。", round_no=4,
        player_input="", bus=None))
    row3 = (rep3.get("mentions") or [{}])[0]
    temp3 = (state3.get_data("extraction", "temp", []) or [{}])[0]
    check("pending 非 place → 只记关联，不创建实体、不转正",
          row3.get("action") == "candidate_link_only"
          and not row3.get("entity_id")
          and temp3.get("status") == "pending"
          and not temp3.get("entity_id")
          and not _entities_named(state3, "阿七"),
          f"row={row3!r} temp={temp3!r}")
    links3 = rep3.get("candidate_links") or []
    check("pending 非 place 关联记 candidate_links（非 promoted）",
          len(links3) == 1
          and links3[0].get("temp_id") == "temp_1"
          and links3[0].get("candidate_status") == "pending"
          and links3[0].get("action") == "linked_only"
          and rep3.get("counts", {}).get("candidate_place_promoted") == 0,
          f"links={links3!r}")
    sent_content = str((llm3.calls[0][-1] if llm3.calls else {}) or {})
    check("scan_and_apply 送判消息带 pending 候选 temp_id",
          "temp_id=temp_1" in sent_content
          and "待确认、不是事实" in sent_content,
          sent_content[:400])

    # ---- 4. 无效 candidate_id：保持 pending、记 rejected ----
    state4 = _new_state(round_no=5)
    state4.set_data("extraction", "temp", [
        _pending("temp_1", "阿七", "npc")], source="test")
    payload4 = {"mentions": [{
        "text": "陌生人", "kind": "person", "candidate_id": "temp_404",
        "importance": "minor"}]}
    scanner4 = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload4))
    rep4 = _run(scanner4.scan_and_apply(
        state4, "陌生人走过门口。", round_no=5, player_input="", bus=None))
    row4 = (rep4.get("mentions") or [{}])[0]
    temp4 = (state4.get_data("extraction", "temp", []) or [{}])[0]
    rej4 = rep4.get("candidate_rejected") or rep4.get("rejected") or []
    check("无效 candidate_id → 保持 pending、不新建实体、报告 rejected",
          row4.get("action") == "candidate_rejected"
          and row4.get("candidate_reject_reason") == "unknown_candidate"
          and temp4.get("status") == "pending"
          and not _entities_named(state4, "陌生人")
          and len(rej4) == 1
          and rej4[0].get("reason") == "unknown_candidate"
          and rep4.get("counts", {}).get("candidate_rejected") == 1,
          f"row={row4!r} rej={rej4!r} temp={temp4!r}")

    # ---- 5. 无证据（mention 不在叙事）→ 保持 pending、记 rejected ----
    state5 = _new_state(round_no=6)
    state5.set_data("extraction", "temp", [
        _pending("temp_1", "坡脊南端缺口", "place")], source="test")
    payload5 = {"mentions": [{
        "text": "缺口边", "kind": "place", "candidate_id": "temp_1",
        "importance": "minor"}]}
    scanner5 = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload5))
    rep5 = _run(scanner5.scan_and_apply(
        state5, "他们停在原地，谁也没有动。", round_no=6,
        player_input="", bus=None))
    row5 = (rep5.get("mentions") or [{}])[0]
    temp5 = (state5.get_data("extraction", "temp", []) or [{}])[0]
    rej5 = rep5.get("candidate_rejected") or rep5.get("rejected") or []
    check("无逐字证据 → 不建 place、pending 保持 pending、记 rejected",
          row5.get("action") == "candidate_rejected"
          and row5.get("candidate_reject_reason") == "no_evidence"
          and temp5.get("status") == "pending"
          and not _entities_named(state5, "坡脊南端缺口")
          and len(rej5) == 1
          and rej5[0].get("reason") == "no_evidence",
          f"row={row5!r} temp={temp5!r} rej={rej5!r}")

    # ---- 6. 旧 alias_of 路径兼容（无 candidate_id）----
    state6 = _new_state(round_no=7)
    target6 = state6.create_entity(
        "npc", {"core": {"name": "老周"}}, source="test", round_no=0)
    payload6 = {"mentions": [{
        "text": "周叔", "kind": "person", "alias_of": "老周",
        "importance": "minor"}]}
    scanner6 = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload6))
    rep6 = _run(scanner6.scan_and_apply(
        state6, "周叔来了。", round_no=7, player_input="", bus=None))
    row6 = (rep6.get("mentions") or [{}])[0]
    check("旧 alias_of（无 candidate_id）路径不回归",
          row6.get("action") == "alias_added"
          and row6.get("matched_id") == target6
          and not (rep6.get("candidate_links") or []),
          f"row={row6!r} links={rep6.get('candidate_links')!r}")

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n候选目录/校验 · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
