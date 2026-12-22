# -*- coding: utf-8 -*-
"""apply_event rules 通道
================================================================================

审计：（提案提交段 apply_event 以 rules=None 调用，
change_hp 若经提案路径落入 test-only 直写分支）。
设计：``docs/TOOL-TWO-PHASE.md``

覆盖
----
R01 rules 通道：Gateway.set_rules/get_rules；begin_proposal_scope 把 rules
    传给 ProposalScope；未注入 → None；ProposalScope 缺省 rules=None；
    开关 0 不建作用域（声明仍可注入但不生效）。
R02 change_hp/change_san/change_mp 经 rules：提案期不落盘；提交透传 rules，
    change_hp 只走 rules.set_hp、change_san 只走 rules.set_san、
    change_mp 只走 rules.set_mp；状态/审计 source/回执正确。
R03 无 rules 拒绝：change_hp/change_san/change_mp 在 scope.rules=None 时
    提交前拒绝 ``apply_event_rules_missing``，不调用 event_apply（不走
    test-only 直写），整批回滚、零写入、可重试。
R04 item_appeared 回归：有/无 rules 路径一致（提案分配 temp_id、提交建 item
    并落场景、temp→真实 ID）；无场景仍 ``apply_event_failed: no_current_scene``。
R05 静态断言：game_loop rules 装配后注入 gateway；tool_proposal 带 rules 字段
    与透传；apply_event_rules_missing 门只在提案提交层（event_apply 未改）；
    item_appeared 不在门内；trunk 计数引用集中常量；默认开关仍 0；无日志/pyc。

运行：``python -X utf8 -B tests/test_apply_event_rules.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则 / 唯一写口：资源写入只经 rules.set_hp/set_san/set_mp，程序不新增
  第二条生产直写；无 rules 通道时拒绝而不是退回 test-only 直写；
· AI 判断权保留：只透传 rules、只拒绝客观缺通道的提案，不预判、不改叙事；
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态不建作用域、行为不变；
· 有序度：拒绝不半写、整批回滚可重试；
· 剃刀：复用 ProposalScope / 单一提交口，不新增事务层或第二写口。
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
from engine import state_access  # noqa: E402
from coc import entity_model, event_apply  # noqa: E402
from _proposal_tools import PROPOSAL_TOOL_COUNTS  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "test__apply_event"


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


class FakeRules:
    """假规则引擎：只实现 set_hp / set_san / set_mp 三个写者口并记录调用。"""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.hp: list[tuple[str, int]] = []
        self.san: list[tuple[str, int]] = []
        self.mp: list[tuple[str, int]] = []

    def set_hp(self, pc_entity: dict, new_hp: int) -> None:
        self.hp.append((pc_entity["id"], int(new_hp)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"hp": int(new_hp)}},
                                 source="fake_rules")

    def set_san(self, pc_entity: dict, new_san: int) -> None:
        self.san.append((pc_entity["id"], int(new_san)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"san": int(new_san)}},
                                 source="fake_rules")

    def set_mp(self, pc_entity: dict, new_mp: int) -> None:
        self.mp.append((pc_entity["id"], int(new_mp)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"mp": int(new_mp)}},
                                 source="fake_rules")


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def last_update_source(store: StateStore) -> str:
    entries = [a for a in store.audit_tail(limit=100)
               if a.get("op") == "update_entity"]
    return str(entries[-1].get("source", "")) if entries else ""


def make_store(*, hp: int = 10, hp_max: int = 12, san: int = 50,
               san_max: int = 60, mp: int = 10, mp_max: int = 12,
               with_scene: bool = True):
    """最小物理基线：place + clock + PC（hp/san/mp 均为整数）。"""
    store = StateStore()
    store.set_round(1)
    place_id = ""
    if with_scene:
        place_id = store.create_entity("place", {"core": {"name": "仓库"}},
                                       source="test")
        store.register_type("clock", 1, "test clock")
        store.set_data("clock", "now", {"place": "仓库"}, source="test")
    pc_id = store.create_entity("pc", {"core": {
        "name": "调查员", "hp": hp, "hp_max": hp_max,
        "san": san, "san_max": san_max, "mp": mp, "mp_max": mp_max,
    }}, source="test")
    return store, pc_id, place_id


def _event_probe(args: dict) -> dict:
    """测试探针（仅测试注册）：把 args.event 记为 apply_event 提案。"""
    builder = tool_proposal.current_builder()
    if builder is None:
        return {"error": "no_builder"}
    builder.apply_event(args.get("event") or {})
    builder.add_system_record()
    return {"ok": True}


def build_gateway(store: StateStore, rules=None) -> ToolGateway:
    gateway = ToolGateway()
    gateway.register_tool(
        TOOL_NAME, "测试用 apply_event 提案探针（仅测试注册）",
        {"type": "object",
         "properties": {"event": {"type": "object"}},
         "required": ["event"]},
        _event_probe, source="test")
    gateway.set_tool_write_mode(TOOL_NAME, "proposal")
    if rules is not None:
        gateway.set_rules(rules)
    return gateway


def execute(gateway: ToolGateway, event: dict, *,
            text: str | None = None) -> dict:
    async def _go():
        with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
            return await gateway.execute(TOOL_NAME, {"event": event})
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-o937-1", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no,
                                 state=store)
    return gateway.current_proposal_scope()


# ============================================================
# R01 rules 通道
# ============================================================
def test_r01_rules_channel() -> None:
    print("-- R01 rules 通道（Gateway → ProposalScope） --")
    with env_switch("1"):
        store, _pc_id, _place = make_store()
        rules = FakeRules(store)
        gateway = build_gateway(store)
        check("R01 未注入 rules：get_rules() 为 None",
              gateway.get_rules() is None)
        gateway.set_rules(rules)
        check("R01 set_rules / get_rules 返回同一实例",
              gateway.get_rules() is rules)
        scope = open_scope(gateway, store)
        check("R01 begin_proposal_scope：ProposalScope.rules 来自 gateway",
              scope is not None and scope.rules is rules
              and gateway.current_proposal_scope() is scope,
              brief({"scope_rules": repr(getattr(scope, "rules", None))}))
        check("R01 ProposalScope 缺省 rules=None",
              tool_proposal.ProposalScope(session_id="x", round_no=1).rules
              is None)

        store2, _pc2, _place2 = make_store()
        gateway2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2, sid="s-o937-1-none")
        check("R01 未注入 rules：作用域 rules=None（不伪造）",
              scope2 is not None and scope2.rules is None)
    with env_switch("0"):
        store3, _pc3, _place3 = make_store()
        rules3 = FakeRules(store3)
        gateway3 = build_gateway(store3)
        gateway3.set_rules(rules3)
        scope3 = open_scope(gateway3, store3)
        check("R01 开关 0：set_rules 只保存、不建作用域（行为不变）",
              gateway3.get_rules() is rules3 and scope3 is None
              and gateway3.last_commit_report is None)


# ============================================================
# R02 资源事件经 rules.set_hp / set_san / set_mp
# ============================================================
def test_r02_resource_events_use_rules() -> None:
    print("-- R02 change_hp / change_san / change_mp 走 rules 写者 --")
    with env_switch("1"):
        store, pc_id, _place = make_store()
        rules = FakeRules(store)
        gateway = build_gateway(store, rules)
        scope = open_scope(gateway, store)
        draft = "你受了伤，理智也动摇了。"
        before = snap(store)
        res = execute(gateway, {"type": "change_hp", "delta": -3})
        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop else []
        check("R02 change_hp 提案期不落盘、ops=apply_event",
              res == {"ok": True} and before == snap(store)
              and prop is not None and len(scope.proposals) == 1
              and len(ops) == 1 and ops[0].get("op") == "apply_event"
              and ops[0].get("event") == {"type": "change_hp", "delta": -3},
              brief({"res": res, "ops": ops}))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        pc_core = ((store.get_entity(pc_id) or {}).get("data") or {}).get(
            "core") or {}
        check("R02 change_hp 提交只走 rules.set_hp(pc, 7)",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and pc_core.get("hp") == 7
              and rules.hp == [(pc_id, 7)]
              and rules.san == [] and rules.mp == []
              and last_update_source(store) == "fake_rules",
              brief({"report": rep.public() if rep else None,
                     "calls": {"hp": rules.hp, "san": rules.san,
                               "mp": rules.mp},
                     "source": last_update_source(store),
                     "core": pc_core}))
        check("R02 change_hp 回执：apply_event/type/event_id/applied",
              receipt is not None and len(receipt.writes) == 1
              and receipt.writes[0].get("op") == "apply_event"
              and receipt.writes[0].get("type") == "change_hp"
              and receipt.writes[0].get("applied") is True
              and bool(receipt.writes[0].get("event_id"))
              and receipt.tool == TOOL_NAME,
              brief(receipt.public() if receipt else None))

        scope2 = open_scope(gateway, store, sid="s-o937-1-san", round_no=2)
        before2 = snap(store)
        execute(gateway, {"type": "change_san", "delta": -5})
        execute(gateway, {"type": "change_mp", "delta": -2})
        check("R02 change_san / change_mp 提案期不落盘",
              before2 == snap(store) and len(scope2.proposals) == 2
              and rules.san == [] and rules.mp == [],
              brief({"proposals": len(scope2.proposals),
                     "san": rules.san, "mp": rules.mp}))
        rep2 = gateway.commit_proposals(state=store, final_text=draft)
        core2 = ((store.get_entity(pc_id) or {}).get("data") or {}).get(
            "core") or {}
        check("R02 change_san 走 rules.set_san(pc, 45)、change_mp 走 rules.set_mp(pc, 8)",
              rep2 is not None and rep2.rolled_back is False
              and rep2.error == "" and len(rep2.committed) == 2
              and core2.get("san") == 45 and core2.get("mp") == 8
              and rules.san == [(pc_id, 45)]
              and rules.mp == [(pc_id, 8)]
              and last_update_source(store) == "fake_rules",
              brief({"report": rep2.public() if rep2 else None,
                     "san": rules.san, "mp": rules.mp, "core": core2}))


# ============================================================
# R03 无 rules 拒绝（apply_event_rules_missing，零写入）
# ============================================================
def test_r03_missing_rules_rejected_zero_write() -> None:
    print("-- R03 无 rules：change_hp/san/mp 拒绝 apply_event_rules_missing --")
    with env_switch("1"):
        cases = (
            ("change_hp", {"type": "change_hp", "delta": -3}, "hp", 10),
            ("change_san", {"type": "change_san", "delta": -5}, "san", 50),
            ("change_mp", {"type": "change_mp", "delta": -2}, "mp", 10),
        )
        for event_type, event, field, original in cases:
            store, pc_id, _place = make_store()
            gateway = build_gateway(store)      # 不注入 rules
            scope = open_scope(gateway, store)
            before = snap(store)
            res = execute(gateway, event)
            calls: list[dict] = []
            original_apply = event_apply.apply_event

            def _spy(*args, **kwargs):
                calls.append({"args": args, "kwargs": kwargs})
                return original_apply(*args, **kwargs)

            event_apply.apply_event = _spy
            try:
                rep = gateway.commit_proposals(state=store,
                                               final_text="测试正文。")
            finally:
                event_apply.apply_event = original_apply
            core = ((store.get_entity(pc_id) or {}).get("data") or {}).get(
                "core") or {}
            typed = (store.snapshot().get("typed_data") or {})
            check(f"R03 {event_type} 无 rules：拒绝 apply_event_rules_missing、零写入",
                  res == {"ok": True}
                  and rep is not None and rep.rolled_back is True
                  and f"apply_event_rules_missing: {event_type}"
                  in str(rep.error or "")
                  and rep.committed == []
                  and rep.rejected == []
                  and before == snap(store)
                  and core.get(field) == original
                  and store.get_events() == []
                  and "event_apply" not in typed,
                  brief({"res": res,
                         "report": rep.public() if rep else None,
                         "core": core,
                         "typed_keys": sorted(typed.keys())}))
            check(f"R03 {event_type} 无 rules：门在 event_apply 之前（不走 test-only 直写）",
                  res == {"ok": True} and calls == []
                  and scope is not None and scope.status == "open"
                  and all(p.status != "committed"
                          for p in scope.proposals),
                  brief({"calls": len(calls),
                         "status": scope.status if scope else None}))


# ============================================================
# R04 item_appeared 回归
# ============================================================
def test_r04_item_appeared_unchanged() -> None:
    print("-- R04 item_appeared 路径不变（有/无 rules） --")
    with env_switch("1"):
        for label, use_rules in (("无 rules", False), ("有 rules", True)):
            store, _pc_id, place_id = make_store()
            rules = FakeRules(store) if use_rules else None
            gateway = build_gateway(store, rules)
            scope = open_scope(gateway, store)
            draft = "桌上多了一把铜钥匙。"
            before = snap(store)
            res = execute(gateway,
                          {"type": "item_appeared", "item_name": "铜钥匙",
                           "brief": "叙述造物"})
            prop = scope.proposals[0] if scope.proposals else None
            ops = prop.ops if prop else []
            tmp = str(ops[0].get("temp_id") or "") if ops else ""
            check(f"R04 {label}：提案分配 temp_id、不落盘、不改事件形状",
                  res == {"ok": True} and before == snap(store)
                  and prop is not None and len(prop.ops) == 1
                  and ops[0].get("op") == "apply_event"
                  and ops[0].get("event") == {
                      "type": "item_appeared", "item_name": "铜钥匙",
                      "brief": "叙述造物"}
                  and tmp.startswith("tmp:") and tmp in (prop.temp_ids or []),
                  brief({"res": res, "ops": ops}))
            rep = gateway.commit_proposals(state=store, final_text=draft)
            receipt = rep.committed[0] if rep and rep.committed else None
            item = next((e for e in store.list_entities(only_world=False)
                         if e.get("type") == "item"
                         and (((e.get("data") or {}).get("core") or {})
                              .get("name") == "铜钥匙")), None)
            real_id = str((item or {}).get("id") or "")
            placement = (entity_model.get_placement(store, real_id) or {}
                         if real_id else {})
            check(f"R04 {label}：提交建 item 并落场景，temp 映射真实 ID",
                  rep is not None and rep.rolled_back is False
                  and rep.error == "" and len(rep.committed) == 1
                  and real_id != "" and not real_id.startswith("tmp:")
                  and placement.get("scene_id") == place_id
                  and receipt is not None
                  and receipt.temp_to_real.get(tmp) == real_id
                  and len(receipt.writes) == 1
                  and receipt.writes[0].get("op") == "apply_event"
                  and receipt.writes[0].get("type") == "item_appeared"
                  and receipt.writes[0].get("applied") is True
                  and receipt.writes[0].get("target") == real_id
                  and (rules is None or (rules.hp == [] and rules.san == []
                                         and rules.mp == [])),
                  brief({"report": rep.public() if rep else None,
                         "item": item, "placement": placement}))

        # 无场景：旧失败原文不变（apply_event_failed: no_current_scene）
        store2, _pc2, _place2 = make_store(with_scene=False)
        gateway2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2, sid="s-o937-1-noscene")
        before2 = snap(store2)
        execute(gateway2,
                {"type": "item_appeared", "item_name": "铜钥匙"})
        rep2 = gateway2.commit_proposals(state=store2, final_text="测试正文。")
        check("R04 item_appeared 无场景：仍 apply_event_failed: no_current_scene、零写入",
              scope2 is not None and len(scope2.proposals) == 1
              and rep2 is not None and rep2.rolled_back is True
              and "apply_event_failed: no_current_scene"
              in str(rep2.error or "")
              and rep2.committed == [] and before2 == snap(store2),
              brief({"report": rep2.public() if rep2 else None}))


# ============================================================
# R05 静态断言
# ============================================================
def test_r05_static_assertions() -> None:
    print("-- R05 静态断言（接线 / 门位置 / 边界 / 开关） --")
    gw = (ROOT / "engine" / "tool_gateway.py").read_text(encoding="utf-8")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    tp = (ROOT / "engine" / "tool_proposal.py").read_text(encoding="utf-8")
    ea = (ROOT / "coc" / "event_apply.py").read_text(encoding="utf-8")
    tt = (ROOT / "coc" / "trunk_tools.py").read_text(encoding="utf-8")

    check("R05 Gateway：set_rules / get_rules 存在且 scope 携带 rules",
          "def set_rules(self, rules: Any) -> None:" in gw
          and "def get_rules(self) -> Any:" in gw
          and "rules=self._rules)" in gw
          and "self._rules: Any = None" in gw)
    check("R05 game_loop：rules 装配后注入 gateway（仅一处 set_rules）",
          "self.rules = _asm.rules" in gl
          and gl.count("set_rules(") == 1
          and "self.gateway.set_rules(self.rules)" in gl
          and gl.find("self.rules = _asm.rules")
          < gl.find("self.gateway.set_rules(self.rules)")
          < gl.find("self.rules.setup_tools(self.gateway, self.state)"),
          brief({"count": gl.count("set_rules(")}))
    check("R05 ProposalScope：带 rules 字段（缺省 None）",
          "rules: Any = None" in tp
          and "state: Any = None\n    rules: Any = None" in tp)
    check("R05 提交段：_apply_ops 经通道把 rules/enqueue 透传 event_apply.apply_event",
          "class _EventApplyChannel:" in tp
          and "def _apply_ops(state: Any, proposal: ToolProposal, scope: ProposalScope,"
          in tp
          and 'importlib.import_module("coc.event_apply"), scope.rules,\n'
              '                enqueue=bool(op.get("enqueue")))' in tp
          and "rules=self._rules" in tp
          and "enqueue=self._enqueue" in tp
          and "applied = event_apply.apply_event(state, event,\n"
              "                                              round_no=scope.round_no)"
          in tp)
    check("R05 门：change_hp/change_san/change_mp 无 rules → apply_event_rules_missing",
          'if (event_type in ("change_hp", "change_san", "change_mp")\n'
          '                    and scope.rules is None):\n'
          '                raise ValueError("apply_event_rules_missing: " + event_type)'
          in tp
          and "apply_event_failed: " in tp
          and 'if event_type != "item_appeared":' in tp)
    check("R05 门只在提案提交层：event_apply.py 未改（无 apply_event_rules_missing）",
          "apply_event_rules_missing" not in ea
          and "rules.set_hp(pc, new)" in ea
          and "test-only" in ea)
    check("R05 trunk 声明数与集中计数一致（add_possession + change_hp）",
          'gateway.set_tool_write_mode("trunk__add_possession", "proposal")'
          in tt
          and 'gateway.set_tool_write_mode("trunk__change_hp", "proposal")'
          in tt
          and tt.count("set_tool_write_mode(")
          == PROPOSAL_TOOL_COUNTS["trunk_tools"])
    check("R05 默认开关仍 0；tool_proposal 仍不 import coc / config",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False
          and "import coc" not in tp and "from coc" not in tp
          and "import config" not in tp)


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


def main() -> int:
    print("apply_event rules 通道（）：")
    before = _tree_runtime_files()
    test_r01_rules_channel()
    test_r02_resource_events_use_rules()
    test_r03_missing_rules_rejected_zero_write()
    test_r04_item_appeared_unchanged()
    test_r05_static_assertions()
    after = _tree_runtime_files()
    check("R05 本次测试不新增目标树 logs/saves/pyc",
          after == before, brief({"before": before, "after": after}))
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
