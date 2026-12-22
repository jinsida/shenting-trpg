# -*- coding: utf-8 -*-
"""MP 资源原语测试
===============================


覆盖
----
1. **正 / 负 delta**：``resource_change(state, "mp", delta)`` →
   PC ``core.mp`` 按值变动；返回固定四键；只调 ``rules.set_mp``。
2. **clamp**：上 clamp 到 ``mp_max``、下 clamp 到 0；边界同值
   （含 clamp 到边界）→ ``ok=True / applied=False / no_state_change``，
   **不调** ``rules.set_mp``。
3. **mp_max 缺省派生**：``mp_max`` 缺省 → ``POW//5``（与创卡派生同口径，
   下限 1）；``POW`` 也缺 / 非整数 → 兜底当前 ``mp``（+1 同值 no-op）。
4. **唯一写者**：MP 只经 ``rules.set_mp(pc, new)``（参数/次数正确，审计
   source 来自 rules）；``_change_mp`` 源码无直写 ``update_entity``；规则
   对象缺 ``set_mp`` → ``apply_error`` 回滚、MP 不变。
5. **无 rules 拒绝**：``change_mp`` 缺 rules → ``ok=False reason=no_rules``、
   零写入（快照逐字不变、无幂等标记），不退回直写。
6. **HP / SAN 不变**：mp 变动不碰 hp / san（set_hp / set_san 零调用）；
   hp / san 仍各走自己的写者；注册表 hp/san/mp；``change_mp`` 在
   ``SUPPORTED_EVENT_TYPES`` 里；schema 拒 ``delta=0`` / 缺 ``delta``。
7. **apply 直调**：``apply_event`` 的 change_mp 路径与 facade 同语义；
   PC 缺失 → ``no_pc``；同显式 event_id 重放 → ``duplicate_event_id``。
8. **真实写者**：真 ``RulesEngine.set_mp`` 落状态（审计 ``source=rules_engine``），
   下 clamp 到 0，且 ``set_mp`` 收负数只写 0（``core.mp >= 0`` 不变量）。

运行：``python -X utf8 -B tests/test_mp_resource.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则 / 唯一写点：MP 只经 ``rules.set_mp``（apply 事务内）；
  clamp 由程序给（0..mp_max），叙事上掉多少由 KP 报。
· AI 判断权保留：facade/apply 不预判 MP 该不该掉、不兜底。
· 剃刀原理：不加 MP 专用表/开关/后台；无 rules 直接拒，不保留旁路。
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


def seeded(mp: int = 10, mp_max=20, hp: int = 10, hp_max: int = 12,
           san: int = 30, san_max: int = 99, pow_=None,
           with_rule: bool = False) -> tuple[StateStore, str]:
    """玩家角色：core 给 hp/san/mp；``mp_max`` 可缺省（=None 不写该键）。"""
    core = {"name": "林远", "hp": hp, "hp_max": hp_max,
            "san": san, "san_max": san_max, "mp": mp}
    if mp_max is not None:
        core["mp_max"] = mp_max
    data = {"core": core}
    if with_rule:
        data["rule"] = {"attributes": {"POW": pow_}}
    store = StateStore()
    pc = store.create_entity("pc", data, source="test")
    return store, pc


class FakeRules:
    """假规则引擎：记录 set_hp / set_san / set_mp 调用，并按 owner 语义写状态。"""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.hp_calls: list[tuple[str, int]] = []
        self.san_calls: list[tuple[str, int]] = []
        self.mp_calls: list[tuple[str, int]] = []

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

    def set_mp(self, pc_entity: dict, new_mp: int) -> None:
        self.mp_calls.append((pc_entity["id"], int(new_mp)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"mp": int(new_mp)}},
                                 source="fake_rules")


class MpOnlyRules:
    """只有 set_mp 的规则对象（验证 MP 路径不依赖 HP/SAN 接口）。"""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.calls: list[tuple[str, int]] = []

    def set_mp(self, pc_entity: dict, new_mp: int) -> None:
        self.calls.append((pc_entity["id"], int(new_mp)))
        self.store.update_entity(pc_entity["id"],
                                 {"core": {"mp": int(new_mp)}},
                                 source="mp_rules")


class NoMpRules:
    """有 set_hp / set_san 无 set_mp：验证「传了 rules 却没有 owner」不静默直写。"""

    def __init__(self) -> None:
        self.hp_calls: list[tuple[str, int]] = []
        self.san_calls: list[tuple[str, int]] = []

    def set_hp(self, pc_entity: dict, new_hp: int) -> None:
        self.hp_calls.append((pc_entity["id"], int(new_hp)))

    def set_san(self, pc_entity: dict, new_san: int) -> None:
        self.san_calls.append((pc_entity["id"], int(new_san)))


class RaisingMpRules:
    """set_mp 抛错：验证事务整笔回滚、MP 不变。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def set_mp(self, pc_entity: dict, new_mp: int) -> None:
        self.calls.append((pc_entity["id"], int(new_mp)))
        raise RuntimeError("mp boom")


