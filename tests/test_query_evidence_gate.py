# -*- coding: utf-8 -*-
"""询问证据包与引用门验收测试
=====================================================


覆盖
----
1. `config.QUERY_EVIDENCE_ENABLED` 缺省 1；显式 env=0 回退；
2. `is_query` 复用 recall_contract 问句判定（空/__START__/OOC/陈述句不触发）；
3. `rag_entities`：显式名/别名 + 字面 n-gram 追 entity card / entry / 历史，
   最多 3 个候选实体；
4. `build_evidence`：历史源事实优先、固定 E1..En、含 quote/round/source、
   无证据返回空包；支持 narrative_log / display / history 三种历史来源；
5. `render_evidence`：`【询问证据】` 块带 E#/轮次/原文（不暴露内部来源标签）；
6. `gate_answer`：有效引用句保留、无引用/坏引用句剔除、标记/证据块不上屏；
   无证据返回固定无证据兜底（不伪造证据、不放行无引用编造）；
7. 整机接线：询问轮 prompt 注入证据块（且不覆盖 recall_contract 注入）、
   生成后引用门更新 history/display；普通叙事不受影响；开关 0 回退；
   无证据轮走固定兜底。
8. 受控回退：gate 后正文为空且有证据 → 同一 LLM 单次调用（只含问题+证据
   原文）；合法 JSON + 原文片段通过并成为最终正文；坏 JSON/坏编号/非原文
   片段/异常拒绝并无记录兜底；无证据不调用；正常有效 [E#] 路径不触发。

运行：``python -B tests/test_query_evidence_gate.py``
不联网（Mock 后端）；临时 saves 目录；不写 logs/__pycache__。
"""
from __future__ import annotations

import asyncio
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
from engine.narrative.fact_sheet import is_fact_sheet_head  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import narrative_log  # noqa: E402
from coc import query_evidence as qe  # noqa: E402

GAME_LOOP_FILE = ROOT / "engine" / "game_loop.py"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def _seed_basic() -> tuple[StateStore, str]:
    """实体 老周（含别名 周叔 / identity 条目）+ 一条叙事历史。"""
    state = StateStore()
    eid = state.create_entity("npc", {"core": {"name": "老周"}})
    entity_model.add_entry(state, eid, "alias", "周叔", source="test", round=1)
    entity_model.add_entry(
        state, eid, "identity", "住在码头附近",
        quote="老周住在码头附近。", source="test", round=3,
        source_type="witness")
    narrative_log.append_round(
        state, 2, "老周今天在码头看守仓库，天色很晚。",
        entity_names=["老周"])
    return state, eid


def _seed_reference_state() -> tuple[StateStore, dict, list[dict]]:
    """指代测试夹具：当前场景有沈伯/青黑石板/圆环；最近三轮有对话。"""
    state = StateStore()
    state.register_type("clock")
    place = state.create_entity("place", {"core": {"name": "旧屋"}})
    npc = state.create_entity("npc", {"core": {
        "name": "守夜人沈伯", "aliases": ["沈伯"]}})
    slab = state.create_entity("item", {"core": {"name": "青黑石板"}})
    ring = state.create_entity("item", {"core": {"name": "圆环"}})
    flash = state.create_entity("item", {"core": {"name": "手电"}})
    for eid in (npc, slab, ring):
        entity_model.set_placement(state, eid, scene_id=place)
    state.set_data("clock", "now", {"place": "旧屋"}, source="test")
    narrative_log.append_round(
        state, 2,
        "沈伯说：“他们都说看一眼就回来。”那声音从长椅后面来，"
        "很深、很沉，像很远的钟。",
        entity_names=["沈伯"])
    narrative_log.append_round(
        state, 4,
        "光圈照出一块嵌进山壁的青黑石板，被切得四四方方，"
        "中缝有一条漆黑的缝。",
        entity_names=["青黑石板"])
    narrative_log.append_round(
        state, 10,
        "石缝旁边嵌着一小段圆环。圆里也有几点短线，"
        "和石板上那一只同样，只是小了许多。",
        entity_names=["圆环"])
    recent = [
        {"role": "user", "content": "我问沈伯那些人说的话。"},
        {"role": "assistant",
         "content": "沈伯站在旧屋里，声音从长椅后面来。"
                    "他讲起那些人：“他们都说看一眼就回来。”"},
    ]
    return state, {"place": place, "npc": npc, "slab": slab,
                   "ring": ring, "flash": flash}, recent


# ============================================================
# 1. 开关：缺省 1 / 显式 0 回退
# ============================================================
def test_switch() -> None:
    print("-- 开关：QUERY_EVIDENCE_ENABLED --")
    original = os.environ.pop("QUERY_EVIDENCE_ENABLED", None)
    try:
        importlib.reload(config)
        check("QUERY_EVIDENCE_ENABLED 缺省为 1（未设 env）",
              bool(config.QUERY_EVIDENCE_ENABLED) is True,
              f"value={config.QUERY_EVIDENCE_ENABLED!r}")
        os.environ["QUERY_EVIDENCE_ENABLED"] = "0"
        importlib.reload(config)
        check("显式 env QUERY_EVIDENCE_ENABLED=0 → 关闭",
              bool(config.QUERY_EVIDENCE_ENABLED) is False,
              f"value={config.QUERY_EVIDENCE_ENABLED!r}")
    finally:
        if original is None:
            os.environ.pop("QUERY_EVIDENCE_ENABLED", None)
        else:
            os.environ["QUERY_EVIDENCE_ENABLED"] = original
        importlib.reload(config)


# ============================================================
# 2. is_query
# ============================================================
def test_is_query() -> None:
    print("-- is_query（复用 recall_contract 只读判定）--")
    state, _eid = _seed_basic()
    check("陈述句不是询问轮", qe.is_query("老周住在码头附近。") is False)
    check("空文本/__START__/OOC 不是询问轮",
          qe.is_query("") is False
          and qe.is_query("__START__") is False
          and qe.is_query("// 老周住在哪里？") is False)
    check("纯文本问句信号 → True", qe.is_query("老周住在哪里？") is True)
    check("给 state：真名问句 → True",
          qe.is_query("老周住在哪里？", state) is True)
    check("给 state：别名问句 → True",
          qe.is_query("周叔住在哪里？", state) is True)
    check("给 state：提到之前/上次 → True（与回忆契约同向）",
          qe.is_query("之前发生过什么？", state) is True)


