# -*- coding: utf-8 -*-
"""工具义务/强制调用层验收
====================================================

设计：``docs/TOOL-TWO-PHASE.md``（工具义务/强制调用层）

覆盖
----
O01 ToolGateway.require_tool：只允许已注册工具；一次性取用；轮末/换轮清空；
O02 未注册拒绝（ToolValidationError 原文）；重复义务冲突不静默覆盖；
O03 AIPrimitives.require_tool 委托网关（通信墙）；
O04 LLMClient.stream_chat 缺省不传 tool_choice（旧请求体零变化）；
O05 LLMClient 显式 tool_choice 原样透传；
O06 LLMClient 强制接口报错：抛 LLMError、保留失败原文、不静默降级重发；
O07 time_flow：玩家明确问年份/哪年/季节 → require gen__note_time_context；
    非问句不触发；工具未注册 → 拒绝（不静默忽略）；
O08 game_loop._main_stream：主工具循环首个模型调用一次性取用 tool_choice；
    无义务/非首跳 → 旧调用（不传 tool_choice）；错误不吞、不改状态；
O09 目标树卫生：本测试不产生 logs/saves/pyc。

运行：``python -X utf8 -B tests/test_tool_obligation.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只声明/取用客观义务，不替 AI 作答、不直接写状态；
· 开关法：无义务时不传 tool_choice，旧调用请求体零变化；
· AI 判断权保留：强制只约束「调用哪个工具」，不约束工具内容/叙事；
· 盲 AI：不改工具 schema/提示词，不把义务机制暴露给 AI；
· 有序度：接口不支持强制时按既有 LLMError 错误路径上抛，不静默丢弃强制。
"""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine import llm_client as llm_mod  # noqa: E402
from engine.errors import LLMError, ToolValidationError  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from modules.base_module import AIPrimitives  # noqa: E402
from coc.time_flow import TimeFlow  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__note_time_context"
TOOL_CHOICE = {"type": "function", "function": {"name": TOOL_NAME}}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def gateway_with_tool(name: str = TOOL_NAME) -> ToolGateway:
    gateway = ToolGateway()
    gateway.register_tool(
        name, "测试占位工具（不写状态）",
        {"type": "object", "properties": {}},
        lambda _args: {"ok": True}, source="trunk")
    return gateway


class FakeBus:
    round_no = 1
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []
        self.constraints: list[dict] = []

    def is_enabled(self, _module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **kwargs) -> None:
        self.constraints.append(dict(kwargs))


def _chunk(content=None, finish_reason=None):
    delta = SimpleNamespace(content=content, reasoning_content=None, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)],
        usage=None)


class FakeCompletions:
    """记录真实请求 kwargs 的 create；可配置为抛错（模拟 thinking 不支持强制）。"""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.error = error

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error

        async def _stream():
            yield _chunk(content="ok")
            yield _chunk(finish_reason="stop")
        return _stream()


def fake_client(completions: FakeCompletions) -> LLMClient:
    client = LLMClient.__new__(LLMClient)
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    client._mock_backend = None
    client._hints = dict(llm_mod._NEUTRAL_HINTS)
    client._sample_hooks = ()
    return client


@contextmanager
def llm_env(retries: int = 1):
    """强制真实路径（不经 mock），并固定重试次数/关闭计量。"""
    old_mock = llm_mod.mock_enabled
    old_retries = llm_mod.LLM_MAX_RETRIES
    old_count = os.environ.get("LLM_COUNT_USAGE")
    llm_mod.mock_enabled = lambda: False
    llm_mod.LLM_MAX_RETRIES = retries
    os.environ["LLM_COUNT_USAGE"] = "0"
    try:
        yield
    finally:
        llm_mod.mock_enabled = old_mock
        llm_mod.LLM_MAX_RETRIES = old_retries
        if old_count is None:
            os.environ.pop("LLM_COUNT_USAGE", None)
        else:
            os.environ["LLM_COUNT_USAGE"] = old_count


async def _drain(gen):
    return [ev async for ev in gen]


def _expect_raise(fn, exc_type):
    try:
        fn()
    except exc_type as exc:
        return exc
    except Exception as exc:  # noqa: BLE001
        return exc
    return None


