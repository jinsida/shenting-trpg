"""意图路由接 entity_scan 门控测试。

覆盖：INTENT_ROUTER=1 且路由仅 meta → entity_scan 跳过并 trace skipped；
      attempt/observe/communicate/narrative/unknown（含混合）→ 照常扫描；
      INTENT_ROUTER=0 → 不调用路由、不 import、零额外 trace，旧路径不变；
      路由异常 → 照常扫描（有序度）；纯函数判定 / 源码接线。

运行：python -X utf8 -B tests/test_intent_router_entity_gate.py
"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import intent_router as ir  # noqa: E402

_CHECKS = 0
_FAILS = []
_MISSING = object()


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


class _Bus:
    def __init__(self):
        self.traces = []

    def trace(self, module, event, detail=""):
        self.traces.append((module, event, detail))


class _Ctx:
    def __init__(self, player_input, round_no=1, round_text="叙事正文。",
                 is_ooc=False):
        self.player_input = player_input
        self.round_no = round_no
        self.round_text = round_text
        self.is_ooc = is_ooc
        self.state = object()
        self.bus = _Bus()


class _FakeScanner:
    def __init__(self):
        self.calls = []

    async def scan_and_apply(self, state, text, round_no=0, known=None,
                             player_input="", bus=None):
        self.calls.append({"text": text, "round_no": round_no,
                           "player_input": player_input})
        return {"round": round_no, "mentions": [], "counts": {},
                "error": "", "skipped": ""}


def _run_hook(ctx, fake):
    old_enabled = getattr(config, "ENTITY_SCAN_ENABLED", _MISSING)
    old_scanner = entity_scan.scanner
    try:
        config.ENTITY_SCAN_ENABLED = True
        entity_scan.scanner = lambda: fake
        asyncio.run(entity_scan.entity_scan_hook(ctx))
    finally:
        if old_enabled is _MISSING:
            try:
                delattr(config, "ENTITY_SCAN_ENABLED")
            except AttributeError:
                pass
        else:
            config.ENTITY_SCAN_ENABLED = old_enabled
        entity_scan.scanner = old_scanner


# ======================================================
# 1. 纯函数：仅 meta 才跳过
# ======================================================
def test_route_decision():
    for text in ("暂停", "暂停，保存一下", "保存", "规则是什么？"):
        r = ir.route_intent(text)
        check(r["modes"] == ["meta"], f"meta route {text}: {r}")
        check(entity_scan._intent_route_is_meta_only(r) is True,
              f"meta-only True {text}: {r}")

    for text, mode in (
        ("我推门进去", "attempt"),
        ("我拿起钥匙", "attempt"),
        ("我看抽屉", "observe"),
        ("我问老周昨晚去了哪", "communicate"),
        ("外面下起了雨。", "narrative"),
        ("？？？", "unknown"),
    ):
        r = ir.route_intent(text)
        check(r["modes"] == [mode], f"non-meta route {text}: {r}")
        check(entity_scan._intent_route_is_meta_only(r) is False,
              f"non-meta False {text}: {r}")

    # 混合含非 meta 一律不跳过（保守：宁可照常扫）
    mixed = ir.route_intent("暂停，我推门进去")
    check("meta" in mixed["modes"] and "attempt" in mixed["modes"],
          f"mixed route: {mixed}")
    check(entity_scan._intent_route_is_meta_only(mixed) is False,
          "mixed meta+attempt -> False")

    check(entity_scan._intent_route_is_meta_only(
        {"modes": ["meta", "meta"], "items": []}) is True,
        "duplicate meta -> True")
    check(entity_scan._intent_route_is_meta_only(
        {"modes": [], "items": [{"mode": "meta"}]}) is True,
        "items fallback meta -> True")
    check(entity_scan._intent_route_is_meta_only(
        {"modes": [], "items": [{"mode": "attempt"}]}) is False,
        "items fallback attempt -> False")
    for bad in (None, {}, [], "meta", 1):
        check(entity_scan._intent_route_is_meta_only(bad) is False,
              f"bad route_result -> False: {bad!r}")
    check(entity_scan._intent_route_is_meta_only({"modes": []}) is False,
          "empty modes -> False")


# ======================================================
# 2. INTENT_ROUTER=1：仅 meta → 跳过扫描 + trace skipped
# ======================================================
def test_meta_skips():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        check(entity_scan.intent_router_enabled() is True, "switch 1 on")
        for round_no, text, round_text in (
            (3, "暂停，保存一下", "叙事正文。"),
            (4, "暂停", "叙事正文。"),
            # 正文为 // 开头（OOC 注释）时，meta 跳过判据仍只看玩家输入
            (5, "暂停，保存一下", "// 已暂停。当前进度存档完毕。"),
        ):
            fake = _FakeScanner()
            ctx = _Ctx(text, round_no=round_no, round_text=round_text)
            _run_hook(ctx, fake)
            check(fake.calls == [], f"meta skip no scan ({text}): {fake.calls}")
            check(len(ctx.bus.traces) == 1,
                  f"meta skip one trace ({text}): {ctx.bus.traces}")
            src, kind, msg = ctx.bus.traces[0]
            check(src == "entity_scan" and kind == "intent_router_gate",
                  f"meta skip trace source/kind: {ctx.bus.traces}")
            check("skipped" in msg and "modes=meta" in msg
                  and "reason=only_meta" in msg,
                  f"meta skip trace text: {msg}")
            check(f"round={round_no}" in msg, f"meta skip trace round: {msg}")
    finally:
        _set_env(old_env)


# ======================================================
# 3. INTENT_ROUTER=1：其他模式照常扫描、无 skipped trace
# ======================================================
def test_non_meta_runs():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env("1")
        cases = (
            ("我推门进去", "attempt"),
            ("我看抽屉", "observe"),
            ("我问老周昨晚去了哪", "communicate"),
            ("外面下起了雨。", "narrative"),
            ("？？？", "unknown"),
            ("暂停，我推门进去", "attempt"),
        )
        for round_no, (text, mode) in enumerate(cases, start=10):
            fake = _FakeScanner()
            ctx = _Ctx(text, round_no=round_no)
            _run_hook(ctx, fake)
            check(len(fake.calls) == 1,
                  f"runs once ({mode} {text}): {fake.calls}")
            check(fake.calls[0]["player_input"] == text,
                  f"player_input passed ({mode}): {fake.calls}")
            check(not any(t[1] == "intent_router_gate"
                          for t in ctx.bus.traces),
                  f"no skipped trace ({mode}): {ctx.bus.traces}")
            r = ir.route_intent(text)
            check(mode in r["modes"], f"route contains {mode}: {r}")
    finally:
        _set_env(old_env)


# ======================================================
# 4. INTENT_ROUTER=0：旧路径不变（不调路由、零额外 trace）
# ======================================================
def test_switch_off_old_path():
    old_env = os.environ.get("INTENT_ROUTER")
    old_route = ir.route_intent
    try:
        calls = {"n": 0}

        def _spy(text):
            calls["n"] += 1
            return {"items": [], "modes": ["meta"]}

        ir.route_intent = _spy
        for value in ("0", "false", "", "2"):
            _set_env(value)
            check(entity_scan.intent_router_enabled() is False,
                  f"switch off {value!r}")
            for text in ("暂停，保存一下", "我推门进去"):
                fake = _FakeScanner()
                ctx = _Ctx(text, round_no=5)
                _run_hook(ctx, fake)
                check(len(fake.calls) == 1,
                      f"switch off runs scan {value!r} {text}: {fake.calls}")
                check(not any(t[1] == "intent_router_gate"
                              for t in ctx.bus.traces),
                      f"switch off zero gate trace {value!r} {text}: "
                      f"{ctx.bus.traces}")
                check([t[1] for t in ctx.bus.traces] == ["scan"],
                      f"switch off only scan trace {value!r} {text}: "
                      f"{ctx.bus.traces}")
        check(calls["n"] == 0, f"switch off route zero calls: {calls['n']}")

        # 开关 1 复测：spy 被调用一次（meta → 跳过）
        _set_env("1")
        fake = _FakeScanner()
        ctx = _Ctx("暂停，保存一下", round_no=6)
        _run_hook(ctx, fake)
        check(calls["n"] == 1, f"switch on route one call: {calls['n']}")
        check(fake.calls == [], "switch on spy meta skips scan")

        # 空白包裹的 1 仍算开（与 game_loop 同口径）
        _set_env(" 1 ")
        check(entity_scan.intent_router_enabled() is True,
              "switch whitespace 1 on")
    finally:
        ir.route_intent = old_route
        _set_env(old_env)


# ======================================================
# 5. 路由异常 → 照常扫描 + trace router_failed（不阻断）
# ======================================================
def test_route_exception_falls_through():
    old_env = os.environ.get("INTENT_ROUTER")
    old_route = ir.route_intent
    try:
        _set_env("1")

        def _boom(text):
            raise RuntimeError("route-boom-原文-7")

        ir.route_intent = _boom
        fake = _FakeScanner()
        ctx = _Ctx("我推门进去", round_no=9)
        _run_hook(ctx, fake)
        check(len(fake.calls) == 1, "route exception still scans")
        check(len(ctx.bus.traces) == 2,
              f"route exception trace router+scan: {ctx.bus.traces}")
        src, kind, msg = ctx.bus.traces[0]
        check(src == "entity_scan" and kind == "intent_router_gate",
              f"route exception trace source/kind: {ctx.bus.traces}")
        check(ctx.bus.traces[1][1] == "scan",
              f"route exception then scan trace: {ctx.bus.traces}")
        check("router_failed" in msg and "round=9" in msg,
              f"route exception trace text: {msg}")
        check("route-boom-原文-7" in msg,
              f"route exception original text: {msg}")
    finally:
        ir.route_intent = old_route
        _set_env(old_env)


# ======================================================
# 6. 源码接线 / 开关默认
# ======================================================
def test_wiring_source():
    src = (ROOT / "coc" / "entity_scan.py").read_text(encoding="utf-8")
    check('INTENT_ROUTER_ENV = "INTENT_ROUTER"' in src, "env const")
    check("def intent_router_enabled()" in src, "switch helper")
    check('os.environ.get(INTENT_ROUTER_ENV, "1")' in src,
          "default now 1")
    check("def _intent_route_is_meta_only(" in src, "decision helper")
    check("from coc.intent_router import route_intent" in src,
          "router called lazily")
    check("if intent_router_enabled():" in src, "gate guarded by switch")
    check("intent_router_gate" in src, "skip trace kind present")
    check("skipped modes=" in src and "reason=only_meta" in src,
          "skip trace body present")
    check(src.count("from coc.intent_router import route_intent") == 1,
          "router import unique")
    # 路由门控必须在扫描调用之前
    check(src.index("if intent_router_enabled():")
          < src.index("rep = await scanner().scan_and_apply("),
          "gate before scan")


def main():
    for fn in (test_route_decision, test_meta_skips, test_non_meta_runs,
               test_switch_off_old_path, test_route_exception_falls_through,
               test_wiring_source):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            _FAILS.append(f"{fn.__name__} exception: "
                          f"{type(exc).__name__}: {exc}")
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
