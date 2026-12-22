# -*- coding: utf-8 -*-
r"""甲档只读留痕三通道

定位
----
三条留痕的**唯一落盘口**。三处调用点只做一件事：把本轮已经算出来的
事实（注入清单原文 / 新建实体的同址候选 / 地点未写入的原因位）交进来写一行。
本模块**只写不读**：没有任何判定分支读这里的返回值或文件内容；写成功与否不改变
主流程（返回值只用于单测断言）。

三个开关（**全部缺省关**；缺省 = 零写入、零目录、零文件，与加本文件之前逐字节等价）：

  · ``FACT_SHEET_TRACE=1``    → ``logs/coord_trace/fact_sheet.jsonl``
  · ``ENTITY_INTAKE_TRACE=1`` → ``logs/coord_trace/entity_intake.jsonl``
  · ``LOC_FAIL_TRACE=1``      → ``logs/coord_trace/loc_fail.jsonl``

单一关态闸口：开关检查在 ``write()`` 内部（调用方不必重复判），关态连
``os.makedirs`` 都不会走到——这就是单测「关=零写入」的可证边界。

落盘形态：一行一条 JSON（append-only）。目录可被 ``COORD_TRACE_DIR`` 覆盖（单测用
临时目录，不污染引擎 logs）。任何异常只在 stderr 打一行 warn，绝不抛出。
"""
from __future__ import annotations

import json
import os
import sys
import time

# ---- 开关名（env；缺省关）----
ENV_FACT_SHEET = "FACT_SHEET_TRACE"
ENV_ENTITY_INTAKE = "ENTITY_INTAKE_TRACE"
ENV_LOC_FAIL = "LOC_FAIL_TRACE"
ENV_DIR = "COORD_TRACE_DIR"        # 目录覆盖（缺省 <引擎根>/logs/coord_trace）

# ---- 通道名（= 文件名 `<kind>.jsonl`）----
KIND_FACT_SHEET = "fact_sheet"
KIND_ENTITY_INTAKE = "entity_intake"
KIND_LOC_FAIL = "loc_fail"

_ENGINE_ROOT = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_DIR = os.path.join(_ENGINE_ROOT, "logs", "coord_trace")
_ON_VALUES = ("1", "true", "yes", "on")


def switch_on(name) -> bool:
    """读开关（运行时读 env；缺省/空/0 → False）。

    只读环境变量，不读状态、不写任何东西；关态零副作用。
    """
    try:
        return str(os.environ.get(str(name), "")).strip().lower() in _ON_VALUES
    except Exception:      # noqa: BLE001 - 环境面异常按关（开关法：默认关）
        return False


def trace_dir() -> str:
    """留痕目录：``COORD_TRACE_DIR`` 覆盖，否则 <引擎根>/logs/coord_trace。"""
    try:
        override = str(os.environ.get(ENV_DIR, "") or "").strip()
    except Exception:      # noqa: BLE001 - 环境面异常按缺省
        override = ""
    return override or _DEFAULT_DIR


def write(kind: str, payload: dict, *, switch: str,
          session_id: str = "") -> bool:
    """把一条留痕追加进 ``<dir>/<kind>.jsonl``；返回是否真的写了。

    · ``switch`` 关（缺省）→ 立刻 False：**不建目录、不建文件、不写一字节**；
    · 写盘任何异常 → stderr 一行 warn，返回 False，绝不抛出；
    · 返回值只给单测用，主链路不读（只写不读）。
    """
    if not switch_on(switch):
        return False                  # 关态闸口：零写入（单测可证的边界）
    try:
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"),
               "kind": str(kind)}
        if session_id:
            rec["session_id"] = str(session_id)
        if isinstance(payload, dict):
            rec.update(payload)
            rec["kind"] = str(kind)   # 通道名不被 payload 覆盖（文件名同源）
        d = trace_dir()
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{kind}.jsonl")
        line = json.dumps(rec, ensure_ascii=False, default=str)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        return True
    except Exception as e:      # noqa: BLE001 - 留痕失败只 warn，不影响主流程
        try:
            print(f"[coord_trace] warn 留痕写失败（主流程不受影响）: "
                  f"{type(e).__name__}: {e}", file=sys.stderr, flush=True)
        except Exception:       # noqa: BLE001 - 连 stderr 都不可用就算了
            pass
        return False
