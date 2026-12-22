# -*- coding: utf-8 -*-
"""take_item 意图接入 game_loop 测试（2026-12-13）
=================================================


被测接线：``engine.game_loop._maybe_apply_take_intent``（正常轮 fact_checker/
actions 之后、P1 结构邻域构建之前、上下文组装之前调用）——开关 ``TAKE_INTENT``
缺省 1。

覆盖
----
1. 开关判读：缺省 / 1 → 开，显式 0 / 其他非 1 值 → 关（只认 1）；
2. 开关 0：不调 ``intent_api.parse_intent``、不调 ``take_intent.handle_take``、
   零写入、零 trace；
3. 开关 1：场景物品被拿 → PC possessions 增、trace ``take_intent``
   （含 event_id，可回溯 apply 幂等标记）；
4. 非 take 意图：action 但 verb 不在拿取词表 / query 意图 → 不调 handle_take、
   零写入、零 trace；
5. 拿取失败（不在场景）：不炸回合，trace 带 reason 原文；
6. 落地抛异常：不炸回合，trace 带异常类型 + 原文，状态未半写；
7. 整轮 e2e：``build_coc_engine`` + Mock 跑一个正常 IC 轮，「拿起 黄铜钥匙」
   → 回合结束后 possessions 含该 entity_id、round_end.trace 含 take_intent；
8. 接线：``_inject_facts_and_contract`` 在 fact_checker/actions 之后、
   ``assembler.assemble`` 之前调用 helper；P1 结构邻域构建点（原步 2，早于
   fact_checker/take）下移到 take 之后——同轮 P1 读到 take 落地后的结构；
   engine 顶层零 coc import（分层纪律）。
9. 顺序：整轮 e2e 里 P1 构建时 PC possessions 已含
   该物品，P1 文本把它列在【随身】、不再列【在场】（原顺序下 P1 先建、take
   后落，P1 文本滞后于 take）。

运行：``python -X utf8 -B tests/test_take_intent_game.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
只装配 helper + ``StateStore``；不跑完整回合、不联网、不写存档/日志。

宪法依据
--------
· 开关法：TAKE_INTENT 缺省 1、显式 0 关；关态零解析/零写入/零 trace；删除本测试与
  helper 即退场。
· 分工原则：本段只落「已解析的形式意图」，叙事归 AI；测试只验客观是否
  （possessions 增没增、trace 写没写），不验叙事。
· AI 判断权保留：非 take / 拿不到的 target → 不处理，测试锁定「不兜底」。
· 有序度：失败与异常只 trace 不回抛，测试锁定「不炸回合」。
· 完成 = 物理闭环：以 possessions 与 apply 幂等标记证伪「已入栏」，
  不信任单端调用。
· 剃刀原理：纯测试；不新增生产模块/配置；不跑 30、不碰 8000。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.take_intent as take_mod          # noqa: E402  被 helper 调用；测试可替换
import engine.game_loop as game_loop        # noqa: E402  被测接线
import engine.intent_api as intent_api      # noqa: E402  被 helper 调用；测试可替换
from engine.state_store import StateStore   # noqa: E402  造状态（只走既有写口）

RESULTS: list[tuple[str, bool, str]] = []
ENV = game_loop.TAKE_INTENT_ENV
GAME_LOOP_FILE = ROOT / "engine" / "game_loop.py"


# ============================================================
# 基础工具
# ============================================================
def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


class Switch:
    """临时改环境变量；退出时恢复原值（含未设置）。缺省改 ``TAKE_INTENT``。"""

    def __init__(self, value: str | None, env: str = ENV) -> None:
        self.value = value
        self.env = env

    def __enter__(self):
        self.old = os.environ.get(self.env)
        if self.value is None:
            os.environ.pop(self.env, None)
        else:
            os.environ[self.env] = self.value
        return self

    def __exit__(self, *_exc):
        if self.old is None:
            os.environ.pop(self.env, None)
        else:
            os.environ[self.env] = self.old
        return False


class Trace:
    """记录 trace(source, kind, content) 调用（模拟 ModuleBus.trace）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, source: str, kind: str, content: str) -> None:
        self.calls.append((str(source), str(kind), str(content)))


