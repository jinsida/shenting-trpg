# -*- coding: utf-8 -*-
"""核心22 状态往返-A2：module_config_parser / player_imprint / npc_behavior / social_rapport
================================================================================


覆盖（每个模块）
----------------
- 写状态 → 下一轮 / 再次读回（模块自己或既定消费者经 ctx.state 读回，不是只读旁路）；
- StateStore.snapshot → JSON 序列化 → 新 StateStore.restore → 再读回 / 继续写；
- 多次写入不丢不重（连续轮次 / 重复写覆盖不新增 / 同键去重）；
- 模块关闭（总线禁用后钩子不写、工具门禁回原文、不重新启用前无新状态）与
  可验证的失败路径（引用冲突/空输入/加载失败不半写、状态快照不变）。

本轮只新增测试，不改产品/提示词/默认；发现真实缺陷只记录失败原文，不顺手修。

运行：``python -X utf8 -B tests/test_core22_state_roundtrip_a2.py``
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
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
os.environ.pop("NPC_BEHAVIOR_UNLOCK", None)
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
from coc.module_config_parser import ModuleConfigParser  # noqa: E402
from coc.theme_consistency import ThemeConsistency  # noqa: E402
from coc.player_imprint import PlayerImprint  # noqa: E402
from coc.npc_behavior import NpcBehavior  # noqa: E402
from coc.social_rapport import SocialRapport  # noqa: E402
from coc import attr_gate  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SID = "s-core22-roundtrip-a2"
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
# module_config_parser
# ============================================================
def sandbox_expected() -> tuple[dict, dict]:
    """按当前沙盒配置文件推导应落库的 module_config / time_start。"""
    with open(config.SANDBOX_CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    module_config = {
        "name": cfg["name"], "tone": cfg["tone"],
        "atmosphere_word": cfg.get("atmosphere_word", ""),
        "era": cfg.get("era", ""), "region": cfg.get("region", ""),
        "world_setting": cfg.get("world_setting", ""),
    }
    time_start = {"slot": (cfg.get("time") or {}).get("start_slot", "")}
    return module_config, time_start


def test_module_config_parser_state_roundtrip() -> None:
    print("-- module_config_parser：新局写状态 / 下一轮读回 / snapshot-restore --")
    exp_cfg, exp_time = sandbox_expected()
    store = StateStore()
    h = Harness(store, ModuleConfigParser)
    h.next_round(1)
    h.hook("on_new_session", h.ctx, {})
    cons = h.bus.arbitrate_constraints(session_id=SID)
    mc = store.get_data("world_foundation", "module_config")
    ts = store.get_data("world_foundation", "time_start")
    check("MC01 写状态：module_config(global)/time_start(module) 与沙盒配置一致",
          mc == exp_cfg and ts == exp_time
          and store.get_foundation_layer("module_config") == "global"
          and store.get_foundation_layer("time_start") == "module"
          and ts == {"slot": "上午"}
          and mc.get("tone") == "常规"
          and mc.get("atmosphere_word") == "平静水面下的暗涌",
          brief({"module_config": mc, "time_start": ts,
                 "layers": {"module_config": store.get_foundation_layer("module_config"),
                            "time_start": store.get_foundation_layer("time_start")}}))
    check("MC02 新局注入基调隐藏指令 p1（本局叙事基调：常规。）",
          any(c.get("source") == "module_config_parser" and c.get("kind") == "hidden"
              and c.get("priority") == 1
              and c.get("content") == "本局叙事基调：常规。" for c in cons),
          brief(cons))

    # 下一轮：on_player_input 冷加载配置 → tone_floating ≥2 注入 p2（读配置不写状态）
    h.next_round(2)
    h.hook("on_player_input", h.ctx, "我看看四周")
    cons2 = h.bus.arbitrate_constraints(session_id=SID)
    check("MC03 下一轮读回：on_player_input 读配置并注入浮动基调 p2",
          len(cons2) == 1
          and cons2[0].get("source") == "module_config_parser"
          and cons2[0].get("kind") == "hidden"
          and cons2[0].get("priority") == 2
          and cons2[0].get("content") == "叙事基调：常规（浮动范围：['常规', '诡异']）",
          brief(cons2))
    h.next_round(3)
    before = h.snap()
    h.hook("on_player_input", h.ctx, "继续查看")
    check("MC04 下一轮不重写地基（on_player_input 只读配置），状态快照不变",
          h.snap() == before,
          brief({"snap_equal": h.snap() == before}))
    h.bus.arbitrate_constraints(session_id=SID)  # 消费本轮 p2，避免污染后续断言

    # 既定消费者读回：theme_consistency 从 world_foundation.module_config 读氛围词
    ht = Harness(store, ThemeConsistency)
    ht.next_round(3)
    ht.hook("on_new_session", ht.ctx, {})
    cons_t = ht.bus.arbitrate_constraints(session_id=SID)
    check("MC05 状态被消费者读回：theme_consistency 读 atmosphere_word 并注入 p2",
          any(c.get("source") == "theme_consistency" and c.get("kind") == "hidden"
              and c.get("priority") == 2
              and c.get("content") == "本局氛围词：平静水面下的暗涌。让叙事自然贴近这一氛围。"
              for c in cons_t),
          brief(cons_t))

    # snapshot / restore
    restored = save_load(store)
    check("MC06 snapshot/restore 读回：module_config/time_start/layers 完整",
          restored.get_data("world_foundation", "module_config") == exp_cfg
          and restored.get_data("world_foundation", "time_start") == exp_time
          and restored.get_foundation_layer("module_config") == "global"
          and restored.get_foundation_layer("time_start") == "module",
          brief({"module_config": restored.get_data("world_foundation", "module_config"),
                 "time_start": restored.get_data("world_foundation", "time_start")}))

    h2 = Harness(restored, ModuleConfigParser)
    h2.next_round(4)
    h2.hook("on_player_input", h2.ctx, "恢复后继续")
    cons_r = h2.bus.arbitrate_constraints(session_id=SID)
    check("MC07 restore 后新实例不重放 on_new_session（无 p1），地基保持旧值并注入 config p2",
          restored.get_data("world_foundation", "module_config") == exp_cfg
          and restored.get_data("world_foundation", "time_start") == exp_time
          and not any(c.get("priority") == 1 for c in cons_r)
          and any(c.get("source") == "module_config_parser" and c.get("priority") == 2
                  and "浮动范围" in c.get("content", "") for c in cons_r),
          brief({"constraints": cons_r,
                 "module_config": restored.get_data("world_foundation", "module_config")}))

    ht2 = Harness(restored, ThemeConsistency)
    ht2.next_round(5)
    ht2.hook("on_new_session", ht2.ctx, {})
    cons_t2 = ht2.bus.arbitrate_constraints(session_id=SID)
    check("MC08 restore 后消费者仍读到旧 module_config 氛围词",
          any(c.get("source") == "theme_consistency"
              and "本局氛围词：平静水面下的暗涌。" in c.get("content", "")
              for c in cons_t2),
          brief(cons_t2))

    # 多次写入：重复 on_new_session 覆盖同键不新增
    store_m = StateStore()
    hm = Harness(store_m, ModuleConfigParser)
    hm.next_round(1)
    hm.hook("on_new_session", hm.ctx, {})
    first_cfg = store_m.get_data("world_foundation", "module_config")
    first_time = store_m.get_data("world_foundation", "time_start")
    hm.hook("on_new_session", hm.ctx, {})
    found = store_m.list_foundation()
    check("MC09 重复 on_new_session：同键覆盖不新增（地基恰为两键、值不变）",
          set(found) == {"module_config", "time_start"} and len(found) == 2
          and store_m.get_data("world_foundation", "module_config") == first_cfg
          and store_m.get_data("world_foundation", "time_start") == first_time,
          brief(found))


def test_module_config_parser_disabled_and_failure() -> None:
    print("-- module_config_parser：模块关闭 / 配置加载失败不半写 --")
    # 建局即禁用：on_new_session 不写地基、不注入基调
    store = StateStore()
    h = Harness(store, ModuleConfigParser)
    h.next_round(1)
    h.bus.disable_module("module_config_parser")
    h.hook("on_new_session", h.ctx, {})
    cons = h.bus.arbitrate_constraints(session_id=SID)
    check("MC10 模块关闭：on_new_session 不写两键、不注入 p1（无依赖空壳）",
          store.list_foundation() == {} and cons == []
          and store.get_data("world_foundation", "module_config") is None
          and store.get_data("world_foundation", "time_start") is None,
          brief({"foundation": store.list_foundation(), "constraints": cons}))
    before = h.snap()
    h.hook("on_player_input", h.ctx, "关闭中")
    cons2 = h.bus.arbitrate_constraints(session_id=SID)
    check("MC11 关闭后 on_player_input 不冷加载、不注入 p2、状态不变",
          cons2 == [] and h.snap() == before,
          brief({"constraints": cons2, "snap_equal": h.snap() == before}))
    h.bus.enable_module("module_config_parser")
    h.hook("on_new_session", h.ctx, {})
    cons3 = h.bus.arbitrate_constraints(session_id=SID)
    check("MC12 重新启用：on_new_session 恢复写两键 + 注入 p1",
          set(store.list_foundation()) == {"module_config", "time_start"}
          and any(c.get("source") == "module_config_parser" and c.get("priority") == 1
                  for c in cons3),
          brief({"foundation": store.list_foundation(), "constraints": cons3}))

    # 失败 1：配置文件不存在 → 钩子异常被总线降级，不半写、不注入
    store_f = StateStore()
    hf = Harness(store_f, ModuleConfigParser)
    hf.next_round(1)
    hf.module.config_path = str(ROOT / "scenarios" / "__missing_module_config__.json")
    hf.hook("on_new_session", hf.ctx, {})
    health = hf.bus.get_health_report().get("module_config_parser", {})
    cons_f = hf.bus.arbitrate_constraints(session_id=SID)
    check("MC13 配置加载失败：两键均未写、不注入基调、总线记不可用（不半写）",
          store_f.list_foundation() == {} and cons_f == []
          and health.get("available") is False and health.get("fail_count") == 1,
          brief({"foundation": store_f.list_foundation(),
                 "constraints": cons_f, "health": health}))

    # 失败 2：schema 校验失败 → ValueError 原文，config 不置（不产生半配置）
    bad_cfg = {"module_id": "broken"}  # 缺 name/tone 两个 required
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json",
                                         delete=False) as f:
            json.dump(bad_cfg, f, ensure_ascii=False)
            tmp_path = f.name
        m = ModuleConfigParser()
        raised = None
        try:
            m.load_config(tmp_path)
        except ValueError as e:
            raised = str(e)
        check("MC14 schema 校验失败：抛 ValueError「模组配置校验失败：…」且不置 config",
              raised is not None and raised.startswith("模组配置校验失败：")
              and m.config is None,
              brief({"raised": raised, "config": m.config}))
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


# ============================================================
# player_imprint
# ============================================================
def test_player_imprint_state_roundtrip() -> None:
    print("-- player_imprint：写状态 / 下一轮读回 / snapshot-restore --")
    store = StateStore()
    h = Harness(store, PlayerImprint)
    h.next_round(1)
    eid_old = store.create_entity("npc", {"core": {"name": "老陈"}}, source="test")
    store.add_tag(eid_old, "关键人物", source="test")
    store.create_entity("npc", {"core": {"name": "小周"}}, source="test")

    r1 = h.execute("gen__log_imprint",
                   {"action": "烧毁旧宅", "target": "老宅", "place": "客厅",
                    "intent": "有意"})
    log1 = store.get_data("imprint", "log")
    check("PI01 写状态：高重要性印记入 log、counter=1、写地基 imprint:1(global)",
          r1.get("logged") is True and r1.get("importance") == "高"
          and r1.get("note") == "印记已记录（重要性：高）。世界已记住这一行为（写入地基，不随老化删除）。"
          and store.get_data("imprint", "counter") == 1
          and log1 == [{"id": 1, "round": 1, "actor": "PC", "action": "烧毁旧宅",
                        "target": "老宅", "place": "客厅", "intent": "有意",
                        "importance": "高", "importance_tags": []}]
          and store.get_data("world_foundation", "imprint:1")
          == {"round": 1, "action": "烧毁旧宅", "target": "老宅", "place": "客厅"}
          and store.get_foundation_layer("imprint:1") == "global",
          brief({"r1": r1, "log": log1,
                 "counter": store.get_data("imprint", "counter"),
                 "foundation": store.get_data("world_foundation", "imprint:1")}))

    r2 = h.execute("gen__log_imprint",
                   {"action": "推门", "target": "老陈", "intent": "有意"})
    r3 = h.execute("gen__log_imprint",
                   {"action": "推门", "target": "小周", "intent": "有意"})
    r4 = h.execute("gen__log_imprint",
                   {"action": "推门", "target": "无此人物", "intent": "有意"})
    log2 = store.get_data("imprint", "log")
    check("PI02 多次写入不丢不重：4 条 ID 连续唯一、重要性按规则（高/中高/中/低）、仅高写地基",
          [e["id"] for e in log2] == [1, 2, 3, 4]
          and [e["importance"] for e in log2] == ["高", "中高", "中", "低"]
          and [e["action"] for e in log2] == ["烧毁旧宅", "推门", "推门", "推门"]
          and r2.get("importance") == "中高" and r3.get("importance") == "中"
          and r4.get("importance") == "低"
          and set(store.list_foundation()) == {"imprint:1"}
          and store.get_data("imprint", "counter") == 4
          and store.get_events(limit=100) == [],
          brief({"log": log2, "foundation": store.list_foundation(),
                 "counter": store.get_data("imprint", "counter")}))

    # 下一轮读回：on_round_end 从 state 读 log/counter 并自动捕获；台账同键去重
    h.next_round(2)
    attr_gate.register(store)
    attr_gate.note_check(store, "聆听", False, "失败大", "dice_offer")
    tool_calls = [
        {"name": "coc__san_check", "args": {}, "result": {"loss": 2}},
        {"name": "trunk__change_hp", "args": {},
         "result": {"hp_before": 10, "hp_after": 8}},
        {"name": "coc__check", "args": {},
         "result": {"skill": "侦查", "success_level": "大成功"}},
        {"name": "gen__register_entity", "args": {},
         "result": {"registered": True, "entity_id": "npc_1"}},
        {"name": "coc__check", "args": {},
         "result": {"skill": "聆听", "success_level": "失败大"}},
    ]
    h.hook("on_round_end", h.ctx, "叙事", tool_calls)
    log3 = store.get_data("imprint", "log")
    check("PI03 下一轮读回：round_end 自动捕获 SAN/HP/极端检定/新对象，台账同键不重复",
          [e["id"] for e in log3] == list(range(1, 10))
          and log3[4] == {"id": 5, "round": 2, "actor": "PC",
                          "action": "目睹恐怖（SAN-2）", "target": "自身",
                          "place": "由叙事推断", "intent": "无意",
                          "importance": "高", "importance_tags": []}
          and [e["action"] for e in log3[4:]]
          == ["目睹恐怖（SAN-2）", "受伤（HP -2）", "侦查极端结果（大成功）",
              "接触新对象：npc_1", "聆听极端结果（失败大）"]
          and [e["importance"] for e in log3[4:]]
          == ["高", "高", "中高", "中", "中高"]
          and set(store.list_foundation()) == {"imprint:1", "imprint:5", "imprint:6"}
          and store.get_data("imprint", "counter") == 9
          and store.get_events(limit=100) == [],
          brief({"log": log3, "foundation": store.list_foundation(),
                 "counter": store.get_data("imprint", "counter")}))

    # snapshot / restore
    restored = save_load(store)
    check("PI04 snapshot/restore 读回：log/counter/地基/类型完整",
          restored.get_data("imprint", "log") == log3
          and restored.get_data("imprint", "counter") == 9
          and restored.get_data("world_foundation", "imprint:1")
          == {"round": 1, "action": "烧毁旧宅", "target": "老宅", "place": "客厅"}
          and restored.get_data("world_foundation", "imprint:5")
          == {"round": 2, "action": "目睹恐怖（SAN-2）", "target": "自身",
              "place": "由叙事推断"}
          and "imprint" in restored.list_types()
          and "attr_gate" in restored.list_types(),
          brief({"counter": restored.get_data("imprint", "counter"),
                 "types": sorted(restored.list_types())}))

    h2 = Harness(restored, PlayerImprint)
    h2.next_round(3)
    r5 = h2.execute("gen__log_imprint",
                    {"action": "释放囚徒", "target": "老陈", "intent": "有意"})
    log4 = restored.get_data("imprint", "log")
    check("PI05 restore 后新实例读回旧状态并继续写：ID 续号 10、旧 9 条保留、高写地基",
          r5.get("logged") is True and r5.get("importance") == "高"
          and [e["id"] for e in log4] == list(range(1, 11))
          and log4[:9] == log3
          and log4[9] == {"id": 10, "round": 3, "actor": "PC", "action": "释放囚徒",
                          "target": "老陈", "place": "未知", "intent": "有意",
                          "importance": "高", "importance_tags": []}
          and restored.get_data("imprint", "counter") == 10
          and restored.get_data("world_foundation", "imprint:10")
          == {"round": 3, "action": "释放囚徒", "target": "老陈", "place": "未知"},
          brief({"r5": r5, "last": log4[-1] if log4 else None,
                 "counter": restored.get_data("imprint", "counter")}))


def test_player_imprint_aging_disabled_failure() -> None:
    print("-- player_imprint：老化读回 / 关闭 / 拒绝不半写 --")
    # 老化：低>30 / 中>60 清理；低20/中50/高/中高 保留；地基痕迹不删
    store = StateStore()
    h = Harness(store, PlayerImprint)

    def _entry(i: int, rnd: int, imp: str) -> dict:
        return {"id": i, "round": rnd, "actor": "PC", "action": f"事{i}",
                "target": "对象", "place": "地点", "intent": "有意",
                "importance": imp, "importance_tags": []}

    seed = [_entry(1, 1, "低"), _entry(2, 80, "低"), _entry(3, 30, "中"),
            _entry(4, 50, "中"), _entry(5, 1, "高"), _entry(6, 1, "中高")]
    store.set_round(100)
    store.set_data("imprint", "log", seed, source="test")
    store.set_data("imprint", "counter", 6, source="test")
    store.write_foundation("imprint:5",
                           {"round": 1, "action": "事5", "target": "对象",
                            "place": "地点"}, source="test")
    h.next_round(100)
    h.hook("on_round_end", h.ctx, "叙事", [])
    aged = store.get_data("imprint", "log")
    check("PI06 老化读回：低>30/中>60 清理，低20/中50/高/中高保留，counter/地基不删",
          [e["id"] for e in aged] == [2, 4, 5, 6]
          and store.get_data("imprint", "counter") == 6
          and store.get_data("world_foundation", "imprint:5")
          == {"round": 1, "action": "事5", "target": "对象", "place": "地点"},
          brief({"aged": aged, "counter": store.get_data("imprint", "counter"),
                 "foundation": store.get_data("world_foundation", "imprint:5")}))

    # 模块关闭
    store_d = StateStore()
    hd = Harness(store_d, PlayerImprint)
    hd.next_round(1)
    r0 = hd.execute("gen__log_imprint", {"action": "推门", "target": "无名"})
    before = hd.snap()
    hd.bus.disable_module("player_imprint")
    hd.hook("on_round_end", hd.ctx, "叙事",
            [{"name": "coc__san_check", "args": {}, "result": {"loss": 1}}])
    blocked = hd.execute("gen__log_imprint", {"action": "烧毁旧宅"})
    check("PI07 模块关闭：钩子不自动捕获、工具回不可用原文、状态快照不变",
          r0.get("logged") is True and blocked == UNAVAILABLE
          and hd.snap() == before
          and len(store_d.get_data("imprint", "log") or []) == 1
          and store_d.get_data("imprint", "counter") == 1
          and set(store_d.list_foundation()) == set(),
          brief({"blocked": blocked, "snap_equal": hd.snap() == before,
                 "log": store_d.get_data("imprint", "log")}))
    hd.bus.enable_module("player_imprint")
    hd.next_round(2)
    re = hd.execute("gen__log_imprint", {"action": "烧毁旧宅"})
    check("PI08 重新启用：读回旧 log/counter 续号 2 并继续写（高重要性写地基）",
          re.get("logged") is True
          and store_d.get_data("imprint", "counter") == 2
          and len(store_d.get_data("imprint", "log") or []) == 2
          and store_d.get_data("world_foundation", "imprint:2")
          == {"round": 2, "action": "烧毁旧宅", "target": "无", "place": "未知"},
          brief({"re": re, "counter": store_d.get_data("imprint", "counter"),
                 "log": store_d.get_data("imprint", "log")}))

    # 拒绝路径：空行为原文，不产生印记、不递增 counter、状态不变
    store_f = StateStore()
    hf = Harness(store_f, PlayerImprint)
    hf.next_round(1)
    before_f = hf.snap()
    bad = hf.execute("gen__log_imprint", {"action": "   ", "target": "老陈"})
    check("PI09 拒绝路径：空行为原文返回、不半写（无 log/counter、快照不变）",
          bad == {"logged": False, "error": "行为描述不能为空。"}
          and hf.snap() == before_f
          and store_f.get_data("imprint", "log") is None
          and store_f.get_data("imprint", "counter") is None,
          brief({"bad": bad, "snap_equal": hf.snap() == before_f}))


# ============================================================
# npc_behavior
# ============================================================
def make_npc_store() -> tuple[StateStore, str, str, str]:
    store = StateStore()
    store.set_round(1)
    npc1 = store.create_entity("npc", {"core": {"name": "老陈"}}, source="test")
    npc2 = store.create_entity("npc", {"core": {"name": "老李"}}, source="test")
    item = store.create_entity("item", {"core": {"name": "手电"}}, source="test")
    return store, npc1, npc2, item


def test_npc_behavior_state_roundtrip() -> None:
    print("-- npc_behavior：写状态 / 下一轮读回 / snapshot-restore --")
    store, npc1, npc2, item = make_npc_store()
    h = Harness(store, NpcBehavior)
    h.next_round(1)
    r1 = h.execute("gen__update_npc_state",
                   {"npc_id": npc1, "relation_note": "戒备",
                    "history_note": "去过码头", "rumor": "夜里有人搬货"})
    rec1 = (store.get_data("npc_bg", "store") or {}).get(npc1)
    events1 = store.get_events(limit=100)
    check("NB01 写状态（第1次·低粒度）：count=1、relation 更新、history/rumor 不记、地基/事件同步",
          r1 == {"updated": True, "npc": "老陈", "granularity": "低",
                 "note": "已入后台档案。（低粒度：仅保留基础状态，无历史轨迹）"}
          and rec1 == {"interaction_count": 1, "history": [], "rumors": [],
                       "relation": "戒备", "last_seen_round": 1, "granularity": "低"}
          and store.get_data("world_foundation", f"npc_bg:{npc1}")
          == {"name": "老陈", "relation": "戒备", "rumors": [], "granularity": "低"}
          and len(events1) == 1
          and events1[0].get("round") == 1
          and events1[0].get("actor") == "NPC后台"
          and events1[0].get("target") == "老陈"
          and events1[0].get("action") == "状态申报"
          and events1[0].get("detail") == "戒备",
          brief({"r1": r1, "rec": rec1, "foundation":
                 store.get_data("world_foundation", f"npc_bg:{npc1}"),
                 "events": events1}))

    # 下一轮（count=2 仍低粒度）
    h.next_round(2)
    r2 = h.execute("gen__update_npc_state",
                   {"npc_id": npc1, "relation_note": "警惕",
                    "history_note": "第二次", "rumor": "第二个传闻"})
    rec2 = store.get_data("npc_bg", "store")[npc1]
    events2 = store.get_events(limit=100)
    check("NB02 下一轮读回：count=2、仍低粒度、history/rumor 仍空、事件追加不丢",
          r2.get("granularity") == "低"
          and rec2["interaction_count"] == 2 and rec2["last_seen_round"] == 2
          and rec2["relation"] == "警惕" and rec2["history"] == []
          and rec2["rumors"] == [] and rec2["granularity"] == "低"
          and len(events2) == 2
          and [e.get("detail") for e in events2] == ["戒备", "警惕"],
          brief({"r2": r2, "rec": rec2, "events": events2}))

    # 第 3 次达阈值 → 高粒度，history/rumor 入档
    h.next_round(3)
    r3 = h.execute("gen__update_npc_state",
                   {"npc_id": npc1, "relation_note": "信任",
                    "history_note": "夜里去过码头", "rumor": "码头有怪声"})
    rec3 = store.get_data("npc_bg", "store")[npc1]
    check("NB03 第3次达阈值→高粒度：history/rumor 入档、地基同步、返回高粒度原文",
          r3 == {"updated": True, "npc": "老陈", "granularity": "高",
                 "note": "已入后台档案。历史轨迹与传闻已记录。"}
          and rec3 == {"interaction_count": 3,
                       "history": [{"round": 3, "note": "夜里去过码头"}],
                       "rumors": ["码头有怪声"], "relation": "信任",
                       "last_seen_round": 3, "granularity": "高"}
          and store.get_data("world_foundation", f"npc_bg:{npc1}")
          == {"name": "老陈", "relation": "信任", "rumors": ["码头有怪声"],
              "granularity": "高"}
          and len(store.get_events(limit=100)) == 3,
          brief({"r3": r3, "rec": rec3}))

    # 同轮再写一次：count=4、history 追加不丢、重复 rumor 不重复
    r4 = h.execute("gen__update_npc_state",
                   {"npc_id": npc1, "relation_note": "信赖",
                    "history_note": "清晨回来", "rumor": "码头有怪声"})
    rec4 = store.get_data("npc_bg", "store")[npc1]
    events4 = store.get_events(limit=100)
    check("NB04 同轮重复写：count=4、history 追加、重复 rumor 去重、事件追加不重、地基更新",
          r4.get("granularity") == "高"
          and rec4["interaction_count"] == 4
          and rec4["history"] == [{"round": 3, "note": "夜里去过码头"},
                                  {"round": 3, "note": "清晨回来"}]
          and rec4["rumors"] == ["码头有怪声"]
          and rec4["relation"] == "信赖"
          and store.get_data("world_foundation", f"npc_bg:{npc1}")
          == {"name": "老陈", "relation": "信赖", "rumors": ["码头有怪声"],
              "granularity": "高"}
          and len(events4) == 4
          and [e.get("detail") for e in events4] == ["戒备", "警惕", "信任", "信赖"],
          brief({"r4": r4, "rec": rec4, "events": events4}))

    # 下一轮读回：on_player_input 从 store 注入后台速览 + 常驻提示
    h.next_round(4)
    h.asm.items.clear()
    h.hook("on_player_input", h.ctx, "我去找老陈")
    scene_items = [i for i in h.asm.items
                   if i["layer"] == "scene" and "【NPC 后台速览】" in i["content"]]
    cons = h.bus.arbitrate_constraints(session_id=SID)
    check("NB05 下一轮读回：on_player_input 读 store 注入后台速览（关系+最近传闻）",
          len(scene_items) == 1 and scene_items[0]["priority"] == 3
          and scene_items[0]["source"] == "npc_behavior"
          and scene_items[0]["content"]
          == "【NPC 后台速览】\n- 老陈（npc_1）：关系 信赖；传闻 码头有怪声",
          brief(scene_items))
    check("NB06 下一轮读回：常驻隐藏提示 p4 入池",
          any(c.get("source") == "npc_behavior" and c.get("kind") == "hidden"
              and c.get("priority") == 4
              and c.get("content") == "NPC 视角外的状态变化/离场，在叙事中自然写清即可（后台会记录）。"
              for c in cons),
          brief(cons))

    # snapshot / restore
    restored = save_load(store)
    check("NB07 snapshot/restore 读回：npc_bg store/地基/事件/类型完整",
          restored.get_data("npc_bg", "store") == store.get_data("npc_bg", "store")
          and restored.get_data("world_foundation", f"npc_bg:{npc1}")
          == store.get_data("world_foundation", f"npc_bg:{npc1}")
          and restored.get_events(limit=100) == store.get_events(limit=100)
          and "npc_bg" in restored.list_types(),
          brief({"store": restored.get_data("npc_bg", "store"),
                 "types": sorted(restored.list_types())}))

    h2 = Harness(restored, NpcBehavior)
    h2.next_round(5)
    r5 = h2.execute("gen__update_npc_state",
                    {"npc_id": npc1, "relation_note": "并肩",
                     "history_note": "一起守夜", "rumor": "新传闻"})
    rec5 = restored.get_data("npc_bg", "store")[npc1]
    check("NB08 restore 后新实例读回旧状态继续写：count=5、history/rumor 续接、事件 5 条",
          r5.get("granularity") == "高"
          and rec5["interaction_count"] == 5 and rec5["last_seen_round"] == 5
          and rec5["history"] == [{"round": 3, "note": "夜里去过码头"},
                                  {"round": 3, "note": "清晨回来"},
                                  {"round": 5, "note": "一起守夜"}]
          and rec5["rumors"] == ["码头有怪声", "新传闻"]
          and restored.get_data("world_foundation", f"npc_bg:{npc1}")
          == {"name": "老陈", "relation": "并肩",
              "rumors": ["码头有怪声", "新传闻"], "granularity": "高"}
          and len(restored.get_events(limit=100)) == 5
          and restored.get_events(limit=100)[:4] == store.get_events(limit=100),
          brief({"r5": r5, "rec": rec5,
                 "events": restored.get_events(limit=100)}))


def test_npc_behavior_multi_disabled_failure() -> None:
    print("-- npc_behavior：标签路径/多 NPC / 关闭 / 引用冲突 / 解锁开关 --")
    # 标签路径：带「线索」标签首次互动即高粒度
    store, npc1, npc2, item = make_npc_store()
    store.add_tag(npc2, "线索", source="test")
    h = Harness(store, NpcBehavior)
    h.next_round(1)
    r = h.execute("gen__update_npc_state",
                  {"npc_id": npc2, "relation_note": "疏远",
                   "history_note": "偷偷去教堂", "rumor": "教堂钟声异常"})
    rec = store.get_data("npc_bg", "store")[npc2]
    check("NB09 标签路径：带「线索」标签 NPC 首次互动即高粒度（不等阈值）且只写自己的键",
          r.get("granularity") == "高" and rec["interaction_count"] == 1
          and rec["history"] == [{"round": 1, "note": "偷偷去教堂"}]
          and rec["rumors"] == ["教堂钟声异常"] and rec["granularity"] == "高"
          and set(store.get_data("npc_bg", "store")) == {npc2}
          and store.get_data("world_foundation", f"npc_bg:{npc2}")
          == {"name": "老李", "relation": "疏远", "rumors": ["教堂钟声异常"],
              "granularity": "高"}
          and len(store.get_events(limit=100)) == 1,
          brief({"r": r, "rec": rec}))

    # 多 NPC 不互相覆盖
    h.next_round(2)
    r2 = h.execute("gen__update_npc_state",
                   {"npc_id": npc1, "relation_note": "陌生"})
    store_map = store.get_data("npc_bg", "store")
    check("NB10 多 NPC 并存：npc_2 记录不被覆盖、npc_1 独立地基、事件各自追加",
          set(store_map) == {npc1, npc2}
          and store_map[npc2] == rec
          and store_map[npc1]["interaction_count"] == 1
          and store_map[npc1]["relation"] == "陌生"
          and store.get_data("world_foundation", f"npc_bg:{npc1}")
          == {"name": "老陈", "relation": "陌生", "rumors": [], "granularity": "低"}
          and len(store.get_events(limit=100)) == 2,
          brief({"r2": r2, "store": store_map}))

    # 模块关闭：不注入、不写、工具回原文；重新启用读回旧 state 续写
    store_d, npc_d, _n2, _it = make_npc_store()
    hd = Harness(store_d, NpcBehavior)
    hd.next_round(1)
    hd.execute("gen__update_npc_state", {"npc_id": npc_d, "relation_note": "戒备"})
    before = hd.snap()
    hd.bus.disable_module("npc_behavior")
    hd.asm.items.clear()
    hd.hook("on_player_input", hd.ctx, "我找老陈")
    cons = hd.bus.arbitrate_constraints(session_id=SID)
    blocked = hd.execute("gen__update_npc_state",
                         {"npc_id": npc_d, "relation_note": "关闭中"})
    check("NB11 模块关闭：on_player_input 不注入、工具回不可用原文、状态快照不变",
          hd.asm.items == [] and cons == [] and blocked == UNAVAILABLE
          and hd.snap() == before
          and store_d.get_data("npc_bg", "store")[npc_d]["interaction_count"] == 1,
          brief({"asm": hd.asm.items, "constraints": cons, "blocked": blocked,
                 "snap_equal": hd.snap() == before}))
    hd.bus.enable_module("npc_behavior")
    hd.next_round(2)
    re = hd.execute("gen__update_npc_state",
                    {"npc_id": npc_d, "relation_note": "恢复"})
    check("NB12 重新启用：读回旧 state 续写 count=2、事件第2条",
          re.get("updated") is True
          and store_d.get_data("npc_bg", "store")[npc_d]["interaction_count"] == 2
          and len(store_d.get_events(limit=100)) == 2,
          brief({"re": re, "store": store_d.get_data("npc_bg", "store")}))

    # 失败：未注册 NPC / 非 npc 实体 → 原文拒绝 + 不半写
    store_f, npc_f, _n2f, item_f = make_npc_store()
    hf = Harness(store_f, NpcBehavior)
    hf.next_round(1)
    before_f = hf.snap()
    bad1 = hf.execute("gen__update_npc_state",
                      {"npc_id": "npc_999", "relation_note": "幽灵"})
    bad2 = hf.execute("gen__update_npc_state",
                      {"npc_id": item_f, "relation_note": "物品"})
    check("NB13 引用冲突拒绝原文（未注册/非 npc）+ 不半写（store/地基/事件/快照不变）",
          bad1 == {"updated": False,
                   "error": "引用冲突：NPC 'npc_999' 未注册，请先由 KP 叙事自然引入并由后台登记（用实体白名单中的 ID）。"}
          and bad2 == {"updated": False,
                       "error": f"引用冲突：NPC '{item_f}' 未注册，请先由 KP 叙事自然引入并由后台登记（用实体白名单中的 ID）。"}
          and store_f.get_data("npc_bg", "store") is None
          and store_f.get_data("world_foundation", f"npc_bg:{item_f}") is None
          and store_f.get_events(limit=100) == []
          and hf.snap() == before_f,
          brief({"bad1": bad1, "bad2": bad2,
                 "snap_equal": hf.snap() == before_f}))

    # 解锁开关：默认 1 空 store 仍提示；显式 0 回退旧顺序（空 store 不提示）
    default_unlock = config.NPC_BEHAVIOR_UNLOCK
    check("NB14 当前默认 NPC_BEHAVIOR_UNLOCK=1（config 缺省；合同旧记 0，以实测为准）",
          default_unlock is True, brief(default_unlock))
    original = config.NPC_BEHAVIOR_UNLOCK
    try:
        config.NPC_BEHAVIOR_UNLOCK = 1
        store_u, _u1, _u2, _u3 = make_npc_store()
        hu = Harness(store_u, NpcBehavior)
        hu.next_round(1)
        hu.asm.items.clear()
        hu.hook("on_player_input", hu.ctx, "我看看")
        cons_u = hu.bus.arbitrate_constraints(session_id=SID)
        check("NB15 解锁=1：store 空仍注入常驻提示 p4（首触发不自锁），无场景速览",
              hu.asm.items == []
              and any(c.get("source") == "npc_behavior" and c.get("priority") == 4
                      and c.get("content") == "NPC 视角外的状态变化/离场，在叙事中自然写清即可（后台会记录）。"
                      for c in cons_u),
              brief({"asm": hu.asm.items, "constraints": cons_u}))

        config.NPC_BEHAVIOR_UNLOCK = 0
        store_u0, _v1, _v2, _v3 = make_npc_store()
        hu0 = Harness(store_u0, NpcBehavior)
        hu0.next_round(1)
        hu0.asm.items.clear()
        hu0.hook("on_player_input", hu0.ctx, "我看看")
        cons_u0 = hu0.bus.arbitrate_constraints(session_id=SID)
        check("NB16 显式解锁=0：store 空不注入（原自锁顺序可回退）",
              hu0.asm.items == [] and cons_u0 == [],
              brief({"asm": hu0.asm.items, "constraints": cons_u0}))
    finally:
        config.NPC_BEHAVIOR_UNLOCK = original


# ============================================================
# social_rapport
# ============================================================
def make_rapport_store() -> tuple[StateStore, str, str, str]:
    store = StateStore()
    store.set_round(1)
    npc1 = store.create_entity("npc", {"core": {"name": "老陈"}}, source="test")
    npc2 = store.create_entity("npc", {"core": {"name": "老李"}}, source="test")
    item = store.create_entity("item", {"core": {"name": "手电"}}, source="test")
    return store, npc1, npc2, item


def test_social_rapport_state_roundtrip() -> None:
    print("-- social_rapport：写状态 / 下一轮读回 / snapshot-restore --")
    store, npc1, npc2, item = make_rapport_store()
    h = Harness(store, SocialRapport)
    h.next_round(1)
    r1 = h.execute("gen__bond_event",
                   {"npc_id": npc1, "event_type": "共历危机",
                    "note": "一起逃出码头"})
    pair1 = (store.get_data("rapport", "store") or {}).get(npc1)
    events1 = store.get_events(limit=100)
    check("SR01 写状态：bond 入 rapport.store（level=1/events）+ 追加共享事件",
          r1 == {"bonded": True, "npc": "老陈", "level": 1,
                 "note": "共享默契事件已记录；此后提及该 NPC 时程序会识别默契时机。"}
          and pair1 == {"npc_name": "老陈",
                        "events": [{"round": 1, "type": "共历危机",
                                    "note": "一起逃出码头"}],
                        "level": 1}
          and len(events1) == 1
          and events1[0].get("round") == 1
          and events1[0].get("actor") == "社交默契"
          and events1[0].get("target") == "PC"
          and events1[0].get("action") == "共享事件"
          and events1[0].get("detail") == "与 老陈：共历危机",
          brief({"r1": r1, "pair": pair1, "events": events1}))

    # next round: level=1 < trigger_level=2 → 提及也不注入
    h.next_round(2)
    h.asm.items.clear()
    h.hook("on_player_input", h.ctx, "老陈，你怎么看")
    cons_low = h.bus.arbitrate_constraints(session_id=SID)
    check("SR02 level=1 < trigger_level=2：提及 NPC 也不注入默契提示",
          cons_low == [] and h.asm.items == [],
          brief({"constraints": cons_low, "asm": h.asm.items}))

    r2 = h.execute("gen__bond_event",
                   {"npc_id": npc1, "event_type": "共同秘密",
                    "note": "都知道地下室"})
    pair2 = store.get_data("rapport", "store")[npc1]
    events2 = store.get_events(limit=100)
    check("SR03 下一轮继续写：level=2、events 追加不丢、共享事件第2条",
          r2.get("bonded") is True and r2.get("level") == 2
          and pair2 == {"npc_name": "老陈",
                        "events": [{"round": 1, "type": "共历危机",
                                    "note": "一起逃出码头"},
                                   {"round": 2, "type": "共同秘密",
                                    "note": "都知道地下室"}],
                        "level": 2}
          and len(events2) == 2
          and events2[1].get("detail") == "与 老陈：共同秘密",
          brief({"r2": r2, "pair": pair2, "events": events2}))

    # next round: level=2 且文本提及 → 注入默契提示 p3
    h.next_round(3)
    h.asm.items.clear()
    h.hook("on_player_input", h.ctx, "老陈，你觉得呢")
    cons3 = h.bus.arbitrate_constraints(session_id=SID)
    check("SR04 下一轮读回：level=2 且提及 NPC → 注入 p3（最近事件类型，表现方式由 AI 决定）",
          len(cons3) == 1
          and cons3[0].get("source") == "social_rapport"
          and cons3[0].get("kind") == "hidden"
          and cons3[0].get("priority") == 3
          and cons3[0].get("content")
          == "【社交默契】此处应有默契：PC 与 老陈 已有共享经历（共历危机、共同秘密）。"
             "可选择自然流露——一个眼神、一句只有彼此懂的话；表现方式由你决定。",
          brief(cons3))

    h.hook("on_player_input", h.ctx, "我看看四周")
    cons4 = h.bus.arbitrate_constraints(session_id=SID)
    check("SR05 level=2 但文本未提及 NPC：不注入",
          cons4 == [], brief(cons4))

    before_re = h.snap()
    h.hook("on_round_end", h.ctx, "叙事", [])
    check("SR06 on_round_end 仅待命 trace：不写状态（快照不变）",
          h.snap() == before_re,
          brief({"snap_equal": h.snap() == before_re}))

    # snapshot / restore
    restored = save_load(store)
    check("SR07 snapshot/restore 读回：rapport.store/事件/类型完整",
          restored.get_data("rapport", "store") == store.get_data("rapport", "store")
          and restored.get_events(limit=100) == store.get_events(limit=100)
          and "rapport" in restored.list_types(),
          brief({"store": restored.get_data("rapport", "store"),
                 "types": sorted(restored.list_types())}))

    h2 = Harness(restored, SocialRapport)
    h2.next_round(4)
    h2.asm.items.clear()
    h2.hook("on_player_input", h2.ctx, "老陈")
    cons_r = h2.bus.arbitrate_constraints(session_id=SID)
    check("SR08 restore 后新实例读回旧 store → 提及 NPC 仍注入默契提示",
          any(c.get("source") == "social_rapport" and c.get("priority") == 3
              and "PC 与 老陈 已有共享经历（共历危机、共同秘密）"
              in c.get("content", "") for c in cons_r),
          brief(cons_r))

    r3 = h2.execute("gen__bond_event",
                    {"npc_id": npc1, "event_type": "心照不宣",
                     "note": "恢复后"})
    pair3 = restored.get_data("rapport", "store")[npc1]
    check("SR09 restore 后继续写：level=3、events 第3条 round=4、旧2条保留、日志3条",
          r3.get("bonded") is True and r3.get("level") == 3
          and pair3 == {"npc_name": "老陈",
                        "events": [{"round": 1, "type": "共历危机",
                                    "note": "一起逃出码头"},
                                   {"round": 2, "type": "共同秘密",
                                    "note": "都知道地下室"},
                                   {"round": 4, "type": "心照不宣",
                                    "note": "恢复后"}],
                        "level": 3}
          and len(restored.get_events(limit=100)) == 3
          and restored.get_events(limit=100)[:2] == store.get_events(limit=100),
          brief({"r3": r3, "pair": pair3,
                 "events": restored.get_events(limit=100)}))


def test_social_rapport_multi_disabled_failure() -> None:
    print("-- social_rapport：多次写入/多 NPC / 关闭 / 引用冲突 --")
    # 10 次写入：level 递增，events 仅保留最近 8 条，事件日志 10 条无重复
    store, npc1, npc2, item = make_rapport_store()
    h = Harness(store, SocialRapport)
    for i in range(1, 11):
        h.next_round(i)
        res = h.execute("gen__bond_event",
                        {"npc_id": npc1, "event_type": f"事件{i}",
                         "note": f"备注{i}"})
        if res.get("level") != i:
            break
    pair = store.get_data("rapport", "store")[npc1]
    events = store.get_events(limit=100)
    check("SR10 多次写入不丢不重：10 次 level=10、events 最近 8 条(round 3..10)、日志 10 条",
          pair["level"] == 10 and len(pair["events"]) == 8
          and [e["round"] for e in pair["events"]] == list(range(3, 11))
          and [e["type"] for e in pair["events"]]
          == [f"事件{i}" for i in range(3, 11)]
          and len(events) == 10
          and [e.get("detail") for e in events]
          == [f"与 老陈：事件{i}" for i in range(1, 11)],
          brief({"pair": pair, "events": [e.get("detail") for e in events]}))

    # 多 NPC 独立
    h.next_round(11)
    r_other = h.execute("gen__bond_event",
                        {"npc_id": npc2, "event_type": "共处", "note": "和老李"})
    store_map = store.get_data("rapport", "store")
    check("SR11 多 NPC 独立：老李 level=1，老陈记录不被覆盖（level=10/8 events）",
          r_other.get("bonded") is True
          and set(store_map) == {npc1, npc2}
          and store_map[npc2] == {"npc_name": "老李",
                                  "events": [{"round": 11, "type": "共处",
                                              "note": "和老李"}],
                                  "level": 1}
          and store_map[npc1] == pair
          and len(store.get_events(limit=100)) == 11,
          brief({"r_other": r_other, "store": store_map}))

    # 模块关闭：不注入、不写；重新启用读回旧 store 续写
    store_d, npc_d, _n2, _it = make_rapport_store()
    hd = Harness(store_d, SocialRapport)
    hd.next_round(1)
    hd.execute("gen__bond_event",
               {"npc_id": npc_d, "event_type": "共历危机"})
    hd.next_round(2)
    hd.execute("gen__bond_event",
               {"npc_id": npc_d, "event_type": "共同秘密"})
    before = hd.snap()
    hd.bus.disable_module("social_rapport")
    hd.asm.items.clear()
    hd.hook("on_player_input", hd.ctx, "老陈，在吗")
    cons = hd.bus.arbitrate_constraints(session_id=SID)
    blocked = hd.execute("gen__bond_event",
                         {"npc_id": npc_d, "event_type": "关闭中"})
    check("SR12 模块关闭：on_player_input 不注入、工具回不可用原文、状态快照不变",
          hd.asm.items == [] and cons == [] and blocked == UNAVAILABLE
          and hd.snap() == before
          and store_d.get_data("rapport", "store")[npc_d]["level"] == 2,
          brief({"asm": hd.asm.items, "constraints": cons, "blocked": blocked,
                 "snap_equal": hd.snap() == before}))
    hd.bus.enable_module("social_rapport")
    hd.next_round(3)
    re = hd.execute("gen__bond_event",
                    {"npc_id": npc_d, "event_type": "恢复"})
    check("SR13 重新启用：读回旧 store 续写 level=3、事件日志第3条",
          re.get("bonded") is True and re.get("level") == 3
          and store_d.get_data("rapport", "store")[npc_d]["level"] == 3
          and len(store_d.get_events(limit=100)) == 3,
          brief({"re": re, "store": store_d.get_data("rapport", "store")}))

    # 失败：未注册/非 npc → 原文拒绝 + 不半写
    store_f, npc_f, _n2f, item_f = make_rapport_store()
    hf = Harness(store_f, SocialRapport)
    hf.next_round(1)
    before_f = hf.snap()
    bad1 = hf.execute("gen__bond_event",
                      {"npc_id": "npc_999", "event_type": "共处"})
    bad2 = hf.execute("gen__bond_event",
                      {"npc_id": item_f, "event_type": "共处"})
    check("SR14 引用冲突拒绝原文（未注册/非 npc）+ 不半写（store/事件/快照不变）",
          bad1 == {"bonded": False,
                   "error": "引用冲突：NPC 未注册，请先由 KP 叙事自然引入并由后台登记。"}
          and bad2 == {"bonded": False,
                       "error": "引用冲突：NPC 未注册，请先由 KP 叙事自然引入并由后台登记。"}
          and store_f.get_data("rapport", "store") is None
          and store_f.get_events(limit=100) == []
          and hf.snap() == before_f,
          brief({"bad1": bad1, "bad2": bad2,
                 "snap_equal": hf.snap() == before_f}))


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("核心22 状态往返-A2（module_config_parser / player_imprint / npc_behavior / social_rapport）：")
    test_module_config_parser_state_roundtrip()
    test_module_config_parser_disabled_and_failure()
    test_player_imprint_state_roundtrip()
    test_player_imprint_aging_disabled_failure()
    test_npc_behavior_state_roundtrip()
    test_npc_behavior_multi_disabled_failure()
    test_social_rapport_state_roundtrip()
    test_social_rapport_multi_disabled_failure()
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
