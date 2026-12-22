# -*- coding: utf-8 -*-
"""strict_commit 结算 HP 迁 hp_change
=================================================


覆盖
----
1. **扣血仍正确**：``strict_commit._apply_hp`` → HP 10→7、返回
   ``{"hp": -3, "event_saved": True}``、世界事件 detail 逐字不变、apply
   幂等标记（round=5 / type=change_hp）落在同一事务结果里；
2. **确实改了路**：源码静态断言——``_apply_hp`` 里出现
   ``hp_change.resource_change``，不再有 ``.set_hp(`` / ``update_entity``；
   运行时 spy 断言实参 ``resource="hp"`` / ``delta=-amount``、``source="settlement"``、
   ``cause="settlement"``、``evidence=None``、``rules`` / ``round_no`` 透传；
3. **无 evidence 的结算允许**：settlement 事件不落 ``injury_claims``；
   ``hp_change`` 直接以 ``source="settlement" / "mechanical"`` 负 delta 无
   evidence 也 applied=True（facade 不新增举证闸门）；
4. **trunk 举证要求不变**：``trunk__change_hp`` 负 delta 缺 evidence →
   ``rejected / missing_evidence``、零写入；
5. **不重复 / 不回退**：一次结算只扣一次、只写一条世界事件、只落一个标记；
   amount=0 再结算 → ``hp=0`` 且零新写（不回退、不二次扣）；
6. **失败回滚**：``rules.set_hp`` 真写后抛错 → apply 整笔回滚（HP 还原、
   无标记、无事件、无 claim），失败原文随返回值给出；
7. **失败降级**：facade 自己抛异常 → 只留 trace + ``hp=0``，不炸整轮、
   不回退旧直写；
8. **事件账失败位**：HP 已扣、``append_event`` 抛错 → ``event_saved=False``
   + trace ``event_persist_failed``（两套事实面不一致必须可查）；
9. **settle 全链**：主 kind=hp 与「次冲突 HP」两条真调用路径（不调 LLM 的
   失败分支）都把 HP 落到同一个写口。

运行：``python -X utf8 -B tests/test_strict_hp_change.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 唯一写点 / 分工原则：HP 只经 ``rules.set_hp``（apply 事务内）；strict 结算
  不再直写，多入口共用一个 facade、一个写者。
· AI 判断权保留：结算数额由骰点/规则定，evidence 是 KP 草稿原句；程序不
  从正文抠数字、不替 KP 编证据（settlement 天然无证据）。
· 可证伪优先：静态断言 + spy 实参 + 快照/事件/claim 逐项断言，任一条被复跑
  推翻即改判。
· 开关法 / 剃刀：纯测试，不改默认开关、不新增配置/后台。
"""
from __future__ import annotations

import asyncio
import ast
import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.hp_change as hp_change  # noqa: E402
import coc.strict_commit as strict_commit  # noqa: E402
from coc.trunk_tools import (  # noqa: E402
    INJURY_CLAIMS_TYPE,
    register_trunk_tools,
)
from coc.rules_engine import RulesEngine  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
RESULT_KEYS = {"hp", "event_saved"}
EVENT_LIMIT = 100000


# ============================================================
# 基础工具
# ============================================================
def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else "  " + detail))


def brief(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)[:360]
    except (TypeError, ValueError):
        return str(value)[:360]


class Trace:
    """收集 trace 调用：[(phase, event, text), ...]。"""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def __call__(self, *args) -> None:
        row = tuple(str(x) for x in args) + ("", "", "")
        self.rows.append((row[0], row[1], row[2]))

    def has(self, event: str) -> bool:
        return any(r[1] == event for r in self.rows)

    def texts(self, event: str) -> list[str]:
        return [r[2] for r in self.rows if r[1] == event]


def seeded(hp: int = 10, hp_max: int = 12, san: int = 10,
           round_no: int = 5):
    store = StateStore()
    store.set_round(round_no)
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max, "san": san}},
        source="test")
    strict_commit.register(store)      # strict 的扩展类型（records/draft）
    return store, pc


def rules_for(store: StateStore):
    gateway = ToolGateway()
    rules = RulesEngine()
    rules.setup_tools(gateway, store)
    register_trunk_tools(gateway, store, rules)
    return gateway, rules


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def san_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["san"])


def typed(store: StateStore, name: str) -> dict:
    table = (store.snapshot().get("typed_data") or {}).get(name) or {}
    return dict(table) if isinstance(table, dict) else {}


def marks_of(store: StateStore) -> dict:
    return typed(store, "event_apply")


def claims_of(store: StateStore) -> dict:
    return typed(store, INJURY_CLAIMS_TYPE)


def world_events(store: StateStore) -> list[dict]:
    return [dict(e) for e in store.get_events(limit=EVENT_LIMIT)]


