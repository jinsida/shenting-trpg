# -*- coding: utf-8 -*-
"""本轮原文作用域（工具执行期客观校验）
=====================================================================

为什么要有这个模块
------------------
工具 handler 的入参只有 `args`（AI-程序通信墙：工具协议不夹带系统上下文）。
但程序需要客观校验「evidence_quote 在本轮原文」——
本轮正文在引擎里是**工具循环的局部变量** `round_text`（生成中、未定稿），
handler 拿不到。若 handler 改读 `llm.assistant_text`，只能看到**当前一跳**的
文字（`stream_chat` 每次调用重置缓冲）；多跳轮里跨跳的引文会被误判「不在原文」，
违反「程序只验客观是否」（分工原则：程序判不了就无法判，不能拿不完整的面硬判）。

做法（与 `engine/llm_scope` 同款的请求作用域，不改工具协议）
------------------------------------------------------------
`ContextVar` 表达「当前请求作用域内的本轮原文」：
  · `engine/game_loop` 每次 `gateway.execute` 前 `set_text(round_text)`，
    执行后 `clear()`（异常也清，`finally`）；
  · 消费方（coc/fact_change）先取作用域，取不到才回退当前 llm 的
    `assistant_text`（直调/测试没有引擎工具循环时的兜底）。

已知边界
--------
· 工具执行时 `round_text` 是**本轮草稿**（后续守卫/严格提交可能改写终稿）；
  校验口径 = 引文在「本轮已生成正文」里逐字出现，不等同于「终稿」。
· 只在工具执行期有意义；轮末阶段钩子直接读 `ctx.round_text`，不用本模块。

本模块在 engine 层，零 coc import（engine 不得反向依赖 coc）。
"""
from __future__ import annotations

from contextvars import ContextVar

# default=""：没有进入工具循环（直调/测试）时语义 = 「无本轮原文」，
# 消费方向下回退 llm.assistant_text（与 llm_scope 的 None 回退同款）。
_round_text: ContextVar[str] = ContextVar("round_scope_text", default="")


def set_text(text) -> None:
    """把本轮已生成正文设为当前请求作用域的原文（空串 = 明确无原文）。"""
    _round_text.set(str(text or ""))


def get_text() -> str:
    """当前请求作用域的本轮原文；无作用域 → ""（消费方自行回退）。"""
    return _round_text.get() or ""


def clear() -> None:
    """清除作用域（工具执行结束即清，避免串到下一个工具/下一轮）。"""
    _round_text.set("")
