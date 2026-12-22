"""意图路由接 dice 交棒门控测试。


覆盖：
1. 纯函数判定：仅 meta/narrative/unknown（含三者混合）→ 跳过交棒；
   attempt/observe/communicate 及含它们的混合 → 照常；空/坏结果 → 照常；
2. INTENT_ROUTER=1：meta/narrative/unknown → trace skipped、不调交棒；
   其他模式 → 照常（无 skipped trace）；
3. INTENT_ROUTER=0：不调路由、门恒放行、零额外 trace，旧路径不变；
4. 只读 / 不写状态：不打开文件、不改路由结果、不落 pending；
5. game_loop 接线：回检调用与 _marker_params_round 之前有门；
6. Mock 端到端：回检/标记两条交棒链路均按路由门跳过或照常。

运行：python -X utf8 -B tests/test_intent_router_dice_gate.py
"""
from __future__ import annotations

import asyncio
import builtins
import copy
import os
import pathlib
import sys
import tempfile
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 端到端用 Mock：严格提交关；默认走标记链（回检在用例里运行时切换）。
os.environ["ENGINE_MOCK"] = "1"
os.environ["COC_STRICT_COMMIT"] = "0"
os.environ["COC_DICE_MARKER"] = "1"
os.environ["COC_DICE_RECHECK"] = "0"
os.environ["DICE_MARKER_PARAMS"] = "0"

from coc import intent_router as ir  # noqa: E402
from engine import game_loop as gl  # noqa: E402

_CHECKS = 0
_FAILS: list[str] = []


def check(cond, label):
    global _CHECKS
    _CHECKS += 1
    if not cond:
        _FAILS.append(label)


def _set_env(value):
    if value is None:
        os.environ.pop("INTENT_ROUTER", None)
    else:
        os.environ["INTENT_ROUTER"] = value


# ======================================================
# 1. 路由判定：仅 meta/narrative/unknown 跳过；其他照常
# ======================================================
def test_route_decision():
    skip_cases = (
        ("暂停", "meta"),
        ("外面下起了雨。", "narrative"),
        ("？？？", "unknown"),
    )
    for text, mode in skip_cases:
        r = ir.route_intent(text)
        check(r["modes"] == [mode], f"router mode {text}: {r}")
        check(gl._intent_route_skips_dice_handoff(r) is True,
              f"skip decision {text} ({mode})")

    pass_cases = (
        ("我拿起钥匙", "attempt"),
        ("我看抽屉", "observe"),
        ("我问老周昨晚去了哪", "communicate"),
    )
    for text, mode in pass_cases:
        r = ir.route_intent(text)
        check(r["modes"] == [mode], f"router mode {text}: {r}")
        check(gl._intent_route_skips_dice_handoff(r) is False,
              f"pass decision {text} ({mode})")

    # 纯 skip 模式混合（仍只是 meta/narrative/unknown）→ 跳过
    check(gl._intent_route_skips_dice_handoff(
        {"modes": ["meta", "narrative", "unknown"], "items": []}) is True,
        "skip-only mixed modes -> skip")
    check(gl._intent_route_skips_dice_handoff(
        {"modes": ["meta", "narrative"], "items": []}) is True,
        "meta+narrative -> skip")
    # 含非 skip 模式 → 照常
    for extra in ("attempt", "observe", "communicate"):
        check(gl._intent_route_skips_dice_handoff(
            {"modes": ["meta", extra], "items": []}) is False,
            f"meta+{extra} -> pass")
    # items 回退
    check(gl._intent_route_skips_dice_handoff(
        {"modes": [], "items": [{"mode": "meta"}, {"mode": "narrative"}]}) is True,
        "items fallback meta+narrative -> skip")
    check(gl._intent_route_skips_dice_handoff(
        {"modes": [], "items": [{"mode": "meta"}, {"mode": "attempt"}]}) is False,
        "items fallback meta+attempt -> pass")
    check(gl._intent_route_skips_dice_handoff({"modes": [], "items": []}) is False,
        "empty route -> pass")
    for bad in (None, {}, [], "meta", 1):
        check(gl._intent_route_skips_dice_handoff(bad) is False,
              f"bad route_result -> pass: {bad!r}")


