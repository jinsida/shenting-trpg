# -*- coding: utf-8 -*-
"""信息状态与因果母体测试。


覆盖
----
1. 状态类型：``information_state`` 独立扩展类型；register_type 幂等；不进
   ``config.CORE_STATE_TYPES``；字段精确为约定十二字段；
2. 三母体与必需角色槽：缺模板/缺必需槽/kind 不匹配/confirmed 未绑定 → 拒绝
   且零写入；别名槽归一；
3. 未知来源：``source=unknown`` 允许，但必须模板 + provisional；不得
   player_knows_source=True；不得编造具体因果（未给槽时拒绝；省略值须显式
   unknown）；confirmed 未绑定 → 拒绝；
4. 玩家知识边界：未揭示来源时 ``player_view`` 只给 observation，不吐
   cause/source；揭示后也只多 source、永不吐 cause；
5. acknowledge/capture：明确声音/传闻 → provisional（source=unknown、角色槽
   unknown）；普通比喻/气味/否定句不入库；无捕获零写入；重复捕获去重；
6. query_evidence：声音/传闻优先解析 info_id；无 info 时绝不指成最近 NPC
   （clarify）；多 info → clarify；证据/渲染不泄露后台 source/cause；显式
   实体等既有查询不变；
7. game_loop：生成后调用 capture；只写 information_state；关态回退零写入；
   普通叙事路径不变。

运行：``python -X utf8 -B tests/test_information_state.py``
不联网（Mock 后端）；临时 saves；不写 logs/__pycache__。
"""
from __future__ import annotations

