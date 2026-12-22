# -*- coding: utf-8 -*-
"""location 无地点 / 否定词修正测试（2026-12-13）
=================================================
  1. 「神父不在这儿」→ 否定词命中（negation_marker），跳过不写；
  2. 「男孩坐在中年女人身边」kind=location → 拒绝（location_without_place）；
  3. 「老船工在码头」→ 接受并落库（kind=location）；
  4. 无地点名 → 拒绝、不写状态（StateStore 快照逐项相等）；
  另加护栏：
  5. 提案前过滤（`filter_location_facts`）与 `apply_facts` 同一判据（开态
     提交路径 `fact_commit` 用两参调 `check_fact`，地点判据只在钩子提案前滤）；
  6. 地点名可来自 place 别名 / 当前场景名；非 location 条目不适用本判据；
  7. 原有客观校验（no_entity/empty_content/bad_kind/no_quote/
     quote_not_in_text/guess_marker）不退化。

运行：``python -B tests/test_fact_writeback.py``
只依赖 engine.state_store（造状态）+ coc.fact_writeback / coc.entity_model；
不装配引擎、不联网、不调用 LLM、不写存档/日志。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from coc import entity_model as em  # noqa: E402
from coc import fact_writeback as fw  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
NPC_NAMES = ("老船工", "男孩", "中年女人", "神父")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def make_world(*, places=("码头",), place_aliases=(), scene: str = "",
               npcs: tuple[str, ...] = NPC_NAMES):
    """小世界：若干 npc + 若干 place 实体（可带别名）+ 可选当前场景名。"""
    state = StateStore()
    state.register_type("scene")
    ids: dict[str, str] = {}
    for name in npcs:
        ids[name] = state.create_entity("npc", {"core": {"name": name}})
    for pname in places:
        core = {"name": pname}
        aliases = [a for a in place_aliases if a]
        if aliases and len(places) == 1:
            core["aliases"] = aliases
        ids[pname] = state.create_entity("place", {"core": core})
    if scene:
        state.set_data("scene", "active",
                       {"name": scene, "entity_id": "", "round": 1})
    return state, ids


def row_of(entity: str, kind: str, content: str, quote: str) -> dict:
    return {"entity": entity, "kind": kind, "content": content, "quote": quote}


def drop_reasons(report: dict) -> list[str]:
    return [str(d.get("reason") or "") for d in (report.get("dropped") or [])]


# ============================================================
# 1. 否定词「不在」族（R29 神父不在这儿）
# ============================================================
def test_negation_markers() -> None:
    state, ids = make_world()
    text = "神父不在这儿，声音从门外传来。"
    row = row_of("神父", "location", "神父不在这儿", "神父不在这儿")

    check("非断言词表：新否定词逐条命中 negation",
          all(fw.non_assertion_reason(x) == "negation"
              for x in ("不在", "不在这儿", "不在这里", "不在场")),
          str([fw.non_assertion_reason(x)
               for x in ("不在", "不在这儿", "不在这里", "不在场")]))
    check("非断言词表：旧否定词不退化（不是 / 没有 / 从未）",
          all(fw.non_assertion_reason(x) == "negation"
              for x in ("不是", "没有", "从未")))

    ok, reason = fw.check_fact(row, text, fw.registered_place_names(state))
    check("check_fact：「神父不在这儿」→ negation_marker（不看地点）",
          (not ok) and reason == "negation_marker", f"ok={ok} reason={reason}")

    report = fw.apply_facts(state, [row], 1, text)
    check("apply_facts：跳过，reason=negation_marker",
          drop_reasons(report) == ["negation_marker"], str(drop_reasons(report)))
    check("apply_facts：不写条目（written=0 / 神父无条目）",
          report["counts"]["written"] == 0
          and em.list_entries(state, ids["神父"]) == [])


# ============================================================
# 2+4. location 无地点名 → 拒绝，且不写状态
# ============================================================
def test_location_without_place() -> None:
    state, ids = make_world(places=("码头",))
    text = "男孩坐在中年女人身边，一句话也没说。"
    row = row_of("男孩", "location", "男孩坐在中年女人身边",
                 "男孩坐在中年女人身边")

    # 预热：把 ensure_types / register_type 的审计写在快照之前
    fw.apply_facts(state, [], 1, text)
    snap = state.snapshot()
    audit_n = len(snap["audit"])

    report = fw.apply_facts(state, [row], 1, text)
    check("拒绝：reason=location_without_place",
          drop_reasons(report) == ["location_without_place"],
          str(drop_reasons(report)))
    check("拒绝：counts.invalid=1 / written=0",
          report["counts"]["invalid"] == 1
          and report["counts"]["written"] == 0,
          str(report["counts"]))
    check("拒绝：不猜不补——报告 dropped 行内容原样",
          report["dropped"][0]["row"]["content"] == "男孩坐在中年女人身边")
    check("拒绝：男孩无条目", em.list_entries(state, ids["男孩"]) == [])

    snap_after = state.snapshot()
    check("不写状态：快照逐项相等（实体/typed_data/审计/轮次）",
          snap_after == snap, "snapshot changed")
    check("不写状态：审计条数不增、轮次不变",
          len(snap_after["audit"]) == audit_n
          and state.get_round() == 0)

    # 无任何已登记地点（空集）同样拒绝
    bare, bare_ids = make_world(places=())
    rep2 = fw.apply_facts(bare, [row], 1, text)
    check("无已登记地点（零 place）→ 同样拒绝 location_without_place",
          drop_reasons(rep2) == ["location_without_place"]
          and em.list_entries(bare, bare_ids["男孩"]) == [],
          str(drop_reasons(rep2)))


# ============================================================
# 3. location 有地点名 → 接受并落库
# ============================================================
def test_location_with_place() -> None:
    state, ids = make_world(places=("码头",))
    text = "老船工在码头，正给缆绳打结。"
    row = row_of("老船工", "location", "老船工在码头", "老船工在码头")

    report = fw.apply_facts(state, [row], 3, text)
    check("接受：written=1 / 无 dropped",
          report["counts"]["written"] == 1
          and report["counts"]["invalid"] == 0,
          str(report["counts"]))
    entries = em.list_entries(state, ids["老船工"], active_only=True)
    check("落库：1 条 kind=location 条目",
          len(entries) == 1 and entries[0].get("kind") == "location",
          str([(e.get("kind"), e.get("content")) for e in entries]))
    check("落库：content / quote / source_type 原样",
          len(entries) == 1
          and entries[0].get("content") == "老船工在码头"
          and entries[0].get("quote") == "老船工在码头"
          and entries[0].get("source_type") == "assertion")
    check("落库：writes[] 报告行与条目一致",
          len(report["writes"]) == 1
          and report["writes"][0]["content"] == "老船工在码头")

    # 同内容再写 → duplicate（原有去重不退化）
    rep2 = fw.apply_facts(state, [row], 4, text)
    check("原有去重不退化：同内容 → duplicate",
          drop_reasons(rep2) == ["duplicate"], str(drop_reasons(rep2)))


def test_place_source_variants() -> None:
    # 地点名只出现在 quote 里 → 也算有地点（content/quote 任一）
    state, ids = make_world(places=("码头",))
    text = "老船工在码头边收拾渔网。"
    row = row_of("老船工", "location", "老船工在收拾渔网", "在码头边收拾渔网")
    report = fw.apply_facts(state, [row], 1, text)
    check("地点名只在 quote 里 → 接受",
          report["counts"]["written"] == 1, str(report["counts"]))

    # place 别名 → 算已登记地点名
    aliased, aliased_ids = make_world(places=("码头",),
                                      place_aliases=("浮桥",))
    text2 = "老船工在浮桥，正给缆绳打结。"
    row2 = row_of("老船工", "location", "老船工在浮桥", "老船工在浮桥")
    rep2 = fw.apply_facts(aliased, [row2], 1, text2)
    check("place 别名（浮桥 → 码头）→ 接受",
          rep2["counts"]["written"] == 1, str(rep2["counts"]))

    # 当前场景名 → 算已登记地点（即使没有 place 实体）
    scened, scened_ids = make_world(places=(), scene="灯塔")
    text3 = "老船工在灯塔，正给灯芯添油。"
    row3 = row_of("老船工", "location", "老船工在灯塔", "老船工在灯塔")
    rep3 = fw.apply_facts(scened, [row3], 1, text3)
    check("当前场景名（灯塔）→ 接受",
          rep3["counts"]["written"] == 1, str(rep3["counts"]))


# ============================================================
# 5. 提案前过滤（开态提交路径同一判据）
# ============================================================
def test_filter_location_facts() -> None:
    state, ids = make_world(places=("码头",))
    boy = row_of("男孩", "location", "男孩坐在中年女人身边",
                 "男孩坐在中年女人身边")
    boatman = row_of("老船工", "location", "老船工在码头", "老船工在码头")
    identity = row_of("老船工", "identity", "老船工是船工", "老船工是船工")

    places = fw.registered_place_names(state)
    kept, dropped = fw.filter_location_facts([boy, boatman, identity], places)
    check("过滤：保留 2 条（有地点 / 非 location）",
          [r["content"] for r in kept] == ["老船工在码头", "老船工是船工"],
          str([r["content"] for r in kept]))
    check("过滤：丢弃 1 条 reason=location_without_place",
          len(dropped) == 1
          and dropped[0]["reason"] == "location_without_place",
          str(dropped))
    check("过滤：被过滤行原样保留（审计可读）", dropped[0]["row"] == boy)
    check("过滤：不影响非 location 行（空地点集也保留）",
          fw.filter_location_facts([identity], set()) == ([identity], []))


# ============================================================
# 6. 非 location 条目不适用地点判据
# ============================================================
def test_non_location_unaffected() -> None:
    state, ids = make_world(places=())
    text = "老船工是船工，手上全是旧茧。"
    row = row_of("老船工", "identity", "老船工是船工", "老船工是船工")
    ok, reason = fw.check_fact(row, text, set())
    check("identity 无地点名 → 仍可写（判据只对 location）",
          ok and reason == "", f"ok={ok} reason={reason}")
    report = fw.apply_facts(state, [row], 1, text)
    check("identity 照常落库",
          report["counts"]["written"] == 1
          and len(em.list_entries(state, ids["老船工"])) == 1,
          str(report["counts"]))


# ============================================================
# 7. 原有客观校验不退化
# ============================================================
def test_validation_regression() -> None:
    state, ids = make_world(places=("码头",))
    text = "老船工在码头，男孩坐在中年女人身边。"
    places = fw.registered_place_names(state)

    cases = [
        (row_of("", "identity", "x", "x"), "no_entity"),
        (row_of("老船工", "identity", "", "老船工在码头"), "empty_content"),
        (row_of("老船工", "alias", "老船", "老船工在码头"), "bad_kind"),
        (row_of("老船工", "identity", "老船工在码头", ""), "no_quote"),
        (row_of("老船工", "identity", "老船工在船坞", "老船工在船坞"),
         "quote_not_in_text"),
        (row_of("老船工", "identity", "老船工好像在码头", "老船工在码头"),
         "guess_marker"),
    ]
    for row, want in cases:
        ok, reason = fw.check_fact(row, text, places)
        check(f"原有校验：{want}", (not ok) and reason == want,
              f"ok={ok} reason={reason}")


# ============================================================
# 8. 2.2 钩子接线：两写路径都被拦（关态 apply_facts / 开态提案前过滤）
# ============================================================
class _Bus:
    def __init__(self):
        self.events: list[tuple] = []

    def trace(self, *args):
        self.events.append(args)


class _FakeLLM:
    """只回一份固定 JSON 的抽取替身（fork 返回自身，避免复制）。"""

    def __init__(self, payload: dict):
        self.payload = json.dumps(payload, ensure_ascii=False)

    async def stream_chat(self, messages, tools=None, *, temperature=0.0,
                          max_tokens=0, allow_empty=False):
        yield {"type": "delta", "text": self.payload}

    def fork(self):
        return self


class _Ctx:
    def __init__(self, state, facts, round_no=1):
        self.state = state
        self.round_no = round_no
        self.round_text = "老船工在码头，男孩坐在中年女人身边。"
        self.is_ooc = False
        self.llm = _FakeLLM({"facts": facts})
        self.bus = _Bus()
        self.llm_calls = 0
        self.change_applied = []
        self.change_proposals = []
        self.claim_assert_proposals = []


def _run_hook(commit_on: bool):
    state, ids = make_world(places=("码头",))
    boy = row_of("男孩", "location", "男孩坐在中年女人身边",
                 "男孩坐在中年女人身边")
    boatman = row_of("老船工", "location", "老船工在码头", "老船工在码头")
    ctx = _Ctx(state, [boy, boatman])
    old = (config.FACT_WRITEBACK_ENABLED, config.FACT_COMMIT_ENABLED,
           config.FACT_WRITEBACK_OBJECTIVE)
    config.FACT_WRITEBACK_ENABLED = True
    config.FACT_COMMIT_ENABLED = commit_on
    config.FACT_WRITEBACK_OBJECTIVE = True
    try:
        asyncio.run(fw.fact_writeback_hook(ctx))
    finally:
        (config.FACT_WRITEBACK_ENABLED, config.FACT_COMMIT_ENABLED,
         config.FACT_WRITEBACK_OBJECTIVE) = old
    return state, ids, ctx


def test_hook_integration() -> None:
    for commit_on, kind in ((False, "关态 apply_facts 直写"),
                            (True, "开态提案 → fact_commit")):
        state, ids, ctx = _run_hook(commit_on)
        report = fw.last_report(state)
        reasons = [d.get("reason") for d in (report.get("dropped") or [])]
        check(f"钩子（{kind}）：报告 dropped 含 location_without_place",
              "location_without_place" in reasons, str(reasons))
        check(f"钩子（{kind}）：男孩无条目（拒绝不写）",
              em.list_entries(state, ids["男孩"]) == [])
        entries = em.list_entries(state, ids["老船工"], active_only=True)
        check(f"钩子（{kind}）：老船工在码头 → 落库 1 条 location",
              len(entries) == 1
              and entries[0].get("content") == "老船工在码头",
              str([(e.get("kind"), e.get("content")) for e in entries]))
        check(f"钩子（{kind}）：报告 counts.location_without_place=1",
              report.get("counts", {}).get("location_without_place") == 1,
              str(report.get("counts")))
        if commit_on:
            props = [p for p in (getattr(ctx, "assert_proposals", []) or [])
                     if isinstance(p, dict)]
            check("钩子（开态）：无地点条目未进 assert_proposals",
                  "男孩坐在中年女人身边"
                  not in [p.get("content") for p in props],
                  str([p.get("content") for p in props]))


def main() -> int:
    print("fact_writeback location/否定词修正测试：")
    test_negation_markers()
    test_location_without_place()
    test_location_with_place()
    test_place_source_variants()
    test_filter_location_facts()
    test_non_location_unaffected()
    test_validation_regression()
    test_hook_integration()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