class Spies:
    """替换 ``parse_intent`` / ``handle_take`` 并计数；退出恢复。"""

    def __init__(self) -> None:
        self.parse_calls: list[str] = []
        self.take_calls: list[dict] = []
        self._orig_parse = intent_api.parse_intent
        self._orig_take = take_mod.handle_take

    def __enter__(self):
        orig_parse, orig_take = self._orig_parse, self._orig_take
        parse_calls, take_calls = self.parse_calls, self.take_calls

        def parse_spy(text):
            parse_calls.append(text)
            return orig_parse(text)

        def take_spy(*args, **kwargs):
            take_calls.append({"args": args, "kwargs": kwargs})
            return orig_take(*args, **kwargs)

        intent_api.parse_intent = parse_spy
        take_mod.handle_take = take_spy
        return self

    def __exit__(self, *_exc):
        intent_api.parse_intent = self._orig_parse
        take_mod.handle_take = self._orig_take
        return False


# ------------------------------------------------------------
# 造状态（与 tests/test_take_intent.py 同口径；不装配引擎）
# ------------------------------------------------------------
def add_clock(state: StateStore, place: str) -> None:
    state.register_type("clock")
    now = {"day": 1, "slot": "夜晚"}
    if place:
        now["place"] = place
    state.set_data("clock", "now", now)


def add_place(state: StateStore, name: str) -> str:
    return state.create_entity("place", {"core": {"name": name}})


def add_item(state: StateStore, name: str, *, scene: str = "") -> str:
    data = {"core": {"name": name},
            "placement": {"scene_id": scene} if scene else {}}
    return state.create_entity("item", data)


def add_pc(state: StateStore, possessions: list[str]) -> str:
    return state.create_entity(
        "pc", {"core": {"name": "林久", "possessions": list(possessions)}})


def scene_state(*, place_name: str = "旧宅门厅", item_name: str = "手电筒"):
    """造「当前场景 + 一件 item + PC」的最小状态，返回 (state, ids)。"""
    state = StateStore()
    add_clock(state, place_name)
    pid = add_place(state, place_name)
    item_id = add_item(state, item_name, scene=pid)
    pc_id = add_pc(state, [])
    return state, {"place": pid, "item": item_id, "pc": pc_id}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {}).get("possessions") or [])


def section(text: str, head: str) -> str:
    """取 P1 文本里以 head 开头的那一行（去掉 head）；没有则空串。"""
    for line in (text or "").split("\n"):
        if line.startswith(head):
            return line[len(head):]
    return ""


# ============================================================
# 1. 开关判读
# ============================================================
def test_switch() -> None:
    print("-- 开关判读 --")
    with Switch(None):
        check("缺省未设置 → 开（1）", game_loop.take_intent_enabled() is True)
    with Switch("1"):
        check("显式 1 → 开", game_loop.take_intent_enabled() is True)
    with Switch("0"):
        check("显式 0 → 关（默认开的回退口）", game_loop.take_intent_enabled() is False)
    with Switch("true"):
        check("非 1 值 → 关（只认 1）", game_loop.take_intent_enabled() is False)
    with Switch(""):
        check("空值 → 关（只认 1）", game_loop.take_intent_enabled() is False)
    check("开关 env 名 = TAKE_INTENT（约定）", ENV == "TAKE_INTENT", ENV)


