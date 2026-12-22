# -*- coding: utf-8 -*-
"""Phase 6 主功能批处理验收：HP/NPC/线索/内容后台化 + KP 工具退出。

只覆盖本批必须保证的不变量：
1. 四个 world.* schema 只收 kp_output/fact_proposal；用户输入不产事实；
2. quote/evidence 逐字门控；world.hp 保留 rules 边界与受伤举证；
3. 抽取只登记提案，提交前零写；同一 scope 一次 commit_round 落账；
4. 提交阶段复用既有 writer：npc_bg/线索板/内容档案/npc_location/HP 事件；
5. 五个 KP 工具退出菜单与静态提示，并在运行时可拦截。
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import extract_route as er  # noqa: E402
from engine import state_access  # noqa: E402
from engine import tool_proposal as tp  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
import coc.clue_chain as clue_chain  # noqa: E402
import coc.npc_behavior as npc_behavior  # noqa: E402
import coc.structured_extraction as structured  # noqa: E402
import coc.trunk_tools as trunk_tools  # noqa: E402
from engine import game_loop  # noqa: E402


def check(label: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + label + (f" | {detail}" if detail else ""))
    if not cond:
        raise AssertionError(label)


class _Rules:
    def __init__(self, state: StateStore):
        self.state = state

    def set_hp(self, pc: dict, new_hp: int) -> None:
        self.state.update_entity(pc["id"], {"core": {"hp": new_hp}},
                                 source="rules_engine")


class _FakeLLM:
    def __init__(self, raw: str):
        self.raw = raw
        self.llm_calls = 0

    def fork(self):
        return self

    async def stream_chat(self, messages, tools, **kwargs):
        yield {"type": "delta", "text": self.raw}


def _register_owners() -> None:
    state_access.register_module_writes(
        "npc_behavior", ("npc_bg", "world_foundation", "event_log"))
    state_access.register_module_writes(
        "clue_chain", ("clue", "world_foundation", "event_log"))
    state_access.register_module_writes(
        "structured_extraction",
        ("extraction", "npc_location", "entity", "tag", "world_foundation",
         "entity_entry", "event_log", "event_apply"))


def _state(round_no: int = 1):
    state = StateStore()
    state.set_round(round_no)
    for t in ("npc_bg", "clue", "extraction", "npc_location"):
        state.register_type(t, 1, t)
    pc_id = state.create_entity(
        "pc", {"core": {"name": "调查员", "hp": 10, "hp_max": 10}})
    npc_id = state.create_entity(
        "npc", {"core": {"name": "老弗林"}})
    return state, pc_id, npc_id


def _extract(raw: str, schema: str, text: str, *, source=None):
    src = source or er.Source.kp_output(
        round=1, session="s1", quote=text)
    return asyncio.run(er.extract_events(
        _FakeLLM(raw), src, schema,
        context={"narrative": text, "kp_text": text}))


def _scope(state, rules, round_no: int = 1):
    return tp.ProposalScope(
        session_id="s1", round_no=round_no, state=state, rules=rules)


def test_schema_and_authority() -> None:
    print("-- 1. schema / authority / quote --")
    text = "木刺扎进手掌，你被木刺划伤，血从袖口渗出来。老弗林转身离开了这里。"
    hp = _extract(
        '{"severity":"minor","evidence":"你被木刺划伤，血从袖口渗出来。",'
        '"quote":"你被木刺划伤，血从袖口渗出来。","cause":"environment"}',
        "world.hp", text)
    check("world.hp kp_output 抽取成功", bool(hp.ok) and len(hp.proposals) == 1)
    check("world.hp source=kp_output/fact_proposal",
          hp.proposals[0].source.source_kind == "kp_output"
          and hp.proposals[0].source.authority == "fact_proposal")
    bad = _extract(
        '{"severity":"minor","evidence":"不在原文里的句子。",'
        '"quote":"不在原文里的句子。"}', "world.hp", text)
    check("world.hp 引文非逐字拒绝", not bad.ok and not bad.proposals)
    no_ev = _extract(
        '{"severity":"minor","quote":"你被木刺划伤，血从袖口渗出来。"}',
        "world.hp", text)
    check("world.hp 受伤缺 evidence 拒绝", not no_ev.ok)
    heal = _extract(
        '{"delta":2,"quote":"你被木刺划伤，血从袖口渗出来。"}',
        "world.hp", text)
    check("world.hp 正 delta 可治疗", bool(heal.ok) and len(heal.proposals) == 1)

    user = er.Source.user_input(round=1, quote=text)
    for schema, raw in (
        ("world.hp", '{"severity":"minor","evidence":"你被木刺划伤，血从袖口渗出来。",'
                     '"quote":"你被木刺划伤，血从袖口渗出来。"}'),
        ("world.npc", '{"updates":[],"departures":[]}'),
        ("world.clue", '{"clues":[]}'),
        ("world.content", '{"contents":[]}'),
    ):
        res = _extract(raw, schema, text, source=user)
        check(f"{schema} 用户输入不产事实",
              not res.ok and res.error == "authority_denied")

    npc = _extract(
        '{"updates":[{"npc":"老弗林","relation_note":"戒备",'
        '"history_note":"暗中留意","quote":"老弗林转身离开了这里。"}],'
        '"departures":[{"npc":"老弗林","to":"nearby","reason":"离开",'
        '"quote":"老弗林转身离开了这里。"}]}',
        "world.npc", text)
    check("world.npc 状态+离场两条提案",
          bool(npc.ok) and len(npc.proposals) == 2)
    clue = _extract(
        '{"clues":[{"name":"木刺","content":"手掌被木刺扎伤",'
        '"quote":"木刺扎进手掌"}]}', "world.clue", text)
    check("world.clue 抽取成功", bool(clue.ok) and len(clue.proposals) == 1)
    content = _extract(
        '{"contents":[{"entity":"老弗林","content_type":"message",'
        '"content_data":"去码头","quote":"老弗林转身离开了这里。"}]}',
        "world.content", text)
    check("world.content 抽取成功",
          bool(content.ok) and len(content.proposals) == 1)


def test_hp_commit() -> None:
    print("-- 2. HP：提案零写 → 提交 writer → rules/举证 --")
    state, pc_id, _ = _state()
    rules = _Rules(state)
    scope = _scope(state, rules)
    text = "木刺扎进手掌，你被木刺划伤，血从袖口渗出来。"
    res = _extract(
        '{"severity":"minor","evidence":"你被木刺划伤，血从袖口渗出来。",'
        '"quote":"你被木刺划伤，血从袖口渗出来。","cause":"environment"}',
        "world.hp", text)
    routed = er.dispatch(res.proposals[0], state=state, round_no=1,
                         scope=scope, kp_text=text)
    check("world.hp 登记提案", routed.ok and routed.result.get("proposed"))
    check("提交前 HP 零写", state.get_entity(pc_id)["data"]["core"]["hp"] == 10)
    report = tp.commit_round(scope, text, state=state)
    check("HP 单次提交成功", not report.rolled_back and len(report.committed) == 1)
    check("HP 经 rules.set_hp 落账",
          state.get_entity(pc_id)["data"]["core"]["hp"] == 9)
    claims = state.snapshot().get("typed_data", {}).get("injury_claims", {}) or {}
    check("受伤 claim 落账", bool(claims))
    # 无 rules 边界：writer 拒绝且零写
    state2, pc2, _ = _state()
    before = state2.get_entity(pc2)["data"]["core"]["hp"]
    out = trunk_tools.commit_world_hp(
        state2, 1, {"severity": "minor", "evidence": "x"}, rules=None)
    check("world.hp 无 rules 拒绝", bool(out.get("ok") is False)
          and state2.get_entity(pc2)["data"]["core"]["hp"] == before)
    # 跨轮同证据：判重不二次扣血
    state.set_round(2)
    scope2 = _scope(state, rules, round_no=2)
    res2 = _extract(
        '{"severity":"minor","evidence":"你被木刺划伤，血从袖口渗出来。",'
        '"quote":"你被木刺划伤，血从袖口渗出来。","cause":"environment"}',
        "world.hp", text)
    er.dispatch(res2.proposals[0], state=state, round_no=2, scope=scope2,
                kp_text=text)
    hp_before = state.get_entity(pc_id)["data"]["core"]["hp"]
    tp.commit_round(scope2, text, state=state)
    check("同证据跨轮不重复扣血",
          state.get_entity(pc_id)["data"]["core"]["hp"] == hp_before)


def test_npc_clue_content_commit() -> None:
    print("-- 3. NPC/线索/内容：同一 scope 一次 commit；新实体提交期解析 --")
    state, _, _ = _state(round_no=2)
    state.set_round(2)
    rules = _Rules(state)
    scope = _scope(state, rules, round_no=2)
    text = "老弗林转身离开了这里。他把写着去码头的纸条塞进你手里。"
    # 抽取时世界里还没有“新登记人”，提案先登记，提交前由实体扫描落册。
    npc_res = _extract(
        '{"updates":[{"npc":"新登记人","relation_note":"戒备",'
        '"quote":"老弗林转身离开了这里。"}],"departures":[]}',
        "world.npc", text)
    er.dispatch(npc_res.proposals[0], state=state, round_no=2, scope=scope,
                kp_text=text)
    content_res = _extract(
        '{"contents":[{"entity":"新登记人","content_type":"message",'
        '"content_data":"去码头","quote":"他把写着去码头的纸条塞进你手里。"}]}',
        "world.content", text)
    er.dispatch(content_res.proposals[0], state=state, round_no=2, scope=scope,
                kp_text=text)
    clue_res = _extract(
        '{"clues":[{"name":"去码头的纸条","content":"他塞来的纸条写着去码头",'
        '"linked_entity":"新登记人","quote":"他把写着去码头的纸条塞进你手里。"}]}',
        "world.clue", text)
    er.dispatch(clue_res.proposals[0], state=state, round_no=2, scope=scope,
                kp_text=text)
    # 提交前：实体不存在，三个域都不该有写入。
    check("提交前 NPC/线索/内容零写",
          not state.get_data("npc_bg", "store", {})
          and not state.get_data("clue", "board", {})
          and not state.get_data("extraction", "contents", {}))
    # 模拟同轮 entity_scan 在提交前落册（真实路径由 world.entity 提案先应用）。
    new_id = state.create_entity(
        "npc", {"core": {"name": "新登记人"}}, source="entity_scan")
    report = tp.commit_round(scope, text, state=state)
    check("同一 scope 一次提交四域", not report.rolled_back
          and len(report.committed) == 3)
    store = state.get_data("npc_bg", "store", {})
    check("NPC writer 状态落账", new_id in store
          and store[new_id].get("relation") == "戒备")
    contents = state.get_data("extraction", "contents", {})
    check("内容 writer 落账", len(contents) == 1
          and next(iter(contents.values()))["entity_id"] == new_id)
    board = state.get_data("clue", "board", {})
    check("线索 writer 落账", len(board) == 1
          and next(iter(board.values()))["linked_entity"] == new_id)


def test_menu_and_static() -> None:
    print("-- 4. KP 菜单/运行拦截/静态提示退出 --")
    retired = set(game_loop._KP_RETIRED_HIDDEN_TOOLS)
    blocked = set(game_loop._KP_RUNTIME_BLOCKED_TOOLS)
    for name in ("trunk__change_hp", "gen__update_npc_state",
                 "gen__npc_depart", "gen__register_clue",
                 "gen__register_content"):
        check(f"{name} 退出菜单", name in retired)
        check(f"{name} 运行时拦截", name in blocked)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for fn in ("kp_general.txt", "kp_general_recheck.txt"):
        with open(os.path.join(root, "prompts", fn), encoding="utf-8") as f:
            text = f.read()
        for name in ("trunk__change_hp", "gen__update_npc_state",
                     "gen__npc_depart", "gen__register_clue",
                     "gen__register_content"):
            check(f"{fn} 不含 {name}", name not in text)


def main() -> None:
    _register_owners()
    test_schema_and_authority()
    test_hp_commit()
    test_npc_clue_content_commit()
    test_menu_and_static()
    print("Phase 6 主功能批处理：通过")


if __name__ == "__main__":
    main()
