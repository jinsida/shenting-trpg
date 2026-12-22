"""最小内核断言：墙 / 单写 / 拒绝 / 回滚 / helper 不冒充原语。"""
import asyncio

from bus import ModuleBus
from commit import CommitEngine, CommitRejected
from protocol import AIPrimitives, CORE_PRIMITIVES, ContextError, ModuleContext
from state_store import StateStore, StateStoreError

RESULTS = []
SCHEMA = {"type": "object", "required": ["value"], "properties": {"value": {"type": "string"}}}


def check(name, ok, detail=""):
    RESULTS.append(ok)
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else f" | {detail}"))


def build():
    state = StateStore()
    state.create_entity("pc_1", "pc", {"name": "调查员", "hp": 10, "san": 50})
    bus = ModuleBus()
    return state, bus, ModuleContext(state=state, ai=AIPrimitives(bus, "test"), bus=bus)


def raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return True
    return False


async def main():
    print("minimal kernel:")
    state, bus, ctx = build()
    ctx.ai.inject_context("state", "可见")
    check("墙：只能经 ctx.ai，不得写 control，不暴露 bus/assembler",
          raises(ContextError, ctx.ai.inject_context, "control", "越权")
          and not hasattr(ctx, "bus") and not hasattr(ctx, "assembler")
          and bus.layers["state"][0]["source"] == "test")
    state, bus, ctx = build()
    check("单写：StateStore 拒绝直接赋值", raises(TypeError, state.__setitem__, "pc_1", {}))
    state, bus, ctx = build()
    rejected = raises(StateStoreError, state.set_field, "pc_1", "hp", "重伤")
    check("拒绝：类型不符的写被拒且状态不变", rejected and state.get_field("pc_1", "hp") == 10)
    state, bus, ctx = build()
    commits = CommitEngine(state)
    draft = commits.draft([("pc_1", "hp", "重伤")])
    rejected = raises(CommitRejected, commits.commit, draft)
    commits.rollback(draft)
    check("回滚：非法 commit 被拒，rollback 后状态不变",
          rejected and draft.discarded and state.get_field("pc_1", "hp") == 10)
    state, bus, ctx = build()
    helper_none = await ctx.ai.request_ai_output("提议", SCHEMA, None)
    check("helper：不在四原语中，不建请求/约束，无 call_llm 返回 None",
          "request_ai_output" not in CORE_PRIMITIVES and helper_none is None
          and bus.constraints == [] and bus.layers["control"] == [])
    passed = sum(RESULTS)
    print(f"结果：{passed}/{len(RESULTS)} 通过")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
