# -*- coding: utf-8 -*-
"""标签沉底钩子两阶段迁移：tag_settling.on_round_end + reinforce_tag op 验收
==========================================================================


覆盖
----
T01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/
    旧假 AI 无访问口：旧直接路径（直接读 tag、reinforce_tag、写 foundation、
    写 event、trace 保留）；开关 1 无 builder 不产提案；
T02 开关 1：钩子提案进入同一作用域、提案期不落盘、提案字段与 ops 正确
    （reinforce_tag + write_foundation + append_event）、提交落盘、回执正确；
T03 开关 1：读己写（同作用域连续两次钩子读到前序 reinforce_tag 提案加权；
    builder 自身 reinforce_tag 读回；不存在的标签不隐式创建；已提交不变）；
T04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、快照恢复）；
T05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
T06 开关 1：owner 审计（提交写入 tag / world_foundation / event_log 记在
    tag_settling 名下、无 violation）；
T07 开关 1 / 开关 0：interval=10 门控、成熟标签门槛（>=2 实体）、排除
    ``场外氛围``、trace 明细保留；
T08 静态断言：on_round_end 有 builder 分支且 tag 读取 / reinforce_tag /
    write_foundation / append_event 只经 builder、无 builder 旧路径保留、
    reinforce_tag op 只经 StateStore.reinforce_tag、未新增其他 tag op、
    集中清单 EXPECTED_HOOK_TOOLS 含 tag_settling 且 ROUND1 不含、默认开关仍 0。

运行：``python -X utf8 -B tests/test_tag_settling_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态 / 无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，不预判剧情；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder / commit_round，
  只补当前垂直切片需要的 reinforce_tag op，不预造其他 tag 写面；
· 盲 AI：不改工具 schema / 提示词 / 返回值。
"""
from __future__ import annotations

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

from _proposal_tools import EXPECTED_HOOK_TOOLS, ROUND1_HOOK_TOOLS  # noqa: E402

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import state_access  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.tag_settling import TagSettling  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "tag_settling"
HOOK_TOOL = "hook__tag_settling__on_round_end"
SID = "s-tag-settling-hook"
ROUND = 10  # TUNABLE["tag_settling"]["settle_interval"] 缺省 10
MATURE_TAG = "坚毅"
IMMATURE_TAG = "孤僻"
EXCLUDED_TAG = "场外氛围"
SETTLED = {"round": ROUND, "tags": {MATURE_TAG: 2}}

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 360) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    """本轮测试运行前后对照：logs/saves 运行时文件 + pyc/__pycache__。"""
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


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


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


class LegacyAI:
    """旧假 AI：无 current_proposal_builder 访问口。"""


class FakeEngine:
    """只提供 _run_round_end_hooks 需要的属性；避免整机装配。"""

    def __init__(self, bus: ModuleBus, gateway: ToolGateway, store: StateStore):
        self.bus = bus
        self.gateway = gateway
        self._store = store
        self._asm = FakeAssembler()

    def module_ctx(self, module_name: str, session_id: str, round_no: int) -> ModuleContext:
        return ModuleContext(
            self._store,
            AIPrimitives(self.bus, self.gateway, self._asm, module_name),
            self.bus, session_id, round_no)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(round_no: int = ROUND, *, seed: bool = True):
    """种子：e1/e2 共享成熟标签 ``坚毅``；e1 独有 ``孤僻``；
    e1/e2 共享 ``场外氛围``（成熟但显式排除）。返回 (store, (e1, e2, e3))。"""
    store = StateStore()
    store.set_round(round_no)
    e1 = store.create_entity("npc", {"core": {"name": "甲"}},
                             source="test", round_no=round_no)
    e2 = store.create_entity("npc", {"core": {"name": "乙"}},
                             source="test", round_no=round_no)
    e3 = store.create_entity("npc", {"core": {"name": "丙"}},
                             source="test", round_no=round_no)
    if seed:
        store.add_tag(e1, MATURE_TAG, source="test")
        store.add_tag(e1, IMMATURE_TAG, source="test")
        store.add_tag(e1, EXCLUDED_TAG, source="test")
        store.add_tag(e2, MATURE_TAG, source="test")
        store.add_tag(e2, EXCLUDED_TAG, source="test")
    return store, (e1, e2, e3)


