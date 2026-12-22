# -*- coding: utf-8 -*-
"""工具两阶段 P1 最小纵向切片测试
====================================================

设计：``docs/TOOL-TWO-PHASE.md`` §八.2 / §九（P1 验收线）

覆盖（仅测试探针工具，不迁移任何生产工具）
------------------------------------------
T01 提案期隔离：探针 create 后已提交 StateStore 快照不变，仅作用域视图可见；
T02 读己写：同作用域先建临时实体再按名字查询命中；
T03 隔离边界：新作用域/新轮看不到未提交提案与临时 ID；
T04 事实 ID 分配：提交时只分配一次真实 ID，temp_to_real 入回执，临时 ID 不进状态；
T05 跨轮临时 ID：下一轮引用上轮临时 ID → 拒绝；
T06 依赖顺序：先建实体后更新（按名字读己写）→ 提交按依赖顺序、解析真实 ID；
T07 依赖失败：A 无证据被拒 → B 连带 dependency_unmet，无部分写入；
T08 循环依赖：A↔B → 整组拒绝 dependency_cycle，不写；
T09 证据有效：引文在最终文本逐字存在 → active 锚点、提交成功、入回执；
T10 证据缺失/陈旧：无证据 → evidence_missing；改写后引文消失 → evidence_stale；
T11 证据重解析：守卫改写但引文仍在终稿 → 终稿新锚点 active、旧锚点 stale；
T12 提交原子性：第二提案应用异常/存档失败 → 恢复快照、无回执；可重试；
T13 回滚幂等：丢弃作用域、已提交状态不变、重复回滚无操作；
T14 重放幂等：同键同内容复用原回执只写一次；同键异内容 idempotency_conflict；
T15 空正文/不允许提交：提案不提交、作用域过期；
T16 开关法：缺省/0 → 旧直接写路径；无提案作用域、无提交报告；
T17 盲 AI：生产工具 schema 形状不变；探针 schema/结果无提案/回执/临时 ID 等内部词；
T19 owner 审计：提案以原 writer 提交，写入记在原工具/模块名下；
T20 目标树卫生（结构断言）：无新增 logs/saves/pyc 写入路径。

运行：``python -X utf8 -B tests/test_tool_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做客观校验（逐字引文/锚点/依赖/幂等）与原子提交，不判叙事；
· AI 判断权保留：提案不预判、不接管；证据失效只拒绝提案，不改写正文；
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 有序度：依赖失败只拒绝相关提案，不半应用、不循环、不阻断本轮；
· 剃刀/唯一写口：复用 StateStore 公开写口与 snapshot/restore，无第二套事务层。
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
# 测试自身保证缺省 0：先清环境再导入 config（与独立进程回归一致）
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from _proposal_tools import (  # noqa: E402
    ROUND1_HOOK_TOOLS, ROUND1_PLAYER_INPUT_HOOK_TOOLS)

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    """本轮测试运行前后对照：logs/saves 运行时文件 + pyc/__pycache__。"""
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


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


def brief(value, limit: int = 260) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def make_store() -> tuple[StateStore, str]:
    store = StateStore()
    pc = store.create_entity("pc", {"core": {"name": "林远", "hp": 10}},
                             source="test")
    store.set_round(1)
    return store, pc


PROBE_NAME = "probe__record"
PROBE_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string"},
        "name": {"type": "string"},
        "note": {"type": "string"},
        "evidence_quote": {"type": "string"},
    },
}


def register_probe(gateway: ToolGateway, state: StateStore, *,
                   name: str = PROBE_NAME, owner: str | None = None) -> str:
    """测试探针（仅测试注册，不进生产工具面）。

    · 提案模式（开关开 + write_mode=proposal）：只经 builder 作用域写口记 ops；
    · 旧路径（开关关 / 未启用）：直接写 StateStore（验证关态逐字旧路径）。
    结果形状保持既有风格（ok/created/found/name），不暴露临时 ID。
    """

    defer_state = {"n": 0}

    def handler(args: dict) -> dict:
        args = args if isinstance(args, dict) else {}
        action = str(args.get("action") or "")
        builder = tool_proposal.current_builder()
        if builder is not None and action == "deferred_create":
            # 模拟时序失败：首次返回既定时序原因（S5 队列），重放时成功建提案
            defer_state["n"] += 1
            if defer_state["n"] == 1:
                return {"ok": False, "reason": "item_not_registered"}
            action = "create"
        if builder is None:
            if action == "create":
                eid = state.create_entity(
                    "npc", {"core": {"name": str(args.get("name") or "甲")}},
                    source="probe")
                return {"ok": True, "created": str(args.get("name") or "甲"),
                        "entity_id": eid}
            return {"ok": True, "mode": "direct"}
        if action == "create":
            nm = str(args.get("name") or "甲")
            builder.create_entity("npc", {"core": {"name": nm}})
            if args.get("evidence_quote"):
                builder.add_evidence(str(args["evidence_quote"]))
            return {"ok": True, "created": nm}
        if action == "read":
            nm = str(args.get("name") or "")
            ent = builder.find_entity_by_name(nm)
            return {"ok": bool(ent), "found": bool(ent), "name": nm}
        if action == "update":
            nm = str(args.get("name") or "")
            ent = builder.find_entity_by_name(nm)
            if ent is None:
                return {"ok": False, "reason": "entity_not_found"}
            builder.update_entity(str(ent.get("id") or ""),
                                  {"core": {"note": str(args.get("note") or "")}})
            if args.get("evidence_quote"):
                builder.add_evidence(str(args["evidence_quote"]))
            return {"ok": True, "name": nm}
        return {"ok": False, "reason": "unknown_action"}

    if owner:
        handler._state_owner = owner      # noqa: SLF001 - 与注册入口既有旁路同款
    gateway.register_tool(name, "测试工具：登记人物或读取/更新其记录",
                          copy.deepcopy(PROBE_SCHEMA), handler, source="test")
    gateway.set_tool_write_mode(name, "proposal")
    return name


def make_gateway(store: StateStore, *, sid: str = "s1", round_no: int = 1,
                 owner: str | None = None) -> ToolGateway:
    gw = ToolGateway()
    register_probe(gw, store, owner=owner)
    gw.begin_round(session_id=sid, round_no=round_no)
    if tool_proposal.two_phase_enabled():
        gw.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gw


def execute(gw: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            return await gw.execute(PROBE_NAME, json.dumps(args, ensure_ascii=False))
        finally:
            round_scope.clear()
    return asyncio.run(_go())


def make_manual_proposal(scope, *, ops, temp_ids=None, deps=None,
                         evidence_quotes=None, draft_text="", key="",
                         tool=PROBE_NAME) -> tool_proposal.ToolProposal:
    revision_id = hashlib.sha256(draft_text.encode("utf-8")).hexdigest()
    anchors = []
    for q in (evidence_quotes or []):
        idx = draft_text.find(q)
        span = [idx, idx + len(q)] if idx >= 0 else None
        anchors.append(tool_proposal.EvidenceAnchor(
            revision_id=revision_id, quote=q, span=span, status="active",
            raw_quote=q, raw_span=span, raw_revision_id=revision_id))
    return tool_proposal.ToolProposal(
        tool=tool, args={"manual": True},
        session_id=scope.session_id, round_no=scope.round_no,
        ops=ops, temp_ids=list(temp_ids or []), deps=list(deps or []),
        evidence=anchors, idempotency_key=key)


# ============================================================
# T16 开关法：缺省/0 旧路径
# ============================================================
def test_switch_off_old_path() -> None:
    print("-- T16 开关法：缺省/0 旧路径 --")
    check("缺省环境 two_phase_enabled()=False",
          tool_proposal.two_phase_enabled() is False)
    check("config.TOOL_TWO_PHASE_ENABLED 缺省 False",
          bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)
    with env_switch("0"):
        store, _pc = make_store()
        gw = make_gateway(store)
        check("开关 0：不创建提案作用域", gw.current_proposal_scope() is None)
        before = json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True)
        res = execute(gw, {"action": "create", "name": "阿青"},
                      text="你遇见阿青。")
        after = json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True)
        check("开关 0：write_mode=proposal 的工具仍走旧直接写（状态立即可见）",
              bool(res.get("ok")) and res.get("entity_id", "").startswith("npc_")
              and before != after,
              brief(res))
        check("开关 0：无提案/无提交报告",
              gw.last_commit_report is None
              and gw.current_proposal_scope() is None)
    with env_switch("1"):
        check("开关 1：two_phase_enabled()=True",
              tool_proposal.two_phase_enabled() is True)


# ============================================================
# T01/T02/T03 提案隔离 + 读己写 + 隔离边界
# ============================================================
def test_proposal_isolation_and_read_own_write() -> None:
    print("-- T01/T02/T03 提案隔离 + 读己写 + 隔离边界 --")
    with env_switch("1"):
        store, _pc = make_store()
        gw = make_gateway(store)
        scope = gw.current_proposal_scope()
        draft = "你遇见了一个叫阿青的姑娘。"
        before = json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True)
        res = execute(gw, {"action": "create", "name": "阿青",
                           "evidence_quote": "你遇见了一个叫阿青的姑娘。"},
                      text=draft)
        after = json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True)
        check("T01 提案期 StateStore 快照不变",
              before == after and res.get("ok") is True, brief(res))
        check("T01 提案记录进入作用域（ops 只进账本）",
              len(scope.proposals) == 1
              and scope.proposals[0].ops[0]["op"] == "create_entity"
              and scope.proposals[0].status == "proposed",
              brief(scope.proposals[0].public()))
        check("T01 临时 ID 只在作用域内（tmp: 格式）",
              scope.proposals[0].temp_ids
              and scope.proposals[0].temp_ids[0].startswith("tmp:"))
        read_back = execute(gw, {"action": "read", "name": "阿青"}, text=draft)
        check("T02 读己写：同作用域按名字查询命中临时实体",
              read_back.get("ok") is True and read_back.get("found") is True,
              brief(read_back))
        check("T02 读取调用不产生提案", len(scope.proposals) == 1)
        fresh = tool_proposal.ProposalScope(session_id="other", round_no=1,
                                            state=store)
        tid = scope.proposals[0].temp_ids[0]
        check("T03 其他作用域/已提交状态看不到临时 ID",
              fresh.get_entity(tid) is None
              and store.get_entity(tid) is None,
              repr(tid))


# ============================================================
# T04/T09/T11 提交 + 真实 ID 映射 + 证据锚点
# ============================================================
def test_commit_id_mapping_and_evidence() -> None:
    print("-- T04/T09/T11 提交 / ID 映射 / 证据重解析 --")
    with env_switch("1"):
        store, _pc = make_store()
        gw = make_gateway(store)
        scope = gw.current_proposal_scope()
        draft = "你注意到桌上有一张泛黄的便条，上面写着熟悉的字迹。"
        res = execute(gw, {"action": "create", "name": "便条",
                           "evidence_quote": "桌上有一张泛黄的便条"},
                      text=draft)
        tid = scope.proposals[0].temp_ids[0]
        # 守卫改写：引文仍在终稿，但上下文/位置变化
        final_text = "你注意到桌上有一张泛黄的便条。后来你把它收进了口袋。"
        report = gw.commit_proposals(state=store, final_text=final_text)
        check("T09 最终文本证据有效 → 提交成功",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1,
              brief(report.public() if report else None))
        receipt = report.committed[0]
        real_id = receipt.temp_to_real.get(tid, "")
        check("T04 提交分配真实 ID 并写入 temp_to_real 回执",
              bool(real_id) and real_id.startswith("npc_")
              and receipt.writes[0]["op"] == "create_entity"
              and receipt.writes[0]["target"] == real_id,
              brief(receipt.public()))
        ent = store.get_entity(real_id) or {}
        check("T04 状态里是真实 ID 实体（临时 ID 不进状态）",
              ((ent.get("data") or {}).get("core") or {}).get("name") == "便条"
              and store.get_entity(tid) is None
              and tid not in json.dumps(store.snapshot(), ensure_ascii=False,
                                        default=str),
              brief(ent))
        check("T04 真实 ID 只分配一次（pc + 1 npc）",
              len([e for e in store.list_entities() if e["type"] == "npc"]) == 1)
        # T11：草稿修订锚点 stale，终稿建立 active 锚点
        prop = scope.proposals[0]
        final_rev_id = hashlib.sha256(final_text.encode("utf-8")).hexdigest()
        raw_active = [a for a in prop.evidence if a.status == "stale"]
        resolved_active = [a for a in prop.resolved_evidence
                           if a.status == "active"]
        check("T11 旧（草稿）锚点置 stale",
              len(raw_active) >= 1 and len(resolved_active) >= 1,
              brief([a.public() for a in prop.evidence]))
        check("T11 终稿重解析锚点 active 且绑定最终修订",
              all(a.revision_id == final_rev_id
                  and final_text[a.span[0]:a.span[1]] == a.quote
                  for a in resolved_active),
              brief([a.public() for a in resolved_active]))
        check("T09 证据进入回执",
              len(receipt.evidence) >= 1
              and receipt.evidence[0]["status"] == "active"
              and receipt.evidence[0]["revision_id"] == final_rev_id,
              brief(receipt.evidence))
        # 同修订（终稿=草稿）：锚点保持 active（不需重定位）
        store2, _ = make_store()
        gw2 = make_gateway(store2, sid="s2")
        scope2 = gw2.current_proposal_scope()
        draft2 = "你看到便条。"
        execute(gw2, {"action": "create", "name": "便条",
                      "evidence_quote": "便条"}, text=draft2)
        rep2 = gw2.commit_proposals(state=store2, final_text=draft2)
        anchors2 = scope2.proposals[0].evidence
        check("T09 终稿=草稿：原始锚点保持 active 且 span 正确",
              rep2 is not None and not rep2.rolled_back
              and len(rep2.committed) == 1
              and anchors2[0].status == "active"
              and draft2[anchors2[0].span[0]:anchors2[0].span[1]] == "便条",
              brief(rep2.public() if rep2 else None))


# ============================================================
# 提案时证据校验 / T10 缺失与陈旧
# ============================================================
def test_evidence_missing_stale_and_proposal_time() -> None:
    print("-- T10 证据缺失/陈旧 + 提案时引文校验 --")
    with env_switch("1"):
        store, _pc = make_store()
        gw = make_gateway(store)
        scope = gw.current_proposal_scope()
        res = execute(gw, {"action": "create", "name": "甲",
                           "evidence_quote": "不存在的引文"},
                      text="你看到桌上有一张便条。")
        check("提案时引文不在草稿 → 立即拒绝，不产生提案",
              bool(res.get("error")) and "evidence_not_in_text" in str(res.get("error"))
              and len(scope.proposals) == 0
              and gw.intent_snapshot()[-1]["status"] == "rejected",
              brief(res))
        # 无证据提案：提交时 evidence_missing
        execute(gw, {"action": "create", "name": "甲"},
                text="你看到桌上有一张便条。")
        rep = gw.commit_proposals(state=store,
                                  final_text="你看到桌上有一张便条。")
        reasons = [r["reason"] for r in rep.rejected]
        check("T10 无证据持久写入 → evidence_missing，无状态写入",
              rep.rolled_back is False and len(rep.committed) == 0
              and "evidence_missing" in reasons
              and len([e for e in store.list_entities()
                       if e["type"] == "npc"]) == 0,
              brief(rep.public()))
        # 证据陈旧：终稿改写后引文消失
        store2, _ = make_store()
        gw2 = make_gateway(store2, sid="s2")
        draft2 = "你看到桌上有一张便条，他拿起了它。"
        execute(gw2, {"action": "create", "name": "便条",
                      "evidence_quote": "便条"}, text=draft2)
        final2 = "你看到桌上空无一物。"
        rep2 = gw2.commit_proposals(state=store2, final_text=final2)
        reasons2 = [r["reason"] for r in rep2.rejected]
        check("T10 守卫改写后引文消失 → evidence_stale，无状态写入",
              len(rep2.committed) == 0 and "evidence_stale" in reasons2
              and len([e for e in store2.list_entities()
                       if e["type"] == "npc"]) == 0,
              brief(rep2.public()))
        check("T10 正文不被程序改写（final2 原样）",
              final2 == "你看到桌上空无一物。")


# ============================================================
# T05/T06 跨轮临时 ID + 依赖顺序
# ============================================================
def test_cross_round_temp_and_dependency_order() -> None:
    print("-- T05 跨轮临时 ID + T06 依赖顺序 --")
    with env_switch("1"):
        store, _pc = make_store()
        gw = make_gateway(store, sid="s1", round_no=1)
        scope1 = gw.current_proposal_scope()
        draft1 = "你遇见了阿青。"
        execute(gw, {"action": "create", "name": "阿青",
                     "evidence_quote": "你遇见了阿青"}, text=draft1)
        tid1 = scope1.proposals[0].temp_ids[0]
        rep1 = gw.commit_proposals(state=store, final_text=draft1)
        real1 = rep1.committed[0].temp_to_real[tid1]
        check("前置：第一轮临时实体提交为真实 ID",
              bool(real1) and store.get_entity(real1) is not None)

        # 第二轮引用上轮临时 ID → temp_id_scope_mismatch
        gw.begin_round(session_id="s1", round_no=2)
        gw.begin_proposal_scope(session_id="s1", round_no=2, state=store)
        scope2 = gw.current_proposal_scope()
        draft2 = "你把信交给阿青。"
        p = make_manual_proposal(
            scope2, draft_text=draft2,
            ops=[{"op": "update_entity", "target": tid1,
                  "patch": {"core": {"note": "收到信"}}}],
            evidence_quotes=["你把信交给阿青"], key="cross-round-key")
        scope2.add_proposal(p)
        rep2 = gw.commit_proposals(state=store, final_text=draft2)
        check("T05 跨轮临时 ID 被拒绝（temp_id_scope_mismatch），不自动新建",
              len(rep2.committed) == 0
              and any(r["reason"] == "temp_id_scope_mismatch"
                      for r in rep2.rejected)
              and "note" not in ((store.get_entity(real1) or {}).get("data") or {})
              .get("core", {}),
              brief(rep2.public()))

        # 第三轮：create + update（按名字读己写）→ 依赖顺序 + 真实 ID 解析
        gw.begin_round(session_id="s1", round_no=3)
        gw.begin_proposal_scope(session_id="s1", round_no=3, state=store)
        scope3 = gw.current_proposal_scope()
        draft3 = "你遇见阿青，并把信交给她。"
        execute(gw, {"action": "create", "name": "阿青",
                     "evidence_quote": "你遇见阿青"}, text=draft3)
        execute(gw, {"action": "update", "name": "阿青", "note": "收到信",
                     "evidence_quote": "并把信交给她"}, text=draft3)
        check("T06 第二提案自动携带对第一提案（临时 ID 归属）的依赖",
              len(scope3.proposals) == 2
              and scope3.proposals[0].proposal_id
              in scope3.proposals[1].deps,
              brief([p.public() for p in scope3.proposals]))
        rep3 = gw.commit_proposals(state=store, final_text=draft3)
        commits3 = rep3.committed
        tid3 = scope3.proposals[0].temp_ids[0]
        real3 = scope3.temp_map.get(tid3, "")
        check("T06 两个提案均提交，顺序 create→update",
              len(commits3) == 2
              and commits3[0].writes[0]["op"] == "create_entity"
              and commits3[1].writes[0]["op"] == "update_entity"
              and commits3[1].writes[0]["target"] == real3,
              brief([r.public() for r in commits3]))
        ent3 = store.get_entity(real3) or {}
        check("T06 更新解析到真实 ID，字段落在真实实体",
              ((ent3.get("data") or {}).get("core") or {}).get("note") == "收到信",
              brief(ent3))


# ============================================================
# T07/T08 依赖失败与循环依赖
# ============================================================
def test_dependency_failure_and_cycle() -> None:
    print("-- T07 依赖失败 + T08 循环依赖 --")
    with env_switch("1"):
        store, _pc = make_store()
        gw = make_gateway(store)
        scope = gw.current_proposal_scope()
        draft = "你遇见阿青。"
        execute(gw, {"action": "create", "name": "阿青"}, text=draft)  # 无证据
        execute(gw, {"action": "update", "name": "阿青", "note": "受伤",
                     "evidence_quote": "你遇见阿青"}, text=draft)
        check("前置：B 依赖 A（A 无证据）",
              len(scope.proposals) == 2
              and scope.proposals[0].proposal_id in scope.proposals[1].deps)
        rep = gw.commit_proposals(state=store, final_text=draft)
        by_prop = {r["proposal_id"]: r["reason"] for r in rep.rejected}
        a_id = scope.proposals[0].proposal_id
        b_id = scope.proposals[1].proposal_id
        check("T07 A 校验失败被拒、B 连带 dependency_unmet，无部分写入",
              len(rep.committed) == 0
              and by_prop.get(a_id) == "evidence_missing"
              and by_prop.get(b_id) == "dependency_unmet"
              and len([e for e in store.list_entities()
                       if e["type"] == "npc"]) == 0,
              brief(rep.public()))

        store2, _ = make_store()
        gw2 = make_gateway(store2, sid="s2")
        scope2 = gw2.current_proposal_scope()
        draft2 = "文本"
        rev_id = hashlib.sha256(draft2.encode("utf-8")).hexdigest()
        tid_a = scope2.allocate_temp_id("npc")
        tid_b = scope2.allocate_temp_id("npc")
        pa = tool_proposal.ToolProposal(
            tool=PROBE_NAME, args={"n": "a"}, session_id="s2", round_no=1,
            ops=[{"op": "create_entity", "temp_id": tid_a, "etype": "npc",
                  "data": {"core": {"name": "甲"}}, "scene_only": False}],
            temp_ids=[tid_a], evidence=[tool_proposal.EvidenceAnchor(
                revision_id=rev_id, quote="文本", span=[0, 2], status="active",
                raw_quote="文本", raw_span=[0, 2], raw_revision_id=rev_id)],
            idempotency_key="cycle-a")
        pb = tool_proposal.ToolProposal(
            tool=PROBE_NAME, args={"n": "b"}, session_id="s2", round_no=1,
            ops=[{"op": "create_entity", "temp_id": tid_b, "etype": "npc",
                  "data": {"core": {"name": "乙"}}, "scene_only": False}],
            temp_ids=[tid_b], evidence=[tool_proposal.EvidenceAnchor(
                revision_id=rev_id, quote="文本", span=[0, 2], status="active",
                raw_quote="文本", raw_span=[0, 2], raw_revision_id=rev_id)],
            idempotency_key="cycle-b")
        pa.deps = [pb.proposal_id]
        pb.deps = [pa.proposal_id]
        scope2.add_proposal(pa)
        scope2.add_proposal(pb)
        rep2 = gw2.commit_proposals(state=store2, final_text=draft2)
        reasons = {r["proposal_id"]: r["reason"] for r in rep2.rejected}
        check("T08 循环依赖整组拒绝 dependency_cycle，不写",
              len(rep2.committed) == 0
              and reasons.get(pa.proposal_id) == "dependency_cycle"
              and reasons.get(pb.proposal_id) == "dependency_cycle"
              and len([e for e in store2.list_entities()
                       if e["type"] == "npc"]) == 0,
              brief(rep2.public()))


# ============================================================
# T12 提交原子性 / 存档失败 / 重试
# ============================================================
def test_commit_atomicity_and_retry() -> None:
    print("-- T12 提交原子性（应用异常 / 存档失败 / 重试） --")
    with env_switch("1"):
        store, _pc = make_store()
        gw = make_gateway(store)
        scope = gw.current_proposal_scope()
        draft = "你遇到两个人。"
        execute(gw, {"action": "create", "name": "甲",
                     "evidence_quote": "你遇到"}, text=draft)
        execute(gw, {"action": "create", "name": "乙",
                     "evidence_quote": "你遇到"}, text=draft)
        check("前置：两个提案",
              len(scope.proposals) == 2)
        orig_create = store.create_entity
        calls = {"n": 0}

        def flaky_create(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("注入：第二提案应用异常")
            return orig_create(*args, **kwargs)

        store.create_entity = flaky_create
        try:
            rep = gw.commit_proposals(state=store, final_text=draft)
        finally:
            store.create_entity = orig_create
        check("T12 应用异常 → 整批恢复、无回执、无部分写入",
              rep.rolled_back is True and rep.error.startswith("RuntimeError")
              and len(rep.committed) == 0
              and len([e for e in store.list_entities()
                       if e["type"] == "npc"]) == 0
              and len(scope.receipts) == 0
              and scope.status == "open"
              and all(p.status == "proposed" for p in scope.proposals),
              brief(rep.public()) + " | " + brief(scope.status))
        rep_retry = gw.commit_proposals(state=store, final_text=draft)
        check("T12 失败后可重试；重试只提交一次",
              rep_retry.rolled_back is False
              and len(rep_retry.committed) == 2
              and len([e for e in store.list_entities()
                       if e["type"] == "npc"]) == 2,
              brief(rep_retry.public()))

        # 存档失败：persist 回调抛错 → 恢复快照、清空回执、可重试
        store2, _ = make_store()
        gw2 = make_gateway(store2, sid="s2")
        scope2 = gw2.current_proposal_scope()
        draft2 = "你遇到阿青。"
        execute(gw2, {"action": "create", "name": "阿青",
                      "evidence_quote": "你遇到阿青"}, text=draft2)
        failed = {"n": 0}

        def bad_persist():
            failed["n"] += 1
            if failed["n"] == 1:
                raise IOError("注入：存档失败")

        rep_fail = gw2.commit_proposals(state=store2, final_text=draft2,
                                        persist=bad_persist)
        check("T12 存档失败 → 恢复提交前快照、清空回执、无状态写入",
              rep_fail.rolled_back is True
              and "存档失败" in rep_fail.error
              and len(rep_fail.committed) == 0
              and len(scope2.receipts) == 0
              and len([e for e in store2.list_entities()
                       if e["type"] == "npc"]) == 0,
              brief(rep_fail.public()))
        rep_ok = gw2.commit_proposals(state=store2, final_text=draft2,
                                      persist=bad_persist)
        check("T12 存档恢复后重试成功且只写一次",
              rep_ok.rolled_back is False and len(rep_ok.committed) == 1
              and len([e for e in store2.list_entities()
                       if e["type"] == "npc"]) == 1,
              brief(rep_ok.public()))


# ============================================================
# T13/T15 回滚幂等 / 空正文不允许提交
# ============================================================
def test_rollback_and_empty_final() -> None:
    print("-- T13 回滚幂等 + T15 空正文/不允许提交 --")
    with env_switch("1"):
        store, _pc = make_store()
        gw = make_gateway(store)
        scope = gw.current_proposal_scope()
        draft = "你遇到阿青。"
        execute(gw, {"action": "create", "name": "阿青",
                     "evidence_quote": "你遇到阿青"}, text=draft)
        before = json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True)
        rep = gw.rollback_proposals(restore=True)
        after = json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True)
        check("T13 生成期回滚：作用域丢弃、提案 expired、状态不变",
              rep is not None and rep.rolled_back is True
              and before == after
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals),
              brief(rep.public()))
        check("T13 回滚清理后无活动作用域",
              gw.current_proposal_scope() is None
              and gw.rollback_proposals(restore=True) is None)
        again = tool_proposal.rollback_scope(scope, restore=True)
        check("T13 重复 rollback_scope 幂等（返回原报告，无操作）",
              again is rep and scope.status == "rolled_back")

        # 空正文：不提交
        store2, _ = make_store()
        gw2 = make_gateway(store2, sid="s2")
        scope2 = gw2.current_proposal_scope()
        execute(gw2, {"action": "create", "name": "阿青",
                      "evidence_quote": "你遇到阿青"}, text=draft)
        empty_rep = gw2.commit_proposals(state=store2, final_text="   ")
        check("T15 最终正文为空 → 不提交、提案过期、状态不变",
              empty_rep.rolled_back is True
              and empty_rep.error == "empty_final_text"
              and len(empty_rep.committed) == 0
              and all(p.status == "expired" for p in scope2.proposals)
              and len([e for e in store2.list_entities()
                       if e["type"] == "npc"]) == 0,
              brief(empty_rep.public()))

        # decision=False：不允许提交
        store3, _ = make_store()
        gw3 = make_gateway(store3, sid="s3")
        scope3 = gw3.current_proposal_scope()
        execute(gw3, {"action": "create", "name": "阿青",
                      "evidence_quote": "你遇到阿青"}, text=draft)
        denied = gw3.commit_proposals(state=store3, final_text=draft,
                                      decision=False)
        check("T15 decision=False（strict 不允许）→ 不提交、状态不变",
              denied.rolled_back is True
              and denied.error == "commit_not_allowed"
              and len(denied.committed) == 0
              and all(p.status == "expired" for p in scope3.proposals)
              and len([e for e in store3.list_entities()
                       if e["type"] == "npc"]) == 0,
              brief(denied.public()))


# ============================================================
# T14 幂等：同键同内容复用 / 同键异内容冲突 / 重复提交
# ============================================================
def test_idempotency() -> None:
    print("-- T14 幂等（同键同内容 / 同键异内容 / 重复提交） --")
    with env_switch("1"):
        # 同键同内容（批内重复）→ 只写一次、复用原回执
        store, _pc = make_store()
        gw = make_gateway(store)
        scope = gw.current_proposal_scope()
        draft = "你遇到阿青。"
        execute(gw, {"action": "create", "name": "阿青",
                     "evidence_quote": "你遇到阿青"}, text=draft)
        p1 = scope.proposals[0]
        p2 = copy.deepcopy(p1)
        p2.proposal_id = "proposal_dup_same"
        p2.status = "proposed"
        p2.receipt = None
        scope.proposals.append(p2)
        scope.temp_owner.setdefault(p2.temp_ids[0], p1.proposal_id)
        rep = gw.commit_proposals(state=store, final_text=draft)
        check("T14 同键同内容：只写一次、复用原回执",
              rep.rolled_back is False and len(rep.committed) == 1
              and p1.status == "committed" and p2.status == "committed"
              and p1.receipt is not None and p2.receipt is not None
              and p1.receipt.receipt_id == p2.receipt.receipt_id
              and len([e for e in store.list_entities()
                       if e["type"] == "npc"]) == 1,
              brief(rep.public()))
        rid = rep.committed[0].receipt_id
        rep_again = gw.commit_proposals(state=store, final_text=draft)
        check("T14 重复提交同作用域返回原回执、不二次写入",
              rep_again is rep and rep_again.committed[0].receipt_id == rid
              and len([e for e in store.list_entities()
                       if e["type"] == "npc"]) == 1,
              brief(rep_again.public()))

        # 同键异内容 → idempotency_conflict，不写入
        store2, _ = make_store()
        gw2 = make_gateway(store2, sid="s2")
        scope2 = gw2.current_proposal_scope()
        execute(gw2, {"action": "create", "name": "甲",
                      "evidence_quote": "你遇到"}, text="你遇到甲。")
        p1b = scope2.proposals[0]
        p2b = copy.deepcopy(p1b)
        p2b.proposal_id = "proposal_dup_conflict"
        p2b.status = "proposed"
        p2b.receipt = None
        p2b.args = {"action": "create", "name": "乙"}
        p2b.ops = [{"op": "create_entity", "temp_id": p1b.temp_ids[0],
                    "etype": "npc", "data": {"core": {"name": "乙"}},
                    "scene_only": False}]
        scope2.proposals.append(p2b)
        rep2 = gw2.commit_proposals(state=store2, final_text="你遇到甲。")
        check("T14 同键异内容：idempotency_conflict，不写入",
              rep2.rolled_back is False and len(rep2.committed) == 1
              and any(r["proposal_id"] == p2b.proposal_id
                      and r["reason"] == "idempotency_conflict"
                      for r in rep2.rejected)
              and len([e for e in store2.list_entities()
                       if e["type"] == "npc"]) == 1,
              brief(rep2.public()))

        # S5 deferred 重放：同一 intent / 同一调用序号 / 同一幂等键进入同一作用域
        store3, _ = make_store()
        gw3 = make_gateway(store3, sid="s3")
        scope3 = gw3.current_proposal_scope()
        draft3 = "你遇见阿青。"
        old_scan = bool(getattr(config, "ENTITY_SCAN_ENABLED", False))
        config.ENTITY_SCAN_ENABLED = True
        try:
            first = execute(gw3, {"action": "deferred_create", "name": "阿青",
                                  "evidence_quote": "你遇见阿青"}, text=draft3)
            check("T14 deferred 首跑：只入队不产生提案、不写状态",
                  str(first.get("reason")) == "item_not_registered"
                  and gw3.intent_snapshot()[-1]["status"] == "deferred"
                  and len(scope3.proposals) == 0
                  and len([e for e in store3.list_entities()
                           if e["type"] == "npc"]) == 0,
                  brief(first))
            round_scope.set_text(draft3)
            try:
                replay = asyncio.run(gw3.replay_deferred(
                    session_id="s3", round_no=1))
            finally:
                round_scope.clear()
            check("T14 S5 重放：同一作用域内重放执行一次并产生提案",
                  replay.get("attempted") == 1 and replay.get("succeeded") == 1
                  and len(scope3.proposals) == 1
                  and len([e for e in store3.list_entities()
                           if e["type"] == "npc"]) == 0,
                  brief(replay))
            rep3 = gw3.commit_proposals(state=store3, final_text=draft3)
            check("T14 重放后提交：只写一次、回执幂等键为原调用键",
                  rep3.rolled_back is False and len(rep3.committed) == 1
                  and len([e for e in store3.list_entities()
                           if e["type"] == "npc"]) == 1
                  and scope3.proposals[0].idempotency_key
                  == rep3.committed[0].idempotency_key,
                  brief(rep3.public()))
        finally:
            config.ENTITY_SCAN_ENABLED = old_scan


# ============================================================
# T19 owner 审计
# ============================================================
def test_owner_attribution() -> None:
    print("-- T19 owner 审计：提交写入沿用 writer --")
    with env_switch("1"):
        store, _pc = make_store()
        state_access.reset_owner_registry()
        state_access.register_module_writes("probe_mod", ("entity",))
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        config.STATE_OWNER_AUDIT = True
        state_access.take_owner_audit()
        try:
            gw = make_gateway(store, sid="sown", owner="probe_mod")
            scope = gw.current_proposal_scope()
            draft = "你遇到阿青。"
            execute(gw, {"action": "create", "name": "阿青",
                         "evidence_quote": "你遇到阿青"}, text=draft)
            prop = scope.proposals[0]
            rep = gw.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            created_recs = [r for r in recs
                            if r.get("op") == "create_entity"]
            check("T19 回执 actor/writer 记原工具归属（probe_mod）",
                  rep.rolled_back is False and len(rep.committed) == 1
                  and prop.writer == "probe_mod"
                  and rep.committed[0].writer == "probe_mod"
                  and rep.committed[0].actor == "probe_mod"
                  and rep.committed[0].tool == PROBE_NAME,
                  brief(rep.committed[0].public() if rep.committed else rep.public()))
            check("T19 StateStore owner 审计记在 probe_mod 名下（非 engine）",
                  len(created_recs) >= 1
                  and created_recs[0].get("writer") == "probe_mod"
                  and created_recs[0].get("violation") is False,
                  brief(created_recs))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            state_access.reset_owner_registry()


# ============================================================
# T17 盲 AI：工具 schema / 结果内部词
# ============================================================
def test_blind_ai_surface() -> None:
    print("-- T17 盲 AI：工具 schema / 结果无内部词 --")
    with env_switch("1"):
        store, _pc = make_store()
        gw = make_gateway(store)
        tools = gw.openai_tools()
        probe = next((t for t in tools if t["function"]["name"] == PROBE_NAME), None)
        check("T17 工具 schema 形状不变（type/function 三键）",
              probe is not None
              and set(probe.keys()) == {"type", "function"}
              and set(probe["function"].keys())
              == {"name", "description", "parameters"},
              brief(probe))
        draft = "你遇到阿青。"
        res_create = execute(gw, {"action": "create", "name": "阿青",
                                  "evidence_quote": "你遇到阿青"}, text=draft)
        res_read = execute(gw, {"action": "read", "name": "阿青"}, text=draft)
        joined = json.dumps(probe, ensure_ascii=False)
        joined += json.dumps(res_create, ensure_ascii=False)
        joined += json.dumps(res_read, ensure_ascii=False)
        leaked = [w for w in ("提案", "提交", "回执", "临时 ID", "两阶段", "tmp:")
                  if w in joined]
        check("T17 探针 schema/结果不含提案/回执/临时 ID 等内部词",
              not leaked, repr(leaked) + " | " + brief([res_create, res_read]))
        check("T17 结果仍是既有 ok/状态键风格",
              res_create.get("ok") is True and res_read.get("ok") is True
              and "created" in res_create and "found" in res_read,
              brief([res_create, res_read]))


# ============================================================
# game_loop S6 接线（整机轮流程，临时 saves，不联网）
# ============================================================
def test_game_loop_s6_integration() -> None:
    print("-- game_loop S6 接入（整机轮流程） --")
    from config import ERROR_HINTS  # noqa: E402
    from engine.llm_client import LLMClient  # noqa: E402
    from coc.assembly import build_coc_engine  # noqa: E402
    from coc.module_registry import MODULE_CLASSES  # noqa: E402

    class ScriptedBackend:
        def __init__(self, actions):
            self.actions = list(actions)

        async def __call__(self, client, messages):
            joined = "\n".join(str(m.get("content") or "") for m in messages)
            if ("请按协议对账" in joined or "定稿对账工" in joined
                    or "记录员" in joined):
                yield {"type": "finish_stop"}
                return
            if not self.actions:
                yield {"type": "finish_stop"}
                return
            action = self.actions.pop(0)
            text = action.get("text")
            if text:
                async for ev in client.emit(text):
                    yield ev
            tcs = action.get("tool_calls")
            if tcs:
                client.collected_tool_calls = list(tcs)
                yield {"type": "finish_tool_calls"}
                return
            yield {"type": "finish_stop"}

    backend = ScriptedBackend([
        {"text": "你注意到桌上有一张泛黄的便条。",
         "tool_calls": [{
             "id": "t1", "name": PROBE_NAME,
             "arguments": json.dumps({
                 "action": "create", "name": "便条",
                 "evidence_quote": "桌上有一张泛黄的便条"},
                 ensure_ascii=False)}]},
        {"text": "你把它收进了口袋。"},
    ])
    with env_switch("1"), tempfile.TemporaryDirectory(
            prefix="tool-two-phase-", ignore_cleanup_errors=True) as tmp:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=backend, error_hints=ERROR_HINTS),
            saves_dir=tmp)
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        engine.get_module("module_config_parser").load_config()
        stats = engine.rules.roll_stats()
        sid = engine.new_game({
            "name": "林远", "age": 27, "gender": "男",
            "bg": "来查访叔父死因的记者",
            "attributes": stats["attributes"],
            "skills": {**engine.rules.cfg["skills"]["defaults"],
                       "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50},
        })
        register_probe(engine.gateway, engine.state)

        async def _go():
            out = []
            async for ev in engine.process_round(sid, "我检查房间"):
                out.append(ev)
            return out

        events = asyncio.run(_go())
        report = engine.gateway.last_commit_report
        kinds = [e.get("type") for e in events]
        check("整机：成功轮收尾（round_end/done，无 error）",
              "round_end" in kinds and "done" in kinds and "error" not in kinds,
              brief(kinds))
        committed_tools = [r.tool for r in (report.committed if report else [])]
        round1_hook_tools = (*ROUND1_HOOK_TOOLS,
                             *ROUND1_PLAYER_INPUT_HOOK_TOOLS)
        tool_committed = [t for t in committed_tools if t == PROBE_NAME]
        hook_committed = [t for t in committed_tools if t in round1_hook_tools]
        expected_tools = [PROBE_NAME, *round1_hook_tools]
        check(f"整机：S6 提交口被调用并提交 {len(expected_tools)} 个提案"
              "（探针工具 + 第1轮钩子子集）",
              report is not None and report.rolled_back is False
              and len(report.committed) == len(expected_tools)
              and tool_committed == [PROBE_NAME]
              and sorted(committed_tools) == sorted(expected_tools)
              and sorted(hook_committed) == sorted(round1_hook_tools),
              brief({"tools": committed_tools,
                     "expected": expected_tools,
                     "report": report.public() if report else None}))
        real_id = ""
        probe_receipt = next(
            (r for r in (report.committed if report else [])
             if r.tool == PROBE_NAME), None)
        if probe_receipt is not None:
            real_id = next(iter(probe_receipt.temp_to_real.values()), "")
        ent = engine.state.get_entity(real_id) if real_id else None
        check("整机：提交后状态里是真实 ID 实体、临时 ID 不残留",
              ent is not None
              and ent["data"]["core"]["name"] == "便条"
              and "tmp:" not in json.dumps(engine.state.snapshot(),
                                           ensure_ascii=False, default=str),
              brief(ent))
        check("整机：存档已落盘（sessions.load 含 assistant 正文）",
              any(m.get("role") == "assistant"
                  for m in ((engine.sessions.load(sid) or {}).get("history") or [])),
              brief((engine.sessions.load(sid) or {}).get("history")))
        check("整机：S6 trace 存在 tool_two_phase_commit",
              any(isinstance(tr, dict)
                  and tr.get("event") == "tool_two_phase_commit"
                  for ev in events for tr in (ev.get("trace") or [])),
              brief([tr for ev in events for tr in (ev.get("trace") or [])][-3:]))
        check("整机：轮末作用域已清理（不泄漏到下一轮）",
              engine.gateway.current_proposal_scope() is None)


def test_game_loop_s6_rollback_paths() -> None:
    """整机：strict 冲突 stash / 异常失败时提案丢弃、已提交状态不变。"""
    print("-- game_loop S6 回滚清理（stash / 异常） --")
    from config import ERROR_HINTS  # noqa: E402
    from engine.llm_client import LLMClient  # noqa: E402
    from coc.assembly import build_coc_engine  # noqa: E402
    from coc.module_registry import MODULE_CLASSES  # noqa: E402
    from coc import dice_offer  # noqa: E402

    class ScriptedBackend:
        def __init__(self, actions):
            self.actions = list(actions)

        async def __call__(self, client, messages):
            joined = "\n".join(str(m.get("content") or "") for m in messages)
            if ("请按协议对账" in joined or "定稿对账工" in joined
                    or "记录员" in joined):
                yield {"type": "finish_stop"}
                return
            if not self.actions:
                yield {"type": "finish_stop"}
                return
            action = self.actions.pop(0)
            if action.get("raise") is not None:
                raise action["raise"]
            text = action.get("text")
            if text:
                async for ev in client.emit(text):
                    yield ev
            tcs = action.get("tool_calls")
            if tcs:
                client.collected_tool_calls = list(tcs)
                yield {"type": "finish_tool_calls"}
                return
            yield {"type": "finish_stop"}

    def _build(backend, tmp):
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=backend, error_hints=ERROR_HINTS),
            saves_dir=tmp)
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        engine.get_module("module_config_parser").load_config()
        stats = engine.rules.roll_stats()
        sid = engine.new_game({
            "name": "林远", "age": 27, "gender": "男",
            "bg": "来查访叔父死因的记者",
            "attributes": stats["attributes"],
            "skills": {**engine.rules.cfg["skills"]["defaults"],
                       "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50},
        })
        return engine, sid

    def _drive(engine, sid):
        async def _go():
            out = []
            async for ev in engine.process_round(sid, "我检查房间"):
                out.append(ev)
            return out
        return asyncio.run(_go())

    def _pc_id(engine):
        return next(str(e["id"]) for e in engine.state.list_entities()
                    if e.get("type") == "pc")

    def _register_legacy_hp(engine):
        pc = _pc_id(engine)

        def legacy(args):
            cur = int(engine.state.get_entity(pc)["data"]["core"]["hp"])
            engine.state.update_entity(pc, {"core": {"hp": cur - 3}},
                                       source="test")
            return {"ok": True}

        engine.gateway.register_tool(
            "gen__legacy_hp", "旧路径直写 HP（两阶段测试对照）",
            {"type": "object", "properties": {}}, legacy, source="test")

    def _offer_tool(engine):
        if engine.gateway.has_tool("coc__offer_dice"):
            return

        def offer(args):
            return dice_offer.open_pending(
                engine.state, engine.rules,
                str((args or {}).get("skill") or "侦查"),
                (args or {}).get("difficulty") or "常规",
                int((args or {}).get("count") or 1),
                str((args or {}).get("reason") or ""), source="test")

        engine.gateway.register_tool(
            "coc__offer_dice", "测试交棒工具",
            {"type": "object", "properties": {}}, offer, source="test")

    # ---- strict 冲突 / stash：提案丢弃、旧直写 HP 被既有事务回滚 ----
    backend_stash = ScriptedBackend([
        {"text": "一阵刺痛从手臂传来，你低头看见血渗了出来。",
         "tool_calls": [
             {"id": "t1", "name": "gen__legacy_hp",
              "arguments": json.dumps({"op": "hp"})},
             {"id": "t2", "name": PROBE_NAME,
              "arguments": json.dumps({
                  "action": "create", "name": "阿青",
                  "evidence_quote": "一阵刺痛从手臂传来"},
                  ensure_ascii=False)},
             {"id": "t3", "name": "coc__offer_dice",
              "arguments": json.dumps({
                  "skill": "侦查", "difficulty": "常规",
                  "count": 1, "reason": "调查"}, ensure_ascii=False)},
         ]},
    ])
    with env_switch("1"), tempfile.TemporaryDirectory(
            prefix="tool-two-phase-stash-",
            ignore_cleanup_errors=True) as tmp:
        engine, sid = _build(backend_stash, tmp)
        _register_legacy_hp(engine)
        _offer_tool(engine)
        register_probe(engine.gateway, engine.state)
        pc = _pc_id(engine)
        hp0 = int(engine.state.get_entity(pc)["data"]["core"]["hp"])
        events = _drive(engine, sid)
        kinds = [e.get("type") for e in events]
        report = engine.gateway.last_commit_report
        sess = engine.sessions.load(sid) or {}
        check("整机 stash：正常收尾（round_end/check_request/done，无 error）",
              "round_end" in kinds and "check_request" in kinds
              and "done" in kinds and "error" not in kinds, brief(kinds))
        check("整机 stash：提案未提交（报告 rolled_back、无回执、实体未写）",
              report is not None and report.rolled_back is True
              and len(report.committed) == 0
              and len([e for e in engine.state.list_entities()
                       if e["type"] == "npc"]) == 0,
              brief(report.public() if report else None))
        check("整机 stash：旧直写 HP 被既有事务回滚",
              int(engine.state.get_entity(pc)["data"]["core"]["hp"]) == hp0,
              repr(engine.state.get_entity(pc)["data"]["core"]["hp"]))
        check("整机 stash：正文不进 history（仍为 stash 路径）",
              not any(m.get("role") == "assistant"
                      for m in (sess.get("history") or [])),
              brief(sess.get("history")))
        check("整机 stash：轮末作用域已清理",
              engine.gateway.current_proposal_scope() is None)

    # ---- 异常失败：提案丢弃、状态不变、错误事件收尾 ----
    backend_fail = ScriptedBackend([
        {"text": "你遇见阿青。",
         "tool_calls": [{
             "id": "t1", "name": PROBE_NAME,
             "arguments": json.dumps({
                 "action": "create", "name": "阿青",
                 "evidence_quote": "你遇见阿青"},
                 ensure_ascii=False)}]},
        {"raise": RuntimeError("注入：生成异常")},
    ])
    with env_switch("1"), tempfile.TemporaryDirectory(
            prefix="tool-two-phase-fail-",
            ignore_cleanup_errors=True) as tmp:
        engine, sid = _build(backend_fail, tmp)
        register_probe(engine.gateway, engine.state)
        events = _drive(engine, sid)
        kinds = [e.get("type") for e in events]
        sess = engine.sessions.load(sid) or {}
        check("整机异常：error 事件收尾，无 round_end/done",
              "error" in kinds and "round_end" not in kinds
              and "done" not in kinds, brief(kinds))
        check("整机异常：提案丢弃、无实体写入、无提交回执",
              len([e for e in engine.state.list_entities()
                   if e["type"] == "npc"]) == 0
              and engine.gateway.current_proposal_scope() is None
              and (engine.gateway.last_commit_report is None
                   or len(engine.gateway.last_commit_report.committed) == 0),
              brief(engine.gateway.last_commit_report.public()
                    if engine.gateway.last_commit_report else None))
        check("整机异常：history 未污染",
              not (sess.get("history") or []), brief(sess.get("history")))


# ============================================================
# 结构/卫生断言
# ============================================================
def test_wiring_and_hygiene() -> None:
    print("-- 接线 / 目标树卫生静态断言 --")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    gw = (ROOT / "engine" / "tool_gateway.py").read_text(encoding="utf-8")
    tp = (ROOT / "engine" / "tool_proposal.py").read_text(encoding="utf-8")
    check("game_loop：轮初建作用域 / S6 提交 / 回滚清理 / 存档后确认",
          all(tok in gl for tok in (
              "begin_proposal_scope", "commit_proposals",
              "rollback_proposals", "finish_proposal_scope")))
    check("game_loop：S6 位于最终文本冻结段之后、history 写入之前",
          gl.find("commit_proposals") < gl.find("if _round_writes_history(round_text, _out_status)"))
    check("gateway：提案分派受 TOOL_TWO_PHASE_ENABLED 控制",
          "two_phase_enabled" in gw and "write_mode_of" in gw
          and 'write_mode_of(name) == "proposal"' in gw)
    check("tool_proposal：提交口只调用 StateStore 公开写口",
          all(tok in tp for tok in ("create_entity", "update_entity",
                                    "set_entity_field", "set_data",
                                    "append_event", "snapshot()", "restore("))
          and "_typed_data" not in tp and "_events" not in tp)
    check("tool_proposal：不 import coc / 不读实例 config",
          "import coc" not in tp and "from coc" not in tp
          and "import config" not in tp)
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（只用临时目录）",
          _TREE_BEFORE is not None and after == _TREE_BEFORE,
          brief({"before": _TREE_BEFORE, "after": after}))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("工具两阶段 P1（最小纵向切片）：")
    test_switch_off_old_path()
    test_proposal_isolation_and_read_own_write()
    test_commit_id_mapping_and_evidence()
    test_evidence_missing_stale_and_proposal_time()
    test_cross_round_temp_and_dependency_order()
    test_dependency_failure_and_cycle()
    test_commit_atomicity_and_retry()
    test_rollback_and_empty_final()
    test_idempotency()
    test_owner_attribution()
    test_blind_ai_surface()
    test_game_loop_s6_integration()
    test_game_loop_s6_rollback_paths()
    test_wiring_and_hygiene()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
