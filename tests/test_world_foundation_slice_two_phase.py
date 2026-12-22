# -*- coding: utf-8 -*-
"""slice 切片工具两阶段迁移：gen__set_slice_mode（world_foundation_slice）验收
===============================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
S01 开关 0 / 无 builder：旧直接路径逐字兼容（直接落 slice.current + event、
    note/scope 语义保留、scope 缺省与 20 字截断保留）；开关 1 无作用域仍走旧路径；
S02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
S03 开关 1：S6 提交落 slice.current + event（StateStore 公开写口、回执、writer/证据）；
S04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
S05 开关 1：读己写（同作用域后续读取可见前序提案；后写覆盖；轮次取 scope.round_no）；
S06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
S07 开关 1：owner 审计（提交写入记在 world_foundation_slice 名下）；
S08 静态断言：只迁移该工具；query / on_player_input / on_round_end 不改；
    schema 不扩充；清单登记；无私有写口；
S09 query 只读不变：开关 1 有作用域时仍读基线、不产提案、不写状态。

运行：``python -X utf8 -B tests/test_world_foundation_slice_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观校验与原子提交，不判叙事、不改正文；
· 剃刀 / 唯一写口：复用 ProposalBuilder 与 StateStore 公开写口，不新增写口/通用层；
· 盲 AI：工具名/参数 schema/结果形状不变，不引入提案/回执等内部词。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.world_foundation_slice import WorldFoundationSlice, _MODE_NOTES  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__set_slice_mode"
QUERY_NAME = "gen__query_foundation"
MODULE_NAME = "world_foundation_slice"
NOTE_INDEPENDENT = (_MODE_NOTES["完全独立"]
                    + "写入规则：本模式下玩家的新行为写入地基是新增，不是污染。")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 320) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


@contextmanager
def env_switch(value: str | None):
    old = os.environ.get("TOOL_TWO_PHASE_ENABLED")
    if value is None:
        os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
    else:
        os.environ["TOOL_TWO_PHASE_ENABLED"] = str(value)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
        else:
            os.environ["TOOL_TWO_PHASE_ENABLED"] = old


class FakeBus:
    """最小总线：只提供 handler 用到的门禁与 trace（不装配完整模块系统）。"""

    round_no = 1
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []

    def is_enabled(self, module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **_kwargs) -> None:
        return None


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store() -> StateStore:
    store = StateStore()
    store.set_round(1)
    return store


def build_gateway(store: StateStore):
    gateway = ToolGateway()
    module = WorldFoundationSlice()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "slice-test", 0)
    module.on_register(ctx)
    return gateway, module, bus, ctx


def execute_tool(gateway: ToolGateway, tool_name: str, args: dict,
                 text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：handler 内写入归工具 owner。
            with state_access.writer_scope(gateway.writer_of(tool_name)):
                return await gateway.execute(tool_name, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def execute(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    return execute_tool(gateway, TOOL_NAME, args, text=text)


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-slice", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def event_of(store: StateStore, index: int = 0) -> dict:
    events = store.get_events()
    return events[index] if len(events) > index else {}


# ============================================================
# S01 开关 0 旧路径 + 无 builder 旧路径 + note/scope 语义
# ============================================================
def test_s01_switch_zero_old_path() -> None:
    print("-- S01 开关 0 / 无 builder：旧直接路径与 note/scope 语义 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"mode": "完全独立", "scope": "本场景"},
                      text="图书馆的钟慢了五分钟。")
        after = snap(store)
        cur = store.get_data("slice", "current") or {}
        check("S01 开关 0：旧路径直接落 slice.current",
              before != after
              and res == {"mode": "完全独立", "scope": "本场景",
                          "note": NOTE_INDEPENDENT}
              and cur == {"mode": "完全独立", "scope": "本场景", "round": 1},
              brief({"res": res, "cur": cur}))
        ev = event_of(store)
        check("S01 开关 0：event 字段不变（actor/target/action/detail/round）",
              ev.get("actor") == "地基切片"
              and ev.get("target") == "AI"
              and ev.get("action") == "模式切换"
              and ev.get("detail") == "完全独立（本场景）"
              and ev.get("round") == 1,
              brief(ev))
        check("S01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("S01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # scope 缺省 = 全局；note 语义保留
        res2 = execute(gateway, {"mode": "详细提取"}, text="窗外雨声不停。")
        cur2 = store.get_data("slice", "current") or {}
        check("S01 旧路径：scope 缺省全局、round 取状态库、note 不变",
              res2 == {"mode": "详细提取", "scope": "全局",
                       "note": _MODE_NOTES["详细提取"]}
              and cur2 == {"mode": "详细提取", "scope": "全局", "round": 1}
              and event_of(store, 1).get("detail") == "详细提取（全局）",
              brief({"r2": res2, "cur2": cur2}))

        # 20 字截断保留
        long_scope = "一二三四五六七八九十" * 3
        res3 = execute(gateway, {"mode": "混合", "scope": long_scope},
                       text="灯火在雾里摇晃。")
        cur3 = store.get_data("slice", "current") or {}
        check("S01 旧路径：scope 截断到 20 字、note 语义保留",
              res3.get("scope") == long_scope[:20]
              and res3.get("note") == _MODE_NOTES["混合"]
              and cur3 == {"mode": "混合", "scope": long_scope[:20], "round": 1},
              brief({"r3": res3, "cur3": cur3}))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5 = make_store()
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        before5 = snap(store5)
        res5 = execute(gateway5, {"mode": "完全独立"}, text="潮水漫过石阶。")
        cur5 = store5.get_data("slice", "current") or {}
        check("S01 开关 1 无作用域（无 builder）：旧路径直接写 slice/event",
              before5 != snap(store5)
              and res5.get("mode") == "完全独立" and res5.get("scope") == "全局"
              and cur5 == {"mode": "完全独立", "scope": "全局", "round": 1}
              and event_of(store5).get("detail") == "完全独立（全局）"
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief({"res": res5, "cur": cur5}))


# ============================================================
# S02/S03 开关 1 提案不落盘 + 提交 slice/event
# ============================================================
def test_s02_s03_proposal_and_commit() -> None:
    print("-- S02/S03 开关 1：提案不落盘 / 提交 slice + event --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "雨夜里的钟声比往常慢了半拍。"
        before = snap(store)
        res = execute(gateway, {"mode": "完全独立", "scope": "本场景"}, text=draft)
        after = snap(store)
        check("S02 提案期不落盘（StateStore 快照不变）",
              before == after
              and res == {"mode": "完全独立", "scope": "本场景",
                          "note": NOTE_INDEPENDENT},
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("S02 slice / event_log 均未落已提交状态",
              store.get_data("slice", "current") is None
              and store.get_events() == [],
              brief({"slice": store.get_data("slice", "current"),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        check("S02 提案进入作用域，ops=set_data → append_event",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "append_event"]
              and prop.ops[0].get("type") == "slice"
              and prop.ops[0].get("key") == "current"
              and prop.ops[0].get("value") == {"mode": "完全独立",
                                               "scope": "本场景", "round": 1}
              and prop.ops[1].get("actor") == "地基切片"
              and prop.ops[1].get("target") == "AI"
              and prop.ops[1].get("action") == "模式切换"
              and prop.ops[1].get("detail") == "完全独立（本场景）"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("S02 提案证据绑定当前草稿 + system_record",
              prop is not None
              and sorted(a.kind for a in evid) == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft
                      and a.status == "active" for a in evid)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop.intent_id
                      and a.status == "active" for a in evid),
              brief([a.public() for a in evid]))

        report = gateway.commit_proposals(state=store, final_text=draft)
        receipt = report.committed[0] if report and report.committed else None
        check("S03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        cur = store.get_data("slice", "current") or {}
        check("S03 提交落 slice.current（字段齐全）",
              cur == {"mode": "完全独立", "scope": "本场景", "round": 1},
              brief(cur))
        check("S03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "地基切片"
              and event_of(store).get("target") == "AI"
              and event_of(store).get("action") == "模式切换"
              and event_of(store).get("detail") == "完全独立（本场景）"
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("S03 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "append_event"]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("S03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：参数保持原字段，无 evidence/system_record
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("S03 工具 schema 不扩充（原 2 参数，无 evidence/system_record）",
              names == ["mode", "scope"]
              and (params or {}).get("required") == ["mode"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# S04 回滚不落盘
# ============================================================
def test_s04_rollback() -> None:
    print("-- S04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "钟楼的影子被路灯拉得很长。"
        before = snap(store)
        execute(gateway, {"mode": "详细提取"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("S04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("slice", "current") is None
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("S04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 slice/events
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "灯下的尘埃缓慢落下。"
        execute(gateway2, {"mode": "混合"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("S04 前置：提交后 slice/events 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and (store2.get_data("slice", "current") or {}).get("mode") == "混合"
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("S04 提交后 restore 回滚：slice/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# S05 读己写（同作用域覆盖 + 轮次取 scope.round_no）
# ============================================================
def test_s05_read_own_write() -> None:
    print("-- S05 开关 1：同作用域读己写 / 后写覆盖 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "走廊尽头的门开着一条缝。"
        before = snap(store)
        r1 = execute(gateway, {"mode": "详细提取"}, text=draft)
        probe = tool_proposal.ProposalBuilder(scope, tool="probe__later",
                                              writer="probe")
        seen1 = probe.get_data("slice", "current")
        r2 = execute(gateway, {"mode": "混合", "scope": "本场景"}, text=draft)
        seen2 = probe.get_data("slice", "current")
        check("S05 同作用域后续读取看到前序提案（读己写）",
              r1.get("mode") == "详细提取"
              and seen1 == {"mode": "详细提取", "scope": "全局", "round": 1}
              and r2.get("mode") == "混合"
              and seen2 == {"mode": "混合", "scope": "本场景", "round": 1}
              and len(scope.proposals) == 2,
              brief({"seen1": seen1, "seen2": seen2, "r2": r2}))
        check("S05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("slice", "current") is None
              and store.get_events() == [])
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("S05 提交后按序落盘（后写覆盖 current、两条 event 保留）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and store.get_data("slice", "current")
              == {"mode": "混合", "scope": "本场景", "round": 1}
              and len(store.get_events()) == 2
              and [e.get("detail") for e in store.get_events()]
              == ["详细提取（全局）", "混合（本场景）"],
              brief({"cur": store.get_data("slice", "current"),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))

        # 轮次取 builder.scope.round_no（不是状态库 get_round）
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3, round_no=5)
        execute(gateway3, {"mode": "详细提取"}, text=draft)
        prop3 = scope3.proposals[0] if scope3.proposals else None
        val3 = (prop3.ops[0].get("value") or {}) if prop3 and prop3.ops else {}
        check("S05 提案轮次取 builder.scope.round_no（非 store.get_round）",
              prop3 is not None and val3.get("round") == 5
              and store3.get_round() == 1
              and (store3.get_data("slice", "current") is None),
              brief({"val": val3, "store_round": store3.get_round()}))


# ============================================================
# S06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_s06_system_record_evidence() -> None:
    print("-- S06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"mode": "完全独立"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("S06 草稿为空时提案证据仅有 system_record",
              res.get("mode") == "完全独立"
              and prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_tool == TOOL_NAME
              and evid[0].record_id == prop.intent_id
              and bool(prop.intent_id)
              and evid[0].record_id == intent_row.get("intent_id")
              and evid[0].quote == "" and evid[0].status == "active",
              brief({"res": res,
                     "evidence": [a.public() for a in evid],
                     "intent": intent_row}))
        rep = gateway.commit_proposals(
            state=store, final_text="潮水退去后，钟楼底下露出一道门。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("S06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and (store.get_data("slice", "current") or {}).get("mode") == "完全独立",
              brief({"report": rep.public() if rep else None,
                     "slice": store.get_data("slice", "current")}))
        check("S06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "海雾漫上石阶，有人在雾里低声交谈。"
        execute(gateway2, {"mode": "详细提取"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("S06 草稿非空：叙事引文 + system_record 混合证据",
              prop2 is not None
              and sorted(a.kind for a in evid2)
              == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft2
                      and a.status == "active" for a in evid2)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop2.intent_id
                      and a.status == "active" for a in evid2),
              brief([a.public() for a in evid2]))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("S06 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "潮水退去后，礁石上多了一行刻痕。"
        execute(gateway3, {"mode": "混合"}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("S06 终稿改写：system_record 仍有效、叙事锚点标 stale",
              rep3 is not None and rep3.rolled_back is False
              and len(rep3.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev3)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev3)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors3),
              brief({"receipt_ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# S07 owner 审计
# ============================================================
def test_s07_owner_audit() -> None:
    print("-- S07 开关 1：owner 审计记在 world_foundation_slice 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            gateway, module, _bus, _ctx = build_gateway(store)
            state_access.register_module_writes(module.name, module.writes)
            scope = open_scope(gateway, store)
            draft = "钟摆在午夜停了一下。"
            execute(gateway, {"mode": "混合", "scope": "本场景"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs if r.get("state_type") == "slice"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("S07 工具归属仍是 world_foundation_slice（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("S07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("S07 set_data 审计记在 world_foundation_slice 名下",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("S07 append_event 审计记在 world_foundation_slice 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("S07 提交后 slice.current 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and (store.get_data("slice", "current") or {}).get("mode") == "混合",
                  brief(store.get_data("slice", "current")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# S08 静态断言
# ============================================================
def test_s08_static_assertions() -> None:
    print("-- S08 静态断言：只迁移这一支 / query 不改 / schema 不改 / 无私有写口 --")
    source = (ROOT / "coc" / "world_foundation_slice.py").read_text(encoding="utf-8")
    handler = source.split("def set_mode(args: dict) -> dict:", 1)[1].split(
        "def query(args: dict) -> dict:", 1)[0]
    builder_block = handler.split("if builder is not None:", 1)[1].split(
        '"round": ctx.state.get_round()', 1)[0]
    query_block = source.split("def query(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_player_input = source.split("def on_player_input", 1)[1]
    schema_block = source.split('name="gen__set_slice_mode",', 1)[1].split(
        "handler=set_mode,", 1)[0]

    check("S08 gen__set_slice_mode 以 write_mode=\"proposal\" 注册",
          'write_mode="proposal"' in source
          and "handler=set_mode," in source)
    check("S08 handler 有 builder 分支（set_data/append_event 只经 builder）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and 'builder.set_data("slice", "current", cur)' in handler
          and "builder.append_event(" in handler
          and '"地基切片", "AI", "模式切换",' in handler
          and "ctx.state" not in builder_block,
          brief(builder_block[:320]))
    check("S08 builder 分支轮次取 builder.scope.round_no",
          "round\": builder.scope.round_no" in handler)
    check("S08 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("S08 无 builder 旧路径逐字保留",
          '"round": ctx.state.get_round()' in handler
          and 'ctx.state.set_data("slice", "current", cur, source=self.name)'
          in handler
          and 'ctx.state.append_event("地基切片", "AI", "模式切换", '
              'f"{mode}（{cur[\'scope\']}）")' in handler
          and '{mode}（{cur[\'scope\']}）' in handler)
    check("S08 返回 note/scope 语义两路一致",
          handler.count('return {"mode": mode, "scope": cur["scope"], "note": note}')
          == 2
          and handler.count('"note": note') == 2)
    check("S08 query 只读未改（无 builder、无写口）",
          "current_proposal_builder" not in query_block
          and "builder." not in query_block
          and "ctx.state.set_data" not in query_block
          and "append_event" not in query_block
          and "write_foundation" not in query_block
          and 'ctx.state.get_data("clue", "board", {})' in query_block)
    check("S08 on_player_input 未被本支改动（仍直接读、无 builder）",
          "current_proposal_builder" not in on_player_input
          and "builder." not in on_player_input
          and 'ctx.state.get_data("slice", "current")' in on_player_input)
    check("S08 无 on_round_end 新增（模块原本没有该钩子）",
          "def on_round_end" not in source)
    check("S08 工具 schema 未扩充（原参数，无 evidence/system_record）",
          '"mode"' in schema_block and '"scope"' in schema_block
          and '"required": ["mode"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("S08 清单登记 coc/world_foundation_slice.py",
          "coc/world_foundation_slice.py" in PROPOSAL_TOOL_FILES)
    check("S08 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in source and "_events" not in source)
    check("S08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("S08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


# ============================================================
# S09 query 只读不变（开关 1 + 作用域开）
# ============================================================
def test_s09_query_readonly_unchanged() -> None:
    print("-- S09 gen__query_foundation 只读不变 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        store.create_entity("npc", {"core": {"name": "旧钟楼",
                                             "brief": "钟楼旧事"}}, source="test")
        scope = open_scope(gateway, store)
        before = snap(store)
        res = execute_tool(gateway, QUERY_NAME, {"keyword": "旧钟楼"},
                           text="你想起旧钟楼。")
        check("S09 query 开关 1 有作用域：仍读基线返回命中、不产提案、不写状态",
              before == snap(store)
              and res.get("count") == len(res.get("hits") or [])
              and any("[实体] 旧钟楼" in h for h in (res.get("hits") or []))
              and res.get("note") == "检索自世界记忆（实体/线索/后台/印记/内容协同）。"
                                     "无结果 = 旧档中确无此信息，可如实回应。"
              and len(scope.proposals) == 0
              and store.get_events() == [],
              brief({"res": res, "proposals": len(scope.proposals)}))
        res_empty = execute_tool(gateway, QUERY_NAME, {"keyword": ""},
                                 text="你努力回想。")
        check("S09 query 空 keyword 拒绝原文不变、不产提案",
              res_empty == {"error": "keyword 不能为空。"}
              and len(scope.proposals) == 0,
              brief(res_empty))

    with env_switch("0"):
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        store2.create_entity("npc", {"core": {"name": "旧钟楼",
                                              "brief": "钟楼旧事"}}, source="test")
        before2 = snap(store2)
        res2 = execute_tool(gateway2, QUERY_NAME, {"keyword": "旧钟楼"},
                            text="你想起旧钟楼。")
        check("S09 query 开关 0 旧路径相同：只读、不写状态",
              before2 == snap(store2)
              and any("[实体] 旧钟楼" in h for h in (res2.get("hits") or []))
              and gateway2.current_proposal_scope() is None,
              brief({"res": res2}))


def main() -> int:
    print("slice 切片工具两阶段迁移 gen__set_slice_mode（world_foundation_slice）：")
    test_s01_switch_zero_old_path()
    test_s02_s03_proposal_and_commit()
    test_s04_rollback()
    test_s05_read_own_write()
    test_s06_system_record_evidence()
    test_s07_owner_audit()
    test_s08_static_assertions()
    test_s09_query_readonly_unchanged()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