# ============================================================
# ============================================================
def test_reference_routing() -> None:
    print("-- 指代询问路由与澄清 --")
    state, ids, recent = _seed_reference_state()

    empty = StateStore()
    check("is_query：指代问题即使 RAG 无实体也识别为询问",
          qe.is_query("那声音的质感怎么样？", empty) is True
          and qe.rag_entities(empty, "那声音的质感怎么样？") == [])
    check("is_query：无问句信号的指代陈述不触发",
          qe.is_query("那声音很好听。", empty) is False)

    check("最近三轮只取最近 6 条消息",
          len(qe.recent_messages(history=(
              [{"role": "user", "content": "旧1"},
               {"role": "assistant", "content": "旧2"}] +
              [{"role": "user", "content": f"新{i}"} for i in range(1, 7)]
          ))) == 6)

    r_sound = qe.resolve_reference(state, "那声音的质感怎么样？",
                                  history=recent)
    check("那声音无 info → 不指成最近 NPC（no_info）",
          r_sound.get("resolved") is False
          and r_sound.get("entity_id") == ""
          and r_sound.get("entity_ids") == []
          and r_sound.get("info_id") == ""
          and r_sound.get("status") == "no_candidate"
          and r_sound.get("reason") == "no_info",
          str(r_sound))
    sound_items = qe.build_evidence(
        state, "那声音的质感怎么样？", history=recent)
    check("那声音无 info → 不拿沈伯/历史硬凑证据",
          sound_items == [], repr(sound_items)[:300])
    sound_route = qe.route_query(state, "那声音的质感怎么样？",
                                 history=recent)
    check("那声音无 info 路由：clarify（不落 NPC）",
          sound_route.get("route") == "clarify"
          and sound_route.get("clarify") is True
          and sound_route.get("reason") == "no_info"
          and not sound_route.get("items")
          and sound_route.get("entity_ids") == [],
          str({k: sound_route.get(k) for k in
               ("route", "reason", "clarify", "entity_ids")}))

    r_slab = qe.resolve_reference(state, "那块石板是什么颜色？",
                                  history=recent)
    slab_items = qe.build_evidence(
        state, "那块石板是什么颜色？", history=recent)
    slab_joined = " ".join(it.get("quote", "") for it in slab_items)
    check("强指代：那块石板 → 当前场景青黑石板",
          r_slab.get("resolved") is True
          and r_slab.get("entity_id") == ids["slab"],
          str(r_slab))
    check("强指代：石板证据含颜色原文",
          "青黑" in slab_joined, slab_joined[:300])

    r_ring = qe.resolve_reference(state, "那圆里面是什么样子？",
                                  history=recent)
    ring_items = qe.build_evidence(
        state, "那圆里面是什么样子？", history=recent)
    ring_joined = " ".join(it.get("quote", "") for it in ring_items)
    check("强指代：那圆 → 当前场景圆环",
          r_ring.get("resolved") is True
          and r_ring.get("entity_id") == ids["ring"],
          str(r_ring))
    check("强指代：圆环证据含圆里原文",
          "圆里" in ring_joined, ring_joined[:300])

    r_people = qe.resolve_reference(
        state, "那些人在当时是怎么说的？", history=recent)
    people_items = qe.build_evidence(
        state, "那些人在当时是怎么说的？", history=recent)
    people_joined = " ".join(it.get("quote", "") for it in people_items)
    check("强指代：那些人 → 最近三轮唯一 NPC 沈伯",
          r_people.get("resolved") is True
          and r_people.get("entity_id") == ids["npc"],
          str(r_people))
    check("强指代：那些人证据含原句",
          "他们都说看一眼就回来" in people_joined,
          people_joined[:300])

    event_hist = [
        {"role": "user",
         "content": "我冲沈伯点头道谢，然后打开手电往林线里走。"},
        {"role": "assistant", "content": "手电亮了，光柱落在下坡小径上。"},
    ]
    event_state = StateStore()
    event_state.create_entity("npc", {"core": {"name": "沈伯"}})
    event_flash = event_state.create_entity(
        "item", {"core": {"name": "手电"}})
    r_event = qe.resolve_reference(
        event_state, "道谢后你打开了什么？", history=event_hist)
    event_route = qe.route_query(
        event_state, "道谢后你打开了什么？", history=event_hist)
    event_quotes = " ".join(it.get("quote", "")
                            for it in event_route.get("items") or [])
    check("事件指代：道谢后 → 手电（最近对话动作分句）",
          r_event.get("resolved") is True
          and r_event.get("entity_id") == event_flash,
          str(r_event))
    check("事件指代：证据可取自玩家输入原文",
          "打开手电" in event_quotes
          and event_route.get("route") == "evidence",
          f"{event_route.get('route')} {event_quotes[:200]}")

    # 超出三轮：沈伯只在更早的 2 条消息里，最近 6 条不出现，也不在当前场景。
    outside_state = StateStore()
    outside_state.create_entity("npc", {"core": {"name": "沈伯"}})
    old_then_new = [
        {"role": "user", "content": "沈伯在远处说话。"},
        {"role": "assistant", "content": "沈伯的声音传过来。"},
        {"role": "user", "content": "无关的一轮。"},
        {"role": "assistant", "content": "无关的回答。"},
        {"role": "user", "content": "又是无关。"},
        {"role": "assistant", "content": "仍然无关。"},
        {"role": "user", "content": "最后问一句。"},
        {"role": "assistant", "content": "最后答一句。"},
    ]
    r_out = qe.resolve_reference(
        outside_state, "那声音的质感怎么样？", history=old_then_new)
    route_out = qe.route_query(
        outside_state, "那声音的质感怎么样？", history=old_then_new)
    check("无 info：声音不用更早实体/三轮外 NPC 兜底",
          r_out.get("status") == "no_candidate"
          and r_out.get("reason") == "no_info"
          and not r_out.get("entity_ids"),
          str(r_out))
    check("无 info 声音 → clarify 路由（不是无记录、不落 NPC）",
          route_out.get("route") == "clarify"
          and route_out.get("clarify") is True
          and route_out.get("reason") == "no_info",
          str({k: route_out.get(k) for k in
               ("route", "reason", "clarify")}))

    r_none = qe.resolve_reference(
        StateStore(), "那石板是什么颜色？", history=[])
    route_none = qe.route_query(
        StateStore(), "那石板是什么颜色？", history=[])
    check("无候选 → no_candidate / clarify",
          r_none.get("status") == "no_candidate"
          and r_none.get("reason") == "no_candidate"
          and route_none.get("route") == "clarify",
          f"{r_none.get('status')}/{r_none.get('reason')} "
          f"{route_none.get('route')}")

    multi_state, _multi_ids, _multi_recent = _seed_reference_state()
    other = multi_state.create_entity(
        "npc", {"core": {"name": "船夫周伯", "aliases": ["周伯"]}})
    entity_model.set_placement(multi_state, other,
                               scene_id=_multi_ids["place"])
    r_multi = qe.resolve_reference(
        multi_state, "那声音的质感怎么样？", history=_multi_recent)
    route_multi = qe.route_query(
        multi_state, "那声音的质感怎么样？", history=_multi_recent)
    check("多 NPC 也不把声音指成 NPC（无 info → no_info / clarify）",
          r_multi.get("status") == "no_candidate"
          and r_multi.get("reason") == "no_info"
          and r_multi.get("resolved") is False
          and route_multi.get("route") == "clarify"
          and route_multi.get("reason") == "no_info",
          str(r_multi))

    check("澄清块：不查旧事/不回答事实/先问指的是哪一个",
          all(word in qe.CLARIFY_BLOCK for word in
              ("不查旧事", "不回答事实", "你指的是哪个/哪一段"))
          and qe.render_clarify() == qe.CLARIFY_BLOCK,
          qe.CLARIFY_BLOCK)
    check("gate 不删澄清句（clarify=True，含 [E#] 也保留正文）",
          qe.gate_answer("你指的是哪一块石板？", [], clarify=True)
          == "你指的是哪一块石板？"
          and qe.gate_answer("你指的是哪个？[E1]", [], clarify=True)
          == "你指的是哪个？",
          str(qe.gate_answer("你指的是哪个？[E1]", [], clarify=True)))
    check("gate 无证据包时也保留明确澄清反问",
          qe.gate_answer("你指的是哪个？", [])
          == "你指的是哪个？",
          qe.gate_answer("你指的是哪个？", []))
    check("澄清空白/纯标点 → 程序兜底反问",
          qe.gate_answer("", [], clarify=True) == qe.CLARIFY_ANSWER
          and qe.gate_answer("……", [], clarify=True)
          == qe.CLARIFY_ANSWER,
          qe.CLARIFY_ANSWER)
    check("clarify 路由下非反问陈述 → 程序兜底反问",
          qe.gate_answer("石板嵌在山壁上。", [], clarify=True)
          == qe.CLARIFY_ANSWER
          and qe.gate_answer("你问的是哪一块？", [], clarify=True)
          == "你问的是哪一块？",
          qe.gate_answer("石板嵌在山壁上。", [], clarify=True))

    # 正常路径：显式实体仍走既有证据路径，不被指代规则改写。
    normal_state, _normal_eid = _seed_basic()
    normal_route = qe.route_query(normal_state, "老周住在哪里？")
    check("正常路径：显式实体仍走 evidence 路由",
          normal_route.get("route") == "evidence"
          and normal_route.get("clarify") is False
          and bool(normal_route.get("items")),
          str({k: normal_route.get(k) for k in
               ("route", "reason", "clarify")}))

    before = json.dumps(state.snapshot(), ensure_ascii=False,
                        sort_keys=True, default=str)
    qe.resolve_reference(state, "那声音的质感怎么样？", history=recent)
    qe.route_query(state, "那声音的质感怎么样？", history=recent)
    qe.build_evidence(state, "那声音的质感怎么样？", history=recent)
    after = json.dumps(state.snapshot(), ensure_ascii=False,
                       sort_keys=True, default=str)
    check("指代解析/路由/证据构建严格只读",
          before == after, "state mutated")


