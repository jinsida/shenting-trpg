# -*- coding: utf-8 -*-
"""P2b 剩余 place 直建入口收口验收。

覆盖
----
1. 统一准入 helper：仅 region/site/room 允许新建 resident place；
   缺类型/unknown/micro/threshold 不允许（单一判定源在 place_tree）。
2. location_authority.create_place / apply_authority：
   claim 可选 place_type；resident 放行；缺/micro/threshold/unknown 不建并报告；
   显式 PLACE_ADMISSION_ENABLED=0 回退旧路径；异常/报告路径不留半写实体。
3. structured_extraction pending place 转正：
   读取既有 place_type；resident 转正；缺/非法类型不转正（保持 pending）；
   显式 0 回退；item/npc 不变。
4. engine.tool_proposal create_entity op：
   place 读取可选 place_type（op 或 data）；resident 放行；
   缺/micro/threshold/unknown 拒绝 op（不落盘）；显式 0 回退；其他 etype 不变。

运行：``python -X utf8 -B tests/test_p2b_place_entry_closure.py``
只用内存 StateStore；不联网、不写日志/存档/__pycache__。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001
    pass

from engine.state_store import StateStore  # noqa: E402
from engine import tool_proposal  # noqa: E402
from coc import place_tree  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import location_authority  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
_MISSING = object()


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail and not ok else ""))


def _entities_named(state: StateStore, name: str) -> list[dict]:
    out = []
    for e in state.list_entities(only_world=False):
        core = ((e.get("data") or {}).get("core") or {})
        if core.get("name") == name:
            out.append(e)
    return out


def _place_entities(state: StateStore) -> list[dict]:
    return [e for e in state.list_entities(only_world=False)
            if e.get("type") == "place"]


# ============================================================
# 1. 统一准入 helper
# ============================================================
def test_unified_helper() -> None:
    print("\n[1] 统一准入 helper（place_tree 单一判定源）")
    for pt in ("region", "site", "room", " ROOM "):
        d = place_tree.place_admission(pt)
        check(f"allowed: {pt!r}",
              d.get("allowed") is True and d.get("reason") == "",
              repr(d))
    cases = [
        (None, "place_type_missing"),
        (_MISSING, "place_type_missing"),
        ("", "place_type_missing"),
        ("   ", "place_type_missing"),
        (123, "place_type_missing"),
        ("micro", "place_type_micro"),
        ("threshold", "place_type_threshold"),
        ("market", "place_type_unknown"),
        ("place", "place_type_unknown"),
    ]
    for pt, reason in cases:
        d = place_tree.place_admission(None if pt is _MISSING else pt)
        check(f"denied: {pt!r} → {reason}",
              d.get("allowed") is False and d.get("reason") == reason,
              repr(d))
    check("entity_scan 准入判定委托同一单源",
          entity_scan.place_admission_decision("room") == (True, "")
          and entity_scan.place_admission_decision("micro")
          == (False, "place_type_micro")
          and entity_scan.place_admission_decision(None)
          == (False, "place_type_missing"))
    check("PLACE_ADMISSION_ENABLED 缺省开（bool True）",
          place_tree.place_admission_enabled() is True
          and bool(getattr(config, "PLACE_ADMISSION_ENABLED", None)) is True,
          repr(getattr(config, "PLACE_ADMISSION_ENABLED", None)))


# ============================================================
# 2. location_authority
# ============================================================
def _authority_state(round_no: int, name: str, place_type=_MISSING):
    state = StateStore()
    state.set_round(round_no)
    state.register_type("clock", 1, "测试 clock")
    state.register_type("entity_claim", 1, "测试 entity_claim")
    pc_id = state.create_entity("pc", {"core": {"name": "林远",
                                               "possessions": []}},
                                source="test")
    state.set_data("clock", "now",
                   {"day": 1, "slot": "上午", "place": "旧地点"},
                   source="test")
    claim = {"attribute": "location", "entity_id": pc_id,
             "value": name, "quote": f"你走进{name}。",
             "movement_type": "arrive", "claim_id": "c1"}
    if place_type is not _MISSING:
        claim["place_type"] = place_type
    state.set_data("entity_claim", "last",
                   {"round": round_no, "claims": [claim]}, source="test")
    return state, claim


def test_location_authority() -> None:
    print("\n[2] location_authority：claim place_type 准入 / 显式 0 回退")
    for pt, name in (("region", "雾港"), ("site", "旧灯塔"),
                     ("room", "书房")):
        state, _claim = _authority_state(3, name, pt)
        rep = location_authority.apply_authority(state, 3)
        hits = _entities_named(state, name)
        check(f"resident {pt} → 建 place、更新 clock",
              len(hits) == 1 and hits[0].get("type") == "place"
              and rep.get("updated") is True
              and (state.get_data("clock", "now", {}) or {}).get("place")
              == name,
              repr(rep))

    invalid = [
        (_MISSING, "石阶", "place_type_missing"),
        ("micro", "墙根", "place_type_micro"),
        ("threshold", "门边台阶", "place_type_threshold"),
        ("market", "灰港码头", "place_type_unknown"),
    ]
    for pt, name, reason in invalid:
        state, _claim = _authority_state(4, name, pt)
        before = len(_place_entities(state))
        rep = location_authority.apply_authority(state, 4)
        check(f"非法类型 {pt!r} → 不建、报告原因、clock 不变",
              len(_place_entities(state)) == before
              and not _entities_named(state, name)
              and rep.get("updated") is False
              and rep.get("reason") == "place_admission_skipped"
              and rep.get("dest_reason") == reason
              and rep.get("created") == {}
              and (state.get_data("clock", "now", {}) or {}).get("place")
              == "旧地点",
              repr(rep))

    state, _claim = _authority_state(5, "雾中栈桥", _MISSING)
    try:
        location_authority.create_place(state, "雾中栈桥",
                                        state.get_data("entity_claim",
                                                       "last")["claims"][0], 5)
        raised = None
    except Exception as exc:      # noqa: BLE001
        raised = exc
    check("create_place 缺类型 → 抛准入拒绝且零实体",
          isinstance(raised, ValueError)
          and "place_admission_denied:place_type_missing" in str(raised)
          and not _entities_named(state, "雾中栈桥"),
          repr(raised))

    old = bool(getattr(config, "PLACE_ADMISSION_ENABLED", True))
    config.PLACE_ADMISSION_ENABLED = False
    try:
        state, _claim = _authority_state(6, "雾中栈桥", _MISSING)
        rep = location_authority.apply_authority(state, 6)
        check("显式 0：缺类型按旧路径建 place",
              rep.get("updated") is True
              and len(_entities_named(state, "雾中栈桥")) == 1
              and rep.get("reason") == "updated",
              repr(rep))
        state2, _claim2 = _authority_state(7, "墙根", "micro")
        rep2 = location_authority.apply_authority(state2, 7)
        check("显式 0：micro 按旧路径建 place",
              rep2.get("updated") is True
              and len(_entities_named(state2, "墙根")) == 1,
              repr(rep2))
        state3, _claim3 = _authority_state(8, "门边台阶", "threshold")
        rep3 = location_authority.apply_authority(state3, 8)
        check("显式 0：threshold 按旧路径建 place",
              rep3.get("updated") is True
              and len(_entities_named(state3, "门边台阶")) == 1,
              repr(rep3))
    finally:
        config.PLACE_ADMISSION_ENABLED = old

    # 建后校验失败 → 回滚刚建实体，不留半写
    class _VerifyFailState:
        def __init__(self, inner: StateStore) -> None:
            self.inner = inner
            self.deleted: list[str] = []

        def create_entity(self, *args, **kwargs):
            return self.inner.create_entity(*args, **kwargs)

        def get_entity(self, eid: str):
            return None

        def delete_entity(self, eid: str, scope: str = "default") -> None:
            self.deleted.append(eid)
            self.inner.delete_entity(eid, scope)

    inner = StateStore()
    wrapper = _VerifyFailState(inner)
    try:
        location_authority.create_place(
            wrapper, "半写地点", {"value": "半写地点",
                                  "place_type": "room"}, 1)
        ok_raise = False
    except Exception as exc:      # noqa: BLE001
        ok_raise = "不可用" in str(exc)
    check("建后校验失败 → 回滚刚建实体（无半写）",
          ok_raise and len(wrapper.deleted) == 1
          and _place_entities(inner) == [],
          repr(wrapper.deleted))


# ============================================================
# 3. structured_extraction pending place 转正
# ============================================================
def _se_env(round_no: int = 3):
    state = StateStore()
    state.set_round(round_no)
    state.register_type("extraction", 1, "测试 extraction")
    state.register_type("npc_location", 1, "测试 npc_location")
    entity_model.ensure_types(state)
    mod = StructuredExtraction()
    rows: list[tuple] = []

    class _Bus:
        def trace(self, *args, **kwargs) -> None:
            rows.append(args)

        def route(self, payload) -> None:
            return None

    ctx = SimpleNamespace(state=state, bus=_Bus(), ai=SimpleNamespace())
    return state, mod, ctx, rows


def _pending_place(name: str, place_type=_MISSING,
                   etype: str = "place") -> dict:
    row = {"id": "temp_1", "round": 1, "kind": "pending_entity",
           "name": name, "etype": etype, "brief": "",
           "status": "pending", "refs": 2}
    if place_type is not _MISSING:
        row["place_type"] = place_type
    return row


def test_structured_extraction_pending() -> None:
    print("\n[3] structured_extraction：pending place 转正准入 / 显式 0")
    for pt, name in (("region", "雾港"), ("site", "旧灯塔"),
                     ("room", "书房")):
        state, mod, ctx, _rows = _se_env(3)
        state.set_data("extraction", "temp",
                       [_pending_place(name, pt)], source="test")
        mod._try_upgrade(ctx, name)
        temp = state.get_data("extraction", "temp", []) or []
        hits = _entities_named(state, name)
        check(f"pending {pt} → 转正 place、temp 清空",
              len(hits) == 1 and hits[0].get("type") == "place"
              and temp == [],
              f"hits={hits!r} temp={temp!r}")

    invalid = [
        (_MISSING, "石阶", "place_type_missing"),
        ("micro", "墙根", "place_type_micro"),
        ("threshold", "门边台阶", "place_type_threshold"),
        ("market", "灰港码头", "place_type_unknown"),
    ]
    for pt, name, reason in invalid:
        state, mod, ctx, rows = _se_env(4)
        state.set_data("extraction", "temp",
                       [_pending_place(name, pt)], source="test")
        mod._try_upgrade(ctx, name)
        temp = state.get_data("extraction", "temp", []) or []
        check(f"pending {pt!r} → 不转正、保持 pending",
              not _entities_named(state, name)
              and len(temp) == 1
              and temp[0].get("status") == "pending"
              and any(len(r) >= 3 and r[1] == "place_admission_skipped"
                      for r in rows),
              f"temp={temp!r} rows={rows!r}")

    old = bool(getattr(config, "PLACE_ADMISSION_ENABLED", True))
    config.PLACE_ADMISSION_ENABLED = False
    try:
        for i, (name, pt) in enumerate((
                ("雾中栈桥", _MISSING), ("墙根", "micro"),
                ("门边台阶", "threshold")), start=5):
            state, mod, ctx, _rows = _se_env(i)
            state.set_data("extraction", "temp",
                           [_pending_place(name, pt)], source="test")
            mod._try_upgrade(ctx, name)
            check(f"显式 0：{pt!r} pending place 按旧路径转正",
                  len(_entities_named(state, name)) == 1
                  and (state.get_data("extraction", "temp", []) or []) == [],
                  repr(state.get_data("extraction", "temp", [])))
    finally:
        config.PLACE_ADMISSION_ENABLED = old

    # item/npc 不变：无 place_type 也照常转正
    state, mod, ctx, _rows = _se_env(6)
    state.set_data("extraction", "temp", [
        _pending_place("旧钥匙", _MISSING, etype="item"),
        _pending_place("阿七", _MISSING, etype="npc"),
    ], source="test")
    mod._try_upgrade(ctx, "旧钥匙")
    mod._try_upgrade(ctx, "阿七")
    check("item/npc 不受地点准入影响",
          len(_entities_named(state, "旧钥匙")) == 1
          and len(_entities_named(state, "阿七")) == 1
          and (state.get_data("extraction", "temp", []) or []) == [],
          repr(state.get_data("extraction", "temp", [])))


# ============================================================
# 4. engine.tool_proposal create_entity op
# ============================================================
def _tp_commit(name: str, *, etype: str = "place",
               place_type=_MISSING, data_place_type=_MISSING):
    state = StateStore()
    state.set_round(1)
    scope = tool_proposal.ProposalScope(session_id="s-p2b", round_no=1,
                                        state=state)
    b = tool_proposal.ProposalBuilder(scope, tool="probe__place",
                                      writer="engine", call_seq=1)
    data: dict = {"core": {"name": name}}
    if data_place_type is not _MISSING:
        data["place_type"] = data_place_type
    if place_type is _MISSING:
        b.create_entity(etype, data)
    else:
        b.create_entity(etype, data, place_type=place_type)
    draft = f"你来到{name}。"
    b.add_evidence(f"你来到{name}")
    scope.add_proposal(b.build())
    rep = tool_proposal.commit_round(scope, draft)
    return state, rep, scope


def test_tool_proposal_create_entity() -> None:
    print("\n[4] tool_proposal：create_entity(place) 准入 / 显式 0 回退")
    for pt, name in (("region", "雾港"), ("site", "旧灯塔"),
                     ("room", "书房")):
        state, rep, _scope = _tp_commit(name, place_type=pt)
        hits = _entities_named(state, name)
        check(f"resident {pt} → 提交建 place",
              rep.rolled_back is False and len(rep.committed) == 1
              and len(hits) == 1 and hits[0].get("type") == "place",
              repr(rep.public()))

    # data 级 place_type 亦可读
    state, rep, _scope = _tp_commit("灰港码头",
                                    data_place_type="room")
    check("data 级 place_type=room → 提交建 place",
          rep.rolled_back is False
          and len(_entities_named(state, "灰港码头")) == 1,
          repr(rep.public()))

    invalid = [
        (_MISSING, "石阶", "place_type_missing"),
        ("micro", "墙根", "place_type_micro"),
        ("threshold", "门边台阶", "place_type_threshold"),
        ("market", "旧码头", "place_type_unknown"),
    ]
    for pt, name, reason in invalid:
        state, rep, _scope = _tp_commit(name, place_type=pt)
        check(f"非法类型 {pt!r} → 拒绝 op、零实体",
              rep.rolled_back is True and rep.committed == []
              and "place_admission_denied" in str(rep.error or "")
              and reason in str(rep.error or "")
              and _entities_named(state, name) == []
              and _place_entities(state) == [],
              f"error={rep.error!r}")

    # op 级非法优先于 data 级合法
    state, rep, _scope = _tp_commit("矛盾地点", place_type="micro",
                                    data_place_type="room")
    check("op 级微地点优先于 data 级 room → 拒绝",
          rep.rolled_back is True
          and _entities_named(state, "矛盾地点") == [],
          repr(rep.public()))

    old = bool(getattr(config, "PLACE_ADMISSION_ENABLED", True))
    config.PLACE_ADMISSION_ENABLED = False
    try:
        for name, pt in (("雾中栈桥", _MISSING), ("墙根", "micro"),
                         ("门边台阶", "threshold")):
            state, rep, _scope = _tp_commit(name, place_type=pt)
            check(f"显式 0：{pt!r} place op 按旧路径提交",
                  rep.rolled_back is False
                  and len(_entities_named(state, name)) == 1,
                  repr(rep.public()))
    finally:
        config.PLACE_ADMISSION_ENABLED = old

    # 其他 etype 不变
    state, rep, _scope = _tp_commit("阿七", etype="npc")
    state2, rep2, _scope2 = _tp_commit("旧钥匙", etype="item")
    check("npc/item 不受地点准入影响",
          rep.rolled_back is False and rep2.rolled_back is False
          and len(_entities_named(state, "阿七")) == 1
          and len(_entities_named(state2, "旧钥匙")) == 1,
          f"npc={rep.public()!r} item={rep2.public()!r}")


def main() -> int:
    print("P2b 剩余 place 直建入口收口：")
    test_unified_helper()
    test_location_authority()
    test_structured_extraction_pending()
    test_tool_proposal_create_entity()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\nP2b · {passed}/{total} 通过")
    if passed != total:
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  FAIL: {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
