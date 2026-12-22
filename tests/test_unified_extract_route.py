# -*- coding: utf-8 -*-
"""统一提取-路由内核 v0 验收测试。

覆盖
----
1. Source authority 合同：
   · user_input → proposal；kp_output → fact_proposal；
   · tool_result / status_projection → read_only；
   · 调用方不能把用户输入抬成 fact_proposal；
   · 用户输入经 Router 不能造事实（authority_denied）；
   · read_only 永远不能产提案。
2. EventProposal：quote 逐字校验 / provenance / modality / confidence；
3. Router：按事件类型分派；无 handler / validator 拒绝 / 权限拒绝；
4. 统一 Extraction：LLM fork、不写 state、坏 JSON / 非逐字引文 / 超时都不抛；
5. location 作为第一个 schema 真正走统一内核：
   · 轨迹抽取经 Source(kp_output, fact_proposal) → Extraction → EventProposal
     → Router → location handler；
   · 写面仍是 location_verifier.apply_write（不新建写面）；
   · 用户输入只在 P1 触发，不能凭玩家输入造地点事实；
   · 引文非逐字 / 空轨迹 → 不写地点（原门控不降）。

运行：``python -B tests/test_unified_extract_route.py``
不装配引擎、不写存档/日志；状态只用内存 StateStore。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["LOC_INTENT_PIPELINE"] = "1"
os.environ["ENGINE_MOCK"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine import extract_route as er  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from coc import location_verifier as lv  # noqa: E402
from coc import intent_pipeline as ip  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


# ============================================================
# Fake LLM：只走 fork 后的实例；父实例直调直接失败
# ============================================================
class _Child:
    def __init__(self, parent):
        self.parent = parent

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.parent.child_calls.append(
            {"messages": messages, "tools": tools, "kwargs": kwargs})
        if self.parent.delay:
            await asyncio.sleep(self.parent.delay)
        if self.parent.raises is not None:
            raise self.parent.raises
        text = str(self.parent.raw_text or "")
        if text:
            mid = len(text) // 2
            for part in (text[:mid], text[mid:]):
                if part:
                    yield {"type": "delta", "text": part}
        yield {"type": "finish_stop"}


class FakeLLM:
    def __init__(self, raw_text="", *, raises=None, delay=0.0):
        self.raw_text = raw_text
        self.raises = raises
        self.delay = delay
        self.fork_count = 0
        self.child_calls = []
        self.direct_calls = 0

    def fork(self):
        self.fork_count += 1
        return _Child(self)

    async def stream_chat(self, messages, tools=None, **kwargs):
        self.direct_calls += 1
        raise AssertionError("kernel must fork llm; direct stream_chat called")


# ============================================================
# 业务测试 schema：echo（事实型）/ note（提案型）
# ============================================================
TEST_ECHO = "test.echo"
TEST_NOTE = "test.note"


def _echo_messages(context):
    return [{"role": "system", "content": "echo extractor"},
            {"role": "user", "content": str((context or {}).get("text", ""))}]


def _parse_common(raw, source):
    try:
        obj = json.loads(str(raw or "").strip())
    except Exception:      # noqa: BLE001
        return None, "no_json_object"
    if not isinstance(obj, dict):
        return None, "not_object"
    return obj, ""


def _echo_parse(raw, source, context):
    obj, err = _parse_common(raw, source)
    if obj is None:
        return er.SchemaParseResult(json_ok=bool(err != "no_json_object"),
                                    ok=False, error=err)
    quote = str(obj.get("quote") or "")
    ok = er.quote_verbatim(quote, source.quote)
    if not ok:
        return er.SchemaParseResult(json_ok=True, ok=False, quote_ok=False,
                                    error="quote_not_verbatim")
    prop = er.EventProposal(
        type=TEST_ECHO,
        payload={"value": obj.get("value")},
        quote=quote,
        modality=str(obj.get("modality") or "asserted"),
        confidence=obj.get("confidence", 1.0),
        source=source,
    )
    return er.SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                proposals=[prop])


er.register_schema(TEST_ECHO, build_messages=_echo_messages,
                   parse=_echo_parse, requires_fact_authority=True)


def _note_parse(raw, source, context):
    obj, err = _parse_common(raw, source)
    if obj is None:
        return er.SchemaParseResult(json_ok=bool(err != "no_json_object"),
                                    ok=False, error=err)
    quote = str(obj.get("quote") or "")
    if not er.quote_verbatim(quote, source.quote):
        return er.SchemaParseResult(json_ok=True, ok=False, quote_ok=False,
                                    error="quote_not_verbatim")
    prop = er.EventProposal(
        type=TEST_NOTE,
        payload={"value": obj.get("value")},
        quote=quote,
        modality="asserted",
        confidence=0.5,
        source=source,
    )
    return er.SchemaParseResult(json_ok=True, ok=True, quote_ok=True,
                                proposals=[prop])


er.register_schema(TEST_NOTE, build_messages=_echo_messages,
                   parse=_note_parse, requires_fact_authority=False)


# ============================================================
# 1. Source authority
# ============================================================
def test_source_authority() -> None:
    print("-- Source authority --")
    user = er.Source.user_input(
        round=3, session="sess-1", quote="我走向灯塔",
        provenance={"module": "test", "position": "player_input"})
    kp = er.Source.kp_output(
        round=3, session="sess-1", quote="你走向灯塔。",
        provenance={"module": "location_verifier"})
    tool = er.Source.tool_result(round=3, quote="tool output")
    status = er.Source.status_projection(round=3, quote="place=灯塔")

    check("user_input authority=proposal",
          user.authority == er.AUTHORITY_PROPOSAL,
          f"authority={user.authority!r}")
    check("kp_output authority=fact_proposal",
          kp.authority == er.AUTHORITY_FACT_PROPOSAL,
          f"authority={kp.authority!r}")
    check("tool_result authority=read_only",
          tool.authority == er.AUTHORITY_READ_ONLY,
          f"authority={tool.authority!r}")
    check("status_projection authority=read_only",
          status.authority == er.AUTHORITY_READ_ONLY,
          f"authority={status.authority!r}")

    check("Source 合同字段齐全（kind/authority/position/round/session/quote/provenance）",
          user.source_kind == "user_input" and user.position == "player_input"
          and user.round == 3 and user.session == "sess-1"
          and user.quote == "我走向灯塔"
          and user.provenance.get("module") == "test",
          json.dumps(user.to_dict(), ensure_ascii=False))

    elevated = er.Source(source_kind="user_input",
                         authority=er.AUTHORITY_FACT_PROPOSAL,
                         quote="我走向灯塔")
    check("调用方不能把 user_input 抬成 fact_proposal",
          elevated.authority == er.AUTHORITY_PROPOSAL,
          f"authority={elevated.authority!r}")

    check("用户输入不能通过事实 authority 校验",
          er.validate_authority(user, require_fact_authority=True)
          == (False, "authority_denied"),
          str(er.validate_authority(user, require_fact_authority=True)))
    check("工具结果/状态投影永远不能产提案",
          er.validate_authority(tool) == (False, "source_read_only")
          and er.validate_authority(status) == (False, "source_read_only"),
          f"{er.validate_authority(tool)} {er.validate_authority(status)}")


# ============================================================
# 2. EventProposal：quote / provenance / modality
# ============================================================
def test_event_proposal() -> None:
    print("-- EventProposal quote/provenance/modality --")
    text = "你沿着街巷快步走向灯塔，海风迎面吹来。"
    src = er.Source.kp_output(round=7, session="s9", quote=text,
                              provenance={"module": "location_verifier",
                                          "schema": "location.trajectory",
                                          "round": 7})
    good = er.EventProposal(
        type="location.trajectory",
        payload={"from": "码头", "to": "灯塔", "arrived": True,
                 "container": None, "quote": "你沿着街巷快步走向灯塔"},
        quote="你沿着街巷快步走向灯塔",
        modality="asserted",
        confidence=0.8,
        source=src,
    )
    ok, why = er.validate_proposal(good, require_fact_authority=True)
    check("合法 EventProposal 通过校验", ok and why == "", why)
    check("EventProposal 字段：type/payload/quote/modality/confidence/source",
          good.type == "location.trajectory"
          and good.payload.get("to") == "灯塔"
          and good.quote == "你沿着街巷快步走向灯塔"
          and good.modality == "asserted"
          and good.confidence == 0.8
          and good.source is src,
          json.dumps(good.to_dict(), ensure_ascii=False))
    check("provenance 可追溯（source.provenance / proposal.provenance）",
          good.provenance.get("module") == "location_verifier"
          and good.source.provenance == good.provenance
          and good.to_dict()["provenance"].get("schema")
          == "location.trajectory",
          json.dumps(good.provenance, ensure_ascii=False))

    bad_quote = er.EventProposal(
        type="location.trajectory", payload={}, quote="你飞到了灯塔",
        modality="asserted", confidence=0.8, source=src)
    check("引文非逐字 → quote_not_verbatim",
          er.validate_proposal(bad_quote) == (False, "quote_not_verbatim"),
          str(er.validate_proposal(bad_quote)))

    no_quote = er.EventProposal(
        type="location.trajectory", payload={}, quote="",
        modality="asserted", confidence=0.8, source=src)
    check("缺引文 → quote_missing",
          er.validate_proposal(no_quote) == (False, "quote_missing"),
          str(er.validate_proposal(no_quote)))

    bad_mod = er.EventProposal(
        type="location.trajectory", payload={}, quote="你沿着街巷快步走向灯塔",
        modality="wishful", confidence=0.8, source=src)
    check("非法 modality 被拒",
          er.validate_proposal(bad_mod) == (False, "modality_invalid"),
          str(er.validate_proposal(bad_mod)))

    bad_conf = er.EventProposal(
        type="location.trajectory", payload={}, quote="你沿着街巷快步走向灯塔",
        modality="asserted", confidence=1.5, source=src)
    check("非法 confidence 被拒",
          er.validate_proposal(bad_conf) == (False, "confidence_invalid"),
          str(er.validate_proposal(bad_conf)))

    hypo = er.EventProposal(
        type="location.trajectory", payload={}, quote="你沿着街巷快步走向灯塔",
        modality="hypothetical", confidence=0.5, source=src)
    ok_h, _ = er.validate_proposal(hypo, require_fact_authority=True)
    check("modality 可携带（hypothetical 原样保留）",
          ok_h and hypo.modality == "hypothetical",
          f"ok={ok_h} modality={hypo.modality!r}")

    user_src = er.Source.user_input(quote="我走向灯塔")
    user_fact = er.EventProposal(
        type="location.trajectory", payload={"to": "灯塔"},
        quote="我走向灯塔", modality="asserted", confidence=1.0,
        source=user_src)
    check("用户输入不能造事实（authority_denied）",
          er.validate_proposal(user_fact, require_fact_authority=True)
          == (False, "authority_denied"),
          str(er.validate_proposal(user_fact, require_fact_authority=True)))
    check("read_only 来源不能产提案",
          er.validate_proposal(er.EventProposal(
              type="x", payload={}, quote="tool output",
              source=er.Source.tool_result(quote="tool output")))
          == (False, "source_read_only"),
          str(er.validate_proposal(er.EventProposal(
              type="x", payload={}, quote="tool output",
              source=er.Source.tool_result(quote="tool output")))))


# ============================================================
# 3. Router
# ============================================================
def test_router() -> None:
    print("-- Router 注册表 / 按类型分派 --")
    calls: list[tuple] = []
    router = er.Router()
    router.register("a", lambda p, **k: calls.append(("a", p.payload)) or "ok-a")
    router.register("b", lambda p, **k: calls.append(("b", p.payload)) or "ok-b")
    router.register("v", lambda p, **k: calls.append(("v", p.payload)) or "ok-v",
                    validator=lambda p, **k: (False, "validator_said_no"))

    src = er.Source.kp_output(quote="你到达灯塔")
    pa = er.EventProposal(type="a", payload={"x": 1}, quote="到达灯塔",
                          modality="asserted", confidence=0.9, source=src)
    pb = er.EventProposal(type="b", payload={"y": 2}, quote="到达灯塔",
                          modality="asserted", confidence=0.9, source=src)
    ra = router.dispatch(pa)
    rb = router.dispatch(pb)
    check("Router 按 type 分派到 a", ra.ok and ra.result == "ok-a"
          and ra.event_type == "a", str(ra.to_dict()))
    check("Router 按 type 分派到 b", rb.ok and rb.result == "ok-b"
          and rb.event_type == "b", str(rb.to_dict()))
    check("Router 注册表可见（a/b/v）",
          router.event_types() == ["a", "b", "v"],
          str(router.event_types()))

    unknown = er.EventProposal(type="nope", payload={}, quote="到达灯塔",
                               modality="asserted", confidence=0.9, source=src)
    ru = router.dispatch(unknown)
    check("未注册事件类型 → no_handler",
          not ru.ok and ru.reason == "no_handler", str(ru.to_dict()))

    pv = er.EventProposal(type="v", payload={}, quote="到达灯塔",
                          modality="asserted", confidence=0.9, source=src)
    rv = router.dispatch(pv)
    check("validator 拒绝 → 不调用 handler",
          not rv.ok and rv.reason == "validator_said_no"
          and not any(c[0] == "v" for c in calls),
          str(rv.to_dict()))

    p_user = er.EventProposal(type="a", payload={"x": 1}, quote="我走向灯塔",
                              modality="asserted", confidence=0.9,
                              source=er.Source.user_input(quote="我走向灯塔"))
    before = list(calls)
    ru2 = router.dispatch(p_user)
    check("用户输入经 Router 不能造事实（不调用 handler）",
          not ru2.ok and ru2.reason == "authority_denied"
          and calls == before, str(ru2.to_dict()))

    p_read = er.EventProposal(type="a", payload={}, quote="tool output",
                              modality="asserted", confidence=0.9,
                              source=er.Source.tool_result(quote="tool output"))
    rr = router.dispatch(p_read)
    check("read_only 来源经 Router 被拒",
          not rr.ok and rr.reason == "source_read_only", str(rr.to_dict()))

    p_badq = er.EventProposal(type="a", payload={}, quote="你飞到了灯塔",
                              modality="asserted", confidence=0.9, source=src)
    rq = router.dispatch(p_badq)
    check("Router 统一引文校验：非逐字 → quote_not_verbatim",
          not rq.ok and rq.reason == "quote_not_verbatim", str(rq.to_dict()))


# ============================================================
# 4. 统一 Extraction
# ============================================================
def test_extraction() -> None:
    print("-- 统一 Extraction（LLM fork；不写 state）--")
    text = "你沿着街巷快步走向灯塔。"
    src = er.Source.kp_output(round=2, session="s", quote=text,
                              provenance={"module": "test", "trace": "t1"})
    raw = json.dumps({"value": 42, "quote": "你沿着街巷快步走向灯塔",
                      "modality": "asserted", "confidence": 0.7},
                     ensure_ascii=False)
    llm = FakeLLM(raw)
    res = asyncio.run(er.extract_events(
        llm, src, TEST_ECHO, context={"text": text}))
    check("统一 Extraction：一次 LLM call 走 fork 子实例",
          res.ok and res.json_ok and res.quote_ok and len(res.proposals) == 1
          and llm.fork_count == 1 and llm.direct_calls == 0
          and len(llm.child_calls) == 1,
          f"ok={res.ok} fork={llm.fork_count} direct={llm.direct_calls} "
          f"child={len(llm.child_calls)} err={res.error} {res.parse_error}")
    prop = res.proposals[0] if res.proposals else None
    check("提取结果转 EventProposal（字段/source/provenance）",
          prop is not None and prop.type == TEST_ECHO
          and prop.payload.get("value") == 42
          and prop.quote == "你沿着街巷快步走向灯塔"
          and prop.modality == "asserted" and prop.confidence == 0.7
          and prop.source is src
          and prop.provenance.get("trace") == "t1",
          str(prop.to_dict() if prop else None))

    # fork 的客户端收到消息（schema 组装）
    sent = llm.child_calls[0]["messages"] if llm.child_calls else []
    check("Extraction 把 schema 消息交给 fork 子实例",
          len(sent) >= 2 and "echo extractor" in str(sent[0].get("content")),
          str(sent)[:200])

    # 用户输入：事实 schema 拒绝；提案 schema 允许
    llm_user = FakeLLM(json.dumps(
        {"value": 1, "quote": "我走向灯塔", "modality": "asserted",
         "confidence": 0.5}, ensure_ascii=False))
    user_src = er.Source.user_input(quote="我走向灯塔。")
    res_user = asyncio.run(er.extract_events(
        llm_user, user_src, TEST_ECHO, context={"text": "我走向灯塔。"}))
    check("用户输入经事实 schema → authority_denied（不调 LLM）",
          not res_user.ok and res_user.error == "authority_denied"
          and llm_user.fork_count == 0 and not res_user.proposals,
          f"error={res_user.error} fork={llm_user.fork_count}")

    res_note = asyncio.run(er.extract_events(
        llm_user, user_src, TEST_NOTE, context={"text": "我走向灯塔。"}))
    check("用户输入经提案 schema → 只产 proposal（非事实）",
          res_note.ok and len(res_note.proposals) == 1
          and res_note.proposals[0].source.authority
          == er.AUTHORITY_PROPOSAL
          and not res_note.proposals[0].source.is_fact_authority,
          f"ok={res_note.ok} err={res_note.error} "
          f"{res_note.parse_error}")

    res_read = asyncio.run(er.extract_events(
        FakeLLM(raw), er.Source.tool_result(quote=text),
        TEST_ECHO, context={"text": text}))
    check("read_only 来源 → source_read_only",
          not res_read.ok and res_read.error == "source_read_only",
          f"error={res_read.error}")

    # 坏 JSON
    res_bad = asyncio.run(er.extract_events(
        FakeLLM("not json"), src, TEST_ECHO, context={"text": text}))
    check("坏 JSON → ok=False / parse_error，不抛",
          not res_bad.ok and res_bad.parse_error == "no_json_object"
          and not res_bad.proposals, f"{res_bad.parse_error}")

    # 非逐字引文
    raw_badq = json.dumps({"value": 1, "quote": "你飞到了灯塔",
                           "modality": "asserted", "confidence": 0.5},
                          ensure_ascii=False)
    res_badq = asyncio.run(er.extract_events(
        FakeLLM(raw_badq), src, TEST_ECHO, context={"text": text}))
    check("非逐字引文 → quote_not_verbatim，不产提案",
          not res_badq.ok and res_badq.parse_error == "quote_not_verbatim"
          and not res_badq.proposals,
          f"parse_error={res_badq.parse_error}")

    # LLM 异常 / 超时
    res_err = asyncio.run(er.extract_events(
        FakeLLM(raises=RuntimeError("boom")), src, TEST_ECHO,
        context={"text": text}))
    check("LLM 异常 → error 落盘、不抛",
          not res_err.ok and res_err.error.startswith("llm_exception:"),
          res_err.error)
    res_to = asyncio.run(er.extract_events(
        FakeLLM(raw, delay=0.2), src, TEST_ECHO, context={"text": text},
        timeout=0.01))
    check("LLM 超时 → error=timeout、不抛",
          not res_to.ok and res_to.error == "timeout", res_to.error)

    # Extraction 类入口
    res_cls = asyncio.run(er.Extraction(llm=FakeLLM(raw)).run(
        src, TEST_ECHO, context={"text": text}))
    check("Extraction 类入口同样走统一提取",
          res_cls.ok and len(res_cls.proposals) == 1,
          f"ok={res_cls.ok} err={res_cls.error} {res_cls.parse_error}")

    # 静态边界：内核不写 state
    src_text = (ROOT / "engine" / "extract_route.py").read_text(
        encoding="utf-8")
    check("内核不写 state（无 set_data/create_entity/update_entity/clear_data）",
          all(tok not in src_text for tok in
              ("set_data(", "create_entity(", "update_entity(", "clear_data(",
               "write_foundation(")),
          "extract_route.py contains state write token")


# ============================================================
# 5. location 作为第一个 schema 接入统一内核
# ============================================================
def _make_state(place: str = "码头") -> StateStore:
    state = StateStore()
    state.register_type("clock")
    state.set_data("clock", "now", {"place": place})
    return state


NARRATIVE = "你沿着街巷快步走向灯塔，海风迎面吹来。"
QUOTE = "你沿着街巷快步走向灯塔"
TRAJ_JSON = json.dumps({
    "trajectory": {
        "from": "码头",
        "to": "灯塔",
        "arrived": True,
        "container": None,
        "quote": QUOTE,
    }
}, ensure_ascii=False)


def _run_location(*, llm, kp_text=NARRATIVE, player_input="我走向灯塔。",
                  write=False, place="码头"):
    state = _make_state(place)
    return asyncio.run(lv.run_verifier(
        state, 1, player_input=player_input, kp_text=kp_text, llm=llm,
        write=write, save=False))


def test_location_schema() -> None:
    print("-- location 接入统一内核 --")
    check("location.trajectory schema 已注册",
          lv.LOCATION_EVENT_TYPE == "location.trajectory"
          and er.resolve_schema(lv.LOCATION_EVENT_TYPE) is not None
          and er.default_router().has(lv.LOCATION_EVENT_TYPE),
          f"schema={er.resolve_schema(lv.LOCATION_EVENT_TYPE)} "
          f"types={er.default_router().event_types()}")

    llm = FakeLLM(TRAJ_JSON)
    report = _run_location(llm=llm, write=False)
    src = report.get("source") if isinstance(report.get("source"), dict) else {}
    check("location 抽取来源 = KP 输出（authority=fact_proposal）",
          src.get("source_kind") == "kp_output"
          and src.get("authority") == "fact_proposal"
          and src.get("position") == "kp_narrative"
          and int(src.get("round") or 0) == 1
          and src.get("quote") == NARRATIVE,
          json.dumps(src, ensure_ascii=False)[:320])
    prov = src.get("provenance") if isinstance(src.get("provenance"), dict) else {}
    check("location Source 带 provenance（module/schema/pipeline）",
          prov.get("module") == "location_verifier"
          and prov.get("schema") == "location.trajectory"
          and prov.get("pipeline") == "intent_pipeline",
          json.dumps(prov, ensure_ascii=False)[:320])

    ext = report.get("extraction") if isinstance(report.get("extraction"), dict) else {}
    check("location 轨迹抽取走统一内核（extraction.kernel=engine.extract_route）",
          ext.get("kernel") == "engine.extract_route"
          and ext.get("event_type") == "location.trajectory"
          and ext.get("source_kind") == "kp_output"
          and ext.get("authority") == "fact_proposal"
          and ext.get("proposals") == 1
          and ext.get("llm_calls") == 1,
          json.dumps(ext, ensure_ascii=False)[:320])
    check("LLM 由内核 fork 调用，location 不再直调 LLM",
          llm.fork_count == 1 and llm.direct_calls == 0
          and len(llm.child_calls) == 1,
          f"fork={llm.fork_count} direct={llm.direct_calls} "
          f"child={len(llm.child_calls)}")
    sent = llm.child_calls[0]["messages"] if llm.child_calls else []
    blob = "\n".join(str(m.get("content") or "") for m in sent)
    check("location 轨迹 schema 提示词保持（叙事事实抽取器）",
          "叙事事实抽取器" in blob and NARRATIVE in blob,
          blob[:160])

    prop = report.get("event_proposal") if isinstance(
        report.get("event_proposal"), dict) else {}
    psrc = prop.get("source") if isinstance(prop.get("source"), dict) else {}
    check("location 产出 EventProposal（type/quote/modality/source）",
          prop.get("type") == "location.trajectory"
          and prop.get("quote") == QUOTE
          and prop.get("modality") == "asserted"
          and isinstance(prop.get("payload"), dict)
          and prop.get("payload", {}).get("to") == "灯塔"
          and psrc.get("authority") == "fact_proposal"
          and (prop.get("provenance") or {}).get("module")
          == "location_verifier",
          json.dumps(prop, ensure_ascii=False)[:360])

    route = report.get("route") if isinstance(report.get("route"), dict) else {}
    check("location 事件经统一 Router 分派（location.trajectory）",
          route.get("ok") is True
          and route.get("event_type") == "location.trajectory",
          json.dumps(route, ensure_ascii=False))
    gate = report.get("gate") if isinstance(report.get("gate"), dict) else {}
    check("原 would_write 门控保持（轨迹有 to+arrived → would_write=True）",
          gate.get("would_write") is True
          and gate.get("destination") == "灯塔",
          json.dumps(gate, ensure_ascii=False)[:260])
    check("write=False 时不写：write_arm=False → write_arm_off",
          report.get("write_arm") is False
          and (report.get("write") or {}).get("reason") == "write_arm_off"
          and (report.get("write") or {}).get("applied") is False,
          json.dumps(report.get("write"), ensure_ascii=False))

    # 写面仍是 location_verifier.apply_write（用记录替身证明 handler 调它）
    orig_apply = lv.apply_write
    calls: list[dict] = []

    def _fake_apply(state, round_no, report, **kwargs):
        calls.append({"state": state, "round_no": round_no,
                      "report": report, "kwargs": kwargs})
        return {"applied": True, "written": True, "reason": "updated",
                "source": "location_verifier",
                "to": (report.get("gate") or {}).get("destination"),
                "to_id": "place_lighthouse", "clock_before": "码头",
                "clock_after": "灯塔", "idempotent": False}

    try:
        lv.apply_write = _fake_apply
        report_w = _run_location(llm=FakeLLM(TRAJ_JSON), write=True)
    finally:
        lv.apply_write = orig_apply

    check("写面仍是 location_verifier.apply_write（Router handler 调既有写面）",
          len(calls) == 1
          and int(calls[0]["round_no"]) == 1
          and (calls[0]["report"].get("event_proposal") or {}).get("type")
          == "location.trajectory"
          and calls[0]["kwargs"].get("kp_text") == NARRATIVE,
          f"calls={len(calls)}")
    check("写入报告来自 location_verifier（source=location_verifier）",
          (report_w.get("write") or {}).get("applied") is True
          and (report_w.get("write") or {}).get("source")
          == "location_verifier"
          and (report_w.get("write") or {}).get("to") == "灯塔",
          json.dumps(report_w.get("write"), ensure_ascii=False)[:300])
    check("写轮 route 仍为统一 Router 分派",
          (report_w.get("route") or {}).get("ok") is True
          and (report_w.get("route") or {}).get("event_type")
          == "location.trajectory",
          json.dumps(report_w.get("route"), ensure_ascii=False))

    # 用户输入不能造事实：玩家说“走向灯塔”但 KP 没写 → 引文/叙事不支撑 → 不写
    user_only = "我走向灯塔。"
    kp_no_move = "雨还在下，你站在门口。"
    bad_traj = json.dumps({
        "trajectory": {
            "from": "码头", "to": "灯塔", "arrived": True,
            "container": None, "quote": "我走向灯塔",
        }
    }, ensure_ascii=False)
    llm_user = FakeLLM(bad_traj)
    report_u = _run_location(llm=llm_user, kp_text=kp_no_move,
                             player_input=user_only, write=True)
    check("用户输入不能造事实：引文不在 KP → quote_not_verbatim、无提案",
          report_u.get("quote_ok") is False
          and report_u.get("trajectory") is None
          and "event_proposal" not in report_u
          and (report_u.get("parse_error") == "quote_not_verbatim"),
          f"quote_ok={report_u.get('quote_ok')} "
          f"parse_error={report_u.get('parse_error')} "
          f"traj={report_u.get('trajectory')}")
    check("用户输入不能造事实：无提案 → 不路由、不写地点",
          "route" not in report_u
          and (report_u.get("gate") or {}).get("would_write") is False
          and (report_u.get("write") or {}).get("applied") is False
          and (report_u.get("write") or {}).get("reason") != "updated",
          json.dumps(report_u.get("write"), ensure_ascii=False))

    # 直接构造 user_input 的 location 提案经 Router → authority_denied
    p_user = er.EventProposal(
        type="location.trajectory",
        payload={"from": "码头", "to": "灯塔", "arrived": True,
                 "container": None, "quote": "我走向灯塔"},
        quote="我走向灯塔", modality="asserted", confidence=0.5,
        source=er.Source.user_input(quote=user_only))
    r_user = er.default_router().dispatch(p_user)
    check("location.trajectory 不接受 user_input 事实提案（authority_denied）",
          not r_user.ok and r_user.reason == "authority_denied",
          r_user.to_dict())


def main() -> int:
    print("统一提取-路由内核 v0 验收：")
    test_source_authority()
    test_event_proposal()
    test_router()
    test_extraction()
    test_location_schema()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