def mp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["mp"])


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def san_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["san"])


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
    print("-- MP：正 / 负 delta --")
    store, pc = seeded(mp=10, mp_max=20)
    rules = FakeRules(store)

    down = hp_change.resource_change(
        store, "mp", -3, cause="施法耗尽", round_no=1, rules=rules)
    check("负 delta：四键 + ok/applied 且 MP 10→7",
          set(down) == RESULT_KEYS and down["ok"] is True
          and down["applied"] is True and mp_of(store, pc) == 7,
          brief(down) + f" mp={mp_of(store, pc)}")
    check("负 delta：只调 rules.set_mp 1 次（pc, 7）",
          rules.mp_calls == [(pc, 7)] and rules.hp_calls == []
          and rules.san_calls == [],
          brief({"mp": rules.mp_calls, "hp": rules.hp_calls}))
    check("负 delta：审计 source 是 rules（不是 apply 直写）",
          last_update_source(store) == "fake_rules",
          last_update_source(store))

    up = hp_change.resource_change(
        store, "mp", 5, cause="冥想", round_no=2, rules=rules)
    check("正 delta：MP 7→12",
          up["ok"] is True and up["applied"] is True
          and mp_of(store, pc) == 12,
          brief(up) + f" mp={mp_of(store, pc)}")
    check("正 delta：set_mp 追加 (pc, 12)，HP/SAN 未被碰",
          rules.mp_calls[-1] == (pc, 12) and rules.hp_calls == []
          and rules.san_calls == [], brief(rules.mp_calls))

    # 资源名两侧空白：strip 后命中 "mp"。
    spaced = hp_change.resource_change(store, " mp ", -2, rules=rules)
    check("资源名 strip：' mp ' 仍按 mp 处理（12→10）",
          spaced["ok"] is True and mp_of(store, pc) == 10,
          brief(spaced) + f" mp={mp_of(store, pc)}")


