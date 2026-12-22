"""四原语 + 一 async helper：模块与 AI 的唯一通道（PROTOCOL D1=B）。"""
from bus import LAYERS, BusError, Tool

CORE_PRIMITIVES = ("inject_context", "inject_hidden_instruction", "register_tool", "validate_ai_output")
MODULE_LAYERS = ("state", "scene", "tool_result")


class ContextError(Exception):
    pass


class ToolValidationError(Exception):
    pass


def _type_ok(value, type_name):
    kinds = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}
    return isinstance(value, kinds.get(type_name, object))


class AIPrimitives:
    def __init__(self, bus, module_name):
        self._bus = bus
        self._module = module_name
    def inject_context(self, layer, content, priority=5):
        if layer not in LAYERS:
            raise ContextError(f"未知层: {layer}")
        if layer not in MODULE_LAYERS:
            raise ContextError(f"通信墙：模块不得写 {layer} 层")
        self._bus.inject(layer, content, priority, source=self._module)
    def inject_hidden_instruction(self, content, priority=2):
        self._bus.add_constraint(self._module, content, priority, kind="hidden")
    def register_tool(self, name, description, parameters, handler):
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            raise ToolValidationError("parameters 必须是 type=object 的 JSON Schema")
        try:
            self._bus.register_tool(Tool(name, description, parameters, handler))
        except BusError as exc:
            raise ToolValidationError(str(exc)) from exc
    def validate_ai_output(self, data, schema):
        if not isinstance(data, dict):
            return False, "输出必须是 object"
        for key in schema.get("required", []):
            if key not in data:
                return False, f"缺少字段: {key}"
        for key, rule in schema.get("properties", {}).items():
            if key in data and not _type_ok(data[key], rule.get("type")):
                return False, f"字段 {key} 类型不符"
        return True, "ok"
    async def request_ai_output(self, prompt, schema, call_llm=None):
        """D1=B：实验 helper。不建队列；未注入 call_llm 时返回 None。"""
        if call_llm is None:
            return None
        data = await call_llm(prompt)
        return data if self.validate_ai_output(data, schema)[0] else None


class ModuleContext:
    """模块拿到的全部能力：state / ai / send。不暴露 bus 与 assembler。"""
    __slots__ = ("state", "ai", "session_id", "round_no", "_bus")
    def __init__(self, state, ai, session_id="demo", round_no=1, bus=None):
        self.state, self.ai, self.session_id = state, ai, session_id
        self.round_no, self._bus = round_no, bus
    def send(self, to, msg_type, payload):
        if self._bus is None:
            raise ContextError("ModuleContext 未接总线")
        self._bus.route(to, msg_type, payload)