def test_gateway_obligation() -> None:
    print("-- O01/O02 网关工具义务：注册校验 / 一次性 / 轮末清空 / 拒绝 --")
    g = gateway_with_tool()
    check("O01 初始无工具义务", g.required_tool() is None)
    g.require_tool(TOOL_NAME)
    check("O01 已注册工具可声明义务", g.required_tool() == TOOL_NAME)
    check("O01 一次性取用返回工具名", g.take_required_tool() == TOOL_NAME)
    check("O01 取用后立即清空（二次为 None）", g.take_required_tool() is None)
    g.require_tool(TOOL_NAME)
    g.require_tool(TOOL_NAME)
    check("O02 重复声明同一工具幂等", g.required_tool() == TOOL_NAME)
    g.take_required_tool()

    exc = _expect_raise(lambda: g.require_tool("gen__not_registered"),
                        ToolValidationError)
    check("O02 未注册工具被拒绝（ToolValidationError）",
          isinstance(exc, ToolValidationError),
          f"实际={type(exc).__name__ if exc else None}")
    check("O02 未注册拒绝原文",
          isinstance(exc, ToolValidationError)
          and str(exc) == "工具 'gen__not_registered' 未注册，不能声明工具义务",
          str(exc))
    check("O02 未注册拒绝后无义务残留", g.required_tool() is None)

    g2 = gateway_with_tool("gen__other_tool")
    g.require_tool(TOOL_NAME)
    exc2 = _expect_raise(lambda: g2.require_tool(TOOL_NAME),
                         ToolValidationError)
    # g2 无 TOOL_NAME，未注册先拒绝；再用含两工具的网关验证冲突不覆盖。
    check("O02 另一网关未注册仍拒绝", isinstance(exc2, ToolValidationError),
          str(exc2))
    g.register_tool("gen__other_tool", "占位2", {"type": "object", "properties": {}},
                    lambda _a: {"ok": True}, source="trunk")
    exc3 = _expect_raise(lambda: g.require_tool("gen__other_tool"),
                         ToolValidationError)
    check("O02 同一轮第二个不同义务被拒绝（不静默覆盖）",
          isinstance(exc3, ToolValidationError),
          str(exc3))
    check("O02 冲突拒绝后原义务保留", g.required_tool() == TOOL_NAME,
          str(g.required_tool()))
    g.take_required_tool()

    g.require_tool(TOOL_NAME)
    g.begin_round(session_id="s1", round_no=1)
    check("O01 begin_round 清空轮前残留义务", g.required_tool() is None)
    g.require_tool(TOOL_NAME)
    g.close_round(session_id="s1", round_no=1)
    check("O01 close_round 清空未取用义务", g.required_tool() is None)

    # 只读窥视不消费；取用一次后清空
    g.require_tool(TOOL_NAME)
    check("O01 required_tool 只读不消费", g.required_tool() == TOOL_NAME
          and g.take_required_tool() == TOOL_NAME)


def test_ai_primitives_delegation() -> None:
    print("-- O03 AIPrimitives.require_tool 委托网关 --")
    g = gateway_with_tool()
    ai = AIPrimitives(FakeBus(), g, None, "time_flow")
    ai.require_tool(TOOL_NAME)
    check("O03 原语委托后网关记录义务", g.required_tool() == TOOL_NAME)
    check("O03 取用仍一次性", g.take_required_tool() == TOOL_NAME
          and g.required_tool() is None)
    exc = _expect_raise(lambda: ai.require_tool("gen__missing"),
                        ToolValidationError)
    check("O03 原语不吞未注册拒绝", isinstance(exc, ToolValidationError),
          str(exc))