# ============================================================
# 1.5 缺省（不设环境变量）：默认路径真入栏（物理闭环）
# ============================================================
def test_default_on_acquires() -> None:
    print("-- 缺省 1：不设 TAKE_INTENT 仍入栏 --")
    state, ids = scene_state()
    trace = Trace()
    with Switch(None):                      # 显式清除环境变量 = 生产缺省
        result = game_loop._maybe_apply_take_intent(
            state, "林久：拿起 手电筒", 3, trace=trace)

    check("缺省：helper ok/handled/applied 全 True",
          result.get("ok") is True and result.get("handled") is True
          and result.get("applied") is True, str(result))
    check("缺省：PC possessions +1（entity_id）",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids["pc"])))
    check("缺省：trace 一条 take_intent（含 event_id）",
          any(src == "engine" and kind == "take_intent" and "event_id=" in txt
              for src, kind, txt in trace.calls), str(trace.calls))
    check("缺省：apply 幂等标记落账（round=3）",
          (state.get_data("event_apply", result.get("event_id"), None) or {}
           ).get("type") == "acquire_item", str(result))


# ============================================================
# 2. 开关 0：不调 parse_intent / handle_take，零写入零 trace
# ============================================================
def test_switch_off_not_called() -> None:
    print("-- 开关 0：不调 --")
    state, ids = scene_state()
    before = state.snapshot()
    trace = Trace()
    with Spies() as spies:
        with Switch("0"):
            result = game_loop._maybe_apply_take_intent(
                state, "林久：拿起 手电筒", 3, trace=trace)

    check("开关 0：helper 返回 {}（未解析）", result == {}, str(result))
    check("开关 0：parse_intent 零调用", spies.parse_calls == [], str(spies.parse_calls))
    check("开关 0：handle_take 零调用", spies.take_calls == [], str(spies.take_calls))
    check("开关 0：零 trace", trace.calls == [], str(trace.calls))
    check("开关 0：状态零写入（快照逐项相等）", state.snapshot() == before)
    check("开关 0：物品栏未变", possessions_of(state, ids["pc"]) == [],
          str(possessions_of(state, ids["pc"])))


# ============================================================
# 3. 开关 1：场景物品入栏 + trace
# ============================================================
def test_switch_on_acquires() -> None:
    print("-- 开关 1：场景物品入栏 + trace --")
    state, ids = scene_state()
    trace = Trace()
    with Switch("1"):
        result = game_loop._maybe_apply_take_intent(
            state, "林久：拿起 手电筒", 3, trace=trace)

    check("开关 1：ok=True / handled=True / applied=True",
          result.get("ok") is True and result.get("handled") is True
          and result.get("applied") is True, str(result))
    check("开关 1：PC possessions +1（entity_id）",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids["pc"])))
    check("开关 1：trace 一条 take_intent（含 event_id）",
          any(src == "engine" and kind == "take_intent" and "event_id=" in txt
              for src, kind, txt in trace.calls), str(trace.calls))
    marker = state.get_data("event_apply", result.get("event_id"), None) or {}
    check("开关 1：apply 幂等标记落账（可回溯，round=3）",
          marker.get("type") == "acquire_item" and marker.get("round") == 3,
          str(marker))

    # 已持有再拿 → 不重复入栏，trace skip reason（不是失败）
    trace2 = Trace()
    with Switch("1"):
        again = game_loop._maybe_apply_take_intent(
            state, "林久：拿起 手电筒", 4, trace=trace2)
    check("开关 1：已持有 no-op（already_owned / 不重复入栏）",
          again.get("ok") is True and again.get("applied") is False
          and again.get("reason") == "already_owned"
          and possessions_of(state, ids["pc"]) == [ids["item"]], str(again))
    check("开关 1：no-op 也 trace（reason 原文可见）",
          any("already_owned" in txt for _s, _k, txt in trace2.calls),
          str(trace2.calls))


# ============================================================
# 4. 非 take 意图：不调 handle_take、零写入
# ============================================================
def test_non_take_not_called() -> None:
    print("-- 非 take 意图：不调 --")
    state, ids = scene_state()
    before = state.snapshot()
    cases = [
        ("林久：查看 手电筒", "action + 非 take 动词（查看）"),
        ("林久：打开 抽屉", "action + 非 take 动词（打开）"),
        ("这里有什么？", "query 意图"),
        ("// 这段剧情有点慢", "ooc 意图"),
    ]
    for text, label in cases:
        trace = Trace()
        with Spies() as spies:
            with Switch("1"):
                result = game_loop._maybe_apply_take_intent(state, text, 5, trace=trace)
        check(f"{label}：不调 handle_take", spies.take_calls == [],
              str(spies.take_calls))
        check(f"{label}：零 trace", trace.calls == [], str(trace.calls))
        check(f"{label}：零写入", result == {} and state.snapshot() == before,
              f"result={result}")
    check("非 take：物品栏仍空", possessions_of(state, ids["pc"]) == [],
          str(possessions_of(state, ids["pc"])))


