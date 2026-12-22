# -*- coding: utf-8 -*-
"""物品切片两阶段迁移：trunk__add_possession 验收
===============================================================================

设计：``docs/TOOL-TWO-PHASE.md``

覆盖
----
A00 开关 0 / 开关 1 无作用域：旧直接路径逐字兼容（PC possessions 直接更新、
    item 转 holder、返回形状/文案不变；无作用域/无提交报告；声明仍为 proposal）；
    schema 不扩充（盲 AI）。
A01 开关 1：提案期不落盘（StateStore 快照不变）；ops=update_entity（PC
    possessions）→ set_placement（item holder），证据只经 builder。
A02 开关 1：S6 提交落 PC possessions + item placement（公开写口、回执、证据）。
A03 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚，possessions+placement 同退）。
A04 开关 1：读己写（前序提案的 possessions 被后序调用读到；重复添加幂等）。
A05 开关 1：system_record 证据（草稿为空仅 system_record；混合证据；终稿改写
    后 system_record 仍有效、叙事锚点 stale）。
A06 开关 1：owner 审计（trunk 工具无模块 owner → engine；提交写入记 engine 名下）。
A07 开关 1：拒绝语义（无角色/空名/超帽/未登记/不在场景/栏满/缺参）不产提案、
    不写；错误原文与开关 0 旧路径逐字一致。
A08 静态断言：trunk 计数引用集中清单；add_possession 只经 builder 写
    possessions/placement、证据只经 builder；清单登记 coc/trunk_tools.py；
    schema 不改；无私有写口；开关缺省 0。

运行：``python -X utf8 -B tests/test_add_possession_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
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
from coc import entity_model, inventory, trunk_tools  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_COUNTS, PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "trunk__add_possession"
NAME = "黄铜钥匙"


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


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(*, item_names=(NAME,), with_pc: bool = True,
               in_scene: bool = True, pc_possessions=None):
    """最小物理基线：place + clock.now.place + item(s) + PC。"""
    store = StateStore()
    store.set_round(1)
    place_id = store.create_entity("place", {"core": {"name": "仓库"}},
                                   source="test")
    store.register_type("clock", 1, "test clock")
    store.set_data("clock", "now", {"place": "仓库"}, source="test")
    item_ids: list[str] = []
    for item_name in item_names:
        item_id = store.create_entity("item", {"core": {"name": item_name}},
                                      source="test")
        if in_scene:
            entity_model.set_placement(store, item_id, scene_id=place_id)
        item_ids.append(item_id)
    pc_id = ""
    if with_pc:
        pc_id = store.create_entity(
            "pc", {"core": {"name": "调查员",
                            "possessions": list(pc_possessions or [])}},
            source="test")
    return store, pc_id, item_ids, place_id


def make_full_store():
    """PC 物品栏已满（30 件）+ 一件在场景的待获得物品。"""
    store = StateStore()
    store.set_round(1)
    place_id = store.create_entity("place", {"core": {"name": "仓库"}},
                                   source="test")
    store.register_type("clock", 1, "test clock")
    store.set_data("clock", "now", {"place": "仓库"}, source="test")
    fillers: list[str] = []
    for i in range(30):
        iid = store.create_entity("item",
                                  {"core": {"name": f"杂物{i}"}},
                                  source="test")
        entity_model.set_placement(store, iid, scene_id=place_id)
        fillers.append(iid)
    target = store.create_entity("item", {"core": {"name": NAME}},
                                 source="test")
    entity_model.set_placement(store, target, scene_id=place_id)
    pc_id = store.create_entity(
        "pc", {"core": {"name": "调查员", "possessions": list(fillers)}},
        source="test")
    return store, pc_id, target, place_id


def build_gateway(store: StateStore) -> ToolGateway:
    gateway = ToolGateway()
    trunk_tools.register_trunk_tools(gateway, store, None)
    return gateway


def execute(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：trunk 工具无模块 owner → engine。
            with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
                return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-add-possession", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def pc_ids(store: StateStore, pc_id: str) -> list[str]:
    return inventory.ids(store.get_entity(pc_id))


def placement_of(store: StateStore, item_id: str) -> dict:
    return entity_model.get_placement(store, item_id)


def legacy_added(item_id: str) -> dict:
    return {"possessions": [], "canonical_name": NAME, "entity_id": item_id,
            "existing": True,
            "note": f"已加入物品栏（「{NAME}」已登记）。"}


def legacy_idempotent(names: list[str]) -> dict:
    return {"possessions": names, "canonical_name": NAME,
            "existing": True,
            "note": f"物品栏已有「{NAME}」（幂等，未新增）。"}


# ============================================================
# A00 开关 0 / 开关 1 无作用域：旧直接路径 + schema
# ============================================================
def test_a00_switch_zero_old_path() -> None:
    print("-- A00 开关 0 / 开关 1 无作用域：旧直接路径与 schema --")
    with env_switch("0"):
        store, pc_id, items, place_id = make_store()
        item = items[0]
        gateway = build_gateway(store)
        draft = "你把黄铜钥匙揣进兜里。"
        before = snap(store)
        res = execute(gateway, {"name": NAME}, text=draft)
        check("A00 开关 0：旧路径直接落 PC possessions + item holder、返回不变",
              before != snap(store)
              and res == legacy_added(item)
              and pc_ids(store, pc_id) == [item]
              and placement_of(store, item).get("owner_kind") == "holder"
              and placement_of(store, item).get("owner_id") == pc_id
              and placement_of(store, item).get("scene_id") == "",
              brief({"res": res, "props": pc_ids(store, pc_id),
                     "placement": placement_of(store, item)}))
        before2 = snap(store)
        res2 = execute(gateway, {"name": NAME}, text=draft)
        check("A00 开关 0：重复添加幂等（existing、零写入、返回已有的名字）",
              res2 == legacy_idempotent([NAME])
              and before2 == snap(store)
              and pc_ids(store, pc_id) == [item],
              brief({"res2": res2}))
        check("A00 开关 0：无提案作用域/无提交报告；声明仍为 proposal",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None
              and gateway.write_mode_of(TOOL_NAME) == "proposal")
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("A00 工具 schema 不扩充（仅 name/reason，无 evidence/提案词）",
              names == ["name", "reason"]
              and (params or {}).get("required") == ["name"]
              and "evidence" not in schema_text
              and "system_record" not in schema_text
              and "proposal" not in schema_text,
              brief({"names": names}))

    with env_switch("1"):
        store2, pc2, items2, _place2 = make_store()
        item2 = items2[0]
        gateway2 = build_gateway(store2)
        draft2 = "你收起黄铜钥匙。"
        before3 = snap(store2)
        res3 = execute(gateway2, {"name": NAME}, text=draft2)
        check("A00 开关 1 无作用域（无 builder）：旧路径直接落盘",
              before3 != snap(store2)
              and res3 == legacy_added(item2)
              and pc_ids(store2, pc2) == [item2]
              and placement_of(store2, item2).get("owner_kind") == "holder"
              and gateway2.current_proposal_scope() is None
              and gateway2.last_commit_report is None,
              brief({"res": res3, "props": pc_ids(store2, pc2)}))


# ============================================================
# A01/A02 开关 1：提案不落盘 / 提交 possessions + placement
# ============================================================
def test_a01_a02_proposal_and_commit() -> None:
    print("-- A01/A02 开关 1：提案不落盘 / 提交 possessions + placement --")
    with env_switch("1"):
        store, pc_id, items, place_id = make_store()
        item = items[0]
        gateway = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你把黄铜钥匙揣进兜里。"
        before = snap(store)
        res = execute(gateway, {"name": NAME}, text=draft)
        after = snap(store)
        check("A01 提案期不落盘（StateStore 快照不变）",
              before == after and res == legacy_added(item),
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("A01 PC possessions / item placement 未落已提交状态",
              pc_ids(store, pc_id) == []
              and placement_of(store, item).get("scene_id") == place_id
              and placement_of(store, item).get("owner_kind") in ("", None),
              brief({"props": pc_ids(store, pc_id),
                     "placement": placement_of(store, item)}))
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        check("A01 提案进入作用域，ops=update_entity(possession) → "
              "set_placement(holder)",
              len(scope.proposals) == 1 and prop is not None and len(ops) == 2
              and ops[0].get("op") == "update_entity"
              and ops[0].get("target") == pc_id
              and ops[0].get("patch") == {"core": {"possessions": [item]}}
              and ops[1].get("op") == "set_placement"
              and ops[1].get("target") == item
              and ops[1].get("kwargs")
              == {"owner_kind": "holder", "owner_id": pc_id}
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("A01 提案证据绑定当前草稿 + system_record",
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
        check("A02 提交落 PC possessions=[item]（其余 core 字段不变）",
              pc_ids(store, pc_id) == [item]
              and ((store.get_entity(pc_id) or {}).get("data") or {})
              .get("core", {}).get("name") == "调查员",
              brief(store.get_entity(pc_id)))
        placement = placement_of(store, item)
        check("A02 提交落 item placement：holder=PC、场景坐标清空",
              placement.get("owner_kind") == "holder"
              and placement.get("owner_id") == pc_id
              and placement.get("scene_id") == "",
              brief(placement))
        check("A02 回执记录 tool/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == "engine" and receipt.actor == "engine"
              and [w.get("op") for w in receipt.writes]
              == ["update_entity", "set_placement"]
              and receipt.writes[0].get("target") == pc_id
              and receipt.writes[1].get("target") == item
              and receipt.writes[1].get("placement", {}).get("owner_kind")
              == "holder"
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
# A03 回滚不落盘
# ============================================================
def test_a03_rollback() -> None:
    print("-- A03 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store, pc_id, items, place_id = make_store()
        item = items[0]
        gateway = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你抓起黄铜钥匙。"
        before = snap(store)
        execute(gateway, {"name": NAME}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("A03 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and pc_ids(store, pc_id) == []
              and placement_of(store, item).get("scene_id") == place_id,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("A03 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）
        store2, pc2, items2, place2 = make_store()
        item2 = items2[0]
        gateway2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "你把黄铜钥匙塞进口袋。"
        execute(gateway2, {"name": NAME}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("A03 前置：提交后 possessions/placement 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and pc_ids(store2, pc2) == [item2]
              and placement_of(store2, item2).get("owner_kind") == "holder",
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("A03 提交后 restore 回滚：possessions/placement 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and pc_ids(store2, pc2) == []
              and placement_of(store2, item2).get("scene_id") == place2
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# A04 读己写
# ============================================================
def test_a04_read_own_write() -> None:
    print("-- A04 开关 1：同作用域读己写 / 连续添加 / 幂等 --")
    with env_switch("1"):
        store, pc_id, items, place_id = make_store(item_names=(NAME, "怀表"))
        item_a, item_b = items
        gateway = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你把黄铜钥匙和怀表都收进兜里。"
        before = snap(store)
        r1 = execute(gateway, {"name": NAME}, text=draft)
        r2 = execute(gateway, {"name": "怀表"}, text=draft)
        prop2 = scope.proposals[1] if len(scope.proposals) > 1 else None
        patch2 = ((prop2.ops[0].get("patch") if prop2 and prop2.ops else None)
                  or {})
        check("A04 第二次调用读到第一次提案的 possessions（[A] → [A,B]）",
              r1 == legacy_added(item_a)
              and r2 == {"possessions": [NAME], "canonical_name": "怀表",
                         "entity_id": item_b, "existing": True,
                         "note": "已加入物品栏（「怀表」已登记）。"}
              and len(scope.proposals) == 2
              and patch2 == {"core": {"possessions": [item_a, item_b]}},
              brief({"r1": r1, "r2": r2, "patch2": patch2}))
        check("A04 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and pc_ids(store, pc_id) == []
              and placement_of(store, item_a).get("scene_id") == place_id
              and placement_of(store, item_b).get("scene_id") == place_id)
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("A04 提交后两件按序落盘（possessions + 两个 holder placement）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and pc_ids(store, pc_id) == [item_a, item_b]
              and placement_of(store, item_a).get("owner_kind") == "holder"
              and placement_of(store, item_a).get("owner_id") == pc_id
              and placement_of(store, item_b).get("owner_kind") == "holder"
              and placement_of(store, item_b).get("owner_id") == pc_id,
              brief({"report": rep.public() if rep else None,
                     "props": pc_ids(store, pc_id)}))

        # 同物品重复添加：第二次读到前序 possession → 幂等分支、不产新提案
        store2, pc2, items2, _place2 = make_store()
        item2 = items2[0]
        gateway2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "你把黄铜钥匙收好。"
        before2 = snap(store2)
        execute(gateway2, {"name": NAME}, text=draft2)
        res_again = execute(gateway2, {"name": NAME}, text=draft2)
        check("A04 同物品重复添加读到前序提案 → 幂等 existing、不产新提案",
              res_again == legacy_idempotent([NAME])
              and len(scope2.proposals) == 1
              and before2 == snap(store2),
              brief({"res_again": res_again,
                     "proposals": len(scope2.proposals)}))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("A04 重复添加提交后 possessions 只有一件、placement 为 holder",
              rep2 is not None and rep2.rolled_back is False
              and pc_ids(store2, pc2) == [item2]
              and placement_of(store2, item2).get("owner_kind") == "holder"
              and placement_of(store2, item2).get("owner_id") == pc2,
              brief({"props": pc_ids(store2, pc2),
                     "placement": placement_of(store2, item2)}))


# ============================================================
# A05 system_record 证据
# ============================================================
def test_a05_system_record() -> None:
    print("-- A05 开关 1：system_record 证据（草稿为空/混合/终稿改写） --")
    with env_switch("1"):
        store, pc_id, items, _place = make_store()
        item = items[0]
        gateway = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()
        res = execute(gateway, {"name": NAME})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("A05 草稿为空时提案证据仅有 system_record",
              res == legacy_added(item)
              and prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_tool == TOOL_NAME
              and evid[0].record_id == prop.intent_id
              and bool(prop.intent_id)
              and evid[0].record_id == intent_row.get("intent_id")
              and evid[0].quote == "" and evid[0].status == "active",
              brief({"res": res, "evidence": [a.public() for a in evid],
                     "intent": intent_row}))
        rep = gateway.commit_proposals(state=store,
                                       final_text="你把钥匙收好。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("A05 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and pc_ids(store, pc_id) == [item]
              and placement_of(store, item).get("owner_kind") == "holder",
              brief({"report": rep.public() if rep else None}))
        check("A05 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 草稿非空：叙事引文 + system_record 混合证据
        store2, pc2, items2, _place2 = make_store()
        item2 = items2[0]
        gateway2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "你把黄铜钥匙揣进兜里。"
        execute(gateway2, {"name": NAME}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("A05 草稿非空：叙事引文 + system_record 混合证据",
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
        check("A05 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3, pc3, items3, _place3 = make_store()
        item3 = items3[0]
        gateway3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "你抓起黄铜钥匙。"
        execute(gateway3, {"name": NAME}, text=draft3)
        rep3 = gateway3.commit_proposals(state=store3,
                                         final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("A05 终稿改写：system_record 仍有效、叙事锚点标 stale、仍提交成功",
              rep3 is not None and rep3.rolled_back is False
              and len(rep3.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev3)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev3)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors3)
              and pc_ids(store3, pc3) == [item3]
              and placement_of(store3, item3).get("owner_kind") == "holder",
              brief({"receipt_ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# A06 owner 审计
# ============================================================
def test_a06_owner() -> None:
    print("-- A06 开关 1：owner 审计（trunk 工具无模块 owner → engine） --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store, pc_id, items, _place = make_store()
            item = items[0]
            gateway = build_gateway(store)
            scope = open_scope(gateway, store)
            draft = "你把黄铜钥匙收进口袋。"
            execute(gateway, {"name": NAME}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            upd = [r for r in recs if r.get("op") == "update_entity"]
            check("A06 工具归属/声明未改（无模块 owner → engine）",
                  gateway.writer_of(TOOL_NAME) is None
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal")
            check("A06 回执 writer/actor/tool 为 engine / 工具名",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == "engine"
                  and rep.committed[0].actor == "engine"
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.public() if rep else None))
            check("A06 possessions/placement 提交写入审计记在 engine 名下（无越权）",
                  len(upd) >= 2
                  and all(r.get("writer") == "engine"
                          and r.get("violation") is False
                          and r.get("state_type") == "entity"
                          for r in upd),
                  brief(upd))
            check("A06 owner 硬校验下提交落盘（possessions + holder placement）",
                  scope.status == "committed"
                  and pc_ids(store, pc_id) == [item]
                  and placement_of(store, item).get("owner_kind") == "holder"
                  and placement_of(store, item).get("owner_id") == pc_id,
                  brief({"props": pc_ids(store, pc_id),
                         "placement": placement_of(store, item)}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# A07 开关 1 拒绝语义不产提案 / 不写（两路错误原文一致）
# ============================================================
def test_a07_rejections() -> None:
    print("-- A07 开关 1：拒绝不产提案 / 不写 / 错误原文两路一致 --")
    long_name = "长" * 50
    with env_switch("1"):
        store, pc_id, items, _place = make_store()
        gateway = build_gateway(store)
        scope = open_scope(gateway, store)
        before = snap(store)

        cases = [
            ("缺参", {}, None),
            ("空名", {"name": ""}, None),
            ("超帽名", {"name": long_name}, None),
            ("未登记", {"name": "不存在的物品"}, None),
        ]
        res_prop = []
        for _label, args, _ in cases:
            res_prop.append(execute(gateway, args, text="一段正文。"))
        check("A07 提案态：缺参/空名/超帽/未登记拒绝、不产提案、零写入",
              all("error" in r for r in res_prop)
              and scope.proposals == []
              and before == snap(store)
              and pc_ids(store, pc_id) == [],
              brief(res_prop))

        # 不在当前场景（item 无坐标）
        store_sc, pc_sc, items_sc, _place_sc = make_store(in_scene=False)
        g_sc = build_gateway(store_sc)
        scope_sc = open_scope(g_sc, store_sc)
        before_sc = snap(store_sc)
        rej_scene = execute(g_sc, {"name": NAME}, text="一段正文。")
        check("A07 提案态：item_not_in_scene 拒绝原文、不产提案、零写入",
              rej_scene.get("status") == "rejected"
              and rej_scene.get("reason") == "item_not_in_scene"
              and scope_sc.proposals == []
              and before_sc == snap(store_sc),
              brief(rej_scene))

        # 栏满（30 件）
        store_full, pc_full, item_full, _place_full = make_full_store()
        g_full = build_gateway(store_full)
        scope_full = open_scope(g_full, store_full)
        before_full = snap(store_full)
        rej_full = execute(g_full, {"name": NAME}, text="一段正文。")
        check("A07 提案态：栏满拒绝原文、不产提案、零写入",
              rej_full.get("error")
              == "物品栏已满（30 件）：「黄铜钥匙」未加入。"
                 "请先在叙事中移除不再持有的物品。"
              and scope_full.proposals == []
              and before_full == snap(store_full),
              brief(rej_full))

        # 无玩家角色
        store_np, _pc_np, items_np, _place_np = make_store(with_pc=False)
        g_np = build_gateway(store_np)
        scope_np = open_scope(g_np, store_np)
        before_np = snap(store_np)
        rej_np = execute(g_np, {"name": NAME}, text="一段正文。")
        check("A07 提案态：无玩家角色拒绝原文、不产提案、零写入",
              rej_np == {"error": "无玩家角色"}
              and scope_np.proposals == []
              and before_np == snap(store_np),
              brief(rej_np))

    # 开关 0 同输入错误原文对照
    with env_switch("0"):
        store0, _pc0, _items0, _place0 = make_store()
        g0 = build_gateway(store0)
        before0 = snap(store0)
        old = [execute(g0, args, text="一段正文。") for _l, args, _ in cases]
        old_scene_store, _p, _i, _pl = make_store(in_scene=False)
        g_s0 = build_gateway(old_scene_store)
        old_scene = execute(g_s0, {"name": NAME}, text="一段正文。")
        old_full_store, _pf, _iff, _plf = make_full_store()
        g_f0 = build_gateway(old_full_store)
        old_full = execute(g_f0, {"name": NAME}, text="一段正文。")
        old_np_store, _pnp, _inp, _plnp = make_store(with_pc=False)
        g_np0 = build_gateway(old_np_store)
        old_np = execute(g_np0, {"name": NAME}, text="一段正文。")
        check("A07 开关 0 同输入错误语义对照（缺参/空名/超帽/未登记）",
              old == res_prop and before0 == snap(store0),
              brief({"old": old, "new": res_prop}))
        check("A07 开关 0 同输入错误语义对照（不在场景/栏满/无角色）",
              old_scene == rej_scene and old_full == rej_full
              and old_np == rej_np,
              brief({"scene": old_scene, "full": old_full, "np": old_np}))


# ============================================================
# A08 静态断言
# ============================================================
def test_a08_static_assertions() -> None:
    print("-- A08 静态断言：只迁移 add_possession / 其他工具不改 / schema 不改 --")
    source = (ROOT / "coc" / "trunk_tools.py").read_text(encoding="utf-8")
    handler = source.split("def add_possession(state, args: dict) -> dict:",
                           1)[1].split("def register_trunk_tools", 1)[0]
    claim = source.split("def _claim_item_owner(", 1)[1].split(
        "def _active_scene_pair", 1)[0]
    builder_block = handler.split("if builder is not None:", 1)[1].split(
        "else:", 1)[0]

    check("A08 trunk 声明数与集中计数一致（add_possession + change_hp）",
          'gateway.set_tool_write_mode("trunk__add_possession", "proposal")'
          in source
          and 'write_mode="proposal"' in source
          and source.count("set_tool_write_mode(")
          == PROPOSAL_TOOL_COUNTS["trunk_tools"],
          brief({"set_tool_write_mode": source.count("set_tool_write_mode("),
                 "expected": PROPOSAL_TOOL_COUNTS["trunk_tools"]}))
    check("A08 current_builder 调用数与集中计数一致（trunk_tools）",
          source.count("tool_proposal.current_builder()")
          == PROPOSAL_TOOL_COUNTS["trunk_tools"]
          and "builder = tool_proposal.current_builder()" in handler,
          brief({"current_builder":
                 source.count("tool_proposal.current_builder()"),
                 "expected": PROPOSAL_TOOL_COUNTS["trunk_tools"]}))
    check("A08 builder 分支：PC possessions 更新 + set_placement 只经 builder",
          "builder.update_entity(pc_id," in handler
          and '{"core": {"possessions": cur_ids}}' in handler
          and "_claim_item_owner(state, pc_id, eid, builder=builder)" in handler
          and 'builder.set_placement(entity_id, owner_kind="holder", '
              'owner_id=pc_id)' in claim,
          brief(builder_block[:360]))
    check("A08 builder 分支证据只经 builder（草稿非空叙事引文 + system_record）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("A08 无 builder 旧路径逐字保留（ensure_owned/transaction/直接 placement）",
          "with state.transaction():" in handler
          and "inventory.ensure_owned(" in handler
          and '_claim_item_owner(state, pc_id, eid)' in handler
          and "entity_model.set_placement(state, entity_id," in claim)
    check("A08 提案分支不调用旧写面/不新增 op（无 ensure_owned/transaction）",
          "ensure_owned" not in builder_block
          and "transaction" not in builder_block
          and "ctx.state" not in builder_block
          and all(token not in builder_block for token in (
              "create_entity", "add_tag", "add_entity_entry",
              "write_foundation", "set_data", "append_event",
              "adjust_count")))
    check("A08 清单登记 coc/trunk_tools.py",
          "coc/trunk_tools.py" in PROPOSAL_TOOL_FILES)
    hits = []
    for folder in ("coc", "modules"):
        for path in (ROOT / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if 'write_mode="proposal"' in text:
                hits.append(f"{folder}/{path.name}")
    check("A08 声明工具集合与集中清单一致（仅有意迁移的文件）",
          sorted(hits) == sorted(PROPOSAL_TOOL_FILES),
          brief({"hits": sorted(hits)}))
    check("A08 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "._events" not in handler)

    store, _pc_id, _items, _place = make_store()
    gateway = build_gateway(store)
    params_by_name = {
        t["function"]["name"]: t["function"]["parameters"]
        for t in gateway.openai_tools()
    }
    params = params_by_name.get(TOOL_NAME, {})
    names = sorted((params or {}).get("properties", {}).keys())
    schema_text = json.dumps(params, ensure_ascii=False)
    check("A08 工具 schema 未扩充（盲 AI：仅 name/reason）",
          names == ["name", "reason"]
          and (params or {}).get("required") == ["name"]
          and "evidence" not in schema_text
          and "system_record" not in schema_text
          and "proposal" not in schema_text,
          brief({"names": names}))
    check("A08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("A08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("物品切片两阶段迁移 trunk__add_possession（trunk_tools）：")
    test_a00_switch_zero_old_path()
    test_a01_a02_proposal_and_commit()
    test_a03_rollback()
    test_a04_read_own_write()
    test_a05_system_record()
    test_a06_owner()
    test_a07_rejections()
    test_a08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
