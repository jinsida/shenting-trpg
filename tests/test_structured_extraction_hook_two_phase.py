# -*- coding: utf-8 -*-
"""结构化提取钩子两阶段迁移：structured_extraction.on_round_end 验收
========================================================================


覆盖
----
T01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/
    旧假 AI 无访问口：旧直接路径（引用计数、升级、TTL、npc_location、
    contents 改挂、event、foundation、trace 保留）；开关 1 无 builder 不产提案；
T02 开关 1：钩子提案进入同一作用域、提案期不落盘、提案 ops 正确
    （extraction temp/contents、npc_location、create_entity、add_tag、
    append_event、write_foundation），提交落盘、回执/证据正确、无 tmp: 残留；
T03 开关 1：读己写（同作用域连续两次钩子 refs 0→1→2、第二次读到前序提案并升级；
    已提交状态不变）；
T04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、快照恢复）；
T05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
T06 开关 1：owner 审计（提交写入 extraction / npc_location / entity / tag /
    event_log / world_foundation 记在 structured_extraction 名下、无 violation）；
T07 开关 1：升级/冲突/TTL/提示保留（冲突账本+广播+隐藏指令+trace；TTL 40 轮
    边界与 expire trace；名称一致性审计提示；NPC 提前登记提示+npc_mentions；
    NPC 命名漏登记提示）；
T08 静态断言：_hook_proposal 取 builder、on_round_end 双路径、_count_references /
    _try_upgrade 双路径、on_player_input 不改、未新增 op / 工具 / schema、
    集中清单 EXPECTED_HOOK_TOOLS 含 structured_extraction、默认开关仍 0。

运行：``python -X utf8 -B tests/test_structured_extraction_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，不预判剧情；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder / commit_round，
  不新增 op / 通用层；
· 盲 AI：不改工具 schema / 提示词 / 返回值 / trace 语义。
"""
from __future__ import annotations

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

from _proposal_tools import (  # noqa: E402
    EXPECTED_HOOK_TOOLS, PROPOSAL_TOOL_COUNTS, PROPOSAL_TOOL_FILES,
    ROUND1_HOOK_TOOLS)

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import state_access  # noqa: E402
from engine import round_scope  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "structured_extraction"
HOOK_TOOL = "hook__structured_extraction__on_round_end"
SID = "s-structured-extraction-hook"
ROUND = 5

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 420) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    """本轮测试运行前后对照：logs/saves 运行时文件 + pyc/__pycache__。"""
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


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


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


class LegacyAI:
    """旧假 AI：无 current_proposal_builder 访问口。"""


class FakeEngine:
    """只提供 _run_round_end_hooks 需要的属性；避免整机装配。"""

    def __init__(self, bus: ModuleBus, gateway: ToolGateway, store: StateStore):
        self.bus = bus
        self.gateway = gateway
        self._store = store
        self._asm = FakeAssembler()

    def module_ctx(self, module_name: str, session_id: str, round_no: int) -> ModuleContext:
        return ModuleContext(
            self._store,
            AIPrimitives(self.bus, self.gateway, self._asm, module_name),
            self.bus, session_id, round_no)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(round_no: int = ROUND) -> StateStore:
    store = StateStore()
    store.set_round(round_no)
    return store


def build(store: StateStore, round_no: int = ROUND):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = StructuredExtraction()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(),
                                            module.name), bus, SID, round_no)
    module.on_register(ctx)
    module._last_ctx = ctx
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_hooks(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
              text: str = "守夜人站在门口。",
              tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = ROUND) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


def seed_pending(store: StateStore, name: str, *, refs: int = 1,
                 etype: str = "npc", temp_id: str = "temp_1",
                 round_no: int = ROUND, brief: str | None = None) -> None:
    temp = list(store.get_data("extraction", "temp", []) or [])
    temp.append({"id": temp_id, "round": round_no, "kind": "pending_entity",
                 "name": name, "etype": etype,
                 "brief": brief if brief is not None else f"{name}（待确认）",
                 "status": "pending", "refs": refs})
    store.set_data("extraction", "temp", temp, source="test")


def add_temp(store: StateStore, item: dict) -> None:
    temp = list(store.get_data("extraction", "temp", []) or [])
    temp.append(item)
    store.set_data("extraction", "temp", temp, source="test")


def has_trace(bus: ModuleBus, event: str, detail: str, start: int = 0) -> bool:
    return any(t.get("module") == MODULE_NAME and t.get("event") == event
               and t.get("detail") == detail
               for t in bus.current_trace()[start:])


def hidden_constraints(bus: ModuleBus) -> list[dict]:
    return [c for c in bus.arbitrate_constraints(SID)
            if c.get("kind") == "hidden"]


def _seed_full(store: StateStore, *, with_note: bool = True):
    """通用前置：现有 NPC 老周 + 地点灯塔 + 待确认实体/内容 + 过期便签。"""
    npc1 = store.create_entity(
        "npc", {"core": {"name": "老周", "brief": "守夜人的同伴"}},
        round_no=ROUND)
    place1 = store.create_entity(
        "place", {"core": {"name": "灯塔", "brief": "崖边灯塔"}},
        round_no=ROUND)
    seed_pending(store, "守夜人", refs=1, temp_id="temp_1", round_no=ROUND)
    if with_note:
        add_temp(store, {"id": "note_1", "round": ROUND - 41,
                         "kind": "观察", "text": "旧便签", "refs": 0})
    store.set_data("extraction", "contents", {
        "cont_1": {"content_id": "cont_1", "entity_id": "temp_1",
                   "entity_name": "守夜人", "content_type": "other",
                   "content_data": "刻字", "discovered_round": 1,
                   "status": "active"}}, source="test")
    store.set_data("npc_location", "locations", {
        npc1: {"npc_id": npc1, "status": "nearby",
               "last_interact_round": 1}}, source="test")
    return npc1, place1


