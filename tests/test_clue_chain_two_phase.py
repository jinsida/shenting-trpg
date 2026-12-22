# -*- coding: utf-8 -*-
"""线索工具两阶段迁移：gen__register_clue（clue_chain）验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
C01 开关 0 / 无 builder：旧直接路径逐字兼容（直接落 clue board + event、
    前置/上限/实体引用拒绝原文不变、反线索分层语义保留）；开关 1 无作用域仍走旧路径；
C02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
C03 开关 1：S6 提交落 clue board + event（StateStore 公开写口、回执、writer/证据）；
C04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
C05 开关 1：读己写（同轮前序提案的线索板可见；pending 实体引用可见）；
C06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
C07 开关 1：owner 审计（提交写入记在 clue_chain 名下）；
C08 静态断言：只迁移该工具；on_round_end / on_player_input 不改；schema 不扩充；
    无私有写口。

运行：``python -X utf8 -B tests/test_clue_chain_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观校验与原子提交，不判叙事、不改正文；
· 剃刀 / 唯一写口：复用 StateStore 公开写口与 snapshot/restore，不新增写口/通用层；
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
from coc.clue_chain import ClueChain  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__register_clue"
MODULE_NAME = "clue_chain"
CFG = config.TUNABLE["clue_chain"]
LIMIT_TEXT = f"本轮线索登记已达上限（{CFG['max_clues_per_round']}），请勿一次倾倒过多线索。"
ENTITY_MISSING_TEXT = "引用冲突：实体 npc_missing 未注册。"
PREREQ_TEXT = "前置线索尚未登记：不存在的线索。线索网只能从已发现节点生长。"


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
    module = ClueChain()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 clue_chain 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "clue-test", 0)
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
               sid: str = "s-clue", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def event_of(store: StateStore, index: int = 0) -> dict:
    events = store.get_events()
    return events[index] if len(events) > index else {}


# ============================================================
# C01 开关 0 旧路径 + 无 builder 旧路径 + 拒绝语义
# ============================================================
def test_c01_switch_zero_old_path() -> None:
    print("-- C01 开关 0 / 无 builder：旧直接路径与拒绝语义 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        npc_id = store.create_entity("npc", {"core": {"name": "老周"}}, source="test")
        before = snap(store)
        res = execute(gateway, {"name": "血迹", "content": "地板缝里有干涸的血迹",
                                "linked_entity": npc_id}, text="你在门后发现了血迹。")
        after = snap(store)
        board = store.get_data("clue", "board") or {}
        clue1 = board.get("clue_1") or {}
        check("C01 开关 0：旧路径直接落 clue board",
              before != after and res.get("registered") is True
              and res.get("clue_id") == "clue_1"
              and res.get("note") == "已入线索板。"
              and clue1.get("name") == "血迹"
              and clue1.get("content") == "地板缝里有干涸的血迹"
              and clue1.get("prereqs") == []
              and clue1.get("is_counter") is False
              and clue1.get("counter_layer") == ""
              and clue1.get("linked_entity") == npc_id
              and clue1.get("round") == 1,
              brief({"res": res, "board": board}))
        ev = event_of(store)
        check("C01 开关 0：event 字段不变（actor/target/action/detail/round）",
              ev.get("actor") == "线索链"
              and ev.get("target") == "线索板"
              and ev.get("action") == "线索登记"
              and ev.get("detail") == "血迹"
              and ev.get("round") == 1,
              brief(ev))
        check("C01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("C01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 反线索分层语义保留（缺省 mislead；undercurrent 另起一轮/库验证）
        res2 = execute(gateway, {"name": "假信", "is_counter": True},
                       text="信上写着错误的地名。")
        # 此时本轮已有 2 条 → 上限拒绝
        res4 = execute(gateway, {"name": "第三条"}, text="又一条线索。")
        board = store.get_data("clue", "board") or {}
        check("C01 旧路径：反线索缺省 mislead + note/event 语义保留",
              res2.get("clue_id") == "clue_2"
              and res2.get("note") == "已入线索板。反线索已标记（误导面：玩家可能先信以为真。）"
              and board.get("clue_2", {}).get("is_counter") is True
              and board.get("clue_2", {}).get("counter_layer") == "mislead"
              and event_of(store, 1).get("detail") == "假信（反线索·mislead）",
              brief({"r2": res2, "board": board, "events": store.get_events()}))
        check("C01 旧路径：本轮上限拒绝原文不变且不写",
              res4 == {"registered": False, "error": LIMIT_TEXT}
              and len(store.get_data("clue", "board") or {}) == 2,
              brief(res4))

        # undercurrent 反线索在独立库验证（同轮上限为 2）
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        res3 = execute(gateway3, {"name": "暗流低语", "is_counter": True,
                                  "counter_layer": "undercurrent"},
                       text="有人在水边低声数着名字。")
        board3 = store3.get_data("clue", "board") or {}
        check("C01 旧路径：undercurrent 反线索保留",
              res3.get("clue_id") == "clue_1"
              and res3.get("note") == "已入线索板。反线索已标记（暗流因子：可作暗流涌动素材。）"
              and board3.get("clue_1", {}).get("counter_layer") == "undercurrent"
              and event_of(store3).get("detail") == "暗流低语（反线索·undercurrent）",
              brief({"res": res3, "board": board3}))

        # 前置线索缺失：拒绝原文不变、不写
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        before_rej = snap(store2)
        rej_pre = execute(gateway2, {"name": "结论", "prereqs": ["不存在的线索"]},
                          text="你推测出结论。")
        check("C01 旧路径：前置线索缺失拒绝原文不变且不写",
              rej_pre == {"registered": False, "error": PREREQ_TEXT,
                          "known_clues": []}
              and snap(store2) == before_rej,
              brief(rej_pre))

        # 实体引用缺失：拒绝原文不变、不写
        rej_ent = execute(gateway2, {"name": "伪线索", "linked_entity": "npc_missing"},
                          text="你觉得有人在说谎。")
        check("C01 旧路径：实体引用缺失拒绝原文不变且不写",
              rej_ent == {"registered": False, "error": ENTITY_MISSING_TEXT}
              and snap(store2) == before_rej,
              brief(rej_ent))

        # 非反线索时 counter_layer 清空
        ok_plain = execute(gateway2, {"name": "普通线索", "counter_layer": "undercurrent"},
                           text="你记下了普通线索。")
        board2 = store2.get_data("clue", "board") or {}
        check("C01 旧路径：非反线索 counter_layer 清空",
              ok_plain.get("registered") is True
              and board2.get("clue_1", {}).get("counter_layer") == ""
              and board2.get("clue_1", {}).get("is_counter") is False,
              brief(board2))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5 = make_store()
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        before5 = snap(store5)
        res5 = execute(gateway5, {"name": "无域线索"}, text="潮水拍打礁石。")
        board5 = store5.get_data("clue", "board") or {}
        check("C01 开关 1 无作用域（无 builder）：旧路径直接写 board/event",
              before5 != snap(store5)
              and res5.get("registered") is True
              and board5.get("clue_1", {}).get("name") == "无域线索"
              and event_of(store5).get("detail") == "无域线索"
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief({"res": res5, "board": board5}))


# ============================================================
# C02/C03 开关 1 提案不落盘 + 提交 board/event
# ============================================================
def test_c02_c03_proposal_and_commit() -> None:
    print("-- C02/C03 开关 1：提案不落盘 / 提交 board + event --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        npc_id = store.create_entity("npc", {"core": {"name": "老周"}}, source="test")
        scope = open_scope(gateway, store)
        draft = "你听见暗处有人提起潮水。"
        before = snap(store)
        res = execute(gateway, {"name": "血迹", "content": "地板缝里有干涸的血迹",
                                "linked_entity": npc_id}, text=draft)
        after = snap(store)
        check("C02 提案期不落盘（StateStore 快照不变）",
              before == after and res.get("registered") is True
              and res.get("clue_id") == "clue_1"
              and res.get("note") == "已入线索板。",
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("C02 clue / event_log 均未落已提交状态",
              store.get_data("clue", "board") is None
              and store.get_events() == [],
              brief({"board": store.get_data("clue", "board"),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        op_board = (prop.ops[0].get("value") or {}) if prop and prop.ops else {}
        check("C02 提案进入作用域，ops=set_data → append_event",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "append_event"]
              and prop.ops[0].get("type") == "clue"
              and prop.ops[0].get("key") == "board"
              and op_board.get("clue_1", {}).get("name") == "血迹"
              and op_board.get("clue_1", {}).get("linked_entity") == npc_id
              and prop.ops[1].get("actor") == "线索链"
              and prop.ops[1].get("target") == "线索板"
              and prop.ops[1].get("action") == "线索登记"
              and prop.ops[1].get("detail") == "血迹"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("C02 提案证据绑定当前草稿 + system_record",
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
        check("C03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        board = store.get_data("clue", "board") or {}
        check("C03 提交落 clue board（字段齐全）",
              board.get("clue_1", {}).get("id") == "clue_1"
              and board.get("clue_1", {}).get("name") == "血迹"
              and board.get("clue_1", {}).get("content") == "地板缝里有干涸的血迹"
              and board.get("clue_1", {}).get("linked_entity") == npc_id
              and board.get("clue_1", {}).get("round") == 1,
              brief(board))
        check("C03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "线索链"
              and event_of(store).get("target") == "线索板"
              and event_of(store).get("action") == "线索登记"
              and event_of(store).get("detail") == "血迹"
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("C03 回执记录工具/writer/writes/证据",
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
        check("C03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：参数保持原字段，无 evidence/system_record
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("C03 工具 schema 不扩充（原 6 参数，无 evidence/system_record）",
              names == sorted(["name", "content", "prereqs", "is_counter",
                               "counter_layer", "linked_entity"])
              and (params or {}).get("required") == ["name"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# C04 回滚不落盘
# ============================================================
def test_c04_rollback() -> None:
    print("-- C04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "潮声里夹着不属于海的低语。"
        before = snap(store)
        execute(gateway, {"name": "低语"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("C04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("clue", "board") is None
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("C04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 board/events
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "礁石后面有东西动了一下。"
        execute(gateway2, {"name": "礁石异动"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("C04 前置：提交后 board/events 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and (store2.get_data("clue", "board") or {}).get("clue_1", {})
              .get("name") == "礁石异动"
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("C04 提交后 restore 回滚：board/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# C05 读己写（线索板 + pending 实体引用）
# ============================================================
def test_c05_read_own_write() -> None:
    print("-- C05 开关 1：同轮 handler 读己写 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "码头的雾里有人数着脚步。"
        before = snap(store)
        r1 = execute(gateway, {"name": "血迹"}, text=draft)
        r2 = execute(gateway, {"name": "密信", "prereqs": ["血迹"]}, text=draft)
        r3 = execute(gateway, {"name": "第三条"}, text=draft)
        check("C05 第二次调用读到第一次提案（clue_2 + 前置命中）",
              r1.get("clue_id") == "clue_1" and r2.get("clue_id") == "clue_2"
              and r2.get("registered") is True
              and len(scope.proposals) == 2,
              brief({"r1": r1, "r2": r2, "r3": r3}))
        check("C05 读己写看到前序提案后上限拒绝（第三条不产提案）",
              r3 == {"registered": False, "error": LIMIT_TEXT}
              and len(scope.proposals) == 2,
              brief(r3))
        check("C05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("clue", "board") is None
              and store.get_events() == [])
        rep = gateway.commit_proposals(state=store, final_text=draft)
        board = store.get_data("clue", "board") or {}
        check("C05 提交后两条提案按序落盘（board 两条 + event 两条）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and board.get("clue_1", {}).get("name") == "血迹"
              and board.get("clue_2", {}).get("name") == "密信"
              and board.get("clue_2", {}).get("prereqs") == ["血迹"]
              and len(store.get_events()) == 2
              and [e.get("detail") for e in store.get_events()]
              == ["血迹", "密信"],
              brief({"board": board, "events": store.get_events(),
                     "report": rep.public() if rep else None}))

        # pending 实体引用：builder.get_entity 读到本作用域 create_entity 叠加
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        tid = scope2.allocate_temp_id("npc")
        pending = tool_proposal.ToolProposal(
            tool="probe__entity", writer="probe",
            session_id=scope2.session_id, round_no=scope2.round_no,
            ops=[{"op": "create_entity", "temp_id": tid, "etype": "npc",
                  "data": {"core": {"name": "临时人"}}}],
            temp_ids=[tid])
        scope2.add_proposal(pending)
        before2 = snap(store2)
        r5 = execute(gateway2, {"name": "临时线索", "linked_entity": tid},
                     text="码头尽头站着一个陌生身影。")
        board_ops = (scope2.proposals[1].ops[0].get("value") or {}) \
            if len(scope2.proposals) > 1 else {}
        check("C05 pending 实体引用经 builder 视图可见（不误拒）",
              r5.get("registered") is True
              and r5.get("clue_id") == "clue_1"
              and board_ops.get("clue_1", {}).get("linked_entity") == tid
              and store2.get_entity(tid) is None
              and store2.get_data("clue", "board") is None
              and before2 == snap(store2),
              brief({"r5": r5, "board_ops": board_ops,
                     "store_entity": store2.get_entity(tid)}))


# ============================================================
# C06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_c06_system_record_evidence() -> None:
    print("-- C06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"name": "暗号"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("C06 草稿为空时提案证据仅有 system_record",
              res.get("registered") is True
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
        check("C06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and (store.get_data("clue", "board") or {})
              .get("clue_1", {}).get("name") == "暗号",
              brief({"report": rep.public() if rep else None,
                     "board": store.get_data("clue", "board")}))
        check("C06 回执记录 system_record（kind/record_id/record_tool/active）",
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
        execute(gateway2, {"name": "海雾中的低语"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("C06 草稿非空：叙事引文 + system_record 混合证据",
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
        check("C06 混合证据提交成功（无 evidence_* 拒绝）",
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
        execute(gateway3, {"name": "刻痕"}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("C06 终稿改写：system_record 仍有效、叙事锚点标 stale",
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
# C07 owner 审计
# ============================================================
def test_c07_owner_audit() -> None:
    print("-- C07 开关 1：owner 审计记在 clue_chain 名下 --")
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
            draft = "暗潮在码头下翻了个身。"
            execute(gateway, {"name": "潮声"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs
                        if r.get("state_type") == "clue"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("C07 工具归属仍是 clue_chain（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("C07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("C07 set_data 审计记在 clue_chain 名下（非 engine）",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("C07 append_event 审计记在 clue_chain 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("C07 提交后 clue board 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and (store.get_data("clue", "board") or {})
                  .get("clue_1", {}).get("name") == "潮声",
                  brief(store.get_data("clue", "board")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# C08 静态断言
# ============================================================
def test_c08_static_assertions() -> None:
    print("-- C08 静态断言：只迁移这一支 / on_round_end 不改 / schema 不改 / 无私有写口 --")
    source = (ROOT / "coc" / "clue_chain.py").read_text(encoding="utf-8")
    handler = source.split("def register_clue(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1]
    on_player_input = source.split("def on_player_input", 1)[1].split(
        "def on_round_end", 1)[0]
    schema_block = source.split('name="gen__register_clue",', 1)[1].split(
        "handler=register_clue,", 1)[0]

    check("C08 gen__register_clue 以 write_mode=\"proposal\" 注册",
          'write_mode="proposal"' in source
          and "handler=register_clue," in source)
    check("C08 handler 有 builder 分支（读 board/entity、写 board/append_event）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and 'builder.get_data("clue", "board", {})' in handler
          and "builder.get_entity(linked)" in handler
          and 'builder.set_data("clue", "board", board)' in handler
          and 'builder.append_event(' in handler
          and '"线索链", "线索板", "线索登记",' in handler)
    check("C08 builder 分支轮次取 builder.scope.round_no",
          "round_now = builder.scope.round_no" in handler)
    check("C08 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("C08 无 builder 旧路径逐字保留",
          'board = ctx.state.get_data("clue", "board", {}) or {}' in handler
          and "round_now = ctx.state.get_round()" in handler
          and "ctx.state.get_entity(linked)" in handler
          and 'ctx.state.set_data("clue", "board", board, source=self.name)' in handler
          and 'ctx.state.append_event(\n                "线索链", "线索板", "线索登记",' in handler)
    check("C08 上限/前置/实体引用拒绝原文两路一致",
          handler.count("本轮线索登记已达上限（{cfg['max_clues_per_round']}），") == 2
          and handler.count("前置线索尚未登记：{'、'.join(missing)}。线索网只能从已发现节点生长。") == 2
          and handler.count('引用冲突：实体 {linked} 未注册。') == 2)
    check("C08 反线索分层语义两路一致",
          handler.count('counter_layer not in ("mislead", "undercurrent")') == 2
          and handler.count("误导面：玩家可能先信以为真。") == 2
          and handler.count("暗流因子：可作暗流涌动素材。") == 2)
    check("C08 on_round_end 未被本支改动（仍直接写、无 builder）",
          "current_proposal_builder" not in on_round_end
          and "builder." not in on_round_end
          and 'ctx.state.get_data("clue", "board", {})' in on_round_end
          and 'ctx.state.write_foundation(\n            "clue_board",' in on_round_end)
    check("C08 on_player_input 未被本支改动（仍直接读、无 builder）",
          "current_proposal_builder" not in on_player_input
          and "builder." not in on_player_input
          and 'ctx.state.get_data("clue", "board", {})' in on_player_input)
    check("C08 工具 schema 未扩充（原参数，无 evidence/system_record）",
          '"name"' in schema_block and '"content"' in schema_block
          and '"prereqs"' in schema_block and '"is_counter"' in schema_block
          and '"counter_layer"' in schema_block and '"linked_entity"' in schema_block
          and '"required": ["name"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("C08 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in source and "_events" not in source)
    check("C08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("C08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("线索工具两阶段迁移 gen__register_clue（clue_chain）：")
    test_c01_switch_zero_old_path()
    test_c02_c03_proposal_and_commit()
    test_c04_rollback()
    test_c05_read_own_write()
    test_c06_system_record_evidence()
    test_c07_owner_audit()
    test_c08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
