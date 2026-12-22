# -*- coding: utf-8 -*-
"""owner 全写面审计 P1 测试（只记录，不阻断）。

覆盖：
  1. StateStore 全部公开写面在 STATE_OWNER_AUDIT=1 下产生审计记录；
     set_data 原四键记录形状不变；write_foundation 另记 layer 侧表。
  2. writer 归因：ModuleBus.route/on_message、on_enable/on_disable、
     coc/guards 重写循环直接 gateway.execute。
  3. 默认 STATE_OWNER_AUDIT=0：无审计记录、状态/_audit 与开启时一致。
  4. 模块 writes 声明缺口：event_log / tag 等真实写面已补。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine import state_access  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from modules.base_module import BaseModule  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"[OK] {name}")
    else:
        FAILURES.append(f"{name}: {detail}")
        print(f"[FAIL] {name}: {detail}")


def _stable(value):
    """去掉时间戳后的稳定快照（用于比较 AUDIT 0/1 的状态/_audit 行为一致）。"""
    if isinstance(value, dict):
        return {k: ("<ts>" if k == "ts" else _stable(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


def _exercise_surfaces(state: StateStore) -> None:
    """逐一走全部公开写面（顺序固定，便于 0/1 状态对比）。"""
    state.register_type("alpha_type", version=1, description="audit test")
    state.reset()
    eid = state.create_entity("item", {"core": {"name": "Lamp"}}, source="test")
    state.update_entity(eid, {"core": {"name": "Lamp2"}}, source="test")
    state.set_entity_field(eid, "pool_card_id", "card-1", source="test")
    state.add_tag(eid, "tag_a", source="test")
    state.reinforce_tag(eid, "tag_a", amount=1.0, source="test")
    state.remove_tag(eid, "tag_a", source="test")
    state.append_event("actor", "target", "act", "detail")
    state.set_data("alpha_type", "key", {"v": 1}, source="test")
    state.clear_data("alpha_type", source="test")
    state.write_foundation("foundation_key", {"v": 2}, source="test", layer="module")
    state.set_round(7)
    snap = state.snapshot()
    state.restore(snap)
    state.delete_entity(eid)


# ------------------------------------------------------
# 1. 全写面审计 + 默认 0 行为不变
# ------------------------------------------------------
def test_all_write_surfaces() -> None:
    old_flag = getattr(config, "STATE_OWNER_AUDIT", False)
    try:
        state_access.reset_owner_registry()
        config.STATE_OWNER_AUDIT = True
        state = StateStore()
        _exercise_surfaces(state)
        recs = state_access.take_owner_audit()

        ops = [r.get("op") for r in recs if r.get("op")]
        required_ops = [
            "register_type", "create_entity", "update_entity", "set_entity_field",
            "delete_entity", "add_tag", "reinforce_tag", "remove_tag",
            "append_event", "clear_data", "write_foundation", "set_round",
            "reset", "restore",
        ]
        for op in required_ops:
            check(f"AUDIT=1 写面记录: {op}", op in ops, f"ops={ops}")

        # set_data 原四键记录保持兼容（本测试里两处 set_data：alpha_type / world_foundation）
        set_data_recs = [r for r in recs
                         if r.get("state_type") in ("alpha_type", "world_foundation")
                         and set(r.keys()) == {"writer", "state_type", "owner", "violation"}]
        check("set_data 原四键形状不变", len(set_data_recs) >= 2,
              f"set_data_recs={set_data_recs}")

        # write_foundation layer 侧表审计
        wf = [r for r in recs if r.get("op") == "write_foundation"]
        check("write_foundation layer 审计存在", len(wf) == 1, f"wf={wf}")
        if wf:
            check("write_foundation layer 值/键",
                  wf[0].get("layer") == "module" and wf[0].get("target") == "foundation_key"
                  and wf[0].get("key") == "foundation_key",
                  f"wf={wf[0]}")
            check("write_foundation 归属 engine 合法",
                  wf[0].get("writer") == "engine" and wf[0].get("violation") is False,
                  f"wf={wf[0]}")

        # 所有扩展记录均带四键 + op/target/role；且只记录不阻断（engine 写均合法）
        for r in recs:
            if "op" not in r:
                continue
            check(f"扩展记录字段完整: {r.get('op')}",
                  all(k in r for k in ("writer", "state_type", "owner",
                                       "violation", "op", "target", "role")),
                  f"rec={r}")
            check(f"engine 写入不越权: {r.get('op')}",
                  r.get("writer") == "engine" and r.get("violation") is False,
                  f"rec={r}")

        # 默认 AUDIT=0 不记录、状态/_audit 与 AUDIT=1 一致
        config.STATE_OWNER_AUDIT = False
        state_access.reset_owner_registry()
        state0 = StateStore()
        _exercise_surfaces(state0)
        off_recs = state_access.take_owner_audit()
        check("AUDIT=0 无 owner 审计记录", off_recs == [], f"off_recs={off_recs}")

        config.STATE_OWNER_AUDIT = True
        state_access.reset_owner_registry()
        state1 = StateStore()
        _exercise_surfaces(state1)
        on_recs = state_access.take_owner_audit()
        check("AUDIT=1 有记录（对比组）", len(on_recs) > 0, f"on_recs={on_recs}")

        check("AUDIT=0/1 状态与 StateStore._audit 一致",
              _stable(state0.snapshot()) == _stable(state1.snapshot()),
              "snapshots differ")
    finally:
        config.STATE_OWNER_AUDIT = old_flag
        state_access.reset_owner_registry()


def test_transaction_audit() -> None:
    old_flag = getattr(config, "STATE_OWNER_AUDIT", False)
    try:
        state_access.reset_owner_registry()
        config.STATE_OWNER_AUDIT = True
        state = StateStore()
        state.register_type("tx_type", version=1)
        with state.transaction():
            state.set_data("tx_type", "k", 1, source="test")
        commit_ops = [r.get("op") for r in state_access.take_owner_audit()]
        check("transaction commit 有记录",
              "transaction_commit" in commit_ops, f"ops={commit_ops}")

        try:
            with state.transaction():
                state.set_data("tx_type", "k", 2, source="test")
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        rollback_ops = [r.get("op") for r in state_access.take_owner_audit()]
        check("transaction rollback 有记录",
              "transaction_rollback" in rollback_ops, f"ops={rollback_ops}")
        check("transaction 回滚后状态恢复", state.get_data("tx_type", "k") == 1,
              f"value={state.get_data('tx_type', 'k')}")
    finally:
        config.STATE_OWNER_AUDIT = old_flag
        state_access.reset_owner_registry()


# ------------------------------------------------------
# 2. writer 归因
# ------------------------------------------------------
class _RecvModule(BaseModule):
    name = "recv_mod"
    reads: set = set()
    writes = {"recv_type"}

    def __init__(self, state: StateStore) -> None:
        super().__init__()
        self.state = state

    def on_message(self, msg: dict) -> None:
        self.state.set_data("recv_type", "last", str(msg.get("type")), source="recv")


class _SenderModule(BaseModule):
    name = "sender_mod"
    reads: set = set()
    writes = {"sender_type"}

    def __init__(self, bus: ModuleBus) -> None:
        super().__init__()
        self.bus = bus

    def on_player_input(self, ctx, text: str) -> None:
        self.bus.route({"from": self.name, "to": "recv_mod",
                        "type": "ping", "payload": {}})


class _LifeModule(BaseModule):
    name = "life_mod"
    reads: set = set()
    writes = {"life_type"}
    default_enabled = False

    def __init__(self, state: StateStore) -> None:
        super().__init__()
        self.state = state
        self.enabled_host = 0
        self.disabled_host = 0

    def on_enable(self) -> None:
        self.enabled_host += 1
        self.state.set_data("life_type", "enabled", True, source=self.name)

    def on_disable(self) -> None:
        self.disabled_host += 1
        self.state.set_data("life_type", "enabled", False, source=self.name)


def test_writer_attribution() -> None:
    old_flag = getattr(config, "STATE_OWNER_AUDIT", False)
    try:
        state_access.reset_owner_registry()
        config.STATE_OWNER_AUDIT = True
        state = StateStore()
        state.register_type("recv_type", version=1)
        state.register_type("life_type", version=1)
        bus = ModuleBus()
        recv = _RecvModule(state)
        sender = _SenderModule(bus)
        life = _LifeModule(state)
        bus.register(recv)
        bus.register(sender)
        bus.register(life)
        state_access.take_owner_audit()  # 清掉 setup 期记录

        # 模块 A 钩子内 route 到 B：B.on_message 的写归 B，不继承 A
        bus.run_hook("sender_mod", "on_player_input", None, "hi")
        recs = state_access.take_owner_audit()
        recv_recs = [r for r in recs if r.get("state_type") == "recv_type"]
        check("route 接收方 writer=B", bool(recv_recs), f"recs={recs}")
        if recv_recs:
            check("route on_message writer 不继承发送方",
                  recv_recs[0].get("writer") == "recv_mod"
                  and recv_recs[0].get("violation") is False
                  and state_access.current_writer.get() is None,
                  f"rec={recv_recs[0]} current={state_access.current_writer.get()}")

        # 引擎直接 route：接收方仍归 B
        bus.route({"from": "engine", "to": "recv_mod", "type": "direct", "payload": {}})
        recs2 = state_access.take_owner_audit()
        direct_recs = [r for r in recs2 if r.get("state_type") == "recv_type"]
        check("引擎直发 route writer=接收方",
              bool(direct_recs) and direct_recs[0].get("writer") == "recv_mod",
              f"recs={recs2}")

        # on_enable / on_disable 回调归模块自身
        bus.enable_module("life_mod")
        bus.disable_module("life_mod")
        recs3 = [r for r in state_access.take_owner_audit()
                 if r.get("state_type") == "life_type"]
        check("on_enable/on_disable writer=模块",
              len(recs3) == 2 and all(r.get("writer") == "life_mod" for r in recs3)
              and life.enabled_host == 1 and life.disabled_host == 1,
              f"recs={recs3}")
        check("on_enable/on_disable 写入记录合法",
              all(r.get("violation") is False for r in recs3), f"recs={recs3}")

        # ModuleBus.run_hook 原有归因仍成立
        state_access.take_owner_audit()
        bus.run_hook("sender_mod", "on_player_input", None, "hi")
        hook_recs = [r for r in state_access.take_owner_audit()
                     if r.get("state_type") == "recv_type"]
        check("run_hook 嵌套 route 后 writer 复位",
              bool(hook_recs) and hook_recs[0].get("writer") == "recv_mod"
              and state_access.current_writer.get() is None,
              f"recs={hook_recs}")
    finally:
        config.STATE_OWNER_AUDIT = old_flag
        state_access.reset_owner_registry()


# ------------------------------------------------------
# 3. coc/guards 重写循环直接 gateway.execute 的 writer_scope
# ------------------------------------------------------
class _FakeLLM:
    def __init__(self) -> None:
        self.collected_tool_calls: list[dict] = []
        self.assistant_text = ""
        self.calls = 0

    def fork(self):
        return self

    async def stream_chat(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            self.collected_tool_calls = [{
                "id": "call_1", "name": "coc__check", "arguments": "{}"}]
            self.assistant_text = "rewriting"
            yield {"type": "finish_tool_calls"}
        else:
            self.collected_tool_calls = []
            self.assistant_text = "done"
            yield {"type": "delta", "text": "done"}
            yield {"type": "finish_tool_calls"}


class _FakeGateway:
    def __init__(self, state: StateStore) -> None:
        self.state = state

    def openai_tools(self):
        return [{"function": {"name": "coc__check"}},
                {"function": {"name": "coc__san_check"}}]

    def writer_of(self, name: str):
        return "guard_mod"

    async def execute(self, name: str, arguments: str):
        self.state.set_data("guard_mod_type", "seen", True, source="fake-gateway")
        return {"success": True}


class _FakeBus:
    def __init__(self) -> None:
        self.traces: list[dict] = []

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.traces.append({"module": module, "event": event, "detail": detail})


class _FakeCtx:
    def __init__(self, state: StateStore) -> None:
        self.round_text = "AI narrates a check result"
        self.tool_log: list[dict] = []
        self.messages: list[dict] = []
        self.llm_calls = 0
        self.rewrite_count = 0
        self.round_no = 1
        self.player_input = "check the door"
        self.llm = _FakeLLM()
        self.gateway = _FakeGateway(state)
        self.bus = _FakeBus()
        self.messages_text = {
            "status_rewrite_thinking": "rewriting",
            "check_rewrite_warn": "please call coc__check",
        }


def test_guards_writer_scope() -> None:
    from coc import guards

    old_flag = getattr(config, "STATE_OWNER_AUDIT", False)
    old_check = getattr(config, "CHECK_DISCIPLINE_ENABLED", False)
    old_detect = guards.detect_check_violation
    try:
        state_access.reset_owner_registry()
        config.STATE_OWNER_AUDIT = False
        config.CHECK_DISCIPLINE_ENABLED = True
        state = StateStore()
        state.register_type("guard_mod_type", version=1)
        state_access.register_module_writes("guard_mod", ["guard_mod_type"])
        config.STATE_OWNER_AUDIT = True

        call_count = {"n": 0}

        def fake_detect(text, tool_log):
            call_count["n"] += 1
            return ["need rewrite"] if call_count["n"] == 1 else []

        guards.detect_check_violation = fake_detect
        ctx = _FakeCtx(state)

        async def run_hook():
            async for _ in guards._check_discipline_hook(ctx):
                pass

        asyncio.run(run_hook())
        recs = state_access.take_owner_audit()
        guard_recs = [r for r in recs if r.get("state_type") == "guard_mod_type"]
        check("guards 重写循环写入有审计", bool(guard_recs), f"recs={recs}")
        if guard_recs:
            check("guards 直接 gateway.execute writer=工具模块",
                  guard_recs[0].get("writer") == "guard_mod"
                  and guard_recs[0].get("violation") is False,
                  f"rec={guard_recs[0]}")
        check("guards 返回后 writer 复位", state_access.current_writer.get() is None,
              f"current={state_access.current_writer.get()}")
        check("guards 重写循环执行了工具且结束", ctx.rewrite_count == 1
              and ctx.llm.calls >= 2, f"rewrite={ctx.rewrite_count} calls={ctx.llm.calls}")
    finally:
        guards.detect_check_violation = old_detect
        config.STATE_OWNER_AUDIT = old_flag
        config.CHECK_DISCIPLINE_ENABLED = old_check
        state_access.reset_owner_registry()


# ------------------------------------------------------
# 4. 模块 writes 声明缺口
# ------------------------------------------------------
def test_declaration_gaps() -> None:
    from coc import (absurdity_check, check_trigger, clue_chain, contact_log,
                     major_event, npc_behavior, persona_silhouette, social_rapport,
                     structured_extraction, tag_settling, time_flow, undercurrent,
                     wild_reversal, world_foundation_slice)

    event_log_modules = [
        ("absurdity_check", absurdity_check.AbsurdityCheck),
        ("check_trigger", check_trigger.CheckTrigger),
        ("clue_chain", clue_chain.ClueChain),
        ("major_event", major_event.MajorEvent),
        ("npc_behavior", npc_behavior.NpcBehavior),
        ("social_rapport", social_rapport.SocialRapport),
        ("tag_settling", tag_settling.TagSettling),
        ("time_flow", time_flow.TimeFlow),
        ("undercurrent", undercurrent.Undercurrent),
        ("wild_reversal", wild_reversal.WildReversal),
        ("world_foundation_slice", world_foundation_slice.WorldFoundationSlice),
        ("structured_extraction", structured_extraction.StructuredExtraction),
    ]
    for expected_name, cls in event_log_modules:
        mod = cls()
        check(f"声明 event_log: {expected_name}",
              "event_log" in set(mod.writes), f"writes={mod.writes}")

    contact = contact_log.ContactLog()
    check("声明 tag: contact_log", "tag" in set(contact.writes),
          f"writes={contact.writes}")
    persona = persona_silhouette.PersonaSilhouette()
    check("保留 tag 声明: persona_silhouette", "tag" in set(persona.writes),
          f"writes={persona.writes}")

    # 声明后按 owner 规则不再记越权（不修改 owner 规则/退役表）
    old_flag = getattr(config, "STATE_OWNER_AUDIT", False)
    try:
        state_access.reset_owner_registry()
        for expected_name, cls in event_log_modules:
            mod = cls()
            state_access.register_module_writes(mod.name, mod.writes)
        state_access.register_module_writes(contact.name, contact.writes)
        for expected_name, cls in event_log_modules:
            mod = cls()
            owner, violation = state_access.check_owner("event_log", mod.name)
            check(f"event_log 声明即许可: {expected_name}",
                  owner == state_access.CORE_OWNER and violation is False,
                  f"owner={owner} violation={violation}")
        owner, violation = state_access.check_owner("tag", contact.name)
        check("contact_log 写 tag 不再越权",
              violation is False, f"owner={owner} violation={violation}")
        check("退役声明式表仍为空（未复活）",
              state_access.owner_declarations().get("families") == [],
              f"decl={state_access.owner_declarations()}")
    finally:
        config.STATE_OWNER_AUDIT = old_flag
        state_access.reset_owner_registry()


def main() -> int:
    test_all_write_surfaces()
    test_transaction_audit()
    test_writer_attribution()
    test_guards_writer_scope()
    test_declaration_gaps()
    if FAILURES:
        print(f"RESULT: FAIL ({len(FAILURES)} failures)")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
