# -*- coding: utf-8 -*-
"""错误内容不入 history
=========================================


口径
----
· 轮末仅在最终叙事非空且 ``status == "ok"`` 时写玩家 history；
· ``empty_output`` / ``soft_failure`` / ``error`` 不写 history；
· 不生成任何安全占位文本（不拿兜底句顶替 KP 叙事，错误/空输出不补位）；
· 正常非空 ok 路径不变（user/assistant 照常入档、display 照常）。

覆盖
----
1. 纯函数判据 ``_round_writes_history``：空/空白/None → False；
   非空 + ok → True；非空 + soft_failure/error → False（状态优先于文本）；
2. 整轮空输出（Mock 后端零 delta）：round_end soft_failure，history 无
   assistant 条目、无安全占位；
3. 整轮错误（LLM 抛异常）：走 error 事件，history 不出现错误信息/占位；
   历史写入点之后抛错（补丁 ``_final_dup_guard``）也不污染已存 history；
4. 正常非空输出：assistant 正文与 display.kp 同源、非空、入 history；
5. 接线：两处轮末 history 出口（普通轮 / 严格提交续轮）共用同一判据。

运行：``python -X utf8 -B tests/test_error_not_in_history.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只判「最终叙事是否非空 / status 是否 ok」，不判叙事内容。
· AI 判断权保留：空/错误轮不生成安全占位、不代 AI 写补位文本。
· 有序度：失败轮不把错误/空输出写进 history，不污染下一轮上下文。
· 剃刀原理：单一纯函数 + 两处既有出口接线；不新增开关/配置/模块。
· 开关法：不新增开关，删除本测试即退场。
· 完成 = 物理闭环：以落盘 session 的 history/display 读数证伪。
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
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
# 夹具：整机 Mock 跑一轮（与 test_empty_output_soft_failure 同款）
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

    with tempfile.TemporaryDirectory(prefix="enih-",
                                     ignore_cleanup_errors=True) as tmp_saves:
        return asyncio.run(_go(tmp_saves))


def _round_end(events: list[dict]) -> dict:
    return next((e for e in events if e.get("type") == "round_end"), {})


def _assistant_history(history: list[dict]) -> list[dict]:
    return [m for m in history
            if m.get("role") == "assistant" and not m.get("type")]


def _placeholder_texts() -> set[str]:
    """本轮不应被写入 history 的安全占位/错误提示样本。"""
    vals = {
        "……",
        "（无响应）",
        "（本轮无输出）",
        "（KP 暂时无法回应，请稍后重试。）",
        "引擎出现未预期状况，本回合已中止。请重试或查看日志。",
    }
    fallback = getattr(config, "SEGMENT_FALLBACK_TEXT", "")
    if fallback:
        vals.add(str(fallback))
    return vals


def _has_error_content(history: list[dict], marker: str = "") -> bool:
    bad = _placeholder_texts()
    for m in history:
        content = str(m.get("content") or "")
        if content in bad and m.get("role") == "assistant":
            return True
        if marker and marker in content:
            return True
    return False


# ============================================================
# 1. 纯函数判据
# ============================================================
def test_gate_pure() -> None:
    print("-- 纯函数判据 _round_writes_history --")
    for raw in ("", "   ", "\n\t  \r\n", None):
        check(f"空输出不入 history（{raw!r}）",
              game_loop._round_writes_history(raw) is False,
              brief(game_loop._round_writes_history(raw)))
    check("非空 + ok → 写 history",
          game_loop._round_writes_history("你推开门。") is True, "")
    check("非空 + status=ok 显式 → 写 history",
          game_loop._round_writes_history(
              "你推开门。",
              {"status": "ok", "empty_output": False,
               "soft_failure": False}) is True, "")
    check("非空 + soft_failure → 不写（状态优先于文本）",
          game_loop._round_writes_history(
              "你推开门。",
              {"status": "soft_failure", "empty_output": True,
               "soft_failure": True}) is False, "")
    check("非空 + error → 不写（状态优先于文本）",
          game_loop._round_writes_history(
              "你推开门。", {"status": "error"}) is False, "")
    check("空白文本 + status=ok → 不写",
          game_loop._round_writes_history(
              "   \n", {"status": "ok"}) is False, "")


# ============================================================
# 2. 空输出不入 history
# ============================================================
def test_empty_not_in_history() -> None:
    print("-- 整轮空输出 --")

    async def empty_backend(client, messages):
        yield {"type": "finish_stop"}

    events, display, history = _run_round(empty_backend, "我推开门。")
    re = _round_end(events)
    check("空输出：round_end status=soft_failure / empty_output=True",
          re.get("status") == "soft_failure"
          and re.get("empty_output") is True
          and re.get("soft_failure") is True,
          brief({k: re.get(k) for k in
                 ("status", "empty_output", "soft_failure")}))
    check("空输出：history 无 assistant 条目（不入 history）",
          _assistant_history(history) == [],
          brief(_assistant_history(history)))
    check("空输出：history 无安全占位/错误内容",
          not _has_error_content(history),
          brief(history))
    check("空输出：display 该轮 kp 为空（不生成安全占位）",
          bool(display) and display[-1].get("kp") == "",
          brief(display[-1:]))


# ============================================================
# 3. 错误不入 history
# ============================================================
def test_error_not_in_history() -> None:
    print("-- 整轮错误 --")
    from coc import coc_mock

    marker = "enih-error-boom"

    def break_llm(engine):
        async def boom(*_args, **_kwargs):
            raise RuntimeError(marker)
            yield  # pragma: no cover
        engine.llm.stream_chat = boom

    events, _display, history = _run_round(
        coc_mock.mock_stream, "我站在原地想了想。", after_build=break_llm)
    kinds = [e.get("type") for e in events]
    check("错误：走 error 事件（不伪装 done/round_end）",
          "error" in kinds and "done" not in kinds,
          brief(kinds, 200))
    check("错误：history 无 assistant 条目",
          _assistant_history(history) == [],
          brief(_assistant_history(history)))
    check("错误：错误原文/安全占位不入 history",
          not _has_error_content(history, marker),
          brief(history))

    # 历史写入点之后抛错（补丁 _final_dup_guard）：已存 history 不被污染
    orig = game_loop._final_dup_guard

    def boom(*_args, **_kwargs):
        raise RuntimeError(marker)

    game_loop._final_dup_guard = boom
    try:
        events2, _display2, history2 = _run_round(
            coc_mock.mock_stream, "我检查四周。")
    finally:
        game_loop._final_dup_guard = orig
    kinds2 = [e.get("type") for e in events2]
    check("晚期错误：走 error 事件",
          "error" in kinds2 and "done" not in kinds2,
          brief(kinds2, 200))
    check("晚期错误：history 无 assistant / 无错误原文 / 无占位",
          _assistant_history(history2) == []
          and not _has_error_content(history2, marker),
          brief(history2))


# ============================================================
# 4. 正常非空入 history
# ============================================================
def test_normal_nonempty_in_history() -> None:
    print("-- 整轮正常非空输出 --")
    from coc import coc_mock

    events, display, history = _run_round(
        coc_mock.mock_stream, "我站在原地想了想。")
    kinds = [e.get("type") for e in events]
    re = _round_end(events)
    asst = _assistant_history(history)
    kp = str(display[-1].get("kp") or "") if display else ""
    check("正常：回合正常收尾（done、无 error）",
          "done" in kinds and "error" not in kinds,
          brief(kinds, 200))
    check("正常：round_end status=ok / 无空输出标记",
          re.get("status") == "ok"
          and re.get("empty_output") is False
          and re.get("soft_failure") is False,
          brief({k: re.get(k) for k in
                 ("status", "empty_output", "soft_failure")}))
    check("正常：assistant 非空正文入 history",
          len(asst) == 1 and bool(str(asst[0].get("content") or "").strip()),
          brief(asst))
    check("正常：history assistant 与 display kp 同源非空",
          len(asst) == 1 and bool(kp.strip())
          and asst[0].get("content") == kp,
          brief({"assistant": asst[:1], "kp": kp[:100]}))
    check("正常：玩家 user 条目照常在 history",
          any(m.get("role") == "user"
              and m.get("content") == "我站在原地想了想。"
              for m in history),
          brief(history))


# ============================================================
# 5. 不写安全占位 + 接线
# ============================================================
def test_no_placeholder_and_wiring() -> None:
    print("-- 不写安全占位 / 接线 --")
    check("占位文本在 soft_failure 下被判据拒绝",
          game_loop._round_writes_history(
              str(getattr(config, "SEGMENT_FALLBACK_TEXT", "……") or "……"),
              {"status": "soft_failure", "empty_output": True,
               "soft_failure": True}) is False, "")
    check("占位文本在 error 下被判据拒绝",
          game_loop._round_writes_history(
              "（无响应）", {"status": "error"}) is False, "")

    src = GAME_LOOP_FILE.read_text(encoding="utf-8")
    check("源码定义单一判据 _round_writes_history",
          "def _round_writes_history(" in src, "")
    count = src.count("if _round_writes_history(")
    check("两处轮末 history 出口共用判据（普通轮 + 严格提交续轮）",
          count == 2, f"count={count}")
    check("判据要求 status=ok 且文本非空（不检测内容/不生成占位）",
          '_st.get("status") == "ok"' in src
          and 'bool(str(round_text or "").strip())' in src, "")


def main() -> int:
    print("错误内容不入 history：")
    test_gate_pure()
    test_empty_not_in_history()
    test_error_not_in_history()
    test_normal_nonempty_in_history()
    test_no_placeholder_and_wiring()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
