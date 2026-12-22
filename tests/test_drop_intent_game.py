# -*- coding: utf-8 -*-
"""drop_item 意图接入 game_loop 测试
=================================================


被测接线：``engine.game_loop._maybe_apply_drop_intent``（正常轮 fact_checker/
actions 之后、P1 结构邻域构建之前、上下文组装之前调用）——开关 ``DROP_INTENT``
缺省 1（显式 0 仍关）；与 take 同一位置解析，同一输入只落一个。

覆盖
----
1. 开关判读：缺省 / 1 → 开，显式 0 / 其他非 1 值 → 关（只认 1）；
2. 缺省 1：场景物品先 take 再 drop → 场景恢复（possessions 0、placement 回
   scene、owner_kind=scene），trace ``drop_intent``；
3. 开关 0：不调 ``intent_api.parse_intent``、不调 ``drop_intent.handle_drop``、
   零写入、零 trace；
4. 未持有：drop 不在物品栏里的东西 → ``not_owned`` 拒绝、零写入、trace 带原文；
5. 非 drop：action 但 verb 不在放下词表 / query / ooc / clarify → 不调
   ``handle_drop``、零写入、零 trace；
6. 失败不炸：落地抛异常 → 不炸回合、trace 类型 + 原文、状态未半写；
7. take/drop 互斥：两张词表无交集；take 已 handled 的输入不再进 drop
   （``reason=take_handled``）；drop 输入不调 handle_take；
8. 整轮 e2e：``build_coc_engine`` + Mock 跑两轮（「拿起 黄铜钥匙」→「放下
   黄铜钥匙」），回合结束后物品栏空、坐标回场景、trace 分别落 take/drop；
9. 接线：drop helper 唯一调用点、顺序（fact_checker → take → drop → P1 →
   assemble）、关态早退、engine 顶层零 coc import。

运行：``python -X utf8 -B tests/test_drop_intent_game.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）
只装配 helper + ``StateStore``；e2e 用 Mock 后端，不联网、不写存档/日志。

宪法依据
--------
· 开关法：DROP_INTENT 缺省 1、显式 0 关；关态零解析/零写入/零 trace；删除本测试与
  helper 即退场。
· 分工原则：本段只落「已解析的形式意图」，叙事归 AI；测试只验客观是否
  （possessions 减没减、坐标回没回场景、trace 写没写），不验叙事。
· AI 判断权保留：非 drop / 未持有的 target → 不处理、不兜底，测试锁定「拒绝」。
· 有序度：失败与异常只 trace 不回抛，测试锁定「不炸回合」。
· 完成 = 物理闭环：以 possessions / placement / 实体仍在证伪「已放下」，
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

import coc.drop_intent as drop_mod          # noqa: E402  被 helper 调用；测试可替换
import coc.take_intent as take_mod          # noqa: E402  被 helper 调用；测试可替换
import engine.game_loop as game_loop        # noqa: E402  被测接线
import engine.intent_api as intent_api      # noqa: E402  被 helper 调用；测试可替换
from engine.state_store import StateStore   # noqa: E402  造状态（只走既有写口）

RESULTS: list[tuple[str, bool, str]] = []
ENV = game_loop.DROP_INTENT_ENV
GAME_LOOP_FILE = ROOT / "engine" / "game_loop.py"


# ============================================================
# 基础工具
# ============================================================
def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


class Switch:
    """临时改环境变量；退出时恢复原值（含未设置）。缺省改 ``DROP_INTENT``。"""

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
    """替换 ``parse_intent`` / ``handle_take`` / ``handle_drop`` 并计数；退出恢复。"""

    def __init__(self) -> None:
        self.parse_calls: list[str] = []
        self.take_calls: list[dict] = []
        self.drop_calls: list[dict] = []
        self._orig_parse = intent_api.parse_intent
        self._orig_take = take_mod.handle_take
        self._orig_drop = drop_mod.handle_drop

    def __enter__(self):
        orig_parse = self._orig_parse
        orig_take, orig_drop = self._orig_take, self._orig_drop
        parse_calls = self.parse_calls
        take_calls, drop_calls = self.take_calls, self.drop_calls

        def parse_spy(text):
            parse_calls.append(text)
            return orig_parse(text)

        def take_spy(*args, **kwargs):
            take_calls.append({"args": args, "kwargs": kwargs})
            return orig_take(*args, **kwargs)

        def drop_spy(*args, **kwargs):
            drop_calls.append({"args": args, "kwargs": kwargs})
            return orig_drop(*args, **kwargs)

        intent_api.parse_intent = parse_spy
        take_mod.handle_take = take_spy
        drop_mod.handle_drop = drop_spy
        return self

    def __exit__(self, *_exc):
        intent_api.parse_intent = self._orig_parse
        take_mod.handle_take = self._orig_take
        drop_mod.handle_drop = self._orig_drop
        return False


# ------------------------------------------------------------
# 造状态（与 tests/test_drop_intent.py 同口径；不装配引擎）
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


def scene_state(*, place_name: str = "旧宅门厅", item_name: str = "手电筒",
                held: bool = False):
    """造「当前场景 + 一件 item + PC」的最小状态，返回 (state, ids)。"""
    state = StateStore()
    add_clock(state, place_name)
    pid = add_place(state, place_name)
    item_id = add_item(state, item_name, scene=pid)
    pc_id = add_pc(state, [item_id] if held else [])
    return state, {"place": pid, "item": item_id, "pc": pc_id}


def possessions_of(state: StateStore, pc_id: str) -> list[str]:
    ent = state.get_entity(pc_id) or {}
    return list(((ent.get("data") or {}).get("core") or {}).get("possessions") or [])


def placement_of(state: StateStore, item_id: str) -> dict:
    ent = state.get_entity(item_id) or {}
    return dict((ent.get("data") or {}).get("placement") or {})


def take_item(state: StateStore, ids: dict, trace=None) -> dict:
    """走生产 take 路径把道具拿进栏（缺省 1），返回 take 结果。"""
    with Switch(None):
        return game_loop._maybe_apply_take_intent(
            state, "林久：拿起 手电筒", 1, trace=trace)


def row(text: str, head: str) -> str:
    """取事实清单以 head 开头那行；没有则空串。"""
    for line in (text or "").split("\n"):
        if line.startswith(head):
            return line
    return ""


# ============================================================
# 1. 开关判读
# ============================================================
def test_switch() -> None:
    print("-- 开关判读 --")
    with Switch(None):
        check("缺省未设置 → 开（1）", game_loop.drop_intent_enabled() is True)
    with Switch("1"):
        check("显式 1 → 开", game_loop.drop_intent_enabled() is True)
    with Switch("0"):
        check("显式 0 → 关（默认开的回退口）",
              game_loop.drop_intent_enabled() is False)
    with Switch("true"):
        check("非 1 值 → 关（只认 1）", game_loop.drop_intent_enabled() is False)
    with Switch(""):
        check("空值 → 关（只认 1）", game_loop.drop_intent_enabled() is False)
    check("开关 env 名 = DROP_INTENT（约定）", ENV == "DROP_INTENT", ENV)


# ============================================================
# 2. 缺省（不设环境变量）：take → drop 往返，场景恢复
# ============================================================
def test_default_on_round_trip() -> None:
    print("-- 缺省 1：take → drop 往返，场景恢复 --")
    state, ids = scene_state()
    take_trace = Trace()
    take_res = take_item(state, ids, trace=take_trace)
    check("往返：take 先落地（possessions 含 item）",
          take_res.get("applied") is True
          and possessions_of(state, ids["pc"]) == [ids["item"]],
          f"take={take_res} poss={possessions_of(state, ids['pc'])}")
    check("往返：take 后转 holder、场景坐标清空",
          placement_of(state, ids["item"]).get("owner_kind") == "holder"
          and not placement_of(state, ids["item"]).get("scene_id"),
          str(placement_of(state, ids["item"])))

    before = state.snapshot()
    trace = Trace()
    with Switch(None):                      # 显式清除环境变量 = 生产缺省
        result = game_loop._maybe_apply_drop_intent(
            state, "林久：放下 手电筒", 2, trace=trace)

    pl = placement_of(state, ids["item"])
    check("缺省：helper ok/handled/applied 全 True",
          result.get("ok") is True and result.get("handled") is True
          and result.get("applied") is True, str(result))
    check("缺省：物品栏回到空（场景恢复）",
          possessions_of(state, ids["pc"]) == [],
          str(possessions_of(state, ids['pc'])))
    check("缺省：placement.scene_id 回当前场景",
          pl.get("scene_id") == ids["place"], str(pl))
    check("缺省：owner_kind=scene / owner_id=场景 id",
          pl.get("owner_kind") == "scene" and pl.get("owner_id") == ids["place"],
          str(pl))
    check("缺省：item 实体仍在（不改名/不删实体）",
          (state.get_entity(ids["item"]) or {}).get("type") == "item",
          str(state.get_entity(ids["item"])))
    check("缺省：trace 一条 drop_intent（applied）",
          any(src == "engine" and kind == "drop_intent"
              and "applied" in txt and "target=手电筒" in txt
              for src, kind, txt in trace.calls), str(trace.calls))
    check("缺省：快照确有变化（不是 no-op 假成功）", state.snapshot() != before,
          "snapshot unchanged")
    check("缺省：state 事务落账（drop 写有 commit 记录）",
          any(r.get("op") == "transaction_commit"
              for r in state.audit_tail(40)),
          str([r.get("op") for r in state.audit_tail(8)]))


# ============================================================
# 3. 开关 0：不调 parse_intent / handle_drop，零写入零 trace
# ============================================================
def test_switch_off_not_called() -> None:
    print("-- 开关 0：不调 --")
    state, ids = scene_state(held=True)
    before = state.snapshot()
    trace = Trace()
    with Spies() as spies:
        with Switch("0"):
            result = game_loop._maybe_apply_drop_intent(
                state, "林久：放下 手电筒", 3, trace=trace)

    check("开关 0：helper 返回 {}（未解析）", result == {}, str(result))
    check("开关 0：parse_intent 零调用", spies.parse_calls == [],
          str(spies.parse_calls))
    check("开关 0：handle_drop 零调用", spies.drop_calls == [],
          str(spies.drop_calls))
    check("开关 0：零 trace", trace.calls == [], str(trace.calls))
    check("开关 0：状态零写入（快照逐项相等）", state.snapshot() == before)
    check("开关 0：物品栏未变",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids['pc'])))


# ============================================================
# 4. 开关 1 显式：放下成立
# ============================================================
def test_switch_on_drops() -> None:
    print("-- 开关 1：显式开也成立 --")
    state, ids = scene_state(held=True)
    trace = Trace()
    with Switch("1"):
        result = game_loop._maybe_apply_drop_intent(
            state, "林久：放下 手电筒", 3, trace=trace)
    check("开关 1：ok/handled/applied 全 True",
          result.get("ok") is True and result.get("handled") is True
          and result.get("applied") is True, str(result))
    check("开关 1：物品栏 -1 / 坐标回场景",
          possessions_of(state, ids["pc"]) == []
          and placement_of(state, ids["item"]).get("scene_id") == ids["place"],
          f"poss={possessions_of(state, ids['pc'])} "
          f"pl={placement_of(state, ids['item'])}")
    check("开关 1：trace 带 verb/target",
          any(kind == "drop_intent" and "verb=放下" in txt
              and "target=手电筒" in txt for _s, kind, txt in trace.calls),
          str(trace.calls))


# ============================================================
# 5. 非 drop 意图：不调 handle_drop、零写入、零 trace
# ============================================================
def test_non_drop_not_called() -> None:
    print("-- 非 drop 意图：不调 --")
    state, ids = scene_state(held=True)
    before = state.snapshot()
    cases = [
        ("林久：拿起 手电筒", "action + take 动词（拿起）"),
        ("林久：打开 抽屉", "action + 非 drop 动词（打开）"),
        ("这里有什么？", "query 意图"),
        ("// 这段剧情有点慢", "ooc 意图"),
        ("林久：丢下 手电筒", "clarify 意图（L1 未解析成 action）"),
    ]
    for text, label in cases:
        trace = Trace()
        with Spies() as spies:
            with Switch("1"):
                result = game_loop._maybe_apply_drop_intent(state, text, 5,
                                                            trace=trace)
        check(f"{label}：不调 handle_drop", spies.drop_calls == [],
              str(spies.drop_calls))
        check(f"{label}：零 trace", trace.calls == [], str(trace.calls))
        check(f"{label}：零写入", result == {} and state.snapshot() == before,
              f"result={result}")
    check("非 drop：物品栏仍持原 item（未被误放）",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids['pc'])))


# ============================================================
# 6. 未持有：拒绝，不炸，零写入
# ============================================================
def test_not_owned_rejected() -> None:
    print("-- 未持有：拒绝 --")
    state, ids = scene_state()              # item 在场景里，不在栏里
    before = state.snapshot()
    trace = Trace()
    with Spies() as spies:
        with Switch("1"):
            result = game_loop._maybe_apply_drop_intent(
                state, "林久：放下 手电筒", 6, trace=trace)

    check("未持有：handle_drop 被调（属于 drop 意图）", len(spies.drop_calls) == 1,
          str(spies.drop_calls))
    check("未持有：ok=False / handled=True / applied=False",
          result.get("ok") is False and result.get("handled") is True
          and result.get("applied") is False, str(result))
    check("未持有：reason = not_owned", result.get("reason") == "not_owned",
          str(result))
    check("未持有：trace 带 reason 原文（not_owned）",
          any(kind == "drop_intent" and "not_owned" in txt
              for _s, kind, txt in trace.calls), str(trace.calls))
    check("未持有：状态零写入（快照逐项相等）", state.snapshot() == before)
    check("未持有：物品仍在场景坐标",
          placement_of(state, ids["item"]).get("scene_id") == ids["place"],
          str(placement_of(state, ids["item"])))


# ============================================================
# 7. 落地抛异常：不炸回合，trace 类型 + 原文
# ============================================================
def test_drop_exception_not_fatal() -> None:
    print("-- 落地异常不炸 --")
    state, ids = scene_state(held=True)
    before = state.snapshot()
    trace = Trace()
    original = drop_mod.handle_drop
    raised = None

    def boom(*_args, **_kwargs):
        raise RuntimeError("drop-boom-原文")

    drop_mod.handle_drop = boom
    try:
        with Switch("1"):
            result = game_loop._maybe_apply_drop_intent(
                state, "林久：放下 手电筒", 7, trace=trace)
    except BaseException as exc:        # noqa: BLE001 - 测试判据：不得有异常逃出
        raised = exc
    finally:
        drop_mod.handle_drop = original

    check("落地异常：helper 不向上抛（回合可继续）",
          raised is None and result == {},
          f"raised={type(raised).__name__ if raised else None} result={result}")
    check("落地异常：trace 一条 warn，含类型 + 原文",
          len(trace.calls) == 1
          and trace.calls[0][0] == "engine" and trace.calls[0][1] == "warn"
          and "RuntimeError" in trace.calls[0][2]
          and "drop-boom-原文" in trace.calls[0][2],
          str(trace.calls))
    check("落地异常：状态未被半写", state.snapshot() == before)
    check("落地异常：物品仍在栏里（未被删）",
          possessions_of(state, ids["pc"]) == [ids["item"]],
          str(possessions_of(state, ids['pc'])))


# ============================================================
# 8. take/drop 互斥
# ============================================================
def test_take_drop_exclusive() -> None:
    print("-- take/drop 互斥 --")
    from coc.drop_intent import DROP_VERBS
    from coc.take_intent import TAKE_VERBS
    check("词表无交集（拿取 12 词 / 放下 6 词）",
          not (set(TAKE_VERBS) & set(DROP_VERBS)) and len(DROP_VERBS) == 6,
          f"take={len(TAKE_VERBS)} drop={DROP_VERBS}")

    # (a) take 已 handled → drop 显式闸跳过（即使 verb 恰在放下词表也不落 drop）
    state, ids = scene_state()
    trace = Trace()
    take_res = take_item(state, ids)
    check("互斥(a)：take 结果 handled=True", take_res.get("handled") is True,
          str(take_res))
    held_before = possessions_of(state, ids["pc"])
    trace2 = Trace()
    with Spies() as spies:
        with Switch("1"):
            skipped = game_loop._maybe_apply_drop_intent(
                state, "林久：放下 手电筒", 8, trace=trace2,
                take_result=take_res)
    check("互斥(a)：take 已 handled → drop 返回 {}",
          skipped == {}, str(skipped))
    check("互斥(a)：handle_drop 零调用", spies.drop_calls == [],
          str(spies.drop_calls))
    check("互斥(a)：trace reason=take_handled",
          any(kind == "drop_intent" and "take_handled" in txt
              for _s, kind, txt in trace2.calls), str(trace2.calls))
    check("互斥(a)：物品栏未被 drop 改动",
          possessions_of(state, ids["pc"]) == held_before,
          str(possessions_of(state, ids['pc'])))

    # (b) drop 输入不调 handle_take（take 侧词表口径）
    state2, ids2 = scene_state(held=True)
    with Spies() as spies2:
        with Switch(None):
            take_res2 = game_loop._maybe_apply_take_intent(
                state2, "林久：放下 手电筒", 9, trace=Trace())
    check("互斥(b)：drop 输入 → take 不 handled（返回 {}）",
          take_res2 == {}, str(take_res2))
    check("互斥(b)：handle_take 零调用", spies2.take_calls == [],
          str(spies2.take_calls))

    # (c) 同一输入：take 不 handled 时 drop 照常落地（不是互相吞掉）
    trace3 = Trace()
    with Switch(None):
        dropped = game_loop._maybe_apply_drop_intent(
            state2, "林久：放下 手电筒", 9, trace=trace3,
            take_result=take_res2)
    check("互斥(c)：take 未 handled → drop 正常 applied",
          dropped.get("applied") is True, str(dropped))


# ============================================================
# 9. 整轮 e2e：take 一轮 → drop 一轮（物理闭环）
# ============================================================
def test_full_round_take_then_drop() -> None:
    """build_coc_engine + Mock 跑两个正常 IC 轮：「拿起 黄铜钥匙」→「放下 黄铜钥匙」。

    判据（可证伪）：第 1 轮后 possessions 含该 item、坐标转 holder；第 2 轮后
    possessions 为空、placement 回场景（owner_kind=scene）、round_end.trace 出现
    ``drop_intent``，物品实体仍在；本函数**不设 DROP_INTENT**（走缺省 1 的生产
    路径），开关 0 的零调用由 test_switch_off_not_called 证。
    """
    print("-- 整轮 e2e：take 一轮 → drop 一轮 --")
    import asyncio
    import tempfile

    from config import ERROR_HINTS
    from engine.llm_client import LLMClient
    from engine.narrative.fact_sheet import build_fact_sheet
    from engine.query_api import QueryAPI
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
        # 造当前场景（clock.now.place → place 实体；与 handle_drop 同源口径）
        place_id = engine.state.create_entity(
            "place", {"core": {"name": "旧宅门厅"}}, source="test_fixture")
        engine.state.register_type("clock")
        _now = dict(engine.state.get_data("clock", "now", {}) or {})
        _now["place"] = "旧宅门厅"
        engine.state.set_data("clock", "now", _now)
        from coc import entity_scan as _entity_scan
        _entity_scan.set_scene_active(engine.state, place_id, round_no=0)
        item_id = engine.state.create_entity(
            "item", {"core": {"name": "黄铜钥匙"},
                     "placement": {"scene_id": place_id}},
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

        pc0 = next(e for e in engine.state.list_entities()
                   if e.get("type") == "pc")
        owned0 = inventory.ids(pc0)

        async def _round(text: str) -> tuple[list[dict], list[str]]:
            events: list[dict] = []
            async for ev in engine.process_round(sid, text):
                events.append(ev)
            trace = []
            for ev in events:
                if ev.get("type") == "round_end":
                    trace = list(ev.get("trace") or [])
            return events, trace

        with Switch(None):
            events1, trace1 = await _round("拿起 黄铜钥匙")
            pc = next(e for e in engine.state.list_entities()
                      if e.get("type") == "pc")
            owned1 = inventory.ids(pc)
            item1 = dict((engine.state.get_entity(item_id) or {}).get("data", {})
                         .get("placement") or {})
            events2, trace2 = await _round("放下 黄铜钥匙")
            pc = next(e for e in engine.state.list_entities()
                      if e.get("type") == "pc")
            owned2 = inventory.ids(pc)
            item2 = dict((engine.state.get_entity(item_id) or {}).get("data", {})
                         .get("placement") or {})
            sheet = build_fact_sheet(engine.state)
            self_state = QueryAPI(engine.state).self_state()
        return {
            "kinds1": [e.get("type") for e in events1],
            "kinds2": [e.get("type") for e in events2],
            "trace1": trace1, "trace2": trace2,
            "owned0": owned0,
            "owned1": owned1, "owned2": owned2,
            "item1": item1, "item2": item2,
            "sheet": sheet, "self_state": self_state,
            "item_id": item_id, "place_id": place_id,
            "item_type": (engine.state.get_entity(item_id) or {}).get("type"),
        }

    with tempfile.TemporaryDirectory(prefix="drop-e2e-",
                                     ignore_cleanup_errors=True) as tmp_saves:
        got = asyncio.run(_run(tmp_saves))

    check("e2e：两轮都正常收尾（各有 done）",
          "done" in got["kinds1"] and "done" in got["kinds2"],
          f"{got['kinds1'][-3:]} / {got['kinds2'][-3:]}")
    check("e2e：第 1 轮后 possessions 含该 item",
          got["item_id"] in got["owned1"],
          f"owned={got['owned1']} item={got['item_id']}")
    check("e2e：第 1 轮后坐标转 holder、场景坐标清空",
          got["item1"].get("owner_kind") == "holder"
          and got["item1"].get("owner_id")
          and not got["item1"].get("scene_id"), str(got["item1"]))
    check("e2e：第 1 轮 trace 含 take_intent",
          any(t.get("module") == "engine" and t.get("event") == "take_intent"
              for t in got["trace1"]),
          str([t for t in got["trace1"] if t.get("event") == "take_intent"])[:300])
    check("e2e：第 2 轮后 possessions 回到开局（新增的黄铜钥匙已移除）",
          got["owned2"] == got["owned0"]
          and got["item_id"] not in got["owned2"], str(got["owned2"]))
    check("e2e：第 2 轮后 placement 回场景（owner_kind=scene / scene_id=place）",
          got["item2"].get("owner_kind") == "scene"
          and got["item2"].get("scene_id") == got["place_id"]
          and got["item2"].get("owner_id") == got["place_id"], str(got["item2"]))
    check("e2e：第 2 轮 trace 含 drop_intent（带 target）",
          any(t.get("module") == "engine" and t.get("event") == "drop_intent"
              and "黄铜钥匙" in str(t.get("detail") or "")
              for t in got["trace2"]),
          str([t for t in got["trace2"] if t.get("event") == "drop_intent"])[:300])
    check("e2e：第 2 轮无 take_intent（互斥：只落一个）",
          not any(t.get("event") == "take_intent" for t in got["trace2"]),
          str([t for t in got["trace2"] if t.get("event") == "take_intent"])[:200])
    check("e2e：第 1 轮无 drop_intent（互斥：只落一个）",
          not any(t.get("event") == "drop_intent" for t in got["trace1"]),
          str([t for t in got["trace1"] if t.get("event") == "drop_intent"])[:200])
    check("e2e：物品实体仍在（不改名/不删实体）",
          got["item_type"] == "item", str(got["item_type"]))
    # 三处投影（放下后）：物品栏 / 事实清单两行 / QueryAPI 均回「场景里」
    sheet_line = row(got["sheet"], "物品：") or row(got["sheet"], "随身：")
    scene_line = row(got["sheet"], "场景物品：")
    q_names = [p.get("name") for p in
               (got["self_state"].get("possessions") or [])]
    check("e2e：事实清单物品行不含黄铜钥匙", "黄铜钥匙" not in sheet_line,
          sheet_line)
    check("e2e：事实清单场景物品行含黄铜钥匙（场景恢复）",
          "黄铜钥匙" in scene_line, scene_line)
    check("e2e：QueryAPI.self_state().possessions 不含黄铜钥匙",
          "黄铜钥匙" not in q_names, str(q_names))


# ============================================================
# 10. 接线与分层
# ============================================================
def test_wiring() -> None:
    print("-- 接线 --")
    src = GAME_LOOP_FILE.read_text(encoding="utf-8")
    take_call = "_maybe_apply_take_intent(\n"
    drop_call = "_maybe_apply_drop_intent(\n"
    fact = src.find("self.fact_checker.check(")
    take_idx = src.find(take_call)
    drop_idx = src.find(drop_call)
    assemble = src.find("messages = self.assembler.assemble(history, _llm_input)")
    p1 = src.find("from engine.neighborhood import build_neighborhood")
    check("源码含 drop helper 调用（唯一一处调用点）",
          src.count(drop_call) == 1, f"count={src.count(drop_call)}")
    check("调用位置在 fact_checker 之后、assembler.assemble 之前",
          -1 < fact < drop_idx < assemble,
          f"fact={fact} drop={drop_idx} assemble={assemble}")
    check("顺序：fact_checker → take → drop → P1 构建 → assembler.assemble",
          -1 < fact < take_idx < drop_idx < p1 < assemble,
          f"fact={fact} take={take_idx} drop={drop_idx} p1={p1} "
          f"assemble={assemble}")
    check("drop 收到 take 结果（互斥传参）",
          "take_result=_take_result" in src, "")
    check("helper 关态早退（显式 0；缺省 1 不再早退）",
          "if not drop_intent_enabled():" in src
          and 'os.environ.get(DROP_INTENT_ENV, "1")' in src, "")

    # 分层纪律：engine/ 顶层零 coc import（drop_intent 只在开关内局部 import）
    top_coc = re.findall(r"^(?:from|import)\s+coc\b", src, flags=re.M)
    local_import = src.find("from coc.drop_intent import")
    check("engine/game_loop.py 顶层零 coc import（局部 import 在 helper 内）",
          top_coc == []
          and -1 < src.find("def _maybe_apply_drop_intent(") < local_import,
          f"top={top_coc} local={local_import}")
    check("不 import main（测试/接线都不走入口脚本）",
          "import main" not in src and "main" not in sys.modules,
          str([m for m in sys.modules if m == "main"]))


def main() -> int:
    print("drop_item 意图接入 game_loop：")
    test_switch()
    test_default_on_round_trip()
    test_switch_off_not_called()
    test_switch_on_drops()
    test_non_drop_not_called()
    test_not_owned_rejected()
    test_drop_exception_not_fatal()
    test_take_drop_exclusive()
    test_full_round_take_then_drop()
    test_wiring()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
