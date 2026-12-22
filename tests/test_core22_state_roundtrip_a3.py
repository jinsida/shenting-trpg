# -*- coding: utf-8 -*-
"""核心22 状态往返-A3：world_foundation_slice / tag_settling / structured_extraction
================================================================================


覆盖（每个模块）
----------------
- 写状态 → 下一轮 / 再次读回（模块自己或既定消费者经 ctx.state 读回，不是只读旁路）；
- StateStore.snapshot → JSON 序列化 → 新 StateStore.restore → 再读回 / 继续写；
- 多次写入不丢不重（连续轮次 / 同键覆盖不新增 / 同实体确认不重复建）；
- 模块关闭（总线禁用后钩子不写、工具门禁回原文、不重新启用前无新状态）与
  可验证的失败路径（校验/引用冲突/上限拒绝不半写、状态快照不变）。

本轮只新增测试，不改产品/提示词/默认；发现真实缺陷只记录失败原文，不顺手修。

运行：``python -X utf8 -B tests/test_core22_state_roundtrip_a3.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则 / AI 判断权保留：程序只做客观状态读写校验，不替 KP 决定叙事；
· 开关法：模块禁用后钩子与工具都不得再写状态；
· 完成 = 物理闭环：写入后必须能被下一轮 / 恢复后的读回证伪；
· 有序度 / 剃刀：只补状态往返的最小验证面，不新增产品机制。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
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
from engine.module_bus import ModuleBus  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.world_foundation_slice import WorldFoundationSlice  # noqa: E402
from coc.tag_settling import TagSettling  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402
from coc import attr_gate, entity_model  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SID = "s-core22-roundtrip-a3"
UNAVAILABLE = {"error": "该工具当前不可用，请继续叙事。"}

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 500) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    """本轮测试运行前后对照：logs/saves 运行时文件 + pyc/__pycache__。"""
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


class RecordingAssembler:
    """记录模块注入（state/scene 层），用于验证下一轮读回确实走到 KP 可见面。"""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def inject(self, layer, content, priority=5, source=None, round_no=0) -> None:
        self.items.append({"layer": layer, "content": content,
                           "priority": priority, "source": source,
                           "round_no": round_no})


class Harness:
    """模块级上下文 + StateStore（不装配整机，不落盘）。"""

    def __init__(self, store: StateStore, module_cls, *,
                 register: bool = True, round_no: int = 0) -> None:
        self.store = store
        self.gateway = ToolGateway()
        self.bus = ModuleBus()
        self.asm = RecordingAssembler()
        self.module = module_cls()
        self.bus.register(self.module)
        self.bus.begin_round(SID)
        self.ctx = self.new_ctx(round_no)
        self.module._last_ctx = self.ctx
        if register:
            self.bus.run_hook(self.module.name, "on_register", self.ctx)

    def new_ctx(self, round_no: int) -> ModuleContext:
        return ModuleContext(
            self.store,
            AIPrimitives(self.bus, self.gateway, self.asm, self.module.name),
            self.bus, SID, round_no)

    def next_round(self, round_no: int) -> ModuleContext:
        self.store.set_round(round_no)
        self.bus.begin_round(SID)
        self.gateway.begin_round(session_id=SID, round_no=round_no)
        self.ctx = self.new_ctx(round_no)
        self.module._last_ctx = self.ctx
        return self.ctx

    def hook(self, hook_name: str, *args) -> None:
        self.bus.run_hook(self.module.name, hook_name, *args)

    def execute(self, name: str, args: dict) -> dict:
        async def _go():
            with state_access.writer_scope(self.gateway.writer_of(name)):
                return await self.gateway.execute(name, args)
        return asyncio.run(_go())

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


# ============================================================
# world_foundation_slice
# ============================================================
SLICE_NOTE = "本场景优先从世界地基深挖取材：引用已注册实体/线索/印记与旧事，细节仅作补充。"


def test_world_foundation_slice_state_roundtrip() -> None:
    print("-- world_foundation_slice：写状态 / 下一轮读回 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, WorldFoundationSlice)
    h.next_round(1)
    store.write_foundation("world_update:2",
                           {"summary": "至第2轮：钟楼灯火熄灭", "cursor": 2},
                           source="test")
    store.set_data("world_foundation", "world_update_cursor", 2, source="test")

    r1 = h.execute("gen__set_slice_mode",
                   {"mode": "详细提取", "scope": "本场景"})
    events1 = store.get_events(limit=100)
    check("WFS01 写状态：gen__set_slice_mode 写 slice.current + 追加模式切换事件",
          r1 == {"mode": "详细提取", "scope": "本场景", "note": SLICE_NOTE}
          and store.get_data("slice", "current")
          == {"mode": "详细提取", "scope": "本场景", "round": 1}
          and len(events1) == 1
          and events1[0].get("actor") == "地基切片"
          and events1[0].get("target") == "AI"
          and events1[0].get("action") == "模式切换"
          and events1[0].get("detail") == "详细提取（本场景）",
          brief({"result": r1, "slice": store.get_data("slice", "current"),
                 "events": events1}))

    # 下一轮：on_player_input 读回 slice.current + world_update 近况并注入
    h.next_round(2)
    h.asm.items.clear()
    cons = h.drain()
    h.hook("on_player_input", h.ctx, "我看看四周")
    cons = h.drain()
    check("WFS02 下一轮读回：注入【世界近况】p2 + 【地基切片】p3（读自 state）",
          cons == [
              {"source": "world_foundation_slice", "priority": 2,
               "kind": "hidden", "content": "【世界近况】至第2轮：钟楼灯火熄灭",
               "session_id": SID},
              {"source": "world_foundation_slice", "priority": 3,
               "kind": "hidden",
               "content": f"【地基切片】详细提取（范围：本场景）：{SLICE_NOTE}",
               "session_id": SID},
          ] and h.asm.items == [],
          brief({"constraints": cons, "asm": h.asm.items}))

    # 多次写入：同键覆盖、事件逐笔保留、不新增第二个 slice key
    r2 = h.execute("gen__set_slice_mode",
                   {"mode": "完全独立", "scope": "全局"})
    h.next_round(3)
    r3 = h.execute("gen__set_slice_mode",
                   {"mode": "混合", "scope": "本场景"})
    events3 = store.get_events(limit=100)
    slice_table = (store.snapshot().get("typed_data", {}) or {}).get("slice", {})
    check("WFS03 多次写入不丢不重：current 为最后一次、3 条事件按序保留、slice 仅 current 键",
          r2.get("mode") == "完全独立" and r3.get("mode") == "混合"
          and store.get_data("slice", "current")
          == {"mode": "混合", "scope": "本场景", "round": 3}
          and list(slice_table) == ["current"]
          and [e.get("detail") for e in events3]
          == ["详细提取（本场景）", "完全独立（全局）", "混合（本场景）"],
          brief({"slice": store.get_data("slice", "current"),
                 "slice_keys": list(slice_table),
                 "details": [e.get("detail") for e in events3]}))

    # snapshot / restore 读回
    restored = save_load(store)
    check("WFS04 snapshot/restore 读回：slice.current/事件/类型/world_update 完整",
          restored.get_data("slice", "current")
          == {"mode": "混合", "scope": "本场景", "round": 3}
          and restored.get_events(limit=100) == events3
          and "slice" in restored.list_types()
          and restored.get_data("world_foundation", "world_update:2")
          == {"summary": "至第2轮：钟楼灯火熄灭", "cursor": 2}
          and restored.get_data("world_foundation", "world_update_cursor") == 2,
          brief({"slice": restored.get_data("slice", "current"),
                 "types": sorted(restored.list_types()),
                 "events": restored.get_events(limit=100)}))

    h2 = Harness(restored, WorldFoundationSlice)
    h2.next_round(4)
    h2.asm.items.clear()
    h2.hook("on_player_input", h2.ctx, "恢复后继续")
    cons_r = h2.drain()
    slice_content = ("【地基切片】混合（范围：本场景）："
                     "本场景部分参考世界地基，部分自行设计；与既有实体/线索保持一致。")
    check("WFS05 restore 后新实例读回旧状态：注入恢复后的切片模式 + 世界近况",
          [c.get("content") for c in cons_r]
          == ["【世界近况】至第2轮：钟楼灯火熄灭", slice_content]
          and [c.get("priority") for c in cons_r] == [2, 3],
          brief(cons_r))

    r4 = h2.execute("gen__set_slice_mode",
                    {"mode": "详细提取", "scope": "全局"})
    events4 = restored.get_events(limit=100)
    check("WFS06 restore 后继续写：round=4、旧 3 条事件保留且追加第 4 条",
          r4.get("mode") == "详细提取"
          and restored.get_data("slice", "current")
          == {"mode": "详细提取", "scope": "全局", "round": 4}
          and len(events4) == 4 and events4[:3] == events3
          and events4[3].get("detail") == "详细提取（全局）",
          brief({"slice": restored.get_data("slice", "current"),
                 "details": [e.get("detail") for e in events4]}))

    # 默认态（混合+全局）不注入切片指令；过期近况（距 cursor>5 轮）不注入
    store_d = StateStore()
    hd = Harness(store_d, WorldFoundationSlice)
    hd.next_round(1)
    hd.execute("gen__set_slice_mode", {"mode": "混合", "scope": "全局"})
    hd.next_round(2)
    hd.drain()
    hd.asm.items.clear()
    hd.hook("on_player_input", hd.ctx, "我看看四周")
    cons_d = hd.drain()
    check("WFS07 默认态（混合+全局）且无近况：不注入任何约束",
          cons_d == [] and hd.asm.items == [],
          brief({"constraints": cons_d, "asm": hd.asm.items}))

    store_d.write_foundation("world_update:2",
                             {"summary": "至第2轮：钟楼灯火熄灭", "cursor": 2},
                             source="test")
    store_d.set_data("world_foundation", "world_update_cursor", 2, source="test")
    hd.next_round(8)      # 8 - 2 = 6 > 5：过期
    hd.drain()
    hd.hook("on_player_input", hd.ctx, "我看看四周")
    cons_d2 = hd.drain()
    check("WFS08 世界近况过期（距 cursor 6 轮）+ 默认态：不注入",
          cons_d2 == [], brief(cons_d2))


def _make_foundation_query_store() -> tuple[StateStore, str]:
    """种子：实体/线索/NPC后台/印记/内容/条目/世界更新/沉底标签 8 个检索源。"""
    store = StateStore()
    store.set_round(2)
    store.register_type("clue", version=1, description="线索（测试）")
    store.register_type("npc_bg", version=1, description="NPC后台（测试）")
    store.register_type("imprint", version=1, description="行为印记（测试）")
    store.register_type("extraction", version=1, description="提取档案（测试）")
    entity_model.ensure_types(store)
    eid = store.create_entity("npc", {"core": {"name": "灯塔守卫", "brief": "守塔的人"}},
                              source="test")
    store.set_data("clue", "board", {
        "clue_1": {"id": "clue_1", "name": "血迹线索", "content": "地板暗红",
                   "prereqs": [], "is_counter": False, "counter_layer": "",
                   "linked_entity": "", "round": 1}}, source="test")
    store.set_data("npc_bg", "store", {
        eid: {"interaction_count": 1, "history": [],
              "rumors": ["夜里搬货"], "relation": "戒备森严",
              "last_seen_round": 1, "granularity": "高"}}, source="test")
    store.set_data("imprint", "log", [
        {"round": 2, "action": "烧毁旧宅", "target": "老宅"}], source="test")
    store.set_data("extraction", "contents", {
        "cont_1": {"content_id": "cont_1", "entity_id": eid,
                   "entity_name": "老周", "content_type": "message",
                   "content_data": "密码藏在钟楼", "discovered_round": 1,
                   "status": "active"}}, source="test")
    store.set_data("entity_entry", eid, {
        "entries": [{"entry_id": "x", "kind": "identity",
                     "content": "守塔人，独居", "quote": ""}]}, source="test")
    store.write_foundation("world_update:2",
                           {"summary": "至第2轮：钟楼灯火熄灭", "cursor": 2},
                           source="test")
    store.set_data("world_foundation", "world_update_cursor", 2, source="test")
    store.write_foundation("settled_tags",
                           {"round": 10, "tags": {"坚毅": 2}}, source="test")
    return store, eid


def test_world_foundation_slice_query_readback() -> None:
    print("-- world_foundation_slice：gen__query_foundation 多源读回 / 只读 / 失败 --")
    store, _eid = _make_foundation_query_store()
    h = Harness(store, WorldFoundationSlice)
    h.next_round(2)
    before = h.snap()
    expected = {
        "灯塔守卫": ["[实体] 灯塔守卫（npc_1）：守塔的人"],
        "血迹线索": ["[线索] 血迹线索：地板暗红"],
        "戒备森严": ["[NPC后台] 灯塔守卫：关系 戒备森严；夜里搬货"],
        "烧毁旧宅": ["[印记] 第2轮：烧毁旧宅"],
        "密码": ["[内容] [老周·message] 密码藏在钟楼"],
        "独居": ["[条目] 灯塔守卫（npc_1）·identity：守塔人，独居"],
        "灯火熄灭": ["[地基] 世界更新·第2轮：至第2轮：钟楼灯火熄灭"],
        "坚毅": ["[地基] 标签沉底·第10轮：坚毅（2 实体）"],
    }
    got = {}
    for kw in expected:
        res = h.execute("gen__query_foundation", {"keyword": kw})
        got[kw] = res.get("hits")
    check("WFS09 query 读回 8 个检索源（实体/线索/NPC后台/印记/内容/条目/世界更新/沉底标签）",
          got == expected,
          brief({"got": got, "expected": expected}))
    check("WFS09b query 成功读回为只读（状态快照不变）",
          h.snap() == before,
          brief({"snap_equal": h.snap() == before}))

    empty = h.execute("gen__query_foundation", {"keyword": "   "})
    none = h.execute("gen__query_foundation", {"keyword": "根本没有的东西"})
    check("WFS10 失败路径：空 keyword 回原文、无命中回空列表、状态快照不变",
          empty == {"error": "keyword 不能为空。"}
          and none.get("hits") == [] and none.get("count") == 0
          and h.snap() == before,
          brief({"empty": empty, "none": none,
                 "snap_equal": h.snap() == before}))

    bad = h.execute("gen__set_slice_mode", {"mode": "不存在"})
    health = h.bus.get_health_report().get("world_foundation_slice", {})
    check("WFS11 schema 校验失败：非法 mode 原文拒绝、状态不变、模块仍可用",
          "参数校验失败" in str(bad.get("error", ""))
          and "mode" in str(bad.get("error", ""))
          and h.snap() == before
          and health.get("available") is True and health.get("fail_count") == 0,
          brief({"bad": bad, "snap_equal": h.snap() == before,
                 "health": health}))


def test_world_foundation_slice_disabled() -> None:
    print("-- world_foundation_slice：模块关闭 / 建局即禁用 --")
    store = StateStore()
    h = Harness(store, WorldFoundationSlice)
    h.next_round(1)
    h.execute("gen__set_slice_mode", {"mode": "详细提取", "scope": "本场景"})
    before = h.snap()
    h.bus.disable_module("world_foundation_slice")
    h.asm.items.clear()
    h.hook("on_player_input", h.ctx, "我看看四周")
    cons = h.drain()
    blocked = h.execute("gen__set_slice_mode", {"mode": "混合"})
    check("WFS12 模块关闭：不注入、工具回不可用原文、状态快照不变（旧状态保留）",
          h.asm.items == [] and cons == [] and blocked == UNAVAILABLE
          and h.snap() == before
          and store.get_data("slice", "current")
          == {"mode": "详细提取", "scope": "本场景", "round": 1},
          brief({"asm": h.asm.items, "constraints": cons, "blocked": blocked,
                 "snap_equal": h.snap() == before}))

    h.bus.enable_module("world_foundation_slice")
    re = h.execute("gen__set_slice_mode", {"mode": "混合", "scope": "全局"})
    check("WFS13 重新启用：工具恢复并写回 slice.current（同键覆盖、事件追加）",
          re.get("mode") == "混合"
          and store.get_data("slice", "current")
          == {"mode": "混合", "scope": "全局", "round": 1}
          and len(store.get_events(limit=100)) == 2,
          brief({"re": re, "slice": store.get_data("slice", "current")}))

    # 建局即禁用：on_register 跳过 → 不注册 slice 类型、不注册工具（无依赖空壳）
    store_e = StateStore()
    he = Harness(store_e, WorldFoundationSlice, register=False)
    he.bus.disable_module("world_foundation_slice")
    he.next_round(1)
    he.bus.run_hook("world_foundation_slice", "on_register", he.ctx)
    check("WFS14 建局即禁用：不注册 slice 类型、不注册工具、不产生状态",
          "slice" not in store_e.list_types()
          and he.gateway.list_tools() == []
          and store_e.snapshot().get("typed_data", {}).get("slice") is None,
          brief({"types": sorted(store_e.list_types()),
                 "tools": he.gateway.list_tools()}))


# ============================================================
# tag_settling
# ============================================================
def make_tag_store(round_no: int = 10) -> tuple[StateStore, tuple[str, str, str]]:
    store = StateStore()
    store.set_round(round_no)
    e1 = store.create_entity("npc", {"core": {"name": "甲"}},
                             source="test", round_no=round_no)
    e2 = store.create_entity("npc", {"core": {"name": "乙"}},
                             source="test", round_no=round_no)
    e3 = store.create_entity("npc", {"core": {"name": "丙"}},
                             source="test", round_no=round_no)
    store.add_tag(e1, "坚毅", source="test")
    store.add_tag(e1, "孤僻", source="test")
    store.add_tag(e1, "场外氛围", source="test")
    store.add_tag(e2, "坚毅", source="test")
    store.add_tag(e2, "场外氛围", source="test")
    return store, (e1, e2, e3)


def tag_weight(tags: list[dict], tag: str):
    for t in tags:
        if t.get("tag") == tag:
            return t.get("weight")
    return None


def test_tag_settling_state_roundtrip() -> None:
    print("-- tag_settling：写状态 / 下一轮读回 / snapshot-restore --")
    store, (e1, e2, _e3) = make_tag_store(10)
    h = Harness(store, TagSettling)
    h.next_round(10)
    h.hook("on_round_end", h.ctx, "叙事", [])
    events1 = store.get_events(limit=100)
    check("TS01 第10轮沉底：成熟标签跨2实体+1.0、排除场外氛围/单实体、写地基+事件",
          tag_weight(store.get_tags(e1), "坚毅") == 2.0
          and tag_weight(store.get_tags(e2), "坚毅") == 2.0
          and tag_weight(store.get_tags(e1), "孤僻") == 1.0
          and tag_weight(store.get_tags(e1), "场外氛围") == 1.0
          and tag_weight(store.get_tags(e2), "场外氛围") == 1.0
          and store.get_data("world_foundation", "settled_tags")
          == {"round": 10, "tags": {"坚毅": 2}}
          and store.get_foundation_layer("settled_tags") == "global"
          and len(events1) == 1
          and events1[0].get("actor") == "标签沉底"
          and events1[0].get("target") == "世界"
          and events1[0].get("action") == "沉底结算"
          and events1[0].get("detail") == "坚毅"
          and len(store.get_tags(e1)) == 3
          and len(store.get_tags(e2)) == 2,
          brief({"e1": store.get_tags(e1), "e2": store.get_tags(e2),
                 "foundation": store.get_data("world_foundation", "settled_tags"),
                 "events": events1}))

    # 非结算轮：不写、快照不变
    h.next_round(11)
    before11 = h.snap()
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("TS02 下一轮（第11轮，非 interval）：不写状态、快照不变",
          h.snap() == before11
          and store.get_data("world_foundation", "settled_tags")["round"] == 10
          and len(store.get_events(limit=100)) == 1,
          brief({"snap_equal": h.snap() == before11}))

    # 多次写入：第20轮再沉底，旧权重累计、新标签加入、事件逐笔保留
    store.add_tag(e1, "警觉", source="test")
    store.add_tag(_e3, "警觉", source="test")
    h.next_round(20)
    h.hook("on_round_end", h.ctx, "叙事", [])
    events2 = store.get_events(limit=100)
    check("TS03 多次写入不丢不重：第20轮权重累计(坚毅3/警觉2)、settled_tags 更新、2条事件",
          tag_weight(store.get_tags(e1), "坚毅") == 3.0
          and tag_weight(store.get_tags(e1), "警觉") == 2.0
          and tag_weight(store.get_tags(_e3), "警觉") == 2.0
          and tag_weight(store.get_tags(e1), "孤僻") == 1.0
          and tag_weight(store.get_tags(e1), "场外氛围") == 1.0
          and len(store.get_tags(e1)) == 4
          and store.get_data("world_foundation", "settled_tags")
          == {"round": 20, "tags": {"坚毅": 2, "警觉": 2}}
          and [e.get("detail") for e in events2] == ["坚毅", "坚毅、警觉"],
          brief({"e1": store.get_tags(e1), "e3": store.get_tags(_e3),
                 "foundation": store.get_data("world_foundation", "settled_tags"),
                 "details": [e.get("detail") for e in events2]}))

    # snapshot / restore
    restored = save_load(store)
    check("TS04 snapshot/restore 读回：权重/标签索引/settled_tags/事件完整",
          restored.get_tags(e1) == store.get_tags(e1)
          and restored.get_tags(_e3) == store.get_tags(_e3)
          and sorted(restored.entities_with_tag("坚毅")) == sorted([e1, e2])
          and sorted(restored.entities_with_tag("警觉")) == sorted([e1, _e3])
          and restored.get_data("world_foundation", "settled_tags")
          == {"round": 20, "tags": {"坚毅": 2, "警觉": 2}}
          and restored.get_events(limit=100) == events2,
          brief({"e1": restored.get_tags(e1),
                 "foundation": restored.get_data("world_foundation", "settled_tags"),
                 "events": restored.get_events(limit=100)}))

    h2 = Harness(restored, TagSettling)
    h2.next_round(30)
    h2.hook("on_round_end", h2.ctx, "叙事", [])
    events3 = restored.get_events(limit=100)
    check("TS05 restore 后新实例读回旧状态继续沉底：权重再+1、旧事件保留、标签不重复",
          tag_weight(restored.get_tags(e1), "坚毅") == 4.0
          and tag_weight(restored.get_tags(e1), "警觉") == 3.0
          and tag_weight(restored.get_tags(_e3), "警觉") == 3.0
          and len(restored.get_tags(e1)) == 4
          and restored.get_data("world_foundation", "settled_tags")
          == {"round": 30, "tags": {"坚毅": 2, "警觉": 2}}
          and len(events3) == 3 and events3[:2] == events2
          and [e.get("detail") for e in events3]
          == ["坚毅", "坚毅、警觉", "坚毅、警觉"],
          brief({"e1": restored.get_tags(e1),
                 "foundation": restored.get_data("world_foundation", "settled_tags"),
                 "details": [e.get("detail") for e in events3]}))


def test_tag_settling_disabled_and_failure() -> None:
    print("-- tag_settling：模块关闭 / 钩子失败不半写 --")
    store_d, (e1, e2, _e3) = make_tag_store(10)
    hd = Harness(store_d, TagSettling)
    hd.next_round(10)
    before = hd.snap()
    hd.bus.disable_module("tag_settling")
    hd.hook("on_round_end", hd.ctx, "叙事", [])
    check("TS06 模块关闭：不沉底、不加权、不写地基/事件、无依赖空壳、快照不变",
          hd.snap() == before
          and tag_weight(store_d.get_tags(e1), "坚毅") == 1.0
          and tag_weight(store_d.get_tags(e2), "坚毅") == 1.0
          and store_d.get_data("world_foundation", "settled_tags") is None
          and store_d.get_events(limit=100) == [],
          brief({"snap_equal": hd.snap() == before,
                 "foundation": store_d.get_data("world_foundation", "settled_tags"),
                 "events": store_d.get_events(limit=100)}))
    hd.bus.enable_module("tag_settling")
    hd.hook("on_round_end", hd.ctx, "叙事", [])
    check("TS07 重新启用：读回旧标签状态沉底（权重2.0、地基/事件落盘）",
          tag_weight(store_d.get_tags(e1), "坚毅") == 2.0
          and tag_weight(store_d.get_tags(e2), "坚毅") == 2.0
          and store_d.get_data("world_foundation", "settled_tags")
          == {"round": 10, "tags": {"坚毅": 2}}
          and len(store_d.get_events(limit=100)) == 1,
          brief({"e1": store_d.get_tags(e1),
                 "foundation": store_d.get_data("world_foundation", "settled_tags")}))

    # 失败：reinforce_tag 第一笔即抛异常 → 总线熔断、无半写、快照不变
    store_f, (f1, f2, _f3) = make_tag_store(10)
    hf = Harness(store_f, TagSettling)
    hf.next_round(10)
    before_f = hf.snap()
    original = store_f.reinforce_tag

    def _boom(*_a, **_k):
        raise RuntimeError("injected tag reinforce failure")

    store_f.reinforce_tag = _boom
    try:
        hf.hook("on_round_end", hf.ctx, "叙事", [])
    finally:
        del store_f.reinforce_tag
    health = hf.bus.get_health_report().get("tag_settling", {})
    check("TS08 钩子失败（首笔加权抛错）：总线记不可用、无地基/事件半写、快照不变",
          health.get("available") is False and health.get("fail_count") == 1
          and store_f.get_data("world_foundation", "settled_tags") is None
          and store_f.get_events(limit=100) == []
          and tag_weight(store_f.get_tags(f1), "坚毅") == 1.0
          and tag_weight(store_f.get_tags(f2), "坚毅") == 1.0
          and hf.snap() == before_f,
          brief({"health": health, "snap_equal": hf.snap() == before_f,
                 "foundation": store_f.get_data("world_foundation", "settled_tags"),
                 "events": store_f.get_events(limit=100)}))
    hf.bus.enable_module("tag_settling")
    hf.hook("on_round_end", hf.ctx, "叙事", [])
    health2 = hf.bus.get_health_report().get("tag_settling", {})
    check("TS09 失败后重新启用：熔断复位、读回旧状态恢复沉底（权重2.0、1条事件）",
          health2.get("available") is True and health2.get("fail_count") == 0
          and tag_weight(store_f.get_tags(f1), "坚毅") == 2.0
          and tag_weight(store_f.get_tags(f2), "坚毅") == 2.0
          and store_f.get_data("world_foundation", "settled_tags")
          == {"round": 10, "tags": {"坚毅": 2}}
          and len(store_f.get_events(limit=100)) == 1,
          brief({"health": health2, "e1": store_f.get_tags(f1),
                 "foundation": store_f.get_data("world_foundation", "settled_tags")}))


# ============================================================
# structured_extraction
# ============================================================
def _legal_check(store: StateStore, round_no: int = 1) -> None:
    """本轮规则引擎检定成功（来源合法，供 register_entity 直登）。"""
    try:
        attr_gate.register(store)
    except Exception:
        pass
    attr_gate.note_check(store, "侦查", True, "成功", "test", round_no=round_no)


def test_structured_extraction_state_roundtrip() -> None:
    print("-- structured_extraction：写状态 / 下一轮读回 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, StructuredExtraction)
    h.next_round(1)
    h.hook("on_player_input", h.ctx, "我走到灯塔下，观察守夜人。")
    _legal_check(store, 1)

    r1 = h.execute("gen__register_entity",
                   {"etype": "npc", "name": "灯塔守卫",
                    "brief": "守塔的人", "importance": "关键人物"})
    entity = store.find_entity_by_name("灯塔守卫") or {}
    entries = entity_model.list_entries(store, "npc_1")
    locs = store.get_data("npc_location", "locations", {}) or {}
    events1 = store.get_events(limit=100)
    check("SE01 写状态：register_entity 建 npc + 标签 + identity 条目 + npc_location + 事件",
          r1.get("allowed") is True and r1.get("registered") is True
          and r1.get("status") == "registered"
          and r1.get("entity_id") == "npc_1"
          and entity.get("type") == "npc"
          and entity.get("scene_only") is False
          and entity.get("data", {}).get("core")
          == {"name": "灯塔守卫", "brief": "守塔的人"}
          and "personality_seed" in (entity.get("data") or {})
          and any(t.get("tag") == "关键人物" and t.get("weight") == 1.0
                  for t in store.get_tags("npc_1"))
          and len(entries) == 1 and entries[0].get("kind") == "identity"
          and entries[0].get("content") == "灯塔守卫：守塔的人"
          and locs.get("npc_1")
          == {"npc_id": "npc_1", "status": "unknown",
              "last_known_place": "", "last_updated_round": 1}
          and len(events1) == 1
          and events1[0].get("actor") == "结构化提取"
          and events1[0].get("target") == "灯塔守卫"
          and events1[0].get("action") == "实体登记"
          and events1[0].get("detail")
          == "npc/world（本轮规则引擎检定成功，视为合法发现）",
          brief({"r1": r1, "entity": entity, "entries": entries,
                 "locs": locs, "events": events1}))

    r2 = h.execute("gen__register_content",
                   {"entity_id": "npc_1", "content_type": "message",
                    "content_data": "灯下刻着数字7"})
    r3 = h.execute("gen__note_temp",
                   {"text": "墙上有新鲜划痕", "kind": "异常行为"})
    r4 = h.execute("gen__note_temp",
                   {"text": "地上有湿脚印", "kind": "观察"})
    r5 = h.execute("gen__npc_depart",
                   {"npc_id": "npc_1", "to": "nearby",
                    "place": "码头", "reason": "离开"})
    contents = store.get_data("extraction", "contents", {}) or {}
    temp = store.get_data("extraction", "temp", []) or []
    locs = store.get_data("npc_location", "locations", {}) or {}
    events2 = store.get_events(limit=100)
    check("SE02 写状态：内容档案 cont_1 + 临时记忆 note_1/note_2 + NPC 离场 nearby",
          r2.get("content_id") == "cont_1"
          and contents.get("cont_1") == {
              "content_id": "cont_1", "entity_id": "npc_1",
              "entity_name": "灯塔守卫", "content_type": "message",
              "content_data": "灯下刻着数字7", "discovered_round": 1,
              "status": "active"}
          and r3.get("note_id") == "note_1" and r4.get("note_id") == "note_2"
          and temp == [
              {"id": "note_1", "round": 1, "kind": "异常行为",
               "text": "墙上有新鲜划痕", "refs": 0},
              {"id": "note_2", "round": 1, "kind": "观察",
               "text": "地上有湿脚印", "refs": 0}]
          and store.get_data("extraction", "temp_counter") == 2
          and r5.get("allowed") is True and r5.get("status") == "nearby"
          and locs.get("npc_1") == {
              "npc_id": "npc_1", "status": "nearby",
              "last_known_place": "码头", "last_updated_round": 1}
          and len(events2) == 3
          and events2[1].get("actor") == "内容提取"
          and events2[1].get("target") == "灯塔守卫"
          and events2[1].get("action") == "message"
          and events2[1].get("detail") == "灯下刻着数字7"
          and events2[2].get("actor") == "NPC 位置"
          and events2[2].get("target") == "灯塔守卫"
          and events2[2].get("action") == "位置变化"
          and events2[2].get("detail") == "→ nearby（离开）",
          brief({"r2": r2, "r3": r3, "r4": r4, "r5": r5,
                 "contents": contents, "temp": temp, "locs": locs,
                 "events": events2}))

    # 轮末：读回成功登记结果写地基 + 叙事提及更新最近交流轮
    h.hook("on_round_end", h.ctx, "灯塔守卫转身走向码头。", [
        {"name": "gen__register_entity", "args": {"name": "灯塔守卫"},
         "result": r1},
        {"name": "gen__register_content", "args": {}, "result": r2},
        {"name": "gen__note_temp", "args": {}, "result": r3},
        {"name": "gen__npc_depart", "args": {}, "result": r5},
    ])
    locs2 = store.get_data("npc_location", "locations", {}) or {}
    check("SE03 轮末读回：world_foundation.entity:npc_1(global) + last_interact_round=1",
          store.get_data("world_foundation", "entity:npc_1")
          == {"name": "灯塔守卫", "type": "npc",
              "brief": "守塔的人", "round": 1}
          and store.get_foundation_layer("entity:npc_1") == "global"
          and set(store.list_foundation()) == {"entity:npc_1"}
          and locs2.get("npc_1", {}).get("last_interact_round") == 1
          and store.get_data("extraction", "temp", []) == temp
          and store.get_data("extraction", "contents", {}) == contents
          and len(store.get_events(limit=100)) == 3,
          brief({"foundation": store.list_foundation(),
                 "entity_foundation": store.get_data("world_foundation", "entity:npc_1"),
                 "locs": locs2}))

    # 下一轮读回：on_player_input 从 state 注入【提取档案】；只读工具读回旧记录
    h.drain()
    h.next_round(2)
    h.asm.items.clear()
    h.hook("on_player_input", h.ctx, "我前往码头，寻找灯塔守卫。")
    cons2 = h.drain()
    state_items = [i for i in h.asm.items if i["layer"] == "state"]
    check("SE04 下一轮读回：on_player_input 注入【提取档案】（内容 + 临时记忆）",
          len(state_items) == 1
          and state_items[0]["source"] == "structured_extraction"
          and state_items[0]["priority"] == 3
          and state_items[0]["content"]
          == "【提取档案】\n- 灯塔守卫·message：灯下刻着数字7\n"
             "临时记忆: 墙上有新鲜划痕；地上有湿脚印"
          and any(c.get("kind") == "hidden" and c.get("priority") == 4
                  and c.get("content", "").startswith("【提取协议】")
                  for c in cons2)
          and any(c.get("kind") == "hidden" and c.get("priority") == 3
                  and "玩家正在移动" in c.get("content", "")
                  for c in cons2),
          brief({"asm": state_items, "constraints": cons2}))

    q_content = h.execute("gen__query_content", {"entity_id": "npc_1"})
    q_loc = h.execute("gen__query_npc_location", {"npc_id": "npc_1"})
    check("SE05 只读工具读回：query_content/query_npc_location 命中旧 state",
          q_content.get("count") == 1
          and q_content.get("contents") == [{
              "content_id": "cont_1", "entity_id": "npc_1",
              "entity_name": "灯塔守卫", "content_type": "message",
              "content_data": "灯下刻着数字7", "discovered_round": 1}]
          and q_loc == {"npc_id": "npc_1", "status": "nearby",
                        "last_known_place": "码头", "last_updated_round": 1,
                        "last_interact_round": 1, "name": "灯塔守卫"},
          brief({"content": q_content, "loc": q_loc}))

    # 下一轮继续写：ID 续号、旧记录保留不重复
    c2 = h.execute("gen__register_content",
                   {"entity_id": "npc_1", "content_type": "address",
                    "content_data": "钟楼在街角"})
    n3 = h.execute("gen__note_temp", {"text": "码头有灯", "kind": "观察"})
    h.hook("on_round_end", h.ctx, "灯塔守卫回头看了一眼。", [
        {"name": "gen__register_entity", "args": {}, "result": r1},
    ])
    contents2 = store.get_data("extraction", "contents", {}) or {}
    temp2 = store.get_data("extraction", "temp", []) or []
    events3 = store.get_events(limit=100)
    check("SE06 多次写入不丢不重：cont_2/note_3 续号、旧条目保留、轮末更新地基轮次",
          c2.get("content_id") == "cont_2" and n3.get("note_id") == "note_3"
          and list(contents2) == ["cont_1", "cont_2"]
          and contents2.get("cont_1") == contents.get("cont_1")
          and contents2.get("cont_2") == {
              "content_id": "cont_2", "entity_id": "npc_1",
              "entity_name": "灯塔守卫", "content_type": "address",
              "content_data": "钟楼在街角", "discovered_round": 2,
              "status": "active"}
          and [t.get("id") for t in temp2] == ["note_1", "note_2", "note_3"]
          and store.get_data("extraction", "temp_counter") == 3
          and len(events3) == 4 and events3[:3] == events2
          and store.get_data("world_foundation", "entity:npc_1")
          == {"name": "灯塔守卫", "type": "npc",
              "brief": "守塔的人", "round": 2}
          and (store.get_data("npc_location", "locations", {}) or {})
          .get("npc_1", {}).get("last_interact_round") == 2,
          brief({"c2": c2, "n3": n3, "contents": contents2, "temp": temp2,
                 "events": events3,
                 "foundation": store.get_data("world_foundation", "entity:npc_1")}))

    # snapshot / restore
    restored = save_load(store)
    check("SE07 snapshot/restore 读回：实体/标签/条目/位置/临时记忆/内容/地基/事件/类型完整",
          restored.get_entity("npc_1") == store.get_entity("npc_1")
          and restored.get_tags("npc_1") == store.get_tags("npc_1")
          and entity_model.list_entries(restored, "npc_1") == entries
          and restored.get_data("npc_location", "locations")
          == store.get_data("npc_location", "locations")
          and restored.get_data("extraction", "temp") == temp2
          and restored.get_data("extraction", "temp_counter") == 3
          and restored.get_data("extraction", "contents") == contents2
          and restored.get_data("world_foundation", "entity:npc_1")
          == {"name": "灯塔守卫", "type": "npc",
              "brief": "守塔的人", "round": 2}
          and restored.get_events(limit=100) == events3
          and {"extraction", "npc_location", "entity_entry"}
          <= set(restored.list_types()),
          brief({"types": sorted(restored.list_types()),
                 "temp": restored.get_data("extraction", "temp"),
                 "contents": restored.get_data("extraction", "contents")}))

    h2 = Harness(restored, StructuredExtraction)
    h2.next_round(3)
    h2.asm.items.clear()
    h2.hook("on_player_input", h2.ctx, "我走到码头，观察守夜人。")
    state_items2 = [i for i in h2.asm.items if i["layer"] == "state"]
    q_content2 = h2.execute("gen__query_content", {"entity_id": "npc_1"})
    q_loc2 = h2.execute("gen__query_npc_location", {"npc_id": "npc_1"})
    check("SE08 restore 后新实例读回：注入恢复后的档案 + 只读查询读回旧 2 条内容",
          len(state_items2) == 1
          and state_items2[0]["content"]
          == "【提取档案】\n- 灯塔守卫·message：灯下刻着数字7\n"
             "- 灯塔守卫·address：钟楼在街角\n"
             "临时记忆: 墙上有新鲜划痕；地上有湿脚印；码头有灯"
          and q_content2.get("count") == 2
          and [c.get("content_id") for c in q_content2.get("contents", [])]
          == ["cont_1", "cont_2"]
          and q_loc2.get("status") == "nearby"
          and q_loc2.get("last_known_place") == "码头"
          and q_loc2.get("last_interact_round") == 2,
          brief({"asm": state_items2, "content": q_content2, "loc": q_loc2}))

    c3 = h2.execute("gen__register_content",
                    {"entity_id": "npc_1", "content_type": "name",
                     "content_data": "灯塔守卫叫老周"})
    n4 = h2.execute("gen__note_temp", {"text": "恢复后的便签", "kind": "观察"})
    h2.hook("on_round_end", h2.ctx, "灯塔守卫回来了。", [])
    contents3 = restored.get_data("extraction", "contents", {}) or {}
    temp3 = restored.get_data("extraction", "temp", []) or []
    events4 = restored.get_events(limit=100)
    check("SE09 restore 后继续写：cont_3/note_4 续号、旧记录保留、最近交流轮更新为3",
          c3.get("content_id") == "cont_3" and n4.get("note_id") == "note_4"
          and list(contents3) == ["cont_1", "cont_2", "cont_3"]
          and contents3.get("cont_1") == contents.get("cont_1")
          and contents3.get("cont_2") == contents2.get("cont_2")
          and [t.get("id") for t in temp3]
          == ["note_1", "note_2", "note_3", "note_4"]
          and restored.get_data("extraction", "temp_counter") == 4
          and len(events4) == 5 and events4[:4] == events3
          and restored.get_data("world_foundation", "entity:npc_1")
          == {"name": "灯塔守卫", "type": "npc",
              "brief": "守塔的人", "round": 2}
          and (restored.get_data("npc_location", "locations", {}) or {})
          .get("npc_1", {}).get("last_interact_round") == 3,
          brief({"c3": c3, "n4": n4, "contents": contents3, "temp": temp3,
                 "events": events4}))


def test_structured_extraction_pending_roundtrip() -> None:
    print("-- structured_extraction：待确认实体跨轮引用 / 转正读回 --")
    store = StateStore()
    h = Harness(store, StructuredExtraction)
    h.next_round(1)
    h.hook("on_player_input", h.ctx, "我提到守夜人。")
    p = h.execute("gen__register_entity",
                  {"etype": "npc", "name": "守夜人", "brief": "夜里出现的人"})
    temp = store.get_data("extraction", "temp", []) or []
    check("SE10 无来源依据：写待确认 temp_1（不建实体/不写地基/不写事件）",
          p.get("allowed") is True and p.get("registered") is False
          and p.get("status") == "pending"
          and p.get("entity_id") == "temp_1"
          and p.get("reason") == "玩家凭空声明，暂无游戏内依据（待确认）"
          and temp == [{"id": "temp_1", "round": 1,
                        "kind": "pending_entity", "name": "守夜人",
                        "etype": "npc", "brief": "夜里出现的人",
                        "status": "pending", "refs": 0}]
          and store.find_entity_by_name("守夜人") is None
          and store.list_foundation() == {}
          and store.get_events(limit=100) == [],
          brief({"p": p, "temp": temp,
                 "foundation": store.list_foundation(),
                 "events": store.get_events(limit=100)}))

    h.hook("on_round_end", h.ctx, "守夜人站在门口。", [
        {"name": "gen__register_entity", "args": {}, "result": p}])
    temp1 = store.get_data("extraction", "temp", []) or []
    check("SE11 下一轮读回：KP 叙事提及1次 → refs=1、仍待确认、不转正",
          len(temp1) == 1 and temp1[0].get("refs") == 1
          and temp1[0].get("status") == "pending"
          and store.find_entity_by_name("守夜人") is None,
          brief({"temp": temp1, "entity": store.find_entity_by_name("守夜人")}))

    h.next_round(2)
    h.hook("on_player_input", h.ctx, "我继续等待守夜人。")
    h.hook("on_round_end", h.ctx, "守夜人又出现了。", [])
    upgraded = store.find_entity_by_name("守夜人") or {}
    locs = store.get_data("npc_location", "locations", {}) or {}
    events = store.get_events(limit=100)
    check("SE12 第2轮提及达阈值：temp 清空、建实体+待确认转正标签+事件+位置账本",
          store.get_data("extraction", "temp", []) == []
          and upgraded.get("id") == "npc_1"
          and upgraded.get("type") == "npc"
          and upgraded.get("data", {}).get("core")
          == {"name": "守夜人", "brief": "夜里出现的人"}
          and any(t.get("tag") == "待确认转正" and t.get("weight") == 1.0
                  for t in store.get_tags("npc_1"))
          and len(events) == 1
          and events[0].get("actor") == "结构化提取"
          and events[0].get("target") == "守夜人"
          and events[0].get("action") == "待确认转正"
          and events[0].get("detail") == "temp_1 → npc_1"
          and locs.get("npc_1", {}).get("status") == "unknown"
          and locs.get("npc_1", {}).get("last_updated_round") == 2
          and locs.get("npc_1", {}).get("last_interact_round") == 2,
          brief({"temp": store.get_data("extraction", "temp"),
                 "entity": upgraded, "tags": store.get_tags("npc_1"),
                 "locs": locs, "events": events}))


def test_structured_extraction_multi_disabled_failure() -> None:
    print("-- structured_extraction：同实体确认 / 上限 / 拒绝 / 关闭 / 建局禁用 --")
    # 同实体确认：不新建实体、不重复 identity、不追加登记事件
    store = StateStore()
    h = Harness(store, StructuredExtraction)
    h.next_round(1)
    h.hook("on_player_input", h.ctx, "我走到灯塔下，观察守夜人。")
    _legal_check(store, 1)
    r1 = h.execute("gen__register_entity",
                   {"etype": "npc", "name": "灯塔守卫", "brief": "守塔的人"})
    h.drain()
    r2 = h.execute("gen__register_entity",
                   {"etype": "npc", "name": "灯塔守卫", "brief": "守塔的人"})
    r3 = h.execute("gen__register_entity",
                   {"etype": "npc", "name": "灯塔守卫", "brief": "守塔的人"})
    named = [e for e in store.list_entities(only_world=False)
             if e.get("data", {}).get("core", {}).get("name") == "灯塔守卫"]
    check("SE13 同实体重复确认：confirmed_existing、只1个实体/1条 identity/1条登记事件/1个标签",
          r1.get("status") == "registered"
          and r2.get("status") == "confirmed_existing"
          and r3.get("status") == "confirmed_existing"
          and r2.get("entity_id") == "npc_1" and r3.get("entity_id") == "npc_1"
          and len(named) == 1
          and len(entity_model.list_entries(store, "npc_1")) == 1
          and len(store.get_events(limit=100)) == 1
          and len(store.get_tags("npc_1")) == 0,
          brief({"r1": r1, "r2": r2, "r3": r3,
                 "entities": named,
                 "entries": entity_model.list_entries(store, "npc_1"),
                 "events": store.get_events(limit=100)}))

    before_limit = h.snap()
    r4 = h.execute("gen__register_entity",
                   {"etype": "npc", "name": "新实体", "brief": "第4次"})
    check("SE14 单轮实体上限3：第4次拒绝原文 + 不半写（快照不变）",
          r4 == {"allowed": False, "registered": False, "status": "rejected",
                 "reason": "本轮提取已达上限（3）。"}
          and h.snap() == before_limit,
          brief({"r4": r4, "snap_equal": h.snap() == before_limit}))

    # 拒绝路径：空名/未注册实体/空内容/空便签/未注册 NPC 离场 → 原文拒绝、不半写
    store_f = StateStore()
    store_f.set_round(1)
    store_f.create_entity("npc", {"core": {"name": "灯塔守卫"}}, source="test")
    hf = Harness(store_f, StructuredExtraction)
    hf.next_round(1)
    hf.hook("on_player_input", hf.ctx, "我观察四周")
    before_f = hf.snap()
    bad_name = hf.execute("gen__register_entity", {"etype": "npc", "name": "   "})
    bad_content = hf.execute("gen__register_content",
                             {"entity_id": "npc_999", "content_type": "message",
                              "content_data": "x"})
    bad_content_data = hf.execute("gen__register_content",
                                  {"entity_id": "npc_1", "content_type": "message",
                                   "content_data": "   "})
    bad_note = hf.execute("gen__note_temp", {"text": "   "})
    bad_depart = hf.execute("gen__npc_depart", {"npc_id": "npc_999"})
    check("SE15 拒绝路径原文：空名/未注册内容实体/空内容/空便签/未注册离场，均不半写",
          bad_name == {"allowed": False, "registered": False,
                       "status": "rejected", "reason": "实体名不能为空。"}
          and bad_content.get("reason")
          == "引用冲突：实体 npc_999 未注册，内容必须挂在已登记实体上"
             "（实体由后台自动登记，或用实体白名单中的 ID）。"
          and bad_content_data.get("reason") == "content_data 不能为空。"
          and bad_note == {"allowed": False, "status": "rejected",
                           "reason": "内容不能为空。"}
          and bad_depart == {"allowed": False,
                             "error": "npc_id/name 未命中已登记的世界级 NPC。"}
          and hf.snap() == before_f,
          brief({"bad_name": bad_name, "bad_content": bad_content,
                 "bad_content_data": bad_content_data, "bad_note": bad_note,
                 "bad_depart": bad_depart,
                 "snap_equal": hf.snap() == before_f}))

    # 模块关闭：不注入/不写、工具回原文；重新启用读回旧状态续号
    store_d = StateStore()
    hd = Harness(store_d, StructuredExtraction)
    hd.next_round(1)
    hd.hook("on_player_input", hd.ctx, "我走到灯塔下，观察守夜人。")
    _legal_check(store_d, 1)
    r_first = hd.execute("gen__register_entity",
                         {"etype": "npc", "name": "灯塔守卫", "brief": "守塔的人"})
    hd.execute("gen__register_content",
               {"entity_id": "npc_1", "content_type": "message",
                "content_data": "灯下刻着数字7"})
    hd.execute("gen__note_temp", {"text": "墙上有新鲜划痕", "kind": "异常行为"})
    hd.hook("on_round_end", hd.ctx, "灯塔守卫转身离开。", [
        {"name": "gen__register_entity", "args": {}, "result": r_first}])
    hd.drain()
    before_d = hd.snap()
    hd.bus.disable_module("structured_extraction")
    hd.asm.items.clear()
    hd.hook("on_player_input", hd.ctx, "我走到码头，观察四周")
    hd.hook("on_round_end", hd.ctx, "灯塔守卫转身离开。", [
        {"name": "gen__register_entity", "args": {}, "result": r_first}])
    cons_d = hd.drain()
    blocked = hd.execute("gen__note_temp", {"text": "关闭中"})
    check("SE16 模块关闭：不注入/不写、工具回不可用原文、快照不变（旧状态保留）",
          hd.asm.items == [] and cons_d == [] and blocked == UNAVAILABLE
          and hd.snap() == before_d
          and len(store_d.get_data("extraction", "temp") or []) == 1
          and len(store_d.get_data("extraction", "contents") or {}) == 1,
          brief({"asm": hd.asm.items, "constraints": cons_d, "blocked": blocked,
                 "snap_equal": hd.snap() == before_d}))

    hd.bus.enable_module("structured_extraction")
    hd.next_round(2)
    hd.hook("on_player_input", hd.ctx, "我看看四周")
    re_note = hd.execute("gen__note_temp", {"text": "恢复后便签", "kind": "观察"})
    temp_d = store_d.get_data("extraction", "temp", []) or []
    check("SE17 重新启用：读回旧 temp_counter 续号 note_2、旧便签保留",
          re_note.get("allowed") is True and re_note.get("note_id") == "note_2"
          and [t.get("id") for t in temp_d] == ["note_1", "note_2"]
          and store_d.get_data("extraction", "temp_counter") == 2,
          brief({"re": re_note, "temp": temp_d}))

    # 建局即禁用：on_register 跳过 → 不注册 extraction/npc_location、不注册工具
    store_e = StateStore()
    he = Harness(store_e, StructuredExtraction, register=False)
    he.bus.disable_module("structured_extraction")
    he.next_round(1)
    he.bus.run_hook("structured_extraction", "on_register", he.ctx)
    types_e = set(store_e.list_types())
    check("SE18 建局即禁用：不注册 extraction/npc_location 类型、不注册工具、不产生状态",
          "extraction" not in types_e and "npc_location" not in types_e
          and he.gateway.list_tools() == []
          and store_e.get_data("extraction", "temp") is None
          and store_e.get_data("npc_location", "locations") is None,
          brief({"types": sorted(types_e), "tools": he.gateway.list_tools()}))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("核心22 状态往返-A3（world_foundation_slice / tag_settling / structured_extraction）：")
    test_world_foundation_slice_state_roundtrip()
    test_world_foundation_slice_query_readback()
    test_world_foundation_slice_disabled()
    test_tag_settling_state_roundtrip()
    test_tag_settling_disabled_and_failure()
    test_structured_extraction_state_roundtrip()
    test_structured_extraction_pending_roundtrip()
    test_structured_extraction_multi_disabled_failure()
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（全程内存）",
          _TREE_BEFORE is not None and after == _TREE_BEFORE,
          brief({"before": _TREE_BEFORE, "after": after}))
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