def test_llm_client_tool_choice() -> None:
    print("-- O04/O05/O06 LLMClient tool_choice 透传 / 缺省 / 错误路径 --")
    messages = [{"role": "user", "content": "现在是什么年份？"}]
    tools = [{"type": "function",
              "function": {"name": TOOL_NAME, "description": "d",
                           "parameters": {"type": "object", "properties": {}}}}]

    fake = FakeCompletions()
    with llm_env(retries=2):
        client = fake_client(fake)
        evs = asyncio.run(_drain(client.stream_chat(messages, tools)))
    check("O04 缺省调用未传 tool_choice",
          len(fake.calls) == 1 and "tool_choice" not in fake.calls[0],
          str(fake.calls[:1]))
    check("O04 缺省调用未多加其他字段",
          "reasoning_effort" not in fake.calls[0], str(fake.calls[:1]))
    check("O04 缺省调用正常收尾",
          bool(evs) and evs[-1].get("type") == "finish_stop", str(evs[-2:]))

    fake2 = FakeCompletions()
    with llm_env(retries=2):
        client2 = fake_client(fake2)
        asyncio.run(_drain(client2.stream_chat(
            messages, tools, tool_choice=TOOL_CHOICE)))
    check("O05 显式 tool_choice 原样透传",
          len(fake2.calls) == 1
          and fake2.calls[0].get("tool_choice") == TOOL_CHOICE,
          str(fake2.calls[:1]))

    err_text = "thinking mode does not support tool_choice"
    fake3 = FakeCompletions(error=RuntimeError(err_text))
    with llm_env(retries=0):
        client3 = fake_client(fake3)
        caught = None
        try:
            asyncio.run(_drain(client3.stream_chat(
                messages, tools, tool_choice=TOOL_CHOICE)))
        except LLMError as exc:
            caught = exc
        except Exception as exc:  # noqa: BLE001
            caught = exc
    check("O06 接口报错抛 LLMError（不吞错）",
          isinstance(caught, LLMError),
          f"实际={type(caught).__name__ if caught else None}: {caught}")
    check("O06 失败原文保留在异常消息中",
          isinstance(caught, LLMError) and err_text in str(caught),
          str(caught))
    check("O06 未静默降级重发（仅一次请求且仍带强制）",
          len(fake3.calls) == 1
          and fake3.calls[0].get("tool_choice") == TOOL_CHOICE,
          str(fake3.calls))


def test_time_flow_trigger() -> None:
    print("-- O07 time_flow：问年份/哪年/季节注入叙事要求（不再 require_tool）--")
    for text in ("现在是什么年份？", "现在是哪一年？", "这是哪年？",
                 "现在是几几年？", "现在是什么季节？", "现在是哪个季节？",
                 "季节是什么？"):
        g = gateway_with_tool()
        bus = FakeBus()
        ai = AIPrimitives(bus, g, None, "time_flow")
        ctx = SimpleNamespace(ai=ai, bus=bus)
        TimeFlow().on_player_input(ctx, text)
        check(f"O07 问句注入叙事要求且无工具义务：{text}",
              g.required_tool() is None
              and any("【时间上下文】" in c.get("content", "")
                      for c in bus.constraints),
              str(bus.constraints))

    for text in ("我推开门走进房间。", "我喜欢这个季节。",
                 "我去年去过那里。", "今天天气不错。"):
        g = gateway_with_tool()
        bus = FakeBus()
        ai = AIPrimitives(bus, g, None, "time_flow")
        ctx = SimpleNamespace(ai=ai, bus=bus)
        TimeFlow().on_player_input(ctx, text)
        check(f"O07 非问句不注入且无义务：{text}",
              g.required_tool() is None and not bus.constraints,
              str(bus.constraints))

    # Phase7：gen__note_time_context 已退出 KP 调用面；即便旧工具未注册，
    # 问句轮仍只注入叙事要求，不声明义务、不抛错。
    g_missing = ToolGateway()
    bus_missing = FakeBus()
    ai_missing = AIPrimitives(bus_missing, g_missing, None, "time_flow")
    ctx_missing = SimpleNamespace(ai=ai_missing, bus=bus_missing)
    exc = _expect_raise(
        lambda: TimeFlow().on_player_input(ctx_missing, "现在是什么年份？"),
        ToolValidationError)
    check("O07 旧工具未注册也不阻断叙事要求注入",
          exc is None
          and g_missing.required_tool() is None
          and any("【时间上下文】" in c.get("content", "")
                  for c in bus_missing.constraints),
          f"exc={exc} cons={bus_missing.constraints}")


