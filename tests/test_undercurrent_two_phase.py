# -*- coding: utf-8 -*-
"""暗流工具两阶段迁移：gen__reveal_undercurrent（undercurrent）验收
=============================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
U01 开关 0 / 无 builder：旧直接路径逐字兼容（直接落 undercurrent.pressure
    + event、压力不足拒绝原文不变、无作用域）；开关 1 无作用域仍走旧路径；
U02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
U03 开关 1：S6 提交落 pressure + event（StateStore 公开写口、回执、writer/证据）；
U04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
U05 开关 1：读己写（压力读回前序提案；clue board 读取走 builder 视图）；
U06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
U07 开关 1：owner 审计（提交写入记在 undercurrent 名下）；
U08 静态断言：只迁移该工具；on_round_end 已走钩子通道、无 builder 旧路径保留；
    schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_undercurrent_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观压力校验与原子提交，不判叙事、不改正文；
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
from unittest.mock import patch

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
from coc.undercurrent import Undercurrent  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__reveal_undercurrent"
MODULE_NAME = "undercurrent"
CFG = config.TUNABLE["undercurrent"]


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
    store.register_type("clue", version=1, description="线索板（测试）")
    return store


def build_gateway(store: StateStore):
    gateway = ToolGateway()
    module = Undercurrent()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 undercurrent 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "undercurrent-test", 0)
    module.on_register(ctx)
    return gateway, module, bus, ctx


def execute(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：handler 内写入归工具 owner。
            with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
                return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-undercurrent", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def seed_pressure(store: StateStore, value: float) -> None:
    store.set_data("undercurrent", "pressure", value, source="test")


def event_of(store: StateStore) -> dict:
    events = store.get_events()
    return events[0] if events else {}


# ============================================================
# U01 开关 0 旧路径 + 无 builder 旧路径 + 压力不足拒绝
# ============================================================
def test_u01_switch_zero_old_path() -> None:
    print("-- U01 开关 0 / 无 builder：旧直接路径与拒绝语义 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        seed_pressure(store, 50.0)
        before = snap(store)
        res = execute(gateway, {"query": "查看码头上的异样"},
                      text="你沿着潮湿的码头慢慢走。")
        after = snap(store)
        check("U01 开关 0：旧路径直接扣 pressure 并写 event",
              before != after and res.get("revealed") is True
              and res.get("pressure") == 35.0
              and (store.get_data("undercurrent", "pressure") == 35.0)
              and len(res.get("material") or []) == 2,
              brief({"res": res, "pressure": store.get_data("undercurrent", "pressure")}))
        ev = event_of(store)
        check("U01 开关 0：event 字段不变（actor/target/action/detail/round）",
              ev.get("actor") == "暗流涌动"
              and ev.get("target") == "玩家"
              and ev.get("action") == "主动关注揭示"
              and ev.get("detail") == "查看码头上的异样"
              and ev.get("round") == 1,
              brief(ev))
        check("U01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("U01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 压力不足 + 未命中小型风味概率：拒绝原文不变、不写
        seed_pressure(store, 10.0)
        before_rej = snap(store)
        with patch("coc.undercurrent.random.random", return_value=1.0):
            rej = execute(gateway, {"query": "四处张望"},
                          text="码头安静得反常。")
        check("U01 旧路径：压力不足拒绝原文不变且不写",
              rej == {"revealed": False, "pressure": 10.0,
                      "note": "暗流仍在水下积聚，此刻揭示为时过早。请继续以氛围渲染。"}
              and snap(store) == before_rej,
              brief(rej))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5 = make_store()
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        seed_pressure(store5, 50.0)
        before5 = snap(store5)
        res5 = execute(gateway5, {"query": "无域查看"},
                       text="潮水拍打礁石。")
        check("U01 开关 1 无作用域（无 builder）：旧路径直接写 pressure/event",
              before5 != snap(store5)
              and res5.get("revealed") is True
              and store5.get_data("undercurrent", "pressure") == 35.0
              and event_of(store5).get("detail") == "无域查看"
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief({"res": res5, "pressure": store5.get_data("undercurrent", "pressure")}))


# ============================================================
# U02/U03 开关 1 提案不落盘 + 提交 pressure/event
# ============================================================
def test_u02_u03_proposal_and_commit() -> None:
    print("-- U02/U03 开关 1：提案不落盘 / 提交 pressure + event --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        seed_pressure(store, 50.0)
        scope = open_scope(gateway, store)
        draft = "你听见暗处有人低声提起潮水。"
        before = snap(store)
        long_query = "关" * 50
        res = execute(gateway, {"query": long_query}, text=draft)
        after = snap(store)
        check("U02 提案期不落盘（StateStore 快照不变）",
              before == after and res.get("revealed") is True
              and res.get("pressure") == 35.0
              and len(res.get("material") or []) == 2,
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("U02 undercurrent / event_log 均未落已提交状态",
              store.get_data("undercurrent", "pressure") == 50.0
              and store.get_events() == [],
              brief({"pressure": store.get_data("undercurrent", "pressure"),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        check("U02 提案进入作用域，ops=set_data → append_event",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "append_event"]
              and prop.ops[0].get("type") == "undercurrent"
              and prop.ops[0].get("key") == "pressure"
              and prop.ops[0].get("value") == 35.0
              and prop.ops[1].get("actor") == "暗流涌动"
              and prop.ops[1].get("target") == "玩家"
              and prop.ops[1].get("action") == "主动关注揭示"
              and prop.ops[1].get("detail") == "关" * 40
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("U02 提案证据绑定当前草稿 + system_record",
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
        check("U03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("U03 提交落 undercurrent.pressure（50 → 35）",
              store.get_data("undercurrent", "pressure") == 35.0,
              brief(store.get_data("undercurrent", "pressure")))
        check("U03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "暗流涌动"
              and event_of(store).get("target") == "玩家"
              and event_of(store).get("action") == "主动关注揭示"
              and event_of(store).get("detail") == "关" * 40
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("U03 回执记录工具/writer/writes/证据",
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
        check("U03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：仍只有 query
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("U03 工具 schema 不扩充（仅 query，无 evidence/system_record）",
              names == ["query"]
              and (params or {}).get("required") == ["query"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# U04 回滚不落盘
# ============================================================
def test_u04_rollback() -> None:
    print("-- U04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        seed_pressure(store, 50.0)
        scope = open_scope(gateway, store)
        draft = "潮声里夹着不属于海的低语。"
        before = snap(store)
        execute(gateway, {"query": "侧耳倾听"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("U04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("undercurrent", "pressure") == 50.0
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("U04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 pressure/events
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        seed_pressure(store2, 50.0)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "礁石后面有东西动了一下。"
        execute(gateway2, {"query": "查看礁石"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("U04 前置：提交后 pressure/events 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("undercurrent", "pressure") == 35.0
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("U04 提交后 restore 回滚：pressure/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# U05 读己写（压力 + clue board）
# ============================================================
def test_u05_read_own_write() -> None:
    print("-- U05 开关 1：同轮 handler 读己写 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        seed_pressure(store, 50.0)
        scope = open_scope(gateway, store)
        draft = "码头的雾里有人数着脚步。"
        before = snap(store)
        r1 = execute(gateway, {"query": "第一次查看"}, text=draft)
        r2 = execute(gateway, {"query": "第二次查看"}, text=draft)
        check("U05 第二次调用读到第一次提案（50→35→20）",
              r1.get("pressure") == 35.0 and r2.get("pressure") == 20.0
              and len(scope.proposals) == 2
              and [p.ops[0].get("value") for p in scope.proposals] == [35.0, 20.0],
              brief({"r1": r1, "r2": r2,
                     "values": [p.ops[0].get("value") for p in scope.proposals]}))
        check("U05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("undercurrent", "pressure") == 50.0
              and store.get_events() == [])
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("U05 提交后两条提案按序落盘（最终 pressure=20）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and store.get_data("undercurrent", "pressure") == 20.0
              and len(store.get_events()) == 2
              and [e.get("detail") for e in store.get_events()]
              == ["第一次查看", "第二次查看"],
              brief({"pressure": store.get_data("undercurrent", "pressure"),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))

        # 读到己写后压力不足：第二次调用被拒绝、不产提案
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        seed_pressure(store2, 40.0)
        scope2 = open_scope(gateway2, store2)
        draft2 = "水声里夹着细碎的私语。"
        before2 = snap(store2)
        r3 = execute(gateway2, {"query": "初次"}, text=draft2)
        with patch("coc.undercurrent.random.random", return_value=1.0):
            r4 = execute(gateway2, {"query": "再查"}, text=draft2)
        check("U05 第二次读到己写 25 < 30：拒绝原文不变、不产提案",
              r3.get("pressure") == 25.0
              and r4 == {"revealed": False, "pressure": 25.0,
                         "note": "暗流仍在水下积聚，此刻揭示为时过早。请继续以氛围渲染。"}
              and len(scope2.proposals) == 1
              and before2 == snap(store2),
              brief({"r3": r3, "r4": r4,
                     "proposals": len(scope2.proposals)}))

        # clue board 读取走 builder 视图：能看到本作用域前序提案的线索板
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        seed_pressure(store3, 50.0)
        scope3 = open_scope(gateway3, store3)
        pending = tool_proposal.ToolProposal(
            tool="probe__clue_builder", writer="probe",
            session_id=scope3.session_id, round_no=scope3.round_no,
            ops=[{"op": "set_data", "type": "clue", "key": "board",
                  "value": {"c1": {"name": "暗潮留言",
                                   "content": "潮水带走了名字",
                                   "counter_layer": "undercurrent"}}}])
        scope3.add_proposal(pending)
        with patch("coc.undercurrent.random.shuffle", side_effect=lambda x: None):
            r5 = execute(gateway3, {"query": "查线索板"},
                         text="线索板上的字迹被潮气洇开。")
        material = r5.get("material") or []
        check("U05 clue board 读取走 builder 视图（可见未提交线索板）",
              r5.get("revealed") is True
              and "线索回响：暗潮留言——潮水带走了名字" in material
              and store3.get_data("clue", "board") is None,
              brief({"res": r5, "board": store3.get_data("clue", "board")}))


# ============================================================
# U06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_u06_system_record_evidence() -> None:
    print("-- U06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        seed_pressure(store, 50.0)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"query": "暗中查访"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("U06 草稿为空时提案证据仅有 system_record",
              res.get("revealed") is True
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
            state=store, final_text="潮水退去后，礁石上多了一行刻痕。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("U06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and store.get_data("undercurrent", "pressure") == 35.0,
              brief({"report": rep.public() if rep else None,
                     "pressure": store.get_data("undercurrent", "pressure")}))
        check("U06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        seed_pressure(store2, 50.0)
        scope2 = open_scope(gateway2, store2)
        draft2 = "海雾漫上石阶，有人在雾里低声交谈。"
        execute(gateway2, {"query": "雾中打听"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("U06 草稿非空：叙事引文 + system_record 混合证据",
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
        check("U06 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        seed_pressure(store3, 50.0)
        scope3 = open_scope(gateway3, store3)
        draft3 = "潮水退去后，礁石上多了一行刻痕。"
        execute(gateway3, {"query": "查看刻痕"}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("U06 终稿改写：system_record 仍有效、叙事锚点标 stale",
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
# U07 owner 审计
# ============================================================
def test_u07_owner_audit() -> None:
    print("-- U07 开关 1：owner 审计记在 undercurrent 名下 --")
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
            seed_pressure(store, 50.0)
            scope = open_scope(gateway, store)
            draft = "暗潮在码头下翻了个身。"
            execute(gateway, {"query": "循着潮声看去"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs
                        if r.get("state_type") == "undercurrent"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("U07 工具归属仍是 undercurrent（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("U07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("U07 set_data 审计记在 undercurrent 名下（非 engine）",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("U07 append_event 审计记在 undercurrent 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("U07 提交后 pressure 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and store.get_data("undercurrent", "pressure") == 35.0,
                  brief(store.get_data("undercurrent", "pressure")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# U08 静态断言
# ============================================================
def test_u08_static_assertions() -> None:
    print("-- U08 静态断言：只迁移这一支 / on_round_end 走钩子通道 / schema 不改 / 无私有写口 --")
    source = (ROOT / "coc" / "undercurrent.py").read_text(encoding="utf-8")
    handler = source.split("def reveal(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1].split(
        "def _gather_material", 1)[0]
    schema_block = source.split('name="gen__reveal_undercurrent",', 1)[1].split(
        "handler=reveal,", 1)[0]

    check("U08 gen__reveal_undercurrent 以 write_mode=\"proposal\" 注册",
          'write_mode="proposal"' in source
          and "handler=reveal," in source)
    check("U08 handler 有 builder 分支（读 pressure/clue、写 pressure/append_event）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and 'builder.get_data("undercurrent", "pressure", 0)' in handler
          and 'builder.set_data("undercurrent", "pressure", new_pressure)' in handler
          and 'builder.append_event("暗流涌动", "玩家", "主动关注揭示",' in handler
          and '_gather_material(ctx, builder)' in handler)
    check("U08 _gather_material 的 builder 路径读 clue board（不碰 ctx.state）",
          'builder.get_data("clue", "board", {}) if builder is not None' in source
          and 'else ctx.state.get_data("clue", "board", {})' in source)
    check("U08 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("U08 无 builder 旧路径逐字保留",
          'pressure = float(ctx.state.get_data("undercurrent", "pressure", 0) or 0)' in handler
          and 'ctx.state.set_data("undercurrent", "pressure", new_pressure, source=self.name)'
              in handler
          and 'ctx.state.append_event("暗流涌动", "玩家", "主动关注揭示",' in handler
          and "material = self._gather_material(ctx)" in handler)
    check("U08 压力不足拒绝语义两路一致",
          handler.count('pressure < cfg["reveal_threshold"] and random.random() '
                        '>= cfg["flavor_chance"] * 0.5') == 2
          and handler.count("暗流仍在水下积聚，此刻揭示为时过早。请继续以氛围渲染。") == 2)
    check("U08 on_round_end 已走钩子提案通道、无 builder 旧路径保留",
          "if _hook is not None:" in on_round_end
          and "self._pressure_via_builder(cfg, tool_calls, _hook)" in on_round_end
          and "def _hook_proposal(ctx: ModuleContext):" in source
          and "return ctx.ai.current_proposal_builder()" in source
          and 'builder.get_data("undercurrent", "pressure", 0)' in source
          and 'builder.get_data("clue", "board", {})' in source
          and 'builder.set_data("undercurrent", "pressure",' in source
          and 'ctx.state.get_data("undercurrent", "pressure", 0)' in on_round_end
          and 'ctx.state.get_data("clue", "board", {})' in on_round_end
          and 'ctx.state.set_data("undercurrent", "pressure", round(pressure, 1), source=self.name)'
              in on_round_end
          and "current_proposal_builder" not in on_round_end
          and "builder." not in on_round_end)
    check("U08 工具 schema 未扩充（仅 query，无 evidence/system_record）",
          '"query"' in schema_block
          and '"required": ["query"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("U08 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in source and "_events" not in source)
    check("U08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("U08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("暗流工具两阶段迁移 gen__reveal_undercurrent（undercurrent）：")
    test_u01_switch_zero_old_path()
    test_u02_u03_proposal_and_commit()
    test_u04_rollback()
    test_u05_read_own_write()
    test_u06_system_record_evidence()
    test_u07_owner_audit()
    test_u08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