def make_immature_store(round_no: int = ROUND):
    """种子：没有成熟可沉底标签（只有不足 2 实体的标签与排除标签）。"""
    store = StateStore()
    store.set_round(round_no)
    e1 = store.create_entity("npc", {"core": {"name": "甲"}},
                             source="test", round_no=round_no)
    e2 = store.create_entity("npc", {"core": {"name": "乙"}},
                             source="test", round_no=round_no)
    store.add_tag(e1, IMMATURE_TAG, source="test")
    store.add_tag(e1, EXCLUDED_TAG, source="test")
    store.add_tag(e2, EXCLUDED_TAG, source="test")
    return store, (e1, e2)


def build(store: StateStore, round_no: int = ROUND):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = TagSettling()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
                        bus, SID, round_no)
    module._last_ctx = ctx
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_hooks(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
              text: str = "炉火渐暗，甲与乙都没有说话。",
              tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = ROUND) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


def weight_of(store: StateStore, eid: str, tag: str):
    for t in store.get_tags(eid):
        if t.get("tag") == tag:
            return t.get("weight")
    return None


def tag_weight(tags: list[dict], tag: str):
    for t in tags:
        if t.get("tag") == tag:
            return t.get("weight")
    return None


def expected_ops(e1: str, e2: str, round_no: int = ROUND) -> list[dict]:
    return [
        {"op": "reinforce_tag", "target": e1, "tag": MATURE_TAG, "amount": 1.0},
        {"op": "reinforce_tag", "target": e2, "tag": MATURE_TAG, "amount": 1.0},
        {"op": "write_foundation", "key": "settled_tags",
         "value": {"round": round_no, "tags": {MATURE_TAG: 2}},
         "layer": "global"},
        {"op": "append_event", "actor": "标签沉底", "target": "世界",
         "action": "沉底结算", "detail": MATURE_TAG},
    ]


def expected_writes(e1: str, e2: str) -> list[dict]:
    return [
        {"op": "reinforce_tag", "target": e1, "tag": MATURE_TAG, "amount": 1.0},
        {"op": "reinforce_tag", "target": e2, "tag": MATURE_TAG, "amount": 1.0},
        {"op": "write_foundation", "type": "world_foundation",
         "key": "settled_tags", "layer": "global"},
        {"op": "append_event", "actor": "标签沉底", "target": "世界",
         "action": "沉底结算"},
    ]


def check_committed_state(store: StateStore, e1: str, e2: str, *,
                          weight: float = 2.0, events: int = 1) -> bool:
    evs = store.get_events()
    return (weight_of(store, e1, MATURE_TAG) == weight
            and weight_of(store, e2, MATURE_TAG) == weight
            and weight_of(store, e1, IMMATURE_TAG) == 1.0
            and weight_of(store, e1, EXCLUDED_TAG) == 1.0
            and weight_of(store, e2, EXCLUDED_TAG) == 1.0
            and store.get_data("world_foundation", "settled_tags") == SETTLED
            and store.get_foundation_layer("settled_tags") == "global"
            and len(evs) == events
            and all(e.get("actor") == "标签沉底"
                    and e.get("target") == "世界"
                    and e.get("action") == "沉底结算"
                    and e.get("detail") == MATURE_TAG for e in evs))


