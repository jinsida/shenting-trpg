# -*- coding: utf-8 -*-
"""当前请求的 LLM 作用域（多实例 LLM 串台防护）

背景
----
`coc/assembly.build_default_assembly` 把 llm 绑到 `coc/attr_gate` 与
`coc/strict_commit` 的**模块级全局** `_LLM`，每建一个引擎覆盖一次。同进程
同时存在多个引擎（不同实例）时，后建引擎覆盖先建引擎，分类器/修补请求
会串到别人的 llm。

做法（上下文作用域，不改实例结构）
--------------------------------
用 `contextvars.ContextVar` 表达「当前请求作用域内该用哪个 llm」：
  · `engine/game_loop.process_round` 每轮入口 `set_current(self.llm)`；
  · `coc/attr_gate` / `coc/strict_commit` 调 llm 时**优先取 scope**，
    取不到才回退装配时 `bind_llm` 写下的全局（直调/测试不变）。

ContextVar 绑定在当前 asyncio 任务/线程的上下文里：请求任务结束随上下文
销毁，不重置全局、不改引擎实例结构；`bind_llm` 保留作直调/测试回退。

本模块在 engine 层，零 coc import（engine 不得反向依赖 coc）。
"""
from __future__ import annotations

from contextvars import ContextVar

# default=None：没有进入 process_round（直调/测试）时保持「无作用域」语义，
# 消费方向下回退到 bind_llm 绑定的全局实例。
_current_llm: ContextVar[object] = ContextVar("current_llm", default=None)


def set_current(llm) -> None:
    """把 llm 设为当前请求作用域的 LLM。

    `None` = 清除作用域（恢复 bind_llm 全局回退）；生产入口每轮设为 self.llm。
    """
    _current_llm.set(llm)


def get_current():
    """当前请求作用域的 LLM；无作用域（或已清除）→ None。"""
    return _current_llm.get()
