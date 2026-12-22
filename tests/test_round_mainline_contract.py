# -*- coding: utf-8 -*-
"""统一轮级主线反例测试。

覆盖 deferred 的 session/round 生命周期、S5 脱离 entity_scan 的兜底、空正文
不补写、pending 关联读回、冲突草稿不进 HIS，以及冲突时 S4/S5 延后的接线。
只用内存状态；不联网、不写日志/存档/__pycache__。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.game_loop import Engine, _round_writes_history  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway, DEFERRED_REASONS  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import reference_resolution  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail and not ok else ""))


def run(coro):
    return asyncio.run(coro)


SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}}}


class Bus:
    def __init__(self) -> None:
        self.rows = []

    def trace(self, *args) -> None:
        self.rows.append(tuple(args))


class FakeLLM:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def stream_chat(self, messages, tools=None, **_kwargs):
        yield {"type": "delta", "text": json.dumps(self.payload, ensure_ascii=False)}


class MiniEngine:
    """只借用真实 _run_commit_stage；无 pre_persist hook，专测 S5 兜底。"""

    _run_commit_stage = Engine._run_commit_stage

    def __init__(self, gateway: ToolGateway) -> None:
        self.state = StateStore()
        self.rules = None
        self.gateway = gateway
        self.llm = None
        self.bus = Bus()
        self.reviewer = self.fact_checker = self.retcon = self.screenwriter = None
        self._fact_sheet_builder = None
        self.sessions = SimpleNamespace(saves_dir="")
        self.messages_text = lambda _messages: ""

    async def _run_stage_hooks(self, _stage, _ctx):
        if False:
            yield {}


def gateway_with_tool(handler) -> ToolGateway:
    gateway = ToolGateway()
    gateway.register_tool("coc__round_probe", "轮级测试工具", SCHEMA,
                          handler, source="coc")
    return gateway


def pending_state(temp_id: str = "temp_1", name: str = "阿七",
                  etype: str = "npc") -> StateStore:
    state = StateStore()
    state.register_type("extraction", 1, "测试")
    state.set_round(3)
    state.set_data("extraction", "temp", [{
        "id": temp_id, "round": 1, "kind": "pending_entity", "name": name,
        "etype": etype, "brief": "", "status": "pending", "refs": 0,
    }], source="test")
    return state


async def scan(state: StateStore, payload: dict, text: str) -> dict:
    scanner = entity_scan.EntityMentionScanner(llm=FakeLLM(payload))
    return await scanner.scan_and_apply(state, text, 3, player_input="", bus=None)


class ConflictProvider:
    """_strict_finalize 的最小 strict_commit provider。"""

    def note_guard_delta(self, *_args, **_kwargs):
        return None

    def request_check(self, _state, _rules, _recon, **kwargs):
        return {"status": "awaiting_player_roll", "request_id": "rid-conflict",
                **kwargs}

    def stash(self, _state, **_kwargs):
        return {"ok": True}

    def note_commit(self, *_args, **_kwargs):
        return {"ok": True}


async def strict_conflict() -> tuple[dict, list[dict]]:
    engine = object.__new__(Engine)
    engine.state = StateStore()
    engine.rules = None
    engine._strict_commit = ConflictProvider()
    engine._kp_reconcile_last = {}
    engine.bus = Bus()
    out = {"round_text": "你受伤了。", "dice_rec": None, "tool_events": []}
    events = []
    async for event in engine._strict_finalize(
            round_no=7, player_input="我格挡", tool_log=[], out=out,
            recon={"commit": False, "kind": "hp", "need_check": "闪避",
                   "conflicts": [{"type": "hp_text"}]},
            raw_text="你受伤了。"):
        events.append(event)
    return out, events


def main() -> int:
    old_scan = config.ENTITY_SCAN_ENABLED
    config.ENTITY_SCAN_ENABLED = True
    try:
        print("统一轮级主线反例：")
        check("deferred reason 集合未扩", DEFERRED_REASONS == frozenset({
            "item_not_registered", "item_not_in_scene", "place_not_registered"}))

        no_error_gateway = gateway_with_tool(lambda _args: {
            "updated": False, "allowed": False, "status": "rejected",
            "reason": "item_not_registered"})
        no_error_gateway.begin_round(session_id="no-error", round_no=1)
        run(no_error_gateway.execute("coc__round_probe", {"name": "灯"}))
        check("无 error 但 status=rejected 不伪装成 applied",
              no_error_gateway.intent_snapshot()[0]["status"] == "deferred")
        no_error_gateway.close_round(session_id="no-error", round_no=1)

        calls = []
        def missing(args):
            calls.append(dict(args))
            return {"error": "未登记", "status": "rejected",
                    "reason": "item_not_registered"}

        gateway = gateway_with_tool(missing)
        gateway.begin_round(session_id="session-a", round_no=1)
        run(gateway.execute("coc__round_probe", {"name": "旧钥匙"}))
        rows = gateway.intent_snapshot()
        check("deferred 携带 session/round/intent_id",
              len(rows) == 1 and rows[0]["status"] == "deferred"
              and rows[0]["session_id"] == "session-a"
              and rows[0]["round_no"] == 1 and bool(rows[0]["intent_id"]))
        opened = gateway.begin_round(session_id="session-b", round_no=1)
        check("跨 session/round 的旧 intent 直接 expired",
              opened["expired"] == 1
              and gateway.intent_snapshot()[0]["status"] == "expired")
        rep = run(gateway.replay_deferred(session_id="session-a", round_no=1))
        check("过期 intent 不被另一会话重放", rep["attempted"] == 0
              and len(calls) == 1)

        ready = {"value": False}
        def eventually(args):
            if not ready["value"]:
                return {"error": "未登记", "status": "rejected",
                        "reason": "item_not_registered"}
            return {"ok": True, "item": args.get("name")}

        gateway2 = gateway_with_tool(eventually)
        mini = MiniEngine(gateway2)
        gateway2.begin_round(session_id="s5", round_no=4)
        run(gateway2.execute("coc__round_probe", {"name": "菜刀"}))
        ready["value"] = True
        out = {"round_text": "我拿起菜刀。", "llm_calls": 0, "pc_name": ""}
        async def settle_nonempty():
            async for _ in mini._run_commit_stage(
                    session_id="s5", player_input="我拿菜刀", round_no=4,
                    is_ooc=False, is_start=False, fact_conflict=False,
                    pc_name="", messages=[], llm_calls=0, tool_log=[],
                    round_text="我拿起菜刀。", out=out):
                pass
        run(settle_nonempty())
        replay = out.get("deferred_replay") or {}
        check("不运行 entity_scan 也由 S5 成功结算一次",
              replay.get("attempted") == 1 and replay.get("succeeded") == 1
              and gateway2.intent_snapshot()[0]["status"] == "applied")

        ready["value"] = False
        gateway2.begin_round(session_id="s5", round_no=5)
        run(gateway2.execute("coc__round_probe", {"name": "手电筒"}))
        out_empty = {"round_text": "", "llm_calls": 0, "pc_name": ""}
        async def settle_empty():
            async for _ in mini._run_commit_stage(
                    session_id="s5", player_input="我拿手电筒", round_no=5,
                    is_ooc=False, is_start=False, fact_conflict=False,
                    pc_name="", messages=[], llm_calls=0, tool_log=[],
                    round_text="", out=out_empty):
                pass
        run(settle_empty())
        check("空候选正文不重放，deferred 置 expired",
              (out_empty["deferred_replay"] or {}).get("expired") == 1
              and gateway2.intent_snapshot()[-1]["status"] == "expired")

        state = pending_state()
        report = run(scan(state, {"mentions": [{
            "text": "阿七", "kind": "person", "candidate_id": "temp_1"}]},
            "阿七站在门口。"))
        row = (state.get_data("extraction", "temp", []) or [{}])[0]
        links = row.get("reference_links") or []
        check("pending 非 place 关联写回原 temp 行",
              row.get("status") == "pending" and len(links) == 1
              and links[0].get("quote") == "阿七"
              and links[0].get("action") == "linked_only"
              and report["counts"].get("created") == 0)
        catalog = reference_resolution.candidate_catalog(state)
        pending = catalog.get("pending") or []
        check("下一轮候选目录可读回关联", bool(pending)
              and pending[0].get("reference_count") == 1
              and (pending[0].get("last_reference") or {}).get("mention") == "阿七")

        state2 = pending_state(name="坡脊南端缺口", etype="place")
        run(scan(state2, {"mentions": [{
            "text": "缺口边", "kind": "place", "candidate_id": "temp_1"}]},
            "他停在原地。"))
        row2 = (state2.get_data("extraction", "temp", []) or [{}])[0]
        check("no-evidence 拒绝可回溯且 pending 不转正",
              row2.get("status") == "pending"
              and (row2.get("last_reference_rejection") or {}).get("reason")
              == "no_evidence" and not state2.list_entities(only_world=False))

        strict_out, _events = run(strict_conflict())
        check("strict 冲突清空正文并保留 pending 骰记录",
              strict_out.get("round_text") == ""
              and (strict_out.get("dice_rec") or {}).get("request_id")
              == "rid-conflict")
        check("冲突草稿不满足 HIS 写入谓词",
              not _round_writes_history(strict_out.get("round_text") or "",
                                        {"soft_failure": True}))

        normal_source = inspect.getsource(Engine._process_round_s1)
        resume_source = inspect.getsource(Engine._strict_resume_round)
        check("冲突轮 S4/S5 延后且续轮复用同一提交阶段",
              "commit_writes_deferred" in normal_source
              and "_run_commit_stage" in resume_source)

    finally:
        config.ENTITY_SCAN_ENABLED = old_scan

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
