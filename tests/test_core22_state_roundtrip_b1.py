# -*- coding: utf-8 -*-
"""核心22 状态往返-B1：check_trigger / chaos_seed / undercurrent / major_event
===============================================================================


覆盖（每个模块）
----------------
- 写状态 → 下一轮 / 再次读回（模块自己或既定消费者经 ctx.state 读回，不是只读旁路）；
- StateStore.snapshot → JSON 序列化 → 新 StateStore.restore → 再读回 / 继续写；
- 多次写入不丢不重（连续轮次 / 同键覆盖不新增 / 重复写不重复）；
- 模块关闭（总线禁用后钩子不写、工具门禁回原文、不重新启用前无新状态）与
  可验证的失败路径（拒绝/首笔异常不半写、状态快照不变）。

本轮只新增测试，不改产品/提示词/默认；发现真实缺陷只记录失败原文，不顺手修。

运行：``python -X utf8 -B tests/test_core22_state_roundtrip_b1.py``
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
from coc.check_trigger import CheckTrigger  # noqa: E402
from coc.chaos_seed import ChaosSeed  # noqa: E402
from coc.undercurrent import Undercurrent  # noqa: E402
from coc.major_event import MajorEvent  # noqa: E402
import coc.chaos_seed as chaos_seed_mod  # noqa: E402
import coc.undercurrent as undercurrent_mod  # noqa: E402
import coc.major_event as major_event_mod  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SID = "s-core22-roundtrip-b1"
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


def keys_of(store: StateStore, type_name: str) -> list[str]:
    table = (store.snapshot().get("typed_data", {}) or {}).get(type_name) or {}
    return sorted(table.keys())


# ============================================================
# check_trigger
# ============================================================
def test_check_trigger_state_roundtrip() -> None:
    print("-- check_trigger：写状态 / 下一轮读回 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, CheckTrigger)
    h.next_round(1)

    h.hook("on_player_input", h.ctx, "我观察四周")
    h.hook("on_round_end", h.ctx, "叙事", [])
    events1 = store.get_events(limit=100)
    cons1 = h.drain()
    check("CT01 写状态：候选命中→check_meta 计数=1/候选=[侦查]、事件1条、注入 p4 候选",
          store.get_data("check_meta", "rounds_since_check") == 1
          and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
          and "check_meta" in store.list_types()
          and len(events1) == 1
          and events1[0].get("round") == 1
          and events1[0].get("actor") == "检定触发"
          and events1[0].get("target") == "控制层"
          and events1[0].get("action") == "检定候选提示"
          and events1[0].get("detail") == "候选技能: 侦查"
          and cons1 == [{
              "source": "check_trigger", "priority": 4, "kind": "hidden",
              "content": "【检定候选】上一轮玩家行为命中关键词，可能涉及：侦查。是否检定由你决定。",
              "session_id": SID}],
          brief({"meta": {"rounds": store.get_data("check_meta", "rounds_since_check"),
                          "cands": store.get_data("check_meta", "candidates_last_round")},
                 "events": events1, "cons": cons1}))

    # 下一轮：模块轮首/轮末从 state 读回计数，候选换新不覆盖历史事件
    h.next_round(2)
    h.hook("on_player_input", h.ctx, "我倾听四周")
    h.hook("on_round_end", h.ctx, "叙事", [])
    events2 = store.get_events(limit=100)
    cons2 = h.drain()
    check("CT02 下一轮读回旧计数=1→写2、候选=[聆听]、事件追加不丢、注入 p4 新候选",
          store.get_data("check_meta", "rounds_since_check") == 2
          and store.get_data("check_meta", "candidates_last_round") == ["聆听"]
          and len(events2) == 2 and events2[0] == events1[0]
          and events2[1].get("detail") == "候选技能: 聆听"
          and len(cons2) == 1
          and "可能涉及：聆听。" in cons2[0].get("content", ""),
          brief({"events": events2, "cons": cons2}))

    # 有检定工具调用：计数归零；候选继续更新
    h.next_round(3)
    h.hook("on_player_input", h.ctx, "我回忆一下")
    h.hook("on_round_end", h.ctx, "叙事",
           [{"name": "coc__check", "args": {}, "result": {}}])
    events3 = store.get_events(limit=100)
    cons3 = h.drain()
    check("CT03 多次写入不丢不重：第3轮有 coc__check→计数归0、候选=[灵感]、事件恰3条",
          store.get_data("check_meta", "rounds_since_check") == 0
          and store.get_data("check_meta", "candidates_last_round") == ["灵感"]
          and len(events3) == 3 and events3[:2] == events2
          and events3[2].get("detail") == "候选技能: 灵感"
          and len(cons3) == 1
          and "可能涉及：灵感。" in cons3[0].get("content", "")
          and keys_of(store, "check_meta")
          == ["candidates_last_round", "rounds_since_check"],
          brief({"meta": {"rounds": store.get_data("check_meta", "rounds_since_check"),
                          "cands": store.get_data("check_meta", "candidates_last_round")},
                 "events": events3, "meta_keys": keys_of(store, "check_meta")}))

    # 主动要求掷骰（第 2' 层）：p2 即时指令 + 轮末事件；候选清空
    h.next_round(4)
    h.hook("on_player_input", h.ctx, "帮我掷骰")
    cons4 = h.drain()
    h.hook("on_round_end", h.ctx, "叙事", [])
    events4 = store.get_events(limit=100)
    roll_text = ("【检定触发】玩家已明确要求掷骰（表述命中：掷骰）。"
                 "请照常响应：把骰子交给玩家——正文写完后另起一行，"
                 "用 OOC 通道写 //骰子给你（幕后自行判定才用 coc__check），"
                 "具体技能按玩家行动判断；若玩家语义实为询问或反问，按 KP 临场判断。")
    check("CT04 主动掷骰分支：p2 指令即时入池、轮末计数=1/候选=[]、事件记「命中表述: 掷骰」",
          cons4 == [{"source": "check_trigger", "priority": 2, "kind": "hidden",
                     "content": roll_text, "session_id": SID}]
          and store.get_data("check_meta", "rounds_since_check") == 1
          and store.get_data("check_meta", "candidates_last_round") == []
          and len(events4) == 4 and events4[:3] == events3
          and events4[3].get("actor") == "检定触发"
          and events4[3].get("target") == "控制层"
          and events4[3].get("action") == "主动检定要求识别"
          and events4[3].get("detail") == "命中表述: 掷骰",
          brief({"cons": cons4, "events": events4,
                 "meta": {"rounds": store.get_data("check_meta", "rounds_since_check"),
                          "cands": store.get_data("check_meta", "candidates_last_round")}}))

    # snapshot / restore
    restored = save_load(store)
    check("CT05 snapshot/restore 读回：check_meta 两键/事件/类型完整",
          restored.get_data("check_meta", "rounds_since_check") == 1
          and restored.get_data("check_meta", "candidates_last_round") == []
          and restored.get_events(limit=100) == events4
          and "check_meta" in restored.list_types(),
          brief({"meta": {"rounds": restored.get_data("check_meta", "rounds_since_check"),
                          "cands": restored.get_data("check_meta", "candidates_last_round")},
                 "types": sorted(restored.list_types())}))

    # restore 后新实例读回旧计数继续写
    h2 = Harness(restored, CheckTrigger)
    h2.next_round(5)
    h2.hook("on_player_input", h2.ctx, "我环顾四周")
    h2.hook("on_round_end", h2.ctx, "叙事", [])
    events5 = restored.get_events(limit=100)
    cons5 = h2.drain()
    check("CT06 restore 后新实例读回旧计数=1→写2、候选=[侦查]、旧4事件保留+追加",
          restored.get_data("check_meta", "rounds_since_check") == 2
          and restored.get_data("check_meta", "candidates_last_round") == ["侦查"]
          and len(events5) == 5 and events5[:4] == events4
          and events5[4].get("detail") == "候选技能: 侦查"
          and len(cons5) == 1
          and "可能涉及：侦查。" in cons5[0].get("content", ""),
          brief({"meta": {"rounds": restored.get_data("check_meta", "rounds_since_check"),
                          "cands": restored.get_data("check_meta", "candidates_last_round")},
                 "cons": cons5}))


def test_check_trigger_disabled_and_failure() -> None:
    print("-- check_trigger：模块关闭 / 首笔失败不半写 --")
    store = StateStore()
    h = Harness(store, CheckTrigger)
    h.next_round(1)
    h.hook("on_player_input", h.ctx, "我观察四周")
    h.hook("on_round_end", h.ctx, "叙事", [])
    h.drain()
    h.next_round(2)
    before = h.snap()
    h.bus.disable_module("check_trigger")
    h.hook("on_player_input", h.ctx, "我倾听四周")
    h.hook("on_round_end", h.ctx, "叙事", [])
    cons_d = h.drain()
    check("CT07 模块关闭：钩子不写、不注入、状态快照不变（旧计数/候选保留）",
          h.snap() == before and cons_d == []
          and store.get_data("check_meta", "rounds_since_check") == 1
          and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
          and len(store.get_events(limit=100)) == 1,
          brief({"cons": cons_d, "snap_equal": h.snap() == before,
                 "meta": {"rounds": store.get_data("check_meta", "rounds_since_check"),
                          "cands": store.get_data("check_meta", "candidates_last_round")}}))
    h.bus.enable_module("check_trigger")
    h.hook("on_player_input", h.ctx, "我观察四周")
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("CT08 重新启用：读回旧计数=1→写2，事件追加第2条",
          store.get_data("check_meta", "rounds_since_check") == 2
          and store.get_data("check_meta", "candidates_last_round") == ["侦查"]
          and len(store.get_events(limit=100)) == 2,
          brief({"meta": {"rounds": store.get_data("check_meta", "rounds_since_check"),
                          "cands": store.get_data("check_meta", "candidates_last_round")},
                 "events": store.get_events(limit=100)}))

    # 建局即禁用：on_register 跳过 → 不注册 check_meta 类型、不产生状态
    store_e = StateStore()
    he = Harness(store_e, CheckTrigger, register=False)
    he.bus.disable_module("check_trigger")
    he.next_round(1)
    he.bus.run_hook("check_trigger", "on_register", he.ctx)
    check("CT09 建局即禁用：不注册 check_meta 类型、不产生状态（无依赖空壳）",
          "check_meta" not in store_e.list_types()
          and store_e.get_data("check_meta", "rounds_since_check") is None
          and keys_of(store_e, "check_meta") == [],
          brief({"types": sorted(store_e.list_types()),
                 "meta_keys": keys_of(store_e, "check_meta")}))

    # 失败：首笔 set_data 抛错 → 总线记不可用、无半写、快照不变
    store_f = StateStore()
    hf = Harness(store_f, CheckTrigger)
    hf.next_round(1)
    hf.hook("on_player_input", hf.ctx, "我观察四周")
    before_f = hf.snap()

    def _boom(*_a, **_k):
        raise RuntimeError("injected check_meta write failure")

    store_f.set_data = _boom
    try:
        hf.hook("on_round_end", hf.ctx, "叙事", [])
    finally:
        del store_f.set_data
    health = hf.bus.get_health_report().get("check_trigger", {})
    check("CT10 钩子失败（首笔抛错）：总线记不可用、无半写、快照不变",
          health.get("available") is False and health.get("fail_count") == 1
          and hf.snap() == before_f
          and store_f.get_data("check_meta", "rounds_since_check") is None
          and store_f.get_data("check_meta", "candidates_last_round") is None
          and store_f.get_events(limit=100) == [],
          brief({"health": health, "snap_equal": hf.snap() == before_f,
                 "events": store_f.get_events(limit=100)}))
    hf.bus.enable_module("check_trigger")
    hf.hook("on_round_end", hf.ctx, "叙事", [])
    check("CT11 失败后重新启用：熔断复位、同轮候选恢复写入（计数1、事件1）",
          store_f.get_data("check_meta", "rounds_since_check") == 1
          and store_f.get_data("check_meta", "candidates_last_round") == ["侦查"]
          and len(store_f.get_events(limit=100)) == 1,
          brief({"meta": {"rounds": store_f.get_data("check_meta", "rounds_since_check"),
                          "cands": store_f.get_data("check_meta", "candidates_last_round")},
                 "events": store_f.get_events(limit=100)}))


# ============================================================
# chaos_seed
# ============================================================
def test_chaos_seed_state_roundtrip() -> None:
    print("-- chaos_seed：落种 / 下一轮读回 / snapshot-restore --")
    store = StateStore()
    store.set_data("world_foundation", "module_config", {"tone": "诡异"},
                   source="test")
    h = Harness(store, ChaosSeed)
    h.next_round(1)
    original_randint = chaos_seed_mod.random.randint
    chaos_seed_mod.random.randint = lambda a, b: a
    try:
        h.hook("on_new_session", h.ctx, {})
    finally:
        chaos_seed_mod.random.randint = original_randint
    cons1 = h.drain()
    cur1 = store.get_data("chaos", "current")
    check("CS01 新局落种：诡异基调→range[8000,9999]、seed=8000、倾向偏恐怖，写入 chaos.current",
          cur1 == {"seed": 8000, "tendency": "偏恐怖",
                   "deviated": False, "range": [8000, 9999]}
          and "chaos" in store.list_types()
          and cons1 == [{
              "source": "chaos_seed", "priority": 2, "kind": "hidden",
              "content": "本局混沌种子已落定：8000（基调「诡异」范围内掷出）。整体事件倾向：偏恐怖。",
              "session_id": SID}],
          brief({"current": cur1, "cons": cons1}))

    # 下一轮读回：未偏离 → 保留 seed/range，只更新 deviated，注入倾向 p4
    h.next_round(2)
    original_random = chaos_seed_mod.random.random
    chaos_seed_mod.random.random = lambda: 0.5
    try:
        h.hook("on_player_input", h.ctx, "我看看四周")
    finally:
        chaos_seed_mod.random.random = original_random
    cons2 = h.drain()
    cur2 = store.get_data("chaos", "current")
    check("CS02 下一轮读回：未偏离保留 seed=8000/range/倾向，deviated=False，注入倾向 p4",
          cur2 == {"seed": 8000, "tendency": "偏恐怖",
                   "deviated": False, "range": [8000, 9999]}
          and cons2 == [{
              "source": "chaos_seed", "priority": 4, "kind": "hidden",
              "content": "【混沌种子】本轮按倾向演绎：偏恐怖。",
              "session_id": SID}],
          brief({"current": cur2, "cons": cons2}))

    # 偏离：读回旧 current 并只改 deviated；压力缺省 0 → 注入预兆不足要求
    h.next_round(3)
    chaos_seed_mod.random.random = lambda: 0.0
    try:
        h.hook("on_player_input", h.ctx, "我观察四周")
    finally:
        chaos_seed_mod.random.random = original_random
    cons3 = h.drain()
    cur3 = store.get_data("chaos", "current")
    check("CS03 偏离分支：deviated=True 且 seed/range/倾向不丢，注入 p2 预兆不足提示",
          cur3 == {"seed": 8000, "tendency": "偏恐怖",
                   "deviated": True, "range": [8000, 9999]}
          and cons3 == [{
              "source": "chaos_seed", "priority": 2, "kind": "hidden",
              "content": ("【混沌种子】本轮命中偏离概率（1%级）：允许事件偏离倾向「偏恐怖」。"
                          "偏离前必须有暗流预兆（环境异样/人物失态）。"
                          "当前暗流压力 0：预兆不足，偏离必须从极轻微的异样开始。"),
              "session_id": SID}]
          and keys_of(store, "chaos") == ["current"],
          brief({"current": cur3, "cons": cons3, "keys": keys_of(store, "chaos")}))

    # snapshot / restore
    restored = save_load(store)
    check("CS04 snapshot/restore 读回：chaos.current/类型完整（seed=8000/deviated=True）",
          restored.get_data("chaos", "current") == cur3
          and "chaos" in restored.list_types(),
          brief({"current": restored.get_data("chaos", "current"),
                 "types": sorted(restored.list_types())}))

    # restore 后新实例读回旧 seed 继续写（下一轮未偏离 → 只改 deviated）
    h2 = Harness(restored, ChaosSeed)
    h2.next_round(4)
    chaos_seed_mod.random.random = lambda: 0.5
    try:
        h2.hook("on_player_input", h2.ctx, "恢复后继续")
    finally:
        chaos_seed_mod.random.random = original_random
    cons4 = h2.drain()
    cur4 = restored.get_data("chaos", "current")
    check("CS05 restore 后新实例读回旧 seed=8000/倾向：deviated 回落 False，注入 p4 倾向",
          cur4 == {"seed": 8000, "tendency": "偏恐怖",
                   "deviated": False, "range": [8000, 9999]}
          and len(cons4) == 1
          and cons4[0].get("content") == "【混沌种子】本轮按倾向演绎：偏恐怖。",
          brief({"current": cur4, "cons": cons4}))

    # 多次写入：重复 on_new_session 同键覆盖、不新增 key；新基调切换范围
    restored.set_data("world_foundation", "module_config", {"tone": "轻松"},
                      source="test")
    original_randint = chaos_seed_mod.random.randint
    chaos_seed_mod.random.randint = lambda a, b: a
    try:
        h2.hook("on_new_session", h2.ctx, {})
    finally:
        chaos_seed_mod.random.randint = original_randint
    cons5 = h2.drain()
    cur5 = restored.get_data("chaos", "current")
    check("CS06 重复 on_new_session：同键覆盖不新增（轻松基调→seed=0/range[0,2000]/偏日常）",
          cur5 == {"seed": 0, "tendency": "偏日常",
                   "deviated": False, "range": [0, 2000]}
          and keys_of(restored, "chaos") == ["current"]
          and len(cons5) == 1
          and cons5[0].get("content")
          == "本局混沌种子已落定：0（基调「轻松」范围内掷出）。整体事件倾向：偏日常。",
          brief({"current": cur5, "keys": keys_of(restored, "chaos"),
                 "cons": cons5}))


def test_chaos_seed_disabled_and_failure() -> None:
    print("-- chaos_seed：模块关闭 / 软依赖缺失退化 / 失败不半写 --")
    store = StateStore()
    store.set_data("world_foundation", "module_config", {"tone": "常规"},
                   source="test")
    h = Harness(store, ChaosSeed)
    h.next_round(1)
    before = h.snap()
    h.bus.disable_module("chaos_seed")
    h.hook("on_new_session", h.ctx, {})
    h.hook("on_player_input", h.ctx, "我看看四周")
    cons_d = h.drain()
    check("CS07 模块关闭：on_new_session/on_player_input 不写不注入、状态不变",
          h.snap() == before and cons_d == []
          and store.get_data("chaos", "current") is None,
          brief({"current": store.get_data("chaos", "current"),
                 "cons": cons_d, "snap_equal": h.snap() == before}))
    h.bus.enable_module("chaos_seed")
    original_randint = chaos_seed_mod.random.randint
    chaos_seed_mod.random.randint = lambda a, b: a
    try:
        h.hook("on_new_session", h.ctx, {})
    finally:
        chaos_seed_mod.random.randint = original_randint
    cons_re = h.drain()
    check("CS08 重新启用：恢复落种（常规基调→seed=0/range[0,9999]/中性）并注入 p2",
          store.get_data("chaos", "current")
          == {"seed": 0, "tendency": "中性", "deviated": False,
              "range": [0, 9999]}
          and len(cons_re) == 1
          and cons_re[0].get("priority") == 2,
          brief({"current": store.get_data("chaos", "current"), "cons": cons_re}))

    # 建局即禁用：on_register 跳过 → 不注册 chaos 类型、不写状态
    store_e = StateStore()
    he = Harness(store_e, ChaosSeed, register=False)
    he.bus.disable_module("chaos_seed")
    he.next_round(1)
    he.bus.run_hook("chaos_seed", "on_register", he.ctx)
    check("CS09 建局即禁用：不注册 chaos 类型、不产生状态（无依赖空壳）",
          "chaos" not in store_e.list_types()
          and store_e.get_data("chaos", "current") is None
          and keys_of(store_e, "chaos") == [],
          brief({"types": sorted(store_e.list_types()),
                 "keys": keys_of(store_e, "chaos")}))

    # 软依赖 module_config_parser 缺失（无 module_config）：退化为常规 0-9999 / 中性
    store_dep = StateStore()
    hd = Harness(store_dep, ChaosSeed)
    hd.next_round(1)
    original_randint = chaos_seed_mod.random.randint
    chaos_seed_mod.random.randint = lambda a, b: a
    try:
        hd.hook("on_new_session", hd.ctx, {})
    finally:
        chaos_seed_mod.random.randint = original_randint
    cons_dep = hd.drain()
    check("CS10 软依赖缺失退化：无 module_config → 常规基调、range[0,9999]、倾向中性",
          store_dep.get_data("chaos", "current")
          == {"seed": 0, "tendency": "中性", "deviated": False,
              "range": [0, 9999]}
          and len(cons_dep) == 1
          and "基调「常规」" in cons_dep[0].get("content", "")
          and "整体事件倾向：中性。" in cons_dep[0].get("content", ""),
          brief({"current": store_dep.get_data("chaos", "current"),
                 "cons": cons_dep}))

    # 失败：首笔 set_data 抛错 → 总线记不可用、无半写、不注入
    store_f = StateStore()
    store_f.set_data("world_foundation", "module_config", {"tone": "常规"},
                     source="test")
    hf = Harness(store_f, ChaosSeed)
    hf.next_round(1)
    before_f = hf.snap()
    original_randint = chaos_seed_mod.random.randint
    chaos_seed_mod.random.randint = lambda a, b: a
    try:
        def _boom(*_a, **_k):
            raise RuntimeError("injected chaos write failure")

        store_f.set_data = _boom
        try:
            hf.hook("on_new_session", hf.ctx, {})
        finally:
            del store_f.set_data
        health = hf.bus.get_health_report().get("chaos_seed", {})
        cons_f = hf.drain()
        check("CS11 钩子失败（首笔抛错）：总线记不可用、无半写、不注入、快照不变",
              health.get("available") is False and health.get("fail_count") == 1
              and hf.snap() == before_f
              and store_f.get_data("chaos", "current") is None
              and cons_f == [],
              brief({"health": health, "cons": cons_f,
                     "snap_equal": hf.snap() == before_f}))
        hf.bus.enable_module("chaos_seed")
        hf.hook("on_new_session", hf.ctx, {})
        check("CS12 失败后重新启用：熔断复位、重新落种写入 current",
              store_f.get_data("chaos", "current")
              == {"seed": 0, "tendency": "中性", "deviated": False,
                  "range": [0, 9999]},
              brief(store_f.get_data("chaos", "current")))
    finally:
        chaos_seed_mod.random.randint = original_randint


# ============================================================
# undercurrent
# ============================================================
def test_undercurrent_state_roundtrip() -> None:
    print("-- undercurrent：压力积聚 / 揭示 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, Undercurrent)
    h.next_round(1)
    original_random = undercurrent_mod.random.random
    undercurrent_mod.random.random = lambda: 1.0
    try:
        h.hook("on_round_end", h.ctx, "叙事", [])
    finally:
        undercurrent_mod.random.random = original_random
    check("UC01 写状态：无检定/无反线索，第1轮压力 0→2.0、无事件、无风味注入",
          store.get_data("undercurrent", "pressure") == 2.0
          and "undercurrent" in store.list_types()
          and store.get_events(limit=100) == []
          and h.drain() == [],
          brief({"pressure": store.get_data("undercurrent", "pressure"),
                 "events": store.get_events(limit=100)}))

    # 下一轮读回旧压力 2.0 + 检定加成 1.5 → 5.5
    h.next_round(2)
    undercurrent_mod.random.random = lambda: 1.0
    try:
        h.hook("on_round_end", h.ctx, "叙事",
               [{"name": "coc__check", "args": {}, "result": {}}])
    finally:
        undercurrent_mod.random.random = original_random
    check("UC02 下一轮读回：旧压力 2.0 + 基础2.0 + 检定1.5 → 5.5（不是从0重算）",
          store.get_data("undercurrent", "pressure") == 5.5
          and store.get_events(limit=100) == []
          and h.drain() == [],
          brief({"pressure": store.get_data("undercurrent", "pressure")}))

    # 多次写入 + 反线索读取：登记 clue 类型并写反线索 → 5.5 + 2.0 + 2.0 = 9.5
    store.register_type("clue", version=1, description="线索（测试）")
    store.set_data("clue", "board", {
        "clue_1": {"id": "clue_1", "name": "水面异响", "content": "夜里水下有动静",
                   "prereqs": [], "is_counter": True,
                   "counter_layer": "undercurrent", "linked_entity": "",
                   "round": 1}}, source="test")
    h.next_round(3)
    undercurrent_mod.random.random = lambda: 1.0
    try:
        h.hook("on_round_end", h.ctx, "叙事", [])
    finally:
        undercurrent_mod.random.random = original_random
    check("UC03 多次写入不丢不重：读反线索板 + 基础2.0，压力 5.5→9.5；undercurrent 仅 pressure 键",
          store.get_data("undercurrent", "pressure") == 9.5
          and keys_of(store, "undercurrent") == ["pressure"]
          and store.get_data("clue", "board", {}).get("clue_1", {}).get("counter_layer")
          == "undercurrent",
          brief({"pressure": store.get_data("undercurrent", "pressure"),
                 "keys": keys_of(store, "undercurrent")}))

    # 失败/拒绝路径：压力不足且未命中风味 → 不揭示、不扣压、不写事件、快照不变
    before_deny = h.snap()
    undercurrent_mod.random.random = lambda: 1.0
    try:
        denied = h.execute("gen__reveal_undercurrent", {"query": "看看四周"})
    finally:
        undercurrent_mod.random.random = original_random
    check("UC04 揭示拒绝原文：压力9.5<30 → revealed=False、不扣压不写事件、快照不变",
          denied == {"revealed": False, "pressure": 9.5,
                     "note": "暗流仍在水下积聚，此刻揭示为时过早。请继续以氛围渲染。"}
          and h.snap() == before_deny
          and store.get_events(limit=100) == [],
          brief({"denied": denied, "snap_equal": h.snap() == before_deny,
                 "events": store.get_events(limit=100)}))

    # 揭示成功：压力 40 → 扣 15 → 25.0 + 追加揭示事件
    store.set_data("undercurrent", "pressure", 40, source="test")
    revealed = h.execute("gen__reveal_undercurrent", {"query": "查看异常"})
    events1 = store.get_events(limit=100)
    check("UC05 揭示成功：读回旧压力40→扣压25.0、返回素材2条+原文note、事件1条",
          revealed.get("revealed") is True
          and revealed.get("pressure") == 25.0
          and isinstance(revealed.get("material"), list)
          and len(revealed.get("material")) == 2
          and revealed.get("note")
          == "请将素材以环境细节/旁人闲谈/物品痕迹的方式自然揭示，不要点破机制。"
          and store.get_data("undercurrent", "pressure") == 25.0
          and len(events1) == 1
          and events1[0].get("round") == 3
          and events1[0].get("actor") == "暗流涌动"
          and events1[0].get("target") == "玩家"
          and events1[0].get("action") == "主动关注揭示"
          and events1[0].get("detail") == "查看异常",
          brief({"revealed": revealed,
                 "pressure": store.get_data("undercurrent", "pressure"),
                 "events": events1}))

    # snapshot / restore
    restored = save_load(store)
    check("UC06 snapshot/restore 读回：pressure=25.0/事件/反线索板/类型完整",
          restored.get_data("undercurrent", "pressure") == 25.0
          and restored.get_events(limit=100) == events1
          and restored.get_data("clue", "board") == store.get_data("clue", "board")
          and "undercurrent" in restored.list_types(),
          brief({"pressure": restored.get_data("undercurrent", "pressure"),
                 "events": restored.get_events(limit=100),
                 "types": sorted(restored.list_types())}))

    # restore 后新实例读回旧压力+反线索继续积聚：25.0 + 2.0 + 2.0 = 29.0
    h2 = Harness(restored, Undercurrent)
    h2.next_round(4)
    undercurrent_mod.random.random = lambda: 1.0
    try:
        h2.hook("on_round_end", h2.ctx, "叙事", [])
    finally:
        undercurrent_mod.random.random = original_random
    check("UC07 restore 后新实例读回压力25.0与反线索板：继续积聚→29.0，旧事件保留",
          restored.get_data("undercurrent", "pressure") == 29.0
          and restored.get_events(limit=100) == events1
          and h2.drain() == [],
          brief({"pressure": restored.get_data("undercurrent", "pressure"),
                 "events": restored.get_events(limit=100)}))


def test_undercurrent_disabled_and_failure() -> None:
    print("-- undercurrent：模块关闭 / 首笔失败不半写 --")
    store = StateStore()
    h = Harness(store, Undercurrent)
    h.next_round(1)
    original_random = undercurrent_mod.random.random
    undercurrent_mod.random.random = lambda: 1.0
    try:
        h.hook("on_round_end", h.ctx, "叙事", [])
        h.drain()
        h.next_round(2)
        before = h.snap()
        h.bus.disable_module("undercurrent")
        h.hook("on_round_end", h.ctx, "叙事",
               [{"name": "coc__check", "args": {}, "result": {}}])
        blocked = h.execute("gen__reveal_undercurrent", {"query": "关闭中查看"})
        check("UC08 模块关闭：钩子不积聚、工具回不可用原文、状态快照不变",
              h.snap() == before and blocked == UNAVAILABLE
              and store.get_data("undercurrent", "pressure") == 2.0
              and store.get_events(limit=100) == []
              and h.drain() == [],
              brief({"blocked": blocked, "snap_equal": h.snap() == before,
                     "pressure": store.get_data("undercurrent", "pressure")}))
        h.bus.enable_module("undercurrent")
        h.hook("on_round_end", h.ctx, "叙事", [])
        check("UC09 重新启用：读回旧压力2.0→写4.0（不丢旧状态）",
              store.get_data("undercurrent", "pressure") == 4.0,
              brief(store.get_data("undercurrent", "pressure")))
    finally:
        undercurrent_mod.random.random = original_random

    # 建局即禁用：on_register 跳过 → 不注册 undercurrent 类型、不注册工具
    store_e = StateStore()
    he = Harness(store_e, Undercurrent, register=False)
    he.bus.disable_module("undercurrent")
    he.next_round(1)
    he.bus.run_hook("undercurrent", "on_register", he.ctx)
    check("UC10 建局即禁用：不注册 undercurrent 类型、不注册工具、不产生状态",
          "undercurrent" not in store_e.list_types()
          and he.gateway.list_tools() == []
          and store_e.get_data("undercurrent", "pressure") is None,
          brief({"types": sorted(store_e.list_types()),
                 "tools": he.gateway.list_tools()}))

    # 失败：首笔 set_data 抛错 → 总线记不可用、无半写、快照不变
    store_f = StateStore()
    hf = Harness(store_f, Undercurrent)
    hf.next_round(1)
    undercurrent_mod.random.random = lambda: 1.0
    try:
        before_f = hf.snap()

        def _boom(*_a, **_k):
            raise RuntimeError("injected undercurrent write failure")

        store_f.set_data = _boom
        try:
            hf.hook("on_round_end", hf.ctx, "叙事", [])
        finally:
            del store_f.set_data
        health = hf.bus.get_health_report().get("undercurrent", {})
        check("UC11 钩子失败（首笔抛错）：总线记不可用、无半写、快照不变",
              health.get("available") is False and health.get("fail_count") == 1
              and hf.snap() == before_f
              and store_f.get_data("undercurrent", "pressure") is None
              and store_f.get_events(limit=100) == [],
              brief({"health": health, "snap_equal": hf.snap() == before_f,
                     "events": store_f.get_events(limit=100)}))
        hf.bus.enable_module("undercurrent")
        hf.hook("on_round_end", hf.ctx, "叙事", [])
        check("UC12 失败后重新启用：熔断复位、恢复压力积聚（→2.0）",
              store_f.get_data("undercurrent", "pressure") == 2.0,
              brief(store_f.get_data("undercurrent", "pressure")))
    finally:
        undercurrent_mod.random.random = original_random


# ============================================================
# major_event
# ============================================================
def test_major_event_state_roundtrip() -> None:
    print("-- major_event：申报/预兆/爆发/收束/冷却 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, MajorEvent)
    h.next_round(1)

    r0 = h.execute("gen__stage_major_event", {"name": "钟楼失火", "scale": "重"})
    events0 = store.get_events(limit=100)
    cur0 = store.get_data("major_event", "current")
    check("ME01 申报写状态：进入预兆 stage_round=1、事件1条、返回预兆原文",
          r0 == {"staged": True, "stage": "预兆", "name": "钟楼失火",
                 "note": "已进入预兆阶段：请用 1-2 轮铺垫征兆（异象/传闻/人物失态）；"
                         "爆发时机由程序结合压力与节奏决定。"}
          and cur0 == {"stage": "预兆", "name": "钟楼失火", "scale": "重",
                       "stage_round": 1, "cooldown_until": 0}
          and "major_event" in store.list_types()
          and len(events0) == 1
          and events0[0].get("round") == 1
          and events0[0].get("actor") == "重大变故"
          and events0[0].get("target") == "世界"
          and events0[0].get("action") == "进入预兆"
          and events0[0].get("detail") == "钟楼失火（重）",
          brief({"r0": r0, "current": cur0, "events": events0}))

    # 下一轮：未到预兆轮次 → 读回 current 注入 p2 预兆提示，不写状态
    h.next_round(2)
    before2 = h.snap()
    h.hook("on_player_input", h.ctx, "我继续调查")
    cons2 = h.drain()
    check("ME02 下一轮读回：预兆未满2轮 → 注入 p2 预兆提示、状态快照不变",
          h.snap() == before2
          and cons2 == [{
              "source": "major_event", "priority": 2, "kind": "hidden",
              "content": "【重大变故·预兆】「钟楼失火」正在酝酿：请在本轮叙事中埋入一处征兆。",
              "session_id": SID}],
          brief({"cons": cons2, "snap_equal": h.snap() == before2}))

    # 第3轮：预兆满2轮 → 爆发（读回 stage_round=1 计算 rounds_in=2）
    h.next_round(3)
    original_random = major_event_mod.random.random
    major_event_mod.random.random = lambda: 0.5
    try:
        h.hook("on_player_input", h.ctx, "我继续调查")
    finally:
        major_event_mod.random.random = original_random
    cons3 = h.drain()
    cur3 = store.get_data("major_event", "current")
    events3 = store.get_events(limit=100)
    check("ME03 下一轮读回预兆：rounds_in=2 → 爆发（stage_round=3）、事件+1、注入 p1 爆发",
          cur3 == {"stage": "爆发", "name": "钟楼失火", "scale": "重",
                   "stage_round": 3, "cooldown_until": 0}
          and len(events3) == 2 and events3[0] == events0[0]
          and events3[1].get("round") == 3
          and events3[1].get("action") == "爆发"
          and events3[1].get("detail") == "钟楼失火"
          and cons3 == [{
              "source": "major_event", "priority": 1, "kind": "hidden",
              "content": ("【重大变故·爆发】「钟楼失火」正面冲击：请在本轮叙事中让事件降临"
                          "（环境剧变/NPC 行动/知情暴露）；若涉及恐怖景象，配合 coc__san_check。"),
              "session_id": SID}],
          brief({"current": cur3, "events": events3, "cons": cons3}))

    # 第4轮：爆发持续1轮 → 收束
    h.next_round(4)
    h.hook("on_player_input", h.ctx, "我继续调查")
    cons4 = h.drain()
    cur4 = store.get_data("major_event", "current")
    check("ME04 下一轮读回爆发：rounds_in=1 → 收束（stage_round=4）、注入 p2 收束提示",
          cur4 == {"stage": "收束", "name": "钟楼失火", "scale": "重",
                   "stage_round": 4, "cooldown_until": 0}
          and cons4 == [{
              "source": "major_event", "priority": 2, "kind": "hidden",
              "content": ("【重大变故·收束】「钟楼失火」冲击已过：请开始呈现后果与余波"
                          "（人物反应/环境变化/舆论），世界将留下痕迹。"),
              "session_id": SID}],
          brief({"current": cur4, "cons": cons4}))

    # 失败/拒绝：进行中申报第二变故 → 原文拒绝、不半写
    before_refuse = h.snap()
    refused = h.execute("gen__stage_major_event", {"name": "第二变故"})
    check("ME05 进行中拒绝：已有重大变故（收束）→ staged=False 原文、快照不变",
          refused == {"staged": False,
                      "error": "已有重大变故「钟楼失火」进行中（收束），须待收束后再申报。"}
          and h.snap() == before_refuse,
          brief({"refused": refused, "snap_equal": h.snap() == before_refuse}))

    # 第5轮：收束未满2轮 → 不写状态、不注入
    h.next_round(5)
    before5 = h.snap()
    h.hook("on_player_input", h.ctx, "我继续调查")
    cons5 = h.drain()
    check("ME06 下一轮读回收束：rounds_in=1<2 → 状态不变、无注入",
          h.snap() == before5 and cons5 == []
          and (store.get_data("major_event", "current") or {}).get("stage") == "收束",
          brief({"cons": cons5, "snap_equal": h.snap() == before5}))

    # 第6轮：收束满2轮 → 冷却（cooldown_until=12）、事件+1
    h.next_round(6)
    h.hook("on_player_input", h.ctx, "我继续调查")
    cur6 = store.get_data("major_event", "current")
    events6 = store.get_events(limit=100)
    check("ME06b 下一轮读回收束：rounds_in=2 → 冷却 stage_round=6/cooldown_until=12、事件恰3条",
          cur6 == {"stage": "冷却", "name": "钟楼失火", "scale": "重",
                   "stage_round": 6, "cooldown_until": 12}
          and len(events6) == 3 and events6[:2] == events3
          and events6[2].get("round") == 6
          and events6[2].get("action") == "收束完成"
          and events6[2].get("detail") == "钟楼失火"
          and keys_of(store, "major_event") == ["current"],
          brief({"current": cur6, "events": events6,
                 "keys": keys_of(store, "major_event")}))

    # 冷却中申报 → 原文拒绝、不半写
    before_cd = h.snap()
    refused_cd = h.execute("gen__stage_major_event", {"name": "第二变故"})
    check("ME07 冷却中拒绝：余波未平（冷却至12）→ staged=False 原文、快照不变",
          refused_cd == {"staged": False,
                         "error": "上一个变故余波未平（冷却至第 12 轮）。"}
          and h.snap() == before_cd,
          brief({"refused": refused_cd, "snap_equal": h.snap() == before_cd}))

    # 第7轮（冷却未到）→ 不写
    h.next_round(7)
    before7 = h.snap()
    h.hook("on_player_input", h.ctx, "我继续调查")
    check("ME08 下一轮读回冷却：7<12 → 状态不变、无注入",
          h.snap() == before7 and h.drain() == [],
          brief({"snap_equal": h.snap() == before7}))

    # snapshot / restore
    restored = save_load(store)
    check("ME09 snapshot/restore 读回：current/事件/类型完整",
          restored.get_data("major_event", "current") == cur6
          and restored.get_events(limit=100) == events6
          and "major_event" in restored.list_types(),
          brief({"current": restored.get_data("major_event", "current"),
                 "types": sorted(restored.list_types())}))

    # restore 后新实例读回冷却状态：到第12轮→无；之后可再次申报
    h2 = Harness(restored, MajorEvent)
    h2.next_round(12)
    h2.hook("on_player_input", h2.ctx, "恢复后继续")
    cur12 = restored.get_data("major_event", "current")
    check("ME10 restore 后新实例读回冷却状态：到第12轮 stage→无（其余字段保留），事件不增",
          cur12 == {"stage": "无", "name": "钟楼失火", "scale": "重",
                    "stage_round": 6, "cooldown_until": 12}
          and len(restored.get_events(limit=100)) == 3,
          brief({"current": cur12}))

    h2.next_round(13)
    r13 = h2.execute("gen__stage_major_event", {"name": "第二变故", "scale": "轻"})
    events13 = restored.get_events(limit=100)
    check("ME11 restore 后继续写：第13轮可再次申报→新预兆、旧3事件保留+追加第4条",
          r13.get("staged") is True
          and restored.get_data("major_event", "current")
          == {"stage": "预兆", "name": "第二变故", "scale": "轻",
              "stage_round": 13, "cooldown_until": 0}
          and len(events13) == 4 and events13[:3] == events6
          and events13[3].get("round") == 13
          and events13[3].get("action") == "进入预兆"
          and events13[3].get("detail") == "第二变故（轻）",
          brief({"r13": r13, "current": restored.get_data("major_event", "current"),
                 "events": events13}))


def test_major_event_disabled_and_failure() -> None:
    print("-- major_event：模块关闭 / 工具失败不半写 --")
    store = StateStore()
    h = Harness(store, MajorEvent)
    h.next_round(1)
    h.execute("gen__stage_major_event", {"name": "钟楼失火"})
    h.next_round(2)
    before = h.snap()
    h.bus.disable_module("major_event")
    h.hook("on_player_input", h.ctx, "我继续调查")
    blocked = h.execute("gen__stage_major_event", {"name": "关闭中变故"})
    check("ME12 模块关闭：钩子不推进、工具回不可用原文、状态快照不变",
          h.snap() == before and blocked == UNAVAILABLE
          and (store.get_data("major_event", "current") or {}).get("stage") == "预兆"
          and len(store.get_events(limit=100)) == 1
          and h.drain() == [],
          brief({"blocked": blocked, "snap_equal": h.snap() == before}))
    h.bus.enable_module("major_event")
    h.hook("on_player_input", h.ctx, "我继续调查")
    cons_re = h.drain()
    check("ME13 重新启用：读回旧预兆状态（rounds_in=1<2）→ 注入 p2 预兆提示",
          len(cons_re) == 1
          and cons_re[0].get("source") == "major_event"
          and cons_re[0].get("priority") == 2
          and "「钟楼失火」正在酝酿" in cons_re[0].get("content", ""),
          brief(cons_re))
    h.next_round(3)
    h.hook("on_player_input", h.ctx, "我继续调查")
    check("ME14 重新启用后继续推进：第3轮读回预兆→爆发、事件2条",
          (store.get_data("major_event", "current") or {}).get("stage") == "爆发"
          and (store.get_data("major_event", "current") or {}).get("stage_round") == 3
          and len(store.get_events(limit=100)) == 2,
          brief({"current": store.get_data("major_event", "current"),
                 "events": store.get_events(limit=100)}))

    # 建局即禁用：on_register 跳过 → 不注册 major_event 类型、不注册工具
    store_e = StateStore()
    he = Harness(store_e, MajorEvent, register=False)
    he.bus.disable_module("major_event")
    he.next_round(1)
    he.bus.run_hook("major_event", "on_register", he.ctx)
    check("ME15 建局即禁用：不注册 major_event 类型、不注册工具、不产生状态",
          "major_event" not in store_e.list_types()
          and he.gateway.list_tools() == []
          and store_e.get_data("major_event", "current") is None,
          brief({"types": sorted(store_e.list_types()),
                 "tools": he.gateway.list_tools()}))

    # 失败：工具内首笔 set_data 抛错 → 网关回错误原文、不半写、快照不变
    store_f = StateStore()
    hf = Harness(store_f, MajorEvent)
    hf.next_round(1)
    before_f = hf.snap()

    def _boom(*_a, **_k):
        raise RuntimeError("injected major_event write failure")

    store_f.set_data = _boom
    try:
        failed = hf.execute("gen__stage_major_event", {"name": "失败变故"})
    finally:
        del store_f.set_data
    health = hf.bus.get_health_report().get("major_event", {})
    check("ME16 工具失败（首笔抛错）：返回工具执行失败原文、无半写、快照不变",
          failed == {"error": "工具 'gen__stage_major_event' 执行失败："
                              "RuntimeError: injected major_event write failure"}
          and store_f.get_data("major_event", "current") is None
          and store_f.get_events(limit=100) == []
          and hf.snap() == before_f
          and health.get("available") is True and health.get("fail_count") == 0,
          brief({"failed": failed, "snap_equal": hf.snap() == before_f,
                 "health": health}))
    ok = hf.execute("gen__stage_major_event", {"name": "恢复变故"})
    check("ME17 失败后再次调用：正常申报写预兆（无残留半写）",
          ok.get("staged") is True
          and hf.store.get_data("major_event", "current")
          == {"stage": "预兆", "name": "恢复变故", "scale": "中",
              "stage_round": 1, "cooldown_until": 0}
          and len(store_f.get_events(limit=100)) == 1,
          brief({"ok": ok, "current": store_f.get_data("major_event", "current")}))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("核心22 状态往返-B1（check_trigger / chaos_seed / undercurrent / major_event）：")
    test_check_trigger_state_roundtrip()
    test_check_trigger_disabled_and_failure()
    test_chaos_seed_state_roundtrip()
    test_chaos_seed_disabled_and_failure()
    test_undercurrent_state_roundtrip()
    test_undercurrent_disabled_and_failure()
    test_major_event_state_roundtrip()
    test_major_event_disabled_and_failure()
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