# ============================================================
# 5. 拿取失败：不炸回合，trace reason
# ============================================================
def test_take_failure_not_fatal() -> None:
    print("-- 拿取失败不炸 --")
    state, ids = scene_state()
    before = state.snapshot()
    trace = Trace()
    raised = None
    try:
        with Switch("1"):
            result = game_loop._maybe_apply_take_intent(
                state, "林久：拿起 不存在的枪", 6, trace=trace)
    except BaseException as exc:        # noqa: BLE001 - 测试判据：不得有异常逃出
        raised = exc

    check("不在场景：helper 不向上抛", raised is None,
          f"raised={type(raised).__name__ if raised else None}")
    check("不在场景：ok=False / handled=True / applied=False",
          result.get("ok") is False and result.get("handled") is True
          and result.get("applied") is False, str(result))
    check("不在场景：trace 带 reason 原文（item_not_in_scene）",
          any("item_not_in_scene" in txt for _s, _k, txt in trace.calls),
          str(trace.calls))
    check("不在场景：状态未被半写", state.snapshot() == before)
    check("不在场景：物品栏仍空", possessions_of(state, ids["pc"]) == [],
          str(possessions_of(state, ids["pc"])))


# ============================================================
# 6. 落地抛异常：不炸回合，trace 类型 + 原文
# ============================================================
def test_take_exception_not_fatal() -> None:
    print("-- 落地异常不炸 --")
    state, ids = scene_state()
    before = state.snapshot()
    trace = Trace()
    original = take_mod.handle_take
    raised = None

    def boom(*_args, **_kwargs):
        raise RuntimeError("take-boom-原文")

    take_mod.handle_take = boom
    try:
        with Switch("1"):
            result = game_loop._maybe_apply_take_intent(
                state, "林久：拿起 手电筒", 7, trace=trace)
    except BaseException as exc:        # noqa: BLE001 - 测试判据：不得有异常逃出
        raised = exc
    finally:
        take_mod.handle_take = original

    check("落地异常：helper 不向上抛（回合可继续）",
          raised is None and result == {},
          f"raised={type(raised).__name__ if raised else None} result={result}")
    check("落地异常：trace 一条 warn，含类型 + 原文",
          len(trace.calls) == 1
          and trace.calls[0][0] == "engine" and trace.calls[0][1] == "warn"
          and "RuntimeError" in trace.calls[0][2]
          and "take-boom-原文" in trace.calls[0][2],
          str(trace.calls))
    check("落地异常：状态未被半写", state.snapshot() == before)
    check("落地异常：物品栏仍空", possessions_of(state, ids["pc"]) == [],
          str(possessions_of(state, ids["pc"])))