def test_fallback_rejects_garbage() -> None:
    print("-- 受控回退：最小内容校验 --")
    items = [{
        "id": "E1",
        "quote": "他说“好”。\n/* 查询：石板 */\n// 查询：圆\n"
                 "查询：颜色\n很深、很沉",
        "round": 2,
        "source": "history",
    }]
    bad_cases = [
        ("纯标点", "”"),
        ("纯空白", "   "),
        ("块注释元信息", "/* 查询：石板 */"),
        ("双斜杠元信息", "// 查询：圆"),
        ("查询前缀元信息", "查询：颜色"),
    ]
    for label, text in bad_cases:
        res = qe.validate_fallback_parsed(
            [{"text": text, "evidence_id": "E1"}], items)
        check(f"{label} → 拒绝", res.get("ok") is False
              and res.get("text") == "",
              str(res))
    good = qe.validate_fallback_parsed(
        [{"text": "很深、很沉", "evidence_id": "E1"}], items)
    check("原文有实质内容片段仍通过",
          good.get("ok") is True and good.get("text") == "很深、很沉",
          str(good))


# ============================================================
# 3. rag_entities
# ============================================================
def test_rag_entities() -> None:
    print("-- rag_entities（显式名/别名 + 字面 ngram）--")
    state, eid = _seed_basic()
    check("显式规范名命中实体",
          qe.rag_entities(state, "老周住在哪里？")[:1] == [eid],
          str(qe.rag_entities(state, "老周住在哪里？")))
    check("显式别名命中实体",
          eid in qe.rag_entities(state, "周叔住在哪里？"),
          str(qe.rag_entities(state, "周叔住在哪里？")))

    # entity card 字面 ngram（问题不出现实体名）
    card_state = StateStore()
    card_eid = card_state.create_entity("npc", {"core": {"name": "林伯"}})
    entity_model.upsert_card(card_state, {
        "card_id": "card_limbo", "card_type": "role", "scope": "unique",
        "role": "仓库看守", "entity_ids": [card_eid]})
    card_hits = qe.rag_entities(card_state, "谁在仓库看守？")
    check("字面 ngram 追 entity card → 候选实体",
          card_eid in card_hits, str(card_hits))

    # entity_entry 字面 ngram
    entry_state = StateStore()
    entry_eid = entry_state.create_entity("npc", {"core": {"name": "沈伯"}})
    entity_model.add_entry(entry_state, entry_eid, "identity", "养了三只黑猫",
                           source="test", round=1)
    entry_hits = qe.rag_entities(entry_state, "谁养了黑猫？")
    check("字面 ngram 追 entity_entry → 候选实体",
          entry_eid in entry_hits, str(entry_hits))

    # 历史字面 ngram（实体无条目，只在叙事历史出现）
    hist_state = StateStore()
    hist_eid = hist_state.create_entity("npc", {"core": {"name": "陈叔"}})
    narrative_log.append_round(hist_state, 5, "陈叔在灯塔值夜。",
                               entity_names=["陈叔"])
    hist_hits = qe.rag_entities(hist_state, "谁在灯塔值夜？")
    check("字面 ngram 追叙事历史 → 候选实体",
          hist_eid in hist_hits, str(hist_hits))

    # 最多 3 个候选
    many = StateStore()
    for i, name in enumerate(("甲一", "乙二", "丙三", "丁四", "戊五"), 1):
        eid_i = many.create_entity("npc", {"core": {"name": name}})
        entity_model.add_entry(many, eid_i, "identity", "藏着一枚铜钥匙",
                               source="test", round=i)
    many_hits = qe.rag_entities(many, "谁藏着铜钥匙？")
    check("候选实体最多 3 个",
          len(many_hits) == qe.MAX_ENTITIES == 3, str(many_hits))


