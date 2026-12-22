# -*- coding: utf-8 -*-
"""实体登记工具两阶段迁移：gen__register_entity 验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
E01 开关 0 / 无 builder：旧直接路径逐字兼容（实体/标签/条目/坐标/事件直写、
    返回形状/来源校验/上限/同名确认/pending 语义不变）；开关 1 无作用域仍走旧路径；
E02 开关 1：提案期不落盘（StateStore 快照不变），legal 路径 ops =
    create_entity → add_tag → append_event → add_entity_entry → set_placement
    → set_data(npc_location)；S6 提交后实体/标签/条目/坐标/事件/npc_location
    全部落地；工具 schema 未扩充；
E03 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
E04 开关 1：pending 路径与 confirmed_existing 路径（只经 builder 写
    extraction temp / placement / npc_location / entity_entry，不新建重复实体）；
E05 开关 1：读己写（同作用域前序提案：新实体同名确认、pending 记录可被
    来源校验读到；轮次取 builder.scope.round_no）；
E06 开关 1：system_record 证据（草稿为空仅 system_record 仍可提交；
    草稿非空保留叙事引文；终稿改写使叙事锚点 stale 时仍可提交）；
E07 开关 1：owner 审计（提交写入记在 structured_extraction 名下）；
E08 开关 1：拒绝语义（空名 / 本轮上限）不产提案、不写；拒绝不污染作用域；
E09 静态断言：只迁移 gen__register_entity；acquire_item 等不改；
    不新增 builder op；schema 不扩充；无 StateStore 私有成员写口。

运行：``python -X utf8 -B tests/test_register_entity_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只落客观登记/坐标/事件/条目并做原子提交，
  不判断叙事语义；
· 剃刀 / 唯一写口：复用 ProposalBuilder 既有 op 与 StateStore / entity_model
  公开写口，不新增 builder op / 通用层；
· 盲 AI：工具名/参数 schema/结果形状不变，不引入提案/回执等内部词；
· 有序度：拒绝不产提案、不写；读失败/无场景按既有语义降级。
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
TOOL_NAME = "gen__register_entity"
MODULE_NAME = "structured_extraction"
NOTE_REGISTERED_WORLD = ("已登记。后续叙事提及请自然使用登记名（融入行文即可）。")
NOTE_CONFIRMED = "同名实体已存在于状态存储，本次视为确认引用（未重复登记）。"
NOTE_PENDING = (
    "已写入待确认名单：你可以继续提及该名称，但在转正前不得作为确定事实"
    "（不进入实体白名单、不写入世界地基）；被多次引用后将自动转正。"
    "请在叙事中自然使用该登记名（融入行文即可）。")
REASON_EMPTY = "实体名不能为空。"
MAX_ENTITIES = int(config.TUNABLE["structured_extraction"]["max_entities_per_round"])
REASON_LIMIT = f"本轮提取已达上限（{MAX_ENTITIES}）。"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 360) -> str:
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
    store.register_type("clock", version=1, description="测试时钟")
    return store


def add_entity(store: StateStore, etype: str, name: str, *,
               scene_only: bool = False, brief_text: str = "测试实体") -> str:
    return store.create_entity(
        etype, {"core": {"name": name, "brief": brief_text}},
        scene_only=scene_only, source="test")


def add_place(store: StateStore, name: str) -> str:
    return add_entity(store, "place", name, brief_text="测试场景")


def set_clock_place(store: StateStore, place_id: str) -> None:
    store.set_data("clock", "now", {"place": place_id}, source="test")


def build_gateway(store: StateStore):
    gateway = ToolGateway()
    module = StructuredExtraction()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "register-entity-test", 0)
    module.on_register(ctx)
    return gateway, module, bus, ctx


def execute(gateway: ToolGateway, args: dict, text: str = "",
            tool: str = TOOL_NAME) -> dict:
    async def _go():
        round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：handler 内写入归工具 owner。
            with state_access.writer_scope(gateway.writer_of(tool)):
                return await gateway.execute(tool, args)
        finally:
            round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-register-entity", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def by_name(store: StateStore, name: str) -> dict | None:
    for ent in store.list_entities(only_world=False):
        if ((ent.get("data") or {}).get("core") or {}).get("name") == name:
            return ent
    return None


def tag_names(store: StateStore, eid: str) -> list[str]:
    return [str(t.get("tag") or "") for t in (store.get_tags(eid) or [])]


def entry_rows(store: StateStore, eid: str) -> list[dict]:
    data = store.get_data("entity_entry", eid, {}) or {}
    rows = data.get("entries") if isinstance(data, dict) else []
    return list(rows or [])


def events(store: StateStore) -> list[dict]:
    return list(store.get_events() or [])


def locations(store: StateStore) -> dict:
    return store.get_data("npc_location", "locations") or {}


def extraction_temp(store: StateStore) -> list:
    return store.get_data("extraction", "temp", []) or []


# ============================================================
# E01 开关 0 旧路径 + 无 builder 旧路径 + 拒绝语义
# ============================================================
def test_e01_switch_zero_old_path() -> None:
    print("-- E01 开关 0 / 无 builder：旧直接路径与返回/拒绝语义 --")
    with env_switch("0"):
        store = make_store()
        place = add_place(store, "灰港码头")
        set_clock_place(store, place)
        gateway, _module, bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway,
                      {"etype": "npc", "name": "老陈", "brief": "码头船工",
                       "importance": "线索", "scope": "world"},
                      text="老陈从跳板上走下来。")
        check("E01 开关 0：旧路径直接写并返回 registered（返回形状逐字不变）",
              before != snap(store)
              and res == {"allowed": True, "registered": True,
                          "status": "registered", "entity_id": res.get("entity_id"),
                          "note": NOTE_REGISTERED_WORLD}
              and str(res.get("entity_id") or "").startswith("npc_"),
              brief(res))
        ent = by_name(store, "老陈")
        eid = str(ent.get("id") or "") if ent else ""
        check("E01 开关 0：create_entity + tags + entry + placement + event 全部直写",
              ent is not None and eid == res.get("entity_id")
              and ((ent.get("data") or {}).get("core") or {}).get("brief") == "码头船工"
              and isinstance((ent.get("data") or {}).get("personality_seed"), dict)
              and "线索" in tag_names(store, eid)
              and any(r.get("kind") == "identity"
                      and r.get("content") == "老陈：码头船工"
                      for r in entry_rows(store, eid))
              and ((ent.get("data") or {}).get("placement") or {}).get("scene_id") == place
              and any(ev.get("actor") == "结构化提取" and ev.get("target") == "老陈"
                      and ev.get("action") == "实体登记"
                      and ev.get("detail") == "npc/world（本轮 KP 叙事提及（经 KP 检验））"
                      for ev in events(store))
              and (locations(store).get(eid) or {}).get("status") == "present"
              and (locations(store).get(eid) or {}).get("last_known_place") == "灰港码头",
              brief({"ent": ent, "tags": tag_names(store, eid) if eid else [],
                     "entries": entry_rows(store, eid) if eid else [],
                     "events": events(store), "locs": locations(store)}))
        check("E01 开关 0：trace 保留且无提案作用域/提交报告",
              any(r.get("event") == "register_entity"
                  and r.get("detail") == f"[{eid}] 老陈（npc/world）"
                  for r in bus.records)
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("E01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 拒绝：空名 / 本轮上限（不写）
        store_r = make_store()
        gateway_r, _m_r, _b_r, _c_r = build_gateway(store_r)
        before_r = snap(store_r)
        empty = execute(gateway_r, {"etype": "npc", "name": "   "},
                        text="没有人。")
        check("E01 旧路径：空名拒绝原文不变且不写",
              empty == {"allowed": False, "registered": False,
                        "status": "rejected", "reason": REASON_EMPTY}
              and snap(store_r) == before_r,
              brief(empty))
        draft = "甲一、乙二、丙三先后出现。"
        ok_names = []
        for nm in ("甲一", "乙二", "丙三"):
            r = execute(gateway_r, {"etype": "item", "name": nm}, text=draft)
            ok_names.append(r.get("status"))
        over = execute(gateway_r, {"etype": "item", "name": "丁四"}, text=draft)
        check(f"E01 旧路径：本轮上限 {MAX_ENTITIES} 超出拒绝原文不变、不新建",
              ok_names == ["registered", "registered", "registered"]
              and over == {"allowed": False, "registered": False,
                           "status": "rejected", "reason": REASON_LIMIT}
              and by_name(store_r, "丁四") is None
              and len(store_r.list_entities(only_world=False)) == 3,
              brief({"ok": ok_names, "over": over,
                     "entities": [e.get("id") for e in
                                  store_r.list_entities(only_world=False)]}))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store2 = make_store()
        place2 = add_place(store2, "门厅")
        set_clock_place(store2, place2)
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        before2 = snap(store2)
        res2 = execute(gateway2,
                       {"etype": "npc", "name": "阿梅", "brief": "访客"},
                       text="阿梅推门进来。")
        ent2 = by_name(store2, "阿梅")
        check("E01 开关 1 无作用域（无 builder）：旧路径直接写状态",
              before2 != snap(store2) and res2.get("allowed") is True
              and res2.get("registered") is True
              and str(res2.get("entity_id") or "").startswith("npc_")
              and ent2 is not None
              and ((ent2.get("data") or {}).get("placement") or {}).get("scene_id")
              == place2
              and gateway2.current_proposal_scope() is None
              and gateway2.last_commit_report is None,
              brief({"res": res2, "ent": ent2}))


# ============================================================
# E02 开关 1 提案不落盘 + 提交 legal 全部写入
# ============================================================
def test_e02_proposal_and_commit() -> None:
    print("-- E02 开关 1：提案不落盘 / 提交 create_entity+tags+entry+placement+event --")
    with env_switch("1"):
        store = make_store()
        place = add_place(store, "灰港码头")
        set_clock_place(store, place)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "老陈提着灯走进码头。"
        before = snap(store)
        res = execute(gateway,
                      {"etype": "npc", "name": "老陈", "brief": "码头船工",
                       "importance": "线索", "scope": "world"},
                      text=draft)
        after = snap(store)
        tmp_id = str(res.get("entity_id") or "")
        check("E02 提案期不落盘（StateStore 快照不变），返回 status=registered + 临时 ID",
              before == after
              and res == {"allowed": True, "registered": True,
                          "status": "registered", "entity_id": tmp_id,
                          "note": NOTE_REGISTERED_WORLD}
              and tmp_id.startswith("tmp:")
              and by_name(store, "老陈") is None
              and events(store) == []
              and locations(store) == {}
              and store.get_data("entity_entry", tmp_id) is None,
              brief({"res": res, "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        kinds = [op.get("op") for op in ops]
        check("E02 提案 ops = create_entity → add_tag → append_event → "
              "add_entity_entry → set_placement → set_data(npc_location)",
              len(scope.proposals) == 1 and prop is not None
              and kinds == ["create_entity", "add_tag", "append_event",
                            "add_entity_entry", "set_placement", "set_data"],
              brief(prop.public() if prop else None))
        if prop is not None and len(ops) == 6:
            ce, tag_op, ev_op, ent_op, pl_op, set_op = ops
            loc_val = set_op.get("value") or {}
            check("E02 ops 字段与旧路径语义一致（实体/标签/事件/条目/坐标/位置账本）",
                  ce.get("temp_id") == tmp_id and ce.get("etype") == "npc"
                  and ce.get("scene_only") is False
                  and ((ce.get("data") or {}).get("core") or {}).get("name") == "老陈"
                  and ((ce.get("data") or {}).get("core") or {}).get("brief") == "码头船工"
                  and isinstance((ce.get("data") or {}).get("personality_seed"), dict)
                  and tag_op.get("target") == tmp_id and tag_op.get("tag") == "线索"
                  and ev_op.get("actor") == "结构化提取"
                  and ev_op.get("target") == "老陈"
                  and ev_op.get("action") == "实体登记"
                  and ev_op.get("detail") == "npc/world（本轮 KP 叙事提及（经 KP 检验））"
                  and ent_op.get("target") == tmp_id
                  and ent_op.get("kind") == "identity"
                  and ent_op.get("content") == "老陈：码头船工"
                  and ent_op.get("source") == MODULE_NAME
                  and ent_op.get("round") == 1
                  and pl_op.get("target") == tmp_id
                  and (pl_op.get("kwargs") or {}) == {"scene_id": place}
                  and set_op.get("type") == "npc_location"
                  and set_op.get("key") == "locations"
                  and (loc_val.get(tmp_id) or {}) == {
                      "npc_id": tmp_id, "status": "present",
                      "last_known_place": "灰港码头",
                      "last_updated_round": 1},
                  brief({"ops": ops}))
        else:
            check("E02 ops 字段与旧路径语义一致（实体/标签/事件/条目/坐标/位置账本）",
                  False, brief(ops))
        check("E02 提案归属：tool/writer/status",
              prop is not None and prop.tool == TOOL_NAME
              and prop.writer == MODULE_NAME
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("E02 提案证据绑定当前草稿 + system_record",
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
        check("E02 提交成功（未回滚、无 evidence_* 拒绝、回执生成）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in report.rejected),
              brief(report.public() if report else None))
        ent = by_name(store, "老陈")
        eid = str(ent.get("id") or "") if ent else ""
        check("E02 提交落实体/标签/条目/坐标/事件/npc_location（临时 ID 解析为真实 ID）",
              ent is not None and eid != "" and not eid.startswith("tmp:")
              and not tmp_id.startswith(eid)
              and ent.get("type") == "npc"
              and ((ent.get("data") or {}).get("core") or {}).get("name") == "老陈"
              and ((ent.get("data") or {}).get("core") or {}).get("brief") == "码头船工"
              and isinstance((ent.get("data") or {}).get("personality_seed"), dict)
              and ((ent.get("data") or {}).get("placement") or {}).get("scene_id") == place
              and "线索" in tag_names(store, eid)
              and any(r.get("kind") == "identity"
                      and r.get("content") == "老陈：码头船工"
                      and r.get("source") == MODULE_NAME
                      for r in entry_rows(store, eid))
              and len(events(store)) == 1
              and events(store)[0].get("actor") == "结构化提取"
              and events(store)[0].get("target") == "老陈"
              and events(store)[0].get("action") == "实体登记"
              and events(store)[0].get("detail")
              == "npc/world（本轮 KP 叙事提及（经 KP 检验））"
              and (locations(store).get(eid) or {}) == {
                  "npc_id": eid, "status": "present",
                  "last_known_place": "灰港码头", "last_updated_round": 1},
              brief({"ent": ent, "tags": tag_names(store, eid) if eid else [],
                     "entries": entry_rows(store, eid) if eid else [],
                     "events": events(store), "locs": locations(store)}))
        check("E02 回执记录 tool/writer/actor/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["create_entity", "add_tag", "append_event",
                  "add_entity_entry", "set_placement", "set_data"]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))

        # 工具 schema 不改（盲 AI）：仍只有 5 个原参数
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("E02 工具 schema 不扩充（原 5 参数，无 evidence/system_record）",
              names == ["brief", "etype", "importance", "name", "scope"]
              and (params or {}).get("required") == ["etype", "name"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text
              and "proposal" not in schema_text,
              brief({"names": names}))


# ============================================================
# E03 回滚不落盘
# ============================================================
def test_e03_rollback() -> None:
    print("-- E03 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store = make_store()
        place = add_place(store, "码头")
        set_clock_place(store, place)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "老陈站在码头边。"
        before = snap(store)
        execute(gateway, {"etype": "npc", "name": "老陈", "importance": "线索"},
                text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("E03 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and by_name(store, "老陈") is None
              and events(store) == []
              and locations(store) == {},
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("E03 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：回到提交前
        store2 = make_store()
        place2 = add_place(store2, "门厅")
        set_clock_place(store2, place2)
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "阿梅推门进到门厅。"
        execute(gateway2,
                {"etype": "npc", "name": "阿梅", "brief": "访客",
                 "importance": "关键人物"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("E03 前置：提交后实体/标签/条目/坐标/事件/npc_location 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and by_name(store2, "阿梅") is not None
              and len(events(store2)) == 1
              and locations(store2) != {},
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("E03 提交后 restore 回滚：回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and by_name(store2, "阿梅") is None
              and events(store2) == []
              and locations(store2) == {}
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# E04 pending / confirmed 路径
# ============================================================
def test_e04_pending_and_confirmed() -> None:
    print("-- E04 开关 1：pending / confirmed 路径（三路径写只经 builder） --")
    with env_switch("1"):
        # (a) pending：无来源依据 → 写 extraction temp（temp_counter/temp）
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        res = execute(gateway,
                      {"etype": "npc", "name": "陌生人", "brief": "披斗篷"},
                      text="")
        check("E04 pending：返回 pending 原文不变、不落盘、不建实体",
              res == {"allowed": True, "registered": False, "status": "pending",
                      "entity_id": "temp_1",
                      "reason": "AI 新引入且暂无来源依据（待确认）",
                      "note": NOTE_PENDING}
              and before == snap(store)
              and by_name(store, "陌生人") is None
              and events(store) == []
              and extraction_temp(store) == [],
              brief(res))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        kinds = [op.get("op") for op in ops]
        check("E04 pending ops = set_data(temp_counter) + set_data(temp)，只经 builder",
              len(scope.proposals) == 1 and prop is not None
              and kinds == ["set_data", "set_data"]
              and ops[0].get("type") == "extraction"
              and ops[0].get("key") == "temp_counter"
              and ops[0].get("value") == 1
              and ops[1].get("type") == "extraction"
              and ops[1].get("key") == "temp"
              and (ops[1].get("value") or []) == [{
                  "id": "temp_1", "round": 1, "kind": "pending_entity",
                  "name": "陌生人", "etype": "npc", "brief": "披斗篷",
                  "status": "pending", "refs": 0}]
              and sorted(a.kind for a in prop.evidence) == ["system_record"],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store,
                                       final_text="雨里站着一个陌生人。")
        check("E04 pending 提交落 temp_counter/temp（不建实体、不写位置/事件）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and store.get_data("extraction", "temp_counter") == 1
              and extraction_temp(store) == [{
                  "id": "temp_1", "round": 1, "kind": "pending_entity",
                  "name": "陌生人", "etype": "npc", "brief": "披斗篷",
                  "status": "pending", "refs": 0}]
              and by_name(store, "陌生人") is None
              and events(store) == [],
              brief(rep.public() if rep else None))

        # (b) confirmed_existing：同名确认 → placement/npc_location/entry 只经 builder
        store2 = make_store()
        place = add_place(store2, "灰港码头")
        set_clock_place(store2, place)
        existing = add_entity(store2, "npc", "老陈", brief_text="码头船工")
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "老陈点了点头。"
        before2 = snap(store2)
        res2 = execute(gateway2,
                       {"etype": "npc", "name": "老陈", "scope": "world"},
                       text=draft2)
        check("E04 confirmed：同名确认返回 confirmed_existing 原文不变、不落盘、不重复建实体",
              res2 == {"allowed": True, "registered": True,
                       "status": "confirmed_existing", "entity_id": existing,
                       "note": NOTE_CONFIRMED}
              and before2 == snap(store2)
              and len(store2.list_entities(only_world=False)) == 2
              and events(store2) == []
              and locations(store2) == {},
              brief(res2))
        prop2 = scope2.proposals[0] if scope2.proposals else None
        ops2 = prop2.ops if prop2 else []
        kinds2 = [op.get("op") for op in ops2]
        check("E04 confirmed ops 只经 builder（set_placement/set_data/add_entity_entry）",
              len(scope2.proposals) == 1 and prop2 is not None
              and kinds2 == ["set_placement", "set_data", "add_entity_entry"]
              and ops2[0].get("target") == existing
              and (ops2[0].get("kwargs") or {}) == {"scene_id": place}
              and ops2[1].get("type") == "npc_location"
              and (ops2[1].get("value") or {}).get(existing, {}).get("status")
              == "present"
              and ops2[2].get("target") == existing
              and ops2[2].get("kind") == "identity"
              and ops2[2].get("content") == "老陈：码头船工"
              and sorted(a.kind for a in prop2.evidence)
              == ["narrative_quote", "system_record"],
              brief(prop2.public() if prop2 else None))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("E04 confirmed 提交：原实体补 placement/npc_location/identity 条目",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and len(store2.list_entities(only_world=False)) == 2
              and ((by_name(store2, "老陈") or {}).get("data") or {})
              .get("placement", {}).get("scene_id") == place
              and (locations(store2).get(existing) or {}).get("status") == "present"
              and any(r.get("kind") == "identity"
                      and r.get("content") == "老陈：码头船工"
                      for r in entry_rows(store2, existing))
              and events(store2) == [],
              brief({"report": rep2.public() if rep2 else None,
                     "ent": by_name(store2, "老陈"),
                     "entries": entry_rows(store2, existing),
                     "locs": locations(store2)}))

        # confirmed_existing 且已有 identity：不重复追加 identity 条目
        gateway3, _m3, _b3, _c3 = build_gateway(store2)
        scope3 = open_scope(gateway3, store2, sid="s-register-entity-3",
                            round_no=2)
        draft3 = "老陈又点了点头。"
        before3 = snap(store2)
        res3 = execute(gateway3, {"etype": "npc", "name": "老陈"}, text=draft3)
        prop3 = scope3.proposals[0] if scope3.proposals else None
        ids3 = [op.get("op") for op in (prop3.ops if prop3 else [])]
        check("E04 confirmed 已有 identity：不重复 add_entity_entry（幂等）",
              res3.get("status") == "confirmed_existing"
              and before3 == snap(store2)
              and "add_entity_entry" not in ids3 and "set_placement" not in ids3
              and "set_data" in ids3,
              brief({"res": res3, "ops3": prop3.ops if prop3 else []}))
        rep3 = gateway3.commit_proposals(state=store2, final_text=draft3)
        check("E04 confirmed 已有 identity 提交：identity 条目仍只有一条",
              rep3 is not None and rep3.rolled_back is False
              and len([r for r in entry_rows(store2, existing)
                       if r.get("kind") == "identity"
                       and r.get("content") == "老陈：码头船工"]) == 1,
              brief(entry_rows(store2, existing)))


# ============================================================
# E05 读己写
# ============================================================
def test_e05_read_own_write() -> None:
    print("-- E05 开关 1：同作用域读己写 / 轮次取 builder.scope.round_no --")
    with env_switch("1"):
        # (a) 同一作用域：先 legal 建临时实体，再同名调用 -> confirmed_existing
        store = make_store()
        place = add_place(store, "码头")
        set_clock_place(store, place)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store, round_no=5)
        draft = "老陈站在码头边。"
        before = snap(store)
        r1 = execute(gateway,
                     {"etype": "npc", "name": "老陈", "brief": "码头船工",
                      "importance": "线索"}, text=draft)
        tmp1 = str(r1.get("entity_id") or "")
        r2 = execute(gateway, {"etype": "npc", "name": "老陈"}, text=draft)
        prop1 = scope.proposals[0] if scope.proposals else None
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        check("E05 第二次同名调用经 builder 读到前序提案实体 → confirmed_existing",
              r1.get("status") == "registered" and tmp1.startswith("tmp:")
              and r2 == {"allowed": True, "registered": True,
                         "status": "confirmed_existing", "entity_id": tmp1,
                         "note": NOTE_CONFIRMED}
              and len(scope.proposals) == 2
              and prop1 is not None and prop2 is not None
              and all(op.get("op") != "create_entity" for op in prop2.ops)
              and all(op.get("op") != "add_entity_entry" for op in prop2.ops)
              and before == snap(store),
              brief({"r1": r1, "r2": r2,
                     "p2": prop2.public() if prop2 else None}))
        val1 = (prop1.ops[0].get("value") if prop1 and prop1.ops else None) or {}
        entry_op = next((op for op in (prop1.ops if prop1 else [])
                         if op.get("op") == "add_entity_entry"), {})
        loc_op = next((op for op in (prop1.ops if prop1 else [])
                       if op.get("op") == "set_data"), {})
        check("E05 轮次取 builder.scope.round_no（条目/位置账本 round=5，store 轮次仍 1）",
              entry_op.get("round") == 5
              and ((loc_op.get("value") or {}).get(tmp1) or {}).get(
                  "last_updated_round") == 5
              and store.get_round() == 1,
              brief({"entry": entry_op, "loc": loc_op.get("value")}))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        ents = [e for e in store.list_entities(only_world=False)
                if ((e.get("data") or {}).get("core") or {}).get("name") == "老陈"]
        real_id = str(ents[0].get("id") or "") if ents else ""
        check("E05 提交后同名只建一个实体、identity 只一条、轮次正确",
              rep is not None and rep.rolled_back is False
              and len(ents) == 1 and real_id != "" and not real_id.startswith("tmp:")
              and len([r for r in entry_rows(store, real_id)
                       if r.get("kind") == "identity"]) == 1
              and (entry_rows(store, real_id)[0].get("round") == 5)
              and (locations(store).get(real_id) or {}).get(
                  "last_updated_round") == 5
              and len(events(store)) == 1,
              brief({"real_id": real_id, "ents": ents,
                     "entries": entry_rows(store, real_id),
                     "locs": locations(store),
                     "report": rep.public() if rep else None}))

        # (b) pending 记录记入 proposal 后，第二次调用经 builder 读到前序
        #     temp_counter/temp（读己写）→ 计数顺延为 temp_2，不落盘
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2, sid="s-register-entity-2")
        before2 = snap(store2)
        p1 = execute(gateway2, {"etype": "npc", "name": "神秘人"}, text="")
        p2 = execute(gateway2, {"etype": "npc", "name": "神秘人"}, text="")
        check("E05 pending 第二次调用经 builder 读到前序 temp/temp_counter "
              "→ 顺延 temp_2（不落盘）",
              p1.get("status") == "pending" and p1.get("entity_id") == "temp_1"
              and p2.get("status") == "pending" and p2.get("entity_id") == "temp_2"
              and len(scope2.proposals) == 2
              and before2 == snap(store2)
              and extraction_temp(store2) == [],
              brief({"p1": p1, "p2": p2}))
        prop_b2 = scope2.proposals[1] if len(scope2.proposals) > 1 else None
        ops_b2 = prop_b2.ops if prop_b2 else []
        temp_val = next((op.get("value") for op in ops_b2
                         if op.get("key") == "temp"), []) or []
        check("E05 第二次 pending 的 ops 含 temp_counter=2 与两条 pending 记录",
              len(ops_b2) == 2
              and ops_b2[0].get("key") == "temp_counter"
              and ops_b2[0].get("value") == 2
              and ops_b2[1].get("key") == "temp"
              and [t.get("id") for t in temp_val] == ["temp_1", "temp_2"]
              and all(t.get("name") == "神秘人"
                      and t.get("status") == "pending" for t in temp_val),
              brief(prop_b2.public() if prop_b2 else None))
        rep2 = gateway2.commit_proposals(state=store2,
                                         final_text="神秘人出现了。")
        check("E05 提交后 temp_counter=2 与两条 pending 记录落地、不建实体",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 2
              and store2.get_data("extraction", "temp_counter") == 2
              and [t.get("id") for t in extraction_temp(store2)]
              == ["temp_1", "temp_2"]
              and by_name(store2, "神秘人") is None
              and events(store2) == [],
              brief({"report": rep2.public() if rep2 else None,
                     "temp": extraction_temp(store2),
                     "counter": store2.get_data("extraction", "temp_counter")}))


# ============================================================
# E06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_e06_system_record_evidence() -> None:
    print("-- E06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        # (a) 草稿为空（工具早于正文定稿）：只有 system_record，仍可提交
        store = make_store()
        place = add_place(store, "码头")
        set_clock_place(store, place)
        existing = add_entity(store, "npc", "老陈", brief_text="码头船工")
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        res = execute(gateway, {"etype": "npc", "name": "老陈"}, text="")
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("E06 草稿为空时提案证据仅有 system_record",
              res.get("status") == "confirmed_existing"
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
        rep = gateway.commit_proposals(state=store,
                                       final_text="老陈转身出门。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("E06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and ((by_name(store, "老陈") or {}).get("data") or {})
              .get("placement", {}).get("scene_id") == place
              and (locations(store).get(existing) or {}).get("status") == "present",
              brief({"report": rep.public() if rep else None,
                     "locs": locations(store)}))
        check("E06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # (b) 草稿非空：叙事引文 + system_record 混合证据
        store2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2, sid="s-register-entity-e06")
        draft2 = "阿梅把信塞进怀里。"
        before2 = snap(store2)
        execute(gateway2,
                {"etype": "npc", "name": "阿梅", "brief": "访客",
                 "importance": "线索"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("E06 草稿非空：叙事引文 + system_record 混合证据",
              prop2 is not None
              and sorted(a.kind for a in evid2)
              == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft2
                      and a.status == "active" for a in evid2)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop2.intent_id
                      and a.status == "active" for a in evid2)
              and before2 == snap(store2),
              brief([a.public() for a in evid2]))
        # 终稿改写使叙事引文失效：system_record 仍在 → 仍可提交
        rep2 = gateway2.commit_proposals(state=store2,
                                         final_text="窗外的雨一直下。")
        receipt2 = rep2.committed[0] if rep2 and rep2.committed else None
        ev2 = receipt2.evidence if receipt2 else []
        anchors2 = prop2.evidence if prop2 else []
        check("E06 终稿改写：system_record 仍有效、叙事锚点标 stale、仍提交成功",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev2)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev2)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors2)
              and by_name(store2, "阿梅") is not None,
              brief({"receipt_ev": ev2,
                     "anchors": [a.public() for a in anchors2]}))


# ============================================================
# E07 owner 审计
# ============================================================
def test_e07_owner_audit() -> None:
    print("-- E07 开关 1：owner 审计记在 structured_extraction 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            place = add_place(store, "灰港码头")
            set_clock_place(store, place)
            gateway, module, _bus, _ctx = build_gateway(store)
            state_access.register_module_writes(module.name, module.writes)
            scope = open_scope(gateway, store)
            draft = "老陈提着灯走进码头。"
            execute(gateway,
                    {"etype": "npc", "name": "老陈", "brief": "码头船工",
                     "importance": "线索"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            types = {r.get("state_type") for r in recs}
            check("E07 工具归属仍是 structured_extraction（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("E07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("E07 提交写入全部记在 structured_extraction 名下（无越权）",
                  len(recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False for r in recs),
                  brief(recs))
            check("E07 审计覆盖实体/标签/条目/坐标/事件/位置账本类型",
                  {"entity", "tag", "entity_entry", "npc_location",
                   "event_log"} <= types,
                  brief(sorted(t for t in types if t)))
            check("E07 提交后实体/放置/位置账本已落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and ((by_name(store, "老陈") or {}).get("data") or {})
                  .get("placement", {}).get("scene_id") == place
                  and (locations(store).get(
                      str((by_name(store, "老陈") or {}).get("id") or "")) or {})
                  .get("status") == "present"
                  and len(events(store)) == 1,
                  brief({"ents": store.list_entities(only_world=False),
                         "locs": locations(store),
                         "events": events(store)}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# E08 开关 1 拒绝语义不产提案 / 不写
# ============================================================
def test_e08_rejections_in_proposal_mode() -> None:
    print("-- E08 开关 1：拒绝不产提案 / 不写 / 上限保留 --")
    with env_switch("1"):
        store = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        draft = "甲一、乙二、丙三依次出现。"
        rej_empty = execute(gateway, {"etype": "npc", "name": "  "}, text=draft)
        check("E08 空名拒绝原文不变、不产提案、不写",
              rej_empty == {"allowed": False, "registered": False,
                            "status": "rejected", "reason": REASON_EMPTY}
              and scope.proposals == []
              and before == snap(store),
              brief(rej_empty))
        statuses = []
        for nm in ("甲一", "乙二", "丙三"):
            r = execute(gateway, {"etype": "item", "name": nm}, text=draft)
            statuses.append(r.get("status"))
        before_over = snap(store)
        over = execute(gateway, {"etype": "item", "name": "丁四"}, text=draft)
        check(f"E08 本轮上限 {MAX_ENTITIES}：超出拒绝原文不变、不产提案、不写",
              statuses == ["registered", "registered", "registered"]
              and over == {"allowed": False, "registered": False,
                           "status": "rejected", "reason": REASON_LIMIT}
              and len(scope.proposals) == MAX_ENTITIES
              and before_over == snap(store)
              and by_name(store, "丁四") is None
              and all(p.status == "proposed" for p in scope.proposals),
              brief({"statuses": statuses, "over": over,
                     "proposals": len(scope.proposals)}))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("E08 拒绝不污染作用域：已产出的 3 个提案仍可全部提交",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == MAX_ENTITIES
              and len([nm for nm in ("甲一", "乙二", "丙三")
                       if by_name(store, nm) is not None]) == MAX_ENTITIES
              and by_name(store, "丁四") is None
              and len(events(store)) == MAX_ENTITIES,
              brief({"report": rep.public() if rep else None,
                     "ents": [e.get("id")
                              for e in store.list_entities(only_world=False)],
                     "events": len(events(store))}))


# ============================================================
# E09 静态断言
# ============================================================
def test_e09_static_assertions() -> None:
    print("-- E09 静态断言：只迁移 register_entity / 其他工具不改 / schema 不改 --")
    source = (ROOT / "coc" / "structured_extraction.py").read_text(encoding="utf-8")
    handler = source.split("def register_entity(args: dict) -> dict:", 1)[1].split(
        "        def register_content(args: dict) -> dict:", 1)[0]
    identity_helper = source.split("def _write_identity_entry(", 1)[1].split(
        "    # ======================================================\n"
        "    # 来源合法性校验", 1)[0]
    appearance_helper = source.split("def _record_appearance(", 1)[1].split(
        "    # ======================================================\n"
        "    # 每轮流程", 1)[0]
    pending_helper = source.split("def _mark_pending(", 1)[1].split(
        "    def _try_upgrade", 1)[0]
    acquire_block = source.split(
        "def acquire_item(args: dict) -> dict:", 1)[1].split(
        "def use_ammo(args: dict) -> dict:", 1)[0]
    query_content_block = source.split(
        "def query_content(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    schema_block = source.split('name="gen__register_entity",', 1)[1].split(
        "handler=register_entity,", 1)[0]

    check("E09 gen__register_entity 以 write_mode=\"proposal\" 注册（同模块集中计数）",
          'handler=register_entity,\n            write_mode="proposal")' in source
          and source.count('write_mode="proposal"')
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and source.count("current_proposal_builder()")
          == PROPOSAL_TOOL_COUNTS["structured_extraction"],
          brief({"proposal_decl": source.count('write_mode="proposal"'),
                 "builder_calls": source.count("current_proposal_builder()")}))
    check("E09 handler 有 builder 分支（legal/pending/confirmed 写只经 builder）",
          "ctx.ai.current_proposal_builder()" in handler
          and 'hasattr(ctx.ai, "current_proposal_builder")' in handler
          and "builder.find_entity_by_name(name)" in handler
          and "builder.create_entity(" in handler
          and "builder.add_tag(" in handler
          and "builder.append_event(" in handler
          and "builder.add_entity_entry(" in identity_helper
          and "builder.set_placement(" in appearance_helper
          and "_loc_write(ctx, ent_id, \"present\", place=scene_name," in appearance_helper
          and "builder=builder)" in appearance_helper
          and "builder.set_data(" in pending_helper
          and "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler,
          brief(handler[:360]))
    check("E09 无 builder 旧路径逐字保留（state 读写/事件/返回）",
          "ctx.state.find_entity_by_name(name)" in handler
          and "ctx.state.create_entity(" in handler
          and "ctx.state.add_tag(" in handler
          and "ctx.state.append_event(" in handler
          and "ctx.state.get_round()" in handler
          and "self._record_appearance(ctx, ent_id, builder=builder)" in handler
          and handler.count('"note": ') >= 2,
          brief(handler[:360]))
    check("E09 来源校验/上限/同名确认/pending 返回语义两路保留",
          handler.count("本轮提取已达上限（{cfg['max_entities_per_round']}）。") == 1
          and handler.count("实体名不能为空。") == 1
          and '"status": "confirmed_existing"' in handler
          and '"status": "pending"' in handler
          and "self._validate_source(ctx, name, builder=builder)" in handler
          and "self._validate_source(ctx, name)" in handler
          and "self._mark_pending(ctx, name, etype" in handler
          and "builder=builder)" in handler)
    check("E09 不新增 builder op（只用既有 create/tag/entry/placement/event/data）",
          all(tok not in (handler + identity_helper + appearance_helper + pending_helper)
              for tok in (
                  "update_entity", "set_entity_field", "write_foundation",
                  "add_residue", "add_dep", "clear_data", "outbox"))
          and "builder.create_entity" in handler
          and "builder.add_tag" in handler
          and "builder.append_event" in handler
          and "builder.add_entity_entry" in identity_helper
          and "builder.set_placement" in appearance_helper
          and "builder.set_data" in pending_helper,
          brief(handler[:360]))
    check("E09 query_content 未迁移（acquire_item/use_ammo 另行迁移）",
          "current_proposal_builder" not in query_content_block
          and "builder." not in query_content_block)
    check("E09 工具 schema 未扩充（原 5 参数，无 evidence/system_record）",
          '"etype"' in schema_block and '"name"' in schema_block
          and '"brief"' in schema_block and '"importance"' in schema_block
          and '"scope"' in schema_block
          and '"required": ["etype", "name"]' in schema_block
          and '"enum": ["npc", "person", "item", "place", "unknown"]'
          in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block
          and "proposal" not in schema_block,
          brief(schema_block[:360]))
    check("E09 清单登记 coc/structured_extraction.py",
          "coc/structured_extraction.py" in PROPOSAL_TOOL_FILES)
    check("E09 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "._events" not in handler)
    check("E09 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("E09 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("实体登记工具两阶段迁移 gen__register_entity（structured_extraction）：")
    test_e01_switch_zero_old_path()
    test_e02_proposal_and_commit()
    test_e03_rollback()
    test_e04_pending_and_confirmed()
    test_e05_read_own_write()
    test_e06_system_record_evidence()
    test_e07_owner_audit()
    test_e08_rejections_in_proposal_mode()
    test_e09_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
