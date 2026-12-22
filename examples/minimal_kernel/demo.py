"""FakeLLM 演示：LLM 提议 → 程序拒绝 → 状态不变。"""
import asyncio

from bus import ModuleBus
from commit import CommitEngine, CommitRejected
from protocol import AIPrimitives, ModuleContext
from state_store import StateStore

SCHEMA = {"type": "object", "required": ["entity", "field", "value"],
          "properties": {"entity": {"type": "string"}, "field": {"type": "string"},
                         "value": {"type": "string"}}}

class FakeLLM:
    """只负责提议；提议是否正确由程序判定。"""
    async def propose(self, prompt):
        return {"entity": "pc_1", "field": "hp", "value": "重伤"}

async def main():
    state = StateStore()
    state.create_entity("pc_1", "pc", {"name": "调查员", "hp": 10, "san": 50})
    bus = ModuleBus()
    ctx = ModuleContext(state=state, ai=AIPrimitives(bus, "demo"), bus=bus)
    commits = CommitEngine(state)
    print("[1] 初始 hp =", state.get_field("pc_1", "hp"))
    proposal = await ctx.ai.request_ai_output("提议一次状态变更", SCHEMA, call_llm=FakeLLM().propose)
    print("[2] LLM 提议 =", proposal)
    draft = commits.draft([(proposal["entity"], proposal["field"], proposal["value"])])
    try:
        commits.commit(draft)
        print("[3] 错误：非法写被接受")
    except CommitRejected as exc:
        print("[3] 程序拒绝 =", exc)
    print("[4] 结束 hp =", state.get_field("pc_1", "hp"), "（状态不变）")
    assert state.get_field("pc_1", "hp") == 10

if __name__ == "__main__":
    asyncio.run(main())
