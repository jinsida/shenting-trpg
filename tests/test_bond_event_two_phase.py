# -*- coding: utf-8 -*-
"""首支生产工具两阶段迁移：gen__bond_event（social_rapport）验收
=====================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 首支生产工具迁移）

覆盖
----
B01 开关 0：旧直接路径逐字兼容（直接落 rapport + event、无作用域、错误原文不变）；
B02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
B03 开关 1：提交落 rapport + event（StateStore 公开写口、回执、writer/证据）；
B04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
B05 开关 1：同一轮 handler 读己写（第二次调用读到第一次提案）；
B06 开关 1：幂等（同键同内容复用回执只写一次；同键异内容冲突；重复提交无二次写）；
B07 开关 1：owner 审计（提交写入记在 social_rapport 名下）；
B08 静态断言：只迁移 gen__bond_event；API/开关/证据/无私有写口。

运行：``python -X utf8 -B tests/test_bond_event_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观校验与原子提交，不判叙事、不改正文；
· 剃刀 / 唯一写口：复用 StateStore 公开写口与 snapshot/restore，不新增写口；
· 盲 AI：工具名/参数 schema/结果形状不变，不引入提案/回执等内部词。
"""
from __future__ import annotations

import asyncio
import copy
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
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.social_rapport import SocialRapport  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _proposal_tools import PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__bond_event"
MODULE_NAME = "social_rapport"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 300) -> str:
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


class FakeBus:
    """最小总线：只提供 handler 用到的门禁与 trace（不装配完整模块系统）。"""

    round_no = 1
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []

    def is_enabled(self, module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **_kwargs) -> None:
        return None


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store() -> tuple[StateStore, str]:
    store = StateStore()
    store.create_entity("pc", {"core": {"name": "林远"}}, source="test")
    npc_id = store.create_entity("npc", {"core": {"name": "阿青"}},
                                 source="test")
    store.set_round(1)
    return store, npc_id


def build_gateway(store: StateStore):
    gateway = ToolGateway()
    module = SocialRapport()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 social_rapport 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "bond-test", 0)
    module.on_register(ctx)
    return gateway, module, bus, ctx


