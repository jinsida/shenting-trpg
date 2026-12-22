# -*- coding: utf-8 -*-
"""SAN 资源原语测试
================================


覆盖
----
1. **正 / 负 delta**：``resource_change(state, "san", delta)`` →
   PC ``core.san`` 按值变动；返回固定四键；只调 ``rules.set_san``。
2. **clamp**：上 clamp 到 ``san_max``、下 clamp 到 0；边界同值
   （含 clamp 到边界）→ ``ok=True / applied=False / no_state_change``，
   **不调** ``rules.set_san``；``san_max`` 缺省以当前 san 为上限。
3. **唯一写者**：SAN 只经 ``rules.set_san(pc, new)``（参数/次数正确，审计
   source 来自 rules）；``_change_san`` 源码无直写 ``update_entity``；规则
   对象缺 ``set_san`` → ``apply_error`` 回滚、SAN 不变。
4. **无 rules 拒绝**：``change_san`` 缺 rules → ``ok=False reason=no_rules``、
   零写入（快照逐字不变、无幂等标记），不退回直写。
5. **非 san 不变**：``luck`` 仍 ``unsupported_resource`` 且零写入；``hp`` 仍只走
   ``rules.set_hp``、不碰 ``set_san``；注册表 hp/san/mp（mp 由 MP 刀注册，
   本文件不覆盖其行为）；``change_san`` 在 ``SUPPORTED_EVENT_TYPES`` 里；
   schema 拒终态字段 ``san`` 与 ``delta=0``。
6. **apply 直调**：``apply_event`` 的 change_san 路径与 facade 同语义；
   PC 缺失 → ``no_pc``。

运行：``python -X utf8 -B tests/test_san_resource.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则 / 唯一写点：SAN 只经 ``rules.set_san``（apply 事务内）；
  clamp 由程序给（0..san_max），叙事上掉多少由 KP 报。
· AI 判断权保留：facade/apply 不预判 SAN 该不该掉、不兜底。
· 剃刀原理：不加 SAN 专用表/开关/后台；无 rules 直接拒，不保留旁路。
· 开关法：只在被显式调用时生效；删除本测试不影响生产。
· 可证伪优先：数值、调用次数、快照、审计 source、AST 静态面同时钉住；
  任一条复跑被推翻即改判。
"""
from __future__ import annotations

import ast
import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.event_apply as event_apply  # noqa: E402
import coc.hp_change as hp_change  # noqa: E402
from coc.event_apply import (  # noqa: E402
    SUPPORTED_EVENT_TYPES,
    apply_event,
)
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
RESULT_KEYS = {"ok", "applied", "reason", "event_id"}
NO_RULES = "no_rules"
NO_STATE_CHANGE = "no_state_change"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else "  " + detail))


def brief(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)[:360]
    except (TypeError, ValueError):
        return str(value)[:360]


def seeded(san: int = 10, san_max: int = 20, hp: int = 10,
           hp_max: int = 12) -> tuple[StateStore, str]:
    store = StateStore()
    pc = store.create_entity(
        "pc",
        {"core": {"name": "林远", "hp": hp, "hp_max": hp_max,
                  "san": san, "san_max": san_max}},
        source="test")
    return store, pc


class FakeRules:
    """假规则引擎：记录 set_hp / set_san 调用，并按 owner 语义写状态。"""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.hp_calls: list[tuple[str, int]] = []
        self.san_calls: list[tuple[str, int]] = []

    def set_hp(self, pc_entity: dict, new_hp: int) -> None:
        self.hp_calls.append((pc_entity["id"], int(new_hp)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"hp": int(new_hp)}},
                                 source="fake_rules")

    def set_san(self, pc_entity: dict, new_san: int) -> None:
        self.san_calls.append((pc_entity["id"], int(new_san)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"san": int(new_san)}},
                                 source="fake_rules")


class SanOnlyRules:
    """只有 set_san 的规则对象（验证 SAN 路径不依赖 HP 接口）。"""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.calls: list[tuple[str, int]] = []

    def set_san(self, pc_entity: dict, new_san: int) -> None:
        self.calls.append((pc_entity["id"], int(new_san)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"san": int(new_san)}},
                                 source="san_rules")


class NoSanRules:
    """有 set_hp 无 set_san：验证「传了 rules 却没有 owner」不静默直写。"""

    def __init__(self) -> None:
        self.hp_calls: list[tuple[str, int]] = []

    def set_hp(self, pc_entity: dict, new_hp: int) -> None:
        self.hp_calls.append((pc_entity["id"], int(new_hp)))