# ======================================================
# 2. INTENT_ROUTER=1：meta/narrative/unknown → trace skipped + 拒绝交棒
# ======================================================
def test_skip_modes_block_handoff():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        check(gl.intent_router_enabled() is True, "switch 1 on")
        cases = (
            ("暂停", "meta"),
            ("外面下起了雨。", "narrative"),
            ("？？？", "unknown"),
        )
        for round_no, (text, mode) in enumerate(cases, start=20):
            r = ir.route_intent(text)
            traces = []
            allowed = gl._intent_route_dice_gate(
                r, round_no, trace=lambda *a: traces.append(a))
            check(allowed is False, f"skip gate False ({mode})")
            check(len(traces) == 1, f"one skipped trace ({mode}): {traces}")
            src, kind, msg = traces[0]
            check(src == "engine" and kind == "intent_router_gate",
                  f"skipped trace kind ({mode}): {traces}")
            check("skipped" in msg, f"trace says skipped ({mode}): {msg}")
            check(f"round={round_no}" in msg, f"trace round ({mode}): {msg}")
            check(f"modes={mode}" in msg, f"trace modes ({mode}): {msg}")
            check("reason=only_meta_narrative_unknown" in msg,
                  f"trace reason ({mode}): {msg}")

        # 三者混合（纯 skip 集合）仍拒绝并 trace
        traces = []
        allowed = gl._intent_route_dice_gate(
            {"modes": ["meta", "narrative", "unknown"], "items": []}, 30,
            trace=lambda *a: traces.append(a))
        check(allowed is False, "skip-only mixed gate False")
        check(len(traces) == 1 and traces[0][1] == "intent_router_gate",
              f"skip-only mixed trace: {traces}")
        check("modes=meta,narrative,unknown" in traces[0][2],
              f"skip-only mixed trace modes: {traces}")
    finally:
        _set_env(old_env)


# ======================================================
# 3. INTENT_ROUTER=1：attempt/observe/communicate → 照常（无 skipped trace）
# ======================================================
def test_other_modes_pass():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        cases = (
            ("我拿起钥匙", "attempt"),
            ("我看抽屉", "observe"),
            ("我问老周昨晚去了哪", "communicate"),
        )
        for round_no, (text, mode) in enumerate(cases, start=40):
            r = ir.route_intent(text)
            traces = []
            allowed = gl._intent_route_dice_gate(
                r, round_no, trace=lambda *a: traces.append(a))
            check(allowed is True, f"pass gate True ({mode})")
            check(traces == [], f"pass gate no skipped trace ({mode}): {traces}")

        # 混合含 attempt/observe/communicate → 放行
        for mode in ("attempt", "observe", "communicate"):
            traces = []
            allowed = gl._intent_route_dice_gate(
                {"modes": ["meta", mode], "items": []}, 50,
                trace=lambda *a: traces.append(a))
            check(allowed is True, f"mixed meta+{mode} gate True")
            check(traces == [], f"mixed meta+{mode} no trace: {traces}")

        # 空/异常路由结果 → 照常交棒（有序度），不额外 trace
        for bad in (None, {}, {"modes": [], "items": []}):
            traces = []
            allowed = gl._intent_route_dice_gate(
                bad, 51, trace=lambda *a: traces.append(a))
            check(allowed is True, f"empty route gate True: {bad!r}")
            check(traces == [], f"empty route no trace: {traces}")
    finally:
        _set_env(old_env)


