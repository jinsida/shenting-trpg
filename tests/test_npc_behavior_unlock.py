# -*- coding: utf-8 -*-
"""npc_behavior 首触发自锁修复测试。

1. 默认（`NPC_BEHAVIOR_UNLOCK=1`）：store 空仍注入 NPC 后台动态提示；
2. 显式 `NPC_BEHAVIOR_UNLOCK=0`：保留旧顺序（store 空不提示；store 非空时
   后台速览先、常驻提示后）；
3. 不改变模块状态写入 / 工具 / schema：writes 声明、注册工具与参数 schema 逐字
   锁定，on_player_input 不写状态。

依据宪法：开关法（显式 0 可回退旧行为）、AI-程序通信墙（只经模块原语注入）。
"""
from __future__ import annotations

import copy
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
from coc.npc_behavior import NpcBehavior  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402

HINT = "NPC 视角外的状态变化/离场，在叙事中自然写清即可（后台会记录）。"
TOOL_NAME = "gen__update_npc_state"
TOOL_DESCRIPTION = (
    "申报玩家视角外的 NPC 背景动态（关系变化/传闻/暗中行动）。"
    "npc_id 用已登记实体的 ID。"
)
TOOL_PARAMETERS = {
    "type": "object",
    "required": ["npc_id"],
    "properties": {
        "npc_id": {"type": "string", "description": "NPC 实体 ID（如 npc_1）"},
        "relation_note": {"type": "string", "description": "对玩家关系的当前状态（≤30字）"},
        "history_note": {"type": "string", "description": "视角外发生的事件（≤40字，高粒度才记录）"},
        "rumor": {"type": "string", "description": "与该 NPC 相关的传闻（≤40字）"},
    },
}


class _RecordingBus(ModuleBus):
    """记录注入顺序的总线（add_constraint 走真实总线路径）。"""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple] = []

    def add_constraint(self, source, priority, kind, content, session_id=None) -> None:
        self.events.append(("hidden", source, priority, kind, content))
        super().add_constraint(source, priority, kind, content, session_id=session_id)


class _RecordingGateway:
    """最小网关：只收 register_tool / set_tool_write_mode。"""

    def __init__(self, events: list) -> None:
        self.events = events
        self.tools: dict[str, dict] = {}
        self.write_modes: dict[str, str] = {}

    def register_tool(self, name, description, parameters, handler, source="module") -> None:
        self.tools[name] = {
            "description": description,
            "parameters": copy.deepcopy(parameters),
            "source": source,
            "handler": handler,
        }

    def set_tool_write_mode(self, name, mode) -> None:
        self.write_modes[name] = mode


class _RecordingAssembler:
    """最小组装器：只收 inject（场景层注入）。"""

    def __init__(self, events: list) -> None:
        self.events = events
        self.injections: list[dict] = []

    def inject(self, layer, content, priority=5, source="program", round_no=0) -> None:
        self.events.append(("context", layer, priority, content))
        self.injections.append({
            "layer": layer, "content": content, "priority": priority,
            "source": source, "round_no": round_no,
        })


def _make_ctx():
    state = StateStore()
    bus = _RecordingBus()
    gateway = _RecordingGateway(bus.events)
    assembler = _RecordingAssembler(bus.events)
    ai = AIPrimitives(bus, gateway, assembler, "npc_behavior")
    ctx = ModuleContext(state, ai, bus, "npc-unlock-test", 0)
    mod = NpcBehavior()
    mod.on_register(ctx)
    return mod, ctx, bus, gateway, assembler


def _hidden_events(events: list) -> list:
    return [e for e in events if e[0] == "hidden"]


def _seed_store(ctx: ModuleContext) -> None:
    eid = ctx.state.create_entity("npc", {"core": {"name": "老王"}})
    ctx.state.set_data(
        "npc_bg", "store",
        {eid: {
            "interaction_count": 1, "history": [], "rumors": ["码头见闻"],
            "relation": "友好", "last_seen_round": 0, "granularity": "高",
        }},
        source="npc_behavior",
    )


def test_default_config_is_unlocked() -> None:
    assert config.NPC_BEHAVIOR_UNLOCK == 1, (
        "NPC_BEHAVIOR_UNLOCK 缺省应为 1（解锁首触发自锁），实际 %r"
        % (config.NPC_BEHAVIOR_UNLOCK,)
    )


