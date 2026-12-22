"""意图路由接 take/drop 门控测试。

覆盖：路由含 attempt → take/drop 照常；仅 communicate/observe/meta/
      narrative/unknown → 跳过并 trace skipped；INTENT_ROUTER=0 旧路径
      （不读路由、gate 恒放行、零额外 trace）；只读；game_loop 接线。

运行：python -X utf8 -B tests/test_intent_router_take_gate.py
"""
import builtins
import copy
import os
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import intent_router as ir  # noqa: E402
from engine import game_loop as gl  # noqa: E402

_CHECKS = 0
_FAILS = []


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
# 1. 路由判定：只有 attempt 放行
# ======================================================
def test_route_decision():
    cases = (
        ("我拿起钥匙", "attempt"),
        ("我看抽屉", "observe"),
        ("我问老周昨晚去了哪", "communicate"),
        ("暂停", "meta"),
        ("外面下起了雨。", "narrative"),
        ("？？？", "unknown"),
    )
    for text, mode in cases:
        r = ir.route_intent(text)
        check(r["modes"] == [mode], f"router mode {text}: {r}")
        got = gl._intent_route_allows_take_drop(r)
        check(got is (mode == "attempt"),
              f"gate decision {text} ({mode}): got={got}")

    check(gl._intent_route_allows_take_drop(
        {"modes": ["communicate", "attempt"], "items": []}) is True,
        "mixed modes with attempt -> True")
    check(gl._intent_route_allows_take_drop(
        {"modes": ["attempt", "observe"], "items": []}) is True,
        "attempt first -> True")
    check(gl._intent_route_allows_take_drop(
        {"modes": ["observe", "meta"], "items": []}) is False,
        "only non-attempt -> False")
    check(gl._intent_route_allows_take_drop(
        {"modes": [], "items": [{"mode": "attempt"}]}) is True,
        "items fallback attempt -> True")
    check(gl._intent_route_allows_take_drop(
        {"modes": [], "items": [{"mode": "communicate"}]}) is False,
        "items fallback non-attempt -> False")
    for bad in (None, {}, [], "attempt", 1):
        check(gl._intent_route_allows_take_drop(bad) is False,
              f"bad route_result -> False: {bad!r}")


# ======================================================
# 2. INTENT_ROUTER=1：路由含 attempt → gate 放行、无 skipped trace
# ======================================================
def test_gate_attempt_passes():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        check(gl.intent_router_enabled() is True, "switch 1 on")

        # 真实路由：attempt → 放行，门本身零 trace
        r = ir.route_intent("我拿起钥匙")
        check("attempt" in r["modes"], f"route has attempt: {r}")
        traces = []
        allowed = gl._intent_route_take_drop_gate(
            r, 5, trace=lambda *a: traces.append(a))
        check(allowed is True, "attempt gate True")
        check(traces == [], f"attempt gate no skipped trace: {traces}")

        # 混合模式含 attempt → 放行
        traces = []
        allowed = gl._intent_route_take_drop_gate(
            {"modes": ["observe", "attempt"], "items": []}, 6,
            trace=lambda *a: traces.append(a))
        check(allowed is True, "mixed attempt gate True")
        check(traces == [], f"mixed attempt no skipped trace: {traces}")

        # 复用的路由结果：_maybe_route_intent 一次调用 + gate 直接消费
        traces = []
        out = gl._maybe_route_intent(
            "我拿起钥匙", 7, trace=lambda *a: traces.append(a))
        check("attempt" in out.get("modes", []), f"helper route attempt: {out}")
        check(len(traces) == 1 and traces[0][1] == "intent_router",
              f"route helper one trace: {traces}")
        allowed = gl._intent_route_take_drop_gate(
            out, 7, trace=lambda *a: traces.append(a))
        check(allowed is True, "reused route gate True")
        check(len(traces) == 1, f"reuse adds no skipped trace: {traces}")
    finally:
        _set_env(old_env)


