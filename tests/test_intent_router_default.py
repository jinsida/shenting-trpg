"""INTENT_ROUTER 缺省 1 测试。

覆盖：
  1. 三处开关 helper（game_loop / entity_scan / structured_extraction）：
     未设置 → 开；显式 "0"/其他非 1 值 → 关；"1"/" 1 " → 开；
  2. game_loop：缺省（不设 env）_maybe_route_intent 调路由并只 trace
     intent_router；显式 0 零调用、零 trace、返回 {}；
  3. take/drop gate：缺省 env 下仅含 attempt 才放行，其余跳过并 trace；
     显式 0 恒放行、零 trace；
  4. dice gate：缺省 env 下仅 meta/narrative/unknown 跳过并 trace；
     显式 0 恒放行、零 trace；
  5. entity_scan：缺省 env 下仅 meta 跳过扫描并 trace skipped；
     显式 0 照常扫描、不调路由、零额外 trace；
  6. structured_extraction：缺省 env 下 on_player_input 记录本轮 route（仅内存）、
     on_round_end 仅 meta 跳过待确认/内容处理；显式 0 旧路径不变；
  7. 源码锚点：三文件默认位均为 "1"（且不再有缺省 "0"）。

运行：python -X utf8 -B tests/test_intent_router_default.py
"""
import asyncio
import os
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from coc import entity_scan as es  # noqa: E402
from coc import structured_extraction as se  # noqa: E402
from engine import game_loop as gl  # noqa: E402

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


# ======================================================
# 1. 三处开关 helper：缺省 1、显式 0/非 1 关
# ======================================================
def test_default_on_helpers():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        for name, mod in (("game_loop", gl), ("entity_scan", es),
                          ("structured_extraction", se)):
            _set_env(None)
            check(mod.intent_router_enabled() is True,
                  f"{name} default (unset) on")
            for value in ("1", " 1 "):
                _set_env(value)
                check(mod.intent_router_enabled() is True,
                      f"{name} {value!r} on")
            for value in ("0", "false", "", "2"):
                _set_env(value)
                check(mod.intent_router_enabled() is False,
                      f"{name} {value!r} off")
    finally:
        _set_env(old_env)


# ======================================================
# 2. game_loop：缺省 1 调路由、显式 0 零调用
# ======================================================
def test_default_on_game_loop_route():
    old_env = os.environ.get("INTENT_ROUTER")
    old_mod = sys.modules.get("coc.intent_router")
    try:
        calls = {"n": 0}
        fake_result = {"items": [{"mode": "attempt", "domain": "move",
                                  "verb": "move", "span": [0, 4],
                                  "quote": "推门进去"}],
                       "modes": ["attempt"]}

        def _fake_route(text):
            calls["n"] += 1
            return fake_result

        fake_mod = types.ModuleType("coc.intent_router")
        fake_mod.route_intent = _fake_route
        sys.modules["coc.intent_router"] = fake_mod

        _set_env(None)
        traces = []
        out = gl._maybe_route_intent(
            "我推门进去", 7, trace=lambda *a: traces.append(a))
        check(calls["n"] == 1, f"default on route once: {calls['n']}")
        check(out == fake_result, f"default on returns route: {out}")
        check(len(traces) == 1, f"default on one trace: {traces}")
        check(traces and traces[0][0] == "engine"
              and traces[0][1] == "intent_router",
              f"default on trace kind: {traces}")
        check(traces and "round=7" in traces[0][2],
              f"default on trace round: {traces}")

        _set_env("0")
        traces = []
        out = gl._maybe_route_intent(
            "我推门进去", 8, trace=lambda *a: traces.append(a))
        check(out == {}, f"explicit 0 returns empty: {out}")
        check(calls["n"] == 1, f"explicit 0 zero extra call: {calls['n']}")
        check(traces == [], f"explicit 0 zero trace: {traces}")
    finally:
        _set_env(old_env)
        if old_mod is None:
            sys.modules.pop("coc.intent_router", None)
        else:
            sys.modules["coc.intent_router"] = old_mod


# ======================================================
# 3. take/drop + dice gate：缺省 1 生效、显式 0 恒放行
# ======================================================
def test_default_on_take_drop_gate():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env(None)
        traces = []
        check(gl._intent_route_take_drop_gate(
            {"modes": ["attempt"], "items": []}, 11,
            trace=lambda *a: traces.append(a)) is True,
            "default on attempt allows")
        check(traces == [], f"default on attempt no trace: {traces}")
        for modes in (["communicate"], ["observe"], ["meta"],
                      ["narrative"], ["unknown"]):
            traces = []
            allowed = gl._intent_route_take_drop_gate(
                {"modes": modes[:], "items": []},
                12, trace=lambda *a: traces.append(a))
            check(allowed is False, f"default on {modes} skips")
            check(len(traces) == 1 and traces[0][1] == "intent_router_gate"
                  and "reason=no_attempt" in traces[0][2],
                  f"default on {modes} skip trace: {traces}")
        # 混合含 attempt 放行
        traces = []
        allowed = gl._intent_route_take_drop_gate(
            {"modes": ["attempt", "observe"], "items": []}, 13,
            trace=lambda *a: traces.append(a))
        check(allowed is True and traces == [],
              f"default on mixed attempt allows: {traces}")

        _set_env("0")
        traces = []
        allowed = gl._intent_route_take_drop_gate(
            {"modes": ["communicate"], "items": []}, 14,
            trace=lambda *a: traces.append(a))
        check(allowed is True, "explicit 0 take/drop gate allows")
        check(traces == [], f"explicit 0 take/drop zero trace: {traces}")
    finally:
        _set_env(old_env)