# ============================================================
# T01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_t01_old_path() -> None:
    print("-- T01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store, (e1, e2, _e3) = make_store()
        gateway, bus, _module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store)
        check("T01 开关 0：旧路径直接 reinforce_tag / settled_tags / event，trace 保留",
              check_committed_state(store, e1, e2)
              and any(t.get("module") == MODULE_NAME and t.get("event") == "settle"
                      and f"1 个高频标签沉底：['{MATURE_TAG}']" in str(t.get("detail", ""))
                      for t in bus.current_trace()[trace_before:])
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"tags_e1": store.get_tags(e1),
                     "foundation": store.get_data("world_foundation", "settled_tags"),
                     "trace": bus.current_trace()[trace_before:]}))
        # 不足门槛 / 排除标签：不写 foundation、不写 event、不 trace
        store_i, _ents_i = make_immature_store()
        gateway_i, bus_i, _m_i, _c_i = build(store_i)
        gateway_i.begin_round(session_id=SID, round_no=ROUND)
        tb_i = len(bus_i.current_trace())
        run_hooks(bus_i, gateway_i, store_i)
        check("T01 开关 0：不成熟标签 / 场外氛围 不沉底、不写 foundation/event/trace",
              store_i.get_data("world_foundation", "settled_tags") is None
              and store_i.get_events() == []
              and bus_i.current_trace()[tb_i:] == [],
              brief({"foundation": store_i.get_data("world_foundation", "settled_tags"),
                     "trace": bus_i.current_trace()[tb_i:]}))
        # interval 门控：第 1 轮（10 的倍数之外）不结算
        store_r1, (r1e1, r1e2, _r1e3) = make_store(round_no=1)
        gateway_r1, bus_r1, module_r1, ctx_r1 = build(store_r1, round_no=1)
        gateway_r1.begin_round(session_id=SID, round_no=1)
        module_r1.on_round_end(ctx_r1, "第一轮。", [])
        check("T01 开关 0：interval=10 门控（第 1 轮不结算、不改状态）",
              weight_of(store_r1, r1e1, MATURE_TAG) == 1.0
              and weight_of(store_r1, r1e2, MATURE_TAG) == 1.0
              and store_r1.get_data("world_foundation", "settled_tags") is None
              and store_r1.get_events() == [],
              brief({"e1": store_r1.get_tags(r1e1),
                     "foundation": store_r1.get_data("world_foundation", "settled_tags")}))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()[0]
        e1, e2 = "npc_1", "npc_2"
        gateway, bus, _module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus, gateway, store)
        check("T01 开关 1 无作用域：旧路径直接写 tags / foundation / event",
              check_committed_state(store, e1, e2)
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"tags": store.get_tags(e1),
                     "foundation": store.get_data("world_foundation", "settled_tags")}))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2, (e1b, e2b, _e3b) = make_store()
        gateway2, bus2, module2, ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        with state_access.writer_scope(MODULE_NAME):
            module2.on_round_end(ctx2, "甲与乙沉默。", [])
        check("T01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案",
              check_committed_state(store2, e1b, e2b)
              and scope2 is not None and scope2.proposals == []
              and snap(store2) != before2,
              brief({"proposals": len(scope2.proposals) if scope2 else None,
                     "tags": store2.get_tags(e1b)}))

        # 旧假 AI 无 current_proposal_builder 访问口 → 旧路径
        store3, (e1c, e2c, _e3c) = make_store()
        gateway3, bus3, module3, _ctx3 = build(store3)
        ctx_legacy = ModuleContext(store3, LegacyAI(), bus3, SID, ROUND)
        gateway3.begin_round(session_id=SID, round_no=ROUND)
        with state_access.writer_scope(MODULE_NAME):
            module3.on_round_end(ctx_legacy, "旧假 AI。", [])
        check("T01 旧假 AI 无访问口：旧路径写、无异常",
              check_committed_state(store3, e1c, e2c)
              and gateway3.current_proposal_scope() is None,
              brief({"tags": store3.get_tags(e1c),
                     "foundation": store3.get_data("world_foundation", "settled_tags")}))


