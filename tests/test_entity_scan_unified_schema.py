# -*- coding: utf-8 -*-
"""entity_scan 抽取统一到 extract_route world.entity schema。


覆盖：
  1. engine.extract_route 注册 world.entity schema：字段/枚举/quote/authority；
  2. 只抽 KP 输出（source=kp_output → fact_proposal）；user_input/tool_result 被拒；
  3. 默认 entity_scan 抽取走统一内核（Source=kp_output，无直连 stream_chat）；
  4. 引文校验：显式 quote 非原文整条拒；status_changes/user_quote 程序侧逐条拒；
  5. 用户输入单独提到实体不登记；
  6. 既有语义不退化：否定跳过、别名、槽位绑定、mention_log、status_changes、重试口径。

运行：``python -X utf8 -B tests/test_entity_scan_unified_schema.py``
只用内存 StateStore；不联网、不写存档/日志/__pycache__。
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

try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import status  # noqa: E402
from engine import extract_route as er  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class FakeLLM:
    """只回固定 JSON；记录每次 stream_chat 调用（含 messages）。"""

    def __init__(self, payload) -> None:
        self._raw = (payload if isinstance(payload, str)
                     else json.dumps(payload, ensure_ascii=False))
        self.calls: list[dict] = []

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages],
                           "tools": tools, "kwargs": dict(kwargs)})
        yield {"type": "delta", "text": self._raw}


class _NarrativeOnlyLLM:
    """确定性假 LLM：只从【叙事文本】段标注物品（不读用户原话段）。"""

    ITEM_NAME = "铜钥匙"

    async def stream_chat(self, messages, tools=None, **kwargs):
        user = str((messages[-1] or {}).get("content") or "")
        narrative = user.split("【叙事文本】", 1)[-1]
        mentions = []
        if self.ITEM_NAME in narrative:
            mentions.append({"text": self.ITEM_NAME, "kind": "item",
                             "importance": "minor"})
        yield {"type": "delta", "text": json.dumps(
            {"mentions": mentions, "status_changes": []},
            ensure_ascii=False)}


def _row(report: dict, text: str) -> dict:
    for row in (report.get("mentions") or []):
        if row.get("text") == text:
            return row
    return {}


def _messages(system: str = "entity extractor",
              user: str = "kp narrative") -> list[dict]:
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


def _extract(llm, raw, *, source, narrative):
    return asyncio.run(er.extract_events(
        llm, source, "world.entity",
        context={"messages": _messages(), "kp_text": narrative}))


def test_schema_fields_enums_and_registration() -> None:
    print("\n[1] world.entity schema：注册 / 字段 / 枚举 / 路由信息")
    spec = er.resolve_schema("world.entity")
    check("world.entity 常量与 schema 已注册",
          er.WORLD_ENTITY_EVENT_TYPE == "world.entity"
          and spec is not None,
          str(spec))
    check("schema requires_fact_authority=True",
          spec is not None and spec.requires_fact_authority is True,
          str(getattr(spec, "requires_fact_authority", None)))
    raw = json.dumps({
        "mentions": [
            {"text": " 铜牌 ", "kind": "ITEM", "importance": "MINOR"},
            {"text": "", "kind": "item"},
            {"text": "无名物", "kind": "creature",
             "importance": "huge"},
            {"text": "周掌柜", "kind": "person", "importance": "minor",
             "alias_of": "老周", "preferred_name": True,
             "parent_text": "", "slot": "门口", "identity_slot": "掌柜",
             "slot_evidence": "周掌柜是掌柜", "user_alias": "老周",
             "user_quote": "老周", "negated": True},
        ],
        "status_changes": [
            {"code": "中毒", "kind": "Condition", "item_id": "",
             "quote": "他中了毒"},
        ],
    }, ensure_ascii=False)
    mentions, changes, err = er.parse_world_entity_scan(raw)
    check("parse：text 归一 + 空 text 丢弃",
          err == "" and len(mentions) == 3
          and mentions[0].get("text") == "铜牌",
          f"err={err!r} mentions={mentions!r}")
    check("parse：kind/importance 枚举（非法归 unknown/空）",
          mentions[0].get("kind") == "item"
          and mentions[0].get("importance") == "minor"
          and mentions[1].get("kind") == "unknown"
          and mentions[1].get("importance") == "",
          f"m0={mentions[0]!r} m1={mentions[1]!r}")
    check("parse：既有 mention 字段与 negated 布尔保留",
          mentions[2].get("alias_of") == "老周"
          and mentions[2].get("preferred_name") is True
          and mentions[2].get("slot") == "门口"
          and mentions[2].get("identity_slot") == "掌柜"
          and mentions[2].get("user_alias") == "老周"
          and mentions[2].get("user_quote") == "老周"
          and mentions[2].get("negated") is True,
          f"m2={mentions[2]!r}")
    check("parse：status_changes 字段口径保留（value 缺省 true）",
          len(changes) == 1
          and changes[0].get("code") == "中毒"
          and changes[0].get("kind") == "condition"
          and changes[0].get("value") is True
          and changes[0].get("quote") == "他中了毒",
          str(changes))
    check("parse：结构错误码保留旧口径",
          er.parse_world_entity_scan("not json")[2] == "json_not_found"
          and er.parse_world_entity_scan(json.dumps({"mentions": "x"}))[2]
          == "mentions_not_list",
          str(er.parse_world_entity_scan("not json")))

    narrative = "铜牌背面刻着 K-731。周掌柜是茶馆掌柜。"
    payload = {
        "mentions": [
            {"text": "铜牌", "kind": "item", "importance": "minor"},
            {"text": "周掌柜", "kind": "person", "importance": "minor",
             "negated": True},
        ],
        "status_changes": [
            {"code": "中毒", "kind": "condition", "quote": "他中了毒"},
        ],
    }
    llm = FakeLLM(payload)
    src = er.Source.kp_output(round=2, session="s", quote=narrative)
    res = _extract(llm, json.dumps(payload, ensure_ascii=False), source=src,
                   narrative=narrative)
    props = list(res.proposals or [])
    check("KP 输出 → EventProposal(world.entity)：ok/quote/provenance",
          res.ok and res.json_ok and res.quote_ok and len(props) == 2
          and all(p.type == "world.entity" for p in props)
          and all(p.source is not None
                  and p.source.source_kind == "kp_output"
                  and p.source.authority == "fact_proposal"
                  for p in props)
          and len(llm.calls) == 1,
          f"ok={res.ok} err={res.error} pe={res.parse_error} "
          f"props={[p.to_dict() for p in props]}")
    check("每条 proposal 的 quote 逐字命中 KP 叙事",
          all(er.quote_verbatim(p.quote, narrative) for p in props),
          str([p.quote for p in props]))
    check("negated 映射到 EventProposal.modality=negated",
          props[0].modality == "asserted"
          and props[1].modality == "negated",
          str([p.modality for p in props]))
    check("status_changes 随同一次抽取进入 metadata（不另调 LLM）",
          isinstance(res.metadata.get("status_changes"), list)
          and len(res.metadata.get("status_changes") or []) == 1
          and res.metadata["status_changes"][0].get("quote") == "他中了毒"
          and len(llm.calls) == 1,
          str(res.metadata))


def test_authority_and_default_path() -> None:
    print("\n[2] authority + 默认扫描路径走统一内核")
    raw = json.dumps({"mentions": [
        {"text": "铜牌", "kind": "item", "importance": "minor"}]},
        ensure_ascii=False)
    llm_u = FakeLLM(raw)
    res_u = _extract(llm_u, raw,
                     source=er.Source.user_input(
                         round=1, quote="我拿起铜牌。"),
                     narrative="我拿起铜牌。")
    check("user_input 经 world.entity → authority_denied 且零 LLM 调用",
          not res_u.ok and res_u.error == "authority_denied"
          and not res_u.proposals and len(llm_u.calls) == 0,
          f"ok={res_u.ok} error={res_u.error} calls={len(llm_u.calls)}")
    llm_t = FakeLLM(raw)
    res_t = _extract(llm_t, raw,
                     source=er.Source.tool_result(quote="工具输出：铜牌"),
                     narrative="工具输出：铜牌")
    check("tool_result → source_read_only 且零 LLM 调用",
          not res_t.ok and res_t.error == "source_read_only"
          and len(llm_t.calls) == 0,
          f"error={res_t.error} calls={len(llm_t.calls)}")

    original = er.extract_events
    captured: list[dict] = []

    async def _spy(llm, source, schema, **kwargs):
        captured.append({"source": source, "schema": schema,
                         "context": dict(kwargs.get("context") or {})})
        return await original(llm, source, schema, **kwargs)

    er.extract_events = _spy
    try:
        state = StateStore()
        state.set_round(4)
        narrative = "灯塔守卫站在门口，看着你。"
        scanner = entity_scan.EntityMentionScanner(llm=FakeLLM({
            "mentions": [{"text": "灯塔守卫", "kind": "person",
                          "importance": "minor"}]}))
        report = asyncio.run(scanner.scan(
            narrative, [], round_no=4, player_input="我站在门口。"))
    finally:
        er.extract_events = original
    check("默认 scan 经 extract_route.extract_events（schema=world.entity）",
          len(captured) == 1
          and captured[0].get("schema") == "world.entity",
          str([(c.get("schema"), c.get("source")) for c in captured]))
    src = captured[0].get("source") if captured else None
    check("扫描 source=kp_output / authority=fact_proposal / quote=KP 叙事",
          isinstance(src, er.Source)
          and src.source_kind == "kp_output"
          and src.authority == "fact_proposal"
          and src.quote == narrative
          and (captured[0].get("context") or {}).get("kp_text") == narrative
          and (captured[0].get("context") or {}).get("player_input")
          == "我站在门口。",
          str(src.to_dict() if isinstance(src, er.Source) else src))
    check("默认 scan 返回解析后的 mentions（无 error）",
          not report.get("error")
          and len(report.get("mentions") or []) == 1
          and report["mentions"][0].get("text") == "灯塔守卫",
          str(report.get("mentions")))
    src_text = (ROOT / "coc" / "entity_scan.py").read_text(encoding="utf-8")
    check("entity_scan 默认不再直连 stream_chat；改调 extract_events",
          "stream_chat(" not in src_text
          and "_extract_route.extract_events(" in src_text,
          "direct stream_chat or missing extract_events call")


def test_quote_gates() -> None:
    print("\n[3] quote 校验：schema 显式 quote / status_changes / user_quote")
    narrative = "桌上放着一块铜牌。"
    payload = {
        "mentions": [
            {"text": "铜牌", "kind": "item", "quote": "桌上放着一块铜牌"},
            {"text": "银钥匙", "kind": "item", "quote": "不存在的句子"},
        ],
        "status_changes": [],
    }
    llm = FakeLLM(payload)
    src = er.Source.kp_output(round=1, quote=narrative)
    res = _extract(llm, json.dumps(payload, ensure_ascii=False), source=src,
                   narrative=narrative)
    props = list(res.proposals or [])
    check("显式 quote 非逐字 → 该条不产提案（单条拒绝）",
          res.ok and len(props) == 1
          and props[0].payload.get("text") == "铜牌"
          and props[0].quote == "桌上放着一块铜牌"
          and res.metadata.get("quote_rejected") == 1,
          f"ok={res.ok} props={[p.to_dict() for p in props]} "
          f"meta={res.metadata}")

    state = StateStore()
    state.set_round(3)
    state.create_entity(
        "pc", {"core": {"name": "林远", "hp": 10, "hp_max": 12}},
        source="test", round_no=0)
    bad_status = {"mentions": [], "status_changes": [
        {"code": "右鞋已脱", "kind": "equipment",
         "quote": "他脱掉了左鞋"}]}
    scanner = entity_scan.EntityMentionScanner(llm=FakeLLM(bad_status))
    rep = asyncio.run(scanner.scan_and_apply(
        state, "林远脱下右鞋。", round_no=3, known=[], player_input=""))
    rows = rep.get("status_changes") or []
    check("status_changes quote 非叙事原文 → 程序侧逐条拒绝、不写状态",
          rep["counts"].get("status_change_rejected") == 1
          and rep["counts"].get("status_change_applied") == 0
          and len(rows) == 1
          and rows[0].get("action") == "rejected"
          and rows[0].get("reason") == "quote_not_verbatim"
          and status.list_status(state) == [],
          f"counts={rep.get('counts')} rows={rows!r}")

    state2 = StateStore()
    user_payload = {"mentions": [{
        "text": "周掌柜", "kind": "person", "importance": "minor",
        "user_alias": "老周", "user_quote": "周老板"}]}
    scanner2 = entity_scan.EntityMentionScanner(llm=FakeLLM(user_payload))
    rep2 = asyncio.run(scanner2.scan_and_apply(
        state2, "周掌柜擦着杯子。", round_no=4, known=[],
        player_input="我向老周打听码头的事。"))
    row2 = _row(rep2, "周掌柜")
    check("user_quote 非玩家输入子串 → 不写别名（不抬升为事实）",
          row2.get("action") == "created"
          and rep2.get("aliases") == []
          and row2.get("user_alias_reject_reason")
          == "quote_not_in_player_input",
          f"row={row2!r} aliases={rep2.get('aliases')!r}")


def test_user_input_alone_does_not_extract() -> None:
    print("\n[4] 用户输入单独提到实体 → 不登记事实")
    state = StateStore()
    state.set_round(1)
    scanner = entity_scan.EntityMentionScanner(llm=_NarrativeOnlyLLM())
    rep = asyncio.run(scanner.scan_and_apply(
        state, "你环顾书房，四下一切如常。", round_no=1,
        known=None, player_input="我抓起桌上的铜钥匙塞进外套内袋。",
        bus=None))
    items = [e for e in state.list_entities(only_world=False)
             if e.get("type") == "item"]
    check("玩家原话含物品名、KP 叙事不含 → 零登记、零 created",
          state.find_entity_by_name("铜钥匙") is None
          and items == []
          and not (rep.get("created") or [])
          and rep.get("counts", {}).get("created", 0) == 0,
          f"created={rep.get('created')!r} items={items!r}")
    check("扫描契约仍声明只从【叙事文本】标注",
          "从【叙事文本】里标出所有实体指代" in entity_scan.SCAN_SYSTEM,
          "SCAN_SYSTEM missing narrative-only clause")


def test_existing_semantics_preserved() -> None:
    print("\n[5] 既有 entity_scan 语义不退化（否定/别名/槽位/日志/状态）")
    state = StateStore()
    state.set_round(2)
    state.create_entity(
        "pc", {"core": {"name": "林远", "hp": 10, "hp_max": 12}},
        source="test", round_no=0)
    place_id = state.create_entity(
        "place", {"core": {"name": "书房"}}, source="test", round_no=0)
    entity_scan.set_scene_active(state, place_id, 2)
    npc_id = state.create_entity(
        "npc", {"core": {"name": "老周"}}, source="test", round_no=0)
    narrative = "周叔擦着杯子，是茶馆掌柜。林远中了毒。"
    payload = {
        "mentions": [{
            "text": "周叔", "kind": "person", "importance": "minor",
            "alias_of": "老周", "identity_slot": "茶馆掌柜",
            "slot_evidence": "是茶馆掌柜"}],
        "status_changes": [{
            "code": "中毒", "kind": "condition", "value": True,
            "quote": "林远中了毒"}],
    }
    scanner = entity_scan.EntityMentionScanner(llm=FakeLLM(payload))
    rep = asyncio.run(scanner.scan_and_apply(
        state, narrative, round_no=2, known=[], player_input="", bus=None))
    row = _row(rep, "周叔")
    aliases = [e.get("content") for e in entity_model.list_entries(state, npc_id)
               if e.get("kind") == "alias"]
    log = entity_scan.get_mention_log(state)
    check("别名：alias_of 走程序侧 alias_added，不新建实体",
          row.get("action") == "alias_added"
          and row.get("matched_id") == npc_id
          and "周叔" in aliases
          and rep["counts"].get("llm_alias") == 1
          and all(e.get("name") != "周叔"
                  for e in state.list_entities(only_world=False)),
          f"row={row!r} aliases={aliases!r} counts={rep.get('counts')!r}")
    check("槽位：identity_slot 交程序 bind_slot（slot_bound=1）",
          rep["counts"].get("slot_bound") == 1
          and len(rep.get("slots") or []) == 1
          and rep["slots"][0].get("slot") == "茶馆掌柜"
          and rep["slots"][0].get("entity_id") == npc_id,
          f"slots={rep.get('slots')!r}")
    check("mention_log：旁路记录称呼/逐字 quote/场景",
          len(log) >= 1
          and any(e.get("name") == "周叔"
                  and e.get("scene") == place_id
                  and e.get("quote") in narrative
                  for e in log),
          str(log))
    check("status_changes：程序校验 quote 后写入 PC 状态",
          rep["counts"].get("status_change_applied") == 1
          and status.has_status(state, "中毒", kind="condition") is True,
          f"counts={rep.get('counts')!r}")

    state_n = StateStore()
    neg_payload = {"mentions": [{
        "text": "菜刀", "kind": "item", "importance": "minor",
        "negated": True}]}
    scanner_n = entity_scan.EntityMentionScanner(llm=FakeLLM(neg_payload))
    rep_n = asyncio.run(scanner_n.scan_and_apply(
        state_n, "桌上那不是一把菜刀。", round_no=1, known=[],
        player_input="", bus=None))
    row_n = _row(rep_n, "菜刀")
    check("否定：negated=true 整条跳过、不建实体、不进 mention log",
          rep_n["counts"].get("negated_skipped") == 1
          and rep_n["counts"].get("created") == 0
          and row_n.get("action") == "negated_skipped"
          and state_n.find_entity_by_name("菜刀") is None
          and entity_scan.get_mention_log(state_n) == [],
          f"counts={rep_n.get('counts')!r} row={row_n!r}")


def main() -> int:
    print("entity_scan 统一 world.entity schema：")
    test_schema_fields_enums_and_registration()
    test_authority_and_default_path()
    test_quote_gates()
    test_user_input_alone_does_not_extract()
    test_existing_semantics_preserved()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n统一 schema · {passed}/{total} 通过")
    if passed != total:
        print("失败项：")
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  - {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