# ----------------------------------------------------------
# 2. clamp 与边界同值
# ----------------------------------------------------------
def test_clamp() -> None:
    print("-- MP：clamp / 同值 no-op --")
    store, pc = seeded(mp=10, mp_max=12)
    rules = FakeRules(store)

    capped = hp_change.resource_change(store, "mp", 50, rules=rules)
    check("上 clamp：MP 10→mp_max(12)，set_mp 收到 12",
          capped["ok"] is True and capped["applied"] is True
          and mp_of(store, pc) == 12 and rules.mp_calls[-1] == (pc, 12),
          brief(capped) + f" mp={mp_of(store, pc)} calls={rules.mp_calls}")

    before_calls = len(rules.mp_calls)
    at_max = hp_change.resource_change(store, "mp", 1, rules=rules)
    check("到 mp_max 后正 delta：applied=False / no_state_change / 不调 set_mp",
          at_max["ok"] is True and at_max["applied"] is False
          and at_max["reason"] == NO_STATE_CHANGE
          and mp_of(store, pc) == 12
          and len(rules.mp_calls) == before_calls,
          brief(at_max) + f" calls={rules.mp_calls}")

    floored = hp_change.resource_change(store, "mp", -50, rules=rules)
    check("下 clamp：MP 12→0，set_mp 收到 0",
          floored["ok"] is True and floored["applied"] is True
          and mp_of(store, pc) == 0 and rules.mp_calls[-1] == (pc, 0),
          brief(floored) + f" mp={mp_of(store, pc)} calls={rules.mp_calls}")

    before_calls = len(rules.mp_calls)
    at_zero = hp_change.resource_change(store, "mp", -1, rules=rules)
    check("到 0 后负 delta：applied=False / 不调 set_mp",
          at_zero["ok"] is True and at_zero["applied"] is False
          and at_zero["reason"] == NO_STATE_CHANGE
          and mp_of(store, pc) == 0
          and len(rules.mp_calls) == before_calls,
          brief(at_zero) + f" calls={rules.mp_calls}")


# ----------------------------------------------------------
# 3. mp_max 缺省派生（POW//5，再兜底当前 mp）
# ----------------------------------------------------------
def test_mp_max_derived() -> None:
    print("-- MP：mp_max 缺省 → POW//5 → 兜底当前 mp --")
    # POW=50 → mp_max=10：MP 5 加 100 被 clamp 到 10。
    store, pc = seeded(mp=5, mp_max=None, with_rule=True, pow_=50)
    rules = MpOnlyRules(store)
    res = hp_change.resource_change(store, "mp", 100, rules=rules)
    check("POW=50（mp_max 缺省）：MP 5→10（POW//5 派生上限）",
          res["ok"] is True and res["applied"] is True
          and mp_of(store, pc) == 10 and rules.calls == [(pc, 10)],
          brief(res) + f" mp={mp_of(store, pc)} calls={rules.calls}")

    # POW=40 → mp_max=8；当前 10 加 100 → clamp 到 8（低于当前也按上限收敛）。
    store2, pc2 = seeded(mp=10, mp_max=None, with_rule=True, pow_=40)
    rules2 = MpOnlyRules(store2)
    res2 = hp_change.resource_change(store2, "mp", 100, rules=rules2)
    check("POW=40（mp_max 缺省）：MP 10→8（POW//5=8）",
          res2["ok"] is True and mp_of(store2, pc2) == 8
          and rules2.calls == [(pc2, 8)],
          brief(res2) + f" mp={mp_of(store2, pc2)} calls={rules2.calls}")

    # POW 也缺（无 rule.attributes）：以当前 mp 为上限 → +1 同值 no-op，零写。
    store3, pc3 = seeded(mp=10, mp_max=None)
    rules3 = MpOnlyRules(store3)
    up = hp_change.resource_change(store3, "mp", 1, rules=rules3)
    check("POW 缺省 → 兜底当前 mp 为上限（+1 同值 no-op、零写）",
          up["ok"] is True and up["applied"] is False
          and up["reason"] == NO_STATE_CHANGE
          and mp_of(store3, pc3) == 10 and rules3.calls == [],
          brief(up) + f" mp={mp_of(store3, pc3)}")

    # 兜底上限不影响向下扣减。
    down = hp_change.resource_change(store3, "mp", -4, rules=rules3)
    check("POW 缺省 + 负 delta：MP 10→6（下限仍是 0）",
          down["ok"] is True and mp_of(store3, pc3) == 6
          and rules3.calls == [(pc3, 6)],
          brief(down) + f" calls={rules3.calls}")

    # POW 非整数 → 视为缺省，同样兜底当前 mp。
    store4, pc4 = seeded(mp=10, mp_max=None, with_rule=True, pow_="50")
    rules4 = MpOnlyRules(store4)
    bad_pow = hp_change.resource_change(store4, "mp", 1, rules=rules4)
    check("POW 非整数 → 按缺省兜底当前 mp（+1 no-op）",
          bad_pow["ok"] is True and bad_pow["applied"] is False
          and mp_of(store4, pc4) == 10 and rules4.calls == [],
          brief(bad_pow) + f" mp={mp_of(store4, pc4)}")

    # mp_max 显式给出时优先于 POW（POW=50 会派 10，显式 30 应压过它）。
    store5, pc5 = seeded(mp=5, mp_max=30, with_rule=True, pow_=50)
    rules5 = MpOnlyRules(store5)
    explicit = hp_change.resource_change(store5, "mp", 100, rules=rules5)
    check("mp_max 显式优先于 POW 派生：MP 5→30",
          explicit["ok"] is True and mp_of(store5, pc5) == 30
          and rules5.calls == [(pc5, 30)],
          brief(explicit) + f" mp={mp_of(store5, pc5)}")


