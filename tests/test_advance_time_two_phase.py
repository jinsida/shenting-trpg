# -*- coding: utf-8 -*-
"""第二支生产工具两阶段迁移：gen__advance_time（time_flow）验收
=====================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 首支与第二支生产工具迁移）

覆盖
----
A01 开关 0：旧直接路径逐字兼容（直接推进 clock + 追加 event、无作用域）；
A02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
A03 开关 1：S6 提交落 clock + event（公开写口、回执、writer/证据）；
A04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
A05 开关 1：同轮读己写（第二次调用读到第一次提案；同调用读到刚写值）；
A06 开关 1：幂等（同键同内容复用回执只写一次；同键异内容冲突；重复提交无二次写）；
A07 开关 1：owner 审计（提交写入记在 time_flow 名下）；
A08 静态断言：只迁移 gen__advance_time；on_round_end 双路径（有 builder 走提案，
    无 builder 旧路径）；schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_advance_time_two_phase.py``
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
import copy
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
from coc.time_flow import TimeFlow  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _proposal_tools import PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__advance_time"
MODULE_NAME = "time_flow"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 300) -> str:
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
    module = TimeFlow()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 time_flow 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "time-test", 0)
    module.on_register(ctx)
    seed_clock(store)
    return gateway, module, bus, ctx


def seed_clock(store: StateStore, slot: str = "清晨") -> None:
    store.set_data("clock", "now",
                   {"day": 1, "slot": slot, "year_note": None, "season": None},
                   source="test")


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
               sid: str = "s-time", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def event_of(store: StateStore, index: int = 0) -> dict:
    events = store.get_events()
    return events[index] if len(events) > index else {}


# ============================================================
# A01 开关 0 旧路径
# ============================================================
def test_a01_switch_zero_old_path() -> None:
    print("-- A01 开关 0：旧直接路径兼容 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"action_type": "substantial", "reason": "调查房间"},
                      text="你仔细检查了房间。")
        after = snap(store)
        clock = store.get_data("clock", "now") or {}
        check("A01 开关 0：旧路径直接推进 clock（清晨 → 上午）",
              before != after and res.get("advanced") is True
              and clock.get("slot") == "上午" and clock.get("day") == 1,
              brief({"res": res, "clock": clock}))
        ev = event_of(store)
        check("A01 开关 0：事件日志直接追加（actor/target/action/detail 不变）",
              ev.get("actor") == "时间流" and ev.get("target") == "时钟"
              and ev.get("action") == "时段推进"
              and ev.get("detail") == "第1天 上午（AI报告实质行动: 调查房间）"
              and ev.get("round") == 1,
              brief(ev))
        check("A01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("A01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        bad = execute(gateway3, {"action_type": "long_travel"},
                      text="你准备动身。")
        check("A01 开关 0：长距离缺 reason 的错误原文不变",
              bad.get("advanced") is False and bad.get("rejected") is True
              and bad.get("note")
              == "长距离移动需要叙事理由：请在 reason 中说明目的地与缘由后重新调用。",
              brief(bad))

        # brief 旧路径直接写 brief_streak
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        brief_res = execute(gateway2, {"action_type": "brief"},
                            text="你随口问了一句。")
        check("A01 开关 0：brief 旧路径直接写 brief_streak，不推进时间",
              brief_res.get("advanced") is False
              and store2.get_data("clock", "brief_streak") == 0
              and (store2.get_data("clock", "now") or {}).get("slot") == "清晨"
              and store2.get_events() == [],
              brief(brief_res))


# ============================================================
# A02/A03 开关 1 提案不落盘 + 提交落 clock + event
# ============================================================
def test_a02_a03_proposal_and_commit() -> None:
    print("-- A02/A03 开关 1：提案不落盘 / 提交落 clock+event --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你沿着昏暗的街道向前走去，推开那扇门。"
        before = snap(store)
        res = execute(gateway, {"action_type": "substantial", "reason": "前往码头"},
                      text=draft)
        after = snap(store)
        check("A02 提案期不落盘（StateStore 快照不变）",
              before == after and res.get("advanced") is True,
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        clock = store.get_data("clock", "now") or {}
        check("A02 clock / event_log 均未落已提交状态",
              clock.get("slot") == "清晨" and store.get_events() == [],
              brief({"clock": clock, "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        check("A02 提案进入作用域，ops=set_data → append_event",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "append_event"]
              and prop.status == "proposed" and prop.tool == TOOL_NAME,
              brief(prop.public() if prop else None))
        check("A02 提案证据绑定当前草稿（不改工具 schema）",
              prop is not None and bool(prop.evidence)
              and prop.evidence[0].quote == draft
              and prop.evidence[0].status == "active",
              brief([a.public() for a in prop.evidence] if prop else None))

        report = gateway.commit_proposals(state=store, final_text=draft)
        receipt = report.committed[0] if report and report.committed else None
        clock_after = store.get_data("clock", "now") or {}
        check("A03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("A03 提交落 clock（清晨 → 上午、day 不变）",
              clock_after.get("slot") == "上午" and clock_after.get("day") == 1,
              brief(clock_after))
        check("A03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "时间流"
              and event_of(store).get("target") == "时钟"
              and event_of(store).get("action") == "时段推进"
              and event_of(store).get("detail")
              == "第1天 上午（AI报告实质行动: 前往码头）"
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("A03 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "append_event"]
              and len(receipt.evidence) >= 1
              and receipt.evidence[0].get("status") == "active",
              brief(receipt.public() if receipt else None))

        # 长距离移动：提案期把 travel_remaining 也纳入同一作用域，提交后落盘
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "你踏上了前往邻镇的漫长旅途。"
        res2 = execute(gateway2, {"action_type": "long_travel", "reason": "去邻镇"},
                       text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        check("A03 长距离提案：ops=set_data(now) → append_event → set_data(travel_remaining)",
              res2.get("advanced") is True
              and res2.get("travel_remaining") == 1
              and prop2 is not None
              and [op.get("op") for op in prop2.ops]
              == ["set_data", "append_event", "set_data"]
              and prop2.ops[2].get("key") == "travel_remaining"
              and prop2.ops[2].get("value") == 1
              and (store2.get_data("clock", "now") or {}).get("slot") == "清晨"
              and store2.get_data("clock", "travel_remaining") is None
              and store2.get_events() == [],
              brief({"res": res2,
                     "ops": prop2.ops if prop2 else None}))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("A03 长距离提交：clock/travel_remaining/event 同时落盘",
              rep2 is not None and rep2.rolled_back is False
              and (store2.get_data("clock", "now") or {}).get("slot") == "上午"
              and store2.get_data("clock", "travel_remaining") == 1
              and len(store2.get_events()) == 1,
              brief(rep2.public() if rep2 else None))


# ============================================================
# A04 回滚不落盘
# ============================================================
def test_a04_rollback() -> None:
    print("-- A04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你沿着河岸慢慢走远。"
        before = snap(store)
        execute(gateway, {"action_type": "substantial", "reason": "沿河散步"},
                text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("A04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and (store.get_data("clock", "now") or {}).get("slot") == "清晨"
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("A04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 clock/events
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "你推门进了里屋。"
        execute(gateway2, {"action_type": "substantial", "reason": "进里屋"},
                text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("A04 前置：提交后 clock/events 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and (store2.get_data("clock", "now") or {}).get("slot") == "上午"
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("A04 提交后 restore 回滚：clock/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# A05 读己写
# ============================================================
def test_a05_read_own_write() -> None:
    print("-- A05 开关 1：同轮 handler 读己写 --")
    with env_switch("1"):
        store = make_store()
        gateway, module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你穿过广场，又在巷口停下。"
        before = snap(store)
        r1 = execute(gateway, {"action_type": "substantial", "reason": "穿过广场"},
                     text=draft)
        check("A05 同一调用内读到刚写入的 clock（结果 now=上午）",
              r1.get("advanced") is True
              and "上午" in str(r1.get("now")),
              brief(r1))
        # 新的一轮护栏重置（同一作用域内验证跨调用读己写）
        module._advance_count_this_round = 0
        r2 = execute(gateway, {"action_type": "substantial", "reason": "穿过巷口"},
                     text=draft)
        check("A05 第二次调用读到第一次提案（清晨→上午→下午）",
              r2.get("advanced") is True and "下午" in str(r2.get("now"))
              and len(scope.proposals) == 2,
              brief([r1, r2]))
        p2_now = (scope.proposals[1].ops[0].get("value")
                  if len(scope.proposals) > 1 else {}) or {}
        check("A05 第二次提案的 set_data 值含第一次推进后的时段",
              p2_now.get("slot") == "下午" and p2_now.get("day") == 1,
              brief(p2_now))
        check("A05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and (store.get_data("clock", "now") or {}).get("slot") == "清晨"
              and store.get_events() == [],
              brief({"clock": store.get_data("clock", "now"),
                     "events": store.get_events()}))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        clock_after = store.get_data("clock", "now") or {}
        events = store.get_events()
        check("A05 提交后两次推进按序落盘（下午 + 两条事件）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and clock_after.get("slot") == "下午"
              and [e.get("detail") for e in events]
              == ["第1天 上午（AI报告实质行动: 穿过广场）",
                  "第1天 下午（AI报告实质行动: 穿过巷口）"],
              brief({"clock": clock_after, "events": events}))


# ============================================================
# A06 幂等
# ============================================================
def test_a06_idempotency() -> None:
    print("-- A06 开关 1：幂等 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你抬头看了看天色。"
        execute(gateway, {"action_type": "substantial", "reason": "等天黑"},
                text=draft)
        p1 = scope.proposals[0]
        p1b = copy.deepcopy(p1)
        p1b.proposal_id = "proposal_time_dup_same"
        p1b.status = "proposed"
        p1b.receipt = None
        scope.proposals.append(p1b)
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("A06 同键同内容：只写一次、复用原回执",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and p1.status == "committed" and p1b.status == "committed"
              and p1.receipt is not None and p1b.receipt is not None
              and p1.receipt.receipt_id == p1b.receipt.receipt_id
              and len(store.get_events()) == 1
              and (store.get_data("clock", "now") or {}).get("slot") == "上午",
              brief(rep.public() if rep else None))
        rid = rep.committed[0].receipt_id if rep and rep.committed else ""
        rep_again = gateway.commit_proposals(state=store, final_text=draft)
        check("A06 重复提交同作用域返回原回执、不二次写",
              rep_again is rep
              and rep_again.committed[0].receipt_id == rid
              and len(store.get_events()) == 1
              and (store.get_data("clock", "now") or {}).get("slot") == "上午",
              brief(rep_again.public() if rep_again else None))

        # 同键异内容 → idempotency_conflict，不写入
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        execute(gateway2, {"action_type": "substantial", "reason": "甲"},
                text=draft)
        a = scope2.proposals[0]
        b = copy.deepcopy(a)
        b.proposal_id = "proposal_time_dup_conflict"
        b.status = "proposed"
        b.receipt = None
        changed = copy.deepcopy(b.ops)
        changed[0]["value"]["slot"] = "夜间"
        b.ops = changed
        scope2.proposals.append(b)
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft)
        check("A06 同键异内容：idempotency_conflict，不写入",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and any(r["proposal_id"] == b.proposal_id
                      and r["reason"] == "idempotency_conflict"
                      for r in rep2.rejected)
              and len(store2.get_events()) == 1
              and (store2.get_data("clock", "now") or {}).get("slot") == "上午",
              brief(rep2.public() if rep2 else None))


# ============================================================
# A07 owner 审计
# ============================================================
def test_a07_owner_audit() -> None:
    print("-- A07 开关 1：owner 审计记在 time_flow 名下 --")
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
            draft = "你在午后的阳光里继续赶路。"
            execute(gateway, {"action_type": "substantial", "reason": "赶路"},
                    text=draft)
            state_access.take_owner_audit()
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs if r.get("state_type") == "clock"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("A07 回执 writer/actor 记 time_flow",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("A07 set_data 审计记在 time_flow 名下（非 engine）",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("A07 append_event 审计记在 time_flow 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# A08 静态断言
# ============================================================
def test_a08_static_assertions() -> None:
    print("-- A08 静态断言：API / 只迁移一支 / on_round_end 双路径 / 无私有写口 --")
    time_flow = (ROOT / "coc" / "time_flow.py").read_text(encoding="utf-8")
    check("A08 gen__advance_time 以 write_mode=\"proposal\" 注册",
          'write_mode="proposal"' in time_flow
          and "handler=advance_time" in time_flow)
    check("A08 handler 有 builder 分支（get_data/set_data/append_event）",
          "builder = ctx.ai.current_proposal_builder()" in time_flow
          and "builder.get_data(\"clock\"" in time_flow
          and "builder.set_data(\"clock\"" in time_flow
          and "builder.append_event(\"时间流\"" in time_flow)
    check("A08 旧直接路径保留（ctx.state.get_data/set_data/append_event）",
          "ctx.state.get_data(\"clock\", key, default)" in time_flow
          and "ctx.state.set_data(\"clock\", key, value, source=self.name)"
          in time_flow
          and "ctx.state.set_data(\"clock\", \"now\", now, source=self.name)"
          in time_flow
          and "ctx.state.append_event(\"时间流\", \"时钟\", \"时段推进\"" in time_flow)
    # on_round_end 双路径：有 builder 经 _hook_proposal 走提案，无 builder 保留旧直接路径
    on_end = time_flow.split("def on_round_end", 1)[1].split("def _advance", 1)[0]
    check("A08 on_round_end 有 builder 分支（经 _hook_proposal，brief_streak/now/_advance/set_data 走 builder）",
          "def _hook_proposal(self, ctx: ModuleContext):" in time_flow
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in time_flow
          and "builder = self._hook_proposal(ctx)" in on_end
          and 'brief_streak = int(builder.get_data("clock", "brief_streak", 0) or 0)'
          in on_end
          and 'now = builder.get_data("clock", "now")' in on_end
          and 'self._advance(ctx, reason="连续短行动达到上限，强制推进",'
          in on_end
          and "builder=builder)" in on_end
          and 'builder.set_data("clock", "brief_streak", brief_streak)'
          in on_end)
    check("A08 on_round_end 无 builder 旧路径保留（直接读写 ctx.state）",
          'brief_streak = int(ctx.state.get_data("clock", "brief_streak", 0) or 0)'
          in on_end
          and 'now = ctx.state.get_data("clock", "now")' in on_end
          and 'ctx.state.set_data("clock", "brief_streak", brief_streak, source=self.name)'
          in on_end
          and "if builder is not None:" in on_end)
    # 工具参数 schema 不扩充
    schema_block = time_flow.split("parameters={", 1)[1].split("handler=advance_time", 1)[0]
    check("A08 工具 schema 不扩充（仍只有 action_type / reason）",
          '"action_type"' in schema_block and '"reason"' in schema_block
          and "evidence_quote" not in schema_block
          and "evidence" not in schema_block)
    # 只迁移已登记的工具：期望清单集中在 tests/_proposal_tools.py
    hits = []
    for folder in ("coc", "modules"):
        for path in (ROOT / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if 'write_mode="proposal"' in text:
                hits.append(f"{folder}/{path.name}")
    check("A08 未迁移其他生产工具（仅 major_event / social_rapport / time_flow 声明 proposal）",
          sorted(hits) == sorted(PROPOSAL_TOOL_FILES),
          brief(hits))
    check("A08 新代码不碰 StateStore 私有成员",
          "_typed_data" not in time_flow and "_events" not in time_flow)
    check("A08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("A08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("第二支生产工具两阶段迁移 gen__advance_time（time_flow）：")
    test_a01_switch_zero_old_path()
    test_a02_a03_proposal_and_commit()
    test_a04_rollback()
    test_a05_read_own_write()
    test_a06_idempotency()
    test_a07_owner_audit()
    test_a08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
