"""
LLM 适配层
========================================
- OpenAI 兼容协议对接 DeepSeek（base_url 可换任意兼容服务）
- 流式输出 + 工具调用增量累积（finish_reason=tool_calls 时进入工具循环）
- Mock 模式：无 API Key 或 ENGINE_MOCK=1 时启用，离线跑通全流程（也是"开关法"验证手段）
- 剧本归实例（mock_backend 注入，协议 script(client, messages)，
  缺省走核心通用剧本）；错误文案键控注入（error_hints，缺省中性）；
  采样策略经 sample_hooks 回调（缺省空钩，定位管道 set/get_sample_context 留核心）
- 魔术原则：LLM 故障对玩家只呈现友好提示，不暴露技术细节
"""
from __future__ import annotations

import asyncio
import copy
import os
from typing import AsyncGenerator

from config import (DEEPSEEK_API_KEY, ENGINE_MOCK, LLM_BASE_URL,  # noqa: E402
                    LLM_MAX_RETRIES, LLM_MAX_TOKENS, LLM_MODEL, LLM_TEMPERATURE,
                    LLM_TIMEOUT, MAX_TOOL_LOOP)
from .errors import LLMError  # noqa: E402


# ══════════════════════════════════════════════════════════════
# Token 计量（只为测「有/无前置的总消耗」
# --------------------------------------------------------------
# 这是 reasoning 模型：completion_tokens 里混着思考量
# （实测 60 个 completion 里 54 是 reasoning）。
# 不比 reasoning 就算不清"前置到底省不省"。
#
# 开关：LLM_COUNT_USAGE=1。默认关 —— 生产行为零改动。
# 注意：usage 块出现在 choices=[] 的空 chunk 里，
# 原代码 `if not chunk.choices: continue` 会把它丢掉。
# ══════════════════════════════════════════════════════════════
TOKEN_USAGE = {"calls": 0, "in": 0, "out": 0, "reasoning": 0,
               "cache_hit": 0, "total": 0}


def usage():
    return dict(TOKEN_USAGE)


def reset_usage():
    for _k in TOKEN_USAGE:
        TOKEN_USAGE[_k] = 0


def counting() -> bool:
    import os as _os
    return str(_os.environ.get("LLM_COUNT_USAGE", "0")).strip() in ("1", "true", "on")


def mock_enabled() -> bool:
    if ENGINE_MOCK in ("1", "true", "True", "yes"):
        return True
    if ENGINE_MOCK in ("0", "false", "False", "no"):
        return False
    return not bool(DEEPSEEK_API_KEY)          # auto


# ======================================================
# content 采样定位（纯管道——策略归实例，核心只存取定位信息；
# 经 get_sample_context() 供实例采样策略读 session/round）
# ======================================================
_sample_ctx = {"session": "?", "round": 0}


def set_sample_context(session_id: str, round_no: int) -> None:
    """采样定位信息（session/round 由回合编排器每轮喂入；纯日志管道）。
    审卡器等非回合调用沿用最近一次值（缺省 '?'），不影响任何游戏行为。"""
    _sample_ctx["session"] = str(session_id)
    _sample_ctx["round"] = int(round_no)


def get_sample_context() -> dict:
    """采样定位读取口（实例采样策略消费；纯管道，只读副本）。"""
    return dict(_sample_ctx)


# ======================================================
# 错误文案中性缺省（实例经 error_hints 键控覆盖——COC 侧见 config.ERROR_HINTS）
# ======================================================
_NEUTRAL_HINTS = {
    "request_failed": "请求失败，请重试。",
    "stream_broken": "生成被中断了，请重试。",
    "empty_response": "没有收到回复，请再说一次。",
}


# ======================================================
# 缺省 Mock 剧本（实例未提供 mock_backend 时的中性兜底）
# 不选报错——报错会让缺省构造的 Engine 轮直接抛错
# （其他实例的 _setup_engine 全走缺省构造）；通用剧本 = 占位文本一轮 + finish_stop，
# 无工具调用，保轮可完成。实例剧本（如 COC 侧 engine/coc_mock.py）经注入覆盖。
# ======================================================
async def _default_mock_backend(client, messages) -> AsyncGenerator[dict, None]:
    async for ev in client.emit("（Mock 模式：实例未提供剧本。）"):
        yield ev