class RaisingSanRules:
    """set_san 抛错：验证事务整笔回滚、SAN 不变。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def set_san(self, pc_entity: dict, new_san: int) -> None:
        self.calls.append((pc_entity["id"], int(new_san)))
        raise RuntimeError("san boom")


def san_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["san"])


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def marks_of(store: StateStore) -> dict:
    table = (store.snapshot().get("typed_data") or {}).get(
        event_apply.APPLIED_TYPE) or {}
    return dict(table) if isinstance(table, dict) else {}


def last_update_source(store: StateStore) -> str:
    entries = [a for a in store.audit_tail(limit=100)
               if a.get("op") == "update_entity"]
    return str(entries[-1].get("source", "")) if entries else ""


# ----------------------------------------------------------
# 1. 正 / 负 delta
# ----------------------------------------------------------
def test_positive_negative() -> None:
    print("-- SAN：正 / 负 delta --")
    store, pc = seeded(san=10, san_max=20)
    rules = FakeRules(store)

    down = hp_change.resource_change(
        store, "san", -3, cause="见异象", round_no=1, rules=rules)
    check("负 delta：四键 + ok/applied 且 SAN 10→7",
          set(down) == RESULT_KEYS and down["ok"] is True
          and down["applied"] is True and san_of(store, pc) == 7,
          brief(down) + f" san={san_of(store, pc)}")
    check("负 delta：只调 rules.set_san 1 次（pc, 7）",
          rules.san_calls == [(pc, 7)] and rules.hp_calls == [],
          brief({"san": rules.san_calls, "hp": rules.hp_calls}))
    check("负 delta：审计 source 是 rules（不是 apply 直写）",
          last_update_source(store) == "fake_rules",
          last_update_source(store))

    up = hp_change.resource_change(
        store, "san", 5, cause="休息", round_no=2, rules=rules)
    check("正 delta：SAN 7→12",
          up["ok"] is True and up["applied"] is True
          and san_of(store, pc) == 12,
          brief(up) + f" san={san_of(store, pc)}")
    check("正 delta：set_san 追加 (pc, 12)，HP 未被碰",
          rules.san_calls[-1] == (pc, 12) and rules.hp_calls == [],
          brief(rules.san_calls))

    # 资源名两侧空白：strip 后命中 "san"。
    spaced = hp_change.resource_change(
        store, " san ", -2, rules=rules)
    check("资源名 strip：' san ' 仍按 san 处理（12→10）",
          spaced["ok"] is True and san_of(store, pc) == 10,
          brief(spaced) + f" san={san_of(store, pc)}")


# ----------------------------------------------------------
# 2. clamp 与边界同值
# ----------------------------------------------------------
def test_clamp() -> None:
    print("-- SAN：clamp / 同值 no-op --")
    store, pc = seeded(san=10, san_max=12)
    rules = FakeRules(store)

    capped = hp_change.resource_change(store, "san", 50, rules=rules)
    check("上 clamp：SAN 10→san_max(12)，set_san 收到 12",
          capped["ok"] is True and capped["applied"] is True
          and san_of(store, pc) == 12 and rules.san_calls[-1] == (pc, 12),
          brief(capped) + f" san={san_of(store, pc)} calls={rules.san_calls}")

    before_calls = len(rules.san_calls)
    at_max = hp_change.resource_change(store, "san", 1, rules=rules)
    check("到 san_max 后正 delta：applied=False / no_state_change / 不调 set_san",
          at_max["ok"] is True and at_max["applied"] is False
          and at_max["reason"] == NO_STATE_CHANGE
          and san_of(store, pc) == 12
          and len(rules.san_calls) == before_calls,
          brief(at_max) + f" calls={rules.san_calls}")

    floored = hp_change.resource_change(store, "san", -50, rules=rules)
    check("下 clamp：SAN 12→0，set_san 收到 0",
          floored["ok"] is True and floored["applied"] is True
          and san_of(store, pc) == 0 and rules.san_calls[-1] == (pc, 0),
          brief(floored) + f" san={san_of(store, pc)} calls={rules.san_calls}")

    before_calls = len(rules.san_calls)
    at_zero = hp_change.resource_change(store, "san", -1, rules=rules)
    check("到 0 后负 delta：applied=False / 不调 set_san",
          at_zero["ok"] is True and at_zero["applied"] is False
          and at_zero["reason"] == NO_STATE_CHANGE
          and san_of(store, pc) == 0
          and len(rules.san_calls) == before_calls,
          brief(at_zero) + f" calls={rules.san_calls}")

    # san_max 缺省：以当前 san 为上限（+1 → 同值 no-op）。
    bare = StateStore()
    bare_pc = bare.create_entity(
        "pc", {"core": {"name": "无上限", "san": 10}}, source="test")
    bare_rules = SanOnlyRules(bare)
    missing = hp_change.resource_change(bare, "san", 1, rules=bare_rules)
    check("san_max 缺省 → 以当前 san 为上限（+1 同值 no-op、零写）",
          missing["ok"] is True and missing["applied"] is False
          and missing["reason"] == NO_STATE_CHANGE
          and san_of(bare, bare_pc) == 10 and bare_rules.calls == [],
          brief(missing) + f" san={san_of(bare, bare_pc)}")


# ----------------------------------------------------------
# 3. 唯一写者：只经 rules.set_san
# ----------------------------------------------------------
def test_rules_only_writer() -> None:
    print("-- SAN：只经 rules.set_san --")
    store, pc = seeded(san=10, san_max=20)
    rules = SanOnlyRules(store)
    res = hp_change.resource_change(
        store, "san", -4, source="san_settle", round_no=3, rules=rules)
    check("SanOnlyRules：SAN 10→6、恰 1 次 (pc, 6)",
          res["ok"] is True and san_of(store, pc) == 6
          and rules.calls == [(pc, 6)], brief(res) + brief(rules.calls))
    check("SanOnlyRules：审计 source=san_rules（owner 落的状态）",
          last_update_source(store) == "san_rules",
          last_update_source(store))

    src = inspect.getsource(event_apply._change_san)
    tree = ast.parse(src)
    calls = [n.func.attr if isinstance(n.func, ast.Attribute)
             else n.func.id if isinstance(n.func, ast.Name) else ""
             for n in ast.walk(tree) if isinstance(n, ast.Call)]
    check("AST：_change_san 调 set_san", "set_san" in calls, brief(calls))
    check("AST：_change_san 不直写 update_entity",
          "update_entity" not in calls, brief(calls))

    # 传了 rules 但没有 set_san：不静默直写，事务回滚。
    store2, pc2 = seeded(san=10, san_max=20)
    before = store2.snapshot()
    boom = hp_change.resource_change(store2, "san", -3, rules=NoSanRules())
    check("rules 缺 set_san：ok=False 且 reason 带 apply_error",
          boom["ok"] is False and boom["applied"] is False
          and boom["reason"].startswith("apply_error:"), brief(boom))
    check("rules 缺 set_san：SAN 不变、实体/扩展数据回滚",
          san_of(store2, pc2) == 10
          and store2.snapshot()["entities"] == before["entities"]
          and store2.snapshot()["typed_data"] == before["typed_data"],
          f"san={san_of(store2, pc2)}")

    # owner 内部抛错：整笔回滚（含幂等标记）。
    store3, pc3 = seeded(san=10, san_max=20)
    raising = RaisingSanRules()
    failed = hp_change.resource_change(
        store3, "san", -3, event_id="san-raise-1", rules=raising)
    check("rules.set_san 抛错：ok=False / SAN 10 不变 / 标记未落",
          failed["ok"] is False and san_of(store3, pc3) == 10
          and "san-raise-1" not in marks_of(store3),
          brief(failed) + f" san={san_of(store3, pc3)}")


# ----------------------------------------------------------
# 4. 无 rules：拒绝 + 零写入
# ----------------------------------------------------------
def test_no_rules() -> None:
    print("-- SAN：无 rules 拒绝（零写入）--")
    store, pc = seeded(san=10, san_max=20)
    before = store.snapshot()
    res = hp_change.resource_change(store, "san", -3)
    check("无 rules：四键 + ok/applied 双 False + reason=no_rules",
          set(res) == RESULT_KEYS and res["ok"] is False
          and res["applied"] is False and res["reason"] == NO_RULES
          and bool(res["event_id"]), brief(res))
    check("无 rules：零写入（快照逐字不变、SAN 10、无幂等标记）",
          store.snapshot() == before and san_of(store, pc) == 10
          and marks_of(store) == {}, f"san={san_of(store, pc)}")

    direct = apply_event(store, {"type": "change_san", "delta": -3},
                         round_no=1, rules=None)
    check("apply 直调无 rules：同样 no_rules、零写入",
          direct["ok"] is False and direct["reason"] == NO_RULES
          and store.snapshot() == before and san_of(store, pc) == 10,
          brief(direct))

    # 有 rules 但 PC 缺失：no_pc（先于 no_rules 判定）。
    empty = StateStore()
    no_pc = apply_event(empty, {"type": "change_san", "delta": -3},
                        rules=NoSanRules())
    check("PC 缺失：ok=False reason=no_pc",
          no_pc["ok"] is False and no_pc["reason"] == "no_pc",
          brief(no_pc))


# ----------------------------------------------------------
# 5. 非 san 不变：luck 仍拒 / hp 不受影响 / 注册表 / schema
# ----------------------------------------------------------
def test_non_san_unchanged() -> None:
    print("-- 非 san：luck 仍拒、hp 不变、注册表与 schema --")
    store, pc = seeded(san=10, san_max=20, hp=10, hp_max=12)
    rules = FakeRules(store)

    before = store.snapshot()
    luck = hp_change.resource_change(store, "luck", -3, rules=rules)
    check("luck：仍 unsupported_resource 且零写入",
          luck["ok"] is False and luck["applied"] is False
          and luck["reason"] == hp_change.UNSUPPORTED_REASON
          and luck["event_id"] == "" and store.snapshot() == before,
          brief(luck))

    hp = hp_change.resource_change(
        store, "hp", -3, evidence="刀伤", round_no=2, rules=rules)
    check("hp：仍 HP 10→7、只调 set_hp",
          hp["ok"] is True and hp_of(store, pc) == 7
          and rules.hp_calls == [(pc, 7)] and rules.san_calls == [],
          brief(hp) + brief({"hp": rules.hp_calls, "san": rules.san_calls}))

    registry = hp_change.RESOURCE_HANDLERS
    check("注册表：键为 {'hp', 'san', 'mp'}，san 表项是 _san",
          set(registry) == {"hp", "san", "mp"}
          and registry.get("san") is hp_change._san,
          brief(sorted(registry)))
    check("mp：已由 MP 刀注册（本测试不覆盖 MP 行为）",
          "mp" in registry, brief(sorted(registry)))
    check("SUPPORTED：change_san 已加入",
          "change_san" in SUPPORTED_EVENT_TYPES
          and "change_hp" in SUPPORTED_EVENT_TYPES,
          repr(SUPPORTED_EVENT_TYPES))

    # schema：终态字段 san / delta=0 仍拒（形状归 event_schema，不归本刀）。
    bad_state = apply_event(store, {"type": "change_san", "delta": -5,
                                    "san": 55}, rules=rules)
    check("schema：change_san 带终态字段 san → 拒（forbidden_state_field）",
          bad_state["ok"] is False and "forbidden_state_field" in bad_state["reason"],
          brief(bad_state))
    zero = apply_event(store, {"type": "change_san", "delta": 0}, rules=rules)
    check("schema：change_san delta=0 → 拒（invalid_event）",
          zero["ok"] is False and "invalid_event" in zero["reason"],
          brief(zero))


# ----------------------------------------------------------
# 6. apply 直调：change_san 走通 + 幂等
# ----------------------------------------------------------
def test_apply_direct() -> None:
    print("-- apply 直调：change_san --")
    store, pc = seeded(san=10, san_max=20)
    rules = SanOnlyRules(store)
    res = apply_event(
        store, {"type": "change_san", "delta": -2, "cause": "见异象",
                "event_id": "san-direct-1"},
        round_no=4, rules=rules)
    check("直调：SAN 10→8、applied=True、set_san (pc, 8)",
          res["ok"] is True and res["applied"] is True
          and san_of(store, pc) == 8 and rules.calls == [(pc, 8)],
          brief(res) + brief(rules.calls))
    check("直调：幂等标记落显式 event_id",
          "san-direct-1" in marks_of(store), brief(marks_of(store)))

    again = apply_event(
        store, {"type": "change_san", "delta": -2, "cause": "见异象",
                "event_id": "san-direct-1"},
        round_no=5, rules=rules)
    check("直调：同显式 id 重放 → applied=False / duplicate_event_id / 不重写",
          again["ok"] is True and again["applied"] is False
          and again["reason"] == "duplicate_event_id"
          and san_of(store, pc) == 8 and len(rules.calls) == 1,
          brief(again) + f" calls={rules.calls}")


def main() -> int:
    print("SAN 资源原语测试：")
    test_positive_negative()
    test_clamp()
    test_rules_only_writer()
    test_no_rules()
    test_non_san_unchanged()
    test_apply_direct()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
