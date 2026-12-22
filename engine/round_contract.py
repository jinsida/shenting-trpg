"""轮级工具意图契约。

工具调用、工具执行结果与叙事提交是三个不同事实。本模块只定义轮级
ToolIntent 数据对象，不解释 COC 语义，也不直接写 StateStore。
"""
from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass, field
from typing import Any


INTENT_STATUSES = frozenset({
    "proposed", "deferred", "applied", "rejected", "expired",
})
TERMINAL_INTENT_STATUSES = frozenset({"applied", "rejected", "expired"})
_ID_COUNTER = itertools.count(1)


@dataclass
class ToolIntent:
    """一次工具调用的轮级生命周期。

    ``round_no=None`` 只用于未绑定引擎的旧直调/单元测试；引擎轮次必须经
    ``ToolGateway.begin_round`` 绑定真实 session/round。
    """

    tool: str
    args: dict[str, Any]
    session_id: str = ""
    round_no: int | None = None
    origin: str = "generation"
    intent_id: str = field(default_factory=lambda: f"intent_{next(_ID_COUNTER)}")
    status: str = "proposed"
    attempts: int = 0
    result: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.tool = str(self.tool or "")
        self.args = copy.deepcopy(self.args if isinstance(self.args, dict) else {})
        self.session_id = str(self.session_id or "")
        self.origin = str(self.origin or "generation")
        if self.status not in INTENT_STATUSES:
            raise ValueError(f"未知 ToolIntent 状态：{self.status}")

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_INTENT_STATUSES

    def bind(self, *, session_id: str, round_no: int) -> None:
        """绑定未归属的旧直调；已归属意图不被别的轮次接管。"""
        if self.round_no is None:
            self.round_no = int(round_no)
            if not self.session_id:
                self.session_id = str(session_id or "")

    def matches(self, *, session_id: str | None = None,
                round_no: int | None = None) -> bool:
        if round_no is not None and self.round_no != int(round_no):
            return False
        if session_id is not None and self.session_id != str(session_id or ""):
            return False
        return True

    def deferred_record(self) -> dict[str, Any]:
        """旧队列兼容视图；下划线字段不进入工具 handler 参数。"""
        return {
            "tool": self.tool,
            "args": copy.deepcopy(self.args),
            "_intent_id": self.intent_id,
            "_session_id": self.session_id,
            "_round_no": self.round_no,
        }

    def public(self) -> dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "session_id": self.session_id,
            "round_no": self.round_no,
            "origin": self.origin,
            "tool": self.tool,
            "args": copy.deepcopy(self.args),
            "status": self.status,
            "attempts": self.attempts,
            "result": copy.deepcopy(self.result),
        }
