# -*- coding: utf-8 -*-
"""工具两阶段：实体登记三 op（add_tag / add_entity_entry / set_placement）契约测试

设计：``docs/TOOL-TWO-PHASE.md``

覆盖（仅契约，不迁移生产工具）
------------------------------
E01 提案期隔离：三个 op 只进 ops，StateStore 快照不变；
E02 提交落地：三个 op 经公开写口落库、回执 writes、临时 ID 解析；
E03 回滚：生成期回滚不落盘；提交后 restore 回滚恢复 tags/entries/placement；
E04 tag 幂等：重复 add_tag 只留一条；Builder/Scope get_tags 读己写；
E05 entry 校验：非法 kind / 未注册实体按 entity_model 公开语义拒绝并整批回滚；
E06 placement 合并：只传部分字段时保持原值；非法 ambient 拒绝并回滚；
E07 无证据拒绝：三个 op 仍不绕过 P1（evidence_missing，不写入）；
E08 get_data / 读己写基础：set_data / write_foundation / add_entity_entry 可见，
    提交后不重复叠加；
E09 静态断言：Builder 提供三个写口；_apply_ops 只调公开写口，不碰私有字典。

运行：``python -X utf8 -B tests/test_entity_ops.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做客观校验与原子提交，不判叙事；
· AI 判断权保留：提案不预判、不接管；证据失效只拒绝提案，不改写正文；
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态既有路径不变；
· 剃刀/唯一写口：tag 复用 StateStore.add_tag，条目/坐标复用
  coc.entity_model.add_entry / set_placement 公开写口与 snapshot/restore。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
# 缺省 0：先清环境再导入 config（与独立进程回归一致）
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine import tool_proposal  # noqa: E402
from coc import entity_model  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 300) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def make_store() -> StateStore:
    store = StateStore()
    store.set_round(1)
    return store


def make_scope(store: StateStore, *, sid: str = "s-entity",
               round_no: int = 1) -> tool_proposal.ProposalScope:
    return tool_proposal.ProposalScope(session_id=sid, round_no=round_no,
                                       state=store)


def make_builder(scope: tool_proposal.ProposalScope, *, draft: str,
                 tool: str = "probe__entity", writer: str = "",
                 call_seq: int = 1, args: dict | None = None,
                 key: str = "") -> tool_proposal.ProposalBuilder:
    return tool_proposal.ProposalBuilder(
        scope, tool=tool, writer=writer, call_seq=call_seq,
        args=args or {"case": "entity"}, draft_text=draft,
        idempotency_key_value=key)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


# ============================================================
# E01 提案期隔离
# ============================================================
def test_proposal_isolated() -> None:
    print("-- E01 提案期隔离（三个 op 只进 ops） --")
    store = make_store()
    place = store.create_entity("place", {"core": {"name": "祠堂"}}, source="test")
    npc = store.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    before = snap(store)
    scope = make_scope(store, sid="se1")
    draft = "你翻开名册，在阿青的名字旁做了记号。"
    b = make_builder(scope, draft=draft, args={"case": "isolation"})
    b.add_tag(npc, "关键人物")
    b.add_entity_entry(npc, "identity", "阿青：祠堂守夜人",
                       quote="阿青", source="probe__entity")
    b.set_placement(npc, scene_id=place, importance="major")
    b.add_evidence("你翻开名册")
    after = snap(store)
    check("E01 提案期不落盘（StateStore 快照不变）",
          before == after, brief({"before": before[:120], "after": after[:120]}))
    p = b.build()
    check("E01 ops 按调用顺序进入提案",
          [op["op"] for op in p.ops]
          == ["add_tag", "add_entity_entry", "set_placement"]
          and p.ops[0] == {"op": "add_tag", "target": npc, "tag": "关键人物"}
          and p.ops[1].get("target") == npc
          and p.ops[1].get("kind") == "identity"
          and p.ops[1].get("round") is None
          and p.ops[1].get("quote") == "阿青"
          and p.ops[2].get("kwargs") == {"scene_id": place, "importance": "major"}
          and p.status == "proposed",
          brief(p.public()))
    check("E01 已提交状态未被提案触碰",
          store.get_tags(npc) == []
          and store.get_data("entity_entry", npc) is None
          and (store.get_entity(npc).get("data") or {}).get("placement") is None,
          brief({"tags": store.get_tags(npc),
                 "placed": store.get_entity(npc).get("data")}))


# ============================================================
# E02 提交落地 + 临时 ID 解析 + 回执 writes
# ============================================================
def test_commit_applies_and_resolves_temp_ids() -> None:
    print("-- E02 提交落地 + 临时 ID 解析 + 回执 writes --")
    store = make_store()
    scope = make_scope(store, sid="se2")
    draft = "你在祠堂里记下了阿青的名字。"
    b = make_builder(scope, draft=draft, call_seq=2, args={"case": "commit"})
    place_tmp = b.create_entity("place", {"core": {"name": "祠堂"}},
                                place_type="room")
    npc_tmp = b.create_entity("npc", {"core": {"name": "阿青"}})
    b.add_tag(npc_tmp, "关键人物")
    b.add_entity_entry(npc_tmp, "identity", "阿青：祠堂守夜人",
                       quote="阿青", source="probe__entity")
    b.set_placement(npc_tmp, scene_id=place_tmp, importance="major")
    b.add_evidence(draft)
    p = b.build()
    scope.add_proposal(p)
    report = tool_proposal.commit_round(scope, draft)
    receipt = report.committed[0] if report.committed else None
    check("E02 提交成功并生成回执",
          report.rolled_back is False and report.error == ""
          and receipt is not None and len(report.committed) == 1,
          brief(report.public()))
    if receipt is None:
        check("E02 回执缺失（后续断言不可达）", False, brief(report.public()))
        return
    npc_id = receipt.temp_to_real.get(npc_tmp, "")
    place_id = receipt.temp_to_real.get(place_tmp, "")
    check("E02 临时 ID 在目标与 scene_id 参数中均解析为真实 ID",
          bool(npc_id) and bool(place_id)
          and not npc_id.startswith("tmp:") and not place_id.startswith("tmp:")
          and store.get_entity(npc_id) is not None
          and store.get_entity(place_id) is not None,
          brief(receipt.temp_to_real))
    check("E02 回执 writes 按序记录三个 op（含真实 target/entry_id）",
          [w.get("op") for w in receipt.writes]
          == ["create_entity", "create_entity", "add_tag",
              "add_entity_entry", "set_placement"]
          and receipt.writes[2] == {"op": "add_tag", "target": npc_id,
                                    "tag": "关键人物"}
          and receipt.writes[3] == {"op": "add_entity_entry",
                                    "target": npc_id, "kind": "identity",
                                    "entry_id": f"{npc_id}_e1"}
          and receipt.writes[4].get("target") == npc_id
          and receipt.writes[4].get("placement", {}).get("scene_id") == place_id
          and receipt.writes[4].get("placement", {}).get("importance") == "major"
          and receipt.writes[4].get("placement", {}).get("coord") == place_id
          and receipt.writes[4].get("placement", {}).get("identity_key")
          == f"{place_id}#{npc_id}",
          brief(receipt.writes))
    check("E02 add_tag 落库（source=工具名，weight=1.0）",
          store.get_tags(npc_id) == [{"tag": "关键人物",
                                      "source": "probe__entity",
                                      "weight": 1.0}]
          and store.entities_with_tag("关键人物") == [npc_id],
          brief(store.get_tags(npc_id)))
    entries = entity_model.list_entries(store, npc_id)
    check("E02 add_entity_entry 落库（entry_model 公开读面）",
          len(entries) == 1 and entries[0].get("entry_id") == f"{npc_id}_e1"
          and entries[0].get("kind") == "identity"
          and entries[0].get("content") == "阿青：祠堂守夜人"
          and entries[0].get("quote") == "阿青"
          and entries[0].get("source") == "probe__entity"
          and entries[0].get("round") == 1
          and entries[0].get("valid_from") == 1
          and entries[0].get("valid_to") == 0,
          brief(entries))
    placement = entity_model.get_placement(store, npc_id)
    check("E02 set_placement 落库（scene_id/coord/identity_key）",
          placement.get("importance") == "major"
          and placement.get("scene_id") == place_id
          and placement.get("parent_id") == ""
          and placement.get("coord") == place_id
          and placement.get("identity_key") == f"{place_id}#{npc_id}",
          brief(placement))


# ============================================================
# E03 回滚
# ============================================================
def test_rollback() -> None:
    print("-- E03 回滚：生成期不落盘 / 提交后 restore 恢复 --")
    # 生成期回滚
    store = make_store()
    place = store.create_entity("place", {"core": {"name": "祠堂"}}, source="test")
    npc = store.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    before = snap(store)
    scope = make_scope(store, sid="se3a")
    draft = "你合上名册。"
    b = make_builder(scope, draft=draft, args={"case": "rb-gen"})
    b.add_tag(npc, "线索")
    b.add_entity_entry(npc, "identity", "阿青", quote="名册",
                       source="probe__entity")
    b.set_placement(npc, scene_id=place)
    b.add_evidence("你合上名册")
    scope.add_proposal(b.build())
    rep = tool_proposal.rollback_scope(scope, restore=True)
    check("E03 生成期回滚：提案 expired、状态不变、三写均未落盘",
          rep is not None and rep.rolled_back is True
          and rep.error == "rolled_back"
          and scope.status == "rolled_back"
          and all(p.status == "expired" for p in scope.proposals)
          and before == snap(store)
          and store.get_tags(npc) == []
          and store.get_data("entity_entry", npc) is None
          and (store.get_entity(npc).get("data") or {}).get("placement") is None,
          brief(rep.public() if rep else None))

    # 提交后 restore 回滚
    store2 = make_store()
    entity_model.ensure_types(store2)
    place2 = store2.create_entity("place", {"core": {"name": "祠堂"}},
                                  source="test")
    npc2 = store2.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    store2.add_tag(npc2, "旧标签", source="test")
    entity_model.add_entry(store2, npc2, "identity", "旧条目", source="test",
                           round=1)
    entity_model.set_placement(store2, npc2, scene_id=place2,
                               importance="minor", slot="门口")
    before2 = snap(store2)
    scope2 = make_scope(store2, sid="se3b")
    draft2 = "你翻开名册，在阿青的名字旁做了记号。"
    b2 = make_builder(scope2, draft=draft2, args={"case": "rb-post"})
    b2.add_tag(npc2, "关键人物")
    b2.add_entity_entry(npc2, "identity", "新条目", quote="阿青",
                        source="probe__entity")
    b2.set_placement(npc2, importance="major", slot="大堂")
    b2.add_evidence("你翻开名册")
    scope2.add_proposal(b2.build())
    rep_commit = tool_proposal.commit_round(scope2, draft2)
    check("E03 前置：提交后三写已落地",
          rep_commit.rolled_back is False
          and len(rep_commit.committed) == 1
          and len(store2.get_tags(npc2)) == 2
          and len(entity_model.list_entries(store2, npc2)) == 2
          and entity_model.get_placement(store2, npc2).get("importance")
          == "major"
          and entity_model.get_placement(store2, npc2).get("coord")
          == f"{place2}/大堂",
          brief(rep_commit.public()))
    rep_rb = tool_proposal.rollback_scope(scope2, restore=True)
    check("E03 提交后 restore 回滚：tags/entries/placement 回提交前、回执清空",
          rep_rb is not None and rep_rb.rolled_back is True
          and rep_rb.error == "rolled_back_after_commit"
          and before2 == snap(store2)
          and store2.get_tags(npc2) == [{"tag": "旧标签", "source": "test",
                                         "weight": 1.0}]
          and len(entity_model.list_entries(store2, npc2)) == 1
          and entity_model.list_entries(store2, npc2)[0].get("content")
          == "旧条目"
          and entity_model.get_placement(store2, npc2).get("importance")
          == "minor"
          and entity_model.get_placement(store2, npc2).get("coord")
          == f"{place2}/门口"
          and scope2.receipts == {}
          and scope2.status == "rolled_back",
          brief(rep_rb.public() if rep_rb else None))
    check("E03 提交后重复回滚幂等（返回原报告，无二次操作）",
          tool_proposal.rollback_scope(scope2, restore=True) is rep_rb
          and before2 == snap(store2))


# ============================================================
# E04 tag 幂等 + get_tags 读己写
# ============================================================
def test_tag_idempotent_and_read_own_write() -> None:
    print("-- E04 tag 幂等 + Builder/Scope get_tags 读己写 --")
    store = make_store()
    npc = store.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    scope = make_scope(store, sid="se4")
    draft = "你确认了她的身份。"
    b = make_builder(scope, draft=draft, args={"case": "tag-idem"})
    b.add_tag(npc, "关键人物")
    b.add_tag(npc, "关键人物")
    check("E04 Builder.get_tags 读己写（同调用去重）",
          b.get_tags(npc) == [{"tag": "关键人物",
                               "source": "probe__entity", "weight": 1.0}],
          brief(b.get_tags(npc)))
    check("E04 提案期 StateStore.get_tags 仍为空",
          store.get_tags(npc) == [], brief(store.get_tags(npc)))
    b.add_evidence("你确认了她的身份")
    p = b.build()
    scope.add_proposal(p)
    check("E04 Scope.get_tags 读己写（未拒绝提案去重）",
          scope.get_tags(npc) == [{"tag": "关键人物",
                                   "source": "probe__entity", "weight": 1.0}],
          brief(scope.get_tags(npc)))
    rep = tool_proposal.commit_round(scope, draft)
    check("E04 同 tag 重复提交只留一条（StateStore.add_tag 幂等）",
          rep.rolled_back is False and len(rep.committed) == 1
          and [w.get("op") for w in rep.committed[0].writes]
          == ["add_tag", "add_tag"]
          and store.get_tags(npc) == [{"tag": "关键人物",
                                       "source": "probe__entity",
                                       "weight": 1.0}]
          and store.entities_with_tag("关键人物") == [npc]
          and scope.get_tags(npc) == store.get_tags(npc),
          brief({"tags": store.get_tags(npc),
                 "writes": rep.committed[0].writes if rep.committed else []}))
    scope2 = make_scope(store, sid="se4b")
    b2 = make_builder(scope2, draft=draft, args={"case": "tag-idem-2"})
    b2.add_tag(npc, "关键人物")
    b2.add_evidence("你确认了她的身份")
    scope2.add_proposal(b2.build())
    rep2 = tool_proposal.commit_round(scope2, draft)
    check("E04 跨提案重复 add_tag 仍只有一条标签",
          rep2.rolled_back is False and len(rep2.committed) == 1
          and store.get_tags(npc) == [{"tag": "关键人物",
                                       "source": "probe__entity",
                                       "weight": 1.0}],
          brief({"tags": store.get_tags(npc), "report": rep2.public()}))


# ============================================================
# E05 entry 校验
# ============================================================
def test_entry_validation() -> None:
    print("-- E05 entry 校验：非法 kind / 未注册实体按 entity_model 语义拒绝 --")
    store = make_store()
    entity_model.ensure_types(store)
    npc = store.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    before = snap(store)
    scope = make_scope(store, sid="se5a")
    draft = "你写下一条记录。"
    b = make_builder(scope, draft=draft, args={"case": "entry-invalid"})
    b.add_entity_entry(npc, "bogus_kind", "内容",
                       quote="你写下", source="probe__entity")
    b.add_evidence("你写下一条记录")
    scope.add_proposal(b.build())
    rep = tool_proposal.commit_round(scope, draft)
    check("E05 非法 kind：提交失败、整批回滚、原文保留",
          rep.rolled_back is True and rep.committed == []
          and "ValueError: 未知条目类型 'bogus_kind'" in rep.error
          and before == snap(store)
          and store.get_data("entity_entry", npc) is None
          and scope.proposals[0].status == "proposed"
          and scope.proposals[0].receipt is None,
          brief(rep.public()))

    store2 = make_store()
    entity_model.ensure_types(store2)
    before2 = snap(store2)
    scope2 = make_scope(store2, sid="se5b")
    b2 = make_builder(scope2, draft=draft, args={"case": "entry-missing"})
    b2.add_entity_entry("npc_999", "identity", "内容",
                        quote="你写下", source="probe__entity")
    b2.add_evidence("你写下一条记录")
    scope2.add_proposal(b2.build())
    rep2 = tool_proposal.commit_round(scope2, draft)
    check("E05 未注册实体：引用冲突 ValueError 拒绝并回滚",
          rep2.rolled_back is True and rep2.committed == []
          and "ValueError: 引用冲突：实体 'npc_999' 未注册" in rep2.error
          and before2 == snap(store2),
          brief(rep2.public()))


# ============================================================
# E06 placement 合并
# ============================================================
def test_placement_merge() -> None:
    print("-- E06 placement 合并（entity_model.set_placement 公开语义） --")
    store = make_store()
    place = store.create_entity("place", {"core": {"name": "祠堂"}}, source="test")
    npc = store.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    entity_model.set_placement(store, npc, scene_id=place,
                               importance="major", slot="大堂")
    scope = make_scope(store, sid="se6")
    draft = "你把她从大堂引到偏殿。"
    b = make_builder(scope, draft=draft, args={"case": "placement-merge"})
    b.set_placement(npc, slot="偏殿")
    b.add_evidence("你把她从大堂引到偏殿")
    scope.add_proposal(b.build())
    rep = tool_proposal.commit_round(scope, draft)
    placement = entity_model.get_placement(store, npc)
    check("E06 只给 slot 时保持原 importance/scene_id，只合并坐标",
          rep.rolled_back is False and len(rep.committed) == 1
          and placement.get("importance") == "major"
          and placement.get("scene_id") == place
          and placement.get("parent_id") == ""
          and placement.get("coord") == f"{place}/偏殿"
          and placement.get("identity_key") == f"{place}/偏殿#{npc}"
          and rep.committed[0].writes[0].get("placement", {}).get("coord")
          == f"{place}/偏殿",
          brief({"placement": placement,
                 "report": rep.public()}))

    before = snap(store)
    scope2 = make_scope(store, sid="se6b")
    b2 = make_builder(scope2, draft=draft, args={"case": "placement-invalid"})
    b2.set_placement(npc, importance="ambient")
    b2.add_evidence("你把她从大堂引到偏殿")
    scope2.add_proposal(b2.build())
    rep2 = tool_proposal.commit_round(scope2, draft)
    check("E06 非法 ambient（无 parent）按 entity_model 语义拒绝并回滚",
          rep2.rolled_back is True and rep2.committed == []
          and "ValueError: ambient 必须有 parent_id" in rep2.error
          and before == snap(store)
          and entity_model.get_placement(store, npc).get("importance")
          == "major",
          brief(rep2.public()))


# ============================================================
# E07 无证据拒绝
# ============================================================
def test_no_evidence_rejected() -> None:
    print("-- E07 无证据拒绝（三个 op 不绕过 P1） --")
    store = make_store()
    entity_model.ensure_types(store)
    place = store.create_entity("place", {"core": {"name": "祠堂"}}, source="test")
    npc = store.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    before = snap(store)
    scope = make_scope(store, sid="se7")
    draft = "你没有记录任何东西。"
    b = make_builder(scope, draft=draft, args={"case": "no-ev"})
    b.add_tag(npc, "线索")
    b.add_entity_entry(npc, "identity", "阿青", source="probe__entity")
    b.set_placement(npc, scene_id=place)
    scope.add_proposal(b.build())
    rep = tool_proposal.commit_round(scope, draft)
    check("E07 无证据 → evidence_missing，不写入",
          rep.rolled_back is False and rep.committed == []
          and any(r.get("reason") == "evidence_missing" for r in rep.rejected)
          and all(p.status == "rejected" and p.receipt is None
                  for p in scope.proposals)
          and before == snap(store)
          and store.get_tags(npc) == []
          and store.get_data("entity_entry", npc) is None
          and (store.get_entity(npc).get("data") or {}).get("placement") is None,
          brief(rep.public()))


# ============================================================
# E08 get_data / 读己写基础
# ============================================================
def test_get_data_and_read_own_write() -> None:
    print("-- E08 get_data / 读己写基础（含提交后不重复叠加） --")
    store = make_store()
    entity_model.ensure_types(store)
    store.register_type("probe_notes", version=1,
                        description="实体三 op 测试扩展类型")
    npc = store.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    store.set_data("probe_notes", "base", "已提交", source="test")
    scope = make_scope(store, sid="se8")
    draft = "你写下笔记。"
    b = make_builder(scope, draft=draft, args={"case": "row"})
    b.set_data("probe_notes", "note", "同一调用")
    b.write_foundation("row_key", {"v": 1}, layer="module")
    b.add_entity_entry(npc, "identity", "第一条", source="probe__entity")
    b.add_entity_entry(npc, "alias", "阿青", source="probe__entity")
    b.add_tag(npc, "关键人物")
    b.add_evidence("你写下笔记")
    check("E08 Builder.get_data 读己写（set_data / write_foundation / 默认回落）",
          b.get_data("probe_notes", "note") == "同一调用"
          and b.get_data("world_foundation", "row_key") == {"v": 1}
          and b.get_data("probe_notes", "base") == "已提交"
          and b.get_data("probe_notes", "missing", "缺省") == "缺省",
          brief([b.get_data("probe_notes", "note"),
                 b.get_data("world_foundation", "row_key")]))
    own_entries = b.get_data("entity_entry", npc)
    check("E08 Builder.get_data 读己写（未提交条目按序追加）",
          isinstance(own_entries, dict)
          and [e.get("kind") for e in own_entries.get("entries") or []]
          == ["identity", "alias"]
          and [e.get("entry_id") for e in own_entries.get("entries") or []]
          == [f"{npc}_e1", f"{npc}_e2"],
          brief(own_entries))
    check("E08 提案期 StateStore 未写入 entities/tags/entry_entry",
          store.get_data("entity_entry", npc) is None
          and store.get_tags(npc) == []
          and store.get_data("world_foundation", "row_key") is None)
    p = b.build()
    scope.add_proposal(p)
    scope_entries = scope.get_data("entity_entry", npc)
    check("E08 Scope.get_data / get_tags 读己写",
          isinstance(scope_entries, dict)
          and len(scope_entries.get("entries") or []) == 2
          and scope.get_tags(npc) == [{"tag": "关键人物",
                                       "source": "probe__entity",
                                       "weight": 1.0}],
          brief({"entries": scope_entries, "tags": scope.get_tags(npc)}))
    rep = tool_proposal.commit_round(scope, draft)
    committed_entries = scope.get_data("entity_entry", npc)
    check("E08 提交后读己写不重复叠加（条目仍 2 条、标签仍 1 条）",
          rep.rolled_back is False and len(rep.committed) == 1
          and isinstance(committed_entries, dict)
          and len(committed_entries.get("entries") or []) == 2
          and scope.get_tags(npc) == store.get_tags(npc)
          and len(store.get_tags(npc)) == 1,
          brief({"entries": committed_entries,
                 "tags": store.get_tags(npc)}))


# ============================================================
# E09 静态断言
# ============================================================
def test_static_ports() -> None:
    print("-- E09 静态断言：三个写口 / 公开写口 / 不碰私有字典 --")
    tp = (ROOT / "engine" / "tool_proposal.py").read_text(encoding="utf-8")
    check("E09 ProposalBuilder 提供 add_tag / add_entity_entry / set_placement",
          "def add_tag(" in tp
          and "def add_entity_entry(" in tp
          and "def set_placement(" in tp)
    check("E09 _apply_ops 支持三个 op",
          '"add_tag"' in tp and '"add_entity_entry"' in tp
          and '"set_placement"' in tp)
    check("E09 提交经 StateStore.add_tag 与 entity_model 公开写口",
          "state.add_tag(" in tp
          and "coc.entity_model" in tp
          and ".add_entry(" in tp
          and ".set_placement(state, target, **kwargs)" in tp
          and 'source=proposal.tool or "tool_proposal"' in tp)
    check("E09 回执 writes 记录三个 op",
          '"op": "add_tag"' in tp
          and '"op": "add_entity_entry"' in tp
          and '"op": "set_placement"' in tp
          and '"placement": copy.deepcopy(placement)' in tp)
    check("E09 不碰 StateStore 私有字典 / 不在加载期 import coc / 不读实例 config",
          "_typed_data" not in tp and "_foundation_layers" not in tp
          and "import coc" not in tp and "from coc" not in tp
          and "import config" not in tp)


def main() -> int:
    print("工具两阶段实体登记三 op（add_tag / add_entity_entry / set_placement）：")
    test_proposal_isolated()
    test_commit_applies_and_resolves_temp_ids()
    test_rollback()
    test_tag_idempotent_and_read_own_write()
    test_entry_validation()
    test_placement_merge()
    test_no_evidence_rejected()
    test_get_data_and_read_own_write()
    test_static_ports()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