# ============================================================
# 4. build_evidence / render_evidence
# ============================================================
def test_answer_text_contract() -> None:
    print("-- 询问回答格式文案（只答不复述 / 每句 [E#] / 无引用不写）--")
    header = qe.EVIDENCE_HEADER
    no_ev = qe.NO_EVIDENCE_BLOCK
    check("证据块文案明确：回答问题，不是复述场景",
          "回答问题" in header and "不是复述场景" in header, header)
    check("证据块文案：只输出答案句，不写动作/场景/对白",
          "只输出答案句" in header and "不写动作" in header
          and "场景" in header and "对白" in header, header)
    check("证据块文案：每个答案句末尾必须挂 [E#]",
          "每个答案句末尾必须挂" in header and "[E#]" in header, header)
    check("证据块文案：没有证据的句子不要写",
          "没有证据的句子不要写" in header, header)
    check("证据块文案：没有记录就说没有记录，不要编",
          "不要编" in header, header)
    check("无证据文案同样明确：回答问题，不是复述场景",
          "回答问题" in no_ev and "不是复述场景" in no_ev, no_ev)
    check("无证据文案：不写动作/场景/对白，不写无证据句子",
          "不写动作" in no_ev and "场景" in no_ev and "对白" in no_ev
          and "没有证据的句子" in no_ev, no_ev)
    check("无证据文案：不编造、不输出 [E#]",
          "不要编造" in no_ev and "不要输出 [E#]" in no_ev, no_ev)
    check("两份文案都不暴露内部来源/校验字样",
          all(word not in header and word not in no_ev
              for word in ("entity_entry", "narrative_log", "gate", "校验")),
          header + no_ev)


def test_build_and_render() -> None:
    print("-- build_evidence / render_evidence --")
    state, _eid = _seed_basic()
    items = qe.build_evidence(state, "老周住在哪里？", round_no=10)
    check("有证据 → 非空包", bool(items), str(items))
    if items:
        check("每条含 quote/round/source",
              all(isinstance(it.get("quote"), str) and it["quote"]
                  and isinstance(it.get("round"), int)
                  and it.get("source") in ("history", "entity_entry")
                  for it in items), str(items))
        check("固定编号 E1..En",
              [it.get("id") for it in items]
              == [f"E{i}" for i in range(1, len(items) + 1)],
              str([it.get("id") for it in items]))
        check("历史源事实优先：首条 source=history",
              items[0].get("source") == "history",
              str(items[0]))
        check("历史证据带轮次与原文",
              items[0].get("round") == 2
              and "老周" in items[0].get("quote", ""),
              str(items[0]))
        first_entry = next((i for i, it in enumerate(items)
                            if it.get("source") == "entity_entry"), None)
        last_history = max((i for i, it in enumerate(items)
                            if it.get("source") == "history"), default=-1)
        check("history 证据全部排在 entity_entry 之前",
              first_entry is None or last_history < first_entry,
              f"last_history={last_history} first_entry={first_entry}")

        block = qe.render_evidence(items)
        check("render 以【询问证据】开头", block.startswith("【询问证据】"),
              block[:60])
        check("render 带 E#、轮次、原文",
              "[E1]" in block and "第2轮" in block
              and items[0]["quote"] in block, block[:200])
        check("render 带收紧后的回答格式文案",
              block.startswith(qe.EVIDENCE_HEADER)
              and "回答问题" in block and "不是复述场景" in block
              and "每个答案句末尾必须挂 [E#]" in block, block[:200])
        check("render 不暴露内部来源标签",
              "entity_entry" not in block and "history" not in block,
              block[:200])
        check("render 空包 → 空串", qe.render_evidence([]) == "")

    # 无证据 → 空包
    empty_state = StateStore()
    empty_state.create_entity("npc", {"core": {"name": "老周"}})
    check("无条目/无历史 → 空包",
          qe.build_evidence(empty_state, "老周住在哪里？", 1) == [])

    # display 作为历史来源（带轮次）
    disp_state = StateStore()
    disp_state.create_entity("npc", {"core": {"name": "老周"}})
    disp_items = qe.build_evidence(
        disp_state, "老周住在哪里？", 3,
        display=[{"round": 7, "kp": "老周住在码头附近。", "input": "",
                  "tools": []}])
    check("display 历史来源 → round=7, source=history",
          bool(disp_items) and disp_items[0]["source"] == "history"
          and disp_items[0]["round"] == 7,
          str(disp_items[:1]))

    # history 列表来源（无轮次 → round 0，不伪造）
    hist_items = qe.build_evidence(
        empty_state, "老周住在哪里？", 3,
        history=[{"role": "assistant", "content": "老周住在码头附近。"}])
    check("history 列表来源 → source=history, round=0（不伪造轮次）",
          bool(hist_items) and hist_items[0]["source"] == "history"
          and hist_items[0]["round"] == 0,
          str(hist_items[:1]))
    check("round=0 渲染为「轮次未知」",
          "轮次未知" in qe.render_evidence(hist_items),
          qe.render_evidence(hist_items)[:120])

    # 严格只读：未注册 entity_entry 类型时也不能因读而注册类型/写快照
    ro_state = StateStore()
    ro_state.create_entity("npc", {"core": {"name": "老周"}})
    before = json.dumps(ro_state.snapshot(), ensure_ascii=False,
                        sort_keys=True, default=str)
    qe.is_query("老周住在哪里？", ro_state)
    qe.rag_entities(ro_state, "老周住在哪里？")
    qe.build_evidence(ro_state, "老周住在哪里？", 1)
    after = json.dumps(ro_state.snapshot(), ensure_ascii=False,
                       sort_keys=True, default=str)
    check("严格只读：判定/RAG/证据构建前后状态快照一致",
          before == after, "state mutated")


