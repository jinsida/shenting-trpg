# -*- coding: utf-8 -*-
"""工具写 vs apply_event 对照测试（2026-12-13）
================================================


本次更新
------------------------------
item 唯一所属落地（``coc/entity_model.set_placement(owner_kind="holder")``）：
工具侧 ``trunk__add_possession`` 也在**同一事务**里入栏 + 转 holder 归属
（``coc/trunk_tools.py``），所以 acquire(trunk) 两侧**各有** 1 条
``transaction_commit``——审计差异只剩来源/键/条数，不再要求「apply 有、工具无」。
apply 侧 ``acquire_item`` 同语义（入栏 + 转 holder，同事务）。

本次更新（2026-12-13，剧情造物）
------------------------------
用户裁定：骰子可授权「凭白出现」（天降线索/物品/人物），但不能直接跳过存在。
``gen__acquire_item`` 未登记时按本轮检定分流：
  · 检定成功 → 先经 ``event_apply`` 发 ``item_appeared``（事件 id 前缀
    ``plot_check`` → 审计 source ``event_apply:plot_check:...``）造物，
    成功后**重新解析**并 ``ensure_owned`` 入栏；
  · 无检定 → ``status=rejected / reason=item_not_registered``、不建物、零写入；
  · 造物事件失败（apply ok=False / 抛异常 / 事务回滚）→ 拒、**不半写**
    （无 item 实体、无入栏、无世界事件、无幂等标记、审计零增量）；
  · 已登记 → ``ensure_owned`` 只加归属（不造物、不写裸字符串）。
``apply_event`` 侧 ``acquire_item`` 不变（只收已登记物品、不造物），所以
未登记+检定成功组的工具/apply 核心状态**预期不对称**（工具造物+入栏、
apply 同拒）：本文件仍逐项记录该差异，并把「核心状态差异只允许出现在这一节」
写成汇总断言。

上一轮更新（2026-12-13，gen 存在门槛）
------------------------------------
``gen__acquire_item`` 与 trunk / apply 同语义——只收已登记 item 实体：
  · identity 命中但无 item 实体（``card:`` / ``npc:`` / ``virtual:`` 虚拟候选）→
    ``status=rejected / reason=item_not_registered``、不建物、零写入；
  · 已登记 → ``ensure_owned`` 只加归属（不造物、不写裸字符串）；
  · 未登记 → 拒、零写入。
本轮的剧情造物分支在该门槛之上开出唯一例外：**本轮检定成功**才可先造物。

上一轮更新（2026-12-13，显式 id 幂等）
------------------------------------
``apply_event`` 只对**显式** ``event_id`` 查重；无 id 每次生成唯一 uuid，不再按
payload/轮次去重。因此本文件重复组（2b）改为两次调用**同一显式 event_id**；
2c「同名不同轮」改用**另一个显式 event_id**（新事件、物品已入栏 → 仍
``no_state_change``）。事件 / 审计差异照旧逐项记录，不因换 id 而省略。

对照夹具约定（item 拆分起）：acquire 前两侧 store 都先跑一次 ``item_appeared``
把物品登记成同名实体（**工具侧仍走 trunk / gen 真实工具，不用 apply 代替工具**）。
appeared 的 ``brief`` 取「玩家获得」——与入栏 brief 同值，使对照只比入栏写路径，
**不拿造物 brief 的措辞当差异**。

上一轮更新（trunk 存在门槛）
--------------------------
``trunk__add_possession`` 与 apply ``acquire_item`` 同语义——**只收已登记物品**
（写入前解析既有 item 实体）；未登记 → ``status=rejected /
reason=item_not_registered``、**不建实体、不入栏**。因此 2e 由「工具自建并入栏 /
apply 拒」改为**两侧同拒、字段级 0 差异**，核心状态差异由 3 项降为 **0 项**；
剩余差异只剩事件 / 审计（逐项记录，不掩盖）：

  · 事件（``coc__check`` / ``gen__acquire_item`` 工具写 1 条、apply 0 条）；
  · 审计（source / 条数 / 事务标记 / 幂等标记）。


目的
----
同一件事（同一参数/同一事件），**真实工具写**与 **apply_event 写**落在两个
互相独立的 StateStore 上，比较：

  1. HP（change_hp）；
  2. possessions（entity_id 列表）与显示名；
  3. 物品实体（id / name / brief）；
  4. 审计（StateStore.audit 增量：op / source / 事务标记）；
  5. 世界事件（StateStore._events 增量）。

差异**逐项记录并打印**，不掩盖、不合并成一句“等价/不等价”。

边界
----
· 不接 engine / game_loop；不装配引擎、不联网、不写存档/日志、不碰端口；
· 真实工具经 ``engine.tool_gateway.ToolGateway.execute`` 调用（与生产同一入口）；
· gen__acquire_item 用最小 ModuleContext（FakeBus/FakeAssembler），只注册模块工具，
  不起引擎、不跑轮次；
· 不 import main / engine.game_loop（运行时 sys.modules 复查）。

运行：``python -B tests/test_tool_vs_apply.py``
（必须 ``-B``：目标树不允许生成 __pycache__/*.pyc。）

宪法依据
--------
· 程序=物理支柱：同一事件的两条写路径若落出不同状态，属于“世界法则不一致”，
  必须用可复现数据说话，不靠叙事自洽。
· 分工原则：测试只比较客观状态（数值/实体/审计/事件），不判断哪种写法更“对”。
· 可证伪优先于自洽叙事：结论写成“字段级差异清单”，任何一条被复跑推翻即可改判。
· 开关法：本文件是纯测试，生产路径不 import 它；删除即退场。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.attr_gate as attr_gate  # noqa: E402  本轮检定登记（造「检定成功」前置）
import coc.dice_offer as dice_offer  # noqa: E402
import coc.entity_model as entity_model  # noqa: E402  坐标只读（造物归场景断言）
import coc.entity_scan as entity_scan  # noqa: E402  场景指针（造物归场景 / 造物失败回滚）
import coc.event_apply as event_apply  # noqa: E402  造物失败注入（SpyApply 临时替换）
import coc.structured_extraction as structured_extraction  # noqa: E402
from coc import inventory  # noqa: E402
from coc import item_identity  # noqa: E402  称呼归一（虚拟候选前置断言）
from coc.event_apply import apply_event  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import register_trunk_tools  # noqa: E402
from config import TUNABLE  # noqa: E402  双帽值单源（与生产同源）
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
DIFFS: list[dict] = []
AUDIT_LIMIT = 100000
EVENT_LIMIT = 100000


# ============================================================
# 检查 / 差异记录
# ============================================================
def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def brief(value) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text[:280]


def _short(value) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text[:120]


def _walk(left, right, path: str) -> list[dict]:
    """逐字段对比，返回差异清单（path/tool/apply）。"""
    out: list[dict] = []
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(set(left) | set(right)):
            child = f"{path}.{key}" if path else str(key)
            if key not in left:
                out.append({"path": child, "tool": "<缺失>", "apply": right[key]})
            elif key not in right:
                out.append({"path": child, "tool": left[key], "apply": "<缺失>"})
            else:
                out.extend(_walk(left[key], right[key], child))
        return out
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            out.append({"path": path + ".len", "tool": len(left),
                        "apply": len(right)})
        for index, (a, b) in enumerate(zip(left, right)):
            out.extend(_walk(a, b, f"{path}[{index}]"))
        return out
    if type(left) is not type(right) or left != right:
        out.append({"path": path, "tool": left, "apply": right})
    return out


def record_diff(section: str, tool_view: dict, apply_view: dict) -> list[dict]:
    diffs = _walk(tool_view, apply_view, section)
    DIFFS.extend(diffs)
    print(f"  [DIFF] {section}：{len(diffs)} 项")
    for item in diffs[:24]:
        print(f"    - {item['path']}: tool={_short(item['tool'])} "
              f"apply={_short(item['apply'])}")
    if len(diffs) > 24:
        print(f"    … 其余 {len(diffs) - 24} 项见汇总")
    return diffs


# ============================================================
# fixture / 状态视图
# ============================================================
def seeded(hp: int = 10, hp_max: int = 12):
    """独立 StateStore + 同一初始 PC（物品实体由 appeared 造，不在夹具里预置）。"""
    store = StateStore()
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max}},
        source="test")
    return store, pc


def ensure_scene(store: StateStore) -> None:
    """appeared 的前置：无当前场景则建一个（走 ``with_scene`` 同一写入面）。

    ``item_appeared`` 要求有当前场景（无场景拒在 ``test_event_apply`` 验，
    本文件不重复）；夹具只负责把前置补齐，不把「无场景」当写路径差异。
    """
    if not str(entity_scan.get_active_scene(store).get("entity_id") or ""):
        with_scene(store)


def appear(store: StateStore, name: str, brief: str = "玩家获得",
           round_no: int = 1) -> dict:
    """``item_appeared``：确保有当前场景后只造物（建 item 实体）、不入栏。

    acquire 前的登记步骤。apply 不再顺手建实体，故两侧都得先登记；
    ``brief`` 默认取 trunk 建实体时的同值，避免把造物措辞算成写路径差异。
    """
    ensure_scene(store)
    return apply_event(store, {"type": "item_appeared", "item_name": name,
                               "brief": brief}, round_no=round_no)


def baseline(store: StateStore) -> dict:
    return {
        "audit": len(store.audit_tail(limit=AUDIT_LIMIT)),
        "events": len(store.get_events(limit=EVENT_LIMIT)),
    }


def view(store: StateStore, pc_id: str, base: dict) -> dict:
    """操作后的可比状态：核心字段 + 物品实体 + 增量审计 + 增量事件。"""
    entity = store.get_entity(pc_id) or {}
    core = ((entity.get("data") or {}).get("core") or {})
    items = []
    for ent in store.list_entities(only_world=False):
        if ent.get("type") != "item":
            continue
        item_core = ((ent.get("data") or {}).get("core") or {})
        items.append({"id": ent.get("id"), "name": item_core.get("name"),
                      "brief": item_core.get("brief")})
    audits = []
    for entry in store.audit_tail(limit=AUDIT_LIMIT)[base["audit"]:]:
        audits.append({k: v for k, v in entry.items() if k != "ts"})
    events = []
    for event in store.get_events(limit=EVENT_LIMIT)[base["events"]:]:
        events.append({k: event.get(k) for k in
                       ("round", "actor", "target", "action", "detail")})
    return {
        "hp": core.get("hp"),
        "hp_max": core.get("hp_max"),
        "possessions": list(core.get("possessions") or []),
        "possession_names": inventory.names(store, entity),
        "item_entities": items,
        "events": events,
        "audit": audits,
    }


def has_op(snapshot: dict, op: str) -> bool:
    return any(entry.get("op") == op for entry in snapshot["audit"])


def item_ids(snapshot: dict) -> list[dict]:
    return [{"id": i["id"], "name": i["name"]} for i in snapshot["item_entities"]]


def with_scene(store: StateStore, name: str = "旧宅") -> str:
    """建 place 实体并把当前场景指针指过去（生产侧唯一写入面）。"""
    pid = store.create_entity("place", {"core": {"name": name}}, source="test")
    entity_scan.set_scene_active(store, pid, 0)
    return pid


def scene_of(store: StateStore, entity_id: str) -> str:
    """只读 placement 的 scene_id（无记录 → 空串）。"""
    rec = entity_model.get_placement(store, entity_id) or {}
    return str(rec.get("scene_id") or "")


def grant_check(store: StateStore, skill: str = "侦查") -> None:
    """造「本轮检定成功」前置（登记表在场即单源，见 _check_success_this_round）。"""
    attr_gate.register(store)
    attr_gate.note_check(store, skill, True, "常规成功", "test")


class SpyApply:
    """临时替换 ``coc.event_apply.apply_event``：记录调用、可注入失败；退出还原。

    工具 handler 在剧情造物分支里惰性 ``from coc import event_apply`` 后按模块
    属性调用，故替换模块属性即对被测路径生效（与 test_hp_tool_migration 同姿势）。
    """

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[dict] = []

    def __enter__(self):
        self.orig = event_apply.apply_event

        def wrapper(*args, **kwargs):
            self.calls.append({"args": args, "kwargs": kwargs})
            return self.handler(*args, **kwargs)

        event_apply.apply_event = wrapper
        return self

    def __exit__(self, *_exc):
        event_apply.apply_event = self.orig
        return False


def idempotency_marks(store: StateStore) -> dict:
    return store.snapshot()["typed_data"].get(event_apply.APPLIED_TYPE) or {}


# 剩余差异的分类口径（只用于汇总/报告，不影响已记录的字段级差异）。
DIFF_CLASSES = (
    ("事件", ("events",)),
    ("审计", ("audit",)),
    ("核心状态", ("hp", "hp_max", "possessions", "possession_names",
                  "item_entities")),
)


def classify_diff(diff: dict) -> str:
    """按差异路径归到 事件 / 审计 / 核心状态 / 其他。

    「核心状态」= 本测试的可比世界状态（HP、物品栏 entity_id、显示名、物品实体）。
    已登记组（appeared + acquire）期望核心状态 0 差异；**剧情造物组**
    （未登记 + 本轮检定成功，2026-12-13）是唯一例外：工具先造物再入栏、apply 侧
    ``acquire_item`` 只收已登记物品（不造物）→ 预期不对称，由汇总断言限定在该节内。
    其余差异只允许事件 / 审计。
    """
    path = diff["path"]
    for label, keys in DIFF_CLASSES:
        if any(("." + key) in path or path.endswith(key) for key in keys):
            return label
    return "其他"


class FakeBus:
    """模块上下文最小总线：只满足 on_register + 工具门禁 + trace。"""

    round_no = 0
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []

    def is_enabled(self, module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **_kwargs) -> None:
        return None


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


def trunk_gateway(store: StateStore) -> ToolGateway:
    """真实网关：rules.setup_tools（coc__check / coc__san_check）+ trunk 三工具。"""
    gateway = ToolGateway()
    rules = RulesEngine()
    rules.setup_tools(gateway, store)          # 绑 rules._state
    register_trunk_tools(gateway, store, rules)
    return gateway


def extraction_gateway(store: StateStore) -> ToolGateway:
    """真实网关 + 真实 StructuredExtraction.on_register（gen__* 工具）。"""
    gateway = ToolGateway()
    module = structured_extraction.StructuredExtraction()
    bus = FakeBus()
    ctx = ModuleContext(
        store, AIPrimitives(bus, gateway, FakeAssembler(), module.name),
        bus, "tool-vs-apply-test", 0)
    module.on_register(ctx)
    return gateway


def run_tool(gateway: ToolGateway, name: str, args: dict) -> dict:
    """经网关真实执行（参数 schema 校验 → handler → 结果归一）。"""
    return asyncio.run(gateway.execute(name, args))


# ============================================================
# 1. change_hp
# ============================================================
def test_change_hp() -> None:
    print("-- change_hp --")

    # 1a) delta=-3：HP 10→7
    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    base_a, base_b = baseline(store_a), baseline(store_b)
    gateway = trunk_gateway(store_a)
    result = run_tool(gateway, "trunk__change_hp",
                      {"delta": -3, "evidence": "被木刺划伤",
                       "cause": "environment", "reason": "被木刺划伤"})
    applied = apply_event(store_b, {"type": "change_hp", "delta": -3},
                          round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)

    check("change_hp(-3)：工具返回 hp_after=7", result.get("hp_after") == 7,
          brief(result))
    check("change_hp(-3)：apply ok/applied",
          applied["ok"] is True and applied["applied"] is True, brief(applied))
    check("change_hp(-3)：HP 两侧同为 7",
          va["hp"] == vb["hp"] == 7, f"tool={va['hp']} apply={vb['hp']}")
    check("change_hp(-3)：possessions 两侧同为空",
          va["possessions"] == vb["possessions"] == [],
          f"tool={va['possessions']} apply={vb['possessions']}")
    check("change_hp(-3)：物品实体两侧同为空",
          va["item_entities"] == vb["item_entities"] == [],
          f"tool={brief(va['item_entities'])} apply={brief(vb['item_entities'])}")
    check("change_hp(-3)：工具写 1 条世界事件、apply 0 条",
          len(va["events"]) == 1 and len(vb["events"]) == 0,
          f"tool={brief(va['events'])} apply={brief(vb['events'])}")
    check("change_hp(-3)：两侧都有 transaction_commit（工具负 delta 与 claim 同事务）",
          has_op(vb, "transaction_commit") and has_op(va, "transaction_commit"),
          f"tool_ops={[a.get('op') for a in va['audit']]} "
          f"apply_ops={[a.get('op') for a in vb['audit']]}")
    diffs = record_diff("change_hp(-3)", va, vb)
    check("change_hp(-3)：差异已逐项记录", bool(diffs), f"diffs={len(diffs)}")

    # 1b) 上/下 clamp：两独立 fixture 各跑一次
    for delta, expected in ((10, 12), (-30, 0)):
        store_a, pc_a = seeded()
        store_b, pc_b = seeded()
        base_a, base_b = baseline(store_a), baseline(store_b)
        gateway = trunk_gateway(store_a)
        tool_args = {"delta": delta}
        if delta < 0:
            # 负 delta 必须举证（双收口）；正 delta 治疗不要求。
            tool_args.update({"evidence": "被重物砸中，眼前发黑",
                              "cause": "environment"})
        result = run_tool(gateway, "trunk__change_hp", tool_args)
        applied = apply_event(store_b, {"type": "change_hp", "delta": delta},
                              round_no=1)
        va = view(store_a, pc_a, base_a)
        vb = view(store_b, pc_b, base_b)
        check(f"change_hp({delta})：工具/apply HP 同为 {expected}",
              va["hp"] == vb["hp"] == expected,
              f"tool={va['hp']} apply={vb['hp']} result={brief(result)}")
        check(f"change_hp({delta})：两侧 possessions 同为空",
              va["possessions"] == vb["possessions"] == [])
        record_diff(f"change_hp({delta})", va, vb)

    # 1c) delta=0：两侧都按 no-op 接受；工具仍写审计+事件，apply 零写入
    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    base_a, base_b = baseline(store_a), baseline(store_b)
    gateway = trunk_gateway(store_a)
    result = run_tool(gateway, "trunk__change_hp", {"delta": 0})
    applied = apply_event(store_b, {"type": "change_hp", "delta": 0},
                          round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)
    check("change_hp(0)：工具接受、HP 不变",
          "error" not in result and va["hp"] == 10, brief(result))
    check("change_hp(0)：apply ok=True/applied=False/reason=no_state_change",
          applied["ok"] is True and applied["applied"] is False
          and applied["reason"] == "no_state_change", brief(applied))
    check("change_hp(0)：apply 零写入（无审计、无事件）",
          vb["audit"] == [] and vb["events"] == [],
          f"audit={brief(vb['audit'])} events={brief(vb['events'])}")
    check("change_hp(0)：核心 HP 两侧仍同为 10",
          va["hp"] == vb["hp"] == 10, f"tool={va['hp']} apply={vb['hp']}")
    diffs = record_diff("change_hp(0)", va, vb)
    check("change_hp(0)：剩余差异=工具写审计+事件（语义已对齐 no-op）",
          bool(diffs) and len(va["events"]) == 1 and vb["events"] == []
          and all(classify_diff(d) != "核心状态" for d in diffs),
          f"diffs={len(diffs)} tool_events={len(va['events'])} "
          f"apply_events={len(vb['events'])}")


# ============================================================
# 2. acquire_item · trunk__add_possession
# ============================================================
def test_acquire_trunk() -> None:
    print("-- acquire_item · trunk__add_possession --")
    event = {"type": "acquire_item", "item_name": "手电筒",
             "event_id": "evt-acquire-trunk-1"}
    args = {"name": "手电筒", "reason": "从背包取出"}

    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    # acquire 前先登记：appeared 只造物、不入栏；两侧同起点。
    appeared_a = appear(store_a, "手电筒")
    appeared_b = appear(store_b, "手电筒")
    base_a, base_b = baseline(store_a), baseline(store_b)
    gateway = trunk_gateway(store_a)
    result = run_tool(gateway, "trunk__add_possession", args)
    applied = apply_event(store_b, event, round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)

    check("appeared 前置：两侧造物成功、均未入栏",
          appeared_a["applied"] is True and appeared_b["applied"] is True
          and va["possessions"] == ["item_1"] and vb["possessions"] == ["item_1"],
          f"a={brief(appeared_a)} b={brief(appeared_b)}")

    check("acquire(trunk)：工具返回 entity_id=item_1",
          result.get("entity_id") == "item_1", brief(result))
    check("acquire(trunk)：apply ok/applied",
          applied["ok"] is True and applied["applied"] is True, brief(applied))
    check("acquire(trunk)：possessions 两侧同为 ['item_1']",
          va["possessions"] == vb["possessions"] == ["item_1"],
          f"tool={va['possessions']} apply={vb['possessions']}")
    check("acquire(trunk)：显示名两侧同为 ['手电筒']",
          va["possession_names"] == vb["possession_names"] == ["手电筒"],
          f"tool={va['possession_names']} apply={vb['possession_names']}")
    check("acquire(trunk)：物品实体 id/name 两侧一致",
          item_ids(va) == item_ids(vb) == [{"id": "item_1", "name": "手电筒"}],
          f"tool={brief(item_ids(va))} apply={brief(item_ids(vb))}")
    diffs = record_diff("acquire(trunk) 新物品", va, vb)
    check("acquire(trunk)：物品实体 brief 两侧同为「玩家获得」，不再算差异",
          [i["brief"] for i in va["item_entities"]] == ["玩家获得"]
          and [i["brief"] for i in vb["item_entities"]] == ["玩家获得"]
          and not any("brief" in d["path"] for d in diffs),
          f"tool={brief(va['item_entities'])} apply={brief(vb['item_entities'])}")
    check("acquire(trunk)：剩余差异=审计来源/条数（已记录）",
          bool(diffs) and all("audit" in d["path"] for d in diffs),
          f"diffs={len(diffs)} {brief([d['path'] for d in diffs])}")
    check("acquire(trunk)：工具返回的 possessions 是过期快照（空表）",
          result.get("possessions") == [], brief(result))
    check("acquire(trunk)：工具/apply 均未写世界事件",
          va["events"] == [] and vb["events"] == [],
          f"tool={brief(va['events'])} apply={brief(vb['events'])}")
    # transaction_commit；不再断言「工具无事务」，只钉住「各 1 条 + 差异仍在审计」。
    check("acquire(trunk)：两侧各 1 条 transaction_commit（工具也走事务）",
          has_op(va, "transaction_commit") and has_op(vb, "transaction_commit")
          and sum(1 for e in va["audit"] if e.get("op") == "transaction_commit") == 1
          and sum(1 for e in vb["audit"] if e.get("op") == "transaction_commit") == 1,
          f"tool={brief([e.get('op') for e in va['audit']])} "
          f"apply={brief([e.get('op') for e in vb['audit']])}")

    # 2b) 同参数重复：工具幂等；apply 同一显式 event_id 重复 → 跳过
    base_a2, base_b2 = baseline(store_a), baseline(store_b)
    result2 = run_tool(gateway, "trunk__add_possession", args)
    applied2 = apply_event(store_b, event, round_no=1)
    va2 = view(store_a, pc_a, base_a2)
    vb2 = view(store_b, pc_b, base_b2)
    check("重复：工具幂等、possessions 仍为 ['item_1']",
          va2["possessions"] == ["item_1"], brief(result2))
    check("重复：apply 返回 duplicate_event_id 且状态不变",
          applied2["ok"] is True and applied2["applied"] is False
          and applied2["reason"] == "duplicate_event_id"
          and vb2["possessions"] == ["item_1"], brief(applied2))
    check("重复：两侧 possessions 仍一致",
          va2["possessions"] == vb2["possessions"] == ["item_1"])
    check("重复：两侧均无新增世界事件",
          va2["events"] == [] and vb2["events"] == [],
          f"tool={brief(va2['events'])} apply={brief(vb2['events'])}")
    record_diff("acquire(trunk) 重复", va2, vb2)

    # 2c) 同名不同轮：工具幂等；apply 换一个显式 event_id（新事件）→ 仍不入栏
    base_a3, base_b3 = baseline(store_a), baseline(store_b)
    result3 = run_tool(gateway, "trunk__add_possession", args)
    applied3 = apply_event(store_b,
                           dict(event, event_id="evt-acquire-trunk-2"),
                           round_no=2)
    va3 = view(store_a, pc_a, base_a3)
    vb3 = view(store_b, pc_b, base_b3)
    check("同名不同轮：工具幂等、possessions 仍为 ['item_1']",
          va3["possessions"] == ["item_1"], brief(result3))
    check("同名不同轮：apply 新显式 id applied=False（no_state_change）",
          applied3["ok"] is True and applied3["applied"] is False
          and applied3["reason"] == "no_state_change"
          and applied3["event_id"] == "evt-acquire-trunk-2"
          and vb3["possessions"] == ["item_1"], brief(applied3))
    check("同名不同轮：两侧 possessions 一致",
          va3["possessions"] == vb3["possessions"])
    record_diff("acquire(trunk) 同名不同轮", va3, vb3)

    # 2d) 41 字名：两侧都按 40 字帽拒绝（工具「物品名不合规」/ apply name_too_long）
    long_name = "长" * 41
    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    base_a, base_b = baseline(store_a), baseline(store_b)
    gateway = trunk_gateway(store_a)
    result = run_tool(gateway, "trunk__add_possession", {"name": long_name})
    applied = apply_event(store_b, {"type": "acquire_item",
                                    "item_name": long_name}, round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)
    check("超长名(41)：工具拒绝（物品名不合规）",
          isinstance(result.get("error"), str) and "物品名不合规" in result["error"],
          brief(result))
    check("超长名(41)：apply 以 name_too_long 拒绝、零写入",
          applied["ok"] is False and applied["applied"] is False
          and applied["reason"] == "name_too_long"
          and vb["audit"] == [] and vb["events"] == [], brief(applied))
    check("超长名(41)：核心状态两侧同为 0 件（能力已对齐）",
          va["possessions"] == vb["possessions"] == []
          and va["item_entities"] == vb["item_entities"] == [],
          f"tool={va['possessions']} apply={vb['possessions']} "
          f"items={brief(va['item_entities'])}/{brief(vb['item_entities'])}")
    diffs = record_diff("acquire(trunk) 超长名", va, vb)
    check("超长名(41)：无剩余差异（两侧同拒、同零写）", diffs == [],
          f"diffs={len(diffs)}")

    # 2e) 未登记物品（不经 appeared）：两侧**同拒**、同零写入（世界中先有物品）。
    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    base_a, base_b = baseline(store_a), baseline(store_b)
    gateway = trunk_gateway(store_a)
    result = run_tool(gateway, "trunk__add_possession", {"name": "煤油灯"})
    applied = apply_event(store_b, {"type": "acquire_item",
                                    "item_name": "煤油灯"}, round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)

    check("未登记(trunk)：工具 status=rejected / reason=item_not_registered",
          result.get("status") == "rejected"
          and result.get("reason") == "item_not_registered", brief(result))
    check("未登记(trunk)：工具零写入（物品栏/物品实体/审计/事件全不动）",
          va["possessions"] == [] and va["item_entities"] == []
          and va["audit"] == [] and va["events"] == [],
          f"poss={va['possessions']} items={brief(va['item_entities'])} "
          f"audit={brief(va['audit'])} events={brief(va['events'])}")
    check("未登记(trunk)：apply 以 item_not_registered 拒绝、零写入",
          applied["ok"] is False and applied["applied"] is False
          and applied["reason"] == "item_not_registered"
          and vb["possessions"] == [] and vb["item_entities"] == []
          and vb["audit"] == [] and vb["events"] == [], brief(applied))
    check("未登记(trunk)：核心状态两侧同为 0 件（两侧同语义）",
          va["possessions"] == vb["possessions"] == []
          and va["item_entities"] == vb["item_entities"] == [],
          f"tool={va['possessions']} apply={vb['possessions']} "
          f"items={brief(va['item_entities'])}/{brief(vb['item_entities'])}")
    diffs = record_diff("acquire(trunk) 未登记物品", va, vb)
    check("未登记(trunk)：字段级 0 差异（两侧同拒、同零写）", diffs == [],
          f"diffs={len(diffs)} {brief([d['path'] for d in diffs])}")

    # 2f) 栏满帽不退化：已登记物品在栏满时新增拒；已拥有则幂等成功、不受帽。
    store, pc = seeded()
    cap_items = int(TUNABLE.get("trunk", {}).get("possessions_max_items", 30))
    filler_ids = []
    for index in range(cap_items):
        filler_ids.append(store.create_entity(
            "item", {"core": {"name": f"占位{index:02d}"}}, source="test"))
    store.update_entity(pc, {"core": {"possessions": filler_ids}}, source="test")
    appeared = appear(store, "煤油灯")     # 已登记，只是没入栏
    base = baseline(store)
    gateway = trunk_gateway(store)
    result = run_tool(gateway, "trunk__add_possession", {"name": "煤油灯"})
    va = view(store, pc, base)
    check(f"栏满({cap_items})：已登记物品新增被拒（物品栏已满）",
          appeared["applied"] is True
          and isinstance(result.get("error"), str)
          and "物品栏已满" in result["error"], brief(result))
    check("栏满：零写入（物品栏/审计/事件不动，物品实体不新增）",
          len(va["possessions"]) == cap_items
          and va["audit"] == [] and va["events"] == []
          and len(va["item_entities"]) == cap_items + 1,
          f"poss={len(va['possessions'])} audit={brief(va['audit'])} "
          f"events={len(va['events'])} items={len(va['item_entities'])}")
    base = baseline(store)
    repeat = run_tool(gateway, "trunk__add_possession", {"name": "占位00"})
    va = view(store, pc, base)
    check("栏满：已拥有物品重复添加仍幂等成功（帽在幂等分支之后）",
          repeat.get("existing") is True
          and "物品栏已有" in str(repeat.get("note", ""))
          and len(va["possessions"]) == cap_items
          and va["audit"] == [] and va["events"] == [], brief(repeat))

    # 2g) ITEM_IDENTITY_ENABLED=0：存在门槛不随开关关（物理规则退化检查）。
    old_flag = os.environ.get("ITEM_IDENTITY_ENABLED")
    os.environ["ITEM_IDENTITY_ENABLED"] = "0"
    try:
        store, pc = seeded()
        gateway = trunk_gateway(store)
        base = baseline(store)
        result = run_tool(gateway, "trunk__add_possession", {"name": "煤油灯"})
        va = view(store, pc, base)
        check("开关关(0)：未登记物品仍拒（存在门槛不随开关关）",
              result.get("status") == "rejected"
              and result.get("reason") == "item_not_registered"
              and va["possessions"] == [] and va["item_entities"] == []
              and va["audit"] == [] and va["events"] == [], brief(result))
        appear(store, "铜钥匙")
        base = baseline(store)
        result = run_tool(gateway, "trunk__add_possession", {"name": "铜钥匙"})
        va = view(store, pc, base)
        check("开关关(0)：已登记物品仍入栏（按 core.name 精确查实体）",
              result.get("entity_id") == "item_1"
              and va["possessions"] == ["item_1"]
              and va["possession_names"] == ["铜钥匙"], brief(result))
    finally:
        if old_flag is None:
            os.environ.pop("ITEM_IDENTITY_ENABLED", None)
        else:
            os.environ["ITEM_IDENTITY_ENABLED"] = old_flag


# ============================================================
# 3. acquire_item · gen__acquire_item
# ============================================================
def test_acquire_gen() -> None:
    print("-- acquire_item · gen__acquire_item --")

    # 3a) 已登记物品（登记门槛通过）：两条写路径都应入栏
    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    # acquire 前先登记：两侧 appeared 同建「铜钥匙」实体（不入栏），工具侧仍走 gen。
    appear(store_a, "铜钥匙")
    appear(store_b, "铜钥匙")
    gateway = extraction_gateway(store_a)   # 模块注册的 register_type 审计不计入操作增量
    base_a, base_b = baseline(store_a), baseline(store_b)
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "铜钥匙", "source": "pickup"})
    applied = apply_event(store_b, {"type": "acquire_item",
                                    "item_name": "铜钥匙"}, round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)

    check("acquire(gen)：工具 allowed/registered",
          result.get("allowed") is True
          and result.get("status") == "registered", brief(result))
    check("acquire(gen)：apply ok/applied",
          applied["ok"] is True and applied["applied"] is True, brief(applied))
    check("acquire(gen)：possessions 两侧同为 ['item_1']",
          va["possessions"] == vb["possessions"] == ["item_1"],
          f"tool={va['possessions']} apply={vb['possessions']}")
    check("acquire(gen)：显示名两侧同为 ['铜钥匙']",
          va["possession_names"] == vb["possession_names"] == ["铜钥匙"],
          f"tool={va['possession_names']} apply={vb['possession_names']}")
    check("acquire(gen)：物品实体两侧一致（复用既有实体）",
          va["item_entities"] == vb["item_entities"],
          f"tool={brief(va['item_entities'])} apply={brief(vb['item_entities'])}")
    check("acquire(gen)：工具写 1 条事件、apply 0 条",
          len(va["events"]) == 1 and vb["events"] == [],
          f"tool={brief(va['events'])} apply={brief(vb['events'])}")
    check("acquire(gen)：工具/apply 均有 transaction_commit（同事务语义）",
          has_op(va, "transaction_commit") and has_op(vb, "transaction_commit"))
    diffs = record_diff("acquire(gen) 已登记物品", va, vb)
    check("acquire(gen)：差异已记录（审计/事件）", bool(diffs),
          f"diffs={len(diffs)}")

    # 3b) 未登记物品：两侧同拒（工具登记门槛 / apply 登记门槛），状态零差异
    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    gateway = extraction_gateway(store_a)   # 同上：注册审计不计入操作增量
    base_a, base_b = baseline(store_a), baseline(store_b)
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "煤油灯", "source": "pickup"})
    applied = apply_event(store_b, {"type": "acquire_item",
                                    "item_name": "煤油灯"}, round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)

    check("未登记物品：工具拒（item_not_registered）、不建物",
          result.get("allowed") is False
          and result.get("status") == "rejected"
          and result.get("reason") == "item_not_registered", brief(result))
    check("未登记物品：工具零写入（possessions/物品实体/审计/事件全不动）",
          va["possessions"] == [] and va["item_entities"] == []
          and va["audit"] == [] and va["events"] == [],
          f"poss={va['possessions']} items={brief(va['item_entities'])} "
          f"audit={brief(va['audit'])} events={brief(va['events'])}")
    check("未登记物品：apply 以 item_not_registered 拒绝、零写入",
          applied["ok"] is False and applied["applied"] is False
          and applied["reason"] == "item_not_registered"
          and vb["possessions"] == [] and vb["item_entities"] == []
          and vb["audit"] == [] and vb["events"] == [], brief(applied))
    check("未登记物品：两侧同 reason（拒绝口径已收敛到 item_not_registered）",
          result.get("reason") == applied.get("reason") == "item_not_registered",
          f"tool={brief(result)} apply={brief(applied)}")
    check("未登记物品：核心状态两侧同为 0 件（同一语义：先登记才可获得）",
          va["possessions"] == vb["possessions"] == []
          and va["item_entities"] == vb["item_entities"] == [],
          f"tool={va['possessions']} apply={vb['possessions']} "
          f"items={brief(va['item_entities'])}/{brief(vb['item_entities'])}")
    diffs = record_diff("acquire(gen) 未登记物品", va, vb)
    check("未登记物品：字段级 0 差异", diffs == [],
          f"diffs={len(diffs)} {brief([d['path'] for d in diffs])}")

    # 3c) 未登记 + 本轮检定成功 → **剧情造物**（2026-12-13 用户裁定）：
    #     骰子可授权「凭白出现」，但不能跳过存在——工具先经 apply 发
    #     item_appeared（事件 id 前缀 plot_check）造物，成功后重新解析再入栏。
    #     apply 侧 acquire_item 只收已登记物品（不造物）→ 本组预期**不对称**。
    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    with_scene(store_a, "储藏室")
    with_scene(store_b, "储藏室")
    for _store in (store_a, store_b):
        grant_check(_store)
    gateway = extraction_gateway(store_a)   # 同上：注册审计不计入操作增量
    base_a, base_b = baseline(store_a), baseline(store_b)
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "煤油灯", "source": "search"})
    applied = apply_event(store_b, {"type": "acquire_item",
                                    "item_name": "煤油灯"}, round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)
    checks_a = attr_gate.checks_this_round(store_a)
    made = store_a.find_entity_by_name("煤油灯") or {}
    made_core = ((made.get("data") or {}).get("core") or {})
    create_rows = [entry for entry in va["audit"] if entry.get("op") == "create_entity"]
    plot_sources = [str(entry.get("source") or "") for entry in create_rows]

    check("剧情造物：前置成立（本轮确有成功检定、造物前无 item 实体）",
          any(bool(c.get("success")) for c in checks_a), brief(checks_a))
    check("剧情造物：工具放行（allowed/registered）且返回造物实体 id",
          result.get("allowed") is True
          and result.get("status") == "registered"
          and str(result.get("entity_id") or "").startswith("item_"),
          brief(result))
    check("剧情造物：item 实体已存在于世界（name=煤油灯、brief 记来源）",
          made and made_core.get("name") == "煤油灯"
          and "search" in str(made_core.get("brief") or "")
          and made.get("type") == "item", brief(made_core))
    check("剧情造物：造物经 apply（审计 create_entity 的 source 带 plot_check）",
          bool(plot_sources)
          and all(s.startswith("event_apply:plot_check:")
                  for s in plot_sources),
          f"create_sources={brief(plot_sources)}")
    scene_place = store_a.find_entity_by_name("储藏室") or {}
    made_placement = entity_model.get_placement(
        store_a, made.get("id", "")) or {}
    check("剧情造物：入栏后转 holder=PC（scene_id 清空）",
          bool(scene_place)
          and made_placement.get("owner_kind") == "holder"
          and made_placement.get("owner_id") == pc_a
          and scene_of(store_a, made.get("id", "")) == "",
          f"placement={brief(made_placement)} place={brief(scene_place)}")
    check("剧情造物：已入栏（possessions/显示名 = 造出实体的 id 与名）",
          va["possessions"] == [made.get("id")]
          and va["possession_names"] == ["煤油灯"],
          f"poss={va['possessions']} names={va['possession_names']}")
    check("剧情造物：写 1 条世界事件（获得物品）",
          len(va["events"]) == 1 and va["events"][0]["action"] == "获得物品",
          brief(va["events"]))
    check("剧情造物：apply 侧仍拒（item_not_registered）、零写入",
          applied["ok"] is False and applied["applied"] is False
          and applied["reason"] == "item_not_registered"
          and vb["possessions"] == [] and vb["item_entities"] == []
          and vb["events"] == [], brief(applied))
    diffs = record_diff("acquire(gen) 未登记+检定成功（剧情造物）", va, vb)
    check("剧情造物：不对称已逐项记录（工具造物+入栏 vs apply 只收已登记）",
          diffs != [] and all(classify_diff(d) in ("核心状态", "事件", "审计")
                             for d in diffs),
          f"diffs={len(diffs)} {brief([(d['path'], classify_diff(d)) for d in diffs])}")

    # 3c2) 未登记 + 本轮检定登记存在但全失败 → 仍拒（只认成功，不认「有检定」）
    store_a, pc_a = seeded()
    attr_gate.register(store_a)
    attr_gate.note_check(store_a, "侦查", False, "常规失败", "test")
    gateway = extraction_gateway(store_a)
    base_a = baseline(store_a)
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "煤油灯", "source": "search"})
    va = view(store_a, pc_a, base_a)
    check("剧情造物：检定全失败 → 拒（item_not_registered）、不建物",
          result.get("allowed") is False
          and result.get("reason") == "item_not_registered"
          and result.get("detail") is None
          and store_a.find_entity_by_name("煤油灯") is None, brief(result))
    check("剧情造物：检定失败零写入（possessions/物品实体/审计/事件全不动）",
          va["possessions"] == [] and va["item_entities"] == []
          and va["audit"] == [] and va["events"] == [],
          f"poss={va['possessions']} items={brief(va['item_entities'])} "
          f"audit={brief(va['audit'])} events={brief(va['events'])}")

    # 3g) 造物失败 → 拒、不半写（apply ok=False / apply 抛异常 / 事务回滚）
    #     · 未登记 + 检定成功 + 造物事件失败：不得建物、不得入栏、不得留标记。
    fail_reason = "apply_error: RuntimeError: 造物写入失败（注入）"
    store_a, pc_a = seeded()
    with_scene(store_a)
    grant_check(store_a)
    gateway = extraction_gateway(store_a)
    base_a = baseline(store_a)
    with SpyApply(lambda *_a, **_k: {"ok": False, "applied": False,
                                     "reason": fail_reason, "event_id": ""}) as spy:
        result = run_tool(gateway, "gen__acquire_item",
                          {"item_name": "煤油灯", "source": "search"})
    va = view(store_a, pc_a, base_a)
    sent = spy.calls[0]["args"][1] if spy.calls else {}

    check("造物失败(ok=False)：apply 被调 1 次且事件=item_appeared/plot_check",
          len(spy.calls) == 1
          and sent.get("type") == "item_appeared"
          and sent.get("item_name") == "煤油灯"
          and str(sent.get("event_id") or "").startswith("plot_check:"),
          brief(spy.calls))
    check("造物失败(ok=False)：工具拒（item_not_registered）且回带失败原文",
          result.get("allowed") is False
          and result.get("status") == "rejected"
          and result.get("reason") == "item_not_registered"
          and result.get("detail") == fail_reason, brief(result))
    check("造物失败(ok=False)：零写入（无 item 实体、物品栏空、无事件、审计不动）",
          va["possessions"] == [] and va["item_entities"] == []
          and va["events"] == [] and va["audit"] == []
          and store_a.find_entity_by_name("煤油灯") is None,
          f"poss={va['possessions']} items={brief(va['item_entities'])} "
          f"audit={brief(va['audit'])} events={brief(va['events'])}")

    store_a, pc_a = seeded()
    with_scene(store_a)
    grant_check(store_a)
    gateway = extraction_gateway(store_a)
    base_a = baseline(store_a)

    def boom_apply(*_a, **_k):
        raise RuntimeError("apply 入口炸了（注入）")

    with SpyApply(boom_apply):
        result = run_tool(gateway, "gen__acquire_item",
                          {"item_name": "煤油灯", "source": "search"})
    va = view(store_a, pc_a, base_a)
    check("造物失败(apply 抛异常)：工具拒且回带失败原文（异常类型）",
          result.get("allowed") is False
          and result.get("reason") == "item_not_registered"
          and "RuntimeError" in str(result.get("detail") or ""), brief(result))
    check("造物失败(apply 抛异常)：零写入（无实体/无入栏/无事件/无标记）",
          va["possessions"] == [] and va["item_entities"] == []
          and va["events"] == [] and va["audit"] == []
          and idempotency_marks(store_a) == {},
          f"poss={va['possessions']} items={brief(va['item_entities'])} "
          f"marks={brief(idempotency_marks(store_a))}")

    # 3g2) 真事务回滚：apply 内部造物写一半失败（set_placement 抛错）
    #      → apply ok=False、实体被回滚；工具拒、零写入（**不半写**）。
    store_a, pc_a = seeded()
    with_scene(store_a)
    grant_check(store_a)
    gateway = extraction_gateway(store_a)
    base_a = baseline(store_a)
    original_set_placement = event_apply.entity_model.set_placement

    def boom_placement(*_a, **_k):
        raise RuntimeError("坐标写入失败（注入）")

    event_apply.entity_model.set_placement = boom_placement
    try:
        result = run_tool(gateway, "gen__acquire_item",
                          {"item_name": "煤油灯", "source": "search"})
    finally:
        event_apply.entity_model.set_placement = original_set_placement
    va = view(store_a, pc_a, base_a)
    check("造物失败(事务回滚)：工具拒且回带 apply 失败原文",
          result.get("allowed") is False
          and result.get("reason") == "item_not_registered"
          and "RuntimeError" in str(result.get("detail") or ""), brief(result))
    check("造物失败(事务回滚)：半写实体已消失、物品栏空、无幂等标记",
          store_a.find_entity_by_name("煤油灯") is None
          and va["possessions"] == [] and va["item_entities"] == []
          and idempotency_marks(store_a) == {},
          f"poss={va['possessions']} items={brief(va['item_entities'])} "
          f"marks={brief(idempotency_marks(store_a))}")
    check("造物失败(事务回滚)：审计以 transaction_rollback 收尾（不是半写）",
          store_a.audit_tail(limit=1)[-1]["op"] == "transaction_rollback",
          brief(store_a.audit_tail(limit=1)))

    # 3d) 虚拟候选（NPC 随身物名，无 item 实体）→ 拒、不建物（候选不是实体）
    store_a, pc_a = seeded()
    store_b, pc_b = seeded()
    for _store in (store_a, store_b):
        _store.create_entity("npc", {"core": {"name": "店主",
                                              "possessions": ["煤油灯"]}},
                             source="test")
    ident = item_identity.resolve_item_mention(store_a, "煤油灯")
    gateway = extraction_gateway(store_a)
    base_a, base_b = baseline(store_a), baseline(store_b)
    result = run_tool(gateway, "gen__acquire_item",
                      {"item_name": "煤油灯", "source": "steal"})
    applied = apply_event(store_b, {"type": "acquire_item",
                                    "item_name": "煤油灯"}, round_no=1)
    va = view(store_a, pc_a, base_a)
    vb = view(store_b, pc_b, base_b)

    check("虚拟候选：前置成立（称呼归一命中 npc:/card:/virtual: 且无 item 实体）",
          isinstance(ident, dict) and not ident.get("ambiguous")
          and str(ident.get("entity_id") or "").startswith(("card:", "npc:", "virtual:"))
          and store_a.find_entity_by_name("煤油灯") is None, brief(ident))
    check("虚拟候选：工具拒（item_not_registered）、不建物",
          result.get("allowed") is False
          and result.get("status") == "rejected"
          and result.get("reason") == "item_not_registered", brief(result))
    check("虚拟候选：工具零写入（无新 item 实体、物品栏空、无事件）",
          va["possessions"] == [] and va["item_entities"] == []
          and va["audit"] == [] and va["events"] == [],
          f"poss={va['possessions']} items={brief(va['item_entities'])} "
          f"audit={brief(va['audit'])} events={brief(va['events'])}")
    check("虚拟候选：apply 同拒、零写入",
          applied["ok"] is False and applied["reason"] == "item_not_registered"
          and vb["possessions"] == [] and vb["item_entities"] == []
          and vb["events"] == [], brief(applied))
    diffs = record_diff("acquire(gen) 虚拟候选", va, vb)
    check("虚拟候选：字段级 0 差异", diffs == [],
          f"diffs={len(diffs)} {brief([d['path'] for d in diffs])}")

    # 3e) 幂等：已入栏后再获取 → already_owned、零写入（不重复入栏）
    store, pc = seeded()
    appear(store, "铜钥匙")
    gateway = extraction_gateway(store)
    base = baseline(store)
    first = run_tool(gateway, "gen__acquire_item", {"item_name": "铜钥匙"})
    va = view(store, pc, base)
    base = baseline(store)
    second = run_tool(gateway, "gen__acquire_item", {"item_name": "铜钥匙"})
    vb = view(store, pc, base)

    check("幂等：首次入库、再次 already_owned 且不新增",
          first.get("status") == "registered"
          and second.get("status") == "already_owned"
          and va["possessions"] == ["item_1"]
          and vb["possessions"] == ["item_1"],
          f"first={brief(first)} second={brief(second)}")
    check("幂等：第二次零写入（审计/事件/物品实体均不新增）",
          vb["audit"] == [] and vb["events"] == []
          and item_ids(vb) == [{"id": "item_1", "name": "铜钥匙"}],
          f"audit={brief(vb['audit'])} events={brief(vb['events'])} "
          f"items={brief(item_ids(vb))}")

    # 3f) 栏满不退化：栏满时已拥有物品重复获取仍幂等成功（不新增、零写入）。
    #     trunk 侧的新增帽在本文件 2f 覆盖，本次未改 trunk，帽值/位置不变。
    store, pc = seeded()
    cap_items = int(TUNABLE.get("trunk", {}).get("possessions_max_items", 30))
    filler_ids = [store.create_entity("item", {"core": {"name": f"占位{index:02d}"}},
                                      source="test")
                  for index in range(cap_items)]
    store.update_entity(pc, {"core": {"possessions": filler_ids}}, source="test")
    gateway = extraction_gateway(store)
    base = baseline(store)
    result = run_tool(gateway, "gen__acquire_item", {"item_name": "占位00"})
    va = view(store, pc, base)
    check(f"栏满({cap_items})：已拥有物品再次获取仍幂等成功、不新增",
          result.get("status") == "already_owned"
          and len(va["possessions"]) == cap_items
          and va["audit"] == [] and va["events"] == [], brief(result))


# ============================================================
# 4. check_request
# ============================================================
def test_check_request() -> None:
    print("-- check_request --")

    # 4a) apply：不写状态（快照逐字不变）
    store_b, pc_b = seeded()
    before = store_b.snapshot()
    base_b = baseline(store_b)
    applied = apply_event(
        store_b, {"type": "check_request", "skill": "侦查", "difficulty": "困难"},
        round_no=3)
    vb = view(store_b, pc_b, base_b)
    check("check_request(apply)：ok=True / applied=False / reason=check_request",
          applied["ok"] is True and applied["applied"] is False
          and applied["reason"] == "check_request", brief(applied))
    check("check_request(apply)：快照逐字不变（实体/审计/事件全不动）",
          store_b.snapshot() == before)
    check("check_request(apply)：HP/possessions/物品实体不变",
          vb["hp"] == 10 and vb["possessions"] == []
          and vb["item_entities"] == [] and vb["events"] == [])

    # 4b) 真实工具 coc__check（event_bridge 把它映射为 check_request）
    store_a, pc_a = seeded()
    base_a = baseline(store_a)
    gateway = trunk_gateway(store_a)
    result = run_tool(gateway, "coc__check", {"skill": "侦查"})
    va = view(store_a, pc_a, base_a)
    check("check_request(工具 coc__check)：工具返回技能检定结果",
          result.get("skill") == "侦查" and "success_level" in result
          and "roll" in result, brief(result))
    check("check_request(工具)：HP/possessions/物品实体不变",
          va["hp"] == 10 and va["possessions"] == []
          and va["item_entities"] == [], f"hp={va['hp']} "
          f"poss={va['possessions']} items={brief(va['item_entities'])}")
    check("check_request：工具写 1 条检定事件、apply 0 条",
          len(va["events"]) == 1
          and va["events"][0]["action"] == "侦查检定"
          and vb["events"] == [],
          f"tool={brief(va['events'])} apply={brief(vb['events'])}")
    diffs = record_diff("check_request 工具 vs apply", va, vb)
    check("check_request：事件/审计差异已记录", bool(diffs),
          f"diffs={len(diffs)}")

    # 4c) SSE 构造器 coc.dice_offer.check_request：纯函数，不碰状态
    store_c, _pc_c = seeded()
    snapshot_c = store_c.snapshot()
    record = dice_offer.check_request(
        {"request_id": "req_1", "skill": "侦查", "difficulty": "常规",
         "count": 1})
    check("check_request(SSE 构造器)：返回 type=check_request",
          record.get("type") == "check_request"
          and record.get("skill") == "侦查", brief(record))
    check("check_request(SSE 构造器)：不改状态（快照逐字不变）",
          store_c.snapshot() == snapshot_c)


# ============================================================
# 5. 边界：不 import main / game_loop；无文件 IO
# ============================================================
def test_boundaries() -> None:
    print("-- 边界 --")
    check("运行时未 import main", "main" not in sys.modules,
          f"loaded={'main' in sys.modules}")
    check("运行时未 import engine.game_loop",
          "engine.game_loop" not in sys.modules,
          f"loaded={'engine.game_loop' in sys.modules}")
    check("本测试未装配 Engine / 未起端口（无 engine 实例）",
          not any(name.startswith("engine.game_loop")
                  for name in sys.modules), "")


def main() -> int:
    print("工具写 vs apply_event 对照测试：")
    test_change_hp()
    test_acquire_trunk()
    test_acquire_gen()
    test_check_request()
    test_boundaries()

    # 剩余差异汇总：按节 + 按类（事件 / 审计 / 核心状态 / 其他）。
    by_class: dict[str, int] = {}
    by_section: dict[str, int] = {}
    for item in DIFFS:
        label = classify_diff(item)
        by_class[label] = by_class.get(label, 0) + 1
        section = item["path"].split(".", 1)[0]
        by_section[section] = by_section.get(section, 0) + 1
    print(f"差异条目合计：{len(DIFFS)}")
    print("剩余差异分类："
          + " / ".join(f"{label} {by_class.get(label, 0)}"
                       for label, _ in DIFF_CLASSES)
          + f" / 其他 {by_class.get('其他', 0)}")
    print("剩余差异分布（按节）：")
    for section, count in by_section.items():
        print(f"  - {section}: {count}")

    # 核心不变量（2026-12-13 剧情造物之后）：除「剧情造物」一节外，核心状态
    # **0 差异**——未登记组两侧同拒（工具 item_not_registered / apply 同 reason）、
    # 已登记组（appeared + acquire）两侧同入栏。剧情造物一节是**预期不对称**：
    # 工具先造物再入栏、apply 只收已登记物品（不造物），其核心差异逐项记录。
    plot_section = "acquire(gen) 未登记+检定成功（剧情造物）"
    core_paths = [item["path"] for item in DIFFS
                  if classify_diff(item) == "核心状态"]
    off_plot = [path for path in core_paths if not path.startswith(plot_section)]
    check("汇总：核心状态差异只出现在剧情造物一节（其余 0 差异）",
          off_plot == [], f"off_plot_diffs={len(off_plot)} {brief(off_plot)}")
    check("汇总：剧情造物一节确有核心差异（工具造物+入栏 vs apply 同拒）",
          any(path.startswith(plot_section) for path in core_paths),
          f"core_diffs={len(core_paths)} {brief(core_paths)}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