class LLMClient:
    """统一入口：真实（OpenAI 兼容）与 Mock 两个后端，对上层完全同构。
    构造注入：mock_backend（剧本）/ error_hints（文案键控）/ sample_hooks（采样回调）。"""

    def __init__(self, mock_backend=None, error_hints: dict | None = None,
                 sample_hooks=()) -> None:
        self._client = None
        self._mock_backend = mock_backend or _default_mock_backend
        self._hints = {**_NEUTRAL_HINTS, **(error_hints or {})}
        self._sample_hooks = tuple(sample_hooks)
        if not mock_enabled():
            from openai import AsyncOpenAI
            self._client = AsyncOpenAI(
                api_key=DEEPSEEK_API_KEY, base_url=LLM_BASE_URL, timeout=LLM_TIMEOUT)

    def fork(self) -> "LLMClient":
        """派生独立实例。

        背景：`stream_chat` 开头会把 self.collected_tool_calls / assistant_text
        / reasoning_text 重置为空。主流尚未结束时，段级守卫整轮重写
        （game_loop._seg_check_push）与 5.5 检定纪律重写（guards._check_discipline_hook）
        若嵌套调用同一个 client，主流的已累积产物会被清零；重写结束后主流继续
        append，轮末 assistant_text 变成「重写产物 + 主跳残段」拼接。

        做法：浅复制配置（mock 剧本 / 文案 / 采样钩子 / 底层 AsyncOpenAI 客户端
        引用——均无单次调用的可变状态），把三个产物缓冲重置为空后返回独立实例。
        嵌套重写的 stream_chat 与缓冲读取都落在 fork 上，主实例缓冲不受影响；
        顶层调用仍用原实例，`stream_chat` 的重置语义不变。
        """
        _fork = copy.copy(self)
        _fork.collected_tool_calls = []
        _fork.assistant_text = ""
        _fork.reasoning_text = ""
        return _fork

    async def aclose(self) -> None:
        """幂等关闭底层 AsyncOpenAI 客户端（服务退出收尾）。

        依据（宪法）：
        · 有序度——收尾失败容忍（异常吞掉），不追加防御层、不影响主流程；
        · 剃刀原理——只在出现具体问题（真机退出时 httpx 报
          ``generator didn't stop after athrow()``）时补这一处关闭，不扩大改造面。

        行为：
        · Mock（客户端为 None）直接返回；
        · 关闭后置空，二次调用直接返回（幂等）；
        · 依次尝试 ``aclose`` / ``close``（不同 SDK 版本命名不同），
          返回值兼容协程与同步两种形态；
        · 任何异常吞掉、不抛。
        """
        for _attr in ("_client",):
            _client = getattr(self, _attr, None)
            if _client is None:
                continue
            setattr(self, _attr, None)
            for _name in ("aclose", "close"):
                _fn = getattr(_client, _name, None)
                if _fn is None:
                    continue
                try:
                    _r = _fn()
                    if hasattr(_r, "__await__"):
                        await _r
                except Exception:
                    pass
                break

    # ------------------------------------------------------
    # 对外主接口：流式生成，事件类型：
    #   {"type": "delta", "text": str}
    #   {"type": "finish_tool_calls"}        —— 需要执行工具后再次进入
    #   {"type": "finish_stop"}              —— 正常结束
    #   {"type": "finish_truncated"}         —— 截断结束（length/content_filter/无终止原因；
    #                                         消费方须丢弃尾部脏数据，下次生成从新状态全新开始）
    #   {"type": "stream_reset"}             —— 中断重试前置信号（本跳此前已流出的残词/草稿整段作废，
    #                                         禁止与后续尝试拼接）
    # 同时通过 self.collected_tool_calls / self.assistant_text 取回本段产物
    # ------------------------------------------------------
    async def stream_chat(self, messages: list[dict], tools: list[dict] | None = None,
                          temperature: float | None = None,
                          model: str | None = None,
                          max_tokens: int | None = None,
                          allow_empty: bool = False,
                          reasoning_effort: str | None = None,
                          tool_choice: str | dict | None = None) -> AsyncGenerator[dict, None]:
        """新增四个可选参，
        全部缺省 = 现状行为（全库既有调用点零波及，向后兼容）：
          temperature  缺省 None → 全局 LLM_TEMPERATURE（1.1）；核查器传 0.0
          model        缺省 None → 全局 LLM_MODEL；核查器传 LLM_CHECKER_MODEL
          max_tokens   缺省 None → 全局 LLM_MAX_TOKENS；核查器传小帽控延迟
          allow_empty  缺省 False → 空响应防御照旧；核查器传 True 豁免
                       （输出协议「无冲突=输出空」与空流不可区分，均按放行）
        reasoning_effort
          缺省 None → 不传（deepseek-chat 别名路径零波及）；可选 low/high/max。
          思考文本经 self.reasoning_text 取回（读面·不进屏面）。
        tool_choice
           缺省 None → 不传（旧调用请求体零变化）；显式传入则原样透传给
           OpenAI 兼容接口。强制工具义务由模块/网关声明、game_loop 仅在主工具
           循环首个模型调用取用一次；接口不支持（如部分 thinking 模式）时按
           既有 LLMError 错误路径上抛，不静默降级、不改写状态。
        """
        self.collected_tool_calls: list[dict] = []
        self.assistant_text: str = ""
        # V4 Pro 思考文本累积（每次调用重置——与 collected_tool_calls
        # /assistant_text 同生命周期；工具循环多跳时每跳各采各的）
        self.reasoning_text: str = ""

        if mock_enabled():
            async for ev in self._mock_backend(self, messages):
                yield ev
            return

        for attempt in range(LLM_MAX_RETRIES + 1):
            _attempt_start = len(self.assistant_text)   # 本次尝试起点（失败回滚锚）
            try:
                if attempt:
                    # 输出层物理修复：
                    # 重试前置信号——上次尝试已流出的截断残词/草稿由消费方整段作废
                    #（屏面清空 + 档案回滚），新尝试从新状态全新生成。物理上禁止
                    # 「残词拼接」与「草稿+定稿」同屏（两次尝试的 delta 永不首尾相接）。
                    yield {"type": "stream_reset"}
                async for ev in self._real_stream(messages, tools, temperature,
                                                  model, max_tokens, allow_empty,
                                                  reasoning_effort, tool_choice):
                    yield ev
                return
            except LLMError:
                # 本次尝试的部分产物回滚：assistant_text 只保留成功尝试全文
                #（工具回填/核查器/圆谎/编剧等读方从此不再看到「残词+重试全文」拼接体）。
                self.assistant_text = self.assistant_text[:_attempt_start]
                if attempt >= LLM_MAX_RETRIES:
                    raise
                print(f"[LLM 适配层] 请求失败，自动重试（{attempt + 1}/{LLM_MAX_RETRIES}）…")
                await asyncio.sleep(1.5)

    async def _real_stream(self, messages: list[dict], tools: list[dict] | None,
                           temperature: float | None, model: str | None,
                           max_tokens: int | None, allow_empty: bool,
                           reasoning_effort: str | None = None,
                           tool_choice: str | dict | None = None) -> AsyncGenerator[dict, None]:
        _seg_start = len(self.assistant_text)   # 本段起点（重试/工具循环多段各采各的，不重复计）
        # reasoning_effort 透传（V4 Pro 思考强度
        # low/high/max）；None 不传——别名路径请求体逐字节现状
        _extra: dict = {}
        if reasoning_effort:
            _extra["reasoning_effort"] = reasoning_effort
        # tool_choice 缺省不传（旧调用请求体逐字节不变）；显式强制原样透传。
        if tool_choice is not None:
            _extra["tool_choice"] = tool_choice
        # ★ 计量开关：让流式回传 usage（默认关，零波及）
        if counting():
            _extra["stream_options"] = {"include_usage": True}
        try:
            _client = self._client
            stream = await _client.chat.completions.create(
                model=model or LLM_MODEL,
                messages=messages,
                tools=tools or None,
                stream=True,
                temperature=LLM_TEMPERATURE if temperature is None else temperature,
                max_tokens=max_tokens if max_tokens is not None else LLM_MAX_TOKENS,
                **_extra,
            )
        except Exception as e:
            print(f"[LLM 适配层] 真实请求失败 -> {type(e).__name__}: {e}")  # 排障线索，仅在服务黑窗口显示
            raise LLMError(f"LLM 请求失败: {e}",
                           user_hint=self._hints["request_failed"])

        # ---- 增量累积（OpenAI 流式工具调用协议：按 index 拼接 function.name/arguments）----
        acc_tools: dict[int, dict] = {}
        _finish: str | None = None   # 终止原因（stop 以外的正常出口 = 截断态）
        try:
            async for chunk in stream:
                # ★ 计量：usage 在 choices=[] 的空 chunk 里，先收再 continue
                if counting():
                    _uc = getattr(chunk, "usage", None)
                    if _uc is not None:
                        TOKEN_USAGE["calls"] += 1
                        TOKEN_USAGE["in"] += int(getattr(_uc, "prompt_tokens", 0) or 0)
                        TOKEN_USAGE["out"] += int(getattr(_uc, "completion_tokens", 0) or 0)
                        TOKEN_USAGE["total"] += int(getattr(_uc, "total_tokens", 0) or 0)
                        TOKEN_USAGE["cache_hit"] += int(
                            getattr(_uc, "prompt_cache_hit_tokens", 0) or 0)
                        _cd = getattr(_uc, "completion_tokens_details", None)
                        if _cd is not None:
                            TOKEN_USAGE["reasoning"] += int(
                                getattr(_cd, "reasoning_tokens", 0) or 0)
                if not chunk.choices:
                    continue
                # 结束原因已见 → 后续 chunk 只可能是 usage/空 choices，
                # 不再产 delta。不能在这里 break：usage 终块在结束原因块之后才到，
                # 提前终止迭代会让计量分支永远执行不到（计数恒为 0）。
                if _finish is not None:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                if delta and delta.content:
                    self.assistant_text += delta.content
                    yield {"type": "delta", "text": delta.content}
                # V4 Pro 思考增量累积——读面。
                # 不发事件（思考文本不进玩家屏面），只存储供工具轮回传
                # （game_loop assistant_msg·防 400）与批跑思考数据带消费。
                # 别名（flash 底座）无 reasoning_content delta → 恒空 → 零波及。
                if delta and getattr(delta, "reasoning_content", None):
                    self.reasoning_text += delta.reasoning_content
                if delta and getattr(delta, "tool_calls", None):
                    for tc in delta.tool_calls:
                        slot = acc_tools.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                        if getattr(tc, "id", None):
                            slot["id"] = tc.id
                        if tc.function and getattr(tc.function, "name", None):
                            slot["name"] += tc.function.name
                        if tc.function and getattr(tc.function, "arguments", None):
                            slot["arguments"] += tc.function.arguments
                if choice.finish_reason:
                    if choice.finish_reason == "tool_calls":
                        self.collected_tool_calls = [
                            {"id": v["id"] or f"call_{i}", "name": v["name"], "arguments": v["arguments"]}
                            for i, v in sorted(acc_tools.items())
                        ]
                        for _h in self._sample_hooks:               # 采样：工具轮前奏段（策略归实例）
                            _h(self.assistant_text[_seg_start:])
                        yield {"type": "finish_tool_calls"}
                        return
                    # 非 tool_calls 不立刻 break。记录终止原因后继续
                    # 读流到自然结束（后续 chunk 仅 usage/空 choices）；finish_stop
                    # 仍由循环结束后统一发出，保证恰一次、顺序不变。
                    if _finish is None:
                        _finish = choice.finish_reason
                    continue
        except LLMError:
            raise
        except Exception as e:
            print(f"[LLM 适配层] 流中断 -> {type(e).__name__}: {e}")  # 排障线索，仅在服务黑窗口显示
            raise LLMError(f"LLM 流中断: {e}", user_hint=self._hints["stream_broken"])
        finally:
            # ══════════════════════════════════════════════════════════
            # 文件描述符泄漏防护：
            # ----------------------------------------------------------
            # 问题：每轮泄漏少量句柄，长期运行后耗尽句柄并崩，
            # 观测失败并波及 SSL 证书加载。
            #
            # 根因：`stream` 创建后从未关闭。
            #   消费方会在 `async for ev in stream_gen`
            #   里 **break** 提前跳出 —— 触发 GeneratorExit，而本函数的
            #   `async for chunk in stream` 也随之被中断，httpx 的底层连接
            #   既不归还连接池、也不显式 aclose()，于是：
            #     · 立刻表现为 "aclose(): asynchronous generator is already running"
            #     · 长期表现为句柄累积 → 耗尽 → 崩溃
            #
            # 做法：finally 里无条件关闭。任何出口（正常结束 / break / 异常）
            # 都会走到这里。关闭失败只吞掉，绝不影响主流程。
            # ══════════════════════════════════════════════════════════
            # 开关打开 = 跳过关闭，而不是 finally 内 return。
            # finally 里的 return 会丢弃正在传播的异常（流中断被吞成自然结束，
            # 半截残词按正常文本入档）——跳过关闭时异常仍须向上抛。
            #
            # 关闭顺序（2026-12-11 修）：
            #   ① 异步流优先 aclose（httpx/httpx2 的异步流关闭口），
            #      没有 aclose 才退回 close；两者都兼容「同步返回 / 协程」。
            #   ② 再关消费端迭代器：openai 的 AsyncStream 在 [DONE] / 提前 return
            #      只 break、不关内层生成器，httpx2 的 PoolByteStream.__aiter__
            #      会悬到事件循环退出，被 asyncio 统一 athrow →
            #      ``generator didn't stop after athrow()``（真机 stderr 噪声）。
            #   ③ 连续让出事件循环，使上面逐层触发的 asyncgen 收尾任务
            #      在循环存活时跑完（否则又会拖到退出阶段）。
            _no_close = str(os.environ.get("LLM_NO_STREAM_CLOSE", "0")).strip() in ("1", "true")
            if not _no_close:
                try:
                    _close = getattr(stream, "aclose", None) or getattr(stream, "close", None)
                    if _close is not None:
                        _r = _close()
                        if hasattr(_r, "__await__"):
                            await _r
                    _iter = getattr(stream, "_iterator", None)
                    _aclose_iter = getattr(_iter, "aclose", None)
                    if _aclose_iter is not None:
                        _r = _aclose_iter()
                        if hasattr(_r, "__await__"):
                            await _r
                    for _ in range(16):
                        await asyncio.sleep(0)
                except Exception:
                    pass
        # 空响应防御：部分兼容服务在模型冷启动/限流时会返回空流，
        # 此处视为失败交由上层自动重试，避免"KP 沉默一整轮"的情况。
        # allow_empty=True 豁免（核查器：输出协议「无冲突=输出空」是合法
        # 第一形态，空流按正常结束返回，由调用方按协议解析放行——宁可漏不可误）。
        if not allow_empty and not self.assistant_text and not self.collected_tool_calls:
            raise LLMError("LLM 返回空响应（可能为服务端冷启动或限流）",
                           user_hint=self._hints["empty_response"])
        for _h in self._sample_hooks:                   # 采样：正常收尾段（策略归实例）
            _h(self.assistant_text[_seg_start:])
        # 输出层物理修复：截断不再伪装正常结束。
        # 终止原因非 stop（length/content_filter）或流耗尽无终止原因 = 截断态：文本尾部
        # 为不可信残词，消费方（回合编排器段级缓冲）必须丢弃尾部脏数据并句界裁齐，
        # 下次生成从新状态全新开始——残词不入档，杜绝下轮「油+墨上」式拼接。
        if _finish != "stop":
            print(f"[LLM 适配层] 流式截断（finish_reason={_finish!r}），已上报截断态", flush=True)
            yield {"type": "finish_truncated"}
            return
        yield {"type": "finish_stop"}

    # ======================================================
    # 通用文本 emitter（Mock 剧本产出器：切块 delta + finish_stop；核心机制留核心，
    # 剧本归实例后经 client.emit(text) 调用）
    # ======================================================
    async def emit(self, text: str) -> None:
        for i in range(0, len(text), 12):
            yield_text = text[i:i + 12]
            self.assistant_text += yield_text
            yield {"type": "delta", "text": yield_text}
            await asyncio.sleep(0.005)
        yield {"type": "finish_stop"}
