# -*- coding: utf-8 -*-
"""extraction NPC 离场工具两阶段迁移：gen__npc_depart 验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
D01 开关 0 / 无 builder：旧直接路径逐字兼容（npc 实体读走 state、npc_location
    读写走 state、事件直接 append、返回形状/上限/to/reason/place 语义不变）；
    开关 1 无作用域仍走旧路径；
D02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
D03 开关 1：S6 提交落 npc_location + event（StateStore 公开写口、回执、writer/证据）；
D04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
D05 开关 1：读己写（同作用域连续离场读取前序提案；npc_location 保留旧地点；
    前序提案新建的 NPC 可被按名解析；轮次取 builder.scope.round_no）；
D06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
D07 开关 1：owner 审计（提交写入记在 structured_extraction 名下）；
D08 开关 1：拒绝语义（未命中/非 NPC/场外/NPC 上限）不产提案、不写；
    默认 to/reason/place 截断保留；拒绝不污染作用域；
D09 静态断言：gen__npc_depart 以集中计数校验；其他工具不改；不新增
    builder op；schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_npc_depart_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只落客观位置字段与事件、做原子提交，不判叙事；
· 剃刀 / 唯一写口：复用 ProposalBuilder、_loc_write 与 StateStore 公开写口，
  不新增 builder op / 通用层；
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
TOOL_NAME = "gen__npc_depart"
MODULE_NAME = "structured_extraction"
NOTE = "已记录离场（最后已知位置，默认一直在的账本语义）。"
ERR_NPC = "npc_id/name 未命中已登记的世界级 NPC。"
ERR_LIMIT = "本轮离场标记已达上限。"
MAX_DEPART = int(config.TUNABLE["npc_location"]["max_depart_per_round"])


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


def add_entity(store: StateStore, etype: str, name: str, *,
               scene_only: bool = False) -> str:
    return store.create_entity(
        etype, {"core": {"name": name, "brief": "测试实体"}},
        scene_only=scene_only, source="test")


def build_gateway(store: StateStore):
    gateway = ToolGateway()
    module = StructuredExtraction()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "npc-depart-test", 0)
    module.on_register(ctx)
    return gateway, module, bus, ctx


def execute(gateway: ToolGateway, args: dict, text: str | None = None,
            tool: str = TOOL_NAME) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：handler 内写入归工具 owner。
            with state_access.writer_scope(gateway.writer_of(tool)):
                return await gateway.execute(tool, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-npc-depart", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def locations(store: StateStore) -> dict:
    return store.get_data("npc_location", "locations") or {}


def event_of(store: StateStore, index: int = 0) -> dict:
    events = store.get_events()
    return events[index] if len(events) > index else {}


# ============================================================
# D01 开关 0 旧路径 + 无 builder 旧路径 + 参数/返回语义
# ============================================================
def test_d01_switch_zero_old_path() -> None:
    print("-- D01 开关 0 / 无 builder：旧直接路径与参数/返回语义 --")
    with env_switch("0"):
        store = make_store()
        npc1 = add_entity(store, "npc", "老陈")
        gateway, _module, bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"npc_id": npc1, "to": "nearby",
                                "reason": "去码头取货", "place": "灰港码头"},
                      text="老陈披上外套出了门。")
        after = snap(store)
        check("D01 开关 0：旧路径直接写 npc_location + event、返回形状逐字不变",
              before != after
              and res == {"allowed": True, "npc_id": npc1, "name": "老陈",
                          "status": "nearby", "note": NOTE}
              and locations(store).get(npc1) == {
                  "npc_id": npc1, "status": "nearby",
                  "last_known_place": "灰港码头", "last_updated_round": 1}
              and len(store.get_events()) == 1,
              brief({"res": res, "locs": locations(store),
                     "events": store.get_events()}))
        ev = event_of(store)
        check("D01 开关 0：事件直接追加（actor/target/action/detail/round 不变）",
              ev.get("actor") == "NPC 位置" and ev.get("target") == "老陈"
              and ev.get("action") == "位置变化"
              and ev.get("detail") == "→ nearby（去码头取货）"
              and ev.get("round") == 1,
              brief(ev))
        check("D01 开关 0：trace 保留且无提案作用域/提交报告",
              any(r.get("event") == "npc_depart"
                  and r.get("detail") == f"[{npc1}] 老陈 → nearby（去码头取货）"
                  for r in bus.records)
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("D01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 按名兜底 + to 缺省/未知值回退 nearby + reason 60 / place 40 截断
        store2 = make_store()
        npc2 = add_entity(store2, "npc", "阿梅")
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        long_reason = "因" * 80
        long_place = "地" * 80
        r2 = execute(gateway2, {"name": "阿梅", "to": "unknown",
                                "reason": long_reason, "place": long_place},
                     text="阿梅消失在雨幕里。")
        loc2 = locations(store2).get(npc2) or {}
        ev2 = event_of(store2)
        check("D01 旧路径：按名兜底 + to=unknown + reason≤60 / place≤40 截断",
              r2 == {"allowed": True, "npc_id": npc2, "name": "阿梅",
                     "status": "unknown", "note": NOTE}
              and loc2.get("status") == "unknown"
              and loc2.get("last_known_place") == "地" * 40
              and loc2.get("last_updated_round") == 1
              and ev2.get("detail") == "→ unknown（" + "因" * 60 + "）",
              brief({"r2": r2, "loc2": loc2, "ev2": ev2}))
        r3 = execute(gateway2, {"npc_id": npc2},
                     text="阿梅回到门厅。")
        loc3 = locations(store2).get(npc2) or {}
        check("D01 旧路径：to 缺省回退 nearby，空 reason 无括号",
              r3.get("status") == "nearby"
              and loc3.get("status") == "nearby"
              and loc3.get("last_known_place") == "地" * 40
              and event_of(store2, 1).get("detail") == "→ nearby",
              brief({"r3": r3, "loc3": loc3,
                     "events": store2.get_events()}))

        # 拒绝语义（未命中/非 NPC/场外 NPC）+ 上限；拒绝不写
        store3 = make_store()
        npc3 = add_entity(store3, "npc", "老周")
        scene_npc = add_entity(store3, "npc", "路人", scene_only=True)
        item = add_entity(store3, "item", "手电")
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        before3 = snap(store3)
        rej_missing = execute(gateway3, {"npc_id": "npc_404"},
                              text="没有人离开。")
        rej_name = execute(gateway3, {"name": "查无此人"},
                           text="没有人离开。")
        rej_scene = execute(gateway3, {"npc_id": scene_npc},
                            text="路人离开了。")
        rej_item = execute(gateway3, {"npc_id": item},
                           text="手电离开了。")
        check("D01 旧路径：未命中/场外/非 NPC 拒绝原文不变且不写",
              rej_missing == {"allowed": False, "error": ERR_NPC}
              and rej_name == rej_missing
              and rej_scene == rej_missing
              and rej_item == rej_missing
              and snap(store3) == before3,
              brief({"missing": rej_missing, "scene": rej_scene,
                     "item": rej_item}))
        ok1 = execute(gateway3, {"npc_id": npc3}, text="老周出去了。")
        ok2 = execute(gateway3, {"npc_id": npc3}, text="老周又出去了。")
        over = execute(gateway3, {"npc_id": npc3}, text="老周还要出去。")
        check(f"D01 旧路径：本轮上限 {MAX_DEPART} 次，超出拒绝原文不变",
              ok1.get("allowed") is True and ok2.get("allowed") is True
              and over == {"allowed": False, "error": ERR_LIMIT}
              and len(store3.get_events()) == 2,
              brief({"ok1": ok1, "over": over,
                     "events": len(store3.get_events())}))
        check("D01 旧路径：拒绝不消耗上限（被拒后前两次仍成功）",
              MAX_DEPART == 2 and ok1.get("allowed") is True,
              brief({"MAX": MAX_DEPART}))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store4 = make_store()
        npc4 = add_entity(store4, "npc", "老李")
        gateway4, _m4, _b4, _c4 = build_gateway(store4)
        before4 = snap(store4)
        res4 = execute(gateway4, {"npc_id": npc4}, text="老李出了门。")
        check("D01 开关 1 无作用域（无 builder）：旧路径直接写状态",
              before4 != snap(store4) and res4.get("allowed") is True
              and (locations(store4).get(npc4) or {}).get("status") == "nearby"
              and len(store4.get_events()) == 1
              and gateway4.current_proposal_scope() is None
              and gateway4.last_commit_report is None,
              brief({"res": res4, "locs": locations(store4)}))


# ============================================================
# D02/D03 开关 1 提案不落盘 + 提交 npc_location + event
# ============================================================
def test_d02_d03_proposal_and_commit() -> None:
    print("-- D02/D03 开关 1：提案不落盘 / 提交 npc_location + event --")
    with env_switch("1"):
        store = make_store()
        npc = add_entity(store, "npc", "老陈")
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "老陈提起灯笼，转身走进走廊尽头。"
        before = snap(store)
        res = execute(gateway, {"npc_id": npc, "to": "unknown",
                                "reason": "进了密道", "place": "走廊后门"},
                      text=draft)
        after = snap(store)
        check("D02 提案期不落盘（StateStore 快照不变）",
              before == after
              and res == {"allowed": True, "npc_id": npc, "name": "老陈",
                          "status": "unknown", "note": NOTE},
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("D02 npc_location / event_log 未落已提交状态",
              store.get_data("npc_location", "locations") is None
              and store.get_events() == [],
              brief({"locs": store.get_data("npc_location", "locations"),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        loc_val = (ops[0].get("value") if ops else None) or {}
        check("D02 提案进入作用域，ops=set_data(npc_location) → append_event",
              len(scope.proposals) == 1 and prop is not None and len(ops) == 2
              and [op.get("op") for op in ops] == ["set_data", "append_event"]
              and ops[0].get("type") == "npc_location"
              and ops[0].get("key") == "locations"
              and loc_val.get(npc) == {
                  "npc_id": npc, "status": "unknown",
                  "last_known_place": "走廊后门", "last_updated_round": 1}
              and ops[1].get("actor") == "NPC 位置"
              and ops[1].get("target") == "老陈"
              and ops[1].get("action") == "位置变化"
              and ops[1].get("detail") == "→ unknown（进了密道）"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("D02 提案证据绑定当前草稿 + system_record",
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
        check("D03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("D03 提交落 npc_location + event（字段/轮次/详情正确）",
              locations(store).get(npc) == {
                  "npc_id": npc, "status": "unknown",
                  "last_known_place": "走廊后门", "last_updated_round": 1}
              and len(store.get_events()) == 1
              and event_of(store).get("actor") == "NPC 位置"
              and event_of(store).get("target") == "老陈"
              and event_of(store).get("action") == "位置变化"
              and event_of(store).get("detail") == "→ unknown（进了密道）"
              and event_of(store).get("round") == 1,
              brief({"locs": locations(store), "events": store.get_events()}))
        check("D03 回执记录工具/writer/writes/证据",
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
        check("D03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：仍只有 5 个原参数
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("D03 工具 schema 不扩充（原 5 参数，无 evidence/system_record）",
              names == ["name", "npc_id", "place", "reason", "to"]
              and (params or {}).get("required") == []
              and "system_record" not in schema_text
              and "evidence" not in schema_text
              and "proposal" not in schema_text,
              brief({"names": names}))


# ============================================================
# D04 回滚不落盘
# ============================================================
def test_d04_rollback() -> None:
    print("-- D04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        npc = add_entity(store, "npc", "老陈")
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "老陈推开门，走进夜色。"
        before = snap(store)
        execute(gateway, {"npc_id": npc, "reason": "离开"},
                text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("D04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("npc_location", "locations") is None
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("D04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：回到提交前、不留位置/事件
        store2 = make_store()
        npc2 = add_entity(store2, "npc", "阿梅")
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "阿梅提着裙角跑远。"
        execute(gateway2, {"npc_id": npc2, "place": "巷口"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("D04 前置：提交后 npc_location/event 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and (locations(store2).get(npc2) or {}).get("status") == "nearby"
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("D04 提交后 restore 回滚：位置/事件回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and store2.get_data("npc_location", "locations") is None
              and store2.get_events() == []
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# D05 读己写（npc_location 叠加 / 保留旧地点 / 轮次 / 前序提案 NPC）
# ============================================================
def test_d05_read_own_write() -> None:
    print("-- D05 开关 1：同作用域读己写 / 保留旧地点 / 轮次 / 前序提案 NPC --")
    with env_switch("1"):
        # (a) 连续两次离场：第二次读到第一次的 npc_location（保留旧地点）
        store = make_store()
        npc = add_entity(store, "npc", "老陈")
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store, round_no=5)
        draft = "老陈先去了码头，随后又没入雾里。"
        before = snap(store)
        r1 = execute(gateway, {"npc_id": npc, "to": "nearby",
                               "reason": "去码头", "place": "灰港码头"},
                     text=draft)
        r2 = execute(gateway, {"npc_id": npc, "to": "unknown",
                               "reason": "失踪", "place": ""},
                     text=draft)
        prop1 = scope.proposals[0] if scope.proposals else None
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        val2 = (prop2.ops[0].get("value") if prop2 and prop2.ops else {}) or {}
        check("D05 第二次调用读到第一次提案（保留 old place、轮次取 scope.round_no）",
              r1.get("allowed") is True and r2.get("allowed") is True
              and len(scope.proposals) == 2
              and (val2.get(npc) or {}).get("status") == "unknown"
              and (val2.get(npc) or {}).get("last_known_place") == "灰港码头"
              and (val2.get(npc) or {}).get("last_updated_round") == 5
              and prop1 is not None
              and (prop1.ops[0].get("value") or {}).get(npc, {})
              .get("last_updated_round") == 5,
              brief({"val2": val2,
                     "p1": prop1.ops[0].get("value") if prop1 else None}))
        check("D05 读己写仅作用域可见（StateStore 不变、store 轮次仍为 1）",
              before == snap(store)
              and store.get_data("npc_location", "locations") is None
              and store.get_events() == []
              and store.get_round() == 1,
              brief({"locs": store.get_data("npc_location", "locations")}))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("D05 提交后两次提案按序落盘（最终 unknown + 保留旧地点 + 两事件）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and (locations(store).get(npc) or {}).get("status") == "unknown"
              and (locations(store).get(npc) or {}).get("last_known_place")
              == "灰港码头"
              and (locations(store).get(npc) or {}).get("last_updated_round") == 5
              and len(store.get_events()) == 2
              and event_of(store, 0).get("detail") == "→ nearby（去码头）"
              and event_of(store, 1).get("detail") == "→ unknown（失踪）",
              brief({"locs": locations(store),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))

    with env_switch("1"):
        # (b) 前序提案新建的 NPC：npc_depart 经 builder 按名读到并写入位置
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)

        def probe_npc_create(args: dict) -> dict:
            builder = tool_proposal.current_builder()
            if builder is None:
                return {"ok": False, "reason": "no_builder"}
            name = str(args.get("name") or "")
            builder.create_entity("npc", {"core": {"name": name,
                                                   "brief": "提案期NPC"}})
            builder.add_system_record()
            return {"ok": True, "name": name}

        gateway2.register_tool(
            "probe__npc_create", "测试探针：提案期建 npc 实体",
            {"type": "object", "properties": {"name": {"type": "string"}}},
            probe_npc_create, source="trunk")
        gateway2.set_tool_write_mode("probe__npc_create", "proposal")
        gateway2.set_tool_owner("probe__npc_create", state_access.CORE_OWNER)

        scope2 = open_scope(gateway2, store2)
        draft2 = "门廊下还站着一个披斗篷的陌生人。"
        before2 = snap(store2)
        r_create = execute(gateway2, {"name": "斗篷客"}, text=draft2,
                           tool="probe__npc_create")
        check("D05 前置：探针提案期建 npc 实体（StateStore 未落盘）",
              r_create.get("ok") is True
              and len(scope2.proposals) == 1
              and all(((e.get("data") or {}).get("core") or {}).get("name")
                      != "斗篷客"
                      for e in store2.list_entities(only_world=False)),
              brief(r_create))
        r_depart = execute(gateway2, {"name": "斗篷客", "to": "unknown",
                                      "place": "门外"}, text=draft2)
        prop_depart = scope2.proposals[1] if len(scope2.proposals) > 1 else None
        temp_npc_id = str(r_depart.get("npc_id") or "")
        check("D05 npc_depart 经 builder 读到前序提案 NPC 并写入位置提案",
              r_depart.get("allowed") is True
              and temp_npc_id.startswith("tmp:")
              and r_depart.get("status") == "unknown"
              and prop_depart is not None
              and (prop_depart.ops[0].get("value") or {}).get(temp_npc_id, {})
              .get("status") == "unknown"
              and prop_depart.ops[1].get("target") == "斗篷客"
              and before2 == snap(store2)
              and store2.get_data("npc_location", "locations") is None,
              brief({"res": r_depart,
                     "val": prop_depart.ops[0].get("value")
                     if prop_depart else None}))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        npc_ents = [e for e in store2.list_entities(only_world=False)
                    if ((e.get("data") or {}).get("core") or {}).get("name")
                    == "斗篷客"]
        real_id = str(npc_ents[0].get("id") or "") if npc_ents else ""
        check("D05 提交后 NPC 与位置同批落地（临时 ID 解析为真实 ID）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 2
              and real_id != "" and not real_id.startswith("tmp:")
              and (locations(store2).get(real_id) or {}).get("status") == "unknown"
              and (locations(store2).get(real_id) or {}).get("last_known_place")
              == "门外"
              and len(store2.get_events()) == 1
              and event_of(store2).get("target") == "斗篷客",
              brief({"real_id": real_id, "locs": locations(store2),
                     "events": store2.get_events(),
                     "report": rep2.public() if rep2 else None}))


# ============================================================
# D06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_d06_system_record_evidence() -> None:
    print("-- D06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        npc = add_entity(store, "npc", "老陈")
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"npc_id": npc, "reason": "离开"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("D06 草稿为空时提案证据仅有 system_record",
              res.get("allowed") is True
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
            state=store, final_text="老陈转身出了门。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("D06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and (locations(store).get(npc) or {}).get("status") == "nearby"
              and len(store.get_events()) == 1,
              brief({"report": rep.public() if rep else None,
                     "locs": locations(store)}))
        check("D06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2 = make_store()
        npc2 = add_entity(store2, "npc", "阿梅")
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "阿梅把信塞进怀里，快步离开。"
        execute(gateway2, {"npc_id": npc2}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("D06 草稿非空：叙事引文 + system_record 混合证据",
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
        check("D06 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3 = make_store()
        npc3 = add_entity(store3, "npc", "老周")
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "老周拐进了侧廊。"
        execute(gateway3, {"npc_id": npc3}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("D06 终稿改写：system_record 仍有效、叙事锚点标 stale",
              rep3 is not None and rep3.rolled_back is False
              and len(rep3.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev3)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev3)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors3)
              and (locations(store3).get(npc3) or {}).get("status") == "nearby",
              brief({"receipt_ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# D07 owner 审计
# ============================================================
def test_d07_owner_audit() -> None:
    print("-- D07 开关 1：owner 审计记在 structured_extraction 名下 --")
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
            npc = add_entity(store, "npc", "老陈")
            scope = open_scope(gateway, store)
            draft = "老陈把灯留在桌上，自己走了。"
            execute(gateway, {"npc_id": npc, "reason": "离开"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            loc_recs = [r for r in recs
                        if r.get("state_type") == "npc_location"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("D07 工具归属仍是 structured_extraction（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("D07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("D07 set_data 审计记在 structured_extraction 名下（npc_location）",
                  len(loc_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in loc_recs),
                  brief(loc_recs))
            check("D07 append_event 审计记在 structured_extraction 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("D07 提交后 npc_location/event 已落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and (locations(store).get(npc) or {}).get("status") == "nearby"
                  and len(store.get_events()) == 1,
                  brief({"locs": locations(store),
                         "events": store.get_events()}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# D08 开关 1 拒绝语义不产提案 / 默认值/截断/上限保留
# ============================================================
def test_d08_rejections_in_proposal_mode() -> None:
    print("-- D08 开关 1：拒绝不产提案 / 默认值/截断/上限保留 --")
    with env_switch("1"):
        store = make_store()
        npc = add_entity(store, "npc", "老陈")
        scene_npc = add_entity(store, "npc", "路人", scene_only=True)
        item = add_entity(store, "item", "手电")
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        draft = "老陈看了看门，走了出去。"
        rej_missing = execute(gateway, {"npc_id": "npc_404"}, text=draft)
        rej_name = execute(gateway, {"name": "查无此人"}, text=draft)
        rej_scene = execute(gateway, {"npc_id": scene_npc}, text=draft)
        rej_item = execute(gateway, {"npc_id": item}, text=draft)
        check("D08 未命中/场外/非 NPC 拒绝原文不变、不产提案、不写",
              rej_missing == {"allowed": False, "error": ERR_NPC}
              and rej_name == rej_missing
              and rej_scene == rej_missing
              and rej_item == rej_missing
              and scope.proposals == []
              and before == snap(store)
              and store.get_data("npc_location", "locations") is None
              and store.get_events() == [],
              brief({"missing": rej_missing, "scene": rej_scene,
                     "item": rej_item, "proposals": len(scope.proposals)}))

        # 合法调用：默认/非法 to 回退 nearby、reason 60 / place 40 截断
        long_reason = "因" * 80
        long_place = "地" * 80
        r1 = execute(gateway, {"npc_id": npc,
                               "reason": long_reason, "place": long_place},
                     text=draft)
        r2 = execute(gateway, {"npc_id": npc}, text=draft)
        prop1 = scope.proposals[0] if scope.proposals else None
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        val1 = (prop1.ops[0].get("value") if prop1 and prop1.ops else {}) or {}
        val2 = (prop2.ops[0].get("value") if prop2 and prop2.ops else {}) or {}
        ev1 = (prop1.ops[1] if prop1 and len(prop1.ops) > 1 else {}) or {}
        ev2 = (prop2.ops[1] if prop2 and len(prop2.ops) > 1 else {}) or {}
        check("D08 合法调用：to 缺省 nearby / reason≤60 / place≤40 / 缺省空值",
              r1.get("status") == "nearby" and r2.get("status") == "nearby"
              and len(scope.proposals) == 2
              and (val1.get(npc) or {}).get("status") == "nearby"
              and (val1.get(npc) or {}).get("last_known_place") == "地" * 40
              and ev1.get("detail") == "→ nearby（" + "因" * 60 + "）"
              and (val2.get(npc) or {}).get("status") == "nearby"
              and (val2.get(npc) or {}).get("last_known_place") == "地" * 40
              and ev2.get("detail") == "→ nearby",
              brief({"r1": r1, "r2": r2, "val1": val1, "val2": val2,
                     "ev1": ev1, "ev2": ev2}))

        # 上限：第 MAX_DEPART+1 次拒绝原文不变、不产提案、不写
        before_over = snap(store)
        over = execute(gateway, {"npc_id": npc}, text=draft)
        check(f"D08 本轮上限 {MAX_DEPART}：超出拒绝原文不变、不产提案",
              over == {"allowed": False, "error": ERR_LIMIT}
              and len(scope.proposals) == MAX_DEPART
              and snap(store) == before_over
              and store.get_data("npc_location", "locations") is None
              and store.get_events() == [],
              brief({"over": over, "proposals": len(scope.proposals),
                     "MAX": MAX_DEPART}))
        check("D08 拒绝不污染作用域：随后仍可提交已产出的提案",
              all(p.status == "proposed" for p in scope.proposals),
              brief([p.status for p in scope.proposals]))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("D08 提交后位置/事件落地（两次合法提案、事件两条）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == MAX_DEPART
              and (locations(store).get(npc) or {}).get("status") == "nearby"
              and len(store.get_events()) == MAX_DEPART,
              brief({"locs": locations(store),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))


# ============================================================
# D09 静态断言
# ============================================================
def test_d09_static_assertions() -> None:
    print("-- D09 静态断言：只迁移 npc_depart / 其他工具不改 / schema 不改 --")
    source = (ROOT / "coc" / "structured_extraction.py").read_text(encoding="utf-8")
    handler = source.split("def npc_depart(args: dict) -> dict:", 1)[1].split(
        "        def query_npc_location", 1)[0]
    builder_block = handler.split("if builder is not None:", 1)[1].split(
        "            ent = _resolve_npc(args)", 1)[0]
    resolve_npc = source.split("def _resolve_npc(args: dict, builder=None):", 1)[1]\
        .split("        def npc_depart", 1)[0]
    loc_write = source.split("def _loc_write(", 1)[1].split(
        "    def _current_scene_place_id", 1)[0]
    acquire_block = source.split(
        "def acquire_item(args: dict) -> dict:", 1)[1].split(
        "def use_ammo(args: dict) -> dict:", 1)[0]
    query_content_block = source.split(
        "def query_content(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    query_loc_block = source.split(
        "def query_npc_location(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    schema_block = source.split('name="gen__npc_depart",', 1)[1].split(
        "handler=npc_depart,", 1)[0]

    check("D09 gen__npc_depart 以 write_mode=\"proposal\" 注册（同模块集中计数）",
          'handler=npc_depart,\n            write_mode="proposal")' in source
          and source.count('write_mode="proposal"')
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and source.count("current_proposal_builder()")
          == PROPOSAL_TOOL_COUNTS["structured_extraction"],
          brief({"proposal_decl": source.count('write_mode="proposal"'),
                 "builder_calls": source.count("current_proposal_builder()")}))
    check("D09 handler 有 builder 分支（append_event/system_record 只经 builder）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and 'builder.append_event("NPC 位置", npc_name, "位置变化",' in handler
          and "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler
          and "ctx.state" not in builder_block,
          brief(builder_block[:320]))
    check("D09 有 builder 时 NPC 读取走 builder（get_entity / find_entity_by_name）",
          "def _resolve_npc(args: dict, builder=None):" in source
          and "builder.get_entity(npc_id)" in resolve_npc
          and "builder.find_entity_by_name(nm)" in resolve_npc
          and "ctx.state.get_entity(npc_id)" in resolve_npc
          and "ctx.state.find_entity_by_name(nm)" in resolve_npc
          and "_resolve_npc(args, builder)" in handler
          and "_resolve_npc(args)" in handler,
          brief(resolve_npc[:320]))
    check("D09 _loc_write 的 npc_location 读写走 builder，无 builder 旧路径保留",
          'builder.get_data("npc_location", "locations", {}) or {}' in loc_write
          and 'builder.set_data("npc_location", "locations", locs)' in loc_write
          and "builder.scope.round_no" in loc_write
          and 'ctx.state.get_data("npc_location", "locations", {}) or {}' in loc_write
          and 'ctx.state.set_data("npc_location", "locations", locs, source=self.name)'
          in loc_write
          and "ctx.state.get_round()" in loc_write
          and "builder=builder" in handler
          and 'self._loc_write(ctx, ent["id"], to, place=str(args.get("place") or "")[:40])'
          in handler,
          brief(loc_write[:320]))
    check("D09 无 builder 旧路径逐字保留（state 读/写/事件/返回）",
          "ent = _resolve_npc(args)" in handler
          and 'ctx.state.append_event("NPC 位置", npc_name, "位置变化",' in handler
          and "self._departs_this_round += 1" in handler
          and handler.count('return {"allowed": True, "npc_id": ent["id"], '
                            '"name": npc_name,') == 2
          and handler.count('"note": "已记录离场（最后已知位置，默认一直在的账本语义）。"')
          == 2,
          brief(handler[:320]))
    check("D09 拒绝原文两路一致（未命中/上限）",
          handler.count('"error": "npc_id/name 未命中已登记的世界级 NPC。"') == 2
          and handler.count('"error": "本轮离场标记已达上限。"') == 2
          and handler.count(
              'if self._departs_this_round >= TUNABLE["npc_location"]["max_depart_per_round"]:') == 2)
    check("D09 to/reason/place 截断与返回语义两路一致",
          handler.count(
              'to = args.get("to") if args.get("to") in ("nearby", "unknown") else "nearby"') == 2
          and handler.count('reason = str(args.get("reason") or "")[:60]') == 2
          and handler.count('str(args.get("place") or "")[:40]') == 2)
    check("D09 不新增 builder op / 不碰 identity/add_tag/placement",
          all(token not in handler for token in (
              "create_entity", "update_entity", "set_entity_field",
              "write_foundation", "add_tag", "set_placement", "add_entry",
              "_write_identity_entry"))
          and all(token not in resolve_npc for token in (
              "create_entity", "update_entity", "set_entity_field",
              "write_foundation", "add_tag", "set_placement", "add_entry",
              "_write_identity_entry")),
          brief(handler[:320]))
    check("D09 query 未迁移（acquire_item/use_ammo 另行迁移）",
          "current_proposal_builder" not in query_content_block
          and "builder." not in query_content_block
          and "current_proposal_builder" not in query_loc_block
          and "builder." not in query_loc_block)
    check("D09 工具 schema 未扩充（原 npc_id/name/to/reason/place）",
          '"npc_id"' in schema_block and '"name"' in schema_block
          and '"to"' in schema_block and '"reason"' in schema_block
          and '"place"' in schema_block
          and '"required": []' in schema_block
          and '"enum": ["nearby", "unknown"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block
          and "proposal" not in schema_block,
          brief(schema_block[:320]))
    check("D09 清单登记 coc/structured_extraction.py",
          "coc/structured_extraction.py" in PROPOSAL_TOOL_FILES)
    check("D09 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "._events" not in handler
          and "_typed_data" not in loc_write and "._events" not in loc_write)
    check("D09 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("D09 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("extraction NPC 离场工具两阶段迁移 gen__npc_depart（structured_extraction）：")
    test_d01_switch_zero_old_path()
    test_d02_d03_proposal_and_commit()
    test_d04_rollback()
    test_d05_read_own_write()
    test_d06_system_record_evidence()
    test_d07_owner_audit()
    test_d08_rejections_in_proposal_mode()
    test_d09_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
