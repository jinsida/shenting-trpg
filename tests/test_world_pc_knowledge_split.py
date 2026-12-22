# -*- coding: utf-8 -*-
"""世界状态 / PC 认知分层测试。


覆盖
----
1. P1 neighborhood【在场】由世界 placement/场景决定：世界在场、PC 认知
   unknown/nearby 的 NPC 仍进【在场】；世界坐标不在当前场景时不进；
2. KP 实体状态块用世界位置（placement → 地点名），不把
   npc_location.status=unknown 当世界事实；无世界坐标时才回退 PC 认知并标注
   「（PC已知）」；
3. 玩家 fact_sheet 保持 PC 认知：unknown / nearby 不进玩家【身边】/present；
4. 只目标实体；state / persona / 注入层不含 secret.content；
5. 只读：装配/注入前后 state 快照一致；
6. 源码接线：neighborhood 不再有 npc_location 过滤 helper；entity_context
   用 placement 世界位置并保留 PC 已知标注。

运行：``python -X utf8 -B tests/test_world_pc_knowledge_split.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 盲 AI 原则：KP 得到世界视角；玩家侧事实清单只保留 PC 认知；
· 分工原则：程序只投影已登记的 placement / 位置记录，不判断剧情；
· AI 判断权保留：程序不替 KP 决定叙事，PC 认知也不冒充世界事实；
· 剃刀：只改两个投影读取口径，不新增字段/写面/迁移；
· 开关法：纯只读投影，删除调用即退场。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_context as ec  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import npc_pool  # noqa: E402
from engine.context_assembler import ContextAssembler  # noqa: E402
from engine.narrative.fact_sheet import (  # noqa: E402
    build_fact_sheet, present_groups)
from engine.neighborhood import build_neighborhood  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
import engine.game_loop as game_loop  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SECRET_ZHOU = "保险柜密码是三七二十一（秘密正文，不得进KP状态或人设）"
SECRET_CHEN = "陈氏旧账的钥匙藏在灶台底下（秘密正文，不得进KP状态或人设）"
HEAD_PRESENT = "【在场】"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def _section(text: str, head: str) -> str:
    for line in str(text or "").splitlines():
        if line.startswith(head):
            return line[len(head):].strip()
    return ""


def _snapshot(state) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def _card(card_id: str, history: str, voice: str, secret: dict) -> dict:
    return {
        "card_id": card_id,
        "depth": "ordinary",
        "inner": {
            "history": history,
            "fears": ["半夜的敲门声"],
            "habits": ["数铜板"],
            "voice": voice,
            "contradiction": "",
        },
        "secret": secret,
    }


CARD_ZHOU = _card(
    "inner_01", "年轻时在码头扛过包", "话少，尾音拖得长。",
    {"content": SECRET_ZHOU, "visibility": "hook",
     "hints": ["袖口有洗不掉的药味"], "stages": [], "reveal_state": ""},
)
CARD_CHEN = _card(
    "inner_02", "陈氏账房的旧账本一直锁在柜里", "说话轻，爱先笑一声。",
    {"content": SECRET_CHEN, "visibility": "never",
     "hints": ["指甲缝里有墨"], "stages": [], "reveal_state": ""},
)


class Trace:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, source: str, kind: str, content: str) -> None:
        self.calls.append((str(source), str(kind), str(content)))


def _fixture():
    """世界「海鸥旅社」：老周(PC unknown)/老陈(PC nearby) 世界坐标都在这里；
    钱五（无世界坐标，PC unknown）用于 PC 已知回退。"""
    state = StateStore()
    for name in ("entity_entry", "npc_location", "extraction",
                 "narrative_log", "scene_graph"):
        state.register_type(name, version=1, description=name)
    place = state.create_entity(
        "place", {"core": {"name": "海鸥旅社"}}, source="test")
    state.create_entity(
        "pc", {"core": {"name": "林远", "possessions": []}}, source="test")
    zhou = state.create_entity(
        "npc", {"core": {"name": "老周", "role": "码头看守",
                         "appearance": "穿着旧围裙"}}, source="test")
    chen = state.create_entity(
        "npc", {"core": {"name": "老陈", "role": "账房先生",
                         "appearance": "戴着圆眼镜"}}, source="test")
    wu = state.create_entity(
        "npc", {"core": {"name": "钱五", "role": "船工"}}, source="test")
    entity_model.set_placement(
        state, zhou, importance="major", scene_id=place,
        parent_id="", slot="")
    entity_model.set_placement(
        state, chen, importance="minor", scene_id=place,
        parent_id="", slot="")
    state.set_data("scene_graph", "graph", {
        "placement": place,
        "placement_name": "海鸥旅社",
        "places": {place: {"name": "海鸥旅社", "parent_id": ""}},
    }, source="test")
    state.set_data("npc_location", "locations", {
        zhou: {"npc_id": zhou, "status": "unknown",
               "last_known_place": "去向不明", "last_updated_round": 2},
        chen: {"npc_id": chen, "status": "nearby",
               "last_known_place": "后院", "last_updated_round": 2},
        wu: {"npc_id": wu, "status": "unknown",
             "last_known_place": "渡口", "last_updated_round": 1},
    }, source="test")
    npc_pool.save_card(state, CARD_ZHOU)
    npc_pool.save_card(state, CARD_CHEN)
    npc_pool.bind_pool_card(state, zhou, "inner_01")
    npc_pool.bind_pool_card(state, chen, "inner_02")
    return state, {"place": place, "zhou": zhou, "chen": chen, "wu": wu}


def _layer_text(assembler, layer: str) -> str:
    return "\n".join(e.get("content", "")
                     for e in assembler._layers[layer])


# ============================================================
# 1. P1：世界 placement 决定在场（PC unknown 不排除）
# ============================================================
def test_neighborhood_world_presence() -> None:
    print("-- P1：世界 placement 决定【在场】 --")
    state, ids = _fixture()
    text = build_neighborhood(state)
    present = _section(text, HEAD_PRESENT)
    check("世界坐标在本场景 → 老周进 P1 present（PC unknown 不排除）",
          "老周" in present, f"present={present!r}")
    check("世界坐标在本场景 → 老陈进 P1 present（PC nearby 不排除）",
          "老陈" in present, f"present={present!r}")
    check("场景行来自世界 scene_graph",
          _section(text, "【场景】") == "海鸥旅社", text)
    check("PC 认知 unknown/nearby 不在块内当标签",
          "unknown" not in text and "nearby" not in text
          and "下落不明" not in text and "就在附近" not in text, text)


# ============================================================
# 2. KP 状态块：用世界位置，不把 PC unknown 当世界事实
# ============================================================
def test_entity_state_world_location() -> None:
    print("-- KP 状态块：世界位置（placement → 地点名） --")
    state, ids = _fixture()
    zhou_state = ec.assemble_entity_state(state, [ids["zhou"]])
    check("KP 状态块用世界位置（老周在海鸥旅社）",
          "老周在海鸥旅社" in zhou_state, zhou_state)
    check("PC unknown 不当世界事实（不出现下落不明/去向不明/unknown）",
          all(x not in zhou_state for x in
              ("下落不明", "去向不明", "unknown", "PC已知")), zhou_state)
    check("KP 状态块不混入人设/条目/secret",
          all(x not in zhou_state for x in
              ("码头看守", "年轻", "【NPC】", SECRET_ZHOU, SECRET_CHEN)),
          zhou_state)

    wu_state = ec.assemble_entity_state(state, [ids["wu"]])
    check("无世界坐标：回退 PC 认知并标注（PC已知）",
          "钱五" in wu_state and "（PC已知）" in wu_state, wu_state)
    check("无世界坐标：不把 PC 位置写成世界句「钱五在渡口」",
          "钱五在渡口" not in wu_state, wu_state)


# ============================================================
# 3. 玩家 fact_sheet 保持 PC 认知
# ============================================================
def test_fact_sheet_pc_knowledge() -> None:
    print("-- 玩家 fact_sheet：PC 认知不变 --")
    state, ids = _fixture()
    groups = present_groups(state)
    check("PC unknown 仍在 fact 的 unknown 组（不进 present）",
          "老周" in groups["unknown"] and "老周" not in groups["present"],
          str(groups))
    check("PC nearby 仍在 fact 的 nearby 组（不进 present）",
          "老陈" in groups["nearby"] and "老陈" not in groups["present"],
          str(groups))
    sheet = build_fact_sheet(state)
    present_line = ""
    for line in sheet.splitlines():
        if line.startswith("身边：") or line.startswith("在场："):
            present_line = line
    check("玩家事实清单【身边/在场】不含世界在场的 unknown/nearby NPC",
          "老周" not in present_line and "老陈" not in present_line,
          f"present_line={present_line!r}")
    # 同一状态下 P1 世界视角仍显示他们（分层不互相抹掉）
    p1 = build_neighborhood(state)
    check("同一状态：P1 世界视角仍显示老周/老陈",
          "老周" in _section(p1, HEAD_PRESENT)
          and "老陈" in _section(p1, HEAD_PRESENT), p1)


# ============================================================
# 4. 只目标 / secret 不泄漏 / 注入层 / 不写状态
# ============================================================
def test_injection_target_secret_readonly() -> None:
    print("-- 只目标 / secret / 注入 / 只读 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    before = _snapshot(state)
    state_text = ec.assemble_entity_state(state, [zhou])
    persona = ec.assemble_entity_persona(state, [zhou])
    check("只目标：状态/人设都不混入老陈/钱五",
          all(x not in state_text + persona for x in
              ("老陈", "钱五", "账房先生", "船工")),
          f"state={state_text!r} persona={persona[:120]!r}")
    check("secret.content 不进状态/人设",
          SECRET_ZHOU not in state_text + persona
          and SECRET_CHEN not in state_text + persona, "")

    assembler = ContextAssembler()
    trace = Trace()
    out = game_loop._maybe_inject_entity_context(
        state, "老周现在在哪？", 3, assembler=assembler, trace=trace)
    layer = _layer_text(assembler, "state")
    check("注入层含 KP 世界位置状态（老周在海鸥旅社。）",
          state_text.strip() in layer and "老周在海鸥旅社" in layer, layer[:200])
    check("注入层含目标人设、不含 secret/他人",
          persona.strip() in layer and SECRET_ZHOU not in layer
          and SECRET_CHEN not in layer and "老陈" not in layer,
          layer[:200])
    check("注入 trace 记录 entity_context",
          any(c[0] == "engine" and c[1] == "entity_context"
              and f"round=3" in c[2] and zhou in c[2] for c in trace.calls),
          str(trace.calls))
    check("只读：装配+注入前后 state 快照一致",
          _snapshot(state) == before, "state mutated")
    check("兼容入口仍只对有卡目标返回组合文本",
          ec.assemble_entity_context(state, [zhou]) != ""
          and ec.assemble_entity_context(state, [ids["wu"]]) == "", "")


# ============================================================
# 5. 源码接线
# ============================================================
def test_wiring_source() -> None:
    print("-- 源码接线 --")
    nb_src = (ROOT / "engine" / "neighborhood.py").read_text(encoding="utf-8")
    ec_src = (ROOT / "coc" / "entity_context.py").read_text(encoding="utf-8")
    check("neighborhood 不再有 npc_location 在场过滤 helper",
          "_location_excluded" not in nb_src
          and "_npc_statuses" not in nb_src, "")
    check("neighborhood 在场仍由当前场景匹配",
          "_in_current_scene(e, scene_id, family_ids, family_names)" in nb_src,
          "")
    check("entity_context 用 placement 世界位置",
          "_world_place" in ec_src and "placement" in ec_src, "")
    check("entity_context 保留 PC 已知标注",
          "（PC已知）" in ec_src, "")
    fs_src = (ROOT / "engine" / "narrative" / "fact_sheet.py").read_text(
        encoding="utf-8")
    check("fact_sheet 仍按 status nearby/unknown 不进 present（未改）",
          'rec.get("status") in ("nearby", "unknown")' in fs_src, "")


def main() -> int:
    print("世界状态 / PC 认知分层：")
    test_neighborhood_world_presence()
    test_entity_state_world_location()
    test_fact_sheet_pc_knowledge()
    test_injection_target_secret_readonly()
    test_wiring_source()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