# ============================================================
# 5. gate_answer
# ============================================================
def test_gate_answer() -> None:
    print("-- gate_answer（引用解析与过滤）--")
    items = [
        {"id": "E1", "quote": "老周住在码头附近。", "round": 2,
         "source": "history"},
        {"id": "E2", "quote": "老周是码头看守。", "round": 3,
         "source": "entity_entry"},
    ]
    answer = ("老周住在码头附近[E1]。他最喜欢吃鱼。"
              "老周是码头看守[E99]。老周确实在码头[E1][E99]。")
    gated = qe.gate_answer(answer, items)
    check("有效引用句保留", "老周住在码头附近" in gated, gated)
    check("无引用句剔除", "最喜欢吃鱼" not in gated, gated)
    check("坏引用句剔除", "老周是码头看守" not in gated, gated)
    check("有效+坏引用混合句保留（至少一个有效 E#）",
          "老周确实在码头" in gated, gated)
    check("引用标记不上屏", "[E" not in gated and "E99" not in gated, gated)
    check("句中标号被剥掉且句子保留",
          qe.gate_answer("老周[E1]住在码头附近。", items)
          == "老周住在码头附近。",
          qe.gate_answer("老周[E1]住在码头附近。", items))
    check("证据包非空但无任何有效引用 → 空串",
          qe.gate_answer("他喜欢吃鱼。他住在码头。", items) == "")
    check("只有坏引用 → 空串",
          qe.gate_answer("他喜欢吃鱼[E99]。", items) == "")
    scene_reply = (
        "夜风越过服务区的灯，把摊开的地图边角吹得啪啪轻响。\n"
        "“路要下坡。记住别停。”他说，声音散在风里。\n")
    check("复述旧场景但无 [E#] → 整段剔除（不放松 gate）",
          qe.gate_answer(scene_reply, items) == "",
          qe.gate_answer(scene_reply, items))
    check("答案句末尾挂 [E#] → 保留并剥标记",
          qe.gate_answer("老周住在码头附近[E1]。", items)
          == "老周住在码头附近。",
          qe.gate_answer("老周住在码头附近[E1]。", items))

    echo = ("【询问证据】以下是可引用的记录原文。\n"
            "[E1] 第2轮：老周住在码头附近。\n"
            "老周住在码头附近[E1]。")
    echo_gated = qe.gate_answer(echo, items)
    check("复述的证据块/证据行不上屏",
          "【询问证据】" not in echo_gated
          and "[E1] 第2轮" not in echo_gated
          and "老周住在码头附近" in echo_gated,
          echo_gated)

    check("无证据包：固定无记录兜底（不伪造）",
          qe.gate_answer("老周住在灯塔里。", []) == qe.NO_EVIDENCE_ANSWER,
          qe.gate_answer("老周住在灯塔里。", []))
    check("无证据兜底不含编造事实/引用标记",
          "灯塔" not in qe.NO_EVIDENCE_ANSWER
          and "[E" not in qe.NO_EVIDENCE_ANSWER
          and qe.NO_EVIDENCE_ANSWER.strip() != "",
          qe.NO_EVIDENCE_ANSWER)
    check("无证据包也接受 {items: []} 包装",
          qe.gate_answer("随便编。", {"items": []})
          == qe.NO_EVIDENCE_ANSWER)


# ============================================================
# 5b. 受控回退（纯函数：消息 / JSON 解析 / 原文片段校验）
# ============================================================
def test_fallback_helpers() -> None:
    print("-- 受控回退纯函数 --")
    items = [
        {"id": "E1", "quote": "老周住在码头附近。\n他看守仓库。",
         "round": 2, "source": "history"},
        {"id": "E2", "quote": "老周是码头看守。", "round": 3,
         "source": "entity_entry"},
    ]
    msgs = qe.build_fallback_messages("老周住在哪里？", items)
    joined = "\n".join(str(m.get("content") or "") for m in msgs)
    check("受控消息含问题与 E1/E2 原文",
          "老周住在哪里？" in joined and "[E1]" in joined
          and "[E2]" in joined and "老周是码头看守。" in joined, joined)
    check("受控消息不含旧场景/history/系统机制词",
          all(w not in joined for w in (
              "旧场景", "场景", "history", "narrative_log", "entity_entry",
              "询问证据", "引用门", "校验", "注入", "gate", "系统")),
          joined)
    check("无证据 → 空消息（不调用）",
          qe.build_fallback_messages("老周住在哪里？", []) == [])
    check("空问题 → 空消息",
          qe.build_fallback_messages("", items) == [])

    def _ev(raw, ev=None):
        return qe.evaluate_fallback_answer(raw, items if ev is None else ev)

    raw_ok = json.dumps(
        {"answer": [{"text": "老周住在码头附近。", "evidence_id": "E1"}]},
        ensure_ascii=False)
    ok = _ev(raw_ok)
    check("合法 JSON + 原文片段 → 通过",
          ok["ok"] is True and ok["text"] == "老周住在码头附近。", str(ok))
    check("归一空白后的连续片段通过",
          _ev(json.dumps({"answer": [{
              "text": "老周住在码头附近。 他看守仓库。",
              "evidence_id": "E1"}]}, ensure_ascii=False))["ok"] is True)
    check("代码围栏中的合法 JSON 可解析",
          _ev("```json\n" + raw_ok + "\n```")["ok"] is True)
    raw_multi = json.dumps({"answer": [
        {"text": "老周住在码头附近。", "evidence_id": "E1"},
        {"text": "老周是码头看守。", "evidence_id": "E2"}]}, ensure_ascii=False)
    check("多条合法片段 → 拼接",
          _ev(raw_multi)["text"] == "老周住在码头附近。老周是码头看守。",
          str(_ev(raw_multi)))

    bad_cases = [
        ("坏 JSON", '{"answer":[{"text":"老周住在码头附近。","evidence_id":"E1"'),
        ("非 JSON", "老周住在码头附近。"),
        ("缺 answer", '{"foo": 1}'),
        ("answer 非列表", '{"answer":"E1"}'),
        ("项缺 evidence_id",
         '{"answer":[{"text":"老周住在码头附近。"}]}'),
        ("项类型不对",
         '{"answer":[{"text":1,"evidence_id":"E1"}]}'),
        ("空 answer", '{"answer":[]}'),
    ]
    for label, raw in bad_cases:
        res = _ev(raw)
        check(f"{label} → 拒绝", res["ok"] is False and res["text"] == "",
              str(res))

    bad_id = _ev(json.dumps({"answer": [{
        "text": "老周住在码头附近。", "evidence_id": "E9"}]},
        ensure_ascii=False))
    check("坏编号 E9 → 拒绝", bad_id["ok"] is False
          and bad_id["reason"] == "bad_evidence_id", str(bad_id))
    not_ex = _ev(json.dumps({"answer": [{
        "text": "老周家住在码头旁边。", "evidence_id": "E1"}]},
        ensure_ascii=False))
    check("非原文片段（改写）→ 拒绝", not_ex["ok"] is False
          and not_ex["reason"] == "not_extractive", str(not_ex))
    mismatch = _ev(json.dumps({"answer": [{
        "text": "老周住在码头附近。", "evidence_id": "E2"}]},
        ensure_ascii=False))
    check("片段不属于对应 quote → 拒绝",
          mismatch["ok"] is False, str(mismatch))
    partial = _ev(json.dumps({"answer": [
        {"text": "老周住在码头附近。", "evidence_id": "E1"},
        {"text": "老周是码头看守。", "evidence_id": "E9"}]},
        ensure_ascii=False))
    check("多项中有一项坏编号 → 整份拒绝", partial["ok"] is False, str(partial))
    check("无证据 → 拒绝且 reason=no_evidence",
          _ev(raw_ok, [])["reason"] == "no_evidence")


# ============================================================
# 6. 整机 e2e（Mock 后端；临时 saves）
# ============================================================
_QUIET_SWITCHES = (
    "ENTITY_SCAN_ENABLED", "FACT_WRITEBACK_ENABLED", "FACT_COMPARE_ENABLED",
    "EVENT_CHAIN_ENABLED", "MEMORY_RECHECK_ENABLED", "ENTITY_INTAKE_ENABLED",
    "CHANGE_RECHECK_ENABLED", "ADJUDICATION_ENABLED", "ENTITY_COREF_ENABLED",
    "ENTITY_CLAIM_ENABLED", "ENTITY_BRIEF_ENABLED",
)


