# -*- coding: utf-8 -*-
"""已结算续写跳过回检测试（2026-12-12）。

覆盖
----
1. helper 正例：全角/半角括号、前导空格、括号后/冒号前空格、全/半角冒号；
2. helper 负例：普通结果句「你成功了」、普通玩家输入、手写掷骰、无括号、缺冒号；
3. Mock 端到端（回检开 + 严格提交关）：`dice_resume_round` 注入
   「（骰点结果：…）请继续。」→ `_recheck_round` 不被调用、草稿全文原样上屏、
   trace 记 `why=resolved_continuation`；同一配置下普通轮仍调回检（防测试空转）。

运行：`python -B tests/test_resolved_continuation.py`
只依赖 engine/ + coc/ + modules/；saves 用临时目录，不写树内 logs/saves。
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

# 端到端要走到 `_rc_finalize` 的回检路径：回检开、严格提交关、标记关；
# 后台实体扫描关（缺省 1 会额外调用同一 llm 实例并覆盖 assistant_text）。
# 必须在 import config 前固定（config 在 import 时读 env）。
os.environ["ENGINE_MOCK"] = "1"
os.environ["COC_DICE_RECHECK"] = "1"
os.environ["COC_STRICT_COMMIT"] = "0"
os.environ["COC_DICE_MARKER"] = "0"
os.environ["ENTITY_SCAN_ENABLED"] = "0"

from engine.game_loop import _is_resolved_continuation  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def test_helper() -> None:
    positives = [
        ("全角括号+全角冒号", "（骰点结果：侦查 42/50 成功）请继续。"),
        ("半角括号+半角冒号", "(骰点结果: 聆听 78/50 失败) 请继续。"),
        ("前导空格（含全角空格）", "   \u3000（骰点结果：潜行 12/40 大成功）请继续。"),
        ("括号后/冒号前空格", "（  骰点结果  ：心理学 55/60 成功）请继续。"),
        ("只有前缀（无右括号）", "（骰点结果：图书馆使用 44/65 成功"),
    ]
    for name, text in positives:
        check("正例·" + name, _is_resolved_continuation(text), repr(text[:24]))

    negatives = [
        ("普通结果句", "你成功了。门在你面前缓缓让开一道缝。"),
        ("普通玩家输入", "我推开门，走进房间。"),
        ("手写掷骰", "（我掷骰：37，用潜行）我绕到楼梯后面。"),
        ("无括号", "骰点结果：侦查 42/50 成功，请继续。"),
        ("缺冒号", "（骰点结果）请继续。"),
        ("空输入", ""),
        ("None", None),
    ]
    for name, text in negatives:
        check("负例·" + name, not _is_resolved_continuation(text), repr(text))


async def test_e2e() -> None:
    from config import ERROR_HINTS
    import config
    from engine.llm_client import LLMClient
    from coc import coc_mock
    from coc.assembly import build_coc_engine
    from coc.module_registry import MODULE_CLASSES

    # 测试只做行为验证：关掉观测旁路，避免在树内 logs/ 落盘。
    try:
        config.TUNABLE.setdefault("observability", {})["enabled"] = False
    except Exception:  # noqa: BLE001 - 关不掉不阻塞测试
        pass
    # 运行时再钉一次（防被同进程更早的 import 固定了缺省值）。
    config.COC_DICE_RECHECK = True
    config.COC_STRICT_COMMIT = False
    config.COC_DICE_MARKER = False
    import engine.llm_client as _llm  # noqa: E402
    _llm.ENGINE_MOCK = "1"

    with tempfile.TemporaryDirectory(prefix="resolved-cont-",
                                     ignore_cleanup_errors=True) as tmp_saves:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream, error_hints=ERROR_HINTS),
            saves_dir=tmp_saves,
        )
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        engine.get_module("module_config_parser").load_config()

        check("e2e 前置·回检开", engine._dice_offer is not None
              and engine._dice_offer.recheck_enabled())
        check("e2e 前置·严格提交关", engine._strict_commit is not None
              and not engine._strict_commit.enabled())

        stats = engine.rules.roll_stats()
        sid = engine.new_game({
            "name": "林远", "age": 27, "gender": "男",
            "bg": "来查访叔父死因的记者",
            "attributes": stats["attributes"],
            "skills": {**engine.rules.cfg["skills"]["defaults"],
                       "侦查": 50, "潜行": 40},
        })

        # ---- 已结算续写轮：回检调用 = 失败 ----
        recheck_calls: list[int] = []

        async def _no_recheck(*_a, **_k):
            recheck_calls.append(1)
            raise AssertionError("已结算续写轮不应调用回检")

        engine._recheck_round = _no_recheck
        record = {
            "request_id": "resolved-cont-1",
            "skill": "潜行",
            "difficulty": "常规",
            "count": 1,
            "target": 40,
            "rolls": [{"roll": 12, "level": "大成功", "success": True}],
            "summary": "",
        }
        events = []
        async for ev in engine.dice_resume_round(sid, record):
            events.append(ev)

        draft = str(getattr(engine.llm, "assistant_text", "") or "")
        check("e2e·注入轮未调回检", not recheck_calls,
              f"recheck_calls={len(recheck_calls)}")

        sess = engine.sessions.load(sid)
        display = sess.get("display") or []
        kp = str((display[-1] or {}).get("kp") or "") if display else ""
        check("e2e·草稿全文原样上屏", bool(draft.strip()) and kp == draft.strip(),
              f"draft={len(draft)} kp={len(kp)}")
        check("e2e·轮次正常收尾", "done" in [e.get("type") for e in events],
              f"kinds={[e.get('type') for e in events][:12]}")

        trace = []
        for ev in events:
            if ev.get("type") == "round_end":
                trace = list(ev.get("trace") or [])
        why_ok = any(t.get("event") == "dice_recheck"
                     and "resolved_continuation" in str(t.get("detail") or "")
                     for t in trace)
        check("e2e·trace 记 why=resolved_continuation", why_ok,
              f"trace={len(trace)}")

        # ---- 对照：同一配置普通轮仍走回检（防测试空转） ----
        plain_calls: list[int] = []

        async def _plain_recheck(*_a, **_k):
            plain_calls.append(1)
            return None, 0, 0.0     # 不裁断；只证明调用发生

        engine._recheck_round = _plain_recheck
        # INTENT_ROUTER 缺省 1：dice 门控对仅 meta/narrative/unknown 的轮跳过回检；
        # 对照轮改用含 attempt 的普通行动输入，确保仍走回检路径（防测试空转）。
        async for _ev in engine.process_round(sid, "我推开门，走进房间。"):
            pass
        check("e2e 对照·普通轮调回检 1 次", len(plain_calls) == 1,
              f"calls={len(plain_calls)}")


def main() -> int:
    print("已结算续写跳过回检测试：")
    test_helper()
    asyncio.run(test_e2e())

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