# ======================================================
# 3. INTENT_ROUTER=1：仅非 attempt → gate 拒绝 + trace skipped
# ======================================================
def test_gate_non_attempt_skips():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        cases = (
            ("我问老周昨晚去了哪", "communicate"),
            ("我看抽屉", "observe"),
            ("暂停", "meta"),
            ("外面下起了雨。", "narrative"),
            ("？？？", "unknown"),
        )
        for round_no, (text, mode) in enumerate(cases, start=10):
            r = ir.route_intent(text)
            check(r["modes"] == [mode], f"skip route mode {text}: {r}")
            traces = []
            allowed = gl._intent_route_take_drop_gate(
                r, round_no, trace=lambda *a: traces.append(a))
            check(allowed is False, f"non-attempt gate False ({mode})")
            check(len(traces) == 1, f"one skipped trace ({mode}): {traces}")
            src, kind, msg = traces[0]
            check(src == "engine" and kind == "intent_router_gate",
                  f"skipped trace kind ({mode}): {traces}")
            check("skipped" in msg, f"trace says skipped ({mode}): {msg}")
            check(f"round={round_no}" in msg,
                  f"trace round ({mode}): {msg}")
            check(f"modes={mode}" in msg,
                  f"trace modes ({mode}): {msg}")
            check("reason=no_attempt" in msg,
                  f"trace reason ({mode}): {msg}")

        # 路由异常 → 返回 {} → gate 仍拒绝并 trace skipped（modes= 空）
        real_route = ir.route_intent

        def _boom(text):
            raise RuntimeError("route-boom-原文-7")

        ir.route_intent = _boom
        try:
            traces = []
            out = gl._maybe_route_intent(
                "我拿起钥匙", 9, trace=lambda *a: traces.append(a))
        finally:
            ir.route_intent = real_route
        check(out == {}, "route exception returns {}")
        check(len(traces) == 1 and traces[0][1] == "intent_router",
              f"route exception trace: {traces}")
        check("route-boom-原文-7" in traces[0][2],
              f"route exception original text: {traces}")
        traces = []
        allowed = gl._intent_route_take_drop_gate(
            out, 9, trace=lambda *a: traces.append(a))
        check(allowed is False, "empty route_result gate False")
        check(len(traces) == 1 and traces[0][1] == "intent_router_gate",
              f"empty route skipped trace: {traces}")
        check("skipped" in traces[0][2] and "modes=" in traces[0][2],
              f"empty route trace text: {traces}")
    finally:
        _set_env(old_env)


# ======================================================
# 4. 开关 0：旧路径不变（gate 恒放行、零额外 trace）
# ======================================================
def test_switch_off_old_path():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        non_attempt = ir.route_intent("我问老周昨晚去了哪")
        check(non_attempt["modes"] == ["communicate"],
              f"switch-off route sample: {non_attempt}")
        for value in ("0", "false", "", "2"):
            _set_env(value)
            check(gl.intent_router_enabled() is False,
                  f"switch off {value!r}")
            traces = []
            allowed = gl._intent_route_take_drop_gate(
                non_attempt, 3, trace=lambda *a: traces.append(a))
            check(allowed is True,
                  f"switch off gate always allows {value!r}")
            check(traces == [],
                  f"switch off zero trace {value!r}: {traces}")
            # 即便路由结果是 attempt/非 attempt，关态都不读路由
            traces = []
            allowed = gl._intent_route_take_drop_gate(
                {"modes": [], "items": []}, 4,
                trace=lambda *a: traces.append(a))
            check(allowed is True and traces == [],
                  f"switch off ignores empty route {value!r}")
        _set_env(" 1 ")
        check(gl.intent_router_enabled() is True, "switch whitespace 1 on")
    finally:
        _set_env(old_env)


# ======================================================
# 5. 开关 0：_maybe_route_intent 零调用/零 import
# ======================================================
def test_switch_off_route_zero_call():
    old_env = os.environ.get("INTENT_ROUTER")
    old_mod = sys.modules.get("coc.intent_router")
    try:
        calls = {"n": 0}

        def _fake_route(text):
            calls["n"] += 1
            return {"items": [], "modes": ["attempt"]}

        fake_mod = types.ModuleType("coc.intent_router")
        fake_mod.route_intent = _fake_route
        sys.modules["coc.intent_router"] = fake_mod

        for value in ("0", "false", "", "2"):
            _set_env(value)
            traces = []
            out = gl._maybe_route_intent(
                "我拿起钥匙", 3, trace=lambda *a: traces.append(a))
            check(out == {}, f"off route returns empty {value!r}")
            check(traces == [], f"off route zero trace {value!r}")
        check(calls["n"] == 0, f"off route zero calls: {calls['n']}")

        _set_env("1")
        traces = []
        out = gl._maybe_route_intent(
            "我拿起钥匙", 3, trace=lambda *a: traces.append(a))
        check(calls["n"] == 1, f"on route one call: {calls['n']}")
        check(out == {"items": [], "modes": ["attempt"]},
              "on route returns result")
        check(len(traces) == 1 and traces[0][1] == "intent_router",
              f"on route trace: {traces}")
    finally:
        _set_env(old_env)
        if old_mod is None:
            sys.modules.pop("coc.intent_router", None)
        else:
            sys.modules["coc.intent_router"] = old_mod