def test_default_on_dice_gate():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env(None)
        for modes in (["meta"], ["narrative"], ["unknown"],
                      ["meta", "narrative"]):
            traces = []
            allowed = gl._intent_route_dice_gate(
                {"modes": modes, "items": []}, 21,
                trace=lambda *a: traces.append(a))
            check(allowed is False, f"default on {modes} skips dice")
            check(len(traces) == 1 and traces[0][1] == "intent_router_gate"
                  and "reason=only_meta_narrative_unknown" in traces[0][2],
                  f"default on {modes} dice trace: {traces}")
        for modes in (["attempt"], ["communicate"], ["observe"],
                      ["meta", "attempt"]):
            traces = []
            allowed = gl._intent_route_dice_gate(
                {"modes": modes, "items": []}, 22,
                trace=lambda *a: traces.append(a))
            check(allowed is True, f"default on {modes} allows dice")
            check(traces == [], f"default on {modes} no dice trace: {traces}")

        _set_env("0")
        traces = []
        allowed = gl._intent_route_dice_gate(
            {"modes": ["meta"], "items": []}, 23,
            trace=lambda *a: traces.append(a))
        check(allowed is True, "explicit 0 dice gate allows")
        check(traces == [], f"explicit 0 dice zero trace: {traces}")
    finally:
        _set_env(old_env)


# ======================================================
# 4. entity_scan：缺省 1 仅 meta 跳过；显式 0 旧路径
# ======================================================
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


def _run_scan_hook(ctx, fake):
    old_enabled = getattr(config, "ENTITY_SCAN_ENABLED", _MISSING)
    old_scanner = es.scanner
    try:
        config.ENTITY_SCAN_ENABLED = True
        es.scanner = lambda: fake
        asyncio.run(es.entity_scan_hook(ctx))
    finally:
        if old_enabled is _MISSING:
            try:
                delattr(config, "ENTITY_SCAN_ENABLED")
            except AttributeError:
                pass
        else:
            config.ENTITY_SCAN_ENABLED = old_enabled
        es.scanner = old_scanner


def test_default_on_entity_scan():
    old_env = os.environ.get("INTENT_ROUTER")
    try:
        _set_env(None)
        fake = _FakeScanner()
        ctx = _Ctx("暂停，保存一下", round_no=31)
        _run_scan_hook(ctx, fake)
        check(fake.calls == [], f"default on meta skips scan: {fake.calls}")
        gate = [t for t in ctx.bus.traces if t[1] == "intent_router_gate"]
        check(len(gate) == 1 and "skipped" in gate[0][2]
              and "modes=meta" in gate[0][2]
              and "reason=only_meta" in gate[0][2],
              f"default on meta skip trace: {ctx.bus.traces}")

        fake = _FakeScanner()
        ctx = _Ctx("我推门进去", round_no=32)
        _run_scan_hook(ctx, fake)
        check(len(fake.calls) == 1,
              f"default on attempt scans: {fake.calls}")
        check(not any(t[1] == "intent_router_gate" for t in ctx.bus.traces),
              f"default on attempt no gate trace: {ctx.bus.traces}")

        _set_env("0")
        fake = _FakeScanner()
        ctx = _Ctx("暂停，保存一下", round_no=33)
        _run_scan_hook(ctx, fake)
        check(len(fake.calls) == 1,
              f"explicit 0 scans meta (old path): {fake.calls}")
        check([t[1] for t in ctx.bus.traces] == ["scan"],
              f"explicit 0 only scan trace: {ctx.bus.traces}")
    finally:
        _set_env(old_env)


# ======================================================
# 5. structured_extraction：缺省 1 记录 route 并仅 meta 跳过
# ======================================================
class _Ai:
    def __init__(self):
        self.hidden = []
        self.contexts = []

    def inject_hidden_instruction(self, text, priority=0):
        self.hidden.append((text, priority))

    def inject_context(self, layer, text, priority=0):
        self.contexts.append((layer, text, priority))


class _State:
    def __init__(self, temp=None, round_no=1, forbid_writes=False):
        self.temp = list(temp or [])
        self.entities = []
        self.npc_locations = {}
        self.contents = {}
        self.round_no = round_no
        self.writes = []
        self.events = []
        self.forbid_writes = forbid_writes

    def get_data(self, type_name, key, default=None):
        if type_name == "extraction" and key == "temp":
            return self.temp
        if type_name == "extraction" and key == "contents":
            return self.contents
        if type_name == "npc_location" and key == "locations":
            return self.npc_locations
        return default

    def set_data(self, type_name, key, value, source=""):
        if self.forbid_writes:
            raise AssertionError("on_player_input 不应写 state")
        self.writes.append((type_name, key, value, source))
        if type_name == "extraction" and key == "temp":
            self.temp = value
        elif type_name == "extraction" and key == "contents":
            self.contents = value
        elif type_name == "npc_location" and key == "locations":
            self.npc_locations = value

    def get_round(self):
        return self.round_no

    def list_entities(self, only_world=False):
        return list(self.entities)

    def find_entity_by_name(self, name):
        return None

    def get_events(self, limit=24):
        return []

    def append_event(self, actor, target, action, detail=""):
        self.events.append((actor, target, action, detail))


