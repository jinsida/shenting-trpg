# -*- coding: utf-8 -*-
"""resource_change 升格测试
=========================================


SAN 收口：``RESOURCE_HANDLERS["san"]`` 已注册（SAN 原语见
``test_san_resource.py``）。本文件删去 ``san`` 的「不支持」样本，注册表断言改为
``{"hp", "san"}``，只保留「不注册 mp」；SAN 行为归 ``test_san_resource.py``，
本文件不重复覆盖。

MP 收口：``RESOURCE_HANDLERS["mp"]`` 已注册（MP 原语见
``test_mp_resource.py``）。本文件再删去 ``mp`` 的「不支持」样本，注册表断言改为
``{"hp", "san", "mp"}``；MP 行为归 ``test_mp_resource.py``，本文件不重复覆盖。

覆盖
----
1. **hp 行为不变**：``resource_change(state, "hp", delta, ...)`` 正/负 delta、
   上下 clamp、delta=0 no-op；四键结果；HP 只经 ``rules.set_hp``；
   与旧入口 ``change_hp`` 对同一实参**交给 apply 的事件逐字相同**
   （字段顺序无关，逐键比对）；
2. **非支持资源拒绝（零写入）**：``luck`` / ``hp_max`` / 空串 / None →
   ``ok=False``、``applied=False``、``reason="unsupported_resource"``、
   ``event_id=""``；快照逐字不变（无事件、无 claim、无幂等标记、无 outbox）；
3. **别名为兼容口**：``change_hp`` 仍是可调用属性，参数表与升格前逐字一致
   （11 参），调用时确实转发 ``resource="hp"`` 且实参逐项透传；
4. **注册表分派、不写 if**：``RESOURCE_HANDLERS == {"hp": _hp, "san": _san,
   "mp": _mp}``；``resource_change`` 源码里没有 ``resource ==`` 语义分支、
   没有 ``== "hp"`` 字面比较；
5. **trunk / strict 确实改调**：运行时 spy——两侧都以
   ``resource_change(state, "hp", delta, ...)`` 调用（位置参数 =
   state/resource/delta，其余关键字逐字段透传），返回结构不变；
6. **边界**：facade 只 import ``coc.event_apply``；不 import
   ``main`` / ``engine.game_loop`` / ``coc.strict_commit``。

运行：``python -X utf8 -B tests/test_resource_change.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则 / 唯一写点：HP 只经 ``rules.set_hp``（apply 事务内）；升格只把
  「造事件 + 调 apply」收成**一个分派口**，不新增直写、不判伤情真假。
· AI 判断权保留：是否受伤、伤多重、叫什么伤仍由 KP 报；facade 不预判。
· 剃刀原理：注册表只放已实现资源（hp / san），未支持资源直接拒；不提供运行时
  注册口、不加 MP、不建条件系统。
· 开关法：trunk 关态不装配本模块；显式 0 逐字旧路径（既有测试守）。
· 可证伪优先：事件逐键比对 + 快照比对 + 静态源码断言 + 运行时 spy；
  任一条被复跑推翻即改判。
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

import coc.event_apply as event_apply  # noqa: E402
import coc.event_outbox as event_outbox  # noqa: E402
import coc.hp_change as hp_change  # noqa: E402
import coc.strict_commit as strict_commit  # noqa: E402
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import (  # noqa: E402
    INJURY_CLAIMS_TYPE,
    derive_injury_key,
    register_trunk_tools,
)
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
FACADE_KEYS = {"ok", "applied", "reason", "event_id"}
UNSUPPORTED = "unsupported_resource"
HINT = "HP归0即昏迷濒死，请据此叙事。"
TOOL_KEYS = {"hp_before", "hp_after", "hp_max", "hint"}
OUTBOX_TYPE = event_outbox.STATE_TYPE
EVENT_LIMIT = 100000
# 升格前 change_hp 的参数表（state, delta + 9 个可选）；本刀必须逐字保留。
LEGACY_PARAMS = ["state", "delta", "cause", "source", "evidence", "event_id",
                 "round_no", "rules", "enqueue", "injury_key", "severity"]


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


def seeded(hp: int = 10, hp_max: int = 12, round_no: int = 5):
    store = StateStore()
    store.set_round(round_no)
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": hp, "hp_max": hp_max}},
        source="test")
    return store, pc


def gateway_for(store: StateStore):
    gateway = ToolGateway()
    rules = RulesEngine()
    rules.setup_tools(gateway, store)
    register_trunk_tools(gateway, store, rules)
    return gateway, rules


def hp_of(store: StateStore, pc_id: str) -> int:
    return int(store.get_entity(pc_id)["data"]["core"]["hp"])


def typed(store: StateStore, name: str) -> dict:
    table = (store.snapshot().get("typed_data") or {}).get(name) or {}
    return dict(table) if isinstance(table, dict) else {}


def claims_of(store: StateStore) -> dict:
    return typed(store, INJURY_CLAIMS_TYPE)


def marks_of(store: StateStore) -> dict:
    return typed(store, "event_apply")


def outbox_of(store: StateStore) -> dict:
    return {k: v for k, v in typed(store, OUTBOX_TYPE).items()
            if isinstance(v, dict)}


def world_events(store: StateStore) -> list[dict]:
    return [dict(e) for e in store.get_events(limit=EVENT_LIMIT)]


def side_effects(store: StateStore) -> dict:
    """HP 之外的可比事实面（不含时间戳/事务日志）。"""
    return {"events": [e.get("detail") for e in world_events(store)],
            "claims": claims_of(store), "outbox": outbox_of(store)}


class SpyRules:
    """记录 ``set_hp`` 实参；其余属性透传给真 rules。"""

    def __init__(self, inner: RulesEngine) -> None:
        self.inner = inner
        self.calls: list[tuple[str, int]] = []

    def set_hp(self, pc: dict, new: int) -> None:
        self.calls.append((str(pc.get("id")), int(new)))
        self.inner.set_hp(pc, new)

    def __getattr__(self, name):
        return getattr(self.inner, name)


class Capture:
    """包一次 apply_event：记录事件与关键实参，然后照原样调用。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self._original = None

    def __enter__(self):
        self._original = hp_change.event_apply.apply_event
        original = self._original

        def spy(state, event, *args, **kwargs):
            self.calls.append({"event": dict(event), "kwargs": dict(kwargs),
                               "args": args})
            return original(state, event, *args, **kwargs)

        hp_change.event_apply.apply_event = spy
        return self

    def __exit__(self, *_exc):
        hp_change.event_apply.apply_event = self._original
        return False


