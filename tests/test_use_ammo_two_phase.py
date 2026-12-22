# -*- coding: utf-8 -*-
"""extraction 弹药工具两阶段迁移：gen__use_ammo 验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
U01 开关 0 / 无 builder：旧直接路径逐字兼容（state 读 PC/item、count 经
    inventory.adjust_count 扣减、event 直接 append、返回形状/文案不变）；
    开关 1 无作用域仍走旧路径；
U02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本
    （update_entity → append_event）；
U03 开关 1：S6 提交落 item core.count + event（公开写口、回执、writer/证据）；
U04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
U05 开关 1：读己写（连续调用读前序提案扣减后的 count，不按旧基线重复算）；
U06 开关 1：system_record 证据（草稿为空仅 system_record 仍可提交；草稿非空
    保留叙事引文；终稿改写使叙事锚点 stale 时仍可提交）；
U07 开关 1：owner 审计（提交写入记在 structured_extraction 名下）；
U08 开关 1：拒绝语义（无角色/物品引用/非物品/不在随身/无计数/rounds/quote/
    超额）不产提案、不写；两路错误原文一致；
U09 静态断言：gen__use_ammo 以集中计数校验；PC/item 读取、count 更新、
    append_event 只经 builder；acquire_item 等不改；不新增 builder op；
    schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_use_ammo_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只判客观数量、校验引文原文并做原子提交，
  不改写 AI 叙事、不预判该不该开火；
· 剃刀 / 唯一写口：复用 ProposalBuilder 既有 update_entity / append_event，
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
from engine import llm_scope  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_COUNTS, PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__use_ammo"
MODULE_NAME = "structured_extraction"
NO_PC = "无玩家角色。"
NOT_OWNED = "这件物品不在玩家随身物品里。"
NO_COUNT = "这件物品没有可计数的弹药；只做定性描述即可。"
BAD_ROUNDS = "rounds 必须是正整数（这一次用掉几发）。"
BAD_QUOTE = "quote 必须逐字摘自你本轮写出的叙事（写清这次消耗弹药的那句原文）。"
NOT_ENOUGH = "弹药不足：当前只有 {cur} 发。"


def item_missing_text(item_id: str) -> str:
    return (f"没有找到物品「{item_id or '(空)'}」；item_id 需用物品实体 ID"
            f"（如 item_12）。")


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


_ABSENT = object()


def make_store(*, count=_ABSENT, owned: bool = True,
               item_name: str = "左轮手枪", with_pc: bool = True,
               pc_name: str = "调查员"):
    """最小物理基线：item（可带/不带 count）+ PC（possessions 指向 item）。"""
    store = StateStore()
    store.set_round(1)
    core: dict = {"name": item_name}
    if count is not _ABSENT:
        core["count"] = count
    item_id = store.create_entity("item", {"core": core}, source="test")
    pc_id = ""
    if with_pc:
        pc_id = store.create_entity(
            "pc", {"core": {"name": pc_name,
                            "possessions": [item_id] if owned else []}},
            source="test")
    return store, pc_id, item_id


def build_gateway(store: StateStore):
    gateway = ToolGateway()
    module = StructuredExtraction()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "use-ammo-test", 0)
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


@contextmanager
def _permissive_schema():
    """临时跳过网关 schema 校验，只为直达 handler 的 rounds 守卫。"""
    import engine.tool_gateway as tg
    orig = tg.jsonschema.validate

    def _noop(*_args, **_kwargs):
        return None

    tg.jsonschema.validate = _noop
    try:
        yield
    finally:
        tg.jsonschema.validate = orig


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-use-ammo", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def item_count(store: StateStore, item_id: str):
    ent = store.get_entity(item_id) or {}
    return ((ent.get("data") or {}).get("core") or {}).get("count")


def event_of(store: StateStore, index: int = 0) -> dict:
    events = store.get_events()
    return events[index] if len(events) > index else {}


def used_result(item_id: str, rounds: int, remaining: int,
                item_name: str = "左轮手枪") -> dict:
    return {"allowed": True, "status": "used", "item_id": item_id,
            "item_name": item_name, "rounds": rounds, "remaining": remaining}


# ============================================================
# U01 开关 0 旧路径 + 无 builder 旧路径
# ============================================================
def test_u01_switch_zero_old_path() -> None:
    print("-- U01 开关 0 / 无 builder：旧直接路径与数量/返回语义 --")
    with env_switch("0"):
        store, _pc, item = make_store(count=6)
        gateway, _module, _bus, _ctx = build_gateway(store)
        draft = "你扣下扳机，连开两枪，弹壳落在脚边。"
        before = snap(store)
        res = execute(gateway, {"item_id": item,
                                "rounds": 2,
                                "quote": "你扣下扳机，连开两枪"}, text=draft)
        ev = event_of(store)
        check("U01 开关 0：旧路径直接扣减 count + 落 event、返回形状不变",
              before != snap(store)
              and res == used_result(item, 2, 4)
              and item_count(store, item) == 4
              and store.get_events() and len(store.get_events()) == 1
              and ev.get("actor") == "弹药消耗"
              and ev.get("target") == "调查员"
              and ev.get("action") == "消耗弹药"
              and ev.get("detail") == "左轮手枪 -2 → 剩 4"
              and ev.get("round") == 1,
              brief({"res": res, "count": item_count(store, item), "ev": ev}))
        check("U01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("U01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 第二次顺延扣减
        res2 = execute(gateway, {"item_id": item,
                                 "rounds": 1,
                                 "quote": "弹壳落在脚边"}, text=draft)
        check("U01 旧路径：再次调用按当前 state 扣减（4 → 3）",
              res2 == used_result(item, 1, 3)
              and item_count(store, item) == 3
              and len(store.get_events()) == 2
              and event_of(store, 1).get("detail") == "左轮手枪 -1 → 剩 3",
              brief({"res2": res2, "events": store.get_events()}))

        # schema 不改（盲 AI）
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("U01 工具 schema 不扩充（item_id/rounds/quote，无 evidence/提案词）",
              names == ["item_id", "quote", "rounds"]
              and (params or {}).get("required")
              == ["item_id", "rounds", "quote"]
              and (params or {}).get("properties", {}).get("rounds", {})
              .get("minimum") == 1
              and "system_record" not in schema_text
              and "evidence" not in schema_text
              and "proposal" not in schema_text,
              brief({"names": names}))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5, _pc5, item5 = make_store(count=5)
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        draft5 = "你压上扳机。"
        res5 = execute(gateway5, {"item_id": item5, "rounds": 2,
                                  "quote": "你压上扳机"}, text=draft5)
        check("U01 开关 1 无作用域（无 builder）：旧路径直接扣减 count + event",
              res5 == used_result(item5, 2, 3)
              and item_count(store5, item5) == 3
              and len(store5.get_events()) == 1
              and event_of(store5).get("detail") == "左轮手枪 -2 → 剩 3"
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief({"res": res5, "events": store5.get_events()}))


# ============================================================
# U02/U03 开关 1 提案不落盘 + 提交 count/event
# ============================================================
def test_u02_u03_proposal_and_commit() -> None:
    print("-- U02/U03 开关 1：提案不落盘 / 提交 count + event --")
    with env_switch("1"):
        store, _pc, item = make_store(count=6)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你扣下扳机，连开两枪，弹壳落在脚边。"
        before = snap(store)
        res = execute(gateway, {"item_id": item,
                                "rounds": 2,
                                "quote": "你扣下扳机，连开两枪"}, text=draft)
        after = snap(store)
        check("U02 提案期不落盘（StateStore 快照不变）",
              before == after and res == used_result(item, 2, 4),
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("U02 item core.count / event 未落已提交状态",
              item_count(store, item) == 6 and store.get_events() == [],
              brief({"count": item_count(store, item),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        patch = (ops[0].get("patch") if ops else None) or {}
        check("U02 提案进入作用域，ops=update_entity → append_event",
              len(scope.proposals) == 1 and prop is not None and len(ops) == 2
              and ops[0].get("op") == "update_entity"
              and ops[0].get("target") == item
              and patch == {"core": {"count": 4}}
              and ops[1].get("op") == "append_event"
              and ops[1].get("actor") == "弹药消耗"
              and ops[1].get("target") == "调查员"
              and ops[1].get("action") == "消耗弹药"
              and ops[1].get("detail") == "左轮手枪 -2 → 剩 4"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("U02 提案证据绑定当前草稿 + system_record",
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
        check("U03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("U03 提交落 item core.count=4（其余字段不变）",
              item_count(store, item) == 4
              and ((store.get_entity(item) or {}).get("data") or {})
              .get("core", {}).get("name") == "左轮手枪",
              brief(store.get_entity(item)))
        check("U03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "弹药消耗"
              and event_of(store).get("target") == "调查员"
              and event_of(store).get("action") == "消耗弹药"
              and event_of(store).get("detail") == "左轮手枪 -2 → 剩 4"
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("U03 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["update_entity", "append_event"]
              and receipt.writes[0].get("target") == item
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("U03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))


# ============================================================
# U04 回滚不落盘
# ============================================================
def test_u04_rollback() -> None:
    print("-- U04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store, _pc, item = make_store(count=6)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你扣下扳机。"
        before = snap(store)
        execute(gateway, {"item_id": item, "rounds": 2,
                          "quote": draft}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("U04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and item_count(store, item) == 6
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("U04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）
        store2, _pc2, item2 = make_store(count=6)
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "你把最后一发压进弹仓。"
        execute(gateway2, {"item_id": item2, "rounds": 3,
                           "quote": draft2}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("U04 前置：提交后 count/events 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and item_count(store2, item2) == 3
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("U04 提交后 restore 回滚：count/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and item_count(store2, item2) == 6
              and store2.get_events() == []
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# U05 读己写（连续调用读取前序提案扣减后的 count）
# ============================================================
def test_u05_read_own_write() -> None:
    print("-- U05 开关 1：同作用域读己写 / 连续扣减 --")
    with env_switch("1"):
        store, _pc, item = make_store(count=6)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "砰、砰、砰，三声枪响。"
        before = snap(store)
        r1 = execute(gateway, {"item_id": item, "rounds": 2,
                               "quote": "砰、砰、砰"}, text=draft)
        r2 = execute(gateway, {"item_id": item, "rounds": 1,
                               "quote": "三声枪响"}, text=draft)
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        patch2 = ((prop2.ops[0].get("patch") if prop2 and prop2.ops else None)
                  or {})
        check("U05 第二次调用读到第一次提案的 count（6→4→3，不重复按 6 算）",
              r1 == used_result(item, 2, 4)
              and r2 == used_result(item, 1, 3)
              and len(scope.proposals) == 2
              and patch2 == {"core": {"count": 3}},
              brief({"r1": r1, "r2": r2, "patch2": patch2}))
        check("U05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and item_count(store, item) == 6
              and store.get_events() == [])
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("U05 提交后两次提案按序落盘（count=3 + event 两条）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and item_count(store, item) == 3
              and [e.get("detail") for e in store.get_events()]
              == ["左轮手枪 -2 → 剩 4", "左轮手枪 -1 → 剩 3"],
              brief({"report": rep.public() if rep else None,
                     "events": store.get_events()}))

        # 基线已有 count：按基线扣减
        store3, _pc3, item3 = make_store(count=9)
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3, round_no=5)
        before3 = snap(store3)
        draft3 = "你打空了弹仓。"
        r3 = execute(gateway3, {"item_id": item3, "rounds": 4,
                                "quote": draft3}, text=draft3)
        prop3 = scope3.proposals[0] if scope3.proposals else None
        patch3 = ((prop3.ops[0].get("patch") if prop3 and prop3.ops else None)
                  or {})
        check("U05 基线 count 9 → 5；提交后 5 落地；事件 round 取 state 轮次",
              r3 == used_result(item3, 4, 5)
              and patch3 == {"core": {"count": 5}}
              and before3 == snap(store3)
              and item_count(store3, item3) == 9,
              brief({"r3": r3, "patch3": patch3}))
        rep3 = gateway3.commit_proposals(state=store3, final_text=draft3)
        check("U05 基线提交：count=5、event 一条",
              rep3 is not None and rep3.rolled_back is False
              and item_count(store3, item3) == 5
              and len(store3.get_events()) == 1
              and event_of(store3).get("detail") == "左轮手枪 -4 → 剩 5"
              and event_of(store3).get("round") == 1,
              brief({"events": store3.get_events()}))


# ============================================================
# U06 system_record 证据
# ============================================================
def test_u06_system_record_evidence() -> None:
    print("-- U06 开关 1：system_record 证据 --")
    with env_switch("1"):
        # 草稿为空：builder.draft_text == ""（工具早于正文定稿）；quote 经
        # llm_scope 回退的当前跳正文仍可校验 → 提案只有 system_record 证据。
        store, _pc, item = make_store(count=6)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你扣下扳机，连开两枪。"
        round_scope.clear()
        llm_scope.set_current(type("L", (), {"assistant_text": draft})())
        try:
            res = execute(gateway, {"item_id": item, "rounds": 2,
                                    "quote": "连开两枪"})
        finally:
            llm_scope.set_current(None)
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("U06 草稿为空时提案证据仅有 system_record",
              res == used_result(item, 2, 4)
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
        rep = gateway.commit_proposals(state=store, final_text=draft)
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("U06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and item_count(store, item) == 4
              and len(store.get_events()) == 1,
              brief({"report": rep.public() if rep else None}))
        check("U06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store2, _pc2, item2 = make_store(count=6)
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "枪声在仓库里回荡。"
        execute(gateway2, {"item_id": item2, "rounds": 2,
                           "quote": "枪声在仓库里回荡"}, text=draft2)
        rep2 = gateway2.commit_proposals(
            state=store2, final_text="窗外的雨一直下。")
        receipt2 = rep2.committed[0] if rep2 and rep2.committed else None
        ev2 = receipt2.evidence if receipt2 else []
        prop2 = scope2.proposals[0] if scope2.proposals else None
        anchors2 = prop2.evidence if prop2 else []
        check("U06 终稿改写：system_record 仍有效、叙事锚点标 stale、仍提交成功",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev2)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev2)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors2)
              and item_count(store2, item2) == 4
              and len(store2.get_events()) == 1,
              brief({"receipt_ev": ev2,
                     "anchors": [a.public() for a in anchors2]}))


# ============================================================
# U07 owner 审计
# ============================================================
def test_u07_owner_audit() -> None:
    print("-- U07 开关 1：owner 审计记在 structured_extraction 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store, _pc, item = make_store(count=6)
            gateway, module, _bus, _ctx = build_gateway(store)
            state_access.register_module_writes(module.name, module.writes)
            scope = open_scope(gateway, store)
            draft = "你扣下扳机，连开两枪。"
            execute(gateway, {"item_id": item, "rounds": 2,
                              "quote": "连开两枪"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            upd_recs = [r for r in recs if r.get("op") == "update_entity"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("U07 工具归属仍是 structured_extraction（注册/owner 未改）",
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
            check("U07 update_entity 审计记在 structured_extraction 名下（entity）",
                  len(upd_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "entity"
                          for r in upd_recs),
                  brief(upd_recs))
            check("U07 append_event 审计记在 structured_extraction 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("U07 提交后 count/events 已落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and item_count(store, item) == 4
                  and len(store.get_events()) == 1,
                  brief({"count": item_count(store, item),
                         "events": store.get_events()}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# U08 开关 1 拒绝语义不产提案 / 不写（两路错误原文一致）
# ============================================================
def test_u08_rejections_in_proposal_mode() -> None:
    print("-- U08 开关 1：拒绝不产提案 / 不写 / 错误原文两路一致 --")
    with env_switch("1"):
        store, pc, item = make_store(count=6)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你扣下扳机，连开两枪，弹壳落在脚边。"
        before = snap(store)

        rej_rounds = [
            execute(gateway, {"item_id": item, "rounds": n, "quote": draft},
                    text=draft)
            for n in (0, -1)
        ]
        rej_rounds += [
            execute(gateway, {"item_id": item, "rounds": r, "quote": draft},
                    text=draft)
            for r in (True, "1", 1.5)
        ]
        check("U08 rounds 非 schema 合法值由网关拦截（两路一致）、不产提案",
              all("参数校验失败" in str(r.get("error", ""))
                  for r in rej_rounds)
              and scope.proposals == [] and before == snap(store),
              brief(rej_rounds))

        rej_quote = [
            execute(gateway, {"item_id": item, "rounds": 1, "quote": ""},
                    text=draft),
            execute(gateway, {"item_id": item, "rounds": 1, "quote": "   "},
                    text=draft),
            execute(gateway, {"item_id": item, "rounds": 1,
                              "quote": "我没有写这句话"}, text=draft),
        ]
        check("U08 quote 空/仅空白/非本轮原文拒绝原文一致、不产提案",
              all(r == {"allowed": False, "status": "rejected",
                        "error": BAD_QUOTE} for r in rej_quote)
              and scope.proposals == [] and before == snap(store),
              brief(rej_quote))

        rej_over = execute(gateway, {"item_id": item, "rounds": 99,
                                     "quote": "连开两枪"}, text=draft)
        check("U08 超额拒绝原文不变（当前 6 发）、不产提案",
              rej_over == {"allowed": False, "status": "rejected",
                           "error": "弹药不足：当前只有 6 发。"}
              and scope.proposals == [] and before == snap(store),
              brief(rej_over))

        rej_missing = execute(gateway, {"item_id": "item_999", "rounds": 1,
                                        "quote": "连开两枪"}, text=draft)
        rej_empty_id = execute(gateway, {"item_id": "", "rounds": 1,
                                         "quote": "连开两枪"}, text=draft)
        rej_non_item = execute(gateway, {"item_id": pc, "rounds": 1,
                                         "quote": "连开两枪"}, text=draft)
        check("U08 物品引用缺失/空/non-item 拒绝原文不变、不产提案",
              rej_missing == {"allowed": False, "status": "rejected",
                              "error": item_missing_text("item_999")}
              and rej_empty_id == {"allowed": False, "status": "rejected",
                                   "error": item_missing_text("")}
              and rej_non_item == {"allowed": False, "status": "rejected",
                                   "error": item_missing_text(pc)}
              and scope.proposals == [] and before == snap(store),
              brief({"missing": rej_missing, "empty": rej_empty_id,
                     "non_item": rej_non_item}))

        # 开关 0 同输入错误原文对照
        store0, _pc0, item0 = make_store(count=6)
        gateway0, _m0, _b0, _c0 = build_gateway(store0)
        with env_switch("0"):
            old_bad_rounds = execute(
                gateway0, {"item_id": item0, "rounds": 0, "quote": draft},
                text=draft)
            old_over = execute(
                gateway0, {"item_id": item0, "rounds": 99, "quote": "连开两枪"},
                text=draft)
            old_bad_quote = execute(
                gateway0, {"item_id": item0, "rounds": 1,
                           "quote": "我没有写这句话"}, text=draft)
        check("U08 开关 0 同输入错误语义对照（rounds/超额/quote）",
              old_bad_rounds == rej_rounds[0]
              and old_over == rej_over
              and old_bad_quote == rej_quote[2],
              brief({"old_bad_rounds": old_bad_rounds, "old_over": old_over,
                     "old_bad_quote": old_bad_quote}))

        # 无 PC / 不在随身 / 无计数 / count 非 int（独立基线）
        store_nopc, _pc_nopc, item_nopc = make_store(count=6, with_pc=False)
        g_nopc, _mn, _bn, _cn = build_gateway(store_nopc)
        s_nopc = open_scope(g_nopc, store_nopc)
        res_nopc = execute(g_nopc, {"item_id": item_nopc, "rounds": 1,
                                    "quote": "连开两枪"}, text=draft)
        check("U08 无玩家角色拒绝原文不变、不产提案",
              res_nopc == {"allowed": False, "status": "rejected",
                           "error": NO_PC}
              and s_nopc.proposals == [],
              brief(res_nopc))

        store_noown, _pc_noown, item_noown = make_store(count=6, owned=False)
        g_noown, _mo, _bo, _co = build_gateway(store_noown)
        s_noown = open_scope(g_noown, store_noown)
        before_noown = snap(store_noown)
        res_noown = execute(g_noown, {"item_id": item_noown, "rounds": 1,
                                      "quote": "连开两枪"}, text=draft)
        check("U08 不在玩家随身拒绝原文不变、不产提案",
              res_noown == {"allowed": False, "status": "rejected",
                            "error": NOT_OWNED}
              and s_noown.proposals == []
              and before_noown == snap(store_noown),
              brief(res_noown))

        for label, bad_count in (("缺省", _ABSENT), ("bool", True), ("float", 3.5)):
            s_bad, _p_bad, it_bad = make_store(count=bad_count)
            g_bad, _mb, _bb, _cb = build_gateway(s_bad)
            sc_bad = open_scope(g_bad, s_bad)
            b_bad = snap(s_bad)
            r_bad = execute(g_bad, {"item_id": it_bad, "rounds": 1,
                                    "quote": "连开两枪"}, text=draft)
            check(f"U08 count {label}（非 int）拒绝原文不变、不产提案",
                  r_bad == {"allowed": False, "status": "rejected",
                            "error": NO_COUNT}
                  and sc_bad.proposals == []
                  and b_bad == snap(s_bad),
                  brief(r_bad))

        # 直达 handler 的 rounds 守卫（临时跳过 schema 校验）两路一致
        store_h, _pc_h, item_h = make_store(count=6)
        g_h, _mh, _bh, _ch = build_gateway(store_h)
        s_h = open_scope(g_h, store_h)
        with _permissive_schema():
            h_zero = execute(g_h, {"item_id": item_h, "rounds": 0,
                                   "quote": draft}, text=draft)
            h_bool = execute(g_h, {"item_id": item_h, "rounds": True,
                                   "quote": draft}, text=draft)
        check("U08 handler rounds 守卫（schema 之下）拒绝原文一致、不产提案",
              h_zero == {"allowed": False, "status": "rejected",
                         "error": BAD_ROUNDS}
              and h_bool == h_zero
              and s_h.proposals == [],
              brief({"zero": h_zero, "bool": h_bool}))


# ============================================================
# U09 静态断言
# ============================================================
def test_u09_static_assertions() -> None:
    print("-- U09 静态断言：只迁移 use_ammo / 其他工具不改 / schema 不改 --")
    source = (ROOT / "coc" / "structured_extraction.py").read_text(encoding="utf-8")
    handler = source.split("def use_ammo(args: dict) -> dict:", 1)[1].split(
        "def note_temp(args: dict) -> dict:", 1)[0]
    builder_block = handler.split("if builder is not None:", 1)[1].split(
        '            pc = next((e for e in ctx.state.list_entities() '
        'if e["type"] == "pc"), None)', 1)[0]
    acquire_block = source.split(
        "def acquire_item(args: dict) -> dict:", 1)[1].split(
        "def use_ammo(args: dict) -> dict:", 1)[0]
    query_block = source.split(
        "def query_content(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1].split(
        "def _inject_archive", 1)[0]
    schema_block = source.split('name="gen__use_ammo",', 1)[1].split(
        "handler=use_ammo,", 1)[0]

    check("U09 gen__use_ammo 以 write_mode=\"proposal\" 注册（同模块集中计数）",
          'handler=use_ammo,\n            write_mode="proposal")' in source
          and source.count('write_mode="proposal"')
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and source.count("current_proposal_builder()")
          == PROPOSAL_TOOL_COUNTS["structured_extraction"],
          brief({"proposal_decl": source.count('write_mode="proposal"'),
                 "builder_calls": source.count("current_proposal_builder()")}))
    check("U09 handler 有 builder 分支（PC/item 读、count 写、event 只经 builder）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and "builder.list_entities()" in handler
          and "builder.get_entity(item_id)" in handler
          and "inventory.owns(pc, item_id)" in handler
          and 'builder.update_entity(item_id, {"core": {"count": remaining}})'
          in handler
          and 'builder.append_event("弹药消耗", '
              'pc["data"]["core"].get("name", "PC"),' in handler
          and "ctx.state" not in builder_block,
          brief(builder_block[:360]))
    check("U09 builder 分支不调用 state 写面 / adjust_count",
          "ctx.state" not in builder_block
          and "adjust_count" not in builder_block
          and "inventory.adjust_count" not in handler.split(
              "if builder is not None:", 1)[1].split(
              '            pc = next((e for e in ctx.state.list_entities()',
              1)[0],
          brief(builder_block[:360]))
    check("U09 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("U09 无 builder 旧路径逐字保留（state 读/唯一写面/事件/返回）",
          'pc = next((e for e in ctx.state.list_entities() '
          'if e["type"] == "pc"), None)' in handler
          and "ent = ctx.state.get_entity(item_id) if item_id else None"
          in handler
          and "remaining = inventory.adjust_count(" in handler
          and "ctx.state, pc, item_id, -rounds, source=self.name)" in handler
          and 'ctx.state.append_event("弹药消耗", '
              'pc["data"]["core"].get("name", "PC"),' in handler
          and handler.count('return {"allowed": True, "status": "used", '
                            '"item_id": item_id,') == 2
          and handler.count('"item_name": item_name, "rounds": rounds, '
                            '"remaining": remaining}') == 2,
          brief(handler[:360]))
    check("U09 错误原文两路一致（拒绝不产提案）",
          handler.count('"error": "无玩家角色。"') == 2
          and handler.count('"error": "这件物品不在玩家随身物品里。"') == 2
          and handler.count('"error": "这件物品没有可计数的弹药；只做定性描述即可。"')
          == 2
          and handler.count('"error": "rounds 必须是正整数（这一次用掉几发）。"')
          == 2
          and handler.count(
              '"error": "quote 必须逐字摘自你本轮写出的叙事'
              '（写清这次消耗弹药的那句原文）。"') == 2
          and handler.count('"error": f"弹药不足：当前只有 {cur} 发。"') == 2
          and handler.count(
              "没有找到物品「{item_id or '(空)'}」；item_id 需用物品实体 ID")
          == 2
          and handler.count(
              'f"弹药计数未更新：{type(exc).__name__}: {str(exc)[:80]}"') == 2)
    check("U09 数量/返回/事件字段两路一致",
          handler.count("remaining = cur - rounds") == 1
          and handler.count("cur = core.get(\"count\")") == 2
          and handler.count("f\"{item_name} -{rounds} → 剩 {remaining}\"") == 2
          and handler.count('ctx.bus.trace(self.name, "use_ammo",') == 2)
    check("U09 不新增 builder op / 不碰 identity/add_tag/placement/foundation",
          all(token not in handler for token in (
              "create_entity", "set_entity_field", "write_foundation",
              "add_tag", "set_placement", "add_entry", "add_tag",
              "_write_identity_entry", "add_entity_entry", "set_data")))
    check("U09 query/on_round_end 不改（acquire_item 另行迁移）",
          "current_proposal_builder" not in query_block
          and "builder." not in query_block
          and "current_proposal_builder" not in on_round_end
          and "builder." not in on_round_end)
    check("U09 工具 schema 未扩充（原 item_id/rounds/quote，无 evidence/提案词）",
          '"item_id"' in schema_block and '"rounds"' in schema_block
          and '"quote"' in schema_block
          and '"required": ["item_id", "rounds", "quote"]' in schema_block
          and '"minimum": 1' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block
          and "proposal" not in schema_block)
    check("U09 清单登记 coc/structured_extraction.py",
          "coc/structured_extraction.py" in PROPOSAL_TOOL_FILES)
    check("U09 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "._events" not in handler)
    check("U09 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("U09 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("extraction 弹药工具两阶段迁移 gen__use_ammo（structured_extraction）：")
    test_u01_switch_zero_old_path()
    test_u02_u03_proposal_and_commit()
    test_u04_rollback()
    test_u05_read_own_write()
    test_u06_system_record_evidence()
    test_u07_owner_audit()
    test_u08_rejections_in_proposal_mode()
    test_u09_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