# ============================================================
# 7. 整轮 e2e：开关 1 真回合里入栏 + trace（物理闭环）
# ============================================================
def test_full_round_take() -> None:
    """build_coc_engine + Mock 跑一个正常 IC 轮：输入「拿起 黄铜钥匙」。

    判据（可证伪）：回合结束后 PC possessions 含该 item 的 entity_id，
    round_end.trace 里有 ``take_intent``；本函数**不设 TAKE_INTENT**（走缺省 1
    的生产路径）；开关 0 的同一剧本在同批测试（test_switch_off_not_called +
    既有 19/19 回合测试）证零调用。
    """
    print("-- 整轮 e2e：开关 1 入栏 --")
    import asyncio
    import tempfile

    from config import ERROR_HINTS
    from engine.llm_client import LLMClient
    from coc import coc_mock, content_sampling, inventory
    from coc.assembly import build_coc_engine
    from coc.module_registry import MODULE_CLASSES

    async def _run(tmp_saves: str):
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=ERROR_HINTS,
                          sample_hooks=(content_sampling.log_content_sample,)),
            saves_dir=tmp_saves,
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
                       "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50},
        })
        # 清掉 new_game seed 的初始 place/clock.place/scene.active，
        # 归零到旧测试前提（新局无场景），再由本 fixture 指定当前场景。
        for _ent in list(engine.state.list_entities(only_world=False)):
            if _ent.get("type") == "place":
                engine.state.delete_entity(_ent["id"])
        if "clock" in engine.state.list_types():
            _now = dict(engine.state.get_data("clock", "now", {}) or {})
            _now.pop("place", None)
            engine.state.set_data("clock", "now", _now, source="test_fixture")
        if "scene" in engine.state.list_types():
            engine.state.clear_data("scene", source="test_fixture")
        # 造当前场景（clock.now.place → place 实体；与 handle_take 同源口径）
        place_id = engine.state.create_entity(
            "place", {"core": {"name": "旧宅门厅"}}, source="test_fixture")
        engine.state.register_type("clock")
        _now = dict(engine.state.get_data("clock", "now", {}) or {})
        _now["place"] = "旧宅门厅"
        engine.state.set_data("clock", "now", _now)
        from coc import entity_scan as _entity_scan
        _entity_scan.set_scene_active(engine.state, place_id, round_no=0)
        scene_id, scene_name = take_mod._current_scene(engine.state)
        check("整轮：fixture 当前场景 = 新建 place", scene_id == place_id,
              f"scene={scene_id!r} place={place_id!r}")
        item_id = engine.state.create_entity(
            "item", {"core": {"name": "黄铜钥匙"},
                     "placement": {"scene_id": scene_id or scene_name}},
            source="test_fixture")
        # 回合入口会 restore 存档快照 → fixture 先落进会话存档（否则会被读档覆盖）
        _sess = engine.sessions.load(sid)
        engine.sessions.save(
            sid,
            state_snapshot=engine.state.snapshot(),
            history=_sess.get("history") or [],
            switches=_sess.get("switches") or {},
            meta=_sess.get("meta") or {},
            display=_sess.get("display") or [],
        )

        # 顺序观测：包住 engine.neighborhood.build_neighborhood（P1 构建点），
        # 记录「构建那一刻」的 PC possessions 与产出的 P1 文本——用可证伪的
        # 物理事实判「P1 构建前已 take」，不靠源码行号顺序自证。
        import engine.neighborhood as _nb_mod
        _built: dict = {}
        _orig_nb = _nb_mod.build_neighborhood

        def _nb_spy(state):
            text = _orig_nb(state)
            _built["text"] = text
            _pc = next((e for e in state.list_entities()
                        if e.get("type") == "pc"), None) or {}
            _built["poss"] = list(
                ((_pc.get("data") or {}).get("core") or {}).get("possessions") or [])
            return text

        events: list[dict] = []
        _nb_mod.build_neighborhood = _nb_spy
        try:
            with Switch(None), Switch("1", env="NEIGHBORHOOD"):
                async for ev in engine.process_round(sid, "拿起 黄铜钥匙"):
                    events.append(ev)
        finally:
            _nb_mod.build_neighborhood = _orig_nb
        trace: list[dict] = []
        for ev in events:
            if ev.get("type") == "round_end":
                trace = list(ev.get("trace") or [])
        pc = next(e for e in engine.state.list_entities() if e.get("type") == "pc")
        return (inventory.ids(pc), item_id, trace,
                [e.get("type") for e in events], _built)

    with tempfile.TemporaryDirectory(prefix="take-e2e-",
                                     ignore_cleanup_errors=True) as tmp_saves:
        owned, item_id, trace, kinds, built = asyncio.run(_run(tmp_saves))

    check("整轮：回合正常收尾（有 done）", "done" in kinds, str(kinds[:12]))
    check("整轮：PC possessions 含该 item entity_id",
          item_id in owned, f"owned={owned} item={item_id}")
    check("整轮：round_end.trace 含 take_intent（带 event/target）",
          any(t.get("module") == "engine" and t.get("event") == "take_intent"
              and "黄铜钥匙" in str(t.get("detail") or "")
              for t in trace),
          str([t for t in trace if t.get("event") == "take_intent"])[:300])
    # —— 顺序（P1 构建前已 take；P1 同轮不再把已入栏物品列在场景）——
    _p1_text = built.get("text") or ""
    check("整轮：P1 构建时 take 已落地（possessions 含该 item）",
          item_id in (built.get("poss") or []),
          f"poss={built.get('poss')} item={item_id}")
    check("整轮：同轮 P1 文本非空（构建点确实跑到）", bool(_p1_text),
          _p1_text[:100])
    check("整轮：同轮 P1 把已入栏物品列在【随身】、不再列【在场】",
          "黄铜钥匙" in section(_p1_text, "【随身】")
          and "黄铜钥匙" not in section(_p1_text, "【在场】"),
          f"在场={section(_p1_text, '【在场】')!r} "
          f"随身={section(_p1_text, '【随身】')!r}")