# ======================================================
# 4. INTENT_ROUTER=0：旧路径不变（不调路由、门恒放行、零额外 trace）
# ======================================================
def test_switch_off_old_path():
    old_env = os.environ.get("INTENT_ROUTER")
    old_mod = sys.modules.get("coc.intent_router")
    try:
        calls = {"n": 0}

        def _fake_route(text):
            calls["n"] += 1
            return {"items": [], "modes": ["meta"]}

        fake_mod = types.ModuleType("coc.intent_router")
        fake_mod.route_intent = _fake_route
        sys.modules["coc.intent_router"] = fake_mod

        meta_route = {"modes": ["meta"], "items": []}
        for value in ("0", "false", "", "2"):
            _set_env(value)
            check(gl.intent_router_enabled() is False,
                  f"switch off {value!r}")
            traces = []
            allowed = gl._intent_route_dice_gate(
                meta_route, 60, trace=lambda *a: traces.append(a))
            check(allowed is True,
                  f"switch off gate always allows {value!r}")
            check(traces == [],
                  f"switch off zero trace {value!r}: {traces}")
            # 关态 _maybe_route_intent 也一次路由都不调
            traces = []
            out = gl._maybe_route_intent(
                "暂停", 61, trace=lambda *a: traces.append(a))
            check(out == {}, f"switch off route returns empty {value!r}")
            check(traces == [], f"switch off route zero trace {value!r}")
        check(calls["n"] == 0, f"switch off zero route calls: {calls['n']}")

        _set_env(" 1 ")
        check(gl.intent_router_enabled() is True, "switch whitespace 1 on")
        traces = []
        allowed = gl._intent_route_dice_gate(
            meta_route, 62, trace=lambda *a: traces.append(a))
        check(allowed is False, "switch whitespace 1 gate skips meta")
        check(len(traces) == 1 and traces[0][1] == "intent_router_gate",
              f"switch whitespace 1 trace: {traces}")
    finally:
        _set_env(old_env)
        if old_mod is None:
            sys.modules.pop("coc.intent_router", None)
        else:
            sys.modules["coc.intent_router"] = old_mod


# ======================================================
# 5. 只读：不改输入/路由结果/注册表，不打开文件、不写状态
# ======================================================
def test_readonly():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        before_registry = copy.deepcopy(ir.PRIMITIVES)
        text = "暂停"
        original = text
        real_open = builtins.open

        def _no_write(*a, **k):
            raise AssertionError("路由门控不应打开/写入文件")

        builtins.open = _no_write
        try:
            r1 = ir.route_intent(text)
            snap = copy.deepcopy(r1)
            traces = []
            g1 = gl._intent_route_dice_gate(
                r1, 1, trace=lambda *a: traces.append(a))
            g2 = gl._intent_route_dice_gate(
                r1, 2, trace=lambda *a: traces.append(a))
        finally:
            builtins.open = real_open
        check(text == original, "input unchanged")
        check(r1 == snap, "route result unchanged by gate")
        check(g1 is False and g2 is False, "gate deterministic")
        check(len(traces) == 2 and all(t[1] == "intent_router_gate"
                                      for t in traces),
              f"each skip trace kind: {traces}")
        check(ir.PRIMITIVES == before_registry, "registry unchanged")
        check(type(g1) is bool, "gate returns bool")
    finally:
        _set_env(old_env)


