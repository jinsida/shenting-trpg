# -*- coding: utf-8 -*-
"""Reference 30 轮 Mock 稳定性测试（R5 五开关全开）。

口径（见 docs/REFERENCE_PROFILE.md §五）：
  1. 设 R5 五开关（FACT_WRITEBACK / FACT_COMMIT / ADJUDICATION /
     SCENE / LOC）→ import config；断言五开关为 True，
     占位/退役开关（COC_STAGE_PIPELINE / STATE_OWNER_AUDIT）仍 False，
     STATE_OWNER_ENFORCE 为 P3 默认开；
  2. 沿用 tests/test_coc_smoke.py 的 build / new_game / process_round 流程，
     Mock 起引擎；
  3. 30 轮固定输入（「我看看四周」/「我继续走」交替），逐轮记录是否 done；
  4. 断言 30/30 完成、无 error 事件、无未捕获异常、session 存在、29 模块
     （26 MODULE_CLASSES + scene_graph + recall_contract + location_authority
     装配模块，B=1 / RECALL_CONTRACT=1 / LOCATION_AUTHORITY=1 缺省）；
  5. **不要求触发 LOC / ADJ**：Mock 不产真实触发是预期，测试不伪造命中；
     30 轮 Mock 只证明稳定性，不证明效果。真机读数另列。

运行：``python -B tests/test_reference_30.py``
只加测试：不改 main.py / config.py 默认值 / 引擎逻辑 / UI。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---- R5 五开关；必须在 import config 之前设 env（config 在 import 期解析开关）----
WB = "FACT_WRITEBACK_ENABLED"
COMMIT = "FACT_COMMIT_ENABLED"
ADJ = "ADJUDICATION_ENABLED"
SCENE = "SCENE_SCOPED_ENTITIES"
LOC = "LOC_INTENT_PIPELINE"
R5 = (WB, COMMIT, ADJ, SCENE, LOC)
SWITCHES = R5 + (
    "COC_STAGE_PIPELINE",
    "STATE_OWNER_AUDIT",
    "STATE_OWNER_ENFORCE",
)
# STATE_OWNER_ENFORCE 自 P3 起为默认开（见 config.py），不再列入。
NOT_ENABLED = ("COC_STAGE_PIPELINE", "STATE_OWNER_AUDIT")

# 先清外部 shell 带进来的值，再显式打开 R5 五个开关。
for _name in SWITCHES:
    os.environ.pop(_name, None)
for _name in R5:
    os.environ[_name] = "1"

import config  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock, content_sampling  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

ROUNDS = 30
# 固定输入：奇数轮「看看」(触发 coc__check 工具路径)，偶数轮「继续走」(纯叙事)。
INPUTS = tuple("我看看四周" if i % 2 == 1 else "我继续走"
               for i in range(1, ROUNDS + 1))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


async def main() -> int:
    print("Reference 30 轮 Mock（R5：WB + COMMIT + ADJ + SCENE + LOC）：")

    for name in R5:
        check(f"env 生效：{name}=True",
              getattr(config, name) is True,
              f"got={getattr(config, name)!r}")

    extra = {name: getattr(config, name) for name in NOT_ENABLED}
    check("占位/退役开关未开（COC_STAGE_PIPELINE / STATE_OWNER_AUDIT）",
          not any(extra.values()), str(extra))
    check("P3 默认 owner 硬校验开启（STATE_OWNER_ENFORCE=True）",
          config.STATE_OWNER_ENFORCE is True,
          f"got={config.STATE_OWNER_ENFORCE!r}")

    check("26 模块不变",
          len(config.MODULE_DEFAULTS) == 26,
          f"modules={len(config.MODULE_DEFAULTS)}")

    with tempfile.TemporaryDirectory(prefix="coc-ref30-",
                                     ignore_cleanup_errors=True) as tmp:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=config.ERROR_HINTS,
                          sample_hooks=(content_sampling.log_content_sample,)),
            saves_dir=tmp,
        )
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        engine.get_module("module_config_parser").load_config()

        # 由 assembly 装配（总线 26 → 29）。
        check("build_coc_engine + Mock：29 模块、coc__check 在位",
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

        done_flags: list[bool] = []
        error_events: list[str] = []
        exceptions: list[str] = []
        total_done_events = 0
        t0 = time.perf_counter()

        for idx, player_input in enumerate(INPUTS, 1):
            rt = time.perf_counter()
            kinds: list[str] = []
            round_error = ""
            try:
                async for ev in engine.process_round(sid, player_input):
                    kind = ev.get("type")
                    kinds.append(kind)
                    if kind == "done":
                        total_done_events += 1
                    elif kind == "error":
                        round_error = str(ev.get("message") or "")
            except Exception as exc:       # 未捕获异常：记原文，不吞
                exceptions.append(f"round {idx}: {type(exc).__name__}: {exc}")
                kinds.append("__raised__")
            if round_error:
                error_events.append(f"round {idx}: {round_error}")

            is_done = "done" in kinds
            done_flags.append(is_done)
            ms = (time.perf_counter() - rt) * 1000
            print(f"  [round {idx:02d}] input={player_input!r} "
                  f"done={is_done} events={len(kinds)} "
                  f"elapsed={ms:.0f}ms")

        elapsed = time.perf_counter() - t0
        done_count = sum(1 for x in done_flags if x)

        check("30 轮全部 done（30/30）",
              done_count == ROUNDS,
              f"done={done_count}/{ROUNDS}")

        check("每轮恰一条 done（共 30）",
              total_done_events == ROUNDS,
              f"done_events={total_done_events}")

        check("30 轮无 error 事件",
              not error_events,
              "; ".join(error_events[:3]))

        check("30 轮无未捕获异常",
              not exceptions,
              "; ".join(exceptions[:3]))

        check("跑完仍是 29 模块",
              len(engine.bus.all_modules()) == 29,
              f"modules={len(engine.bus.all_modules())}")

        print(f"  30 轮耗时 {elapsed:.2f}s "
              f"（平均 {elapsed / ROUNDS * 1000:.0f}ms/轮）"
              f"；done {done_count}/{ROUNDS}；"
              f"error 事件 {len(error_events)}；"
              f"未捕获异常 {len(exceptions)}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