# ============================================================
# 1. 扣血仍正确（返回 / HP / 世界事件 / 幂等标记）
# ============================================================
def test_settle_deduction() -> None:
    print("-- 结算扣血：HP 10→7，返回与事件保持 --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = rules_for(store)
    trace = Trace()

    res = strict_commit._apply_hp(store, rules, 3, trace=trace, round_no=5)

    check("返回键恰为 {hp, event_saved}",
          set(res) == RESULT_KEYS, brief(res))
    check("返回 hp=-3 / event_saved=True",
          res.get("hp") == -3 and res.get("event_saved") is True, brief(res))
    check("HP 10→7", hp_of(store, pc) == 7, "hp=%d" % hp_of(store, pc))
    events = world_events(store)
    check("世界事件仍 1 条且 detail 逐字不变",
          [e.get("detail") for e in events] == ["10→7（严格提交·骰点结算）"],
          brief([e.get("detail") for e in events]))
    marks = marks_of(store)
    check("apply 幂等标记：1 条 / type=change_hp / round=5",
          len(marks) == 1
          and list(marks.values())[0].get("type") == "change_hp"
          and list(marks.values())[0].get("round") == 5, brief(marks))
    check("无 evidence → 不落 injury_claims", claims_of(store) == {},
          brief(claims_of(store)))
    check("trace 记 settle_hp", trace.has("settle_hp"), str(trace.rows))


# ============================================================
# 2. 确实改调 hp_change（静态 + spy 实参）
# ============================================================
def test_clamp_to_hp_max_readback() -> None:
    print("-- hp 返回值 = apply 后真实变动（含 hp_max clamp 回读）--")
    store, pc = seeded(hp=15, hp_max=12, round_no=5)   # 非法态：HP 超上限
    _gateway, rules = rules_for(store)
    res = strict_commit._apply_hp(store, rules, 1, round_no=5)
    check("HP 超上限：apply 按 hp_max clamp 到 12",
          hp_of(store, pc) == 12, "hp=%d" % hp_of(store, pc))
    check("返回 hp=-3（真实变动，不是本地推算 -1）",
          res.get("hp") == -3, brief(res))
    check("世界事件 detail 用回读值 15→12",
          [e.get("detail") for e in world_events(store)]
          == ["15→12（严格提交·骰点结算）"],
          brief([e.get("detail") for e in world_events(store)]))


def _callee_name(node: ast.Call) -> str:
    """调用名：``f(...)`` → 'f'，``a.b(...)`` → 'b'（与 test_hp_writers 同口径）。"""
    func = node.func
    if isinstance(func, ast.Attribute):
        return str(func.attr)
    if isinstance(func, ast.Name):
        return str(func.id)
    return ""


def _called_names(func) -> list[str]:
    tree = ast.parse(inspect.getsource(func))
    return [_callee_name(n) for n in ast.walk(tree) if isinstance(n, ast.Call)]


def test_routes_through_hp_change() -> None:
    print("-- _apply_hp 确实改调 resource_change --")
    names = _called_names(strict_commit._apply_hp)
    check("_apply_hp 里调用 hp_change.resource_change",
          "resource_change" in names, str(names))
    check("_apply_hp 不再直写 rules.set_hp(",
          "set_hp" not in names, str(names))
    check("_apply_hp 不再 update_entity 直写",
          "update_entity" not in names, str(names))

    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = rules_for(store)
    calls: list[dict] = []
    original = hp_change.resource_change

    def spy(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return original(*args, **kwargs)

    hp_change.resource_change = spy
    try:
        strict_commit._apply_hp(store, rules, 2, round_no=5)
    finally:
        hp_change.resource_change = original

    sent = calls[0] if calls else {"args": (), "kwargs": {}}
    kw = sent.get("kwargs") or {}
    check("恰调 resource_change 1 次（state 为同一 store / resource=hp）",
          len(calls) == 1 and sent["args"][0] is store
          and sent["args"][1] == "hp", brief(kw))
    check("delta = -amount（-2）", sent["args"][2] == -2, brief(kw))
    check("source=settlement / cause=settlement",
          kw.get("source") == "settlement" and kw.get("cause") == "settlement",
          brief(kw))
    check("evidence=None（结算无草稿原句）",
          "evidence" in kw and kw.get("evidence") is None, brief(kw))
    check("rules / round_no 透传",
          kw.get("rules") is rules and kw.get("round_no") == 5, brief(kw))
    check("HP 10→8（正好扣一次）", hp_of(store, pc) == 8,
          "hp=%d" % hp_of(store, pc))


# ============================================================
# 3. 无 evidence 的结算允许（item 2）
# ============================================================
def test_mechanical_without_evidence() -> None:
    print("-- settlement / mechanical 无 evidence 允许 --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = rules_for(store)
    res = hp_change.change_hp(
        store, -2, cause="mechanical", source="mechanical", evidence=None,
        round_no=5, rules=rules)
    check("mechanical 无 evidence：ok/applied 为真、HP 10→8",
          res.get("ok") is True and res.get("applied") is True
          and hp_of(store, pc) == 8, brief(res))
    check("mechanical 无 evidence：不落 injury_claims",
          claims_of(store) == {}, brief(claims_of(store)))


def test_trunk_still_requires_evidence() -> None:
    print("-- trunk 举证要求不变（负 delta 缺 evidence 拒绝） --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gateway, _rules = rules_for(store)
    out = asyncio.run(gateway.execute("trunk__change_hp", {"delta": -3}))
    check("trunk 负 delta 缺 evidence：rejected / missing_evidence",
          out.get("status") == "rejected"
          and out.get("reason") == "missing_evidence", brief(out))
    check("trunk 拒绝时零写入（HP=10 / 无事件 / 无 claim）",
          hp_of(store, pc) == 10 and world_events(store) == []
          and claims_of(store) == {},
          f"hp={hp_of(store, pc)} ev={len(world_events(store))}")


# ============================================================
# 4. 不重复 / 不回退
# ============================================================
def test_no_double_write() -> None:
    print("-- 不重复 / 不回退 --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = rules_for(store)
    strict_commit._apply_hp(store, rules, 3, round_no=5)
    check("一次结算只扣一次（HP 10→7，不是 4）",
          hp_of(store, pc) == 7, "hp=%d" % hp_of(store, pc))
    check("只 1 条世界事件 / 1 个幂等标记",
          len(world_events(store)) == 1 and len(marks_of(store)) == 1,
          f"ev={len(world_events(store))} marks={len(marks_of(store))}")

    res = strict_commit._apply_hp(store, rules, 0, round_no=5)
    check("amount=0：hp=0 且零新写（不回退、不二次扣）",
          res == {"hp": 0} and hp_of(store, pc) == 7
          and len(world_events(store)) == 1 and len(marks_of(store)) == 1,
          f"{brief(res)} hp={hp_of(store, pc)}")

    # 已 0 血再结算：仍不写（clamp 后同值）
    store2, pc2 = seeded(hp=0, hp_max=12, round_no=5)
    _g2, rules2 = rules_for(store2)
    res2 = strict_commit._apply_hp(store2, rules2, 3, round_no=5)
    check("HP=0 时再扣：返回 hp=0 / 无事件 / 无标记",
          res2 == {"hp": 0} and hp_of(store2, pc2) == 0
          and world_events(store2) == [] and marks_of(store2) == {},
          brief(res2))


# ============================================================
# 5. 失败回滚（apply 事务）
# ============================================================
class HalfWriteRules:
    """先真写 set_hp，再抛错：用来验证 apply 的整笔回滚。"""

    def __init__(self, inner, store: StateStore) -> None:
        self.inner = inner
        self.store = store
        self.calls = 0

    def set_hp(self, pc, new):
        self.calls += 1
        self.inner.set_hp(pc, new)      # 真写进 store
        raise RuntimeError("半写后失败")


def test_failure_rollback() -> None:
    print("-- 失败回滚（set_hp 半写后抛错）--")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, inner = rules_for(store)
    rules = HalfWriteRules(inner, store)
    trace = Trace()

    res = strict_commit._apply_hp(store, rules, 3, trace=trace, round_no=5)

    check("失败位：hp=0 + error 原文（含类型与消息）",
          res.get("hp") == 0
          and "apply_error: RuntimeError: 半写后失败" in str(res.get("error")),
          brief(res))
    check("回滚：HP 仍 10（半写被撤销）", hp_of(store, pc) == 10,
          "hp=%d" % hp_of(store, pc))
    check("回滚：无幂等标记 / 无世界事件 / 无 claim",
          marks_of(store) == {} and world_events(store) == []
          and claims_of(store) == {},
          f"marks={len(marks_of(store))} ev={len(world_events(store))}")
    check("trace 记 settle_error（含失败原文）",
          trace.has("settle_error")
          and any("半写后失败" in t for t in trace.texts("settle_error")),
          str(trace.rows))


def test_facade_exception_degrade() -> None:
    print("-- 失败降级（facade 抛异常）--")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = rules_for(store)
    trace = Trace()
    original = hp_change.resource_change

    def boom(*_a, **_kw):
        raise TypeError("facade 崩了")

    hp_change.resource_change = boom
    try:
        res = strict_commit._apply_hp(store, rules, 3, trace=trace, round_no=5)
    finally:
        hp_change.resource_change = original

    check("异常降级：hp=0 + error 原文 Type: msg",
          res.get("hp") == 0 and res.get("error") == "TypeError: facade 崩了",
          brief(res))
    check("异常降级不炸整轮：HP 仍 10、零事件",
          hp_of(store, pc) == 10 and world_events(store) == [],
          f"hp={hp_of(store, pc)} ev={len(world_events(store))}")
    check("trace 记 settle_error",
          any("TypeError: facade 崩了" in t for t in trace.texts("settle_error")),
          str(trace.rows))


class EventFailStore:
    """代理 StateStore：只让 append_event 失败（HP 写面照常）。"""

    def __init__(self, inner: StateStore) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def append_event(self, *_a, **_kw):
        raise OSError("事件账只读")


def test_event_persist_failed() -> None:
    print("-- 事件账失败位 event_saved=False --")
    inner, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = rules_for(inner)
    store = EventFailStore(inner)
    trace = Trace()

    res = strict_commit._apply_hp(store, rules, 3, trace=trace, round_no=5)

    check("HP 已扣（10→7）但 event_saved=False",
          res.get("hp") == -3 and res.get("event_saved") is False
          and hp_of(inner, pc) == 7, brief(res))
    check("trace 记 event_persist_failed（含失败原文）",
          trace.has("event_persist_failed")
          and any("事件账只读" in t
                  for t in trace.texts("event_persist_failed")),
          str(trace.rows))
    check("HP 写面仍走 apply（有幂等标记）",
          len(marks_of(inner)) == 1, brief(marks_of(inner)))


# ============================================================
# 6. settle 全链：主 kind=hp / 次冲突 HP
# ============================================================
def _draft(round_no: int, kind: str, text: str, **extra) -> dict:
    rec = {"round": round_no, "kind": kind, "text": text,
           "conflict_types": [strict_commit.C_HP_TEXT if kind == "hp"
                              else strict_commit.C_SAN_TEXT],
           "conflicts": [], "request_id": "rid-1",
           "raw_text_len": len(text), "final_text_len": len(text),
           "guard_delta": 0, "player_input": "我躲开它",
           "created_at": "2026-01-01 08:00:00"}
    rec.update(extra)
    return rec


def test_settle_main_hp() -> None:
    print("-- settle 主 kind=hp（失败分支，不调 LLM）--")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = rules_for(store)
    rec = _draft(5, "hp", "你被砍中，血涌出来。", damage_amount=2,
                 conflicts=[{"type": strict_commit.C_HP_TEXT, "d_hp": -2}])
    resolved = {"success": False, "request_id": "rid-1", "skill": "闪避",
                "difficulty": "常规", "count": 1, "target": 50,
                "base_skill": 40, "roll": 78, "level": "fail",
                "summary": "失败"}
    out = asyncio.run(strict_commit.settle(store, rules, resolved, rec))
    check("settle：applied.hp=-2 / event_saved=True / HP 10→8",
          out.get("applied", {}).get("hp") == -2
          and out["applied"].get("event_saved") is True
          and hp_of(store, pc) == 8, brief(out.get("applied")))
    check("settle：世界事件 detail 仍是严格提交结算口径",
          [e.get("detail") for e in world_events(store)]
          == ["10→8（严格提交·骰点结算）"],
          brief([e.get("detail") for e in world_events(store)]))


def test_settle_secondary_hp() -> None:
    print("-- settle 次冲突 HP（主 kind=san）--")
    store, pc = seeded(hp=10, hp_max=12, san=10, round_no=5)
    _gateway, rules = rules_for(store)
    rec = _draft(5, "san", "那东西擦过你，理智一晃，血也渗出来。", san_amount=1,
                 conflicts=[{"type": strict_commit.C_HP_TEXT, "d_hp": -3}])
    resolved = {"success": False, "request_id": "rid-1", "skill": "理智",
                "difficulty": "常规", "count": 1, "target": 50,
                "base_skill": 40, "roll": 78, "level": "fail",
                "summary": "失败"}
    out = asyncio.run(strict_commit.settle(store, rules, resolved, rec))
    secondary = out.get("applied", {}).get("secondary") or []
    hp_rows = [r for r in secondary if r.get("type") == strict_commit.C_HP_TEXT]
    check("次冲突 HP：HP 10→7、SAN 10→9",
          hp_of(store, pc) == 7 and san_of(store, pc) == 9,
          f"hp={hp_of(store, pc)} san={san_of(store, pc)}")
    check("次冲突 HP：secondary 行 hp=-3（走同一写口）",
          bool(hp_rows) and hp_rows[0].get("hp") == -3, brief(secondary))


# ============================================================
def main() -> int:
    print("strict 结算 HP 迁 hp_change 测试：")
    test_settle_deduction()
    test_clamp_to_hp_max_readback()
    test_routes_through_hp_change()
    test_mechanical_without_evidence()
    test_trunk_still_requires_evidence()
    test_no_double_write()
    test_failure_rollback()
    test_facade_exception_degrade()
    test_event_persist_failed()
    test_settle_main_hp()
    test_settle_secondary_hp()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