# ----------------------------------------------------------
# 4. 唯一写者：只经 rules.set_mp
# ----------------------------------------------------------
def test_rules_only_writer() -> None:
    print("-- MP：只经 rules.set_mp --")
    store, pc = seeded(mp=10, mp_max=20)
    rules = MpOnlyRules(store)
    res = hp_change.resource_change(
        store, "mp", -4, source="mp_settle", round_no=3, rules=rules)
    check("MpOnlyRules：MP 10→6、恰 1 次 (pc, 6)",
          res["ok"] is True and mp_of(store, pc) == 6
          and rules.calls == [(pc, 6)], brief(res) + brief(rules.calls))
    check("MpOnlyRules：审计 source=mp_rules（owner 落的状态）",
          last_update_source(store) == "mp_rules",
          last_update_source(store))

    src = inspect.getsource(event_apply._change_mp)
    tree = ast.parse(src)
    calls = [n.func.attr if isinstance(n.func, ast.Attribute)
             else n.func.id if isinstance(n.func, ast.Name) else ""
             for n in ast.walk(tree) if isinstance(n, ast.Call)]
    check("AST：_change_mp 调 set_mp", "set_mp" in calls, brief(calls))
    check("AST：_change_mp 不直写 update_entity",
          "update_entity" not in calls, brief(calls))

    # 传了 rules 但没有 set_mp：不静默直写，事务回滚。
    store2, pc2 = seeded(mp=10, mp_max=20)
    before = store2.snapshot()
    boom = hp_change.resource_change(store2, "mp", -3, rules=NoMpRules())
    check("rules 缺 set_mp：ok=False 且 reason 带 apply_error",
          boom["ok"] is False and boom["applied"] is False
          and boom["reason"].startswith("apply_error:"), brief(boom))
    check("rules 缺 set_mp：MP 不变、实体/扩展数据回滚",
          mp_of(store2, pc2) == 10
          and store2.snapshot()["entities"] == before["entities"]
          and store2.snapshot()["typed_data"] == before["typed_data"],
          f"mp={mp_of(store2, pc2)}")

    # owner 内部抛错：整笔回滚（含幂等标记）。
    store3, pc3 = seeded(mp=10, mp_max=20)
    raising = RaisingMpRules()
    failed = hp_change.resource_change(
        store3, "mp", -3, event_id="mp-raise-1", rules=raising)
    check("rules.set_mp 抛错：ok=False / MP 10 不变 / 标记未落",
          failed["ok"] is False and mp_of(store3, pc3) == 10
          and "mp-raise-1" not in marks_of(store3),
          brief(failed) + f" mp={mp_of(store3, pc3)}")


