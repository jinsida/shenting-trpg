# -*- coding: utf-8 -*-
"""核心22 状态往返-B2：threat_rhythm / wild_reversal / consistency_check / persona_silhouette
==========================================================================================


覆盖（每个模块）
----------------
- 写状态 → 下一轮 / 再次读回（模块自己或既定消费者经 ctx.state 读回，不是只读旁路）；
- StateStore.snapshot → JSON 序列化 → 新 StateStore.restore → 再读回 / 继续写；
- 多次写入不丢不重（连续轮次 / 同键覆盖不新增 / 重复写不重复）；
- 模块关闭（总线禁用后钩子不写、不注入、不新增状态）与可验证的失败路径
  （首笔写入异常不半写、状态快照不变；无效引用静默不写）；
- 发现真实缺陷只记录失败原文，不顺手修。

本轮只新增测试，不改产品/提示词/默认；不迁移钩子/工具；不跑 50；不打包。

运行：``python -X utf8 -B tests/test_core22_state_roundtrip_b2.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则 / AI 判断权保留：程序只做客观状态读写校验，不替 KP 决定叙事；
· 开关法：模块禁用后钩子与消息都不得再写状态；
· 完成 = 物理闭环：写入后必须能被下一轮 / 恢复后的读回证伪；
· 有序度 / 剃刀：只补状态往返的最小验证面，不新增产品机制。
"""
from __future__ import annotations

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
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.threat_rhythm import ThreatRhythm  # noqa: E402
from coc.wild_reversal import WildReversal  # noqa: E402
from coc.consistency_check import ConsistencyCheck  # noqa: E402
from coc.persona_silhouette import PersonaSilhouette  # noqa: E402
from coc.entity_model import add_entry  # noqa: E402
import coc.wild_reversal as wild_reversal_mod  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SID = "s-core22-roundtrip-b2"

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
    """记录模块注入（state/scene 层），本文件只用于承接 AIPrimitives 构造。"""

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
        self.ctx = self.new_ctx(round_no)
        self.module._last_ctx = self.ctx
        return self.ctx

    def hook(self, hook_name: str, *args) -> None:
        self.bus.run_hook(self.module.name, hook_name, *args)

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


def foundation_keys(store: StateStore, prefix: str = "") -> list[str]:
    table = (store.snapshot().get("typed_data", {}) or {}).get(
        "world_foundation") or {}
    return sorted(k for k in table if str(k).startswith(prefix))


def hidden(source: str, priority: int, content: str) -> dict:
    return {"source": source, "priority": priority, "kind": "hidden",
            "content": content, "session_id": SID}


