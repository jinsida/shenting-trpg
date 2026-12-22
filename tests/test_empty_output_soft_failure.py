# -*- coding: utf-8 -*-
"""空输出软失败测试
=========================================


覆盖
----
1. 纯函数判定：空串 / 仅空白 / None → empty_output=True、soft_failure=True、
   status="soft_failure"；非空（含前后空白）→ 三字段均为正常值；
2. 整轮空输出（Mock 后端零 delta）：round_end 带空输出标记、trace 有
   engine/empty_output，回合仍正常收尾（done）；
3. 整轮仅空白输出（Mock 后端只吐空白）：同空输出口径；
4. 整轮非空输出（既有 coc_mock 剧本）：status="ok"、empty_output=False、
   soft_failure=False，trace 无 empty_output，history/display 照常落地；
5. 既有错误路径不变：LLM 抛异常仍走 error 事件（不伪装成 done/soft_failure）；
6. 接线：两处 round_end 出口（普通轮 / 严格提交续轮）均带三字段。

运行：``python -X utf8 -B tests/test_empty_output_soft_failure.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只判「KP 输出是否为空/仅空白」这一客观是否，不判叙事内容。
· AI 判断权保留：空输出只标记 + trace，不重试、不改写、不兜底、不接管。
· 有序度：只留痕不抛错；回合照常收尾，不阻塞。
· 开关法：本改动是成功判据修复，不新增开关/配置/模块；删除本测试即退场。
· 完成 = 物理闭环：用 round_end 事件字段 + trace 读数证伪，不信任单端调用。
· 剃刀原理：纯测试，不新增生产模块/配置；不跑 30、不碰 8000。
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import engine.game_loop as game_loop  # noqa: E402  被测定稿/轮末出口

RESULTS: list[tuple[str, bool, str]] = []
GAME_LOOP_FILE = ROOT / "engine" / "game_loop.py"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def brief(value, limit: int = 300) -> str:
    return str(value)[:limit]


# ============================================================
# 1. 纯函数判定
# ============================================================
def test_detector() -> None:
    print("-- 纯函数判定 --")
    for raw in ("", "   ", "\n\t  \r\n", None):
        got = game_loop._round_output_status(raw)
        check(f"空输出判定（{raw!r}）→ soft_failure",
              got == {"status": "soft_failure", "empty_output": True,
                      "soft_failure": True},
              brief(got))
    for raw in ("你推开门。", "  你推开门。\n", "// KP：收到"):
        got = game_loop._round_output_status(raw)
        check(f"非空判定（{raw!r}）→ ok / 无标记",
              got == {"status": "ok", "empty_output": False,
                      "soft_failure": False},
              brief(got))


# ============================================================
# 2-5. 整轮 e2e
# ============================================================
def _run_round(mock_backend, player_input: str, after_build=None):
    from config import ERROR_HINTS
    from engine.llm_client import LLMClient
    from coc.assembly import build_coc_engine
    from coc.module_registry import MODULE_CLASSES

    async def _go(tmp_saves: str):
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=mock_backend,
                          error_hints=ERROR_HINTS),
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
        if after_build is not None:
            after_build(engine)
        events: list[dict] = []
        async for ev in engine.process_round(sid, player_input):
            events.append(ev)
        sess = engine.sessions.load(sid) or {}
        return (events, list(sess.get("display") or []),
                list(sess.get("history") or []))

    with tempfile.TemporaryDirectory(prefix="empty-out-",
                                     ignore_cleanup_errors=True) as tmp_saves:
        return asyncio.run(_go(tmp_saves))


def _round_end(events: list[dict]) -> dict:
    return next((e for e in events if e.get("type") == "round_end"), {})


def _has_empty_trace(re: dict) -> bool:
    return any(t.get("module") == "engine" and t.get("event") == "empty_output"
               for t in (re.get("trace") or []))


def _check_soft_failure_round(label: str, events: list[dict]) -> None:
    kinds = [e.get("type") for e in events]
    re = _round_end(events)
    check(f"{label}：回合仍正常收尾（有 done）",
          "done" in kinds and "error" not in kinds,
          brief(kinds, 200))
    check(f"{label}：round_end empty_output=True / soft_failure=True",
          re.get("empty_output") is True and re.get("soft_failure") is True,
          brief({k: re.get(k) for k in
                 ("status", "empty_output", "soft_failure")}))
    check(f"{label}：round_end status=soft_failure",
          re.get("status") == "soft_failure",
          brief(re.get("status")))
    check(f"{label}：round_end.trace 含 engine/empty_output",
          _has_empty_trace(re),
          brief([t for t in (re.get("trace") or [])
                 if t.get("event") == "empty_output"], 300))


def test_empty_round() -> None:
    print("-- 整轮空输出 --")

    async def empty_backend(client, messages):
        yield {"type": "finish_stop"}

    events, display, _history = _run_round(empty_backend, "__START__")
    _check_soft_failure_round("空输出", events)
    check("空输出：display 该轮 kp 为空（不伪造正文）",
          bool(display) and display[-1].get("kp") == "",
          brief(display[-1:], 200))


def test_whitespace_round() -> None:
    print("-- 整轮仅空白输出 --")

    async def whitespace_backend(client, messages):
        async for ev in client.emit("   \n\t  "):
            yield ev

    events, _display, _history = _run_round(whitespace_backend, "__START__")
    _check_soft_failure_round("仅空白", events)


def test_nonempty_round() -> None:
    print("-- 整轮非空输出（现有路径） --")
    from coc import coc_mock

    events, display, history = _run_round(coc_mock.mock_stream, "我站在原地想了想。")
    kinds = [e.get("type") for e in events]
    re = _round_end(events)
    check("非空：回合正常收尾（有 done、无 error）",
          "done" in kinds and "error" not in kinds,
          brief(kinds, 200))
    check("非空：round_end status=ok / 无空输出标记",
          re.get("status") == "ok"
          and re.get("empty_output") is False
          and re.get("soft_failure") is False,
          brief({k: re.get(k) for k in
                 ("status", "empty_output", "soft_failure")}))
    check("非空：round_end.trace 无 engine/empty_output",
          not _has_empty_trace(re),
          brief([t for t in (re.get("trace") or [])
                 if t.get("event") == "empty_output"], 300))
    check("非空：history 照常追加 assistant 正文 / display kp 非空",
          any(m.get("role") == "assistant" and str(m.get("content") or "").strip()
              for m in history)
          and bool(display) and bool(str(display[-1].get("kp") or "").strip()),
          brief({"display": display[-1:] if display else [],
                 "assistant_count": sum(1 for m in history
                                        if m.get("role") == "assistant")}, 300))


def test_error_path_unchanged() -> None:
    print("-- 既有错误路径不变 --")
    from coc import coc_mock

    def break_llm(engine):
        async def boom(*_args, **_kwargs):
            raise RuntimeError("empty-output-test-boom")
            yield  # pragma: no cover
        engine.llm.stream_chat = boom

    events, _display, _history = _run_round(
        coc_mock.mock_stream, "我站在原地想了想。", after_build=break_llm)
    kinds = [e.get("type") for e in events]
    check("错误路径：仍走 error 事件（不伪装 done）",
          "error" in kinds and "done" not in kinds,
          brief(kinds, 200))
    check("错误路径：未产生空输出 round_end 标记",
          _round_end(events) == {},
          brief(_round_end(events)))


# ============================================================
# 6. 接线
# ============================================================
def test_wiring() -> None:
    print("-- 接线 --")
    src = GAME_LOOP_FILE.read_text(encoding="utf-8")
    count_status = src.count('"status": _out_status["status"]')
    count_empty = src.count('"empty_output": _out_status["empty_output"]')
    count_soft = src.count('"soft_failure": _out_status["soft_failure"]')
    count_trace = src.count('self.bus.trace("engine", "empty_output"')
    check("源码定义纯函数 _round_output_status",
          "def _round_output_status(" in src, "")
    check("round_end 出口带 status/empty_output/soft_failure 三字段（两处）",
          count_status == 2 and count_empty == 2 and count_soft == 2,
          f"status={count_status} empty={count_empty} soft={count_soft}")
    check("空输出 trace 接线（普通轮 + 严格提交续轮两处）",
          count_trace == 2, f"count={count_trace}")


def main() -> int:
    print("空输出软失败：")
    test_detector()
    test_empty_round()
    test_whitespace_round()
    test_nonempty_round()
    test_error_path_unchanged()
    test_wiring()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