# ============================================================
# 1. hp 行为不变：与旧入口逐键等价（facade → apply 的入参）
# ============================================================
def test_hp_event_equivalence() -> None:
    print("-- hp：resource_change 与 change_hp 交给 apply 的事件逐字相同 --")
    evidence = "刀砍在肩上，血涌出来"
    kwargs = dict(cause="attack", source="test", evidence=evidence,
                  event_id="eq-1", round_no=5, enqueue=True,
                  injury_key="eq-key", severity="moderate")

    store_a, _pc_a = seeded()
    _ga, rules_a = gateway_for(store_a)
    with Capture() as cap_a:
        res_a = hp_change.change_hp(store_a, -3, rules=rules_a, **kwargs)

    store_b, _pc_b = seeded()
    _gb, rules_b = gateway_for(store_b)
    with Capture() as cap_b:
        res_b = hp_change.resource_change(store_b, "hp", -3, rules=rules_b,
                                          **kwargs)

    ev_a = cap_a.calls[0]["event"] if cap_a.calls else {}
    ev_b = cap_b.calls[0]["event"] if cap_b.calls else {}
    check("等价：两侧各调 apply 1 次", len(cap_a.calls) == 1
          and len(cap_b.calls) == 1, f"a={len(cap_a.calls)} b={len(cap_b.calls)}")
    check("等价：事件字典逐键相同（含 event_id/injury_key/severity）",
          ev_a == ev_b and ev_a.get("type") == "change_hp"
          and ev_a.get("delta") == -3, f"a={brief(ev_a)} b={brief(ev_b)}")
    check("等价：apply 关键字实参相同（round_no/enqueue/rules 语义）",
          (cap_a.calls[0]["kwargs"].get("round_no")
           == cap_b.calls[0]["kwargs"].get("round_no") == 5)
          and cap_a.calls[0]["kwargs"].get("enqueue") is True
          and cap_b.calls[0]["kwargs"].get("enqueue") is True,
          f"a={brief(cap_a.calls[0]['kwargs'])} "
          f"b={brief(cap_b.calls[0]['kwargs'])}")
    check("等价：返回四键且 ok/applied 为真",
          res_a == res_b and set(res_b) == FACADE_KEYS
          and res_b.get("ok") is True, brief(res_b))
    check("等价：HP 两侧同变动（10→7）",
          hp_of(store_a, _pc_a) == hp_of(store_b, _pc_b) == 7,
          f"a={hp_of(store_a, _pc_a)} b={hp_of(store_b, _pc_b)}")


