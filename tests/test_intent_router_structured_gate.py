"""意图路由接 structured_extraction 门控测试。

覆盖：INTENT_ROUTER=1 且本轮路由仅 meta → on_round_end 跳过待确认/内容处理并
      trace skipped；attempt/observe/communicate/narrative/unknown（含混合）→
      照常；INTENT_ROUTER=0 → 不调路由、不跳、零额外 trace，旧路径不变；
      on_player_input 仅内存记录 route、不写 state；路由异常照常处理；
      其他轮末工作（NPC 交流轮、临时记忆到期）照常；纯函数判定 / 源码接线。

运行：python -X utf8 -B tests/test_intent_router_structured_gate.py
"""
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from coc import intent_router as ir  # noqa: E402
from coc import structured_extraction as se  # noqa: E402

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


class _Bus:
    def __init__(self):
        self.traces = []

    def trace(self, module, event, detail=""):
        self.traces.append((module, event, detail))


class _Ai:
    def __init__(self):
        self.hidden = []
        self.contexts = []

    def inject_hidden_instruction(self, text, priority=0):
        self.hidden.append((text, priority))

    def inject_context(self, layer, text, priority=0):
        self.contexts.append((layer, text, priority))


class _State:
    """最小 state 替身：只暴露 on_player_input/on_round_end 实际读写的面。"""

    def __init__(self, temp=None, entities=None, npc_locations=None,
                 round_no=1, forbid_writes=False):
        self.temp = list(temp or [])
        self.entities = list(entities or [])
        self.npc_locations = dict(npc_locations or {})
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

    def create_entity(self, etype, data, scene_only=False, source=""):
        eid = f"{etype}_99"
        self.entities.append({"id": eid, "type": etype, "data": data,
                              "scene_only": scene_only})
        return eid

    def add_tag(self, entity_id, tag, source=""):
        pass

    def append_event(self, actor, target, action, detail=""):
        self.events.append((actor, target, action, detail))

    def write_foundation(self, key, value, source="", layer="global"):
        if self.forbid_writes:
            raise AssertionError("on_player_input 不应写 state")
        self.writes.append(("world_foundation", key, value, source))


class _Ctx:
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


def _writes_extraction(state):
    return [w for w in state.writes if w[0] == "extraction" and w[1] == "temp"]


def _run_round(mod, text, ai_text, round_no, state, ai_text_tool_calls=None):
    ctx = _Ctx(state, round_no=round_no)
    mod.on_player_input(ctx, text)
    mod.on_round_end(ctx, ai_text, ai_text_tool_calls or [])
    return ctx


def _with_kp_writable():
    return getattr(config, "KP_READONLY", False)


def _restore_kp(old):
    config.KP_READONLY = old


