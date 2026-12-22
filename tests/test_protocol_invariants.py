#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""协议不变量测试（Phase 4）。

五条不变量（I1–I5）：

  I1 墙     复用 ``tests/test_protocol_wall.py`` 的 AST 扫描：当前 ``coc/*.py`` 0 违规；
            现场构造"新绕墙"临时源码（assembler.inject / bus 待办直写 / StateStore
            私有成员直写），扫描必须判红；另给一条走 ``ctx.ai``/``ctx.state`` 的
            正例，不得误报。
  I2 单写   ``examples/minimal_kernel/state_store.py``：合法类型写入生效；非法类型
            被拒且状态不变；``store[...] = ...`` 被拒；负例——绕过公开 API 直写私有
            成员能改坏状态（这正是墙要拦的）。
  I3 提交   ``examples/minimal_kernel/commit.py``：非法 commit 被拒且不落库；
            ``validate`` 只读；``rollback`` 后状态仍是 draft 前；合法 commit 生效；
            混合草稿（一好一坏）整体拒绝，不产生部分写入。
  I4 基数   四原语集合固定；每个原语签名与 PROTOCOL §7 一致；``request_ai_output``
            是 async helper，不在四原语集合内，且没有额外公开原语。
  I5 helper 重复调用 ``request_ai_output`` 不建请求、不写上下文/状态（D1=B）。

关于 I5 的口径：约定写作"重复 inject 不产生重复状态/请求"，但 PROTOCOL §2.1/§2.2
明确 ``inject_context`` **幂等=否**（每次追加一条），最小内核 ``bus.inject`` 也如实追加。
据此本测试采用约定给出的备选口径——"同一 helper 不建请求"；不把"inject 去重"
写成断言，否则测试与协议自相矛盾。

运行：``python -B tests/test_protocol_invariants.py``（退出码 0=全过，1=有失败）。
仅测试，不改引擎/默认值/路由。
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MINIMAL = ROOT / "examples" / "minimal_kernel"
if str(MINIMAL) not in sys.path:
    sys.path.insert(0, str(MINIMAL))

from bus import ModuleBus  # noqa: E402
from commit import CommitEngine, CommitRejected  # noqa: E402
from protocol import AIPrimitives, CORE_PRIMITIVES  # noqa: E402
from state_store import StateStore, StateStoreError  # noqa: E402

SCHEMA = {
    "type": "object",
    "required": ["value"],
    "properties": {"value": {"type": "string"}},
}

# 四原语（PROTOCOL §2.1；``request_ai_output`` 是 helper，不在其中）
EXPECTED_PRIMITIVES = (
    "inject_context",
    "inject_hidden_instruction",
    "register_tool",
    "validate_ai_output",
)
EXPECTED_SIGNATURES = {
    "inject_context": ["self", "layer", "content", "priority"],
    "inject_hidden_instruction": ["self", "content", "priority"],
    "register_tool": ["self", "name", "description", "parameters", "handler"],
    "validate_ai_output": ["self", "data", "schema"],
    "request_ai_output": ["self", "prompt", "schema", "call_llm"],
}

RESULTS = []  # [(group, name, ok, detail)]


def check(group, name, ok, detail=""):
    RESULTS.append((group, name, bool(ok), detail))
    mark = "[PASS]" if ok else "[FAIL]"
    line = "  %s %s · %s" % (mark, group, name)
    if not ok and detail:
        line += "\n         | " + detail
    print(line)
    return bool(ok)


def raises(exc_type, fn, *args, **kwargs):
    """调用 fn，返回 (是否抛指定异常, 异常对象/None)。"""
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return True, exc
    except Exception as exc:  # noqa: BLE001 - 记录"抛了别的异常"也算负例失败
        return False, exc
    return False, None


def load_wall():
    """按文件路径加载协议墙测试，复用其 scan_source/evaluate/collect。"""
    path = ROOT / "tests" / "test_protocol_wall.py"
    spec = importlib.util.spec_from_file_location("phase4_protocol_wall", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WALL = load_wall()


def new_state():
    state = StateStore()
    state.create_entity("pc_1", "pc", {"name": "调查员", "hp": 10, "san": 50})
    return state


def scan_red(source, filename="coc_phase4_bypass.py"):
    _whitelisted, _legacy, violations, _stale = WALL.evaluate(
        WALL.scan_source(filename, source), check_stale=False
    )
    return violations


# ---------------------------------------------------------------- I1 墙


def invariant_i1_wall():
    print("\n[I1] 通信墙")
    sources = WALL.load_sources()
    sites = []
    for name, text in sources.items():
        sites.extend(WALL.scan_source(name, text))
    _w, _l, violations, _stale = WALL.evaluate(sites, check_stale=True)
    check("I1", "当前 coc/*.py 0 违规",
          not violations,
          "\n         | ".join(v.label for v in violations) or "无")

    bypasses = [
        (
            "assembler.inject 直写上下文",
            'def hook(assembler):\n'
            '    assembler.inject("state", "绕过 ctx.ai")\n',
            "assembler_inject",
        ),
        (
            "bus.pending_structured_requests 直写",
            'def req(bus):\n'
            '    bus.pending_structured_requests.append({"module": "m"})\n',
            "bus_write",
        ),
        (
            "state._data 私有成员直写",
            'def corrupt(state):\n'
            '    state._data["pc_1"] = {"hp": 9999}\n',
            "state_direct_write",
        ),
    ]
    for label, source, expected_rule in bypasses:
        hits = scan_red(source)
        check("I1", "临时绕墙判红：" + label,
              bool(hits) and any(hit.rule == expected_rule for hit in hits),
              "规则=%s 实际=%s" % (expected_rule, [h.rule for h in hits]))

    green_source = (
        'def hook(ctx):\n'
        '    ctx.ai.inject_context("state", "合法")\n'
        '    ctx.state.set_field("pc_1", "hp", 9)\n'
    )
    green_hits = scan_red(green_source, filename="coc_phase4_ok.py")
    check("I1", "正例（走 ctx.ai/ctx.state）不误报", not green_hits,
          "误报=%s" % [h.label for h in green_hits])

    group = [r for r in RESULTS if r[0] == "I1"]
    return all(r[2] for r in group)


# ---------------------------------------------------------------- I2 单写


def invariant_i2_single_write():
    print("\n[I2] 单写（StateStore）")
    state = new_state()

    state.set_field("pc_1", "hp", 8)
    check("I2", "合法类型写入生效",
          state.get_field("pc_1", "hp") == 8,
          "hp=%r" % state.get_field("pc_1", "hp"))

    rejected, exc = raises(StateStoreError, state.set_field, "pc_1", "hp", "重伤")
    check("I2", "非法类型写入被拒且状态不变",
          rejected and state.get_field("pc_1", "hp") == 8,
          "rejected=%r exc=%r hp=%r" % (rejected, exc, state.get_field("pc_1", "hp")))

    rejected_bool, _ = raises(StateStoreError, state.set_field, "pc_1", "hp", True)
    check("I2", "bool 不得冒充 int", rejected_bool and state.get_field("pc_1", "hp") == 8,
          "rejected=%r hp=%r" % (rejected_bool, state.get_field("pc_1", "hp")))

    rejected_field, _ = raises(StateStoreError, state.set_field, "pc_1", "未知字段", 1)
    check("I2", "未声明字段写入被拒", rejected_field,
          "未抛 StateStoreError")

    rejected_setitem, _ = raises(TypeError, state.__setitem__, "pc_1", {"hp": 1})
    check("I2", "store[key] = value 直接赋值被拒", rejected_setitem,
          "未抛 TypeError")

    # 负例：绕过公开 API 直写私有成员，类型校验完全被跳过（墙用 AST 拦这类源码）。
    state._entities = {"pc_1": {"type": "pc", "fields": {"name": "x", "hp": "重伤", "san": 50}}}
    bypassed = state.get_field("pc_1", "hp") == "重伤"
    check("I2", "负例：直写私有 _entities 能绕过类型校验（公开 API 不是唯一入口时墙必须红）",
          bypassed, "hp=%r" % state.get_field("pc_1", "hp"))
    private_hits = scan_red(
        'def corrupt(state):\n'
        '    state._entities = {"pc_1": {"hp": "重伤"}}\n',
        filename="coc_phase4_private.py",
    )
    check("I2", "负例：私有成员直写在墙扫描中判红",
          bool(private_hits) and any(h.rule == "state_direct_write" for h in private_hits),
          "规则=%s" % [h.rule for h in private_hits])

    group = [r for r in RESULTS if r[0] == "I2"]
    return all(r[2] for r in group)


# ---------------------------------------------------------------- I3 拒绝/回滚


def invariant_i3_commit_rollback():
    print("\n[I3] 三态提交：拒绝 / 回滚 / 合法提交")
    state = new_state()
    engine = CommitEngine(state)

    bad = engine.draft([("pc_1", "hp", "重伤")], note="非法值")
    errors = engine.validate(bad)
    check("I3", "validate 只读：报错但不写状态",
          bool(errors) and state.get_field("pc_1", "hp") == 10,
          "errors=%r hp=%r" % (errors, state.get_field("pc_1", "hp")))

    rejected, exc = raises(CommitRejected, engine.commit, bad)
    check("I3", "非法 commit 被拒且不落库",
          rejected and state.get_field("pc_1", "hp") == 10,
          "rejected=%r exc=%r hp=%r" % (rejected, exc, state.get_field("pc_1", "hp")))

    engine.rollback(bad)
    check("I3", "rollback 后状态回到 draft 前",
          bad.discarded and state.get_field("pc_1", "hp") == 10,
          "discarded=%r hp=%r" % (bad.discarded, state.get_field("pc_1", "hp")))

    rejected_again, _ = raises(CommitRejected, engine.commit, bad)
    check("I3", "已作废草稿不可再 commit", rejected_again,
          "作废草稿仍被提交")

    mixed = engine.draft([("pc_1", "hp", 7), ("pc_1", "san", "重伤")])
    rejected_mixed, _ = raises(CommitRejected, engine.commit, mixed)
    check("I3", "混合草稿整体拒绝，无部分写入",
          rejected_mixed
          and state.get_field("pc_1", "hp") == 10
          and state.get_field("pc_1", "san") == 50,
          "rejected=%r hp=%r san=%r"
          % (rejected_mixed, state.get_field("pc_1", "hp"), state.get_field("pc_1", "san")))

    good = engine.draft([("pc_1", "hp", 7), ("pc_1", "san", 45)], note="合法")
    committed = engine.commit(good)
    check("I3", "合法 commit 生效",
          committed is True
          and state.get_field("pc_1", "hp") == 7
          and state.get_field("pc_1", "san") == 45,
          "committed=%r hp=%r san=%r"
          % (committed, state.get_field("pc_1", "hp"), state.get_field("pc_1", "san")))

    group = [r for r in RESULTS if r[0] == "I3"]
    return all(r[2] for r in group)


# ---------------------------------------------------------------- I4 原语基数


def invariant_i4_primitive_cardinality():
    print("\n[I4] 原语基数（四原语 + 一 helper）")
    check("I4", "CORE_PRIMITIVES 恰为四原语",
          tuple(CORE_PRIMITIVES) == EXPECTED_PRIMITIVES,
          "实际=%r" % (CORE_PRIMITIVES,))

    ai = AIPrimitives(ModuleBus(), "invariants")
    missing = [name for name in EXPECTED_PRIMITIVES if not callable(getattr(AIPrimitives, name, None))]
    check("I4", "四原语均可调用", not missing, "缺失=%s" % missing)

    bad_sigs = {}
    for name, expected in EXPECTED_SIGNATURES.items():
        actual = list(inspect.signature(getattr(AIPrimitives, name)).parameters)
        if actual != expected:
            bad_sigs[name] = actual
    check("I4", "四原语 + helper 签名与 PROTOCOL §7 一致",
          not bad_sigs, "不符=%r" % bad_sigs)

    check("I4", "request_ai_output 不在四原语集合",
          "request_ai_output" not in CORE_PRIMITIVES,
          "CORE_PRIMITIVES=%r" % (CORE_PRIMITIVES,))

    check("I4", "request_ai_output 是 async helper",
          inspect.iscoroutinefunction(AIPrimitives.request_ai_output),
          "不是 coroutine function")

    public = {
        name for name in dir(ai)
        if not name.startswith("_") and callable(getattr(ai, name))
    }
    expected_public = set(EXPECTED_PRIMITIVES) | {"request_ai_output"}
    check("I4", "公开原语集合恰为四原语 + helper，无额外原语",
          public == expected_public,
          "实际=%r" % sorted(public))

    group = [r for r in RESULTS if r[0] == "I4"]
    return all(r[2] for r in group)


# ---------------------------------------------------------------- I5 helper 无请求


def invariant_i5_helper_no_request():
    print("\n[I5] helper 重复调用不建请求（D1=B）")
    bus = ModuleBus()
    ai = AIPrimitives(bus, "invariants")

    def snapshot():
        return {
            "layers": {k: list(v) for k, v in bus.layers.items()},
            "constraints": list(bus.constraints),
            "tools": dict(bus.tools),
            "messages": list(bus.messages),
        }

    before = snapshot()
    none_a = asyncio.run(ai.request_ai_output("提议", SCHEMA))
    none_b = asyncio.run(ai.request_ai_output("提议", SCHEMA))
    unchanged = snapshot() == before
    check("I5", "helper 无 call_llm：重复调用均返回 None，且不写上下文/约束/请求",
          none_a is None and none_b is None and unchanged,
          "a=%r b=%r unchanged=%r" % (none_a, none_b, unchanged))
    check("I5", "helper 不建 pending_structured_requests 队列",
          not hasattr(bus, "pending_structured_requests"),
          "最小总线出现了请求池属性")

    llm_calls = []

    async def fake_llm(prompt):
        llm_calls.append(prompt)
        return {"value": "ok"}

    result_a = asyncio.run(ai.request_ai_output("提议", SCHEMA, call_llm=fake_llm))
    result_b = asyncio.run(ai.request_ai_output("提议", SCHEMA, call_llm=fake_llm))
    check("I5", "helper 带 call_llm：重复调用结果一致且仍不写总线",
          result_a == {"value": "ok"}
          and result_b == {"value": "ok"}
          and snapshot() == before
          and llm_calls == ["提议", "提议"],
          "a=%r b=%r bus_changed=%r calls=%r"
          % (result_a, result_b, snapshot() != before, llm_calls))

    group = [r for r in RESULTS if r[0] == "I5"]
    return all(r[2] for r in group)


# ---------------------------------------------------------------- 入口


INVARIANTS = [
    ("I1", "墙（AST 扫描 + 绕墙红）", invariant_i1_wall),
    ("I2", "单写（合法/非法/私有绕过）", invariant_i2_single_write),
    ("I3", "拒绝+回滚+合法提交", invariant_i3_commit_rollback),
    ("I4", "原语基数（四原语 + helper）", invariant_i4_primitive_cardinality),
    ("I5", "helper 幂等口径（不建请求）", invariant_i5_helper_no_request),
]


def test_i1_wall():
    assert invariant_i1_wall()


def test_i2_single_write():
    assert invariant_i2_single_write()


def test_i3_commit_rollback():
    assert invariant_i3_commit_rollback()


def test_i4_primitive_cardinality():
    assert invariant_i4_primitive_cardinality()


def test_i5_helper_no_request():
    assert invariant_i5_helper_no_request()


def main():
    print("== 协议不变量（Phase 4）==")
    print("目标树: %s" % ROOT)
    print("四原语: %s" % (EXPECTED_PRIMITIVES,))
    print("helper : request_ai_output（不在四原语集合）")
    results = []
    for key, label, fn in INVARIANTS:
        results.append((key, label, fn()))
    passed_groups = sum(1 for _k, _l, ok in results if ok)
    sub_passed = sum(1 for r in RESULTS if r[2])
    print("\n== 结果 ==")
    for key, label, ok in results:
        print("  %s %s %s" % ("[PASS]" if ok else "[FAIL]", key, label))
    print("不变量: %d/%d 通过；子检查: %d/%d 通过"
          % (passed_groups, len(results), sub_passed, len(RESULTS)))
    all_ok = passed_groups == len(results)
    print("RESULT: %s" % ("PASS" if all_ok else "FAIL"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