# ======================================================
# 6. game_loop 接线（源码结构）
# ======================================================
def test_wiring_source():
    src = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    check('INTENT_ROUTER_ENV = "INTENT_ROUTER"' in src, "env const")
    check("def intent_router_enabled()" in src, "switch helper")
    check('os.environ.get(INTENT_ROUTER_ENV, "1")' in src,
          "default now 1")
    check("def _intent_route_skips_dice_handoff(" in src, "decision helper")
    check("def _intent_route_dice_gate(" in src, "gate helper")
    check("if not intent_router_enabled():\n        return True" in src,
          "gate switch-off early returns True")
    check("intent_router_gate" in src, "skip trace kind present")
    check("skipped modes=" in src
          and "reason=only_meta_narrative_unknown" in src,
          "skip trace body present")
    check("_route_result = {}" in src, "_route_result initialized")
    check("route_result=_route_result" in src,
          "route_result passed to S1 via S3 out")
    check('_route_result = _s3_out.get("route_result") or {}' in src,
          "S1 consumes S3 out route_result")
    check(src.count("_maybe_route_intent(player_input, round_no, trace=self.bus.trace)") == 1,
          "route call site unique")
    check(src.count("reason=only_meta_narrative_unknown") == 1,
          "dice skip reason unique")

    # 回检调用之前有门
    recheck_call = src.index("_v, _rc_calls, _rc_recheck_ms = await self._recheck_round(")
    gate_rc = src.index("if _intent_route_dice_gate(\n", src.index("elif _is_resolved_continuation("))
    check(gate_rc < recheck_call, "dice gate before _recheck_round call")
    check("else:\n                        _why = \"intent_router_skip\"" in src,
          "recheck skip sets why")

    # 标记交棒（含 _marker_params_round 两个调用点）之前有门
    gate_final = src.index("_dice_handoff_gate_ok = _intent_route_dice_gate(")
    marker_call_1 = src.index("_rc_rec, _rc_pcalls = await self._marker_params_round(")
    marker_call_2 = src.index("_dice_offer_rec, _pcalls = await self._marker_params_round(")
    check(gate_final < marker_call_1, "dice gate before recheck marker params call")
    check(gate_final < marker_call_2, "dice gate before marker params call")
    # 门控同时挡住程序定参（DICE_MARKER_PARAMS=1）路径，不绕过落 pending
    check(src.index("_dice_handoff_gate_ok = True") < gate_final,
          "handoff gate default initialized before use")
    check("_dice_handoff_gate_ok and _rc_effective and _rc_dice" in src,
          "rc handoff guarded")
    check("_dice_handoff_gate_ok and _marker_hit" in src,
          "marker handoff guarded")


# ======================================================
# 7. Mock 端到端：回检 / 标记两条链路
# ======================================================
async def _build_engine(tmp_dir: str):
    from config import ERROR_HINTS
    import config
    from engine.llm_client import LLMClient
    from coc import coc_mock
    from coc.assembly import build_coc_engine
    from coc.module_registry import MODULE_CLASSES

    try:
        config.TUNABLE.setdefault("observability", {})["enabled"] = False
    except Exception:  # noqa: BLE001 - 关不掉不阻塞测试
        pass
    import engine.llm_client as _llm
    _llm.ENGINE_MOCK = "1"

    engine = build_coc_engine(
        llm=LLMClient(mock_backend=coc_mock.mock_stream, error_hints=ERROR_HINTS),
        saves_dir=tmp_dir,
    )
    for cls in MODULE_CLASSES:
        mod = cls()
        mod.default_enabled = True
        engine.register_module(mod)
    engine.get_module("module_config_parser").load_config()

    stats = engine.rules.roll_stats()
    sid = engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "潜行": 40},
    })
    return engine, sid


async def _run_round(engine, sid, text):
    kinds = []
    async for ev in engine.process_round(sid, text):
        kinds.append(ev.get("type"))
    return kinds


async def test_e2e_recheck_gate():
    import config
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        config.COC_DICE_RECHECK = True
        config.COC_DICE_MARKER = False
        config.COC_STRICT_COMMIT = False
        with tempfile.TemporaryDirectory(prefix="router-dice-rc-",
                                         ignore_cleanup_errors=True) as tmp:
            engine, sid = await _build_engine(tmp)
            check("e2e 前置·回检开", engine._dice_offer is not None
                  and engine._dice_offer.recheck_enabled())
            calls = []

            async def _rec_recheck(*_a, **_k):
                calls.append(1)
                return None, 0, 0.0

            engine._recheck_round = _rec_recheck

            skip_inputs = ("暂停", "外面下起了雨。", "？？？")
            for text in skip_inputs:
                before = len(calls)
                await _run_round(engine, sid, text)
                check(len(calls) == before,
                      f"e2e recheck skipped for {text!r}")
                check(engine._dice_offer.pending(engine.state) is None,
                      f"e2e no pending after skip {text!r}")

            pass_inputs = ("我拿起钥匙", "我看抽屉", "我问老周昨晚去了哪")
            for text in pass_inputs:
                before = len(calls)
                await _run_round(engine, sid, text)
                check(len(calls) == before + 1,
                      f"e2e recheck runs for {text!r}: "
                      f"{before}->{len(calls)}")
    finally:
        _set_env(old_env)