# ============================================================
# 2. hp 行为不变：正/负/clamp/no-op + 唯一写点
# ============================================================
def test_hp_behavior() -> None:
    print("-- hp：正/负 delta、clamp、no-op、只经 rules.set_hp --")
    store, pc = seeded(hp=10, hp_max=12)
    _g, rules = gateway_for(store)
    spy = SpyRules(rules)
    res = hp_change.resource_change(store, "hp", -3, cause="attack",
                                    evidence="肩头被划开，血渗出来",
                                    round_no=5, rules=spy)
    check("负 delta：HP 10→7 + applied=True",
          res.get("ok") is True and res.get("applied") is True
          and hp_of(store, pc) == 7, brief(res))
    check("负 delta：rules.set_hp 恰 1 次且写目标值 7",
          spy.calls == [(str(pc), 7)], brief(spy.calls))
    claim = claims_of(store).get(
        derive_injury_key("肩头被划开，血渗出来", "attack")) or {}
    check("负 delta：claim 按 evidence+cause 派生键落账",
          claim.get("evidence") == "肩头被划开，血渗出来"
          and claim.get("round") == 5, brief(claims_of(store)))

    store2, pc2 = seeded(hp=10, hp_max=12)
    _g2, rules2 = gateway_for(store2)
    up = hp_change.resource_change(store2, "hp", 5, cause="treatment",
                                   rules=rules2)
    check("正 delta：HP 10→12（上 clamp）",
          up.get("ok") is True and hp_of(store2, pc2) == 12, brief(up))

    store3, pc3 = seeded(hp=3, hp_max=12)
    _g3, rules3 = gateway_for(store3)
    down = hp_change.resource_change(
        store3, "hp", -30, cause="environment",
        evidence="从二楼摔下，腿骨裂了", round_no=5, rules=rules3)
    check("下 clamp：HP 3→0",
          down.get("ok") is True and hp_of(store3, pc3) == 0, brief(down))

    store4, pc4 = seeded(hp=10, hp_max=12)
    _g4, rules4 = gateway_for(store4)
    spy4 = SpyRules(rules4)
    zero = hp_change.resource_change(store4, "hp", 0, round_no=5, rules=spy4)
    check("delta=0：ok=True / applied=False / no_state_change / HP 不动",
          zero.get("ok") is True and zero.get("applied") is False
          and zero.get("reason") == "no_state_change"
          and hp_of(store4, pc4) == 10, brief(zero))
    check("delta=0：同值不调 rules.set_hp", spy4.calls == [],
          brief(spy4.calls))