@contextmanager
def _quiet_switches():
    """关掉会额外调 LLM/写状态的后台钩子，只验询问证据接线。"""
    saved = {name: getattr(config, name) for name in _QUIET_SWITCHES}
    try:
        for name in _QUIET_SWITCHES:
            setattr(config, name, False)
        yield
    finally:
        for name, value in saved.items():
            setattr(config, name, value)


_FALLBACK_MARK = "答案必须是某条原文中的连续片段"


def _backend(capture: dict, narrative: str, fallback_reply=None):
    async def backend(client, messages):
        contents = [str(m.get("content") or "") for m in messages
                    if isinstance(m, dict)]
        capture.setdefault("calls", []).append(contents)
        is_fallback = any(_FALLBACK_MARK in c for c in contents)
        if is_fallback:
            capture.setdefault("fallback_messages", []).append(
                [dict(m) for m in messages if isinstance(m, dict)])
            reply = (fallback_reply(messages)
                     if callable(fallback_reply) else fallback_reply)
            text = narrative if reply is None else str(reply)
        elif any(is_fact_sheet_head(c) for c in contents):
            capture["kp_messages"].append(
                [dict(m) for m in messages if isinstance(m, dict)])
            text = narrative
        else:
            text = narrative
        async for ev in client.emit(text):
            yield ev
    return backend


def _save_state(engine, sid: str) -> None:
    sess = engine.sessions.load(sid) or {}
    engine.sessions.save(
        sid, state_snapshot=engine.state.snapshot(),
        history=sess.get("history") or [],
        switches=sess.get("switches") or {},
        meta=sess.get("meta") or {},
        display=sess.get("display") or [])


