"""
统一错误类型与降级信号
模块抛什么异常、怎么标记不可用、怎么通知依赖者，必须有统一约定。
"""


class EngineError(Exception):
    """引擎基础异常：所有自定义异常的根。"""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail


class StateStoreError(EngineError):
    """状态存储违规：未经注册的类型、引用不存在的实体、非法写入路径等。"""


class RuleEngineError(EngineError):
    """规则引擎错误：未知技能、非法骰子表达式等。"""


class ToolValidationError(EngineError):
    """工具调用网关校验失败：AI 调用了未注册工具或参数不符合 schema。"""


class ModuleUnavailableError(EngineError):
    """模块不可用：故障降级后模块被标记，依赖者收到此信号自行处理。"""


class ContextError(EngineError):
    """上下文组装错误。"""


class LLMError(EngineError):
    """LLM 调用失败（网络/鉴权/限流等）。"""

    def __init__(self, message: str, detail: str = "", user_hint: str = ""):
        super().__init__(message, detail)
        # 面向玩家的友好提示（不暴露技术细节——魔术原则）
        # 缺省文案中性化（非 KP 口吻）——实例侧 KP 文案经 error_hints/子类覆盖
        self.user_hint = user_hint or "请求失败，请重试。"


class SessionError(EngineError):
    """会话保存/恢复失败。"""


class BackgroundIntegrationError(EngineError):
    """背景整合失败：编剧背景卡重试耗尽/LLM
    异常等任何拿不到合法背景卡的原因，统一抛出本异常 = 开局失败（不降级不兜底，
    与主引擎「身份自述超时不兜底」同构）。main.py /api/session/new 窄捕获转
    HTTP 503 提示用户；new_game 内不捕获（冒泡即中断，无存档残留）。"""
