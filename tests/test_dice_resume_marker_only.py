# -*- coding: utf-8 -*-
"""dice_resume injected 续写 marker-only 修复测试。

覆盖
----
1. injected 骰点结果续写轮 KP 只输出交棒标记、无叙事（marker-only）→ 判无效，
   重试一次让 KP 直接叙述骰点结果；重试成功 → 本轮 ok，不按空成功；
2. 重试后仍只有交棒标记 → 记录失败（soft_failure / empty_output），
   主对话 LLM 只调 2 次（初轮 + 重试一次），不循环、不触发新交棒；
3. 重试后仍为空（无标记无叙事）→ 同样记录失败、不循环；
4. injected 有叙事后再出现 marker → 原路径（marker 截断 + 嵌套交棒/pending）不变；
5. 非 injected 的 marker-only 主轮 → 统一叙事完整门：重试一次，仍无叙事 → 失败，
   不发交棒（injected 既有重试见 1–4）。

运行：``python -X utf8 -B tests/test_dice_resume_marker_only.py``
（必须 ``-B`` / ``PYTHONDONTWRITEBYTECODE=1``：目标树不允许生成 pyc。）
saves 用临时目录；观测关闭 → 不在树内落 logs/saves。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 固定确定性路径：标记协议开、回检关、严格提交关、标记带参程序兜底开、
# 意图路由关（避免非 injected 对照受路由门影响）。
os.environ["ENGINE_MOCK"] = "1"
os.environ["COC_DICE_RECHECK"] = "0"
os.environ["COC_STRICT_COMMIT"] = "0"
os.environ["COC_DICE_MARKER"] = "1"
os.environ["DICE_MARKER_PARAMS"] = "1"
os.environ["INTENT_ROUTER"] = "0"

import engine.game_loop as game_loop  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402
from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def _record() -> dict:
    return {
        "request_id": "marker-only-1",
        "skill": "侦查",
        "difficulty": "常规",
        "count": 1,
        "target": 50,
        "rolls": [{"roll": 9, "level": "极难成功", "success": True}],
        "summary": "",
    }


def _scripted_backend(script: list, is_main) -> tuple:
    """按主对话调用顺序吐剧本；背景调用只返回空 finish_stop。

    is_main(last_user_text) 判定是否本轮主 KP 调用；其它 LLM 调用不占剧本。
    script 元素为字符串（走 client.emit）或 None（空流，仅 finish_stop）。
    """
    calls = {"all": 0, "main": 0, "user_texts": []}

    async def backend(client, messages):
        calls["all"] += 1
        last_user = ""
        for m in reversed(messages or []):
            if m.get("role") == "user":
                last_user = str(m.get("content") or "")
                break
        calls["user_texts"].append(last_user)
        if not is_main(last_user):
            yield {"type": "finish_stop"}
            return
        idx = calls["main"]
        calls["main"] += 1
        text = script[idx] if idx < len(script) else ""
        if text is None:
            yield {"type": "finish_stop"}
            return
        async for ev in client.emit(text):
            yield ev

    return backend, calls


async def _build_engine(tmp_saves: str, backend):
    import config

    config.TUNABLE.setdefault("observability", {})["enabled"] = False
    config.COC_DICE_RECHECK = False
    config.COC_DICE_MARKER = True
    config.COC_STRICT_COMMIT = False
    config.DICE_MARKER_PARAMS = True
    config.COC_ATTR_GATE = False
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
        "skills": {**engine.rules.cfg["skills"]["defaults"], "侦查": 50},
    })
    return engine, sid


async def _run_dice(engine, sid, record) -> list:
    events = []
    async for ev in engine.dice_resume_round(sid, record):
        events.append(ev)
    return events


async def _run_round(engine, sid, player_input: str) -> list:
    events = []
    async for ev in engine.process_round(sid, player_input):
        events.append(ev)
    return events


def _round_end(events: list) -> dict:
    return next((e for e in events if e.get("type") == "round_end"), {})


def _trace_events(re: dict) -> list[str]:
    return [str(t.get("event") or "") for t in (re.get("trace") or [])]


def _display_kp(engine, sid) -> str:
    sess = engine.sessions.load(sid) or {}
    display = list(sess.get("display") or [])
    return str(display[-1].get("kp") or "") if display else ""


def _history_assistant(engine, sid) -> list[str]:
    sess = engine.sessions.load(sid) or {}
    return [str(m.get("content") or "") for m in (sess.get("history") or [])
            if m.get("role") == "assistant"]


# ============================================================
# 0. 纯函数：重试提示只加在末条 user 消息，不改原列表
# ============================================================
def test_retry_messages_helper() -> None:
    print("-- 纯函数 · 重试消息 --")
    orig = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "（骰点结果：侦查 9/50 极难成功）请继续。"},
        {"role": "system", "content": "【事实清单】"},
    ]
    out = game_loop._dice_resume_retry_messages(orig)
    check("helper：末条 user 追加直接叙述提示",
          "请直接叙述骰点结果" in out[1]["content"]
          and out[1]["content"].startswith(orig[1]["content"]),
          repr(out[1]["content"][-40:]))
    check("helper：不新增消息、事实清单仍末位",
          len(out) == len(orig) and out[-1].get("content") == "【事实清单】",
          f"len={len(out)}")
    check("helper：原 messages 未被原地修改",
          orig[1]["content"] == "（骰点结果：侦查 9/50 极难成功）请继续。",
          repr(orig[1]["content"]))


# ============================================================
# 1. marker-only → 重试一次 → 正常叙事 → 通过
# ============================================================
async def test_retry_success() -> None:
    print("-- injected marker-only → 重试成功 --")
    backend, calls = _scripted_backend(
        ["//骰子给你",
         "门后的脚步声停了一拍，你顺着那条缝看清了里面落灰的架子。"],
        lambda s: s.startswith("（骰点结果："),
    )
    with tempfile.TemporaryDirectory(prefix="marker-only-ok-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_dice(engine, sid, _record())
        re = _round_end(events)
        kp = _display_kp(engine, sid)
        history = _history_assistant(engine, sid)
        check("重试成功：主对话 LLM 调用 2 次（初轮 + 重试一次）",
              calls["main"] == 2, f"main={calls['main']} all={calls['all']}")
        check("重试成功：重试消息带「请直接叙述骰点结果」",
              len(calls["user_texts"]) >= 2
              and "请直接叙述骰点结果" in calls["user_texts"][1],
              repr((calls["user_texts"][1] if len(calls["user_texts"]) > 1 else "")[-60:]))
        check("重试成功：本轮不按空成功（status=ok 且有正文）",
              re.get("status") == "ok"
              and re.get("empty_output") is False
              and re.get("soft_failure") is False
              and bool(kp.strip()),
              f"status={re.get('status')} kp_len={len(kp)}")
        check("重试成功：叙事落 display/history",
              bool(kp.strip()) and kp.strip() in history,
              f"kp_len={len(kp)} history={len(history)}")
        check("重试成功：trace 有判无效重试、无失败记录",
              "dice_resume_marker_only" in _trace_events(re)
              and "dice_resume_marker_only_failed" not in _trace_events(re),
              repr(_trace_events(re)))


# ============================================================
# 2. 重试仍 marker-only → 失败，不循环
# ============================================================
async def test_retry_still_marker_only_fails() -> None:
    print("-- injected marker-only → 重试仍 marker-only → 失败 --")
    backend, calls = _scripted_backend(
        ["//骰子给你", "//骰子给你"],
        lambda s: s.startswith("（骰点结果："),
    )
    with tempfile.TemporaryDirectory(prefix="marker-only-fail-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_dice(engine, sid, _record())
        re = _round_end(events)
        kinds = [e.get("type") for e in events]
        check("重试仍标记：主对话只调用 2 次（不循环）",
              calls["main"] == 2, f"main={calls['main']} all={calls['all']}")
        check("重试仍标记：记录失败 soft_failure / empty_output",
              re.get("status") == "soft_failure"
              and re.get("empty_output") is True
              and re.get("soft_failure") is True,
              f"status={re.get('status')} re={re.get('empty_output')}")
        check("重试仍标记：空叙事不进 history / display",
              not _history_assistant(engine, sid) and _display_kp(engine, sid) == "",
              f"history={len(_history_assistant(engine, sid))}")
        check("重试仍标记：不触发新交棒（无 pending / 无 check_request）",
              engine._dice_offer.pending(engine.state) is None
              and "check_request" not in kinds,
              f"kinds={kinds}")
        trace_names = _trace_events(re)
        check("重试仍标记：trace 留失败记录",
              "dice_resume_marker_only" in trace_names
              and "dice_resume_marker_only_failed" in trace_names,
              repr(trace_names))
        check("重试仍标记：回合仍正常收尾（有 done、无 error）",
              "done" in kinds and "error" not in kinds, repr(kinds))


# ============================================================
# 3. 重试仍为空（无标记无叙事）→ 失败，不循环
# ============================================================
async def test_retry_still_empty_fails() -> None:
    print("-- injected marker-only → 重试仍空 → 失败 --")
    backend, calls = _scripted_backend(
        ["//骰子给你", None],
        lambda s: s.startswith("（骰点结果："),
    )
    with tempfile.TemporaryDirectory(prefix="marker-only-empty-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_dice(engine, sid, _record())
        re = _round_end(events)
        check("重试仍空：主对话只调用 2 次（不循环）",
              calls["main"] == 2, f"main={calls['main']} all={calls['all']}")
        check("重试仍空：记录失败 soft_failure / empty_output",
              re.get("status") == "soft_failure"
              and re.get("empty_output") is True
              and re.get("soft_failure") is True,
              f"status={re.get('status')}")
        check("重试仍空：不写空叙事、不触发新交棒",
              not _history_assistant(engine, sid)
              and engine._dice_offer.pending(engine.state) is None,
              f"history={len(_history_assistant(engine, sid))}")
        check("重试仍空：trace 留失败记录",
              "dice_resume_marker_only_failed" in _trace_events(re),
              repr(_trace_events(re)))


# ============================================================
# 4. 有叙事后再出现 marker → 原路径（嵌套检定不变）
# ============================================================
async def test_narrative_then_marker_unchanged() -> None:
    print("-- injected 有叙事 + marker → 原路径 --")
    backend, calls = _scripted_backend(
        ["你稳住了呼吸，把门推开一条缝。\n//骰子给你 侦查 常规"],
        lambda s: s.startswith("（骰点结果："),
    )
    with tempfile.TemporaryDirectory(prefix="marker-only-nested-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_dice(engine, sid, _record())
        re = _round_end(events)
        kinds = [e.get("type") for e in events]
        kp = _display_kp(engine, sid)
        pending = engine._dice_offer.pending(engine.state)
        check("有叙事+marker：主对话只调用 1 次（不误走重试）",
              calls["main"] == 1, f"main={calls['main']} all={calls['all']}")
        check("有叙事+marker：叙事保留、marker 不上屏",
              bool(kp.strip()) and "骰子给你" not in kp
              and "你稳住了呼吸" in kp,
              repr(kp[:60]))
        check("有叙事+marker：嵌套交棒原路径未变（pending + check_request）",
              pending is not None
              and str(pending.get("skill") or "") == "侦查"
              and "check_request" in kinds,
              f"pending={bool(pending)} kinds={kinds}")
        check("有叙事+marker：trace 无 marker-only 重试/失败记录",
              "dice_resume_marker_only" not in _trace_events(re)
              and "dice_resume_marker_only_failed" not in _trace_events(re),
              repr(_trace_events(re)))
        check("有叙事+marker：round_end status=ok",
              re.get("status") == "ok" and re.get("empty_output") is False,
              f"status={re.get('status')}")


# ============================================================
# 5. 非 injected marker-only 主轮 → 统一叙事完整门重试一次，仍空失败
# ============================================================
async def test_non_injected_marker_only_retries_then_fails() -> None:
    print("-- 非 injected marker-only 主轮 → 重试仍空失败 --")
    backend, calls = _scripted_backend(
        ["//骰子给你"],
        lambda s: "我调查房间。" in s,
    )
    with tempfile.TemporaryDirectory(prefix="marker-only-plain-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_round(engine, sid, "我调查房间。")
        re = _round_end(events)
        trace_names = _trace_events(re)
        check("非 injected：主对话调用 2 次（初轮 + 重试一次）",
              calls["main"] == 2, f"main={calls['main']} all={calls['all']}")
        check("非 injected：重试消息带主轮提示、不带骰点结果文案",
              len(calls["user_texts"]) >= 2
              and "请直接叙述本轮叙事" in calls["user_texts"][1]
              and "骰点结果" not in calls["user_texts"][1],
              repr((calls["user_texts"][1] if len(calls["user_texts"]) > 1 else "")[-80:]))
        check("非 injected：失败记录 soft_failure / empty_output",
              re.get("status") == "soft_failure"
              and re.get("empty_output") is True
              and re.get("soft_failure") is True,
              f"status={re.get('status')}")
        check("非 injected：marker-only 重试/失败 trace 留痕",
              "main_round_marker_only" in trace_names
              and "main_round_marker_only_failed" in trace_names,
              repr(trace_names))
        check("非 injected：不再发交棒（无 pending、无 check_request）",
              engine._dice_offer.pending(engine.state) is None
              and "check_request" not in [e.get("type") for e in events],
              f"kinds={[e.get('type') for e in events]}")
        check("非 injected：不写空叙事进 history/display",
              not _history_assistant(engine, sid) and _display_kp(engine, sid) == "",
              f"history={len(_history_assistant(engine, sid))}")


def main() -> int:
    print("dice_resume marker-only 修复测试")
    test_retry_messages_helper()
    asyncio.run(test_retry_success())
    asyncio.run(test_retry_still_marker_only_fails())
    asyncio.run(test_retry_still_empty_fails())
    asyncio.run(test_narrative_then_marker_unchanged())
    asyncio.run(test_non_injected_marker_only_retries_then_fails())
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