# ----------------------------------------------------------
# 5. 无 rules：拒绝 + 零写入
# ----------------------------------------------------------
def test_no_rules() -> None:
    print("-- MP：无 rules 拒绝（零写入）--")
    store, pc = seeded(mp=10, mp_max=20)
    before = store.snapshot()
    res = hp_change.resource_change(store, "mp", -3)
    check("无 rules：四键 + ok/applied 双 False + reason=no_rules",
          set(res) == RESULT_KEYS and res["ok"] is False
          and res["applied"] is False and res["reason"] == NO_RULES
          and bool(res["event_id"]), brief(res))
    check("无 rules：零写入（快照逐字不变、MP 10、无幂等标记）",
          store.snapshot() == before and mp_of(store, pc) == 10
          and marks_of(store) == {}, f"mp={mp_of(store, pc)}")

    direct = apply_event(store, {"type": "change_mp", "delta": -3},
                         round_no=1, rules=None)
    check("apply 直调无 rules：同样 no_rules、零写入",
          direct["ok"] is False and direct["reason"] == NO_RULES
          and store.snapshot() == before and mp_of(store, pc) == 10,
          brief(direct))

    # 有 rules 但 PC 缺失：no_pc（先于 no_rules 判定）。
    empty = StateStore()
    no_pc = apply_event(empty, {"type": "change_mp", "delta": -3},
                        rules=NoMpRules())
    check("PC 缺失：ok=False reason=no_pc",
          no_pc["ok"] is False and no_pc["reason"] == "no_pc",
          brief(no_pc))


# ----------------------------------------------------------
# 6. 非 mp 不变：hp / san 不动 / 注册表 / schema
# ----------------------------------------------------------
def test_non_mp_unchanged() -> None:
    print("-- 非 mp：hp/san 不变、注册表与 schema --")
    store, pc = seeded(mp=10, mp_max=20, hp=10, hp_max=12, san=30, san_max=99)
    rules = FakeRules(store)

    mp = hp_change.resource_change(
        store, "mp", -3, cause="施法", round_no=2, rules=rules)
    check("mp：MP 10→7，hp 10 / san 30 不动",
          mp["ok"] is True and mp_of(store, pc) == 7
          and hp_of(store, pc) == 10 and san_of(store, pc) == 30,
          brief(mp) + f" hp={hp_of(store, pc)} san={san_of(store, pc)}")
    check("mp：set_hp / set_san 零调用",
          rules.mp_calls == [(pc, 7)] and rules.hp_calls == []
          and rules.san_calls == [],
          brief({"mp": rules.mp_calls, "hp": rules.hp_calls,
                 "san": rules.san_calls}))

    hp = hp_change.resource_change(
        store, "hp", -3, evidence="刀伤", round_no=3, rules=rules)
    check("hp：仍 HP 10→7、只调 set_hp（不碰 MP）",
          hp["ok"] is True and hp_of(store, pc) == 7
          and rules.hp_calls == [(pc, 7)] and mp_of(store, pc) == 7,
          brief(hp) + brief({"hp": rules.hp_calls, "mp": rules.mp_calls}))

    san = hp_change.resource_change(
        store, "san", -5, round_no=4, rules=rules)
    check("san：仍 SAN 30→25、只调 set_san（不碰 MP）",
          san["ok"] is True and san_of(store, pc) == 25
          and rules.san_calls == [(pc, 25)] and mp_of(store, pc) == 7,
          brief(san) + brief({"san": rules.san_calls, "mp": rules.mp_calls}))

    registry = hp_change.RESOURCE_HANDLERS
    check("注册表：键为 {'hp', 'san', 'mp'}，mp 表项是 _mp",
          set(registry) == {"hp", "san", "mp"}
          and registry.get("mp") is hp_change._mp,
          brief(sorted(registry)))
    check("SUPPORTED：change_mp 已加入",
          "change_mp" in SUPPORTED_EVENT_TYPES
          and "change_san" in SUPPORTED_EVENT_TYPES,
          repr(SUPPORTED_EVENT_TYPES))

    # 未注册资源仍拒（零写入）：luck 不在表里。
    before = store.snapshot()
    luck = hp_change.resource_change(store, "luck", -3, rules=rules)
    check("luck：仍 unsupported_resource 且零写入",
          luck["ok"] is False and luck["reason"] == hp_change.UNSUPPORTED_REASON
          and store.snapshot() == before, brief(luck))

    # schema：delta=0 / 缺 delta 仍拒（形状归 event_schema）。
    zero = apply_event(store, {"type": "change_mp", "delta": 0}, rules=rules)
    check("schema：change_mp delta=0 → 拒（invalid_event）",
          zero["ok"] is False and "invalid_event" in zero["reason"],
          brief(zero))
    missing = apply_event(store, {"type": "change_mp"}, rules=rules)
    check("schema：change_mp 缺 delta → 拒（missing_field）",
          missing["ok"] is False and "missing_field" in missing["reason"],
          brief(missing))


