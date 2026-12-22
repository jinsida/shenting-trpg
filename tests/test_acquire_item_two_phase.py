# -*- coding: utf-8 -*-
"""物品工具两阶段迁移：gen__acquire_item + apply_event op 验收
==============================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
A01 开关 0 / 开关 1 无作用域：旧直接路径逐字兼容（PC possessions 直接更新、
    item 转 holder、获得事件直接 append、返回形状/文案不变；无作用域/无提交
    报告；声明仍为 proposal）；schema 不扩充（盲 AI）。
A02 开关 1 已登记物品：提案期不落盘；ops=update_entity（PC possessions）→
    set_placement（item holder）→ append_event（获得物品）；S6 提交落三写；
    回执记录工具/writer/writes/证据；system_record 证据。
A03 开关 1 未登记 + 检定成功（剧情造物）：ops=apply_event（item_appeared，
    temp_id）→ update_entity（possessions 含 tmp:）→ set_placement（tmp:）
    → append_event；S6 提交后 event_apply.item_appeared 造物并映射真实 item ID，
    possessions/placement/event 全部落库；回执 temp_to_real 记录映射。
A04 回滚：生成期回滚不落盘；提交后 restore 回滚恢复 possessions/placement/
    事件/实体；事件失败（apply_event ok=False）按提案失败整体回滚。
A05 读己写：同作用域第二次 acquire 读到前序 possessions 提案（已拥有幂等，
    不新增提案）；未登记造物提案的 tmp: 实体对同作用域可见。
A06 system_record：草稿为空仅 system_record 可提交；草稿非空保留叙事引文；
    终稿改写使叙事锚点 stale 时仍可提交。
A07 owner 审计：提交写入记在 structured_extraction 名下（possessions/
    placement/event）；回执 writer/actor/tool 正确。
A08 身份/场景/幂等/拒绝语义：无角色、空名、身份歧义、未登记、未登记+无场景
    （plot_check 失败原文 no_current_scene）、不在场景、已拥有幂等；拒绝不产
    提案、不写；错误原文与开关 0 旧路径一致。
A09 静态断言：acquire_item 以 write_mode="proposal" 注册；身份/场景/物品读取、
    possessions/placement/item_appeared/获得事件只经 builder；无 builder 旧路径
    保留；apply_event op 仅记录事件、提交调 event_apply.apply_event、失败按提案
    失败；不扩其他 event/工具；schema 不改；无私有写口；开关缺省 0。

运行：``python -X utf8 -B tests/test_acquire_item_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只判客观存在/身份/场景/归属并做原子提交，
  不改写 AI 叙事、不预判该不该出现/该不该拿；
· 有序度：拒绝不产提案、不半写；事件失败整批回滚；
· 剃刀 / 唯一写口：复用 ProposalBuilder 既有 update_entity / set_placement /
  append_event，补一个最小 apply_event op（提交调 event_apply.apply_event）；
· 盲 AI：工具名/参数 schema/结果形状不变（提案期仅返回内部临时 ID，与既有
  实体登记迁移同口径）。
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
from coc import attr_gate, entity_model, event_apply, inventory  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_COUNTS, PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__acquire_item"
MODULE_NAME = "structured_extraction"
NAME = "黄铜钥匙"
PC_NAME = "调查员"
NOTE = "物品上如有可读内容，请继续 register_content。"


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


def make_store(*, item_names=(NAME,), with_pc: bool = True,
               in_scene: bool = True, pc_possessions=None,
               with_scene: bool = True, with_clock: bool = True,
               pc_string_items=None):
    """最小物理基线：place + clock + item(s) + PC（possessions 可为空）。"""
    store = StateStore()
    store.set_round(1)
    place_id = ""
    if with_scene:
        place_id = store.create_entity("place", {"core": {"name": "仓库"}},
                                       source="test")
    if with_clock:
        store.register_type("clock", 1, "test clock")
        store.set_data("clock", "now",
                       {"place": "仓库"} if with_scene else {},
                       source="test")
    item_ids: list[str] = []
    for item_name in item_names:
        item_id = store.create_entity("item", {"core": {"name": item_name}},
                                      source="test")
        if in_scene and place_id:
            entity_model.set_placement(store, item_id, scene_id=place_id)
        item_ids.append(item_id)
    pc_id = ""
    if with_pc:
        poss = list(pc_possessions or [])
        if pc_string_items:
            poss.extend(pc_string_items)
        pc_id = store.create_entity(
            "pc", {"core": {"name": PC_NAME, "possessions": poss}},
            source="test")
    return store, pc_id, item_ids, place_id


def build_gateway(store: StateStore):
    gateway = ToolGateway()
    module = StructuredExtraction()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "acquire-item-test", 0)
    module.on_register(ctx)
    return gateway, module, bus, ctx


def execute(gateway: ToolGateway, args: dict,
            text: str | None = None) -> dict:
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
               sid: str = "s-acquire-item", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def give_check_success(store: StateStore) -> None:
    """造「本轮检定成功」前置（登记表在场即单源，见 _check_success_this_round）。"""
    attr_gate.register(store)
    attr_gate.note_check(store, "侦查", True, "常规成功", "test")


def pc_ids(store: StateStore, pc_id: str) -> list[str]:
    return inventory.ids(store.get_entity(pc_id))


def placement_of(store: StateStore, item_id: str) -> dict:
    return entity_model.get_placement(store, item_id)


def registered_result(item_id: str, name: str = NAME,
                      source: str = "pickup") -> dict:
    return {"allowed": True, "status": "registered", "entity_id": item_id,
            "canonical_name": name,
            "reason": f"已加入物品栏（「{name}」已登记）。",
            "note": NOTE}


def reject_no_pc() -> dict:
    return {"allowed": False, "status": "rejected", "reason": "无玩家角色。"}


def reject_empty_name() -> dict:
    return {"allowed": False, "status": "rejected", "reason": "物品名不能为空。"}


# ============================================================
# A01 开关 0 / 开关 1 无作用域：旧直接路径 + schema
# ============================================================
def test_a01_switch_zero_old_path() -> None:
    print("-- A01 开关 0 / 开关 1 无作用域：旧直接路径与 schema --")
    with env_switch("0"):
        store, pc_id, items, _place = make_store()
        item = items[0]
        gateway, _module, _bus, _ctx = build_gateway(store)
        draft = "你把黄铜钥匙揣进兜里。"
        before = snap(store)
        res = execute(gateway, {"item_name": NAME}, text=draft)
        ev = (store.get_events() or [{}])[0]
        check("A01 开关 0：旧路径直接落 possessions + holder + 获得事件",
              before != snap(store)
              and res == registered_result(item)
              and pc_ids(store, pc_id) == [item]
              and placement_of(store, item).get("owner_kind") == "holder"
              and placement_of(store, item).get("owner_id") == pc_id
              and placement_of(store, item).get("scene_id") == ""
              and len(store.get_events()) == 1
              and ev.get("actor") == "物品获取"
              and ev.get("target") == PC_NAME
              and ev.get("action") == "获得物品"
              and ev.get("detail") == f"{NAME}（pickup）"
              and ev.get("round") == 1,
              brief({"res": res, "props": pc_ids(store, pc_id),
                     "placement": placement_of(store, item),
                     "events": store.get_events()}))
        check("A01 开关 0：无提案作用域、无提交报告；声明仍为 proposal",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None
              and gateway.write_mode_of(TOOL_NAME) == "proposal")
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("A01 工具 schema 不扩充（仅 item_name/source，无 evidence/提案词）",
              names == ["item_name", "source"]
              and (params or {}).get("required") == ["item_name"]
              and (params or {}).get("properties", {}).get("source", {})
              .get("enum") == ["search", "pickup", "purchase", "steal",
                               "reward", "exception"]
              and "evidence" not in schema_text
              and "system_record" not in schema_text
              and "proposal" not in schema_text
              and "tmp:" not in schema_text,
              brief({"names": names, "params": params}))

    with env_switch("1"):
        store2, pc2, items2, _place2 = make_store()
        item2 = items2[0]
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        draft2 = "你收起黄铜钥匙。"
        before2 = snap(store2)
        res2 = execute(gateway2, {"item_name": NAME}, text=draft2)
        check("A01 开关 1 无作用域（无 builder）：旧路径直接落盘",
              before2 != snap(store2)
              and res2 == registered_result(item2)
              and pc_ids(store2, pc2) == [item2]
              and placement_of(store2, item2).get("owner_kind") == "holder"
              and gateway2.current_proposal_scope() is None
              and gateway2.last_commit_report is None,
              brief({"res2": res2, "props": pc_ids(store2, pc2)}))


# ============================================================
# A02 开关 1 已登记物品：提案不落盘 + 提交 possessions/placement/event
# ============================================================
def test_a02_proposal_and_commit_registered() -> None:
    print("-- A02 开关 1 已登记：提案不落盘 / 提交 possessions+placement+event --")
    with env_switch("1"):
        store, pc_id, items, _place = make_store()
        item = items[0]
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你把黄铜钥匙揣进兜里。"
        before = snap(store)
        res = execute(gateway, {"item_name": NAME}, text=draft)
        check("A02 提案期不落盘（StateStore 快照不变）",
              before == snap(store)
              and res == registered_result(item),
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("A02 possessions/placement/event 未落已提交状态",
              pc_ids(store, pc_id) == []
              and store.get_events() == []
              and not placement_of(store, item).get("owner_kind"),
              brief({"props": pc_ids(store, pc_id),
                     "placement": placement_of(store, item),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        check("A02 提案 ops=update_entity(possessions)→set_placement(holder)→append_event",
              len(scope.proposals) == 1 and prop is not None and len(ops) == 3
              and ops[0].get("op") == "update_entity"
              and ops[0].get("target") == pc_id
              and (ops[0].get("patch") or {}) == {"core": {"possessions": [item]}}
              and ops[1].get("op") == "set_placement"
              and ops[1].get("target") == item
              and (ops[1].get("kwargs") or {})
              == {"owner_kind": "holder", "owner_id": pc_id}
              and ops[2].get("op") == "append_event"
              and ops[2].get("actor") == "物品获取"
              and ops[2].get("target") == PC_NAME
              and ops[2].get("action") == "获得物品"
              and ops[2].get("detail") == f"{NAME}（pickup）"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("A02 提案证据绑定当前草稿 + system_record",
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
        check("A02 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("A02 提交落 PC possessions + item holder + 获得事件",
              pc_ids(store, pc_id) == [item]
              and placement_of(store, item).get("owner_kind") == "holder"
              and placement_of(store, item).get("owner_id") == pc_id
              and placement_of(store, item).get("scene_id") == ""
              and len(store.get_events()) == 1
              and (store.get_events() or [{}])[0].get("detail")
              == f"{NAME}（pickup）"
              and (store.get_events() or [{}])[0].get("round") == 1,
              brief({"props": pc_ids(store, pc_id),
                     "placement": placement_of(store, item),
                     "events": store.get_events()}))
        check("A02 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["update_entity", "set_placement", "append_event"]
              and receipt.writes[0].get("target") == pc_id
              and receipt.writes[1].get("target") == item
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("A02 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))


# ============================================================
# A03 未登记 + 检定成功：item_appeared 提交与 temp 映射
# ============================================================
def test_a03_proposal_and_commit_plot_check() -> None:
    print("-- A03 开关 1 未登记+检定成功：item_appeared 经 apply_event 提交 --")
    with env_switch("1"):
        store, pc_id, _items, _place = make_store(item_names=())
        give_check_success(store)
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你在抽屉里摸到一把铜钥匙。"
        before = snap(store)
        res = execute(gateway, {"item_name": "铜钥匙", "source": "search"},
                      text=draft)
        tmp = str(res.get("entity_id") or "")
        check("A03 提案期不落盘（StateStore 快照不变）；返回临时实体 ID",
              before == snap(store)
              and res.get("allowed") is True
              and res.get("status") == "registered"
              and tmp.startswith("tmp:")
              and res.get("canonical_name") == "铜钥匙"
              and store.get_events() == [],
              brief({"res": res, "props": pc_ids(store, pc_id)}))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        event = ops[0].get("event") if ops else {}
        check("A03 提案 ops=apply_event(item_appeared)→update_entity→set_placement→append_event",
              len(scope.proposals) == 1 and prop is not None and len(ops) == 4
              and ops[0].get("op") == "apply_event"
              and ops[0].get("temp_id") == tmp
              and event == {"type": "item_appeared", "item_name": "铜钥匙",
                            "brief": "检定发现（来源：search）",
                            "event_id": "plot_check:1:铜钥匙"}
              and ops[0].get("event") == event
              and ops[1].get("op") == "update_entity"
              and ops[1].get("target") == pc_id
              and (ops[1].get("patch") or {})
              == {"core": {"possessions": [tmp]}}
              and ops[2].get("op") == "set_placement"
              and ops[2].get("target") == tmp
              and (ops[2].get("kwargs") or {})
              == {"owner_kind": "holder", "owner_id": pc_id}
              and ops[3].get("op") == "append_event"
              and ops[3].get("detail") == "铜钥匙（search）"
              and tmp in (prop.temp_ids or []),
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("A03 提案证据：叙事引文 + system_record",
              prop is not None
              and sorted(a.kind for a in evid)
              == ["narrative_quote", "system_record"]
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop.intent_id
                      and a.status == "active" for a in evid),
              brief([a.public() for a in evid]))

        report = gateway.commit_proposals(state=store, final_text=draft)
        receipt = report.committed[0] if report and report.committed else None
        item_ent = next((e for e in store.list_entities(only_world=False)
                         if e.get("type") == "item"
                         and ((e.get("data") or {}).get("core") or {})
                         .get("name") == "铜钥匙"), None)
        real_id = str((item_ent or {}).get("id") or "")
        check("A03 提交成功：event_apply.item_appeared 造物并映射真实 item ID",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and real_id != "" and not real_id.startswith("tmp:")
              and store.get_data("event_apply", "plot_check:1:铜钥匙")
              is not None,
              brief({"report": report.public() if report else None,
                     "item": item_ent}))
        check("A03 提交落 possessions+holder+获得事件（均用真实 ID）",
              pc_ids(store, pc_id) == [real_id]
              and placement_of(store, real_id).get("owner_kind") == "holder"
              and placement_of(store, real_id).get("owner_id") == pc_id
              and placement_of(store, real_id).get("scene_id") == ""
              and len(store.get_events()) == 1
              and (store.get_events() or [{}])[0].get("actor") == "物品获取"
              and (store.get_events() or [{}])[0].get("detail")
              == "铜钥匙（search）",
              brief({"props": pc_ids(store, pc_id),
                     "placement": placement_of(store, real_id),
                     "events": store.get_events()}))
        check("A03 回执 writes=apply_event→update_entity→set_placement→append_event；temp_to_real 映射",
              receipt is not None
              and [w.get("op") for w in receipt.writes]
              == ["apply_event", "update_entity", "set_placement",
                  "append_event"]
              and receipt.writes[0].get("type") == "item_appeared"
              and receipt.writes[0].get("event_id")
              == "plot_check:1:铜钥匙"
              and receipt.writes[0].get("applied") is True
              and receipt.writes[0].get("target") == real_id
              and receipt.writes[1].get("target") == pc_id
              and receipt.writes[2].get("target") == real_id
              and receipt.writes[3].get("action") == "获得物品"
              and receipt.temp_to_real.get(tmp) == real_id,
              brief(receipt.public() if receipt else None))


# ============================================================
# A04 回滚（生成期 / 提交后 / 事件失败）
# ============================================================
def test_a04_rollback() -> None:
    print("-- A04 开关 1：回滚不落盘（生成期/提交后/事件失败） --")
    with env_switch("1"):
        store, pc_id, items, _place = make_store()
        item = items[0]
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你拿起黄铜钥匙。"
        before = snap(store)
        execute(gateway, {"item_name": NAME}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("A04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and pc_ids(store, pc_id) == []
              and store.get_events() == []
              and not placement_of(store, item).get("owner_kind"),
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("A04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：possessions/placement/event 同退
        store2, pc2, items2, _place2 = make_store()
        item2 = items2[0]
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "你再次拿起黄铜钥匙。"
        execute(gateway2, {"item_name": NAME}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("A04 前置：提交后 possessions/placement/event 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and pc_ids(store2, pc2) == [item2]
              and placement_of(store2, item2).get("owner_kind") == "holder"
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("A04 提交后 restore 回滚：回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and pc_ids(store2, pc2) == []
              and store2.get_events() == []
              and not placement_of(store2, item2).get("owner_kind")
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))

        # 事件失败按提案失败：apply_event ok=False → 整批回滚、无回执
        store3, pc3, _items3, _place3 = make_store(item_names=())
        give_check_success(store3)
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "你在抽屉里摸到一把铜钥匙。"
        before3 = snap(store3)
        res3 = execute(gateway3, {"item_name": "铜钥匙", "source": "search"},
                       text=draft3)
        original = event_apply.apply_event

        def _boom(*_args, **_kwargs):
            return {"ok": False, "applied": False,
                    "reason": "boom_event_failure", "event_id": ""}

        event_apply.apply_event = _boom
        try:
            rep_fail = gateway3.commit_proposals(state=store3,
                                                 final_text=draft3)
        finally:
            event_apply.apply_event = original
        check("A04 事件失败按提案失败：rolled_back、错误带事件原因、状态回滚",
              res3.get("status") == "registered"
              and tmp_ok(res3)
              and rep_fail is not None and rep_fail.rolled_back is True
              and "apply_event_failed: boom_event_failure"
              in str(rep_fail.error or "")
              and rep_fail.committed == []
              and before3 == snap(store3)
              and pc_ids(store3, pc3) == []
              and store3.get_events() == []
              and len(store3.list_entities(only_world=False)) == 2,
              brief({"res3": res3,
                     "report": rep_fail.public() if rep_fail else None,
                     "entities": store3.list_entities(only_world=False)}))
        check("A04 事件失败后作用域可重试（open、无回执、提案未 committed）",
              scope3.status == "open"
              and scope3.receipts == {}
              and all(p.status != "committed" for p in scope3.proposals),
              brief({"status": scope3.status,
                     "props": [p.public() for p in scope3.proposals]}))


def tmp_ok(res: dict) -> bool:
    return str(res.get("entity_id") or "").startswith("tmp:")


# ============================================================
# A05 读己写
# ============================================================
def test_a05_read_own_write() -> None:
    print("-- A05 开关 1：同作用域读己写（possessions / tmp 造物） --")
    with env_switch("1"):
        store, pc_id, items, _place = make_store()
        item = items[0]
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你把黄铜钥匙揣进兜里。"
        before = snap(store)
        r1 = execute(gateway, {"item_name": NAME}, text=draft)
        r2 = execute(gateway, {"item_name": NAME}, text=draft)
        check("A05 第二次调用读到前序 possessions（已拥有幂等、不新增提案）",
              r1 == registered_result(item)
              and r2.get("allowed") is True
              and r2.get("status") == "already_owned"
              and r2.get("entity_id") == item
              and r2.get("canonical_name") == NAME
              and len(scope.proposals) == 1,
              brief({"r1": r1, "r2": r2,
                     "proposals": len(scope.proposals)}))
        check("A05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and pc_ids(store, pc_id) == []
              and store.get_events() == [])
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("A05 提交后 possessions/holder/event 按提案落盘",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and pc_ids(store, pc_id) == [item]
              and placement_of(store, item).get("owner_kind") == "holder"
              and len(store.get_events()) == 1,
              brief(rep.public() if rep else None))

        # 未登记造物提案的 tmp: 实体对同作用域可见（第二次直接幂等）
        store2, pc2, _items2, _place2 = make_store(item_names=())
        give_check_success(store2)
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "你在抽屉里摸到一把铜钥匙。"
        before2 = snap(store2)
        p1 = execute(gateway2, {"item_name": "铜钥匙", "source": "search"},
                     text=draft2)
        p2 = execute(gateway2, {"item_name": "铜钥匙", "source": "search"},
                     text=draft2)
        check("A05 造物提案 tmp: 实体读己写：第二次已拥有、不重复提案",
              p1.get("status") == "registered" and tmp_ok(p1)
              and p2.get("allowed") is True
              and p2.get("status") == "already_owned"
              and p2.get("entity_id") == p1.get("entity_id")
              and len(scope2.proposals) == 1
              and before2 == snap(store2),
              brief({"p1": p1, "p2": p2,
                     "proposals": len(scope2.proposals)}))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        item2 = next((e for e in store2.list_entities(only_world=False)
                      if e.get("type") == "item"), None)
        check("A05 造物提案提交：只有一件 item、possessions 无重复",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and item2 is not None
              and pc_ids(store2, pc2) == [item2.get("id")]
              and len([e for e in store2.list_entities(only_world=False)
                       if e.get("type") == "item"]) == 1,
              brief({"items": store2.list_entities(only_world=False),
                     "props": pc_ids(store2, pc2)}))


# ============================================================
# A06 system_record 证据
# ============================================================
def test_a06_system_record_evidence() -> None:
    print("-- A06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store, pc_id, items, _place = make_store()
        item = items[0]
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"item_name": NAME})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("A06 草稿为空时提案证据仅有 system_record",
              res == registered_result(item)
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
        check("A06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and pc_ids(store, pc_id) == [item]
              and len(store.get_events()) == 1,
              brief({"report": rep.public() if rep else None}))
        check("A06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2, _pc2, items2, _place2 = make_store()
        item2 = items2[0]
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "你把黄铜钥匙揣进兜里。"
        execute(gateway2, {"item_name": NAME}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("A06 草稿非空：叙事引文 + system_record 混合证据",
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
        check("A06 混合证据提交成功",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and pc_ids(store2, _pc2) == [item2]
              and len(store2.get_events()) == 1,
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3, pc3, items3, _place3 = make_store()
        item3 = items3[0]
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "你把黄铜钥匙揣进兜里。"
        execute(gateway3, {"item_name": NAME}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("A06 终稿改写：system_record 仍有效、叙事锚点标 stale",
              rep3 is not None and rep3.rolled_back is False
              and len(rep3.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev3)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev3)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors3)
              and pc_ids(store3, pc3) == [item3]
              and len(store3.get_events()) == 1,
              brief({"receipt_ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# A07 owner 审计
# ============================================================
def test_a07_owner_audit() -> None:
    print("-- A07 开关 1：owner 审计记在 structured_extraction 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store, pc_id, items, _place = make_store()
            item = items[0]
            gateway, module, _bus, _ctx = build_gateway(store)
            state_access.register_module_writes(module.name, module.writes)
            scope = open_scope(gateway, store)
            draft = "你把黄铜钥匙揣进兜里。"
            execute(gateway, {"item_name": NAME}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            upd_recs = [r for r in recs if r.get("op") == "update_entity"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("A07 工具归属仍是 structured_extraction（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("A07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("A07 possessions + placement 审计记在 structured_extraction 名下",
                  len(upd_recs) >= 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "entity"
                          for r in upd_recs),
                  brief(upd_recs))
            check("A07 获得事件审计记在 structured_extraction 名下（event_log）",
                  len(evt_recs) == 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("A07 提交后 possessions/placement/event 已落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and pc_ids(store, pc_id) == [item]
                  and placement_of(store, item).get("owner_kind") == "holder"
                  and len(store.get_events()) == 1,
                  brief({"props": pc_ids(store, pc_id),
                         "events": store.get_events()}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# A08 身份 / 场景 / 幂等 / 拒绝语义
# ============================================================
def test_a08_identity_scene_idempotency_errors() -> None:
    print("-- A08 开关 1：身份/场景/幂等/错误语义（不产提案、不写） --")
    with env_switch("1"):
        draft = "你伸出手。"

        # 无 PC
        s1, _pc1, _it1, _pl1 = make_store(with_pc=False)
        g1, _m1, _b1, _c1 = build_gateway(s1)
        sc1 = open_scope(g1, s1)
        b1 = snap(s1)
        r1 = execute(g1, {"item_name": NAME}, text=draft)
        check("A08 无玩家角色拒绝原文不变、不产提案不写",
              r1 == reject_no_pc() and sc1.proposals == [] and b1 == snap(s1),
              brief(r1))

        # 空名
        s2, _pc2, _it2, _pl2 = make_store()
        g2, _m2, _b2, _c2 = build_gateway(s2)
        sc2 = open_scope(g2, s2)
        b2 = snap(s2)
        r2a = execute(g2, {"item_name": "   "}, text=draft)
        r2b = execute(g2, {"item_name": ""}, text=draft)
        check("A08 空名拒绝原文不变、不产提案不写",
              r2a == reject_empty_name() and r2b == r2a
              and sc2.proposals == [] and b2 == snap(s2),
              brief({"blank": r2a, "empty": r2b}))

        # 身份歧义（两件同名物品）
        s3, _pc3, it3, _pl3 = make_store(item_names=(NAME, NAME))
        g3, _m3, _b3, _c3 = build_gateway(s3)
        sc3 = open_scope(g3, s3)
        b3 = snap(s3)
        r3 = execute(g3, {"item_name": NAME}, text=draft)
        check("A08 身份歧义拒绝原文不变、不产提案不写",
              r3.get("allowed") is False and r3.get("status") == "rejected"
              and r3.get("ambiguous") is True
              and r3.get("reason") == "当前有多件相似物品，请说明是哪一件。"
              and len(r3.get("candidates") or []) == 2
              and sc3.proposals == [] and b3 == snap(s3),
              brief(r3))

        # 未登记（无检定） → 拒；与开关 0 原文一致
        s4, _pc4, _it4, _pl4 = make_store(item_names=())
        g4, _m4, _b4, _c4 = build_gateway(s4)
        sc4 = open_scope(g4, s4)
        b4 = snap(s4)
        r4 = execute(g4, {"item_name": "铜钥匙"}, text=draft)
        s4o, _pc4o, _it4o, _pl4o = make_store(item_names=())
        g4o, _m4o, _b4o, _c4o = build_gateway(s4o)
        with env_switch("0"):
            r4o = execute(g4o, {"item_name": "铜钥匙"}, text=draft)
        check("A08 未登记拒绝原文两路一致、不产提案不写",
              r4.get("allowed") is False
              and r4.get("status") == "rejected"
              and r4.get("reason") == "item_not_registered"
              and r4 == r4o
              and sc4.proposals == [] and b4 == snap(s4)
              and [e for e in s4.list_entities(only_world=False)
                   if e.get("type") == "item"] == [],
              brief({"proposal": r4, "old": r4o}))

        # 未登记 + 检定成功 + 无场景：plot_check 失败原文 no_current_scene
        s5, _pc5, _it5, _pl5 = make_store(item_names=(), with_scene=False,
                                          with_clock=False)
        give_check_success(s5)
        g5, _m5, _b5, _c5 = build_gateway(s5)
        sc5 = open_scope(g5, s5)
        b5 = snap(s5)
        r5 = execute(g5, {"item_name": "铜钥匙"}, text=draft)
        s5o, _pc5o, _it5o, _pl5o = make_store(item_names=(), with_scene=False,
                                              with_clock=False)
        give_check_success(s5o)
        g5o, _m5o, _b5o, _c5o = build_gateway(s5o)
        with env_switch("0"):
            r5o = execute(g5o, {"item_name": "铜钥匙"}, text=draft)
        check("A08 未登记+检定成功+无场景：拒 item_not_registered + detail=no_current_scene",
              r5 == r5o
              and r5.get("allowed") is False
              and r5.get("reason") == "item_not_registered"
              and r5.get("detail") == "no_current_scene"
              and sc5.proposals == [] and b5 == snap(s5)
              and [e for e in s5.list_entities(only_world=False)
                   if e.get("type") == "item"] == [],
              brief({"proposal": r5, "old": r5o}))

        # 已登记但不在当前场景（无坐标）
        s6, _pc6, it6, _pl6 = make_store(in_scene=False)
        item6 = it6[0]
        g6, _m6, _b6, _c6 = build_gateway(s6)
        sc6 = open_scope(g6, s6)
        b6 = snap(s6)
        r6 = execute(g6, {"item_name": NAME}, text=draft)
        expected_note = (f"「{NAME}」不在当前场景，也不在玩家可及来源，"
                         f"不能获得。请先让这件物品出现在当前场景"
                         f"（或由在场者持有），再调用本工具。")
        check("A08 不在场景拒绝原文不变、不产提案不写",
              r6 == {"allowed": False, "status": "rejected",
                     "reason": "item_not_in_scene", "note": expected_note}
              and sc6.proposals == [] and b6 == snap(s6)
              and item6 and placement_of(s6, item6).get("scene_id") == "",
              brief(r6))

        # 已拥有（幂等，不产提案）
        s7, _pc7, it7, _pl7 = make_store()
        item7 = it7[0]
        s7.update_entity(next(e["id"] for e in s7.list_entities()
                              if e["type"] == "pc"),
                         {"core": {"possessions": [item7]}},
                         source="test")
        g7, _m7, _b7, _c7 = build_gateway(s7)
        sc7 = open_scope(g7, s7)
        b7 = snap(s7)
        r7 = execute(g7, {"item_name": NAME}, text=draft)
        check("A08 已拥有幂等：返回 already_owned、不产提案不写",
              r7.get("allowed") is True and r7.get("status") == "already_owned"
              and r7.get("entity_id") == item7
              and r7.get("canonical_name") == NAME
              and sc7.proposals == [] and b7 == snap(s7),
              brief(r7))

        # 旧档字符串物品（栏里只有名字）：旧分支 already_owned
        s8, _pc8, _it8, _pl8 = make_store(item_names=(),
                                          pc_string_items=["手电筒"])
        g8, _m8, _b8, _c8 = build_gateway(s8)
        sc8 = open_scope(g8, s8)
        b8 = snap(s8)
        r8 = execute(g8, {"item_name": "手电筒"}, text=draft)
        check("A08 旧档字符串已拥有：already_owned、不产提案不写",
              r8.get("allowed") is True
              and r8.get("status") == "already_owned"
              and r8.get("canonical_name") == "手电筒"
              and r8.get("entity_id") == "card:pc_1:手电筒"
              and sc8.proposals == [] and b8 == snap(s8),
              brief(r8))


# ============================================================
# A09 静态断言
# ============================================================
def test_a09_static_assertions() -> None:
    print("-- A09 静态断言：只迁移 acquire_item / apply_event / schema 不改 --")
    source = (ROOT / "coc" / "structured_extraction.py").read_text(
        encoding="utf-8")
    handler = source.split("def acquire_item(args: dict) -> dict:", 1)[1].split(
        "def use_ammo(args: dict) -> dict:", 1)[0]
    plot_block = source.split("def _plot_create_item(", 1)[1].split(
        "def acquire_item(args: dict) -> dict:", 1)[0]
    register_block = source.split('name="gen__acquire_item",', 1)[1].split(
        "handler=acquire_item,", 1)[0]
    proposal = (ROOT / "engine" / "tool_proposal.py").read_text(
        encoding="utf-8")
    builder_block = handler.split("item_id = registered_id\n", 1)[1].split(
        "            try:\n                with ctx.state.transaction():", 1)[0]

    check("A09 gen__acquire_item 以 write_mode=\"proposal\" 注册（同模块集中计数）",
          'handler=acquire_item,\n            write_mode="proposal")' in source
          and source.count('write_mode="proposal"')
          == PROPOSAL_TOOL_COUNTS["structured_extraction"]
          and source.count("current_proposal_builder()")
          == PROPOSAL_TOOL_COUNTS["structured_extraction"],
          brief({"proposal_decl": source.count('write_mode="proposal"'),
                 "builder_calls": source.count("current_proposal_builder()")}))
    check("A09 handler 有 builder 分支（身份/场景/物品读取经 builder）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and "viewer = builder if builder is not None else ctx.state" in handler
          and "item_identity.resolve_item_mention(\n                            viewer, name, round_no=round_no)"
          in handler
          and "item_identity.pc_owns(viewer, identity)" in handler
          and "inventory.names(viewer, pc)" in handler
          and "_registered_item(name, identity,\n                                                        viewer=viewer)"
          in handler
          and "_active_scene_pair(viewer=viewer)" in handler
          and "_item_reachable(registered_id, _pc_id, _scene,\n                                       viewer=viewer)"
          in handler
          and "_reject_not_registered(display, viewer=viewer,\n                                                  round_no=round_no)"
          in handler,
          brief(handler[:400]))
    check("A09 提案态写：possessions/placement/获得事件只经 builder",
          'builder.update_entity(\n                            _pc_id, {"core": {"possessions": cur_ids}})'
          in handler
          and "builder.set_placement(\n                        registered_id, owner_kind=\"holder\", owner_id=_pc_id)"
          in handler
          and "builder.append_event(\n                    \"物品获取\", pc[\"data\"][\"core\"].get(\"name\", \"PC\"),"
          in handler
          and 'builder.add_system_record()' in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler
          and "ctx.state" not in builder_block
          and "inventory.ensure_owned" not in builder_block
          and "entity_model.set_placement" not in builder_block
          and ".transaction()" not in builder_block,
          brief(builder_block[:420]))
    check("A09 提案态 plot_check：场景读经 builder，item_appeared 经 builder.apply_event",
          "name, source, builder=builder)" in handler
          and "builder.apply_event(\n" in plot_block
          and '"type": "item_appeared"' in plot_block
          and '"event_id": f"plot_check:{round_no}:{name}"' in plot_block
          and "_event_scene_id(builder)" in plot_block
          and "builder.scope.round_no" in plot_block
          and plot_block.count("event_apply.apply_event(") == 1,
          brief(plot_block[:420]))
    check("A09 无 builder 旧路径逐字保留（state 读/事务/唯一写面/事件/返回）",
          'pc = next((e for e in viewer.list_entities()\n                       if e["type"] == "pc"), None)'
          in handler
          and "round_no = (builder.scope.round_no if builder is not None\n                        else ctx.state.get_round())"
          in handler
          and "with ctx.state.transaction():" in handler
          and "inventory.ensure_owned(\n                        ctx.state, pc, display,"
          in handler
          and "entity_model.set_placement(\n                        ctx.state, item_id,"
          in handler
          and 'ctx.state.append_event("物品获取", pc["data"]["core"].get("name", "PC"),'
          in handler
          and handler.count('"note": "物品上如有可读内容，请继续 register_content。"}')
          == 2,
          brief(handler[-420:]))
    check("A09 错误原文两路一致（拒绝不产提案）",
          handler.count('"reason": "无玩家角色。"') == 1
          and handler.count('"reason": "物品名不能为空。"') == 1
          and handler.count('"reason": "当前有多件相似物品，请说明是哪一件。"') == 1
          and handler.count('"reason": "item_not_in_scene",') == 1
          and handler.count('f"物品未加入物品栏：「{display}」。"') == 2
          and handler.count('f"{type(exc).__name__}: {str(exc)[:80]}"') == 2,
          brief(handler[:400]))
    check("A09 身份/场景/trace 字段两路一致",
          handler.count('ctx.bus.trace(self.name, "acquire_item",') == 2
          and handler.count('"获得物品", f"{display}（{source}）"') == 2
          and handler.count('f"{name}（{source}）→ {item_id}"') == 1
          and handler.count('f"{name}（{source}）→ {registered_id}"') == 1
          and handler.count('"status": "already_owned",') == 2)
    check("A09 只新增 apply_event op（不扩其他 event / 不新增 op 类型）",
          '"op": "apply_event"' in proposal
          and 'def apply_event(self, event: dict, enqueue: bool = False) -> str:'
          in proposal
          and 'if enqueue:\n            op["enqueue"] = True' in proposal
          and 'self.scope.allocate_temp_id("item")' in proposal
          and 'str(ev.get("type") or "") == "item_appeared"' in proposal
          and 'applied = event_apply.apply_event(state, event,\n                                              round_no=scope.round_no)'
          in proposal
          and '"apply_event_failed: "' in proposal
          and 'writes.append({"op": "apply_event",' in proposal
          and '"type": str(event.get("type") or ""),' in proposal
          and '"event_id": str(applied.get("event_id") or ""),' in proposal
          and '"applied": bool(applied.get("applied")),' in proposal
          and 'elif kind == "apply_event":' in proposal,
          brief(proposal[:360]))
    check("A09 apply_event 不触碰其他 op / 证据语义（旧 op 分支保留）",
          all(tok in proposal for tok in (
              'kind == "create_entity"', 'kind == "update_entity"',
              'kind == "set_entity_field"', 'kind == "set_data"',
              'kind == "write_foundation"', 'kind == "append_event"',
              'kind == "add_tag"', 'kind == "add_entity_entry"',
              'kind == "set_placement"', 'unknown op' if False else '未知 op'))
          and 'EVIDENCE_KINDS = frozenset({"narrative_quote", "system_record"})'
          in proposal
          and 'def _resolve_evidence(' in proposal
          and 'def _resolve_system_record(' in proposal,
          brief(proposal[:360]))
    check("A09 handler 只经 builder.apply_event 记录 item_appeared（不扩其他 event）",
          plot_block.count("builder.apply_event(") == 1
          and '"type": "item_appeared"' in plot_block
          and all(tok not in (handler + plot_block) for tok in (
              '"change_hp"', '"change_san"', '"change_mp"',
              '"check_request"')))
    check("A09 工具 schema 未扩充（原 item_name/source，无 evidence/提案词）",
          '"item_name"' in register_block and '"source"' in register_block
          and '"required": ["item_name"]' in register_block
          and '"enum": ["search", "pickup", "purchase", "steal", "reward", "exception"]'
          in register_block
          and "evidence" not in register_block
          and "system_record" not in register_block
          and "proposal" not in register_block)
    check("A09 清单登记 coc/structured_extraction.py 且计数一致",
          "coc/structured_extraction.py" in PROPOSAL_TOOL_FILES
          and PROPOSAL_TOOL_COUNTS["structured_extraction"] == 6)
    check("A09 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "._events" not in handler)
    check("A09 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("A09 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("物品工具两阶段迁移 gen__acquire_item + apply_event（structured_extraction）：")
    test_a01_switch_zero_old_path()
    test_a02_proposal_and_commit_registered()
    test_a03_proposal_and_commit_plot_check()
    test_a04_rollback()
    test_a05_read_own_write()
    test_a06_system_record_evidence()
    test_a07_owner_audit()
    test_a08_identity_scene_idempotency_errors()
    test_a09_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
