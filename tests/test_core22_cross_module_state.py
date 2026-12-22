# -*- coding: utf-8 -*-
"""核心22 跨模块共享状态
================================================================================


覆盖
----
- ``world_foundation`` 多写者多 key 共存（8 个核心写者、11 个 key 互不覆盖）；
- ``entity`` / ``tag`` 多模块写同一实体不丢不重（structured_extraction /
  persona_silhouette / tag_settling / contact_log）；
- ``clue`` / ``npc_location`` / ``extraction`` 共享状态读写一致
  （clue_chain ↔ undercurrent ↔ structured_extraction ↔ world_foundation_slice）；
- 跨模块写入后 snapshot → JSON → 新 StateStore.restore 再读 / 继续写；
- 检查「无写入方 / 重复写者 / 空壳」：只记录真实缺陷，不顺手修产品。

本轮只新增测试，不改产品/提示词/默认；不迁移钩子/工具；不跑 50；不打包。

运行：``python -X utf8 -B tests/test_core22_cross_module_state.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则 / AI 判断权保留：程序只做客观状态读写校验，不替 KP 决定叙事；
· 开关法：模块禁用后不写状态、不注册依赖类型/工具；
· 完成 = 物理闭环：写入后必须能被下一轮 / 恢复后的读回证伪；
· 有序度 / 剃刀：只补跨模块共享状态的最小验证面，不新增产品机制。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
os.environ.pop("NPC_BEHAVIOR_UNLOCK", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from clock_text import ui_time_line  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.module_config_parser import ModuleConfigParser  # noqa: E402
from coc.time_flow import TimeFlow  # noqa: E402
from coc.world_foundation_slice import WorldFoundationSlice  # noqa: E402
from coc.clue_chain import ClueChain  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402
from coc.undercurrent import Undercurrent  # noqa: E402
from coc.player_imprint import PlayerImprint  # noqa: E402
from coc.npc_behavior import NpcBehavior  # noqa: E402
from coc.world_update import WorldUpdate  # noqa: E402
from coc.tag_settling import TagSettling  # noqa: E402
from coc.consistency_check import ConsistencyCheck  # noqa: E402
from coc.contact_log import ContactLog  # noqa: E402
from coc.persona_silhouette import PersonaSilhouette  # noqa: E402
from coc import attr_gate, entity_model  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SID = "s-core22-cross-module"
TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 900) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


class RecordingAssembler:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def inject(self, layer, content, priority=5, source=None, round_no=0) -> None:
        self.items.append({"layer": layer, "content": content,
                           "priority": priority, "source": source,
                           "round_no": round_no})


class MultiHarness:
    """同一 StateStore/总线/网关上装配多个模块（跨模块共享状态用）。"""

    def __init__(self, store: StateStore, module_classes, *,
                 round_no: int = 0, disabled: tuple[str, ...] = ()) -> None:
        self.store = store
        self.gateway = ToolGateway()
        self.bus = ModuleBus()
        self.asm = RecordingAssembler()
        self.modules: dict[str, object] = {}
        self.ctxs: dict[str, ModuleContext] = {}
        for cls in module_classes:
            mod = cls()
            self.modules[mod.name] = mod
            self.bus.register(mod)
        for name in disabled:
            self.bus.disable_module(name)
        self.bus.begin_round(SID)
        self.store.set_round(round_no)
        self.gateway.begin_round(session_id=SID, round_no=round_no)
        self.round_no = round_no
        self._refresh_ctxs(round_no)
        for mod in self.bus.enabled_modules():
            self.bus.run_hook(mod.name, "on_register", self.ctxs[mod.name])

    def _refresh_ctxs(self, round_no: int) -> None:
        for name, mod in self.modules.items():
            ctx = ModuleContext(
                self.store,
                AIPrimitives(self.bus, self.gateway, self.asm, name),
                self.bus, SID, round_no)
            self.ctxs[name] = ctx
            mod._last_ctx = ctx

    def next_round(self, round_no: int) -> None:
        self.store.set_round(round_no)
        self.bus.begin_round(SID)
        self.gateway.begin_round(session_id=SID, round_no=round_no)
        self.round_no = round_no
        self._refresh_ctxs(round_no)

    def hook(self, module_name: str, hook_name: str, *args) -> None:
        self.bus.run_hook(module_name, hook_name, self.ctxs[module_name], *args)

    def all_hooks(self, hook_name: str, *args) -> None:
        for mod in self.bus.enabled_modules():
            self.bus.run_hook(mod.name, hook_name, self.ctxs[mod.name], *args)

    def execute(self, name: str, args: dict) -> dict:
        async def _go():
            with state_access.writer_scope(self.gateway.writer_of(name)):
                return await self.gateway.execute(name, args)
        return asyncio.run(_go())

    def route(self, msg: dict) -> None:
        self.bus.route(msg)

    def drain(self) -> list[dict]:
        return self.bus.arbitrate_constraints(session_id=SID)

    def snap(self) -> str:
        return json.dumps(self.store.snapshot(), ensure_ascii=False,
                          sort_keys=True, default=str)


def save_load(store: StateStore) -> StateStore:
    """保存 → JSON 落盘形态 → 新 StateStore 恢复（不共享内存对象）。"""
    raw = json.dumps(store.snapshot(), ensure_ascii=False)
    snap = json.loads(raw)
    restored = StateStore()
    restored.restore(snap)
    return restored


def _legal_check(store: StateStore, round_no: int = 1) -> None:
    """本轮规则引擎检定成功（来源合法，供 register_entity 直登）。"""
    try:
        attr_gate.register(store)
    except Exception:
        pass
    attr_gate.note_check(store, "侦查", True, "成功", "test", round_no=round_no)


def sandbox_expected() -> dict:
    with open(config.SANDBOX_CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return {
        "name": cfg["name"], "tone": cfg["tone"],
        "atmosphere_word": cfg.get("atmosphere_word", ""),
        "era": cfg.get("era", ""), "region": cfg.get("region", ""),
        "world_setting": cfg.get("world_setting", ""),
    }


WRITER_MODULES = [
    ModuleConfigParser, TimeFlow, WorldFoundationSlice, StructuredExtraction,
    ClueChain, Undercurrent, PlayerImprint, NpcBehavior, PersonaSilhouette,
    WorldUpdate, TagSettling, ConsistencyCheck, ContactLog,
]

EXPECTED_FOUNDATION_KEYS = {
    "module_config", "time_start", "clue_board",
    "entity:npc_1", "entity:npc_2", "imprint:1", "npc_bg:npc_1",
    "world_update:10", "world_update_cursor", "settled_tags",
    "consistency_last_day",
}
EXPECTED_FOUNDATION_SOURCES = {
    "module_config": "module_config_parser",
    "time_start": "module_config_parser",
    "clue_board": "clue_chain",
    "entity:npc_1": "structured_extraction",
    "entity:npc_2": "structured_extraction",
    "imprint:1": "player_imprint",
    "npc_bg:npc_1": "npc_behavior",
    "world_update:10": "world_update",
    "world_update_cursor": "world_update",
    "settled_tags": "tag_settling",
    "consistency_last_day": "consistency_check",
}
EXPECTED_SUMMARY = ("至第10轮：客厅：烧毁旧宅（共1条）；"
                    "由叙事推断：接触新对象：npc_1、接触新对象：npc_2（共2条）")


def build_cross_module_state(*, round_no: int = 10,
                             disabled: tuple[str, ...] = ()) -> dict:
    """装配 8 个 world_foundation 写者 + 共享状态消费者，跑完一轮跨模块写入。"""
    store = StateStore()
    pc_id = store.create_entity("pc", {"core": {
        "name": "调查员", "hp": 10, "hp_max": 10,
        "san": 50, "san_max": 99}}, source="test")
    h = MultiHarness(store, WRITER_MODULES, round_no=round_no,
                     disabled=disabled)
    h.all_hooks("on_new_session", {})
    _legal_check(store, round_no)

    r_a = h.execute("gen__register_entity", {
        "etype": "npc", "name": "甲", "brief": "守夜人",
        "importance": "关键人物"})
    r_b = h.execute("gen__register_entity", {
        "etype": "npc", "name": "乙", "brief": "船夫",
        "importance": "关键人物"})
    npc1 = r_a.get("entity_id", "")
    npc2 = r_b.get("entity_id", "")
    r_npc = h.execute("gen__update_npc_state", {
        "npc_id": npc1, "relation_note": "戒备"})
    r_imp = h.execute("gen__log_imprint", {
        "action": "烧毁旧宅", "target": "老宅", "place": "客厅", "intent": "有意"})
    r_content = h.execute("gen__register_content", {
        "entity_id": npc1, "content_type": "message",
        "content_data": "灯下刻着数字7"})
    r_temp = h.execute("gen__note_temp", {
        "text": "墙上有新鲜划痕", "kind": "异常行为"})
    r_clue1 = h.execute("gen__register_clue", {
        "name": "血迹", "content": "地板上有暗红血迹", "linked_entity": npc1})
    r_clue2 = h.execute("gen__register_clue", {
        "name": "钥匙", "content": "抽屉里一把旧钥匙",
        "prereqs": ["血迹"], "is_counter": True,
        "counter_layer": "undercurrent", "linked_entity": npc1})
    h.route({"from": "major_event", "to": "*", "type": "event_burst",
             "payload": {"name": "钟楼失火", "round": round_no,
                         "pc_id": npc1}})

    tool_calls = [
        {"name": "gen__register_entity", "args": {"name": "甲"}, "result": r_a},
        {"name": "gen__register_entity", "args": {"name": "乙"}, "result": r_b},
        {"name": "gen__update_npc_state", "args": {"npc_id": npc1},
         "result": r_npc},
        {"name": "gen__register_content", "args": {"entity_id": npc1},
         "result": r_content},
        {"name": "gen__register_clue", "args": {"name": "血迹"},
         "result": r_clue1},
        {"name": "gen__register_clue", "args": {"name": "钥匙"},
         "result": r_clue2},
    ]
    h.all_hooks("on_round_end", "甲和乙在码头交谈。", tool_calls)
    return {
        "store": store, "h": h, "pc_id": pc_id, "npc1": npc1, "npc2": npc2,
        "r_a": r_a, "r_b": r_b, "r_npc": r_npc, "r_imp": r_imp,
        "r_content": r_content, "r_temp": r_temp,
        "r_clue1": r_clue1, "r_clue2": r_clue2,
        "tool_calls": tool_calls,
    }


# ============================================================
# 1. world_foundation 多写者多 key 共存
# ============================================================
def test_world_foundation_multi_writer_coexist() -> None:
    print("-- world_foundation：8 写者 / 11 key 共存、不互相覆盖 --")
    state = build_cross_module_state()
    store = state["store"]
    found = store.list_foundation()
    check("WF01 8 个写者的 11 个 key 同时存在（不丢 key）",
          set(found) == EXPECTED_FOUNDATION_KEYS,
          brief({"found": sorted(found), "expected": sorted(EXPECTED_FOUNDATION_KEYS)}))

    expected_values = {
        "module_config": sandbox_expected(),
        "time_start": {"slot": "上午"},
        "clue_board": {"total": 2, "counters": 1, "round": 10},
        "entity:npc_1": {"name": "甲", "type": "npc",
                         "brief": "守夜人", "round": 10},
        "entity:npc_2": {"name": "乙", "type": "npc",
                         "brief": "船夫", "round": 10},
        "imprint:1": {"round": 10, "action": "烧毁旧宅",
                      "target": "老宅", "place": "客厅"},
        "npc_bg:npc_1": {"name": "甲", "relation": "戒备",
                         "rumors": [], "granularity": "高"},
        "world_update:10": {"summary": EXPECTED_SUMMARY, "cursor": 10},
        "world_update_cursor": 10,
        "settled_tags": {"round": 10, "tags": {"关键人物": 2}},
        "consistency_last_day": 1,
    }
    actual_values = {k: store.get_data("world_foundation", k)
                     for k in sorted(expected_values)}
    check("WF02 每个 key 的值都保持各自写者写入的内容（无跨 key 覆盖）",
          actual_values == expected_values,
          brief({"actual": actual_values, "expected": expected_values}))

    expected_layers = {k: "global" for k in EXPECTED_FOUNDATION_KEYS}
    expected_layers["time_start"] = "module"
    layers = {k: store.get_foundation_layer(k)
              for k in sorted(EXPECTED_FOUNDATION_KEYS)}
    check("WF03 layer 侧表正确（time_start=module，其余=global）",
          layers == expected_layers,
          brief({"layers": layers, "expected": expected_layers}))

    audit = store.snapshot().get("audit", [])
    sources: dict[str, list[str]] = {}
    for rec in audit:
        if rec.get("op") == "set_data" and rec.get("type") == "world_foundation":
            sources.setdefault(str(rec.get("key")), []).append(
                str(rec.get("source")))
    expected_sources = {k: [v] for k, v in EXPECTED_FOUNDATION_SOURCES.items()}
    check("WF04 每个 world_foundation key 恰有 1 个写者、归属与合同一致（无重复写者）",
          sources == expected_sources
          and len(set(EXPECTED_FOUNDATION_SOURCES.values())) == 8,
          brief({"sources": sources, "expected": expected_sources}))


# ============================================================
# 2. entity/tag 多模块写同一实体不丢不重
# ============================================================
def test_entity_tag_multi_module_same_entity() -> None:
    print("-- entity/tag：structured_extraction / persona / tag_settling / contact_log --")
    store = StateStore()
    store.create_entity("pc", {"core": {
        "name": "调查员", "hp": 10, "hp_max": 10,
        "san": 50, "san_max": 99}}, source="test")
    h = MultiHarness(
        store,
        [ModuleConfigParser, TimeFlow, StructuredExtraction,
         PersonaSilhouette, TagSettling, ContactLog],
        round_no=10)
    h.all_hooks("on_new_session", {})
    _legal_check(store, 10)

    r_a = h.execute("gen__register_entity", {
        "etype": "npc", "name": "甲", "brief": "守夜人",
        "importance": "关键人物"})
    r_b = h.execute("gen__register_entity", {
        "etype": "npc", "name": "乙", "brief": "船夫",
        "importance": "关键人物"})
    npc1, npc2 = r_a.get("entity_id", ""), r_b.get("entity_id", "")
    h.route({"from": "major_event", "to": "*", "type": "event_burst",
             "payload": {"name": "钟楼失火", "round": 10, "pc_id": npc1}})
    h.all_hooks("on_round_end", "甲和乙在码头交谈。", [
        {"name": "gen__register_entity", "args": {"name": "甲"}, "result": r_a},
        {"name": "gen__register_entity", "args": {"name": "乙"}, "result": r_b},
    ])

    expected_npc1 = [
        {"tag": "关键人物", "source": "structured_extraction", "weight": 2.0},
        {"tag": "经历:钟楼失火", "source": "persona_silhouette", "weight": 1.5},
        {"tag": "已接触", "source": "contact_log", "weight": 1.0},
    ]
    expected_npc2 = [
        {"tag": "关键人物", "source": "structured_extraction", "weight": 2.0},
        {"tag": "已接触", "source": "contact_log", "weight": 1.0},
    ]
    check("ET01 同一实体获 3 个模块写入的标签：全部保留、标签名不重复、权重正确",
          store.get_tags(npc1) == expected_npc1
          and store.get_tags(npc2) == expected_npc2
          and len({t["tag"] for t in store.get_tags(npc1)}) == 3,
          brief({"npc1": store.get_tags(npc1), "npc2": store.get_tags(npc2),
                 "expected_npc1": expected_npc1, "expected_npc2": expected_npc2}))

    ent1 = store.get_entity(npc1) or {}
    entries1 = entity_model.list_entries(store, npc1)
    locs = store.get_data("npc_location", "locations", {}) or {}
    world_entities = [e for e in store.list_entities(only_world=True)
                      if e["type"] in ("npc", "item", "place")]
    check("ET02 同一实体本身不丢不重：core/personality_seed 保留、identity 恰 1 条、位置记录 1 条、无非预期新实体",
          ent1.get("type") == "npc"
          and (ent1.get("data", {}).get("core") or {})
          == {"name": "甲", "brief": "守夜人"}
          and "personality_seed" in (ent1.get("data") or {})
          and len(entries1) == 1
          and entries1[0].get("kind") == "identity"
          and entries1[0].get("content") == "甲：守夜人"
          and list(locs) == [npc1, npc2]
          and sorted(e["id"] for e in world_entities) == sorted([npc1, npc2]),
          brief({"entity": ent1, "entries": entries1, "locs": locs,
                 "world_entities": [e["id"] for e in world_entities]}))

    log = store.get_data("contact_log", "log") or []
    check("ET03 contact_log 同轮同实体合并记录：2 条日志、已接触标签每实体 1 个",
          len(log) == 2
          and log[0].get("what_id") == npc1
          and log[0].get("how") == ["gen__register_entity"]
          and log[1].get("what_id") == npc2
          and sorted(store.entities_with_tag("已接触")) == sorted([npc1, npc2]),
          brief(log))

    # 重复写入不丢不重：同事件再来一次 → 仅经历标签加权，不新增标签
    h.route({"from": "major_event", "to": "*", "type": "event_burst",
             "payload": {"name": "钟楼失火", "round": 10, "pc_id": npc1}})
    # 下一轮同名确认：不新建实体、不重复 identity、不改旧标签
    h.next_round(11)
    h.hook("structured_extraction", "on_player_input", "甲抬起头。")
    r_confirm = h.execute("gen__register_entity",
                          {"etype": "npc", "name": "甲"})
    h.all_hooks("on_round_end", "甲抬起头。", [
        {"name": "gen__register_entity", "args": {"name": "甲"},
         "result": r_confirm},
    ])
    expected_npc1_repeat = [
        {"tag": "关键人物", "source": "structured_extraction", "weight": 2.0},
        {"tag": "经历:钟楼失火", "source": "persona_silhouette", "weight": 2.5},
        {"tag": "已接触", "source": "contact_log", "weight": 1.0},
    ]
    log2 = store.get_data("contact_log", "log") or []
    check("ET04 重复写入不丢不重：同事件仅加权(2.5)、同名确认不新建实体/不重复 identity/标签仍 3 个",
          r_confirm.get("status") == "confirmed_existing"
          and r_confirm.get("entity_id") == npc1
          and store.get_tags(npc1) == expected_npc1_repeat
          and len(entity_model.list_entries(store, npc1)) == 1
          and len([e for e in store.list_entities(only_world=True)
                   if e["type"] == "npc"]) == 2
          and store.get_tags(npc2) == expected_npc2
          and len(log2) == 3
          and log2[2].get("what_id") == npc1
          and (store.get_data("npc_location", "locations", {}) or {})
          .get(npc1, {}).get("last_interact_round") == 11,
          brief({"r_confirm": r_confirm, "tags": store.get_tags(npc1),
                 "entries": entity_model.list_entries(store, npc1),
                 "log": log2,
                 "loc": (store.get_data("npc_location", "locations", {}) or {}).get(npc1)}))


# ============================================================
# 3. clue / npc_location / extraction 共享状态读写一致
# ============================================================
def test_clue_npc_location_extraction_shared_state() -> None:
    print("-- clue / npc_location / extraction：跨模块读写一致 --")
    store = StateStore()
    h = MultiHarness(
        store,
        [StructuredExtraction, ClueChain, Undercurrent, WorldFoundationSlice],
        round_no=1)
    h.hook("structured_extraction", "on_player_input", "我走进灯塔，观察四周。")
    _legal_check(store, 1)

    r_npc = h.execute("gen__register_entity", {
        "etype": "npc", "name": "灯塔守卫", "brief": "守塔的人"})
    npc_id = r_npc.get("entity_id", "")
    r_content = h.execute("gen__register_content", {
        "entity_id": npc_id, "content_type": "message",
        "content_data": "灯下刻着数字7"})
    r_temp = h.execute("gen__note_temp", {
        "text": "墙上有新鲜划痕", "kind": "异常行为"})
    r_clue1 = h.execute("gen__register_clue", {
        "name": "血迹", "content": "地板上有暗红血迹",
        "linked_entity": npc_id})
    r_clue2 = h.execute("gen__register_clue", {
        "name": "钥匙", "content": "抽屉里一把旧钥匙",
        "prereqs": ["血迹"], "is_counter": True,
        "counter_layer": "undercurrent", "linked_entity": npc_id})

    contents = store.get_data("extraction", "contents") or {}
    temp = store.get_data("extraction", "temp") or []
    locs = store.get_data("npc_location", "locations") or {}
    board = store.get_data("clue", "board") or {}
    check("CN01 三个共享类型写入一致：extraction.contents/temp + npc_location + clue.board 引用同一 npc_id",
          r_npc.get("allowed") is True and r_npc.get("registered") is True
          and r_content.get("content_id") == "cont_1"
          and r_temp.get("note_id") == "note_1"
          and r_clue1.get("clue_id") == "clue_1"
          and r_clue2.get("clue_id") == "clue_2"
          and contents.get("cont_1") == {
              "content_id": "cont_1", "entity_id": npc_id,
              "entity_name": "灯塔守卫", "content_type": "message",
              "content_data": "灯下刻着数字7", "discovered_round": 1,
              "status": "active"}
          and temp == [{"id": "note_1", "round": 1, "kind": "异常行为",
                        "text": "墙上有新鲜划痕", "refs": 0}]
          and store.get_data("extraction", "temp_counter") == 1
          and locs.get(npc_id) == {
              "npc_id": npc_id, "status": "unknown",
              "last_known_place": "", "last_updated_round": 1}
          and board.get("clue_1", {}).get("linked_entity") == npc_id
          and board.get("clue_2", {}).get("linked_entity") == npc_id
          and contents["cont_1"]["entity_id"] == npc_id
          and store.get_entity(npc_id) is not None,
          brief({"r_npc": r_npc, "r_content": r_content, "r_temp": r_temp,
                 "r_clue1": r_clue1, "r_clue2": r_clue2,
                 "contents": contents, "temp": temp, "locs": locs,
                 "board": board}))

    h.all_hooks("on_round_end", "灯塔守卫抬起头。", [
        {"name": "gen__register_entity", "args": {}, "result": r_npc},
        {"name": "gen__register_content", "args": {}, "result": r_content},
    ])
    locs2 = store.get_data("npc_location", "locations") or {}
    check("CN02 跨模块读一致：clue_chain 汇总 clue_board、undercurrent 读反线索加压力、npc_location 更新最近交流轮",
          store.get_data("world_foundation", "clue_board")
          == {"total": 2, "counters": 1, "round": 1}
          and store.get_data("undercurrent", "pressure") == 4.0
          and locs2.get(npc_id, {}).get("last_interact_round") == 1
          and store.get_data("world_foundation", f"entity:{npc_id}")
          == {"name": "灯塔守卫", "type": "npc",
              "brief": "守塔的人", "round": 1},
          brief({"clue_board": store.get_data("world_foundation", "clue_board"),
                 "pressure": store.get_data("undercurrent", "pressure"),
                 "loc": locs2.get(npc_id),
                 "foundation": store.get_data(
                     "world_foundation", f"entity:{npc_id}")}))

    # 下一轮：消费者读回同一份共享状态
    h.drain()
    h.asm.items.clear()
    h.next_round(2)
    h.hook("clue_chain", "on_player_input", "我继续查看。")
    h.hook("structured_extraction", "on_player_input", "我看看四周。")
    clue_items = [i for i in h.asm.items
                  if i["layer"] == "state" and "【线索板】" in i["content"]]
    archive_items = [i for i in h.asm.items
                     if i["layer"] == "state" and "【提取档案】" in i["content"]]
    check("CN03 下一轮读回：clue_chain 注入线索板（含前置/实体引用）、structured_extraction 注入提取档案",
          len(clue_items) == 1
          and clue_items[0]["content"]
          == "【线索板】已确立的线索（网状结构，← 为前置）：\n"
             "- 血迹：地板上有暗红血迹\n"
             "- 钥匙（反线索） ← 血迹：抽屉里一把旧钥匙"
          and len(archive_items) == 1
          and archive_items[0]["content"]
          == "【提取档案】\n- 灯塔守卫·message：灯下刻着数字7\n"
             "临时记忆: 墙上有新鲜划痕",
          brief({"clue": clue_items, "archive": archive_items}))

    q_content = h.execute("gen__query_content", {"entity_id": npc_id})
    q_loc = h.execute("gen__query_npc_location", {"npc_id": npc_id})
    check("CN04 structured_extraction 只读工具读回同一份 extraction / npc_location",
          q_content.get("count") == 1
          and q_content.get("contents") == [{
              "content_id": "cont_1", "entity_id": npc_id,
              "entity_name": "灯塔守卫", "content_type": "message",
              "content_data": "灯下刻着数字7", "discovered_round": 1}]
          and q_loc == {"npc_id": npc_id, "status": "unknown",
                        "last_known_place": "", "last_updated_round": 1,
                        "last_interact_round": 1, "name": "灯塔守卫"},
          brief({"q_content": q_content, "q_loc": q_loc}))

    q_clue = h.execute("gen__query_foundation", {"keyword": "血迹"})
    q_content_hit = h.execute("gen__query_foundation", {"keyword": "数字7"})
    q_entity = h.execute("gen__query_foundation", {"keyword": "灯塔守卫"})
    check("CN05 world_foundation_slice.query 跨模块读回 clue / extraction / entity / entity_entry",
          q_clue.get("hits") == ["[线索] 血迹：地板上有暗红血迹"]
          and q_content_hit.get("hits") == ["[内容] [灯塔守卫·message] 灯下刻着数字7"]
          and q_entity.get("hits") == [
              "[实体] 灯塔守卫（npc_1）：守塔的人",
              "[内容] [灯塔守卫·message] 灯下刻着数字7",
              "[条目] 灯塔守卫（npc_1）·identity：灯塔守卫：守塔的人"],
          brief({"clue": q_clue, "content": q_content_hit,
                 "entity": q_entity}))

    # undercurrent 下一轮再次读 clue.board：压力 4.0 + (2.0 + 2.0 反线索) = 8.0
    h.hook("undercurrent", "on_round_end", "叙事", [])
    check("CN06 undercurrent 下一轮再读共享 clue.board：压力 4.0 → 8.0（反线索加成持续生效）",
          store.get_data("undercurrent", "pressure") == 8.0,
          brief(store.get_data("undercurrent", "pressure")))

    # 对照：无 clue 状态时 undercurrent 只积基础压力（加成确实来自共享状态）
    store2 = StateStore()
    h2 = MultiHarness(store2, [Undercurrent], round_no=1)
    h2.hook("undercurrent", "on_round_end", "叙事", [])
    check("CN07 对照：无 clue.board 时 pressure 仅基础 2.0（无幽灵反线索加成）",
          store2.get_data("undercurrent", "pressure") == 2.0,
          brief(store2.get_data("undercurrent", "pressure")))


# ============================================================
# 4. 跨模块写入后 snapshot/restore 再读
# ============================================================
def test_cross_module_snapshot_restore_readback() -> None:
    print("-- snapshot/restore：跨模块写入后整体恢复再读 --")
    state = build_cross_module_state()
    store = state["store"]
    npc1, npc2 = state["npc1"], state["npc2"]
    original_snap = store.snapshot()

    restored = save_load(store)
    check("SR01 snapshot → JSON → restore 后完整快照逐项一致（实体/标签/条目/typed_data/地基/layer/事件/类型/审计/轮次）",
          restored.snapshot() == original_snap,
          brief({"restored_keys": sorted(restored.get_data("world_foundation", "x") or {}),
                 "types": sorted(restored.list_types())}))

    check("SR02 restore 后共享状态读回一致：world_foundation/entity/tag/clue/npc_location/extraction/undercurrent",
          restored.get_data("world_foundation", "module_config")
          == sandbox_expected()
          and restored.get_data("world_foundation", "time_start")
          == {"slot": "上午"}
          and restored.get_data("world_foundation", "clue_board")
          == {"total": 2, "counters": 1, "round": 10}
          and restored.get_data("world_foundation", f"entity:{npc1}")
          == {"name": "甲", "type": "npc", "brief": "守夜人", "round": 10}
          and restored.get_data("world_foundation", "imprint:1")
          == {"round": 10, "action": "烧毁旧宅",
              "target": "老宅", "place": "客厅"}
          and restored.get_data("world_foundation", "world_update_cursor") == 10
          and restored.get_data("world_foundation", "settled_tags")
          == {"round": 10, "tags": {"关键人物": 2}}
          and restored.get_data("undercurrent", "pressure") == 4.0
          and restored.get_data("npc_location", "locations", {}).get(npc1)
          == {"npc_id": npc1, "status": "unknown",
              "last_known_place": "", "last_updated_round": 10,
              "last_interact_round": 10}
          and restored.get_data("extraction", "contents", {}).get("cont_1", {})
          .get("entity_id") == npc1
          and restored.get_data("clue", "board", {}).get("clue_2", {})
          .get("linked_entity") == npc1
          and restored.get_tags(npc1) == store.get_tags(npc1)
          and restored.get_tags(npc2) == store.get_tags(npc2)
          and len(entity_model.list_entries(restored, npc1)) == 1,
          brief({"foundation": sorted(restored.list_foundation()),
                 "pressure": restored.get_data("undercurrent", "pressure"),
                 "tags": restored.get_tags(npc1)}))

    # 新模块实例（新总线/网关）在恢复后的状态上读回
    h2 = MultiHarness(
        restored,
        [WorldFoundationSlice, ClueChain, StructuredExtraction,
         Undercurrent, NpcBehavior],
        round_no=11)
    h2.all_hooks("on_player_input", "我看看四周")
    clues = [i for i in h2.asm.items
             if i["source"] == "clue_chain" and "【线索板】" in i["content"]]
    archives = [i for i in h2.asm.items
                if i["source"] == "structured_extraction"
                and "【提取档案】" in i["content"]]
    npc_views = [i for i in h2.asm.items
                 if i["source"] == "npc_behavior" and "【NPC 后台速览】" in i["content"]]
    cons = h2.drain()
    near = [c for c in cons if c.get("source") == "world_foundation_slice"
            and c.get("content", "").startswith("【世界近况】")]
    check("SR03 restore 后新实例读回：线索板/提取档案/NPC 后台速览/世界近况均来自恢复状态",
          len(clues) == 1 and "钥匙" in clues[0]["content"]
          and "血迹" in clues[0]["content"]
          and len(archives) == 1
          and "- 甲·message：灯下刻着数字7" in archives[0]["content"]
          and len(npc_views) == 1
          and npc_views[0]["content"] == "【NPC 后台速览】\n- 甲（npc_1）：关系 戒备"
          and len(near) == 1
          and near[0]["content"] == f"【世界近况】{EXPECTED_SUMMARY}",
          brief({"clues": clues, "archives": archives,
                 "npc_views": npc_views, "near": near}))

    q_content = h2.execute("gen__query_content", {"entity_id": npc1})
    q_loc = h2.execute("gen__query_npc_location", {"npc_id": npc1})
    q_clue = h2.execute("gen__query_foundation", {"keyword": "血迹"})
    check("SR04 restore 后只读/查询工具读回旧共享状态",
          q_content.get("count") == 1
          and q_loc.get("status") == "unknown"
          and q_loc.get("last_interact_round") == 10
          and q_clue.get("hits") == ["[线索] 血迹：地板上有暗红血迹"],
          brief({"content": q_content, "loc": q_loc, "clue": q_clue}))

    # restore 后继续写：undercurrent 读恢复后的 clue.board（含反线索）继续积压
    h2.hook("undercurrent", "on_round_end", "叙事", [])
    check("SR05 restore 后继续写：undercurrent 读回旧 clue.board 与旧压力 4.0 → 8.0",
          restored.get_data("undercurrent", "pressure") == 8.0,
          brief(restored.get_data("undercurrent", "pressure")))

    # restore 不重放 on_new_session：module_config/time_start/clock 旧值不被改写
    check("SR06 restore 不重放 on_new_session：地基 module_config/time_start 与 clock.now 保持旧值",
          restored.get_data("world_foundation", "module_config")
          == original_snap["typed_data"]["world_foundation"]["module_config"]
          and restored.get_data("world_foundation", "time_start")
          == {"slot": "上午"}
          and restored.get_data("clock", "now")
          == {"day": 1, "slot": "上午", "year_note": None, "season": None},
          brief({"time_start": restored.get_data("world_foundation", "time_start"),
                 "clock": restored.get_data("clock", "now")}))


# ============================================================
# 5. 无写入方 / 重复写者 / 空壳
# ============================================================
def test_no_writer_duplicate_writer_and_empty_shell() -> None:
    print("-- 无写入方 / 重复写者 / 空壳 --")
    state = build_cross_module_state()
    store = state["store"]
    npc1 = state["npc1"]

    # ---- 无写入方：preset_entity_names 只读不写（真实缺陷只记录，不修）----
    scanned: list[str] = []
    for base in (ROOT / "coc", ROOT / "engine", ROOT / "modules"):
        for p in base.rglob("*.py"):
            if "preset_entity_names" in p.read_text(encoding="utf-8"):
                scanned.append(p.relative_to(ROOT).as_posix())
    for p in (ROOT / "config.py", ROOT / "main.py"):
        if p.is_file() and "preset_entity_names" in p.read_text(encoding="utf-8"):
            scanned.append(p.relative_to(ROOT).as_posix())
    check("NW01 无写入方（已知缺口·只记录不修）：preset_entity_names 全产品源码仅 structured_extraction 读取、无任何写入点",
          scanned == ["coc/structured_extraction.py"]
          and "preset_entity_names" not in store.list_foundation(),
          brief({"scanned": sorted(scanned),
                 "foundation_keys": sorted(store.list_foundation())}))

    # 读通道本身存在：外部塞入预设名单后 register_entity 按合法来源登记
    store_p = StateStore()
    hp = MultiHarness(store_p, [StructuredExtraction], round_no=1)
    store_p.write_foundation("preset_entity_names", ["预设守卫"], source="test")
    r_preset = hp.execute("gen__register_entity", {
        "etype": "npc", "name": "预设守卫", "brief": "预设实体"})
    hp.all_hooks("on_round_end", "预设守卫站在门口。", [
        {"name": "gen__register_entity", "args": {}, "result": r_preset},
    ])
    check("NW02 读取通道存在：外部种子 preset_entity_names 后按「模组配置预设实体」合法登记（但核心22无写入方）",
          r_preset.get("allowed") is True
          and r_preset.get("registered") is True
          and r_preset.get("status") == "registered"
          and store_p.get_data("world_foundation", "entity:npc_1")
          == {"name": "预设守卫", "type": "npc",
              "brief": "预设实体", "round": 1},
          brief({"r": r_preset,
                 "foundation": store_p.get_data(
                     "world_foundation", "entity:npc_1")}))

    # ---- 重复写者：共享类型多写者但同 key 不重复 / 同实体标签不重复 ----
    audit = store.snapshot().get("audit", [])
    sources: dict[str, list[str]] = {}
    for rec in audit:
        if rec.get("op") == "set_data" and rec.get("type") == "world_foundation":
            sources.setdefault(str(rec.get("key")), []).append(
                str(rec.get("source")))
    dup_keys = {k: v for k, v in sources.items() if len(v) != 1}
    tag_names = [t["tag"] for t in store.get_tags(npc1)]
    check("DW01 重复写者检查：world_foundation 无同 key 多写者；同一实体标签名无重复、来源跨 3 模块",
          not dup_keys
          and len(set(EXPECTED_FOUNDATION_SOURCES.values())) == 8
          and len(tag_names) == len(set(tag_names)) == 3
          and {t["source"] for t in store.get_tags(npc1)}
          == {"structured_extraction", "persona_silhouette", "contact_log"},
          brief({"dup_keys": dup_keys, "audit_sources": sources,
                 "tags": store.get_tags(npc1)}))

    # ---- 空壳 1：关闭 writer（tag_settling）后跑完同轮 → 无该模块 key，其他写者照常 ----
    state_d = build_cross_module_state(disabled=("tag_settling",))
    store_d = state_d["store"]
    keys_d = set(store_d.list_foundation())
    expected_without = EXPECTED_FOUNDATION_KEYS - {"settled_tags"}
    tags_d = store_d.get_tags(state_d["npc1"])
    check("ES01 关闭 tag_settling：不写 settled_tags（无空壳 key），其他写者 key 全在、标签权重未被加权",
          keys_d == expected_without
          and store_d.get_data("world_foundation", "settled_tags") is None
          and "settled_tags" not in (store_d.snapshot().get("typed_data", {})
                                     .get("world_foundation", {}) or {})
          and [t for t in tags_d if t["tag"] == "关键人物"]
          == [{"tag": "关键人物", "source": "structured_extraction",
               "weight": 1.0}]
          and len(tags_d) == 3,
          brief({"keys": sorted(keys_d), "tags": tags_d}))

    # ---- 空壳 2：建局即禁用 structured_extraction → 类型/工具均不注册、无依赖空壳 ----
    store_e = StateStore()
    he = MultiHarness(
        store_e, [StructuredExtraction, ClueChain, Undercurrent],
        round_no=1, disabled=("structured_extraction",))
    typed_e = store_e.snapshot().get("typed_data", {}) or {}
    check("ES02 建局即禁用 structured_extraction：extraction/npc_location 类型与写工具不注册、无依赖空壳状态",
          "extraction" not in store_e.list_types()
          and "npc_location" not in store_e.list_types()
          and not he.gateway.has_tool("gen__register_entity")
          and not he.gateway.has_tool("gen__query_npc_location")
          and typed_e.get("extraction") is None
          and typed_e.get("npc_location") is None
          and "clue" in store_e.list_types()
          and he.gateway.has_tool("gen__register_clue"),
          brief({"types": sorted(store_e.list_types()),
                 "tools": [t["name"] for t in he.gateway.list_tools()],
                 "typed_data_keys": sorted(typed_e)}))


def main() -> int:
    global TREE_BEFORE
    TREE_BEFORE = _tree_runtime_files()
    print("核心22 跨模块共享状态（阶段 3）：")
    test_world_foundation_multi_writer_coexist()
    test_entity_tag_multi_module_same_entity()
    test_clue_npc_location_extraction_shared_state()
    test_cross_module_snapshot_restore_readback()
    test_no_writer_duplicate_writer_and_empty_shell()
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（全程内存）",
          TREE_BEFORE is not None and after == TREE_BEFORE,
          brief({"before": TREE_BEFORE, "after": after}))
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
