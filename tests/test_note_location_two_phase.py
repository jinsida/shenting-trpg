# -*- coding: utf-8 -*-
"""位置切片生产工具两阶段迁移：gen__note_location（time_flow）验收
=============================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / 生产工具迁移 / system_record）

覆盖
----
L01 开关 0 / 无 builder：旧直接路径逐字兼容（clock.now / 实体 / 别名读走 state，
    写 state、错误/空参/截断原文不变）；
L02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
L03 开关 1：S6 提交落 clock.now.place（StateStore 公开写口、回执、writer/证据）；
L04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚）；
L05 开关 1：同轮读己写（上一条提案建的 place 可匹配；clock.now 读到别工具提案）；
L06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
L07 开关 1：拒绝 / 歧义 / authority no-op 回归（不写、不产提案）；
L08 开关 1：owner 审计（提交写入记在 time_flow 名下，非 engine）；
L09 静态断言：只迁移 gen__note_location；schema 不扩充；无私有写口；
    无 builder 旧路径保留；别名读走 builder。

运行：``python -X utf8 -B tests/test_note_location_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观登记校验与原子提交，不判叙事、不改正文；
· 剃刀 / 唯一写口：复用 StateStore 公开写口与 snapshot/restore，不新增写口；
· 盲 AI：工具名/参数 schema/结果形状不变，不引入提案/回执等内部词。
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
from engine.game_loop import Engine  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from coc.time_flow import TimeFlow  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _proposal_tools import PROPOSAL_TOOL_FILES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__note_location"
MODULE_NAME = "time_flow"
PLACE_MAX = int(config.TUNABLE.get("fact_sheet", {}).get("place_max_chars", 16))


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 320) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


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


@contextmanager
def loc_flags(value: bool):
    old_a = bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))
    old_b = bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False))
    config.LOCATION_AUTHORITY_ENABLED = value
    config.LOCATION_SCENE_GRAPH_ENABLED = value
    try:
        yield
    finally:
        config.LOCATION_AUTHORITY_ENABLED = old_a
        config.LOCATION_SCENE_GRAPH_ENABLED = old_b


class _FakeEngine:
    """只承载 _setup_core_tools 用到的 state / gateway（不构造完整 Engine）。"""


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(*, seed: bool = True, place: str = "旧地点") -> StateStore:
    store = StateStore()
    store.register_type("clock", version=1,
                        description="时间流：day/slot/year_note/season/place")
    store.register_type("entity_entry", version=1,
                        description="实体条目（别名等）")
    store.set_round(1)
    if seed:
        store.set_data("clock", "now",
                       {"day": 1, "slot": "上午", "year_note": None,
                        "season": None, "place": place}, source="test")
    return store


def add_place(store: StateStore, name: str, *, aliases=None,
              entry_aliases=None) -> str:
    core = {"name": name, "brief": "测试地点"}
    if aliases:
        core["aliases"] = list(aliases)
    eid = store.create_entity("place", {"core": core}, source="test")
    if entry_aliases:
        store.set_data(
            "entity_entry", eid,
            {"entries": [{"kind": "alias", "content": a} for a in entry_aliases]},
            source="test")
    return eid


def build_gateway(store: StateStore):
    """走真实核心注册（Engine._setup_core_tools），再按 game_loop 口径设 writer。"""
    gateway = ToolGateway()
    module = TimeFlow()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 time_flow 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    engine = _FakeEngine()
    engine.state = store
    engine.gateway = gateway
    old_a = bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))
    old_b = bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False))
    config.LOCATION_AUTHORITY_ENABLED = False
    config.LOCATION_SCENE_GRAPH_ENABLED = False
    try:
        Engine._setup_core_tools(engine)
    finally:
        config.LOCATION_AUTHORITY_ENABLED = old_a
        config.LOCATION_SCENE_GRAPH_ENABLED = old_b
    return gateway, module, engine


def execute(gateway: ToolGateway, args: dict, text: str | None = None,
            tool: str = TOOL_NAME) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：handler 内写入归工具 owner（time_flow）。
            with state_access.writer_scope(gateway.writer_of(tool)):
                return await gateway.execute(tool, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-note-location", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def clock_now(store: StateStore) -> dict:
    return store.get_data("clock", "now") or {}


def place_of(store: StateStore) -> str:
    return str(clock_now(store).get("place") or "")


# ============================================================
# L01 开关 0 旧路径 + 无 builder 旧路径
# ============================================================
def test_l01_switch_zero_old_path() -> None:
    print("-- L01 开关 0 / 无 builder：旧直接路径兼容 --")
    with env_switch("0"), loc_flags(False):
        store = make_store()
        add_place(store, "灰港主街")
        add_place(store, "灰港码头", entry_aliases=["码头旧址"])
        add_place(store, "灰港教堂", aliases=["旧教堂"])
        gateway, _module, _engine = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"place": "灰港主街"}, text="你站在主街上。")
        after = snap(store)
        check("L01 开关 0：旧路径直接写 clock.now.place",
              before != after and res.get("updated") is True
              and res.get("place") == "灰港主街"
              and place_of(store) == "灰港主街"
              and clock_now(store).get("day") == 1
              and clock_now(store).get("slot") == "上午",
              brief({"res": res, "now": clock_now(store)}))
        check("L01 开关 0：返回形状逐字不变（仅 updated/place）",
              res == {"updated": True, "place": "灰港主街"}, brief(res))
        check("L01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("L01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 别名（entity_entry）与 core.aliases / 规范化 / 变体后缀：旧读路径放行
        store.set_data("clock", "now",
                       {"day": 1, "slot": "上午", "place": "旧地点"},
                       source="test")
        r_alias = execute(gateway, {"place": "码头旧址"})
        check("L01 旧路径：entity_entry 别名放行",
              r_alias.get("updated") is True and place_of(store) == "码头旧址",
              brief(r_alias))
        r_core_alias = execute(gateway, {"place": "旧教堂"})
        check("L01 旧路径：core.aliases 放行",
              r_core_alias.get("updated") is True
              and place_of(store) == "旧教堂", brief(r_core_alias))
        r_norm = execute(gateway, {"place": "灰港 主街"})
        check("L01 旧路径：去空白归一放行",
              r_norm.get("updated") is True
              and place_of(store) == "灰港 主街", brief(r_norm))
        r_var = execute(gateway, {"place": "灰港主街门口"})
        check("L01 旧路径：方位/结构后缀变体放行",
              r_var.get("updated") is True
              and place_of(store) == "灰港主街门口", brief(r_var))

        # 拒绝 / 空参 / 歧义 / 时钟缺失 / 截断：原文不变
        before_rej = snap(store)
        rej = execute(gateway, {"place": "从未登记的地点"})
        check("L01 旧路径：未登记拒绝 place_not_registered（原文/不写/不造实体）",
              rej == {"updated": False, "allowed": False, "status": "rejected",
                      "reason": "place_not_registered",
                      "error": "地点「从未登记的地点」未登记为 place 实体，未写入地点。"}
              and snap(store) == before_rej
              and len(store.list_entities(only_world=False)) == 3,
              brief(rej))
        empty = execute(gateway, {"place": "  "})
        check("L01 旧路径：空 place 返回原文且不写",
              empty == {"updated": False, "note": "place 为空，未写入。"}
              and snap(store) == before_rej, brief(empty))

        store_amb = make_store()
        add_place(store_amb, "灰港码头")
        add_place(store_amb, "灰港码头")
        gateway_amb, _m, _e = build_gateway(store_amb)
        before_amb = snap(store_amb)
        amb = execute(gateway_amb, {"place": "灰港码头"})
        check("L01 旧路径：歧义拒绝 place_ambiguous（原文/不写）",
              amb == {"updated": False, "allowed": False, "status": "rejected",
                      "reason": "place_ambiguous",
                      "error": "地点「灰港码头」匹配到多个已登记 place 实体，"
                               "无法唯一确定，未写入地点。"}
              and snap(store_amb) == before_amb,
              brief(amb))

        store_no = make_store(seed=False)
        gateway_no, _m, _e = build_gateway(store_no)
        missing = execute(gateway_no, {"place": "灰港主街"})
        check("L01 旧路径：时钟不可用错误原文不变",
              missing == {"error": "时钟不可用（time_flow 禁用或未初始化），"
                                   "无法锚定地点。"}
              and store_no.get_events() == [], brief(missing))

        long_name = "灰港主街" + "很长" * 20
        add_place(store, long_name)
        trunc = execute(gateway, {"place": long_name})
        check("L01 旧路径：钳帽 fact_sheet.place_max_chars（缺省 16）",
              trunc.get("updated") is True
              and len(place_of(store)) == PLACE_MAX
              and place_of(store) == long_name[:PLACE_MAX],
              brief({"place": place_of(store), "len": len(place_of(store))}))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"), loc_flags(False):
        store4 = make_store()
        add_place(store4, "灰港主街")
        gateway4, _m4, _e4 = build_gateway(store4)
        before4 = snap(store4)
        res4 = execute(gateway4, {"place": "灰港主街"}, text="你走到主街。")
        check("L01 开关 1 无作用域（无 builder）：旧路径直接写状态",
              before4 != snap(store4) and res4.get("updated") is True
              and place_of(store4) == "灰港主街"
              and gateway4.current_proposal_scope() is None
              and gateway4.last_commit_report is None,
              brief({"res": res4, "now": clock_now(store4)}))


# ============================================================
# L02/L03 开关 1 提案不落盘 + 提交 place
# ============================================================
def test_l02_l03_proposal_and_commit() -> None:
    print("-- L02/L03 开关 1：提案不落盘 / 提交 place --")
    with env_switch("1"), loc_flags(False):
        store = make_store()
        add_place(store, "灰港主街")
        gateway, _module, _engine = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你站在灰港主街的砖路上，海风从街尾吹来。"
        before = snap(store)
        res = execute(gateway, {"place": "灰港主街"}, text=draft)
        after = snap(store)
        check("L02 提案期不落盘（StateStore 快照不变）",
              before == after and res == {"updated": True, "place": "灰港主街"},
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("L02 clock.now.place 未落已提交状态（仍为旧地点）",
              place_of(store) == "旧地点" and store.get_events() == [],
              brief(clock_now(store)))
        prop = scope.proposals[0] if scope.proposals else None
        check("L02 提案进入作用域，ops=单条 set_data(clock.now)",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops] == ["set_data"]
              and prop.ops[0].get("type") == "clock"
              and prop.ops[0].get("key") == "now"
              and (prop.ops[0].get("value") or {}).get("place") == "灰港主街"
              and prop.status == "proposed" and prop.tool == TOOL_NAME
              and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))

        report = gateway.commit_proposals(state=store, final_text=draft)
        receipt = report.committed[0] if report and report.committed else None
        now_after = clock_now(store)
        check("L03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        check("L03 提交落 clock.now.place（day/slot/其余字段不变）",
              now_after.get("place") == "灰港主街"
              and now_after.get("day") == 1
              and now_after.get("slot") == "上午"
              and now_after.get("year_note") is None
              and now_after.get("season") is None,
              brief(now_after))
        check("L03 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes] == ["set_data"]
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("L03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：仍只有 place
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("L03 工具 schema 不扩充（仅 place，无 evidence/system_record）",
              names == ["place"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# L04 回滚不落盘
# ============================================================
def test_l04_rollback() -> None:
    print("-- L04 开关 1：回滚不落盘 --")
    with env_switch("1"), loc_flags(False):
        store = make_store()
        add_place(store, "灰港主街")
        gateway, _module, _engine = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你走到灰港主街。"
        before = snap(store)
        execute(gateway, {"place": "灰港主街"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("L04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and place_of(store) == "旧地点",
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("L04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：回到提交前、不留新 place
        store2 = make_store()
        add_place(store2, "灰港主街")
        gateway2, _m2, _e2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "你回到灰港主街。"
        execute(gateway2, {"place": "灰港主街"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("L04 前置：提交后 clock.now.place 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and place_of(store2) == "灰港主街",
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("L04 提交后 restore 回滚：clock 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and place_of(store2) == "旧地点"
              and scope2.receipts == {} and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# L05 读己写
# ============================================================
def test_l05_read_own_write() -> None:
    print("-- L05 开关 1：同轮 handler 读己写 --")
    with env_switch("1"), loc_flags(False):
        # (a) 上一条提案创建的 place 实体 → note_location 经 builder.list_entities
        #     读到并唯一匹配；已提交 StateStore 没有该实体。
        store = make_store()
        gateway, _module, _engine = build_gateway(store)

        def probe_place(args: dict) -> dict:
            builder = tool_proposal.current_builder()
            if builder is None:
                return {"ok": False, "reason": "no_builder"}
            name = str(args.get("name") or "")
            builder.create_entity("place", {"core": {"name": name,
                                                     "brief": "提案期地点"}},
                                  place_type="room")
            builder.add_system_record()
            return {"ok": True, "created": name}

        gateway.register_tool(
            "probe__place_create", "测试探针：提案期建 place 实体",
            {"type": "object", "properties": {"name": {"type": "string"}}},
            probe_place, source="trunk")
        gateway.set_tool_write_mode("probe__place_create", "proposal")
        gateway.set_tool_owner("probe__place_create", state_access.CORE_OWNER)

        scope = open_scope(gateway, store)
        draft = "你沿着石阶走到灰港码头，潮水正漫过木桩。"
        before = snap(store)
        r_create = execute(gateway, {"name": "灰港码头"}, text=draft,
                           tool="probe__place_create")
        check("L05 前置：探针提案期建 place 实体（StateStore 未落盘）",
              r_create.get("ok") is True
              and len(scope.proposals) == 1
              and all(str(e.get("data", {}).get("core", {}).get("name"))
                      != "灰港码头" for e in store.list_entities(
                          only_world=False)),
              brief(r_create))
        r_loc = execute(gateway, {"place": "灰港码头"}, text=draft)
        check("L05 note_location 读到本作用域新建 place 并匹配写入",
              r_loc == {"updated": True, "place": "灰港码头"}
              and len(scope.proposals) == 2
              and tool_proposal.current_builder() is None,
              brief({"res": r_loc, "proposals": len(scope.proposals)}))
        check("L05 读己写仅作用域可见（已提交 StateStore 快照不变）",
              before == snap(store) and place_of(store) == "旧地点",
              brief(clock_now(store)))
        rep = gateway.commit_proposals(state=store, final_text=draft)
        names = [((e.get("data") or {}).get("core") or {}).get("name")
                 for e in store.list_entities(only_world=False)]
        check("L05 提交后新建 place 实体落地、clock.now.place 写入",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 2
              and "灰港码头" in names
              and place_of(store) == "灰港码头",
              brief({"now": clock_now(store), "names": names,
                     "report": rep.public() if rep else None}))

    with env_switch("1"), loc_flags(False):
        # (b) clock.now 读己写：同作用域 note_time_context 先写 year_note+season，
        #     note_location 读到该提案并把 place 补进同一 now。
        store2 = make_store()
        add_place(store2, "灰港主街")
        gateway2, _m2, _e2 = build_gateway(store2)
        open_scope(gateway2, store2)
        draft2 = "深秋的风吹过灰港主街。"
        before2 = snap(store2)
        r_time = execute(gateway2, {"year": "2018年", "season": "深秋"},
                         text=draft2, tool="gen__note_time_context")
        r_loc2 = execute(gateway2, {"place": "灰港主街"}, text=draft2)
        prop2 = gateway2.current_proposal_scope().proposals[-1]
        val = prop2.ops[0].get("value") if prop2.ops else {}
        check("L05 note_location 读到前序提案的 clock.now（year_note/season）",
              r_time.get("updated") is True
              and r_loc2.get("updated") is True
              and val.get("place") == "灰港主街"
              and val.get("year_note") == "2018年"
              and val.get("season") == "深秋"
              and val.get("day") == 1 and val.get("slot") == "上午",
              brief(val))
        check("L05 读己写仅在作用域可见（StateStore 仍为空）",
              before2 == snap(store2)
              and clock_now(store2).get("place") == "旧地点"
              and clock_now(store2).get("year_note") is None,
              brief(clock_now(store2)))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        now2 = clock_now(store2)
        check("L05 提交后 place+year_note+season 同时落地",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 2
              and now2.get("place") == "灰港主街"
              and now2.get("year_note") == "2018年"
              and now2.get("season") == "深秋",
              brief({"now": now2,
                     "report": rep2.public() if rep2 else None}))


# ============================================================
# L06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_l06_system_record_evidence() -> None:
    print("-- L06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"), loc_flags(False):
        store = make_store()
        add_place(store, "灰港主街")
        gateway, _module, _engine = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"place": "灰港主街"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("L06 草稿为空时提案证据仅有 system_record",
              res == {"updated": True, "place": "灰港主街"}
              and prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_tool == TOOL_NAME
              and evid[0].record_id == prop.intent_id
              and bool(prop.intent_id)
              and evid[0].record_id == intent_row.get("intent_id")
              and evid[0].quote == "" and evid[0].status == "active",
              brief({"res": res,
                     "evidence": [a.public() for a in evid],
                     "intent": intent_row}))
        rep = gateway.commit_proposals(
            state=store, final_text="你站在灰港主街的路口。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("L06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and place_of(store) == "灰港主街",
              brief({"report": rep.public() if rep else None,
                     "now": clock_now(store)}))
        check("L06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2 = make_store()
        add_place(store2, "灰港主街")
        gateway2, _m2, _e2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "你走到了灰港主街。"
        execute(gateway2, {"place": "灰港主街"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        kinds2 = [a.kind for a in (prop2.evidence if prop2 else [])]
        evid2 = prop2.evidence if prop2 else []
        check("L06 草稿非空：叙事引文 + system_record 混合证据",
              prop2 is not None
              and sorted(kinds2) == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft2
                      and a.status == "active" for a in evid2)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop2.intent_id
                      and a.status == "active" for a in evid2),
              brief([a.public() for a in evid2]))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("L06 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3 = make_store()
        add_place(store3, "灰港主街")
        gateway3, _m3, _e3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "你走到了灰港主街。"
        execute(gateway3, {"place": "灰港主街"}, text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("L06 终稿改写：system_record 仍有效、叙事锚点标 stale",
              rep3 is not None and rep3.rolled_back is False
              and len(rep3.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev3)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev3)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors3),
              brief({"receipt_ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# L07 拒绝 / 歧义 / authority no-op 回归
# ============================================================
def test_l07_rejections_and_noop() -> None:
    print("-- L07 开关 1：拒绝 / 歧义 / authority no-op 回归 --")
    with env_switch("1"), loc_flags(False):
        store = make_store()
        add_place(store, "灰港主街")
        add_place(store, "灰港码头")
        add_place(store, "灰港码头")
        gateway, _module, _engine = build_gateway(store)
        scope = open_scope(gateway, store)
        before = snap(store)

        rej = execute(gateway, {"place": "从未登记的地点"},
                      text="你走进一条无名小巷。")
        check("L07 提案期：未登记拒绝 place_not_registered（不产提案/不写）",
              rej == {"updated": False, "allowed": False, "status": "rejected",
                      "reason": "place_not_registered",
                      "error": "地点「从未登记的地点」未登记为 place 实体，未写入地点。"}
              and scope.proposals == [] and snap(store) == before,
              brief(rej))

        amb = execute(gateway, {"place": "灰港码头"}, text="你来到码头。")
        check("L07 提案期：歧义拒绝 place_ambiguous（不产提案/不写）",
              amb == {"updated": False, "allowed": False, "status": "rejected",
                      "reason": "place_ambiguous",
                      "error": "地点「灰港码头」匹配到多个已登记 place 实体，"
                               "无法唯一确定，未写入地点。"}
              and scope.proposals == [] and snap(store) == before,
              brief(amb))

        empty = execute(gateway, {"place": ""}, text="你停在原地。")
        check("L07 提案期：空 place 原文返回（不产提案/不写）",
              empty == {"updated": False, "note": "place 为空，未写入。"}
              and scope.proposals == [] and snap(store) == before,
              brief(empty))

        # authority A=1 / B=1：handler 首行 no-op，即使有 builder 也不写、不产提案
        old_a = bool(getattr(config, "LOCATION_AUTHORITY_ENABLED", False))
        old_b = bool(getattr(config, "LOCATION_SCENE_GRAPH_ENABLED", False))
        try:
            for flag in ("LOCATION_AUTHORITY_ENABLED",
                         "LOCATION_SCENE_GRAPH_ENABLED"):
                config.LOCATION_AUTHORITY_ENABLED = False
                config.LOCATION_SCENE_GRAPH_ENABLED = False
                setattr(config, flag, True)
                noop = execute(gateway, {"place": "灰港主街"},
                               text="你在主街上。")
                check(f"L07 authority no-op（{flag}=1）：updated=False、不产提案、不写",
                      noop == {"updated": False}
                      and scope.proposals == [] and snap(store) == before,
                      brief(noop))
        finally:
            config.LOCATION_AUTHORITY_ENABLED = old_a
            config.LOCATION_SCENE_GRAPH_ENABLED = old_b

        # 拒绝不污染作用域：随后合法调用仍可提案并提交
        ok = execute(gateway, {"place": "灰港主街"}, text="你站在灰港主街。")
        rep = gateway.commit_proposals(state=store,
                                       final_text="你站在灰港主街。")
        check("L07 拒绝后合法调用仍可提案/提交",
              ok == {"updated": True, "place": "灰港主街"}
              and len(scope.proposals) == 1
              and rep is not None and rep.rolled_back is False
              and place_of(store) == "灰港主街",
              brief({"res": ok, "report": rep.public() if rep else None}))


# ============================================================
# L08 owner 审计
# ============================================================
def test_l08_owner_audit() -> None:
    print("-- L08 开关 1：owner 审计记在 time_flow 名下 --")
    with env_switch("1"), loc_flags(False):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store = make_store()
            add_place(store, "灰港主街")
            gateway, module, _engine = build_gateway(store)
            state_access.register_module_writes(module.name, module.writes)
            scope = open_scope(gateway, store)
            draft = "灰港主街的雾散了一些。"
            execute(gateway, {"place": "灰港主街"}, text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            set_recs = [r for r in recs if r.get("state_type") == "clock"]
            check("L08 工具归属仍是 time_flow（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("L08 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("L08 set_data 审计记在 time_flow 名下（非 engine）",
                  len(set_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in set_recs),
                  brief(set_recs))
            check("L08 提交后 place 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and place_of(store) == "灰港主街",
                  brief(clock_now(store)))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# L09 静态断言
# ============================================================
def test_l09_static_assertions() -> None:
    print("-- L09 静态断言：只迁移这一支 / 旧路径保留 / schema 不改 / 无私有写口 --")
    gl = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    handler = gl.split("def note_location", 1)[1].split("# 新游戏局", 1)[0]
    keys_fn = gl.split("def _place_registered_keys", 1)[1].split(
        "def note_location", 1)[0]
    epoch = gl.split("def note_time_context", 1)[1].split(
        "def _place_name_norm", 1)[0]

    check("L09 注册后声明 write_mode=proposal（不改注册位置/schema/source）",
          'self.gateway.register_tool(\n                "gen__note_location"' in gl
          and 'note_location, source="trunk")' in gl
          and 'self.gateway.set_tool_write_mode("gen__note_location", '
              '"proposal")' in gl
          and gl.count("set_tool_write_mode(") == 2)
    check("L09 owner 归属未改（仍 set_tool_owner → time_flow）",
          'self.gateway.set_tool_owner("gen__note_location", "time_flow")' in gl)
    check("L09 handler 有 builder 分支（current_builder/get_data/list_entities/set_data）",
          "builder = tool_proposal.current_builder()" in handler
          and 'builder.get_data("clock", "now", None)' in handler
          and "builder.list_entities(only_world=False)" in handler
          and 'builder.set_data("clock", "now", now)' in handler)
    check("L09 place 实体/别名读走 builder（entity_entry 读 + list_entities）",
          '_builder.get_data("entity_entry"' in keys_fn
          and '_place_registered_keys(_ent, builder)' in handler)
    check("L09 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("L09 无 builder 旧路径逐字保留",
          'now = self.state.get_data("clock", "now", None)' in handler
          and "self.state.list_entities(only_world=False)" in handler
          and "self.state.get_data(\"entity_entry\"" in keys_fn
          and 'self.state.set_data("clock", "now", now, source="trunk")' in handler)
    check("L09 authority no-op 保留在 builder 之前",
          handler.index("LOCATION_AUTHORITY_ENABLED")
          < handler.index("builder = tool_proposal.current_builder()")
          and 'return {"updated": false}' not in handler
          and 'return {"updated": False}' in handler)
    check("L09 note_time_context 未被本支改动（仍走 builder 且只读写 clock.now）",
          "builder = tool_proposal.current_builder()" in epoch
          and 'builder.set_data("clock", "now", now)' in epoch
          and 'self.state.set_data("clock", "now", now, source="trunk")' in epoch)
    # 架构收口第一切片后 gen__note_location 也出现在 _KP_RETIRED_HIDDEN_TOOLS，
    # 这里锚定注册调用本身，避免取到退役表里的同名项。
    schema_block = gl.split(
        'self.gateway.register_tool(\n                "gen__note_location",',
        1)[1].split('note_location, source="trunk")', 1)[0]
    check("L09 工具 schema 未扩充（仅 place，无 evidence/system_record）",
          '"place"' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("L09 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in handler and "_events" not in handler)
    # 其他生产工具未迁移：期望清单集中在 tests/_proposal_tools.py
    hits = []
    for folder in ("coc", "modules"):
        for path in (ROOT / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if 'write_mode="proposal"' in text:
                hits.append(f"{folder}/{path.name}")
    check("L09 未迁移其他生产工具（仅 major_event / social_rapport / time_flow 声明 proposal）",
          sorted(hits) == sorted(PROPOSAL_TOOL_FILES),
          brief(hits))
    check("L09 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("L09 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)
    # 未改 schema/注册位置/owner：注册块内不新增类型或 schema 字段
    check("L09 未改工具 schema 的 required/属性集",
          '"required": []' in schema_block
          and schema_block.count('"place"') >= 1
          and "year" not in schema_block and "season" not in schema_block)


def main() -> int:
    print("位置切片生产工具两阶段迁移 gen__note_location（time_flow）：")
    test_l01_switch_zero_old_path()
    test_l02_l03_proposal_and_commit()
    test_l04_rollback()
    test_l05_read_own_write()
    test_l06_system_record_evidence()
    test_l07_rejections_and_noop()
    test_l08_owner_audit()
    test_l09_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