def execute(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-bond", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def event_of(store: StateStore) -> dict:
    events = store.get_events()
    return events[0] if events else {}


# ============================================================
# B01 开关 0 旧路径
# ============================================================
def test_b01_switch_zero_old_path() -> None:
    print("-- B01 开关 0：旧直接路径递增兼容 --")
    with env_switch("0"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"npc_id": npc_id, "event_type": "共历危机",
                                "note": "一起扛过"}, text="你们相视一笑。")
        after = snap(store)
        rapport = store.get_data("rapport", "store") or {}
        pair = rapport.get(npc_id) or {}
        check("B01 开关 0：旧路径直接落 rapport + event（状态立即可见）",
              before != after and res.get("bonded") is True
              and res.get("level") == 1
              and pair.get("level") == 1
              and len(pair.get("events") or []) == 1
              and pair["events"][0].get("type") == "共历危机"
              and pair["events"][0].get("note") == "一起扛过"
              and pair["events"][0].get("round") == 1,
              brief({"res": res, "pair": pair}))
        ev = event_of(store)
        check("B01 开关 0：事件日志直接追加（actor/target/action/detail 不变）",
              ev.get("actor") == "社交默契" and ev.get("target") == "PC"
              and ev.get("action") == "共享事件"
              and ev.get("detail") == "与 阿青：共历危机"
              and ev.get("round") == 1,
              brief(ev))
        check("B01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("B01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")
        bad = execute(gateway, {"npc_id": "npc_missing", "event_type": "共历危机"})
        check("B01 开关 0：未登记 NPC 错误指向 KP 叙事/后台登记",
              bad.get("bonded") is False
              and bad.get("error")
              == "引用冲突：NPC 未注册，请先由 KP 叙事自然引入并由后台登记。",
              brief(bad))


# ============================================================
# B02/B03 开关 1 提案不落盘 + 提交落 rapport + event
# ============================================================
def test_b02_b03_proposal_and_commit() -> None:
    print("-- B02/B03 开关 1：提案不落盘 / 提交落 rapport+event --")
    with env_switch("1"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你们在危难中彼此托付，相视一笑。"
        before = snap(store)
        res = execute(gateway, {"npc_id": npc_id, "event_type": "共历危机",
                                "note": "一起扛过"}, text=draft)
        after = snap(store)
        check("B02 提案期不落盘（StateStore 快照不变）",
              before == after and res.get("bonded") is True
              and res.get("level") == 1,
              brief({"res": res, "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("B02 rapport / event_log 均未落已提交状态",
              store.get_data("rapport", "store") is None
              and store.get_events() == [],
              brief({"rapport": store.get_data("rapport", "store"),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        check("B02 提案进入作用域，ops=set_data → append_event",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "append_event"]
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME,
              brief(prop.public() if prop else None))
        check("B02 提案证据绑定当前草稿（不改工具 schema）",
              prop is not None and bool(prop.evidence)
              and prop.evidence[0].quote == draft
              and prop.evidence[0].status == "active",
              brief([a.public() for a in prop.evidence] if prop else None))

        report = gateway.commit_proposals(state=store, final_text=draft)
        receipt = report.committed[0] if report and report.committed else None
        rapport = store.get_data("rapport", "store") or {}
        pair = rapport.get(npc_id) or {}
        check("B03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("B03 提交落 rapport（level/事件/备注/round 正确）",
              pair.get("level") == 1
              and pair.get("npc_name") == "阿青"
              and len(pair.get("events") or []) == 1
              and pair["events"][0].get("type") == "共历危机"
              and pair["events"][0].get("note") == "一起扛过"
              and pair["events"][0].get("round") == 1,
              brief(pair))
        check("B03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "社交默契"
              and event_of(store).get("target") == "PC"
              and event_of(store).get("action") == "共享事件"
              and event_of(store).get("detail") == "与 阿青：共历危机"
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("B03 回执记录工具/writer/writes/证据",
              receipt is not None
              and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "append_event"]
              and len(receipt.evidence) >= 1
              and receipt.evidence[0].get("status") == "active",
              brief(receipt.public() if receipt else None))


# ============================================================
# B04 回滚不落盘
# ============================================================
def test_b04_rollback() -> None:
    print("-- B04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你们并肩走过长夜。"
        before = snap(store)
        execute(gateway, {"npc_id": npc_id, "event_type": "共历危机",
                          "note": "长夜"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("B04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("rapport", "store") is None
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("B04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 data/events
        store2, npc2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        execute(gateway2, {"npc_id": npc2, "event_type": "共同秘密",
                           "note": "秘密"}, text="你们共享了一个秘密。")
        rep_commit = gateway2.commit_proposals(
            state=store2, final_text="你们共享了一个秘密。")
        check("B04 前置：提交后 data/events 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("rapport", "store") is not None
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("B04 提交后 restore 回滚：data/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# B05 读己写
# ============================================================
def test_b05_read_own_write() -> None:
    print("-- B05 开关 1：同一轮 handler 读己写 --")
    with env_switch("1"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你们共同守住了那扇门。"
        before = snap(store)
        r1 = execute(gateway, {"npc_id": npc_id, "event_type": "共历危机",
                               "note": "守门"}, text=draft)
        r2 = execute(gateway, {"npc_id": npc_id, "event_type": "共同秘密",
                               "note": "守门"}, text=draft)
        check("B05 第二次调用读到第一次提案（level=2、事件累计）",
              r1.get("level") == 1 and r2.get("level") == 2
              and len(scope.proposals) == 2,
              brief([r1, r2]))
        p2_value = (scope.proposals[1].ops[0].get("value")
                    if len(scope.proposals) > 1 else {}) or {}
        pair2 = p2_value.get(npc_id) or {}
        check("B05 第二次提案的 set_data 值含两次事件（读己写输入）",
              pair2.get("level") == 2
              and len(pair2.get("events") or []) == 2
              and pair2["events"][0].get("type") == "共历危机"
              and pair2["events"][1].get("type") == "共同秘密",
              brief(pair2))
        check("B05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("rapport", "store") is None
              and store.get_events() == [])
        # 同调用读己写：builder 在同一 handler 内 set_data 后可读回（静态/动态双证）
        check("B05 handler 同调用 set_data 后经 builder 读回",
              "builder.set_data(\"rapport\", \"store\", store)" in
              (ROOT / "coc" / "social_rapport.py").read_text(encoding="utf-8")
              and "builder.get_data(\"rapport\", \"store\", {})" in
              (ROOT / "coc" / "social_rapport.py").read_text(encoding="utf-8"))


# ============================================================
# B06 幂等
# ============================================================
def test_b06_idempotency() -> None:
    print("-- B06 开关 1：幂等 --")
    with env_switch("1"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你们交换了一个眼神。"
        execute(gateway, {"npc_id": npc_id, "event_type": "心照不宣",
                          "note": "眼神"}, text=draft)
        p1 = scope.proposals[0]
        p1b = copy.deepcopy(p1)
        p1b.proposal_id = "proposal_bond_dup_same"
        p1b.status = "proposed"
        p1b.receipt = None
        scope.proposals.append(p1b)
        rep = gateway.commit_proposals(state=store, final_text=draft)
        check("B06 同键同内容：只写一次、复用原回执",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and p1.status == "committed" and p1b.status == "committed"
              and p1.receipt is not None and p1b.receipt is not None
              and p1.receipt.receipt_id == p1b.receipt.receipt_id
              and len(store.get_events()) == 1
              and (store.get_data("rapport", "store") or {}).get(
                  npc_id, {}).get("level") == 1,
              brief(rep.public() if rep else None))
        rid = rep.committed[0].receipt_id if rep and rep.committed else ""
        rep_again = gateway.commit_proposals(state=store, final_text=draft)
        check("B06 重复提交同作用域返回原回执、不二次写",
              rep_again is rep
              and rep_again.committed[0].receipt_id == rid
              and len(store.get_events()) == 1,
              brief(rep_again.public() if rep_again else None))

        # 同键异内容 → idempotency_conflict，不写入
        store2, npc2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        execute(gateway2, {"npc_id": npc2, "event_type": "共历危机",
                           "note": "甲"}, text=draft)
        a = scope2.proposals[0]
        b = copy.deepcopy(a)
        b.proposal_id = "proposal_bond_dup_conflict"
        b.status = "proposed"
        b.receipt = None
        changed = copy.deepcopy(b.ops)
        changed[0]["value"][npc2]["level"] = 99
        b.ops = changed
        scope2.proposals.append(b)
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft)
        check("B06 同键异内容：idempotency_conflict，不写入",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and any(r["proposal_id"] == b.proposal_id
                      and r["reason"] == "idempotency_conflict"
                      for r in rep2.rejected)
              and len(store2.get_events()) == 1
              and (store2.get_data("rapport", "store") or {}).get(
                  npc2, {}).get("level") == 1,
              brief(rep2.public() if rep2 else None))


# ============================================================
# B07 owner 审计
# ============================================================
def test_b07_owner_audit() -> None:
    print("-- B07 开关 1：owner 审计记在 social_rapport 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store, npc_id = make_store()
            gateway, module, _bus, _ctx = build_gateway(store)
            state_access.register_module_writes(module.name, module.writes)
            scope = open_scope(gateway, store)
            draft = "你们在雨夜中彼此托付。"
            execute(gateway, {"npc_id": npc_id, "event_type": "共同秘密",
                              "note": "雨夜"}, text=draft)
            state_access.take_owner_audit()
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs
                        if r.get("state_type") == "rapport"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("B07 回执 writer/actor 记 social_rapport",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("B07 set_data 审计记在 social_rapport 名下（非 engine）",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("B07 append_event 审计记在 social_rapport 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# B08 静态断言
# ============================================================
def test_b08_static_assertions() -> None:
    print("-- B08 静态断言：API / 仅迁移两支 / 无私有写口 --")
    base = (ROOT / "modules" / "base_module.py").read_text(encoding="utf-8")
    social = (ROOT / "coc" / "social_rapport.py").read_text(encoding="utf-8")
    check("B08 AIPrimitives.register_tool 支持 write_mode（缺省 direct）",
          "write_mode: str = \"direct\"" in base
          and "set_tool_write_mode(name, mode)" in base)
    check("B08 AIPrimitives 提供 current_proposal_builder() 访问口",
          "def current_proposal_builder(self)" in base
          and "tool_proposal.current_builder()" in base)
    check("B08 gen__bond_event 以 write_mode=\"proposal\" 注册",
          'write_mode="proposal"' in social
          and "handler=bond" in social)
    check("B08 handler 有 builder 分支（get_entity/get_data/set_data/append_event）",
          "builder = ctx.ai.current_proposal_builder()" in social
          and "builder.get_entity(" in social
          and "builder.get_data(" in social
          and "builder.set_data(" in social
          and "builder.append_event(" in social)
    check("B08 旧直接路径保留（ctx.state.get_entity/set_data/append_event）",
          "ctx.state.get_entity(" in social
          and "ctx.state.set_data(\"rapport\", \"store\", store, source=self.name)"
          in social
          and "ctx.state.append_event(" in social)
    # 只迁移已登记的工具：期望清单集中在 tests/_proposal_tools.py
    hits = []
    for folder in ("coc", "modules"):
        for path in (ROOT / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if 'write_mode="proposal"' in text:
                hits.append(f"{folder}/{path.name}")
    check("B08 未迁移其他生产工具（仅 major_event.py / social_rapport.py / time_flow.py 声明 proposal）",
          sorted(hits) == sorted(PROPOSAL_TOOL_FILES),
          brief(sorted(hits)))
    check("B08 新代码不碰 StateStore 私有成员",
          "_typed_data" not in social and "_events" not in social)
    check("B08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("B08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("首支生产工具两阶段迁移 gen__bond_event（social_rapport）：")
    test_b01_switch_zero_old_path()
    test_b02_b03_proposal_and_commit()
    test_b04_rollback()
    test_b05_read_own_write()
    test_b06_idempotency()
    test_b07_owner_audit()
    test_b08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
