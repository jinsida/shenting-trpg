# -*- coding: utf-8 -*-
"""Phase 7 剩余 KP 工具后台化验收。

覆盖本批不变量：
1. 六域（time_context / note_temp / ammo / undercurrent / major_event /
   bond_event）只收 kp_output/fact_proposal；用户输入不产事实；quote 逐字门控；
2. 抽取只登记提案，提交前零写；同一 scope 一次 commit_round 落账；
3. 提交阶段复用既有 writer/唯一写面（clock / extraction.temp /
   inventory.adjust_count / undercurrent / major_event / rapport）；
4. set_slice_mode 按 user_input 控制提案（authority=proposal）处理，
   不是世界事实；commit 写 slice.current + 事件；
5. 七件工具退出 KP 菜单/static/运行时调用面；内部 handler 仍注册可直调；
   KP 菜单最终只保留只读 gen__query_state。
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)

from engine import extract_route as er  # noqa: E402
from engine import state_access  # noqa: E402
from engine import tool_proposal as tp  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
import coc.time_flow as time_flow  # noqa: E402
import coc.structured_extraction as structured  # noqa: E402
import coc.undercurrent as undercurrent  # noqa: E402
import coc.major_event as major_event  # noqa: E402
import coc.social_rapport as social_rapport  # noqa: E402
import coc.world_foundation_slice as slice_mod  # noqa: E402
from engine import game_loop  # noqa: E402

RETIRED7 = (
    "gen__note_time_context",
    "gen__set_slice_mode",
    "gen__reveal_undercurrent",
    "gen__use_ammo",
    "gen__note_temp",
    "gen__stage_major_event",
    "gen__bond_event",
)

TEXT = (
    "1926年的初秋，灰港起了雾。墙上有新鲜划痕。"
    "老弗林低声说：夜里有人往仓房搬东西。"
    "你扣下扳机，枪声在雾里散开。你把雾里的异样看在眼里。"
    "你和老弗林交换了一个眼神。钟楼失火了。"
)


def check(label: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + label
          + (f" | {detail}" if detail else ""))
    if not cond:
        raise AssertionError(label)


class _FakeLLM:
    def __init__(self, raw: str):
        self.raw = raw
        self.llm_calls = 0

    def fork(self):
        return self

    async def stream_chat(self, messages, tools, **kwargs):
        self.llm_calls += 1
        yield {"type": "delta", "text": self.raw}


def _register_owners() -> None:
    state_access.register_module_writes(
        "time_flow", ("clock", "event_log"))
    state_access.register_module_writes(
        "structured_extraction",
        ("extraction", "entity", "npc_location", "event_log"))
    state_access.register_module_writes(
        "undercurrent", ("undercurrent", "event_log"))
    state_access.register_module_writes(
        "major_event", ("major_event", "event_log"))
    state_access.register_module_writes(
        "social_rapport", ("rapport", "event_log"))
    state_access.register_module_writes(
        "world_foundation_slice", ("slice", "event_log"))


def _state(round_no: int = 1):
    state = StateStore()
    state.set_round(round_no)
    for t in ("clock", "extraction", "undercurrent", "major_event",
              "rapport", "slice"):
        state.register_type(t, 1, t)
    state.set_data("clock", "now",
                   {"day": 1, "slot": "上午",
                    "year_note": None, "season": None})
    state.set_data("undercurrent", "pressure", 50.0)
    item_id = state.create_entity(
        "item", {"core": {"name": "左轮手枪", "count": 6}})
    pc_id = state.create_entity(
        "pc", {"core": {"name": "调查员", "hp": 10, "hp_max": 10,
                        "possessions": [item_id]}})
    npc_id = state.create_entity(
        "npc", {"core": {"name": "老弗林"}})
    return state, pc_id, item_id, npc_id


def _extract(raw: str, schema: str, text: str, *, source=None):
    src = source or er.Source.kp_output(round=1, session="s1", quote=text)
    return asyncio.run(er.extract_events(
        _FakeLLM(raw), src, schema,
        context={"narrative": text, "kp_text": text}))


RAW = {
    "world.time_context":
        '{"year":"1926年","season":"初秋","quote":"1926年的初秋，灰港起了雾。"}',
    "world.note_temp":
        '{"notes":[{"text":"墙上有新鲜划痕","kind":"异常行为",'
        '"quote":"墙上有新鲜划痕。"}]}',
    "world.ammo":
        '{"shots":[{"item_id":"item_1","item_name":"左轮手枪","rounds":2,'
        '"quote":"你扣下扳机，枪声在雾里散开。"}]}',
    "world.undercurrent":
        '{"reveals":[{"query":"雾里的异样",'
        '"quote":"你把雾里的异样看在眼里。"}]}',
    "world.major_event":
        '{"events":[{"name":"钟楼失火","scale":"重",'
        '"quote":"钟楼失火了。"}]}',
    "world.bond_event":
        '{"bonds":[{"npc_name":"老弗林","event_type":"心照不宣",'
        '"note":"交换眼神","quote":"你和老弗林交换了一个眼神。"}]}',
}
BAD_QUOTE_RAW = {
    "world.time_context":
        '{"year":"1926年","season":"初秋","quote":"不在原文里的句子。"}',
    "world.note_temp":
        '{"notes":[{"text":"墙上有新鲜划痕","kind":"异常行为",'
        '"quote":"不在原文里的句子。"}]}',
    "world.ammo":
        '{"shots":[{"item_id":"item_1","rounds":2,'
        '"quote":"不在原文里的句子。"}]}',
    "world.undercurrent":
        '{"reveals":[{"query":"雾里的异样",'
        '"quote":"不在原文里的句子。"}]}',
    "world.major_event":
        '{"events":[{"name":"钟楼失火","scale":"重",'
        '"quote":"不在原文里的句子。"}]}',
    "world.bond_event":
        '{"bonds":[{"npc_name":"老弗林","event_type":"心照不宣",'
        '"quote":"不在原文里的句子。"}]}',
}


def test_schema_and_authority() -> None:
    print("-- 1. schema / authority / quote --")
    user = er.Source.user_input(round=1, quote=TEXT)
    for schema, raw in RAW.items():
        res = _extract(raw, schema, TEXT)
        check(f"{schema} kp_output 抽取成功",
              bool(res.ok) and len(res.proposals) >= 1)
        check(f"{schema} source=kp_output/fact_proposal",
              res.proposals[0].source.source_kind == "kp_output"
              and res.proposals[0].source.authority == "fact_proposal")
        denied = _extract(raw, schema, TEXT, source=user)
        check(f"{schema} 用户输入不产事实",
              not denied.ok and denied.error == "authority_denied")
        bad = _extract(BAD_QUOTE_RAW[schema], schema, TEXT)
        check(f"{schema} 引文非逐字拒绝", not bad.proposals,
              f"parse_error={bad.parse_error}")


def test_single_scope_commit() -> None:
    print("-- 2. 单轮单 scope 单 commit：提交前零写 → 提交复用现有写面 --")
    state, pc_id, item_id, npc_id = _state(1)
    scope = tp.ProposalScope(session_id="s1", round_no=1, state=state)
    reports = []
    for schema, raw in RAW.items():
        res = _extract(raw, schema, TEXT)
        check(f"{schema} 抽取成功", bool(res.ok) and len(res.proposals) == 1)
        routed = er.dispatch(
            res.proposals[0], state=state, round_no=1, scope=scope,
            kp_text=TEXT)
        check(f"{schema} 登记提案", bool(routed.ok)
              and bool((routed.result or {}).get("proposed")),
              f"result={routed.result}")
    # set_slice_mode：玩家明示控制（user_input proposal），零 LLM。
    slice_rep = slice_mod.extract_slice_mode_event(
        state, 1, player_input="我想改成完全独立，就本场景。",
        scope=scope, session_id="s1")
    check("control.slice_mode 从玩家输入登记控制提案",
          bool(slice_rep.get("triggered"))
          and bool((slice_rep.get("write") or {}).get("proposed")),
          str(slice_rep.get("write")))
    check("slice 控制提案 source=user_input / authority=proposal",
          slice_rep["source"]["source_kind"] == "user_input"
          and slice_rep["source"]["authority"] == "proposal")

    # 提交前：所有域零写。
    check("提交前 clock 零写",
          state.get_data("clock", "now")["year_note"] is None
          and state.get_data("clock", "now")["season"] is None)
    check("提交前临时便签零写",
          not (state.get_data("extraction", "temp", []) or []))
    check("提交前弹药计数零写",
          state.get_entity(item_id)["data"]["core"]["count"] == 6)
    check("提交前暗流压力零写",
          float(state.get_data("undercurrent", "pressure", 0)) == 50.0)
    check("提交前重大变故零写",
          not state.get_data("major_event", "current", None))
    check("提交前社交默契零写",
          not state.get_data("rapport", "store", {}))
    check("提交前切片模式零写",
          not state.get_data("slice", "current", None))

    report = tp.commit_round(scope, TEXT, state=state)
    check("同一 scope 一次提交成功",
          not report.rolled_back and len(report.committed) == 7,
          f"committed={len(report.committed)} rejected={report.rejected} "
          f"error={report.error}")
    now = state.get_data("clock", "now")
    check("time_context 写 clock.now（year_note/season）",
          now["year_note"] == "1926年" and now["season"] == "初秋")
    temp = state.get_data("extraction", "temp", []) or []
    check("note_temp 写 extraction.temp/temp_counter",
          len(temp) == 1 and temp[0]["text"] == "墙上有新鲜划痕"
          and temp[0]["kind"] == "异常行为"
          and int(state.get_data("extraction", "temp_counter", 0)) == 1)
    check("ammo 经 inventory 唯一计数写面扣减 6→4",
          state.get_entity(item_id)["data"]["core"]["count"] == 4)
    check("undercurrent 扣压 50→35 并写事件",
          float(state.get_data("undercurrent", "pressure", 0)) == 35.0)
    cur = state.get_data("major_event", "current", None)
    check("major_event 进入预兆并记录名称/规模",
          isinstance(cur, dict) and cur.get("stage") == "预兆"
          and cur.get("name") == "钟楼失火" and cur.get("scale") == "重")
    store = state.get_data("rapport", "store", {}) or {}
    pair = store.get(npc_id)
    check("bond_event 写 rapport.store（等级/事件）",
          isinstance(pair, dict) and pair.get("level") == 1
          and pair["events"][0]["type"] == "心照不宣")
    sl = state.get_data("slice", "current", None)
    check("set_slice_mode 写 slice.current（玩家控制）",
          isinstance(sl, dict) and sl.get("mode") == "完全独立"
          and sl.get("scope") == "本场景")
    events = state.get_events(limit=200) or []
    check("暗流/重大变故/社交默契/切片事件写入",
          any(e.get("actor") == "暗流涌动" for e in events)
          and any(e.get("actor") == "重大变故" for e in events)
          and any(e.get("actor") == "社交默契" for e in events)
          and any(e.get("actor") == "地基切片" for e in events))


def test_authority_boundary_at_commit() -> None:
    print("-- 3. commit 再复核 authority（用户输入不能混入事实写面）--")
    state, _, item_id, _ = _state(1)
    # 把事实 op 挂在 user_input/proposal 提案上：提交口必须拒绝并回滚。
    scope = tp.ProposalScope(session_id="s1", round_no=1, state=state)
    builder = tp.ProposalBuilder(
        scope, tool="world.note_temp", intent_id="bad:1", args={},
        writer="structured_extraction", call_seq=0, draft_text=TEXT,
        source_kind="user_input", authority="proposal",
        event_type="world.note_temp")
    builder.add_system_record()
    builder.apply_world_note_temp({"text": "伪造便签", "kind": "观察"})
    scope.add_proposal(builder.build())
    report = tp.commit_round(scope, TEXT, state=state)
    check("user_input/proposal 不能写事实 op",
          report.rolled_back
          and "world_fact_authority_required" in str(report.error),
          f"error={report.error}")
    check("拒绝后事实状态零写",
          not (state.get_data("extraction", "temp", []) or []))

    # 反过来：fact_proposal 不能冒充玩家控制提案写 slice。
    state2, _, _, _ = _state(1)
    scope2 = tp.ProposalScope(session_id="s1", round_no=1, state=state2)
    builder2 = tp.ProposalBuilder(
        scope2, tool="control.slice_mode", intent_id="bad:2", args={},
        writer="world_foundation_slice", call_seq=0, draft_text=TEXT,
        source_kind="kp_output", authority="fact_proposal",
        event_type="control.slice_mode")
    builder2.add_system_record()
    builder2.apply_slice_mode({"mode": "完全独立", "scope": "全局"})
    scope2.add_proposal(builder2.build())
    report2 = tp.commit_round(scope2, TEXT, state=state2)
    check("fact_proposal 不能写玩家控制 op",
          report2.rolled_back
          and "slice_control_authority_required" in str(report2.error),
          f"error={report2.error}")
    check("拒绝后 slice 状态零写",
          not state2.get_data("slice", "current", None))


def test_menu_and_static() -> None:
    print("-- 4. KP 菜单/运行时拦截/静态提示退出 --")
    retired = set(game_loop._KP_RETIRED_HIDDEN_TOOLS)
    blocked = set(game_loop._KP_RUNTIME_BLOCKED_TOOLS)
    for name in RETIRED7:
        check(f"{name} 退出菜单集合", name in retired)
        check(f"{name} 运行时拦截", name in blocked)

    from config import ERROR_HINTS  # noqa: E402
    from engine.llm_client import LLMClient  # noqa: E402
    from coc import coc_mock  # noqa: E402
    from coc.assembly import build_coc_engine  # noqa: E402
    from coc.module_registry import MODULE_CLASSES  # noqa: E402

    def _tool_names(tools):
        return [str(((t or {}).get("function") or {}).get("name") or "")
                for t in tools]

    with tempfile.TemporaryDirectory(prefix="phase7-bg-") as tmp_saves:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=ERROR_HINTS),
            saves_dir=tmp_saves)
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        engine.get_module("module_config_parser").load_config()
        menu = _tool_names(engine.kp_tools())
        check("KP 菜单最终只保留 gen__query_state",
              tuple(menu) == ("gen__query_state",), f"menu={menu}")
        check("七件工具仍注册在网关（内部 handler 直调保留）",
              all(engine.gateway.has_tool(n) for n in RETIRED7),
              f"missing={[n for n in RETIRED7 if not engine.gateway.has_tool(n)]}")

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for fn in ("kp_general.txt", "kp_general_recheck.txt"):
        with open(os.path.join(root, "prompts", fn), encoding="utf-8") as f:
            prompt = f.read()
        check(f"{fn} 不含七个已后台化工具名",
              all(n not in prompt for n in RETIRED7),
              f"present={[n for n in RETIRED7 if n in prompt]}")


def main() -> None:
    _register_owners()
    test_schema_and_authority()
    test_single_scope_commit()
    test_authority_boundary_at_commit()
    test_menu_and_static()
    print("Phase 7 剩余工具后台化：通过")


if __name__ == "__main__":
    main()
