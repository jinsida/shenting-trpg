# -*- coding: utf-8 -*-
"""COC-only 冒烟测试（3–5 条 check）。

覆盖：
  1. build_coc_engine + Mock LLM 起引擎，29 模块注册（26 MODULE_CLASSES +
     scene_graph + recall_contract + location_authority 装配模块，
     B=1 / RECALL_CONTRACT=1 / LOCATION_AUTHORITY=1 缺省）、
     coc__check 工具在位；
  2. new_game 建局（角色卡/存档）；
  3. fact_sheet 可构建；
  4. coc__check 可调用并返回骰值/成败等级；
  5. 一轮 process_round（Mock 开场）跑完，且全程不 import 伴侣实现。

运行：``python -B tests/test_coc_smoke.py``
只依赖 COC 主干（engine/ + coc/ + modules/ + prompts/ + rules/ + scenarios/）；
不依赖伴侣实现（companion/ 只是 stub）。
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock, content_sampling  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402
from engine.narrative.fact_sheet import build_fact_sheet  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _companion_modules_loaded() -> list[str]:
    return sorted(m for m in sys.modules
                  if m == "companion" or m.startswith("companion."))


async def main() -> int:
    print("COC-only smoke:")
    with tempfile.TemporaryDirectory(prefix="coc-smoke-",
                                     ignore_cleanup_errors=True) as tmp_saves:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=ERROR_HINTS,
                          sample_hooks=(content_sampling.log_content_sample,)),
            saves_dir=tmp_saves,
        )
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        engine.get_module("module_config_parser").load_config()

        # location_authority 由 assembly 装配。总线模块数 26 → 29
        # （26 MODULE_CLASSES + scene_graph + recall_contract + location_authority）。
        check("build_coc_engine + Mock：引擎起、29 模块、coc__check 在位",
              engine is not None
              and len(engine.bus.all_modules()) == 29
              and engine.gateway.has_tool("coc__check"),
              f"modules={len(engine.bus.all_modules())} "
              f"has_check={engine.gateway.has_tool('coc__check')}")

        stats = engine.rules.roll_stats()
        sid = engine.new_game({
            "name": "林远", "age": 27, "gender": "男",
            "bg": "来查访叔父死因的记者",
            "attributes": stats["attributes"],
            "skills": {**engine.rules.cfg["skills"]["defaults"],
                       "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50},
        })
        check("new_game 建局（session + PC 实体）",
              bool(sid)
              and any(e["type"] == "pc" for e in engine.state.list_entities()),
              f"sid={sid!r}")

        fact_sheet = build_fact_sheet(engine.state)
        check("fact_sheet 可构建（非空字符串）",
              isinstance(fact_sheet, str) and bool(fact_sheet.strip()),
              f"len={len(fact_sheet) if isinstance(fact_sheet, str) else 'n/a'}")

        check_res = await engine.gateway.execute("coc__check", {"skill": "幸运"})
        check("coc__check 可调用并返回骰值/成败等级",
              isinstance(check_res, dict)
              and "roll" in check_res
              and "success_level" in check_res,
              str(check_res)[:180])

        events = []
        async for ev in engine.process_round(sid, "__START__"):
            events.append(ev)
        kinds = [e.get("type") for e in events]
        loaded = _companion_modules_loaded()
        check("一轮 process_round 跑完（Mock 开场）且未 import 伴侣实现",
              "done" in kinds and not loaded,
              f"kinds={kinds[:12]} companion_modules={loaded}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
