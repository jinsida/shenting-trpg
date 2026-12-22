# -*- coding: utf-8 -*-
"""owner 硬校验 P2（opt-in，默认关闭）测试。

覆盖：
  1. ENFORCE=0 回归：全部写面不拒绝、行为不变；AUDIT 可独立开启；
  2. engine 根：engine 写 core / module 类型与核心控制面通过；
  3. 模块声明：写已声明类型（含共声明/声明核心类型）通过；
  4. 未声明 / 跨模块：全部写面写前拒绝，不写状态、不追加该次 owner 审计；
  5. 控制面 delete_entity/set_round/reset/restore 仅 engine；
  6. source 伪造不影响判定；
  7. 事务内各写面按原 writer 独立判定；
  8. P1 record_operation 与 P2 enforce_write 共用同一判定。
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
    # 模块类型 alpha_type 由 owner_mod 首声明、co_mod 共声明（共声明都合法）
    state_access.register_module_writes("owner_mod", ["alpha_type", "clock"])
    state_access.register_module_writes("co_mod", ["alpha_type"])
    # 显式声明核心类型（声明即许可）
    state_access.register_module_writes(
        "core_mod", ["entity", "tag", "event_log", "world_foundation"])
    # 只声明自己的模块类型：其余写面均为未声明/跨模块
    state_access.register_module_writes("intruder", ["beta_type"])


def _make_state() -> StateStore:
    state = StateStore()
    state.register_type("alpha_type", version=1)
    state.register_type("beta_type", version=1)
    state.register_type("clock", version=1)
    return state


def _set_flags(enforce: bool, audit: bool):
    old = (getattr(config, "STATE_OWNER_ENFORCE", False),
           getattr(config, "STATE_OWNER_AUDIT", False))
    config.STATE_OWNER_ENFORCE = enforce
    config.STATE_OWNER_AUDIT = audit
    return old


def _restore(old) -> None:
    config.STATE_OWNER_ENFORCE, config.STATE_OWNER_AUDIT = old
    state_access.take_owner_audit()
    state_access.reset_owner_registry()


# ------------------------------------------------------
# 1. ENFORCE=0 回归 + AUDIT 可独立
# ------------------------------------------------------
def test_enforce_off_regression() -> None:
    old = _set_flags(False, False)
    try:
        _register_modules()
        state = _make_state()
        raised = None
        try:
            with state_access.writer_scope("intruder"):
                state.register_type("new_type", version=1)
                eid = state.create_entity("item", {"core": {"name": "Lamp"}})
                state.update_entity(eid, {"core": {"name": "Lamp2"}})
                state.set_entity_field(eid, "pool_card_id", "card-1")
                state.add_tag(eid, "tag_a")
                state.reinforce_tag(eid, "tag_a", amount=1.0)
                state.remove_tag(eid, "tag_a")
                state.append_event("actor", "target", "act", "detail")
                state.set_data("alpha_type", "k", {"v": 1})
                state.clear_data("alpha_type")
                state.write_foundation("fkey", {"v": 2}, layer="module")
                state.set_round(7)
                snap = state.snapshot()
                state.restore(snap)
                state.delete_entity(eid)
        except Exception as exc:  # noqa: BLE001
            raised = exc

        check("ENFORCE=0 未声明模块写全写面不抛",
              raised is None, f"raised={raised!r}")
        check("ENFORCE=0 register_type 落盘",
              "new_type" in state.list_types(), f"types={list(state.list_types())}")
        check("ENFORCE=0 write_foundation 值/层落盘",
              state.get_data("world_foundation", "fkey") == {"v": 2}
              and state.get_foundation_layer("fkey") == "module",
              f"val={state.get_data('world_foundation', 'fkey')} "
              f"layer={state.get_foundation_layer('fkey')}")
        check("ENFORCE=0 set_round/restore 落盘",
              state.get_round() == 7, f"round={state.get_round()}")
        check("ENFORCE=0 delete_entity 落盘",
              state.get_entity(eid) is None, "entity still exists")
        check("ENFORCE=0 无 owner 审计记录",
              state_access.take_owner_audit() == [], "audit not empty")
    finally:
        _restore(old)


def test_audit_independent() -> None:
    old = _set_flags(False, True)
    try:
        _register_modules()
        state = _make_state()
        state_access.take_owner_audit()

        with state_access.writer_scope("intruder"):
            state.set_data("alpha_type", "k", 1, source="engine")
        recs = state_access.take_owner_audit()
        check("ENFORCE=0 AUDIT=1 不阻断且记录",
              len(recs) == 1, f"recs={recs}")
        if recs:
            r = recs[0]
            check("ENFORCE=0 AUDIT=1 set_data 四键形状不变",
                  set(r.keys()) == {"writer", "state_type", "owner", "violation"},
                  f"rec={r}")
            check("ENFORCE=0 AUDIT=1 越权仍只记录",
                  r.get("writer") == "intruder"
                  and r.get("state_type") == "alpha_type"
                  and r.get("owner") == "owner_mod"
                  and r.get("violation") is True,
                  f"rec={r}")

        eid = state.create_entity("item", {"core": {"name": "Audit"}})
        state_access.take_owner_audit()
        with state_access.writer_scope("intruder"):
            state.append_event("a", "t", "x")
            state.delete_entity(eid)
        recs = state_access.take_owner_audit()
        ops = {r.get("op"): r for r in recs if r.get("op")}
        check("ENFORCE=0 AUDIT=1 扩展写面记录越权不阻断",
              "append_event" in ops and "delete_entity" in ops
              and ops["append_event"].get("violation") is True
              and ops["delete_entity"].get("violation") is True,
              f"recs={recs}")

        # ENFORCE=1 AUDIT=0：仍拒绝且无 owner 审计
        config.STATE_OWNER_ENFORCE = True
        config.STATE_OWNER_AUDIT = False
        state_access.take_owner_audit()
        raised = None
        try:
            with state_access.writer_scope("intruder"):
                state.set_data("alpha_type", "k", 2)
        except state_access.OwnerViolation as exc:
            raised = exc
        check("ENFORCE=1 AUDIT=0 拒绝", raised is not None, "not raised")
        check("ENFORCE=1 AUDIT=0 拒绝后无审计",
              state_access.take_owner_audit() == [], "audit not empty")
        check("ENFORCE=1 AUDIT=0 拒绝不写",
              state.get_data("alpha_type", "k") == 1,
              f"value={state.get_data('alpha_type', 'k')}")

        # ENFORCE=1 AUDIT=1：合法写记审计；越权拒绝不追加该次审计
        config.STATE_OWNER_ENFORCE = True
        config.STATE_OWNER_AUDIT = True
        state_access.take_owner_audit()
        with state_access.writer_scope("owner_mod"):
            state.set_data("alpha_type", "ok", 7)
        legal_recs = state_access.take_owner_audit()
        check("ENFORCE=1 AUDIT=1 合法写记审计",
              len(legal_recs) == 1 and legal_recs[0].get("writer") == "owner_mod"
              and legal_recs[0].get("violation") is False,
              f"recs={legal_recs}")
        raised = None
        try:
            with state_access.writer_scope("intruder"):
                state.set_data("alpha_type", "bad", 8)
        except state_access.OwnerViolation as exc:
            raised = exc
        check("ENFORCE=1 AUDIT=1 越权拒绝",
              raised is not None and state.get_data("alpha_type", "bad") is None,
              "rejected write not effective")
        check("ENFORCE=1 AUDIT=1 越权拒绝不追加该次审计",
              state_access.take_owner_audit() == [], "audit not empty")
    finally:
        _restore(old)


# ------------------------------------------------------
# 2. engine 根
# ------------------------------------------------------
def test_engine_root() -> None:
    old = _set_flags(True, False)
    try:
        _register_modules()
        state = _make_state()
        table_before = dict(state_access.owner_table())
        declared_before = state_access.declared_owners("alpha_type")
        state_access.take_owner_audit()

        raised = None
        try:
            state.register_type("engine_type", version=1)
            eid = state.create_entity("item", {"core": {"name": "Engine"}})
            state.update_entity(eid, {"core": {"name": "Engine2"}})
            state.set_entity_field(eid, "pool_card_id", "card-1")
            state.add_tag(eid, "tag_a")
            state.reinforce_tag(eid, "tag_a", amount=1.0)
            state.remove_tag(eid, "tag_a")
            state.append_event("actor", "target", "act", "detail")
            state.set_data("alpha_type", "k", {"v": 1})
            state.set_data("clock", "tm", 12)
            state.write_foundation("fkey", {"v": 2}, layer="module")
            state.set_round(3)
            snap = state.snapshot()
            state.clear_data("alpha_type")
            state.restore(snap)
            state.delete_entity(eid)
            state.reset()
        except Exception as exc:  # noqa: BLE001
            raised = exc

        check("engine 写 core/module/控制面全部通过",
              raised is None, f"raised={raised!r}")
        check("engine 写模块类型不改 owner 字段",
              dict(state_access.owner_table()) == table_before,
              "owner_table changed")
        check("engine 写模块类型不改声明者集合",
              state_access.declared_owners("alpha_type") == declared_before,
              f"declared={state_access.declared_owners('alpha_type')}")
        check("engine 根后状态已重置（reset 生效）",
              state.get_round() == 0 and state.get_entity(eid) is None
              and state.get_data("alpha_type", "k") is None,
              "reset not effective")
        check("engine 根规则下无 owner 审计记录（AUDIT=0）",
              state_access.take_owner_audit() == [], "audit not empty")
    finally:
        _restore(old)


# ------------------------------------------------------
# 3. 模块声明（含共声明 / 声明即许可）
# ------------------------------------------------------
def test_module_declared() -> None:
    old = _set_flags(True, False)
    try:
        _register_modules()
        state = _make_state()

        with state_access.writer_scope("owner_mod"):
            state.set_data("alpha_type", "a", 1)
            state.set_data("clock", "tm", 2)
            state.clear_data("alpha_type")
        check("模块写自己声明类型通过",
              state.get_data("alpha_type", "a") is None
              and state.get_data("clock", "tm") == 2,
              "declared module write failed")

        with state_access.writer_scope("co_mod"):
            state.set_data("alpha_type", "shared", 3)
        check("共声明者写模块类型通过",
              state.get_data("alpha_type", "shared") == 3,
              f"value={state.get_data('alpha_type', 'shared')}")

        with state_access.writer_scope("core_mod"):
            eid = state.create_entity("item", {"core": {"name": "Core"}})
            state.update_entity(eid, {"core": {"name": "Core2"}})
            state.set_entity_field(eid, "pool_card_id", "card-2")
            state.add_tag(eid, "tag_c")
            state.reinforce_tag(eid, "tag_c", amount=1.0)
            state.remove_tag(eid, "tag_c")
            state.append_event("actor", "target", "act")
            state.write_foundation("core_key", {"v": 4}, layer="module")
            state.set_data("world_foundation", "core_key2", {"v": 5})
            state.clear_data("world_foundation")
        check("声明核心类型（声明即许可）写各写面通过",
              state.get_entity(eid) is not None
              and state.get_tags(eid) == []
              and state.get_events() != [],
              "declared core write failed")
        check("write_foundation 声明许可后层侧表落盘",
              state.get_foundation_layer("core_key") == "module",
              f"layer={state.get_foundation_layer('core_key')}")
        check("声明即许可无 owner 审计记录（AUDIT=0）",
              state_access.take_owner_audit() == [], "audit not empty")
    finally:
        _restore(old)


# ------------------------------------------------------
# 4. 未声明 / 跨模块：全部写面写前拒绝，不写、不追加该次审计
# ------------------------------------------------------
def test_all_write_surfaces_rejected() -> None:
    old = _set_flags(True, True)
    try:
        _register_modules()
        state = _make_state()
        eid = state.create_entity("item", {"core": {"name": "X"}}, source="test")
        state.add_tag(eid, "tag_x", source="test")
        state.set_data("alpha_type", "k", 1, source="test")
        state.set_round(1)
        snap = state.snapshot()
        state_access.take_owner_audit()

        surfaces = [
            ("register_type", lambda: state.register_type("new_undeclared")),
            ("create_entity", lambda: state.create_entity("item", {"core": {"name": "Y"}})),
            ("update_entity", lambda: state.update_entity(eid, {"core": {"name": "Y"}})),
            ("set_entity_field", lambda: state.set_entity_field(eid, "pool_card_id", "c")),
            ("delete_entity", lambda: state.delete_entity(eid)),
            ("add_tag", lambda: state.add_tag(eid, "tag_y")),
            ("reinforce_tag", lambda: state.reinforce_tag(eid, "tag_x", 1.0)),
            ("remove_tag", lambda: state.remove_tag(eid, "tag_x")),
            ("append_event", lambda: state.append_event("a", "t", "x")),
            ("set_data", lambda: state.set_data("alpha_type", "k2", 2)),
            ("clear_data", lambda: state.clear_data("alpha_type")),
            ("write_foundation", lambda: state.write_foundation("fk", {"v": 1})),
            ("set_round", lambda: state.set_round(9)),
            ("reset", lambda: state.reset()),
            ("restore", lambda: state.restore(snap)),
        ]
        for name, fn in surfaces:
            before = state.snapshot()
            state_access.take_owner_audit()
            raised = None
            try:
                with state_access.writer_scope("intruder"):
                    fn()
            except state_access.OwnerViolation as exc:
                raised = exc
            check(f"未声明/跨模块拒绝: {name}", raised is not None, "not raised")
            if raised is not None:
                rec = raised.record
                check(f"拒绝记录 writer/op/violation: {name}",
                      rec.get("writer") == "intruder"
                      and rec.get("op") == name
                      and rec.get("violation") is True,
                      f"rec={rec}")
            check(f"拒绝不写状态: {name}", state.snapshot() == before,
                  "snapshot changed")
            check(f"拒绝不追加该次审计: {name}",
                  state_access.take_owner_audit() == [], "audit not empty")

        # 模块写自己声明的模块类型仍合法（不是全拒）
        with state_access.writer_scope("intruder"):
            state.set_data("beta_type", "ok", 1)
        check("模块写自己声明类型仍通过",
              state.get_data("beta_type", "ok") == 1,
              f"value={state.get_data('beta_type', 'ok')}")
        # 跨模块：owner_mod 写 intruder 的 beta_type / 未声明 core 类型被拒
        state_access.take_owner_audit()
        for op, fn in [
            ("set_data(beta_type)", lambda: state.set_data("beta_type", "x", 2)),
            ("create_entity", lambda: state.create_entity("item", {"core": {"name": "Z"}})),
            ("add_tag", lambda: state.add_tag(eid, "tag_z")),
            ("append_event", lambda: state.append_event("a", "t", "y")),
            ("write_foundation", lambda: state.write_foundation("fk2", {"v": 2})),
        ]:
            raised = None
            try:
                with state_access.writer_scope("owner_mod"):
                    fn()
            except state_access.OwnerViolation as exc:
                raised = exc
            check(f"跨模块/未声明 core 拒绝: {op}", raised is not None, "not raised")
        check("跨模块拒绝均不追加该次审计",
              state_access.take_owner_audit() == [], "audit not empty")
    finally:
        _restore(old)


# ------------------------------------------------------
# 5. 控制面仅 engine（不受模块 writes 声明影响）
# ------------------------------------------------------
def test_control_plane_engine_only() -> None:
    old = _set_flags(True, False)
    try:
        state_access.reset_owner_registry()
        # 即使模块声明了所有相关类型（含 "engine"），控制面仍只允许 engine
        state_access.register_module_writes(
            "sneaky", ["engine", "entity", "tag", "event_log",
                       "world_foundation", "alpha_type"])
        state = _make_state()
        eid = state.create_entity("item", {"core": {"name": "X"}})
        state.add_tag(eid, "tag_x")
        state.set_data("alpha_type", "k", 1)
        state.set_round(1)
        snap = state.snapshot()

        for name, fn in [
            ("set_round", lambda: state.set_round(99)),
            ("reset", lambda: state.reset()),
            ("restore", lambda: state.restore(snap)),
            ("delete_entity", lambda: state.delete_entity(eid)),
        ]:
            before = state.snapshot()
            raised = None
            try:
                with state_access.writer_scope("sneaky"):
                    fn()
            except state_access.OwnerViolation as exc:
                raised = exc
            check(f"控制面模块拒绝: {name}", raised is not None, "not raised")
            check(f"控制面拒绝不写: {name}", state.snapshot() == before,
                  "snapshot changed")

        # 非控制面且已声明：sneaky 写 entity 合法（对照）
        with state_access.writer_scope("sneaky"):
            eid2 = state.create_entity("item", {"core": {"name": "Sneaky"}})
        check("控制面规则不误伤已声明普通写面",
              state.get_entity(eid2) is not None, "declared entity write failed")

        # engine 控制面全部通过
        state.set_round(5)
        check("engine set_round 通过", state.get_round() == 5,
              f"round={state.get_round()}")
        state.restore(snap)
        check("engine restore 通过", state.get_round() == 1
              and state.get_entity(eid) is not None
              and state.get_entity(eid2) is None,
              "restore failed")
        state.delete_entity(eid)
        check("engine delete_entity 通过", state.get_entity(eid) is None,
              "delete failed")
        state.reset()
        check("engine reset 通过", state.get_round() == 0
              and state.get_data("alpha_type", "k") is None,
              "reset failed")
    finally:
        _restore(old)


# ------------------------------------------------------
# 6. source 伪造无效
# ------------------------------------------------------
def test_source_spoof_ignored() -> None:
    old = _set_flags(True, True)
    try:
        _register_modules()
        state = _make_state()
        state_access.take_owner_audit()

        with state_access.writer_scope("intruder"):
            for name, fn in [
                ("set_data", lambda: state.set_data(
                    "alpha_type", "spoof", 1, source="engine")),
                ("create_entity", lambda: state.create_entity(
                    "item", {"core": {"name": "S"}}, source="engine")),
                ("write_foundation", lambda: state.write_foundation(
                    "fk_spoof", {"v": 1}, source="owner_mod")),
            ]:
                raised = None
                try:
                    fn()
                except state_access.OwnerViolation as exc:
                    raised = exc
                check(f"source 伪造仍拒绝: {name}",
                      raised is not None
                      and raised.record.get("writer") == "intruder",
                      f"raised={raised}")

        state_access.take_owner_audit()
        with state_access.writer_scope("owner_mod"):
            state.set_data("alpha_type", "ok", 2, source="intruder")
        recs = state_access.take_owner_audit()
        check("source 伪造不影响合法判定/审计 writer",
              state.get_data("alpha_type", "ok") == 2
              and len(recs) == 1
              and recs[0].get("writer") == "owner_mod"
              and recs[0].get("violation") is False,
              f"recs={recs}")
        state_access.take_owner_audit()
        state.set_data("beta_type", "eng", 3, source="intruder")
        check("engine 直调 source 伪造不影响通过",
              state.get_data("beta_type", "eng") == 3, "engine write failed")
    finally:
        _restore(old)


# ------------------------------------------------------
# 7. 事务内独立判定（按原 writer；拒绝不写、不追加该次审计）
# ------------------------------------------------------
def test_transaction_independent() -> None:
    old = _set_flags(True, True)
    try:
        _register_modules()
        state = _make_state()
        state.set_data("alpha_type", "existing", 1, source="test")
        state_access.take_owner_audit()

        # 事务内：合法模块写后，另一个未声明 writer 越权 → 抛 + 回滚
        raised = None
        try:
            with state_access.writer_scope("owner_mod"):
                with state.transaction():
                    state.set_data("alpha_type", "legal", {"v": 1}, source="test")
                    with state_access.writer_scope("intruder"):
                        state.set_data("alpha_type", "illegal", {"v": 2}, source="test")
        except state_access.OwnerViolation as exc:
            raised = exc
        check("事务内越权抛 OwnerViolation", raised is not None, "not raised")
        check("事务回滚：合法写回滚、越权写未落盘",
              state.get_data("alpha_type", "legal") is None
              and state.get_data("alpha_type", "illegal") is None
              and state.get_data("alpha_type", "existing") == 1,
              "rollback not effective")
        recs = state_access.take_owner_audit()
        check("事务内合法写按原 writer 记录（owner_mod）",
              any(r.get("writer") == "owner_mod"
                  and r.get("state_type") == "alpha_type"
                  and r.get("violation") is False for r in recs),
              f"recs={recs}")
        check("事务内拒绝不追加该次审计（无 intruder 记录）",
              not any(r.get("writer") == "intruder"
                      and r.get("state_type") == "alpha_type" for r in recs),
              f"recs={recs}")
        check("事务回滚边界 writer=engine 且不越权",
              any(r.get("op") == "transaction_rollback"
                  and r.get("writer") == "engine"
                  and r.get("violation") is False for r in recs),
              f"recs={recs}")

        # 事务提交：模块合法写 + commit 边界 engine
        state_access.take_owner_audit()
        with state_access.writer_scope("owner_mod"):
            with state.transaction():
                state.set_data("alpha_type", "commit_ok", 2, source="test")
                state.set_data("clock", "tm", 3, source="test")
        check("事务提交流程落盘",
              state.get_data("alpha_type", "commit_ok") == 2
              and state.get_data("clock", "tm") == 3,
              "commit not effective")
        recs = state_access.take_owner_audit()
        check("事务内合法写各自按 owner_mod 记录",
              sum(1 for r in recs if r.get("writer") == "owner_mod"
                  and r.get("violation") is False) >= 2,
              f"recs={recs}")
        check("transaction commit 边界 writer=engine 且不越权",
              any(r.get("op") == "transaction_commit"
                  and r.get("writer") == "engine"
                  and r.get("violation") is False for r in recs),
              f"recs={recs}")
    finally:
        _restore(old)


# ------------------------------------------------------
# 8. P1 record_operation 与 P2 enforce_write 共用判定
# ------------------------------------------------------
def test_shared_decision_with_record_operation() -> None:
    old = _set_flags(True, True)
    try:
        _register_modules()
        state = _make_state()
        eid = state.create_entity("item", {"core": {"name": "Shared"}})
        state_access.take_owner_audit()

        # P1：ENFORCE=0 AUDIT=1，record_operation 记录 intruder 越权
        config.STATE_OWNER_ENFORCE = False
        config.STATE_OWNER_AUDIT = True
        with state_access.writer_scope("intruder"):
            state.delete_entity(eid)
        p1 = [r for r in state_access.take_owner_audit()
              if r.get("op") == "delete_entity"]
        check("P1 record_operation 记录控制面越权",
              len(p1) == 1 and p1[0].get("writer") == "intruder"
              and p1[0].get("owner") == "engine"
              and p1[0].get("violation") is True,
              f"p1={p1}")

        # P2：同一调用在 ENFORCE=1 下由 enforce_write 拒绝，判定字段一致
        config.STATE_OWNER_ENFORCE = True
        config.STATE_OWNER_AUDIT = False
        raised = None
        try:
            with state_access.writer_scope("intruder"):
                state.delete_entity(eid)
        except state_access.OwnerViolation as exc:
            raised = exc
        rec = getattr(raised, "record", {}) if raised else {}
        check("P2 enforce_write 与 P1 判定共用（控制面）",
              raised is not None and bool(p1)
              and all(rec.get(k) == p1[0].get(k)
                      for k in ("writer", "state_type", "owner", "violation", "op")),
              f"p2={rec} p1={p1}")

        # 普通类型写面同一判定（set_data 四键 vs enforce 记录）
        config.STATE_OWNER_ENFORCE = True
        config.STATE_OWNER_AUDIT = True
        state_access.take_owner_audit()
        with state_access.writer_scope("owner_mod"):
            state.set_data("alpha_type", "k", 1)
        audit_rec = state_access.take_owner_audit()
        raised = None
        try:
            with state_access.writer_scope("intruder"):
                state.set_data("alpha_type", "k2", 2)
        except state_access.OwnerViolation as exc:
            raised = exc
        rec = getattr(raised, "record", {}) if raised else {}
        check("P2 普通类型判定与 P1 审计同源（owner/violation）",
              raised is not None and len(audit_rec) == 1
              and rec.get("owner") == state_access.owner_of("alpha_type")
              and rec.get("violation") is True
              and audit_rec[0].get("violation") is False,
              f"rec={rec} audit={audit_rec}")
    finally:
        _restore(old)


def main() -> int:
    test_enforce_off_regression()
    test_audit_independent()
    test_engine_root()
    test_module_declared()
    test_all_write_surfaces_rejected()
    test_control_plane_engine_only()
    test_source_spoof_ignored()
    test_transaction_independent()
    test_shared_decision_with_record_operation()
    if FAILURES:
        print(f"RESULT: FAIL ({len(FAILURES)} failures)")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())