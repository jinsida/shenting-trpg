"""
可插拔模块基类 + AI-程序通信原语
====================================================================
- 模块只暴露"状态接口"，不暴露"剧情接口"；模块间通信只走模块总线
- 模块注册时必须声明 reads/writes 状态类型与软依赖 requires
- 四原语 + 一 async helper：inject_context / inject_hidden_instruction /
  register_tool / validate_ai_output（原语）+ request_ai_output（async helper，
  实验面，不承诺结果，不计入原语数）—— 模块与 AI 通信必须走原语（AI-程序通信墙）
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from engine.module_bus import ModuleBus
    from engine.state_store import StateStore
    from engine.tool_gateway import ToolGateway
    from engine.context_assembler import ContextAssembler


class AIPrimitives:
    """
    AI-程序通信原语。模块持有 ctx.ai 即可，禁止绕过原语直接拼提示词。
    核心协议是四个稳定原语；request_ai_output 按 D1=B 降级为 async helper（实验面），
    不是核心原语：保留方法、签名不变，但不承诺返回结果。
    """

    def __init__(self, bus: "ModuleBus", gateway: "ToolGateway",
                 assembler: "ContextAssembler", module_name: str):
        self._bus, self._gateway, self._asm = bus, gateway, assembler
        self._module = module_name

    def inject_context(self, layer: str, content: str, priority: int = 5) -> None:
        """模块向 AI 写可见信息（state/scene/tool_result 层）。"""
        self._asm.inject(layer, content, priority=priority, source=self._module,
                         round_no=self._bus.round_no if hasattr(self._bus, "round_no") else 0)

    def inject_hidden_instruction(self, content: str, priority: int = 2) -> None:
        """注入不可见指令（进入控制层，经总线约束仲裁排序）。"""
        self._bus.add_constraint(source=self._module, priority=priority, kind="hidden", content=content)

    async def request_ai_output(self, prompt: str, schema: dict) -> Optional[dict]:
        """async helper（D1=B），**不是核心原语**；不承诺返回结构化结果。

        当前实现（v0.3.1 行为不变）：把 prompt 作为控制层文本入池，并把
        {module, prompt, schema} 追加进 pending_structured_requests；当前无消费者、
        schema 未被读取，返回 None。调用方不得依赖它返回结果（见 PROTOCOL §2.4）。
        改动仅限本 docstring；方法体/签名/行为均未变。
        """
        self._bus.add_constraint(
            source=self._module, priority=3, kind="structured_request",
            content=prompt)
        self._bus.pending_structured_requests.append({"module": self._module, "prompt": prompt, "schema": schema})
        return None

    def register_tool(self, name: str, description: str, parameters: dict, handler,
                      write_mode: str = "direct") -> None:
        """注册受控工具（gen__ 模块命名空间）。
        工具受模块开关门禁（开关法）：模块被禁用时，其工具自动失效并回传说明。

        ``write_mode`` 可选（缺省 ``direct``，旧调用兼容）：显式声明 ``proposal``
        时向网关登记提案分派；是否实际进入提案态仍由网关按
        ``TOOL_TWO_PHASE_ENABLED`` 开关判定（开关 0 走逐字旧路径）。"""
        if not name.startswith("gen__"):
            name = f"gen__{name}"
        module_name, bus = self._module, self._bus

        def guarded(args):
            if not bus.is_enabled(module_name):
                return {"error": "该工具当前不可用，请继续叙事。"}
            return handler(args)

        # 给包装函数挂"归属模块"标记，
        # ToolGateway 注册时只读记录（game_loop 工具循环据此设 current_writer）。
        # 只是一个函数属性，不改门禁/参数/返回语义（开关 0 时无人读）。
        guarded._state_owner = module_name
        self._gateway.register_tool(name, description, parameters, guarded, source="module")
        mode = str(write_mode or "direct").strip().lower()
        if mode != "direct":
            self._gateway.set_tool_write_mode(name, mode)

    def current_proposal_builder(self):
        """当前工具调用绑定的提案捕捉器（无 → None）。

        模块经此访问口判断是否处于提案态；开关 0 / 未声明 proposal 的工具恒为
        None，模块走旧直接路径。依据通信墙：模块不直接触碰网关/作用域内部。
        """
        from engine import tool_proposal
        return tool_proposal.current_builder()

    def require_tool(self, name: str) -> None:
        """声明本轮必须调用的工具（委托网关；只允许已注册工具）。

        模块经原语声明义务，不直接触达网关内部（AI-程序通信墙）；网关拒绝
        未注册工具/冲突义务并抛 `ToolValidationError`，不静默忽略。义务由
        game_loop 在主工具循环首个模型调用一次性取用为 `tool_choice`，轮末
        清空；未声明时旧调用不传 `tool_choice`（开关法：零行为变化）。"""
        self._gateway.require_tool(name)

    def validate_ai_output(self, data, schema: dict) -> tuple[bool, str]:
        """验证 AI 输出是否满足约束。"""
        return self._gateway.validate_ai_output(data, schema)


class ModuleContext:
    """模块运行时上下文：唯一的世界状态读写通道 + 通信原语 + 总线消息入口。"""

    def __init__(self, state: "StateStore", ai: AIPrimitives, bus: "ModuleBus",
                 session_id: str, round_no: int, saves_dir: str | None = None):
        self.state = state
        self.ai = ai
        self.bus = bus
        self.session_id = session_id
        self.round_no = round_no
        # 本实例档池根（会话外独立文件按
        # `<saves_dir>/<feature>/<session_id>/` 落，与 SessionManager 同源；
        # 缺省 None = 模块不消费，保持旧构造五参兼容）。
        self.saves_dir = saves_dir

    def send(self, to: str, msg_type: str, payload: dict) -> None:
        """模块间消息：必须经由总线（AI-程序通信墙 / 模块间通信只走总线）。"""
        self.bus.route({"from": self.bus.current_module or "unknown", "to": to,
                        "type": msg_type, "payload": payload})


class BaseModule:
    """
    可插拔模块基类。子类必须声明：
      name / description / reads / writes（状态类型读写声明）
    可选声明：requires（软依赖模块名列表）、execution_order（时序，越小越先）、
              priority（约束仲裁优先级，越小越硬）、default_enabled、
              scenes（场景契约：本模块在哪些场景有意义，空集 = 不参与路由）
    钩子：on_register / on_enable / on_disable / on_player_input / on_round_end /
          on_tool_result / on_message / on_scene（场景路由契约，见 engine/scene_router.py）
    """
    name: str = "base"
    description: str = ""
    reads: set = set()
    writes: set = set()
    requires: list = []
    execution_order: int = 100
    priority: int = 5
    default_enabled: bool = True
    # ---- 场景声明（场景契约层）----
    # 依据宪法「AI-程序通信墙」：模块只声明"自己在哪些场景有意义"，
    # 由程序按 scene 值匹配路由（契约见 engine/scene_router.py）。
    # 空集 = 不参与场景路由；既有模块不声明即维持原行为。
    scenes: set[str] = set()

    def __init__(self) -> None:
        self._last_ctx: Optional[ModuleContext] = None

    # ---- 生命周期 ----
    def on_register(self, ctx: ModuleContext) -> None: ...
    def on_enable(self) -> None: ...
    def on_disable(self) -> None: ...

    # ---- 每轮钩子 ----
    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        """玩家输入后、上下文组装前执行。模块在此做状态更新与上下文注入。"""

    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        """LLM 输出与工具结算后执行。"""

    def on_tool_result(self, ctx: ModuleContext, tool_name: str, result: dict) -> None:
        """单个工具结果回填后即时执行（事件驱动条件注入通道）。
        默认 no-op：run_hook 按名分发，若基类不定义本钩子，任何模块被广播时
        getattr 都会 AttributeError → 模块被标记不可用（故障降级误伤），故必须在此占位。"""

    def on_message(self, msg: dict) -> None:
        """总线消息入口（模块间通信唯一通道）。"""

    # ---- 场景路由钩子（场景契约层）----
    def on_scene(self, ctx: dict, scene: str, evidence: str) -> dict:
        """场景钩子：模块在"本轮被判为某个场景"时表达要做什么；默认什么都不做。

        依据宪法「分工原则」与「AI-判断权保留」：引擎只按场景把模块叫起来，
        做什么、注入什么由模块自己决定；不做 = 返回 {}，引擎不代模块编内容。

        返回契约（键都可选，均为可选参与）：
          inject: str  叙事内口吻的一段话（禁系统词：系统 / 模块 / 隐藏指令 等）；
          state:  dict 本轮状态切片（写回待后续接线，只定义字段）；
          tools:  list 模块要发起的工具调用（只定义字段，不实现消费）。
        ctx 只含 {scene, confidence, evidence, state_slice}（engine/scene_router.py
        的 build_scene_ctx 构造），不含引擎 / 总线 / 状态存储 / llm。
        """
        return {}

    # ---- 工具执行回调（供网关调用模块注册的工具时使用）----
    def on_new_session(self, ctx: ModuleContext, character_data: dict) -> None:
        """新游戏局创建时执行一次（加载模组配置、初始化时钟等）。"""
