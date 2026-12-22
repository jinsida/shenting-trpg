# -*- coding: utf-8 -*-
"""extraction 临时记忆工具两阶段迁移：gen__note_temp 验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
N01 开关 0 / 无 builder：旧直接路径逐字兼容（直接落 extraction.temp +
    temp_counter、计数/ID 顺延、60 字截断、kind 缺省与保留、空内容拒绝原文、
    返回形状不变）；开关 1 无作用域仍走旧路径；
N02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
N03 开关 1：S6 提交落 extraction.temp_counter + extraction.temp（公开写口、回执、
    writer/证据）；不写事件；
N04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
N05 开关 1：读己写（两次调用顺延 note_1→note_2、读前序提案；基线计数/ID 顺延；
    轮次取 builder.scope.round_no）；
N06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
N07 开关 1：owner 审计（提交写入记在 structured_extraction 名下）；
N08 开关 1：拒绝语义（空内容）不产提案、不写；截断/计数/ID 保留；
N09 静态断言：gen__note_temp 以集中计数校验；query 与
    on_round_end 不改；不新增 builder op；schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_note_temp_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观登记与原子提交，不判叙事、不改正文；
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
from coc.structured_extraction import StructuredExtraction  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_COUNTS, PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__note_temp"
MODULE_NAME = "structured_extraction"
NOTE = "已写入临时记忆（仅当前模组有效，到期清除；被引用后可升级为正式提取）。"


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
    module = StructuredExtraction()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "note-temp-test", 0)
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
               sid: str = "s-note-temp", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


# ============================================================
# N01 开关 0 旧路径 + 无 builder 旧路径 + 计数/截断/空内容语义
# ============================================================
def test_n01_switch_zero_old_path() -> None:
    print("-- N01 开关 0 / 无 builder：旧直接路径与计数/截断/拒绝语义 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"text": "  血迹从左厢房延伸到后门  "},
                      text="你发现血迹。")
        temp = store.get_data("extraction", "temp") or []
        check("N01 开关 0：旧路径直接落 temp_counter + temp、返回形状不变",
              before != snap(store)
              and res == {"allowed": True, "status": "registered",
                          "note_id": "note_1", "note": NOTE}
              and store.get_data("extraction", "temp_counter") == 1
              and temp == [{"id": "note_1", "round": 1, "kind": "观察",
                            "text": "血迹从左厢房延伸到后门", "refs": 0}],
              brief({"res": res, "temp": temp,
                     "counter": store.get_data("extraction", "temp_counter")}))
        check("N01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("N01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 计数/ID 顺延、kind 缺省与保留、返回值不变
        r2 = execute(gateway, {"text": "低语从墙后传来", "kind": "异常行为"},
                     text="你听见低语。")
        r3 = execute(gateway, {"text": "地图角落有铅笔字"}, text="你看到字迹。")
        temp = store.get_data("extraction", "temp") or []
        check("N01 旧路径：计数/ID 顺延（note_2/note_3）、kind 保留",
              r2 == {"allowed": True, "status": "registered",
                     "note_id": "note_2", "note": NOTE}
              and r3 == {"allowed": True, "status": "registered",
                         "note_id": "note_3", "note": NOTE}
              and store.get_data("extraction", "temp_counter") == 3
              and [t.get("id") for t in temp] == ["note_1", "note_2", "note_3"]
              and temp[1].get("kind") == "异常行为"
              and temp[2].get("kind") == "观察"
              and all(t.get("round") == 1 and t.get("refs") == 0 for t in temp),
              brief({"r2": r2, "r3": r3, "temp": temp}))

        # 60 字截断：尾部超出部分不落盘
        long_text = "长" * 80
        r4 = execute(gateway, {"text": long_text}, text="你记下一长段。")
        temp = store.get_data("extraction", "temp") or []
        check("N01 旧路径：text 先 strip 再截断 60 字",
              r4.get("note_id") == "note_4"
              and len(temp[-1].get("text") or "") == 60
              and temp[-1].get("text") == "长" * 60
              and store.get_data("extraction", "temp_counter") == 4,
              brief({"r4": r4, "last": temp[-1] if temp else None}))

        # 空内容 / 仅空白：原文拒绝、不写
        before_empty = snap(store)
        empty = execute(gateway, {"text": "   "}, text="你什么也没写。")
        blank = execute(gateway, {"text": ""}, text="你什么也没写。")
        check("N01 旧路径：空内容拒绝原文不变且不写",
              empty == {"allowed": False, "status": "rejected",
                        "reason": "内容不能为空。"}
              and blank == empty
              and snap(store) == before_empty,
              brief({"empty": empty, "blank": blank}))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5 = make_store()
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        before5 = snap(store5)
        res5 = execute(gateway5, {"text": "码头边的鞋印"}, text="你看见鞋印。")
        temp5 = store5.get_data("extraction", "temp") or []
        check("N01 开关 1 无作用域（无 builder）：旧路径直接写 temp/temp_counter",
              before5 != snap(store5)
              and res5.get("note_id") == "note_1"
              and store5.get_data("extraction", "temp_counter") == 1
              and temp5 == [{"id": "note_1", "round": 1, "kind": "观察",
                             "text": "码头边的鞋印", "refs": 0}]
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief({"res": res5, "temp": temp5}))


# ============================================================
# N02/N03 开关 1 提案不落盘 + 提交 temp_counter/temp
# ============================================================
def test_n02_n03_proposal_and_commit() -> None:
    print("-- N02/N03 开关 1：提案不落盘 / 提交 temp_counter + temp --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你注意到门框上有一道新鲜的刻痕。"
        before = snap(store)
        res = execute(gateway, {"text": "门框刻痕，三短一长",
                                "kind": "临时线索"}, text=draft)
        after = snap(store)
        check("N02 提案期不落盘（StateStore 快照不变）",
              before == after
              and res == {"allowed": True, "status": "registered",
                          "note_id": "note_1", "note": NOTE},
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("N02 extraction.temp / temp_counter 未落已提交状态",
              store.get_data("extraction", "temp") is None
              and store.get_data("extraction", "temp_counter") is None
              and store.get_events() == [],
              brief({"temp": store.get_data("extraction", "temp"),
                     "counter": store.get_data("extraction", "temp_counter")}))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        val_temp = (ops[1].get("value") if len(ops) > 1 else None) or []
        check("N02 提案进入作用域，ops=set_data(temp_counter) → set_data(temp)",
              len(scope.proposals) == 1 and prop is not None and len(ops) == 2
              and [op.get("op") for op in ops] == ["set_data", "set_data"]
              and ops[0].get("type") == "extraction"
              and ops[0].get("key") == "temp_counter"
              and ops[0].get("value") == 1
              and ops[1].get("type") == "extraction"
              and ops[1].get("key") == "temp"
              and val_temp == [{"id": "note_1", "round": 1,
                                "kind": "临时线索",
                                "text": "门框刻痕，三短一长", "refs": 0}]
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("N02 提案证据绑定当前草稿 + system_record",
              prop is not None
              and sorted(a.kind for a in evid)
              == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft
                      and a.status == "active" for a in evid)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop.intent_id
                      and a.status == "active" for a in evid),
              brief([a.public() for a in evid]))

        report = gateway.commit_proposals(state=store, final_text=draft)
        receipt = report.committed[0] if report and report.committed else None
        check("N03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("N03 提交落 temp_counter=1 + temp（字段齐全）",
              store.get_data("extraction", "temp_counter") == 1
              and store.get_data("extraction", "temp")
              == [{"id": "note_1", "round": 1, "kind": "临时线索",
                   "text": "门框刻痕，三短一长", "refs": 0}],
              brief({"temp": store.get_data("extraction", "temp"),
                     "counter": store.get_data("extraction", "temp_counter")}))
        check("N03 note_temp 不写事件（event_log 为空）",
              store.get_events() == [], brief(store.get_events()))
        check("N03 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "set_data"]
              and [w.get("key") for w in receipt.writes]
              == ["temp_counter", "temp"]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("N03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：仍只有 text/kind
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("N03 工具 schema 不扩充（原 2 参数，无 evidence/system_record）",
              names == ["kind", "text"]
              and (params or {}).get("required") == ["text"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text
              and "proposal" not in schema_text,
              brief({"names": names}))


# ============================================================
# N04 回滚不落盘
# ============================================================
def test_n04_rollback() -> None:
    print("-- N04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "纸条被他攥在手里。"
        before = snap(store)
        execute(gateway, {"text": "纸条上有焦痕"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("N04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("extraction", "temp") is None
              and store.get_data("extraction", "temp_counter") is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("N04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：回到提交前、不留 temp/counter
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "你把纸条塞回口袋。"
        execute(gateway2, {"text": "纸条背面有日期"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("N04 前置：提交后 temp_counter/temp 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("extraction", "temp_counter") == 1
              and (store2.get_data("extraction", "temp") or [{}])[0]
              .get("text") == "纸条背面有日期",
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("N04 提交后 restore 回滚：temp/counter 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and store2.get_data("extraction", "temp") is None
              and store2.get_data("extraction", "temp_counter") is None
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# N05 读己写（temp 叠加 / 计数-ID 顺延 / 基线延续 / 轮次）
# ============================================================
def test_n05_read_own_write() -> None:
    print("-- N05 开关 1：同作用域读己写 / 计数-ID / 基线 / 轮次 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你在门边发现了两处痕迹。"
        before = snap(store)
        r1 = execute(gateway, {"text": "第一条：门框刻痕"}, text=draft)
        r2 = execute(gateway, {"text": "第二条：地面湿脚印"}, text=draft)
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        val2 = (prop2.ops[1].get("value") if prop2 and len(prop2.ops) > 1
                else None) or []
        check("N05 第二次调用读到第一次提案（note_1 顺延到 note_2）",
              r1.get("note_id") == "note_1"
              and r2.get("note_id") == "note_2"
              and len(scope.proposals) == 2
              and len(val2) == 2
              and (val2[0] or {}).get("text") == "第一条：门框刻痕"
              and (val2[1] or {}).get("text") == "第二条：地面湿脚印"
              and (prop2.ops[0].get("value") if prop2 and prop2.ops
                   else None) == 2,
              brief({"r1": r1, "r2": r2, "val2": val2}))
        check("N05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("extraction", "temp") is None
              and store.get_data("extraction", "temp_counter") is None)
        rep = gateway.commit_proposals(state=store, final_text=draft)
        temp = store.get_data("extraction", "temp") or []
        check("N05 提交后两条提案按序落盘（temp 两条 + counter=2）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and store.get_data("extraction", "temp_counter") == 2
              and [t.get("id") for t in temp] == ["note_1", "note_2"]
              and [t.get("text") for t in temp]
              == ["第一条：门框刻痕", "第二条：地面湿脚印"],
              brief({"temp": temp, "report": rep.public() if rep else None}))

        # 基线已有计数/条目：n = 基线 temp_counter + 1，旧条目保留
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        store3.set_data(
            "extraction", "temp_counter", 4, source="test")
        store3.set_data(
            "extraction", "temp",
            [{"id": "note_2", "round": 1, "kind": "观察",
              "text": "旧条目", "refs": 0}], source="test")
        scope3 = open_scope(gateway3, store3, round_no=5)
        before3 = snap(store3)
        r3 = execute(gateway3, {"text": "第五条"}, text="你记下第五条。")
        prop3 = scope3.proposals[0] if scope3.proposals else None
        val3 = (prop3.ops[1].get("value") if prop3 and len(prop3.ops) > 1
                else None) or []
        check("N05 基线计数 4 → note_5；旧条目保留；轮次取 scope.round_no",
              r3.get("note_id") == "note_5"
              and prop3 is not None
              and (prop3.ops[0].get("value") if prop3.ops else None) == 5
              and len(val3) == 2
              and (val3[0] or {}).get("text") == "旧条目"
              and (val3[1] or {}).get("id") == "note_5"
              and (val3[1] or {}).get("round") == 5
              and store3.get_round() == 1
              and before3 == snap(store3)
              and store3.get_data("extraction", "temp_counter") == 4,
              brief({"r3": r3, "val3": val3, "store_round": store3.get_round()}))
        rep3 = gateway3.commit_proposals(state=store3, final_text="你记下第五条。")
        temp3 = store3.get_data("extraction", "temp") or []
        check("N05 提交后 note_5 落地、旧条目保留、round=5",
              rep3 is not None and rep3.rolled_back is False
              and store3.get_data("extraction", "temp_counter") == 5
              and [t.get("id") for t in temp3] == ["note_2", "note_5"]
              and temp3[1].get("round") == 5
              and temp3[0].get("text") == "旧条目",
              brief({"temp3": temp3}))


# ============================================================
# N06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_n06_system_record_evidence() -> None:
    print("-- N06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"text": "暗处有轻微响动"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("N06 草稿为空时提案证据仅有 system_record",
              res.get("note_id") == "note_1"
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
            state=store, final_text="黑暗里传来一声轻响。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("N06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and (store.get_data("extraction", "temp") or [{}])[0]
              .get("text") == "暗处有轻微响动"
              and store.get_data("extraction", "temp_counter") == 1,
              brief({"report": rep.public() if rep else None,
                     "temp": store.get_data("extraction", "temp")}))
        check("N06 回执记录 system_record（kind/record_id/record_tool/active）",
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
        draft2 = "门缝下塞着一张折过的纸。"
        execute(gateway2, {"text": "纸上有折痕"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("N06 草稿非空：叙事引文 + system_record 混合证据",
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
        check("N06 混合证据提交成功（无 evidence_* 拒绝）",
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
        draft3 = "墙角的灰尘被蹭掉了。"
        execute(gateway3, {"text": "墙角灰尘被蹭掉"}, text=draft3)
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
                      for a in anchors3)
              and store3.get_data("extraction", "temp_counter") == 1,
              brief({"receipt_ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# N07 owner 审计
# ============================================================
def test_n07_owner_audit() -> None:
    print("-- N07 开关 1：owner 审计记在 structured_extraction 名下 --")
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
            draft = "刻痕在灯下泛着湿光。"
            execute(gateway, {"text": "刻痕泛湿光"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs
                        if r.get("state_type") == "extraction"]
            check("N07 工具归属仍是 structured_extraction（注册/owner 未改）",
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
            check("N07 set_data 审计记在 structured_extraction 名下（两条）",
                  len(set_recs) == 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("N07 提交后 temp/temp_counter 已落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and store.get_data("extraction", "temp_counter") == 1
                  and (store.get_data("extraction", "temp") or [{}])[0]
                  .get("text") == "刻痕泛湿光",
                  brief({"temp": store.get_data("extraction", "temp")}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# N08 开关 1 拒绝语义不产提案（空内容 / 截断 / 计数）
# ============================================================
def test_n08_rejections_in_proposal_mode() -> None:
    print("-- N08 开关 1：空内容拒绝不产提案 / 截断与计数保留 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        rej_empty = execute(gateway, {"text": ""}, text="你什么也没写。")
        rej_blank = execute(gateway, {"text": "   "}, text="你什么也没写。")
        rej_nl = execute(gateway, {"text": "\n\t "}, text="你什么也没写。")
        check("N08 空内容拒绝原文两路一致、不产提案不写",
              rej_empty == {"allowed": False, "status": "rejected",
                            "reason": "内容不能为空。"}
              and rej_blank == rej_empty and rej_nl == rej_empty
              and scope.proposals == []
              and before == snap(store)
              and store.get_data("extraction", "temp") is None
              and store.get_data("extraction", "temp_counter") is None,
              brief({"empty": rej_empty, "blank": rej_blank,
                     "proposals": len(scope.proposals)}))

        # 成功调用：60 字截断 + 计数顺延 + 拒绝后仍可提案
        long_text = "长" * 80
        r1 = execute(gateway, {"text": long_text}, text="你记下一长段。")
        r2 = execute(gateway, {"text": "第二条", "kind": "对话信息"},
                     text="你又记下一条。")
        prop1 = scope.proposals[0] if scope.proposals else None
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        val1 = (prop1.ops[1].get("value") if prop1 and len(prop1.ops) > 1
                else None) or []
        val2 = (prop2.ops[1].get("value") if prop2 and len(prop2.ops) > 1
                else None) or []
        check("N08 拒绝后合法调用可提案：截断 60 / 计数顺延 / kind 保留",
              r1.get("note_id") == "note_1" and r2.get("note_id") == "note_2"
              and len(scope.proposals) == 2
              and len(val1) == 1
              and len(val1[0].get("text") or "") == 60
              and val1[0].get("text") == "长" * 60
              and val1[0].get("kind") == "观察"
              and len(val2) == 2
              and val2[1].get("text") == "第二条"
              and val2[1].get("kind") == "对话信息"
              and (prop2.ops[0].get("value") if prop2.ops else None) == 2,
              brief({"r1": r1, "r2": r2,
                     "prop1": prop1.public() if prop1 else None,
                     "prop2": prop2.public() if prop2 else None}))
        check("N08 提案期不落盘（StateStore 仍为空）",
              before == snap(store)
              and store.get_data("extraction", "temp") is None
              and store.get_data("extraction", "temp_counter") is None)
        rep = gateway.commit_proposals(state=store, final_text="你记下了一长段。")
        temp = store.get_data("extraction", "temp") or []
        check("N08 提交后截断/计数/ID 落地",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and store.get_data("extraction", "temp_counter") == 2
              and [t.get("id") for t in temp] == ["note_1", "note_2"]
              and temp[0].get("text") == "长" * 60
              and temp[1].get("kind") == "对话信息",
              brief({"temp": temp,
                     "report": rep.public() if rep else None}))


# ============================================================
# N09 静态断言
# ============================================================
def test_n09_static_assertions() -> None:
    print("-- N09 静态断言：只迁移 note_temp / 其他工具不改 / schema 不改 --")
    source = (ROOT / "coc" / "structured_extraction.py").read_text(encoding="utf-8")
    handler = source.split("def note_temp(args: dict) -> dict:", 1)[1].split(
        "        # ---- 内容查询", 1)[0]
    builder_block = handler.split("if builder is not None:", 1)[1].split(
        '            temp = ctx.state.get_data("extraction", "temp", []) or []',
        1)[0]
    acquire_block = source.split(
        "def acquire_item(args: dict) -> dict:", 1)[1].split(
        "def use_ammo(args: dict) -> dict:", 1)[0]
    query_block = source.split(
        "def query_content(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1].split(
        "def _inject_archive", 1)[0]
    on_player_input = source.split("def on_player_input", 1)[1].split(
        "def on_round_end", 1)[0]
    schema_block = source.split('name="gen__note_temp",', 1)[1].split(
        "handler=note_temp,", 1)[0]

    check("N09 gen__note_temp 以 write_mode=\"proposal\" 注册（同模块集中计数）",
          'handler=note_temp,\n            write_mode="proposal")' in source
          and source.count('write_mode="proposal"')
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and 'handler=register_content,\n            write_mode="proposal")'
          in source,
          brief({"proposal_decl": source.count('write_mode="proposal"')}))
    check("N09 handler 有 builder 分支（temp/temp_counter 只经 builder）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and 'builder.get_data("extraction", "temp", []) or []' in handler
          and 'builder.get_data("extraction", "temp_counter", 0) or 0' in handler
          and 'builder.set_data("extraction", "temp_counter", n)' in handler
          and 'builder.set_data("extraction", "temp", temp)' in handler
          and "ctx.state" not in builder_block,
          brief(builder_block[:320]))
    check("N09 builder 分支轮次取 builder.scope.round_no",
          "builder.scope.round_no" in handler
          and "ctx.state.get_round()" in handler)
    check("N09 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("N09 无 builder 旧路径逐字保留",
          'temp = ctx.state.get_data("extraction", "temp", []) or []' in handler
          and 'ctx.state.get_data("extraction", "temp_counter", 0)' in handler
          and 'ctx.state.set_data("extraction", "temp_counter", n, source=self.name)'
          in handler
          and 'ctx.state.set_data("extraction", "temp", temp, source=self.name)'
          in handler
          and '"round": ctx.state.get_round(),' in handler)
    check("N09 空内容拒绝原文两路一致（共享前置守卫）",
          handler.count('return {"allowed": False, "status": "rejected", '
                        '"reason": "内容不能为空。"}') == 1
          and handler.index('内容不能为空。')
          < handler.index("current_proposal_builder()"))
    check("N09 截断/计数/ID/返回形状两路一致",
          handler.count('text = (args.get("text") or "").strip()[:60]') == 1
          and handler.count(
              'int(builder.get_data("extraction", "temp_counter", 0) or 0) + 1')
          + handler.count(
              'int(ctx.state.get_data("extraction", "temp_counter", 0) or 0) + 1')
          == 2
          and handler.count('"kind": args.get("kind", "观察")') == 2
          and handler.count('"refs": 0') == 2
          and handler.count('return {"allowed": True, "status": "registered", '
                            '"note_id": f"note_{n}",') == 2
          and handler.count(
              '"note": "已写入临时记忆（仅当前模组有效，到期清除；被引用后可升级为正式提取）。"}')
          == 2)
    check("N09 不新增 builder op / 不碰 identity/add_tag/placement",
          "create_entity" not in handler
          and "update_entity" not in handler
          and "set_entity_field" not in handler
          and "write_foundation" not in handler
          and "add_tag" not in handler
          and "set_placement" not in handler
          and "add_entry" not in handler
          and "_write_identity_entry" not in handler
          and "append_event" not in handler)
    check("N09 query 未迁移（acquire_item/use_ammo 另行迁移）",
          "current_proposal_builder" not in query_block
          and "builder." not in query_block)
    check("N09 其他工具/钩子未迁移（全文件 current_proposal_builder 集中计数）",
          source.count("current_proposal_builder()")
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and "current_proposal_builder" not in on_round_end
          and "builder." not in on_round_end
          and "current_proposal_builder" not in on_player_input
          and 'ctx.state.get_data("extraction", "temp", [])' in on_round_end
          and '_try_upgrade(ctx' in on_round_end
          and 'ctx.state.set_data("extraction", "temp", keep, source=self.name)'
          in on_round_end)
    check("N09 工具 schema 未扩充（原 text/kind 参数，无 evidence/system_record）",
          '"text"' in schema_block and '"kind"' in schema_block
          and '"required": ["text"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block
          and "proposal" not in schema_block)
    check("N09 清单登记 coc/structured_extraction.py",
          "coc/structured_extraction.py" in PROPOSAL_TOOL_FILES)
    check("N09 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "._events" not in handler)
    check("N09 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("N09 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("extraction 临时记忆工具两阶段迁移 gen__note_temp（structured_extraction）：")
    test_n01_switch_zero_old_path()
    test_n02_n03_proposal_and_commit()
    test_n04_rollback()
    test_n05_read_own_write()
    test_n06_system_record_evidence()
    test_n07_owner_audit()
    test_n08_rejections_in_proposal_mode()
    test_n09_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