async def test_e2e_marker_gate():
    import config
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        config.COC_DICE_RECHECK = False
        config.COC_DICE_MARKER = True
        config.COC_STRICT_COMMIT = False
        with tempfile.TemporaryDirectory(prefix="router-dice-mk-",
                                         ignore_cleanup_errors=True) as tmp:
            engine, sid = await _build_engine(tmp)
            check("e2e 前置·标记开", engine._dice_offer is not None
                  and engine._dice_offer.marker_enabled())
            calls = []

            async def _rec_marker_params(*_a, **_k):
                calls.append(1)
                return None, 0

            engine._marker_params_round = _rec_marker_params

            async def _marker_backend(client, messages):
                text = "他沉默片刻。\n//骰子给你 侦查 常规"
                client.assistant_text += text
                yield {"type": "delta", "text": text}
                yield {"type": "finish_stop"}

            old_backend = engine.llm._mock_backend
            engine.llm._mock_backend = _marker_backend
            try:
                skip_inputs = ("暂停", "外面下起了雨。", "？？？")
                for text in skip_inputs:
                    before = len(calls)
                    await _run_round(engine, sid, text)
                    check(len(calls) == before,
                          f"e2e marker params skipped for {text!r}")
                    check(engine._dice_offer.pending(engine.state) is None,
                          f"e2e marker no pending after skip {text!r}")

                pass_inputs = ("我拿起钥匙", "我看抽屉", "我问老周昨晚去了哪")
                for text in pass_inputs:
                    before = len(calls)
                    await _run_round(engine, sid, text)
                    check(len(calls) == before + 1,
                          f"e2e marker params runs for {text!r}: "
                          f"{before}->{len(calls)}")
            finally:
                engine.llm._mock_backend = old_backend
    finally:
        _set_env(old_env)


async def test_e2e_switch_off():
    import config
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("0")
        config.COC_DICE_RECHECK = True
        config.COC_DICE_MARKER = False
        config.COC_STRICT_COMMIT = False
        with tempfile.TemporaryDirectory(prefix="router-dice-off-",
                                         ignore_cleanup_errors=True) as tmp:
            engine, sid = await _build_engine(tmp)
            calls = []

            async def _rec_recheck(*_a, **_k):
                calls.append(1)
                return None, 0, 0.0

            engine._recheck_round = _rec_recheck
            await _run_round(engine, sid, "暂停")
            check(len(calls) == 1,
                  f"e2e switch 0 old path still rechecks meta input: {calls}")
    finally:
        _set_env(old_env)


def main():
    sync_tests = (
        test_route_decision, test_skip_modes_block_handoff,
        test_other_modes_pass, test_switch_off_old_path,
        test_readonly, test_wiring_source,
    )
    for fn in sync_tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            _FAILS.append(f"{fn.__name__} exception: {type(exc).__name__}: {exc}")
    for fn in (test_e2e_recheck_gate, test_e2e_marker_gate,
               test_e2e_switch_off):
        try:
            asyncio.run(fn())
        except Exception as exc:  # noqa: BLE001
            _FAILS.append(f"{fn.__name__} exception: {type(exc).__name__}: {exc}")
    total = _CHECKS + len([f for f in _FAILS if f.endswith("exception")])
    if _FAILS:
        print(f"结果：{len(_FAILS)} 失败 / {total} 检查")
        for f in _FAILS:
            print("FAIL:", f)
        return 1
    print(f"结果：{_CHECKS}/{_CHECKS} 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
