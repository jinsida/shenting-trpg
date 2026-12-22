# -*- coding: utf-8 -*-
"""S5 deferred 重放 × 钩子提案同轮集成验证
======================================================

审计来源：审计建议三（S5 重放与钩子提案交互补集成验证）。

覆盖
----
I01 开关 1 / open scope：先创建 hook proposal（system_record 证据）进同一作用域，
    提案期不落盘；
I02 同作用域内 deferred 工具首跑只入队（不产提案、不写状态）；
I03 ``replay_deferred`` 在同一作用域产生第二个提案（hook + replay 两提案），
    不新建作用域/不新建 intent（无重启），提案期状态不变；
I04 一次 ``commit_proposals`` 同时提交两提案：状态落盘（hook event + npc 实体）、
    回执工具集合正确、无拒绝/回滚；
I05 重复提交返回原报告不二次写入（无双提交），作用域与工具集合保持稳定。

运行：``python -X utf8 -B tests/test_s5_replay_hook_integration.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED=1 才进入提案通道，缺省 0 旧路径不变；
· 分工原则 / AI 判断权保留：钩子与工具都只产提案，程序统一提交，不改叙事；
· 唯一写口 / 剃刀：复用既有 ProposalScope / ProposalBuilder / commit_round，
  不新增 op、不新增通用层、不改产品代码；
· 有序度：同轮两提案同批提交；重复提交幂等，不二次写入、不阻断。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (ROOT, TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from engine import tool_proposal  # noqa: E402
# helpers：test_tool_two_phase.py（探针注册 / 开关切换 / 执行 / 快照简报）
from test_tool_two_phase import (  # noqa: E402
    PROBE_NAME, brief, env_switch, execute, make_gateway, make_store)

RESULTS: list[tuple[str, bool, str]] = []

HOOK_MODULE = "probe_hook"
HOOK_NAME = "on_round_end"
HOOK_TOOL = f"hook__{HOOK_MODULE}__{HOOK_NAME}"
SID = "s5-replay-hook"
ROUND = 1
STATE_TYPE = "s5_hook_probe"
STATE_KEY = "hook_mark"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    """对照用：logs/saves 运行时文件 + pyc/__pycache__。"""
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


def _snap(store) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def _npc_names(store) -> list[str]:
    return sorted(str(((e.get("data") or {}).get("core") or {}).get("name") or "")
                  for e in store.list_entities() if e.get("type") == "npc")


# ============================================================
# I01-I05 钩子提案 → deferred 首跑入队 → replay → 一次 commit
# ============================================================
def test_s5_replay_with_hook_same_scope() -> None:
    print("-- S5 deferred 重放 × 钩子提案：同 scope / 一次 commit --")
    with env_switch("1"):
        state_access.reset_owner_registry()
        state_access.register_module_writes(HOOK_MODULE, (STATE_TYPE,))
        store, _pc = make_store()
        store.register_type(STATE_TYPE, version=1,
                            description="S5 replay×hook 集成探针")
        gateway = make_gateway(store, sid=SID, round_no=ROUND)
        scope = gateway.current_proposal_scope()
        draft = "你遇见阿青。"
        old_scan = bool(getattr(config, "ENTITY_SCAN_ENABLED", False))
        config.ENTITY_SCAN_ENABLED = True
        try:
            tools_before = sorted(str(t.get("name") or "")
                                  for t in gateway.list_tools())

            # ---- I01 先创建 hook proposal（system_record）----
            round_scope.set_text(draft)
            try:
                hb = gateway.begin_hook_proposal(
                    module=HOOK_MODULE, hook=HOOK_NAME)
                check("I01 开关1/open scope：hook builder 绑定当前同一作用域",
                      hb is not None and hb.scope is scope
                      and scope.status == "open",
                      brief({"builder": hb is not None}))
                with tool_proposal.bind_builder(hb):
                    hb.set_data(STATE_TYPE, STATE_KEY, True)
                    hb.add_system_record()
                gateway.finish_hook_proposal(hb)
            finally:
                round_scope.clear()
            hook_prop = scope.proposals[0] if scope.proposals else None
            check("I01 hook 提案先入同一作用域（system_record / 提案期不落盘）",
                  len(scope.proposals) == 1
                  and scope.status == "open"
                  and hook_prop is not None
                  and hook_prop.tool == HOOK_TOOL
                  and hook_prop.writer == HOOK_MODULE
                  and hook_prop.intent_id.startswith(
                      f"hook:{HOOK_MODULE}:{HOOK_NAME}:r{ROUND}:")
                  and len(hook_prop.ops) == 1
                  and hook_prop.ops[0].get("op") == "set_data"
                  and hook_prop.ops[0].get("type") == STATE_TYPE
                  and hook_prop.ops[0].get("key") == STATE_KEY
                  and hook_prop.ops[0].get("value") is True
                  and len(hook_prop.evidence) == 1
                  and hook_prop.evidence[0].kind == "system_record"
                  and hook_prop.evidence[0].record_id == hook_prop.intent_id
                  and hook_prop.evidence[0].record_tool == HOOK_TOOL
                  and hook_prop.evidence[0].status == "active"
                  and store.get_data(STATE_TYPE, STATE_KEY) is None,
                  brief(hook_prop.public() if hook_prop else None))
            before_state = _snap(store)

            # ---- I02 deferred 工具首跑只入队 ----
            first = execute(gateway, {
                "action": "deferred_create", "name": "阿青",
                "evidence_quote": "你遇见阿青"}, text=draft)
            intent_row = gateway.intent_snapshot()[-1] \
                if gateway.intent_snapshot() else {}
            deferred_intent_id = str(intent_row.get("intent_id") or "")
            check("I02 deferred 首跑：只入队不产提案、不写状态",
                  str(first.get("reason")) == "item_not_registered"
                  and intent_row.get("status") == "deferred"
                  and intent_row.get("attempts") == 1
                  and bool(deferred_intent_id)
                  and len(scope.proposals) == 1
                  and _snap(store) == before_state
                  and _npc_names(store) == [],
                  brief({"first": first, "intent": intent_row,
                         "proposals": [p.tool for p in scope.proposals]}))

            # ---- I03 replay_deferred 同 scope 产生第二个提案 ----
            round_scope.set_text(draft)
            try:
                replay = asyncio.run(gateway.replay_deferred(
                    session_id=SID, round_no=ROUND))
            finally:
                round_scope.clear()
            replay_prop = scope.proposals[1] if len(scope.proposals) > 1 else None
            intents_after = gateway.intent_snapshot()
            check("I03 replay：同 scope 第二个提案（hook + replay 两提案）",
                  replay.get("attempted") == 1
                  and replay.get("succeeded") == 1
                  and replay.get("failed") == 0
                  and len(scope.proposals) == 2
                  and [p.tool for p in scope.proposals]
                  == [HOOK_TOOL, PROBE_NAME]
                  and replay_prop is not None
                  and replay_prop.status == "proposed"
                  and replay_prop.temp_ids
                  and replay_prop.tool != hook_prop.tool
                  and _snap(store) == before_state
                  and _npc_names(store) == [],
                  brief({"replay": replay,
                         "tools": [p.tool for p in scope.proposals]}))
            check("I03 无重启：同一 scope / 同一 gateway / 重放复用原 intent",
                  gateway.current_proposal_scope() is scope
                  and len(intents_after) == 1
                  and intents_after[0].get("intent_id") == deferred_intent_id
                  and intents_after[0].get("attempts") == 2
                  and intents_after[0].get("status") == "applied"
                  and replay_prop is not None
                  and replay_prop.intent_id == deferred_intent_id,
                  brief({"intents": intents_after,
                         "scope_same": gateway.current_proposal_scope() is scope}))

            # ---- I04 一次 commit 两提案都落盘 ----
            rep = gateway.commit_proposals(state=store, final_text=draft)
            receipts = rep.committed if rep is not None else []
            committed_tools = sorted(str(r.tool) for r in receipts)
            hook_receipt = next((r for r in receipts if r.tool == HOOK_TOOL),
                                None)
            tool_receipt = next((r for r in receipts if r.tool == PROBE_NAME),
                                None)
            check("I04 一次 commit：hook + replay 两提案都落盘（无拒绝/回滚）",
                  rep is not None and rep.rolled_back is False
                  and rep.error == ""
                  and len(receipts) == 2
                  and rep.rejected == []
                  and scope.status == "committed"
                  and all(p.status == "committed" for p in scope.proposals),
                  brief(rep.public() if rep else None))
            check("I04 状态落盘：hook 状态 + replay npc 实体各写一次",
                  store.get_data(STATE_TYPE, STATE_KEY) is True
                  and _npc_names(store) == ["阿青"]
                  and hook_receipt is not None
                  and [w.get("op") for w in hook_receipt.writes]
                  == ["set_data"]
                  and hook_receipt.writer == HOOK_MODULE
                  and hook_receipt.actor == HOOK_MODULE
                  and any(e.get("kind") == "system_record"
                          and e.get("status") == "active"
                          for e in hook_receipt.evidence)
                  and tool_receipt is not None
                  and [w.get("op") for w in tool_receipt.writes]
                  == ["create_entity"]
                  and len(tool_receipt.temp_to_real) == 1
                  and "tmp:" not in _snap(store),
                  brief({"hook_state": store.get_data(STATE_TYPE, STATE_KEY),
                         "npc": _npc_names(store),
                         "receipts": [r.public() for r in receipts]}))
            check("I04 工具集合：提交集合 = {hook, replay}，注册工具表未变",
                  committed_tools == sorted([HOOK_TOOL, PROBE_NAME])
                  and sorted(str(t.get("name") or "")
                             for t in gateway.list_tools()) == tools_before
                  and len(tools_before) == 1
                  and PROBE_NAME in tools_before,
                  brief({"committed": committed_tools,
                         "registered": tools_before}))

            # ---- I05 无重启 / 无双提交：重复 commit 幂等 ----
            state_after_commit = _snap(store)
            rep_again = gateway.commit_proposals(state=store, final_text=draft)
            check("I05 重复 commit：返回原报告，不二次写入（无双提交）",
                  rep_again is rep
                  and scope.report is rep
                  and scope.status == "committed"
                  and gateway.current_proposal_scope() is scope
                  and _snap(store) == state_after_commit
                  and len(_npc_names(store)) == 1
                  and store.get_data(STATE_TYPE, STATE_KEY) is True
                  and len(scope.receipts) == 2,
                  brief({"same_report": rep_again is rep,
                         "npc": _npc_names(store),
                         "hook_state": store.get_data(STATE_TYPE, STATE_KEY)}))
            check("I05 无重启：session/round 未更换、无新 intent/提案",
                  rep is not None and rep.session_id == SID
                  and rep.round_no == ROUND
                  and len(gateway.intent_snapshot()) == 1
                  and len(scope.proposals) == 2
                  and scope.session_id == SID
                  and scope.round_no == ROUND,
                  brief({"session": rep.session_id if rep else "",
                         "round": rep.round_no if rep else None,
                         "intents": len(gateway.intent_snapshot())}))
        finally:
            config.ENTITY_SCAN_ENABLED = old_scan
            state_access.reset_owner_registry()


def main() -> int:
    before = _tree_runtime_files()
    print("S5 deferred 重放 × 钩子提案集成（同轮同作用域）：")
    test_s5_replay_with_hook_same_scope()
    after = _tree_runtime_files()
    check("目标树卫生：本次测试不新增 logs/saves/pyc",
          after == before, brief({"before": before, "after": after}))
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
