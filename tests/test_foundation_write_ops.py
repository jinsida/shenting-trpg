# -*- coding: utf-8 -*-
"""工具两阶段：write_foundation / get_tags 契约测试
=================================================================

设计：``docs/TOOL-TWO-PHASE.md``

覆盖（仅契约，不迁移生产工具）
------------------------------
F01 提案期隔离：builder.write_foundation 只进 ops，StateStore 快照不变；
F02 读己写：write_foundation 对 world_foundation 可见（作用域 + 同调用内），
    基线回落与默认 layer="global"；
F03 提交落地：提交写 world_foundation + layer，回执 writes 记 op/type/key/layer；
F04 回滚：生成期回滚不落盘；提交后 restore 回滚恢复 value/layer（清 layer 侧表）；
F05 无证据拒绝：write_foundation 提案无证据 → evidence_missing，不写入；
F06 get_tags 委托：Builder.get_tags 委托 scope → StateStore.get_tags（只读）；
F07 静态断言：Builder 提供 write_foundation/get_tags；_apply_ops 只调公开写口。

运行：``python -X utf8 -B tests/test_foundation_write_ops.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做客观校验与原子提交，不判叙事；
· AI 判断权保留：提案不预判、不接管；证据失效只拒绝提案，不改写正文；
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态既有路径不变；
· 剃刀/唯一写口：复用 StateStore.write_foundation / snapshot / restore 公开写口，
  不新增 tag 写 op、不改地基 value 结构。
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


def make_scope(store: StateStore, *, sid: str = "s-found",
               round_no: int = 1) -> tool_proposal.ProposalScope:
    return tool_proposal.ProposalScope(session_id=sid, round_no=round_no,
                                       state=store)


def make_builder(scope: tool_proposal.ProposalScope, *, draft: str,
                 tool: str = "probe__found", writer: str = "",
                 call_seq: int = 1, args: dict | None = None,
                 key: str = "") -> tool_proposal.ProposalBuilder:
    return tool_proposal.ProposalBuilder(
        scope, tool=tool, writer=writer, call_seq=call_seq,
        args=args or {"case": "found"}, draft_text=draft,
        idempotency_key_value=key)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


# ============================================================
# F01/F02 提案期隔离 + 读己写
# ============================================================
def test_proposal_isolated_and_read_own_write() -> None:
    print("-- F01/F02 提案期隔离 + 读己写（world_foundation） --")
    store = make_store()
    store.write_foundation("base_key", "已提交基线", source="test",
                           layer="global")
    before = snap(store)
    scope = make_scope(store, sid="sf1")
    draft = "你在墙上刻下新的记号。"
    b = make_builder(scope, draft=draft, args={"case": "isolation"})
    b.write_foundation("mark", {"text": "第一版"}, layer="module")
    b.write_foundation("mark", {"text": "第二版"}, layer="module")
    after = snap(store)
    check("F01 write_foundation 提案期不落盘（StateStore 快照不变）",
          before == after, brief({"before": before[:120], "after": after[:120]}))
    check("F01 已提交 world_foundation 未被提案覆盖/未新增 key",
          store.get_data("world_foundation", "mark") is None
          and store.get_data("world_foundation", "base_key") == "已提交基线"
          and store.get_foundation_layer("mark") == "global",
          brief(store.list_foundation()))
    p = b.build()
    check("F01 ops 按调用顺序进入提案（记录 key/value/layer）",
          [op["op"] for op in p.ops]
          == ["write_foundation", "write_foundation"]
          and p.ops[0].get("key") == "mark"
          and p.ops[0].get("layer") == "module"
          and p.ops[0].get("value") == {"text": "第一版"}
          and p.status == "proposed",
          brief(p.public()))
    scope.add_proposal(p)
    check("F02 读己写：Builder.get_data(world_foundation) 读到本调用最新值",
          b.get_data("world_foundation", "mark") == {"text": "第二版"},
          brief(b.get_data("world_foundation", "mark")))
    check("F02 读己写：作用域 get_data(world_foundation) 读到提案最新值",
          scope.get_data("world_foundation", "mark") == {"text": "第二版"},
          brief(scope.get_data("world_foundation", "mark")))
    check("F02 读己写：未提案 key 回落已提交基线 / 缺省值",
          b.get_data("world_foundation", "base_key") == "已提交基线"
          and b.get_data("world_foundation", "missing", "缺省") == "缺省",
          brief([b.get_data("world_foundation", "base_key"),
                 b.get_data("world_foundation", "missing", "缺省")]))
    default_store = make_store()
    default_b = make_builder(make_scope(default_store, sid="sf-layer"),
                             draft="d", args={"case": "layer-default"})
    default_b.write_foundation("k", "v")
    default_ops = default_b.build().ops
    check("F02 缺省 layer 为 global",
          len(default_ops) == 1
          and default_ops[0].get("layer") == "global",
          brief(default_ops))
    check("F02 读己写仅作用域可见（其他作用域/已提交看不到）",
          make_scope(store, sid="sf2").get_data("world_foundation", "mark")
          is None
          and store.get_data("world_foundation", "mark") is None)


# ============================================================
# F03 提交落地
# ============================================================
def test_commit_applies_foundation_and_layer() -> None:
    print("-- F03 提交落地：world_foundation + layer + writes --")
    store = make_store()
    scope = make_scope(store, sid="sf3")
    draft = "你把名字刻进石碑。"
    b = make_builder(scope, draft=draft, args={"case": "commit"})
    b.write_foundation("inscription", {"text": "阿青"}, layer="module")
    b.write_foundation("world_prefs", {"theme": "classic"}, layer="global")
    b.add_evidence("你把名字刻进石碑")
    p = b.build()
    scope.add_proposal(p)
    report = tool_proposal.commit_round(scope, draft)
    receipt = report.committed[0] if report.committed else None
    check("F03 提交成功并生成回执",
          report.rolled_back is False and report.error == ""
          and receipt is not None and len(report.committed) == 1,
          brief(report.public()))
    if receipt is None:
        check("F03 回执缺失（后续断言不可达）", False, brief(report.public()))
        return
    check("F03 world_foundation 值落库",
          store.get_data("world_foundation", "inscription")
          == {"text": "阿青"}
          and store.get_data("world_foundation", "world_prefs")
          == {"theme": "classic"},
          brief(store.list_foundation()))
    check("F03 layer 侧表落库（module / global）",
          store.get_foundation_layer("inscription") == "module"
          and store.get_foundation_layer("world_prefs") == "global"
          and store.list_foundation("module") == {"inscription": "module"},
          brief(store.list_foundation()))
    check("F03 回执 writes 记录 op/type/key/layer",
          [w.get("op") for w in receipt.writes]
          == ["write_foundation", "write_foundation"]
          and receipt.writes[0] == {
              "op": "write_foundation", "type": "world_foundation",
              "key": "inscription", "layer": "module"}
          and receipt.writes[1] == {
              "op": "write_foundation", "type": "world_foundation",
              "key": "world_prefs", "layer": "global"},
          brief(receipt.writes))
    check("F03 回执保留 writer/actor/tool 与证据",
          receipt.writer == "engine" and receipt.actor == "engine"
          and receipt.tool == "probe__found"
          and len(receipt.evidence) >= 1
          and receipt.evidence[0].get("status") == "active",
          brief(receipt.public()))
    check("F03 提交后提案态读己写不再遮蔽（读到已提交值）",
          scope.get_data("world_foundation", "inscription")
          == {"text": "阿青"})


# ============================================================
# F04 回滚
# ============================================================
def test_rollback_clears_foundation_layer() -> None:
    print("-- F04 回滚：生成期不落盘 / 提交后 restore 恢复 value+layer --")
    # 生成期回滚
    store = make_store()
    before = snap(store)
    scope = make_scope(store, sid="sf4")
    draft = "你重新合上石板。"
    b = make_builder(scope, draft=draft, args={"case": "rollback-gen"})
    b.write_foundation("temp_key", {"v": 1}, layer="module")
    b.add_evidence("你重新合上石板")
    scope.add_proposal(b.build())
    rep = tool_proposal.rollback_scope(scope, restore=True)
    check("F04 生成期回滚：提案 expired、状态不变、layer 未写入",
          rep is not None and rep.rolled_back is True
          and scope.status == "rolled_back"
          and all(p.status == "expired" for p in scope.proposals)
          and before == snap(store)
          and store.get_data("world_foundation", "temp_key") is None
          and store.get_foundation_layer("temp_key") == "global",
          brief(rep.public() if rep else None))

    # 提交后 restore 回滚：已有 key 的 value + layer 一并回到提交前
    store2 = make_store()
    store2.write_foundation("existing", "旧值", source="test",
                            layer="global")
    before2 = snap(store2)
    scope2 = make_scope(store2, sid="sf5")
    b2 = make_builder(scope2, draft=draft, args={"case": "rollback-post"})
    b2.write_foundation("existing", "新值", layer="module")
    b2.write_foundation("fresh", "新增", layer="module")
    b2.add_evidence("你重新合上石板")
    scope2.add_proposal(b2.build())
    rep_commit = tool_proposal.commit_round(scope2, draft)
    check("F04 前置：提交后 value+layer 已落地",
          rep_commit.rolled_back is False
          and store2.get_data("world_foundation", "existing") == "新值"
          and store2.get_data("world_foundation", "fresh") == "新增"
          and store2.get_foundation_layer("existing") == "module"
          and store2.get_foundation_layer("fresh") == "module"
          and store2.list_foundation("module")
          == {"existing": "module", "fresh": "module"},
          brief(rep_commit.public()))
    rep_rb = tool_proposal.rollback_scope(scope2, restore=True)
    check("F04 提交后 restore 回滚：value/layer 回到提交前、回执清空",
          rep_rb is not None and rep_rb.rolled_back is True
          and rep_rb.error == "rolled_back_after_commit"
          and before2 == snap(store2)
          and store2.get_data("world_foundation", "existing") == "旧值"
          and store2.get_data("world_foundation", "fresh") is None
          and store2.get_foundation_layer("existing") == "global"
          and store2.get_foundation_layer("fresh") == "global"
          and store2.list_foundation("module") == {}
          and scope2.receipts == {}
          and scope2.status == "rolled_back",
          brief(rep_rb.public() if rep_rb else None))
    check("F04 提交后重复回滚幂等（返回原报告，无二次操作）",
          tool_proposal.rollback_scope(scope2, restore=True) is rep_rb
          and before2 == snap(store2))


# ============================================================
# F05 无证据拒绝
# ============================================================
def test_no_evidence_rejected() -> None:
    print("-- F05 无证据拒绝（不绕过 P1） --")
    store = make_store()
    scope = make_scope(store, sid="sf6")
    draft = "你什么也没写。"
    b = make_builder(scope, draft=draft, args={"case": "no-ev"})
    b.write_foundation("k", "v", layer="module")
    b.write_foundation("k2", "v2", layer="global")
    scope.add_proposal(b.build())
    rep = tool_proposal.commit_round(scope, draft)
    check("F05 write_foundation 无证据 → evidence_missing，不写入",
          rep.rolled_back is False and len(rep.committed) == 0
          and any(r["reason"] == "evidence_missing" for r in rep.rejected)
          and store.get_data("world_foundation", "k") is None
          and store.get_data("world_foundation", "k2") is None
          and store.get_foundation_layer("k") == "global"
          and store.list_foundation() == {},
          brief(rep.public()))
    check("F05 拒绝后提案状态为 rejected、无回执",
          all(p.status == "rejected" and p.receipt is None
              for p in scope.proposals),
          brief([p.public() for p in scope.proposals]))


# ============================================================
# F06 get_tags 委托
# ============================================================
def test_get_tags_delegates() -> None:
    print("-- F06 get_tags 委托 scope → StateStore --")
    store = make_store()
    eid = store.create_entity("npc", {"core": {"name": "阿青"}},
                              source="test")
    store.add_tag(eid, "证人", source="test", weight=0.8)
    eid2 = store.create_entity("pc", {"core": {"name": "林远"}},
                               source="test")
    scope = make_scope(store, sid="sf7")
    b = make_builder(scope, draft="你认出了她。", args={"case": "tags"})
    check("F06 StateStore.get_tags 有标签",
          store.get_tags(eid) == [{"tag": "证人", "source": "test",
                                   "weight": 0.8}],
          brief(store.get_tags(eid)))
    check("F06 Builder.get_tags 委托 scope 并返回 StateStore 标签",
          b.get_tags(eid) == store.get_tags(eid)
          and scope.get_tags(eid) == store.get_tags(eid),
          brief({"builder": b.get_tags(eid),
                 "scope": scope.get_tags(eid)}))
    check("F06 无标签实体返回空列表（只读，不新增 tag）",
          b.get_tags(eid2) == [] and store.get_tags(eid2) == []
          and store.entities_with_tag("证人") == [eid],
          brief(store.get_tags(eid2)))
    check("F06 get_tags 不产生写/审计（提案期无 ops）",
          b.build().ops == [] and store.get_tags(eid)
          == [{"tag": "证人", "source": "test", "weight": 0.8}])
    check("F06 无 state 的作用域 get_tags 返回空列表",
          tool_proposal.ProposalScope(session_id="sf8", round_no=1)
          .get_tags(eid) == [])


# ============================================================
# F07 静态断言
# ============================================================
def test_static_ports() -> None:
    print("-- F07 静态断言：写口 / 委托 / 公开写口 / 不碰私有字典 --")
    tp = (ROOT / "engine" / "tool_proposal.py").read_text(encoding="utf-8")
    check("F07 ProposalBuilder 提供 write_foundation / get_tags",
          "def write_foundation(" in tp and "def get_tags(" in tp)
    check("F07 Builder.get_tags 委托 scope.get_tags",
          "return self.scope.get_tags(eid)" in tp)
    check("F07 _apply_ops 调用 StateStore.write_foundation 公开写口",
          '"write_foundation"' in tp
          and "state.write_foundation(" in tp
          and 'source=proposal.tool or "tool_proposal"' in tp
          and "layer=layer" in tp)
    check("F07 writes 记录 op/type/key/layer",
          '"type": "world_foundation"' in tp
          and '"layer": layer' in tp)
    check("F07 不碰 StateStore 私有字典 / 不 import coc / 不读 config",
          "_typed_data" not in tp and "_foundation_layers" not in tp
          and "import coc" not in tp and "from coc" not in tp
          and "import config" not in tp)


def main() -> int:
    print("工具两阶段 foundation 能力（write_foundation / get_tags）：")
    test_proposal_isolated_and_read_own_write()
    test_commit_applies_foundation_and_layer()
    test_rollback_clears_foundation_layer()
    test_no_evidence_rejected()
    test_get_tags_delegates()
    test_static_ports()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
