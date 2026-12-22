# -*- coding: utf-8 -*-
"""轮级状态事务 · 整机轮流程
==========================================


覆盖（整机 + 自定义 Mock 剧本，临时 saves，不联网）
----------------------------------------------------
1. 成功轮：生成期工具写 state 立即可见（同轮第二件工具读回），strict 提交后
   状态保留、history/display 正常落地、trace 无回滚；
2. strict 冲突 / stash：生成期工具改 HP + 写地基 + 交棒 pending → 冲突暂存
   draft + 弹骰；生成期写入（含 HP、地基）回滚；draft 与 pending 保留且
   request_id 对得上；正文不进 history/display；进入前写入与回滚后
   round_guards 的非生成期写入保留；
3. 失败（未预期异常 / EngineError）：生成期工具写 HP + 地基 + pending 后
   生成 LLM 抛错 → 错误事件收尾、生成期写入回滚、pending 保留、history 不污染。

运行：``python -X utf8 -B tests/test_round_state_transaction_flow.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做「本轮生成期写入是否提交」的客观原子边界，不改工具语义、
  不判断叙事内容；
· AI 判断权保留：冲突仍交给既有 strict stash + 骰子 pending 协议，程序不替
  AI 补写正文、不猜数值；
· 有序度：失败轮回滚生成期写入并保留 pending/draft，不让未提交状态泄露；
· 剃刀 / 唯一写口：不新增写口/开关；只复用既有 snapshot/restore 与既有收尾链。
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from config import ERROR_HINTS  # noqa: E402
from engine.errors import EngineError  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402
from coc import dice_offer  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 320) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


# ============================================================
# 剧本后端：只服务主生成调用；对账 / 记录员等工具型调用回 finish_stop
# ============================================================
class ScriptedBackend:
    """actions 按主生成调用顺序消费：emit/tool_calls/raise。"""

    def __init__(self, actions: list[dict]) -> None:
        self.actions = list(actions)
        self.main_calls = 0

    async def __call__(self, client, messages):
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if ("请按协议对账" in joined or "定稿对账工" in joined
                or "记录员" in joined):
            yield {"type": "finish_stop"}
            return
        if not self.actions:
            yield {"type": "finish_stop"}
            return
        action = self.actions.pop(0)
        self.main_calls += 1
        if action.get("raise") is not None:
            raise action["raise"]
        text = action.get("text")
        if text:
            async for ev in client.emit(text):
                yield ev
        tcs = action.get("tool_calls")
        if tcs:
            client.collected_tool_calls = list(tcs)
            yield {"type": "finish_tool_calls"}
            return
        yield {"type": "finish_stop"}


def _build(backend: ScriptedBackend, tmp_saves: str, after_new_game=None):
    engine = build_coc_engine(
        llm=LLMClient(mock_backend=backend, error_hints=ERROR_HINTS),
        saves_dir=tmp_saves,
    )
    for cls in MODULE_CLASSES:
        mod = cls()
        mod.default_enabled = True
        engine.register_module(mod)
    engine.get_module("module_config_parser").load_config()
    stats = engine.rules.roll_stats()
    sid = engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50},
    })
    if after_new_game is not None:
        after_new_game(engine)
    return engine, sid


def _pc_id(engine) -> str:
    for ent in engine.state.list_entities():
        if ent.get("type") == "pc":
            return str(ent["id"])
    raise RuntimeError("no pc")


def _drive(engine, sid: str, player_input: str) -> list[dict]:
    async def _go():
        out: list[dict] = []
        async for ev in engine.process_round(sid, player_input):
            out.append(ev)
        return out
    return asyncio.run(_go())


def _event(events: list[dict], etype: str) -> dict:
    return next((e for e in events if e.get("type") == etype), {})


def _trace_has(events: list[dict], event_name: str) -> bool:
    for ev in events:
        for tr in ev.get("trace") or []:
            if isinstance(tr, dict) and tr.get("event") == event_name:
                return True
    return False


def _register_probe(engine, pc_id: str, *, fail_mode: str = "") -> None:
    """生成期探针工具：op=write/read/hp/conflict/fail。

    fail_mode="conflict" 时在 HP 写入同时写地基与 pending（pending 走
    dice_offer 同款 StateStore 写口；引擎交棒记录由 coc__offer_dice 另件工具给）。
    fail_mode="failure" 时写 HP + 地基 + pending，然后由剧本后端抛错。
    """
    def handler(args: dict) -> dict:
        op = str((args or {}).get("op") or "")
        st = engine.state
        if op == "write":
            st.write_foundation("tx_gen_marker", "gen_value", source="test")
            return {"ok": True, "op": "write"}
        if op == "read":
            seen = st.get_data("world_foundation", "tx_gen_marker", None)
            if seen == "gen_value":
                st.write_foundation("tx_gen_seen", "yes", source="test")
            return {"ok": seen == "gen_value", "seen": seen}
        if op in ("hp", "conflict", "failure"):
            cur = int(st.get_entity(pc_id)["data"]["core"]["hp"])
            st.update_entity(pc_id, {"core": {"hp": cur - 3}}, source="test")
            st.write_foundation("tx_gen_marker", "gen_value", source="test")
            if op in ("conflict", "failure"):
                st.set_data("dice_check", "pending", {
                    "request_id": "tx-fail-pending-1",
                    "skill": "侦查", "difficulty": "常规", "count": 1,
                    "reason": "测试 pending", "base_skill": 20,
                    "target": 40, "round": st.get_round(),
                    "created_at": "2026-01-01 00:00:00",
                    "source": "test", "resume_hint": "",
                }, source="test")
            return {"ok": True, "op": op}
        return {"ok": False, "error": "unknown op"}
    engine.gateway.register_tool(
        "gen__tx_probe", "轮级事务测试探针",
        {"type": "object", "properties": {"op": {"type": "string"}}},
        handler, source="test")


def _ensure_offer_tool(engine) -> None:
    if engine.gateway.has_tool("coc__offer_dice"):
        return

    def offer(args: dict) -> dict:
        return dice_offer.open_pending(
            engine.state, engine.rules,
            str((args or {}).get("skill") or "侦查"),
            (args or {}).get("difficulty") or "常规",
            int((args or {}).get("count") or 1),
            str((args or {}).get("reason") or ""), source="test")
    engine.gateway.register_tool(
        "coc__offer_dice", "测试交棒工具",
        {"type": "object", "properties": {}}, offer, source="test")


# ============================================================
# 1. 成功轮：生成期写入立即可见 + 提交保留
# ============================================================
def test_success_round_keeps_writes() -> None:
    print("-- 成功轮：生成期写入可见并保留 --")
    backend = ScriptedBackend([
        {"tool_calls": [{"id": "t1", "name": "gen__tx_probe",
                         "arguments": json.dumps({"op": "write"})}]},
        {"tool_calls": [{"id": "t2", "name": "gen__tx_probe",
                         "arguments": json.dumps({"op": "read"})}]},
        {"text": "你检查了房间，没有发现异常。"},
    ])
    with tempfile.TemporaryDirectory(prefix="txn-ok-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = _build(backend, tmp)
        pc = _pc_id(engine)
        _register_probe(engine, pc)
        events = _drive(engine, sid, "我检查房间")
        sess = engine.sessions.load(sid) or {}
        kinds = [e.get("type") for e in events]
        check("成功轮：有 round_end/done、无 error",
              "round_end" in kinds and "done" in kinds and "error" not in kinds,
              brief(kinds))
        check("成功轮：生成期第一件工具写入保留",
              engine.state.get_data("world_foundation", "tx_gen_marker")
              == "gen_value",
              repr(engine.state.get_data("world_foundation", "tx_gen_marker")))
        check("成功轮：同轮第二件工具读得到第一件写入（事务内可见）",
              engine.state.get_data("world_foundation", "tx_gen_seen") == "yes",
              repr(engine.state.get_data("world_foundation", "tx_gen_seen")))
        check("成功轮：history 正常写入 assistant",
              any(m.get("role") == "assistant"
                  and "你检查了房间" in str(m.get("content"))
                  for m in (sess.get("history") or [])),
              brief(sess.get("history")))
        check("成功轮：trace 无 round_state_rollback",
              not _trace_has(events, "round_state_rollback"))


# ============================================================
# 2. strict 冲突 / stash：生成期回滚，draft/pending 与非生成期写入保留
# ============================================================
def test_conflict_stash_rolls_back_generation_and_keeps_draft_pending() -> None:
    print("-- 冲突/暂存：回滚生成期，保留 draft/pending --")
    backend = ScriptedBackend([
        {"text": "一阵刺痛从手臂传来，你低头看见血渗了出来。",
         "tool_calls": [
             {"id": "t1", "name": "gen__tx_probe",
              "arguments": json.dumps({"op": "hp"})},
             {"id": "t2", "name": "coc__offer_dice",
              "arguments": json.dumps({"skill": "侦查", "difficulty": "常规",
                                       "count": 1, "reason": "调查"},
                                      ensure_ascii=False)},
         ]},
    ])
    with tempfile.TemporaryDirectory(prefix="txn-stash-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = _build(backend, tmp)
        pc = _pc_id(engine)
        _register_probe(engine, pc)
        _ensure_offer_tool(engine)
        angle = [e for e in engine.state.list_entities() if e.get("type") == "pc"]
        hp0 = int(angle[0]["data"]["core"]["hp"])

        async def pre_gen_hook(ctx):
            # pre_inject 在生成期事务快照之前执行：属于非生成期写入，必须保留
            ctx.state.write_foundation("tx_pre_round", "keep", source="test")

        async def post_rollback_hook(ctx):
            # round_guards 在冲突回滚之后执行：其写入属于非生成期，必须保留
            ctx.state.write_foundation("tx_post_rollback", "keep", source="test")
        engine.add_stage_hook("pre_inject", pre_gen_hook)
        engine.add_stage_hook("round_guards", post_rollback_hook)

        events = _drive(engine, sid, "我检查房间")
        sess = engine.sessions.load(sid) or {}
        kinds = [e.get("type") for e in events]
        hp1 = int(engine.state.get_entity(pc)["data"]["core"]["hp"])
        pending = engine.state.get_data("dice_check", "pending", None) or {}
        draft = engine.state.get_data("strict_commit", "draft", None) or {}
        check_req = _event(events, "check_request")
        check("冲突轮：正常收尾（round_end/check_request/done，无 error）",
              "round_end" in kinds and "check_request" in kinds
              and "done" in kinds and "error" not in kinds, brief(kinds))
        check("冲突轮：生成期 HP 写入已回滚",
              hp1 == hp0, f"hp {hp0}->{hp1}")
        check("冲突轮：生成期地基写入已回滚",
              engine.state.get_data("world_foundation", "tx_gen_marker") is None,
              repr(engine.state.get_data("world_foundation", "tx_gen_marker")))
        check("冲突轮：strict stash draft 保留（正文不进 HIS，改存 draft）",
              bool(draft.get("text")) and bool(draft.get("request_id"))
              and "hp_state_no_check" in (draft.get("conflict_types") or []),
              brief(draft))
        check("冲突轮：骰子 pending 保留（生成期 pending 不丢）",
              bool(pending.get("request_id"))
              and pending.get("skill") == "侦查",
              brief(pending))
        check("冲突轮：draft.request_id 与 pending/check_request 对齐",
              draft.get("request_id") == pending.get("request_id")
              == check_req.get("request_id"),
              brief((draft.get("request_id"), pending.get("request_id"),
                     check_req.get("request_id"))))
        check("冲突轮：history 不写 assistant 正文（冲突正文暂存）",
              not any(m.get("role") == "assistant"
                      for m in (sess.get("history") or [])),
              brief(sess.get("history")))
        check("冲突轮：display 末条 kp 为空",
              bool(sess.get("display")) and sess["display"][-1].get("kp") == "",
              brief(sess.get("display")))
        check("冲突轮：进入前的非生成期写入保留",
              engine.state.get_data("world_foundation", "tx_pre_round") == "keep",
              repr(engine.state.get_data("world_foundation", "tx_pre_round")))
        check("冲突轮：回滚后 round_guards 非生成期写入保留",
              engine.state.get_data("world_foundation", "tx_post_rollback")
              == "keep",
              repr(engine.state.get_data("world_foundation",
                                         "tx_post_rollback")))
        check("冲突轮：trace 记录 round_state_rollback",
              _trace_has(events, "round_state_rollback"))


# ============================================================
# 3. 失败：未预期异常 / EngineError 回滚生成期写入，pending 保留
# ============================================================
def _failure_round(exc: BaseException, label: str) -> None:
    backend = ScriptedBackend([
        {"text": "……",
         "tool_calls": [{"id": "t1", "name": "gen__tx_probe",
                         "arguments": json.dumps({"op": "failure"})}]},
        {"raise": exc},
    ])
    with tempfile.TemporaryDirectory(prefix="txn-fail-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = _build(backend, tmp)
        pc = _pc_id(engine)
        _register_probe(engine, pc)
        angle = [e for e in engine.state.list_entities() if e.get("type") == "pc"]
        hp0 = int(angle[0]["data"]["core"]["hp"])
        events = _drive(engine, sid, "我检查房间")
        sess = engine.sessions.load(sid) or {}
        kinds = [e.get("type") for e in events]
        hp1 = int(engine.state.get_entity(pc)["data"]["core"]["hp"])
        pending = engine.state.get_data("dice_check", "pending", None) or {}
        err = _event(events, "error")
        check(f"{label}：走 error 事件收尾（无 round_end/done）",
              "error" in kinds and "round_end" not in kinds
              and "done" not in kinds, brief(kinds))
        check(f"{label}：生成期 HP 写入已回滚", hp1 == hp0, f"hp {hp0}->{hp1}")
        check(f"{label}：生成期地基写入已回滚",
              engine.state.get_data("world_foundation", "tx_gen_marker") is None,
              repr(engine.state.get_data("world_foundation", "tx_gen_marker")))
        check(f"{label}：骰子 pending 保留（失败也不丢）",
              pending.get("request_id") == "tx-fail-pending-1",
              brief(pending))
        check(f"{label}：history 未污染（未落盘 / 无 assistant）",
              not (sess.get("history") or []), brief(sess.get("history")))
        bus_trace = engine.bus.current_trace()
        check(f"{label}：trace 记录 round_state_rollback",
              any(isinstance(t, dict) and t.get("event") == "round_state_rollback"
                  for t in bus_trace), brief(bus_trace[-4:]))
        check(f"{label}：error 事件存在 message",
              bool(err.get("message")), brief(err))


def test_unexpected_exception_rolls_back() -> None:
    print("-- 失败：未预期异常回滚 --")
    _failure_round(RuntimeError("tx boom"), "未预期异常")


def test_engine_error_rolls_back() -> None:
    print("-- 失败：EngineError 明确失败回滚 --")
    _failure_round(EngineError("tx 明确失败"), "EngineError")


def main() -> int:
    print("轮级状态事务（整机流程）：")
    test_success_round_keeps_writes()
    test_conflict_stash_rolls_back_generation_and_keeps_draft_pending()
    test_unexpected_exception_rolls_back()
    test_engine_error_rolls_back()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
