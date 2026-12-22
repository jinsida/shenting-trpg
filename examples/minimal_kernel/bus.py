"""最小总线：五层上下文、约束池、工具注册、模块消息。"""
from dataclasses import dataclass
from typing import Any, Callable

LAYERS = ("static", "state", "scene", "tool_result", "control")


class BusError(Exception):
    pass

@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Callable[[dict], Any]

class ModuleBus:
    def __init__(self):
        self.layers = {name: [] for name in LAYERS}
        self.constraints, self.tools, self.messages = [], {}, {}
    def inject(self, layer, content, priority=5, source="?"):
        if layer not in LAYERS:
            raise BusError(f"未知上下文层: {layer}")
        if content.strip():
            self.layers[layer].append({"content": content, "priority": priority, "source": source})
    def add_constraint(self, source, content, priority=2, kind="hidden"):
        if content.strip():
            self.constraints.append({"source": source, "content": content, "priority": priority, "kind": kind})
    def arbitrate(self):
        items = sorted(self.constraints, key=lambda c: c["priority"])
        self.constraints = []
        return items
    def register_tool(self, tool):
        if "__" not in tool.name:
            raise BusError(f"工具名必须是 xxx__yyy: {tool.name}")
        if tool.name in self.tools:
            raise BusError(f"工具重复注册: {tool.name}")
        self.tools[tool.name] = tool
    def route(self, to, msg_type, payload):
        self.messages.append({"to": to, "type": msg_type, "payload": payload})