# ============================================================
# 3. 非支持资源：拒绝且零写入
# ============================================================
def test_unsupported_resource() -> None:
    print("-- 非支持资源：unsupported_resource 且零写入 --")
    for resource in ("luck", "hp_max", "", None):
        store, pc = seeded(hp=10, hp_max=12)
        _g, rules = gateway_for(store)
        before = store.snapshot()
        res = hp_change.resource_change(
            store, resource, -3, cause="attack", evidence="不该写入",
            round_no=5, rules=rules)
        show = "<None>" if resource is None else repr(resource)
        check(f"非支持[{show}]：四键 + ok/applied 双 False + reason 原文",
              set(res) == FACADE_KEYS and res.get("ok") is False
              and res.get("applied") is False
              and res.get("reason") == UNSUPPORTED
              and res.get("event_id") == "", brief(res))
        check(f"非支持[{show}]：快照逐字不变（零写入）",
              store.snapshot() == before, "snapshot changed")
        check(f"非支持[{show}]：无世界事件 / 无 claim / 无标记 / 无 outbox",
              world_events(store) == [] and claims_of(store) == {}
              and marks_of(store) == {} and outbox_of(store) == {},
              brief(side_effects(store)))
        check(f"非支持[{show}]：HP 仍 10", hp_of(store, pc) == 10,
              "hp=%d" % hp_of(store, pc))

    # 资源名两侧空白按 strip 处理（注册表键本身是 "hp"）
    store, pc = seeded(hp=10, hp_max=12)
    _g, rules = gateway_for(store)
    res = hp_change.resource_change(store, " hp ", -2,
                                    evidence="边缘擦伤", rules=rules)
    check("资源名 strip：' hp ' 仍按 hp 处理（HP 10→8）",
          res.get("ok") is True and hp_of(store, pc) == 8, brief(res))