class _SeCtx:
    def __init__(self, state, round_no=1):
        self.state = state
        self.round_no = round_no
        self.bus = _Bus()
        self.ai = _Ai()


def _pending(name="阿琴", refs=0, round_no=1):
    return {
        "id": "temp_1", "round": round_no, "kind": "pending_entity",
        "name": name, "etype": "npc", "brief": f"{name}（待确认）",
        "status": "pending", "refs": refs,
    }


def test_default_on_structured_extraction():
    old_env = os.environ.get("INTENT_ROUTER")
    old_kp = getattr(config, "KP_READONLY", False)
    try:
        _set_env(None)
        config.KP_READONLY = False

        # 缺省：on_player_input 仅内存记录 route，不写 state
        state = _State(temp=[_pending("阿琴", refs=0, round_no=41)],
                       round_no=41, forbid_writes=True)
        mod = se.StructuredExtraction()
        ctx = _SeCtx(state, round_no=41)
        mod.on_player_input(ctx, "暂停，保存一下")
        check(isinstance(mod._round_route, dict)
              and (mod._round_route or {}).get("modes") == ["meta"],
              f"default on records route in memory: {mod._round_route!r}")
        check(state.writes == [], f"default on no state write: {state.writes}")

        # 缺省：on_round_end 仅 meta → 跳过待确认计数 + trace skipped
        ctx2 = _SeCtx(state, round_no=41)
        mod.on_round_end(ctx2, "阿琴站在门边。", [])
        refs = state.temp[0]["refs"] if state.temp else None
        check(refs == 0, f"default on meta skips pending refs: {state.temp}")
        gate = [t for t in ctx2.bus.traces if t[1] == "intent_router_gate"]
        check(len(gate) == 1 and "skipped" in gate[0][2]
              and "modes=meta" in gate[0][2]
              and "reason=only_meta" in gate[0][2],
              f"default on meta structured skip trace: {ctx2.bus.traces}")

        # 缺省：非 meta 照常计数
        state2 = _State(temp=[_pending("阿琴", refs=0, round_no=42)],
                        round_no=42)
        mod2 = se.StructuredExtraction()
        ctx3 = _SeCtx(state2, round_no=42)
        mod2.on_player_input(ctx3, "我推门进去")
        mod2.on_round_end(ctx3, "阿琴站在门边。", [])
        refs2 = state2.temp[0]["refs"] if state2.temp else None
        check(refs2 == 1, f"default on non-meta counts refs: {state2.temp}")
        check(not any(t[1] == "intent_router_gate" for t in ctx3.bus.traces),
              f"default on non-meta no gate trace: {ctx3.bus.traces}")

        # 显式 0：旧路径（不记 route、不跳、零额外 trace）
        _set_env("0")
        state3 = _State(temp=[_pending("阿琴", refs=0, round_no=43)],
                        round_no=43)
        mod3 = se.StructuredExtraction()
        ctx4 = _SeCtx(state3, round_no=43)
        mod3.on_player_input(ctx4, "暂停，保存一下")
        check(mod3._round_route is None,
              f"explicit 0 no route recorded: {mod3._round_route!r}")
        mod3.on_round_end(ctx4, "阿琴站在门边。", [])
        refs3 = state3.temp[0]["refs"] if state3.temp else None
        check(refs3 == 1, f"explicit 0 counts refs (old path): {state3.temp}")
        check(not any(t[1] == "intent_router_gate" for t in ctx4.bus.traces),
              f"explicit 0 zero extra trace: {ctx4.bus.traces}")
    finally:
        _set_env(old_env)
        config.KP_READONLY = old_kp


# ======================================================
# 6. 源码锚点：默认位为 "1"
# ======================================================
def test_source_default_1():
    for rel in ("engine/game_loop.py", "coc/entity_scan.py",
                "coc/structured_extraction.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        check('INTENT_ROUTER_ENV = "INTENT_ROUTER"' in src,
              f"{rel} env const")
        check("def intent_router_enabled()" in src,
              f"{rel} switch helper")
        check('os.environ.get(INTENT_ROUTER_ENV, "1")' in src,
              f"{rel} default now 1")
        check('os.environ.get(INTENT_ROUTER_ENV, "0")' not in src,
              f"{rel} no default 0 left")


def main():
    for fn in (test_default_on_helpers, test_default_on_game_loop_route,
               test_default_on_take_drop_gate, test_default_on_dice_gate,
               test_default_on_entity_scan,
               test_default_on_structured_extraction,
               test_source_default_1):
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
