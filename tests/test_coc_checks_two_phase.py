# -*- coding: utf-8 -*-
"""COC 检定工具两阶段迁移：coc__check / coc__san_check 验收
===============================================================================

设计：``docs/TOOL-TWO-PHASE.md``

覆盖
----
C01 开关 0 / 开关 1 无作用域：旧直接路径逐字兼容（event/SAN 立即落盘；
    骰点/结果/提示/失败信息纪律/解读类加严/返回形状不变）；无 PC 拒绝原文
    两路一致且不产提案；开关 0 无作用域/无提交报告；声明仍为 proposal。
C02 开关 1：提案期不落盘（StateStore 快照不变）；ops 只进作用域账本；
    S6 提交落 event + SAN（公开写口、回执）；回执含 system_record 证据。
C03 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚，event+SAN 同步回退）。
C04 开关 1：读己写（连续 SAN 检定读取前序提案后的 SAN，50→48→46）。
C05 开关 1：system_record 证据（草稿为空仍可提交；混合证据；终稿改写后
    system_record 仍有效、叙事锚点 stale）。
C06 开关 1：owner 审计（coc 工具归 engine；提交写入记 engine 名下、无越权）。
C07 静态断言：只迁移这两支；set_san/set_hp/set_mp 不改；schema 不扩充；
    无私有写口；开关缺省 0。

运行：``python -X utf8 -B tests/test_coc_checks_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观掷骰判定与原子提交，不改判定权/正文；
· 剃刀 / 唯一写口：复用 StateStore 公开写口与 snapshot/restore，不新增 op/写口；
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

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_CHECK = "coc__check"
TOOL_SAN = "coc__san_check"

SUCCESS_HINT = "请严格依据该结果叙事；发现应克制、留余地。"
SAN_HINT = "若 SAN 损失≥5 请描写角色的强烈不安；低 SAN 时可加入错觉与焦虑。"
FAIL_BASE = ("请严格依据该结果叙事。【失败信息纪律】本次检定失败：只允许描写行动过程、"
             "环境静态细节与角色主观感受，不得给出任何内容层面的信息或事件——"
             "NPC 不松口就是真的没有透露，不得借表情、动作或只言片语暗示真相，"
             "也不得出现新的发现或线索。失败的表现是此路不通，而非换一种方式给出答案。")


def interp_hint(skill: str) -> str:
    return (f"【解读类加严】本次为解读类检定（{skill}）失败：你只能描写可直接观察的行为"
            f"（对方做了什么、说了什么），不得给出任何心理判断或动机解读"
            f"——不得写'你感觉到他在隐瞒/他心里另有打算'这类结论；"
            f"解读失败就是解读失败，判断权留给玩家。")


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
def fixed_roll(rules: RulesEngine, roll: int):
    """固定 coc__san_check 的 d100（只影响本次 judge 的 roll_d100 调用）。"""
    had = "roll_d100" in rules.__dict__
    old = rules.__dict__.get("roll_d100")
    rules.roll_d100 = lambda bonus_dice=0, penalty_dice=0, _roll=roll: {
        "roll": _roll, "units": _roll % 10,
        "tens_pool": [(_roll // 10) % 10], "mode": "forced"}
    try:
        yield
    finally:
        if had:
            rules.roll_d100 = old
        else:
            rules.__dict__.pop("roll_d100", None)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(with_pc: bool = True) -> tuple[StateStore, str]:
    store = StateStore()
    store.set_round(1)
    if not with_pc:
        return store, ""
    pc_id = store.create_entity(
        "pc",
        {"core": {"name": "调查员", "san": 50, "hp": 10},
         "rule": {"skills": {"侦查": 60, "聆听": 40, "心理学": 50}}},
        source="test")
    return store, pc_id


def build_gateway(store: StateStore) -> tuple[ToolGateway, RulesEngine]:
    gateway = ToolGateway()
    rules = RulesEngine()
    rules.setup_tools(gateway, store)
    return gateway, rules


def execute(gateway: ToolGateway, tool: str, args: dict,
            text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：coc/trunk 工具无模块 owner → engine。
            with state_access.writer_scope(gateway.writer_of(tool)):
                return await gateway.execute(tool, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-coc", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def san_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["san"])


# ============================================================
# C01 开关 0 / 开关 1 无作用域：旧直接路径与拒绝语义
# ============================================================
def test_c01_switch_zero_and_reject() -> None:
    print("-- C01 开关 0 / 开关 1 无作用域：旧直接路径与拒绝原文 --")
    with env_switch("0"):
        store, pc_id = make_store()
        gateway, rules = build_gateway(store)
        before = snap(store)
        rules.set_forced_roll(17)
        res = execute(gateway, TOOL_CHECK, {"skill": "侦查"})
        after = snap(store)
        ev = store.get_events()[0] if store.get_events() else {}
        check("C01 开关 0：coc__check 旧路径直接落 event（骰点/结果/返回不变）",
              before != after
              and res == {"skill": "侦查", "skill_type": "技能",
                          "skill_value": 60, "roll": 17,
                          "success_level": "困难成功", "success": True,
                          "hint": SUCCESS_HINT}
              and len(store.get_events()) == 1
              and ev.get("actor") == "调查员"
              and ev.get("target") == "规则引擎"
              and ev.get("action") == "侦查检定"
              and ev.get("detail") == "17/60 困难成功"
              and ev.get("round") == 1,
              brief({"res": res, "ev": ev}))

        rules.set_forced_roll(99)
        res_fail = execute(gateway, TOOL_CHECK, {"skill": "侦查"})
        check("C01 开关 0：失败信息纪律原文保留",
              res_fail.get("success") is False
              and res_fail.get("success_level") == "失败"
              and res_fail.get("hint") == FAIL_BASE,
              brief(res_fail))

        rules.set_forced_roll(99)
        res_interp = execute(gateway, TOOL_CHECK, {"skill": "心理学"})
        check("C01 开关 0：解读类失败加严原文保留",
              res_interp.get("success_level") == "失败"
              and res_interp.get("hint") == FAIL_BASE + interp_hint("心理学"),
              brief(res_interp))

        with fixed_roll(rules, 10):
            res_san = execute(gateway, TOOL_SAN, {"loss_success": "2"})
        check("C01 开关 0：coc__san_check 旧路径直接扣 SAN + event",
              res_san == {"roll": 10, "san_before": 50, "loss": 2,
                          "san_after": 48, "success_level": "极难成功",
                          "hint": SAN_HINT}
              and san_of(store, pc_id) == 48
              and store.get_events()[-1].get("action") == "理智检定"
              and store.get_events()[-1].get("detail")
              == "10/50 极难成功 SAN-2",
              brief({"res": res_san, "san": san_of(store, pc_id),
                     "ev": store.get_events()[-1]}))
        check("C01 开关 0：无提案作用域/无提交报告；声明仍为 proposal",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None
              and gateway.write_mode_of(TOOL_CHECK) == "proposal"
              and gateway.write_mode_of(TOOL_SAN) == "proposal")

    with env_switch("1"):
        store2, _pc2 = make_store()
        gateway2, rules2 = build_gateway(store2)
        before2 = snap(store2)
        rules2.set_forced_roll(17)
        res2 = execute(gateway2, TOOL_CHECK, {"skill": "侦查"})
        check("C01 开关 1 无作用域（无 builder）：旧路径直接落 event",
              before2 != snap(store2)
              and res2.get("roll") == 17
              and res2.get("success_level") == "困难成功"
              and len(store2.get_events()) == 1
              and gateway2.current_proposal_scope() is None
              and gateway2.last_commit_report is None,
              brief({"res": res2, "ev": store2.get_events()}))

        empty, _ = make_store(with_pc=False)
        gateway3, _rules3 = build_gateway(empty)
        scope3 = open_scope(gateway3, empty)
        before3 = snap(empty)
        rej_check = execute(gateway3, TOOL_CHECK, {"skill": "侦查"})
        rej_san = execute(gateway3, TOOL_SAN, {"loss_fail": "1d6"})
        exp_check = ("工具 'coc__check' 执行失败："
                     "RuleEngineError: 未找到玩家角色实体")
        exp_san = ("工具 'coc__san_check' 执行失败："
                   "RuleEngineError: 未找到玩家角色实体")
        check("C01 开关 1：无 PC 拒绝原文两路一致且不产提案/不写",
              rej_check == {"error": exp_check}
              and rej_san == {"error": exp_san}
              and snap(empty) == before3
              and scope3.proposals == []
              and store_events(empty) == [],
              brief({"check": rej_check, "san": rej_san,
                     "proposals": len(scope3.proposals)}))


def store_events(store: StateStore) -> list[dict]:
    return store.get_events()


# ============================================================
# C02 开关 1 提案不落盘 + 提交 event+SAN
# ============================================================
def test_c02_proposal_and_commit() -> None:
    print("-- C02 开关 1：提案不落盘 / 提交 event + SAN --")
    with env_switch("1"):
        store, pc_id = make_store()
        gateway, rules = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你仔细检查了房间里的痕迹。"
        before = snap(store)
        rules.set_forced_roll(17)
        res_check = execute(gateway, TOOL_CHECK, {"skill": "侦查"}, text=draft)
        with fixed_roll(rules, 10):
            res_san = execute(gateway, TOOL_SAN, {"loss_success": "2"}, text=draft)
        after = snap(store)
        check("C02 提案期不落盘（StateStore 快照不变、无 event/SAN 变化）",
              before == after and san_of(store, pc_id) == 50
              and store.get_events() == []
              and res_check.get("roll") == 17
              and res_check.get("success_level") == "困难成功"
              and res_san == {"roll": 10, "san_before": 50, "loss": 2,
                              "san_after": 48, "success_level": "极难成功",
                              "hint": SAN_HINT},
              brief({"res_check": res_check, "res_san": res_san}))
        check("C02 提案进入作用域（check: append_event；san: update_entity+append_event）",
              len(scope.proposals) == 2
              and [op.get("op") for op in scope.proposals[0].ops]
              == ["append_event"]
              and scope.proposals[0].ops[0].get("actor") == "调查员"
              and scope.proposals[0].ops[0].get("target") == "规则引擎"
              and scope.proposals[0].ops[0].get("action") == "侦查检定"
              and scope.proposals[0].ops[0].get("detail") == "17/60 困难成功"
              and [op.get("op") for op in scope.proposals[1].ops]
              == ["update_entity", "append_event"]
              and scope.proposals[1].ops[0].get("target") == pc_id
              and scope.proposals[1].ops[0].get("patch")
              == {"core": {"san": 48}}
              and scope.proposals[1].ops[1].get("action") == "理智检定"
              and scope.proposals[1].ops[1].get("detail")
              == "10/50 极难成功 SAN-2"
              and all(p.status == "proposed" for p in scope.proposals)
              and scope.proposals[0].tool == TOOL_CHECK
              and scope.proposals[1].tool == TOOL_SAN,
              brief([p.public() for p in scope.proposals]))
        check("C02 两个提案均有 narrative_quote + system_record 证据",
              all(sorted(a.kind for a in p.evidence)
                  == ["narrative_quote", "system_record"]
                  for p in scope.proposals)
              and all(any(a.kind == "narrative_quote" and a.quote == draft
                          and a.status == "active" for a in p.evidence)
                      for p in scope.proposals)
              and all(any(a.kind == "system_record"
                          and a.record_tool == p.tool
                          and a.record_id == p.intent_id
                          and a.status == "active" for a in p.evidence)
                      for p in scope.proposals),
              brief([a.public() for p in scope.proposals
                     for a in p.evidence]))
        report = gateway.commit_proposals(state=store, final_text=draft)
        check("C02 提交成功（2 笔 committed、无回滚/无 evidence 拒绝）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 2
              and all(p.status == "committed" and p.receipt is not None
                      for p in scope.proposals)
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in report.rejected),
              brief(report.public() if report else None))
        evs = store.get_events()
        check("C02 提交落两条 event（检定 + 理智检定）",
              len(evs) == 2
              and evs[0].get("actor") == "调查员"
              and evs[0].get("target") == "规则引擎"
              and evs[0].get("action") == "侦查检定"
              and evs[0].get("detail") == "17/60 困难成功"
              and evs[1].get("action") == "理智检定"
              and evs[1].get("detail") == "10/50 极难成功 SAN-2"
              and all(e.get("round") == 1 for e in evs),
              brief(evs))
        check("C02 提交落 SAN（core.san 50→48）",
              san_of(store, pc_id) == 48,
              brief(store.get_entity(pc_id)))
        rc = report.committed[0]
        rs = report.committed[1]
        check("C02 回执记录 tool/writer/writes/证据",
              rc.tool == TOOL_CHECK and rs.tool == TOOL_SAN
              and rc.writer == "engine" and rs.writer == "engine"
              and rc.actor == "engine" and rs.actor == "engine"
              and [w.get("op") for w in rc.writes] == ["append_event"]
              and [w.get("op") for w in rs.writes]
              == ["update_entity", "append_event"]
              and rs.writes[0].get("target") == pc_id
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_CHECK
                      for e in rc.evidence)
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_SAN
                      for e in rs.evidence),
              brief({"rc": rc.public(), "rs": rs.public()}))


# ============================================================
# C03 回滚不落盘
# ============================================================
def test_c03_rollback() -> None:
    print("-- C03 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store, pc_id = make_store()
        gateway, rules = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "一段检定后的正文。"
        before = snap(store)
        rules.set_forced_roll(17)
        execute(gateway, TOOL_CHECK, {"skill": "侦查"}, text=draft)
        with fixed_roll(rules, 10):
            execute(gateway, TOOL_SAN, {"loss_success": "2"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("C03 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store) and san_of(store, pc_id) == 50
              and store.get_events() == [] and scope.receipts == {},
              brief({"rep": rep.public() if rep else None,
                     "status": scope.status}))
        check("C03 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        store2, pc2 = make_store()
        gateway2, rules2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "提交后回滚正文。"
        rules2.set_forced_roll(17)
        execute(gateway2, TOOL_CHECK, {"skill": "侦查"}, text=draft2)
        with fixed_roll(rules2, 10):
            execute(gateway2, TOOL_SAN, {"loss_success": "2"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("C03 前置：提交后 event+SAN 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and len(store2.get_events()) == 2
              and san_of(store2, pc2) == 48,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("C03 提交后 restore 回滚：event/SAN 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and store2.get_events() == [] and san_of(store2, pc2) == 50
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# C04 读己写
# ============================================================
def test_c04_read_own_write() -> None:
    print("-- C04 开关 1：同轮读己写（连续 SAN 检定基于前序提案） --")
    with env_switch("1"):
        store, pc_id = make_store()
        gateway, rules = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你盯着那幅画，心跳越来越快。"
        before = snap(store)
        with fixed_roll(rules, 10):
            r1 = execute(gateway, TOOL_SAN, {"loss_success": "2"}, text=draft)
            r2 = execute(gateway, TOOL_SAN, {"loss_success": "2"}, text=draft)
        check("C04 第二次检定读到第一次提案后的 SAN（50→48→46）",
              r1.get("san_before") == 50 and r1.get("san_after") == 48
              and r1.get("success_level") == "极难成功"
              and r2.get("san_before") == 48 and r2.get("san_after") == 46
              and r2.get("success_level") == "困难成功"
              and len(scope.proposals) == 2
              and scope.proposals[0].ops[0].get("patch")
              == {"core": {"san": 48}}
              and scope.proposals[1].ops[0].get("patch")
              == {"core": {"san": 46}},
              brief({"r1": r1, "r2": r2,
                     "ops": [p.ops for p in scope.proposals]}))
        check("C04 读己写只作用于作用域（已提交 StateStore 不变）",
              before == snap(store) and san_of(store, pc_id) == 50
              and store.get_events() == [],
              brief({"san": san_of(store, pc_id),
                     "events": store.get_events()}))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("C04 提交后两条 SAN 提案按序落盘（最终 SAN 46、两条 event）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and san_of(store, pc_id) == 46
              and len(store.get_events()) == 2
              and [e.get("detail") for e in store.get_events()]
              == ["10/50 极难成功 SAN-2", "10/48 困难成功 SAN-2"],
              brief({"san": san_of(store, pc_id),
                     "events": store.get_events(),
                     "rep": rep.public() if rep else None}))


# ============================================================
# C05 system_record 证据
# ============================================================
def test_c05_system_record() -> None:
    print("-- C05 开关 1：system_record 证据（草稿为空/混合/终稿改写） --")
    with env_switch("1"):
        store, _pc_id = make_store()
        gateway, rules = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()
        rules.set_forced_roll(17)
        res = execute(gateway, TOOL_CHECK, {"skill": "侦查"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("C05 草稿为空时提案证据仅有 system_record",
              res.get("roll") == 17 and prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_tool == TOOL_CHECK
              and evid[0].record_id == prop.intent_id
              and bool(prop.intent_id)
              and evid[0].record_id == intent_row.get("intent_id")
              and evid[0].quote == "" and evid[0].status == "active",
              brief({"res": res, "evidence": [a.public() for a in evid],
                     "intent": intent_row}))
        rep = gateway.commit_proposals(
            state=store, final_text="房间里弥漫着灰尘的味道。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("C05 草稿为空仍提交成功（不 evidence_missing）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and len(store.get_events()) == 1
              and store.get_events()[0].get("detail") == "17/60 困难成功",
              brief({"rep": rep.public() if rep else None,
                     "events": store.get_events()}))
        check("C05 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_CHECK
              and ev.get("status") == "active",
              brief(ev))

        store2, _pc2 = make_store()
        gateway2, rules2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "你俯身查看门槛上的划痕。"
        rules2.set_forced_roll(17)
        execute(gateway2, TOOL_CHECK, {"skill": "侦查"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("C05 草稿非空：叙事引文 + system_record 混合证据",
              prop2 is not None
              and sorted(a.kind for a in evid2)
              == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft2
                      and a.status == "active" for a in evid2)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_CHECK
                      and a.record_id == prop2.intent_id
                      and a.status == "active" for a in evid2),
              brief([a.public() for a in evid2]))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("C05 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        store3, _pc3 = make_store()
        gateway3, rules3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "你听见走廊尽头传来脚步声。"
        rules3.set_forced_roll(17)
        execute(gateway3, TOOL_CHECK, {"skill": "侦查"}, text=draft3)
        rep3 = gateway3.commit_proposals(state=store3,
                                         final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("C05 终稿改写：system_record 仍有效、叙事锚点标 stale",
              rep3 is not None and rep3.rolled_back is False
              and len(rep3.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev3)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev3)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors3),
              brief({"ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# C06 owner 审计
# ============================================================
def test_c06_owner() -> None:
    print("-- C06 开关 1：owner 审计（规则工具归 engine） --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store, pc_id = make_store()
            gateway, rules = build_gateway(store)
            scope = open_scope(gateway, store)
            draft = "你在黑暗中屏住呼吸。"
            rules.set_forced_roll(17)
            execute(gateway, TOOL_CHECK, {"skill": "侦查"}, text=draft)
            with fixed_roll(rules, 10):
                execute(gateway, TOOL_SAN, {"loss_success": "1"}, text=draft)
            state_access.take_owner_audit()
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            upd = [r for r in recs if r.get("op") == "update_entity"]
            evt = [r for r in recs if r.get("op") == "append_event"]
            check("C06 工具归属/声明未改（coc 工具无模块 owner → engine）",
                  gateway.writer_of(TOOL_CHECK) is None
                  and gateway.writer_of(TOOL_SAN) is None
                  and gateway.has_tool(TOOL_CHECK)
                  and gateway.has_tool(TOOL_SAN)
                  and gateway.write_mode_of(TOOL_CHECK) == "proposal"
                  and gateway.write_mode_of(TOOL_SAN) == "proposal")
            check("C06 回执 writer/actor/tool 为 engine/tool 名",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 2
                  and all(r.writer == "engine" and r.actor == "engine"
                          for r in rep.committed)
                  and rep.committed[0].tool == TOOL_CHECK
                  and rep.committed[1].tool == TOOL_SAN,
                  brief(rep.public() if rep else None))
            check("C06 SAN update_entity 审计记在 engine 名下（无越权）",
                  len(upd) >= 1
                  and all(r.get("writer") == "engine"
                          and r.get("violation") is False for r in upd),
                  brief(upd))
            check("C06 append_event 审计记在 engine 名下（无越权）",
                  len(evt) >= 2
                  and all(r.get("writer") == "engine"
                          and r.get("violation") is False for r in evt),
                  brief(evt))
            check("C06 owner 硬校验下提交落盘（SAN 49、两条 event）",
                  scope.status == "committed"
                  and san_of(store, pc_id) == 49
                  and len(store.get_events()) == 2,
                  brief({"san": san_of(store, pc_id),
                         "events": store.get_events()}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# C07 静态断言
# ============================================================
def test_c07_static_assertions() -> None:
    print("-- C07 静态断言：只迁移两支 / 其他规则工具不改 / schema 不改 --")
    source = (ROOT / "coc" / "rules_engine.py").read_text(encoding="utf-8")
    check("C07 coc__check/coc__san_check 声明提案模式（仅两支，不改注册位置/source）",
          'gateway.set_tool_write_mode("coc__check", "proposal")' in source
          and 'gateway.set_tool_write_mode("coc__san_check", "proposal")'
              in source
          and source.count("set_tool_write_mode(") == 2
          and source.count("gateway.register_tool(") == 2
          and 'name="coc__check", source="rule", handler=coc_check,' in source
          and 'name="coc__san_check", source="rule", handler=coc_san_check,'
              in source,
          brief({"set_tool_write_mode": source.count("set_tool_write_mode(")}))
    check("C07 不改集中清单口径（源码不含 write_mode=\"proposal\" 字面量）",
          'write_mode="proposal"' not in source)
    check("C07 两支 handler 有 builder 分支且写入只经 builder",
          source.count("builder = tool_proposal.current_builder()") == 2
          and source.count("builder.append_event(") == 2
          and "builder.update_entity(pc[\"id\"], {\"core\": {\"san\": max(0, new_san)}})"
              in source
          and source.count("builder.add_system_record()") == 2
          and source.count("if builder.draft_text:") == 2
          and source.count("builder.add_evidence(builder.draft_text)") == 2
          and "builder.find_entity_by_name(" in source
          and "self._default_pc(builder)" in source)
    check("C07 无 builder 旧路径保留（直接 find/append_event/set_san）",
          'state_store.find_entity_by_name(args.get("_pc_name", "")) '
          'or self._default_pc(state_store)' in source
          and source.count("state_store.append_event(") == 2
          and "self.set_san(pc, new_san)" in source
          and "self._default_pc(builder if builder is not None else state_store)"
              in source)
    check("C07 builder 分支不直写（check/san 各自 builder 在前、旧路径 else）",
          source.count("if builder is not None:\n"
                       "                builder.append_event(") == 1
          and source.count("if builder is not None:\n"
                           "                builder.update_entity(") == 1
          and source.count("else:\n"
                           "                state_store.append_event(") == 1
          and source.count("else:\n"
                           "                self.set_san(pc, new_san)") == 1)
    san_block = source.split("def set_san", 1)[1].split("def set_hp", 1)[0]
    hp_block = source.split("def set_hp", 1)[1].split("def set_mp", 1)[0]
    mp_block = source.split("def set_mp", 1)[1].split("def setup_tools", 1)[0]
    check("C07 其他规则写者（set_san/set_hp/set_mp）未改：无 builder/提案逻辑",
          all("builder" not in block and "tool_proposal" not in block
              for block in (san_block, hp_block, mp_block))
          and 'self._state.update_entity(pc_entity["id"], {"core": core}, '
              'source="rules_engine")' in san_block
          and 'self._state.update_entity(pc_entity["id"], {"core": core}, '
              'source="rules_engine")' in hp_block
          and 'self._state.update_entity(pc_entity["id"], {"core": core}, '
              'source="rules_engine")' in mp_block)
    check("C07 新代码不碰 StateStore 私有成员",
          "_typed_data" not in source and "_events" not in source)

    store, _pc_id = make_store()
    gateway, _rules = build_gateway(store)
    params_by_name = {
        t["function"]["name"]: t["function"]["parameters"]
        for t in gateway.openai_tools()
    }
    check_params = params_by_name.get(TOOL_CHECK, {})
    san_params = params_by_name.get(TOOL_SAN, {})
    check_names = sorted((check_params or {}).get("properties", {}).keys())
    san_names = sorted((san_params or {}).get("properties", {}).keys())
    schema_text = json.dumps(
        {"check": check_params, "san": san_params}, ensure_ascii=False)
    check("C07 工具 schema 未扩充（盲 AI：无 evidence/system_record）",
          check_names == ["bonus_dice", "difficulty", "penalty_dice",
                          "reason", "skill"]
          and (check_params or {}).get("required") == ["skill"]
          and san_names == ["loss_fail", "loss_success", "reason"]
          and (san_params or {}).get("required") == []
          and "system_record" not in schema_text
          and "evidence" not in schema_text,
          brief({"check_names": check_names, "san_names": san_names}))
    check("C07 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("C07 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("COC 检定工具两阶段迁移（coc__check / coc__san_check）：")
    test_c01_switch_zero_and_reject()
    test_c02_proposal_and_commit()
    test_c03_rollback()
    test_c04_read_own_write()
    test_c05_system_record()
    test_c06_owner()
    test_c07_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