# ============================================================
# threat_rhythm
# ============================================================
def test_threat_rhythm_state_roundtrip() -> None:
    print("-- threat_rhythm：写状态 / 下一轮读回 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, ThreatRhythm)
    h.next_round(1)

    h.hook("on_player_input", h.ctx, "我观察四周")
    check("TR01 写状态：无压力/PC/危险源→threat.level=0，注册 threat 类型，L0 不注入",
          store.get_data("threat", "level") == 0
          and "threat" in store.list_types()
          and keys_of(store, "threat") == ["level"]
          and h.drain() == [],
          brief({"level": store.get_data("threat", "level"),
                 "types": sorted(store.list_types()), "keys": keys_of(store, "threat")}))

    # 下一轮读回旧状态并重算：压力 50 达阈值 → 等级 1、注入 p3
    store.register_type("undercurrent", version=1, description="暗流（测试）")
    store.set_data("undercurrent", "pressure", 50, source="test")
    h.next_round(2)
    h.hook("on_player_input", h.ctx, "我观察四周")
    cons2 = h.drain()
    check("TR02 下一轮读回：压力50→level 1、注入 p3 威胁评估",
          store.get_data("threat", "level") == 1
          and cons2 == [hidden(
              "threat_rhythm", 3,
              "【威胁评估】危机等级 1/3：微澜：可埋一处不安细节，检定密度如常")],
          brief({"level": store.get_data("threat", "level"), "cons": cons2}))

    # 多次写入不丢不重：叠加低 HP + 危险源 → 上限 3，仍只有 level 一个键
    pc_id = store.create_entity("pc", {"core": {
        "name": "调查员", "hp": 4, "hp_max": 10,
        "san": 10, "san_max": 10}}, source="test")
    danger_id = store.create_entity("npc", {"core": {
        "name": "潜伏者", "hp": 10, "hp_max": 10,
        "san": 10, "san_max": 10}}, source="test")
    store.add_tag(danger_id, "危险源", source="test")
    h.next_round(3)
    h.hook("on_player_input", h.ctx, "我检查伤口")
    cons3 = h.drain()
    trace3 = h.bus.current_trace()
    check("TR03 多次写入不丢不重：压力+低HP+危险源→level 3（封顶）、旧 level 读回用于 trace、键仍只有 level",
          pc_id == "pc_1"
          and store.get_data("threat", "level") == 3
          and keys_of(store, "threat") == ["level"]
          and cons3 == [hidden(
              "threat_rhythm", 3,
              "【威胁评估】危机等级 3/3：临界：威胁迫在眉睫，检定密度可提高，但给玩家留应对窗口")]
          and any(t.get("module") == "threat_rhythm"
                  and t.get("event") == "level"
                  and t.get("detail") == "危机等级 1 → 3" for t in trace3),
          brief({"level": store.get_data("threat", "level"), "cons": cons3,
                 "trace": [t for t in trace3 if t.get("module") == "threat_rhythm"]}))

    # 疲惫让位（封存 player_state 写者缺席时不可达；显式状态存在时的可验证分支）
    store.register_type("player_state", version=1, description="玩家状态（测试）")
    store.set_data("player_state", "current", {"fatigue": True}, source="test")
    h.next_round(4)
    h.hook("on_player_input", h.ctx, "我想喘口气")
    cons4 = h.drain()
    check("TR04 疲惫让位：读回 player_state.current.fatigue → level=0、注入 p1、不注 p3",
          store.get_data("threat", "level") == 0
          and cons4 == [hidden(
              "threat_rhythm", 1,
              "【节奏控制·让位】玩家疲惫信号优先：本轮压低威胁感，以喘息与收束为主。")],
          brief({"level": store.get_data("threat", "level"), "cons": cons4}))

    # snapshot / restore
    restored = save_load(store)
    check("TR05 snapshot/restore 读回：threat.level=0/类型/压力/实体/标签/玩家状态完整",
          restored.get_data("threat", "level") == 0
          and "threat" in restored.list_types()
          and restored.get_data("undercurrent", "pressure") == 50
          and restored.get_entity(pc_id) is not None
          and restored.get_entity(danger_id) is not None
          and restored.get_data("player_state", "current") == {"fatigue": True},
          brief({"level": restored.get_data("threat", "level"),
                 "types": sorted(restored.list_types()),
                 "pressure": restored.get_data("undercurrent", "pressure")}))

    # restore 后新实例读回旧状态继续写：清疲惫→按存档里的压力/PC/危险源重算 level 3
    restored.set_data("player_state", "current", {}, source="test")
    h2 = Harness(restored, ThreatRhythm)
    h2.next_round(5)
    h2.hook("on_player_input", h2.ctx, "恢复后继续")
    cons5 = h2.drain()
    check("TR06 restore 后新实例读回旧压力/PC/危险源：继续写 level=3、注入 p3",
          restored.get_data("threat", "level") == 3
          and len(cons5) == 1
          and cons5[0].get("priority") == 3
          and "危机等级 3/3" in cons5[0].get("content", ""),
          brief({"level": restored.get_data("threat", "level"), "cons": cons5}))


def test_threat_rhythm_disabled_and_failure() -> None:
    print("-- threat_rhythm：模块关闭 / 建局即禁用 / 首笔失败不半写 --")
    store = StateStore()
    store.register_type("undercurrent", version=1, description="暗流（测试）")
    store.set_data("undercurrent", "pressure", 50, source="test")
    h = Harness(store, ThreatRhythm)
    h.next_round(1)
    h.hook("on_player_input", h.ctx, "我观察四周")
    h.drain()
    h.next_round(2)
    before = h.snap()
    h.bus.disable_module("threat_rhythm")
    h.hook("on_player_input", h.ctx, "我继续观察")
    cons_d = h.drain()
    check("TR07 模块关闭：钩子不写不注入、状态快照不变（旧 level=1 保留）",
          h.snap() == before
          and cons_d == []
          and store.get_data("threat", "level") == 1,
          brief({"snap_equal": h.snap() == before, "cons": cons_d,
                 "level": store.get_data("threat", "level")}))
    h.bus.enable_module("threat_rhythm")
    h.hook("on_player_input", h.ctx, "我继续观察")
    cons_re = h.drain()
    check("TR08 重新启用：读回旧状态→写 level=1、恢复 p3 注入",
          store.get_data("threat", "level") == 1
          and len(cons_re) == 1
          and cons_re[0].get("priority") == 3
          and cons_re[0].get("source") == "threat_rhythm",
          brief({"level": store.get_data("threat", "level"), "cons": cons_re}))

    # 建局即禁用：on_register 跳过 → 不注册 threat 类型、不产生状态
    store_e = StateStore()
    he = Harness(store_e, ThreatRhythm, register=False)
    he.bus.disable_module("threat_rhythm")
    he.next_round(1)
    he.bus.run_hook("threat_rhythm", "on_register", he.ctx)
    check("TR09 建局即禁用：不注册 threat 类型、不产生状态（无依赖空壳）",
          "threat" not in store_e.list_types()
          and store_e.get_data("threat", "level") is None,
          brief({"types": sorted(store_e.list_types()),
                 "level": store_e.get_data("threat", "level")}))

    # 失败：首笔 set_data 抛错 → 总线记不可用、无半写、不注入、快照不变
    store_f = StateStore()
    store_f.register_type("undercurrent", version=1, description="暗流（测试）")
    store_f.set_data("undercurrent", "pressure", 50, source="test")
    hf = Harness(store_f, ThreatRhythm)
    hf.next_round(1)
    before_f = hf.snap()

    def _boom(*_a, **_k):
        raise RuntimeError("injected threat write failure")

    store_f.set_data = _boom
    try:
        hf.hook("on_player_input", hf.ctx, "我观察四周")
    finally:
        del store_f.set_data
    health = hf.bus.get_health_report().get("threat_rhythm", {})
    cons_f = hf.drain()
    check("TR10 钩子失败（首笔抛错）：总线记不可用、无半写、不注入、快照不变",
          health.get("available") is False and health.get("fail_count") == 1
          and hf.snap() == before_f
          and store_f.get_data("threat", "level") is None
          and cons_f == [],
          brief({"health": health, "cons": cons_f,
                 "snap_equal": hf.snap() == before_f}))
    hf.bus.enable_module("threat_rhythm")
    hf.hook("on_player_input", hf.ctx, "我观察四周")
    cons_ok = hf.drain()
    health2 = hf.bus.get_health_report().get("threat_rhythm", {})
    check("TR11 失败后重新启用：熔断复位、同输入恢复写 level=1 与 p3 注入",
          store_f.get_data("threat", "level") == 1
          and len(cons_ok) == 1
          and health2.get("available") is True
          and health2.get("fail_count") == 0,
          brief({"level": store_f.get_data("threat", "level"),
                 "cons": cons_ok, "health": health2}))


# ============================================================
# wild_reversal
# ============================================================
def test_wild_reversal_state_roundtrip() -> None:
    print("-- wild_reversal：停滞计数 / 触发 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, WildReversal)
    h.next_round(1)

    h.hook("on_round_end", h.ctx, "叙事", [])
    check("WR01 写状态：第1轮无进展→wildcard.current.stall_rounds=1，注册 wildcard 类型",
          store.get_data("wildcard", "current") == {"stall_rounds": 1}
          and "wildcard" in store.list_types()
          and keys_of(store, "wildcard") == ["current"]
          and store.get_events(limit=100) == []
          and h.drain() == [],
          brief({"current": store.get_data("wildcard", "current"),
                 "types": sorted(store.list_types())}))

    # 下一轮读回旧 stall=1：进度工具 → 清零，不丢 last_reversal_round 之外的单键形状
    h.next_round(2)
    h.hook("on_round_end", h.ctx, "叙事",
           [{"name": "coc__check", "args": {}, "result": {}}])
    check("WR02 下一轮读回：进度工具 coc__check → 读旧 stall=1 后清零为 0",
          store.get_data("wildcard", "current") == {"stall_rounds": 0}
          and keys_of(store, "wildcard") == ["current"],
          brief(store.get_data("wildcard", "current")))

    # 多次写入不丢不重：连续 4 轮无进展 → 1→2→3→4，同键覆盖不新增 key
    for r in (3, 4, 5, 6):
        h.next_round(r)
        h.hook("on_round_end", h.ctx, "叙事", [])
    check("WR03 多次写入不丢不重：连续4轮无进展→stall_rounds=4、键仍只有 current、无事件",
          store.get_data("wildcard", "current") == {"stall_rounds": 4}
          and keys_of(store, "wildcard") == ["current"]
          and store.get_events(limit=100) == []
          and h.drain() == [],
          brief({"current": store.get_data("wildcard", "current"),
                 "keys": keys_of(store, "wildcard")}))

    # 下一轮读回 stall=4 → 概率命中触发：写 last_reversal_round=7/stall=0 + 事件 + p3
    h.next_round(7)
    original_random = wild_reversal_mod.random.random
    wild_reversal_mod.random.random = lambda: 0.0
    try:
        h.hook("on_player_input", h.ctx, "我盯着墙")
    finally:
        wild_reversal_mod.random.random = original_random
    cons7 = h.drain()
    events7 = store.get_events(limit=100)
    reversal_text = ("【野性反转】剧情已停滞 4 轮，允许打破惯性：引入一个出人意料但可回溯伏笔的转折"
                     "（只翻转局面——老熟人现身/意料之外的反响/被忽视的线索突然活化）。")
    check("WR04 下一轮读回 stall=4 触发反转：current 写 last_reversal_round=7/stall=0、事件1条、注入 p3",
          store.get_data("wildcard", "current")
          == {"stall_rounds": 0, "last_reversal_round": 7}
          and cons7 == [hidden("wild_reversal", 3, reversal_text)]
          and len(events7) == 1
          and events7[0].get("round") == 7
          and events7[0].get("actor") == "野性反转"
          and events7[0].get("target") == "KP"
          and events7[0].get("action") == "触发反转"
          and events7[0].get("detail") == "停滞 4 轮后",
          brief({"current": store.get_data("wildcard", "current"),
                 "events": events7, "cons": cons7}))

    # 冷却分支：stall 足够但距上次反转不足 cooldown_rounds(8) → 不写不注入
    store.set_data("wildcard", "current",
                   {"stall_rounds": 5, "last_reversal_round": 7}, source="test")
    h.next_round(8)
    before8 = h.snap()
    wild_reversal_mod.random.random = lambda: 0.0
    try:
        h.hook("on_player_input", h.ctx, "我继续观察")
    finally:
        wild_reversal_mod.random.random = original_random
    check("WR05 冷却读回：第8轮距 last_reversal_round=7 不足8轮→不触发、无写入、快照不变",
          h.snap() == before8
          and h.drain() == []
          and store.get_data("wildcard", "current")
          == {"stall_rounds": 5, "last_reversal_round": 7}
          and len(store.get_events(limit=100)) == 1,
          brief({"current": store.get_data("wildcard", "current"),
                 "snap_equal": h.snap() == before8}))

    # 互斥分支：本轮离谱已裁定（triggered+同轮）→ 降级不反转
    store.set_data("wildcard", "current",
                   {"triggered": True, "round": 9, "stall_rounds": 5,
                    "last_reversal_round": 7}, source="test")
    h.next_round(9)
    before9 = h.snap()
    wild_reversal_mod.random.random = lambda: 0.0
    try:
        h.hook("on_player_input", h.ctx, "我继续观察")
    finally:
        wild_reversal_mod.random.random = original_random
    trace9 = h.bus.current_trace()
    check("WR06 互斥读回：triggered=True 且 round=当前轮→降级不反转、trace mutual、无写入",
          h.snap() == before9
          and h.drain() == []
          and len(store.get_events(limit=100)) == 1
          and any(t.get("module") == "wild_reversal"
                  and t.get("event") == "mutual" for t in trace9),
          brief({"snap_equal": h.snap() == before9,
                 "trace": [t for t in trace9 if t.get("module") == "wild_reversal"]}))

    # 基调读回：module_config.tone=诡异 → 概率 0.5+0.2=0.7；random=0.6 触发
    store.set_data("world_foundation", "module_config", {"tone": "诡异"},
                   source="test")
    store.set_data("wildcard", "current",
                   {"stall_rounds": 4, "last_reversal_round": -99},
                   source="test")
    h.next_round(10)
    wild_reversal_mod.random.random = lambda: 0.6
    try:
        h.hook("on_player_input", h.ctx, "我继续观察")
    finally:
        wild_reversal_mod.random.random = original_random
    cons10 = h.drain()
    events10 = store.get_events(limit=100)
    check("WR07 基调读回：module_config.tone=诡异→概率0.7，random=0.6 触发；事件追加不丢（2条）",
          store.get_data("wildcard", "current")
          == {"stall_rounds": 0, "last_reversal_round": 10}
          and cons10 == [hidden("wild_reversal", 3, reversal_text)]
          and len(events10) == 2
          and events10[0].get("round") == 7
          and events10[1].get("round") == 10,
          brief({"current": store.get_data("wildcard", "current"),
                 "events": events10, "cons": cons10}))

    # snapshot / restore
    restored = save_load(store)
    check("WR08 snapshot/restore 读回：wildcard.current/事件2条/类型/module_config 完整",
          restored.get_data("wildcard", "current")
          == {"stall_rounds": 0, "last_reversal_round": 10}
          and restored.get_events(limit=100) == events10
          and "wildcard" in restored.list_types()
          and restored.get_data("world_foundation", "module_config")
          == {"tone": "诡异"},
          brief({"current": restored.get_data("wildcard", "current"),
                 "types": sorted(restored.list_types()),
                 "events": restored.get_events(limit=100)}))

    # restore 后新实例读回 last_reversal_round/stall 继续写
    h2 = Harness(restored, WildReversal)
    h2.next_round(11)
    h2.hook("on_round_end", h2.ctx, "叙事", [])
    check("WR09 restore 后新实例读回旧 state：stall 0→1、last_reversal_round=10 保留、事件不增",
          restored.get_data("wildcard", "current")
          == {"stall_rounds": 1, "last_reversal_round": 10}
          and len(restored.get_events(limit=100)) == 2,
          brief({"current": restored.get_data("wildcard", "current"),
                 "events": restored.get_events(limit=100)}))


def test_wild_reversal_disabled_and_failure() -> None:
    print("-- wild_reversal：模块关闭 / 建局即禁用 / 首笔失败不半写 --")
    store = StateStore()
    h = Harness(store, WildReversal)
    h.next_round(1)
    h.hook("on_round_end", h.ctx, "叙事", [])
    h.next_round(2)
    before = h.snap()
    h.bus.disable_module("wild_reversal")
    h.hook("on_round_end", h.ctx, "叙事", [])
    h.hook("on_player_input", h.ctx, "我继续观察")
    cons_d = h.drain()
    check("WR13 模块关闭：on_round_end/on_player_input 不写不注入、状态快照不变",
          h.snap() == before
          and cons_d == []
          and store.get_data("wildcard", "current") == {"stall_rounds": 1}
          and store.get_events(limit=100) == [],
          brief({"snap_equal": h.snap() == before, "cons": cons_d,
                 "current": store.get_data("wildcard", "current")}))
    h.bus.enable_module("wild_reversal")
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("WR14 重新启用：读回旧 stall=1→写 2（不丢旧状态）",
          store.get_data("wildcard", "current") == {"stall_rounds": 2},
          brief(store.get_data("wildcard", "current")))

    # 建局即禁用：on_register 跳过 → 不注册 wildcard 类型、不产生状态
    store_e = StateStore()
    he = Harness(store_e, WildReversal, register=False)
    he.bus.disable_module("wild_reversal")
    he.next_round(1)
    he.bus.run_hook("wild_reversal", "on_register", he.ctx)
    check("WR15 建局即禁用：不注册 wildcard 类型、不产生状态（无依赖空壳）",
          "wildcard" not in store_e.list_types()
          and store_e.get_data("wildcard", "current") is None,
          brief({"types": sorted(store_e.list_types()),
                 "current": store_e.get_data("wildcard", "current")}))

    # 失败：首笔 set_data 抛错 → 总线记不可用、无半写、快照不变
    store_f = StateStore()
    hf = Harness(store_f, WildReversal)
    hf.next_round(1)
    before_f = hf.snap()

    def _boom(*_a, **_k):
        raise RuntimeError("injected wildcard write failure")

    store_f.set_data = _boom
    try:
        hf.hook("on_round_end", hf.ctx, "叙事", [])
    finally:
        del store_f.set_data
    health = hf.bus.get_health_report().get("wild_reversal", {})
    check("WR16 钩子失败（首笔抛错）：总线记不可用、无半写、快照不变",
          health.get("available") is False and health.get("fail_count") == 1
          and hf.snap() == before_f
          and store_f.get_data("wildcard", "current") is None
          and store_f.get_events(limit=100) == [],
          brief({"health": health, "snap_equal": hf.snap() == before_f}))
    hf.bus.enable_module("wild_reversal")
    hf.hook("on_round_end", hf.ctx, "叙事", [])
    check("WR17 失败后重新启用：熔断复位、同轮恢复写入 stall_rounds=1",
          store_f.get_data("wildcard", "current") == {"stall_rounds": 1},
          brief(store_f.get_data("wildcard", "current")))


# ============================================================
# consistency_check
# ============================================================
def _make_conflict_store() -> tuple[StateStore, str]:
    store = StateStore()
    store.register_type("clock", version=1, description="时钟（测试）")
    store.set_data("clock", "now", {"day": 3, "slot": "夜"}, source="test")
    pc_id = store.create_entity("pc", {"core": {
        "name": "调查员", "hp": 12, "hp_max": 10,
        "san": 10, "san_max": 99}}, source="test")
    return store, pc_id


def test_consistency_check_state_roundtrip() -> None:
    print("-- consistency_check：写入/去重/解除 / snapshot-restore --")
    store, pc_id = _make_conflict_store()
    h = Harness(store, ConsistencyCheck)
    h.next_round(1)
    h.hook("on_round_end", h.ctx, "叙事", [])
    finding12 = "数值冲突：调查员 HP 12 超过上限 10"
    cons1 = h.drain()
    check("CC01 写状态：HP 越界→finding、last_day=3、report(new=1/open=1)、open=[finding]、注入 p2",
          store.get_data("world_foundation", "consistency_last_day") == 3
          and store.get_data("world_foundation", "consistency_report")
          == {"round": 1, "findings": [finding12],
              "new": 1, "resolved": 0, "open": 1}
          and store.get_data("world_foundation", "consistency_open") == [finding12]
          and foundation_keys(store, "consistency_")
          == ["consistency_last_day", "consistency_open", "consistency_report"]
          and cons1 == [hidden(
              "consistency_check", 2,
              "【自洽性提示灯】检测到以下状态矛盾，请在后续叙事中自然弥合"
              "（不要向玩家报告本提示）：" + finding12)],
          brief({"last_day": store.get_data("world_foundation", "consistency_last_day"),
                 "report": store.get_data("world_foundation", "consistency_report"),
                 "open": store.get_data("world_foundation", "consistency_open"),
                 "cons": cons1}))

    # 下一轮读回 open：[同一条冲突不重复报] report 记当轮增量，last_day 前进
    store.set_data("clock", "now", {"day": 4, "slot": "夜"}, source="test")
    h.next_round(2)
    h.hook("on_round_end", h.ctx, "叙事", [])
    cons2 = h.drain()
    check("CC02 下一轮读回：同一冲突不重报（new=0/无注入）、last_day 3→4、open 不变",
          store.get_data("world_foundation", "consistency_last_day") == 4
          and store.get_data("world_foundation", "consistency_report")
          == {"round": 2, "findings": [],
              "new": 0, "resolved": 0, "open": 1}
          and store.get_data("world_foundation", "consistency_open") == [finding12]
          and cons2 == [],
          brief({"last_day": store.get_data("world_foundation", "consistency_last_day"),
                 "report": store.get_data("world_foundation", "consistency_report"),
                 "cons": cons2}))

    # 多次写入：修复冲突 → resolved=1/open 清空；report 覆盖同键不新增 key
    store.update_entity(pc_id, {"core": {"hp": 8}}, source="test")
    h.next_round(3)
    h.hook("on_round_end", h.ctx, "叙事", [])
    cons3 = h.drain()
    check("CC03 多次写入不丢不重：冲突解除→report(resolved=1/open=0)、open=[]、键仍3个、无注入",
          store.get_data("world_foundation", "consistency_last_day") == 4
          and store.get_data("world_foundation", "consistency_report")
          == {"round": 3, "findings": [],
              "new": 0, "resolved": 1, "open": 0}
          and store.get_data("world_foundation", "consistency_open") == []
          and foundation_keys(store, "consistency_")
          == ["consistency_last_day", "consistency_open", "consistency_report"]
          and cons3 == [],
          brief({"report": store.get_data("world_foundation", "consistency_report"),
                 "open": store.get_data("world_foundation", "consistency_open"),
                 "keys": foundation_keys(store, "consistency_"), "cons": cons3}))

    # 稳态轮：无 findings/resolved → report 不重写（仍停在第3轮），open 保持 []
    h.next_round(4)
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("CC04 稳态轮：无冲突/无解除→report 不重写（round 仍3）、open=[]、无注入",
          store.get_data("world_foundation", "consistency_last_day") == 4
          and store.get_data("world_foundation", "consistency_report")
          == {"round": 3, "findings": [],
              "new": 0, "resolved": 1, "open": 0}
          and store.get_data("world_foundation", "consistency_open") == []
          and h.drain() == [],
          brief({"report": store.get_data("world_foundation", "consistency_report"),
                 "open": store.get_data("world_foundation", "consistency_open")}))

    # snapshot / restore
    restored = save_load(store)
    check("CC05 snapshot/restore 读回：三键/时钟/实体完整",
          restored.get_data("world_foundation", "consistency_last_day") == 4
          and restored.get_data("world_foundation", "consistency_report")
          == {"round": 3, "findings": [],
              "new": 0, "resolved": 1, "open": 0}
          and restored.get_data("world_foundation", "consistency_open") == []
          and restored.get_data("clock", "now") == {"day": 4, "slot": "夜"}
          and restored.get_entity(pc_id) is not None,
          brief({"last_day": restored.get_data("world_foundation", "consistency_last_day"),
                 "report": restored.get_data("world_foundation", "consistency_report"),
                 "types": sorted(restored.list_types())}))

    # restore 后新实例读回 last_day=4：第5轮时钟倒流到第1天 → 检出时间冲突并写入
    restored.set_data("clock", "now", {"day": 1, "slot": "夜"}, source="test")
    h2 = Harness(restored, ConsistencyCheck)
    h2.next_round(5)
    h2.hook("on_round_end", h2.ctx, "叙事", [])
    finding_time = "时间冲突：第 4 天倒流回第 1 天"
    cons5 = h2.drain()
    check("CC06 restore 后新实例读回 last_day=4：时钟倒流→finding、last_day=1、report/open、注入 p2",
          restored.get_data("world_foundation", "consistency_report")
          == {"round": 5, "findings": [finding_time],
              "new": 1, "resolved": 0, "open": 1}
          and restored.get_data("world_foundation", "consistency_open")
          == [finding_time]
          and restored.get_data("world_foundation", "consistency_last_day") == 1
          and cons5 == [hidden(
              "consistency_check", 2,
              "【自洽性提示灯】检测到以下状态矛盾，请在后续叙事中自然弥合"
              "（不要向玩家报告本提示）：" + finding_time)],
          brief({"report": restored.get_data("world_foundation", "consistency_report"),
                 "open": restored.get_data("world_foundation", "consistency_open"),
                 "last_day": restored.get_data("world_foundation", "consistency_last_day"),
                 "cons": cons5}))

    # restore 后的写入再落一版快照：新状态可再次读回
    restored2 = save_load(restored)
    check("CC07 restore 后继续写→再 snapshot/restore：report/open/last_day 读回一致",
          restored2.get_data("world_foundation", "consistency_report")
          == {"round": 5, "findings": [finding_time],
              "new": 1, "resolved": 0, "open": 1}
          and restored2.get_data("world_foundation", "consistency_open")
          == [finding_time]
          and restored2.get_data("world_foundation", "consistency_last_day") == 1,
          brief(restored2.get_data("world_foundation", "consistency_report")))


def test_consistency_check_pre_persist_roundtrip() -> None:
    print("-- consistency_check：pre_persist 主判点（无据条目）/ 修复开关 --")
    original_flag = getattr(config, "UNSUPPORTED_ENTRY_REPAIR_ENABLED", False)
    config.UNSUPPORTED_ENTRY_REPAIR_ENABLED = False
    try:
        store = StateStore()
        pc_id = store.create_entity("pc", {"core": {
            "name": "甲", "hp": 10, "hp_max": 10,
            "san": 10, "san_max": 99}}, source="test")
        entry = add_entry(store, pc_id, "event", "某事实", quote="",
                          source="ai", round=1, source_type="assertion")
        h = Harness(store, ConsistencyCheck)
        h.next_round(1)
        h.ctx.round_text = "玩家走进了房间。"
        h.ctx.is_ooc = False
        findings = h.module.check_pre_persist(h.ctx)
        expected = (f"无据条目：{pc_id} 的条目「{entry['entry_id']}」"
                    f"引文为空（kind=event，content=某事实）")
        cons8 = h.drain()
        row8 = store.get_data("entity_entry", pc_id)["entries"][0]
        check("CC08 pre_persist 主判点（开关0只报不改）：finding/报告/open/p2，条目 valid_to/status 不变",
              findings == [expected]
              and store.get_data("world_foundation", "consistency_report")
              == {"round": 1, "findings": [expected],
                  "new": 1, "resolved": 0, "open": 1}
              and store.get_data("world_foundation", "consistency_open") == [expected]
              and cons8 == [hidden(
                  "consistency_check", 2,
                  "【自洽性提示灯】检测到以下状态矛盾，请在后续叙事中自然弥合"
                  "（不要向玩家报告本提示）：" + expected)]
              and row8.get("valid_to") == 0
              and row8.get("status") is None
              and row8.get("content") == "某事实",
              brief({"findings": findings, "report":
                     store.get_data("world_foundation", "consistency_report"),
                     "cons": cons8, "row": row8}))

        # 同轮 on_round_end 读回已判标记 + open：不重判、不重复注入、零写入
        before9 = h.snap()
        h.hook("on_round_end", h.ctx, "叙事", [])
        check("CC09 同轮 on_round_end 读回已判标记/open：不重报、零写入、快照不变",
              h.snap() == before9
              and h.drain() == []
              and store.get_data("world_foundation", "consistency_report")
              == {"round": 1, "findings": [expected],
                  "new": 1, "resolved": 0, "open": 1}
              and store.get_data("world_foundation", "consistency_open") == [expected],
              brief({"snap_equal": h.snap() == before9,
                     "report": store.get_data("world_foundation", "consistency_report")}))

        restored = save_load(store)
        row_r = restored.get_data("entity_entry", pc_id)["entries"][0]
        check("CC10 snapshot/restore 读回：无据条目 finding 账本与 entity_entry 条目一致",
              restored.get_data("world_foundation", "consistency_open") == [expected]
              and restored.get_data("world_foundation", "consistency_report")
              == {"round": 1, "findings": [expected],
                  "new": 1, "resolved": 0, "open": 1}
              and row_r == row8
              and "entity_entry" in restored.list_types(),
              brief({"open": restored.get_data("world_foundation", "consistency_open"),
                     "row": row_r}))
    finally:
        config.UNSUPPORTED_ENTRY_REPAIR_ENABLED = original_flag

    # 修复开关=1：检出无据条目后写 entity_entry（valid_to/status），不删除、不改 content/quote
    original_flag = getattr(config, "UNSUPPORTED_ENTRY_REPAIR_ENABLED", False)
    config.UNSUPPORTED_ENTRY_REPAIR_ENABLED = True
    try:
        store2 = StateStore()
        pc2 = store2.create_entity("pc", {"core": {
            "name": "乙", "hp": 10, "hp_max": 10,
            "san": 10, "san_max": 99}}, source="test")
        entry2 = add_entry(store2, pc2, "event", "某事实", quote="",
                           source="ai", round=1, source_type="assertion")
        h2 = Harness(store2, ConsistencyCheck)
        h2.next_round(1)
        h2.ctx.round_text = "无关文本。"
        h2.ctx.is_ooc = False
        findings2 = h2.module.check_pre_persist(h2.ctx)
        row2 = store2.get_data("entity_entry", pc2)["entries"][0]
        check("CC11 修复开关=1：检出→entity_entry 写 valid_to=1/status=unsupported，content/quote/kind 不改",
              findings2 and len(findings2) == 1
              and row2.get("entry_id") == entry2["entry_id"]
              and row2.get("valid_to") == 1
              and row2.get("status") == "unsupported"
              and row2.get("content") == "某事实"
              and row2.get("quote") == ""
              and row2.get("kind") == "event"
              and store2.get_data("world_foundation", "consistency_open")
              == findings2,
              brief({"findings": findings2, "row": row2,
                     "open": store2.get_data("world_foundation", "consistency_open")}))
        restored2 = save_load(store2)
        row2r = restored2.get_data("entity_entry", pc2)["entries"][0]
        check("CC12 snapshot/restore 读回修复后的 entity_entry（valid_to=1/status=unsupported）",
              row2r == row2
              and restored2.get_data("world_foundation", "consistency_open")
              == findings2,
              brief({"row": row2r}))
    finally:
        config.UNSUPPORTED_ENTRY_REPAIR_ENABLED = original_flag


def test_consistency_check_disabled_and_failure() -> None:
    print("-- consistency_check：模块关闭 / 建局即禁用 / 首笔失败不半写 --")
    store, pc_id = _make_conflict_store()
    h = Harness(store, ConsistencyCheck)
    h.next_round(1)
    h.hook("on_round_end", h.ctx, "叙事", [])
    h.drain()
    h.next_round(2)
    store.set_data("clock", "now", {"day": 4, "slot": "夜"}, source="test")
    store.update_entity(pc_id, {"core": {"hp": 20}}, source="test")
    before = h.snap()
    h.bus.disable_module("consistency_check")
    h.hook("on_round_end", h.ctx, "叙事", [])
    cons_d = h.drain()
    check("CC13 模块关闭：钩子不写不注入、状态快照不变（report 仍第1轮/旧 open 保留）",
          h.snap() == before
          and cons_d == []
          and store.get_data("world_foundation", "consistency_last_day") == 3
          and (store.get_data("world_foundation", "consistency_report") or {}).get("round") == 1,
          brief({"snap_equal": h.snap() == before, "cons": cons_d,
                 "report": store.get_data("world_foundation", "consistency_report")}))
    h.bus.enable_module("consistency_check")
    h.hook("on_round_end", h.ctx, "叙事", [])
    cons_re = h.drain()
    finding20 = "数值冲突：调查员 HP 20 超过上限 10"
    check("CC14 重新启用：读回旧 open → 新冲突报 new=1/resolved=1、注入 p2 只带新 finding",
          store.get_data("world_foundation", "consistency_last_day") == 4
          and store.get_data("world_foundation", "consistency_report")
          == {"round": 2, "findings": [finding20],
              "new": 1, "resolved": 1, "open": 1}
          and store.get_data("world_foundation", "consistency_open") == [finding20]
          and cons_re == [hidden(
              "consistency_check", 2,
              "【自洽性提示灯】检测到以下状态矛盾，请在后续叙事中自然弥合"
              "（不要向玩家报告本提示）：" + finding20)],
          brief({"report": store.get_data("world_foundation", "consistency_report"),
                 "open": store.get_data("world_foundation", "consistency_open"),
                 "cons": cons_re}))

    # 建局即禁用：钩子不跑 → 不写任何 consistency_* 键、不注入
    store_e, _pc_e = _make_conflict_store()
    he = Harness(store_e, ConsistencyCheck, register=False)
    he.bus.disable_module("consistency_check")
    he.next_round(1)
    he.bus.run_hook("consistency_check", "on_register", he.ctx)
    he.hook("on_round_end", he.ctx, "叙事", [])
    check("CC15 建局即禁用：不写 consistency_* 键、不注入（无依赖空壳）",
          foundation_keys(store_e, "consistency_") == []
          and he.drain() == [],
          brief({"keys": foundation_keys(store_e, "consistency_")}))

    # 失败：首笔 set_data 抛错（clock 场景第一笔为 consistency_last_day）→ 不半写
    store_f, _pc_f = _make_conflict_store()
    hf = Harness(store_f, ConsistencyCheck)
    hf.next_round(1)
    before_f = hf.snap()

    def _boom(*_a, **_k):
        raise RuntimeError("injected consistency write failure")

    store_f.set_data = _boom
    try:
        hf.hook("on_round_end", hf.ctx, "叙事", [])
    finally:
        del store_f.set_data
    health = hf.bus.get_health_report().get("consistency_check", {})
    cons_f = hf.drain()
    check("CC16 钩子失败（首笔抛错）：总线记不可用、无半写、不注入、快照不变",
          health.get("available") is False and health.get("fail_count") == 1
          and hf.snap() == before_f
          and foundation_keys(store_f, "consistency_") == []
          and cons_f == [],
          brief({"health": health, "keys": foundation_keys(store_f, "consistency_"),
                 "cons": cons_f, "snap_equal": hf.snap() == before_f}))
    hf.bus.enable_module("consistency_check")
    hf.hook("on_round_end", hf.ctx, "叙事", [])
    cons_ok = hf.drain()
    check("CC17 失败后重新启用：熔断复位、恢复写入三键与 p2 注入",
          store_f.get_data("world_foundation", "consistency_last_day") == 3
          and (store_f.get_data("world_foundation", "consistency_report") or {}).get("round") == 1
          and len(cons_ok) == 1
          and cons_ok[0].get("priority") == 2,
          brief({"report": store_f.get_data("world_foundation", "consistency_report"),
                 "cons": cons_ok}))


# ============================================================
# persona_silhouette
# ============================================================
def test_persona_silhouette_state_roundtrip() -> None:
    print("-- persona_silhouette：event_burst 加权 / 下一轮读回 / snapshot-restore --")
    store = StateStore()
    pc_id = store.create_entity("pc", {"core": {
        "name": "调查员", "hp": 10, "hp_max": 10,
        "san": 50, "san_max": 99}}, source="test")
    npc_id = store.create_entity("npc", {"core": {
        "name": "店长", "hp": 10, "hp_max": 10,
        "san": 50, "san_max": 99}}, source="test")
    place_id = store.create_entity("place", {"core": {"name": "旧屋"}},
                                   source="test")
    store.add_tag(npc_id, "热情", source="test")
    store.add_tag(npc_id, "冷漠", source="test")
    h = Harness(store, PersonaSilhouette)
    h.next_round(1)

    h.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                 "payload": {"name": "钟楼失火", "round": 1, "pc_id": pc_id}})
    check("PS01 写状态：event_burst→PC 获得 经历:钟楼失火（weight=1.5），不写事件日志",
          store.get_tags(pc_id)
          == [{"tag": "经历:钟楼失火", "source": "persona_silhouette",
               "weight": 1.5}]
          and store.get_events(limit=100) == [],
          brief({"tags": store.get_tags(pc_id),
                 "events": store.get_events(limit=100)}))

    # 多次写入不丢不重：重复同事件→原标签加权（不新增重复标签）；另一事件→新增一条
    h.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                 "payload": {"name": "钟楼失火", "round": 1, "pc_id": pc_id}})
    h.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                 "payload": {"name": "洪水", "round": 1, "pc_id": pc_id}})
    h.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                 "payload": {"name": "钟楼失火", "round": 1, "pc_id": pc_id}})
    tags_pc = store.get_tags(pc_id)
    check("PS02 多次写入不丢不重：重复事件只加权（3.5/1.5），恰两条经历标签、无重复",
          tags_pc == [
              {"tag": "经历:钟楼失火", "source": "persona_silhouette", "weight": 3.5},
              {"tag": "经历:洪水", "source": "persona_silhouette", "weight": 1.5}],
          brief(tags_pc))

    # 事件加权写到地点实体（on_message 不限实体类型）→ 下一轮 on_player_input 读回为世界人格
    h.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                 "payload": {"name": "火灾", "round": 1, "pc_id": place_id}})
    h.next_round(2)
    h.hook("on_player_input", h.ctx, "我推门走进旧屋")
    cons2 = h.drain()
    conflict_text = ("【人格剪影·冲突面】以下角色带有矛盾标签，当情境压迫其中一面时另一面可能浮现"
                     "（表现时机由你结合情境决定）：店长（npc_1）：「热情」×「冷漠」。")
    place_text = ("【人格剪影·世界人格】地点性格：旧屋：经历:火灾——"
                  "环境叙事可带上这层性格。")
    check("PS03 下一轮读回：模块写入的经历标签投影为 p5 世界人格；矛盾标签→p4 冲突面",
          store.get_tags(place_id)
          == [{"tag": "经历:火灾", "source": "persona_silhouette",
               "weight": 1.5}]
          and cons2 == [hidden("persona_silhouette", 4, conflict_text),
                        hidden("persona_silhouette", 5, place_text)],
          brief({"place_tags": store.get_tags(place_id), "cons": cons2}))

    # snapshot / restore
    restored = save_load(store)
    check("PS04 snapshot/restore 读回：PC 两条经历标签/地点经历标签/实体完整",
          restored.get_tags(pc_id) == tags_pc
          and restored.get_tags(place_id)
          == [{"tag": "经历:火灾", "source": "persona_silhouette",
               "weight": 1.5}]
          and restored.get_entity(pc_id) is not None
          and restored.get_entity(npc_id) is not None,
          brief({"pc_tags": restored.get_tags(pc_id),
                 "place_tags": restored.get_tags(place_id)}))

    # restore 后新实例读回标签：下一轮 on_player_input 照旧投影 p4/p5
    h2 = Harness(restored, PersonaSilhouette)
    h2.next_round(3)
    h2.hook("on_player_input", h2.ctx, "恢复后继续")
    cons3 = h2.drain()
    check("PS05 restore 后新实例读回标签：p4 冲突面 + p5 世界人格同注入",
          cons3 == [hidden("persona_silhouette", 4, conflict_text),
                    hidden("persona_silhouette", 5, place_text)],
          brief(cons3))


