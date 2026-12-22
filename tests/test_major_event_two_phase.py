# -*- coding: utf-8 -*-
"""重大变故生产工具两阶段迁移：gen__stage_major_event（major_event）验收
=============================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
M01 开关 0 / 无 builder：旧直接路径逐字兼容（直接落 major_event + event、
    拒绝原文不变、无作用域）；开关 1 无作用域仍走旧路径；
M02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
M03 开关 1：提交落 major_event + event（StateStore 公开写口、回执、writer/证据）；
M04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
M05 开关 1：读己写（第二次调用读到第一次提案并被状态机拒绝；已提交状态不变）；
M06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
M07 开关 1：owner 审计（提交写入记在 major_event 名下）；
M08 静态断言：只迁移该工具；on_player_input 不改；schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_major_event_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观校验与原子提交，不判叙事、不改正文；
· 剃刀 / 唯一写口：复用 StateStore 公开写口与 snapshot/restore，不新增写口；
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

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.major_event import MajorEvent  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _proposal_tools import PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__stage_major_event"
MODULE_NAME = "major_event"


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
    module = MajorEvent()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 major_event 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "major-event-test", 0)
    module.on_register(ctx)
    return gateway, module, bus, ctx


def execute(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-major-event", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def event_of(store: StateStore) -> dict:
    events = store.get_events()
    return events[0] if events else {}


# ============================================================
# M01 开关 0 旧路径 + 无 builder 旧路径 + 拒绝语义
# ============================================================
def test_m01_switch_zero_old_path() -> None:
    print("-- M01 开关 0：旧直接路径兼容 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"name": "旧宅失火", "scale": "重"},
                      text="火光从旧宅的窗棂里透出来。")
        after = snap(store)
        cur = store.get_data("major_event", "current") or {}
        check("M01 开关 0：旧路径直接落 major_event.current",
              before != after and res.get("staged") is True
              and res.get("stage") == "预兆"
              and res.get("name") == "旧宅失火"
              and cur.get("stage") == "预兆"
              and cur.get("name") == "旧宅失火"
              and cur.get("scale") == "重"
              and cur.get("stage_round") == 1
              and cur.get("cooldown_until") == 0,
              brief({"res": res, "cur": cur}))
        ev = event_of(store)
        check("M01 开关 0：事件日志直接追加（actor/target/action/detail 不变）",
              ev.get("actor") == "重大变故"
              and ev.get("target") == "世界"
              and ev.get("action") == "进入预兆"
              and ev.get("detail") == "旧宅失火（重）"
              and ev.get("round") == 1,
              brief(ev))
        check("M01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("M01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 已有变故进行中：原文拒绝，不写
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        store2.set_data("major_event", "current",
                        {"stage": "预兆", "name": "旧事件",
                         "scale": "中", "stage_round": 1, "cooldown_until": 0},
                        source="test")
        before2 = snap(store2)
        rej = execute(gateway2, {"name": "新变故", "scale": "轻"})
        check("M01 旧路径：进行中拒绝原文不变且不写",
              rej == {"staged": False,
                      "error": "已有重大变故「旧事件」进行中（预兆），须待收束后再申报。"}
              and snap(store2) == before2,
              brief(rej))

        # 冷却中：原文拒绝，不写
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        store3.set_data("major_event", "current",
                        {"stage": "冷却", "name": "旧事件",
                         "scale": "中", "stage_round": 1, "cooldown_until": 5},
                        source="test")
        before3 = snap(store3)
        cold = execute(gateway3, {"name": "新变故", "scale": "轻"})
        check("M01 旧路径：冷却拒绝原文不变且不写",
              cold == {"staged": False,
                       "error": "上一个变故余波未平（冷却至第 5 轮）。"}
              and snap(store3) == before3,
              brief(cold))

        # 名称截断语义（≤16 字）
        store4 = make_store()
        gateway4, _m4, _b4, _c4 = build_gateway(store4)
        long_name = "甲" * 20
        trunc = execute(gateway4, {"name": long_name, "scale": "轻"})
        cur4 = store4.get_data("major_event", "current") or {}
        check("M01 旧路径：名称截断 ≤16 字",
              trunc.get("staged") is True
              and trunc.get("name") == long_name[:16]
              and cur4.get("name") == long_name[:16],
              brief({"res": trunc, "cur": cur4}))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5 = make_store()
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        before5 = snap(store5)
        res5 = execute(gateway5, {"name": "无域变故", "scale": "中"})
        check("M01 开关 1 无作用域（无 builder）：旧路径直接写状态",
              before5 != snap(store5) and res5.get("staged") is True
              and (store5.get_data("major_event", "current") or {}).get("stage") == "预兆"
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief(res5))


# ============================================================
# M02/M03 开关 1 提案不落盘 + 提交 major_event
# ============================================================
def test_m02_m03_proposal_and_commit() -> None:
    print("-- M02/M03 开关 1：提案不落盘 / 提交 major_event --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "城堡的钟声忽然停了三下。"
        before = snap(store)
        res = execute(gateway, {"name": "钟声骤停", "scale": "中"}, text=draft)
        after = snap(store)
        check("M02 提案期不落盘（StateStore 快照不变）",
              before == after and res.get("staged") is True
              and res.get("stage") == "预兆"
              and res.get("name") == "钟声骤停",
              brief({"res": res, "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("M02 major_event / event_log 均未落已提交状态",
              store.get_data("major_event", "current") is None
              and store.get_events() == [],
              brief({"current": store.get_data("major_event", "current"),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        check("M02 提案进入作用域，ops=set_data → append_event",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "append_event"]
              and prop.ops[0].get("type") == "major_event"
              and prop.ops[0].get("key") == "current"
              and (prop.ops[0].get("value") or {}).get("stage") == "预兆"
              and (prop.ops[0].get("value") or {}).get("name") == "钟声骤停"
              and (prop.ops[0].get("value") or {}).get("scale") == "中"
              and (prop.ops[0].get("value") or {}).get("stage_round") == 1
              and prop.ops[1].get("actor") == "重大变故"
              and prop.ops[1].get("target") == "世界"
              and prop.ops[1].get("action") == "进入预兆"
              and prop.ops[1].get("detail") == "钟声骤停（中）"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("M02 提案证据绑定当前草稿 + system_record",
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
        cur = store.get_data("major_event", "current") or {}
        check("M03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("M03 提交落 major_event.current（stage/name/scale/round 正确）",
              cur.get("stage") == "预兆"
              and cur.get("name") == "钟声骤停"
              and cur.get("scale") == "中"
              and cur.get("stage_round") == 1
              and cur.get("cooldown_until") == 0,
              brief(cur))
        check("M03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "重大变故"
              and event_of(store).get("target") == "世界"
              and event_of(store).get("action") == "进入预兆"
              and event_of(store).get("detail") == "钟声骤停（中）"
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("M03 回执记录工具/writer/writes/证据",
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
        check("M03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：仍只有 name / scale
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("M03 工具 schema 不扩充（仅 name/scale，无 evidence/system_record）",
              names == ["name", "scale"]
              and (params or {}).get("required") == ["name"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# M04 回滚不落盘
# ============================================================
def test_m04_rollback() -> None:
    print("-- M04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "钟楼的影子压在广场上。"
        before = snap(store)
        execute(gateway, {"name": "钟楼异响", "scale": "中"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("M04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("major_event", "current") is None
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("M04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 data/events
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "午夜前最后一记钟声。"
        execute(gateway2, {"name": "最后一记钟声", "scale": "重"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("M04 前置：提交后 major_event/events 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("major_event", "current") is not None
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("M04 提交后 restore 回滚：data/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# M05 读己写
# ============================================================
def test_m05_read_own_write() -> None:
    print("-- M05 开关 1：同轮 handler 读己写 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "钟声停后，广场上有人低声数着拍子。"
        before = snap(store)
        r1 = execute(gateway, {"name": "初变", "scale": "中"}, text=draft)
        r2 = execute(gateway, {"name": "续变", "scale": "轻"}, text=draft)
        check("M05 第二次调用读到第一次提案并被状态机拒绝",
              r1.get("staged") is True
              and r2 == {"staged": False,
                         "error": "已有重大变故「初变」进行中（预兆），须待收束后再申报。"}
              and len(scope.proposals) == 1,
              brief({"r1": r1, "r2": r2,
                     "proposals": len(scope.proposals)}))
        check("M05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("major_event", "current") is None
              and store.get_events() == [])
        rep = gateway.commit_proposals(state=store, final_text=draft)
        cur = store.get_data("major_event", "current") or {}
        check("M05 提交后仅第一条提案落地（第二条拒绝未污染）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and cur.get("name") == "初变" and cur.get("stage") == "预兆"
              and len(store.get_events()) == 1
              and event_of(store).get("detail") == "初变（中）",
              brief({"cur": cur, "events": store.get_events(),
                     "report": rep.public() if rep else None}))

        # 提案期拒绝不产提案：已提交状态为进行中时，错误原文不变
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        store2.set_data("major_event", "current",
                        {"stage": "爆发", "name": "旧事件",
                         "scale": "中", "stage_round": 1, "cooldown_until": 0},
                        source="test")
        before2 = snap(store2)
        rej2 = execute(gateway2, {"name": "新变故", "scale": "轻"},
                       text="旧事件仍在持续。")
        check("M05 提案期：进行中拒绝原文不变、不产提案、不写",
              rej2 == {"staged": False,
                       "error": "已有重大变故「旧事件」进行中（爆发），须待收束后再申报。"}
              and scope2.proposals == [] and snap(store2) == before2,
              brief(rej2))

        # 提案期冷却拒绝：原文不变、不产提案、不写
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        store3.set_data("major_event", "current",
                        {"stage": "冷却", "name": "旧事件",
                         "scale": "中", "stage_round": 1, "cooldown_until": 5},
                        source="test")
        before3 = snap(store3)
        rej3 = execute(gateway3, {"name": "新变故", "scale": "轻"},
                       text="余波未平。")
        check("M05 提案期：冷却拒绝原文不变、不产提案、不写",
              rej3 == {"staged": False,
                       "error": "上一个变故余波未平（冷却至第 5 轮）。"}
              and scope3.proposals == [] and snap(store3) == before3,
              brief(rej3))


# ============================================================
# M06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_m06_system_record_evidence() -> None:
    print("-- M06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"name": "无声异变", "scale": "中"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("M06 草稿为空时提案证据仅有 system_record",
              res.get("staged") is True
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
            state=store, final_text="钟声之后，世界安静得反常。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("M06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and (store.get_data("major_event", "current") or {}).get("stage") == "预兆",
              brief({"report": rep.public() if rep else None,
                     "cur": store.get_data("major_event", "current")}))
        check("M06 回执记录 system_record（kind/record_id/record_tool/active）",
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
        draft2 = "钟声在午夜前停下，像被人掐住了咽喉。"
        execute(gateway2, {"name": "钟声停", "scale": "中"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        kinds2 = [a.kind for a in (prop2.evidence if prop2 else [])]
        evid2 = prop2.evidence if prop2 else []
        check("M06 草稿非空：叙事引文 + system_record 混合证据",
              prop2 is not None
              and sorted(kinds2) == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft2
                      and a.status == "active" for a in evid2)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop2.intent_id
                      and a.status == "active" for a in evid2),
              brief([a.public() for a in evid2]))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("M06 混合证据提交成功（无 evidence_* 拒绝）",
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
        draft3 = "钟声在午夜前停下。"
        execute(gateway3, {"name": "钟声停", "scale": "重"}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("M06 终稿改写：system_record 仍有效、叙事锚点标 stale",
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
# M07 owner 审计
# ============================================================
def test_m07_owner_audit() -> None:
    print("-- M07 开关 1：owner 审计记在 major_event 名下 --")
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
            draft = "旧宅的灯在风里一盏盏熄灭。"
            execute(gateway, {"name": "旧宅灯灭", "scale": "中"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs
                        if r.get("state_type") == "major_event"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("M07 工具归属仍是 major_event（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("M07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("M07 set_data 审计记在 major_event 名下（非 engine）",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("M07 append_event 审计记在 major_event 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("M07 提交后 major_event 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and (store.get_data("major_event", "current") or {}).get("stage") == "预兆",
                  brief(store.get_data("major_event", "current")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# M08 静态断言
# ============================================================
def test_m08_static_assertions() -> None:
    print("-- M08 静态断言：只迁移这一支 / on_player_input 不改 / schema 不改 / 无私有写口 --")
    source = (ROOT / "coc" / "major_event.py").read_text(encoding="utf-8")
    handler = source.split("def stage(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_input = source.split("def on_player_input", 1)[1].split(
        "def _burst", 1)[0]
    schema_block = source.split('name="gen__stage_major_event",', 1)[1].split(
        "handler=stage,", 1)[0]

    check("M08 gen__stage_major_event 以 write_mode=\"proposal\" 注册",
          'write_mode="proposal"' in source
          and "handler=stage," in source)
    check("M08 handler 有 builder 分支（get_data/set_data/append_event）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and 'builder.get_data("major_event", "current", None)' in handler
          and 'builder.set_data("major_event", "current", cur)' in handler
          and 'builder.append_event("重大变故", "世界", "进入预兆",' in handler)
    check("M08 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("M08 无 builder 旧路径逐字保留",
          'cur = ctx.state.get_data("major_event", "current") or {"stage": "无"}' in handler
          and "round_now = ctx.state.get_round()" in handler
          and 'ctx.state.set_data("major_event", "current", cur, source=self.name)' in handler
          and 'ctx.state.append_event("重大变故", "世界", "进入预兆",' in handler)
    check("M08 状态机拒绝语义两路一致（进行中 / 冷却）",
          handler.count("已有重大变故「{cur.get('name')}」进行中（{cur['stage']}），须待收束后再申报。") == 2
          and handler.count("上一个变故余波未平（冷却至第 {cur['cooldown_until']} 轮）。") == 2)
    check("M08 on_player_input 未被本支改动（仍直接写、无 builder）",
          "current_proposal_builder" not in on_input
          and "builder." not in on_input
          and 'ctx.state.set_data("major_event", "current", cur, source=self.name)' in on_input
          and "ctx.state.append_event(" in on_input)
    check("M08 工具 schema 未扩充（仅 name/scale，无 evidence/system_record）",
          '"name"' in schema_block and '"scale"' in schema_block
          and '"required": ["name"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("M08 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in source and "_events" not in source)
    # 只迁移已登记的工具：期望清单集中在 tests/_proposal_tools.py
    hits = []
    for folder in ("coc", "modules"):
        for path in (ROOT / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if 'write_mode="proposal"' in text:
                hits.append(f"{folder}/{path.name}")
    check("M08 未迁移其他生产工具（仅清单登记的模块工具声明 proposal）",
          sorted(hits) == sorted(PROPOSAL_TOOL_FILES),
          brief(sorted(hits)))
    check("M08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("M08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("重大变故生产工具两阶段迁移 gen__stage_major_event（major_event）：")
    test_m01_switch_zero_old_path()
    test_m02_m03_proposal_and_commit()
    test_m04_rollback()
    test_m05_read_own_write()
    test_m06_system_record_evidence()
    test_m07_owner_audit()
    test_m08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