# ============================================================
# 4. change_hp 兼容别名
# ============================================================
def test_alias_compat() -> None:
    print("-- change_hp 兼容别名：参数表逐字不变 + 转发 resource='hp' --")
    sig = inspect.signature(hp_change.change_hp)
    check("别名：change_hp 参数表与升格前逐字一致",
          list(sig.parameters) == LEGACY_PARAMS, str(list(sig.parameters)))
    check("别名：change_hp 仍是模块属性且可调用",
          callable(getattr(hp_change, "change_hp", None)), "missing")

    store, pc = seeded(hp=10, hp_max=12)
    _g, rules = gateway_for(store)
    calls: list[dict] = []
    original = hp_change.resource_change

    def spy(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return original(*args, **kwargs)

    hp_change.resource_change = spy
    try:
        res = hp_change.change_hp(store, -2, cause="mechanical",
                                  evidence="木刺扎进手掌", event_id="alias-1",
                                  round_no=5, rules=rules, enqueue=False,
                                  injury_key="alias-key", severity="minor")
    finally:
        hp_change.resource_change = original

    sent = calls[0] if calls else {"args": (), "kwargs": {}}
    kw = sent.get("kwargs") or {}
    check("别名：转发 1 次，位置参数 state / 'hp' / delta",
          len(calls) == 1 and sent["args"][0] is store
          and sent["args"][1] == "hp" and sent["args"][2] == -2,
          f"{len(calls)} args={brief([str(a)[:40] for a in sent['args']])}")
    check("别名：9 个关键字逐项透传",
          kw.get("cause") == "mechanical" and kw.get("source") == "hp_change"
          and kw.get("evidence") == "木刺扎进手掌"
          and kw.get("event_id") == "alias-1" and kw.get("round_no") == 5
          and kw.get("rules") is rules and kw.get("enqueue") is False
          and kw.get("injury_key") == "alias-key"
          and kw.get("severity") == "minor", brief(kw))
    check("别名：返回四键 + HP 10→8",
          set(res) == FACADE_KEYS and res.get("ok") is True
          and hp_of(store, pc) == 8, brief(res))


# ============================================================
# 5. 注册表分派（静态）：不写 if resource ==，不注册 mp
# ============================================================
def _called_names(func) -> list[str]:
    tree = ast.parse(inspect.getsource(func))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            out.append(str(fn.attr) if isinstance(fn, ast.Attribute)
                       else str(fn.id) if isinstance(fn, ast.Name) else "")
    return out


def _resource_compares(func) -> list[str]:
    """AST 里出现 ``resource`` 的比较表达式（``if resource ==`` 会在这里现形）。

    只看代码节点，不看 docstring —— 文档里写「不做 if resource ==」不算分支。
    """
    tree = ast.parse(inspect.getsource(func))
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        names = [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]
        consts = [n.value for n in ast.walk(node)
                  if isinstance(n, ast.Constant)]
        if "resource" in names or any(c in ("hp", "mp", "san") for c in consts):
            bad.append(ast.unparse(node))
    return bad


def _imported_names(module) -> set[str]:
    """模块的 import 面（``from coc import event_apply`` → ``coc.event_apply``）。"""
    tree = ast.parse(inspect.getsource(module))
    full: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            base = node.module or ""
            for a in node.names:
                full.add(f"{base}.{a.name}" if base else a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                full.add(a.name)
    return full


def test_registry_dispatch_static() -> None:
    print("-- 注册表分派（静态）--")
    registry = getattr(hp_change, "RESOURCE_HANDLERS", None)
    check("注册表：RESOURCE_HANDLERS 是 dict 且键恰为 {'hp', 'san', 'mp'}",
          isinstance(registry, dict)
          and set(registry) == {"hp", "san", "mp"},
          brief(list(registry) if isinstance(registry, dict) else registry))
    check("注册表：'hp' 表项是 _hp 处理器（同一函数对象）",
          isinstance(registry, dict)
          and registry.get("hp") is getattr(hp_change, "_hp", None),
          repr(registry.get("hp") if isinstance(registry, dict) else None))
    check("注册表：mp 已注册（MP 刀；本文件不重复覆盖其行为）",
          isinstance(registry, dict) and "mp" in registry,
          brief(list(registry) if isinstance(registry, dict) else registry))

    src = inspect.getsource(hp_change.resource_change)
    compares = _resource_compares(hp_change.resource_change)
    check("分派：代码里没有 `if resource ==` 语义分支（AST Compare 面）",
          compares == [], brief(compares))
    check("分派：源码里没有 `== \"hp\"` 字面比较",
          '== "hp"' not in src and "== 'hp'" not in src, src[:200])
    check("分派：走注册表查表（RESOURCE_HANDLERS.get / [）",
          "RESOURCE_HANDLERS.get(" in src or "RESOURCE_HANDLERS[" in src,
          src[:200])

    # 处理器签名固定：handler(state, delta, **kwargs)
    handler = registry.get("hp") if isinstance(registry, dict) else None
    params = list(inspect.signature(handler).parameters) if handler else []
    check("处理器：_hp 形参为 state/delta + 关键字",
          len(params) == 2 or (len(params) > 2 and params[0] == "state"
                               and params[1] == "delta"), str(params))


# ============================================================
# 6. trunk / strict 运行时确实改调 resource_change
# ============================================================
def test_trunk_routes_through_resource_change() -> None:
    print("-- trunk__change_hp 运行时改调 resource_change --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    gateway, rules = gateway_for(store)
    calls: list[dict] = []
    original = hp_change.resource_change

    def spy(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return original(*args, **kwargs)

    hp_change.resource_change = spy
    try:
        out = asyncio.run(gateway.execute(
            "trunk__change_hp",
            {"delta": -3, "evidence": "爪子抓进肩膀，血把袖子染透",
             "cause": "attack", "reason": "爪子抓进肩膀"}))
    finally:
        hp_change.resource_change = original

    sent = calls[0] if calls else {"args": (), "kwargs": {}}
    kw = sent.get("kwargs") or {}
    check("trunk：恰调 resource_change 1 次，resource='hp' / delta=-3",
          len(calls) == 1 and sent["args"][0] is store
          and sent["args"][1] == "hp" and sent["args"][2] == -3,
          f"{len(calls)} args={brief([str(a)[:40] for a in sent['args']])}")
    check("trunk：source/event_id/round/rules/enqueue 逐项透传",
          kw.get("source") == "trunk"
          and str(kw.get("event_id") or "").startswith("trunk-hp:5:")
          and kw.get("round_no") == 5 and kw.get("rules") is rules
          and kw.get("enqueue") is True, brief(kw))
    check("trunk：举证字段 injury_key/evidence/cause 保留",
          kw.get("injury_key")
          == derive_injury_key("爪子抓进肩膀，血把袖子染透", "attack")
          and kw.get("evidence") == "爪子抓进肩膀，血把袖子染透"
          and kw.get("cause") == "attack", brief(kw))
    check("trunk：返回仍是旧四键 + HP 10→7 + hint",
          set(out) == TOOL_KEYS and out.get("hp_after") == 7
          and out.get("hint") == HINT and hp_of(store, pc) == 7,
          brief(out))


def test_strict_routes_through_resource_change() -> None:
    print("-- strict_commit._apply_hp 运行时改调 resource_change --")
    store, pc = seeded(hp=10, hp_max=12, round_no=5)
    _gateway, rules = gateway_for(store)
    calls: list[dict] = []
    original = hp_change.resource_change

    def spy(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return original(*args, **kwargs)

    hp_change.resource_change = spy
    try:
        res = strict_commit._apply_hp(store, rules, 3, round_no=5)
    finally:
        hp_change.resource_change = original

    sent = calls[0] if calls else {"args": (), "kwargs": {}}
    kw = sent.get("kwargs") or {}
    check("strict：恰调 resource_change 1 次，resource='hp' / delta=-3",
          len(calls) == 1 and sent["args"][0] is store
          and sent["args"][1] == "hp" and sent["args"][2] == -3,
          f"{len(calls)} args={brief([str(a)[:40] for a in sent['args']])}")
    check("strict：source/cause=settlement、evidence=None、rules/round 透传",
          kw.get("source") == "settlement"
          and kw.get("cause") == "settlement"
          and "evidence" in kw and kw.get("evidence") is None
          and kw.get("rules") is rules and kw.get("round_no") == 5, brief(kw))
    check("strict：返回键 {hp, event_saved} + HP 10→7 + 世界事件 1 条",
          set(res) == {"hp", "event_saved"} and res.get("hp") == -3
          and res.get("event_saved") is True and hp_of(store, pc) == 7
          and [e.get("detail") for e in world_events(store)]
          == ["10→7（严格提交·骰点结算）"], brief(res))
    check("strict：结算不落 injury_claims", claims_of(store) == {},
          brief(claims_of(store)))


# ============================================================
# 7. 边界：facade 只依赖 apply
# ============================================================
def test_scope_and_imports() -> None:
    print("-- 边界：facade 只 import event_apply --")
    imported = _imported_names(hp_change)
    check("边界：hp_change 只 import coc.event_apply（+ __future__）",
          imported == {"coc.event_apply", "__future__.annotations"},
          str(sorted(imported)))
    check("边界：不 import main", "main" not in sys.modules)
    check("边界：不 import engine.game_loop",
          "engine.game_loop" not in sys.modules)
    check("边界：import 面里没有 strict_commit",
          not any("strict_commit" in name for name in imported),
          str(sorted(imported)))


def main() -> int:
    print("resource_change 升格测试：")
    test_hp_event_equivalence()
    test_hp_behavior()
    test_unsupported_resource()
    test_alias_compat()
    test_registry_dispatch_static()
    test_trunk_routes_through_resource_change()
    test_strict_routes_through_resource_change()
    test_scope_and_imports()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
