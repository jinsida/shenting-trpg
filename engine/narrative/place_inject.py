# -*- coding: utf-8 -*-
"""地点注入状态机（引擎层）

为什么在这里
============
「注入由**裁断事件**触发」：上下文压缩是引擎里机械固定的过程
（``ContextAssembler.assemble`` 按 ``HISTORY_MAX_MESSAGES`` 裁最旧），
所以裁断点由引擎层观测、由引擎层记 flag；不靠读 messages 猜窗口。

本模块**只读/写** ``state.typed_data["intent_pipeline"]``（扩展类型），
不 import coc（engine 非 shim 文件零实例 import）。意图/轨迹抽取本身
在 ``coc/intent_pipeline.py``，它调本模块的 ``note_trajectory``。

状态机
=======================
    cut（裁断）           → need_place_inject = True
    assemble（每轮）       → 若 pending_clear 且本轮未裁断 → 清 flag（新轨迹原文已可见）
                           → 若本轮裁断 → flag = True
    新轨迹（post_persist） → last_path 更新；pending_clear = True；flag 保持
    injection_line()      → flag ∧ last_path 非空 → 「最后轨迹：<路径>」

`last_path` 是**轨迹**，不是当前地点（2026-12-12 地点真值收口）。
当前地点只认 ``clock.now.place``（事实清单「地点：」行，AI 经 gen__note_location 锚定）；
本状态机只承载「裁断后补一条最后轨迹」，所以文案不得写成「当前地点」。
依据：分工原则（轨迹是程序可判的结构事实；当前地点归 AI 锚定）、AI 判断权保留
（程序不因轨迹改写当前地点）、开关法（缺省 0 时本模块零行为）。

开关法
======
``LOC_INTENT_PIPELINE`` 缺省 0：所有函数首行返回空/None，零读写零 trace。
"""
from __future__ import annotations

import os

STATE_TYPE = "intent_pipeline"
KEY_CURRENT = "current"
KEY_ROUNDS = "rounds"
MAX_ROUNDS = 200
MODULE_NAME = "intent_pipeline"
# 轨迹行标签（单点出口）：last_path 是**轨迹**，不是当前地点。
# 事实清单据此判断是否与 clock.now.place 去重，不再出现「当前地点：<last_path>」。
TRAJECTORY_LABEL = "最后轨迹："


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _round_of(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def enabled() -> bool:
    """总开关：``LOC_INTENT_PIPELINE``（缺省 0）。运行时读 env + config 双源。"""
    try:
        import config as _c
        if bool(getattr(_c, "LOC_INTENT_PIPELINE", False)):
            return True
    except Exception:      # noqa: BLE001 - 开关面异常按 env
        pass
    try:
        from coord_trace import switch_on as _on
        return bool(_on("LOC_INTENT_PIPELINE"))
    except Exception:      # noqa: BLE001 - 缺 coord_trace 时读 env 缺省关
        raw = str(os.getenv("LOC_INTENT_PIPELINE", "") or "").strip().lower()
        return raw in ("1", "true", "yes")


def _ensure(state) -> None:
    try:
        state.register_type(
            STATE_TYPE, version=1,
            description="意图流水线：裁断/注入/最近轨迹（引擎内部状态）")
    except Exception:      # noqa: BLE001 - 幂等注册失败不阻断
        pass


def read(state) -> dict:
    """只读当前状态（未注册/坏档 → 空 dict）。"""
    try:
        cur = state.get_data(STATE_TYPE, KEY_CURRENT, None)
    except Exception:      # noqa: BLE001
        return {}
    return dict(cur) if isinstance(cur, dict) else {}


def _write(state, cur: dict) -> None:
    _ensure(state)
    try:
        state.set_data(STATE_TYPE, KEY_CURRENT, cur, source=MODULE_NAME)
    except Exception:      # noqa: BLE001 - 状态落不下不阻断本轮
        pass


def note_context_cut(state, round_no: int) -> dict:
    """裁断事件：置 need_place_inject=True（开关关 → 空操作）。"""
    if not enabled() or state is None:
        return {}
    cur = read(state)
    cur["need_place_inject"] = True
    cur["cut_round"] = _round_of(round_no)
    cur["clear_pending"] = False
    _write(state, cur)
    return cur


def note_trajectory(state, round_no: int, path: str) -> dict:
    """新轨迹：更新注入值；若正在注则保持 flag；下一轮无裁断即停注。"""
    if not enabled() or state is None:
        return {}
    p = _text(path)
    if not p:
        return read(state)
    cur = read(state)
    cur["last_traj_round"] = _round_of(round_no)
    cur["last_path"] = p
    cur["clear_pending"] = True
    _write(state, cur)
    return cur


def note_assemble(state, round_no: int, cut: bool) -> dict:
    """组装时推进一步：返回 ``{inject, line, cut, path}``。

    · ``cut=True``（本轮 assemble 真裁了最旧消息）→ flag=True；
    · ``pending_clear`` 且本轮未裁断 → 清 flag（新轨迹原文仍在窗口里）；
    · 两条同时成立 → 以裁断为准（安全侧：注新值）。
    """
    if not enabled() or state is None:
        return {"inject": False, "line": "", "cut": bool(cut), "path": ""}
    cur = read(state)
    r = _round_of(round_no)
    if cut:
        cur["need_place_inject"] = True
        cur["cut_round"] = r
        cur["clear_pending"] = False
    elif cur.get("clear_pending"):
        cur["need_place_inject"] = False
        cur["clear_pending"] = False
    path = _text(cur.get("last_path"))
    inject = bool(cur.get("need_place_inject")) and bool(path)
    line = (TRAJECTORY_LABEL + path) if inject else ""
    rounds = list(cur.get("rounds") or [])
    rounds.append({"round": r, "cut": bool(cut), "inject": bool(inject),
                   "path": path})
    cur["rounds"] = rounds[-MAX_ROUNDS:]
    _write(state, cur)
    return {"inject": inject, "line": line, "cut": bool(cut), "path": path}


def trajectory_path(state) -> str:
    """裁断注入态下的 ``last_path``（= 最后轨迹）；无 → ""。

    判据与 ``injection_line`` 同源（enabled ∧ need_place_inject ∧ last_path 非空），
    只返回**裸路径**：调用方（事实清单）自己决定标签、以及是否与
    ``clock.now.place`` 去重。状态机一行不改，本函数只读。
    """
    if not enabled() or state is None:
        return ""
    cur = read(state)
    if not cur.get("need_place_inject"):
        return ""
    return _text(cur.get("last_path"))


def injection_line(state) -> str:
    """裁断后要补的**最后轨迹**行（不是当前地点；无 → 空串）。只在组装后调用。"""
    path = trajectory_path(state)
    return (TRAJECTORY_LABEL + path) if path else ""


def should_hide_place_line() -> bool:
    """兼容保留：开关开 → 旧「地点：」行改由最后轨迹行承载。

    事实清单已不再隐藏「地点：<clock.now.place>」（当前地点恒注真值），
    本函数只剩旧调用方的兼容语义，不再被 fact_sheet 使用。"""
    return enabled()
