# -*- coding: utf-8 -*-
"""主轮 marker-only / 空叙事叙事完整门测试。

覆盖
----
1. 纯函数：主轮重试提示只加在末条 user 消息，用「直接叙述本轮叙事」而非
   「骰点结果」，不改原列表、不新增消息；
2. 非 OOC 主轮 marker-only → 判无效，重试一次直接叙述本轮叙事 → 成功；
   叙事落 display/history，不触发交棒；
3. 重试仍 marker-only → 记录失败（soft_failure / empty_output），只调 2 次，
   不循环、不写空叙事、不再发交棒；
4. 重试仍为空（无标记无叙事）→ 同样失败、不循环、不再发交棒；
5. 主轮首轮空叙事（无标记）→ 同样重试一次，重试成功 → 通过；
6. 有叙事的 marker → 原路径不变（不重试、叙事保留、marker 截断、交棒/pending
   照常）。

运行：``python -X utf8 -B tests/test_main_round_marker_only.py``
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
# 意图路由关（避免路由门影响交棒）；后台实体扫描关（缺省 1 会额外调用同一
# llm 实例，隔离主对话调用计数与 stub 剧本）。
# 也会以同一 llm 实例发起一次无 tools 调用（system 含「叙事事实抽取器」）。
# 本测试只数主对话轮，故 backend 把轨迹抽取调用归到非主对话（返回空流，
# 不占主对话剧本/计数），默认开关保持生效。
os.environ["ENGINE_MOCK"] = "1"
os.environ["COC_DICE_RECHECK"] = "0"
os.environ["COC_STRICT_COMMIT"] = "0"
os.environ["COC_DICE_MARKER"] = "1"
os.environ["DICE_MARKER_PARAMS"] = "1"
os.environ["INTENT_ROUTER"] = "0"
os.environ["ENTITY_SCAN_ENABLED"] = "0"

import engine.game_loop as game_loop  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402
from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def _scripted_backend(script: list, is_main) -> tuple:
    """按主对话调用顺序吐剧本；其他 LLM 调用只返回空 finish_stop。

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
        is_trajectory_extract = any(
            "叙事事实抽取器" in str(m.get("content") or "")
            for m in (messages or []))
        if is_trajectory_extract or not is_main(last_user):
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
    print("-- 纯函数 · 主轮重试消息 --")
    orig = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "我调查房间。"},
        {"role": "system", "content": "【事实清单】"},
    ]
    out = game_loop._main_round_retry_messages(orig)
    check("helper：末条 user 追加「直接叙述本轮叙事」提示",
          "请直接叙述本轮叙事" in out[1]["content"]
          and out[1]["content"].startswith(orig[1]["content"]),
          repr(out[1]["content"][-50:]))
    check("helper：不含骰点结果文案（与 injected 重试区分）",
          "骰点结果" not in out[1]["content"],
          repr(out[1]["content"]))
    check("helper：不新增消息、事实清单仍末位",
          len(out) == len(orig) and out[-1].get("content") == "【事实清单】",
          f"len={len(out)}")
    check("helper：原 messages 未被原地修改",
          orig[1]["content"] == "我调查房间。",
          repr(orig[1]["content"]))
    injected = game_loop._dice_resume_retry_messages(
        [{"role": "user", "content": "（骰点结果：侦查 9/50 极难成功）请继续。"}])
    check("injected 重试提示仍为骰点结果（既有保留）",
          "请直接叙述骰点结果" in injected[0]["content"],
          repr(injected[0]["content"][-40:]))