# ============================================================
# T01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_t01_old_path() -> None:
    print("-- T01 开关 0 / 开关 1 无作用域 / 无 builder / 旧假 AI：旧直接路径 --")
    calls = [{"name": "gen__register_entity",
              "result": {"registered": True, "entity_id": "place_1"}}]
    with env_switch("0"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        npc1, place1 = _seed_full(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, "守夜人和老周在灯塔下。", calls)
        new_ent = store.find_entity_by_name("守夜人")
        new_id = (new_ent or {}).get("id", "")
        locs = store.get_data("npc_location", "locations", {}) or {}
        events = store.get_events(limit=50)
        contents = store.get_data("extraction", "contents", {}) or {}
        check("T01 开关 0：旧路径直接落 temp 清空 / contents 改挂 / 升级实体+标签",
              store.get_data("extraction", "temp") == []
              and contents["cont_1"]["entity_id"] == new_id
              and new_id.startswith("npc_") and "tmp:" not in new_id
              and new_ent is not None
              and any(t.get("tag") == "待确认转正"
                      for t in store.get_tags(new_id)),
              brief({"temp": store.get_data("extraction", "temp"),
                     "new": new_ent,
                     "contents": contents}))
        check("T01 开关 0：npc_location 更新（npc1 最近交流 + 新实体 unknown）",
              locs.get(npc1, {}).get("last_interact_round") == ROUND
              and locs.get(new_id, {}).get("status") == "unknown"
              and locs.get(new_id, {}).get("npc_id") == new_id
              and locs.get(new_id, {}).get("last_updated_round") == ROUND,
              brief(locs))
        check("T01 开关 0：升级 event 保留真实 ID、地基 foundation 写入 place",
              any(e.get("action") == "待确认转正"
                  and e.get("target") == "守夜人"
                  and e.get("detail") == f"temp_1 → {new_id}"
                  for e in events)
              and store.get_data("world_foundation", f"entity:{place1}")
              == {"name": "灯塔", "type": "place", "brief": "崖边灯塔",
                  "round": ROUND}
              and store.get_foundation_layer(f"entity:{place1}") == "global",
              brief({"events": events,
                     "found": store.get_data("world_foundation",
                                             f"entity:{place1}")}))
        check("T01 开关 0：trace 保留（upgrade / npc_location / expire）、无作用域/报告",
              any(t.get("event") == "upgrade"
                  and t.get("detail") == f"[temp_1] 守夜人 → {new_id}（引用达标）"
                  for t in bus.current_trace()[trace_before:])
              and any(t.get("event") == "npc_location"
                      for t in bus.current_trace()[trace_before:])
              and has_trace(bus, "expire", "清除 1 条过期临时记忆", trace_before)
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief(bus.current_trace()[trace_before:]))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store2 = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        seed_pending(store2, "守夜人", refs=0, temp_id="temp_1", round_no=ROUND)
        gateway2.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus2, gateway2, store2, "守夜人站在门口。")
        check("T01 开关 1 无作用域：旧路径直接写、不产提案/不提交",
              (store2.get_data("extraction", "temp") or [])[0].get("refs") == 1
              and gateway2.current_proposal_scope() is None
              and gateway2.last_commit_report is None,
              brief({"temp": store2.get_data("extraction", "temp")}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store3 = make_store()
        gateway3, bus3, module3, ctx3 = build(store3)
        seed_pending(store3, "守夜人", refs=0, temp_id="temp_1", round_no=ROUND)
        scope3 = open_scope(gateway3, store3)
        with state_access.writer_scope(MODULE_NAME):
            module3.on_round_end(ctx3, "守夜人站在门口。", [])
        check("T01 开关 1 有作用域但直接调用（无 builder）：旧路径直接写、不产提案",
              (store3.get_data("extraction", "temp") or [])[0].get("refs") == 1
              and scope3 is not None and scope3.proposals == [],
              brief({"proposals": len(scope3.proposals) if scope3 else None,
                     "temp": store3.get_data("extraction", "temp")}))

        # 旧假 AI 无 current_proposal_builder 访问口 → 旧路径
        store4 = make_store()
        gateway4, bus4, module4, _c4 = build(store4)
        seed_pending(store4, "守夜人", refs=0, temp_id="temp_1", round_no=ROUND)
        gateway4.begin_round(session_id=SID, round_no=ROUND)
        ctx_legacy = ModuleContext(store4, LegacyAI(), bus4, SID, ROUND)
        with state_access.writer_scope(MODULE_NAME):
            module4.on_round_end(ctx_legacy, "守夜人站在门口。", [])
        check("T01 旧假 AI 无访问口：旧路径写、无异常",
              (store4.get_data("extraction", "temp") or [])[0].get("refs") == 1
              and gateway4.current_proposal_scope() is None,
              brief({"temp": store4.get_data("extraction", "temp")}))


# ============================================================
# T02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_t02_proposal_and_commit() -> None:
    print("-- T02 开关 1：钩子提案同作用域 / temp+contents+npc_location+entity+foundation+event --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        npc1, place1 = _seed_full(store)
        scope = open_scope(gateway, store)
        draft = "守夜人和老周在灯塔下。"
        calls = [{"name": "gen__register_entity",
                  "result": {"registered": True, "entity_id": place1}}]
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, draft, calls)

        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop is not None else []
        tmp_id = str(ops[1].get("temp_id") or "") if len(ops) > 1 else ""
        expected_temp0 = [{"id": "temp_1", "round": ROUND,
                           "kind": "pending_entity", "name": "守夜人",
                           "etype": "npc", "brief": "守夜人（待确认）",
                           "status": "pending", "refs": 2},
                          {"id": "note_1", "round": ROUND - 41,
                           "kind": "观察", "text": "旧便签", "refs": 0}]
        check("T02 提案期不落盘（快照不变、temp/contents/foundation 未写、1 个提案）",
              snap(store) == before
              and store.get_data("extraction", "temp")
              == [{"id": "temp_1", "round": ROUND,
                   "kind": "pending_entity", "name": "守夜人",
                   "etype": "npc", "brief": "守夜人（待确认）",
                   "status": "pending", "refs": 1},
                  {"id": "note_1", "round": ROUND - 41,
                   "kind": "观察", "text": "旧便签", "refs": 0}]
              and store.get_data("extraction", "contents", {})["cont_1"]["entity_id"]
              == "temp_1"
              and store.find_entity_by_name("守夜人") is None
              and store.get_data("world_foundation", f"entity:{place1}") is None
              and store.get_events() == []
              and len(scope.proposals) == 1,
              brief({"proposals": len(scope.proposals),
                     "temp": store.get_data("extraction", "temp")}))
        check("T02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:on_round_end:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key)
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        check("T02 提案 ops 0：_count_references 写 extraction temp（refs 1→2）",
              len(ops) >= 1 and ops[0] == {
                  "op": "set_data", "type": "extraction", "key": "temp",
                  "value": expected_temp0},
              brief(ops[:2]))
        check("T02 提案 ops 1-3：create_entity（npc，含 personality_seed）+ "
              "write_foundation（entity:<tmp> 转正地基）+ add_tag",
              len(ops) >= 4
              and ops[1].get("op") == "create_entity"
              and ops[1].get("etype") == "npc"
              and tmp_id.startswith("tmp:")
              and ops[1].get("data", {}).get("core") == {
                  "name": "守夜人", "brief": "守夜人（待确认）"}
              and "personality_seed" in ops[1].get("data", {})
              and ops[1].get("scene_only") is False
              and ops[2] == {"op": "write_foundation",
                             "key": f"entity:{tmp_id}",
                             "value": {"name": "守夜人", "type": "npc",
                                       "brief": "守夜人（待确认）",
                                       "round": ROUND},
                             "layer": "global"}
              and ops[3] == {"op": "add_tag", "target": tmp_id,
                             "tag": "待确认转正"},
              brief(ops[:4]))
        check("T02 提案 ops 4-6：temp 去 pending / contents 改挂 tmp / 升级 event（无 tmp 文本）",
              len(ops) >= 7
              and ops[4] == {"op": "set_data", "type": "extraction",
                             "key": "temp",
                             "value": [{"id": "note_1", "round": ROUND - 41,
                                        "kind": "观察", "text": "旧便签",
                                        "refs": 0}]}
              and ops[5].get("op") == "set_data"
              and ops[5].get("type") == "extraction"
              and ops[5].get("key") == "contents"
              and ops[5].get("value", {})["cont_1"]["entity_id"] == tmp_id
              and ops[6] == {"op": "append_event", "actor": "结构化提取",
                             "target": "守夜人", "action": "待确认转正",
                             "detail": "temp_1 → 守夜人"},
              brief(ops[4:7]))
        check("T02 提案 ops 7-8：npc_location（升级 unknown + 老周最近交流）",
              len(ops) >= 9
              and ops[7].get("op") == "set_data"
              and ops[7].get("type") == "npc_location"
              and ops[7].get("key") == "locations"
              and ops[7].get("value", {}).get(tmp_id, {}).get("status") == "unknown"
              and ops[7].get("value", {}).get(tmp_id, {}).get("npc_id") == tmp_id
              and ops[7].get("value", {}).get(tmp_id, {}).get(
                  "last_updated_round") == ROUND
              and ops[8].get("op") == "set_data"
              and ops[8].get("type") == "npc_location"
              and ops[8].get("value", {}).get(npc1, {}).get(
                  "last_interact_round") == ROUND,
              brief(ops[7:9]))
        check("T02 提案 ops 9-10：TTL 清空 temp + foundation（entity:place）",
              len(ops) == 11
              and ops[9] == {"op": "set_data", "type": "extraction",
                             "key": "temp", "value": []}
              and ops[10] == {"op": "write_foundation",
                              "key": f"entity:{place1}",
                              "value": {"name": "灯塔", "type": "place",
                                        "brief": "崖边灯塔", "round": ROUND},
                              "layer": "global"},
              brief(ops[9:11]))
        evid = prop.evidence if prop is not None else []
        check("T02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))
        check("T02 钩子提案期 trace 保留（upgrade / npc_location / expire）",
              any(t.get("event") == "upgrade"
                  and t.get("detail", "").startswith("[temp_1] 守夜人 → tmp:")
                  for t in bus.current_trace()[trace_before:])
              and any(t.get("event") == "npc_location"
                      for t in bus.current_trace()[trace_before:])
              and has_trace(bus, "expire", "清除 1 条过期临时记忆", trace_before),
              brief(bus.current_trace()[trace_before:]))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        new_ent = store.find_entity_by_name("守夜人")
        new_id = (new_ent or {}).get("id", "")
        locs = store.get_data("npc_location", "locations", {}) or {}
        contents = store.get_data("extraction", "contents", {}) or {}
        events = store.get_events(limit=50)
        check("T02 提交成功：temp/contents/npc_location/entity/foundation/event 落盘",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("extraction", "temp") == []
              and contents["cont_1"]["entity_id"] == new_id
              and new_id.startswith("npc_")
              and new_ent is not None and new_ent.get("type") == "npc"
              and any(t.get("tag") == "待确认转正"
                      for t in store.get_tags(new_id))
              and locs.get(new_id, {}).get("status") == "unknown"
              and locs.get(new_id, {}).get("npc_id") == new_id
              and locs.get(npc1, {}).get("last_interact_round") == ROUND
              and store.get_data("world_foundation", f"entity:{place1}")
              == {"name": "灯塔", "type": "place", "brief": "崖边灯塔",
                  "round": ROUND}
              and store.get_foundation_layer(f"entity:{place1}") == "global"
              and any(e.get("action") == "待确认转正"
                      and e.get("target") == "守夜人"
                      and e.get("detail") == "temp_1 → 守夜人"
                      for e in events)
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"temp": store.get_data("extraction", "temp"),
                     "new": new_ent, "contents": contents, "locs": locs,
                     "events": events,
                     "found": store.get_data("world_foundation",
                                             f"entity:{place1}"),
                     "report": rep.public() if rep else None}))
        check("T02 提交后状态无 tmp: 残留、临时实体已映射真实 ID",
              "tmp:" not in json.dumps(store.snapshot(), ensure_ascii=False,
                                       default=str)
              and receipt is not None and receipt.temp_to_real
              and tmp_id in receipt.temp_to_real
              and new_id in receipt.temp_to_real.values(),
              brief({"temp_map": receipt.temp_to_real if receipt else None}))
        check("T02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "create_entity", "write_foundation", "add_tag",
                  "set_data", "set_data", "append_event", "set_data",
                  "set_data", "set_data", "write_foundation"]
              and receipt.writes[2] == {"op": "write_foundation",
                                        "type": "world_foundation",
                                        "key": f"entity:{new_id}",
                                        "layer": "global"}
              and receipt.writes[-1].get("type") == "world_foundation"
              and receipt.writes[-1].get("key") == f"entity:{place1}"
              and receipt.writes[-1].get("layer") == "global"
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# T03 读己写
# ============================================================
def test_t03_read_own_write() -> None:
    print("-- T03 开关 1：读己写（连续钩子 refs 0→1→2、第二次升级）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_pending(store, "守夜人", refs=0, temp_id="temp_1", round_no=ROUND)
        scope = open_scope(gateway, store)
        before = snap(store)

        run_hooks(bus, gateway, store, "守夜人站在门口。")
        prop1 = scope.proposals[0] if scope.proposals else None
        expected_refs1 = [{"id": "temp_1", "round": ROUND,
                           "kind": "pending_entity", "name": "守夜人",
                           "etype": "npc", "brief": "守夜人（待确认）",
                           "status": "pending", "refs": 1}]
        check("T03 第一次钩子：只计引用（refs 0→1）不升级、已提交未写",
              len(scope.proposals) == 1
              and prop1 is not None
              and prop1.ops == [{"op": "set_data", "type": "extraction",
                                 "key": "temp", "value": expected_refs1}]
              and scope.get_data("extraction", "temp") == expected_refs1
              and (store.get_data("extraction", "temp") or [])[0].get("refs") == 0
              and store.find_entity_by_name("守夜人") is None
              and store.get_events() == []
              and snap(store) == before,
              brief(prop1.public() if prop1 else None))

        run_hooks(bus, gateway, store, "守夜人站在门口。")
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        ops2 = prop2.ops if prop2 is not None else []
        check("T03 第二次钩子读己写：前序 refs=1 可见 → 2 并升级（temp 0→1→2）",
              len(scope.proposals) == 2
              and all(p.tool == HOOK_TOOL for p in scope.proposals)
              and prop2 is not None
              and ops2[0].get("op") == "set_data"
              and ops2[0].get("value", [])[0].get("refs") == 2
              and any(op.get("op") == "create_entity"
                      and op.get("data", {}).get("core", {}).get("name") == "守夜人"
                      for op in ops2)
              and any(op.get("op") == "append_event"
                      and op.get("detail") == "temp_1 → 守夜人"
                      for op in ops2)
              and scope.get_data("extraction", "temp") == []
              and scope.get_data("extraction", "contents") == {}
              and (store.get_data("extraction", "temp") or [])[0].get("refs") == 0
              and store.find_entity_by_name("守夜人") is None
              and store.get_events() == []
              and snap(store) == before,
              brief(prop2.public() if prop2 else None))

        rep = gateway.commit_proposals(state=store, final_text="终稿。")
        new_ent = store.find_entity_by_name("守夜人")
        check("T03 同批提交：两次提案按序落盘（temp 清空、实体创建、event）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and all(r.tool == HOOK_TOOL for r in rep.committed)
              and store.get_data("extraction", "temp") == []
              and new_ent is not None and new_ent["id"].startswith("npc_")
              and len(store.get_events()) == 1
              and "tmp:" not in json.dumps(store.snapshot(), ensure_ascii=False,
                                           default=str),
              brief({"temp": store.get_data("extraction", "temp"),
                     "ent": new_ent, "events": store.get_events(),
                     "report": rep.public() if rep else None}))


# ============================================================
# T04 回滚
# ============================================================
def _seed_npc_loc(store: StateStore):
    npc1 = store.create_entity(
        "npc", {"core": {"name": "老周", "brief": "守夜人的同伴"}},
        round_no=ROUND)
    store.set_data("npc_location", "locations", {
        npc1: {"npc_id": npc1, "status": "nearby",
               "last_interact_round": 1}}, source="test")
    return npc1


def test_t04_rollback() -> None:
    print("-- T04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        npc1 = _seed_npc_loc(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "老周来了。")
        rep = gateway.rollback_proposals(restore=True)
        check("T04 生成期回滚：提案 expired、npc_location 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and (store.get_data("npc_location", "locations", {}) or {})
              .get(npc1, {}).get("last_interact_round") == 1,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status,
                     "locs": store.get_data("npc_location", "locations")}))
        check("T04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）
        store2 = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        npc2 = _seed_npc_loc(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2, "老周来了。")
        rep_commit = gateway2.commit_proposals(state=store2, final_text="老周来了。")
        check("T04 前置：提交后 npc_location.last_interact_round 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and (store2.get_data("npc_location", "locations", {}) or {})
              .get(npc2, {}).get("last_interact_round") == ROUND,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("T04 提交后 restore 回滚：回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and (store2.get_data("npc_location", "locations", {}) or {})
              .get(npc2, {}).get("last_interact_round") == 1
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# T05 system_record 证据
# ============================================================
def test_t05_system_record() -> None:
    print("-- T05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        round_scope.clear()
        try:
            store = make_store()
            gateway, bus, _module, _ctx = build(store)
            npc1 = _seed_npc_loc(store)
            scope = open_scope(gateway, store)
            run_hooks(bus, gateway, store, "老周来了。")
            prop = scope.proposals[0] if scope.proposals else None
            check("T05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
                  prop is not None and len(prop.evidence) == 1
                  and prop.evidence[0].kind == "system_record"
                  and prop.evidence[0].record_id == prop.intent_id
                  and prop.evidence[0].record_tool == HOOK_TOOL
                  and prop.evidence[0].status == "active"
                  and prop.evidence[0].quote == ""
                  and prop.ops == [{
                      "op": "set_data", "type": "npc_location",
                      "key": "locations",
                      "value": {npc1: {"npc_id": npc1, "status": "nearby",
                                       "last_interact_round": ROUND}}}],
                  brief(prop.public() if prop else None))
            rep = gateway.commit_proposals(
                state=store, final_text="终稿正文与引文无关。")
            check("T05 无叙事引文仍提交成功：npc_location 落盘、不 evidence_missing",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and all(r.get("reason") not in ("evidence_missing",
                                                  "evidence_stale")
                          for r in rep.rejected)
                  and (store.get_data("npc_location", "locations", {}) or {})
                  .get(npc1, {}).get("last_interact_round") == ROUND,
                  brief({"report": rep.public() if rep else None,
                         "locs": store.get_data("npc_location", "locations")}))
        finally:
            round_scope.clear()


# ============================================================
# T06 owner 审计
# ============================================================
def test_t06_owner_audit() -> None:
    print("-- T06 开关 1：owner 审计记在 structured_extraction 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store = make_store()
            gateway, bus, _module, _ctx = build(store)
            npc1, place1 = _seed_full(store, with_note=False)
            scope = open_scope(gateway, store)
            draft = "守夜人和老周在灯塔下。"
            run_hooks(bus, gateway, store, draft, [
                {"name": "gen__register_entity",
                 "result": {"registered": True, "entity_id": place1}}])
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            rec_ids = [r for r in recs if r.get("state_type") != ""]
            by_type: dict[str, list[dict]] = {}
            for r in rec_ids:
                by_type.setdefault(str(r.get("state_type")), []).append(r)
            receipt = rep.committed[0] if rep and rep.committed else None
            check("T06 回执 writer/actor/tool 记在 structured_extraction 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            required_types = ("extraction", "npc_location", "entity", "tag",
                              "event_log", "world_foundation")
            check("T06 提交写入覆盖 extraction/npc_location/entity/tag/event_log/"
                  "world_foundation 且全部归 structured_extraction（无 violation）",
                  all(len(by_type.get(t, [])) >= 1 for t in required_types)
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for t in required_types for r in by_type.get(t, [])),
                  brief({k: [{"writer": r.get("writer"),
                              "violation": r.get("violation"),
                              "op": r.get("op")} for r in v]
                         for k, v in by_type.items()}))
            check("T06 提交后状态落盘（owner 硬校验未拦）",
                  scope.status == "committed"
                  and store.get_data("extraction", "temp") == []
                  and store.find_entity_by_name("守夜人") is not None
                  and (store.get_data("npc_location", "locations", {}) or {})
                  .get(npc1, {}).get("last_interact_round") == ROUND
                  and store.get_data("world_foundation", f"entity:{place1}")
                  is not None,
                  brief({"temp": store.get_data("extraction", "temp"),
                         "found": store.get_data(
                             "world_foundation", f"entity:{place1}")}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# T07 升级 / 冲突 / TTL / 提示
# ============================================================
def test_t07_upgrade_conflict_ttl_prompts() -> None:
    print("-- T07 升级 / 冲突 / TTL / 提示保留 --")
    with env_switch("1"):
        # (a) 冲突：待确认实体引用达标但同名实体已存在 → 冲突账本 + 广播 + 提示 + trace
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        existing = store.create_entity(
            "npc", {"core": {"name": "守夜人", "brief": "已登记的守夜人"}},
            round_no=ROUND)
        seed_pending(store, "守夜人", refs=1, temp_id="temp_1", round_no=ROUND)
        scope = open_scope(gateway, store)
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, "守夜人出现了。")
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop is not None else []
        check("T07 冲突提案：只写 extraction temp(status=conflict) + conflicts",
              len(ops) == 3
              and ops[0].get("op") == "set_data"
              and ops[0].get("value", [])[0].get("refs") == 2
              and ops[1].get("op") == "set_data"
              and ops[1].get("value", [])[0].get("status") == "conflict"
              and ops[2].get("op") == "set_data"
              and ops[2].get("type") == "extraction"
              and ops[2].get("key") == "conflicts"
              and ops[2].get("value", [])[0].get("name") == "守夜人"
              and ops[2].get("value", [])[0].get("temp_id") == "temp_1"
              and ops[2].get("value", [])[0].get("entity_id") == existing
              and ops[2].get("value", [])[0].get("round") == ROUND
              and ops[2].get("value", [])[0].get("status") == "open"
              and snap(store) == before,
              brief(prop.public() if prop else None))
        hidden = hidden_constraints(bus)
        conflict_hidden = [c for c in hidden
                           if "【提取冲突】" in str(c.get("content") or "")
                           and "守夜人" in str(c.get("content") or "")
                           and existing in str(c.get("content") or "")]
        check("T07 冲突提示保留（隐藏指令 priority=2 + conflict trace）",
              len(conflict_hidden) == 1
              and conflict_hidden[0].get("priority") == 2
              and conflict_hidden[0].get("source") == MODULE_NAME
              and has_trace(bus, "conflict", f"守夜人 ↔ {existing}",
                            trace_before),
              brief({"hidden": hidden,
                     "trace": bus.current_trace()[trace_before:]}))
        rep = gateway.commit_proposals(state=store, final_text="守夜人出现了。")
        temp_after = store.get_data("extraction", "temp") or []
        conflicts = store.get_data("extraction", "conflicts") or []
        check("T07 冲突提交：temp 标 conflict、conflicts 落账、不新建实体",
              rep is not None and rep.rolled_back is False
              and temp_after[0].get("status") == "conflict"
              and len(conflicts) == 1
              and conflicts[0].get("name") == "守夜人"
              and conflicts[0].get("temp_id") == "temp_1"
              and conflicts[0].get("entity_id") == existing
              and conflicts[0].get("round") == ROUND
              and conflicts[0].get("status") == "open"
              and bool(conflicts[0].get("at"))
              and len([e for e in store.list_entities(only_world=False)
                       if e.get("data", {}).get("core", {}).get("name")
                       == "守夜人"]) == 1,
              brief({"temp": temp_after, "conflicts": conflicts,
                     "report": rep.public() if rep else None}))

        # (b) TTL：40 轮边界（diff=40 保留 / diff=41 清除）
        store2 = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        seed_pending(store2, "守夜人", refs=0, temp_id="temp_1", round_no=ROUND)
        add_temp(store2, {"id": "note_1", "round": ROUND - 41,
                          "kind": "观察", "text": "过期便签", "refs": 0})
        add_temp(store2, {"id": "note_2", "round": ROUND - 40,
                          "kind": "观察", "text": "边界便签", "refs": 0})
        scope2 = open_scope(gateway2, store2)
        trace_before2 = len(bus2.current_trace())
        run_hooks(bus2, gateway2, store2, "夜色很静。")
        prop2 = scope2.proposals[0] if scope2.proposals else None
        kept = [{"id": "temp_1", "round": ROUND, "kind": "pending_entity",
                 "name": "守夜人", "etype": "npc", "brief": "守夜人（待确认）",
                 "status": "pending", "refs": 0},
                {"id": "note_2", "round": ROUND - 40, "kind": "观察",
                 "text": "边界便签", "refs": 0}]
        check("T07 TTL 提案：仅保留 diff<=40，只写 extraction temp + expire trace",
              prop2 is not None
              and prop2.ops == [{"op": "set_data", "type": "extraction",
                                 "key": "temp", "value": kept}]
              and has_trace(bus2, "expire", "清除 1 条过期临时记忆",
                            trace_before2),
              brief(prop2.public() if prop2 else None))
        rep2 = gateway2.commit_proposals(state=store2, final_text="夜色很静。")
        check("T07 TTL 提交：temp 保留 pending+boundary、过期便签清除",
              rep2 is not None and rep2.rolled_back is False
              and store2.get_data("extraction", "temp") == kept,
              brief({"temp": store2.get_data("extraction", "temp"),
                     "report": rep2.public() if rep2 else None}))

        # (c) 名称一致性审计提示（_names_this_round 未入叙事 → 提示 + trace，无 ops）
        store3 = make_store()
        gateway3, bus3, module3, _c3 = build(store3)
        module3._names_this_round = ["守夜人"]
        scope3 = open_scope(gateway3, store3)
        run_hooks(bus3, gateway3, store3, "夜色很静。")
        hidden3 = hidden_constraints(bus3)
        audit_hidden = [c for c in hidden3
                        if "本轮新登记/待确认「守夜人」尚未在叙事中出现"
                        in str(c.get("content") or "")]
        check("T07 名称审计提示保留（隐藏指令 priority=3 + audit trace + 清空名单）",
              len(audit_hidden) == 1
              and audit_hidden[0].get("priority") == 3
              and audit_hidden[0].get("source") == MODULE_NAME
              and has_trace(bus3, "audit", "登记名未入叙事：守夜人")
              and module3._names_this_round == []
              and scope3.proposals == [],
              brief({"hidden": hidden3,
                     "trace": bus3.current_trace(), "proposals": len(scope3.proposals)}))

        # (d) 已出场 NPC 指称提示 + npc_mentions 只经 builder
        store4 = make_store()
        gateway4, bus4, _m4, _c4 = build(store4)
        scope4 = open_scope(gateway4, store4)
        run_hooks(bus4, gateway4, store4, "老板娘站在柜台后。")
        prop4 = scope4.proposals[0] if scope4.proposals else None
        hidden4 = hidden_constraints(bus4)
        mention_hidden = [c for c in hidden4
                          if "【NPC 提前登记】出现未登记 NPC 指称「老板娘」"
                          in str(c.get("content") or "")]
        check("T07 NPC 提前登记提示保留（npc_mentions 提案 + 隐藏指令 + npc_ref trace）",
              prop4 is not None
              and prop4.ops == [{"op": "set_data", "type": "extraction",
                                 "key": "npc_mentions",
                                 "value": {"老板娘": {"first_round": ROUND}}}]
              and len(mention_hidden) == 1
              and mention_hidden[0].get("priority") == 3
              and has_trace(bus4, "npc_ref", "新 NPC 指称出场：老板娘"),
              brief({"op": prop4.public() if prop4 else None,
                     "hidden": hidden4}))
        rep4 = gateway4.commit_proposals(state=store4, final_text="老板娘站在柜台后。")
        check("T07 npc_mentions 提交落盘",
              rep4 is not None and rep4.rolled_back is False
              and store4.get_data("extraction", "npc_mentions")
              == {"老板娘": {"first_round": ROUND}},
              brief(store4.get_data("extraction", "npc_mentions")))

        # (e) NPC 命名漏登记提示保留（后台登记语义；只注入提示、不写状态）
        store5 = make_store()
        gateway5, bus5, _m5, _c5 = build(store5)
        scope5 = open_scope(gateway5, store5)
        run_hooks(bus5, gateway5, store5, "这位是守夜人。")
        hidden5 = hidden_constraints(bus5)
        naming_hidden = [c for c in hidden5
                         if "【提取·NPC 命名】上轮叙事给 NPC 命名「守夜人」"
                         in str(c.get("content") or "")]
        check("T07 NPC 命名漏登记提示保留（后台登记语义 + priority=2 + hard trace、无 ops）",
              len(naming_hidden) == 1
              and naming_hidden[0].get("priority") == 2
              and has_trace(bus5, "hard", "NPC 命名漏登记：守夜人")
              and scope5.proposals == [],
              brief({"hidden": hidden5, "proposals": len(scope5.proposals)}))


# ============================================================
# T08 静态断言
# ============================================================
def test_t08_static_assertions() -> None:
    print("-- T08 静态断言：双路径 / 清单 / schema / 默认开关 --")
    source = (ROOT / "coc" / "structured_extraction.py").read_text(encoding="utf-8")
    docs_src = (ROOT / "docs" / "TOOL-TWO-PHASE.md").read_text(encoding="utf-8")
    hook_prop = source.split("def _hook_proposal", 1)[1].split(
        "def on_player_input", 1)[0]
    on_round_end = source.split("def on_round_end", 1)[1].split(
        "def _inject_archive", 1)[0]
    on_player_input = source.split("def on_player_input", 1)[1].split(
        "def on_round_end", 1)[0]
    count_refs = source.split("def _count_references", 1)[1]
    try_upgrade = source.split("def _try_upgrade", 1)[1].split(
        "    # ======================================================\n"
        "    # NPC 位置字段", 1)[0]

    check("T08 on_round_end 经 _hook_proposal 取得 builder（旧假 AI 无访问口 → None）",
          "def _hook_proposal(ctx: ModuleContext):" in source
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in hook_prop
          and "if accessor is None:" in hook_prop
          and "return accessor()" in hook_prop
          and "_hook = self._hook_proposal(ctx)" in on_round_end
          and "current_proposal_builder" not in on_round_end
          and "builder." not in on_round_end,
          brief({"hook_prop": hook_prop}))
    check("T08 on_round_end 双路径：builder 经 _hook，无 builder 旧路径旧写法保留",
          "_hook is not None" in on_round_end
          and "_count_references(ctx, ai_text, builder=_hook)" in on_round_end
          and '_try_upgrade(ctx, entry["name"], builder=_hook)' in on_round_end
          and "self._count_references(ctx, ai_text)" in on_round_end
          and '_try_upgrade(ctx, entry["name"])' in on_round_end
          and 'ctx.state.get_data("extraction", "temp", [])' in on_round_end
          and 'ctx.state.set_data("extraction", "temp", keep, source=self.name)'
          in on_round_end
          and '_hook.set_data("extraction", "temp", keep)' in on_round_end
          and '_hook.set_data("npc_location", "locations", _locs)' in on_round_end
          and '_hook.write_foundation(f"entity:{res[\'entity_id\']}", _found)'
          in on_round_end,
          brief({"on_round_end": on_round_end[:800]}))
    check("T08 _count_references 双路径（temp 读/写只经 builder，无 builder 旧路径）",
          'builder.get_data("extraction", "temp", []) or []' in count_refs
          and 'builder.set_data("extraction", "temp", temp)' in count_refs
          and 'ctx.state.get_data("extraction", "temp", []) or []' in count_refs
          and 'ctx.state.set_data("extraction", "temp", temp, source=self.name)'
          in count_refs,
          brief(count_refs[:600]))
    check("T08 _try_upgrade builder 分支：temp/conflicts/contents/entity/tag/event/"
          "appearance 只经 builder",
          "def _try_upgrade(self, ctx: ModuleContext, name: str, builder=None)"
          in source
          and 'builder.get_data("extraction", "temp", []) or []' in try_upgrade
          and 'builder.set_data("extraction", "temp", temp)' in try_upgrade
          and 'builder.get_data("extraction", "conflicts", []) or []' in try_upgrade
          and 'builder.set_data("extraction", "conflicts", conflicts)' in try_upgrade
          and 'builder.get_data("extraction", "contents", {}) or {}' in try_upgrade
          and 'builder.set_data("extraction", "contents", contents)' in try_upgrade
          and 'builder.create_entity(' in try_upgrade
          and 'builder.add_tag(ent_id, "待确认转正")' in try_upgrade
          and 'builder.append_event("结构化提取", name, "待确认转正",' in try_upgrade
          and 'f"{entry[\'id\']} → {name}"' in try_upgrade
          and "self._record_appearance(ctx, ent_id, builder=builder)"
          in try_upgrade
          and "builder.scope.round_no" in try_upgrade,
          brief(try_upgrade[:1200]))
    check("T08 _try_upgrade 无 builder 旧路径逐字保留（state 写/事件/真实 ID）",
          'ctx.state.get_data("extraction", "temp", []) or []' in try_upgrade
          and 'ctx.state.set_data("extraction", "temp", temp, source=self.name)'
          in try_upgrade
          and 'ctx.state.set_data("extraction", "conflicts", conflicts, source=self.name)'
          in try_upgrade
          and 'ctx.state.create_entity(' in try_upgrade
          and 'ctx.state.add_tag(ent_id, "待确认转正", source=self.name)'
          in try_upgrade
          and 'ctx.state.append_event("结构化提取", name, "待确认转正", '
              'f"{entry[\'id\']} → {ent_id}")' in try_upgrade
          and "self._record_appearance(ctx, ent_id)" in try_upgrade,
          brief(try_upgrade[-1000:]))
    check("T08 on_player_input 不改（无钩子 builder）",
          "current_proposal_builder" not in on_player_input
          and "_hook_proposal" not in on_player_input,
          on_player_input[:300])
    check("T08 未新增 op / 工具 / schema（proposal 声明与访问口集中计数不变）",
          source.count('write_mode="proposal"')
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and source.count("current_proposal_builder()")
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and PROPOSAL_TOOL_COUNTS["structured_extraction"] == 6
          and "coc/structured_extraction.py" in PROPOSAL_TOOL_FILES
          and "set_entity_field" not in try_upgrade
          and "clear_data" not in try_upgrade
          and "apply_event" not in try_upgrade,
          brief({"proposal_decl": source.count('write_mode="proposal"'),
                 "builder_calls": source.count("current_proposal_builder()")}))
    check("T08 集中清单 EXPECTED_HOOK_TOOLS 含 structured_extraction、ROUND1 不含",
          HOOK_TOOL in EXPECTED_HOOK_TOOLS
          and HOOK_TOOL not in ROUND1_HOOK_TOOLS
          and "hook__player_imprint__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__time_flow__on_round_end" in ROUND1_HOOK_TOOLS
          and "coc/structured_extraction.py" in PROPOSAL_TOOL_FILES,
          repr({"expected": EXPECTED_HOOK_TOOLS,
                "round1": ROUND1_HOOK_TOOLS}))
    check("T08 文档记录 structured_extraction 钩子迁移",
          "structured_extraction.on_round_end" in docs_src
          and HOOK_TOOL in docs_src
          and "结构化提取钩子迁移" in docs_src)
    check("T08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("结构化提取钩子两阶段迁移（structured_extraction.on_round_end）：")
    test_t01_old_path()
    test_t02_proposal_and_commit()
    test_t03_read_own_write()
    test_t04_rollback()
    test_t05_system_record()
    test_t06_owner_audit()
    test_t07_upgrade_conflict_ttl_prompts()
    test_t08_static_assertions()
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（只用临时目录）",
          _TREE_BEFORE is not None and after == _TREE_BEFORE,
          brief({"before": _TREE_BEFORE, "after": after}))
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