def _run_engine_round(*, setup, narrative: str, player_input: str,
                      enabled: bool = True, fallback_reply=None) -> dict:
    from engine.llm_client import LLMClient
    from coc.assembly import build_coc_engine

    capture = {"kp_messages": []}
    old_qe = config.QUERY_EVIDENCE_ENABLED
    config.QUERY_EVIDENCE_ENABLED = enabled
    try:
        with _quiet_switches(), tempfile.TemporaryDirectory(
                prefix="qe-gate-", ignore_cleanup_errors=True) as tmp:
            engine = build_coc_engine(
                llm=LLMClient(
                    mock_backend=_backend(capture, narrative, fallback_reply),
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
            setup(engine, sid)
            events: list[dict] = []

            async def _go():
                async for ev in engine.process_round(sid, player_input):
                    events.append(ev)

            asyncio.run(_go())
            sess = engine.sessions.load(sid) or {}
            return {
                "events": events,
                "history": list(sess.get("history") or []),
                "display": list(sess.get("display") or []),
                "capture": capture,
            }
    finally:
        config.QUERY_EVIDENCE_ENABLED = old_qe


def _seed_query(engine, sid: str) -> None:
    state = engine.state
    eid = state.create_entity("npc", {"core": {"name": "老周"}},
                              source="test_fixture")
    entity_model.add_entry(
        state, eid, "identity", "住在码头附近",
        quote="老周住在码头附近。", source="test_fixture", round=1,
        source_type="witness")
    narrative_log.append_round(state, 1, "老周住在码头附近。",
                               entity_names=["老周"])
    _save_state(engine, sid)


def _seed_query_no_evidence(engine, sid: str) -> None:
    engine.state.create_entity("npc", {"core": {"name": "老周"}},
                               source="test_fixture")
    _save_state(engine, sid)


def _last_assistant(history: list[dict]) -> str:
    for msg in reversed(history):
        if msg.get("role") == "assistant" and not msg.get("type"):
            return str(msg.get("content") or "")
    return ""


def _last_display_kp(display: list[dict]) -> str:
    return str(display[-1].get("kp") or "") if display else ""


def _prompt_text(result: dict, key: str = "kp_messages") -> str:
    chunks: list[str] = []
    for messages in result["capture"].get(key) or []:
        for msg in messages:
            chunks.append(str(msg.get("content") or ""))
    return "\n".join(chunks)


def test_e2e_query_gate() -> None:
    print("-- 整机 e2e：询问轮注入 + 引用门 --")
    narrative = "老周住在码头附近[E1]。他最喜欢吃鱼。"
    result = _run_engine_round(
        setup=_seed_query, narrative=narrative,
        player_input="老周住在哪里？")
    kinds = [e.get("type") for e in result["events"]]
    prompt = _prompt_text(result)
    final = _last_assistant(result["history"])
    display_kp = _last_display_kp(result["display"])

    check("整轮：正常收尾（done、无 error）",
          "done" in kinds and "error" not in kinds, str(kinds))
    check("询问轮 prompt 注入【询问证据】",
          "【询问证据】" in prompt, prompt[-400:])
    check("询问轮 prompt 含 E1 编号与原文",
          "[E1]" in prompt and "老周住在码头附近" in prompt, prompt[-400:])
    check("询问轮 prompt 注入收紧后的回答格式文案",
          "这是在回答问题，不是复述场景" in prompt
          and "只输出答案句" in prompt and "不写动作" in prompt
          and "每个答案句末尾必须挂 [E#]" in prompt, prompt[-600:])
    check("不覆盖既有 recall_contract 注入（两区块共存）",
          "【回忆约束】" in prompt and "【询问证据】" in prompt,
          prompt[-600:])
    check("引用门只保留有有效 E# 的句子（剔除无引用句）",
          final == "老周住在码头附近。", repr(final))
    check("引用标记/证据块不上屏",
          "[E" not in final and "【询问证据】" not in final
          and "[E" not in display_kp
          and "【询问证据】" not in display_kp,
          f"history={final!r} display={display_kp!r}")
    check("history 与 display.kp 同源同净文",
          final and final == display_kp, f"{final!r} / {display_kp!r}")
    trace = next((e.get("trace") or [] for e in result["events"]
                  if e.get("type") == "round_end"), [])
    check("trace 记录 query_evidence inject/gate",
          any(t.get("module") == "query_evidence"
              and t.get("event") in ("inject", "gate") for t in trace),
          str([t for t in trace if t.get("module") == "query_evidence"]))
    check("正常有效 [E#] 路径不触发受控回退",
          not result["capture"].get("fallback_messages"),
          str(result["capture"].get("fallback_messages")))


def test_e2e_normal_narrative_unchanged() -> None:
    print("-- 整机 e2e：普通叙事不受影响 --")
    narrative = "门轴吱呀一声，你侧身走进门厅。"
    result = _run_engine_round(
        setup=_seed_query, narrative=narrative,
        player_input="我推门走进门厅。")
    kinds = [e.get("type") for e in result["events"]]
    prompt = _prompt_text(result)
    final = _last_assistant(result["history"])
    display_kp = _last_display_kp(result["display"])
    check("普通轮：正常收尾（done、无 error）",
          "done" in kinds and "error" not in kinds, str(kinds))
    check("普通轮：prompt 不含【询问证据】", "【询问证据】" not in prompt)
    check("普通轮：最终正文逐字不变",
          final == narrative and display_kp == narrative,
          f"{final!r} / {display_kp!r}")
    check("普通轮：无 query_evidence trace",
          not any(t.get("module") == "query_evidence"
                  for e in result["events"] for t in (e.get("trace") or [])),
          "unexpected query_evidence trace")


def test_e2e_switch_off() -> None:
    print("-- 整机 e2e：开关 0 回退 --")
    narrative = "老周住在码头附近。"
    result = _run_engine_round(
        setup=_seed_query, narrative=narrative,
        player_input="老周住在哪里？", enabled=False)
    kinds = [e.get("type") for e in result["events"]]
    prompt = _prompt_text(result)
    final = _last_assistant(result["history"])
    display_kp = _last_display_kp(result["display"])
    check("开关 0：正常收尾（done、无 error）",
          "done" in kinds and "error" not in kinds, str(kinds))
    check("开关 0：prompt 不注入【询问证据】",
          "【询问证据】" not in prompt)
    check("开关 0：不做引用门，正文原样保留",
          final == narrative and display_kp == narrative,
          f"{final!r} / {display_kp!r}")


def test_e2e_no_evidence_fallback() -> None:
    print("-- 整机 e2e：无证据兜底 --")
    narrative = "老周住在码头附近的灯塔里。"
    result = _run_engine_round(
        setup=_seed_query_no_evidence, narrative=narrative,
        player_input="老周住在哪里？")
    kinds = [e.get("type") for e in result["events"]]
    prompt = _prompt_text(result)
    final = _last_assistant(result["history"])
    display_kp = _last_display_kp(result["display"])
    check("无证据轮：正常收尾（done、无 error）",
          "done" in kinds and "error" not in kinds, str(kinds))
    check("无证据轮：prompt 注入无证据兜底块",
          "【询问证据】" in prompt and "没有可引用" in prompt,
          prompt[-400:])
    check("无证据轮：prompt 同样要求回答问题而非复述场景",
          "这是在回答问题，不是复述场景" in prompt
          and "不写动作" in prompt and "不要编造" in prompt,
          prompt[-400:])
    check("无证据轮：最终正文=固定无记录兜底（不伪造）",
          final == qe.NO_EVIDENCE_ANSWER
          and display_kp == qe.NO_EVIDENCE_ANSWER,
          f"{final!r} / {display_kp!r}")
    check("无证据轮：KP 编造内容不上屏",
          "灯塔" not in final and "[E" not in final, repr(final))
    check("无证据轮：不触发受控回退调用",
          not result["capture"].get("fallback_messages"),
          str(result["capture"].get("fallback_messages")))


def test_e2e_reference_clarify() -> None:
    print("-- 整机 e2e：指代不明确 → clarify（先反问，不删澄清句）--")
    narrative = "你指的是哪一个？"
    result = _run_engine_round(
        setup=_seed_query_no_evidence, narrative=narrative,
        player_input="那声音的质感怎么样？")
    kinds = [e.get("type") for e in result["events"]]
    prompt = _prompt_text(result)
    final = _last_assistant(result["history"])
    display_kp = _last_display_kp(result["display"])
    trace = next((e.get("trace") or [] for e in result["events"]
                  if e.get("type") == "round_end"), [])
    check("澄清轮：正常收尾（done、无 error）",
          "done" in kinds and "error" not in kinds, str(kinds))
    check("澄清轮：prompt 注入【询问澄清】，不注入【询问证据】",
          "【询问澄清】" in prompt and "【询问证据】" not in prompt,
          prompt[-500:])
    check("澄清轮：prompt 明确不查旧事/不回答事实/先反问",
          "不查旧事" in prompt and "不回答事实" in prompt
          and "你指的是哪个/哪一段" in prompt, prompt[-500:])
    check("澄清轮：KP 澄清句不被引用门删除",
          final == narrative and display_kp == narrative,
          f"{final!r} / {display_kp!r}")
    check("澄清轮：不变成固定无记录兜底",
          final != qe.NO_EVIDENCE_ANSWER
          and "此事无记录" not in final, repr(final))
    check("澄清轮：不触发受控回退/不新增 LLM 调用",
          not result["capture"].get("fallback_messages"),
          str(result["capture"].get("fallback_messages")))
    check("澄清轮：trace 记录 clarify",
          any(t.get("module") == "query_evidence"
              and t.get("event") == "clarify" for t in trace),
          str([t for t in trace if t.get("module") == "query_evidence"]))


def _fallback_json(text: str, evidence_id: str) -> str:
    return json.dumps(
        {"answer": [{"text": text, "evidence_id": evidence_id}]},
        ensure_ascii=False)


def test_e2e_fallback_accepted() -> None:
    print("-- 整机 e2e：无引用触发回退 → 合法 JSON 通过 --")
    old_scene = "夜风越过服务区的灯，把摊开的地图边角吹得啪啪轻响。"
    reply = _fallback_json("老周住在码头附近。", "E1")
    result = _run_engine_round(
        setup=_seed_query, narrative=old_scene,
        player_input="老周住在哪里？", fallback_reply=reply)
    kinds = [e.get("type") for e in result["events"]]
    final = _last_assistant(result["history"])
    display_kp = _last_display_kp(result["display"])
    fb_msgs = result["capture"].get("fallback_messages") or []
    fb_joined = "\n".join(
        str(m.get("content") or "") for msgs in fb_msgs for m in msgs)
    trace = next((e.get("trace") or [] for e in result["events"]
                  if e.get("type") == "round_end"), [])
    check("回退轮：正常收尾（done、无 error）",
          "done" in kinds and "error" not in kinds, str(kinds))
    check("回退轮：gate 清空旧场景 → 追加一次受控调用",
          len(fb_msgs) == 1, str(len(fb_msgs)))
    check("受控消息含问题 + E1 原文",
          "老周住在哪里？" in fb_joined and "[E1]" in fb_joined
          and "老周住在码头附近。" in fb_joined, fb_joined)
    check("受控消息不含旧场景/history/系统机制词",
          "夜风" not in fb_joined
          and all(w not in fb_joined for w in (
              "旧场景", "场景", "history", "narrative_log",
              "entity_entry", "询问证据", "引用门", "校验", "注入",
              "gate", "系统")), fb_joined)
    check("合法 JSON 通过 → 抽取文本成为最终正文",
          final == "老周住在码头附近。" and display_kp == final,
          f"{final!r} / {display_kp!r}")
    check("旧场景/证据/编号/校验不上屏",
          "夜风" not in final and "[E" not in final
          and "【询问证据】" not in final and "夜风" not in display_kp,
          repr(final))
    check("trace 记录 fallback accepted",
          any(t.get("module") == "query_evidence"
              and t.get("event") == "fallback"
              and "accepted" in str(t.get("detail") or "") for t in trace),
          str([t for t in trace if t.get("module") == "query_evidence"]))


def test_e2e_fallback_rejects() -> None:
    print("-- 整机 e2e：坏 JSON/坏编号/非原文片段 → 拒绝 + 无记录兜底 --")
    old_scene = "夜风越过服务区的灯，把摊开的地图边角吹得啪啪轻响。"
    cases = [
        ("坏 JSON", '{"answer":[{"text":"老周住在码头附近。","evidence_id":"E1"'),
        ("坏编号", _fallback_json("老周住在码头附近。", "E9")),
        ("非原文片段", _fallback_json("老周家住在码头旁边。", "E1")),
    ]
    for label, reply in cases:
        result = _run_engine_round(
            setup=_seed_query, narrative=old_scene,
            player_input="老周住在哪里？", fallback_reply=reply)
        kinds = [e.get("type") for e in result["events"]]
        final = _last_assistant(result["history"])
        display_kp = _last_display_kp(result["display"])
        fb_msgs = result["capture"].get("fallback_messages") or []
        trace = next((e.get("trace") or [] for e in result["events"]
                      if e.get("type") == "round_end"), [])
        check(f"{label}：整轮完成（done、无 error）",
              "done" in kinds and "error" not in kinds, str(kinds))
        check(f"{label}：调用一次受控回退", len(fb_msgs) == 1,
              str(len(fb_msgs)))
        check(f"{label}：拒绝 → 无记录兜底",
              final == qe.NO_EVIDENCE_ANSWER
              and display_kp == final,
              f"{final!r} / {display_kp!r}")
        check(f"{label}：旧场景/坏内容/编号不上屏",
              "夜风" not in final and "老周" not in final
              and "[E" not in final and "夜风" not in display_kp,
              f"{final!r} / {display_kp!r}")
        check(f"{label}：trace 记录 reject",
              any(t.get("module") == "query_evidence"
                  and t.get("event") == "fallback"
                  and "reject" in str(t.get("detail") or "")
                  for t in trace),
              str([t for t in trace if t.get("module") == "query_evidence"]))


def test_e2e_fallback_exception() -> None:
    print("-- 整机 e2e：受控调用异常只 trace，无记录兜底 --")
    def _boom(_messages):
        raise RuntimeError("boom")

    result = _run_engine_round(
        setup=_seed_query,
        narrative="夜风越过服务区的灯，把摊开的地图边角吹得啪啪轻响。",
        player_input="老周住在哪里？", fallback_reply=_boom)
    kinds = [e.get("type") for e in result["events"]]
    final = _last_assistant(result["history"])
    display_kp = _last_display_kp(result["display"])
    trace = next((e.get("trace") or [] for e in result["events"]
                  if e.get("type") == "round_end"), [])
    check("异常：整轮完成（done、无 error）",
          "done" in kinds and "error" not in kinds, str(kinds))
    check("异常：无记录兜底且旧场景不上屏",
          final == qe.NO_EVIDENCE_ANSWER and display_kp == final
          and "夜风" not in final,
          f"{final!r} / {display_kp!r}")
    check("异常：trace 记录受控回退失败",
          any("受控回退失败" in str(t.get("detail") or "")
              for t in trace),
          str([t for t in trace if "回退" in str(t.get("detail") or "")]))


def test_fallback_no_evidence_no_call() -> None:
    print("-- 受控回退：无证据绝不调用 --")
    from engine.game_loop import _maybe_query_fallback

    class _NoCallLLM:
        def __init__(self):
            self.calls = 0

        async def stream_chat(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("无证据时不应调用 LLM")
            yield  # pragma: no cover

    llm = _NoCallLLM()
    res = asyncio.run(_maybe_query_fallback(llm, "老周住在哪里？", [],
                                            round_no=1))
    check("无证据 → 不调用 LLM（called=False）",
          res.get("called") is False and llm.calls == 0, str(res))
    check("无证据 → 固定无记录兜底",
          res.get("text") == qe.NO_EVIDENCE_ANSWER, str(res))


# ============================================================
# 7. 接线静态检查
# ============================================================
def test_wiring() -> None:
    print("-- 接线 --")
    src = GAME_LOOP_FILE.read_text(encoding="utf-8")
    inject_call = src.find("_qe_info = _maybe_inject_query_evidence(")
    # 注入在 process_round 调用 _inject_facts_and_contract（内部 assembler.assemble）
    # 之前；该函数定义在文件前部，故按调用点比较而不是按源码里 assemble 行的位置。
    s3_call = src.find("async for _ev in self._inject_facts_and_contract(")
    gate_call = src.find("_qe_gated = _apply_query_gate(")
    hist_write = src.find("if _round_writes_history(round_text, _out_status):")
    check("询问轮证据注入在 prompt 组装前",
          -1 < inject_call < s3_call,
          f"inject={inject_call} s3_call={s3_call}")
    check("引用门在 history 写入前",
          -1 < gate_call < hist_write,
          f"gate={gate_call} hist={hist_write}")
    check("game_loop 顶层零 coc import（局部 import 在 helper 内）",
          "from coc.query_evidence import" not in src.splitlines()[0]
          and not any(line.startswith(("from coc", "import coc"))
                      for line in src.splitlines()),
          "top-level coc import found")
    check("关态 helper 不 import coc（query_evidence_enabled 早退）",
          "if not query_evidence_enabled():" in src
          and "def query_evidence_enabled()" in src, "")
    check("受控回退 helper 存在且只在 gate 后正文为空+有证据时追加",
          "async def _maybe_query_fallback(" in src
          and "if not str(round_text or \"\").strip() and _items_has_evidence(_qe_items):" in src
          and src.find("_apply_query_gate(") < src.find("_maybe_query_fallback(")
          < src.find("_strict_finalize("),
          "fallback wiring missing")
    check("受控回退使用同一 self.llm（不新建 LLMClient）",
          "_maybe_query_fallback(\n                        self.llm," in src,
          "self.llm not passed to fallback")


def main() -> int:
    test_switch()
    test_is_query()
    test_reference_routing()
    test_rag_entities()
    test_answer_text_contract()
    test_build_and_render()
    test_gate_answer()
    test_fallback_helpers()
    test_fallback_no_evidence_no_call()
    test_e2e_query_gate()
    test_e2e_normal_narrative_unchanged()
    test_e2e_switch_off()
    test_e2e_no_evidence_fallback()
    test_e2e_reference_clarify()
    test_e2e_fallback_accepted()
    test_e2e_fallback_rejects()
    test_e2e_fallback_exception()
    test_fallback_rejects_garbage()
    test_wiring()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
