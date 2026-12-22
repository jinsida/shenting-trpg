# -*- coding: utf-8 -*-
"""Reference Profile R5 测试：WB + COMMIT + ADJ + SCENE + LOC 全开。

 架构收口第一切片：LOC_INTENT_PIPELINE 缺省改 1（PC 移动由后台
地点流水线处理）；PC 移动收口切片：LOCATION_SCENE_GRAPH_ENABLED 缺省改 1
（scene_graph 模块/类型装配，B=1 单写面）；PC 移动单写者收口：
LOCATION_VERIFIER_WRITE 缺省改 1（scene_graph 2.16 只产候选，verifier 2.17
唯一写地点）。

口径（见 docs/REFERENCE_PROFILE.md）：
  1. 设置 env → import config：断言 FACT_WRITEBACK_ENABLED=True、
     FACT_COMMIT_ENABLED=True、ADJUDICATION_ENABLED=True、
     SCENE_SCOPED_ENTITIES=True、LOC_INTENT_PIPELINE=True；
     COC_STAGE_PIPELINE / STATE_OWNER_AUDIT 未开，STATE_OWNER_ENFORCE 为 P3 默认开；
  2. 清空开关 env 的子进程里重 import config：断言默认 profile 中
     FACT_WRITEBACK_ENABLED / FACT_COMMIT_ENABLED / STATE_OWNER_ENFORCE /
     LOC_INTENT_PIPELINE / LOCATION_SCENE_GRAPH_ENABLED /
     LOCATION_VERIFIER_WRITE / SCENE_SCOPED_ENTITIES 为 True（前两者程序侧
 提交权威，ENFORCE 为 P3 默认硬校验，LOC/B/WRITE 为 收口切片
     缺省，SCENE 自  起缺省开启、显式 0 回退），
     ADJUDICATION_ENABLED 及占位/退役开关仍为 False；
  3. 沿用 tests/test_coc_smoke.py 的 build / new_game / process_round 流程，
     Mock 起引擎跑 1 轮，确认 R5（事实写回 + 单写入口 + 裁决回流 +
     场景投影 + 意图地点流水线）下不崩；
  4. config.MODULE_DEFAULTS 26 模块不变；B=1 / RECALL_CONTRACT=1 /
     LOCATION_AUTHORITY=1 缺省下引擎多装配 scene_graph + recall_contract +
     location_authority 模块（总线 29）；不改 main.py / config.py 默认值 /
     引擎逻辑。

运行：``python -B tests/test_reference_profile.py``
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 全部目标 / 占位 / 退役开关。reference R5 = 只开前五个。
WB = "FACT_WRITEBACK_ENABLED"
COMMIT = "FACT_COMMIT_ENABLED"
ADJ = "ADJUDICATION_ENABLED"
SCENE = "SCENE_SCOPED_ENTITIES"
LOC = "LOC_INTENT_PIPELINE"
SG = "LOCATION_SCENE_GRAPH_ENABLED"
VW = "LOCATION_VERIFIER_WRITE"
SWITCHES = (
    WB,
    COMMIT,
    ADJ,
    SCENE,
    LOC,
    SG,
    VW,
    "COC_STAGE_PIPELINE",
    "STATE_OWNER_AUDIT",
    "STATE_OWNER_ENFORCE",
)

# ---- reference R5：必须在 import config 之前设 env（config 在 import 期解析开关）----
# 先清掉外部 shell 可能带进来的值，再显式打开 R5 的五个开关，
# 避免「测试声明开五个、实际被外部 env 多开一个」。
for _name in SWITCHES:
    os.environ.pop(_name, None)
os.environ[WB] = "1"
os.environ[COMMIT] = "1"
os.environ[ADJ] = "1"
os.environ[SCENE] = "1"
os.environ[LOC] = "1"

import config  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock, content_sampling  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

# 明确不属于 reference 的占位/度量开关，一并防误开。
# STATE_OWNER_ENFORCE 自 P3 起为默认开（见 config.py），不再列入。
NOT_ENABLED = ("COC_STAGE_PIPELINE", "STATE_OWNER_AUDIT")

# 默认 profile 探针：在子进程里用**没有开关 env** 的环境重新 import config。
# 子进程结果写文件（不走管道），失败也写文件，避免「拿不到错误原文」。
_DEFAULT_PROBE = (
    "import json, sys\n"
    "out = sys.argv[3]\n"
    "try:\n"
    "    sys.path.insert(0, sys.argv[1])\n"
    "    import config\n"
    "    names = sys.argv[2].split(',')\n"
    "    vals = {n: bool(getattr(config, n)) for n in names}\n"
    "    payload = {'values': vals}\n"
    "except BaseException as exc:\n"
    "    payload = {'error': type(exc).__name__ + ': ' + str(exc)}\n"
    "with open(out, 'w', encoding='utf-8') as fh:\n"
    "    fh.write(json.dumps(payload))\n"
)


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def probe_default_profile(tmpdir: str) -> dict:
    """清空开关 env 的子进程里重 import config，返回 {开关: bool}。"""
    env = {k: v for k, v in os.environ.items() if k not in SWITCHES}
    out_path = os.path.join(tmpdir, "default_profile.json")
    try:
        subprocess.run(
            [sys.executable, "-B", "-c", _DEFAULT_PROBE,
             str(ROOT), ",".join(SWITCHES), out_path],
            cwd=str(ROOT), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=180,
        )
    except Exception as exc:            # 子进程起不来：把原因带回去
        return {"__probe_error__": f"{type(exc).__name__}: {exc}"}
    try:
        with open(out_path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:
        return {"__probe_error__": f"{type(exc).__name__}: {exc}"}


async def main() -> int:
    print("Reference Profile R5 "
          "(FACT_WRITEBACK + FACT_COMMIT + ADJUDICATION + SCENE + LOC):")

    check("env 生效：FACT_WRITEBACK_ENABLED=True",
          config.FACT_WRITEBACK_ENABLED is True,
          f"got={config.FACT_WRITEBACK_ENABLED!r}")
    check("env 生效：FACT_COMMIT_ENABLED=True（R2 目标，R5 保留）",
          config.FACT_COMMIT_ENABLED is True,
          f"got={config.FACT_COMMIT_ENABLED!r}")
    check("env 生效：ADJUDICATION_ENABLED=True（R3 目标，R5 保留）",
          config.ADJUDICATION_ENABLED is True,
          f"got={config.ADJUDICATION_ENABLED!r}")
    check("env 生效：SCENE_SCOPED_ENTITIES=True（R4 目标，R5 保留）",
          config.SCENE_SCOPED_ENTITIES is True,
          f"got={config.SCENE_SCOPED_ENTITIES!r}")
    check("env 生效：LOC_INTENT_PIPELINE=True（R5 目标）",
          config.LOC_INTENT_PIPELINE is True,
          f"got={config.LOC_INTENT_PIPELINE!r}")
    check("LOCATION_SCENE_GRAPH_ENABLED 缺省 True（PC 移动收口）",
          config.LOCATION_SCENE_GRAPH_ENABLED is True,
          f"got={config.LOCATION_SCENE_GRAPH_ENABLED!r}")
    check("LOCATION_VERIFIER_WRITE 缺省 True（PC 移动单写者收口）",
          config.LOCATION_VERIFIER_WRITE is True,
          f"got={config.LOCATION_VERIFIER_WRITE!r}")

    extra = {name: getattr(config, name) for name in NOT_ENABLED}
    check("占位/退役开关未开（COC_STAGE_PIPELINE / STATE_OWNER_AUDIT）",
          not any(extra.values()), str(extra))
    check("P3 默认 owner 硬校验开启（STATE_OWNER_ENFORCE=True）",
          config.STATE_OWNER_ENFORCE is True,
          f"got={config.STATE_OWNER_ENFORCE!r}")

    check("26 模块不变",
          len(config.MODULE_DEFAULTS) == 26,
          f"modules={len(config.MODULE_DEFAULTS)}")

    with tempfile.TemporaryDirectory(prefix="coc-ref-",
                                     ignore_cleanup_errors=True) as tmp:
        probe = probe_default_profile(tmp)
        if "__probe_error__" in probe:
            check("默认 profile：WB/COMMIT/ENFORCE/LOC/SCENE=True，其余 False（清空 env 子进程）",
                  False, probe["__probe_error__"])
        else:
            values = probe.get("values") or {}
            expected = {name: (name in (WB, COMMIT, "STATE_OWNER_ENFORCE",
                                        LOC, SG, VW, SCENE))
                        for name in SWITCHES}
            check("默认 profile：WB/COMMIT/ENFORCE/LOC/LOCATION_SCENE_GRAPH/"
                  "LOCATION_VERIFIER_WRITE/SCENE=True，其余 False（清空 env 子进程）",
                  values == expected,
                  str(values))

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
        check("build_coc_engine + Mock：29 模块（含 scene_graph、recall_contract、location_authority）、coc__check 在位",
              engine is not None
              and len(engine.bus.all_modules()) == 29
              and engine.get_module("scene_graph") is not None
              and engine.gateway.has_tool("coc__check"),
              f"modules={len(engine.bus.all_modules())} "
              f"has_sg={engine.get_module('scene_graph') is not None} "
              f"has_check={engine.gateway.has_tool('coc__check')}")

        stats = engine.rules.roll_stats()
        sid = engine.new_game({
            "name": "林远", "age": 27, "gender": "男",
            "bg": "来查访叔父死因的记者",
            "attributes": stats["attributes"],
            "skills": {**engine.rules.cfg["skills"]["defaults"],
                       "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50},
        })
        check("new_game 建局（reference）",
              bool(sid)
              and any(e["type"] == "pc" for e in engine.state.list_entities()),
              f"sid={sid!r}")

        events = []
        async for ev in engine.process_round(sid, "__START__"):
            events.append(ev)
        kinds = [e.get("type") for e in events]
        check("1 轮 process_round 跑完（R5 开 WB+COMMIT+ADJ+SCENE+LOC，不崩）",
              "done" in kinds,
              f"kinds={kinds[:12]}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