# ======================================================
# 1. 纯函数：仅 meta 才跳过
# ======================================================
def test_route_decision():
    for text in ("暂停", "暂停，保存一下", "保存", "规则是什么？"):
        r = ir.route_intent(text)
        check(r["modes"] == ["meta"], f"meta route {text}: {r}")
        check(se._intent_route_is_meta_only(r) is True,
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
        check(se._intent_route_is_meta_only(r) is False,
              f"non-meta False {text}: {r}")

    mixed = ir.route_intent("暂停，我推门进去")
    check("meta" in mixed["modes"] and "attempt" in mixed["modes"],
          f"mixed route: {mixed}")
    check(se._intent_route_is_meta_only(mixed) is False,
          "mixed meta+attempt -> False")

    check(se._intent_route_is_meta_only(
        {"modes": ["meta", "meta"], "items": []}) is True,
        "duplicate meta -> True")
    check(se._intent_route_is_meta_only(
        {"modes": [], "items": [{"mode": "meta"}]}) is True,
        "items fallback meta -> True")
    check(se._intent_route_is_meta_only(
        {"modes": [], "items": [{"mode": "attempt"}]}) is False,
        "items fallback attempt -> False")
    for bad in (None, {}, [], "meta", 1):
        check(se._intent_route_is_meta_only(bad) is False,
              f"bad route_result -> False: {bad!r}")
    check(se._intent_route_is_meta_only({"modes": []}) is False,
          "empty modes -> False")


# ======================================================
# 2. on_player_input：INTENT_ROUTER=1 仅内存记录 route，不写 state
# ======================================================
def test_player_input_route_memory_only():
    old_env = os.environ.get("INTENT_ROUTER")
    old_kp = _with_kp_writable()
    try:
        config.KP_READONLY = False
        _set_env("1")
        state = _State(temp=[_pending("阿琴", refs=0, round_no=3)],
                       round_no=3, forbid_writes=True)
        mod = se.StructuredExtraction()
        ctx = _Ctx(state, round_no=3)
        mod.on_player_input(ctx, "暂停，保存一下")
        check(isinstance(mod._round_route, dict),
              f"route recorded in memory: {mod._round_route!r}")
        check((mod._round_route or {}).get("modes") == ["meta"],
              f"recorded route meta: {mod._round_route!r}")
        check(state.writes == [], f"route does not write state: {state.writes}")
        check(not any(t[1] == "intent_router_gate" for t in ctx.bus.traces),
              f"on_player_input adds no gate trace: {ctx.bus.traces}")
    finally:
        _set_env(old_env)
        _restore_kp(old_kp)


# ======================================================
# 3. INTENT_ROUTER=1：仅 meta → 跳过待确认/内容处理 + trace skipped
# ======================================================
def test_meta_skips_pending():
    old_env = os.environ.get("INTENT_ROUTER")
    old_kp = _with_kp_writable()
    old_route = ir.route_intent
    try:
        config.KP_READONLY = False
        _set_env("1")
        for round_no, text in enumerate(("暂停，保存一下", "暂停", "保存", "规则是什么？"),
                                         start=10):
            state = _State(temp=[_pending("阿琴", refs=0, round_no=round_no)],
                           round_no=round_no)
            mod = se.StructuredExtraction()
            ctx = _Ctx(state, round_no=round_no)
            mod.on_player_input(ctx, text)
            check((mod._round_route or {}).get("modes") == ["meta"],
                  f"meta recorded {text}: {mod._round_route!r}")
            # 轮末不再调用路由（用异常探针确认消费的是 on_player_input 的记录）
            ir.route_intent = lambda _t: (_ for _ in ()).throw(
                AssertionError("on_round_end 不应再调 route_intent"))
            try:
                mod.on_round_end(ctx, "阿琴站在门边。", [])
            finally:
                ir.route_intent = old_route
            refs = state.temp[0]["refs"] if state.temp else None
            check(refs == 0, f"meta skips pending refs ({text}): {state.temp}")
            check(not any(w[1] == "temp" for w in state.writes),
                  f"meta skips pending state write ({text}): {state.writes}")
            gate = [t for t in ctx.bus.traces
                    if t[1] == "intent_router_gate"]
            check(len(gate) == 1, f"meta one gate trace ({text}): {gate}")
            src, kind, msg = gate[0]
            check(src == "structured_extraction"
                  and kind == "intent_router_gate",
                  f"meta trace source/kind ({text}): {gate}")
            check("skipped" in msg and "modes=meta" in msg
                  and "reason=only_meta" in msg,
                  f"meta trace text ({text}): {msg}")
            check(f"round={round_no}" in msg,
                  f"meta trace round ({text}): {msg}")
    finally:
        ir.route_intent = old_route
        _set_env(old_env)
        _restore_kp(old_kp)


# ======================================================
# 4. INTENT_ROUTER=1：其他模式照常（待确认计数/升级路径不跳）
# ======================================================
def test_non_meta_runs():
    old_env = os.environ.get("INTENT_ROUTER")
    old_kp = _with_kp_writable()
    try:
        config.KP_READONLY = False
        _set_env("1")
        cases = (
            ("我推门进去", "attempt"),
            ("我看抽屉", "observe"),
            ("我问老周昨晚去了哪", "communicate"),
            ("外面下起了雨。", "narrative"),
            ("？？？", "unknown"),
            ("暂停，我推门进去", "attempt"),
        )
        for round_no, (text, mode) in enumerate(cases, start=20):
            state = _State(temp=[_pending("阿琴", refs=0, round_no=round_no)],
                           round_no=round_no)
            mod = se.StructuredExtraction()
            ctx = _run_round(mod, text, "阿琴站在门边。", round_no, state)
            r = ir.route_intent(text)
            check(mode in r["modes"], f"route contains {mode}: {r}")
            refs = state.temp[0]["refs"] if state.temp else None
            check(refs == 1, f"non-meta counts refs ({mode} {text}): "
                             f"{state.temp}")
            check(not any(t[1] == "intent_router_gate"
                          for t in ctx.bus.traces),
                  f"non-meta no gate trace ({mode}): {ctx.bus.traces}")
    finally:
        _set_env(old_env)
        _restore_kp(old_kp)


# ======================================================
# 4b. meta 跳过待确认升级与内容改挂；非 meta 照常升级/改挂
# ======================================================
def test_meta_skips_upgrade_and_content_remap():
    old_env = os.environ.get("INTENT_ROUTER")
    old_kp = _with_kp_writable()
    try:
        config.KP_READONLY = False
        _set_env("1")
        for text, expect_upgrade in (("暂停，保存一下", False),
                                     ("我推门进去", True)):
            round_no = 31 if not expect_upgrade else 32
            state = _State(
                temp=[_pending("黄铜钥匙", refs=1, round_no=round_no)],
                round_no=round_no,
            )
            state.temp[0]["etype"] = "item"
            state.contents = {"cont_1": {
                "content_id": "cont_1", "entity_id": "temp_1",
                "entity_name": "黄铜钥匙", "content_type": "other",
                "content_data": "刻字", "discovered_round": 1,
                "status": "active",
            }}
            mod = se.StructuredExtraction()
            ctx = _run_round(mod, text, "黄铜钥匙静静躺着。", round_no, state)
            pend = [t for t in state.temp if t.get("kind") == "pending_entity"]
            ent = next((e for e in state.entities
                        if e.get("type") == "item"), None)
            content_eid = state.contents["cont_1"]["entity_id"]
            if expect_upgrade:
                check(pend == [], f"non-meta upgrades pending: {state.temp}")
                check(ent is not None and ent["id"] == "item_99",
                      f"non-meta creates entity: {state.entities}")
                check(content_eid == "item_99",
                      f"non-meta remaps content to new entity: {content_eid}")
                check(not any(t[1] == "intent_router_gate"
                              for t in ctx.bus.traces),
                      f"non-meta no skip trace: {ctx.bus.traces}")
            else:
                check(len(pend) == 1 and pend[0]["refs"] == 1,
                      f"meta does not count refs: {state.temp}")
                check(ent is None, f"meta does not upgrade: {state.entities}")
                check(content_eid == "temp_1",
                      f"meta does not remap content: {content_eid}")
                check(any(t[1] == "intent_router_gate"
                          and "skipped" in t[2] for t in ctx.bus.traces),
                      f"meta skip trace: {ctx.bus.traces}")
    finally:
        _set_env(old_env)
        _restore_kp(old_kp)


# ======================================================
# 5. INTENT_ROUTER=1：meta 跳过只跳待确认/内容，其他轮末工作照常
# ======================================================
def test_meta_other_round_end_work_still_runs():
    old_env = os.environ.get("INTENT_ROUTER")
    old_kp = _with_kp_writable()
    try:
        config.KP_READONLY = False
        _set_env("1")
        round_no = 50
        state = _State(
            temp=[
                _pending("阿琴", refs=0, round_no=round_no),
                {"id": "note_1", "round": 0, "kind": "观察",
                 "text": "过期便签", "refs": 0},
            ],
            entities=[{"id": "npc_1", "type": "npc", "scene_only": False,
                       "data": {"core": {"name": "老周"}}}],
            npc_locations={"npc_1": {"npc_id": "npc_1", "status": "nearby",
                                      "last_interact_round": 1}},
            round_no=round_no,
        )
        mod = se.StructuredExtraction()
        ctx = _run_round(mod, "暂停，保存一下", "阿琴站在门边。老周也来了。",
                         round_no, state)
        pend = [t for t in state.temp if t.get("kind") == "pending_entity"]
        check(len(pend) == 1 and pend[0]["refs"] == 0,
              f"meta skips pending refs while keeping entry: {state.temp}")
        check(not any(t.get("kind") != "pending_entity" for t in state.temp),
              f"meta still expires temp notes: {state.temp}")
        check(state.npc_locations["npc_1"]["last_interact_round"] == round_no,
              f"meta still updates NPC last_interact: {state.npc_locations}")
        gate = [t for t in ctx.bus.traces if t[1] == "intent_router_gate"]
        check(len(gate) == 1 and "skipped" in gate[0][2],
              f"meta skip trace present: {ctx.bus.traces}")
        check(any(t[1] == "expire" for t in ctx.bus.traces),
              f"temp expire trace still present: {ctx.bus.traces}")
    finally:
        _set_env(old_env)
        _restore_kp(old_kp)


# ======================================================
# 6. INTENT_ROUTER=0：旧路径不变（不调路由、不跳、零额外 trace）
# ======================================================
def test_switch_off_old_path():
    old_env = os.environ.get("INTENT_ROUTER")
    old_kp = _with_kp_writable()
    old_route = ir.route_intent
    try:
        config.KP_READONLY = False
        calls = {"n": 0}

        def _spy(text):
            calls["n"] += 1
            return {"items": [], "modes": ["meta"]}

        ir.route_intent = _spy
        for value in ("0", "false", "", "2"):
            _set_env(value)
            check(se.intent_router_enabled() is False,
                  f"switch off {value!r}")
            state = _State(temp=[_pending("阿琴", refs=0, round_no=5)],
                           round_no=5)
            mod = se.StructuredExtraction()
            ctx = _run_round(mod, "暂停，保存一下", "阿琴站在门边。", 5, state)
            check(calls["n"] == 0, f"switch off route zero calls: {calls['n']}")
            check(mod._round_route is None,
                  f"switch off route not recorded: {mod._round_route!r}")
            refs = state.temp[0]["refs"] if state.temp else None
            check(refs == 1, f"switch off old path counts refs {value!r}: "
                             f"{state.temp}")
            check(not any(t[1] == "intent_router_gate"
                          for t in ctx.bus.traces),
                  f"switch off zero gate trace {value!r}: {ctx.bus.traces}")

        # 开关 1 复测：spy 被调用一次（meta → 跳过）
        _set_env("1")
        state = _State(temp=[_pending("阿琴", refs=0, round_no=6)],
                       round_no=6)
        mod = se.StructuredExtraction()
        ctx = _run_round(mod, "暂停，保存一下", "阿琴站在门边。", 6, state)
        check(calls["n"] == 1, f"switch on route one call: {calls['n']}")
        refs = state.temp[0]["refs"] if state.temp else None
        check(refs == 0, f"switch on spy meta skips refs: {state.temp}")
        check(any(t[1] == "intent_router_gate" for t in ctx.bus.traces),
              f"switch on spy meta skips with trace: {ctx.bus.traces}")

        # 空白包裹的 1 仍算开（与 game_loop / entity_scan 同口径）
        _set_env(" 1 ")
        check(se.intent_router_enabled() is True,
              "switch whitespace 1 on")
    finally:
        ir.route_intent = old_route
        _set_env(old_env)
        _restore_kp(old_kp)


# ======================================================
# 7. 路由异常 → 照常处理 + trace router_failed（不阻断）
# ======================================================
def test_route_exception_falls_through():
    old_env = os.environ.get("INTENT_ROUTER")
    old_kp = _with_kp_writable()
    old_route = ir.route_intent
    try:
        config.KP_READONLY = False
        _set_env("1")

        def _boom(text):
            raise RuntimeError("route-boom-原文-7")

        ir.route_intent = _boom
        state = _State(temp=[_pending("阿琴", refs=0, round_no=9)],
                       round_no=9)
        mod = se.StructuredExtraction()
        ctx = _Ctx(state, round_no=9)
        mod.on_player_input(ctx, "暂停，保存一下")
        check(mod._round_route is None, "route exception leaves no route")
        gate = [t for t in ctx.bus.traces if t[1] == "intent_router_gate"]
        check(len(gate) == 1, f"route exception one trace: {gate}")
        src, kind, msg = gate[0]
        check(src == "structured_extraction"
              and kind == "intent_router_gate",
              f"route exception trace source/kind: {gate}")
        check("router_failed" in msg and "round=9" in msg,
              f"route exception trace text: {msg}")
        check("route-boom-原文-7" in msg,
              f"route exception original text: {msg}")
        mod.on_round_end(ctx, "阿琴站在门边。", [])
        refs = state.temp[0]["refs"] if state.temp else None
        check(refs == 1, f"route exception still processes pending: "
                         f"{state.temp}")
        check(not any(t[1] == "intent_router_gate"
                      and "skipped" in t[2] for t in ctx.bus.traces),
              f"route exception no skipped trace: {ctx.bus.traces}")
    finally:
        ir.route_intent = old_route
        _set_env(old_env)
        _restore_kp(old_kp)


# ======================================================
# 8. 源码接线 / 开关默认
# ======================================================
def test_wiring_source():
    src = (ROOT / "coc" / "structured_extraction.py").read_text(encoding="utf-8")
    check('INTENT_ROUTER_ENV = "INTENT_ROUTER"' in src, "env const")
    check("def intent_router_enabled()" in src, "switch helper")
    check('os.environ.get(INTENT_ROUTER_ENV, "1")' in src,
          "default now 1")
    check("def _intent_route_is_meta_only(" in src, "decision helper")
    check("from coc.intent_router import route_intent" in src,
          "router called lazily")
    check("if intent_router_enabled():" in src, "gate guarded by switch")
    check("intent_router_gate" in src, "skip trace kind present")
    check("skipped " in src and "reason=only_meta" in src,
          "skip trace body present")
    check(src.count("from coc.intent_router import route_intent") == 1,
          "router import unique")
    check("self._round_route = route_intent(text)" in src,
          "route recorded in memory")
    check("self._round_route = None" in src, "route per-round reset")
    # 门控在待确认引用计数之前
    gate_pos = src.index("if not _skip_meta:")
    count_pos = src.index("self._count_references(ctx, ai_text)")
    check(gate_pos < count_pos, "gate before pending/count")
    # 路由记录在 KP_READONLY 早退之前（开关1时仍记录本轮 route）；
    # 从 on_player_input 定义之后取位置（on_register 里另有一处 KP_READONLY 分支）。
    input_pos = src.index("def on_player_input(")
    route_pos = src.index("if intent_router_enabled():", input_pos)
    kp_pos = src.index("if config.kp_write_tools_off():", input_pos)
    check(route_pos < kp_pos, "route recorded before KP readonly early return")


def main():
    for fn in (test_route_decision, test_player_input_route_memory_only,
               test_meta_skips_pending, test_non_meta_runs,
               test_meta_skips_upgrade_and_content_remap,
               test_meta_other_round_end_work_still_runs,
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
