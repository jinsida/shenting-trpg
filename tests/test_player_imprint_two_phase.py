# -*- coding: utf-8 -*-
"""印记工具两阶段迁移：gen__log_imprint（player_imprint）验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record / foundation）

覆盖
----
P01 开关 0 / 无 builder：旧直接路径逐字兼容（直接落 imprint log+counter、
    高重要性 foundation；importance 判定/截断/上限/返回语义保留）；开关 1 无作用域仍走旧路径；
P02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
P03 开关 1：S6 提交落 imprint log+counter + 高重要性 world_foundation
    （公开写口、回执、writer/证据）；低重要性不写 foundation；
P04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚，foundation 同步回退）；
P05 开关 1：读己写（log/counter 读回前序提案）+ get_tags 判定中高；
P06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
P07 开关 1：owner 审计（提交写入记在 player_imprint 名下）；
P08 静态断言：只迁移该工具；on_round_end 不改；schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_player_imprint_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观读取与原子提交，不判叙事、不改正文；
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
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.player_imprint import PlayerImprint  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__log_imprint"
MODULE_NAME = "player_imprint"
CFG = config.TUNABLE["player_imprint"]
EMPTY_TEXT = "行为描述不能为空。"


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


@contextmanager
def lowered_max_log(limit: int):
    old = CFG["max_log"]
    CFG["max_log"] = limit
    try:
        yield
    finally:
        CFG["max_log"] = old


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
    module = PlayerImprint()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 player_imprint 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "imprint-test", 0)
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
               sid: str = "s-imprint", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


# ============================================================
# P01 开关 0 旧路径 + 无 builder 旧路径 + importance/截断/上限/返回语义
# ============================================================
def test_p01_switch_zero_old_path() -> None:
    print("-- P01 开关 0 / 无 builder：旧直接路径与 importance/截断/上限/返回语义 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"action": "摧毁灯塔"}, text="你亲手点燃了灯塔。")
        after = snap(store)
        log = store.get_data("imprint", "log", []) or []
        entry = log[0] if log else {}
        check("P01 开关 0：旧路径直接落 imprint log + counter",
              before != after and res.get("logged") is True
              and res.get("importance") == "高"
              and res.get("note") == "印记已记录（重要性：高）。世界已记住这一行为（写入地基，不随老化删除）。"
              and store.get_data("imprint", "counter") == 1
              and len(log) == 1
              and entry.get("id") == 1 and entry.get("round") == 1
              and entry.get("actor") == "PC" and entry.get("action") == "摧毁灯塔"
              and entry.get("target") == "无" and entry.get("place") == "未知"
              and entry.get("intent") == "有意" and entry.get("importance") == "高"
              and entry.get("importance_tags") == [],
              brief({"res": res, "log": log}))
        found = store.get_data("world_foundation", "imprint:1")
        check("P01 开关 0：高重要性写 foundation（round/action/target/place）",
              found == {"round": 1, "action": "摧毁灯塔", "target": "无", "place": "未知"},
              brief(found))
        check("P01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("P01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 空 action 拒绝原文不变且不写
        before_empty = snap(store)
        empty = execute(gateway, {"action": "   "}, text="什么也没发生。")
        check("P01 旧路径：空 action 拒绝原文不变且不写",
              empty == {"logged": False, "error": EMPTY_TEXT}
              and snap(store) == before_empty,
              brief(empty))

        # importance 判定：world_verbs=高；关键人物 tag=中高；有意接触=中；无意/未知=低
        ent_high = store.create_entity("npc", {"core": {"name": "老周"}}, source="test")
        store.add_tag(ent_high, "关键人物", source="test")
        ent_plain = store.create_entity("npc", {"core": {"name": "小李"}}, source="test")
        r_tag = execute(gateway, {"action": "交谈", "target": "老周", "intent": "有意"},
                        text="你与老周交谈。")
        r_mid = execute(gateway, {"action": "交谈", "target": "小李", "intent": "有意"},
                        text="你与小李交谈。")
        r_low = execute(gateway, {"action": "交谈", "target": "陌生人", "intent": "有意"},
                        text="你环顾四周。")
        r_unint = execute(gateway, {"action": "碰了一下", "target": "小李", "intent": "无意"},
                          text="你无意间碰到小李。")
        check("P01 旧路径：importance 四条规则保留（高/中高/中/低）",
              r_tag.get("importance") == "中高"
              and r_mid.get("importance") == "中"
              and r_low.get("importance") == "低"
              and r_unint.get("importance") == "低"
              and r_mid.get("note") == "印记已记录（重要性：中）。",
              brief({"tag": r_tag, "mid": r_mid, "low": r_low, "unint": r_unint}))

        # 截断语义：action≤30 / target≤20 / place≤20
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        r_trunc = execute(gateway2, {"action": "A" * 40, "target": "B" * 30,
                                     "place": "C" * 30, "intent": "无意"},
                          text="长文。")
        t_entry = (store2.get_data("imprint", "log", []) or [{}])[0]
        check("P01 旧路径：action/target/place 截断保留（30/20/20）",
              r_trunc.get("logged") is True
              and t_entry.get("action") == "A" * 30
              and t_entry.get("target") == "B" * 20
              and t_entry.get("place") == "C" * 20
              and r_trunc.get("importance") == "低",
              brief(t_entry))

        # 上限语义：max_log 截断保留最近 N 条（counter 仍递增）
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        with lowered_max_log(2):
            execute(gateway3, {"action": "第一件", "intent": "无意"}, text="一。")
            execute(gateway3, {"action": "第二件", "intent": "无意"}, text="二。")
            execute(gateway3, {"action": "第三件", "intent": "无意"}, text="三。")
        log3 = store3.get_data("imprint", "log", []) or []
        check("P01 旧路径：max_log 上限保留（只留最近 2 条、counter=3）",
              len(log3) == 2
              and [e.get("id") for e in log3] == [2, 3]
              and [e.get("action") for e in log3] == ["第二件", "第三件"]
              and store3.get_data("imprint", "counter") == 3,
              brief({"log": log3, "counter": store3.get_data("imprint", "counter")}))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5 = make_store()
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        before5 = snap(store5)
        res5 = execute(gateway5, {"action": "摧毁钟楼"}, text="钟楼倒了。")
        log5 = store5.get_data("imprint", "log", []) or []
        check("P01 开关 1 无作用域（无 builder）：旧路径直接写 log/counter/foundation",
              before5 != snap(store5)
              and res5.get("logged") is True and res5.get("importance") == "高"
              and len(log5) == 1 and log5[0].get("action") == "摧毁钟楼"
              and store5.get_data("imprint", "counter") == 1
              and store5.get_data("world_foundation", "imprint:1") is not None
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief({"res": res5, "log": log5}))


# ============================================================
# P02/P03 开关 1 提案不落盘 + 提交 log/counter/高重要性 foundation
# ============================================================
def test_p02_p03_proposal_and_commit() -> None:
    print("-- P02/P03 开关 1：提案不落盘 / 提交 log+counter+高重要性 foundation --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "火光里，灯塔的轮廓塌了下去。"
        before = snap(store)
        res = execute(gateway, {"action": "摧毁灯塔", "place": "旧码头"},
                      text=draft)
        after = snap(store)
        check("P02 提案期不落盘（StateStore 快照不变）",
              before == after and res.get("logged") is True
              and res.get("importance") == "高"
              and res.get("note") == "印记已记录（重要性：高）。世界已记住这一行为（写入地基，不随老化删除）。",
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("P02 imprint log/counter/world_foundation 均未落已提交状态",
              store.get_data("imprint", "log") is None
              and store.get_data("imprint", "counter") is None
              and store.get_data("world_foundation", "imprint:1") is None,
              brief({"log": store.get_data("imprint", "log"),
                     "counter": store.get_data("imprint", "counter"),
                     "found": store.get_data("world_foundation", "imprint:1")}))
        prop = scope.proposals[0] if scope.proposals else None
        entry = {"id": 1, "round": 1, "actor": "PC", "action": "摧毁灯塔",
                 "target": "无", "place": "旧码头", "intent": "有意",
                 "importance": "高", "importance_tags": []}
        check("P02 提案进入作用域，ops=set_data counter → set_data log → write_foundation",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "set_data", "write_foundation"]
              and prop.ops[0].get("type") == "imprint"
              and prop.ops[0].get("key") == "counter"
              and prop.ops[0].get("value") == 1
              and prop.ops[1].get("type") == "imprint"
              and prop.ops[1].get("key") == "log"
              and prop.ops[1].get("value") == [entry]
              and prop.ops[2].get("key") == "imprint:1"
              and prop.ops[2].get("layer") == "global"
              and prop.ops[2].get("value")
              == {"round": 1, "action": "摧毁灯塔", "target": "无", "place": "旧码头"}
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("P02 提案证据绑定当前草稿 + system_record",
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
        check("P03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        log = store.get_data("imprint", "log", []) or []
        check("P03 提交落 imprint log+counter（字段齐全）",
              store.get_data("imprint", "counter") == 1
              and len(log) == 1 and log[0] == entry,
              brief({"log": log, "counter": store.get_data("imprint", "counter")}))
        found = store.get_data("world_foundation", "imprint:1")
        check("P03 提交落高重要性 foundation（值 + global layer）",
              found == {"round": 1, "action": "摧毁灯塔", "target": "无", "place": "旧码头"}
              and store.get_foundation_layer("imprint:1") == "global",
              brief({"found": found,
                     "layer": store.get_foundation_layer("imprint:1")}))
        check("P03 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "set_data", "write_foundation"]
              and receipt.writes[2].get("type") == "world_foundation"
              and receipt.writes[2].get("layer") == "global"
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("P03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 低重要性：只写 log+counter，不写 foundation
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2, sid="s-imprint-low")
        draft2 = "你低声念了一句谁也听不清的话。"
        r_low = execute(gateway2, {"action": "低语", "intent": "无意"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        check("P03 低重要性提案不含 write_foundation",
              r_low.get("logged") is True and r_low.get("importance") == "低"
              and r_low.get("note") == "印记已记录（重要性：低）。"
              and prop2 is not None
              and [op.get("op") for op in prop2.ops] == ["set_data", "set_data"],
              brief(prop2.public() if prop2 else None))
        rep_low = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("P03 低重要性提交后无 foundation（log+counter 落盘）",
              rep_low is not None and rep_low.rolled_back is False
              and store2.get_data("imprint", "counter") == 1
              and len(store2.get_data("imprint", "log", []) or []) == 1
              and store2.get_data("world_foundation", "imprint:1") is None
              and store2.list_foundation() == {},
              brief({"found": store2.list_foundation(),
                     "report": rep_low.public() if rep_low else None}))

        # 工具 schema 不改（盲 AI）：参数保持原字段，无 evidence/system_record
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("P03 工具 schema 不扩充（原 4 参数，无 evidence/system_record）",
              names == ["action", "intent", "place", "target"]
              and (params or {}).get("required") == ["action"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# P04 回滚不落盘
# ============================================================
def test_p04_rollback() -> None:
    print("-- P04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你放走了囚室里的人。"
        before = snap(store)
        execute(gateway, {"action": "放走囚犯"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("P04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("imprint", "log") is None
              and store.get_data("imprint", "counter") is None
              and store.list_foundation() == {},
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("P04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 log/counter/foundation
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2, sid="s-imprint-rb2")
        before2 = snap(store2)
        draft2 = "你把钥匙丢进了井里。"
        execute(gateway2, {"action": "摧毁铁桥"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("P04 前置：提交 log/counter/foundation 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("imprint", "counter") == 1
              and len(store2.get_data("imprint", "log", []) or []) == 1
              and store2.get_data("world_foundation", "imprint:1") is not None,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("P04 提交后 restore 回滚：log/counter/foundation 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and store2.get_data("imprint", "log") is None
              and store2.get_data("imprint", "counter") is None
              and store2.list_foundation() == {}
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# P05 读己写（log/counter）+ get_tags 判定
# ============================================================
def test_p05_read_own_write_and_tags() -> None:
    print("-- P05 开关 1：同轮 handler 读己写 + get_tags 判定 --")
    with env_switch("1"):
        store = make_store()
        ent_high = store.create_entity("npc", {"core": {"name": "老周"}}, source="test")
        store.add_tag(ent_high, "线索", source="test")
        ent_plain = store.create_entity("npc", {"core": {"name": "小李"}}, source="test")
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你顺着老周留下的记号往前走。"
        before = snap(store)
        r1 = execute(gateway, {"action": "记下记号", "intent": "无意"}, text=draft)
        r2 = execute(gateway, {"action": "询问", "target": "老周", "intent": "有意"},
                     text=draft)
        r3 = execute(gateway, {"action": "交谈", "target": "小李", "intent": "有意"},
                     text=draft)
        check("P05 第二次调用读到第一次提案（counter=2、log 含前一条）",
              r1.get("importance") == "低"
              and r2.get("importance") == "中高"
              and r3.get("importance") == "中"
              and len(scope.proposals) == 3
              and scope.proposals[1].ops[0].get("value") == 2
              and [e.get("id") for e in scope.proposals[1].ops[1].get("value", [])]
              == [1, 2]
              and [e.get("id") for e in scope.proposals[2].ops[1].get("value", [])]
              == [1, 2, 3],
              brief({"r1": r1, "r2": r2, "r3": r3,
                     "ops2": scope.proposals[1].ops if len(scope.proposals) > 1 else None}))
        check("P05 get_tags 读法保留：线索 tag → 中高，无 tag → 中",
              r2.get("importance") == "中高" and r3.get("importance") == "中")
        check("P05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("imprint", "log") is None
              and store.get_data("imprint", "counter") is None,
              brief({"log": store.get_data("imprint", "log")}))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        log = store.get_data("imprint", "log", []) or []
        check("P05 提交后三条按序落盘（counter=3、log 3 条、仅第 2 条高重要性 foundation）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 3
              and store.get_data("imprint", "counter") == 3
              and [e.get("id") for e in log] == [1, 2, 3]
              and [e.get("importance") for e in log] == ["低", "中高", "中"]
              and store.get_data("world_foundation", "imprint:1") is None
              and store.get_data("world_foundation", "imprint:2") is None
              and store.get_data("world_foundation", "imprint:3") is None,
              brief({"log": log, "report": rep.public() if rep else None}))

        # 高重要性 + 读己写：两条高重要性提案各自 foundation
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2, sid="s-imprint-read2")
        draft2 = "你把两座桥都烧了。"
        execute(gateway2, {"action": "烧毁东桥"}, text=draft2)
        execute(gateway2, {"action": "烧毁西桥"}, text=draft2)
        check("P05 两条高重要性提案 ops 均含 foundation，id 递增",
              len(scope2.proposals) == 2
              and [op.get("op") for op in scope2.proposals[0].ops]
              == ["set_data", "set_data", "write_foundation"]
              and [op.get("op") for op in scope2.proposals[1].ops]
              == ["set_data", "set_data", "write_foundation"]
              and scope2.proposals[1].ops[0].get("value") == 2
              and scope2.proposals[1].ops[2].get("key") == "imprint:2",
              brief([p.public() for p in scope2.proposals]))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("P05 提交后两条 foundation 落盘",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 2
              and (store2.get_data("world_foundation", "imprint:1") or {})
              .get("action") == "烧毁东桥"
              and (store2.get_data("world_foundation", "imprint:2") or {})
              .get("action") == "烧毁西桥",
              brief({"f1": store2.get_data("world_foundation", "imprint:1"),
                     "f2": store2.get_data("world_foundation", "imprint:2")}))


# ============================================================
# P06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_p06_system_record_evidence() -> None:
    print("-- P06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"action": "凿沉船只"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("P06 草稿为空时提案证据仅有 system_record",
              res.get("logged") is True and res.get("importance") == "高"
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
            state=store, final_text="船沉下去的时候，码头上没有人出声。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("P06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and (store.get_data("imprint", "log", []) or [{}])[0]
              .get("action") == "凿沉船只",
              brief({"report": rep.public() if rep else None,
                     "log": store.get_data("imprint", "log")}))
        check("P06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2, sid="s-imprint-ev2")
        draft2 = "海雾漫上石阶，有人在雾里低声交谈。"
        execute(gateway2, {"action": "低语"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("P06 草稿非空：叙事引文 + system_record 混合证据",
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
        check("P06 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3, sid="s-imprint-ev3")
        draft3 = "你把火种收进怀里。"
        execute(gateway3, {"action": "释放囚徒"}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("P06 终稿改写：system_record 仍有效、叙事锚点标 stale",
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
# P07 owner 审计
# ============================================================
def test_p07_owner_audit() -> None:
    print("-- P07 开关 1：owner 审计记在 player_imprint 名下 --")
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
            draft = "你把灯塔点着了。"
            execute(gateway, {"action": "烧毁灯塔"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            imp_recs = [r for r in recs if r.get("state_type") == "imprint"]
            found_recs = [r for r in recs
                          if r.get("state_type") == "world_foundation"]
            check("P07 工具归属仍是 player_imprint（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("P07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("P07 imprint set_data 审计记在 player_imprint 名下（非 engine）",
                  len(imp_recs) >= 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in imp_recs),
                  brief(imp_recs))
            check("P07 world_foundation 审计记在 player_imprint 名下",
                  len(found_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in found_recs),
                  brief(found_recs))
            check("P07 提交后 log/counter/foundation 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and store.get_data("imprint", "counter") == 1
                  and len(store.get_data("imprint", "log", []) or []) == 1
                  and store.get_data("world_foundation", "imprint:1") is not None,
                  brief({"counter": store.get_data("imprint", "counter"),
                         "found": store.get_data("world_foundation", "imprint:1")}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# P08 静态断言
# ============================================================
def test_p08_static_assertions() -> None:
    print("-- P08 静态断言：只迁移这一支 / on_round_end 不改 / schema 不改 / 无私有写口 --")
    source = (ROOT / "coc" / "player_imprint.py").read_text(encoding="utf-8")
    handler = source.split("def log_imprint(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    builder_part = handler.split("if builder is not None:", 1)[1].split(
        'note = f"印记已记录（重要性：{importance}）。"', 1)[0]
    judge_block = source.split("def _judge_importance(", 1)[1].split(
        "def _age(", 1)[0]
    append_block = source.split("def _append(", 1)[1].split(
        "def _next_id(", 1)[0]
    next_id_block = source.split("def _next_id(", 1)[1]
    make_block = source.split("def _make(", 1)[1].split("def _append(", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1].split(
        "def _capture_extreme_checks", 1)[0]
    capture_block = source.split("def _capture_extreme_checks", 1)[1].split(
        "def _judge_importance", 1)[0]
    age_block = source.split("def _age(", 1)[1].split("def _make(", 1)[0]
    schema_block = source.split('name="gen__log_imprint",', 1)[1].split(
        "handler=log_imprint,", 1)[0]

    check("P08 gen__log_imprint 以 write_mode=\"proposal\" 注册",
          'write_mode="proposal"' in source
          and "handler=log_imprint," in source)
    check("P08 handler 有 builder 分支（经 helper 传 builder，不碰 ctx.state）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and "builder=builder" in builder_part
          and "ctx.state" not in builder_part)
    check("P08 _judge_importance 有 builder 分支（entity/tags 只经 builder）",
          "builder.find_entity_by_name(target)" in judge_block
          and 'builder.get_tags(ent["id"])' in judge_block
          and 'ctx.state.find_entity_by_name(target)' in judge_block
          and 'ctx.state.get_tags(ent["id"])' in judge_block
          and '("关键人物", "危险源", "线索")' in judge_block)
    check("P08 _append 有 builder 分支（log/foundation 只经 builder）",
          'builder.get_data("imprint", "log", [])' in append_block
          and 'builder.set_data("imprint", "log", log)' in append_block
          and 'builder.write_foundation(' in append_block
          and 'f"imprint:{entry[\'id\']}"' in append_block
          and 'ctx.state.get_data("imprint", "log", [])' in append_block
          and 'ctx.state.set_data("imprint", "log", log, source=self.name)' in append_block
          and 'ctx.state.write_foundation(' in append_block)
    check("P08 _next_id 有 builder 分支（counter 只经 builder）",
          'builder.get_data("imprint", "counter", 0)' in next_id_block
          and 'builder.set_data("imprint", "counter", n)' in next_id_block
          and 'ctx.state.get_data("imprint", "counter", 0)' in next_id_block
          and 'ctx.state.set_data("imprint", "counter", n, source=self.name)'
              in next_id_block)
    check("P08 _make 的轮次： builder.scope.round_no / ctx.state.get_round()",
          "builder.scope.round_no" in make_block
          and "ctx.state.get_round()" in make_block)
    check("P08 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("P08 无 builder 旧路径逐字保留",
          "importance = self._judge_importance(ctx, action, args.get(\"target\", \"\")," in handler
          and 'self._append(ctx, entry)' in handler
          and 'note = f"印记已记录（重要性：{importance}）。"' in handler
          and 'note += "世界已记住这一行为（写入地基，不随老化删除）。"' in handler)
    check("P08 importance 判定/截断/上限语义保留（两路同源）",
          'if re.search(cfg["world_verbs"], action):' in source
          and 'action[:30]' in handler and '[:20]' in handler
          and append_block.count('log[-TUNABLE["player_imprint"]["max_log"]:]') == 2
          and handler.count('note = f"印记已记录（重要性：{importance}）。"') == 2
          and handler.count('note += "世界已记住这一行为（写入地基，不随老化删除）。"') == 2)
    check("P08 on_round_end 未被本支改动（仍直接写、无 builder）",
          "current_proposal_builder" not in on_round_end
          and "builder" not in on_round_end
          and "self._make(ctx," in on_round_end
          and "self._append(ctx," in on_round_end
          and "builder" not in capture_block
          and "builder" not in age_block)
    check("P08 工具 schema 未扩充（原参数，无 evidence/system_record）",
          '"action"' in schema_block and '"target"' in schema_block
          and '"place"' in schema_block and '"intent"' in schema_block
          and '"required": ["action"]' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("P08 新代码不碰 StateStore 私有成员",
          "_typed_data" not in source and "_events" not in source)
    hits = []
    for folder in ("coc", "modules"):
        for path in (ROOT / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if 'write_mode="proposal"' in text:
                hits.append(f"{folder}/{path.name}")
    check("P08 只迁移已登记工具（期望清单集中 tests/_proposal_tools.py）",
          sorted(hits) == sorted(PROPOSAL_TOOL_FILES),
          brief(sorted(hits)))
    check("P08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("P08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("印记工具两阶段迁移 gen__log_imprint（player_imprint）：")
    test_p01_switch_zero_old_path()
    test_p02_p03_proposal_and_commit()
    test_p04_rollback()
    test_p05_read_own_write_and_tags()
    test_p06_system_record_evidence()
    test_p07_owner_audit()
    test_p08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
