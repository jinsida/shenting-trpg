# -*- coding: utf-8 -*-
"""wild_reversal 自注册 wildcard 状态类型。

只锁状态类型注册与开关法，不改 wildcard 数据语义 / 反转概率、不跑 50、
不打包、不碰 8000：

  · absurdity_check 禁用时，WildReversal.on_register 注册 wildcard；
    on_round_end / on_player_input 读 / 写 wildcard 不抛 StateStoreError；
  · 重复注册（自身两次 + absurdity_check 同版本）幂等，只留一条注册审计；
  · wild_reversal 不启用时无副作用（总线门禁：on_register / 每轮钩子均不执行）；
    引导期 on_register 已执行（main.py 开关法）后，禁用态每轮钩子仍零写入。

运行：``python -X utf8 -B tests/test_wild_reversal_wildcard_type.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import TUNABLE  # noqa: E402
from coc import wild_reversal  # noqa: E402
from coc.absurdity_check import AbsurdityCheck  # noqa: E402
from coc.wild_reversal import WildReversal  # noqa: E402
from engine.errors import StateStoreError  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from modules.base_module import ModuleContext  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else "  " + detail))


class StubBus:
    def __init__(self) -> None:
        self.traces: list[tuple] = []
        self.constraints: list[dict] = []

    def trace(self, *args) -> None:
        self.traces.append(args)

    def add_constraint(self, **kwargs) -> None:
        self.constraints.append(kwargs)


class StubAI:
    def __init__(self) -> None:
        self.injected: list[tuple] = []

    def inject_hidden_instruction(self, content: str, priority: int = 2) -> None:
        self.injected.append((content, priority))


def make_ctx(store: StateStore, bus=None, ai=None, round_no: int = 5):
    bus = bus or StubBus()
    ai = ai or StubAI()
    ctx = ModuleContext(store, ai, bus, session_id="test", round_no=round_no)
    return ctx, bus, ai


def wildcard_audits(store: StateStore) -> list[dict]:
    return [a for a in store.audit_tail(1000)
            if a.get("op") == "register_type" and a.get("type") == "wildcard"]


# ============================================================
# 1. absurdity_check 禁用时读 / 写 wildcard 不抛 StateStoreError
# ============================================================
def test_absurdity_disabled_registers_wildcard() -> None:
    # 复现原缺陷：未注册类型直接 set_data 会抛 StateStoreError
    raw = StateStore()
    raised = False
    try:
        raw.set_data("wildcard", "current", {})
    except StateStoreError:
        raised = True
    check("基线：未注册 wildcard 的写入会抛 StateStoreError", raised)

    store = StateStore()
    store.set_round(7)
    check("初始 store 未注册 wildcard", "wildcard" not in store.list_types())

    mod = WildReversal()
    ctx, _bus, ai = make_ctx(store, round_no=5)
    mod.on_register(ctx)  # 未注册 / 未启用 absurdity_check
    types = store.list_types()
    check("absurdity_check 禁用时 on_register 注册 wildcard",
          "wildcard" in types, repr(types.get("wildcard")))
    check("wildcard 版本 = 1",
          types.get("wildcard", {}).get("version") == 1, repr(types.get("wildcard")))

    # 读：空态不抛
    cur = store.get_data("wildcard", "current", {})
    check("读 wildcard 不抛且缺省空字典", cur == {}, repr(cur))

    # 写：on_round_end 无进展 → stall +1
    mod.on_round_end(ctx, "", [])
    check("on_round_end 写 wildcard 不抛（stall = 1）",
          store.get_data("wildcard", "current") == {"stall_rounds": 1},
          repr(store.get_data("wildcard", "current")))

    # 写：on_player_input 触发反转（确定性 random = 0）
    cfg = TUNABLE["wild_reversal"]
    store.set_data("wildcard", "current",
                   {"stall_rounds": cfg["stall_rounds"], "last_reversal_round": -99},
                   source="test")
    orig_random = wild_reversal.random.random
    wild_reversal.random.random = lambda: 0.0
    try:
        mod.on_player_input(ctx, "继续")
    finally:
        wild_reversal.random.random = orig_random
    after = store.get_data("wildcard", "current")
    check("on_player_input 写 wildcard 不抛（last_reversal_round = 当前轮）",
          after.get("last_reversal_round") == 5 and after.get("stall_rounds") == 0,
          repr(after))
    check("触发反转注入隐藏指令",
          len(ai.injected) == 1 and "野性反转" in ai.injected[0][0], repr(ai.injected))
    check("触发反转追加事件",
          any(e.get("action") == "触发反转" for e in store.get_events()),
          repr(store.get_events()))


# ============================================================
# 2. 重复注册幂等
# ============================================================
def test_repeat_registration_idempotent() -> None:
    store = StateStore()
    ctx, _bus, _ai = make_ctx(store)
    mod = WildReversal()
    mod.on_register(ctx)
    snapshot = store.list_types()
    check("首次注册后类型表含 wildcard",
          "wildcard" in snapshot, repr(snapshot.get("wildcard")))
    check("首次注册只留一条 register_type 审计",
          len(wildcard_audits(store)) == 1, repr(wildcard_audits(store)))

    # 自身重复 + 新实例重复 + absurdity_check 同版本重复
    mod.on_register(ctx)
    WildReversal().on_register(ctx)
    AbsurdityCheck().on_register(ctx)
    after_types = store.list_types()
    check("重复注册不抛且类型表不变（版本 / 描述 / 数量）",
          after_types == snapshot, repr(after_types.get("wildcard")))
    check("重复注册仍只有一条 register_type 审计（幂等）",
          len(wildcard_audits(store)) == 1, repr(wildcard_audits(store)))


# ============================================================
# 3. wild_reversal 不启用时无副作用
# ============================================================
def test_disabled_wild_reversal_no_side_effect() -> None:
    # (a) 总线开关门禁：模块未启用 → on_register / 每轮钩子都不执行
    store = StateStore()
    bus = ModuleBus()
    mod = WildReversal()
    mod.default_enabled = False
    bus.register(mod)
    ctx, _bus, ai = make_ctx(store, bus=bus, round_no=5)
    bus.run_hook("wild_reversal", "on_register", ctx)
    check("未启用：on_register 不执行，wildcard 不注册",
          "wildcard" not in store.list_types(), repr(store.list_types()))
    check("未启用：无任何注册 / 写入审计", store.audit_tail(1000) == [],
          repr(store.audit_tail(1000)))

    bus.run_hook("wild_reversal", "on_round_end", ctx, "", [])
    bus.run_hook("wild_reversal", "on_player_input", ctx, "继续")
    check("未启用：每轮钩子零写入（无 wildcard 数据）",
          store.get_data("wildcard", "current", {}) == {},
          repr(store.get_data("wildcard", "current", {})))
    check("未启用：无事件 / 无隐藏指令",
          store.get_events() == [] and ai.injected == [],
          repr((store.get_events(), ai.injected)))

    # (b) 引导期 on_register 已执行（main.py 开关法只关每轮钩子）后，禁用态仍零写入
    store2 = StateStore()
    bus2 = ModuleBus()
    mod2 = WildReversal()
    mod2.default_enabled = False
    bus2.register(mod2)
    ctx2, _bus2, ai2 = make_ctx(store2, bus=bus2, round_no=5)
    bus2.enable_module("wild_reversal")
    bus2.run_hook("wild_reversal", "on_register", ctx2)
    bus2.disable_module("wild_reversal")
    check("引导期 on_register 已注册 wildcard（main.py 开关法）",
          "wildcard" in store2.list_types(), repr(store2.list_types()))
    audits_before = len(store2.audit_tail(1000))
    events_before = store2.get_events()

    bus2.run_hook("wild_reversal", "on_round_end", ctx2, "", [])
    bus2.run_hook("wild_reversal", "on_player_input", ctx2, "继续")
    check("未启用：引导注册后每轮钩子仍零写入 / 零注入",
          store2.get_data("wildcard", "current", {}) == {}
          and store2.get_events() == events_before
          and len(store2.audit_tail(1000)) == audits_before
          and ai2.injected == [],
          repr(store2.get_data("wildcard", "current", {})))


def main() -> int:
    print("wild_reversal wildcard 类型注册：")
    test_absurdity_disabled_registers_wildcard()
    test_repeat_registration_idempotent()
    test_disabled_wild_reversal_no_side_effect()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