# ----------------------------------------------------------
# 7. apply 直调：change_mp 走通 + 幂等
# ----------------------------------------------------------
def test_apply_direct() -> None:
    print("-- apply 直调：change_mp --")
    store, pc = seeded(mp=10, mp_max=20)
    rules = MpOnlyRules(store)
    res = apply_event(
        store, {"type": "change_mp", "delta": -2, "cause": "施法",
                "event_id": "mp-direct-1"},
        round_no=4, rules=rules)
    check("直调：MP 10→8、applied=True、set_mp (pc, 8)",
          res["ok"] is True and res["applied"] is True
          and mp_of(store, pc) == 8 and rules.calls == [(pc, 8)],
          brief(res) + brief(rules.calls))
    check("直调：幂等标记落显式 event_id",
          "mp-direct-1" in marks_of(store), brief(marks_of(store)))

    again = apply_event(
        store, {"type": "change_mp", "delta": -2, "cause": "施法",
                "event_id": "mp-direct-1"},
        round_no=5, rules=rules)
    check("直调：同显式 id 重放 → applied=False / duplicate_event_id / 不重写",
          again["ok"] is True and again["applied"] is False
          and again["reason"] == "duplicate_event_id"
          and mp_of(store, pc) == 8 and len(rules.calls) == 1,
          brief(again) + f" calls={rules.calls}")


# ----------------------------------------------------------
# 8. 真实 RulesEngine.set_mp（生产写者，非假对象）
# ----------------------------------------------------------
def test_rules_engine_writer() -> None:
    print("-- MP：真实 RulesEngine.set_mp --")
    from coc.rules_engine import RulesEngine  # noqa: E402 - 惰性：只读 rules/coc.json

    store, pc = seeded(mp=10, mp_max=12)
    rules = RulesEngine()
    rules._state = store              # setup_tools 的注入点（测试直绑）

    res = hp_change.resource_change(store, "mp", -4, round_no=6, rules=rules)
    check("真实 rules：MP 10→6、审计 source=rules_engine",
          res["ok"] is True and res["applied"] is True
          and mp_of(store, pc) == 6
          and last_update_source(store) == "rules_engine",
          brief(res) + f" mp={mp_of(store, pc)} "
          f"src={last_update_source(store)}")

    floor = hp_change.resource_change(store, "mp", -100, rules=rules)
    check("真实 rules：下 clamp 到 0",
          floor["ok"] is True and mp_of(store, pc) == 0,
          brief(floor) + f" mp={mp_of(store, pc)}")

    rules.set_mp(store.get_entity(pc), -5)
    check("真实 set_mp 收负数 → 写 0（core.mp >= 0 不变量）",
          mp_of(store, pc) == 0, f"mp={mp_of(store, pc)}")


def main() -> int:
    print("MP 资源原语测试：")
    test_positive_negative()
    test_clamp()
    test_mp_max_derived()
    test_rules_only_writer()
    test_no_rules()
    test_non_mp_unchanged()
    test_apply_direct()
    test_rules_engine_writer()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