# ======================================================
# 6. 只读：不改输入/注册表/不写文件/不调抽取器
# ======================================================
def test_readonly():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        before_registry = copy.deepcopy(ir.PRIMITIVES)
        before_extractors = {
            m for m in sys.modules
            if m.startswith("coc.take_intent") or m.startswith("coc.drop_intent")
            or m == "engine.intent_api"
        }
        text = "我推门进去，顺便问老周昨晚去了哪。"
        original = text
        real_open = builtins.open

        def _no_write(*a, **k):
            raise AssertionError("路由门控不应打开/写入文件")

        builtins.open = _no_write
        try:
            r1 = ir.route_intent(text)
            r2 = ir.route_intent(text)
            snap = copy.deepcopy(r1)
            a1 = gl._intent_route_allows_take_drop(r1)
            a2 = gl._intent_route_allows_take_drop(r1)
            traces = []
            g1 = gl._intent_route_take_drop_gate(
                r1, 1, trace=lambda *a: traces.append(a))
            g2 = gl._intent_route_take_drop_gate(
                r1, 2, trace=lambda *a: traces.append(a))
        finally:
            builtins.open = real_open
        check(text == original, "input unchanged")
        check(r1 == r2, "route deterministic")
        check(r1 == snap, "route result unchanged by gate")
        check(a1 == a2, "decision deterministic")
        check(a1 is True, "mixed attempt+communicate allows")
        check(g1 is True and g2 is True, "gate deterministic on reused result")
        check(traces == [], f"allowed gate adds no trace: {traces}")
        check(ir.PRIMITIVES == before_registry, "registry unchanged")
        after_extractors = {
            m for m in sys.modules
            if m.startswith("coc.take_intent") or m.startswith("coc.drop_intent")
            or m == "engine.intent_api"
        }
        check(after_extractors == before_extractors,
              f"no extractor imported: {after_extractors - before_extractors}")
        check(type(g1) is bool and type(a1) is bool,
              "gate returns bool")
    finally:
        _set_env(old_env)


# ======================================================
# 7. game_loop 接线（源码结构）
# ======================================================
def test_wiring_source():
    src = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    check('INTENT_ROUTER_ENV = "INTENT_ROUTER"' in src, "env const")
    check("def intent_router_enabled()" in src, "switch helper")
    check('os.environ.get(INTENT_ROUTER_ENV, "1")' in src,
          "default now 1")
    check("def _intent_route_allows_take_drop(" in src, "decision helper")
    check("def _intent_route_take_drop_gate(" in src, "gate helper")
    check("if not intent_router_enabled():\n        return True" in src,
          "gate switch-off early returns True")
    check("intent_router_gate" in src, "skip trace kind present")
    check("skipped modes=" in src and "reason=no_attempt" in src,
          "skip trace body present")

    route_call = "_maybe_route_intent(player_input, round_no, trace=self.bus.trace)"
    check(src.count(route_call) == 1, "route call site unique")
    check("_route_result = _maybe_route_intent(" in src,
          "route result reused")
    check("_intent_route_take_drop_gate(\n" in src
          or "_intent_route_take_drop_gate(" in src, "gate called")
    check("_route_result, round_no, trace=self.bus.trace" in src,
          "gate receives reused route result")

    check(src.count("_maybe_apply_take_intent(\n") == 1,
          "take call site unique")
    check(src.count("_maybe_apply_drop_intent(\n") == 1,
          "drop call site unique")
    check("take_result=_take_result" in src, "drop gets take result")

    gate_pos = src.index("if _intent_route_take_drop_gate(")
    take_pos = src.index("_maybe_apply_take_intent(\n")
    drop_pos = src.index("_maybe_apply_drop_intent(\n")
    check(gate_pos < take_pos < drop_pos, "gate before take before drop")
    check(src.index("3.91 意图原语路由") < src.index("3.93 take/drop"),
          "route section before take/drop section")
    check(drop_pos < src.index("3.94 P1 结构邻域"),
          "drop before P1 section")
    check("if not is_ooc and not is_start and not injected:" in
          src[gate_pos - 200:gate_pos],
          "gate under normal-round condition")


def main():
    for fn in (test_route_decision, test_gate_attempt_passes,
               test_gate_non_attempt_skips, test_switch_off_old_path,
               test_switch_off_route_zero_call, test_readonly,
               test_wiring_source):
        try:
            fn()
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