# ============================================================
# 8. 接线与分层
# ============================================================
def test_wiring() -> None:
    print("-- 接线 --")
    src = GAME_LOOP_FILE.read_text(encoding="utf-8")
    call = "_maybe_apply_take_intent(\n"
    fact = src.find("self.fact_checker.check(")
    call_idx = src.find(call)
    assemble = src.find("messages = self.assembler.assemble(history, _llm_input)")
    check("源码含 helper 调用（唯一一处调用点）", src.count(call) == 1,
          f"count={src.count(call)}")
    check("调用位置在 fact_checker 之后、assembler.assemble 之前",
          -1 < fact < call_idx < assemble,
          f"fact={fact} call={call_idx} assemble={assemble}")
    # P1 结构邻域（原步 2，早于 fact_checker/take）下移到 take 之后：
    # 源码顺序 = fact_checker → take → P1 构建 → assembler.assemble。
    p1 = src.find("from engine.neighborhood import build_neighborhood")
    _p1_switch = 'if str(os.environ.get("NEIGHBORHOOD", "0")).strip() == "1":'
    check("P1 结构邻域构建点唯一（NEIGHBORHOOD 开关块仅一处）",
          src.count(_p1_switch) == 1, f"count={src.count(_p1_switch)}")
    check("顺序：fact_checker → take → P1 构建 → assembler.assemble",
          -1 < fact < call_idx < p1 < assemble,
          f"fact={fact} take={call_idx} p1={p1} assemble={assemble}")
    check("helper 关态早退（显式 0；缺省 1 不再早退）",
          "if not take_intent_enabled():" in src
          and 'os.environ.get(TAKE_INTENT_ENV, "1")' in src,
          "")

    # 分层纪律：engine/ 顶层零 coc import（take_intent 只在开关内局部 import）
    top_coc = re.findall(r"^(?:from|import)\s+coc\b", src, flags=re.M)
    local_import = src.find("from coc.take_intent import")
    check("engine/game_loop.py 顶层零 coc import（局部 import 在 helper 内）",
          top_coc == [] and -1 < src.find("def _maybe_apply_take_intent(") < local_import,
          f"top={top_coc} local={local_import}")
    check("不 import main（测试/接线都不走入口脚本）",
          "import main" not in src and "main" not in sys.modules,
          str([m for m in sys.modules if m == "main"]))


def main() -> int:
    print("take_item 意图接入 game_loop：")
    test_switch()
    test_default_on_acquires()
    test_switch_off_not_called()
    test_switch_on_acquires()
    test_non_take_not_called()
    test_take_failure_not_fatal()
    test_take_exception_not_fatal()
    test_full_round_take()
    test_wiring()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