# ============================================================
# T02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_t02_proposal_and_commit() -> None:
    print("-- T02 开关 1：钩子提案同作用域 / reinforce_tag+foundation+event / 提交 --")
    with env_switch("1"):
        store, (e1, e2, _e3) = make_store()
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        draft = "炉火渐暗，甲与乙都没有说话。"
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, draft, [])

        prop = scope.proposals[0] if scope.proposals else None
        check("T02 提案期不落盘（tags / foundation / event 未写、快照不变、1 个提案）",
              store.get_data("world_foundation", "settled_tags") is None
              and weight_of(store, e1, MATURE_TAG) == 1.0
              and weight_of(store, e2, MATURE_TAG) == 1.0
              and store.get_events() == []
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"proposals": len(scope.proposals),
                     "foundation": store.get_data("world_foundation", "settled_tags")}))
        check("T02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:on_round_end:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and int(prop.intent_id.rsplit(":", 1)[-1]) >= 1
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key),
              brief(prop.public() if prop else None))
        check("T02 提案 ops：reinforce_tag x2 + write_foundation + append_event（顺序不变）",
              prop is not None and prop.ops == expected_ops(e1, e2)
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("T02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))
        check("T02 提案期读己写：作用域 tags 加权 / settled_tags 可见；trace 保留",
              tag_weight(scope.get_tags(e1), MATURE_TAG) == 2.0
              and tag_weight(scope.get_tags(e2), MATURE_TAG) == 2.0
              and tag_weight(scope.get_tags(e1), IMMATURE_TAG) == 1.0
              and tag_weight(scope.get_tags(e1), EXCLUDED_TAG) == 1.0
              and scope.get_data("world_foundation", "settled_tags") == SETTLED
              and any(t.get("module") == MODULE_NAME and t.get("event") == "settle"
                      and f"1 个高频标签沉底：['{MATURE_TAG}']" in str(t.get("detail", ""))
                      for t in bus.current_trace()[trace_before:]),
              brief({"scope_tags": scope.get_tags(e1),
                     "scope_foundation": scope.get_data("world_foundation", "settled_tags"),
                     "trace": bus.current_trace()[trace_before:]}))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        check("T02 提交成功：tags 权重 / settled_tags / event 落盘、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and check_committed_state(store, e1, e2)
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"tags_e1": store.get_tags(e1),
                     "foundation": store.get_data("world_foundation", "settled_tags"),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))
        check("T02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == expected_writes(e1, e2)
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# T03 读己写
# ============================================================
def test_t03_read_own_write() -> None:
    print("-- T03 开关 1：读己写（reinforce_tag 提案叠加 / builder 自身读回）--")
    with env_switch("1"):
        store, (e1, e2, _e3) = make_store()
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)

        run_hooks(bus, gateway, store)
        first_weight_e1 = tag_weight(scope.get_tags(e1), MATURE_TAG)
        check("T03 第一次钩子：作用域读到加权 2.0、已提交仍 1.0、未落盘",
              len(scope.proposals) == 1
              and first_weight_e1 == 2.0
              and tag_weight(scope.get_tags(e2), MATURE_TAG) == 2.0
              and weight_of(store, e1, MATURE_TAG) == 1.0
              and weight_of(store, e2, MATURE_TAG) == 1.0
              and store.get_data("world_foundation", "settled_tags") is None
              and store.get_events() == []
              and snap(store) == before,
              brief({"scope_tags": scope.get_tags(e1),
                     "store_tags": store.get_tags(e1)}))

        run_hooks(bus, gateway, store)
        check("T03 第二次钩子读己写：从前序 2.0 再 +1 → 作用域 3.0、仍不落盘",
              len(scope.proposals) == 2
              and all(p.tool == HOOK_TOOL for p in scope.proposals)
              and tag_weight(scope.get_tags(e1), MATURE_TAG) == 3.0
              and tag_weight(scope.get_tags(e2), MATURE_TAG) == 3.0
              and weight_of(store, e1, MATURE_TAG) == 1.0
              and snap(store) == before,
              brief({"scope_tags": scope.get_tags(e1),
                     "store_tags": store.get_tags(e1)}))

        rep = gateway.commit_proposals(state=store, final_text="甲与乙沉默。")
        check("T03 同批提交：两次提案按序加权到 3.0、两条 event、settled_tags 落盘",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and all(r.tool == HOOK_TOOL for r in rep.committed)
              and check_committed_state(store, e1, e2, weight=3.0, events=2),
              brief({"tags_e1": store.get_tags(e1),
                     "events": store.get_events(),
                     "report": rep.public() if rep else None}))

        # builder 自身 ops 读己写 + 不存在的标签不隐式创建
        store2, (e1b, _e2b, _e3b) = make_store()
        gateway2, _bus2, _m2, _c2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        builder = tool_proposal.ProposalBuilder(
            scope2, tool=HOOK_TOOL, writer=MODULE_NAME)
        builder.reinforce_tag(e1b, MATURE_TAG, 1.5)
        builder.reinforce_tag(e1b, "不存在的标签", 5.0)
        own_tags = builder.get_tags(e1b)
        check("T03 builder 自身 reinforce_tag 读回：2.5；不存在标签不创建；scope 基线仍 1.0",
              tag_weight(own_tags, MATURE_TAG) == 2.5
              and tag_weight(own_tags, "不存在的标签") is None
              and tag_weight(scope2.get_tags(e1b), MATURE_TAG) == 1.0
              and weight_of(store2, e1b, MATURE_TAG) == 1.0,
              brief({"own": own_tags, "scope": scope2.get_tags(e1b)}))


# ============================================================
# T04 回滚不落盘
# ============================================================
def test_t04_rollback() -> None:
    print("-- T04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store, (e1, e2, _e3) = make_store()
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store)
        rep = gateway.rollback_proposals(restore=True)
        check("T04 生成期回滚：提案 expired、tags / foundation / 事件不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and weight_of(store, e1, MATURE_TAG) == 1.0
              and weight_of(store, e2, MATURE_TAG) == 1.0
              and store.get_data("world_foundation", "settled_tags") is None
              and store.get_events() == [],
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))

        store2, (e1b, e2b, _e3b) = make_store()
        gateway2, bus2, _m2, _c2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text="甲与乙沉默。")
        check("T04 前置：提交后 tags 2.0 / settled_tags / 1 事件已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and check_committed_state(store2, e1b, e2b),
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("T04 提交后 restore 回滚：tags / foundation / 事件回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and weight_of(store2, e1b, MATURE_TAG) == 1.0
              and weight_of(store2, e2b, MATURE_TAG) == 1.0
              and store2.get_data("world_foundation", "settled_tags") is None
              and store2.get_events() == []
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# T05 system_record 证据
# ============================================================
def test_t05_system_record() -> None:
    print("-- T05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store, (e1, e2, _e3) = make_store()
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        run_hooks(bus, gateway, store, "", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("T05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and prop.ops == expected_ops(e1, e2),
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store,
                                       final_text="终稿正文与引文无关。")
        check("T05 无叙事引文仍提交成功：tags / foundation / event 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and check_committed_state(store, e1, e2),
              brief({"report": rep.public() if rep else None,
                     "tags": store.get_tags(e1)}))


# ============================================================
# T06 owner 审计
# ============================================================
def test_t06_owner_audit() -> None:
    print("-- T06 开关 1：owner 审计记在 tag_settling 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = True
            store, (e1, e2, _e3) = make_store()
            gateway, bus, _module, _ctx = build(store)
            scope = open_scope(gateway, store)
            draft = "炉火渐暗，甲与乙都没有说话。"
            run_hooks(bus, gateway, store, draft, [])
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            tag_recs = [r for r in recs if r.get("state_type") == "tag"]
            foundation_recs = [r for r in recs
                               if r.get("state_type") == "world_foundation"]
            event_recs = [r for r in recs if r.get("state_type") == "event_log"]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("T06 回执 writer/actor/tool 记在 tag_settling 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("T06 tag reinforce_tag 审计归 tag_settling（无 violation）",
                  len(tag_recs) >= 2
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("op") == "reinforce_tag"
                          and r.get("violation") is False
                          for r in tag_recs),
                  brief(tag_recs))
            check("T06 world_foundation 审计归 tag_settling（无 violation）",
                  len(foundation_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in foundation_recs),
                  brief(foundation_recs))
            check("T06 event_log append_event 审计归 tag_settling（无 violation）",
                  len(event_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in event_recs),
                  brief(event_recs))
            check("T06 提交后 tags 2.0 / settled_tags / 1 事件（owner 硬校验未拦）",
                  scope.status == "committed"
                  and check_committed_state(store, e1, e2),
                  brief({"tags_e1": store.get_tags(e1),
                         "events": store.get_events()}))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# T07 interval / 成熟标签 / 场外氛围 / trace
# ============================================================
def test_t07_interval_and_mature() -> None:
    print("-- T07 开关 1：interval 门控 / 成熟标签门槛 / 排除场外氛围 / trace --")
    with env_switch("1"):
        # 第 1 轮（interval=10 之外）：不产提案、不写、不 trace
        store1, (_a, _b, _c) = make_store(round_no=1)
        gateway1, bus1, _m1, _c1 = build(store1, round_no=1)
        scope1 = open_scope(gateway1, store1, round_no=1)
        before1 = snap(store1)
        tb1 = len(bus1.current_trace())
        run_hooks(bus1, gateway1, store1, round_no=1)
        check("T07 第 1 轮（非 10 倍数）：不产提案、不写、无 settle trace",
              scope1.proposals == []
              and snap(store1) == before1
              and store1.get_data("world_foundation", "settled_tags") is None
              and store1.get_events() == []
              and bus1.current_trace()[tb1:] == [],
              brief({"proposals": len(scope1.proposals),
                     "trace": bus1.current_trace()[tb1:]}))

        # 第 10 轮：只有不成熟标签 / 排除标签 → 不产提案、不写、不 trace
        store2, _ents2 = make_immature_store(round_no=ROUND)
        gateway2, bus2, _m2, _c2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        tb2 = len(bus2.current_trace())
        run_hooks(bus2, gateway2, store2)
        check("T07 成熟门槛（<2 实体）与场外氛围排除：不产提案、不写、不 trace",
              scope2.proposals == []
              and snap(store2) == before2
              and store2.get_data("world_foundation", "settled_tags") is None
              and store2.get_events() == []
              and bus2.current_trace()[tb2:] == [],
              brief({"proposals": len(scope2.proposals),
                     "trace": bus2.current_trace()[tb2:]}))

        # 第 10 轮 + 成熟标签 + 排除标签：只对成熟标签沉底
        store3, (e1, e2, _e3) = make_store(round_no=ROUND)
        gateway3, bus3, _m3, _c3 = build(store3)
        scope3 = open_scope(gateway3, store3)
        tb3 = len(bus3.current_trace())
        run_hooks(bus3, gateway3, store3)
        prop3 = scope3.proposals[0] if scope3.proposals else None
        check("T07 第 10 轮：仅成熟标签 坚毅 沉底（孤僻/场外氛围不进入 ops）",
              prop3 is not None and prop3.ops == expected_ops(e1, e2)
              and all(op.get("tag") != EXCLUDED_TAG
                      and op.get("tag") != IMMATURE_TAG for op in prop3.ops)
              and any(t.get("module") == MODULE_NAME and t.get("event") == "settle"
                      and f"1 个高频标签沉底：['{MATURE_TAG}']"
                      in str(t.get("detail", ""))
                      for t in bus3.current_trace()[tb3:]),
              brief({"ops": prop3.ops if prop3 else None,
                     "trace": bus3.current_trace()[tb3:]}))


# ============================================================
# T08 静态断言
# ============================================================
def test_t08_static_assertions() -> None:
    print("-- T08 静态断言：双路径 / reinforce_tag op / 清单 / 默认开关 --")
    source = (ROOT / "coc" / "tag_settling.py").read_text(encoding="utf-8")
    proposal_src = (ROOT / "engine" / "tool_proposal.py").read_text(encoding="utf-8")
    docs_src = (ROOT / "docs" / "TOOL-TWO-PHASE.md").read_text(encoding="utf-8")
    on_round_end = source.split("    def on_round_end", 1)[1].split(
        "    def _settle_via_builder", 1)[0]
    builder_path = source.split("    def _settle_via_builder", 1)[1]
    hook_proposal = source.split("    @staticmethod", 1)[1].split(
        "    def on_round_end", 1)[0]

    check("T08 on_round_end 有 builder 分支（经 _hook_proposal）",
          "def _hook_proposal(ctx: ModuleContext):" in source
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in hook_proposal
          and "_hook = self._hook_proposal(ctx)" in on_round_end
          and "if _hook is not None:" in on_round_end
          and "self._settle_via_builder(_hook, ctx)" in on_round_end)
    check("T08 builder 分支的 tag 读取 / reinforce_tag / foundation / event 只经 builder",
          "builder.list_entities(only_world=True)" in builder_path
          and 'builder.get_tags(ent["id"])' in builder_path
          and "builder.reinforce_tag(eid, tag, amount=1.0)" in builder_path
          and 'builder.write_foundation("settled_tags",' in builder_path
          and 'builder.append_event("标签沉底", "世界", "沉底结算",' in builder_path
          and "builder.scope.round_no" in builder_path)
    check("T08 builder 分支不直接触碰 ctx.state（不写已提交 StateStore）",
          "ctx.state" not in builder_path
          and "ctx.state" not in on_round_end.split("if _hook is not None:", 1)[1]
          .split("return", 1)[0])
    check("T08 无 builder 旧路径逐字保留（直接 ctx.state 读写）",
          "ctx.state.list_entities(only_world=True)" in on_round_end
          and 'ctx.state.get_tags(ent["id"])' in on_round_end
          and "ctx.state.reinforce_tag(eid, tag, amount=1.0, source=self.name)"
          in on_round_end
          and 'ctx.state.write_foundation("settled_tags",' in on_round_end
          and 'ctx.state.append_event("标签沉底", "世界", "沉底结算",' in on_round_end)
    check("T08 interval / 成熟标签 / 排除场外氛围 / trace 保留",
          'TUNABLE["tag_settling"]' in on_round_end
          and 'cfg["settle_interval"]' in on_round_end
          and 'cfg["settle_min_entities"]' in on_round_end
          and 'tag == "场外氛围"' in on_round_end
          and 'cfg["settle_min_entities"]' in builder_path
          and 'tag == "场外氛围"' in builder_path
          and 'ctx.bus.trace(self.name, "settle"' in on_round_end
          and 'ctx.bus.trace(self.name, "settle"' in builder_path)
    check("T08 不新增其他 tag op（tag_settling 无 add_tag / remove_tag / 私有写口）",
          all(name not in source for name in
              ("add_tag(", "remove_tag(", "._tags", "._tag_index",
               ".create_entity(", ".update_entity(", ".set_data("))
          and "def on_round_end" in source
          and "def on_register" not in source
          and "def on_player_input" not in source)
    check("T08 ProposalBuilder.reinforce_tag 记录 op；不新增其他 tag 写口",
          "def reinforce_tag(self, entity_id: str, tag: str," in proposal_src
          and '"op": "reinforce_tag", "target": str(entity_id)' in proposal_src
          and "def remove_tag" not in proposal_src
          and "def clear_tags" not in proposal_src
          and 'elif kind == "reinforce_tag":' in proposal_src
          and "state.reinforce_tag(target, tag, amount=amount," in proposal_src)
    check("T08 reinforce_tag 回执 / 读己写接入，_apply_ops 用 StateStore 公开写口",
          '{"op": "reinforce_tag", "target": target,' in proposal_src
          and '"tag": tag, "amount": amount}' in proposal_src
          and "def reinforce_tag(self, entity_id: str, tag: str," in proposal_src
          and 'own = [op for op in self.ops' in proposal_src
          and 'op.get("op") in ("add_tag", "reinforce_tag")' in proposal_src
          and 'elif kind == "reinforce_tag":' in proposal_src)
    check("T08 工具 schema 未扩充（tag_settling 无工具 / 无 schema / 无提示词）",
          "register_tool" not in source
          and "parameters=" not in source
          and "add_evidence" not in source
          and "add_system_record" not in source)
    check("T08 集中清单 EXPECTED_HOOK_TOOLS 含 tag_settling、ROUND1 不含",
          "hook__tag_settling__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__tag_settling__on_round_end" not in ROUND1_HOOK_TOOLS
          and "hook__time_flow__on_round_end" in ROUND1_HOOK_TOOLS
          and "hook__world_update__on_round_end" not in ROUND1_HOOK_TOOLS,
          repr({"expected": EXPECTED_HOOK_TOOLS,
                "round1": ROUND1_HOOK_TOOLS}))
    check("T08 文档记录 tag_settling 钩子迁移与 reinforce_tag op",
          "tag_settling.on_round_end" in docs_src
          and "reinforce_tag" in docs_src
          and "hook__tag_settling__on_round_end" in docs_src)
    check("T08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("标签沉底钩子两阶段迁移（tag_settling.on_round_end + reinforce_tag）：")
    test_t01_old_path()
    test_t02_proposal_and_commit()
    test_t03_read_own_write()
    test_t04_rollback()
    test_t05_system_record()
    test_t06_owner_audit()
    test_t07_interval_and_mature()
    test_t08_static_assertions()
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（只用临时目录）",
          _TREE_BEFORE is not None and after == _TREE_BEFORE,
          brief({"before": _TREE_BEFORE, "after": after}))
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