def test_persona_silhouette_disabled_and_failure() -> None:
    print("-- persona_silhouette：模块关闭 / 建局即禁用 / 失败路径 --")
    store = StateStore()
    pc_id = store.create_entity("pc", {"core": {
        "name": "调查员", "hp": 10, "hp_max": 10,
        "san": 50, "san_max": 99}}, source="test")
    npc_id = store.create_entity("npc", {"core": {
        "name": "店长", "hp": 10, "hp_max": 10,
        "san": 50, "san_max": 99}}, source="test")
    store.add_tag(npc_id, "热情", source="test")
    store.add_tag(npc_id, "冷漠", source="test")
    h = Harness(store, PersonaSilhouette)
    h.next_round(1)
    h.bus.disable_module("persona_silhouette")
    before = h.snap()
    h.hook("on_player_input", h.ctx, "我观察四周")
    h.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                 "payload": {"name": "失火", "round": 1, "pc_id": pc_id}})
    cons_d = h.drain()
    check("PS06 模块关闭：on_player_input 不注入、event_burst 不写标签、快照不变",
          h.snap() == before
          and cons_d == []
          and store.get_tags(pc_id) == [],
          brief({"snap_equal": h.snap() == before, "cons": cons_d,
                 "tags": store.get_tags(pc_id)}))
    h.bus.enable_module("persona_silhouette")
    h.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                 "payload": {"name": "失火", "round": 1, "pc_id": pc_id}})
    h.hook("on_player_input", h.ctx, "我观察四周")
    cons_re = h.drain()
    check("PS07 重新启用：event_burst 恢复写标签、on_player_input 恢复 p4 冲突注入",
          store.get_tags(pc_id)
          == [{"tag": "经历:失火", "source": "persona_silhouette",
               "weight": 1.5}]
          and len(cons_re) == 1
          and cons_re[0].get("priority") == 4
          and cons_re[0].get("source") == "persona_silhouette",
          brief({"tags": store.get_tags(pc_id), "cons": cons_re}))

    # 建局即禁用：无 on_register、不产生标签/事件
    store_e = StateStore()
    pc_e = store_e.create_entity("pc", {"core": {
        "name": "丙", "hp": 10, "hp_max": 10,
        "san": 50, "san_max": 99}}, source="test")
    he = Harness(store_e, PersonaSilhouette, register=False)
    he.bus.disable_module("persona_silhouette")
    he.next_round(1)
    he.bus.run_hook("persona_silhouette", "on_register", he.ctx)
    he.hook("on_player_input", he.ctx, "我观察四周")
    he.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                  "payload": {"name": "失火", "round": 1, "pc_id": pc_e}})
    check("PS08 建局即禁用：不写标签、不注入、无事件（无依赖空壳）",
          store_e.get_tags(pc_e) == []
          and he.drain() == []
          and store_e.get_events(limit=100) == [],
          brief({"tags": store_e.get_tags(pc_e),
                 "cons": he.drain()}))

    # 失败：add_tag 抛错 → 总线记不可用、无半写、快照不变
    store_f = StateStore()
    pc_f = store_f.create_entity("pc", {"core": {
        "name": "丁", "hp": 10, "hp_max": 10,
        "san": 50, "san_max": 99}}, source="test")
    hf = Harness(store_f, PersonaSilhouette)
    hf.next_round(1)
    before_f = hf.snap()

    def _boom(*_a, **_k):
        raise RuntimeError("injected persona tag write failure")

    store_f.add_tag = _boom
    try:
        hf.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                      "payload": {"name": "失火", "round": 1, "pc_id": pc_f}})
    finally:
        del store_f.add_tag
    health = hf.bus.get_health_report().get("persona_silhouette", {})
    check("PS09 消息失败（add_tag 抛错）：总线记不可用、无半写、快照不变",
          health.get("available") is False and health.get("fail_count") == 1
          and hf.snap() == before_f
          and store_f.get_tags(pc_f) == [],
          brief({"health": health, "snap_equal": hf.snap() == before_f,
                 "tags": store_f.get_tags(pc_f)}))
    hf.bus.enable_module("persona_silhouette")
    hf.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                  "payload": {"name": "失火", "round": 1, "pc_id": pc_f}})
    check("PS10 失败后重新启用：熔断复位、同一事件恢复写标签",
          store_f.get_tags(pc_f)
          == [{"tag": "经历:失火", "source": "persona_silhouette",
               "weight": 1.5}],
          brief(store_f.get_tags(pc_f)))

    # 无效引用：event_burst 指向不存在实体 → 静默返回、无半写、不熔断
    before_bad = hf.snap()
    hf.bus.route({"from": "major_event", "to": "*", "type": "event_burst",
                  "payload": {"name": "幽灵", "round": 1, "pc_id": "npc_999"}})
    health_bad = hf.bus.get_health_report().get("persona_silhouette", {})
    check("PS11 无效引用（pc_id 不存在）：静默不写、快照不变、模块仍可用",
          hf.snap() == before_bad
          and health_bad.get("available") is True
          and health_bad.get("fail_count") == 0
          and len(store_f.get_tags(pc_f)) == 1,
          brief({"health": health_bad,
                 "snap_equal": hf.snap() == before_bad}))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("核心22 状态往返-B2（threat_rhythm / wild_reversal / "
          "consistency_check / persona_silhouette）：")
    test_threat_rhythm_state_roundtrip()
    test_threat_rhythm_disabled_and_failure()
    test_wild_reversal_state_roundtrip()
    test_wild_reversal_disabled_and_failure()
    test_consistency_check_state_roundtrip()
    test_consistency_check_pre_persist_roundtrip()
    test_consistency_check_disabled_and_failure()
    test_persona_silhouette_state_roundtrip()
    test_persona_silhouette_disabled_and_failure()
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
