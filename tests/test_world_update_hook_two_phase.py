# -*- coding: utf-8 -*-
"""世界更新钩子两阶段迁移：world_update.on_round_end 验收
================================================================================


覆盖
----
W01 开关 0 / 开关 1 无作用域 / 开关 1 有作用域但直接调用（无 builder）/
    旧假 AI 无访问口：旧直接路径（直接读 imprint log / world_update_cursor，
    直接写两条 world_foundation，trace 保留），开关 1 无 builder 不产提案；
W02 开关 1：钩子提案进入同一作用域、提案期不落盘、提案字段与 ops 正确、
    提交落两条 foundation（world_update:<round> + world_update_cursor）、
    layer 侧表正确、回执 writer/actor/tool/writes/证据正确；
W03 开关 1：读己写（同作用域第二次钩子读到前序提案写入的 cursor，
    不再重复产提案；作用域读取可见待提交 foundation，已提交仍不变）；
W04 开关 1：回滚（生成期回滚 / 提交后 restore 回滚均不落盘、layer 侧表恢复）；
W05 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
W06 开关 1：owner 审计（提交写入记在 world_update 名下、无 violation）；
W07 开关 0 / 开关 1 一致：interval 间隔、按地点聚合 + 行为去重取末三条、
    300 字截断、cursor 过滤、trace 明细；无 recent 不写不 trace；
W08 静态断言：on_round_end 有 builder 分支且 imprint/cursor 读取与两条
    foundation 写入只经 builder、无 builder 旧路径保留、不改其他钩子、
    不新增 op / 工具 schema 改动、集中清单 EXPECTED_HOOK_TOOLS 含
    world_update、默认开关仍 0、目标树卫生。

运行：``python -X utf8 -B tests/test_world_update_hook_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态/无 builder 逐字旧路径；
· 分工原则 / AI 判断权保留：钩子只产提案，程序统一提交，不改叙事、不预判剧情；
· 唯一写口 / 剃刀：复用同一 ProposalScope / ProposalBuilder / commit_round，
  不新增 op、不新增通用层；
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

from _proposal_tools import EXPECTED_HOOK_TOOLS  # noqa: E402

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.world_update import WorldUpdate  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "world_update"
HOOK_TOOL = "hook__world_update__on_round_end"
SID = "s-world-update-hook"
ROUND = 5   # TUNABLE["world_update"]["interval"] 缺省 5

SEED_LOG = [
    {"round": ROUND, "action": "推门", "place": "书房"},
    {"round": ROUND, "action": "翻找", "place": "书房"},
    {"round": ROUND, "action": "推门", "place": "书房"},
    {"round": ROUND, "action": "阅读", "place": "走廊"},
]
SUMMARY_5 = "至第5轮：书房：推门、翻找（共3条）；走廊：阅读（共1条）"
TRACE_4 = "压缩写入 4 条印记（2 地点）"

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


def expected_summary(round_no: int, recent: list[dict]) -> str:
    """与模块压缩规则同口径的期望摘要（按地点聚合 / 末三条去重 / 300 字截断）。"""
    by_place: dict[str, list] = {}
    for e in recent:
        by_place.setdefault(e.get("place", "未知"), []).append(e)
    lines = []
    for place, items in by_place.items():
        acts = "、".join(dict.fromkeys(i["action"] for i in items[-3:]))
        lines.append(f"{place}：{acts}（共{len(items)}条）")
    return f"至第{round_no}轮：" + "；".join(lines)[:300]


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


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


def make_store(round_no: int = ROUND) -> StateStore:
    store = StateStore()
    store.register_type("imprint", version=1,
                        description="玩家行为印记（测试）")
    store.set_round(round_no)
    return store


def seed_log(store: StateStore, entries: list[dict] | None = None,
             cursor: int = 0) -> None:
    store.set_data("imprint", "log",
                   SEED_LOG if entries is None else entries, source="test")
    if cursor:
        store.set_data("world_foundation", "world_update_cursor", cursor,
                       source="test")


def build(store: StateStore, round_no: int = ROUND):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = WorldUpdate()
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
              text: str = "书房的抽屉被翻得乱七八糟。",
              tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = ROUND) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


# ============================================================
# W01 开关 0 / 无 builder：旧直接路径
# ============================================================
def test_w01_old_path() -> None:
    print("-- W01 开关 0 / 开关 1 无作用域 / 无 builder：旧直接路径 --")
    with env_switch("0"):
        store = make_store()
        seed_log(store)
        gateway, bus, _module, _ctx = build(store)
        before_trace = len(bus.current_trace())
        gateway.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus, gateway, store, "书房被翻过。", [])
        check("W01 开关 0：旧路径直接写两条 foundation（world_update:5 + cursor）",
              store.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND}
              and store.get_data("world_foundation", "world_update_cursor") == ROUND
              and store.get_foundation_layer(f"world_update:{ROUND}") == "global"
              and store.get_foundation_layer("world_update_cursor") == "global"
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief({"foundation": store.get_data(
                  "world_foundation", f"world_update:{ROUND}"),
                  "cursor": store.get_data(
                      "world_foundation", "world_update_cursor")}))
        check("W01 开关 0：trace 保留（module / update / 明细）",
              any(t.get("module") == MODULE_NAME and t.get("event") == "update"
                  and t.get("detail") == TRACE_4
                  for t in bus.current_trace()[before_trace:]),
              brief(bus.current_trace()[before_trace:]))

        # 无 recent（印记轮次 <= cursor）→ 不写、不 trace
        store_n = make_store()
        seed_log(store_n, [{"round": 4, "action": "旧事", "place": "旧地"}],
                 cursor=4)
        gateway_n, bus_n, _m_n, _c_n = build(store_n)
        gateway_n.begin_round(session_id=SID, round_no=ROUND)
        trace_n = len(bus_n.current_trace())
        run_hooks(bus_n, gateway_n, store_n, "没有新印记。", [])
        check("W01 开关 0：无 recent 不写 foundation、不 trace",
              store_n.get_data("world_foundation", f"world_update:{ROUND}") is None
              and store_n.get_data("world_foundation", "world_update_cursor") == 4
              and not any(t.get("module") == MODULE_NAME
                          and t.get("event") == "update"
                          for t in bus_n.current_trace()[trace_n:]),
              brief(bus_n.current_trace()[trace_n:]))

    with env_switch("1"):
        # 开关 1 但无提案作用域 → begin_hook_proposal 返回 None → 旧路径
        store = make_store()
        seed_log(store)
        gateway, bus, _module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus, gateway, store, "书房被翻过。", [])
        check("W01 开关 1 无作用域：旧路径直接写 foundation、无提案",
              store.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND}
              and store.get_data("world_foundation", "world_update_cursor") == ROUND
              and gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None,
              brief(store.get_data("world_foundation", f"world_update:{ROUND}")))

        # 开关 1 有作用域但直接调用钩子（无 builder 绑定）→ 旧路径
        store2 = make_store()
        seed_log(store2)
        gateway2, bus2, module2, ctx2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        trace2 = len(bus2.current_trace())
        with state_access.writer_scope(MODULE_NAME):
            module2.on_round_end(ctx2, "书房被翻过。", [])
        check("W01 开关 1 直接调用（无 builder）：旧路径直接写、不产提案、trace 保留",
              store2.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND}
              and scope2 is not None and scope2.proposals == []
              and snap(store2) != before2
              and any(t.get("module") == MODULE_NAME and t.get("event") == "update"
                      and t.get("detail") == TRACE_4
                      for t in bus2.current_trace()[trace2:]),
              brief({"foundation": store2.get_data(
                  "world_foundation", f"world_update:{ROUND}"),
                  "proposals": len(scope2.proposals) if scope2 else None}))

        # 旧假 AI 无 current_proposal_builder 访问口 → 旧路径
        class LegacyAI:
            pass

        store3 = make_store()
        seed_log(store3)
        gateway3, bus3, module3, _ctx3 = build(store3)
        ctx_legacy = ModuleContext(store3, LegacyAI(), bus3, SID, ROUND)
        gateway3.begin_round(session_id=SID, round_no=ROUND)
        with state_access.writer_scope(MODULE_NAME):
            module3.on_round_end(ctx_legacy, "旧假 AI。", [])
        check("W01 旧假 AI 无访问口：走旧路径写 foundation、无异常",
              store3.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND}
              and store3.get_data("world_foundation", "world_update_cursor") == ROUND
              and gateway3.current_proposal_scope() is None,
              brief(store3.get_data("world_foundation", f"world_update:{ROUND}")))


# ============================================================
# W02 钩子提案同作用域 / 提交 / 字段
# ============================================================
def test_w02_proposal_and_commit() -> None:
    print("-- W02 开关 1：钩子提案同作用域 / 提交 / 两条 foundation --")
    with env_switch("1"):
        store = make_store()
        seed_log(store)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        draft = "书房抽屉大开，旧信散落一地。"
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, draft, [])

        prop = scope.proposals[0] if scope.proposals else None
        check("W02 提案期不落盘（两条 foundation 未写、StateStore 快照不变、1 个提案）",
              store.get_data("world_foundation", f"world_update:{ROUND}") is None
              and store.get_data("world_foundation", "world_update_cursor") is None
              and snap(store) == before
              and len(scope.proposals) == 1,
              brief({"world_update": store.get_data(
                  "world_foundation", f"world_update:{ROUND}"),
                  "proposals": len(scope.proposals)}))
        check("W02 钩子提案字段唯一：tool/intent/writer/args/idempotency",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.writer == MODULE_NAME
              and prop.intent_id.startswith(
                  f"hook:{MODULE_NAME}:on_round_end:r{ROUND}:")
              and prop.intent_id.rsplit(":", 1)[-1].isdigit()
              and int(prop.intent_id.rsplit(":", 1)[-1]) >= 1
              and prop.args == {"module": MODULE_NAME, "hook": "on_round_end"}
              and bool(prop.idempotency_key),
              brief(prop.public() if prop else None))
        expected_ops = [
            {"op": "write_foundation", "key": f"world_update:{ROUND}",
             "value": {"summary": SUMMARY_5, "cursor": ROUND},
             "layer": "global"},
            {"op": "write_foundation", "key": "world_update_cursor",
             "value": ROUND, "layer": "global"},
        ]
        check("W02 提案 ops：两条 write_foundation（world_update:<round> + cursor，layer=global）",
              prop is not None and prop.ops == expected_ops
              and prop.status == "proposed",
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("W02 证据为程序侧 system_record（record_id/tool 匹配提案）",
              prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_id == prop.intent_id
              and evid[0].record_tool == HOOK_TOOL
              and evid[0].status == "active"
              and evid[0].quote == "",
              brief([a.public() for a in evid]))
        check("W02 提案期 trace 保留（module / update / 明细）",
              any(t.get("module") == MODULE_NAME and t.get("event") == "update"
                  and t.get("detail") == TRACE_4
                  for t in bus.current_trace()[trace_before:]),
              brief(bus.current_trace()[trace_before:]))

        rep = gateway.commit_proposals(state=store, final_text=draft)
        receipt = rep.committed[0] if rep and rep.committed else None
        check("W02 提交成功：两条 foundation 落盘、layer=global、无拒绝/回滚",
              rep is not None and rep.rolled_back is False
              and rep.error == "" and len(rep.committed) == 1
              and store.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND}
              and store.get_data("world_foundation", "world_update_cursor") == ROUND
              and store.get_foundation_layer(f"world_update:{ROUND}") == "global"
              and store.get_foundation_layer("world_update_cursor") == "global"
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and prop is not None and prop.status == "committed",
              brief({"foundation": store.get_data(
                  "world_foundation", f"world_update:{ROUND}"),
                  "report": rep.public() if rep else None}))
        check("W02 回执 writer/actor/tool/writes/证据正确",
              receipt is not None and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME and receipt.tool == HOOK_TOOL
              and receipt.writes == [
                  {"op": "write_foundation", "type": "world_foundation",
                   "key": f"world_update:{ROUND}", "layer": "global"},
                  {"op": "write_foundation", "type": "world_foundation",
                   "key": "world_update_cursor", "layer": "global"},
              ]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == HOOK_TOOL
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))


# ============================================================
# W03 读己写
# ============================================================
def test_w03_read_own_write() -> None:
    print("-- W03 开关 1：读己写（同作用域第二次钩子读到前序 cursor 提案）--")
    with env_switch("1"):
        store = make_store()
        seed_log(store)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "第一轮。", [])
        first_prop = scope.proposals[0] if scope.proposals else None
        check("W03 第一次钩子：提案写 cursor=5，作用域读取可见、已提交未写",
              first_prop is not None
              and first_prop.ops[1] == {"op": "write_foundation",
                                        "key": "world_update_cursor",
                                        "value": ROUND, "layer": "global"}
              and scope.get_data("world_foundation", "world_update_cursor") == ROUND
              and store.get_data("world_foundation", "world_update_cursor",
                                 None) is None
              and snap(store) == before,
              brief({"ops": first_prop.ops if first_prop else None,
                     "scope_cursor": scope.get_data(
                         "world_foundation", "world_update_cursor"),
                     "store_cursor": store.get_data(
                         "world_foundation", "world_update_cursor", None)}))
        run_hooks(bus, gateway, store, "第一轮。", [])
        check("W03 第二次钩子读己写：读到前序 cursor=5 → recent 为空、不追加提案",
              len(scope.proposals) == 1
              and scope.get_data("world_foundation", "world_update_cursor") == ROUND
              and store.get_data("world_foundation", "world_update_cursor",
                                 None) is None,
              brief({"proposals": len(scope.proposals),
                     "scope_cursor": scope.get_data(
                         "world_foundation", "world_update_cursor")}))
        rep = gateway.commit_proposals(state=store, final_text="第一轮。")
        check("W03 同批提交：仅 1 条钩子提案，最终 cursor/摘要落盘",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and store.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND}
              and store.get_data("world_foundation", "world_update_cursor") == ROUND,
              brief({"foundation": store.get_data(
                  "world_foundation", f"world_update:{ROUND}"),
                  "report": rep.public() if rep else None}))


# ============================================================
# W04 回滚不落盘
# ============================================================
def test_w04_rollback() -> None:
    print("-- W04 开关 1：回滚（生成期 / 提交后 restore）--")
    with env_switch("1"):
        store = make_store()
        seed_log(store)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, "书房。", [])
        rep = gateway.rollback_proposals(restore=True)
        check("W04 生成期回滚：提案 expired、两条 foundation 不落盘、快照不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and snap(store) == before
              and store.get_data("world_foundation", f"world_update:{ROUND}") is None
              and store.get_data("world_foundation", "world_update_cursor") is None,
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))

        store2 = make_store()
        seed_log(store2)
        gateway2, bus2, _m2, _c2 = build(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        run_hooks(bus2, gateway2, store2, "书房。", [])
        rep_commit = gateway2.commit_proposals(
            state=store2, final_text="书房在雨里安静下来。")
        check("W04 前置：提交后两条 foundation 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and store2.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND}
              and store2.get_data("world_foundation", "world_update_cursor") == ROUND,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("W04 提交后 restore 回滚：foundation / layer 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and snap(store2) == before2
              and store2.get_data("world_foundation", f"world_update:{ROUND}") is None
              and store2.get_data("world_foundation", "world_update_cursor") is None
              and store2.get_foundation_layer(f"world_update:{ROUND}", None) is None
              and store2.get_foundation_layer("world_update_cursor", None) is None
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# W05 system_record 证据
# ============================================================
def test_w05_system_record() -> None:
    print("-- W05 开关 1：system_record 证据（草稿为空仍可提交）--")
    with env_switch("1"):
        store = make_store()
        seed_log(store)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        round_scope.clear()
        run_hooks(bus, gateway, store, "", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("W05 钩子写入只有 system_record 证据（无叙事引文/不依赖草稿）",
              prop is not None and len(prop.evidence) == 1
              and prop.evidence[0].kind == "system_record"
              and prop.evidence[0].record_id == prop.intent_id
              and prop.evidence[0].record_tool == HOOK_TOOL
              and prop.evidence[0].status == "active"
              and [op.get("op") for op in prop.ops]
              == ["write_foundation", "write_foundation"],
              brief(prop.public() if prop else None))
        rep = gateway.commit_proposals(state=store, final_text="终稿正文与引文无关。")
        check("W05 无叙事引文仍提交成功：两条 foundation 落盘、不 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                      for r in rep.rejected)
              and store.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND}
              and store.get_data("world_foundation", "world_update_cursor") == ROUND,
              brief({"report": rep.public() if rep else None,
                     "foundation": store.get_data(
                         "world_foundation", f"world_update:{ROUND}")}))


# ============================================================
# W06 owner 审计
# ============================================================
def test_w06_owner_audit() -> None:
    print("-- W06 开关 1：owner 审计记在 world_update 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            seed_log(store)
            gateway, bus, _module, _ctx = build(store)
            scope = open_scope(gateway, store)
            run_hooks(bus, gateway, store, "书房。", [])
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(
                state=store, final_text="书房在暗处响了一声。")
            recs = state_access.take_owner_audit()
            found_recs = [r for r in recs
                          if r.get("state_type") == "world_foundation"]
            receipt = rep.committed[0] if rep and rep.committed else None
            check("W06 回执 writer/actor/tool 记在 world_update 名下",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and receipt is not None
                  and receipt.writer == MODULE_NAME
                  and receipt.actor == MODULE_NAME
                  and receipt.tool == HOOK_TOOL,
                  brief(receipt.public() if receipt else None))
            check("W06 world_foundation 写入审计归 world_update（无 violation）",
                  len(found_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in found_recs),
                  brief(found_recs))
            check("W06 提交后两条 foundation 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and store.get_data("world_foundation", f"world_update:{ROUND}")
                  == {"summary": SUMMARY_5, "cursor": ROUND}
                  and store.get_data("world_foundation", "world_update_cursor") == ROUND,
                  brief(store.get_data("world_foundation", f"world_update:{ROUND}")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# W07 interval / 聚合 / 截断 / cursor 过滤（两路一致）
# ============================================================
def test_w07_interval_aggregation_truncation() -> None:
    print("-- W07 interval / 聚合 / 截断 / cursor 过滤（两路一致）--")
    # interval：非整除轮（1）不产提案、不落盘、不 trace
    with env_switch("1"):
        store = make_store()
        seed_log(store)
        gateway, bus, _module, _ctx = build(store)
        store.set_round(1)
        scope = open_scope(gateway, store, round_no=1)
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, "草稿。", [], round_no=1)
        check("W07 interval：非整除轮（1）不产提案、不落盘、不 trace",
              scope.proposals == []
              and snap(store) == before
              and not any(t.get("module") == MODULE_NAME
                          and t.get("event") == "update"
                          for t in bus.current_trace()[trace_before:]),
              brief({"proposals": len(scope.proposals),
                     "trace": bus.current_trace()[trace_before:]}))

    # 聚合 + 末三条去重 + 摘要（开关 1 提案路径）
    check("W07 期望摘要固定（按地点聚合：书房 3 条去重末三条、走廊 1 条）",
          SUMMARY_5 == expected_summary(ROUND, SEED_LOG)
          and "书房：推门、翻找（共3条）" in SUMMARY_5
          and "走廊：阅读（共1条）" in SUMMARY_5,
          SUMMARY_5)
    with env_switch("1"):
        store = make_store()
        seed_log(store)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        run_hooks(bus, gateway, store, "草稿。", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("W07 聚合：提案 ops 摘要与旧路径同口径",
              prop is not None
              and prop.ops[0]["value"]
              == {"summary": SUMMARY_5, "cursor": ROUND},
              brief(prop.ops if prop else None))
    with env_switch("0"):
        store_o = make_store()
        seed_log(store_o)
        gateway_o, bus_o, _module_o, _ctx_o = build(store_o)
        gateway_o.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus_o, gateway_o, store_o, "草稿。", [])
        check("W07 聚合：旧路径 foundation 值一致",
              store_o.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": SUMMARY_5, "cursor": ROUND},
              brief(store_o.get_data("world_foundation", f"world_update:{ROUND}")))

    # 截断：加入长行为，摘要只保留前 300 字（前缀之外）
    long_entries = [
        {"round": ROUND,
         "action": f"动作{i}" + "很长的行为描述" * 8,
         "place": f"地点{i % 3}"}
        for i in range(12)
    ]
    summary_long = expected_summary(ROUND, long_entries)
    by_place_long: dict[str, list] = {}
    for e in long_entries:
        by_place_long.setdefault(e["place"], []).append(e)
    raw_lines = []
    for place, items in by_place_long.items():
        acts = "、".join(dict.fromkeys(i["action"] for i in items[-3:]))
        raw_lines.append(f"{place}：{acts}（共{len(items)}条）")
    raw_joined = "；".join(raw_lines)
    prefix = f"至第{ROUND}轮："
    check("W07 截断前置：原始聚合行超过 300 字",
          len(raw_joined) > 300 and len(summary_long) == len(prefix) + 300,
          brief({"raw": len(raw_joined), "summary": len(summary_long)}))
    with env_switch("1"):
        store = make_store()
        seed_log(store, long_entries)
        gateway, bus, _module, _ctx = build(store)
        scope = open_scope(gateway, store)
        run_hooks(bus, gateway, store, "草稿。", [])
        prop = scope.proposals[0] if scope.proposals else None
        check("W07 截断（提案）：摘要第 5 轮前缀 + 300 字上限",
              prop is not None
              and prop.ops[0]["value"]
              == {"summary": summary_long, "cursor": ROUND}
              and prop.ops[0]["value"]["summary"]
              == f"至第{ROUND}轮：" + raw_joined[:300],
              brief(prop.ops[0]["value"] if prop else None))
    with env_switch("0"):
        store_o = make_store()
        seed_log(store_o, long_entries)
        gateway_o, bus_o, _module_o, _ctx_o = build(store_o)
        gateway_o.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus_o, gateway_o, store_o, "草稿。", [])
        check("W07 截断（旧路径）：摘要与提案路径一致",
              store_o.get_data("world_foundation", f"world_update:{ROUND}")
              == {"summary": summary_long, "cursor": ROUND},
              brief(store_o.get_data("world_foundation", f"world_update:{ROUND}")))

    # cursor 过滤：只取 round > cursor 的印记
    mixed = [
        {"round": 5, "action": "旧事", "place": "旧地"},
        {"round": 6, "action": "新事", "place": "新地"},
    ]
    expected_10 = "至第10轮：新地：新事（共1条）"
    with env_switch("1"):
        store = make_store(round_no=10)
        seed_log(store, mixed, cursor=5)
        gateway, bus, _module, _ctx = build(store, round_no=10)
        scope = open_scope(gateway, store, round_no=10)
        run_hooks(bus, gateway, store, "草稿。", [], round_no=10)
        prop = scope.proposals[0] if scope.proposals else None
        check("W07 cursor 过滤（提案）：仅 round > cursor 计入、键随作用域轮次",
              prop is not None
              and prop.ops == [
                  {"op": "write_foundation", "key": "world_update:10",
                   "value": {"summary": expected_10, "cursor": 10},
                   "layer": "global"},
                  {"op": "write_foundation", "key": "world_update_cursor",
                   "value": 10, "layer": "global"},
              ],
              brief(prop.ops if prop else None))
    with env_switch("0"):
        store_o = make_store(round_no=10)
        seed_log(store_o, mixed, cursor=5)
        gateway_o, bus_o, _module_o, _ctx_o = build(store_o, round_no=10)
        gateway_o.begin_round(session_id=SID, round_no=10)
        run_hooks(bus_o, gateway_o, store_o, "草稿。", [], round_no=10)
        check("W07 cursor 过滤（旧路径）：与新路径一致",
              store_o.get_data("world_foundation", "world_update:10")
              == {"summary": expected_10, "cursor": 10}
              and store_o.get_data("world_foundation", "world_update_cursor") == 10,
              brief(store_o.get_data("world_foundation", "world_update:10")))


# ============================================================
# W08 静态断言
# ============================================================
def test_w08_static_assertions() -> None:
    print("-- W08 静态断言：双路径 / builder 读写 / 旧路径 / 不新增 op / 集中清单 --")
    source = (ROOT / "coc" / "world_update.py").read_text(encoding="utf-8")
    on_round_end = source.split("def on_round_end", 1)[1].split(
        "def _round_end_via_builder", 1)[0]
    helper = source.split("def _round_end_via_builder", 1)[1].split(
        "def _write_summary", 1)[0]
    old_write = source.split("def _write_summary", 1)[1]

    check("W08 on_round_end 有 builder 分支（经 _hook_proposal / _round_end_via_builder）",
          "def _hook_proposal(ctx: ModuleContext):" in source
          and 'getattr(ctx.ai, "current_proposal_builder", None)' in source
          and "return accessor()" in source
          and "self._hook_proposal(ctx)" in on_round_end
          and "if _hook is not None:" in on_round_end
          and 'self._round_end_via_builder(_hook, ctx, recent, target_layer="global")'
          in on_round_end)
    check("W08 builder 分支：imprint log / cursor 读取只经 builder",
          'log = _hook.get_data("imprint", "log", []) or []' in on_round_end
          and 'cursor = int(_hook.get_data("world_foundation", "world_update_cursor", 0) or 0)'
          in on_round_end
          and 'log = _hook.get_data("imprint", "log", []) or []' in on_round_end
          and '"world_update_cursor"' in on_round_end)
    check("W08 builder 分支：两条 foundation 写入只经 builder、不碰 ctx.state",
          'builder.write_foundation(f"world_update:{round_no}",' in helper
          and 'builder.write_foundation("world_update_cursor", round_no,' in helper
          and "layer=target_layer)" in helper
          and "round_no = builder.scope.round_no" in helper
          and "ctx.state" not in helper)
    check("W08 on_round_end 无 builder 旧路径逐字保留",
          'interval = TUNABLE["world_update"]["interval"]' in on_round_end
          and "if ctx.round_no % interval != 0:" in on_round_end
          and 'log = ctx.state.get_data("imprint", "log", []) or []' in on_round_end
          and 'cursor = int(ctx.state.get_data("world_foundation", "world_update_cursor", 0) or 0)'
          in on_round_end
          and 'recent = [e for e in log if e.get("round", 0) > cursor]'
          in on_round_end
          and 'self._write_summary(ctx, recent, target_layer="global")'
          in on_round_end)
    check("W08 旧 _write_summary 不改（直接写两条 foundation + trace）",
          "builder" not in old_write
          and 'summary = f"至第{ctx.round_no}轮：" + "；".join(lines)[:300]'
          in old_write
          and 'ctx.state.write_foundation(f"world_update:{ctx.round_no}",'
          in old_write
          and '{"summary": summary, "cursor": ctx.round_no},' in old_write
          and "source=self.name, layer=target_layer)" in old_write
          and 'ctx.state.write_foundation("world_update_cursor", ctx.round_no,'
          in old_write
          and 'ctx.bus.trace(self.name, "update", f"压缩写入 {len(recent)} 条印记（{len(by_place)} 地点）")'
          in old_write)
    check("W08 聚合 / 末三条去重 / 300 字截断 / trace 在两路保留",
          'by_place.setdefault(e.get("place", "未知"), []).append(e)' in helper
          and 'by_place.setdefault(e.get("place", "未知"), []).append(e)' in old_write
          and 'i["action"] for i in items[-3:]' in helper
          and 'i["action"] for i in items[-3:]' in old_write
          and "dict.fromkeys" in helper and "dict.fromkeys" in old_write
          and "[:300]" in helper and "[:300]" in old_write
          and 'ctx.bus.trace(self.name, "update", f"压缩写入 {len(recent)} 条印记（{len(by_place)} 地点）")'
          in helper)
    check("W08 不新增 op（只用 write_foundation；无 set_data/append_event/apply_event）",
          ".set_data(" not in source
          and ".append_event(" not in source
          and ".apply_event(" not in source
          and ".update_entity(" not in source
          and ".create_entity(" not in source
          and ".add_tag(" not in source
          and ".set_placement(" not in source
          and "add_evidence" not in source
          and "add_system_record" not in source
          and "builder.write_foundation(" in helper)
    check("W08 不改其他钩子 / 不新增工具（无 on_player_input / pre_persist / on_register / register_tool）",
          "def on_player_input" not in source
          and "def pre_persist" not in source
          and "def on_register" not in source
          and "register_tool" not in source)
    check("W08 集中清单 EXPECTED_HOOK_TOOLS 含 hook__world_update__on_round_end",
          "hook__world_update__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__clue_chain__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__undercurrent__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__check_trigger__on_round_end" in EXPECTED_HOOK_TOOLS
          and "hook__wild_reversal__on_round_end" in EXPECTED_HOOK_TOOLS,
          repr(EXPECTED_HOOK_TOOLS))
    check("W08 开关缺省 0 且环境未残留",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("世界更新钩子两阶段迁移（world_update.on_round_end）：")
    test_w01_old_path()
    test_w02_proposal_and_commit()
    test_w03_read_own_write()
    test_w04_rollback()
    test_w05_system_record()
    test_w06_owner_audit()
    test_w07_interval_aggregation_truncation()
    test_w08_static_assertions()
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