def test_default_empty_store_still_injects_hint() -> None:
    """默认：store 空时仍注入 NPC 后台动态提示，且不写状态。"""
    mod, ctx, bus, _gateway, assembler = _make_ctx()
    before = ctx.state.snapshot()
    mod.on_player_input(ctx, "玩家看了看四周。")

    hidden = _hidden_events(bus.events)
    assert len(hidden) == 1, hidden
    _, source, priority, kind, content = hidden[0]
    assert source == "npc_behavior"
    assert priority == 4
    assert kind == "hidden"
    assert content == HINT
    # store 为空：后台速览不注入
    assert assembler.injections == []
    # 首触发提示只读状态，不产生任何状态写入
    assert ctx.state.snapshot() == before


def test_explicit_zero_empty_store_keeps_old_early_return() -> None:
    """显式 0：store 空时逐字走旧顺序（早退，不提示，不写状态）。"""
    original = config.NPC_BEHAVIOR_UNLOCK
    try:
        config.NPC_BEHAVIOR_UNLOCK = 0
        mod, ctx, bus, _gateway, assembler = _make_ctx()
        before = ctx.state.snapshot()
        mod.on_player_input(ctx, "玩家看了看四周。")

        assert _hidden_events(bus.events) == []
        assert assembler.injections == []
        assert ctx.state.snapshot() == before
    finally:
        config.NPC_BEHAVIOR_UNLOCK = original


def test_order_with_store_default_hint_before_scene() -> None:
    """默认 1：先常驻提示（早退之前），再 store 后台速览（早退之后）。"""
    mod, ctx, bus, _gateway, _assembler = _make_ctx()
    _seed_store(ctx)
    mod.on_player_input(ctx, "玩家看了看四周。")

    kinds = [e[0] for e in bus.events]
    assert kinds == ["hidden", "context"], bus.events
    assert bus.events[0][4] == HINT
    assert bus.events[1][1] == "scene"
    assert bus.events[1][2] == 3
    assert "【NPC 后台速览】" in bus.events[1][3]
    assert "老王" in bus.events[1][3]


def test_order_with_store_explicit_zero_keeps_old_order() -> None:
    """显式 0：store 非空时旧顺序 = 后台速览 → 常驻提示。"""
    original = config.NPC_BEHAVIOR_UNLOCK
    try:
        config.NPC_BEHAVIOR_UNLOCK = 0
        mod, ctx, bus, _gateway, _assembler = _make_ctx()
        _seed_store(ctx)
        mod.on_player_input(ctx, "玩家看了看四周。")

        kinds = [e[0] for e in bus.events]
        assert kinds == ["context", "hidden"], bus.events
        assert bus.events[0][1] == "scene"
        assert "【NPC 后台速览】" in bus.events[0][3]
        assert bus.events[1][4] == HINT
    finally:
        config.NPC_BEHAVIOR_UNLOCK = original


def test_writes_and_tool_schema_unchanged() -> None:
    """开关默认变化不改模块状态写入声明 / 工具注册 / 参数 schema。"""
    assert NpcBehavior.reads == {"npc_bg", "entity", "tag"}
    assert NpcBehavior.writes == {"npc_bg", "world_foundation", "event_log"}
    assert NpcBehavior.execution_order == 58
    assert NpcBehavior.priority == 4

    _mod, ctx, _bus, gateway, _assembler = _make_ctx()
    assert "npc_bg" in ctx.state.list_types()
    assert set(gateway.tools) == {TOOL_NAME}
    tool = gateway.tools[TOOL_NAME]
    assert tool["description"] == TOOL_DESCRIPTION
    assert tool["parameters"] == TOOL_PARAMETERS
    assert tool["source"] == "module"
    assert gateway.write_modes == {TOOL_NAME: "proposal"}


def main() -> int:
    tests = [
        test_default_config_is_unlocked,
        test_default_empty_store_still_injects_hint,
        test_explicit_zero_empty_store_keeps_old_early_return,
        test_order_with_store_default_hint_before_scene,
        test_order_with_store_explicit_zero_keeps_old_order,
        test_writes_and_tool_schema_unchanged,
    ]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print("ALL PASS (%d)" % len(tests))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