# ============================================================
# 1. 主轮 marker-only → 重试一次 → 正常叙事 → 通过
# ============================================================
async def test_retry_success() -> None:
    print("-- 主轮 marker-only → 重试成功 --")
    backend, calls = _scripted_backend(
        ["//骰子给你",
         "门后的脚步声停了一拍，你顺着那条缝看清了里面落灰的架子。"],
        lambda s: "我调查房间。" in s,
    )
    with tempfile.TemporaryDirectory(prefix="main-marker-ok-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_round(engine, sid, "我调查房间。")
        re = _round_end(events)
        kp = _display_kp(engine, sid)
        history = _history_assistant(engine, sid)
        check("重试成功：主对话 LLM 调用 2 次（初轮 + 重试一次）",
              calls["main"] == 2, f"main={calls['main']} all={calls['all']}")
        check("重试消息带「请直接叙述本轮叙事」、无骰点结果文案",
              len(calls["user_texts"]) >= 2
              and "请直接叙述本轮叙事" in calls["user_texts"][1]
              and "骰点结果" not in calls["user_texts"][1],
              repr((calls["user_texts"][1]
                    if len(calls["user_texts"]) > 1 else "")[-80:]))
        check("重试成功：status=ok 且有正文",
              re.get("status") == "ok"
              and re.get("empty_output") is False
              and re.get("soft_failure") is False
              and bool(kp.strip()),
              f"status={re.get('status')} kp_len={len(kp)}")
        check("重试成功：叙事落 display/history",
              bool(kp.strip()) and kp.strip() in history,
              f"kp_len={len(kp)} history={len(history)}")
        check("重试成功：trace 有判无效重试、无失败记录",
              "main_round_marker_only" in _trace_events(re)
              and "main_round_marker_only_failed" not in _trace_events(re),
              repr(_trace_events(re)))
        check("重试成功：不触发交棒（无 pending / 无 check_request）",
              engine._dice_offer.pending(engine.state) is None
              and "check_request" not in [e.get("type") for e in events],
              f"pending={engine._dice_offer.pending(engine.state)}")


# ============================================================
# 2. 重试仍 marker-only → 失败，不循环
# ============================================================
async def test_retry_still_marker_only_fails() -> None:
    print("-- 主轮 marker-only → 重试仍 marker-only → 失败 --")
    backend, calls = _scripted_backend(
        ["//骰子给你", "//骰子给你"],
        lambda s: "我调查房间。" in s,
    )
    with tempfile.TemporaryDirectory(prefix="main-marker-fail-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_round(engine, sid, "我调查房间。")
        re = _round_end(events)
        kinds = [e.get("type") for e in events]
        trace_names = _trace_events(re)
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
        check("重试仍标记：不再发交棒（无 pending / 无 check_request）",
              engine._dice_offer.pending(engine.state) is None
              and "check_request" not in kinds,
              f"kinds={kinds}")
        check("重试仍标记：trace 留重试与失败记录",
              "main_round_marker_only" in trace_names
              and "main_round_marker_only_failed" in trace_names,
              repr(trace_names))
        check("重试仍标记：回合仍正常收尾（有 done、无 error）",
              "done" in kinds and "error" not in kinds, repr(kinds))


# ============================================================
# 3. 重试仍为空（无标记无叙事）→ 失败，不循环
# ============================================================
async def test_retry_still_empty_fails() -> None:
    print("-- 主轮 marker-only → 重试仍空 → 失败 --")
    backend, calls = _scripted_backend(
        ["//骰子给你", None],
        lambda s: "我调查房间。" in s,
    )
    with tempfile.TemporaryDirectory(prefix="main-marker-empty-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_round(engine, sid, "我调查房间。")
        re = _round_end(events)
        check("重试仍空：主对话只调用 2 次（不循环）",
              calls["main"] == 2, f"main={calls['main']} all={calls['all']}")
        check("重试仍空：记录失败 soft_failure / empty_output",
              re.get("status") == "soft_failure"
              and re.get("empty_output") is True
              and re.get("soft_failure") is True,
              f"status={re.get('status')}")
        check("重试仍空：不写空叙事、不触发交棒",
              not _history_assistant(engine, sid)
              and engine._dice_offer.pending(engine.state) is None,
              f"history={len(_history_assistant(engine, sid))}")
        check("重试仍空：trace 留失败记录",
              "main_round_marker_only_failed" in _trace_events(re),
              repr(_trace_events(re)))


# ============================================================
# 4. 主轮首轮空叙事（无标记）→ 重试一次 → 成功
# ============================================================
async def test_empty_first_then_retry_success() -> None:
    print("-- 主轮空叙事（无标记）→ 重试成功 --")
    backend, calls = _scripted_backend(
        [None, "窗外的雨声停了一拍，你听见走廊尽头有人轻轻敲了两下。"],
        lambda s: "我调查房间。" in s,
    )
    with tempfile.TemporaryDirectory(prefix="main-empty-ok-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_round(engine, sid, "我调查房间。")
        re = _round_end(events)
        kp = _display_kp(engine, sid)
        check("空叙事重试：主对话调用 2 次",
              calls["main"] == 2, f"main={calls['main']} all={calls['all']}")
        check("空叙事重试：重试提示为直接叙述本轮叙事",
              len(calls["user_texts"]) >= 2
              and "请直接叙述本轮叙事" in calls["user_texts"][1],
              repr((calls["user_texts"][1]
                    if len(calls["user_texts"]) > 1 else "")[-60:]))
        check("空叙事重试：status=ok 且有正文",
              re.get("status") == "ok" and bool(kp.strip()),
              f"status={re.get('status')} kp_len={len(kp)}")
        check("空叙事重试：无失败 trace",
              "main_round_marker_only" in _trace_events(re)
              and "main_round_marker_only_failed" not in _trace_events(re),
              repr(_trace_events(re)))


# ============================================================
# 5. 有叙事后再出现 marker → 原路径（不回归）
# ============================================================
async def test_narrative_then_marker_unchanged() -> None:
    print("-- 主轮有叙事 + marker → 原路径 --")
    backend, calls = _scripted_backend(
        ["你稳住了呼吸，把门推开一条缝。\n//骰子给你 侦查 常规"],
        lambda s: "我调查房间。" in s,
    )
    with tempfile.TemporaryDirectory(prefix="main-marker-nested-",
                                     ignore_cleanup_errors=True) as tmp:
        engine, sid = await _build_engine(tmp, backend)
        events = await _run_round(engine, sid, "我调查房间。")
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
        check("有叙事+marker：交棒原路径未变（pending + check_request）",
              pending is not None
              and str(pending.get("skill") or "") == "侦查"
              and "check_request" in kinds,
              f"pending={bool(pending)} kinds={kinds}")
        check("有叙事+marker：trace 无主轮重试/失败记录",
              "main_round_marker_only" not in _trace_events(re)
              and "main_round_marker_only_failed" not in _trace_events(re),
              repr(_trace_events(re)))
        check("有叙事+marker：round_end status=ok",
              re.get("status") == "ok" and re.get("empty_output") is False,
              f"status={re.get('status')}")


def main() -> int:
    print("主轮 marker-only / 空叙事叙事完整门测试")
    test_retry_messages_helper()
    asyncio.run(test_retry_success())
    asyncio.run(test_retry_still_marker_only_fails())
    asyncio.run(test_retry_still_empty_fails())
    asyncio.run(test_empty_first_then_retry_success())
    asyncio.run(test_narrative_then_marker_unchanged())
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
