# -*- coding: utf-8 -*-
"""time_flow 缺失 clock.now 修复验收
================================================


覆盖
----
F01 无 builder（开关 0）：clock.now 缺失 + brief_streak 达上限
    → 无异常、模块仍可用（bus available / fail_count=0 / 无 fault trace）、
      不访问 now['day']、不注入【时间流逝】、streak 不误清零、无事件；
      随后恢复时钟，模块工具仍可正常推进（模块仍可用）。
F02 有 builder（开关 1 + 作用域）：同场景
    → 无异常、模块仍可用、无注入、streak 不误清零（提案只写 brief_streak=达上限值）、
      不产 event / 不写 clock.now；提交后 brief_streak=达上限值、无事件。
F03 正常路径（无 builder）：clock.now 存在 → 推进 清晨→上午、注入【时间流逝】、
    streak 归 0、追加事件。
F04 正常路径（有 builder）：提案期不落盘，提案 ops 正确、注入【时间流逝】、
    提交后落盘、streak 归 0、1 事件。
F05 静态断言：on_round_end 的强制推进分支以 `_advance` 成功为前提，
    清连击与注入【时间流逝】都在成功分支内。
F06 本次测试不新增目标树 logs/saves/pyc（只用临时目录，-B 运行）。

运行：``python -X utf8 -B tests/test_time_flow_missing_clock.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只在客观推进成功时宣布时间流逝；没有推进就不伪报；
· 有序度：缺时钟是边界失误，不扩大为整个模块崩溃（不把模块标记不可用）；
· 开关法：有/无 builder 两路一致，旧直接路径保留；
· 完成 = 物理闭环：状态读写必须能被下一轮读回证伪。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.time_flow import TimeFlow  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
MODULE_NAME = "time_flow"
TOOL_NAME = "gen__advance_time"
HOOK_TOOL = "hook__time_flow__on_round_end"
SID = "s-time-flow-missing-clock"
ROUND = 1
LIMIT = int(config.TUNABLE["time_flow"]["brief_action_limit"])
NOW0 = {"day": 1, "slot": "清晨", "year_note": None, "season": None}
NOW1 = {"day": 1, "slot": "上午", "year_note": None, "season": None}
FORCE_DETAIL = "第1天 上午（连续短行动达到上限，强制推进）"

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 360) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    """本轮测试运行前后对照：logs/saves 运行时文件 + pyc/__pycache__。"""
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


@contextmanager
def env_switch(value: str | None):
    old = os.environ.get("TOOL_TWO_PHASE_ENABLED")
    if value is None:
        os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
    else:
        os.environ["TOOL_TWO_PHASE_ENABLED"] = str(value)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
        else:
            os.environ["TOOL_TWO_PHASE_ENABLED"] = old


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


class FakeEngine:
    """只提供 _run_round_end_hooks 需要的属性；避免整机装配。"""

    def __init__(self, bus: ModuleBus, gateway: ToolGateway, store: StateStore):
        self.bus = bus
        self.gateway = gateway
        self._store = store
        self._asm = FakeAssembler()

    def module_ctx(self, module_name: str, session_id: str, round_no: int) -> ModuleContext:
        return ModuleContext(
            self._store,
            AIPrimitives(self.bus, self.gateway, self._asm, module_name),
            self.bus, session_id, round_no)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(*, brief_streak: int = 0, now: dict | None = None) -> StateStore:
    """now=None 表示 clock.now 缺失（不写该 key）。"""
    store = StateStore()
    store.set_round(ROUND)
    store.register_type("clock", version=1, description="时钟（测试）")
    if now is not None:
        store.set_data("clock", "now", dict(now), source="test")
    store.set_data("clock", "brief_streak", brief_streak, source="test")
    return store


def build(store: StateStore, round_no: int = ROUND, *,
          register_tool: bool = False):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = TimeFlow()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
                        bus, SID, round_no)
    module._last_ctx = ctx
    if register_tool:
        bus.run_hook(module.name, "on_register", ctx)
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_hooks(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
              text: str = "又看了看四周。",
              tool_calls: list[dict] | None = None,
              session_id: str = SID, round_no: int = ROUND) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), session_id, round_no, text,
        list(tool_calls or []))


def drain(bus: ModuleBus) -> list[dict]:
    """取走并清空当前 session 的隐藏指令池（按 priority 升序）。"""
    return bus.arbitrate_constraints(session_id=SID)


def execute_tool(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
                return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def health(bus: ModuleBus) -> dict:
    return bus.get_health_report().get(MODULE_NAME, {})


def forced_ops(now_after: dict) -> list[dict]:
    return [
        {"op": "set_data", "type": "clock", "key": "now", "value": now_after},
        {"op": "append_event", "actor": "时间流", "target": "时钟",
         "action": "时段推进",
         "detail": f"第{now_after['day']}天 {now_after['slot']}（连续短行动达到上限，强制推进）"},
        {"op": "set_data", "type": "clock", "key": "brief_streak", "value": 0},
    ]


# ============================================================
# F01 无 builder：clock.now 缺失 + streak 达上限
# ============================================================
def test_f01_no_builder_missing_clock() -> None:
    print("-- F01 无 builder：clock.now 缺失 + brief_streak 达上限 --")
    with env_switch("0"):
        store = make_store(brief_streak=LIMIT - 1, now=None)
        gateway, bus, module, _ctx = build(store, register_tool=True)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        before = snap(store)
        trace_before = len(bus.current_trace())
        run_hooks(bus, gateway, store, "又看了看四周。", [])
        trace_new = bus.current_trace()[trace_before:]
        h = health(bus)
        cons = drain(bus)
        check("F01 无异常且模块仍可用：_advance 失败不置不可用 / fail_count=0 / 无 fault trace",
              h.get("available") is True and h.get("fail_count") == 0
              and not any(t.get("event") == "fault" for t in trace_new),
              brief({"health": h, "trace": trace_new}))
        check("F01 无 clock.now 不被访问、不注入【时间流逝】、不推进（无事件、now 仍缺失）",
              store.get_data("clock", "now") is None
              and store.get_events() == []
              and cons == []
              and not any(t.get("event") == "advance" for t in trace_new),
              brief({"now": store.get_data("clock", "now"),
                     "events": store.get_events(), "cons": cons,
                     "trace": trace_new}))
        check("F01 brief_streak 不误清零：达上限后保留累计值（LIMIT-1→LIMIT）",
              store.get_data("clock", "brief_streak") == LIMIT
              and module._brief_streak == LIMIT,
              brief({"state_streak": store.get_data("clock", "brief_streak"),
                     "mirror_streak": module._brief_streak}))
        check("F01 失败路径除 brief_streak 外无状态半写",
              {k: v for k, v in store.snapshot()["typed_data"]["clock"].items()
               if k != "brief_streak"}
              == {k: v for k, v in json.loads(before)["typed_data"]["clock"].items()
                  if k != "brief_streak"},
              brief({"before": before,
                     "after": snap(store)}))

        # 模块仍可用：恢复时钟后，同实例工具照常推进（不因上次失败熔断）
        store.set_data("clock", "now", dict(NOW0), source="test")
        res = execute_tool(gateway, {"action_type": "substantial",
                                     "reason": "恢复时钟后调查"})
        check("F01 模块仍可用：恢复 clock.now 后工具推进 清晨→上午、事件 1 条",
              res.get("advanced") is True
              and store.get_data("clock", "now") == NOW1
              and len(store.get_events()) == 1
              and health(bus).get("available") is True,
              brief({"result": res, "now": store.get_data("clock", "now"),
                     "events": store.get_events(), "health": health(bus)}))


# ============================================================
# F02 有 builder：clock.now 缺失 + streak 达上限
# ============================================================
def test_f02_builder_missing_clock() -> None:
    print("-- F02 有 builder：clock.now 缺失 + brief_streak 达上限 --")
    with env_switch("1"):
        store = make_store(brief_streak=LIMIT - 1, now=None)
        gateway, bus, module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        round_scope.clear()
        run_hooks(bus, gateway, store, "又看了看四周。", [])
        h = health(bus)
        cons = drain(bus)
        props = list(scope.proposals)
        prop = props[0] if len(props) == 1 else None
        check("F02 无异常且模块仍可用：_advance(builder) 失败不置不可用 / 无 fault trace",
              h.get("available") is True and h.get("fail_count") == 0
              and not any(t.get("event") == "fault" for t in bus.current_trace()),
              brief({"health": h, "trace": bus.current_trace()}))
        check("F02 不注入【时间流逝】/ 不产事件 / 提案期不写 clock.now、不落盘",
              cons == []
              and store.get_events() == []
              and scope.get_data("clock", "now") is None
              and store.get_data("clock", "now") is None
              and snap(store) == before,
              brief({"cons": cons, "events": store.get_events(),
                     "scope_now": scope.get_data("clock", "now"),
                     "before": before, "after": snap(store)}))
        check("F02 streak 不误清零：提案只写 brief_streak=LIMIT（scope 可见、store 未落盘）",
              prop is not None
              and prop.tool == HOOK_TOOL
              and prop.ops == [{"op": "set_data", "type": "clock",
                                "key": "brief_streak", "value": LIMIT}]
              and scope.get_data("clock", "brief_streak") == LIMIT
              and store.get_data("clock", "brief_streak") == LIMIT - 1
              and module._brief_streak == LIMIT,
              brief({"prop": prop.public() if prop else None,
                     "scope_streak": scope.get_data("clock", "brief_streak"),
                     "store_streak": store.get_data("clock", "brief_streak"),
                     "mirror_streak": module._brief_streak}))
        rep = gateway.commit_proposals(state=store, final_text="又看了看四周。")
        check("F02 提交后：brief_streak=LIMIT 落盘、无事件、clock.now 仍缺失、模块可用",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and store.get_data("clock", "brief_streak") == LIMIT
              and store.get_data("clock", "now") is None
              and store.get_events() == []
              and health(bus).get("available") is True,
              brief({"report": rep.public() if rep else None,
                     "streak": store.get_data("clock", "brief_streak"),
                     "now": store.get_data("clock", "now"),
                     "events": store.get_events()}))

        # 两路一致：失败结果（now 缺失 / 无事件 / 无注入 / 连击保留）与 F01 相同
        check("F02 有/无 builder 两路一致：缺失时钟时不推进、不清连击、不注入",
              scope.get_data("clock", "now") is None
              and store.get_data("clock", "brief_streak") == LIMIT
              and store.get_events() == []
              and cons == [],
              brief({"streak": store.get_data("clock", "brief_streak"),
                     "events": store.get_events(), "cons": cons}))


# ============================================================
# F03 正常路径（无 builder）
# ============================================================
def test_f03_normal_no_builder() -> None:
    print("-- F03 正常路径（无 builder）：推进并注入【时间流逝】 --")
    with env_switch("0"):
        store = make_store(brief_streak=LIMIT - 1, now=NOW0)
        gateway, bus, module, _ctx = build(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus, gateway, store, "推开门。", [])
        cons = drain(bus)
        events = store.get_events()
        check("F03 正常推进 清晨→上午、streak 归 0、事件 1 条",
              store.get_data("clock", "now") == NOW1
              and store.get_data("clock", "brief_streak") == 0
              and module._brief_streak == 0
              and len(events) == 1
              and events[0].get("detail") == FORCE_DETAIL,
              brief({"now": store.get_data("clock", "now"),
                     "streak": store.get_data("clock", "brief_streak"),
                     "events": events}))
        check("F03 注入【时间流逝】priority=2（第1天 上午）",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("kind") == "hidden"
              and cons[0].get("priority") == 2
              and "【时间流逝】世界时间已推进至第1天 上午" in cons[0].get("content", "")
              and "连续进行短行动" in cons[0].get("content", ""),
              brief(cons))
        check("F03 正常路径模块健康（available / 无 fault）",
              health(bus).get("available") is True
              and health(bus).get("fail_count") == 0
              and not any(t.get("event") == "fault" for t in bus.current_trace()),
              brief(health(bus)))


# ============================================================
# F04 正常路径（有 builder）
# ============================================================
def test_f04_normal_builder() -> None:
    print("-- F04 正常路径（有 builder）：提案期不落盘、提交后推进并注入 --")
    with env_switch("1"):
        store = make_store(brief_streak=LIMIT - 1, now=NOW0)
        gateway, bus, module, _ctx = build(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        round_scope.clear()
        run_hooks(bus, gateway, store, "推开门。", [])
        cons = drain(bus)
        props = list(scope.proposals)
        prop = props[0] if len(props) == 1 else None
        check("F04 提案期不落盘：store 不变，scope 读己写 清晨→上午 / streak=0",
              snap(store) == before
              and store.get_data("clock", "now") == NOW0
              and store.get_data("clock", "brief_streak") == LIMIT - 1
              and store.get_events() == []
              and scope.get_data("clock", "now") == NOW1
              and scope.get_data("clock", "brief_streak") == 0
              and module._brief_streak == 0,
              brief({"before": before, "after": snap(store),
                     "scope_now": scope.get_data("clock", "now")}))
        check("F04 提案 ops 正确（clock.now + append_event + brief_streak=0）",
              prop is not None and prop.tool == HOOK_TOOL
              and prop.ops == forced_ops(NOW1),
              brief(prop.public() if prop else None))
        check("F04 注入【时间流逝】priority=2（第1天 上午）",
              len(cons) == 1
              and cons[0].get("source") == MODULE_NAME
              and cons[0].get("kind") == "hidden"
              and cons[0].get("priority") == 2
              and "【时间流逝】世界时间已推进至第1天 上午" in cons[0].get("content", ""),
              brief(cons))
        rep = gateway.commit_proposals(state=store, final_text="推开门。")
        events = store.get_events()
        check("F04 提交后落盘：clock.now=上午 / streak=0 / 1 事件 / 模块可用",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and store.get_data("clock", "now") == NOW1
              and store.get_data("clock", "brief_streak") == 0
              and len(events) == 1
              and events[0].get("detail") == FORCE_DETAIL
              and health(bus).get("available") is True,
              brief({"report": rep.public() if rep else None,
                     "now": store.get_data("clock", "now"),
                     "events": events}))


# ============================================================
# F05 静态断言
# ============================================================
def test_f05_static() -> None:
    print("-- F05 静态断言：强制推进成功才清连击/注入 --")
    source = (ROOT / "coc" / "time_flow.py").read_text(encoding="utf-8")
    on_round_end = source.split("    def on_round_end", 1)[1].split(
        "    def _advance", 1)[0]
    block = on_round_end.split(
        'if brief_streak >= TUNABLE["time_flow"]["brief_action_limit"]:', 1)[1] \
        .split("self._brief_streak = brief_streak", 1)[0]
    check("F05 'if self._advance(...)' 作为分支条件（失败不进入清连击/注入）",
          'if self._advance(ctx, reason="连续短行动达到上限，强制推进",' in block
          and "builder=builder):" in block
          and block.count("if self._advance(") == 1,
          brief(block))
    order_ok = False
    if "brief_streak = 0" in block and "inject_hidden_instruction(" in block:
        order_ok = (block.index("if self._advance(")
                    < block.index("brief_streak = 0")
                    < block.index("now = builder.get_data(\"clock\", \"now\")")
                    < block.index("inject_hidden_instruction("))
    check("F05 清连击、读取 now、注入隐藏指令都在 advance 成功分支内（先判定后访问）",
          order_ok
          and "now['day']" in block
          and block.rindex("now['day']") > block.index("if self._advance("),
          brief(block))
    check("F05 正常路径文案和两路读取保留（builder / ctx.state）",
          "【时间流逝】世界时间已推进至第" in block
          and 'now = builder.get_data("clock", "now")' in block
          and 'now = ctx.state.get_data("clock", "now")' in block
          and "priority=2" in block,
          brief(block))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("time_flow 缺失时钟修复（clock.now 缺失 + brief_action_limit）：")
    test_f01_no_builder_missing_clock()
    test_f02_builder_missing_clock()
    test_f03_normal_no_builder()
    test_f04_normal_builder()
    test_f05_static()
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（只用临时目录）",
          _TREE_BEFORE is not None and after == _TREE_BEFORE,
          brief({"before": _TREE_BEFORE, "after": after}))
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
