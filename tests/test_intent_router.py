"""意图原语路由 v0 测试。

覆盖：五类分类 / 复合多标签按语序 / 未知与纯叙事 / 注册表 / 只读 /
      INTENT_ROUTER 开关 0 零调用 / 开关 1 只 trace intent_router / game_loop 接线。

运行：python -X utf8 -B tests/test_intent_router.py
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

_CHECKS = 0
_FAILS = []


def check(cond, label):
    global _CHECKS
    _CHECKS += 1
    if not cond:
        _FAILS.append(label)


# ======================================================
# 1. 五类分类 + 未知
# ======================================================
def test_five_modes():
    # attempt
    for text, domain, verb in (
        ("我推门进去", "move", "move"),
        ("我拿起钥匙", "item", "take"),
        ("我攻击老周", "combat", "attack"),
        ("我被迫离开", "move", "forced"),
    ):
        r = ir.route_intent(text)
        check(r["modes"] == ["attempt"], f"attempt modes {text}: {r}")
        it = r["items"][0]
        check(it["mode"] == "attempt", f"attempt mode {text}")
        check(it["domain"] == domain, f"attempt domain {text}: {it}")
        check(it["verb"] == verb, f"attempt verb {text}: {it}")
        check(ir.lookup(it["mode"], it["domain"], it["verb"]) is not None,
              f"attempt registry {text}")

    # observe
    for text, verb in (
        ("我找钥匙", "find"),
        ("我看抽屉", "look"),
        ("我仔细听门外", "listen"),
        ("我搜书桌", "search"),
    ):
        r = ir.route_intent(text)
        check(r["modes"] == ["observe"], f"observe modes {text}: {r}")
        check(r["items"][0]["mode"] == "observe", f"observe mode {text}")
        check(r["items"][0]["domain"] == "investigate", f"observe domain {text}")
        check(r["items"][0]["verb"] == verb, f"observe verb {text}: {r}")
        check(ir.lookup(r["items"][0]["mode"], r["items"][0]["domain"],
                        r["items"][0]["verb"]) is not None,
              f"observe registry {text}")

    # communicate
    for text, verb in (
        ("我问老周昨晚去了哪", "ask"),
        ("我说别动", "say"),
        ("我告诉老周真相", "tell"),
        ("能吗", "can"),
    ):
        r = ir.route_intent(text)
        check(r["modes"] == ["communicate"], f"communicate modes {text}: {r}")
        check(r["items"][0]["mode"] == "communicate", f"communicate mode {text}")
        check(r["items"][0]["domain"] == "social", f"communicate domain {text}")
        check(r["items"][0]["verb"] == verb, f"communicate verb {text}: {r}")

    # 许可问句不是行为尝试：「我能推门吗」→ communicate/move/can
    r = ir.route_intent("我能推门吗？")
    check(r["modes"] == ["communicate"], f"can-question modes: {r}")
    check(len(r["items"]) == 1, f"can-question single label: {r}")
    check(r["items"][0]["domain"] == "move", f"can-question domain: {r}")
    check(r["items"][0]["verb"] == "can", f"can-question verb: {r}")

    # meta
    for text, domain, verb in (
        ("暂停", "session", "pause"),
        ("保存进度", "session", "save"),
        ("这个规则是什么", "knowledge", "rule_query"),
        ("重来", "session", "restart"),
    ):
        r = ir.route_intent(text)
        check(r["modes"] == ["meta"], f"meta modes {text}: {r}")
        check(r["items"][0]["mode"] == "meta", f"meta mode {text}")
        check(r["items"][0]["domain"] == domain, f"meta domain {text}: {r}")
        check(r["items"][0]["verb"] == verb, f"meta verb {text}: {r}")

    # narrative / unknown
    r = ir.route_intent("外面下起了雨。")
    check(r["modes"] == ["narrative"], f"narrative modes: {r}")
    check(r["items"][0]["mode"] == "narrative", f"narrative mode: {r}")
    check(r["items"][0]["domain"] == "narrative", f"narrative domain: {r}")
    check(r["items"][0]["verb"] == "narrate", f"narrative verb: {r}")
    check(r["items"][0]["quote"] == "外面下起了雨。", f"narrative quote: {r}")
    for text in ("", "   ", "\n\t", "？？？"):
        r = ir.route_intent(text)
        check(r["modes"] == ["unknown"], f"unknown modes {text!r}: {r}")
        check(r["items"][0]["mode"] == "unknown", f"unknown mode {text!r}: {r}")
        check(ir.lookup("unknown", "unknown", "unknown") is not None,
              "unknown registry")


# ======================================================
# 2. 复合多标签按语序 + 重叠/最长匹配
# ======================================================
def test_composite_order():
    text = "我推门进去，顺便问老周昨晚去了哪。"
    r = ir.route_intent(text)
    check(r["modes"] == ["attempt", "communicate"], f"composite modes: {r}")
    check([it["mode"] for it in r["items"]] == ["attempt", "communicate"],
          f"composite item order: {r}")
    check(r["items"][0]["verb"] == "move", f"composite first verb: {r}")
    check(r["items"][1]["verb"] == "ask", f"composite second verb: {r}")
    check(r["items"][0]["span"][0] < r["items"][1]["span"][0],
          f"composite span order: {r}")
    for it in r["items"]:
        s, e = it["span"]
        check(text[s:e] == it["quote"], f"span/quote mismatch: {it}")
        check(ir.lookup(it["mode"], it["domain"], it["verb"]) is not None,
              f"composite registry: {it}")

    r = ir.route_intent("我先看抽屉，然后告诉老周，最后保存进度。")
    check(r["modes"] == ["observe", "communicate", "meta"],
          f"triple modes: {r}")
    check([it["verb"] for it in r["items"]] == ["look", "tell", "save"],
          f"triple verbs: {r}")
    spans = [it["span"][0] for it in r["items"]]
    check(spans == sorted(spans), f"triple span order: {r}")

    r = ir.route_intent("告诉我答案，我先找钥匙。")
    check(r["modes"] == ["communicate", "observe"],
          f"reverse composite modes: {r}")
    check([it["verb"] for it in r["items"]] == ["tell", "find"],
          f"reverse composite verbs: {r}")

    # 重叠最长匹配：查看 盖过 看（只出一条 inspect）
    r = ir.route_intent("我查看抽屉")
    check(r["modes"] == ["observe"], f"overlap modes: {r}")
    check(len(r["items"]) == 1, f"overlap item count: {r}")
    check(r["items"][0]["verb"] == "inspect", f"overlap longest: {r}")


# ======================================================
# 3. 原语注册表
# ======================================================
def test_registry():
    check(len(ir.PRIMITIVES) >= 20, "registry non-trivial")
    for key, meta in ir.PRIMITIVES.items():
        check(isinstance(key, tuple) and len(key) == 3, f"registry key: {key}")
        mode, domain, verb = key
        check(mode in ir.MODES, f"registry mode: {key}")
        check(isinstance(domain, str) and domain, f"registry domain: {key}")
        check(isinstance(verb, str) and verb, f"registry verb: {key}")
        check(set(meta) == {"extractor", "can_write", "side_effects"},
              f"registry meta keys: {key} -> {meta}")
        check(isinstance(meta["can_write"], bool), f"can_write bool: {key}")
        check(isinstance(meta["side_effects"], list), f"side_effects list: {key}")
        check(meta["extractor"] is None or isinstance(meta["extractor"], str),
              f"extractor type: {key}")
    for key in (
        ("attempt", "move", "move"),
        ("attempt", "move", "forced"),
        ("observe", "investigate", "look"),
        ("communicate", "social", "ask"),
        ("meta", "session", "pause"),
        ("narrative", "narrative", "narrate"),
        ("unknown", "unknown", "unknown"),
    ):
        check(ir.lookup(*key) is not None, f"required primitive: {key}")
    # 只读类原语不得声明可写；meta/attempt 可按原语声明可写
    for key, meta in ir.PRIMITIVES.items():
        if key[0] in ("observe", "communicate", "narrative", "unknown"):
            check(meta["can_write"] is False, f"read-only mode can_write: {key}")
    check(ir.lookup("meta", "knowledge", "rule_query")["can_write"] is False,
          "rule_query no write")
    check(ir.lookup("attempt", "move", "move")["can_write"] is True,
          "attempt move can write")
    check(ir.lookup("attempt", "move", "move")["extractor"] == "intent_api",
          "move extractor declared")
    check(ir.lookup("attempt", "item", "take")["extractor"] == "take_intent",
          "take extractor declared")
    check(ir.lookup("attempt", "item", "drop")["extractor"] == "drop_intent",
          "drop extractor declared")


# ======================================================
# 4. 只读：不改输入/不写文件/不调抽取器
# ======================================================
def test_readonly():
    before_registry = copy.deepcopy(ir.PRIMITIVES)
    text = "我推门进去，顺便问老周昨晚去了哪。"
    original = text
    mods_before = set(sys.modules)
    real_open = builtins.open

    def _no_write(*a, **k):
        raise AssertionError("intent_router 不应打开/写入文件")

    builtins.open = _no_write
    try:
        r1 = ir.route_intent(text)
        r2 = ir.route_intent(text)
    finally:
        builtins.open = real_open
    check(text == original, "input unchanged")
    check(r1 == r2, "route deterministic")
    check(ir.PRIMITIVES == before_registry, "registry unchanged")
    new_mods = set(sys.modules) - mods_before
    bad_mods = [m for m in new_mods
                if m.startswith("coc.take_intent") or m.startswith("coc.drop_intent")
                or m == "engine.intent_api"]
    check(not bad_mods, f"no extractor imports: {bad_mods}")
    # 输出结构契约
    check(set(r1) == {"items", "modes", "candidates", "relation"},
          f"result keys: {r1}")
    for it in r1["items"]:
        check(set(it) == {"mode", "domain", "verb", "span", "quote"},
              f"item keys: {it}")
        check(isinstance(it["span"], list) and len(it["span"]) == 2,
              f"span shape: {it}")
        check(isinstance(it["quote"], str), f"quote str: {it}")


# ======================================================
# 5. game_loop 接线 + INTENT_ROUTER 开关
# ======================================================
def test_game_loop_switch():
    from engine import game_loop as gl

    src = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    check("INTENT_ROUTER_ENV = \"INTENT_ROUTER\"" in src, "loop env const")
    check("def intent_router_enabled()" in src, "loop switch helper")
    check(src.count("_maybe_route_intent(player_input, round_no, trace=self.bus.trace)") == 1,
          "loop call site unique")
    check(src.index("3.91 意图原语路由") < src.index("3.93 take/drop"),
          "loop call before take/drop")
    check(src.count("_maybe_route_intent(") >= 2, "loop helper + call site")

    old_env = os.environ.pop("INTENT_ROUTER", None)
    old_mod = sys.modules.get("coc.intent_router")
    try:
        check(gl.intent_router_enabled() is True, "switch default 1")
        os.environ["INTENT_ROUTER"] = "0"
        check(gl.intent_router_enabled() is False, "switch explicit 0 off")

        calls = {"n": 0}
        fake_result = {"items": [{"mode": "meta", "domain": "session",
                                  "verb": "pause", "span": [0, 2],
                                  "quote": "暂停"}],
                       "modes": ["meta"]}

        def _fake_route(text):
            calls["n"] += 1
            return fake_result

        fake_mod = types.ModuleType("coc.intent_router")
        fake_mod.route_intent = _fake_route
        sys.modules["coc.intent_router"] = fake_mod

        # 显式 0 / 其他非 1 值：零调用、零 trace（缺省 1 单独由默认测试覆盖）
        for value in ("0", "false", "", "2"):
            if value is None:
                os.environ.pop("INTENT_ROUTER", None)
            else:
                os.environ["INTENT_ROUTER"] = value
            traces = []
            out = gl._maybe_route_intent(
                "暂停", 3, trace=lambda *a: traces.append(a))
            check(out == {}, f"off returns empty {value!r}")
            check(traces == [], f"off zero trace {value!r}")
        check(calls["n"] == 0, f"off zero calls: {calls['n']}")

        # 开关 1：调用一次，只 trace intent_router
        os.environ["INTENT_ROUTER"] = "1"
        check(gl.intent_router_enabled() is True, "switch 1 on")
        traces = []
        out = gl._maybe_route_intent(
            "暂停", 3, trace=lambda *a: traces.append(a))
        check(calls["n"] == 1, f"on one call: {calls['n']}")
        check(out == fake_result, "on returns route result")
        check(len(traces) == 1, f"on one trace: {traces}")
        check(traces[0][0] == "engine" and traces[0][1] == "intent_router",
              f"on trace kind: {traces}")
        check("round=3" in traces[0][2], f"on trace round: {traces}")

        # 异常路径：不抛，只 trace intent_router（带原文）
        def _boom(text):
            raise RuntimeError("boom-原文-42")

        fake_mod.route_intent = _boom
        traces = []
        out = gl._maybe_route_intent(
            "暂停", 4, trace=lambda *a: traces.append(a))
        check(out == {}, "exception returns empty")
        check(len(traces) == 1 and traces[0][1] == "intent_router",
              f"exception trace kind: {traces}")
        check("boom-原文-42" in traces[0][2],
              f"exception trace original text: {traces}")
    finally:
        if old_env is None:
            os.environ.pop("INTENT_ROUTER", None)
        else:
            os.environ["INTENT_ROUTER"] = old_env
        if old_mod is None:
            sys.modules.pop("coc.intent_router", None)
        else:
            sys.modules["coc.intent_router"] = old_mod


def main():
    for fn in (test_five_modes, test_composite_order, test_registry,
               test_readonly, test_game_loop_switch):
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
