# -*- coding: utf-8 -*-
"""核心22 状态往返-A1：time_flow / clue_chain / contact_log / world_update
================================================================================


覆盖（每个模块）
----------------
- 写状态 → 下一轮 / 再次读回（模块自己经 ctx.state 读回，不是只读旁路）；
- StateStore.snapshot → JSON 序列化 → 新 StateStore.restore → 再读回 / 继续写；
- 多次写入不丢不重（连续轮次 / 同轮去重 / 重复调用幂等）；
- 模块关闭（总线禁用后钩子不写、工具门禁回原文、不留新的依赖空壳）与
  可验证的失败路径（缺失/拒绝形态不半写、状态快照不变）。

本轮只新增测试，不改产品/提示词/默认；发现真实缺陷只记录失败原文，不顺手修。

运行：``python -X utf8 -B tests/test_core22_state_roundtrip_a1.py``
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

from clock_text import ui_time_line  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.time_flow import TimeFlow  # noqa: E402
from coc.clue_chain import ClueChain  # noqa: E402
from coc.contact_log import ContactLog  # noqa: E402
from coc.world_update import WorldUpdate  # noqa: E402
from coc.player_imprint import PlayerImprint  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SID = "s-core22-roundtrip-a1"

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


def expected_world_summary(round_no: int, entries: list[dict]) -> str:
    """与 world_update 压缩规则同口径（按地点聚合 / 末三条去重 / 300 字截断）。"""
    by_place: dict[str, list] = {}
    for e in entries:
        by_place.setdefault(e.get("place", "未知"), []).append(e)
    lines = []
    for place, items in by_place.items():
        acts = "、".join(dict.fromkeys(i["action"] for i in items[-3:]))
        lines.append(f"{place}：{acts}（共{len(items)}条）")
    return f"至第{round_no}轮：" + "；".join(lines)[:300]


# ============================================================
# time_flow
# ============================================================
def test_time_flow_state_roundtrip() -> None:
    print("-- time_flow：初始化 / 下一轮读回 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, TimeFlow)
    h.next_round(1)
    h.hook("on_new_session", h.ctx, {})
    check("TF01 新局初始化 clock.now（缺省起始时段=slots[0]）",
          store.get_data("clock", "now")
          == {"day": 1, "slot": "清晨", "year_note": None, "season": None},
          brief(store.get_data("clock", "now")))

    store_s = StateStore()
    store_s.set_data("world_foundation", "time_start", {"slot": "傍晚"},
                     source="test")
    hs = Harness(store_s, TimeFlow)
    hs.next_round(1)
    hs.hook("on_new_session", hs.ctx, {})
    check("TF02 on_new_session 读 world_foundation.time_start.slot",
          (store_s.get_data("clock", "now") or {}).get("slot") == "傍晚",
          brief(store_s.get_data("clock", "now")))

    r1 = h.execute("gen__advance_time",
                   {"action_type": "substantial", "reason": "调查房间"})
    now1 = store.get_data("clock", "now")
    events1 = store.get_events(limit=100)
    check("TF03 写状态：substantial 推进 清晨→上午 + 追加事件",
          r1.get("advanced") is True and now1
          == {"day": 1, "slot": "上午", "year_note": None, "season": None}
          and len(events1) == 1
          and events1[0].get("actor") == "时间流"
          and events1[0].get("target") == "时钟"
          and events1[0].get("action") == "时段推进"
          and events1[0].get("detail") == "第1天 上午（AI报告实质行动: 调查房间）",
          brief({"result": r1, "now": now1, "events": events1}))

    # 下一轮：模块轮末从 state 读回 clock.now / brief_streak（不是实例残留）
    h.next_round(2)
    h.hook("on_player_input", h.ctx, "我环顾四周")
    h.hook("on_round_end", h.ctx, "叙事",
           [{"name": "gen__advance_time", "args": {},
             "result": {"advanced": True}}])
    check("TF04 下一轮读回：clock.now 仍为上午、brief_streak=0（读回的是 state）",
          store.get_data("clock", "now")
          == {"day": 1, "slot": "上午", "year_note": None, "season": None}
          and store.get_data("clock", "brief_streak") == 0,
          brief({"now": store.get_data("clock", "now"),
                 "brief": store.get_data("clock", "brief_streak")}))

    r2 = h.execute("gen__advance_time",
                   {"action_type": "substantial", "reason": "继续调查"})
    events2 = store.get_events(limit=100)
    check("TF05 下一轮从已存上午继续推进到下午（不回到清晨），旧事件保留",
          r2.get("advanced") is True and store.get_data("clock", "now")
          == {"day": 1, "slot": "下午", "year_note": None, "season": None}
          and len(events2) == 2 and events2[0] == events1[0],
          brief({"result": r2, "now": store.get_data("clock", "now"),
                 "events": events2}))

    # 制造 non-zero brief_streak，随快照保存
    h.next_round(3)
    h.hook("on_player_input", h.ctx, "我环顾四周")
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("TF06 保存前状态：下午 / brief_streak=1 / 2 条事件",
          store.get_data("clock", "now")
          == {"day": 1, "slot": "下午", "year_note": None, "season": None}
          and store.get_data("clock", "brief_streak") == 1
          and len(store.get_events(limit=100)) == 2,
          brief({"now": store.get_data("clock", "now"),
                 "brief": store.get_data("clock", "brief_streak")}))

    restored = save_load(store)
    check("TF07 snapshot/restore 读回：clock.now/brief_streak/事件/类型完整",
          restored.get_data("clock", "now")
          == {"day": 1, "slot": "下午", "year_note": None, "season": None}
          and restored.get_data("clock", "brief_streak") == 1
          and restored.get_events(limit=100) == store.get_events(limit=100)
          and "clock" in restored.list_types(),
          brief({"now": restored.get_data("clock", "now"),
                 "types": list(restored.list_types())}))

    # 不重放 on_new_session（读档不初始化时钟）；新实例直接读回并继续推进
    h2 = Harness(restored, TimeFlow)
    h2.next_round(4)
    check("TF08 restore 后未重放 on_new_session：clock.now 保持下午（不回清晨）",
          restored.get_data("clock", "now")
          == {"day": 1, "slot": "下午", "year_note": None, "season": None},
          brief(restored.get_data("clock", "now")))
    h2.hook("on_player_input", h2.ctx, "我环顾四周")
    r3 = h2.execute("gen__advance_time",
                    {"action_type": "substantial", "reason": "恢复后调查"})
    events3 = restored.get_events(limit=100)
    check("TF09 restore 后新实例读回旧状态并继续推进 下午→傍晚，旧事件保留",
          r3.get("advanced") is True and restored.get_data("clock", "now")
          == {"day": 1, "slot": "傍晚", "year_note": None, "season": None}
          and len(events3) == 3 and events3[:2] == store.get_events(limit=100),
          brief({"result": r3, "now": restored.get_data("clock", "now"),
                 "events": events3}))


def test_time_flow_multi_write() -> None:
    print("-- time_flow：多次写入不丢不重 / 长距离 / 连击 / 单轮护栏 --")
    store = StateStore()
    h = Harness(store, TimeFlow)
    h.next_round(1)
    h.hook("on_new_session", h.ctx, {})
    plan = [(1, "上午", 1), (2, "下午", 1), (3, "傍晚", 1),
            (4, "夜间", 1), (5, "清晨", 2), (6, "上午", 2)]
    details_ok = True
    for i, (round_no, slot, day) in enumerate(plan, start=1):
        if i > 1:
            h.next_round(round_no)
        h.hook("on_player_input", h.ctx, "我环顾四周")
        res = h.execute("gen__advance_time",
                        {"action_type": "substantial", "reason": f"行动{i}"})
        now = store.get_data("clock", "now") or {}
        details_ok = details_ok and (res.get("advanced") is True
                                     and now.get("slot") == slot
                                     and now.get("day") == day)
    events = store.get_events(limit=100)
    expected_details = [
        f"第{day}天 {slot}（AI报告实质行动: 行动{i}）"
        for i, (_r, slot, day) in enumerate(plan, start=1)]
    check("TF10 连续 6 轮写入全部读到：时段/天数逐步正确、不丢",
          details_ok, brief(store.get_data("clock", "now")))
    check("TF11 连续 6 轮恰好 6 条事件、顺序与内容不丢不重",
          len(events) == 6
          and [e.get("detail") for e in events] == expected_details,
          brief({"detail": [e.get("detail") for e in events],
                 "expected": expected_details}))

    # 长距离：分两轮推进，travel_remaining 跨轮持久、不丢不重
    store2 = StateStore()
    h2 = Harness(store2, TimeFlow)
    h2.next_round(1)
    h2.hook("on_new_session", h2.ctx, {})
    h2.hook("on_player_input", h2.ctx, "我环顾四周")
    lt1 = h2.execute("gen__advance_time",
                     {"action_type": "long_travel", "reason": "去码头"})
    check("TF12 long_travel 第一段：推进 1 段并写 travel_remaining=1",
          lt1.get("advanced") is True and lt1.get("travel_remaining") == 1
          and store2.get_data("clock", "travel_remaining") == 1
          and (store2.get_data("clock", "now") or {}).get("slot") == "上午",
          brief({"result": lt1,
                 "remaining": store2.get_data("clock", "travel_remaining"),
                 "now": store2.get_data("clock", "now")}))
    h2.next_round(2)
    h2.hook("on_player_input", h2.ctx, "我环顾四周")
    lt2 = h2.execute("gen__advance_time",
                     {"action_type": "long_travel", "reason": "去码头"})
    check("TF13 long_travel 第二段：读回 travel_remaining=1 → 完成并归 0，推进 上午→下午",
          lt2.get("advanced") is True and lt2.get("travel_remaining") == 0
          and store2.get_data("clock", "travel_remaining") == 0
          and (store2.get_data("clock", "now") or {}).get("slot") == "下午"
          and "长途旅行完成" in str(lt2.get("note", ""))
          and len(store2.get_events(limit=100)) == 2,
          brief({"result": lt2,
                 "remaining": store2.get_data("clock", "travel_remaining"),
                 "now": store2.get_data("clock", "now")}))

    # 连续短行动：1→2 不推进；第 3 次强制推进一次并注入【时间流逝】
    store3 = StateStore()
    h3 = Harness(store3, TimeFlow)
    h3.next_round(1)
    h3.hook("on_new_session", h3.ctx, {})
    for r in (1, 2):
        if r > 1:
            h3.next_round(r)
        h3.hook("on_player_input", h3.ctx, "我环顾四周")
        h3.hook("on_round_end", h3.ctx, "叙事", [])
    check("TF14 连续短行动 1→2：不推进、无事件、brief_streak=2",
          store3.get_data("clock", "now")
          == {"day": 1, "slot": "清晨", "year_note": None, "season": None}
          and store3.get_data("clock", "brief_streak") == 2
          and store3.get_events(limit=100) == [],
          brief({"now": store3.get_data("clock", "now"),
                 "brief": store3.get_data("clock", "brief_streak")}))

    h3.next_round(3)
    h3.hook("on_player_input", h3.ctx, "我环顾四周")
    h3.hook("on_round_end", h3.ctx, "叙事", [])
    events3 = store3.get_events(limit=100)
    cons3 = h3.bus.arbitrate_constraints(session_id=SID)
    check("TF15 第 3 次短行动达上限：强制推进一次 清晨→上午、streak 归 0、事件 1 条",
          store3.get_data("clock", "now")
          == {"day": 1, "slot": "上午", "year_note": None, "season": None}
          and store3.get_data("clock", "brief_streak") == 0
          and len(events3) == 1
          and events3[0].get("detail")
          == "第1天 上午（连续短行动达到上限，强制推进）",
          brief({"now": store3.get_data("clock", "now"),
                 "brief": store3.get_data("clock", "brief_streak"),
                 "events": events3}))
    check("TF16 强制推进隐藏指令【时间流逝】priority=2 入池",
          any(c.get("source") == "time_flow" and c.get("kind") == "hidden"
              and c.get("priority") == 2
              and "【时间流逝】世界时间已推进至第1天 上午" in c.get("content", "")
              for c in cons3),
          brief(cons3))

    h3.next_round(4)
    h3.hook("on_player_input", h3.ctx, "我环顾四周")
    h3.hook("on_round_end", h3.ctx, "叙事", [])
    check("TF17 强制推进后下一轮重新累计 1，不重复推进",
          store3.get_data("clock", "brief_streak") == 1
          and len(store3.get_events(limit=100)) == 1
          and (store3.get_data("clock", "now") or {}).get("slot") == "上午",
          brief({"now": store3.get_data("clock", "now"),
                 "brief": store3.get_data("clock", "brief_streak"),
                 "events": store3.get_events(limit=100)}))

    h3.next_round(5)
    h3.hook("on_player_input", h3.ctx, "我环顾四周")
    brief_res = h3.execute("gen__advance_time", {"action_type": "brief"})
    check("TF18 brief 工具写 brief_streak=0、不推进、不追加事件",
          brief_res.get("advanced") is False
          and store3.get_data("clock", "brief_streak") == 0
          and len(store3.get_events(limit=100)) == 1
          and (store3.get_data("clock", "now") or {}).get("slot") == "上午",
          brief({"result": brief_res,
                 "brief": store3.get_data("clock", "brief_streak")}))
    h3.hook("on_round_end", h3.ctx, "叙事",
            [{"name": "gen__advance_time",
              "args": {"action_type": "brief"}, "result": brief_res}])
    check("TF19 brief 轮末计为本轮短行动 1（不丢本次计入）",
          store3.get_data("clock", "brief_streak") == 1
          and len(store3.get_events(limit=100)) == 1,
          brief({"brief": store3.get_data("clock", "brief_streak"),
                 "events": store3.get_events(limit=100)}))

    # 单轮护栏：同轮第二次推进报告被拒绝，不重复写
    store4 = StateStore()
    h4 = Harness(store4, TimeFlow)
    h4.next_round(1)
    h4.hook("on_new_session", h4.ctx, {})
    h4.hook("on_player_input", h4.ctx, "我环顾四周")
    first = h4.execute("gen__advance_time",
                       {"action_type": "substantial", "reason": "第一段"})
    second = h4.execute("gen__advance_time",
                        {"action_type": "substantial", "reason": "第二段"})
    check("TF20 单轮护栏：同轮第二次推进被拒、时钟只前进一时段、事件不重复",
          first.get("advanced") is True and second.get("advanced") is False
          and "单次行动最多消耗 1 时段" in str(second.get("note", ""))
          and store4.get_data("clock", "now")
          == {"day": 1, "slot": "上午", "year_note": None, "season": None}
          and len(store4.get_events(limit=100)) == 1,
          brief({"first": first, "second": second,
                 "now": store4.get_data("clock", "now"),
                 "events": store4.get_events(limit=100)}))


def test_time_flow_disabled_and_failure() -> None:
    print("-- time_flow：模块关闭 / 失败不半写 --")
    store = StateStore()
    h = Harness(store, TimeFlow)
    h.next_round(1)
    h.hook("on_new_session", h.ctx, {})
    before = h.snap()
    h.bus.disable_module("time_flow")
    h.hook("on_player_input", h.ctx, "调查房间")
    h.hook("on_round_end", h.ctx, "叙事", [])
    blocked = h.execute("gen__advance_time",
                        {"action_type": "substantial", "reason": "关闭中"})
    check("TF21 模块关闭：钩子不写、工具回不可用原文、状态快照不变",
          h.snap() == before
          and blocked == {"error": "该工具当前不可用，请继续叙事。"},
          brief({"blocked": blocked, "snap_equal": h.snap() == before}))
    h.bus.enable_module("time_flow")
    re = h.execute("gen__advance_time",
                   {"action_type": "substantial", "reason": "重新启用"})
    check("TF22 重新启用：工具恢复、读回原状态推进 清晨→上午",
          re.get("advanced") is True and store.get_data("clock", "now")
          == {"day": 1, "slot": "上午", "year_note": None, "season": None},
          brief({"result": re, "now": store.get_data("clock", "now")}))

    # 建局时已禁用：on_new_session 跳过 → 不初始化 clock.now（不留依赖空壳）
    store_d = StateStore()
    hd = Harness(store_d, TimeFlow)
    hd.next_round(1)
    hd.bus.disable_module("time_flow")
    hd.hook("on_new_session", hd.ctx, {})
    check("TF23 建局即禁用：on_new_session 不写 clock.now（无依赖空壳）",
          store_d.get_data("clock", "now") is None
          and store_d.get_data("clock", "brief_streak") is None,
          brief(store_d.get_data("clock", "now")))

    # 失败：clock.now 缺失（旧档/禁用场景）→ 工具报"时间未变化"，不半写
    store_f = StateStore()
    hf = Harness(store_f, TimeFlow)
    hf.next_round(1)
    before_f = hf.snap()
    bad = hf.execute("gen__advance_time",
                     {"action_type": "substantial", "reason": "无时钟"})
    check("TF24 clock.now 缺失：返回 时间未变化 / advanced=False，无状态半写",
          bad.get("advanced") is False and bad.get("note") == "时间未变化。"
          and hf.snap() == before_f,
          brief({"result": bad, "snap_equal": hf.snap() == before_f}))
    bad2 = hf.execute("gen__advance_time", {"action_type": "long_travel"})
    check("TF25 拒绝路径：long_travel 缺 reason 原文返回，状态不变",
          bad2.get("advanced") is False and bad2.get("rejected") is True
          and bad2.get("note")
          == "长距离移动需要叙事理由：请在 reason 中说明目的地与缘由后重新调用。"
          and hf.snap() == before_f,
          brief({"result": bad2, "snap_equal": hf.snap() == before_f}))


# ============================================================
# clue_chain
# ============================================================
def make_clue_store() -> tuple[StateStore, str]:
    store = StateStore()
    store.set_round(1)
    eid = store.create_entity("npc", {"core": {"name": "老陈"}}, source="test")
    return store, eid


def test_clue_chain_state_roundtrip() -> None:
    print("-- clue_chain：写状态 / 下一轮读回 / snapshot-restore --")
    store, eid = make_clue_store()
    h = Harness(store, ClueChain)
    h.next_round(1)
    r1 = h.execute("gen__register_clue",
                   {"name": "血迹", "content": "地板上有暗红血迹"})
    r2 = h.execute("gen__register_clue",
                   {"name": "钥匙", "content": "抽屉里一把旧钥匙",
                    "prereqs": ["血迹"], "is_counter": True,
                    "counter_layer": "undercurrent", "linked_entity": eid})
    board = store.get_data("clue", "board") or {}
    events = store.get_events(limit=100)
    check("CC01 写状态：两条线索入 board（ID/字段/前置/反线索图层/实体引用）",
          r1.get("registered") is True and r1.get("clue_id") == "clue_1"
          and r2.get("registered") is True and r2.get("clue_id") == "clue_2"
          and board.get("clue_1") == {
              "id": "clue_1", "name": "血迹", "content": "地板上有暗红血迹",
              "prereqs": [], "is_counter": False, "counter_layer": "",
              "linked_entity": "", "round": 1}
          and board.get("clue_2") == {
              "id": "clue_2", "name": "钥匙", "content": "抽屉里一把旧钥匙",
              "prereqs": ["血迹"], "is_counter": True,
              "counter_layer": "undercurrent", "linked_entity": eid,
              "round": 1},
          brief({"r1": r1, "r2": r2, "board": board}))
    check("CC02 写状态：两条线索各追加一条登记事件",
          len(events) == 2
          and [e.get("detail") for e in events]
          == ["血迹", "钥匙（反线索·undercurrent）"],
          brief(events))

    # 下一轮：on_player_input 读回 board 注入状态层；隐藏指令常驻
    h.next_round(2)
    h.asm.items.clear()
    h.hook("on_player_input", h.ctx, "我继续查看")
    cons = h.bus.arbitrate_constraints(session_id=SID)
    state_items = [i for i in h.asm.items
                   if i["layer"] == "state" and "【线索板】" in i["content"]]
    check("CC03 下一轮读回：on_player_input 注入线索板（含两条线索与前置关系）",
          len(state_items) == 1
          and "- 血迹：" in state_items[0]["content"]
          and "- 钥匙（反线索） ← 血迹：" in state_items[0]["content"]
          and state_items[0]["priority"] == 2
          and state_items[0]["source"] == "clue_chain",
          brief(state_items))
    check("CC04 下一轮读回：常驻隐藏指令登记提示 priority=4",
          any(c.get("source") == "clue_chain" and c.get("kind") == "hidden"
              and c.get("priority") == 4
              and c.get("content") == "发现或确立新线索时，在叙事中自然写清即可（后台会记录）。"
              for c in cons),
          brief(cons))

    h.hook("on_round_end", h.ctx, "叙事", [])
    check("CC05 round_end 写 world_foundation.clue_board 汇总（total/counters/round）",
          store.get_data("world_foundation", "clue_board")
          == {"total": 2, "counters": 1, "round": 2},
          brief(store.get_data("world_foundation", "clue_board")))
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("CC06 同轮重复 round_end：foundation 不变、登记事件不重复",
          store.get_data("world_foundation", "clue_board")
          == {"total": 2, "counters": 1, "round": 2}
          and len(store.get_events(limit=100)) == 2,
          brief({"foundation": store.get_data("world_foundation", "clue_board"),
                 "events": store.get_events(limit=100)}))

    # snapshot / restore
    restored = save_load(store)
    h2 = Harness(restored, ClueChain)
    h2.next_round(3)
    check("CC07 snapshot/restore 读回：board/实体/事件/类型完整",
          restored.get_data("clue", "board") == board
          and restored.get_entity(eid) is not None
          and restored.get_events(limit=100) == store.get_events(limit=100)
          and restored.get_data("world_foundation", "clue_board")
          == {"total": 2, "counters": 1, "round": 2}
          and "clue" in restored.list_types(),
          brief({"board": restored.get_data("clue", "board"),
                 "types": list(restored.list_types())}))

    h2.asm.items.clear()
    h2.hook("on_player_input", h2.ctx, "我继续查看")
    h2.bus.arbitrate_constraints(session_id=SID)
    check("CC08 restore 后新实例 on_player_input 读回旧线索板",
          any("【线索板】" in i["content"] and "血迹" in i["content"]
              and "钥匙" in i["content"] for i in h2.asm.items),
          brief(h2.asm.items))

    # restore 后继续登记：前置/实体校验读回旧状态；ID 续号 clue_3/clue_4
    r3 = h2.execute("gen__register_clue",
                    {"name": "密室", "content": "墙后有一扇暗门",
                     "prereqs": ["钥匙"], "linked_entity": eid})
    r4 = h2.execute("gen__register_clue",
                    {"name": "日记", "content": "桌上摊开的日记"})
    board2 = restored.get_data("clue", "board") or {}
    check("CC09 restore 后继续写：前置/实体校验读到旧状态，ID 续号不重",
          r3.get("registered") is True and r3.get("clue_id") == "clue_3"
          and r4.get("registered") is True and r4.get("clue_id") == "clue_4"
          and set(board2) == {"clue_1", "clue_2", "clue_3", "clue_4"}
          and len(board2) == 4
          and board2["clue_3"].get("prereqs") == ["钥匙"]
          and board2["clue_3"].get("linked_entity") == eid
          and board2["clue_1"] == board["clue_1"],
          brief({"r3": r3, "r4": r4, "board": board2}))
    check("CC10 restore 后追加事件不丢不重（旧 2 条 + 新 2 条）",
          len(restored.get_events(limit=100)) == 4
          and restored.get_events(limit=100)[:2]
          == store.get_events(limit=100),
          brief(restored.get_events(limit=100)))


def test_clue_chain_multi_write_and_failures() -> None:
    print("-- clue_chain：多次写入不丢不重 / 拒绝不半写 --")
    store, eid = make_clue_store()
    h = Harness(store, ClueChain)
    h.next_round(1)
    a = h.execute("gen__register_clue", {"name": "A"})
    b = h.execute("gen__register_clue", {"name": "B"})
    before = h.snap()
    c = h.execute("gen__register_clue", {"name": "C"})
    check("CC11 单轮上限（2）拒绝原文 + 不半写",
          a.get("registered") is True and b.get("registered") is True
          and c.get("registered") is False
          and c.get("error") == "本轮线索登记已达上限（2），请勿一次倾倒过多线索。"
          and h.snap() == before,
          brief({"c": c, "snap_equal": h.snap() == before}))

    h.next_round(2)
    d = h.execute("gen__register_clue", {"name": "D", "prereqs": ["A"]})
    check("CC12 跨轮继续登记 D（clue_3）；前置校验读到上一轮状态",
          d.get("registered") is True and d.get("clue_id") == "clue_3",
          brief(d))

    before2 = h.snap()
    e = h.execute("gen__register_clue", {"name": "E", "prereqs": ["不存在"]})
    check("CC13 前置线索缺失拒绝原文 + 不半写（known_clues 读回 board）",
          e.get("registered") is False
          and e.get("error")
          == "前置线索尚未登记：不存在。线索网只能从已发现节点生长。"
          and e.get("known_clues") == ["A", "B", "D"]
          and h.snap() == before2,
          brief({"e": e, "snap_equal": h.snap() == before2}))

    f = h.execute("gen__register_clue", {"name": "F", "linked_entity": "npc_999"})
    check("CC14 实体引用冲突拒绝原文 + 不半写",
          f.get("registered") is False
          and f.get("error") == "引用冲突：实体 npc_999 未注册。"
          and h.snap() == before2,
          brief({"f": f, "snap_equal": h.snap() == before2}))

    g = h.execute("gen__register_clue",
                  {"name": "G", "linked_entity": eid, "is_counter": True})
    board = store.get_data("clue", "board") or {}
    events = store.get_events(limit=100)
    check("CC15 第 2 轮第二笔成功 clue_4；反线索未给 layer 时回落 mislead",
          g.get("registered") is True and g.get("clue_id") == "clue_4"
          and board.get("clue_4", {}).get("counter_layer") == "mislead"
          and board.get("clue_4", {}).get("is_counter") is True
          and board.get("clue_4", {}).get("linked_entity") == eid,
          brief({"g": g, "clue_4": board.get("clue_4")}))
    check("CC16 多次写入不丢不重：4 条不同 ID/名称、恰好 4 条登记事件",
          set(board) == {"clue_1", "clue_2", "clue_3", "clue_4"}
          and [board[k].get("name") for k in sorted(board)]
          == ["A", "B", "D", "G"]
          and len(events) == 4
          and [ev.get("detail") for ev in events]
          == ["A", "B", "D", "G（反线索·mislead）"],
          brief({"board": board, "events": events}))


def test_clue_chain_disabled() -> None:
    print("-- clue_chain：模块关闭不写、不留空壳 --")
    store, eid = make_clue_store()
    h = Harness(store, ClueChain)
    h.next_round(1)
    h.execute("gen__register_clue", {"name": "线索一"})
    before = h.snap()
    h.bus.disable_module("clue_chain")
    h.asm.items.clear()
    h.hook("on_player_input", h.ctx, "我看看四周")
    h.hook("on_round_end", h.ctx, "叙事", [])
    cons = h.bus.arbitrate_constraints(session_id=SID)
    blocked = h.execute("gen__register_clue", {"name": "线索二"})
    check("CC17 关闭后：不注入线索板/不写 clue_board/工具回不可用原文/原状态保留",
          h.asm.items == [] and cons == []
          and store.get_data("world_foundation", "clue_board") is None
          and blocked == {"error": "该工具当前不可用，请继续叙事。"}
          and h.snap() == before
          and len(store.get_data("clue", "board") or {}) == 1,
          brief({"asm": h.asm.items, "blocked": blocked,
                 "snap_equal": h.snap() == before}))
    h.bus.enable_module("clue_chain")
    re = h.execute("gen__register_clue", {"name": "线索二"})
    check("CC18 重新启用：工具恢复并读到旧 board 续号 clue_2",
          re.get("registered") is True and re.get("clue_id") == "clue_2"
          and len(store.get_data("clue", "board") or {}) == 2,
          brief(re))

    # 建局即禁用：round_end 不产生 clue_board 空壳
    store2, _eid2 = make_clue_store()
    h2 = Harness(store2, ClueChain)
    h2.next_round(1)
    h2.bus.disable_module("clue_chain")
    h2.hook("on_round_end", h2.ctx, "叙事", [])
    check("CC19 建局即禁用：round_end 不产生 clue_board 空壳",
          store2.get_data("world_foundation", "clue_board") is None
          and store2.get_data("clue", "board") is None,
          brief(store2.get_data("world_foundation", "clue_board")))


# ============================================================
# contact_log
# ============================================================
def make_contact_store() -> tuple[StateStore, dict]:
    store = StateStore()
    store.set_round(1)
    store.register_type("clock", version=1, description="时钟（测试）")
    store.set_data("clock", "now",
                   {"day": 1, "slot": "上午", "year_note": None, "season": None},
                   source="test")
    ids = {
        "pc": store.create_entity("pc", {"core": {"name": "调查员"}}, source="test"),
        "npc": store.create_entity("npc", {"core": {"name": "老陈"}}, source="test"),
        "item": store.create_entity("item", {"core": {"name": "手电"}}, source="test"),
    }
    return store, ids


def test_contact_log_state_roundtrip() -> None:
    print("-- contact_log：写状态 / 下一轮读回 / snapshot-restore --")
    store, ids = make_contact_store()
    h = Harness(store, ContactLog)
    h.next_round(1)
    h.hook("on_round_end", h.ctx, "叙事", [
        {"name": "gen__register_entity", "args": {"name": "老陈"},
         "result": {"entity_id": ids["npc"]}},
        {"name": "gen__register_entity", "args": {"name": "老陈"},
         "result": {"entity_id": ids["npc"]}},
        {"name": "gen__update_npc_state", "args": {"npc_id": ids["npc"]},
         "result": {"updated": True}},
    ])
    when = ui_time_line({"day": 1, "slot": "上午",
                         "year_note": None, "season": None})
    log = store.get_data("contact_log", "log")
    check("CL01 首轮写接触日志：同轮同实体合并 how、重复工具不重复、时间戳同源",
          isinstance(log, list) and len(log) == 1
          and log[0] == {
              "round": 1, "time": when, "who": "调查员",
              "what_id": ids["npc"], "what": "老陈",
              "how": ["gen__register_entity", "gen__update_npc_state"]},
          brief({"log": log, "when": when}))
    tags = [t["tag"] for t in store.get_tags(ids["npc"])]
    check("CL02 首次接触给真实实体打「已接触」标签一次",
          tags == ["已接触"],
          brief(store.get_tags(ids["npc"])))

    # 下一轮：模块读回旧 log 追加，不覆盖
    h.next_round(2)
    h.hook("on_round_end", h.ctx, "叙事", [
        {"name": "gen__acquire_item", "args": {"item_name": "手电"},
         "result": {"entity_id": ids["item"]}},
    ])
    log2 = store.get_data("contact_log", "log")
    check("CL03 下一轮读回旧日志并追加第 2 条（旧条目不丢不改）",
          isinstance(log2, list) and len(log2) == 2
          and log2[0] == log[0]
          and log2[1] == {
              "round": 2, "time": when, "who": "调查员",
              "what_id": ids["item"], "what": "手电",
              "how": ["gen__acquire_item"]},
          brief(log2))
    check("CL04 第 2 轮新实体打标签、旧实体标签不重复",
          sorted(store.entities_with_tag("已接触"))
          == sorted([ids["npc"], ids["item"]])
          and [t["tag"] for t in store.get_tags(ids["item"])] == ["已接触"]
          and [t["tag"] for t in store.get_tags(ids["npc"])] == ["已接触"],
          brief({"tagged": store.entities_with_tag("已接触"),
                 "npc_tags": store.get_tags(ids["npc"])}))

    # snapshot / restore
    restored = save_load(store)
    h2 = Harness(restored, ContactLog)
    h2.next_round(3)
    check("CL05 snapshot/restore 读回：log/已接触标签/类型完整",
          restored.get_data("contact_log", "log") == log2
          and sorted(restored.entities_with_tag("已接触"))
          == sorted([ids["npc"], ids["item"]])
          and "contact_log" in restored.list_types(),
          brief({"log": restored.get_data("contact_log", "log"),
                 "tagged": restored.entities_with_tag("已接触"),
                 "types": list(restored.list_types())}))

    # restore 后下一轮继续读回追加（读的是恢复后的 log）
    h2.hook("on_round_end", h2.ctx, "叙事", [
        {"name": "gen__update_npc_state", "args": {"npc_id": ids["npc"]},
         "result": {"updated": True}},
    ])
    log3 = restored.get_data("contact_log", "log")
    check("CL06 restore 后新实例下一轮读回并追加第 3 条",
          isinstance(log3, list) and len(log3) == 3
          and log3[:2] == log2
          and log3[2] == {
              "round": 3, "time": when, "who": "调查员",
              "what_id": ids["npc"], "what": "老陈",
              "how": ["gen__update_npc_state"]},
          brief(log3))
    check("CL07 restore 后已接触标签仍每实体仅 1 个",
          [t["tag"] for t in restored.get_tags(ids["npc"])] == ["已接触"]
          and [t["tag"] for t in restored.get_tags(ids["item"])] == ["已接触"],
          brief({"npc": restored.get_tags(ids["npc"]),
                 "item": restored.get_tags(ids["item"])}))


def test_contact_log_multi_and_rejections() -> None:
    print("-- contact_log：拒绝形态 / 多轮多实体不丢不重 / 零注入零工具 --")
    store, ids = make_contact_store()
    h = Harness(store, ContactLog)
    h.next_round(1)
    check("CL08 设计边界：不注册任何工具（对 AI 零工具）",
          h.gateway.list_tools() == [], brief(h.gateway.list_tools()))

    # 拒绝形态 / 非白名单工具全部跳过
    h.hook("on_round_end", h.ctx, "叙事", [
        {"name": "gen__register_entity", "args": {"name": "幽灵"},
         "result": {"allowed": False}},
        {"name": "gen__acquire_item", "args": {"item_name": "幽灵"},
         "result": {"allowed": False}},
        {"name": "gen__register_content", "args": {"entity_id": ids["npc"]},
         "result": {"allowed": False}},
        {"name": "gen__update_npc_state", "args": {"npc_id": ids["npc"]},
         "result": {"updated": False}},
        {"name": "gen__update_npc_state", "args": {"npc_id": ids["npc"]},
         "result": {"updated": True, "error": "拒绝"}},
        {"name": "trunk__add_possession", "args": {"name": "手电"},
         "result": {"error": "拒绝"}},
        {"name": "gen__register_clue", "args": {"name": "线索"},
         "result": {"registered": True}},
    ])
    check("CL09 拒绝形态/非白名单工具全部跳过：不写日志、不打标签",
          store.get_data("contact_log", "log") is None
          and store.entities_with_tag("已接触") == [],
          brief({"log": store.get_data("contact_log", "log"),
                 "tagged": store.entities_with_tag("已接触")}))

    # 无 tool_calls：早退，不写空日志
    before_empty = h.snap()
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("CL10 无 tool_calls：不写空日志、状态不变",
          store.get_data("contact_log", "log") is None
          and h.snap() == before_empty,
          brief({"snap_equal": h.snap() == before_empty}))

    # 同轮多工具合并 / 多实体 / 不存在的实体只记 log 不打标签
    h.next_round(2)
    h.hook("on_round_end", h.ctx, "叙事", [
        {"name": "gen__register_entity", "args": {"name": "老陈"},
         "result": {"entity_id": ids["npc"]}},
        {"name": "gen__register_entity", "args": {"name": "老陈"},
         "result": {"entity_id": ids["npc"]}},
        {"name": "gen__acquire_item", "args": {"item_name": "手电"},
         "result": {"entity_id": ids["item"]}},
        {"name": "gen__acquire_item", "args": {"item_name": "手电"},
         "result": {"entity_id": ids["item"]}},
        {"name": "trunk__add_possession", "args": {"name": "手电"},
         "result": {}},
        {"name": "gen__acquire_item", "args": {"item_name": "幽灵物品"},
         "result": {"entity_id": "item_999"}},
    ])
    log = store.get_data("contact_log", "log") or []
    by_key = {(entry["what_id"], entry["what"]): entry for entry in log}
    check("CL11 同轮多实体各 1 条：同工具重复不重复、跨工具合并进 how",
          len(log) == 3
          and all(e["round"] == 2 for e in log)
          and by_key.get((ids["npc"], "老陈"), {}).get("how")
          == ["gen__register_entity"]
          and by_key.get((ids["item"], "手电"), {}).get("how")
          == ["gen__acquire_item", "trunk__add_possession"],
          brief(log))
    check("CL12 不存在的实体（item_999）只记 log、不打「已接触」标签",
          by_key.get(("item_999", "幽灵物品"), {}).get("how")
          == ["gen__acquire_item"]
          and sorted(store.entities_with_tag("已接触"))
          == sorted([ids["npc"], ids["item"]])
          and store.get_tags("item_999") == [],
          brief({"log_entry": by_key.get(("item_999", "幽灵物品")),
                 "tagged": store.entities_with_tag("已接触")}))

    # 下一轮同实体再记 1 条（跨轮不合并），标签仍不重复
    h.next_round(3)
    h.hook("on_round_end", h.ctx, "叙事", [
        {"name": "gen__update_npc_state", "args": {"npc_id": ids["npc"]},
         "result": {"updated": True}},
    ])
    log3 = store.get_data("contact_log", "log") or []
    check("CL13 跨轮同实体追加新条目（不覆盖旧轮），标签仍仅 1 个",
          len(log3) == 4
          and log3[:3] == log
          and log3[3] == {
              "round": 3, "time": ui_time_line(
                  {"day": 1, "slot": "上午",
                   "year_note": None, "season": None}),
              "who": "调查员", "what_id": ids["npc"], "what": "老陈",
              "how": ["gen__update_npc_state"]}
          and [t["tag"] for t in store.get_tags(ids["npc"])] == ["已接触"],
          brief(log3))

    # 零注入边界：on_player_input / 模块钩子不向 AI 注入任何内容
    h.asm.items.clear()
    h.hook("on_player_input", h.ctx, "我触碰了老陈的手电")
    cons = h.bus.arbitrate_constraints(session_id=SID)
    check("CL14 设计边界：on_player_input 零注入、零约束（对 AI 不可感知）",
          h.asm.items == [] and cons == [],
          brief({"asm": h.asm.items, "cons": cons}))


def test_contact_log_disabled() -> None:
    print("-- contact_log：模块关闭不写、重新启用恢复 --")
    store, ids = make_contact_store()
    h = Harness(store, ContactLog)
    h.next_round(1)
    before = h.snap()
    h.bus.disable_module("contact_log")
    h.hook("on_round_end", h.ctx, "叙事", [
        {"name": "gen__register_entity", "args": {"name": "老陈"},
         "result": {"entity_id": ids["npc"]}},
    ])
    check("CL15 模块关闭：不写接触日志、不打已接触标签、状态快照不变",
          store.get_data("contact_log", "log") is None
          and store.entities_with_tag("已接触") == []
          and h.snap() == before,
          brief({"log": store.get_data("contact_log", "log"),
                 "tagged": store.entities_with_tag("已接触"),
                 "snap_equal": h.snap() == before}))
    h.bus.enable_module("contact_log")
    h.hook("on_round_end", h.ctx, "叙事", [
        {"name": "gen__register_entity", "args": {"name": "老陈"},
         "result": {"entity_id": ids["npc"]}},
    ])
    log = store.get_data("contact_log", "log")
    check("CL16 重新启用：恢复记录并打标签",
          isinstance(log, list) and len(log) == 1
          and log[0].get("what_id") == ids["npc"]
          and store.entities_with_tag("已接触") == [ids["npc"]],
          brief(store.get_data("contact_log", "log")))


# ============================================================
# world_update
# ============================================================
def make_world_store(round_no: int = 5, log: list[dict] | None = None,
                     cursor: int | None = None) -> StateStore:
    store = StateStore()
    store.register_type("imprint", version=1, description="imprint（测试）")
    store.set_round(round_no)
    if log is not None:
        store.set_data("imprint", "log", log, source="test")
    if cursor is not None:
        store.set_data("world_foundation", "world_update_cursor", cursor,
                       source="test")
    return store


def test_world_update_state_roundtrip() -> None:
    print("-- world_update：写状态 / 下一轮读回 / snapshot-restore --")
    seed_log = [
        {"round": 3, "action": "推门", "place": "书房"},
        {"round": 4, "action": "翻找", "place": "书房"},
        {"round": 5, "action": "阅读", "place": "走廊"},
    ]
    store = make_world_store(5, seed_log)
    h = Harness(store, WorldUpdate)
    h.next_round(5)
    h.hook("on_round_end", h.ctx, "叙事", [])
    exp5 = expected_world_summary(5, seed_log)
    check("WU01 写状态：第 5 轮压缩 imprint 写 world_update:5 + cursor=5（layer=global）",
          store.get_data("world_foundation", "world_update:5")
          == {"summary": exp5, "cursor": 5}
          and store.get_data("world_foundation", "world_update_cursor") == 5
          and store.get_foundation_layer("world_update:5") == "global"
          and store.get_foundation_layer("world_update_cursor") == "global"
          and exp5 == "至第5轮：书房：推门、翻找（共2条）；走廊：阅读（共1条）",
          brief({"summary": store.get_data("world_foundation", "world_update:5"),
                 "expected": exp5}))

    # 第 6 轮（非 interval）不写
    h.next_round(6)
    log_6 = seed_log + [{"round": 6, "action": "观察", "place": "书房"}]
    store.set_data("imprint", "log", log_6, source="test")
    before6 = h.snap()
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("WU02 下一轮读回：非 interval 轮（6）不写、cursor 保持 5、状态不变",
          store.get_data("world_foundation", "world_update:6") is None
          and store.get_data("world_foundation", "world_update_cursor") == 5
          and h.snap() == before6,
          brief({"cursor": store.get_data("world_foundation", "world_update_cursor"),
                 "snap_equal": h.snap() == before6}))

    # 第 10 轮：只压 cursor 之后（6/8/10），旧摘要保留
    new_entries = [
        {"round": 6, "action": "观察", "place": "书房"},
        {"round": 8, "action": "交谈", "place": "走廊"},
        {"round": 10, "action": "推门", "place": "书房"},
    ]
    store.set_data("imprint", "log", seed_log + new_entries, source="test")
    h.next_round(10)
    h.hook("on_round_end", h.ctx, "叙事", [])
    exp10 = expected_world_summary(10, new_entries)
    check("WU03 下一 interval 轮：读回 cursor=5 只压 >5 的印记，写 world_update:10 + cursor=10",
          store.get_data("world_foundation", "world_update:10")
          == {"summary": exp10, "cursor": 10}
          and store.get_data("world_foundation", "world_update_cursor") == 10
          and store.get_data("world_foundation", "world_update:5")
          == {"summary": exp5, "cursor": 5},
          brief({"world_update:10": store.get_data(
              "world_foundation", "world_update:10"), "expected": exp10}))

    before_rep = h.snap()
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("WU04 同轮重复钩子：cursor 已到 10 → 无 recent，不重写不重复",
          h.snap() == before_rep,
          brief({"snap_equal": h.snap() == before_rep}))

    # snapshot / restore
    restored = save_load(store)
    check("WU05 snapshot/restore 读回：两份摘要/cursor/类型完整",
          restored.get_data("world_foundation", "world_update:5")
          == {"summary": exp5, "cursor": 5}
          and restored.get_data("world_foundation", "world_update:10")
          == {"summary": exp10, "cursor": 10}
          and restored.get_data("world_foundation", "world_update_cursor") == 10
          and "imprint" in restored.list_types(),
          brief({"cursor": restored.get_data(
              "world_foundation", "world_update_cursor"),
              "types": list(restored.list_types())}))
    h2 = Harness(restored, WorldUpdate)
    h2.next_round(15)
    more = [
        {"round": 11, "action": "调查", "place": "走廊"},
        {"round": 15, "action": "翻找", "place": "书房"},
    ]
    restored.set_data("imprint", "log", seed_log + new_entries + more,
                      source="test")
    h2.hook("on_round_end", h2.ctx, "叙事", [])
    exp15 = expected_world_summary(15, more)
    check("WU06 restore 后新实例读回 cursor=10 继续增量（只压 11/15），三份摘要不丢不重",
          restored.get_data("world_foundation", "world_update:15")
          == {"summary": exp15, "cursor": 15}
          and restored.get_data("world_foundation", "world_update_cursor") == 15
          and restored.get_data("world_foundation", "world_update:5")
          == {"summary": exp5, "cursor": 5}
          and restored.get_data("world_foundation", "world_update:10")
          == {"summary": exp10, "cursor": 10}
          and "调查" in exp15 and "翻找" in exp15,
          brief({"world_update:15": restored.get_data(
              "world_foundation", "world_update:15"), "expected": exp15}))


def test_world_update_multi_and_failures() -> None:
    print("-- world_update：无新增 / 禁用 / 依赖禁用 --")
    seed_log = [{"round": 3, "action": "旧事", "place": "旧地"}]
    store = make_world_store(5, seed_log, cursor=3)
    h = Harness(store, WorldUpdate)
    h.next_round(5)
    before = h.snap()
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("WU07 无新增（全部 <= cursor）：不写 key、不半写、cursor 不变",
          store.get_data("world_foundation", "world_update:5") is None
          and store.get_data("world_foundation", "world_update_cursor") == 3
          and h.snap() == before,
          brief({"snap_equal": h.snap() == before}))

    # 无 imprint 数据（依赖禁用/无数据）：静默跳过、无异常
    store2 = StateStore()
    store2.set_round(5)
    h2 = Harness(store2, WorldUpdate)
    h2.next_round(5)
    h2.hook("on_round_end", h2.ctx, "叙事", [])
    health2 = h2.bus.get_health_report().get("world_update", {})
    check("WU08 无 imprint 数据（类型/日志缺失）：静默跳过、无异常、无 key、模块仍可用",
          store2.get_data("world_foundation", "world_update:5") is None
          and store2.get_data("world_foundation", "world_update_cursor") is None
          and health2.get("available") is True
          and health2.get("fail_count") == 0,
          brief(health2))

    # 模块关闭
    store3 = make_world_store(5, [{"round": 5, "action": "事", "place": "地"}],
                               cursor=0)
    h3 = Harness(store3, WorldUpdate)
    h3.next_round(5)
    h3.bus.disable_module("world_update")
    before3 = h3.snap()
    h3.hook("on_round_end", h3.ctx, "叙事", [])
    check("WU09 模块关闭：不写 foundation/cursor、状态快照不变",
          store3.get_data("world_foundation", "world_update:5") is None
          and store3.get_data("world_foundation", "world_update_cursor") == 0
          and h3.snap() == before3,
          brief({"cursor": store3.get_data(
              "world_foundation", "world_update_cursor"),
              "snap_equal": h3.snap() == before3}))
    h3.bus.enable_module("world_update")
    h3.hook("on_round_end", h3.ctx, "叙事", [])
    check("WU10 重新启用：读回 imprint 数据并写入 world_update:5/cursor=5",
          store3.get_data("world_foundation", "world_update:5")
          == {"summary": "至第5轮：地：事（共1条）", "cursor": 5}
          and store3.get_data("world_foundation", "world_update_cursor") == 5,
          brief(store3.get_data("world_foundation", "world_update:5")))

    # 软依赖 player_imprint 禁用且无新印记：静默跳过、world_update 仍可用
    store4 = StateStore()
    store4.register_type("imprint", version=1, description="imprint（测试）")
    store4.set_round(5)
    store4.set_data("imprint", "log", [], source="test")
    h4 = Harness(store4, WorldUpdate)
    h4.next_round(5)
    h4.bus.register(PlayerImprint())
    h4.bus.disable_module("player_imprint")
    h4.hook("on_round_end", h4.ctx, "叙事", [])
    health4 = h4.bus.get_health_report().get("world_update", {})
    check("WU11 依赖 player_imprint 禁用且无新印记：静默跳过、不半写、world_update 仍可用",
          store4.get_data("world_foundation", "world_update:5") is None
          and store4.get_data("world_foundation", "world_update_cursor") is None
          and health4.get("available") is True
          and health4.get("fail_count") == 0,
          brief(health4))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("核心22 状态往返-A1（time_flow / clue_chain / contact_log / world_update）：")
    test_time_flow_state_roundtrip()
    test_time_flow_multi_write()
    test_time_flow_disabled_and_failure()
    test_clue_chain_state_roundtrip()
    test_clue_chain_multi_write_and_failures()
    test_clue_chain_disabled()
    test_contact_log_state_roundtrip()
    test_contact_log_multi_and_rejections()
    test_contact_log_disabled()
    test_world_update_state_roundtrip()
    test_world_update_multi_and_failures()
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
