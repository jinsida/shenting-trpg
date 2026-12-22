# -*- coding: utf-8 -*-
"""extraction 内容工具两阶段迁移：gen__register_content 验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
R01 开关 0 / 无 builder：旧直接路径逐字兼容（直接落 extraction.contents + event、
    content_type 非白名单落 other、内容 120 字截断、事件 detail 40 字截断、
    上限/实体引用/空内容拒绝原文不变）；开关 1 无作用域仍走旧路径；
R02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
R03 开关 1：S6 提交落 extraction.contents + event（公开写口、回执、writer/证据）；
R04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
R05 开关 1：读己写（contents 叠加 / pending 实体引用 / 轮次取 scope.round_no）；
R06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
R07 开关 1：owner 审计（提交写入记在 structured_extraction 名下）；
R08 开关 1：拒绝语义（上限 / 实体引用 / 空内容）不产提案、不写；
R09 静态断言：gen__register_content 以集中计数校验；其他工具与
    on_round_end 不改；不新增 builder op；schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_register_content_two_phase.py``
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
from coc.structured_extraction import StructuredExtraction, CONTENT_TYPES  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_COUNTS, PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__register_content"
MODULE_NAME = "structured_extraction"
CFG = config.TUNABLE["structured_extraction"]
NOTE = "内容已入档案（历史轮次被裁剪后依然可查、可引用）。"
LIMIT_TEXT = f"本轮内容记录已达上限（{CFG['max_contents_per_round']}）。"
EMPTY_DATA_TEXT = "content_data 不能为空。"


def entity_missing_text(entity_id: str) -> str:
    return (f"引用冲突：实体 {entity_id or '(空)'} 未注册，"
            f"内容必须挂在已登记实体上（实体由后台自动登记，或用实体白名单中的 ID）。")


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
    ctx = ModuleContext(store, ai, bus, "extraction-content-test", 0)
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
               sid: str = "s-extraction-content", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def event_of(store: StateStore, index: int = 0) -> dict:
    events = store.get_events()
    return events[index] if len(events) > index else {}


def new_entity(store: StateStore, name: str = "笔记本") -> str:
    return store.create_entity("item", {"core": {"name": name}}, source="test")


# ============================================================
# R01 开关 0 旧路径 + 无 builder 旧路径 + 拒绝/截断/内容类型语义
# ============================================================
def test_r01_switch_zero_old_path() -> None:
    print("-- R01 开关 0 / 无 builder：旧直接路径与截断/拒绝语义 --")
    with env_switch("0"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        ent_id = new_entity(store, "笔记本")
        before = snap(store)
        res = execute(gateway, {"entity_id": ent_id, "content_type": "address",
                                "content_data": "旧钟楼地下室，第三排书架后。"},
                      text="你记下地址。")
        contents = store.get_data("extraction", "contents") or {}
        c1 = contents.get("cont_1") or {}
        check("R01 开关 0：旧路径直接落 extraction.contents + 返回形状不变",
              before != snap(store)
              and res == {"allowed": True, "registered": True,
                          "status": "registered", "content_id": "cont_1",
                          "note": NOTE}
              and c1 == {"content_id": "cont_1", "entity_id": ent_id,
                         "entity_name": "笔记本", "content_type": "address",
                         "content_data": "旧钟楼地下室，第三排书架后。",
                         "discovered_round": 1, "status": "active"},
              brief({"res": res, "contents": contents}))
        ev = event_of(store)
        check("R01 开关 0：event 字段不变（actor/target/action/detail/round）",
              ev.get("actor") == "内容提取" and ev.get("target") == "笔记本"
              and ev.get("action") == "address"
              and ev.get("detail") == "旧钟楼地下室，第三排书架后。"
              and ev.get("round") == 1,
              brief(ev))
        check("R01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("R01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 合法 content_type 保留；字符串内容 120 字截断、事件 detail 40 字截断
        # （非白名单值由工具 schema enum 拦截，handler 内 else "other" 兜底保留，
        # 见 R09 静态断言两路一致）
        long_text = "九" * 130
        res2 = execute(gateway, {"entity_id": ent_id, "content_type": "message",
                                 "content_data": long_text}, text="你抄下暗号。")
        contents = store.get_data("extraction", "contents") or {}
        c2 = contents.get("cont_2") or {}
        check("R01 旧路径：content_type 保留 / 内容 120 截断 / detail 40 截断",
              res2.get("content_id") == "cont_2"
              and c2.get("content_type") == "message"
              and c2.get("content_data") == long_text[:120]
              and len(c2.get("content_data") or "") == 120
              and event_of(store, 1).get("action") == "message"
              and event_of(store, 1).get("detail") == long_text[:40],
              brief({"res2": res2, "c2": c2, "ev": event_of(store, 1)}))

        # dict 内容先 json.dumps 再截断 120
        payload = {"address": "十" * 200}
        dumped = json.dumps(payload, ensure_ascii=False)
        res3 = execute(gateway, {"entity_id": ent_id, "content_type": "other",
                                 "content_data": payload}, text="你记下留言。")
        contents = store.get_data("extraction", "contents") or {}
        c3 = contents.get("cont_3") or {}
        check("R01 旧路径：对象内容 json.dumps 后 120 截断、编号顺延",
              res3.get("content_id") == "cont_3"
              and c3.get("content_type") == "other"
              and c3.get("content_data") == dumped[:120]
              and len(c3.get("content_data") or "") == 120
              and event_of(store, 2).get("detail") == dumped[:40]
              and event_of(store, 2).get("target") == "笔记本",
              brief({"res3": res3, "c3": c3, "ev": event_of(store, 2)}))

        # 第 4 条 → 本轮上限拒绝原文不变、不写
        res4 = execute(gateway, {"entity_id": ent_id, "content_type": "clue",
                                 "content_data": "第四条"}, text="你又想记一条。")
        check("R01 旧路径：本轮上限拒绝原文不变且不写",
              res4 == {"allowed": False, "registered": False,
                       "status": "rejected", "reason": LIMIT_TEXT}
              and len(store.get_data("extraction", "contents") or {}) == 3
              and len(store.get_events()) == 3,
              brief(res4))

        # 拒绝语义：实体引用缺失 / 空 entity_id / 空内容 均不写
        store_b = make_store()
        gateway_b, _mb, _bb, _cb = build_gateway(store_b)
        ent_b = new_entity(store_b, "地图")
        before_b = snap(store_b)
        rej_missing = execute(gateway_b, {"entity_id": "npc_missing",
                                          "content_type": "clue",
                                          "content_data": "x"},
                              text="你写下一条。")
        rej_empty_id = execute(gateway_b, {"entity_id": "",
                                           "content_type": "clue",
                                           "content_data": "x"},
                               text="你写下一条。")
        rej_empty_data = execute(gateway_b, {"entity_id": ent_b,
                                             "content_type": "clue",
                                             "content_data": "   "},
                                 text="你写下一条。")
        check("R01 旧路径：实体引用缺失拒绝原文不变",
              rej_missing == {"allowed": False, "registered": False,
                              "status": "rejected",
                              "reason": entity_missing_text("npc_missing")},
              brief(rej_missing))
        check("R01 旧路径：空 entity_id 拒绝原文不变",
              rej_empty_id == {"allowed": False, "registered": False,
                               "status": "rejected",
                               "reason": entity_missing_text("")},
              brief(rej_empty_id))
        check("R01 旧路径：空 content_data 拒绝原文不变且拒绝不写",
              rej_empty_data == {"allowed": False, "registered": False,
                                 "status": "rejected", "reason": EMPTY_DATA_TEXT}
              and snap(store_b) == before_b
              and store_b.get_data("extraction", "contents") is None
              and store_b.get_events() == [],
              brief(rej_empty_data))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5 = make_store()
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        ent5 = new_entity(store5, "地图")
        before5 = snap(store5)
        res5 = execute(gateway5, {"entity_id": ent5, "content_type": "clue",
                                  "content_data": "出口在井底"}, text="你记下线索。")
        c5 = (store5.get_data("extraction", "contents") or {}).get("cont_1") or {}
        check("R01 开关 1 无作用域（无 builder）：旧路径直接写 contents/event",
              before5 != snap(store5)
              and res5.get("content_id") == "cont_1"
              and c5.get("content_data") == "出口在井底"
              and c5.get("entity_name") == "地图"
              and event_of(store5).get("detail") == "出口在井底"
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief({"res": res5, "contents": store5.get_data("extraction", "contents")}))


# ============================================================
# R02/R03 开关 1 提案不落盘 + 提交 contents/event
# ============================================================
def test_r02_r03_proposal_and_commit() -> None:
    print("-- R02/R03 开关 1：提案不落盘 / 提交 contents + event --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        ent_id = new_entity(store, "笔记本")
        scope = open_scope(gateway, store)
        draft = "你在抽屉里发现一本旧笔记本。"
        before = snap(store)
        res = execute(gateway, {"entity_id": ent_id, "content_type": "address",
                                "content_data": "旧钟楼地下室，第三排书架后。"},
                      text=draft)
        after = snap(store)
        check("R02 提案期不落盘（StateStore 快照不变）",
              before == after
              and res == {"allowed": True, "registered": True,
                          "status": "registered", "content_id": "cont_1",
                          "note": NOTE},
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("R02 extraction / event_log 均未落已提交状态",
              store.get_data("extraction", "contents") is None
              and store.get_events() == [],
              brief({"contents": store.get_data("extraction", "contents"),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        op_contents = (prop.ops[0].get("value") or {}) if prop and prop.ops else {}
        c1 = op_contents.get("cont_1") or {}
        check("R02 提案进入作用域，ops=set_data → append_event",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "append_event"]
              and prop.ops[0].get("type") == "extraction"
              and prop.ops[0].get("key") == "contents"
              and c1.get("content_id") == "cont_1"
              and c1.get("entity_id") == ent_id
              and c1.get("entity_name") == "笔记本"
              and c1.get("content_type") == "address"
              and c1.get("content_data") == "旧钟楼地下室，第三排书架后。"
              and c1.get("discovered_round") == 1
              and c1.get("status") == "active"
              and prop.ops[1].get("actor") == "内容提取"
              and prop.ops[1].get("target") == "笔记本"
              and prop.ops[1].get("action") == "address"
              and prop.ops[1].get("detail") == "旧钟楼地下室，第三排书架后。"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("R02 提案证据绑定当前草稿 + system_record",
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
        check("R03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        contents = store.get_data("extraction", "contents") or {}
        check("R03 提交落 extraction.contents（字段齐全）",
              contents.get("cont_1") == {
                  "content_id": "cont_1", "entity_id": ent_id,
                  "entity_name": "笔记本", "content_type": "address",
                  "content_data": "旧钟楼地下室，第三排书架后。",
                  "discovered_round": 1, "status": "active"},
              brief(contents))
        check("R03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "内容提取"
              and event_of(store).get("target") == "笔记本"
              and event_of(store).get("action") == "address"
              and event_of(store).get("detail") == "旧钟楼地下室，第三排书架后。"
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("R03 回执记录工具/writer/writes/证据",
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
        check("R03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：参数保持原字段，无 evidence/system_record
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("R03 工具 schema 不扩充（原 3 参数，无 evidence/system_record）",
              names == sorted(["entity_id", "content_type", "content_data"])
              and (params or {}).get("required")
              == ["entity_id", "content_type", "content_data"]
              and ((params or {}).get("properties", {})
                   .get("content_type", {}).get("enum")) == list(CONTENT_TYPES)
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# R04 回滚不落盘
# ============================================================
def test_r04_rollback() -> None:
    print("-- R04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        ent_id = new_entity(store, "笔记本")
        scope = open_scope(gateway, store)
        draft = "那页纸上写着一个地址。"
        before = snap(store)
        execute(gateway, {"entity_id": ent_id, "content_type": "address",
                          "content_data": "旧钟楼地下室"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("R04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("extraction", "contents") is None
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("R04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 contents/events
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        ent2 = new_entity(store2, "笔记本")
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "你把纸条塞回口袋。"
        execute(gateway2, {"entity_id": ent2, "content_type": "message",
                           "content_data": "明晚十点，码头见。"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("R04 前置：提交后 contents/events 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and (store2.get_data("extraction", "contents") or {})
              .get("cont_1", {}).get("content_data") == "明晚十点，码头见。"
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("R04 提交后 restore 回滚：contents/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# R05 读己写（contents 叠加 / pending 实体引用 / 轮次取 scope.round_no）
# ============================================================
def test_r05_read_own_write() -> None:
    print("-- R05 开关 1：同作用域读己写 / pending 实体引用 / 轮次 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        ent_id = new_entity(store, "笔记本")
        scope = open_scope(gateway, store)
        draft = "你翻着笔记本，越看越不安。"
        before = snap(store)
        r1 = execute(gateway, {"entity_id": ent_id, "content_type": "message",
                               "content_data": "第一条：钟楼地下室"},
                     text=draft)
        r2 = execute(gateway, {"entity_id": ent_id, "content_type": "name",
                               "content_data": "第二条：阁楼钥匙"},
                     text=draft)
        probe = tool_proposal.ProposalBuilder(scope, tool="probe__later",
                                              writer="probe")
        seen = probe.get_data("extraction", "contents", {}) or {}
        check("R05 第二次调用读到第一次提案（cont_1 顺延到 cont_2）",
              r1.get("content_id") == "cont_1"
              and r2.get("content_id") == "cont_2"
              and len(scope.proposals) == 2
              and (seen.get("cont_1") or {}).get("content_data")
              == "第一条：钟楼地下室"
              and (seen.get("cont_2") or {}).get("content_data")
              == "第二条：阁楼钥匙",
              brief({"r1": r1, "r2": r2, "seen": seen}))
        check("R05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("extraction", "contents") is None
              and store.get_events() == [])
        rep = gateway.commit_proposals(state=store, final_text=draft)
        contents = store.get_data("extraction", "contents") or {}
        check("R05 提交后两条提案按序落盘（contents 两条 + event 两条）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and (contents.get("cont_1") or {}).get("content_data")
              == "第一条：钟楼地下室"
              and (contents.get("cont_2") or {}).get("content_data")
              == "第二条：阁楼钥匙"
              and (contents.get("cont_2") or {}).get("content_type") == "name"
              and len(store.get_events()) == 2
              and [e.get("detail") for e in store.get_events()]
              == ["第一条：钟楼地下室", "第二条：阁楼钥匙"],
              brief({"contents": contents, "events": store.get_events(),
                     "report": rep.public() if rep else None}))

        # pending 实体引用：builder.get_entity 读到本作用域 create_entity 叠加
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        tid = scope2.allocate_temp_id("item")
        pending = tool_proposal.ToolProposal(
            tool="probe__entity", writer="probe",
            session_id=scope2.session_id, round_no=scope2.round_no,
            ops=[{"op": "create_entity", "temp_id": tid, "etype": "item",
                  "data": {"core": {"name": "草图"}}}],
            temp_ids=[tid])
        scope2.add_proposal(pending)
        before2 = snap(store2)
        r3 = execute(gateway2, {"entity_id": tid, "content_type": "clue",
                                "content_data": "坐标在背面"},
                     text="你摊开那张草图。")
        prop3 = scope2.proposals[1] if len(scope2.proposals) > 1 else None
        val3 = (prop3.ops[0].get("value") or {}) if prop3 and prop3.ops else {}
        c3 = val3.get("cont_1") or {}
        check("R05 pending 实体经 builder 视图可见（不误拒、不落真实实体）",
              r3.get("allowed") is True and r3.get("content_id") == "cont_1"
              and c3.get("entity_id") == tid
              and c3.get("entity_name") == "草图"
              and store2.get_entity(tid) is None
              and store2.get_data("extraction", "contents") is None
              and before2 == snap(store2),
              brief({"r3": r3, "c3": c3, "entity": store2.get_entity(tid)}))
        check("R05 pending 提案依赖引用 temp 实体（deps 指向创建提案）",
              prop3 is not None and pending.proposal_id in (prop3.deps or []),
              brief({"deps": prop3.deps if prop3 else None,
                     "pending_id": pending.proposal_id}))

        # 轮次取 builder.scope.round_no（不是状态库 get_round）
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        ent3 = new_entity(store3, "笔记本")
        scope3 = open_scope(gateway3, store3, round_no=5)
        execute(gateway3, {"entity_id": ent3, "content_type": "address",
                           "content_data": "五号地址"}, text="你记下地址。")
        prop_round = scope3.proposals[0] if scope3.proposals else None
        val_round = ((prop_round.ops[0].get("value") or {}).get("cont_1") or {}) \
            if prop_round and prop_round.ops else {}
        check("R05 提案轮次取 builder.scope.round_no（非 store.get_round）",
              prop_round is not None
              and val_round.get("discovered_round") == 5
              and store3.get_round() == 1
              and store3.get_data("extraction", "contents") is None,
              brief({"val": val_round, "store_round": store3.get_round()}))


# ============================================================
# R06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_r06_system_record_evidence() -> None:
    print("-- R06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        ent_id = new_entity(store, "笔记本")
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"entity_id": ent_id, "content_type": "clue",
                                "content_data": "暗号"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("R06 草稿为空时提案证据仅有 system_record",
              res.get("content_id") == "cont_1"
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
        check("R06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and (store.get_data("extraction", "contents") or {})
              .get("cont_1", {}).get("content_data") == "暗号",
              brief({"report": rep.public() if rep else None,
                     "contents": store.get_data("extraction", "contents")}))
        check("R06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        ent2 = new_entity(store2, "笔记本")
        scope2 = open_scope(gateway2, store2)
        draft2 = "海雾漫上石阶，有人在雾里低声交谈。"
        execute(gateway2, {"entity_id": ent2, "content_type": "message",
                           "content_data": "海雾里的低语"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("R06 草稿非空：叙事引文 + system_record 混合证据",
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
        check("R06 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        ent3 = new_entity(store3, "笔记本")
        scope3 = open_scope(gateway3, store3)
        draft3 = "潮水退去后，礁石上多了一行刻痕。"
        execute(gateway3, {"entity_id": ent3, "content_type": "clue",
                           "content_data": "刻痕"}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("R06 终稿改写：system_record 仍有效、叙事锚点标 stale",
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
# R07 owner 审计
# ============================================================
def test_r07_owner_audit() -> None:
    print("-- R07 开关 1：owner 审计记在 structured_extraction 名下 --")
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
            ent_id = new_entity(store, "笔记本")
            scope = open_scope(gateway, store)
            draft = "钟摆在午夜停了一下。"
            execute(gateway, {"entity_id": ent_id, "content_type": "address",
                              "content_data": "午夜钟楼"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs
                        if r.get("state_type") == "extraction"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("R07 工具归属仍是 structured_extraction（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("R07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("R07 set_data 审计记在 structured_extraction 名下",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("R07 append_event 审计记在 structured_extraction 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("R07 提交后 contents 已落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and (store.get_data("extraction", "contents") or {})
                  .get("cont_1", {}).get("content_data") == "午夜钟楼",
                  brief(store.get_data("extraction", "contents")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# R08 开关 1 拒绝语义不产提案（上限 / 实体引用 / 空内容 / 截断保留）
# ============================================================
def test_r08_rejections_in_proposal_mode() -> None:
    print("-- R08 开关 1：拒绝语义不产提案不写 / 上限与截断保留 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        ent_id = new_entity(store, "地图")
        scope = open_scope(gateway, store)
        before = snap(store)
        rej_missing = execute(gateway, {"entity_id": "npc_missing",
                                        "content_type": "clue",
                                        "content_data": "x"},
                              text="你写下一条。")
        rej_empty_id = execute(gateway, {"entity_id": "",
                                         "content_type": "clue",
                                         "content_data": "x"},
                               text="你写下一条。")
        rej_empty_data = execute(gateway, {"entity_id": ent_id,
                                           "content_type": "clue",
                                           "content_data": "   "},
                                 text="你写下一条。")
        check("R08 实体引用缺失拒绝原文两路一致、不产提案",
              rej_missing == {"allowed": False, "registered": False,
                              "status": "rejected",
                              "reason": entity_missing_text("npc_missing")},
              brief(rej_missing))
        check("R08 空 entity_id 拒绝原文两路一致、不产提案",
              rej_empty_id == {"allowed": False, "registered": False,
                               "status": "rejected",
                               "reason": entity_missing_text("")},
              brief(rej_empty_id))
        check("R08 空 content_data 拒绝原文两路一致、不写",
              rej_empty_data == {"allowed": False, "registered": False,
                                 "status": "rejected", "reason": EMPTY_DATA_TEXT}
              and len(scope.proposals) == 0
              and before == snap(store)
              and store.get_data("extraction", "contents") is None
              and store.get_events() == [],
              brief({"rej": rej_empty_data,
                     "proposals": len(scope.proposals)}))

        # 成功 3 条（覆盖合法 content_type/截断/dict），第 4 条上限拒绝
        long_text = "九" * 130
        r1 = execute(gateway, {"entity_id": ent_id, "content_type": "other",
                               "content_data": long_text}, text="你记下暗号。")
        payload = {"k": "十" * 200}
        dumped = json.dumps(payload, ensure_ascii=False)
        r2 = execute(gateway, {"entity_id": ent_id, "content_type": "message",
                               "content_data": payload}, text="你记下留言。")
        r3 = execute(gateway, {"entity_id": ent_id, "content_type": "clue",
                               "content_data": "第三条"}, text="你记下线索。")
        r4 = execute(gateway, {"entity_id": ent_id, "content_type": "clue",
                               "content_data": "第四条"}, text="你又想记一条。")
        prop1 = scope.proposals[0] if scope.proposals else None
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        val1 = ((prop1.ops[0].get("value") or {}).get("cont_1") or {}) \
            if prop1 and prop1.ops else {}
        val2 = ((prop2.ops[0].get("value") or {}).get("cont_2") or {}) \
            if prop2 and prop2.ops else {}
        check("R08 content_type 保留 / 内容 120 / 事件 detail 40（提案态）",
              r1.get("content_id") == "cont_1"
              and val1.get("content_type") == "other"
              and val1.get("content_data") == long_text[:120]
              and (prop1.ops[1].get("detail") if prop1 and len(prop1.ops) > 1
                   else None) == long_text[:40],
              brief({"r1": r1, "val1": val1,
                     "op1": prop1.ops[1] if prop1 and len(prop1.ops) > 1 else None}))
        check("R08 对象内容 json.dumps 后 120 截断、编号顺延（提案态）",
              r2.get("content_id") == "cont_2"
              and val2.get("content_data") == dumped[:120]
              and r3.get("content_id") == "cont_3"
              and len(scope.proposals) == 3,
              brief({"r2": r2, "r3": r3, "val2": val2}))
        check("R08 第 4 条上限拒绝原文两路一致、不产提案不写",
              r4 == {"allowed": False, "registered": False,
                     "status": "rejected", "reason": LIMIT_TEXT}
              and len(scope.proposals) == 3
              and all(p.status == "proposed" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("extraction", "contents") is None
              and store.get_events() == [],
              brief({"r4": r4, "proposals": len(scope.proposals)}))


# ============================================================
# R09 静态断言
# ============================================================
def test_r09_static_assertions() -> None:
    print("-- R09 静态断言：只迁移 register_content / 其他工具不改 / schema 不改 --")
    source = (ROOT / "coc" / "structured_extraction.py").read_text(encoding="utf-8")
    handler = source.split("def register_content(args: dict) -> dict:", 1)[1].split(
        "        # ---- 物品获取统一路径 ----", 1)[0]
    builder_block = handler.split("if builder is not None:", 1)[1].split(
        "round_now = ctx.state.get_round()", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1].split(
        "def _inject_archive", 1)[0]
    on_player_input = source.split("def on_player_input", 1)[1].split(
        "def on_round_end", 1)[0]
    schema_block = source.split('name="gen__register_content",', 1)[1].split(
        "handler=register_content,", 1)[0]

    check("R09 gen__register_content 以 write_mode=\"proposal\" 注册（同模块集中计数）",
          'write_mode="proposal"' in source
          and source.count('write_mode="proposal"')
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and "handler=register_content," in source)
    check("R09 handler 有 builder 分支（实体/contents 读取、contents/append_event 只经 builder）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and "builder.get_entity(entity_id)" in handler
          and 'builder.get_data("extraction", "contents", {})' in handler
          and 'builder.set_data("extraction", "contents", contents)' in handler
          and 'builder.append_event("内容提取", target["data"]["core"].get("name", entity_id),'
          in handler
          and "ctx.state" not in builder_block,
          brief(builder_block[:320]))
    check("R09 builder 分支轮次取 builder.scope.round_no",
          "round_now = builder.scope.round_no" in handler)
    check("R09 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("R09 无 builder 旧路径逐字保留",
          "round_now = ctx.state.get_round()" in handler
          and "target = ctx.state.get_entity(entity_id) if entity_id else None"
          in handler
          and 'contents = ctx.state.get_data("extraction", "contents", {}) or {}'
          in handler
          and 'ctx.state.set_data("extraction", "contents", contents, source=self.name)'
          in handler
          and 'ctx.state.append_event("内容提取", target["data"]["core"].get("name", entity_id),'
          in handler)
    check("R09 上限/实体引用/空内容拒绝原文两路一致",
          handler.count("本轮内容记录已达上限（{cfg['max_contents_per_round']}）。") == 2
          and handler.count("content_data 不能为空。") == 2
          and handler.count("内容必须挂在已登记实体上（实体由后台自动登记，或用实体白名单中的 ID）。") == 2
          and handler.count("引用冲突：实体 {entity_id or '(空)'} 未注册，") == 2)
    check("R09 内容类型/截断/编号/返回形状两路一致",
          handler.count('args.get("content_type") if args.get("content_type") in CONTENT_TYPES else "other"') == 2
          and handler.count("json.dumps(data, ensure_ascii=False)[:120]") == 2
          and handler.count('str(data or "")[:120]') == 2
          and handler.count("data_str[:40]") == 2
          and handler.count('cont_id = f"cont_{len(contents) + 1}"') == 2
          and handler.count('return {"allowed": True, "registered": True, '
                            '"status": "registered",') == 2
          and handler.count('"note": "内容已入档案（历史轮次被裁剪后依然可查、可引用）。"}') == 2)
    check("R09 不新增 builder op / 不碰 identity/add_tag/placement",
          "create_entity" not in handler
          and "update_entity" not in handler
          and "set_entity_field" not in handler
          and "write_foundation" not in handler
          and "add_tag" not in handler
          and "set_placement" not in handler
          and "add_entry" not in handler
          and "_write_identity_entry" not in handler)
    check("R09 其他工具/钩子未迁移（全文件 current_proposal_builder 集中计数）",
          source.count("current_proposal_builder()")
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and "current_proposal_builder" not in on_round_end
          and "builder." not in on_round_end
          and "current_proposal_builder" not in on_player_input
          and 'ctx.state.get_data("extraction", "temp", [])' in on_round_end
          and "_try_upgrade(ctx" in on_round_end
          and 'ctx.state.set_data("extraction", "temp", keep, source=self.name)'
          in on_round_end)
    check("R09 工具 schema 未扩充（原 3 参数，无 evidence/system_record）",
          '"entity_id"' in schema_block and '"content_type"' in schema_block
          and '"content_data"' in schema_block
          and '"required": ["entity_id", "content_type", "content_data"]'
          in schema_block
          and "list(CONTENT_TYPES)" in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("R09 清单登记 coc/structured_extraction.py",
          "coc/structured_extraction.py" in PROPOSAL_TOOL_FILES)
    check("R09 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "._events" not in handler)
    check("R09 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("R09 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("extraction 内容工具两阶段迁移 gen__register_content（structured_extraction）：")
    test_r01_switch_zero_old_path()
    test_r02_r03_proposal_and_commit()
    test_r04_rollback()
    test_r05_read_own_write()
    test_r06_system_record_evidence()
    test_r07_owner_audit()
    test_r08_rejections_in_proposal_mode()
    test_r09_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