class FakeLLM:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple] = []
        self.error = error

    def stream_chat(self, messages, tools, **kwargs):
        self.calls.append((messages, tools, dict(kwargs)))
        error = self.error

        async def _gen():
            if error is not None:
                raise error
            yield {"type": "finish_stop"}
        return _gen()


def test_game_loop_first_call() -> None:
    print("-- O08 game_loop 主工具循环首个调用取用 tool_choice --")
    messages = [{"role": "user", "content": "现在是什么年份？"}]
    tools = [{"type": "function",
              "function": {"name": TOOL_NAME, "description": "d",
                           "parameters": {"type": "object", "properties": {}}}}]

    g = gateway_with_tool()
    llm = FakeLLM()
    holder = SimpleNamespace(gateway=g, llm=llm)

    g.require_tool(TOOL_NAME)
    gen = Engine._main_stream(holder, messages, tools, first_hop=True)
    asyncio.run(_drain(gen))
    check("O08 首跳有义务 → 传 tool_choice",
          len(llm.calls) == 1
          and llm.calls[0][2].get("tool_choice") == TOOL_CHOICE,
          str(llm.calls[:1]))
    check("O08 首跳取用后义务清空",
          g.required_tool() is None and g.take_required_tool() is None)
    gen2 = Engine._main_stream(holder, messages, tools, first_hop=True)
    asyncio.run(_drain(gen2))
    check("O08 第二跳无义务 → 旧调用不传 tool_choice",
          len(llm.calls) == 2 and "tool_choice" not in llm.calls[1][2],
          str(llm.calls[1:2]))

    g.require_tool(TOOL_NAME)
    gen3 = Engine._main_stream(holder, messages, tools, first_hop=False)
    asyncio.run(_drain(gen3))
    check("O08 非首跳不取用也不传 tool_choice",
          len(llm.calls) == 3 and "tool_choice" not in llm.calls[2][2]
          and g.required_tool() == TOOL_NAME,
          f"call={llm.calls[-1][2] if llm.calls else None} "
          f"required={g.required_tool()}")
    g.take_required_tool()

    g2 = gateway_with_tool()
    llm2 = FakeLLM()
    holder2 = SimpleNamespace(gateway=g2, llm=llm2)
    gen4 = Engine._main_stream(holder2, messages, tools, first_hop=True)
    asyncio.run(_drain(gen4))
    check("O08 无义务首跳 → 逐字旧调用（无 tool_choice、kw 为空）",
          len(llm2.calls) == 1
          and llm2.calls[0][0] is messages and llm2.calls[0][1] is tools
          and llm2.calls[0][2] == {},
          str(llm2.calls[:1]))

    # 错误路径：强制接口报错不被吞、不静默改状态、不降级重发。
    g3 = gateway_with_tool()
    err = LLMError("LLM 请求失败: thinking mode does not support tool_choice",
                   user_hint="请求失败，请重试。")
    llm3 = FakeLLM(error=err)
    holder3 = SimpleNamespace(gateway=g3, llm=llm3,
                              state={"sentinel": "unchanged"})
    g3.require_tool(TOOL_NAME)
    caught = None
    try:
        asyncio.run(_drain(Engine._main_stream(
            holder3, messages, tools, first_hop=True)))
    except LLMError as exc:
        caught = exc
    except Exception as exc:  # noqa: BLE001
        caught = exc
    check("O08 强制调用报错上抛 LLMError（不吞）",
          isinstance(caught, LLMError) and caught is err, str(caught))
    check("O08 失败原文保留",
          isinstance(caught, LLMError)
          and "thinking mode does not support tool_choice" in str(caught),
          str(caught))
    check("O08 错误路径仅一次强制调用（不静默降级重发）",
          len(llm3.calls) == 1
          and llm3.calls[0][2].get("tool_choice") == TOOL_CHOICE,
          str(llm3.calls))
    check("O08 错误路径不改状态",
          holder3.state == {"sentinel": "unchanged"}, str(holder3.state))


def main() -> int:
    print("工具义务/强制调用层验收：")
    test_gateway_obligation()
    test_ai_primitives_delegation()
    test_llm_client_tool_choice()
    test_time_flow_trigger()
    test_game_loop_first_call()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    print(f"结果：{passed}/{len(RESULTS)} 通过")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