import asyncio
import copy
import importlib
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["ENGINE_MOCK"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from coc import information_state as info  # noqa: E402
from coc import query_evidence as qe  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import narrative_log  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
EXPECTED_FIELDS = {
    "info_id", "kind", "observation", "player_claim", "source",
    "cause_template", "cause_bindings", "truth_status",
    "player_knows_source", "evidence_quote", "round", "status",
}
SOUND_BINDINGS_UNKNOWN = {
    "emitter": "unknown", "mechanism": "unknown", "location": "unknown",
}
RUMOR_BINDINGS_UNKNOWN = {
    "origin": "unknown", "claim": "unknown", "channel": "unknown",
}
STATE_CHANGE_BINDINGS = {
    "subject": "npc_1", "before": "亮", "after": "灭", "cause": "风吹",
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def _snapshot(state: StateStore) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def _seed_npc(state: StateStore) -> tuple[str, str]:
    state.register_type("clock")
    place = state.create_entity("place", {"core": {"name": "旧屋"}})
    npc = state.create_entity(
        "npc", {"core": {"name": "守夜人沈伯", "aliases": ["沈伯"]}})
    entity_model.set_placement(state, npc, scene_id=place)
    state.set_data("clock", "now", {"place": "旧屋"}, source="test")
    return place, npc


# ============================================================
# 1. 类型 / 字段 / 幂等 / 非核心冻结表
# ============================================================
def test_type_and_fields() -> None:
    print("-- 状态类型 / 字段 / 注册幂等 --")
    state = StateStore()
    check("information_state 不在 CORE_STATE_TYPES 冻结表",
          "information_state" not in config.CORE_STATE_TYPES,
          repr(sorted(config.CORE_STATE_TYPES)))
    info.register_type(state)
    info.register_type(state)
    types = state.list_types()
    check("register_type 幂等后类型存在且 core=False",
          "information_state" in types
          and types["information_state"].get("core") is False,
          repr(types.get("information_state")))

    res = info.admit_info(
        state, kind="sound", observation="那声音从长椅后面来。",
        source="unknown", cause_template="sound_cause_v1",
        cause_bindings=SOUND_BINDINGS_UNKNOWN,
        truth_status="provisional", round=2)
    rec = info.get_info(state, res.get("info_id"))
    check("admit_info 成功", res.get("ok") is True, repr(res))
    check("记录字段精确为约定十二字段",
          set(rec) == EXPECTED_FIELDS, repr(sorted(rec)))
    check("info_id 自动分配并回填", rec.get("info_id") == res.get("info_id")
          and str(rec.get("info_id")).startswith("info_"), repr(rec))
    check("STATE_TYPE 常量正确", info.STATE_TYPE == "information_state")
    check("admit 失败不写入：缺 observation",
          info.admit_info(
              state, kind="sound", observation="", source="unknown",
              cause_template="sound_cause_v1",
              cause_bindings=SOUND_BINDINGS_UNKNOWN).get("ok") is False)


# ============================================================
# 2. 模板与必需角色槽
# ============================================================
def test_templates_and_roles() -> None:
    print("-- 三母体 / 必需角色槽 --")
    state = StateStore()
    before = _snapshot(state)
    check("三母体已定义",
          set(info.TEMPLATES) == {"sound_cause_v1", "rumor_v1",
                                  "state_change_v1"},
          repr(sorted(info.TEMPLATES)))

    bad_template = info.admit_info(
        state, kind="sound", observation="响声", source="unknown",
        cause_template="no_such_template",
        cause_bindings=SOUND_BINDINGS_UNKNOWN)
    check("未知模板 → invalid_template 且零写入",
          bad_template.get("ok") is False
          and bad_template.get("reason") == "invalid_template"
          and _snapshot(state) == before, repr(bad_template))

    bad_kind = info.admit_info(
        state, kind="rumor", observation="响声", source="unknown",
        cause_template="sound_cause_v1",
        cause_bindings=SOUND_BINDINGS_UNKNOWN)
    check("kind 与模板不一致 → 拒绝且零写入",
          bad_kind.get("ok") is False
          and bad_kind.get("reason") == "kind_template_mismatch"
          and _snapshot(state) == before, repr(bad_kind))

    missing = info.admit_info(
        state, kind="sound", observation="响声", source="unknown",
        cause_template="sound_cause_v1",
        cause_bindings={"emitter": "unknown"})
    check("缺必需角色槽 → missing_required_role 且零写入",
          missing.get("ok") is False
          and str(missing.get("reason", "")).startswith(
              "missing_required_role:")
          and _snapshot(state) == before, repr(missing))

    rumor_missing = info.admit_info(
        state, kind="rumor", observation="传闻井里有东西。", source="unknown",
        cause_template="rumor_v1", cause_bindings={"origin": "unknown"})
    check("rumor 缺必需角色槽 → 拒绝且零写入",
          rumor_missing.get("ok") is False
          and str(rumor_missing.get("reason", "")).startswith(
              "missing_required_role:")
          and _snapshot(state) == before, repr(rumor_missing))

    change_missing = info.admit_info(
        state, kind="state_change", observation="灯灭了。", source="npc_1",
        cause_template="state_change_v1",
        cause_bindings={"subject": "npc_1", "before": "亮",
                        "after": "灭"})
    check("state_change 缺 cause → 拒绝且零写入",
          change_missing.get("ok") is False
          and "cause" in str(change_missing.get("reason", ""))
          and _snapshot(state) == before, repr(change_missing))

    alias_res = info.admit_info(
        state, kind="sound", observation="钟声从远处传来。", source="npc_1",
        cause_template="sound_cause_v1",
        cause_bindings={"source": "钟楼", "cause": "风", "place": "山腰"},
        truth_status="provisional", round=3)
    check("角色槽别名归一（source/cause/place → emitter/mechanism/location）",
          alias_res.get("ok") is True
          and alias_res["record"]["cause_bindings"].get("emitter") == "钟楼"
          and alias_res["record"]["cause_bindings"].get("mechanism") == "风"
          and alias_res["record"]["cause_bindings"].get("location") == "山腰",
          repr(alias_res))

    change_res = info.admit_info(
        state, kind="state_change", observation="灯灭了。", source="npc_1",
        cause_template="state_change_v1",
        cause_bindings=STATE_CHANGE_BINDINGS,
        truth_status="confirmed", round=4)
    check("state_change_v1 完整角色槽 → 成功",
          change_res.get("ok") is True, repr(change_res))

    rumor_res = info.admit_info(
        state, kind="rumor", observation="镇上传闻井里有东西。", source="npc_1",
        cause_template="rumor_v1", cause_bindings=RUMOR_BINDINGS_UNKNOWN,
        truth_status="provisional", round=5)
    check("rumor_v1 完整角色槽（unknown）→ provisional 成功",
          rumor_res.get("ok") is True
          and rumor_res["record"]["truth_status"] == "provisional",
          repr(rumor_res))


# ============================================================
# 3. 未知来源 / provisional / 不伪造具体因果
# ============================================================
def test_unknown_source() -> None:
    print("-- 未知来源 / provisional --")
    state = StateStore()
    res = info.admit_info(
        state, kind="sound", observation="远处有脚步声。",
        source="unknown", cause_template="sound_cause_v1",
        cause_bindings=SOUND_BINDINGS_UNKNOWN, round=1)
    rec = info.get_info(state, res.get("info_id"))
    check("source=unknown 允许（有模板 + provisional）",
          res.get("ok") is True
          and rec.get("source") == "unknown"
          and rec.get("cause_template") == "sound_cause_v1"
          and rec.get("truth_status") == "provisional",
          repr(rec))
    check("unknown 来源不伪造具体因果：角色槽保持 unknown",
          rec.get("cause_bindings") == SOUND_BINDINGS_UNKNOWN,
          repr(rec.get("cause_bindings")))

    before = _snapshot(state)
    no_template = info.admit_info(
        state, kind="sound", observation="远处有脚步声。",
        source="unknown", cause_template="",
        cause_bindings=SOUND_BINDINGS_UNKNOWN)
    check("未知来源但缺模板 → 拒绝且零写入",
          no_template.get("ok") is False
          and no_template.get("reason") == "invalid_template"
          and _snapshot(state) == before, repr(no_template))

    confirmed_unknown = info.admit_info(
        state, kind="sound", observation="远处有脚步声。",
        source="unknown", cause_template="sound_cause_v1",
        cause_bindings=SOUND_BINDINGS_UNKNOWN,
        truth_status="confirmed")
    check("未知来源不得 confirmed → unknown_source_requires_provisional",
          confirmed_unknown.get("ok") is False
          and confirmed_unknown.get("reason")
          == "unknown_source_requires_provisional"
          and _snapshot(state) == before, repr(confirmed_unknown))

    known_unknown = info.admit_info(
        state, kind="sound", observation="远处有脚步声。",
        source="unknown", cause_template="sound_cause_v1",
        cause_bindings=SOUND_BINDINGS_UNKNOWN,
        player_knows_source=True)
    check("unknown 来源不得 player_knows_source=True",
          known_unknown.get("ok") is False
          and known_unknown.get("reason") == "unknown_source_cannot_be_known"
          and _snapshot(state) == before, repr(known_unknown))

    unbound_confirmed = info.admit_info(
        state, kind="sound", observation="远处有脚步声。",
        source="npc_1", cause_template="sound_cause_v1",
        cause_bindings=SOUND_BINDINGS_UNKNOWN,
        truth_status="confirmed")
    check("confirmed 但角色槽未绑定 → 拒绝且零写入",
          unbound_confirmed.get("ok") is False
          and str(unbound_confirmed.get("reason", "")).startswith(
              "unbound_required_role:")
          and _snapshot(state) == before, repr(unbound_confirmed))


# ============================================================
# 4. 玩家知识边界
# ============================================================
def test_player_view_boundary() -> None:
    print("-- 玩家知识边界（player_view）--")
    state = StateStore()
    res = info.admit_info(
        state, kind="sound", observation="那声音从长椅后面来。",
        source="npc_1", cause_template="sound_cause_v1",
        cause_bindings={"emitter": "钟楼", "mechanism": "风",
                        "location": "长椅后"},
        truth_status="confirmed", player_knows_source=False, round=2)
    rec = info.get_info(state, res.get("info_id"))
    view = info.player_view(rec)
    check("未揭示来源：player_view 只给 observation",
          view == {"observation": "那声音从长椅后面来。"}, repr(view))
    check("未揭示来源：不吐 source / cause / truth",
          "source" not in view and "cause_template" not in view
          and "cause_bindings" not in view and "truth_status" not in view,
          repr(view))
    dumped = json.dumps(view, ensure_ascii=False)
    check("未揭示来源：后台值（npc_1/钟楼/风）不在玩家视图",
          "npc_1" not in dumped and "钟楼" not in dumped and "风" not in dumped,
          dumped)

    state_view = info.player_view(state, rec.get("info_id"))
    check("player_view(state, info_id) 同样只给 observation",
          state_view == {"observation": "那声音从长椅后面来。"},
          repr(state_view))

    revealed = dict(rec)
    revealed["player_knows_source"] = True
    view2 = info.player_view(revealed)
    check("揭示来源后附带 source，但永不吐 cause",
          view2.get("observation") == "那声音从长椅后面来。"
          and view2.get("source") == "npc_1"
          and "cause_template" not in view2
          and "cause_bindings" not in view2,
          repr(view2))

    unknown_rec = dict(rec)
    unknown_rec["source"] = "unknown"
    unknown_rec["player_knows_source"] = True
    check("source=unknown 即使标记已知也不吐 source",
          info.player_view(unknown_rec) == {"observation": "那声音从长椅后面来。"},
          repr(info.player_view(unknown_rec)))


# ============================================================
# 5. capture_from_narrative
# ============================================================
def test_capture_sound_and_rumor() -> None:
    print("-- capture_from_narrative：明确声音/传闻 → provisional --")
    state = StateStore()
    text = "脚步声从走廊尽头传来，停在了门外。"
    res = info.capture_from_narrative(state, text, round_no=6)
    check("明确声音被捕获", res.get("count") == 1
          and len(res.get("captured") or []) == 1, repr(res))
    rec = res["captured"][0]
    check("捕获记录为 provisional / source=unknown / 玩家不知来源",
          rec.get("truth_status") == "provisional"
          and rec.get("source") == "unknown"
          and rec.get("player_knows_source") is False,
          repr(rec))
    check("捕获记录保留模板与 unknown 角色槽（不编具体因果）",
          rec.get("cause_template") == "sound_cause_v1"
          and rec.get("cause_bindings") == SOUND_BINDINGS_UNKNOWN,
          repr(rec))
    check("捕获 observation/evidence_quote 是原文片段",
          rec.get("observation") in text and rec.get("evidence_quote") in text,
          repr(rec))
    check("捕获记录字段精确为十二字段",
          set(rec) == EXPECTED_FIELDS, repr(sorted(rec)))
    check("capture 注册 information_state（扩展类型）",
          "information_state" in state.list_types()
          and state.list_types()["information_state"].get("core") is False,
          repr(state.list_types().get("information_state")))

    rumor_state = StateStore()
    r2 = info.capture_from_narrative(
        rumor_state, "镇上传闻，井里有东西。", round_no=7)
    check("明确传闻被捕获为 rumor_v1",
          r2.get("count") == 1
          and r2["captured"][0].get("kind") == "rumor"
          and r2["captured"][0].get("cause_template") == "rumor_v1"
          and r2["captured"][0].get("truth_status") == "provisional"
          and r2["captured"][0].get("cause_bindings")
          == RUMOR_BINDINGS_UNKNOWN,
          repr(r2))

    again = info.capture_from_narrative(
        rumor_state, "镇上传闻，井里有东西。", round_no=8)
    check("重复同文捕获去重（不重复入库）",
          again.get("count") == 0
          and len(info.list_infos(rumor_state)) == 1, repr(again))


def test_capture_ignores_metaphor_smell_negation() -> None:
    print("-- capture 不入库：普通比喻/气味/否定/无信息 --")
    state = StateStore()
    before = _snapshot(state)
    samples = [
        "空气里有一股腐烂的气味，像坏掉的鱼。",
        "他的沉默像一块生锈的铁。",
        "屋里没有声音。",
        "你什么也没听见，四周静得像死了。",
        "雨停了，云层裂开一道口子。",
        "// 这是 OOC 行，提到声音和传闻也不入库。",
    ]
    total = 0
    for sample in samples:
        res = info.capture_from_narrative(state, sample, round_no=1)
        total += int(res.get("count") or 0)
    check("比喻/气味/否定/OOC 不捕获", total == 0, f"count={total}")
    check("无捕获时整状态快照不变（不注册类型、不写表）",
          _snapshot(state) == before, "state mutated")
    check("无捕获时 information_state 未注册",
          "information_state" not in state.list_types(),
          repr(state.list_types()))


def test_capture_only_writes_own_type() -> None:
    print("-- capture 只写 information_state，不写其它状态 --")
    state = StateStore()
    _seed_npc(state)
    before = state.snapshot()
    res = info.capture_from_narrative(
        state, "那声音从长椅后面来。", round_no=2)
    after = state.snapshot()
    check("捕获成功", res.get("count") == 1, repr(res))
    for key in ("entities", "id_counters", "tags", "tag_index", "events",
                "foundation_layers", "round_no"):
        check("capture 不改 " + key, after[key] == before[key],
              repr({key: after[key]}))
    expected_typed = copy.deepcopy(before["typed_data"])
    expected_typed["information_state"] = {
        "infos": {r["info_id"]: r for r in res["captured"]},
        "next_seq": 2,
    }
    check("typed_data 只多 information_state（infos/next_seq）",
          after["typed_data"] == expected_typed,
          repr(sorted(after["typed_data"].keys())))


# ============================================================
# 6. query_evidence 指代：info_id 优先 / 不落 NPC / 不泄露
# ============================================================
def _seed_query_state() -> tuple[StateStore, dict, list[dict]]:
    state = StateStore()
    state.register_type("clock")
    place, npc = _seed_npc(state)
    recent = [
        {"role": "user", "content": "我问沈伯那声音。"},
        {"role": "assistant",
         "content": "沈伯说：“他们都说看一眼就回来。”"
                    "那声音从长椅后面来，很深、很沉。"},
    ]
    return state, {"place": place, "npc": npc}, recent


def test_query_info_resolution_and_boundary() -> None:
    print("-- query_evidence：声音优先 info_id / 不落 NPC / 不泄露 --")
    state, ids, recent = _seed_query_state()
    observation = "那声音从长椅后面来，很深、很沉。"
    res = info.admit_info(
        state, kind="sound", observation=observation,
        source=ids["npc"], cause_template="sound_cause_v1",
        cause_bindings={"emitter": "钟楼", "mechanism": "风",
                        "location": "长椅后"},
        truth_status="provisional", player_knows_source=False,
        evidence_quote=observation, round=2)
    info_id = res["info_id"]

    before = _snapshot(state)
    ref = qe.resolve_reference(state, "那声音的质感怎么样？",
                               history=recent, round_no=2)
    check("声音指代解析到 info_id（非 NPC）",
          ref.get("resolved") is True
          and ref.get("info_id") == info_id
          and ref.get("entity_id") == ""
          and ref.get("entity_ids") == []
          and ref.get("info_resolved") is True,
          repr(ref))
    route = qe.route_query(state, "那声音的质感怎么样？",
                           history=recent, round_no=2)
    check("声音指代路由 evidence 且带 info_id",
          route.get("route") == "evidence"
          and route.get("clarify") is False
          and route.get("info_id") == info_id
          and route.get("entity_ids") == [],
          repr({k: route.get(k) for k in
                ("route", "reason", "info_id", "entity_ids")}))
    items = route.get("items") or []
    check("证据包只给 observation（1 条）",
          len(items) == 1 and items[0].get("quote") == observation,
          repr(items))
    dumped = json.dumps(items, ensure_ascii=False)
    check("证据不泄露后台 source/cause",
          ids["npc"] not in dumped and "钟楼" not in dumped
          and "sound_cause_v1" not in dumped and "cause_bindings" not in dumped,
          dumped)
    rendered = qe.render_evidence(items)
    check("渲染块不泄露后台 source/cause",
          observation in rendered and ids["npc"] not in rendered
          and "钟楼" not in rendered and "sound_cause_v1" not in rendered,
          rendered)
    check("route_query 严格只读（不写状态）",
          _snapshot(state) == before, "state mutated")

    # 玩家已揭示来源时，玩家视图可含 source，但证据/渲染仍只给 observation。
    revealed = dict(info.get_info(state, info_id))
    revealed["player_knows_source"] = True
    check("player_view 揭示后含 source、仍无 cause",
          info.player_view(revealed).get("source") == ids["npc"]
          and "cause_template" not in info.player_view(revealed),
          repr(info.player_view(revealed)))


def test_query_sound_never_falls_back_to_npc() -> None:
    print("-- query_evidence：无 info 时声音不指最近 NPC → clarify --")
    state, ids, recent = _seed_query_state()
    before = _snapshot(state)
    ref = qe.resolve_reference(state, "那声音的质感怎么样？",
                               history=recent, round_no=2)
    check("无 info：声音不解析成 NPC",
          ref.get("resolved") is False
          and ref.get("entity_id") == ""
          and ref.get("entity_ids") == []
          and ref.get("info_id") == ""
          and ref.get("status") == "no_candidate"
          and ref.get("reason") == "no_info",
          repr(ref))
    route = qe.route_query(state, "那声音的质感怎么样？",
                           history=recent, round_no=2)
    check("无 info：声音路由 clarify（不是 evidence/NPC）",
          route.get("route") == "clarify"
          and route.get("clarify") is True
          and route.get("reason") == "no_info"
          and not route.get("items")
          and route.get("entity_ids") == [],
          repr({k: route.get(k) for k in
                ("route", "reason", "clarify", "entity_ids")}))
    check("无 info：build_evidence 不拿历史/NPC 硬凑证据",
          qe.build_evidence(state, "那声音的质感怎么样？",
                            history=recent, round_no=2) == [],
          "")
    check("无 info 的解析/路由严格只读", _snapshot(state) == before, "")


def test_query_rumor_and_multi_info() -> None:
    print("-- query_evidence：传闻指向 / 多 info → clarify --")
    state, ids, recent = _seed_query_state()
    r = info.admit_info(
        state, kind="rumor", observation="镇上传闻，井里有东西。",
        source=ids["npc"], cause_template="rumor_v1",
        cause_bindings=RUMOR_BINDINGS_UNKNOWN,
        truth_status="provisional", round=3)
    rid = r["info_id"]
    rumor_hist = recent + [{"role": "assistant",
                            "content": "镇上传闻，井里有东西。"}]
    ref = qe.resolve_reference(state, "那传闻是真的吗？",
                               history=rumor_hist, round_no=3)
    check("那传闻 → 解析 info_id",
          ref.get("resolved") is True
          and ref.get("info_id") == rid
          and ref.get("entity_id") == ""
          and ref.get("info_resolved") is True,
          repr(ref))
    route = qe.route_query(state, "那传闻是真的吗？",
                           history=rumor_hist, round_no=3)
    check("传闻路由 evidence 且只给 observation",
          route.get("route") == "evidence"
          and route.get("info_id") == rid
          and len(route.get("items") or []) == 1
          and route["items"][0].get("quote") == "镇上传闻，井里有东西。",
          repr(route.get("items")))

    s1 = info.admit_info(
        state, kind="sound", observation="甲处有钟声。", source="unknown",
        cause_template="sound_cause_v1",
        cause_bindings=SOUND_BINDINGS_UNKNOWN,
        truth_status="provisional", round=4)
    s2 = info.admit_info(
        state, kind="sound", observation="乙处有钟声。", source="unknown",
        cause_template="sound_cause_v1",
        cause_bindings=SOUND_BINDINGS_UNKNOWN,
        truth_status="provisional", round=5)
    multi_ref = qe.resolve_reference(state, "那声音是什么？", history=[],
                                     round_no=6)
    check("多 sound info → ambiguous/multi_info",
          multi_ref.get("status") == "ambiguous"
          and multi_ref.get("reason") == "multi_info"
          and len(multi_ref.get("info_candidates") or []) >= 2,
          repr(multi_ref))
    multi_route = qe.route_query(state, "那声音是什么？", history=[],
                                 round_no=6)
    check("多 sound info → clarify",
          multi_route.get("route") == "clarify"
          and multi_route.get("clarify") is True
          and multi_route.get("reason") == "multi_info",
          repr({k: multi_route.get(k) for k in
                ("route", "reason", "clarify")}))

    # 最近三轮命中其中一条 → 收窄为唯一强 info。
    narrow_hist = [{"role": "assistant", "content": "甲处有钟声。"}]
    narrow_ref = qe.resolve_reference(state, "那声音是什么？",
                                      history=narrow_hist, round_no=6)
    check("最近三轮命中 observation → 收窄为唯一 info_id",
          narrow_ref.get("resolved") is True
          and narrow_ref.get("info_id") == s1["info_id"],
          repr(narrow_ref))


def test_query_existing_paths_unchanged() -> None:
    print("-- query_evidence：显式实体/物件指代等既有查询不变 --")
    state = StateStore()
    npc = state.create_entity("npc", {"core": {"name": "老周"}})
    entity_model.add_entry(
        state, npc, "identity", "住在码头附近",
        quote="老周住在码头附近。", source="test", round=1,
        source_type="witness")
    narrative_log.append_round(
        state, 2, "老周今天在码头看守仓库。", entity_names=["老周"])
    route = qe.route_query(state, "老周住在哪里？")
    check("显式实体仍走 evidence",
          route.get("route") == "evidence"
          and route.get("clarify") is False
          and bool(route.get("items")),
          repr({k: route.get(k) for k in ("route", "reason", "clarify")}))
    check("显式实体 route 不带 info_id",
          route.get("info_id") == "" and route.get("info_ids") == [],
          repr(route.get("info_ids")))

    place = state.create_entity("place", {"core": {"name": "旧屋"}})
    slab = state.create_entity("item", {"core": {"name": "青黑石板"}})
    entity_model.set_placement(state, slab, scene_id=place)
    recent = [{"role": "assistant",
               "content": "你看到那块青黑石板嵌在山壁上。"}]
    ref = qe.resolve_reference(state, "那块石板是什么颜色？",
                               history=recent)
    check("物件定指仍解析到实体（未被 info 分支抢走）",
          ref.get("resolved") is True and ref.get("entity_id") == slab
          and ref.get("info_id") == "",
          repr(ref))


# ============================================================
# 7. game_loop 整机：生成后 capture / 开关 / 正常叙事
# ============================================================
_QUIET_SWITCHES = (
    "ENTITY_SCAN_ENABLED", "FACT_WRITEBACK_ENABLED", "FACT_COMPARE_ENABLED",
    "EVENT_CHAIN_ENABLED", "MEMORY_RECHECK_ENABLED", "ENTITY_INTAKE_ENABLED",
    "CHANGE_RECHECK_ENABLED", "ADJUDICATION_ENABLED", "ENTITY_COREF_ENABLED",
    "ENTITY_CLAIM_ENABLED", "ENTITY_BRIEF_ENABLED",
)


@contextmanager
def _quiet_switches():
    saved = {name: getattr(config, name, None) for name in _QUIET_SWITCHES}
    try:
        for name in _QUIET_SWITCHES:
            setattr(config, name, False)
        yield
    finally:
        for name, value in saved.items():
            setattr(config, name, value)


def _run_round(narrative: str, player_input: str, *,
               info_enabled: bool = True) -> dict:
    from engine.llm_client import LLMClient
    from coc.assembly import build_coc_engine

    calls: list[list[str]] = []

    async def backend(client, messages):
        contents = [str(m.get("content") or "") for m in messages
                    if isinstance(m, dict)]
        calls.append(contents)
        async for ev in client.emit(narrative):
            yield ev

    old_ie = getattr(config, "INFO_STATE_ENABLED", None)
    config.INFO_STATE_ENABLED = info_enabled
    try:
        with _quiet_switches(), tempfile.TemporaryDirectory(
                prefix="info-state-", ignore_cleanup_errors=True) as tmp:
            engine = build_coc_engine(
                llm=LLMClient(mock_backend=backend,
                              error_hints=config.ERROR_HINTS),
                saves_dir=tmp)
            stats = engine.rules.roll_stats()
            sid = engine.new_game({
                "name": "林远", "age": 27, "gender": "男",
                "bg": "来查访叔父死因的记者",
                "attributes": stats["attributes"],
                "skills": {**engine.rules.cfg["skills"]["defaults"],
                           "侦查": 50, "聆听": 50},
            })

            async def _go():
                async for _ev in engine.process_round(sid, player_input):
                    pass

            # 清掉开局阶段可能产生的信息状态，只看本轮生成后的捕获。
            try:
                engine.state.clear_data("information_state", source="test")
            except Exception:
                pass
            asyncio.run(_go())
            sess = engine.sessions.load(sid) or {}
            return {
                "engine": engine,
                "calls": calls,
                "history": list(sess.get("history") or []),
                "infos": info.list_infos(engine.state),
                "has_type": "information_state" in engine.state.list_types(),
            }
    finally:
        if old_ie is not None:
            config.INFO_STATE_ENABLED = old_ie


def test_game_loop_capture_and_switch() -> None:
    print("-- game_loop：生成后 capture / 只写 information_state / 开关 --")
    narrative = "脚步声从走廊尽头传来，停在了门外。"
    result = _run_round(narrative, "我站着听。", info_enabled=True)
    history = result["history"]
    final = ""
    for msg in reversed(history):
        if msg.get("role") == "assistant" and not msg.get("type"):
            final = str(msg.get("content") or "")
            break
    check("声音轮：narration 最终正文逐字不变", final == narrative,
          repr(final))
    check("声音轮：生成后捕获到 provisional 信息",
          len(result["infos"]) == 1
          and result["infos"][0].get("truth_status") == "provisional"
          and result["infos"][0].get("source") == "unknown"
          and result["infos"][0].get("cause_template") == "sound_cause_v1",
          repr(result["infos"]))
    check("声音轮：捕获只写 information_state 类型",
          result["has_type"] is True,
          repr(result["engine"].state.list_types().keys()))

    normal = _run_round("你侧身走进门厅。", "我推门走进门厅。",
                        info_enabled=True)
    normal_final = ""
    for msg in reversed(normal["history"]):
        if msg.get("role") == "assistant" and not msg.get("type"):
            normal_final = str(msg.get("content") or "")
            break
    check("普通叙事：最终正文逐字不变", normal_final == "你侧身走进门厅。",
          repr(normal_final))
    check("普通叙事：无信息状态写入（未注册类型）",
          normal["infos"] == [] and normal["has_type"] is False,
          repr({"infos": normal["infos"], "has_type": normal["has_type"]}))

    off = _run_round(narrative, "我站着听。", info_enabled=False)
    check("INFO_STATE_ENABLED=0：不调用 capture、零写入",
          off["infos"] == [] and off["has_type"] is False,
          repr({"infos": off["infos"], "has_type": off["has_type"]}))
    check("INFO_STATE_ENABLED 开/关同一叙事：LLM 调用数相同（捕获纯规则）",
          len(result["calls"]) == len(off["calls"]),
          f"{len(result['calls'])} vs {len(off['calls'])}")
    off_final = ""
    for msg in reversed(off["history"]):
        if msg.get("role") == "assistant" and not msg.get("type"):
            off_final = str(msg.get("content") or "")
            break
    check("开关 0：正常叙事不受影响", off_final == narrative, repr(off_final))


def test_switch_default() -> None:
    print("-- 开关：INFO_STATE_ENABLED --")
    original = os.environ.pop("INFO_STATE_ENABLED", None)
    try:
        importlib.reload(config)
        check("INFO_STATE_ENABLED 缺省为 1（未设 env）",
              bool(config.INFO_STATE_ENABLED) is True,
              f"value={config.INFO_STATE_ENABLED!r}")
        os.environ["INFO_STATE_ENABLED"] = "0"
        importlib.reload(config)
        check("显式 env INFO_STATE_ENABLED=0 → 关闭",
              bool(config.INFO_STATE_ENABLED) is False,
              f"value={config.INFO_STATE_ENABLED!r}")
    finally:
        if original is None:
            os.environ.pop("INFO_STATE_ENABLED", None)
        else:
            os.environ["INFO_STATE_ENABLED"] = original
        importlib.reload(config)


def main() -> int:
    print("信息状态与因果母体（information_state）：")
    test_type_and_fields()
    test_templates_and_roles()
    test_unknown_source()
    test_player_view_boundary()
    test_capture_sound_and_rumor()
    test_capture_ignores_metaphor_smell_negation()
    test_capture_only_writes_own_type()
    test_query_info_resolution_and_boundary()
    test_query_sound_never_falls_back_to_npc()
    test_query_rumor_and_multi_info()
    test_query_existing_paths_unchanged()
    test_game_loop_capture_and_switch()
    test_switch_default()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
