# -*- coding: utf-8 -*-
"""SAN 旧写者迁移测试
=================================


覆盖
----
1. **两路 SAN 仍扣**：
   · strict 结算 ``strict_commit._apply_san`` → SAN 10→7、返回
     ``{"san": -3, "event_saved": True}``、世界事件 detail 逐字不变、
     apply 幂等标记（round=5 / type=change_san）落在同一事务结果里；
   · 掷骰后果 ``dice_offer._apply_consequence``（理智检定失败）→
     SAN 10→7、记录四键 ``san_before/san_loss/san_loss_expr/san_after``、
     调用 ``resource_change("san")`` 一次。
2. **确实改路**：源码 AST——两个写点都出现 ``resource_change``，不再有
   ``.set_san(`` / ``update_entity`` 直写；运行时 spy 断言实参
   ``resource="san"`` / ``delta=-amount`` / ``source`` / ``cause`` / ``rules`` /
   ``round_no`` 透传；``evidence=None``（结算无草稿原句）。
3. **写者资格**：扫描 ``coc/*.py`` 的 ``set_san(`` 调用，只允许
   ``event_apply.py``（apply 事务）与 ``rules_engine.py``（owner 自身 /
   ``coc_san_check``）；``strict_commit.py`` / ``dice_offer.py`` 必须不在名单里；
   全树 0 调用 → FAIL（防扫描空转）。
4. **无重复**：一次结算只扣一次、只写一条世界事件、只落一个标记；
   ``amount=0`` / SAN 已 0 再结算 → ``san=0`` 且零新写（不回退、不二次扣）；
   掷骰成功（``loss=0``）不落写（同值不是变动，schema 也拒 ``delta=0``）。
5. **回滚 / 降级**：
   · ``rules.set_san`` 真写后抛错 → apply 整笔回滚（SAN 还原、无标记、无事件），
     失败原文随返回值 / 异常给出；
   · facade 自己抛异常 → strict 只留 trace + ``san=0``，不炸整轮、不回退旧直写；
     dice 按现有口径直接抛错（不假装已扣）；
   · 事件账失败位：SAN 已扣、``append_event`` 抛错 → ``event_saved=False`` + trace。
6. **settle 全链**：主 kind=san（不调 LLM 的失败分支）把 SAN 落到同一写口；
   ``rules=None`` 不直写（apply ``no_rules``，零写入）。

运行：``python -X utf8 -B tests/test_san_writers.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 唯一写点 / 分工原则：SAN 只经 ``rules.set_san``（apply 事务内）；strict 与
  dice 两处结算不再直写，多入口共用一个 facade、一个写者。
· AI 判断权保留：结算数额由骰点/规则定；程序不从正文抠数字、不替 KP 编证据。
· 可证伪优先：静态断言 + spy 实参 + 快照/事件/标记逐项断言，任一条复跑被
  推翻即改判。
· 剃刀 / 开关法：纯测试，不改默认开关、不新增配置/后台；删除即退场。
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coc.dice_offer as dice_offer  # noqa: E402
import coc.hp_change as hp_change  # noqa: E402
import coc.strict_commit as strict_commit  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
COC = ROOT / "coc"
EVENT_LIMIT = 100000
SAN_ALLOWED = frozenset({"event_apply.py", "rules_engine.py"})
SAN_WRITERS_MIGRATED = ("strict_commit.py", "dice_offer.py")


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


def seeded(san: int = 10, san_max: int = 20, hp: int = 10,
           hp_max: int = 12, round_no: int = 5):
    store = StateStore()
    store.set_round(round_no)
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max,
                        "san": san, "san_max": san_max}},
        source="test")
    strict_commit.register(store)      # strict 的扩展类型（records/draft）
    return store, pc


def rules_for(store: StateStore) -> RulesEngine:
    rules = RulesEngine()
    rules._state = store              # 与 rules_engine.setup_tools 同口径：SAN owner 绑定
    return rules


def san_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["san"])


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def typed(store: StateStore, name: str) -> dict:
    table = (store.snapshot().get("typed_data") or {}).get(name) or {}
    return dict(table) if isinstance(table, dict) else {}


def marks_of(store: StateStore) -> dict:
    return typed(store, "event_apply")


def world_events(store: StateStore) -> list[dict]:
    return [dict(e) for e in store.get_events(limit=EVENT_LIMIT)]


def _callee_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return str(func.attr)
    if isinstance(func, ast.Name):
        return str(func.id)
    return ""


def _called_names(func) -> list[str]:
    tree = ast.parse(inspect.getsource(func))
    return [_callee_name(n) for n in ast.walk(tree) if isinstance(n, ast.Call)]


def _scan_set_san_calls(coc_dir: Path) -> list[tuple[str, int]]:
    """返回 ``set_san(`` 调用清单 [(文件名, 行号), ...]（AST，含 ``a.b.set_san(``）。"""
    calls: list[tuple[str, int]] = []
    for path in sorted(Path(coc_dir).glob("*.py")):
        # utf-8-sig：容忍 Windows 工具可能写入的 BOM，不把它误判成语法错误。
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _callee_name(node) == "set_san":
                calls.append((path.name, node.lineno))
    return calls


# ============================================================
# 1. strict 结算：返回 / SAN / 世界事件 / 幂等标记
# ============================================================
def test_strict_deduction() -> None:
    print("-- strict 结算扣 SAN：SAN 10→7，返回与事件保持 --")
    store, pc = seeded(san=10, san_max=20, round_no=5)
    rules = rules_for(store)
    trace = Trace()

    res = strict_commit._apply_san(store, rules, 3, trace=trace, round_no=5)

    check("返回键恰为 {san, event_saved}",
          set(res) == {"san", "event_saved"}, brief(res))
    check("返回 san=-3 / event_saved=True",
          res.get("san") == -3 and res.get("event_saved") is True, brief(res))
    check("SAN 10→7", san_of(store, pc) == 7, "san=%d" % san_of(store, pc))
    check("HP 未被碰（10）", hp_of(store, pc) == 10, "hp=%d" % hp_of(store, pc))
    check("世界事件仍 1 条且 detail 逐字不变",
          [e.get("detail") for e in world_events(store)]
          == ["SAN 10→7（严格提交·骰点结算）"],
          brief([e.get("detail") for e in world_events(store)]))
    marks = marks_of(store)
    check("apply 幂等标记：1 条 / type=change_san / round=5",
          len(marks) == 1
          and list(marks.values())[0].get("type") == "change_san"
          and list(marks.values())[0].get("round") == 5, brief(marks))
    check("trace 记 settle_san", trace.has("settle_san"), str(trace.rows))


# ============================================================
# 2. 确实改调 resource_change（静态 + spy 实参）
# ============================================================
def test_strict_routes_through_facade() -> None:
    print("-- _apply_san 确实改调 resource_change --")
    names = _called_names(strict_commit._apply_san)
    check("_apply_san 里调用 resource_change",
          "resource_change" in names, str(names))
    check("_apply_san 不再直写 rules.set_san(",
          "set_san" not in names, str(names))
    check("_apply_san 不再 update_entity 直写",
          "update_entity" not in names, str(names))

    store, pc = seeded(san=10, san_max=20, round_no=5)
    rules = rules_for(store)
    calls: list[dict] = []
    original = hp_change.resource_change

    def spy(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return original(*args, **kwargs)

    hp_change.resource_change = spy
    try:
        strict_commit._apply_san(store, rules, 2, round_no=5)
    finally:
        hp_change.resource_change = original

    sent = calls[0] if calls else {"args": (), "kwargs": {}}
    kw = sent.get("kwargs") or {}
    check("恰调 resource_change 1 次（state 为同一 store / resource=san）",
          len(calls) == 1 and sent["args"][0] is store
          and sent["args"][1] == "san", brief(kw))
    check("delta = -amount（-2）", sent["args"][2] == -2, brief(kw))
    check("source=settlement / cause=settlement",
          kw.get("source") == "settlement" and kw.get("cause") == "settlement",
          brief(kw))
    check("evidence=None（结算无草稿原句）",
          "evidence" in kw and kw.get("evidence") is None, brief(kw))
    check("rules / round_no 透传",
          kw.get("rules") is rules and kw.get("round_no") == 5, brief(kw))
    check("SAN 10→8（正好扣一次）", san_of(store, pc) == 8,
          "san=%d" % san_of(store, pc))


# ============================================================
# 3. 没有 rules：不直写（apply no_rules，零写入）
# ============================================================
def test_strict_no_rules_no_direct_write() -> None:
    print("-- _apply_san：rules=None 不退回直写 --")
    store, pc = seeded(san=10, san_max=20, round_no=5)
    trace = Trace()
    res = strict_commit._apply_san(store, None, 3, trace=trace, round_no=5)
    check("rules=None：san=0 + error 原文含 no_rules",
          res.get("san") == 0 and "no_rules" in str(res.get("error")),
          brief(res))
    check("rules=None：零写入（SAN 10 / 无事件 / 无标记）",
          san_of(store, pc) == 10 and world_events(store) == []
          and marks_of(store) == {},
          f"san={san_of(store, pc)} marks={len(marks_of(store))}")
    check("rules=None：trace 记 settle_error 且带原文",
          trace.has("settle_error")
          and any("no_rules" in t for t in trace.texts("settle_error")),
          str(trace.rows))


# ============================================================
# 4. 无重复 / 不回退
# ============================================================
def test_strict_no_double_write() -> None:
    print("-- strict 不重复 / 不回退 --")
    store, pc = seeded(san=10, san_max=20, round_no=5)
    rules = rules_for(store)
    strict_commit._apply_san(store, rules, 3, round_no=5)
    check("一次结算只扣一次（SAN 10→7，不是 4）",
          san_of(store, pc) == 7, "san=%d" % san_of(store, pc))
    check("只 1 条世界事件 / 1 个幂等标记",
          len(world_events(store)) == 1 and len(marks_of(store)) == 1,
          f"ev={len(world_events(store))} marks={len(marks_of(store))}")

    res = strict_commit._apply_san(store, rules, 0, round_no=5)
    check("amount=0：san=0 且零新写（不回退、不二次扣）",
          res == {"san": 0} and san_of(store, pc) == 7
          and len(world_events(store)) == 1 and len(marks_of(store)) == 1,
          f"{brief(res)} san={san_of(store, pc)}")

    store2, pc2 = seeded(san=0, san_max=20, round_no=5)
    rules2 = rules_for(store2)
    res2 = strict_commit._apply_san(store2, rules2, 3, round_no=5)
    check("SAN=0 时再扣：返回 san=0 / 无事件 / 无标记",
          res2 == {"san": 0} and san_of(store2, pc2) == 0
          and world_events(store2) == [] and marks_of(store2) == {},
          brief(res2))


# ============================================================
# 5. 失败回滚 / 异常降级 / 事件账失败位
# ============================================================
class HalfWriteRules:
    """先真写 set_san，再抛错：用来验证 apply 的整笔回滚。"""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.calls = 0

    def set_san(self, pc, new):
        self.calls += 1
        self.inner.set_san(pc, new)     # 真写进 store
        raise RuntimeError("半写后失败")


def test_strict_failure_rollback() -> None:
    print("-- strict 失败回滚（set_san 半写后抛错）--")
    store, pc = seeded(san=10, san_max=20, round_no=5)
    inner = rules_for(store)
    rules = HalfWriteRules(inner)
    trace = Trace()

    res = strict_commit._apply_san(store, rules, 3, trace=trace, round_no=5)

    check("失败位：san=0 + error 原文（含类型与消息）",
          res.get("san") == 0
          and "apply_error: RuntimeError: 半写后失败" in str(res.get("error")),
          brief(res))
    check("回滚：SAN 仍 10（半写被撤销）", san_of(store, pc) == 10,
          "san=%d" % san_of(store, pc))
    check("回滚：无幂等标记 / 无世界事件",
          marks_of(store) == {} and world_events(store) == [],
          f"marks={len(marks_of(store))} ev={len(world_events(store))}")
    check("trace 记 settle_error（含失败原文）",
          trace.has("settle_error")
          and any("半写后失败" in t for t in trace.texts("settle_error")),
          str(trace.rows))


def test_strict_facade_exception_degrade() -> None:
    print("-- strict 失败降级（facade 抛异常）--")
    store, pc = seeded(san=10, san_max=20, round_no=5)
    rules = rules_for(store)
    trace = Trace()
    original = hp_change.resource_change

    def boom(*_a, **_kw):
        raise TypeError("facade 崩了")

    hp_change.resource_change = boom
    try:
        res = strict_commit._apply_san(store, rules, 3, trace=trace, round_no=5)
    finally:
        hp_change.resource_change = original

    check("异常降级：san=0 + error 原文 Type: msg",
          res.get("san") == 0 and res.get("error") == "TypeError: facade 崩了",
          brief(res))
    check("异常降级不炸整轮：SAN 仍 10、零事件",
          san_of(store, pc) == 10 and world_events(store) == [],
          f"san={san_of(store, pc)} ev={len(world_events(store))}")
    check("trace 记 settle_error",
          any("TypeError: facade 崩了" in t for t in trace.texts("settle_error")),
          str(trace.rows))


class EventFailStore:
    """代理 StateStore：只让 append_event 失败（SAN 写面照常）。"""

    def __init__(self, inner: StateStore) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def append_event(self, *_a, **_kw):
        raise OSError("事件账只读")


def test_strict_event_persist_failed() -> None:
    print("-- strict 事件账失败位 event_saved=False --")
    inner, pc = seeded(san=10, san_max=20, round_no=5)
    rules = rules_for(inner)
    store = EventFailStore(inner)
    trace = Trace()

    res = strict_commit._apply_san(store, rules, 3, trace=trace, round_no=5)

    check("SAN 已扣（10→7）但 event_saved=False",
          res.get("san") == -3 and res.get("event_saved") is False
          and san_of(inner, pc) == 7, brief(res))
    check("trace 记 event_persist_failed（含失败原文）",
          trace.has("event_persist_failed")
          and any("事件账只读" in t
                  for t in trace.texts("event_persist_failed")),
          str(trace.rows))
    check("SAN 写面仍走 apply（有幂等标记）",
          len(marks_of(inner)) == 1, brief(marks_of(inner)))


# ============================================================
# 6. 掷骰后果（dice_offer._apply_consequence）：失败扣 / 成功不扣
# ============================================================
def _enable_marker_params():
    """临时打开 DICE_MARKER_PARAMS（派生值检定段门控）；返回原值供还原。"""
    import config
    prev = bool(getattr(config, "DICE_MARKER_PARAMS", False))
    config.DICE_MARKER_PARAMS = True
    return prev


def _restore_marker_params(prev: bool) -> None:
    import config
    config.DICE_MARKER_PARAMS = prev


def test_dice_failed_check_deducts() -> None:
    print("-- dice 理智失败扣 SAN，且只调 resource_change 一次 --")
    prev = _enable_marker_params()
    try:
        store, pc = seeded(san=10, san_max=20, round_no=3)
        rules = rules_for(store)
        rules.cfg["san_check"]["default_loss_fail"] = "3"   # 固定损失，可复跑
        pce = store.get_entity(pc)
        record = {"skill": "理智", "success": False, "round": 3,
                  "request_id": "rid-dice-1"}
        trace = Trace()
        calls: list[dict] = []
        original = hp_change.resource_change

        def spy(*args, **kwargs):
            calls.append({"args": args, "kwargs": kwargs})
            return original(*args, **kwargs)

        hp_change.resource_change = spy
        try:
            dice_offer._apply_consequence(store, rules, pce, record, trace=trace)
        finally:
            hp_change.resource_change = original

        check("SAN 10→7，HP 未被碰",
              san_of(store, pc) == 7 and hp_of(store, pc) == 10,
              f"san={san_of(store, pc)} hp={hp_of(store, pc)}")
        check("记录四键：before=10 / loss=3 / expr='3' / after=7",
              record.get("san_before") == 10 and record.get("san_loss") == 3
              and record.get("san_loss_expr") == "3"
              and record.get("san_after") == 7, brief(record))
        sent = calls[0] if calls else {"args": (), "kwargs": {}}
        kw = sent.get("kwargs") or {}
        check("恰调 resource_change 1 次（store / san / -3）",
              len(calls) == 1 and sent["args"][0] is store
              and sent["args"][1] == "san" and sent["args"][2] == -3,
              brief({"args": sent["args"][:3], "kw": kw}))
        check("source=dice_offer / cause=san_check / round_no=3",
              kw.get("source") == "dice_offer" and kw.get("cause") == "san_check"
              and kw.get("round_no") == 3, brief(kw))
        check("只 1 个 change_san 幂等标记（round=3）",
              len(marks_of(store)) == 1
              and list(marks_of(store).values())[0].get("type") == "change_san"
              and list(marks_of(store).values())[0].get("round") == 3,
              brief(marks_of(store)))
        check("trace 记 san_consequence（loss=3）",
              trace.has("san_consequence")
              and any("loss=3" in t for t in trace.texts("san_consequence")),
              str(trace.rows))
    finally:
        _restore_marker_params(prev)


def test_dice_success_no_write() -> None:
    print("-- dice 理智成功：loss=0 不落写 --")
    prev = _enable_marker_params()
    try:
        store, pc = seeded(san=10, san_max=20, round_no=3)
        rules = rules_for(store)
        pce = store.get_entity(pc)
        record = {"skill": "理智", "success": True, "round": 3,
                  "request_id": "rid-dice-2"}
        calls: list[dict] = []
        original = hp_change.resource_change

        def spy(*args, **kwargs):
            calls.append({"args": args, "kwargs": kwargs})
            return original(*args, **kwargs)

        hp_change.resource_change = spy
        try:
            dice_offer._apply_consequence(store, rules, pce, record)
        finally:
            hp_change.resource_change = original

        check("成功：SAN 仍 10、零事件、零标记",
              san_of(store, pc) == 10 and world_events(store) == []
              and marks_of(store) == {}, f"san={san_of(store, pc)}")
        check("成功：不调 resource_change（loss=0 不是变动）",
              calls == [], brief(calls))
        check("成功：记录四键 loss=0 / after=10",
              record.get("san_before") == 10 and record.get("san_loss") == 0
              and record.get("san_after") == 10, brief(record))
    finally:
        _restore_marker_params(prev)


class RaisingSetSan:
    """半写后抛错（验证 apply 事务整笔回滚）；其余参数够 _apply_consequence 用。"""

    def __init__(self, store: StateStore) -> None:
        self._state = store
        self.cfg = {"san_check": {"default_loss_fail": "3",
                                  "default_loss_success": "0"}}
        self.calls = 0

    def roll_dice_expr(self, expr: str) -> int:
        return 3

    def set_san(self, pc, new):
        self.calls += 1
        self._state.update_entity(pc["id"], {"core": {"san": int(new)}},
                                  source="half_write")
        raise RuntimeError("san 半写后失败")


def test_dice_failure_rollback() -> None:
    print("-- dice 失败回滚（set_san 半写后抛错）--")
    prev = _enable_marker_params()
    try:
        store, pc = seeded(san=10, san_max=20, round_no=3)
        rules = RaisingSetSan(store)
        pce = store.get_entity(pc)
        record = {"skill": "理智", "success": False, "round": 3,
                  "request_id": "rid-dice-3"}
        trace = Trace()
        err = ""
        try:
            dice_offer._apply_consequence(store, rules, pce, record, trace=trace)
        except Exception as exc:      # noqa: BLE001 - 失败口径：直接抛错
            err = f"{type(exc).__name__}: {exc}"

        check("失败：按现有口径抛错，异常含 apply_error 原文",
              "RuntimeError" in err
              and "apply_error: RuntimeError: san 半写后失败" in err,
              err)
        check("回滚：SAN 仍 10、无标记",
              san_of(store, pc) == 10 and marks_of(store) == {},
              f"san={san_of(store, pc)}")
        check("回滚：记录未写 san_after（不假装已扣）",
              "san_after" not in record, brief(record))
        check("trace 记 san_apply_failed（含失败原文）",
              trace.has("san_apply_failed")
              and any("san 半写后失败" in t
                      for t in trace.texts("san_apply_failed")),
              str(trace.rows))
    finally:
        _restore_marker_params(prev)


def test_dice_facade_exception_propagates() -> None:
    print("-- dice 失败降级按现有：facade 异常直接上抛 --")
    prev = _enable_marker_params()
    try:
        store, pc = seeded(san=10, san_max=20, round_no=3)
        rules = rules_for(store)
        pce = store.get_entity(pc)
        record = {"skill": "理智", "success": False, "round": 3,
                  "request_id": "rid-dice-4"}
        original = hp_change.resource_change

        def boom(*_a, **_kw):
            raise TypeError("facade 崩了")

        hp_change.resource_change = boom
        err = ""
        try:
            dice_offer._apply_consequence(store, rules, pce, record)
        except Exception as exc:      # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
        finally:
            hp_change.resource_change = original

        check("异常上抛：TypeError: facade 崩了",
              err == "TypeError: facade 崩了", err)
        check("异常不写状态：SAN 仍 10 / 记录无 san_after",
              san_of(store, pc) == 10 and "san_after" not in record,
              f"san={san_of(store, pc)}")
    finally:
        _restore_marker_params(prev)


# ============================================================
# 7. settle 全链（主 kind=san，失败分支不调 LLM）
# ============================================================
def test_settle_main_san() -> None:
    print("-- settle 主 kind=san（失败分支，不调 LLM）--")
    store, pc = seeded(san=10, san_max=20, round_no=5)
    rules = rules_for(store)
    rec = {"round": 5, "kind": "san", "text": "那东西让你脊背发凉，理智一晃。",
           "conflict_types": [strict_commit.C_SAN_TEXT],
           "conflicts": [{"type": strict_commit.C_SAN_TEXT, "d_san": -2}],
           "san_amount": 2, "request_id": "rid-san-1",
           "raw_text_len": 22, "final_text_len": 22, "guard_delta": 0,
           "player_input": "我盯着它", "created_at": "2026-01-01 08:00:00"}
    resolved = {"success": False, "request_id": "rid-san-1", "skill": "理智",
                "difficulty": "常规", "count": 1, "target": 50,
                "base_skill": 40, "roll": 78, "level": "fail",
                "summary": "失败"}
    out = asyncio.run(strict_commit.settle(store, rules, resolved, rec))
    check("settle：applied.san=-2 / event_saved=True / SAN 10→8",
          out.get("applied", {}).get("san") == -2
          and out["applied"].get("event_saved") is True
          and san_of(store, pc) == 8, brief(out.get("applied")))
    check("settle：世界事件 detail 仍是严格提交结算口径",
          [e.get("detail") for e in world_events(store)]
          == ["SAN 10→8（严格提交·骰点结算）"],
          brief([e.get("detail") for e in world_events(store)]))


# ============================================================
# 8. 写者资格（静态扫描）
# ============================================================
def test_writer_guard() -> None:
    print("-- SAN 写者资格：coc/*.py set_san( 调用 --")
    calls = _scan_set_san_calls(COC)
    seen = sorted({f for f, _ in calls})
    check("扫描到 set_san 调用：%s" % (seen or "无"), bool(calls),
          "扫描空转")
    bad = sorted(f for f in seen if f not in SAN_ALLOWED)
    check("调用者均在已登记模块（%d 处 / %d 文件）" % (len(calls), len(seen)),
          not bad, "\n" + "\n".join("    " + f for f in bad))
    check("event_apply.py 在名单里（apply 事务是 SAN 唯一写面）",
          "event_apply.py" in seen, "seen=%r" % (seen,))
    missed = [f for f in SAN_WRITERS_MIGRATED if f in seen]
    check("strict_commit.py / dice_offer.py 已不调 set_san", not missed,
          "仍调用：%r" % (missed,))
    names = _called_names(dice_offer._apply_consequence)
    check("_apply_consequence 调用 resource_change / 不再调 set_san",
          "resource_change" in names and "set_san" not in names, str(names))


# ============================================================
def main() -> int:
    print("SAN 旧写者迁移测试：")
    test_strict_deduction()
    test_strict_routes_through_facade()
    test_strict_no_rules_no_direct_write()
    test_strict_no_double_write()
    test_strict_failure_rollback()
    test_strict_facade_exception_degrade()
    test_strict_event_persist_failed()
    test_dice_failed_check_deducts()
    test_dice_success_no_write()
    test_dice_failure_rollback()
    test_dice_facade_exception_propagates()
    test_settle_main_san()
    test_writer_guard()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
