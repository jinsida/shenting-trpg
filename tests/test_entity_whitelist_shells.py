# -*- coding: utf-8 -*-
"""空壳实体潮汐呈现测试。


覆盖
----
1. 空壳（active 条目恰好 1 条且 kind=identity）默认不注；
2. 用户本轮点名空壳 → 当轮注，下一轮不再注；
3. 有效实体（>1 active 条目）照旧注；
4. PC / 当前场景 / 有池卡 → 空壳也注；
5. 0 条目 / 单条非 identity / 读失败 → 按非空壳注（有序度：不隐藏存量）；
6. 保留层不写、不删：调用前后 state 快照一致。

运行：``python -X utf8 -B tests/test_entity_whitelist_shells.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只判条目数量与 kind（空壳形状），不判叙事价值；
· AI 判断权保留：白名单默认收起空壳，是否呈现仍由 AI 判断；
· 有序度：读失败/坏档按非空壳维持旧行为，不把存量实体抹掉；
· 剃刀原理：不新增表/开关，复用既有条目读与解析；
· 完成 = 物理闭环：以注入内容与 state 快照证伪「已注 / 未注 / 未写」。
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import npc_pool_store  # noqa: E402
from coc.entity_whitelist import EntityWhitelist  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class FakeAI:
    """只收集注入内容，不触碰真实 assembler/总线。"""

    def __init__(self) -> None:
        self.injected: list[tuple[str, str, int]] = []

    def inject_context(self, layer: str, content: str, priority: int = 0) -> None:
        self.injected.append((layer, content, priority))


class Ctx:
    def __init__(self, state) -> None:
        self.state = state
        self.ai = FakeAI()


def _state() -> StateStore:
    state = StateStore()
    entity_model.ensure_types(state)   # 预注册，快照对比不被首次注册干扰
    return state


def _entity(state: StateStore, etype: str, name: str) -> str:
    return state.create_entity(
        etype,
        {"core": {"name": name, "brief": f"{name}的简介"}},
    )


def _identity_only(state: StateStore, etype: str, name: str) -> str:
    """建一个空壳：active 条目恰好 1 条且 kind=identity。"""
    eid = _entity(state, etype, name)
    entity_model.add_entry(
        state, eid, "identity", f"{name}的身份说明", source="test")
    return eid


def _inject(state: StateStore, text: str = "") -> str:
    ctx = Ctx(state)
    EntityWhitelist().on_player_input(ctx, text)
    return "\n".join(content for _layer, content, _prio in ctx.ai.injected)


def _test_shell_default_not_injected() -> None:
    state = _state()
    eid = _identity_only(state, "npc", "无名旅人")
    out = _inject(state, "我四处看看。")
    check("空壳默认不注", eid not in out and "无名旅人" not in out,
          "shell_id=" + eid)


def _test_shell_named_this_round_only() -> None:
    state = _state()
    eid = _identity_only(state, "npc", "林默")
    named = _inject(state, "我去问问林默。")
    check("用户点名空壳当轮注", eid in named, "shell_id=" + eid)
    plain = _inject(state, "我继续赶路。")
    check("点名只当轮不持久升格", eid not in plain, "下一轮未点名")


def _test_effective_entity_injected() -> None:
    state = _state()
    eid = _identity_only(state, "npc", "守夜人")
    entity_model.add_entry(
        state, eid, "event", "守夜人昨夜在钟楼值守", source="test")
    out = _inject(state, "我四处看看。")
    check("有效实体(>1 active 条目)注", eid in out, "active=2")


def _test_pc_scene_card_injected() -> None:
    # PC：空壳也注
    state = _state()
    pc = _identity_only(state, "pc", "调查员")
    out = _inject(state, "我四处看看。")
    check("PC 空壳也注", pc in out, "pc_id=" + pc)

    # 当前场景：空壳 place 也注
    state = _state()
    place = _identity_only(state, "place", "旧钟楼")
    entity_scan.set_scene_active(state, place, 1)
    out = _inject(state, "我四处看看。")
    check("当前场景空壳也注", place in out, "scene_id=" + place)

    # 有池卡：空壳 NPC 绑卡后也注（未绑定 state 走内存池，不落文件）
    state = _state()
    npc = _identity_only(state, "npc", "卡尔")
    npc_pool_store.put(
        state,
        {"card_id": "card_test_01", "status": "bound",
         "bound_entity_id": npc},
    )
    state.set_entity_field(npc, "pool_card_id", "card_test_01", source="test")
    out = _inject(state, "我四处看看。")
    check("有池卡空壳也注", npc in out, "card=card_test_01")


def _test_non_shell_fallbacks() -> None:
    # 0 条目 → 按非空壳注
    state = _state()
    eid = _entity(state, "npc", "空白档案")
    out = _inject(state, "我四处看看。")
    check("0条目按非空壳注", eid in out, "entries=0")

    # 恰好 1 条但 kind != identity → 按非空壳注
    state = _state()
    eid = _entity(state, "npc", "单条事件")
    entity_model.add_entry(
        state, eid, "event", "单条事件内容", source="test")
    out = _inject(state, "我四处看看。")
    check("单条非identity按非空壳注", eid in out, "kind=event")

    # 读失败 → 按非空壳注（有序度：读不到不隐藏）
    state = _state()
    eid = _identity_only(state, "npc", "读失败者")
    original = entity_model.list_entries

    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated read failure")

    entity_model.list_entries = boom
    try:
        out = _inject(state, "我四处看看。")
    finally:
        entity_model.list_entries = original
    check("读失败按非空壳注", eid in out, "list_entries raised")


def _test_retain_layer_untouched() -> None:
    state = _state()
    shell = _identity_only(state, "npc", "空壳甲")
    effective = _identity_only(state, "npc", "有效乙")
    entity_model.add_entry(
        state, effective, "event", "有效乙的既有事件", source="test")
    before = state.snapshot()
    _inject(state, "我去问问空壳甲。")
    after = state.snapshot()
    check("保留层不写不删(状态快照一致)", before == after,
          f"shell={shell} effective={effective}")


def main() -> int:
    _test_shell_default_not_injected()
    _test_shell_named_this_round_only()
    _test_effective_entity_injected()
    _test_pc_scene_card_injected()
    _test_non_shell_fallbacks()
    _test_retain_layer_untouched()
    failed = sum(1 for _name, ok, _detail in RESULTS if not ok)
    print(f"TOTAL={len(RESULTS)} PASSED={len(RESULTS) - failed} "
          f"FAILED={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
