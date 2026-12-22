# -*- coding: utf-8 -*-
"""owner 规则修正（engine 根）测试。

覆盖：
  1. engine 写模块类型合法（owner 字段/声明者集合不变）；
  2. 模块声明者合法（含共声明者）；未声明模块写违规；
  3. 核心类型规则不回归（engine 合法 / 声明即许可 / 未声明模块违规）；
  4. P1 审计按同一规则记录（只记录、不阻断；四键形状不变）；
  5. 事务边界审计 writer 固定 engine（commit/rollback 均不越权），事务内写面仍归原 writer；
  6. 退役声明式表仍为空，不复活。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine import state_access  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"[OK] {name}")
    else:
        FAILURES.append(f"{name}: {detail}")
        print(f"[FAIL] {name}: {detail}")


def _register_modules() -> None:
    state_access.reset_owner_registry()
    state_access.register_module_writes(
        "structured_extraction", ["entity_entry", "extraction"])
    state_access.register_module_writes(
        "entity_scan", ["entity_entry", "entity_scan"])
    state_access.register_module_writes("time_flow", ["clock"])
    state_access.register_module_writes("location_authority", ["entity"])


# ------------------------------------------------------
# 1. engine 根规则：engine 写模块类型合法；owner 视图不变
# ------------------------------------------------------
def test_engine_root_rule() -> None:
    _register_modules()
    try:
        table_before = dict(state_access.owner_table())
        declared_before = {
            t: state_access.declared_owners(t)
            for t in ("entity_entry", "extraction", "clock", "entity")
        }
        check("owner 字段=首个声明者（entity_entry）",
              table_before.get("entity_entry") == "structured_extraction",
              f"table={table_before.get('entity_entry')}")
        check("共声明者集合保留", declared_before["entity_entry"]
              == ("structured_extraction", "entity_scan"),
              f"declared={declared_before['entity_entry']}")

        # 目标类型：engine 写模块类型合法（新旧规则的分界点）
        owner, violation = state_access.check_owner("entity_entry", "engine")
        check("engine 写 entity_entry 合法",
              owner == "structured_extraction" and violation is False,
              f"owner={owner} violation={violation}")
        # writer 省略/为空按 engine 计，同样合法
        owner, violation = state_access.check_owner("entity_entry", None)
        check("无 writer（按 engine）写 entity_entry 合法",
              owner == "structured_extraction" and violation is False,
              f"owner={owner} violation={violation}")
        # 另一模块类型（extraction）engine 同样合法
        owner, violation = state_access.check_owner("extraction", "engine")
        check("engine 写 extraction 合法",
              owner == "structured_extraction" and violation is False,
              f"owner={owner} violation={violation}")

        # 模块声明者合法（含共声明者）
        owner, violation = state_access.check_owner(
            "entity_entry", "structured_extraction")
        check("首声明者 structured_extraction 写 entity_entry 合法",
              owner == "structured_extraction" and violation is False,
              f"owner={owner} violation={violation}")
        owner, violation = state_access.check_owner("entity_entry", "entity_scan")
        check("共声明者 entity_scan 写 entity_entry 合法",
              owner == "structured_extraction" and violation is False,
              f"owner={owner} violation={violation}")

        # 未声明该模块类型的模块写 = 违规
        owner, violation = state_access.check_owner("entity_entry", "time_flow")
        check("未声明模块 time_flow 写 entity_entry 违规",
              owner == "structured_extraction" and violation is True,
              f"owner={owner} violation={violation}")
        owner, violation = state_access.check_owner("clock", "structured_extraction")
        check("未声明模块 structured_extraction 写 clock 违规",
              owner == "time_flow" and violation is True,
              f"owner={owner} violation={violation}")

        # 核心类型不回归：engine 合法；显式声明者合法；其余模块违规
        owner, violation = state_access.check_owner("entity", "engine")
        check("engine 写核心类型 entity 合法",
              owner == "engine" and violation is False,
              f"owner={owner} violation={violation}")
        owner, violation = state_access.check_owner("entity", "location_authority")
        check("声明即许可：location_authority 写 entity 合法",
              owner == "engine" and violation is False,
              f"owner={owner} violation={violation}")
        owner, violation = state_access.check_owner("entity", "time_flow")
        check("未声明核心类型的模块写 entity 违规",
              owner == "engine" and violation is True,
              f"owner={owner} violation={violation}")

        # 未声明/未注册类型：owner 保守归 engine；engine 合法、模块违规
        owner, violation = state_access.check_owner("no_such_module_type", "engine")
        check("未注册类型 owner=engine，engine 写合法",
              owner == "engine" and violation is False,
              f"owner={owner} violation={violation}")
        owner, violation = state_access.check_owner("no_such_module_type", "time_flow")
        check("未注册类型模块写违规",
              owner == "engine" and violation is True,
              f"owner={owner} violation={violation}")

        # engine 写模块类型不改变 owner 字段/声明者集合/只读视图
        check("owner 表不变", dict(state_access.owner_table()) == table_before,
              "owner_table changed")
        declared_after = {
            t: state_access.declared_owners(t)
            for t in ("entity_entry", "extraction", "clock", "entity")
        }
        check("声明者集合不变", declared_after == declared_before,
              f"before={declared_before} after={declared_after}")
        check("退役声明式表仍为空（未复活）",
              state_access.owner_declarations().get("families") == [],
              f"decl={state_access.owner_declarations()}")
    finally:
        state_access.reset_owner_registry()


# ------------------------------------------------------
# 2. P1 审计同一规则（只记录、不阻断；四键形状不变）
# ------------------------------------------------------
def test_p1_audit_engine_root() -> None:
    old_flag = getattr(config, "STATE_OWNER_AUDIT", False)
    old_enforce = getattr(config, "STATE_OWNER_ENFORCE", False)
    try:
        _register_modules()
        config.STATE_OWNER_AUDIT = True
        # 本用例只验证 P1 审计记录（只记录、不阻断）；显式关掉 P2 硬校验，
        # 避免未声明模块的审计写入被 ENFORCE 拦截；结束恢复原值。
        config.STATE_OWNER_ENFORCE = False
        state = StateStore()
        state.register_type("entity_entry", version=1)
        state_access.take_owner_audit()  # 清掉 setup 期记录

        with state_access.writer_scope("engine"):
            state.set_data("entity_entry", "e1", {"name": "A"}, source="test")
        recs = state_access.take_owner_audit()
        check("engine 写模块类型只记录一条", len(recs) == 1, f"recs={recs}")
        if recs:
            r = recs[0]
            check("engine 写模块类型审计四键形状",
                  set(r.keys()) == {"writer", "state_type", "owner", "violation"},
                  f"rec={r}")
            check("engine 写 entity_entry：owner 仍 structured_extraction、不违规",
                  r.get("writer") == "engine"
                  and r.get("state_type") == "entity_entry"
                  and r.get("owner") == "structured_extraction"
                  and r.get("violation") is False,
                  f"rec={r}")
        check("engine 写后值落盘（只记录不阻断）",
              state.get_data("entity_entry", "e1") == {"name": "A"},
              f"value={state.get_data('entity_entry', 'e1')}")

        # 声明者写合法
        with state_access.writer_scope("structured_extraction"):
            state.set_data("entity_entry", "e2", {"name": "B"}, source="test")
        recs = state_access.take_owner_audit()
        check("声明者写模块类型合法",
              len(recs) == 1 and recs[0].get("violation") is False,
              f"recs={recs}")

        # 未声明模块写违规，但仍只记录不阻断
        with state_access.writer_scope("time_flow"):
            state.set_data("entity_entry", "e3", {"name": "C"}, source="test")
        recs = state_access.take_owner_audit()
        check("未声明模块写违规且仍落盘",
              len(recs) == 1 and recs[0].get("violation") is True
              and state.get_data("entity_entry", "e3") == {"name": "C"},
              f"recs={recs}")

        # 扩展写面（record_operation）同一规则：engine 清空模块类型不越权
        with state_access.writer_scope("engine"):
            state.clear_data("entity_entry", source="test")
        recs = state_access.take_owner_audit()
        ops = [r for r in recs if r.get("op") == "clear_data"]
        check("record_operation engine 写模块类型不越权",
              len(ops) == 1 and ops[0].get("violation") is False
              and ops[0].get("owner") == "structured_extraction",
              f"recs={recs}")

        # 未声明模块的同一扩展写面仍记违规
        with state_access.writer_scope("time_flow"):
            state.clear_data("entity_entry", source="test")
        ops = [r for r in state_access.take_owner_audit()
               if r.get("op") == "clear_data"]
        check("record_operation 未声明模块写违规",
              len(ops) == 1 and ops[0].get("violation") is True,
              f"ops={ops}")

        check("退役声明式表仍为空（审计不复活表）",
              state_access.owner_declarations().get("families") == [],
              f"decl={state_access.owner_declarations()}")
    finally:
        config.STATE_OWNER_AUDIT = old_flag
        config.STATE_OWNER_ENFORCE = old_enforce
        state_access.reset_owner_registry()


# ------------------------------------------------------
# 3. 事务边界审计 writer 固定 engine；事务内写面仍归模块
# ------------------------------------------------------
def test_transaction_boundary_audit() -> None:
    old_flag = getattr(config, "STATE_OWNER_AUDIT", False)
    old_enforce = getattr(config, "STATE_OWNER_ENFORCE", False)
    try:
        _register_modules()
        config.STATE_OWNER_AUDIT = True
        # 同 P1 审计：只验证审计归属（含未声明模块写入仍只记录不阻断），
        # 显式关掉 P2 硬校验；结束恢复原值。
        config.STATE_OWNER_ENFORCE = False
        state = StateStore()
        state.register_type("entity_entry", version=1)
        state_access.take_owner_audit()  # 清掉 setup 期记录

        # module writer 开启事务：commit 边界 writer=engine，事务内写入仍归模块
        with state_access.writer_scope("structured_extraction"):
            with state.transaction():
                state.set_data("entity_entry", "tx_ok", {"name": "A"}, source="test")
                with state_access.writer_scope("time_flow"):
                    state.set_data("entity_entry", "tx_bad", {"name": "B"}, source="test")
        recs = state_access.take_owner_audit()
        commits = [r for r in recs if r.get("op") == "transaction_commit"]
        check("commit 边界记录 writer=engine、violation=false",
              len(commits) == 1
              and commits[0].get("writer") == "engine"
              and commits[0].get("state_type") == "engine"
              and commits[0].get("owner") == "engine"
              and commits[0].get("violation") is False,
              f"recs={recs}")
        if commits:
            check("commit 审计字段形状不变",
                  set(commits[0].keys()) == {
                      "writer", "state_type", "owner", "violation",
                      "op", "target", "role"},
                  f"rec={commits[0]}")
        tx_writes = [r for r in recs if r.get("op") is None]
        # set_data 四键记录不带 key，按 writer 区分：structured_extraction 合法、time_flow 违规
        legit = [r for r in tx_writes if r.get("writer") == "structured_extraction"]
        bad = [r for r in tx_writes if r.get("writer") == "time_flow"]
        check("事务内模块写入仍归模块（合法者不动）",
              len(legit) == 1 and legit[0].get("owner") == "structured_extraction"
              and legit[0].get("violation") is False,
              f"recs={tx_writes}")
        check("事务内未声明模块写入仍记违规",
              len(bad) == 1 and bad[0].get("violation") is True,
              f"recs={tx_writes}")
        check("事务内写入落盘（commit 生效）",
              state.get_data("entity_entry", "tx_ok") == {"name": "A"},
              f"value={state.get_data('entity_entry', 'tx_ok')}")

        # module writer 开启事务：rollback 边界 writer=engine、violation=false
        state_access.take_owner_audit()
        try:
            with state_access.writer_scope("structured_extraction"):
                with state.transaction():
                    state.set_data("entity_entry", "tx_rb", {"name": "C"}, source="test")
                    raise RuntimeError("rollback boundary test")
        except RuntimeError:
            pass
        recs = state_access.take_owner_audit()
        rollbacks = [r for r in recs if r.get("op") == "transaction_rollback"]
        check("rollback 边界记录 writer=engine、violation=false",
              len(rollbacks) == 1
              and rollbacks[0].get("writer") == "engine"
              and rollbacks[0].get("state_type") == "engine"
              and rollbacks[0].get("owner") == "engine"
              and rollbacks[0].get("violation") is False,
              f"recs={recs}")
        rb_writes = [r for r in recs if r.get("writer") == "structured_extraction"]
        check("事务内模块写入仍归模块（回滚前记录不动）",
              len(rb_writes) == 1
              and rb_writes[0].get("violation") is False,
              f"recs={recs}")
        check("事务回滚后状态恢复",
              state.get_data("entity_entry", "tx_rb") is None,
              f"value={state.get_data('entity_entry', 'tx_rb')}")
    finally:
        config.STATE_OWNER_AUDIT = old_flag
        config.STATE_OWNER_ENFORCE = old_enforce
        state_access.take_owner_audit()
        state_access.reset_owner_registry()


def main() -> int:
    test_engine_root_rule()
    test_p1_audit_engine_root()
    test_transaction_boundary_audit()
    if FAILURES:
        print(f"RESULT: FAIL ({len(FAILURES)} failures)")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
