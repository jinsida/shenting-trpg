# -*- coding: utf-8 -*-
"""时间切片生产工具两阶段迁移：gen__note_time_context（time_flow）验收
=============================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
N01 开关 0：旧直接路径逐字兼容（直接写 clock.now、无作用域、错误/空参原文不变）；
N02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
N03 开关 1：S6 提交落 year_note + season（StateStore 公开写口、回执、writer/证据）；
N04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
N05 开关 1：同轮读己写（第二次调用读到第一次提案，提交前已提交状态不变）；
N06 开关 1：system_record 证据（正文未定稿/草稿为空仍可提交，不 evidence_missing）；
N07 开关 1：owner 审计（提交写入记在 time_flow 名下，非 engine）；
N08 静态断言：gen__note_time_context / gen__note_location 均已迁移；schema 不扩充；
    无私有写口；无 builder 旧路径保留。

运行：``python -X utf8 -B tests/test_note_time_context_two_phase.py``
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
from engine.game_loop import Engine  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from coc.time_flow import TimeFlow  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _proposal_tools import PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__note_time_context"
MODULE_NAME = "time_flow"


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


class _FakeEngine:
    """只承载 _setup_core_tools 用到的 state / gateway（不构造完整 Engine）。"""


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(*, seed: bool = True, slot: str = "清晨") -> StateStore:
    store = StateStore()
    store.register_type("clock", version=1,
                        description="时间流：day/slot/year_note/season")
    store.set_round(1)
    if seed:
        store.set_data("clock", "now",
                       {"day": 1, "slot": slot, "year_note": None, "season": None},
                       source="test")
    return store


def build_gateway(store: StateStore):
    """走真实核心注册（Engine._setup_core_tools），再按 game_loop 口径设 writer。"""
    gateway = ToolGateway()
    module = TimeFlow()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 time_flow 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    engine = _FakeEngine()
    engine.state = store
    engine.gateway = gateway
    Engine._setup_core_tools(engine)
    return gateway, module, engine


def execute(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：handler 内写入归工具 owner（time_flow）。
            with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
                return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-note-time", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def clock_now(store: StateStore) -> dict:
    return store.get_data("clock", "now") or {}


# ============================================================
# N01 开关 0 旧路径 + 无 builder 旧路径
# ============================================================
def test_n01_switch_zero_old_path() -> None:
    print("-- N01 开关 0 / 无 builder：旧直接路径兼容 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _engine = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"year": "2018年", "season": "深秋"},
                      text="秋意渐浓，你推开木门。")
        after = snap(store)
        now = clock_now(store)
        check("N01 开关 0：旧路径直接写 clock.now（year_note+season）",
              before != after
              and now.get("year_note") == "2018年"
              and now.get("season") == "深秋"
              and now.get("day") == 1 and now.get("slot") == "清晨",
              brief({"res": res, "now": now}))
        check("N01 开关 0：返回形状逐字不变（updated/changed/now 四字段）",
              res.get("updated") is True
              and res.get("changed") == ["year_note", "season"]
              and res.get("now") == {"day": 1, "slot": "清晨",
                                     "year_note": "2018年", "season": "深秋"},
              brief(res))
        check("N01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("N01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 空参原文 / 截断 / 时钟不可用原文（旧路径 schema 行为不变）
        store2 = make_store()
        gateway2, _m2, _e2 = build_gateway(store2)
        before2 = snap(store2)
        empty = execute(gateway2, {}, text="没有锚定时间。")
        check("N01 开关 0：year/season 均为空时不写入（原文不变）",
              empty.get("updated") is False
              and empty.get("note")
              == "year 与 season 均为空，未写入（两参可独立可同时传入）。"
              and before2 == snap(store2),
              brief(empty))
        trunc = execute(gateway2, {"season": "深秋以后一直到初冬之前的漫长季节"})
        check("N01 开关 0：钳帽 note_context_max_chars（缺省 12）",
              trunc.get("updated") is True
              and len(clock_now(store2).get("season") or "") == 12
              and clock_now(store2).get("year_note") is None,
              brief(clock_now(store2)))

        store3 = make_store(seed=False)
        gateway3, _m3, _e3 = build_gateway(store3)
        missing = execute(gateway3, {"year": "2018年"},
                          text="时钟缺失。")
        check("N01 开关 0：时钟不可用错误原文不变",
              missing.get("error")
              == "时钟不可用（time_flow 禁用或未初始化），无法锚定时间上下文。"
              and store3.get_events() == [],
              brief(missing))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store4 = make_store()
        gateway4, _m4, _e4 = build_gateway(store4)
        before4 = snap(store4)
        res4 = execute(gateway4, {"year": "民国十七年", "season": "初冬"},
                       text="城里的梧桐叶落尽了。")
        check("N01 开关 1 无作用域（无 builder）：旧路径直接写状态",
              before4 != snap(store4)
              and res4.get("updated") is True
              and clock_now(store4).get("year_note") == "民国十七年"
              and clock_now(store4).get("season") == "初冬"
              and gateway4.current_proposal_scope() is None
              and gateway4.last_commit_report is None,
              brief({"res": res4, "now": clock_now(store4)}))


# ============================================================
# N02/N03 开关 1 提案不落盘 + 提交 year+season
# ============================================================
def test_n02_n03_proposal_and_commit() -> None:
    print("-- N02/N03 开关 1：提案不落盘 / 提交 year+season --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _engine = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你抬头看了看天色，深秋的风已经带了凉意。"
        before = snap(store)
        res = execute(gateway, {"year": "2018年", "season": "深秋"}, text=draft)
        after = snap(store)
        check("N02 提案期不落盘（StateStore 快照不变）",
              before == after and res.get("updated") is True,
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        now = clock_now(store)
        check("N02 clock.now 未落已提交状态（year_note/season 仍为空）",
              now.get("year_note") is None and now.get("season") is None
              and store.get_events() == [],
              brief(now))
        prop = scope.proposals[0] if scope.proposals else None
        check("N02 提案进入作用域，ops=单条 set_data(clock.now)",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops] == ["set_data"]
              and prop.ops[0].get("type") == "clock"
              and prop.ops[0].get("key") == "now"
              and (prop.ops[0].get("value") or {}).get("year_note") == "2018年"
              and (prop.ops[0].get("value") or {}).get("season") == "深秋"
              and prop.status == "proposed" and prop.tool == TOOL_NAME
              and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))

        report = gateway.commit_proposals(state=store, final_text=draft)
        receipt = report.committed[0] if report and report.committed else None
        now_after = clock_now(store)
        check("N03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("N03 提交落 clock.now：year_note+season 写入、day/slot 不变",
              now_after.get("year_note") == "2018年"
              and now_after.get("season") == "深秋"
              and now_after.get("day") == 1
              and now_after.get("slot") == "清晨",
              brief(now_after))
        check("N03 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes] == ["set_data"]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("N03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：仍只有 year / season
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("N03 工具 schema 不扩充（year/season，无 evidence/system_record）",
              names == ["season", "year"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# N04 回滚不落盘
# ============================================================
def test_n04_rollback() -> None:
    print("-- N04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _engine = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "深秋的雨打在窗棂上。"
        before = snap(store)
        execute(gateway, {"year": "2018年", "season": "深秋"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("N04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and clock_now(store).get("year_note") is None
              and clock_now(store).get("season") is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("N04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：回到提交前、不留 year/season
        store2 = make_store()
        gateway2, _m2, _e2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "入冬前的最后一场雨。"
        execute(gateway2, {"year": "2018年", "season": "深秋"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("N04 前置：提交后 year_note/season 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and clock_now(store2).get("year_note") == "2018年"
              and clock_now(store2).get("season") == "深秋",
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("N04 提交后 restore 回滚：clock 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# N05 读己写
# ============================================================
def test_n05_read_own_write() -> None:
    print("-- N05 开关 1：同轮 handler 读己写 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _engine = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "天色暗下来，你意识到已是深秋。"
        before = snap(store)
        r1 = execute(gateway, {"year": "2018年"}, text=draft)
        check("N05 第一次调用写入 year_note（结果 now 带 year_note）",
              r1.get("updated") is True
              and r1.get("changed") == ["year_note"]
              and (r1.get("now") or {}).get("year_note") == "2018年"
              and len(scope.proposals) == 1,
              brief(r1))
        r2 = execute(gateway, {"season": "深秋"}, text=draft)
        check("N05 第二次调用读到第一次提案（season 写入且保留 year_note）",
              r2.get("updated") is True
              and r2.get("changed") == ["season"]
              and (r2.get("now") or {}).get("year_note") == "2018年"
              and (r2.get("now") or {}).get("season") == "深秋"
              and len(scope.proposals) == 2,
              brief([r1, r2]))
        p2_now = (scope.proposals[1].ops[0].get("value")
                  if len(scope.proposals) > 1 else {}) or {}
        check("N05 第二次提案的 set_data 值含第一次写入的 year_note",
              p2_now.get("year_note") == "2018年"
              and p2_now.get("season") == "深秋"
              and p2_now.get("slot") == "清晨",
              brief(p2_now))
        check("N05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and clock_now(store).get("year_note") is None
              and clock_now(store).get("season") is None,
              brief(clock_now(store)))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        now_after = clock_now(store)
        check("N05 提交后两次写入按序落盘（year_note+season）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and now_after.get("year_note") == "2018年"
              and now_after.get("season") == "深秋",
              brief({"now": now_after,
                     "report": rep.public() if rep else None}))


# ============================================================
# N06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_n06_system_record_evidence() -> None:
    print("-- N06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _engine = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"year": "2018年", "season": "深秋"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("N06 草稿为空时提案证据仅有 system_record",
              res.get("updated") is True and prop is not None
              and len(evid) == 1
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
            state=store, final_text="深秋的风穿过街巷。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("N06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and clock_now(store).get("year_note") == "2018年"
              and clock_now(store).get("season") == "深秋",
              brief({"report": rep.public() if rep else None,
                     "now": clock_now(store)}))
        check("N06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2 = make_store()
        gateway2, _m2, _e2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "你想起这一年是二〇一八年。"
        execute(gateway2, {"year": "2018年"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        kinds2 = [a.kind for a in (prop2.evidence if prop2 else [])]
        evid2 = prop2.evidence if prop2 else []
        check("N06 草稿非空：叙事引文 + system_record 混合证据",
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
        check("N06 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 混合证据下提案仍提交？
        # 这里只锁定客观行为：提交按最终文本重解析叙事锚点，不声称语义判断。
        store3 = make_store()
        gateway3, _m3, _e3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "你想起这一年是二〇一八年。"
        execute(gateway3, {"year": "2018年"}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("N06 终稿改写：system_record 仍有效、叙事锚点标 stale",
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
# N07 owner 审计
# ============================================================
def test_n07_owner_audit() -> None:
    print("-- N07 开关 1：owner 审计记在 time_flow 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            gateway, module, _engine = build_gateway(store)
            state_access.register_module_writes(module.name, module.writes)
            scope = open_scope(gateway, store)
            draft = "深秋将尽，人们开始准备过冬。"
            execute(gateway, {"year": "2018年", "season": "深秋"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs if r.get("state_type") == "clock"]
            check("N07 工具归属仍是 time_flow（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("N07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("N07 set_data 审计记在 time_flow 名下（非 engine）",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("N07 提交后 year/season 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and clock_now(store).get("year_note") == "2018年"
                  and clock_now(store).get("season") == "深秋",
                  brief(clock_now(store)))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# N08 静态断言
# ============================================================
def test_n08_static_assertions() -> None:
    print("-- N08 静态断言：两支均迁移 / 旧路径保留 / schema 不改 / 无私有写口 --")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    handler = gl.split("def note_time_context", 1)[1].split("def _place_name_norm", 1)[0]
    note_loc = gl.split("def note_location", 1)[1].split("# 新游戏局", 1)[0]

    check("N08 两支注册后均声明 write_mode=proposal（不改注册位置/schema/source）",
          'self.gateway.register_tool(\n            "gen__note_time_context"' in gl
          and 'note_time_context, source="trunk")' in gl
          and 'self.gateway.set_tool_write_mode("gen__note_time_context", '
              '"proposal")' in gl
          and 'self.gateway.register_tool(\n                "gen__note_location"' in gl
          and 'note_location, source="trunk")' in gl
          and 'self.gateway.set_tool_write_mode("gen__note_location", '
              '"proposal")' in gl
          and gl.count("set_tool_write_mode(") == 2)
    check("N08 owner 归属未改（仍 set_tool_owner → time_flow）",
          'self.gateway.set_tool_owner("gen__note_time_context", "time_flow")' in gl)
    check("N08 handler 有 builder 分支（current_builder/get_data/set_data）",
          "builder = tool_proposal.current_builder()" in handler
          and 'builder.get_data("clock", "now", None)' in handler
          and 'builder.set_data("clock", "now", now)' in handler)
    check("N08 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("N08 无 builder 旧路径逐字保留",
          'now = self.state.get_data("clock", "now", None)' in handler
          and 'self.state.set_data("clock", "now", now, source="trunk")' in handler)
    check("N08 note_location 已迁移（builder 读写 / 证据 / 无 builder 旧路径保留）",
          "builder = tool_proposal.current_builder()" in note_loc
          and 'builder.get_data("clock", "now", None)' in note_loc
          and 'builder.list_entities(only_world=False)' in note_loc
          and 'builder.set_data("clock", "now", now)' in note_loc
          and "builder.add_system_record()" in note_loc
          and "if builder.draft_text:" in note_loc
          and "builder.add_evidence(builder.draft_text)" in note_loc
          and 'now = self.state.get_data("clock", "now", None)' in note_loc
          and 'self.state.set_data("clock", "now", now, source="trunk")' in note_loc
          and 'self.gateway.set_tool_owner("gen__note_location", "time_flow")' in note_loc
          and 'self.gateway.set_tool_write_mode("gen__note_location", "proposal")' in note_loc)
    schema_block = gl.split('"gen__note_time_context",', 1)[1].split(
        'note_time_context, source="trunk")', 1)[0]
    check("N08 工具 schema 未扩充（仅 year/season，无 evidence/system_record）",
          '"year"' in schema_block and '"season"' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("N08 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "_events" not in handler)
    # 其他生产工具未迁移：期望清单集中在 tests/_proposal_tools.py
    hits = []
    for folder in ("coc", "modules"):
        for path in (ROOT / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if 'write_mode="proposal"' in text:
                hits.append(f"{folder}/{path.name}")
    check("N08 未迁移其他生产工具（仅 major_event / social_rapport / time_flow 声明 proposal）",
          sorted(hits) == sorted(PROPOSAL_TOOL_FILES),
          brief(hits))
    check("N08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("N08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("时间切片生产工具两阶段迁移 gen__note_time_context（time_flow）：")
    test_n01_switch_zero_old_path()
    test_n02_n03_proposal_and_commit()
    test_n04_rollback()
    test_n05_read_own_write()
    test_n06_system_record_evidence()
    test_n07_owner_audit()
    test_n08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
